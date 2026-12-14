# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import json
import threading
from datetime import timedelta

import pytest
from django.db import connection
from django.utils import timezone
from rest_framework.test import APIClient

from plane.bgtasks.issue_activities_task import issue_activity
from plane.bgtasks.notification_task import notifications
from plane.bgtasks.webhook_task import model_activity
from plane.db.models import (
    ExtensionWebhookDelivery,
    Issue,
    IssueActivity,
    IssueSubscriber,
    Notification,
    Project,
    ProjectMember,
    State,
    User,
    UserNotificationPreference,
    WorkItemAutoStateChange,
    WorkItemSession,
    WorkspaceAutomationSetting,
    WorkspaceExtension,
    WorkspaceExtensionStatus,
    WorkspaceMember,
    Workspace,
)
from plane.db.models.user import BotTypeEnum
from plane.extensions import auto_state
from plane.tests.agent_git_fixtures import client_for_user, make_workspace_user
from plane.tests.extension_fixtures import (
    WEBHOOK_URL,
    encode,
    make_board,
    make_issue,
    post_signed,
    register_extension,
    session_body,
    sign,
)

pytestmark = pytest.mark.contract


@pytest.fixture
def extension(db, workspace):
    return register_extension(workspace)


@pytest.fixture
def board(db, workspace, create_user):
    return make_board(workspace, create_user)


@pytest.fixture
def switch_on(db, workspace):
    return WorkspaceAutomationSetting.objects.create(workspace=workspace, auto_change_task_state=True)


def reload(issue):
    issue.refresh_from_db()
    return issue


@pytest.mark.django_db
class TestSignatureAndPayload:
    def test_bad_signature_is_refused(self, api_client, extension, board):
        issue = make_issue(board)

        response = post_signed(api_client, session_body(issue), signature="sha256=" + "0" * 64)

        assert response.status_code == 401
        assert not WorkItemSession.objects.exists()

    def test_missing_signature_is_refused(self, api_client, extension, board):
        response = api_client.generic(
            "POST", WEBHOOK_URL, encode(session_body(make_issue(board))), content_type="application/json"
        )

        assert response.status_code == 401

    def test_unknown_team_is_refused(self, api_client, extension, board):
        body = session_body(make_issue(board))
        body["team_id"] = "team-unknown"

        assert post_signed(api_client, body).status_code == 401

    def test_secret_of_another_extension_does_not_verify(self, api_client, extension, board):
        assert (
            post_signed(api_client, session_body(make_issue(board)), secret="other-secret-value-0002").status_code
            == 401
        )

    def test_disabled_extension_gets_401(self, api_client, extension, board):
        extension.status = WorkspaceExtensionStatus.DISABLED
        extension.save()

        assert post_signed(api_client, session_body(make_issue(board))).status_code == 401

    def test_bad_payload_after_a_good_signature_is_400(self, api_client, extension, board):
        body = session_body(make_issue(board), state="running")

        assert post_signed(api_client, body).status_code == 400
        assert not ExtensionWebhookDelivery.objects.exists()

    def test_body_that_is_not_json_is_400(self, api_client, extension):
        assert post_signed(api_client, b"not json").status_code == 400

    def test_body_without_a_team_is_400(self, api_client, extension):
        assert post_signed(api_client, b'{"event": "session.upserted"}').status_code == 400

    def test_oversized_body_is_413(self, api_client, extension, board):
        body = session_body(make_issue(board))
        body["padding"] = "x" * (256 * 1024)

        assert post_signed(api_client, body).status_code == 413

    def test_signature_covers_the_raw_bytes(self, api_client, extension, board):
        raw = json.dumps(session_body(make_issue(board)), indent=2).encode()

        assert post_signed(api_client, raw).status_code == 200
        reformatted = json.dumps(json.loads(raw)).encode()
        assert post_signed(api_client, reformatted, signature=sign(raw)).status_code == 401


