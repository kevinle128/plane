# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import logging
import time
import uuid
from urllib.parse import parse_qs, quote, urlparse

import pytest
from django.core.cache import cache
from django.test import Client
from django.urls import reverse
from django.utils import timezone as django_timezone

from plane.authentication.adapter.error import AUTHENTICATION_ERROR_CODES
from plane.db.models import Account, User
from plane.license.models import Instance
from plane.tests.vtc_ticket_helpers import vtc_monkeypatch  # noqa: F401 - fixture used by the override below
from plane.tests.vtc_ticket_helpers import fresh_ticket, set_vtc_env

NONCE = "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6"
PROVIDER_ERROR = str(AUTHENTICATION_ERROR_CODES["VTC_SSO_PROVIDER_ERROR"])
NOT_CONFIGURED = str(AUTHENTICATION_ERROR_CODES["VTC_SSO_NOT_CONFIGURED"])
CONTINUE_URL = "http://testserver/auth/vtc/continue/"


@pytest.fixture
def monkeypatch(vtc_monkeypatch):  # noqa: F811
    """Every environment change in these tests also clears the memoized VTC settings."""
    return vtc_monkeypatch


@pytest.fixture(autouse=True)
def vtc_env(monkeypatch):
    set_vtc_env(monkeypatch)
    cache.delete_pattern("vtc_sso:*")
    yield
    cache.delete_pattern("vtc_sso:*")


@pytest.fixture
def instance(db):
    return Instance.objects.update_or_create(
        id=Instance.objects.first().id if Instance.objects.exists() else uuid.uuid4(),
        defaults={
            "instance_name": "Test Instance",
            "instance_id": str(uuid.uuid4()),
            "current_version": "1.0.0",
            "domain": "http://localhost:8000",
            "last_checked_at": django_timezone.now(),
            "is_setup_done": True,
        },
    )[0]


def client_with_nonce(nonce=NONCE, issued_at=None):
    client = Client(HTTP_USER_AGENT="Mozilla/5.0 test")
    session = client.session
    session["host"] = "http://localhost"
    if nonce is not None:
        session["vtc_sso_nonce"] = {"n": nonce, "at": time.time() if issued_at is None else issued_at}
    session.save()
    return client


def echoed_url(nonce=NONCE, base=CONTINUE_URL):
    return f"{base}?n={nonce}"


def params(ud, **overrides):
    values = {"r": "1", "ud": ud, "url": echoed_url()}
    values.update(overrides)
    return {key: value for key, value in values.items() if value is not None}


def assert_refused(response, client, ud):
    assert response.status_code == 302
    query = parse_qs(urlparse(response["Location"]).query)
    assert query["error_code"] == [PROVIDER_ERROR]
    assert ud not in response["Location"]
    assert "_auth_user_id" not in client.session
    assert response["Cache-Control"] == "no-store"
    assert response["Referrer-Policy"] == "no-referrer"


@pytest.mark.contract
@pytest.mark.django_db
class TestVtcSsoStart:
    def test_redirects_to_the_sso_and_stores_the_nonce(self, instance):
        client = Client()

        response = client.get(reverse("vtc-initiate"), {"next_path": "/acme"})

        assert response.status_code == 302
        nonce = client.session["vtc_sso_nonce"]["n"]
        assert len(nonce) == 32
        assert abs(client.session["vtc_sso_nonce"]["at"] - time.time()) < 30
        assert client.session["next_path"] == "/acme"
        assert response["Location"] == (
            "https://sso.example.test/sso/Login/?id=566618"
            f"&url={quote(f'{CONTINUE_URL}?n={nonce}', safe='')}"
            f"&continue={quote(CONTINUE_URL, safe='')}"
            "&m=1"
        )
        assert response["Cache-Control"] == "no-store"
        assert response["Referrer-Policy"] == "no-referrer"

    def test_every_start_uses_a_new_nonce(self, instance):
        client = Client()
        client.get(reverse("vtc-initiate"))
        first = client.session["vtc_sso_nonce"]["n"]
        client.get(reverse("vtc-initiate"))
        assert client.session["vtc_sso_nonce"]["n"] != first

    def test_not_configured_redirects_with_the_not_configured_error(self, instance, monkeypatch):
        monkeypatch.delenv("VTC_SSO_PRIVATE_KEY")
        client = Client()

        response = client.get(reverse("vtc-initiate"))

        assert response.status_code == 302
        assert parse_qs(urlparse(response["Location"]).query)["error_code"] == [NOT_CONFIGURED]
        assert "vtc_sso_nonce" not in client.session
        assert response["Cache-Control"] == "no-store"

    def test_instance_not_set_up_is_refused(self, db):
        Instance.objects.all().delete()
        response = Client().get(reverse("vtc-initiate"))
        assert response.status_code == 302
        assert parse_qs(urlparse(response["Location"]).query)["error_code"] == [
            str(AUTHENTICATION_ERROR_CODES["INSTANCE_NOT_CONFIGURED"])
        ]


