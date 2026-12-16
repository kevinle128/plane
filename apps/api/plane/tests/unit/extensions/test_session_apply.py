# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from datetime import timedelta

import pytest
from django.utils import timezone

from plane.db.models import Account, User, WorkItemSession
from plane.extensions import sessions
from plane.extensions.session_payload import parse
from plane.tests.agent_git_fixtures import make_workspace_user
from plane.tests.extension_fixtures import BASE_TIME, make_board, make_issue, session_body

pytestmark = [pytest.mark.unit, pytest.mark.django_db]


@pytest.fixture
def issue(workspace, create_user):
    return make_issue(make_board(workspace, create_user))


def apply(workspace, issue, **kwargs):
    return sessions.apply_webhook(workspace, issue, parse(session_body(issue, **kwargs)))


def test_first_snapshot_is_stored_and_binds(workspace, issue):
    result = apply(workspace, issue, state="active", turns=4)

    assert result.status == "stored" and result.bound_now is True
    row = WorkItemSession.objects.get(workspace=workspace, session_id="agent-1")
    assert row.issue_id == issue.id and row.state == "active" and row.turns == 4
    assert row.first_webhook_at is not None and row.last_event_at == BASE_TIME
    assert row.purpose == "implement" and row.harness == "Claude Code" and row.repo == "plane"


def test_first_snapshot_in_completed_state_still_binds(workspace, issue):
    result = apply(workspace, issue, state="completed", ended_at=(BASE_TIME + timedelta(minutes=5)).isoformat())

    assert result.bound_now is True
    assert result.session.state == "completed" and result.session.ended_at is not None


def test_older_and_equal_updated_at_change_nothing(workspace, issue):
    apply(workspace, issue, minutes=10, turns=9)

    older = apply(workspace, issue, minutes=5, turns=1, state="completed")
    equal = apply(workspace, issue, minutes=10, turns=2, state="idle")

    assert older.status == "stale" and equal.status == "stale"
    row = WorkItemSession.objects.get(workspace=workspace, session_id="agent-1")
    assert row.turns == 9 and row.state == "active"


def test_completed_then_active_reopens_and_is_not_a_new_start(workspace, issue):
    apply(workspace, issue, minutes=1, state="completed", ended_at=(BASE_TIME + timedelta(minutes=1)).isoformat())

    result = apply(workspace, issue, minutes=2, state="active")

    assert result.status == "stored" and result.bound_now is False
    row = WorkItemSession.objects.get(workspace=workspace, session_id="agent-1")
    assert row.state == "active" and row.ended_at is None


def test_turns_follow_the_payload(workspace, issue):
    apply(workspace, issue, minutes=1, turns=10)
    apply(workspace, issue, minutes=2, turns=3)

    assert WorkItemSession.objects.get(workspace=workspace, session_id="agent-1").turns == 3


def test_identity_by_vtc_user_id(workspace, issue, create_user):
    Account.objects.create(user=create_user, provider="vtc", provider_account_id="vtc-9", access_token="x")

    result = apply(workspace, issue, user={"email": "nobody@example.test", "name": "Dev", "vtc_user_id": "vtc-9"})

    assert result.session.user_id == create_user.id
    assert result.session.user_vtc_id == "vtc-9"


def test_identity_by_vtc_user_id_ignores_a_non_member(workspace, issue):
    outsider = User.objects.create(email="outsider@example.test", username="outsider")
    Account.objects.create(user=outsider, provider="vtc", provider_account_id="vtc-7", access_token="x")

    result = apply(workspace, issue, user={"email": outsider.email, "name": "Out", "vtc_user_id": "vtc-7"})

    assert result.session.user is None


def test_identity_by_workspace_member_email(workspace, issue):
    member = make_workspace_user(workspace, 15)

    result = apply(workspace, issue, user={"email": member.email.upper(), "name": "Dev"})

    assert result.session.user_id == member.id


def named_member(workspace, name, is_active=True):
    member = make_workspace_user(workspace, 15, is_active=is_active)
    User.objects.filter(pk=member.pk).update(first_name=name)
    return member


def by_username(workspace, issue, username, email="nobody@example.test"):
    return apply(workspace, issue, user={"email": email, "name": "Dev", "username": username})


def test_identity_by_name_matches_trimmed_and_case_insensitive(workspace, issue):
    member = named_member(workspace, "Intern.Minh")

    result = by_username(workspace, issue, "  intern.minh ")

    assert result.session.user_id == member.id


def test_identity_by_name_without_a_match_is_empty(workspace, issue):
    named_member(workspace, "someone.else")

    assert by_username(workspace, issue, "intern.minh").session.user_id is None


def test_identity_by_name_with_several_matches_is_empty(workspace, issue):
    named_member(workspace, "intern.minh")
    named_member(workspace, "Intern.Minh")

    assert by_username(workspace, issue, "intern.minh").session.user_id is None


