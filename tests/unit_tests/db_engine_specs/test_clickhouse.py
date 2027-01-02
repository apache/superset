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
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Optional
from unittest.mock import Mock, patch

import numpy as np
import pandas as pd
import pytest
from pytest_mock import MockerFixture
from sqlalchemy.engine.url import make_url
from sqlalchemy.types import (
    Boolean,
    Date,
    DateTime,
    DECIMAL,
    Float,
    Integer,
    String,
    TypeEngine,
)
from urllib3.connection import HTTPConnection
from urllib3.exceptions import NewConnectionError

from superset.exceptions import SupersetException
from superset.sql.parse import Table
from superset.utils import json
from superset.utils.core import GenericDataType
from tests.conftest import with_config
from tests.unit_tests.db_engine_specs.utils import (
    assert_column_spec,
    assert_convert_dttm,
)
from tests.unit_tests.fixtures.common import dttm  # noqa: F401


@pytest.mark.parametrize(
    "target_type,expected_result",
    [
        ("Date", "toDate('2019-01-02')"),
        ("DateTime", "toDateTime('2019-01-02 03:04:05', 'UTC')"),
        ("UnknownType", None),
    ],
)
def test_convert_dttm(
    target_type: str,
    expected_result: Optional[str],
    dttm: datetime,  # noqa: F811
) -> None:
    from superset.db_engine_specs.clickhouse import (
        ClickHouseEngineSpec as spec,  # noqa: N813
    )

    assert_convert_dttm(spec, target_type, expected_result, dttm)


@pytest.mark.parametrize(
    "time_grain,expected",
    [
        (None, "{col}"),
        ("PT1S", "toStartOfSecond(toDateTime64({col}, 3))"),
        ("PT1M", "toStartOfMinute(toDateTime({col}))"),
        ("PT5S", "toDateTime(intDiv(toUInt32(toDateTime({col})), 5)*5)"),
        ("PT30S", "toDateTime(intDiv(toUInt32(toDateTime({col})), 30)*30)"),
        ("PT6H", "toStartOfInterval(toDateTime({col}), INTERVAL 6 HOUR)"),
    ],
)
def test_time_grain_expressions(time_grain: Optional[str], expected: str) -> None:
    from superset.db_engine_specs.clickhouse import ClickHouseBaseEngineSpec

    assert ClickHouseBaseEngineSpec._time_grain_expressions[time_grain] == expected


def test_convert_dttm_normalizes_aware_datetime_to_utc() -> None:
    from superset.db_engine_specs.clickhouse import (
        ClickHouseEngineSpec as spec,  # noqa: N813
    )

    aware_dttm: datetime = datetime(
        2026,
        6,
        30,
        12,
        30,
        tzinfo=timezone(timedelta(hours=3)),
    )

    assert (
        spec.convert_dttm("DateTime", aware_dttm)
        == "toDateTime('2026-06-30 09:30:00', 'UTC')"
    )


def test_execute_connection_error() -> None:
    from superset.db_engine_specs.clickhouse import ClickHouseEngineSpec
    from superset.db_engine_specs.exceptions import SupersetDBAPIDatabaseError

    database = Mock()
    cursor = Mock()
    cursor.execute.side_effect = NewConnectionError(
        HTTPConnection("localhost"), "Exception with sensitive data"
    )
    with pytest.raises(SupersetDBAPIDatabaseError) as excinfo:
        ClickHouseEngineSpec.execute(cursor, "SELECT col1 from table1", database)
    assert str(excinfo.value) == "Connection failed"


@pytest.mark.parametrize(
    "target_type,expected_result",
    [
        ("Date", "toDate('2019-01-02')"),
        ("DateTime", "toDateTime('2019-01-02 03:04:05', 'UTC')"),
        ("UnknownType", None),
    ],
)
def test_connect_convert_dttm(
    target_type: str,
    expected_result: Optional[str],
    dttm: datetime,  # noqa: F811
) -> None:
    from superset.db_engine_specs.clickhouse import (
        ClickHouseEngineSpec as spec,  # noqa: N813
    )

    assert_convert_dttm(spec, target_type, expected_result, dttm)


@pytest.mark.parametrize(
    "native_type,sqla_type,attrs,generic_type,is_dttm",
    [
        ("String", String, None, GenericDataType.STRING, False),
        ("LowCardinality(String)", String, None, GenericDataType.STRING, False),
        ("Nullable(String)", String, None, GenericDataType.STRING, False),
        (
            "LowCardinality(Nullable(String))",
            String,
            None,
            GenericDataType.STRING,
            False,
        ),
        ("Array(UInt8)", String, None, GenericDataType.MULTI_VALUE, False),
        ("Array(String)", String, None, GenericDataType.MULTI_VALUE, False),
        ("Array(UInt64)", String, None, GenericDataType.MULTI_VALUE, False),
        (
            "Array(LowCardinality(String))",
            String,
            None,
            GenericDataType.MULTI_VALUE,
            False,
        ),
        # Array(Enum(...)) is a real array and must classify as MULTI_VALUE, not
        # get short-circuited by the Enum rule (the anchored ^Array\( pattern is
        # ordered before the Enum entry).
        (
            "Array(Enum8('a' = 1, 'b' = 2))",
            String,
            None,
            GenericDataType.MULTI_VALUE,
            False,
        ),
        # Arrays nested inside Map/Tuple are not top-level array columns; the
        # anchored pattern must not over-match them into MULTI_VALUE.
        ("Map(String, Array(String))", String, None, GenericDataType.STRING, False),
        ("Tuple(Array(String))", String, None, GenericDataType.STRING, False),
        ("Enum('hello', 'world')", String, None, GenericDataType.STRING, False),
        ("Enum('UInt32', 'Bool')", String, None, GenericDataType.STRING, False),
        (
            "LowCardinality(Enum('hello', 'world'))",
            String,
            None,
            GenericDataType.STRING,
            False,
        ),
        (
            "Nullable(Enum('hello', 'world'))",
            String,
            None,
            GenericDataType.STRING,
            False,
        ),
        (
            "LowCardinality(Nullable(Enum('hello', 'world')))",
            String,
            None,
            GenericDataType.STRING,
            False,
        ),
        ("FixedString(16)", String, None, GenericDataType.STRING, False),
        ("Nullable(FixedString(16))", String, None, GenericDataType.STRING, False),
        (
            "LowCardinality(Nullable(FixedString(16)))",
            String,
            None,
            GenericDataType.STRING,
            False,
        ),
        ("UUID", String, None, GenericDataType.STRING, False),
        ("Int8", Integer, None, GenericDataType.NUMERIC, False),
        ("Int16", Integer, None, GenericDataType.NUMERIC, False),
        ("Int32", Integer, None, GenericDataType.NUMERIC, False),
        ("Int64", Integer, None, GenericDataType.NUMERIC, False),
        ("Int128", Integer, None, GenericDataType.NUMERIC, False),
        ("Int256", Integer, None, GenericDataType.NUMERIC, False),
        ("Nullable(Int256)", Integer, None, GenericDataType.NUMERIC, False),
        (
            "LowCardinality(Nullable(Int256))",
            Integer,
            None,
            GenericDataType.NUMERIC,
            False,
        ),
        ("UInt8", Integer, None, GenericDataType.NUMERIC, False),
        ("UInt16", Integer, None, GenericDataType.NUMERIC, False),
        ("UInt32", Integer, None, GenericDataType.NUMERIC, False),
        ("UInt64", Integer, None, GenericDataType.NUMERIC, False),
        ("UInt128", Integer, None, GenericDataType.NUMERIC, False),
        ("UInt256", Integer, None, GenericDataType.NUMERIC, False),
        ("Nullable(UInt256)", Integer, None, GenericDataType.NUMERIC, False),
        (
            "LowCardinality(Nullable(UInt256))",
            Integer,
            None,
            GenericDataType.NUMERIC,
            False,
        ),
        (
            "SimpleAggregateFunction(sum, UInt64)",
            Integer,
            None,
            GenericDataType.NUMERIC,
            False,
        ),
        ("Float32", Float, None, GenericDataType.NUMERIC, False),
        ("Float64", Float, None, GenericDataType.NUMERIC, False),
        # The base spec's float pattern is anchored (`^float`), so wrapped float
        # types only resolve as NUMERIC thanks to the ClickHouse-specific
        # `.*Float.*` mapping. File upload creates `Nullable(Float64)` columns,
        # which would otherwise be typed as STRING in Superset.
        ("Nullable(Float32)", Float, None, GenericDataType.NUMERIC, False),
        ("Nullable(Float64)", Float, None, GenericDataType.NUMERIC, False),
        (
            "LowCardinality(Nullable(Float64))",
            Float,
            None,
            GenericDataType.NUMERIC,
            False,
        ),
        ("Decimal(1, 2)", DECIMAL, None, GenericDataType.NUMERIC, False),
        ("Decimal32(2)", DECIMAL, None, GenericDataType.NUMERIC, False),
        ("Decimal64(2)", DECIMAL, None, GenericDataType.NUMERIC, False),
        ("Decimal128(2)", DECIMAL, None, GenericDataType.NUMERIC, False),
        ("Decimal256(2)", DECIMAL, None, GenericDataType.NUMERIC, False),
        ("Bool", Boolean, None, GenericDataType.BOOLEAN, False),
        ("Nullable(Bool)", Boolean, None, GenericDataType.BOOLEAN, False),
        ("Date", Date, None, GenericDataType.TEMPORAL, True),
        ("Nullable(Date)", Date, None, GenericDataType.TEMPORAL, True),
        ("LowCardinality(Nullable(Date))", Date, None, GenericDataType.TEMPORAL, True),
        ("Date32", Date, None, GenericDataType.TEMPORAL, True),
        ("Datetime", DateTime, None, GenericDataType.TEMPORAL, True),
        ("Nullable(Datetime)", DateTime, None, GenericDataType.TEMPORAL, True),
        (
            "LowCardinality(Nullable(Datetime))",
            DateTime,
            None,
            GenericDataType.TEMPORAL,
            True,
        ),
        ("Datetime('UTC')", DateTime, None, GenericDataType.TEMPORAL, True),
        ("Datetime64(3)", DateTime, None, GenericDataType.TEMPORAL, True),
        ("Datetime64(3, 'UTC')", DateTime, None, GenericDataType.TEMPORAL, True),
        # ClickHouse compares intervals with plain numbers
        ("IntervalDay", Integer, None, GenericDataType.NUMERIC, False),
    ],
)
def test_connect_get_column_spec(
    native_type: str,
    sqla_type: type[TypeEngine],
    attrs: Optional[dict[str, Any]],
    generic_type: GenericDataType,
    is_dttm: bool,
) -> None:
    from superset.db_engine_specs.clickhouse import (
        ClickHouseConnectEngineSpec as spec,  # noqa: N813
    )

    assert_column_spec(spec, native_type, sqla_type, attrs, generic_type, is_dttm)


@pytest.mark.parametrize(
    "schema, expected_result",
    [
        (None, "clickhousedb+connect://localhost:443/__default__"),
        (
            "new_schema",
            "clickhousedb+connect://localhost:443/new_schema",
        ),
    ],
)
def test_adjust_engine_params_fully_qualified(
    schema: str, expected_result: str
) -> None:
    from superset.db_engine_specs.clickhouse import (
        ClickHouseConnectEngineSpec as spec,  # noqa: N813
    )

    url = make_url("clickhousedb+connect://localhost:443/__default__")

    uri = spec.adjust_engine_params(url, {}, None, schema)[0]
    assert str(uri) == expected_result


def test_get_column_description_retry_sql_preserves_comments_and_zero_rows() -> None:
    """
    clickhouse-connect's cursor only backfills cursor.description for a
    zero-row result when the operation string starts with SELECT/WITH after
    stripping whitespace. SQL_QUERY_MUTATOR-inserted leading comments (e.g.
    query hash / workspace attribution) defeat that check. The retry SQL
    built by ``get_column_description_retry_sql`` must wrap the *exact*
    mutated SQL -- including all of its comments -- in a bare outer SELECT,
    without dropping or reordering anything, and without introducing a
    real-row probe.
    """
    from superset.db_engine_specs.clickhouse import ClickHouseConnectEngineSpec

    mutated_sql = (
        "-- query hash: abc123\n"
        "-- workspace_slug: acme-corp\n"
        "SELECT arrayElement(tags, 1) AS tag\n"
        "FROM events\n"
        "WHERE false\n"
        "LIMIT 1\n"
        "-- query hash: abc123"
    )

    retry_sql = ClickHouseConnectEngineSpec.get_column_description_retry_sql(
        mutated_sql
    )

    assert retry_sql is not None
    assert retry_sql.strip().upper().startswith("SELECT")
    # every line of the original mutated SQL -- comments included -- must
    # survive verbatim
    for line in mutated_sql.splitlines():
        assert line in retry_sql
    assert "where false" in retry_sql.lower()
    assert retry_sql.strip().lower().endswith("limit 0")


