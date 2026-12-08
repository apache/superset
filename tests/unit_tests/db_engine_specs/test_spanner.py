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

import pytest
from sqlalchemy import column, Date, DateTime

from superset.constants import TimeGrain


# Test that the Spanner engine spec exposes the correct time grains
def test_spanner_engine_spec_exposes_time_grains() -> None:
    from superset.db_engine_specs import get_engine_spec
    from superset.db_engine_specs.spanner import SpannerEngineSpec

    engine_spec = get_engine_spec("spanner", "spanner")

    assert engine_spec is SpannerEngineSpec
    assert {grain.duration for grain in engine_spec.get_time_grains()} == {
        TimeGrain.SECOND,
        TimeGrain.MINUTE,
        TimeGrain.HOUR,
        TimeGrain.DAY,
        TimeGrain.WEEK,
        TimeGrain.WEEK_STARTING_SUNDAY,
        TimeGrain.WEEK_STARTING_MONDAY,
        TimeGrain.MONTH,
        TimeGrain.QUARTER,
        TimeGrain.YEAR,
    }


@pytest.mark.parametrize(
    ("grain", "date_part"),
    [
        (TimeGrain.DAY, "DAY"),
        (TimeGrain.MONTH, "MONTH"),
        (TimeGrain.YEAR, "YEAR"),
        (TimeGrain.QUARTER, "QUARTER"),
        (TimeGrain.WEEK, "WEEK"),
        (TimeGrain.WEEK_STARTING_SUNDAY, "WEEK(SUNDAY)"),
        (TimeGrain.WEEK_STARTING_MONDAY, "WEEK(MONDAY)"),
    ],
)
@pytest.mark.parametrize("column_type", [Date(), DateTime()])
def test_spanner_time_grain_sql(
    grain: TimeGrain, date_part: str, column_type: Date | DateTime
) -> None:
    from superset.db_engine_specs.spanner import SpannerEngineSpec

    expr = SpannerEngineSpec.get_timestamp_expr(
        column("event_time", column_type), None, grain
    )

    expected = (
        f"DATE_TRUNC(event_time, {date_part})"
        if isinstance(column_type, Date)
        else f"TIMESTAMP_TRUNC(event_time, {date_part}, 'UTC')"
    )
    assert str(expr.compile()) == expected
    assert expr.type is column_type


@pytest.mark.parametrize(
    ("grain", "date_part"),
    [
        (TimeGrain.SECOND, "SECOND"),
        (TimeGrain.MINUTE, "MINUTE"),
        (TimeGrain.HOUR, "HOUR"),
    ],
)
def test_spanner_sub_day_time_grain_sql(grain: TimeGrain, date_part: str) -> None:
    from superset.db_engine_specs.spanner import SpannerEngineSpec

    expr = SpannerEngineSpec.get_timestamp_expr(
        column("event_time", DateTime()), None, grain
    )

    assert str(expr.compile()) == f"TIMESTAMP_TRUNC(event_time, {date_part}, 'UTC')"


# Test that the Spanner engine spec preserves the column type when no time grain
def test_spanner_without_time_grain_preserves_column() -> None:
    from superset.db_engine_specs.spanner import SpannerEngineSpec

    expr = SpannerEngineSpec.get_timestamp_expr(
        column("event_time", DateTime()), None, None
    )

    assert str(expr.compile()) == "event_time"


@pytest.mark.parametrize(
    ("grain", "date_part"),
    [
        (TimeGrain.DAY, "DAY"),
        (TimeGrain.MONTH, "MONTH"),
        (TimeGrain.YEAR, "YEAR"),
        (TimeGrain.QUARTER, "QUARTER"),
        (TimeGrain.WEEK, "WEEK"),
        (TimeGrain.WEEK_STARTING_SUNDAY, "WEEK(SUNDAY)"),
        (TimeGrain.WEEK_STARTING_MONDAY, "WEEK(MONDAY)"),
        (TimeGrain.SECOND, "SECOND"),
        (TimeGrain.MINUTE, "MINUTE"),
        (TimeGrain.HOUR, "HOUR"),
    ],
)
def test_spanner_time_grain_sql_for_untyped_column(
    grain: TimeGrain, date_part: str
) -> None:
    """SQL Lab columns have no type, so cast them before truncating."""
    from superset.db_engine_specs.spanner import SpannerEngineSpec

    expr = SpannerEngineSpec.get_timestamp_expr(column("event_time"), None, grain)

    assert (
        str(expr.compile())
        == f"TIMESTAMP_TRUNC(CAST(event_time AS TIMESTAMP), {date_part}, 'UTC')"
    )


def test_spanner_without_time_grain_does_not_cast_untyped_column() -> None:
    from superset.db_engine_specs.spanner import SpannerEngineSpec

    expr = SpannerEngineSpec.get_timestamp_expr(column("event_time"), None, None)

    assert str(expr.compile()) == "event_time"