@pytest.mark.django_db
class TestStoreSession:
    def test_session_is_stored_and_the_state_stays_with_the_switch_off(self, api_client, extension, board, workspace):
        issue = make_issue(board)

        response = post_signed(api_client, session_body(issue))

        assert response.status_code == 200 and response.json() == {"status": "stored"}
        row = WorkItemSession.objects.get(workspace=workspace, session_id="agent-1")
        assert row.issue_id == issue.id and row.state == "active" and row.first_webhook_at is not None
        assert reload(issue).state_id == board.todo.id
        assert not WorkItemAutoStateChange.objects.exists()

    def test_duplicate_event_changes_nothing(self, api_client, extension, board, switch_on, mock_celery):
        issue = make_issue(board)
        body = session_body(issue, event_id="evt-same")

        first = post_signed(api_client, body)
        second = post_signed(api_client, body)

        assert first.json() == {"status": "stored"} and second.json() == {"status": "duplicate"}
        assert WorkItemAutoStateChange.objects.count() == 1
        assert WorkItemSession.objects.count() == 1
        assert ExtensionWebhookDelivery.objects.filter(event_id="evt-same").count() == 1

    def test_older_snapshot_with_a_new_event_id_is_stale(self, api_client, extension, board):
        issue = make_issue(board)
        post_signed(api_client, session_body(issue, minutes=10, turns=9))

        response = post_signed(api_client, session_body(issue, minutes=5, turns=2))

        assert response.json() == {"status": "stale"}
        assert WorkItemSession.objects.get().turns == 9

    def test_unknown_task_is_ignored_but_remembered(self, api_client, extension, board):
        issue = make_issue(board)
        body = session_body(issue)
        body["session"]["task_id"] = "00000000-0000-4000-8000-000000000001"

        response = post_signed(api_client, body)

        assert response.status_code == 200 and response.json() == {"status": "ignored"}
        assert not WorkItemSession.objects.exists()
        assert ExtensionWebhookDelivery.objects.count() == 1

    def test_session_of_a_task_that_is_not_a_work_item_is_ignored(self, api_client, extension, board):
        issue = make_issue(board)
        body = session_body(issue)
        body["session"]["task_id"] = "tsk_manual_task"
        body["session"]["task_key"] = None

        response = post_signed(api_client, body)

        assert response.status_code == 200 and response.json() == {"status": "ignored"}
        assert not WorkItemSession.objects.exists()

    def test_task_of_another_workspace_is_ignored(self, api_client, extension, board, create_user):
        other = Workspace.objects.create(name="Other", slug="other-ws", owner=create_user)
        foreign = make_issue(make_board(other, create_user, "OT"))

        response = post_signed(api_client, session_body(foreign))

        assert response.json() == {"status": "ignored"}
        assert not WorkItemSession.objects.exists()

    def test_draft_task_is_ignored(self, api_client, extension, board):
        issue = make_issue(board)
        Issue.objects.filter(pk=issue.pk).update(is_draft=True)

        assert post_signed(api_client, session_body(issue)).json() == {"status": "ignored"}

    def test_delivery_verified_just_before_a_disable_is_refused(self, api_client, extension, board, mocker):
        issue = make_issue(board)
        from plane.extensions import signature

        original = signature.verify

        def verify_then_disable(*args, **kwargs):
            result = original(*args, **kwargs)
            WorkspaceExtension.objects.filter(pk=extension.pk).update(status=WorkspaceExtensionStatus.DISABLED)
            return result

        mocker.patch("plane.api.views.agent_memory_webhook.signature.verify", side_effect=verify_then_disable)

        response = post_signed(api_client, session_body(issue))

        assert response.status_code == 401
        assert not WorkItemSession.objects.exists() and not ExtensionWebhookDelivery.objects.exists()

    def test_delivery_verified_just_before_a_new_secret_is_refused(self, api_client, extension, board, mocker):
        issue = make_issue(board)
        from plane.extensions import signature
        from plane.license.utils.encryption import encrypt_data

        original = signature.verify

        def verify_then_rotate(*args, **kwargs):
            result = original(*args, **kwargs)
            WorkspaceExtension.objects.filter(pk=extension.pk).update(
                webhook_secret=encrypt_data("rotated-secret-0003")
            )
            return result

        mocker.patch("plane.api.views.agent_memory_webhook.signature.verify", side_effect=verify_then_rotate)

        assert post_signed(api_client, session_body(issue)).status_code == 401


