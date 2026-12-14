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


@pytest.mark.unit
class TestServerSurface:
    def test_tools_list_has_the_supported_tools(self):
        async def check(client):
            return {tool.name for tool in (await client.list_tools()).tools}

        assert run_with_client(check) == {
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
