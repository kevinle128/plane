# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Plane MCP server: task tools and skills for the Paseo plugin.

The server holds no database connection. Each tool calls the public Plane API
with the X-Api-Key of the caller, so Plane applies that user's permissions.
Run it with: uvicorn plane_mcp.server:app
"""

import base64
import re
from typing import Annotated, Any, Literal, NamedTuple
from urllib.parse import urlsplit, urlunsplit

import mistune
import pydantic_core
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.mcpserver.resources import TextResource
from mcp.server.transport_security import TransportSecuritySettings
from mcp_types import CallToolResult, ImageContent, TextContent, ToolAnnotations
from pydantic import BaseModel

from plane_mcp import auth, config, skills
from plane_mcp.plane_api import (
    ExistingTaskError,
    ForbiddenError,
    NotFoundError,
    PlaneApi,
    RateLimitError,
    path_segment,
    read_signed_object,
    uuid_segment,
)

OPEN_STATE_GROUPS = "backlog,unstarted,started"
MAX_PROJECTS_PER_SEARCH = 10
MAX_RELATED_TASKS = 20
MAX_SEARCH_LIMIT = 100
MAX_DESCRIPTION_CHARS = 200
# The formats that vision models read. The size is 5 MB after base64, which bounds the
# memory of the server and the size of the answer.
SHOWN_IMAGE_TYPES = ("image/jpeg", "image/png", "image/gif", "image/webp")
MAX_SHOWN_IMAGE_BYTES = 3_750_000
IMAGE_TOO_LARGE_NOTE = "The image is too large to show. Use download_url to get it."
IMAGE_NOT_LOADED_NOTE = "The image could not be loaded. Use download_url to get it."
# Project identifiers may hold any character Plane accepts (Unicode included) except
# "/" and the characters Plane forbids; Plane strips the ends, so spaces (Unicode
# included, line breaks excluded) are only internal. The sequence number is ASCII digits.
_IDENTIFIER_PART = r"[^\s/&+,:;$^}{*=?@#|'<>.()%!-]+"
TASK_KEY = re.compile(rf"{_IDENTIFIER_PART}(?:[^\S\r\n]+{_IDENTIFIER_PART})*-[0-9]+")
PHASE_PREFIX = re.compile(r"^P([1-9][0-9]*) · ")

TaskType = Literal["bug", "feature", "chore", "docs"]
TaskPriority = Literal["urgent", "high", "medium", "low", "none"]
StateGroup = Literal["backlog", "unstarted", "started", "completed", "cancelled", "triage"]
CycleView = Literal["all", "current", "upcoming", "completed", "draft", "incomplete"]

READ_ONLY = ToolAnnotations(read_only_hint=True)
WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=False)
DESTRUCTIVE = ToolAnnotations(read_only_hint=False, destructive_hint=True)

mcp = MCPServer("plane", instructions=skills.instructions(), extensions=[skills.SkillsExtension()])

for _skill in skills.SKILLS.values():
    mcp.add_resource(TextResource(uri=_skill.uri, name="SKILL.md", mime_type="text/markdown", text=_skill.text))


def strip_remote_credentials(remote: str) -> str:
    """Drop the user and password of a URL remote, so a token in it never reaches Plane or its logs."""
    # Query and fragment are not part of a repository locator, and may hold a token.
    remote = re.split(r"[?#]", remote.strip(), maxsplit=1)[0]
    # Git remote helpers take "<transport>::<address>"; only the address locates the repository.
    remote = re.sub(r"^[a-zA-Z][a-zA-Z0-9+.-]*::", "", remote)
    # A remote with inner whitespace (a "git remote -v" line, for example) cannot be parsed safely.
    if any(char.isspace() for char in remote):
        raise ToolError("The repository remote is not valid.")
    if not re.match(r"^(?:[a-zA-Z][a-zA-Z0-9+.-]*:)?//", remote):
        # Schemeless remote: the user info ends at the last "@" before the first "/".
        stripped = re.sub(r"^[^/]+@", "", remote)
        # An "@" left after a "/" may still hold user info that cannot be told apart from the path.
        if stripped.startswith("/") or "@" in stripped:
            raise ToolError("The repository remote is not valid.")
        return stripped
    try:
        parts = urlsplit(remote)
        host = parts.hostname or ""
        netloc = f"{host}:{parts.port}" if parts.port else host
    except ValueError:
        raise ToolError("The repository remote is not valid.") from None
    # Without a host (as in "https:///user:SECRET@host/r"), the user info would stay in the path.
    if not host or "@" in parts.path:
        raise ToolError("The repository remote is not valid.")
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


class _Target(NamedTuple):
    path: str
    project_id: str
    task_id: str


def _target(
    api: PlaneApi,
    action: str,
    workspace_slug: str,
    *,
    key: str | None = None,
    project_id: str | None = None,
    task_id: str | None = None,
) -> _Target:
    """Find the task a tool works on: by key (NT-42), or by project id and task id.

    ``action`` words the error when Plane answers 403 for this project.
    """
    api.scope(action, project_id)
    if key:
        if project_id or task_id:
            raise ToolError("Give the task key, or project_id and task_id, not both.")
        task = _by_key(api, workspace_slug, key)
        project_id, task_id = uuid_segment(task["project"]), uuid_segment(task["id"])
    elif project_id and task_id:
        project_id, task_id = uuid_segment(project_id), uuid_segment(task_id)
    else:
        raise ToolError("Give the task key (for example NT-42), or project_id and task_id.")
    api.scope(action, project_id)
    return _Target(f"{_project_path(workspace_slug, project_id)}/work-items/{task_id}", project_id, task_id)


def _membership(owner_key: str, owner_id: str, requested: list[str], response: Any) -> dict[str, Any]:
    """Report which of the requested tasks Plane put in the cycle or module, from the rows Plane answered.

    Plane leaves out silently a task that is not in the project.
    """
    rows = response if isinstance(response, list) else []
    present = {str(row.get("issue")) for row in rows if isinstance(row, dict)}
    result: dict[str, Any] = {owner_key: owner_id, "task_ids": [task for task in requested if task in present]}
    left_out = [task for task in requested if task not in present]
    if left_out:
        result["not_added"] = left_out
        result["note"] = "Plane left these tasks out; they are not tasks of this project."
    return result


def _task_ids(api: PlaneApi, workspace_slug: str, tasks: list[str]) -> list[str]:
    """Turn task keys (NT-42) or task ids into task ids."""
    ids = []
    for ref in tasks:
        try:
            ids.append(uuid_segment(ref))
        except ToolError:
            ids.append(uuid_segment(_by_key(api, workspace_slug, ref)["id"]))
    return ids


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


def _project_path(workspace_slug: str, project_id: str) -> str:
    return f"/api/v1/workspaces/{path_segment(workspace_slug)}/projects/{uuid_segment(project_id)}"


def _project_url(workspace_slug: str, project_id: str) -> str:
    return f"{config.PUBLIC_URL}/{path_segment(workspace_slug)}/projects/{uuid_segment(project_id)}/issues/"


def _module_url(workspace_slug: str, project_id: str, module_id: str) -> str:
    return (
        f"{config.PUBLIC_URL}/{path_segment(workspace_slug)}/projects/"
        f"{uuid_segment(project_id)}/modules/{uuid_segment(module_id)}/"
    )


def _short(text: str | None) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= MAX_DESCRIPTION_CHARS else text[: MAX_DESCRIPTION_CHARS - 1] + "…"


def _active_modules(api: PlaneApi, project_path: str) -> list[dict[str, Any]]:
    """The non-archived modules of a project; the list endpoint leaves archived ones out."""
    return api.get_all(f"{project_path}/modules/", {"per_page": 100})


def _task_modules(api: PlaneApi, project_path: str, task_id: str) -> list[dict[str, str]]:
    """The modules that hold a task. Plane's public API has no per-task module list, so read each module's items."""
    if not api.get(f"{project_path}/")["module_view"]:
        return []
    found = []
    for module in _active_modules(api, project_path):
        items = api.get_all(
            f"{project_path}/modules/{uuid_segment(module['id'])}/module-issues/", {"fields": "id", "per_page": 100}
        )
        if any(item["id"] == task_id for item in items):
            found.append({"id": module["id"], "name": module["name"]})
    return found


@mcp.tool(annotations=READ_ONLY)
def search_plane_tasks(
    ctx: Context,
    query: str = "",
    remote: str | None = None,
    workspace_slug: str | None = None,
    project_id: str | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    """List open Plane tasks (backlog, unstarted, started) whose title or number matches the query.

    Give `remote` (the git remote URL of the current repository), or `workspace_slug` and `project_id`, or
    only `workspace_slug` to search every project of the workspace that Plane lists for you.
    With `remote`, the result also lists the projects that contain the repository; an empty `projects`
    list means the repository is in no project you can use.
    A project that Plane refuses (a public project you have not joined) comes back in `refused_projects`
    with its link; you can join it with join_plane_project, then search again.
    """
    api = _api(ctx).scope("search tasks", project_id)
    limit = max(1, min(limit, MAX_SEARCH_LIMIT))

    if remote:
        projects = api.get("/api/v1/users/me/repository-projects/", {"remote": strip_remote_credentials(remote)})
        if project_id:
            projects = [project for project in projects if project["project_id"] == project_id]
        if workspace_slug:
            projects = [project for project in projects if project["workspace_slug"] == workspace_slug]
        projects = projects[:MAX_PROJECTS_PER_SEARCH]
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
    elif workspace_slug:
        listed = api.get_all(f"/api/v1/workspaces/{path_segment(workspace_slug)}/projects/", {"per_page": 100})
        projects = [
            {
                "workspace_slug": workspace_slug,
                "project_id": str(project["id"]),
                "identifier": project["identifier"],
                "name": project["name"],
            }
            for project in listed
            if not project.get("archived_at")
        ]
    else:
        raise ToolError("Give remote, or workspace_slug and project_id, or workspace_slug.")

    tasks: list[dict[str, Any]] = []
    refused: list[dict[str, str]] = []
    not_searched: list[dict[str, Any]] = []
    rate_limit_note: str | None = None
    for index, project in enumerate(projects):
        try:
            tasks.extend(_project_tasks(api, project, query.strip(), limit))
        except ForbiddenError:
            refused.append(
                {
                    "workspace_slug": project["workspace_slug"],
                    "project_id": project["project_id"],
                    "name": project["name"],
                    "url": _project_url(project["workspace_slug"], project["project_id"]),
                    "hint": "Plane refused this project. Join it with join_plane_project to see its tasks.",
                }
            )
        except RateLimitError as error:
            # Stop here, as create_plane_tasks does, and keep what was found so far.
            not_searched = projects[index:]
            rate_limit_note = f"{error} The projects in not_searched were not searched; search again later."
            break
    result: dict[str, Any] = {"projects": projects, "tasks": tasks[:limit]}
    if refused:
        result["refused_projects"] = refused
    if not_searched:
        result["not_searched"] = not_searched
        result["rate_limit_note"] = rate_limit_note
    return result


def _by_key(api: PlaneApi, workspace_slug: str, key: str) -> dict[str, Any]:
    if not TASK_KEY.fullmatch(key):
        raise ToolError(f"'{key}' is not a task key. Use the form NT-42.")
    # Plane answers 403 for a key of a project you have not joined, or of no project:
    # do not word that refusal as one about the project the caller is acting in.
    previous_action, previous_project = api._action, api._project
    if previous_project is not None:
        api.scope(f"read task {key.upper()}")
    try:
        path = f"/api/v1/workspaces/{path_segment(workspace_slug)}/work-items/{path_segment(key.upper())}/"
        return api.get(path, {"expand": "state"})
    finally:
        api.scope(previous_action, previous_project)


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
            except (ForbiddenError, NotFoundError):
                continue
            project = detail.get("project")
            identifier = project.get("identifier") if isinstance(project, dict) else None
            items.append({"key": f"{identifier}-{detail['sequence_id']}", "title": detail["name"]})
        if items:
            related[relation_type] = items
    return related


@mcp.tool(annotations=READ_ONLY)
def get_plane_task(ctx: Context, key: str, workspace_slug: str) -> dict[str, Any]:
    """Get one Plane task by its key (for example NT-42) with its comments, related tasks and modules."""
    api = _api(ctx).scope("read this task")
    task = _by_key(api, workspace_slug, key)
    slug = path_segment(workspace_slug)
    project_id = uuid_segment(task["project"])
    api.scope("read this task", project_id)
    item_path = f"/api/v1/workspaces/{slug}/projects/{project_id}/work-items/{uuid_segment(task['id'])}"

    comments = api.get_all(f"{item_path}/comments/", {"expand": "actor", "per_page": 100})
    relations = api.get(f"{item_path}/relations/") or {}
    project_labels = api.get_all(f"/api/v1/workspaces/{slug}/projects/{project_id}/labels/", {"per_page": 100})
    label_names = {label["id"]: label["name"] for label in project_labels}
    state_name, state_group = _state(task)
    task_key = key.upper()
    repository = task.get("repository_detail")
    return {
        **({"repository": repository["full_name"]} if repository else {}),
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
        "modules": _task_modules(api, f"/api/v1/workspaces/{slug}/projects/{project_id}", task["id"]),
    }


@mcp.tool(annotations=READ_ONLY)
def list_plane_modules(ctx: Context, workspace_slug: str, project_id: str) -> dict[str, Any]:
    """List the modules of a Plane project.

    `modules_enabled` is false when the project does not use modules; then `modules` is empty and a task must
    not be given a module. Archived modules are left out.
    """
    api = _api(ctx).scope("read modules", project_id)
    project_path = _project_path(workspace_slug, project_id)
    if not api.get(f"{project_path}/")["module_view"]:
        return {"modules_enabled": False, "modules": []}

    modules = _active_modules(api, project_path)
    lead_ids = {module["lead"] for module in modules if module.get("lead")}
    lead_names: dict[str, str | None] = {}
    if lead_ids:
        members = api.get(f"{project_path}/members/") or []
        lead_names = {member["id"]: member.get("display_name") for member in members}
    return {
        "modules_enabled": True,
        "modules": [
            {
                "id": module["id"],
                "name": module["name"],
                "description": _short(module.get("description")),
                "status": module.get("status"),
                "lead": lead_names.get(module.get("lead")),
            }
            for module in modules
        ],
    }


@mcp.tool(annotations=WRITE)
def create_plane_module(
    ctx: Context,
    workspace_slug: str,
    project_id: str,
    name: str,
    description: str,
    lead_id: str | None = None,
    start_date: str | None = None,
    target_date: str | None = None,
) -> dict[str, str]:
    """Create a Planned module. Use ISO dates. If no lead ID is given, use the current user."""
    api = _api(ctx).scope("create modules", project_id)
    project_path = _project_path(workspace_slug, project_id)
    if not api.get(f"{project_path}/")["module_view"]:
        raise ToolError("Modules are not enabled for this project. Ask a Plane admin to enable modules.")

    lead = uuid_segment(lead_id) if lead_id is not None else api.get("/api/v1/users/me/")["id"]
    body = {"name": name, "description": description, "status": "planned", "lead": lead}
    if start_date is not None:
        body["start_date"] = start_date
    if target_date is not None:
        body["target_date"] = target_date
    module = api.post(f"{project_path}/modules/", body)
    return {"id": module["id"], "name": module["name"], "url": _module_url(workspace_slug, project_id, module["id"])}


@mcp.tool(annotations=READ_ONLY)
def get_plane_module(ctx: Context, workspace_slug: str, project_id: str, module_id: str) -> dict[str, Any]:
    """Read a module and its tasks. Top-level tasks include their blocker keys and phase numbers."""
    project_id = uuid_segment(project_id)
    api = _api(ctx).scope("read this module", project_id)
    project_path = _project_path(workspace_slug, project_id)
    module_path = f"{project_path}/modules/{uuid_segment(module_id)}"
    module = api.get(f"{module_path}/")
    identifier = api.get(f"{project_path}/")["identifier"]
    items = api.get_all(f"{module_path}/module-issues/", {"expand": "state", "per_page": 100})
    keys = {(project_id, item["id"]): f"{identifier}-{item['sequence_id']}" for item in items}
    tasks = []
    for item in items:
        parent_id = item.get("parent")
        # Blockers order phases, so read relations for top-level tasks only. One request per sub-task
        # would pass the API key rate limit on a large module.
        relations = {}
        if not parent_id:
            relations = api.get(f"{project_path}/work-items/{uuid_segment(item['id'])}/relations/") or {}
        blockers = []
        for ref in relations.get("blocked_by") or []:
            locator = (ref["project_id"], ref["issue_id"])
            if locator not in keys:
                blocker_project = _project_path(workspace_slug, ref["project_id"])
                try:
                    blocker = api.get(
                        f"{blocker_project}/work-items/{uuid_segment(ref['issue_id'])}/", {"expand": "project"}
                    )
                except (ForbiddenError, NotFoundError):
                    # A blocker in a project the caller cannot see is left out, as in get_plane_task.
                    continue
                keys[locator] = f"{blocker['project']['identifier']}-{blocker['sequence_id']}"
            blockers.append(keys[locator])

        phase = PHASE_PREFIX.match(item["name"]) if not parent_id else None
        tasks.append(
            {
                "id": item["id"],
                "key": keys[(project_id, item["id"])],
                "title": item["name"],
                "state_group": _state(item)[1],
                "parent_id": parent_id,
                "repository": (item.get("repository_detail") or {}).get("full_name"),
                "description_html": item.get("description_html"),
                "blocked_by": blockers,
                "external_id": item.get("external_id"),
                "phase": int(phase[1]) if phase else None,
            }
        )
    return {**module, "url": _module_url(workspace_slug, project_id, module_id), "tasks": tasks}


@mcp.tool(annotations=WRITE)
def add_plane_task_relation(
    ctx: Context,
    workspace_slug: str,
    project_id: str,
    task_id: str,
    related_task_id: str,
    relation: Literal["blocked_by"] = "blocked_by",
) -> dict[str, str]:
    """Make task_id blocked by related_task_id. Both tasks must be in the given project."""
    project_id = uuid_segment(project_id)
    api = _api(ctx).scope("add relations", project_id)
    project_path = _project_path(workspace_slug, project_id)
    task_id, related_task_id = uuid_segment(task_id), uuid_segment(related_task_id)
    if task_id == related_task_id:
        raise ToolError("A task cannot block itself.")

    api.get(f"{project_path}/work-items/{related_task_id}/")
    relations_path = f"{project_path}/work-items/{task_id}/relations/"
    edge = {"project_id": project_id, "issue_id": related_task_id}
    relations = api.get(relations_path) or {}
    if edge not in (relations.get(relation) or []):
        api.post(relations_path, {"relation_type": relation, "issues": [related_task_id]})
        relations = api.get(relations_path) or {}
        if edge not in (relations.get(relation) or []):
            raise ToolError("Plane did not add the blocked_by relation. Check the relations between the two tasks.")
    return {"task_id": task_id, "related_task_id": related_task_id, "relation": relation}


def _format_states(states: list[dict[str, Any]]) -> str:
    return ", ".join(f"{state['name']} ({state['group']}, {state['id']})" for state in states) or "none"


def _resolve_state(api: PlaneApi, project_path: str, state: str | None, state_group: str | None) -> str:
    """Return the id of the state named by id or exact name, or by a group that has one state."""
    if state is not None and state_group is not None:
        raise ToolError("Give state or state_group, not both.")
    states = api.get_all(f"{project_path}/states/", {"per_page": 100})
    if state is not None:
        try:
            state_id = uuid_segment(state)
        except ToolError:
            state_id = None
        matches = [item for item in states if item["id"] == state_id or (state_id is None and item["name"] == state)]
        if len(matches) != 1:
            problem = "No state" if not matches else "More than one state"
            raise ToolError(f"{problem} matches '{state}'. The states of this project: {_format_states(states)}.")
        return matches[0]["id"]
    matches = [item for item in states if item["group"] == state_group]
    if len(matches) != 1:
        raise ToolError(
            f"The group '{state_group}' has {len(matches)} states in this project: {_format_states(matches)}. "
            "Give state with the name or id of one of them."
        )
    return matches[0]["id"]


@mcp.tool(annotations=WRITE)
def update_plane_task(
    ctx: Context,
    workspace_slug: str,
    project_id: str | None = None,
    task_id: str | None = None,
    key: str | None = None,
    title: str | None = None,
    description: str | None = None,
    assignee_ids: list[str] | None = None,
    priority: TaskPriority | None = None,
    label_ids: list[str] | None = None,
    start_date: str | None = None,
    target_date: str | None = None,
    state: str | None = None,
    state_group: StateGroup | None = None,
) -> dict[str, str]:
    """Update a task. Give the task key (NT-42), or project_id and task_id, and the fields to change.

    `description` is Markdown. `assignee_ids` and `label_ids` replace the current lists. Dates are ISO dates.
    `state` is a state id or the exact state name of the project (see list_plane_states); `state_group`
    picks the state of a group that has exactly one state. Plane applies your project role.
    """
    api = _api(ctx)
    target = _target(api, "update tasks", workspace_slug, key=key, project_id=project_id, task_id=task_id)
    project_path = _project_path(workspace_slug, target.project_id)
    body: dict[str, Any] = {}
    if title is not None:
        body["name"] = title
    if description is not None:
        body["description_html"] = mistune.html(description) or "<p></p>"
    if assignee_ids is not None:
        body["assignees"] = [uuid_segment(assignee) for assignee in assignee_ids]
    if priority is not None:
        body["priority"] = priority
    if label_ids is not None:
        body["labels"] = [uuid_segment(label) for label in label_ids]
    if start_date is not None:
        body["start_date"] = start_date
    if target_date is not None:
        body["target_date"] = target_date
    if state is not None or state_group is not None:
        body["state"] = _resolve_state(api, project_path, state, state_group)
    if not body:
        raise ToolError("Give at least one field to change.")
    api.patch(f"{target.path}/", body)
    return {"id": target.task_id}


class NewTask(BaseModel):
    """One task of create_plane_tasks. The fields are those of create_plane_task."""

    project_id: str
    title: str
    description: str
    type: TaskType
    priority: TaskPriority = "none"
    parent_key: str | None = None
    target_date: str | None = None
    module_id: str | None = None
    repository: str | None = None
    external_id: str | None = None


def _create_task(
    api: PlaneApi,
    workspace_slug: str,
    task: NewTask,
    cache: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Create one task. ``cache`` keeps the project and its labels, so a batch reads them once per project."""
    project_id = uuid_segment(task.project_id)
    api.scope("create tasks", project_id)
    project_path = _project_path(workspace_slug, project_id)
    warnings: list[str] = []
    known = cache.setdefault(project_id, {})

    if "labels" not in known:
        known["labels"] = api.get_all(f"{project_path}/labels/", {"per_page": 100})
    label = next((item for item in known["labels"] if item["name"].lower() == task.type.lower()), None)
    label_ids = [label["id"]] if label else []
    if label is None:
        warnings.append(f'label "{task.type}" not found in this project')

    body: dict[str, Any] = {
        "name": task.title,
        "description_html": mistune.html(task.description),
        "priority": task.priority,
        "labels": label_ids,
    }
    if task.target_date:
        body["target_date"] = task.target_date
    if task.parent_key:
        parent = _by_key(api, workspace_slug, task.parent_key)
        if parent["project"] != project_id:
            raise ToolError("The parent task must be in the same project.")
        body["parent"] = parent["id"]
    if task.external_id is not None:
        if not task.external_id.strip():
            raise ToolError("Give a non-empty external ID.")
        body.update(external_id=task.external_id, external_source="plane-mcp-module")
    # Read the project before the write: a failure here must not leave a created task behind.
    if "project" not in known:
        known["project"] = api.get(f"{project_path}/")
    project = known["project"]
    module_path = None
    if task.module_id:
        if not project["module_view"]:
            raise ToolError("Modules are not enabled for this project; create the task without a module.")
        # Reading the module first makes a module of another project, or an archived one, create nothing.
        module_path = f"{project_path}/modules/{uuid_segment(task.module_id)}"
        api.get(f"{module_path}/")

    if task.repository is not None:
        try:
            remote = strip_remote_credentials(task.repository)
        except ToolError:
            remote = ""
        matches = (
            api.get("/api/v1/users/me/repository-projects/", {"remote": remote, "include_binding": "true"})
            if remote
            else []
        )
        binding = next(
            (
                match.get("repository_binding")
                for match in matches
                if match["project_id"] == project_id and match["workspace_slug"] == workspace_slug
            ),
            None,
        )
        if binding:
            body["repository_binding"] = binding
        else:
            warnings.append("No repository bound to this project matches the supplied remote.")

    try:
        created = api.post(f"{project_path}/work-items/", body, {"default_assignee": "false"})
    except ExistingTaskError as error:
        if task.external_id is None:
            raise
        created = api.get(f"{project_path}/work-items/{error.task_id}/")
        if created.get("parent") != body.get("parent"):
            raise ToolError("The task with this external ID has a different parent.") from None
    key = f"{project['identifier']}-{created['sequence_id']}"
    if module_path:
        try:
            api.post(f"{module_path}/module-issues/", {"issues": [created["id"]]})
        except ToolError as error:
            warnings.append(f"the task was created but could not be added to the module: {error}")
    return {"key": key, "id": created["id"], "url": _task_url(workspace_slug, key), "warnings": warnings}


