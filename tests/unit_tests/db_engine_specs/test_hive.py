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


from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Optional
from unittest.mock import Mock, patch

import pytest
from celery.exceptions import SoftTimeLimitExceeded
from flask import Flask
from pytest_mock import MockerFixture
from sqlalchemy.engine.interfaces import Dialect
from sqlalchemy.engine.url import make_url

from superset.constants import TimeGrain
from superset.errors import ErrorLevel, SupersetErrorType
from superset.exceptions import SupersetTimeoutException
from superset.sql.parse import Table
from tests.unit_tests.db_engine_specs.utils import assert_convert_dttm
from tests.unit_tests.fixtures.common import dttm  # noqa: F401


@pytest.mark.parametrize(
    "target_type,expected_result",
    [
        ("Date", "CAST('2019-01-02' AS DATE)"),
        (
            "TimeStamp",
            "CAST('2019-01-02 03:04:05.678900' AS TIMESTAMP)",
        ),
        ("UnknownType", None),
    ],
)
def test_convert_dttm(
    target_type: str,
    expected_result: Optional[str],
    dttm: datetime,  # noqa: F811
) -> None:
    from superset.db_engine_specs.hive import HiveEngineSpec as spec  # noqa: N813

    assert_convert_dttm(spec, target_type, expected_result, dttm)


@pytest.mark.parametrize(
    ("grain", "expected_expression"),
    [
        (
            TimeGrain.WEEK,
            "date_format(date_sub(my_col, "
            "CAST(from_unixtime(unix_timestamp(my_col),'u') as int)-1), "
            "'yyyy-MM-dd 00:00:00')",
        ),
        (
            TimeGrain.WEEK_ENDING_SATURDAY,
            "date_format(date_add(my_col, "
            "6-pmod(INT(from_unixtime(unix_timestamp(my_col), 'u')), 7)), "
            "'yyyy-MM-dd 00:00:00')",
        ),
        (
            TimeGrain.WEEK_STARTING_SUNDAY,
            "date_format(date_add(my_col, "
            "-pmod(INT(from_unixtime(unix_timestamp(my_col), 'u')), 7)), "
            "'yyyy-MM-dd 00:00:00')",
        ),
    ],
)
def test_time_grain_expressions(grain: TimeGrain, expected_expression: str) -> None:
    """
    Test that time grain expressions generate the expected SQL.
    """
    from superset.db_engine_specs.hive import HiveEngineSpec

    actual = HiveEngineSpec._time_grain_expressions[grain].format(col="my_col")
    assert actual == expected_expression


def _hive_grain_buckets(grain: TimeGrain, days: list[date]) -> list[str]:
    """
    Evaluate a Hive time grain expression for each of ``days``.

    The expression runs on SQLite with Python stand-ins for the Hive functions
    it uses, following Hive's semantics (``'u'`` is the ISO day of week).
    """
    import sqlite3

    from superset.db_engine_specs.hive import HiveEngineSpec

    def unix_timestamp(value: str) -> int:
        day = datetime.fromisoformat(value).replace(tzinfo=timezone.utc)
        return int(day.timestamp())

    def from_unixtime(seconds: int, fmt: str) -> str:
        # Assumes Java SimpleDateFormat semantics for ``'u'`` (ISO day of week,
        # Monday=1 ... Sunday=7), as used by Hive 2.x/3.x ``from_unixtime``.
        # Hive versions that format ``'u'`` differently are not covered here.
        assert fmt == "u"
        return str(datetime.fromtimestamp(seconds, timezone.utc).isoweekday())

    def date_sub(value: str, days: int) -> str:
        return (date.fromisoformat(value[:10]) - timedelta(days=days)).isoformat()

    def date_add(value: str, days: int) -> str:
        return (date.fromisoformat(value[:10]) + timedelta(days=days)).isoformat()

    def pmod(dividend: int, divisor: int) -> int:
        return dividend % divisor

    def date_format(value: str, fmt: str) -> str:
        day = date.fromisoformat(value[:10])
        return (
            fmt.replace("yyyy", f"{day.year:04d}")
            .replace("MM", f"{day.month:02d}")
            .replace("dd", f"{day.day:02d}")
        )

    connection = sqlite3.connect(":memory:")
    connection.create_function("unix_timestamp", 1, unix_timestamp)
    connection.create_function("from_unixtime", 2, from_unixtime)
    connection.create_function("date_sub", 2, date_sub)
    connection.create_function("date_add", 2, date_add)
    connection.create_function("pmod", 2, pmod)
    connection.create_function("INT", 1, int)
    connection.create_function("date_format", 2, date_format)

    expression = HiveEngineSpec._time_grain_expressions[grain].format(col="d")
    return [
        connection.execute(
            f"SELECT {expression} FROM (SELECT ? AS d)",  # noqa: S608
            (day.isoformat(),),
        ).fetchone()[0]
        for day in days
    ]


