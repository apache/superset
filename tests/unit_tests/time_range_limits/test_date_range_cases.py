# Licensed to the Apache Software Foundation (ASF) under one
# or more contributor license agreements.  See the NOTICE file
# distributed with this work for additional information
# regarding copyright ownership.  The ASF licenses this file
# to you under the Apache License, Version 2.0 (the
# "License"); you may not use this file except in compliance
# with the License.  You may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing,
# software distributed under the License is distributed on an
# "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied.  See the License for the
# specific language governing permissions and limitations
# under the License.
"""
The time range limits cases the browser copy of the checks was held to: each
gives the levels in level order (global, dataset, dashboard), the server's
``now`` and the resolved ``since``/``until``, all naive server wall-clock
times, and the first rule the range breaks.
"""

from datetime import datetime
from typing import Any, NamedTuple

import pytest
from flask import current_app
from pytest_mock import MockerFixture

from superset.time_range_limits.policy import (
    date_range_failures,
    parse_time_range_limits,
    resolve_time_range_limits,
    TimeRangeLimitError,
    TimeRangeLimitsInvalidError,
    validate_date_range,
)
from tests.fixtures.time_range_policy import ALIAS_ADDONS

Rule = tuple[int, str]


class Fail(NamedTuple):
    reason_code: str
    rule: str | None
    source: str | None
    limit: Rule | None
    message: str


def P(  # noqa: N802
    max_span: Rule | None = None,
    max_look_back: Rule | None = None,
    max_look_forward: Rule | None = None,
) -> dict[str, Any]:
    def rule(value: Rule | None) -> dict[str, Any] | None:
        return None if value is None else {"quantity": value[0], "time_grain": value[1]}

    return {
        "schema_version": 1,
        "max_span": rule(max_span),
        "max_look_back": rule(max_look_back),
        "max_look_forward": rule(max_look_forward),
    }


def case(
    name: str,
    now: str,
    levels: list[tuple[str, dict[str, Any] | None]],
    since: str | None,
    until: str | None,
    expected: str | Fail,
    *,
    time_offset: str | None = None,
    dashboard_id: int | None = None,
) -> Any:
    return pytest.param(
        now, levels, since, until, expected, time_offset, dashboard_id, id=name
    )


