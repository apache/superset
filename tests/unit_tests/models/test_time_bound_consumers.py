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
"""Offset-aware time bounds through their real downstream consumers."""

import sqlite3
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pandas as pd
import pytest
from cachelib import SimpleCache
from flask import Flask

from superset.common.chart_data import ChartDataResultType
from superset.common.query_context_factory import QueryContextFactory
from superset.common.query_object import QueryObject
from superset.common.query_object_factory import QueryObjectFactory
from superset.common.utils.time_range_utils import get_since_until_from_query_object
from superset.connectors.sqla.models import SqlaTable, TableColumn
from superset.constants import CacheRegion
from superset.jinja_context import ExtraCache
from superset.mcp_service.dashboard_scope import (
    _rewrite_dataset_request,
    DashboardConstraints,
    intersect_time_ranges,
)
from superset.models.core import Database
from superset.models.helpers import QueryResult
from superset.models.sql_lab import Query
from superset.superset_typing import QueryObjectDict
from superset.utils.core import (
    DateColumn,
    DTTM_ALIAS,
    get_x_axis_label,
    normalize_dttm_col,
)
from superset.utils.date_parser import (
    get_past_or_future,
    get_since_until,
)
from tests.unit_tests.conftest import with_feature_flags

QUARTER_RANGE = "2024-04-01T00:00:00+08:00 : DATETIME('2024-07-01T00:00:00+08:00')"


def _dataset(
    extra: str | None = None,
    offset: int = 0,
    column_type: str = "TIMESTAMP",
    uri: str = "sqlite://",
) -> tuple[SqlaTable, TableColumn]:
    """Build a real datasource with temporal metadata without connecting to a DB."""
    col = TableColumn(column_name="ts", type=column_type, is_dttm=True)
    table = SqlaTable(
        table_name="events",
        columns=[col],
        main_dttm_col="ts",
        database=Database(database_name="test", sqlalchemy_uri=uri),
        extra=extra,
        offset=offset,
    )
    return table, col


@pytest.mark.parametrize("phrase", ["1 year ago", "1 month ago", "1 quarter ago"])
def test_review_comparison_shift_keeps_offset(app: Flask, phrase: str) -> None:
    """Comparison bounds keep their input offset through the real shift and SQL."""
    table, col = _dataset('{"timezone": "Europe/Berlin"}')
    start, end = get_since_until(QUARTER_RANGE)
    assert start is not None
    assert end is not None
    shifted_start = get_past_or_future(phrase, start)
    shifted_end = get_past_or_future(phrase, end)
    assert shifted_start.utcoffset() == timedelta(hours=8)
    assert shifted_end.utcoffset() == timedelta(hours=8)
    with app.app_context():
        sql = str(table.get_time_filter(col, shifted_start, shifted_end))
    assert shifted_start.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S") in sql


@pytest.mark.parametrize("uri", ["sqlite://", "postgresql://"])
def test_review_date_columns_preserve_calendar_dates(app: Flask, uri: str) -> None:
    """DATE literals retain the input calendar date rather than the prior UTC date."""
    table, col = _dataset(column_type="DATE", uri=uri)
    start, end = get_since_until(
        "2024-05-01T00:00:00+08:00 : 2024-06-01T00:00:00+08:00"
    )
    with app.app_context():
        adjusted = table.adjust_time_bounds(start, end, col)
        sql = str(table.get_time_filter(col, start, end))
    assert adjusted == (datetime(2024, 5, 1), datetime(2024, 6, 1))
    assert "2024-05-01" in sql
    assert "2024-06-01" in sql
    assert "2024-04-30" not in sql


@pytest.mark.parametrize(
    "start,end,expected",
    [
        # A bound with a time of day rounds outward to whole days, so every
        # day the range touches is included.
        (
            datetime.fromisoformat("2024-06-14T12:00:00"),
            datetime.fromisoformat("2024-06-15T12:00:00"),
            (datetime(2024, 6, 14), datetime(2024, 6, 16)),
        ),
        # Midnight bounds are already whole days and stay put.
        (
            datetime(2024, 6, 14),
            datetime(2024, 6, 15),
            (datetime(2024, 6, 14), datetime(2024, 6, 15)),
        ),
        # Even a microsecond past midnight at the end bound includes that day.
        (
            datetime(2024, 6, 14, 0, 0, 0, 1),
            datetime(2024, 6, 15, 0, 0, 0, 1),
            (datetime(2024, 6, 14), datetime(2024, 6, 16)),
        ),
        # Offset-aware bounds keep their calendar dates, then round outward.
        (
            datetime.fromisoformat("2024-06-14T12:00:00+08:00"),
            datetime.fromisoformat("2024-06-15T12:00:00+08:00"),
            (datetime(2024, 6, 14), datetime(2024, 6, 16)),
        ),
        # An early-morning offset bound is still its own calendar day, even
        # though the instant falls on the previous UTC day.
        (
            datetime.fromisoformat("2024-06-14T02:00:00+08:00"),
            datetime.fromisoformat("2024-06-15T02:00:00+08:00"),
            (datetime(2024, 6, 14), datetime(2024, 6, 16)),
        ),
    ],
)
def test_date_column_bounds_round_outward_to_whole_days(
    app: Flask,
    start: datetime,
    end: datetime,
    expected: tuple[datetime, datetime],
) -> None:
    """DATE bounds keep every touched day instead of truncating to midnight."""
    table, col = _dataset(column_type="DATE", uri="postgresql://")
    with app.app_context():
        sql = str(table.get_time_filter(col, start, end))
    assert f"TO_DATE('{expected[0]:%Y-%m-%d}', 'YYYY-MM-DD')" in sql
    assert f"TO_DATE('{expected[1]:%Y-%m-%d}', 'YYYY-MM-DD')" in sql
    assert "TO_TIMESTAMP" not in sql


def test_timestamp_column_bounds_keep_time_of_day(app: Flask) -> None:
    """Rounding applies to DATE columns only, never to timestamp columns."""
    table, col = _dataset(column_type="TIMESTAMP", uri="postgresql://")
    start = datetime.fromisoformat("2024-06-14T12:00:00")
    end = datetime.fromisoformat("2024-06-15T12:00:00")
    with app.app_context():
        sql = str(table.get_time_filter(col, start, end))
    assert "2024-06-14 12:00:00" in sql
    assert "2024-06-15 12:00:00" in sql


def test_jinja_date_filter_bounds_round_outward_and_stay_date_typed(
    app: Flask,
) -> None:
    """The Jinja macro rounds DATE bounds outward and keeps TO_DATE literals."""
    table, _ = _dataset(column_type="DATE", uri="postgresql://")
    time_range = "2024-06-14T12:00:00 : 2024-06-15T12:00:00"
    with app.test_request_context(json={"queries": [{"time_range": time_range}]}):
        macro = ExtraCache(database=table.database, table=table).get_time_filter(
            "ts", target_type="DATE"
        )
    assert macro.from_expr == "TO_DATE('2024-06-14', 'YYYY-MM-DD')"
    assert macro.to_expr == "TO_DATE('2024-06-16', 'YYYY-MM-DD')"


@pytest.mark.parametrize("uri", ["sqlite://", "d1://account:token@db"])
def test_partition_mirror_bounds_round_outward_on_sqlite_date(
    app: Flask, uri: str
) -> None:
    """The mirror rounds DATE bounds even where the literal keeps the time.

    SQLite and D1 render an intraday DATE bound with its time of day, so
    probing the literal alone reads day resolution as second resolution.
    The chart predicate rounds outward first, and the mirror must probe
    the same whole days or it drops the start bound's day.
    """
    table, col = _dataset(column_type="DATE", uri=uri)
    with app.app_context():
        rounded = table._round_bounds_outward(  # pylint: disable=protected-access
            datetime(2026, 9, 20, 12), datetime(2026, 9, 22, 12), col
        )
    assert rounded == (datetime(2026, 9, 20), datetime(2026, 9, 23))


def test_partition_mirror_bounds_round_outward_on_date_only_string(
    app: Flask,
) -> None:
    """The mirror rounds a date-only string column's bounds to whole days.

    The adjusted bounds it receives can sit mid-day even for a midnight
    range the dataset timezone shifted, and the mirror rounds both: it
    stays at least as wide as the predicate, which rounds only bounds
    that carried a time of day before adjustment.
    """
    table, col = _dataset(column_type="VARCHAR", uri="postgresql://")
    col.python_date_format = "%Y-%m-%d"
    with app.app_context():
        rounded = table._round_bounds_outward(  # pylint: disable=protected-access
            datetime(2024, 5, 1, 7), datetime(2024, 6, 1, 7), col
        )
    assert rounded == (datetime(2024, 5, 1), datetime(2024, 6, 2))


@pytest.mark.parametrize("fmt", ["%Y-%m-%d", "%Y%m%d", "%F"])
def test_date_only_string_column_bounds_round_outward(app: Flask, fmt: str) -> None:
    """A string column stored as whole days rounds like a DATE column."""
    table, col = _dataset(column_type="VARCHAR", uri="postgresql://")
    col.python_date_format = fmt
    with app.app_context():
        sql = str(
            table.get_time_filter(
                col, datetime(2024, 6, 14, 12), datetime(2024, 6, 15, 12)
            )
        )
    assert f"'{datetime(2024, 6, 14).strftime(fmt)}'" in sql
    assert f"'{datetime(2024, 6, 16).strftime(fmt)}'" in sql


