# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Upload limits derived from FILE_SIZE_LIMIT when the settings load."""

import os
import subprocess
import sys

import pytest


def load_limits(file_size_limit):
    """Import the settings in a fresh interpreter, as a server start does."""
    script = "from plane.settings import common as c; print(c.DATA_UPLOAD_MAX_MEMORY_SIZE, c.PROFILE_IMAGE_SIZE_LIMIT)"
    output = subprocess.run(
        [sys.executable, "-c", script],
        env={**os.environ, "FILE_SIZE_LIMIT": str(file_size_limit)},
        capture_output=True,
        check=True,
        text=True,
    ).stdout
    body_limit, profile_limit = output.split()[-2:]
    return int(body_limit), int(profile_limit)


@pytest.mark.unit
class TestUploadLimits:
    def test_large_file_limit_keeps_request_bodies_and_profile_images_small(self):
        assert load_limits(209715200) == (5242880, 5242880)

    def test_profile_images_never_exceed_a_smaller_file_limit(self):
        assert load_limits(1000000) == (5242880, 1000000)
