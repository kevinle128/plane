# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import threading
import time
from datetime import timedelta

import pytest
from django.db import connection as db_connection
from django.utils import timezone
from rest_framework import status

from plane.agent.services import git_connection
from plane.agent.services.git_connection import primary_binding
from plane.app.views.project import repository as repository_view
from plane.bgtasks.deletion_task import soft_delete_related_objects
from plane.db.models import (
    AgentGitRepository,
    AgentRun,
    Project,
    ProjectMember,
    ProjectRepositoryBinding,
    Workspace,
    WorkspaceMember,
)
from plane.tests.agent_git_fixtures import (
    repository_ref,
    client_for_user,
    make_catalog,
    make_workspace_user,
    repositories_url,
)
from plane.tests.agent_run_fixtures import create_run, make_project


@pytest.fixture(autouse=True)
def provider_serves_catalog(fake_http):
    """Binding reads the repository from the provider; the fake serves the rows each test created."""
    return fake_http


def project_url(workspace, project, binding_id=None):
    base = f"/api/workspaces/{workspace.slug}/projects/{project.id}/repositories/"
    return f"{base}{binding_id}/" if binding_id else base


def add(client, workspace, project, repository, **extra):
    return client.post(project_url(workspace, project), {**repository_ref(repository), **extra}, format="json")


def project_with_member(workspace, user, identifier, role):
    project = make_project(workspace, make_workspace_user(workspace, 20), identifier=identifier)
    ProjectMember.objects.create(project=project, member=user, workspace=workspace, role=role)
    return project


@pytest.fixture
def repos(workspace, create_user):
    _, _, rows = make_catalog(
        workspace,
        create_user,
        repositories=[(601, "plane-mini/api"), (602, "plane-mini/web"), (603, "plane-mini/docs")],
    )
    return rows


@pytest.fixture
def project(workspace, create_user):
    return make_project(workspace, create_user, identifier="PRJ")


@pytest.mark.contract
class TestListRepositories:
    @pytest.mark.django_db
    def test_empty_project_lists_nothing(self, session_client, workspace, project, mock_celery):
        response = session_client.get(project_url(workspace, project))

        assert response.status_code == status.HTTP_200_OK
        assert response.data == []

    @pytest.mark.django_db
    def test_list_is_ordered_by_the_time_added_and_describes_each_binding(
        self, session_client, workspace, project, repos, mock_celery
    ):
        first = add(session_client, workspace, project, repos[1])
        second = add(session_client, workspace, project, repos[0])
        ProjectRepositoryBinding.objects.filter(pk=first.data["id"]).update(
            created_at=timezone.now() - timedelta(hours=1)
        )

        response = session_client.get(project_url(workspace, project))

        assert [item["full_name"] for item in response.data] == ["plane-mini/web", "plane-mini/api"]
        item = response.data[0]
        assert item["id"] == first.data["id"] == str(ProjectRepositoryBinding.objects.get(pk=item["id"]).id)
        assert item["provider"] == "github"
        assert item["web_url"] == "https://github.com/plane-mini/web"
        assert item["default_branch"] == "main"
        assert item["base_ref"] == "main"
        assert item["availability"] == {"available": True, "reason": ""}
        assert item["is_private"] is True
        assert item["also_in"] == []
        assert second.status_code == status.HTTP_201_CREATED

    @pytest.mark.django_db
    def test_guest_member_can_read(self, workspace, create_user, project, repos, mock_celery):
        guest = make_workspace_user(workspace, 5)
        ProjectMember.objects.create(project=project, member=guest, workspace=workspace, role=5)

        response = client_for_user(guest).get(project_url(workspace, project))

        assert response.status_code == status.HTTP_200_OK

    @pytest.mark.django_db
    def test_non_member_cannot_read(self, member_client, workspace, project, mock_celery):
        response = member_client.get(project_url(workspace, project))

        assert response.status_code == status.HTTP_403_FORBIDDEN

    @pytest.mark.django_db
    def test_also_in_lists_only_projects_the_caller_belongs_to(
        self, session_client, workspace, create_user, project, repos, mock_celery
    ):
        visible = make_project(workspace, create_user, identifier="VIS")
        secret = make_project(workspace, make_workspace_user(workspace, 20), identifier="SEC")
        inactive = make_project(workspace, create_user, identifier="OFF")
        ProjectMember.objects.filter(project=inactive, member=create_user).update(is_active=False)
        add(session_client, workspace, project, repos[0])
        for other in (visible, secret, inactive):
            ProjectRepositoryBinding.objects.create(
                project=other,
                workspace=workspace,
                provider="github",
                host="github.com",
                external_repository_id="601",
                full_name="plane-mini/api",
                clone_url="https://github.com/plane-mini/api.git",
                base_ref="main",
            )

        response = session_client.get(project_url(workspace, project))

        assert response.data[0]["also_in"] == [{"id": str(visible.id), "name": visible.name, "identifier": "VIS"}]

    @pytest.mark.django_db
    def test_removed_binding_is_not_listed(self, session_client, workspace, project, repos, mock_celery):
        created = add(session_client, workspace, project, repos[0])
        session_client.delete(project_url(workspace, project, created.data["id"]))

        response = session_client.get(project_url(workspace, project))

        assert response.data == []

    @pytest.mark.django_db
    def test_soft_deleted_project_hides_bindings_before_cleanup(
        self, session_client, workspace, project, repos, mock_celery
    ):
        created = add(session_client, workspace, project, repos[0])
        # Only the project row is marked deleted; memberships and bindings wait for the async cleanup.
        Project.all_objects.filter(pk=project.pk).update(deleted_at=timezone.now())

        listed = session_client.get(project_url(workspace, project))
        removed = session_client.delete(project_url(workspace, project, created.data["id"]))

        assert listed.data == []
        assert removed.status_code == status.HTTP_404_NOT_FOUND
        assert ProjectRepositoryBinding.objects.filter(pk=created.data["id"], deleted_at__isnull=True).exists()


