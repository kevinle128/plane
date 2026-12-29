# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import logging
import threading

import pytest
from django.db import connection as db_connection
from rest_framework import status

from plane.agent.git_providers.base import ProviderError
from plane.agent.services import git_connection, gitlab_connection
from plane.agent.services.git_connection import binding_availability, encrypt_secret
from plane.db.models import (
    AgentGitAccount,
    AgentGitConnection,
    AgentGitRepository,
    ProjectRepositoryBinding,
    Workspace,
    WorkspaceMember,
)
from plane.tests.agent_git_fakes import json_response
from plane.tests.agent_git_fixtures import (
    GITLAB_HOST,
    GITLAB_TOKEN,
    accounts_url,
    add_gitlab_connect_routes,
    add_gitlab_group_routes,
    expire_connection_token,
    gitlab_connect_payload,
    gitlab_connection_url,
    gitlab_fixture,
    gitlab_path,
    make_catalog,
    project_payload,
    projects_url,
    repositories_url,
    repository_ref,
)
from plane.tests.agent_run_fixtures import (
    RunSetup,
    claim_run,
    connected_agent,
    create_run,
    make_issue,
    worker_run_url,
)


def two_groups(workspace, user):
    """Two attached groups on one connection, as ``(account, repository)`` in the order that search reads them."""
    groups = []
    for external_id, full_name in ((101, "platform/api"), (202, "data/etl")):
        connection, account, rows = make_catalog(
            workspace, user, provider="gitlab", host=GITLAB_HOST, repositories=[(external_id, full_name)]
        )
        groups.append((account, rows[0]))
    connection.access_token = encrypt_secret(GITLAB_TOKEN, "gitlab")
    connection.save()
    return sorted(groups, key=lambda group: group[0].id)


def bind(session_client, workspace, row, identifier):
    response = session_client.post(
        projects_url(workspace.slug), project_payload(identifier, identifier, repository_ref(row)), format="json"
    )
    assert response.status_code == status.HTTP_201_CREATED, response.data
    return ProjectRepositoryBinding.objects.select_related("project").get(project_id=response.data["id"])


def search_all(session_client, workspace, **params):
    names, cursor = [], None
    for _ in range(5):
        response = session_client.get(
            repositories_url(workspace.slug), {**params, **({"cursor": cursor} if cursor else {})}
        )
        assert response.status_code == status.HTTP_200_OK, response.data
        names += [row["full_name"] for row in response.data["results"]]
        cursor = response.data["next_cursor"]
        if not cursor:
            return names
    raise AssertionError("search never ended")


def connect(session_client, workspace, fake_http):
    """Connect through the API; the token user is the bot of the group ``platform`` (ID 19)."""
    add_gitlab_connect_routes(fake_http)
    response = session_client.post(gitlab_connection_url(workspace.slug), gitlab_connect_payload(), format="json")
    assert response.status_code == status.HTTP_201_CREATED, response.data
    fake_http.calls.clear()
    return AgentGitConnection.objects.get(workspace=workspace, provider="gitlab")


def add_group(client, workspace, group_path=None, body=None):
    body = {"group_path": group_path} if body is None else body
    return client.post(accounts_url(workspace.slug, provider="gitlab"), body, format="json")


def remove_group(client, workspace, account):
    return client.delete(accounts_url(workspace.slug, provider="gitlab", account_id=account.id))


def bound_repository(session_client, workspace, account, external_id=101, identifier="API"):
    row = AgentGitRepository.objects.create(
        account=account,
        workspace=workspace,
        provider="gitlab",
        external_id=str(external_id),
        full_name=f"{account.login}/api",
        owner_login=account.login,
        default_branch="main",
        clone_url=f"https://{GITLAB_HOST}/{account.login}/api.git",
    )
    return bind(session_client, workspace, row, identifier)


def states(connection):
    return dict(AgentGitAccount.objects.filter(connection=connection).values_list("login", "state"))


def stored(connection):
    connection.refresh_from_db()
    return connection.status, connection.last_error, connection.access_token


