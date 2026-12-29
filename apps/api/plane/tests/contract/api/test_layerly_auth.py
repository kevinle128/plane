# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""The Layerly key: what it opens, and who a name stands for."""

import unicodedata
import uuid
from urllib.parse import quote

import pytest
from crum import CurrentRequestUserMiddleware, get_current_user
from django.test import RequestFactory
from django.urls import URLResolver

from plane.api.middleware.api_authentication import APIKeyAuthentication
from plane.api.urls import urlpatterns as api_urlpatterns
from plane.db.models import Account, User, Workspace, WorkspaceMember

pytestmark = [pytest.mark.contract, pytest.mark.django_db]

CHECK_URL = "/api/v1/layerly/"
# What encodeURIComponent leaves as it is, besides letters and digits.
URI_COMPONENT_SAFE = "-_.!~*'()"


@pytest.fixture
def layerly(workspace, create_user):
    from plane.extensions import layerly

    return layerly


@pytest.fixture
def key(layerly, workspace, create_user):
    return layerly.create_key(workspace, create_user)[1]


def check(api, key=None, name=None):
    headers = {}
    if key is not None:
        headers["HTTP_X_API_KEY"] = key
    if name is not None:
        headers["HTTP_X_PLANE_USER_NAME"] = name
    return api.get(CHECK_URL, **headers)


def encoded(name):
    return quote(name, safe=URI_COMPONENT_SAFE)


def member(workspace, first_name, *, active=True, **user_fields):
    user = User.objects.create(
        email=f"{uuid.uuid4().hex[:10]}@example.test",
        username=uuid.uuid4().hex,
        first_name=first_name,
        **user_fields,
    )
    WorkspaceMember.objects.create(workspace=workspace, member=user, role=15, is_active=active)
    return user


def refused(layerly, workspace, name, code, status):
    from plane.extensions.common import ExtensionError

    with pytest.raises(ExtensionError) as error:
        layerly.find_user(workspace, name)
    assert (error.value.code, error.value.http_status) == (code, status)


class TestCheckRoute:
    def test_a_good_key_names_its_workspace(self, api_client, workspace, key):
        response = check(api_client, key)

        assert response.status_code == 200
        assert response.json() == {
            "workspace": {"id": str(workspace.id), "name": "Test Workspace", "slug": "test-workspace"}
        }

    def test_the_id_stays_when_the_name_and_slug_change(self, api_client, workspace, key):
        Workspace.objects.filter(pk=workspace.pk).update(name="Renamed", slug="renamed")

        assert check(api_client, key).json() == {
            "workspace": {"id": str(workspace.id), "name": "Renamed", "slug": "renamed"}
        }

    @pytest.mark.parametrize("sent", [None, "", "plane_layerly_wrong"])
    def test_no_key_and_a_wrong_key_are_401(self, api_client, key, sent):
        response = check(api_client, sent)

        assert response.status_code == 401 and response.json() == {"error": "invalid_key"}

    def test_a_replaced_key_is_401(self, api_client, layerly, workspace, create_user, key):
        new_key = layerly.create_key(workspace, create_user)[1]

        assert check(api_client, key).json() == {"error": "invalid_key"}
        assert check(api_client, new_key).status_code == 200

    def test_a_turned_off_key_is_401(self, api_client, layerly, workspace, key):
        layerly.turn_off(workspace)

        response = check(api_client, key)

        assert response.status_code == 401 and response.json() == {"error": "invalid_key"}

    def test_an_ordinary_key_is_401(self, api_client, api_token, key):
        response = check(api_client, api_token.token)

        assert response.status_code == 401 and response.json() == {"error": "invalid_key"}

    @pytest.mark.parametrize("name", [None, "nobody", "%E0%A4"])
    def test_no_name_is_needed_and_one_that_is_sent_is_ignored(self, api_client, key, name):
        assert check(api_client, key, name).status_code == 200

    def test_a_bad_key_is_401_before_the_name_is_read(self, api_client, key):
        assert check(api_client, "plane_layerly_wrong", "%E0%A4").json() == {"error": "invalid_key"}

    @pytest.mark.parametrize("body, status", [("{}", 405), ("{", 400)])
    def test_an_error_of_the_framework_has_the_same_shape(self, api_client, key, body, status):
        response = api_client.post(CHECK_URL, body, content_type="application/json", HTTP_X_API_KEY=key)

        assert response.status_code == status and response.json() == {"error": "invalid_request"}


