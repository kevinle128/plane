# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Settings of the Plane MCP server, read from the environment.

The server holds no database connection. It reaches Plane only through the
public API at API_URL, with the key of the caller.
"""

import os
from urllib.parse import urlsplit

# Fixed upstream. Every request path is relative to it, so a key is never sent elsewhere.
API_URL = os.environ.get("PLANE_MCP_API_URL", "http://api:8000").rstrip("/")

# Browser-facing origin of Plane, used in task links. The order is the same as
# plane.authentication.utils.host.base_host(is_app=True): locally WEB_URL is the
# API port and APP_BASE_URL is the web app.
PUBLIC_URL = (os.environ.get("APP_BASE_URL") or os.environ.get("WEB_URL", "")).rstrip("/")


def _default_allowed_hosts() -> list[str]:
    hosts = ["localhost:*", "127.0.0.1:*"]
    netloc = urlsplit(PUBLIC_URL).netloc
    if netloc:
        hosts.append(netloc)
        hostname = urlsplit(PUBLIC_URL).hostname
        if hostname and hostname != netloc:
            hosts.append(hostname)
    return hosts


def _allowed_hosts() -> list[str]:
    configured = os.environ.get("PLANE_MCP_ALLOWED_HOSTS", "")
    hosts = [host.strip() for host in configured.split(",") if host.strip()]
    return hosts or _default_allowed_hosts()


ALLOWED_HOSTS = _allowed_hosts()
ALLOWED_ORIGINS = [PUBLIC_URL] if PUBLIC_URL else []

# Storage inside the cluster. A download link holds the public address, which a pod cannot
# reach. Empty with other storage than MinIO: the link is then read as it is.
STORAGE_URL = os.environ.get("AWS_S3_ENDPOINT_URL", "").rstrip("/") if os.environ.get("USE_MINIO") == "1" else ""

REQUEST_TIMEOUT_SECONDS = 15
