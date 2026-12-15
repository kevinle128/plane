# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

# ruff: noqa: F401, F811
"""The Plane MCP tools that mirror the web app, against a live Plane API.

The MCP adds no rule: each tool calls /api/v1/ with the key of the caller, and Plane
applies that user's roles. These tests run the same tool as users with different roles
and expect Plane's own answer.
"""

from contextlib import contextmanager
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

import pytest
from django.utils import timezone

from plane.db.models import (
    APIToken,
    Cycle,
    CycleIssue,
    FileAsset,
    Issue,
    IssueActivity,
    IssueComment,
    IssueLink,
    IssueRelation,
    Module,
    ModuleIssue,
    Project,
    ProjectMember,
    State,
    User,
    WorkspaceMember,
)
from plane_mcp import server
from plane_mcp.plane_api import NOT_FOUND_MESSAGE

from .test_mcp_tools import (
    activity_tasks,
    call_tool,
    error_text,
    labels,
    make_issue,
    mcp_env,
    project,
    states,
    structured,
)

ADMIN, MEMBER, GUEST = 20, 15, 5


@pytest.fixture(autouse=True)
def background_tasks():
    """The tools write through Plane views that queue background tasks; none of them runs here."""
    names = [
        "plane.api.views.issue.issue_activity",
        "plane.api.views.issue.model_activity",
        "plane.api.views.issue.crawl_work_item_link_title",
        "plane.api.views.cycle.issue_activity",
        "plane.api.views.cycle.model_activity",
        "plane.api.views.module.issue_activity",
        "plane.api.views.module.model_activity",
    ]
    patches = [patch(name) for name in names]
    for started in patches:
        started.start()
    yield
    for started in patches:
        started.stop()


def make_user(workspace, project, ws_role=MEMBER, project_role=MEMBER):
    uid = uuid4().hex[:8]
    user = User.objects.create(email=f"u-{uid}@plane.so", username=f"u_{uid}", first_name=f"User{uid}")
    user.set_password("test-password")
    user.save()
    WorkspaceMember.objects.create(workspace=workspace, member=user, role=ws_role)
    if project is not None and project_role is not None:
        ProjectMember.objects.create(
            project=project, member=user, workspace=workspace, role=project_role, is_active=True
        )
    return user


@contextmanager
def as_user(user):
    token = APIToken.objects.create(user=user, label="test")
    with patch.object(server, "_api_key", lambda ctx: token.token):
        yield


def run(user, tool_name, /, **arguments):
    with as_user(user):
        return call_tool(tool_name, arguments)


def task_args(workspace, issue, project, **extra):
    return {"workspace_slug": workspace.slug, "project_id": str(project.id), "task_id": str(issue.id), **extra}


@pytest.fixture
def issue(workspace, project, states, create_user):
    return make_issue(project, workspace, states["started"], "Base task", create_user)


@pytest.fixture
def open_project(project):
    """Guests see all features, so a Guest is not restricted to their own tasks."""
    Project.objects.filter(pk=project.pk).update(guest_view_all_features=True)
    project.refresh_from_db()
    return project


def refused(project, action):
    return f"Plane refused: you cannot {action} in project {project.id}."


