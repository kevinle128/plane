# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from django.db.models import Case, F, JSONField, When
from django.db.models.functions import JSONObject
from rest_framework import serializers

from plane.db.models import ProjectRepositoryBinding


def repository_detail_expression():
    return Case(
        When(
            repository_binding__isnull=False,
            then=JSONObject(full_name=F("repository_binding__full_name"), provider=F("repository_binding__provider")),
        ),
        output_field=JSONField(),
    )


class IssueRepositorySerializer(serializers.ModelSerializer):
    class Meta:
        model = ProjectRepositoryBinding
        fields = ["full_name", "provider"]


class IssueRepositoryMixin(serializers.Serializer):
    repository_binding = serializers.PrimaryKeyRelatedField(
        queryset=ProjectRepositoryBinding.objects.all(),
        pk_field=serializers.UUIDField(),
        required=False,
        allow_null=True,
        help_text="ID of a repository bound to the project. Send null to clear the repository.",
    )
    repository_detail = IssueRepositorySerializer(source="repository_binding", read_only=True)

    def validate_repository_binding(self, binding):
        project_id = self.instance.project_id if self.instance else self.context.get("project_id")
        if binding and (str(binding.project_id) != str(project_id) or binding.deleted_at):
            raise serializers.ValidationError("Select a repository bound to this project.")
        return binding
