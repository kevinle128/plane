# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import json

import pytest

from plane.db.models import (
    ExtensionWebhookDelivery,
    WorkItemMergeRequest,
    WorkItemMergeRequestEvent,
    WorkspaceExtension,
    WorkspaceExtensionKind,
)
from plane.license.utils.encryption import decrypt_data
from plane.tests.extension_fakes import (
    HUB_ADMIN_KEY,
    HUB_READ_KEY,
    HUB_URL,
    FakeGitEventHub,
    install_fake_git_event_hub,
    raw_response,
)
from plane.tests.extension_fixtures import make_board, make_issue
from plane.tests.hub_fixtures import ALL_KINDS, REPO, bind_repo, hub_event, post_hub, register_hub, sign

pytestmark = [pytest.mark.contract, pytest.mark.django_db]

CONSUMER = "plane:plane.example.test:test-workspace"


@pytest.fixture(autouse=True)
def web_url(settings):
    settings.WEB_URL = "https://plane.example.test"
    settings.GIT_EVENT_HUB_WEBHOOK_BASE = ""


@pytest.fixture
def fake(mocker):
    return install_fake_git_event_hub(mocker)


@pytest.fixture
def admin_client(session_client):
    return session_client


def hub_url(workspace, suffix=""):
    return f"/api/workspaces/{workspace.slug}/extensions/git-event-hub/{suffix}"


def save(api, workspace, **overrides):
    body = {"base_url": HUB_URL, "admin_key": HUB_ADMIN_KEY, "kinds": ALL_KINDS, "providers": ["gitlab", "github"]}
    body.update(overrides)
    body = {key: value for key, value in body.items() if value is not None}
    return api.put(hub_url(workspace), body, format="json")


def row_for(workspace):
    return WorkspaceExtension.objects.get(workspace=workspace, kind=WorkspaceExtensionKind.GIT_EVENT_HUB)


class TestPermissions:
    def test_member_reads_and_cannot_change(self, member_client, workspace, fake):
        assert member_client.get(hub_url(workspace)).status_code == 404
        assert save(member_client, workspace).status_code == 403
        assert member_client.delete(hub_url(workspace)).status_code == 403
        assert fake.calls == []

    def test_guest_cannot_read(self, guest_client, workspace):
        assert guest_client.get(hub_url(workspace)).status_code == 403
        assert guest_client.get(hub_url(workspace, "deliveries/")).status_code == 403


