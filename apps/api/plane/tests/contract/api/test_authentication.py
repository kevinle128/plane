# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""
Contract tests for external API key authentication.

End-to-end proof that an API key cannot be used to access the API once the
owning user account has been deactivated.
"""

from datetime import timedelta

import pytest
from django.utils import timezone
from rest_framework import status

from plane.db.models import Project, ProjectMember, User


@pytest.mark.contract
class TestAPIKeyAuthenticationContract:
    """Test API key authentication behaviour against a live endpoint."""

    USERS_ME_URL = "/api/v1/users/me/"

    @pytest.mark.django_db
    def test_active_user_can_access_with_api_key(self, api_key_client):
        response = api_key_client.get(self.USERS_ME_URL)

        assert response.status_code == status.HTTP_200_OK

    @pytest.mark.django_db
    def test_deactivated_user_cannot_access_with_api_key(self, api_key_client, create_user):
        # The account is disabled after the API key was generated.
        create_user.is_active = False
        create_user.save()

        response = api_key_client.get(self.USERS_ME_URL)

        # DRF answers 401 with a WWW-Authenticate header because
        # APIKeyAuthentication names its challenge.
        assert response.status_code == status.HTTP_401_UNAUTHORIZED
        assert "Api-Key" in response["WWW-Authenticate"]

    @pytest.mark.django_db
    def test_unknown_key_gets_401(self, api_client):
        api_client.credentials(HTTP_X_API_KEY="plane_api_unknown")

        response = api_client.get(self.USERS_ME_URL)

        assert response.status_code == status.HTTP_401_UNAUTHORIZED
        assert "Api-Key" in response["WWW-Authenticate"]

    @pytest.mark.django_db
    def test_inactive_key_gets_401(self, api_key_client, api_token):
        api_token.is_active = False
        api_token.save()

        response = api_key_client.get(self.USERS_ME_URL)

        assert response.status_code == status.HTTP_401_UNAUTHORIZED
        assert "Api-Key" in response["WWW-Authenticate"]

    @pytest.mark.django_db
    def test_expired_key_gets_401(self, api_key_client, api_token):
        api_token.expired_at = timezone.now() - timedelta(minutes=1)
        api_token.save()

        response = api_key_client.get(self.USERS_ME_URL)

        assert response.status_code == status.HTTP_401_UNAUTHORIZED
        assert "Api-Key" in response["WWW-Authenticate"]

    @pytest.mark.django_db
    def test_missing_key_gets_401(self, api_client):
        response = api_client.get(self.USERS_ME_URL)

        assert response.status_code == status.HTTP_401_UNAUTHORIZED

    @pytest.mark.django_db
    def test_valid_key_without_project_access_still_gets_403(self, api_key_client, workspace):
        # A key that authenticates but has no access to the project is a permission
        # failure, not an authentication failure.
        other_owner = User.objects.create(email="owner@plane.so", username="owner-user")
        project = Project.objects.create(name="Private", identifier="PRV", workspace=workspace)
        ProjectMember.objects.create(project=project, member=other_owner, role=20, is_active=True)

        response = api_key_client.get(f"/api/v1/workspaces/{workspace.slug}/projects/{project.id}/work-items/")

        assert response.status_code == status.HTTP_403_FORBIDDEN
