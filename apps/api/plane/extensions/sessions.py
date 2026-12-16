# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Session rows: apply a webhook snapshot and store a recap.

Both writers lock the row by ``(workspace, session_id)`` and must run inside a
transaction. A recap may create the row before any webhook, so the order of the
two events does not matter. The row is shown on the timeline only after its
first webhook (``first_webhook_at``).
"""

# Python imports
import logging
from dataclasses import dataclass
from typing import Optional

# Django imports
from django.db import IntegrityError, transaction
from django.utils import timezone

# Module imports
from plane.db.models import Account, WorkItemSession, WorkspaceMember

logger = logging.getLogger("plane.extensions.sessions")

STORED = "stored"
STALE = "stale"
IGNORED = "ignored"


class RecapForbidden(Exception):
    """The caller is not the user of the session."""


class RecapConflict(Exception):
    """The session is bound to another work item."""


@dataclass
class ApplyResult:
    status: str
    session: Optional[WorkItemSession] = None
    bound_now: bool = False


def _locked_session(workspace, issue, session_id):
    """Return ``(row, created)`` with the row locked; create it when missing."""
    lock = WorkItemSession.objects.select_for_update().filter(workspace=workspace, session_id=session_id)
    row = lock.first()
    if row is not None:
        return row, False
    try:
        with transaction.atomic():
            row = WorkItemSession.objects.create(project_id=issue.project_id, issue=issue, session_id=session_id)
        return lock.get(pk=row.pk), True
    except IntegrityError:
        # A concurrent request created it first.
        return lock.get(), False


def webhook_user(workspace, update):
    """The Plane user of the session: by VTC identity, else by member email, else by name.

    The name is the Agent-Memory username typed as the first name; it counts only when exactly one
    member has it.

    Only an active member of ``workspace`` is returned.
    """
    if update.vtc_user_id:
        account = (
            Account.objects.select_related("user")
            .filter(provider="vtc", provider_account_id=update.vtc_user_id)
            .first()
        )
        if account is not None:
            is_member = WorkspaceMember.objects.filter(
                workspace=workspace, member=account.user, is_active=True
            ).exists()
            return account.user if is_member else None
    if update.user_email:
        member = (
            WorkspaceMember.objects.select_related("member")
            .filter(workspace=workspace, is_active=True, member__email__iexact=update.user_email)
            .first()
        )
        if member is not None:
            return member.member
    username = update.username.strip()
    if username:
        matches = list(
            WorkspaceMember.objects.select_related("member").filter(
                workspace=workspace, is_active=True, member__first_name__iexact=username
            )[:2]
        )
        if len(matches) == 1:
            return matches[0].member
    return None


def _clear_recap(row):
    row.recap = ""
    row.recap_at = None
    row.recap_by = None


def apply_webhook(workspace, issue, update):
    """Apply one snapshot to the session row, in this order: binding, order, identity, fields, start."""
    row, _ = _locked_session(workspace, issue, update.session_id)

    # Binding.
    if row.first_webhook_at is not None and row.issue_id != issue.id:
        logger.warning("agent-memory session task changed: %s", update.event_id)
        return ApplyResult(IGNORED)
    if row.first_webhook_at is None and row.issue_id != issue.id:
        # The recap named another work item.
        _clear_recap(row)
        row.issue = issue
        row.project_id = issue.project_id

    # Order: an equal updated_at is the same snapshot sent again under a new event id.
    if row.last_event_at is not None and update.updated_at <= row.last_event_at:
        row.save()
        return ApplyResult(STALE, row)

    # Identity: a recap is shown only when its author is the user of the session.
    user = webhook_user(workspace, update)
    row.user = user
    row.user_vtc_id = update.vtc_user_id
    row.user_email = update.user_email or ""
    row.user_name = update.user_name
    if row.recap_by_id is not None and (user is None or row.recap_by_id != user.id):
        _clear_recap(row)

    # Fields. completed -> active reopens the card and clears the end time.
    row.state = update.state
    row.started_at = update.started_at
    row.ended_at = update.ended_at
    row.turns = update.turns
    if update.harness:
        row.harness = update.harness
    if update.repo:
        row.repo = update.repo
    row.purpose = update.purpose
    row.last_event_at = update.updated_at

    # Start: Plane learns the binding with the first snapshot, whatever its state.
    bound_now = row.first_webhook_at is None
    if bound_now:
        row.first_webhook_at = timezone.now()
    row.save()
    return ApplyResult(STORED, row, bound_now)


def store_recap(workspace, issue, session_id, caller, text, recap_at):
    """Store the recap; return True when it was stored, False when a newer one is kept.

    Raises :class:`RecapForbidden` or :class:`RecapConflict`.
    """
    row, created = _locked_session(workspace, issue, session_id)
    moves_issue = False
    if not created:
        if row.first_webhook_at is not None:
            if row.issue_id != issue.id:
                raise RecapConflict()
            if row.user_id != caller.id:
                raise RecapForbidden()
        else:
            if row.recap_by_id != caller.id:
                raise RecapForbidden()
            moves_issue = row.issue_id != issue.id
    # An older recap changes nothing, not even the task of a recap-only row: compare before any write.
    if row.recap_at is not None and recap_at < row.recap_at:
        return False
    if moves_issue:
        # Same author, and the pane's task as Paseo knows it now.
        row.issue = issue
        row.project_id = issue.project_id
        _clear_recap(row)
    row.recap = text
    row.recap_at = recap_at
    row.recap_by = caller
    row.save()
    return True
