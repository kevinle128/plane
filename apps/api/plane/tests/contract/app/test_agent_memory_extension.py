# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import ipaddress
import json
import logging
import threading
import time
from urllib.parse import urlsplit

import pytest
from rest_framework.test import APIClient
from django.db import DatabaseError, connection

from plane.db.models import (
    WorkItemSession,
    Workspace,
    WorkspaceAutomationSetting,
    WorkspaceExtension,
    WorkspaceExtensionKind,
    WorkspaceExtensionStatus,
)
from plane.extensions import agent_memory_client as client
from plane.extensions.agent_memory_client import AgentMemoryError
from plane.license.utils.encryption import decrypt_data
from plane.tests.agent_git_fixtures import client_for_user
from plane.tests.extension_fixtures import encode, make_board, make_issue, post_signed, session_body
from plane.tests.extension_fakes import (
    BASE_URL,
    INSTANCE_ID,
    MEMBER_KEY,
    SYSTEM_ADMIN_KEY,
    FakeAgentMemory,
    install_fake_agent_memory,
    panel_envelope,
    raw_response,
)

pytestmark = pytest.mark.contract


@pytest.fixture(autouse=True)
def web_url(settings):
    settings.WEB_URL = "https://plane.example.test"


@pytest.fixture
def fake(mocker):
    return install_fake_agent_memory(mocker)


@pytest.fixture
def admin_client(session_client):
    return session_client


def extension_url(workspace, suffix=""):
    return f"/api/workspaces/{workspace.slug}/extensions/{suffix}"


def save(api, workspace, *, team_id="team-1", base_url=BASE_URL, admin_key=SYSTEM_ADMIN_KEY, webhook_url=None):
    body = {"base_url": base_url, "team_id": team_id}
    if admin_key is not None:
        body["admin_key"] = admin_key
    if webhook_url is not None:
        body["webhook_url"] = webhook_url
    return api.put(extension_url(workspace, "agent-memory/"), body, format="json")


def row_for(workspace):
    return WorkspaceExtension.objects.get(workspace=workspace, kind=WorkspaceExtensionKind.AGENT_MEMORY)


@pytest.mark.django_db
class TestPermissions:
    def test_member_reads_and_cannot_change(self, member_client, workspace, fake):
        assert member_client.get(extension_url(workspace)).status_code == 200
        assert member_client.get(extension_url(workspace, "agent-memory/")).status_code == 404
        assert save(member_client, workspace).status_code == 403
        assert (
            member_client.post(
                extension_url(workspace, "agent-memory/teams/"),
                {"base_url": BASE_URL, "admin_key": SYSTEM_ADMIN_KEY},
                format="json",
            ).status_code
            == 403
        )
        assert member_client.post(extension_url(workspace, "agent-memory/disable/")).status_code == 403
        assert (
            member_client.patch(
                extension_url(workspace, "settings/"), {"auto_change_task_state": True}, format="json"
            ).status_code
            == 403
        )
        assert fake.calls == []

    def test_guest_cannot_read(self, guest_client, workspace):
        assert guest_client.get(extension_url(workspace)).status_code == 403

    def test_switch_is_stored_and_listed(self, admin_client, member_client, workspace):
        response = admin_client.patch(
            extension_url(workspace, "settings/"), {"auto_change_task_state": True}, format="json"
        )
        assert response.status_code == 200
        assert response.json() == {"auto_change_task_state": True}
        assert WorkspaceAutomationSetting.objects.get(workspace=workspace).auto_change_task_state is True
        listing = member_client.get(extension_url(workspace)).json()
        assert listing == {"extensions": [], "auto_change_task_state": True}

    def test_switch_rejects_a_non_boolean(self, admin_client, workspace):
        response = admin_client.patch(
            extension_url(workspace, "settings/"), {"auto_change_task_state": "yes"}, format="json"
        )
        assert response.status_code == 400


