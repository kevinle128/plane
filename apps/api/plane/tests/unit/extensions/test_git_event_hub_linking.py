# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import pytest
from django.utils import timezone

from plane.extensions.merge_requests import branch_key, find_link
from plane.tests.extension_fixtures import make_board, make_issue
from plane.tests.hub_fixtures import REPO, bind_repo

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("branch", "expected"),
    [
        ("fix/NT-42-bonus", ("NT", 42)),
        ("feat/NT-7", ("NT", 7)),
        ("NT-7-short", ("NT", 7)),
        ("feat/AB12-3-y", ("AB12", 3)),
        ("fix/nt-42-bonus", None),
        ("fix/Nt-42-bonus", None),
        ("main", None),
        ("fix/NT-", None),
        ("fix/NT-42x", None),
        ("agent/NT/NT-214-a1b2c3", ("NT", 214)),
        ("agent/NT-5-a1b2c3", ("NT", 5)),
        ("feature/NT-1_fix", ("NT", 1)),
        ("a/b/c/NT-1-deep", None),
        ("", None),
        (None, None),
    ],
)
def test_branch_key(branch, expected):
    assert branch_key(branch) == expected


@pytest.mark.django_db
class TestFindLink:
    def test_a_bound_repo_and_an_existing_task_link(self, workspace, create_user):
        board = make_board(workspace, create_user, "NT")
        issue = make_issue(board)
        bind_repo(board.project)

        project, found = find_link(workspace, "gitlab", REPO, f"fix/NT-{issue.sequence_id}-x")

        assert project.id == board.project.id and found.id == issue.id

    def test_the_repo_name_is_matched_without_case(self, workspace, create_user):
        board = make_board(workspace, create_user, "NT")
        issue = make_issue(board)
        bind_repo(board.project, "VTC/NT/Game")

        _, found = find_link(workspace, "gitlab", "vtc/nt/game", f"fix/NT-{issue.sequence_id}-x")

        assert found is not None

    def test_a_repo_that_the_project_does_not_bind_is_unlinked(self, workspace, create_user):
        board = make_board(workspace, create_user, "NT")
        issue = make_issue(board)
        other = make_board(workspace, create_user, "OT")
        bind_repo(other.project)

        assert find_link(workspace, "gitlab", REPO, f"fix/NT-{issue.sequence_id}-x") == (None, None)

    def test_a_binding_of_another_provider_does_not_count(self, workspace, create_user):
        board = make_board(workspace, create_user, "NT")
        issue = make_issue(board)
        bind_repo(board.project, provider="github")

        assert find_link(workspace, "gitlab", REPO, f"fix/NT-{issue.sequence_id}-x") == (None, None)

    def test_a_deleted_binding_does_not_count(self, workspace, create_user):
        board = make_board(workspace, create_user, "NT")
        issue = make_issue(board)
        binding = bind_repo(board.project)
        binding.deleted_at = timezone.now()
        binding.save()

        assert find_link(workspace, "gitlab", REPO, f"fix/NT-{issue.sequence_id}-x") == (None, None)

    def test_no_key_is_unlinked(self, workspace, create_user):
        board = make_board(workspace, create_user, "NT")
        bind_repo(board.project)

        assert find_link(workspace, "gitlab", REPO, "feature/no-key") == (None, None)
        assert find_link(workspace, "gitlab", REPO, None) == (None, None)

    def test_a_key_of_a_missing_task_is_unlinked(self, workspace, create_user):
        board = make_board(workspace, create_user, "NT")
        bind_repo(board.project)

        assert find_link(workspace, "gitlab", REPO, "fix/NT-999-x") == (None, None)

    def test_a_key_of_a_missing_project_is_unlinked(self, workspace, create_user):
        board = make_board(workspace, create_user, "NT")
        bind_repo(board.project)

        assert find_link(workspace, "gitlab", REPO, "fix/ZZ-1-x") == (None, None)

    def test_a_draft_task_is_unlinked(self, workspace, create_user):
        board = make_board(workspace, create_user, "NT")
        issue = make_issue(board)
        issue.is_draft = True
        issue.save()
        bind_repo(board.project)

        assert find_link(workspace, "gitlab", REPO, f"fix/NT-{issue.sequence_id}-x") == (None, None)