@pytest.mark.parametrize(
    "fmt,start,end,expected_start,expected_end",
    [
        # Only day-resolution formats round outward; a month-only or
        # year-only column keeps comparing at its own resolution, so an
        # end bound inside the final month or year is not widened past it.
        ("%Y-%m", datetime(2024, 1, 1), datetime(2024, 1, 31), "2024-01", "2024-01"),
        ("%Y-%m", datetime(2024, 1, 1), datetime(2024, 2, 1), "2024-01", "2024-02"),
        ("%Y", datetime(2024, 1, 1), datetime(2024, 12, 31), "2024", "2024"),
        ("%Y", datetime(2024, 1, 1), datetime(2025, 1, 1), "2024", "2025"),
        # Bounds carrying a time of day keep the old rendering too: an end
        # bound inside December does not widen into the next month or year.
        # The last day of the period renders the same as the day before it,
        # exactly as it did before whole-day rounding.
        (
            "%Y-%m",
            datetime(2024, 12, 1, 12),
            datetime(2024, 12, 30, 13, 30),
            "2024-12",
            "2024-12",
        ),
        (
            "%Y-%m",
            datetime(2024, 12, 1, 12),
            datetime(2024, 12, 31, 13, 30),
            "2024-12",
            "2024-12",
        ),
        (
            "%Y",
            datetime(2024, 1, 1, 12),
            datetime(2024, 12, 30, 13, 30),
            "2024",
            "2024",
        ),
        (
            "%Y",
            datetime(2024, 1, 1, 12),
            datetime(2024, 12, 31, 13, 30),
            "2024",
            "2024",
        ),
        # A week-only format is coarser than a day too: rounding the Sunday
        # end bound up to Monday would widen it into the next ISO week.
        (
            "%G-W%V",
            datetime(2024, 12, 1, 12),
            datetime(2024, 12, 29, 13, 30),
            "2024-W48",
            "2024-W52",
        ),
    ],
)
def test_coarse_date_only_string_column_bounds_are_not_widened(
    app: Flask,
    fmt: str,
    start: datetime,
    end: datetime,
    expected_start: str,
    expected_end: str,
) -> None:
    """Month-only and year-only columns are left as they compared before."""
    table, col = _dataset(column_type="VARCHAR", uri="postgresql://")
    col.python_date_format = fmt
    with app.app_context():
        sql = str(table.get_time_filter(col, start, end))
    assert f">= '{expected_start}'" in sql
    assert f"< '{expected_end}'" in sql


@pytest.mark.parametrize("end_day", [30, 31])
def test_month_year_string_column_bounds_keep_master_rendering(
    app: Flask, end_day: int
) -> None:
    """A ``%m/%Y`` column compares at month resolution, as before rounding.

    The parsed column and both bounds sit at the start of December whether
    the end bound falls on the 30th or the 31st; rounding the 31st up to
    1 January would widen the range into the next month and year.
    """
    table, col = _dataset(column_type="VARCHAR", uri="postgresql://")
    col.python_date_format = "%m/%Y"
    with app.app_context():
        sql = str(
            table.get_time_filter(
                col, datetime(2024, 12, 1, 12), datetime(2024, 12, end_day, 13, 30)
            )
        )
    assert ">= CAST('2024-12-01 00:00:00.000000' AS TIMESTAMP)" in sql
    assert "< CAST('2024-12-01 00:00:00.000000' AS TIMESTAMP)" in sql
    assert "2025" not in sql


@pytest.mark.parametrize("fmt", ["%Y-%m-%d", "%F"])
def test_day_resolution_string_column_bounds_round_at_year_end(
    app: Flask, fmt: str
) -> None:
    """Day-resolution formats, ``%F`` included, still round outward.

    An intraday end bound on 31 December widens to 1 January so the whole
    last day is included; a midnight end bound is already a whole day and
    stays put.
    """
    table, col = _dataset(column_type="VARCHAR", uri="postgresql://")
    col.python_date_format = fmt
    with app.app_context():
        intraday_sql = str(
            table.get_time_filter(
                col, datetime(2024, 12, 1, 12), datetime(2024, 12, 31, 13, 30)
            )
        )
        midnight_sql = str(
            table.get_time_filter(col, datetime(2024, 12, 1), datetime(2024, 12, 31))
        )
    assert ">= '2024-12-01'" in intraday_sql
    assert "< '2025-01-01'" in intraday_sql
    assert ">= '2024-12-01'" in midnight_sql
    assert "< '2024-12-31'" in midnight_sql


def test_date_column_with_coarse_format_still_rounds_outward(app: Flask) -> None:
    """A native DATE column rounds whatever its python_date_format says."""
    table, col = _dataset(column_type="DATE", uri="postgresql://")
    col.python_date_format = "%Y-%m"
    with app.app_context():
        sql = str(
            table.get_time_filter(
                col, datetime(2024, 12, 1, 12), datetime(2024, 12, 31, 13, 30)
            )
        )
    assert "TO_DATE('2024-12-01', 'YYYY-MM-DD')" in sql
    assert "TO_DATE('2025-01-01', 'YYYY-MM-DD')" in sql


def test_date_column_time_grain_bounds_round_outward(app: Flask) -> None:
    """Graining a DATE column does not change its whole-day bounds."""
    table, col = _dataset(column_type="DATE", uri="postgresql://")
    with app.app_context():
        sql = str(
            table.get_time_filter(
                col,
                datetime(2024, 6, 14, 12),
                datetime(2024, 6, 15, 12),
                time_grain="P1D",
            )
        )
    assert "TO_DATE('2024-06-14', 'YYYY-MM-DD')" in sql
    assert "TO_DATE('2024-06-16', 'YYYY-MM-DD')" in sql


def test_date_time_comparison_periods_can_share_boundary_day(
    app: Flask,
) -> None:
    """Adjacent comparison periods keep every touched day, boundary included.

    Pinning the overlap: the main period touches 14-15 June and the
    preceding period touches 13-14 June, so 14 June belongs to both.
    Whole-day rounding cannot split that day between them.
    """
    table, col = _dataset(column_type="DATE", uri="postgresql://")
    start, end = datetime(2024, 6, 14, 12), datetime(2024, 6, 15, 12)
    with app.app_context():
        main_sql = str(table.get_time_filter(col, start, end))
        previous_sql = str(
            table.get_time_filter(
                col, start - timedelta(days=1), end - timedelta(days=1)
            )
        )
    assert "TO_DATE('2024-06-14', 'YYYY-MM-DD')" in main_sql
    assert "TO_DATE('2024-06-16', 'YYYY-MM-DD')" in main_sql
    assert "TO_DATE('2024-06-13', 'YYYY-MM-DD')" in previous_sql
    assert "TO_DATE('2024-06-15', 'YYYY-MM-DD')" in previous_sql


def test_jinja_database_only_date_filter_bounds_round_outward(
    app: Flask,
) -> None:
    """Without a table, the macro's target type alone rounds DATE bounds."""
    database = Database(database_name="test", sqlalchemy_uri="postgresql://")
    time_range = "2024-06-14T12:00:00 : 2024-06-15T12:00:00"
    with app.test_request_context(json={"queries": [{"time_range": time_range}]}):
        macro = ExtraCache(database=database).get_time_filter(target_type="DATE")
    assert macro.from_expr == "TO_DATE('2024-06-14', 'YYYY-MM-DD')"
    assert macro.to_expr == "TO_DATE('2024-06-16', 'YYYY-MM-DD')"


def test_jinja_midnight_date_filter_bounds_are_unchanged(app: Flask) -> None:
    """Midnight macro bounds stay put; only a time of day rounds outward."""
    database = Database(database_name="test", sqlalchemy_uri="postgresql://")
    time_range = "2024-06-14T00:00:00 : 2024-06-15T00:00:00"
    with app.test_request_context(json={"queries": [{"time_range": time_range}]}):
        macro = ExtraCache(database=database).get_time_filter(target_type="DATE")
    assert macro.from_expr == "TO_DATE('2024-06-14', 'YYYY-MM-DD')"
    assert macro.to_expr == "TO_DATE('2024-06-15', 'YYYY-MM-DD')"


def test_jinja_strftime_bounds_are_not_rounded(app: Flask) -> None:
    """A custom strftime rendering shows the bounds exactly as given."""
    table, _ = _dataset(column_type="DATE", uri="postgresql://")
    time_range = "2024-06-14T12:00:00 : 2024-06-15T12:00:00"
    with app.test_request_context(json={"queries": [{"time_range": time_range}]}):
        macro = ExtraCache(database=table.database, table=table).get_time_filter(
            "ts", strftime="%Y-%m-%d"
        )
    assert macro.from_expr == "2024-06-14"
    assert macro.to_expr == "2024-06-15"


def test_date_bound_on_last_representable_day_does_not_overflow() -> None:
    """Rounding up past 9999-12-31 is impossible, so the bound stands."""
    from superset.utils.dates import round_date_bound

    end = datetime(9999, 12, 31, 12)
    assert round_date_bound(end, is_end=True) == end
    assert round_date_bound(end, is_end=False) == datetime(9999, 12, 31)
    assert round_date_bound(datetime(9999, 12, 31), is_end=True) == datetime(
        9999, 12, 31
    )


@pytest.mark.parametrize("extra", [None, '{"timezone": "Invalid/Zone"}'])
def test_review_hour_offset_applies_only_to_naive_bounds(
    app: Flask, extra: str | None
) -> None:
    """An aware start is converted once; the naive end uses the dataset Hour Offset."""
    table, col = _dataset(extra, offset=8)
    start, end = get_since_until("2024-04-01T00:00:00+08:00 : 2024-07-01")
    with app.app_context():
        assert table.adjust_time_bounds(start, end, col) == (
            datetime(2024, 3, 31, 16),
            datetime(2024, 6, 30, 16),
        )


