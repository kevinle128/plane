# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Client for the subscription API of OCR.

All traffic goes through :func:`_send`, which calls the shared transport (the
only call to ``pinned_fetch``). Tests replace :func:`_send` and nothing else.
The routes and the error rules are in :mod:`plane.extensions.subscription_client`.
"""

from plane.extensions import transport
from plane.extensions.subscription_client import SubscriptionClient


class OcrError(Exception):
    """A failed OCR call. ``code`` is safe to return to the browser."""

    def __init__(self, code, detail=""):
        super().__init__(code)
        self.code = code
        self.detail = detail


def _send(method, url, headers, body):
    """Send one request and return ``(status, headers, content)``."""
    return transport.send(method, url, headers, body, prefix="ocr", error=OcrError)


# ``_send`` is looked up at call time, so a test that replaces it takes effect.
_client = SubscriptionClient("ocr", OcrError, lambda *args: _send(*args))

validate_base_url = _client.validate_base_url
check_admin = _client.check_admin
put_subscription = _client.put_subscription
delete_subscription = _client.delete_subscription
