# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""The task, comment, cycle, link, attachment and batch tools against a mocked Plane."""

import base64
import importlib
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest
import requests

from plane_mcp import config

from .rpc import legacy_call

# Taken at import, before the plane_http fixture replaces it.
SEND_REQUEST = requests.Session.request

PROJECT = "00000000-0000-0000-0000-000000000001"
OTHER_PROJECT = "00000000-0000-0000-0000-000000000002"
TASK = "00000000-0000-0000-0000-000000000010"
TASK_2 = "00000000-0000-0000-0000-000000000011"
CYCLE = "00000000-0000-0000-0000-000000000020"
MODULE = "00000000-0000-0000-0000-000000000021"
LINK = "00000000-0000-0000-0000-000000000030"
COMMENT = "00000000-0000-0000-0000-000000000031"
ATTACHMENT = "00000000-0000-0000-0000-000000000032"
STATE_TODO = "00000000-0000-0000-0000-000000000040"
STATE_DOING = "00000000-0000-0000-0000-000000000041"
STATE_DONE = "00000000-0000-0000-0000-000000000042"
STATE_DROPPED = "00000000-0000-0000-0000-000000000043"
USER = "00000000-0000-0000-0000-000000000050"
LABEL = "00000000-0000-0000-0000-000000000051"
WS = "/api/v1/workspaces/acme"
PROJECT_PATH = f"{WS}/projects/{PROJECT}"
TASK_PATH = f"{PROJECT_PATH}/work-items/{TASK}"
STATES = [
    {"id": STATE_TODO, "name": "Todo", "group": "unstarted"},
    {"id": STATE_DOING, "name": "Doing", "group": "started"},
    {"id": STATE_DONE, "name": "Done", "group": "completed"},
    {"id": "00000000-0000-0000-0000-000000000044", "name": "Cancelled", "group": "cancelled"},
    {"id": STATE_DROPPED, "name": "Dropped", "group": "cancelled"},
]
KEY_TASK = {"id": TASK, "project": PROJECT, "sequence_id": 12}


@pytest.fixture
def call(running_server, valid_keys, http):
    def run(tool_name, **args):
        result = legacy_call(
            http,
            running_server.mcp_url,
            "tools/call",
            {"name": tool_name, "arguments": {"workspace_slug": "acme", **args}},
        ).json()["result"]
        if result.get("isError"):
            return True, result["content"][0]["text"]
        return False, result["structuredContent"]

    return run


@pytest.fixture
def call_result(running_server, valid_keys, http):
    """Like call, but returns the whole tool result, content blocks included."""

    def run(tool_name, **args):
        return legacy_call(
            http,
            running_server.mcp_url,
            "tools/call",
            {"name": tool_name, "arguments": {"workspace_slug": "acme", **args}},
        ).json()["result"]

    return run


PNG = b"\x89PNG\r\n\x1a\n" + b"pixels"
IMAGE_LIMIT = 3750000
SIGNED_PATH = "/uploads/ws/a%20b.png?X-Amz-Signature=abc&X-Amz-Expires=3600"


@pytest.fixture
def storage(plane_http, monkeypatch):
    """A real HTTP server in the place of storage, reached at its internal address.

    Set body, status, stall or cut_off to change the answer; requests lists the path and
    headers of each read, and sent_all says whether the whole body left the server.
    """
    state = SimpleNamespace(body=PNG, status=200, stall=False, cut_off=False, requests=[], sent_all=None)
    done = threading.Event()

    class Storage(BaseHTTPRequestHandler):
        def do_GET(self):
            state.requests.append((self.path, {name.lower(): value for name, value in self.headers.items()}))
            if state.stall:
                time.sleep(1)
            self.send_response(state.status)
            if state.status == 302:
                self.send_header("Location", "/elsewhere")
            self.send_header("Content-Length", str(len(state.body) + (10 if state.cut_off else 0)))
            self.end_headers()
            try:
                self.wfile.write(state.body)
                state.sent_all = True
            except OSError:
                state.sent_all = False
            done.set()

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Storage)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    state.url = f"http://127.0.0.1:{server.server_port}"
    state.wait = done.wait
    monkeypatch.setattr(config, "STORAGE_URL", state.url)

    plane = requests.Session.request

    def request(session, method, url, **kwargs):
        send = SEND_REQUEST if url.startswith(state.url) else plane
        return send(session, method, url, **kwargs)

    monkeypatch.setattr(requests.Session, "request", request)
    yield state
    server.shutdown()
    server.server_close()


def queue_attachment(queue, attributes, location=f"https://plane.example.com{SIGNED_PATH}"):
    queue("GET", f"{TASK_PATH}/attachments/", [{"id": ATTACHMENT, "attributes": attributes}])
    queue("GET", f"{TASK_PATH}/attachments/{ATTACHMENT}/", None, status=302, headers={"Location": location})


def get_attachment(call_result):
    result = call_result("get_plane_task_attachment", project_id=PROJECT, task_id=TASK, attachment_id=ATTACHMENT)
    assert not result.get("isError"), result
    return result


def images(result):
    return [block for block in result["content"] if block["type"] == "image"]


