# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from django.urls import path

from plane.api.views import (
    AgentMemoryWebhookEndpoint,
    AgentSessionRecapEndpoint,
    GitEventHubWebhookEndpoint,
    OcrWebhookEndpoint,
)

urlpatterns = [
    path(
        "integrations/agent-memory/webhook/",
        AgentMemoryWebhookEndpoint.as_view(),
        name="agent-memory-webhook",
    ),
    path(
        "integrations/git-event-hub/webhook/<str:slug>/",
        GitEventHubWebhookEndpoint.as_view(),
        name="git-event-hub-webhook",
    ),
    path(
        "integrations/ocr/webhook/<str:slug>/",
        OcrWebhookEndpoint.as_view(),
        name="ocr-webhook",
    ),
    path(
        "workspaces/<str:slug>/agent-sessions/<str:session_id>/recap/",
        AgentSessionRecapEndpoint.as_view(),
        name="agent-session-recap",
    ),
]
