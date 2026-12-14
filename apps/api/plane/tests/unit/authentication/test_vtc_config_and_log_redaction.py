# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import logging
from unittest.mock import MagicMock

import pytest

from plane.authentication.provider.vtc.config import load_vtc_config
from plane.middleware.logger import RequestLoggerMiddleware
from plane.tests.vtc_ticket_helpers import FAKE_PRIVATE_KEY, set_vtc_env
from plane.tests.vtc_ticket_helpers import vtc_monkeypatch  # noqa: F401 - fixture used by the override below
from plane.utils.logging import RedactTicketQueryFilter, loggable_path


@pytest.fixture
def monkeypatch(vtc_monkeypatch):  # noqa: F811
    """Every environment change in these tests also clears the memoized VTC settings."""
    return vtc_monkeypatch


@pytest.mark.unit
class TestVtcConfig:
    def test_loads_the_values_and_cleans_the_base_url(self, monkeypatch):
        set_vtc_env(monkeypatch, VTC_SSO_BASE_URL="https://sso.example.test/sso//")
        config = load_vtc_config()
        assert config.base_url == "https://sso.example.test/sso"
        assert config.service_id == "566618"
        assert config.private_key == FAKE_PRIVATE_KEY
        assert (config.success_state, config.login_max_age_seconds, config.local_utc_offset_minutes) == ("1", 300, 420)

    def test_optional_values_fall_back_to_defaults_when_empty(self, monkeypatch):
        set_vtc_env(
            monkeypatch,
            VTC_SSO_SUCCESS_STATE="",
            VTC_SSO_LOGIN_MAX_AGE_SECONDS="",
            VTC_SSO_LOCAL_UTC_OFFSET_MINUTES="",
        )
        config = load_vtc_config()
        assert (config.success_state, config.login_max_age_seconds, config.local_utc_offset_minutes) == ("1", 300, 420)

    @pytest.mark.parametrize("name", ["VTC_SSO_BASE_URL", "VTC_SSO_SERVICE_ID", "VTC_SSO_PRIVATE_KEY"])
    @pytest.mark.parametrize("value", ["", "   "])
    def test_missing_required_value_means_not_configured(self, monkeypatch, name, value):
        set_vtc_env(monkeypatch, **{name: value})
        assert load_vtc_config() is None

    @pytest.mark.parametrize(
        "name,value",
        [
            ("VTC_SSO_BASE_URL", "http://sso.example.test/sso"),
            ("VTC_SSO_BASE_URL", "ftp://sso.example.test"),
            ("VTC_SSO_BASE_URL", "https://sso.example.test/sso?x=1"),
            ("VTC_SSO_BASE_URL", "https://sso.example.test/sso#top"),
            ("VTC_SSO_BASE_URL", "https://user:pw@sso.example.test/sso"),
            ("VTC_SSO_BASE_URL", "not a url"),
            ("VTC_SSO_SERVICE_ID", "bad id"),
            ("VTC_SSO_SERVICE_ID", "x" * 65),
            ("VTC_SSO_SUCCESS_STATE", "x" * 65),
            ("VTC_SSO_LOGIN_MAX_AGE_SECONDS", "29"),
            ("VTC_SSO_LOGIN_MAX_AGE_SECONDS", "3601"),
            ("VTC_SSO_LOGIN_MAX_AGE_SECONDS", "abc"),
            ("VTC_SSO_LOCAL_UTC_OFFSET_MINUTES", "841"),
            ("VTC_SSO_LOCAL_UTC_OFFSET_MINUTES", "7h"),
        ],
    )
    def test_invalid_value_turns_the_login_off_without_logging_the_value(self, monkeypatch, caplog, name, value):
        set_vtc_env(monkeypatch, **{name: value})
        caplog.set_level(logging.INFO, logger="plane.authentication")
        assert load_vtc_config() is None
        assert name in caplog.text
        assert FAKE_PRIVATE_KEY not in caplog.text
        assert value.strip() == "" or value not in caplog.text

    def test_local_http_is_allowed_for_local_hosts_only(self, monkeypatch):
        set_vtc_env(monkeypatch, VTC_SSO_BASE_URL="http://localhost:9000/sso")
        assert load_vtc_config().base_url == "http://localhost:9000/sso"
        set_vtc_env(monkeypatch, VTC_SSO_BASE_URL="http://127.0.0.1/sso")
        assert load_vtc_config() is not None

    def test_settings_are_memoized_and_an_invalid_value_is_logged_once(self, monkeypatch, caplog):
        set_vtc_env(monkeypatch, VTC_SSO_LOGIN_MAX_AGE_SECONDS="5")
        caplog.set_level(logging.INFO, logger="plane.authentication")
        assert load_vtc_config() is None
        assert load_vtc_config() is None
        assert caplog.text.count("vtc_sso_config_invalid") == 1
        # A change in the environment is seen only after the cache is cleared, as after a restart.
        monkeypatch.setenv("VTC_SSO_LOGIN_MAX_AGE_SECONDS", "300")
        assert load_vtc_config() is not None

    def test_offset_may_be_negative(self, monkeypatch):
        set_vtc_env(monkeypatch, VTC_SSO_LOCAL_UTC_OFFSET_MINUTES="-300")
        assert load_vtc_config().local_utc_offset_minutes == -300


