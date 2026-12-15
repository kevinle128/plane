# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import threading
import time

import httpx
import pytest
from mcp.server.mcpserver.exceptions import ToolError

from plane_mcp import auth, config, server

from .rpc import legacy_call


def initialize(http, url, **kw):
    return legacy_call(
        http,
        url,
        "initialize",
        {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "test", "version": "0"}},
        **kw,
    )


@pytest.mark.unit
class TestApiKeyGate:
    def test_missing_key_is_401(self, running_server, valid_keys, http):
        response = initialize(http, running_server.mcp_url, key="")

        assert response.status_code == 401
        assert response.json() == {"error": "missing_api_key"}
        assert valid_keys == []

    def test_bad_key_is_401(self, running_server, valid_keys, http):
        response = initialize(http, running_server.mcp_url, key="bad-key")

        assert response.status_code == 401
        assert response.json() == {"error": "invalid_api_key"}

    def test_good_key_reaches_the_server_and_the_lifespan_ran(self, running_server, valid_keys, http):
        response = initialize(http, running_server.mcp_url)

        assert response.status_code == 200
        assert response.json()["result"]["instructions"].startswith("Plane MCP.")

    def test_a_valid_key_is_checked_once_within_the_ttl(self, running_server, valid_keys, http):
        for _ in range(3):
            assert initialize(http, running_server.mcp_url, key="good-cached").status_code == 200

        assert valid_keys == ["good-cached"]

    def test_an_invalid_key_is_never_cached(self, running_server, valid_keys, http):
        for _ in range(2):
            assert initialize(http, running_server.mcp_url, key="bad-again").status_code == 401

        assert valid_keys == ["bad-again", "bad-again"]

    def test_an_expired_cache_entry_is_checked_again(self, running_server, valid_keys, http, monkeypatch):
        assert initialize(http, running_server.mcp_url, key="good-ttl").status_code == 200
        for digest in list(running_server.app._valid):
            running_server.app._valid[digest] -= auth.VALID_KEY_TTL_SECONDS + 1

        assert initialize(http, running_server.mcp_url, key="good-ttl").status_code == 200

        assert valid_keys == ["good-ttl", "good-ttl"]

    def test_upstream_429_is_passed_on_with_retry_after(self, running_server, valid_keys, http, monkeypatch):
        monkeypatch.setattr(auth, "fetch_key_status", lambda key: auth.KeyCheck(429, "17"))

        response = initialize(http, running_server.mcp_url, key="good-limited")

        assert response.status_code == 429
        assert response.headers["Retry-After"] == "17"

    @pytest.mark.parametrize("upstream", [auth.KeyCheck(0), auth.KeyCheck(302), auth.KeyCheck(500), auth.KeyCheck(403)])
    def test_redirect_or_other_error_from_plane_is_503(self, running_server, valid_keys, http, monkeypatch, upstream):
        monkeypatch.setattr(auth, "fetch_key_status", lambda key: upstream)

        response = initialize(http, running_server.mcp_url, key="good-broken")

        assert response.status_code == 503
        assert response.json() == {"error": "plane_unavailable"}

    def test_cache_never_holds_more_than_its_limit(self):
        gate = auth.ApiKeyGate(app=None, max_entries=3)

        for number in range(10):
            gate._remember(f"digest-{number}")

        assert len(gate._valid) == 3
        assert list(gate._valid) == ["digest-7", "digest-8", "digest-9"]

    def test_default_cache_limit_is_1024(self):
        assert auth.VALID_KEY_CACHE_SIZE == 1024
        assert auth.VALID_KEY_TTL_SECONDS == 60


@pytest.mark.unit
class TestTransportSecurity:
    def test_request_without_origin_passes(self, running_server, valid_keys, http):
        assert initialize(http, running_server.mcp_url).status_code == 200

    def test_foreign_origin_is_refused(self, running_server, valid_keys, http):
        response = initialize(http, running_server.mcp_url, headers={"Origin": "https://evil.example"})

        assert response.status_code == 403

    def test_the_public_origin_is_accepted(self, running_server, valid_keys, http):
        assert config.PUBLIC_URL, "the test environment sets APP_BASE_URL or WEB_URL"

        response = initialize(http, running_server.mcp_url, headers={"Origin": config.PUBLIC_URL})

        assert response.status_code == 200

    def test_foreign_host_is_refused(self, running_server, valid_keys, http):
        response = initialize(http, running_server.mcp_url, headers={"Host": "evil.example"})

        assert response.status_code == 421


