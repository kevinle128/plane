# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import json
import threading

import pytest
from django.db import connection
from rest_framework.test import APIClient

from plane.db.models import (
    ExtensionWebhookDelivery,
    Issue,
    WorkItemMergeRequest,
    WorkItemOcrEvent,
    WorkItemOcrRun,
    WorkItemOcrStep,
    WorkspaceAutomationSetting,
    WorkspaceExtension,
    WorkspaceExtensionKind,
)
from plane.license.utils.encryption import decrypt_data
from plane.tests.extension_fakes import OCR_ADMIN_KEY, OCR_KINDS, OCR_URL, install_fake_ocr, raw_response
from plane.tests.extension_fixtures import make_board, make_issue
from plane.tests.hub_fixtures import REPO, bind_repo, hub_event, post_hub, register_hub, sign
from plane.tests.ocr_fixtures import CHAIN, HEAD_1, HEAD_2, full_chain, ocr_event, post_ocr, register_ocr

pytestmark = [pytest.mark.contract, pytest.mark.django_db]

CONSUMER = "plane:plane.example.test:test-workspace"
ALL_KINDS = sorted(OCR_KINDS)


@pytest.fixture(autouse=True)
def web_url(settings):
    settings.WEB_URL = "https://plane.example.test"
    settings.OCR_WEBHOOK_BASE = ""


@pytest.fixture
def fake(mocker):
    return install_fake_ocr(mocker)


@pytest.fixture
def admin_client(session_client):
    return session_client


@pytest.fixture
def task(workspace, create_user):
    board = make_board(workspace, create_user, "NT")
    bind_repo(board.project)
    issue = make_issue(board)
    return issue, f"fix/NT-{issue.sequence_id}-x"


def ocr_url(workspace, suffix=""):
    return f"/api/workspaces/{workspace.slug}/extensions/ocr/{suffix}"


def save(api, workspace, **overrides):
    body = {"base_url": OCR_URL, "admin_key": OCR_ADMIN_KEY, "kinds": ALL_KINDS}
    body.update(overrides)
    body = {key: value for key, value in body.items() if value is not None}
    return api.put(ocr_url(workspace), body, format="json")


def row_for(workspace):
    return WorkspaceExtension.objects.get(workspace=workspace, kind=WorkspaceExtensionKind.OCR)


def timeline_url(issue):
    return f"/api/workspaces/{issue.workspace.slug}/projects/{issue.project_id}/issues/{issue.id}/timeline/"


class TestPermissions:
    def test_member_reads_and_cannot_change(self, member_client, workspace, fake):
        assert member_client.get(ocr_url(workspace)).status_code == 404
        assert save(member_client, workspace).status_code == 403
        assert member_client.delete(ocr_url(workspace)).status_code == 403
        assert fake.calls == []

    def test_guest_cannot_read(self, guest_client, workspace):
        assert guest_client.get(ocr_url(workspace)).status_code == 403
        assert guest_client.get(ocr_url(workspace, "deliveries/")).status_code == 403