@pytest.mark.contract
@pytest.mark.django_db
class TestVtcSsoContinue:
    def test_good_ticket_signs_the_user_in(self, instance):
        ud, user_id = fresh_ticket("sso.user@vtc.vn")
        client = client_with_nonce()

        response = client.get(reverse("vtc-continue"), params(ud))

        assert response.status_code == 302
        assert "error_code" not in response["Location"]
        assert ud not in response["Location"]
        assert response["Cache-Control"] == "no-store"
        assert response["Referrer-Policy"] == "no-referrer"
        user = User.objects.get(email="sso.user@vtc.vn")
        assert client.session["_auth_user_id"] == str(user.id)
        assert user.last_login_medium == "vtc"
        assert Account.objects.get(provider="vtc", provider_account_id=user_id).user_id == user.id
        # The nonce works once.
        assert "vtc_sso_nonce" not in client.session

    def test_signing_in_again_opens_the_same_user(self, instance):
        ud, user_id = fresh_ticket("again@vtc.vn", age_seconds=5)
        first = client_with_nonce()
        first.get(reverse("vtc-continue"), params(ud))
        ud2, _ = fresh_ticket("again@vtc.vn", user_id=user_id)
        second = client_with_nonce()

        second.get(reverse("vtc-continue"), params(ud2))

        assert second.session["_auth_user_id"] == first.session["_auth_user_id"]
        assert User.objects.filter(email="again@vtc.vn").count() == 1

    def test_nonce_in_a_direct_parameter_is_used_when_the_sso_sends_no_url(self, instance):
        ud, _ = fresh_ticket("direct@vtc.vn")
        client = client_with_nonce()
        response = client.get(reverse("vtc-continue"), params(ud, url=None, n=NONCE))
        assert "error_code" not in response["Location"]
        assert "_auth_user_id" in client.session

    def test_replayed_ticket_is_refused(self, instance):
        ud, _ = fresh_ticket("replayed@vtc.vn")
        client_with_nonce().get(reverse("vtc-continue"), params(ud))
        client = client_with_nonce()

        assert_refused(client.get(reverse("vtc-continue"), params(ud)), client, ud)

    def test_stale_ticket_is_refused(self, instance):
        ud, _ = fresh_ticket("stale@vtc.vn", age_seconds=3600)
        client = client_with_nonce()
        assert_refused(client.get(reverse("vtc-continue"), params(ud)), client, ud)
        assert not User.objects.filter(email="stale@vtc.vn").exists()

    def test_failed_sso_result_is_refused(self, instance):
        ud, _ = fresh_ticket("failed@vtc.vn")
        client = client_with_nonce()
        assert_refused(client.get(reverse("vtc-continue"), params(ud, r="0")), client, ud)

    def test_missing_ticket_is_refused(self, instance):
        client = client_with_nonce()
        response = client.get(reverse("vtc-continue"), params(None))
        assert response.status_code == 302
        assert parse_qs(urlparse(response["Location"]).query)["error_code"] == [PROVIDER_ERROR]

    @pytest.mark.parametrize(
        "case",
        [
            "wrong_nonce",
            "no_session_nonce",
            "expired_nonce",
            "foreign_host",
            "foreign_path",
            "no_nonce_at_all",
            "two_nonces",
        ],
    )
    def test_bad_nonce_is_refused_before_the_ticket_is_used(self, instance, case):
        ud, user_id = fresh_ticket("nonce@vtc.vn")
        client = client_with_nonce()
        query = params(ud)
        if case == "wrong_nonce":
            query["url"] = echoed_url("Z" * 32)
        elif case == "no_session_nonce":
            client = client_with_nonce(nonce=None)
        elif case == "expired_nonce":
            client = client_with_nonce(issued_at=time.time() - 601)
        elif case == "foreign_host":
            query["url"] = echoed_url(base="http://evil.example/auth/vtc/continue/")
        elif case == "foreign_path":
            query["url"] = echoed_url(base="http://testserver/other/")
        elif case == "no_nonce_at_all":
            query.pop("url")
        elif case == "two_nonces":
            query["url"] = f"{CONTINUE_URL}?n={NONCE}&n={NONCE}"

        assert_refused(client.get(reverse("vtc-continue"), query), client, ud)

        # The ticket was not used up: with a good nonce it still signs in.
        retry = client_with_nonce()
        retry.get(reverse("vtc-continue"), params(ud))
        assert "_auth_user_id" in retry.session
        assert Account.objects.filter(provider="vtc", provider_account_id=user_id).exists()

    @pytest.mark.parametrize(
        "base",
        [
            "http://TESTSERVER/auth/vtc/continue/",
            "http://testserver:80/auth/vtc/continue/",
            "HTTP://TestServer:80/auth/vtc/continue/",
        ],
        ids=["uppercase-host", "explicit-default-port", "mixed-case-scheme-and-host"],
    )
    def test_echoed_url_is_compared_by_scheme_host_port_and_path(self, instance, base):
        ud, _ = fresh_ticket("spelling@vtc.vn")
        client = client_with_nonce()
        response = client.get(reverse("vtc-continue"), params(ud, url=echoed_url(base=base)))
        assert "error_code" not in response["Location"]
        assert "_auth_user_id" in client.session

    @pytest.mark.parametrize(
        "base",
        [
            "http://testserver:8000/auth/vtc/continue/",
            "https://testserver/auth/vtc/continue/",
            "http://testserver:bad/auth/vtc/continue/",
        ],
        ids=["other-port", "other-scheme", "malformed-port"],
    )
    def test_echoed_url_with_another_port_or_scheme_is_refused(self, instance, base):
        ud, _ = fresh_ticket("port@vtc.vn")
        client = client_with_nonce()
        assert_refused(client.get(reverse("vtc-continue"), params(ud, url=echoed_url(base=base))), client, ud)

    def test_nonce_cannot_be_used_twice(self, instance):
        ud, _ = fresh_ticket("twice@vtc.vn")
        client = client_with_nonce()
        client.get(reverse("vtc-continue"), params(ud))
        second_ud, _ = fresh_ticket("twice@vtc.vn", age_seconds=2)
        client.logout()
        assert_refused(client.get(reverse("vtc-continue"), params(second_ud)), client, second_ud)

    def test_url_parameter_wins_over_a_direct_nonce(self, instance):
        ud, _ = fresh_ticket("both@vtc.vn")
        client = client_with_nonce()
        query = params(ud, url=echoed_url("Z" * 32), n=NONCE)
        assert_refused(client.get(reverse("vtc-continue"), query), client, ud)

    def test_not_configured_is_refused(self, instance, monkeypatch):
        monkeypatch.delenv("VTC_SSO_SERVICE_ID")
        ud, _ = fresh_ticket("off@vtc.vn")
        client = client_with_nonce()
        response = client.get(reverse("vtc-continue"), params(ud))
        assert parse_qs(urlparse(response["Location"]).query)["error_code"] == [NOT_CONFIGURED]
        assert "_auth_user_id" not in client.session

    def test_signup_disabled_refuses_a_new_user(self, instance, monkeypatch):
        monkeypatch.setenv("ENABLE_SIGNUP", "0")
        ud, _ = fresh_ticket("closed@vtc.vn")
        client = client_with_nonce()
        response = client.get(reverse("vtc-continue"), params(ud))
        assert parse_qs(urlparse(response["Location"]).query)["error_code"] == [
            str(AUTHENTICATION_ERROR_CODES["SIGNUP_DISABLED"])
        ]
        assert "_auth_user_id" not in client.session

    def test_ticket_stays_out_of_the_request_log(self, instance, caplog):
        ud, _ = fresh_ticket("logged@vtc.vn")
        caplog.set_level(logging.INFO, logger="plane.api.request")
        client_with_nonce().get(reverse("vtc-continue"), params(ud))
        text = "\n".join(r.getMessage() for r in caplog.records)
        assert "/auth/vtc/continue/ 302" in text
        assert ud not in text
        assert "ud=" not in text


