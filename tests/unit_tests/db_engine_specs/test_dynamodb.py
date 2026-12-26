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

from datetime import datetime, timezone
from typing import Optional

import pytest
from sqlalchemy import text, types
from sqlalchemy.engine import create_engine

from superset.constants import TimeGrain
from superset.utils.core import GenericDataType
from tests.unit_tests.db_engine_specs.utils import assert_convert_dttm
from tests.unit_tests.fixtures.common import dttm  # noqa: F401


@pytest.mark.parametrize(
    "target_type,expected_result",
    [
        ("text", "'2019-01-02T03:04:05.678900'"),
        ("dateTime", "'2019-01-02T03:04:05.678900'"),
        ("unknowntype", None),
    ],
)
def test_convert_dttm(
    target_type: str,
    expected_result: Optional[str],
    dttm: datetime,  # noqa: F811
) -> None:
    from superset.db_engine_specs.dynamodb import (
        DynamoDBEngineSpec as spec,  # noqa: N813
    )

    assert_convert_dttm(spec, target_type, expected_result, dttm)


def test_convert_dttm_bounds_compare_with_iso_8601_strings() -> None:
    from superset.db_engine_specs.dynamodb import (
        DynamoDBEngineSpec as spec,  # noqa: N813
    )

    low_literal = spec.convert_dttm("text", datetime(2019, 1, 2, 4, 0, 0))
    high_literal = spec.convert_dttm("text", datetime(2019, 1, 2, 6, 0, 0))
    assert low_literal is not None
    assert high_literal is not None
    low, high = low_literal.strip("'"), high_literal.strip("'")
    stored = ["2019-01-02T03:30:00", "2019-01-02T04:15:00", "2019-01-02T06:00:00"]
    assert [value for value in stored if low <= value < high] == ["2019-01-02T04:15:00"]


def test_convert_dttm_keeps_fractional_seconds() -> None:
    from superset.db_engine_specs.dynamodb import (
        DynamoDBEngineSpec as spec,  # noqa: N813
    )

    low_literal = spec.convert_dttm("text", datetime(2019, 1, 2, 4, 0, 0, 500000))
    assert low_literal == "'2019-01-02T04:00:00.500000'"
    low = low_literal.strip("'")
    stored = [
        "2019-01-02T04:00:00",
        "2019-01-02T04:00:00.123",
        "2019-01-02T04:00:00.750",
    ]
    assert [value for value in stored if value >= low] == ["2019-01-02T04:00:00.750"]


@pytest.mark.parametrize(
    "native_type,sqla_type,generic_type",
    [
        ("NUMBER", types.Numeric, GenericDataType.NUMERIC),
        ("number", types.Numeric, GenericDataType.NUMERIC),
        ("STRING", types.String, GenericDataType.STRING),
        ("DATETIME", types.DateTime, GenericDataType.TEMPORAL),
        ("DATE", types.Date, GenericDataType.TEMPORAL),
        ("BOOL", types.Boolean, GenericDataType.BOOLEAN),
    ],
)
def test_get_column_spec(
    native_type: str,
    sqla_type: type[types.TypeEngine],
    generic_type: GenericDataType,
) -> None:
    from superset.db_engine_specs.dynamodb import (
        DynamoDBEngineSpec as spec,  # noqa: N813
    )

    column_spec = spec.get_column_spec(native_type)
    assert column_spec is not None
    assert isinstance(column_spec.sqla_type, sqla_type)
    assert column_spec.generic_type == generic_type


def test_orders_by_expression_not_alias() -> None:
    """
    The PyDynamoDB dialect drops top-level aliases, so ORDER BY must not
    reference one.
    """
    from superset.db_engine_specs.dynamodb import (
        DynamoDBEngineSpec as spec,  # noqa: N813
    )

    assert spec.allows_alias_in_orderby is False


def test_convert_dttm_preserves_timezone_offset() -> None:
    """Aware bounds retain their explicit timezone offset."""
    from superset.db_engine_specs.dynamodb import DynamoDBEngineSpec

    assert (
        DynamoDBEngineSpec.convert_dttm(
            "text", datetime(2019, 1, 2, 4, tzinfo=timezone.utc)
        )
        == "'2019-01-02T04:00:00+00:00'"
    )