@mcp.tool(annotations=WRITE)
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
    module_id: str | None = None,
    repository: str | None = None,
    external_id: str | None = None,
) -> dict[str, Any]:
    """Create a Plane task. `description` is Markdown with the template headings from the new-plane-task skill.

    Give `repository` as a git remote URL or host/path to select a repository bound to the project.
    Give `external_id` to retry a module task create with the same ID.
    The task is left unassigned. Give `module_id` (from list_plane_modules) to add it to a module. Returns its
    key, id and link, and warnings (for example a missing type label, or a module that could not be set).
    """
    task = NewTask(
        project_id=project_id,
        title=title,
        description=description,
        type=type,
        priority=priority,
        parent_key=parent_key,
        target_date=target_date,
        module_id=module_id,
        repository=repository,
        external_id=external_id,
    )
    return _create_task(_api(ctx), workspace_slug, task, {})


@mcp.tool(annotations=DESTRUCTIVE)
def delete_plane_task(
    ctx: Context,
    workspace_slug: str,
    project_id: str | None = None,
    task_id: str | None = None,
    key: str | None = None,
) -> dict[str, Any]:
    """Delete a task for good. Give the task key (NT-42), or project_id and task_id.

    Plane lets the creator of the task or a project admin delete it.
    """
    api = _api(ctx)
    target = _target(api, "delete this task", workspace_slug, key=key, project_id=project_id, task_id=task_id)
    api.delete(f"{target.path}/")
    return {"id": target.task_id, "deleted": True}


