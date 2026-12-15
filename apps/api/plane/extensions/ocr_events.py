# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Parse one ``ocr-event v1`` body of OCR into a plain object.

Fields that the contract does not list are ignored. The ``sessionId`` of a
``*.started`` event is an empty string: the CLI gives the id when the step ends.
"""

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone

KINDS = ("review.started", "review.finished", "fix.started", "fix.finished", "chain.finished")
PROVIDERS = ("github", "gitlab")
STEP_STATUSES = ("done", "failed", "timed_out")
RESULTS = ("passed", "needs_person", "failed")
MAX_ID_LENGTH = 255
MAX_REPO_LENGTH = 512
MAX_SESSION_IDS = 100
# Merge request numbers are stored in a ``PositiveIntegerField``.
MAX_NUMBER = 2_147_483_647
EVENT_ID = re.compile(r"^ocr:([A-Za-z0-9]{1,64}):r([0-9]{1,4}):[a-z.]+$")


class PayloadError(Exception):
    """The body is not a valid event."""


class UnknownKind(PayloadError):
    """A kind that a later contract version added; the receiver ignores the event."""


@dataclass(frozen=True)
class OcrEvent:
    event_id: str
    chain_id: str
    provider: str
    repo: str
    number: int
    kind: str
    head_sha: str
    branch: str
    occurred_at: datetime
    round: int
    max_rounds: int
    chain_started_at: datetime
    data: dict
    session_ids: list = field(default_factory=list)


def _text(value, name, *, required=False, limit=MAX_ID_LENGTH):
    if value is None and not required:
        return ""
    if not isinstance(value, str) or (required and not value) or len(value) > limit:
        raise PayloadError(f"{name} is invalid")
    return value


def _count(value, name, *, minimum=0, maximum=10_000):
    if not isinstance(value, int) or isinstance(value, bool) or value < minimum or value > maximum:
        raise PayloadError(f"{name} is invalid")
    return value


def time_of(value, name):
    if not isinstance(value, str):
        raise PayloadError(f"{name} is invalid")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise PayloadError(f"{name} is invalid")
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _session_ids(data):
    """All session ids of the step: ``sessionIds``, or the single ``sessionId`` when the list is missing."""
    listed = data.get("sessionIds")
    if listed is None:
        listed = [data.get("sessionId")] if data.get("sessionId") else []
    if not isinstance(listed, list) or len(listed) > MAX_SESSION_IDS:
        raise PayloadError("sessionIds is invalid")
    return [_text(item, "sessionIds", required=True) for item in listed]


def parse(body):
    if not isinstance(body, dict) or body.get("contract") != "ocr-event v1":
        raise PayloadError("not an ocr-event v1 event")
    kind = body.get("kind")
    provider = body.get("provider")
    data = body.get("data")
    chain = body.get("chain")
    if not isinstance(kind, str) or kind not in KINDS:
        raise UnknownKind(str(kind))
    if provider not in PROVIDERS:
        raise PayloadError("provider is invalid")
    if not isinstance(data, dict) or not isinstance(chain, dict):
        raise PayloadError("data is invalid")
    event_id = _text(body.get("id"), "id", required=True)
    match = EVENT_ID.match(event_id)
    if match is None:
        raise PayloadError("id is invalid")
    return OcrEvent(
        event_id=event_id,
        chain_id=match.group(1),
        provider=provider,
        repo=_text(body.get("repo"), "repo", required=True, limit=MAX_REPO_LENGTH),
        number=_count(body.get("number"), "number", minimum=1, maximum=MAX_NUMBER),
        kind=kind,
        head_sha=_text(body.get("headSha"), "headSha", limit=64),
        branch=_text(body.get("branch"), "branch"),
        occurred_at=time_of(body.get("occurredAt"), "occurredAt"),
        round=_count(chain.get("round"), "round", minimum=1),
        max_rounds=_count(chain.get("maxRounds"), "maxRounds"),
        chain_started_at=time_of(chain.get("startedAt"), "startedAt"),
        data=data,
        session_ids=_session_ids(data) if kind.startswith(("review.", "fix.")) else [],
    )
