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

from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from unittest.mock import Mock, patch

import pytest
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


# User impersonation with ``EXECUTE AS``
#
# The connection signs in with its own credentials and every statement is sent
# as ``EXECUTE AS <user> <statement>``, so ClickHouse applies the user's grants,
# row policies, settings profile and quotas. A path that runs a statement without
# the prefix would run with the connection's own privileges instead, which is
# why both execution paths -- SQLAlchemy and raw DB-API cursors -- are covered.

IMPERSONATION_URL = "clickhousedb://superset_conn:secret@ch.example.com:8123/analytics"


def _impersonating_engine(username: str | None) -> Any:
    """
    A SQLite engine standing in for the engine ``Database._get_sqla_engine``
    builds: the engine kwargs come from ``impersonate_user`` and the listeners
    from ``register_engine_events``, exactly as for a ClickHouse connection.
    """
    from sqlalchemy import create_engine

    from superset.db_engine_specs.clickhouse import (  # noqa: N813
        ClickHouseConnectEngineSpec as spec,
    )

    _, engine_kwargs = spec.impersonate_user(
        Mock(), username, None, make_url(IMPERSONATION_URL), {}
    )
    engine = create_engine("sqlite://", **engine_kwargs)
    spec.register_engine_events(engine)
    return engine


def _sent_statements(engine: Any) -> list[str]:
    """
    Record each statement as it reaches the DB-API cursor, then run a plain
    ``SELECT 1`` so SQLite can execute it.
    """
    from sqlalchemy import event

    sent: list[str] = []

    def spy(  # noqa: PLR0913
        conn: Any,
        cursor: Any,
        statement: str,
        parameters: Any,
        context: Any,
        executemany: bool,
    ) -> tuple[str, Any]:
        sent.append(statement)
        return "SELECT 1", parameters

    event.listen(engine, "before_cursor_execute", spy, retval=True)
    return sent


def test_impersonate_user_keeps_the_connection_credentials() -> None:
    from superset.db_engine_specs.clickhouse import (  # noqa: N813
        ClickHouseConnectEngineSpec as spec,
    )

    url = make_url(IMPERSONATION_URL)
    new_url, engine_kwargs = spec.impersonate_user(
        Mock(), "alice", None, url, {"connect_args": {"secure": True}}
    )

    # ClickHouse can't sign in as another user with the connection's password,
    # so the URL keeps the connection's own credentials.
    assert new_url.render_as_string(hide_password=False) == IMPERSONATION_URL
    assert engine_kwargs == {
        "connect_args": {"secure": True},
        "execution_options": {"clickhouse_execute_as": "alice"},
    }


def test_impersonate_user_keeps_existing_execution_options() -> None:
    from superset.db_engine_specs.clickhouse import (  # noqa: N813
        ClickHouseConnectEngineSpec as spec,
    )

    existing = {"execution_options": {"stream_results": True}}
    _, engine_kwargs = spec.impersonate_user(
        Mock(), "alice", None, make_url(IMPERSONATION_URL), existing
    )

    assert engine_kwargs["execution_options"] == {
        "stream_results": True,
        "clickhouse_execute_as": "alice",
    }
    # The caller's dict is not modified in place.
    assert existing == {"execution_options": {"stream_results": True}}


def test_impersonate_user_gives_each_user_their_own_engine() -> None:
    """
    ``Database._get_sqla_engine`` keys its engine cache on the URL and the
    engine kwargs, so two users must never produce the same pair.
    """
    from superset.db_engine_specs.clickhouse import (  # noqa: N813
        ClickHouseConnectEngineSpec as spec,
    )

    url = make_url(IMPERSONATION_URL)
    keys = {
        repr(sorted(spec.impersonate_user(Mock(), user, None, url, {})[1].items()))
        for user in ("alice", "bob")
    }

    assert len(keys) == 2


@pytest.mark.parametrize("username", [None, "", "superset_conn"])
def test_impersonate_user_without_another_user_runs_as_the_connection(
    username: str | None,
) -> None:
    """
    Without a logged-in user ``Database.get_effective_user`` falls back to the
    username on the URL. There is nobody else to run as, so nothing changes and
    statements run with the connection's own privileges.
    """
    from superset.db_engine_specs.clickhouse import (  # noqa: N813
        ClickHouseConnectEngineSpec as spec,
    )

    url = make_url(IMPERSONATION_URL)
    new_url, engine_kwargs = spec.impersonate_user(Mock(), username, None, url, {})

    assert new_url == url
    assert engine_kwargs == {}