@mcp.tool(annotations=READ_ONLY)
def list_plane_states(ctx: Context, workspace_slug: str, project_id: str) -> dict[str, Any]:
    """List the states of a project (id, name, group). Use a state name or id with update_plane_task."""
    api = _api(ctx).scope("read states", project_id)
    states = api.get_all(f"{_project_path(workspace_slug, project_id)}/states/", {"per_page": 100})
    return {
        "states": [
            {"id": state["id"], "name": state["name"], "group": state["group"], "default": state.get("default")}
            for state in states
        ]
    }


def _comment(comment: dict[str, Any]) -> dict[str, Any]:
    actor = comment.get("actor")
    return {
        "id": comment["id"],
        "author_id": actor.get("id") if isinstance(actor, dict) else actor,
        "author": actor.get("display_name") if isinstance(actor, dict) else None,
        "created_at": comment.get("created_at"),
        "edited_at": comment.get("edited_at"),
        "comment_html": comment.get("comment_html"),
    }


@mcp.tool(annotations=READ_ONLY)
def list_plane_task_comments(
    ctx: Context,
    workspace_slug: str,
    project_id: str | None = None,
    task_id: str | None = None,
    key: str | None = None,
) -> dict[str, Any]:
    """List the comments of a task. Give the task key (NT-42), or project_id and task_id."""
    api = _api(ctx)
    target = _target(api, "read comments", workspace_slug, key=key, project_id=project_id, task_id=task_id)
    comments = api.get_all(f"{target.path}/comments/", {"expand": "actor", "per_page": 100})
    return {"comments": [_comment(comment) for comment in comments]}


