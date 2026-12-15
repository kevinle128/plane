# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Receiver of the Git Event Hub deliveries, one URL per workspace slug.

The caller has no Plane identity. The HMAC over the raw body is the only
credential, checked with the secret stored for the workspace. The view reads
``request.body`` and never ``request.data``: the signature covers the bytes as
sent, and reading the parsed body first would consume the stream.
"""

import json
import logging

from django.db import IntegrityError, transaction
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from plane.db.models import (
    ExtensionWebhookDelivery,
    Issue,
    MergeRequestState,
    WorkspaceExtension,
    WorkspaceExtensionKind,
    WorkspaceExtensionStatus,
)
from plane.extensions import auto_state, merge_requests, signature
from plane.extensions.git_event_hub_events import PayloadError, UnknownKind, parse
from plane.license.utils.encryption import decrypt_data

logger = logging.getLogger("plane.api.git_event_hub_webhook")

MAX_BODY_BYTES = 256 * 1024
SIGNATURE_HEADER = "X-Signature-256"
CURRENT = "current"
PENDING = "pending"


def _reply(http_status, body):
    return Response(body, status=http_status)


def _authenticate(row, raw, header):
    """Return ``"current"`` or ``"pending"`` for the secret that signed the body, else ``None``.

    The pending secret belongs to a Save that has not committed yet.
    """
    if row.status == WorkspaceExtensionStatus.REGISTERED:
        secret = decrypt_data(row.webhook_secret)
        if secret and signature.verify(raw, header, secret):
            return CURRENT
    pending = (row.config or {}).get("pending")
    if isinstance(pending, dict):
        secret = decrypt_data(pending.get("secret", ""))
        if secret and signature.verify(raw, header, secret):
            return PENDING
    return None


class GitEventHubWebhookEndpoint(APIView):
    """Subclasses name their extension kind, parser and handler; the signature and dedupe rules stay here."""

    extension_kind = WorkspaceExtensionKind.GIT_EVENT_HUB
    log = logger
    parse = staticmethod(parse)
    payload_error = PayloadError
    unknown_kind = UnknownKind
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = []
    http_method_names = ["post"]

    def post(self, request, slug):
        declared = request.META.get("CONTENT_LENGTH")
        if declared and declared.isdigit() and int(declared) > MAX_BODY_BYTES:
            return _reply(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, {"error": "payload_too_large"})
        raw = request.body
        if len(raw) > MAX_BODY_BYTES:
            return _reply(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, {"error": "payload_too_large"})

        row = WorkspaceExtension.objects.filter(
            workspace__slug=slug, kind=self.extension_kind, workspace__deleted_at__isnull=True
        ).first()
        pending = row is not None and isinstance((row.config or {}).get("pending"), dict)
        if row is None or (row.status != WorkspaceExtensionStatus.REGISTERED and not pending):
            return _reply(status.HTTP_404_NOT_FOUND, {"error": "not_found"})

        header = request.headers.get(SIGNATURE_HEADER, "")
        if _authenticate(row, raw, header) is None:
            return _reply(status.HTTP_401_UNAUTHORIZED, {"error": "invalid_signature"})

        try:
            event = self.parse(json.loads(raw))
        except self.unknown_kind:
            return _reply(status.HTTP_200_OK, {"status": "ignored"})
        except (self.payload_error, ValueError, RecursionError) as error:
            self.log.warning("webhook payload refused: %s", error)
            return _reply(status.HTTP_400_BAD_REQUEST, {"error": "invalid_payload"})

        return self._apply(row, event, raw, header)

    def _apply(self, candidate, event, raw, header):
        with transaction.atomic():
            # The row lock serializes the events of one workspace. A Disable or a new Save that
            # committed after the check above changed the row: check again.
            row = (
                WorkspaceExtension.objects.select_for_update(of=("self",))
                .select_related("workspace")
                .filter(pk=candidate.pk)
                .first()
            )
            kind = _authenticate(row, raw, header) if row is not None else None
            if kind is None:
                return _reply(status.HTTP_401_UNAUTHORIZED, {"error": "invalid_signature"})
            if kind == PENDING:
                # A Save is committing the secret that signed this body. The hub retries a 503.
                return _reply(status.HTTP_503_SERVICE_UNAVAILABLE, {"error": "registration_in_progress"})

            try:
                with transaction.atomic():
                    ExtensionWebhookDelivery.objects.create(extension=row, event_id=event.event_id)
            except IntegrityError:
                return _reply(status.HTTP_200_OK, {"status": "duplicate"})

            return self.handle(row, event)

    @staticmethod
    def handle(row, event):
        """Apply a verified, new event inside the caller's transaction and answer the sender."""
        result = merge_requests.apply(row.workspace, event)
        # A request that links only now may have been merged or closed before: check it too.
        linked_settled = result.linked_now and result.merge_request.state in (
            MergeRequestState.MERGED,
            MergeRequestState.CLOSED,
        )
        if (result.settled or linked_settled) and result.merge_request.issue_id:
            issue = (
                Issue.objects.select_for_update(of=("self",))
                .select_related("project", "state")
                .filter(pk=result.merge_request.issue_id)
                .first()
            )
            if issue is not None:
                auto_state.on_merge_requests_settled(row.workspace, issue)
        return _reply(status.HTTP_200_OK, {"status": "applied"})
