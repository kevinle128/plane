# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from datetime import timedelta

import pytest

from plane.db.models import Issue, ProjectMember, WorkItemAutoStateChange, WorkItemSession, WorkspaceAutomationSetting
from plane.tests.agent_git_fixtures import client_for_user, make_workspace_user
from plane.tests.extension_fixtures import (
    BASE_TIME,
    make_board,
    make_issue,
    post_signed,
    register_extension,
    session_body,
)

pytestmark = [pytest.mark.contract, pytest.mark.django_db]


def timeline_url(issue):
    return f"/api/workspaces/{issue.workspace.slug}/projects/{issue.project_id}/issues/{issue.id}/timeline/"


@pytest.fixture
def board(workspace, create_user):
    return make_board(workspace, create_user)


@pytest.fixture
def issue(board):
    return make_issue(board)


def project_user(workspace, board, role, is_active=True):
    user = make_workspace_user(workspace, role)
    ProjectMember.objects.create(project=board.project, member=user, role=role, is_active=is_active)
    return user


def deliver(api_client, workspace, issue, user, **kwargs):
    register_extension(workspace)
    body = session_body(issue, user={"email": user.email, "name": "Dev One"}, **kwargs)
    assert post_signed(api_client, body).status_code == 200


class TestAccess:
    def test_project_member_reads_the_timeline(self, api_client, workspace, issue, board):
        member = project_user(workspace, board, 15)
        deliver(api_client, workspace, issue, member)

        response = client_for_user(member).get(timeline_url(issue))

        assert response.status_code == 200
        body = response.json()
        assert len(body["sessions"]) == 1 and body["state_changes"] == []
        card = body["sessions"][0]
        assert card["session_id"] == "agent-1" and card["state"] == "active" and card["turns"] == 3
        assert card["harness"] == "Claude Code" and card["repo"] == "plane" and card["purpose"] == "implement"
        assert card["user"]["id"] == str(member.id) and card["user_email"] == member.email

    def test_non_member_is_403(self, workspace, issue):
        outsider = make_workspace_user(workspace, 15)

        assert client_for_user(outsider).get(timeline_url(issue)).status_code == 403

    def test_inactive_project_member_is_403(self, workspace, issue, board):
        inactive = project_user(workspace, board, 15, is_active=False)

        assert client_for_user(inactive).get(timeline_url(issue)).status_code == 403

    def test_guest_who_cannot_see_the_item_is_403(self, workspace, issue, board, create_user):
        guest = project_user(workspace, board, 5)
        board.project.guest_view_all_features = False
        board.project.save()
        Issue.objects.filter(pk=issue.pk).update(created_by=create_user)

        assert client_for_user(guest).get(timeline_url(issue)).status_code == 403

    def test_guest_gets_no_email(self, api_client, workspace, issue, board):
        guest = project_user(workspace, board, 5)
        board.project.guest_view_all_features = True
        board.project.save()
        author = project_user(workspace, board, 15)
        deliver(api_client, workspace, issue, author)

        card = client_for_user(guest).get(timeline_url(issue)).json()["sessions"][0]

        assert card["user_email"] is None and card["user_name"] == "Dev One"

    def test_project_guest_with_a_workspace_member_role_gets_no_email(self, api_client, workspace, issue, board):
        guest = make_workspace_user(workspace, 15)
        ProjectMember.objects.create(project=board.project, member=guest, role=5, is_active=True)
        board.project.guest_view_all_features = True
        board.project.save()
        author = project_user(workspace, board, 15)
        deliver(api_client, workspace, issue, author)

        card = client_for_user(guest).get(timeline_url(issue)).json()["sessions"][0]

        assert card["user_email"] is None

    def test_item_of_another_project_is_not_reachable_through_this_one(self, workspace, issue, board, create_user):
        other = make_board(workspace, create_user, "ZZ")
        foreign = make_issue(other)
        member = project_user(workspace, board, 15)
        url = f"/api/workspaces/{workspace.slug}/projects/{board.project.id}/issues/{foreign.id}/timeline/"

        assert client_for_user(member).get(url).status_code == 404

    def test_anonymous_is_refused(self, api_client, issue):
        assert api_client.get(timeline_url(issue)).status_code in (401, 403)


class TestContent:
    def test_recap_only_rows_are_hidden(self, workspace, issue, board, create_user):
        author = project_user(workspace, board, 15)
        WorkItemSession.objects.create(
            project=board.project, issue=issue, session_id="agent-1", recap="text", recap_at=BASE_TIME, recap_by=author
        )

        body = client_for_user(create_user).get(timeline_url(issue)).json()

        assert body["sessions"] == []

    def test_recap_of_the_session_user_is_returned_with_its_time(
        self, api_client, workspace, issue, board, create_user
    ):
        author = project_user(workspace, board, 15)
        deliver(api_client, workspace, issue, author)
        WorkItemSession.objects.filter(session_id="agent-1").update(
            recap="All done", recap_at=BASE_TIME + timedelta(minutes=3), recap_by=author
        )

        card = client_for_user(create_user).get(timeline_url(issue)).json()["sessions"][0]

        assert card["recap"] == "All done" and card["recap_at"].startswith("2026-12-14T09:03:00")

    def test_recap_written_by_another_user_is_null(self, api_client, workspace, issue, board, create_user):
        author = project_user(workspace, board, 15)
        deliver(api_client, workspace, issue, author)
        WorkItemSession.objects.filter(session_id="agent-1").update(
            recap="not theirs", recap_at=BASE_TIME, recap_by=create_user
        )

        card = client_for_user(create_user).get(timeline_url(issue)).json()["sessions"][0]

        assert card["recap"] is None and card["recap_at"] is None

    def test_sessions_are_ordered_and_state_changes_carry_the_session(
        self, api_client, workspace, issue, board, create_user, mock_celery
    ):
        author = project_user(workspace, board, 15)
        WorkspaceAutomationSetting.objects.create(workspace=workspace, auto_change_task_state=True)
        deliver(api_client, workspace, issue, author, session_id="agent-2", started_at="2026-12-14T11:00:00+00:00")
        body = session_body(issue, session_id="agent-1", user={"email": author.email, "name": "Dev One"})
        assert post_signed(api_client, body).status_code == 200

        payload = client_for_user(create_user).get(timeline_url(issue)).json()

        assert [card["session_id"] for card in payload["sessions"]] == ["agent-1", "agent-2"]
        assert len(payload["state_changes"]) == 1
        change = payload["state_changes"][0]
        assert change["reason"] == "session_started" and change["to_state_name"] == "In Progress"
        assert change["session_id"] == "agent-2"
        assert WorkItemAutoStateChange.objects.count() == 1
