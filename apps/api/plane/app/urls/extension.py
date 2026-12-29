# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from django.urls import path

from plane.app.views.extension.layerly import LayerlyExtensionEndpoint, WorkItemLayerlyLinksEndpoint
from plane.app.views.extension.timeline import WorkItemTimelineEndpoint
from plane.app.views.extension.admin import (
    AgentMemoryDisableEndpoint,
    AgentMemoryExtensionEndpoint,
    AgentMemoryTeamsEndpoint,
    ExtensionSettingsEndpoint,
    ExtensionsEndpoint,
    GitEventHubDeliveriesEndpoint,
    GitEventHubExtensionEndpoint,
    OcrDeliveriesEndpoint,
    OcrExtensionEndpoint,
)

EXTENSIONS = "workspaces/<str:slug>/extensions"
ISSUE = "workspaces/<str:slug>/projects/<uuid:project_id>/issues/<uuid:issue_id>"

urlpatterns = [
    path(f"{EXTENSIONS}/", ExtensionsEndpoint.as_view(), name="extensions"),
    path(f"{EXTENSIONS}/settings/", ExtensionSettingsEndpoint.as_view(), name="extension-settings"),
    path(f"{EXTENSIONS}/agent-memory/", AgentMemoryExtensionEndpoint.as_view(), name="extension-agent-memory"),
    path(
        f"{EXTENSIONS}/agent-memory/teams/",
        AgentMemoryTeamsEndpoint.as_view(),
        name="extension-agent-memory-teams",
    ),
    path(
        f"{EXTENSIONS}/agent-memory/disable/",
        AgentMemoryDisableEndpoint.as_view(),
        name="extension-agent-memory-disable",
    ),
    path(f"{EXTENSIONS}/git-event-hub/", GitEventHubExtensionEndpoint.as_view(), name="extension-git-event-hub"),
    path(
        f"{EXTENSIONS}/git-event-hub/deliveries/",
        GitEventHubDeliveriesEndpoint.as_view(),
        name="extension-git-event-hub-deliveries",
    ),
    path(f"{EXTENSIONS}/ocr/", OcrExtensionEndpoint.as_view(), name="extension-ocr"),
    path(f"{EXTENSIONS}/ocr/deliveries/", OcrDeliveriesEndpoint.as_view(), name="extension-ocr-deliveries"),
    path(f"{EXTENSIONS}/layerly/", LayerlyExtensionEndpoint.as_view(), name="extension-layerly"),
    path(f"{ISSUE}/timeline/", WorkItemTimelineEndpoint.as_view(), name="work-item-timeline"),
    path(f"{ISSUE}/layerly-links/", WorkItemLayerlyLinksEndpoint.as_view(), name="work-item-layerly-links"),
]
