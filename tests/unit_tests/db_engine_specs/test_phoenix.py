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
import re
from datetime import datetime

import pytest

from superset.constants import TimeGrain
from superset.db_engine_specs.phoenix import PhoenixEngineSpec
from tests.unit_tests.db_engine_specs.utils import assert_convert_dttm
from tests.unit_tests.fixtures.common import dttm  # noqa: F401


def test_phoenix_properties() -> None:
    assert PhoenixEngineSpec.engine == "phoenix"
    assert PhoenixEngineSpec.engine_name == "Apache Phoenix"


def test_phoenix_metadata() -> None:
    metadata = PhoenixEngineSpec.metadata
    assert "Apache Phoenix is a relational database layer" in metadata["description"]
    assert metadata["logo"] == "apache-phoenix.png"
    assert "phoenixdb" in metadata["pypi_packages"]
    assert metadata["default_port"] == 8765


@pytest.mark.parametrize(
    "target_type,expected_result",
    [
        ("Date", "TO_DATE('2019-01-02', 'yyyy-MM-dd')"),
        ("DateTime", "TO_TIMESTAMP('2019-01-02 03:04:05', 'yyyy-MM-dd HH:mm:ss')"),
        ("TIMESTAMP", "TO_TIMESTAMP('2019-01-02 03:04:05', 'yyyy-MM-dd HH:mm:ss')"),
        ("UnknownType", None),
    ],
)
def test_convert_dttm(
    target_type: str,
    expected_result: str | None,
    dttm: datetime,  # noqa: F811
) -> None:
    assert_convert_dttm(PhoenixEngineSpec, target_type, expected_result, dttm)


@pytest.mark.parametrize(
    "time_grain,expected",
    [
        (None, "ts"),
        (TimeGrain.SECOND, "CAST(TRUNC(CAST(ts AS TIMESTAMP), 'SECOND') AS TIMESTAMP)"),
        (TimeGrain.MINUTE, "CAST(TRUNC(CAST(ts AS TIMESTAMP), 'MINUTE') AS TIMESTAMP)"),
        (TimeGrain.HOUR, "CAST(TRUNC(CAST(ts AS TIMESTAMP), 'HOUR') AS TIMESTAMP)"),
        (TimeGrain.DAY, "CAST(TRUNC(CAST(ts AS TIMESTAMP), 'DAY') AS DATE)"),
        (TimeGrain.WEEK, "CAST(TRUNC(CAST(ts AS TIMESTAMP), 'WEEK') AS DATE)"),
        (TimeGrain.MONTH, "CAST(TRUNC(CAST(ts AS TIMESTAMP), 'MONTH') AS DATE)"),
        (
            TimeGrain.QUARTER,
            "CASE"
            " WHEN MONTH(CAST(ts AS TIMESTAMP)) <= 3 THEN TO_DATE("
            "TO_CHAR(YEAR(CAST(ts AS TIMESTAMP)), '0') || '-01-01',"
            " 'yyyy-MM-dd', 'GMT')"
            " WHEN MONTH(CAST(ts AS TIMESTAMP)) <= 6 THEN TO_DATE("
            "TO_CHAR(YEAR(CAST(ts AS TIMESTAMP)), '0') || '-04-01',"
            " 'yyyy-MM-dd', 'GMT')"
            " WHEN MONTH(CAST(ts AS TIMESTAMP)) <= 9 THEN TO_DATE("
            "TO_CHAR(YEAR(CAST(ts AS TIMESTAMP)), '0') || '-07-01',"
            " 'yyyy-MM-dd', 'GMT')"
            " WHEN MONTH(CAST(ts AS TIMESTAMP)) >= 10 THEN TO_DATE("
            "TO_CHAR(YEAR(CAST(ts AS TIMESTAMP)), '0') || '-10-01',"
            " 'yyyy-MM-dd', 'GMT')"
            " END",
        ),
        (TimeGrain.YEAR, "CAST(TRUNC(CAST(ts AS TIMESTAMP), 'YEAR') AS DATE)"),
    ],
)
def test_time_grain_expressions(time_grain: str | None, expected: str) -> None:
    assert (
        PhoenixEngineSpec._time_grain_expressions[time_grain].format(col="ts")
        == expected
    )


# Time units accepted by Phoenix's TRUNC/FLOOR (org.apache.phoenix.expression.
# function.TimeUnit). Any other unit raises "Invalid value of time unit".
PHOENIX_TIME_UNITS = {
    "DAY",
    "HOUR",
    "MINUTE",
    "SECOND",
    "MILLISECOND",
    "WEEK",
    "MONTH",
    "YEAR",
}


def test_time_grain_trunc_units_are_supported() -> None:
    """
    Every TRUNC() in a grain must use a unit Phoenix accepts. The Quarter grain
    used to call TRUNC(..., 'QUARTER'), which Phoenix rejects.
    """
    for expression in PhoenixEngineSpec._time_grain_expressions.values():
        for unit in re.findall(r"TRUNC\(.*?, '(\w+)'\)", expression):
            assert unit in PHOENIX_TIME_UNITS, expression


@pytest.mark.parametrize(
    "month,quarter_start",
    [
        (1, "01"),
        (2, "01"),
        (3, "01"),
        (4, "04"),
        (5, "04"),
        (6, "04"),
        (7, "07"),
        (8, "07"),
        (9, "07"),
        (10, "10"),
        (11, "10"),
        (12, "10"),
    ],
)
def test_quarter_grain_maps_month_to_quarter_start(
    month: int, quarter_start: str
) -> None:
    """
    Follow the CASE branches of the Quarter grain for each month: the first
    matching branch must pick the first month of that month's quarter.
    """
    expression = PhoenixEngineSpec._time_grain_expressions[TimeGrain.QUARTER]
    branches = re.findall(
        r"WHEN MONTH\(CAST\(\{col\} AS TIMESTAMP\)\) (<=|>=) (\d+) "
        r"THEN TO_DATE\(TO_CHAR\(YEAR\(CAST\(\{col\} AS TIMESTAMP\)\), '0'\)"
        r" \|\| '-(\d{2})-01', 'yyyy-MM-dd', 'GMT'\)",
        expression,
    )
    assert len(branches) == 4
    matches = [
        start
        for operator, bound, start in branches
        if (month <= int(bound) if operator == "<=" else month >= int(bound))
    ]
    assert matches[0] == quarter_start
