# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

# Python imports
import logging
import re
from datetime import timedelta
from urllib.parse import quote

# Django imports
from django.db import DatabaseError, transaction
from django.utils import timezone

# Module imports
from plane.authentication.adapter.error import AUTHENTICATION_ERROR_CODES, AuthenticationException
from plane.authentication.adapter.oauth import OauthAdapter
from plane.authentication.provider.vtc.config import load_vtc_config
from plane.authentication.provider.vtc.js_text import JS_WHITESPACE_CLASS, js_trim
from plane.authentication.provider.vtc.login_time import describe_shape, latest_instant, parse_login_time
from plane.authentication.provider.vtc.replay_guard import first_use
from plane.authentication.provider.vtc.ticket import TicketError, decode_ticket
from plane.bgtasks.user_activation_email_task import user_activation_email
from plane.db.models import Account, User
from plane.utils.exception_logger import log_exception
from plane.utils.host import base_host

logger = logging.getLogger("plane.authentication")

SKEW_SECONDS = 60
MAX_EMAIL_LENGTH = 254
# One "@" with text on both sides and a dotted domain, no spaces or control characters.
EMAIL_SHAPE = re.compile(
    rf"[^{JS_WHITESPACE_CLASS}@\x00-\x1f]+@[^{JS_WHITESPACE_CLASS}@\x00-\x1f.]+(\.[^{JS_WHITESPACE_CLASS}@\x00-\x1f.]+)+"
)
CONTINUE_PATH = "/auth/vtc/continue/"


def continue_url(request) -> str:
    """The address the SSO sends the browser back to, built like the redirect URI of the other providers."""
    return f"{'https' if request.is_secure() else 'http'}://{request.get_host()}{CONTINUE_PATH}"


def log_refusal(reason: str, shape: str = "-") -> None:
    """One line per refusal. It never holds the ticket, email, user ID, IP or key."""
    logger.warning("vtc_sso_rejected reason=%s shape=%s", reason, shape)


def provider_error() -> AuthenticationException:
    return AuthenticationException(
        error_code=AUTHENTICATION_ERROR_CODES["VTC_SSO_PROVIDER_ERROR"],
        error_message="VTC_SSO_PROVIDER_ERROR",
    )


class VtcRefusal(Exception):
    def __init__(self, reason: str, shape: str = "-"):
        super().__init__(reason)
        self.reason = reason
        self.shape = shape


