# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

# Django imports
from django.db import connection

# Module imports
from plane.db.models import WorkspaceMember


def lock_workspace_membership(workspace_id, user_id):
    """Serialize every change to the membership of ``user_id`` in ``workspace_id``.

    Takes a transaction-scoped advisory lock, so it must run inside ``transaction.atomic``. Join
    request submission, join request decisions and invitation acceptance all take it before they read
    the membership, so none of them acts on a membership another one is about to commit.
    """
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
            [f"workspace_member:{workspace_id}:{user_id}"],
        )


def activate_workspace_member(workspace, user, role):
    """Make ``user`` an active member of ``workspace`` with ``role``.

    A row that already exists (for example a member who was removed earlier) is reactivated
    and gets the new role; otherwise a new row is created. Returns the member row.
    """
    workspace_member = WorkspaceMember.objects.filter(workspace=workspace, member=user).first()
    if workspace_member is not None:
        workspace_member.is_active = True
        workspace_member.role = role
        workspace_member.save()
        return workspace_member

    return WorkspaceMember.objects.create(workspace=workspace, member=user, role=role)
