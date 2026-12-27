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
"""Calendar periods requested with inclusive start_date/end_date.

An explicit ``time_range`` ``'<start> : <end>'`` excludes its end, so a caller
that writes the last day of a period (``'2025-01-01 : 2025-08-31'`` for
"January to August") silently drops that day. ``start_date``/``end_date`` take
the first and last day to include and become the equivalent half-open range.
"""

from __future__ import annotations

import inspect
import re
from datetime import date, datetime, timedelta
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

import superset.mcp_service as mcp_service_package
from superset.mcp_service.semantic_layer.schemas import GetTableRequest
from superset.utils.date_parser import get_since_until


def _bounds(time_range: str | None) -> tuple[datetime | None, datetime | None]:
    return get_since_until(time_range=time_range)


def test_get_table_inclusive_end_date_covers_the_whole_last_day() -> None:
    request = GetTableRequest(
        view_id=1, metrics=["revenue"], start_date="2025-08-01", end_date="2025-08-31"
    )

    assert request.time_range == "2025-08-01 : 2025-09-01"
    assert _bounds(request.time_range) == (
        datetime(2025, 8, 1),
        datetime(2025, 9, 1),
    )


def test_get_table_dates_and_time_range_together_are_refused() -> None:
    with pytest.raises(ValidationError, match="either time_range or start_date"):
        GetTableRequest(
            view_id=1,
            metrics=["m"],
            time_range="Last week",
            start_date="2025-01-01",
            end_date="2025-01-31",
        )


@pytest.mark.parametrize(
    "dates", [{"start_date": "2025-01-01"}, {"end_date": "2025-01-31"}]
)
def test_get_table_one_date_alone_is_refused(dates: dict[str, str]) -> None:
    with pytest.raises(ValidationError, match="both start_date and end_date"):
        GetTableRequest(view_id=1, metrics=["m"], **dates)


def test_get_table_end_before_start_is_refused() -> None:
    with pytest.raises(ValidationError, match="end_date must not be before"):
        GetTableRequest(
            view_id=1,
            metrics=["m"],
            start_date="2025-02-01",
            end_date="2025-01-31",
        )


# Recorded get_table requests whose explicit ranges ended on the last day of the
# period the user asked for, with the half-open bounds a source query uses for
# that period. Each replay keeps the dates the caller wrote and passes them as
# the inclusive start_date/end_date.
RECORDED_REQUESTS: list[tuple[str, dict[str, Any], tuple[datetime, datetime]]] = [
    (
        "top customers in 2024",
        {
            "view_id": 6,
            "metrics": ["revenue"],
            "dimensions": ["order_id__customer__customer_name"],
            "time_column": "metric_time",
            "time_range": "2024-01-01 : 2024-12-31",
            "order_by": ["revenue"],
            "order_desc": True,
            "row_limit": 3,
        },
        (datetime(2024, 1, 1), datetime(2025, 1, 1)),
    ),
    (
        "weekly orders, Monday 3 March to Sunday 30 March 2025",
        {
            "view_id": 6,
            "metrics": ["orders"],
            "dimensions": ["metric_time"],
            "time_column": "metric_time",
            "time_grain": "P1W",
            "time_range": "2025-03-03 : 2025-03-30",
            "order_by": ["metric_time"],
            "order_desc": False,
        },
        (datetime(2025, 3, 3), datetime(2025, 3, 31)),
    ),
    (
        "monthly revenue, January to August 2025",
        {
            "view_id": 6,
            "metrics": ["revenue", "revenue_growth_mom"],
            "dimensions": ["metric_time"],
            "time_column": "metric_time",
            "time_grain": "P1M",
            "time_range": "2025-01-01 : 2025-08-31",
            "order_by": ["metric_time"],
            "order_desc": False,
        },
        (datetime(2025, 1, 1), datetime(2025, 9, 1)),
    ),
    (
        "births by gender in the 1990s",
        {
            "view_id": 5,
            "metrics": ["usa_births_names_sum_num"],
            "dimensions": ["usa_births_names_row__gender"],
            "time_column": "metric_time",
            "time_range": "1990-01-01 : 1999-12-31",
        },
        (datetime(1990, 1, 1), datetime(2000, 1, 1)),
    ),
]


@pytest.mark.parametrize(
    ("args", "expected"),
    [(args, expected) for _, args, expected in RECORDED_REQUESTS],
    ids=[name for name, _, _ in RECORDED_REQUESTS],
)
def test_recorded_calendar_requests_replay_to_the_full_period(
    args: dict[str, Any], expected: tuple[datetime, datetime]
) -> None:
    # As recorded, the explicit range stops a day short of the period.
    recorded_end: datetime | None = _bounds(GetTableRequest(**args).time_range)[1]
    assert recorded_end is not None
    assert recorded_end < expected[1]

    start, end = (part.strip() for part in args["time_range"].split(" : "))
    replay = {key: value for key, value in args.items() if key != "time_range"}
    request = GetTableRequest(**replay, start_date=start, end_date=end)

    assert _bounds(request.time_range) == expected


def _mcp_field_descriptions() -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for module_name in (
        "superset.mcp_service.chart.schemas",
        "superset.mcp_service.dashboard.schemas",
        "superset.mcp_service.dataset.schemas",
        "superset.mcp_service.semantic_layer.schemas",
    ):
        module = __import__(module_name, fromlist=["_"])
        for name, obj in vars(module).items():
            if (
                inspect.isclass(obj)
                and issubclass(obj, BaseModel)
                and obj.__module__ == module_name
            ):
                for field_name, field in obj.model_fields.items():
                    if field.description:
                        found.append((f"{name}.{field_name}", field.description))
    return found


def test_no_mcp_description_shows_a_range_that_drops_its_last_day() -> None:
    """An example like '2024-01-01 : 2024-12-31' reads as all of 2024 but the
    end is exclusive, so it teaches callers to drop December 31."""
    assert mcp_service_package is not None
    offenders = [
        name
        for name, description in _mcp_field_descriptions()
        for end in _EXPLICIT_RANGE_END.findall(description)
        if (date.fromisoformat(end) + timedelta(days=1)).day == 1
    ]
    assert offenders == []


_EXPLICIT_RANGE_END = re.compile(r"\d{4}-\d{2}-\d{2} : (\d{4}-\d{2}-\d{2})")


def test_get_table_end_date_at_the_calendar_limit_is_a_validation_error() -> None:
    with pytest.raises(ValidationError, match="end_date"):
        GetTableRequest(
            view_id=1, metrics=["m"], start_date="2025-01-01", end_date="9999-12-31"
        )


def test_get_table_request_validates_from_its_own_dump() -> None:
    request = GetTableRequest(
        view_id=1, metrics=["m"], start_date="2025-08-01", end_date="2025-08-31"
    )

    again = GetTableRequest.model_validate(request.model_dump())

    assert again.time_range == "2025-08-01 : 2025-09-01"
