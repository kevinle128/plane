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
from plane_mcp.plane_api import NO_ACCESS_MESSAGE, ExistingTaskError, PlaneApi, path_segment, uuid_segment

OPEN_STATE_GROUPS = "backlog,unstarted,started"
MAX_PROJECTS_PER_SEARCH = 10
MAX_RELATED_TASKS = 20
MAX_SEARCH_LIMIT = 100
MAX_DESCRIPTION_CHARS = 200
# Project identifiers may hold any character Plane accepts (Unicode included) except
# "/" and the characters Plane forbids; Plane strips the ends, so spaces (Unicode
# included, line breaks excluded) are only internal. The sequence number is ASCII digits.
_IDENTIFIER_PART = r"[^\s/&+,:;$^}{*=?@#|'<>.()%!-]+"
TASK_KEY = re.compile(rf"{_IDENTIFIER_PART}(?:[^\S\r\n]+{_IDENTIFIER_PART})*-[0-9]+")
PHASE_PREFIX = re.compile(r"^P([1-9][0-9]*) · ")

TaskType = Literal["bug", "feature", "chore", "docs"]
TaskPriority = Literal["urgent", "high", "medium", "low", "none"]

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
    """Get one Plane task by its key (for example NT-42) with its comments, related tasks and modules."""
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


@mcp.tool()
def list_plane_modules(ctx: Context, workspace_slug: str, project_id: str) -> dict[str, Any]:
    """List the modules of a Plane project.

    `modules_enabled` is false when the project does not use modules; then `modules` is empty and a task must
    not be given a module. Archived modules are left out.
    """
    api = _api(ctx)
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


@mcp.tool()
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
    api = _api(ctx)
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


@mcp.tool()
def get_plane_module(ctx: Context, workspace_slug: str, project_id: str, module_id: str) -> dict[str, Any]:
    """Read a module and its tasks. Top-level tasks include their blocker keys and phase numbers."""
    api = _api(ctx)
    project_id = uuid_segment(project_id)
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
                blocker = api.get(
                    f"{blocker_project}/work-items/{uuid_segment(ref['issue_id'])}/", {"expand": "project"}
                )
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


@mcp.tool()
def add_plane_task_relation(
    ctx: Context,
    workspace_slug: str,
    project_id: str,
    task_id: str,
    related_task_id: str,
    relation: Literal["blocked_by"] = "blocked_by",
) -> dict[str, str]:
    """Make task_id blocked by related_task_id. Both tasks must be in the given project."""
    api = _api(ctx)
    project_id = uuid_segment(project_id)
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


@mcp.tool()
def update_plane_task(
    ctx: Context,
    workspace_slug: str,
    project_id: str,
    task_id: str,
    title: str | None = None,
    description: str | None = None,
    state_group: Literal["cancelled"] | None = None,
) -> dict[str, str]:
    """Update the title or Markdown description of a task, or move it to the only Cancelled state."""
    api = _api(ctx)
    project_path = _project_path(workspace_slug, project_id)
    task_id = uuid_segment(task_id)
    body = {}
    if title is not None:
        body["name"] = title
    if description is not None:
        body["description_html"] = mistune.html(description) or "<p></p>"
    if state_group is not None:
        states = api.get_all(f"{project_path}/states/", {"per_page": 100})
        cancelled = [state for state in states if state["group"] == state_group]
        if len(cancelled) != 1:
            choices = ", ".join(f"{state['name']} ({state['id']})" for state in cancelled) or "none"
            raise ToolError(f"Expected one Cancelled state. Found: {choices}. Choose the state in Plane.")
        body["state"] = cancelled[0]["id"]
    if not body:
        raise ToolError("Give a title, a description, or the cancelled state group.")
    api.patch(f"{project_path}/work-items/{task_id}/", body)
    return {"id": task_id}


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
    api = _api(ctx)
    project_path = _project_path(workspace_slug, project_id)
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
        parent = _by_key(api, workspace_slug, parent_key)
        if parent["project"] != uuid_segment(project_id):
            raise ToolError("The parent task must be in the same project.")
        body["parent"] = parent["id"]
    if external_id is not None:
        if not external_id.strip():
            raise ToolError("Give a non-empty external ID.")
        body.update(external_id=external_id, external_source="plane-mcp-module")
    # Read the project before the write: a failure here must not leave a created task behind.
    project = api.get(f"{project_path}/")
    module_path = None
    if module_id:
        if not project["module_view"]:
            raise ToolError("Modules are not enabled for this project; create the task without a module.")
        # Reading the module first makes a module of another project, or an archived one, create nothing.
        module_path = f"{project_path}/modules/{uuid_segment(module_id)}"
        api.get(f"{module_path}/")

    if repository is not None:
        try:
            remote = strip_remote_credentials(repository)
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
                if match["project_id"] == uuid_segment(project_id) and match["workspace_slug"] == workspace_slug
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
        if external_id is None:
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


@mcp.tool()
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