@pytest.mark.parametrize("extra", [None, '{"timezone": "Europe/Berlin"}'])
def test_review_jinja_filter_matches_chart_and_sqlite_rows(
    app: Flask, extra: str | None
) -> None:
    """The Jinja macro and chart clause select the same actual SQLite rows."""
    table, col = _dataset(extra, offset=8)
    start, end = get_since_until(QUARTER_RANGE)
    with app.test_request_context(json={"queries": [{"time_range": QUARTER_RANGE}]}):
        macro = ExtraCache(database=table.database, table=table).get_time_filter(
            "ts", target_type="TIMESTAMP"
        )
        chart = table.get_time_filter(col, start, end)
    with sqlite3.connect(":memory:") as connection:
        connection.execute("CREATE TABLE events (ts TEXT)")
        connection.executemany(
            "INSERT INTO events VALUES (?)",
            [
                ("2024-03-31 15:59:59",),
                ("2024-03-31 20:00:00",),
                ("2024-06-30 16:00:00",),
            ],
        )
        macro_rows = connection.execute(
            f"SELECT ts FROM events WHERE ts >= {macro.from_expr} "  # noqa: S608
            f"AND ts < {macro.to_expr}"
        ).fetchall()
        chart_rows = connection.execute(
            f"SELECT ts FROM events WHERE {chart}"  # noqa: S608
        ).fetchall()
    assert macro_rows == chart_rows == [("2024-03-31 20:00:00",)]


@pytest.mark.parametrize("index_tz", [None, "UTC", "Europe/Berlin"])
def test_review_fill_time_range_matches_queried_instants(index_tz: str | None) -> None:
    """Hourly fill covers the UTC query period, including its exclusive end."""
    start, end = get_since_until(QUARTER_RANGE)
    query = QueryObject(
        row_limit=1,
        from_dttm=start,
        to_dttm=end,
        post_processing=[
            {
                "operation": "resample",
                "options": {
                    "rule": "1h",
                    "method": "asfreq",
                    "fill_value": 0,
                    "fill_time_range": True,
                },
            }
        ],
    )
    frame = pd.DataFrame(
        {"value": [1.0]}, index=pd.DatetimeIndex(["2024-05-01"], tz=index_tz)
    )
    result = query.exec_post_processing(frame)
    index = result.index if index_tz is None else result.index.tz_convert(None)
    assert index[0] == pd.Timestamp("2024-03-31 16:00:00")
    assert index[-1] == pd.Timestamp("2024-06-30 15:00:00")
    assert len(index) == 2184


@pytest.mark.parametrize(
    "extra,offset,display_start,display_end",
    [
        ('{"timezone": "Europe/Berlin"}', 0, "2024-03-31 18:00", "2024-06-30 17:00"),
        (None, 8, "2024-04-01 00:00", "2024-06-30 23:00"),
    ],
)
def test_review_fill_time_range_uses_normalized_display_frame(
    extra: str | None, offset: int, display_start: str, display_end: str
) -> None:
    """Padding uses the same display frame as the datasource-normalized data."""
    table, _ = _dataset(extra, offset)
    start, end = get_since_until(QUARTER_RANGE)
    query = QueryObject(
        datasource=table,
        row_limit=1,
        from_dttm=start,
        to_dttm=end,
        post_processing=[
            {
                "operation": "resample",
                "options": {
                    "rule": "1h",
                    "method": "asfreq",
                    "fill_value": 0,
                    "fill_time_range": True,
                },
            }
        ],
    )
    frame = pd.DataFrame({"ts": pd.to_datetime(["2024-05-01"]), "value": [1.0]})
    normalize_dttm_col(
        frame,
        (
            DateColumn(
                col_label="ts", offset=offset, timezone=table.get_dataset_timezone()
            ),
        ),
    )
    result = query.exec_post_processing(frame.set_index("ts"))
    assert result.index[0] == pd.Timestamp(display_start)
    assert result.index[-1] == pd.Timestamp(display_end)


def test_review_mcp_mixed_result_survives_reparse() -> None:
    """A valid instant range stays valid when the selected endpoints are mixed."""
    table, col = _dataset()
    result = intersect_time_ranges(
        "2024-04-01T00:00:00+08:00 : 2024-04-02T00:00:00+08:00",
        "2024-03-31T20:00:00 : 2024-04-03",
    )
    assert table.adjust_time_bounds(*get_since_until(result), col) == (
        datetime(2024, 3, 31, 20),
        datetime(2024, 4, 1, 16),
    )


@pytest.mark.parametrize("axis", ["granularity", "x_axis", "x_axis_alias"])
@pytest.mark.parametrize("column_type", ["DATE", "VARCHAR"])
def test_review_fill_time_range_retains_date_column_calendar(
    app: Flask, axis: str, column_type: str
) -> None:
    """DATE padding retains the same calendar boundaries as the SQL filter."""
    table, col = _dataset(
        column_type=column_type,
        uri="postgresql://" if column_type == "VARCHAR" else "sqlite://",
    )
    if column_type == "VARCHAR":
        col.python_date_format = "%Y-%m-%d"
    start, end = get_since_until(
        "2024-05-01T00:00:00+08:00 : 2024-06-01T00:00:00+08:00"
    )
    with app.app_context():
        sql = str(table.get_time_filter(col, start, end))
    assert "2024-05-01" in sql
    assert "2024-06-01" in sql
    assert "2024-04-30" not in sql
    query = QueryObject(
        datasource=table,
        granularity="ts" if axis == "granularity" else None,
        columns=(
            [
                {
                    "label": "Day" if axis == "x_axis_alias" else "ts",
                    "sqlExpression": "ts",
                    "columnType": "BASE_AXIS",
                }
            ]
            if axis != "granularity"
            else []
        ),
        row_limit=1,
        from_dttm=start,
        to_dttm=end,
        post_processing=[
            {
                "operation": "resample",
                "options": {
                    "rule": "1h",
                    "method": "asfreq",
                    "fill_value": 0,
                    "fill_time_range": True,
                },
            }
        ],
    )
    frame = pd.DataFrame({"value": [1.0]}, index=pd.to_datetime(["2024-05-15"]))
    result = query.exec_post_processing(frame)
    assert result.index[0] == pd.Timestamp("2024-05-01")
    assert result.index[-1] == pd.Timestamp("2024-05-31 23:00:00")


def test_review_mcp_intersection_cannot_widen_offset_scope() -> None:
    """03:00 UTC cannot replace a dashboard scope beginning at 05:00 UTC."""
    result = intersect_time_ranges(
        "2024-04-01T00:00:00-05:00 : 2024-07-01",
        "2024-04-01T03:00:00 : 2024-06-01",
    )
    table, col = _dataset()
    bounds = get_since_until(result)
    assert table.adjust_time_bounds(*bounds, col)[0] == datetime(2024, 4, 1, 5)


@pytest.mark.parametrize(
    "extra,offset,expected_start",
    [
        (None, 8, datetime(2024, 4, 1, 5)),
        ('{"timezone": "Europe/Berlin"}', 0, datetime(2024, 4, 1, 5)),
        ('{"timezone": "America/Los_Angeles"}', 0, datetime(2024, 4, 1, 10)),
    ],
)
def test_review_mcp_rewrite_uses_dataset_bound_semantics(
    extra: str | None, offset: int, expected_start: datetime
) -> None:
    """The dataset request rewrite intersects using the same adjustments as SQL."""
    table, col = _dataset(extra, offset)
    scope_range = "2024-04-01T00:00:00-05:00 : 2024-07-01"
    rewritten = _rewrite_dataset_request(
        {"time_range": "2024-04-01T03:00:00 : 2024-06-01", "time_column": "ts"},
        DashboardConstraints((), scope_range, "ts"),
        table,
        lambda value: value,
    )
    result_start, result_end = get_since_until(rewritten["time_range"])
    assert table.adjust_time_bounds(result_start, result_end, col)[0] == expected_start


@pytest.mark.parametrize(
    "extra,offset", [('{"timezone": "Asia/Shanghai"}', 0), (None, 8)]
)
@pytest.mark.parametrize("aware_start", [False, True])
def test_review_jinja_preserves_naive_wall_clock_bounds(
    app: Flask, extra: str | None, offset: int, aware_start: bool
) -> None:
    """The macro adjusts explicit instants without changing its naive contract."""
    table, _ = _dataset(extra, offset)
    start = "2024-05-01T00:00:00+08:00" if aware_start else "2024-05-01"
    time_range = f"{start} : 2024-06-01"
    with app.test_request_context(json={"queries": [{"time_range": time_range}]}):
        macro = ExtraCache(database=table.database, table=table).get_time_filter(
            "ts", strftime="%Y-%m-%d"
        )
    assert macro.from_expr == ("2024-04-30" if aware_start else "2024-05-01")
    assert macro.to_expr == "2024-06-01"


@pytest.mark.parametrize("from_db_extra", [False, True])
@pytest.mark.parametrize("fmt", ["%Y-%m-%d", "%Y%m%d", "%Y-%m-%d %H:%M:%S"])
def test_review_string_date_bounds_match_literal_format(
    app: Flask, from_db_extra: bool, fmt: str
) -> None:
    """Calendar strings retain dates; timestamp strings still identify instants."""
    table, col = _dataset(column_type="VARCHAR", uri="postgresql://")
    if from_db_extra:
        table.database.extra = (
            '{"python_date_format_by_column_name": {"ts": "' + fmt + '"}}'
        )
    else:
        col.python_date_format = fmt
    start, end = get_since_until(QUARTER_RANGE)
    expected_start = datetime(2024, 3, 31, 16) if "%H" in fmt else datetime(2024, 4, 1)
    expected_end = datetime(2024, 6, 30, 16) if "%H" in fmt else datetime(2024, 7, 1)
    with app.app_context():
        sql = str(table.get_time_filter(col, start, end))
    assert f"'{expected_start.strftime(fmt)}'" in sql
    assert f"'{expected_end.strftime(fmt)}'" in sql


