# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""copy_storage_objects moves the files of FileAsset rows between two stores and proves each copy."""

import io
import json
import os
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import pytest
import requests
from botocore.exceptions import ClientError, ReadTimeoutError
from django.core.management import CommandError, call_command
from django.utils import timezone

from plane.db.models import FileAsset

SOURCE_ENV = {
    "USE_MINIO": "1",
    "AWS_ACCESS_KEY_ID": "source-key-id-value",
    "AWS_SECRET_ACCESS_KEY": "source-secret-value",
    "AWS_S3_BUCKET_NAME": "source-bucket",
    "AWS_S3_ENDPOINT_URL": "http://source.example",
}
DEST_ENV = {
    "DEST_AWS_ACCESS_KEY_ID": "dest-key-id-value",
    "DEST_AWS_SECRET_ACCESS_KEY": "dest-secret-value",
    "DEST_AWS_S3_BUCKET_NAME": "dest-bucket",
    "DEST_AWS_S3_ENDPOINT_URL": "http://dest.example",
    "DEST_AWS_REGION": "eu-test-1",
    "DEST_AWS_S3_KEY_PREFIX": "plane/",
}
# The reverse direction: the shared store is the source, MinIO with no prefix is the destination.
REVERSE_ENV = {
    "USE_MINIO": "0",
    "AWS_S3_ENDPOINT_URL": "http://dest.example",
    "AWS_S3_KEY_PREFIX": "plane/",
    "DEST_AWS_S3_ENDPOINT_URL": "http://source.example",
    "DEST_AWS_S3_BUCKET_NAME": "source-bucket",
}


def client_error(code, operation):
    return ClientError({"Error": {"Code": code, "Message": "x"}}, operation)


class MemoryS3:
    """A store held in a dict, with the calls the command makes."""

    def __init__(self, name):
        self.name = name
        self.objects = {}
        self.writes = []
        self.fail_with = None
        self.corrupt_writes = False
        self.config = None

    def add(self, key, body, content_type="image/png", metadata=None):
        self.objects[key] = {"body": body, "content_type": content_type, "metadata": metadata or {}}

    def _find(self, key, operation, code):
        if self.fail_with:
            raise self.fail_with
        if key not in self.objects:
            raise client_error(code, operation)
        return self.objects[key]

    def head_object(self, Bucket, Key):
        item = self._find(Key, "HeadObject", "404")
        return {"ContentLength": len(item["body"]), "Metadata": item["metadata"]}

    def get_object(self, Bucket, Key):
        item = self._find(Key, "GetObject", "NoSuchKey")
        return {"Body": io.BytesIO(item["body"]), "ContentType": item["content_type"]}

    def put_object(self, Bucket, Key, Body, ContentType, Metadata):
        if self.fail_with:
            raise self.fail_with
        body = Body.read()
        self.writes.append(Key)
        self.add(Key, body[::-1] if self.corrupt_writes else body, ContentType, Metadata)

    def get_paginator(self, operation):
        def paginate(Bucket, Prefix):
            if self.fail_with:
                raise self.fail_with
            found = [(key, item) for key, item in self.objects.items() if key.startswith(Prefix)]
            yield {"Contents": [{"Key": key, "Size": len(item["body"])} for key, item in found]}

        return SimpleNamespace(paginate=paginate)

    def generate_presigned_url(self, operation, Params, **kwargs):
        return f"signed:{self.name}:{Params['Key']}"


class Stores:
    def __init__(self):
        self.source = MemoryS3("source")
        self.dest = MemoryS3("dest")
        self.answers = {}
        self.totals = {}
        self.ranges = []

    def client(self, service, **kwargs):
        store = self.source if kwargs["endpoint_url"] == "http://source.example" else self.dest
        store.config = kwargs["config"]
        return store

    def get(self, url, headers, **kwargs):
        _, name, key = url.split(":", 2)
        self.ranges.append((key, headers.get("Range")))
        store = getattr(self, name)
        response = SimpleNamespace(headers={}, close=lambda: None)
        if key in self.answers:
            if isinstance(self.answers[key], Exception):
                raise self.answers[key]
            response.status_code = self.answers[key]
        elif key not in store.objects:
            response.status_code = 404
        elif headers.get("Range"):
            response.status_code = 206
            total = self.totals.get(key, len(store.objects[key]["body"]))
            response.headers = {"Content-Range": f"bytes 0-0/{total}"}
        else:
            response.status_code = 200
            response.headers = {"Content-Length": str(len(store.objects[key]["body"]))}
        return response


