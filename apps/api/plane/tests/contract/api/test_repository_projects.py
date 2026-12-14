# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import pytest
from rest_framework import status

from plane.api.views.repository_lookup import normalize_remote
from plane.db.models import (
    Project,
    ProjectMember,
    ProjectRepositoryBinding,
    User,
    Workspace,
    WorkspaceMember,
)
from django.utils import timezone

LOOKUP_URL = "/api/v1/users/me/repository-projects/"
WORKSPACES_URL = "/api/v1/users/me/workspaces/"


def make_project(workspace, user, identifier="TP", name="Test Project", member=True, **extra):
    project = Project.objects.create(name=name, identifier=identifier, workspace=workspace, **extra)
    if member:
        ProjectMember.objects.create(project=project, member=user, role=15, is_active=True)
    return project


def bind(project, full_name="plane-mini/api", host="github.com", external_id="1"):
    return ProjectRepositoryBinding.objects.create(
        project=project,
        workspace=project.workspace,
        provider="github",
        host=host,
        external_repository_id=external_id,
        full_name=full_name,
        clone_url=f"https://{host}/{full_name}.git",
        base_ref="main",
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    "remote",
    [
        "git@github.com:plane-mini/api.git",
        "ssh://git@github.com/plane-mini/api.git",
        "ssh://git@github.com:2222/plane-mini/api.git",
        "https://github.com/plane-mini/api",
        "https://github.com/plane-mini/api.git",
        "https://github.com/plane-mini/api.git/",
        "https://user@github.com:8443/Plane-Mini/API.git",
        "github.com/plane-mini/api",
        "  GitHub.com/plane-mini/api.git  ",
    ],
)
def test_normalize_remote_forms(remote):
    assert normalize_remote(remote) == ("github.com", "plane-mini/api")


@pytest.mark.unit
def test_normalize_remote_keeps_nested_groups():
    assert normalize_remote("git@gitlab.example.com:group/sub/repo.git") == ("gitlab.example.com", "group/sub/repo")


@pytest.mark.unit
@pytest.mark.parametrize(
    "remote", ["", "   ", "not a remote", "github.com", "github.com/repo", "ftp://h/a/b", "https:///a/b", None]
)
def test_normalize_remote_rejects_other_input(remote):
    assert normalize_remote(remote) is None


