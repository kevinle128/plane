# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Redaction of secrets that travel in a URL query string, for every log line that records a URL.

- ``code``: a device user code, or an OAuth authorization code.
- ``remote``: a git remote URL, which may carry credentials.
- ``next_path``: a return path that can hold a device ``code`` (``/device?code=ABCD-EFGH``).
"""

import logging
import re
from urllib.parse import parse_qsl, urlencode

REDACTED = "[REDACTED]"
SENSITIVE_PARAMS = frozenset({"code", "remote"})
_CODE_IN_PATH = re.compile(r"(code=)[^&#]*", re.IGNORECASE)


def redact_query_string(query_string: str) -> str:
    """Return the query string with secret values replaced; unchanged when it holds none."""
    if not query_string:
        return query_string
    pairs = parse_qsl(query_string, keep_blank_values=True)
    changed = False
    redacted = []
    for key, value in pairs:
        if key in SENSITIVE_PARAMS and value != REDACTED:
            value, changed = REDACTED, True
        elif key == "next_path" and _CODE_IN_PATH.search(value):
            value, changed = _CODE_IN_PATH.sub(rf"\1{REDACTED}", value), True
        redacted.append((key, value))
    return urlencode(redacted, safe="/[]") if changed else query_string


def redact_path(full_path: str) -> str:
    """Redact the query string of a request target such as ``/auth/github/?next_path=...``."""
    path, separator, query = full_path.partition("?")
    if not separator:
        return full_path
    return f"{path}?{redact_query_string(query)}"


class RedactUrlFilter(logging.Filter):
    """Logging filter for access logs that print the request target as a log argument."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(
                redact_path(arg) if isinstance(arg, str) and arg.startswith("/") else arg for arg in record.args
            )
        return True
