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
A filter on a displayed bucket selects exactly the rows that bucket counted.

Clicking a bar sends its label, which is a local wall time. The filter turns the
label into ranges of the bare column.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any, cast
from zoneinfo import ZoneInfo

import pandas as pd
import pytest
from dateutil.relativedelta import relativedelta
from flask import Flask
from pytest_mock import MockerFixture

from superset.common.query_object import QueryObject
from superset.connectors.sqla.models import SqlaTable, TableColumn
from superset.datasource.api import get_cached_column_values
from superset.db_engine_specs.postgres import PostgresEngineSpec
from superset.db_engine_specs.sqlite import SqliteEngineSpec
from superset.models.core import Database
from superset.models.helpers import (
    _SqlTimeColumn,
    bucket_label_wall_time,
    grain_bucket_utc_ranges,
    utc_ranges_on_either_side,
    UtcRange,
)
from superset.utils.core import DateColumn, FilterOperator, QueryObjectFilterClause

NEW_YORK = ZoneInfo("America/New_York")
SAO_PAULO = ZoneInfo("America/Sao_Paulo")

DAY = relativedelta(days=1)
WEEK = relativedelta(days=7)
MONTH = relativedelta(months=1)
HOUR = relativedelta(hours=1)
HALF_HOUR = relativedelta(minutes=30)
TEN_MINUTES = relativedelta(minutes=10)
FIVE_MINUTES = relativedelta(minutes=5)

BUCKET = "LOCAL_BUCKET('P1D', ts, 'America/New_York')"
AXIS: Any = {
    "sqlExpression": "ts",
    "label": "ts",
    "isColumnReference": True,
    "columnType": "BASE_AXIS",
    "timeGrain": "P1D",
}
COUNT: Any = {"expressionType": "SQL", "sqlExpression": "COUNT(*)", "label": "ct"}

query_test = pytest.mark.usefixtures(
    "app_context", "dataset_timezone_flag", "sqlite_supports_timezone_bucketing"
)


def _epoch_ms(wall: datetime) -> int:
    """How a label reaches the filter: epoch milliseconds of its wall time."""
    return int(wall.replace(tzinfo=timezone.utc).timestamp() * 1000)