class TestSave:
    def test_registers_the_subscription_and_hides_the_secrets(self, admin_client, workspace, fake):
        response = save(admin_client, workspace, kinds=["opened", "merged"], providers=["gitlab"])

        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "registered" and body["has_admin_key"] is True
        assert body["kinds"] == ["opened", "merged"] and body["providers"] == ["gitlab"]
        assert body["last_delivery_at"] is None
        assert HUB_ADMIN_KEY not in json.dumps(body) and "secret" not in json.dumps(body)

        row = row_for(workspace)
        assert row.admin_key != HUB_ADMIN_KEY and decrypt_data(row.admin_key) == HUB_ADMIN_KEY
        secret = decrypt_data(row.webhook_secret)
        subscription = fake.subscriptions[CONSUMER]
        assert subscription == {
            "url": "https://plane.example.test/api/v1/integrations/git-event-hub/webhook/test-workspace/",
            "secret": secret,
            "kinds": ["opened", "merged"],
            "providers": ["gitlab"],
        }
        assert (
            fake.last("PUT", "/api/subscriptions/{consumer}")["headers"]["Authorization"] == f"Bearer {HUB_ADMIN_KEY}"
        )
        assert row.remote_webhook_id == CONSUMER and row.enabled_by is not None and row.config.get("pending") is None

    def test_the_webhook_address_setting_is_used_with_the_workspace_slug(self, admin_client, workspace, fake, settings):
        settings.GIT_EVENT_HUB_WEBHOOK_BASE = (
            "http://api.plane.svc.cluster.local:8000/api/v1/integrations/git-event-hub/webhook/"
        )

        save(admin_client, workspace)

        assert fake.subscriptions[CONSUMER]["url"] == (
            "http://api.plane.svc.cluster.local:8000/api/v1/integrations/git-event-hub/webhook/test-workspace/"
        )

    def test_the_address_given_on_save_is_registered_stored_and_returned(self, admin_client, workspace, fake):
        address = "http://plane-api.internal:8000/api/v1/integrations/git-event-hub/webhook/test-workspace/"

        response = save(admin_client, workspace, webhook_url=address)

        assert response.status_code == 200, response.json()
        assert response.json()["webhook_url"] == address
        assert fake.subscriptions[CONSUMER]["url"] == address
        assert row_for(workspace).config["webhook_url"] == address
        assert admin_client.get(hub_url(workspace)).json()["webhook_url"] == address

    def test_the_default_address_is_returned_when_none_is_given(self, admin_client, workspace, fake):
        default = "https://plane.example.test/api/v1/integrations/git-event-hub/webhook/test-workspace/"

        response = save(admin_client, workspace)

        assert response.json()["webhook_url"] == default
        assert "webhook_url" not in row_for(workspace).config
        assert admin_client.get(hub_url(workspace)).json()["webhook_url"] == default

    def test_the_default_address_typed_in_the_form_is_not_stored(self, admin_client, workspace, fake):
        default = "https://plane.example.test/api/v1/integrations/git-event-hub/webhook/test-workspace/"

        response = save(admin_client, workspace, webhook_url=default)

        assert response.status_code == 200 and response.json()["webhook_url"] == default
        assert "webhook_url" not in row_for(workspace).config

    def test_saving_again_with_a_new_address_registers_it_and_keeps_the_choices(self, admin_client, workspace, fake):
        save(admin_client, workspace, kinds=["opened", "merged"], providers=["gitlab"])
        address = "http://plane-api.internal:8000/api/v1/integrations/git-event-hub/webhook/test-workspace/"

        response = save(
            admin_client,
            workspace,
            admin_key=None,
            kinds=["opened", "merged"],
            providers=["gitlab"],
            webhook_url=address,
        )

        assert response.status_code == 200, response.json()
        assert fake.subscriptions[CONSUMER]["url"] == address
        assert fake.subscriptions[CONSUMER]["kinds"] == ["opened", "merged"]
        assert fake.subscriptions[CONSUMER]["providers"] == ["gitlab"]
        config = row_for(workspace).config
        assert config["webhook_url"] == address and config["kinds"] == ["opened", "merged"]
        assert config["providers"] == ["gitlab"]

    def test_clearing_the_address_goes_back_to_the_default(self, admin_client, workspace, fake):
        save(admin_client, workspace, webhook_url="http://plane-api.internal:8000/hook/")

        response = save(admin_client, workspace, admin_key=None, webhook_url="")

        assert response.status_code == 200
        assert fake.subscriptions[CONSUMER]["url"] == (
            "https://plane.example.test/api/v1/integrations/git-event-hub/webhook/test-workspace/"
        )
        assert "webhook_url" not in row_for(workspace).config

    @pytest.mark.parametrize(
        "address",
        [
            "not a url",
            "ftp://plane.example.test/hook",
            "http://" + "a" * 1000,
            "http://[::1",
            "http://[not-ipv6]/hook",
            "http://plane-api:abc/hook",
            "http://plane-api:99999/hook",
            "http://plane api/hook",
            "http://user:secret@plane-api/hook",
            "http://plane-api/hook#part",
        ],
    )
    def test_an_invalid_address_is_refused_before_calling_the_hub(self, admin_client, workspace, fake, address):
        response = save(admin_client, workspace, webhook_url=address)

        assert response.status_code == 400 and response.json() == {"error": "git_event_hub_webhook_url_invalid"}
        assert fake.calls == []
        assert not WorkspaceExtension.objects.filter(workspace=workspace).exists()

    def test_a_wrong_key_answers_400_and_stores_nothing(self, admin_client, workspace, fake):
        response = save(admin_client, workspace, admin_key="wrong-key")

        assert response.status_code == 400 and response.json() == {"error": "git_event_hub_key_invalid"}
        assert not WorkspaceExtension.objects.filter(workspace=workspace).exists()
        assert fake.subscriptions == {}

    def test_the_read_key_of_the_hub_is_refused(self, admin_client, workspace, fake):
        response = save(admin_client, workspace, admin_key=HUB_READ_KEY)

        assert response.status_code == 400 and response.json() == {"error": "git_event_hub_key_invalid"}
        assert not WorkspaceExtension.objects.filter(workspace=workspace).exists()
        assert fake.subscriptions == {}

    def test_a_hub_without_an_admin_key_answers_503_and_nothing_is_stored(self, admin_client, workspace, fake):
        fake.overrides[("GET", "/api/admin/check")] = raw_response(503, {"error": "admin_disabled"})

        response = save(admin_client, workspace)

        assert response.status_code == 502 and response.json() == {"error": "git_event_hub_error"}
        assert not WorkspaceExtension.objects.filter(workspace=workspace).exists()

    def test_a_missing_key_is_refused_on_the_first_save(self, admin_client, workspace, fake):
        response = save(admin_client, workspace, admin_key=None)

        assert response.status_code == 400 and response.json() == {"error": "admin_key_required"}

    def test_saving_again_upserts_and_keeps_the_stored_key_and_secret(self, admin_client, workspace, fake):
        save(admin_client, workspace)
        secret = decrypt_data(row_for(workspace).webhook_secret)

        response = save(admin_client, workspace, admin_key=None, kinds=["merged"])

        assert response.status_code == 200
        assert list(fake.subscriptions) == [CONSUMER]
        assert fake.subscriptions[CONSUMER]["kinds"] == ["merged"]
        assert fake.subscriptions[CONSUMER]["secret"] == secret
        assert decrypt_data(row_for(workspace).webhook_secret) == secret

    @pytest.mark.parametrize(
        ("change", "code"),
        [
            ({"kinds": []}, "git_event_hub_kinds_invalid"),
            ({"kinds": ["opened", "deployed"]}, "git_event_hub_kinds_invalid"),
            ({"kinds": "opened"}, "git_event_hub_kinds_invalid"),
            ({"providers": []}, "git_event_hub_providers_invalid"),
            ({"providers": ["bitbucket"]}, "git_event_hub_providers_invalid"),
            ({"base_url": "ftp://hub"}, "git_event_hub_bad_url"),
            ({"base_url": ""}, "git_event_hub_bad_url"),
        ],
    )
    def test_refuses_a_bad_request_before_calling_the_hub(self, admin_client, workspace, fake, change, code):
        response = save(admin_client, workspace, **change)

        assert response.status_code == 400 and response.json() == {"error": code}
        assert fake.calls == []

    def test_a_private_address_is_refused_unless_listed(self, admin_client, workspace, settings):
        settings.EXTENSION_ALLOWED_HOSTS = []
        settings.EXTENSION_ALLOWED_IPS = []

        response = save(admin_client, workspace, base_url="http://10.0.0.5:8080")

        assert response.status_code == 400 and response.json() == {"error": "git_event_hub_bad_url"}

    def test_a_consumer_name_the_hub_would_refuse_is_refused_here(self, admin_client, workspace, fake, settings):
        settings.WEB_URL = "https://" + "a" * 130 + ".example.test"

        response = save(admin_client, workspace)

        assert response.status_code == 400 and response.json() == {"error": "git_event_hub_consumer_invalid"}
        assert fake.calls == []

    def test_a_slug_with_an_underscore_is_a_valid_consumer_name(self, admin_client, workspace, fake):
        workspace.slug = "game_studio"
        workspace.save()

        assert save(admin_client, workspace).status_code == 200
        assert "plane:plane.example.test:game_studio" in fake.subscriptions

    def test_an_unreachable_hub_answers_502_and_keeps_nothing(self, admin_client, workspace, fake):
        fake.overrides[("GET", "/api/admin/check")] = raw_response(502, b"<html>Bad Gateway</html>", "text/html")

        response = save(admin_client, workspace)

        assert response.status_code == 502 and response.json() == {"error": "git_event_hub_error"}
        assert not WorkspaceExtension.objects.filter(workspace=workspace).exists()

    def test_a_refused_subscription_clears_the_pending_row(self, admin_client, workspace, fake):
        fake.overrides[("PUT", "/api/subscriptions/{consumer}")] = raw_response(400, {"error": "invalid_subscription"})

        response = save(admin_client, workspace)

        assert response.status_code == 502
        assert not WorkspaceExtension.objects.filter(workspace=workspace).exists()

    def test_the_new_base_url_removes_the_old_subscription(self, admin_client, workspace, mocker):
        old_hub, new_hub = FakeGitEventHub(), FakeGitEventHub()
        by_host = {"hub.git-event-hub.test": old_hub, "hub2.git-event-hub.test": new_hub}
        mocker.patch(
            "plane.extensions.git_event_hub_client._send",
            side_effect=lambda method, url, headers, body: by_host[url.split("//")[1].split(":")[0]](
                method, url, headers, body
            ),
        )
        save(admin_client, workspace, base_url="http://hub.git-event-hub.test:8080")
        assert CONSUMER in old_hub.subscriptions

        save(admin_client, workspace, base_url="http://hub2.git-event-hub.test:8080")

        assert CONSUMER not in old_hub.subscriptions and CONSUMER in new_hub.subscriptions

    def test_the_listing_returns_every_kind_and_keeps_the_agent_memory_shape(self, admin_client, workspace, fake):
        save(admin_client, workspace)

        body = admin_client.get(f"/api/workspaces/{workspace.slug}/extensions/").json()

        assert [item["kind"] for item in body["extensions"]] == ["git_event_hub"]
        item = body["extensions"][0]
        assert item["kinds"] == ALL_KINDS and item["providers"] == ["gitlab", "github"]
        assert item["webhook_url"] == (
            "https://plane.example.test/api/v1/integrations/git-event-hub/webhook/test-workspace/"
        )
        assert "team_id" not in item