@pytest.mark.django_db
class TestSave:
    def test_stores_encrypted_values_registers_once_and_hides_them(self, admin_client, workspace, fake, create_user):
        response = save(admin_client, workspace)

        assert response.status_code == 200, response.content
        row = row_for(workspace)
        secret = decrypt_data(row.webhook_secret)
        assert decrypt_data(row.admin_key) == SYSTEM_ADMIN_KEY
        assert len(secret) >= 16
        assert SYSTEM_ADMIN_KEY not in row.admin_key and secret not in row.webhook_secret
        assert fake.count("webhook/register") == 1
        text = response.content.decode()
        assert SYSTEM_ADMIN_KEY not in text and secret not in text
        body = response.json()
        assert body["status"] == "registered"
        assert body["team_id"] == "team-1" and body["team_name"] == "Platform"
        assert body["has_admin_key"] is True
        assert body["enabled_by"]["id"] == str(create_user.id)
        listing = admin_client.get(extension_url(workspace)).content.decode()
        assert SYSTEM_ADMIN_KEY not in listing and secret not in listing
        assert row.remote_webhook_id and row.config["instance_id"] == INSTANCE_ID

    def test_register_body_carries_the_plane_origin_and_workspace(self, admin_client, workspace, fake):
        save(admin_client, workspace)

        body = fake.last("webhook/register")["body"]
        assert body["plane_host"] == "https://plane.example.test"
        assert body["workspace_slug"] == workspace.slug
        assert body["url"] == "https://plane.example.test/api/v1/integrations/agent-memory/webhook/"
        assert body["rotate_secret"] is True
        assert fake.last("webhook/register")["headers"]["x-tdai-service-id"] == INSTANCE_ID
        assert fake.last("webhook/register")["headers"]["x-tdai-user-key"] == SYSTEM_ADMIN_KEY

    def test_register_uses_the_configured_webhook_url_and_keeps_the_public_origin(
        self, admin_client, workspace, fake, settings
    ):
        settings.AGENT_MEMORY_WEBHOOK_URL = (
            "http://api.plane.svc.cluster.local:8000/api/v1/integrations/agent-memory/webhook/"
        )
        save(admin_client, workspace)

        body = fake.last("webhook/register")["body"]
        assert body["url"] == "http://api.plane.svc.cluster.local:8000/api/v1/integrations/agent-memory/webhook/"
        assert body["plane_host"] == "https://plane.example.test"

    def test_register_uses_the_address_given_on_save_and_returns_it(self, admin_client, workspace, fake):
        address = "http://plane-api.internal:8000/api/v1/integrations/agent-memory/webhook/"
        response = save(admin_client, workspace, webhook_url=address)

        assert response.status_code == 200, response.data
        assert fake.last("webhook/register")["body"]["url"] == address
        assert response.data["webhook_url"] == address

    def test_resave_with_a_new_address_registers_it(self, admin_client, workspace, fake):
        save(admin_client, workspace)
        address = "http://plane-api.internal:8000/api/v1/integrations/agent-memory/webhook/"
        response = save(admin_client, workspace, webhook_url=address)

        assert response.status_code == 200, response.data
        assert fake.last("webhook/register")["body"]["url"] == address

    def test_default_address_is_returned_and_not_stored(self, admin_client, workspace, fake):
        default = "https://plane.example.test/api/v1/integrations/agent-memory/webhook/"
        response = save(admin_client, workspace, webhook_url=default)

        assert response.status_code == 200, response.data
        assert response.data["webhook_url"] == default
        assert "webhook_url" not in WorkspaceExtension.objects.get(workspace=workspace).config

    @pytest.mark.parametrize("address", ["not a url", "ftp://plane.example.test/hook", "http://" + "a" * 1000])
    def test_invalid_address_is_refused_without_a_call(self, admin_client, workspace, fake, address):
        response = save(admin_client, workspace, webhook_url=address)

        assert response.status_code == 400
        assert response.data["error"] == "agent_memory_webhook_url_invalid"
        assert fake.count("webhook/register") == 0

    def test_key_that_is_not_system_admin_stores_nothing(self, admin_client, workspace, fake):
        response = save(admin_client, workspace, admin_key=MEMBER_KEY)

        assert response.status_code == 400
        assert response.json() == {"error": "agent_memory_not_system_admin"}
        assert not WorkspaceExtension.objects.filter(workspace=workspace).exists()
        assert fake.count("webhook/register") == 0

    def test_unknown_key_is_refused(self, admin_client, workspace, fake):
        response = save(admin_client, workspace, admin_key="not-a-key")

        assert response.json() == {"error": "agent_memory_not_system_admin"}

    def test_team_the_key_cannot_list_stores_nothing(self, admin_client, workspace, fake):
        response = save(admin_client, workspace, team_id="team-404")

        assert response.status_code == 400
        assert response.json() == {"error": "agent_memory_team_not_found"}
        assert not WorkspaceExtension.objects.filter(workspace=workspace).exists()
        assert fake.count("webhook/register") == 0

    def test_team_registered_by_another_workspace_is_refused_without_a_call(
        self, admin_client, workspace, fake, create_user
    ):
        other = Workspace.objects.create(name="Other", slug="other-workspace", owner=create_user)
        WorkspaceExtension.objects.create(
            workspace=other,
            kind=WorkspaceExtensionKind.AGENT_MEMORY,
            status=WorkspaceExtensionStatus.REGISTERED,
            config={"team_id": "team-1"},
        )

        response = save(admin_client, workspace)

        assert response.json() == {"error": "agent_memory_team_in_use"}
        assert fake.calls == []

    def test_conflict_reported_by_agent_memory_gives_the_same_code(self, admin_client, workspace, fake):
        fake.overrides["webhook/register"] = panel_envelope(code=409, message="team_mapped_to_other_workspace")

        response = save(admin_client, workspace)

        assert response.status_code == 400
        assert response.json() == {"error": "agent_memory_team_in_use"}
        assert not WorkspaceExtension.objects.filter(workspace=workspace).exists()

    def test_failed_registration_stores_nothing(self, admin_client, workspace, fake):
        fake.overrides["webhook/register"] = raw_response(502, b"<html>Bad Gateway</html>", "text/html")

        response = save(admin_client, workspace)

        assert response.status_code == 502
        assert response.json() == {"error": "agent_memory_error"}
        assert not WorkspaceExtension.objects.filter(workspace=workspace).exists()

    def test_resave_with_the_same_team_keeps_the_secret(self, admin_client, workspace, fake):
        save(admin_client, workspace)
        first = row_for(workspace)
        cipher, secret = first.webhook_secret, decrypt_data(first.webhook_secret)

        response = save(admin_client, workspace, admin_key=None)

        assert response.status_code == 200
        body = fake.last("webhook/register")["body"]
        assert body["secret"] == secret and "rotate_secret" not in body
        row = row_for(workspace)
        assert row.webhook_secret == cipher
        assert fake.webhook_for(workspace.slug)[1]["secret"] == secret
        assert fake.count("webhook/delete") == 0

    def test_resave_with_a_new_team_rotates_the_secret_and_keeps_the_webhook(self, admin_client, workspace, fake):
        save(admin_client, workspace)
        first = row_for(workspace)
        old_secret, old_id = decrypt_data(first.webhook_secret), first.remote_webhook_id

        response = save(admin_client, workspace, team_id="team-2")

        assert response.status_code == 200
        body = fake.last("webhook/register")["body"]
        assert body["rotate_secret"] is True and body["secret"] != old_secret
        row = row_for(workspace)
        new_secret = decrypt_data(row.webhook_secret)
        assert new_secret == body["secret"] != old_secret
        assert row.remote_webhook_id == old_id
        assert row.config["team_id"] == "team-2"
        assert fake.count("webhook/delete") == 0
        assert fake.webhook_for(workspace.slug)[1]["secret"] == new_secret

    @staticmethod
    def keep_remote_secret(fake):
        """Make Agent-Memory register normally but report that it kept its own secret."""
        original = fake._webhook_register

        def register_unchanged(call):
            status, headers, body = original(call)
            payload = json.loads(body)
            payload["data"]["secret_changed"] = False
            return status, headers, json.dumps(payload).encode()

        fake.overrides["webhook/register"] = register_unchanged

    def test_rotation_ignored_by_agent_memory_keeps_the_stored_secret_for_the_same_remote(
        self, admin_client, workspace, fake
    ):
        save(admin_client, workspace)
        before = row_for(workspace).webhook_secret
        self.keep_remote_secret(fake)

        response = save(admin_client, workspace, team_id="team-2")

        assert response.status_code == 200
        row = row_for(workspace)
        assert row.webhook_secret == before and row.config["team_id"] == "team-2"
        assert row.status == WorkspaceExtensionStatus.REGISTERED and row.remote_webhook_id
        assert fake.count("webhook/delete") == 0 and len(fake.webhooks) == 1

    def test_rotation_ignored_by_agent_memory_on_a_first_save_undoes_the_registration(
        self, admin_client, workspace, fake
    ):
        self.keep_remote_secret(fake)

        response = save(admin_client, workspace)

        assert response.status_code == 502
        assert response.json() == {"error": "agent_memory_error"}
        assert fake.webhooks == {} and fake.count("webhook/delete") == 1
        assert not WorkspaceExtension.objects.filter(workspace=workspace).exists()

    def test_resave_through_another_url_of_the_same_registration_keeps_it(self, admin_client, workspace, fake, mocker):
        save(admin_client, workspace)
        webhook_id = row_for(workspace).remote_webhook_id

        response = save(admin_client, workspace, base_url="http://agent-memory-alias.test:3000")

        assert response.status_code == 200
        assert fake.count("webhook/delete") == 0
        assert list(fake.webhooks) == [webhook_id]
        row = row_for(workspace)
        assert row.base_url == "http://agent-memory-alias.test:3000" and row.remote_webhook_id == webhook_id
        assert row.status == WorkspaceExtensionStatus.REGISTERED

    def test_delivery_signed_with_the_new_secret_during_a_first_save_is_retryable(
        self, admin_client, workspace, fake, create_user
    ):
        board = make_board(workspace, create_user)
        issue = make_issue(board)
        seen = {}
        original = fake._webhook_register

        def deliver_while_saving(call):
            secret = call["body"]["secret"]
            raw = encode(session_body(issue))
            seen["raw"], seen["secret"] = raw, secret
            seen["status"] = post_signed(APIClient(), raw, secret=secret).status_code
            return original(call)

        fake.overrides["webhook/register"] = deliver_while_saving

        assert save(admin_client, workspace).status_code == 200

        assert seen["status"] == 503
        assert not WorkItemSession.objects.exists()
        assert post_signed(APIClient(), seen["raw"], secret=seen["secret"]).status_code == 200
        assert WorkItemSession.objects.count() == 1
        assert "pending" not in row_for(workspace).config

    def test_delivery_for_a_new_team_during_a_team_change_is_retryable(
        self, admin_client, workspace, fake, create_user
    ):
        save(admin_client, workspace)
        board = make_board(workspace, create_user)
        issue = make_issue(board)
        seen = {}
        original = fake._webhook_register

        def deliver_while_saving(call):
            body = session_body(issue)
            body["team_id"] = "team-2"
            seen["status"] = post_signed(APIClient(), encode(body), secret=call["body"]["secret"]).status_code
            return original(call)

        fake.overrides["webhook/register"] = deliver_while_saving

        assert save(admin_client, workspace, team_id="team-2").status_code == 200
        assert seen["status"] == 503

    def test_failed_registration_removes_the_pending_secret(self, admin_client, workspace, fake, create_user):
        save(admin_client, workspace)
        fake.overrides["webhook/register"] = raw_response(502, b"<html>Bad Gateway</html>", "text/html")

        assert save(admin_client, workspace, team_id="team-2").status_code == 502

        assert "pending" not in row_for(workspace).config

    def test_panel_error_text_is_never_logged(self, admin_client, workspace, fake, caplog):
        caplog.set_level(logging.DEBUG)
        key_sentinel = SYSTEM_ADMIN_KEY
        seen = {}

        def echo(call):
            seen["secret"] = call["body"]["secret"]
            return panel_envelope(code=500, message=f"upstream rejected key {key_sentinel} secret {seen['secret']}")

        fake.overrides["webhook/register"] = echo

        assert save(admin_client, workspace).status_code == 502

        assert key_sentinel not in caplog.text and seen["secret"] not in caplog.text
        fake.overrides["team/list"] = panel_envelope(code=500, message=f"echo {key_sentinel}")
        admin_client.post(
            extension_url(workspace, "agent-memory/teams/"),
            {"base_url": BASE_URL, "admin_key": key_sentinel},
            format="json",
        )
        assert key_sentinel not in caplog.text

    def test_logged_error_carries_the_fixed_code(self, admin_client, workspace, fake, caplog):
        caplog.set_level(logging.WARNING)
        fake.overrides["webhook/register"] = panel_envelope(code=500, message="boom")

        save(admin_client, workspace)

        assert "agent_memory_error" in caplog.text

    def test_resave_at_another_agent_memory_deletes_the_old_registration(self, admin_client, workspace, mocker):
        old_fake, new_fake = FakeAgentMemory(), FakeAgentMemory(instances=["other"])
        fakes = {"agent-memory.test": old_fake, "agent-memory-two.test": new_fake}
        mocker.patch(
            "plane.extensions.agent_memory_client._send",
            side_effect=lambda method, url, headers, body: fakes[urlsplit(url).hostname](method, url, headers, body),
        )
        save(admin_client, workspace)
        old_id = row_for(workspace).remote_webhook_id

        response = save(admin_client, workspace, base_url="http://agent-memory-two.test:3000")

        assert response.status_code == 200
        assert old_fake.count("webhook/delete") == 1
        assert old_fake.last("webhook/delete")["body"] == {"webhook_id": old_id}
        assert old_fake.last("webhook/delete")["headers"]["x-tdai-user-key"] == SYSTEM_ADMIN_KEY
        assert old_fake.webhooks == {}
        assert len(new_fake.webhooks) == 1
        assert row_for(workspace).base_url == "http://agent-memory-two.test:3000"

    def test_local_commit_failure_after_a_new_secret_undoes_the_registration(
        self, admin_client, workspace, fake, mocker
    ):
        save(admin_client, workspace)
        original = WorkspaceExtension.save
        calls = {"count": 0}

        def flaky(self, *args, **kwargs):
            is_final_write = self.status == WorkspaceExtensionStatus.REGISTERED and "pending" not in (self.config or {})
            if is_final_write and calls["count"] == 0:
                calls["count"] += 1
                raise DatabaseError("write failed")
            return original(self, *args, **kwargs)

        mocker.patch.object(WorkspaceExtension, "save", flaky)

        response = save(admin_client, workspace, team_id="team-2")

        assert response.status_code == 500
        assert response.json() == {"error": "agent_memory_save_failed"}
        assert fake.webhooks == {}
        row = row_for(workspace)
        assert row.status == WorkspaceExtensionStatus.DISABLED
        assert row.admin_key == "" and row.webhook_secret == "" and row.remote_webhook_id == ""

    def test_local_commit_failure_without_a_new_secret_leaves_the_row(self, admin_client, workspace, fake, mocker):
        save(admin_client, workspace)
        before = row_for(workspace)
        snapshot = (before.admin_key, before.webhook_secret, before.remote_webhook_id, before.status)
        mocker.patch.object(WorkspaceExtension, "save", side_effect=DatabaseError("write failed"))

        response = save(admin_client, workspace, admin_key=None)

        assert response.status_code == 500
        assert response.json() == {"error": "agent_memory_save_failed"}
        mocker.stopall()
        after = row_for(workspace)
        assert (after.admin_key, after.webhook_secret, after.remote_webhook_id, after.status) == snapshot
        assert fake.count("webhook/delete") == 0

    def test_blank_key_with_the_same_url_keeps_the_stored_key(self, admin_client, workspace, fake):
        save(admin_client, workspace)

        response = save(admin_client, workspace, admin_key=None)

        assert response.status_code == 200
        assert fake.last("webhook/register")["headers"]["x-tdai-user-key"] == SYSTEM_ADMIN_KEY

    def test_blank_key_with_a_new_url_is_refused(self, admin_client, workspace, fake):
        save(admin_client, workspace)
        calls_before = len(fake.calls)

        response = save(admin_client, workspace, base_url="http://other.test:3000", admin_key=None)

        assert response.status_code == 400
        assert response.json() == {"error": "admin_key_required"}
        assert len(fake.calls) == calls_before

    def test_url_with_credentials_is_refused(self, admin_client, workspace, fake):
        response = save(admin_client, workspace, base_url="http://user:pw@agent-memory.test:3000")

        assert response.json() == {"error": "agent_memory_bad_url"}
        assert fake.calls == []

    def test_several_instances_are_refused(self, admin_client, workspace, mocker):
        install_fake_agent_memory(mocker, FakeAgentMemory(instances=["one", "two"]))

        response = save(admin_client, workspace)

        assert response.json() == {"error": "agent_memory_instance_ambiguous"}

    def test_teams_endpoint_lists_the_teams_of_the_key(self, admin_client, workspace, fake):
        response = admin_client.post(
            extension_url(workspace, "agent-memory/teams/"),
            {"base_url": BASE_URL, "admin_key": SYSTEM_ADMIN_KEY},
            format="json",
        )

        assert response.status_code == 200
        assert response.json() == {
            "teams": [{"team_id": "team-1", "name": "Platform"}, {"team_id": "team-2", "name": "Games"}]
        }

    def test_private_address_is_refused_unless_listed(self, admin_client, workspace, settings):
        settings.EXTENSION_ALLOWED_HOSTS = []
        settings.EXTENSION_ALLOWED_IPS = []

        response = admin_client.post(
            extension_url(workspace, "agent-memory/teams/"),
            {"base_url": "http://10.0.0.5:3000", "admin_key": SYSTEM_ADMIN_KEY},
            format="json",
        )

        assert response.status_code == 400
        assert response.json() == {"error": "agent_memory_bad_url"}


