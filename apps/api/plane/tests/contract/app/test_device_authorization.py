# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Contract tests for the device sign-in grant (start, confirm, poll, revoke)."""

import logging
from datetime import datetime, timedelta, timezone as dt_timezone
from unittest.mock import patch

import pytest
from django.core.cache import cache
from freezegun import freeze_time
from rest_framework import status
from rest_framework.test import APIClient

from plane.authentication.views import device as device_views
from plane.db.models import APIToken, DeviceAuthorization

START_URL = "/auth/device/start/"
TOKEN_URL = "/auth/device/token/"
CONFIRM_URL = "/auth/device/confirm/"
REVOKE_URL = "/auth/device/revoke/"
LOOKUP_URL = "/auth/device/"
ORIGIN = {"HTTP_ORIGIN": "http://testserver"}


def _clear_device_throttle_keys():
    cache.delete_pattern("throttle_device_*")
    cache.delete_pattern("api_key:*")


@pytest.fixture(autouse=True)
def _reset_device_throttle_cache():
    _clear_device_throttle_keys()
    yield
    _clear_device_throttle_keys()


@pytest.fixture
def anon_client():
    return APIClient()


def now_utc():
    return datetime.now(dt_timezone.utc)


def start_grant(client):
    response = client.post(START_URL, {"client_name": "Paseo"}, format="json")
    assert response.status_code == status.HTTP_200_OK, response.content
    return response.json()


def poll(client, device_code):
    return client.post(TOKEN_URL, {"device_code": device_code}, format="json")


def confirm(client, code, action="connect", **extra):
    return client.post(CONFIRM_URL, {"code": code, "action": action}, format="json", **{**ORIGIN, **extra})


@pytest.mark.contract
class TestDeviceStart:
    @pytest.mark.django_db
    def test_start_returns_codes_and_verification_uri(self, anon_client):
        body = start_grant(anon_client)

        assert set(body) == {
            "device_code",
            "user_code",
            "verification_uri",
            "verification_uri_complete",
            "interval",
            "expires_in",
        }
        assert body["interval"] == 5
        assert body["expires_in"] == 600
        assert len(body["user_code"]) == 9 and body["user_code"][4] == "-"
        assert body["verification_uri"].endswith("/device")
        assert body["verification_uri_complete"] == f"{body['verification_uri']}?code={body['user_code']}"

    @pytest.mark.django_db
    def test_start_stores_only_the_hash_of_the_device_code(self, anon_client):
        body = start_grant(anon_client)

        grant = DeviceAuthorization.objects.get()
        assert grant.device_code_hash == device_views.hash_device_code(body["device_code"])
        for row in DeviceAuthorization.objects.values():
            assert body["device_code"] not in [str(value) for value in row.values()]

    @pytest.mark.django_db
    def test_start_rejects_a_client_name_that_is_too_long(self, anon_client):
        response = anon_client.post(START_URL, {"client_name": "x" * 65}, format="json")

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert response.json() == {"error": "invalid_request"}

    @pytest.mark.django_db
    def test_start_without_a_body_uses_the_default_client_name(self, anon_client):
        response = anon_client.post(START_URL, format="json")

        assert response.status_code == status.HTTP_200_OK
        assert DeviceAuthorization.objects.get().client_name == "Paseo"

    @pytest.mark.django_db
    def test_user_code_collision_gets_a_new_code(self, anon_client):
        first = start_grant(anon_client)
        replacement = "BCDF-GHJK"

        with patch.object(device_views, "generate_user_code", side_effect=[first["user_code"], replacement]):
            second = start_grant(anon_client)

        assert second["user_code"] == replacement
        assert DeviceAuthorization.objects.count() == 2

    @pytest.mark.django_db
    def test_start_gives_up_after_repeated_collisions(self, anon_client):
        first = start_grant(anon_client)

        with patch.object(device_views, "generate_user_code", return_value=first["user_code"]):
            response = anon_client.post(START_URL, {}, format="json")

        assert response.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
        assert DeviceAuthorization.objects.count() == 1