@pytest.mark.contract
class TestAddRepository:
    @pytest.mark.django_db
    def test_add_copies_the_catalog_row_and_uses_the_default_branch(
        self, session_client, workspace, project, repos, mock_celery
    ):
        response = add(session_client, workspace, project, repos[0], base_ref="release/9", full_name="evil/repo")

        assert response.status_code == status.HTTP_201_CREATED, response.data
        binding = ProjectRepositoryBinding.objects.get(pk=response.data["id"])
        assert binding.project_id == project.id
        assert (binding.provider, binding.host, binding.external_repository_id) == ("github", "github.com", "601")
        assert binding.full_name == "plane-mini/api"
        assert binding.base_ref == "main"
        assert response.data["full_name"] == "plane-mini/api"

    @pytest.mark.django_db
    def test_two_repositories_in_one_project(self, session_client, workspace, project, repos, mock_celery):
        assert add(session_client, workspace, project, repos[0]).status_code == status.HTTP_201_CREATED
        assert add(session_client, workspace, project, repos[1]).status_code == status.HTTP_201_CREATED

        assert ProjectRepositoryBinding.objects.filter(project=project).count() == 2

    @pytest.mark.django_db
    def test_one_repository_in_two_projects(self, session_client, workspace, create_user, project, repos, mock_celery):
        other = make_project(workspace, create_user, identifier="OTH")

        first = add(session_client, workspace, project, repos[0])
        second = add(session_client, workspace, other, repos[0])

        assert (first.status_code, second.status_code) == (201, 201)
        assert second.data["also_in"] == [{"id": str(project.id), "name": project.name, "identifier": "PRJ"}]

    @pytest.mark.django_db
    def test_same_repository_twice_in_one_project_returns_409(
        self, session_client, workspace, project, repos, mock_celery
    ):
        add(session_client, workspace, project, repos[0])

        response = add(session_client, workspace, project, repos[0])

        assert response.status_code == status.HTTP_409_CONFLICT
        assert response.data == {"error": "repository_already_in_project", "provider": "github"}
        assert ProjectRepositoryBinding.objects.filter(project=project).count() == 1

    @pytest.mark.django_db
    def test_removed_repository_can_be_added_again(self, session_client, workspace, project, repos, mock_celery):
        created = add(session_client, workspace, project, repos[0])
        session_client.delete(project_url(workspace, project, created.data["id"]))

        response = add(session_client, workspace, project, repos[0])

        assert response.status_code == status.HTTP_201_CREATED

    @pytest.mark.django_db(transaction=True)
    def test_concurrent_adds_of_one_repository_give_one_201_and_one_409(
        self, workspace, create_user, repos, mock_celery, monkeypatch
    ):
        project = make_project(workspace, create_user, identifier="RAC")
        # Both requests pass the duplicate pre-check before either inserts, so the
        # loser can only get its 409 from the database constraint handler.
        after_precheck = threading.Barrier(2)
        real_resolve = git_connection.resolve_binding_request

        def resolve_then_wait(*args, **kwargs):
            fields = real_resolve(*args, **kwargs)
            after_precheck.wait(timeout=30)
            return fields

        monkeypatch.setattr(git_connection, "resolve_binding_request", resolve_then_wait)
        results = []
        errors = []

        def run():
            try:
                client = client_for_user(create_user)
                response = add(client, workspace, project, repos[0])
                results.append((response.status_code, response.data))
            except Exception as exc:  # surfaced through the errors list
                errors.append(exc)
            finally:
                db_connection.close()

        threads = [threading.Thread(target=run) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)
            assert not thread.is_alive()

        assert not errors, errors
        assert sorted(code for code, _ in results) == [201, 409]
        conflict = next(data for code, data in results if code == 409)
        assert conflict == {"error": "repository_already_in_project", "provider": "github"}
        assert ProjectRepositoryBinding.objects.filter(project=project).count() == 1

    @pytest.mark.django_db
    def test_project_deleted_during_add_returns_404_and_saves_nothing(
        self, session_client, workspace, project, repos, mock_celery, monkeypatch
    ):
        real_resolve = git_connection.resolve_binding_request

        def resolve_then_delete(*args, **kwargs):
            fields = real_resolve(*args, **kwargs)
            # The project is soft-deleted after the first lookup and before the insert.
            Project.all_objects.filter(pk=project.pk).update(deleted_at=timezone.now())
            return fields

        monkeypatch.setattr(git_connection, "resolve_binding_request", resolve_then_delete)

        response = add(session_client, workspace, project, repos[0])

        assert response.status_code == status.HTTP_404_NOT_FOUND
        assert not ProjectRepositoryBinding.objects.filter(project_id=project.id).exists()

    @pytest.mark.django_db(transaction=True)
    def test_project_delete_waits_for_a_locked_add_and_cleanup_removes_its_binding(
        self, workspace, create_user, repos, mock_celery, monkeypatch
    ):
        project = make_project(workspace, create_user, identifier="LCK")
        locked = threading.Event()
        delete_started = threading.Event()
        events = []
        real_binding_items = repository_view._binding_items

        def binding_items_while_locked(*args, **kwargs):
            # Runs inside the add transaction, after the project row is locked and the binding inserted.
            locked.set()
            delete_started.wait(timeout=30)
            # Give an unblocked delete time to finish first, so a missing lock fails the order check.
            time.sleep(0.5)
            events.append("add")
            return real_binding_items(*args, **kwargs)

        monkeypatch.setattr(repository_view, "_binding_items", binding_items_while_locked)
        results = []
        errors = []

        def run():
            try:
                response = add(client_for_user(create_user), workspace, project, repos[0])
                results.append(response.status_code)
            except Exception as exc:  # surfaced through the errors list
                errors.append(exc)
            finally:
                db_connection.close()

        thread = threading.Thread(target=run)
        thread.start()
        assert locked.wait(timeout=30)
        delete_started.set()
        # The soft delete runs on this thread's own connection and must block on the row lock.
        Project.objects.filter(pk=project.pk).delete()
        events.append("delete")
        thread.join(timeout=60)
        assert not thread.is_alive()

        assert not errors, errors
        assert results == [status.HTTP_201_CREATED]
        assert events == ["add", "delete"]
        soft_delete_related_objects("db", "project", project.pk)
        assert not ProjectRepositoryBinding.objects.filter(project_id=project.id).exists()

    @pytest.mark.django_db
    @pytest.mark.parametrize("default_branch", ["", "bad..branch", "-x"])
    def test_repository_without_a_usable_default_branch_returns_400(
        self, default_branch, session_client, workspace, project, repos, mock_celery
    ):
        AgentGitRepository.objects.filter(pk=repos[0].pk).update(default_branch=default_branch)

        response = add(session_client, workspace, project, repos[0])

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert response.data["error"] == "invalid_default_branch"
        assert not ProjectRepositoryBinding.objects.filter(project=project).exists()

    @pytest.mark.django_db
    def test_unknown_repository_returns_404_and_malformed_id_returns_400(
        self, session_client, workspace, project, repos, mock_celery
    ):
        missing = session_client.post(
            project_url(workspace, project),
            {"account_id": "00000000-0000-0000-0000-000000000000", "external_id": "plane-mini/api"},
            format="json",
        )
        malformed = session_client.post(
            project_url(workspace, project), {"account_id": "nope", "external_id": "plane-mini/api"}, format="json"
        )
        empty = session_client.post(project_url(workspace, project), {}, format="json")

        assert (missing.status_code, malformed.status_code, empty.status_code) == (404, 400, 400)

    @pytest.mark.django_db
    def test_catalog_row_of_another_workspace_returns_404(
        self, session_client, workspace, create_user, project, mock_celery
    ):
        other_workspace = Workspace.objects.create(name="Other", slug="other-ws", owner=create_user)
        _, _, rows = make_catalog(other_workspace, create_user, repositories=[(901, "x/y")])

        response = add(session_client, workspace, project, rows[0])

        assert response.status_code == status.HTTP_404_NOT_FOUND

    @pytest.mark.django_db
    def test_project_member_cannot_add(self, workspace, create_user, repos, mock_celery):
        member = make_workspace_user(workspace, 15)
        project = project_with_member(workspace, member, "MEM", role=15)

        response = add(client_for_user(member), workspace, project, repos[0])

        assert response.status_code == status.HTTP_403_FORBIDDEN
        assert not ProjectRepositoryBinding.objects.exists()

    @pytest.mark.django_db
    def test_workspace_admin_outside_the_project_cannot_add(self, workspace, create_user, repos, mock_celery):
        project = make_project(workspace, make_workspace_user(workspace, 20), identifier="OUT")

        response = add(client_for_user(create_user), workspace, project, repos[0])

        assert response.status_code == status.HTTP_403_FORBIDDEN

    @pytest.mark.django_db
    def test_inactive_project_admin_cannot_add(
        self, session_client, workspace, create_user, project, repos, mock_celery
    ):
        ProjectMember.objects.filter(project=project, member=create_user).update(is_active=False)

        response = add(session_client, workspace, project, repos[0])

        assert response.status_code == status.HTTP_403_FORBIDDEN

    @pytest.mark.django_db
    def test_project_admin_with_inactive_workspace_membership_cannot_add(
        self, workspace, create_user, repos, mock_celery
    ):
        admin = make_workspace_user(workspace, 15)
        project = project_with_member(workspace, admin, "INA", role=20)
        WorkspaceMember.objects.filter(member=admin, workspace=workspace).update(is_active=False)

        response = add(client_for_user(admin), workspace, project, repos[0])

        assert response.status_code == status.HTTP_403_FORBIDDEN


