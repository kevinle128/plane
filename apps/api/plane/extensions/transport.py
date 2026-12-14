# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""The one SSRF-safe HTTP call that the extension clients share.

``send`` resolves the host once, validates it against the extension allowlists,
pins the IP, refuses redirects, caps the body and enforces an absolute
deadline. A client passes ``prefix`` (``agent_memory`` or ``git_event_hub``) and
``error``, the exception class of that client; failures raise
``error("<prefix>_unreachable" | "<prefix>_timeout" | "<prefix>_bad_url" | "<prefix>_error", detail)``.
Logs carry method, host, path and status only: headers and bodies hold keys and secrets.
"""

import logging
import socket
import time
from urllib.parse import urlsplit

import requests
import urllib3
from django.conf import settings

from plane.utils.url_security import SocketDeadline, pinned_fetch

CONNECT_TIMEOUT_SECONDS = 5
READ_TIMEOUT_SECONDS = 10
CALL_BUDGET_SECONDS = 30
MAX_RESPONSE_BYTES = 1024 * 1024
_CHUNK_BYTES = 64 * 1024


def _read_capped(response, deadline, prefix, error):
    """Read the body with a size cap, one socket read at a time, until the deadline."""
    raw = response.raw
    chunks = []
    total = 0
    while True:
        remaining = deadline.remaining()
        if remaining <= 0:
            raise error(f"{prefix}_timeout")
        sock = getattr(getattr(raw, "connection", None), "sock", None)
        if sock is not None:
            sock.settimeout(min(READ_TIMEOUT_SECONDS, remaining))
        chunk = raw.read1(_CHUNK_BYTES, decode_content=False)
        if not chunk:
            if deadline.remaining() <= 0:
                raise error(f"{prefix}_timeout")
            return b"".join(chunks)
        total += len(chunk)
        if total > MAX_RESPONSE_BYTES:
            raise error(f"{prefix}_error", "response_too_large")
        chunks.append(chunk)


def send(method, url, headers, body, *, prefix, error):
    """Send one request and return ``(status, headers, content)``. ``body`` is bytes or ``None``."""
    logger = logging.getLogger(f"plane.extensions.{prefix}")
    label = prefix.replace("_", "-")
    parts = urlsplit(url)
    log_url = f"{parts.scheme}://{parts.hostname}{parts.path}"
    started = time.monotonic()
    with SocketDeadline(CALL_BUDGET_SECONDS) as deadline:
        try:
            response = pinned_fetch(
                method,
                url,
                headers={**headers, "Accept-Encoding": "identity"},
                data=body,
                timeout=(CONNECT_TIMEOUT_SECONDS, READ_TIMEOUT_SECONDS),
                stream=True,
                allowed_hosts=settings.EXTENSION_ALLOWED_HOSTS,
                allowed_ips=settings.EXTENSION_ALLOWED_IPS,
                deadline=deadline,
            )
        except ValueError:
            logger.warning("%s request blocked: %s %s", label, method, log_url)
            raise error(f"{prefix}_bad_url")
        except requests.exceptions.RequestException as exc:
            logger.warning("%s request failed: %s %s", label, method, log_url)
            if deadline.expired or isinstance(exc, requests.exceptions.Timeout):
                raise error(f"{prefix}_timeout")
            raise error(f"{prefix}_unreachable")
        try:
            if 300 <= response.status_code < 400:
                logger.warning("%s redirect refused: %s %s", label, method, log_url)
                raise error(f"{prefix}_error", "redirect")
            if (response.headers.get("Content-Encoding") or "identity").strip().lower() != "identity":
                raise error(f"{prefix}_error", "content_encoding")
            content = _read_capped(response, deadline, prefix, error)
            if deadline.expired:
                raise error(f"{prefix}_timeout")
        except (requests.exceptions.Timeout, urllib3.exceptions.TimeoutError, socket.timeout):
            raise error(f"{prefix}_timeout")
        except (requests.exceptions.RequestException, urllib3.exceptions.HTTPError, OSError):
            if deadline.expired:
                raise error(f"{prefix}_timeout")
            raise error(f"{prefix}_unreachable")
        finally:
            response.close()
    logger.info(
        "%s request: %s %s -> %s in %.2fs", label, method, log_url, response.status_code, time.monotonic() - started
    )
    return response.status_code, dict(response.headers), content