@pytest.mark.contract
class TestDevicePoll:
    @pytest.mark.django_db
    def test_poll_before_connect_is_pending(self, anon_client):
        grant = start_grant(anon_client)

        response = poll(anon_client, grant["device_code"])

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert response.json() == {"error": "authorization_pending"}

    @pytest.mark.django_db
    def test_unknown_or_missing_device_code_is_invalid_grant(self, anon_client):
        assert poll(anon_client, "nope").json() == {"error": "invalid_grant"}
        assert anon_client.post(TOKEN_URL, format="json").json() == {"error": "invalid_grant"}
        assert anon_client.post(TOKEN_URL, ["x"], format="json").json() == {"error": "invalid_grant"}

    @pytest.mark.django_db
    def test_early_poll_gets_slow_down_and_the_interval_grows(self, anon_client):
        grant = start_grant(anon_client)
        start = now_utc()

        with freeze_time(start):
            assert poll(anon_client, grant["device_code"]).json() == {"error": "authorization_pending"}
        with freeze_time(start + timedelta(seconds=1)):
            response = poll(anon_client, grant["device_code"])
            assert response.status_code == status.HTTP_400_BAD_REQUEST
            assert response.json() == {"error": "slow_down"}
        assert DeviceAuthorization.objects.get().interval == 10

        # The new interval (10 s) is respected: a poll 10 s later is accepted.
        with freeze_time(start + timedelta(seconds=11)):
            assert poll(anon_client, grant["device_code"]).json() == {"error": "authorization_pending"}

    @pytest.mark.django_db
    def test_poll_slightly_before_the_interval_is_accepted(self, anon_client):
        grant = start_grant(anon_client)
        start = now_utc()

        with freeze_time(start):
            poll(anon_client, grant["device_code"])
        with freeze_time(start + timedelta(seconds=4.5)):
            assert poll(anon_client, grant["device_code"]).json() == {"error": "authorization_pending"}

    @pytest.mark.django_db
    def test_connect_creates_no_token_and_the_first_poll_creates_one(self, anon_client, session_client, create_user):
        grant = start_grant(anon_client)
        start = now_utc()
        with freeze_time(start):
            poll(anon_client, grant["device_code"])

        with freeze_time(start + timedelta(seconds=1)):
            response = confirm(session_client, grant["user_code"])
        assert response.status_code == status.HTTP_200_OK
        assert response.json() == {"status": "approved"}
        assert not APIToken.objects.filter(label="Paseo (device)").exists()

        with freeze_time(start + timedelta(seconds=6)):
            redeemed = poll(anon_client, grant["device_code"])
        assert redeemed.status_code == status.HTTP_200_OK
        body = redeemed.json()
        assert body["status"] == "approved"
        assert body["token_type"] == "api_key"
        assert body["expires_at"] is None
        assert body["access_token"].startswith("plane_api_")
        assert body["user"] == {
            "id": str(create_user.id),
            "email": create_user.email,
            "display_name": create_user.display_name,
        }
        token = APIToken.objects.get(label="Paseo (device)")
        assert token.token == body["access_token"]
        assert token.user_id == create_user.id
        assert token.expired_at is None
        assert token.workspace_id is None

        with freeze_time(start + timedelta(seconds=12)):
            again = poll(anon_client, grant["device_code"])
        assert again.status_code == status.HTTP_400_BAD_REQUEST
        assert again.json() == {"error": "expired_token"}
        assert APIToken.objects.filter(label="Paseo (device)").count() == 1

    @pytest.mark.django_db
    def test_issued_token_works_on_the_api_and_revoke_ends_it(self, anon_client, session_client):
        grant = start_grant(anon_client)
        confirm(session_client, grant["user_code"])
        access_token = poll(anon_client, grant["device_code"]).json()["access_token"]

        key_client = APIClient()
        key_client.credentials(HTTP_X_API_KEY=access_token)
        assert key_client.get("/api/v1/users/me/").status_code == status.HTTP_200_OK

        revoked = key_client.post(REVOKE_URL)
        assert revoked.status_code == status.HTTP_204_NO_CONTENT

        after = key_client.get("/api/v1/users/me/")
        assert after.status_code == status.HTTP_401_UNAUTHORIZED
        assert APIToken.objects.get(token=access_token).is_active is False

    @pytest.mark.django_db
    def test_revoke_only_ends_the_token_that_made_the_call(self, anon_client, session_client, api_token):
        grant = start_grant(anon_client)
        confirm(session_client, grant["user_code"])
        poll(anon_client, grant["device_code"])

        # api_token is a second, unrelated token of the same user.
        key_client = APIClient()
        key_client.credentials(HTTP_X_API_KEY=api_token.token)
        response = key_client.post(REVOKE_URL)

        assert response.status_code == status.HTTP_204_NO_CONTENT
        api_token.refresh_from_db()
        assert api_token.is_active is False
        assert APIToken.objects.get(label="Paseo (device)").is_active is True

    @pytest.mark.django_db
    def test_revoke_works_after_the_shared_api_budget_is_used_up(self, anon_client, session_client):
        grant = start_grant(anon_client)
        confirm(session_client, grant["user_code"])
        access_token = poll(anon_client, grant["device_code"]).json()["access_token"]
        key_client = APIClient()
        key_client.credentials(HTTP_X_API_KEY=access_token)

        statuses = {key_client.get("/api/v1/users/me/").status_code for _ in range(70)}
        assert status.HTTP_429_TOO_MANY_REQUESTS in statuses

        assert key_client.post(REVOKE_URL).status_code == status.HTTP_204_NO_CONTENT
        assert APIToken.objects.get(token=access_token).is_active is False

    @pytest.mark.django_db
    def test_revoke_without_a_valid_key_is_401(self, anon_client):
        assert anon_client.post(REVOKE_URL).status_code == status.HTTP_401_UNAUTHORIZED
        anon_client.credentials(HTTP_X_API_KEY="unknown-key")
        assert anon_client.post(REVOKE_URL).status_code == status.HTTP_401_UNAUTHORIZED

    @pytest.mark.django_db
    def test_expired_approved_grant_is_not_redeemed(self, anon_client, session_client):
        grant = start_grant(anon_client)
        confirm(session_client, grant["user_code"])

        with freeze_time(now_utc() + timedelta(seconds=601)):
            response = poll(anon_client, grant["device_code"])

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert response.json() == {"error": "expired_token"}
        assert not APIToken.objects.filter(label="Paseo (device)").exists()

    @pytest.mark.django_db
    def test_abandoned_approved_grant_leaves_no_token(self, anon_client, session_client):
        grant = start_grant(anon_client)
        confirm(session_client, grant["user_code"])

        assert DeviceAuthorization.objects.get().status == "approved"
        assert not APIToken.objects.filter(label="Paseo (device)").exists()

    @pytest.mark.django_db
    def test_cancel_then_poll_is_access_denied(self, anon_client, session_client):
        grant = start_grant(anon_client)

        response = confirm(session_client, grant["user_code"], action="cancel")
        assert response.status_code == status.HTTP_200_OK
        assert response.json() == {"status": "denied"}

        polled = poll(anon_client, grant["device_code"])
        assert polled.status_code == status.HTTP_400_BAD_REQUEST
        assert polled.json() == {"error": "access_denied"}
        assert not APIToken.objects.filter(label="Paseo (device)").exists()

    @pytest.mark.django_db
    def test_expired_pending_grant_cannot_be_polled_or_confirmed(self, anon_client, session_client):
        grant = start_grant(anon_client)

        with freeze_time(now_utc() + timedelta(seconds=601)):
            polled = poll(anon_client, grant["device_code"])
            confirmed = confirm(session_client, grant["user_code"])

        assert polled.json() == {"error": "expired_token"}
        assert confirmed.status_code == status.HTTP_400_BAD_REQUEST
        assert confirmed.json() == {"error": "expired_token"}


