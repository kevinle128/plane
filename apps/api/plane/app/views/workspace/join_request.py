# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

# Django imports
from django.db import IntegrityError, transaction
from django.db.models import Exists, F, Func, OuterRef, Subquery
from django.shortcuts import get_object_or_404
from django.utils import timezone

# Third party modules
from rest_framework import status
from rest_framework.response import Response

# Module imports
from plane.app.permissions import ROLE, allow_permission
from plane.app.views.base import BaseAPIView
from plane.db.models import (
    Notification,
    Profile,
    Workspace,
    WorkspaceJoinRequest,
    WorkspaceMember,
)
from plane.utils.workspace_member import lock_workspace_membership

JOIN_REQUEST_ENTITY = "workspace_join_request"
MAX_MESSAGE_LENGTH = 1000
ASSIGNABLE_ROLES = (ROLE.ADMIN.value, ROLE.MEMBER.value, ROLE.GUEST.value)


def _display_name(user):
    return user.display_name or user.email


def _create_workspace_member(workspace, user, role):
    return WorkspaceMember.objects.create(workspace=workspace, member=user, role=role)


def _invalid_body_response(request):
    if isinstance(request.data, dict):
        return None
    return Response({"error": "The request body must be a JSON object"}, status=status.HTTP_400_BAD_REQUEST)


class UserWorkspaceDiscoverEndpoint(BaseAPIView):
    """Every workspace on the instance with the caller's relation to it."""

    def get(self, request):
        member_count = (
            WorkspaceMember.objects.filter(workspace=OuterRef("id"), member__is_bot=False, is_active=True)
            .order_by()
            .annotate(count=Func(F("id"), function="Count"))
            .values("count")
        )
        is_member = WorkspaceMember.objects.filter(workspace=OuterRef("id"), member=request.user, is_active=True)
        latest_request_status = (
            WorkspaceJoinRequest.objects.filter(workspace=OuterRef("id"), user=request.user)
            .order_by("-created_at")
            .values("status")[:1]
        )

        workspaces = (
            Workspace.objects.select_related("logo_asset")
            .annotate(
                total_members=Subquery(member_count),
                is_member=Exists(is_member),
                latest_request_status=Subquery(latest_request_status),
            )
            .order_by("name")
        )

        data = []
        for workspace in workspaces:
            if workspace.is_member:
                state = "joined"
            elif workspace.latest_request_status in (
                WorkspaceJoinRequest.Status.PENDING,
                WorkspaceJoinRequest.Status.REJECTED,
            ):
                state = workspace.latest_request_status
            else:
                state = "none"
            data.append(
                {
                    "id": workspace.id,
                    "slug": workspace.slug,
                    "name": workspace.name,
                    "logo_url": workspace.logo_url,
                    "total_members": workspace.total_members or 0,
                    "state": state,
                }
            )
        return Response(data, status=status.HTTP_200_OK)