def _local_label(instant: datetime, width: relativedelta) -> datetime:
    """The bucket a naive UTC ``instant`` falls in, truncated on the local clock."""
    wall = (
        instant.replace(tzinfo=timezone.utc).astimezone(NEW_YORK).replace(tzinfo=None)
    )
    if width == DAY:
        return wall.replace(hour=0, minute=0)
    if width == HOUR:
        return wall.replace(minute=0)
    return wall.replace(minute=wall.minute // width.minutes * width.minutes)


@pytest.mark.parametrize(
    "week_start",
    [
        datetime(2026, 3, 5, 5),  # the week clocks go forward
        datetime(2026, 10, 29, 4),  # the week clocks go back
    ],
)
@pytest.mark.parametrize("width", [DAY, HOUR, HALF_HOUR, TEN_MINUTES])
def test_every_bucket_of_a_dst_week_selects_its_own_rows(
    week_start: datetime, width: relativedelta
) -> None:
    rows = [week_start + timedelta(minutes=10) * i for i in range(7 * 24 * 6)]
    buckets: dict[datetime, list[datetime]] = defaultdict(list)
    for row in rows:
        buckets[_local_label(row, width)].append(row)

    for label, expected in buckets.items():
        ranges = grain_bucket_utc_ranges(label, width, NEW_YORK)
        assert [
            row for row in rows if any(start <= row < end for start, end in ranges)
        ] == expected, label


@pytest.mark.parametrize(
    ("zone", "change"),
    [
        (NEW_YORK, datetime(2026, 3, 8, 7)),
        (NEW_YORK, datetime(2026, 11, 1, 6)),
        # By half an hour, by two hours, and across midnight.
        (ZoneInfo("Australia/Lord_Howe"), datetime(2026, 4, 4, 15)),
        (ZoneInfo("Antarctica/Troll"), datetime(2026, 10, 25, 1)),
        (ZoneInfo("America/St_Johns"), datetime(2010, 11, 7, 2, 31)),
        # A whole day is skipped.
        (ZoneInfo("Pacific/Apia"), datetime(2011, 12, 30, 10)),
    ],
)
def test_each_side_of_a_wall_time_holds_the_rows_that_show_it(
    zone: ZoneInfo, change: datetime
) -> None:
    rows = [change + timedelta(minutes=5 * i) for i in range(-60, 60)]

    def wall(row: datetime) -> datetime:
        return row.replace(tzinfo=timezone.utc).astimezone(zone).replace(tzinfo=None)

    def select(ranges: list[UtcRange]) -> list[datetime]:
        return [
            row
            for row in rows
            if any(
                (start is None or start <= row) and (end is None or row < end)
                for start, end in ranges
            )
        ]

    for minutes in range(-180, 180, 10):
        edge = wall(change) + timedelta(minutes=minutes)
        earlier, later = utc_ranges_on_either_side(edge, zone)
        assert select(earlier) == [row for row in rows if wall(row) < edge], edge
        assert select(later) == [row for row in rows if wall(row) >= edge], edge


@query_test
@pytest.mark.parametrize(
    ("op", "expected"),
    [
        (
            ">",
            "ts >= '2026-11-01 05:30:00' AND ts < '2026-11-01 06:00:00' "
            "OR ts >= '2026-11-01 06:30:00'",
        ),
        (">=", "ts >= '2026-11-01 05:00:00'"),
        ("<", "ts < '2026-11-01 05:00:00'"),
        (
            "<=",
            "ts < '2026-11-01 05:30:00' "
            "OR ts >= '2026-11-01 06:00:00' AND ts < '2026-11-01 06:30:00'",
        ),
    ],
)
def test_half_hours_of_a_repeated_hour_are_ordered_by_their_label(
    op: str, expected: str
) -> None:
    """01:30 of the first pass is after 01:00, and before 01:00 of the second."""
    one = {"col": "ts", "op": op, "grain": "PT30M"}
    where = _where(_table(), {**one, "val": _epoch_ms(datetime(2026, 11, 1, 1))})
    assert where.strip("()") == expected


@pytest.mark.parametrize(
    ("label", "width", "zone", "expected"),
    [
        # 23 hours, then 25 hours.
        (
            datetime(2026, 3, 8),
            DAY,
            NEW_YORK,
            [(datetime(2026, 3, 8, 5), datetime(2026, 3, 9, 4))],
        ),
        (
            datetime(2026, 11, 1),
            DAY,
            NEW_YORK,
            [(datetime(2026, 11, 1, 4), datetime(2026, 11, 2, 5))],
        ),
        (
            datetime(2026, 3, 2),
            WEEK,
            NEW_YORK,
            [(datetime(2026, 3, 2, 5), datetime(2026, 3, 9, 4))],
        ),
        (
            datetime(2026, 3, 1),
            MONTH,
            NEW_YORK,
            [(datetime(2026, 3, 1, 5), datetime(2026, 4, 1, 4))],
        ),
        # Both passes of the repeated hour share one label and touch.
        (
            datetime(2026, 11, 1, 1),
            HOUR,
            NEW_YORK,
            [(datetime(2026, 11, 1, 5), datetime(2026, 11, 1, 7))],
        ),
        # Both passes share one label, but 01:30 to 02:00 sits between them.
        (
            datetime(2026, 11, 1, 1),
            HALF_HOUR,
            NEW_YORK,
            [
                (datetime(2026, 11, 1, 5), datetime(2026, 11, 1, 5, 30)),
                (datetime(2026, 11, 1, 6), datetime(2026, 11, 1, 6, 30)),
            ],
        ),
        (
            datetime(2026, 11, 1, 1),
            FIVE_MINUTES,
            NEW_YORK,
            [
                (datetime(2026, 11, 1, 5), datetime(2026, 11, 1, 5, 5)),
                (datetime(2026, 11, 1, 6), datetime(2026, 11, 1, 6, 5)),
            ],
        ),
        # Clocks skipped midnight, so the day is labelled 01:00.
        (
            datetime(2018, 11, 4, 1),
            DAY,
            SAO_PAULO,
            [(datetime(2018, 11, 4, 3), datetime(2018, 11, 5, 2))],
        ),
    ],
)
def test_grain_bucket_utc_ranges(
    label: datetime,
    width: relativedelta,
    zone: ZoneInfo,
    expected: list[tuple[datetime, datetime]],
) -> None:
    assert grain_bucket_utc_ranges(label, width, zone) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (_epoch_ms(datetime(2026, 3, 8)), datetime(2026, 3, 8)),
        (str(_epoch_ms(datetime(2026, 3, 8))), datetime(2026, 3, 8)),
        ("2026-03-08 00:00:00", datetime(2026, 3, 8)),
        (datetime(2026, 3, 8), datetime(2026, 3, 8)),
        # An instant is read in the zone.
        ("2026-03-08T05:00:00Z", datetime(2026, 3, 8)),
        (datetime(2026, 3, 8, 5, tzinfo=timezone.utc), datetime(2026, 3, 8)),
        (True, None),
        (None, None),
        ("not a date", None),
        ([1], None),
        (10**30, None),
    ],
)
def test_bucket_label_wall_time(value: Any, expected: datetime | None) -> None:
    assert bucket_label_wall_time(value, NEW_YORK) == expected