class FakeApi:
    """Stands in for PlaneApi: records the key the tool forwards."""

    seen_keys: list[str] = []

    def __init__(self, api_key):
        FakeApi.seen_keys.append(api_key)

    def scope(self, action, project=None):
        return self

    def get(self, path, params=None):
        if path == "/api/v1/users/me/repository-projects/":
            return []
        raise AssertionError(path)


@pytest.mark.unit
def test_the_key_of_the_request_header_reaches_the_tool(running_server, valid_keys, http, monkeypatch):
    FakeApi.seen_keys = []
    monkeypatch.setattr(server, "PlaneApi", FakeApi)

    response = legacy_call(
        http,
        running_server.mcp_url,
        "tools/call",
        {"name": "search_plane_tasks", "arguments": {"remote": "github.com/a/b"}},
        key="good-forwarded",
    )

    assert response.status_code == 200
    assert response.json()["result"]["structuredContent"] == {"projects": [], "tasks": []}
    assert FakeApi.seen_keys == ["good-forwarded"]


@pytest.mark.unit
class TestSingleFlightValidation:
    def test_concurrent_requests_for_one_key_share_one_check(self, running_server, valid_keys, http, monkeypatch):
        calls = []

        def slow_fetch(api_key):
            calls.append(api_key)
            time.sleep(0.5)
            return auth.KeyCheck(200)

        monkeypatch.setattr(auth, "fetch_key_status", slow_fetch)
        statuses = []

        def request():
            with httpx.Client(timeout=15) as client:
                statuses.append(initialize(client, running_server.mcp_url, key="good-parallel").status_code)

        threads = [threading.Thread(target=request) for _ in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        assert statuses == [200] * 6
        assert calls == ["good-parallel"]


@pytest.mark.unit
class TestRemoteCredentialStripping:
    @pytest.mark.parametrize(
        "remote, expected",
        [
            ("https://user:SECRET@github.com/a/b.git", "https://github.com/a/b.git"),
            ("https://token@gitlab.example.com:8443/g/s/r", "https://gitlab.example.com:8443/g/s/r"),
            ("https://github.com/a/b?token=SECRET#x", "https://github.com/a/b"),
            ("git@github.com:a/b.git", "github.com:a/b.git"),
            ("github.com/a/b", "github.com/a/b"),
            ("oauth2:SECRET@gitlab.com/g/r.git", "gitlab.com/g/r.git"),
            ("user:SECRET@github.com:a/b.git", "github.com:a/b.git"),
            ("github.com/a/b?token=SECRET#x", "github.com/a/b"),
            ("alice@example.com:SECRET@github.com/a/b.git", "github.com/a/b.git"),
            ("alice@example.com:SECRET@github.com:a/b.git", "github.com:a/b.git"),
            ("user:p@ss@github.com/a/b.git", "github.com/a/b.git"),
            ("user:SECRET@github.com", "github.com"),
            ("user:SECRET@github.com/a/b?next=https://x", "github.com/a/b"),
            ("//user:SECRET@github.com/a/b.git", "//github.com/a/b.git"),
            ("https://user:p@ss@github.com/a/b.git", "https://github.com/a/b.git"),
        ],
    )
    def test_strip_remote_credentials(self, remote, expected):
        assert server.strip_remote_credentials(remote) == expected

    @pytest.mark.parametrize(
        "remote, expected",
        [
            ("http::https://user:SECRET@github.com/a/b.git", "https://github.com/a/b.git"),
            ("git::https://user:SECRET@github.com/a/b.git", "https://github.com/a/b.git"),
            ("ssh::user:SECRET@github.com:a/b.git", "github.com:a/b.git"),
        ],
    )
    def test_strip_remote_helper_credentials(self, remote, expected):
        assert server.strip_remote_credentials(remote) == expected

    @pytest.mark.parametrize(
        "remote",
        [
            "origin\thttps://user:SECRET@github.com/a/b.git (fetch)",
            "origin https://user:SECRET@github.com/a/b.git",
            "///user:SECRET@github.com/a/b.git",
            "https:///user:SECRET@github.com/a/b.git",
            "https:/user:SECRET@github.com/a/b.git",
            "/user:SECRET@github.com/a/b.git",
        ],
    )
    def test_reject_unparseable_remote(self, remote):
        with pytest.raises(ToolError):
            server.strip_remote_credentials(remote)
