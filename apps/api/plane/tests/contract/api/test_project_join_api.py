# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Contract tests: joining a project through the public API.

The public route is the Join button of the web app reached with an API key. It
calls the same function as the web app route, so both routes accept and refuse
the same users and give the same memberships.
"""

from uuid import uuid4

import pytest
from rest_framework import status
from rest_framework.test import APIClient

from plane.db.models import APIToken, Project, ProjectMember, ProjectUserProperty, User, WorkspaceMember

ADMIN, MEMBER, GUEST = 20, 15, 5
PUBLIC, SECRET = 2, 0


def _make_user(workspace, ws_role, *, active=True):
    uid = uuid4().hex[:8]
    user = User.objects.create(email=f"j-{uid}@plane.so", username=f"j_{uid}")
    user.set_password("test-password")
    user.save()
    WorkspaceMember.objects.create(workspace=workspace, member=user, role=ws_role, is_active=active)
    return user


def _make_project(workspace, owner, network):
    return Project.objects.create(
        name=f"P{uuid4().hex[:6]}",
        identifier=uuid4().hex[:5].upper(),
        workspace=workspace,
        network=network,
        created_by=owner,
    )


def join_public(user, workspace, project_id):
    token = APIToken.objects.create(user=user, label="join")
    client = APIClient()
    client.credentials(HTTP_X_API_KEY=token.token)
    return client.post(f"/api/v1/workspaces/{workspace.slug}/projects/{project_id}/join/", {}, format="json")


def join_web(user, workspace, project_id):
    client = APIClient()
    client.force_authenticate(user=user)
    return client.post(
        f"/api/users/me/workspaces/{workspace.slug}/projects/invitations/",
        {"project_ids": [str(project_id)]},
        format="json",
    )


@pytest.fixture
def public_project(db, workspace, create_user):
    return _make_project(workspace, create_user, PUBLIC)


@pytest.fixture
def secret_project(db, workspace, create_user):
    return _make_project(workspace, create_user, SECRET)


@pytest.mark.contract
@pytest.mark.django_db
class TestPublicProjectJoin:
    def test_workspace_member_joins_public_project_with_workspace_role(self, workspace, public_project):
        user = _make_user(workspace, MEMBER)

        response = join_public(user, workspace, public_project.id)

        assert response.status_code == status.HTTP_201_CREATED
        membership = ProjectMember.objects.get(project=public_project, member=user)
        assert membership.is_active is True
        assert membership.role == MEMBER
        assert ProjectUserProperty.objects.filter(project=public_project, user=user).exists()

    def test_workspace_admin_joins_with_admin_role(self, workspace, public_project):
        user = _make_user(workspace, ADMIN)

        assert join_public(user, workspace, public_project.id).status_code == status.HTTP_201_CREATED
        assert ProjectMember.objects.get(project=public_project, member=user).role == ADMIN

    def test_workspace_member_refused_on_secret_project(self, workspace, secret_project):
        user = _make_user(workspace, MEMBER)

        response = join_public(user, workspace, secret_project.id)

        assert response.status_code == status.HTTP_403_FORBIDDEN
        assert not ProjectMember.objects.filter(project=secret_project, member=user).exists()

    def test_workspace_admin_joins_secret_project(self, workspace, secret_project):
        user = _make_user(workspace, ADMIN)

        assert join_public(user, workspace, secret_project.id).status_code == status.HTTP_201_CREATED
        assert ProjectMember.objects.get(project=secret_project, member=user).is_active is True

    def test_workspace_guest_refused(self, workspace, public_project):
        user = _make_user(workspace, GUEST)

        response = join_public(user, workspace, public_project.id)

        assert response.status_code == status.HTTP_403_FORBIDDEN
        assert not ProjectMember.objects.filter(project=public_project, member=user).exists()

    def test_already_a_member_is_a_no_op(self, workspace, public_project):
        user = _make_user(workspace, MEMBER)
        existing = ProjectMember.objects.create(
            project=public_project, member=user, workspace=workspace, role=ADMIN, is_active=True
        )

        response = join_public(user, workspace, public_project.id)

        assert response.status_code == status.HTTP_201_CREATED
        existing.refresh_from_db()
        assert existing.role == ADMIN
        assert ProjectMember.objects.filter(project=public_project, member=user).count() == 1

    def test_inactive_member_is_reactivated_with_workspace_role(self, workspace, public_project):
        user = _make_user(workspace, MEMBER)
        removed = ProjectMember.objects.create(
            project=public_project, member=user, workspace=workspace, role=ADMIN, is_active=False
        )

        assert join_public(user, workspace, public_project.id).status_code == status.HTTP_201_CREATED
        removed.refresh_from_db()
        assert removed.is_active is True
        assert removed.role == MEMBER

    def test_unknown_project_returns_404(self, workspace):
        user = _make_user(workspace, MEMBER)

        assert join_public(user, workspace, uuid4()).status_code == status.HTTP_404_NOT_FOUND

    def test_project_of_another_workspace_returns_404(self, workspace, create_user):
        from plane.db.models import Workspace

        other = Workspace.objects.create(name="Other", owner=create_user, slug="other-ws")
        foreign = _make_project(other, create_user, PUBLIC)
        user = _make_user(workspace, MEMBER)

        assert join_public(user, workspace, foreign.id).status_code == status.HTTP_404_NOT_FOUND
        assert not ProjectMember.objects.filter(project=foreign, member=user).exists()


@pytest.mark.contract
@pytest.mark.django_db
class TestJoinRouteParity:
    """The web app route and the public route accept and refuse the same users."""

    @pytest.mark.parametrize("network", [PUBLIC, SECRET], ids=["public", "secret"])
    @pytest.mark.parametrize(
        "ws_role,active",
        [(ADMIN, True), (MEMBER, True), (GUEST, True), (MEMBER, False), (ADMIN, False)],
        ids=["admin", "member", "guest", "deactivated-member", "deactivated-admin"],
    )
    def test_same_outcome_on_both_routes(self, workspace, create_user, network, ws_role, active):
        project = _make_project(workspace, create_user, network)
        via_web = _make_user(workspace, ws_role, active=active)
        via_api = _make_user(workspace, ws_role, active=active)

        web = join_web(via_web, workspace, project.id)
        public = join_public(via_api, workspace, project.id)

        assert web.status_code == public.status_code
        web_membership = ProjectMember.objects.filter(project=project, member=via_web).first()
        api_membership = ProjectMember.objects.filter(project=project, member=via_api).first()
        assert (web_membership is None) == (api_membership is None)
        if web_membership:
            assert (web_membership.role, web_membership.is_active) == (api_membership.role, api_membership.is_active)