def test_review_native_timestamp_precedes_date_string_format(app: Flask) -> None:
    """A format hint must not turn a native timestamp literal into a calendar date."""
    table, col = _dataset(column_type="TIMESTAMP", uri="postgresql://")
    col.python_date_format = "%Y-%m-%d"
    with app.app_context():
        sql = str(table.get_time_filter(col, *get_since_until(QUARTER_RANGE)))
    assert "2024-03-31 16:00:00" in sql
    assert "2024-06-30 16:00:00" in sql


@pytest.mark.parametrize("from_db_extra", [False, True])
@pytest.mark.parametrize(
    "timezone_setting,offset,expected_start,expected_end",
    [
        # East of UTC the midnight bounds shift to the previous afternoon
        # in the stored frame and render as that day, as before rounding.
        ("Asia/Shanghai", 0, "2024-04-30", "2024-05-31"),
        (None, 8, "2024-05-01", "2024-06-01"),
        # West of UTC they shift into the same day; rounding the shifted
        # end bound would widen the range by a day, so it must not round.
        ("America/Los_Angeles", 0, "2024-05-01", "2024-06-01"),
        (None, -8, "2024-05-01", "2024-06-01"),
        (None, 32, "2024-04-30", "2024-05-31"),
    ],
)
def test_review_naive_date_strings_keep_dataset_timezone(
    app: Flask,
    from_db_extra: bool,
    timezone_setting: str | None,
    offset: int,
    expected_start: str,
    expected_end: str,
) -> None:
    """Naive date strings use the same dataset adjustments as naive timestamps.

    A midnight range renders exactly as it did before whole-day rounding,
    on both sides of UTC: only a bound that carried a time of day before
    the dataset shift rounds outward.

    A whole-day ``Hours`` offset shifts the bounds by whole days, so it too
    renders as it did before rounding.
    """
    extra = '{"timezone": "' + timezone_setting + '"}' if timezone_setting else None
    table, col = _dataset(
        extra, offset=offset, column_type="VARCHAR", uri="postgresql://"
    )
    if from_db_extra:
        table.database.extra = (
            '{"python_date_format_by_column_name": {"ts": "%Y-%m-%d"}}'
        )
    else:
        col.python_date_format = "%Y-%m-%d"
    with app.app_context():
        sql = str(
            table.get_time_filter(col, datetime(2024, 5, 1), datetime(2024, 6, 1))
        )
    assert f"'{expected_start}'" in sql
    assert f"'{expected_end}'" in sql


@pytest.mark.parametrize(
    "timezone_setting,offset",
    [("Asia/Shanghai", 0), ("America/Los_Angeles", 0), (None, 8), (None, -8)],
)
@pytest.mark.parametrize(
    "start,end,expected_start,expected_end",
    [
        # Both bounds carry a time of day, so both round outward after
        # the dataset shift, on either side of UTC.
        (
            datetime(2024, 6, 14, 12),
            datetime(2024, 6, 15, 12),
            "2024-06-14",
            "2024-06-16",
        ),
        # The gate is per bound: a midnight bound renders as the shifted
        # day it rendered as before rounding, while its intraday partner
        # still rounds outward.
        (
            datetime(2024, 6, 14),
            datetime(2024, 6, 15, 12),
            None,  # shifted midnight start: 13th east of UTC, 14th west
            "2024-06-16",
        ),
        (
            datetime(2024, 6, 14, 12),
            datetime(2024, 6, 15),
            "2024-06-14",
            None,  # shifted midnight end: 14th east of UTC, 15th west
        ),
    ],
)
def test_date_only_string_intraday_bounds_round_after_dataset_shift(
    app: Flask,
    timezone_setting: str | None,
    offset: int,
    start: datetime,
    end: datetime,
    expected_start: str | None,
    expected_end: str | None,
) -> None:
    """Intraday date-string bounds round outward; midnight ones do not."""
    extra = '{"timezone": "' + timezone_setting + '"}' if timezone_setting else None
    table, col = _dataset(
        extra, offset=offset, column_type="VARCHAR", uri="postgresql://"
    )
    col.python_date_format = "%Y-%m-%d"
    # Only a dataset timezone east of UTC moves a midnight bound to the
    # previous day. A sub-day Hours offset cannot be represented by a
    # date-only text column, so it is truncated to whole days (here, to
    # zero) and the midnight bound renders on its own day, exactly as it
    # did before rounding.
    east = timezone_setting == "Asia/Shanghai"
    if expected_start is None:
        expected_start = "2024-06-13" if east else "2024-06-14"
    if expected_end is None:
        expected_end = "2024-06-14" if east else "2024-06-15"
    with app.app_context():
        sql = str(table.get_time_filter(col, start, end))
        assert f"ts >= '{expected_start}' AND ts < '{expected_end}'" in sql


@pytest.mark.parametrize(
    "time_range,expected_start,expected_end,expected_count",
    [
        (QUARTER_RANGE, "2024-03-31 16:00Z", "2024-06-30 15:00Z", 2184),
        (
            "2024-03-31T00:00:00+00:00 : 2024-04-02T00:00:00+00:00",
            "2024-03-31 00:00Z",
            "2024-04-01 23:00Z",
            48,
        ),
    ],
)
@pytest.mark.parametrize("index_tz", ["UTC", "America/New_York", "Europe/Berlin"])
@pytest.mark.parametrize("offset", [8, -5])
def test_review_fill_aware_index_includes_display_hour_offset(
    index_tz: str,
    offset: int,
    time_range: str,
    expected_start: str,
    expected_end: str,
    expected_count: int,
) -> None:
    """Aware-index padding shifts along with normalize_dttm_col's display data."""
    table, _ = _dataset(offset=offset, column_type="TIMESTAMPTZ", uri="postgresql://")
    start, end = get_since_until(time_range)
    query = QueryObject(
        datasource=table,
        granularity="ts",
        row_limit=1,
        from_dttm=start,
        to_dttm=end,
        post_processing=[
            {
                "operation": "resample",
                "options": {
                    "rule": "1h",
                    "method": "asfreq",
                    "fill_value": 0,
                    "fill_time_range": True,
                },
            }
        ],
    )
    frame = pd.DataFrame(
        {"ts": pd.DatetimeIndex(["2024-04-01"], tz=index_tz), "value": [1.0]}
    )
    normalize_dttm_col(frame, (DateColumn(col_label="ts", offset=offset),))
    result = query.exec_post_processing(frame.set_index("ts"))
    utc_index = result.index.tz_convert("UTC")
    assert utc_index[0] == pd.Timestamp(expected_start) + pd.Timedelta(hours=offset)
    assert utc_index[-1] == pd.Timestamp(expected_end) + pd.Timedelta(hours=offset)
    assert len(result) == expected_count
    assert result.loc[frame.ts.iloc[0], "value"] == 1.0


