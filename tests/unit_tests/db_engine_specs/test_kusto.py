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
# pylint: disable=unused-argument, import-outside-toplevel, protected-access
from datetime import datetime
from typing import Optional

import pytest
import sqlglot
from sqlalchemy import column

from superset.db_engine_specs.kusto import KustoKqlEngineSpec, KustoSqlEngineSpec
from superset.sql.parse import SQLScript
from tests.unit_tests.db_engine_specs.utils import assert_convert_dttm
from tests.unit_tests.fixtures.common import dttm  # noqa: F401


@pytest.mark.parametrize(
    "sql,expected",
    [
        ("SELECT foo FROM tbl", False),
        ("SHOW TABLES", False),
        ("EXPLAIN SELECT foo FROM tbl", False),
        ("INSERT INTO tbl (foo) VALUES (1)", True),
    ],
)
def test_sql_has_mutation(sql: str, expected: bool) -> None:
    """
    Make sure that SQL dialect consider only SELECT statements as read-only
    """

    from superset.db_engine_specs.kusto import KustoSqlEngineSpec

    assert (
        SQLScript(
            sql,
            engine=KustoSqlEngineSpec.engine,
        ).has_mutation()
        == expected
    )


@pytest.mark.parametrize(
    "kql,expected",
    [
        ("tbl | limit 100", False),
        ("let foo = 1; tbl | where bar == foo", False),
        (".show tables", False),
        ("print 1", False),
        ("set querytrace; Events | take 100", False),
        (".drop table foo", True),
        (".set-or-append table foo <| bar", True),
    ],
)
def test_kql_has_mutation(kql: str, expected: bool) -> None:
    """
    Make sure that KQL dialect consider only SELECT statements as read-only
    """

    from superset.db_engine_specs.kusto import KustoKqlEngineSpec

    assert (
        SQLScript(
            kql,
            engine=KustoKqlEngineSpec.engine,
        ).has_mutation()
        == expected
    )


@pytest.mark.parametrize(
    "target_type,expected_result",
    [
        ("DateTime", "datetime(2019-01-02T03:04:05.678900)"),
        ("TimeStamp", "datetime(2019-01-02T03:04:05.678900)"),
        ("Date", "datetime(2019-01-02)"),
        ("UnknownType", None),
    ],
)
def test_kql_convert_dttm(
    target_type: str,
    expected_result: Optional[str],
    dttm: datetime,  # noqa: F811
) -> None:
    from superset.db_engine_specs.kusto import KustoKqlEngineSpec as spec  # noqa: N813

    assert_convert_dttm(spec, target_type, expected_result, dttm)


@pytest.mark.parametrize(
    "target_type,expected_result",
    [
        ("Date", "CONVERT(DATE, '2019-01-02', 23)"),
        ("DateTime", "CONVERT(DATETIME, '2019-01-02T03:04:05.678', 126)"),
        ("SmallDateTime", "CONVERT(SMALLDATETIME, '2019-01-02 03:04:05', 20)"),
        ("TimeStamp", "CONVERT(TIMESTAMP, '2019-01-02 03:04:05', 20)"),
        ("UnknownType", None),
    ],
)
def test_sql_convert_dttm(
    target_type: str,
    expected_result: Optional[str],
    dttm: datetime,  # noqa: F811
) -> None:
    from superset.db_engine_specs.kusto import KustoSqlEngineSpec as spec  # noqa: N813

    assert_convert_dttm(spec, target_type, expected_result, dttm)


@pytest.mark.parametrize(
    "in_duration,expected_result",
    [
        ("PT1S", "bin(temporal,1s)"),
        ("PT5S", "bin(temporal,5s)"),
        ("PT1M", "bin(temporal,1m)"),
        ("PT5M", "bin(temporal,5m)"),
        ("PT10M", "bin(temporal,10m)"),
        ("PT15M", "bin(temporal,15m)"),
        ("PT1H", "bin(temporal,1h)"),
        ("PT6H", "bin(temporal,6h)"),
        ("P1D", "startofday(temporal)"),
        ("P1W", "startofweek(temporal)"),
        ("P1M", "startofmonth(temporal)"),
        (
            "P3M",
            "make_datetime(getyear(temporal), "
            "toint((getmonth(temporal) - 1) / 3 * 3 + 1), 1)",
        ),
        ("P1Y", "startofyear(temporal)"),
    ],
)
def test_timegrain_expressions(in_duration: str, expected_result: str) -> None:
    col = column("temporal")

    actual_result = KustoKqlEngineSpec.get_timestamp_expr(
        col=col, pdf=None, time_grain=in_duration
    )
    assert str(actual_result) == expected_result


