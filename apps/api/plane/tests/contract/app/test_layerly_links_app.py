# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""The Layerly links of a work item as the web app reads them."""

import pytest
from django.utils import timezone

from plane.db.models import Issue, Project, ProjectMember, WorkItemLayerlyLink, Workspace
from plane.extensions import layerly
from plane.tests.agent_git_fixtures import client_for_user, make_workspace_user
from plane.tests.extension_fixtures import make_board, make_issue

pytestmark = [pytest.mark.contract, pytest.mark.django_db]


def links_url(workspace, project, issue):
    return f"/api/workspaces/{workspace.slug}/projects/{project.id}/issues/{issue.id}/layerly-links/"


def add_link(issue, name, kind="scene"):
    return WorkItemLayerlyLink.objects.create(
        issue=issue,
        project=issue.project,
        url=f"https://layerly.example.test/s/{name}",
        name=name,
        kind=kind,
    )


def member(workspace, project, role=15):
    user = make_workspace_user(workspace, role)
    ProjectMember.objects.create(project=project, member=user, role=role, is_active=True)
    return user


def names(api, workspace, project, issue):
    response = api.get(links_url(workspace, project, issue))
    assert response.status_code == 200
    return [link["name"] for link in response.json()]


@pytest.fixture
def board(workspace, create_user):
    return make_board(workspace, create_user, "NT")


@pytest.fixture
def task(board):
    return make_issue(board)


@pytest.mark.parametrize("role", [20, 15, 5])
def test_who_sees_the_task_reads_its_links_oldest_first(workspace, board, task, role):
    Project.objects.filter(pk=board.project.pk).update(guest_view_all_features=True)
    first, second = add_link(task, "first"), add_link(task, "second", kind="psd")
    api = client_for_user(member(workspace, board.project, role))

    response = api.get(links_url(workspace, board.project, task))

    assert response.status_code == 200
    assert response.json() == [
        {"id": str(link.id), "url": link.url, "name": link.name, "kind": link.kind} for link in (first, second)
    ]


def test_a_removed_link_is_not_listed_and_no_link_is_an_empty_list(session_client, workspace, board, task):
    WorkItemLayerlyLink.objects.filter(pk=add_link(task, "gone").pk).update(deleted_at=timezone.now())

    response = session_client.get(links_url(workspace, board.project, task))

    assert response.status_code == 200 and response.json() == []


def test_who_cannot_see_the_task_is_refused(workspace, board, task):
    add_link(task, "first")
    guest = client_for_user(member(workspace, board.project, 5))
    outsider = client_for_user(make_workspace_user(workspace, 15))

    assert guest.get(links_url(workspace, board.project, task)).status_code == 403
    assert outsider.get(links_url(workspace, board.project, task)).status_code == 403


def test_the_ids_of_another_project_or_workspace_reach_nothing(session_client, create_user, workspace, board, task):
    add_link(task, "first")
    second = make_board(workspace, create_user, "SB")
    other = Workspace.objects.create(name="Other", owner=create_user, slug="other")
    foreign = make_issue(make_board(other, create_user, "EL"))
    add_link(foreign, "theirs")

    for response in (
        session_client.get(links_url(workspace, second.project, task)),
        session_client.get(links_url(workspace, board.project, foreign)),
    ):
        assert response.status_code == 404 and response.json() == {"error": "Issue not found"}


def test_the_links_of_an_archived_task_stay(session_client, workspace, board, task):
    add_link(task, "first")
    Issue.objects.filter(pk=task.pk).update(archived_at=timezone.now())

    assert names(session_client, workspace, board.project, task) == ["first"]


def test_the_links_stay_when_the_key_is_turned_off(session_client, create_user, workspace, board, task):
    add_link(task, "first")
    layerly.create_key(workspace, create_user)
    layerly.turn_off(workspace)

    assert names(session_client, workspace, board.project, task) == ["first"]


def test_a_moved_task_shows_its_links_under_its_new_project(session_client, create_user, workspace, task):
    add_link(task, "first")
    target = make_board(workspace, create_user, "MV")
    Issue.objects.filter(pk=task.pk).update(project=target.project, state=target.todo)

    assert names(session_client, workspace, target.project, task) == ["first"]
