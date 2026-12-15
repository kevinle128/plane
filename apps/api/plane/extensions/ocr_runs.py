# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Store OCR events, build the run of each chain, and keep the OCR result of the merge request.

The caller holds the lock of the extension row and the lock of the merge request
row. Events can arrive late, twice or in any order, so each field has one rule:
a finished step is never reopened by a late ``started`` event, and an older
``chain.finished`` never overwrites a newer one.
"""

from plane.db.models import (
    OcrStepKind,
    OcrStepStatus,
    WorkItemOcrEvent,
    WorkItemOcrRun,
    WorkItemOcrStep,
)
from plane.extensions import merge_requests
from plane.extensions.ocr_events import RESULTS, STEP_STATUSES, PayloadError, time_of

MAX_REASON_LENGTH = 512
MAX_URL_LENGTH = 2048


def _count(value, name):
    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool) or value < 0 or value > 100_000:
        raise PayloadError(f"{name} is invalid")
    return value


def _text(value, name, limit):
    if value is None:
        return ""
    if not isinstance(value, str):
        raise PayloadError(f"{name} is invalid")
    return value[:limit]


def _earlier(first, second):
    """The earlier of two times, either of which can be ``None``."""
    if first is None:
        return second
    return first if second is None or first <= second else second


def check(event):
    """Validate the fields that the run needs, before anything is stored."""
    data = event.data
    if event.kind != "chain.finished":
        _text(data.get("harness"), "harness", 64)
    if event.kind.endswith(".finished") and event.kind != "chain.finished":
        if data.get("status") not in STEP_STATUSES:
            raise PayloadError("status is invalid")
        time_of(data.get("startedAt"), "startedAt")
        time_of(data.get("finishedAt"), "finishedAt")
        _count(data.get("findings"), "findings")
        _count(data.get("fixed"), "fixed")
        _text(data.get("commitSha"), "commitSha", 64)
        _text(data.get("commitUrl"), "commitUrl", MAX_URL_LENGTH)
    if event.kind == "chain.finished":
        if data.get("result") not in RESULTS:
            raise PayloadError("result is invalid")
        _count(data.get("rounds"), "rounds")
        _text(data.get("reason"), "reason", MAX_REASON_LENGTH)
        _text(data.get("headSha"), "headSha", 64)
        if data.get("finishedAt") is not None:
            time_of(data.get("finishedAt"), "finishedAt")


def _step(run, event, kind):
    step, _ = WorkItemOcrStep.objects.get_or_create(run=run, round=event.round, step=kind)
    return step


def _apply_step_started(run, event, kind):
    step = _step(run, event, kind)
    if step.finished_at is None:
        step.status = OcrStepStatus.RUNNING
    if not step.harness:
        step.harness = _text(event.data.get("harness"), "harness", 64)
    step.started_at = _earlier(step.started_at, event.occurred_at)
    step.save()


def _apply_step_finished(run, event, kind):
    data = event.data
    step = _step(run, event, kind)
    step.harness = _text(data.get("harness"), "harness", 64) or step.harness
    step.status = data["status"]
    step.started_at = _earlier(step.started_at, time_of(data.get("startedAt"), "startedAt"))
    step.finished_at = time_of(data.get("finishedAt"), "finishedAt")
    step.session_ids = event.session_ids
    step.session_id = event.session_ids[0] if event.session_ids else ""
    step.findings = _count(data.get("findings"), "findings")
    step.fixed = _count(data.get("fixed"), "fixed")
    step.commit_sha = _text(data.get("commitSha"), "commitSha", 64)
    step.commit_url = _text(data.get("commitUrl"), "commitUrl", MAX_URL_LENGTH)
    step.report_only = bool(data.get("reportOnly"))
    step.save()


def _apply_chain_finished(run, mr, event):
    data = event.data
    if run.result_at is None or event.occurred_at >= run.result_at:
        run.result = data["result"]
        run.reason = _text(data.get("reason"), "reason", MAX_REASON_LENGTH)
        run.rounds = _count(data.get("rounds"), "rounds") or run.rounds
        run.max_rounds = event.max_rounds
        run.finished_at = time_of(data["finishedAt"], "finishedAt") if data.get("finishedAt") else event.occurred_at
        run.head_sha = _text(data.get("headSha"), "headSha", 64) or event.head_sha
        run.result_at = event.occurred_at
    # The merge request keeps the newest result only; the run above keeps its own.
    if mr.ocr_at is None or event.occurred_at >= mr.ocr_at:
        mr.ocr_result = data["result"]
        mr.ocr_sha = (_text(data.get("headSha"), "headSha", 64) or event.head_sha)[:64]
        mr.ocr_at = event.occurred_at
        merge_requests.fill_head(mr, mr.ocr_sha)


def apply(workspace, event, mr):
    """Store ``event`` and update the run, its steps and ``mr``. Returns the stored event row."""
    run, _ = WorkItemOcrRun.objects.get_or_create(
        workspace=workspace,
        merge_request=mr,
        chain_id=event.chain_id,
        defaults={
            "started_at": event.chain_started_at,
            "max_rounds": event.max_rounds,
            "head_sha": event.head_sha,
        },
    )
    if event.kind == "chain.finished":
        _apply_chain_finished(run, mr, event)
    else:
        kind = OcrStepKind.REVIEW if event.kind.startswith("review.") else OcrStepKind.FIX
        if event.kind.endswith(".started"):
            _apply_step_started(run, event, kind)
        else:
            _apply_step_finished(run, event, kind)
        if run.result_at is None:
            run.rounds = max(run.rounds, event.round)
    run.started_at = _earlier(run.started_at, event.chain_started_at)
    run.save()
    mr.save()
    return store_event(workspace, event, mr)


def store_event(workspace, event, mr):
    return WorkItemOcrEvent.objects.create(
        workspace=workspace,
        merge_request=mr,
        provider=event.provider,
        repo=event.repo,
        number=event.number,
        branch=event.branch[:255],
        event_id=event.event_id,
        kind=event.kind,
        occurred_at=event.occurred_at,
        # The round is in the envelope, not in ``data``; keep it for the Recent deliveries list.
        data={**event.data, "round": event.round},
    )
