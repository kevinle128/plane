# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Confirm with a real session cookie, so the origin check runs.

The ``session_client`` fixture uses ``force_authenticate`` and skips session
authentication, so these tests use Django's test client with ``force_login``.
"""

import json

import pytest
from django.core.cache import cache
from django.test import Client
from rest_framework import status

from plane.db.models import DeviceAuthorization

START_URL = "/auth/device/start/"
CONFIRM_URL = "/auth/device/confirm/"


@pytest.fixture(autouse=True)
def _reset_device_throttle_cache():
    cache.delete_pattern("throttle_device_*")
    yield
    cache.delete_pattern("throttle_device_*")


@pytest.fixture
def user_code():
    response = Client().post(START_URL, data=json.dumps({}), content_type="application/json")
    assert response.status_code == status.HTTP_200_OK
    return response.json()["user_code"]


@pytest.fixture
def browser(create_user):
    client = Client()
    client.force_login(create_user)
    return client


def post_confirm(client, user_code, **headers):
    return client.post(
        CONFIRM_URL,
        data=json.dumps({"code": user_code, "action": "connect"}),
        content_type="application/json",
        **headers,
    )


@pytest.mark.contract
class TestDeviceConfirmOrigin:
    @pytest.mark.django_db
    def test_same_origin_is_accepted(self, browser, user_code):
        response = post_confirm(browser, user_code, HTTP_ORIGIN="http://testserver")

        assert response.status_code == status.HTTP_200_OK
        assert response.json() == {"status": "approved"}

    @pytest.mark.django_db
    def test_a_configured_plane_origin_is_accepted(self, browser, user_code, settings):
        settings.CORS_ALLOWED_ORIGINS = ["https://plane.example.com"]
        from plane.authentication.session import allowed_origins

        allowed_origins.cache_clear()
        try:
            response = post_confirm(browser, user_code, HTTP_ORIGIN="https://plane.example.com")
        finally:
            allowed_origins.cache_clear()

        assert response.status_code == status.HTTP_200_OK

    @pytest.mark.django_db
    @pytest.mark.parametrize("origin", ["https://evil.example", "null"])
    def test_foreign_or_null_origin_is_refused(self, browser, user_code, origin):
        response = post_confirm(browser, user_code, HTTP_ORIGIN=origin)

        assert response.status_code == status.HTTP_403_FORBIDDEN
        assert DeviceAuthorization.objects.get().status == "pending"

    @pytest.mark.django_db
    def test_missing_origin_is_refused(self, browser, user_code):
        response = post_confirm(browser, user_code)

        assert response.status_code == status.HTTP_403_FORBIDDEN
        assert DeviceAuthorization.objects.get().status == "pending"

    @pytest.mark.django_db
    def test_no_session_changes_nothing(self, user_code):
        response = post_confirm(Client(), user_code, HTTP_ORIGIN="http://testserver")

        assert response.status_code in (status.HTTP_401_UNAUTHORIZED, status.HTTP_403_FORBIDDEN)
        grant = DeviceAuthorization.objects.get()
        assert grant.status == "pending"
        assert grant.user_id is None
