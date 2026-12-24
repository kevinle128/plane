# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""A file deleted 7 days ago loses its stored object and its row; before that, a restore works."""

import importlib
import logging
import threading
from contextlib import contextmanager
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

import pytest
from botocore.exceptions import EndpointConnectionError
from django.apps import apps
from django.db import DatabaseError, connection, connections
from django.db.models.query import QuerySet
from django.utils import timezone
from rest_framework.test import APIClient

from plane.authentication.adapter.base import Adapter
from plane.bgtasks.deletion_task import hard_delete, soft_delete_related_objects
from plane.bgtasks.file_asset_task import (
    PURGE_LOCK_NAME,
    delete_expired_file_assets,
    delete_unuploaded_file_asset,
)
from plane.celery import app as celery_app
from plane.db.models import (
    DeployBoard,
    DraftIssue,
    FileAsset,
    Issue,
    IssueComment,
    Page,
    Project,
    ProjectMember,
    User,
    Workspace,
)
from plane.settings.storage import S3Storage

PREFIX = "plane/"

STORE_ENV = {
    "AWS_ACCESS_KEY_ID": "test-key",
    "AWS_SECRET_ACCESS_KEY": "test-secret",
    "AWS_S3_BUCKET_NAME": "test-bucket",
    "AWS_S3_ENDPOINT_URL": "http://store.example",
    "AWS_REGION": "us-east-1",
    "USE_MINIO": "0",
    "AWS_S3_KEY_PREFIX": PREFIX,
}


class FakeStore:
    """Stands in for a boto3 S3 client: records each delete call and reports the keys that fail."""

    def __init__(self):
        self.calls = []
        self.failing = set()
        self.fail_all = False
        self.silent = set()
        self.unreachable = False

    @property
    def sent(self):
        return [key for call in self.calls for key in call]

    def delete_objects(self, Bucket, Delete):
        keys = [item["Key"] for item in Delete["Objects"]]
        self.calls.append(keys)
        if self.unreachable:
            raise EndpointConnectionError(endpoint_url="http://store.example")
        failed = [key for key in keys if self.fail_all or key in self.failing]
        return {
            "Deleted": [{"Key": key} for key in keys if key not in failed and key not in self.silent],
            "Errors": [{"Key": key, "Code": "InternalError", "Message": "no"} for key in failed],
        }


@pytest.fixture
def store(monkeypatch):
    fake = FakeStore()
    for name, value in STORE_ENV.items():
        monkeypatch.setenv(name, value)
    with patch("plane.settings.storage.boto3") as boto3:
        boto3.client.return_value = fake
        yield fake


@pytest.fixture
def project(db, workspace, create_user):
    project = Project.objects.create(name="Files", identifier="FIL", workspace=workspace)
    ProjectMember.objects.create(project=project, member=create_user, role=20)
    return project


@pytest.fixture
def issue(project):
    return Issue.objects.create(name="Task", project=project)


def ago(days):
    return timezone.now() - timedelta(days=days)


def make_asset(workspace, *, deleted=None, key=None, created_by=None, **fields):
    asset = FileAsset(asset=key or f"{workspace.id}/{uuid4().hex}-a.png", workspace=workspace, size=1, **fields)
    asset.save(created_by_id=created_by.id if created_by else None)
    if deleted is not None:
        FileAsset.all_objects.filter(pk=asset.pk).update(deleted_at=ago(deleted), is_deleted=True)
    return asset


def mark_deleted(instance, days):
    type(instance).all_objects.filter(pk=instance.pk).update(deleted_at=ago(days))


def exists(instance):
    return type(instance).all_objects.filter(pk=instance.pk).exists()


def stored(asset):
    return f"{PREFIX}{asset.asset.name}"


def state(asset):
    return FileAsset.all_objects.filter(pk=asset.pk).values("is_deleted", "deleted_at").get()