def test_base_engine_spec_has_no_column_description_retry_by_default() -> None:
    """
    The comment-safe retry is opt-in: engines that don't override
    ``get_column_description_retry_sql`` must keep returning ``None`` so
    ``get_columns_description`` never retries for them.
    """
    from superset.db_engine_specs.base import BaseEngineSpec

    assert BaseEngineSpec.get_column_description_retry_sql("SELECT 1") is None


def test_sampling_read_limit_override_base_spec_returns_none() -> None:
    from superset.db_engine_specs.base import BaseEngineSpec

    sql = "SELECT col FROM tbl LIMIT 100"
    assert BaseEngineSpec.apply_sampling_read_limit_override(sql) is None


@pytest.mark.parametrize(
    "spec_name",
    ["ClickHouseEngineSpec", "ClickHouseConnectEngineSpec"],
)
def test_sampling_read_limit_override_clickhouse_family(spec_name: str) -> None:
    from superset.db_engine_specs import clickhouse

    spec = getattr(clickhouse, spec_name)
    sql = "SELECT col FROM tbl LIMIT 100"
    assert spec.apply_sampling_read_limit_override(sql) == (
        "SELECT col FROM tbl LIMIT 100\nSETTINGS read_overflow_mode='break'"
    )


def test_sampling_read_limit_override_strips_statement_terminator() -> None:
    from superset.db_engine_specs.clickhouse import ClickHouseConnectEngineSpec

    assert ClickHouseConnectEngineSpec.apply_sampling_read_limit_override(
        "SELECT col FROM tbl LIMIT 100;\n"
    ) == ("SELECT col FROM tbl LIMIT 100\nSETTINGS read_overflow_mode='break'")


def test_sampling_read_limit_override_survives_trailing_comment() -> None:
    """
    The retry operates on the final mutated statement, which SQL mutators may
    terminate with a single-line comment; the SETTINGS clause must land on its
    own line so the comment cannot swallow it.
    """
    from superset.db_engine_specs.clickhouse import ClickHouseConnectEngineSpec

    sql = "SELECT col FROM tbl LIMIT 100\n-- query hash: abc123"
    result = ClickHouseConnectEngineSpec.apply_sampling_read_limit_override(sql)
    assert result is not None
    assert result.splitlines()[-1] == "SETTINGS read_overflow_mode='break'"


def test_sampling_read_limit_override_already_applied_returns_none() -> None:
    from superset.db_engine_specs.clickhouse import ClickHouseConnectEngineSpec

    sql = "SELECT col FROM tbl LIMIT 100"
    once = ClickHouseConnectEngineSpec.apply_sampling_read_limit_override(sql)
    assert once is not None
    assert ClickHouseConnectEngineSpec.apply_sampling_read_limit_override(once) is None


def test_sampling_read_limit_override_existing_settings_returns_none() -> None:
    """
    ClickHouse permits one SETTINGS clause per statement; SQL that already
    carries one (from any source) must not be retried with a second.
    """
    from superset.db_engine_specs.clickhouse import ClickHouseConnectEngineSpec

    sql = "SELECT col FROM tbl LIMIT 100 SETTINGS max_threads=2"
    assert ClickHouseConnectEngineSpec.apply_sampling_read_limit_override(sql) is None


def test_sampling_read_limit_override_ignores_settings_text_in_literals() -> None:
    """
    SETTINGS-clause-shaped text inside string literals or comments (e.g. a
    fetch_values_predicate value or a mutator comment) must not suppress the
    retry -- only a genuine statement-level clause counts.
    """
    from superset.db_engine_specs.clickhouse import ClickHouseConnectEngineSpec

    in_literal = (
        "SELECT DISTINCT col AS column_values FROM tbl "
        "WHERE note = 'try SETTINGS max_threads=4 for speed' LIMIT 100"
    )
    result = ClickHouseConnectEngineSpec.apply_sampling_read_limit_override(in_literal)
    assert result is not None
    assert result.endswith("SETTINGS read_overflow_mode='break'")

    in_comment = (
        "SELECT col FROM tbl LIMIT 100\n-- mutator note: SETTINGS max_threads=4"
    )
    result = ClickHouseConnectEngineSpec.apply_sampling_read_limit_override(in_comment)
    assert result is not None

    genuine = "SELECT col FROM tbl LIMIT 100 SETTINGS max_threads=4 -- note"
    assert (
        ClickHouseConnectEngineSpec.apply_sampling_read_limit_override(genuine) is None
    )


def test_sampling_read_limit_override_ignores_settings_named_column() -> None:
    """
    The existing-clause guard matches the ``SETTINGS <key> = ...`` clause
    shape, not the bare token, so a column named ``settings`` must not
    suppress the retry.
    """
    from superset.db_engine_specs.clickhouse import ClickHouseConnectEngineSpec

    sql = "SELECT DISTINCT settings AS column_values FROM tbl LIMIT 100"
    result = ClickHouseConnectEngineSpec.apply_sampling_read_limit_override(sql)
    assert result is not None
    assert result.endswith("SETTINGS read_overflow_mode='break'")

    filtered = "SELECT DISTINCT settings FROM tbl WHERE settings = 'a' LIMIT 100"
    result = ClickHouseConnectEngineSpec.apply_sampling_read_limit_override(filtered)
    assert result is not None


def _make_database(spec: Any, opt_out: bool = False) -> Any:
    """A minimal Database stand-in with the real retry methods bound."""
    from superset.models.core import Database

    class FakeDatabase:
        unique_name = "test_db"
        db_engine_spec = spec
        disable_sampling_read_limit_override = opt_out
        sampling_read_limit_retry_sql = Database.sampling_read_limit_retry_sql
        run_with_sampling_read_limit_retry = Database.run_with_sampling_read_limit_retry

    return FakeDatabase()


def test_database_sampling_read_limit_retry_sql_honors_opt_out() -> None:
    from superset.db_engine_specs.clickhouse import ClickHouseConnectEngineSpec

    sql = "SELECT col FROM tbl LIMIT 100"

    database = _make_database(ClickHouseConnectEngineSpec)
    retry_sql = database.sampling_read_limit_retry_sql(sql)
    assert retry_sql is not None
    assert retry_sql.endswith("SETTINGS read_overflow_mode='break'")

    database = _make_database(ClickHouseConnectEngineSpec, opt_out=True)
    assert database.sampling_read_limit_retry_sql(sql) is None


def test_database_sampling_read_limit_retry_sql_none_without_engine_support() -> None:
    from superset.db_engine_specs.base import BaseEngineSpec

    database = _make_database(BaseEngineSpec)
    assert database.sampling_read_limit_retry_sql("SELECT col FROM tbl") is None


def test_is_read_limit_error_base_spec_recognizes_nothing() -> None:
    from superset.db_engine_specs.base import BaseEngineSpec

    assert not BaseEngineSpec.is_read_limit_error(Exception("TOO_MANY_ROWS"))


READ_LIMIT_ERROR_MESSAGE = (
    "Code: 158. DB::Exception: Limit for rows (controlled by "
    "'max_rows_to_read' setting) exceeded. (TOO_MANY_ROWS)"
)


def test_is_read_limit_error_clickhouse_anchored_to_error_codes() -> None:
    from superset.db_engine_specs.clickhouse import ClickHouseConnectEngineSpec

    assert ClickHouseConnectEngineSpec.is_read_limit_error(
        Exception(READ_LIMIT_ERROR_MESSAGE)
    )
    assert ClickHouseConnectEngineSpec.is_read_limit_error(Exception("(TOO_MANY_ROWS)"))
    # A message merely mentioning the setting name is not a read-limit
    # rejection.
    assert not ClickHouseConnectEngineSpec.is_read_limit_error(
        Exception("Cannot modify 'max_rows_to_read' setting in readonly mode")
    )


def test_run_with_sampling_read_limit_retry_success_never_alters_sql() -> None:
    """
    Deployments whose sampling queries succeed (including readonly=1
    ClickHouse users) never see altered SQL.
    """
    from superset.db_engine_specs.clickhouse import ClickHouseConnectEngineSpec

    database = _make_database(ClickHouseConnectEngineSpec)
    executed: list[str] = []

    def run(sql: str) -> str:
        executed.append(sql)
        return "ok"

    result = database.run_with_sampling_read_limit_retry(
        "SELECT col FROM tbl LIMIT 100", run
    )
    assert result == "ok"
    assert executed == ["SELECT col FROM tbl LIMIT 100"]


def test_run_with_sampling_read_limit_retry_retries_on_read_limit() -> None:
    from superset.db_engine_specs.clickhouse import ClickHouseConnectEngineSpec

    database = _make_database(ClickHouseConnectEngineSpec)
    executed: list[str] = []

    def run(sql: str) -> str:
        executed.append(sql)
        if "SETTINGS" not in sql:
            raise Exception(READ_LIMIT_ERROR_MESSAGE)  # noqa: TRY002
        return "partial"

    result = database.run_with_sampling_read_limit_retry(
        "SELECT col FROM tbl LIMIT 100", run
    )
    assert result == "partial"
    assert len(executed) == 2
    assert executed[1].endswith("SETTINGS read_overflow_mode='break'")


def test_run_with_sampling_read_limit_retry_reraises_other_errors() -> None:
    from superset.db_engine_specs.clickhouse import ClickHouseConnectEngineSpec

    database = _make_database(ClickHouseConnectEngineSpec)

    def run(sql: str) -> str:
        raise ValueError("connection refused")

    with pytest.raises(ValueError, match="connection refused"):
        database.run_with_sampling_read_limit_retry("SELECT 1", run)


def test_run_with_sampling_read_limit_retry_surfaces_original_error() -> None:
    """
    When the retry itself fails (e.g. a readonly connection rejecting the
    in-query SETTINGS change), the original read-limit error is raised, so
    such deployments see the same failure they saw before the retry existed.
    """
    from superset.db_engine_specs.clickhouse import ClickHouseConnectEngineSpec

    database = _make_database(ClickHouseConnectEngineSpec)

    def run(sql: str) -> str:
        if "SETTINGS" in sql:
            raise Exception(  # noqa: TRY002
                "Cannot modify 'read_overflow_mode' setting in readonly mode. Code: 164"
            )
        raise Exception(READ_LIMIT_ERROR_MESSAGE)  # noqa: TRY002

    with pytest.raises(Exception, match="TOO_MANY_ROWS"):
        database.run_with_sampling_read_limit_retry("SELECT 1", run)


def test_run_with_sampling_read_limit_retry_honors_opt_out() -> None:
    from superset.db_engine_specs.clickhouse import ClickHouseConnectEngineSpec

    database = _make_database(ClickHouseConnectEngineSpec, opt_out=True)
    executed: list[str] = []

    def run(sql: str) -> str:
        executed.append(sql)
        raise Exception(READ_LIMIT_ERROR_MESSAGE)  # noqa: TRY002

    with pytest.raises(Exception, match="TOO_MANY_ROWS"):
        database.run_with_sampling_read_limit_retry("SELECT 1", run)
    assert executed == ["SELECT 1"]


