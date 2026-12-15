# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Save and Disable rules of the Git Event Hub extension.

The rules are in :mod:`plane.extensions.subscription_settings`. This module
names them for the hub: the consumer of the hub is ``plane:<netloc>:<slug>``
and the hub posts to ``GIT_EVENT_HUB_WEBHOOK_BASE`` plus the workspace slug.
"""

from plane.db.models import WorkspaceExtensionKind
from plane.extensions import git_event_hub_client
from plane.extensions.git_event_hub_events import KINDS, PROVIDERS
from plane.extensions.subscription_settings import SubscriptionService

KIND = WorkspaceExtensionKind.GIT_EVENT_HUB
WEBHOOK_PATH = "/api/v1/integrations/git-event-hub/webhook/"

service = SubscriptionService(
    kind=KIND,
    prefix="git_event_hub",
    client=git_event_hub_client,
    error=git_event_hub_client.HubError,
    kinds=KINDS,
    providers=PROVIDERS,
    webhook_path=WEBHOOK_PATH,
    base_setting="GIT_EVENT_HUB_WEBHOOK_BASE",
    logger_name="plane.extensions.git_event_hub",
)

error_status = service.error_status
get_extension = service.get_extension
consumer_id = service.consumer_id
default_webhook_url = service.default_webhook_url
webhook_url = service.webhook_url
save = service.save
disable = service.disable
