# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""The routes that Layerly calls in the name of a user: projects, tasks, links and the changes of a linked file."""

import json
import threading
import time
import uuid
from datetime import datetime, timedelta
from datetime import timezone as dt_timezone
from urllib.parse import quote

import pytest
from bs4 import BeautifulSoup
from django.core.cache import cache
from django.db import connection
from django.utils import timezone
from rest_framework.test import APIClient

from plane.api.rate_limit import ApiKeyRateThrottle
from plane.bgtasks.issue_activities_task import issue_activity
from plane.bgtasks.notification_task import notifications
from plane.bgtasks.webhook_task import model_activity
from plane.db.models import (
    Issue,
    IssueActivity,
    IssueAssignee,
    IssueComment,
    IssueRelation,
    IssueSubscriber,
    Notification,
    Project,
    ProjectMember,
    State,
    User,
    WorkItemLayerlyLink,
    Workspace,
    WorkspaceMember,
)
from plane.extensions import layerly
from plane.tests.extension_fixtures import make_board, make_issue

pytestmark = [pytest.mark.contract, pytest.mark.django_db]

BASE = "/api/v1/layerly/"
SCENE = "https://layerly.example.test/s/k7m2qx"
TASK_FIELDS = {"id", "key", "name", "state", "url"}


@pytest.fixture(autouse=True)
def web_url(settings):
    settings.WEB_URL = "https://plane.example.test/"


@pytest.fixture(autouse=True)
def activity(mocker):
    return mocker.patch.object(issue_activity, "delay")


@pytest.fixture
def key(workspace, create_user):
    return layerly.create_key(workspace, create_user)[1]


def person(workspace, name, role=15):
    user = User.objects.create(
        email=f"{uuid.uuid4().hex[:10]}@example.test", username=uuid.uuid4().hex, first_name=name
    )
    WorkspaceMember.objects.create(workspace=workspace, member=user, role=role)
    return user


def join(project, user, role=15):
    return ProjectMember.objects.create(project=project, member=user, role=role, is_active=True)


@pytest.fixture
def board(workspace, create_user):
    return make_board(workspace, create_user, "NT")


@pytest.fixture
def minh(workspace, board):
    user = person(workspace, "Minh")
    join(board.project, user)
    return user


@pytest.fixture
def guest(workspace, board):
    user = person(workspace, "Guest", role=5)
    join(board.project, user, role=5)
    return user


@pytest.fixture
def task(board):
    return make_issue(board, name="Design the shop screen")


@pytest.fixture
def elsewhere(workspace, minh):
    """A second workspace with its own board and task. Both it and the first Minh are members of that board."""
    other = Workspace.objects.create(name="Other", owner=workspace.owner, slug="other")
    user = person(other, "Minh")
    board = make_board(other, user, "EL")
    # Membership alone would let Minh in, so only the workspace of the key keeps these rows out.
    join(board.project, minh)
    return other, user, board, make_issue(board)


class Api:
    def __init__(self, key, name="Minh"):
        self.client = APIClient()
        self.key = key
        self.name = name

    def headers(self):
        headers = {"HTTP_X_API_KEY": self.key}
        if self.name is not None:
            headers["HTTP_X_PLANE_USER_NAME"] = quote(self.name, safe="-_.!~*'()")
        return headers

    def get(self, path, params=None):
        return self.client.get(BASE + path, params or {}, **self.headers())

    def post(self, path, body):
        return self.client.post(BASE + path, json.dumps(body), content_type="application/json", **self.headers())

    def delete(self, path):
        return self.client.delete(BASE + path, **self.headers())

    def projects(self):
        return self.get("projects/")

    def tasks(self, project, search=None):
        return self.get(f"projects/{project.id}/tasks/", {} if search is None else {"search": search})

    def names(self, project, search=None):
        response = self.tasks(project, search)
        assert response.status_code == 200, response.content
        return [item["name"] for item in response.json()["tasks"]]

    def link(self, issue, url=SCENE, name="Shop screen", kind="scene"):
        return self.post(f"tasks/{issue.id}/links/", {"url": url, "name": name, "kind": kind})

    def unlink(self, link_id):
        return self.delete(f"links/{link_id}/")


@pytest.fixture
def api(key, minh):
    return Api(key)


def stored(issue):
    return list(WorkItemLayerlyLink.objects.filter(issue=issue))


def error(response, status, code):
    assert (response.status_code, response.json()) == (status, {"error": code}), response.content


def archive(issue):
    Issue.objects.filter(pk=issue.pk).update(archived_at=timezone.now())


def archive_project(project):
    Project.objects.filter(pk=project.pk).update(archived_at=timezone.now())


def replay(activity):
    """Run the activity task with what the route sent to it."""
    issue_activity(**activity.call_args.kwargs)


class TestNamedUserOnEveryRoute:
    @pytest.mark.parametrize(
        "method, path",
        [
            ("get", "projects/"),
            ("get", f"projects/{uuid.uuid4()}/tasks/"),
            ("post", f"tasks/{uuid.uuid4()}/links/"),
            ("delete", f"links/{uuid.uuid4()}/"),
            ("get", f"links/{uuid.uuid4()}/"),
            ("post", f"links/{uuid.uuid4()}/changes/"),
        ],
    )
    @pytest.mark.parametrize(
        "name, status, code",
        [(None, 400, "user_required"), ("Nobody", 403, "user_unknown"), ("Twin", 403, "user_ambiguous")],
    )
    def test_a_name_that_is_not_one_member_is_refused(self, key, workspace, method, path, name, status, code):
        person(workspace, "Twin")
        person(workspace, "twin")
        api = Api(key, name)

        response = api.post(path, {}) if method == "post" else getattr(api, method)(path)

        error(response, status, code)