class TestDisable:
    def test_deletes_the_subscription_and_removes_the_key(self, admin_client, workspace, fake):
        save(admin_client, workspace)

        response = admin_client.delete(hub_url(workspace))

        assert response.status_code == 200
        assert response.json()["remote_errors"] == [] and response.json()["extension"]["status"] == "disabled"
        assert fake.subscriptions == {}
        row = row_for(workspace)
        assert row.admin_key == "" and row.webhook_secret == "" and row.remote_webhook_id == ""

    def test_clears_the_key_even_when_the_hub_fails(self, admin_client, workspace, fake):
        save(admin_client, workspace)
        fake.overrides[("DELETE", "/api/subscriptions/{consumer}")] = raw_response(502, b"bad", "text/html")

        response = admin_client.delete(hub_url(workspace))

        assert response.status_code == 200 and response.json()["remote_errors"] == ["git_event_hub_error"]
        assert row_for(workspace).admin_key == ""

    def test_a_subscription_the_hub_no_longer_has_still_disables_cleanly(self, admin_client, workspace, fake):
        save(admin_client, workspace)
        fake.subscriptions.clear()

        response = admin_client.delete(hub_url(workspace))

        assert response.status_code == 200 and response.json()["remote_errors"] == []

    def test_nothing_to_disable_is_404(self, admin_client, workspace, fake):
        assert admin_client.delete(hub_url(workspace)).status_code == 404

    def test_enabling_again_makes_a_new_secret_and_a_new_subscription(self, admin_client, workspace, fake):
        save(admin_client, workspace)
        first = fake.subscriptions[CONSUMER]["secret"]
        admin_client.delete(hub_url(workspace))

        save(admin_client, workspace)

        assert fake.subscriptions[CONSUMER]["secret"] != first
        assert decrypt_data(row_for(workspace).webhook_secret) == fake.subscriptions[CONSUMER]["secret"]