@mcp.tool(annotations=WRITE)
def add_plane_task_comment(
    ctx: Context,
    workspace_slug: str,
    comment: str,
    project_id: str | None = None,
    task_id: str | None = None,
    key: str | None = None,
) -> dict[str, str]:
    """Add a comment to a task. `comment` is Markdown. Give the task key (NT-42), or project_id and task_id."""
    api = _api(ctx)
    target = _target(api, "comment on this task", workspace_slug, key=key, project_id=project_id, task_id=task_id)
    created = api.post(f"{target.path}/comments/", {"comment_html": mistune.html(comment)})
    return {"id": created["id"]}


@mcp.tool(annotations=WRITE)
def update_plane_task_comment(
    ctx: Context,
    workspace_slug: str,
    comment_id: str,
    comment: str,
    project_id: str | None = None,
    task_id: str | None = None,
    key: str | None = None,
) -> dict[str, str]:
    """Replace the text of a comment. `comment` is Markdown. Plane lets the author or a project admin edit it."""
    api = _api(ctx)
    target = _target(api, "edit this comment", workspace_slug, key=key, project_id=project_id, task_id=task_id)
    comment_id = uuid_segment(comment_id)
    api.patch(f"{target.path}/comments/{comment_id}/", {"comment_html": mistune.html(comment)})
    return {"id": comment_id}