class TestNamedUser:
    """A route that needs a user acts as the member that the name stands for."""

    def call(self, key, **headers):
        from rest_framework.response import Response

        from plane.api.views.layerly import LayerlyAPIView

        class WhoAmI(LayerlyAPIView):
            def get(self, request):
                return Response({"user": str(request.user.id), "current": str(get_current_user().id)})

        request = RequestFactory().get("/api/v1/any/", HTTP_X_API_KEY=key, **headers)
        # The middleware tells the models who the author of a row is.
        response = CurrentRequestUserMiddleware(WhoAmI.as_view())(request)
        return response.status_code, response.data

    def test_the_named_member_is_the_user_of_the_request(self, workspace, key):
        user = member(workspace, "Minh")

        assert self.call(key, HTTP_X_PLANE_USER_NAME="minh") == (200, {"user": str(user.id), "current": str(user.id)})

    @pytest.mark.parametrize(
        "headers, status, code",
        [({}, 400, "user_required"), ({"HTTP_X_PLANE_USER_NAME": "Nobody"}, 403, "user_unknown")],
    )
    def test_a_refused_name_answers_its_code(self, key, headers, status, code):
        assert self.call(key, **headers) == (status, {"error": code})


def _leaf_views(patterns):
    for pattern in patterns:
        if isinstance(pattern, URLResolver):
            yield from _leaf_views(pattern.url_patterns)
        else:
            yield pattern.callback


class TestOtherRoutes:
    # Routes that never read an API key: the webhook receivers check a signature and the router root
    # lists links. The Layerly routes have their own check.
    NOT_KEY_ROUTES = {
        "AgentMemoryWebhookEndpoint",
        "GitEventHubWebhookEndpoint",
        "OcrWebhookEndpoint",
        "APIRootView",
    }

    def key_routes(self):
        from plane.api.views.layerly import LayerlyAPIView

        routes, skipped = [], set()
        for callback in _leaf_views(api_urlpatterns):
            view = getattr(callback, "cls", None) or callback.view_class
            if APIKeyAuthentication in view.authentication_classes:
                routes.append(callback)
            elif not issubclass(view, LayerlyAPIView):
                skipped.add(view.__name__)
        assert skipped <= self.NOT_KEY_ROUTES, skipped - self.NOT_KEY_ROUTES
        assert len(routes) > 50
        return routes

    def status_of(self, callback, key, **headers):
        request = RequestFactory().get("/api/v1/any/", HTTP_X_API_KEY=key, **headers)
        return callback(request).status_code

    @pytest.mark.parametrize("headers", [{}, {"HTTP_X_PLANE_USER_NAME": "Test"}])
    def test_the_layerly_key_is_401_on_every_route_that_takes_a_key(self, key, headers):
        opened = [c.__qualname__ for c in self.key_routes() if self.status_of(c, key, **headers) != 401]

        assert opened == []

    def test_the_same_requests_reach_the_key_check_with_an_ordinary_key(self, api_token):
        refused_routes = [c.__qualname__ for c in self.key_routes() if self.status_of(c, api_token.token) == 401]

        assert refused_routes == []

    def test_an_ordinary_key_is_401_on_every_layerly_route(self, api_token):
        from plane.api.views.layerly import LayerlyAPIView

        views = [(c, getattr(c, "cls", None) or c.view_class) for c in _leaf_views(api_urlpatterns)]
        statuses = [self.status_of(c, api_token.token) for c, view in views if issubclass(view, LayerlyAPIView)]

        assert statuses and set(statuses) == {401}

    def test_an_ordinary_key_with_a_name_still_acts_as_its_owner(self, api_client, workspace, create_user, api_token):
        other = member(workspace, "Other")

        response = api_client.get(
            "/api/v1/users/me/", HTTP_X_API_KEY=api_token.token, HTTP_X_PLANE_USER_NAME=other.first_name
        )

        assert response.status_code == 200 and response.json()["id"] == str(create_user.id)