@pytest.mark.contract
class TestGitlabAddGroup:
    @pytest.mark.django_db
    def test_second_group_is_checked_with_the_stored_token_and_attached(
        self, session_client, workspace, fake_http, mock_celery, agent_caplog
    ):
        connection = connect(session_client, workspace, fake_http)
        add_gitlab_group_routes(fake_http, "data", 20)

        response = add_group(session_client, workspace, "data")

        assert response.status_code == status.HTTP_201_CREATED, response.data
        assert (response.data["login"], response.data["state"]) == ("data", "attached")
        assert states(connection) == {"platform": "attached", "data": "attached"}
        assert [call["path"] for call in fake_http.calls] == [
            "/api/v4/groups/data",
            "/api/v4/groups/20/members/all/77",
        ]
        assert fake_http.calls[0]["params"] == {"with_projects": "false"}
        assert {call["headers"]["PRIVATE-TOKEN"] for call in fake_http.calls} == {GITLAB_TOKEN}
        assert GITLAB_TOKEN not in response.content.decode()
        assert all(GITLAB_TOKEN not in record.getMessage() for record in agent_caplog.records)

    @pytest.mark.django_db
    def test_nested_group_path_is_url_encoded(self, session_client, workspace, fake_http, mock_celery):
        connect(session_client, workspace, fake_http)
        add_gitlab_group_routes(fake_http, "platform/tools", 21)

        response = add_group(session_client, workspace, " /platform/tools/ ")

        assert response.status_code == status.HTTP_201_CREATED, response.data
        assert fake_http.calls[0]["path"] == "/api/v4/groups/platform%2Ftools"

    @pytest.mark.django_db
    @pytest.mark.parametrize(
        "body",
        [{"other": "x"}, {"group_path": ""}, {"group_path": "  "}, {"group_path": " / "}, {"group_path": 5}],
        ids=["missing", "empty", "blank", "only-slash", "not-text"],
    )
    def test_group_path_is_required(self, body, session_client, workspace, fake_http, mock_celery):
        connect(session_client, workspace, fake_http)

        response = add_group(session_client, workspace, body=body)

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert response.data == {"error": "invalid_request", "provider": "gitlab"}
        assert fake_http.calls == []

    @pytest.mark.django_db
    @pytest.mark.parametrize("status_code", [404, 403], ids=["missing", "hidden"])
    def test_unknown_or_hidden_group_stores_nothing(
        self, status_code, session_client, workspace, fake_http, mock_celery
    ):
        connection = connect(session_client, workspace, fake_http)
        add_gitlab_group_routes(fake_http, "data", 20, group=json_response(status_code, {"message": "no"}))

        response = add_group(session_client, workspace, "data")

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert response.data == {"error": "gitlab_group_not_found", "provider": "gitlab"}
        assert states(connection) == {"platform": "attached"}

    @pytest.mark.django_db
    @pytest.mark.parametrize(
        "member, found",
        [
            (json_response(200, gitlab_fixture("member_reporter.json")), "Reporter"),
            (json_response(404, {"message": "404 Not found"}), "none"),
            (json_response(403, {"message": "403 Forbidden"}), "none"),
        ],
        ids=["reporter", "not-a-member", "member-list-refused"],
    )
    def test_role_below_developer_stores_nothing(
        self, member, found, session_client, workspace, fake_http, mock_celery
    ):
        connection = connect(session_client, workspace, fake_http)
        add_gitlab_group_routes(fake_http, "data", 20, member=member)

        response = add_group(session_client, workspace, "data")

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert (response.data["error"], response.data["detail"]) == ("gitlab_role_too_low", found)
        assert states(connection) == {"platform": "attached"}

    @pytest.mark.django_db
    @pytest.mark.parametrize("failing_call", ["group", "member"])
    def test_invalid_token_asks_for_a_reconnect(self, failing_call, session_client, workspace, fake_http, mock_celery):
        connection = connect(session_client, workspace, fake_http)
        rejected = json_response(401, {"message": "401 Unauthorized"})
        add_gitlab_group_routes(fake_http, "data", 20, **{failing_call: rejected})

        response = add_group(session_client, workspace, "data")

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert response.data == {"error": "gitlab_token_invalid", "provider": "gitlab"}
        assert stored(connection)[:2] == ("reconnect_required", "gitlab_token_invalid")
        assert states(connection) == {"platform": "attached"}

    @pytest.mark.django_db
    def test_invalid_old_token_does_not_stop_a_newer_token(self, session_client, workspace, fake_http, mock_celery):
        connection = connect(session_client, workspace, fake_http)
        newer = encrypt_secret("glpat-newer", "gitlab")

        def rejected_after_another_connect(call):
            AgentGitConnection.objects.filter(pk=connection.pk).update(access_token=newer)
            return json_response(401, {"message": "401 Unauthorized"})

        add_gitlab_group_routes(fake_http, "data", 20, group=rejected_after_another_connect)

        response = add_group(session_client, workspace, "data")

        assert response.status_code == status.HTTP_409_CONFLICT
        assert response.data == {"error": "gitlab_connection_changed", "provider": "gitlab"}
        assert stored(connection) == ("connected", "", newer)

    @pytest.mark.django_db
    def test_expired_stored_token_makes_no_call(self, session_client, workspace, fake_http, mock_celery):
        connection = connect(session_client, workspace, fake_http)
        expire_connection_token(connection)

        response = add_group(session_client, workspace, "data")

        assert response.status_code == status.HTTP_409_CONFLICT
        assert response.data["error"] == "provider_reconnect_required"
        assert fake_http.calls == []

    @pytest.mark.django_db
    @pytest.mark.parametrize("failing_call", ["group", "member"])
    @pytest.mark.parametrize(
        "failure, code",
        [
            (ProviderError("gitlab_url_unreachable", "gitlab", "timeout", http_status=502), "gitlab_url_unreachable"),
            (json_response(500, {"message": "500"}), "gitlab_unexpected_response"),
        ],
        ids=["timeout", "server-error"],
    )
    def test_temporary_error_leaves_the_connection_unchanged(
        self, failing_call, failure, code, session_client, workspace, fake_http, mock_celery
    ):
        connection = connect(session_client, workspace, fake_http)
        before = stored(connection)
        add_gitlab_group_routes(fake_http, "data", 20, **{failing_call: failure})

        response = add_group(session_client, workspace, "data")

        assert response.status_code == status.HTTP_502_BAD_GATEWAY
        assert response.data["error"] == code
        assert stored(connection) == before
        assert states(connection) == {"platform": "attached"}

    @pytest.mark.django_db
    @pytest.mark.parametrize("disconnected", [False, True], ids=["never-connected", "disconnected"])
    def test_without_a_connection_makes_no_call(self, disconnected, session_client, workspace, fake_http, mock_celery):
        if disconnected:
            connect(session_client, workspace, fake_http)
            session_client.delete(gitlab_connection_url(workspace.slug))

        response = add_group(session_client, workspace, "data")

        assert response.status_code == status.HTTP_409_CONFLICT
        assert response.data == {"error": "provider_disconnected", "provider": "gitlab"}
        assert fake_http.calls == []

    @pytest.mark.django_db
    @pytest.mark.parametrize("typed", ["platform", "PlatForm"])
    def test_attached_group_is_refused(self, typed, session_client, workspace, fake_http, mock_celery):
        connection = connect(session_client, workspace, fake_http)
        add_gitlab_group_routes(fake_http, typed, 19, full_path="platform")
        row = AgentGitAccount.objects.filter(connection=connection).values().get()

        response = add_group(session_client, workspace, typed)

        assert response.status_code == status.HTTP_409_CONFLICT
        assert response.data == {"error": "gitlab_group_already_attached", "provider": "gitlab"}
        assert AgentGitAccount.objects.filter(connection=connection).values().get() == row

    @pytest.mark.django_db
    def test_removed_group_is_attached_again_on_the_same_row(self, session_client, workspace, fake_http, mock_celery):
        connection = connect(session_client, workspace, fake_http)
        account = AgentGitAccount.objects.get(connection=connection)
        binding = bound_repository(session_client, workspace, account)
        assert remove_group(session_client, workspace, account).status_code == status.HTTP_200_OK
        add_gitlab_group_routes(fake_http, "platform", 19)

        response = add_group(session_client, workspace, "platform")

        assert response.status_code == status.HTTP_201_CREATED, response.data
        assert str(response.data["id"]) == str(account.id)
        account.refresh_from_db()
        assert (account.state, account.removed_at) == ("attached", None)
        binding.refresh_from_db()
        assert binding_availability(binding)["available"] is True

    @pytest.mark.django_db
    @pytest.mark.parametrize(
        "change, code",
        [
            ("replaced", "gitlab_connection_changed"),
            ("disconnected", "provider_disconnected"),
        ],
    )
    def test_connection_changed_during_the_check_stores_nothing(
        self, change, code, session_client, workspace, fake_http, mock_celery
    ):
        connection = connect(session_client, workspace, fake_http)

        def member_after_change(call):
            if change == "replaced":
                values = {"access_token": encrypt_secret(GITLAB_TOKEN, "gitlab")}
            else:
                values = {"access_token": "", "status": "disconnected"}
            AgentGitConnection.objects.filter(pk=connection.pk).update(**values)
            return json_response(200, gitlab_fixture("member_developer.json"))

        add_gitlab_group_routes(fake_http, "data", 20, member=member_after_change)

        response = add_group(session_client, workspace, "data")

        assert response.status_code == status.HTTP_409_CONFLICT
        assert response.data == {"error": code, "provider": "gitlab"}
        assert states(connection) == {"platform": "attached"}

    @pytest.mark.django_db
    @pytest.mark.parametrize("client_fixture", ["member_client", "guest_client"])
    def test_non_admins_cannot_add(self, request, client_fixture, session_client, workspace, fake_http, mock_celery):
        connection = connect(session_client, workspace, fake_http)
        client = request.getfixturevalue(client_fixture)

        response = add_group(client, workspace, "data")

        assert response.status_code == status.HTTP_403_FORBIDDEN
        assert fake_http.calls == []
        assert states(connection) == {"platform": "attached"}

    @pytest.mark.django_db
    def test_github_accounts_cannot_be_added_by_path(self, session_client, workspace, fake_http, mock_celery):
        response = session_client.post(accounts_url(workspace.slug), {"group_path": "data"}, format="json")

        assert response.status_code == status.HTTP_404_NOT_FOUND
        assert fake_http.calls == []