@mcp.tool(annotations=READ_ONLY)
def list_plane_projects(ctx: Context, workspace_slug: str) -> dict[str, Any]:
    """List the projects that Plane shows you in a workspace: yours, and public projects you have not joined.

    `is_member` tells which are yours. Join a public project with join_plane_project.
    """
    api = _api(ctx).scope("list projects")
    projects = api.get_all(f"/api/v1/workspaces/{path_segment(workspace_slug)}/projects/", {"per_page": 100})
    return {
        "projects": [
            {
                "id": project["id"],
                "name": project["name"],
                "identifier": project["identifier"],
                "network": project.get("network"),
                "is_member": project.get("is_member"),
                "url": _project_url(workspace_slug, project["id"]),
            }
            for project in projects
            if not project.get("archived_at")
        ]
    }


@mcp.tool(annotations=READ_ONLY)
def list_plane_labels(ctx: Context, workspace_slug: str, project_id: str) -> dict[str, Any]:
    """List the labels of a project (id, name). Use the ids with update_plane_task label_ids."""
    api = _api(ctx).scope("read labels", project_id)
    labels = api.get_all(f"{_project_path(workspace_slug, project_id)}/labels/", {"per_page": 100})
    return {"labels": [{"id": label["id"], "name": label["name"], "color": label.get("color")} for label in labels]}


