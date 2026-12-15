# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import pytest

from plane.db.models import WorkItemMergeRequest
from plane.extensions.git_event_hub_events import parse
from plane.extensions.merge_requests import apply, is_validated
from plane.tests.hub_fixtures import hub_event

pytestmark = [pytest.mark.unit, pytest.mark.django_db]

OLD, NEW = "a" * 40, "b" * 40


def push(workspace, sha, minutes):
    return apply(workspace, parse(hub_event("pushed", minutes=minutes, head_sha=sha, data={"after": sha, "url": "u"})))


def test_a_pushed_event_older_than_the_head_does_not_move_it(workspace):
    push(workspace, NEW, 5)
    push(workspace, OLD, 1)

    assert WorkItemMergeRequest.objects.get().head_sha == NEW


def test_a_newer_pushed_event_moves_the_head(workspace):
    push(workspace, OLD, 1)
    push(workspace, NEW, 5)

    assert WorkItemMergeRequest.objects.get().head_sha == NEW


def test_a_pipeline_that_finishes_after_a_push_does_not_take_the_head_back(workspace):
    push(workspace, NEW, 1)

    apply(workspace, parse(hub_event("ci.finished", minutes=5, head_sha=OLD)))

    mr = WorkItemMergeRequest.objects.get()
    assert (mr.head_sha, mr.pipeline_sha, mr.pipeline_status) == (NEW, OLD, "passed")
    assert is_validated(mr) is False


def test_a_finished_pipeline_gives_the_head_when_no_push_did_and_a_push_still_wins(workspace):
    apply(workspace, parse(hub_event("ci.finished", minutes=5, head_sha=OLD)))
    assert WorkItemMergeRequest.objects.get().head_sha == OLD

    push(workspace, NEW, 1)

    assert WorkItemMergeRequest.objects.get().head_sha == NEW


def test_an_opened_event_sets_the_time_of_the_head(workspace):
    apply(workspace, parse(hub_event("opened", minutes=5, head_sha=NEW)))
    push(workspace, OLD, 1)

    assert WorkItemMergeRequest.objects.get().head_sha == NEW


def test_a_reopen_with_a_new_head_moves_it(workspace):
    apply(workspace, parse(hub_event("opened", minutes=0, head_sha=OLD)))
    apply(workspace, parse(hub_event("opened", minutes=9, head_sha=NEW, data={"reopened": True})))

    assert WorkItemMergeRequest.objects.get().head_sha == NEW


def test_an_older_pipeline_does_not_replace_a_newer_one(workspace):
    apply(workspace, parse(hub_event("ci.finished", minutes=5, head_sha=NEW)))
    apply(
        workspace,
        parse(hub_event("ci.finished", minutes=1, head_sha=OLD, data={"scope": "pipeline", "status": "failed"})),
    )

    mr = WorkItemMergeRequest.objects.get()
    assert (mr.pipeline_sha, mr.pipeline_status) == (NEW, "passed")


def test_validated_needs_a_head(workspace):
    apply(workspace, parse(hub_event("opened", head_sha=None)))

    assert is_validated(WorkItemMergeRequest.objects.get()) is False
