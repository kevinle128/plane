# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Size and type limits of the presigned upload routes on an instance that allows 200 MiB files.

Attachments and editor images follow ``FILE_SIZE_LIMIT``. Avatars, covers and logos stay at
5 MiB. The signed upload policy is what storage enforces, so the tests assert the ``file_size``
that each route signs.
"""

from unittest import mock

import pytest
from rest_framework import status

from plane.db.models import DeployBoard, Issue, Project, ProjectMember, State

LIMIT_200_MIB = 209715200
LIMIT_5_MIB = 5242880

HEIF_TYPES = ["image/heic", "image/heif", "image/heic-sequence", "image/heif-sequence"]
PHOTO_TYPES = ["image/avif", *HEIF_TYPES]
PROFILE_ENTITY_TYPES = ["WORKSPACE_LOGO", "PROJECT_COVER", "USER_AVATAR", "USER_COVER"]
EDITOR_ENTITY_TYPES = ["ISSUE_DESCRIPTION", "COMMENT_DESCRIPTION", "PAGE_DESCRIPTION"]


@pytest.fixture(autouse=True)
def large_file_limit(settings):
    settings.FILE_SIZE_LIMIT = LIMIT_200_MIB


@pytest.fixture
def project(db, workspace, create_user):
    project = Project.objects.create(name="P", identifier="P", workspace=workspace, created_by=create_user)
    ProjectMember.objects.create(project=project, member=create_user, role=20, is_active=True)
    return project


@pytest.fixture
def issue(project, workspace, create_user):
    state = State.objects.create(name="Todo", project=project, workspace=workspace, group="backlog", default=True)
    return Issue.objects.create(name="I", workspace=workspace, project=project, state=state, created_by=create_user)


@pytest.fixture
def storage():
    """Replace storage in every upload view and collect the signed upload policies."""
    modules = [
        "plane.app.views.issue.attachment",
        "plane.app.views.asset.v2",
        "plane.api.views.issue",
        "plane.api.views.asset",
        "plane.space.views.asset",
    ]
    signer = mock.Mock(return_value={})
    patchers = [mock.patch(f"{module}.S3Storage") for module in modules]
    for patcher in patchers:
        patcher.start().return_value.generate_presigned_post = signer
    yield signer
    for patcher in patchers:
        patcher.stop()


def signed_size(signer):
    return signer.call_args.kwargs["file_size"]


def attachment_request(route, workspace, issue, file_type, size):
    """Return the URL and body of an upload request on one of the three attachment routes."""
    body = {"name": "photo", "type": file_type, "size": size}
    base = f"workspaces/{workspace.slug}/projects/{issue.project_id}/issues/{issue.id}"
    if route == "app":
        return f"/api/assets/v2/{base}/attachments/", body
    if route == "api":
        return f"/api/v1/{base}/issue-attachments/", body
    return f"/api/v1/workspaces/{workspace.slug}/assets/", {**body, "project_id": str(issue.project_id)}


@pytest.fixture
def post_attachment(request, workspace, issue):
    def _post(route, file_type, size):
        client = request.getfixturevalue("session_client" if route == "app" else "api_key_client")
        url, body = attachment_request(route, workspace, issue, file_type, size)
        return client.post(url, body, format="json")

    return _post


@pytest.mark.contract
@pytest.mark.django_db
@pytest.mark.parametrize("route", ["app", "api", "generic"])
class TestAttachmentUploads:
    @pytest.mark.parametrize("size", [LIMIT_200_MIB, LIMIT_200_MIB + 1])
    def test_signed_size_stops_at_the_instance_limit(self, storage, post_attachment, route, size):
        response = post_attachment(route, "image/png", size)

        assert response.status_code == status.HTTP_200_OK
        assert signed_size(storage) == LIMIT_200_MIB

    @pytest.mark.parametrize("file_type", PHOTO_TYPES)
    def test_phone_and_modern_photo_formats_are_accepted(self, storage, post_attachment, route, file_type):
        response = post_attachment(route, file_type, 1000)

        assert response.status_code == status.HTTP_200_OK


def editor_url(route, workspace, project):
    if route == "project":
        return f"/api/assets/v2/workspaces/{workspace.slug}/projects/{project.id}/"
    if route == "workspace":
        return f"/api/assets/v2/workspaces/{workspace.slug}/"
    board = DeployBoard.objects.create(
        entity_name="project",
        entity_identifier=project.id,
        project=project,
        workspace=workspace,
        is_comments_enabled=True,
    )
    return f"/api/public/assets/v2/anchor/{board.anchor}/"


EDITOR_ROUTES = [
    *[("project", entity_type) for entity_type in EDITOR_ENTITY_TYPES],
    ("workspace", "PAGE_DESCRIPTION"),
    ("public-board", "COMMENT_DESCRIPTION"),
]


@pytest.mark.contract
@pytest.mark.django_db
@pytest.mark.parametrize("route, entity_type", EDITOR_ROUTES)
class TestEditorImageUploads:
    def post(self, client, url, entity_type, file_type, size=1000):
        body = {"name": "photo", "type": file_type, "size": size, "entity_type": entity_type, "entity_identifier": None}
        return client.post(url, body, format="json")

    def test_avif_is_accepted(self, storage, session_client, workspace, project, route, entity_type):
        url = editor_url(route, workspace, project)

        response = self.post(session_client, url, entity_type, "image/avif")

        assert response.status_code == status.HTTP_200_OK

    @pytest.mark.parametrize("file_type", HEIF_TYPES)
    def test_heif_is_refused(self, storage, session_client, workspace, project, route, entity_type, file_type):
        url = editor_url(route, workspace, project)

        response = self.post(session_client, url, entity_type, file_type)

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        storage.assert_not_called()


@pytest.mark.contract
@pytest.mark.django_db
class TestImageSizeByPurpose:
    @pytest.mark.parametrize("entity_type", ["USER_AVATAR", "USER_COVER"])
    @pytest.mark.parametrize(
        "client_name, url",
        [
            ("session_client", "/api/assets/v2/user-assets/"),
            ("api_key_client", "/api/v1/assets/user-assets/"),
            ("api_key_client", "/api/v1/assets/user-assets/server/"),
        ],
    )
    def test_user_images_stay_at_5_mib(self, request, storage, client_name, url, entity_type):
        client = request.getfixturevalue(client_name)

        response = client.post(
            url,
            {"name": "me.png", "type": "image/png", "size": LIMIT_200_MIB, "entity_type": entity_type},
            format="json",
        )

        assert response.status_code == status.HTTP_200_OK
        assert signed_size(storage) == LIMIT_5_MIB

    # The project route has no PROJECT_COVER case: it fails on a duplicate project_id before it signs anything.
    @pytest.mark.parametrize(
        "route, entity_type",
        [
            *[("workspace", entity_type) for entity_type in PROFILE_ENTITY_TYPES],
            *[("project", entity_type) for entity_type in PROFILE_ENTITY_TYPES if entity_type != "PROJECT_COVER"],
        ],
    )
    def test_profile_images_stay_at_5_mib(self, storage, session_client, workspace, project, route, entity_type):
        identifier = {"WORKSPACE_LOGO": str(workspace.id), "PROJECT_COVER": str(project.id)}.get(entity_type)

        response = session_client.post(
            editor_url(route, workspace, project),
            {
                "name": "logo.png",
                "type": "image/png",
                "size": LIMIT_200_MIB,
                "entity_type": entity_type,
                "entity_identifier": identifier,
            },
            format="json",
        )

        assert response.status_code == status.HTTP_200_OK
        assert signed_size(storage) == LIMIT_5_MIB

    @pytest.mark.parametrize("route", ["workspace", "project"])
    def test_description_images_follow_the_instance_limit(self, storage, session_client, workspace, project, route):
        response = session_client.post(
            editor_url(route, workspace, project),
            {
                "name": "shot.png",
                "type": "image/png",
                "size": LIMIT_200_MIB,
                "entity_type": "ISSUE_DESCRIPTION",
                "entity_identifier": None,
            },
            format="json",
        )

        assert response.status_code == status.HTTP_200_OK
        assert signed_size(storage) == LIMIT_200_MIB
