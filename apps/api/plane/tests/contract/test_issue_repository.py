# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from unittest.mock import patch

from django.core.exceptions import ValidationError
import pytest
from rest_framework.test import APIClient

from plane.bgtasks.issue_activities_task import issue_activity
from plane.db.models import Issue, IssueActivity, Project, ProjectMember, ProjectRepositoryBinding


@pytest.fixture
def bindings(workspace, create_user):
    bindings = []
    for identifier in ("MAIN", "OTHER"):
        project = Project.objects.create(name=identifier, identifier=identifier, workspace=workspace)
        ProjectMember.objects.create(project=project, workspace=workspace, member=create_user, role=20)
        bindings.append(
            ProjectRepositoryBinding.objects.create(
                project=project,
                workspace=workspace,
                provider="github",
                host="github.com",
                external_repository_id=identifier,
                full_name=f"example/{identifier.lower()}",
                clone_url=f"https://github.com/example/{identifier.lower()}.git",
                base_ref="main",
            )
        )
    return bindings


@pytest.mark.contract
@pytest.mark.django_db
def test_repository_binding_model_validation_move_and_delete(bindings):
    binding, other = bindings
    invalid = Issue(name="Invalid", project=binding.project, repository_binding=other)
    with pytest.raises(ValidationError, match="Select a repository bound to this project"):
        invalid.clean()

    issue = Issue.objects.create(name="Move", project=binding.project, repository_binding=binding)
    issue.project = other.project
    issue.save(update_fields=["project", "workspace"])
    issue.refresh_from_db()
    assert issue.project_id == other.project_id
    assert issue.repository_binding_id is None

    issue.repository_binding = other
    issue.save(update_fields=["repository_binding"])
    with patch("plane.db.mixins.soft_delete_related_objects.delay"):
        other.delete()
    issue.refresh_from_db()
    assert issue.repository_binding_id is None

    other.deleted_at = None
    other.save(update_fields=["deleted_at"])
    issue.repository_binding = other
    issue.save(update_fields=["repository_binding"])
    other.delete(soft=False)
    issue.refresh_from_db()
    assert issue.repository_binding_id is None


@pytest.mark.contract
@pytest.mark.django_db
@pytest.mark.parametrize(
    "api, collection, update_status, view",
    [
        ("api", "issues", 204, "plane.app.views.issue.base"),
        ("api/v1", "work-items", 200, "plane.api.views.issue"),
    ],
)
def test_write_read_clear_and_log_issue_repository(
    bindings, workspace, create_user, api_token, api, collection, update_status, view
):
    binding, other = bindings
    client = APIClient()
    if api == "api":
        client.force_authenticate(user=create_user)
    else:
        client.credentials(HTTP_X_API_KEY=api_token.token)

    def record_activity(**kwargs):
        issue_activity.run(**{**kwargs, "notification": False, "origin": None, "subscriber": False})

    root = f"/{api}/workspaces/{workspace.slug}/projects/{binding.project_id}/{collection}/"
    payload = {"name": "Repository test", "repository_binding": str(binding.id)}
    display = {"full_name": binding.full_name, "provider": binding.provider}

    with (
        patch(f"{view}.issue_activity.delay", side_effect=record_activity),
        patch(f"{view}.model_activity.delay"),
        patch("plane.app.views.issue.base.issue_description_version_task.delay"),
    ):
        rejected = client.post(root, {**payload, "repository_binding": str(other.id)}, format="json")
        assert rejected.status_code == 400, rejected.data
        assert "repository_binding" in rejected.data

        created = client.post(root, payload, format="json")
        assert created.status_code == 201, created.data
        assert str(created.data["repository_binding"]) == str(binding.id)
        assert created.data["repository_detail"] == display
        issue_id = created.data["id"]
        path = f"{root}{issue_id}/"

        read = client.get(path)
        assert read.status_code == 200, read.data
        assert str(read.data["repository_binding"]) == str(binding.id)
        assert read.data["repository_detail"] == display

        if api == "api":
            with patch("plane.app.views.issue.base.recent_visited_task.delay"):
                listed = client.get(f"{root}list/", {"issues": str(issue_id)})
            assert listed.status_code == 200, listed.data
            assert listed.data[0]["repository_detail"] == display
        else:
            listed = client.get(root)
            assert listed.status_code == 200, listed.data
            assert listed.data["results"][0]["repository_detail"] == display

        for invalid in (str(other.id), "invalid"):
            rejected = client.patch(path, {"repository_binding": invalid}, format="json")
            assert rejected.status_code == 400, rejected.data

        # DRF clears a related field for an empty string; the activity must still be recorded.
        for value in (str(binding.id), None, str(binding.id), "", str(binding.id)):
            updated = client.patch(path, {"repository_binding": value}, format="json")
            assert updated.status_code == update_status, updated.data

    assert client.get(path).data["repository_detail"] == display
    assert Issue.objects.get(pk=issue_id).repository_binding_id == binding.id
    assert list(
        IssueActivity.objects.filter(issue_id=issue_id, field="repository_binding")
        .order_by("created_at")
        .values_list("old_value", "new_value")
    ) == [(binding.full_name, None), (None, binding.full_name)] * 2