@mcp.tool(annotations=READ_ONLY)
def list_plane_members(ctx: Context, workspace_slug: str, project_id: str) -> dict[str, Any]:
    """List the members of a project (id, name, role, is_active). Use the ids with update_plane_task assignee_ids."""
    api = _api(ctx).scope("read members", project_id)
    members = api.get_all(f"{_project_path(workspace_slug, project_id)}/project-members-lite/", {"per_page": 100})
    return {
        "members": [
            {
                "id": member["id"],
                "display_name": member.get("display_name"),
                "role": member.get("role"),
                "is_active": member.get("is_active"),
            }
            for member in members
        ]
    }


@mcp.tool(annotations=WRITE)
def join_plane_project(ctx: Context, workspace_slug: str, project_id: str) -> dict[str, Any]:
    """Join a project, the same as the Join button in Plane.

    Plane gives you your workspace role in the project. Plane lets a workspace admin or member join, and only
    a workspace admin join a private project.
    """
    project_id = uuid_segment(project_id)
    api = _api(ctx).scope("join this project", project_id)
    api.post(f"{_project_path(workspace_slug, project_id)}/join/", {})
    return {"project_id": project_id, "joined": True}


def _cycle(cycle: dict[str, Any]) -> dict[str, Any]:
    return {
        key: cycle.get(key)
        for key in ("id", "name", "description", "start_date", "end_date", "status", "total_issues", "completed_issues")
    }


@mcp.tool(annotations=READ_ONLY)
def list_plane_cycles(ctx: Context, workspace_slug: str, project_id: str, view: CycleView = "all") -> dict[str, Any]:
    """List the cycles of a project. `view` is the filter of the Plane cycle page (all, current, upcoming, ...)."""
    api = _api(ctx).scope("read cycles", project_id)
    path = f"{_project_path(workspace_slug, project_id)}/cycles/"
    if view == "current":
        # Plane answers the current view with a plain list, not a page.
        cycles = api.get(path, {"cycle_view": view}) or []
    else:
        cycles = api.get_all(path, {"cycle_view": view, "per_page": 100})
    return {"cycles": [_cycle(cycle) for cycle in cycles]}


