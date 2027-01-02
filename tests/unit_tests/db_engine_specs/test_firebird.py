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
from typing import Optional

import pytest
from pytest_mock import MockerFixture

from tests.unit_tests.db_engine_specs.utils import assert_convert_dttm
from tests.unit_tests.fixtures.common import dttm  # noqa: F401


@pytest.mark.parametrize(
    "time_grain,expected",
    [
        (None, "timestamp_column"),
        (
            "PT1S",
            (
                "CAST(CAST(timestamp_column AS DATE) "
                "|| ' ' "
                "|| EXTRACT(HOUR FROM timestamp_column) "
                "|| ':' "
                "|| EXTRACT(MINUTE FROM timestamp_column) "
                "|| ':' "
                "|| FLOOR(EXTRACT(SECOND FROM timestamp_column)) AS TIMESTAMP)"
            ),
        ),
        (
            "PT1M",
            (
                "CAST(CAST(timestamp_column AS DATE) "
                "|| ' ' "
                "|| EXTRACT(HOUR FROM timestamp_column) "
                "|| ':' "
                "|| EXTRACT(MINUTE FROM timestamp_column) "
                "|| ':00' AS TIMESTAMP)"
            ),
        ),
        ("P1D", "CAST(timestamp_column AS DATE)"),
        (
            "P1M",
            (
                "CAST(EXTRACT(YEAR FROM timestamp_column) "
                "|| '-' "
                "|| EXTRACT(MONTH FROM timestamp_column) "
                "|| '-01' AS DATE)"
            ),
        ),
        (
            "P3M",
            (
                "CAST(EXTRACT(YEAR FROM timestamp_column) "
                "|| '-' "
                "|| (EXTRACT(MONTH FROM timestamp_column) "
                "- MOD(EXTRACT(MONTH FROM timestamp_column) - 1, 3)) "
                "|| '-01' AS DATE)"
            ),
        ),
        ("P1Y", "CAST(EXTRACT(YEAR FROM timestamp_column) || '-01-01' AS DATE)"),
    ],
)
def test_time_grain_expressions(time_grain: Optional[str], expected: str) -> None:
    from superset.db_engine_specs.firebird import FirebirdEngineSpec

    assert (
        FirebirdEngineSpec._time_grain_expressions[time_grain].format(
            col="timestamp_column",
        )
        == expected
    )


def test_epoch_to_dttm() -> None:
    from superset.db_engine_specs.firebird import FirebirdEngineSpec

    # the base timestamp needs a date part: Firebird rejects the time-only
    # string '00:00:00' when casting to TIMESTAMP
    assert FirebirdEngineSpec.epoch_to_dttm().format(col="epoch_column") == (
        "DATEADD(second, epoch_column, CAST('1970-01-01 00:00:00' AS TIMESTAMP))"
    )


def test_epoch_ms_to_dttm() -> None:
    from superset.db_engine_specs.firebird import FirebirdEngineSpec

    # no division: BIGINT / 1000 would drop the milliseconds
    assert FirebirdEngineSpec.epoch_ms_to_dttm().format(col="epoch_column") == (
        "DATEADD(millisecond, epoch_column, CAST('1970-01-01 00:00:00' AS TIMESTAMP))"
    )


def test_epoch_us_to_dttm() -> None:
    from superset.db_engine_specs.firebird import FirebirdEngineSpec

    # the decimal literal keeps the division from being an integer one
    assert FirebirdEngineSpec.epoch_us_to_dttm().format(col="epoch_column") == (
        "DATEADD(millisecond, (epoch_column)/1000.0, "
        "CAST('1970-01-01 00:00:00' AS TIMESTAMP))"
    )


@pytest.mark.parametrize(
    "target_type,expected_result",
    [
        ("Date", "CAST('2019-01-02' AS DATE)"),
        ("DateTime", "CAST('2019-01-02 03:04:05.6789' AS TIMESTAMP)"),
        ("TimeStamp", "CAST('2019-01-02 03:04:05.6789' AS TIMESTAMP)"),
        ("Time", "CAST('03:04:05.678900' AS TIME)"),
        ("UnknownType", None),
    ],
)
def test_convert_dttm(
    target_type: str,
    expected_result: Optional[str],
    dttm: datetime,  # noqa: F811
) -> None:
    from superset.db_engine_specs.firebird import (
        FirebirdEngineSpec as spec,  # noqa: N813
    )

    assert_convert_dttm(spec, target_type, expected_result, dttm)


def test_supports_schemas() -> None:
    """
    Firebird has no schemas, so dataset creation shouldn't ask for one.
    """
    from superset.db_engine_specs.firebird import FirebirdEngineSpec

    assert FirebirdEngineSpec.supports_schemas is False


def test_select_star(mocker: MockerFixture) -> None:
    """
    The preview query for a Firebird dataset parses and formats.

    sqlalchemy-firebird compiles the row limit into `ROWS 1 TO 100`, which the
    generic sqlglot dialect can't parse, so creating a dataset used to fail
    with a "Fatal error" after it was saved.
    """
    from sqlalchemy_firebird.base import FBDialect

    from superset.db_engine_specs.firebird import FirebirdEngineSpec
    from superset.sql.parse import Table

    dialect = FBDialect()
    database = mocker.MagicMock()
    database.compile_sqla_query = lambda query, catalog, schema: str(
        query.compile(dialect=dialect, compile_kwargs={"literal_binds": True})
    )

    sql = FirebirdEngineSpec.select_star(
        database=database,
        table=Table("SALES"),
        dialect=dialect,
        limit=100,
        show_cols=False,
        indent=True,
        latest_partition=False,
    )

    assert sql == 'SELECT\n  *\nFROM "SALES"\nROWS 100'
