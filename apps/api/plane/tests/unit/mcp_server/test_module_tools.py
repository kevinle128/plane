# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from collections import defaultdict, deque
from json import dumps
from urllib.parse import urlsplit

import pytest
import requests

from .rpc import legacy_call

PROJECT = "00000000-0000-0000-0000-000000000001"
OTHER_PROJECT = "00000000-0000-0000-0000-000000000002"
MODULE = "00000000-0000-0000-0000-000000000003"
LEAD = "00000000-0000-0000-0000-000000000004"
PARENT = "00000000-0000-0000-0000-000000000005"
CHILD = "00000000-0000-0000-0000-000000000006"
STATE = "00000000-0000-0000-0000-000000000007"
WORKSPACE_PATH = "/api/v1/workspaces/acme"
PROJECT_PATH = f"{WORKSPACE_PATH}/projects/{PROJECT}"
MODULE_PATH = f"{PROJECT_PATH}/modules/{MODULE}"
ITEMS_PATH = f"{PROJECT_PATH}/work-items/"
PARENT_PATH = f"{ITEMS_PATH}{PARENT}/"
CHILD_PATH = f"{ITEMS_PATH}{CHILD}/"
RELATIONS_PATH = f"{CHILD_PATH}relations/"
MEMBERSHIP_PATH = f"{MODULE_PATH}/module-issues/"
MODULE_DATA = {"id": MODULE, "name": "Roadmap", "status": "planned"}
EXTERNAL_ID = f"{MODULE}:P1"
BLOCKER = {"project_id": PROJECT, "issue_id": PARENT}


@pytest.fixture
def plane_http(monkeypatch):
    responses = defaultdict(deque)
    calls = []

    def request(session, method, url, *, params, json, **kwargs):
        path = urlsplit(url).path
        calls.append((method, path, dict(params or {}), json))
        assert session.headers["X-Api-Key"] == "good-key"
        assert responses[method, path], f"Unexpected Plane request: {method} {path}"
        status, body = responses[method, path].popleft()
        response = requests.Response()
        response.status_code = status
        response._content = dumps(body).encode("utf-8")
        return response

    def queue(method, path, body, status=200):
        responses[method, path].append((status, body))

    monkeypatch.setattr(requests.Session, "request", request)
    return queue, calls


@pytest.fixture
def call_tool(running_server, valid_keys, http):
    def call(tool_name, **args):
        result = legacy_call(
            http,
            running_server.mcp_url,
            "tools/call",
            {"name": tool_name, "arguments": {"workspace_slug": "acme", "project_id": PROJECT, **args}},
        ).json()["result"]
        if result.get("isError"):
            return True, result["content"][0]["text"]
        return False, result["structuredContent"]

    return call


@pytest.mark.unit
def test_create_module_defaults_lead_and_planned_status(plane_http, call_tool):
    queue, calls = plane_http
    queue("GET", f"{PROJECT_PATH}/", {"module_view": True, "identifier": "NT"})
    queue("GET", "/api/v1/users/me/", {"id": LEAD})
    queue("POST", f"{PROJECT_PATH}/modules/", MODULE_DATA, status=201)

    is_error, result = call_tool(
        "create_plane_module",
        name="Roadmap",
        description="Implement the roadmap.",
        start_date="2027-01-05",
        target_date="2027-02-05",
    )

    assert not is_error, result
    assert result["id"] == MODULE
    assert result["name"] == "Roadmap"
    assert f"/acme/projects/{PROJECT}/modules/{MODULE}" in result["url"]
    [body] = [body for method, path, params, body in calls if method == "POST"]
    assert body["status"] == "planned"
    assert body["lead"] == LEAD
    assert body["name"] == "Roadmap"
    assert body["description"] == "Implement the roadmap."
    assert body["start_date"] == "2027-01-05"
    assert body["target_date"] == "2027-02-05"


@pytest.mark.unit
def test_create_module_refuses_disabled_project(plane_http, call_tool):
    queue, calls = plane_http
    queue("GET", f"{PROJECT_PATH}/", {"module_view": False})

    is_error, message = call_tool("create_plane_module", name="Roadmap", description="Implement the roadmap.")

    assert is_error
    assert "enable modules" in message.lower()
    assert all(method == "GET" for method, *_ in calls)


