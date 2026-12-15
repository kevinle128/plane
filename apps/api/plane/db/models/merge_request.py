# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Merge requests and pull requests reported by Git Event Hub, and their events.

Both models inherit ``BaseModel`` and not ``ProjectBaseModel``: a merge request
whose branch holds no task key belongs to no project, but its events are still
stored so the settings page can list them as Unlinked.
"""

# Django imports
from django.db import models
from django.db.models import Q

# Module imports
from .base import BaseModel


class MergeRequestState(models.TextChoices):
    OPEN = "open", "Open"
    MERGED = "merged", "Merged"
    CLOSED = "closed", "Closed"


class WorkItemMergeRequest(BaseModel):
    """One merge request per workspace, provider, repository and number."""

    workspace = models.ForeignKey("db.Workspace", on_delete=models.CASCADE, related_name="merge_requests")
    project = models.ForeignKey("db.Project", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    issue = models.ForeignKey(
        "db.Issue", on_delete=models.SET_NULL, null=True, blank=True, related_name="merge_requests"
    )
    provider = models.CharField(max_length=16)
    repo = models.CharField(max_length=512)
    number = models.PositiveIntegerField()
    url = models.CharField(max_length=2048, blank=True, default="")
    title = models.CharField(max_length=512, blank=True, default="")
    branch = models.CharField(max_length=255, blank=True, default="")
    draft = models.BooleanField(default=False)
    state = models.CharField(max_length=16, choices=MergeRequestState.choices, default=MergeRequestState.OPEN)
    conflict = models.BooleanField(default=False)
    pipeline_status = models.CharField(max_length=16, blank=True, default="")
    pipeline_url = models.CharField(max_length=2048, blank=True, default="")
    pipeline_at = models.DateTimeField(null=True, blank=True)
    head_sha = models.CharField(max_length=64, blank=True, default="")
    # When ``head_sha`` was last set by an event; an older event never moves the head back.
    head_at = models.DateTimeField(null=True, blank=True)
    # The head that the latest finished pipeline run checked.
    pipeline_sha = models.CharField(max_length=64, blank=True, default="")
    # The latest OCR chain result (passed, needs_person, failed) and the head it applies to.
    ocr_result = models.CharField(max_length=16, blank=True, default="")
    ocr_sha = models.CharField(max_length=64, blank=True, default="")
    ocr_at = models.DateTimeField(null=True, blank=True)
    opened_at = models.DateTimeField(null=True, blank=True)
    merged_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = "Work Item Merge Request"
        verbose_name_plural = "Work Item Merge Requests"
        db_table = "work_item_merge_requests"
        ordering = ("created_at",)
        constraints = [
            models.UniqueConstraint(
                fields=["workspace", "provider", "repo", "number"],
                condition=Q(deleted_at__isnull=True),
                name="work_item_merge_request_unique_per_repo",
            )
        ]
        indexes = [models.Index(fields=["issue", "state"], name="work_item_mr_issue_state_idx")]

    def __str__(self):
        return f"{self.repo}!{self.number}"


class WorkItemMergeRequestEvent(BaseModel):
    """One event of the hub; ``event_id`` is the hub's id and never repeats in a workspace."""

    workspace = models.ForeignKey("db.Workspace", on_delete=models.CASCADE, related_name="merge_request_events")
    merge_request = models.ForeignKey(WorkItemMergeRequest, on_delete=models.CASCADE, related_name="events")
    event_id = models.CharField(max_length=255)
    kind = models.CharField(max_length=32)
    occurred_at = models.DateTimeField()
    actor = models.CharField(max_length=255, blank=True, default="")
    data = models.JSONField(default=dict, blank=True)

    class Meta:
        verbose_name = "Work Item Merge Request Event"
        verbose_name_plural = "Work Item Merge Request Events"
        db_table = "work_item_merge_request_events"
        ordering = ("occurred_at", "created_at")
        constraints = [
            models.UniqueConstraint(
                fields=["workspace", "event_id"],
                condition=Q(deleted_at__isnull=True),
                name="work_item_merge_request_event_unique_event",
            )
        ]
        indexes = [
            models.Index(fields=["merge_request", "occurred_at"], name="work_item_mr_event_mr_idx"),
            models.Index(fields=["workspace", "-occurred_at"], name="work_item_mr_event_ws_idx"),
        ]

    def __str__(self):
        return f"{self.kind} {self.event_id}"
