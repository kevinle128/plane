# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""PlaneApi: typed errors, the delete call and the redirect read."""

import json

import pytest
import requests
from mcp.server.mcpserver.exceptions import ToolError

from plane_mcp import config
from plane_mcp.plane_api import (
    SIGN_IN_MESSAGE,
    ForbiddenError,
    NotFoundError,
    PlaneApi,
    RateLimitError,
)

PATH = "/api/v1/workspaces/acme/projects/"


@pytest.fixture
def respond(monkeypatch):
    """Queue one Plane response; returns the list of the requests that were sent."""
    sent = []
    queued = []

    def request(session, method, url, **kwargs):
        sent.append((method, url, kwargs))
        status, body, headers = queued.pop(0)
        response = requests.Response()
        response.status_code = status
        response._content = json.dumps(body).encode("utf-8") if body is not None else b""
        response.headers.update(headers)
        return response

    monkeypatch.setattr(requests.Session, "request", request)
    monkeypatch.setattr(config, "API_URL", "http://plane.test")

    def queue(status, body=None, headers=None):
        queued.append((status, body, headers or {}))

    queue.sent = sent
    return queue


@pytest.mark.unit
class TestTypedErrors:
    def test_403_is_a_forbidden_error_that_names_the_action_and_project(self, respond):
        respond(403, {"error": "no"})
        api = PlaneApi("good-key", action="update tasks", project="PROJ-1")

        with pytest.raises(ForbiddenError) as raised:
            api.get(PATH)

        assert str(raised.value) == "Plane refused: you cannot update tasks in project PROJ-1."

    def test_403_without_an_action_still_says_plane_refused(self, respond):
        respond(403, {"error": "no"})

        with pytest.raises(ForbiddenError) as raised:
            PlaneApi("good-key").get(PATH)

        assert str(raised.value).startswith("Plane refused")

    def test_404_is_a_not_found_error(self, respond):
        respond(404, {"error": "no"})

        with pytest.raises(NotFoundError) as raised:
            PlaneApi("good-key").get(PATH)

        assert str(raised.value) == "Not found, or not visible to you."

    def test_the_typed_errors_are_tool_errors(self):
        assert issubclass(ForbiddenError, ToolError)
        assert issubclass(NotFoundError, ToolError)
        assert issubclass(RateLimitError, ToolError)

    def test_429_carries_the_retry_after_seconds(self, respond):
        respond(429, {"detail": "slow"}, {"Retry-After": "17"})

        with pytest.raises(RateLimitError) as raised:
            PlaneApi("good-key").get(PATH)

        assert str(raised.value) == "Plane rate limit reached; try again later. Retry after 17 seconds."
        assert raised.value.retry_after == 17

    def test_429_without_retry_after_has_no_wait_hint(self, respond):
        respond(429, {"detail": "slow"})

        with pytest.raises(RateLimitError) as raised:
            PlaneApi("good-key").get(PATH)

        assert str(raised.value) == "Plane rate limit reached; try again later."
        assert raised.value.retry_after is None

    def test_401_keeps_the_sign_in_message(self, respond):
        respond(401, {"error": "no"})

        with pytest.raises(ToolError, match=SIGN_IN_MESSAGE):
            PlaneApi("good-key").get(PATH)


@pytest.mark.unit
class TestDelete:
    def test_delete_sends_delete_and_returns_none_on_204(self, respond):
        respond(204)

        assert PlaneApi("good-key").delete(PATH + "x/") is None
        method, url, kwargs = respond.sent[0]
        assert (method, url) == ("DELETE", "http://plane.test" + PATH + "x/")
        assert kwargs["allow_redirects"] is False

    def test_delete_refuses_a_path_outside_the_public_api(self, respond):
        with pytest.raises(ValueError):
            PlaneApi("good-key").delete("/api/other/")


@pytest.mark.unit
class TestRedirectLocation:
    def test_get_location_returns_the_location_header_and_does_not_follow_it(self, respond):
        respond(302, None, {"Location": "https://storage.example.com/file?sig=abc"})

        url = PlaneApi("good-key").get_location(PATH + "a/")

        assert url == "https://storage.example.com/file?sig=abc"
        assert len(respond.sent) == 1
        assert respond.sent[0][2]["allow_redirects"] is False

    def test_get_location_sends_the_public_host_so_storage_urls_are_signed_for_it(self, respond, monkeypatch):
        monkeypatch.setattr(config, "PUBLIC_URL", "https://plane.example.com")
        respond(302, None, {"Location": "https://plane.example.com/uploads/file?sig=abc"})

        PlaneApi("good-key").get_location(PATH + "a/")

        headers = respond.sent[0][2]["headers"]
        assert headers == {"Host": "plane.example.com", "X-Forwarded-Proto": "https"}

    def test_get_location_sends_no_host_without_a_public_url(self, respond, monkeypatch):
        monkeypatch.setattr(config, "PUBLIC_URL", "")
        respond(302, None, {"Location": "https://storage.example.com/file"})

        PlaneApi("good-key").get_location(PATH + "a/")

        assert respond.sent[0][2]["headers"] is None

    def test_get_location_passes_plane_400_text_through(self, respond):
        respond(400, {"error": "The asset is not uploaded.", "status": False})

        with pytest.raises(ToolError, match="The asset is not uploaded"):
            PlaneApi("good-key").get_location(PATH + "a/")

    def test_a_plain_get_does_not_treat_a_redirect_as_data(self, respond):
        respond(302, None, {"Location": "https://storage.example.com/file"})

        with pytest.raises(ToolError):
            PlaneApi("good-key").get(PATH)
