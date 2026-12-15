# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Save and Disable rules of the OCR extension.

The rules are in :mod:`plane.extensions.subscription_settings`. OCR has no
providers, so a Save sends only the receiver URL, the secret and the kinds.
OCR posts to ``OCR_WEBHOOK_BASE`` plus the workspace slug.
"""

from plane.db.models import WorkspaceExtensionKind
from plane.extensions import ocr_client
from plane.extensions.ocr_events import KINDS
from plane.extensions.subscription_settings import SubscriptionService

KIND = WorkspaceExtensionKind.OCR
WEBHOOK_PATH = "/api/v1/integrations/ocr/webhook/"

service = SubscriptionService(
    kind=KIND,
    prefix="ocr",
    client=ocr_client,
    error=ocr_client.OcrError,
    kinds=KINDS,
    providers=None,
    webhook_path=WEBHOOK_PATH,
    base_setting="OCR_WEBHOOK_BASE",
    logger_name="plane.extensions.ocr",
)

error_status = service.error_status
get_extension = service.get_extension
consumer_id = service.consumer_id
default_webhook_url = service.default_webhook_url
webhook_url = service.webhook_url
save = service.save
disable = service.disable