@pytest.mark.django_db
class TestAutomaticInProgress:
    @pytest.mark.parametrize("origin", ["done", "cancelled", "backlog", "todo"])
    def test_moves_from_any_state_once(
        self, api_client, extension, board, switch_on, mock_celery, django_capture_on_commit_callbacks, origin
    ):
        issue = make_issue(board, state=getattr(board, origin))

        with django_capture_on_commit_callbacks(execute=True):
            response = post_signed(api_client, session_body(issue))
        with django_capture_on_commit_callbacks(execute=True):
            post_signed(api_client, session_body(issue, session_id="agent-2"))

        assert response.status_code == 200
        issue = reload(issue)
        assert issue.state_id == board.in_progress.id and issue.completed_at is None
        change = WorkItemAutoStateChange.objects.get()
        assert change.from_state_id == getattr(board, origin).id and change.to_state_id == board.in_progress.id
        assert change.to_state_name == "In Progress" and change.reason == "session_started"
        assert change.session.session_id == "agent-1"
        assert change.activity_dispatched_at is not None

    def test_triage_item_moves(
        self, api_client, extension, board, switch_on, mock_celery, django_capture_on_commit_callbacks
    ):
        triage = State.objects.create(name="Triage", project=board.project, group="triage", is_triage=True)
        issue = make_issue(board, state=triage)

        with django_capture_on_commit_callbacks(execute=True):
            post_signed(api_client, session_body(issue))

        assert reload(issue).state_id == board.in_progress.id

    def test_first_delivery_creates_the_automation_bot(
        self, api_client, extension, board, switch_on, mock_celery, django_capture_on_commit_callbacks, workspace
    ):
        issue = make_issue(board)
        assert not User.objects.filter(bot_type=BotTypeEnum.AUTOMATION).exists()

        with django_capture_on_commit_callbacks(execute=True):
            post_signed(api_client, session_body(issue))

        bot = User.objects.get(bot_type=BotTypeEnum.AUTOMATION)
        assert bot.is_bot and bot.display_name == "Plane" and bot.email
        assert WorkItemAutoStateChange.objects.get().actor_id == bot.id
        assert not WorkspaceMember.objects.filter(member=bot).exists()
        assert reload(issue).updated_by_id == bot.id
        assert not bot.has_usable_password()

    def test_activity_notification_and_members_list(
        self,
        api_client,
        extension,
        board,
        switch_on,
        mock_celery,
        django_capture_on_commit_callbacks,
        workspace,
        create_user,
    ):
        subscriber = make_workspace_user(workspace, 15)
        issue = make_issue(board)
        ProjectMember.objects.create(project=board.project, member=subscriber, role=15, is_active=True)
        UserNotificationPreference.objects.get_or_create(user=subscriber)
        IssueSubscriber.objects.create(issue=issue, subscriber=subscriber, project=board.project)

        with django_capture_on_commit_callbacks(execute=True):
            post_signed(api_client, session_body(issue))

        bot = User.objects.get(bot_type=BotTypeEnum.AUTOMATION)
        calls = [call.kwargs for call in mock_celery.call_args_list]
        activity_call = next(kwargs for kwargs in calls if kwargs.get("type") == "issue.activity.updated")
        model_call = next(kwargs for kwargs in calls if kwargs.get("model_name") == "issue")
        assert isinstance(model_call["requested_data"], dict)
        assert list(model_call["requested_data"]) == ["state"]
        assert model_call["actor_id"] == str(bot.id) and model_call["slug"] == workspace.slug

        mock_celery.reset_mock()
        model_activity(**model_call)
        webhook_event = mock_celery.call_args.kwargs
        assert webhook_event["event"] == "issue" and webhook_event["verb"] == "updated"
        assert webhook_event["field"] == "state" and webhook_event["actor_id"] == str(bot.id)
        assert webhook_event["old_value"] == str(board.todo.id) and webhook_event["new_value"] == str(
            board.in_progress.id
        )

        issue_activity(**activity_call)
        activity = IssueActivity.objects.get(issue=issue, field="state")
        assert activity.actor_id == bot.id and activity.new_value == "In Progress" and activity.old_value == "Todo"

        notification_call = [
            call.kwargs for call in mock_celery.call_args_list if "issue_activities_created" in call.kwargs
        ][-1]
        notifications(**notification_call)
        assert Notification.objects.filter(receiver=subscriber, entity_identifier=issue.id).exists()

        members = client_for_user(create_user).get(f"/api/workspaces/{workspace.slug}/members/")
        assert members.status_code == 200
        assert str(bot.id) not in json.dumps(members.json())

    def test_enqueue_failure_leaves_the_row_for_the_beat_task(
        self, api_client, extension, board, switch_on, mock_celery, django_capture_on_commit_callbacks, mocker
    ):
        issue = make_issue(board)
        failing = mocker.patch(
            "plane.extensions.auto_state.issue_activity.delay", side_effect=RuntimeError("broker down")
        )

        with django_capture_on_commit_callbacks(execute=True):
            response = post_signed(api_client, session_body(issue))

        assert response.status_code == 200 and response.json() == {"status": "stored"}
        assert reload(issue).state_id == board.in_progress.id
        change = WorkItemAutoStateChange.objects.get()
        assert change.activity_dispatched_at is None
        failing.assert_called_once()

        assert auto_state.dispatch_pending() == 0  # too young for the beat task
        WorkItemAutoStateChange.objects.filter(pk=change.pk).update(created_at=timezone.now() - timedelta(minutes=2))
        failing.side_effect = None
        assert auto_state.dispatch_pending() == 1
        change.refresh_from_db()
        assert change.activity_dispatched_at is not None
        assert auto_state.dispatch_pending() == 0

    def test_failure_of_the_second_enqueue_resends_only_the_webhook(
        self, api_client, extension, board, switch_on, mock_celery, django_capture_on_commit_callbacks, mocker
    ):
        issue = make_issue(board)
        activity = mocker.patch("plane.extensions.auto_state.issue_activity.delay")
        webhook = mocker.patch(
            "plane.extensions.auto_state.model_activity.delay", side_effect=RuntimeError("broker down")
        )

        with django_capture_on_commit_callbacks(execute=True):
            post_signed(api_client, session_body(issue))

        change = WorkItemAutoStateChange.objects.get()
        assert change.activity_dispatched_at is not None and change.webhook_dispatched_at is None
        WorkItemAutoStateChange.objects.filter(pk=change.pk).update(created_at=timezone.now() - timedelta(minutes=2))
        webhook.side_effect = None

        assert auto_state.dispatch_pending() == 1

        assert activity.call_count == 1 and webhook.call_count == 2
        change.refresh_from_db()
        assert change.webhook_dispatched_at is not None
        assert auto_state.dispatch_pending() == 0 and activity.call_count == 1 and webhook.call_count == 2

    def test_switch_off_changes_nothing(self, api_client, extension, board):
        issue = make_issue(board, state=board.done)

        post_signed(api_client, session_body(issue))

        assert reload(issue).state_id == board.done.id
        assert not WorkItemAutoStateChange.objects.exists()

    def test_archived_item_stores_the_session_without_a_state_change(self, api_client, extension, board, switch_on):
        issue = make_issue(board)
        Issue.objects.filter(pk=issue.pk).update(archived_at=timezone.now().date())

        response = post_signed(api_client, session_body(issue))

        assert response.json() == {"status": "stored"}
        assert reload(issue).state_id == board.todo.id
        assert WorkItemSession.objects.count() == 1 and not WorkItemAutoStateChange.objects.exists()

    def test_project_without_a_started_state_is_left_alone(
        self, api_client, extension, workspace, create_user, switch_on
    ):
        project = Project.objects.create(name="Bare", identifier="BR", workspace=workspace)
        todo = State.objects.create(name="Todo", project=project, group="unstarted", default=True)
        issue = Issue.objects.create(name="Task", project=project, workspace=workspace, state=todo)

        post_signed(api_client, session_body(issue))

        assert reload(issue).state_id == todo.id and WorkItemSession.objects.count() == 1


