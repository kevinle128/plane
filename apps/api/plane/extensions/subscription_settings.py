# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Save and Disable rules of an extension that registers a webhook subscription.

Git Event Hub and OCR follow the same rules; each builds one
:class:`SubscriptionService` with its own names. Views stay thin.

Save and Disable of one workspace run one at a time under the per-workspace
advisory lock, remote calls included. The workspace is a consumer of the remote
system named ``plane:<netloc of WEB_URL>:<workspace slug>``; the remote system
keeps one subscription per consumer, so a Save is an upsert.
"""

import logging
import re
import secrets
from urllib.parse import urlsplit

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from plane.db.models import WorkspaceExtension, WorkspaceExtensionStatus
from plane.extensions.agent_memory_settings import MAX_WEBHOOK_URL_LENGTH
from plane.extensions.common import ExtensionError, workspace_lock
from plane.license.utils.encryption import decrypt_data, encrypt_data

CONSUMER_PATTERN = re.compile(r"^[a-zA-Z0-9._:-]{1,128}$")


class SubscriptionService:
    """The rules of one extension.

    ``client`` is the module of the remote client (it has ``check_admin``,
    ``put_subscription``, ``delete_subscription``, ``validate_base_url``) and
    ``error`` its error class. ``providers`` is ``None`` for a system that has no
    providers. ``base_setting`` names the Django setting that holds the webhook base.
    """

    def __init__(self, *, kind, prefix, client, error, kinds, providers, webhook_path, base_setting, logger_name):
        self.kind = kind
        self.prefix = prefix
        self.client = client
        self.error = error
        self.kinds = kinds
        self.providers = providers
        self.webhook_path = webhook_path
        self.base_setting = base_setting
        self.label = prefix.replace("_", "-")
        self.logger = logging.getLogger(logger_name)

    def error_status(self, code):
        """HTTP status for a remote error code."""
        return 502 if code in (f"{self.prefix}_unreachable", f"{self.prefix}_timeout", f"{self.prefix}_error") else 400

    def get_extension(self, workspace):
        return WorkspaceExtension.objects.filter(workspace=workspace, kind=self.kind).first()

    def plane_netloc(self):
        parts = urlsplit(settings.WEB_URL or "")
        if not parts.scheme or not parts.netloc:
            raise ExtensionError(f"{self.prefix}_save_failed", 500)
        return parts.netloc

    def consumer_id(self, workspace):
        """The consumer name of the workspace, without a scheme. The remote system refuses names outside its pattern."""
        consumer = f"plane:{self.plane_netloc()}:{workspace.slug}"
        if not CONSUMER_PATTERN.match(consumer):
            raise ExtensionError(f"{self.prefix}_consumer_invalid", 400)
        return consumer

    def default_webhook_url(self, workspace):
        """The address the remote system posts to: the setting (a cluster address) or the public origin + slug."""
        base = (getattr(settings, self.base_setting, "") or "").strip()
        if not base:
            parts = urlsplit(settings.WEB_URL or "")
            base = f"{parts.scheme}://{parts.netloc}{self.webhook_path}"
        return f"{base.rstrip('/')}/{workspace.slug}/"

    def webhook_url(self, row, workspace):
        """The address of the workspace, or the default."""
        stored = ((row.config or {}).get("webhook_url") if row is not None else "") or ""
        return stored or self.default_webhook_url(workspace)

    def _checked_webhook_url(self, value):
        """An empty value means the default. Anything else must be an absolute http or https URL."""
        value = (value or "").strip()
        if not value:
            return ""
        invalid = ExtensionError(f"{self.prefix}_webhook_url_invalid", 400)
        if len(value) > MAX_WEBHOOK_URL_LENGTH or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in value):
            raise invalid
        try:
            parts = urlsplit(value)
            hostname = parts.hostname
            parts.port  # noqa: B018 - raises ValueError on a bad port
        except ValueError:
            raise invalid
        if parts.scheme not in ("http", "https") or not hostname:
            raise invalid
        # No credentials in the address: it is stored in plain text and shown to workspace members.
        if parts.username is not None or parts.password is not None or parts.fragment:
            raise invalid
        return value

    @staticmethod
    def _checked_choices(value, allowed, code):
        if not isinstance(value, list) or not value or not all(isinstance(item, str) for item in value):
            raise ExtensionError(code, 400)
        if any(item not in allowed for item in value):
            raise ExtensionError(code, 400)
        # Keep the order of the list the admin sent; drop repeats.
        return list(dict.fromkeys(value))

    def _checked_base_url(self, base_url):
        try:
            return self.client.validate_base_url(base_url)
        except self.error as error:
            raise ExtensionError(error.code, self.error_status(error.code))

    @staticmethod
    def resolve_key(row, base_url, supplied):
        """The key typed by the admin, or the stored one when ``base_url`` is unchanged."""
        if isinstance(supplied, str) and supplied.strip():
            return supplied.strip()
        if row is not None and row.admin_key and row.base_url == base_url:
            stored = decrypt_data(row.admin_key)
            if stored:
                return stored
        raise ExtensionError("admin_key_required", 400)

    def _log_failure(self, step, error):
        # Only the fixed code is logged: remote error text can echo a submitted key or secret.
        self.logger.warning("%s %s failed: %s", self.label, step, error.code)

    def _set_pending(self, workspace, secret_cipher):
        """Record the secret of the registration that is about to start (encrypted).

        The remote system can deliver an event as soon as it has the new secret,
        before Plane commits it. The receiver checks the pending secret too and
        answers a retryable status while the Save runs, so that first delivery is not lost.
        """
        with transaction.atomic():
            row = WorkspaceExtension.objects.select_for_update().filter(workspace=workspace, kind=self.kind).first()
            if row is None:
                row = WorkspaceExtension(workspace=workspace, kind=self.kind)
            row.config = {**(row.config or {}), "pending": {"secret": secret_cipher}}
            row.save()

    def _clear_pending(self, workspace):
        """Drop the pending secret; delete a row that only existed for it."""
        try:
            with transaction.atomic():
                row = WorkspaceExtension.objects.select_for_update().filter(workspace=workspace, kind=self.kind).first()
                if row is None:
                    return
                config = {key: value for key, value in (row.config or {}).items() if key != "pending"}
                if not config and not row.base_url and not row.admin_key:
                    row.delete()
                    return
                row.config = config
                row.save()
        except Exception as error:
            self.logger.error("%s: clearing the pending secret failed: %s", self.label, type(error).__name__)

    def _delete_quietly(self, base_url, key, consumer):
        try:
            self.client.delete_subscription(base_url, key, consumer)
        except self.error as error:
            self._log_failure("delete", error)

    def save(self, workspace, user, base_url, supplied_key, kinds, providers=None, webhook_address=""):
        """Check the key, upsert the subscription and store the connection. Returns the row.

        ``webhook_address`` is the address the remote system posts to; empty means the default.
        """
        base_url = self._checked_base_url(base_url)
        webhook_address = self._checked_webhook_url(webhook_address)
        kinds = self._checked_choices(kinds, self.kinds, f"{self.prefix}_kinds_invalid")
        if self.providers is not None:
            providers = self._checked_choices(providers, self.providers, f"{self.prefix}_providers_invalid")
        consumer = self.consumer_id(workspace)
        default_url = self.default_webhook_url(workspace)
        if webhook_address == default_url:
            # The form shows the default; storing it would hide a later change of the default.
            webhook_address = ""
        url = webhook_address or default_url

        with workspace_lock(workspace):
            row = self.get_extension(workspace)
            key = self.resolve_key(row, base_url, supplied_key)
            try:
                self.client.check_admin(base_url, key)
            except self.error as error:
                self._log_failure("check", error)
                raise ExtensionError(error.code, self.error_status(error.code))

            registered = row is not None and row.status == WorkspaceExtensionStatus.REGISTERED
            reuse_secret = registered and row.base_url == base_url and bool(decrypt_data(row.webhook_secret))
            secret = decrypt_data(row.webhook_secret) if reuse_secret else secrets.token_urlsafe(32)
            key_cipher = encrypt_data(key)
            secret_cipher = row.webhook_secret if reuse_secret else encrypt_data(secret)
            if not key_cipher or not secret_cipher:
                self.logger.error("%s save: encryption failed", self.label)
                raise ExtensionError(f"{self.prefix}_save_failed", 500)

            old = None
            if registered and row.base_url != base_url:
                old = (row.base_url, decrypt_data(row.admin_key), row.remote_webhook_id or consumer)

            if not reuse_secret:
                try:
                    self._set_pending(workspace, secret_cipher)
                except Exception as error:
                    self.logger.error(
                        "%s save: recording the pending secret failed: %s", self.label, type(error).__name__
                    )
                    raise ExtensionError(f"{self.prefix}_save_failed", 500)

            try:
                options = {} if self.providers is None else {"providers": providers}
                self.client.put_subscription(base_url, key, consumer, url=url, secret=secret, kinds=kinds, **options)
            except self.error as error:
                self._log_failure("register", error)
                self._clear_pending(workspace)
                raise ExtensionError(error.code, self.error_status(error.code))

            try:
                with transaction.atomic():
                    row = (
                        WorkspaceExtension.objects.select_for_update()
                        .filter(workspace=workspace, kind=self.kind)
                        .first()
                    )
                    if row is None:
                        row = WorkspaceExtension(workspace=workspace, kind=self.kind)
                    row.base_url = base_url
                    row.admin_key = key_cipher
                    row.webhook_secret = secret_cipher
                    row.remote_webhook_id = consumer
                    row.config = (
                        {"kinds": kinds} if self.providers is None else {"kinds": kinds, "providers": providers}
                    )
                    if webhook_address:
                        row.config["webhook_url"] = webhook_address
                    row.status = WorkspaceExtensionStatus.REGISTERED
                    row.enabled_by = user
                    row.enabled_at = timezone.now()
                    row.last_error = ""
                    row.save()
            except Exception as error:
                self.logger.error("%s save: local commit failed: %s", self.label, type(error).__name__)
                if not reuse_secret:
                    # The remote system signs with a secret Plane did not store.
                    self._delete_quietly(base_url, key, consumer)
                    self._clear_pending(workspace)
                raise ExtensionError(f"{self.prefix}_save_failed", 500)

            if old is not None and old[1]:
                self._delete_quietly(*old)
            return row

    def _clear_connection(self, workspace):
        """Mark the extension disabled and drop its key and secret. Keeps the URL and the choices."""
        try:
            with transaction.atomic():
                row = WorkspaceExtension.objects.select_for_update().filter(workspace=workspace, kind=self.kind).first()
                if row is None:
                    return None
                row.admin_key = ""
                row.webhook_secret = ""
                row.remote_webhook_id = ""
                row.config = {key: value for key, value in (row.config or {}).items() if key != "pending"}
                row.status = WorkspaceExtensionStatus.DISABLED
                row.save()
                return row
        except Exception as error:
            self.logger.error("%s: clearing the connection failed: %s", self.label, type(error).__name__)
            return None

    def disable(self, workspace):
        """Delete the subscription remotely and always clear the key and secret locally.

        The key is not revoked. Returns ``(row, remote_errors)``; ``row`` is ``None``
        when the extension was never saved.
        """
        with workspace_lock(workspace):
            row = self.get_extension(workspace)
            if row is None:
                return None, []
            remote_errors = []
            key = decrypt_data(row.admin_key)
            consumer = row.remote_webhook_id
            if consumer:
                if not key:
                    remote_errors.append(f"{self.prefix}_error")
                else:
                    try:
                        self.client.delete_subscription(row.base_url, key, consumer)
                    except self.error as error:
                        self._log_failure("disable", error)
                        remote_errors.append(error.code)
            cleared = self._clear_connection(workspace)
            if cleared is None:
                raise ExtensionError(f"{self.prefix}_save_failed", 500)
            return cleared, remote_errors
