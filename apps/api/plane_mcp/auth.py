# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""ASGI gate that checks the API key of every request against Plane.

The gate does not decide what the key may do. It only refuses a request whose
key Plane does not accept, so that an unauthenticated caller cannot reach the
server at all. Each tool then calls Plane with the same key, and Plane applies
the permissions of that user.
"""

import hashlib
import json
import time
from collections import OrderedDict
from dataclasses import dataclass

import anyio
import requests
from starlette.datastructures import Headers

from plane_mcp import config

VALID_KEY_TTL_SECONDS = 60.0
VALID_KEY_CACHE_SIZE = 1024
DEFAULT_RETRY_AFTER = "60"
USERS_ME_PATH = "/api/v1/users/me/"


@dataclass(frozen=True)
class KeyCheck:
    """Outcome of asking Plane about a key: an HTTP status, or 0 when Plane could not be asked."""

    status: int
    retry_after: str | None = None


def fetch_key_status(api_key: str) -> KeyCheck:
    """Ask Plane who owns the key. A blocking call; run it in a worker thread."""
    try:
        response = requests.get(
            f"{config.API_URL}{USERS_ME_PATH}",
            headers={"X-Api-Key": api_key, "Accept": "application/json"},
            timeout=config.REQUEST_TIMEOUT_SECONDS,
            allow_redirects=False,
        )
    except requests.RequestException:
        return KeyCheck(0)
    return KeyCheck(response.status_code, response.headers.get("Retry-After"))


class _Flight:
    def __init__(self):
        self.done = anyio.Event()
        self.check: KeyCheck | None = None


class ApiKeyGate:
    def __init__(self, app, ttl_seconds: float = VALID_KEY_TTL_SECONDS, max_entries: int = VALID_KEY_CACHE_SIZE):
        self.app = app
        self._ttl = ttl_seconds
        self._max_entries = max_entries
        # sha256(key) -> time the key was last seen valid. Only valid keys are cached.
        self._valid: OrderedDict[str, float] = OrderedDict()
        # sha256(key) -> the validation that is running for that key right now.
        self._inflight: dict[str, _Flight] = {}

    async def __call__(self, scope, receive, send):
        # The lifespan scope must reach the SDK app, or its session manager never starts.
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        api_key = Headers(scope=scope).get("x-api-key")
        if not api_key:
            await _respond(send, 401, {"error": "missing_api_key"})
            return

        digest = hashlib.sha256(api_key.encode()).hexdigest()
        if not self._is_cached_valid(digest):
            check = await self._validate(digest, api_key)
            if check.status == 401:
                await _respond(send, 401, {"error": "invalid_api_key"})
                return
            elif check.status == 429:
                await _respond(
                    send,
                    429,
                    {"error": "rate_limited"},
                    extra_headers=[(b"retry-after", (check.retry_after or DEFAULT_RETRY_AFTER).encode())],
                )
                return
            elif check.status != 200:
                await _respond(send, 503, {"error": "plane_unavailable"})
                return

        await self.app(scope, receive, send)

    async def _validate(self, digest: str, api_key: str) -> "KeyCheck":
        """Ask Plane about a key. Concurrent requests for one key share a single call."""
        while True:
            flight = self._inflight.get(digest)
            if flight is None:
                break
            await flight.done.wait()
            if flight.check is not None:
                return flight.check
            # The first caller was cancelled before it had an answer; ask again.

        flight = _Flight()
        self._inflight[digest] = flight
        try:
            flight.check = await anyio.to_thread.run_sync(fetch_key_status, api_key)
            if flight.check.status == 200:
                self._remember(digest)
            return flight.check
        finally:
            del self._inflight[digest]
            flight.done.set()

    def _is_cached_valid(self, digest: str) -> bool:
        seen_at = self._valid.get(digest)
        if seen_at is None:
            return False
        if time.monotonic() - seen_at >= self._ttl:
            del self._valid[digest]
            return False
        return True

    def _remember(self, digest: str) -> None:
        self._valid[digest] = time.monotonic()
        self._valid.move_to_end(digest)
        while len(self._valid) > self._max_entries:
            self._valid.popitem(last=False)


async def _respond(send, status: int, body: dict, extra_headers: list[tuple[bytes, bytes]] | None = None) -> None:
    payload = json.dumps(body).encode()
    headers = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(payload)).encode()),
        (b"cache-control", b"no-store"),
        *(extra_headers or []),
    ]
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": payload})
