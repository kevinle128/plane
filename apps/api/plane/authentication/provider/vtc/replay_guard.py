# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Single-use check for VTC SSO tickets.

The ticket is 3DES-ECB without a MAC, so a person can copy or drop ciphertext blocks and get a new
ticket that decodes to the same fields. The key is therefore the identity the ticket proves (VTC user ID
and the raw login time), never the ciphertext. The record lives in the shared cache, so every API
process sees it.
"""

import hashlib
import math

from django.core.cache import cache

from plane.authentication.provider.vtc.js_text import js_trim

KEY_PREFIX = "vtc_sso:"


def replay_key(user_id: str, login_time_text: str) -> str:
    digest = hashlib.sha256(f"{user_id}\0{js_trim(login_time_text)}".encode()).hexdigest()
    return KEY_PREFIX + digest


def first_use(user_id: str, login_time_text: str, keep_seconds: float) -> bool:
    """Record the login for `keep_seconds`. False when the same login is already recorded.

    A cache failure raises; the caller must treat it as a refusal so the check fails closed.
    """
    timeout = max(1, math.ceil(keep_seconds))
    return bool(cache.add(replay_key(user_id, login_time_text), 1, timeout))
