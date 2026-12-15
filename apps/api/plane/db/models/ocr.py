# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""OCR review chains of a merge request, their steps, and every OCR delivery.

Models inherit ``BaseModel`` and not ``ProjectBaseModel``: a merge request whose
branch holds no task key belongs to no project, but its deliveries are still
stored so the settings page can list them as Unlinked.
"""

# Django imports
from django.db import models
from django.db.models import Q

# Module imports
from .base import BaseModel


class OcrRunResult(models.TextChoices):
    PASSED = "passed", "Passed"
    NEEDS_PERSON = "needs_person", "Needs person"
    FAILED = "failed", "Failed"


class OcrStepKind(models.TextChoices):
    REVIEW = "review", "Review"
    FIX = "fix", "Fix"


class OcrStepStatus(models.TextChoices):
    RUNNING = "running", "Running"
    DONE = "done", "Done"
    FAILED = "failed", "Failed"
    TIMED_OUT = "timed_out", "Timed out"


class WorkItemOcrRun(BaseModel):
    """One OCR chain on a merge request. ``result`` is empty while the chain runs."""

    workspace = models.ForeignKey("db.Workspace", on_delete=models.CASCADE, related_name="ocr_runs")
    merge_request = models.ForeignKey("db.WorkItemMergeRequest", on_delete=models.CASCADE, related_name="ocr_runs")
    chain_id = models.CharField(max_length=64)
    rounds = models.PositiveIntegerField(default=0)
    max_rounds = models.PositiveIntegerField(default=0)
    result = models.CharField(max_length=16, choices=OcrRunResult.choices, blank=True, default="")
    reason = models.CharField(max_length=512, blank=True, default="")
    head_sha = models.CharField(max_length=64, blank=True, default="")
    started_at = models.DateTimeField()
    finished_at = models.DateTimeField(null=True, blank=True)
    # Time of the ``chain.finished`` event that set the result; an older one never overwrites it.
    result_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = "Work Item OCR Run"
        verbose_name_plural = "Work Item OCR Runs"
        db_table = "work_item_ocr_runs"
        ordering = ("started_at", "created_at")
        constraints = [
            models.UniqueConstraint(
                fields=["merge_request", "chain_id"],
                condition=Q(deleted_at__isnull=True),
                name="work_item_ocr_run_unique_chain",
            )
        ]

    def __str__(self):
        return f"ocr chain {self.chain_id}"


class WorkItemOcrStep(BaseModel):
    """One Review or Fix step of a round. Each step is one OCR session."""

    run = models.ForeignKey(WorkItemOcrRun, on_delete=models.CASCADE, related_name="steps")
    round = models.PositiveIntegerField()
    step = models.CharField(max_length=8, choices=OcrStepKind.choices)
    harness = models.CharField(max_length=64, blank=True, default="")
    # The first session id of the CLI run and the list of all ids of the step.
    session_id = models.CharField(max_length=255, blank=True, default="")
    session_ids = models.JSONField(default=list, blank=True)
    status = models.CharField(max_length=16, choices=OcrStepStatus.choices, default=OcrStepStatus.RUNNING)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    findings = models.PositiveIntegerField(null=True, blank=True)
    fixed = models.PositiveIntegerField(null=True, blank=True)
    commit_sha = models.CharField(max_length=64, blank=True, default="")
    commit_url = models.CharField(max_length=2048, blank=True, default="")
    report_only = models.BooleanField(default=False)

    class Meta:
        verbose_name = "Work Item OCR Step"
        verbose_name_plural = "Work Item OCR Steps"
        db_table = "work_item_ocr_steps"
        ordering = ("round", "step")
        constraints = [
            models.UniqueConstraint(
                fields=["run", "round", "step"],
                condition=Q(deleted_at__isnull=True),
                name="work_item_ocr_step_unique_step",
            )
        ]

    def __str__(self):
        return f"round {self.round} {self.step}"


class WorkItemOcrEvent(BaseModel):
    """One delivery of OCR, stored whether or not it links to a task."""

    workspace = models.ForeignKey("db.Workspace", on_delete=models.CASCADE, related_name="ocr_events")
    merge_request = models.ForeignKey(
        "db.WorkItemMergeRequest", on_delete=models.SET_NULL, null=True, blank=True, related_name="ocr_events"
    )
    provider = models.CharField(max_length=16)
    repo = models.CharField(max_length=512)
    number = models.PositiveIntegerField()
    branch = models.CharField(max_length=255, blank=True, default="")
    event_id = models.CharField(max_length=255)
    kind = models.CharField(max_length=32)
    occurred_at = models.DateTimeField()
    data = models.JSONField(default=dict, blank=True)

    class Meta:
        verbose_name = "Work Item OCR Event"
        verbose_name_plural = "Work Item OCR Events"
        db_table = "work_item_ocr_events"
        ordering = ("occurred_at", "created_at")
        constraints = [
            models.UniqueConstraint(
                fields=["workspace", "event_id"],
                condition=Q(deleted_at__isnull=True),
                name="work_item_ocr_event_unique_event",
            )
        ]
        indexes = [models.Index(fields=["workspace", "-occurred_at"], name="work_item_ocr_event_ws_idx")]

    def __str__(self):
        return f"{self.kind} {self.event_id}"