def test_an_instant_is_no_label_without_a_zone() -> None:
    assert bucket_label_wall_time("2026-03-08T00:00:00+00:00") is None


def _table(
    zone: str | None = "America/New_York",
    *,
    offset: int = 0,
    column_type: str = "TIMESTAMP",
    date_format: str | None = None,
    uri: str = "sqlite://",
) -> SqlaTable:
    return SqlaTable(
        table_name="events",
        columns=[
            TableColumn(
                column_name="ts",
                is_dttm=True,
                type=column_type,
                python_date_format=date_format,
            ),
            TableColumn(column_name="v", type="INTEGER"),
        ],
        main_dttm_col="ts",
        database=Database(database_name="db", sqlalchemy_uri=uri),
        extra=None if zone is None else '{"timezone": "%s"}' % zone,
        offset=offset,
    )


def _where(table: SqlaTable, *filters: dict[str, Any]) -> str:
    """The WHERE clause of a day-grain chart, on one line."""
    query = QueryObject(
        datasource=table,
        metrics=[COUNT],
        columns=[AXIS],
        filters=cast(list[QueryObjectFilterClause], list(filters)),
        is_timeseries=False,
        row_limit=10,
    )
    sql = " ".join(table.get_query_str(query.to_dict()).split())
    return sql.split(" WHERE ", 1)[1].split(" GROUP BY ", 1)[0]


def _on(op: str, value: Any) -> dict[str, Any]:
    return {"col": "ts", "op": op, "val": value, "grain": "P1D"}


MARCH_7, MARCH_8, MARCH_9 = (_epoch_ms(datetime(2026, 3, day)) for day in (7, 8, 9))
IS_MARCH_8 = "ts >= '2026-03-08 05:00:00' AND ts < '2026-03-09 04:00:00'"


@query_test
@pytest.mark.parametrize(
    ("op", "value", "expected"),
    [
        ("==", MARCH_8, IS_MARCH_8),
        ("!=", MARCH_8, f"ts IS NULL OR NOT ({IS_MARCH_8})"),
        (">=", MARCH_8, "ts >= '2026-03-08 05:00:00'"),
        (">", MARCH_8, "ts >= '2026-03-09 04:00:00'"),
        ("<", MARCH_8, "ts < '2026-03-08 05:00:00'"),
        ("<=", MARCH_8, "ts < '2026-03-09 04:00:00'"),
    ],
)
def test_the_column_stays_bare_and_the_label_is_converted(
    op: str, value: Any, expected: str
) -> None:
    """Wrapping the column would stop the database pruning on it."""
    assert _where(_table(), _on(op, value)) == expected


@query_test
def test_a_cross_filter_on_several_buckets_keeps_its_siblings() -> None:
    """A cross-filter names the axis itself and sends a list of labels."""
    where = _where(
        _table(),
        {"col": AXIS, "op": "IN", "val": [MARCH_7, MARCH_9]},
        {"col": "v", "op": "==", "val": 1},
    )
    assert where == (
        "(ts >= '2026-03-07 05:00:00' AND ts < '2026-03-08 05:00:00' "
        "OR ts >= '2026-03-09 04:00:00' AND ts < '2026-03-10 04:00:00') AND v = 1"
    )


@query_test
@pytest.mark.parametrize("null", [None, "<NULL>"])
def test_an_empty_value_beside_a_bucket_does_not_change_the_bucket(null: Any) -> None:
    table = _table()
    assert _where(table, _on("IN", [MARCH_8, null])) == f"ts IS NULL OR {IS_MARCH_8}"
    assert _where(table, _on("NOT IN", [MARCH_8, null])) == (
        f"ts IS NOT NULL AND NOT ({IS_MARCH_8})"
    )
    assert _where(table, _on("IN", [null])).startswith(f"({BUCKET}) IS NULL")


