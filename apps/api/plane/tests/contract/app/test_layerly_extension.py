# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""The workspace settings of the Layerly key."""

import hashlib
import json

import pytest

from plane.db.models import Workspace, WorkspaceExtension, WorkspaceMember
from plane.tests.agent_git_fixtures import client_for_user, make_workspace_user

pytestmark = [pytest.mark.contract, pytest.mark.django_db]

SHOWN_FIELDS = {"kind", "status", "enabled_by", "enabled_at"}


def layerly_url(workspace):
    return f"/api/workspaces/{workspace.slug}/extensions/layerly/"


def row_for(workspace):
    return WorkspaceExtension.objects.get(workspace=workspace, kind="layerly")


def create(api, workspace):
    response = api.post(layerly_url(workspace), {}, format="json")
    assert response.status_code == 200, response.status_code
    return response.json()


def digest(key):
    return hashlib.sha256(key.encode()).hexdigest()


class TestCreate:
    def test_returns_the_key_once_and_stores_only_its_hash(self, session_client, workspace, create_user):
        body = create(session_client, workspace)

        key = body["key"]
        assert set(body) == {"key", "extension"}
        assert key.startswith("plane_layerly_") and len(key) > 40
        assert set(body["extension"]) == SHOWN_FIELDS
        assert body["extension"]["kind"] == "layerly" and body["extension"]["status"] == "registered"

        row = row_for(workspace)
        stored = [str(getattr(row, field.attname)) for field in row._meta.concrete_fields]
        assert not any(key in value for value in stored)
        assert digest(key) in json.dumps(row.config)

    def test_neither_the_read_nor_the_list_holds_the_key_or_its_hash(self, session_client, workspace):
        key = create(session_client, workspace)["key"]

        read = session_client.get(layerly_url(workspace))
        listing = session_client.get(f"/api/workspaces/{workspace.slug}/extensions/")

        assert read.status_code == 200 and set(read.json()) == SHOWN_FIELDS
        assert [set(item) for item in listing.json()["extensions"]] == [SHOWN_FIELDS]
        for response in (read, listing):
            text = response.content.decode()
            assert key not in text and digest(key) not in text

    def test_creating_again_replaces_the_key_and_records_who_and_when(self, session_client, workspace, create_user):
        first = create(session_client, workspace)
        other_admin = make_workspace_user(workspace, 20)

        second = create(client_for_user(other_admin), workspace)

        assert second["key"] != first["key"]
        assert WorkspaceExtension.objects.filter(workspace=workspace, kind="layerly").count() == 1
        assert second["extension"]["enabled_by"]["id"] == str(other_admin.id)
        assert second["extension"]["enabled_at"] > first["extension"]["enabled_at"]
        assert digest(first["key"]) not in json.dumps(row_for(workspace).config)


class TestTurnOff:
    def test_disables_and_drops_the_hash(self, session_client, workspace):
        key = create(session_client, workspace)["key"]

        response = session_client.delete(layerly_url(workspace))

        assert response.status_code == 200
        assert response.json()["extension"]["status"] == "disabled"
        row = row_for(workspace)
        assert row.status == "disabled" and digest(key) not in json.dumps(row.config)

    def test_nothing_to_turn_off_is_404(self, session_client, workspace):
        response = session_client.delete(layerly_url(workspace))

        assert response.status_code == 404 and response.json() == {"error": "not_found"}
        assert session_client.get(layerly_url(workspace)).status_code == 404


class TestPermissions:
    def test_member_reads_and_cannot_change(self, session_client, workspace):
        create(session_client, workspace)
        stored = row_for(workspace).config
        member = client_for_user(make_workspace_user(workspace, 15))

        assert member.get(layerly_url(workspace)).status_code == 200
        assert member.post(layerly_url(workspace), {}, format="json").status_code == 403
        assert member.delete(layerly_url(workspace)).status_code == 403
        assert row_for(workspace).config == stored and row_for(workspace).status == "registered"

    def test_guest_cannot_read(self, session_client, workspace):
        create(session_client, workspace)
        guest = client_for_user(make_workspace_user(workspace, 5))

        assert guest.get(layerly_url(workspace)).status_code == 403

    def test_an_admin_of_another_workspace_is_refused(self, workspace):
        outsider = make_workspace_user(Workspace.objects.create(name="Other", owner=workspace.owner, slug="other"), 20)
        api = client_for_user(outsider)

        assert api.get(layerly_url(workspace)).status_code == 403
        assert api.post(layerly_url(workspace), {}, format="json").status_code == 403
        assert api.delete(layerly_url(workspace)).status_code == 403
        assert not WorkspaceExtension.objects.filter(workspace=workspace).exists()
        assert WorkspaceMember.objects.filter(workspace=workspace, member=outsider).count() == 0


class TestOtherExtensions:
    def test_the_list_still_describes_the_other_kinds_as_before(self, session_client, workspace):
        for kind in ("agent_memory", "git_event_hub", "ocr"):
            WorkspaceExtension.objects.create(workspace=workspace, kind=kind)
        create(session_client, workspace)

        listing = session_client.get(f"/api/workspaces/{workspace.slug}/extensions/").json()["extensions"]

        by_kind = {item["kind"]: set(item) for item in listing}
        hub = {"base_url", "has_admin_key", "last_error", "webhook_url", "kinds", "last_delivery_at"}
        assert by_kind["agent_memory"] == SHOWN_FIELDS | {
            "base_url",
            "team_id",
            "team_name",
            "has_admin_key",
            "last_error",
            "webhook_url",
        }
        assert by_kind["git_event_hub"] == SHOWN_FIELDS | hub | {"providers"}
        assert by_kind["ocr"] == SHOWN_FIELDS | hub
        assert by_kind["layerly"] == SHOWN_FIELDS