def test_handle_boolean_filter() -> None:
    """
    Test that ClickHouse uses equality operators for boolean filters instead of IS.

    ClickHouse rejects the ``column IS true/false`` form, so boolean filters must
    render as ``column = true/false``.
    """
    from sqlalchemy import Boolean, Column

    from superset.db_engine_specs.clickhouse import ClickHouseBaseEngineSpec
    from superset.utils.core import FilterOperator

    bool_col = Column("test_col", Boolean)

    result_true = ClickHouseBaseEngineSpec.handle_boolean_filter(
        bool_col, FilterOperator.IS_TRUE, True
    )
    assert (
        str(result_true.compile(compile_kwargs={"literal_binds": True}))
        == "test_col = true"
    )

    result_false = ClickHouseBaseEngineSpec.handle_boolean_filter(
        bool_col, FilterOperator.IS_FALSE, False
    )
    assert (
        str(result_false.compile(compile_kwargs={"literal_binds": True}))
        == "test_col = false"
    )

    # Regression: the original bug also affects computed boolean columns like
    # `(is_cancelled = 1)`. Verify the equality operator also compiles
    # correctly when the "column" is a computed expression.
    from sqlalchemy import literal_column

    computed_col = literal_column("(is_cancelled = 1)")
    result_computed = ClickHouseBaseEngineSpec.handle_boolean_filter(
        computed_col, FilterOperator.IS_TRUE, True
    )
    assert (
        str(result_computed.compile(compile_kwargs={"literal_binds": True}))
        == "(is_cancelled = 1) = true"
    )


def test_use_equality_for_boolean_filters_property() -> None:
    """
    Test that ClickHouse has the use_equality_for_boolean_filters property set.
    """
    from superset.db_engine_specs.clickhouse import ClickHouseBaseEngineSpec

    assert ClickHouseBaseEngineSpec.use_equality_for_boolean_filters is True


def _compile(expr) -> str:
    return str(expr.compile(compile_kwargs={"literal_binds": True}))


def test_clickhouse_supports_multivalue_columns() -> None:
    from superset.db_engine_specs.clickhouse import (  # noqa: N813
        ClickHouseEngineSpec as spec,
    )

    assert spec.supports_multivalue_columns is True


def test_multivalue_contains_any_sql() -> None:
    from sqlalchemy import column

    from superset.db_engine_specs.clickhouse import (  # noqa: N813
        ClickHouseEngineSpec as spec,
    )

    expr = spec.array_contains_any(column("skills"), ["Driver", "Cook"])
    assert _compile(expr) == "hasAny(skills, array('Driver', 'Cook'))"


def test_multivalue_contains_all_sql() -> None:
    from sqlalchemy import column

    from superset.db_engine_specs.clickhouse import (  # noqa: N813
        ClickHouseEngineSpec as spec,
    )

    expr = spec.array_contains_all(column("skills"), ["Driver", "Cook"])
    assert _compile(expr) == "hasAll(skills, array('Driver', 'Cook'))"


def test_multivalue_contains_binds_parameters() -> None:
    """Values must be bound parameters, not inlined (SQL-injection safety)."""
    from sqlalchemy import column

    from superset.db_engine_specs.clickhouse import (  # noqa: N813
        ClickHouseEngineSpec as spec,
    )

    expr = spec.array_contains_any(column("skills"), ["Driver"])
    compiled = expr.compile()
    assert "Driver" not in str(compiled)
    assert "Driver" in compiled.params.values()


def test_multivalue_length_sql() -> None:
    from sqlalchemy import column

    from superset.db_engine_specs.clickhouse import (  # noqa: N813
        ClickHouseEngineSpec as spec,
    )

    expr = spec.array_length(column("skills"))
    assert _compile(expr) == "length(skills)"


@pytest.mark.parametrize(
    "native_type,expected",
    [
        ("Array(String)", GenericDataType.STRING),
        ("Array(Int32)", GenericDataType.NUMERIC),
        ("Array(UInt64)", GenericDataType.NUMERIC),
        ("Array(Decimal(10, 2))", GenericDataType.NUMERIC),
        ("Array(DateTime)", GenericDataType.TEMPORAL),
        ("Array(Enum8('a' = 1))", GenericDataType.STRING),
        # Wrappers around the element type don't change the generic type.
        ("Array(Nullable(Int64))", GenericDataType.NUMERIC),
        ("Array(LowCardinality(String))", GenericDataType.STRING),
        # Non-array / nested-array types have no array element type.
        ("String", None),
        ("Map(String, Array(String))", None),
    ],
)
def test_multivalue_get_array_element_type(
    native_type: str, expected: GenericDataType | None
) -> None:
    from superset.db_engine_specs.clickhouse import (  # noqa: N813
        ClickHouseEngineSpec as spec,
    )

    assert spec.get_array_element_type(native_type) == expected


def test_multivalue_array_explode_sql() -> None:
    """array_explode compiles to ``arrayJoin(col)`` (element expansion)."""
    from sqlalchemy import column

    from superset.db_engine_specs.clickhouse import (  # noqa: N813
        ClickHouseEngineSpec as spec,
    )

    expr = spec.array_explode(column("scores"))
    assert _compile(expr) == "arrayJoin(scores)"


def test_multivalue_contains_any_numeric_coercion_sql() -> None:
    """Numeric-array element values must render as numbers, not quoted strings."""
    from sqlalchemy import column

    from superset.db_engine_specs.clickhouse import (  # noqa: N813
        ClickHouseEngineSpec as spec,
    )

    # Simulate values already coerced to numbers (as helpers.py does via the
    # element type) and confirm the emitted array literal is numeric.
    expr = spec.array_contains_any(column("scores"), [5, 6])
    assert _compile(expr) == "hasAny(scores, array(5, 6))"


def test_get_cancel_query_id_mints_a_uuid_without_a_round_trip() -> None:
    """
    No SQL should be issued to obtain the id: ClickHouse never hands one
    back, the id is entirely client-chosen (verified against a real server
    in tests/testcontainers/db_engine_specs/test_clickhouse.py).
    """
    import uuid

    from superset.db_engine_specs.clickhouse import (  # noqa: N813
        ClickHouseConnectEngineSpec as spec,
    )
    from superset.models.sql_lab import Query

    query = Query()
    query.id = 1
    cursor_mock = Mock()
    cancel_query_id = spec.get_cancel_query_id(cursor_mock, query)

    assert cancel_query_id is not None
    assert uuid.UUID(cancel_query_id).version == 4
    cursor_mock.execute.assert_not_called()


def test_get_cancel_query_id_declines_for_the_gtf_chart_data_stub() -> None:
    """
    `superset.tasks.query_cancel._CancellationQuery` stubs `query.id` as
    `None` for the GTF chart-data path, which dispatches through the base
    `execute()` rather than `execute_with_cursor` and so never forwards a
    `settings` kwarg. An id minted for that path would never reach the
    driver, so `cancel_query`'s `KILL QUERY WHERE query_id = ...` would have
    nothing real to kill and would still report success via its "nothing to
    confirm" fallback -- worse than the pre-existing, honest non-cancellable
    behavior. Decline by returning `None` instead.
    """
    from superset.db_engine_specs.clickhouse import (  # noqa: N813
        ClickHouseConnectEngineSpec as spec,
    )
    from superset.models.sql_lab import Query

    cursor_mock = Mock()
    query = Query()
    assert query.id is None

    assert spec.get_cancel_query_id(cursor_mock, query) is None
    cursor_mock.execute.assert_not_called()


def test_execute_with_cursor_forwards_recorded_cancel_id_as_query_id_setting() -> None:
    """
    `execute_with_cursor` is the only place that can thread the id recorded
    by `get_cancel_query_id` into the driver -- the base `execute`/
    `execute_with_cursor` pair (superset/db_engine_specs/base.py) never
    forwards per-query kwargs to `cursor.execute()`. Without this, the id
    Superset records in `query.extra` would never reach the server, and
    `KILL QUERY WHERE query_id = ...` would have nothing real to kill.
    """
    from superset.db_engine_specs.clickhouse import (  # noqa: N813
        ClickHouseConnectEngineSpec as spec,
    )
    from superset.models.sql_lab import Query

    query = Query()
    query.id = 1
    query.set_extra_json_key("cancel_query", "d14b9e5b-47ec-478e-bc7c-f8b56be98576")
    cursor_mock = Mock()

    spec.execute_with_cursor(cursor_mock, "SELECT 1", query)

    cursor_mock.execute.assert_called_once_with(
        "SELECT 1",
        settings={"query_id": "d14b9e5b-47ec-478e-bc7c-f8b56be98576"},
    )


def test_execute_with_cursor_omits_settings_when_no_cancel_id_recorded() -> None:
    from superset.db_engine_specs.clickhouse import (  # noqa: N813
        ClickHouseConnectEngineSpec as spec,
    )
    from superset.models.sql_lab import Query

    query = Query()
    query.id = 1
    cursor_mock = Mock()

    spec.execute_with_cursor(cursor_mock, "SELECT 1", query)

    cursor_mock.execute.assert_called_once_with("SELECT 1", settings=None)


def test_execute_with_cursor_refuses_to_dispatch_an_already_stopped_query() -> None:
    """
    The window this closes: the per-block loop's own STOPPED check
    (sql_lab.py, which already ran once before this call) can pass, and
    then Stop can be clicked and committed before the statement below is
    actually sent. Unlike Postgres/MySQL (whose cancel_query() kills the
    whole connection, so a cursor.execute() landing in this window fails
    outright and gets caught upstream), ClickHouse's KILL QUERY has no such
    side effect when nothing has matched yet -- without this check, the
    statement would be sent and run to completion even though Superset
    already told the user it stopped.
    """
    from superset.common.db_query_status import QueryStatus
    from superset.db_engine_specs.clickhouse import (  # noqa: N813
        ClickHouseConnectEngineSpec as spec,
        ClickHouseQueryStoppedBeforeDispatchError,
    )
    from superset.models.sql_lab import Query

    query = Query()
    query.id = 1
    query.status = QueryStatus.STOPPED
    cursor_mock = Mock()

    with patch("superset.db_engine_specs.clickhouse.db.session.refresh"):
        with pytest.raises(ClickHouseQueryStoppedBeforeDispatchError):
            spec.execute_with_cursor(cursor_mock, "SELECT 1", query)

    # The real assertion: the statement must never reach the driver.
    cursor_mock.execute.assert_not_called()


def test_execute_with_cursor_dispatches_normally_when_not_stopped() -> None:
    from superset.common.db_query_status import QueryStatus
    from superset.db_engine_specs.clickhouse import (  # noqa: N813
        ClickHouseConnectEngineSpec as spec,
    )
    from superset.models.sql_lab import Query

    query = Query()
    query.id = 1
    query.status = QueryStatus.RUNNING
    cursor_mock = Mock()

    with patch("superset.db_engine_specs.clickhouse.db.session.refresh"):
        spec.execute_with_cursor(cursor_mock, "SELECT 1", query)

    cursor_mock.execute.assert_called_once_with("SELECT 1", settings=None)


@with_config({"QUERY_LOG_COMMENT_FUNC": lambda database, context: "chart 12"})
@pytest.mark.parametrize("server_settings", [{"log_comment": Mock(readonly=0)}, {}])
def test_execute_sends_log_comment(server_settings: dict[str, Any]) -> None:
    from superset.db_engine_specs.clickhouse import (  # noqa: N813
        ClickHouseConnectEngineSpec as spec,
    )

    cursor_mock = Mock()
    cursor_mock.client.server_settings = server_settings

    spec.execute(cursor_mock, "SELECT 1", Mock(), settings={"query_id": "abc"})

    cursor_mock.execute.assert_called_once_with(
        "SELECT 1",
        settings={"log_comment": "chart 12", "query_id": "abc"},
    )


@with_config({"QUERY_LOG_COMMENT_FUNC": lambda database, context: "chart 12"})
def test_execute_keeps_explicit_log_comment() -> None:
    from superset.db_engine_specs.clickhouse import (  # noqa: N813
        ClickHouseConnectEngineSpec as spec,
    )

    cursor_mock = Mock()
    cursor_mock.client.server_settings = {"log_comment": Mock(readonly=0)}

    spec.execute(cursor_mock, "SELECT 1", Mock(), settings={"log_comment": "mine"})

    cursor_mock.execute.assert_called_once_with(
        "SELECT 1", settings={"log_comment": "mine"}
    )


@with_config({"QUERY_LOG_COMMENT_FUNC": lambda database, context: "chart 12"})
def test_execute_skips_log_comment_when_readonly(
    caplog: pytest.LogCaptureFixture,
) -> None:
    from superset.db_engine_specs.clickhouse import (  # noqa: N813
        ClickHouseConnectEngineSpec as spec,
    )

    cursor_mock = Mock()
    cursor_mock.client.server_settings = {"log_comment": Mock(readonly=1)}
    database = Mock()
    database.database_name = "analytics"

    spec.execute(cursor_mock, "SELECT 1", database)

    cursor_mock.execute.assert_called_once_with("SELECT 1", settings=None)
    assert "read-only for the user of database analytics" in caplog.text


