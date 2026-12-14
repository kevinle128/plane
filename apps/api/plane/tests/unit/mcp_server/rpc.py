# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""JSON-RPC helpers for talking to the MCP endpoint over plain HTTP."""

import httpx

LEGACY_VERSION = "2025-11-25"
MODERN_VERSION = "2026-07-28"
SKILLS_EXTENSION = "io.modelcontextprotocol/skills"

BASE_HEADERS = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
}


def legacy_call(client: httpx.Client, url: str, method: str, params: dict | None = None, key: str = "good-key", **kw):
    """One 2025-era request. The server is stateless, so no initialize is needed first."""
    headers = {**BASE_HEADERS, "MCP-Protocol-Version": LEGACY_VERSION, **kw.pop("headers", {})}
    if key:
        headers["X-Api-Key"] = key
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
    return client.post(url, json=body, headers=headers, **kw)


def modern_call(client: httpx.Client, url: str, method: str, params: dict | None = None, key: str = "good-key", **kw):
    """One 2026-07-28 request: needs the Mcp-Method header and the reserved _meta keys."""
    params = dict(params or {})
    params["_meta"] = {
        "io.modelcontextprotocol/protocolVersion": MODERN_VERSION,
        "io.modelcontextprotocol/clientInfo": {"name": "test", "version": "0"},
        "io.modelcontextprotocol/clientCapabilities": {"extensions": {SKILLS_EXTENSION: {}}},
    }
    headers = {**BASE_HEADERS, "MCP-Protocol-Version": MODERN_VERSION, "Mcp-Method": method}
    if method == "tools/call":
        headers["Mcp-Name"] = params["name"]
    elif method == "resources/read":
        headers["Mcp-Name"] = params["uri"]
    if key:
        headers["X-Api-Key"] = key
    headers.update(kw.pop("headers", {}))
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    return client.post(url, json=body, headers=headers, **kw)
