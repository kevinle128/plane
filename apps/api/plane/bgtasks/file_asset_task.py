# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

# Python imports
import logging
import os
from contextlib import contextmanager
from datetime import timedelta

# Django imports
from django.conf import settings
from django.db import connection, transaction
from django.db.models import Q
from django.utils import timezone

# Third party imports
from celery import shared_task

# Module imports
from plane.db.models import FileAsset
from plane.settings.storage import S3Storage, storage_key_prefix

logger = logging.getLogger("plane.worker")

PURGE_BATCH_SIZE = 100
PURGE_LOCK_NAME = "expired_file_assets"


@shared_task
def delete_unuploaded_file_asset():
    """This task deletes unuploaded file assets older than a certain number of days."""
    FileAsset.objects.filter(
        Q(created_at__lt=timezone.now() - timedelta(days=int(os.environ.get("UNUPLOADED_ASSET_DELETE_DAYS", "7"))))
        & Q(is_uploaded=False)
    ).delete()


def expired_assets():
    """
    Rows past the retention: deleted themselves, or left under a deleted parent. The comment's issue
    counts too, because a bulk issue delete does not cascade and comment assets carry no issue_id.
    """
    cutoff = timezone.now() - timedelta(days=settings.DELETED_ASSET_RETENTION_DAYS)
    expired = Q(deleted_at__lt=cutoff)
    for parent in ("workspace", "project", "issue", "comment", "comment__issue", "page", "draft_issue"):
        expired |= Q(**{f"{parent}__deleted_at__lt": cutoff})
    return FileAsset.all_objects.filter(expired)


def restore_asset(asset):
    """
    Undo the deletion of an asset. A live row stays as it is. Returns False for a row that is expired
    or gone: its object may be deleted already.
    """
    # One UPDATE, so a row that the purge has locked and removes is not brought back.
    row = FileAsset.all_objects.filter(pk=asset.pk)
    restorable = row.exclude(pk__in=expired_assets().filter(pk=asset.pk).values("pk"))
    return bool(restorable.update(is_deleted=False, deleted_at=None))


@contextmanager
def purge_lock():
    """
    One purge or hard delete at a time, on all workers: a parent hard delete must not cascade to an
    asset row whose object a purge elsewhere failed to delete. Yields False when another run holds it.
    """
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(hashtext(%s))", [PURGE_LOCK_NAME])
        acquired = cursor.fetchone()[0]
    if not acquired:
        logger.warning("Skipped: another purge or hard delete is running; the next run retries")
    try:
        yield acquired
    finally:
        if acquired:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_unlock(hashtext(%s))", [PURGE_LOCK_NAME])


@shared_task
def delete_expired_file_assets():
    """Delete the stored objects and the rows of expired assets."""
    with purge_lock() as acquired:
        if acquired:
            purge_expired_file_assets()


def purge_expired_file_assets():
    """
    Run under purge_lock. Returns True when no expired row is left: none failed, was refused or is
    locked by another transaction.
    """
    prefix = storage_key_prefix()
    if not prefix:
        # Without a prefix the job cannot tell its own objects from those of other users of the bucket.
        logger.warning("Expired file assets are kept: AWS_S3_KEY_PREFIX is empty")
        return False

    storage = S3Storage()
    expired = expired_assets()
    rows = objects = kept = failed = refused = 0
    while not (failed or refused):
        with transaction.atomic():
            # of=self: the parent joins are outer joins, which Postgres cannot lock.
            batch = list(
                expired.select_for_update(skip_locked=True, of=("self",))
                .order_by("pk")
                .values_list("pk", "asset")[:PURGE_BATCH_SIZE]
            )
            if not batch:
                break

            names = {name for _, name in batch if name}
            # A key that a row which is not expired still uses keeps its object.
            shared = set(
                FileAsset.all_objects.filter(asset__in=names)
                .exclude(pk__in=expired.values("pk"))
                .values_list("asset", flat=True)
            )
            outside = {name for name in names - shared if not storage.object_key(name).startswith(prefix)}
            sendable = sorted(names - shared - outside)
            errors = set(storage.delete_files(sendable)) if sendable else set()

            done = [pk for pk, name in batch if name not in errors | outside]
            FileAsset.all_objects.filter(pk__in=done).delete()

        rows += len(done)
        objects += len(sendable) - len(errors)
        kept += len(shared)
        failed += len(errors)
        refused += len(outside)
        logger.debug("Failed keys: %s, refused keys: %s", sorted(errors), sorted(outside))

    logger.info(
        "Expired file assets: rows=%s objects=%s kept=%s failed=%s refused=%s", rows, objects, kept, failed, refused
    )
    return not (failed or refused or expired.exists())