@with_config({"QUERY_LOG_COMMENT_FUNC": lambda database, context: json.dumps(context)})
def test_execute_with_cursor_sends_sqllab_query_id_in_log_comment() -> None:
    from superset.db_engine_specs.clickhouse import (  # noqa: N813
        ClickHouseConnectEngineSpec as spec,
    )
    from superset.models.sql_lab import Query

    query = Query()
    query.id = 7
    query.set_extra_json_key("cancel_query", "d14b9e5b-47ec-478e-bc7c-f8b56be98576")
    cursor_mock = Mock()
    cursor_mock.client.server_settings = {"log_comment": Mock(readonly=0)}

    spec.execute_with_cursor(cursor_mock, "SELECT 1", query)

    cursor_mock.execute.assert_called_once_with(
        "SELECT 1",
        settings={
            "log_comment": '{"sqllab_query_id": 7}',
            "query_id": "d14b9e5b-47ec-478e-bc7c-f8b56be98576",
        },
    )


def test_cancel_query_issues_kill_query_sync_for_the_recorded_id() -> None:
    """
    SYNC is required: the default ASYNC mode returns immediately with
    kill_status="waiting", before ClickHouse has confirmed the query is
    actually gone -- verified empirically against a real server (see
    RCA.md). Without SYNC, cancel_query's return value would be meaningless.
    """
    from superset.db_engine_specs.clickhouse import (  # noqa: N813
        ClickHouseConnectEngineSpec as spec,
    )
    from superset.models.sql_lab import Query

    cursor_mock = Mock()
    cancel_query_id = "d14b9e5b-47ec-478e-bc7c-f8b56be98576"
    cursor_mock.fetchall.return_value = [
        ["finished", cancel_query_id, "default", "SELECT 1"]
    ]

    assert spec.cancel_query(cursor_mock, Query(), cancel_query_id) is True
    cursor_mock.execute.assert_called_once_with(
        f"KILL QUERY WHERE query_id = '{cancel_query_id}' SYNC"
    )


def test_cancel_query_returns_false_when_kill_status_not_confirmed() -> None:
    """
    A real process matched our query_id, but ClickHouse itself reports it
    couldn't confirm termination (e.g. `cant_cancel`) -- there's positive
    evidence the query may still be running, so this must not report
    success just because `cursor.execute()` didn't raise.
    """
    from superset.db_engine_specs.clickhouse import (  # noqa: N813
        ClickHouseConnectEngineSpec as spec,
    )
    from superset.models.sql_lab import Query

    cancel_query_id = "d14b9e5b-47ec-478e-bc7c-f8b56be98576"

    for kill_status in ("waiting", "cant_cancel", "pending", "unknown_status"):
        cursor_mock = Mock()
        cursor_mock.fetchall.return_value = [
            [kill_status, cancel_query_id, "default", "SELECT 1"]
        ]
        assert spec.cancel_query(cursor_mock, Query(), cancel_query_id) is False, (
            f"kill_status={kill_status!r} must not report success"
        )


def test_cancel_query_returns_true_when_nothing_matched() -> None:
    """
    No row with a recognizable kill_status -- either a genuinely empty
    result (no process matched, e.g. the query already finished on its
    own) or clickhouse-connect==1.9.0's own synthesized "stats" row (its
    DB-API cursor returns a 1-row summary derived from the
    X-ClickHouse-Summary response header instead of an empty list when the
    real HTTP body is empty -- verified empirically against a real server,
    see RCA.md). Both mean "nothing to confirm", which is treated as
    success so SQL Lab doesn't get stuck believing an already-finished
    query is still running.

    `Query()` here is transient (never added to a session), so the
    best-effort `db.session.refresh(query)` follow-up check (see the next
    two tests) raises and is caught, falling back to this same True --
    exercising that fallback path, not bypassing it.
    """
    from superset.db_engine_specs.clickhouse import (  # noqa: N813
        ClickHouseConnectEngineSpec as spec,
    )
    from superset.models.sql_lab import Query

    cancel_query_id = "d14b9e5b-47ec-478e-bc7c-f8b56be98576"

    # Case 1: a genuinely empty result.
    cursor_mock = Mock()
    cursor_mock.fetchall.return_value = []
    assert spec.cancel_query(cursor_mock, Query(), cancel_query_id) is True

    # Case 2: clickhouse-connect's synthesized X-ClickHouse-Summary stats
    # row -- same 9-column shape observed against a real server, first
    # column is an int (a row count), never a kill_status string.
    cursor_mock = Mock()
    cursor_mock.fetchall.return_value = [[1, 834, 0, 0, 0, 0, 0, 1686330, "some-id"]]
    assert spec.cancel_query(cursor_mock, Query(), cancel_query_id) is True


def test_cancel_query_returns_false_when_query_finished_during_kill_round_trip() -> (
    None
):
    """
    The narrow race this guards: KILL QUERY SYNC finds no match because the
    query finished -- with a real result already committed -- *during* the
    round-trip itself, after QueryDAO.stop_query()'s own already-complete
    guard ran (it only checks once, before calling cancel_query(), and never
    re-checks after). Returning True here would make that caller
    unconditionally overwrite the just-committed status with STOPPED.
    """
    from superset.common.db_query_status import QueryStatus
    from superset.db_engine_specs.clickhouse import (  # noqa: N813
        ClickHouseConnectEngineSpec as spec,
    )
    from superset.models.sql_lab import Query

    cancel_query_id = "d14b9e5b-47ec-478e-bc7c-f8b56be98576"

    for terminal_status in (
        QueryStatus.SUCCESS,
        QueryStatus.FAILED,
        QueryStatus.TIMED_OUT,
    ):
        query = Query()
        query.status = terminal_status
        cursor_mock = Mock()
        cursor_mock.fetchall.return_value = []

        with patch("superset.db_engine_specs.clickhouse.db.session.refresh"):
            assert spec.cancel_query(cursor_mock, query, cancel_query_id) is False, (
                f"status={terminal_status!r} must not be overwritten"
            )


def test_cancel_query_returns_true_when_refresh_shows_still_running() -> None:
    """
    The common case: the refresh succeeds and shows the query is still
    genuinely RUNNING (or STOPPED already) -- nothing matched because it
    hadn't registered yet, or some other benign reason, not because a
    result was raced. This must stay True, or routine stops would start
    spuriously failing.
    """
    from superset.common.db_query_status import QueryStatus
    from superset.db_engine_specs.clickhouse import (  # noqa: N813
        ClickHouseConnectEngineSpec as spec,
    )
    from superset.models.sql_lab import Query

    cancel_query_id = "d14b9e5b-47ec-478e-bc7c-f8b56be98576"

    query = Query()
    query.status = QueryStatus.RUNNING
    cursor_mock = Mock()
    cursor_mock.fetchall.return_value = []

    with patch("superset.db_engine_specs.clickhouse.db.session.refresh"):
        assert spec.cancel_query(cursor_mock, query, cancel_query_id) is True


def test_cancel_query_rejects_non_uuid_ids() -> None:
    """
    Defense-in-depth against injection via a tampered/forged cancel id --
    mirrors every other engine's own id-shaped validation (e.g. Postgres/
    MySQL's `^\\d+$` for their integer ids).
    """
    from superset.db_engine_specs.clickhouse import (  # noqa: N813
        ClickHouseConnectEngineSpec as spec,
    )
    from superset.models.sql_lab import Query

    cursor_mock = Mock()

    assert (
        spec.cancel_query(cursor_mock, Query(), "1; DROP TABLE system.processes")
        is False
    )
    cursor_mock.execute.assert_not_called()


def test_cancel_query_returns_false_on_driver_error() -> None:
    from superset.db_engine_specs.clickhouse import (  # noqa: N813
        ClickHouseConnectEngineSpec as spec,
    )
    from superset.models.sql_lab import Query

    cursor_mock = Mock()
    cursor_mock.execute.side_effect = Exception("boom")

    assert (
        spec.cancel_query(cursor_mock, Query(), "d14b9e5b-47ec-478e-bc7c-f8b56be98576")
        is False
    )


def test_legacy_clickhouse_engine_spec_has_no_cancel_support() -> None:
    """
    The legacy `clickhouse-sqlalchemy` driver's cursor (`ClickHouseEngineSpec`,
    the non-recommended "clickhouse" engine) has a different `execute()`
    signature with no `settings` kwarg, and only generates its own query id
    internally inside `execute()` -- it isn't available beforehand the way
    `has_query_id_before_execute` (the base default both engines use)
    requires. Passing a `settings` kwarg to that driver's cursor would raise
    a TypeError, so the cancel overrides below live on
    `ClickHouseConnectEngineSpec` only; this locks in that the legacy engine
    still falls through to the inert base defaults rather than inheriting
    something that would break it.
    """
    from superset.db_engine_specs.clickhouse import (  # noqa: N813
        ClickHouseEngineSpec as spec,
    )
    from superset.models.sql_lab import Query

    cursor_mock = Mock()
    assert spec.get_cancel_query_id(cursor_mock, Query()) is None
    assert spec.cancel_query(cursor_mock, Query(), "123") is False


@pytest.mark.parametrize(
    "native_type",
    [
        "AggregateFunction(quantileTiming, UInt16)",
        "AggregateFunction(uniqHLL12, String)",
        "AGGREGATEFUNCTION",
    ],
)
def test_aggregate_function_column_spec(native_type: str) -> None:
    from superset.db_engine_specs.clickhouse import (  # noqa: N813
        AggregateFunctionState,
        ClickHouseConnectEngineSpec as spec,
    )

    assert_column_spec(
        spec,
        native_type,
        AggregateFunctionState,
        None,
        GenericDataType.NUMERIC,
        False,
    )
    assert AggregateFunctionState().compile() == "AggregateFunction"


def test_select_star_finalizes_aggregate_function_columns() -> None:
    from clickhouse_connect.cc_sqlalchemy.datatypes.base import sqla_type_from_name
    from clickhouse_connect.cc_sqlalchemy.dialect import ClickHouseDialect

    from superset.db_engine_specs.clickhouse import (  # noqa: N813
        ClickHouseConnectEngineSpec as spec,
    )
    from superset.sql.parse import Table
    from superset.superset_typing import ResultSetColumnType

    dialect = ClickHouseDialect()
    database = Mock()
    database.compile_sqla_query = lambda query, catalog, schema: str(
        query.compile(dialect=dialect, compile_kwargs={"literal_binds": True})
    )
    cols: list[ResultSetColumnType] = [
        {
            "name": name,
            "column_name": name,
            "type": sqla_type_from_name(native_type),
            "is_dttm": False,
        }
        for name, native_type in [
            ("rows", "SimpleAggregateFunction(sum, UInt64)"),
            ("rtt", "AggregateFunction(quantileTiming, UInt16)"),
        ]
    ]

    sql = spec.select_star(
        database=database,
        table=Table("t"),
        dialect=dialect,
        limit=10,
        show_cols=True,
        indent=False,
        latest_partition=False,
        cols=cols,
    )

    assert sql == (
        "SELECT `rows`, finalizeAggregation(`rtt`) AS `rtt` \nFROM `t`\n LIMIT 10"
    )