@query_test
def test_a_label_read_only_as_a_bucket_is_compared_on_the_local_clock(
    mocker: MockerFixture,
) -> None:
    """A grain of unknown width leaves the bucket expression, which is local."""
    mocker.patch("superset.models.helpers.grain_bucket_width", return_value=None)
    assert _where(_table(), _on("==", MARCH_8)) == (
        f"({BUCKET}) = '2026-03-08 00:00:00'"
    )


@query_test
def test_a_grained_time_range_compares_local_buckets_with_local_bounds() -> None:
    def where(value: str) -> str:
        return _where(_table(), _on("TEMPORAL_RANGE", value))

    expected = (
        f"{BUCKET} >= CAST('2026-03-08 00:00:00.000000' AS TIMESTAMP) "
        f"AND {BUCKET} < CAST('2026-03-09 00:00:00.000000' AS TIMESTAMP)"
    )
    assert where("2026-03-08 : 2026-03-09") == expected
    # What "Drill to detail" sends for a cell of a table.
    assert where("2026-03-08T00:00:00.000 : 2026-03-09T00:00:00.000") == expected
    assert where("2026-03-08T05:00:00Z : 2026-03-09T04:00:00Z") == expected


@query_test
@pytest.mark.parametrize("zone", [None, "America"])  # "America" is not a zone name
@pytest.mark.parametrize(("offset", "hours"), [(-5, "-5"), (3, "3")])
def test_a_grained_time_range_uses_the_buckets_an_hours_offset_moved(
    offset: int, hours: str, zone: str | None
) -> None:
    """The label says March, so the filter must select the rows counted under it."""
    table = _table(zone)
    table.offset = offset
    sql = _where(table, _on("TEMPORAL_RANGE", "2026-03-01 : 2026-04-01"))
    start, end = sql.split(" AND ")
    assert start.endswith(">= '2026-03-01 00:00:00'")
    assert end.endswith("< '2026-04-01 00:00:00'")
    assert hours in start.split(">=")[0]
    assert hours in end.split("<")[0]


@query_test
@pytest.mark.parametrize(
    ("value", "start"),
    [
        ("2026-03-01T00:00:00Z : 2026-04-01T00:00:00Z", "2026-03-01 00:00:00"),
        # The bounds move and the bucket does not.
        ("2026-03-01 : 2026-04-01", "2026-03-01 05:00:00"),
    ],
)
def test_an_hours_offset_leaves_grained_ranges_alone_with_the_flag_off(
    dataset_timezone_flag: Callable[[bool], None], value: str, start: str
) -> None:
    dataset_timezone_flag(False)
    table = _table(None)
    table.offset = -5
    sql = _where(table, _on("TEMPORAL_RANGE", value))
    assert "-5" not in sql
    assert f">= '{start}" in sql


@query_test
def test_a_value_shown_in_a_row_selects_that_row() -> None:
    """Row-level results show local time, so a picked value is converted back."""
    ungrained = {"col": "ts", "op": "==", "val": _epoch_ms(datetime(2026, 3, 8, 1, 30))}
    assert _where(_table(), ungrained) == "ts = '2026-03-08 06:30:00'"
    assert _where(_table(None), ungrained) == "ts = '2026-03-08 01:30:00'"
    assert _where(_table(column_type="DATE"), ungrained) == (
        "ts = '2026-03-08 01:30:00'"
    )


@query_test
def test_a_date_at_the_edge_of_the_calendar_is_compared_as_it_is() -> None:
    """9999-12-31 often stands for "no end", and has no UTC time in New York."""
    last = "9999-12-31 23:59:59"
    ungrained = {"col": "ts", "op": "==", "val": last}
    assert _where(_table(), ungrained) == f"ts = '{last}'"
    assert _where(_table(), _on("==", "9999-12-31")) == f"({BUCKET}) = '9999-12-31'"


@query_test
@pytest.mark.parametrize("value", ["2026-03-08 01:30:00", datetime(2026, 3, 8, 1, 30)])
def test_a_picked_value_names_utc_for_a_zone_aware_column(value: Any) -> None:
    """PostgreSQL would read a plain literal in the time zone of the session."""
    table = _table(column_type="TIMESTAMPTZ", uri="postgresql://u:p@h/db")
    where = _where(table, {"col": "ts", "op": "IN", "val": [value]})
    assert "TIMESTAMPTZ '2026-03-08 06:30:00.000000+00'" in where


