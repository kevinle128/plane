# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""The skills of the Plane MCP and the Skills extension that serves them.

A client that supports the Skills extension (protocol revision 2026-07-28)
discovers it through server/discover and reads the files through skills/list,
skills/get and resources/read. Other clients use the fallback: the server
instructions list the skills and the get_skill tool returns their text.
The MCP SDK ships no server-side Skills helper yet, so the extension is written here.
"""

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from mcp.server.extension import Extension, MethodBinding
from mcp.shared.exceptions import MCPError
from mcp_types import INVALID_PARAMS, CacheableResult, PaginatedRequestParams, RequestParams

SKILLS_EXTENSION_ID = "io.modelcontextprotocol/skills"
SKILLS_DIR = Path(__file__).parent / "skills"
# Skill files are the same for every user, so clients and shared caches may keep them.
CACHE_TTL_MS = 300_000

_FRONTMATTER = re.compile(r"\A---\n(.*?)\n---\n", re.DOTALL)


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    uri: str
    text: str
    entry: dict[str, Any]


def _load_skill(directory: Path) -> Skill:
    raw = (directory / "SKILL.md").read_bytes()
    text = raw.decode("utf-8")
    match = _FRONTMATTER.match(text)
    if match is None:
        raise ValueError(f"{directory.name}/SKILL.md has no front matter")
    frontmatter = yaml.safe_load(match.group(1))
    if frontmatter.get("name") != directory.name:
        raise ValueError(f"front matter name {frontmatter.get('name')!r} does not match directory {directory.name!r}")
    uri = f"skill://{directory.name}/SKILL.md"
    entry = {
        "uri": uri,
        "frontmatter": frontmatter,
        "resources": [{"uri": uri, "digest": "sha256:" + hashlib.sha256(raw).hexdigest(), "size": len(raw)}],
    }
    return Skill(directory.name, frontmatter["description"], uri, text, entry)


SKILLS: dict[str, Skill] = {
    path.name: _load_skill(path) for path in sorted(SKILLS_DIR.iterdir()) if (path / "SKILL.md").is_file()
}
SKILLS_BY_URI: dict[str, Skill] = {skill.uri: skill for skill in SKILLS.values()}


def instructions() -> str:
    lines = [
        "Plane MCP. Every tool calls Plane with your key, so Plane applies your roles, as in the web app.",
        "Tasks: search_plane_tasks, get_plane_task, create_plane_task, create_plane_tasks, update_plane_task, "
        "delete_plane_task, list_plane_states, add_plane_task_relation.",
        "Comments: list_plane_task_comments, add_plane_task_comment, update_plane_task_comment.",
        "Projects: list_plane_projects, join_plane_project, list_plane_labels, list_plane_members.",
        "Modules: list_plane_modules, create_plane_module, get_plane_module, add_plane_tasks_to_module, "
        "remove_plane_task_from_module.",
        "Cycles: list_plane_cycles, create_plane_cycle, add_plane_tasks_to_cycle, remove_plane_task_from_cycle.",
        "Links and history: list_plane_task_links, add_plane_task_link, delete_plane_task_link, "
        "get_plane_task_activity.",
        "Attachments: list_plane_task_attachments, get_plane_task_attachment.",
        "Skills: get_skill.",
        "Skills (load one with the Skills extension, or call get_skill(name) and follow the text):",
        *(f"- {skill.name}: {skill.description}" for skill in SKILLS.values()),
    ]
    return "\n".join(lines)


class ListSkillsParams(PaginatedRequestParams):
    pass


class GetSkillParams(RequestParams):
    uri: str


class ListSkillsResult(CacheableResult):
    skills: list[dict[str, Any]]
    ttl_ms: int = CACHE_TTL_MS
    cache_scope: str = "public"


class GetSkillResult(CacheableResult):
    skill: dict[str, Any]
    ttl_ms: int = CACHE_TTL_MS
    cache_scope: str = "public"


async def _list_skills(ctx, params: ListSkillsParams) -> ListSkillsResult:
    return ListSkillsResult(skills=[skill.entry for skill in SKILLS.values()])


async def _get_skill(ctx, params: GetSkillParams) -> GetSkillResult:
    skill = SKILLS_BY_URI.get(params.uri)
    if skill is None:
        raise MCPError(code=INVALID_PARAMS, message=f"Unknown skill: {params.uri}")
    return GetSkillResult(skill=skill.entry)


class SkillsExtension(Extension):
    identifier = SKILLS_EXTENSION_ID

    def settings(self) -> dict[str, Any]:
        return {}

    def methods(self):
        return (
            MethodBinding("skills/list", ListSkillsParams, _list_skills),
            MethodBinding("skills/get", GetSkillParams, _get_skill),
        )
