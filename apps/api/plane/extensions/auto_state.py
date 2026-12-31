# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Automatic state changes: In Progress when a session binds to a work item, Done when every merge request is settled.

The change is a normal state change made by a per-workspace automation user
named "Plane" (the activity feed, notifications and webhooks see it like any
other change). The state is written inside the caller's transaction. The
activity tasks are enqueued after commit; a row whose enqueue failed keeps
its dispatch timestamps empty and a beat task sends what is missing.
"""

# Python imports
import json
import logging
from datetime import timedelta
from urllib.parse import urlparse

# Django imports
from django.conf import settings
from django.contrib.auth.hashers import make_password
from django.core.serializers.json import DjangoJSONEncoder
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

# Module imports
from plane.api.serializers import IssueSerializer
from plane.bgtasks.issue_activities_task import issue_activity
from plane.bgtasks.webhook_task import model_activity
from plane.db.models import (
    MergeRequestState,
    State,
    User,
    WorkItemAutoStateChange,
    WorkItemMergeRequest,
    WorkItemAutoStateReason,
    WorkspaceAutomationSetting,
)
from plane.db.models.user import BotTypeEnum
from plane.db.models.state import StateGroup

logger = logging.getLogger("plane.extensions.auto_state")

# A row waits this long before the beat task takes it, so the normal after-commit path goes first.
RETRY_AFTER = timedelta(minutes=1)


def switch_is_on(workspace):
    setting = WorkspaceAutomationSetting.objects.filter(workspace=workspace).first()
    return bool(setting and setting.auto_change_task_state)


def target_state(project_id, group=StateGroup.STARTED.value):
    """The project's non-triage state of ``group`` (started by default) with the lowest sequence, or None."""
    return (
        State.objects.filter(
            project_id=project_id,
            group=group,
            is_triage=False,
            deleted_at__isnull=True,
        )
        .order_by("sequence")
        .first()
    )


def automation_bot(workspace):
    """The "Plane" user that is the actor of automatic changes; created on first use.

    It has no workspace membership. The unique username makes a concurrent
    create fail; the loser reads the winner's row.
    """
    username = f"automation_bot_{workspace.id}"
    bot = User.objects.filter(username=username).first()
    if bot is not None:
        return bot
    host = urlparse(settings.WEB_URL or "").hostname or "plane.local"
    try:
        with transaction.atomic():
            bot, _ = User.objects.get_or_create(
                username=username,
                defaults={
                    "email": f"{username}@{host}",
                    "display_name": "Plane",
                    "first_name": "Plane",
                    "last_name": "",
                    "is_bot": True,
                    "bot_type": BotTypeEnum.AUTOMATION,
                    "password": make_password(None),
                    "is_password_autoset": True,
                },
            )
    except IntegrityError:
        bot = User.objects.get(username=username)
    return bot


def _change_state(workspace, issue, target, reason, session=None):
    """Move ``issue`` to ``target`` as the automation bot and record the change. The issue row is locked."""
    bot = automation_bot(workspace)
    from_state = issue.state
    current_instance = json.dumps(IssueSerializer(issue).data, cls=DjangoJSONEncoder)
    issue.state = target
    issue.updated_by = bot
    issue.save(update_fields=["state", "updated_by", "updated_at"], disable_auto_set_user=True)
    change = WorkItemAutoStateChange.objects.create(
        project_id=issue.project_id,
        issue=issue,
        session=session,
        reason=reason,
        from_state=from_state,
        to_state=target,
        to_state_name=target.name,
        current_instance=current_instance,
        actor=bot,
    )
    change_id = change.id
    transaction.on_commit(lambda: dispatch_activity(change_id))
    return change


def on_session_bound(workspace, issue, session):
    """Move ``issue`` to In Progress when the switch is on. Call with the issue row locked."""
    if issue.archived_at is not None or issue.project.archived_at is not None:
        return None
    if not switch_is_on(workspace):
        return None
    target = target_state(issue.project_id)
    if target is None or issue.state_id == target.id:
        return None
    return _change_state(workspace, issue, target, WorkItemAutoStateReason.SESSION_STARTED, session)


def on_merge_requests_settled(workspace, issue):
    """Move ``issue`` to Done when every linked merge request is merged or closed and one is merged.

    Call with the issue row locked. Closed requests alone never move the task: work
    that was abandoned is not done. A task that is already completed or
    cancelled is never moved, so a new merge request on a Done task leaves it Done.
    """
    if issue.archived_at is not None or issue.project.archived_at is not None:
        return None
    if not switch_is_on(workspace):
        return None
    if issue.state is not None and issue.state.group in (StateGroup.COMPLETED.value, StateGroup.CANCELLED.value):
        return None
    requests = WorkItemMergeRequest.objects.filter(workspace=workspace, issue=issue)
    if (
        not requests.filter(state=MergeRequestState.MERGED).exists()
        or requests.filter(state=MergeRequestState.OPEN).exists()
    ):
        return None
    target = target_state(issue.project_id, StateGroup.COMPLETED.value)
    if target is None:
        return None
    return _change_state(workspace, issue, target, WorkItemAutoStateReason.MERGE_REQUESTS_DONE)


def _claim(change_id, field):
    """Claim one side effect of a change. Returns True for the single caller that wins the claim."""
    return (
        WorkItemAutoStateChange.objects.filter(pk=change_id, **{f"{field}__isnull": True}).update(
            **{field: timezone.now()}
        )
        == 1
    )


def _release(change_id, field):
    WorkItemAutoStateChange.objects.filter(pk=change_id).update(**{field: None})


def dispatch_activity(change_id):
    """Enqueue the activity task and the webhook task of one change, each claimed on its own.

    A claim is taken before the enqueue, so two dispatchers never send the same
    effect. A failed enqueue releases only its own claim, so a retry sends only
    what is missing. The serialized issue uses the key ``state``, so the webhook
    task finds the changed value.
    """
    change = WorkItemAutoStateChange.objects.select_related("workspace").filter(pk=change_id).first()
    if change is None:
        return False
    requested = {"state": str(change.to_state_id)}
    sent = True

    if _claim(change_id, "activity_dispatched_at"):
        try:
            issue_activity.delay(
                type="issue.activity.updated",
                requested_data=json.dumps(requested),
                current_instance=change.current_instance,
                issue_id=str(change.issue_id),
                actor_id=str(change.actor_id),
                project_id=str(change.project_id),
                epoch=int(change.created_at.timestamp()),
                notification=True,
                origin=settings.WEB_URL,
            )
        except Exception:
            logger.exception("auto state activity enqueue failed: %s", change_id)
            _release(change_id, "activity_dispatched_at")
            sent = False

    if _claim(change_id, "webhook_dispatched_at"):
        try:
            model_activity.delay(
                model_name="issue",
                model_id=str(change.issue_id),
                requested_data=requested,
                current_instance=change.current_instance,
                actor_id=str(change.actor_id),
                slug=change.workspace.slug,
                origin=settings.WEB_URL,
            )
        except Exception:
            logger.exception("auto state webhook enqueue failed: %s", change_id)
            _release(change_id, "webhook_dispatched_at")
            sent = False
    return sent


def dispatch_pending():
    """Send the activity of changes whose enqueue failed; used by the beat task."""
    cutoff = timezone.now() - RETRY_AFTER
    ids = list(
        WorkItemAutoStateChange.objects.filter(created_at__lt=cutoff)
        .filter(Q(activity_dispatched_at__isnull=True) | Q(webhook_dispatched_at__isnull=True))
        .values_list("id", flat=True)[:100]
    )
    return sum(1 for change_id in ids if dispatch_activity(change_id))
