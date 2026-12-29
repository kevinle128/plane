# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Workspace settings of the Layerly key, and the Layerly links of a work item.

Members read the settings; only workspace admins change them.

A new key is in the answer of the request that makes it, and in no other answer.
"""

# Third party imports
from rest_framework import status
from rest_framework.response import Response

# Module imports
from plane.app.permissions import ROLE, allow_permission
from plane.app.serializers.extension import WorkItemLayerlyLinkSerializer, serialize_extension
from plane.app.views.agent.runs import IssueRunBaseEndpoint
from plane.app.views.base import BaseAPIView
from plane.app.views.extension.admin import error_response
from plane.db.models import WorkItemLayerlyLink, Workspace
from plane.extensions import layerly
from plane.extensions.common import ExtensionError


class LayerlyExtensionEndpoint(BaseAPIView):
    @allow_permission([ROLE.ADMIN, ROLE.MEMBER], level="WORKSPACE")
    def get(self, request, slug):
        row = layerly.get_extension(Workspace.objects.get(slug=slug))
        if row is None:
            return Response({"error": "not_found"}, status=status.HTTP_404_NOT_FOUND)
        return Response(serialize_extension(row), status=status.HTTP_200_OK)

    @allow_permission([ROLE.ADMIN], level="WORKSPACE")
    def post(self, request, slug):
        row, key = layerly.create_key(Workspace.objects.get(slug=slug), request.user)
        return Response({"key": key, "extension": serialize_extension(row)}, status=status.HTTP_200_OK)

    @allow_permission([ROLE.ADMIN], level="WORKSPACE")
    def delete(self, request, slug):
        try:
            row = layerly.turn_off(Workspace.objects.get(slug=slug))
        except ExtensionError as error:
            return error_response(error)
        return Response({"extension": serialize_extension(row)}, status=status.HTTP_200_OK)


class WorkItemLayerlyLinksEndpoint(IssueRunBaseEndpoint):
    """Read only, for everybody who can see the work item. Only Layerly adds and removes links."""

    @allow_permission([ROLE.ADMIN, ROLE.MEMBER, ROLE.GUEST])
    def get(self, request, slug, project_id, issue_id):
        error = self.issue_error(request, slug, project_id, issue_id)
        if error:
            return error
        # Not filtered by the project of the link: a moved work item keeps its links.
        links = WorkItemLayerlyLink.objects.filter(workspace__slug=slug, issue_id=issue_id).order_by("created_at")
        return Response(WorkItemLayerlyLinkSerializer(links, many=True).data, status=status.HTTP_200_OK)
