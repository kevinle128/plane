# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""GitHub client for the provider-neutral interface."""

# Python imports
import logging
import re
from urllib.parse import parse_qs, urlsplit

# Module imports
from plane.agent.git_providers import http
from plane.agent.git_providers.base import ProviderError, RepositoryInfo, RepositoryPage, fits_catalog

logger = logging.getLogger("plane.agent.git_providers.github")

PROVIDER = "github"
GITHUB_HOST = "github.com"
GITHUB_API_URL = "https://api.github.com"
PAGE_SIZE = 20
_REPOSITORY_NAME = re.compile(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+")


def api_headers(token):
    return {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def has_next_page(response):
    return 'rel="next"' in (response.header("Link") or "")


def raise_for_status(response):
    """Map a GitHub error status to a reason code. A 401 means the token is no longer valid."""
    if response.status_code == 401:
        raise ProviderError("github_token_invalid", PROVIDER, http_status=409)
    if response.status_code != 200:
        raise ProviderError("github_unexpected_response", PROVIDER, f"HTTP {response.status_code}", http_status=502)


def unexpected_body(detail):
    """A GitHub answer whose JSON does not have the documented shape."""
    return ProviderError("github_unexpected_response", PROVIDER, detail, http_status=502)


def _on_github(url):
    parts = urlsplit(url or "")
    return parts.scheme == "https" and parts.hostname == GITHUB_HOST


def _parse_repository(item):
    """Return the :class:`RepositoryInfo` of one repository, or ``None`` when it must not reach the catalog."""
    if not isinstance(item, dict) or item.get("id") is None or not item.get("full_name"):
        raise unexpected_body("repository")
    # Only GitHub-hosted clone URLs reach the catalog, so the Worker is
    # never pointed at another host through an API response.
    if not _on_github(item.get("clone_url")):
        return None
    full_name = str(item["full_name"])
    owner = item.get("owner")
    info = RepositoryInfo(
        external_id=str(item["id"]),
        full_name=full_name,
        owner_login=str((owner.get("login") if isinstance(owner, dict) else None) or full_name.split("/")[0]),
        private=bool(item.get("private", True)),
        default_branch=str(item.get("default_branch") or ""),
        clone_url=str(item["clone_url"]),
        web_url=str(item.get("html_url") or ""),
    )
    if not fits_catalog(info):
        logger.warning("github repository %s skipped: a value is too long for the catalog", info.external_id[:64])
        return None
    return info


class GithubClient:
    def __init__(self, connection, token):
        self.connection = connection
        self._token = token

    def search_repositories(self, account, keyword, cursor=None, deadline=None):
        try:
            page = int(cursor or 1)
        except ValueError:
            raise ProviderError("invalid_cursor", PROVIDER, http_status=400)
        if page < 1:
            raise ProviderError("invalid_cursor", PROVIDER, http_status=400)
        scope = "user" if account.account_type == "User" else "org"
        # Keep user-entered qualifiers inside a literal term.
        if any(character in keyword for character in ':"\\'):
            keyword = '"' + keyword.replace('"', "").replace("\\", "") + '"'
        response = http.request(
            "GET",
            f"{GITHUB_API_URL}/search/repositories",
            provider=PROVIDER,
            headers=api_headers(self._token),
            params={"q": f"{keyword} {scope}:{account.login}".strip(), "per_page": PAGE_SIZE, "page": page},
            deadline=deadline,
        )
        raise_for_status(response)
        items = response.json_object().get("items")
        if not isinstance(items, list):
            raise unexpected_body("items")
        repositories = []
        for item in items[:PAGE_SIZE]:
            info = _parse_repository(item)
            if info is not None and self._belongs_to(account, info):
                repositories.append(info)
        next_link = re.search(r'<([^>]+)>;\s*rel="next"', response.header("Link") or "")
        next_page = parse_qs(urlsplit(next_link[1]).query).get("page", [None])[0] if next_link else None
        return RepositoryPage(repositories=repositories, next_cursor=next_page)

    @staticmethod
    def _belongs_to(account, info):
        login = account.login.casefold()
        return info.owner_login.casefold() == login and info.full_name.split("/")[0].casefold() == login

    def get_repository(self, account, external_id, deadline=None):
        if not _REPOSITORY_NAME.fullmatch(external_id) or external_id.split("/")[1] in (".", ".."):
            raise ProviderError("invalid_repository", PROVIDER, http_status=400)
        if external_id.split("/")[0].casefold() != account.login.casefold():
            raise ProviderError("repository_not_found", PROVIDER, http_status=404)
        response = http.request(
            "GET",
            f"{GITHUB_API_URL}/repos/{external_id}",
            provider=PROVIDER,
            headers=api_headers(self._token),
            deadline=deadline,
        )
        if response.status_code in (403, 404):
            raise ProviderError("repository_not_found", PROVIDER, http_status=404)
        raise_for_status(response)
        info = _parse_repository(response.json_object())
        if info is None or not self._belongs_to(account, info):
            raise ProviderError("repository_not_found", PROVIDER, http_status=404)
        return info
