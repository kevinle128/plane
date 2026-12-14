# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from django.urls import path

from plane.api.views import AgentMemoryWebhookEndpoint, AgentSessionRecapEndpoint

urlpatterns = [
    path(
        "integrations/agent-memory/webhook/",
        AgentMemoryWebhookEndpoint.as_view(),
        name="agent-memory-webhook",
    ),
    path(
        "workspaces/<str:slug>/agent-sessions/<str:session_id>/recap/",
        AgentSessionRecapEndpoint.as_view(),
        name="agent-session-recap",
    ),
]
