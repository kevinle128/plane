# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Shared setup for the Agent-Memory session tests: a registered extension, a project with states, signed deliveries."""

import hashlib
import hmac
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from plane.db.models import (
    Issue,
    Project,
    ProjectMember,
    State,
    WorkspaceExtension,
    WorkspaceExtensionKind,
    WorkspaceExtensionStatus,
)
from plane.license.utils.encryption import encrypt_data

WEBHOOK_URL = "/api/v1/integrations/agent-memory/webhook/"
WEBHOOK_SECRET = "webhook-secret-for-tests-0001"
TEAM_ID = "team-1"
BASE_TIME = datetime(2026, 12, 14, 9, 0, 0, tzinfo=timezone.utc)


def register_extension(workspace, secret=WEBHOOK_SECRET, team_id=TEAM_ID):
    return WorkspaceExtension.objects.create(
        workspace=workspace,
        kind=WorkspaceExtensionKind.AGENT_MEMORY,
        base_url="http://agent-memory.test:3000",
        admin_key=encrypt_data("am-system-admin-key-0001"),
        webhook_secret=encrypt_data(secret),
        remote_webhook_id="wh-1",
        config={"team_id": team_id, "team_name": "Platform", "instance_id": "default"},
        status=WorkspaceExtensionStatus.REGISTERED,
    )


@dataclass
class Board:
    project: Project
    backlog: State
    todo: State
    in_progress: State
    done: State
    cancelled: State


def make_board(workspace, user, identifier="AM"):
    """A project where ``user`` is admin, with one state per group."""
    project = Project.objects.create(name=f"Board {identifier}", identifier=identifier, workspace=workspace)
    ProjectMember.objects.create(project=project, member=user, role=20, is_active=True)
    backlog = State.objects.create(name="Backlog", project=project, group="backlog", default=True)
    todo = State.objects.create(name="Todo", project=project, group="unstarted")
    in_progress = State.objects.create(name="In Progress", project=project, group="started")
    done = State.objects.create(name="Done", project=project, group="completed")
    cancelled = State.objects.create(name="Cancelled", project=project, group="cancelled")
    return Board(project, backlog, todo, in_progress, done, cancelled)


def make_issue(board, state=None, name="Task"):
    return Issue.objects.create(
        name=name, project=board.project, workspace=board.project.workspace, state=state or board.todo
    )


def session_body(issue, *, event_id=None, session_id="agent-1", state="active", minutes=0, **session_overrides):
    """A ``session.upserted`` body. ``minutes`` moves ``updated_at`` forward from a fixed base."""
    session = {
        "session_id": session_id,
        "task_id": str(issue.id),
        "task_key": "AM-1",
        "user": {"email": "dev@example.test", "name": "Dev One"},
        "harness": "Claude Code",
        "repo": "plane",
        "purpose": "implement",
        "state": state,
        "started_at": BASE_TIME.isoformat(),
        "updated_at": (BASE_TIME + timedelta(minutes=minutes)).isoformat(),
        "ended_at": None,
        "turns": 3,
    }
    session.update(session_overrides)
    return {
        "event": "session.upserted",
        "event_id": event_id or uuid4().hex,
        "team_id": TEAM_ID,
        "session": session,
    }


def sign(raw, secret=WEBHOOK_SECRET):
    return "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()


def encode(body):
    return json.dumps(body).encode()


def post_signed(api_client, body, secret=WEBHOOK_SECRET, signature=None):
    """POST the exact bytes that were signed, with the signature header."""
    raw = body if isinstance(body, bytes) else encode(body)
    return api_client.generic(
        "POST",
        WEBHOOK_URL,
        raw,
        content_type="application/json",
        HTTP_X_AM_SIGNATURE=signature if signature is not None else sign(raw, secret),
    )
