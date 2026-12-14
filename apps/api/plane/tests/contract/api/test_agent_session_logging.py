# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import pytest
from rest_framework.test import APIClient

from plane.db.models import ProjectMember
from plane.middleware.logger import BODYLESS_PATH_PATTERNS
from plane.tests.agent_git_fixtures import make_workspace_user
from plane.tests.contract.api.test_agent_session_recap import recap_url, token_client
from plane.tests.extension_fixtures import make_board, make_issue

pytestmark = [pytest.mark.contract, pytest.mark.django_db]

RECAP_TEXT = "recap-text-that-must-not-be-logged"


@pytest.fixture
def logged(mocker):
    return mocker.patch("plane.middleware.logger.process_logs.delay")


@pytest.fixture
def issue_and_author(workspace, create_user):
    board = make_board(workspace, create_user)
    author = make_workspace_user(workspace, 15)
    ProjectMember.objects.create(project=board.project, member=author, role=15, is_active=True)
    return make_issue(board), author


def test_recap_request_and_response_bodies_are_not_logged(workspace, issue_and_author, logged):
    issue, author = issue_and_author
    body = {"work_item_id": str(issue.id), "recap": RECAP_TEXT, "recap_at": "2026-12-14T09:00:00+00:00"}

    response = token_client(author).post(recap_url(workspace), body, format="json")

    assert response.status_code == 200
    logged.assert_called_once()
    log_data = logged.call_args.kwargs["log_data"]
    assert log_data["body"] is None and log_data["response_body"] is None
    assert log_data["response_code"] == 200
    assert RECAP_TEXT not in str(log_data)


def test_failed_recap_does_not_log_the_body_either(workspace, issue_and_author, logged):
    issue, author = issue_and_author
    body = {"work_item_id": "bad", "recap": RECAP_TEXT, "recap_at": "now"}

    token_client(author).post(recap_url(workspace), body, format="json")

    log_data = logged.call_args.kwargs["log_data"]
    assert log_data["body"] is None and RECAP_TEXT not in str(log_data)


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/workspaces/ws/agent-sessions/agent-1/recap/",
        "/api/v1/workspaces/ws/agent-sessions/agent-1/recap",
        "/api/v1/workspaces/ws/agent-sessions/a/b/recap/",
        "//api/v1/workspaces/ws/agent-sessions/agent-1/recap/",
        "/api/workspaces/ws/extensions/agent-memory",
        "/api/workspaces/ws/extensions/agent-memory/teams",
        "//api/workspaces/ws/extensions/agent-memory/teams/",
    ],
)
def test_bodyless_patterns_cover_non_canonical_paths(path):
    assert any(pattern.match(path) for pattern in BODYLESS_PATH_PATTERNS)


def test_signature_header_is_redacted(workspace, issue_and_author, logged):
    _, author = issue_and_author
    client = token_client(author)

    client.post(recap_url(workspace), {}, format="json", HTTP_X_AM_SIGNATURE="sha256=signature-secret-value")

    headers = logged.call_args.kwargs["log_data"]["headers"]
    assert "signature-secret-value" not in headers and "[REDACTED]" in headers


def test_other_routes_still_log_their_bodies(workspace, issue_and_author, logged):
    _, author = issue_and_author

    token_client(author).post(f"/api/v1/workspaces/{workspace.slug}/stickies/", {"name": "note"}, format="json")

    assert logged.call_args.kwargs["log_data"]["body"] is not None


def test_requests_without_an_api_key_are_not_logged(workspace, logged):
    APIClient().post(recap_url(workspace), {}, format="json")

    logged.assert_not_called()


def test_extension_save_and_team_list_bodies_are_not_logged(workspace, create_user, session_client, mocker, logged):
    from plane.tests.extension_fakes import BASE_URL, SYSTEM_ADMIN_KEY, install_fake_agent_memory

    install_fake_agent_memory(mocker)
    base = f"/api/workspaces/{workspace.slug}/extensions/agent-memory/"
    body = {"base_url": BASE_URL, "admin_key": SYSTEM_ADMIN_KEY, "team_id": "team-1"}

    session_client.put(base, body, format="json", HTTP_X_API_KEY="plane_api_sentinel")
    session_client.post(f"{base}teams/", body, format="json", HTTP_X_API_KEY="plane_api_sentinel")

    assert logged.call_count == 2
    for call in logged.call_args_list:
        log_data = call.kwargs["log_data"]
        assert log_data["body"] is None
        assert SYSTEM_ADMIN_KEY not in str(log_data) and "plane_api_sentinel" not in str(log_data)
