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
"""Time zone bucketing on Impala."""

from typing import Any
from unittest.mock import patch

import pytest
from flask import current_app
from sqlalchemy import column, types
from sqlalchemy.engine.default import DefaultDialect

from superset.connectors.sqla.models import SqlaTable, TableColumn
from superset.constants import TimeGrain
from superset.db_engine_specs.impala import ImpalaEngineSpec as spec  # noqa: N813
from superset.exceptions import QueryObjectValidationError
from superset.models.core import Database

LOCAL = "FROM_UTC_TIMESTAMP(ts, 'America/New_York')"
NAIVE = column("ts", types.DateTime())


def _sql(
    col: Any = NAIVE,
    grain: str | None = TimeGrain.DAY,
    zone: Any = "America/New_York",
    pdf: str | None = None,
) -> str:
    return str(spec.get_timezone_timestamp_expr(col, pdf, grain, zone))


@pytest.mark.parametrize(
    "grain,expected",
    [
        (TimeGrain.MINUTE, f"TRUNC({LOCAL}, 'MI')"),
        (TimeGrain.HOUR, f"TRUNC({LOCAL}, 'HH')"),
        (TimeGrain.DAY, f"TRUNC({LOCAL}, 'DD')"),
        (TimeGrain.WEEK, f"TRUNC({LOCAL}, 'D')"),
        (TimeGrain.MONTH, f"TRUNC({LOCAL}, 'MONTH')"),
        (TimeGrain.QUARTER, f"TRUNC({LOCAL}, 'Q')"),
        (TimeGrain.YEAR, f"TRUNC({LOCAL}, 'YYYY')"),
    ],
)
def test_grain_sql(grain: str, expected: str) -> None:
    assert _sql(grain=grain) == expected


def test_every_grain_has_a_time_zone_form() -> None:
    grains = {grain for grain in spec._time_grain_expressions if grain}
    assert grains == set(spec._timezone_grains)


@pytest.mark.usefixtures("app_context")
def test_an_overridden_grain_is_used_in_a_zone_too() -> None:
    addons = {"impala": {"P1W": "SUNDAY({col})"}}
    with patch.dict(current_app.config, {"TIME_GRAIN_ADDON_EXPRESSIONS": addons}):
        assert _sql(grain="P1W") == f"SUNDAY({LOCAL})"


@pytest.mark.parametrize(
    "col,pdf,source",
    [
        (column("s", types.String()), None, "CAST(s AS TIMESTAMP)"),
        (column("e", types.Integer()), "epoch_s", "from_unixtime(e)"),
        (
            column("e", types.BigInteger()),
            "epoch_ms",
            "unix_micros_to_utc_timestamp((e) * 1000)",
        ),
        (
            column("e", types.BigInteger()),
            "epoch_us",
            "unix_micros_to_utc_timestamp(e)",
        ),
    ],
)
def test_text_and_epoch_columns_are_read_as_utc(
    col: Any, pdf: str | None, source: str
) -> None:
    expected = f"TRUNC(FROM_UTC_TIMESTAMP({source}, 'America/New_York'), 'DD')"
    assert _sql(col, pdf=pdf) == expected


@pytest.mark.parametrize(
    "col,pdf",
    [
        (column("d", types.Date()), None),
        # Midnight UTC is the previous day in New York.
        (column("s", types.String()), "%Y-%m-%d"),
        (column("s", types.String()), "%Y%m%d"),
        (column("y", types.Integer()), "%Y"),
    ],
)
def test_a_column_without_a_time_of_day_ignores_the_zone(
    col: Any, pdf: str | None
) -> None:
    plain = str(spec.get_timestamp_expr(col, pdf, TimeGrain.DAY))
    assert _sql(col, pdf=pdf) == plain
    assert "FROM_UTC_TIMESTAMP" not in plain


@pytest.mark.parametrize("grain,unit", [("PT1H", "HH"), ("PT1M", "MI")])
def test_an_instant_bucket_keeps_the_two_passes_of_an_hour_apart(
    grain: str, unit: str
) -> None:
    expression = spec.get_timezone_instant_expr(NAIVE, None, grain, "America/New_York")
    assert str(expression) == (
        f"SECONDS_SUB(TRUNC({LOCAL}, '{unit}'), "
        f"UNIX_TIMESTAMP({LOCAL}) - UNIX_TIMESTAMP(ts))"
    )
    assert isinstance(expression.type, types.DateTime)


def test_epoch_columns_can_be_grouped_without_a_zone() -> None:
    expression = spec.get_timestamp_expr(column("e"), "epoch_ms", TimeGrain.DAY)
    assert str(expression) == "TRUNC(unix_micros_to_utc_timestamp((e) * 1000), 'DD')"


def test_no_grain_or_utc_is_not_converted() -> None:
    assert _sql(grain=None) == "ts"
    assert _sql(zone="UTC") == "TRUNC(ts, 'DD')"


@pytest.mark.parametrize(
    "col,pdf,grain",
    [
        (column("n", types.Integer()), None, TimeGrain.DAY),
        (column("n"), None, TimeGrain.DAY),
        (NAIVE, None, TimeGrain.TEN_MINUTES),
    ],
)
def test_what_cannot_be_bucketed_in_a_zone_is_refused(
    col: Any, pdf: str | None, grain: str
) -> None:
    with pytest.raises(QueryObjectValidationError):
        _sql(col, grain, pdf=pdf)


@pytest.mark.parametrize(
    "zone",
    [
        "",
        "Not/AZone",
        "UTC'); DROP TABLE t; --",
        "America/New_York' OR '1'='1",
        "a\\b",
        "/etc/passwd",
        "UTC\x00",
        None,
        5,
    ],
)
def test_a_bad_zone_never_reaches_the_sql(zone: Any) -> None:
    with pytest.raises(ValueError, match="valid IANA"):
        _sql(zone=zone)


@pytest.mark.usefixtures("app_context", "dataset_timezone_flag")
def test_a_dataset_is_bucketed_in_its_zone() -> None:
    table = SqlaTable(
        table_name="events",
        database=Database(database_name="db", sqlalchemy_uri="impala://h:21050/db"),
        columns=[TableColumn(column_name="ts", is_dttm=True, type="TIMESTAMP")],
        extra='{"timezone": "America/New_York"}',
        offset=5,
    )
    expression = table.columns[0].get_timestamp_expression(
        TimeGrain.DAY, apply_dataset_offset=True
    )
    # The driver, and so the engine's own dialect, may not be installed.
    assert str(expression.compile(dialect=DefaultDialect())) == f"TRUNC({LOCAL}, 'DD')"
