# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

# Third party imports
from celery import shared_task

# Module imports
from plane.extensions.auto_state import dispatch_pending
from plane.utils.exception_logger import log_exception


@shared_task
def dispatch_pending_auto_state_activity():
    """Enqueue the activity of automatic state changes whose first enqueue failed."""
    try:
        return dispatch_pending()
    except Exception as error:
        log_exception(error)
        return 0