@pytest.fixture
def stores():
    fake = Stores()
    with patch.dict(os.environ, {**SOURCE_ENV, **DEST_ENV}, clear=True):
        with patch("plane.settings.storage.boto3.client", side_effect=fake.client):
            with patch.object(requests, "get", side_effect=fake.get):
                yield fake


@pytest.fixture
def add_row(workspace):
    def add(key, body=None, store=None, **fields):
        row = FileAsset.objects.create(workspace=workspace, asset=key, size=len(body or b""), **fields)
        if body is not None:
            store.add(key, body)
        return row

    return add


def run(*args):
    out = io.StringIO()
    call_command("copy_storage_objects", *args, stdout=out)
    return json.loads(out.getvalue())


def run_failing(*args):
    out = io.StringIO()
    with pytest.raises(CommandError) as raised:
        call_command("copy_storage_objects", *args, stdout=out)
    return json.loads(out.getvalue()), str(raised.value)


def key_name():
    return f"ws/{uuid4().hex}-a.png"


@pytest.mark.unit
@pytest.mark.django_db
class TestCopyStorageObjects:
    def test_copies_each_object_under_the_destination_prefix(self, stores, add_row):
        key = key_name()
        add_row(key, b"picture", stores.source)

        report = run("--rows", "all")

        assert stores.dest.objects["plane/" + key]["body"] == b"picture"
        assert stores.dest.objects["plane/" + key]["content_type"] == "image/png"
        assert report["copied"] == {"count": 1, "bytes": 7}
        assert report["mismatch"]["count"] == 0

    def test_second_run_writes_nothing(self, stores, add_row):
        add_row(key_name(), b"picture", stores.source)
        run("--rows", "all")
        stores.dest.writes.clear()

        report = run("--rows", "all")

        assert stores.dest.writes == []
        assert report["same"] == {"count": 1, "bytes": 7}
        assert report["copied"]["count"] == 0

    @pytest.mark.parametrize("changed", [b"PICTURE", b"short"])
    def test_changed_destination_object_is_written_again(self, stores, add_row, changed):
        key = key_name()
        add_row(key, b"picture", stores.source)
        run("--rows", "all")
        stores.dest.add("plane/" + key, changed)

        report = run("--rows", "all")

        assert stores.dest.objects["plane/" + key]["body"] == b"picture"
        assert report["copied"]["count"] == 1

    def test_equal_object_without_a_checksum_is_not_rewritten(self, stores, add_row):
        key = key_name()
        add_row(key, b"picture", stores.source)
        stores.dest.add("plane/" + key, b"picture")

        report = run("--rows", "all")

        assert stores.dest.writes == []
        assert report["same"] == {"count": 1, "bytes": 7}

    def test_other_content_of_the_same_size_without_a_checksum_is_written_again(self, stores, add_row):
        key = key_name()
        add_row(key, b"picture", stores.source)
        stores.dest.add("plane/" + key, b"PICTURE")

        report = run("--rows", "all")

        assert stores.dest.objects["plane/" + key]["body"] == b"picture"
        assert report["copied"] == {"count": 1, "bytes": 7}
        assert report["mismatch"]["count"] == 0

    def test_read_back_that_differs_fails_the_run(self, stores, add_row):
        row = add_row(key_name(), b"picture", stores.source)
        stores.dest.corrupt_writes = True

        report, _ = run_failing("--rows", "all")

        assert report["mismatch"]["ids"] == [str(row.id)]
        assert report["copied"]["count"] == 0

    def test_row_without_a_source_object_is_reported_and_the_run_goes_on(self, stores, add_row):
        missing = add_row(key_name())
        add_row(key_name(), b"picture", stores.source)

        report = run("--rows", "all")

        assert report["missing_source"]["ids"] == [str(missing.id)]
        assert report["copied"]["count"] == 1

    @pytest.mark.parametrize(
        "failure",
        [client_error("AccessDenied", "HeadObject"), ReadTimeoutError(endpoint_url="http://dest.example")],
        ids=["403", "timeout"],
    )
    def test_store_error_stops_the_run_without_naming_the_store(self, stores, add_row, failure):
        for _ in range(2):
            add_row(key_name(), b"picture", stores.source)
        stores.dest.fail_with = failure

        report, message = run_failing("--rows", "all")

        assert report["copied"]["count"] == 0
        assert stores.dest.writes == []
        assert "example" not in message and "bucket" not in message.lower()

    def test_clients_give_up_fast_and_do_not_retry(self, stores):
        run("--rows", "all")

        for store in (stores.source, stores.dest):
            assert (store.config.connect_timeout, store.config.read_timeout) == (10, 60)
            assert store.config.retries == {"total_max_attempts": 1}

    def test_refuses_to_write_to_a_destination_without_a_prefix(self, stores, add_row):
        add_row(key_name(), b"picture", stores.source)
        del os.environ["DEST_AWS_S3_KEY_PREFIX"]

        with pytest.raises(CommandError):
            run("--rows", "all")

        assert stores.dest.writes == []

    def test_dry_run_counts_and_writes_nothing(self, stores, add_row):
        add_row(key_name(), b"picture", stores.source)

        report = run("--rows", "all", "--dry-run")

        assert report["copied"] == {"count": 1, "bytes": 7}
        assert stores.dest.writes == []

    @pytest.mark.parametrize("rows, expected", [("live", {"live"}), ("deleted", {"soft", "flag"}), ("all", None)])
    def test_rows_option_selects_live_or_deleted_rows(self, stores, add_row, rows, expected):
        keys = {"live": key_name(), "soft": key_name(), "flag": key_name()}
        add_row(keys["live"], b"a", stores.source)
        add_row(keys["soft"], b"b", stores.source, deleted_at=timezone.now())
        add_row(keys["flag"], b"c", stores.source, is_deleted=True)

        run("--rows", rows)

        assert set(stores.dest.writes) == {"plane/" + keys[name] for name in expected or keys}

    def test_row_found_only_in_the_destination_is_dest_only(self, stores, add_row):
        key = key_name()
        add_row(key)
        stores.dest.add("plane/" + key, b"written after the switch")

        report = run("--rows", "all")

        assert report["dest_only"] == {"count": 1, "bytes": 24}
        assert report["missing_source"]["count"] == 0

    def test_missing_rows_must_equal_the_expected_list(self, stores, add_row, tmp_path):
        missing = add_row(key_name())
        other = str(uuid4())
        expected = tmp_path / "expected.txt"

        expected.write_text(f"{missing.id}\n")
        run("--rows", "all", "--expect-missing", str(expected))

        expected.write_text(f"{other}\n")
        _, message = run_failing("--rows", "all", "--expect-missing", str(expected))
        assert str(missing.id) in message and other in message

    def test_verify_serving_reads_one_byte_of_every_row_and_writes_nothing(self, stores, add_row):
        key, empty = key_name(), key_name()
        add_row(key, b"picture", stores.source)
        add_row(empty, b"", stores.source)
        run("--rows", "all")
        stores.dest.writes.clear()

        report = run("--rows", "all", "--verify-serving")

        assert report["not_served"]["count"] == 0
        assert sorted(stores.ranges) == sorted([("plane/" + key, "bytes=0-0"), ("plane/" + empty, None)])
        assert stores.dest.writes == []

    def test_verify_serving_does_not_need_the_source_store(self, stores, add_row):
        key = key_name()
        add_row(key)
        stores.dest.add("plane/" + key, b"picture")
        stores.source.fail_with = ReadTimeoutError(endpoint_url="http://source.example")

        report = run("--rows", "all", "--verify-serving")

        assert report["not_served"]["count"] == 0
        assert report["unreferenced_source"] is None

    def test_verify_serving_skips_rows_expected_to_be_missing(self, stores, add_row, tmp_path):
        missing = add_row(key_name())
        expected = tmp_path / "expected.txt"
        expected.write_text(f"{missing.id}\n")

        run("--rows", "all", "--verify-serving", "--expect-missing", str(expected))

        assert stores.ranges == []

    def test_verify_serving_counts_a_wrong_size_and_a_missing_object(self, stores, add_row):
        wrong, absent = key_name(), key_name()
        wrong_row = add_row(wrong, b"picture", stores.source)
        absent_row = add_row(absent, b"picture", stores.source)
        stores.dest.add("plane/" + wrong, b"picture")
        # The signed GET reports another total than HEAD does.
        stores.totals["plane/" + wrong] = 3

        report, _ = run_failing("--rows", "all", "--verify-serving")

        assert sorted(report["not_served"]["ids"]) == sorted([str(wrong_row.id), str(absent_row.id)])

    @pytest.mark.parametrize("status", [401, 403, 503])
    def test_verify_serving_stops_at_a_refusal_or_a_server_error(self, stores, add_row, status):
        for _ in range(2):
            key = key_name()
            add_row(key, b"picture", stores.source)
            stores.dest.add("plane/" + key, b"picture")
            stores.answers["plane/" + key] = status

        report, _ = run_failing("--rows", "all", "--verify-serving")

        assert report["not_served"]["count"] == 1
        assert len(stores.ranges) == 1

    @pytest.mark.parametrize(
        "failure",
        [
            client_error("401", "HeadObject"),
            client_error("403", "HeadObject"),
            client_error("503", "HeadObject"),
            ReadTimeoutError(endpoint_url="http://dest.example"),
        ],
        ids=["401", "403", "503", "timeout"],
    )
    def test_verify_serving_stops_when_the_head_request_fails(self, stores, add_row, failure):
        for _ in range(2):
            add_row(key_name(), b"picture", stores.source)
        stores.dest.fail_with = failure

        report, message = run_failing("--rows", "all", "--verify-serving")

        assert report["rows"] == 1
        assert stores.ranges == []
        assert "example" not in message

    def test_verify_serving_stops_when_the_signed_get_times_out(self, stores, add_row):
        for _ in range(2):
            key = key_name()
            add_row(key, b"picture", stores.source)
            stores.dest.add("plane/" + key, b"picture")
            stores.answers["plane/" + key] = requests.ReadTimeout("http://dest.example timed out")

        report, message = run_failing("--rows", "all", "--verify-serving")

        assert report["rows"] == 1
        assert len(stores.ranges) == 1
        assert "example" not in message

    def test_reverse_run_copies_only_objects_that_differ(self, stores, add_row):
        same, newer = key_name(), key_name()
        add_row(same, b"picture", stores.source)
        add_row(newer)
        run("--rows", "all")
        stores.dest.add("plane/" + newer, b"uploaded after the switch")
        stores.source.writes.clear()

        for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "DEST_AWS_S3_KEY_PREFIX"):
            os.environ.pop(name, None)
        os.environ.update(REVERSE_ENV)

        report = run("--rows", "all", "--allow-empty-dest-prefix")

        assert stores.source.writes == [newer]
        assert stores.source.objects[newer]["body"] == b"uploaded after the switch"
        assert report["same"]["count"] == 1

    def test_counts_source_objects_that_no_row_uses(self, stores, add_row):
        add_row(key_name(), b"picture", stores.source)
        stores.source.add("ws/export-old.zip", b"zip")

        report = run("--rows", "live")

        assert report["unreferenced_source"] == {"count": 1, "bytes": 3}

    def test_output_holds_no_credential_and_no_store_address(self, stores, add_row):
        add_row(key_name(), b"picture", stores.source)

        out = io.StringIO()
        call_command("copy_storage_objects", "--rows", "all", stdout=out, stderr=out)

        for value in [*SOURCE_ENV.values(), *DEST_ENV.values()]:
            if value not in ("1", "plane/"):
                assert value not in out.getvalue()
