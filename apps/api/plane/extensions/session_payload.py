# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Validation of the ``session.upserted`` webhook body. Unknown keys are ignored."""

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Optional

EVENT = "session.upserted"
STATES = ("active", "idle", "completed")
MAX_TURNS = 1_000_000


class PayloadError(ValueError):
    """The body breaks a rule of the contract; the message names the field."""


class ForeignTaskError(ValueError):
    """The session belongs to a task that is not a Plane work item; Plane ignores it."""


@dataclass(frozen=True)
class SessionUpdate:
    event_id: str
    team_id: str
    session_id: str
    task_id: uuid.UUID
    task_key: str
    user_email: Optional[str]
    user_name: str
    username: str
    vtc_user_id: str
    harness: str
    repo: str
    purpose: str
    state: str
    started_at: datetime
    updated_at: datetime
    ended_at: Optional[datetime]
    turns: Optional[int]


def _string(data, name, *, minimum=0, maximum, required=True, default=""):
    value = data.get(name)
    if value is None and not required:
        return default
    if not isinstance(value, str) or not (minimum <= len(value) <= maximum):
        raise PayloadError(name)
    return value


def _timestamp(data, name, *, required=True):
    value = data.get(name)
    if value is None and not required:
        return None
    if not isinstance(value, str):
        raise PayloadError(name)
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise PayloadError(name)
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise PayloadError(name)
    return parsed


def parse(payload):
    """Return a :class:`SessionUpdate` or raise :class:`PayloadError`."""
    if not isinstance(payload, dict) or payload.get("event") != EVENT:
        raise PayloadError("event")
    session = payload.get("session")
    if not isinstance(session, dict):
        raise PayloadError("session")
    user = session.get("user")
    if not isinstance(user, dict):
        raise PayloadError("session.user")

    # Agent-Memory sends the sessions of every task of the team; only a work item UUID can be ours.
    try:
        task_id = uuid.UUID(str(session.get("task_id")))
    except ValueError:
        raise ForeignTaskError("session.task_id")

    state = session.get("state")
    if state not in STATES:
        raise PayloadError("session.state")

    turns = session.get("turns")
    if turns is not None and (isinstance(turns, bool) or not isinstance(turns, int) or not 0 <= turns <= MAX_TURNS):
        raise PayloadError("session.turns")

    email = user.get("email")
    if email is not None and (not isinstance(email, str) or len(email) > 255):
        raise PayloadError("session.user.email")

    return SessionUpdate(
        event_id=_string(payload, "event_id", minimum=1, maximum=255),
        team_id=_string(payload, "team_id", minimum=1, maximum=255),
        session_id=_string(session, "session_id", minimum=1, maximum=255),
        task_id=task_id,
        task_key=_string(session, "task_key", maximum=64, required=False),
        user_email=email,
        user_name=_string(user, "name", maximum=255, required=False),
        username=_string(user, "username", maximum=255, required=False),
        vtc_user_id=_string(user, "vtc_user_id", maximum=255, required=False),
        harness=_string(session, "harness", maximum=64, required=False),
        repo=_string(session, "repo", maximum=512, required=False),
        purpose=_string(session, "purpose", maximum=32, required=False) or "implement",
        state=state,
        started_at=_timestamp(session, "started_at"),
        updated_at=_timestamp(session, "updated_at"),
        ended_at=_timestamp(session, "ended_at", required=False),
        turns=turns,
    )
