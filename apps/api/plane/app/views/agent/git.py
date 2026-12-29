# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Workspace endpoints for Git provider connections (GitHub and GitLab).

Members read; only workspace admins change anything. Views stay thin: the
rules live in ``plane.agent.services``.
"""

# Python imports
import logging
import uuid

# Django imports
from django.db import DatabaseError, transaction
from django.http import Http404
from django.utils import timezone

# Third party imports
from rest_framework import status
from rest_framework.response import Response

# Module imports
from plane.agent.git_providers import client_for, http
from plane.agent.git_providers.base import ProviderError
from plane.agent.services import git_connection, github_connection, gitlab_connection
from plane.agent.services.branch_name import is_valid_ref_name
from plane.app.permissions import ROLE, allow_permission
from plane.app.serializers.agent_git import (
    AgentGitAccountSerializer,
    AgentGitConnectionSerializer,
    AgentGitPolicySerializer,
    AgentGithubDeviceAuthorizationSerializer,
)
from plane.app.views.base import BaseAPIView
from plane.db.models import (
    AgentGitAccount,
    AgentGitAccountState,
    AgentGitConnection,
    AgentGitConnectionStatus,
    AgentGitPolicy,
    AgentGitProvider,
    AgentGithubDeviceAuthorizationKind,
    ProjectMember,
    ProjectRepositoryBinding,
    Workspace,
)

logger = logging.getLogger("plane.app.views.agent")


LIVE_SEARCH_PAGE_SIZE = 20
LIVE_SEARCH_BUDGET_SECONDS = 25


def provider_error_response(error):
    return Response(error.as_response_body(), status=error.http_status)


def require_provider(provider):
    """Only ``github`` and ``gitlab`` are valid path segments; anything else is a 404."""
    if provider not in AgentGitProvider.values:
        raise Http404
    return provider


class AgentGitConnectionsEndpoint(BaseAPIView):
    @allow_permission([ROLE.ADMIN, ROLE.MEMBER], level="WORKSPACE")
    def get(self, request, slug):
        workspace = Workspace.objects.get(slug=slug)
        connections = list(AgentGitConnection.objects.filter(workspace=workspace).select_related("connected_by"))
        for connection in connections:
            if connection.provider == AgentGitProvider.GITHUB:
                github_connection.ensure_connected_admin(connection)
        return Response(AgentGitConnectionSerializer(connections, many=True).data, status=status.HTTP_200_OK)


class AgentGithubDeviceAuthorizationEndpoint(BaseAPIView):
    @allow_permission([ROLE.ADMIN], level="WORKSPACE")
    def post(self, request, slug):
        kind = request.data.get("kind", AgentGithubDeviceAuthorizationKind.USER)
        if kind not in AgentGithubDeviceAuthorizationKind.values:
            return Response({"error": "invalid_kind"}, status=status.HTTP_400_BAD_REQUEST)
        workspace = Workspace.objects.get(slug=slug)
        try:
            authorization = github_connection.start_device_authorization(workspace, request.user, kind)
        except ProviderError as error:
            return provider_error_response(error)
        return Response(
            AgentGithubDeviceAuthorizationSerializer(authorization).data,
            status=status.HTTP_201_CREATED,
        )


class AgentGithubDeviceAuthorizationPollEndpoint(BaseAPIView):
    @allow_permission([ROLE.ADMIN], level="WORKSPACE")
    def post(self, request, slug, pk):
        workspace = Workspace.objects.get(slug=slug)
        try:
            authorization = github_connection.poll_device_authorization(workspace, pk, request.user)
        except ProviderError as error:
            return provider_error_response(error)
        return Response(AgentGithubDeviceAuthorizationSerializer(authorization).data, status=status.HTTP_200_OK)


class AgentGithubDeviceAuthorizationCancelEndpoint(BaseAPIView):
    @allow_permission([ROLE.ADMIN], level="WORKSPACE")
    def post(self, request, slug, pk):
        workspace = Workspace.objects.get(slug=slug)
        authorization = github_connection.cancel_device_authorization(workspace, pk)
        return Response(AgentGithubDeviceAuthorizationSerializer(authorization).data, status=status.HTTP_200_OK)


class AgentGitConnectionEndpoint(BaseAPIView):
    @allow_permission([ROLE.ADMIN], level="WORKSPACE")
    def post(self, request, slug, provider):
        """Connect a self-hosted GitLab with a Group Access Token (GitHub uses the device flow)."""
        if require_provider(provider) != AgentGitProvider.GITLAB:
            raise Http404
        fields = {name: request.data.get(name) for name in ("base_url", "group_path", "token")}
        ca_bundle = request.data.get("ca_bundle") or None
        if not all(isinstance(value, str) and value.strip() for value in fields.values()) or not (
            ca_bundle is None or isinstance(ca_bundle, str)
        ):
            return Response({"error": "invalid_request", "provider": provider}, status=status.HTTP_400_BAD_REQUEST)
        workspace = Workspace.objects.get(slug=slug)
        try:
            connection, detached_groups = gitlab_connection.connect(
                workspace,
                request.user,
                base_url=fields["base_url"],
                group_path=fields["group_path"],
                token=fields["token"].strip(),
                ca_bundle=ca_bundle,
                request_host=request.get_host(),
            )
        except ProviderError as error:
            return provider_error_response(error)
        data = AgentGitConnectionSerializer(connection).data
        data["detached_groups"] = detached_groups
        return Response(data, status=status.HTTP_201_CREATED)

    @allow_permission([ROLE.ADMIN], level="WORKSPACE")
    def delete(self, request, slug, provider):
        require_provider(provider)
        workspace = Workspace.objects.get(slug=slug)
        revoke_url = ""
        try:
            if provider == AgentGitProvider.GITHUB:
                connection, revoke_in_provider = github_connection.disconnect(workspace)
            else:
                # GitLab disconnect is revoke-free: the admin revokes the token in GitLab.
                connection, revoke_url = gitlab_connection.disconnect(workspace)
                revoke_in_provider = True
        except ProviderError as error:
            return provider_error_response(error)
        data = AgentGitConnectionSerializer(connection).data
        data["revoke_in_provider"] = revoke_in_provider
        data["revoke_url"] = revoke_url
        return Response(data, status=status.HTTP_200_OK)


class AgentGitAccountsEndpoint(BaseAPIView):
    @allow_permission([ROLE.ADMIN, ROLE.MEMBER], level="WORKSPACE")
    def get(self, request, slug, provider):
        require_provider(provider)
        accounts = AgentGitAccount.objects.filter(workspace__slug=slug, provider=provider)
        return Response(AgentGitAccountSerializer(accounts, many=True).data, status=status.HTTP_200_OK)

    @allow_permission([ROLE.ADMIN], level="WORKSPACE")
    def post(self, request, slug, provider):
        """Attach one more GitLab group by its path (GitHub accounts come from the installation sync)."""
        if require_provider(provider) != AgentGitProvider.GITLAB:
            raise Http404
        group_path = request.data.get("group_path")
        if not isinstance(group_path, str):
            return Response({"error": "invalid_request", "provider": provider}, status=status.HTTP_400_BAD_REQUEST)
        workspace = Workspace.objects.get(slug=slug)
        try:
            account = gitlab_connection.add_group(workspace, request.user, group_path)
        except ProviderError as error:
            return provider_error_response(error)
        return Response(AgentGitAccountSerializer(account).data, status=status.HTTP_201_CREATED)


class AgentGithubAccountsSyncEndpoint(BaseAPIView):
    @allow_permission([ROLE.ADMIN], level="WORKSPACE")
    def post(self, request, slug):
        workspace = Workspace.objects.get(slug=slug)
        connection = git_connection.get_connection(workspace.id, AgentGitProvider.GITHUB)
        try:
            blocked = git_connection.status_error(connection)
            if blocked:
                blocked.provider = AgentGitProvider.GITHUB
                raise blocked
            token = github_connection.usable_token(connection.id)
            accounts = github_connection.sync_installations(connection, token)
        except ProviderError as error:
            return provider_error_response(error)
        return Response(AgentGitAccountSerializer(accounts, many=True).data, status=status.HTTP_200_OK)


class AgentGitAccountAttachEndpoint(BaseAPIView):
    @allow_permission([ROLE.ADMIN], level="WORKSPACE")
    def post(self, request, slug, provider, pk):
        """Attach one GitHub installation to the workspace.

        A GitLab group is never attached here, only by its path (on connect or
        through the accounts endpoint), because both check the group with the
        stored token. An ID alone would attach a group that the token never passed.
        """
        require_provider(provider)
        if provider != AgentGitProvider.GITHUB:
            return Response(
                {"error": "account_attach_not_supported", "provider": provider, "detail": "connect"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        with transaction.atomic():
            account = AgentGitAccount.objects.select_for_update().get(pk=pk, workspace__slug=slug, provider=provider)
            account.state = AgentGitAccountState.ATTACHED
            account.attached_by = request.user
            account.attached_at = timezone.now()
            account.removed_at = None
            account.save(update_fields=["state", "attached_by", "attached_at", "removed_at", "updated_at"])
        return Response(AgentGitAccountSerializer(account).data, status=status.HTTP_200_OK)


class AgentGitAccountDetailEndpoint(BaseAPIView):
    @allow_permission([ROLE.ADMIN], level="WORKSPACE")
    def delete(self, request, slug, provider, pk):
        """Remove one GitHub installation or GitLab group from Plane (a Plane-side detach).

        Uninstalling at GitHub needs the App private key, which Plane does not
        hold, so the GitHub response links to the installation settings. A GitLab
        group needs no change in GitLab, so its ``settings_url`` is empty.
        """
        require_provider(provider)
        account = AgentGitAccount.objects.get(pk=pk, workspace__slug=slug, provider=provider)
        try:
            with transaction.atomic():
                account = AgentGitAccount.objects.select_for_update().get(pk=account.pk)
                account.state = AgentGitAccountState.DETACHED
                account.removed_at = timezone.now()
                account.save(update_fields=["state", "removed_at", "updated_at"])
        except DatabaseError:
            logger.exception("removing account %s failed", pk)
            return Response(
                {"error": "account_remove_failed", "provider": provider},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        data = AgentGitAccountSerializer(account).data
        data["settings_url"] = (
            github_connection.installation_settings_url(account) if provider == AgentGitProvider.GITHUB else ""
        )
        return Response(data, status=status.HTTP_200_OK)


class AgentGitRepositoriesEndpoint(BaseAPIView):
    """Live repository search over the attached accounts (workspace Admins and Members).

    Each request reads one provider page (at most ``LIVE_SEARCH_PAGE_SIZE`` repositories) that
    matches ``search`` inside the group or installation of an attached account, and writes
    nothing. A repository is stored only when it is added to a project. ``bound_projects`` lists
    only the projects the caller is an active member of. ``exclude_project`` hides the
    repositories that project already has and reports how many it has.

    The cursor is ``<account id>:<provider cursor>``. Attached accounts are read in a fixed order:
    the next cursor stays on the same account while it has more pages, then moves to the next one.
    A GitLab group with no match, or one that the token lost, is passed over in the same request
    when another account follows.
    """

    @allow_permission([ROLE.ADMIN, ROLE.MEMBER], level="WORKSPACE")
    def get(self, request, slug):
        workspace = Workspace.objects.get(slug=slug)

        hidden, excluded_count = set(), None
        exclude_project = request.query_params.get("exclude_project")
        if exclude_project:
            try:
                exclude_project_id = uuid.UUID(exclude_project)
            except ValueError:
                return Response({"error": "invalid_exclude_project"}, status=status.HTTP_400_BAD_REQUEST)
            if not ProjectMember.objects.filter(
                workspace=workspace, project_id=exclude_project_id, member=request.user, is_active=True
            ).exists():
                return Response({"error": "You don't have the required permissions."}, status=status.HTTP_403_FORBIDDEN)
            bindings = ProjectRepositoryBinding.objects.filter(project_id=exclude_project_id, deleted_at__isnull=True)
            hidden = {(b.provider, b.host, b.external_repository_id) for b in bindings}
            excluded_count = len(hidden)

        accounts = AgentGitAccount.objects.filter(
            workspace=workspace,
            state=AgentGitAccountState.ATTACHED,
            connection__status=AgentGitConnectionStatus.CONNECTED,
            connection__deleted_at__isnull=True,
        )
        provider = request.query_params.get("provider")
        if provider:
            accounts = accounts.filter(provider=provider)
        accounts = list(accounts.select_related("connection").order_by("provider", "id"))

        position, provider_cursor = 0, None
        cursor = request.query_params.get("cursor")
        if cursor:
            account_id, _, provider_cursor = cursor.partition(":")
            try:
                position = [str(account.id) for account in accounts].index(str(uuid.UUID(account_id)))
            except ValueError:
                return Response({"error": "invalid_cursor"}, status=status.HTTP_400_BAD_REQUEST)

        infos, next_cursor, account = [], None, None
        if accounts:
            search = (request.query_params.get("search") or "").strip()
            deadline = http.new_deadline(LIVE_SEARCH_BUDGET_SECONDS)
            while True:
                account = accounts[position]
                # An empty or lost GitLab group would otherwise hide the groups after it.
                can_skip = account.provider == AgentGitProvider.GITLAB and position + 1 < len(accounts)
                try:
                    page = client_for(account, deadline).search_repositories(
                        account, search, provider_cursor or None, deadline=deadline
                    )
                except ProviderError as error:
                    lost = error.code == "gitlab_unexpected_response" and error.detail in ("HTTP 403", "HTTP 404")
                    if not (can_skip and lost):
                        return provider_error_response(error)
                    logger.warning("repository search skipped account %s: %s", account.id, error.detail)
                else:
                    if not can_skip or page.repositories or page.next_cursor:
                        break
                position, provider_cursor = position + 1, None
            infos = page.repositories[:LIVE_SEARCH_PAGE_SIZE]
            if page.next_cursor:
                next_cursor = f"{account.id}:{page.next_cursor}"
            elif position + 1 < len(accounts):
                next_cursor = f"{accounts[position + 1].id}:"

        host = account.connection.host if account else ""
        infos = [info for info in infos if (account.provider, host, info.external_id) not in hidden]
        projects_by_repository = git_connection.visible_projects_by_repository(
            request.user, workspace, external_repository_ids={info.external_id for info in infos}
        )
        results = []
        for info in infos:
            # GitHub reads by owner/name. Bindings still store the stable numeric ID.
            locator = info.full_name if account.provider == AgentGitProvider.GITHUB else info.external_id
            results.append(
                {
                    "id": f"{account.id}:{locator}",
                    "provider": account.provider,
                    "host": host,
                    "account_id": str(account.id),
                    "account_login": account.login,
                    "account_type": account.account_type,
                    "external_id": locator,
                    "full_name": info.full_name,
                    "owner_login": info.owner_login,
                    "private": info.private,
                    "default_branch": info.default_branch,
                    "web_url": info.web_url,
                    "bound_projects": projects_by_repository.get((account.provider, host, info.external_id), []),
                    # A repository without a usable default branch cannot be bound.
                    "available": is_valid_ref_name(info.default_branch),
                }
            )
        body = {"results": results, "next_cursor": next_cursor}
        if excluded_count is not None:
            body["excluded_count"] = excluded_count
        return Response(body, status=status.HTTP_200_OK)


class AgentGitPolicyEndpoint(BaseAPIView):
    """Change-request policy per provider: members read, admins change."""

    @allow_permission([ROLE.ADMIN, ROLE.MEMBER], level="WORKSPACE")
    def get(self, request, slug, provider):
        require_provider(provider)
        workspace = Workspace.objects.get(slug=slug)
        return Response(git_connection.change_request_policy(workspace.id, provider), status=status.HTTP_200_OK)

    @allow_permission([ROLE.ADMIN], level="WORKSPACE")
    def patch(self, request, slug, provider):
        require_provider(provider)
        workspace = Workspace.objects.get(slug=slug)
        serializer = AgentGitPolicySerializer(data=request.data, partial=True)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)
        with transaction.atomic():
            policy, _ = AgentGitPolicy.objects.select_for_update().get_or_create(workspace=workspace, provider=provider)
            for name, value in serializer.validated_data.items():
                setattr(policy, name, value)
            policy.save()
        return Response(git_connection.change_request_policy(workspace.id, provider), status=status.HTTP_200_OK)
