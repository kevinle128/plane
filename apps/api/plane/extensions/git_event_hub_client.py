# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Client for the subscription API of Git Event Hub.

All traffic goes through :func:`_send`, which calls the shared transport (the
only call to ``pinned_fetch``). Tests replace :func:`_send` and nothing else.
The admin key travels in ``Authorization: Bearer``. Errors carry a fixed
``code`` that the admin API returns to the browser; the hub's message is never
returned or logged, because it can echo a submitted key or secret.
"""

import json
from urllib.parse import quote, urlsplit

from plane.extensions import transport


class HubError(Exception):
    """A failed hub call. ``code`` is safe to return to the browser."""

    def __init__(self, code, detail=""):
        super().__init__(code)
        self.code = code
        self.detail = detail


def validate_base_url(base_url):
    """Return ``base_url`` without a trailing slash, or raise ``git_event_hub_bad_url``."""
    if not isinstance(base_url, str) or not base_url.strip():
        raise HubError("git_event_hub_bad_url")
    value = base_url.strip()
    try:
        parts = urlsplit(value)
        hostname = parts.hostname
        parts.port  # noqa: B018 - raises ValueError on a bad port
    except ValueError:
        raise HubError("git_event_hub_bad_url")
    if parts.scheme not in ("http", "https") or not hostname:
        raise HubError("git_event_hub_bad_url")
    if parts.username is not None or parts.password is not None or parts.query or parts.fragment:
        raise HubError("git_event_hub_bad_url")
    return value.rstrip("/")


def _send(method, url, headers, body):
    """Send one request and return ``(status, headers, content)``."""
    return transport.send(method, url, headers, body, prefix="git_event_hub", error=HubError)


def _call(method, base_url, path, key, payload=None):
    headers = {"Authorization": f"Bearer {key}"}
    body = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(payload).encode()
    status, _, _ = _send(method, f"{base_url.rstrip('/')}{path}", headers, body)
    return status


def _fail(action, status):
    if status in (401, 403):
        raise HubError("git_event_hub_key_invalid")
    raise HubError("git_event_hub_error", f"{action}: status {status}")


def check_admin(base_url, key):
    """The hub accepts ``key`` as its admin key."""
    status = _call("GET", base_url, "/api/admin/check", key)
    if status != 200:
        _fail("check", status)


def put_subscription(base_url, key, consumer, *, url, secret, kinds, providers):
    """Create or update the subscription of ``consumer`` (an upsert)."""
    payload = {"url": url, "secret": secret, "kinds": list(kinds), "providers": list(providers)}
    status = _call("PUT", base_url, f"/api/subscriptions/{quote(consumer, safe=':')}", key, payload)
    if status not in (200, 201, 204):
        _fail("put", status)


def delete_subscription(base_url, key, consumer):
    """Delete the subscription. A consumer that the hub does not know counts as deleted."""
    status = _call("DELETE", base_url, f"/api/subscriptions/{quote(consumer, safe=':')}", key)
    if status not in (200, 202, 204, 404):
        _fail("delete", status)