class TestProjects:
    def test_only_the_joined_projects_sorted_by_name(self, api, workspace, minh, board, elsewhere):
        def project(name, identifier, network=2, **fields):
            return Project.objects.create(
                name=name, identifier=identifier, workspace=workspace, network=network, **fields
            )

        secret = project("A secret", "SEC", network=0)
        join(secret, minh)
        project("Public but not joined", "PUB")
        join(project("Archived", "ARC", archived_at=timezone.now()), minh)
        left = join(project("Left", "LEF"), minh)
        ProjectMember.objects.filter(pk=left.pk).update(is_active=False)

        response = api.projects()

        assert response.status_code == 200
        assert response.json() == {
            "projects": [
                {"id": str(secret.id), "identifier": "SEC", "name": "A secret"},
                {"id": str(board.project.id), "identifier": "NT", "name": "Board NT"},
            ]
        }


class TestTasks:
    def test_the_fields_of_a_task(self, api, workspace, board, task):
        response = api.tasks(board.project)

        key = f"NT-{task.sequence_id}"
        assert response.status_code == 200
        assert response.json() == {
            "tasks": [
                {
                    "id": str(task.id),
                    "key": key,
                    "name": "Design the shop screen",
                    "state": "Todo",
                    "url": f"https://plane.example.test/{workspace.slug}/browse/{key}/",
                }
            ]
        }

    def test_a_project_that_the_user_cannot_open_is_404(self, api, workspace, minh, board, elsewhere):
        public = Project.objects.create(name="Public", identifier="PUB", workspace=workspace)
        archived = make_board(workspace, minh, "ARC").project
        archive_project(archived)

        for project in (public, archived, elsewhere[2].project):
            error(api.tasks(project), 404, "not_found")

    def test_a_restricted_guest_gets_only_their_own_tasks(self, key, board, guest, task):
        Issue.objects.filter(pk=make_issue(board, name="Mine").pk).update(created_by=guest)
        api = Api(key, "Guest")

        assert api.names(board.project) == ["Mine"]

        Project.objects.filter(pk=board.project.pk).update(guest_view_all_features=True)
        assert api.names(board.project) == ["Mine", "Design the shop screen"]

    def test_archived_draft_deleted_and_intake_tasks_are_left_out(self, api, board, task):
        archive(make_issue(board, name="Archived"))
        Issue.objects.filter(pk=make_issue(board, name="Draft").pk).update(is_draft=True)
        Issue.objects.filter(pk=make_issue(board, name="Deleted").pk).update(deleted_at=timezone.now())
        triage = State.triage_objects.create(name="Triage", project=board.project, group="triage")
        make_issue(board, state=triage, name="Intake")

        assert api.names(board.project) == ["Design the shop screen"]

    def test_search_matches_the_key_or_the_name(self, api, board):
        for number in range(1, 46):
            make_issue(board, name=f"Task number {number}.")
        make_issue(board, name="Thiết kế màn cửa hàng")
        make_issue(board, name="100% done_now")

        assert api.names(board.project, "NT-42") == ["Task number 42."]
        assert api.names(board.project, "nt-4") == [
            "100% done_now",
            "Thiết kế màn cửa hàng",
            *(f"Task number {number}." for number in (45, 44, 43, 42, 41, 40, 4)),
        ]
        assert api.names(board.project, "number 7.") == ["Task number 7."]
        assert api.names(board.project, "MÀN CỬA") == ["Thiết kế màn cửa hàng"]
        assert api.names(board.project, "%") == ["100% done_now"]
        assert api.names(board.project, "_") == ["100% done_now"]
        assert api.names(board.project, "9" * 40) == []
        error(api.tasks(board.project, "a\x00b"), 400, "invalid_request")

    def test_the_newest_fifty(self, api, board):
        for number in range(51):
            make_issue(board, name=str(number))

        assert api.names(board.project) == [str(number) for number in range(50, 0, -1)]


