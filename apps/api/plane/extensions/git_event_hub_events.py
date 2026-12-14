# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Parse one ``pr-event`` v1 body of Git Event Hub into a plain object.

Fields that the contract does not list are ignored. ``branch``, ``headSha`` and
``author`` can be null: the hub sends null when the forge payload does not carry them.
"""

from dataclasses import dataclass
from datetime import datetime, timezone

KINDS = ("opened", "pushed", "ci.finished", "review.finished", "merged", "closed", "conflict", "comment")
PROVIDERS = ("github", "gitlab")
MAX_ID_LENGTH = 255
MAX_REPO_LENGTH = 512


class PayloadError(Exception):
    """The body is not a valid event."""


class UnknownKind(PayloadError):
    """A kind that a later contract version added; the receiver ignores the event."""


@dataclass(frozen=True)
class HubEvent:
    event_id: str
    provider: str
    repo: str
    number: int
    kind: str
    head_sha: str | None
    branch: str | None
    author: str | None
    occurred_at: datetime
    data: dict


def _text(value, name, *, required=False, limit=MAX_ID_LENGTH):
    if value is None and not required:
        return None
    if not isinstance(value, str) or (required and not value) or len(value) > limit:
        raise PayloadError(f"{name} is invalid")
    return value


def _time(value):
    if not isinstance(value, str):
        raise PayloadError("occurredAt is invalid")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise PayloadError("occurredAt is invalid")
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def parse(body):
    if not isinstance(body, dict) or body.get("v") != 1:
        raise PayloadError("not a v1 event")
    kind = body.get("kind")
    provider = body.get("provider")
    number = body.get("number")
    data = body.get("data")
    if provider not in PROVIDERS:
        raise PayloadError("provider is invalid")
    if not isinstance(number, int) or isinstance(number, bool) or number < 1:
        raise PayloadError("number is invalid")
    if not isinstance(data, dict):
        raise PayloadError("data is invalid")
    event = HubEvent(
        event_id=_text(body.get("id"), "id", required=True),
        provider=provider,
        repo=_text(body.get("repo"), "repo", required=True, limit=MAX_REPO_LENGTH),
        number=number,
        kind=kind if isinstance(kind, str) else "",
        head_sha=_text(body.get("headSha"), "headSha", limit=64),
        branch=_text(body.get("branch"), "branch"),
        author=_text(body.get("author"), "author"),
        occurred_at=_time(body.get("occurredAt")),
        data=data,
    )
    if event.kind not in KINDS:
        raise UnknownKind(event.kind)
    return event