@pytest.mark.contract
class TestGitlabRemoveGroup:
    @pytest.mark.django_db
    def test_remove_detaches_only_that_group_without_a_gitlab_call(
        self, session_client, workspace, create_user, fake_http, mock_celery
    ):
        (first, first_row), (second, second_row) = two_groups(workspace, create_user)
        first_binding = bind(session_client, workspace, first_row, "ONE")
        second_binding = bind(session_client, workspace, second_row, "TWO")
        fake_http.calls.clear()

        response = remove_group(session_client, workspace, second)

        assert response.status_code == status.HTTP_200_OK, response.data
        assert response.data["settings_url"] == ""
        assert fake_http.calls == []
        assert states(first.connection) == {first.login: "attached", second.login: "detached"}
        assert stored(first.connection)[0] == "connected"
        second_binding.refresh_from_db()
        assert binding_availability(second_binding) == {"available": False, "reason": "repository_unavailable"}
        assert binding_availability(first_binding)["available"] is True

    @pytest.mark.django_db
    def test_last_group_can_be_removed(self, session_client, workspace, fake_http, mock_celery):
        connection = connect(session_client, workspace, fake_http)

        response = remove_group(session_client, workspace, AgentGitAccount.objects.get(connection=connection))

        assert response.status_code == status.HTTP_200_OK, response.data
        assert stored(connection)[0] == "connected"
        listed = session_client.get(repositories_url(workspace.slug))
        assert (listed.data["results"], listed.data["next_cursor"]) == ([], None)

    @pytest.mark.django_db
    @pytest.mark.parametrize("client_fixture", ["member_client", "guest_client"])
    def test_non_admins_cannot_remove(self, request, client_fixture, session_client, workspace, fake_http, mock_celery):
        connection = connect(session_client, workspace, fake_http)
        client = request.getfixturevalue(client_fixture)

        response = remove_group(client, workspace, AgentGitAccount.objects.get(connection=connection))

        assert response.status_code == status.HTTP_403_FORBIDDEN
        assert states(connection) == {"platform": "attached"}

    @pytest.mark.django_db
    def test_group_of_another_workspace_is_not_found(
        self, session_client, workspace, create_user, fake_http, mock_celery
    ):
        other = Workspace.objects.create(name="Other", slug="other-ws", owner=create_user)
        WorkspaceMember.objects.create(workspace=other, member=create_user, role=20)
        (account, _), _ = two_groups(other, create_user)

        response = remove_group(session_client, workspace, account)

        assert response.status_code == status.HTTP_404_NOT_FOUND
        account.refresh_from_db()
        assert account.state == "attached"