@pytest.mark.contract
class TestDeviceVerification:
    @pytest.mark.django_db
    def test_lookup_reports_the_grant_status(self, anon_client, session_client):
        grant = start_grant(anon_client)

        pending = session_client.get(LOOKUP_URL, {"code": grant["user_code"]})
        assert pending.status_code == status.HTTP_200_OK
        assert pending.json() == {"user_code": grant["user_code"], "client_name": "Paseo", "status": "pending"}

        confirm(session_client, grant["user_code"])
        assert session_client.get(LOOKUP_URL, {"code": grant["user_code"]}).json()["status"] == "approved"

        with freeze_time(now_utc() + timedelta(seconds=601)):
            assert session_client.get(LOOKUP_URL, {"code": grant["user_code"]}).json()["status"] == "expired"

    @pytest.mark.django_db
    def test_lookup_accepts_lower_case_and_no_dash(self, anon_client, session_client):
        grant = start_grant(anon_client)
        compact = grant["user_code"].replace("-", "").lower()

        response = session_client.get(LOOKUP_URL, {"code": compact})

        assert response.status_code == status.HTTP_200_OK
        assert response.json()["user_code"] == grant["user_code"]

    @pytest.mark.django_db
    def test_unknown_or_malformed_code_is_not_found(self, session_client):
        for code in ("ZZZZ-ZZZZ", "abc", "AEIO-AEIO", ""):
            response = session_client.get(LOOKUP_URL, {"code": code})
            assert response.status_code == status.HTTP_404_NOT_FOUND
            assert response.json() == {"error": "not_found"}

    @pytest.mark.django_db
    def test_confirm_unknown_code_is_not_found(self, session_client):
        response = confirm(session_client, "ZZZZ-ZZZZ")

        assert response.status_code == status.HTTP_404_NOT_FOUND

    @pytest.mark.django_db
    def test_confirm_rejects_an_unknown_action(self, anon_client, session_client):
        grant = start_grant(anon_client)

        response = confirm(session_client, grant["user_code"], action="approve")

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert DeviceAuthorization.objects.get().status == "pending"

    @pytest.mark.django_db
    def test_a_second_confirm_does_not_change_an_approved_grant(self, anon_client, session_client):
        grant = start_grant(anon_client)
        confirm(session_client, grant["user_code"])

        response = confirm(session_client, grant["user_code"], action="cancel")

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert DeviceAuthorization.objects.get().status == "approved"