class TestReceiver:
    def test_a_signed_event_with_a_bound_repo_links_the_task(self, api_client, workspace, create_user):
        board = make_board(workspace, create_user, "NT")
        bind_repo(board.project)
        issue = make_issue(board)
        register_hub(workspace)

        response = post_hub(api_client, workspace, hub_event("opened", branch=f"fix/NT-{issue.sequence_id}-x"))

        assert response.status_code == 200 and response.json() == {"status": "applied"}
        mr = WorkItemMergeRequest.objects.get()
        assert mr.issue_id == issue.id and mr.state == "open"

    def test_a_bad_signature_is_401_and_stores_nothing(self, api_client, workspace):
        register_hub(workspace)

        response = post_hub(api_client, workspace, hub_event("opened"), secret="another-secret-0000000000000000")

        assert response.status_code == 401 and response.json() == {"error": "invalid_signature"}
        assert not WorkItemMergeRequest.objects.exists() and not ExtensionWebhookDelivery.objects.exists()

    def test_a_missing_signature_is_401(self, api_client, workspace):
        register_hub(workspace)
        raw = json.dumps(hub_event("opened")).encode()

        response = api_client.generic(
            "POST",
            f"/api/v1/integrations/git-event-hub/webhook/{workspace.slug}/",
            raw,
            content_type="application/json",
        )

        assert response.status_code == 401

    def test_an_unknown_workspace_is_404(self, api_client, workspace):
        register_hub(workspace)

        assert post_hub(api_client, workspace, hub_event("opened"), slug="nothing-here").status_code == 404

    def test_a_workspace_without_the_extension_is_404(self, api_client, workspace):
        assert post_hub(api_client, workspace, hub_event("opened")).status_code == 404

    def test_a_disabled_extension_is_404(self, api_client, workspace):
        row = register_hub(workspace)
        row.status = "disabled"
        row.save()

        assert post_hub(api_client, workspace, hub_event("opened")).status_code == 404

    def test_the_pending_secret_answers_503_so_the_hub_retries(self, api_client, workspace):
        row = register_hub(workspace)
        from plane.license.utils.encryption import encrypt_data

        row.config = {**row.config, "pending": {"secret": encrypt_data("pending-secret-for-tests-0001")}}
        row.save()

        response = post_hub(api_client, workspace, hub_event("opened"), secret="pending-secret-for-tests-0001")

        assert response.status_code == 503 and not WorkItemMergeRequest.objects.exists()

    def test_a_repeated_event_id_is_stored_once(self, api_client, workspace):
        register_hub(workspace)
        body = hub_event("opened", event_id="gitlab:abc:0")

        first = post_hub(api_client, workspace, body)
        second = post_hub(api_client, workspace, body)

        assert first.json() == {"status": "applied"} and second.json() == {"status": "duplicate"}
        assert WorkItemMergeRequestEvent.objects.count() == 1

    def test_an_unknown_kind_is_ignored_with_200(self, api_client, workspace):
        register_hub(workspace)

        response = post_hub(api_client, workspace, {**hub_event("opened"), "kind": "deployed"})

        assert response.status_code == 200 and response.json() == {"status": "ignored"}

    def test_a_broken_envelope_is_400(self, api_client, workspace):
        register_hub(workspace)

        assert post_hub(api_client, workspace, {**hub_event("opened"), "number": 0}).status_code == 400
        assert post_hub(api_client, workspace, b"not json").status_code == 400

    def test_a_body_over_the_limit_is_413(self, api_client, workspace):
        register_hub(workspace)
        body = hub_event("comment", data={"body": "x" * (300 * 1024)})

        assert post_hub(api_client, workspace, body).status_code == 413

    def test_an_event_of_another_workspace_secret_is_refused(self, api_client, workspace):
        register_hub(workspace)
        raw = json.dumps(hub_event("opened")).encode()

        response = post_hub(api_client, workspace, raw, signature=sign(raw, "x" * 32))

        assert response.status_code == 401

    def test_every_kind_is_stored(self, api_client, workspace):
        register_hub(workspace)
        for index, kind in enumerate(ALL_KINDS):
            assert post_hub(api_client, workspace, hub_event(kind, minutes=index)).status_code == 200

        assert WorkItemMergeRequestEvent.objects.count() == len(ALL_KINDS)
        assert WorkItemMergeRequest.objects.count() == 1