class TestLink:
    @pytest.mark.parametrize("role", [15, 20])
    def test_a_member_or_admin_links(self, key, workspace, board, task, activity, role):
        user = person(workspace, "Lan")
        join(board.project, user, role=role)

        response = Api(key, "Lan").link(task)

        assert response.status_code == 201, response.content
        [link] = stored(task)
        body = response.json()
        assert set(body) == {"id", "url", "name", "kind", "task"} and set(body["task"]) == TASK_FIELDS
        assert (body["id"], body["url"], body["name"], body["kind"]) == (str(link.id), SCENE, "Shop screen", "scene")
        assert body["task"]["id"] == str(task.id)
        assert (link.created_by_id, link.project_id, link.workspace_id) == (user.id, board.project.id, workspace.id)

        replay(activity)
        row = IssueActivity.objects.get(issue=task, field="link")
        assert (row.verb, row.actor_id, row.project_id) == ("created", user.id, board.project.id)
        assert (row.new_value, row.new_identifier) == (SCENE, link.id)

    def test_who_may_not_link(self, key, workspace, board, guest, task, minh, elsewhere):
        admin = person(workspace, "Boss", role=20)

        error(Api(key, "Guest").link(task), 404, "not_found")
        error(Api(key, "Boss").link(task), 404, "not_found")
        Issue.objects.filter(pk=task.pk).update(created_by=guest)
        error(Api(key, "Guest").link(task), 403, "not_allowed")
        error(Api(key).link(elsewhere[3]), 404, "not_found")
        assert not WorkItemLayerlyLink.objects.exists() and admin

    def test_the_same_address_again_replaces_name_and_kind(self, api, task, activity):
        first = api.link(task)

        second = api.link(task, name="New name", kind="psd")

        assert (second.status_code, second.json()["id"]) == (200, first.json()["id"])
        [link] = stored(task)
        assert (link.name, link.kind) == ("New name", "psd")
        assert (second.json()["name"], second.json()["kind"]) == ("New name", "psd")
        assert activity.call_count == 1

    def test_the_same_address_on_another_task_is_another_link(self, api, board, task):
        first = api.link(task)
        second = api.link(make_issue(board))

        assert second.status_code == 201 and second.json()["id"] != first.json()["id"]

    def test_another_member_sends_it_again_and_the_first_stays_the_author(self, key, workspace, board, minh, task):
        lan = person(workspace, "Lan")
        join(board.project, lan)
        first = Api(key).link(task)

        second = Api(key, "Lan").link(task)

        assert (second.status_code, second.json()["id"]) == (200, first.json()["id"])
        assert stored(task)[0].created_by_id == minh.id

    @pytest.mark.parametrize("put_away", [archive, lambda task: archive_project(task.project)])
    def test_an_archived_task_keeps_its_link_and_takes_no_new_one(self, api, task, put_away):
        first = api.link(task)
        put_away(task)

        again = api.link(task, name="Renamed")

        assert (again.status_code, again.json()["id"]) == (200, first.json()["id"])
        error(api.link(task, url=SCENE + "x"), 404, "not_found")
        assert [link.name for link in stored(task)] == ["Renamed"]

    def test_a_draft_takes_no_new_link(self, api, task):
        Issue.objects.filter(pk=task.pk).update(is_draft=True)

        error(api.link(task), 404, "not_found")

    def test_a_deleted_task_is_404(self, api, task):
        api.link(task)
        Issue.objects.filter(pk=task.pk).update(deleted_at=timezone.now())

        error(api.link(task), 404, "not_found")

    def test_a_user_who_lost_the_right_is_refused_and_the_link_stays(self, api, board, minh, task):
        api.link(task)
        membership = ProjectMember.objects.filter(project=board.project, member=minh)

        membership.update(role=5)
        error(api.link(task, name="Other"), 404, "not_found")
        Project.objects.filter(pk=board.project.pk).update(guest_view_all_features=True)
        error(api.link(task, name="Other"), 403, "not_allowed")
        membership.update(is_active=False)
        error(api.link(task, name="Other"), 404, "not_found")
        assert [link.name for link in stored(task)] == ["Shop screen"]

    @pytest.mark.parametrize(
        "change",
        [
            {"url": None},
            {"url": ""},
            {"url": "javascript:alert(1)"},
            {"url": "ftp://layerly.example.test/s/1"},
            {"url": "https:///s/1"},
            {"url": "http://[::1"},
            {"url": "https://layerly.example.test:port/s/1"},
            {"url": "https://layerly.example.test/s/1 2"},
            {"url": "https://layerly.example.test/s/\x00"},
            {"url": "https://layerly.example.test/s/đ"},
            {"url": "https://layerly.example.test/" + "a" * (2049 - 29)},
            {"url": 7},
            {"name": None},
            {"name": ""},
            {"name": "n" * 256},
            {"name": "a\x00b"},
            {"name": "\ud800"},
            {"kind": "video"},
            {"kind": None},
        ],
    )
    def test_a_wrong_body_is_refused(self, api, task, change):
        body = {"url": SCENE, "name": "Shop screen", "kind": "scene", **change}

        error(api.post(f"tasks/{task.id}/links/", body), 400, "invalid_request")
        assert stored(task) == []

    @pytest.mark.parametrize("body", [[], [SCENE], "text"])
    def test_a_body_that_is_not_an_object_is_refused(self, api, task, body):
        error(api.post(f"tasks/{task.id}/links/", body), 400, "invalid_request")

    def test_the_longest_address_and_name_and_a_host_without_a_dot(self, api, task):
        prefix = "http://layerly:3000/"
        url = prefix + "".join(uuid.uuid4().hex for _ in range(70))[: 2048 - len(prefix)]

        response = api.link(task, url=url, name="Đ" * 255)

        assert len(url) == 2048 and response.status_code == 201, response.content
        assert stored(task)[0].url == url


class TestRemove:
    def test_removes_once_with_one_activity_of_the_user(self, key, workspace, board, minh, task, activity):
        lan = person(workspace, "Lan")
        join(board.project, lan)
        link_id = Api(key).link(task).json()["id"]
        activity.reset_mock()

        response = Api(key, "Lan").unlink(link_id)

        assert response.status_code == 204 and stored(task) == []
        assert activity.call_count == 1
        replay(activity)
        row = IssueActivity.objects.get(issue=task, field="link")
        assert (row.verb, row.actor_id, row.project_id, row.old_value) == ("deleted", lan.id, board.project.id, SCENE)

        error(Api(key).unlink(link_id), 404, "not_found")
        assert activity.call_count == 1

    def test_the_address_linked_again_gets_a_new_id(self, api, task):
        first = api.link(task).json()["id"]
        api.unlink(first)

        again = api.link(task)

        assert again.status_code == 201 and again.json()["id"] != first

    def test_every_missing_right_is_403(self, key, workspace, board, minh, guest, task):
        outsider = person(workspace, "Outsider")
        boss = person(workspace, "Boss", role=20)
        link_id = Api(key).link(task).json()["id"]

        for name in ("Guest", "Outsider", "Boss"):
            error(Api(key, name).unlink(link_id), 403, "not_allowed")
        Project.objects.filter(pk=board.project.pk).update(guest_view_all_features=True)
        error(Api(key, "Guest").unlink(link_id), 403, "not_allowed")
        ProjectMember.objects.filter(project=board.project, member=minh).update(is_active=False)
        error(Api(key).unlink(link_id), 403, "not_allowed")
        assert len(stored(task)) == 1 and outsider and boss

    def test_a_link_of_another_workspace_is_404(self, api, elsewhere):
        other, user, _, issue = elsewhere
        theirs = Api(layerly.create_key(other, user)[1])
        link_id = theirs.link(issue).json()["id"]

        error(api.unlink(link_id), 404, "not_found")
        assert len(stored(issue)) == 1

    @pytest.mark.parametrize(
        "gone",
        [
            lambda task: Issue.objects.filter(pk=task.pk).update(deleted_at=timezone.now()),
            lambda task: Project.objects.filter(pk=task.project_id).update(deleted_at=timezone.now()),
        ],
    )
    def test_a_link_of_a_deleted_task_is_404(self, api, task, gone):
        link_id = api.link(task).json()["id"]
        gone(task)

        error(api.unlink(link_id), 404, "not_found")

    @pytest.mark.parametrize("put_away", [archive, lambda task: archive_project(task.project)])
    def test_an_archived_task_still_lets_the_link_go(self, api, task, put_away):
        link_id = api.link(task).json()["id"]
        put_away(task)

        assert api.unlink(link_id).status_code == 204