@pytest.mark.contract
class TestDeviceResponseHygiene:
    @pytest.mark.django_db
    def test_every_device_response_is_no_store(self, anon_client, session_client, api_token):
        grant = start_grant(anon_client)
        key_client = APIClient()
        key_client.credentials(HTTP_X_API_KEY=api_token.token)
        responses = [
            anon_client.post(START_URL, {}, format="json"),
            poll(anon_client, grant["device_code"]),
            poll(anon_client, "nope"),
            session_client.get(LOOKUP_URL, {"code": grant["user_code"]}),
            session_client.get(LOOKUP_URL, {"code": "ZZZZ-ZZZZ"}),
            confirm(session_client, grant["user_code"]),
            key_client.post(REVOKE_URL),
        ]

        for response in responses:
            assert response["Cache-Control"] == "no-store", response.request["PATH_INFO"]

    @pytest.mark.django_db
    def test_requests_with_an_api_key_are_not_written_to_the_api_log(self, anon_client):
        anon_client.credentials(HTTP_X_API_KEY="any-key")

        with patch("plane.middleware.logger.process_logs") as process_logs:
            grant = start_grant(anon_client)
            poll(anon_client, grant["device_code"])
            anon_client.get("/api/v1/users/me/")

        # Only the non-device request is logged.
        assert process_logs.delay.call_count == 1
        assert process_logs.delay.call_args.kwargs["log_data"]["path"] == "/api/v1/users/me/"

    @pytest.mark.django_db
    def test_request_log_line_holds_no_user_code(self, anon_client, session_client):
        grant = start_grant(anon_client)
        records = []

        class Collect(logging.Handler):
            def emit(self, record):
                records.append(record.getMessage())

        handler = Collect()
        logger = logging.getLogger("plane.api.request")
        logger.addHandler(handler)
        previous_level = logger.level
        logger.setLevel(logging.INFO)
        try:
            session_client.get(LOOKUP_URL, {"code": grant["user_code"]})
        finally:
            logger.removeHandler(handler)
            logger.setLevel(previous_level)

        assert any("GET /auth/device/" in line for line in records)
        assert not any(grant["user_code"] in line for line in records)


@pytest.mark.contract
class TestDeviceThrottles:
    @pytest.mark.django_db
    def test_eleventh_start_in_a_minute_is_throttled(self, anon_client):
        statuses = [anon_client.post(START_URL, {}, format="json").status_code for _ in range(11)]

        assert statuses[:10] == [status.HTTP_200_OK] * 10
        assert statuses[10] == status.HTTP_429_TOO_MANY_REQUESTS

    @pytest.mark.django_db
    def test_thirty_first_confirm_by_one_user_is_throttled(self, session_client):
        statuses = [confirm(session_client, "ZZZZ-ZZZZ").status_code for _ in range(31)]

        assert statuses[:30] == [status.HTTP_404_NOT_FOUND] * 30
        assert statuses[30] == status.HTTP_429_TOO_MANY_REQUESTS
