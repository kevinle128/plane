# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Shared setup for the OCR tests: a registered extension and signed ``ocr-event v1`` bodies."""

import json
from datetime import timedelta

from plane.db.models import WorkspaceExtension, WorkspaceExtensionKind, WorkspaceExtensionStatus
from plane.license.utils.encryption import encrypt_data
from plane.tests.extension_fakes import OCR_ADMIN_KEY, OCR_KINDS, OCR_URL
from plane.tests.hub_fixtures import BASE_TIME, REPO, sign

OCR_SECRET = "ocr-webhook-secret-for-tests-001"
CHAIN = "4f2a9c1b7d03"
HEAD_1 = "1" * 40
HEAD_2 = "2" * 40


def ocr_webhook_url(workspace):
    return f"/api/v1/integrations/ocr/webhook/{workspace.slug}/"


def register_ocr(workspace, secret=OCR_SECRET):
    return WorkspaceExtension.objects.create(
        workspace=workspace,
        kind=WorkspaceExtensionKind.OCR,
        base_url=OCR_URL,
        admin_key=encrypt_data(OCR_ADMIN_KEY),
        webhook_secret=encrypt_data(secret),
        remote_webhook_id="plane:plane.example.test:" + workspace.slug,
        config={"kinds": sorted(OCR_KINDS)},
        status=WorkspaceExtensionStatus.REGISTERED,
    )


def _iso(minutes):
    return (BASE_TIME + timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z")


def _data(kind, round_, minutes):
    harness = "Codex" if kind.startswith("review") else "Claude Code"
    sid = f"{kind.split('.')[0]}-session-{round_}"
    return {
        "review.started": {"sessionId": "", "harness": harness, "scope": "full"},
        "review.finished": {
            "sessionId": sid,
            "sessionIds": [sid, sid + "b"],
            "harness": harness,
            "findings": 2,
            "startedAt": _iso(minutes - 5),
            "finishedAt": _iso(minutes),
            "status": "done",
            "reportOnly": False,
        },
        "fix.started": {"sessionId": "", "harness": harness},
        "fix.finished": {
            "sessionId": sid,
            "sessionIds": [sid],
            "harness": harness,
            "fixed": 2,
            "commitSha": HEAD_2,
            "commitUrl": f"https://git.example.test/{REPO}/-/commit/{HEAD_2}",
            "startedAt": _iso(minutes - 5),
            "finishedAt": _iso(minutes),
            "status": "done",
        },
        "chain.finished": {
            "result": "passed",
            "reason": "",
            "rounds": round_,
            "startedAt": _iso(0),
            "finishedAt": _iso(minutes),
            "headSha": HEAD_2,
        },
    }[kind]


def ocr_event(
    kind="review.started",
    *,
    round=1,
    minutes=1,
    number=7,
    repo=REPO,
    provider="gitlab",
    branch="fix/NT-42-bonus",
    chain=CHAIN,
    head_sha=HEAD_1,
    data=None,
    **overrides,
):
    """One ``ocr-event v1`` body. ``minutes`` moves ``occurredAt`` forward from a fixed base."""
    event = {
        "contract": "ocr-event v1",
        "id": f"ocr:{chain}:r{round}:{kind}",
        "kind": kind,
        "occurredAt": _iso(minutes),
        "provider": provider,
        "repo": repo,
        "number": number,
        "branch": branch,
        "headSha": head_sha,
        "chain": {"round": round, "maxRounds": 3, "startedAt": _iso(0)},
        "data": data if data is not None else _data(kind, round, minutes),
    }
    event.update(overrides)
    return event


def full_chain(**kwargs):
    """Seven events: two rounds (review and fix, then a review that finds nothing) and the result."""
    return [
        ocr_event("review.started", round=1, minutes=1, **kwargs),
        ocr_event("review.finished", round=1, minutes=6, **kwargs),
        ocr_event("fix.started", round=1, minutes=7, **kwargs),
        ocr_event("fix.finished", round=1, minutes=12, **kwargs),
        ocr_event("review.started", round=2, minutes=13, **{**kwargs, "head_sha": HEAD_2}),
        ocr_event(
            "review.finished",
            round=2,
            minutes=18,
            data={**_data("review.finished", 2, 18), "findings": 0},
            **{**kwargs, "head_sha": HEAD_2},
        ),
        ocr_event("chain.finished", round=2, minutes=19, **{**kwargs, "head_sha": HEAD_2}),
    ]


def post_ocr(api_client, workspace, body, secret=OCR_SECRET, signature=None, slug=None):
    """POST the exact bytes that were signed, with the signature header."""
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    url = ocr_webhook_url(workspace) if slug is None else f"/api/v1/integrations/ocr/webhook/{slug}/"
    return api_client.generic(
        "POST",
        url,
        raw,
        content_type="application/json",
        HTTP_X_SIGNATURE_256=signature if signature is not None else sign(raw, secret),
    )