def writes(calls):
    return [(method, path, body) for method, path, params, body in calls if method != "GET"]


@pytest.mark.unit
class TestUpdateTask:
    def update(self, call, **args):
        return call("update_plane_task", project_id=PROJECT, task_id=TASK, **args)

    def test_maps_every_field_to_the_plane_name(self, plane_http, call):
        queue, calls = plane_http
        queue("PATCH", f"{TASK_PATH}/", {"id": TASK})

        is_error, result = self.update(
            call,
            title="New",
            description="**bold**",
            assignee_ids=[USER],
            priority="high",
            label_ids=[LABEL],
            start_date="2026-12-01",
            target_date="2026-12-31",
        )

        assert not is_error, result
        assert result == {"id": TASK}
        [(_, _, body)] = writes(calls)
        assert body == {
            "name": "New",
            "description_html": "<p><strong>bold</strong></p>\n",
            "assignees": [USER],
            "priority": "high",
            "labels": [LABEL],
            "start_date": "2026-12-01",
            "target_date": "2026-12-31",
        }

    def test_an_empty_list_clears_the_assignees(self, plane_http, call):
        queue, calls = plane_http
        queue("PATCH", f"{TASK_PATH}/", {"id": TASK})

        assert not self.update(call, assignee_ids=[])[0]
        assert writes(calls)[0][2] == {"assignees": []}

    def test_task_key_is_resolved_first(self, plane_http, call):
        queue, calls = plane_http
        queue("GET", f"{WS}/work-items/NT-12/", KEY_TASK)
        queue("PATCH", f"{TASK_PATH}/", {"id": TASK})

        is_error, result = call("update_plane_task", key="nt-12", priority="low")

        assert not is_error, result
        assert [(method, path) for method, path, *_ in calls] == [
            ("GET", f"{WS}/work-items/NT-12/"),
            ("PATCH", f"{TASK_PATH}/"),
        ]

    def test_a_key_together_with_ids_is_refused_before_any_call(self, plane_http, call):
        _, calls = plane_http

        is_error, result = call("update_plane_task", key="NT-12", project_id=PROJECT, task_id=TASK, priority="low")

        assert is_error
        assert "not both" in result
        assert calls == []

    def test_no_field_is_a_tool_error(self, plane_http, call):
        is_error, result = self.update(call)

        assert is_error
        assert "at least one field" in result

    @pytest.mark.parametrize(
        "args,expected",
        [
            ({"state": STATE_DOING}, STATE_DOING),
            ({"state": "Doing"}, STATE_DOING),
            ({"state_group": "completed"}, STATE_DONE),
        ],
        ids=["by-id", "by-name", "by-group-with-one-state"],
    )
    def test_state_is_resolved(self, plane_http, call, args, expected):
        queue, calls = plane_http
        queue("GET", f"{PROJECT_PATH}/states/", {"results": STATES})
        queue("PATCH", f"{TASK_PATH}/", {"id": TASK})

        is_error, result = self.update(call, **args)

        assert not is_error, result
        assert writes(calls)[0][2] == {"state": expected}

    def test_a_group_with_two_states_lists_the_choices_and_writes_nothing(self, plane_http, call):
        queue, calls = plane_http
        queue("GET", f"{PROJECT_PATH}/states/", {"results": STATES})

        is_error, result = self.update(call, state_group="cancelled")

        assert is_error
        assert "Cancelled" in result and "Dropped" in result and STATE_DROPPED in result
        assert writes(calls) == []

    def test_an_unknown_state_name_lists_the_states(self, plane_http, call):
        queue, calls = plane_http
        queue("GET", f"{PROJECT_PATH}/states/", {"results": STATES})

        is_error, result = self.update(call, state="Shipped")

        assert is_error
        assert "No state matches 'Shipped'" in result and "Doing" in result
        assert writes(calls) == []

    def test_state_and_group_together_are_refused(self, plane_http, call):
        is_error, result = self.update(call, state="Doing", state_group="started")

        assert is_error
        assert "not both" in result

    def test_403_names_the_action_and_the_project(self, plane_http, call):
        queue, _ = plane_http
        queue("PATCH", f"{TASK_PATH}/", {"error": "no"}, status=403)

        is_error, result = self.update(call, title="x")

        assert is_error
        assert result.endswith(f"Plane refused: you cannot update tasks in project {PROJECT}.")


