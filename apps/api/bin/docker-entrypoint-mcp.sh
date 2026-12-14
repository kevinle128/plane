#!/bin/bash
# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

set -e

exec uvicorn plane_mcp.server:app --host 0.0.0.0 --port "${MCP_PORT:-8001}" --workers 1 --proxy-headers --forwarded-allow-ips='*'
