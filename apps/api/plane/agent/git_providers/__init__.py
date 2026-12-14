# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Provider clients. ``client_for`` is the only place that branches on the provider."""


def client_for(account, deadline=None):
    """Build a client without changing the stored connection."""
    from django.utils import timezone

    from plane.agent.git_providers.base import ProviderError
    from plane.agent.services import git_connection

    connection = account.connection
    if connection.provider == "github":
        from plane.agent.git_providers.github import GithubClient
        from plane.agent.services import github_connection

        if not github_connection.connected_admin_is_active(connection):
            raise ProviderError("provider_reconnect_required", "github", "connected_admin_lost", http_status=409)
        return GithubClient(connection, github_connection.installation_token(account, deadline))
    if connection.provider == "gitlab":
        from plane.agent.git_providers.gitlab import GitlabClient

        token = git_connection.decrypt_secret(connection.access_token)
        if not token:
            raise ProviderError("provider_reconnect_required", "gitlab", "token_decrypt_failed", http_status=409)
        if connection.token_expires_at and connection.token_expires_at <= timezone.now():
            raise ProviderError("gitlab_token_invalid", "gitlab", http_status=409)
        return GitlabClient(connection, token)
    raise ValueError(f"Unsupported Git provider: {connection.provider}")
