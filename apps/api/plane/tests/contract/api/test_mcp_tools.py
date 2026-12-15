# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""The Plane MCP tools against a live Plane API.

The tools call /api/v1/ over HTTP with the key of the caller, so each test
runs the Django app in a live server and points the MCP server at it.
"""

from unittest.mock import patch
from uuid import uuid4

import anyio
import pytest
import requests
from mcp import Client
from mcp.server.mcpserver.exceptions import ToolError

from plane.db.models import (
    APIToken,
    Issue,
    IssueComment,
    IssueLabel,
    IssueRelation,
    Module,
    ModuleIssue,
    Label,
    Project,
    ProjectMember,
    ProjectRepositoryBinding,
    State,
    User,
    WorkspaceMember,
)
from plane_mcp import config, server
from plane_mcp.plane_api import NOT_FOUND_MESSAGE, SIGN_IN_MESSAGE

REMOTE = "git@github.com:plane-mini/api.git"


@pytest.fixture
def mcp_env(live_server, monkeypatch, api_token):
    """Point the tools at the live server, with the key of ``api_token``."""
    monkeypatch.setattr(config, "API_URL", live_server.url)
    monkeypatch.setattr(config, "PUBLIC_URL", "https://plane.example.com")
    monkeypatch.setattr(server, "_api_key", lambda ctx: api_token.token)
    return api_token


def call_tool(name, arguments):
    async def main():
        async with Client(server.mcp) as client:
            return await client.call_tool(name, arguments)

    return anyio.run(main)


def structured(result):
    assert not result.is_error, result.content[0].text
    return result.structured_content


def error_text(result):
    assert result.is_error
    return result.content[0].text


@pytest.fixture
def project(transactional_db, workspace, create_user):
    project = Project.objects.create(name="Test Project", identifier="TP", workspace=workspace, created_by=create_user)
    ProjectMember.objects.create(project=project, member=create_user, workspace=workspace, role=20, is_active=True)
    ProjectRepositoryBinding.objects.create(
        project=project,
        workspace=workspace,
        provider="github",
        host="github.com",
        external_repository_id="1",
        full_name="plane-mini/api",
        clone_url="https://github.com/plane-mini/api.git",
        base_ref="main",
    )
    return project


@pytest.fixture
def states(project, workspace):
    return {
        group: State.objects.create(
            name=group.title(),
            color="#000000",
            group=group,
            default=group == "backlog",
            project=project,
            workspace=workspace,
        )
        for group in ("backlog", "started", "completed")
    }


@pytest.fixture
def labels(project, workspace):
    return {name: Label.objects.create(name=name, project=project, workspace=workspace) for name in ("bug", "feature")}


def make_issue(project, workspace, state, name, user):
    issue = Issue(name=name, project=project, workspace=workspace, state=state)
    issue.save(created_by_id=user.id)
    return issue


@pytest.fixture
def activity_tasks():
    with (
        patch("plane.api.views.issue.issue_activity") as issue_activity,
        patch("plane.api.views.issue.model_activity") as model_activity,
    ):
        yield issue_activity, model_activity


@pytest.mark.contract
class TestSearchPlaneTasks:
    def test_remote_returns_the_project_and_only_open_items(self, mcp_env, workspace, project, states, create_user):
        open_task = make_issue(project, workspace, states["started"], "Fix wallet rounding", create_user)
        make_issue(project, workspace, states["backlog"], "Add export", create_user)
        make_issue(project, workspace, states["completed"], "Old work", create_user)

        result = structured(call_tool("search_plane_tasks", {"remote": REMOTE}))

        assert result["projects"] == [
            {
                "workspace_slug": workspace.slug,
                "project_id": str(project.id),
                "identifier": "TP",
                "name": "Test Project",
            }
        ]
        assert {task["title"] for task in result["tasks"]} == {"Fix wallet rounding", "Add export"}
        task = next(task for task in result["tasks"] if task["title"] == "Fix wallet rounding")
        assert task["key"] == f"TP-{open_task.sequence_id}"
        assert task["id"] == str(open_task.id)
        assert task["state"] == "Started"
        assert task["state_group"] == "started"
        assert task["workspace_slug"] == workspace.slug
        assert task["project_id"] == str(project.id)
        assert task["url"] == f"https://plane.example.com/{workspace.slug}/browse/TP-{open_task.sequence_id}/"

    def test_query_filters_by_title(self, mcp_env, workspace, project, states, create_user):
        make_issue(project, workspace, states["started"], "Fix wallet rounding", create_user)
        make_issue(project, workspace, states["started"], "Add export", create_user)

        result = structured(call_tool("search_plane_tasks", {"remote": REMOTE, "query": "wallet"}))

        assert [task["title"] for task in result["tasks"]] == ["Fix wallet rounding"]

    def test_unknown_remote_gives_empty_projects(self, mcp_env, project):
        result = structured(call_tool("search_plane_tasks", {"remote": "github.com/other/repo"}))

        assert result == {"projects": [], "tasks": []}

    def test_workspace_and_project_without_remote(self, mcp_env, workspace, project, states, create_user):
        make_issue(project, workspace, states["started"], "Fix wallet rounding", create_user)

        result = structured(
            call_tool("search_plane_tasks", {"workspace_slug": workspace.slug, "project_id": str(project.id)})
        )

        assert result["projects"][0]["identifier"] == "TP"
        assert [task["title"] for task in result["tasks"]] == ["Fix wallet rounding"]

    def test_no_locator_is_a_tool_error(self, mcp_env):
        assert "remote" in error_text(call_tool("search_plane_tasks", {}))

    def test_project_in_which_the_user_is_not_a_member_is_not_listed(self, mcp_env, workspace, project, create_user):
        ProjectMember.objects.filter(project=project, member=create_user).update(is_active=False)

        assert structured(call_tool("search_plane_tasks", {"remote": REMOTE}))["projects"] == []

    def test_a_restricted_guest_sees_only_their_own_tasks(self, mcp_env, workspace, project, states, create_user):
        guest = User.objects.create(email="guest@plane.so", username="guest-user")
        WorkspaceMember.objects.create(workspace=workspace, member=guest, role=5)
        ProjectMember.objects.create(project=project, member=guest, workspace=workspace, role=5, is_active=True)
        guest_token = APIToken.objects.create(user=guest, label="Guest")
        make_issue(project, workspace, states["started"], "Admin task", create_user)
        make_issue(project, workspace, states["started"], "Guest task", guest)

        with patch.object(server, "_api_key", lambda ctx: guest_token.token):
            result = structured(call_tool("search_plane_tasks", {"remote": REMOTE}))

        assert [task["title"] for task in result["tasks"]] == ["Guest task"]


@pytest.mark.contract
class TestRemoteCredentials:
    def test_credentials_in_the_remote_never_reach_plane(self, mcp_env, project, monkeypatch):
        seen = []
        original_get = server.PlaneApi.get

        def get(self, path, params=None):
            seen.append(params)
            return original_get(self, path, params)

        monkeypatch.setattr(server.PlaneApi, "get", get)

        result = structured(
            call_tool("search_plane_tasks", {"remote": "https://user:SENTINELTOKEN@github.com/plane-mini/api.git"})
        )

        assert len(result["projects"]) == 1
        assert all("SENTINELTOKEN" not in str(params) for params in seen)


@pytest.mark.contract
class TestGetPlaneTask:
    def test_returns_the_task_with_comments_and_relations(
        self, mcp_env, workspace, project, states, labels, create_user
    ):
        task = make_issue(project, workspace, states["started"], "Fix wallet rounding", create_user)
        IssueLabel.objects.create(issue=task, label=labels["bug"], project=project, workspace=workspace)
        blocker = make_issue(project, workspace, states["backlog"], "Upgrade ledger", create_user)
        other = make_issue(project, workspace, states["backlog"], "Same bug elsewhere", create_user)
        IssueRelation.objects.create(
            issue=task, related_issue=blocker, relation_type="blocked_by", project=project, workspace=workspace
        )
        IssueRelation.objects.create(
            issue=task, related_issue=other, relation_type="relates_to", project=project, workspace=workspace
        )
        IssueComment.objects.create(
            issue=task, project=project, workspace=workspace, actor=create_user, comment_html="<p>Looks wrong</p>"
        )

        key = f"TP-{task.sequence_id}"
        result = structured(call_tool("get_plane_task", {"key": key, "workspace_slug": workspace.slug}))

        assert result["key"] == key
        assert result["id"] == str(task.id)
        assert result["title"] == "Fix wallet rounding"
        assert result["state"] == "Started"
        assert result["state_group"] == "started"
        assert result["labels"] == ["bug"]
        assert result["url"] == f"https://plane.example.com/{workspace.slug}/browse/{key}/"
        assert [(c["author"], c["comment_html"]) for c in result["comments"]] == [
            (create_user.display_name, "<p>Looks wrong</p>")
        ]
        assert result["relations"] == {
            "blocked_by": [{"key": f"TP-{blocker.sequence_id}", "title": "Upgrade ledger"}],
            "relates_to": [{"key": f"TP-{other.sequence_id}", "title": "Same bug elsewhere"}],
        }

    def test_a_related_task_the_caller_cannot_view_is_left_out(self, mcp_env, workspace, project, states, create_user):
        hidden_project = Project.objects.create(name="Hidden", identifier="HID", workspace=workspace)
        hidden_state = State.objects.create(
            name="Backlog", color="#000000", group="backlog", default=True, project=hidden_project, workspace=workspace
        )
        task = make_issue(project, workspace, states["started"], "Visible", create_user)
        hidden = make_issue(hidden_project, workspace, hidden_state, "Not for you", create_user)
        IssueRelation.objects.create(
            issue=task, related_issue=hidden, relation_type="relates_to", project=project, workspace=workspace
        )

        result = structured(
            call_tool("get_plane_task", {"key": f"TP-{task.sequence_id}", "workspace_slug": workspace.slug})
        )

        assert result["relations"] == {}

    def test_unknown_key_says_not_found_or_no_access(self, mcp_env, workspace, project):
        assert error_text(call_tool("get_plane_task", {"key": "TP-9999", "workspace_slug": workspace.slug})) == (
            f"Error executing tool get_plane_task: {NOT_FOUND_MESSAGE}"
        )

    def test_a_key_with_a_unicode_project_identifier_is_found(self, mcp_env, workspace, create_user):
        project = Project.objects.create(name="Équipe", identifier="ÉQUIPE", workspace=workspace)
        ProjectMember.objects.create(project=project, member=create_user, workspace=workspace, role=20, is_active=True)
        state = State.objects.create(
            name="Backlog", color="#000000", group="backlog", default=True, project=project, workspace=workspace
        )
        task = make_issue(project, workspace, state, "Unicode task", create_user)

        result = structured(
            call_tool("get_plane_task", {"key": f"équipe-{task.sequence_id}", "workspace_slug": workspace.slug})
        )

        assert result["key"] == f"ÉQUIPE-{task.sequence_id}"
        assert result["title"] == "Unicode task"

    def test_a_key_with_a_space_in_the_project_identifier_is_found(self, mcp_env, workspace, create_user):
        project = Project.objects.create(name="Équipe Web", identifier="ÉQUIPE WEB", workspace=workspace)
        ProjectMember.objects.create(project=project, member=create_user, workspace=workspace, role=20, is_active=True)
        state = State.objects.create(
            name="Backlog", color="#000000", group="backlog", default=True, project=project, workspace=workspace
        )
        task = make_issue(project, workspace, state, "Spaced task", create_user)

        result = structured(
            call_tool("get_plane_task", {"key": f"ÉQUIPE WEB-{task.sequence_id}", "workspace_slug": workspace.slug})
        )

        assert result["key"] == f"ÉQUIPE WEB-{task.sequence_id}"
        assert result["title"] == "Spaced task"

    def test_a_key_with_a_unicode_space_in_the_project_identifier_is_found(self, mcp_env, workspace, create_user):
        project = Project.objects.create(name="Team Web", identifier="TEAM\u00a0WEB", workspace=workspace)
        ProjectMember.objects.create(project=project, member=create_user, workspace=workspace, role=20, is_active=True)
        state = State.objects.create(
            name="Backlog", color="#000000", group="backlog", default=True, project=project, workspace=workspace
        )
        task = make_issue(project, workspace, state, "Nbsp task", create_user)

        result = structured(
            call_tool("get_plane_task", {"key": f"TEAM\u00a0WEB-{task.sequence_id}", "workspace_slug": workspace.slug})
        )

        assert result["key"] == f"TEAM\u00a0WEB-{task.sequence_id}"
        assert result["title"] == "Nbsp task"

    def test_a_key_with_a_line_break_is_a_tool_error(self, mcp_env, workspace):
        assert "not a task key" in error_text(
            call_tool("get_plane_task", {"key": "TEAM\nWEB-1", "workspace_slug": workspace.slug})
        )

    def test_malformed_key_is_a_tool_error(self, mcp_env, workspace):
        assert "not a task key" in error_text(
            call_tool("get_plane_task", {"key": "../etc", "workspace_slug": workspace.slug})
        )

    def test_a_restricted_guest_cannot_read_another_users_task(self, mcp_env, workspace, project, states, create_user):
        guest = User.objects.create(email="guest@plane.so", username="guest-user")
        WorkspaceMember.objects.create(workspace=workspace, member=guest, role=5)
        ProjectMember.objects.create(project=project, member=guest, workspace=workspace, role=5, is_active=True)
        guest_token = APIToken.objects.create(user=guest, label="Guest")
        task = make_issue(project, workspace, states["started"], "Admin task", create_user)

        with patch.object(server, "_api_key", lambda ctx: guest_token.token):
            result = call_tool("get_plane_task", {"key": f"TP-{task.sequence_id}", "workspace_slug": workspace.slug})

        assert NOT_FOUND_MESSAGE in error_text(result)


@pytest.mark.contract
class TestCreatePlaneTask:
    def create(self, workspace, project, **extra):
        arguments = {
            "workspace_slug": workspace.slug,
            "project_id": str(project.id),
            "title": "Fix wallet top-up rounding",
            "description": "## Goal\nRound half up.\n\n## Done means\n- one\n- two",
            "type": "bug",
            **extra,
        }
        return call_tool("create_plane_task", arguments)

    def test_creates_a_labelled_task_with_template_headings_and_activity(
        self, mcp_env, workspace, project, states, labels, activity_tasks
    ):
        issue_activity, model_activity = activity_tasks

        result = structured(self.create(workspace, project, priority="high"))

        issue = Issue.objects.get(pk=result["id"])
        assert result["key"] == f"TP-{issue.sequence_id}"
        assert result["url"] == f"https://plane.example.com/{workspace.slug}/browse/{result['key']}/"
        assert result["warnings"] == []
        assert issue.name == "Fix wallet top-up rounding"
        assert issue.priority == "high"
        assert "<h2>Goal</h2>" in issue.description_html
        assert "<h2>Done means</h2>" in issue.description_html
        assert list(issue.labels.values_list("name", flat=True)) == ["bug"]
        issue_activity.delay.assert_called_once()
        assert issue_activity.delay.call_args.kwargs["type"] == "issue.activity.created"
        model_activity.delay.assert_called_once()

    @pytest.mark.parametrize(
        "remote, matches",
        [
            ("https://alice:example@github.com/Plane-Mini/API.git/", True),
            (REMOTE, True),
            ("github.com/plane-mini/api", True),
            ("github.com/plane-mini/other", False),
            ("invalid", False),
            (None, False),
        ],
    )
    def test_repository_selection(self, mcp_env, workspace, project, states, labels, activity_tasks, remote, matches):
        result = structured(self.create(workspace, project, **({"repository": remote} if remote is not None else {})))
        issue = Issue.objects.get(pk=result["id"])
        if matches:
            assert issue.repository_binding == ProjectRepositoryBinding.objects.get(project=project)
        else:
            assert issue.repository_binding_id is None
        assert result["warnings"] == (
            ["No repository bound to this project matches the supplied remote."] if remote and not matches else []
        )

        read = structured(call_tool("get_plane_task", {"key": result["key"], "workspace_slug": workspace.slug}))
        if matches:
            assert read["repository"] == "plane-mini/api"
        else:
            assert "repository" not in read

    def test_a_missing_label_gives_a_warning_and_the_task_is_still_created(
        self, mcp_env, workspace, project, states, activity_tasks
    ):
        result = structured(self.create(workspace, project))

        assert result["warnings"] == ['label "bug" not found in this project']
        assert Issue.objects.get(pk=result["id"]).labels.count() == 0

    def test_a_label_on_a_later_page_is_found(self, mcp_env, workspace, project, states, activity_tasks):
        # Labels list newest first, so the label created first lands on page 2.
        Label.objects.create(name="bug", project=project, workspace=workspace)
        for number in range(105):
            Label.objects.create(name=f"label-{number:03d}", project=project, workspace=workspace)

        result = structured(self.create(workspace, project))

        assert result["warnings"] == []
        assert list(Issue.objects.get(pk=result["id"]).labels.values_list("name", flat=True)) == ["bug"]

    def test_the_task_is_left_unassigned_when_the_project_has_a_default_assignee(
        self, mcp_env, workspace, project, states, labels, create_user, activity_tasks
    ):
        Project.objects.filter(pk=project.pk).update(default_assignee=create_user)

        result = structured(self.create(workspace, project))

        assert Issue.objects.get(pk=result["id"]).assignees.count() == 0

    def test_parent_key_and_target_date_are_applied(
        self, mcp_env, workspace, project, states, labels, create_user, activity_tasks
    ):
        parent = make_issue(project, workspace, states["started"], "Epic", create_user)

        result = structured(
            self.create(workspace, project, parent_key=f"TP-{parent.sequence_id}", target_date="2027-01-31")
        )

        issue = Issue.objects.get(pk=result["id"])
        assert issue.parent_id == parent.id
        assert str(issue.target_date) == "2027-01-31"

    def test_a_project_the_caller_cannot_access_is_refused(self, mcp_env, workspace, project, states, create_user):
        ProjectMember.objects.filter(project=project, member=create_user).delete()

        assert f"Plane refused: you cannot create tasks in project {project.id}." in error_text(
            self.create(workspace, project)
        )
        assert Issue.objects.filter(project=project).count() == 0

    def test_a_failed_project_lookup_creates_no_task(self, mcp_env, workspace, project, states, labels, monkeypatch):
        original_get = server.PlaneApi.get

        def get(self, path, params=None):
            if path.endswith(f"/projects/{project.id}/"):
                raise ToolError("Plane rate limit reached; try again later.")
            return original_get(self, path, params)

        monkeypatch.setattr(server.PlaneApi, "get", get)

        assert "rate limit" in error_text(self.create(workspace, project))
        assert Issue.objects.filter(project=project).count() == 0

    def test_an_invalid_project_id_is_a_tool_error(self, mcp_env, workspace):
        assert "not a valid id" in error_text(
            call_tool(
                "create_plane_task",
                {
                    "workspace_slug": workspace.slug,
                    "project_id": "not-a-uuid",
                    "title": "x",
                    "description": "y",
                    "type": "bug",
                },
            )
        )

    def test_a_server_side_rejection_is_reported(self, mcp_env, workspace, project, states, labels, activity_tasks):
        result = self.create(workspace, project, target_date="not-a-date")

        assert "Plane rejected the request" in error_text(result)


def enable_modules(project):
    Project.objects.filter(pk=project.pk).update(module_view=True)


@pytest.mark.contract
class TestListPlaneModules:
    def list(self, workspace, project):
        return structured(
            call_tool("list_plane_modules", {"workspace_slug": workspace.slug, "project_id": str(project.id)})
        )

    def test_a_project_without_modules_enabled_lists_none(self, mcp_env, workspace, project):
        Module.objects.create(name="Wallet", project=project, workspace=workspace)

        assert self.list(workspace, project) == {"modules_enabled": False, "modules": []}

    def test_lists_active_modules_with_lead_and_leaves_archived_ones_out(
        self, mcp_env, workspace, project, create_user
    ):
        enable_modules(project)
        module = Module.objects.create(
            name="Wallet",
            description="Top-up and balance",
            status="in-progress",
            lead=create_user,
            project=project,
            workspace=workspace,
        )
        Module.objects.create(name="Old", project=project, workspace=workspace, archived_at="2026-01-01T00:00:00Z")

        assert self.list(workspace, project) == {
            "modules_enabled": True,
            "modules": [
                {
                    "id": str(module.id),
                    "name": "Wallet",
                    "description": "Top-up and balance",
                    "status": "in-progress",
                    "lead": create_user.display_name,
                }
            ],
        }

    def test_a_module_without_a_lead_has_no_lead_name(self, mcp_env, workspace, project):
        enable_modules(project)
        Module.objects.create(name="Wallet", project=project, workspace=workspace)

        assert self.list(workspace, project)["modules"][0]["lead"] is None

    def test_modules_on_a_later_page_are_listed(self, mcp_env, workspace, project):
        enable_modules(project)
        for number in range(105):
            Module.objects.create(name=f"module-{number:03d}", project=project, workspace=workspace)

        assert len(self.list(workspace, project)["modules"]) == 105

    def test_a_project_the_caller_cannot_access_is_refused(self, mcp_env, workspace, project, create_user):
        enable_modules(project)
        ProjectMember.objects.filter(project=project, member=create_user).delete()

        assert f"Plane refused: you cannot read modules in project {project.id}." in error_text(
            call_tool("list_plane_modules", {"workspace_slug": workspace.slug, "project_id": str(project.id)})
        )


@pytest.mark.contract
class TestGetPlaneTaskModules:
    def get(self, workspace, task):
        return structured(
            call_tool("get_plane_task", {"key": f"TP-{task.sequence_id}", "workspace_slug": workspace.slug})
        )

    def test_shows_the_modules_that_hold_the_task(self, mcp_env, workspace, project, states, create_user):
        enable_modules(project)
        task = make_issue(project, workspace, states["started"], "Fix wallet rounding", create_user)
        wallet = Module.objects.create(name="Wallet", project=project, workspace=workspace)
        Module.objects.create(name="Export", project=project, workspace=workspace)
        ModuleIssue.objects.create(module=wallet, issue=task, project=project, workspace=workspace)

        assert self.get(workspace, task)["modules"] == [{"id": str(wallet.id), "name": "Wallet"}]

    def test_a_project_without_modules_enabled_shows_none(self, mcp_env, workspace, project, states, create_user):
        task = make_issue(project, workspace, states["started"], "Fix wallet rounding", create_user)
        wallet = Module.objects.create(name="Wallet", project=project, workspace=workspace)
        ModuleIssue.objects.create(module=wallet, issue=task, project=project, workspace=workspace)

        assert self.get(workspace, task)["modules"] == []


@pytest.mark.contract
class TestCreatePlaneTaskModule:
    @pytest.fixture(autouse=True)
    def modules_enabled(self, project):
        enable_modules(project)

    def create(self, workspace, project, **extra):
        return call_tool(
            "create_plane_task",
            {
                "workspace_slug": workspace.slug,
                "project_id": str(project.id),
                "title": "Fix wallet top-up rounding",
                "description": "## Goal\nRound half up.",
                "type": "bug",
                **extra,
            },
        )

    def test_the_task_is_added_to_the_module(self, mcp_env, workspace, project, states, labels, activity_tasks):
        module = Module.objects.create(name="Wallet", project=project, workspace=workspace)

        with patch("plane.api.views.module.issue_activity"):
            result = structured(self.create(workspace, project, module_id=str(module.id)))

        assert result["warnings"] == []
        assert ModuleIssue.objects.filter(module=module, issue_id=result["id"]).count() == 1

    def test_a_module_of_another_project_creates_nothing(self, mcp_env, workspace, project, states, labels):
        other = Project.objects.create(name="Other", identifier="OT", workspace=workspace)
        foreign = Module.objects.create(name="Foreign", project=other, workspace=workspace)

        assert NOT_FOUND_MESSAGE in error_text(self.create(workspace, project, module_id=str(foreign.id)))
        assert Issue.objects.filter(project=project).count() == 0

    def test_an_archived_module_creates_nothing(self, mcp_env, workspace, project, states, labels):
        module = Module.objects.create(
            name="Old", project=project, workspace=workspace, archived_at="2026-01-01T00:00:00Z"
        )

        assert NOT_FOUND_MESSAGE in error_text(self.create(workspace, project, module_id=str(module.id)))
        assert Issue.objects.filter(project=project).count() == 0

    def test_a_project_without_modules_enabled_creates_nothing(self, mcp_env, workspace, project, states, labels):
        Project.objects.filter(pk=project.pk).update(module_view=False)
        module = Module.objects.create(name="Wallet", project=project, workspace=workspace)

        assert "Modules are not enabled" in error_text(self.create(workspace, project, module_id=str(module.id)))
        assert Issue.objects.filter(project=project).count() == 0
        assert ModuleIssue.objects.filter(module=module).count() == 0

    def test_an_invalid_module_id_creates_nothing(self, mcp_env, workspace, project, states, labels):
        assert "not a valid id" in error_text(self.create(workspace, project, module_id="not-a-uuid"))
        assert Issue.objects.filter(project=project).count() == 0

    def test_a_failed_module_add_keeps_the_task_and_warns(
        self, mcp_env, workspace, project, states, labels, activity_tasks, monkeypatch
    ):
        module = Module.objects.create(name="Wallet", project=project, workspace=workspace)
        original_post = server.PlaneApi.post

        def post(self, path, json_body, params=None):
            if path.endswith("/module-issues/"):
                raise ToolError("Plane rate limit reached; try again later.")
            return original_post(self, path, json_body, params)

        monkeypatch.setattr(server.PlaneApi, "post", post)

        result = structured(self.create(workspace, project, module_id=str(module.id)))

        assert Issue.objects.filter(pk=result["id"]).exists()
        assert len(result["warnings"]) == 1 and "could not be added to the module" in result["warnings"][0]
        assert ModuleIssue.objects.filter(issue_id=result["id"]).count() == 0


@pytest.mark.contract
def test_module_roadmap_round_trip(
    mcp_env, workspace, project, states, labels, create_user, activity_tasks, monkeypatch
):
    enable_modules(project)
    Project.objects.filter(pk=project.pk).update(default_assignee=create_user)
    locator = {"workspace_slug": workspace.slug, "project_id": str(project.id)}
    dates = {"start_date": "2027-01-01", "target_date": "2027-02-01"}
    module = structured(
        call_tool(
            "create_plane_module",
            {**locator, **dates, "name": "Roadmap", "description": "Roadmap: plans/project/roadmap.md"},
        )
    )
    module_locator = {**locator, "module_id": module["id"]}
    titles = ["P1 · Prepare", "P2 · Build", "P2 · api: Add the endpoint"]

    def create(index, **extra):
        return structured(
            call_tool(
                "create_plane_task",
                {
                    **module_locator,
                    "title": titles[index],
                    "description": "## Goal\nShip the roadmap.",
                    "type": "feature",
                    "external_id": f"{module['id']}:{('P1', 'P2', 'P2:api')[index]}",
                    **extra,
                },
            )
        )

    first = create(0)
    second = create(1)
    child = create(2, parent_key=second["key"], repository=REMOTE)
    assert create(2, parent_key=second["key"], repository=REMOTE)["id"] == child["id"]
    structured(
        call_tool("add_plane_task_relation", {**locator, "task_id": second["id"], "related_task_id": first["id"]})
    )

    writes = []
    original_request = requests.Session.request

    def request(session, method, url, **kwargs):
        if method != "GET":
            writes.append(method)
        return original_request(session, method, url, **kwargs)

    monkeypatch.setattr(requests.Session, "request", request)
    loaded = structured(call_tool("get_plane_module", module_locator))
    assert loaded["id"] == module["id"]
    assert loaded["url"] == module["url"]
    assert loaded["status"] == "planned"
    assert loaded["lead"] == str(create_user.id)
    assert {field: loaded[field] for field in dates} == dates
    tasks = {task["title"]: task for task in loaded["tasks"]}
    assert set(tasks) == set(titles)
    assert [tasks[title]["id"] for title in titles] == [first["id"], second["id"], child["id"]]
    assert [tasks[title]["phase"] for title in titles] == [1, 2, None]
    assert tasks[titles[2]]["parent_id"] == second["id"]
    assert tasks[titles[2]]["repository"] == "plane-mini/api"
    assert [tasks[title]["blocked_by"] for title in titles] == [[], [first["key"]], []]
    structured(
        call_tool("add_plane_task_relation", {**locator, "task_id": second["id"], "related_task_id": first["id"]})
    )
    assert not Issue.objects.filter(project=project, assignees__isnull=False).exists()
    assert writes == []


@pytest.mark.contract
class TestRevokedKey:
    def test_a_revoked_key_gets_the_sign_in_message(self, mcp_env, workspace, project):
        mcp_env.is_active = False
        mcp_env.save()

        assert SIGN_IN_MESSAGE in error_text(call_tool("search_plane_tasks", {"remote": REMOTE}))

    def test_the_key_is_not_in_the_error(self, mcp_env, workspace, project):
        mcp_env.is_active = False
        mcp_env.save()

        assert mcp_env.token not in error_text(call_tool("search_plane_tasks", {"remote": REMOTE}))

    def test_unknown_workspace_is_refused(self, mcp_env, project):
        assert "Plane refused: you cannot read this task." in error_text(
            call_tool("get_plane_task", {"key": "TP-1", "workspace_slug": f"no-{uuid4().hex[:6]}"})
        )
