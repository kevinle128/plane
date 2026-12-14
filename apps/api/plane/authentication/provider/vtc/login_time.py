# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Parser of the `requestLoginDateTime` field of a VTC SSO ticket.

The SSO servers run in Vietnam, so a time without a zone is read as UTC+7 unless the caller
passes another offset. An ambiguous value gives several candidates; an impossible value gives none.
"""

import re
from datetime import datetime, timedelta, timezone

from plane.authentication.provider.vtc.js_text import JS_WHITESPACE_CLASS, js_trim

DEFAULT_UTC_OFFSET_MINUTES = 420

_WS = f"[{JS_WHITESPACE_CLASS}]"
_FLAGS = re.IGNORECASE | re.ASCII
ISO_FORM = re.compile(
    r"([0-9]{4})-([0-9]{2})-([0-9]{2})[T ]([0-9]{2}):([0-9]{2})(?::([0-9]{2})(?:\.([0-9]{1,9}))?)?"
    + _WS
    + r"*(Z|[+-][0-9]{2}(?::?[0-9]{2})?)?",
    _FLAGS,
)
SLASH_FORM = re.compile(
    r"([0-9]{1,2})/([0-9]{1,2})/([0-9]{4})[ T]([0-9]{1,2}):([0-9]{2})(?::([0-9]{2}))?(?:" + _WS + r"*(AM|PM))?",
    _FLAGS,
)
OFFSET_FORM = re.compile(r"([+-])([0-9]{2}):?([0-9]{2})?", re.ASCII)
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def _to_instant(year, month, day, hour, minute, second, millis, offset_minutes):
    """None for an impossible calendar value, so garbage never turns into a nearby valid instant."""
    try:
        local = datetime(year, month, day, hour, minute, second, millis * 1000, tzinfo=timezone.utc)
        return local - timedelta(minutes=offset_minutes)
    except (ValueError, OverflowError):
        return None


def _parse_offset(zone, default_offset):
    if zone is None:
        return default_offset
    if zone.upper() == "Z":
        return 0
    match = OFFSET_FORM.fullmatch(zone)
    if not match:
        return None
    hours = int(match.group(2))
    minutes = int(match.group(3) or "0")
    if hours > 14 or minutes > 59:
        return None
    return (-1 if match.group(1) == "-" else 1) * (hours * 60 + minutes)


def _parse_iso(raw, default_offset):
    match = ISO_FORM.fullmatch(raw)
    if not match:
        return []
    offset = _parse_offset(match.group(8), default_offset)
    if offset is None:
        return []
    millis = int((match.group(7) or "")[:3].ljust(3, "0"))
    instant = _to_instant(
        int(match.group(1)),
        int(match.group(2)),
        int(match.group(3)),
        int(match.group(4)),
        int(match.group(5)),
        int(match.group(6) or "0"),
        millis,
        offset,
    )
    return [instant] if instant else []


def _parse_slash(raw, default_offset):
    match = SLASH_FORM.fullmatch(raw)
    if not match:
        return []
    first = int(match.group(1))
    second = int(match.group(2))
    year = int(match.group(3))
    hour = int(match.group(4))
    meridiem = match.group(7).upper() if match.group(7) else None
    if meridiem:
        if hour < 1 or hour > 12:
            return []
        hour = (hour % 12) + (12 if meridiem == "PM" else 0)

    def at(month, day):
        return _to_instant(year, month, day, hour, int(match.group(5)), int(match.group(6) or "0"), 0, default_offset)

    # A time with AM/PM is the .NET en-US form: month first. Without it the order is read from the values.
    if meridiem:
        readings = [(first, second)]
    elif first > 12:
        readings = [(second, first)]
    elif second > 12 or first == second:
        readings = [(first, second)]
    else:
        readings = [(first, second), (second, first)]
    instants = [at(month, day) for month, day in readings]
    return [instant for instant in instants if instant is not None]


def _parse_epoch(raw):
    if re.fullmatch(r"[0-9]{10}", raw):
        return [_EPOCH + timedelta(seconds=int(raw))]
    if re.fullmatch(r"[0-9]{13}", raw):
        return [_EPOCH + timedelta(milliseconds=int(raw))]
    return []


def parse_login_time(text: str, utc_offset_minutes: int = DEFAULT_UTC_OFFSET_MINUTES) -> list:
    """All plausible instants (UTC, aware) for the value; empty when it matches no known form."""
    raw = js_trim(text)
    if not raw:
        return []
    return [
        *_parse_iso(raw, utc_offset_minutes),
        *_parse_slash(raw, utc_offset_minutes),
        *_parse_epoch(raw),
    ]


def latest_instant(candidates):
    """The latest reading of an ambiguous value, or None when there is no reading."""
    return max(candidates, default=None)


def describe_shape(text: str) -> str:
    """Shape for logs: digits become "d", letters "a", other characters are kept. Never the value."""
    return re.sub(r"[0-9A-Za-z]", lambda m: "d" if m.group(0).isdigit() else "a", text)