CASES = [
    case(
        "whole unit rounding day exactly limit",
        "2026-04-01T12:00:00",
        [("global", P((90, "P1D")))],
        "2026-01-01T00:00:00",
        "2026-04-01T00:00:00",
        "pass",
    ),
    case(
        "whole unit rounding day plus one second",
        "2026-04-01T12:00:00",
        [("global", P((90, "P1D")))],
        "2026-01-01T00:00:00",
        "2026-04-01T00:00:01",
        Fail(
            "MAX_SPAN_EXCEEDED",
            "max_span",
            "global",
            (90, "P1D"),
            "Range can't be longer than 90 days. This one is 91 days.",
        ),
    ),
    case(
        "whole unit rounding hour exactly limit",
        "2026-04-01T12:00:00",
        [("global", P((6, "PT1H")))],
        "2026-01-01T00:00:00",
        "2026-01-01T06:00:00",
        "pass",
    ),
    case(
        "whole unit rounding hour plus one second",
        "2026-04-01T12:00:00",
        [("global", P((6, "PT1H")))],
        "2026-01-01T00:00:00",
        "2026-01-01T06:00:01",
        Fail(
            "MAX_SPAN_EXCEEDED",
            "max_span",
            "global",
            (6, "PT1H"),
            "Range can't be longer than 6 hours. This one is 7 hours.",
        ),
    ),
    case(
        "whole unit rounding minute exactly limit",
        "2026-04-01T12:00:00",
        [("global", P((15, "PT1M")))],
        "2026-01-01T00:00:00",
        "2026-01-01T00:15:00",
        "pass",
    ),
    case(
        "whole unit rounding minute plus one second",
        "2026-04-01T12:00:00",
        [("global", P((15, "PT1M")))],
        "2026-01-01T00:00:00",
        "2026-01-01T00:15:01",
        Fail(
            "MAX_SPAN_EXCEEDED",
            "max_span",
            "global",
            (15, "PT1M"),
            "Range can't be longer than 15 minutes. This one is 16 minutes.",
        ),
    ),
    case(
        "whole unit rounding month end exactly limit",
        "2026-04-01T12:00:00",
        [("global", P((1, "P1M")))],
        "2026-02-28T00:00:00",
        "2026-03-31T00:00:00",
        "pass",
    ),
    case(
        "whole unit rounding month end plus one second",
        "2026-04-01T12:00:00",
        [("global", P((1, "P1M")))],
        "2026-02-28T00:00:00",
        "2026-03-31T00:00:01",
        Fail(
            "MAX_SPAN_EXCEEDED",
            "max_span",
            "global",
            (1, "P1M"),
            "Range can't be longer than 1 month. This one is 2 months.",
        ),
    ),
    case(
        "whole unit rounding leap year exactly limit",
        "2026-04-01T12:00:00",
        [("global", P((1, "P1Y")))],
        "2024-02-28T00:00:00",
        "2025-02-28T00:00:00",
        "pass",
    ),
    case(
        "whole unit rounding leap year plus one second",
        "2026-04-01T12:00:00",
        [("global", P((1, "P1Y")))],
        "2024-02-28T00:00:00",
        "2025-02-28T00:00:01",
        Fail(
            "MAX_SPAN_EXCEEDED",
            "max_span",
            "global",
            (1, "P1Y"),
            "Range can't be longer than 1 year. This one is 2 years.",
        ),
    ),
    case(
        "whole unit rounding DST day wall clock exactly limit",
        "2026-04-01T12:00:00",
        [("global", P((1, "P1D")))],
        "2026-03-29T00:00:00",
        "2026-03-30T00:00:00",
        "pass",
    ),
    case(
        "whole unit rounding DST day wall clock plus one second",
        "2026-04-01T12:00:00",
        [("global", P((1, "P1D")))],
        "2026-03-29T00:00:00",
        "2026-03-30T00:00:01",
        Fail(
            "MAX_SPAN_EXCEEDED",
            "max_span",
            "global",
            (1, "P1D"),
            "Range can't be longer than 1 day. This one is 2 days.",
        ),
    ),
    case(
        "Last 3 months",
        "2025-05-31T14:30:00",
        [("global", P((3, "P1M"), (13, "P1M"), (0, "P1D")))],
        "2025-02-28T00:00:00",
        "2025-05-31T00:00:00",
        "pass",
    ),
    case(
        "Last 3 months, 1 year ago",
        "2025-05-31T14:30:00",
        [("global", P((3, "P1M"), (13, "P1M"), (0, "P1D")))],
        "2024-02-28T00:00:00",
        "2024-05-31T00:00:00",
        Fail(
            "MAX_SPAN_EXCEEDED",
            "max_span",
            "global",
            (3, "P1M"),
            'Time comparison "1 year ago": Range can\'t be longer than 3 months. This '
            "one is 4 months.",
        ),
        time_offset="1 year ago",
    ),
    case(
        "Current quarter",
        "2025-05-31T14:30:00",
        [("global", P((3, "P1M"), (13, "P1M"), (0, "P1D")))],
        "2025-04-01T00:00:00",
        "2025-07-01T00:00:00",
        Fail(
            "MAX_LOOK_FORWARD_EXCEEDED",
            "max_look_forward",
            "global",
            (0, "P1D"),
            "End can't be later than today.",
        ),
    ),
    case(
        "previous calendar quarter",
        "2025-05-31T14:30:00",
        [("global", P((3, "P1M"), (13, "P1M"), (0, "P1D")))],
        "2025-01-01T00:00:00",
        "2025-04-01T00:00:00",
        "pass",
    ),
    case(
        "sub-day 08:30:00",
        "2025-05-31T14:30:00",
        [("global", P(None, (6, "PT1H")))],
        "2025-05-31T08:30:00",
        "2025-05-31T14:30:00",
        "pass",
    ),
    case(
        "sub-day 08:29:59",
        "2025-05-31T14:30:00",
        [("global", P(None, (6, "PT1H")))],
        "2025-05-31T08:29:59",
        "2025-05-31T14:30:00",
        "pass",
    ),
    case(
        "sub-day 08:29:58",
        "2025-05-31T14:30:00",
        [("global", P(None, (6, "PT1H")))],
        "2025-05-31T08:29:58",
        "2025-05-31T14:30:00",
        Fail(
            "MAX_LOOK_BACK_EXCEEDED",
            "max_look_back",
            "global",
            (6, "PT1H"),
            "Start can't be earlier than May 31, 2025 08:30 (6 hours ago).",
        ),
    ),
    case(
        "tie 3 x 13 x P1M",
        "2025-05-31T14:30:00",
        [
            ("global", P(None, (13, "P1M"))),
            ("dataset", P(None, (13, "P1M"))),
            ("dashboard", P(None, (13, "P1M"))),
        ],
        "2023-01-01T00:00:00",
        "2025-05-01T00:00:00",
        Fail(
            "MAX_LOOK_BACK_EXCEEDED",
            "max_look_back",
            "global",
            (13, "P1M"),
            "Start can't be earlier than Apr 30, 2024 (13 months ago).",
        ),
    ),
    case(
        "12 x P1M vs 1 x P1Y",
        "2025-05-31T14:30:00",
        [("global", P(None, (12, "P1M"))), ("dashboard", P(None, (1, "P1Y")))],
        "2023-01-01T00:00:00",
        "2025-05-01T00:00:00",
        Fail(
            "MAX_LOOK_BACK_EXCEEDED",
            "max_look_back",
            "global",
            (12, "P1M"),
            "Start can't be earlier than May 31, 2024 (12 months ago).",
        ),
    ),
    case(
        "dataset 6 x P1M",
        "2025-05-31T14:30:00",
        [
            ("global", P(None, (13, "P1M"))),
            ("dataset", P(None, (6, "P1M"))),
            ("dashboard", P(None, (13, "P1M"))),
        ],
        "2023-01-01T00:00:00",
        "2025-05-01T00:00:00",
        Fail(
            "MAX_LOOK_BACK_EXCEEDED",
            "max_look_back",
            "dataset",
            (6, "P1M"),
            "Start can't be earlier than Nov 30, 2024 (6 months ago).",
        ),
    ),
    case(
        "spans 90 x P1D + 3 x P1M",
        "2025-05-31T14:30:00",
        [("global", P((90, "P1D"))), ("dashboard", P((3, "P1M")))],
        "2025-02-28T00:00:00",
        "2025-05-31T00:00:00",
        Fail(
            "MAX_SPAN_EXCEEDED",
            "max_span",
            "global",
            (90, "P1D"),
            "Range can't be longer than 90 days. This one is 92 days.",
        ),
    ),
    case(
        "3 months back, May 31",
        "2025-05-31T14:30:00",
        [("global", P(None, (3, "P1M")))],
        "2025-02-27T00:00:00",
        "2025-03-01T00:00:00",
        Fail(
            "MAX_LOOK_BACK_EXCEEDED",
            "max_look_back",
            "global",
            (3, "P1M"),
            "Start can't be earlier than Feb 28, 2025 (3 months ago).",
        ),
    ),
    case(
        "1 year back, Feb 29",
        "2024-02-29T10:00:00",
        [("global", P(None, (1, "P1Y")))],
        "2023-02-27T00:00:00",
        "2023-03-01T00:00:00",
        Fail(
            "MAX_LOOK_BACK_EXCEEDED",
            "max_look_back",
            "global",
            (1, "P1Y"),
            "Start can't be earlier than Feb 28, 2023 (1 year ago).",
        ),
    ),
    case(
        "open end",
        "2025-05-31T14:30:00",
        [("global", P((3, "P1M"), (13, "P1M"), (0, "P1D")))],
        "2025-05-01T00:00:00",
        None,
        Fail("UNBOUNDED_RANGE", None, None, None, "An end date is required."),
    ),
    case(
        "open end + dashboard",
        "2025-05-31T14:30:00",
        [("global", P((3, "P1M"), (13, "P1M"), (0, "P1D")))],
        "2025-05-01T00:00:00",
        None,
        Fail(
            "UNBOUNDED_RANGE",
            None,
            None,
            None,
            "This chart requires a bounded time range. Ask a dashboard editor to add "
            "or scope a time range filter.",
        ),
        dashboard_id=7,
    ),
    case(
        "No filter",
        "2025-05-31T14:30:00",
        [("global", P((3, "P1M"), (13, "P1M"), (0, "P1D")))],
        None,
        None,
        Fail(
            "UNBOUNDED_RANGE",
            None,
            None,
            None,
            "Choose a start and an end date. Time range limits are on.",
        ),
    ),
    case(
        "NO_VALID closed",
        "2025-05-31T14:30:00",
        [("global", P(None, (0, "PT1H"))), ("dashboard", P(None, None, (0, "PT1H")))],
        "2025-05-31T10:00:00",
        "2025-05-31T12:00:00",
        Fail(
            "NO_VALID_RANGE",
            None,
            None,
            None,
            "No time range fits the limits: the earliest start (now) is not before "
            "the latest end (now). Ask an editor or admin to fix the limits.",
        ),
    ),
    case(
        "NO_VALID open end",
        "2025-05-31T14:30:00",
        [("global", P(None, (0, "PT1H"))), ("dashboard", P(None, None, (0, "PT1H")))],
        "2025-05-31T10:00:00",
        None,
        Fail(
            "NO_VALID_RANGE",
            None,
            None,
            None,
            "No time range fits the limits: the earliest start (now) is not before "
            "the latest end (now). Ask an editor or admin to fix the limits.",
        ),
    ),
    case(
        "NO_VALID No filter",
        "2025-05-31T14:30:00",
        [("global", P(None, (0, "PT1H"))), ("dashboard", P(None, None, (0, "PT1H")))],
        None,
        None,
        Fail(
            "NO_VALID_RANGE",
            None,
            None,
            None,
            "No time range fits the limits: the earliest start (now) is not before "
            "the latest end (now). Ask an editor or admin to fix the limits.",
        ),
    ),
    case(
        "start after end (resolved dates swapped)",
        "2025-05-31T14:30:00",
        [("global", P((3, "P1M"), (13, "P1M"), (0, "P1D")))],
        "2025-05-02T00:00:00",
        "2025-05-01T00:00:00",
        "since_after_until",
    ),
    case(
        "no limits, No filter",
        "2025-05-31T14:30:00",
        [("global", P()), ("dataset", P()), ("dashboard", P())],
        None,
        None,
        "no_limits",
    ),
    case(
        "PT0.5H look-back",
        "2025-05-31T14:30:00",
        [("global", P(None, (1, "PT0.5H")))],
        "2025-05-31T13:00:00",
        "2025-05-31T14:30:00",
        Fail(
            "MAX_LOOK_BACK_EXCEEDED",
            "max_look_back",
            "global",
            (1, "PT0.5H"),
            "Start can't be earlier than May 31, 2025 14:00 (30 minutes ago).",
        ),
    ),
    case(
        "P0.25Y span, 1 year ago",
        "2025-05-31T14:30:00",
        [("global", P((1, "P0.25Y")))],
        "2024-02-28T00:00:00",
        "2024-05-31T00:00:00",
        Fail(
            "MAX_SPAN_EXCEEDED",
            "max_span",
            "global",
            (1, "P0.25Y"),
            'Time comparison "1 year ago": Range can\'t be longer than 1 quarter. '
            "This one is 2 quarters.",
        ),
        time_offset="1 year ago",
    ),
    case(
        "P3M span",
        "2025-05-31T14:30:00",
        [("global", P((1, "P3M")))],
        "2025-01-01T00:00:00",
        "2025-05-31T00:00:00",
        Fail(
            "MAX_SPAN_EXCEEDED",
            "max_span",
            "global",
            (1, "P3M"),
            "Range can't be longer than 1 quarter. This one is 2 quarters.",
        ),
    ),
    case(
        "P3M look-back x 2",
        "2025-05-31T14:30:00",
        [("global", P(None, (2, "P3M")))],
        "2024-11-01T00:00:00",
        "2025-05-31T00:00:00",
        Fail(
            "MAX_LOOK_BACK_EXCEEDED",
            "max_look_back",
            "global",
            (2, "P3M"),
            "Start can't be earlier than Nov 30, 2024 (2 quarters ago).",
        ),
    ),
    case(
        "unknown grain P1Q",
        "2025-05-31T14:30:00",
        [("global", P((1, "P1Q")))],
        "2025-02-28T00:00:00",
        "2025-05-31T00:00:00",
        "invalid_policy",
    ),
    case(
        "month end, 3 months back passes at the clamped bound",
        "2025-05-31T14:30:00",
        [("global", P(None, (3, "P1M")))],
        "2025-02-28T00:00:00",
        "2025-05-31T00:00:00",
        "pass",
    ),
    case(
        "leap day, 1 year back passes at the clamped bound",
        "2024-02-29T10:00:00",
        [("global", P(None, (1, "P1Y")))],
        "2023-02-28T00:00:00",
        "2024-02-29T00:00:00",
        "pass",
    ),
    case(
        "month end, 1 month span from Mar 31",
        "2025-05-31T14:30:00",
        [("global", P((1, "P1M")))],
        "2025-02-28T00:00:00",
        "2025-03-31T00:00:00",
        "pass",
    ),
    case(
        "month end, 1 month span from Feb 27 fails",
        "2025-05-31T14:30:00",
        [("global", P((1, "P1M")))],
        "2025-02-27T00:00:00",
        "2025-03-31T00:00:00",
        Fail(
            "MAX_SPAN_EXCEEDED",
            "max_span",
            "global",
            (1, "P1M"),
            "Range can't be longer than 1 month. This one is 2 months.",
        ),
    ),
    case(
        "zero look-back, start today passes",
        "2025-05-31T14:30:00",
        [("global", P(None, (0, "P1D")))],
        "2025-05-31T00:00:00",
        "2025-05-31T14:00:00",
        "pass",
    ),
    case(
        "zero look-back, start yesterday fails",
        "2025-05-31T14:30:00",
        [("global", P(None, (0, "P1D")))],
        "2025-05-30T00:00:00",
        "2025-05-31T14:00:00",
        Fail(
            "MAX_LOOK_BACK_EXCEEDED",
            "max_look_back",
            "global",
            (0, "P1D"),
            "Start can't be earlier than today.",
        ),
    ),
    case(
        "zero look-forward, end tomorrow midnight passes",
        "2025-05-31T14:30:00",
        [("global", P(None, None, (0, "P1D")))],
        "2025-05-30T00:00:00",
        "2025-06-01T00:00:00",
        "pass",
    ),
    case(
        "zero look-forward in hours, end one second past now passes",
        "2025-05-31T14:30:00",
        [("global", P(None, None, (0, "PT1H")))],
        "2025-05-31T00:00:00",
        "2025-05-31T14:30:01",
        "pass",
    ),
    case(
        "zero look-forward in hours, end two seconds past now fails",
        "2025-05-31T14:30:00",
        [("global", P(None, None, (0, "PT1H")))],
        "2025-05-31T00:00:00",
        "2025-05-31T14:30:02",
        Fail(
            "MAX_LOOK_FORWARD_EXCEEDED",
            "max_look_forward",
            "global",
            (0, "PT1H"),
            "End can't be later than now.",
        ),
    ),
    case(
        "sub-day span of exactly 6 hours passes",
        "2025-05-31T14:30:00",
        [("global", P((6, "PT1H")))],
        "2025-05-31T08:30:00",
        "2025-05-31T14:30:00",
        "pass",
    ),
    case(
        "sub-day span one second over fails",
        "2025-05-31T14:30:00",
        [("global", P((6, "PT1H")))],
        "2025-05-31T08:29:59",
        "2025-05-31T14:30:00",
        Fail(
            "MAX_SPAN_EXCEEDED",
            "max_span",
            "global",
            (6, "PT1H"),
            "Range can't be longer than 6 hours. This one is 7 hours.",
        ),
    ),
    case(
        "1 hour span, 1 hour 59 minutes 59 seconds reads 2 hours",
        "2026-06-15T12:00:00",
        [("global", P((1, "PT1H")))],
        "2026-06-11T12:00:01",
        "2026-06-11T14:00:00",
        Fail(
            "MAX_SPAN_EXCEEDED",
            "max_span",
            "global",
            (1, "PT1H"),
            "Range can't be longer than 1 hour. This one is 2 hours.",
        ),
    ),
    case(
        "1 day span, 1 day 23 hours 59 minutes 59 seconds reads 2 days",
        "2026-06-15T12:00:00",
        [("global", P((1, "P1D")))],
        "2026-06-11T00:00:00",
        "2026-06-12T23:59:59",
        Fail(
            "MAX_SPAN_EXCEEDED",
            "max_span",
            "global",
            (1, "P1D"),
            "Range can't be longer than 1 day. This one is 2 days.",
        ),
    ),
    case(
        "1 week span, 13 days 23 hours 59 minutes 59 seconds reads 2 weeks",
        "2026-06-15T12:00:00",
        [("global", P((1, "P1W")))],
        "2026-06-01T00:00:01",
        "2026-06-15T00:00:00",
        Fail(
            "MAX_SPAN_EXCEEDED",
            "max_span",
            "global",
            (1, "P1W"),
            "Range can't be longer than 1 week. This one is 2 weeks.",
        ),
    ),
    case(
        "spring, 6 hours back, start 02:00 passes",
        "2026-03-29T08:00:00",
        [("global", P(None, (6, "PT1H")))],
        "2026-03-29T02:00:00",
        "2026-03-29T08:00:00",
        "pass",
    ),
    case(
        "spring, 6 hours back, start 01:59:58 fails",
        "2026-03-29T08:00:00",
        [("global", P(None, (6, "PT1H")))],
        "2026-03-29T01:59:58",
        "2026-03-29T08:00:00",
        Fail(
            "MAX_LOOK_BACK_EXCEEDED",
            "max_look_back",
            "global",
            (6, "PT1H"),
            "Start can't be earlier than Mar 29, 2026 02:00 (6 hours ago).",
        ),
    ),
    case(
        "autumn, 6 hours back, start 23:00 the day before passes",
        "2026-10-25T05:00:00",
        [("global", P(None, (6, "PT1H")))],
        "2026-10-24T23:00:00",
        "2026-10-25T05:00:00",
        "pass",
    ),
    case(
        "autumn, 6 hours back, start 22:59:58 the day before fails",
        "2026-10-25T05:00:00",
        [("global", P(None, (6, "PT1H")))],
        "2026-10-24T22:59:58",
        "2026-10-25T05:00:00",
        Fail(
            "MAX_LOOK_BACK_EXCEEDED",
            "max_look_back",
            "global",
            (6, "PT1H"),
            "Start can't be earlier than Oct 24, 2026 23:00 (6 hours ago).",
        ),
    ),
    case(
        "spring, 2 hours forward, end 02:30 passes",
        "2026-03-29T00:30:00",
        [("global", P(None, None, (2, "PT1H")))],
        "2026-03-29T00:00:00",
        "2026-03-29T02:30:00",
        "pass",
    ),
    case(
        "spring, 2 hours forward, end 02:30:02 fails",
        "2026-03-29T00:30:00",
        [("global", P(None, None, (2, "PT1H")))],
        "2026-03-29T00:00:00",
        "2026-03-29T02:30:02",
        Fail(
            "MAX_LOOK_FORWARD_EXCEEDED",
            "max_look_forward",
            "global",
            (2, "PT1H"),
            "End can't be later than Mar 29, 2026 02:30 (2 hours from now).",
        ),
    ),
    case(
        "spring, 1 day back from 14:30, start Mar 28 passes",
        "2026-03-29T14:30:00",
        [("global", P(None, (1, "P1D")))],
        "2026-03-28T00:00:00",
        "2026-03-29T14:00:00",
        "pass",
    ),
    case(
        "spring, 1 day back from 14:30, start Mar 27 23:00 fails",
        "2026-03-29T14:30:00",
        [("global", P(None, (1, "P1D")))],
        "2026-03-27T23:00:00",
        "2026-03-29T14:00:00",
        Fail(
            "MAX_LOOK_BACK_EXCEEDED",
            "max_look_back",
            "global",
            (1, "P1D"),
            "Start can't be earlier than Mar 28, 2026 (1 day ago).",
        ),
    ),
    case(
        "spring, 1 day back from Mar 30, start Mar 29 passes",
        "2026-03-30T10:00:00",
        [("global", P(None, (1, "P1D")))],
        "2026-03-29T00:00:00",
        "2026-03-30T10:00:00",
        "pass",
    ),
    case(
        "spring, 1 day back from Mar 30, start Mar 28 23:00 fails",
        "2026-03-30T10:00:00",
        [("global", P(None, (1, "P1D")))],
        "2026-03-28T23:00:00",
        "2026-03-30T10:00:00",
        Fail(
            "MAX_LOOK_BACK_EXCEEDED",
            "max_look_back",
            "global",
            (1, "P1D"),
            "Start can't be earlier than Mar 29, 2026 (1 day ago).",
        ),
    ),
    case(
        "spring, 1 day span over the 23-hour day passes",
        "2026-03-30T12:00:00",
        [("global", P((1, "P1D")))],
        "2026-03-29T00:00:00",
        "2026-03-30T00:00:00",
        "pass",
    ),
    case(
        "spring, 1 day span to 01:00 the next day fails",
        "2026-03-30T12:00:00",
        [("global", P((1, "P1D")))],
        "2026-03-29T00:00:00",
        "2026-03-30T01:00:00",
        Fail(
            "MAX_SPAN_EXCEEDED",
            "max_span",
            "global",
            (1, "P1D"),
            "Range can't be longer than 1 day. This one is 2 days.",
        ),
    ),
    case(
        "autumn, 1 day span over the 25-hour day passes",
        "2026-10-26T12:00:00",
        [("global", P((1, "P1D")))],
        "2026-10-25T00:00:00",
        "2026-10-26T00:00:00",
        "pass",
    ),
    case(
        "autumn, 1 day span to 01:00 the next day fails",
        "2026-10-26T12:00:00",
        [("global", P((1, "P1D")))],
        "2026-10-25T00:00:00",
        "2026-10-26T01:00:00",
        Fail(
            "MAX_SPAN_EXCEEDED",
            "max_span",
            "global",
            (1, "P1D"),
            "Range can't be longer than 1 day. This one is 2 days.",
        ),
    ),
    case(
        "dataset look-back, dashboard look-forward, start too early",
        "2025-05-31T14:30:00",
        [("dataset", P(None, (6, "P1M"))), ("dashboard", P(None, None, (0, "P1D")))],
        "2024-01-01T00:00:00",
        "2025-05-01T00:00:00",
        Fail(
            "MAX_LOOK_BACK_EXCEEDED",
            "max_look_back",
            "dataset",
            (6, "P1M"),
            "Start can't be earlier than Nov 30, 2024 (6 months ago).",
        ),
    ),
    case(
        "dashboard look-back, dataset look-forward, start too early",
        "2025-05-31T14:30:00",
        [("dataset", P(None, None, (0, "P1D"))), ("dashboard", P(None, (6, "P1M")))],
        "2024-01-01T00:00:00",
        "2025-05-01T00:00:00",
        Fail(
            "MAX_LOOK_BACK_EXCEEDED",
            "max_look_back",
            "dashboard",
            (6, "P1M"),
            "Start can't be earlier than Nov 30, 2024 (6 months ago).",
        ),
    ),
    case(
        "span tie dataset=dashboard 30 d",
        "2026-10-30T12:00:00",
        [("global", None), ("dataset", P((30, "P1D"))), ("dashboard", P((30, "P1D")))],
        "2026-09-15T00:00:00",
        "2026-10-30T00:00:00",
        Fail(
            "MAX_SPAN_EXCEEDED",
            "max_span",
            "dataset",
            (30, "P1D"),
            "Range can't be longer than 30 days. This one is 45 days.",
        ),
    ),
    case(
        "look-back tie 30 d",
        "2026-10-30T12:00:00",
        [
            ("global", None),
            ("dataset", P(None, (30, "P1D"))),
            ("dashboard", P(None, (30, "P1D"))),
        ],
        "2026-09-01T00:00:00",
        "2026-10-30T00:00:00",
        Fail(
            "MAX_LOOK_BACK_EXCEEDED",
            "max_look_back",
            "dataset",
            (30, "P1D"),
            "Start can't be earlier than Sep 30, 2026 (30 days ago).",
        ),
    ),
    case(
        "look-forward tie 1 d",
        "2026-10-30T12:00:00",
        [
            ("global", None),
            ("dataset", P(None, None, (1, "P1D"))),
            ("dashboard", P(None, None, (1, "P1D"))),
        ],
        "2026-10-30T00:00:00",
        "2026-11-05T00:00:00",
        Fail(
            "MAX_LOOK_FORWARD_EXCEEDED",
            "max_look_forward",
            "dataset",
            (1, "P1D"),
            "End can't be later than Oct 31, 2026 (1 day from now).",
        ),
    ),
    case(
        "span tie in other units (4 weeks vs 28 days)",
        "2026-10-30T12:00:00",
        [("global", None), ("dataset", P((4, "P1W"))), ("dashboard", P((28, "P1D")))],
        "2026-09-15T00:00:00",
        "2026-10-30T00:00:00",
        Fail(
            "MAX_SPAN_EXCEEDED",
            "max_span",
            "dataset",
            (4, "P1W"),
            "Range can't be longer than 4 weeks. This one is 7 weeks.",
        ),
    ),
    case(
        "control: dashboard stricter (20 d vs 30 d)",
        "2026-10-30T12:00:00",
        [("global", None), ("dataset", P((30, "P1D"))), ("dashboard", P((20, "P1D")))],
        "2026-09-15T00:00:00",
        "2026-10-30T00:00:00",
        Fail(
            "MAX_SPAN_EXCEEDED",
            "max_span",
            "dashboard",
            (20, "P1D"),
            "Range can't be longer than 20 days. This one is 45 days.",
        ),
    ),
    case(
        "control: global ties too (global first both orders)",
        "2026-10-30T12:00:00",
        [
            ("global", P((30, "P1D"))),
            ("dataset", P((30, "P1D"))),
            ("dashboard", P((30, "P1D"))),
        ],
        "2026-09-15T00:00:00",
        "2026-10-30T00:00:00",
        Fail(
            "MAX_SPAN_EXCEEDED",
            "max_span",
            "global",
            (30, "P1D"),
            "Range can't be longer than 30 days. This one is 45 days.",
        ),
    ),
    case(
        "Last month on Mar 31, 1 month span passes",
        "2026-03-31T10:00:00",
        [("global", P((1, "P1M"), (13, "P1M"), (0, "P1D")))],
        "2026-02-28T00:00:00",
        "2026-03-31T00:00:00",
        "pass",
    ),
    case(
        "Last quarter on May 31, 1 quarter span passes",
        "2026-05-31T10:00:00",
        [("global", P((1, "P3M"), (13, "P1M"), (0, "P1D")))],
        "2026-02-28T00:00:00",
        "2026-05-31T00:00:00",
        "pass",
    ),
    case(
        "Last year on Feb 29, 1 year span passes",
        "2028-02-29T10:00:00",
        [("global", P((1, "P1Y"), (13, "P1M"), (0, "P1D")))],
        "2027-02-28T00:00:00",
        "2028-02-29T00:00:00",
        "pass",
    ),
    case(
        "7 days back, start exactly at now minus 7 days passes",
        "2026-11-03T14:30:00",
        [("global", P(None, (7, "P1D"), (0, "P1D")))],
        "2026-10-27T14:30:00",
        "2026-11-03T14:30:00",
        "pass",
    ),
    case(
        "7 days back, start one second earlier passes",
        "2026-11-03T14:30:00",
        [("global", P(None, (7, "P1D"), (0, "P1D")))],
        "2026-10-27T14:29:59",
        "2026-11-03T14:30:00",
        "pass",
    ),
    case(
        "7 days back, start one second before midnight 7 days ago fails",
        "2026-11-03T14:30:00",
        [("global", P(None, (7, "P1D"), (0, "P1D")))],
        "2026-10-26T23:59:59",
        "2026-11-03T14:30:00",
        Fail(
            "MAX_LOOK_BACK_EXCEEDED",
            "max_look_back",
            "global",
            (7, "P1D"),
            "Start can't be earlier than Oct 27, 2026 (7 days ago).",
        ),
    ),
    case(
        "Last 7 days, 7 days back passes",
        "2026-11-03T14:30:00",
        [("global", P(None, (7, "P1D"), (0, "P1D")))],
        "2026-10-27T00:00:00",
        "2026-11-03T00:00:00",
        "pass",
    ),
    case(
        "Today, zero look-forward passes",
        "2026-11-03T14:30:00",
        [("global", P(None, (7, "P1D"), (0, "P1D")))],
        "2026-11-03T00:00:00",
        "2026-11-04T00:00:00",
        "pass",
    ),
    case(
        "Today, zero look-back passes",
        "2026-11-03T14:30:00",
        [("global", P(None, (0, "P1D"), (1, "P1D")))],
        "2026-11-03T00:00:00",
        "2026-11-04T00:00:00",
        "pass",
    ),
    case(
        "zero look-back, start at now passes",
        "2026-11-03T14:30:00",
        [("global", P(None, (0, "P1D"), (1, "P1D")))],
        "2026-11-03T14:30:00",
        "2026-11-04T00:00:00",
        "pass",
    ),
    case(
        "zero look-back, start one second before midnight today fails",
        "2026-11-03T14:30:00",
        [("global", P(None, (0, "P1D"), (1, "P1D")))],
        "2026-11-02T23:59:59",
        "2026-11-03T14:30:00",
        Fail(
            "MAX_LOOK_BACK_EXCEEDED",
            "max_look_back",
            "global",
            (0, "P1D"),
            "Start can't be earlier than today.",
        ),
    ),
]


