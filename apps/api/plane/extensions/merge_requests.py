# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Store hub events, keep the state of each merge request, and link it to a work item.

The caller holds the lock of the extension row, so the events of one hub arrive
one at a time. The merge request row is locked too: OCR events change fields of
the same row from another receiver. A merge request that is merged stays
merged: events can arrive late or twice, and only a reopen with a newer time
takes a closed request back to open.
"""

import re
from dataclasses import dataclass

from plane.db.models import (
    Issue,
    MergeRequestState,
    Project,
    ProjectRepositoryBinding,
    WorkItemMergeRequest,
    WorkItemMergeRequestEvent,
)

# Key of a task in a branch: ``fix/NT-42-bonus``, ``NT-42``, ``feat/NT-42_x`` or the Agent branch
# ``agent/NT/NT-42-a1b2c3`` (at most two prefix segments).
BRANCH_KEY = re.compile(r"^(?:[\w.-]+/){0,2}([A-Z][A-Z0-9]{0,11})-(\d+)(?=$|[-_./])")
# One run of a pipeline or workflow decides the result of the request. A single job or status does not.
RUN_SCOPES = ("pipeline", "workflow")
ACTOR_FIELDS = {"merged": "mergedBy", "closed": "closedBy", "comment": "commenter"}
MAX_TITLE_LENGTH = 512
MAX_URL_LENGTH = 2048


def branch_key(branch):
    """``(identifier, sequence_id)`` of the task named by ``branch``, or None."""
    match = BRANCH_KEY.match(branch or "")
    return (match.group(1), int(match.group(2))) if match else None


def find_link(workspace, provider, repo, branch):
    """``(project, issue)`` for the branch, or ``(None, None)`` when it does not link."""
    key = branch_key(branch)
    if key is None:
        return None, None
    identifier, sequence_id = key
    project = Project.objects.filter(workspace=workspace, identifier=identifier, archived_at__isnull=True).first()
    if project is None:
        return None, None
    bound = ProjectRepositoryBinding.objects.filter(
        project=project, provider=provider, full_name__iexact=repo, deleted_at__isnull=True
    ).exists()
    if not bound:
        return None, None
    issue = Issue.objects.filter(project=project, sequence_id=sequence_id, is_draft=False).first()
    if issue is None:
        return None, None
    return project, issue


@dataclass
class ApplyResult:
    merge_request: WorkItemMergeRequest
    event: WorkItemMergeRequestEvent
    linked_now: bool
    # True when this event moved the request to merged or closed.
    settled: bool


def _actor(event):
    field = ACTOR_FIELDS.get(event.kind)
    value = event.data.get(field) if field else None
    return value if isinstance(value, str) and value else (event.author or "")


def _newer(moment, reference):
    return reference is None or moment >= reference


def move_head(mr, sha, moment):
    """Set the head of ``mr`` to ``sha`` unless an event with a later time already set it.

    Only events that observe the branch (``opened``, ``pushed``) call this. A check that finishes later
    on an older commit must not take the head back to that commit.
    """
    if sha and _newer(moment, mr.head_at):
        mr.head_sha = str(sha)[:64]
        mr.head_at = moment


def fill_head(mr, sha):
    """Set the head of ``mr`` from a finished check when no event gave it yet; a ``pushed`` event still wins."""
    if sha and not mr.head_sha:
        mr.head_sha = str(sha)[:64]


def is_validated(mr):
    """The latest pipeline run and OCR both passed on the current head of ``mr``."""
    return bool(
        mr.head_sha
        and mr.pipeline_status == "passed"
        and mr.pipeline_sha == mr.head_sha
        and mr.ocr_result == "passed"
        and mr.ocr_sha == mr.head_sha
    )


def _apply_state(mr, event):
    """Update ``mr`` from ``event``. Returns True when the request became merged or closed."""
    data = event.data
    before = mr.state
    if event.kind == "opened":
        mr.title = str(data.get("title") or mr.title)[:MAX_TITLE_LENGTH]
        mr.url = str(data.get("url") or mr.url)[:MAX_URL_LENGTH]
        mr.draft = bool(data.get("draft"))
        move_head(mr, event.head_sha, event.occurred_at)
        if mr.opened_at is None or event.occurred_at < mr.opened_at:
            mr.opened_at = event.occurred_at
        if data.get("reopened") and mr.state == MergeRequestState.CLOSED:
            if mr.closed_at is None or event.occurred_at > mr.closed_at:
                mr.state = MergeRequestState.OPEN
                mr.closed_at = None
    elif event.kind == "pushed":
        move_head(mr, data.get("after") or event.head_sha, event.occurred_at)
    elif event.kind == "ci.finished":
        if data.get("scope") in RUN_SCOPES and _newer(event.occurred_at, mr.pipeline_at):
            mr.pipeline_status = str(data.get("status") or "")[:16]
            mr.pipeline_url = str(data.get("url") or "")[:MAX_URL_LENGTH]
            mr.pipeline_at = event.occurred_at
            mr.pipeline_sha = (event.head_sha or "")[:64]
    elif event.kind == "merged":
        mr.state = MergeRequestState.MERGED
        mr.merged_at = event.occurred_at
        mr.url = str(data.get("url") or mr.url)[:MAX_URL_LENGTH]
    elif event.kind == "closed":
        if mr.state == MergeRequestState.OPEN:
            mr.state = MergeRequestState.CLOSED
            mr.closed_at = event.occurred_at
    elif event.kind == "conflict":
        mr.conflict = True
    fill_head(mr, event.head_sha)
    return mr.state != before and mr.state in (MergeRequestState.MERGED, MergeRequestState.CLOSED)


def lock_request(workspace, provider, repo, number, branch):
    """Create the request when it is new, lock its row, and link it to a work item.

    Hub events and OCR events both call this, in either order, so the run is not
    left Unlinked when OCR arrives before the hub ``opened`` event. Returns
    ``(merge_request, linked_now)``. The caller must be inside a transaction:
    the row lock ends with it.
    """
    mr, _ = WorkItemMergeRequest.objects.get_or_create(workspace=workspace, provider=provider, repo=repo, number=number)
    mr = WorkItemMergeRequest.objects.select_for_update().get(pk=mr.pk)
    if branch and not mr.branch:
        mr.branch = branch
    linked_now = False
    if mr.issue_id is None:
        project, issue = find_link(workspace, provider, repo, branch or mr.branch)
        if issue is not None:
            mr.project, mr.issue = project, issue
            linked_now = True
    return mr, linked_now


def apply(workspace, event):
    """Store ``event`` and update its merge request. The caller holds the extension row lock."""
    mr, linked_now = lock_request(workspace, event.provider, event.repo, event.number, event.branch)
    settled = _apply_state(mr, event)
    mr.save()
    row = WorkItemMergeRequestEvent.objects.create(
        workspace=workspace,
        merge_request=mr,
        event_id=event.event_id,
        kind=event.kind,
        occurred_at=event.occurred_at,
        actor=_actor(event)[:255],
        data=event.data,
    )
    return ApplyResult(mr, row, linked_now, settled)
