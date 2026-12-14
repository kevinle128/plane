# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import json

import pytest

from plane.extensions import signature
from plane.tests.extension_fixtures import WEBHOOK_SECRET, sign

pytestmark = pytest.mark.unit

BODY = json.dumps({"event": "session.upserted", "n": 1}).encode()


def test_good_signature_verifies():
    assert signature.verify(BODY, sign(BODY), WEBHOOK_SECRET) is True


def test_wrong_secret_fails():
    assert signature.verify(BODY, sign(BODY, "another-secret-value-0001"), WEBHOOK_SECRET) is False


def test_missing_prefix_fails():
    assert signature.verify(BODY, sign(BODY).removeprefix("sha256="), WEBHOOK_SECRET) is False


def test_upper_case_hex_fails():
    header = "sha256=" + sign(BODY).removeprefix("sha256=").upper()

    assert signature.verify(BODY, header, WEBHOOK_SECRET) is False


def test_empty_or_missing_header_fails():
    assert signature.verify(BODY, "", WEBHOOK_SECRET) is False
    assert signature.verify(BODY, None, WEBHOOK_SECRET) is False


def test_empty_secret_fails():
    assert signature.verify(BODY, sign(BODY, ""), "") is False


def test_body_serialized_again_with_other_spacing_fails():
    header = sign(BODY)
    respaced = json.dumps(json.loads(BODY), separators=(",", ":")).encode()

    assert respaced != BODY
    assert signature.verify(respaced, header, WEBHOOK_SECRET) is False


def test_non_ascii_header_does_not_raise():
    assert signature.verify(BODY, "sha256=éé", WEBHOOK_SECRET) is False
