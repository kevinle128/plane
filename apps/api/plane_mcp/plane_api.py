# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Client for the public Plane API, used by the MCP tools.

Every call carries the key of the caller, so Plane applies the permissions of
that user. The upstream host is fixed by configuration, paths are relative, and
redirects are refused, so the key cannot be sent to another host.
"""

import json
import uuid
from typing import Any
from urllib.parse import quote

import requests
from mcp.server.mcpserver.exceptions import ToolError

from plane_mcp import config

SIGN_IN_MESSAGE = "Sign in to Plane. Open Settings, Plugins, Plane, then choose Sign in with VTC."
NO_ACCESS_MESSAGE = "Not found, or you have no access."
RATE_LIMIT_MESSAGE = "Plane rate limit reached; try again in a minute."
UNAVAILABLE_MESSAGE = "Plane is not available. Try again later."

API_PREFIX = "/api/v1/"
MAX_PAGES = 10


class ExistingTaskError(ToolError):
    def __init__(self, task_id: str):
        super().__init__("A task with this external ID already exists.")
        self.task_id = uuid_segment(task_id)


def path_segment(value: str) -> str:
    """Encode a value for use as one URL path segment."""
    return quote(str(value), safe="")


def uuid_segment(value: str) -> str:
    """Return the canonical form of a UUID, or raise a tool error."""
    try:
        return str(uuid.UUID(str(value)))
    except ValueError:
        raise ToolError(f"'{value}' is not a valid id.") from None


class PlaneApi:
    def __init__(self, api_key: str):
        self._session = requests.Session()
        # The key lives only in this header; no message or log carries it.
        self._session.headers.update({"X-Api-Key": api_key, "Accept": "application/json"})

    def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        return self._request("GET", path, params=params)

    def post(self, path: str, json_body: dict[str, Any], params: dict[str, Any] | None = None) -> Any:
        return self._request("POST", path, params=params, json_body=json_body)

    def patch(self, path: str, json_body: dict[str, Any]) -> Any:
        return self._request("PATCH", path, json_body=json_body)

    def get_all(self, path: str, params: dict[str, Any] | None = None) -> list[Any]:
        """Return the results of every page of a paginated list, up to MAX_PAGES pages."""
        query = dict(params or {})
        results: list[Any] = []
        for _ in range(MAX_PAGES):
            page = self.get(path, query)
            results.extend(page.get("results", []))
            if not page.get("next_page_results") or not page.get("next_cursor"):
                break
            query["cursor"] = page["next_cursor"]
        return results

    def _request(self, method: str, path: str, params=None, json_body=None) -> Any:
        if not path.startswith(API_PREFIX):
            raise ValueError("Only /api/v1/ paths are allowed.")
        try:
            response = self._session.request(
                method,
                f"{config.API_URL}{path}",
                params=params,
                json=json_body,
                timeout=config.REQUEST_TIMEOUT_SECONDS,
                allow_redirects=False,
            )
        except requests.RequestException:
            raise ToolError(UNAVAILABLE_MESSAGE) from None

        status = response.status_code
        if 200 <= status < 300:
            if status == 204 or not response.content:
                return None
            try:
                return response.json()
            except ValueError:
                raise ToolError(UNAVAILABLE_MESSAGE) from None
        if status == 401:
            raise ToolError(SIGN_IN_MESSAGE)
        if status in (403, 404):
            raise ToolError(NO_ACCESS_MESSAGE)
        if status == 429:
            raise ToolError(RATE_LIMIT_MESSAGE)
        if status == 400:
            raise ToolError(f"Plane rejected the request: {_error_text(response)}")
        if status == 409 and method == "POST" and path.endswith("/work-items/"):
            try:
                body = response.json()
            except ValueError:
                body = None
            if (
                isinstance(body, dict)
                and body.get("error") == "Issue with the same external id and external source already exists"
                and isinstance(body.get("id"), str)
            ):
                raise ExistingTaskError(body["id"])
        raise ToolError(UNAVAILABLE_MESSAGE)


def _error_text(response: requests.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return "invalid request"
    return json.dumps(body, ensure_ascii=False)[:1000]