class TestSave:
    def test_registers_the_subscription_without_providers_and_hides_the_secrets(self, admin_client, workspace, fake):
        response = save(admin_client, workspace, kinds=["chain.finished", "review.started"])

        assert response.status_code == 200
        body = response.json()
        assert body["kind"] == "ocr" and body["status"] == "registered" and body["has_admin_key"] is True
        assert body["kinds"] == ["chain.finished", "review.started"] and "providers" not in body
        assert OCR_ADMIN_KEY not in json.dumps(body) and "secret" not in json.dumps(body)

        row = row_for(workspace)
        assert decrypt_data(row.admin_key) == OCR_ADMIN_KEY
        assert fake.subscriptions[CONSUMER] == {
            "url": "https://plane.example.test/api/v1/integrations/ocr/webhook/test-workspace/",
            "secret": decrypt_data(row.webhook_secret),
            "kinds": ["chain.finished", "review.started"],
        }
        assert set(fake.last("PUT", "/api/subscriptions/{consumer}")["body"]) == {"url", "secret", "kinds"}
        assert fake.count("GET", "/api/admin/check") == 1

    def test_the_webhook_base_setting_is_used_with_the_workspace_slug(self, admin_client, workspace, fake, settings):
        settings.OCR_WEBHOOK_BASE = "http://10.43.242.68:8000/api/v1/integrations/ocr/webhook/"

        save(admin_client, workspace)

        assert fake.subscriptions[CONSUMER]["url"] == (
            "http://10.43.242.68:8000/api/v1/integrations/ocr/webhook/test-workspace/"
        )

    def test_the_address_given_on_save_is_registered_stored_and_returned(self, admin_client, workspace, fake):
        address = "http://plane-api.internal:8000/api/v1/integrations/ocr/webhook/test-workspace/"

        response = save(admin_client, workspace, webhook_url=address)

        assert response.status_code == 200, response.json()
        assert response.json()["webhook_url"] == address
        assert fake.subscriptions[CONSUMER]["url"] == address
        assert row_for(workspace).config["webhook_url"] == address
        assert admin_client.get(ocr_url(workspace)).json()["webhook_url"] == address

    def test_the_default_address_is_returned_when_none_is_given(self, admin_client, workspace, fake):
        default = "https://plane.example.test/api/v1/integrations/ocr/webhook/test-workspace/"

        response = save(admin_client, workspace)

        assert response.json()["webhook_url"] == default
        assert "webhook_url" not in row_for(workspace).config
        assert admin_client.get(ocr_url(workspace)).json()["webhook_url"] == default

    def test_the_default_address_typed_in_the_form_is_not_stored(self, admin_client, workspace, fake):
        default = "https://plane.example.test/api/v1/integrations/ocr/webhook/test-workspace/"

        response = save(admin_client, workspace, webhook_url=default)

        assert response.status_code == 200 and response.json()["webhook_url"] == default
        assert "webhook_url" not in row_for(workspace).config

    def test_saving_again_with_a_new_address_registers_it_and_keeps_the_choices(self, admin_client, workspace, fake):
        save(admin_client, workspace, kinds=["review.started", "chain.finished"])
        address = "http://plane-api.internal:8000/api/v1/integrations/ocr/webhook/test-workspace/"

        response = save(
            admin_client, workspace, admin_key=None, kinds=["review.started", "chain.finished"], webhook_url=address
        )

        assert response.status_code == 200, response.json()
        assert fake.subscriptions[CONSUMER]["url"] == address
        assert fake.subscriptions[CONSUMER]["kinds"] == ["review.started", "chain.finished"]
        config = row_for(workspace).config
        assert config["webhook_url"] == address and config["kinds"] == ["review.started", "chain.finished"]

    def test_clearing_the_address_goes_back_to_the_default(self, admin_client, workspace, fake):
        save(admin_client, workspace, webhook_url="http://plane-api.internal:8000/hook/")

        response = save(admin_client, workspace, admin_key=None, webhook_url="")

        assert response.status_code == 200
        assert fake.subscriptions[CONSUMER]["url"] == (
            "https://plane.example.test/api/v1/integrations/ocr/webhook/test-workspace/"
        )
        assert "webhook_url" not in row_for(workspace).config

    @pytest.mark.parametrize(
        "address",
        [
            "not a url",
            "ftp://plane.example.test/hook",
            "http://" + "a" * 1000,
            "http://[::1",
            "http://[not-ipv6]/hook",
            "http://plane-api:abc/hook",
            "http://plane-api:99999/hook",
            "http://plane api/hook",
            "http://user:secret@plane-api/hook",
            "http://plane-api/hook#part",
        ],
    )
    def test_an_invalid_address_is_refused_before_calling_ocr(self, admin_client, workspace, fake, address):
        response = save(admin_client, workspace, webhook_url=address)

        assert response.status_code == 400 and response.json() == {"error": "ocr_webhook_url_invalid"}
        assert fake.calls == []
        assert not WorkspaceExtension.objects.filter(workspace=workspace).exists()

    def test_a_wrong_key_is_refused_as_ocr_key_invalid(self, admin_client, workspace, fake):
        response = save(admin_client, workspace, admin_key="wrong-key")

        assert response.status_code == 400 and response.json() == {"error": "ocr_key_invalid"}
        assert not WorkspaceExtension.objects.filter(workspace=workspace).exists()

    def test_a_refused_read_key_is_ocr_key_invalid(self, admin_client, workspace, fake):
        fake.overrides[("GET", "/api/admin/check")] = raw_response(403, {"error": "forbidden"})

        assert save(admin_client, workspace).json() == {"error": "ocr_key_invalid"}

    def test_a_503_of_ocr_becomes_ocr_error_502(self, admin_client, workspace, fake):
        fake.overrides[("GET", "/api/admin/check")] = raw_response(503, {"error": "no token"})

        response = save(admin_client, workspace)

        assert response.status_code == 502 and response.json() == {"error": "ocr_error"}
        assert not WorkspaceExtension.objects.filter(workspace=workspace).exists()

    def test_a_missing_key_is_refused_on_the_first_save(self, admin_client, workspace, fake):
        assert save(admin_client, workspace, admin_key="").json() == {"error": "admin_key_required"}

    def test_saving_again_keeps_the_stored_key_and_secret_only_for_the_same_url(self, admin_client, workspace, fake):
        save(admin_client, workspace)
        secret = decrypt_data(row_for(workspace).webhook_secret)

        assert save(admin_client, workspace, admin_key=None, kinds=["chain.finished"]).status_code == 200
        assert fake.subscriptions[CONSUMER]["secret"] == secret and fake.subscriptions[CONSUMER]["kinds"] == [
            "chain.finished"
        ]

        other = save(admin_client, workspace, admin_key=None, base_url="http://10.42.0.2:3013")
        assert other.status_code == 400 and other.json() == {"error": "admin_key_required"}

    @pytest.mark.parametrize(
        ("change", "code"),
        [
            ({"kinds": []}, "ocr_kinds_invalid"),
            ({"kinds": ["review.started", "deployed"]}, "ocr_kinds_invalid"),
            ({"kinds": "chain.finished"}, "ocr_kinds_invalid"),
            ({"base_url": "ftp://ocr"}, "ocr_bad_url"),
        ],
    )
    def test_refuses_a_bad_request_before_calling_ocr(self, admin_client, workspace, fake, change, code):
        assert save(admin_client, workspace, **change).json() == {"error": code}
        assert fake.calls == []

    def test_a_private_address_is_refused_unless_listed(self, admin_client, workspace, settings):
        settings.EXTENSION_ALLOWED_HOSTS = []
        settings.EXTENSION_ALLOWED_IPS = []

        response = save(admin_client, workspace, base_url="http://10.42.0.1:3013")

        assert response.status_code == 400 and response.json() == {"error": "ocr_bad_url"}

    def test_the_listing_returns_the_ocr_row(self, admin_client, workspace, fake):
        save(admin_client, workspace)

        rows = admin_client.get(f"/api/workspaces/{workspace.slug}/extensions/").json()["extensions"]

        assert [row["kind"] for row in rows] == ["ocr"] and "providers" not in rows[0]


