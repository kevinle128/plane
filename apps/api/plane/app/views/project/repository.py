# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Repositories of one project: list, add and remove.

A project may have several repositories and a repository may be in several
projects. Members read; only a project Admin adds or removes.
"""

# Python imports
import logging

# Django imports
from django.db import IntegrityError, transaction

# Third Party imports
from rest_framework import status
from rest_framework.response import Response

# Module imports
from plane.agent.git_providers.base import ProviderError
from plane.agent.services import git_connection
from plane.app.permissions import ROLE, allow_permission
from plane.app.views.base import BaseAPIView
from plane.db.models import (
    AgentGitAccountState,
    AgentGitRepository,
    Project,
    ProjectRepositoryBinding,
    Workspace,
    WorkspaceMember,
)

logger = logging.getLogger("plane.app.views.project")

PER_PROJECT_UNIQUE_CONSTRAINT = "project_repository_binding_unique_per_project"
FORBIDDEN = {"error": "You don't have the required permissions."}


def _is_active_workspace_member(user, slug):
    return WorkspaceMember.objects.filter(member=user, workspace__slug=slug, is_active=True).exists()


def _catalog_privacy(workspace, bindings):
    """Map ``(provider, host, external_id)`` to the catalog ``private`` flag for the given bindings."""
    rows = AgentGitRepository.objects.filter(
        workspace=workspace,
        external_id__in={binding.external_repository_id for binding in bindings},
        account__deleted_at__isnull=True,
        account__state=AgentGitAccountState.ATTACHED,
    ).select_related("account__connection")
    return {(row.provider, row.account.connection.host, row.external_id): row.private for row in rows}


def _binding_items(user, workspace, project_id, bindings):
    also_in = git_connection.visible_projects_by_repository(
        user,
        workspace,
        exclude_project_id=project_id,
        external_repository_ids={binding.external_repository_id for binding in bindings},
    )
    privacy = _catalog_privacy(workspace, bindings)
    items = []
    for binding in bindings:
        key = (binding.provider, binding.host, binding.external_repository_id)
        items.append(
            {
                "id": str(binding.id),
                "full_name": binding.full_name,
                "provider": binding.provider,
                "host": binding.host,
                "web_url": binding.web_url,
                "default_branch": binding.default_branch,
                "base_ref": binding.base_ref,
                "availability": git_connection.binding_availability(binding),
                "is_private": privacy.get(key),
                "also_in": also_in.get(key, []),
            }
        )
    return items


def _project_bindings(slug, project_id):
    return (
        # A soft-deleted project keeps its bindings until the async cleanup runs; hide them at once.
        ProjectRepositoryBinding.objects.filter(
            workspace__slug=slug, project_id=project_id, deleted_at__isnull=True, project__deleted_at__isnull=True
        )
        .select_related("account", "account__connection")
        .order_by("created_at", "id")
    )


class ProjectRepositoriesEndpoint(BaseAPIView):
    @allow_permission([ROLE.ADMIN, ROLE.MEMBER, ROLE.GUEST])
    def get(self, request, slug, project_id):
        if not _is_active_workspace_member(request.user, slug):
            return Response(FORBIDDEN, status=status.HTTP_403_FORBIDDEN)
        workspace = Workspace.objects.get(slug=slug)
        bindings = list(_project_bindings(slug, project_id))
        return Response(_binding_items(request.user, workspace, project_id, bindings), status=status.HTTP_200_OK)

    @allow_permission([ROLE.ADMIN])
    def post(self, request, slug, project_id):
        if not _is_active_workspace_member(request.user, slug):
            return Response(FORBIDDEN, status=status.HTTP_403_FORBIDDEN)
        if not isinstance(request.data, dict):
            return Response({"error": "invalid_repository"}, status=status.HTTP_400_BAD_REQUEST)
        workspace = Workspace.objects.get(slug=slug)
        project = Project.objects.filter(pk=project_id, workspace=workspace).first()
        if project is None:
            return Response({"error": "Project not found"}, status=status.HTTP_404_NOT_FOUND)
        # Only the catalog row id is read: the base ref is always the repository default branch.
        try:
            fields = git_connection.resolve_binding_request(
                workspace, {"repository_id": request.data.get("repository_id")}, project=project
            )
        except ProviderError as error:
            return Response(error.as_response_body(), status=error.http_status)
        try:
            with transaction.atomic():
                # Lock the project row so a concurrent soft delete waits for this add (and its cleanup
                # then sees the new binding); recheck it because a delete may have committed meanwhile.
                if Project.objects.select_for_update().filter(pk=project.pk).only("id").first() is None:
                    return Response({"error": "Project not found"}, status=status.HTTP_404_NOT_FOUND)
                created = ProjectRepositoryBinding.objects.create(project=project, **fields)
                binding = _project_bindings(slug, project_id).get(pk=created.pk)
                item = _binding_items(request.user, workspace, project_id, [binding])[0]
        except IntegrityError as error:
            # Only the per-project unique rule means "a concurrent add won"; any other violation is a real fault.
            constraint = getattr(getattr(error.__cause__, "diag", None), "constraint_name", None)
            if constraint != PER_PROJECT_UNIQUE_CONSTRAINT:
                raise
            return Response(
                {"error": "repository_already_in_project", "provider": fields["provider"]},
                status=status.HTTP_409_CONFLICT,
            )
        return Response(item, status=status.HTTP_201_CREATED)


class ProjectRepositoryEndpoint(BaseAPIView):
    @allow_permission([ROLE.ADMIN])
    def delete(self, request, slug, project_id, pk):
        if not _is_active_workspace_member(request.user, slug):
            return Response(FORBIDDEN, status=status.HTTP_403_FORBIDDEN)
        # Existing runs keep their own repository snapshot, so removing is a soft delete.
        binding = _project_bindings(slug, project_id).filter(pk=pk).first()
        if binding is None:
            return Response({"error": "Repository not found"}, status=status.HTTP_404_NOT_FOUND)
        binding.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)