@pytest.mark.parametrize(
    "extra,offset,column_type,time_range",
    [
        (None, 0, "TIMESTAMP", "2024-04-01T00:00:00+08:00 : 2024-07-01"),
        (
            '{"timezone": "Europe/Berlin"}',
            0,
            "TIMESTAMP",
            "2024-04-01T00:00:00+08:00 : 2024-07-01",
        ),
        (
            '{"timezone": "Europe/Berlin"}',
            0,
            "TIMESTAMP",
            "2024-01-01T00:00:00+08:00 : 2024-07-01",
        ),
        (
            '{"timezone": "Europe/Berlin"}',
            0,
            "TIMESTAMP",
            "2024-04-01 : 2024-07-01T00:00:00+08:00",
        ),
        (None, 8, "TIMESTAMP", "2024-04-01T00:00:00+08:00 : 2024-07-01"),
        (None, 0, "DATE", "2024-04-01T00:00:00+08:00 : 2024-07-01"),
    ],
)
@pytest.mark.parametrize("datetime_axis", [True, False])
def test_review_inherit_sql_periods_are_adjacent(
    app: Flask,
    extra: str | None,
    offset: int,
    column_type: str,
    time_range: str,
    datetime_axis: bool,
) -> None:
    """The actual comparison request selects a preceding, non-overlapping SQL window."""
    table, col = _dataset(extra, offset, column_type)
    start, end = get_since_until(time_range)
    query = QueryObject(
        datasource=table,
        granularity="ts",
        time_range=time_range,
        filters=[{"col": "ts", "op": "TEMPORAL_RANGE", "val": time_range}],
        row_limit=100,
        from_dttm=start,
        to_dttm=end,
        time_offsets=["inherit"],
        metrics=["value"],
    )
    frame = pd.DataFrame(
        {
            "__timestamp": pd.to_datetime(["2024-04-01"])
            if datetime_axis
            else ["category"],
            "value": [1],
        }
    )
    with app.app_context():
        main_start, main_end = table.adjust_time_bounds(start, end, col)
        main_sql = str(table.get_time_filter(col, start, end))
        with (
            patch(
                "superset.common.utils.query_cache_manager.QueryCacheManager.get",
                return_value=SimpleNamespace(is_loaded=False),
            ),
            patch.object(table, "join_offset_dfs", return_value=frame),
            patch.object(
                table,
                "query",
                return_value=QueryResult(
                    df=pd.DataFrame(), query="comparison", duration=timedelta()
                ),
            ) as run_query,
        ):
            table.processing_time_offsets(frame, query)
        request = run_query.call_args.args[0]
        previous_start, previous_end = table.adjust_time_bounds(
            request["from_dttm"], request["to_dttm"], col
        )
        previous_sql = str(
            table.get_time_filter(col, request["from_dttm"], request["to_dttm"])
        )
        filter_bounds = get_since_until(request["filter"][0]["val"])
        assert table.adjust_time_bounds(*filter_bounds, col) == (
            previous_start,
            previous_end,
        )
    assert previous_end == main_start
    assert main_start is not None
    assert main_end is not None
    assert previous_start is not None
    assert previous_end is not None
    assert main_end - main_start == previous_end - previous_start
    # Execute the generated predicates on both sides of the shared boundary.
    with sqlite3.connect(":memory:") as connection:
        connection.execute("CREATE TABLE events (ts TEXT)")
        connection.executemany(
            "INSERT INTO events VALUES (?)",
            [
                ((main_start - timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S"),),
                (main_start.strftime("%Y-%m-%d %H:%M:%S"),),
                ((main_start + timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S"),),
            ],
        )
        overlap = connection.execute(
            f"SELECT count(*) FROM events WHERE ({main_sql}) AND ({previous_sql})"  # noqa: S608
        ).fetchone()[0]
    assert overlap == 0
    assert query.from_dttm == start
    assert query.to_dttm == end


@pytest.mark.parametrize("offset", [0, 8])
def test_review_empty_dataset_timezone_uses_display_fallback(offset: int) -> None:
    """An empty timezone is unset, so range padding uses UTC/Hour Offset."""
    table, _ = _dataset('{"timezone": ""}', offset)
    start, end = get_since_until(QUARTER_RANGE)
    query = QueryObject(
        datasource=table,
        from_dttm=start,
        to_dttm=end,
        row_limit=1,
        post_processing=[
            {
                "operation": "resample",
                "options": {
                    "rule": "1h",
                    "method": "asfreq",
                    "fill_value": 0,
                    "fill_time_range": True,
                },
            }
        ],
    )
    frame = pd.DataFrame({"ts": pd.to_datetime(["2024-05-01"]), "value": [1]})
    normalize_dttm_col(frame, (DateColumn(col_label="ts", timezone="", offset=offset),))
    result = query.exec_post_processing(frame.set_index("ts"))
    assert result.index[0] == pd.Timestamp("2024-03-31 16:00") + pd.Timedelta(
        hours=offset
    )
    assert result.index[-1] == pd.Timestamp("2024-06-30 15:00") + pd.Timedelta(
        hours=offset
    )
    assert result.loc[frame.ts.iloc[0], "value"] == 1


@pytest.mark.parametrize("grain", ["P1D", "PT1H"])
@pytest.mark.parametrize(
    "source,extra",
    [
        ("table", None),
        ("table", '{"timezone": "Europe/Berlin"}'),
        ("sql_lab", None),
    ],
)
@pytest.mark.parametrize("season", ["quarter", "autumn"])
@pytest.mark.parametrize("full_range", [False, True])
@pytest.mark.parametrize("bound_offset", ["+08:00", "+05:30"])
def test_review_inherit_joins_actual_grouped_rows(
    app: Flask,
    grain: str,
    extra: str | None,
    source: str,
    season: str,
    full_range: bool,
    bound_offset: str,
) -> None:
    """Execute grained SQL and merge metrics with the real join implementation."""
    table, _ = _dataset(extra)
    if source == "sql_lab":
        datasource = Query(database=table.database, sql="SELECT ts FROM events")
        datasource.extra = {
            "columns": [{"column_name": "ts", "is_dttm": True, "type": "TIMESTAMP"}]
        }
        table = datasource
    time_range = (
        "2024-04-01T00:00:00+08:00 : 2024-07-01"
        if season == "quarter"
        else "2024-10-26T00:00:00+08:00 : 2024-11-01"
    )
    time_range = time_range.replace("+08:00", bound_offset)
    start, end = get_since_until(time_range)
    query = QueryObject(
        datasource=table,
        granularity="ts",
        time_range=time_range,
        from_dttm=start,
        to_dttm=end,
        time_offsets=["inherit"],
        time_compare_full_range=full_range,
        columns=["__timestamp"],
        is_timeseries=True,
        row_limit=10000,
        extras={"time_grain_sqla": grain},
        metrics=[
            {"expressionType": "SQL", "sqlExpression": "COUNT(*)", "label": "value"}
        ],
        order_desc=False,
    )
    with sqlite3.connect(":memory:") as connection, app.app_context():
        connection.execute("CREATE TABLE events (ts TEXT)")
        connection.executemany(
            "INSERT INTO events VALUES (?)",
            [
                (value.strftime("%Y-%m-%d %H:%M:%S"),)
                for value in pd.date_range("2023-12-01", "2024-11-02", freq="30min")
            ],
        )
        requests = []

        def execute(request: QueryObjectDict) -> QueryResult:
            sql = table.get_query_str(request)
            requests.append(request)
            return QueryResult(
                duration=timedelta(),
                df=pd.read_sql_query(sql, connection),
                query=sql,
                sql_shifted_temporal_labels=set(),
            )

        main = table.normalize_df(execute(query.to_dict()).df, query)
        unjoined_main = main.copy()
        with (
            patch(
                "superset.common.utils.query_cache_manager.QueryCacheManager.get",
                return_value=SimpleNamespace(is_loaded=False),
            ),
            patch.object(table, "query", side_effect=execute),
        ):
            result = table.processing_time_offsets(main, query)
        assert len(result["df"]) == len(main)
        assert result["df"]["value__inherit"].notna().all()
        if grain == "P1D" and extra is None and season == "quarter":
            assert len(result["df"]) == 92
        previous = requests[-1]
        main_start, _ = table.adjust_time_bounds(start, end, table.columns[0])
        _, previous_end = table.adjust_time_bounds(
            previous["from_dttm"], previous["to_dttm"], table.columns[0]
        )
        assert previous_end == main_start
        cached_frame = table.normalize_df(execute(previous).df, query).rename(
            columns={"value": "value__inherit"}
        )
        with (
            patch(
                "superset.common.utils.query_cache_manager.QueryCacheManager.get",
                return_value=SimpleNamespace(
                    is_loaded=True, df=cached_frame, query="cached comparison"
                ),
            ),
            patch.object(
                table,
                "query",
                side_effect=AssertionError("Cache hit must not execute a query"),
            ),
        ):
            cached_result = table.processing_time_offsets(unjoined_main.copy(), query)
        pd.testing.assert_frame_equal(result["df"], cached_result["df"])


def test_review_sql_lab_inherited_comparison_accepts_table_columns(app: Flask) -> None:
    """SQL Lab's TableColumn objects work when resolving default time metadata."""
    table, _ = _dataset()
    datasource = Query(database=table.database, sql="SELECT ts FROM events")
    datasource.extra = {
        "columns": [{"column_name": "ts", "is_dttm": True, "type": "TIMESTAMP"}]
    }
    start, end = get_since_until("2024-04-01T00:00:00+08:00 : 2024-07-01")
    assert start is not None
    assert end is not None
    with app.app_context():
        assert datasource.get_offset_custom_or_inherit("inherit", start, end)
        bounds = datasource._inherit_time_bounds(start, end)
    assert bounds == (
        datetime(2024, 3, 31, 16, tzinfo=timezone.utc),
        datetime(2024, 7, 1, tzinfo=timezone.utc),
    )


@with_feature_flags(CHART_PLUGINS_EXPERIMENTAL=True)
@pytest.mark.parametrize("extra", [None, '{"timezone": "Europe/Berlin"}'])
@pytest.mark.parametrize(
    "time_range",
    [
        "2024-04-01T00:00:00+08:00 : 2024-07-01",
        "2024-04-01 : 2024-07-01T00:00:00+08:00",
        "2024-04-01T12:00:00+08:00 : 2024-04-01T16:30:00+08:00",
    ],
)
def test_review_instant_inherited_factory_uses_sql_period(
    app: Flask, extra: str | None, time_range: str
) -> None:
    """The factory resolves INHERITED against the destination's SQL bounds."""
    table, col = _dataset(extra)
    factory = QueryObjectFactory(app.config, Mock())
    with app.app_context():
        main = factory.create(
            ChartDataResultType.FULL,
            datasource_model_instance=table,
            time_range=time_range,
            granularity="ts",
            row_limit=100,
        )
        previous = factory.create(
            ChartDataResultType.FULL,
            datasource_model_instance=table,
            time_range=time_range,
            granularity="ts",
            row_limit=100,
            extras={"instant_time_comparison_range": "r"},
        )
        main_start, main_end = table.adjust_time_bounds(
            main.from_dttm, main.to_dttm, col
        )
        previous_start, previous_end = table.adjust_time_bounds(
            previous.from_dttm, previous.to_dttm, col
        )
    assert previous_end == main_start
    assert main_start is not None
    assert main_end is not None
    assert previous_start is not None
    assert previous_end is not None
    assert previous_end - previous_start == main_end - main_start


@pytest.mark.parametrize("cached_without_buckets", [False])
@pytest.mark.parametrize("offsets", [None])
@pytest.mark.parametrize(
    "grain,zone,time_range,gap,holes,full_range",
    [
        (
            "PT6H",
            None,
            "2024-04-01T00:00:00+08:00 : 2024-07-01",
            pd.Timedelta(days=91, hours=6),
            [],
            False,
        ),
        (
            "P3M",
            None,
            "2024-04-01T00:00:00+08:00 : 2024-07-01",
            pd.DateOffset(months=3),
            [],
            False,
        ),
        (
            "P3M",
            None,
            "2024-01-01T00:00:00+08:00 : 2024-04-01T00:00:00+08:00",
            pd.DateOffset(months=3),
            [],
            False,
        ),
        (
            "P1M",
            None,
            "2024-04-01T00:00:00+08:00 : 2024-05-01T00:00:00+08:00",
            pd.DateOffset(months=1),
            [],
            False,
        ),
        (
            "PT0.5H",
            None,
            "2024-04-01T00:00:00+08:00 : 2024-04-02",
            pd.Timedelta(hours=32),
            [],
            False,
        ),
        (
            "P1W",
            None,
            "2024-04-02T00:00:00+00:00 : 2024-04-04",
            pd.Timedelta(0),
            [],
            False,
        ),
        (
            "P1D",
            "America/New_York",
            "2024-03-11T00:00:00-04:00 : 2024-03-18T00:00:00-04:00",
            pd.Timedelta(days=7),
            [],
            False,
        ),
        (
            "PT1H",
            "Europe/Berlin",
            "2024-10-26T00:00:00+08:00 : 2024-11-01",
            pd.Timedelta(days=6, hours=7),
            ["2024-10-27 00:00:00"],
            False,
        ),
        (
            "PT1H",
            "Europe/Berlin",
            "2024-10-26T00:00:00+08:00 : 2024-10-29",
            pd.Timedelta(days=3, hours=7),
            ["2024-10-26 10:00:00", "2024-10-26 11:00:00", "2024-10-27 00:00:00"],
            True,
        ),
    ],
)
def test_review_inherited_pairs_sql_buckets_exactly(
    app: Flask,
    grain: str,
    zone: str | None,
    time_range: str,
    gap: pd.Timedelta | pd.DateOffset,
    holes: list[str],
    full_range: bool,
    offsets: list[str] | None,
    cached_without_buckets: bool,
) -> None:
    """Assert paired values and comparison-only timestamps against raw SQL buckets."""
    table, _ = _dataset('{"timezone": "' + zone + '"}' if zone else None)
    start, end = get_since_until(time_range)
    offsets = offsets or ["inherit"]
    query = QueryObject(
        datasource=table,
        granularity="ts",
        time_range=time_range,
        from_dttm=start,
        to_dttm=end,
        time_offsets=offsets,
        time_compare_full_range=full_range,
        columns=["__timestamp"],
        is_timeseries=True,
        row_limit=10000,
        extras={"time_grain_sqla": grain},
        order_desc=False,
        metrics=[
            {
                "expressionType": "SQL",
                "sqlExpression": "MAX(CAST(strftime('%s', ts) AS INTEGER))",
                "label": "value",
            }
        ],
    )
    with app.app_context(), sqlite3.connect(":memory:") as connection:
        connection.execute("CREATE TABLE events (ts TEXT)")
        connection.executemany(
            "INSERT INTO events VALUES (?)",
            [
                (value.strftime("%Y-%m-%d %H:%M:%S"),)
                for value in pd.date_range("2023-10-01", "2024-11-02", freq="h")
                if value.strftime("%Y-%m-%d %H:%M:%S") not in holes
            ],
        )
        raw_frames: list[pd.DataFrame] = []

        def execute(request: QueryObjectDict) -> QueryResult:
            sql = table.get_query_str(request)
            frame = pd.read_sql_query(sql, connection)
            frame["__timestamp"] = pd.to_datetime(frame["__timestamp"])
            raw_frames.append(frame.copy())
            return QueryResult(
                duration=timedelta(),
                df=frame,
                query=sql,
                sql_shifted_temporal_labels=set(),
            )

        main = table.normalize_df(execute(query.to_dict()).df, query)
        with (
            patch(
                "superset.common.utils.query_cache_manager.QueryCacheManager.get",
                return_value=SimpleNamespace(
                    is_loaded=cached_without_buckets,
                    df=pd.DataFrame(),
                    query="cached without SQL bucket metadata",
                ),
            ),
            patch.object(table, "query", side_effect=execute),
        ):
            result = table.processing_time_offsets(main, query)["df"]
        current = dict(
            zip(raw_frames[0]["__timestamp"], raw_frames[0].value, strict=True)
        )
        previous_frame = raw_frames[offsets.index("inherit") + 1]
        previous = dict(
            zip(previous_frame["__timestamp"], previous_frame.value, strict=True)
        )
        stamps = set(current)
        if full_range:
            stamps.update(value + gap for value in previous)
        rows = []
        for stamp in sorted(stamps):
            display = (
                stamp.tz_localize("UTC").tz_convert(zone).tz_localize(None)
                if zone
                else stamp
            )
            rows.append(
                (
                    display,
                    current.get(stamp, float("nan")),
                    previous.get(stamp - gap, float("nan")),
                )
            )
        expected = pd.DataFrame(
            rows, columns=["__timestamp", "value", "value__inherit"]
        )
        if full_range and len(offsets) > 1:
            # Plain comparisons retain display-clock alignment and can add their
            # own full-range rows beyond the inherited SQL bucket window.
            plain_only = result.value.isna() & result["value__inherit"].isna()
            assert result.loc[plain_only, "value__1 week ago"].notna().all()
            result = result.loc[~plain_only]
        order = ["__timestamp", "value", "value__inherit"]
        if full_range and len(offsets) > 1:
            # Two distinct plain-offset buckets can share a display timestamp
            # at a DST fold. Keep both series values, but verify the inherited
            # bucket pairing once; the plain series is checked independently.
            repeated = result[result[order].duplicated(keep=False)]
            assert not repeated[order + ["value__1 week ago"]].duplicated().any()
            result = result.drop_duplicates(subset=order)
        pd.testing.assert_frame_equal(
            result[order].sort_values(order).reset_index(drop=True),
            expected.sort_values(order).reset_index(drop=True),
            check_dtype=False,
        )


@pytest.mark.parametrize(
    "grain,zone,time_range,gap",
    [
        (
            "PT1H",
            "Europe/Berlin",
            "2024-10-26T00:00:00+08:00 : 2024-11-01",
            pd.Timedelta(days=6, hours=7),
        ),
        (
            "P1D",
            "America/New_York",
            "2024-03-11T00:00:00-04:00 : 2024-03-18T00:00:00-04:00",
            pd.Timedelta(days=7),
        ),
    ],
)
@pytest.mark.parametrize(
    "offsets", [["1 week ago", "inherit"], ["inherit", "1 week ago"]]
)
def test_review_inherited_pairing_survives_other_offsets(
    app: Flask,
    grain: str,
    zone: str,
    time_range: str,
    gap: pd.Timedelta,
    offsets: list[str],
) -> None:
    """Other offset joins preserve the SQL bucket identities needed by inherit."""
    test_review_inherited_pairs_sql_buckets_exactly(
        app, grain, zone, time_range, gap, [], False, offsets, False
    )


@pytest.mark.parametrize(
    "grain,zone,time_range,holes",
    [
        (
            "PT1H",
            "Europe/Berlin",
            "2024-10-28T00:00:00+01:00 : 2024-11-04T00:00:00+01:00",
            [],
        ),
        (
            "P1D",
            "America/New_York",
            "2024-03-11T00:00:00-04:00 : 2024-03-18T00:00:00-04:00",
            pd.date_range("2024-03-15", "2024-03-18", freq="h")
            .strftime("%Y-%m-%d %H:%M:%S")
            .tolist(),
        ),
    ],
)
@pytest.mark.parametrize(
    "offsets", [["1 week ago", "inherit"], ["inherit", "1 week ago"]]
)
def test_review_inherited_full_range_survives_other_offsets(
    app: Flask,
    grain: str,
    zone: str,
    time_range: str,
    holes: list[str],
    offsets: list[str],
) -> None:
    """Comparison-only rows keep raw SQL buckets for every later offset join."""
    test_review_inherited_pairs_sql_buckets_exactly(
        app, grain, zone, time_range, pd.Timedelta(days=7), holes, True, offsets, False
    )


def test_review_plain_day_offset_pairs_across_dst(app: Flask) -> None:
    """Day comparisons align calendar buckets across different display offsets."""
    table, _ = _dataset('{"timezone": "America/New_York"}')
    query = QueryObject(
        datasource=table, granularity="ts", columns=["__timestamp"], metrics=[]
    )
    with app.app_context():
        main = table.normalize_df(
            pd.DataFrame(
                {
                    "__timestamp": pd.to_datetime(["2024-03-11", "2024-03-12"]),
                    "value": [1, 2],
                }
            ),
            query,
        )
        previous = table.normalize_df(
            pd.DataFrame(
                {
                    "__timestamp": pd.to_datetime(["2024-03-04", "2024-03-05"]),
                    "value__1 week ago": [10, 20],
                }
            ),
            query,
        )
        result = table.join_offset_dfs(
            main, {"1 week ago": previous}, "P1D", ["__timestamp"]
        )
    assert result["value__1 week ago"].tolist() == [10, 20]


def test_review_inherited_full_range_requeries_offsets_without_sql_buckets(
    app: Flask,
) -> None:
    """Older comparison caches cannot supply exact buckets for an inherited join."""
    test_review_inherited_pairs_sql_buckets_exactly(
        app,
        "PT1H",
        "Europe/Berlin",
        "2024-10-28T00:00:00+01:00 : 2024-11-04T00:00:00+01:00",
        pd.Timedelta(days=7),
        [],
        True,
        ["1 week ago", "inherit"],
        True,
    )


@pytest.mark.parametrize("offsets", [None, [], ["inherit"]])
def test_review_plain_offset_normalization_skips_sql_bucket_metadata(
    app: Flask,
    offsets: list[str] | None,
) -> None:
    """Ordinary comparisons do not retain per-row inherited alignment data."""
    table, _ = _dataset()
    query = QueryObject(
        datasource=table,
        granularity="ts",
        columns=["__timestamp"],
        metrics=[],
        time_offsets=offsets,
        extras={"time_grain_sqla": "PT1H"},
        from_dttm=datetime(2024, 4, 1),
        to_dttm=datetime(2024, 4, 2),
        inner_from_dttm=datetime(2024, 4, 1),
        inner_to_dttm=datetime(2024, 4, 2),
    )
    frame = pd.DataFrame(
        {"__timestamp": pd.date_range("2024-04-01", periods=48, freq="h")}
    )
    with app.app_context():
        result = table.normalize_df(frame, query)
    assert "_sql_time_columns" not in result.attrs


def _execute_review_time_comparison(
    table: SqlaTable, query: QueryObject
) -> tuple[pd.DataFrame, list[pd.DataFrame]]:
    """Execute generated SQL and preserve the engine's timestamp-shift metadata."""
    axis = get_x_axis_label(query.columns) or DTTM_ALIAS
    with sqlite3.connect(":memory:") as connection:
        connection.execute("CREATE TABLE events (ts TEXT)")
        connection.executemany(
            "INSERT INTO events VALUES (?)",
            [
                (stamp.strftime("%Y-%m-%d %H:%M:%S"),)
                for stamp in pd.date_range("2024-03-01", "2024-11-05", freq="h")
            ],
        )
        raw_frames: list[pd.DataFrame] = []

        def execute(request: QueryObjectDict) -> QueryResult:
            generated = table.get_query_str_extended(request)
            frame = pd.read_sql_query(generated.sql, connection)
            frame[axis] = pd.to_datetime(frame[axis])
            raw_frames.append(frame.copy())
            return QueryResult(
                duration=timedelta(),
                df=frame,
                query=generated.sql,
                sql_shifted_temporal_labels=generated.sql_shifted_temporal_labels,
            )

        current = execute(query.to_dict())
        main = table.normalize_df(
            current.df, query, current.sql_shifted_temporal_labels
        )
        with (
            patch(
                "superset.common.utils.query_cache_manager.QueryCacheManager.get",
                return_value=SimpleNamespace(is_loaded=False),
            ),
            patch.object(table, "query", side_effect=execute),
        ):
            result = table.processing_time_offsets(main, query)["df"]
        return result, raw_frames


def _review_comparison_query(
    table: SqlaTable,
    grain: str,
    time_range: str,
    offsets: list[str],
    full_range: bool = False,
) -> QueryObject:
    start, end = get_since_until(time_range)
    return QueryObject(
        datasource=table,
        granularity="ts",
        time_range=time_range,
        from_dttm=start,
        to_dttm=end,
        time_offsets=offsets,
        time_compare_full_range=full_range,
        columns=["__timestamp"],
        is_timeseries=True,
        row_limit=10000,
        extras={"time_grain_sqla": grain},
        order_desc=False,
        metrics=[
            {
                "expressionType": "SQL",
                "sqlExpression": "MAX(CAST(strftime('%s', ts) AS INTEGER))",
                "label": "value",
            }
        ],
    )


@pytest.mark.parametrize("hour_offset", [8, -5])
@pytest.mark.parametrize("zone", [None, "Asia/Shanghai"])
def test_review_inherited_day_buckets_include_sql_hour_offset(
    app: Flask, hour_offset: int, zone: str | None
) -> None:
    """Apply Hour Offset to bucket coordinates only if the engine shifts SQL."""
    table, _ = _dataset(
        '{"timezone": "' + zone + '"}' if zone else None, offset=hour_offset
    )
    query = _review_comparison_query(
        table,
        "P1D",
        "2024-04-01T00:00:00+08:00 : 2024-04-07T12:00:00+08:00",
        ["inherit"],
    )
    with app.app_context():
        result, frames = _execute_review_time_comparison(table, query)
    previous = dict(zip(frames[1]["__timestamp"], frames[1].value, strict=True))
    gap = pd.Timedelta(days=6 if zone else 7)
    expected = {
        value: previous.get(stamp - gap, float("nan"))
        for stamp, value in zip(frames[0]["__timestamp"], frames[0].value, strict=True)
    }
    rows = result[result.value.notna()].sort_values("value")
    assert len(rows) == len(frames[0])
    pd.testing.assert_series_equal(
        rows["value__inherit"].reset_index(drop=True),
        pd.Series([expected[value] for value in rows.value], name="value__inherit"),
        check_dtype=False,
    )


@pytest.mark.parametrize(
    "grain,hour_offset,time_range,gap",
    [
        ("P1D", 8, "2024-04-01T00:00:00+08:00 : 2024-04-07T12:00:00+08:00", 7),
        ("P1W", 0, "2024-04-02T00:00:00+00:00 : 2024-04-04", 0),
    ],
)
def test_review_inherited_buckets_use_custom_sql_axis_alias(
    app: Flask, grain: str, hour_offset: int, time_range: str, gap: int
) -> None:
    """Pair the SQL buckets when the temporal axis uses a separate label."""
    table, _ = _dataset(offset=hour_offset)
    query = _review_comparison_query(table, grain, time_range, ["inherit"])
    query.is_timeseries = False  # An explicit base axis replaces the legacy axis.
    query.columns = [
        {
            "label": "Hour",
            "sqlExpression": "ts",
            "columnType": "BASE_AXIS",
            "timeGrain": grain,
            "isColumnReference": False,
        }
    ]
    with app.app_context():
        result, (current, previous) = _execute_review_time_comparison(table, query)

    previous_values = previous.set_index("Hour")["value"]
    expected = current.assign(
        value__inherit=previous_values.reindex(
            current["Hour"] - pd.Timedelta(days=gap)
        ).to_numpy()
    )
    assert expected["value__inherit"].notna().any()
    columns = ["Hour", "value", "value__inherit"]
    result = result.assign(Hour=pd.to_datetime(result["Hour"]))
    pd.testing.assert_frame_equal(
        result[columns].sort_values("Hour").reset_index(drop=True),
        expected[columns].sort_values("Hour").reset_index(drop=True),
        check_dtype=False,
    )


@pytest.mark.parametrize("zone,hour_offset", [("Asia/Shanghai", 0), (None, 8)])
def test_review_empty_day_comparison_uses_cached_placeholder(
    app: Flask, zone: str | None, hour_offset: int
) -> None:
    """An empty comparison is reusable even without retained SQL time buckets."""
    table, _ = _dataset(f'{{"timezone": "{zone}"}}' if zone else None, hour_offset)
    query = _review_comparison_query(
        table, "P1D", "2024-04-01 : 2024-04-04", ["1 week ago"]
    )
    main = pd.DataFrame({"__timestamp": pd.to_datetime(["2024-04-01"]), "value": [1.0]})
    empty = QueryResult(
        df=main.iloc[:0].copy(), query="SELECT no rows", duration=timedelta()
    )
    backend = SimpleCache()
    cache = SimpleNamespace(cache=backend, get=backend.get, set=backend.set)
    with (
        app.app_context(),
        patch.dict(
            "superset.common.utils.query_cache_manager._cache",
            {CacheRegion.DATA: cache},
        ),
        patch.object(table, "query", return_value=empty) as execute,
    ):
        normalized = table.normalize_df(main, query)
        first = table.processing_time_offsets(
            normalized.copy(),
            query,
            cache_key_fn=lambda *_: "comparison",
            cache_timeout_fn=lambda: 60,
        )["df"]
        second = table.processing_time_offsets(
            normalized.copy(),
            query,
            cache_key_fn=lambda *_: "comparison",
            cache_timeout_fn=lambda: 60,
        )["df"]

    execute.assert_called_once()
    assert first["value__1 week ago"].isna().all()
    pd.testing.assert_frame_equal(first, second)


def test_review_day_comparison_keeps_null_bucket(app: Flask) -> None:
    """A null timestamp in either series can still match its comparison row."""
    table, _ = _dataset()
    current = pd.DataFrame(
        {"__timestamp": [pd.Timestamp("2024-04-01"), pd.NaT], "value": [1, 2]}
    )
    previous = pd.DataFrame(
        {
            "__timestamp": [pd.Timestamp("2024-03-25"), pd.NaT],
            "value__1 week ago": [3, 4],
        }
    )
    with app.app_context():
        result = table.join_offset_dfs(
            current, {"1 week ago": previous}, "P1D", ["__timestamp"]
        )
    assert result["value__1 week ago"].tolist() == [3, 4]


def test_review_day_bucket_metadata_is_shared_across_dataframe_copies(
    app: Flask,
) -> None:
    """Copying a chart frame need not copy its per-row SQL buckets."""
    table, _ = _dataset('{"timezone": "Asia/Shanghai"}')
    query = _review_comparison_query(
        table, "P1D", "2024-04-01 : 2024-04-04", ["1 year ago"]
    )
    timestamps = pd.date_range("2024-01-01", periods=365, freq="D").repeat(200)
    frame = pd.DataFrame({"__timestamp": timestamps, "value": range(len(timestamps))})
    with app.app_context():
        normalized = table.normalize_df(frame, query)
    copied = normalized.copy()
    raw = normalized.attrs["_sql_time_columns"]["__timestamp"]
    assert copied.attrs["_sql_time_columns"]["__timestamp"] is raw
    recovered = table._inherit_join_frame(copied)
    pd.testing.assert_index_equal(
        pd.DatetimeIndex(recovered["__timestamp"]), timestamps, check_names=False
    )


def test_inherited_sql_buckets_use_detected_datetime_format(app: Flask) -> None:
    """Raw SQL buckets and display values parse ambiguous dates the same way."""
    table, column = _dataset('{"timezone": "Asia/Shanghai"}')
    column.datetime_format = "%d/%m/%Y"
    query = QueryObject(
        datasource=table,
        columns=["ts"],
        granularity="ts",
        extras={"time_grain_sqla": "P1D"},
        from_dttm=datetime(2024, 4, 3, tzinfo=timezone.utc),
        to_dttm=datetime(2024, 4, 4, tzinfo=timezone.utc),
        time_offsets=["inherit"],
    )
    with app.app_context():
        normalized = table.normalize_df(pd.DataFrame({"ts": ["03/04/2024"]}), query)

    assert normalized["ts"].iloc[0] == pd.Timestamp("2024-04-03 08:00")
    recovered = table._inherit_join_frame(normalized)
    assert recovered["ts"].iloc[0] == pd.Timestamp("2024-04-03")


@pytest.mark.parametrize("full_range", [False, True])
@pytest.mark.parametrize(
    "offsets", [["1 week ago", "inherit"], ["inherit", "1 week ago"]]
)
@pytest.mark.parametrize(
    "zone,time_range",
    [
        (
            "America/New_York",
            "2024-03-11T00:00:00-04:00 : 2024-03-18T00:00:00-04:00",
        ),
        (
            "Europe/Berlin",
            "2024-10-28T00:00:00+01:00 : 2024-11-04T00:00:00+01:00",
        ),
    ],
)
def test_review_inherit_preserves_other_hourly_comparisons(
    app: Flask, full_range: bool, offsets: list[str], zone: str, time_range: str
) -> None:
    """Adding inherit keeps a plain comparison's local-clock alignment across DST."""
    table, _ = _dataset('{"timezone": "' + zone + '"}')
    with app.app_context():
        plain, _ = _execute_review_time_comparison(
            table,
            _review_comparison_query(
                table, "PT1H", time_range, ["1 week ago"], full_range
            ),
        )
        combined, _ = _execute_review_time_comparison(
            table,
            _review_comparison_query(table, "PT1H", time_range, offsets, full_range),
        )
    columns = ["__timestamp", "value", "value__1 week ago"]
    pd.testing.assert_frame_equal(
        combined.loc[combined.value.notna(), columns]
        .sort_values(columns)
        .reset_index(drop=True),
        plain.loc[plain.value.notna(), columns]
        .sort_values(columns)
        .reset_index(drop=True),
        check_dtype=False,
    )
    if full_range:
        plain_columns = ["__timestamp", "value__1 week ago"]
        pd.testing.assert_frame_equal(
            combined.loc[combined["value__1 week ago"].notna(), plain_columns]
            .sort_values(plain_columns)
            .reset_index(drop=True),
            plain.loc[plain["value__1 week ago"].notna(), plain_columns]
            .sort_values(plain_columns)
            .reset_index(drop=True),
            check_dtype=False,
        )
    assert combined.columns.tolist() == ["__timestamp", "value"] + [
        f"value__{offset}" for offset in offsets
    ]


@pytest.mark.parametrize("zone", ["Atlantic/Azores", "America/New_York", "UTC"])
def test_review_plain_day_comparison_keeps_sql_bucket_dates(
    app: Flask, zone: str
) -> None:
    """Display dates crossing UTC midnight cannot select another SQL day."""
    table, _ = _dataset('{"timezone": "' + zone + '"}')
    query = _review_comparison_query(
        table,
        "P1D",
        "2024-04-01T00:00:00+00:00 : 2024-04-04T00:00:00+00:00",
        ["1 week ago"],
    )
    with app.app_context():
        result, _ = _execute_review_time_comparison(table, query)
    assert (
        result["value__1 week ago"].tolist()
        == (result.value - pd.Timedelta(days=7).total_seconds()).tolist()
    )


def test_review_date_scope_aware_offsets_survive_reparse() -> None:
    table, col = _dataset(column_type="DATE")

    def normalize(value: datetime) -> datetime:
        bound, _ = table.adjust_time_bounds(value, None, col)
        assert bound is not None
        return bound

    overlap = intersect_time_ranges(
        "2024-05-01T00:00:00+08:00 : 2024-05-03T00:00:00+08:00",
        "2024-05-02T20:00:00-05:00 : 2024-05-04T00:00:00-05:00",
        normalize,
    )
    assert table.adjust_time_bounds(*get_since_until(overlap), col) == (
        datetime(2024, 5, 2, 20),
        datetime(2024, 5, 3),
    )


@with_feature_flags(CHART_PLUGINS_EXPERIMENTAL=True)
def test_review_instant_inherited_prefers_main_timestamp_column(app: Flask) -> None:
    table, _ = _dataset()
    table.columns.insert(0, TableColumn(column_name="d", type="DATE", is_dttm=True))
    factory = QueryObjectFactory(app.config, Mock())
    with app.app_context():
        query = factory.create(
            ChartDataResultType.FULL,
            datasource_model_instance=table,
            time_range="2024-04-01T12:00:00+08:00 : 2024-04-01T16:30:00+08:00",
            row_limit=100,
            extras={"instant_time_comparison_range": "r"},
        )
    assert query.from_dttm == datetime(2024, 3, 31, 23, 30, tzinfo=timezone.utc)
    assert query.to_dttm == datetime(2024, 4, 1, 4, tzinfo=timezone.utc)


@with_feature_flags(CHART_PLUGINS_EXPERIMENTAL=True)
@pytest.mark.parametrize(
    "filter_columns,with_axis",
    [("d", False), ("d ts", False), ("d ts", True), ("ts d", True)],
)
def test_instant_inherited_uses_selected_date_filter_column(
    app: Flask, filter_columns: str, with_axis: bool
) -> None:
    """A selected DATE filter uses calendar boundaries without a granularity."""
    table, _ = _dataset()
    table.columns.append(TableColumn(column_name="d", type="DATE", is_dttm=True))
    ranges = {
        "d": "2024-04-01T00:00:00+08:00 : 2024-04-03T00:00:00+08:00",
        "ts": "2024-05-01 : 2024-05-05",
    }
    filters = [
        {"col": name, "op": "TEMPORAL_RANGE", "val": ranges[name]}
        for name in filter_columns.split()
    ]
    columns = []
    if with_axis:
        columns.append({"columnType": "BASE_AXIS", "label": "d", "sqlExpression": "d"})

    expected = (
        datetime(2024, 3, 30, tzinfo=timezone.utc),
        datetime(2024, 4, 1, tzinfo=timezone.utc),
    )
    with app.app_context():
        query = QueryObjectFactory(app.config, Mock()).create(
            ChartDataResultType.FULL,
            datasource_model_instance=table,
            columns=columns,
            filters=filters,
            extras={"instant_time_comparison_range": "r"},
        )
        assert (query.from_dttm, query.to_dttm) == expected
        assert get_since_until_from_query_object(query) == expected


@with_feature_flags(CHART_PLUGINS_EXPERIMENTAL=True)
def test_review_inherited_rejects_reversed_sql_instants() -> None:
    with pytest.raises(ValueError, match="From date cannot be larger"):
        get_since_until(
            "2024-04-01T10:00:00 : 2024-04-01T12:00:00+08:00",
            instant_time_comparison_range="r",
        )


@with_feature_flags(CHART_PLUGINS_EXPERIMENTAL=True)
def test_review_inherited_temporal_filter_uses_dataset_sql_bounds(app: Flask) -> None:
    table, col = _dataset('{"timezone": "Europe/Berlin"}')
    time_range = "2024-04-01 : 2024-07-01T00:00:00+08:00"
    with app.app_context():
        sql = table.get_query_str(
            {
                "columns": ["ts"],
                "is_timeseries": False,
                "metrics": [],
                "row_limit": 10,
                "filter": [{"col": "ts", "op": "TEMPORAL_RANGE", "val": time_range}],
                "extras": {"instant_time_comparison_range": "r"},
            }
        )
    assert "2024-03-31 22:00:00" in sql
    assert "2024-04-01 00:00:00" not in sql


_EXPRESSION_AXIS = {
    "columnType": "BASE_AXIS",
    "expressionType": "SQL",
    "label": "DATE_TRUNC('day', event_date)",
    "sqlExpression": "DATE_TRUNC('day', event_date)",
    "timeGrain": "P1D",
}


@pytest.mark.parametrize(
    "time_range", ["2026-12-01 : 2026-12-12", "2026-12-01 : tomorrow"]
)
@pytest.mark.parametrize(
    "x_axis,main_dttm_col",
    [
        pytest.param(_EXPRESSION_AXIS, "event_date", id="expression-axis-main-column"),
        pytest.param(_EXPRESSION_AXIS, "other_date", id="expression-axis-other-column"),
        pytest.param("event_date", "event_date", id="physical-axis"),
    ],
)
def test_comparison_keeps_closed_range_through_query_context_factory(
    app: Flask,
    x_axis: object,
    main_dttm_col: str,
    time_range: str,
) -> None:
    """A closed range on the time column survives the context factory's rewrites.

    The factory moves a bounded expression axis's range onto the dataset's main
    datetime column; the comparison must still find both bounds afterwards.
    """
    table = SqlaTable(
        table_name="events",
        columns=[
            TableColumn(column_name="event_date", type="TIMESTAMP", is_dttm=True),
            TableColumn(column_name="other_date", type="TIMESTAMP", is_dttm=True),
        ],
        main_dttm_col=main_dttm_col,
        database=Database(database_name="test", sqlalchemy_uri="sqlite://"),
    )
    with app.app_context():
        query = QueryObjectFactory(app.config, Mock()).create(
            ChartDataResultType.FULL,
            datasource_model_instance=table,
            columns=[x_axis],
            filters=[{"col": "event_date", "op": "TEMPORAL_RANGE", "val": time_range}],
            extras={"time_grain_sqla": "P1D"},
            time_offsets=["1 year ago"],
            metrics=[
                {
                    "expressionType": "SQL",
                    "sqlExpression": "SUM(value)",
                    "label": "total",
                }
            ],
        )
        QueryContextFactory()._process_query_object(table, {"x_axis": x_axis}, query)
        main = pd.DataFrame({"total": [1]})
        with (
            patch(
                "superset.common.utils.query_cache_manager.QueryCacheManager.get",
                return_value=SimpleNamespace(is_loaded=False),
            ),
            patch.object(table, "join_offset_dfs", return_value=main),
            patch.object(
                table,
                "query",
                return_value=QueryResult(
                    df=pd.DataFrame(), query="comparison", duration=timedelta()
                ),
            ) as run_query,
        ):
            table.processing_time_offsets(main, query)

    request = run_query.call_args.args[0]
    assert request["from_dttm"] == datetime(2025, 12, 1)
    assert request["to_dttm"] is not None