@pytest.mark.contract
class TestRemoveRepository:
    @pytest.mark.django_db
    def test_remove_soft_deletes_the_binding_and_keeps_the_run_snapshot(self, session_client, run_setup, mock_celery):
        run = create_run(session_client, run_setup)
        url = project_url(run_setup.workspace, run_setup.project, run_setup.binding.id)

        response = session_client.delete(url)

        assert response.status_code == status.HTTP_204_NO_CONTENT
        assert ProjectRepositoryBinding.all_objects.get(pk=run_setup.binding.pk).deleted_at is not None
        run.refresh_from_db()
        assert run.full_name == run_setup.binding.full_name
        assert AgentRun.objects.filter(pk=run.pk).exists()

    @pytest.mark.django_db
    def test_binding_of_another_project_returns_404(
        self, session_client, workspace, create_user, project, repos, mock_celery
    ):
        other = make_project(workspace, create_user, identifier="OTH")
        foreign = add(session_client, workspace, other, repos[0])

        response = session_client.delete(project_url(workspace, project, foreign.data["id"]))

        assert response.status_code == status.HTTP_404_NOT_FOUND
        assert ProjectRepositoryBinding.objects.filter(pk=foreign.data["id"]).exists()

    @pytest.mark.django_db
    def test_project_member_cannot_remove(self, session_client, workspace, create_user, project, repos, mock_celery):
        member = make_workspace_user(workspace, 15)
        ProjectMember.objects.create(project=project, member=member, workspace=workspace, role=15)
        created = add(session_client, workspace, project, repos[0])

        response = client_for_user(member).delete(project_url(workspace, project, created.data["id"]))

        assert response.status_code == status.HTTP_403_FORBIDDEN
        assert ProjectRepositoryBinding.objects.filter(pk=created.data["id"]).exists()

    @pytest.mark.django_db
    def test_workspace_admin_outside_the_project_cannot_remove(
        self, session_client, workspace, project, repos, mock_celery
    ):
        created = add(session_client, workspace, project, repos[0])
        outsider = make_workspace_user(workspace, 20)

        response = client_for_user(outsider).delete(project_url(workspace, project, created.data["id"]))

        assert response.status_code == status.HTTP_403_FORBIDDEN

    @pytest.mark.django_db
    def test_removing_twice_returns_404(self, session_client, workspace, project, repos, mock_celery):
        created = add(session_client, workspace, project, repos[0])
        url = project_url(workspace, project, created.data["id"])
        session_client.delete(url)

        assert session_client.delete(url).status_code == status.HTTP_404_NOT_FOUND