class TestMovedTask:
    def test_link_and_remove_follow_the_project_of_the_task(self, key, workspace, board, minh, task, activity):
        link_id = Api(key).link(task).json()["id"]
        lan = person(workspace, "Lan")
        target = make_board(workspace, lan, "MV")
        Issue.objects.filter(pk=task.pk).update(project=target.project, state=target.todo)

        error(Api(key).link(task), 404, "not_found")
        error(Api(key).unlink(link_id), 403, "not_allowed")
        again = Api(key, "Lan").link(task)
        assert (again.status_code, again.json()["id"]) == (200, link_id)
        assert again.json()["task"]["key"] == f"MV-{task.sequence_id}"

        activity.reset_mock()
        assert Api(key, "Lan").unlink(link_id).status_code == 204
        assert activity.call_args.kwargs["project_id"] == str(target.project.id)


@pytest.mark.django_db(transaction=True)
class TestTwoAtOnce:
    def test_two_requests_make_one_link(self, key, minh, task, activity, mocker):
        # Both callers stop before the insert, so neither has seen the row of the other.
        barrier = threading.Barrier(2)
        save = WorkItemLayerlyLink.save

        def save_together(link, *args, **kwargs):
            if link._state.adding:
                barrier.wait(10)
            return save(link, *args, **kwargs)

        mocker.patch.object(WorkItemLayerlyLink, "save", save_together)
        responses, errors = [], []

        def send(name):
            try:
                responses.append(Api(key).link(task, name=name))
            except Exception as failure:  # noqa: BLE001 - reported below
                errors.append(failure)
            finally:
                connection.close()

        threads = [threading.Thread(target=send, args=(name,)) for name in ("First", "Second")]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
            assert not thread.is_alive()

        assert errors == []
        assert sorted(response.status_code for response in responses) == [200, 201]
        [link] = stored(task)
        assert {response.json()["id"] for response in responses} == {str(link.id)}
        assert activity.call_count == 1


START = datetime(2026, 12, 1, 9, 0, tzinfo=dt_timezone.utc)


def minute(number):
    return START + timedelta(minutes=number)


def record(issue, old, new, user, number):
    """Let the activity task write a change of state that was made at ``minute(number)``."""
    issue_activity(
        type="issue.activity.updated",
        requested_data=json.dumps({"state_id": str(new.id)}),
        current_instance=json.dumps({"state_id": str(old.id)}),
        issue_id=str(issue.id),
        actor_id=str(user.id),
        project_id=str(issue.project_id),
        epoch=int(minute(number).timestamp()),
    )


def move(issue, new, user, number):
    old = Issue.objects.get(pk=issue.pk).state
    Issue.objects.filter(pk=issue.pk).update(state=new)
    record(issue, old, new, user, number)


def assign(issue, *users):
    for user in users:
        IssueAssignee.objects.create(issue=issue, assignee=user, project=issue.project)


def who(user):
    return {"id": str(user.id), "name": user.display_name}


@pytest.fixture
def lan(workspace, board):
    user = person(workspace, "Lan")
    join(board.project, user)
    return user


@pytest.fixture
def link_id(api, task, activity):
    link = api.link(task, name="shop.psd", kind="psd").json()["id"]
    activity.reset_mock()
    return link


@pytest.fixture
def start_of(api, link_id):
    """``(minute, user id)`` of the start that the route gives, or None."""

    def read():
        response = api.get(f"links/{link_id}/")
        assert response.status_code == 200, response.content
        task = response.json()["task"]
        if task["startedAt"] is None:
            assert task["startedBy"] is None
            return None
        return (datetime.fromisoformat(task["startedAt"]) - START) / timedelta(minutes=1), task["startedBy"]["id"]

    return read


