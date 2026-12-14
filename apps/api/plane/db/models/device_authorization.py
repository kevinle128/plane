# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

# Django imports
from django.conf import settings
from django.db import models

# Module imports
from .base import BaseModel


class DeviceAuthorizationStatus(models.TextChoices):
    PENDING = "pending", "Pending"
    APPROVED = "approved", "Approved"
    DENIED = "denied", "Denied"
    CONSUMED = "consumed", "Consumed"


class DeviceAuthorization(BaseModel):
    """A device sign-in grant (RFC 8628).

    The device code is stored only as a SHA-256 hash. The API token is created
    when the device redeems an approved grant, so an abandoned grant leaves no
    credential behind.
    """

    device_code_hash = models.CharField(max_length=64, unique=True)
    user_code = models.CharField(max_length=9, unique=True)
    client_name = models.CharField(max_length=64, default="Paseo")
    status = models.CharField(
        max_length=16,
        choices=DeviceAuthorizationStatus.choices,
        default=DeviceAuthorizationStatus.PENDING,
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="device_authorizations",
    )
    api_token = models.ForeignKey(
        "db.APIToken",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="device_authorizations",
    )
    expires_at = models.DateTimeField()
    interval = models.PositiveSmallIntegerField(default=5)
    last_polled_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = "Device Authorization"
        verbose_name_plural = "Device Authorizations"
        db_table = "device_authorizations"
        ordering = ("-created_at",)

    def __str__(self):
        return f"{self.client_name} {self.status}"