class TestFindUser:
    @pytest.mark.parametrize(
        "stored, sent",
        [
            ("Minh", "Minh"),
            ("Minh", "mINH"),
            ("Đạt", "ĐẠT"),
            ("ĐẠT", "đạt"),
            ("  Minh ", "Minh"),
            ("Minh", "  Minh  "),
            ("dat.nguyen", "dat.nguyen"),
        ],
    )
    def test_one_match(self, layerly, workspace, stored, sent):
        user = member(workspace, stored)

        assert layerly.find_user(workspace, encoded(sent)) == user

    @pytest.mark.parametrize("stored_form, sent_form", [("NFC", "NFD"), ("NFD", "NFC")])
    def test_the_two_unicode_forms_are_the_same_name(self, layerly, workspace, stored_form, sent_form):
        stored = unicodedata.normalize(stored_form, "Nguyễn Đạt")
        user = member(workspace, stored)

        assert layerly.find_user(workspace, encoded(unicodedata.normalize(sent_form, "Nguyễn Đạt"))) == user
        user.refresh_from_db()
        assert user.first_name == stored

    def test_the_same_name_stored_in_both_forms_is_ambiguous(self, layerly, workspace):
        member(workspace, unicodedata.normalize("NFC", "Nguyễn Đạt"))
        member(workspace, unicodedata.normalize("NFD", "Nguyễn Đạt"))

        refused(layerly, workspace, encoded("Nguyễn Đạt"), "user_ambiguous", 403)

    def test_accents_are_part_of_the_name(self, layerly, workspace):
        member(workspace, "Đạt")

        refused(layerly, workspace, "Dat", "user_unknown", 403)

    def test_no_match(self, layerly, workspace):
        refused(layerly, workspace, "Nobody", "user_unknown", 403)

    def test_two_matches(self, layerly, workspace):
        member(workspace, "Minh")
        member(workspace, "MINH ")

        refused(layerly, workspace, "Minh", "user_ambiguous", 403)

    def test_a_member_who_left_does_not_make_a_name_ambiguous(self, layerly, workspace):
        member(workspace, "Minh", active=False)
        stays = member(workspace, "Minh")

        assert layerly.find_user(workspace, "Minh") == stays

    def test_bots_deactivated_users_and_other_workspaces_do_not_match(self, layerly, workspace):
        member(workspace, "Bot", is_bot=True)
        member(workspace, "Gone", is_active=False)
        other = Workspace.objects.create(name="Other", owner=workspace.owner, slug="other")
        member(other, "Elsewhere")

        for name in ("Bot", "Gone", "Elsewhere"):
            refused(layerly, workspace, name, "user_unknown", 403)

    @pytest.mark.parametrize("sent", [None, "", "%20%20"])
    def test_an_empty_name_matches_nobody(self, layerly, workspace, sent):
        member(workspace, "")

        refused(layerly, workspace, sent, "user_required", 400)

    def test_a_vtc_user_is_found_by_name(self, layerly, workspace):
        user = member(workspace, "dat.nguyen")
        Account.objects.create(user=user, provider="vtc", provider_account_id="7", access_token="unused")

        assert layerly.find_user(workspace, "dat.nguyen") == user

    def test_a_percent_encoded_name_is_read(self, layerly, workspace):
        user = member(workspace, "Đạt")

        assert layerly.find_user(workspace, "%C4%90%E1%BA%A0T") == user

    @pytest.mark.parametrize("sent", ["%E0%A4", "%00", "Minh%00", "%zz", "100%", "Minh Anh", "Ä\x90áº¡t"])
    def test_text_that_encode_uri_component_cannot_make_is_refused(self, layerly, workspace, sent):
        member(workspace, "Minh")

        refused(layerly, workspace, sent, "invalid_request", 400)