@pytest.mark.parametrize(
    "query, expected_sql",
    [
        (
            {
                "columns": ["ts", "rtt"],
                "metrics": None,
                "orderby": [("rtt", False)],
                "filter": [{"col": "rtt", "op": ">", "val": 500}],
            },
            "SELECT `ts` AS `ts`, finalizeAggregation(`rtt`) AS `rtt__` \n"
            "FROM `default`.`t` \nWHERE `rtt` > 500 ORDER BY `rtt` DESC\n LIMIT 10",
        ),
        (
            {
                "columns": ["rtt"],
                "metrics": ["p50"],
                "orderby": [("p50", False)],
                "filter": [{"col": "k", "op": "IN", "val": [1, 2]}],
            },
            "SELECT finalizeAggregation(`rtt`) AS `rtt__`, "
            "quantileTimingMerge(0.5)(rtt) AS `p50` \n"
            "FROM `default`.`t` \nWHERE `k` IN (1, 2) GROUP BY `rtt` "
            "ORDER BY `p50` DESC\n LIMIT 10",
        ),
        (
            {
                "columns": ["k", "rtt", "rtt_p50"],
                "metrics": None,
                "orderby": [("k", True)],
                "filter": [],
            },
            "SELECT `k` AS `k`, finalizeAggregation(`rtt`) AS `rtt__`, "
            "(finalizeAggregation(rtt)) AS `rtt_p50__` \n"
            "FROM `default`.`t` ORDER BY `k` ASC\n LIMIT 10",
        ),
    ],
    ids=["raw_filter_orderby", "merge_metric", "calculated_column"],
)
def test_dataset_query_finalizes_aggregate_function_columns(
    app_context: None,
    query: dict[str, Any],
    expected_sql: str,
) -> None:
    from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn
    from superset.models.core import Database

    table = SqlaTable(
        database=Database(
            database_name="ch", sqlalchemy_uri="clickhousedb://localhost/default"
        ),
        schema="default",
        table_name="t",
        columns=[
            TableColumn(column_name="ts", type="DATETIME", is_dttm=True),
            TableColumn(column_name="k", type="UINT8"),
            TableColumn(column_name="rtt", type="AGGREGATEFUNCTION"),
            TableColumn(
                column_name="rtt_p50",
                type="AGGREGATEFUNCTION",
                expression="finalizeAggregation(rtt)",
            ),
        ],
        metrics=[
            SqlMetric(metric_name="p50", expression="quantileTimingMerge(0.5)(rtt)")
        ],
    )

    sqlaq = table.get_sqla_query(**query, is_timeseries=False, row_limit=10, extras={})

    assert sqlaq.labels_expected == query["columns"] + (query["metrics"] or [])
    assert table.database.compile_sqla_query(sqlaq.sqla_query) == expected_sql


def test_connect_get_table_names_excludes_views() -> None:
    """
    clickhouse-connect lists views in both `get_table_names` (`SHOW TABLES`) and
    `get_view_names`; each view must be listed once, as a view.
    """
    from superset.db_engine_specs.clickhouse import ClickHouseConnectEngineSpec

    inspector = Mock()
    inspector.get_table_names.return_value = ["t1", "v1", "mv1"]
    inspector.get_view_names.return_value = ["v1"]
    database = Mock()

    assert ClickHouseConnectEngineSpec.get_table_names(
        database, inspector, "default"
    ) == {"t1", "mv1"}
    assert ClickHouseConnectEngineSpec.get_view_names(
        database, inspector, "default"
    ) == {"v1"}


def test_connect_spec_resolves_grain_addons_configured_for_clickhouse(
    mocker: Any, app_context: None
) -> None:
    """
    Connections migrated from the legacy spec keep the custom grains operators
    configured under the ``clickhouse`` engine name, while ``clickhousedb``
    entries take precedence.
    """
    from flask import current_app

    from superset.connectors.sqla.partition_mapping import grain_bucket_width
    from superset.db_engine_specs.clickhouse import (
        ClickHouseConnectEngineSpec,
        ClickHouseEngineSpec,
    )

    mocker.patch.dict(
        current_app.config,
        {
            "TIME_GRAIN_ADDON_EXPRESSIONS": {
                "clickhouse": {
                    "PT2S": "legacy-2s({col})",
                    "P1D": "legacy-day({col})",
                    "P1W": "legacy-week({col})",
                },
                "clickhousedb": {"P1D": "connect-day({col})"},
            },
            "TIME_GRAIN_DENYLIST": [],
        },
    )

    grains = ClickHouseConnectEngineSpec.get_time_grain_expressions()
    assert grains["PT2S"] == "legacy-2s({col})"
    assert grains["P1D"] == "connect-day({col})"
    # the legacy spec does not pick up the newer engine's entries
    legacy_grains = ClickHouseEngineSpec.get_time_grain_expressions()
    assert legacy_grains["P1D"] == "legacy-day({col})"
    # an operator-redefined grain has no known width on either spec
    assert grain_bucket_width("P1D", "clickhousedb") is None
    assert grain_bucket_width("PT2S", "clickhousedb") is None
    # a built-in grain redefined only under the legacy key is still redefined
    # for clickhousedb, so its width is unknown there too
    assert grain_bucket_width("P1W", "clickhousedb") is None
    assert grain_bucket_width("P1M", "clickhousedb") is not None


def test_clickhouse_connect_resolves_clickhouse_disallowed_defaults() -> None:
    """
    The denylist lookups key by ``db_engine_spec.engine``, which is
    ``"clickhousedb"`` for clickhouse-connect, so the ClickHouse defaults must be
    mirrored onto it.
    """
    from superset.config import DISALLOWED_SQL_FUNCTIONS
    from superset.db_engine_specs.clickhouse import (
        ClickHouseConnectEngineSpec,
        ClickHouseEngineSpec,
    )

    connect = DISALLOWED_SQL_FUNCTIONS[ClickHouseConnectEngineSpec.engine]
    native = DISALLOWED_SQL_FUNCTIONS[ClickHouseEngineSpec.engine]
    assert connect == native
    assert connect is not native
    assert "remote" in connect


def test_connect_supports_file_upload() -> None:
    """
    File upload is disabled on the legacy clickhouse-sqlalchemy spec but
    re-enabled on the clickhouse-connect spec, whose driver can insert data.
    """
    from superset.db_engine_specs.clickhouse import (
        ClickHouseConnectEngineSpec,
        ClickHouseEngineSpec,
    )

    assert ClickHouseEngineSpec.supports_file_upload is False
    assert ClickHouseConnectEngineSpec.supports_file_upload is True
    assert (
        ClickHouseConnectEngineSpec.get_public_information()["supports_file_upload"]
        is True
    )


def test_connect_does_not_advertise_multivalues_insert() -> None:
    """
    The clickhouse-connect dialect rejects multi-values inserts, so the spec
    must keep advertising ``supports_multivalues_insert = False``: flipping it
    on makes ``BaseEngineSpec.df_to_sql`` pass ``method="multi"`` to pandas,
    which raises before any row reaches ClickHouse.
    """
    from superset.db_engine_specs.clickhouse import ClickHouseConnectEngineSpec

    assert ClickHouseConnectEngineSpec.supports_multivalues_insert is False


def test_connect_get_columns_reflects_through_a_connection(
    mocker: MockerFixture,
) -> None:
    """
    Reflection is rebound to an explicit ``Connection``. clickhouse-connect's
    inspector runs its reflection queries with ``Engine.execute()``, which the
    2.0-style engine Superset builds does not implement, so reflecting an
    ``Engine``-bound inspector (the post-upload ``fetch_metadata`` step) would
    otherwise raise ``NotImplementedError``.
    """
    from sqlalchemy import create_engine, inspect as sqla_inspect
    from sqlalchemy.engine import Connection

    from superset.db_engine_specs.base import BaseEngineSpec
    from superset.db_engine_specs.clickhouse import ClickHouseConnectEngineSpec

    columns = [{"column_name": "a"}]
    base_get_columns = mocker.patch.object(
        BaseEngineSpec, "get_columns", return_value=columns
    )
    engine = create_engine("sqlite://")

    result = ClickHouseConnectEngineSpec.get_columns(
        sqla_inspect(engine), Table("t"), {"opt": 1}
    )

    assert result == columns
    inspector, table, options = base_get_columns.call_args.args
    assert isinstance(inspector.bind, Connection)
    # The table and the caller's options are forwarded untouched.
    assert table.table == "t"
    assert options == {"opt": 1}
    # The connection is opened for reflection only, and released afterwards.
    assert inspector.bind.closed is True


def test_connect_get_columns_accepts_a_connection_bound_inspector(
    mocker: MockerFixture,
) -> None:
    """
    An inspector already bound to a ``Connection`` reaches the engine through
    ``bind.engine``, and the caller's own connection is left open.
    """
    from sqlalchemy import create_engine, inspect as sqla_inspect
    from sqlalchemy.engine import Connection

    from superset.db_engine_specs.base import BaseEngineSpec
    from superset.db_engine_specs.clickhouse import ClickHouseConnectEngineSpec

    base_get_columns = mocker.patch.object(
        BaseEngineSpec, "get_columns", return_value=[]
    )
    engine = create_engine("sqlite://")

    with engine.connect() as connection:
        ClickHouseConnectEngineSpec.get_columns(sqla_inspect(connection), Table("t"))

        reflection_inspector = base_get_columns.call_args.args[0]
        assert isinstance(reflection_inspector.bind, Connection)
        assert reflection_inspector.bind is not connection
        assert connection.closed is False


@pytest.mark.parametrize(
    "series,expected",
    [
        (pd.Series([True, False]), "Nullable(Bool)"),
        (pd.Series([1, 2]), "Nullable(Int64)"),
        (pd.Series([-1, 2], dtype="int32"), "Nullable(Int64)"),
        # 9223372036854775808 overflows Int64 and is read back as uint64.
        (pd.Series([9223372036854775808], dtype="uint64"), "Nullable(Decimal(20, 0))"),
        (pd.Series([1.5, 2.5]), "Nullable(Float64)"),
        # Integers with a missing value are float64 in pandas.
        (pd.Series([1, np.nan]), "Nullable(Float64)"),
        (
            pd.Series(pd.to_datetime(["2021-01-01", "2021-01-02"])),
            "Nullable(DateTime64(6))",
        ),
        (
            pd.Series(pd.to_datetime(["2021-01-01T00:00:00Z"])),
            "Nullable(DateTime64(6))",
        ),
        # Object columns that actually hold dates/datetimes.
        (pd.Series([date(2021, 1, 1), date(2021, 1, 2)]), "Nullable(DateTime64(6))"),
        (
            pd.Series([datetime(2021, 1, 1, 3, 4, 5), None]),
            "Nullable(DateTime64(6))",
        ),
        (pd.Series(["x", "y"]), "Nullable(String)"),
        (pd.Series([], dtype="object"), "Nullable(String)"),
        # Mixed object columns fall back to String rather than silently
        # rounding or overflowing.
        (pd.Series([1, "x"]), "Nullable(String)"),
    ],
)
def test_clickhouse_column_type(series: pd.Series, expected: str) -> None:
    """
    Pandas dtypes map to concrete ClickHouse types, every one of them wrapped in
    ``Nullable`` so missing values round-trip as NULL instead of a coerced
    default.
    """
    from superset.db_engine_specs.clickhouse import ClickHouseConnectEngineSpec

    assert ClickHouseConnectEngineSpec._clickhouse_column_type(series) == expected


# Sentinel for rows that were in a table before the upload started, so a test
# can tell "the original data survived" from "something new was written here".
PRE_EXISTING = object()


