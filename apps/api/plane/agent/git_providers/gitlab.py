# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Self-hosted GitLab client for the provider-neutral interface."""

# Python imports
import logging
import re
from urllib.parse import urlsplit

# Module imports
from plane.agent.git_providers import http
from plane.agent.git_providers.base import ProviderError, RepositoryInfo, RepositoryPage, fits_catalog

logger = logging.getLogger("plane.agent.git_providers.gitlab")

PROVIDER = "gitlab"
# GitLab builds a group project page with include_subgroups slowly (about 7 s for 100 projects on a
# self-hosted server), which runs past the 10 s read timeout; small pages stay well under it.
PAGE_SIZE = 20
_VERSION = re.compile(r"^(\d+)\.(\d+)")


def parse_gitlab_version(raw):
    """Return ``(major, minor)`` of a GitLab version such as ``18.10.3-ee``, or ``None``."""
    match = _VERSION.match(str(raw or ""))
    return (int(match.group(1)), int(match.group(2))) if match else None


def token_headers(token):
    return {"PRIVATE-TOKEN": token, "Accept": "application/json"}


def raise_for_status(response):
    """A 401 means the token is no longer valid; a 403 refuses one resource only."""
    if response.status_code == 401:
        raise ProviderError("gitlab_token_invalid", PROVIDER, http_status=409)
    if response.status_code != 200:
        raise ProviderError("gitlab_unexpected_response", PROVIDER, f"HTTP {response.status_code}", http_status=502)


def unexpected_body(detail):
    """A GitLab answer whose JSON does not have the documented shape."""
    return ProviderError("gitlab_unexpected_response", PROVIDER, detail, http_status=502)


class GitlabClient:
    def __init__(self, connection, token):
        self.connection = connection
        self._token = token

    def get(self, path, params=None, deadline=None):
        return http.request(
            "GET",
            f"{self.connection.base_url}/api/v4/{path}",
            provider=PROVIDER,
            headers=token_headers(self._token),
            params=params,
            ca_bundle=self.connection.ca_bundle,
            deadline=deadline,
        )

    def _parse_project(self, item):
        """Return the :class:`RepositoryInfo` of one project, or ``None`` when it must not reach the catalog."""
        if not isinstance(item, dict) or item.get("id") is None or not item.get("path_with_namespace"):
            raise unexpected_body("project")
        expected = urlsplit(self.connection.base_url)
        external_id = str(item["id"])[:64]
        try:
            clone = urlsplit(str(item.get("http_url_to_repo") or ""))
            clone_port = clone.port
        except ValueError:
            clone, clone_port = None, None
        # A project whose clone URL points at another host or scheme is skipped,
        # so the Worker is never sent to a third host through an API response.
        if (
            clone is None
            or clone.scheme != expected.scheme
            or clone.hostname != expected.hostname
            or clone_port != expected.port
        ):
            logger.warning("gitlab project %s skipped: clone URL is not on the connection host", external_id)
            return None
        path = str(item["path_with_namespace"])
        namespace = item.get("namespace")
        info = RepositoryInfo(
            external_id=str(item["id"]),
            full_name=path,
            owner_login=str(
                (namespace.get("full_path") if isinstance(namespace, dict) else None) or path.rsplit("/", 1)[0]
            ),
            private=item.get("visibility") != "public",
            default_branch=str(item.get("default_branch") or ""),
            clone_url=str(item["http_url_to_repo"]),
            web_url=str(item.get("web_url") or ""),
        )
        if not fits_catalog(info):
            logger.warning("gitlab project %s skipped: a value is too long for the catalog", external_id)
            return None
        return info

    def search_repositories(self, account, keyword, cursor=None, deadline=None):
        try:
            page = int(cursor or 1)
        except ValueError:
            raise ProviderError("invalid_cursor", PROVIDER, http_status=400)
        if page < 1:
            raise ProviderError("invalid_cursor", PROVIDER, http_status=400)
        response = self.get(
            f"groups/{account.external_id}/projects",
            params={
                "search": keyword,
                # Match the subgroup path too, so "vtc/nt" or a subgroup name finds its projects.
                "search_namespaces": "true",
                "include_subgroups": "true",
                "with_shared": "false",
                "archived": "false",
                "per_page": PAGE_SIZE,
                "page": page,
            },
            deadline=deadline,
        )
        raise_for_status(response)
        items = response.json()
        if not isinstance(items, list):
            raise unexpected_body("projects")
        repositories = []
        for item in items[:PAGE_SIZE]:
            info = self._parse_project(item)
            if info is not None:
                repositories.append(info)
        # GitLab sends an empty X-Next-Page on the last page.
        next_page = (response.header("X-Next-Page") or "").strip()
        return RepositoryPage(repositories=repositories, next_cursor=next_page or None)

    def get_repository(self, account, external_id, deadline=None):
        """Read one project and return it only when it lies inside the configured group (subgroups included).

        The check uses the project path, so a project shared into the group from another
        namespace is refused. Anything that is not a numeric project ID is refused before a request.
        """
        if not re.fullmatch(r"[0-9]{1,20}", external_id):
            raise ProviderError("invalid_repository", PROVIDER, http_status=400)
        response = self.get(f"projects/{int(external_id)}", deadline=deadline)
        if response.status_code in (403, 404):
            raise ProviderError("repository_not_found", PROVIDER, http_status=404)
        raise_for_status(response)
        item = response.json()
        if not isinstance(item, dict):
            raise unexpected_body("project")
        info = self._parse_project(item)
        group = str(account.login or "").strip("/")
        if info is None or item.get("archived") or not group or not info.full_name.startswith(f"{group}/"):
            raise ProviderError("repository_not_found", PROVIDER, http_status=404)
        return info