@pytest.mark.contract
@pytest.mark.django_db
class TestVtcFlagInInstanceConfig:
    def flag(self, client):
        response = client.get("/api/instances/")
        assert response.status_code == 200
        return response.json()["config"]["is_vtc_enabled"]

    def test_flag_is_true_only_when_the_three_required_values_are_set(self, instance, monkeypatch):
        client = Client()
        cache.clear()
        assert self.flag(client) is True
        for name in ("VTC_SSO_BASE_URL", "VTC_SSO_SERVICE_ID", "VTC_SSO_PRIVATE_KEY"):
            monkeypatch.setenv(name, "")
            assert self.flag(client) is False
            set_vtc_env(monkeypatch)
        assert self.flag(client) is True

    def test_flag_is_false_without_any_vtc_variable(self, instance, monkeypatch):
        for name in (
            "VTC_SSO_BASE_URL",
            "VTC_SSO_SERVICE_ID",
            "VTC_SSO_PRIVATE_KEY",
            "VTC_SSO_SUCCESS_STATE",
            "VTC_SSO_LOGIN_MAX_AGE_SECONDS",
            "VTC_SSO_LOCAL_UTC_OFFSET_MINUTES",
        ):
            monkeypatch.delenv(name, raising=False)
        cache.clear()
        client = Client()
        assert self.flag(client) is False
        # The other flags keep their shape.
        config = client.get("/api/instances/").json()["config"]
        assert "is_gitlab_enabled" in config

    def test_flag_follows_the_environment_through_the_response_cache(self, instance, monkeypatch, settings):
        # cache_response stores entries only when DEBUG is off.
        settings.DEBUG = False
        client = Client()
        cache.clear()
        assert self.flag(client) is True
        assert cache.get("/api/instances/") is not None
        monkeypatch.delenv("VTC_SSO_PRIVATE_KEY")
        assert self.flag(client) is False
        set_vtc_env(monkeypatch)
        assert self.flag(client) is True

    def test_invalid_value_turns_the_login_off(self, instance, monkeypatch):
        monkeypatch.setenv("VTC_SSO_LOGIN_MAX_AGE_SECONDS", "5")
        cache.clear()
        assert self.flag(Client()) is False
