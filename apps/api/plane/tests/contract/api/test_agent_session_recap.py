# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from datetime import timedelta
from uuid import uuid4

import pytest
from rest_framework.test import APIClient

from plane.db.models import APIToken, Issue, ProjectMember, Workspace, WorkItemSession
from plane.tests.agent_git_fixtures import make_workspace_user
from plane.tests.extension_fixtures import (
    BASE_TIME,
    make_board,
    make_issue,
    post_signed,
    register_extension,
    session_body,
)

pytestmark = [pytest.mark.contract, pytest.mark.django_db]


def token_client(user):
    token = APIToken.objects.create(user=user, label="recap", token=f"plane_api_{uuid4().hex}")
    client = APIClient()
    client.credentials(HTTP_X_API_KEY=token.token)
    return client


def recap_url(workspace, session_id="agent-1"):
    return f"/api/v1/workspaces/{workspace.slug}/agent-sessions/{session_id}/recap/"


def send(
    client, workspace, issue, *, text="Done: wired the login form.", at=BASE_TIME, session_id="agent-1", **overrides
):
    body = {"work_item_id": str(issue.id), "recap": text, "recap_at": at.isoformat()}
    body.update(overrides)
    return client.post(recap_url(workspace, session_id), body, format="json")


@pytest.fixture
def board(workspace, create_user):
    return make_board(workspace, create_user)


@pytest.fixture
def issue(board):
    return make_issue(board)


@pytest.fixture
def author(workspace, board):
    user = make_workspace_user(workspace, 15)
    ProjectMember.objects.create(project=board.project, member=user, role=15, is_active=True)
    return user


def bind_session(api_client, workspace, issue, author):
    register_extension(workspace)
    body = session_body(issue, user={"email": author.email, "name": "Dev"})
    assert post_signed(api_client, body).status_code == 200


class TestRecapValidation:
    @pytest.mark.parametrize(
        "overrides",
        [
            {"work_item_id": "nope"},
            {"recap": ""},
            {"recap": 5},
            {"recap": "x" * 20_001},
            {"recap_at": "2026-12-14T09:00:00"},
            {"recap_at": "yesterday"},
            {"recap_at": None},
        ],
    )
    def test_invalid_body_is_400(self, workspace, issue, author, overrides):
        assert send(token_client(author), workspace, issue, **overrides).status_code == 400

    def test_max_length_recap_is_accepted(self, workspace, issue, author):
        assert send(token_client(author), workspace, issue, text="x" * 20_000).status_code == 200

    def test_work_item_of_another_workspace_is_404(self, workspace, create_user, author):
        other = Workspace.objects.create(name="Other", slug="other-ws", owner=create_user)
        foreign = make_issue(make_board(other, create_user, "OT"))

        assert send(token_client(author), workspace, foreign).status_code == 404

    def test_draft_and_deleted_work_items_are_404(self, workspace, issue, author):
        Issue.objects.filter(pk=issue.pk).update(is_draft=True)
        assert send(token_client(author), workspace, issue).status_code == 404
        Issue.objects.filter(pk=issue.pk).update(is_draft=False, deleted_at=BASE_TIME)
        assert send(token_client(author), workspace, issue).status_code == 404

    def test_caller_outside_the_project_is_403(self, workspace, issue):
        outsider = make_workspace_user(workspace, 15)

        assert send(token_client(outsider), workspace, issue).status_code == 403

    def test_inactive_project_member_is_403(self, workspace, issue, board):
        user = make_workspace_user(workspace, 15)
        ProjectMember.objects.create(project=board.project, member=user, role=15, is_active=False)

        assert send(token_client(user), workspace, issue).status_code == 403

    def test_guest_who_cannot_see_the_item_is_403(self, workspace, board, create_user):
        guest = make_workspace_user(workspace, 5)
        ProjectMember.objects.create(project=board.project, member=guest, role=5, is_active=True)
        board.project.guest_view_all_features = False
        board.project.save()
        hidden = make_issue(board)
        Issue.objects.filter(pk=hidden.pk).update(created_by=create_user)

        assert send(token_client(guest), workspace, hidden).status_code == 403

    def test_missing_api_key_is_401(self, workspace, issue):
        assert APIClient().post(recap_url(workspace), {}, format="json").status_code in (401, 403)