class FakeClickHouseClient:
    """A stand-in for the native ``clickhouse_connect`` client.

    Tracks which tables exist, what each one holds and what column types each
    declares, so the upload paths can be asserted on their outcome -- "does the
    user still have their data?" -- rather than only on the order of the
    statements issued.

    ``insert_df`` is as strict as the real driver's column writers, which take
    a declared type at its word: the ``String`` writer calls ``encode()`` on
    every value and the ``DateTime`` writers call ``timestamp()``. A frame that
    doesn't satisfy its table's schema fails here the way it fails against a
    server.
    """

    _CREATE = re.compile(
        r"^CREATE TABLE (?P<name>.+?) \((?P<columns>.*)\) "
        r"ENGINE = MergeTree ORDER BY tuple\(\)$"
    )
    _COLUMN = re.compile(r"^`(?P<name>(?:[^`\\]|\\.)*)` (?P<type>.+)$")
    _DROP = re.compile(r"^DROP TABLE (?:IF EXISTS )?(?P<name>.+)$")
    _EXISTS = re.compile(r"^EXISTS TABLE (?P<name>.+)$")
    _EXCHANGE = re.compile(r"^EXCHANGE TABLES (?P<left>.+) AND (?P<right>.+)$")
    _RENAME = re.compile(r"^RENAME TABLE (?P<source>.+) TO (?P<target>.+)$")
    _DESCRIBE = re.compile(r"^DESCRIBE TABLE (?P<name>.+)$")
    # Leading storage wrappers; the matching closing parens are at the end, so
    # a prefix match is enough for the ``startswith``/``==`` checks below.
    _WRAPPERS = re.compile(r"^(?:LowCardinality\(|Nullable\()+")

    def __init__(self, exists: bool = False) -> None:
        self.commands: list[str] = []
        self.queries: list[str] = []
        self.inserts: list[tuple[str, pd.DataFrame, Optional[str]]] = []
        # Maps a qualified table name to the rows it holds. Tables that existed
        # before the upload are seeded with a sentinel so they can be told
        # apart from anything this upload created.
        self.tables: dict[str, Any] = {"`t`": PRE_EXISTING} if exists else {}
        # Maps a qualified table name to its column names and ClickHouse types,
        # as DESCRIBE TABLE reports them. Filled in by CREATE, or seeded by a
        # test to stand for a table the user created themselves.
        self.schemas: dict[str, dict[str, str]] = {}
        # Failures to simulate.
        self.insert_error: Optional[Exception] = None
        self.exchange_error: Optional[Exception] = None
        # Off for tests that assert what reaches the driver, not how the
        # driver would react to it.
        self.check_types = True

    @property
    def exists(self) -> bool:
        return "`t`" in self.tables

    @exists.setter
    def exists(self, value: bool) -> None:
        if value:
            self.tables["`t`"] = PRE_EXISTING
        else:
            self.tables.pop("`t`", None)

    def command(self, sql: str) -> Any:
        self.commands.append(sql)
        if match := self._EXISTS.match(sql):
            return 1 if match.group("name") in self.tables else 0
        if match := self._CREATE.match(sql):
            self.tables[match.group("name")] = None
            self.schemas[match.group("name")] = self._parse_columns(
                match.group("columns")
            )
        elif match := self._DROP.match(sql):
            self.tables.pop(match.group("name"), None)
            self.schemas.pop(match.group("name"), None)
        elif match := self._EXCHANGE.match(sql):
            if self.exchange_error:
                raise self.exchange_error
            left, right = match.group("left"), match.group("right")
            self.tables[left], self.tables[right] = (
                self.tables[right],
                self.tables[left],
            )
            self.schemas[left], self.schemas[right] = (
                self.schemas.get(right, {}),
                self.schemas.get(left, {}),
            )
        elif match := self._RENAME.match(sql):
            source, target = match.group("source"), match.group("target")
            self.tables[target] = self.tables.pop(source)
            self.schemas[target] = self.schemas.pop(source, {})
        return None

    def query(self, sql: str) -> Any:
        self.queries.append(sql)
        match = self._DESCRIBE.match(sql)
        assert match, f"unexpected query: {sql}"
        # DESCRIBE TABLE reports name, type, default_type, default_expression,
        # comment, codec_expression and ttl_expression for each column.
        columns = self.schemas.get(match.group("name"), {})
        return SimpleNamespace(
            result_rows=[
                (name, ch_type, "", "", "", "", "") for name, ch_type in columns.items()
            ]
        )

    def insert_df(
        self, table: str, df: pd.DataFrame, database: Optional[str] = None
    ) -> None:
        if self.insert_error:
            raise self.insert_error
        if self.check_types:
            self._check_against_schema(table, df)
        self.inserts.append((table, df, database))
        self.tables[table] = df

    @classmethod
    def _parse_columns(cls, columns_ddl: str) -> dict[str, str]:
        columns = {}
        for column in re.split(r", (?=`)", columns_ddl):
            match = cls._COLUMN.match(column)
            assert match, f"unparseable column definition: {column}"
            name = re.sub(r"\\(.)", r"\1", match.group("name"))
            columns[name] = match.group("type")
        return columns

    def _check_against_schema(self, table: str, df: pd.DataFrame) -> None:
        for name, ch_type in self.schemas.get(table, {}).items():
            if name not in df.columns:
                continue
            # Unwrapped here rather than with the spec's own helper, so the
            # double doesn't validate the code under test with that same code.
            inner = self._WRAPPERS.sub("", ch_type)
            for value in df[name]:
                if pd.api.types.is_scalar(value) and pd.isna(value):
                    continue
                if inner.startswith("String") and not isinstance(value, str):
                    raise AttributeError(
                        f"'{type(value).__name__}' object has no attribute 'encode'"
                    )
                if inner.startswith("DateTime") and not hasattr(value, "timestamp"):
                    raise AttributeError(
                        f"'{type(value).__name__}' object has no attribute 'timestamp'"
                    )

    # -- assertion helpers -------------------------------------------------
    @property
    def create_statement(self) -> str:
        return next(sql for sql in self.commands if sql.startswith("CREATE TABLE"))

    def commands_of(self, verb: str) -> list[str]:
        return [sql for sql in self.commands if sql.startswith(verb)]

    def staging_tables(self) -> list[str]:
        return [name for name in self.tables if "__superset_staging_" in name]


@pytest.fixture()
def upload_mocks(mocker: MockerFixture) -> Any:
    """
    Wire ``ClickHouseConnectEngineSpec.df_to_sql`` up for unit testing without a
    live ClickHouse: ``get_engine`` yields an engine whose raw connection
    exposes a recording fake native client.
    """
    from superset.db_engine_specs.clickhouse import ClickHouseConnectEngineSpec

    client = FakeClickHouseClient()

    raw_connection = mocker.MagicMock()
    raw_connection.driver_connection.client = client

    engine = mocker.MagicMock()
    engine.raw_connection.return_value = raw_connection

    engine_ctx = mocker.MagicMock()
    engine_ctx.__enter__.return_value = engine
    get_engine = mocker.patch.object(
        ClickHouseConnectEngineSpec, "get_engine", return_value=engine_ctx
    )

    return SimpleNamespace(
        spec=ClickHouseConnectEngineSpec,
        client=client,
        raw_connection=raw_connection,
        get_engine=get_engine,
    )


def test_connect_df_to_sql_creates_mergetree_and_bulk_loads(
    upload_mocks: Any,
) -> None:
    """
    A new table is created as ``MergeTree`` with explicit ClickHouse column
    types, then the rows go in through the driver's native bulk loader.
    """
    df = pd.DataFrame({"a": [1, 2], "b": ["x", "y"]})

    upload_mocks.spec.df_to_sql(
        Mock(), Table("t"), df, {"if_exists": "fail", "index": False}
    )

    assert upload_mocks.client.create_statement == (
        "CREATE TABLE `t` (`a` Nullable(Int64), `b` Nullable(String)) "
        "ENGINE = MergeTree ORDER BY tuple()"
    )

    # Rows are loaded via insert_df, never pandas' to_sql.
    assert len(upload_mocks.client.inserts) == 1
    name, inserted, database = upload_mocks.client.inserts[0]
    assert name == "`t`"
    assert database is None
    pd.testing.assert_frame_equal(inserted, df)


def test_connect_df_to_sql_qualifies_and_quotes_schema(upload_mocks: Any) -> None:
    """
    The schema qualifies the DDL statements and is passed to ``insert_df`` as
    the target database.
    """
    df = pd.DataFrame({"a": [1]})

    upload_mocks.spec.df_to_sql(
        Mock(), Table("t", "my_schema"), df, {"if_exists": "fail"}
    )

    assert upload_mocks.client.commands[0] == "EXISTS TABLE `my_schema`.`t`"
    assert upload_mocks.client.create_statement.startswith(
        "CREATE TABLE `my_schema`.`t` ("
    )
    assert upload_mocks.client.inserts[0][0] == "`my_schema`.`t`"


@pytest.mark.parametrize(
    "table_name,schema,expected",
    [
        ("t", None, "`t`"),
        ("t", "my_schema", "`my_schema`.`t`"),
        # A dotted name is the case the bare name got wrong: the driver only
        # quotes a table name with no dot in it, and reads a dotted one as
        # ``database.table`` while ignoring its own ``database`` argument, so
        # these rows would have been written to table `2024` of database
        # `sales` -- silently, if such a table happened to exist.
        ("sales.2024", None, "`sales.2024`"),
        ("sales.2024", "my_schema", "`my_schema`.`sales.2024`"),
    ],
)
def test_connect_df_to_sql_inserts_into_the_qualified_name(
    upload_mocks: Any, table_name: str, schema: Optional[str], expected: str
) -> None:
    """
    ``insert_df`` targets the same quoted, schema-qualified identifier the DDL
    used, so the rows cannot land in a different table than the one created.
    """
    upload_mocks.spec.df_to_sql(
        Mock(),
        Table(table_name, schema),
        pd.DataFrame({"a": [1]}),
        {"if_exists": "fail"},
    )

    assert upload_mocks.client.create_statement.startswith(f"CREATE TABLE {expected} (")
    assert upload_mocks.client.inserts[0][0] == expected


def test_connect_df_to_sql_renders_string_columns_as_text(upload_mocks: Any) -> None:
    """
    A column declared ``Nullable(String)`` is handed to the driver holding only
    strings and NULLs. A mixed column -- a numeric ID with one ``N/A`` cell, say
    -- is the common case: the driver's String writer calls ``encode()`` on
    every value, so a stray int would fail the insert after the CREATE.
    """
    df = pd.DataFrame({"zip": [12345, 90210, "N/A", None], "n": [1, 2, 3, 4]})

    upload_mocks.spec.df_to_sql(Mock(), Table("t"), df, {"if_exists": "fail"})

    assert upload_mocks.client.create_statement == (
        "CREATE TABLE `t` (`zip` Nullable(String), `n` Nullable(Int64)) "
        "ENGINE = MergeTree ORDER BY tuple()"
    )
    inserted = upload_mocks.client.inserts[0][1]
    assert inserted["zip"].tolist()[:3] == ["12345", "90210", "N/A"]
    assert inserted["zip"].isna().tolist() == [False, False, False, True]
    # Columns with an exact type are untouched.
    assert inserted["n"].tolist() == [1, 2, 3, 4]


def test_connect_df_to_sql_normalizes_date_objects(upload_mocks: Any) -> None:
    """
    An object column holding ``datetime.date`` is declared ``DateTime64(6)``,
    so it has to reach the driver as real timestamps: the driver's DateTime64
    writer calls ``timestamp()``, which ``date`` does not have (only
    ``datetime`` does).
    """
    df = pd.DataFrame({"d": [date(1965, 3, 4), datetime(2021, 1, 2, 3, 4, 5), None]})

    upload_mocks.spec.df_to_sql(Mock(), Table("t"), df, {"if_exists": "fail"})

    assert upload_mocks.client.create_statement == (
        "CREATE TABLE `t` (`d` Nullable(DateTime64(6))) "
        "ENGINE = MergeTree ORDER BY tuple()"
    )
    inserted = upload_mocks.client.inserts[0][1]["d"]
    assert pd.api.types.is_datetime64_any_dtype(inserted.dtype)
    assert inserted.tolist() == [
        pd.Timestamp("1965-03-04"),
        pd.Timestamp("2021-01-02 03:04:05"),
        pd.NaT,
    ]


def test_connect_df_to_sql_prepares_the_frame_before_dropping(
    upload_mocks: Any,
) -> None:
    """
    Replacing a table is not recoverable -- ClickHouse has no transactional
    DDL -- so anything that can fail on the data has to fail first. A frame
    that cannot be coerced to its declared types must leave the existing table
    standing.
    """
    upload_mocks.client.exists = True
    # pandas won't put naive and tz-aware datetimes in one column, so this one
    # cannot be normalized.
    df = pd.DataFrame(
        {"d": [datetime(2021, 1, 1), datetime(2021, 1, 1, tzinfo=timezone.utc)]}
    )

    with pytest.raises(ValueError, match="Tz-aware"):
        upload_mocks.spec.df_to_sql(Mock(), Table("t"), df, {"if_exists": "replace"})

    assert upload_mocks.client.commands_of("DROP TABLE") == []
    assert upload_mocks.client.commands_of("CREATE TABLE") == []
    assert upload_mocks.client.inserts == []


def test_connect_df_to_sql_does_not_mutate_the_callers_frame(
    upload_mocks: Any,
) -> None:
    """Coercing to text must not rewrite the DataFrame the uploader still holds."""
    df = pd.DataFrame({"zip": [12345, "N/A"]})

    upload_mocks.spec.df_to_sql(Mock(), Table("t"), df, {"if_exists": "fail"})

    assert df["zip"].tolist() == [12345, "N/A"]


