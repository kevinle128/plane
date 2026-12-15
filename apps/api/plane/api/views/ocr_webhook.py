# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Receiver of the OCR deliveries, one URL per workspace slug.

The signature, size and repeat rules are the ones of the Git Event Hub
receiver; this class only names the OCR parser and handler.
"""

import logging

from rest_framework import status

from plane.api.views.git_event_hub_webhook import GitEventHubWebhookEndpoint, _reply
from plane.db.models import Issue, MergeRequestState, WorkspaceExtensionKind
from plane.extensions import auto_state, merge_requests, ocr_events, ocr_runs

logger = logging.getLogger("plane.api.ocr_webhook")


def _parse(body):
    event = ocr_events.parse(body)
    ocr_runs.check(event)
    return event


class OcrWebhookEndpoint(GitEventHubWebhookEndpoint):
    extension_kind = WorkspaceExtensionKind.OCR
    log = logger
    parse = staticmethod(_parse)
    payload_error = ocr_events.PayloadError
    unknown_kind = ocr_events.UnknownKind

    @staticmethod
    def handle(row, event):
        # The hub may send ``opened`` later; the request is created and linked here when it is new.
        mr, linked_now = merge_requests.lock_request(
            row.workspace, event.provider, event.repo, event.number, event.branch
        )
        ocr_runs.apply(row.workspace, event, mr)
        # A request that the hub saw merged or closed before it could link: the link made here settles the task.
        if linked_now and mr.issue_id and mr.state in (MergeRequestState.MERGED, MergeRequestState.CLOSED):
            issue = (
                Issue.objects.select_for_update(of=("self",))
                .select_related("project", "state")
                .filter(pk=mr.issue_id)
                .first()
            )
            if issue is not None:
                auto_state.on_merge_requests_settled(row.workspace, issue)
        return _reply(status.HTTP_200_OK, {"status": "applied"})