@pytest.mark.unit
@pytest.mark.parametrize("parent_project", [PROJECT, OTHER_PROJECT])
def test_create_subtask_requires_parent_in_same_project(plane_http, call_tool, parent_project):
    queue, calls = plane_http
    queue("GET", f"{PROJECT_PATH}/labels/", {"results": []})
    queue("GET", f"{WORKSPACE_PATH}/work-items/NT-7/", {"id": PARENT, "project": parent_project})
    queue("GET", f"{PROJECT_PATH}/", {"identifier": "NT"})
    if parent_project == PROJECT:
        queue("POST", ITEMS_PATH, {"id": CHILD, "sequence_id": 8}, status=201)

    is_error, result = call_tool(
        "create_plane_task", title="Subtask", description="Implement it.", type="feature", parent_key="NT-7"
    )

    writes = [body for method, path, params, body in calls if method == "POST"]
    if parent_project == PROJECT:
        assert not is_error, result
        assert result["id"] == CHILD
        [body] = writes
        assert body["parent"] == PARENT
    else:
        assert is_error
        assert "project" in result.lower()
        assert not writes


@pytest.mark.unit
def test_create_task_retry_reuses_task_after_module_attachment_fails(plane_http, call_tool):
    queue, calls = plane_http
    for _ in range(2):
        queue("GET", f"{PROJECT_PATH}/labels/", {"results": [{"name": "feature", "id": "label"}]})
        queue("GET", f"{PROJECT_PATH}/", {"module_view": True, "identifier": "NT"})
        queue("GET", f"{MODULE_PATH}/", MODULE_DATA)
    queue("POST", ITEMS_PATH, {"id": PARENT, "sequence_id": 7}, status=201)
    queue(
        "POST",
        ITEMS_PATH,
        {"error": "Issue with the same external id and external source already exists", "id": PARENT},
        status=409,
    )
    queue("GET", PARENT_PATH, {"id": PARENT, "sequence_id": 7, "project": PROJECT})
    queue("POST", MEMBERSHIP_PATH, {}, status=500)
    queue("POST", MEMBERSHIP_PATH, {}, status=201)

    arguments = {
        "title": "P1 · Prepare",
        "description": "Prepare the release.",
        "type": "feature",
        "module_id": MODULE,
        "external_id": EXTERNAL_ID,
    }
    first_error, first = call_tool("create_plane_task", **arguments)
    retry_error, retry = call_tool("create_plane_task", **arguments)

    assert not first_error, first
    assert not retry_error, retry
    assert first["id"] == retry["id"] == PARENT
    assert first["key"] == retry["key"] == "NT-7"
    assert any("module" in warning for warning in first["warnings"])
    assert retry["warnings"] == []
    creates = [(params, body) for method, path, params, body in calls if (method, path) == ("POST", ITEMS_PATH)]
    assert len(creates) == 2
    for params, body in creates:
        assert body["external_id"] == EXTERNAL_ID
        assert body["external_source"] == "plane-mcp-module"
        assert params["default_assignee"] == "false"
    assert [body for method, path, _, body in calls if (method, path) == ("POST", MEMBERSHIP_PATH)] == [
        {"issues": [PARENT]},
        {"issues": [PARENT]},
    ]


@pytest.mark.unit
@pytest.mark.parametrize("edge_created", [True, False])
def test_add_relation_verifies_blocked_by_after_write(plane_http, call_tool, edge_created):
    queue, calls = plane_http
    queue("GET", PARENT_PATH, {"id": PARENT, "project": PROJECT})
    queue("GET", RELATIONS_PATH, {"blocked_by": []})
    queue("POST", RELATIONS_PATH, {}, status=201)
    queue("GET", RELATIONS_PATH, {"blocked_by": [BLOCKER]} if edge_created else {"relates_to": [BLOCKER]})

    is_error, result = call_tool("add_plane_task_relation", task_id=CHILD, related_task_id=PARENT)

    assert is_error is not edge_created, result
    relations = [(method, body) for method, path, _, body in calls if path == RELATIONS_PATH]
    assert relations == [("GET", None), ("POST", {"relation_type": "blocked_by", "issues": [PARENT]}), ("GET", None)]


