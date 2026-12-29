# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Per-workspace extensions (Agent-Memory, Git Event Hub, OCR and Layerly) and their webhook bookkeeping.

``admin_key`` and ``webhook_secret`` hold Fernet ciphertext from ``encrypt_data``.
They are never serialized; see ``plane/app/serializers/extension.py``.
"""

# Django imports
from django.conf import settings
from django.db import models
from django.db.models import Q

# Module imports
from .base import BaseModel


class WorkspaceExtensionKind(models.TextChoices):
    AGENT_MEMORY = "agent_memory", "Agent-Memory"
    GIT_EVENT_HUB = "git_event_hub", "Git Event Hub"
    OCR = "ocr", "OCR"
    LAYERLY = "layerly", "Layerly"


class WorkspaceExtensionStatus(models.TextChoices):
    REGISTERED = "registered", "Webhook registered"
    DISABLED = "disabled", "Disabled"


class WorkspaceExtension(BaseModel):
    """One connection to an outside system per workspace and kind."""

    workspace = models.ForeignKey("db.Workspace", on_delete=models.CASCADE, related_name="extensions")
    kind = models.CharField(max_length=32, choices=WorkspaceExtensionKind.choices)
    base_url = models.CharField(max_length=2048, blank=True, default="")
    admin_key = models.TextField(blank=True, default="")
    webhook_secret = models.TextField(blank=True, default="")
    remote_webhook_id = models.CharField(max_length=255, blank=True, default="")
    config = models.JSONField(default=dict, blank=True)
    status = models.CharField(
        max_length=32,
        choices=WorkspaceExtensionStatus.choices,
        default=WorkspaceExtensionStatus.DISABLED,
    )
    enabled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    enabled_at = models.DateTimeField(null=True, blank=True)
    last_error = models.CharField(max_length=64, blank=True, default="")

    class Meta:
        verbose_name = "Workspace Extension"
        verbose_name_plural = "Workspace Extensions"
        db_table = "workspace_extensions"
        ordering = ("kind",)
        constraints = [
            models.UniqueConstraint(
                fields=["workspace", "kind"],
                condition=Q(deleted_at__isnull=True),
                name="workspace_extension_unique_workspace_kind",
            )
        ]
        indexes = [models.Index(fields=["kind", "status"], name="workspace_ext_kind_status_idx")]

    def __str__(self):
        return f"{self.kind} extension of {self.workspace_id}"


class WorkspaceAutomationSetting(BaseModel):
    """Workspace-wide automation switches."""

    workspace = models.OneToOneField("db.Workspace", on_delete=models.CASCADE, related_name="automation_setting")
    auto_change_task_state = models.BooleanField(default=False)

    class Meta:
        verbose_name = "Workspace Automation Setting"
        verbose_name_plural = "Workspace Automation Settings"
        db_table = "workspace_automation_settings"

    def __str__(self):
        return f"automation settings of {self.workspace_id}"


class ExtensionWebhookDelivery(BaseModel):
    """Event ids already received, so a repeated delivery changes nothing."""

    extension = models.ForeignKey(WorkspaceExtension, on_delete=models.CASCADE, related_name="deliveries")
    event_id = models.CharField(max_length=255)

    class Meta:
        verbose_name = "Extension Webhook Delivery"
        verbose_name_plural = "Extension Webhook Deliveries"
        db_table = "extension_webhook_deliveries"
        constraints = [
            models.UniqueConstraint(
                fields=["extension", "event_id"],
                name="extension_webhook_delivery_unique_event",
            )
        ]

    def __str__(self):
        return f"{self.event_id} for {self.extension_id}"
