# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Read endpoint of the work item Timeline tab (sessions, merge requests, OCR runs and state changes)."""

# Third party imports
from rest_framework import status
from rest_framework.response import Response

# Module imports
from plane.app.permissions import ROLE, allow_permission
from plane.app.serializers.extension import (
    WorkItemAutoStateChangeSerializer,
    WorkItemMergeRequestSerializer,
    WorkItemOcrRunSerializer,
    WorkItemSessionSerializer,
)
from plane.app.views.agent.runs import IssueRunBaseEndpoint
from plane.db.models import (
    ProjectMember,
    WorkItemAutoStateChange,
    WorkItemMergeRequest,
    WorkItemOcrRun,
    WorkItemSession,
    WorkspaceMember,
)


class WorkItemTimelineEndpoint(IssueRunBaseEndpoint):
    """Same access rules as the work item comments (project membership, guest visibility)."""

    @allow_permission([ROLE.ADMIN, ROLE.MEMBER, ROLE.GUEST])
    def get(self, request, slug, project_id, issue_id):
        error = self.issue_error(request, slug, project_id, issue_id)
        if error:
            return error
        # A project guest does not see emails, even when their workspace role is higher.
        show_email = (
            ProjectMember.objects.filter(
                workspace__slug=slug,
                project_id=project_id,
                member=request.user,
                is_active=True,
                role__gt=ROLE.GUEST.value,
            ).exists()
            or WorkspaceMember.objects.filter(
                workspace__slug=slug, member=request.user, is_active=True, role=ROLE.ADMIN.value
            ).exists()
        )
        sessions = (
            WorkItemSession.objects.filter(
                workspace__slug=slug,
                project_id=project_id,
                issue_id=issue_id,
                first_webhook_at__isnull=False,
            )
            .select_related("user")
            .order_by("started_at", "created_at")
        )
        changes = (
            WorkItemAutoStateChange.objects.filter(workspace__slug=slug, project_id=project_id, issue_id=issue_id)
            .select_related("session")
            .order_by("created_at")
        )
        merge_requests = (
            WorkItemMergeRequest.objects.filter(workspace__slug=slug, project_id=project_id, issue_id=issue_id)
            .prefetch_related("events")
            .order_by("opened_at", "created_at")
        )
        ocr_runs = (
            WorkItemOcrRun.objects.filter(
                workspace__slug=slug,
                merge_request__project_id=project_id,
                merge_request__issue_id=issue_id,
            )
            .select_related("merge_request")
            .prefetch_related("steps")
            .order_by("started_at", "created_at")
        )
        return Response(
            {
                "sessions": WorkItemSessionSerializer(sessions, many=True, context={"show_email": show_email}).data,
                "state_changes": WorkItemAutoStateChangeSerializer(changes, many=True).data,
                "merge_requests": WorkItemMergeRequestSerializer(merge_requests, many=True).data,
                "ocr_runs": WorkItemOcrRunSerializer(ocr_runs, many=True).data,
            },
            status=status.HTTP_200_OK,
        )