@pytest.mark.unit
@pytest.mark.parametrize("relation", ["blocked_by", "relates_to"])
def test_add_relation_refuses_other_projects_and_unsupported_types(plane_http, call_tool, relation):
    queue, calls = plane_http
    queue("GET", PARENT_PATH, {"error": "Not found"}, status=404)

    is_error, _ = call_tool("add_plane_task_relation", task_id=CHILD, related_task_id=PARENT, relation=relation)

    assert is_error
    assert all(method == "GET" for method, *_ in calls)
    if relation == "blocked_by":
        assert any(path == PARENT_PATH for _, path, *_ in calls)


@pytest.mark.unit
def test_get_module_returns_tasks_with_top_level_phase_and_blocker_keys(plane_http, call_tool):
    queue, _ = plane_http
    queue("GET", f"{PROJECT_PATH}/", {"identifier": "NT", "module_view": True})
    queue("GET", f"{MODULE_PATH}/", MODULE_DATA)
    parent = {
        "id": PARENT,
        "sequence_id": 7,
        "name": "P1 · Prepare",
        "parent": None,
        "project": {"id": PROJECT, "identifier": "NT"},
        "state": {"group": "unstarted"},
        "description_html": "<p>Prepare.</p>",
        "external_id": EXTERNAL_ID,
        "repository_detail": None,
    }
    child = {
        **parent,
        "id": CHILD,
        "sequence_id": 8,
        "name": "P1 · api: Add endpoint",
        "parent": PARENT,
        "repository_detail": {"full_name": "acme/api"},
        "external_id": f"{EXTERNAL_ID}:api",
    }
    queue("GET", MEMBERSHIP_PATH, {"results": [parent, child]})
    queue("GET", f"{PARENT_PATH}relations/", {"blocked_by": []})

    is_error, result = call_tool("get_plane_module", module_id=MODULE)

    assert not is_error, result
    assert result["id"] == MODULE
    assert result["name"] == "Roadmap"
    assert result["status"] == "planned"
    tasks = {task["key"]: task for task in result["tasks"]}
    assert tasks == {
        "NT-7": {
            "id": PARENT,
            "key": "NT-7",
            "title": "P1 · Prepare",
            "state_group": "unstarted",
            "parent_id": None,
            "repository": None,
            "description_html": "<p>Prepare.</p>",
            "blocked_by": [],
            "external_id": EXTERNAL_ID,
            "phase": 1,
        },
        "NT-8": {
            "id": CHILD,
            "key": "NT-8",
            "title": "P1 · api: Add endpoint",
            "state_group": "unstarted",
            "parent_id": PARENT,
            "repository": "acme/api",
            "description_html": "<p>Prepare.</p>",
            "blocked_by": [],
            "external_id": f"{EXTERNAL_ID}:api",
            "phase": None,
        },
    }


@pytest.mark.unit
@pytest.mark.parametrize(
    "cancelled_states",
    [
        [],
        [{"id": STATE, "name": "Cancelled", "group": "cancelled"}],
        [
            {"id": STATE, "name": "Cancelled", "group": "cancelled"},
            {"id": CHILD, "name": "Dropped", "group": "cancelled"},
        ],
    ],
)
def test_update_task_requires_one_cancelled_state_on_any_page(plane_http, call_tool, cancelled_states):
    queue, calls = plane_http
    states_path = f"{PROJECT_PATH}/states/"
    task = {"id": PARENT, "sequence_id": 7, "name": "P1 · Revised", "project": PROJECT}
    queue(
        "GET",
        states_path,
        {"results": [{"name": "Backlog", "group": "backlog"}], "next_page_results": True, "next_cursor": "next"},
    )
    queue("GET", states_path, {"results": cancelled_states})
    queue("PATCH", PARENT_PATH, task)

    is_error, result = call_tool(
        "update_plane_task", task_id=PARENT, title="P1 · Revised", description="Revised goal.", state_group="cancelled"
    )

    assert any(path == states_path and params.get("cursor") == "next" for _, path, params, _ in calls)
    patches = [body for method, _, _, body in calls if method == "PATCH"]
    if len(cancelled_states) == 1:
        assert not is_error, result
        assert patches == [{"name": "P1 · Revised", "description_html": "<p>Revised goal.</p>\n", "state": STATE}]
    else:
        assert is_error
        assert "cancelled" in result.lower()
        assert all(state["name"] in result for state in cancelled_states)
        assert not patches
