# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import threading

import pytest
from django.db import connection

from plane.db.models import Issue, WorkItemAutoStateChange, WorkspaceAutomationSetting
from plane.tests.extension_fixtures import make_board, make_issue
from plane.tests.hub_fixtures import bind_repo, hub_event, post_hub, register_hub

pytestmark = [pytest.mark.contract, pytest.mark.django_db]


@pytest.fixture
def board(workspace, create_user):
    board = make_board(workspace, create_user, "NT")
    bind_repo(board.project)
    return board


@pytest.fixture
def issue(board, workspace):
    register_hub(workspace)
    WorkspaceAutomationSetting.objects.create(workspace=workspace, auto_change_task_state=True)
    return make_issue(board, state=board.in_progress)


def branch_of(issue):
    return f"fix/NT-{issue.sequence_id}-x"


def send(api_client, workspace, issue, kind, number, minutes=0, **kwargs):
    response = post_hub(
        api_client, workspace, hub_event(kind, number=number, branch=branch_of(issue), minutes=minutes, **kwargs)
    )
    assert response.status_code == 200, response.content
    return response


def state_of(issue):
    return Issue.objects.get(pk=issue.pk).state.name


def test_the_last_open_request_merged_moves_the_task_to_done(api_client, workspace, issue, mock_celery):
    send(api_client, workspace, issue, "opened", 1)
    send(api_client, workspace, issue, "opened", 2, minutes=1)
    send(api_client, workspace, issue, "merged", 1, minutes=2)
    assert state_of(issue) == "In Progress"

    send(api_client, workspace, issue, "merged", 2, minutes=3)

    assert state_of(issue) == "Done"
    change = WorkItemAutoStateChange.objects.get()
    assert change.reason == "merge_requests_done" and change.to_state_name == "Done" and change.session_id is None
    assert change.from_state.name == "In Progress" and change.actor.is_bot is True


def test_a_closed_request_counts_as_settled(api_client, workspace, issue, mock_celery):
    send(api_client, workspace, issue, "opened", 1)
    send(api_client, workspace, issue, "opened", 2, minutes=1)
    send(api_client, workspace, issue, "closed", 1, minutes=2)
    send(api_client, workspace, issue, "merged", 2, minutes=3)

    assert state_of(issue) == "Done"


def test_one_request_still_open_leaves_the_task_alone(api_client, workspace, issue, mock_celery):
    send(api_client, workspace, issue, "opened", 1)
    send(api_client, workspace, issue, "opened", 2, minutes=1)
    send(api_client, workspace, issue, "merged", 1, minutes=2)

    assert state_of(issue) == "In Progress" and not WorkItemAutoStateChange.objects.exists()


def test_the_switch_off_changes_nothing(api_client, workspace, issue, mock_celery):
    WorkspaceAutomationSetting.objects.filter(workspace=workspace).update(auto_change_task_state=False)

    send(api_client, workspace, issue, "merged", 1)

    assert state_of(issue) == "In Progress" and not WorkItemAutoStateChange.objects.exists()


def test_a_done_task_is_not_changed_again(api_client, workspace, issue, board, mock_celery):
    Issue.objects.filter(pk=issue.pk).update(state=board.done)

    send(api_client, workspace, issue, "merged", 1)

    assert state_of(issue) == "Done" and not WorkItemAutoStateChange.objects.exists()


def test_a_cancelled_task_is_not_changed(api_client, workspace, issue, board, mock_celery):
    Issue.objects.filter(pk=issue.pk).update(state=board.cancelled)

    send(api_client, workspace, issue, "merged", 1)

    assert state_of(issue) == "Cancelled" and not WorkItemAutoStateChange.objects.exists()


def test_a_new_request_on_a_done_task_leaves_it_done(api_client, workspace, issue, mock_celery):
    send(api_client, workspace, issue, "merged", 1)
    assert state_of(issue) == "Done"

    send(api_client, workspace, issue, "opened", 2, minutes=5)
    send(api_client, workspace, issue, "pushed", 2, minutes=6)

    assert state_of(issue) == "Done" and WorkItemAutoStateChange.objects.count() == 1


def test_only_closed_requests_leave_the_task_alone(api_client, workspace, issue, mock_celery):
    send(api_client, workspace, issue, "opened", 1)
    send(api_client, workspace, issue, "closed", 1, minutes=1)

    assert state_of(issue) == "In Progress" and not WorkItemAutoStateChange.objects.exists()


def test_a_task_without_a_state_moves_to_done(api_client, workspace, issue, mock_celery):
    Issue.objects.filter(pk=issue.pk).update(state=None)

    send(api_client, workspace, issue, "merged", 1)

    assert state_of(issue) == "Done"


def test_a_merged_request_that_links_late_moves_the_task_to_done(api_client, workspace, issue, mock_celery):
    response = post_hub(api_client, workspace, hub_event("merged", number=1, branch=None))
    assert response.status_code == 200, response.content
    assert Issue.objects.get(pk=issue.pk).state.name == "In Progress"

    send(api_client, workspace, issue, "ci.finished", 1, minutes=1)

    assert state_of(issue) == "Done"


def test_a_reopened_request_on_a_done_task_leaves_it_done(api_client, workspace, issue, mock_celery):
    send(api_client, workspace, issue, "opened", 1)
    send(api_client, workspace, issue, "merged", 2)
    send(api_client, workspace, issue, "closed", 1, minutes=1)
    assert state_of(issue) == "Done"
    data = {"title": "t", "url": "https://x/1", "draft": False, "reopened": True}

    send(api_client, workspace, issue, "opened", 1, minutes=2, data=data)

    assert state_of(issue) == "Done"


def test_a_pipeline_after_merged_does_not_change_the_request_or_the_task(api_client, workspace, issue, mock_celery):
    send(api_client, workspace, issue, "merged", 1, minutes=1)
    send(api_client, workspace, issue, "ci.finished", 1, minutes=2)

    assert state_of(issue) == "Done" and WorkItemAutoStateChange.objects.count() == 1


def test_a_repeated_merged_event_makes_one_change(api_client, workspace, issue, mock_celery):
    for _ in range(2):
        send(api_client, workspace, issue, "merged", 1, event_id="gitlab:same:0")

    assert WorkItemAutoStateChange.objects.count() == 1


def test_an_unlinked_request_never_moves_a_task(api_client, workspace, issue, mock_celery):
    response = post_hub(api_client, workspace, hub_event("merged", number=9, branch="feature/no-key"))

    assert response.status_code == 200 and state_of(issue) == "In Progress"


def test_a_project_without_a_completed_state_is_left_alone(api_client, workspace, issue, board, mock_celery):
    board.done.delete()

    send(api_client, workspace, issue, "merged", 1)

    assert state_of(issue) == "In Progress"


@pytest.mark.django_db(transaction=True)
def test_two_requests_merged_at_the_same_time_make_one_change(workspace, create_user, board, mock_celery):
    register_hub(workspace)
    WorkspaceAutomationSetting.objects.create(workspace=workspace, auto_change_task_state=True)
    issue = make_issue(board, state=board.in_progress)
    from rest_framework.test import APIClient

    send(APIClient(), workspace, issue, "opened", 1)
    send(APIClient(), workspace, issue, "opened", 2, minutes=1)
    results = []

    def run(number):
        try:
            results.append(send(APIClient(), workspace, issue, "merged", number, minutes=5).status_code)
        finally:
            connection.close()

    threads = [threading.Thread(target=run, args=(number,)) for number in (1, 2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)

    assert results == [200, 200]
    assert state_of(issue) == "Done" and WorkItemAutoStateChange.objects.count() == 1