@pytest.mark.parametrize(
    "time_grain",
    [grain for grain in KustoSqlEngineSpec._time_grain_expressions if grain],
)
def test_sql_timegrain_expressions_are_valid_tsql(time_grain: str) -> None:
    """
    Every KustoSQL time grain expression must parse as T-SQL.
    """
    actual_result = KustoSqlEngineSpec.get_timestamp_expr(
        col=column("temporal"), pdf=None, time_grain=time_grain
    )
    sqlglot.parse_one(f"SELECT {actual_result}", read="tsql")


def test_sql_timegrain_thirty_minutes() -> None:
    actual_result = KustoSqlEngineSpec.get_timestamp_expr(
        col=column("temporal"), pdf=None, time_grain="PT30M"
    )
    assert str(actual_result) == (
        "DATEADD(minute, DATEDIFF(minute, 0, temporal) / 30 * 30, 0)"
    )


def test_sql_timegrain_second() -> None:
    actual_result = KustoSqlEngineSpec.get_timestamp_expr(
        col=column("temporal"), pdf=None, time_grain="PT1S"
    )
    assert " ".join(str(actual_result).split()) == (
        "DATEADD(second, DATEDIFF(second, '2000-01-01', temporal), '2000-01-01')"
    )


def test_epoch_to_dttm() -> None:
    """
    Test that KQL engine spec returns correct epoch to datetime conversion template.
    """
    result = KustoKqlEngineSpec.epoch_to_dttm()
    assert result == "unixtime_seconds_todatetime({col})"


def test_epoch_ms_to_dttm() -> None:
    """
    Test that KQL engine spec returns correct epoch milliseconds to
    datetime conversion template.
    """
    result = KustoKqlEngineSpec.epoch_ms_to_dttm()
    assert result == "unixtime_milliseconds_todatetime({col})"


def test_handle_null_filter() -> None:
    """
    Test that KQL engine spec uses isnull/isnotnull functions for null filters.
    """
    from superset.utils.core import FilterOperator

    test_col = column("test_column")

    # Test IS_NULL - should return isnull(col)
    result_null = KustoKqlEngineSpec.handle_null_filter(
        test_col, FilterOperator.IS_NULL
    )
    assert str(result_null) == "isnull(test_column)"

    # Test IS_NOT_NULL - should return isnotnull(col)
    result_not_null = KustoKqlEngineSpec.handle_null_filter(
        test_col, FilterOperator.IS_NOT_NULL
    )
    assert str(result_not_null) == "isnotnull(test_column)"

    # Test invalid operator - should raise ValueError
    with pytest.raises(ValueError, match="Invalid null filter operator"):
        KustoKqlEngineSpec.handle_null_filter(test_col, "INVALID_OPERATOR")  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("raw_query", "expected_query"),
    [
        (
            'database("superset").["FreeCodeCamp"] | extend ["age"] = ARRAY(["age"]) '
            '| project ["age"] | take 100',
            'database("superset").["FreeCodeCamp"] | extend ["age"] = ["age"] '
            '| project ["age"] | take 100',
        ),
        (
            'database("superset").["FreeCodeCamp"] | project ["age"] | take 100',
            'database("superset").["FreeCodeCamp"] | project ["age"] | take 100',
        ),
        (
            'database("superset").["VideoGameSales"]'
            ' | where ["rank"]<= 25'
            ' | summarize ["SUM(Global_Sales)"] = sum(["global_sales"])'
            '  by ["publisher"]'
            ' | project ["publisher"], ["SUM(Global_Sales)"]'
            ' | order by ["SUM(Global_Sales)"] desc'
            " | take 50000",
            'database("superset").["VideoGameSales"]'
            ' | where ["rank"]<= 25'
            ' | summarize ["SUM(Global_Sales)"] = sum(["global_sales"])'
            '  by ["publisher"]'
            ' | project ["publisher"], ["SUM(Global_Sales)"]'
            ' | order by ["SUM(Global_Sales)"] desc'
            " | take 50000",
        ),
    ],
)
def test_kql_execute_array_processing(raw_query: str, expected_query: str) -> None:
    """Ensure `execute` replaces ARRAY wrappers and leaves other queries unchanged."""
    from unittest.mock import Mock

    mock_cursor = Mock()
    mock_db = Mock()

    KustoKqlEngineSpec.execute(mock_cursor, raw_query, mock_db)

    mock_cursor.execute.assert_called_once_with(expected_query)


def test_kql_metadata() -> None:
    from superset.db_engine_specs.kusto import KustoSqlEngineSpec

    assert "known_incompatibilities" in KustoKqlEngineSpec.metadata
    assert (
        KustoKqlEngineSpec.metadata["known_incompatibilities"]
        == KustoSqlEngineSpec.metadata["known_incompatibilities"]
    )
