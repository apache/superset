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
"""Time range bounds convert once, and labels bucketed in SQL are left alone."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any, cast

import pandas as pd
import pytest
from flask import Flask
from freezegun import freeze_time
from pytest_mock import MockerFixture

from superset.common.query_object import QueryObject
from superset.connectors.sqla.models import SqlaTable, TableColumn
from superset.models.core import Database
from superset.time_range_limits.enforcement import _filter_range
from superset.utils.core import DTTM_ALIAS

pytestmark = pytest.mark.usefixtures(
    "app_context", "dataset_timezone_flag", "sqlite_supports_timezone_bucketing"
)

AXIS: Any = {
    "label": "ts",
    "sqlExpression": "ts",
    "isColumnReference": True,
    "columnType": "BASE_AXIS",
    "timeGrain": "P1D",
}
COUNT: Any = {"expressionType": "SQL", "sqlExpression": "COUNT(*)", "label": "ct"}
BUCKET = "LOCAL_BUCKET('P1D', ts, 'America/New_York')"

# 25 hours long in New York.
FALL_BACK = (datetime(2026, 11, 1), datetime(2026, 11, 2))
FALL_BACK_UTC = (datetime(2026, 11, 1, 4), datetime(2026, 11, 2, 5))


def _table(zone: str | None = "America/New_York", offset: int = 0) -> SqlaTable:
    return SqlaTable(
        table_name="events",
        columns=[
            TableColumn(column_name="ts", is_dttm=True, type="TIMESTAMP"),
            TableColumn(column_name="other", is_dttm=True, type="TIMESTAMP"),
            TableColumn(column_name="v", type="INTEGER"),
        ],
        main_dttm_col="ts",
        database=Database(database_name="db", sqlalchemy_uri="sqlite://"),
        extra=None if zone is None else '{"timezone": "%s"}' % zone,
        offset=offset,
    )


def _bounds(table: SqlaTable) -> tuple[datetime | None, datetime | None]:
    return table.adjust_time_bounds(*FALL_BACK, table.columns[0])


def test_each_bound_is_converted_on_its_own() -> None:
    assert _bounds(_table()) == FALL_BACK_UTC


def test_the_deployment_default_converts_bounds(
    app: Flask, mocker: MockerFixture, dataset_timezone_flag: Callable[[bool], None]
) -> None:
    mocker.patch.dict(app.config, {"DATASET_TIMEZONE_DEFAULT": "America/New_York"})
    assert _bounds(_table(None)) == FALL_BACK_UTC
    dataset_timezone_flag(False)
    assert _bounds(_table(None)) == FALL_BACK


@pytest.mark.parametrize("name", ["America", "Etc", "America/Argentina", "Nope"])
def test_an_unusable_zone_name_falls_back_to_the_offset(name: str) -> None:
    """``America`` is a directory of the tz database, which raises ``OSError``."""
    assert _bounds(_table(name)) == FALL_BACK
    assert _bounds(_table(name, offset=3)) == (
        datetime(2026, 10, 31, 21),
        datetime(2026, 11, 1, 21),
    )


def _query(table: SqlaTable, **kwargs: Any) -> QueryObject:
    return QueryObject(
        **{
            "datasource": table,
            "metrics": [COUNT],
            "columns": [AXIS],
            "is_timeseries": False,
            "row_limit": 10,
            **kwargs,
        }
    )


@pytest.mark.parametrize(
    ("in_sql", "expected"), [(True, "2026-11-01 04:00"), (False, "2026-11-01 00:00")]
)
def test_a_label_bucketed_in_sql_is_not_converted_again(
    in_sql: bool, expected: str
) -> None:
    table = _table(offset=5)
    frame = pd.DataFrame({"ts": pd.to_datetime(["2026-11-01 04:00"]), "ct": [1]})
    result = table.normalize_df(
        frame, _query(table), sql_shifted_temporal_labels={"ts"} if in_sql else set()
    )
    assert list(result["ts"]) == [pd.Timestamp(expected)]


def test_the_legacy_time_column_is_not_converted_again() -> None:
    table = _table()
    query = _query(table, columns=[], granularity="ts", is_timeseries=True)
    frame = pd.DataFrame({DTTM_ALIAS: pd.to_datetime(["2026-11-01"]), "ct": [1]})
    result = table.normalize_df(frame, query, sql_shifted_temporal_labels={DTTM_ALIAS})
    assert list(result[DTTM_ALIAS]) == [pd.Timestamp("2026-11-01")]


def test_a_zone_replaces_the_offset_on_every_temporal_column(
    dataset_timezone_flag: Callable[[bool], None],
) -> None:
    table = _table(offset=5)
    query = _query(table, columns=[])
    frame = pd.DataFrame({"other": pd.to_datetime(["2026-11-01 04:00"])})
    assert table._offset_only_dttm_cols(frame, query, set()) == []
    dataset_timezone_flag(False)
    assert len(table._offset_only_dttm_cols(frame, query, set())) == 1


def test_totals_use_the_same_window_and_subtotals_the_same_bucket() -> None:
    table = _table()
    window = [{"col": "ts", "op": "TEMPORAL_RANGE", "val": "2026-11-01 : 2026-11-02"}]
    where = "ts >= '2026-11-01 04:00:00' AND ts < '2026-11-02 05:00:00'"

    rows = table.get_query_str(_query(table, filters=window).to_dict())
    totals = table.get_query_str(_query(table, filters=window, columns=[]).to_dict())
    assert BUCKET in rows
    assert BUCKET not in totals
    for sql in (rows, totals):
        # The filter converts its bounds and leaves the column bare.
        assert where in sql


@freeze_time("2026-11-02 03:00:00")
def test_time_range_limits_measure_the_window_the_query_runs() -> None:
    """It is still the 1st in New York."""
    assert _filter_range("today : tomorrow", {}, _table()) == FALL_BACK


def test_a_date_whose_midnight_is_skipped_is_not_dropped(
    dataset_timezone_flag: Any,
) -> None:
    """Clocks in Santiago go from 23:59 on September 5 to 01:00 on September 6."""

    table = _table("America/Santiago")
    table.columns[0].type = "DATE"

    def bound(day: int, hour: int = 0) -> datetime | None:
        start = datetime(2026, 9, day, hour)
        since, until = table.adjust_time_bounds(start, start, table.columns[0])
        assert since == until
        return since

    assert bound(6, 1) == datetime(2026, 9, 6)
    assert bound(7) == datetime(2026, 9, 7)
    assert bound(7, 1) == datetime(2026, 9, 7, 1)
    dataset_timezone_flag(False)
    assert bound(6, 1) == datetime(2026, 9, 6, 1)


def test_a_listed_bucket_is_one_time_with_the_flag_off(
    dataset_timezone_flag: Any,
) -> None:
    """Clocks in New York show 01:00 on November 1 twice. Only the first is selected."""
    dataset_timezone_flag(False)
    table = _table()
    label = pd.Timestamp("2026-11-01 01:00")
    sql = table.get_query_str(
        cast(
            Any,
            {
                "columns": ["ts"],
                "metrics": [],
                "granularity": None,
                "is_timeseries": False,
                "from_dttm": None,
                "to_dttm": None,
                "filter": [
                    {
                        "col": "ts",
                        "op": "IN",
                        "val": [label.value // 10**6],
                        "grain": "PT1H",
                    }
                ],
            },
        )
    )
    assert "05:00:00" in sql
    assert "06:00:00" not in sql


@pytest.mark.parametrize(
    ("zone", "column_type"), [("UTC", "DATETIME"), ("America/New_York", "DATE")]
)
def test_a_clicked_bucket_does_not_undo_an_offset_that_a_zone_replaced(
    zone: str, column_type: str
) -> None:
    """These two work on every engine, also without support for time zones."""
    table = _table(zone, offset=3)
    table.columns[0].type = column_type
    table.database = Database(database_name="db", sqlalchemy_uri="mysql://h/db")
    label = pd.Timestamp("2026-01-15")
    clicked: Any = {
        "col": "ts",
        "op": "IN",
        "val": [label.value // 10**6],
        "grain": "P1D",
    }
    query = QueryObject(
        datasource=table, metrics=[COUNT], columns=[AXIS], filters=[clicked]
    )
    where = table.get_query_str(query.to_dict()).split("WHERE")[1].split("GROUP")[0]
    assert "2026-01-15" in where
    assert "2026-01-14" not in where


def test_an_inherited_period_ignores_an_offset_that_a_zone_replaced() -> None:
    buckets: Any = SimpleNamespace(shifted_in_sql=True)
    table = _table("UTC", offset=14)
    query = QueryObject(datasource=table, columns=[AXIS])
    start = datetime(2026, 3, 9, 8, tzinfo=timezone.utc)
    previous = datetime(2026, 3, 6, 12, tzinfo=timezone.utc)
    assert table._inherit_alignment_offset(start, previous, "P1D", buckets, query) == (
        f"{3 * 86400} seconds ago"
    )