@query_test
@pytest.mark.parametrize("uri", ["cockroachdb://u:p@h/db", "clickhousedb://u:p@h/db"])
def test_a_picked_value_keeps_its_fraction_on_other_engines(uri: str) -> None:
    """Their literals have whole seconds, which would not match the row."""
    picked: Any = {"col": "ts", "op": "==", "val": "2026-03-08 01:30:00.123456"}
    table = _table(uri=uri)
    query = QueryObject(
        datasource=table, metrics=[COUNT], filters=[picked], is_timeseries=False
    )
    assert "06:30:00.123456" in table.get_query_str(query.to_dict())


@query_test
@pytest.mark.parametrize("as_label", [str, _epoch_ms])
def test_a_local_time_that_happens_twice_selects_both_instants(as_label: Any) -> None:
    label = as_label(datetime(2026, 11, 1, 1, 30))
    for op, clause in (("IN", "ts IN ({})"), ("NOT IN", "(ts NOT IN ({}))")):
        where = _where(_table(), {"col": "ts", "op": op, "val": [label]})
        instants = "'2026-11-01 05:30:00', '2026-11-01 06:30:00'"
        assert clause.format(instants) in where


@query_test
def test_offered_values_are_the_ones_a_filter_reads(mocker: MockerFixture) -> None:
    def offered(table: SqlaTable) -> list[Any]:
        mocker.patch(
            "superset.models.helpers.pd.read_sql_query",
            return_value=pd.DataFrame(
                {"column_values": [datetime(2026, 3, 8, 6, 30), None]}
            ),
        )
        return [value and str(value) for value in table.values_for_column("ts")]

    (picked, null) = offered(_table())
    assert (picked, null) == ("2026-03-08 01:30:00", None)
    assert _where(_table(), {"col": "ts", "op": "==", "val": picked}) == (
        "ts = '2026-03-08 06:30:00'"
    )
    twice = [datetime(2026, 11, 1, hour, 30) for hour in (5, 6)]
    assert _table()._as_displayed(_table().columns[0], twice) == [
        datetime(2026, 11, 1, 1, 30)
    ]
    # Dates are not moved, and nothing changes without a zone.
    for table in (_table(column_type="DATE"), _table(None)):
        assert offered(table)[0] == "2026-03-08 06:30:00"


@query_test
def test_offered_values_are_cached_per_zone(mocker: MockerFixture) -> None:
    mocker.patch(
        "superset.datasource.api.security_manager.get_rls_cache_key", return_value=[]
    )
    mocker.patch.object(SqlaTable, "values_for_column", return_value=[])
    cache = mocker.patch("superset.datasource.api.cache_manager").data_cache
    cache.get.return_value = None
    for table in (_table(), _table("Asia/Tokyo"), _table(None)):
        get_cached_column_values(
            table, column_name="ts", limit=10, denormalize_column=False
        )
    assert len({call.args[0] for call in cache.get.call_args_list}) == 3


@query_test
def test_a_text_column_is_parsed_before_a_bucket_filters_it(
    mocker: MockerFixture,
) -> None:
    """Text such as 08/03/2026 does not sort by date."""
    table = _table(
        column_type="VARCHAR(20)",
        date_format="%d/%m/%Y %H:%M",
        uri="postgresql://u:p@h/db",
    )
    mocker.patch.object(PostgresEngineSpec, "supports_timezone_bucketing", True)
    clause = table._grain_bucket_range_clause(
        time_col=table.columns[0], op=FilterOperator.EQUALS, val=MARCH_8, width=DAY
    )
    template = PostgresEngineSpec.get_string_to_timestamp_template("%d/%m/%Y %H:%M")
    assert template
    parsed = template.format(col="ts")
    assert str(clause) == (
        f"{parsed} >= CAST('2026-03-08 05:00:00.000000' AS TIMESTAMP) AND "
        f"{parsed} < CAST('2026-03-09 04:00:00.000000' AS TIMESTAMP)"
    )


@query_test
@pytest.mark.parametrize("column_type", ["TIMESTAMP", "DATE"])
def test_an_inherited_period_is_aligned_by_local_days(column_type: str) -> None:
    """The week before March 30 is seven local days, one of them 23 hours long."""
    # East of UTC, where a UTC midnight on March 30 is a different local time.
    table = _table("Europe/London", column_type=column_type)
    zone = timezone.utc if column_type == "DATE" else ZoneInfo("Europe/London")
    start, previous = (
        datetime(2026, month, day, tzinfo=zone).astimezone(timezone.utc)
        for month, day in ((3, 30), (3, 23))
    )
    buckets = _SqlTimeColumn(
        values=pd.Index([]),
        index=pd.Index([]),
        display=DateColumn("ts"),
        shifted_in_sql=True,
    )
    query = QueryObject(datasource=table, columns=[AXIS])
    assert table._inherit_alignment_offset(start, previous, "P1D", buckets, query) == (
        f"{7 * 86400} seconds ago"
    )