@pytest.mark.contract
class TestGitlabRowLocks:
    """Another admin must wait while the result of a check is compared and saved."""

    @pytest.mark.django_db(transaction=True)
    @pytest.mark.parametrize(
        "action, locked_row, seam",
        [
            ("add", "connection", (gitlab_connection, "_ensure_unchanged")),
            ("connect", "connection", (gitlab_connection, "_ensure_unchanged")),
            ("connect", "account", (git_connection, "encrypt_secret")),
        ],
        ids=["add-locks-connection", "connect-locks-connection", "connect-locks-attached-groups"],
    )
    def test_change_by_another_admin_waits_for_the_save(
        self, action, locked_row, seam, session_client, workspace, fake_http, mock_celery, mocker
    ):
        connection = connect(session_client, workspace, fake_http)
        account = AgentGitAccount.objects.get(connection=connection)
        finished = threading.Event()
        seen = {}

        def change_row():
            try:
                if locked_row == "connection":
                    AgentGitConnection.objects.filter(pk=connection.pk).update(last_error="changed")
                else:
                    AgentGitAccount.objects.filter(pk=account.pk).update(account_type="changed")
                finished.set()
            finally:
                db_connection.close()

        module, name = seam
        real = getattr(module, name)
        other = threading.Thread(target=change_row)

        def change_while_saving(*args, **kwargs):
            result = real(*args, **kwargs)
            other.start()
            seen["finished_during_save"] = finished.wait(timeout=2)
            return result

        mocker.patch.object(module, name, side_effect=change_while_saving)

        if action == "add":
            add_gitlab_group_routes(fake_http, "data", 20)
            response = add_group(session_client, workspace, "data")
        else:
            add_gitlab_connect_routes(fake_http)
            response = session_client.post(
                gitlab_connection_url(workspace.slug), gitlab_connect_payload(), format="json"
            )
        other.join(timeout=30)

        assert response.status_code == status.HTTP_201_CREATED, response.data
        assert seen == {"finished_during_save": False}
        assert finished.is_set()