@pytest.mark.django_db(transaction=True)
class TestSerialization:
    def test_two_saves_of_one_workspace_run_one_after_the_other(self, workspace, fake, create_user):
        order = []
        original = fake._webhook_register

        def slow_register(call):
            order.append("start")
            time.sleep(0.4)
            result = original(call)
            order.append("end")
            return result

        fake._webhook_register = slow_register
        results = []

        def run():
            try:
                results.append(save(client_for_user(create_user), workspace).status_code)
            finally:
                connection.close()

        threads = [threading.Thread(target=run) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)

        assert results == [200, 200]
        assert order == ["start", "end", "start", "end"]
        bodies = [call["body"] for call in fake.calls if call["action"] == "webhook/register"]
        assert sorted("rotate_secret" in body for body in bodies) == [False, True]


@pytest.mark.django_db
class TestDisable:
    def test_deletes_the_webhook_and_clears_the_key_without_revoking_it(self, admin_client, workspace, fake):
        save(admin_client, workspace)
        webhook_id = row_for(workspace).remote_webhook_id

        response = admin_client.post(extension_url(workspace, "agent-memory/disable/"))

        assert response.status_code == 200
        assert response.json()["remote_errors"] == []
        assert response.json()["extension"]["status"] == "disabled"
        assert response.json()["extension"]["has_admin_key"] is False
        assert fake.last("webhook/delete")["body"] == {"webhook_id": webhook_id}
        assert {call["action"] for call in fake.calls} <= {
            "instances",
            "auth/verify",
            "team/list",
            "webhook/register",
            "webhook/delete",
        }
        row = row_for(workspace)
        assert row.admin_key == "" and row.webhook_secret == "" and row.remote_webhook_id == ""
        assert row.base_url == BASE_URL and row.config["team_id"] == "team-1"
        assert fake.webhooks == {}

    def test_clears_the_key_even_when_agent_memory_fails(self, admin_client, workspace, fake):
        save(admin_client, workspace)
        fake.overrides["webhook/delete"] = raw_response(502, b"<html>Bad Gateway</html>", "text/html")

        response = admin_client.post(extension_url(workspace, "agent-memory/disable/"))

        assert response.status_code == 200
        assert response.json()["remote_errors"] == ["agent_memory_error"]
        row = row_for(workspace)
        assert row.admin_key == "" and row.webhook_secret == "" and row.status == WorkspaceExtensionStatus.DISABLED

    def test_unknown_extension_is_not_found(self, admin_client, workspace, fake):
        assert admin_client.post(extension_url(workspace, "agent-memory/disable/")).status_code == 404


