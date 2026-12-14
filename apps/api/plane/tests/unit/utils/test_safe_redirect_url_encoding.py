# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from urllib.parse import parse_qs, urlsplit

import pytest

from plane.utils.path_validator import get_safe_redirect_url

BASE_URL = "http://localhost:3000"


@pytest.fixture(autouse=True)
def _allow_base_host(settings):
    settings.WEB_URL = BASE_URL
    settings.APP_BASE_URL = BASE_URL


@pytest.mark.unit
class TestSafeRedirectUrlEncoding:
    def test_path_with_a_query_stays_in_the_next_path_parameter(self):
        url = get_safe_redirect_url(BASE_URL, "/device?code=ABCD-EFGH", {"error_code": "5000"})

        query = parse_qs(urlsplit(url).query)
        assert query["next_path"] == ["/device?code=ABCD-EFGH"]
        assert query["error_code"] == ["5000"]

    def test_query_separators_of_the_path_are_encoded(self):
        url = get_safe_redirect_url(BASE_URL, "/device?code=ABCD-EFGH&x=1")

        assert url == f"{BASE_URL}/?next_path=/device%3Fcode%3DABCD-EFGH%26x%3D1"

    def test_plain_path_is_unchanged(self):
        url = get_safe_redirect_url(BASE_URL, "/workspace/projects")

        assert url == f"{BASE_URL}/?next_path=/workspace/projects"

    def test_off_site_target_stays_on_the_base_host(self):
        url = get_safe_redirect_url(BASE_URL, "//evil.example/x")

        assert url.startswith(f"{BASE_URL}/")
        assert "evil.example" not in url