class TestDisable:
    def test_deletes_the_subscription_and_removes_the_key(self, admin_client, workspace, fake):
        save(admin_client, workspace)

        response = admin_client.delete(ocr_url(workspace))

        assert response.status_code == 200 and response.json()["remote_errors"] == []
        assert fake.subscriptions == {}
        row = row_for(workspace)
        assert row.status == "disabled" and row.admin_key == "" and row.webhook_secret == ""

    def test_clears_the_key_even_when_ocr_fails(self, admin_client, workspace, fake):
        save(admin_client, workspace)
        fake.overrides[("DELETE", "/api/subscriptions/{consumer}")] = raw_response(503, {"error": "down"})

        response = admin_client.delete(ocr_url(workspace))

        assert response.json()["remote_errors"] == ["ocr_error"]
        assert row_for(workspace).admin_key == ""

    def test_nothing_to_disable_is_404(self, admin_client, workspace, fake):
        assert admin_client.delete(ocr_url(workspace)).status_code == 404


class TestReceiver:
    def test_a_chain_of_seven_events_builds_one_run_with_two_rounds(self, api_client, workspace, task):
        _, branch = task
        register_ocr(workspace)
        for body in full_chain(branch=branch):
            assert post_ocr(api_client, workspace, body).json() == {"status": "applied"}

        run = WorkItemOcrRun.objects.get()
        assert (run.chain_id, run.rounds, run.max_rounds, run.result, run.head_sha) == (CHAIN, 2, 3, "passed", HEAD_2)
        steps = list(run.steps.order_by("round", "step"))
        assert [(s.round, s.step, s.status) for s in steps] == [
            (1, "fix", "done"),
            (1, "review", "done"),
            (2, "review", "done"),
        ]
        review = run.steps.get(round=1, step="review")
        assert review.session_id == "review-session-1" and review.session_ids == [
            "review-session-1",
            "review-session-1b",
        ]
        assert review.findings == 2 and review.harness == "Codex"
        fix = run.steps.get(round=1, step="fix")
        assert fix.commit_sha == HEAD_2 and fix.fixed == 2 and fix.harness == "Claude Code"
        mr = WorkItemMergeRequest.objects.get()
        assert (mr.ocr_result, mr.ocr_sha) == ("passed", HEAD_2) and mr.issue is not None
        assert WorkItemOcrEvent.objects.count() == 7

    def test_events_in_reverse_order_end_in_the_same_state(self, api_client, workspace, task):
        _, branch = task
        register_ocr(workspace)
        for body in reversed(full_chain(branch=branch)):
            assert post_ocr(api_client, workspace, body).status_code == 200

        run = WorkItemOcrRun.objects.get()
        assert (run.rounds, run.result, run.head_sha) == (2, "passed", HEAD_2)
        review = run.steps.get(round=1, step="review")
        assert review.status == "done" and review.session_id == "review-session-1" and review.started_at is not None
        assert WorkItemOcrStep.objects.count() == 3

    def test_a_started_step_has_no_session_id_and_runs(self, api_client, workspace):
        register_ocr(workspace)
        post_ocr(api_client, workspace, ocr_event("review.started"))

        step = WorkItemOcrStep.objects.get()
        assert (step.status, step.session_id, step.session_ids) == ("running", "", [])
        assert WorkItemOcrRun.objects.get().result == ""

    def test_a_failed_step_keeps_its_state(self, api_client, workspace):
        register_ocr(workspace)
        data = {
            "sessionId": "",
            "sessionIds": [],
            "harness": "Codex",
            "findings": 0,
            "startedAt": ocr_event()["occurredAt"],
            "finishedAt": ocr_event(minutes=3)["occurredAt"],
            "status": "timed_out",
            "reportOnly": False,
        }
        post_ocr(api_client, workspace, ocr_event("review.finished", minutes=3, data=data))

        assert WorkItemOcrStep.objects.get().status == "timed_out"

    def test_an_older_chain_finished_after_a_newer_one_changes_nothing(self, api_client, workspace):
        register_ocr(workspace)
        newer = ocr_event("chain.finished", round=2, minutes=19, head_sha=HEAD_2)
        older = ocr_event(
            "chain.finished",
            round=1,
            minutes=9,
            head_sha=HEAD_1,
            data={
                "result": "failed",
                "reason": "boom",
                "rounds": 1,
                "finishedAt": "2026-12-15T02:09:00Z",
                "headSha": HEAD_1,
            },
        )
        post_ocr(api_client, workspace, newer)
        post_ocr(api_client, workspace, older)

        run = WorkItemOcrRun.objects.get()
        mr = WorkItemMergeRequest.objects.get()
        assert (run.result, run.reason, run.head_sha) == ("passed", "", HEAD_2)
        assert (mr.ocr_result, mr.ocr_sha) == ("passed", HEAD_2)

    def test_a_needs_person_result_with_a_partial_review_reason_is_stored(self, api_client, workspace):
        register_ocr(workspace)
        data = {
            "result": "needs_person",
            "reason": "partial_review",
            "rounds": 1,
            "finishedAt": "2026-12-15T02:09:00Z",
            "headSha": HEAD_1,
        }

        response = post_ocr(api_client, workspace, ocr_event("chain.finished", minutes=9, data=data))

        assert response.json() == {"status": "applied"}
        run = WorkItemOcrRun.objects.get()
        assert (run.result, run.reason) == ("needs_person", "partial_review")
        assert WorkItemMergeRequest.objects.get().ocr_result == "needs_person"

    def test_a_bad_signature_is_401_and_stores_nothing(self, api_client, workspace):
        register_ocr(workspace)

        response = post_ocr(api_client, workspace, ocr_event(), signature="sha256=" + "0" * 64)

        assert response.status_code == 401 and not WorkItemOcrEvent.objects.exists()

    def test_the_hub_secret_does_not_sign_for_ocr(self, api_client, workspace):
        register_ocr(workspace)
        raw = json.dumps(ocr_event()).encode()

        assert post_ocr(api_client, workspace, raw, signature=sign(raw, "x" * 32)).status_code == 401

    def test_a_repeated_event_id_is_stored_once(self, api_client, workspace):
        register_ocr(workspace)
        body = ocr_event("review.started")

        first = post_ocr(api_client, workspace, body)
        second = post_ocr(api_client, workspace, body)

        assert first.json() == {"status": "applied"} and second.json() == {"status": "duplicate"}
        assert WorkItemOcrEvent.objects.count() == 1 and ExtensionWebhookDelivery.objects.count() == 1

    def test_an_unknown_kind_is_ignored_with_200(self, api_client, workspace):
        register_ocr(workspace)

        response = post_ocr(api_client, workspace, {**ocr_event(), "kind": "deploy.started"})

        assert response.status_code == 200 and response.json() == {"status": "ignored"}

    @pytest.mark.parametrize(
        "change",
        [{"number": 0}, {"contract": "ocr-event v2"}, {"id": "bad"}, {"occurredAt": "yesterday"}, {"provider": "svn"}],
    )
    def test_a_broken_envelope_is_400(self, api_client, workspace, change):
        register_ocr(workspace)

        assert post_ocr(api_client, workspace, {**ocr_event(), **change}).status_code == 400
        assert not WorkItemOcrEvent.objects.exists()

    def test_a_merge_request_number_above_ten_thousand_is_accepted(self, api_client, workspace):
        register_ocr(workspace)

        assert post_ocr(api_client, workspace, ocr_event(number=12345)).json() == {"status": "applied"}
        assert WorkItemMergeRequest.objects.get().number == 12345

    @pytest.mark.parametrize(
        ("kind", "field"),
        [
            ("review.started", "harness"),
            ("review.finished", "commitSha"),
            ("fix.finished", "commitUrl"),
            ("chain.finished", "reason"),
            ("chain.finished", "headSha"),
        ],
    )
    def test_a_non_string_optional_field_is_400_and_stores_nothing(self, api_client, workspace, kind, field):
        register_ocr(workspace)
        body = ocr_event(kind)
        body["data"][field] = 42

        assert post_ocr(api_client, workspace, body).status_code == 400
        assert not ExtensionWebhookDelivery.objects.exists()

    def test_a_finished_step_with_a_bad_status_is_400_and_stores_nothing(self, api_client, workspace):
        register_ocr(workspace)
        body = ocr_event("review.finished")
        body["data"]["status"] = "weird"

        assert post_ocr(api_client, workspace, body).status_code == 400
        assert not ExtensionWebhookDelivery.objects.exists()

    def test_a_workspace_without_the_extension_is_404(self, api_client, workspace):
        assert post_ocr(api_client, workspace, ocr_event()).status_code == 404

    def test_an_event_without_a_task_is_stored_unlinked(self, api_client, workspace):
        register_ocr(workspace)

        post_ocr(api_client, workspace, ocr_event(branch="feature/no-key"))

        mr = WorkItemMergeRequest.objects.get()
        assert mr.issue is None and WorkItemOcrEvent.objects.get().merge_request_id == mr.id

    def test_ocr_before_the_hub_opened_event_still_links(self, api_client, workspace, task):
        issue, branch = task
        register_ocr(workspace)
        register_hub(workspace)
        post_ocr(api_client, workspace, ocr_event(branch=branch))
        assert WorkItemMergeRequest.objects.get().issue_id == issue.id

        assert post_hub(api_client, workspace, hub_event("opened", branch=branch)).status_code == 200
        mr = WorkItemMergeRequest.objects.get()
        assert mr.issue_id == issue.id and mr.title == "Fix the bonus"

    def test_ocr_that_links_a_request_merged_before_moves_the_task_to_done(
        self, api_client, workspace, create_user, mock_celery
    ):
        board = make_board(workspace, create_user, "NT")
        bind_repo(board.project)
        issue = make_issue(board, state=board.in_progress)
        WorkspaceAutomationSetting.objects.create(workspace=workspace, auto_change_task_state=True)
        register_ocr(workspace)
        register_hub(workspace)
        # The hub sent ``merged`` without a branch, so the request could not link.
        assert post_hub(api_client, workspace, hub_event("merged", branch=None)).status_code == 200
        assert Issue.objects.get(pk=issue.pk).state.name == "In Progress"

        post_ocr(api_client, workspace, ocr_event(branch=f"fix/NT-{issue.sequence_id}-x"))

        assert WorkItemMergeRequest.objects.get().issue_id == issue.id
        assert Issue.objects.get(pk=issue.pk).state.name == "Done"

    def test_a_hub_event_after_ocr_keeps_the_ocr_fields(self, api_client, workspace, task):
        _, branch = task
        register_ocr(workspace)
        register_hub(workspace)
        post_ocr(
            api_client, workspace, ocr_event("chain.finished", round=2, minutes=19, head_sha=HEAD_2, branch=branch)
        )

        post_hub(api_client, workspace, hub_event("ci.finished", minutes=20, head_sha=HEAD_2, branch=branch))

        mr = WorkItemMergeRequest.objects.get()
        assert (mr.ocr_result, mr.ocr_sha, mr.pipeline_status, mr.pipeline_sha) == ("passed", HEAD_2, "passed", HEAD_2)