@pytest.mark.contract
class TestRepositoryProjects:
    @pytest.mark.django_db
    @pytest.mark.parametrize(
        "remote",
        [
            "git@github.com:plane-mini/api.git",
            "ssh://git@github.com:22/plane-mini/api.git",
            "https://github.com/Plane-Mini/API.git",
            "github.com/plane-mini/api",
        ],
    )
    def test_each_remote_form_finds_the_binding(self, api_key_client, workspace, create_user, remote):
        project = make_project(workspace, create_user)
        bind(project)

        response = api_key_client.get(LOOKUP_URL, {"remote": remote})

        assert response.status_code == status.HTTP_200_OK
        assert response.json() == [
            {
                "workspace_slug": workspace.slug,
                "project_id": str(project.id),
                "identifier": "TP",
                "name": "Test Project",
            }
        ]

    @pytest.mark.django_db
    def test_invalid_remote_is_400(self, api_key_client):
        for params in ({"remote": "nonsense"}, {}):
            response = api_key_client.get(LOOKUP_URL, params)
            assert response.status_code == status.HTTP_400_BAD_REQUEST
            assert response.json() == {"error": "invalid_remote"}

    @pytest.mark.django_db
    def test_unknown_repository_gives_an_empty_list(self, api_key_client, workspace, create_user):
        bind(make_project(workspace, create_user))

        response = api_key_client.get(LOOKUP_URL, {"remote": "github.com/other/repo"})

        assert response.status_code == status.HTTP_200_OK
        assert response.json() == []

    @pytest.mark.django_db
    def test_project_without_membership_is_hidden(self, api_key_client, workspace, create_user):
        project = make_project(workspace, create_user, member=False)
        bind(project)
        # Another user is an active member: the lookup must still filter on the caller.
        other = User.objects.create(email="other@plane.so", username="other-user")
        ProjectMember.objects.create(project=project, member=other, role=15, is_active=True)

        response = api_key_client.get(LOOKUP_URL, {"remote": "github.com/plane-mini/api"})

        assert response.status_code == status.HTTP_200_OK
        assert response.json() == []

    @pytest.mark.django_db
    def test_inactive_project_membership_is_hidden(self, api_key_client, workspace, create_user):
        project = make_project(workspace, create_user)
        bind(project)
        ProjectMember.objects.filter(project=project, member=create_user).update(is_active=False)

        assert api_key_client.get(LOOKUP_URL, {"remote": "github.com/plane-mini/api"}).json() == []

    @pytest.mark.django_db
    def test_inactive_workspace_membership_is_hidden(self, api_key_client, workspace, create_user):
        bind(make_project(workspace, create_user))
        WorkspaceMember.objects.filter(workspace=workspace, member=create_user).update(is_active=False)
        # Another user is an active workspace member: the lookup must still filter on the caller.
        other = User.objects.create(email="other@plane.so", username="other-user")
        WorkspaceMember.objects.create(workspace=workspace, member=other, role=15, is_active=True)

        response = api_key_client.get(LOOKUP_URL, {"remote": "github.com/plane-mini/api"})

        assert response.status_code == status.HTTP_200_OK
        assert response.json() == []

    @pytest.mark.django_db
    def test_gitlab_mounted_under_a_path_is_found(self, api_key_client, workspace, create_user):
        project = make_project(workspace, create_user)
        ProjectRepositoryBinding.objects.create(
            project=project,
            workspace=workspace,
            provider="gitlab",
            host="git.example.com",
            external_repository_id="7",
            full_name="group/repo",
            clone_url="https://git.example.com/gitlab/group/repo.git",
            base_ref="main",
        )

        found = api_key_client.get(LOOKUP_URL, {"remote": "https://git.example.com/gitlab/group/repo.git"}).json()
        assert [row["project_id"] for row in found] == [str(project.id)]
        # The tail alone is another repository on the same host.
        other = api_key_client.get(LOOKUP_URL, {"remote": "https://git.example.com/other/group/repo.git"}).json()
        assert other == []

    @pytest.mark.django_db
    def test_root_path_remote_does_not_match_a_path_mounted_binding(self, api_key_client, workspace, create_user):
        mounted = make_project(workspace, create_user, identifier="MNT", name="Mounted")
        ProjectRepositoryBinding.objects.create(
            project=mounted,
            workspace=workspace,
            provider="gitlab",
            host="git.example.com",
            external_repository_id="7",
            full_name="group/repo",
            clone_url="https://git.example.com/gitlab/group/repo.git",
            base_ref="main",
        )
        root = make_project(workspace, create_user, identifier="ROOT", name="Root")
        bind(root, full_name="group/repo", host="git.example.com", external_id="8")

        found = api_key_client.get(LOOKUP_URL, {"remote": "https://git.example.com/group/repo.git"}).json()
        assert [row["project_id"] for row in found] == [str(root.id)]
        mounted_found = api_key_client.get(
            LOOKUP_URL, {"remote": "https://git.example.com/gitlab/group/repo.git"}
        ).json()
        assert [row["project_id"] for row in mounted_found] == [str(mounted.id)]
        # A scheme-less host/path remote carries the full path like an HTTP(S) one.
        bare = api_key_client.get(LOOKUP_URL, {"remote": "git.example.com/group/repo.git"}).json()
        assert [row["project_id"] for row in bare] == [str(root.id)]
        # An SSH remote omits the mount path, so the namespace matches both.
        ssh = api_key_client.get(LOOKUP_URL, {"remote": "git@git.example.com:group/repo.git"}).json()
        assert sorted(row["project_id"] for row in ssh) == sorted([str(root.id), str(mounted.id)])

    @pytest.mark.django_db
    def test_a_very_long_remote_path_is_handled(self, api_key_client, workspace, create_user):
        bind(make_project(workspace, create_user))

        remote = "https://github.com/" + "a/" * 1500 + "plane-mini/api.git"
        response = api_key_client.get(LOOKUP_URL, {"remote": remote})

        assert response.status_code == status.HTTP_200_OK
        assert response.json() == []

    @pytest.mark.django_db
    def test_archived_project_is_hidden(self, api_key_client, workspace, create_user):
        bind(make_project(workspace, create_user, archived_at=timezone.now()))

        assert api_key_client.get(LOOKUP_URL, {"remote": "github.com/plane-mini/api"}).json() == []

    @pytest.mark.django_db
    def test_removed_binding_is_hidden(self, api_key_client, workspace, create_user):
        binding = bind(make_project(workspace, create_user))
        binding.delete()

        assert api_key_client.get(LOOKUP_URL, {"remote": "github.com/plane-mini/api"}).json() == []

    @pytest.mark.django_db
    def test_project_in_a_second_workspace_is_listed(self, api_key_client, workspace, create_user):
        other = Workspace.objects.create(name="Other", owner=create_user, slug="other-workspace")
        WorkspaceMember.objects.create(workspace=other, member=create_user, role=15)
        bind(make_project(workspace, create_user, identifier="AAA", name="First"))
        bind(make_project(other, create_user, identifier="BBB", name="Second"), external_id="2")

        body = api_key_client.get(LOOKUP_URL, {"remote": "github.com/plane-mini/api"}).json()

        assert [(row["workspace_slug"], row["identifier"]) for row in body] == [
            ("other-workspace", "BBB"),
            ("test-workspace", "AAA"),
        ]

    @pytest.mark.django_db
    def test_repository_in_two_projects_returns_both(self, api_key_client, workspace, create_user):
        bind(make_project(workspace, create_user, identifier="AAA", name="First"))
        bind(make_project(workspace, create_user, identifier="BBB", name="Second"))

        body = api_key_client.get(LOOKUP_URL, {"remote": "github.com/plane-mini/api"}).json()

        assert [row["identifier"] for row in body] == ["AAA", "BBB"]

    @pytest.mark.django_db
    def test_two_bindings_of_one_project_list_it_once(self, api_key_client, workspace, create_user):
        project = make_project(workspace, create_user)
        bind(project)
        bind(project, external_id="2")

        body = api_key_client.get(LOOKUP_URL, {"remote": "github.com/plane-mini/api"}).json()

        assert len(body) == 1

    @pytest.mark.django_db
    def test_requires_a_valid_key(self, api_client):
        assert api_client.get(LOOKUP_URL, {"remote": "github.com/a/b"}).status_code == status.HTTP_401_UNAUTHORIZED