def test_connect_df_to_sql_append_normalizes_date_objects(upload_mocks: Any) -> None:
    """
    Uploading a date column and then appending the next file of the same shape
    works: the first upload declares ``DateTime64(6)``, and the append has to
    satisfy it too, even though its ``datetime.date`` values have no
    ``timestamp()`` for the driver's writer to call.
    """
    first = pd.DataFrame({"d": [date(2021, 4, 1)], "n": [1]})
    upload_mocks.spec.df_to_sql(Mock(), Table("t"), first, {"if_exists": "fail"})

    following = pd.DataFrame({"d": [date(2021, 5, 1), None], "n": [2, 3]})
    upload_mocks.spec.df_to_sql(Mock(), Table("t"), following, {"if_exists": "append"})

    assert len(upload_mocks.client.commands_of("CREATE TABLE")) == 1
    assert upload_mocks.client.queries == ["DESCRIBE TABLE `t`"]
    inserted = upload_mocks.client.inserts[1][1]
    assert inserted["d"].tolist() == [pd.Timestamp("2021-05-01"), pd.NaT]
    assert inserted["n"].tolist() == [2, 3]
    # The caller's frame is left as it was.
    assert following["d"].tolist() == [date(2021, 5, 1), None]


def test_connect_df_to_sql_append_follows_the_servers_schema(
    upload_mocks: Any,
) -> None:
    """
    Appending to a table the user created themselves reads its column types
    from the server, wrappers and all, and makes the frame satisfy them.
    """
    upload_mocks.client.tables["`my_schema`.`t`"] = PRE_EXISTING
    upload_mocks.client.schemas["`my_schema`.`t`"] = {
        "zip": "LowCardinality(Nullable(String))",
        "seen": "DateTime64(3, 'UTC')",
    }
    df = pd.DataFrame(
        {"zip": [12345, "N/A", None], "seen": [date(2021, 5, 1), None, None]}
    )

    upload_mocks.spec.df_to_sql(
        Mock(), Table("t", "my_schema"), df, {"if_exists": "append"}
    )

    assert upload_mocks.client.queries == ["DESCRIBE TABLE `my_schema`.`t`"]
    assert upload_mocks.client.commands_of("CREATE TABLE") == []
    inserted = upload_mocks.client.inserts[0][1]
    assert inserted["zip"].tolist()[:2] == ["12345", "N/A"]
    assert inserted["zip"].isna().tolist() == [False, False, True]
    assert inserted["seen"].tolist() == [pd.Timestamp("2021-05-01"), pd.NaT, pd.NaT]


def test_connect_df_to_sql_append_renders_numeric_columns_as_text(
    upload_mocks: Any,
) -> None:
    """
    An all-digit column, like ZIP codes, comes out of pandas as ``int64``. When
    the table already stores it as text, the values still have to be strings,
    or the driver's ``String`` writer fails on ``numpy.int64``.
    """
    upload_mocks.client.exists = True
    upload_mocks.client.schemas["`t`"] = {
        "zip": "Nullable(String)",
        "code": "LowCardinality(String)",
    }
    df = pd.DataFrame({"zip": [12345, 67890], "code": [1.5, None]})

    upload_mocks.spec.df_to_sql(Mock(), Table("t"), df, {"if_exists": "append"})

    inserted = upload_mocks.client.inserts[0][1]
    assert inserted["zip"].tolist() == ["12345", "67890"]
    assert inserted["code"].tolist()[0] == "1.5"
    assert inserted["code"].isna().tolist() == [False, True]
    assert df["zip"].tolist() == [12345, 67890]


def test_connect_df_to_sql_append_does_not_reparse_text_as_dates(
    upload_mocks: Any,
) -> None:
    """
    Only date and datetime objects are normalized for a DateTime column. Text is
    passed through for the server to accept or reject, never guessed at: a
    string like ``01/02/2021`` could be read as either January or February.
    """
    upload_mocks.client.exists = True
    upload_mocks.client.schemas["`t`"] = {"d": "Nullable(DateTime64(6))"}
    upload_mocks.client.check_types = False
    df = pd.DataFrame({"d": ["01/02/2021", None]})

    upload_mocks.spec.df_to_sql(Mock(), Table("t"), df, {"if_exists": "append"})

    [(_, inserted, _)] = upload_mocks.client.inserts
    pd.testing.assert_series_equal(inserted["d"], df["d"])
    assert inserted["d"].isna().tolist() == [False, True]


def test_connect_df_to_sql_append_leaves_other_columns_alone(
    upload_mocks: Any,
) -> None:
    """
    Columns whose server type is neither text nor a datetime, and columns the
    server doesn't know about, are passed through as they are: the server's
    schema governs, and it's for the server to reject what doesn't fit.
    """
    upload_mocks.client.exists = True
    upload_mocks.client.schemas["`t`"] = {"n": "Nullable(Int64)"}
    df = pd.DataFrame({"n": [1, "x"], "extra": [12345, "N/A"]})

    upload_mocks.spec.df_to_sql(Mock(), Table("t"), df, {"if_exists": "append"})

    pd.testing.assert_frame_equal(upload_mocks.client.inserts[0][1], df)


@pytest.mark.parametrize("ch_type", ["Nullable(Int64)", "UInt8", "Int32"])
def test_connect_df_to_sql_append_rejects_fractions_into_integer_columns(
    upload_mocks: Any, ch_type: str
) -> None:
    """
    The driver rounds floats going into an integer column, so ``1.5`` would be
    stored as ``2`` and the upload would report success. It's rejected instead,
    before anything is inserted.
    """
    upload_mocks.client.exists = True
    upload_mocks.client.schemas["`t`"] = {"n": ch_type}
    df = pd.DataFrame({"n": [1.0, 1.5, None]})

    with pytest.raises(SupersetException, match="1.5"):
        upload_mocks.spec.df_to_sql(Mock(), Table("t"), df, {"if_exists": "append"})

    assert upload_mocks.client.inserts == []


def test_connect_df_to_sql_append_accepts_whole_floats_into_integer_columns(
    upload_mocks: Any,
) -> None:
    """
    An integer column with gaps comes out of pandas as floats. Whole values
    lose nothing, so they go through for the driver to convert.
    """
    upload_mocks.client.exists = True
    upload_mocks.client.schemas["`t`"] = {"n": "Nullable(Int64)"}
    df = pd.DataFrame({"n": [1.0, None, -3.0]})

    upload_mocks.spec.df_to_sql(Mock(), Table("t"), df, {"if_exists": "append"})

    [(_, inserted, _)] = upload_mocks.client.inserts
    pd.testing.assert_frame_equal(inserted, df)


@pytest.mark.parametrize(
    "ch_type,expected",
    [
        ("String", "String"),
        ("Nullable(String)", "String"),
        ("LowCardinality(String)", "String"),
        ("LowCardinality(Nullable(String))", "String"),
        ("Nullable(DateTime64(6))", "DateTime64(6)"),
        ("DateTime64(3, 'UTC')", "DateTime64(3, 'UTC')"),
        ("Array(Nullable(String))", "Array(Nullable(String))"),
    ],
)
def test_unwrap_clickhouse_type(ch_type: str, expected: str) -> None:
    """Storage wrappers are stripped; types that merely contain them are not."""
    from superset.db_engine_specs.clickhouse import ClickHouseConnectEngineSpec

    assert ClickHouseConnectEngineSpec._unwrap_clickhouse_type(ch_type) == expected


def test_connect_df_to_sql_escapes_identifiers(upload_mocks: Any) -> None:
    """
    Backticks and backslashes in table and column names are escaped, so an
    identifier cannot terminate its own quoting and inject SQL into the DDL.
    ClickHouse reads ``\\`` as an escape inside backticks, so a name ending in
    a backslash would otherwise swallow its closing quote.
    """
    df = pd.DataFrame({"a`b": [1], "c:\\": [2]})

    upload_mocks.spec.df_to_sql(
        Mock(), Table("t`) ENGINE = Log --\\"), df, {"if_exists": "fail"}
    )

    create = upload_mocks.client.create_statement
    assert create == (
        "CREATE TABLE `t\\`) ENGINE = Log --\\\\` "
        "(`a\\`b` Nullable(Int64), `c:\\\\` Nullable(Int64)) "
        "ENGINE = MergeTree ORDER BY tuple()"
    )
    # Read back, the names are the ones the user gave.
    [schema] = upload_mocks.client.schemas.values()
    assert list(schema) == ["a`b", "c:\\"]


@pytest.mark.parametrize("name", ["plain", "a`b", "ends\\", "\\`", "x\\\\y"])
def test_connect_quote_identifier_matches_the_driver(name: str) -> None:
    """Identifiers are quoted the same way clickhouse-connect quotes them."""
    binding = pytest.importorskip("clickhouse_connect.driver.binding")
    from superset.db_engine_specs.clickhouse import ClickHouseConnectEngineSpec

    assert ClickHouseConnectEngineSpec._quote_identifier(
        name
    ) == binding.quote_identifier(name)


def test_connect_df_to_sql_stringifies_column_labels(upload_mocks: Any) -> None:
    """
    A spreadsheet header like ``2024`` arrives as an int label. The DDL writes
    it as text, so the frame handed to the driver has to use the same text, or
    the driver can't find the column.
    """
    df = pd.DataFrame({2024: [1], "region": ["EU"]})

    upload_mocks.spec.df_to_sql(Mock(), Table("t"), df, {"if_exists": "fail"})

    assert list(upload_mocks.client.schemas["`t`"]) == ["2024", "region"]
    [(_, inserted, _)] = upload_mocks.client.inserts
    assert list(inserted.columns) == ["2024", "region"]
    # The caller's frame keeps its labels.
    assert list(df.columns) == [2024, "region"]


def test_connect_df_to_sql_rejects_labels_that_collide_as_text(
    upload_mocks: Any,
) -> None:
    """``2024`` and ``"2024"`` would be the same column, so nothing is created."""
    df = pd.DataFrame([[1, 2]], columns=[2024, "2024"])

    with pytest.raises(SupersetException, match="2024"):
        upload_mocks.spec.df_to_sql(Mock(), Table("t"), df, {"if_exists": "fail"})

    assert upload_mocks.client.commands_of("CREATE TABLE") == []
    assert upload_mocks.client.inserts == []


def test_connect_df_to_sql_fail_when_exists(upload_mocks: Any) -> None:
    """
    ``if_exists='fail'`` on an existing table raises ``ValueError`` so the
    uploader surfaces its friendly "table already exists" message, and nothing
    is created or inserted.
    """
    upload_mocks.client.exists = True
    df = pd.DataFrame({"a": [1]})

    with pytest.raises(ValueError, match="already exists"):
        upload_mocks.spec.df_to_sql(Mock(), Table("t"), df, {"if_exists": "fail"})

    assert upload_mocks.client.commands_of("CREATE TABLE") == []
    assert upload_mocks.client.commands_of("DROP TABLE") == []
    assert upload_mocks.client.inserts == []


def test_connect_df_to_sql_defaults_to_fail(upload_mocks: Any) -> None:
    """``if_exists`` defaults to ``fail`` when the uploader doesn't pass it."""
    upload_mocks.client.exists = True

    with pytest.raises(ValueError, match="already exists"):
        upload_mocks.spec.df_to_sql(Mock(), Table("t"), pd.DataFrame({"a": [1]}), {})


def test_connect_df_to_sql_replace_swaps_a_loaded_staging_table_in(
    upload_mocks: Any,
) -> None:
    """
    ``if_exists='replace'`` loads a staging table and swaps it in atomically,
    rather than dropping the target and hoping the load succeeds: ClickHouse
    has no transactional DDL, so a drop-first replace cannot be undone.
    """
    upload_mocks.client.exists = True
    df = pd.DataFrame({"a": [1]})

    upload_mocks.spec.df_to_sql(Mock(), Table("t"), df, {"if_exists": "replace"})

    staged = upload_mocks.client.inserts[0][0]
    assert "__superset_staging_" in staged
    # Nothing touches the target until the rows are loaded, and the swap is the
    # atomic EXCHANGE rather than a drop.
    assert upload_mocks.client.create_statement.startswith(f"CREATE TABLE {staged} (")
    assert upload_mocks.client.commands_of("EXCHANGE TABLES") == [
        f"EXCHANGE TABLES `t` AND {staged}"
    ]
    assert upload_mocks.client.commands_of("DROP TABLE") == [
        f"DROP TABLE IF EXISTS {staged}"
    ]
    # The target holds the new rows and the staging table is cleaned up.
    pd.testing.assert_frame_equal(upload_mocks.client.tables["`t`"], df)
    assert upload_mocks.client.staging_tables() == []


