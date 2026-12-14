# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import logging
from datetime import datetime, timezone
from unittest.mock import ANY, patch

import pytest
from django.core.cache import cache
from django.test import RequestFactory

from plane.authentication.adapter.error import AUTHENTICATION_ERROR_CODES, AuthenticationException
from plane.authentication.adapter.oauth import OauthAdapter
from plane.authentication.provider.vtc.provider import VtcSsoProvider
from plane.authentication.provider.vtc.replay_guard import replay_key
from plane.db.models import Account, User, WorkspaceMemberInvite
from plane.tests.vtc_ticket_helpers import vtc_monkeypatch  # noqa: F401 - fixture used by the override below
from plane.tests.vtc_ticket_helpers import (
    FAKE_PRIVATE_KEY,
    encode_ticket,
    fresh_ticket,
    login_time_text,
    set_vtc_env,
    unique_user_id,
)

PROVIDER_ERROR = AUTHENTICATION_ERROR_CODES["VTC_SSO_PROVIDER_ERROR"]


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
def auth_log(caplog):
    """Capture the authentication logger."""
    caplog.set_level(logging.INFO, logger="plane.authentication")
    yield caplog


def authenticate(ud, result="1"):
    request = RequestFactory().get("/auth/vtc/continue/", HTTP_USER_AGENT="Mozilla/5.0 test")
    return VtcSsoProvider(request=request, result=result, ud=ud).authenticate()


def refusal_reason(caplog):
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("vtc_sso_rejected")]
    assert len(lines) == 1
    return lines[0]


def assert_refused(ud, caplog, reason, result="1"):
    with pytest.raises(AuthenticationException) as info:
        authenticate(ud, result=result)
    assert info.value.error_code == PROVIDER_ERROR
    assert f"reason={reason} " in refusal_reason(caplog) + " "