@pytest.mark.unit
class TestReadsAndCollections:
    def test_states_are_listed(self, plane_http, call):
        queue, _ = plane_http
        queue("GET", f"{PROJECT_PATH}/states/", {"results": STATES})

        is_error, result = call("list_plane_states", project_id=PROJECT)

        assert not is_error, result
        assert [(s["name"], s["group"]) for s in result["states"]][:2] == [("Todo", "unstarted"), ("Doing", "started")]

    def test_members_come_from_the_lite_route_page_by_page(self, plane_http, call):
        queue, calls = plane_http
        first = {"id": USER, "display_name": "Ann", "role": 15, "is_active": True, "email": "ann@example.com"}
        queue(
            "GET",
            f"{PROJECT_PATH}/project-members-lite/",
            {"results": [first], "next_page_results": True, "next_cursor": "c2"},
        )
        queue(
            "GET",
            f"{PROJECT_PATH}/project-members-lite/",
            {"results": [{**first, "id": TASK, "is_active": False}], "next_page_results": False},
        )

        is_error, result = call("list_plane_members", project_id=PROJECT)

        assert not is_error, result
        assert [(m["display_name"], m["role"], m["is_active"]) for m in result["members"]] == [
            ("Ann", 15, True),
            ("Ann", 15, False),
        ]
        assert all("email" not in member for member in result["members"])
        assert calls[1][2]["cursor"] == "c2"

    def test_projects_are_listed_with_is_member(self, plane_http, call):
        queue, _ = plane_http
        queue(
            "GET",
            f"{WS}/projects/",
            {
                "results": [
                    {"id": PROJECT, "name": "A", "identifier": "A", "network": 2, "is_member": True},
                    {"id": OTHER_PROJECT, "name": "B", "identifier": "B", "network": 2, "is_member": False},
                ]
            },
        )

        is_error, result = call("list_plane_projects")

        assert not is_error, result
        assert [(p["identifier"], p["is_member"]) for p in result["projects"]] == [("A", True), ("B", False)]

    def test_archived_projects_are_not_listed(self, plane_http, call):
        queue, _ = plane_http
        queue(
            "GET",
            f"{WS}/projects/",
            {
                "results": [
                    {"id": PROJECT, "name": "A", "identifier": "A", "is_member": True, "archived_at": None},
                    {"id": OTHER_PROJECT, "name": "B", "identifier": "B", "archived_at": "2026-01-01T00:00:00Z"},
                ]
            },
        )

        is_error, result = call("list_plane_projects")

        assert not is_error, result
        assert [p["identifier"] for p in result["projects"]] == ["A"]

    def test_labels_are_listed(self, plane_http, call):
        queue, _ = plane_http
        queue("GET", f"{PROJECT_PATH}/labels/", {"results": [{"id": LABEL, "name": "bug", "color": "#f00"}]})

        assert call("list_plane_labels", project_id=PROJECT) == (
            False,
            {"labels": [{"id": LABEL, "name": "bug", "color": "#f00"}]},
        )

    def test_comments_are_listed_with_author(self, plane_http, call):
        queue, calls = plane_http
        queue(
            "GET",
            f"{TASK_PATH}/comments/",
            {
                "results": [
                    {
                        "id": COMMENT,
                        "actor": {"id": USER, "display_name": "Ann"},
                        "comment_html": "<p>Hi</p>",
                        "created_at": "t",
                    }
                ]
            },
        )

        is_error, result = call("list_plane_task_comments", project_id=PROJECT, task_id=TASK)

        assert not is_error, result
        assert result["comments"][0]["author"] == "Ann"
        assert result["comments"][0]["author_id"] == USER
        assert calls[0][2]["expand"] == "actor"

    def test_add_and_update_comment_send_markdown_as_html(self, plane_http, call):
        queue, calls = plane_http
        queue("POST", f"{TASK_PATH}/comments/", {"id": COMMENT}, status=201)
        queue("PATCH", f"{TASK_PATH}/comments/{COMMENT}/", {"id": COMMENT})

        assert call("add_plane_task_comment", project_id=PROJECT, task_id=TASK, comment="**hi**")[1] == {"id": COMMENT}
        assert call("update_plane_task_comment", project_id=PROJECT, task_id=TASK, comment_id=COMMENT, comment="*x*")[
            1
        ] == {"id": COMMENT}

        assert [body for *_, body in writes(calls)] == [
            {"comment_html": "<p><strong>hi</strong></p>\n"},
            {"comment_html": "<p><em>x</em></p>\n"},
        ]

    def test_delete_task(self, plane_http, call):
        queue, calls = plane_http
        queue("DELETE", f"{TASK_PATH}/", None, status=204)

        assert call("delete_plane_task", project_id=PROJECT, task_id=TASK) == (False, {"id": TASK, "deleted": True})
        assert [(m, p) for m, p, _ in writes(calls)] == [("DELETE", f"{TASK_PATH}/")]

    def test_delete_refused_names_the_action(self, plane_http, call):
        queue, _ = plane_http
        queue("DELETE", f"{TASK_PATH}/", {"error": "no"}, status=403)

        is_error, result = call("delete_plane_task", project_id=PROJECT, task_id=TASK)

        assert is_error
        assert result.endswith(f"Plane refused: you cannot delete this task in project {PROJECT}.")

    def test_activity_is_newest_first_and_limited(self, plane_http, call):
        queue, calls = plane_http
        queue(
            "GET",
            f"{TASK_PATH}/activities/",
            {"results": [{"id": TASK, "actor": {"display_name": "Ann"}, "field": "state", "new_value": "Done"}]},
        )

        is_error, result = call("get_plane_task_activity", project_id=PROJECT, task_id=TASK, limit=5)

        assert not is_error, result
        assert calls[0][2]["order_by"] == "-created_at"
        assert calls[0][2]["per_page"] == 5
        assert result["activities"][0]["actor"] == "Ann"
        assert result["activities"][0]["new_value"] == "Done"

    def test_links_round_trip(self, plane_http, call):
        queue, calls = plane_http
        queue("GET", f"{TASK_PATH}/links/", {"results": [{"id": LINK, "title": "t", "url": "https://x.test"}]})
        queue("POST", f"{TASK_PATH}/links/", {"id": LINK, "url": "https://x.test"}, status=201)
        queue("DELETE", f"{TASK_PATH}/links/{LINK}/", None, status=204)

        assert call("list_plane_task_links", project_id=PROJECT, task_id=TASK)[1]["links"][0]["url"] == "https://x.test"
        assert call("add_plane_task_link", project_id=PROJECT, task_id=TASK, url="https://x.test", title="t")[1] == {
            "id": LINK,
            "url": "https://x.test",
        }
        assert call("delete_plane_task_link", project_id=PROJECT, task_id=TASK, link_id=LINK)[1] == {
            "id": LINK,
            "deleted": True,
        }
        assert writes(calls)[0][2] == {"url": "https://x.test", "title": "t"}

    def test_join_calls_the_join_route(self, plane_http, call):
        queue, calls = plane_http
        queue("POST", f"{PROJECT_PATH}/join/", {"message": "Projects joined successfully"}, status=201)

        assert call("join_plane_project", project_id=PROJECT) == (False, {"project_id": PROJECT, "joined": True})
        assert [(m, p) for m, p, _ in writes(calls)] == [("POST", f"{PROJECT_PATH}/join/")]

    def test_429_message_carries_retry_after(self, plane_http, call):
        queue, _ = plane_http
        queue("GET", f"{PROJECT_PATH}/states/", {"detail": "slow"}, status=429, headers={"Retry-After": "30"})

        is_error, result = call("list_plane_states", project_id=PROJECT)

        assert is_error
        assert result.endswith("Plane rate limit reached; try again later. Retry after 30 seconds.")


