# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""The first name is the Agent-Memory username of a user, so it is unique among active users."""

import pytest

from plane.app.serializers import UserSerializer
from plane.db.models import Account, User

pytestmark = [pytest.mark.unit, pytest.mark.django_db]

TAKEN = "This name is already taken."


@pytest.fixture
def owner(db):
    return User.objects.create(email="owner@plane.so", username="owner", first_name="intern-minh")


@pytest.fixture
def other(db):
    return User.objects.create(email="other@plane.so", username="other", first_name="other")


def errors(instance, name):
    serializer = UserSerializer(instance=instance, data={"first_name": name}, partial=True)
    serializer.is_valid()
    return serializer.errors.get("first_name")


def test_a_name_of_another_active_user_is_refused(owner, other):
    assert errors(other, "intern-minh") == [TAKEN]


def test_the_check_ignores_case_and_surrounding_spaces(owner, other):
    assert errors(other, "  INTERN-Minh ") == [TAKEN]


def test_own_unchanged_name_is_allowed(owner):
    assert errors(owner, "intern-minh") is None


def test_a_free_name_is_allowed(owner, other):
    assert errors(other, "someone-new") is None


def test_the_name_of_an_inactive_user_is_free(owner, other):
    User.objects.filter(pk=owner.pk).update(is_active=False)

    assert errors(other, "intern-minh") is None


def test_a_url_is_still_refused(other):
    assert errors(other, "https://example.com") == ["First name cannot contain a URL."]


def test_a_vtc_user_with_a_shared_name_may_send_it_unchanged(owner, other):
    User.objects.filter(pk=other.pk).update(first_name="intern-minh")
    other.refresh_from_db()
    Account.objects.create(user=other, provider="vtc", provider_account_id="vtc-other", access_token="")

    assert errors(other, "intern-minh") is None


LOCKED = "Name comes from your VTC account and cannot be changed."


def test_a_vtc_user_cannot_change_the_name(owner):
    Account.objects.create(user=owner, provider="vtc", provider_account_id="vtc-owner", access_token="")

    assert errors(owner, "someone-new") == [LOCKED]


def test_a_vtc_user_may_send_the_unchanged_name(owner):
    Account.objects.create(user=owner, provider="vtc", provider_account_id="vtc-owner", access_token="")

    assert errors(owner, "intern-minh") is None


def test_a_non_vtc_user_may_change_the_name(owner):
    assert errors(owner, "someone-new") is None


def test_a_vtc_user_may_send_an_unchanged_dotted_name(owner):
    User.objects.filter(pk=owner.pk).update(first_name="minh.nguyen")
    owner.refresh_from_db()
    Account.objects.create(user=owner, provider="vtc", provider_account_id="vtc-owner", access_token="")

    assert errors(owner, "minh.nguyen") is None
