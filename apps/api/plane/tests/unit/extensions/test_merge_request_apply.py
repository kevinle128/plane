# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import pytest

from plane.db.models import MergeRequestState, WorkItemMergeRequest, WorkItemMergeRequestEvent
from plane.extensions.git_event_hub_events import PayloadError, UnknownKind, parse
from plane.extensions.merge_requests import apply
from plane.tests.extension_fixtures import make_board, make_issue
from plane.tests.hub_fixtures import bind_repo, hub_event

pytestmark = [pytest.mark.unit, pytest.mark.django_db]


@pytest.fixture
def task(workspace, create_user):
    board = make_board(workspace, create_user, "NT")
    bind_repo(board.project)
    issue = make_issue(board)
    return issue, f"fix/NT-{issue.sequence_id}-x"


def run(workspace, kind, **kwargs):
    return apply(workspace, parse(hub_event(kind, **kwargs)))


class TestParse:
    def test_reads_the_envelope(self):
        event = parse(hub_event("opened", number=9, branch=None, head_sha=None, author=None))

        assert (event.provider, event.repo, event.number, event.kind) == ("gitlab", "vtc/nt/game", 9, "opened")
        assert event.branch is None and event.head_sha is None and event.author is None
        assert event.occurred_at.tzinfo is not None

    @pytest.mark.parametrize(
        "change",
        [
            {"id": ""},
            {"provider": "bitbucket"},
            {"repo": ""},
            {"number": 0},
            {"number": "7"},
            {"occurredAt": "yesterday"},
            {"data": "text"},
            {"v": 2},
        ],
    )
    def test_refuses_a_broken_envelope(self, change):
        with pytest.raises(PayloadError):
            parse(hub_event("opened", **change))

    def test_refuses_a_body_that_is_not_an_object(self):
        with pytest.raises(PayloadError):
            parse([])

    def test_an_unknown_kind_is_reported_apart(self):
        with pytest.raises(UnknownKind):
            parse({**hub_event("opened"), "kind": "deployed"})


class TestLinking:
    def test_a_matching_branch_links_the_task(self, workspace, task):
        issue, branch = task

        result = run(workspace, "opened", branch=branch)

        assert result.merge_request.issue_id == issue.id
        assert result.merge_request.project_id == issue.project_id
        assert result.linked_now is True

    def test_no_key_stores_the_event_without_a_task(self, workspace, task):
        result = run(workspace, "opened", branch="feature/no-key")

        assert result.merge_request.issue_id is None and result.merge_request.project_id is None
        assert WorkItemMergeRequestEvent.objects.filter(merge_request=result.merge_request).count() == 1

    def test_a_late_key_links_a_merge_request_that_had_none(self, workspace, task):
        issue, branch = task
        run(workspace, "pushed", branch=None)

        result = run(workspace, "ci.finished", branch=branch, minutes=1)

        assert result.merge_request.issue_id == issue.id and result.linked_now is True

    def test_a_link_is_kept_when_a_later_event_carries_no_branch(self, workspace, task):
        issue, branch = task
        run(workspace, "opened", branch=branch)

        result = run(workspace, "pushed", branch=None, minutes=1)

        assert result.merge_request.issue_id == issue.id and result.linked_now is False

    def test_a_link_is_kept_when_a_later_event_carries_another_branch(self, workspace, task):
        issue, branch = task
        run(workspace, "opened", branch=branch)

        result = run(workspace, "pushed", branch="fix/NT-999-other", minutes=1)

        assert result.merge_request.issue_id == issue.id