@pytest.mark.unit
@pytest.mark.django_db
class TestPurge:
    def test_row_and_object_go_after_seven_days(self, store, workspace):
        old = make_asset(workspace, deleted=8)
        recent = make_asset(workspace, deleted=6)
        live = make_asset(workspace)

        delete_expired_file_assets()

        assert store.sent == [stored(old)]
        assert not exists(old)
        assert exists(recent)
        assert exists(live)

    @pytest.mark.parametrize("parent", ["issue", "comment", "draft_issue", "project", "page", "workspace"])
    @pytest.mark.parametrize("days, purged", [(8, True), (6, False)])
    def test_files_of_a_deleted_parent(self, store, workspace, project, issue, create_user, parent, days, purged):
        parents = {
            "issue": lambda: issue,
            "comment": lambda: IssueComment.objects.create(issue=issue, project=project),
            "draft_issue": lambda: DraftIssue.objects.create(name="Draft", workspace=workspace, project=project),
            "project": lambda: project,
            "page": lambda: Page.objects.create(name="Page", workspace=workspace, owned_by=create_user),
            "workspace": lambda: workspace,
        }
        target = parents[parent]()
        asset = make_asset(workspace) if parent == "workspace" else make_asset(workspace, **{parent: target})
        mark_deleted(target, days)

        delete_expired_file_assets()

        assert exists(asset) is not purged
        assert store.sent == ([stored(asset)] if purged else [])

    @pytest.mark.parametrize("days, purged", [(8, True), (6, False)])
    def test_comment_image_under_a_bulk_deleted_issue(self, store, workspace, project, issue, days, purged):
        comment = IssueComment.objects.create(issue=issue, project=project)
        asset = make_asset(workspace, project=project, comment=comment)
        # A queryset soft delete, as the bulk delete endpoint does: the comment keeps no deleted_at.
        Issue.objects.filter(pk=issue.pk).delete()
        mark_deleted(issue, days)

        delete_expired_file_assets()

        assert IssueComment.all_objects.get(pk=comment.pk).deleted_at is None
        assert exists(asset) is not purged

    def test_key_shared_with_a_live_row_keeps_the_object(self, store, workspace):
        key = f"{workspace.id}/shared.png"
        expired = make_asset(workspace, key=key, deleted=8)
        live = make_asset(workspace, key=key)

        delete_expired_file_assets()

        assert store.sent == []
        assert not exists(expired)
        assert exists(live)

    def test_key_shared_with_a_recently_deleted_row_keeps_the_object(self, store, workspace):
        key = f"{workspace.id}/shared.png"
        expired = make_asset(workspace, key=key, deleted=8)
        recent = make_asset(workspace, key=key, deleted=6)

        delete_expired_file_assets()

        assert store.sent == []
        assert not exists(expired)
        assert exists(recent)

    def test_key_shared_by_two_expired_rows_is_deleted_once(self, store, workspace):
        key = f"{workspace.id}/shared.png"
        first = make_asset(workspace, key=key, deleted=8)
        second = make_asset(workspace, key=key, deleted=9)

        delete_expired_file_assets()

        assert store.sent == [f"{PREFIX}{key}"]
        assert not exists(first)
        assert not exists(second)

    def test_row_without_a_file_goes_without_a_store_call(self, store, workspace):
        asset = make_asset(workspace, deleted=8)
        FileAsset.all_objects.filter(pk=asset.pk).update(asset="")

        delete_expired_file_assets()

        assert store.calls == []
        assert not exists(asset)

    def test_key_reported_in_errors_keeps_its_row_until_the_next_run(self, store, workspace):
        bad = make_asset(workspace, deleted=8)
        good = [make_asset(workspace, deleted=8) for _ in range(2)]
        store.failing = {stored(bad)}

        delete_expired_file_assets()

        assert exists(bad)
        assert not any(exists(asset) for asset in good)

        store.failing = set()
        delete_expired_file_assets()

        assert not exists(bad)

    def test_key_the_store_does_not_report_as_deleted_keeps_its_row(self, store, workspace):
        unreported = make_asset(workspace, deleted=8)
        store.silent = {stored(unreported)}

        delete_expired_file_assets()

        assert exists(unreported)

    def test_unreachable_store_keeps_every_row(self, store, workspace):
        asset = make_asset(workspace, deleted=8)
        store.unreachable = True

        delete_expired_file_assets()

        assert exists(asset)

    def test_a_failed_key_ends_the_run(self, store, workspace):
        assets = [make_asset(workspace, deleted=8) for _ in range(150)]
        store.fail_all = True

        delete_expired_file_assets()

        assert len(store.calls) == 1
        assert FileAsset.all_objects.filter(pk__in=[asset.pk for asset in assets]).count() == 150

    def test_more_than_one_batch(self, store, workspace):
        assets = [make_asset(workspace, deleted=8) for _ in range(205)]

        delete_expired_file_assets()

        assert [len(call) for call in store.calls] == [100, 100, 5]
        assert sorted(store.sent) == sorted(stored(asset) for asset in assets)
        assert not FileAsset.all_objects.filter(pk__in=[asset.pk for asset in assets]).exists()

    def test_key_outside_the_prefix_is_refused_and_its_row_kept(self, store, workspace):
        bad = make_asset(workspace, deleted=8)
        good = make_asset(workspace, deleted=8)
        object_key = S3Storage.object_key

        # A storage layer that drops the prefix must not reach the shared bucket.
        def broken(self, name):
            return name if name == bad.asset.name else object_key(self, name)

        with patch.object(S3Storage, "object_key", broken):
            delete_expired_file_assets()

        assert store.sent == [stored(good)]
        assert exists(bad)
        assert not exists(good)

    def test_nothing_is_deleted_without_a_prefix(self, store, workspace, monkeypatch):
        monkeypatch.setenv("AWS_S3_KEY_PREFIX", "")
        asset = make_asset(workspace, deleted=8)

        delete_expired_file_assets()

        assert store.calls == []
        assert exists(asset)

    def test_database_error_after_the_object_delete(self, store, workspace, create_user):
        asset = make_asset(workspace, deleted=8, created_by=create_user)

        with patch.object(QuerySet, "delete", side_effect=DatabaseError("gone")):
            with pytest.raises(DatabaseError):
                delete_expired_file_assets()

        assert store.sent == [stored(asset)]
        assert exists(asset)
        client = APIClient()
        client.force_authenticate(user=create_user)
        response = client.post(f"/api/assets/v2/workspaces/{workspace.slug}/restore/{asset.id}/")
        assert response.status_code == 404

        delete_expired_file_assets()

        assert not exists(asset)

    def test_counts_are_logged_and_keys_are_not(self, store, workspace, caplog):
        key = f"{workspace.id}/shared.png"
        make_asset(workspace, key=key, deleted=8)
        make_asset(workspace, key=key)
        failed = make_asset(workspace, deleted=8)
        make_asset(workspace, deleted=8)
        store.failing = {stored(failed)}
        with worker_log(caplog):
            delete_expired_file_assets()

        messages = [record.getMessage() for record in caplog.records if record.levelno >= logging.INFO]
        assert any("rows=2 objects=1 kept=1 failed=1 refused=0" in message for message in messages)
        assert not any(str(workspace.id) in message for message in messages)

    def test_unuploaded_row_goes_seven_days_after_its_soft_delete(self, store, workspace):
        asset = make_asset(workspace, is_uploaded=False)
        FileAsset.all_objects.filter(pk=asset.pk).update(created_at=ago(8))

        delete_unuploaded_file_asset()
        delete_expired_file_assets()

        assert FileAsset.all_objects.get(pk=asset.pk).deleted_at is not None

        with patch("django.utils.timezone.now", return_value=timezone.now() + timedelta(days=8)):
            delete_expired_file_assets()

        assert not exists(asset)
        assert store.sent == [stored(asset)]

    def test_task_runs_daily_at_its_own_time(self):
        schedule = celery_app.conf.beat_schedule
        entries = [
            entry
            for entry in schedule.values()
            if entry["task"] == "plane.bgtasks.file_asset_task.delete_expired_file_assets"
        ]
        assert len(entries) == 1
        slot = str(entries[0]["schedule"])
        assert [str(entry["schedule"]) for entry in schedule.values()].count(slot) == 1


