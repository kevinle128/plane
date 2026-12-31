# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from django.urls import path

from plane.api.views import (
    LayerlyCheckEndpoint,
    LayerlyLinkChangesEndpoint,
    LayerlyLinkEndpoint,
    LayerlyProjectsEndpoint,
    LayerlyTaskLinksEndpoint,
    LayerlyTasksEndpoint,
)

urlpatterns = [
    path("layerly/", LayerlyCheckEndpoint.as_view(http_method_names=["get"]), name="layerly"),
    path("layerly/projects/", LayerlyProjectsEndpoint.as_view(http_method_names=["get"]), name="layerly-projects"),
    path(
        "layerly/projects/<uuid:project_id>/tasks/",
        LayerlyTasksEndpoint.as_view(http_method_names=["get"]),
        name="layerly-tasks",
    ),
    path(
        "layerly/tasks/<uuid:task_id>/links/",
        LayerlyTaskLinksEndpoint.as_view(http_method_names=["post"]),
        name="layerly-task-links",
    ),
    path(
        "layerly/links/<uuid:link_id>/",
        LayerlyLinkEndpoint.as_view(http_method_names=["get", "delete"]),
        name="layerly-link",
    ),
    path(
        "layerly/links/<uuid:link_id>/changes/",
        LayerlyLinkChangesEndpoint.as_view(http_method_names=["post"]),
        name="layerly-link-changes",
    ),
]