def test_dynamodb_properties() -> None:
    from superset.db_engine_specs.dynamodb import DynamoDBEngineSpec

    assert DynamoDBEngineSpec.engine == "dynamodb"
    assert DynamoDBEngineSpec.engine_name == "Amazon DynamoDB"


def test_dynamodb_metadata() -> None:
    from superset.db_engine_specs.dynamodb import DynamoDBEngineSpec

    metadata = DynamoDBEngineSpec.metadata
    assert "Amazon DynamoDB is a serverless NoSQL database" in metadata["description"]
    assert metadata["logo"] == "aws.png"
    assert "pydynamodb" in metadata["pypi_packages"]


def test_epoch_to_dttm() -> None:
    from superset.db_engine_specs.dynamodb import DynamoDBEngineSpec

    assert (
        DynamoDBEngineSpec.epoch_to_dttm().format(col="ts")
        == "datetime(ts, 'unixepoch')"
    )


@pytest.mark.parametrize(
    "time_grain,expected",
    [
        (None, "ts"),
        ("PT1S", "DATETIME(STRFTIME('%Y-%m-%dT%H:%M:%S', ts))"),
        ("PT1M", "DATETIME(STRFTIME('%Y-%m-%dT%H:%M:00', ts))"),
        ("PT1H", "DATETIME(STRFTIME('%Y-%m-%dT%H:00:00', ts))"),
        ("P1D", "DATETIME(ts, 'start of day')"),
        ("P1M", "DATETIME(ts, 'start of month')"),
        ("P1Y", "DATETIME(ts, 'start of year')"),
    ],
)
def test_time_grain_expressions(time_grain: str | None, expected: str) -> None:
    from superset.db_engine_specs.dynamodb import DynamoDBEngineSpec

    actual = DynamoDBEngineSpec._time_grain_expressions[time_grain].format(col="ts")
    assert actual == expected


@pytest.mark.parametrize(
    "dttm,grain,expected",
    [
        ("2022-05-01 05:06:07", TimeGrain.WEEK_STARTING_SUNDAY, "2022-05-01 00:00:00"),
        ("2022-05-02 05:06:07", TimeGrain.WEEK_STARTING_SUNDAY, "2022-05-01 00:00:00"),
        ("2022-05-07 05:06:07", TimeGrain.WEEK_STARTING_SUNDAY, "2022-05-01 00:00:00"),
        ("2022-05-01 05:06:07", TimeGrain.WEEK_STARTING_MONDAY, "2022-04-25 00:00:00"),
        ("2022-05-02 05:06:07", TimeGrain.WEEK_STARTING_MONDAY, "2022-05-02 00:00:00"),
        ("2022-05-08 05:06:07", TimeGrain.WEEK_STARTING_MONDAY, "2022-05-02 00:00:00"),
    ],
)
def test_week_starting_grains(dttm: str, grain: TimeGrain, expected: str) -> None:  # noqa: F811
    """
    The driver runs the outer query of a chart in SQLite, so evaluate the
    expressions there. A date on the first day of a week stays in that week.
    """
    from superset.db_engine_specs.dynamodb import DynamoDBEngineSpec

    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE t (dttm DATETIME)"))
        connection.execute(text("INSERT INTO t VALUES (:dttm)"), {"dttm": dttm})

    # pylint: disable=protected-access
    expression = DynamoDBEngineSpec._time_grain_expressions[grain].format(col="dttm")
    sql = f"SELECT {expression} FROM t"  # noqa: S608
    with engine.connect() as connection:
        result = connection.execute(text(sql)).scalar()
    assert result == expected


def test_rls_method_is_subquery() -> None:
    """
    DynamoDB uses the default sub-query RLS method, not the splice method.
    """
    from superset.db_engine_specs.dynamodb import DynamoDBEngineSpec
    from superset.sql.parse import RLSMethod

    assert DynamoDBEngineSpec.rls_method == RLSMethod.AS_SUBQUERY
