# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Links from a work item to scenes and PSD files in Layerly."""

# Django imports
from django.db import models
from django.db.models import Q

# Module imports
from .project import ProjectBaseModel


class LayerlyLinkKind(models.TextChoices):
    SCENE = "scene", "Scene"
    PSD = "psd", "PSD"


class WorkItemLayerlyLink(ProjectBaseModel):
    """Kept apart from the ordinary work item links, whose metadata and rows other code rewrites."""

    issue = models.ForeignKey("db.Issue", on_delete=models.CASCADE, related_name="layerly_links")
    url = models.CharField(max_length=2048)
    name = models.CharField(max_length=255)
    kind = models.CharField(max_length=16, choices=LayerlyLinkKind.choices)

    class Meta:
        verbose_name = "Work Item Layerly Link"
        verbose_name_plural = "Work Item Layerly Links"
        db_table = "work_item_layerly_links"
        ordering = ("created_at",)
        constraints = [
            models.UniqueConstraint(
                fields=["issue", "url"],
                condition=Q(deleted_at__isnull=True),
                name="work_item_layerly_link_unique_issue_url",
            )
        ]

    def __str__(self):
        return f"{self.kind} link on {self.issue_id}"