@pytest.mark.unit
class TestCyclesAndModules:
    def test_current_view_is_read_as_a_plain_list(self, plane_http, call):
        queue, calls = plane_http
        queue("GET", f"{PROJECT_PATH}/cycles/", [{"id": CYCLE, "name": "Sprint 1", "status": "CURRENT"}])

        is_error, result = call("list_plane_cycles", project_id=PROJECT, view="current")

        assert not is_error, result
        assert result["cycles"][0]["name"] == "Sprint 1"
        assert calls[0][2] == {"cycle_view": "current"}

    def test_other_views_are_read_page_by_page(self, plane_http, call):
        queue, calls = plane_http
        queue("GET", f"{PROJECT_PATH}/cycles/", {"results": [{"id": CYCLE, "name": "S"}], "next_page_results": False})

        is_error, result = call("list_plane_cycles", project_id=PROJECT)

        assert not is_error, result
        assert calls[0][2]["cycle_view"] == "all"

    def test_create_cycle_sends_both_dates_as_given(self, plane_http, call):
        queue, calls = plane_http
        queue("POST", f"{PROJECT_PATH}/cycles/", {"id": CYCLE, "name": "Sprint 2"}, status=201)

        is_error, result = call(
            "create_plane_cycle",
            project_id=PROJECT,
            name="Sprint 2",
            start_date="2026-12-15T00:00:00Z",
            end_date="2026-12-29T00:00:00Z",
        )

        assert not is_error, result
        assert writes(calls)[0][2] == {
            "name": "Sprint 2",
            "start_date": "2026-12-15T00:00:00Z",
            "end_date": "2026-12-29T00:00:00Z",
        }
        assert result["url"].endswith(f"/acme/projects/{PROJECT}/cycles/{CYCLE}/")

    def test_a_single_date_is_left_to_plane_to_refuse(self, plane_http, call):
        queue, calls = plane_http
        queue(
            "POST",
            f"{PROJECT_PATH}/cycles/",
            {"error": "Both start date and end date are either required or are to be null"},
            status=400,
        )

        is_error, result = call("create_plane_cycle", project_id=PROJECT, name="S", start_date="2026-12-15T00:00:00Z")

        assert is_error
        assert "Both start date and end date" in result

    def test_add_tasks_to_a_completed_cycle_returns_plane_400(self, plane_http, call):
        queue, _ = plane_http
        queue(
            "POST",
            f"{PROJECT_PATH}/cycles/{CYCLE}/cycle-issues/",
            {"code": "CYCLE_COMPLETED", "message": "The Cycle has already been completed"},
            status=400,
        )

        is_error, result = call("add_plane_tasks_to_cycle", project_id=PROJECT, cycle_id=CYCLE, tasks=[TASK])

        assert is_error
        assert "CYCLE_COMPLETED" in result

    def test_tasks_given_by_key_or_id_are_sent_as_ids(self, plane_http, call):
        queue, calls = plane_http
        queue("GET", f"{WS}/work-items/NT-12/", KEY_TASK)
        queue("POST", f"{PROJECT_PATH}/cycles/{CYCLE}/cycle-issues/", [{"issue": TASK}, {"issue": TASK_2}])

        is_error, result = call("add_plane_tasks_to_cycle", project_id=PROJECT, cycle_id=CYCLE, tasks=["NT-12", TASK_2])

        assert not is_error, result
        assert result == {"cycle_id": CYCLE, "task_ids": [TASK, TASK_2]}
        assert writes(calls)[0][2] == {"issues": [TASK, TASK_2]}

    def test_a_refused_task_key_is_not_reported_as_a_refusal_in_the_target_project(self, plane_http, call):
        queue, calls = plane_http
        queue("GET", f"{WS}/work-items/TYPO-12/", {"error": "no"}, status=403)

        is_error, result = call("add_plane_tasks_to_cycle", project_id=PROJECT, cycle_id=CYCLE, tasks=["TYPO-12"])

        assert is_error
        assert result == "Plane refused: you cannot read task TYPO-12."
        assert writes(calls) == []

    def test_remove_from_cycle_and_module(self, plane_http, call):
        queue, calls = plane_http
        queue("DELETE", f"{PROJECT_PATH}/cycles/{CYCLE}/cycle-issues/{TASK}/", None, status=204)
        queue("DELETE", f"{PROJECT_PATH}/modules/{MODULE}/module-issues/{TASK}/", None, status=204)

        assert not call("remove_plane_task_from_cycle", project_id=PROJECT, cycle_id=CYCLE, task=TASK)[0]
        assert not call("remove_plane_task_from_module", project_id=PROJECT, module_id=MODULE, task=TASK)[0]
        assert [m for m, *_ in writes(calls)] == ["DELETE", "DELETE"]

    def test_add_tasks_to_module(self, plane_http, call):
        queue, calls = plane_http
        queue("POST", f"{PROJECT_PATH}/modules/{MODULE}/module-issues/", [{"issue": TASK}])

        assert call("add_plane_tasks_to_module", project_id=PROJECT, module_id=MODULE, tasks=[TASK]) == (
            False,
            {"module_id": MODULE, "task_ids": [TASK]},
        )
        assert writes(calls)[0][2] == {"issues": [TASK]}

    def test_a_task_that_plane_leaves_out_is_reported_not_claimed(self, plane_http, call):
        queue, _ = plane_http
        queue("POST", f"{PROJECT_PATH}/cycles/{CYCLE}/cycle-issues/", [{"issue": TASK}])

        is_error, result = call("add_plane_tasks_to_cycle", project_id=PROJECT, cycle_id=CYCLE, tasks=[TASK, TASK_2])

        assert not is_error, result
        assert result["task_ids"] == [TASK]
        assert result["not_added"] == [TASK_2]


