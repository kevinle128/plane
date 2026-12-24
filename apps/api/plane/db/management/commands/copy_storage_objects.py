# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

# Python imports
import hashlib
import json
import os
import tempfile
from collections import defaultdict
from pathlib import Path

# Third party imports
import requests
from botocore.exceptions import ClientError

# Django imports
from django.core.management import BaseCommand, CommandError
from django.db.models import Q

# Module imports
from plane.db.models import FileAsset
from plane.settings.storage import S3Storage

# A store that stops answering must stop the run, not be asked again.
CLIENT_OPTIONS = {"connect_timeout": 10, "read_timeout": 60, "retries": {"total_max_attempts": 1}}
CHUNK = 1024 * 1024
MISSING = ("404", "NoSuchKey", "NotFound")
LIVE = Q(deleted_at__isnull=True, is_deleted=False)


class Stop(Exception):
    """An answer after which the run must not go on."""


def digest(body, spool=None):
    """Size and SHA-256 of a stream, keeping a copy in spool when one is given."""
    size, sha = 0, hashlib.sha256()
    while chunk := body.read(CHUNK):
        size += len(chunk)
        sha.update(chunk)
        if spool:
            spool.write(chunk)
    return size, sha.hexdigest()


class Command(BaseCommand):
    help = (
        "Copy the objects of FileAsset rows from the store of this environment (AWS_*) to the store "
        "given by the same names with the prefix DEST_, and check each copy by size and SHA-256."
    )

    def add_arguments(self, parser):
        parser.add_argument("--rows", choices=["live", "deleted", "all"], required=True)
        parser.add_argument("--expect-missing", help="File with the row IDs that have no source object, one per line.")
        parser.add_argument("--dry-run", action="store_true", help="Count what would be copied, write nothing.")
        parser.add_argument("--verify-serving", action="store_true", help="Read each object through a signed URL.")
        parser.add_argument("--allow-empty-dest-prefix", action="store_true", help="Only for the way back to MinIO.")

    def handle(self, *args, **options):
        destination_env = {
            name[len("DEST_") :]: value for name, value in os.environ.items() if name.startswith("DEST_")
        }
        self.source = S3Storage(client_options=CLIENT_OPTIONS)
        self.destination = S3Storage(env=destination_env, client_options=CLIENT_OPTIONS)

        verify, dry_run = options["verify_serving"], options["dry_run"]
        writes = not (verify or dry_run)
        # An empty prefix writes at the root of the bucket, which other services may share.
        if writes and not self.destination.key_prefix and not options["allow_empty_dest_prefix"]:
            raise CommandError("DEST_AWS_S3_KEY_PREFIX is empty. Pass --allow-empty-dest-prefix to write there.")

        expected = None
        if options["expect_missing"]:
            expected = set(Path(options["expect_missing"]).read_text().split())

        rows = FileAsset.all_objects.all()
        if options["rows"] != "all":
            rows = rows.filter(LIVE if options["rows"] == "live" else ~LIVE)

        self.counts = defaultdict(lambda: {"count": 0, "bytes": 0})
        self.ids = defaultdict(list)
        total, stopped, row_id = 0, None, None
        try:
            # Serving is checked with the source store stopped too, so that mode never reads it.
            if not verify:
                self.count_unreferenced()
            for row_id, key, recorded_size in rows.order_by("created_at", "id").values_list("id", "asset", "size"):
                total += 1
                if not verify:
                    self.copy(str(row_id), key, recorded_size, dry_run)
                elif str(row_id) not in (expected or ()):
                    self.verify(str(row_id), key)
        except Exception as error:
            stopped = f"Stopped at row {row_id}: {self.describe(error)}"

        self.report("verify_serving" if verify else "dry_run" if dry_run else "copy", total)

        if stopped:
            raise CommandError(stopped)
        failures = [f"{name}: {len(self.ids[name])}" for name in ("mismatch", "not_served") if self.ids[name]]
        missing = set(self.ids["missing_source"])
        if expected is not None and not verify and missing != expected:
            failures.append(
                f"missing_source differs from the expected rows. Missing but not expected: "
                f"{sorted(missing - expected)}. Expected but not missing: {sorted(expected - missing)}."
            )
        if failures:
            raise CommandError("; ".join(failures))

    def describe(self, error):
        """Name an error without its message, which can quote the endpoint, the bucket or a signed URL."""
        if isinstance(error, ClientError):
            return f"{error.operation_name} answered {error.response['Error']['Code']}"
        if isinstance(error, Stop):
            return str(error)
        return type(error).__name__

    def add(self, name, size, row_id=None):
        self.counts[name]["count"] += 1
        self.counts[name]["bytes"] += int(size)
        if row_id:
            self.ids[name].append(row_id)

    def report(self, mode, total):
        report = {"mode": mode, "rows": total}
        for name in ("copied", "same", "dest_only", "missing_source", "mismatch", "not_served", "unreferenced_source"):
            report[name] = dict(self.counts[name])
            if name in ("missing_source", "mismatch", "not_served"):
                report[name]["ids"] = self.ids[name]
        if mode == "verify_serving":
            report["unreferenced_source"] = None  # not measured
        self.stdout.write(json.dumps(report))

    def count_unreferenced(self):
        """Source objects under the source prefix that no row, live or deleted, points to."""
        prefix = self.source.key_prefix
        used = set(FileAsset.all_objects.values_list("asset", flat=True))
        pages = self.source.s3_client.get_paginator("list_objects_v2").paginate(
            Bucket=self.source.aws_storage_bucket_name, Prefix=prefix
        )
        for page in pages:
            for item in page.get("Contents", []):
                if item["Key"][len(prefix) :] not in used:
                    self.add("unreferenced_source", item["Size"])

    def head(self, store, key):
        """The object's head, or None when the store has no such object."""
        try:
            return store.s3_client.head_object(Bucket=store.aws_storage_bucket_name, Key=store.object_key(key))
        except ClientError as error:
            if error.response["Error"]["Code"] in MISSING:
                return None
            raise

    def get(self, store, key):
        try:
            return store.s3_client.get_object(Bucket=store.aws_storage_bucket_name, Key=store.object_key(key))
        except ClientError as error:
            if error.response["Error"]["Code"] in MISSING:
                return None
            raise

    def holds(self, store, key, size, sha):
        """True when the store already has this content under the key."""
        present = self.head(store, key)
        if not present or present["ContentLength"] != size:
            return False
        recorded = present["Metadata"].get("sha256")
        if recorded:
            return recorded == sha
        # Plane writes no checksum, so its own objects have to be read to be compared.
        current = self.get(store, key)
        return current is not None and digest(current["Body"]) == (size, sha)

    def copy(self, row_id, key, recorded_size, dry_run):
        source = self.get(self.source, key) if key else None
        if source is None:
            present = self.head(self.destination, key) if key else None
            if present:
                self.add("dest_only", present["ContentLength"])
            else:
                # There are no object bytes to count, so this is the size the row records.
                self.add("missing_source", recorded_size, row_id)
            return

        with tempfile.SpooledTemporaryFile(max_size=CHUNK * 8) as spool:
            size, sha = digest(source["Body"], spool)
            if self.holds(self.destination, key, size, sha):
                self.add("same", size)
                return
            if dry_run:
                self.add("copied", size)
                return

            spool.seek(0)
            self.destination.s3_client.put_object(
                Bucket=self.destination.aws_storage_bucket_name,
                Key=self.destination.object_key(key),
                Body=spool,
                ContentType=source.get("ContentType") or "application/octet-stream",
                Metadata={"sha256": sha},
            )

        written = self.get(self.destination, key)
        if written and digest(written["Body"]) == (size, sha):
            self.add("copied", size)
        else:
            self.add("mismatch", size, row_id)

    def verify(self, row_id, key):
        """Read one byte through the URL that Plane would give a browser, and compare the size."""
        present = self.head(self.destination, key) if key else None
        if present is None:
            self.add("not_served", 0, row_id)
            return
        size = present["ContentLength"]

        url = self.destination.generate_presigned_url(key)
        # A range on an empty object is an error, so ask for all of it.
        headers = {"Range": "bytes=0-0"} if size else {}
        response = requests.get(url, headers=headers, stream=True, timeout=(10, 60))
        response.close()

        if size:
            served = response.status_code == 206 and response.headers.get("Content-Range", "").endswith(f"/{size}")
        else:
            served = response.status_code == 200
        if served:
            return
        self.add("not_served", size, row_id)
        if response.status_code in (401, 403) or response.status_code >= 500:
            raise Stop(f"The signed GET answered {response.status_code}")