@pytest.mark.contract
class TestMemberCanUseEveryTool:
    """create_user is the project admin; a Member does the same through every tool."""

    @pytest.fixture
    def member(self, workspace, project):
        return make_user(workspace, project, MEMBER, MEMBER)

    def test_task_fields_state_comments_links_and_history(self, mcp_env, workspace, project, states, labels, member):
        issue = make_issue(project, workspace, states["backlog"], "Member task", member)
        label = labels["bug"]
        args = task_args(workspace, issue, project)

        updated = structured(
            run(
                member,
                "update_plane_task",
                **args,
                assignee_ids=[str(member.id)],
                priority="high",
                label_ids=[str(label.id)],
                start_date="2026-12-01",
                target_date="2026-12-31",
                state="Started",
            )
        )

        assert updated == {"id": str(issue.id)}
        issue.refresh_from_db()
        assert list(issue.assignees.values_list("id", flat=True)) == [member.id]
        assert list(issue.labels.values_list("id", flat=True)) == [label.id]
        assert (issue.priority, str(issue.start_date), str(issue.target_date)) == ("high", "2026-12-01", "2026-12-31")
        assert issue.state_id == states["started"].id

        comment = structured(run(member, "add_plane_task_comment", **args, comment="**Done** soon"))
        listed = structured(run(member, "list_plane_task_comments", **args))["comments"]
        assert [(c["id"], c["comment_html"]) for c in listed] == [(comment["id"], "<p><strong>Done</strong> soon</p>")]
        assert listed[0]["author_id"] == str(member.id)
        structured(run(member, "update_plane_task_comment", **args, comment_id=comment["id"], comment="Edited"))
        assert IssueComment.objects.get(pk=comment["id"]).comment_html == "<p>Edited</p>"

        link = structured(run(member, "add_plane_task_link", **args, url="https://example.com/a", title="A"))
        links = structured(run(member, "list_plane_task_links", **args))["links"]
        assert [item["url"] for item in links] == ["https://example.com/a"]
        structured(run(member, "delete_plane_task_link", **args, link_id=link["id"]))
        assert not IssueLink.objects.filter(pk=link["id"]).exists()

        IssueActivity.objects.create(
            issue=issue,
            project=project,
            workspace=workspace,
            actor=member,
            field="state",
            verb="updated",
            old_value="Backlog",
            new_value="Started",
        )
        history = structured(run(member, "get_plane_task_activity", **args, limit=5))["activities"]
        assert [(a["field"], a["new_value"]) for a in history] == [("state", "Started")]

    def test_lookup_lists(self, mcp_env, workspace, project, states, labels, member):
        slug = {"workspace_slug": workspace.slug}
        in_project = {**slug, "project_id": str(project.id)}

        state_names = {s["name"] for s in structured(run(member, "list_plane_states", **in_project))["states"]}
        assert state_names == {"Backlog", "Started", "Completed"}
        label_names = {item["name"] for item in structured(run(member, "list_plane_labels", **in_project))["labels"]}
        assert label_names == {"bug", "feature"}
        members = structured(run(member, "list_plane_members", **in_project))["members"]
        assert {(m["id"], m["role"], m["is_active"]) for m in members} >= {(str(member.id), MEMBER, True)}
        projects = structured(run(member, "list_plane_projects", **slug))["projects"]
        assert [(p["identifier"], p["is_member"]) for p in projects] == [("TP", True)]

    def test_cycles_and_modules(self, mcp_env, workspace, project, states, member):
        issue = make_issue(project, workspace, states["started"], "Planned", member)
        base = {"workspace_slug": workspace.slug, "project_id": str(project.id)}
        Project.objects.filter(pk=project.pk).update(cycle_view=True, module_view=True)

        cycle = structured(
            run(
                member,
                "create_plane_cycle",
                **base,
                name="Sprint 1",
                start_date=(timezone.now() - timedelta(days=1)).isoformat(),
                end_date=(timezone.now() + timedelta(days=13)).isoformat(),
            )
        )
        key = f"TP-{issue.sequence_id}"
        structured(run(member, "add_plane_tasks_to_cycle", **base, cycle_id=cycle["id"], tasks=[key]))
        assert CycleIssue.objects.filter(cycle_id=cycle["id"], issue=issue).exists()
        assert [c["name"] for c in structured(run(member, "list_plane_cycles", **base))["cycles"]] == ["Sprint 1"]
        current = structured(run(member, "list_plane_cycles", **base, view="current"))["cycles"]
        assert [c["name"] for c in current] == ["Sprint 1"]
        structured(run(member, "remove_plane_task_from_cycle", **base, cycle_id=cycle["id"], task=str(issue.id)))
        assert not CycleIssue.objects.filter(cycle_id=cycle["id"], issue=issue).exists()

        module = Module.objects.create(name="Roadmap", project=project, workspace=workspace)
        structured(run(member, "add_plane_tasks_to_module", **base, module_id=str(module.id), tasks=[key]))
        assert ModuleIssue.objects.filter(module=module, issue=issue).exists()
        structured(run(member, "remove_plane_task_from_module", **base, module_id=str(module.id), task=key))
        assert not ModuleIssue.objects.filter(module=module, issue=issue).exists()

    def test_a_task_of_another_project_is_reported_as_not_added(self, mcp_env, workspace, project, states, member):
        own = make_issue(project, workspace, states["started"], "Own", member)
        other = Project.objects.create(name="Other", identifier="OT", workspace=workspace)
        ProjectMember.objects.create(project=other, member=member, workspace=workspace, role=MEMBER, is_active=True)
        other_state = State.objects.create(
            name="Todo", color="#000000", group="unstarted", default=True, project=other, workspace=workspace
        )
        foreign = make_issue(other, workspace, other_state, "Foreign", member)
        Project.objects.filter(pk=project.pk).update(cycle_view=True, module_view=True)
        cycle = Cycle.objects.create(name="Open", project=project, workspace=workspace, owned_by=member)
        module = Module.objects.create(name="Roadmap", project=project, workspace=workspace)
        base = {"workspace_slug": workspace.slug, "project_id": str(project.id)}

        in_cycle = structured(
            run(
                member,
                "add_plane_tasks_to_cycle",
                **base,
                cycle_id=str(cycle.id),
                tasks=[f"TP-{own.sequence_id}", f"OT-{foreign.sequence_id}"],
            )
        )
        in_module = structured(
            run(
                member,
                "add_plane_tasks_to_module",
                **base,
                module_id=str(module.id),
                tasks=[str(own.id), str(foreign.id)],
            )
        )

        assert in_cycle["task_ids"] == [str(own.id)]
        assert in_cycle["not_added"] == [str(foreign.id)]
        assert in_module["task_ids"] == [str(own.id)]
        assert in_module["not_added"] == [str(foreign.id)]
        assert not CycleIssue.objects.filter(issue=foreign).exists()
        assert not ModuleIssue.objects.filter(issue=foreign).exists()

    def test_adding_tasks_to_a_completed_cycle_returns_plane_400(self, mcp_env, workspace, project, states, member):
        issue = make_issue(project, workspace, states["started"], "Late", member)
        Project.objects.filter(pk=project.pk).update(cycle_view=True)
        cycle = Cycle.objects.create(
            name="Old",
            project=project,
            workspace=workspace,
            owned_by=member,
            start_date=timezone.now() - timedelta(days=20),
            end_date=timezone.now() - timedelta(days=6),
        )

        message = error_text(
            run(
                member,
                "add_plane_tasks_to_cycle",
                workspace_slug=workspace.slug,
                project_id=str(project.id),
                cycle_id=str(cycle.id),
                tasks=[str(issue.id)],
            )
        )

        assert "CYCLE_COMPLETED" in message
        assert not CycleIssue.objects.filter(cycle=cycle).exists()

    def test_attachment_list_and_download_url_without_following_the_redirect(
        self, mcp_env, workspace, project, states, member
    ):
        issue = make_issue(project, workspace, states["started"], "With file", member)

        def attachment(name, is_uploaded):
            asset = FileAsset(
                workspace=workspace,
                project=project,
                issue=issue,
                entity_type=FileAsset.EntityTypeContext.ISSUE_ATTACHMENT,
                asset=f"uploads/{name}",
                attributes={"name": name, "size": 1, "type": "text/plain"},
                is_uploaded=is_uploaded,
            )
            asset.save(created_by_id=member.id)
            return asset

        uploaded, pending = attachment("x.txt", True), attachment("y.txt", False)
        args = task_args(workspace, issue, project)

        with patch("plane.api.views.issue.S3Storage") as storage:
            storage.return_value.generate_presigned_url.return_value = "https://storage.invalid/x.txt?sig=1"
            listed = structured(run(member, "list_plane_task_attachments", **args))["attachments"]
            # A followed redirect would fail here: storage.invalid does not resolve.
            detail = structured(run(member, "get_plane_task_attachment", **args, attachment_id=str(uploaded.id)))
            not_uploaded = error_text(run(member, "get_plane_task_attachment", **args, attachment_id=str(pending.id)))

        assert [(a["id"], a["name"]) for a in listed] == [(str(uploaded.id), "x.txt")]
        assert detail["download_url"] == "https://storage.invalid/x.txt?sig=1"
        assert detail["name"] == "x.txt"
        assert "The asset is not uploaded." in not_uploaded

    def test_batch_create_reports_each_item(self, mcp_env, workspace, project, states, labels, member):
        closed = Project.objects.create(name="Closed", identifier="CL", workspace=workspace)
        items = [
            {"project_id": str(project.id), "title": "One", "description": "Do one.", "type": "bug"},
            {"project_id": str(closed.id), "title": "Hidden", "description": "Hidden.", "type": "bug"},
            {"project_id": str(project.id), "title": "Three", "description": "Do three.", "type": "feature"},
        ]

        results = structured(run(member, "create_plane_tasks", workspace_slug=workspace.slug, tasks=items))["results"]

        assert [r["ok"] for r in results] == [True, False, True]
        assert results[1]["error"] == refused(closed, "create tasks")
        assert sorted(Issue.objects.filter(project=project).values_list("name", flat=True)) == ["One", "Three"]

    def test_a_batch_item_with_a_bad_parent_does_not_stop_the_next(
        self, mcp_env, workspace, project, states, labels, member
    ):
        items = [
            {
                "project_id": str(project.id),
                "title": "Orphan",
                "description": "d",
                "type": "bug",
                "parent_key": "TP-9999",
            },
            {"project_id": str(project.id), "title": "Fine", "description": "d", "type": "bug"},
        ]

        results = structured(run(member, "create_plane_tasks", workspace_slug=workspace.slug, tasks=items))["results"]

        assert [r["ok"] for r in results] == [False, True]
        assert results[0]["error"] == NOT_FOUND_MESSAGE