@pytest.mark.contract
class TestUserWorkspaces:
    @pytest.mark.django_db
    def test_lists_only_active_memberships_with_slug_and_name(self, api_key_client, workspace, create_user):
        left = Workspace.objects.create(name="Left", owner=create_user, slug="left-workspace")
        WorkspaceMember.objects.create(workspace=left, member=create_user, role=15, is_active=False)
        stranger = User.objects.create(email="stranger@plane.so", username="stranger")
        foreign = Workspace.objects.create(name="Foreign", owner=stranger, slug="foreign-workspace")
        WorkspaceMember.objects.create(workspace=foreign, member=stranger, role=20)

        response = api_key_client.get(WORKSPACES_URL)

        assert response.status_code == status.HTTP_200_OK
        assert response.json() == [{"slug": "test-workspace", "name": "Test Workspace"}]

    @pytest.mark.django_db
    def test_orders_by_name(self, api_key_client, workspace, create_user):
        first = Workspace.objects.create(name="Alpha", owner=create_user, slug="alpha-workspace")
        WorkspaceMember.objects.create(workspace=first, member=create_user, role=15)

        names = [row["name"] for row in api_key_client.get(WORKSPACES_URL).json()]

        assert names == ["Alpha", "Test Workspace"]

    @pytest.mark.django_db
    def test_requires_a_valid_key(self, api_client):
        assert api_client.get(WORKSPACES_URL).status_code == status.HTTP_401_UNAUTHORIZED
