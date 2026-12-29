# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Serializers for workspace extensions.

Every serializer lists its fields explicitly. The key and secret columns are
never part of a field list, and ``to_representation`` removes them again as a
second guard.
"""

# Third party imports
from rest_framework import serializers

# Module imports
from plane.db.models import (
    WorkItemAutoStateChange,
    WorkItemLayerlyLink,
    WorkItemOcrEvent,
    WorkItemOcrRun,
    WorkItemOcrStep,
    WorkItemMergeRequest,
    WorkItemMergeRequestEvent,
    WorkItemSession,
    WorkspaceExtension,
    WorkspaceExtensionKind,
)
from plane.extensions import git_event_hub_settings, ocr_settings
from plane.extensions.agent_memory_settings import webhook_url
from plane.extensions.merge_requests import is_validated

SECRET_FIELDS = ("admin_key", "webhook_secret")


def _user_card(user):
    if user is None:
        return None
    return {"id": str(user.id), "display_name": user.display_name, "avatar_url": user.avatar_url}


class ExtensionSerializer(serializers.ModelSerializer):
    team_id = serializers.SerializerMethodField()
    team_name = serializers.SerializerMethodField()
    has_admin_key = serializers.SerializerMethodField()
    enabled_by = serializers.SerializerMethodField()
    webhook_url = serializers.SerializerMethodField()

    class Meta:
        model = WorkspaceExtension
        fields = [
            "kind",
            "status",
            "base_url",
            "team_id",
            "team_name",
            "has_admin_key",
            "enabled_by",
            "enabled_at",
            "last_error",
            "webhook_url",
        ]
        read_only_fields = fields

    def get_team_id(self, instance):
        return (instance.config or {}).get("team_id", "")

    def get_team_name(self, instance):
        return (instance.config or {}).get("team_name", "")

    def get_webhook_url(self, instance):
        return webhook_url(instance)

    def get_has_admin_key(self, instance):
        return bool(instance.admin_key)

    def get_enabled_by(self, instance):
        return _user_card(instance.enabled_by)

    def to_representation(self, instance):
        data = super().to_representation(instance)
        for name in SECRET_FIELDS:
            data.pop(name, None)
        return data


class GitEventHubExtensionSerializer(serializers.ModelSerializer):
    """The Git Event Hub connection. Same secrecy rules as :class:`ExtensionSerializer`."""

    delivery_model = WorkItemMergeRequestEvent
    settings_service = git_event_hub_settings

    has_admin_key = serializers.SerializerMethodField()
    enabled_by = serializers.SerializerMethodField()
    webhook_url = serializers.SerializerMethodField()
    kinds = serializers.SerializerMethodField()
    providers = serializers.SerializerMethodField()
    last_delivery_at = serializers.SerializerMethodField()

    class Meta:
        model = WorkspaceExtension
        fields = [
            "kind",
            "status",
            "base_url",
            "has_admin_key",
            "enabled_by",
            "enabled_at",
            "last_error",
            "webhook_url",
            "kinds",
            "providers",
            "last_delivery_at",
        ]
        read_only_fields = fields

    def get_has_admin_key(self, instance):
        return bool(instance.admin_key)

    def get_enabled_by(self, instance):
        return _user_card(instance.enabled_by)

    def get_webhook_url(self, instance):
        return self.settings_service.webhook_url(instance, instance.workspace)

    def get_kinds(self, instance):
        return (instance.config or {}).get("kinds", [])

    def get_providers(self, instance):
        return (instance.config or {}).get("providers", [])

    def get_last_delivery_at(self, instance):
        latest = (
            self.delivery_model.objects.filter(workspace_id=instance.workspace_id)
            .order_by("-created_at")
            .values_list("created_at", flat=True)
            .first()
        )
        return latest

    def to_representation(self, instance):
        data = super().to_representation(instance)
        for name in SECRET_FIELDS:
            data.pop(name, None)
        return data


class OcrExtensionSerializer(GitEventHubExtensionSerializer):
    """The OCR connection: the hub fields without providers, with the last OCR delivery."""

    delivery_model = WorkItemOcrEvent
    settings_service = ocr_settings

    class Meta(GitEventHubExtensionSerializer.Meta):
        fields = [name for name in GitEventHubExtensionSerializer.Meta.fields if name != "providers"]
        read_only_fields = fields


class LayerlyExtensionSerializer(serializers.ModelSerializer):
    """The Layerly key: only its state. The hash in ``config`` stays on the server."""

    enabled_by = serializers.SerializerMethodField()

    class Meta:
        model = WorkspaceExtension
        fields = ["kind", "status", "enabled_by", "enabled_at"]
        read_only_fields = fields

    def get_enabled_by(self, instance):
        return _user_card(instance.enabled_by)


class WorkItemLayerlyLinkSerializer(serializers.ModelSerializer):
    class Meta:
        model = WorkItemLayerlyLink
        fields = ["id", "url", "name", "kind"]
        read_only_fields = fields


def serialize_extension(instance):
    """The serializer that fits the kind of the extension row."""
    if instance.kind == WorkspaceExtensionKind.GIT_EVENT_HUB:
        return GitEventHubExtensionSerializer(instance).data
    if instance.kind == WorkspaceExtensionKind.OCR:
        return OcrExtensionSerializer(instance).data
    if instance.kind == WorkspaceExtensionKind.LAYERLY:
        return LayerlyExtensionSerializer(instance).data
    return ExtensionSerializer(instance).data


class WorkItemSessionSerializer(serializers.ModelSerializer):
    """A session card. The e-mail is returned only when the context sets ``show_email``."""

    user = serializers.SerializerMethodField()
    user_email = serializers.SerializerMethodField()
    recap = serializers.SerializerMethodField()
    recap_at = serializers.SerializerMethodField()

    class Meta:
        model = WorkItemSession
        fields = [
            "session_id",
            "user",
            "user_name",
            "user_email",
            "harness",
            "repo",
            "purpose",
            "state",
            "started_at",
            "ended_at",
            "turns",
            "recap",
            "recap_at",
        ]
        read_only_fields = fields

    def get_user(self, instance):
        user = instance.user
        if user is None:
            return None
        return {"id": str(user.id), "display_name": user.display_name, "avatar_url": user.avatar_url}

    def get_user_email(self, instance):
        return instance.user_email if self.context.get("show_email") else None

    def _own_recap(self, instance):
        # A recap counts only when its author is the user of the session.
        return instance.recap_by_id is not None and instance.recap_by_id == instance.user_id

    def get_recap(self, instance):
        return instance.recap if self._own_recap(instance) else None

    def get_recap_at(self, instance):
        return instance.recap_at if self._own_recap(instance) else None


class WorkItemAutoStateChangeSerializer(serializers.ModelSerializer):
    session_id = serializers.SerializerMethodField()

    class Meta:
        model = WorkItemAutoStateChange
        fields = ["id", "reason", "to_state_name", "session_id", "created_at"]
        read_only_fields = fields

    def get_session_id(self, instance):
        return instance.session.session_id if instance.session_id else None


# The timeline shows these events of a merge request, each with only the fields its row needs.
# Comment, conflict and review events are stored but never returned here.
SHOWN_EVENT_FIELDS = {
    "opened": ("title", "url", "draft", "reopened"),
    "pushed": ("after", "url"),
    "ci.finished": ("name", "scope", "status", "url", "runId"),
    "merged": ("url",),
    "closed": ("url",),
}


class WorkItemMergeRequestEventSerializer(serializers.ModelSerializer):
    data = serializers.SerializerMethodField()

    class Meta:
        model = WorkItemMergeRequestEvent
        fields = ["id", "kind", "occurred_at", "actor", "data"]
        read_only_fields = fields

    def get_data(self, instance):
        keep = SHOWN_EVENT_FIELDS.get(instance.kind, ())
        return {name: value for name, value in (instance.data or {}).items() if name in keep}


class WorkItemMergeRequestSerializer(serializers.ModelSerializer):
    events = serializers.SerializerMethodField()
    validated = serializers.SerializerMethodField()

    class Meta:
        model = WorkItemMergeRequest
        fields = [
            "id",
            "provider",
            "repo",
            "number",
            "url",
            "title",
            "branch",
            "draft",
            "state",
            "pipeline_status",
            "pipeline_url",
            "head_sha",
            "opened_at",
            "merged_at",
            "closed_at",
            "validated",
            "events",
        ]
        read_only_fields = fields

    def get_validated(self, instance):
        return is_validated(instance)

    def get_events(self, instance):
        events = [event for event in instance.events.all() if event.kind in SHOWN_EVENT_FIELDS]
        events.sort(key=lambda event: (event.occurred_at, event.created_at))
        return WorkItemMergeRequestEventSerializer(events, many=True).data


class WorkItemOcrStepSerializer(serializers.ModelSerializer):
    class Meta:
        model = WorkItemOcrStep
        fields = [
            "round",
            "step",
            "harness",
            "session_id",
            "session_ids",
            "status",
            "started_at",
            "finished_at",
            "findings",
            "fixed",
            "commit_sha",
            "commit_url",
            "report_only",
        ]
        read_only_fields = fields


class WorkItemOcrRunSerializer(serializers.ModelSerializer):
    """An OCR chain with its steps. ``validated`` is true only for the passed run that matches the validated head."""

    merge_request_id = serializers.SerializerMethodField()
    provider = serializers.CharField(source="merge_request.provider", read_only=True)
    repo = serializers.CharField(source="merge_request.repo", read_only=True)
    number = serializers.IntegerField(source="merge_request.number", read_only=True)
    url = serializers.CharField(source="merge_request.url", read_only=True)
    validated = serializers.SerializerMethodField()
    steps = serializers.SerializerMethodField()

    class Meta:
        model = WorkItemOcrRun
        fields = [
            "id",
            "chain_id",
            "merge_request_id",
            "provider",
            "repo",
            "number",
            "url",
            "rounds",
            "max_rounds",
            "result",
            "reason",
            "head_sha",
            "validated",
            "started_at",
            "finished_at",
            "steps",
        ]
        read_only_fields = fields

    def get_merge_request_id(self, instance):
        return str(instance.merge_request_id)

    def get_steps(self, instance):
        # Round by round, the Review step before the Fix step.
        steps = sorted(instance.steps.all(), key=lambda step: (step.round, step.step != "review"))
        return WorkItemOcrStepSerializer(steps, many=True).data

    def get_validated(self, instance):
        mr = instance.merge_request
        # Only the latest passed run on the head: a rerun on the same commit takes the badge over.
        return (
            instance.result == "passed"
            and instance.head_sha == mr.head_sha
            and instance.result_at == mr.ocr_at
            and is_validated(mr)
        )


def _int_or_none(value):
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _text_or_empty(value):
    return value if isinstance(value, str) else ""


def ocr_delivery_fields(event):
    """What a delivery row of the settings page shows beyond the common fields."""
    data = event.data or {}
    return {
        "round": _int_or_none(data.get("round")),
        "harness": _text_or_empty(data.get("harness")),
        "status": _text_or_empty(data.get("status")),
        "findings": _int_or_none(data.get("findings")),
        "result": _text_or_empty(data.get("result")),
        "rounds": _int_or_none(data.get("rounds")),
        "commit_sha": _text_or_empty(data.get("commitSha")),
    }
