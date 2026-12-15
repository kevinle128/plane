# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import hashlib
from pathlib import Path

import anyio
import pytest
from mcp import Client

from plane_mcp import server, skills


def run_with_client(fn):
    async def main():
        async with Client(server.mcp) as client:
            return await fn(client)

    return anyio.run(main)


@pytest.mark.unit
class TestSkillFiles:
    def test_all_skills_are_loaded(self):
        assert sorted(skills.SKILLS) == ["new-plane-module", "new-plane-task", "ship-plane-task"]

    def test_front_matter_name_matches_the_directory(self):
        for directory in skills.SKILLS_DIR.iterdir():
            skill = skills.SKILLS[directory.name]
            assert skill.entry["frontmatter"]["name"] == directory.name
            assert skill.entry["frontmatter"]["description"]

    def test_digest_and_size_match_the_file_bytes(self):
        for name, skill in skills.SKILLS.items():
            raw = Path(skills.SKILLS_DIR, name, "SKILL.md").read_bytes()
            resource = skill.entry["resources"][0]
            assert resource["uri"] == skill.uri == f"skill://{name}/SKILL.md"
            assert resource["digest"] == "sha256:" + hashlib.sha256(raw).hexdigest()
            assert resource["size"] == len(raw)
            assert skill.text == raw.decode("utf-8")

    def test_instructions_name_all_skills(self):
        text = skills.instructions()

        assert all(name in text for name in ("new-plane-module", "new-plane-task", "ship-plane-task"))
        assert "get_skill" in text
        assert "list_plane_modules" in text

    def test_new_task_skill_covers_the_module_steps(self):
        text = skills.SKILLS["new-plane-task"].text

        assert "list_plane_modules" in text and "module_id" in text

    def test_new_task_skill_previews_and_passes_the_repository(self):
        text = skills.SKILLS["new-plane-task"].text
        preview, create = text.split("**Preview.**", 1)[1].split("**Create.**", 1)
        assert "repository" in preview
        assert "credentials" in preview
        assert "`repository`" in create
        assert "`git remote get-url origin`" in create

    def test_new_module_skill_checks_structure_and_asks_before_writing(self):
        text = skills.SKILLS["new-plane-module"].text
        assert text.index("Read the project structure first") < text.index("plans/*/roadmap.md")
        assert "ask which" in text.lower()
        assert "preview" in text.lower()
        assert "ambiguous" in text.lower()
        assert "Never delete" in text


EXISTING_TOOLS = {
    "search_plane_tasks",
    "get_plane_task",
    "list_plane_modules",
    "create_plane_task",
    "create_plane_module",
    "get_plane_module",
    "add_plane_task_relation",
    "update_plane_task",
    "get_skill",
}
READ_ONLY_TOOLS = {
    "list_plane_states",
    "list_plane_task_comments",
    "list_plane_projects",
    "list_plane_labels",
    "list_plane_members",
    "list_plane_cycles",
    "list_plane_task_links",
    "get_plane_task_activity",
    "list_plane_task_attachments",
    "get_plane_task_attachment",
    "search_plane_tasks",
    "get_plane_task",
    "list_plane_modules",
    "get_plane_module",
    "get_skill",
}
DESTRUCTIVE_TOOLS = {"delete_plane_task", "delete_plane_task_link"}
EXPECTED_TOOLS = (
    EXISTING_TOOLS
    | READ_ONLY_TOOLS
    | DESTRUCTIVE_TOOLS
    | {
        "add_plane_task_comment",
        "update_plane_task_comment",
        "join_plane_project",
        "create_plane_cycle",
        "add_plane_tasks_to_cycle",
        "remove_plane_task_from_cycle",
        "add_plane_tasks_to_module",
        "remove_plane_task_from_module",
        "add_plane_task_link",
        "create_plane_tasks",
    }
)


@pytest.mark.unit
class TestServerSurface:
    def test_tools_list_has_the_supported_tools(self):
        async def check(client):
            return {tool.name for tool in (await client.list_tools()).tools}

        assert run_with_client(check) == EXPECTED_TOOLS

    def test_server_instructions_name_every_tool(self):
        async def check(client):
            return client.instructions

        text = run_with_client(check)

        assert [name for name in EXPECTED_TOOLS if name not in text] == []

    def test_every_tool_is_marked_read_only_or_not(self):
        async def check(client):
            return {tool.name: tool.annotations for tool in (await client.list_tools()).tools}

        annotations = run_with_client(check)

        for name in READ_ONLY_TOOLS:
            assert annotations[name].read_only_hint is True, name
        for name in DESTRUCTIVE_TOOLS:
            assert annotations[name].destructive_hint is True, name
        for name in EXPECTED_TOOLS - READ_ONLY_TOOLS - DESTRUCTIVE_TOOLS:
            assert annotations[name].read_only_hint is False, name
            assert annotations[name].destructive_hint is False, name

    def test_server_instructions_name_all_skills(self):
        async def check(client):
            return client.instructions

        text = run_with_client(check)

        assert all(name in text for name in ("new-plane-module", "new-plane-task", "ship-plane-task"))

    def test_get_skill_returns_the_same_text_as_the_resource(self):
        async def check(client):
            called = await client.call_tool("get_skill", {"name": "ship-plane-task"})
            read = await client.read_resource("skill://ship-plane-task/SKILL.md")
            return called.content[0].text, read.contents[0].text

        from_tool, from_resource = run_with_client(check)

        assert from_tool == from_resource == skills.SKILLS["ship-plane-task"].text

    def test_get_skill_with_an_unknown_name_is_a_tool_error(self):
        async def check(client):
            return await client.call_tool("get_skill", {"name": "nope"})

        result = run_with_client(check)

        assert result.is_error is True
        assert "new-plane-task" in result.content[0].text
