# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""What the workspace extensions share: the refused-request error, the Save lock and the bot users."""

from contextlib import contextmanager
from urllib.parse import urlparse

from django.conf import settings
from django.contrib.auth.hashers import make_password
from django.db import IntegrityError, connection, transaction

from plane.db.models import BotTypeEnum, User


class ExtensionError(Exception):
    """A refused request. ``code`` and ``http_status`` go to the browser."""

    def __init__(self, code, http_status=400):
        super().__init__(code)
        self.code = code
        self.http_status = http_status


def workspace_bot(workspace, kind, name):
    """The bot user called ``name`` that acts in ``workspace``; created on first use.

    It has no workspace membership. The unique username makes a concurrent
    create fail; the loser reads the winner's row.
    """
    username = f"{kind}_bot_{workspace.id}"
    bot = User.objects.filter(username=username).first()
    if bot is not None:
        return bot
    host = urlparse(settings.WEB_URL or "").hostname or "plane.local"
    try:
        with transaction.atomic():
            bot, _ = User.objects.get_or_create(
                username=username,
                defaults={
                    "email": f"{username}@{host}",
                    "display_name": name,
                    "first_name": name,
                    "last_name": "",
                    "is_bot": True,
                    "bot_type": BotTypeEnum.AUTOMATION,
                    "password": make_password(None),
                    "is_password_autoset": True,
                },
            )
    except IntegrityError:
        bot = User.objects.get(username=username)
    return bot


@contextmanager
def workspace_lock(workspace):
    """Hold the per-workspace advisory lock for Save and Disable.

    The lock is taken on one connection and released on the same connection.
    It covers the remote calls too, so two calls never reorder their effects
    at the remote system.
    """
    lock_name = f"workspace_extension:{workspace.id}"
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_lock(hashtext(%s))", [lock_name])
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_unlock(hashtext(%s))", [lock_name])