def script_search(fake_http, account, response):
    fake_http.add("GET", gitlab_path(f"groups/{account.external_id}/projects"), response)


def search(session_client, workspace, **params):
    return session_client.get(repositories_url(workspace.slug), params)


@pytest.mark.contract
class TestGitlabGroupSearch:
    @pytest.mark.django_db
    def test_word_that_only_the_second_group_matches_is_found_in_one_request(
        self, session_client, workspace, create_user, fake_http, mock_celery
    ):
        _, (_, row) = two_groups(workspace, create_user)

        response = search(session_client, workspace, search=row.full_name)

        assert [found["full_name"] for found in response.data["results"]] == [row.full_name]
        assert response.data["next_cursor"] is None
        assert len({call["deadline"] for call in fake_http.calls}) == 1

    @pytest.mark.django_db
    def test_empty_page_with_a_next_page_stays_on_the_group(
        self, session_client, workspace, create_user, fake_http, mock_celery
    ):
        (first, _), _ = two_groups(workspace, create_user)
        script_search(fake_http, first, json_response(200, [], headers={"X-Next-Page": "2"}))

        response = search(session_client, workspace)

        assert response.data["results"] == []
        assert response.data["next_cursor"] == f"{first.id}:2"

    @pytest.mark.django_db
    @pytest.mark.parametrize("status_code", [403, 404])
    def test_lost_group_is_skipped_with_a_warning(
        self, status_code, session_client, workspace, create_user, fake_http, mock_celery, agent_caplog
    ):
        (first, _), (_, row) = two_groups(workspace, create_user)
        script_search(fake_http, first, json_response(status_code, {"message": "no"}))

        response = search(session_client, workspace)

        assert response.status_code == status.HTTP_200_OK, response.data
        assert [found["full_name"] for found in response.data["results"]] == [row.full_name]
        warnings = [record for record in agent_caplog.records if record.levelno == logging.WARNING]
        assert any(str(first.id) in record.getMessage() for record in warnings)

    @pytest.mark.django_db
    def test_lost_only_group_shows_the_error(self, session_client, workspace, create_user, fake_http, mock_celery):
        _, account, _ = make_catalog(workspace, create_user, provider="gitlab", host=GITLAB_HOST)
        script_search(fake_http, account, json_response(403, {"message": "no"}))

        response = search(session_client, workspace)

        assert response.status_code == status.HTTP_502_BAD_GATEWAY
        assert response.data["error"] == "gitlab_unexpected_response"

    @pytest.mark.django_db
    def test_lost_last_group_shows_the_error(self, session_client, workspace, create_user, fake_http, mock_celery):
        (first, _), (second, _) = two_groups(workspace, create_user)
        script_search(fake_http, first, json_response(200, [], headers={"X-Next-Page": ""}))
        script_search(fake_http, second, json_response(403, {"message": "no"}))

        response = search(session_client, workspace)

        assert response.status_code == status.HTTP_502_BAD_GATEWAY
        assert response.data["error"] == "gitlab_unexpected_response"

    @pytest.mark.django_db
    @pytest.mark.parametrize(
        "failure, status_code, code",
        [
            (json_response(401, {"message": "no"}), 409, "gitlab_token_invalid"),
            (
                ProviderError("gitlab_url_unreachable", "gitlab", "timeout", http_status=502),
                502,
                "gitlab_url_unreachable",
            ),
            (json_response(500, {"message": "no"}), 502, "gitlab_unexpected_response"),
        ],
        ids=["unauthorized", "timeout", "server-error"],
    )
    def test_other_errors_stop_the_search(
        self, failure, status_code, code, session_client, workspace, create_user, fake_http, mock_celery
    ):
        (first, _), _ = two_groups(workspace, create_user)
        script_search(fake_http, first, failure)

        response = search(session_client, workspace)

        assert (response.status_code, response.data["error"]) == (status_code, code)
        assert len(fake_http.calls) == 1

    @pytest.mark.django_db
    def test_page_with_only_hidden_repositories_stays_as_it_is(
        self, session_client, workspace, create_user, fake_http, mock_celery
    ):
        (_, first_row), (second, _) = two_groups(workspace, create_user)
        project = bind(session_client, workspace, first_row, "ONE").project

        response = search(session_client, workspace, exclude_project=str(project.id))

        assert response.data["results"] == []
        assert response.data["next_cursor"] == f"{second.id}:"

    @pytest.mark.django_db
    def test_github_account_without_a_result_is_not_skipped(
        self, session_client, workspace, create_user, fake_http, mock_celery
    ):
        accounts = [
            make_catalog(workspace, create_user, repositories=[(external_id, full_name)])[1]
            for external_id, full_name in ((1, "one-org/api"), (2, "two-org/api"))
        ]
        second = max(accounts, key=lambda account: account.id)

        response = search(session_client, workspace, search="nothing-matches")

        assert response.data["results"] == []
        assert response.data["next_cursor"] == f"{second.id}:"


