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
from datetime import datetime

import pytest
from sqlalchemy import column

from superset.db_engine_specs.datafusion import DataFusionEngineSpec
from tests.unit_tests.db_engine_specs.utils import assert_convert_dttm
from tests.unit_tests.fixtures.common import dttm  # noqa: F401


@pytest.mark.parametrize(
    "target_type,expected_result",
    [
        ("Date", "DATE '2019-01-02'"),
        ("DATE", "DATE '2019-01-02'"),
        ("DateTime", "TIMESTAMP '2019-01-02 03:04:05.678900'"),
        ("TimeStamp", "TIMESTAMP '2019-01-02 03:04:05.678900'"),
        ("TIMESTAMP", "TIMESTAMP '2019-01-02 03:04:05.678900'"),
        ("UnknownType", None),
    ],
)
def test_convert_dttm(
    target_type: str,
    expected_result: str | None,
    dttm: datetime,  # noqa: F811
) -> None:
    assert_convert_dttm(DataFusionEngineSpec, target_type, expected_result, dttm)


def test_epoch_to_dttm() -> None:
    assert DataFusionEngineSpec.epoch_to_dttm().format(col="ts") == "from_unixtime(ts)"


@pytest.mark.parametrize(
    "pdf,time_grain,expected",
    [
        ("epoch_s", None, "from_unixtime(ts)"),
        ("epoch_ms", None, "to_timestamp_millis(ts::BIGINT)"),
        ("epoch_us", None, "to_timestamp_micros(ts::BIGINT)"),
        ("epoch_ms", "PT1S", "DATE_TRUNC('second', to_timestamp_millis(ts::BIGINT))"),
        ("epoch_us", "PT1S", "DATE_TRUNC('second', to_timestamp_micros(ts::BIGINT))"),
    ],
)
def test_get_timestamp_expr_epoch(
    pdf: str, time_grain: str | None, expected: str
) -> None:
    """
    ``from_unixtime`` only takes whole seconds, so epoch_ms and epoch_us columns
    need the functions that keep the sub-second part. Before DataFusion 53, those
    functions don't take floats, so the column is cast.
    """
    expr = DataFusionEngineSpec.get_timestamp_expr(column("ts"), pdf, time_grain)
    assert str(expr.compile()) == expected


@pytest.mark.parametrize(
    "time_grain,expected",
    [
        (None, "ts"),
        ("PT1S", "DATE_TRUNC('second', ts)"),
        (
            "PT5S",
            "DATE_BIN(INTERVAL '5 seconds', ts, TIMESTAMP '1970-01-01 00:00:00')",
        ),
        (
            "PT30S",
            "DATE_BIN(INTERVAL '30 seconds', ts, TIMESTAMP '1970-01-01 00:00:00')",
        ),
        ("PT1M", "DATE_TRUNC('minute', ts)"),
        (
            "PT5M",
            "DATE_BIN(INTERVAL '5 minutes', ts, TIMESTAMP '1970-01-01 00:00:00')",
        ),
        (
            "PT10M",
            "DATE_BIN(INTERVAL '10 minutes', ts, TIMESTAMP '1970-01-01 00:00:00')",
        ),
        (
            "PT15M",
            "DATE_BIN(INTERVAL '15 minutes', ts, TIMESTAMP '1970-01-01 00:00:00')",
        ),
        (
            "PT30M",
            "DATE_BIN(INTERVAL '30 minutes', ts, TIMESTAMP '1970-01-01 00:00:00')",
        ),
        ("PT1H", "DATE_TRUNC('hour', ts)"),
        ("P1D", "DATE_TRUNC('day', ts)"),
        ("P1W", "DATE_TRUNC('week', ts)"),
        ("P1M", "DATE_TRUNC('month', ts)"),
        ("P3M", "DATE_TRUNC('quarter', ts)"),
        ("P1Y", "DATE_TRUNC('year', ts)"),
    ],
)
def test_time_grain_expressions(time_grain: str | None, expected: str) -> None:
    assert (
        DataFusionEngineSpec._time_grain_expressions[time_grain].format(col="ts")
        == expected
    )
