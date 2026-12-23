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
from urllib.parse import quote, urlsplit

import requests
from mcp.server.mcpserver.exceptions import ToolError

from plane_mcp import config

SIGN_IN_MESSAGE = "Sign in to Plane. Open Settings, Plugins, Plane, then choose Sign in with VTC."
NOT_FOUND_MESSAGE = "Not found, or not visible to you."
RATE_LIMIT_MESSAGE = "Plane rate limit reached; try again later."
UNAVAILABLE_MESSAGE = "Plane is not available. Try again later."

API_PREFIX = "/api/v1/"
MAX_PAGES = 10


class ForbiddenError(ToolError):
    """Plane answered 403: the roles of the caller do not allow the action."""

    def __init__(self, action: str | None = None, project: str | None = None):
        if action:
            where = f" in project {project}" if project else ""
            super().__init__(f"Plane refused: you cannot {action}{where}.")
        else:
            super().__init__("Plane refused this request.")


class NotFoundError(ToolError):
    """Plane answered 404. Plane also answers 404 to a restricted guest on the task of another user."""

    def __init__(self):
        super().__init__(NOT_FOUND_MESSAGE)


class RateLimitError(ToolError):
    """Plane answered 429."""

    def __init__(self, retry_after: int | None = None):
        suffix = f" Retry after {retry_after} seconds." if retry_after is not None else ""
        super().__init__(RATE_LIMIT_MESSAGE + suffix)
        self.retry_after = retry_after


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


def read_signed_object(url: str, limit: int) -> bytes | None:
    """Return the object behind a signed storage link, or None when it has more than limit bytes.

    This does not use a PlaneApi session, so the key of the caller never reaches
    storage. With STORAGE_URL set, the same path and query are read there with the
    public host, which the signature covers. The link is a secret: it is not logged
    and not part of the error.
    """
    headers = {}
    if config.STORAGE_URL:
        signed = urlsplit(url)
        headers["Host"] = signed.netloc
        url = f"{config.STORAGE_URL}{signed.path}?{signed.query}"
    body = bytearray()
    try:
        with requests.get(
            url, headers=headers, stream=True, allow_redirects=False, timeout=config.REQUEST_TIMEOUT_SECONDS
        ) as response:
            if response.status_code != 200:
                raise ToolError(UNAVAILABLE_MESSAGE)
            for chunk in response.iter_content(64 * 1024):
                body += chunk
                if len(body) > limit:
                    return None
    except requests.RequestException:
        raise ToolError(UNAVAILABLE_MESSAGE) from None
    return bytes(body)


class PlaneApi:
    def __init__(self, api_key: str, action: str | None = None, project: str | None = None):
        # The action and project only word the error when Plane answers 403.
        self._action = action
        self._project = project
        self._session = requests.Session()
        # The key lives only in this header; no message or log carries it.
        self._session.headers.update({"X-Api-Key": api_key, "Accept": "application/json"})

    def scope(self, action: str, project: str | None = None) -> "PlaneApi":
        """Name the action and project that a 403 answer refers to. Returns self."""
        self._action = action
        self._project = project
        return self

    def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        return self._request("GET", path, params=params)

    def post(self, path: str, json_body: dict[str, Any], params: dict[str, Any] | None = None) -> Any:
        return self._request("POST", path, params=params, json_body=json_body)

    def patch(self, path: str, json_body: dict[str, Any]) -> Any:
        return self._request("PATCH", path, json_body=json_body)

    def delete(self, path: str) -> Any:
        return self._request("DELETE", path)

    def get_location(self, path: str, params: dict[str, Any] | None = None) -> str:
        """Return the Location header of a redirect answer, without following it.

        The redirect points to storage; the key never goes there. Plane signs a
        MinIO URL for the host and scheme of the request, so send the public ones.
        """
        public = urlsplit(config.PUBLIC_URL)
        headers = None
        if public.netloc and public.scheme:
            headers = {"Host": public.netloc, "X-Forwarded-Proto": public.scheme}
        location = self._request("GET", path, params=params, redirect_ok=True, headers=headers)
        if not isinstance(location, str):
            raise ToolError(UNAVAILABLE_MESSAGE)
        return location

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

    def _request(
        self, method: str, path: str, params=None, json_body=None, redirect_ok: bool = False, headers=None
    ) -> Any:
        if not path.startswith(API_PREFIX):
            raise ValueError("Only /api/v1/ paths are allowed.")
        try:
            response = self._session.request(
                method,
                f"{config.API_URL}{path}",
                params=params,
                json=json_body,
                headers=headers,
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
        if redirect_ok and status in (301, 302, 303, 307, 308) and response.headers.get("Location"):
            return response.headers["Location"]
        if status == 401:
            raise ToolError(SIGN_IN_MESSAGE)
        if status == 403:
            raise ForbiddenError(self._action, self._project)
        if status == 404:
            raise NotFoundError()
        if status == 429:
            raise RateLimitError(_retry_after(response))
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


def _retry_after(response: requests.Response) -> int | None:
    value = response.headers.get("Retry-After", "").strip()
    return int(value) if value.isdigit() else None