@pytest.mark.unit
class TestAttachments:
    def test_list_is_read_without_paging(self, plane_http, call):
        queue, calls = plane_http
        queue(
            "GET",
            f"{TASK_PATH}/attachments/",
            [{"id": ATTACHMENT, "attributes": {"name": "a.png", "size": 10, "type": "image/png"}}],
        )

        is_error, result = call("list_plane_task_attachments", project_id=PROJECT, task_id=TASK)

        assert not is_error, result
        assert result["attachments"] == [
            {"id": ATTACHMENT, "name": "a.png", "size": 10, "type": "image/png", "created_at": None}
        ]
        assert "cursor" not in calls[0][2]

    def test_detail_gives_the_storage_url_from_the_redirect(self, plane_http, storage, call):
        queue, calls = plane_http
        queue(
            "GET",
            f"{TASK_PATH}/attachments/",
            [{"id": ATTACHMENT, "attributes": {"name": "a.png", "size": 10, "type": "image/png"}}],
        )
        queue(
            "GET",
            f"{TASK_PATH}/attachments/{ATTACHMENT}/",
            None,
            status=302,
            headers={"Location": "https://storage.example.com/a.png?sig=1"},
        )

        is_error, result = call("get_plane_task_attachment", project_id=PROJECT, task_id=TASK, attachment_id=ATTACHMENT)

        assert not is_error, result
        assert result["name"] == "a.png"
        assert result["download_url"] == "https://storage.example.com/a.png?sig=1"
        assert "expires" in result["download_url_note"]
        # The redirect is not followed: nothing else is requested after the detail.
        assert [path for _, path, *_ in calls] == [
            f"{TASK_PATH}/attachments/",
            f"{TASK_PATH}/attachments/{ATTACHMENT}/",
        ]

    def test_an_attachment_that_is_not_uploaded_returns_plane_400_text(self, plane_http, call):
        queue, _ = plane_http
        queue("GET", f"{TASK_PATH}/attachments/", [])
        queue(
            "GET",
            f"{TASK_PATH}/attachments/{ATTACHMENT}/",
            {"error": "The asset is not uploaded.", "status": False},
            status=400,
        )

        is_error, result = call("get_plane_task_attachment", project_id=PROJECT, task_id=TASK, attachment_id=ATTACHMENT)

        assert is_error
        assert "The asset is not uploaded." in result

    @pytest.mark.parametrize(
        "data, mime_type",
        [
            (PNG, "image/png"),
            (b"\xff\xd8\xff\xe0jpeg", "image/jpeg"),
            (b"GIF89agif", "image/gif"),
            (b"RIFF\x00\x00\x00\x00WEBPVP8 ", "image/webp"),
        ],
    )
    def test_an_image_comes_with_the_fields_and_an_image_block(self, plane_http, storage, call_result, data, mime_type):
        queue, _ = plane_http
        storage.body = data
        queue_attachment(queue, {"name": "a.png", "size": len(data), "type": "image/png"})

        result = get_attachment(call_result)

        assert images(result) == [{"type": "image", "data": base64.b64encode(data).decode(), "mimeType": mime_type}]
        fields = result["structuredContent"]
        assert fields == {
            "id": ATTACHMENT,
            "name": "a.png",
            "size": len(data),
            "type": "image/png",
            "created_at": None,
            "download_url": f"https://plane.example.com{SIGNED_PATH}",
            "download_url_note": "This link expires soon. Download the file now.",
        }
        assert result["content"][0]["type"] == "text"
        assert json.loads(result["content"][0]["text"]) == fields

    def test_storage_is_read_at_its_internal_address_as_the_public_host_without_the_key(
        self, plane_http, storage, call_result
    ):
        queue, _ = plane_http
        queue_attachment(queue, {"name": "a.png", "size": len(PNG), "type": "image/png"})

        get_attachment(call_result)

        [(path, headers)] = storage.requests
        assert path == SIGNED_PATH
        assert headers["host"] == "plane.example.com"
        assert "x-api-key" not in headers

    def test_without_an_internal_address_the_link_is_read_as_it_is(self, plane_http, storage, call_result, monkeypatch):
        queue, _ = plane_http
        monkeypatch.setattr(config, "STORAGE_URL", "")
        queue_attachment(queue, {"name": "a.png", "type": "image/png"}, location=f"{storage.url}{SIGNED_PATH}")

        result = get_attachment(call_result)

        assert len(images(result)) == 1
        assert storage.requests[0][1]["host"] == storage.url.removeprefix("http://")

    def test_a_declared_size_above_the_limit_is_not_read(self, plane_http, storage, call_result):
        queue, _ = plane_http
        queue_attachment(queue, {"name": "a.png", "size": IMAGE_LIMIT + 1, "type": "image/png"})

        result = get_attachment(call_result)

        assert not images(result)
        assert "too large" in result["structuredContent"]["image_note"]
        assert storage.requests == []

    def test_an_image_of_exactly_the_limit_is_shown(self, plane_http, storage, call_result):
        queue, _ = plane_http
        storage.body = PNG.ljust(IMAGE_LIMIT, b"0")
        queue_attachment(queue, {"name": "a.png", "size": IMAGE_LIMIT, "type": "image/png"})

        result = get_attachment(call_result)

        assert len(images(result)) == 1
        assert "image_note" not in result["structuredContent"]

    def test_a_body_larger_than_declared_is_dropped_before_it_is_read_whole(self, plane_http, storage, call_result):
        queue, _ = plane_http
        storage.body = PNG.ljust(50 * 1024 * 1024, b"0")
        queue_attachment(queue, {"name": "a.png", "size": 10, "type": "image/png"})

        result = get_attachment(call_result)

        assert not images(result)
        assert "too large" in result["structuredContent"]["image_note"]
        assert storage.wait(10)
        assert storage.sent_all is False

    def test_bytes_that_are_not_an_image_give_no_image_block(self, plane_http, storage, call_result):
        queue, _ = plane_http
        storage.body = b"<!doctype html><script></script>"
        queue_attachment(queue, {"name": "a.png", "size": 10, "type": "image/png"})

        result = get_attachment(call_result)

        assert not images(result)
        assert "could not be loaded" in result["structuredContent"]["image_note"]

    @pytest.mark.parametrize("file_type", ["application/pdf", "image/svg+xml", ["image/png"], None])
    def test_other_types_are_not_read(self, plane_http, storage, call_result, file_type):
        queue, _ = plane_http
        queue_attachment(queue, {"name": "a", "size": 10, "type": file_type})

        result = get_attachment(call_result)

        assert not images(result)
        assert "image_note" not in result["structuredContent"]
        assert result["structuredContent"]["download_url"]
        assert storage.requests == []

    @pytest.mark.parametrize("failure", ["refused", "redirect", "timeout", "cut_off"])
    def test_a_failed_read_keeps_the_link_and_says_so(self, plane_http, storage, call_result, monkeypatch, failure):
        queue, _ = plane_http
        if failure == "refused":
            storage.status = 403
        elif failure == "redirect":
            storage.status = 302
        elif failure == "timeout":
            storage.stall = True
            monkeypatch.setattr(config, "REQUEST_TIMEOUT_SECONDS", 0.2)
        else:
            storage.cut_off = True
        queue_attachment(queue, {"name": "a.png", "size": 10, "type": "image/png"})

        result = get_attachment(call_result)

        assert not images(result)
        assert "could not be loaded" in result["structuredContent"]["image_note"]
        assert result["structuredContent"]["download_url"]
        assert len(storage.requests) == 1

    @pytest.mark.parametrize("status, message", [(403, "Plane refused"), (404, "Not found")])
    def test_a_plane_refusal_is_the_tool_error_and_storage_is_not_read(
        self, plane_http, storage, call_result, status, message
    ):
        queue, _ = plane_http
        queue("GET", f"{TASK_PATH}/attachments/", [])
        queue("GET", f"{TASK_PATH}/attachments/{ATTACHMENT}/", {}, status=status)

        result = call_result("get_plane_task_attachment", project_id=PROJECT, task_id=TASK, attachment_id=ATTACHMENT)

        assert result["isError"]
        assert message in result["content"][0]["text"]
        assert storage.requests == []


