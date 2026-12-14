# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""The two discovery paths over the wire: Skills extension (2026-07-28) and the fallback (2025-11-25)."""

import hashlib

import pytest

from plane_mcp import skills

from .rpc import SKILLS_EXTENSION, legacy_call, modern_call


@pytest.mark.unit
class TestModernRevision:
    def test_discover_lists_the_skills_extension_and_the_instructions(self, running_server, valid_keys, http):
        result = modern_call(http, running_server.mcp_url, "server/discover").json()["result"]

        assert SKILLS_EXTENSION in result["capabilities"]["extensions"]
        assert "new-plane-module" in result["instructions"]
        assert "new-plane-task" in result["instructions"]
        assert "ship-plane-task" in result["instructions"]

    def test_skills_list_returns_all_entries_with_cache_fields(self, running_server, valid_keys, http):
        result = modern_call(http, running_server.mcp_url, "skills/list").json()["result"]

        assert result["resultType"] == "complete"
        assert result["ttlMs"] == 300000
        assert result["cacheScope"] == "public"
        assert "nextCursor" not in result or result["nextCursor"] is None
        assert [entry["uri"] for entry in result["skills"]] == [
            "skill://new-plane-module/SKILL.md",
            "skill://new-plane-task/SKILL.md",
            "skill://ship-plane-task/SKILL.md",
        ]

    @pytest.mark.parametrize("name", ["new-plane-module", "ship-plane-task"])
    def test_skills_get_returns_the_entry(self, running_server, valid_keys, http, name):
        skill = skills.SKILLS[name]
        result = modern_call(http, running_server.mcp_url, "skills/get", {"uri": skill.uri}).json()["result"]

        assert result["resultType"] == "complete"
        assert result["skill"] == skill.entry

    def test_resources_read_matches_the_manifest(self, running_server, valid_keys, http):
        for skill in skills.SKILLS.values():
            result = modern_call(http, running_server.mcp_url, "resources/read", {"uri": skill.uri}).json()["result"]

            text = result["contents"][0]["text"]
            raw = text.encode("utf-8")
            resource = skill.entry["resources"][0]
            assert "sha256:" + hashlib.sha256(raw).hexdigest() == resource["digest"]
            assert len(raw) == resource["size"]

    def test_skills_get_with_an_unknown_uri_is_invalid_params(self, running_server, valid_keys, http):
        body = modern_call(http, running_server.mcp_url, "skills/get", {"uri": "skill://nope/SKILL.md"}).json()

        assert body["error"]["code"] == -32602


@pytest.mark.unit
class TestLegacyRevisionFallback:
    def test_initialize_instructions_name_all_skills(self, running_server, valid_keys, http):
        result = legacy_call(
            http,
            running_server.mcp_url,
            "initialize",
            {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "test", "version": "0"}},
        ).json()["result"]

        assert "new-plane-module" in result["instructions"]
        assert "new-plane-task" in result["instructions"]
        assert "ship-plane-task" in result["instructions"]

    def test_tools_list_includes_get_skill(self, running_server, valid_keys, http):
        result = legacy_call(http, running_server.mcp_url, "tools/list").json()["result"]

        assert "get_skill" in {tool["name"] for tool in result["tools"]}

    @pytest.mark.parametrize("name", ["new-plane-module", "ship-plane-task"])
    def test_get_skill_returns_the_skill_file_text(self, running_server, valid_keys, http, name):
        result = legacy_call(
            http, running_server.mcp_url, "tools/call", {"name": "get_skill", "arguments": {"name": name}}
        ).json()["result"]

        assert result["content"][0]["text"] == skills.SKILLS[name].text