@pytest.mark.unit
@pytest.mark.django_db
class TestVtcSsoLogin:
    def test_first_login_creates_the_user_and_the_account(self):
        ud, user_id = fresh_ticket("New.Person@VTC.vn")

        user = authenticate(ud)

        assert user.email == "new.person@vtc.vn"
        assert user.last_login_medium == "vtc"
        assert user.first_name == "new.person"
        assert user.is_email_verified is True
        account = Account.objects.get(provider="vtc", provider_account_id=user_id)
        assert account.user_id == user.id

    def test_second_login_opens_the_same_user_even_when_the_vtc_email_changed(self):
        ud, user_id = fresh_ticket("first@vtc.vn", age_seconds=5)
        first = authenticate(ud)

        ud2, _ = fresh_ticket("renamed@vtc.vn", user_id=user_id)
        second = authenticate(ud2)

        assert second.id == first.id
        assert second.email == "first@vtc.vn"
        assert User.objects.filter(email="renamed@vtc.vn").count() == 0
        assert Account.objects.filter(provider="vtc", provider_account_id=user_id).count() == 1

    def test_existing_user_with_the_same_email_gets_the_account(self):
        existing = User.objects.create(email="known@vtc.vn", username="known-user")
        ud, user_id = fresh_ticket("known@vtc.vn")

        user = authenticate(ud)

        assert user.id == existing.id
        assert Account.objects.get(provider="vtc", provider_account_id=user_id).user_id == existing.id

    def test_ambiguous_date_is_accepted_by_one_reading_and_remembered_until_the_latest_one_ages_out(self):
        # "05/06/2026" reads as 5 June or 6 May. Only the 6 May reading is inside the window.
        fixed_now = datetime(2026, 5, 6, 2, 15, 30, tzinfo=timezone.utc)
        user_id = unique_user_id()
        ud = encode_ticket("slash@vtc.vn", user_id, "05/06/2026 09:15:00")

        with patch("plane.authentication.provider.vtc.provider.timezone") as fake_timezone:
            fake_timezone.now.return_value = fixed_now
            assert authenticate(ud).email == "slash@vtc.vn"
            # The record lasts until 5 June plus the window, about a month, so no reading can reuse the ticket.
            assert cache.ttl(replay_key(user_id, "05/06/2026 09:15:00")) > 25 * 24 * 3600
            with pytest.raises(AuthenticationException):
                authenticate(ud)

    @pytest.mark.parametrize(
        "age_seconds,reason",
        [(3600, "stale"), (-3600, "clock_skew")],
        ids=["stale", "future"],
    )
    def test_time_outside_the_window_is_refused(self, auth_log, age_seconds, reason):
        ud, user_id = fresh_ticket("late@vtc.vn", age_seconds=age_seconds)
        assert_refused(ud, auth_log, reason)
        assert not User.objects.filter(email="late@vtc.vn").exists()
        assert not Account.objects.filter(provider="vtc", provider_account_id=user_id).exists()

    def test_small_clock_difference_is_tolerated(self):
        ud, _ = fresh_ticket("skew@vtc.vn", age_seconds=-30)
        assert authenticate(ud).email == "skew@vtc.vn"

    def test_replayed_ticket_is_refused(self, auth_log):
        ud, _ = fresh_ticket("replay@vtc.vn")
        authenticate(ud)
        auth_log.clear()
        assert_refused(ud, auth_log, "replayed")

    def test_replay_record_is_keyed_by_identity_not_by_ciphertext(self, auth_log):
        text = login_time_text(datetime.now(timezone.utc))
        user_id = unique_user_id()
        authenticate(encode_ticket("same@vtc.vn", user_id, text, request_ip="10.0.0.1"))
        auth_log.clear()
        # Another ciphertext for the same proven identity: another IP changes every block.
        assert_refused(encode_ticket("same@vtc.vn", user_id, text, request_ip="10.9.9.9"), auth_log, "replayed")

    def test_replay_guard_failure_refuses_the_login(self, auth_log):
        ud, _ = fresh_ticket("cachedown@vtc.vn")
        with patch("plane.authentication.provider.vtc.provider.first_use", side_effect=ConnectionError("down")):
            assert_refused(ud, auth_log, "replay_guard_unavailable")
        assert not User.objects.filter(email="cachedown@vtc.vn").exists()

    def test_refused_for_a_failed_sso_result(self, auth_log):
        ud, _ = fresh_ticket("r@vtc.vn")
        assert_refused(ud, auth_log, "sso_failed", result="2")
        auth_log.clear()
        assert_refused(ud, auth_log, "sso_failed", result=None)

    def test_refused_without_a_ticket(self, auth_log):
        assert_refused("", auth_log, "missing_ticket")

    def test_refused_for_a_ticket_made_with_another_key(self, auth_log):
        ud = encode_ticket(
            "x@vtc.vn", unique_user_id(), login_time_text(datetime.now(timezone.utc)), private_key="other-key"
        )
        assert_refused(ud, auth_log, "decrypt_failed")

    def test_refused_for_a_login_time_nobody_can_read(self, auth_log):
        ud = encode_ticket("t@vtc.vn", unique_user_id(), "garbage-time")
        assert_refused(ud, auth_log, "time_unparsed")
        assert "shape=aaaaaaa-aaaa" in refusal_reason(auth_log)
        assert "garbage" not in refusal_reason(auth_log)

    @pytest.mark.parametrize(
        "email", ["not-an-email", "a@b", "a b@vtc.vn", "@vtc.vn", "a@@vtc.vn", f"{'x' * 250}@vtc.vn"]
    )
    def test_refused_for_an_implausible_email(self, auth_log, email):
        ud, _ = fresh_ticket(email)
        assert_refused(ud, auth_log, "malformed")

    def test_refusal_log_never_holds_ticket_fields_or_key(self, auth_log):
        ud, user_id = fresh_ticket("secret.person@vtc.vn", age_seconds=3600)
        with pytest.raises(AuthenticationException):
            authenticate(ud)
        text = "\n".join(r.getMessage() for r in auth_log.records)
        for forbidden in (ud, "secret.person", user_id, FAKE_PRIVATE_KEY, "10.0.0.1"):
            assert forbidden not in text

    def test_signup_disabled_without_an_invite_is_refused_like_the_other_providers(self, monkeypatch):
        monkeypatch.setenv("ENABLE_SIGNUP", "0")
        ud, _ = fresh_ticket("nosignup@vtc.vn")
        with pytest.raises(AuthenticationException) as info:
            authenticate(ud)
        assert info.value.error_code == AUTHENTICATION_ERROR_CODES["SIGNUP_DISABLED"]
        assert not User.objects.filter(email="nosignup@vtc.vn").exists()

    def test_signup_disabled_still_lets_a_known_user_in(self, monkeypatch):
        existing = User.objects.create(email="member@vtc.vn", username="member-user")
        monkeypatch.setenv("ENABLE_SIGNUP", "0")
        ud, _ = fresh_ticket("member@vtc.vn")
        assert authenticate(ud).id == existing.id

    def test_signup_disabled_allows_an_invited_email(self, monkeypatch, workspace):
        monkeypatch.setenv("ENABLE_SIGNUP", "0")
        WorkspaceMemberInvite.objects.create(email="invited@vtc.vn", workspace=workspace, token="invite-token")
        ud, _ = fresh_ticket("invited@vtc.vn")
        assert authenticate(ud).email == "invited@vtc.vn"

    def test_vtc_account_bound_to_user_a_wins_over_the_email_of_user_b(self):
        user_a = User.objects.create(email="a@vtc.vn", username="user-a")
        user_b = User.objects.create(email="b@vtc.vn", username="user-b")
        user_id = unique_user_id()
        Account.objects.create(user=user_a, provider="vtc", provider_account_id=user_id, access_token="")

        ud, _ = fresh_ticket("b@vtc.vn", user_id=user_id)

        assert authenticate(ud).id == user_a.id
        assert user_b.accounts.count() == 0

    def test_reassigned_mailbox_cannot_take_over_the_account_of_another_vtc_user(self, auth_log):
        previous_owner = User.objects.create(email="shared@vtc.vn", username="previous-owner")
        original_id = unique_user_id()
        Account.objects.create(user=previous_owner, provider="vtc", provider_account_id=original_id, access_token="")
        ud, new_user_id = fresh_ticket("shared@vtc.vn")

        assert_refused(ud, auth_log, "account_conflict")

        assert not Account.objects.filter(provider="vtc", provider_account_id=new_user_id).exists()
        assert previous_owner.accounts.count() == 1
        # The original binding keeps working: its owner signs in with a fresh ticket.
        owner_ud, _ = fresh_ticket("shared@vtc.vn", user_id=original_id)
        assert authenticate(owner_ud).id == previous_owner.id

    def test_existing_user_without_a_vtc_account_is_not_a_conflict(self):
        other_provider = User.objects.create(email="plain@vtc.vn", username="plain-user")
        Account.objects.create(user=other_provider, provider="gitlab", provider_account_id="7", access_token="")
        ud, user_id = fresh_ticket("plain@vtc.vn")
        assert authenticate(ud).id == other_provider.id
        assert Account.objects.filter(provider="vtc", provider_account_id=user_id).exists()

    def test_binding_conflict_after_sign_in_is_refused(self, auth_log):
        existing = User.objects.create(email="race@vtc.vn", username="race-user")
        other = User.objects.create(email="other@vtc.vn", username="other-user")
        ud, user_id = fresh_ticket("race@vtc.vn")

        def bind_to_another_user(self, user):
            Account.objects.create(user=other, provider="vtc", provider_account_id=user_id, access_token="")

        with patch.object(OauthAdapter, "create_update_account", bind_to_another_user):
            assert_refused(ud, auth_log, "account_conflict")
        # The mocked competing binding was written in the same transaction, so the refusal rolls it back too.
        assert not Account.objects.filter(provider="vtc", provider_account_id=user_id).exists()
        assert existing.accounts.count() == 0
        assert other.accounts.count() == 0

    def test_concurrent_first_login_of_another_vtc_user_with_the_same_email_is_refused(self, auth_log):
        shared = User.objects.create(email="twin@vtc.vn", username="twin-user")
        ud, user_id = fresh_ticket("twin@vtc.vn")
        other_vtc_id = unique_user_id()
        original = OauthAdapter.create_update_account

        def concurrent_bind(self, user):
            # The other callback passed its conflict check too and wrote its binding first.
            Account.objects.create(user=shared, provider="vtc", provider_account_id=other_vtc_id, access_token="")
            original(self, user)

        with patch.object(OauthAdapter, "create_update_account", concurrent_bind):
            assert_refused(ud, auth_log, "account_conflict")
        # The refusal rolls back the binding this login wrote, so no second binding stays on the user.
        assert not Account.objects.filter(provider="vtc", provider_account_id=user_id).exists()

    def test_conflict_check_locks_the_user_row_before_the_binding_is_written(self, auth_log):
        shared = User.objects.create(email="locked@vtc.vn", username="locked-user")
        original_id = unique_user_id()
        ud, user_id = fresh_ticket("locked@vtc.vn")
        real_select_for_update = type(User.objects.all()).select_for_update

        locked = []

        def winner_commits_while_we_wait(queryset, *args, **kwargs):
            # The other first login held the lock and wrote its binding; we read it once we get the row.
            # One test connection cannot commit it separately, so the refusal rolls this insert back too.
            locked.append(queryset.model)
            Account.objects.create(user=shared, provider="vtc", provider_account_id=original_id, access_token="")
            return real_select_for_update(queryset, *args, **kwargs)

        with patch.object(type(User.objects.all()), "select_for_update", winner_commits_while_we_wait):
            assert_refused(ud, auth_log, "account_conflict")

        assert locked == [User]
        assert shared.accounts.count() == 0
        assert not Account.objects.filter(provider="vtc", provider_account_id=user_id).exists()
        owner_ud, _ = fresh_ticket("locked@vtc.vn", user_id=original_id)
        assert authenticate(owner_ud).id == shared.id

    def test_activation_email_is_sent_only_after_the_sign_in_commits(self, django_capture_on_commit_callbacks):
        provisioned = User.objects.create(email="provisioned@vtc.vn", username="provisioned-user", is_active=False)
        ud, _ = fresh_ticket("provisioned@vtc.vn")

        with patch("plane.authentication.provider.vtc.provider.user_activation_email") as email_task:
            with django_capture_on_commit_callbacks(execute=True):
                user = authenticate(ud)
                email_task.delay.assert_not_called()

        assert user.id == provisioned.id
        assert User.objects.get(id=provisioned.id).is_active is True
        email_task.delay.assert_called_once_with(ANY, provisioned.id)

    def test_refused_sign_in_sends_no_activation_email(self, auth_log, django_capture_on_commit_callbacks):
        provisioned = User.objects.create(email="inactive@vtc.vn", username="inactive-user", is_active=False)
        other = User.objects.create(email="taker@vtc.vn", username="taker-user")
        ud, user_id = fresh_ticket("inactive@vtc.vn")

        def bind_to_another_user(self, user):
            Account.objects.create(user=other, provider="vtc", provider_account_id=user_id, access_token="")

        with patch("plane.authentication.provider.vtc.provider.user_activation_email") as email_task:
            with patch.object(OauthAdapter, "create_update_account", bind_to_another_user):
                with django_capture_on_commit_callbacks(execute=True) as callbacks:
                    assert_refused(ud, auth_log, "account_conflict")

        assert callbacks == []
        email_task.delay.assert_not_called()
        assert User.objects.get(id=provisioned.id).is_active is False

    def test_missing_binding_after_sign_in_is_refused(self, auth_log):
        ud, _ = fresh_ticket("nobind@vtc.vn")
        with patch.object(OauthAdapter, "create_update_account", lambda self, user: None):
            assert_refused(ud, auth_log, "account_conflict")


@pytest.mark.unit
class TestVtcSsoStartUrl:
    def test_login_url_has_the_exact_shape(self):
        request = RequestFactory().get("/auth/vtc/")
        provider = VtcSsoProvider(request=request, nonce="N" * 32)
        assert provider.get_auth_url() == (
            "https://sso.example.test/sso/Login/?id=566618"
            "&url=http%3A%2F%2Ftestserver%2Fauth%2Fvtc%2Fcontinue%2F%3Fn%3D" + "N" * 32 + ""
            "&continue=http%3A%2F%2Ftestserver%2Fauth%2Fvtc%2Fcontinue%2F"
            "&m=1"
        )

    def test_not_configured_raises_the_not_configured_error(self, monkeypatch):
        monkeypatch.delenv("VTC_SSO_PRIVATE_KEY")
        with pytest.raises(AuthenticationException) as info:
            VtcSsoProvider(request=RequestFactory().get("/auth/vtc/"), nonce="n")
        assert info.value.error_code == AUTHENTICATION_ERROR_CODES["VTC_SSO_NOT_CONFIGURED"]
