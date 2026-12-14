# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Save and Disable rules of the Agent-Memory extension. Views stay thin.

Save and Disable of one workspace run one at a time: both hold a PostgreSQL
advisory lock for the whole sequence, remote calls included, so two calls can
never reorder their effects in Agent-Memory. The lock is taken on one
connection and released on the same connection.
"""

# Python imports
import logging
import secrets
from contextlib import contextmanager
from urllib.parse import urlsplit

# Django imports
from django.conf import settings
from django.db import DatabaseError, connection, transaction
from django.utils import timezone

# Module imports
from plane.db.models import WorkspaceExtension, WorkspaceExtensionKind, WorkspaceExtensionStatus
from plane.extensions import agent_memory_client as client
from plane.extensions.agent_memory_client import AgentMemoryError
from plane.license.utils.encryption import decrypt_data, encrypt_data

logger = logging.getLogger("plane.extensions.agent_memory")

KIND = WorkspaceExtensionKind.AGENT_MEMORY
WEBHOOK_PATH = "/api/v1/integrations/agent-memory/webhook/"


class ExtensionError(Exception):
    """A refused request. ``code`` and ``http_status`` go to the browser."""

    def __init__(self, code, http_status=400):
        super().__init__(code)
        self.code = code
        self.http_status = http_status


def error_status(code):
    """HTTP status for an Agent-Memory error code."""
    if code in ("agent_memory_unreachable", "agent_memory_timeout"):
        return 502
    if code == "agent_memory_error":
        return 502
    return 400


@contextmanager
def workspace_lock(workspace):
    """Hold the per-workspace advisory lock for Save and Disable."""
    lock_name = f"workspace_extension:{workspace.id}"
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_lock(hashtext(%s))", [lock_name])
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_unlock(hashtext(%s))", [lock_name])


def get_extension(workspace):
    return WorkspaceExtension.objects.filter(workspace=workspace, kind=KIND).first()


def plane_host():
    """The Plane web origin: scheme and host, no path, no trailing slash."""
    parts = urlsplit(settings.WEB_URL or "")
    if not parts.scheme or not parts.netloc:
        raise ExtensionError("agent_memory_save_failed", 500)
    return f"{parts.scheme}://{parts.netloc}"


MAX_WEBHOOK_URL_LENGTH = 1000


def default_webhook_url():
    """The address Agent-Memory posts to when the workspace sets none.

    ``AGENT_MEMORY_WEBHOOK_URL`` replaces the public address when Agent-Memory cannot reach it, for example a
    cluster where both run and the public address answers only outside the cluster.
    """
    override = (getattr(settings, "AGENT_MEMORY_WEBHOOK_URL", "") or "").strip()
    return override or f"{plane_host()}{WEBHOOK_PATH}"


def webhook_url(row=None):
    """The address of the workspace, or the default."""
    stored = ((row.config or {}).get("webhook_url") if row is not None else "") or ""
    return stored or default_webhook_url()


def _checked_webhook_url(value):
    """An empty value means the default. Anything else must be an absolute http or https URL."""
    value = (value or "").strip()
    if not value:
        return ""
    parts = urlsplit(value)
    if len(value) > MAX_WEBHOOK_URL_LENGTH or parts.scheme not in ("http", "https") or not parts.hostname:
        raise ExtensionError("agent_memory_webhook_url_invalid", 400)
    return value


def resolve_key(row, base_url, supplied):
    """The key typed by the admin, or the stored one when ``base_url`` is unchanged."""
    if isinstance(supplied, str) and supplied.strip():
        return supplied.strip()
    if row is not None and row.admin_key and row.base_url == base_url:
        stored = decrypt_data(row.admin_key)
        if stored:
            return stored
    raise ExtensionError("admin_key_required", 400)


def _checked_base_url(base_url):
    try:
        return client.validate_base_url(base_url)
    except AgentMemoryError as error:
        raise ExtensionError(error.code, error_status(error.code))


def list_teams(workspace, base_url, supplied_key):
    """Verify the key and return the teams of its user."""
    base_url = _checked_base_url(base_url)
    key = resolve_key(get_extension(workspace), base_url, supplied_key)
    try:
        instance = client.resolve_instance(base_url)
        client.verify_admin(base_url, instance, key)
        return client.list_teams(base_url, instance, key)
    except AgentMemoryError as error:
        _log_failure("teams", error)
        raise ExtensionError(error.code, error_status(error.code))


def _log_failure(step, error):
    # Only the fixed code is logged: Panel error text can echo a submitted key or secret.
    logger.warning("agent-memory %s failed: %s", step, error.code)


def _set_pending(workspace, team_id, secret_cipher):
    """Record the registration that is about to start (team and new secret, encrypted).

    Agent-Memory can deliver an event as soon as it has the new secret, before
    Plane commits it. The receiver checks the pending secret too and answers a
    retryable status while the Save runs, so that first delivery is not lost.
    """
    with transaction.atomic():
        row = WorkspaceExtension.objects.select_for_update().filter(workspace=workspace, kind=KIND).first()
        if row is None:
            row = WorkspaceExtension(workspace=workspace, kind=KIND)
        row.config = {**(row.config or {}), "pending": {"team_id": team_id, "secret": secret_cipher}}
        row.save()


def _clear_pending(workspace):
    """Drop the pending registration; delete a row that only existed for it."""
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
        logger.error("agent-memory: clearing the pending registration failed: %s", type(error).__name__)


def _same_registration(row, base_url, instance, team_id):
    return (
        row is not None
        and row.status == WorkspaceExtensionStatus.REGISTERED
        and row.base_url == base_url
        and (row.config or {}).get("instance_id") == instance
        and (row.config or {}).get("team_id") == team_id
        and bool(decrypt_data(row.webhook_secret))
    )


def save(workspace, user, base_url, supplied_key, team_id, webhook_address=""):
    """Check the key, register the webhook and store the connection. Returns the row.

    ``webhook_address`` is the address Agent-Memory posts to; empty means the default.
    """
    base_url = _checked_base_url(base_url)
    webhook_address = _checked_webhook_url(webhook_address)
    if webhook_address == default_webhook_url():
        # The form shows the default; storing it would hide a later change of the default.
        webhook_address = ""
    if not isinstance(team_id, str) or not team_id.strip():
        raise ExtensionError("agent_memory_team_not_found", 400)
    team_id = team_id.strip()
    host = plane_host()

    with workspace_lock(workspace):
        row = get_extension(workspace)
        key = resolve_key(row, base_url, supplied_key)

        if (
            WorkspaceExtension.objects.filter(
                kind=KIND,
                status=WorkspaceExtensionStatus.REGISTERED,
                config__team_id=team_id,
            )
            .exclude(workspace=workspace)
            .exists()
        ):
            raise ExtensionError("agent_memory_team_in_use", 400)

        try:
            instance = client.resolve_instance(base_url)
            client.verify_admin(base_url, instance, key)
            teams = client.list_teams(base_url, instance, key)
        except AgentMemoryError as error:
            _log_failure("save", error)
            raise ExtensionError(error.code, error_status(error.code))
        team = next((item for item in teams if item["team_id"] == team_id), None)
        if team is None:
            raise ExtensionError("agent_memory_team_not_found", 400)

        reuse_secret = _same_registration(row, base_url, instance, team_id)
        secret = decrypt_data(row.webhook_secret) if reuse_secret else secrets.token_urlsafe(32)
        key_cipher = encrypt_data(key)
        secret_cipher = row.webhook_secret if reuse_secret else encrypt_data(secret)
        if not key_cipher or not secret_cipher:
            logger.error("agent-memory save: encryption failed")
            raise ExtensionError("agent_memory_save_failed", 500)

        old = None
        if row is not None and row.status == WorkspaceExtensionStatus.REGISTERED and row.remote_webhook_id:
            old_key = decrypt_data(row.admin_key)
            old = (row.base_url, (row.config or {}).get("instance_id", ""), old_key, row.remote_webhook_id)

        if not reuse_secret:
            try:
                _set_pending(workspace, team_id, secret_cipher)
            except Exception as error:
                logger.error("agent-memory save: recording the pending registration failed: %s", type(error).__name__)
                raise ExtensionError("agent_memory_save_failed", 500)

        try:
            webhook_id, secret_changed = client.register_webhook(
                base_url,
                instance,
                key,
                team_id=team_id,
                url=webhook_address or default_webhook_url(),
                secret=secret,
                plane_host=host,
                workspace_slug=workspace.slug,
                rotate_secret=not reuse_secret,
            )
        except AgentMemoryError as error:
            _log_failure("register", error)
            _clear_pending(workspace)
            raise ExtensionError(error.code, error_status(error.code))

        if not reuse_secret and not secret_changed:
            logger.error("agent-memory register: rotate_secret was not applied")
            same_remote = (
                row is not None
                and row.status == WorkspaceExtensionStatus.REGISTERED
                and row.remote_webhook_id == webhook_id
                and (row.config or {}).get("instance_id") == instance
                and bool(decrypt_data(row.webhook_secret))
            )
            if not same_remote:
                # Agent-Memory signs with a secret Plane does not know. Undo the registration
                # instead of storing a row whose deliveries cannot verify.
                _delete_quietly(base_url, instance, key, webhook_id)
                _clear_pending(workspace)
                raise ExtensionError("agent_memory_error", 502)
            # Same Agent-Memory: it kept the secret Plane already stores, so both still agree.
            secret_cipher = row.webhook_secret
            _clear_pending(workspace)

        try:
            with transaction.atomic():
                row = WorkspaceExtension.objects.select_for_update().filter(workspace=workspace, kind=KIND).first()
                if row is None:
                    row = WorkspaceExtension(workspace=workspace, kind=KIND)
                row.base_url = base_url
                row.admin_key = key_cipher
                row.webhook_secret = secret_cipher
                row.remote_webhook_id = webhook_id
                row.config = {"team_id": team_id, "team_name": team["name"], "instance_id": instance}
                if webhook_address:
                    row.config["webhook_url"] = webhook_address
                row.status = WorkspaceExtensionStatus.REGISTERED
                row.enabled_by = user
                row.enabled_at = timezone.now()
                row.last_error = ""
                row.save()
        except Exception as error:
            logger.error("agent-memory save: local commit failed: %s", type(error).__name__)
            if secret_changed:
                # Agent-Memory now signs with a secret Plane did not store.
                _delete_quietly(base_url, instance, key, webhook_id)
                if old is not None and (old[1], old[3]) == (instance, webhook_id):
                    # The stored registration was the one just rotated: its secret is gone.
                    _clear_connection(workspace)
                else:
                    # Keep a previous registration on another Agent-Memory; drop a first-save placeholder.
                    _clear_pending(workspace)
            raise ExtensionError("agent_memory_save_failed", 500)

        if old is not None and (old[1], old[3]) != (instance, webhook_id) and old[2]:
            # A different registration identity means another Agent-Memory. The same instance and
            # webhook id, even through another URL, is the registration that was just updated.
            _delete_quietly(*old)
        return row


def _delete_quietly(base_url, instance, key, webhook_id):
    try:
        client.delete_webhook(base_url, instance, key, webhook_id)
    except AgentMemoryError as error:
        _log_failure("delete", error)


def _clear_connection(workspace):
    """Mark the extension disabled and drop its key and secret. Keeps URL and team."""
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
    except DatabaseError as error:
        logger.error("agent-memory: clearing the connection failed: %s", type(error).__name__)
        return None


def disable(workspace):
    """Delete the webhook in Agent-Memory and always clear the key and secret locally.

    The key is not revoked. Returns ``(row, remote_errors)``; ``row`` is ``None``
    when the extension was never saved.
    """
    with workspace_lock(workspace):
        row = get_extension(workspace)
        if row is None:
            return None, []
        remote_errors = []
        key = decrypt_data(row.admin_key)
        webhook_id = row.remote_webhook_id
        if webhook_id:
            if not key:
                remote_errors.append("agent_memory_error")
            else:
                try:
                    instance = (row.config or {}).get("instance_id") or client.resolve_instance(row.base_url)
                    client.delete_webhook(row.base_url, instance, key, webhook_id)
                except AgentMemoryError as error:
                    _log_failure("disable", error)
                    remote_errors.append(error.code)
        cleared = _clear_connection(workspace)
        if cleared is None:
            raise ExtensionError("agent_memory_save_failed", 500)
        return cleared, remote_errors
