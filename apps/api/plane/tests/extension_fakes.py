# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Fake Agent-Memory Panel and fake Git Event Hub at the transport boundary.

A fake Agent-Memory Panel:

``agent_memory_client._send`` is the only function that opens a connection.
:class:`FakeAgentMemory` replaces it and answers with real status codes and
real Panel bodies (the ``{code, message, request_id, data}`` envelope), so the
client's decoding layers run unchanged. The fake keeps the webhook rules of
Agent-Memory: one webhook per Plane workspace, the same team keeps its secret
unless ``rotate_secret`` is set, a team of another workspace gives 409.
"""

import json
import re
import threading
from urllib.parse import urlsplit

SYSTEM_ADMIN_KEY = "am-system-admin-key-0001"
MEMBER_KEY = "am-member-key-0002"
INSTANCE_ID = "default"
BASE_URL = "http://agent-memory.test:3000"


def panel_envelope(data=None, *, code=0, message="ok"):
    status = 200 if code == 0 else code
    body = {"code": code, "message": message, "request_id": "req-1", "data": data if code == 0 else None}
    return status, {"Content-Type": "application/json"}, json.dumps(body).encode()


def raw_response(status, body, content_type="application/json"):
    payload = body if isinstance(body, bytes) else json.dumps(body).encode()
    return status, {"Content-Type": content_type}, payload


class FakeAgentMemory:
    def __init__(self, instances=None, teams=None):
        self.instances = instances if instances is not None else [INSTANCE_ID]
        self.teams = teams if teams is not None else [("team-1", "Platform"), ("team-2", "Games")]
        self.users = {SYSTEM_ADMIN_KEY: "system_admin", MEMBER_KEY: "member"}
        self.webhooks = {}  # webhook_id -> {team_id, url, secret, plane_host, workspace_slug}
        self.calls = []
        self.overrides = {}  # action -> response tuple or callable, consumed once
        self.page_size = None
        self._lock = threading.Lock()
        self._counter = 0

    def count(self, action):
        return len([call for call in self.calls if call["action"] == action])

    def last(self, action):
        return [call for call in self.calls if call["action"] == action][-1]

    def webhook_for(self, workspace_slug):
        for webhook_id, webhook in self.webhooks.items():
            if webhook["workspace_slug"] == workspace_slug:
                return webhook_id, webhook
        return None, None

    def __call__(self, method, url, headers, body):
        path = urlsplit(url).path
        action = path.split("/api/v1/meta/", 1)[1]
        payload = json.loads(body) if body else {}
        call = {"method": method, "action": action, "headers": dict(headers), "body": payload}
        with self._lock:
            self.calls.append(call)
        override = self.overrides.pop(action, None)
        if override is not None:
            return override(call) if callable(override) else override
        if action == "instances":
            return raw_response(
                200, {"instances": [{"instance_id": item, "name": item} for item in self.instances], "capabilities": {}}
            )
        if not headers.get("x-tdai-service-id"):
            return raw_response(400, {"error": "MISSING_INSTANCE_ID"})
        handler = getattr(self, "_" + action.replace("/", "_"), None)
        if handler is None:
            return panel_envelope(code=404, message="not_found")
        return handler(call)

    def _auth_verify(self, call):
        user_type = self.users.get(call["body"].get("user_key"))
        if user_type is None:
            return panel_envelope({"valid": False, "user": None})
        return panel_envelope({"valid": True, "user": {"user_id": f"user-{user_type}", "user_type": user_type}})

    def _team_list(self, call):
        key = call["headers"].get("x-tdai-user-key")
        if key not in self.users:
            return panel_envelope(code=401, message="invalid_user_key")
        limit = call["body"].get("limit", 20)
        if self.page_size:
            limit = min(limit, self.page_size)
        offset = call["body"].get("offset", 0)
        items = [{"team_id": team_id, "name": name} for team_id, name in self.teams]
        return panel_envelope(
            {"items": items[offset : offset + limit], "total": len(items), "limit": limit, "offset": offset}
        )

    def _webhook_register(self, call):
        if self.users.get(call["headers"].get("x-tdai-user-key")) != "system_admin":
            return panel_envelope(code=403, message="permission_denied")
        body = call["body"]
        if body["team_id"] not in {team_id for team_id, _ in self.teams}:
            return panel_envelope(code=404, message=f"team_not_found: {body['team_id']}")
        for webhook in self.webhooks.values():
            if webhook["team_id"] == body["team_id"] and (
                webhook["workspace_slug"] != body["workspace_slug"] or webhook["plane_host"] != body["plane_host"]
            ):
                return panel_envelope(code=409, message="team_mapped_to_other_workspace")
        webhook_id, existing = self.webhook_for(body["workspace_slug"])
        if existing is None:
            self._counter += 1
            webhook_id = f"wh-{self._counter}"
            self.webhooks[webhook_id] = {
                **{k: body[k] for k in ("team_id", "url", "secret", "plane_host", "workspace_slug")}
            }
            return panel_envelope({"webhook_id": webhook_id, "secret_changed": True})
        changed = bool(body.get("rotate_secret")) or existing["team_id"] != body["team_id"]
        existing.update(team_id=body["team_id"], url=body["url"])
        if changed:
            existing["secret"] = body["secret"]
        return panel_envelope({"webhook_id": webhook_id, "secret_changed": changed})

    def _webhook_delete(self, call):
        if self.users.get(call["headers"].get("x-tdai-user-key")) != "system_admin":
            return panel_envelope(code=403, message="permission_denied")
        webhook_id = call["body"]["webhook_id"]
        if webhook_id not in self.webhooks:
            return panel_envelope(code=404, message="webhook_not_found")
        del self.webhooks[webhook_id]
        return panel_envelope({"ok": True})


def install_fake_agent_memory(mocker, fake=None):
    """Patch the Agent-Memory transport with ``fake`` and return it."""
    fake = fake or FakeAgentMemory()
    mocker.patch("plane.extensions.agent_memory_client._send", side_effect=fake)
    return fake


HUB_URL = "http://hub.git-event-hub.test:8080"
HUB_ADMIN_KEY = "hub-admin-key-0001"
HUB_READ_KEY = "hub-read-key-0002"
HUB_CONSUMER_PATTERN = re.compile(r"^[a-zA-Z0-9._:-]{1,128}$")
HUB_KINDS = {"opened", "pushed", "ci.finished", "review.finished", "merged", "closed", "conflict", "comment"}
HUB_PROVIDERS = {"github", "gitlab"}


class FakeGitEventHub:
    """A fake Git Event Hub at the transport boundary (``git_event_hub_client._send``).

    It follows the hub's OpenAPI contract: bearer admin key on every call (wrong key 401, the
    read key 403), a consumer name that matches the hub pattern, non-empty kinds and providers,
    upsert on PUT that answers the subscription with its id, and DELETE that answers 204 also
    for an unknown consumer.
    """

    admin_key = HUB_ADMIN_KEY
    read_key = HUB_READ_KEY
    kinds = HUB_KINDS
    providers = HUB_PROVIDERS  # None: the remote system has no providers and refuses the field

    def __init__(self):
        self.subscriptions = {}  # consumer -> {url, secret, kinds, providers}
        self.calls = []
        self.overrides = {}  # (method, route) -> response tuple or callable, consumed once
        self._lock = threading.Lock()

    def count(self, method, route):
        return len([call for call in self.calls if call["method"] == method and call["route"] == route])

    def last(self, method, route):
        return [call for call in self.calls if call["method"] == method and call["route"] == route][-1]

    def __call__(self, method, url, headers, body):
        path = urlsplit(url).path
        route = "/api/subscriptions/{consumer}" if path.startswith("/api/subscriptions/") else path
        payload = json.loads(body) if body else {}
        call = {"method": method, "route": route, "path": path, "headers": dict(headers), "body": payload}
        with self._lock:
            self.calls.append(call)
        override = self.overrides.pop((method, route), None)
        if override is not None:
            return override(call) if callable(override) else override
        if headers.get("Authorization") == f"Bearer {self.read_key}":
            return raw_response(403, {"error": "forbidden"})
        if headers.get("Authorization") != f"Bearer {self.admin_key}":
            return raw_response(401, {"error": "unauthorized"})
        if route == "/api/admin/check":
            return raw_response(200, {"status": "ok"})
        if route != "/api/subscriptions/{consumer}":
            return raw_response(404, {"error": "not_found"})
        consumer = path[len("/api/subscriptions/") :]
        if not HUB_CONSUMER_PATTERN.match(consumer):
            return raw_response(400, {"error": "invalid_consumer"})
        if method == "PUT":
            kinds, providers = payload.get("kinds"), payload.get("providers")
            if not kinds or not set(kinds) <= self.kinds:
                return raw_response(400, {"error": "invalid_subscription"})
            if self.providers is None:
                if set(payload) - {"url", "secret", "kinds"} or not 16 <= len(str(payload.get("secret", ""))) <= 256:
                    return raw_response(400, {"error": "invalid_subscription"})
            elif not providers or not set(providers) <= self.providers:
                return raw_response(400, {"error": "invalid_subscription"})
            if not str(payload.get("url", "")).startswith(("http://", "https://")) or not payload.get("secret"):
                return raw_response(400, {"error": "invalid_subscription"})
            fields = ("url", "secret", "kinds") + (() if self.providers is None else ("providers",))
            self.subscriptions[consumer] = {key: payload[key] for key in fields}
            return raw_response(200, self._subscription_body(consumer))
        if method == "GET":
            if consumer not in self.subscriptions:
                return raw_response(404, {"error": "not_found"})
            return raw_response(200, self._subscription_body(consumer))
        if method == "DELETE":
            self.subscriptions.pop(consumer, None)
            return 204, {}, b""
        return raw_response(405, {"error": "method_not_allowed"})

    def _subscription_body(self, consumer):
        subscription = self.subscriptions[consumer]
        return {
            "id": list(self.subscriptions).index(consumer) + 1,
            "consumer": consumer,
            "url": subscription["url"],
            "kinds": subscription["kinds"],
            **({} if self.providers is None else {"providers": subscription["providers"]}),
            "createdAt": "2026-12-15T02:00:00Z",
            "updatedAt": "2026-12-15T02:00:00Z",
        }


def install_fake_git_event_hub(mocker, fake=None):
    """Patch the Git Event Hub transport with ``fake`` and return it."""
    fake = fake or FakeGitEventHub()
    mocker.patch("plane.extensions.git_event_hub_client._send", side_effect=fake)
    return fake


OCR_URL = "http://10.42.0.1:3013"
OCR_ADMIN_KEY = "ocr-admin-key-00001"
OCR_KINDS = {"review.started", "review.finished", "fix.started", "fix.finished", "chain.finished"}


class FakeOcr(FakeGitEventHub):
    """A fake OCR admin API at the transport boundary (``ocr_client._send``).

    Same routes as the hub with the OCR rules: a PUT body with a field other than ``url``,
    ``secret`` and ``kinds`` is refused with 400, and a secret has 16 to 256 characters.
    """

    admin_key = OCR_ADMIN_KEY
    read_key = "ocr-read-key-000002"
    kinds = OCR_KINDS
    providers = None


def install_fake_ocr(mocker, fake=None):
    """Patch the OCR transport with ``fake`` and return it."""
    fake = fake or FakeOcr()
    mocker.patch("plane.extensions.ocr_client._send", side_effect=fake)
    return fake