@pytest.mark.parametrize("username", ["a\x00b", "a\nb", "a\rb", "a\tb", "a\x7fb"])
def test_impersonate_user_rejects_names_with_control_characters(
    username: str,
) -> None:
    from superset.db_engine_specs.clickhouse import (  # noqa: N813
        ClickHouseConnectEngineSpec as spec,
    )
    from superset.errors import SupersetErrorType
    from superset.exceptions import SupersetSecurityException

    with pytest.raises(SupersetSecurityException) as excinfo:
        spec.impersonate_user(Mock(), username, None, make_url(IMPERSONATION_URL), {})

    assert (
        excinfo.value.error.error_type
        == SupersetErrorType.CONNECTION_INVALID_USERNAME_ERROR
    )


@pytest.mark.parametrize(
    "username,quoted",
    [
        ("alice", "`alice`"),
        ("alice.smith", "`alice.smith`"),
        ("alice@example.com", "`alice@example.com`"),
        ("first last", "`first last`"),
        ("josé", "`josé`"),
        ("o`brien", "`o\\`brien`"),
        ("back\\slash", "`back\\\\slash`"),
        ("`; DROP TABLE t; --", "`\\`; DROP TABLE t; --`"),
    ],
)
def test_execute_as_quotes_the_user(username: str, quoted: str) -> None:
    from superset.db_engine_specs.clickhouse import (  # noqa: N813
        ClickHouseConnectEngineSpec as spec,
    )

    assert spec.add_execute_as("SELECT 1", username) == f"EXECUTE AS {quoted}\nSELECT 1"


def test_execute_as_nests_a_typed_execute_as() -> None:
    """
    A statement that already starts with ``EXECUTE AS`` is prefixed anyway: the
    prefix is never skipped, and ClickHouse rejects the nested form, so a user
    cannot pick another identity by typing it.
    """
    from superset.db_engine_specs.clickhouse import (  # noqa: N813
        ClickHouseConnectEngineSpec as spec,
    )

    assert (
        spec.add_execute_as("EXECUTE AS bob SELECT 1", "alice")
        == "EXECUTE AS `alice`\nEXECUTE AS bob SELECT 1"
    )


def test_engine_events_prefix_every_sqlalchemy_statement() -> None:
    """
    Column values for filters, expression validation and the inspector run
    through SQLAlchemy connections, not through ``execute``.
    """
    from sqlalchemy import text

    engine = _impersonating_engine("alice")
    sent = _sent_statements(engine)

    with engine.connect() as conn:
        conn.execute(text("SELECT DISTINCT region FROM sales"))
        conn.execute(text("SELECT 1 FROM sales WHERE false"))

    assert sent == [
        "EXECUTE AS `alice`\nSELECT DISTINCT region FROM sales",
        "EXECUTE AS `alice`\nSELECT 1 FROM sales WHERE false",
    ]


def test_engine_events_leave_a_non_impersonating_engine_alone() -> None:
    from sqlalchemy import text

    engine = _impersonating_engine(None)
    sent = _sent_statements(engine)

    with engine.connect() as conn:
        conn.execute(text("SELECT 1"))

    assert sent == ["SELECT 1"]


def test_engine_events_keep_users_apart() -> None:
    from sqlalchemy import text

    engines = {user: _impersonating_engine(user) for user in ("alice", "bob")}
    sent = {user: _sent_statements(engine) for user, engine in engines.items()}

    for engine in engines.values():
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))

    assert sent == {
        "alice": ["EXECUTE AS `alice`\nSELECT 1"],
        "bob": ["EXECUTE AS `bob`\nSELECT 1"],
    }


def _bound_cursor(engine: Any) -> Mock:
    """
    A DB-API cursor of a connection that ``engine`` opened. clickhouse-connect
    gives each DB-API connection its own client, shared by its cursors.
    """
    # A real first connection runs SQLAlchemy's one-time dialect setup, which
    # a mock DB-API connection can't answer; later connect events skip it.
    with engine.connect():
        pass
    dbapi_connection = Mock()
    dbapi_connection.client.server_settings = {}
    engine.pool.dispatch.connect(dbapi_connection, Mock())
    return Mock(client=dbapi_connection.client)


