# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Parallel polls and confirms must redeem a grant at most once (PostgreSQL row lock)."""

import threading

import pytest
from django.core.cache import cache
from django.db import connection as db_connection
from rest_framework.test import APIClient

from plane.db.models import APIToken, DeviceAuthorization

START_URL = "/auth/device/start/"
TOKEN_URL = "/auth/device/token/"
CONFIRM_URL = "/auth/device/confirm/"


@pytest.fixture(autouse=True)
def _reset_device_throttle_cache():
    cache.delete_pattern("throttle_device_*")
    yield
    cache.delete_pattern("throttle_device_*")


def run_in_parallel(*jobs):
    barrier = threading.Barrier(len(jobs))
    results = [None] * len(jobs)
    errors = []

    def runner(index, job):
        try:
            barrier.wait(timeout=30)
            results[index] = job()
        except Exception as exc:  # surfaced through the errors list
            errors.append(exc)
        finally:
            db_connection.close()

    threads = [threading.Thread(target=runner, args=(i, job)) for i, job in enumerate(jobs)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
        assert not thread.is_alive()
    assert not errors, errors
    return results


@pytest.mark.contract
class TestDeviceRedeemRace:
    @pytest.mark.django_db(transaction=True)
    def test_two_parallel_polls_of_an_approved_grant_create_one_token(self, create_user):
        grant = APIClient().post(START_URL, {}, format="json").json()
        row = DeviceAuthorization.objects.get()
        row.status = "approved"
        row.user = create_user
        row.save()

        def poll():
            return APIClient().post(TOKEN_URL, {"device_code": grant["device_code"]}, format="json")

        responses = run_in_parallel(poll, poll)

        assert sorted(response.status_code for response in responses) == [200, 400]
        assert APIToken.objects.filter(label="Paseo (device)").count() == 1
        assert DeviceAuthorization.objects.get().status == "consumed"

    @pytest.mark.django_db(transaction=True)
    def test_confirm_racing_a_poll_never_creates_two_tokens(self, create_user):
        grant = APIClient().post(START_URL, {}, format="json").json()

        def poll():
            return APIClient().post(TOKEN_URL, {"device_code": grant["device_code"]}, format="json")

        def confirm():
            client = APIClient()
            client.force_authenticate(user=create_user)
            return client.post(
                CONFIRM_URL,
                {"code": grant["user_code"], "action": "connect"},
                format="json",
                HTTP_ORIGIN="http://testserver",
            )

        poll_response, confirm_response = run_in_parallel(poll, confirm)

        assert confirm_response.status_code == 200
        assert poll_response.status_code in (200, 400)
        if poll_response.status_code == 400:
            assert poll_response.json()["error"] == "authorization_pending"
            # The poll must not have overwritten the approval with its stale pending state.
            assert DeviceAuthorization.objects.get().status == "approved"
            assert APIToken.objects.filter(label="Paseo (device)").count() == 0
            # Skip the poll interval, then the next poll redeems the grant.
            DeviceAuthorization.objects.update(last_polled_at=None)
            assert poll().status_code == 200

        grant_row = DeviceAuthorization.objects.get()
        tokens = APIToken.objects.filter(label="Paseo (device)")
        assert tokens.count() == 1
        assert grant_row.status == "consumed"
        assert grant_row.api_token_id == tokens.get().id
