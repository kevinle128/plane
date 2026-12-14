# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import pytest
from django.utils import timezone

from plane.db.models import Project, State
from plane.extensions.auto_state import target_state
from plane.tests.extension_fixtures import make_board

pytestmark = [pytest.mark.unit, pytest.mark.django_db]


def test_picks_the_started_state_with_the_lowest_sequence(workspace, create_user):
    board = make_board(workspace, create_user)
    later = State.objects.create(name="In Review", project=board.project, group="started")

    assert target_state(board.project.id).id == board.in_progress.id
    assert later.sequence > board.in_progress.sequence


def test_triage_states_are_excluded(workspace, create_user):
    board = make_board(workspace, create_user)
    board.in_progress.is_triage = True
    board.in_progress.save()
    review = State.objects.create(name="In Review", project=board.project, group="started")

    assert target_state(board.project.id).id == review.id


def test_deleted_states_are_excluded(workspace, create_user):
    board = make_board(workspace, create_user)
    board.in_progress.deleted_at = timezone.now()
    board.in_progress.save()

    assert target_state(board.project.id) is None


def test_no_started_state(workspace, create_user):
    project = Project.objects.create(name="Bare", identifier="BR", workspace=workspace)
    State.objects.create(name="Todo", project=project, group="unstarted", default=True)

    assert target_state(project.id) is None


def test_other_projects_are_not_considered(workspace, create_user):
    first = make_board(workspace, create_user, "AA")
    second = make_board(workspace, create_user, "BB")

    assert target_state(first.project.id).id == first.in_progress.id
    assert target_state(second.project.id).id == second.in_progress.id
