# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import pytest

from plane.db.models import Issue, ProjectMember
from plane.tests.agent_git_fixtures import client_for_user, make_workspace_user
from plane.tests.extension_fixtures import make_board, make_issue
from plane.tests.hub_fixtures import bind_repo, hub_event, post_hub, register_hub

pytestmark = [pytest.mark.contract, pytest.mark.django_db]


def timeline_url(issue):
    return f"/api/workspaces/{issue.workspace.slug}/projects/{issue.project_id}/issues/{issue.id}/timeline/"


@pytest.fixture
def board(workspace, create_user):
    board = make_board(workspace, create_user, "NT")
    bind_repo(board.project)
    register_hub(workspace)
    return board


@pytest.fixture
def issue(board):
    return make_issue(board)


def send(api_client, workspace, issue, kind, number=1, minutes=0, branch=None, **kwargs):
    branch = branch or f"fix/NT-{issue.sequence_id}-x"
    assert (
        post_hub(
            api_client, workspace, hub_event(kind, number=number, branch=branch, minutes=minutes, **kwargs)
        ).status_code
        == 200
    )


def test_returns_the_requests_of_the_task_with_the_shown_events(api_client, workspace, issue, create_user):
    send(api_client, workspace, issue, "opened", minutes=0)
    send(api_client, workspace, issue, "pushed", minutes=1)
    send(api_client, workspace, issue, "ci.finished", minutes=2)
    send(api_client, workspace, issue, "merged", minutes=3)

    body = client_for_user(create_user).get(timeline_url(issue)).json()

    assert len(body["merge_requests"]) == 1
    mr = body["merge_requests"][0]
    assert (mr["provider"], mr["repo"], mr["number"], mr["state"]) == ("gitlab", "vtc/nt/game", 1, "merged")
    assert mr["title"] == "Fix the bonus" and mr["branch"].startswith("fix/NT-") and mr["draft"] is True
    assert mr["pipeline_status"] == "passed" and mr["url"].endswith("/merge_requests/1")
    assert [event["kind"] for event in mr["events"]] == ["opened", "pushed", "ci.finished", "merged"]
    pipeline = mr["events"][2]
    assert pipeline["data"]["status"] == "passed" and pipeline["data"]["runId"] == "8847"
    assert pipeline["data"]["url"].endswith("/pipelines/8847")
    assert mr["events"][1]["data"]["after"].startswith("9be41d2")
    assert mr["events"][3]["actor"] == "kevin"


def test_events_that_the_timeline_does_not_show_are_not_returned(api_client, workspace, issue, create_user):
    send(api_client, workspace, issue, "opened", minutes=0)
    send(api_client, workspace, issue, "comment", minutes=1)
    send(api_client, workspace, issue, "conflict", minutes=2)
    send(api_client, workspace, issue, "review.finished", minutes=3)

    mr = client_for_user(create_user).get(timeline_url(issue)).json()["merge_requests"][0]

    assert [event["kind"] for event in mr["events"]] == ["opened"]
    assert "ocr-review-bot" not in str(mr)


def test_unlinked_requests_and_requests_of_other_tasks_never_appear(api_client, workspace, issue, board, create_user):
    other = make_issue(board)
    send(api_client, workspace, issue, "opened", number=1)
    send(api_client, workspace, other, "opened", number=2)
    send(api_client, workspace, issue, "opened", number=3, branch="feature/no-key")

    body = client_for_user(create_user).get(timeline_url(issue)).json()

    assert [mr["number"] for mr in body["merge_requests"]] == [1]
    assert [mr["number"] for mr in client_for_user(create_user).get(timeline_url(other)).json()["merge_requests"]] == [
        2
    ]


def test_a_task_without_requests_returns_an_empty_list(issue, create_user):
    assert client_for_user(create_user).get(timeline_url(issue)).json()["merge_requests"] == []


def test_requests_are_ordered_by_when_they_were_opened(api_client, workspace, issue, create_user):
    send(api_client, workspace, issue, "opened", number=5, minutes=10)
    send(api_client, workspace, issue, "opened", number=4, minutes=1)

    body = client_for_user(create_user).get(timeline_url(issue)).json()

    assert [mr["number"] for mr in body["merge_requests"]] == [4, 5]


def test_a_failed_then_a_passed_pipeline_run_gives_two_events_and_the_last_result(
    api_client, workspace, issue, create_user
):
    failed = {
        "source": "gitlab-ci",
        "scope": "pipeline",
        "name": "pipeline",
        "status": "failed",
        "url": "https://gitlab.example.test/p/8841",
        "runId": "8841",
        "failedJobs": [],
    }
    send(api_client, workspace, issue, "ci.finished", minutes=1, data=failed)
    send(api_client, workspace, issue, "ci.finished", minutes=2)

    mr = client_for_user(create_user).get(timeline_url(issue)).json()["merge_requests"][0]

    assert [event["data"]["status"] for event in mr["events"]] == ["failed", "passed"]
    assert mr["pipeline_status"] == "passed"


def test_a_guest_who_cannot_see_the_item_is_refused(api_client, workspace, issue, board, create_user):
    send(api_client, workspace, issue, "opened")
    guest = make_workspace_user(workspace, 5)
    ProjectMember.objects.create(project=board.project, member=guest, role=5, is_active=True)
    board.project.guest_view_all_features = False
    board.project.save()
    Issue.objects.filter(pk=issue.pk).update(created_by=create_user)

    assert client_for_user(guest).get(timeline_url(issue)).status_code == 403


def test_a_guest_who_can_see_the_item_reads_the_requests(api_client, workspace, issue, board):
    send(api_client, workspace, issue, "opened")
    guest = make_workspace_user(workspace, 5)
    ProjectMember.objects.create(project=board.project, member=guest, role=5, is_active=True)
    board.project.guest_view_all_features = True
    board.project.save()

    assert len(client_for_user(guest).get(timeline_url(issue)).json()["merge_requests"]) == 1