class TestTaskOfLink:
    def test_the_fields(self, api, workspace, board, task, lan, minh, link_id):
        gone = person(workspace, "Gone")
        join(board.project, gone)
        assign(task, lan, minh, gone)
        ProjectMember.objects.filter(member=gone).update(is_active=False)
        IssueAssignee.objects.filter(assignee=minh).update(deleted_at=timezone.now())

        key = f"NT-{task.sequence_id}"
        assert api.get(f"links/{link_id}/").json() == {
            "task": {
                "id": str(task.id),
                "key": key,
                "name": "Design the shop screen",
                "state": "Todo",
                "url": f"https://plane.example.test/{workspace.slug}/browse/{key}/",
                "stateGroup": "unstarted",
                "startedAt": None,
                "startedBy": None,
                "assignees": [who(lan)],
            }
        }

    def test_only_a_move_into_the_started_groups_starts_the_task(self, start_of, board, task, lan, minh):
        review = State.objects.create(name="Review", project=board.project, group="started")
        first, second, third = (1.0, str(lan.id)), (6.0, str(minh.id)), (8.0, str(lan.id))

        steps = [
            (board.in_progress, lan, first),
            (review, minh, first),
            (board.done, minh, first),
            (board.in_progress, minh, first),
            (board.backlog, minh, None),
            (board.done, minh, second),
            (board.cancelled, lan, second),
            (board.in_progress, lan, third),
            (board.todo, lan, None),
        ]
        for number, (state, user, expected) in enumerate(steps, start=1):
            move(task, state, user, number)
            assert start_of() == expected, number

    def test_a_task_created_in_a_started_state(self, start_of, board, task, lan, minh):
        Issue.objects.filter(pk=task.pk).update(state=board.in_progress, created_at=minute(0), created_by=lan)
        assert start_of() == (0.0, str(lan.id))

        move(task, board.done, minh, 5)
        assert start_of() == (0.0, str(lan.id))

        move(task, board.todo, minh, 6)
        move(task, board.in_progress, minh, 7)
        assert start_of() == (7.0, str(minh.id))

    def test_rows_that_the_worker_writes_late_and_out_of_order(self, start_of, board, task, lan, minh):
        move(task, board.in_progress, lan, 1)
        move(task, board.todo, lan, 2)
        Issue.objects.filter(pk=task.pk).update(state=board.done)
        assert start_of() is None

        record(task, board.in_progress, board.done, minh, 4)
        record(task, board.todo, board.in_progress, minh, 3)
        assert start_of() == (3.0, str(minh.id))

    @pytest.mark.parametrize("soft", [True, False])
    def test_states_that_were_renamed_or_deleted(self, start_of, board, task, lan, minh, soft):
        doing = State.objects.create(name="Doing", project=board.project, group="started")
        move(task, doing, lan, 1)
        move(task, board.in_progress, minh, 2)
        State.objects.filter(pk=board.in_progress.pk).update(name="Todo now")
        State.objects.filter(pk=board.todo.pk).update(name="In Progress")
        # Without the row of the state nobody can say that it was a started one.
        expected = (1.0, str(lan.id)) if soft else (2.0, str(minh.id))

        if soft:
            State.objects.filter(pk=doing.pk).update(deleted_at=timezone.now())
        else:
            State.objects.filter(pk=doing.pk).delete(soft=False)

        assert start_of() == expected

    def test_an_intake_task_that_goes_straight_to_work(self, start_of, board, task, lan):
        triage = State.triage_objects.create(name="Triage", project=board.project, group="triage")
        Issue.objects.filter(pk=task.pk).update(state=triage)
        assert start_of() is None

        move(task, board.in_progress, lan, 3)
        assert start_of() == (3.0, str(lan.id))

    def test_a_task_in_another_project_keeps_its_start(self, workspace, start_of, board, task, lan, minh):
        move(task, board.in_progress, lan, 1)
        target = make_board(workspace, minh, "MV")
        Issue.objects.filter(pk=task.pk).update(project=target.project, state=target.in_progress)

        assert start_of() == (1.0, str(lan.id))
        move(task, target.done, minh, 2)
        assert start_of() == (1.0, str(lan.id))

    def test_a_start_by_a_removed_user(self, api, link_id, board, task, lan):
        move(task, board.in_progress, lan, 1)
        IssueActivity.objects.filter(issue=task, field="state").update(actor=None)

        body = api.get(f"links/{link_id}/").json()["task"]
        assert body["startedAt"] is not None and body["startedBy"] is None


def change_body(**fields):
    return {
        "id": str(uuid.uuid4()),
        "url": "https://layerly.example.test/p/k7?from=3&to=5",
        "name": "shop.psd",
        "fromVersion": 3,
        "toVersion": 5,
        "note": "",
        "changes": [],
        "more": 0,
        **fields,
    }


@pytest.fixture
def tell(key, link_id, mocker):
    webhook = mocker.patch.object(model_activity, "delay")

    def send(by="Minh", link=link_id, **fields):
        return Api(key, by).post(f"links/{link}/changes/", change_body(**fields))

    send.webhook = webhook
    return send


def comments(issue):
    return list(IssueComment.objects.filter(issue=issue))


def deliver(activity, mocker):
    """Run the two worker tasks with what the route sent."""
    send = mocker.patch.object(notifications, "delay")
    replay(activity)
    notifications(**send.call_args.kwargs)


class TestAccessToTheTaskOfLink:
    """Both routes let in the people who can see the task, which is the rule of an ordinary comment."""

    @pytest.fixture
    def answers(self, key, tell, link_id):
        def ask(name, link=link_id):
            read, written = Api(key, name).get(f"links/{link}/"), tell(by=name, link=link)
            for response in (read, written):
                if response.status_code == 404:
                    error(response, 404, "not_found")
            return read.status_code, written.status_code

        return ask

    def test_members_and_guests(self, answers, workspace, board, guest, task, lan):
        person(workspace, "Boss", role=20)

        assert answers("Lan") == (200, 201)
        assert answers("Boss") == (404, 404)
        assert answers("Guest") == (404, 404)
        Issue.objects.filter(pk=task.pk).update(created_by=guest)
        assert answers("Guest") == (200, 201)
        Issue.objects.filter(pk=task.pk).update(created_by=None)
        Project.objects.filter(pk=board.project.pk).update(guest_view_all_features=True)
        assert answers("Guest") == (200, 201)
        ProjectMember.objects.filter(project=board.project, member=lan).update(is_active=False)
        assert answers("Lan") == (404, 404)

    @pytest.mark.parametrize("put_away", [archive, lambda task: archive_project(task.project)])
    def test_an_archived_task_is_open_as_for_an_ordinary_comment(self, answers, task, put_away):
        put_away(task)

        assert answers("Minh") == (200, 201)

    @pytest.mark.parametrize(
        "gone",
        [
            lambda task: Issue.objects.filter(pk=task.pk).update(deleted_at=timezone.now()),
            lambda task: Project.objects.filter(pk=task.project_id).update(deleted_at=timezone.now()),
            lambda task: WorkItemLayerlyLink.objects.filter(issue=task).delete(),
        ],
    )
    def test_a_deleted_task_project_or_link(self, answers, task, gone):
        gone(task)

        assert answers("Minh") == (404, 404)

    def test_a_link_of_another_workspace(self, answers, elsewhere):
        other, user, _, issue = elsewhere
        theirs = Api(layerly.create_key(other, user)[1]).link(issue).json()["id"]

        assert answers("Minh", link=theirs) == (404, 404)
        assert comments(issue) == []