def outcome(
    now: str,
    levels: list[tuple[str, dict[str, Any] | None]],
    since: str | None,
    until: str | None,
    time_offset: str | None,
    dashboard_id: int | None,
) -> str | Fail:
    def parse(value: str | None) -> datetime | None:
        return datetime.fromisoformat(value) if value else None

    try:
        parsed = [(source, parse_time_range_limits(raw)) for source, raw in levels]
    except TimeRangeLimitsInvalidError:
        return "invalid_policy"
    limits = resolve_time_range_limits(parsed, datetime.fromisoformat(now))
    if limits is None:
        return "no_limits"
    try:
        every = date_range_failures(
            parse(since),
            parse(until),
            limits,
            time_offset=time_offset,
            dashboard_id=dashboard_id,
        )
        validate_date_range(
            parse(since),
            parse(until),
            limits,
            time_offset=time_offset,
            dashboard_id=dashboard_id,
            timezone="UTC",
        )
    except TimeRangeLimitError as ex:
        extra = ex.error.extra or {}
        limit = extra["limit"]
        failure = Fail(
            extra["reason_code"],
            extra["rule"],
            extra["source"],
            None if limit is None else (limit["quantity"], limit["time_grain"]),
            ex.error.message,
        )
        assert every[0].message == failure.message
        assert every[0].reason_code == failure.reason_code
        return failure
    except ValueError:
        return "since_after_until"
    assert every == []
    return "pass"


@pytest.mark.parametrize(
    "now, levels, since, until, expected, time_offset, dashboard_id", CASES
)
def test_date_range_case(
    app_context: None,
    mocker: MockerFixture,
    now: str,
    levels: list[tuple[str, dict[str, Any] | None]],
    since: str | None,
    until: str | None,
    expected: str | Fail,
    time_offset: str | None,
    dashboard_id: int | None,
) -> None:
    mocker.patch.dict(current_app.config, ALIAS_ADDONS)
    assert outcome(now, levels, since, until, time_offset, dashboard_id) == expected
