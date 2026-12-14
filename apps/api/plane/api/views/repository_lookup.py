# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

# Python imports
import re
from urllib.parse import urlsplit

# Django imports
from django.db.models import Exists, OuterRef, Q

# Third party imports
from rest_framework import status
from rest_framework.response import Response

# Module imports
from plane.api.views.base import BaseAPIView
from plane.db.models import ProjectMember, ProjectRepositoryBinding, Workspace, WorkspaceMember

# user@host:path (the form git prints for SSH remotes). The host has no slash,
# so a URL with a scheme or a plain host/path remote never matches.
_SCP_REMOTE = re.compile(r"^(?:[^@/\s]+@)?(?P<host>[^:/\s@]+):(?P<path>[^/].*)$")
_URL_SCHEMES = {"http", "https", "ssh", "git"}
_HTTP_SCHEMES = {"http", "https"}
# ProjectRepositoryBinding.full_name max_length: a longer tail can never match.
_MAX_FULL_NAME_LENGTH = 512


def _is_http_remote(remote: str) -> bool:
    if not isinstance(remote, str) or "://" not in remote:
        return False
    return remote.strip().split("://", 1)[0].lower() in _HTTP_SCHEMES


def _has_full_path(remote: str) -> bool:
    """True for an HTTP(S) remote or a scheme-less host/path one: both carry the mount path."""
    if _is_http_remote(remote):
        return True
    return isinstance(remote, str) and "://" not in remote and not _SCP_REMOTE.match(remote.strip())


def normalize_remote(remote: str) -> tuple[str, str] | None:
    """Return (host, full_name) in lower case for a git remote, or None.

    Accepted forms: git@host:group/repo.git, ssh://git@host[:port]/group/repo.git,
    https://[user@]host[:port]/group/repo[.git][/] and host/group/repo.
    """
    if not isinstance(remote, str):
        return None
    remote = remote.strip()
    if not remote or any(c.isspace() for c in remote):
        return None

    if "://" in remote:
        try:
            parts = urlsplit(remote)
            host = parts.hostname
        except ValueError:
            return None
        if parts.scheme.lower() not in _URL_SCHEMES or not host:
            return None
        path = parts.path
    else:
        scp = _SCP_REMOTE.match(remote)
        if scp:
            host, path = scp.group("host"), scp.group("path")
        else:
            host, _, path = remote.partition("/")

    path = path.strip("/")
    if path.lower().endswith(".git"):
        path = path[: -len(".git")]
    path = path.strip("/")

    host = host.lower()
    full_name = path.lower()
    segments = full_name.split("/")
    if not host or len(segments) < 2 or not all(segments):
        return None
    return host, full_name


class UserRepositoryProjectsEndpoint(BaseAPIView):
    """List the projects of the caller that contain a git repository.

    With include_binding=true, include the matching binding ID in each project and
    treat an invalid remote as an empty result.
    """

    def get(self, request):
        include_binding = request.GET.get("include_binding") == "true"
        normalized = normalize_remote(request.GET.get("remote", ""))
        if normalized is None:
            if include_binding:
                return Response([])
            return Response({"error": "invalid_remote"}, status=status.HTTP_400_BAD_REQUEST)
        host, full_name = normalized

        # A GitLab instance mounted under a path (https://host/gitlab/group/repo.git)
        # stores the binding as group/repo: also try each shorter tail of the path,
        # and keep such a match only when its clone URL is the requested repository.
        # Only tails that fit in full_name can match, so build them from the end of the path.
        segments = full_name.split("/")
        tails = []
        tail = segments[-1]
        for segment in reversed(segments[1:-1]):
            tail = f"{segment}/{tail}"
            if len(tail) > _MAX_FULL_NAME_LENGTH:
                break
            tails.append(tail)
        name_filter = Q(full_name__iexact=full_name)
        for tail in tails:
            name_filter |= Q(full_name__iexact=tail)
        # An HTTP(S) or host/path remote carries the full path, mount included: check it
        # against an HTTP(S) clone URL even when the name matches. SSH remotes omit the mount path.
        full_path_remote = _has_full_path(request.GET.get("remote", ""))

        bindings = (
            ProjectRepositoryBinding.objects.filter(
                name_filter,
                host__iexact=host,
                deleted_at__isnull=True,
                project__archived_at__isnull=True,
                project__deleted_at__isnull=True,
                workspace__deleted_at__isnull=True,
            )
            .filter(
                Exists(
                    ProjectMember.objects.filter(
                        project_id=OuterRef("project_id"),
                        member=request.user,
                        is_active=True,
                    )
                ),
                Exists(
                    WorkspaceMember.objects.filter(
                        workspace_id=OuterRef("workspace_id"),
                        member=request.user,
                        is_active=True,
                    )
                ),
            )
            .values(
                "id", "project_id", "project__identifier", "project__name", "workspace__slug", "full_name", "clone_url"
            )
            .order_by("workspace__slug", "project__identifier", "project_id", "created_at", "id")
        )

        # A project may bind the same repository more than once; list it once.
        projects = {}
        for row in bindings:
            clone_matches = normalize_remote(row["clone_url"]) == normalized
            if row["full_name"].lower() != full_name and not clone_matches:
                continue
            if full_path_remote and _is_http_remote(row["clone_url"]) and not clone_matches:
                continue
            projects.setdefault(
                row["project_id"],
                {
                    "workspace_slug": row["workspace__slug"],
                    "project_id": str(row["project_id"]),
                    "identifier": row["project__identifier"],
                    "name": row["project__name"],
                    **({"repository_binding": str(row["id"])} if include_binding else {}),
                },
            )
        return Response(list(projects.values()), status=status.HTTP_200_OK)


class UserWorkspacesEndpoint(BaseAPIView):
    """List the workspaces where the caller is an active member."""

    def get(self, request):
        workspaces = (
            Workspace.objects.filter(
                Exists(
                    WorkspaceMember.objects.filter(
                        workspace_id=OuterRef("id"),
                        member=request.user,
                        is_active=True,
                    )
                )
            )
            .order_by("name", "slug")
            .values("slug", "name")
        )
        return Response(list(workspaces), status=status.HTTP_200_OK)
