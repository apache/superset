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
"""Tests for ``extras.exclude_incomplete_period``.

The queries run on SQLite, so the assertions are about the periods a chart gets
and not about the shape of the SQL.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Any

import pandas as pd
import pytest
from freezegun import freeze_time
from pytest_mock import MockerFixture
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

from superset.common import query_object as query_object_module
from superset.common.query_object import QueryObject
from superset.connectors.sqla.models import SqlaTable, TableColumn
from superset.models.core import Database
from superset.superset_typing import AdhocColumn, AdhocMetric
from superset.utils import json
from superset.utils.core import QueryObjectFilterClause

# A Wednesday in the middle of a month, a quarter and a year.
NOW = "2026-11-18 15:30:00"

COUNT: AdhocMetric = {
    "expressionType": "SQL",
    "sqlExpression": "COUNT(*)",
    "label": "ct",
}
TOTAL: AdhocMetric = {
    "expressionType": "SQL",
    "sqlExpression": "SUM(val)",
    "label": "total",
}

MakeTable = Callable[..., SqlaTable]


@pytest.fixture
def make_table(mocker: MockerFixture) -> Iterator[MakeTable]:
    """Build a dataset over a real SQLite table with the given rows."""
    mocker.patch(
        "superset.connectors.sqla.models.security_manager.get_guest_rls_filters",
        return_value=[],
    )
    mocker.patch(
        "superset.connectors.sqla.models.security_manager.is_guest_user",
        return_value=False,
    )
    engines = []

    def make(
        rows: list[Any],
        column_type: str = "TIMESTAMP",
        offset: int = 0,
        extra: dict[str, Any] | None = None,
        python_date_format: str | None = None,
    ) -> SqlaTable:
        engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        engines.append(engine)
        connection = engine.raw_connection()
        connection.execute(
            f"CREATE TABLE events (ts {column_type}, name TEXT, val INTEGER)"
        )
        connection.executemany(
            "INSERT INTO events VALUES (?, ?, ?)",
            [row if isinstance(row, tuple) else (row, "a", 1) for row in rows],
        )
        connection.commit()

        @contextmanager
        def get_sqla_engine(
            catalog: str | None = None, schema: str | None = None, **kwargs: Any
        ) -> Iterator[Any]:
            yield engine

        database = Database(database_name="db", sqlalchemy_uri="sqlite://")
        mocker.patch.object(database, "get_sqla_engine", new=get_sqla_engine)
        return SqlaTable(
            database=database,
            schema=None,
            table_name="events",
            main_dttm_col="ts",
            offset=offset,
            extra=json.dumps(extra) if extra else None,
            columns=[
                TableColumn(
                    column_name="ts",
                    is_dttm=True,
                    type=column_type,
                    python_date_format=python_date_format,
                ),
                TableColumn(column_name="name", type="TEXT"),
                TableColumn(column_name="val", type="INTEGER"),
            ],
        )

    yield make
    for engine in engines:
        engine.dispose()


def _axis(time_grain: str | None, expression: str = "ts") -> AdhocColumn:
    return {
        "columnType": "BASE_AXIS",
        "isColumnReference": expression == "ts",
        "label": expression,
        "sqlExpression": expression,
        "timeGrain": time_grain,
    }


def _periods(
    table: SqlaTable,
    time_grain: str | None,
    exclude: bool = True,
    expression: str = "ts",
    **kwargs: Any,
) -> list[str]:
    """The dates on the chart's time axis."""
    extras: dict[str, Any] = {"time_grain_sqla": time_grain}
    if exclude:
        extras["exclude_incomplete_period"] = True
    query_object = QueryObject(
        **{
            "datasource": table,
            "metrics": [COUNT],
            "columns": [_axis(time_grain, expression)],
            "extras": extras,
            "row_limit": 1000,
            **kwargs,
        }
    )
    df = table.get_query_result(query_object).df
    label = expression if expression in df else "__timestamp"
    return sorted(str(pd.Timestamp(value))[:16] for value in df[label])


def _hourly(start: str, end: str) -> list[str]:
    return [
        str(value) for value in pd.date_range(start, end, freq="h", inclusive="left")
    ]


