# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""The routes that Layerly calls in the name of a user: projects, tasks and links."""

import json
import threading
import uuid
from urllib.parse import quote

import pytest
from django.core.cache import cache
from django.db import connection
from django.utils import timezone
from rest_framework.test import APIClient

from plane.api.rate_limit import ApiKeyRateThrottle
from plane.bgtasks.issue_activities_task import issue_activity
from plane.db.models import (
    Issue,
    IssueActivity,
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
