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
"""A dataset time zone reaches the time-grain expression, or the query is refused."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import pytest
from flask import Flask
from pytest_mock import MockerFixture
from sqlalchemy import table as sa_table
from sqlalchemy.engine.default import DefaultDialect

from superset.common.query_object import QueryObject
from superset.connectors.sqla.models import SqlaTable, TableColumn
from superset.db_engine_specs.sqlite import SqliteEngineSpec
from superset.exceptions import QueryObjectValidationError
from superset.models.core import Database

pytestmark = pytest.mark.usefixtures(
    "app_context", "dataset_timezone_flag", "sqlite_supports_timezone_bucketing"
)

ZONED = "sqlite://"
UNSUPPORTED = "mysql://u:p@h/db"
BUCKET = "LOCAL_BUCKET('P1D', ts, 'Europe/Berlin')"


def _table(
    uri: str = ZONED,
    zone: str | None = "Europe/Berlin",
    offset: int = 0,
    column_type: str = "TIMESTAMP",
) -> SqlaTable:
    return SqlaTable(
        table_name="t",
        database=Database(database_name="d", sqlalchemy_uri=uri),
        columns=[TableColumn(column_name="ts", type=column_type, is_dttm=True)],
        offset=offset,
        extra=None if zone is None else '{"timezone": "%s"}' % zone,
    )


def _physical(table: SqlaTable, grain: str | None = "P1D") -> tuple[str, set[str]]:
    labels: set[str] = set()
    expression = table.columns[0].get_timestamp_expression(
        grain,
        label="x",
        apply_dataset_offset=True,
        sql_shifted_temporal_labels=labels,
    )
    return _compile(expression), labels


def _adhoc(table: SqlaTable, mocker: MockerFixture) -> tuple[str, set[str]]:
    """The same axis written as an adhoc expression, with its type probed."""
    probed = [{"is_dttm": True, "type": "TIMESTAMP", "type_generic": None}]
    mocker.patch.object(SqlaTable, "_probe_adhoc_column", return_value=probed)
    mocker.patch.object(
        SqlaTable, "get_from_clause", return_value=(sa_table("t"), None)
    )
    mocker.patch.object(Database, "compile_sqla_query", return_value="select 1")
    labels: set[str] = set()
    expression, _ = table.adhoc_column_to_sqla(
        {
            "label": "x",
            "sqlExpression": "ts",
            "columnType": "BASE_AXIS",
            "timeGrain": "P1D",
        },
        apply_dataset_offset=True,
        sql_shifted_temporal_labels=labels,
    )
    return _compile(expression), labels


def _compile(expression: Any) -> str:
    return str(
        expression.compile(
            dialect=DefaultDialect(), compile_kwargs={"literal_binds": True}
        )
    )


def test_the_zone_replaces_the_offset_and_the_label_is_local(
    mocker: MockerFixture,
) -> None:
    """Without the label in the set, pandas would convert the bucket again."""
    mocker.patch.object(SqliteEngineSpec, "supports_temporal_column_shift", True)
    assert _physical(_table(offset=5)) == (BUCKET, {"x"})


def test_an_adhoc_axis_is_bucketed_like_a_physical_column(
    mocker: MockerFixture,
) -> None:
    assert _adhoc(_table(), mocker) == (BUCKET, {"x"})


def test_an_unsupported_engine_is_refused(mocker: MockerFixture) -> None:
    table = _table(UNSUPPORTED)
    with pytest.raises(QueryObjectValidationError) as physical:
        _physical(table)
    with pytest.raises(QueryObjectValidationError) as adhoc:
        _adhoc(table, mocker)
    for message in (str(physical.value), str(adhoc.value)):
        assert "Europe/Berlin" in message
        assert "MySQL" in message
        assert "Remove the time zone of this dataset" in message


def test_an_inherited_zone_has_no_effect_on_an_unsupported_engine(
    app: Flask, mocker: MockerFixture
) -> None:
    """Local days selected in UTC buckets would leave partial ones at both ends."""

    def everything() -> tuple[Any, ...]:
        table = _table(UNSUPPORTED, zone=None, offset=2)
        (column,) = table.columns
        week = (datetime(2026, 3, 2), datetime(2026, 3, 9))
        ranges = [
            _compile(table.get_time_filter(column, *week, grain))
            for grain in (None, "P1D")
        ]
        return _physical(table), ranges, table.temporal_semantics

    plain = everything()
    mocker.patch.dict(app.config, {"DATASET_TIMEZONE_DEFAULT": "America/New_York"})
    assert everything() == plain


def _hourly_sql(zone: str, time_range: str, grain: str = "PT1H", **column: Any) -> str:
    table = _table(zone=zone)
    for name, value in column.items():
        setattr(table.columns[0], name, value)
    axis: Any = {
        "label": "x",
        "sqlExpression": "ts",
        "isColumnReference": True,
        "columnType": "BASE_AXIS",
        "timeGrain": grain,
    }
    query = QueryObject(
        datasource=table,
        columns=[axis],
        filters=[{"col": "ts", "op": "TEMPORAL_RANGE", "val": time_range}],
        is_timeseries=False,
    )
    return table.get_query_str(query.to_dict())


@pytest.mark.parametrize("grain", ["PT1S", "PT0.5H", "PT30M", "PT1H"])
@pytest.mark.parametrize(
    "time_range",
    ["2026-10-31 : 2026-11-02", "2026-11-01T01:30:00 : ", " : 2026-11-02", "No filter"],
)
def test_hours_that_would_be_merged_are_refused(grain: str, time_range: str) -> None:
    """05:30Z and 06:30Z on 2026-11-01 are both 01:30 in New York."""
    with pytest.raises(QueryObjectValidationError, match="Cannot group ts by an hour"):
        _hourly_sql("America/New_York", time_range, grain)


@pytest.mark.parametrize(
    ("zone", "time_range", "grain"),
    [
        ("America/New_York", "2026-03-01 : 2026-11-01", "PT1H"),
        ("America/New_York", "2026-11-02 : 2027-11-07", "PT1H"),
        # Ends in the first pass, or starts in the second.
        ("America/New_York", "2026-10-31 : 2026-11-01T01:59:00", "PT1H"),
        ("America/New_York", "2026-11-01T01:00:00-05:00 : 2026-11-02", "PT1H"),
        ("America/New_York", "No filter", "PT6H"),
        ("America/New_York", "No filter", "1969-12-28T00:00:00Z/P1W"),
        ("America/Sao_Paulo", "2020-01-01 : ", "PT1H"),  # stopped in 2019
        ("Asia/Shanghai", "No filter", "PT1H"),  # changed its clocks until 1991
        ("UTC", "No filter", "PT1H"),
    ],
)
def test_other_ranges_grains_and_zones_are_bucketed(
    zone: str, time_range: str, grain: str
) -> None:
    assert f"LOCAL_BUCKET('{grain}'" in _hourly_sql(zone, time_range, grain)


def test_an_axis_that_is_not_bucketed_is_not_refused() -> None:
    assert _hourly_sql("America/New_York", "No filter", type="DATE")
    assert _hourly_sql("America/New_York", "No filter", type="TEXT", is_dttm=False)


def test_a_legacy_time_series_is_refused_by_its_own_range() -> None:
    table = _table(zone="America/New_York")
    query: Any = {
        "granularity": "ts",
        "is_timeseries": True,
        "columns": [],
        "metrics": [{"expressionType": "SQL", "sqlExpression": "1", "label": "m"}],
        "extras": {"time_grain_sqla": "PT1H"},
        "from_dttm": datetime(2026, 10, 1),
        "to_dttm": datetime(2026, 10, 2),
    }
    assert "LOCAL_BUCKET" in str(table.get_sqla_query(**query).sqla_query)
    with pytest.raises(QueryObjectValidationError, match="counted as one"):
        table.get_sqla_query(**{**query, "to_dttm": datetime(2026, 11, 2)})


def test_a_filter_on_local_buckets_is_refused() -> None:
    """Its bounds are in UTC, so it would keep the bucket of the next day."""
    day = (datetime(2026, 11, 1), datetime(2026, 11, 2))
    table = _table()
    with pytest.raises(QueryObjectValidationError, match="time bucket"):
        table.get_time_filter(table.columns[0], *day, "P1D")
    clicked: Any = {"col": "ts", "op": "IN", "val": [0], "grain": "P1D"}
    query = QueryObject(datasource=table, columns=["ts"], filters=[clicked])
    with pytest.raises(QueryObjectValidationError, match="time bucket"):
        table.get_query_str(query.to_dict())
    dates = _table(column_type="DATE")
    assert dates.get_time_filter(dates.columns[0], *day, "P1D") is not None


@pytest.mark.parametrize(
    ("zone", "column_type", "grain"),
    [
        ("Europe/Berlin", "DATE", "P1D"),  # a zone does not move a date
        ("Europe/Berlin", "TIMESTAMP", None),  # nothing is bucketed
    ],
)
@pytest.mark.parametrize("uri", [ZONED, UNSUPPORTED])
def test_the_plain_expression_is_used_when_no_conversion_is_needed(
    uri: str, zone: str, column_type: str, grain: str | None
) -> None:
    zoned, _ = _physical(_table(uri, zone, column_type=column_type), grain)
    plain, _ = _physical(_table(uri, None, column_type=column_type), grain)
    assert zoned == plain


def test_utc_is_named_where_supported_and_needs_no_support_elsewhere() -> None:
    """Truncating a zone-aware column would follow the session time zone."""
    assert _physical(_table(zone="UTC")) == (
        BUCKET.replace("Europe/Berlin", "UTC"),
        {"x"},
    )
    unsupported, _ = _physical(_table(UNSUPPORTED, "UTC"))
    assert unsupported == _physical(_table(UNSUPPORTED, None))[0]


@pytest.mark.parametrize(
    ("attributes", "grain", "is_final"),
    [
        ({"expression": "coalesce(a, b)"}, None, False),
        ({"python_date_format": "epoch_s", "type": "BIGINT"}, None, False),
        ({"expression": "coalesce(a, b)"}, "P1D", True),
        ({"expression": "date(a)", "type": "DATE"}, None, True),
        ({"type": None}, "P1D", True),
    ],
)
def test_only_a_converted_label_is_marked_as_local(
    attributes: dict[str, Any], grain: str | None, is_final: bool
) -> None:
    """Without a grain the value is still UTC, so pandas must convert it."""
    table = _table()
    for name, value in attributes.items():
        setattr(table.columns[0], name, value)
    assert _physical(table, grain)[1] == ({"x"} if is_final else set())


@pytest.mark.parametrize("offset", [0, 3])
def test_flag_off_keeps_the_offset_and_ignores_the_zone(
    dataset_timezone_flag: Any, offset: int
) -> None:
    dataset_timezone_flag(False)
    uri = "postgresql://u:p@h/db"
    shifted = "ts + INTERVAL '3' HOUR" if offset else "ts"
    assert _physical(_table(uri, None, offset)) == (
        f"DATE_TRUNC('day', {shifted})",
        {"x"} if offset else set(),
    )
    # A dataset zone is applied in pandas instead, so nothing is shifted in SQL.
    assert _physical(_table(uri, "Europe/Berlin", offset)) == (
        "DATE_TRUNC('day', ts)",
        set(),
    )


@pytest.mark.parametrize("uri", [ZONED, UNSUPPORTED])
def test_text_dates_are_not_moved(uri: str, dataset_timezone_flag: Any) -> None:
    """``2026-03-08`` kept as text is a date, like a ``DATE`` column."""
    zoned = _table(uri, column_type="VARCHAR(10)")
    zoned.columns[0].python_date_format = "%Y-%m-%d"
    assert "Europe/Berlin" not in _physical(zoned)[0]
    assert zoned._is_date_only_column("ts")
    midnight = datetime(2026, 3, 8)
    assert zoned.adjust_time_bounds(midnight, None, zoned.columns[0]) == (
        midnight,
        None,
    )

    dataset_timezone_flag(False)
    assert not zoned._is_date_only_column("ts")
    assert zoned.adjust_time_bounds(midnight, None, zoned.columns[0])[0] != midnight
