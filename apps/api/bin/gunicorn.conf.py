# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import logging


def post_worker_init(worker):
    # The uvicorn worker logs the full request target, query string included.
    # Device codes, OAuth codes and git remotes must not reach that log.
    from plane.utils.log_redaction import RedactUrlFilter

    for name in ("uvicorn.access", "gunicorn.access"):
        logging.getLogger(name).addFilter(RedactUrlFilter())