class TestTellAboutChanges:
    def test_the_comment(self, tell, workspace, board, task, minh, lan):
        assign(task, lan, minh)

        response = tell(
            note="The price is new.\nPlease check the button.",
            changes=[
                {"kind": "other", "layer": "Canvas", "detail": "80 × 20 → 100 × 20"},
                {"kind": "text", "layer": "Shop / Price", "detail": "“100” → “120”"},
                {"kind": "picture", "layer": "Shop / Buy", "detail": ""},
                {"kind": "text", "layer": "Shop / Title", "detail": ""},
            ],
            more=7,
        )

        assert response.status_code == 201, response.content
        [comment] = comments(task)
        assert response.json() == {
            "id": str(comment.id),
            "url": f"https://plane.example.test/{workspace.slug}/browse/NT-{task.sequence_id}/#comment-{comment.id}",
            "mentioned": [who(lan)],
        }
        assert (comment.actor_id, comment.created_by_id, comment.access) == (minh.id, minh.id, "INTERNAL")
        assert (comment.project_id, comment.workspace_id) == (board.project.id, workspace.id)
        assert comment.description.description_html == comment.comment_html
        mention = BeautifulSoup(comment.comment_html, "html.parser").find("mention-component")
        assert uuid.UUID(mention["id"])
        assert comment.comment_html == (
            f'<p><mention-component id="{mention["id"]}" entity_identifier="{lan.id}" entity_name="user_mention">'
            f"</mention-component> {minh.display_name} changed <strong>shop.psd</strong> (version 3 → 5) </p>"
            "<p>The price is new. <br>Please check the button. </p>"
            "<p><strong>File</strong> </p><ul><li><p>Canvas: 80 × 20 → 100 × 20 </p></li></ul>"
            "<p><strong>Text changed</strong> </p>"
            "<ul><li><p>Shop / Price: “100” → “120” </p></li><li><p>Shop / Title </p></li></ul>"
            "<p><strong>Pictures changed</strong> </p><ul><li><p>Shop / Buy </p></li></ul>"
            "<p>and 7 more </p>"
            '<p><a href="https://layerly.example.test/p/k7?from=3&amp;to=5" target="_blank" '
            'rel="noopener noreferrer">See the changes in Layerly</a></p>'
        )

    def test_it_notifies_like_a_comment_of_the_web_app(self, tell, workspace, board, task, minh, lan, activity, mocker):
        assign(task, lan)
        reader = person(workspace, "Reader")
        join(board.project, reader)
        IssueSubscriber.objects.create(issue=task, subscriber=reader, project=board.project)

        comment_id = tell().json()["id"]
        deliver(activity, mocker)

        row = IssueActivity.objects.get(issue=task, field="comment")
        assert (row.verb, row.actor_id, str(row.issue_comment_id)) == ("created", minh.id, comment_id)
        senders = dict(Notification.objects.filter(entity_identifier=task.id).values_list("receiver", "sender"))
        assert senders == {
            lan.id: "in_app:issue_activities:mentioned",
            reader.id: "in_app:issue_activities:subscribed",
        }
        assert Notification.objects.count() == 2
        assert IssueSubscriber.objects.filter(issue=task, subscriber=minh).exists()
        [call] = tell.webhook.call_args_list
        assert (call.kwargs["model_name"], call.kwargs["model_id"]) == ("issue_comment", comment_id)
        assert (call.kwargs["slug"], call.kwargs["actor_id"]) == (workspace.slug, minh.id)

    def test_who_is_mentioned(self, tell, workspace, board, task, minh, lan):
        def names(name="Minh"):
            return [user["id"] for user in tell(name).json()["mentioned"]]

        assert names() == []
        move(task, board.in_progress, lan, 1)
        assert names() == [str(lan.id)]
        assert names("Lan") == []

        assign(task, minh)
        assert names() == [str(lan.id)]
        assert names("Lan") == [str(minh.id)]

        gone = person(workspace, "Gone")
        join(board.project, gone)
        assign(task, gone)
        assert names("Lan") == sorted([str(minh.id), str(gone.id)], key=lambda pk: User.objects.get(pk=pk).display_name)
        ProjectMember.objects.filter(member=gone).update(is_active=False)
        ProjectMember.objects.filter(member=lan).update(is_active=False)
        assert names() == []

    def test_the_automation_user_is_not_mentioned(self, tell, board, task):
        bot = User.objects.create(email="bot@example.test", username="bot", first_name="Plane", is_bot=True)
        join(board.project, bot)
        move(task, board.in_progress, bot, 1)

        assert tell().json()["mentioned"] == []

    def test_the_same_id_again_changes_nothing(self, key, tell, task, lan, minh, activity):
        assign(task, lan)
        change_id = str(uuid.uuid4())
        first = tell(id=change_id)
        IssueAssignee.objects.filter(issue=task).delete()

        again = tell("Lan", id=change_id.upper(), note="Other")

        assert (first.status_code, again.status_code) == (201, 200)
        assert again.json() == first.json() and again.json()["mentioned"] == [who(lan)]
        assert len(comments(task)) == activity.call_count == tell.webhook.call_count == 1

        IssueComment.objects.filter(issue=task).delete()
        assert (tell(id=change_id).status_code, comments(task)) == (200, [])

    def test_the_same_id_on_another_task_is_another_comment(self, api, tell, board, task):
        other = make_issue(board)
        change_id = str(uuid.uuid4())

        tell(id=change_id)
        second = tell(link=api.link(other).json()["id"], id=change_id)

        assert second.status_code == 201 and len(comments(task)) == len(comments(other)) == 1

    def test_everything_from_layerly_is_escaped(self, tell, task, minh):
        User.objects.filter(pk=minh.pk).update(display_name="<i>Minh</i>")
        evil = '"><img src=x onerror=alert(1)></p><mention-component entity_name="user_mention" entity_identifier="1">'

        response = tell(
            url='https://layerly.example.test/"onclick="alert(1)\'<b>',
            name=evil,
            note=evil,
            changes=[{"kind": "other", "layer": evil, "detail": evil}],
        )

        assert response.status_code == 201 and response.json()["mentioned"] == []
        soup = BeautifulSoup(comments(task)[0].comment_html, "html.parser")
        assert {tag.name for tag in soup.find_all(True)} == {"p", "strong", "ul", "li", "a"}
        assert set(soup.a.attrs) == {"href", "target", "rel"}
        assert soup.get_text().count(evil) == 4 and "<i>Minh</i> changed" in soup.get_text()

    def test_odd_characters_and_long_names(self, tell, task):
        response = tell(
            name="shop\x00\n.psd\x00",
            note=" One\r\nTwo\x03\x00\ud800 👩‍🎨 ",
            changes=[
                {"kind": "added", "layer": "Nút\n mua 🛒\x00", "detail": "a\ud83d"},
                {"kind": "added", "layer": "\x00", "detail": ""},
                {"kind": "added", "layer": "x" * 300, "detail": ""},
            ],
        )

        assert response.status_code == 201, response.content
        html = comments(task)[0].comment_html
        assert "<strong>shop .psd</strong>" in html
        assert "<p>One <br>Two   👩‍🎨 </p>" in html
        assert "<li><p>Nút mua 🛒: a </p></li><li><p>(no name) </p></li>" in html
        assert f"<li><p>{'x' * 254}… </p></li>" in html

    @pytest.mark.parametrize(
        "change",
        [
            {"id": None},
            {"id": 7},
            {"id": "not-a-uuid"},
            {"url": None},
            {"url": "javascript:alert(1)"},
            {"url": "ftp://layerly.example.test/p"},
            {"name": None},
            {"name": " \x00"},
            {"fromVersion": "3"},
            {"toVersion": True},
            {"toVersion": 1.5},
            {"more": None},
            {"more": -1},
            {"note": None},
            {"note": "n" * 2001},
            {"changes": None},
            {"changes": ["text"]},
            {"changes": [{"kind": "text", "layer": "a", "detail": ""}] * 51},
            {"changes": [{"kind": "video", "layer": "a", "detail": ""}]},
            {"changes": [{"kind": [], "layer": "a", "detail": ""}]},
            {"changes": [{"kind": "text", "layer": None, "detail": ""}]},
            {"changes": [{"kind": "text", "layer": "a"}]},
        ],
    )
    def test_a_wrong_body_is_refused(self, tell, task, change):
        error(tell(**change), 400, "invalid_request")
        assert comments(task) == []

    def test_a_body_that_is_not_an_object_is_refused(self, api, link_id):
        error(api.post(f"links/{link_id}/changes/", []), 400, "invalid_request")

    def test_the_largest_body(self, tell, task):
        row = {"kind": "look", "layer": "Đ" * 255, "detail": "Đ" * 255}

        # Any version of UUID is an id.
        response = tell(id=str(uuid.uuid1()), note="Đ" * 2000, changes=[row] * 50)

        assert response.status_code == 201 and comments(task)[0].comment_html.count("<li>") == 50


