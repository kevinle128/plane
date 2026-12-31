# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from django.db import migrations


def give_comments_to_their_authors(apps, schema_editor):
    """
    For a short time a bot user wrote the comments that people sent from Layerly. ``created_by`` always was the
    person. Deleting the bot first would delete its comments too.
    """
    User = apps.get_model("db", "User")
    IssueComment = apps.get_model("db", "IssueComment")
    for bot in User.objects.filter(is_bot=True, username__startswith="layerly_bot_"):
        for comment in IssueComment.objects.filter(actor=bot, created_by__isnull=False):
            person = comment.created_by_id
            IssueComment.objects.filter(pk=comment.pk).update(actor=person)
            apps.get_model("db", "IssueActivity").objects.filter(actor=bot, issue_comment_id=comment.pk).update(
                actor=person
            )
            for name in ("Notification", "EmailNotificationLog"):
                apps.get_model("db", name).objects.filter(triggered_by=bot, entity_identifier=comment.issue_id).update(
                    triggered_by=person
                )
        bot.delete()


class Migration(migrations.Migration):
    dependencies = [
        ("db", "0143_layerly_links"),
    ]

    operations = [
        migrations.RunPython(give_comments_to_their_authors, migrations.RunPython.noop),
    ]
