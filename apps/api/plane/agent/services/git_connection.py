# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Shared rules for Git provider connections (both providers).

``encrypt_data`` and ``decrypt_data`` return ``""`` on any error. The helpers
here turn that into an explicit failure, so a connection never becomes
``connected`` with an empty token and no provider call is made with one.
"""

# Python imports
import logging
import uuid

# Django imports
from django.db import transaction

# Module imports
from plane.agent.git_providers import client_for
from plane.agent.git_providers.base import ProviderError
from plane.agent.services.branch_name import is_valid_ref_name
from plane.db.models import (
    AgentGitAccount,
    AgentGitAccountState,
    AgentGitConnection,
    AgentGitConnectionStatus,
    AgentGitPolicy,
    AgentGitProvider,
    AgentGitRepository,
    ProjectMember,
    ProjectRepositoryBinding,
)
from plane.license.utils.encryption import decrypt_data, encrypt_data

logger = logging.getLogger("plane.agent.services.git_connection")


def encrypt_secret(value, provider):
    """Encrypt ``value`` or raise when encryption produced no ciphertext."""
    if not value:
        return ""
    ciphertext = encrypt_data(value)
    if not ciphertext:
        logger.error("token encryption failed for provider %s", provider)
        raise ProviderError("token_encryption_failed", provider, http_status=500)
    return ciphertext


def decrypt_secret(ciphertext):
    """Return the plaintext, ``""`` for an empty value, or ``None`` when a stored value cannot be decrypted."""
    if not ciphertext:
        return ""
    plaintext = decrypt_data(ciphertext)
    return plaintext or None


def status_error(connection):
    """Return the neutral error for a connection that cannot be used, else ``None``."""
    if connection is None or connection.status == AgentGitConnectionStatus.DISCONNECTED:
        provider = connection.provider if connection else ""
        return ProviderError("provider_disconnected", provider, http_status=409)
    if connection.status == AgentGitConnectionStatus.RECONNECT_REQUIRED:
        return ProviderError("provider_reconnect_required", connection.provider, connection.last_error, http_status=409)
    return None


def mark_reconnect_required(connection, reason):
    """Persist ``reconnect_required`` with ``reason`` on ``connection`` (caller holds the row)."""
    connection.status = AgentGitConnectionStatus.RECONNECT_REQUIRED
    connection.last_error = reason
    connection.save(update_fields=["status", "last_error", "updated_at"])
    logger.warning("connection %s set to reconnect_required: %s", connection.id, reason)
    return ProviderError("provider_reconnect_required", connection.provider, reason, http_status=409)


TOKEN_INVALID_CODES = {"github_token_invalid", "gitlab_token_invalid"}


def record_token_invalid(connection, error):
    """Set ``reconnect_required`` when a provider call showed that the stored token is no longer valid."""
    if error.code not in TOKEN_INVALID_CODES:
        return
    with transaction.atomic():
        locked = AgentGitConnection.objects.select_for_update().get(pk=connection.pk)
        mark_reconnect_required(locked, error.code)


def clear_tokens(connection):
    connection.access_token = ""
    connection.refresh_token = ""
    connection.token_expires_at = None


def get_connection(workspace_id, provider):
    return AgentGitConnection.objects.filter(workspace_id=workspace_id, provider=provider).first()


# Repository binding


def _ensure_connected_admin(connection):
    """GitHub only: set ``reconnect_required`` when the connecting admin is no longer an active Admin.

    A GitLab Group Access Token belongs to a group bot user, not to a
    workspace member, so the rule does not apply to GitLab.
    """
    if connection.provider != AgentGitProvider.GITHUB:
        return
    # github_connection imports this module, so import it here.
    from plane.agent.services import github_connection

    github_connection.ensure_connected_admin(connection)


def binding_availability(binding):
    """Whether new agent work may use ``binding``.

    Usable only when its account is attached, its connection is connected,
    and the binding host equals the connection host. The binding row itself
    is kept for audit in every other case.
    """
    account = binding.account
    if account is None or account.deleted_at is not None or account.state != AgentGitAccountState.ATTACHED:
        return {"available": False, "reason": "repository_unavailable"}
    _ensure_connected_admin(account.connection)
    blocked = status_error(account.connection)
    if blocked is not None:
        return {"available": False, "reason": blocked.code}
    if account.connection.host != binding.host:
        return {"available": False, "reason": "repository_unavailable"}
    return {"available": True, "reason": ""}


def resolve_binding_request(workspace, repository, project=None):
    """Read a repository from its attached account and prepare its binding fields.

    The provider verifies the repository's scope. With a project, this also
    rejects a repository that already belongs to that project.
    """
    if not isinstance(repository, dict):
        raise ProviderError("invalid_repository", "", http_status=400)
    try:
        account_id = uuid.UUID(str(repository.get("account_id")))
    except ValueError:
        raise ProviderError("invalid_repository", "", http_status=400)
    external_id = repository.get("external_id")
    if not isinstance(external_id, str) or not external_id.strip():
        raise ProviderError("invalid_repository", "", http_status=400)

    account = AgentGitAccount.objects.select_related("connection").filter(pk=account_id, workspace=workspace).first()
    if account is None:
        raise ProviderError("repository_not_found", "", http_status=404)
    connection = account.connection
    _ensure_connected_admin(connection)
    blocked = status_error(connection)
    if blocked is not None:
        blocked.detail = ""
        raise blocked
    if account.state != AgentGitAccountState.ATTACHED:
        raise ProviderError("repository_unavailable", account.provider, http_status=409)

    try:
        info = client_for(account).get_repository(account, external_id.strip())
    except ProviderError as error:
        record_token_invalid(connection, error)
        raise

    requested_ref = repository.get("base_ref")
    base_ref = requested_ref or info.default_branch
    if not is_valid_ref_name(base_ref):
        # Without an explicit ref the repository itself is the problem, not the request.
        code = "invalid_base_ref" if requested_ref else "invalid_default_branch"
        raise ProviderError(code, account.provider, http_status=400)

    if (
        project is not None
        and ProjectRepositoryBinding.objects.filter(
            project=project, provider=account.provider, host=connection.host, external_repository_id=info.external_id
        ).exists()
    ):
        raise ProviderError("repository_already_in_project", account.provider, http_status=409)
    return {
        "workspace": workspace,
        "account": account,
        "provider": account.provider,
        "host": connection.host,
        "external_repository_id": info.external_id,
        "full_name": info.full_name,
        "clone_url": info.clone_url,
        "web_url": info.web_url,
        "default_branch": info.default_branch,
        "base_ref": base_ref,
    }, info


def primary_binding(project_id):
    """The binding an agent run uses: the earliest active binding of the project, or ``None``.

    A project may have several repositories; a run needs one, so the choice is
    fixed (earliest added) instead of depending on database row order.
    """
    return (
        ProjectRepositoryBinding.objects.select_related("account", "account__connection")
        .filter(project_id=project_id, deleted_at__isnull=True)
        .order_by("created_at", "id")
        .first()
    )


def visible_projects_by_repository(user, workspace, external_repository_ids, exclude_project_id=None):
    """Map ``(provider, host, external_repository_id)`` to the projects that hold the repository.

    Only bindings of ``external_repository_ids`` are read, so a caller pays for
    the rows it shows. Only projects where ``user`` is an active member are
    listed, so a binding never reveals a project the caller cannot see. Each
    project is a dict ``{id, name, identifier}``, ordered by name.
    """
    if not external_repository_ids:
        return {}
    member_projects = ProjectMember.objects.filter(
        member=user, workspace=workspace, is_active=True, project__deleted_at__isnull=True
    ).values("project_id")
    bindings = ProjectRepositoryBinding.objects.filter(
        workspace=workspace,
        deleted_at__isnull=True,
        project_id__in=member_projects,
        external_repository_id__in=external_repository_ids,
    )
    if exclude_project_id is not None:
        bindings = bindings.exclude(project_id=exclude_project_id)
    grouped = {}
    for binding in bindings.select_related("project").order_by("project__name", "project_id"):
        key = (binding.provider, binding.host, binding.external_repository_id)
        project = binding.project
        grouped.setdefault(key, []).append(
            {"id": str(project.id), "name": project.name, "identifier": project.identifier}
        )
    return grouped


def binding_summary(binding):
    """Read-only view of a binding for API responses (no secrets exist on it)."""
    return {
        "id": str(binding.id),
        "provider": binding.provider,
        "host": binding.host,
        "external_repository_id": binding.external_repository_id,
        "full_name": binding.full_name,
        "web_url": binding.web_url,
        "default_branch": binding.default_branch,
        "base_ref": binding.base_ref,
        **binding_availability(binding),
    }


# Change-request policy

POLICY_FIELDS = ("open_as_draft", "mirror_conclusions", "branch_format")


def change_request_policy(workspace_id, provider):
    """The policy values that agent delivery reads; defaults when the workspace saved none."""
    policy = AgentGitPolicy.objects.filter(workspace_id=workspace_id, provider=provider).first()
    if policy is None:
        policy = AgentGitPolicy(workspace_id=workspace_id, provider=provider)
    return {"provider": provider, **{name: getattr(policy, name) for name in POLICY_FIELDS}}


def create_repository_binding(project, fields, info):
    """Store the repository and binding in the caller's transaction."""
    account = fields["account"]
    AgentGitRepository.objects.update_or_create(
        account=account,
        external_id=info.external_id,
        defaults={
            "workspace_id": account.workspace_id,
            "provider": account.provider,
            "full_name": info.full_name,
            "owner_login": info.owner_login,
            "private": info.private,
            "default_branch": info.default_branch,
            "clone_url": info.clone_url,
            "web_url": info.web_url,
        },
    )
    return ProjectRepositoryBinding.objects.create(project=project, **fields)
