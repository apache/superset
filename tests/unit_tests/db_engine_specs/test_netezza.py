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
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from superset.constants import TimeGrain
from superset.db_engine_specs.netezza import NetezzaEngineSpec
from superset.db_engine_specs.postgres import PostgresBaseEngineSpec


def test_netezza_properties() -> None:
    assert NetezzaEngineSpec.engine == "netezza"
    assert NetezzaEngineSpec.engine_name == "IBM Netezza Performance Server"
    assert NetezzaEngineSpec.default_driver == "nzpy"
    assert issubclass(NetezzaEngineSpec, PostgresBaseEngineSpec)
    assert NetezzaEngineSpec._extended_aggregations == {}


def test_netezza_metadata() -> None:
    metadata = NetezzaEngineSpec.metadata
    assert "IBM Netezza Performance Server" in metadata["description"]
    assert metadata["logo"] == "netezza.png"
    assert "nzalchemy" in metadata["pypi_packages"]
    assert metadata["default_port"] == 5480


def test_netezza_epoch_to_dttm() -> None:
    assert (
        NetezzaEngineSpec.epoch_to_dttm().format(col="ts")
        == "(timestamp 'epoch' + ts * interval '1 second')"
    )


def test_netezza_epoch_ms_to_dttm_keeps_milliseconds() -> None:
    """
    DB Eng Specs (netezza): Netezza divides two integers in integer arithmetic
    ("3/4 returns 0"), so the inherited ``(({col})/1000)`` dropped the
    milliseconds. Dividing by a decimal literal keeps them.
    """
    assert NetezzaEngineSpec.epoch_ms_to_dttm() == (
        "(timestamp 'epoch' + ({col}) / 1000.0 * interval '1 second')"
    )
    assert "/1000)" not in NetezzaEngineSpec.epoch_ms_to_dttm()


def test_netezza_epoch_us_to_dttm_keeps_microseconds() -> None:
    """
    DB Eng Specs (netezza): the inherited microsecond template divided by 1000
    twice in integer arithmetic and kept whole seconds only.
    """
    assert NetezzaEngineSpec.epoch_us_to_dttm() == (
        "(timestamp 'epoch' + floor(({col}) / 1000000.0) * interval '1 second'"
        " + (({col}) - floor(({col}) / 1000000.0) * 1000000) / 1000000.0"
        " * interval '1 second')"
    )
    assert "/1000)" not in NetezzaEngineSpec.epoch_us_to_dttm()


@pytest.mark.parametrize(
    "pdf,expected",
    [
        (
            "epoch_s",
            "DATE_TRUNC('second', (timestamp 'epoch' + ts * interval '1 second'))",
        ),
        (
            "epoch_ms",
            "DATE_TRUNC('second', "
            "(timestamp 'epoch' + (ts) / 1000.0 * interval '1 second'))",
        ),
        (
            "epoch_us",
            "DATE_TRUNC('second', "
            "(timestamp 'epoch' + floor((ts) / 1000000.0) * interval '1 second'"
            " + ((ts) - floor((ts) / 1000000.0) * 1000000) / 1000000.0"
            " * interval '1 second'))",
        ),
    ],
)
def test_netezza_get_timestamp_expr_epoch(pdf: str, expected: str) -> None:
    """DB Eng Specs (netezza): epoch columns feed the time grain expression."""
    col = sa.column("ts", type_=sa.BigInteger())
    expr = NetezzaEngineSpec.get_timestamp_expr(col, pdf, TimeGrain.SECOND)
    assert str(expr.compile(dialect=postgresql.dialect())) == expected


@pytest.mark.parametrize(
    "time_grain,expected",
    [
        (None, "ts"),
        (TimeGrain.SECOND, "DATE_TRUNC('second', ts)"),
        (TimeGrain.MINUTE, "DATE_TRUNC('minute', ts)"),
        (TimeGrain.HOUR, "DATE_TRUNC('hour', ts)"),
        (TimeGrain.DAY, "DATE_TRUNC('day', ts)"),
        (TimeGrain.WEEK, "DATE_TRUNC('week', ts)"),
        (TimeGrain.MONTH, "DATE_TRUNC('month', ts)"),
        (TimeGrain.QUARTER, "DATE_TRUNC('quarter', ts)"),
        (TimeGrain.YEAR, "DATE_TRUNC('year', ts)"),
    ],
)
def test_time_grain_expressions(time_grain: str | None, expected: str) -> None:
    assert (
        NetezzaEngineSpec._time_grain_expressions[time_grain].format(col="ts")
        == expected
    )
