# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import pytest
from django.db import IntegrityError, transaction
from django.utils import timezone

from plane.db.models import (
    ExtensionWebhookDelivery,
    Issue,
    Project,
    State,
    WorkItemSession,
    WorkspaceExtension,
    WorkspaceExtensionKind,
)


@pytest.fixture
def project(workspace, create_user):
    return Project.objects.create(name="Project", identifier="PR", workspace=workspace, created_by=create_user)


@pytest.fixture
def issue(workspace, project, create_user):
    state = State.objects.create(name="Todo", project=project, group="unstarted", default=True)
    return Issue.objects.create(name="Task", workspace=workspace, project=project, state=state, created_by=create_user)


@pytest.mark.unit
class TestWorkItemSessionModel:
    @pytest.mark.django_db
    def test_session_id_is_unique_per_workspace(self, workspace, project, issue):
        WorkItemSession.objects.create(project=project, issue=issue, session_id="agent-1")

        with pytest.raises(IntegrityError), transaction.atomic():
            WorkItemSession.objects.create(project=project, issue=issue, session_id="agent-1")

    @pytest.mark.django_db
    def test_soft_deleted_session_does_not_block_a_new_one(self, workspace, project, issue):
        first = WorkItemSession.objects.create(project=project, issue=issue, session_id="agent-1")
        first.deleted_at = timezone.now()
        first.save()

        again = WorkItemSession.objects.create(project=project, issue=issue, session_id="agent-1")

        assert again.pk != first.pk
        assert again.purpose == "implement"
        assert again.first_webhook_at is None


@pytest.mark.unit
class TestExtensionModels:
    @pytest.mark.django_db
    def test_extension_is_unique_per_workspace_and_kind(self, workspace):
        WorkspaceExtension.objects.create(workspace=workspace, kind=WorkspaceExtensionKind.AGENT_MEMORY)

        with pytest.raises(IntegrityError), transaction.atomic():
            WorkspaceExtension.objects.create(workspace=workspace, kind=WorkspaceExtensionKind.AGENT_MEMORY)

    @pytest.mark.django_db
    def test_event_id_is_unique_per_extension(self, workspace):
        extension = WorkspaceExtension.objects.create(workspace=workspace, kind=WorkspaceExtensionKind.AGENT_MEMORY)
        ExtensionWebhookDelivery.objects.create(extension=extension, event_id="evt-1")

        with pytest.raises(IntegrityError), transaction.atomic():
            ExtensionWebhookDelivery.objects.create(extension=extension, event_id="evt-1")

        ExtensionWebhookDelivery.objects.create(extension=extension, event_id="evt-2")
