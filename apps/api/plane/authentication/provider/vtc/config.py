# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Settings of the VTC SSO login.

The settings come from environment variables only. The private key is a secret and must reach
the process through the secret store or a git-ignored env file; it is never logged.
"""

import functools
import logging
import os
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

logger = logging.getLogger("plane.authentication")

SERVICE_ID_SHAPE = re.compile(r"[A-Za-z0-9_-]{1,64}")
LOCAL_HOSTS = {"localhost", "127.0.0.1"}


@dataclass(frozen=True)
class VtcSsoConfig:
    base_url: str
    service_id: str
    private_key: str
    success_state: str
    login_max_age_seconds: int
    local_utc_offset_minutes: int


def _text(name: str) -> str:
    return os.environ.get(name, "").strip()


def _integer(name: str, default: int, low: int, high: int) -> int | None:
    raw = _text(name)
    if not raw:
        return default
    if not re.fullmatch(r"[+-]?[0-9]{1,6}", raw):
        return None
    value = int(raw)
    return value if low <= value <= high else None


def _clean_base_url(raw: str) -> str | None:
    """An https URL (http only for local hosts) without query, fragment or credentials."""
    try:
        parts = urlsplit(raw)
        hostname = parts.hostname
        parts.port  # noqa: B018 - raises ValueError on a bad port
    except ValueError:
        return None
    if not hostname:
        return None
    scheme_ok = parts.scheme == "https" or (parts.scheme == "http" and hostname in LOCAL_HOSTS)
    if not scheme_ok or parts.query or parts.fragment or parts.username or parts.password:
        return None
    return raw.rstrip("/")


@functools.lru_cache(maxsize=1)
def load_vtc_config() -> VtcSsoConfig | None:
    """Return the settings, or None when the login is not configured or a value is invalid.

    The result is kept for the life of the process: the environment does not change without a restart,
    so an invalid value is logged once and not on every request. Tests clear it with `cache_clear()`.

    An invalid value turns the login off and logs only the variable name, never the value.
    """
    base_url_raw = _text("VTC_SSO_BASE_URL")
    service_id = _text("VTC_SSO_SERVICE_ID")
    private_key = os.environ.get("VTC_SSO_PRIVATE_KEY", "")
    if not (base_url_raw and service_id and private_key.strip()):
        return None

    success_state = _text("VTC_SSO_SUCCESS_STATE") or "1"
    max_age = _integer("VTC_SSO_LOGIN_MAX_AGE_SECONDS", 300, 30, 3600)
    offset = _integer("VTC_SSO_LOCAL_UTC_OFFSET_MINUTES", 420, -840, 840)
    base_url = _clean_base_url(base_url_raw)

    invalid = []
    if base_url is None:
        invalid.append("VTC_SSO_BASE_URL")
    if not SERVICE_ID_SHAPE.fullmatch(service_id):
        invalid.append("VTC_SSO_SERVICE_ID")
    if len(success_state) > 64:
        invalid.append("VTC_SSO_SUCCESS_STATE")
    if max_age is None:
        invalid.append("VTC_SSO_LOGIN_MAX_AGE_SECONDS")
    if offset is None:
        invalid.append("VTC_SSO_LOCAL_UTC_OFFSET_MINUTES")
    if invalid:
        logger.warning("vtc_sso_config_invalid variables=%s", ",".join(invalid))
        return None

    return VtcSsoConfig(
        base_url=base_url,
        service_id=service_id,
        private_key=private_key,
        success_state=success_state,
        login_max_age_seconds=max_age,
        local_utc_offset_minutes=offset,
    )