class VtcSsoProvider(OauthAdapter):
    provider = "vtc"

    def __init__(self, request, nonce=None, result=None, ud=None, callback=None):
        config = load_vtc_config()
        if config is None:
            raise AuthenticationException(
                error_code=AUTHENTICATION_ERROR_CODES["VTC_SSO_NOT_CONFIGURED"],
                error_message="VTC_SSO_NOT_CONFIGURED",
            )
        self.config = config
        self.result = result
        self.ud = ud
        self.now = timezone.now

        continue_address = continue_url(request)
        return_address = f"{continue_address}?n={nonce}" if nonce else continue_address
        # The SSO sends `m` back as `r`, so the value sent is the value expected.
        auth_url = (
            f"{config.base_url}/Login/?id={quote(config.service_id, safe='')}"
            f"&url={quote(return_address, safe='')}"
            f"&continue={quote(continue_address, safe='')}"
            f"&m={quote(config.success_state, safe='')}"
        )
        super().__init__(
            request,
            self.provider,
            config.service_id,
            "",
            continue_address,
            auth_url,
            "",
            "",
            callback=callback,
        )

    def authentication_error_code(self):
        return "VTC_SSO_PROVIDER_ERROR"

    def _check_ticket(self):
        """Run every ticket check and set the user data. Raise VtcRefusal on the first failure."""
        if self.result != self.config.success_state:
            raise VtcRefusal("sso_failed")
        if not self.ud:
            raise VtcRefusal("missing_ticket")
        try:
            fields = decode_ticket(self.ud, self.config.private_key)
        except TicketError as error:
            raise VtcRefusal(error.reason) from None

        shape = describe_shape(fields.login_time_text)
        candidates = parse_login_time(fields.login_time_text, self.config.local_utc_offset_minutes)
        if not candidates:
            raise VtcRefusal("time_unparsed", shape)

        now = self.now()
        max_age = timedelta(seconds=self.config.login_max_age_seconds + SKEW_SECONDS)
        skew = timedelta(seconds=SKEW_SECONDS)
        login_at = next((t for t in candidates if now - t <= max_age and t - now <= skew), None)
        if login_at is None:
            # Several readings of an ambiguous date: stale unless every one of them lies in the future.
            all_future = all(t - now > skew for t in candidates)
            raise VtcRefusal("clock_skew" if all_future else "stale", shape)

        # Only valid, fresh tickets enter the replay set. The record lasts until the latest reading of the
        # time would stop being fresh, so no reading of an ambiguous date can reuse the ticket.
        latest = latest_instant(candidates) or login_at
        keep_seconds = (latest + max_age - now).total_seconds()
        try:
            is_first = first_use(fields.user_id, fields.login_time_text, keep_seconds)
        except Exception:
            # The guard must fail closed: without it a captured URL could log in twice.
            raise VtcRefusal("replay_guard_unavailable", shape) from None
        if not is_first:
            raise VtcRefusal("replayed", shape)

        email = js_trim(fields.email)
        if len(email) > MAX_EMAIL_LENGTH or not EMAIL_SHAPE.fullmatch(email):
            raise VtcRefusal("malformed", shape)
        email = email.lower()

        # The first email stays: a known VTC user keeps the Plane user it is bound to, even when the
        # VTC email changed.
        bound = (
            Account.objects.select_related("user").filter(provider="vtc", provider_account_id=fields.user_id).first()
        )
        if bound is not None:
            email = bound.user.email

        self.vtc_user_id = fields.user_id
        self.set_token_data(
            {
                "access_token": "",
                "refresh_token": None,
                "access_token_expired_at": None,
                "refresh_token_expired_at": None,
                "id_token": "",
            }
        )
        self.set_user_data(
            {
                "email": email,
                "user": {
                    "provider_id": fields.user_id,
                    "email": email,
                    "first_name": email.split("@")[0],
                    "last_name": "",
                    "avatar": "",
                    "is_password_autoset": True,
                },
            }
        )

    def save_user_data(self, user):
        """Activate a provisioned user like the shared adapter, but queue the activation email only once the
        sign-in commits, so a refused binding that rolls back the activation sends no email."""
        was_inactive = not user.is_active
        user.is_active = True
        user = super().save_user_data(user)
        if was_inactive:
            host = base_host(request=self.request)
            user_id = user.id

            def send_activation_email():
                try:
                    user_activation_email.delay(host, user_id)
                except Exception as e:
                    log_exception(e)

            transaction.on_commit(send_activation_email)
        return user

    def _refuse_other_binding(self, user):
        """The VTC user ID is the identity. A mailbox that was handed to another VTC user must not take over
        the Plane user of the previous owner."""
        if Account.objects.filter(user=user, provider="vtc").exclude(provider_account_id=self.vtc_user_id).exists():
            raise VtcRefusal("account_conflict")

    def _sign_in_locked(self):
        """Check for a conflicting binding and write ours while the Plane user row is locked.

        Two first logins of different VTC users with the same email are serialized here, so the second one
        sees the binding of the first and is refused before it writes its own. A refusal raised inside the
        transaction rolls back everything this login wrote.
        """
        owner = User.objects.select_for_update().filter(email=self.user_data["email"]).first()
        if owner is not None:
            self._refuse_other_binding(owner)
        user = self.complete_login_or_signup()
        self._check_binding(user)
        return user

    def _check_binding(self, user):
        """The VTC account must now belong to the user who is about to sign in.

        A concurrent first login can bind the same VTC user to another Plane user, and account saving
        swallows database errors, so the result is read back before the session starts.
        """
        owner_id = (
            Account.objects.filter(provider="vtc", provider_account_id=self.vtc_user_id)
            .values_list("user_id", flat=True)
            .first()
        )
        if owner_id != user.id:
            raise VtcRefusal("account_conflict")
        self._refuse_other_binding(user)

    def authenticate(self):
        try:
            self._check_ticket()
            try:
                with transaction.atomic():
                    return self._sign_in_locked()
            except DatabaseError:
                # A concurrent signup with the same email, or a swallowed save error that broke the transaction.
                raise VtcRefusal("account_conflict") from None
        except VtcRefusal as refusal:
            log_refusal(refusal.reason, refusal.shape)
            raise provider_error() from None