@query_test
def test_the_deployment_default_converts_the_label(
    app: Flask, mocker: MockerFixture
) -> None:
    mocker.patch.dict(app.config, {"DATASET_TIMEZONE_DEFAULT": "America/New_York"})
    assert _where(_table(None), _on("==", MARCH_8)) == IS_MARCH_8


@query_test
def test_an_instant_selects_the_bucket_that_starts_there() -> None:
    assert _where(_table(), _on("==", "2026-03-08T05:00:00Z")) == IS_MARCH_8


@query_test
def test_a_week_labelled_by_its_last_day_is_compared_with_the_bucket(
    mocker: MockerFixture,
) -> None:
    """The label is not where the week starts."""
    grain = "P1W/1970-01-03T00:00:00Z"
    mocker.patch.dict(SqliteEngineSpec._time_grain_expressions, {grain: "WEEK({col})"})
    where = _where(_table(), {**_on("==", "2026-03-14"), "grain": grain})
    assert "LOCAL_BUCKET" in where
    assert ">=" not in where


@query_test
def test_a_date_column_is_not_moved() -> None:
    for table in (
        _table(column_type="DATE"),
        _table(column_type="VARCHAR(10)", date_format="%Y-%m-%d"),
    ):
        assert "05:00:00" not in _where(table, _on("==", MARCH_8))


def _pg(value: str) -> str:
    return f"TO_TIMESTAMP('{value}.000000', 'YYYY-MM-DD HH24:MI:SS.US')"


@query_test
@pytest.mark.parametrize(
    ("zone", "offset", "bucket", "label"),
    [
        (None, 0, "DATE_TRUNC('day', ts)", "2026-03-08 00:00:00"),
        # Shifted in SQL, so the label already matches the grouped expression.
        (
            None,
            3,
            "DATE_TRUNC('day', ts + INTERVAL '3' HOUR)",
            "2026-03-08 00:00:00",
        ),
        # A zone applied in pandas is undone on the label, and beats the offset.
        ("America/New_York", 3, "DATE_TRUNC('day', ts)", "2026-03-08 05:00:00"),
        ("Not/AZone", 0, "DATE_TRUNC('day', ts)", "2026-03-08 00:00:00"),
    ],
)
def test_flag_off_compares_the_bucket_with_the_label(
    dataset_timezone_flag: Callable[[bool], None],
    zone: str | None,
    offset: int,
    bucket: str,
    label: str,
) -> None:
    dataset_timezone_flag(False)
    table = _table(zone, offset=offset, uri="postgresql://u:p@h/db")
    assert _where(table, _on("==", MARCH_8)) == f"({bucket}) = {_pg(label)}"
    assert _where(table, _on("!=", MARCH_8)) == (
        f"({bucket}) IS NULL OR ({bucket}) != {_pg(label)}"
    )


def _compared(main: list[str], other: list[str], grain: str, offset: str) -> list[Any]:
    """Join a comparison period to the main one, both already labelled locally."""
    frame = pd.DataFrame({"ts": pd.to_datetime(main), "ct": range(len(main))})
    shifted = pd.DataFrame({"ts": pd.to_datetime(other), "previous": [10, 20]})
    joined = _table().join_offset_dfs(
        frame, {offset: shifted}, grain, ["ts"], x_axis_label="ts"
    )
    return joined["previous"].tolist()


@query_test
def test_a_day_comparison_joins_on_local_labels_across_dst() -> None:
    assert _compared(
        ["2026-03-08", "2026-03-09"], ["2026-03-07", "2026-03-08"], "P1D", "1 day ago"
    ) == [10, 20]


@query_test
def test_an_hour_comparison_across_the_skipped_hour() -> None:
    """02:00 does not exist, so an hour before 03:00 is 01:00."""
    assert _compared(
        ["2026-03-08 01:00", "2026-03-08 03:00"],
        ["2026-03-08 00:00", "2026-03-08 01:00"],
        "PT1H",
        "1 hour ago",
    ) == [10, 20]