@pytest.mark.django_db(transaction=True)
class TestTheSameChangeAtOnce:
    def test_two_requests_make_one_comment(self, key, task, lan, link_id, activity, mocker):
        assign(task, lan)
        webhook = mocker.patch.object(model_activity, "delay")
        body = change_body()
        # Both requests have been checked before the first one saves.
        barrier = threading.Barrier(2)
        save = layerly.save_change

        def save_together(*args):
            barrier.wait(10)
            return save(*args)

        mocker.patch.object(layerly, "save_change", save_together)
        # The first one is slow, so that without a lock the second would not see its comment.
        store = IssueComment.save

        def store_slowly(comment, *args, **kwargs):
            time.sleep(0.3)
            return store(comment, *args, **kwargs)

        mocker.patch.object(IssueComment, "save", store_slowly)
        responses, errors = [], []

        def send():
            try:
                responses.append(Api(key).post(f"links/{link_id}/changes/", body))
            except Exception as failure:  # noqa: BLE001 - reported below
                errors.append(failure)
            finally:
                connection.close()

        threads = [threading.Thread(target=send) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
            assert not thread.is_alive()

        assert errors == []
        assert sorted(response.status_code for response in responses) == [200, 201]
        assert responses[0].json() == responses[1].json()
        assert len(comments(task)) == activity.call_count == webhook.call_count == 1
        deliver(activity, mocker)
        assert Notification.objects.filter(receiver=lan).count() == 1


def cached_text():
    """Every entry of the cache, its name and its value."""
    return " ".join(f"{name} {cache.get(name)!r}" for name in cache.keys("*"))


class TestLimit:
    def test_the_cache_never_holds_the_key(self, api, key):
        assert api.projects().status_code == 200

        assert cache.keys("api_key:*") != []
        # A bare boolean, so that a failure does not print the key.
        held = key in cached_text()
        assert held is False

    def test_each_key_has_its_own_count(self, api, elsewhere, mocker):
        other, user, _, _ = elsewhere
        theirs = Api(layerly.create_key(other, user)[1])
        mocker.patch.object(ApiKeyRateThrottle, "rate", "1/minute")

        first = api.projects()

        assert first.status_code == 200
        assert first["X-RateLimit-Remaining"] == "0" and int(first["X-RateLimit-Reset"]) > 0
        assert api.projects().status_code == 429
        assert theirs.projects().status_code == 200

    def test_two_people_with_one_key_share_one_count(self, api, key, workspace, mocker):
        person(workspace, "Lan")
        mocker.patch.object(ApiKeyRateThrottle, "rate", "1/minute")

        assert api.projects().status_code == 200
        assert Api(key, "Lan").projects().status_code == 429

    def test_an_ordinary_key_keeps_its_cache_entry(self, api_client, api_token):
        response = api_client.get("/api/v1/users/me/", HTTP_X_API_KEY=api_token.token)

        assert response.status_code == 200 and cache.get(f"api_key:{api_token.token}") is not None

    def test_too_many_requests_are_429(self, api, mocker):
        mocker.patch.object(ApiKeyRateThrottle, "rate", "1/minute")

        assert api.projects().status_code == 200
        response = api.projects()

        assert response.status_code == 429 and int(response["Retry-After"]) > 0
        assert response.json() == {"error_code": 5900, "error_message": "RATE_LIMIT_EXCEEDED"}


class TestDeveloperTask:
    """A file linked to the task of its design is worked with in the task that this one blocks."""

    @pytest.fixture
    def blocks(self, board):
        def make(task, **fields):
            blocked = make_issue(board, name="Build the shop screen")
            IssueRelation.objects.create(
                issue=blocked, related_issue=task, relation_type="blocked_by", project=board.project, **fields
            )
            return blocked

        return make

    @pytest.fixture
    def shown(self, key, link_id):
        return lambda by="Minh": Api(key, by).get(f"links/{link_id}/").json()["task"]

    def test_the_comment_goes_to_the_developer(self, shown, tell, blocks, board, task, minh, lan):
        assign(task, minh)
        move(task, board.done, minh, 1)
        building = blocks(task)
        assign(building, lan)
        move(building, board.in_progress, lan, 2)

        answer = shown()
        assert (answer["id"], answer["name"], answer["stateGroup"]) == (
            str(building.id),
            "Build the shop screen",
            "started",
        )
        assert answer["startedBy"] == who(lan) and answer["assignees"] == [who(lan)]

        response = tell()
        assert response.json()["mentioned"] == [who(lan)]
        assert f"-{building.sequence_id}/#comment-" in response.json()["url"]
        assert (len(comments(building)), comments(task)) == (1, [])

    def test_nobody_has_started_it(self, shown, blocks, board, task, minh):
        move(task, board.done, minh, 1)
        building = blocks(task)

        answer = shown()
        assert (answer["id"], answer["startedAt"]) == (str(building.id), None)

    def test_which_one_of_several(self, shown, blocks, board, task, lan):
        waiting, first, second = blocks(task), blocks(task), blocks(task)
        assert shown()["id"] == str(second.id)
        move(first, board.done, lan, 1)
        assert shown()["id"] == str(first.id)
        move(waiting, board.in_progress, lan, 2)
        assert shown()["id"] == str(waiting.id)
        move(second, board.in_progress, lan, 3)
        assert shown()["id"] == str(second.id)

    def test_the_linked_task_is_in_progress(self, shown, blocks, board, task, minh, lan):
        move(task, board.in_progress, minh, 1)
        waiting = blocks(task)
        assert shown()["id"] == str(task.id)
        move(waiting, board.in_progress, lan, 2)
        assert shown()["id"] == str(waiting.id)

    def test_tasks_that_do_not_count(self, shown, blocks, workspace, board, task, minh):
        cancelled, gone, unrelated = blocks(task), blocks(task), blocks(task)
        Issue.objects.filter(pk=cancelled.pk).update(state=board.cancelled)
        archive(gone)
        IssueRelation.objects.filter(issue=unrelated).delete()
        blocker = make_issue(board)
        IssueRelation.objects.create(
            issue=task, related_issue=blocker, relation_type="blocked_by", project=board.project
        )
        other = make_issue(board)
        IssueRelation.objects.create(issue=other, related_issue=task, relation_type="relates_to", project=board.project)
        assert shown()["id"] == str(task.id)

        hidden = make_issue(make_board(workspace, person(workspace, "Else"), "EL"))
        IssueRelation.objects.create(
            issue=hidden, related_issue=task, relation_type="blocked_by", project=hidden.project
        )
        assert shown()["id"] == str(task.id)

    def test_a_task_in_a_deleted_project_does_not_count(self, shown, tell, workspace, board, task, minh, lan):
        other = make_board(workspace, person(workspace, "Else"), "EL")
        join(other.project, minh)
        building = make_issue(other)
        IssueRelation.objects.create(
            issue=building, related_issue=task, relation_type="blocked_by", project=other.project
        )
        move(building, other.in_progress, lan, 1)
        assert shown()["id"] == str(building.id)

        Project.objects.filter(pk=other.project.pk).update(deleted_at=timezone.now())
        assert shown()["id"] == str(task.id)
        error(tell(taskId=str(building.id)), 404, "not_found")

    def test_the_task_that_the_request_names(self, tell, blocks, board, task, lan):
        first, second = blocks(task), blocks(task)
        move(second, board.in_progress, lan, 1)

        assert tell(taskId=str(first.id)).status_code == 201
        assert tell(taskId=str(task.id)).status_code == 201
        assert [len(comments(issue)) for issue in (task, first, second)] == [1, 1, 0]
        error(tell(taskId=str(make_issue(board).id)), 404, "not_found")
        for wrong in ("x", 1, ""):
            error(tell(taskId=wrong), 400, "invalid_request")
