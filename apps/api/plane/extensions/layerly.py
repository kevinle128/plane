# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""The Layerly key of a workspace, the member that a Layerly name stands for, and the links of a work item."""

# Python imports
import hashlib
import json
import re
import secrets
import unicodedata
from urllib.parse import unquote, urlsplit

# Django imports
from django.utils import timezone

# Module imports
from plane.bgtasks.issue_activities_task import issue_activity
from plane.db.models import (
    LayerlyLinkKind,
    WorkItemLayerlyLink,
    WorkspaceExtension,
    WorkspaceExtensionKind,
    WorkspaceExtensionStatus,
    WorkspaceMember,
)
from plane.extensions.common import ExtensionError

KIND = WorkspaceExtensionKind.LAYERLY
KEY_PREFIX = "plane_layerly_"
KEY_HASH = "key_sha256"
# A longer address could outgrow the index entry of the unique rule.
MAX_URL_LENGTH = 2048
MAX_NAME_LENGTH = 255

# Everything that encodeURIComponent can produce.
URI_COMPONENT = re.compile(r"(?:[A-Za-z0-9\-_.!~*'()]|%[0-9A-Fa-f]{2})*")


def key_digest(key):
    return hashlib.sha256(key.encode()).hexdigest()


def get_extension(workspace):
    return WorkspaceExtension.objects.filter(workspace=workspace, kind=KIND).first()


def create_key(workspace, user):
    """``(row, key)`` with a new key that replaces any old one. Only the hash of the key is stored."""
    key = KEY_PREFIX + secrets.token_urlsafe(32)
    row, _ = WorkspaceExtension.objects.update_or_create(
        workspace=workspace,
        kind=KIND,
        defaults={
            "config": {KEY_HASH: key_digest(key)},
            "status": WorkspaceExtensionStatus.REGISTERED,
            "enabled_by": user,
            "enabled_at": timezone.now(),
        },
    )
    return row, key


def turn_off(workspace):
    row = get_extension(workspace)
    if row is None:
        raise ExtensionError("not_found", 404)
    row.config = {}
    row.status = WorkspaceExtensionStatus.DISABLED
    row.save()
    return row


def workspace_for_key(key):
    """The workspace that ``key`` opens, or None."""
    if not key:
        return None
    row = (
        WorkspaceExtension.objects.filter(
            kind=KIND,
            status=WorkspaceExtensionStatus.REGISTERED,
            workspace__deleted_at__isnull=True,
            **{f"config__{KEY_HASH}": key_digest(key)},
        )
        .select_related("workspace")
        .first()
    )
    return row.workspace if row else None


def _decode_name(value):
    if not URI_COMPONENT.fullmatch(value):
        raise ExtensionError("invalid_request")
    try:
        name = unquote(value, errors="strict")
    except UnicodeDecodeError:
        raise ExtensionError("invalid_request") from None
    if "\x00" in name:
        raise ExtensionError("invalid_request")
    return name


def _comparable(name):
    # Layerly prepares its names in the same way, so these steps must not change on one side only.
    return unicodedata.normalize("NFC", name).strip().lower()


def find_user(workspace, encoded_name):
    """The one active member whose Name is ``encoded_name``, as sent in the request header."""
    name = _comparable(_decode_name(encoded_name or ""))
    if not name:
        raise ExtensionError("user_required")
    # Compared here, not in the database, so that a name stored in another Unicode form is found.
    members = WorkspaceMember.objects.filter(
        workspace=workspace, is_active=True, member__is_active=True, member__is_bot=False
    ).select_related("member")
    matches = [row.member for row in members if _comparable(row.member.first_name) == name]
    if not matches:
        raise ExtensionError("user_unknown", 403)
    if len(matches) > 1:
        raise ExtensionError("user_ambiguous", 403)
    return matches[0]


def _is_web_address(url):
    # ASCII only, so that the longest address still fits in the index. A host needs no dot.
    if len(url) > MAX_URL_LENGTH or not url.isascii() or not url.isprintable() or " " in url:
        return False
    try:
        parts = urlsplit(url)
        parts.port  # noqa: B018 - raises on a port that is not a number
    except ValueError:
        return False
    return parts.scheme in ("http", "https") and bool(parts.hostname)


def _is_storable(name):
    if not 0 < len(name) <= MAX_NAME_LENGTH or "\x00" in name:
        return False
    try:
        name.encode()
    except UnicodeEncodeError:
        return False
    return True


def link_fields(body):
    """``(url, name, kind)`` of a request body."""
    values = [body.get(field) for field in ("url", "name", "kind")] if isinstance(body, dict) else []
    if not values or not all(isinstance(value, str) for value in values):
        raise ExtensionError("invalid_request")
    url, name, kind = values
    if not _is_web_address(url) or not _is_storable(name) or kind not in LayerlyLinkKind.values:
        raise ExtensionError("invalid_request")
    return url, name, kind


def _record(verb, link, issue, user):
    """Show the change in the activity of the work item, as for an ordinary link."""
    data = json.dumps({"id": str(link.id), "url": link.url})
    issue_activity.delay(
        type=f"link.activity.{verb}",
        requested_data=data if verb == "created" else None,
        current_instance=data if verb == "deleted" else None,
        issue_id=str(issue.id),
        project_id=str(issue.project_id),
        actor_id=str(user.id),
        epoch=int(timezone.now().timestamp()),
    )


def save_link(issue, user, url, name, kind):
    """``(link, created)``: one link per work item and address, also when two requests arrive at once."""
    link, created = WorkItemLayerlyLink.objects.update_or_create(
        issue=issue,
        url=url,
        defaults={"name": name, "kind": kind},
        create_defaults={"name": name, "kind": kind, "project": issue.project},
    )
    if created:
        _record("created", link, issue, user)
    return link, created


def remove_link(link, user):
    # Only the request that removes the row writes the activity.
    if not WorkItemLayerlyLink.objects.filter(pk=link.pk).delete():
        raise ExtensionError("not_found", 404)
    _record("deleted", link, link.issue, user)
