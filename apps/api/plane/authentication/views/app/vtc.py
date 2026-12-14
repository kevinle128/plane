# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

# Python imports
import re
import secrets
import time
from urllib.parse import parse_qs, urlsplit

# Django import
from django.http import HttpResponseRedirect
from django.views import View

# Module imports
from plane.authentication.adapter.error import AUTHENTICATION_ERROR_CODES, AuthenticationException
from plane.authentication.provider.vtc.provider import VtcSsoProvider, continue_url, log_refusal, provider_error
from plane.authentication.utils.host import base_host
from plane.authentication.utils.login import user_login
from plane.authentication.utils.redirection_path import get_redirection_path
from plane.authentication.utils.user_auth_workflow import post_user_auth_workflow
from plane.license.models import Instance
from plane.utils.path_validator import get_safe_redirect_url

NONCE_SESSION_KEY = "vtc_sso_nonce"
NONCE_MAX_AGE_SECONDS = 600
NONCE_SHAPE = re.compile(r"[A-Za-z0-9_-]{32}")


def private_response(response):
    """The continue URL carries the ticket, so no cache may keep it and no Referer header may leak it."""
    response["Cache-Control"] = "no-store"
    response["Referrer-Policy"] = "no-referrer"
    return response


def error_redirect(request, next_path, exc):
    url = get_safe_redirect_url(
        base_url=base_host(request=request, is_app=True), next_path=next_path, params=exc.get_error_dict()
    )
    return private_response(HttpResponseRedirect(url))


DEFAULT_PORTS = {"http": 80, "https": 443}


def same_address(got, expected) -> bool:
    """Compare scheme, lowercased host, effective port and path, so a spelling of the same address passes."""

    def key(parts):
        scheme = parts.scheme.lower()
        return scheme, (parts.hostname or "").lower(), parts.port or DEFAULT_PORTS.get(scheme), parts.path

    return key(got) == key(expected)


def echoed_nonce(request):
    """The nonce that came back with the SSO redirect, or None when it is missing or not ours.

    The SSO echoes the `url` parameter we sent. It must point at our continue URL; the nonce is read
    from it. A direct `n` parameter is used only when the SSO sent no `url` at all.
    """
    echoed = request.GET.get("url")
    if echoed:
        try:
            got = urlsplit(echoed)
            if not same_address(got, urlsplit(continue_url(request))):
                return None
        except ValueError:  # a malformed port
            return None
        values = parse_qs(got.query).get("n", [])
    else:
        values = request.GET.getlist("n")
    if len(values) != 1 or not NONCE_SHAPE.fullmatch(values[0]):
        return None
    return values[0]


def take_nonce_matches(request) -> bool:
    """Remove the stored nonce whatever the outcome, so it works once, and compare it with the echoed one."""
    stored = request.session.pop(NONCE_SESSION_KEY, None)
    if not isinstance(stored, dict):
        return False
    nonce, issued_at = stored.get("n"), stored.get("at")
    if not isinstance(nonce, str) or not isinstance(issued_at, (int, float)):
        return False
    if time.time() - issued_at > NONCE_MAX_AGE_SECONDS:
        return False
    echoed = echoed_nonce(request)
    return echoed is not None and secrets.compare_digest(echoed.encode(), nonce.encode())


class VtcSsoInitiateEndpoint(View):
    def get(self, request):
        # Get host and next path
        request.session["host"] = base_host(request=request, is_app=True)
        next_path = request.GET.get("next_path")
        if next_path:
            request.session["next_path"] = str(next_path)

        # Check instance configuration
        instance = Instance.objects.first()
        if instance is None or not instance.is_setup_done:
            exc = AuthenticationException(
                error_code=AUTHENTICATION_ERROR_CODES["INSTANCE_NOT_CONFIGURED"],
                error_message="INSTANCE_NOT_CONFIGURED",
            )
            return error_redirect(request, next_path, exc)
        try:
            nonce = secrets.token_urlsafe(24)
            provider = VtcSsoProvider(request=request, nonce=nonce)
            request.session[NONCE_SESSION_KEY] = {"n": nonce, "at": time.time()}
            return private_response(HttpResponseRedirect(provider.get_auth_url()))
        except AuthenticationException as e:
            return error_redirect(request, next_path, e)


class VtcSsoContinueEndpoint(View):
    def get(self, request):
        next_path = request.session.get("next_path")

        # The nonce comes first: a forged request must not use up a ticket in the replay guard.
        if not take_nonce_matches(request):
            log_refusal("state_mismatch")
            return error_redirect(request, next_path, provider_error())

        try:
            provider = VtcSsoProvider(
                request=request,
                result=request.GET.get("r"),
                ud=request.GET.get("ud"),
                callback=post_user_auth_workflow,
            )
            user = provider.authenticate()
            # Login the user and record his device info
            user_login(request=request, user=user, is_app=True)
            # Get the redirection path
            path = next_path if next_path else get_redirection_path(user=user)
            url = get_safe_redirect_url(base_url=base_host(request=request, is_app=True), next_path=path, params={})
            return private_response(HttpResponseRedirect(url))
        except AuthenticationException as e:
            return error_redirect(request, next_path, e)