@pytest.mark.contract
class TestJoinTool:
    def test_member_joins_a_public_project_with_the_workspace_role(self, mcp_env, workspace, create_user):
        public = Project.objects.create(name="Public", identifier="PB", workspace=workspace, network=2)
        newcomer = make_user(workspace, None, MEMBER)

        result = structured(
            run(newcomer, "join_plane_project", workspace_slug=workspace.slug, project_id=str(public.id))
        )

        assert result == {"project_id": str(public.id), "joined": True}
        assert ProjectMember.objects.get(project=public, member=newcomer).role == MEMBER

    def test_member_is_refused_on_a_secret_project(self, mcp_env, workspace, create_user):
        secret = Project.objects.create(name="Secret", identifier="SC", workspace=workspace, network=0)
        member = make_user(workspace, None, MEMBER)

        message = error_text(
            run(member, "join_plane_project", workspace_slug=workspace.slug, project_id=str(secret.id))
        )

        assert refused(secret, "join this project") in message
        assert not ProjectMember.objects.filter(project=secret, member=member).exists()

    def test_workspace_admin_joins_a_secret_project(self, mcp_env, workspace, create_user):
        secret = Project.objects.create(name="Secret", identifier="SC", workspace=workspace, network=0)
        admin = make_user(workspace, None, ADMIN)

        structured(run(admin, "join_plane_project", workspace_slug=workspace.slug, project_id=str(secret.id)))

        assert ProjectMember.objects.get(project=secret, member=admin).role == ADMIN

    def test_workspace_guest_is_refused(self, mcp_env, workspace, create_user):
        public = Project.objects.create(name="Public", identifier="PB", workspace=workspace, network=2)
        guest = make_user(workspace, None, GUEST)

        message = error_text(run(guest, "join_plane_project", workspace_slug=workspace.slug, project_id=str(public.id)))

        assert refused(public, "join this project") in message

    def test_joining_twice_is_a_no_op(self, mcp_env, workspace, create_user):
        public = Project.objects.create(name="Public", identifier="PB", workspace=workspace, network=2)
        member = make_user(workspace, public, MEMBER, ADMIN)

        structured(run(member, "join_plane_project", workspace_slug=workspace.slug, project_id=str(public.id)))

        assert ProjectMember.objects.get(project=public, member=member).role == ADMIN

    def test_a_deactivated_member_is_reactivated_with_the_workspace_role(self, mcp_env, workspace, create_user):
        public = Project.objects.create(name="Public", identifier="PB", workspace=workspace, network=2)
        member = make_user(workspace, public, MEMBER, ADMIN)
        ProjectMember.objects.filter(project=public, member=member).update(is_active=False)

        structured(run(member, "join_plane_project", workspace_slug=workspace.slug, project_id=str(public.id)))

        row = ProjectMember.objects.get(project=public, member=member)
        assert (row.is_active, row.role) == (True, MEMBER)


