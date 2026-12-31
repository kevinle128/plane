# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Rules that every workspace extension shares: the refused-request error and the Save lock."""

from contextlib import contextmanager

from django.db import connection


class ExtensionError(Exception):
    """A refused request. ``code`` and ``http_status`` go to the browser."""

    def __init__(self, code, http_status=400):
        super().__init__(code)
        self.code = code
        self.http_status = http_status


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
