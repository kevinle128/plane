# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Shared setup for the Git Event Hub tests: a registered extension, a bound repository, signed hub events."""

import hashlib
import hmac
import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from plane.db.models import (
    ProjectRepositoryBinding,
    WorkspaceExtension,
    WorkspaceExtensionKind,
    WorkspaceExtensionStatus,
)
from plane.license.utils.encryption import encrypt_data
from plane.tests.extension_fakes import HUB_ADMIN_KEY, HUB_URL

HUB_SECRET = "hub-webhook-secret-for-tests-0001"
REPO = "vtc/nt/game"
BASE_TIME = datetime(2026, 12, 15, 2, 0, 0, tzinfo=timezone.utc)
ALL_KINDS = ["opened", "pushed", "ci.finished", "review.finished", "merged", "closed", "conflict", "comment"]


def hub_webhook_url(workspace):
    return f"/api/v1/integrations/git-event-hub/webhook/{workspace.slug}/"


def register_hub(workspace, secret=HUB_SECRET):
    return WorkspaceExtension.objects.create(
        workspace=workspace,
        kind=WorkspaceExtensionKind.GIT_EVENT_HUB,
        base_url=HUB_URL,
        admin_key=encrypt_data(HUB_ADMIN_KEY),
        webhook_secret=encrypt_data(secret),
        remote_webhook_id="plane:plane.example.test:" + workspace.slug,
        config={"kinds": ALL_KINDS, "providers": ["gitlab", "github"]},
        status=WorkspaceExtensionStatus.REGISTERED,
    )


def bind_repo(project, full_name=REPO, provider="gitlab", host="gitlab.example.test"):
    return ProjectRepositoryBinding.objects.create(
        project=project,
        workspace=project.workspace,
        provider=provider,
        host=host,
        external_repository_id=uuid4().hex[:8],
        full_name=full_name,
        clone_url=f"https://{host}/{full_name}.git",
        base_ref="dev",
    )


def _default_data(kind, number, repo):
    url = f"https://gitlab.example.test/{repo}/-/merge_requests/{number}"
    return {
        "opened": {"title": "Fix the bonus", "url": url, "draft": True, "reopened": False},
        "pushed": {"before": "a" * 7, "after": "9be41d2" + "0" * 33, "url": url},
        "ci.finished": {
            "source": "gitlab-ci",
            "scope": "pipeline",
            "name": "pipeline",
            "status": "passed",
            "url": f"https://gitlab.example.test/{repo}/-/pipelines/8847",
            "runId": "8847",
            "failedJobs": [],
        },
        "review.finished": {"source": "ocr", "status": "success", "reviewedSha": "9be41d2", "rounds": 1},
        "merged": {"mergeCommitSha": "c0ffee1", "mergedBy": "kevin", "url": url},
        "closed": {"closedBy": "minh", "url": url},
        "conflict": {"state": "conflicting", "url": url},
        "comment": {"commentId": "1", "url": url, "commenter": "ocr-review-bot", "edited": False, "body": "ok"},
    }[kind]


def hub_event(
    kind="opened",
    *,
    number=7,
    repo=REPO,
    provider="gitlab",
    branch="fix/NT-42-bonus",
    event_id=None,
    minutes=0,
    data=None,
    head_sha="9be41d2" + "0" * 33,
    author="kevin",
    **overrides,
):
    """One ``pr-event`` v1 body. ``minutes`` moves ``occurredAt`` forward from a fixed base."""
    event = {
        "v": 1,
        "id": event_id or f"{provider}:{uuid4().hex[:10]}:0",
        "provider": provider,
        "repo": repo,
        "number": number,
        "kind": kind,
        "headSha": head_sha,
        "baseRef": "dev",
        "branch": branch,
        "author": author,
        "occurredAt": (BASE_TIME + timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z"),
        "data": data if data is not None else _default_data(kind, number, repo),
    }
    event.update(overrides)
    return event


def sign(raw, secret=HUB_SECRET):
    return "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()


def post_hub(api_client, workspace, body, secret=HUB_SECRET, signature=None, slug=None):
    """POST the exact bytes that were signed, with the signature header."""
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    url = hub_webhook_url(workspace) if slug is None else f"/api/v1/integrations/git-event-hub/webhook/{slug}/"
    return api_client.generic(
        "POST",
        url,
        raw,
        content_type="application/json",
        HTTP_X_SIGNATURE_256=signature if signature is not None else sign(raw, secret),
    )
