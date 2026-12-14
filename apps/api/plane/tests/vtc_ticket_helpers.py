# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Builders of VTC SSO tickets for tests. The keys used with them are fake fixtures, never real keys."""

import base64
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from cryptography.hazmat.decrepit.ciphers.algorithms import TripleDES
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, modes

from plane.authentication.provider.vtc.config import load_vtc_config
from plane.authentication.provider.vtc.js_text import js_trim, to_ascii
from plane.authentication.provider.vtc.ticket import derive_key

FAKE_PRIVATE_KEY = "test-private-key-not-real"
FAKE_PUBLIC_KEY = "test-public-key-not-real"


def triple_des_encrypt(key_text: str, plaintext: str) -> str:
    """Trim, ASCII, 3DES-ECB, PKCS7, base64: the way the VTC reference code encrypts."""
    padder = padding.PKCS7(64).padder()
    padded = padder.update(to_ascii(js_trim(plaintext)).encode("ascii")) + padder.finalize()
    encryptor = Cipher(TripleDES(derive_key(key_text)), modes.ECB()).encryptor()
    return base64.b64encode(encryptor.update(padded) + encryptor.finalize()).decode("ascii")


def encode_ticket(
    email: str,
    user_id: str,
    login_time_text: str,
    request_ip: str = "10.0.0.1",
    private_key: str = FAKE_PRIVATE_KEY,
    public_key: str = FAKE_PUBLIC_KEY,
) -> str:
    inner = triple_des_encrypt(public_key + private_key, "|".join([email, user_id, login_time_text, request_ip]))
    return triple_des_encrypt(private_key, f"{inner}|{public_key}")


def login_time_text(moment: datetime) -> str:
    """The login time the SSO writes: local time in UTC+7 without a zone."""
    return moment.astimezone(timezone(timedelta(hours=7))).strftime("%Y-%m-%d %H:%M:%S")


def unique_user_id() -> str:
    """A VTC user ID no other test uses, so the shared replay cache never links two tests."""
    return str(uuid.uuid4().int % 10**15)


def set_vtc_env(monkeypatch, **overrides) -> None:
    """Configure the VTC SSO login with fake values."""
    values = {
        "VTC_SSO_BASE_URL": "https://sso.example.test/sso",
        "VTC_SSO_SERVICE_ID": "566618",
        "VTC_SSO_PRIVATE_KEY": FAKE_PRIVATE_KEY,
        "VTC_SSO_SUCCESS_STATE": "1",
        "VTC_SSO_LOGIN_MAX_AGE_SECONDS": "300",
        "VTC_SSO_LOCAL_UTC_OFFSET_MINUTES": "420",
    }
    values.update(overrides)
    for name, value in values.items():
        monkeypatch.setenv(name, value)


def fresh_ticket(email: str, user_id: str | None = None, age_seconds: float = 0) -> tuple[str, str]:
    """A ticket whose login time is `age_seconds` in the past. Returns (ud, user_id)."""
    user_id = user_id or unique_user_id()
    moment = datetime.now(timezone.utc) - timedelta(seconds=age_seconds)
    return encode_ticket(email, user_id, login_time_text(moment)), user_id


@pytest.fixture
def vtc_monkeypatch():
    """A monkeypatch that also clears the memoized VTC settings after every environment change and at the end."""
    patch = pytest.MonkeyPatch()
    for name in ("setenv", "delenv"):
        original = getattr(patch, name)

        def wrapped(*args, _original=original, **kwargs):
            _original(*args, **kwargs)
            load_vtc_config.cache_clear()

        setattr(patch, name, wrapped)
    load_vtc_config.cache_clear()
    yield patch
    patch.undo()
    load_vtc_config.cache_clear()
