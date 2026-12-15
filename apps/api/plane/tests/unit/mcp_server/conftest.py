# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""A real uvicorn server for the MCP app, on a free port, in a daemon thread.

httpx.ASGITransport does not run the ASGI lifespan, and the SDK app needs its
lifespan to start the session manager, so the tests talk to a running server.
"""

import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from json import dumps
from urllib.parse import urlsplit

import httpx
import pytest
import requests
import uvicorn

from plane_mcp import auth, server

JSON_HEADERS = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
}


@dataclass
class RunningServer:
    base_url: str
    app: auth.ApiKeyGate

    @property
    def mcp_url(self) -> str:
        return f"{self.base_url}/mcp"


@pytest.fixture(scope="session")
def running_server():
    app = server.build_app()
    config = uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning", lifespan="on")
    uvicorn_server = uvicorn.Server(config)
    thread = threading.Thread(target=uvicorn_server.run, daemon=True)
    thread.start()

    deadline = time.monotonic() + 15
    while not uvicorn_server.started:
        if time.monotonic() > deadline or not thread.is_alive():
            raise RuntimeError("MCP test server did not start")
        time.sleep(0.05)

    port = uvicorn_server.servers[0].sockets[0].getsockname()[1]
    yield RunningServer(base_url=f"http://127.0.0.1:{port}", app=app)

    uvicorn_server.should_exit = True
    thread.join(timeout=10)


@pytest.fixture
def valid_keys(monkeypatch, running_server):
    """Make the gate accept these keys without calling Plane; returns the list of checked keys."""
    checked: list[str] = []

    def fake_fetch(api_key: str) -> auth.KeyCheck:
        checked.append(api_key)
        return auth.KeyCheck(200) if api_key.startswith("good-") else auth.KeyCheck(401)

    monkeypatch.setattr(auth, "fetch_key_status", fake_fetch)
    running_server.app._valid.clear()
    yield checked
    running_server.app._valid.clear()


@pytest.fixture
def http():
    with httpx.Client(timeout=15) as client:
        yield client


@pytest.fixture
def plane_http(monkeypatch):
    """Answer the calls of the tools to Plane from a queue, so no Plane is needed.

    ``queue(method, path, body, status=200, headers=None)`` adds one answer; ``calls`` lists
    ``(method, path, params, json)`` of every request that was sent.
    """
    responses = defaultdict(deque)
    calls = []

    def request(session, method, url, *, params, json, **kwargs):
        path = urlsplit(url).path
        calls.append((method, path, dict(params or {}), json))
        assert session.headers["X-Api-Key"] == "good-key"
        assert responses[method, path], f"Unexpected Plane request: {method} {path}"
        status, body, headers = responses[method, path].popleft()
        response = requests.Response()
        response.status_code = status
        response._content = b"" if body is None else dumps(body).encode("utf-8")
        response.headers.update(headers or {})
        return response

    def queue(method, path, body, status=200, headers=None):
        responses[method, path].append((status, body, headers))

    monkeypatch.setattr(requests.Session, "request", request)
    return queue, calls
