# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import copy
from uuid import uuid4

import pytest

from plane.extensions.session_payload import ForeignTaskError, PayloadError, parse

pytestmark = pytest.mark.unit


def valid():
    return {
        "event": "session.upserted",
        "event_id": "evt-1",
        "team_id": "team-1",
        "extra": "ignored",
        "session": {
            "session_id": "agent-1",
            "task_id": str(uuid4()),
            "task_key": "AM-1",
            "user": {"email": "dev@example.test", "name": "Dev", "vtc_user_id": "vtc-9"},
            "harness": "Claude Code",
            "repo": "plane",
            "purpose": "implement",
            "state": "active",
            "started_at": "2026-12-14T09:00:00+07:00",
            "updated_at": "2026-12-14T09:05:00Z",
            "ended_at": None,
            "turns": 7,
            "unknown": 1,
        },
    }


def broken(mutate):
    body = copy.deepcopy(valid())
    mutate(body)
    return body


def test_valid_body_parses_and_unknown_keys_are_ignored():
    update = parse(valid())

    assert update.event_id == "evt-1" and update.team_id == "team-1"
    assert update.session_id == "agent-1" and update.state == "active"
    assert update.vtc_user_id == "vtc-9" and update.user_email == "dev@example.test"
    assert update.turns == 7 and update.ended_at is None
    assert update.updated_at.utcoffset() is not None


def test_optional_fields_default():
    body = broken(lambda b: [b["session"].pop(k) for k in ("task_key", "purpose", "repo")])
    body["session"]["user"] = {"email": None}

    update = parse(body)

    assert update.purpose == "implement" and update.repo == "" and update.task_key == ""
    assert update.user_email is None and update.user_name == "" and update.vtc_user_id == ""
    assert update.username == ""


def test_username_is_parsed():
    body = valid()
    body["session"]["user"]["username"] = "intern.minh"

    assert parse(body).username == "intern.minh"


@pytest.mark.parametrize(
    "mutate",
    [
        lambda b: b.update(event="session.deleted"),
        lambda b: b.update(event_id=""),
        lambda b: b.update(event_id="x" * 256),
        lambda b: b.update(team_id=5),
        lambda b: b.update(session="nope"),
        lambda b: b["session"].update(session_id=""),
        lambda b: b["session"].update(task_key="k" * 65),
        lambda b: b["session"].update(user="dev"),
        lambda b: b["session"]["user"].update(email="e" * 256),
        lambda b: b["session"]["user"].update(name=5),
        lambda b: b["session"].update(harness="h" * 65),
        lambda b: b["session"].update(repo="r" * 513),
        lambda b: b["session"].update(purpose="p" * 33),
        lambda b: b["session"].update(state="running"),
        lambda b: b["session"].update(started_at="2026-12-14T09:00:00"),
        lambda b: b["session"].update(updated_at="not a time"),
        lambda b: b["session"].pop("updated_at"),
        lambda b: b["session"].update(ended_at="2026-12-14T10:00:00"),
        lambda b: b["session"].update(turns=-1),
        lambda b: b["session"].update(turns=1_000_001),
        lambda b: b["session"].update(turns=True),
        lambda b: b["session"].update(turns="3"),
        lambda b: b["session"]["user"].update(username=5),
        lambda b: b["session"]["user"].update(username="x" * 256),
    ],
)
def test_each_broken_rule_is_refused(mutate):
    with pytest.raises(PayloadError):
        parse(broken(mutate))


def test_task_id_that_is_not_a_uuid_is_a_foreign_task():
    with pytest.raises(ForeignTaskError):
        parse(broken(lambda b: b["session"].update(task_id="tsk_manual_task", task_key=None)))


def test_body_that_is_not_an_object_is_refused():
    with pytest.raises(PayloadError):
        parse([])


@pytest.mark.parametrize("state", ["active", "idle", "completed"])
def test_every_state_is_accepted(state):
    assert parse(broken(lambda b: b["session"].update(state=state))).state == state
