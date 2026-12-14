# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Save and Disable rules of the Git Event Hub extension. Views stay thin.

Save and Disable of one workspace run one at a time under the per-workspace
advisory lock, remote calls included. The workspace is a consumer of the hub
named ``plane:<netloc of WEB_URL>:<workspace slug>``; the hub keeps one
subscription per consumer, so a Save is an upsert.
"""

import logging
import re
import secrets
from urllib.parse import urlsplit

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from plane.db.models import WorkspaceExtension, WorkspaceExtensionKind, WorkspaceExtensionStatus
from plane.extensions import git_event_hub_client as client
from plane.extensions.common import ExtensionError, workspace_lock
from plane.extensions.git_event_hub_client import HubError
from plane.extensions.git_event_hub_events import KINDS, PROVIDERS
from plane.license.utils.encryption import decrypt_data, encrypt_data

logger = logging.getLogger("plane.extensions.git_event_hub")

KIND = WorkspaceExtensionKind.GIT_EVENT_HUB
WEBHOOK_PATH = "/api/v1/integrations/git-event-hub/webhook/"
CONSUMER_PATTERN = re.compile(r"^[a-zA-Z0-9._:-]{1,128}$")


def error_status(code):
    """HTTP status for a hub error code."""
    return 502 if code in ("git_event_hub_unreachable", "git_event_hub_timeout", "git_event_hub_error") else 400


def get_extension(workspace):
    return WorkspaceExtension.objects.filter(workspace=workspace, kind=KIND).first()


def plane_netloc():
    parts = urlsplit(settings.WEB_URL or "")
    if not parts.scheme or not parts.netloc:
        raise ExtensionError("git_event_hub_save_failed", 500)
    return parts.netloc


def consumer_id(workspace):
    """The consumer name of the workspace, without a scheme. The hub refuses names outside its pattern."""
    consumer = f"plane:{plane_netloc()}:{workspace.slug}"
    if not CONSUMER_PATTERN.match(consumer):
        raise ExtensionError("git_event_hub_consumer_invalid", 400)
    return consumer


def default_webhook_url(workspace):
    """The address the hub posts to: the setting (a cluster address) or the public origin, plus the slug."""
    base = (getattr(settings, "GIT_EVENT_HUB_WEBHOOK_BASE", "") or "").strip()
    if not base:
        parts = urlsplit(settings.WEB_URL or "")
        base = f"{parts.scheme}://{parts.netloc}{WEBHOOK_PATH}"
    return f"{base.rstrip('/')}/{workspace.slug}/"


def _checked_choices(value, allowed, code):
    if not isinstance(value, list) or not value or not all(isinstance(item, str) for item in value):
        raise ExtensionError(code, 400)
    if any(item not in allowed for item in value):
        raise ExtensionError(code, 400)
    # Keep the order of the list the admin sent; drop repeats.
    return list(dict.fromkeys(value))


def _checked_base_url(base_url):
    try:
        return client.validate_base_url(base_url)
    except HubError as error:
        raise ExtensionError(error.code, error_status(error.code))


def resolve_key(row, base_url, supplied):
    """The key typed by the admin, or the stored one when ``base_url`` is unchanged."""
    if isinstance(supplied, str) and supplied.strip():
        return supplied.strip()
    if row is not None and row.admin_key and row.base_url == base_url:
        stored = decrypt_data(row.admin_key)
        if stored:
            return stored
    raise ExtensionError("admin_key_required", 400)


def _log_failure(step, error):
    # Only the fixed code is logged: hub error text can echo a submitted key or secret.
    logger.warning("git-event-hub %s failed: %s", step, error.code)


def _set_pending(workspace, secret_cipher):
    """Record the secret of the registration that is about to start (encrypted).

    The hub can deliver an event as soon as it has the new secret, before Plane
    commits it. The receiver checks the pending secret too and answers a
    retryable status while the Save runs, so that first delivery is not lost.
    """
    with transaction.atomic():
        row = WorkspaceExtension.objects.select_for_update().filter(workspace=workspace, kind=KIND).first()
        if row is None:
            row = WorkspaceExtension(workspace=workspace, kind=KIND)
        row.config = {**(row.config or {}), "pending": {"secret": secret_cipher}}
        row.save()


def _clear_pending(workspace):
    """Drop the pending secret; delete a row that only existed for it."""
    try:
        with transaction.atomic():
            row = WorkspaceExtension.objects.select_for_update().filter(workspace=workspace, kind=KIND).first()
            if row is None:
                return
            config = {key: value for key, value in (row.config or {}).items() if key != "pending"}
            if not config and not row.base_url and not row.admin_key:
                row.delete()
                return
            row.config = config
            row.save()
    except Exception as error:
        logger.error("git-event-hub: clearing the pending secret failed: %s", type(error).__name__)


def _delete_quietly(base_url, key, consumer):
    try:
        client.delete_subscription(base_url, key, consumer)
    except HubError as error:
        _log_failure("delete", error)


def save(workspace, user, base_url, supplied_key, kinds, providers):
    """Check the key, upsert the subscription and store the connection. Returns the row."""
    base_url = _checked_base_url(base_url)
    kinds = _checked_choices(kinds, KINDS, "git_event_hub_kinds_invalid")
    providers = _checked_choices(providers, PROVIDERS, "git_event_hub_providers_invalid")
    consumer = consumer_id(workspace)
    url = default_webhook_url(workspace)

    with workspace_lock(workspace):
        row = get_extension(workspace)
        key = resolve_key(row, base_url, supplied_key)
        try:
            client.check_admin(base_url, key)
        except HubError as error:
            _log_failure("check", error)
            raise ExtensionError(error.code, error_status(error.code))

        registered = row is not None and row.status == WorkspaceExtensionStatus.REGISTERED
        reuse_secret = registered and row.base_url == base_url and bool(decrypt_data(row.webhook_secret))
        secret = decrypt_data(row.webhook_secret) if reuse_secret else secrets.token_urlsafe(32)
        key_cipher = encrypt_data(key)
        secret_cipher = row.webhook_secret if reuse_secret else encrypt_data(secret)
        if not key_cipher or not secret_cipher:
            logger.error("git-event-hub save: encryption failed")
            raise ExtensionError("git_event_hub_save_failed", 500)

        old = None
        if registered and row.base_url != base_url:
            old = (row.base_url, decrypt_data(row.admin_key), row.remote_webhook_id or consumer)

        if not reuse_secret:
            try:
                _set_pending(workspace, secret_cipher)
            except Exception as error:
                logger.error("git-event-hub save: recording the pending secret failed: %s", type(error).__name__)
                raise ExtensionError("git_event_hub_save_failed", 500)

        try:
            client.put_subscription(base_url, key, consumer, url=url, secret=secret, kinds=kinds, providers=providers)
        except HubError as error:
            _log_failure("register", error)
            _clear_pending(workspace)
            raise ExtensionError(error.code, error_status(error.code))

        try:
            with transaction.atomic():
                row = WorkspaceExtension.objects.select_for_update().filter(workspace=workspace, kind=KIND).first()
                if row is None:
                    row = WorkspaceExtension(workspace=workspace, kind=KIND)
                row.base_url = base_url
                row.admin_key = key_cipher
                row.webhook_secret = secret_cipher
                row.remote_webhook_id = consumer
                row.config = {"kinds": kinds, "providers": providers}
                row.status = WorkspaceExtensionStatus.REGISTERED
                row.enabled_by = user
                row.enabled_at = timezone.now()
                row.last_error = ""
                row.save()
        except Exception as error:
            logger.error("git-event-hub save: local commit failed: %s", type(error).__name__)
            if not reuse_secret:
                # The hub signs with a secret Plane did not store.
                _delete_quietly(base_url, key, consumer)
                _clear_pending(workspace)
            raise ExtensionError("git_event_hub_save_failed", 500)

        if old is not None and old[1]:
            _delete_quietly(*old)
        return row


def _clear_connection(workspace):
    """Mark the extension disabled and drop its key and secret. Keeps the URL and the choices."""
    try:
        with transaction.atomic():
            row = WorkspaceExtension.objects.select_for_update().filter(workspace=workspace, kind=KIND).first()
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
        logger.error("git-event-hub: clearing the connection failed: %s", type(error).__name__)
        return None


def disable(workspace):
    """Delete the subscription in the hub and always clear the key and secret locally.

    The key is not revoked. Returns ``(row, remote_errors)``; ``row`` is ``None``
    when the extension was never saved.
    """
    with workspace_lock(workspace):
        row = get_extension(workspace)
        if row is None:
            return None, []
        remote_errors = []
        key = decrypt_data(row.admin_key)
        consumer = row.remote_webhook_id
        if consumer:
            if not key:
                remote_errors.append("git_event_hub_error")
            else:
                try:
                    client.delete_subscription(row.base_url, key, consumer)
                except HubError as error:
                    _log_failure("disable", error)
                    remote_errors.append(error.code)
        cleared = _clear_connection(workspace)
        if cleared is None:
            raise ExtensionError("git_event_hub_save_failed", 500)
        return cleared, remote_errors