@pytest.mark.unit
@pytest.mark.django_db(transaction=True)
def test_a_second_worker_does_nothing_while_a_purge_runs(store, workspace, project):
    asset = make_asset(workspace, project=project)
    mark_deleted(project, 61)
    locked, release = threading.Event(), threading.Event()
    delete_objects = store.delete_objects

    def slow_delete(Bucket, Delete):
        locked.set()
        assert release.wait(20)
        return delete_objects(Bucket=Bucket, Delete=Delete)

    store.delete_objects = slow_delete

    def first_worker():
        try:
            delete_expired_file_assets()
        finally:
            connection.close()

    worker = threading.Thread(target=first_worker)
    worker.start()
    try:
        assert locked.wait(20)
        hard_delete()
        # The first worker has not committed: nothing of the parent may go yet.
        assert exists(project)
        assert exists(asset)
        assert store.calls == []
    finally:
        release.set()
        worker.join(20)

    assert not exists(asset)
    assert store.sent == [stored(asset)]


@contextmanager
def other_connection():
    other = connections.create_connection("default")
    try:
        yield other
    finally:
        other.close()


@contextmanager
def worker_log(caplog):
    logger = logging.getLogger("plane.worker")
    logger.addHandler(caplog.handler)
    try:
        with caplog.at_level(logging.INFO, logger="plane.worker"):
            yield
    finally:
        logger.removeHandler(caplog.handler)