class TestState:
    def test_opened_makes_a_draft_open_request(self, workspace, task):
        _, branch = task

        mr = run(workspace, "opened", branch=branch).merge_request

        assert (mr.state, mr.draft, mr.title, mr.branch) == ("open", True, "Fix the bonus", branch)
        assert mr.url.endswith("/merge_requests/7") and mr.opened_at is not None

    def test_a_first_event_of_any_kind_creates_the_request(self, workspace):
        mr = run(workspace, "pushed", branch=None, head_sha=None).merge_request

        assert mr.state == "open" and mr.branch == "" and mr.number == 7

    def test_pushed_sets_the_head(self, workspace):
        mr = run(workspace, "pushed").merge_request

        assert mr.head_sha.startswith("9be41d2")

    def test_merged(self, workspace, task):
        _, branch = task
        run(workspace, "opened", branch=branch)

        result = run(workspace, "merged", branch=branch, minutes=5)

        assert result.merge_request.state == "merged" and result.merge_request.merged_at is not None
        assert result.settled is True

    def test_closed(self, workspace, task):
        _, branch = task
        run(workspace, "opened", branch=branch)

        result = run(workspace, "closed", branch=branch, minutes=5)

        assert result.merge_request.state == "closed" and result.merge_request.closed_at is not None
        assert result.settled is True

    def test_merged_after_closed_wins(self, workspace):
        run(workspace, "closed", minutes=1)

        mr = run(workspace, "merged", minutes=2).merge_request

        assert mr.state == "merged"

    def test_closed_after_merged_keeps_merged(self, workspace):
        run(workspace, "merged", minutes=1)

        result = run(workspace, "closed", minutes=2)

        assert result.merge_request.state == "merged" and result.settled is False

    def test_a_pipeline_after_merged_keeps_merged_and_records_the_result(self, workspace):
        run(workspace, "merged", minutes=1)

        mr = run(workspace, "ci.finished", minutes=2).merge_request

        assert mr.state == "merged" and mr.pipeline_status == "passed"

    def test_reopened_with_a_newer_time_opens_a_closed_request(self, workspace):
        run(workspace, "closed", minutes=1)
        data = {"title": "Fix the bonus", "url": "https://x/1", "draft": False, "reopened": True}

        mr = run(workspace, "opened", minutes=2, data=data).merge_request

        assert mr.state == "open" and mr.closed_at is None and mr.draft is False

    def test_reopened_with_an_older_time_does_not_open_a_closed_request(self, workspace):
        run(workspace, "closed", minutes=5)
        data = {"title": "Fix the bonus", "url": "https://x/1", "draft": False, "reopened": True}

        mr = run(workspace, "opened", minutes=2, data=data).merge_request

        assert mr.state == "closed"

    def test_reopened_never_opens_a_merged_request(self, workspace):
        run(workspace, "merged", minutes=1)
        data = {"title": "Fix the bonus", "url": "https://x/1", "draft": False, "reopened": True}

        mr = run(workspace, "opened", minutes=2, data=data).merge_request

        assert mr.state == "merged"

    def test_a_late_opened_event_does_not_close_or_open_anything(self, workspace):
        run(workspace, "closed", minutes=5)

        mr = run(workspace, "opened", minutes=1).merge_request

        assert mr.state == "closed"

    def test_long_urls_are_cut_to_the_column_size(self, workspace):
        long_url = "https://gitlab.example.test/" + "x" * 3000
        run(workspace, "opened", data={"title": "t", "url": long_url, "draft": False})
        run(workspace, "ci.finished", minutes=1, data={"scope": "pipeline", "status": "passed", "url": long_url})
        mr = run(workspace, "merged", minutes=2, data={"url": long_url}).merge_request

        mr.refresh_from_db()
        assert len(mr.url) == 2048 and len(mr.pipeline_url) == 2048

    def test_conflict_sets_the_flag(self, workspace):
        mr = run(workspace, "conflict").merge_request

        assert mr.conflict is True and mr.state == "open"

    def test_the_newest_pipeline_run_level_result_wins(self, workspace):
        run(workspace, "ci.finished", minutes=5, data={**_ci("failed"), "runId": "2"})
        mr = run(workspace, "ci.finished", minutes=1, data={**_ci("passed"), "runId": "1"}).merge_request

        assert mr.pipeline_status == "failed"

    def test_a_failed_then_a_passed_run_ends_passed(self, workspace):
        run(workspace, "ci.finished", minutes=1, data=_ci("failed"))
        mr = run(workspace, "ci.finished", minutes=2, data=_ci("passed")).merge_request

        assert mr.pipeline_status == "passed"

    def test_a_job_level_event_is_stored_without_changing_the_result(self, workspace):
        run(workspace, "ci.finished", minutes=1, data=_ci("passed"))
        mr = run(workspace, "ci.finished", minutes=2, data={**_ci("failed"), "scope": "job"}).merge_request

        assert mr.pipeline_status == "passed"
        assert WorkItemMergeRequestEvent.objects.filter(merge_request=mr, kind="ci.finished").count() == 2

    def test_comment_and_review_are_stored_and_change_nothing(self, workspace):
        run(workspace, "opened")
        run(workspace, "comment", minutes=1)
        mr = run(workspace, "review.finished", minutes=2).merge_request

        assert mr.state == MergeRequestState.OPEN
        kinds = set(WorkItemMergeRequestEvent.objects.filter(merge_request=mr).values_list("kind", flat=True))
        assert kinds == {"opened", "comment", "review.finished"}

    def test_requests_of_different_repos_and_numbers_stay_apart(self, workspace):
        run(workspace, "opened", number=1)
        run(workspace, "opened", number=2)
        run(workspace, "opened", number=1, repo="vtc/nt/other")
        run(workspace, "opened", number=1, provider="github", repo="vtc/nt/game")

        assert WorkItemMergeRequest.objects.count() == 4


def _ci(status):
    return {
        "source": "gitlab-ci",
        "scope": "pipeline",
        "name": "pipeline",
        "status": status,
        "url": "https://gitlab.example.test/p/8847",
        "runId": "8847",
        "failedJobs": [],
    }
