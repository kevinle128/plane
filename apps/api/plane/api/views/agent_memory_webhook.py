# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Receiver of the Agent-Memory ``session.upserted`` webhook.

The caller has no Plane identity. The HMAC over the raw body is the only
credential: the receiver finds the extension rows registered for the ``team_id``
of the body and accepts a row only when its secret verifies the bytes. The URL
holds no workspace, and Agent-Memory maps one team to one workspace, so one
delivery lands in exactly one workspace.

The view reads ``request.body`` and never ``request.data``: the signature covers
the bytes as sent, and reading the parsed body first would consume the stream.
"""

# Python imports
import json
import logging

# Django imports
from django.db import IntegrityError, transaction
from django.db.models import Q

# Third party imports
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

# Module imports
from plane.db.models import (
    ExtensionWebhookDelivery,
    Issue,
    WorkspaceExtension,
    WorkspaceExtensionKind,
    WorkspaceExtensionStatus,
)
from plane.extensions import auto_state, sessions, signature
from plane.extensions.session_payload import ForeignTaskError, PayloadError, parse
from plane.license.utils.encryption import decrypt_data

logger = logging.getLogger("plane.api.agent_memory_webhook")

MAX_BODY_BYTES = 256 * 1024
SIGNATURE_HEADER = "X-AM-Signature"
CURRENT = "current"
PENDING = "pending"


def _reply(http_status, body):
    return Response(body, status=http_status)


class AgentMemoryWebhookEndpoint(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = []
    http_method_names = ["post"]

    def post(self, request):
        declared = request.META.get("CONTENT_LENGTH")
        if declared and declared.isdigit() and int(declared) > MAX_BODY_BYTES:
            return _reply(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, {"error": "payload_too_large"})
        raw = request.body
        if len(raw) > MAX_BODY_BYTES:
            return _reply(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, {"error": "payload_too_large"})

        try:
            data = json.loads(raw)
        except (ValueError, RecursionError):
            return _reply(status.HTTP_400_BAD_REQUEST, {"error": "invalid_payload"})
        team_id = data.get("team_id") if isinstance(data, dict) else None
        if not isinstance(team_id, str) or not team_id:
            return _reply(status.HTTP_400_BAD_REQUEST, {"error": "invalid_payload"})

        header = request.headers.get(SIGNATURE_HEADER, "")
        candidate = self._verified_extension(team_id, raw, header)
        if candidate is None:
            return _reply(status.HTTP_401_UNAUTHORIZED, {"error": "invalid_signature"})

        try:
            update = parse(data)
        except ForeignTaskError:
            return _reply(status.HTTP_200_OK, {"status": "ignored"})
        except PayloadError as error:
            logger.warning("agent-memory webhook payload refused: %s", error)
            return _reply(status.HTTP_400_BAD_REQUEST, {"error": "invalid_payload"})

        return self._apply(candidate, update, raw, header)

    @staticmethod
    def _authenticate(row, team_id, raw, header):
        """Return ``"current"`` or ``"pending"`` for the secret that signed the body, else ``None``.

        The pending secret belongs to a Save that has not committed yet.
        """
        config = row.config or {}
        if row.status == WorkspaceExtensionStatus.REGISTERED and config.get("team_id") == team_id:
            secret = decrypt_data(row.webhook_secret)
            if secret and signature.verify(raw, header, secret):
                return CURRENT
        pending = config.get("pending")
        if isinstance(pending, dict) and pending.get("team_id") == team_id:
            secret = decrypt_data(pending.get("secret", ""))
            if secret and signature.verify(raw, header, secret):
                return PENDING
        return None

    @classmethod
    def _verified_extension(cls, team_id, raw, header):
        candidates = WorkspaceExtension.objects.filter(kind=WorkspaceExtensionKind.AGENT_MEMORY).filter(
            Q(status=WorkspaceExtensionStatus.REGISTERED, config__team_id=team_id) | Q(config__pending__team_id=team_id)
        )
        for candidate in candidates:
            if cls._authenticate(candidate, team_id, raw, header) is not None:
                return candidate
        return None

    @classmethod
    def _apply(cls, candidate, update, raw, header):
        with transaction.atomic():
            # A Disable or a new Save that committed after the check above changed the row: refuse.
            row = (
                WorkspaceExtension.objects.select_for_update(of=("self",))
                .select_related("workspace")
                .filter(pk=candidate.pk)
                .first()
            )
            kind = cls._authenticate(row, update.team_id, raw, header) if row is not None else None
            if kind is None:
                return _reply(status.HTTP_401_UNAUTHORIZED, {"error": "invalid_signature"})
            if kind == PENDING:
                # A Save is committing the secret that signed this body. Agent-Memory retries a 503.
                return _reply(status.HTTP_503_SERVICE_UNAVAILABLE, {"error": "registration_in_progress"})

            try:
                with transaction.atomic():
                    ExtensionWebhookDelivery.objects.create(extension=row, event_id=update.event_id)
            except IntegrityError:
                return _reply(status.HTTP_200_OK, {"status": "duplicate"})

            # The row lock also serializes two sessions that start on one work item.
            issue = (
                Issue.objects.select_for_update()
                .filter(pk=update.task_id, workspace_id=row.workspace_id, is_draft=False)
                .first()
            )
            if issue is None:
                logger.warning("agent-memory unknown task: event %s", update.event_id)
                return _reply(status.HTTP_200_OK, {"status": "ignored"})

            result = sessions.apply_webhook(row.workspace, issue, update)
            if result.bound_now:
                auto_state.on_session_bound(row.workspace, issue, result.session)
            return _reply(status.HTTP_200_OK, {"status": result.status})