@pytest.mark.contract
class TestGuestRoles:
    @pytest.fixture
    def guest(self, workspace, open_project):
        return make_user(workspace, open_project, MEMBER, GUEST)

    def test_every_write_tool_is_refused_with_the_action_and_the_project(
        self, mcp_env, workspace, open_project, states, issue, guest
    ):
        project = open_project
        base = {"workspace_slug": workspace.slug, "project_id": str(project.id)}
        task = task_args(workspace, issue, project)
        Project.objects.filter(pk=project.pk).update(cycle_view=True, module_view=True)
        cycle = Cycle.objects.create(name="C", project=project, workspace=workspace, owned_by=issue.created_by)
        module = Module.objects.create(name="M", project=project, workspace=workspace)
        link = IssueLink.objects.create(issue=issue, project=project, workspace=workspace, url="https://example.com")
        attempts = {
            "update tasks": ("update_plane_task", {**task, "priority": "high"}),
            "delete this task": ("delete_plane_task", task),
            "add links": ("add_plane_task_link", {**task, "url": "https://example.com/x"}),
            "delete links": ("delete_plane_task_link", {**task, "link_id": str(link.id)}),
            "create cycles": ("create_plane_cycle", {**base, "name": "New"}),
            "add tasks to cycles": (
                "add_plane_tasks_to_cycle",
                {**base, "cycle_id": str(cycle.id), "tasks": [str(issue.id)]},
            ),
            "remove tasks from cycles": (
                "remove_plane_task_from_cycle",
                {**base, "cycle_id": str(cycle.id), "task": str(issue.id)},
            ),
            "add tasks to modules": (
                "add_plane_tasks_to_module",
                {**base, "module_id": str(module.id), "tasks": [str(issue.id)]},
            ),
            "remove tasks from modules": (
                "remove_plane_task_from_module",
                {**base, "module_id": str(module.id), "task": str(issue.id)},
            ),
        }

        for action, (tool, arguments) in attempts.items():
            assert refused(project, action) in error_text(run(guest, tool, **arguments)), tool
        assert Issue.objects.get(pk=issue.pk).priority == "none"
        assert IssueLink.objects.filter(pk=link.pk).exists()

    def test_batch_create_marks_each_item_refused(self, mcp_env, workspace, open_project, states, labels, guest):
        items = [{"project_id": str(open_project.id), "title": "T", "description": "d", "type": "bug"}]

        results = structured(run(guest, "create_plane_tasks", workspace_slug=workspace.slug, tasks=items))["results"]

        assert results == [{"ok": False, "error": refused(open_project, "create tasks")}]
        assert not Issue.objects.filter(name="T").exists()

    def test_read_tools_work(self, mcp_env, workspace, open_project, states, labels, issue, guest):
        base = {"workspace_slug": workspace.slug, "project_id": str(open_project.id)}
        task = task_args(workspace, issue, open_project)

        assert structured(run(guest, "list_plane_states", **base))["states"]
        assert structured(run(guest, "list_plane_labels", **base))["labels"]
        assert structured(run(guest, "list_plane_members", **base))["members"]
        assert structured(run(guest, "list_plane_task_comments", **task)) == {"comments": []}
        assert structured(run(guest, "list_plane_task_links", **task)) == {"links": []}
        assert structured(run(guest, "list_plane_task_attachments", **task)) == {"attachments": []}
        assert structured(run(guest, "list_plane_cycles", **base)) == {"cycles": []}
        assert "activities" in structured(run(guest, "get_plane_task_activity", **task))

    def test_a_guest_can_comment_and_edit_their_own_comment(self, mcp_env, workspace, open_project, issue, guest):
        task = task_args(workspace, issue, open_project)

        comment = structured(run(guest, "add_plane_task_comment", **task, comment="From a guest"))
        structured(run(guest, "update_plane_task_comment", **task, comment_id=comment["id"], comment="Edited"))

        assert IssueComment.objects.get(pk=comment["id"]).comment_html == "<p>Edited</p>"