@pytest.mark.parametrize(
    "time_grain,current,last_complete",
    [
        ("PT1H", "2026-11-18 15:00", "2026-11-18 14:00"),
        ("P1D", "2026-11-18 00:00", "2026-11-17 00:00"),
        # SQLite starts ``P1W`` on a Sunday, PostgreSQL on a Monday
        ("P1W", "2026-11-15 00:00", "2026-11-08 00:00"),
        ("1969-12-28T00:00:00Z/P1W", "2026-11-15 00:00", "2026-11-08 00:00"),
        ("1969-12-29T00:00:00Z/P1W", "2026-11-16 00:00", "2026-11-09 00:00"),
        # labelled with the last day of the week, which is later than the rows
        ("P1W/1970-01-03T00:00:00Z", "2026-11-21 00:00", "2026-11-14 00:00"),
        ("P1W/1970-01-04T00:00:00Z", "2026-11-22 00:00", "2026-11-15 00:00"),
        ("P1M", "2026-11-01 00:00", "2026-10-01 00:00"),
        ("P3M", "2026-10-01 00:00", "2026-07-01 00:00"),
        ("P1Y", "2026-01-01 00:00", "2025-01-01 00:00"),
    ],
)
@freeze_time(NOW)
def test_leaves_out_only_the_current_period(
    make_table: MakeTable, time_grain: str, current: str, last_complete: str
) -> None:
    table = make_table(_hourly("2025-06-01", "2026-11-18 15:30"))

    everything = _periods(table, time_grain, exclude=False, row_limit=20000)
    complete = _periods(table, time_grain, row_limit=20000)

    assert everything[-1] == current
    assert complete[-1] == last_complete
    assert complete == everything[:-1]


@freeze_time(NOW)
def test_leaves_out_later_periods_too(make_table: MakeTable) -> None:
    table = make_table(["2026-10-05", "2026-11-02", "2026-11-25", "2026-12-24"])

    assert _periods(table, "P1M") == ["2026-10-01 00:00"]


@freeze_time("2026-11-01 00:00:00")
def test_keeps_a_period_that_ends_right_now(make_table: MakeTable) -> None:
    table = make_table(["2026-09-30 12:00:00", "2026-10-31 23:59:59"])

    assert _periods(table, "P1M") == ["2026-09-01 00:00", "2026-10-01 00:00"]


@freeze_time(NOW)
def test_has_no_effect_without_a_time_grain(make_table: MakeTable) -> None:
    table = make_table(["2026-10-05 01:00:00", "2026-11-18 02:00:00"])

    assert _periods(table, None) == ["2026-10-05 01:00", "2026-11-18 02:00"]


@freeze_time(NOW)
def test_applies_within_the_time_range(make_table: MakeTable) -> None:
    table = make_table(["2026-08-05", "2026-09-05", "2026-10-05", "2026-11-05"])
    time_range: QueryObjectFilterClause = {
        "col": "ts",
        "op": "TEMPORAL_RANGE",
        "val": "2026-09-01 : 2026-12-01",
    }

    assert _periods(table, "P1M", filters=[time_range]) == [
        "2026-09-01 00:00",
        "2026-10-01 00:00",
    ]


@freeze_time(NOW)
def test_applies_to_a_chart_with_a_time_column(make_table: MakeTable) -> None:
    """The shape of charts that have a time column instead of an x-axis."""
    table = make_table(["2026-09-05", "2026-10-05", "2026-11-05"])

    assert _periods(table, "P1M", columns=[], granularity="ts", is_timeseries=True) == [
        "2026-09-01 00:00",
        "2026-10-01 00:00",
    ]


@pytest.mark.parametrize(
    "column_type,python_date_format,convert",
    [
        ("DATE", None, lambda day: day.strftime("%Y-%m-%d")),
        ("TEXT", "%Y-%m-%d", lambda day: day.strftime("%Y-%m-%d")),
        (
            "INTEGER",
            "epoch_s",
            lambda day: int((day - datetime(1970, 1, 1)).total_seconds()),
        ),
        (
            "INTEGER",
            "epoch_ms",
            lambda day: int((day - datetime(1970, 1, 1)).total_seconds()) * 1000,
        ),
    ],
)
@freeze_time(NOW)
def test_applies_to_dates_text_and_epochs(
    make_table: MakeTable,
    column_type: str,
    python_date_format: str | None,
    convert: Callable[[datetime], Any],
) -> None:
    days = [datetime(2026, 9, 5), datetime(2026, 10, 31), datetime(2026, 11, 1)]
    table = make_table(
        [convert(day) for day in days],
        column_type=column_type,
        python_date_format=python_date_format,
    )

    assert _periods(table, "P1M", exclude=False)[-1] == "2026-11-01 00:00"
    assert _periods(table, "P1M") == ["2026-09-01 00:00", "2026-10-01 00:00"]


@freeze_time(NOW)
def test_applies_to_a_custom_sql_axis(
    make_table: MakeTable, mocker: MockerFixture
) -> None:
    table = make_table(["2026-09-05", "2026-10-05", "2026-11-05"])
    expression = "DATETIME(ts, '+1 hours')"
    mocker.patch.object(
        SqlaTable,
        "_probe_adhoc_column",
        return_value=[{"is_dttm": True, "type": "TIMESTAMP", "type_generic": 2}],
    )

    assert _periods(table, "P1M", expression=expression) == [
        "2026-09-01 00:00",
        "2026-10-01 00:00",
    ]


