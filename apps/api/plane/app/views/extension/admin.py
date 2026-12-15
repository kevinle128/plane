# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Workspace endpoints for extensions (Agent-Memory, Git Event Hub and OCR).

Members read; only workspace admins change anything. The rules live in
``plane.extensions.agent_memory_settings``. No response carries the key or the
secret, and an error answers ``{"error": <code>}``.
"""

# Python imports
import re

# Django imports
from django.db.models import F

# Third party imports
from rest_framework import status
from rest_framework.response import Response

# Module imports
from plane.app.permissions import ROLE, allow_permission
from plane.app.serializers.extension import ExtensionSerializer, ocr_delivery_fields, serialize_extension
from plane.app.views.base import BaseAPIView
from plane.db.models import Project, ProjectMember, Workspace, WorkspaceAutomationSetting, WorkspaceMember
from plane.db.models import WorkItemMergeRequestEvent, WorkItemOcrEvent, WorkspaceExtension
from plane.extensions import agent_memory_settings as settings_service
from plane.extensions import git_event_hub_settings as hub_service
from plane.extensions import ocr_settings as ocr_service
from plane.extensions.common import ExtensionError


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
                _text_field(request, "webhook_url"),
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


class OcrExtensionEndpoint(BaseAPIView):
    @allow_permission([ROLE.ADMIN, ROLE.MEMBER], level="WORKSPACE")
    def get(self, request, slug):
        workspace = Workspace.objects.get(slug=slug)
        row = ocr_service.get_extension(workspace)
        if row is None:
            return Response({"error": "not_found"}, status=status.HTTP_404_NOT_FOUND)
        return Response(serialize_extension(row), status=status.HTTP_200_OK)

    @allow_permission([ROLE.ADMIN], level="WORKSPACE")
    def put(self, request, slug):
        workspace = Workspace.objects.get(slug=slug)
        try:
            row = ocr_service.save(
                workspace,
                request.user,
                _text_field(request, "base_url"),
                _text_field(request, "admin_key"),
                request.data.get("kinds"),
                webhook_address=_text_field(request, "webhook_url"),
            )
        except ExtensionError as error:
            return error_response(error)
        return Response(serialize_extension(row), status=status.HTTP_200_OK)

    @allow_permission([ROLE.ADMIN], level="WORKSPACE")
    def delete(self, request, slug):
        workspace = Workspace.objects.get(slug=slug)
        try:
            row, remote_errors = ocr_service.disable(workspace)
        except ExtensionError as error:
            return error_response(error)
        if row is None:
            return Response({"error": "not_found"}, status=status.HTTP_404_NOT_FOUND)
        return Response(
            {"extension": serialize_extension(row), "remote_errors": remote_errors},
            status=status.HTTP_200_OK,
        )


class ExtensionDeliveriesEndpoint(BaseAPIView):
    """The last events Plane received from an extension, linked or not (Recent deliveries).

    A subclass names the events and what each one adds to its row. A member never learns the key
    of a task they cannot open.
    """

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

    @staticmethod
    def _visible_branch(mr, branch, linked, visible, user, key_pattern, project_by_identifier):
        """``(branch, linked)`` as ``user`` may see them: the branch is blanked when it names a hidden task."""
        open_ids, restricted_ids = visible
        own_key = None
        if linked and mr.project_id not in open_ids:
            if mr.project_id in restricted_ids and mr.issue.created_by_id == user.id:
                own_key = (mr.project.identifier.upper(), mr.issue.sequence_id)
            else:
                return "", False
        if not linked and mr.project_id is not None and mr.project_id not in open_ids:
            return "", False
        for match in key_pattern.finditer(branch or "") if key_pattern else ():
            identifier, sequence_id = match.group(1).upper(), int(match.group(2))
            if project_by_identifier[identifier] not in open_ids and (identifier, sequence_id) != own_key:
                return "", linked
        return branch, linked

    @allow_permission([ROLE.ADMIN, ROLE.MEMBER], level="WORKSPACE")
    def get(self, request, slug):
        visible = self._visible_project_ids(request.user, slug)
        key_pattern = project_by_identifier = None
        if visible is not None:
            # Deleted projects count too: their old branches still carry their keys. An active
            # project that reuses an identifier comes last and wins.
            project_by_identifier = {
                identifier.upper(): project_id
                for identifier, project_id in Project.all_objects.filter(workspace__slug=slug)
                .order_by(F("deleted_at").asc(nulls_last=True))
                .values_list("identifier", "id")
            }
            if project_by_identifier:
                identifiers = "|".join(re.escape(i) for i in sorted(project_by_identifier, key=len, reverse=True))
                key_pattern = re.compile(rf"(?<![A-Za-z0-9])({identifiers})-(\d+)(?![0-9])", re.IGNORECASE)
        events = (
            self.event_model.objects.filter(workspace__slug=slug)
            .select_related("merge_request", "merge_request__project", "merge_request__issue")
            .order_by("-occurred_at", "-created_at")[: self.LIMIT]
        )
        deliveries = []
        for event in events:
            mr = event.merge_request or _NoRequest(event)
            linked = mr.issue is not None and mr.project is not None
            branch = mr.branch
            # A member never learns the key of a task they cannot open, neither from
            # ``linked_key`` nor from the branch name that carries it.
            if visible is not None:
                branch, linked = self._visible_branch(
                    mr, branch, linked, visible, request.user, key_pattern, project_by_identifier
                )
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
                    **self.extra_fields(event),
                }
            )
        return Response({"deliveries": deliveries}, status=status.HTTP_200_OK)


class _NoRequest:
    """Stand-in for the merge request of a delivery that has none: not linked, no project."""

    project = issue = None
    project_id = None

    def __init__(self, event):
        self.provider, self.repo, self.number, self.branch = event.provider, event.repo, event.number, event.branch


class GitEventHubDeliveriesEndpoint(ExtensionDeliveriesEndpoint):
    event_model = WorkItemMergeRequestEvent

    @staticmethod
    def extra_fields(event):
        return {}


class OcrDeliveriesEndpoint(ExtensionDeliveriesEndpoint):
    event_model = WorkItemOcrEvent

    @staticmethod
    def extra_fields(event):
        return ocr_delivery_fields(event)