@pytest.mark.unit
@pytest.mark.django_db
@pytest.mark.parametrize("task", [delete_expired_file_assets, hard_delete])
def test_nothing_is_deleted_while_another_connection_holds_the_lock(store, workspace, project, caplog, task):
    asset = make_asset(workspace, project=project)
    mark_deleted(project, 61)

    with other_connection() as other, other.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_lock(hashtext(%s))", [PURGE_LOCK_NAME])
        with worker_log(caplog):
            task()

    assert store.calls == []
    assert exists(asset)
    assert exists(project)
    assert any("another purge or hard delete is running" in record.getMessage() for record in caplog.records)

    task()

    assert not exists(asset)


@pytest.mark.unit
@pytest.mark.django_db(transaction=True)
def test_hard_delete_waits_for_a_row_that_another_transaction_holds(store, workspace, project):
    asset = make_asset(workspace, project=project)
    mark_deleted(project, 61)
    with connection.cursor() as cursor:
        # A parent delete that reaches the held row fails instead of hanging the test.
        cursor.execute("SET lock_timeout = '5s'")

    with other_connection() as other:
        other.set_autocommit(False)
        with other.cursor() as cursor:
            cursor.execute("SELECT id FROM file_assets WHERE id = %s FOR UPDATE", [asset.pk])
        hard_delete()

        assert store.calls == []
        assert exists(asset)
        assert exists(project)
        other.rollback()

    with connection.cursor() as cursor:
        cursor.execute("RESET lock_timeout")


def _convert(client, workspace, draft, on_activity=None):
    with (
        patch("plane.app.views.workspace.draft.issue_activity.delay", side_effect=on_activity),
        patch("plane.app.views.workspace.draft.base_host", return_value="http://testserver"),
    ):
        return client.post(
            f"/api/workspaces/{workspace.slug}/draft-to-issue/{draft.id}/", {"name": "From draft"}, format="json"
        )


def _draft_with_image(workspace, project, user):
    draft = DraftIssue(name="Draft", workspace=workspace, project=project)
    draft.save(created_by_id=user.id)
    asset = make_asset(
        workspace,
        project=project,
        draft_issue=draft,
        entity_type=FileAsset.EntityTypeContext.DRAFT_ISSUE_DESCRIPTION,
    )
    return draft, asset


@pytest.mark.contract
@pytest.mark.django_db
def test_converting_a_draft_that_was_just_deleted_moves_nothing(session_client, workspace, project, create_user):
    draft, asset = _draft_with_image(workspace, project, create_user)

    # Runs after the view has read the draft and before it takes the lock.
    with patch(
        "plane.app.views.workspace.draft.DraftIssueCreateSerializer.check_cycle_and_modules",
        side_effect=lambda *args: mark_deleted(draft, 0),
    ):
        response = _convert(session_client, workspace, draft)

    assert response.status_code == 404
    assert not Issue.all_objects.filter(project=project).exists()
    assert FileAsset.all_objects.get(pk=asset.pk).draft_issue_id == draft.pk


@pytest.mark.contract
@pytest.mark.django_db(transaction=True)
def test_conversion_moves_the_assets_before_the_draft_cascade_runs(session_client, workspace, project, create_user):
    draft, asset = _draft_with_image(workspace, project, create_user)
    queued_inside_a_transaction = []

    def run_cascade(*args, **kwargs):
        queued_inside_a_transaction.append(connection.in_atomic_block)
        soft_delete_related_objects(*args, **kwargs)

    activity_queued_inside_a_transaction = []
    with patch("plane.db.mixins.soft_delete_related_objects.delay", side_effect=run_cascade):
        response = _convert(
            session_client,
            workspace,
            draft,
            on_activity=lambda **kwargs: activity_queued_inside_a_transaction.append(connection.in_atomic_block),
        )

    assert response.status_code == 201
    assert activity_queued_inside_a_transaction == [False]
    moved = FileAsset.all_objects.get(pk=asset.pk)
    assert (moved.issue_id, moved.draft_issue_id, moved.deleted_at) == (response.data["id"], None, None)
    assert DraftIssue.all_objects.get(pk=draft.pk).deleted_at is not None
    assert queued_inside_a_transaction[0] is False


