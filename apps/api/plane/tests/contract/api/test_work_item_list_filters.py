# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import pytest
from rest_framework import status

from plane.db.models import Issue, Project, ProjectMember, State


@pytest.fixture
def project(db, workspace, create_user):
    project = Project.objects.create(name="Test Project", identifier="TP", workspace=workspace)
    ProjectMember.objects.create(project=project, member=create_user, role=20, is_active=True)
    return project


@pytest.fixture
def states(db, workspace, project):
    return {
        group: State.objects.create(
            name=group.title(),
            color="#000000",
            group=group,
            default=group == "backlog",
            project=project,
            workspace=workspace,
        )
        for group in ("backlog", "unstarted", "started", "completed", "cancelled")
    }


@pytest.fixture
def items(db, workspace, project, states, create_user):
    created = {}
    for name, group in (
        ("Fix login timeout", "backlog"),
        ("Add wallet export", "unstarted"),
        ("Fix wallet rounding", "started"),
        ("Old wallet task", "completed"),
        ("Dropped wallet idea", "cancelled"),
    ):
        created[name] = Issue.objects.create(
            name=name, project=project, workspace=workspace, state=states[group], created_by=create_user
        )
    return created


def list_url(workspace, project):
    return f"/api/v1/workspaces/{workspace.slug}/projects/{project.id}/work-items/"


def names(response):
    return {row["name"] for row in response.json()["results"]}


@pytest.mark.contract
class TestWorkItemListFilters:
    @pytest.mark.django_db
    def test_state_group_keeps_only_the_named_groups(self, api_key_client, workspace, project, items):
        response = api_key_client.get(list_url(workspace, project), {"state_group": "backlog,unstarted,started"})

        assert response.status_code == status.HTTP_200_OK
        assert names(response) == {"Fix login timeout", "Add wallet export", "Fix wallet rounding"}
        assert response.json()["total_results"] == 3

    @pytest.mark.django_db
    def test_a_single_state_group(self, api_key_client, workspace, project, items):
        response = api_key_client.get(list_url(workspace, project), {"state_group": "completed"})

        assert names(response) == {"Old wallet task"}

    @pytest.mark.django_db
    def test_invalid_state_group_is_400(self, api_key_client, workspace, project, items):
        # Triage items never appear in this list, so triage is not a filter value.
        for value in ("open", "backlog,open", ",", "triage", "backlog,triage"):
            response = api_key_client.get(list_url(workspace, project), {"state_group": value})
            assert response.status_code == status.HTTP_400_BAD_REQUEST
            assert response.json() == {"error": "invalid_state_group"}

    @pytest.mark.django_db
    def test_search_matches_the_name(self, api_key_client, workspace, project, items):
        response = api_key_client.get(list_url(workspace, project), {"search": "WALLET"})

        assert names(response) == {
            "Add wallet export",
            "Fix wallet rounding",
            "Old wallet task",
            "Dropped wallet idea",
        }

    @pytest.mark.django_db
    def test_search_matches_the_sequence_id(self, api_key_client, workspace, project, items):
        target = items["Fix wallet rounding"]

        response = api_key_client.get(list_url(workspace, project), {"search": f"TP-{target.sequence_id}"})

        assert "Fix wallet rounding" in names(response)

    @pytest.mark.django_db
    def test_search_ignores_a_number_too_large_for_a_sequence_id(self, api_key_client, workspace, project, items):
        # A run longer than Python's int conversion limit must not raise either.
        response = api_key_client.get(list_url(workspace, project), {"search": "9" * 5000})
        assert response.status_code == status.HTTP_200_OK
        response = api_key_client.get(list_url(workspace, project), {"search": "99999999999999"})

        assert response.status_code == status.HTTP_200_OK
        assert names(response) == set()

    @pytest.mark.django_db
    def test_filters_work_with_expand_and_pagination(self, api_key_client, workspace, project, items):
        response = api_key_client.get(
            list_url(workspace, project),
            {"state_group": "backlog,unstarted,started", "search": "wallet", "expand": "state", "per_page": 1},
        )

        body = response.json()
        assert response.status_code == status.HTTP_200_OK
        assert len(body["results"]) == 1
        assert body["total_results"] == 2
        assert body["next_page_results"] is True
        assert body["results"][0]["state"]["group"] in ("unstarted", "started")

    @pytest.mark.django_db
    def test_without_filters_every_item_is_listed(self, api_key_client, workspace, project, items):
        response = api_key_client.get(list_url(workspace, project))

        assert len(names(response)) == 5
