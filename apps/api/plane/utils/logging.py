# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import logging
import logging.handlers as handlers
import time

# Paths whose query string carries a login ticket. Logs keep the path and drop the query.
QUERY_REDACTED_PATHS = ("/auth/vtc/continue/",)


def is_query_redacted(path):
    """True for a route whose query is a secret, with or without the trailing slash."""
    return path.rstrip("/") + "/" in QUERY_REDACTED_PATHS


def loggable_path(request_path, full_path):
    """The path to write to a log: the full path, or only the path for a route whose query is a secret."""
    return request_path if is_query_redacted(request_path) else full_path


class RedactTicketQueryFilter(logging.Filter):
    """Drop the query string from access log records of routes in QUERY_REDACTED_PATHS.

    The uvicorn access record carries the request target as its third argument.
    """

    def filter(self, record):
        args = record.args
        if isinstance(args, tuple) and len(args) >= 3 and isinstance(args[2], str):
            target = args[2]
            path = target.partition("?")[0]
            if path != target and is_query_redacted(path):
                record.args = (*args[:2], path, *args[3:])
        return True


class SizedTimedRotatingFileHandler(handlers.TimedRotatingFileHandler):
    """
    Handler for logging to a set of files, which switches from one file
    to the next when the current file reaches a certain size, or at certain
    timed intervals
    """

    def __init__(
        self,
        filename,
        maxBytes=0,
        backupCount=0,
        encoding=None,
        delay=0,
        when="h",
        interval=1,
        utc=False,
    ):
        handlers.TimedRotatingFileHandler.__init__(self, filename, when, interval, backupCount, encoding, delay, utc)
        self.maxBytes = maxBytes

    def shouldRollover(self, record):
        """
        Determine if rollover should occur.

        Basically, see if the supplied record would cause the file to exceed
        the size limit we have.
        """
        if self.stream is None:  # delay was set...
            self.stream = self._open()
        if self.maxBytes > 0:  # are we rolling over?
            msg = "%s\n" % self.format(record)
            # due to non-posix-compliant Windows feature
            self.stream.seek(0, 2)
            if self.stream.tell() + len(msg) >= self.maxBytes:
                return 1
        t = int(time.time())
        if t >= self.rolloverAt:
            return 1
        return 0