@pytest.mark.contract
class TestRestrictedGuest:
    """A Guest of a project without guest_view_all_features sees only the tasks they created."""

    @pytest.fixture
    def guest(self, workspace, project):
        return make_user(workspace, project, MEMBER, GUEST)

    def test_another_users_task_answers_with_the_not_found_message(self, mcp_env, workspace, project, issue, guest):
        task = task_args(workspace, issue, project)
        for tool, extra in [
            ("list_plane_task_comments", {}),
            ("get_plane_task_activity", {}),
            ("list_plane_task_attachments", {}),
            ("list_plane_task_links", {}),
            ("add_plane_task_comment", {"comment": "hello"}),
        ]:
            assert NOT_FOUND_MESSAGE in error_text(run(guest, tool, **task, **extra)), tool

    def test_a_link_write_is_refused_by_the_guest_role_before_visibility_is_checked(
        self, mcp_env, workspace, project, issue, guest
    ):
        # A Guest cannot write links at all, so Plane answers 403 here, not 404.
        message = error_text(
            run(guest, "add_plane_task_link", **task_args(workspace, issue, project), url="https://example.com/x")
        )

        assert refused(project, "add links") in message

    def test_the_guests_own_task_works(self, mcp_env, workspace, project, states, guest):
        own = make_issue(project, workspace, states["started"], "Mine", guest)
        task = task_args(workspace, own, project)

        assert structured(run(guest, "list_plane_task_comments", **task)) == {"comments": []}
        structured(run(guest, "add_plane_task_comment", **task, comment="mine"))
        assert "activities" in structured(run(guest, "get_plane_task_activity", **task))
        assert structured(run(guest, "list_plane_task_attachments", **task)) == {"attachments": []}

    def test_search_shows_only_the_guests_own_tasks(self, mcp_env, workspace, project, states, issue, guest):
        make_issue(project, workspace, states["started"], "Mine", guest)

        result = structured(run(guest, "search_plane_tasks", workspace_slug=workspace.slug))

        assert [t["title"] for t in result["tasks"]] == ["Mine"]


