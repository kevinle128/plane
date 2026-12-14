# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Decoder of the `ud` ticket that the VTC SSO sends back after a login.

The format comes from the VTC reference code (3DES-ECB, key = first 24 hex characters of
the MD5 of the key text). The ticket has no MAC, so callers must add a nonce, a freshness
check and a replay guard around it.
"""

import base64
import binascii
import hashlib
import re
from dataclasses import dataclass

from cryptography.hazmat.decrepit.ciphers.algorithms import TripleDES
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, modes

from plane.authentication.provider.vtc.js_text import js_trim, to_ascii

INT64_SHAPE = re.compile(r"[0-9]{1,19}")
INT64_MAX = 9223372036854775807
BLOCK_SIZE = 8


class TicketError(Exception):
    """The reason is `decrypt_failed` or `malformed`. The message never holds key or ticket text."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class TicketFields:
    email: str
    user_id: str
    login_time_text: str
    request_ip: str


def derive_key(key_text: str) -> bytes:
    """First 24 characters of the lowercase hex MD5 of the key text, as ASCII bytes."""
    digest = hashlib.md5(to_ascii(key_text).encode("ascii"), usedforsecurity=False).hexdigest()
    return digest[:24].encode("ascii")


def restore_plus(value: str) -> str:
    """Undo form decoding that turned "+" into " " before base64 decoding."""
    return value.replace(" ", "+")


def triple_des_decrypt(key_text: str, base64_text: str) -> str:
    """Raise TicketError("decrypt_failed") on bad or non-canonical base64, bad length or bad padding.

    Strict decoding plus the canonical re-encode check below already reject any text outside the
    base64 alphabet or with misplaced padding, so no regular expression runs on the raw input.
    """
    text = restore_plus(base64_text)
    if len(text) % 4 != 0:
        raise TicketError("decrypt_failed")
    try:
        body = base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError):
        raise TicketError("decrypt_failed") from None
    if len(body) == 0 or len(body) % BLOCK_SIZE != 0:
        raise TicketError("decrypt_failed")
    # Several texts can decode to the same bytes (unused trailing bits). Only the canonical text is
    # accepted; otherwise a variant of a used ticket would pass as a new one.
    if base64.b64encode(body).decode("ascii") != text:
        raise TicketError("decrypt_failed")
    try:
        decryptor = Cipher(TripleDES(derive_key(key_text)), modes.ECB()).decryptor()
        padded = decryptor.update(body) + decryptor.finalize()
        unpadder = padding.PKCS7(BLOCK_SIZE * 8).unpadder()
        plain = unpadder.update(padded) + unpadder.finalize()
    except ValueError:
        raise TicketError("decrypt_failed") from None
    return plain.decode("utf-8", errors="replace")


def is_int64(value: str) -> bool:
    return bool(INT64_SHAPE.fullmatch(value)) and int(value) <= INT64_MAX


def decode_ticket(ud: str, private_key: str) -> TicketFields:
    """Two-layer decode of `ud`.

    Raise TicketError with `decrypt_failed` (either layer) or `malformed` (not exactly 2 outer parts,
    fewer than 4 inner parts after empty ones are dropped, an empty email, user ID or IP, or a user ID
    that is not a valid Int64).
    """
    outer = [js_trim(part) for part in triple_des_decrypt(private_key, restore_plus(ud)).split("|")]
    outer = [part for part in outer if part != ""]
    if len(outer) != 2:
        raise TicketError("malformed")
    encrypted_inner, public_key = outer

    # Empty parts are dropped before trimming, so a trailing "|" is accepted and positions shift left.
    inner = [part for part in triple_des_decrypt(public_key + private_key, encrypted_inner).split("|") if part != ""]
    inner = [js_trim(part) for part in inner]
    if len(inner) < 4:
        raise TicketError("malformed")
    email, user_id, login_time_text, request_ip = inner[:4]
    if not email or not user_id or not request_ip or not is_int64(user_id):
        raise TicketError("malformed")
    return TicketFields(email=email, user_id=user_id, login_time_text=login_time_text, request_ip=request_ip)
