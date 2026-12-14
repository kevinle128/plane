# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from datetime import datetime, timedelta, timezone

import pytest

from plane.authentication.provider.vtc.login_time import describe_shape, latest_instant, parse_login_time


def iso(raw, offset=420):
    return [d.isoformat().replace("+00:00", "Z") for d in parse_login_time(raw, offset)]


@pytest.mark.unit
class TestParseLoginTime:
    def test_iso_with_zone_or_offset_is_the_same_instant(self):
        assert iso("2026-11-20T02:15:00Z") == ["2026-11-20T02:15:00Z"]
        assert iso("2026-11-20T09:15:00+07:00") == ["2026-11-20T02:15:00Z"]
        assert iso("2026-11-20T09:15:00+0700") == ["2026-11-20T02:15:00Z"]
        assert iso("2026-11-20T09:15:00+07") == ["2026-11-20T02:15:00Z"]
        assert iso("2026-11-20T02:15:00z") == ["2026-11-20T02:15:00Z"]

    def test_time_without_zone_is_utc_plus_7(self):
        assert iso("2026-11-20 09:15:00") == ["2026-11-20T02:15:00Z"]
        assert iso("2026-11-20T09:15") == ["2026-11-20T02:15:00Z"]
        assert iso("2026-11-20 09:15:00.250") == ["2026-11-20T02:15:00.250000Z"]

    def test_offset_is_a_parameter(self):
        assert iso("2026-11-20 09:15:00", 0) == ["2026-11-20T09:15:00Z"]
        assert iso("11/20/2026 9:15:00 AM", 0) == ["2026-11-20T09:15:00Z"]

    def test_dot_net_en_us_form_with_am_pm(self):
        assert iso("11/20/2026 9:15:00 AM") == ["2026-11-20T02:15:00Z"]
        assert iso("11/20/2026 12:05:00 AM") == ["2026-11-19T17:05:00Z"]
        assert iso("11/20/2026 1:15:00 PM") == ["2026-11-20T06:15:00Z"]
        assert iso("11/20/2026 12:00:00 PM") == ["2026-11-20T05:00:00Z"]

    def test_order_of_day_and_month_is_read_from_the_values(self):
        assert iso("20/11/2026 09:15:00") == ["2026-11-20T02:15:00Z"]
        assert iso("11/20/2026 09:15:00") == ["2026-11-20T02:15:00Z"]
        assert iso("05/06/2026 09:15:00") == ["2026-05-06T02:15:00Z", "2026-06-05T02:15:00Z"]
        assert len(iso("05/05/2026 09:15:00")) == 1

    def test_am_pm_form_is_month_first_only(self):
        assert iso("05/06/2026 9:15:00 AM") == ["2026-05-06T02:15:00Z"]

    def test_unix_seconds_and_milliseconds(self):
        assert parse_login_time("1795140900") == [datetime.fromtimestamp(1795140900, tz=timezone.utc)]
        assert parse_login_time("1795140900123") == [
            datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(milliseconds=1795140900123)
        ]

    @pytest.mark.parametrize(
        "raw",
        [
            "2026-13-01 00:00:00",
            "2026-02-30 00:00:00",
            "2026-11-20 24:00:00",
            "2026-11-20 09:60:00",
            "2026-11-20 09:15:60",
            "2026-11-20T09:15:00+15:00",
            "2026-11-20T09:15:00+07:60",
            "0000-01-01 00:00:00",
            "garbage",
            "",
            "   ",
            "13/13/2026 09:00:00",
            "11/20/2026 13:00:00 PM",
            "11/20/2026 0:00:00 AM",
            "179514090",
            "17951409001",
        ],
    )
    def test_impossible_or_unknown_values_give_no_candidate(self, raw):
        assert parse_login_time(raw) == []

    def test_javascript_whitespace_is_trimmed(self):
        assert iso(" 2026-11-20 09:15:00﻿") == ["2026-11-20T02:15:00Z"]

    def test_non_ascii_digits_are_not_digits(self):
        assert parse_login_time("٢026-11-20 09:15:00") == []

    def test_trailing_newline_is_not_part_of_the_value_unless_trimmed(self):
        assert iso("2026-11-20 09:15:00\n") == ["2026-11-20T02:15:00Z"]
        assert parse_login_time("2026-11-20 09:15:00\nx") == []


@pytest.mark.unit
class TestLatestInstant:
    def test_returns_the_latest_reading(self):
        readings = parse_login_time("05/06/2026 09:15:00")
        assert latest_instant(readings) == readings[1]

    def test_returns_none_without_readings(self):
        assert latest_instant([]) is None


@pytest.mark.unit
class TestDescribeShape:
    def test_digits_and_letters_are_masked(self):
        assert describe_shape("2026-11-20 09:15:00") == "dddd-dd-dd dd:dd:dd"
        assert describe_shape("11/20/2026 9:15 AM") == "dd/dd/dddd d:dd aa"