@pytest.mark.contract
class TestDeleteAndCommentRoles:
    def test_delete_by_the_creator_member(self, mcp_env, workspace, project, states):
        member = make_user(workspace, project, MEMBER, MEMBER)
        own = make_issue(project, workspace, states["started"], "Mine", member)

        structured(run(member, "delete_plane_task", **task_args(workspace, own, project)))

        assert not Issue.objects.filter(pk=own.pk).exists()

    def test_delete_by_a_member_who_is_not_the_creator_is_refused(self, mcp_env, workspace, project, issue):
        member = make_user(workspace, project, MEMBER, MEMBER)

        message = error_text(run(member, "delete_plane_task", **task_args(workspace, issue, project)))

        assert Issue.objects.filter(pk=issue.pk).exists()
        assert refused(project, "delete this task") in message

    def test_delete_by_a_project_admin(self, mcp_env, workspace, project, states):
        author = make_user(workspace, project, MEMBER, MEMBER)
        theirs = make_issue(project, workspace, states["started"], "Theirs", author)
        admin = make_user(workspace, project, ADMIN, ADMIN)

        structured(run(admin, "delete_plane_task", **task_args(workspace, theirs, project)))

        assert not Issue.objects.filter(pk=theirs.pk).exists()

    def test_comment_edit_by_author_other_member_and_admin(self, mcp_env, workspace, project, issue):
        author = make_user(workspace, project, MEMBER, MEMBER)
        other = make_user(workspace, project, MEMBER, MEMBER)
        admin = make_user(workspace, project, ADMIN, ADMIN)
        task = task_args(workspace, issue, project)
        comment = structured(run(author, "add_plane_task_comment", **task, comment="first"))

        structured(run(author, "update_plane_task_comment", **task, comment_id=comment["id"], comment="by author"))
        refused_message = error_text(
            run(other, "update_plane_task_comment", **task, comment_id=comment["id"], comment="by other")
        )
        structured(run(admin, "update_plane_task_comment", **task, comment_id=comment["id"], comment="by admin"))

        assert refused(project, "edit this comment") in refused_message
        assert IssueComment.objects.get(pk=comment["id"]).comment_html == "<p>by admin</p>"