@pytest.mark.django_db(transaction=True)
class TestConcurrency:
    def test_a_hub_ci_event_and_an_ocr_result_in_two_threads_keep_both_fields(self, api_client, workspace, task):
        _, branch = task
        register_ocr(workspace)
        register_hub(workspace)
        post_hub(api_client, workspace, hub_event("opened", branch=branch))
        errors = []
        statuses = []

        def send(call):
            try:
                # The test client is not thread safe: each thread gets its own.
                statuses.append(call(APIClient()).status_code)
            except Exception as error:  # noqa: BLE001 - reported below
                errors.append(error)
            finally:
                connection.close()

        threads = [
            threading.Thread(
                target=send,
                args=(
                    lambda client: post_hub(
                        client, workspace, hub_event("ci.finished", minutes=20, head_sha=HEAD_2, branch=branch)
                    ),
                ),
            ),
            threading.Thread(
                target=send,
                args=(
                    lambda client: post_ocr(
                        client,
                        workspace,
                        ocr_event("chain.finished", round=2, minutes=21, head_sha=HEAD_2, branch=branch),
                    ),
                ),
            ),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
            assert not thread.is_alive()

        assert errors == [] and statuses == [200, 200]
        mr = WorkItemMergeRequest.objects.get()
        assert (mr.pipeline_status, mr.pipeline_sha, mr.ocr_result, mr.ocr_sha) == ("passed", HEAD_2, "passed", HEAD_2)


class TestDeliveries:
    def test_started_and_finished_events_and_unlinked_ones_are_listed_newest_first(
        self, admin_client, api_client, workspace, task
    ):
        issue, branch = task
        register_ocr(workspace)
        post_ocr(api_client, workspace, ocr_event("review.started", branch=branch))
        post_ocr(api_client, workspace, ocr_event("review.finished", minutes=6, branch=branch))
        post_ocr(api_client, workspace, ocr_event("chain.finished", round=2, minutes=9, number=9, branch="feature/x"))

        rows = admin_client.get(ocr_url(workspace, "deliveries/")).json()["deliveries"]

        assert [(r["kind"], r["linked_key"], r["number"]) for r in rows] == [
            ("chain.finished", None, 9),
            ("review.finished", f"NT-{issue.sequence_id}", 7),
            ("review.started", f"NT-{issue.sequence_id}", 7),
        ]
        assert rows[0]["result"] == "passed" and rows[0]["rounds"] == 2 and rows[0]["round"] == 2
        assert rows[1]["harness"] == "Codex" and rows[1]["findings"] == 2 and rows[1]["round"] == 1
        assert rows[0]["repo"] == REPO and rows[0]["provider"] == "gitlab"

    def test_a_delivery_without_a_merge_request_is_listed_unlinked(self, admin_client, workspace):
        register_ocr(workspace)
        WorkItemOcrEvent.objects.create(
            workspace=workspace,
            provider="gitlab",
            repo=REPO,
            number=3,
            branch="feature/y",
            event_id="ocr:abc:r1:review.started",
            kind="review.started",
            occurred_at="2026-12-15T02:00:00Z",
        )

        rows = admin_client.get(ocr_url(workspace, "deliveries/")).json()["deliveries"]

        assert [(r["number"], r["linked_key"], r["branch"]) for r in rows] == [(3, None, "feature/y")]

    def test_returns_only_the_last_twenty_and_the_last_delivery_time(self, admin_client, api_client, workspace):
        register_ocr(workspace)
        for index in range(25):
            post_ocr(api_client, workspace, ocr_event(number=index + 1, minutes=index, chain=f"chain{index}"))

        assert len(admin_client.get(ocr_url(workspace, "deliveries/")).json()["deliveries"]) == 20
        assert admin_client.get(ocr_url(workspace)).json()["last_delivery_at"] is not None

    def test_a_member_does_not_see_the_key_of_a_hidden_project(self, api_client, workspace, task):
        from plane.tests.agent_git_fixtures import client_for_user, make_workspace_user

        issue, branch = task
        register_ocr(workspace)
        post_ocr(api_client, workspace, ocr_event(branch=branch))
        client = client_for_user(make_workspace_user(workspace, 15))

        rows = client.get(ocr_url(workspace, "deliveries/")).json()["deliveries"]

        assert [(r["linked_key"], r["branch"]) for r in rows] == [(None, "")]


class TestTimeline:
    def test_returns_the_runs_with_their_steps_next_to_the_merge_requests(
        self, admin_client, api_client, workspace, task
    ):
        issue, branch = task
        register_ocr(workspace)
        register_hub(workspace)
        post_hub(api_client, workspace, hub_event("opened", branch=branch))
        for body in full_chain(branch=branch):
            post_ocr(api_client, workspace, body)

        body = admin_client.get(timeline_url(issue)).json()

        assert body["sessions"] == [] and len(body["merge_requests"]) == 1
        [run] = body["ocr_runs"]
        assert (run["chain_id"], run["rounds"], run["max_rounds"], run["result"]) == (CHAIN, 2, 3, "passed")
        assert (run["repo"], run["number"], run["merge_request_id"]) == (REPO, 7, body["merge_requests"][0]["id"])
        assert [(s["round"], s["step"]) for s in run["steps"]] == [(1, "review"), (1, "fix"), (2, "review")]
        assert run["steps"][0]["session_id"] == "review-session-1"
        assert run["steps"][0]["session_ids"] == ["review-session-1", "review-session-1b"]

    def test_runs_of_other_tasks_are_not_returned(self, admin_client, api_client, workspace, task):
        issue, branch = task
        register_ocr(workspace)
        post_ocr(api_client, workspace, ocr_event(branch="fix/NT-999-other"))

        assert admin_client.get(timeline_url(issue)).json()["ocr_runs"] == []


class TestValidated:
    def finish(
        self, api_client, workspace, branch, *, pipeline_sha, ocr_sha, ocr_result="passed", pipeline_status="passed"
    ):
        post_hub(api_client, workspace, hub_event("opened", branch=branch, minutes=0))
        post_hub(
            api_client,
            workspace,
            hub_event("pushed", branch=branch, minutes=1, head_sha=HEAD_2, data={"after": HEAD_2, "url": "u"}),
        )
        post_hub(
            api_client,
            workspace,
            hub_event(
                "ci.finished",
                branch=branch,
                minutes=2,
                head_sha=pipeline_sha,
                data={"scope": "pipeline", "name": "pipeline", "status": pipeline_status, "url": "p", "runId": "1"},
            ),
        )
        data = {
            "result": ocr_result,
            "reason": "",
            "rounds": 1,
            "finishedAt": "2026-12-15T02:03:00Z",
            "headSha": ocr_sha,
        }
        post_ocr(
            api_client, workspace, ocr_event("chain.finished", minutes=3, branch=branch, head_sha=ocr_sha, data=data)
        )

    def flags(self, admin_client, issue):
        body = admin_client.get(timeline_url(issue)).json()
        return body["merge_requests"][0]["validated"], [run["validated"] for run in body["ocr_runs"]]

    @pytest.fixture(autouse=True)
    def extensions(self, workspace):
        register_ocr(workspace)
        register_hub(workspace)

    def test_both_passed_on_the_head_is_validated(self, admin_client, api_client, workspace, task):
        issue, branch = task
        self.finish(api_client, workspace, branch, pipeline_sha=HEAD_2, ocr_sha=HEAD_2)

        assert self.flags(admin_client, issue) == (True, [True])

    def test_the_pipeline_passed_on_an_old_sha_is_not_validated(self, admin_client, api_client, workspace, task):
        issue, branch = task
        self.finish(api_client, workspace, branch, pipeline_sha=HEAD_1, ocr_sha=HEAD_2)

        assert self.flags(admin_client, issue) == (False, [False])

    def test_ocr_passed_on_an_old_sha_is_not_validated(self, admin_client, api_client, workspace, task):
        issue, branch = task
        self.finish(api_client, workspace, branch, pipeline_sha=HEAD_2, ocr_sha=HEAD_1)

        assert self.flags(admin_client, issue)[0] is False
        assert WorkItemMergeRequest.objects.get().head_sha == HEAD_2

    def test_checks_that_finish_on_the_old_head_after_a_push_are_not_validated(
        self, admin_client, api_client, workspace, task
    ):
        issue, branch = task
        post_hub(api_client, workspace, hub_event("opened", branch=branch, minutes=0, head_sha=HEAD_1))
        ci = {"scope": "pipeline", "name": "pipeline", "status": "passed", "url": "p", "runId": "1"}
        post_hub(api_client, workspace, hub_event("ci.finished", branch=branch, minutes=1, head_sha=HEAD_1, data=ci))
        push = {"after": HEAD_2, "url": "u"}
        post_hub(api_client, workspace, hub_event("pushed", branch=branch, minutes=2, head_sha=HEAD_2, data=push))
        data = {"result": "passed", "reason": "", "rounds": 1, "finishedAt": "2026-12-15T02:03:00Z", "headSha": HEAD_1}
        post_ocr(
            api_client, workspace, ocr_event("chain.finished", minutes=3, branch=branch, head_sha=HEAD_1, data=data)
        )

        assert self.flags(admin_client, issue) == (False, [False])
        assert WorkItemMergeRequest.objects.get().head_sha == HEAD_2

    def test_a_rerun_on_the_same_head_takes_the_badge_over(self, admin_client, api_client, workspace, task):
        issue, branch = task
        self.finish(api_client, workspace, branch, pipeline_sha=HEAD_2, ocr_sha=HEAD_2)
        data = {"result": "passed", "reason": "", "rounds": 1, "finishedAt": "2026-12-15T02:09:00Z", "headSha": HEAD_2}
        rerun = ocr_event("chain.finished", chain="bbbbbbbbbbbb", minutes=9, branch=branch, head_sha=HEAD_2, data=data)
        post_ocr(api_client, workspace, rerun)

        assert self.flags(admin_client, issue) == (True, [False, True])

    def test_ocr_needing_a_person_is_not_validated(self, admin_client, api_client, workspace, task):
        issue, branch = task
        self.finish(api_client, workspace, branch, pipeline_sha=HEAD_2, ocr_sha=HEAD_2, ocr_result="needs_person")

        assert self.flags(admin_client, issue) == (False, [False])

    def test_a_failed_pipeline_is_not_validated(self, admin_client, api_client, workspace, task):
        issue, branch = task
        self.finish(api_client, workspace, branch, pipeline_sha=HEAD_2, ocr_sha=HEAD_2, pipeline_status="failed")

        assert self.flags(admin_client, issue)[0] is False

    def test_only_the_passed_run_on_the_head_gets_the_badge(self, admin_client, api_client, workspace, task):
        issue, branch = task
        old = ocr_event("chain.finished", chain="aaaaaaaaaaaa", minutes=0, branch=branch, head_sha=HEAD_1)
        old["data"]["headSha"] = HEAD_1
        post_ocr(api_client, workspace, old)
        self.finish(api_client, workspace, branch, pipeline_sha=HEAD_2, ocr_sha=HEAD_2)

        assert self.flags(admin_client, issue) == (True, [False, True])

    def test_an_empty_head_is_not_validated(self, admin_client, api_client, workspace, task):
        issue, branch = task
        post_hub(api_client, workspace, hub_event("opened", branch=branch, head_sha=None))
        post_ocr(
            api_client,
            workspace,
            ocr_event(
                "chain.finished",
                minutes=3,
                branch=branch,
                head_sha="",
                data={
                    "result": "passed",
                    "reason": "",
                    "rounds": 1,
                    "finishedAt": "2026-12-15T02:03:00Z",
                    "headSha": "",
                },
            ),
        )

        assert self.flags(admin_client, issue) == (False, [False])


def test_request_log_hides_the_admin_key():
    from plane.middleware.logger import BODYLESS_PATH_PATTERNS

    for path in ("/api/workspaces/ws/extensions/ocr/", "/api/workspaces/ws/extensions/ocr"):
        assert any(pattern.match(path) for pattern in BODYLESS_PATH_PATTERNS)