@pytest.mark.unit
@pytest.mark.parametrize(
    "use_minio, expected", [("1", "http://plane-minio:9000"), ("0", "")], ids=["minio", "other-storage"]
)
def test_the_internal_storage_address_is_used_with_minio_only(monkeypatch, use_minio, expected):
    monkeypatch.setenv("USE_MINIO", use_minio)
    monkeypatch.setenv("AWS_S3_ENDPOINT_URL", "http://plane-minio:9000/")

    try:
        assert importlib.reload(config).STORAGE_URL == expected
    finally:
        monkeypatch.undo()
        importlib.reload(config)


@pytest.mark.unit
class TestBatchCreate:
    def item(self, title, project=PROJECT, **extra):
        return {"project_id": project, "title": title, "description": "Do it.", "type": "feature", **extra}

    def queue_metadata(self, queue, project=PROJECT, identifier="NT"):
        path = f"{WS}/projects/{project}"
        queue("GET", f"{path}/labels/", {"results": [{"id": LABEL, "name": "feature"}]})
        queue("GET", f"{path}/", {"identifier": identifier, "module_view": False})

    def test_each_item_is_created_in_order_and_metadata_is_read_once_per_project(self, plane_http, call):
        queue, calls = plane_http
        self.queue_metadata(queue)
        self.queue_metadata(queue, OTHER_PROJECT, "OT")
        queue("POST", f"{PROJECT_PATH}/work-items/", {"id": TASK, "sequence_id": 1}, status=201)
        queue("POST", f"{PROJECT_PATH}/work-items/", {"id": TASK_2, "sequence_id": 2}, status=201)
        queue("POST", f"{WS}/projects/{OTHER_PROJECT}/work-items/", {"id": TASK, "sequence_id": 7}, status=201)

        is_error, result = call(
            "create_plane_tasks",
            tasks=[self.item("A"), self.item("B"), self.item("C", OTHER_PROJECT)],
        )

        assert not is_error, result
        assert [(r["ok"], r["key"]) for r in result["results"]] == [(True, "NT-1"), (True, "NT-2"), (True, "OT-7")]
        reads = [path for method, path, *_ in calls if method == "GET"]
        assert reads.count(f"{PROJECT_PATH}/labels/") == 1
        assert reads.count(f"{PROJECT_PATH}/") == 1
        assert [body["name"] for *_, body in writes(calls)] == ["A", "B", "C"]

    def test_a_refused_item_does_not_stop_the_others(self, plane_http, call):
        queue, _ = plane_http
        self.queue_metadata(queue)
        queue("POST", f"{PROJECT_PATH}/work-items/", {"error": "bad"}, status=400)
        queue("POST", f"{PROJECT_PATH}/work-items/", {"id": TASK, "sequence_id": 2}, status=201)

        is_error, result = call("create_plane_tasks", tasks=[self.item("A"), self.item("B")])

        assert not is_error, result
        first, second = result["results"]
        assert first["ok"] is False and "Plane rejected the request" in first["error"]
        assert second == {"ok": True, "key": "NT-2", "url": second["url"]}

    def test_an_invalid_item_is_reported_and_the_rest_go_on(self, plane_http, call):
        queue, _ = plane_http
        self.queue_metadata(queue)
        queue("POST", f"{PROJECT_PATH}/work-items/", {"id": TASK, "sequence_id": 3}, status=201)

        is_error, result = call("create_plane_tasks", tasks=[self.item("A", parent_key="NOT A KEY!"), self.item("B")])

        assert not is_error, result
        assert result["results"][0]["ok"] is False
        assert result["results"][1]["ok"] is True

    def test_a_rate_limit_stops_the_list_and_marks_the_rest(self, plane_http, call):
        queue, calls = plane_http
        self.queue_metadata(queue)
        queue("POST", f"{PROJECT_PATH}/work-items/", {"id": TASK, "sequence_id": 1}, status=201)
        queue("POST", f"{PROJECT_PATH}/work-items/", {"detail": "slow"}, status=429, headers={"Retry-After": "5"})

        is_error, result = call("create_plane_tasks", tasks=[self.item("A"), self.item("B"), self.item("C")])

        assert not is_error, result
        assert [r["ok"] for r in result["results"]] == [True, False, False]
        assert [r["error"] for r in result["results"][1:]] == ["not sent (rate limit)"] * 2
        assert len(writes(calls)) == 2


