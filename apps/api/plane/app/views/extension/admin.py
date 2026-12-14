# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Workspace endpoints for extensions (Agent-Memory and Git Event Hub).

Members read; only workspace admins change anything. The rules live in
``plane.extensions.agent_memory_settings``. No response carries the key or the
secret, and an error answers ``{"error": <code>}``.
"""

# Third party imports
from rest_framework import status
from rest_framework.response import Response

# Module imports
from plane.app.permissions import ROLE, allow_permission
from plane.app.serializers.extension import ExtensionSerializer, serialize_extension
from plane.app.views.base import BaseAPIView
from plane.db.models import Project, ProjectMember, Workspace, WorkspaceAutomationSetting, WorkspaceMember
from plane.db.models import WorkItemMergeRequestEvent, WorkspaceExtension
from plane.extensions import agent_memory_settings as settings_service
from plane.extensions import git_event_hub_settings as hub_service
from plane.extensions.common import ExtensionError
from plane.extensions.merge_requests import branch_key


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
        rows = WorkspaceExtension.objects.filter(workspace=workspace)
        return Response(
            {
                "extensions": [serialize_extension(row) for row in rows],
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


class GitEventHubExtensionEndpoint(BaseAPIView):
    @allow_permission([ROLE.ADMIN, ROLE.MEMBER], level="WORKSPACE")
    def get(self, request, slug):
        workspace = Workspace.objects.get(slug=slug)
        row = hub_service.get_extension(workspace)
        if row is None:
            return Response({"error": "not_found"}, status=status.HTTP_404_NOT_FOUND)
        return Response(serialize_extension(row), status=status.HTTP_200_OK)

    @allow_permission([ROLE.ADMIN], level="WORKSPACE")
    def put(self, request, slug):
        workspace = Workspace.objects.get(slug=slug)
        try:
            row = hub_service.save(
                workspace,
                request.user,
                _text_field(request, "base_url"),
                _text_field(request, "admin_key"),
                request.data.get("kinds"),
                request.data.get("providers"),
            )
        except ExtensionError as error:
            return error_response(error)
        return Response(serialize_extension(row), status=status.HTTP_200_OK)

    @allow_permission([ROLE.ADMIN], level="WORKSPACE")
    def delete(self, request, slug):
        workspace = Workspace.objects.get(slug=slug)
        try:
            row, remote_errors = hub_service.disable(workspace)
        except ExtensionError as error:
            return error_response(error)
        if row is None:
            return Response({"error": "not_found"}, status=status.HTTP_404_NOT_FOUND)
        return Response(
            {"extension": serialize_extension(row), "remote_errors": remote_errors},
            status=status.HTTP_200_OK,
        )


class GitEventHubDeliveriesEndpoint(BaseAPIView):
    """The last events Plane received from the hub, linked or not (Recent deliveries)."""

    LIMIT = 20

    @staticmethod
    def _visible_project_ids(user, slug):
        """``(open, restricted)`` project ids whose task keys ``user`` may see, or None for an admin.

        ``open`` projects show every task key. ``restricted`` projects are those where the user is a
        guest without ``guest_view_all_features``: only the keys of tasks they created show there.
        """
        if WorkspaceMember.objects.filter(
            workspace__slug=slug, member=user, is_active=True, role=ROLE.ADMIN.value
        ).exists():
            return None
        open_ids, restricted_ids = set(), set()
        memberships = ProjectMember.objects.filter(
            workspace__slug=slug, member=user, is_active=True, project__deleted_at__isnull=True
        ).values_list("project_id", "role", "project__guest_view_all_features")
        for project_id, role, guest_view_all in memberships:
            if role == ROLE.GUEST.value and not guest_view_all:
                restricted_ids.add(project_id)
            else:
                open_ids.add(project_id)
        return open_ids, restricted_ids

    @allow_permission([ROLE.ADMIN, ROLE.MEMBER], level="WORKSPACE")
    def get(self, request, slug):
        visible = self._visible_project_ids(request.user, slug)
        project_by_identifier = {}
        if visible is not None:
            project_by_identifier = dict(
                Project.objects.filter(workspace__slug=slug).values_list("identifier", "id")
            )
        events = (
            WorkItemMergeRequestEvent.objects.filter(workspace__slug=slug)
            .select_related("merge_request", "merge_request__project", "merge_request__issue")
            .order_by("-occurred_at", "-created_at")[: self.LIMIT]
        )
        deliveries = []
        for event in events:
            mr = event.merge_request
            linked = mr.issue is not None and mr.project is not None
            branch = mr.branch
            # A member never learns the key of a task they cannot open, neither from
            # ``linked_key`` nor from the branch name that carries it.
            if visible is not None:
                open_ids, restricted_ids = visible
                if linked:
                    linked = mr.project_id in open_ids or (
                        mr.project_id in restricted_ids and mr.issue.created_by_id == request.user.id
                    )
                    if not linked:
                        branch = ""
                else:
                    key = branch_key(mr.branch)
                    project_id = project_by_identifier.get(key[0]) if key else None
                    if project_id is not None and project_id not in open_ids:
                        branch = ""
            deliveries.append(
                {
                    "id": str(event.id),
                    "occurred_at": event.occurred_at,
                    "received_at": event.created_at,
                    "provider": mr.provider,
                    "kind": event.kind,
                    "repo": mr.repo,
                    "number": mr.number,
                    "branch": branch,
                    "linked_key": f"{mr.project.identifier}-{mr.issue.sequence_id}" if linked else None,
                }
            )
        return Response({"deliveries": deliveries}, status=status.HTTP_200_OK)
