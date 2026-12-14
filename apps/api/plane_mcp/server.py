# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Plane MCP server: task tools and skills for the Paseo plugin.

The server holds no database connection. Each tool calls the public Plane API
with the X-Api-Key of the caller, so Plane applies that user's permissions.
Run it with: uvicorn plane_mcp.server:app
"""

import re
from urllib.parse import urlsplit, urlunsplit
from typing import Any, Literal

import mistune
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.mcpserver.resources import TextResource
from mcp.server.transport_security import TransportSecuritySettings

from plane_mcp import auth, config, skills
from plane_mcp.plane_api import NO_ACCESS_MESSAGE, PlaneApi, path_segment, uuid_segment

OPEN_STATE_GROUPS = "backlog,unstarted,started"
MAX_PROJECTS_PER_SEARCH = 10
MAX_RELATED_TASKS = 20
MAX_SEARCH_LIMIT = 100
# Project identifiers may hold any character Plane accepts (Unicode included) except
# "/" and the characters Plane forbids; Plane strips the ends, so spaces (Unicode
# included, line breaks excluded) are only internal. The sequence number is ASCII digits.
_IDENTIFIER_PART = r"[^\s/&+,:;$^}{*=?@#|'<>.()%!-]+"
TASK_KEY = re.compile(rf"{_IDENTIFIER_PART}(?:[^\S\r\n]+{_IDENTIFIER_PART})*-[0-9]+")

TaskType = Literal["bug", "feature", "chore", "docs"]
TaskPriority = Literal["urgent", "high", "medium", "low", "none"]

mcp = MCPServer("plane", instructions=skills.instructions(), extensions=[skills.SkillsExtension()])

for _skill in skills.SKILLS.values():
    mcp.add_resource(TextResource(uri=_skill.uri, name="SKILL.md", mime_type="text/markdown", text=_skill.text))


def strip_remote_credentials(remote: str) -> str:
    """Drop the user and password of a URL remote, so a token in it never reaches Plane or its logs."""
    remote = remote.strip()
    if "://" not in remote:
        return remote
    try:
        parts = urlsplit(remote)
        host = parts.hostname or ""
        netloc = f"{host}:{parts.port}" if parts.port else host
    except ValueError:
        raise ToolError("The repository remote is not valid.") from None
    # Query and fragment are not part of a repository locator.
    return urlunsplit((parts.scheme, netloc, parts.path, "", ""))


def _api_key(ctx: Context) -> str:
    """The key the caller sent. It is only forwarded; Plane authenticates it on every call."""
    key = ctx.headers.get("x-api-key") if ctx.headers else None
    if not key:
        raise ToolError("Missing API key.")
    return key


def _api(ctx: Context) -> PlaneApi:
    return PlaneApi(_api_key(ctx))


def _task_url(workspace_slug: str, key: str) -> str:
    return f"{config.PUBLIC_URL}/{path_segment(workspace_slug)}/browse/{key}/"


def _state(task: dict[str, Any]) -> tuple[str | None, str | None]:
    state = task.get("state")
    if isinstance(state, dict):
        return state.get("name"), state.get("group")
    return None, None


def _project_tasks(api: PlaneApi, project: dict[str, Any], query: str, limit: int) -> list[dict[str, Any]]:
    slug, project_id = project["workspace_slug"], project["project_id"]
    page = api.get(
        f"/api/v1/workspaces/{path_segment(slug)}/projects/{uuid_segment(project_id)}/work-items/",
        {"state_group": OPEN_STATE_GROUPS, "search": query, "expand": "state", "per_page": limit},
    )
    tasks = []
    for item in page.get("results", []):
        key = f"{project['identifier']}-{item['sequence_id']}"
        state_name, state_group = _state(item)
        tasks.append(
            {
                "key": key,
                "id": item["id"],
                "title": item["name"],
                "state": state_name,
                "state_group": state_group,
                "priority": item.get("priority"),
                "workspace_slug": slug,
                "project_id": project_id,
                "url": _task_url(slug, key),
            }
        )
    return tasks


@mcp.tool()
def search_plane_tasks(
    ctx: Context,
    query: str = "",
    remote: str | None = None,
    workspace_slug: str | None = None,
    project_id: str | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    """List open Plane tasks (backlog, unstarted, started) whose title or number matches the query.

    Give `remote` (the git remote URL of the current repository), or `workspace_slug` and `project_id`.
    With `remote`, the result also lists the projects that contain the repository; an empty `projects`
    list means the repository is in no project you can use.
    """
    api = _api(ctx)
    limit = max(1, min(limit, MAX_SEARCH_LIMIT))

    if remote:
        projects = api.get("/api/v1/users/me/repository-projects/", {"remote": strip_remote_credentials(remote)})
        if project_id:
            projects = [project for project in projects if project["project_id"] == project_id]
        if workspace_slug:
            projects = [project for project in projects if project["workspace_slug"] == workspace_slug]
    elif workspace_slug and project_id:
        detail = api.get(f"/api/v1/workspaces/{path_segment(workspace_slug)}/projects/{uuid_segment(project_id)}/")
        projects = [
            {
                "workspace_slug": workspace_slug,
                "project_id": str(detail["id"]),
                "identifier": detail["identifier"],
                "name": detail["name"],
            }
        ]
    else:
        raise ToolError("Give remote, or workspace_slug and project_id.")

    projects = projects[:MAX_PROJECTS_PER_SEARCH]
    tasks: list[dict[str, Any]] = []
    for project in projects:
        tasks.extend(_project_tasks(api, project, query.strip(), limit))
    return {"projects": projects, "tasks": tasks[:limit]}


def _by_key(api: PlaneApi, workspace_slug: str, key: str) -> dict[str, Any]:
    if not TASK_KEY.fullmatch(key):
        raise ToolError(f"'{key}' is not a task key. Use the form NT-42.")
    path = f"/api/v1/workspaces/{path_segment(workspace_slug)}/work-items/{path_segment(key.upper())}/"
    return api.get(path, {"expand": "state"})


def _related_tasks(api: PlaneApi, workspace_slug: str, relations: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    related: dict[str, list[dict[str, Any]]] = {}
    remaining = MAX_RELATED_TASKS
    for relation_type, refs in relations.items():
        items: list[dict[str, Any]] = []
        for ref in refs or []:
            if remaining <= 0:
                break
            remaining -= 1
            try:
                detail = api.get(
                    f"/api/v1/workspaces/{path_segment(workspace_slug)}/projects/"
                    f"{uuid_segment(ref['project_id'])}/work-items/{uuid_segment(ref['issue_id'])}/",
                    {"expand": "project"},
                )
            except ToolError as error:
                if str(error) == NO_ACCESS_MESSAGE:
                    continue
                raise
            project = detail.get("project")
            identifier = project.get("identifier") if isinstance(project, dict) else None
            items.append({"key": f"{identifier}-{detail['sequence_id']}", "title": detail["name"]})
        if items:
            related[relation_type] = items
    return related


@mcp.tool()
def get_plane_task(ctx: Context, key: str, workspace_slug: str) -> dict[str, Any]:
    """Get one Plane task by its key (for example NT-42) with its comments and related tasks."""
    api = _api(ctx)
    task = _by_key(api, workspace_slug, key)
    slug = path_segment(workspace_slug)
    project_id = uuid_segment(task["project"])
    item_path = f"/api/v1/workspaces/{slug}/projects/{project_id}/work-items/{uuid_segment(task['id'])}"

    comments = api.get_all(f"{item_path}/comments/", {"expand": "actor", "per_page": 100})
    relations = api.get(f"{item_path}/relations/") or {}
    project_labels = api.get_all(f"/api/v1/workspaces/{slug}/projects/{project_id}/labels/", {"per_page": 100})
    label_names = {label["id"]: label["name"] for label in project_labels}
    state_name, state_group = _state(task)
    task_key = key.upper()
    return {
        "key": task_key,
        "id": task["id"],
        "title": task["name"],
        "state": state_name,
        "state_group": state_group,
        "priority": task.get("priority"),
        "labels": [label_names[label_id] for label_id in task.get("labels", []) if label_id in label_names],
        "parent": task.get("parent"),
        "target_date": task.get("target_date"),
        "description_html": task.get("description_html"),
        "url": _task_url(workspace_slug, task_key),
        "comments": [
            {
                "author": comment["actor"].get("display_name") if isinstance(comment.get("actor"), dict) else None,
                "created_at": comment.get("created_at"),
                "comment_html": comment.get("comment_html"),
            }
            for comment in comments
        ],
        "relations": _related_tasks(api, workspace_slug, relations),
    }


@mcp.tool()
def create_plane_task(
    ctx: Context,
    workspace_slug: str,
    project_id: str,
    title: str,
    description: str,
    type: TaskType,
    priority: TaskPriority = "none",
    parent_key: str | None = None,
    target_date: str | None = None,
) -> dict[str, Any]:
    """Create a Plane task. `description` is Markdown with the template headings from the new-plane-task skill.

    The task is left unassigned. Returns its key, id and link, and warnings (for example a missing type label).
    """
    api = _api(ctx)
    slug = path_segment(workspace_slug)
    project_path = f"/api/v1/workspaces/{slug}/projects/{uuid_segment(project_id)}"
    warnings: list[str] = []

    labels = api.get_all(f"{project_path}/labels/", {"per_page": 100})
    label = next((item for item in labels if item["name"].lower() == type.lower()), None)
    label_ids = [label["id"]] if label else []
    if label is None:
        warnings.append(f'label "{type}" not found in this project')

    body: dict[str, Any] = {
        "name": title,
        "description_html": mistune.html(description),
        "priority": priority,
        "labels": label_ids,
    }
    if target_date:
        body["target_date"] = target_date
    if parent_key:
        body["parent"] = _by_key(api, workspace_slug, parent_key)["id"]

    # Read the project before the write: a failure here must not leave a created task behind.
    project = api.get(f"{project_path}/")
    created = api.post(f"{project_path}/work-items/", body, {"default_assignee": "false"})
    key = f"{project['identifier']}-{created['sequence_id']}"
    return {"key": key, "id": created["id"], "url": _task_url(workspace_slug, key), "warnings": warnings}


@mcp.tool()
def get_skill(name: str) -> str:
    """Return the text of a skill (new-plane-task or ship-plane-task). Follow it step by step."""
    skill = skills.SKILLS.get(name)
    if skill is None:
        raise ToolError(f"Unknown skill '{name}'. Available skills: {', '.join(skills.SKILLS)}.")
    return skill.text


def build_app():
    streamable_app = mcp.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=config.ALLOWED_HOSTS,
            allowed_origins=config.ALLOWED_ORIGINS,
        ),
    )
    return auth.ApiKeyGate(streamable_app)


app = build_app()
