# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""
Workspace join requests: a signed-in user asks to join a workspace, and only the
admins of that workspace may list, approve or reject the request.
"""

import threading
import time

import pytest
from django.db import IntegrityError, connections, transaction
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from plane.db.models import (
    Notification,
    Profile,
    Workspace,
    WorkspaceJoinRequest,
    WorkspaceMember,
    WorkspaceMemberInvite,
)
from plane.tests.factories import UserFactory
from plane.utils.workspace_member import lock_workspace_membership

DISCOVER_URL = "/api/users/me/workspaces/discover/"


def _request_url(slug):
    return f"/api/users/me/workspaces/{slug}/join-requests/"


def _list_url(slug):
    return f"/api/workspaces/{slug}/join-requests/"


def _approve_url(slug, pk):
    return f"/api/workspaces/{slug}/join-requests/{pk}/approve/"


def _reject_url(slug, pk):
    return f"/api/workspaces/{slug}/join-requests/{pk}/reject/"


def _client(user):
    client = APIClient()
    client.force_authenticate(user=user)
    return client


def _member(workspace, role, **user_kwargs):
    user = UserFactory(**user_kwargs)
    WorkspaceMember.objects.create(workspace=workspace, member=user, role=role, is_active=True)
    return user


@pytest.fixture
def requester():
    return UserFactory(first_name="Reese", last_name="Quester")


@pytest.fixture
def pending_request(workspace, requester):
    return WorkspaceJoinRequest.objects.create(workspace=workspace, user=requester, message="let me in")


@pytest.mark.contract
@pytest.mark.django_db
class TestDiscover:
    def test_state_per_workspace(self, workspace, requester):
        joined = Workspace.objects.create(name="Joined", slug="joined-ws", owner=workspace.owner)
        WorkspaceMember.objects.create(workspace=joined, member=requester, role=15)
        pending = Workspace.objects.create(name="Pending", slug="pending-ws", owner=workspace.owner)
        WorkspaceJoinRequest.objects.create(workspace=pending, user=requester)
        rejected = Workspace.objects.create(name="Rejected", slug="rejected-ws", owner=workspace.owner)
        WorkspaceJoinRequest.objects.create(
            workspace=rejected, user=requester, status=WorkspaceJoinRequest.Status.REJECTED
        )

        response = _client(requester).get(DISCOVER_URL)

        assert response.status_code == status.HTTP_200_OK
        states = {row["slug"]: row["state"] for row in response.data}
        assert states == {
            workspace.slug: "none",
            "joined-ws": "joined",
            "pending-ws": "pending",
            "rejected-ws": "rejected",
        }

    def test_rows_carry_only_public_fields_and_member_count(self, workspace, requester):
        response = _client(requester).get(DISCOVER_URL)

        assert response.status_code == status.HTTP_200_OK
        assert set(response.data[0]) == {"id", "slug", "name", "logo_url", "total_members", "state"}
        assert response.data[0]["total_members"] == 1

    def test_latest_request_decides_the_state(self, workspace, requester):
        WorkspaceJoinRequest.objects.create(
            workspace=workspace, user=requester, status=WorkspaceJoinRequest.Status.REJECTED
        )
        WorkspaceJoinRequest.objects.create(workspace=workspace, user=requester)

        response = _client(requester).get(DISCOVER_URL)

        assert response.data[0]["state"] == "pending"

    def test_anonymous_user_is_refused(self, workspace):
        response = APIClient().get(DISCOVER_URL)

        assert response.status_code in (status.HTTP_401_UNAUTHORIZED, status.HTTP_403_FORBIDDEN)


@pytest.mark.contract
@pytest.mark.django_db
class TestCreate:
    def test_creates_pending_request_and_notifies_admins_only(self, workspace, requester):
        second_admin = _member(workspace, 20)
        member = _member(workspace, 15)
        guest = _member(workspace, 5)
        removed_admin = _member(workspace, 20)
        WorkspaceMember.objects.filter(member=removed_admin).update(is_active=False)

        response = _client(requester).post(_request_url(workspace.slug), {"message": "hello"}, format="json")

        assert response.status_code == status.HTTP_201_CREATED
        join_request = WorkspaceJoinRequest.objects.get(workspace=workspace, user=requester)
        assert join_request.status == "pending"
        assert join_request.message == "hello"

        notifications = Notification.objects.filter(entity_name="workspace_join_request")
        assert {n.receiver_id for n in notifications} == {workspace.owner.id, second_admin.id}
        assert not notifications.filter(receiver__in=[member, guest, removed_admin]).exists()
        notification = notifications.get(receiver=second_admin)
        assert notification.project is None
        assert notification.entity_identifier == join_request.id
        assert notification.triggered_by_id == requester.id
        assert notification.sender == "workspace_join_request"
        assert notification.data["join_request"] == {
            "id": str(join_request.id),
            "message": "hello",
            "workspace_slug": workspace.slug,
        }
        assert workspace.name in notification.title

    def test_message_is_optional(self, workspace, requester):
        response = _client(requester).post(_request_url(workspace.slug), {}, format="json")

        assert response.status_code == status.HTTP_201_CREATED
        assert WorkspaceJoinRequest.objects.get(user=requester).message == ""

    def test_member_cannot_request(self, workspace):
        member = _member(workspace, 15)

        response = _client(member).post(_request_url(workspace.slug), {}, format="json")

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert not WorkspaceJoinRequest.objects.exists()

    def test_second_pending_request_is_refused(self, workspace, requester, pending_request):
        response = _client(requester).post(_request_url(workspace.slug), {}, format="json")

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert WorkspaceJoinRequest.objects.filter(user=requester).count() == 1

    def test_request_after_rejection_creates_a_new_row(self, workspace, requester, pending_request):
        WorkspaceJoinRequest.objects.filter(pk=pending_request.pk).update(status="rejected")

        response = _client(requester).post(_request_url(workspace.slug), {"message": "again"}, format="json")

        assert response.status_code == status.HTTP_201_CREATED
        assert WorkspaceJoinRequest.objects.filter(user=requester).count() == 2

    def test_unknown_workspace_is_404(self, requester):
        response = _client(requester).post(_request_url("no-such-workspace"), {}, format="json")

        assert response.status_code == status.HTTP_404_NOT_FOUND

    @pytest.mark.parametrize("body", [["message"], "text", 5])
    def test_non_object_body_is_refused(self, workspace, requester, body):
        response = _client(requester).post(_request_url(workspace.slug), body, format="json")

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert not WorkspaceJoinRequest.objects.exists()

    @pytest.mark.parametrize("message", ["x" * 1001, 123, ["a"]])
    def test_invalid_message_is_refused(self, workspace, requester, message):
        response = _client(requester).post(_request_url(workspace.slug), {"message": message}, format="json")

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert not WorkspaceJoinRequest.objects.exists()


@pytest.mark.contract
@pytest.mark.django_db
class TestAdminList:
    def test_admin_sees_pending_requests_with_requester_details(self, session_client, workspace, pending_request):
        WorkspaceJoinRequest.objects.create(
            workspace=workspace, user=UserFactory(), status=WorkspaceJoinRequest.Status.REJECTED
        )

        response = session_client.get(_list_url(workspace.slug))

        assert response.status_code == status.HTTP_200_OK
        assert len(response.data) == 1
        row = response.data[0]
        assert row["id"] == pending_request.id
        assert row["message"] == "let me in"
        assert set(row["user"]) == {"id", "display_name", "first_name", "last_name", "email", "avatar_url"}
        assert row["user"]["email"] == pending_request.user.email

    @pytest.mark.parametrize("role", [15, 5])
    def test_member_and_guest_are_refused(self, workspace, pending_request, role):
        user = _member(workspace, role)

        response = _client(user).get(_list_url(workspace.slug))

        assert response.status_code == status.HTTP_403_FORBIDDEN

    def test_non_member_is_refused(self, workspace, pending_request, requester):
        response = _client(requester).get(_list_url(workspace.slug))

        assert response.status_code == status.HTTP_403_FORBIDDEN


@pytest.mark.contract
@pytest.mark.django_db
class TestApprove:
    def test_approve_creates_member_with_default_role(self, session_client, workspace, requester, pending_request):
        response = session_client.post(_approve_url(workspace.slug, pending_request.id), {}, format="json")

        assert response.status_code == status.HTTP_200_OK
        member = WorkspaceMember.objects.get(workspace=workspace, member=requester)
        assert member.role == 15 and member.is_active
        pending_request.refresh_from_db()
        assert pending_request.status == "approved"
        assert pending_request.responded_by_id == workspace.owner.id
        assert pending_request.responded_at is not None

    def test_approve_with_guest_role(self, session_client, workspace, requester, pending_request):
        response = session_client.post(_approve_url(workspace.slug, pending_request.id), {"role": 5}, format="json")

        assert response.status_code == status.HTTP_200_OK
        assert WorkspaceMember.objects.get(workspace=workspace, member=requester).role == 5

    @pytest.mark.parametrize("role", [10, "15", True, None, 0])
    def test_invalid_role_is_refused(self, session_client, workspace, requester, pending_request, role):
        response = session_client.post(_approve_url(workspace.slug, pending_request.id), {"role": role}, format="json")

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert not WorkspaceMember.objects.filter(workspace=workspace, member=requester).exists()
        pending_request.refresh_from_db()
        assert pending_request.status == "pending"

    @pytest.mark.parametrize("body", [[{"role": 5}], "5"])
    def test_non_object_body_is_refused(self, session_client, workspace, requester, pending_request, body):
        response = session_client.post(_approve_url(workspace.slug, pending_request.id), body, format="json")

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        pending_request.refresh_from_db()
        assert pending_request.status == "pending"

    def test_approve_reactivates_a_member_removed_through_the_members_api(
        self, session_client, workspace, requester, pending_request
    ):
        removed = WorkspaceMember.objects.create(workspace=workspace, member=requester, role=20)
        response = session_client.delete(f"/api/workspaces/{workspace.slug}/members/{removed.id}/")
        assert response.status_code == status.HTTP_204_NO_CONTENT
        removed.refresh_from_db()
        assert removed.is_active is False

        response = session_client.post(_approve_url(workspace.slug, pending_request.id), {"role": 5}, format="json")

        assert response.status_code == status.HTTP_200_OK
        rows = WorkspaceMember.objects.filter(workspace=workspace, member=requester)
        assert rows.count() == 1
        reactivated = rows.get()
        assert reactivated.id == removed.id
        assert reactivated.is_active is True
        assert reactivated.role == 5

    def test_existing_active_member_keeps_role(self, session_client, workspace, requester, pending_request):
        WorkspaceMember.objects.create(workspace=workspace, member=requester, role=20, is_active=True)

        response = session_client.post(_approve_url(workspace.slug, pending_request.id), {"role": 5}, format="json")

        assert response.status_code == status.HTTP_200_OK
        assert WorkspaceMember.objects.get(workspace=workspace, member=requester).role == 20
        pending_request.refresh_from_db()
        assert pending_request.status == "approved"

    def test_sets_last_workspace_only_when_empty(self, session_client, workspace, requester, pending_request):
        Profile.objects.create(user=requester)
        other = Workspace.objects.create(name="Other", slug="other-ws", owner=workspace.owner)
        other_request = WorkspaceJoinRequest.objects.create(workspace=other, user=requester)
        WorkspaceMember.objects.create(workspace=other, member=workspace.owner, role=20)

        session_client.post(_approve_url(workspace.slug, pending_request.id), {}, format="json")
        assert Profile.objects.get(user=requester).last_workspace_id == workspace.id

        session_client.post(_approve_url(other.slug, other_request.id), {}, format="json")
        assert Profile.objects.get(user=requester).last_workspace_id == workspace.id

    def test_marks_every_admin_notification_read(self, session_client, workspace, requester):
        second_admin = _member(workspace, 20)
        _client(requester).post(_request_url(workspace.slug), {"message": "hi"}, format="json")
        join_request = WorkspaceJoinRequest.objects.get(user=requester)
        assert Notification.objects.filter(entity_name="workspace_join_request", read_at__isnull=True).count() == 2

        session_client.post(_approve_url(workspace.slug, join_request.id), {}, format="json")

        assert not Notification.objects.filter(entity_name="workspace_join_request", read_at__isnull=True).exists()
        assert Notification.objects.filter(receiver=second_admin, read_at__isnull=False).count() == 1

    @pytest.mark.parametrize("role", [15, 5])
    def test_member_and_guest_are_refused(self, workspace, requester, pending_request, role):
        user = _member(workspace, role)

        response = _client(user).post(_approve_url(workspace.slug, pending_request.id), {}, format="json")

        assert response.status_code == status.HTTP_403_FORBIDDEN
        assert not WorkspaceMember.objects.filter(workspace=workspace, member=requester).exists()
        pending_request.refresh_from_db()
        assert pending_request.status == "pending"

    def test_answered_request_cannot_be_approved_again(self, session_client, workspace, pending_request):
        session_client.post(_reject_url(workspace.slug, pending_request.id), format="json")

        response = session_client.post(_approve_url(workspace.slug, pending_request.id), {}, format="json")

        assert response.status_code == status.HTTP_400_BAD_REQUEST


@pytest.mark.contract
@pytest.mark.django_db
class TestReject:
    def test_reject_marks_request_and_leaves_user_outside(self, session_client, workspace, requester, pending_request):
        response = session_client.post(_reject_url(workspace.slug, pending_request.id), format="json")

        assert response.status_code == status.HTTP_200_OK
        pending_request.refresh_from_db()
        assert pending_request.status == "rejected"
        assert pending_request.responded_by_id == workspace.owner.id
        assert pending_request.responded_at is not None
        assert not WorkspaceMember.objects.filter(workspace=workspace, member=requester).exists()

    def test_reject_marks_admin_notifications_read(self, session_client, workspace, requester):
        _client(requester).post(_request_url(workspace.slug), {}, format="json")
        join_request = WorkspaceJoinRequest.objects.get(user=requester)

        session_client.post(_reject_url(workspace.slug, join_request.id), format="json")

        assert not Notification.objects.filter(entity_name="workspace_join_request", read_at__isnull=True).exists()

    @pytest.mark.parametrize("role", [15, 5])
    def test_member_and_guest_are_refused(self, workspace, pending_request, role):
        user = _member(workspace, role)

        response = _client(user).post(_reject_url(workspace.slug, pending_request.id), format="json")

        assert response.status_code == status.HTTP_403_FORBIDDEN
        pending_request.refresh_from_db()
        assert pending_request.status == "pending"

    def test_answered_request_cannot_be_rejected_again(self, session_client, workspace, pending_request):
        session_client.post(_approve_url(workspace.slug, pending_request.id), {}, format="json")

        response = session_client.post(_reject_url(workspace.slug, pending_request.id), format="json")

        assert response.status_code == status.HTTP_400_BAD_REQUEST


@pytest.mark.contract
@pytest.mark.django_db
class TestWorkspaceScope:
    def test_admin_of_another_workspace_cannot_touch_the_request(self, workspace, requester, pending_request):
        other_owner = UserFactory()
        other = Workspace.objects.create(name="Other", slug="other-ws", owner=other_owner)
        WorkspaceMember.objects.create(workspace=other, member=other_owner, role=20)
        other_admin = _client(other_owner)

        assert other_admin.get(_list_url(other.slug)).data == []
        approve = other_admin.post(_approve_url(other.slug, pending_request.id), {}, format="json")
        reject = other_admin.post(_reject_url(other.slug, pending_request.id), format="json")

        assert approve.status_code == status.HTTP_404_NOT_FOUND
        assert reject.status_code == status.HTTP_404_NOT_FOUND
        pending_request.refresh_from_db()
        assert pending_request.status == "pending"
        assert pending_request.responded_by is None
        assert not WorkspaceMember.objects.filter(workspace=workspace, member=requester).exists()
        assert not WorkspaceMember.objects.filter(workspace=other, member=requester).exists()


@pytest.mark.contract
@pytest.mark.django_db
class TestInbox:
    def test_inbox_lists_join_request_and_unread_count_includes_it(self, session_client, workspace, requester):
        _client(requester).post(_request_url(workspace.slug), {"message": "hi"}, format="json")

        listing = session_client.get(f"/api/workspaces/{workspace.slug}/users/notifications/")
        unread = session_client.get(f"/api/workspaces/{workspace.slug}/users/notifications/unread/")

        assert listing.status_code == status.HTTP_200_OK
        assert [row["entity_name"] for row in listing.data] == ["workspace_join_request"]
        assert listing.data[0]["project"] is None
        assert listing.data[0]["data"]["join_request"]["message"] == "hi"
        assert unread.data["total_unread_notifications_count"] == 1

    def test_paginated_inbox_request_of_the_web_app_includes_join_request(self, session_client, workspace, requester):
        _client(requester).post(_request_url(workspace.slug), {"message": "hi"}, format="json")

        # the query the Inbox sends: its page size with the first cursor, and no type filter
        response = session_client.get(
            f"/api/workspaces/{workspace.slug}/users/notifications/",
            {"snoozed": "false", "archived": "false", "per_page": 300, "cursor": "300:0:0"},
        )

        assert response.status_code == status.HTTP_200_OK
        assert [row["entity_name"] for row in response.data["results"]] == ["workspace_join_request"]
        assert response.data["results"][0]["project"] is None

    @pytest.mark.parametrize("query", ["type=assigned", "type=created", "type=subscribed", "mentioned=true"])
    def test_issue_only_filters_do_not_crash_on_join_requests(self, session_client, workspace, requester, query):
        _client(requester).post(_request_url(workspace.slug), {}, format="json")

        response = session_client.get(f"/api/workspaces/{workspace.slug}/users/notifications/?{query}")

        assert response.status_code == status.HTTP_200_OK
        assert response.data == []


@pytest.mark.contract
@pytest.mark.django_db(transaction=True)
def test_concurrent_approve_and_reject_decide_exactly_once(workspace, requester):
    join_request = WorkspaceJoinRequest.objects.create(workspace=workspace, user=requester)
    admin = workspace.owner
    results = {}
    barrier = threading.Barrier(2)

    def decide(name, url, body):
        try:
            barrier.wait(timeout=10)
            results[name] = _client(admin).post(url, body, format="json").status_code
        finally:
            connections.close_all()

    threads = [
        threading.Thread(target=decide, args=("approve", _approve_url(workspace.slug, join_request.id), {})),
        threading.Thread(target=decide, args=("reject", _reject_url(workspace.slug, join_request.id), None)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert sorted(results.values()) == [status.HTTP_200_OK, status.HTTP_400_BAD_REQUEST]
    join_request.refresh_from_db()
    is_member = WorkspaceMember.objects.filter(workspace=workspace, member=requester, is_active=True).exists()
    assert (join_request.status == "approved") == is_member


@pytest.mark.contract
@pytest.mark.django_db(transaction=True)
def test_member_committed_by_a_racing_invitation_keeps_role(workspace, requester, monkeypatch):
    join_request = WorkspaceJoinRequest.objects.create(workspace=workspace, user=requester)

    def racing_create(target_workspace, user, role):
        # another connection commits the membership first, as an accepted invitation would
        def commit_member():
            try:
                WorkspaceMember.objects.create(workspace=target_workspace, member=user, role=20, is_active=True)
            finally:
                connections.close_all()

        thread = threading.Thread(target=commit_member)
        thread.start()
        thread.join(timeout=30)
        raise IntegrityError("duplicate workspace member")

    monkeypatch.setattr("plane.app.views.workspace.join_request._create_workspace_member", racing_create)

    response = _client(workspace.owner).post(_approve_url(workspace.slug, join_request.id), {"role": 5}, format="json")

    assert response.status_code == status.HTTP_200_OK
    assert WorkspaceMember.objects.get(workspace=workspace, member=requester).role == 20
    join_request.refresh_from_db()
    assert join_request.status == "approved"


@pytest.mark.contract
@pytest.mark.django_db(transaction=True)
def test_invitation_that_reactivates_the_member_during_approval_keeps_role(workspace, requester):
    WorkspaceMember.objects.create(workspace=workspace, member=requester, role=15, is_active=False)
    join_request = WorkspaceJoinRequest.objects.create(workspace=workspace, user=requester)
    locked = threading.Event()

    def accept_invitation():
        # an accepted invitation reactivates the row with its own role and commits after approval has started
        try:
            with transaction.atomic():
                member = WorkspaceMember.objects.select_for_update().get(workspace=workspace, member=requester)
                locked.set()
                time.sleep(1)
                member.is_active = True
                member.role = 20
                member.save()
        finally:
            connections.close_all()

    thread = threading.Thread(target=accept_invitation)
    thread.start()
    assert locked.wait(timeout=10)

    response = _client(workspace.owner).post(_approve_url(workspace.slug, join_request.id), {"role": 5}, format="json")
    thread.join(timeout=30)

    assert response.status_code == status.HTTP_200_OK
    assert WorkspaceMember.objects.get(workspace=workspace, member=requester).role == 20


@pytest.mark.contract
@pytest.mark.django_db(transaction=True)
def test_request_sent_while_an_approval_commits_is_refused(workspace, requester):
    join_request = WorkspaceJoinRequest.objects.create(workspace=workspace, user=requester)
    locked = threading.Event()

    def approve():
        # the approval holds the pending request while it makes the user a member
        try:
            with transaction.atomic():
                WorkspaceJoinRequest.objects.select_for_update().get(pk=join_request.pk)
                locked.set()
                time.sleep(1)
                WorkspaceMember.objects.create(workspace=workspace, member=requester, role=15)
                WorkspaceJoinRequest.objects.filter(pk=join_request.pk).update(status="approved")
        finally:
            connections.close_all()

    thread = threading.Thread(target=approve)
    thread.start()
    assert locked.wait(timeout=10)

    response = _client(requester).post(_request_url(workspace.slug), {}, format="json")
    thread.join(timeout=30)

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert not WorkspaceJoinRequest.objects.filter(status="pending").exists()


def _hold_membership_lock_and_commit_member(workspace, user, role, locked):
    # an approval or accepted invitation that holds the membership lock while it creates the member row
    try:
        with transaction.atomic():
            lock_workspace_membership(workspace.id, user.id)
            locked.set()
            time.sleep(1)
            WorkspaceMember.objects.create(workspace=workspace, member=user, role=role)
    finally:
        connections.close_all()


@pytest.mark.contract
@pytest.mark.django_db(transaction=True)
def test_request_sent_while_a_membership_without_pending_row_commits_is_refused(workspace, requester):
    # no pending request row is visible to lock: only the membership lock makes the submission wait
    locked = threading.Event()
    thread = threading.Thread(target=_hold_membership_lock_and_commit_member, args=(workspace, requester, 15, locked))
    thread.start()
    assert locked.wait(timeout=10)

    response = _client(requester).post(_request_url(workspace.slug), {}, format="json")
    thread.join(timeout=30)

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert not WorkspaceJoinRequest.objects.filter(user=requester).exists()
    assert not Notification.objects.filter(entity_name="workspace_join_request").exists()


@pytest.mark.contract
@pytest.mark.django_db(transaction=True)
def test_invitation_accepted_while_an_approval_creates_the_member_succeeds(workspace, requester):
    invite = WorkspaceMemberInvite.objects.create(workspace=workspace, email=requester.email, token="t", role=20)
    locked = threading.Event()
    thread = threading.Thread(target=_hold_membership_lock_and_commit_member, args=(workspace, requester, 5, locked))
    thread.start()
    assert locked.wait(timeout=10)

    response = _client(requester).post(
        f"/api/workspaces/{workspace.slug}/invitations/{invite.id}/join/",
        {"token": "t", "accepted": True},
        format="json",
    )
    thread.join(timeout=30)

    assert response.status_code == status.HTTP_200_OK
    assert WorkspaceMember.objects.filter(workspace=workspace, member=requester).count() == 1
    assert WorkspaceMember.objects.get(workspace=workspace, member=requester).is_active
    assert not WorkspaceMemberInvite.objects.filter(pk=invite.pk).exists()


@pytest.mark.contract
@pytest.mark.django_db
def test_failed_invitation_acceptance_leaves_the_invitation_retryable(workspace, requester, monkeypatch):
    invite = WorkspaceMemberInvite.objects.create(workspace=workspace, email=requester.email, token="t", role=15)

    def failing_activate(*args, **kwargs):
        raise IntegrityError("duplicate workspace member")

    monkeypatch.setattr("plane.app.views.workspace.invite.activate_workspace_member", failing_activate)
    client = _client(requester)
    client.raise_request_exception = False
    url = f"/api/workspaces/{workspace.slug}/invitations/{invite.id}/join/"
    client.post(url, {"token": "t", "accepted": True}, format="json")

    invite.refresh_from_db()
    assert invite.responded_at is None

    monkeypatch.undo()
    response = client.post(url, {"token": "t", "accepted": True}, format="json")
    assert response.status_code == status.HTTP_200_OK
    assert WorkspaceMember.objects.filter(workspace=workspace, member=requester, is_active=True).exists()


@pytest.mark.contract
@pytest.mark.django_db(transaction=True)
def test_decline_racing_an_acceptance_does_not_restore_the_invitation(workspace, requester):
    invite = WorkspaceMemberInvite.objects.create(workspace=workspace, email=requester.email, token="t", role=15)
    locked = threading.Event()

    def accept():
        # an acceptance holds the invitation row and consumes it after the decline has read it as pending
        try:
            with transaction.atomic():
                row = WorkspaceMemberInvite.objects.select_for_update().get(pk=invite.pk)
                locked.set()
                time.sleep(1)
                row.accepted = True
                row.responded_at = row.deleted_at = timezone.now()
                row.save()
        finally:
            connections.close_all()

    thread = threading.Thread(target=accept)
    thread.start()
    assert locked.wait(timeout=10)

    response = _client(requester).post(
        f"/api/workspaces/{workspace.slug}/invitations/{invite.id}/join/",
        {"token": "t", "accepted": False},
        format="json",
    )
    thread.join(timeout=30)

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    row = WorkspaceMemberInvite.all_objects.get(pk=invite.pk)
    assert row.deleted_at is not None
    assert row.accepted is True


@pytest.mark.contract
@pytest.mark.django_db
def test_invitation_cleanup_task_is_queued_only_after_acceptance_commits(
    workspace, requester, monkeypatch, django_capture_on_commit_callbacks
):
    invite = WorkspaceMemberInvite.objects.create(workspace=workspace, email=requester.email, token="t", role=15)
    queued = []
    monkeypatch.setattr(
        "plane.app.views.workspace.invite.soft_delete_related_objects.delay", lambda *args: queued.append(args)
    )

    with django_capture_on_commit_callbacks(execute=False) as callbacks:
        response = _client(requester).post(
            f"/api/workspaces/{workspace.slug}/invitations/{invite.id}/join/",
            {"token": "t", "accepted": True},
            format="json",
        )

    assert response.status_code == status.HTTP_200_OK
    row = WorkspaceMemberInvite.all_objects.get(pk=invite.pk)
    assert row.deleted_at is not None and row.accepted is True
    assert queued == []
    for callback in callbacks:
        callback()
    assert queued == [("db", "workspacememberinvite", invite.pk)]
