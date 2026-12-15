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


def test_a_newer_finished_pipeline_moves_the_head_and_stores_its_sha(workspace):
    push(workspace, OLD, 1)

    apply(workspace, parse(hub_event("ci.finished", minutes=5, head_sha=NEW)))

    mr = WorkItemMergeRequest.objects.get()
    assert (mr.head_sha, mr.pipeline_sha, mr.pipeline_status) == (NEW, NEW, "passed")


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