def test_week_time_grain_buckets_to_monday() -> None:
    """
    Check that every day of a week maps to that week's Monday with the Hive
    ``WEEK`` grain.
    """
    monday = date(2025, 1, 6)
    days = [monday + timedelta(days=offset) for offset in range(14)]
    buckets = _hive_grain_buckets(TimeGrain.WEEK, days)
    for offset, (day, bucket) in enumerate(zip(days, buckets, strict=True)):
        expected = monday + timedelta(days=(offset // 7) * 7)
        assert bucket == f"{expected.isoformat()} 00:00:00", day


@pytest.mark.parametrize(
    ("grain", "first_bucket"),
    [
        # the week of Sunday 2025-01-05 starts on that Sunday
        (TimeGrain.WEEK_STARTING_SUNDAY, date(2025, 1, 5)),
        # and ends on Saturday 2025-01-11
        (TimeGrain.WEEK_ENDING_SATURDAY, date(2025, 1, 11)),
    ],
)
def test_sunday_week_time_grains(grain: TimeGrain, first_bucket: date) -> None:
    """
    Check that the Hive weeks running Sunday to Saturday include their Sunday.
    """
    sunday = date(2025, 1, 5)
    days = [sunday + timedelta(days=offset) for offset in range(14)]
    buckets = _hive_grain_buckets(grain, days)
    for offset, (day, bucket) in enumerate(zip(days, buckets, strict=True)):
        expected = first_bucket + timedelta(days=(offset // 7) * 7)
        assert bucket == f"{expected.isoformat()} 00:00:00", day


def test_get_schema_from_engine_params() -> None:
    """
    Test the ``get_schema_from_engine_params`` method.
    """
    from superset.db_engine_specs.hive import HiveEngineSpec

    assert (
        HiveEngineSpec.get_schema_from_engine_params(
            make_url("hive://localhost:10000/default"), {}
        )
        == "default"
    )


@pytest.mark.parametrize(
    "catalog,schema",
    [
        (None, None),
        (None, "new_schema"),
        ("catalog", None),
        ("catalog", "new_schema"),
    ],
)
def test_adjust_engine_params(catalog: Optional[str], schema: Optional[str]) -> None:
    """
    Test that ``adjust_engine_params`` leaves the URI untouched.

    The URI database must not be rewritten to the selected schema: PyHive runs
    ``USE`` on it at connect time, and on Spark Thrift Server it can select a
    catalog, so overwriting it with the schema breaks table resolution (see
    issue #30208). Schema selection happens via ``get_prequeries`` instead.
    """
    from superset.db_engine_specs.hive import HiveEngineSpec

    uri = make_url("hive://localhost:10000/default")
    connect_args = {"foo": "bar"}

    adjusted_uri, adjusted_connect_args = HiveEngineSpec.adjust_engine_params(
        uri,
        connect_args,
        catalog=catalog,
        schema=schema,
    )
    assert adjusted_uri is uri
    assert adjusted_connect_args is connect_args
    assert connect_args == {"foo": "bar"}


@pytest.mark.parametrize(
    "catalog,schema,expected",
    [
        (None, None, []),
        ("catalog", None, []),
        (None, "new_schema", ["USE `new_schema`"]),
        ("catalog", "new_schema", ["USE `new_schema`"]),
        (None, "evil`schema", ["USE `evil``schema`"]),
    ],
)
def test_get_prequeries(
    mocker: MockerFixture,
    catalog: Optional[str],
    schema: Optional[str],
    expected: list[str],
) -> None:
    """
    Test that ``get_prequeries`` selects the schema with a ``USE`` statement.

    Together with ``supports_dynamic_schema`` this implements per-query schema
    selection, so unqualified table names resolve in the schema Superset
    attributes the query to.
    """
    from superset.db_engine_specs.hive import HiveEngineSpec

    assert HiveEngineSpec.supports_dynamic_schema

    database = mocker.MagicMock()
    assert (
        HiveEngineSpec.get_prequeries(database, catalog=catalog, schema=schema)
        == expected
    )


def test_select_star(mocker: MockerFixture) -> None:
    """
    Test the ``select_star`` method.
    """
    from superset.db_engine_specs.hive import HiveEngineSpec

    database = mocker.MagicMock()
    dialect = mocker.MagicMock()

    def quote_table(table: Table, dialect: Dialect) -> str:
        return ".".join(
            part for part in (table.catalog, table.schema, table.table) if part
        )

    mocker.patch.object(HiveEngineSpec, "quote_table", quote_table)

    HiveEngineSpec.select_star(
        database=database,
        table=Table("my_table", "my_schema", "my_catalog"),
        dialect=dialect,
        limit=100,
        show_cols=False,
        indent=True,
        latest_partition=False,
        cols=None,
    )

    query = database.compile_sqla_query.mock_calls[0][1][0]
    assert (
        str(query)
        == """
SELECT * \nFROM my_schema.my_table
 LIMIT :param_1
    """.strip()
    )


def test_get_view_names_escapes_schema(mocker: MockerFixture) -> None:
    """
    Test that ``get_view_names`` correctly escapes backticks in schema names
    within the SHOW VIEWS statement.
    """
    from superset.db_engine_specs.hive import HiveEngineSpec

    database = mocker.MagicMock()
    inspector = mocker.MagicMock()

    conn = mocker.MagicMock()
    cursor = mocker.MagicMock()
    cursor.fetchall.return_value = []
    conn.__enter__ = mocker.MagicMock(return_value=conn)
    conn.__exit__ = mocker.MagicMock(return_value=False)
    conn.cursor.return_value = cursor
    database.get_raw_connection.return_value = conn

    HiveEngineSpec.get_view_names(database, inspector, schema="evil` UNION SELECT 1--")
    cursor.execute.assert_called_once()
    sql = cursor.execute.call_args[0][0]
    assert "IN `evil`` UNION SELECT 1--`" in sql


def test_df_to_sql_escapes_like_wildcards(mocker: MockerFixture) -> None:
    """
    Test that ``df_to_sql`` escapes ``%`` and ``_`` wildcard characters in the
    SHOW TABLES LIKE pattern used to detect table existence.
    """
    import pandas as pd

    from superset.db_engine_specs.hive import HiveEngineSpec
    from superset.exceptions import SupersetException
    from superset.sql.parse import Table

    database = mocker.MagicMock()
    # Simulate an existing table so df_to_sql raises before reaching the upload path
    database.get_df.return_value = pd.DataFrame({"name": ["sales_%_2024"]})

    with pytest.raises(SupersetException, match="Table already exists"):
        HiveEngineSpec.df_to_sql(
            database=database,
            table=Table("sales_%_2024", "my_schema"),
            df=pd.DataFrame({"a": [1]}),
            to_sql_kwargs={"if_exists": "fail"},
        )

    database.get_df.assert_called_once()
    sql = database.get_df.call_args[0][0]
    assert r"\%" in sql
    assert r"\_" in sql
    assert "ESCAPE" in sql


def test_df_to_sql_quotes_column_names_with_backticks(
    mocker: MockerFixture, tmp_path: Path
) -> None:
    """
    Test that ``df_to_sql`` doubles embedded backticks in column names so each
    column is emitted as a single quoted identifier in the CREATE TABLE statement.
    """
    import pandas as pd

    from superset.db_engine_specs.hive import HiveEngineSpec

    mock_app = mocker.patch("superset.db_engine_specs.hive.app")
    mock_app.config = {
        "UPLOAD_FOLDER": str(tmp_path),
        "CSV_TO_HIVE_UPLOAD_DIRECTORY_FUNC": lambda *args: "prefix/",
    }
    mocker.patch("superset.db_engine_specs.hive.g")
    mocker.patch(
        "superset.db_engine_specs.hive.upload_to_s3",
        return_value="s3://bucket/prefix/",
    )
    get_engine = mocker.patch.object(HiveEngineSpec, "get_engine")
    conn = get_engine.return_value.__enter__.return_value.begin.return_value
    conn = conn.__enter__.return_value

    database = mocker.MagicMock()
    database.get_df.return_value = pd.DataFrame()

    HiveEngineSpec.df_to_sql(
        database=database,
        table=Table("uploaded", "my_schema"),
        df=pd.DataFrame({"a` STRING, b": ["x"], "plain": ["y"]}),
        to_sql_kwargs={"if_exists": "fail"},
    )

    conn.execute.assert_called_once()
    sql = str(conn.execute.call_args[0][0])
    assert "(`a`` STRING, b` STRING, `plain` STRING)" in sql


def test_partition_query_escapes_identifiers() -> None:
    """
    Test that ``_partition_query`` correctly backtick-quotes table and schema names
    in the SHOW PARTITIONS statement.
    """
    from superset.db_engine_specs.hive import HiveEngineSpec
    from superset.sql.parse import Table

    result = HiveEngineSpec._partition_query(
        table=Table("my_table", "my_schema"),
        indexes=[],
        database=None,  # type: ignore
    )
    assert result == "SHOW PARTITIONS `my_schema`.`my_table`"

    result = HiveEngineSpec._partition_query(
        table=Table("evil`tbl", "evil`schema"),
        indexes=[],
        database=None,  # type: ignore
    )
    assert result == "SHOW PARTITIONS `evil``schema`.`evil``tbl`"

    result = HiveEngineSpec._partition_query(
        table=Table("no_schema_tbl"),
        indexes=[],
        database=None,  # type: ignore
    )
    assert result == "SHOW PARTITIONS `no_schema_tbl`"


def test_identifier_quote_uses_backticks() -> None:
    """HiveQL/Spark SQL quote identifiers with backticks, not ANSI double
    quotes, unlike the PrestoEngineSpec parent class it otherwise reuses."""
    from superset.db_engine_specs.hive import HiveEngineSpec

    assert HiveEngineSpec.get_public_information()["identifier_quote"] == {
        "start": "`",
        "end": "`",
        "escape_by_doubling": True,
    }


def test_spark_identifier_quote_uses_backticks() -> None:
    """SparkEngineSpec inherits the backtick quoting from HiveEngineSpec."""
    from superset.db_engine_specs.spark import SparkEngineSpec

    assert SparkEngineSpec.get_public_information()["identifier_quote"] == {
        "start": "`",
        "end": "`",
        "escape_by_doubling": True,
    }


@pytest.mark.parametrize("engine_spec", ["hive", "spark", "databricks"])
@pytest.mark.parametrize(
    "method,expected",
    [
        ("epoch_to_dttm", "from_unixtime({col})"),
        (
            "epoch_ms_to_dttm",
            "from_unixtime(CAST(FLOOR(({col}) / 1000) AS BIGINT))",
        ),
        (
            "epoch_us_to_dttm",
            "from_unixtime(CAST(FLOOR(({col}) / 1000000) AS BIGINT))",
        ),
    ],
)
def test_epoch_to_dttm_passes_whole_seconds(
    engine_spec: str, method: str, expected: str
) -> None:
    """
    Hive's ``from_unixtime`` rejects anything but INT and BIGINT, and dividing
    two integers returns a DOUBLE. Spark SQL and Databricks interactive
    clusters inherit the templates.
    """
    from superset.db_engine_specs.databricks import DatabricksHiveEngineSpec
    from superset.db_engine_specs.hive import HiveEngineSpec
    from superset.db_engine_specs.spark import SparkEngineSpec

    specs = {
        "hive": HiveEngineSpec,
        "spark": SparkEngineSpec,
        "databricks": DatabricksHiveEngineSpec,
    }
    assert getattr(specs[engine_spec], method)() == expected


def test_hive_does_not_guess_the_epoch_partition_bucket() -> None:
    """
    `unix_timestamp(:value)` only belongs on engines where it parses. The
    one-argument form takes the bound being mirrored; the zero-argument form
    means "now" on Hive and is rejected at save time.
    """
    from superset.db_engine_specs.hive import HiveEngineSpec
    from superset.db_engine_specs.spark import SparkEngineSpec

    assert HiveEngineSpec.partition_value_transform_default is None
    # Spark SQL inherits from Hive and shares the syntax.
    assert SparkEngineSpec.partition_value_transform_default is None


def test_the_partition_transform_default_is_not_inherited_by_presto() -> None:
    """
    HiveEngineSpec extends PrestoEngineSpec, so pin that the default did not
    travel up: Presto has no `unix_timestamp`.
    """
    from superset.db_engine_specs.presto import PrestoEngineSpec

    assert PrestoEngineSpec.partition_value_transform_default is None


def test_hive_supports_partition_filter_mapping() -> None:
    """
    Hive tables are partition-directory laid out, so the editor offers the
    mapping. Spark SQL inherits from Hive and shares the layout.
    """
    from superset.db_engine_specs.hive import HiveEngineSpec
    from superset.db_engine_specs.spark import SparkEngineSpec

    assert HiveEngineSpec.supports_partition_filter_mapping is True
    assert SparkEngineSpec.supports_partition_filter_mapping is True


def test_partition_filter_mapping_is_not_inherited_by_presto() -> None:
    """
    HiveEngineSpec extends PrestoEngineSpec, so pin that the capability did not
    travel up: Presto/Trino tables are not partition-directory laid out.
    """
    from superset.db_engine_specs.presto import PrestoEngineSpec

    assert PrestoEngineSpec.supports_partition_filter_mapping is False


@pytest.mark.parametrize("quote", ["'", '"'])
def test_extract_hive_strict_partition_error(quote: str, app_context: None) -> None:
    """Thrift repr quoting must not obscure an actionable strict-mode error."""
    from superset.db_engine_specs.hive import HiveEngineSpec

    detail = "SemanticException [Error 10056]: No partition predicate found"
    error = Exception(
        f"TExecuteStatementResp(status=TStatus(errorMessage={quote}{detail}{quote}))"
    )
    message = HiveEngineSpec.extract_error_message(error)
    assert "Hive requires a partition filter" in message
    assert "TExecuteStatementResp" not in message


def test_extract_hive_structured_status() -> None:
    """Use the driver's message without depending on its repr format."""
    from types import SimpleNamespace

    from superset.db_engine_specs.hive import HiveEngineSpec

    error = Exception(
        SimpleNamespace(status=SimpleNamespace(errorMessage="Table 'events' not found"))
    )
    assert (
        HiveEngineSpec.extract_error_message(error)
        == "hive error: Table 'events' not found"
    )


@pytest.mark.parametrize("detail", ["ordinary database error", ""])
def test_extract_hive_error_fallback(detail: str) -> None:
    """Unstructured errors retain their original message."""
    from superset.db_engine_specs.hive import HiveEngineSpec

    assert (
        HiveEngineSpec.extract_error_message(Exception(detail))
        == f"hive error: {detail}"
    )


@pytest.mark.parametrize(
    "error, expected",
    [
        (
            "TExecuteStatementResp(status=TStatus("
            "errorMessage=\"Table not found 'events'\"))",
            "Table not found 'events'",
        ),
        ("plain failure", "plain failure"),
    ],
)
def test_extract_hive_error_from_string(error: str, expected: str) -> None:
    """SQL Lab hands `extract_errors` the stringified exception."""
    from superset.db_engine_specs.hive import HiveEngineSpec

    assert HiveEngineSpec._extract_error_message(error) == expected  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "timeout",
    [
        SoftTimeLimitExceeded(),
        SupersetTimeoutException(
            error_type=SupersetErrorType.BACKEND_TIMEOUT_ERROR,
            message="The query exceeded the 30 seconds timeout.",
            level=ErrorLevel.ERROR,
        ),
    ],
    ids=["async", "sync"],
)
def test_handle_cursor_propagates_time_limits(timeout: Exception) -> None:
    """
    A SQL Lab time limit that fires while the logs are fetched is not a failed
    ``fetch_logs`` call: it fires only once, so swallowing it leaves the query
    running until the hard limit.
    """
    from superset.db_engine_specs.hive import HiveEngineSpec

    # The pyhive driver needs thrift, which is not always installed.
    states = Mock(
        INITIALIZED_STATE="INITIALIZED_STATE",
        RUNNING_STATE="RUNNING_STATE",
        FINISHED_STATE="FINISHED_STATE",
    )
    hive = Mock(ttypes=Mock(TOperationState=states))

    app: Flask = Flask(__name__)
    app.config["DB_POLL_INTERVAL_SECONDS"] = {"hive": 0}
    query: Mock = Mock(id=1, progress=0)
    cursor: Mock = Mock()
    # Finite, so a swallowed time limit shows up as a failed assertion rather than
    # a loop that never ends.
    cursor.poll.side_effect = [
        Mock(operationState=states.RUNNING_STATE),
        Mock(operationState=states.RUNNING_STATE),
        Mock(operationState=states.FINISHED_STATE),
    ]
    cursor.fetch_logs.side_effect = timeout
    with (
        app.app_context(),
        patch("superset.db_engine_specs.hive.db") as db,
        patch("superset.db_engine_specs.hive.time.sleep"),
        patch.dict("sys.modules", {"pyhive": Mock(hive=hive), "pyhive.hive": hive}),
    ):
        db.session.query.return_value.filter_by.return_value.one.return_value = query
        query.status = "running"
        with pytest.raises(type(timeout)):
            HiveEngineSpec.handle_cursor(cursor, query)
    cursor.fetch_logs.assert_called_once_with()
    # Mock methods do not interrupt a guarded RPC, so cleanup remains enabled.
    assert cursor._operationHandle is not None
    cursor._connection._transport.close.assert_not_called()


@pytest.mark.parametrize(
    "timeout",
    [
        SoftTimeLimitExceeded(),
        SupersetTimeoutException(
            error_type=SupersetErrorType.BACKEND_TIMEOUT_ERROR,
            message="The query exceeded the 30 seconds timeout.",
            level=ErrorLevel.ERROR,
        ),
    ],
    ids=["async", "sync"],
)
@pytest.mark.parametrize("interrupted", ["poll", "fetch"])
def test_fetch_data_preserves_clean_cursor_on_time_limits(
    interrupted: str, timeout: Exception
) -> None:
    """A limit outside a guarded RPC leaves normal cleanup enabled."""
    from superset.db_engine_specs.base import BaseEngineSpec
    from superset.db_engine_specs.hive import HiveEngineSpec

    class ProgrammingError(Exception):
        pass

    # The pyhive driver needs thrift, which is not always installed.
    ttypes = Mock()
    pyhive = Mock(exc=Mock(ProgrammingError=ProgrammingError))
    cursor: Mock = Mock()
    if interrupted == "poll":
        cursor.poll.side_effect = timeout
    with (
        patch.dict(
            "sys.modules",
            {"pyhive": pyhive, "TCLIService": Mock(ttypes=ttypes)},
        ),
        patch.object(BaseEngineSpec, "fetch_data", side_effect=timeout),
    ):
        with pytest.raises(type(timeout)) as raised:
            HiveEngineSpec.fetch_data(cursor)

    assert raised.value is timeout
    assert cursor._operationHandle is not None
    cursor._connection._transport.close.assert_not_called()
    cursor.close.assert_not_called()


def test_handle_cursor_cancels_when_query_row_was_deleted() -> None:
    """
    Removing a running query from SQL Lab's history stops it and then deletes
    its row. If the delete lands before the next poll, the worker can't read
    STOPPED anymore, so a missing row has to cancel the query too.
    """
    from sqlalchemy.exc import NoResultFound

    from superset.db_engine_specs.hive import HiveEngineSpec

    # The pyhive driver needs thrift, which is not always installed.
    states = Mock(
        INITIALIZED_STATE="INITIALIZED_STATE",
        RUNNING_STATE="RUNNING_STATE",
        FINISHED_STATE="FINISHED_STATE",
    )
    hive = Mock(ttypes=Mock(TOperationState=states))

    app: Flask = Flask(__name__)
    app.config["DB_POLL_INTERVAL_SECONDS"] = {"hive": 0}
    query: Mock = Mock(id=1, progress=0, status="running")
    cursor: Mock = Mock()
    # Finite, so a missed cancel shows up as a failed assertion rather than a
    # loop that never ends.
    cursor.poll.side_effect = [
        Mock(operationState=states.RUNNING_STATE),
        Mock(operationState=states.FINISHED_STATE),
    ]
    cursor.fetch_logs.return_value = []
    with (
        app.app_context(),
        patch("superset.db_engine_specs.hive.db") as db,
        patch("superset.db_engine_specs.hive.time.sleep"),
        patch.dict("sys.modules", {"pyhive": Mock(hive=hive), "pyhive.hive": hive}),
    ):
        db.session.query.return_value.filter_by.return_value.one.side_effect = (
            NoResultFound()
        )
        with pytest.raises(NoResultFound):
            HiveEngineSpec.handle_cursor(cursor, query)

    cursor.cancel.assert_called_once_with()
    cursor.fetch_logs.assert_not_called()


def test_alias_unnamed_projections_not_inherited() -> None:
    """
    Hive-family engines name unaliased projections differently from Presto, so
    they don't inherit its alias rewrite.
    """
    from superset.db_engine_specs.databricks import DatabricksHiveEngineSpec
    from superset.db_engine_specs.hive import HiveEngineSpec
    from superset.db_engine_specs.spark import SparkEngineSpec

    sql = "SELECT count(*) FROM t"
    for spec in (HiveEngineSpec, SparkEngineSpec, DatabricksHiveEngineSpec):
        assert spec.alias_unnamed_projections(sql) == sql