class TestClientDecoding:
    @pytest.fixture
    def script(self, mocker):
        def install(status, body, content_type="application/json"):
            mocker.patch(
                "plane.extensions.agent_memory_client._send",
                return_value=raw_response(status, body, content_type),
            )

        return install

    def test_envelope_with_code_zero_returns_the_data(self, script):
        script(
            200, {"code": 0, "message": "ok", "request_id": "r", "data": {"webhook_id": "wh-1", "secret_changed": True}}
        )

        result = client.register_webhook(
            BASE_URL, INSTANCE_ID, "k", team_id="t", url="u", secret="s" * 16, plane_host="h", workspace_slug="w"
        )

        assert result == ("wh-1", True)

    def test_team_conflict_maps_to_team_in_use(self, script):
        script(409, {"code": 409, "message": "team_mapped_to_other_workspace", "request_id": "r", "data": None})

        with pytest.raises(AgentMemoryError) as error:
            client.register_webhook(
                BASE_URL, INSTANCE_ID, "k", team_id="t", url="u", secret="s" * 16, plane_host="h", workspace_slug="w"
            )

        assert error.value.code == "agent_memory_team_in_use"

    def test_missing_webhook_counts_as_deleted(self, script):
        script(404, {"code": 404, "message": "webhook_not_found", "request_id": "r", "data": None})

        client.delete_webhook(BASE_URL, INSTANCE_ID, "k", "wh-1")

    def test_team_not_found(self, script):
        script(404, {"code": 404, "message": "team_not_found: t", "request_id": "r", "data": None})

        with pytest.raises(AgentMemoryError) as error:
            client.register_webhook(
                BASE_URL, INSTANCE_ID, "k", team_id="t", url="u", secret="s" * 16, plane_host="h", workspace_slug="w"
            )

        assert error.value.code == "agent_memory_team_not_found"

    def test_missing_instance_header_is_a_generic_error(self, script):
        script(400, {"error": "MISSING_INSTANCE_ID"})

        with pytest.raises(AgentMemoryError) as error:
            client.verify_admin(BASE_URL, INSTANCE_ID, "k")

        assert error.value.code == "agent_memory_error"

    def test_html_error_page_is_a_generic_error(self, script):
        script(502, b"<html>Bad Gateway</html>", "text/html")

        with pytest.raises(AgentMemoryError) as error:
            client.list_teams(BASE_URL, INSTANCE_ID, "k")

        assert error.value.code == "agent_memory_error"

    def test_unauthorized_means_not_system_admin(self, script):
        script(401, {"code": 401, "message": "invalid_user_key", "request_id": "r", "data": None})

        with pytest.raises(AgentMemoryError) as error:
            client.verify_admin(BASE_URL, INSTANCE_ID, "k")

        assert error.value.code == "agent_memory_not_system_admin"

    def test_instances_body_with_one_and_two_instances(self, script):
        script(200, {"instances": [{"instance_id": "only", "name": "Only"}], "capabilities": {}})
        assert client.resolve_instance(BASE_URL) == "only"

        script(200, {"instances": [{"instance_id": "a"}, {"instance_id": "b"}]})
        with pytest.raises(AgentMemoryError) as error:
            client.resolve_instance(BASE_URL)
        assert error.value.code == "agent_memory_instance_ambiguous"

    def test_team_list_reads_every_page(self, mocker):
        fake = install_fake_agent_memory(mocker)
        fake.page_size = 1

        teams = client.list_teams(BASE_URL, INSTANCE_ID, SYSTEM_ADMIN_KEY)

        assert [team["team_id"] for team in teams] == ["team-1", "team-2"]
        assert fake.count("team/list") == 2


