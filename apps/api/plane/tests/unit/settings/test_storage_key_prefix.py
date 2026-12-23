# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Every key that Plane sends to the object store starts with AWS_S3_KEY_PREFIX; database values never do."""

import base64
import io
import json
import os
from datetime import timedelta
from unittest.mock import patch

import pytest
from botocore.client import BaseClient
from botocore.exceptions import ClientError
from django.core.files.base import ContentFile
from django.core.management import CommandError, call_command
from django.utils import timezone

from plane.bgtasks.export_task import upload_to_s3
from plane.bgtasks.exporter_expired_task import delete_old_s3_link
from plane.db.models import ExporterHistory, FileAsset
from plane.settings.storage import S3Storage, storage_key_prefix

STORE_ENV = {
    "AWS_ACCESS_KEY_ID": "test-key",
    "AWS_SECRET_ACCESS_KEY": "test-secret",
    "AWS_S3_BUCKET_NAME": "test-bucket",
    "AWS_S3_ENDPOINT_URL": "http://store.example",
    "AWS_REGION": "us-east-1",
    "USE_MINIO": "0",
}

# The prefix as configured, and what a key "ws/a.txt" must become in the store.
PREFIXES = [("plane/", "plane/ws/a.txt"), ("", "ws/a.txt")]


class RecordingS3:
    """Stands in for a boto3 S3 client and keeps the key of every call."""

    def __init__(self):
        self.keys = []

    def generate_presigned_url(self, operation, Params, **kwargs):
        self.keys.append(Params["Key"])
        return "http://store.example/signed"

    def head_object(self, Bucket, Key):
        self.keys.append(Key)
        return {}

    def copy_object(self, Bucket, CopySource, Key):
        self.keys.extend([CopySource["Key"], Key])
        return {}

    def upload_fileobj(self, file_obj, bucket, key, ExtraArgs=None):
        self.keys.append(key)

    def delete_objects(self, Bucket, Delete):
        self.keys.extend(item["Key"] for item in Delete["Objects"])
        return {}

    def delete_object(self, Bucket, Key):
        self.keys.append(Key)


def store_env(prefix):
    return patch.dict(os.environ, {**STORE_ENV, "AWS_S3_KEY_PREFIX": prefix}, clear=True)


@pytest.mark.unit
@pytest.mark.parametrize(
    "configured, expected",
    [("plane", "plane/"), ("/plane/", "plane/"), ("plane/", "plane/"), ("a/b", "a/b/"), ("", ""), ("/", "")],
)
def test_prefix_has_no_leading_slash_and_one_trailing_slash(configured, expected):
    assert storage_key_prefix({"AWS_S3_KEY_PREFIX": configured}) == expected


@pytest.mark.unit
def test_unset_prefix_is_empty():
    assert storage_key_prefix({}) == ""


@pytest.mark.unit
@pytest.mark.parametrize("prefix, key", PREFIXES)
@pytest.mark.parametrize(
    "call, sent",
    [
        (lambda s: s.generate_presigned_url("ws/a.txt"), 1),
        (lambda s: s.get_object_metadata("ws/a.txt"), 1),
        (lambda s: s.upload_file(io.BytesIO(b"x"), "ws/a.txt"), 1),
        (lambda s: s.delete_files(["ws/a.txt", "ws/a.txt"]), 2),
        (lambda s: s.copy_object("ws/a.txt", "ws/a.txt"), 2),
        # Callers pass the model field itself, not its name.
        (lambda s: s.copy_object(FileAsset(asset="ws/a.txt").asset, "ws/a.txt"), 2),
    ],
    ids=["presigned-url", "metadata", "upload", "delete", "copy", "copy-field-file"],
)
def test_storage_method_sends_the_prefixed_key(prefix, key, call, sent):
    client = RecordingS3()
    with store_env(prefix), patch("plane.settings.storage.boto3") as boto3:
        boto3.client.return_value = client
        call(S3Storage())

    assert client.keys == [key] * sent


def _policy_conditions(post):
    return json.loads(base64.b64decode(post["fields"]["policy"]))["conditions"]


@pytest.mark.unit
@pytest.mark.parametrize("prefix, key", PREFIXES)
def test_presigned_post_makes_the_browser_post_the_prefixed_key(prefix, key):
    with store_env(prefix):
        post = S3Storage().generate_presigned_post("ws/a.txt", "text/plain", 10)

    assert post["fields"]["key"] == key
    key_conditions = [c for c in _policy_conditions(post) if "key" in c]
    assert key_conditions and all(c == {"key": key} for c in key_conditions)


@pytest.mark.unit
@pytest.mark.parametrize("prefix", ["plane/", ""])
def test_presigned_post_for_a_filename_key_limits_uploads_to_the_prefix(prefix):
    with store_env(prefix):
        post = S3Storage().generate_presigned_post("${filename}", "text/plain", 10)

    starts_with = [c for c in _policy_conditions(post) if isinstance(c, list) and c[0] == "starts-with"]
    assert starts_with and all(c == ["starts-with", "$key", prefix] for c in starts_with)
    assert post["fields"]["key"] == prefix + "${filename}"