@pytest.mark.unit
@pytest.mark.django_db
class TestHardDelete:
    def test_nothing_is_removed_while_the_store_fails(self, store, workspace, project):
        asset = make_asset(workspace, project=project)
        mark_deleted(project, 61)
        store.fail_all = True

        hard_delete()

        assert exists(project)
        assert exists(asset)

        store.fail_all = False
        hard_delete()

        assert not exists(project)
        assert not exists(asset)
        assert store.sent == [stored(asset), stored(asset)]

    def test_generic_loop_leaves_asset_rows_to_the_purge(self, store, workspace):
        asset = make_asset(workspace, deleted=61)

        with patch("plane.bgtasks.file_asset_task.purge_expired_file_assets", return_value=True):
            hard_delete()

        assert exists(asset)

    def test_without_a_prefix_it_removes_asset_rows_as_before(self, store, workspace, project, monkeypatch):
        monkeypatch.setenv("AWS_S3_KEY_PREFIX", "")
        asset = make_asset(workspace, deleted=61)
        under_project = make_asset(workspace, project=project)
        mark_deleted(project, 61)

        hard_delete()

        assert store.calls == []
        assert not exists(asset)
        assert not exists(under_project)
        assert not exists(project)


def _restore_v2(workspace, project, user, asset):
    return f"/api/assets/v2/workspaces/{workspace.slug}/restore/{asset.id}/"


def _restore_space(workspace, project, user, asset):
    board = DeployBoard.objects.create(
        workspace=workspace, project=project, entity_name="project", entity_identifier=project.id
    )
    return f"/api/public/assets/v2/anchor/{board.anchor}/restore/{asset.id}/"


def _restore_legacy(workspace, project, user, asset):
    return f"/api/workspaces/file-assets/{workspace.id}/{asset.asset.name.split('/', 1)[1]}/restore/"


@pytest.mark.contract
@pytest.mark.django_db
@pytest.mark.parametrize("url", [_restore_v2, _restore_space, _restore_legacy], ids=["app", "space", "legacy"])
class TestRestore:
    def _restore(self, url, workspace, project, user, asset):
        client = APIClient()
        client.force_authenticate(user=user)
        return client.post(url(workspace, project, user, asset))

    def _asset(self, workspace, project, user, **kwargs):
        return make_asset(
            workspace,
            project=project,
            created_by=user,
            entity_type=FileAsset.EntityTypeContext.COMMENT_DESCRIPTION,
            **kwargs,
        )

    def test_within_seven_days(self, url, workspace, project, create_user):
        asset = self._asset(workspace, project, create_user, deleted=6)

        response = self._restore(url, workspace, project, create_user, asset)

        assert response.status_code == 204
        assert state(asset) == {"is_deleted": False, "deleted_at": None}

    def test_after_seven_days(self, url, workspace, project, create_user):
        asset = self._asset(workspace, project, create_user, deleted=8)
        before = state(asset)

        response = self._restore(url, workspace, project, create_user, asset)

        assert response.status_code == 404
        assert state(asset) == before

    def test_live_row_is_left_as_it_is(self, url, workspace, project, create_user):
        asset = self._asset(workspace, project, create_user)
        before = FileAsset.all_objects.filter(pk=asset.pk).values().get()

        response = self._restore(url, workspace, project, create_user, asset)

        assert response.status_code == 204
        assert FileAsset.all_objects.filter(pk=asset.pk).values().get() == before

    def test_only_the_restored_row_changes(self, url, workspace, project, create_user):
        asset = self._asset(workspace, project, create_user, deleted=1)
        other = self._asset(workspace, project, create_user, deleted=1)
        before = state(other)

        assert self._restore(url, workspace, project, create_user, asset).status_code == 204

        assert state(other) == before

    def test_row_of_an_expired_project(self, url, workspace, project, create_user):
        asset = self._asset(workspace, project, create_user, deleted=1)
        mark_deleted(project, 8)
        before = state(asset)

        response = self._restore(url, workspace, project, create_user, asset)

        assert response.status_code == 404
        assert state(asset) == before


