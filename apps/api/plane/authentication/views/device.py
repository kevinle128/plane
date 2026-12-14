# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Device sign-in grant (RFC 8628) for clients such as the Paseo plugin.

The client starts a grant and shows the user code. The user opens the
verification page in a browser, signs in with any Plane login and approves the
grant. The client then polls until it receives a normal API token.
"""

# Python imports
import hashlib
import secrets
from datetime import timedelta

# Django imports
from django.db import IntegrityError, transaction
from django.utils import timezone

# Third party imports
from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

# Module imports
from plane.api.middleware.api_authentication import APIKeyAuthentication
from plane.app.views.base import BaseAPIView
from plane.authentication.rate_limit import (
    DevicePollThrottle,
    DeviceRevokeThrottle,
    DeviceStartThrottle,
    DeviceUserThrottle,
)
from plane.authentication.session import is_allowed_origin
from plane.authentication.utils.host import base_host
from plane.db.models import APIToken, DeviceAuthorization, DeviceAuthorizationStatus

# RFC 8628 section 6.1: no vowels and no look-alike characters.
USER_CODE_ALPHABET = "BCDFGHJKLMNPQRSTVWXZ"
USER_CODE_LENGTH = 8
GRANT_LIFETIME_SECONDS = 600
POLL_INTERVAL_SECONDS = 5
SLOW_DOWN_STEP_SECONDS = 5
# A poll up to this many seconds earlier than the interval is accepted, so
# timer and network jitter do not cause slow_down.
EARLY_POLL_TOLERANCE_SECONDS = 1
MAX_CLIENT_NAME_LENGTH = 64
DEFAULT_CLIENT_NAME = "Paseo"
MAX_USER_CODE_ATTEMPTS = 5
TOKEN_LABEL = "Paseo (device)"


def hash_device_code(device_code: str) -> str:
    return hashlib.sha256(device_code.encode()).hexdigest()


def generate_user_code() -> str:
    chars = "".join(secrets.choice(USER_CODE_ALPHABET) for _ in range(USER_CODE_LENGTH))
    return f"{chars[:4]}-{chars[4:]}"


def normalize_user_code(raw) -> str | None:
    """Return the code as ABCD-EFGH, or None when it cannot be a user code.

    The match is case-insensitive and the dash is optional.
    """
    if not isinstance(raw, str):
        return None
    chars = raw.strip().upper().replace("-", "")
    if len(chars) != USER_CODE_LENGTH or any(c not in USER_CODE_ALPHABET for c in chars):
        return None
    return f"{chars[:4]}-{chars[4:]}"


def _error(code: str, http_status: int = status.HTTP_400_BAD_REQUEST) -> Response:
    return Response({"error": code}, status=http_status)


def _is_expired(grant: DeviceAuthorization) -> bool:
    return grant.expires_at <= timezone.now()


class NoStoreMixin:
    """Credentials and codes must never be cached by a browser or a proxy."""

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        response["Cache-Control"] = "no-store"
        return response


class DeviceStartEndpoint(NoStoreMixin, APIView):
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [DeviceStartThrottle]

    def post(self, request):
        body = request.data if isinstance(request.data, dict) else {}
        client_name = body.get("client_name", DEFAULT_CLIENT_NAME)
        if not isinstance(client_name, str) or not client_name.strip():
            client_name = DEFAULT_CLIENT_NAME
        client_name = client_name.strip()
        if len(client_name) > MAX_CLIENT_NAME_LENGTH:
            return _error("invalid_request")

        device_code = secrets.token_urlsafe(32)
        expires_at = timezone.now() + timedelta(seconds=GRANT_LIFETIME_SECONDS)

        # The unique constraint decides on a collision. A check before the
        # insert would race with a parallel start.
        for _ in range(MAX_USER_CODE_ATTEMPTS):
            user_code = generate_user_code()
            try:
                with transaction.atomic():
                    DeviceAuthorization.objects.create(
                        device_code_hash=hash_device_code(device_code),
                        user_code=user_code,
                        client_name=client_name,
                        expires_at=expires_at,
                        interval=POLL_INTERVAL_SECONDS,
                    )
                break
            except IntegrityError:
                continue
        else:
            return _error("temporarily_unavailable", status.HTTP_503_SERVICE_UNAVAILABLE)

        verification_uri = f"{base_host(request, is_app=True).rstrip('/')}/device"
        return Response(
            {
                "device_code": device_code,
                "user_code": user_code,
                "verification_uri": verification_uri,
                "verification_uri_complete": f"{verification_uri}?code={user_code}",
                "interval": POLL_INTERVAL_SECONDS,
                "expires_in": GRANT_LIFETIME_SECONDS,
            },
            status=status.HTTP_200_OK,
        )


class DeviceTokenEndpoint(NoStoreMixin, APIView):
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [DevicePollThrottle]

    def post(self, request):
        device_code = request.data.get("device_code") if isinstance(request.data, dict) else None
        if not isinstance(device_code, str) or not device_code:
            return _error("invalid_grant")

        with transaction.atomic():
            # The row lock lets parallel polls, or a poll racing a confirm,
            # redeem the grant at most once.
            # No select_related: a joined row is not re-read after waiting on
            # the lock, so a confirm that commits meanwhile would show no user.
            grant = (
                DeviceAuthorization.objects.select_for_update()
                .filter(device_code_hash=hash_device_code(device_code))
                .first()
            )
            if grant is None:
                return _error("invalid_grant")

            now = timezone.now()
            if grant.expires_at <= now:
                return _error("expired_token")
            if grant.status == DeviceAuthorizationStatus.CONSUMED:
                return _error("expired_token")
            if grant.status == DeviceAuthorizationStatus.DENIED:
                return _error("access_denied")

            last_polled_at = grant.last_polled_at
            grant.last_polled_at = now
            if last_polled_at is not None and now - last_polled_at < timedelta(
                seconds=grant.interval - EARLY_POLL_TOLERANCE_SECONDS
            ):
                grant.interval += SLOW_DOWN_STEP_SECONDS
                grant.save(update_fields=["last_polled_at", "interval", "updated_at"])
                return _error("slow_down")

            if grant.status == DeviceAuthorizationStatus.PENDING:
                grant.save(update_fields=["last_polled_at", "updated_at"])
                return _error("authorization_pending")

            # Approved: create the key now, in the same transaction that
            # consumes the grant, so an abandoned grant leaves no key behind.
            user = grant.user
            api_token = APIToken(
                user=user,
                label=TOKEN_LABEL,
                description=grant.client_name,
                workspace=None,
                user_type=0,
                expired_at=None,
            )
            api_token.save(created_by_id=user.id)
            grant.api_token = api_token
            grant.status = DeviceAuthorizationStatus.CONSUMED
            grant.save(update_fields=["last_polled_at", "api_token", "status", "updated_at"])

        return Response(
            {
                "status": "approved",
                "access_token": api_token.token,
                "token_type": "api_key",
                "expires_at": None,
                "user": {"id": str(user.id), "email": user.email, "display_name": user.display_name},
            },
            status=status.HTTP_200_OK,
        )


class DeviceVerificationEndpoint(NoStoreMixin, BaseAPIView):
    """Session endpoint used by the /device page."""

    throttle_classes = [DeviceUserThrottle]

    def get(self, request):
        user_code = normalize_user_code(request.GET.get("code"))
        grant = DeviceAuthorization.objects.filter(user_code=user_code).first() if user_code else None
        if grant is None:
            return _error("not_found", status.HTTP_404_NOT_FOUND)

        grant_status = "expired" if _is_expired(grant) else grant.status
        return Response(
            {"user_code": grant.user_code, "client_name": grant.client_name, "status": grant_status},
            status=status.HTTP_200_OK,
        )


class DeviceConfirmEndpoint(NoStoreMixin, BaseAPIView):
    throttle_classes = [DeviceUserThrottle]

    def post(self, request):
        # The session authenticator lets a write without an Origin header through
        # (for non-browser clients). Confirm grants a credential, so a browser
        # origin that Plane allows is required.
        if not request.META.get("HTTP_ORIGIN") or not is_allowed_origin(request):
            return _error("forbidden", status.HTTP_403_FORBIDDEN)

        body = request.data if isinstance(request.data, dict) else {}
        action = body.get("action")
        if action not in ("connect", "cancel"):
            return _error("invalid_request")
        user_code = normalize_user_code(body.get("code"))
        if user_code is None:
            return _error("not_found", status.HTTP_404_NOT_FOUND)

        with transaction.atomic():
            grant = DeviceAuthorization.objects.select_for_update().filter(user_code=user_code).first()
            if grant is None:
                return _error("not_found", status.HTTP_404_NOT_FOUND)
            if _is_expired(grant) or grant.status != DeviceAuthorizationStatus.PENDING:
                return _error("expired_token")

            grant.user = request.user
            grant.status = (
                DeviceAuthorizationStatus.APPROVED if action == "connect" else DeviceAuthorizationStatus.DENIED
            )
            grant.save(update_fields=["user", "status", "updated_at"])

        return Response({"status": grant.status}, status=status.HTTP_200_OK)


class DeviceRevokeEndpoint(NoStoreMixin, APIView):
    authentication_classes = [APIKeyAuthentication]
    permission_classes = [IsAuthenticated]
    throttle_classes = [DeviceRevokeThrottle]

    def post(self, request):
        # request.auth is the token string that APIKeyAuthentication accepted.
        APIToken.objects.filter(token=request.auth, user=request.user).update(
            is_active=False, updated_at=timezone.now()
        )
        return Response(status=status.HTTP_204_NO_CONTENT)
