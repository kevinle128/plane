# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Recap of an agent session, sent by the Paseo plugin with the user's API key.

Only the user of the session writes its recap. The request and response bodies
of this route are kept out of the API request log (``plane.middleware.logger``).
"""

# Python imports
import uuid
from datetime import datetime

# Django imports
from django.db import transaction

# Third party imports
from rest_framework import status
from rest_framework.response import Response

# Module imports
from plane.api.views.base import BaseAPIView
from plane.app.permissions.base import issue_hidden_from_guest
from plane.db.models import Issue, ProjectMember
from plane.extensions import sessions

MAX_RECAP_CHARACTERS = 20_000


def _invalid(field):
    return Response({"error": "invalid_request", "field": field}, status=status.HTTP_400_BAD_REQUEST)


class AgentSessionRecapEndpoint(BaseAPIView):
    def post(self, request, slug, session_id):
        if not 1 <= len(session_id) <= 255:
            return _invalid("session_id")
        try:
            work_item_id = uuid.UUID(str(request.data.get("work_item_id")))
        except ValueError:
            return _invalid("work_item_id")
        recap = request.data.get("recap")
        if not isinstance(recap, str) or not 1 <= len(recap) <= MAX_RECAP_CHARACTERS:
            return _invalid("recap")
        recap_at = request.data.get("recap_at")
        try:
            parsed_at = datetime.fromisoformat(recap_at) if isinstance(recap_at, str) else None
        except ValueError:
            parsed_at = None
        if parsed_at is None or parsed_at.utcoffset() is None:
            return _invalid("recap_at")

        issue = (
            Issue.objects.select_related("project", "workspace")
            .filter(pk=work_item_id, workspace__slug=slug, is_draft=False)
            .first()
        )
        if issue is None:
            return Response({"error": "work_item_not_found"}, status=status.HTTP_404_NOT_FOUND)
        is_member = ProjectMember.objects.filter(
            member=request.user, project_id=issue.project_id, workspace__slug=slug, is_active=True
        ).exists()
        if not is_member or issue_hidden_from_guest(request, slug, issue.project_id, issue.id):
            return Response({"error": "forbidden"}, status=status.HTTP_403_FORBIDDEN)

        try:
            with transaction.atomic():
                stored = sessions.store_recap(issue.workspace, issue, session_id, request.user, recap, parsed_at)
        except sessions.RecapForbidden:
            return Response({"error": "forbidden"}, status=status.HTTP_403_FORBIDDEN)
        except sessions.RecapConflict:
            return Response({"error": "session_on_other_work_item"}, status=status.HTTP_409_CONFLICT)
        return Response({"stored": stored}, status=status.HTTP_200_OK)