@pytest.mark.contract
@pytest.mark.django_db
class TestDeleteRoutes:
    def test_legacy_workspace_delete_starts_the_seven_days(self, session_client, workspace, create_user):
        asset = make_asset(workspace, created_by=create_user)
        url = f"/api/workspaces/file-assets/{workspace.id}/{asset.asset.name.split('/', 1)[1]}/"

        assert session_client.delete(url).status_code == 204

        assert state(asset)["is_deleted"] is True
        assert state(asset)["deleted_at"] is not None

        assert session_client.post(f"{url}restore/").status_code == 204
        assert state(asset) == {"is_deleted": False, "deleted_at": None}

        assert session_client.delete(url).status_code == 204
        FileAsset.all_objects.filter(pk=asset.pk).update(deleted_at=ago(8))

        assert session_client.post(f"{url}restore/").status_code == 404
        assert state(asset)["is_deleted"] is True

    def test_legacy_restore_of_a_key_that_two_rows_use(self, session_client, workspace, create_user):
        key = f"{workspace.id}/{uuid4().hex}-shared.png"
        live = make_asset(workspace, key=key, created_by=create_user)
        deleted = make_asset(workspace, key=key, created_by=create_user, deleted=1)

        response = session_client.post(f"/api/workspaces/file-assets/{workspace.id}/{key.split('/', 1)[1]}/restore/")

        assert response.status_code == 204
        assert state(deleted) == {"is_deleted": False, "deleted_at": None}
        assert state(live) == {"is_deleted": False, "deleted_at": None}

    def test_legacy_user_delete_starts_the_seven_days(self, session_client, workspace, create_user):
        asset = make_asset(workspace, key=f"user-{uuid4().hex}-a.png", created_by=create_user)

        response = session_client.delete(f"/api/users/file-assets/{asset.asset.name}/")

        assert response.status_code == 204
        assert state(asset)["deleted_at"] is not None

    def test_legacy_attachment_delete_keeps_the_object(
        self, store, session_client, workspace, project, issue, create_user
    ):
        asset = make_asset(
            workspace,
            project=project,
            issue=issue,
            created_by=create_user,
            entity_type=FileAsset.EntityTypeContext.ISSUE_ATTACHMENT,
        )
        url = f"/api/workspaces/{workspace.slug}/projects/{project.id}/issues/{issue.id}/issue-attachments/{asset.id}/"

        with (
            patch.object(S3Storage, "delete") as inherited_delete,
            patch("plane.app.views.issue.attachment.issue_activity"),
        ):
            assert session_client.delete(url).status_code == 204

        inherited_delete.assert_not_called()
        assert store.calls == []
        assert state(asset)["deleted_at"] is not None

    def test_avatar_replacement_keeps_the_object(self, store, workspace, create_user):
        asset = make_asset(workspace, user=create_user, entity_type=FileAsset.EntityTypeContext.USER_AVATAR)
        User.objects.filter(pk=create_user.pk).update(avatar_asset=asset)
        create_user.refresh_from_db()

        Adapter(request=None, provider="github").delete_old_avatar(create_user)

        assert store.calls == []
        assert state(asset)["deleted_at"] is not None
        create_user.refresh_from_db()
        assert create_user.avatar_asset_id is None


@pytest.mark.unit
@pytest.mark.django_db
def test_migration_dates_only_deleted_rows_without_a_date(workspace):
    migration = importlib.import_module("plane.db.migrations.0142_date_deleted_file_assets")
    undated = make_asset(workspace, is_deleted=True)
    live = make_asset(workspace)
    dated = make_asset(workspace, deleted=30)
    dated_before = state(dated)["deleted_at"]

    migration.date_deleted_file_assets(apps, None)

    assert state(undated)["deleted_at"] > ago(1)
    assert state(live)["deleted_at"] is None
    assert state(dated)["deleted_at"] == dated_before


@pytest.mark.unit
@pytest.mark.django_db
def test_workspace_of_a_purged_logo_stays(store, workspace):
    logo = make_asset(workspace, deleted=8, entity_type=FileAsset.EntityTypeContext.WORKSPACE_LOGO)
    Workspace.objects.filter(pk=workspace.pk).update(logo_asset=logo)

    delete_expired_file_assets()

    assert not exists(logo)
    assert Workspace.objects.get(pk=workspace.pk).logo_asset_id is None
