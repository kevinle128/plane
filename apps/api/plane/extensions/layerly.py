# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""The Layerly key of a workspace, the member that a Layerly name stands for, the links of a work item, and the
comment that tells what changed in a linked file."""

# Python imports
import hashlib
import json
import re
import secrets
import unicodedata
import uuid
from datetime import datetime
from datetime import timezone as dt_timezone
from html import escape
from urllib.parse import unquote, urlsplit

# Django imports
from django.core.serializers.json import DjangoJSONEncoder
from django.db import transaction
from django.utils import timezone

# Module imports
from plane.app.serializers import IssueCommentSerializer
from plane.bgtasks.issue_activities_task import issue_activity
from plane.bgtasks.notification_task import extract_comment_mentions
from plane.bgtasks.webhook_task import model_activity
from plane.db.models import (
    Issue,
    IssueActivity,
    IssueAssignee,
    IssueComment,
    IssueSubscriber,
    LayerlyLinkKind,
    ProjectMember,
    State,
    StateGroup,
    User,
    WorkItemLayerlyLink,
    WorkspaceExtension,
    WorkspaceExtensionKind,
    WorkspaceExtensionStatus,
    WorkspaceMember,
)
from plane.extensions.common import ExtensionError, workspace_bot
from plane.utils.uuid import is_valid_uuid

KIND = WorkspaceExtensionKind.LAYERLY
KEY_PREFIX = "plane_layerly_"
KEY_HASH = "key_sha256"
# A longer address could outgrow the index entry of the unique rule.
MAX_URL_LENGTH = 2048
MAX_NAME_LENGTH = 255
MAX_NOTE_LENGTH = 2000
MAX_CHANGES = 50
COMMENT_SOURCE = "layerly"
CHANGE_HEADINGS = {
    "picture": "Pictures changed",
    "text": "Text changed",
    "look": "Look changed",
    "moved": "Moved",
    "added": "Added",
    "removed": "Removed",
    "shown": "Shown",
    "hidden": "Hidden",
    # What is true for the whole file, for example another size.
    "other": "File",
}
NOT_STARTED_GROUPS = (StateGroup.BACKLOG.value, StateGroup.UNSTARTED.value)
STARTED_GROUPS = (StateGroup.STARTED.value, StateGroup.COMPLETED.value)

# Everything that encodeURIComponent can produce.
URI_COMPONENT = re.compile(r"(?:[A-Za-z0-9\-_.!~*'()]|%[0-9A-Fa-f]{2})*")
# Photoshop ends names with NUL and breaks lines with other control characters. PostgreSQL refuses NUL.
CONTROL_CHARACTERS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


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


def started(issue):
    """``(time, user)`` of the last start of the work, or ``(None, None)`` when it is not started.

    Read from the recorded activity, by the ids of the states: a name can change, and a deleted state keeps its row
    for some time. An id without a row says nothing about its group, so such a step is passed over.
    """
    now = issue.state.group if issue.state else None
    if now is None or now in NOT_STARTED_GROUPS:
        return None, None
    steps = [
        (datetime.fromtimestamp(row.epoch, tz=dt_timezone.utc) if row.epoch else row.created_at, row)
        for row in IssueActivity.objects.filter(issue=issue, field="state").select_related("actor")
    ]
    # A worker writes the rows later and in any order; ``epoch`` is the time of the change itself.
    steps.sort(key=lambda step: (step[0], step[1].created_at))
    ids = {pk for _, row in steps for pk in (row.old_identifier, row.new_identifier)}
    groups = dict(State.all_state_objects.filter(pk__in=ids).values_list("pk", "group"))

    # shortcut: until the worker writes the first change of a task, the task looks as if it was created in its
    # present state; store the first state of a task if those seconds ever matter.
    group = groups.get(steps[0][1].old_identifier) if steps else now
    start = (issue.created_at, issue.created_by) if group in STARTED_GROUPS else (None, None)
    for time, row in steps:
        after = groups.get(row.new_identifier)
        if after is None:
            continue
        if after in STARTED_GROUPS and groups.get(row.old_identifier, group) not in STARTED_GROUPS:
            start = (time, row.actor)
        group = after
    if now in STARTED_GROUPS and group not in STARTED_GROUPS:
        # The worker has not written this start yet. An older start would be wrong.
        return None, None
    return start


def _active_members(issue):
    return ProjectMember.objects.filter(
        project_id=issue.project_id, is_active=True, member__is_active=True, member__is_bot=False
    )


def assignees(issue):
    """The assignees that are still active in the project, the first assigned first."""
    rows = IssueAssignee.objects.filter(issue=issue, assignee__in=_active_members(issue).values("member"))
    return [row.assignee for row in rows.select_related("assignee").order_by("created_at")]


def _people_to_tell(issue, writer):
    people = [user for user in assignees(issue) if user.pk != writer.pk]
    if people:
        return people
    _, starter = started(issue)
    if starter is None or starter.pk == writer.pk or not _active_members(issue).filter(member=starter).exists():
        return []
    return [starter]


def _text(value):
    if not isinstance(value, str):
        raise ExtensionError("invalid_request")
    # Half of a surrogate pair cannot be stored.
    return CONTROL_CHARACTERS.sub(" ", value).encode("utf-8", "ignore").decode()


def _line(value):
    line = " ".join(_text(value).split())
    return line if len(line) <= MAX_NAME_LENGTH else line[: MAX_NAME_LENGTH - 1] + "…"


def change_fields(body):
    """The checked and cleaned fields of a request that tells about changes. Nothing is escaped yet."""
    if not isinstance(body, dict):
        raise ExtensionError("invalid_request")
    change_id, url, note, changes = (body.get(field) for field in ("id", "url", "note", "changes"))
    numbers = [body.get(field) for field in ("fromVersion", "toVersion", "more")]
    try:
        change_id = str(uuid.UUID(change_id))
    except (AttributeError, TypeError, ValueError):
        raise ExtensionError("invalid_request") from None
    if (
        not isinstance(url, str)
        or not _is_web_address(url)
        or not isinstance(note, str)
        or len(note) > MAX_NOTE_LENGTH
        or not isinstance(changes, list)
        or len(changes) > MAX_CHANGES
        # ``type``, because True is an int too.
        or not all(type(number) is int and number >= 0 for number in numbers)
    ):
        raise ExtensionError("invalid_request")
    # In the order of the request: Layerly sends the most important kind first.
    groups = {}
    for change in changes:
        kind = change.get("kind") if isinstance(change, dict) else None
        if not isinstance(kind, str) or kind not in CHANGE_HEADINGS:
            raise ExtensionError("invalid_request")
        groups.setdefault(kind, []).append((_line(change.get("layer")), _line(change.get("detail"))))
    name = _line(body.get("name"))
    if not name:
        raise ExtensionError("invalid_request")
    return {
        "id": change_id,
        "url": url,
        "name": name,
        "from": numbers[0],
        "to": numbers[1],
        "more": numbers[2],
        "note": _text(note).strip(),
        "groups": groups,
    }


def _change_html(change, writer, people):
    # The editor keeps white space between tags as empty paragraphs, so there is none. The space at the end of a
    # paragraph parts the words in e-mails and notifications, which drop the tags.
    mentions = "".join(
        f'<mention-component id="{uuid.uuid4()}" entity_identifier="{user.pk}" entity_name="user_mention">'
        "</mention-component> "
        for user in people
    )
    parts = [
        f"<p>{mentions}{escape(writer.display_name)} changed <strong>{escape(change['name'])}</strong>"
        f" (version {change['from']} → {change['to']}) </p>"
    ]
    if change["note"]:
        parts.append(f"<p>{' <br>'.join(escape(line) for line in change['note'].splitlines())} </p>")
    for kind, rows in change["groups"].items():
        items = "".join(
            f"<li><p>{escape(layer or '(no name)')}{escape(f': {detail}' if detail else '')} </p></li>"
            for layer, detail in rows
        )
        parts.append(f"<p><strong>{CHANGE_HEADINGS[kind]}</strong> </p><ul>{items}</ul>")
    if change["more"]:
        parts.append(f"<p>and {change['more']} more </p>")
    parts.append(f'<p><a href="{escape(change["url"])}" target="_blank">See the changes in Layerly</a></p>')
    return "".join(parts)


def save_change(issue, user, change, origin):
    """``(comment, created)``: one comment per work item and change id, also when two requests arrive at once.

    The app "Layerly" writes the comment. ``user``, who pressed the button, is named in its text.
    """
    bot = workspace_bot(issue.workspace, "layerly", "Layerly")
    with transaction.atomic():
        # The second of two equal requests waits here and then finds the comment of the first.
        Issue.objects.select_for_update().get(pk=issue.pk)
        # A comment that somebody deleted stays deleted when Layerly sends it again.
        comment = IssueComment.all_objects.filter(
            issue=issue, external_source=COMMENT_SOURCE, external_id=change["id"]
        ).first()
        if comment is not None:
            return comment, False
        data = {"comment_html": _change_html(change, user, _people_to_tell(issue, user))}
        serializer = IssueCommentSerializer(data=data)
        serializer.is_valid(raise_exception=True)
        comment = serializer.save(
            project_id=issue.project_id,
            issue_id=issue.pk,
            actor=bot,
            external_source=COMMENT_SOURCE,
            external_id=change["id"],
        )
        # Whoever writes a comment hears of the answers. Here that is the person, not the app.
        IssueSubscriber.objects.get_or_create(issue=issue, project_id=issue.project_id, subscriber=user)
    # From here on the same as for a comment written in the web app.
    issue_activity.delay(
        type="comment.activity.created",
        requested_data=json.dumps(serializer.data, cls=DjangoJSONEncoder),
        actor_id=str(bot.id),
        issue_id=str(issue.id),
        project_id=str(issue.project_id),
        current_instance=None,
        epoch=int(timezone.now().timestamp()),
        subscriber=False,
        notification=True,
        origin=origin,
    )
    model_activity.delay(
        model_name="issue_comment",
        model_id=str(comment.id),
        requested_data=data,
        current_instance=None,
        actor_id=bot.id,
        slug=issue.workspace.slug,
        origin=origin,
    )
    return comment, True


def mentioned(comment):
    """The users that the stored comment mentions, so that a repeated request gets the answer of the first."""
    ids = [value for value in extract_comment_mentions(comment.comment_html) if is_valid_uuid(value)]
    return User.objects.filter(pk__in=ids).order_by("display_name")