@pytest.mark.contract
class TestStateResolution:
    def test_by_name_by_id_and_by_group(self, mcp_env, workspace, project, states, issue, create_user):
        args = task_args(workspace, issue, project)

        structured(run(create_user, "update_plane_task", **args, state="Backlog"))
        assert Issue.objects.get(pk=issue.pk).state_id == states["backlog"].id
        structured(run(create_user, "update_plane_task", **args, state=str(states["started"].id)))
        assert Issue.objects.get(pk=issue.pk).state_id == states["started"].id
        structured(run(create_user, "update_plane_task", **args, state_group="completed"))
        assert Issue.objects.get(pk=issue.pk).state_id == states["completed"].id

    def test_a_group_with_two_states_lists_the_choices(self, mcp_env, workspace, project, states, issue, create_user):
        State.objects.create(name="Reviewed", color="#000000", group="completed", project=project, workspace=workspace)

        message = error_text(
            run(create_user, "update_plane_task", **task_args(workspace, issue, project), state_group="completed")
        )

        assert "Completed" in message and "Reviewed" in message
        assert Issue.objects.get(pk=issue.pk).state_id == states["started"].id

    def test_an_unknown_state_name_lists_the_states(self, mcp_env, workspace, project, states, issue, create_user):
        message = error_text(
            run(create_user, "update_plane_task", **task_args(workspace, issue, project), state="Nope")
        )

        assert "No state matches 'Nope'" in message and "Started" in message


@pytest.mark.contract
class TestWorkspaceSearch:
    def test_joined_projects_are_searched_and_a_public_project_not_joined_is_refused(
        self, mcp_env, workspace, project, states, issue, create_user
    ):
        public = Project.objects.create(name="Public", identifier="PB", workspace=workspace, network=2)
        outsider = make_user(workspace, project, MEMBER, MEMBER)

        result = structured(run(outsider, "search_plane_tasks", workspace_slug=workspace.slug))

        assert [t["title"] for t in result["tasks"]] == ["Base task"]
        [entry] = result["refused_projects"]
        assert entry["project_id"] == str(public.id)
        assert entry["name"] == "Public"
        assert entry["url"] == f"https://plane.example.com/{workspace.slug}/projects/{public.id}/issues/"
        assert "join_plane_project" in entry["hint"]

    def test_after_joining_the_project_is_searched(self, mcp_env, workspace, project, states, issue, create_user):
        public = Project.objects.create(name="Public", identifier="PB", workspace=workspace, network=2)
        public_state = State.objects.create(
            name="Todo", color="#000000", group="unstarted", default=True, project=public, workspace=workspace
        )
        make_issue(public, workspace, public_state, "Public task", create_user)
        user = make_user(workspace, project, MEMBER, MEMBER)

        structured(run(user, "join_plane_project", workspace_slug=workspace.slug, project_id=str(public.id)))
        result = structured(run(user, "search_plane_tasks", workspace_slug=workspace.slug))

        assert sorted(t["title"] for t in result["tasks"]) == ["Base task", "Public task"]
        assert "refused_projects" not in result


@pytest.mark.contract
class TestRelatedTasksInHiddenProjects:
    def test_a_blocker_in_a_hidden_project_is_left_out_of_a_module(
        self, mcp_env, workspace, project, states, issue, create_user
    ):
        Project.objects.filter(pk=project.pk).update(module_view=True)
        hidden_project = Project.objects.create(name="Hidden", identifier="HID", workspace=workspace)
        hidden_state = State.objects.create(
            name="Backlog", color="#000000", group="backlog", default=True, project=hidden_project, workspace=workspace
        )
        hidden = make_issue(hidden_project, workspace, hidden_state, "Not for you", create_user)
        module = Module.objects.create(name="Roadmap", project=project, workspace=workspace)
        ModuleIssue.objects.create(module=module, issue=issue, project=project, workspace=workspace)
        IssueRelation.objects.create(
            issue=issue, related_issue=hidden, relation_type="blocked_by", project=project, workspace=workspace
        )
        member = make_user(workspace, project, MEMBER, MEMBER)

        result = structured(
            run(
                member,
                "get_plane_module",
                workspace_slug=workspace.slug,
                project_id=str(project.id),
                module_id=str(module.id),
            )
        )

        assert [(t["key"], t["blocked_by"]) for t in result["tasks"]] == [(f"TP-{issue.sequence_id}", [])]