def test_connect_df_to_sql_replace_keeps_the_old_table_when_loading_fails(
    upload_mocks: Any,
) -> None:
    """
    The point of staging: if the load fails, the table the user already had is
    still there with its original data, and no staging table is left behind.
    """
    upload_mocks.client.exists = True
    upload_mocks.client.insert_error = RuntimeError("connection reset")

    with pytest.raises(RuntimeError, match="connection reset"):
        upload_mocks.spec.df_to_sql(
            Mock(), Table("t"), pd.DataFrame({"a": [1]}), {"if_exists": "replace"}
        )

    assert upload_mocks.client.tables["`t`"] is PRE_EXISTING
    assert upload_mocks.client.staging_tables() == []


def test_connect_df_to_sql_replace_keeps_the_old_table_when_the_swap_fails(
    upload_mocks: Any,
) -> None:
    """A failing EXCHANGE is not swallowed, and still leaves the original intact."""
    upload_mocks.client.exists = True
    upload_mocks.client.exchange_error = RuntimeError("TOO_MANY_SIMULTANEOUS_QUERIES")

    with pytest.raises(RuntimeError, match="TOO_MANY_SIMULTANEOUS_QUERIES"):
        upload_mocks.spec.df_to_sql(
            Mock(), Table("t"), pd.DataFrame({"a": [1]}), {"if_exists": "replace"}
        )

    assert upload_mocks.client.tables["`t`"] is PRE_EXISTING
    assert upload_mocks.client.staging_tables() == []


def test_connect_df_to_sql_replace_falls_back_when_exchange_is_unsupported(
    upload_mocks: Any,
) -> None:
    """
    ``EXCHANGE TABLES`` needs the Atomic database engine (the default since
    ClickHouse 20.10). On a legacy Ordinary database it reports NOT_IMPLEMENTED,
    and the replace falls back to drop-and-rename -- still with the rows already
    loaded, so only the swap itself is exposed.
    """
    upload_mocks.client.exists = True
    upload_mocks.client.exchange_error = RuntimeError("Code: 48. NOT_IMPLEMENTED")
    df = pd.DataFrame({"a": [1]})

    upload_mocks.spec.df_to_sql(Mock(), Table("t"), df, {"if_exists": "replace"})

    staged = upload_mocks.client.inserts[0][0]
    assert upload_mocks.client.commands_of("RENAME TABLE") == [
        f"RENAME TABLE {staged} TO `t`"
    ]
    pd.testing.assert_frame_equal(upload_mocks.client.tables["`t`"], df)
    assert upload_mocks.client.staging_tables() == []


def test_connect_df_to_sql_replace_keeps_the_loaded_rows_if_the_rename_fails(
    upload_mocks: Any, caplog: pytest.LogCaptureFixture
) -> None:
    """
    On the legacy fallback the target is dropped before the rename, so from
    that point the staging table holds the only copy of the data. A failing
    rename must not take it down with the error, and the log has to say where
    the rows are, since the staging table's name is randomly suffixed.
    """
    client = upload_mocks.client
    client.exists = True
    client.exchange_error = RuntimeError("Code: 48. NOT_IMPLEMENTED")
    real_command = client.command

    def fail_on_rename(sql: str) -> Any:
        if sql.startswith("RENAME TABLE"):
            client.commands.append(sql)
            raise RuntimeError("server went away")
        return real_command(sql)

    client.command = fail_on_rename
    df = pd.DataFrame({"a": [1]})

    with pytest.raises(RuntimeError, match="server went away"):
        upload_mocks.spec.df_to_sql(Mock(), Table("t"), df, {"if_exists": "replace"})

    assert "`t`" not in client.tables
    [staging] = client.staging_tables()
    pd.testing.assert_frame_equal(client.tables[staging], df)
    [record] = [r for r in caplog.records if r.levelname == "ERROR"]
    assert staging in record.getMessage()


def test_connect_df_to_sql_replace_keeps_the_loaded_rows_if_the_drop_reply_is_lost(
    upload_mocks: Any, caplog: pytest.LogCaptureFixture
) -> None:
    """
    On the legacy fallback the DROP can go through on the server and still raise
    on the client, e.g. when the connection drops before the reply arrives. The
    staging table may then hold the only copy of the data, so it has to be kept
    rather than cleaned up with the error.
    """
    client = upload_mocks.client
    client.exists = True
    client.exchange_error = RuntimeError("Code: 48. NOT_IMPLEMENTED")
    real_command = client.command

    def drop_then_fail(sql: str) -> Any:
        result = real_command(sql)
        if sql == "DROP TABLE `t`":
            raise RuntimeError("connection reset")
        return result

    client.command = drop_then_fail
    df = pd.DataFrame({"a": [1]})

    with pytest.raises(RuntimeError, match="connection reset"):
        upload_mocks.spec.df_to_sql(Mock(), Table("t"), df, {"if_exists": "replace"})

    assert "`t`" not in client.tables
    [staging] = client.staging_tables()
    pd.testing.assert_frame_equal(client.tables[staging], df)
    [record] = [r for r in caplog.records if r.levelname == "ERROR"]
    assert staging in record.getMessage()


def test_connect_df_to_sql_replace_creates_outright_when_absent(
    upload_mocks: Any,
) -> None:
    """
    ``replace`` against a table that doesn't exist has nothing to protect, so it
    creates the target directly instead of staging and swapping.
    """
    df = pd.DataFrame({"a": [1]})

    upload_mocks.spec.df_to_sql(Mock(), Table("t"), df, {"if_exists": "replace"})

    assert upload_mocks.client.commands_of("EXCHANGE TABLES") == []
    assert upload_mocks.client.create_statement.startswith("CREATE TABLE `t` (")
    assert upload_mocks.client.inserts[0][0] == "`t`"


def test_connect_df_to_sql_append_reuses_existing_table(upload_mocks: Any) -> None:
    """
    ``if_exists='append'`` on an existing table inserts into it as-is: no DROP,
    and no CREATE that would clobber a user-defined sort key or partitioning.
    """
    upload_mocks.client.exists = True
    df = pd.DataFrame({"a": [1]})

    upload_mocks.spec.df_to_sql(Mock(), Table("t"), df, {"if_exists": "append"})

    assert upload_mocks.client.commands == ["EXISTS TABLE `t`"]
    assert len(upload_mocks.client.inserts) == 1


def test_connect_df_to_sql_append_creates_missing_table(upload_mocks: Any) -> None:
    """``if_exists='append'`` still creates the table when it doesn't exist."""
    df = pd.DataFrame({"a": [1]})

    upload_mocks.spec.df_to_sql(Mock(), Table("t"), df, {"if_exists": "append"})

    assert len(upload_mocks.client.commands_of("CREATE TABLE")) == 1
    assert len(upload_mocks.client.inserts) == 1


def test_connect_df_to_sql_folds_index_into_columns(upload_mocks: Any) -> None:
    """
    When the index is uploaded it becomes a real column, under the requested
    ``index_label``, in both the DDL and the inserted frame -- otherwise the
    created table and the loaded rows would disagree on shape.
    """
    df = pd.DataFrame({"a": [1, 2]}, index=pd.Index([10, 20]))

    upload_mocks.spec.df_to_sql(
        Mock(),
        Table("t"),
        df,
        {"if_exists": "fail", "index": True, "index_label": "row_id"},
    )

    assert upload_mocks.client.create_statement == (
        "CREATE TABLE `t` (`row_id` Nullable(Int64), `a` Nullable(Int64)) "
        "ENGINE = MergeTree ORDER BY tuple()"
    )
    inserted = upload_mocks.client.inserts[0][1]
    assert list(inserted.columns) == ["row_id", "a"]
    assert inserted["row_id"].tolist() == [10, 20]


def test_connect_df_to_sql_ignores_index_when_not_requested(
    upload_mocks: Any,
) -> None:
    """Without ``index=True`` the index is not written as a column."""
    df = pd.DataFrame({"a": [1, 2]}, index=pd.Index([10, 20]))

    upload_mocks.spec.df_to_sql(Mock(), Table("t"), df, {"if_exists": "fail"})

    assert "row_id" not in upload_mocks.client.create_statement
    assert list(upload_mocks.client.inserts[0][1].columns) == ["a"]


def test_connect_df_to_sql_closes_raw_connection(upload_mocks: Any) -> None:
    """The raw connection is returned to the pool on success..."""
    upload_mocks.spec.df_to_sql(
        Mock(), Table("t"), pd.DataFrame({"a": [1]}), {"if_exists": "fail"}
    )

    upload_mocks.raw_connection.close.assert_called_once()


def test_connect_df_to_sql_closes_raw_connection_on_error(upload_mocks: Any) -> None:
    """...and also when the upload fails, so a rejected upload can't leak it."""
    upload_mocks.client.exists = True

    with pytest.raises(ValueError, match="already exists"):
        upload_mocks.spec.df_to_sql(
            Mock(), Table("t"), pd.DataFrame({"a": [1]}), {"if_exists": "fail"}
        )

    upload_mocks.raw_connection.close.assert_called_once()


def test_connect_df_to_sql_passes_catalog_and_schema_to_engine(
    upload_mocks: Any,
) -> None:
    """The engine is opened against the target table's catalog and schema."""
    database = Mock()

    upload_mocks.spec.df_to_sql(
        database,
        Table("t", "my_schema", "my_catalog"),
        pd.DataFrame({"a": [1]}),
        {"if_exists": "fail"},
    )

    upload_mocks.get_engine.assert_called_once_with(
        database, catalog="my_catalog", schema="my_schema"
    )


# Columns of EXPLAIN ESTIMATE, from
# https://clickhouse.com/docs/sql-reference/statements/explain
@pytest.mark.parametrize(
    "spec_name", ["ClickHouseEngineSpec", "ClickHouseConnectEngineSpec"]
)
def test_estimate_statement_cost(spec_name: str) -> None:
    from superset.db_engine_specs import clickhouse

    spec = getattr(clickhouse, spec_name)
    cursor = Mock()
    # The docs' single-table example, plus a second table joined to it.
    cursor.fetchall.return_value = [
        ("default", "ttt", 1, 128, 8),
        ("default", "events", 12, 1048576, 128),
    ]

    result = spec.estimate_statement_cost(Mock(), "SELECT * FROM ttt", cursor)

    cursor.execute.assert_called_once_with("EXPLAIN ESTIMATE SELECT * FROM ttt")
    assert result == {
        "parts_scanned": 13,
        "rows_scanned": 1048704,
        "marks_scanned": 136,
    }


def test_estimate_statement_cost_without_merge_tree_tables() -> None:
    from superset.db_engine_specs.clickhouse import ClickHouseConnectEngineSpec

    cursor = Mock()
    cursor.fetchall.return_value = []

    assert ClickHouseConnectEngineSpec.estimate_statement_cost(
        Mock(), "SELECT 1", cursor
    ) == {"parts_scanned": None, "rows_scanned": None, "marks_scanned": None}


def test_query_cost_formatter() -> None:
    from superset.db_engine_specs.clickhouse import ClickHouseConnectEngineSpec

    assert ClickHouseConnectEngineSpec.query_cost_formatter(
        [
            {"parts_scanned": 13, "rows_scanned": 1048704, "marks_scanned": 136},
            {"parts_scanned": None, "rows_scanned": None, "marks_scanned": None},
        ]
    ) == [
        {
            "Rows scanned": "1,048,704",
            "Parts scanned": "13",
            "Marks scanned": "136",
        },
        {
            "Rows scanned": "",
            "Parts scanned": "",
            "Marks scanned": "",
        },
    ]


def test_get_allow_cost_estimate() -> None:
    from superset.db_engine_specs.clickhouse import ClickHouseConnectEngineSpec

    assert ClickHouseConnectEngineSpec.get_allow_cost_estimate({}) is True


def test_get_function_names_unreachable_database_logs_warning() -> None:
    """
    An unreachable database yields no function names and a warning, not an error.
    """
    from sqlalchemy.exc import OperationalError

    from superset.db_engine_specs.clickhouse import ClickHouseEngineSpec

    database = Mock()
    database.get_df.side_effect = OperationalError(
        "SELECT name FROM system.functions", {}, Exception("HTTP status 503")
    )

    with patch("superset.db_engine_specs.clickhouse.logger") as logger:
        assert ClickHouseEngineSpec.get_function_names(database) == []

    assert logger.warning.called
    assert not logger.error.called