class FakeSocketResponse:
    """The parts of a ``requests`` response that the client reads."""

    def __init__(self, status_code=200, body=b"", headers=None):
        self.status_code = status_code
        self.headers = headers or {"Content-Type": "application/json"}
        self.raw = self
        self._chunks = [body] if body else []

    def read1(self, size, decode_content=False):
        return self._chunks.pop(0) if self._chunks else b""

    def close(self):
        pass


class TestOutboundAllowlist:
    INSTANCES = json.dumps({"instances": [{"instance_id": "default"}]}).encode()

    @pytest.fixture
    def transport(self, mocker):
        return mocker.patch(
            "plane.utils.url_security._request_to_ip", return_value=FakeSocketResponse(200, self.INSTANCES)
        )

    def test_private_host_is_reached_when_its_name_is_allowed(self, settings, mocker, transport):
        settings.EXTENSION_ALLOWED_HOSTS = ["panel.tailnet"]
        settings.EXTENSION_ALLOWED_IPS = []
        mocker.patch(
            "plane.utils.ip_address.socket.getaddrinfo",
            return_value=[(2, 1, 6, "", ("10.1.2.3", 0))],
        )

        assert client.resolve_instance("http://panel.tailnet:3000") == "default"

        assert transport.call_count == 1 and transport.call_args.args[3] == "10.1.2.3"

    def test_private_address_is_reached_when_its_network_is_allowed(self, settings, transport):
        settings.EXTENSION_ALLOWED_HOSTS = []
        settings.EXTENSION_ALLOWED_IPS = [ipaddress.ip_network("10.0.0.0/8")]

        assert client.resolve_instance("http://10.1.2.3:3000") == "default"

        assert transport.call_count == 1

    def test_private_address_outside_the_allowed_network_is_refused(self, settings, transport):
        settings.EXTENSION_ALLOWED_HOSTS = []
        settings.EXTENSION_ALLOWED_IPS = [ipaddress.ip_network("192.168.0.0/16")]

        with pytest.raises(AgentMemoryError) as error:
            client.resolve_instance("http://10.1.2.3:3000")

        assert error.value.code == "agent_memory_bad_url" and transport.call_count == 0

    def test_redirect_is_refused_without_a_second_request(self, settings, mocker):
        settings.EXTENSION_ALLOWED_HOSTS = []
        settings.EXTENSION_ALLOWED_IPS = [ipaddress.ip_network("10.0.0.0/8")]
        transport = mocker.patch(
            "plane.utils.url_security._request_to_ip",
            return_value=FakeSocketResponse(302, b"", {"Location": "http://10.9.9.9:3000/elsewhere"}),
        )

        with pytest.raises(AgentMemoryError) as error:
            client.resolve_instance("http://10.1.2.3:3000")

        assert error.value.code == "agent_memory_error"
        assert transport.call_count == 1
