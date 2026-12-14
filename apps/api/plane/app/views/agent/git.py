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
from django.db.models import Exists, OuterRef
from django.http import Http404
from django.utils import timezone

# Third party imports
from rest_framework import status
from rest_framework.response import Response

# Module imports
from plane.agent.git_providers.base import ProviderError
from plane.agent.services import git_connection, github_connection, gitlab_connection
from plane.agent.services.branch_name import is_valid_ref_name
from plane.app.permissions import ROLE, allow_permission
from plane.app.serializers.agent_git import (
    AgentGitAccountSerializer,
    AgentGitConnectionSerializer,
    AgentGitPolicySerializer,
    AgentGitRepositorySerializer,
    AgentGithubDeviceAuthorizationSerializer,
)
from plane.app.views.base import BaseAPIView
from plane.bgtasks.agent_git_catalog_task import refresh_agent_git_catalog
from plane.db.models import (
    AgentGitAccount,
    AgentGitAccountState,
    AgentGitConnection,
    AgentGitConnectionStatus,
    AgentGitPolicy,
    AgentGitProvider,
    AgentGitRepository,
    AgentGithubDeviceAuthorizationKind,
    ProjectMember,
    ProjectRepositoryBinding,
    Workspace,
)

logger = logging.getLogger("plane.app.views.agent")


REPOSITORY_PAGE_SIZE = 100


def provider_error_response(error):
    return Response(error.as_response_body(), status=error.http_status)


def require_provider(provider):
    """Only ``github`` and ``gitlab`` are valid path segments; anything else is a 404."""
    if provider not in AgentGitProvider.values:
        raise Http404
    return provider


def enqueue_catalog_refresh(connection_id):
    # The task gets the connection ID only; it reads the token itself.
    connection_id = str(connection_id)
    transaction.on_commit(lambda: refresh_agent_git_catalog.delay(connection_id))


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
            connection = gitlab_connection.connect(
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
        enqueue_catalog_refresh(connection.id)
        return Response(AgentGitConnectionSerializer(connection).data, status=status.HTTP_201_CREATED)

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
        if any(account.state == AgentGitAccountState.ATTACHED for account in accounts):
            enqueue_catalog_refresh(connection.id)
        return Response(AgentGitAccountSerializer(accounts, many=True).data, status=status.HTTP_200_OK)


class AgentGitAccountAttachEndpoint(BaseAPIView):
    @allow_permission([ROLE.ADMIN], level="WORKSPACE")
    def post(self, request, slug, provider, pk):
        """Attach one GitHub installation to the workspace.

        A GitLab connection has one group per token, chosen on connect, so a
        GitLab group is never attached here: an old group attached with a new
        token would read that group with a token that was not made for it.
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
            enqueue_catalog_refresh(account.connection_id)
        return Response(AgentGitAccountSerializer(account).data, status=status.HTTP_200_OK)


class AgentGitAccountDetailEndpoint(BaseAPIView):
    @allow_permission([ROLE.ADMIN], level="WORKSPACE")
    def delete(self, request, slug, provider, pk):
        """Remove one GitHub installation from Plane (a Plane-side detach).

        Uninstalling at GitHub needs the App private key, which Plane does not
        hold, so the response links to the GitHub installation settings.
        """
        require_provider(provider)
        if provider != AgentGitProvider.GITHUB:
            return Response(
                {"error": "account_remove_not_supported", "provider": provider, "detail": "disconnect"},
                status=status.HTTP_400_BAD_REQUEST,
            )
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
        data["settings_url"] = github_connection.installation_settings_url(account)
        return Response(data, status=status.HTTP_200_OK)


class AgentGitRepositoriesEndpoint(BaseAPIView):
    """Repositories of attached accounts on connected connections (workspace Admins and Members).

    A repository may be in many projects. ``bound_projects`` lists only the
    projects the caller is an active member of. ``exclude_project`` hides the
    repositories that project already has and reports how many it hid.
    """

    @allow_permission([ROLE.ADMIN, ROLE.MEMBER], level="WORKSPACE")
    def get(self, request, slug):
        workspace = Workspace.objects.get(slug=slug)
        queryset = AgentGitRepository.objects.filter(
            workspace=workspace,
            account__state=AgentGitAccountState.ATTACHED,
            account__deleted_at__isnull=True,
            account__connection__status=AgentGitConnectionStatus.CONNECTED,
            account__connection__deleted_at__isnull=True,
        ).select_related("account", "account__connection")

        excluded_count = None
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
            in_project = ProjectRepositoryBinding.objects.filter(
                project_id=exclude_project_id,
                deleted_at__isnull=True,
                provider=OuterRef("provider"),
                host=OuterRef("account__connection__host"),
                external_repository_id=OuterRef("external_id"),
            )
            queryset = queryset.annotate(in_project=Exists(in_project))
            # Counted over the whole eligible catalog, not the page or the search.
            excluded_count = queryset.filter(in_project=True).count()
            queryset = queryset.filter(in_project=False)

        provider = request.query_params.get("provider")
        if provider:
            queryset = queryset.filter(provider=provider)
        owner = request.query_params.get("owner")
        if owner:
            queryset = queryset.filter(owner_login=owner)
        search = (request.query_params.get("search") or "").strip()
        if search:
            queryset = queryset.filter(full_name__icontains=search)
        try:
            offset = max(int(request.query_params.get("cursor") or 0), 0)
        except ValueError:
            return Response({"error": "invalid_cursor"}, status=status.HTTP_400_BAD_REQUEST)
        rows = list(
            queryset.order_by("provider", "owner_login", "full_name")[offset : offset + REPOSITORY_PAGE_SIZE + 1]
        )
        next_cursor = str(offset + REPOSITORY_PAGE_SIZE) if len(rows) > REPOSITORY_PAGE_SIZE else None
        rows = rows[:REPOSITORY_PAGE_SIZE]
        results = AgentGitRepositorySerializer(rows, many=True).data
        projects_by_repository = git_connection.visible_projects_by_repository(
            request.user, workspace, external_repository_ids={row.external_id for row in rows}
        )
        for row, item in zip(rows, results):
            key = (row.provider, row.account.connection.host, row.external_id)
            item["bound_projects"] = projects_by_repository.get(key, [])
            # A repository without a usable default branch cannot be bound.
            item["available"] = is_valid_ref_name(row.default_branch)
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
