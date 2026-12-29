# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

# Django imports
from django.contrib.auth.models import AnonymousUser

# Third party imports
from rest_framework import authentication
from rest_framework.exceptions import AuthenticationFailed

# Module imports
from plane.extensions import layerly


class LayerlyKeyAuthentication(authentication.BaseAuthentication):
    """The Layerly key of a workspace, acting as the member named in the request.

    ``request.auth`` is the workspace of the key. The key is not an API token, so no other route accepts it.
    """

    def authenticate_header(self, request):
        return 'Api-Key realm="api"'

    def authenticate(self, request):
        workspace = layerly.workspace_for_key(request.headers.get("X-Api-Key"))
        if workspace is None:
            raise AuthenticationFailed()
        if not request.parser_context["view"].needs_user:
            return AnonymousUser(), workspace
        return layerly.find_user(workspace, request.headers.get("X-Plane-User-Name")), workspace