def test_execute_prefixes_raw_cursor_statements() -> None:
    """
    Chart data, SQL Lab and column probes run on raw DB-API cursors through
    ``execute``, which SQLAlchemy events never see.
    """
    from superset.db_engine_specs.clickhouse import (  # noqa: N813
        ClickHouseConnectEngineSpec as spec,
    )

    cursor = _bound_cursor(_impersonating_engine("alice"))

    spec.execute(cursor, "SELECT region, sum(amount) FROM sales", Mock())

    cursor.execute.assert_called_once_with(
        "EXECUTE AS `alice`\nSELECT region, sum(amount) FROM sales", settings=None
    )


def test_execute_keeps_raw_cursors_of_different_users_apart() -> None:
    from superset.db_engine_specs.clickhouse import (  # noqa: N813
        ClickHouseConnectEngineSpec as spec,
    )

    cursors = {
        user: _bound_cursor(_impersonating_engine(user)) for user in ("alice", "bob")
    }
    for cursor in cursors.values():
        spec.execute(cursor, "SELECT 1", Mock())

    cursors["alice"].execute.assert_called_once_with(
        "EXECUTE AS `alice`\nSELECT 1", settings=None
    )
    cursors["bob"].execute.assert_called_once_with(
        "EXECUTE AS `bob`\nSELECT 1", settings=None
    )


def test_execute_leaves_a_non_impersonating_connection_alone() -> None:
    from superset.db_engine_specs.clickhouse import (  # noqa: N813
        ClickHouseConnectEngineSpec as spec,
    )

    cursor = _bound_cursor(_impersonating_engine(None))

    spec.execute(cursor, "SELECT 1", Mock())

    cursor.execute.assert_called_once_with("SELECT 1", settings=None)


@with_config({"QUERY_LOG_COMMENT_FUNC": lambda database, context: "chart 12"})
def test_execute_as_keeps_settings_and_log_comment() -> None:
    from superset.db_engine_specs.clickhouse import (  # noqa: N813
        ClickHouseConnectEngineSpec as spec,
    )

    cursor = _bound_cursor(_impersonating_engine("alice"))
    cursor.client.server_settings = {"log_comment": Mock(readonly=0)}

    spec.execute(cursor, "SELECT 1", Mock(), settings={"query_id": "abc"})

    cursor.execute.assert_called_once_with(
        "EXECUTE AS `alice`\nSELECT 1",
        settings={"log_comment": "chart 12", "query_id": "abc"},
    )


def test_clickhouse_connect_reports_user_impersonation() -> None:
    from superset.db_engine_specs.clickhouse import ClickHouseConnectEngineSpec
    from superset.db_engine_specs.lib import diagnose

    assert diagnose(ClickHouseConnectEngineSpec)["user_impersonation"] is True


@pytest.mark.parametrize(
    "logged_in,expected",
    [
        ("alice", "EXECUTE AS `alice`\nSELECT 1"),
        (None, "SELECT 1"),
    ],
)
def test_database_engine_runs_as_the_logged_in_user(
    mocker: Any, logged_in: str | None, expected: str
) -> None:
    """
    End to end through ``Database._get_sqla_engine``: with "Impersonate logged in
    user" on, the engine signs in as the connection and its statements run as
    the logged-in user; without a logged-in user they run as the connection.
    """
    from sqlalchemy import create_engine, text

    from superset.models.core import Database

    mocker.patch("superset.models.core.get_username", return_value=logged_in)
    create_engine_mock = mocker.patch(
        "superset.models.core.create_engine",
        side_effect=lambda url, **kwargs: create_engine("sqlite://", **kwargs),
    )

    database = Database(
        database_name="analytics",
        sqlalchemy_uri=IMPERSONATION_URL,
        impersonate_user=True,
    )
    engine = database._get_sqla_engine(nullpool=False)
    sent = _sent_statements(engine)
    with engine.connect() as conn:
        conn.execute(text("SELECT 1"))

    assert create_engine_mock.call_args.args[0].username == "superset_conn"
    assert sent == [expected]