class TestRecapStorage:
    def test_recap_before_any_webhook_is_stored_and_hidden_until_then(self, workspace, issue, author):
        response = send(token_client(author), workspace, issue)

        assert response.status_code == 200 and response.json() == {"stored": True}
        row = WorkItemSession.objects.get(workspace=workspace, session_id="agent-1")
        assert row.recap_by_id == author.id and row.first_webhook_at is None and row.state is None

    def test_recap_after_the_webhook_from_the_session_user(self, api_client, workspace, issue, author):
        bind_session(api_client, workspace, issue, author)

        response = send(token_client(author), workspace, issue)

        assert response.json() == {"stored": True}
        assert WorkItemSession.objects.get().recap == "Done: wired the login form."

    def test_older_recap_at_keeps_the_stored_one(self, workspace, issue, author):
        client = token_client(author)
        send(client, workspace, issue, text="newer", at=BASE_TIME + timedelta(minutes=5))

        response = send(client, workspace, issue, text="older", at=BASE_TIME)

        assert response.status_code == 200 and response.json() == {"stored": False}
        assert WorkItemSession.objects.get().recap == "newer"

    def test_equal_recap_at_stores(self, workspace, issue, author):
        client = token_client(author)
        send(client, workspace, issue, text="first")

        response = send(client, workspace, issue, text="second")

        assert response.json() == {"stored": True}
        assert WorkItemSession.objects.get().recap == "second"

    def test_second_member_cannot_write_a_recap_first_row(self, workspace, issue, board, author):
        send(token_client(author), workspace, issue)
        other = make_workspace_user(workspace, 15)
        ProjectMember.objects.create(project=board.project, member=other, role=15, is_active=True)

        response = send(token_client(other), workspace, issue, text="hijack", at=BASE_TIME + timedelta(hours=1))

        assert response.status_code == 403
        assert WorkItemSession.objects.get().recap == "Done: wired the login form."

    def test_other_member_cannot_write_a_bound_session(self, api_client, workspace, issue, board, author):
        bind_session(api_client, workspace, issue, author)
        other = make_workspace_user(workspace, 15)
        ProjectMember.objects.create(project=board.project, member=other, role=15, is_active=True)

        assert send(token_client(other), workspace, issue).status_code == 403

    def test_session_bound_to_another_work_item_is_409(self, api_client, workspace, issue, board, author):
        bind_session(api_client, workspace, issue, author)
        second = make_issue(board, name="Second")

        response = send(token_client(author), workspace, second)

        assert response.status_code == 409
        assert response.json() == {"error": "session_on_other_work_item"}

    def test_recap_only_row_follows_the_pane_to_another_task(self, workspace, issue, board, author):
        client = token_client(author)
        send(client, workspace, issue, text="first task")
        second = make_issue(board, name="Second")

        response = send(client, workspace, second, text="second task", at=BASE_TIME + timedelta(minutes=5))

        assert response.json() == {"stored": True}
        row = WorkItemSession.objects.get()
        assert row.issue_id == second.id and row.recap == "second task"

    def test_older_retry_for_the_first_task_does_not_move_the_row_back(
        self, api_client, workspace, issue, board, author
    ):
        client = token_client(author)
        second = make_issue(board, name="Second")
        send(client, workspace, second, text="newer for B", at=BASE_TIME + timedelta(minutes=5))

        response = send(client, workspace, issue, text="older for A", at=BASE_TIME)

        assert response.json() == {"stored": False}
        row = WorkItemSession.objects.get()
        assert row.issue_id == second.id and row.recap == "newer for B"
        register_extension(workspace)
        body = session_body(second, user={"email": author.email, "name": "Dev"})
        assert post_signed(api_client, body).status_code == 200
        row.refresh_from_db()
        assert row.issue_id == second.id and row.recap == "newer for B" and row.recap_by_id == author.id