@mcp.tool(annotations=WRITE)
def create_plane_cycle(
    ctx: Context,
    workspace_slug: str,
    project_id: str,
    name: str,
    description: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
) -> dict[str, str]:
    """Create a cycle. `start_date` and `end_date` are ISO date-times; Plane needs both or neither."""
    project_id = uuid_segment(project_id)
    api = _api(ctx).scope("create cycles", project_id)
    body: dict[str, Any] = {"name": name}
    if description is not None:
        body["description"] = description
    if start_date is not None:
        body["start_date"] = start_date
    if end_date is not None:
        body["end_date"] = end_date
    cycle = api.post(f"{_project_path(workspace_slug, project_id)}/cycles/", body)
    cycle_id = uuid_segment(cycle["id"])
    url = f"{config.PUBLIC_URL}/{path_segment(workspace_slug)}/projects/{project_id}/cycles/{cycle_id}/"
    return {"id": cycle["id"], "name": cycle["name"], "url": url}


@mcp.tool(annotations=WRITE)
def add_plane_tasks_to_cycle(
    ctx: Context, workspace_slug: str, project_id: str, cycle_id: str, tasks: list[str]
) -> dict[str, Any]:
    """Add tasks (keys like NT-42, or ids) of the project to a cycle. Plane refuses a cycle that has ended."""
    project_id = uuid_segment(project_id)
    api = _api(ctx).scope("add tasks to cycles", project_id)
    ids = _task_ids(api, workspace_slug, tasks)
    cycle_id = uuid_segment(cycle_id)
    response = api.post(f"{_project_path(workspace_slug, project_id)}/cycles/{cycle_id}/cycle-issues/", {"issues": ids})
    return _membership("cycle_id", cycle_id, ids, response)


@mcp.tool(annotations=WRITE)
def remove_plane_task_from_cycle(
    ctx: Context, workspace_slug: str, project_id: str, cycle_id: str, task: str
) -> dict[str, Any]:
    """Remove a task (key like NT-42, or id) from a cycle. The task stays in the project."""
    project_id = uuid_segment(project_id)
    api = _api(ctx).scope("remove tasks from cycles", project_id)
    (task_id,) = _task_ids(api, workspace_slug, [task])
    cycle_id = uuid_segment(cycle_id)
    api.delete(f"{_project_path(workspace_slug, project_id)}/cycles/{cycle_id}/cycle-issues/{task_id}/")
    return {"cycle_id": cycle_id, "task_id": task_id}


@mcp.tool(annotations=WRITE)
def add_plane_tasks_to_module(
    ctx: Context, workspace_slug: str, project_id: str, module_id: str, tasks: list[str]
) -> dict[str, Any]:
    """Add tasks (keys like NT-42, or ids) of the project to a module."""
    project_id = uuid_segment(project_id)
    api = _api(ctx).scope("add tasks to modules", project_id)
    ids = _task_ids(api, workspace_slug, tasks)
    module_id = uuid_segment(module_id)
    response = api.post(
        f"{_project_path(workspace_slug, project_id)}/modules/{module_id}/module-issues/", {"issues": ids}
    )
    return _membership("module_id", module_id, ids, response)


@mcp.tool(annotations=WRITE)
def remove_plane_task_from_module(
    ctx: Context, workspace_slug: str, project_id: str, module_id: str, task: str
) -> dict[str, Any]:
    """Remove a task (key like NT-42, or id) from a module. The task stays in the project."""
    project_id = uuid_segment(project_id)
    api = _api(ctx).scope("remove tasks from modules", project_id)
    (task_id,) = _task_ids(api, workspace_slug, [task])
    module_id = uuid_segment(module_id)
    api.delete(f"{_project_path(workspace_slug, project_id)}/modules/{module_id}/module-issues/{task_id}/")
    return {"module_id": module_id, "task_id": task_id}


@mcp.tool(annotations=READ_ONLY)
def list_plane_task_links(
    ctx: Context,
    workspace_slug: str,
    project_id: str | None = None,
    task_id: str | None = None,
    key: str | None = None,
) -> dict[str, Any]:
    """List the links of a task. Give the task key (NT-42), or project_id and task_id."""
    api = _api(ctx)
    target = _target(api, "read links", workspace_slug, key=key, project_id=project_id, task_id=task_id)
    links = api.get_all(f"{target.path}/links/", {"per_page": 100})
    return {
        "links": [
            {"id": link["id"], "title": link.get("title"), "url": link["url"], "created_at": link.get("created_at")}
            for link in links
        ]
    }


@mcp.tool(annotations=WRITE)
def add_plane_task_link(
    ctx: Context,
    workspace_slug: str,
    url: str,
    title: str | None = None,
    project_id: str | None = None,
    task_id: str | None = None,
    key: str | None = None,
) -> dict[str, str]:
    """Add a link to a task. Give the task key (NT-42), or project_id and task_id."""
    api = _api(ctx)
    target = _target(api, "add links", workspace_slug, key=key, project_id=project_id, task_id=task_id)
    body = {"url": url}
    if title is not None:
        body["title"] = title
    link = api.post(f"{target.path}/links/", body)
    return {"id": link["id"], "url": link["url"]}


@mcp.tool(annotations=DESTRUCTIVE)
def delete_plane_task_link(
    ctx: Context,
    workspace_slug: str,
    link_id: str,
    project_id: str | None = None,
    task_id: str | None = None,
    key: str | None = None,
) -> dict[str, Any]:
    """Delete a link of a task. Give the task key (NT-42), or project_id and task_id."""
    api = _api(ctx)
    target = _target(api, "delete links", workspace_slug, key=key, project_id=project_id, task_id=task_id)
    link_id = uuid_segment(link_id)
    api.delete(f"{target.path}/links/{link_id}/")
    return {"id": link_id, "deleted": True}


