# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import logging
from unittest.mock import Mock, patch

import pytest
from django.http import HttpResponse
from django.test import RequestFactory

from plane.middleware.logger import APITokenLogMiddleware, RequestLoggerMiddleware
from plane.utils.log_redaction import REDACTED, RedactUrlFilter, redact_path, redact_query_string

SENTINEL = "SENTINELCODE"
DEVICE_CODE = "BCDF-GHJK"


@pytest.mark.unit
class TestRedaction:
    def test_code_and_remote_values_are_replaced(self):
        result = redact_query_string(f"code={SENTINEL}&remote=https%3A%2F%2Fu%3Atok%40github.com%2Fa%2Fb&page=2")

        assert SENTINEL not in result and "tok" not in result
        assert "page=2" in result
        assert f"code={REDACTED}" in result.replace("%5B", "[").replace("%5D", "]")

    def test_device_code_inside_next_path_is_replaced(self):
        result = redact_query_string(f"next_path=%2Fdevice%3Fcode%3D{DEVICE_CODE}")

        assert DEVICE_CODE not in result
        assert "next_path=/device" in result

    def test_other_paths_are_untouched(self):
        assert redact_query_string("next_path=%2Fworkspace%3Ftab%3D1&x=1") == "next_path=%2Fworkspace%3Ftab%3D1&x=1"
        assert redact_path("/api/v1/x/") == "/api/v1/x/"

    def test_access_log_filter_redacts_the_request_target(self):
        record = logging.LogRecord(
            "uvicorn.access",
            logging.INFO,
            __file__,
            1,
            '%s - "%s %s HTTP/%s" %d',
            ("1.2.3.4:5", "GET", f"/auth/github/?next_path=%2Fdevice%3Fcode%3D{DEVICE_CODE}", "1.1", 302),
            None,
        )

        assert RedactUrlFilter().filter(record) is True
        assert DEVICE_CODE not in record.getMessage()
        assert "/auth/github/" in record.getMessage()

    def test_access_log_filter_redacts_a_device_lookup(self):
        record = logging.LogRecord(
            "uvicorn.access",
            logging.INFO,
            __file__,
            1,
            '%s - "%s %s HTTP/%s" %d',
            ("1.2.3.4:5", "GET", f"/auth/device/?code={DEVICE_CODE}", "1.1", 200),
            None,
        )

        RedactUrlFilter().filter(record)

        assert DEVICE_CODE not in record.getMessage()


@pytest.mark.unit
class TestMiddlewareLogs:
    def test_request_log_redacts_code_inside_next_path(self):
        request = RequestFactory().get("/auth/github/", {"next_path": f"/device?code={DEVICE_CODE}"})
        request.user = Mock(is_authenticated=False)
        lines = []

        class Collect(logging.Handler):
            def emit(self, record):
                lines.append(record.getMessage())

        logger = logging.getLogger("plane.api.request")
        handler = Collect()
        logger.addHandler(handler)
        previous = logger.level
        logger.setLevel(logging.INFO)
        try:
            RequestLoggerMiddleware(Mock(return_value=HttpResponse(b"")))(request)
        finally:
            logger.removeHandler(handler)
            logger.setLevel(previous)

        assert any("/auth/github/" in line for line in lines)
        assert not any(DEVICE_CODE in line for line in lines)

    def test_api_token_log_redacts_the_remote_credentials(self):
        request = RequestFactory().get(
            "/api/v1/users/me/repository-projects/",
            {"remote": "https://user:SENTINELTOKEN@github.com/a/b.git"},
            HTTP_X_API_KEY="plane_api_x",
        )
        request.user = Mock(is_authenticated=False)

        with patch("plane.middleware.logger.process_logs") as process_logs:
            APITokenLogMiddleware(Mock()).process_request(request, HttpResponse(b"[]"), b"")

        logged = process_logs.delay.call_args.kwargs["log_data"]["query_params"]
        assert "SENTINELTOKEN" not in logged