def test_identity_by_name_ignores_an_inactive_member(workspace, issue):
    named_member(workspace, "intern.minh", is_active=False)

    assert by_username(workspace, issue, "intern.minh").session.user_id is None


def test_identity_by_name_ignores_a_user_outside_the_workspace(workspace, issue):
    User.objects.create(email="out@example.test", username="out", first_name="intern.minh")

    assert by_username(workspace, issue, "intern.minh").session.user_id is None


def test_email_wins_over_name(workspace, issue):
    by_email = make_workspace_user(workspace, 15)
    named_member(workspace, "intern.minh")

    result = by_username(workspace, issue, "intern.minh", email=by_email.email)

    assert result.session.user_id == by_email.id


def test_vtc_id_wins_over_name(workspace, issue, create_user):
    Account.objects.create(user=create_user, provider="vtc", provider_account_id="vtc-9", access_token="x")
    named_member(workspace, "intern.minh")

    result = apply(
        workspace,
        issue,
        user={"email": "n@example.test", "name": "Dev", "vtc_user_id": "vtc-9", "username": "intern.minh"},
    )

    assert result.session.user_id == create_user.id


def test_identity_ignores_a_non_member_email(workspace, issue):
    result = apply(workspace, issue, user={"email": "stranger@example.test", "name": "Stranger"})

    assert result.session.user is None and result.session.user_name == "Stranger"
    assert result.session.user_email == "stranger@example.test"


def recap_first(workspace, issue, author, when=None):
    sessions.store_recap(workspace, issue, "agent-1", author, "what I did", when or BASE_TIME)


def test_recap_first_then_webhook_from_the_same_user_keeps_the_recap(workspace, issue):
    author = make_workspace_user(workspace, 15)
    recap_first(workspace, issue, author)

    result = apply(workspace, issue, user={"email": author.email, "name": "Dev"})

    assert result.bound_now is True
    assert result.session.recap == "what I did" and result.session.recap_by_id == author.id


def test_recap_first_then_webhook_from_another_user_clears_the_recap(workspace, issue):
    author = make_workspace_user(workspace, 15)
    other = make_workspace_user(workspace, 15)
    recap_first(workspace, issue, author)

    result = apply(workspace, issue, user={"email": other.email, "name": "Other"})

    assert result.session.recap == "" and result.session.recap_at is None and result.session.recap_by is None


def test_recap_first_for_another_task_is_cleared_and_the_row_moves(workspace, issue, create_user):
    author = make_workspace_user(workspace, 15)
    other_issue = make_issue(make_board(workspace, create_user, "ZZ"), name="Other")
    recap_first(workspace, other_issue, author)

    result = apply(workspace, issue, user={"email": author.email, "name": "Dev"})

    row = result.session
    assert row.issue_id == issue.id and row.project_id == issue.project_id
    assert row.recap == "" and row.recap_by is None


def test_bound_session_with_another_task_is_ignored(workspace, issue, create_user):
    apply(workspace, issue)
    other_issue = make_issue(make_board(workspace, create_user, "ZZ"), name="Other")

    result = sessions.apply_webhook(workspace, other_issue, parse(session_body(other_issue, minutes=5)))

    assert result.status == "ignored"
    assert WorkItemSession.objects.get(workspace=workspace, session_id="agent-1").issue_id == issue.id


def test_recap_rules(workspace, issue):
    author = make_workspace_user(workspace, 15)
    other = make_workspace_user(workspace, 15)
    later = BASE_TIME + timedelta(minutes=5)
    assert sessions.store_recap(workspace, issue, "agent-1", author, "newer", later) is True

    assert sessions.store_recap(workspace, issue, "agent-1", author, "older", BASE_TIME) is False
    assert sessions.store_recap(workspace, issue, "agent-1", author, "equal", later) is True
    with pytest.raises(sessions.RecapForbidden):
        sessions.store_recap(workspace, issue, "agent-1", other, "mine", later + timedelta(minutes=1))
    row = WorkItemSession.objects.get(workspace=workspace, session_id="agent-1")
    assert row.recap == "equal"


def test_recap_for_a_bound_session_needs_its_user_and_task(workspace, issue, create_user):
    author = make_workspace_user(workspace, 15)
    apply(workspace, issue, user={"email": author.email, "name": "Dev"})
    other_issue = make_issue(make_board(workspace, create_user, "ZZ"), name="Other")

    with pytest.raises(sessions.RecapConflict):
        sessions.store_recap(workspace, other_issue, "agent-1", author, "text", timezone.now())
    with pytest.raises(sessions.RecapForbidden):
        sessions.store_recap(workspace, issue, "agent-1", create_user, "text", timezone.now())
    assert sessions.store_recap(workspace, issue, "agent-1", author, "text", timezone.now()) is True
