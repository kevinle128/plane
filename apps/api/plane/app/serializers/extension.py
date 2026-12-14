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
    WorkItemMergeRequest,
    WorkItemMergeRequestEvent,
    WorkItemSession,
    WorkspaceExtension,
    WorkspaceExtensionKind,
)
from plane.extensions.agent_memory_settings import webhook_url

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

    has_admin_key = serializers.SerializerMethodField()
    enabled_by = serializers.SerializerMethodField()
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
            "kinds",
            "providers",
            "last_delivery_at",
        ]
        read_only_fields = fields

    def get_has_admin_key(self, instance):
        return bool(instance.admin_key)

    def get_enabled_by(self, instance):
        return _user_card(instance.enabled_by)

    def get_kinds(self, instance):
        return (instance.config or {}).get("kinds", [])

    def get_providers(self, instance):
        return (instance.config or {}).get("providers", [])

    def get_last_delivery_at(self, instance):
        latest = (
            WorkItemMergeRequestEvent.objects.filter(workspace_id=instance.workspace_id)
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


def serialize_extension(instance):
    """The serializer that fits the kind of the extension row."""
    if instance.kind == WorkspaceExtensionKind.GIT_EVENT_HUB:
        return GitEventHubExtensionSerializer(instance).data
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
            "events",
        ]
        read_only_fields = fields

    def get_events(self, instance):
        events = [event for event in instance.events.all() if event.kind in SHOWN_EVENT_FIELDS]
        events.sort(key=lambda event: (event.occurred_at, event.created_at))
        return WorkItemMergeRequestEventSerializer(events, many=True).data
