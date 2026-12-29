# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Self-hosted GitLab connection with a pasted Group Access Token.

A workspace admin chooses the server, so every response is untrusted. The
connect checks run in a fixed order and stop at the first failure; nothing
is stored unless all of them pass. ``/personal_access_tokens/self`` runs
before ``/version`` because it accepts a token of any scope, while
``/version`` refuses a ``write_repository``-only token with 403, which
would hide the missing-scope reason.

One token serves every attached group. A group is attached only after the
stored token passed the group check for it: on connect, when an admin adds
its path, and again for each attached group on a reconnect.
"""

# Python imports
import datetime
import logging
import re
import ssl
from types import SimpleNamespace
from urllib.parse import quote, urlsplit

# Django imports
from django.conf import settings
from django.db import transaction
from django.utils import timezone

# Module imports
from plane.agent.git_providers import http
from plane.agent.git_providers.base import ProviderError
from plane.agent.git_providers.gitlab import GitlabClient, parse_gitlab_version
from plane.agent.services import git_connection
from plane.db.models import (
    AgentGitAccount,
    AgentGitAccountState,
    AgentGitConnection,
    AgentGitConnectionStatus,
    AgentGitProvider,
)

logger = logging.getLogger("plane.agent.services.gitlab_connection")

PROVIDER = AgentGitProvider.GITLAB
MINIMUM_VERSION = (15, 5)
REQUIRED_SCOPES = ("api", "write_repository")
CONNECT_BUDGET_SECONDS = 30
MAX_CA_BUNDLE_BYTES = 256 * 1024
DEVELOPER_ACCESS_LEVEL = 30
ACCESS_LEVEL_NAMES = {
    0: "No access",
    5: "Minimal access",
    10: "Guest",
    15: "Planner",
    20: "Reporter",
    30: "Developer",
    40: "Maintainer",
    50: "Owner",
}
NOT_BOT_WARNING = "gitlab_token_not_bot"
# Only these answers of the group check mean that the token cannot use a group.
NO_ACCESS_CODES = ("gitlab_group_not_found", "gitlab_role_too_low")
# The user name of the bot of a Group Access Token holds the ID of its group.
GROUP_BOT_LOGIN = re.compile(r"^group_(\d+)_bot_")


def _error(code, detail="", http_status=400):
    return ProviderError(code, PROVIDER, detail, http_status=http_status)


def _unexpected(response):
    return _error("gitlab_unexpected_response", f"HTTP {response.status_code}", http_status=502)


def normalize_base_url(raw):
    """Return ``(base_url, host)``: https only, no user info, query or fragment, no trailing ``/``."""
    try:
        parts = urlsplit(str(raw).strip())
        port = parts.port
    except ValueError:
        raise _error("gitlab_url_invalid")
    if (
        parts.scheme != "https"
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
        or parts.query
        or parts.fragment
    ):
        raise _error("gitlab_url_invalid")
    host = parts.hostname.rstrip(".").lower()
    netloc = f"[{host}]" if ":" in host else host
    if port:
        netloc = f"{netloc}:{port}"
    return f"https://{netloc}{parts.path.rstrip('/')}", host


def _matches(host, domain):
    return host == domain or host.endswith(f".{domain}")


def _check_host_allowed(host, request_host):
    """Refuse the Plane host itself always, and operator-disallowed domains unless allowlisted.

    ``AGENT_GIT_ALLOWED_HOSTS`` lifts ``WEBHOOK_DISALLOWED_DOMAINS`` only; it
    never lets a workspace point the connection back at Plane.
    """
    plane_host = (request_host or "").split(":")[0].rstrip(".").lower()
    if plane_host and _matches(host, plane_host):
        raise _error("gitlab_url_not_allowed_or_unresolved")
    if host in settings.AGENT_GIT_ALLOWED_HOSTS:
        return
    if any(_matches(host, domain) for domain in settings.WEBHOOK_DISALLOWED_DOMAINS):
        raise _error("gitlab_url_not_allowed_or_unresolved")


def _validate_ca_bundle(pem):
    if not pem:
        return None
    if not isinstance(pem, str) or len(pem.encode()) > MAX_CA_BUNDLE_BYTES:
        raise _error("gitlab_ca_invalid")
    try:
        ssl.create_default_context(cadata=pem)
    except (ssl.SSLError, ValueError, TypeError):
        raise _error("gitlab_ca_invalid")
    return pem


def _expiry(expires_at):
    """Return the expiry as a UTC datetime (start of that day), or ``None`` for a token that never expires."""
    if not expires_at:
        return None
    try:
        day = datetime.date.fromisoformat(str(expires_at)[:10])
    except ValueError:
        raise _error("gitlab_unexpected_response", "expires_at", http_status=502)
    return datetime.datetime.combine(day, datetime.time.min, tzinfo=datetime.timezone.utc)


def _explain_missing_token_endpoint(client, deadline):
    """``/personal_access_tokens/self`` gave 404: older than 15.5, or not GitLab at all."""
    response = client.get("version", deadline=deadline)
    body = response.json()
    if response.status_code == 404 or not isinstance(body, dict):
        raise _error("gitlab_not_gitlab")
    if response.status_code != 200:
        raise _unexpected(response)
    version = parse_gitlab_version(body.get("version"))
    if version is None:
        raise _error("gitlab_not_gitlab")
    if version < MINIMUM_VERSION:
        raise _error("gitlab_version_unsupported", f"found {body['version']}, minimum 15.5")
    raise _unexpected(SimpleNamespace(status_code=404))


def _check_token(client, deadline):
    response = client.get("personal_access_tokens/self", deadline=deadline)
    if response.status_code == 401:
        raise _error("gitlab_token_invalid")
    if response.status_code == 404:
        _explain_missing_token_endpoint(client, deadline)
    if response.status_code != 200:
        raise _unexpected(response)
    token = response.json()
    if not isinstance(token, dict):
        raise _error("gitlab_not_gitlab")
    expires_at = _expiry(token.get("expires_at"))
    if not token.get("active") or token.get("revoked") or (expires_at and expires_at <= timezone.now()):
        raise _error("gitlab_token_invalid")
    scopes = token.get("scopes") or []
    if not isinstance(scopes, list):
        raise _error("gitlab_unexpected_response", "scopes", http_status=502)
    missing = [scope for scope in REQUIRED_SCOPES if scope not in scopes]
    if missing:
        raise _error("gitlab_scope_missing", ", ".join(missing))
    return token, expires_at


def _check_version(client, deadline):
    response = client.get("version", deadline=deadline)
    if response.status_code == 401:
        raise _error("gitlab_token_invalid")
    body = response.json()
    if response.status_code == 404 or not isinstance(body, dict):
        raise _error("gitlab_not_gitlab")
    if response.status_code != 200:
        raise _unexpected(response)
    version = parse_gitlab_version(body.get("version"))
    if version is None:
        raise _error("gitlab_not_gitlab")
    if version < MINIMUM_VERSION:
        raise _error("gitlab_version_unsupported", f"found {body['version']}, minimum 15.5")
    return str(body["version"])[:64]


def _check_json(response, not_found_code=None):
    if response.status_code == 401:
        raise _error("gitlab_token_invalid")
    if not_found_code and response.status_code in (403, 404):
        raise _error(not_found_code)
    if response.status_code != 200:
        raise _unexpected(response)
    body = response.json()
    if not isinstance(body, dict) or "id" not in body:
        raise _error("gitlab_unexpected_response", "body", http_status=502)
    return body


def _check_member(client, group_id, user_id, deadline):
    response = client.get(f"groups/{group_id}/members/all/{user_id}", deadline=deadline)
    if response.status_code in (403, 404):
        raise _error("gitlab_role_too_low", "none")
    member = _check_json(response)
    try:
        level = int(member.get("access_level") or 0)
    except (TypeError, ValueError):
        raise _error("gitlab_unexpected_response", "access_level", http_status=502)
    if level < DEVELOPER_ACCESS_LEVEL:
        raise _error("gitlab_role_too_low", ACCESS_LEVEL_NAMES.get(level, str(level)))


def _check_group(client, ref, user_id, deadline):
    """Return the group ``ref`` (URL-encoded path or ID) when the token user is Developer or higher in it."""
    # Without ``with_projects=false`` GitLab adds the projects, which is slow and can pass the response size cap.
    response = client.get(f"groups/{ref}", params={"with_projects": "false"}, deadline=deadline)
    group = _check_json(response, "gitlab_group_not_found")
    _check_member(client, group["id"], user_id, deadline)
    return group


def _group_login(group):
    return str(group.get("full_path") or group.get("path") or group["id"])[:255]


def _ensure_unchanged(current, checked):
    """Require the server and the token that a check used (the caller holds the row lock on ``current``).

    ``checked`` is the connection as it was read before the check, or ``None``. Each save of a token
    gives a new stored value, so the comparison also finds a reconnect with the same token.
    """
    if (current and (current.base_url, current.access_token)) != (checked and (checked.base_url, checked.access_token)):
        raise _error("gitlab_connection_changed", http_status=409)


def _ensure_same_base_url(connection, base_url):
    if (
        connection is not None
        and connection.status != AgentGitConnectionStatus.DISCONNECTED
        and connection.base_url != base_url
    ):
        raise _error("gitlab_disconnect_first", http_status=409)


def connect(workspace, user, *, base_url, group_path, token, ca_bundle, request_host):
    """Run the connect checks, store the connection and attach the group of ``group_path``.

    Every group that was attached before is checked again with the new token. Returns
    ``(connection, detached)``: ``detached`` lists the paths of the groups that this connect detached.
    A group on another server has no meaning on the new one, so it is detached without a check.
    """
    base_url, host = normalize_base_url(base_url)
    _check_host_allowed(host, request_host)
    ca_bundle = _validate_ca_bundle(ca_bundle)
    group_path = group_path.strip().strip("/")
    if not group_path:
        raise _error("invalid_request")
    before = git_connection.get_connection(workspace.id, PROVIDER)
    _ensure_same_base_url(before, base_url)
    attached_before = _attached_accounts(before) if before else []
    same_server = before is not None and before.base_url == base_url

    deadline = http.new_deadline(CONNECT_BUDGET_SECONDS)
    client = GitlabClient(SimpleNamespace(base_url=base_url, host=host, ca_bundle=ca_bundle), token)
    token_info, expires_at = _check_token(client, deadline)
    server_version = _check_version(client, deadline)
    token_user = _check_json(client.get("user", deadline=deadline))
    group = _check_group(client, quote(group_path, safe=""), token_user["id"], deadline)

    kept_logins = {}
    if same_server:
        for account in attached_before:
            if account.external_id == str(group["id"]):
                continue
            try:
                checked = _check_group(client, account.external_id, token_user["id"], deadline)
            except ProviderError as error:
                if error.code not in NO_ACCESS_CODES:
                    raise
            else:
                kept_logins[account.pk] = _group_login(checked)

    with transaction.atomic():
        connection = (
            AgentGitConnection.objects.select_for_update().filter(workspace=workspace, provider=PROVIDER).first()
        )
        _ensure_same_base_url(connection, base_url)
        _ensure_unchanged(connection, before)
        # The row locks make a concurrent remove either visible here or wait for this save.
        attached = _attached_accounts(connection, lock=True) if connection else []
        if {account.pk for account in attached} != {account.pk for account in attached_before}:
            raise _error("gitlab_connection_changed", http_status=409)
        connection = connection or AgentGitConnection(workspace=workspace, provider=PROVIDER)
        is_bot = bool(token_user.get("bot"))
        connection.base_url = base_url
        connection.host = host
        connection.ca_bundle = ca_bundle
        connection.access_token = git_connection.encrypt_secret(token, PROVIDER)
        connection.refresh_token = ""
        connection.token_expires_at = expires_at
        connection.token_name = str(token_info.get("name") or "")[:255]
        connection.token_scopes = [str(scope) for scope in token_info.get("scopes") or []]
        connection.server_version = server_version
        connection.account_external_id = str(token_user["id"])
        connection.account_login = str(token_user.get("username") or "")[:255]
        connection.account_is_bot = is_bot
        connection.connected_by = user
        connection.connected_at = timezone.now()
        connection.status = AgentGitConnectionStatus.CONNECTED
        connection.last_error = ""
        connection.warnings = [] if is_bot else [NOT_BOT_WARNING]
        connection.save()
        form_account = _attach_group(connection, group, user)
        detached = []
        for account in attached:
            if account.pk == form_account.pk:
                continue
            if account.pk in kept_logins:
                account.login = kept_logins[account.pk]
                account.save(update_fields=["login", "updated_at"])
            else:
                account.state = AgentGitAccountState.DETACHED
                account.removed_at = timezone.now()
                account.save(update_fields=["state", "removed_at", "updated_at"])
                detached.append(account.login)
    logger.info("gitlab connection %s connected for workspace %s", connection.id, workspace.id)
    return connection, sorted(detached)


def add_group(workspace, user, group_path):
    """Check one more group with the stored token and attach it. No other group changes."""
    group_path = group_path.strip().strip("/")
    if not group_path:
        raise _error("invalid_request")
    # Read before ``usable_token``: a token stored in between then fails the comparison below.
    connection = git_connection.get_connection(workspace.id, PROVIDER)
    blocked = git_connection.status_error(connection)
    if blocked:
        blocked.provider = PROVIDER
        raise blocked
    token = usable_token(connection.id)

    client = GitlabClient(connection, token)
    deadline = http.new_deadline(CONNECT_BUDGET_SECONDS)
    try:
        group = _check_group(client, quote(group_path, safe=""), connection.account_external_id, deadline)
    except ProviderError as error:
        if error.code == "gitlab_token_invalid":
            # ``record_token_invalid`` does not know which token failed and could stop a newer one.
            with transaction.atomic():
                git_connection.mark_reconnect_required(_lock_for_add(connection), error.code)
        raise

    with transaction.atomic():
        locked = _lock_for_add(connection)
        if AgentGitAccount.objects.filter(
            connection=locked, external_id=str(group["id"]), state=AgentGitAccountState.ATTACHED
        ).exists():
            raise _error("gitlab_group_already_attached", http_status=409)
        account = _attach_group(locked, group, user)
    logger.info("gitlab group %s added to connection %s", account.external_id, locked.id)
    return account


def _lock_for_add(checked):
    """Lock the connection that one group was checked with, and require that it did not change."""
    current = AgentGitConnection.objects.select_for_update().get(pk=checked.pk)
    if current.status == AgentGitConnectionStatus.DISCONNECTED:
        raise _error("provider_disconnected", http_status=409)
    _ensure_unchanged(current, checked)
    return current


def _attached_accounts(connection, lock=False):
    accounts = AgentGitAccount.objects.filter(connection=connection, state=AgentGitAccountState.ATTACHED)
    return list(accounts.select_for_update() if lock else accounts)


def _attach_group(connection, group, user):
    account, _ = AgentGitAccount.objects.update_or_create(
        connection=connection,
        external_id=str(group["id"]),
        defaults={
            "workspace_id": connection.workspace_id,
            "provider": PROVIDER,
            "login": _group_login(group),
            "account_type": "Group",
            "state": AgentGitAccountState.ATTACHED,
            "attached_by": user,
            "attached_at": timezone.now(),
            "removed_at": None,
        },
    )
    return account


def usable_token(connection_id):
    """Return the stored GitLab token, or raise when the connection cannot be used.

    An expired token or a stored value that cannot be decrypted sets
    ``reconnect_required`` before any provider call.
    """
    error = None
    with transaction.atomic():
        connection = AgentGitConnection.objects.select_for_update().get(pk=connection_id)
        blocked = git_connection.status_error(connection)
        if blocked:
            raise blocked
        token = git_connection.decrypt_secret(connection.access_token)
        if not token:
            error = git_connection.mark_reconnect_required(connection, "token_decrypt_failed")
        elif connection.token_expires_at and connection.token_expires_at <= timezone.now():
            error = git_connection.mark_reconnect_required(connection, "gitlab_token_invalid")
    if error:
        raise error
    return token


def access_token_settings_url(connection):
    """Group page where an admin revokes the Group Access Token, or ``""``.

    The group is the one of the token's bot user, attached or not. A token of a person or of a
    service account is not listed on a group page.
    """
    match = GROUP_BOT_LOGIN.match(connection.account_login)
    if not match:
        return ""
    group = (
        AgentGitAccount.objects.filter(connection=connection, external_id=match.group(1))
        .values_list("login", flat=True)
        .first()
    )
    return f"{connection.base_url}/groups/{group}/-/settings/access_tokens" if group else ""


def disconnect(workspace):
    """Forget the stored GitLab token without any GitLab call. Returns ``(connection, revoke_url)``.

    Plane does not revoke the Group Access Token; the admin revokes it in the
    group settings. Bindings stay for history and become unavailable.
    """
    with transaction.atomic():
        connection = (
            AgentGitConnection.objects.select_for_update().filter(workspace=workspace, provider=PROVIDER).first()
        )
        if connection is None:
            raise _error("provider_disconnected", http_status=404)
        revoke_url = access_token_settings_url(connection)
        git_connection.clear_tokens(connection)
        connection.status = AgentGitConnectionStatus.DISCONNECTED
        connection.last_error = ""
        connection.save(
            update_fields=["access_token", "refresh_token", "token_expires_at", "status", "last_error", "updated_at"]
        )
    logger.info("gitlab connection %s disconnected without a provider call", connection.id)
    return connection, revoke_url