@pytest.mark.contract
class TestGitlabManyGroupsUse:
    @pytest.mark.django_db
    def test_search_returns_the_repositories_of_every_group(
        self, session_client, workspace, create_user, fake_http, mock_celery
    ):
        groups = two_groups(workspace, create_user)

        assert search_all(session_client, workspace) == [row.full_name for _, row in groups]

    @pytest.mark.django_db
    def test_repository_of_the_second_group_can_be_bound(
        self, session_client, workspace, create_user, fake_http, mock_celery
    ):
        _, (account, row) = two_groups(workspace, create_user)

        binding = bind(session_client, workspace, row, "TWO")

        assert binding.account_id == account.id
        assert binding_availability(binding) == {"available": True, "reason": ""}

    @pytest.mark.django_db
    def test_run_on_a_repository_of_the_second_group_gets_the_token(
        self, session_client, worker_client, workspace, create_user, fake_http, mock_celery
    ):
        _, (_, row) = two_groups(workspace, create_user)
        binding = bind(session_client, workspace, row, "TWO")
        project = binding.project
        setup = RunSetup(workspace, create_user, connected_agent(workspace), project, make_issue(project), binding)
        run = create_run(session_client, setup)
        claimed = claim_run(worker_client)

        response = worker_client.post(
            worker_run_url(run.id, "git-credential"),
            {"lease_generation": claimed["lease_generation"], "purpose": "fetch"},
            format="json",
        )

        assert response.status_code == status.HTTP_200_OK, response.data
        assert response.data == {"username": "oauth2", "password": GITLAB_TOKEN}

    @pytest.mark.django_db
    def test_detaching_one_group_stops_only_its_binding(
        self, session_client, workspace, create_user, fake_http, mock_celery
    ):
        (_, first_row), (second, second_row) = two_groups(workspace, create_user)
        first_binding = bind(session_client, workspace, first_row, "ONE")
        second_binding = bind(session_client, workspace, second_row, "TWO")

        AgentGitAccount.objects.filter(pk=second.pk).update(state="detached")

        second_binding.refresh_from_db()
        assert binding_availability(second_binding) == {"available": False, "reason": "repository_unavailable"}
        assert binding_availability(first_binding) == {"available": True, "reason": ""}