@pytest.mark.contract
class TestCatalogForProject:
    @pytest.mark.django_db
    def test_exclude_project_hides_its_repositories_and_counts_them(
        self, session_client, workspace, project, repos, mock_celery
    ):
        add(session_client, workspace, project, repos[0])

        response = session_client.get(repositories_url(workspace.slug), {"exclude_project": str(project.id)})

        assert response.status_code == status.HTTP_200_OK
        assert [row["full_name"] for row in response.data["results"]] == ["plane-mini/docs", "plane-mini/web"]
        assert response.data["excluded_count"] == 1

    @pytest.mark.django_db
    def test_catalog_without_exclude_project_has_no_count(self, session_client, workspace, repos, mock_celery):
        response = session_client.get(repositories_url(workspace.slug))

        assert "excluded_count" not in response.data
        assert len(response.data["results"]) == 3

    @pytest.mark.django_db
    def test_excluded_count_covers_the_whole_catalog_not_the_search(
        self, session_client, workspace, project, repos, mock_celery
    ):
        add(session_client, workspace, project, repos[0])
        add(session_client, workspace, project, repos[1])

        response = session_client.get(
            repositories_url(workspace.slug), {"exclude_project": str(project.id), "search": "docs"}
        )

        assert [row["full_name"] for row in response.data["results"]] == ["plane-mini/docs"]
        assert response.data["excluded_count"] == 2

    @pytest.mark.django_db
    def test_load_more_after_a_page_with_only_bound_repositories(
        self, session_client, workspace, create_user, project, mock_celery, monkeypatch
    ):
        from plane.agent.git_providers import github

        monkeypatch.setattr(github, "PAGE_SIZE", 2)
        _, _, rows = make_catalog(workspace, create_user, repositories=[(i, f"plane-mini/r{i}") for i in range(1, 5)])
        add(session_client, workspace, project, rows[0])
        add(session_client, workspace, project, rows[1])

        first = session_client.get(repositories_url(workspace.slug), {"exclude_project": str(project.id)})
        second = session_client.get(
            repositories_url(workspace.slug), {"exclude_project": str(project.id), "cursor": first.data["next_cursor"]}
        )

        names = [row["full_name"] for row in first.data["results"] + second.data["results"]]
        assert first.data["results"] == []
        assert names == ["plane-mini/r3", "plane-mini/r4"]
        assert second.data["next_cursor"] is None
        assert first.data["excluded_count"] == 2

    @pytest.mark.django_db
    def test_exclude_project_requires_active_membership(
        self, session_client, member_client, workspace, create_user, project, repos, mock_celery
    ):
        assert (
            member_client.get(repositories_url(workspace.slug), {"exclude_project": str(project.id)}).status_code
            == status.HTTP_403_FORBIDDEN
        )
        ProjectMember.objects.filter(project=project, member=create_user).update(is_active=False)
        assert (
            session_client.get(repositories_url(workspace.slug), {"exclude_project": str(project.id)}).status_code
            == status.HTTP_403_FORBIDDEN
        )

    @pytest.mark.django_db
    def test_exclude_project_of_another_workspace_is_forbidden(
        self, session_client, workspace, create_user, repos, mock_celery
    ):
        other_workspace = Workspace.objects.create(name="Other", slug="other-ws", owner=create_user)
        WorkspaceMember.objects.create(workspace=other_workspace, member=create_user, role=20)
        foreign = make_project(other_workspace, create_user, identifier="FOR")

        response = session_client.get(repositories_url(workspace.slug), {"exclude_project": str(foreign.id)})

        assert response.status_code == status.HTTP_403_FORBIDDEN

    @pytest.mark.django_db
    def test_malformed_exclude_project_returns_400(self, session_client, workspace, repos, mock_celery):
        response = session_client.get(repositories_url(workspace.slug), {"exclude_project": "nope"})

        assert response.status_code == status.HTTP_400_BAD_REQUEST

    @pytest.mark.django_db
    def test_bound_projects_skip_projects_of_other_workspaces_and_secret_projects(
        self, session_client, workspace, create_user, project, repos, mock_celery
    ):
        add(session_client, workspace, project, repos[0])
        secret = make_project(workspace, make_workspace_user(workspace, 20), identifier="SEC")
        other_workspace = Workspace.objects.create(name="Other", slug="other-ws", owner=create_user)
        foreign = make_project(other_workspace, create_user, identifier="FOR")
        for target, ws in ((secret, workspace), (foreign, other_workspace)):
            ProjectRepositoryBinding.objects.create(
                project=target,
                workspace=ws,
                provider="github",
                host="github.com",
                external_repository_id="601",
                full_name="plane-mini/api",
                clone_url="x",
                base_ref="main",
            )

        response = session_client.get(repositories_url(workspace.slug))

        by_name = {row["full_name"]: row for row in response.data["results"]}
        assert [p["identifier"] for p in by_name["plane-mini/api"]["bound_projects"]] == ["PRJ"]

    @pytest.mark.django_db
    def test_row_without_a_usable_default_branch_is_unavailable(self, session_client, workspace, repos, mock_celery):
        AgentGitRepository.objects.filter(pk=repos[0].pk).update(default_branch="")

        response = session_client.get(repositories_url(workspace.slug))

        by_name = {row["full_name"]: row for row in response.data["results"]}
        assert by_name["plane-mini/api"]["available"] is False
        assert by_name["plane-mini/web"]["available"] is True