@pytest.mark.unit
class TestWorkspaceSearch:
    def test_every_project_is_searched_and_a_refused_one_is_reported(self, plane_http, call):
        queue, calls = plane_http
        queue(
            "GET",
            f"{WS}/projects/",
            {
                "results": [
                    {"id": PROJECT, "name": "Mine", "identifier": "NT"},
                    {"id": OTHER_PROJECT, "name": "Public", "identifier": "PB"},
                ]
            },
        )
        queue(
            "GET",
            f"{PROJECT_PATH}/work-items/",
            {"results": [{"id": TASK, "name": "Fix", "sequence_id": 4, "state": {"name": "Todo", "group": "backlog"}}]},
        )
        queue("GET", f"{WS}/projects/{OTHER_PROJECT}/work-items/", {"error": "no"}, status=403)

        is_error, result = call("search_plane_tasks")

        assert not is_error, result
        assert [task["key"] for task in result["tasks"]] == ["NT-4"]
        [refused] = result["refused_projects"]
        assert refused["project_id"] == OTHER_PROJECT
        assert refused["name"] == "Public"
        assert refused["url"].endswith(f"/acme/projects/{OTHER_PROJECT}/issues/")
        assert "join_plane_project" in refused["hint"]
        assert refused["workspace_slug"] == "acme"

    def test_a_rate_limit_stops_the_search_and_keeps_what_was_found(self, plane_http, call):
        queue, calls = plane_http
        third = "00000000-0000-0000-0000-000000000003"
        queue(
            "GET",
            f"{WS}/projects/",
            {
                "results": [
                    {"id": PROJECT, "name": "Mine", "identifier": "NT"},
                    {"id": OTHER_PROJECT, "name": "Public", "identifier": "PB"},
                    {"id": third, "name": "Late", "identifier": "LT"},
                ]
            },
        )
        queue(
            "GET",
            f"{PROJECT_PATH}/work-items/",
            {"results": [{"id": TASK, "name": "Fix", "sequence_id": 4, "state": {"name": "Todo", "group": "backlog"}}]},
        )
        queue(
            "GET",
            f"{WS}/projects/{OTHER_PROJECT}/work-items/",
            {"detail": "slow"},
            status=429,
            headers={"Retry-After": "12"},
        )

        is_error, result = call("search_plane_tasks")

        assert not is_error, result
        assert [task["key"] for task in result["tasks"]] == ["NT-4"]
        assert [(p["project_id"], p["name"]) for p in result["not_searched"]] == [
            (OTHER_PROJECT, "Public"),
            (third, "Late"),
        ]
        assert "Retry after 12 seconds" in result["rate_limit_note"]
        assert all(path != f"{WS}/projects/{third}/work-items/" for _, path, *_ in calls)

    def test_archived_projects_are_not_searched(self, plane_http, call):
        queue, calls = plane_http
        queue(
            "GET",
            f"{WS}/projects/",
            {"results": [{"id": OTHER_PROJECT, "name": "Old", "identifier": "OL", "archived_at": "2026-01-01"}]},
        )

        assert call("search_plane_tasks") == (False, {"projects": [], "tasks": []})
        assert [path for _, path, *_ in calls] == [f"{WS}/projects/"]

    def test_no_refused_projects_key_when_nothing_is_refused(self, plane_http, call):
        queue, _ = plane_http
        queue("GET", f"{WS}/projects/", {"results": []})

        assert call("search_plane_tasks") == (False, {"projects": [], "tasks": []})

    def test_the_remote_search_is_unchanged_and_lists_joined_projects_only(self, plane_http, call):
        queue, calls = plane_http
        queue("GET", "/api/v1/users/me/repository-projects/", [])

        assert call("search_plane_tasks", remote="github.com/a/b") == (False, {"projects": [], "tasks": []})
        assert all(path != f"{WS}/projects/" for _, path, *_ in calls)


@pytest.mark.unit
class TestRelatedTasksInHiddenProjects:
    @pytest.mark.parametrize("status", [403, 404])
    def test_a_blocker_in_a_project_the_caller_cannot_see_is_left_out_of_a_module(self, plane_http, call, status):
        queue, _ = plane_http
        module_path = f"{PROJECT_PATH}/modules/{MODULE}"
        queue("GET", f"{module_path}/", {"id": MODULE, "name": "M"})
        queue("GET", f"{PROJECT_PATH}/", {"identifier": "NT"})
        queue(
            "GET",
            f"{module_path}/module-issues/",
            {"results": [{"id": TASK, "sequence_id": 1, "name": "A", "parent": None}]},
        )
        queue(
            "GET",
            f"{PROJECT_PATH}/work-items/{TASK}/relations/",
            {"blocked_by": [{"project_id": OTHER_PROJECT, "issue_id": TASK_2}]},
        )
        queue("GET", f"{WS}/projects/{OTHER_PROJECT}/work-items/{TASK_2}/", {"error": "no"}, status=status)

        is_error, result = call("get_plane_module", project_id=PROJECT, module_id=MODULE)

        assert not is_error, result
        assert result["tasks"][0]["blocked_by"] == []
