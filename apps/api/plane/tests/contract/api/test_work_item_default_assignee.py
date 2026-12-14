# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from unittest.mock import patch

import pytest
from rest_framework import status

from plane.db.models import Issue, Project, ProjectMember, State, User, WorkspaceMember


@pytest.fixture
def project(db, workspace, create_user):
    """A project whose default assignee is its only admin member."""
    project = Project.objects.create(
        name="Test Project",
        identifier="TP",
        workspace=workspace,
        created_by=create_user,
        default_assignee=create_user,
    )
    ProjectMember.objects.create(project=project, member=create_user, role=20, is_active=True)
    State.objects.create(
        name="Backlog",
        color="#000000",
        group="backlog",
        default=True,
        project=project,
        workspace=workspace,
        created_by=create_user,
    )
    return project


def list_url(workspace, project):
    return f"/api/v1/workspaces/{workspace.slug}/projects/{project.id}/work-items/"


@pytest.mark.contract
class TestWorkItemDefaultAssignee:
    @pytest.mark.django_db
    def test_create_without_the_parameter_gets_the_default_assignee(
        self, api_key_client, workspace, project, create_user
    ):
        with patch("plane.api.views.issue.issue_activity"), patch("plane.api.views.issue.model_activity"):
            response = api_key_client.post(list_url(workspace, project), {"name": "Task"}, format="json")

        assert response.status_code == status.HTTP_201_CREATED
        issue = Issue.objects.get(name="Task")
        assert list(issue.assignees.values_list("id", flat=True)) == [create_user.id]

    @pytest.mark.django_db
    def test_create_with_default_assignee_false_leaves_the_item_unassigned(self, api_key_client, workspace, project):
        with patch("plane.api.views.issue.issue_activity"), patch("plane.api.views.issue.model_activity"):
            response = api_key_client.post(
                list_url(workspace, project) + "?default_assignee=false", {"name": "Task"}, format="json"
            )

        assert response.status_code == status.HTTP_201_CREATED
        assert Issue.objects.get(name="Task").assignees.count() == 0

    @pytest.mark.django_db
    def test_an_explicit_assignee_is_kept_when_the_parameter_is_false(self, api_key_client, workspace, project):
        # A member other than the default assignee, so a swap to the default would show.
        member = User.objects.create(email="member@plane.so", username="member-user")
        WorkspaceMember.objects.create(workspace=workspace, member=member, role=15)
        ProjectMember.objects.create(project=project, member=member, role=15, is_active=True)

        with patch("plane.api.views.issue.issue_activity"), patch("plane.api.views.issue.model_activity"):
            response = api_key_client.post(
                list_url(workspace, project) + "?default_assignee=false",
                {"name": "Task", "assignees": [str(member.id)]},
                format="json",
            )

        assert response.status_code == status.HTTP_201_CREATED
        assert list(Issue.objects.get(name="Task").assignees.values_list("id", flat=True)) == [member.id]
