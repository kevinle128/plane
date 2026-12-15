# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Join projects as the signed-in user.

The Join button of the web app and the public API route both call
``join_projects``, so both apply the same rules and give the same result.
"""

# Django imports
from django.utils import timezone

# Module imports
from plane.app.permissions import ROLE
from plane.db.models import Project, ProjectMember, ProjectUserProperty, WorkspaceMember
from plane.db.models.project import ProjectNetwork

SECRET_PROJECT_MESSAGE = "Only workspace admins can join private project"
WORKSPACE_ROLE_MESSAGE = "Only workspace admins and members can join a project"


class ProjectJoinNotAllowed(Exception):
    """The user may not join the project. The message is safe to show to the user."""


def join_projects(user, slug, project_ids):
    """Make ``user`` a member of each project of workspace ``slug`` listed in ``project_ids``.

    * Only an active workspace ADMIN or MEMBER may join.
    * A Secret project needs a workspace ADMIN.
    * The project role is the workspace role (ADMIN or MEMBER).
    * A member who left earlier is reactivated with that same role.
    * A project that is not in the workspace is skipped.
    """
    workspace_member = (
        WorkspaceMember.objects.filter(
            member=user,
            workspace__slug=slug,
            is_active=True,
            role__in=[ROLE.ADMIN.value, ROLE.MEMBER.value],
        )
        .select_related("workspace")
        .first()
    )
    if workspace_member is None:
        raise ProjectJoinNotAllowed(WORKSPACE_ROLE_MESSAGE)

    # Get all the projects
    projects = Project.objects.filter(id__in=project_ids, workspace__slug=slug).only("id", "network")
    # Check if user has permission to join each project
    for project in projects:
        if project.network == ProjectNetwork.SECRET.value and workspace_member.role != ROLE.ADMIN.value:
            raise ProjectJoinNotAllowed(SECRET_PROJECT_MESSAGE)

    workspace_role = workspace_member.role
    workspace = workspace_member.workspace

    # Membership writes use only the project IDs validated above: projects in
    # this workspace that passed the network check.
    validated_project_ids = [str(p.id) for p in projects]

    # If the user was already part of the project, reactivate them with the
    # same role a new joiner gets; a previous project role is not restored.
    ProjectMember.objects.filter(
        workspace__slug=slug, project_id__in=validated_project_ids, member=user, is_active=False
    ).update(is_active=True, role=workspace_role, updated_by=user, updated_at=timezone.now())

    ProjectMember.objects.bulk_create(
        [
            ProjectMember(
                project_id=project_id,
                member=user,
                role=workspace_role,
                workspace=workspace,
                created_by=user,
            )
            for project_id in validated_project_ids
        ],
        ignore_conflicts=True,
    )

    ProjectUserProperty.objects.bulk_create(
        [
            ProjectUserProperty(
                project_id=project_id,
                user=user,
                workspace=workspace,
                created_by=user,
            )
            for project_id in validated_project_ids
        ],
        ignore_conflicts=True,
    )