@pytest.mark.django_db(transaction=True)
class TestConcurrentStarts:
    def test_two_sessions_on_one_item_make_one_state_change(self, extension, board, switch_on, mock_celery):
        issue = make_issue(board)
        statuses = []

        def deliver(session_id):
            try:
                statuses.append(post_signed(APIClient(), session_body(issue, session_id=session_id)).status_code)
            finally:
                connection.close()

        threads = [threading.Thread(target=deliver, args=(f"agent-{n}",)) for n in (1, 2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)

        assert statuses == [200, 200]
        assert WorkItemSession.objects.count() == 2
        assert WorkItemAutoStateChange.objects.count() == 1
        assert Issue.objects.get(pk=issue.pk).state_id == board.in_progress.id
        assert User.objects.filter(bot_type=BotTypeEnum.AUTOMATION).count() == 1


@pytest.mark.django_db(transaction=True)
class TestConcurrentDispatch:
    def test_two_dispatchers_send_each_effect_once(self, extension, board, create_user, mocker):
        issue = make_issue(board)
        change = WorkItemAutoStateChange.objects.create(
            project=board.project,
            issue=issue,
            reason="session_started",
            to_state=board.in_progress,
            to_state_name="In Progress",
            actor=create_user,
            current_instance="{}",
        )
        started = threading.Barrier(2)
        activity = mocker.patch("plane.extensions.auto_state.issue_activity.delay")
        webhook = mocker.patch("plane.extensions.auto_state.model_activity.delay")

        def dispatch():
            try:
                started.wait(10)
                auto_state.dispatch_activity(change.id)
            finally:
                connection.close()

        threads = [threading.Thread(target=dispatch) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)

        assert activity.call_count == 1 and webhook.call_count == 1
        change.refresh_from_db()
        assert change.activity_dispatched_at is not None and change.webhook_dispatched_at is not None