@pytest.mark.parametrize("now", ["2026-11-01 01:00:00", "2026-11-01 03:00:00"])
def test_agrees_with_the_axis_about_the_hour_offset(
    make_table: MakeTable, now: str
) -> None:
    """With a dataset offset the rows are shifted before they are truncated.

    The current time is on the shifted clock, like the "now" of a relative time
    range, so 22:30 stored is 00:30 shown and belongs to November.
    """
    table = make_table(
        ["2026-09-05 12:00:00", "2026-10-31 21:30:00", "2026-10-31 22:30:00"],
        offset=2,
    )

    with freeze_time(now):
        assert _periods(table, "P1M", exclude=False)[-1] == "2026-11-01 00:00"
        assert _periods(table, "P1M") == ["2026-09-01 00:00", "2026-10-01 00:00"]


@pytest.mark.parametrize("dataset_timezone", [None, "Asia/Tokyo", "America/New_York"])
@freeze_time("2026-11-18 23:30:00")
def test_agrees_with_the_axis_about_the_dataset_timezone(
    make_table: MakeTable, dataset_timezone: str | None
) -> None:
    """
    A dataset timezone changes the clock and the bounds, not the axis.

    It is 08:30 on the 19th in Tokyo, but the axis truncates the stored UTC value,
    so the day being filled is still the 18th.
    """
    table = make_table(
        ["2026-11-17 03:00:00", "2026-11-18 03:00:00", "2026-11-18 23:10:00"],
        extra={"timezone": dataset_timezone} if dataset_timezone else None,
    )

    everything = _periods(table, "P1D", exclude=False)
    assert len(everything) == 2
    assert _periods(table, "P1D") == everything[:1]


@freeze_time(NOW)
def test_ranks_the_series_by_the_periods_shown(make_table: MakeTable) -> None:
    """A series that is only big in the unfinished month is not a top series."""
    table = make_table(
        [
            ("2026-10-05", "steady", 10),
            ("2026-10-05", "new", 1),
            ("2026-11-05", "new", 1000),
        ]
    )

    def top_series(exclude: bool) -> set[str]:
        query_object = QueryObject(
            datasource=table,
            metrics=[TOTAL],
            columns=[_axis("P1M"), "name"],
            series_columns=["name"],
            series_limit=1,
            extras={
                "time_grain_sqla": "P1M",
                "exclude_incomplete_period": exclude,
            },
            row_limit=100,
        )
        return set(table.get_query_result(query_object).df["name"])

    assert top_series(exclude=False) == {"new"}
    assert top_series(exclude=True) == {"steady"}


@freeze_time(NOW)
def test_query_without_an_axis_uses_the_named_column(make_table: MakeTable) -> None:
    """The overall value of a Big Number covers the periods of its trendline."""
    table = make_table([("2026-10-05", "a", 10), ("2026-11-05", "a", 1000)])

    def overall(**extras: Any) -> int:
        query_object = QueryObject(
            datasource=table,
            metrics=[TOTAL],
            columns=[],
            is_timeseries=False,
            extras={
                "time_grain_sqla": "P1M",
                "exclude_incomplete_period": True,
                **extras,
            },
            row_limit=100,
        )
        return int(table.get_query_result(query_object).df["total"][0])

    assert overall(incomplete_period_column="ts") == 10
    # Anything but the name of a dataset column is ignored, above all SQL.
    assert overall() == 1010
    assert overall(incomplete_period_column="(SELECT ts FROM events)") == 1010


@freeze_time(NOW)
def test_time_comparison_keeps_the_complete_periods(make_table: MakeTable) -> None:
    table = make_table(
        ["2025-10-05", "2025-11-05", "2026-09-05", "2026-10-05", "2026-11-05"]
    )
    time_range: QueryObjectFilterClause = {
        "col": "ts",
        "op": "TEMPORAL_RANGE",
        "val": "2026-09-01 : 2026-12-01",
    }
    query_object = QueryObject(
        datasource=table,
        metrics=[COUNT],
        columns=[_axis("P1M")],
        filters=[time_range],
        from_dttm=datetime(2026, 9, 1),
        to_dttm=datetime(2026, 12, 1),
        time_offsets=["1 year ago"],
        extras={"time_grain_sqla": "P1M", "exclude_incomplete_period": True},
        row_limit=100,
    )

    df = table.get_query_result(query_object).df
    compared = table.processing_time_offsets(df, query_object)["df"]

    assert [str(value)[:10] for value in compared["ts"]] == ["2026-09-01", "2026-10-01"]
    assert compared["ct__1 year ago"].fillna(0).tolist() == [0, 1]


