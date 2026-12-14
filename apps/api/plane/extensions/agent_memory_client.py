# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Client for the Agent-Memory Panel (``/api/v1/meta/<action>``).

All traffic goes through :func:`_send`, the only call to ``pinned_fetch``: it
resolves the host once, validates it against the extension allowlists, pins the
IP, refuses redirects, caps the body and enforces an absolute deadline. Tests
replace :func:`_send` and nothing else, so real Panel responses can be fed
through the decoding layers.

Errors carry a fixed ``code`` that the admin API returns to the browser. The
Panel message is logged, never returned. Logs carry method, host, path and
status only: headers and bodies hold the admin key and the webhook secret.
"""

# Python imports
import json
import logging
import socket
import time
from urllib.parse import urlsplit

# Third party imports
import requests
import urllib3
from django.conf import settings

# Module imports
from plane.utils.url_security import SocketDeadline, pinned_fetch

logger = logging.getLogger("plane.extensions.agent_memory")

CONNECT_TIMEOUT_SECONDS = 5
READ_TIMEOUT_SECONDS = 10
CALL_BUDGET_SECONDS = 30
MAX_RESPONSE_BYTES = 1024 * 1024
_CHUNK_BYTES = 64 * 1024
TEAM_PAGE_SIZE = 100
TEAM_MAX_PAGES = 20

USER_KEY_HEADER = "x-tdai-user-key"
SERVICE_ID_HEADER = "x-tdai-service-id"


class AgentMemoryError(Exception):
    """A failed Agent-Memory call. ``code`` is safe to return to the browser."""

    def __init__(self, code, detail=""):
        super().__init__(code)
        self.code = code
        self.detail = detail


def validate_base_url(base_url):
    """Return ``base_url`` without a trailing slash, or raise ``agent_memory_bad_url``."""
    if not isinstance(base_url, str) or not base_url.strip():
        raise AgentMemoryError("agent_memory_bad_url")
    value = base_url.strip()
    try:
        parts = urlsplit(value)
        hostname = parts.hostname
        parts.port  # noqa: B018 - raises ValueError on a bad port
    except ValueError:
        raise AgentMemoryError("agent_memory_bad_url")
    if parts.scheme not in ("http", "https") or not hostname:
        raise AgentMemoryError("agent_memory_bad_url")
    if parts.username is not None or parts.password is not None or parts.query or parts.fragment:
        raise AgentMemoryError("agent_memory_bad_url")
    return value.rstrip("/")


def _read_capped(response, deadline):
    """Read the body with a size cap, one socket read at a time, until the deadline."""
    raw = response.raw
    chunks = []
    total = 0
    while True:
        remaining = deadline.remaining()
        if remaining <= 0:
            raise AgentMemoryError("agent_memory_timeout")
        sock = getattr(getattr(raw, "connection", None), "sock", None)
        if sock is not None:
            sock.settimeout(min(READ_TIMEOUT_SECONDS, remaining))
        chunk = raw.read1(_CHUNK_BYTES, decode_content=False)
        if not chunk:
            if deadline.remaining() <= 0:
                raise AgentMemoryError("agent_memory_timeout")
            return b"".join(chunks)
        total += len(chunk)
        if total > MAX_RESPONSE_BYTES:
            raise AgentMemoryError("agent_memory_error", "response_too_large")
        chunks.append(chunk)


def _send(method, url, headers, body):
    """Send one request and return ``(status, headers, content)``.

    ``body`` is bytes or ``None``. Network failures raise
    :class:`AgentMemoryError` with ``agent_memory_unreachable``,
    ``agent_memory_timeout`` or ``agent_memory_bad_url``.
    """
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
            logger.warning("agent-memory request blocked: %s %s", method, log_url)
            raise AgentMemoryError("agent_memory_bad_url")
        except requests.exceptions.RequestException as error:
            logger.warning("agent-memory request failed: %s %s", method, log_url)
            if deadline.expired or isinstance(error, requests.exceptions.Timeout):
                raise AgentMemoryError("agent_memory_timeout")
            raise AgentMemoryError("agent_memory_unreachable")
        try:
            if 300 <= response.status_code < 400:
                logger.warning("agent-memory redirect refused: %s %s", method, log_url)
                raise AgentMemoryError("agent_memory_error", "redirect")
            if (response.headers.get("Content-Encoding") or "identity").strip().lower() != "identity":
                raise AgentMemoryError("agent_memory_error", "content_encoding")
            content = _read_capped(response, deadline)
            if deadline.expired:
                raise AgentMemoryError("agent_memory_timeout")
        except (requests.exceptions.Timeout, urllib3.exceptions.TimeoutError, socket.timeout):
            raise AgentMemoryError("agent_memory_timeout")
        except (requests.exceptions.RequestException, urllib3.exceptions.HTTPError, OSError):
            if deadline.expired:
                raise AgentMemoryError("agent_memory_timeout")
            raise AgentMemoryError("agent_memory_unreachable")
        finally:
            response.close()
    logger.info(
        "agent-memory request: %s %s -> %s in %.2fs", method, log_url, response.status_code, time.monotonic() - started
    )
    return response.status_code, dict(response.headers), content


def _json_object(content):
    try:
        body = json.loads(content.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    return body if isinstance(body, dict) else None


def _decode_instances(status, content):
    """``GET /api/v1/meta/instances`` -> the id of the only instance."""
    body = _json_object(content)
    instances = body.get("instances") if body else None
    if status != 200 or not isinstance(instances, list):
        raise AgentMemoryError("agent_memory_error", f"instances status {status}")
    ids = [
        item["instance_id"]
        for item in instances
        if isinstance(item, dict) and isinstance(item.get("instance_id"), str) and item["instance_id"]
    ]
    if len(ids) > 1:
        raise AgentMemoryError("agent_memory_instance_ambiguous")
    if not ids:
        raise AgentMemoryError("agent_memory_error", "no instance")
    return ids[0]


def _decode_envelope(status, content, *, action):
    """Decode the Panel envelope ``{code, message, request_id, data}`` and return ``data``.

    ``webhook_not_found`` is raised with that exact code; ``webhook/delete``
    treats it as success.
    """
    body = _json_object(content)
    if body is None or "code" not in body:
        raise AgentMemoryError("agent_memory_error", f"{action}: not an envelope (status {status})")
    if body.get("code") == 0 and status == 200:
        return body.get("data")
    text = str(body.get("message") or body.get("error") or "")
    if status in (401, 403):
        raise AgentMemoryError("agent_memory_not_system_admin", text)
    if status == 409 and "team_mapped_to_other_workspace" in text:
        raise AgentMemoryError("agent_memory_team_in_use", text)
    if status == 404 and "team_not_found" in text:
        raise AgentMemoryError("agent_memory_team_not_found", text)
    if status == 404 and "webhook_not_found" in text:
        raise AgentMemoryError("webhook_not_found", text)
    raise AgentMemoryError("agent_memory_error", f"{action}: status {status} {text}"[:300])


def _panel_url(base_url, action):
    return f"{base_url.rstrip('/')}/api/v1/meta/{action}"


def _call(base_url, instance, key, action, payload):
    headers = {
        "Content-Type": "application/json",
        USER_KEY_HEADER: key,
        SERVICE_ID_HEADER: instance,
    }
    status, _, content = _send("POST", _panel_url(base_url, action), headers, json.dumps(payload).encode())
    return _decode_envelope(status, content, action=action)


def resolve_instance(base_url):
    """Return the id of the only Agent-Memory instance behind the Panel."""
    status, _, content = _send("GET", _panel_url(base_url, "instances"), {}, None)
    return _decode_instances(status, content)


def verify_admin(base_url, instance, key):
    """Return the user id of ``key``; the key must belong to a System Admin."""
    data = _call(base_url, instance, key, "auth/verify", {"user_key": key})
    user = data.get("user") if isinstance(data, dict) else None
    if not (isinstance(data, dict) and data.get("valid") is True and isinstance(user, dict)):
        raise AgentMemoryError("agent_memory_not_system_admin")
    if user.get("user_type") != "system_admin" or not isinstance(user.get("user_id"), str):
        raise AgentMemoryError("agent_memory_not_system_admin")
    return user["user_id"]


def list_teams(base_url, instance, key):
    """Return ``[{"team_id", "name"}]`` for the teams of the key's user, all pages."""
    teams = []
    offset = 0
    for _ in range(TEAM_MAX_PAGES):
        data = _call(base_url, instance, key, "team/list", {"user_key": key, "limit": TEAM_PAGE_SIZE, "offset": offset})
        items = data.get("items") if isinstance(data, dict) else None
        if not isinstance(items, list):
            raise AgentMemoryError("agent_memory_error", "team/list: no items")
        for item in items:
            if isinstance(item, dict) and isinstance(item.get("team_id"), str):
                teams.append({"team_id": item["team_id"], "name": str(item.get("name") or "")})
        total = data.get("total")
        offset += len(items)
        if not items or not isinstance(total, int) or offset >= total:
            break
    return teams


def register_webhook(base_url, instance, key, *, team_id, url, secret, plane_host, workspace_slug, rotate_secret=False):
    """Register (or update) the webhook of the team; return ``(webhook_id, secret_changed)``."""
    payload = {
        "team_id": team_id,
        "url": url,
        "secret": secret,
        "plane_host": plane_host,
        "workspace_slug": workspace_slug,
    }
    if rotate_secret:
        payload["rotate_secret"] = True
    data = _call(base_url, instance, key, "webhook/register", payload)
    webhook_id = data.get("webhook_id") if isinstance(data, dict) else None
    if not isinstance(webhook_id, str) or not webhook_id:
        raise AgentMemoryError("agent_memory_error", "webhook/register: no webhook_id")
    return webhook_id, data.get("secret_changed") is True


def delete_webhook(base_url, instance, key, webhook_id):
    """Delete a webhook. An id Agent-Memory no longer knows counts as deleted."""
    try:
        _call(base_url, instance, key, "webhook/delete", {"webhook_id": webhook_id})
    except AgentMemoryError as error:
        if error.code != "webhook_not_found":
            raise
