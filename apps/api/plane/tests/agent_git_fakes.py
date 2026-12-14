# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Test doubles for the Git provider HTTP seam.

Every provider call in ``plane.agent`` goes through
``plane.agent.git_providers.http.request``. Tests replace that one function
with :class:`FakeProviderHttp`, so no test opens a network connection.
"""

import json
import re
import threading
from pathlib import Path
from urllib.parse import urlsplit

from plane.agent.git_providers.base import ProviderError
from plane.agent.git_providers.http import HttpResponse

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def load_fixture(*parts):
    """Load a JSON fixture from ``plane/tests/fixtures``."""
    with open(FIXTURES_DIR.joinpath(*parts), encoding="utf-8") as handle:
        return json.load(handle)


def json_response(status_code=200, body=None, headers=None):
    payload = b"" if body is None else json.dumps(body).encode()
    all_headers = {"Content-Type": "application/json"}
    all_headers.update(headers or {})
    return HttpResponse(status_code=status_code, headers=all_headers, content=payload)


def text_response(status_code=200, text="", headers=None):
    all_headers = {"Content-Type": "text/html"}
    all_headers.update(headers or {})
    return HttpResponse(status_code=status_code, headers=all_headers, content=text.encode())


class FakeProviderHttp:
    """Route provider requests to scripted responses.

    Routes are keyed by ``(METHOD, path)`` where ``path`` is the URL path
    without the query string, optionally prefixed by the host
    (``"github.com/login/device/code"``). A route value is a response, an
    exception, a callable ``(call) -> response`` or a list of these that is
    consumed in order (the last item repeats).
    """

    def __init__(self):
        self.routes = {}
        self.calls = []
        self._lock = threading.Lock()

    def add(self, method, path, *responses):
        self.routes[(method.upper(), path)] = list(responses)
        return self

    def count(self, method=None, path=None):
        return len(
            [
                call
                for call in self.calls
                if (method is None or call["method"] == method.upper())
                and (path is None or path in (call["path"], call["host_path"]))
            ]
        )

    def __call__(self, method, url, **kwargs):
        parts = urlsplit(url)
        call = {
            "method": method.upper(),
            "url": url,
            "host": parts.hostname,
            "path": parts.path,
            "host_path": f"{parts.hostname}{parts.path}",
            "query": parts.query,
            **kwargs,
        }
        with self._lock:
            self.calls.append(call)
            responses = self.routes.get((call["method"], call["host_path"])) or self.routes.get(
                (call["method"], call["path"])
            )
            if responses is None:
                served = self.serve_catalog(call)
                if served is None:
                    raise AssertionError(f"Unexpected provider call: {method} {url}")
                return served
            item = responses[0] if len(responses) == 1 else responses.pop(0)
        if callable(item) and not isinstance(item, HttpResponse):
            item = item(call)
        if isinstance(item, (Exception, ProviderError)):
            raise item
        return item

    def serve_catalog(self, call):
        """Answer the single-repository and installation reads from the repository rows in the test database.

        A route scripted with :meth:`add` always wins. Without one, a repository that a test created with
        ``make_catalog`` is served as the provider would serve it, so a test that binds a repository does
        not repeat the provider answer. Any other call is unexpected.
        """
        from plane.db.models import AgentGitRepository

        if call["method"] != "GET":
            return None
        path = call["path"]
        github_one = re.fullmatch(r"/repos/([^/]+/[^/]+)", path) if call["host"] == "api.github.com" else None
        gitlab_one = re.fullmatch(r"/api/v4/projects/(\d+)", path)
        gitlab_all = re.fullmatch(r"/api/v4/groups/([^/]+)/projects", path)
        if github_one:
            row = AgentGitRepository.objects.filter(provider="github", full_name=github_one.group(1)).first()
            return json_response(200, github_json(row)) if row else json_response(404, {"message": "Not Found"})
        if path == "/search/repositories":
            query = call["params"]["q"]
            keyword, scope = query.rsplit(" ", 1) if " " in query else ("", query)
            owner = scope.split(":", 1)[1]
            rows = AgentGitRepository.objects.filter(
                provider="github", owner_login=owner, full_name__icontains=keyword
            ).order_by("full_name")
            page, size = call["params"]["page"], call["params"]["per_page"]
            end = page * size
            headers = (
                {"Link": f'<https://api.github.com/search/repositories?page={page + 1}>; rel="next"'}
                if rows.count() > end
                else {}
            )
            return json_response(200, {"items": [github_json(row) for row in rows[end - size : end]]}, headers)
        if gitlab_one:
            row = AgentGitRepository.objects.filter(provider="gitlab", external_id=gitlab_one.group(1)).first()
            return json_response(200, gitlab_json(row)) if row else json_response(404, {"message": "404 Not found"})
        if gitlab_all:
            keyword = call["params"]["search"]
            rows = AgentGitRepository.objects.filter(
                provider="gitlab", account__external_id=gitlab_all.group(1), full_name__icontains=keyword
            ).order_by("full_name")
            return json_response(200, [gitlab_json(row) for row in rows[:20]], headers={"X-Next-Page": ""})
        return None


def github_json(row):
    return {
        "id": int(row.external_id),
        "name": row.full_name.split("/")[-1],
        "full_name": row.full_name,
        "owner": {"login": row.owner_login},
        "private": row.private,
        "default_branch": row.default_branch,
        "clone_url": row.clone_url,
        "html_url": row.web_url,
    }


def gitlab_json(row):
    return {
        "id": int(row.external_id),
        "path_with_namespace": row.full_name,
        "namespace": {"full_path": row.owner_login},
        "visibility": "private" if row.private else "public",
        "default_branch": row.default_branch,
        "http_url_to_repo": row.clone_url,
        "web_url": row.web_url,
    }


def install_fake_http(mocker, fake=None):
    """Patch the provider HTTP seam with ``fake`` and return it."""
    fake = fake or FakeProviderHttp()
    mocker.patch("plane.agent.git_providers.http.request", side_effect=fake)
    return fake