@pytest.mark.parametrize(
    "time_grain,rule,rows,last",
    [
        ("P1M", "1MS", ["2026-08-01"], "2026-10-01"),
        ("P1D", "1D", ["2026-11-10"], "2026-11-17"),
        ("P1W", "1W-MON", ["2026-10-26"], "2026-11-09"),
        ("P1W", "7D", ["2026-10-26"], "2026-11-09"),
        ("P1W/1970-01-03T00:00:00Z", "1W-SAT", ["2026-10-31"], "2026-11-14"),
    ],
)
@freeze_time(NOW)
def test_filling_the_time_range_does_not_add_the_period_again(
    time_grain: str, rule: str, rows: list[str], last: str
) -> None:
    def last_date(exclude: bool) -> str:
        query_object = QueryObject(
            columns=[_axis(time_grain)],
            extras={
                "time_grain_sqla": time_grain,
                "exclude_incomplete_period": exclude,
            },
            from_dttm=pd.Timestamp(rows[0]).to_pydatetime(),
            to_dttm=datetime(2026, 12, 1),
            post_processing=[
                {
                    "operation": "resample",
                    "options": {
                        "method": "asfreq",
                        "rule": rule,
                        "fill_value": 0,
                        "fill_time_range": True,
                    },
                }
            ],
        )
        df = pd.DataFrame(index=pd.to_datetime(rows), data={"y": [1.0]})
        return str(query_object.exec_post_processing(df).index[-1])[:10]

    assert last_date(exclude=False) > last
    assert last_date(exclude=True) == last


@pytest.mark.parametrize("server_utc_offset", [0, 5.5, -8])
@pytest.mark.parametrize("dataset_offset", [0, 2])
@pytest.mark.parametrize("index_timezone", ["UTC", "Asia/Tokyo"])
def test_filling_an_aware_axis_stops_where_the_filter_does(
    make_table: MakeTable,
    monkeypatch: pytest.MonkeyPatch,
    server_utc_offset: float,
    dataset_offset: int,
    index_timezone: str,
) -> None:
    """
    Explicit UTC offsets in the time range give a time zone aware axis.

    The filter and the padding have to agree about the current hour there too,
    whatever the clock of the server and the offset of the dataset are.
    """
    rows = [str(hour) for hour in pd.date_range("2026-11-17", "2026-11-20", freq="h")]
    table = make_table(rows, offset=dataset_offset)

    with freeze_time(NOW, tz_offset=server_utc_offset):

        class ServerClock(query_object_module.datetime):
            """freezegun shifts aware times by ``tz_offset`` too; a clock doesn't."""

            @classmethod
            def now(cls, tz: tzinfo | None = None) -> Any:
                now = super().now(tz)
                return now - timedelta(hours=server_utc_offset) if tz else now

        monkeypatch.setattr(query_object_module, "datetime", ServerClock)
        last_queried = pd.Timestamp(_periods(table, "PT1H")[-1], tz="UTC")
        query_object = QueryObject(
            datasource=table,
            columns=[_axis("PT1H")],
            extras={"time_grain_sqla": "PT1H", "exclude_incomplete_period": True},
            to_dttm=datetime(2026, 11, 25, tzinfo=timezone.utc),
            post_processing=[
                {
                    "operation": "resample",
                    "options": {
                        "method": "asfreq",
                        "rule": "1h",
                        "fill_value": 0,
                        "fill_time_range": True,
                    },
                }
            ],
        )
        # the series has no rows for the last few hours
        index = pd.DatetimeIndex([last_queried - pd.Timedelta(hours=6)])
        df = pd.DataFrame(index=index.tz_convert(index_timezone), data={"y": [1.0]})
        filled = query_object.exec_post_processing(df)

    assert filled.index[-1] == last_queried


@freeze_time(NOW)
def test_filling_respects_an_earlier_end_and_unknown_grains() -> None:
    query_object = QueryObject(
        extras={"time_grain_sqla": "P1M", "exclude_incomplete_period": True}
    )
    df = pd.DataFrame(index=pd.to_datetime(["2026-08-01"]), data={"y": [1.0]})
    end = datetime(2026, 9, 1)

    assert query_object._last_complete_period_bound(end, df) == end
    assert query_object._last_complete_period_bound(None, df) is None

    query_object.extras["time_grain_sqla"] = "P2M"
    assert query_object._last_complete_period_bound(end, df) is None

    query_object.extras["time_grain_sqla"] = None
    later = end + timedelta(days=365)
    assert query_object._last_complete_period_bound(later, df) == later
