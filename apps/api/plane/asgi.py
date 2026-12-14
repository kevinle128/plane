# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import logging
import os

from channels.routing import ProtocolTypeRouter
from django.core.asgi import get_asgi_application

from plane.utils.logging import RedactTicketQueryFilter

django_asgi_app = get_asgi_application()

# The access log must not keep the query string of the VTC SSO return URL, which carries the login ticket.
logging.getLogger("uvicorn.access").addFilter(RedactTicketQueryFilter())


os.environ.setdefault("DJANGO_SETTINGS_MODULE", "plane.settings.production")
# Initialize Django ASGI application early to ensure the AppRegistry
# is populated before importing code that may import ORM models.


application = ProtocolTypeRouter({"http": get_asgi_application()})
