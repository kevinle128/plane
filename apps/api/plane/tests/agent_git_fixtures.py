# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Shared fixtures for the Git provider tests.

Import the fixtures you need into a test module, for example
``from plane.tests.agent_git_fixtures import fake_http, github_app_env``.
"""

import logging
from datetime import timedelta
from urllib.parse import quote
from uuid import uuid4

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from plane.db.models import User, WorkspaceMember
from plane.tests.agent_git_fakes import install_fake_http, json_response

GITHUB_ACCESS_TOKEN = "ghu_ACCESS_TOKEN_VALUE_0001"
GITHUB_REFRESH_TOKEN = "ghr_REFRESH_TOKEN_VALUE_0001"
GITHUB_DEVICE_CODE = "device-code-secret-0001"
GITHUB_CLIENT_SECRET = "github-app-client-secret-0001"

AGENT_LOGGERS = ("plane.agent", "plane.app.views.agent")


@pytest.fixture
def fake_http(mocker):
    mocker.patch("plane.agent.services.github_connection.installation_token", return_value="installation-test")
    return install_fake_http(mocker)


@pytest.fixture
def github_app_env(monkeypatch):
    monkeypatch.setenv("GITHUB_APP_CLIENT_ID", "Iv1.testclientid")
    monkeypatch.setenv("GITHUB_APP_CLIENT_SECRET", GITHUB_CLIENT_SECRET)
    monkeypatch.setenv("GITHUB_APP_SLUG", "plane-agents-test")


@pytest.fixture
def agent_caplog(caplog):
    """Capture every record of the agent loggers, whatever their propagation."""
    caplog.set_level(logging.DEBUG)
    loggers = [logging.getLogger(name) for name in AGENT_LOGGERS]
    for logger in loggers:
        logger.addHandler(caplog.handler)
        logger.setLevel(logging.DEBUG)
    yield caplog
    for logger in loggers:
        logger.removeHandler(caplog.handler)


def make_workspace_user(workspace, role, is_active=True):
    user = User.objects.create(
        email=f"user-{uuid4().hex[:8]}@plane.so",
        username=uuid4().hex,
        first_name="Role",
        last_name=str(role),
    )
    WorkspaceMember.objects.create(workspace=workspace, member=user, role=role, is_active=is_active)
    return user


def client_for_user(user):
    client = APIClient()
    client.force_authenticate(user=user)
    return client


@pytest.fixture
def member_client(db, workspace):
    return client_for_user(make_workspace_user(workspace, 15))


@pytest.fixture
def guest_client(db, workspace):
    return client_for_user(make_workspace_user(workspace, 5))


def github_device_code_response(expires_in=900, interval=5):
    return json_response(
        200,
        {
            "device_code": GITHUB_DEVICE_CODE,
            "user_code": "WDJB-MJHT",
            "verification_uri": "https://github.com/login/device",
            "expires_in": expires_in,
            "interval": interval,
        },
    )


def github_token_response(access_token=GITHUB_ACCESS_TOKEN, refresh_token=GITHUB_REFRESH_TOKEN):
    return json_response(
        200,
        {
            "access_token": access_token,
            "expires_in": 28800,
            "refresh_token": refresh_token,
            "refresh_token_expires_in": 15897600,
            "scope": "",
            "token_type": "bearer",
        },
    )


def github_error_response(error):
    # GitHub answers device-flow polling errors with HTTP 200 and an error body.
    return json_response(200, {"error": error, "error_description": error})


def github_user_response(login="octo-admin", user_id=101):
    return json_response(200, {"login": login, "id": user_id, "type": "User"})


def add_github_connect_routes(fake, token_response=None, installations=None):
    """Script a full successful device flow (start, token, user, installations)."""
    fake.add("POST", "github.com/login/device/code", github_device_code_response())
    fake.add("POST", "github.com/login/oauth/access_token", token_response or github_token_response())
    fake.add("GET", "api.github.com/user", github_user_response())
    fake.add(
        "GET",
        "api.github.com/user/installations",
        json_response(200, {"total_count": len(installations or []), "installations": installations or []}),
    )
    return fake


def device_authorization_url(slug, auth_id=None, action=None):
    base = f"/api/workspaces/{slug}/agent-git/github/device-authorizations/"
    if auth_id is None:
        return base
    return f"{base}{auth_id}/{action}/"


def connect_github(client, slug, fake, **routes):
    """Run start + poll through the API and return the poll response."""
    add_github_connect_routes(fake, **routes)
    start = client.post(device_authorization_url(slug), {"kind": "user"}, format="json")
    assert start.status_code == 201, start.data
    return client.post(device_authorization_url(slug, start.data["id"], "poll"), {}, format="json")


def expire_connection_token(connection):
    connection.token_expires_at = timezone.now() - timedelta(minutes=1)
    connection.save(update_fields=["token_expires_at"])


def github_installation(installation_id=111, login="plane-mini", account_type="Organization", selection="all"):
    return {
        "id": installation_id,
        "account": {"login": login, "id": installation_id * 10, "type": account_type},
        "repository_selection": selection,
        "target_type": account_type,
    }


def github_installations_response(*installations):
    return json_response(200, {"total_count": len(installations), "installations": list(installations)})


def github_repository(repo_id, full_name, private=True, default_branch="main"):
    owner = full_name.split("/")[0]
    return {
        "id": repo_id,
        "name": full_name.split("/")[1],
        "full_name": full_name,
        "owner": {"login": owner},
        "private": private,
        "default_branch": default_branch,
        "clone_url": f"https://github.com/{full_name}.git",
        "html_url": f"https://github.com/{full_name}",
    }


def github_search_page(*repositories, next_page=None):
    headers = {}
    if next_page:
        headers["Link"] = f'<https://api.github.com/search/repositories?per_page=20&page={next_page}>; rel="next"'
    return json_response(200, {"total_count": len(repositories), "items": list(repositories)}, headers=headers)


def accounts_url(slug, provider="github", account_id=None, action=None):
    base = f"/api/workspaces/{slug}/agent-git/{provider}/accounts/"
    if account_id is None:
        return f"{base}{action}/" if action else base
    return f"{base}{account_id}/{action}/" if action else f"{base}{account_id}/"


def repository_ref(row):
    """The request fields that name one provider repository (the account and the provider repository ID)."""
    external_id = row.full_name if row.provider == "github" else row.external_id
    return {"account_id": str(row.account_id), "external_id": external_id}


def repositories_url(slug):
    return f"/api/workspaces/{slug}/agent-git/repositories/"


def make_catalog(workspace, connected_by, provider="github", host="github.com", repositories=(), state="attached"):
    """Create a connected connection, one account and catalog rows directly (no provider calls).

    ``repositories`` is a list of ``(external_id, full_name)`` tuples.
    """
    from plane.agent.services.git_connection import encrypt_secret
    from plane.db.models import AgentGitAccount, AgentGitConnection, AgentGitRepository

    connection = AgentGitConnection.objects.filter(workspace=workspace, provider=provider).first()
    if connection is None:
        connection = AgentGitConnection.objects.create(
            workspace=workspace,
            provider=provider,
            base_url=f"https://{host}",
            host=host,
            status="connected",
            access_token=encrypt_secret("catalog-fixture", provider),
            connected_by=connected_by,
            account_login="octo-admin",
        )
    owner = repositories[0][1].split("/")[0] if repositories else "plane-mini"
    account = AgentGitAccount.objects.create(
        connection=connection,
        workspace=workspace,
        provider=provider,
        external_id=f"{provider}-{owner}",
        login=owner,
        account_type="Organization" if provider == "github" else "Group",
        state=state,
    )
    rows = [
        AgentGitRepository.objects.create(
            account=account,
            workspace=workspace,
            provider=provider,
            external_id=str(external_id),
            full_name=full_name,
            owner_login=full_name.rsplit("/", 1)[0],
            private=True,
            default_branch="main",
            clone_url=f"https://{host}/{full_name}.git",
            web_url=f"https://{host}/{full_name}",
        )
        for external_id, full_name in repositories
    ]
    return connection, account, rows


def project_payload(name, identifier, repository=None):
    payload = {"name": name, "identifier": identifier}
    if repository is not None:
        payload["repository"] = repository
    return payload


def projects_url(slug):
    return f"/api/workspaces/{slug}/projects/"


GITLAB_TOKEN = "glpat-SECRET-TOKEN-VALUE-0001"
GITLAB_HOST = "git.example.com"
GITLAB_BASE_URL = f"https://{GITLAB_HOST}"


def gitlab_fixture(name):
    from plane.tests.agent_git_fakes import load_fixture

    return load_fixture("gitlab", name)


def gitlab_path(path, base_path=""):
    return f"{GITLAB_HOST}{base_path}/api/v4/{path}"


def add_gitlab_connect_routes(
    fake,
    *,
    token="token_self_active.json",
    version="version.json",
    user="user_bot.json",
    group="group.json",
    group_path="platform",
    member="member_developer.json",
    base_path="",
):
    """Script a successful GitLab connect; pass a response instead of a fixture name to change one step."""

    def response(value):
        return value if not isinstance(value, str) else json_response(200, gitlab_fixture(value))

    user_response = response(user)
    user_id = (user_response.json() or {}).get("id", 77)
    group_response = response(group)
    group_id = (group_response.json() or {}).get("id", 19)
    encoded_group = group_path.replace("/", "%2F")
    fake.add("GET", gitlab_path("personal_access_tokens/self", base_path), response(token))
    fake.add("GET", gitlab_path("version", base_path), response(version))
    fake.add("GET", gitlab_path("user", base_path), user_response)
    fake.add("GET", gitlab_path(f"groups/{encoded_group}", base_path), group_response)
    fake.add("GET", gitlab_path(f"groups/{group_id}/members/all/{user_id}", base_path), response(member))
    return fake


def add_gitlab_group_routes(fake, ref, group_id, *, full_path=None, group=None, member=None):
    """Script the check of one group, read by ``ref`` (path or ID), for the token user of ``user_bot.json``."""
    group = group or json_response(
        200, {**gitlab_fixture("group.json"), "id": group_id, "full_path": full_path or str(ref)}
    )
    member = member or json_response(200, gitlab_fixture("member_developer.json"))
    fake.add("GET", gitlab_path(f"groups/{quote(str(ref), safe='')}"), group)
    fake.add("GET", gitlab_path(f"groups/{group_id}/members/all/77"), member)
    return fake


def gitlab_connect_payload(**overrides):
    payload = {"base_url": GITLAB_BASE_URL, "group_path": "platform", "token": GITLAB_TOKEN}
    payload.update(overrides)
    return payload


def gitlab_connection_url(slug):
    return f"/api/workspaces/{slug}/agent-git/gitlab/connection/"