@pytest.mark.unit
@pytest.mark.parametrize(
    "call",
    [
        lambda s: FileAsset(asset="ws/a.txt").asset.delete(save=False),
        lambda s: FileAsset(asset="ws/a.txt").asset.save("a.txt", ContentFile(b"x"), save=False),
        lambda s: s.save("ws/a.txt", ContentFile(b"x")),
        lambda s: s.delete("ws/a.txt"),
        lambda s: s.exists("ws/a.txt"),
        lambda s: s.size("ws/a.txt"),
        lambda s: s.open("ws/a.txt"),
    ],
    ids=["field-delete", "field-save", "save", "delete", "exists", "size", "open"],
)
def test_inherited_django_storages_path_fails_before_any_s3_call(call):
    """These methods do not know the prefix, so they must never reach the store."""
    # The inherited code builds its own client, so watch every botocore request.
    with store_env("plane/"), patch.object(BaseClient, "_make_api_call") as api_call:
        with pytest.raises(AttributeError):
            call(S3Storage())

    api_call.assert_not_called()


@pytest.fixture
def export_history(workspace, create_user):
    return ExporterHistory.objects.create(workspace=workspace, initiated_by=create_user, provider="csv")


@pytest.mark.unit
@pytest.mark.django_db
@pytest.mark.parametrize("use_minio", [True, False])
@pytest.mark.parametrize("prefix", ["plane/", ""])
def test_export_upload_and_link_use_the_prefix_and_the_row_keeps_the_plain_key(
    settings, export_history, use_minio, prefix
):
    settings.USE_MINIO = use_minio
    settings.AWS_S3_CUSTOM_DOMAIN = "store.example/uploads"
    settings.AWS_S3_URL_PROTOCOL = "http:"
    client = RecordingS3()
    with store_env(prefix), patch("plane.bgtasks.export_task.boto3") as boto3:
        boto3.client.return_value = client
        upload_to_s3(io.BytesIO(b"zip"), export_history.workspace_id, export_history.token, "test-workspace")

    export_history.refresh_from_db()
    assert not export_history.key.startswith("plane/")
    assert client.keys == [prefix + export_history.key] * 2


@pytest.mark.unit
@pytest.mark.django_db
@pytest.mark.parametrize("use_minio", [True, False])
@pytest.mark.parametrize("prefix, key", PREFIXES)
def test_expired_export_deletes_the_prefixed_object(settings, export_history, use_minio, prefix, key):
    settings.USE_MINIO = use_minio
    ExporterHistory.objects.filter(pk=export_history.pk).update(
        key="ws/a.txt", url="http://store.example/signed", created_at=timezone.now() - timedelta(days=9)
    )
    client = RecordingS3()
    with store_env(prefix), patch("plane.bgtasks.exporter_expired_task.boto3") as boto3:
        boto3.client.return_value = client
        delete_old_s3_link()

    export_history.refresh_from_db()
    assert client.keys == [key]
    assert export_history.url is None
    assert export_history.key == "ws/a.txt"


@pytest.mark.unit
@pytest.mark.django_db
@pytest.mark.parametrize("endpoint, sent", [("http://store.example", "http://store.example"), ("", None), (None, None)])
def test_expired_export_client_talks_to_the_configured_endpoint(settings, endpoint, sent):
    settings.USE_MINIO = False
    settings.AWS_S3_ENDPOINT_URL = endpoint
    settings.AWS_REGION = "eu-test-1"
    with patch("plane.bgtasks.exporter_expired_task.boto3") as boto3:
        delete_old_s3_link()

    kwargs = boto3.client.call_args.kwargs
    assert kwargs["endpoint_url"] == sent
    assert kwargs["region_name"] == "eu-test-1"


def _bucket_error(code):
    return ClientError({"Error": {"Code": code, "Message": "x"}}, "HeadBucket")


@pytest.mark.unit
@pytest.mark.parametrize("code", ["404", "403"])
def test_create_bucket_never_creates_a_bucket_on_a_shared_store(code):
    out = io.StringIO()
    with store_env("plane/"), patch("plane.db.management.commands.create_bucket.boto3") as boto3:
        client = boto3.client.return_value
        client.head_bucket.side_effect = _bucket_error(code)
        call_command("create_bucket", stdout=out)

    client.create_bucket.assert_not_called()
    assert "test-bucket" not in out.getvalue()
    assert out.getvalue().strip()


@pytest.mark.unit
def test_create_bucket_reports_a_present_shared_bucket_without_its_name():
    out = io.StringIO()
    with store_env("plane/"), patch("plane.db.management.commands.create_bucket.boto3"):
        call_command("create_bucket", stdout=out)

    assert "exists" in out.getvalue()
    assert "test-bucket" not in out.getvalue()


@pytest.mark.unit
def test_create_bucket_still_creates_the_minio_bucket():
    with patch.dict(os.environ, {**STORE_ENV, "USE_MINIO": "1"}, clear=True):
        with patch("plane.db.management.commands.create_bucket.boto3") as boto3:
            client = boto3.client.return_value
            client.head_bucket.side_effect = _bucket_error("404")
            call_command("create_bucket", stdout=io.StringIO())

    client.create_bucket.assert_called_once_with(Bucket="test-bucket")


@pytest.mark.unit
@pytest.mark.parametrize("minio_env", [{"USE_MINIO": "0"}, {}], ids=["off", "unset"])
def test_update_bucket_refuses_a_shared_store_before_any_s3_call(minio_env):
    env = {name: value for name, value in STORE_ENV.items() if name != "USE_MINIO"}
    with patch.dict(os.environ, {**env, **minio_env}, clear=True):
        with patch("plane.db.management.commands.update_bucket.boto3") as boto3:
            with pytest.raises(CommandError):
                call_command("update_bucket", stdout=io.StringIO())

    boto3.client.assert_not_called()
