# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Agent sessions reported by Agent-Memory for a work item, and the automatic
state changes they cause."""

# Django imports
from django.conf import settings
from django.db import models
from django.db.models import Q

# Module imports
from .project import ProjectBaseModel


class WorkItemSessionState(models.TextChoices):
    ACTIVE = "active", "Active"
    IDLE = "idle", "Idle"
    COMPLETED = "completed", "Completed"


class WorkItemSession(ProjectBaseModel):
    """One card on the work item timeline, one row per agent session."""

    issue = models.ForeignKey("db.Issue", on_delete=models.CASCADE, related_name="agent_sessions")
    session_id = models.CharField(max_length=255)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    user_vtc_id = models.CharField(max_length=255, blank=True, default="")
    user_email = models.CharField(max_length=255, blank=True, default="")
    user_name = models.CharField(max_length=255, blank=True, default="")
    harness = models.CharField(max_length=64, blank=True, default="")
    repo = models.CharField(max_length=512, blank=True, default="")
    purpose = models.CharField(max_length=32, default="implement")
    state = models.CharField(max_length=16, choices=WorkItemSessionState.choices, null=True, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    turns = models.PositiveIntegerField(null=True, blank=True)
    # Set by the first session webhook. A recap can create the row earlier, so
    # the row insert is not the moment Plane learns the session is bound.
    first_webhook_at = models.DateTimeField(null=True, blank=True)
    # session.updated_at of the applied snapshot; older snapshots are dropped.
    last_event_at = models.DateTimeField(null=True, blank=True)
    recap = models.TextField(blank=True, default="")
    recap_at = models.DateTimeField(null=True, blank=True)
    recap_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    class Meta:
        verbose_name = "Work Item Session"
        verbose_name_plural = "Work Item Sessions"
        db_table = "work_item_sessions"
        ordering = ("started_at",)
        constraints = [
            models.UniqueConstraint(
                fields=["workspace", "session_id"],
                condition=Q(deleted_at__isnull=True),
                name="work_item_session_unique_workspace_session",
            )
        ]
        indexes = [models.Index(fields=["issue", "started_at"], name="work_item_session_issue_idx")]

    def __str__(self):
        return f"session {self.session_id} on {self.issue_id}"


class WorkItemAutoStateReason(models.TextChoices):
    SESSION_STARTED = "session_started", "Session started"
    MERGE_REQUESTS_DONE = "merge_requests_done", "Merge requests done"


class WorkItemAutoStateChange(ProjectBaseModel):
    """A state change made by automation, shown as its own timeline row."""

    issue = models.ForeignKey("db.Issue", on_delete=models.CASCADE, related_name="auto_state_changes")
    session = models.ForeignKey(WorkItemSession, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    reason = models.CharField(max_length=32, choices=WorkItemAutoStateReason.choices)
    from_state = models.ForeignKey("db.State", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    to_state = models.ForeignKey("db.State", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    to_state_name = models.CharField(max_length=255)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    # Issue JSON before the change; the activity task needs it to diff.
    current_instance = models.TextField()
    # Each side effect is claimed before it is enqueued, so two dispatchers never send the same one.
    # Null means not sent (or released after a failed enqueue); a beat task sends what is missing.
    activity_dispatched_at = models.DateTimeField(null=True, blank=True)
    webhook_dispatched_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = "Work Item Auto State Change"
        verbose_name_plural = "Work Item Auto State Changes"
        db_table = "work_item_auto_state_changes"
        ordering = ("created_at",)
        indexes = [
            models.Index(fields=["issue", "created_at"], name="wi_auto_state_issue_idx"),
            models.Index(
                fields=["created_at"],
                name="wi_auto_state_pending_idx",
                condition=Q(activity_dispatched_at__isnull=True) | Q(webhook_dispatched_at__isnull=True),
            ),
        ]

    def __str__(self):
        return f"auto state change of {self.issue_id}"
