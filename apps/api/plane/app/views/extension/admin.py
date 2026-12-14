# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Workspace endpoints for extensions (Agent-Memory now).

Members read; only workspace admins change anything. The rules live in
``plane.extensions.agent_memory_settings``. No response carries the key or the
secret, and an error answers ``{"error": <code>}``.
"""

# Third party imports
from rest_framework import status
from rest_framework.response import Response

# Module imports
from plane.app.permissions import ROLE, allow_permission
from plane.app.serializers.extension import ExtensionSerializer
from plane.app.views.base import BaseAPIView
from plane.db.models import Workspace, WorkspaceAutomationSetting
from plane.extensions import agent_memory_settings as settings_service
from plane.extensions.agent_memory_settings import ExtensionError


def error_response(error):
    return Response({"error": error.code}, status=error.http_status)


def _text_field(request, name):
    value = request.data.get(name)
    return value if isinstance(value, str) else ""


def auto_change_task_state(workspace):
    setting = WorkspaceAutomationSetting.objects.filter(workspace=workspace).first()
    return bool(setting and setting.auto_change_task_state)


class ExtensionsEndpoint(BaseAPIView):
    @allow_permission([ROLE.ADMIN, ROLE.MEMBER], level="WORKSPACE")
    def get(self, request, slug):
        workspace = Workspace.objects.get(slug=slug)
        row = settings_service.get_extension(workspace)
        return Response(
            {
                "extensions": [ExtensionSerializer(row).data] if row else [],
                "auto_change_task_state": auto_change_task_state(workspace),
            },
            status=status.HTTP_200_OK,
        )


class ExtensionSettingsEndpoint(BaseAPIView):
    @allow_permission([ROLE.ADMIN], level="WORKSPACE")
    def patch(self, request, slug):
        value = request.data.get("auto_change_task_state")
        if not isinstance(value, bool):
            return Response({"error": "invalid_request"}, status=status.HTTP_400_BAD_REQUEST)
        workspace = Workspace.objects.get(slug=slug)
        WorkspaceAutomationSetting.objects.update_or_create(
            workspace=workspace, defaults={"auto_change_task_state": value}
        )
        return Response({"auto_change_task_state": value}, status=status.HTTP_200_OK)


class AgentMemoryExtensionEndpoint(BaseAPIView):
    @allow_permission([ROLE.ADMIN, ROLE.MEMBER], level="WORKSPACE")
    def get(self, request, slug):
        workspace = Workspace.objects.get(slug=slug)
        row = settings_service.get_extension(workspace)
        if row is None:
            return Response({"error": "not_found"}, status=status.HTTP_404_NOT_FOUND)
        return Response(ExtensionSerializer(row).data, status=status.HTTP_200_OK)

    @allow_permission([ROLE.ADMIN], level="WORKSPACE")
    def put(self, request, slug):
        workspace = Workspace.objects.get(slug=slug)
        try:
            row = settings_service.save(
                workspace,
                request.user,
                _text_field(request, "base_url"),
                _text_field(request, "admin_key"),
                _text_field(request, "team_id"),
                _text_field(request, "webhook_url"),
            )
        except ExtensionError as error:
            return error_response(error)
        return Response(ExtensionSerializer(row).data, status=status.HTTP_200_OK)


class AgentMemoryTeamsEndpoint(BaseAPIView):
    @allow_permission([ROLE.ADMIN], level="WORKSPACE")
    def post(self, request, slug):
        workspace = Workspace.objects.get(slug=slug)
        try:
            teams = settings_service.list_teams(
                workspace, _text_field(request, "base_url"), _text_field(request, "admin_key")
            )
        except ExtensionError as error:
            return error_response(error)
        return Response({"teams": teams}, status=status.HTTP_200_OK)


class AgentMemoryDisableEndpoint(BaseAPIView):
    @allow_permission([ROLE.ADMIN], level="WORKSPACE")
    def post(self, request, slug):
        workspace = Workspace.objects.get(slug=slug)
        try:
            row, remote_errors = settings_service.disable(workspace)
        except ExtensionError as error:
            return error_response(error)
        if row is None:
            return Response({"error": "not_found"}, status=status.HTTP_404_NOT_FOUND)
        return Response(
            {"extension": ExtensionSerializer(row).data, "remote_errors": remote_errors},
            status=status.HTTP_200_OK,
        )
