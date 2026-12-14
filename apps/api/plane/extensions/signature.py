# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Signature of an Agent-Memory delivery: ``sha256=<lowercase hex HMAC-SHA256(secret, raw body)>``."""

import hashlib
import hmac

PREFIX = "sha256="


def verify(body, header, secret):
    """Return True when ``header`` signs the raw ``body`` bytes with ``secret``.

    The HMAC covers the bytes as received. A body that was parsed and
    serialized again can differ in spacing and fails here. Upper-case hex is
    refused because the sender writes lowercase.
    """
    if not secret or not isinstance(header, str) or not header.startswith(PREFIX):
        return False
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(header[len(PREFIX) :].encode(), expected.encode())