class UserWorkspaceJoinRequestEndpoint(BaseAPIView):
    """A signed-in user asks to join a workspace."""

    def post(self, request, slug):
        workspace = get_object_or_404(Workspace, slug=slug)

        invalid_body = _invalid_body_response(request)
        if invalid_body is not None:
            return invalid_body

        message = request.data.get("message", "")
        if message is None:
            message = ""
        if not isinstance(message, str):
            return Response({"error": "message must be a string"}, status=status.HTTP_400_BAD_REQUEST)
        message = message.strip()
        if len(message) > MAX_MESSAGE_LENGTH:
            return Response(
                {"error": f"message must be at most {MAX_MESSAGE_LENGTH} characters"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            with transaction.atomic():
                # Wait for any approval or accepted invitation of this user, even one whose request row is not
                # visible yet, so the membership check below sees what it commits
                lock_workspace_membership(workspace.id, request.user.id)
                # Wait for an approval that holds the pending request of this user, then recheck the membership
                # it may have just committed: otherwise the settled request frees the unique constraint and a
                # new pending request is created for a user who already joined.
                list(
                    WorkspaceJoinRequest.objects.select_for_update()
                    .filter(workspace=workspace, user=request.user, status=WorkspaceJoinRequest.Status.PENDING)
                    .values_list("id", flat=True)
                )
                if WorkspaceMember.objects.filter(workspace=workspace, member=request.user, is_active=True).exists():
                    return Response(
                        {"error": "You are already a member of this workspace"},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                join_request = WorkspaceJoinRequest.objects.create(
                    workspace=workspace,
                    user=request.user,
                    message=message,
                    created_by=request.user,
                )
                admins = WorkspaceMember.objects.filter(
                    workspace=workspace, role=ROLE.ADMIN.value, is_active=True, member__is_bot=False
                ).values_list("member_id", flat=True)
                Notification.objects.bulk_create(
                    [
                        Notification(
                            workspace=workspace,
                            project=None,
                            receiver_id=admin_id,
                            triggered_by=request.user,
                            sender=JOIN_REQUEST_ENTITY,
                            entity_name=JOIN_REQUEST_ENTITY,
                            entity_identifier=join_request.id,
                            title=f"{_display_name(request.user)} requested to join {workspace.name}",
                            data={
                                "join_request": {
                                    "id": str(join_request.id),
                                    "message": message,
                                    "workspace_slug": workspace.slug,
                                }
                            },
                        )
                        for admin_id in admins
                    ]
                )
        except IntegrityError:
            # The partial unique constraint rejected a second pending request that raced the first
            return Response(
                {"error": "You already have a pending request for this workspace"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response({"id": join_request.id, "state": "pending"}, status=status.HTTP_201_CREATED)


class WorkspaceJoinRequestEndpoint(BaseAPIView):
    """Pending join requests of a workspace, for its admins."""

    @allow_permission(allowed_roles=[ROLE.ADMIN], level="WORKSPACE")
    def get(self, request, slug):
        join_requests = (
            WorkspaceJoinRequest.objects.filter(workspace__slug=slug, status=WorkspaceJoinRequest.Status.PENDING)
            .select_related("user", "user__avatar_asset")
            .order_by("created_at")
        )
        data = [
            {
                "id": join_request.id,
                "message": join_request.message,
                "created_at": join_request.created_at,
                "user": {
                    "id": join_request.user_id,
                    "display_name": join_request.user.display_name,
                    "first_name": join_request.user.first_name,
                    "last_name": join_request.user.last_name,
                    "email": join_request.user.email,
                    "avatar_url": join_request.user.avatar_url,
                },
            }
            for join_request in join_requests
        ]
        return Response(data, status=status.HTTP_200_OK)


class WorkspaceJoinRequestDecisionEndpoint(BaseAPIView):
    """Base for approve and reject: both lock the request and decide it exactly once."""

    @staticmethod
    def _decide(request, slug, pk, new_status, apply):
        target = (
            WorkspaceJoinRequest.objects.filter(pk=pk, workspace__slug=slug).values("workspace_id", "user_id").first()
        )
        if target is None:
            return Response({"error": "Join request not found"}, status=status.HTTP_404_NOT_FOUND)
        with transaction.atomic():
            # Same lock as a submission or an accepted invitation of this user, taken before the request row
            lock_workspace_membership(target["workspace_id"], target["user_id"])
            join_request = (
                WorkspaceJoinRequest.objects.select_for_update(of=("self",))
                .select_related("workspace", "user")
                .filter(pk=pk, workspace__slug=slug)
                .first()
            )
            if join_request is None:
                return Response({"error": "Join request not found"}, status=status.HTTP_404_NOT_FOUND)
            if join_request.status != WorkspaceJoinRequest.Status.PENDING:
                return Response(
                    {"error": "This request was already answered"},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            apply(join_request)

            now = timezone.now()
            join_request.status = new_status
            join_request.responded_by = request.user
            join_request.responded_at = now
            join_request.save(update_fields=["status", "responded_by", "responded_at", "updated_at"])

            # The request is settled: the notification of every admin no longer needs attention
            Notification.objects.filter(
                workspace_id=join_request.workspace_id,
                entity_name=JOIN_REQUEST_ENTITY,
                entity_identifier=join_request.id,
                read_at__isnull=True,
            ).update(read_at=now)

        return Response({"id": join_request.id, "status": join_request.status}, status=status.HTTP_200_OK)


class WorkspaceJoinRequestApproveEndpoint(WorkspaceJoinRequestDecisionEndpoint):
    @allow_permission(allowed_roles=[ROLE.ADMIN], level="WORKSPACE")
    def post(self, request, slug, pk):
        invalid_body = _invalid_body_response(request)
        if invalid_body is not None:
            return invalid_body

        role = request.data.get("role", ROLE.MEMBER.value)
        if isinstance(role, bool) or not isinstance(role, int) or role not in ASSIGNABLE_ROLES:
            return Response({"error": "role must be 20, 15 or 5"}, status=status.HTTP_400_BAD_REQUEST)

        def apply(join_request):
            workspace, user = join_request.workspace, join_request.user
            # Lock the member row so an invitation accepted at the same moment is either seen here or waits
            workspace_member = (
                WorkspaceMember.objects.select_for_update().filter(workspace=workspace, member=user).first()
            )
            if workspace_member is not None:
                # A user who joined by another route while the request waited keeps their role
                if workspace_member.is_active:
                    return
                workspace_member.is_active = True
                workspace_member.role = role
                workspace_member.save()
            else:
                try:
                    # savepoint: a failed insert must not abort the enclosing transaction
                    with transaction.atomic():
                        _create_workspace_member(workspace, user, role)
                except IntegrityError:
                    # an invitation was accepted at the same moment: the user is a member now, keep that role
                    if WorkspaceMember.objects.filter(workspace=workspace, member=user, is_active=True).exists():
                        return
                    raise
            Profile.objects.filter(user=user, last_workspace_id__isnull=True).update(last_workspace_id=workspace.id)

        return self._decide(request, slug, pk, WorkspaceJoinRequest.Status.APPROVED, apply)


class WorkspaceJoinRequestRejectEndpoint(WorkspaceJoinRequestDecisionEndpoint):
    @allow_permission(allowed_roles=[ROLE.ADMIN], level="WORKSPACE")
    def post(self, request, slug, pk):
        return self._decide(request, slug, pk, WorkspaceJoinRequest.Status.REJECTED, lambda join_request: None)
