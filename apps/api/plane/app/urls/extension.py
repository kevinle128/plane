# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from django.urls import path

from plane.app.views.extension.timeline import WorkItemTimelineEndpoint
from plane.app.views.extension.admin import (
    AgentMemoryDisableEndpoint,
    AgentMemoryExtensionEndpoint,
    AgentMemoryTeamsEndpoint,
    ExtensionSettingsEndpoint,
    ExtensionsEndpoint,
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
    path(f"{ISSUE}/timeline/", WorkItemTimelineEndpoint.as_view(), name="work-item-timeline"),
]
