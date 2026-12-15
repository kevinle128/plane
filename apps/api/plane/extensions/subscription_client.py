# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Client for the subscription API that Git Event Hub and OCR share.

Both systems answer the same routes: ``GET /api/admin/check`` and
``PUT``, ``DELETE`` on ``/api/subscriptions/<consumer>``. The admin key travels
in ``Authorization: Bearer``. Errors carry a fixed ``code`` that the admin API
returns to the browser; the remote message is never returned or logged,
because it can echo a submitted key or secret.

A module that owns one remote system builds one :class:`SubscriptionClient`
with its code prefix and error class, and passes ``send``: a function that
looks up the module's own ``_send`` at call time, so tests replace that one
function and nothing else.
"""

import json
from urllib.parse import quote, urlsplit


class SubscriptionClient:
    def __init__(self, prefix, error, send):
        self.prefix = prefix
        self.error = error
        self._send = send

    def validate_base_url(self, base_url):
        """Return ``base_url`` without a trailing slash, or raise ``<prefix>_bad_url``."""
        bad = self.error(f"{self.prefix}_bad_url")
        if not isinstance(base_url, str) or not base_url.strip():
            raise bad
        value = base_url.strip()
        try:
            parts = urlsplit(value)
            hostname = parts.hostname
            parts.port  # noqa: B018 - raises ValueError on a bad port
        except ValueError:
            raise bad
        if parts.scheme not in ("http", "https") or not hostname:
            raise bad
        if parts.username is not None or parts.password is not None or parts.query or parts.fragment:
            raise bad
        return value.rstrip("/")

    def _call(self, method, base_url, path, key, payload=None):
        headers = {"Authorization": f"Bearer {key}"}
        body = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(payload).encode()
        status, _, _ = self._send(method, f"{base_url.rstrip('/')}{path}", headers, body)
        return status

    def _fail(self, action, status):
        if status in (401, 403):
            raise self.error(f"{self.prefix}_key_invalid")
        raise self.error(f"{self.prefix}_error", f"{action}: status {status}")

    def check_admin(self, base_url, key):
        """The remote system accepts ``key`` as its admin key."""
        status = self._call("GET", base_url, "/api/admin/check", key)
        if status != 200:
            self._fail("check", status)

    def put_subscription(self, base_url, key, consumer, *, url, secret, kinds, providers=None):
        """Create or update the subscription of ``consumer`` (an upsert).

        ``providers`` is left out of the body when it is ``None``: OCR has no
        providers and rejects fields it does not know.
        """
        payload = {"url": url, "secret": secret, "kinds": list(kinds)}
        if providers is not None:
            payload["providers"] = list(providers)
        status = self._call("PUT", base_url, f"/api/subscriptions/{quote(consumer, safe=':')}", key, payload)
        if status not in (200, 201, 204):
            self._fail("put", status)

    def delete_subscription(self, base_url, key, consumer):
        """Delete the subscription. A consumer that the remote system does not know counts as deleted."""
        status = self._call("DELETE", base_url, f"/api/subscriptions/{quote(consumer, safe=':')}", key)
        if status not in (200, 202, 204, 404):
            self._fail("delete", status)