@pytest.mark.unit
class TestTicketQueryRedaction:
    UD = "QAdv/AmTMC/HuZ/DtgFouhHfizxRZatrdPJFKT1PVn06WlK9nsO8wRAGA5qTeC1G"

    def access_record(self, target):
        return logging.LogRecord(
            "uvicorn.access",
            logging.INFO,
            "",
            0,
            '%s - "%s %s HTTP/%s" %d',
            ("1.2.3.4:5", "GET", target, "1.1", 302),
            None,
        )

    def test_access_log_drops_the_query_of_the_vtc_return_path(self):
        record = self.access_record(f"/auth/vtc/continue/?r=1&ud={self.UD}&url=x")
        assert RedactTicketQueryFilter().filter(record) is True
        text = record.getMessage()
        assert "/auth/vtc/continue/ HTTP/1.1" in text
        assert self.UD not in text
        assert "?" not in text

    def test_access_log_keeps_other_paths_unchanged(self):
        record = self.access_record("/api/instances/?a=1")
        RedactTicketQueryFilter().filter(record)
        assert "/api/instances/?a=1" in record.getMessage()

    def test_access_log_keeps_a_similar_path_unchanged(self):
        record = self.access_record("/auth/vtc/continue/extra?a=1")
        RedactTicketQueryFilter().filter(record)
        assert "?a=1" in record.getMessage()

    def test_filter_tolerates_records_without_a_request_target(self):
        record = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, "plain text", None, None)
        assert RedactTicketQueryFilter().filter(record) is True
        assert record.getMessage() == "plain text"

    @pytest.mark.parametrize("path", ["/auth/vtc/continue", "/auth/vtc/continue/"])
    def test_access_log_drops_the_query_with_or_without_the_trailing_slash(self, path):
        record = self.access_record(f"{path}?ud={self.UD}")
        RedactTicketQueryFilter().filter(record)
        assert self.UD not in record.getMessage()
        assert f"GET {path} HTTP" in record.getMessage()

    def test_loggable_path_without_the_trailing_slash(self):
        assert loggable_path("/auth/vtc/continue", "/auth/vtc/continue?ud=x") == "/auth/vtc/continue"

    def test_loggable_path(self):
        assert loggable_path("/auth/vtc/continue/", "/auth/vtc/continue/?ud=x") == "/auth/vtc/continue/"
        assert loggable_path("/api/x/", "/api/x/?a=1") == "/api/x/?a=1"

    def test_request_logger_writes_the_path_without_the_query(self, caplog, rf):
        request = rf.get("/auth/vtc/continue/", {"ud": self.UD, "r": "1"})
        request.user = MagicMock(is_authenticated=False)
        response = MagicMock(status_code=302)
        caplog.set_level(logging.INFO, logger="plane.api.request")
        RequestLoggerMiddleware(lambda _request: response)(request)
        assert self.UD not in caplog.text
        assert "GET /auth/vtc/continue/ 302" in caplog.text