class TestDeliveries:
    def test_lists_linked_and_unlinked_events_newest_first(self, admin_client, api_client, workspace, create_user):
        board = make_board(workspace, create_user, "NT")
        bind_repo(board.project)
        issue = make_issue(board)
        register_hub(workspace)
        post_hub(api_client, workspace, hub_event("opened", number=1, branch=f"fix/NT-{issue.sequence_id}-x"))
        post_hub(api_client, workspace, hub_event("pushed", number=2, branch="feature/no-key", minutes=1))

        body = admin_client.get(hub_url(workspace, "deliveries/")).json()

        rows = body["deliveries"]
        assert [(row["kind"], row["linked_key"]) for row in rows] == [
            ("pushed", None),
            ("opened", f"NT-{issue.sequence_id}"),
        ]
        assert rows[0]["provider"] == "gitlab" and rows[0]["repo"] == REPO and rows[0]["number"] == 2
        assert rows[0]["branch"] == "feature/no-key" and rows[0]["occurred_at"]

    def test_returns_only_the_last_twenty_and_the_last_delivery_time(self, admin_client, api_client, workspace, fake):
        register_hub(workspace)
        for index in range(25):
            post_hub(api_client, workspace, hub_event("pushed", number=index + 1, minutes=index))

        assert len(admin_client.get(hub_url(workspace, "deliveries/")).json()["deliveries"]) == 20
        assert admin_client.get(hub_url(workspace)).json()["last_delivery_at"] is not None

    def test_a_member_can_read_and_other_workspaces_are_not_listed(self, member_client, api_client, workspace):
        register_hub(workspace)
        post_hub(api_client, workspace, hub_event("opened"))

        assert len(member_client.get(hub_url(workspace, "deliveries/")).json()["deliveries"]) == 1

    def test_a_member_sees_the_task_key_only_in_projects_they_belong_to(self, api_client, workspace, create_user):
        from plane.db.models import ProjectMember
        from plane.tests.agent_git_fixtures import client_for_user, make_workspace_user

        board = make_board(workspace, create_user, "NT")
        bind_repo(board.project)
        issue = make_issue(board)
        register_hub(workspace)
        post_hub(api_client, workspace, hub_event("opened", number=1, branch=f"fix/NT-{issue.sequence_id}-x"))
        member = make_workspace_user(workspace, 15)
        client = client_for_user(member)

        rows = client.get(hub_url(workspace, "deliveries/")).json()["deliveries"]
        assert [(row["linked_key"], row["branch"]) for row in rows] == [(None, "")]

        ProjectMember.objects.create(project=board.project, member=member, role=15, is_active=True)
        rows = client.get(hub_url(workspace, "deliveries/")).json()["deliveries"]
        assert [(row["linked_key"], row["branch"]) for row in rows] == [
            (f"NT-{issue.sequence_id}", f"fix/NT-{issue.sequence_id}-x")
        ]

    def test_an_unlinked_branch_naming_a_hidden_project_is_blanked(self, api_client, workspace, create_user):
        from plane.tests.agent_git_fixtures import client_for_user, make_workspace_user

        make_board(workspace, create_user, "NT")
        register_hub(workspace)
        post_hub(api_client, workspace, hub_event("opened", number=1, branch="fix/NT-99-secret"))
        post_hub(api_client, workspace, hub_event("pushed", number=2, branch="feature/no-key", minutes=1))
        client = client_for_user(make_workspace_user(workspace, 15))

        rows = client.get(hub_url(workspace, "deliveries/")).json()["deliveries"]
        assert [row["branch"] for row in rows] == ["feature/no-key", ""]

    def test_a_restricted_guest_sees_only_the_keys_of_their_own_tasks(self, api_client, workspace, create_user):
        from plane.db.models import ProjectMember
        from plane.tests.agent_git_fixtures import client_for_user, make_workspace_user

        board = make_board(workspace, create_user, "NT")
        board.project.guest_view_all_features = False
        board.project.save()
        bind_repo(board.project)
        issue = make_issue(board)
        register_hub(workspace)
        post_hub(api_client, workspace, hub_event("opened", number=1, branch=f"fix/NT-{issue.sequence_id}-x"))
        member = make_workspace_user(workspace, 15)
        ProjectMember.objects.create(project=board.project, member=member, role=5, is_active=True)
        client = client_for_user(member)

        rows = client.get(hub_url(workspace, "deliveries/")).json()["deliveries"]
        assert [(row["linked_key"], row["branch"]) for row in rows] == [(None, "")]

        type(issue).objects.filter(pk=issue.pk).update(created_by=member)
        rows = client.get(hub_url(workspace, "deliveries/")).json()["deliveries"]
        assert [(row["linked_key"], row["branch"]) for row in rows] == [
            (f"NT-{issue.sequence_id}", f"fix/NT-{issue.sequence_id}-x")
        ]

    def test_a_hidden_key_anywhere_in_the_branch_blanks_it(self, api_client, workspace, create_user):
        from plane.db.models import ProjectMember
        from plane.tests.agent_git_fixtures import client_for_user, make_workspace_user

        make_board(workspace, create_user, "NT")
        open_board = make_board(workspace, create_user, "OPEN")
        bind_repo(open_board.project)
        issue = make_issue(open_board)
        register_hub(workspace)
        branches = [
            f"feat/OPEN-{issue.sequence_id}-blocks-NT-99",
            "users/alice/fix/NT-99-secret",
            "revert-14-NT-99-secret",
            "fix/nt-99-secret",
            "feature/no-key",
        ]
        for index, branch in enumerate(branches):
            post_hub(api_client, workspace, hub_event("opened", number=index + 1, branch=branch, minutes=index))
        member = make_workspace_user(workspace, 15)
        ProjectMember.objects.create(project=open_board.project, member=member, role=15, is_active=True)
        client = client_for_user(member)

        rows = client.get(hub_url(workspace, "deliveries/")).json()["deliveries"]
        assert [row["branch"] for row in rows] == ["feature/no-key", "", "", "", ""]
        assert rows[-1]["linked_key"] == f"OPEN-{issue.sequence_id}"

    def test_a_branch_of_a_deleted_hidden_project_stays_blank(self, api_client, workspace, create_user):
        from django.utils import timezone

        from plane.tests.agent_git_fixtures import client_for_user, make_workspace_user

        board = make_board(workspace, create_user, "NT")
        bind_repo(board.project)
        issue = make_issue(board)
        register_hub(workspace)
        post_hub(api_client, workspace, hub_event("opened", number=1, branch=f"fix/NT-{issue.sequence_id}-x"))
        post_hub(api_client, workspace, hub_event("pushed", number=2, branch="fix/NT-99-secret", minutes=1))
        # What deleting the project leaves behind: the row is soft-deleted and the issue link is cleared.
        type(board.project).all_objects.filter(pk=board.project.pk).update(deleted_at=timezone.now())
        WorkItemMergeRequest.objects.update(issue=None)
        client = client_for_user(make_workspace_user(workspace, 15))

        rows = client.get(hub_url(workspace, "deliveries/")).json()["deliveries"]
        assert [(row["linked_key"], row["branch"]) for row in rows] == [(None, ""), (None, "")]


def test_request_log_hides_the_key_and_the_signature(workspace, api_client, mocker):
    from plane.middleware.logger import BODYLESS_PATH_PATTERNS, APITokenLogMiddleware

    for path in (
        "/api/workspaces/ws/extensions/git-event-hub/",
        "/api/workspaces/ws/extensions/git-event-hub",
    ):
        assert any(pattern.match(path) for pattern in BODYLESS_PATH_PATTERNS)
    assert "x-signature-256" in APITokenLogMiddleware.SENSITIVE_HEADERS