@pytest.mark.contract
class TestPrimaryBinding:
    @pytest.mark.django_db
    def test_picks_the_earliest_active_binding(self, session_client, workspace, project, repos, mock_celery):
        later = add(session_client, workspace, project, repos[0])
        earlier = add(session_client, workspace, project, repos[1])
        ProjectRepositoryBinding.objects.filter(pk=earlier.data["id"]).update(
            created_at=timezone.now() - timedelta(days=1)
        )

        assert str(primary_binding(project.id).id) == earlier.data["id"]

        session_client.delete(project_url(workspace, project, earlier.data["id"]))

        assert str(primary_binding(project.id).id) == later.data["id"]

    @pytest.mark.django_db
    def test_project_without_bindings_has_none(self, project):
        assert primary_binding(project.id) is None

    @pytest.mark.django_db
    def test_run_uses_the_earliest_binding_of_a_project_with_several(
        self, session_client, run_setup, repos, mock_celery
    ):
        add(session_client, run_setup.workspace, run_setup.project, repos[0])
        ProjectRepositoryBinding.objects.filter(pk=run_setup.binding.pk).update(
            created_at=timezone.now() - timedelta(days=1)
        )

        run = create_run(session_client, run_setup)

        assert run.full_name == run_setup.binding.full_name


@pytest.mark.contract
@pytest.mark.django_db
class TestLiveRepositorySelection:
    @pytest.mark.parametrize("provider", ["github", "gitlab"])
    def test_search_and_add_store_only_the_selected_repository(
        self, provider, session_client, workspace, create_user, project, fake_http, mock_celery
    ):
        from types import SimpleNamespace

        from plane.tests.agent_git_fakes import gitlab_json, json_response
        from plane.tests.agent_git_fixtures import github_repository, github_search_page

        host = "github.com" if provider == "github" else "git.example.com"
        _, account, _ = make_catalog(workspace, create_user, provider=provider, host=host)
        path = f"{account.login}/api"
        if provider == "github":
            item = github_repository(701, path)
            other = github_repository(702, f"{account.login}/api-tools")
            fake_http.add("GET", "/search/repositories", github_search_page(item, other))
            fake_http.add("GET", f"/repos/{path}", json_response(200, item))
        else:
            path = f"{account.login}/tools/api"
            item = gitlab_json(
                SimpleNamespace(
                    external_id="701",
                    full_name=path,
                    owner_login=f"{account.login}/tools",
                    private=True,
                    default_branch="main",
                    clone_url=f"https://{host}/{path}.git",
                    web_url=f"https://{host}/{path}",
                )
            )
            other = {**item, "id": 702, "path_with_namespace": f"{account.login}/api-tools"}
            fake_http.add("GET", f"/api/v4/groups/{account.external_id}/projects", json_response(200, [item, other]))
            fake_http.add("GET", "/api/v4/projects/701", json_response(200, item))

        listed = session_client.get(repositories_url(workspace.slug), {"search": "api"})

        assert listed.status_code == 200, listed.data
        first, _ = listed.data["results"]
        assert first["full_name"] == path
        assert not AgentGitRepository.objects.exists()
        assert not ProjectRepositoryBinding.objects.exists()

        added = session_client.post(
            project_url(workspace, project), {key: first[key] for key in ("account_id", "external_id")}, format="json"
        )

        assert added.status_code == 201, added.data
        row = AgentGitRepository.objects.get()
        binding = ProjectRepositoryBinding.objects.get()
        assert (row.account_id, row.external_id, row.full_name) == (account.id, "701", path)
        assert (binding.account_id, binding.external_repository_id, binding.project_id) == (
            account.id,
            "701",
            project.id,
        )

    @pytest.mark.parametrize("provider", ["github", "gitlab"])
    def test_add_refuses_a_provider_response_outside_the_configured_scope(
        self, provider, session_client, workspace, create_user, project, fake_http, mock_celery
    ):
        from plane.tests.agent_git_fakes import json_response
        from plane.tests.agent_git_fixtures import github_repository

        host = "github.com" if provider == "github" else "git.example.com"
        _, account, _ = make_catalog(workspace, create_user, provider=provider, host=host)
        if provider == "github":
            external_id = f"{account.login}/api"
            fake_http.add("GET", f"/repos/{external_id}", json_response(200, github_repository(701, "outside/api")))
        else:
            external_id = "701"
            fake_http.add(
                "GET",
                "/api/v4/projects/701",
                json_response(
                    200,
                    {
                        "id": 701,
                        "path_with_namespace": f"{account.login}-outside/api",
                        "http_url_to_repo": f"https://{host}/outside/api.git",
                    },
                ),
            )

        response = session_client.post(
            project_url(workspace, project), {"account_id": str(account.id), "external_id": external_id}, format="json"
        )

        assert response.status_code == 404, response.data
        assert response.data["error"] == "repository_not_found"
        assert not AgentGitRepository.objects.exists()
        assert not ProjectRepositoryBinding.objects.exists()
