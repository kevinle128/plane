# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from django.db import migrations
from django.utils import timezone


def date_deleted_file_assets(apps, schema_editor):
    """
    Some delete routes set only is_deleted, so nothing tells when those rows were deleted. Their
    retention starts now.
    """
    FileAsset = apps.get_model("db", "FileAsset")
    FileAsset.objects.filter(is_deleted=True, deleted_at__isnull=True).update(deleted_at=timezone.now())


class Migration(migrations.Migration):
    dependencies = [
        ("db", "0141_ocr_extension"),
    ]

    operations = [
        # The reverse keeps the dates: the rows were deleted before, and clearing them would undo no deletion.
        migrations.RunPython(date_deleted_file_assets, migrations.RunPython.noop),
    ]