@mcp.tool(annotations=READ_ONLY)
def get_plane_task_activity(
    ctx: Context,
    workspace_slug: str,
    project_id: str | None = None,
    task_id: str | None = None,
    key: str | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    """Show the latest changes of a task, newest first. Give the task key (NT-42), or project_id and task_id."""
    api = _api(ctx)
    target = _target(api, "read task activity", workspace_slug, key=key, project_id=project_id, task_id=task_id)
    limit = max(1, min(limit, MAX_SEARCH_LIMIT))
    page = api.get(f"{target.path}/activities/", {"order_by": "-created_at", "per_page": limit, "expand": "actor"})
    activities = []
    for activity in (page or {}).get("results", []):
        actor = activity.get("actor")
        activities.append(
            {
                "id": activity["id"],
                "actor": actor.get("display_name") if isinstance(actor, dict) else actor,
                "field": activity.get("field"),
                "verb": activity.get("verb"),
                "old_value": activity.get("old_value"),
                "new_value": activity.get("new_value"),
                "comment": activity.get("comment"),
                "created_at": activity.get("created_at"),
            }
        )
    return {"activities": activities}


def _attachment(attachment: dict[str, Any]) -> dict[str, Any]:
    attributes = attachment.get("attributes") or {}
    return {
        "id": attachment["id"],
        "name": attributes.get("name"),
        "size": attributes.get("size"),
        "type": attributes.get("type"),
        "created_at": attachment.get("created_at"),
    }


@mcp.tool(annotations=READ_ONLY)
def list_plane_task_attachments(
    ctx: Context,
    workspace_slug: str,
    project_id: str | None = None,
    task_id: str | None = None,
    key: str | None = None,
) -> dict[str, Any]:
    """List the uploaded attachments of a task. Give the task key (NT-42), or project_id and task_id."""
    api = _api(ctx)
    target = _target(api, "read attachments", workspace_slug, key=key, project_id=project_id, task_id=task_id)
    # Plane returns this list whole, not in pages.
    attachments = api.get(f"{target.path}/attachments/") or []
    return {"attachments": [_attachment(attachment) for attachment in attachments]}


def _image_type(data: bytes) -> str | None:
    """Name the format of an image from its first bytes; a client can edit the type of an attachment."""
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _shown_image(attachment: dict[str, Any], url: str) -> tuple[ImageContent | None, str | None]:
    """Return the image block of an attachment, or the note that says why an image has none."""
    if attachment.get("type") not in SHOWN_IMAGE_TYPES:
        return None, None
    size = attachment.get("size")
    if isinstance(size, int | float) and size > MAX_SHOWN_IMAGE_BYTES:
        return None, IMAGE_TOO_LARGE_NOTE
    try:
        data = read_signed_object(url, MAX_SHOWN_IMAGE_BYTES)
    except ToolError:
        return None, IMAGE_NOT_LOADED_NOTE
    if data is None:
        return None, IMAGE_TOO_LARGE_NOTE
    mime_type = _image_type(data)
    if mime_type is None:
        return None, IMAGE_NOT_LOADED_NOTE
    return ImageContent(type="image", data=base64.b64encode(data).decode(), mime_type=mime_type), None


@mcp.tool(annotations=READ_ONLY)
def get_plane_task_attachment(
    ctx: Context,
    workspace_slug: str,
    attachment_id: str,
    project_id: str | None = None,
    task_id: str | None = None,
    key: str | None = None,
) -> Annotated[CallToolResult, dict[str, Any]]:
    """Get an attachment and a download link. The link expires soon, so fetch the file at once.

    A JPEG, PNG, GIF or WebP image of up to 3.75 MB also comes as image content.
    """
    api = _api(ctx)
    target = _target(api, "read attachments", workspace_slug, key=key, project_id=project_id, task_id=task_id)
    attachment_id = uuid_segment(attachment_id)
    attachments = api.get(f"{target.path}/attachments/") or []
    attachment = next((item for item in attachments if item["id"] == attachment_id), None)
    # Plane answers the detail with a redirect to storage; the redirect is not followed, so the key stays here.
    download_url = api.get_location(f"{target.path}/attachments/{attachment_id}/")
    result = {
        **(_attachment(attachment) if attachment else {"id": attachment_id}),
        "download_url": download_url,
        "download_url_note": "This link expires soon. Download the file now.",
    }
    image, image_note = _shown_image(result, download_url)
    if image_note:
        result["image_note"] = image_note
    # Some clients read only content, so the fields stay there as JSON text.
    text = TextContent(type="text", text=pydantic_core.to_json(result, fallback=str, indent=2).decode())
    return CallToolResult(content=[text, image] if image else [text], structured_content=result)


@mcp.tool(annotations=WRITE)
def create_plane_tasks(ctx: Context, workspace_slug: str, tasks: list[NewTask]) -> dict[str, Any]:
    """Create several tasks, one after the other. Each task has the fields of create_plane_task and its project_id.

    Plane checks every task on its own and nothing is rolled back: the result lists, per task and in order,
    `ok` with the key and link, or `ok` false with the error. When Plane's rate limit is reached, the tasks
    that are left are not sent.
    """
    api = _api(ctx)
    cache: dict[str, dict[str, Any]] = {}
    results: list[dict[str, Any]] = []
    for index, task in enumerate(tasks):
        try:
            created = _create_task(api, workspace_slug, task, cache)
        except RateLimitError:
            results.extend({"ok": False, "error": "not sent (rate limit)"} for _ in tasks[index:])
            break
        except ToolError as error:
            results.append({"ok": False, "error": str(error)})
            continue
        result: dict[str, Any] = {"ok": True, "key": created["key"], "url": created["url"]}
        if created["warnings"]:
            result["warnings"] = created["warnings"]
        results.append(result)
    return {"results": results}


@mcp.tool(annotations=READ_ONLY)
def get_skill(name: str) -> str:
    """Return the text of a Plane skill by name. Follow it step by step."""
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
