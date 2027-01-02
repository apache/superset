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

from collections.abc import Mapping, Sequence
from datetime import datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, PropertyMock

import pandas as pd
import pytest
from flask import Flask
from freezegun import freeze_time
from jinja2.exceptions import TemplateError, UndefinedError
from pytest_mock import MockerFixture
from sqlalchemy import create_engine
from sqlalchemy.dialects import sqlite
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.session import Session

from superset.connectors.sqla.models import (
    BaseDatasource,
    MAIN_DTTM_COL_CLEARED_KEY,
    SqlaTable,
    SqlMetric,
    TableColumn,
    validate_stored_expression,
)
from superset.daos.dataset import DatasetDAO
from superset.db_engine_specs.base import BaseEngineSpec
from superset.db_engine_specs.clickhouse import ClickHouseConnectEngineSpec
from superset.db_engine_specs.postgres import PostgresEngineSpec
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import (
    OAuth2RedirectError,
    QueryObjectValidationError,
    SupersetDisallowedSQLFunctionException,
    SupersetDisallowedSQLTableException,
    SupersetSecurityException,
    SupersetSyntaxErrorException,
    SupersetTemplateException,
)
from superset.models.core import Database
from superset.models.helpers import (
    ExploreMixin,
    validate_adhoc_subquery,
    validate_rendered_expression,
)
from superset.sql.parse import Table
from superset.subjects.models import Subject
from superset.subjects.types import SubjectType
from superset.superset_typing import (
    AdhocMetric,
    QueryObjectDict,
    ResultSetColumnType,
)
from superset.utils import json

SNOWFLAKE_URI = "snowflake://user:pass@account/db/sch"


def _snowflake_dataset(normalize_columns: bool) -> SqlaTable:
    """A Snowflake dataset whose column metadata is stored lowercase."""
    pytest.importorskip("snowflake.sqlalchemy")
    return SqlaTable(
        table_name="iris",
        schema="sch",
        database=Database(id=1, database_name="sf", sqlalchemy_uri=SNOWFLAKE_URI),
        normalize_columns=normalize_columns,
        main_dttm_col="added_at",
        columns=[
            TableColumn(column_name="species", type="VARCHAR"),
            TableColumn(column_name="added_at", type="TIMESTAMP_NTZ", is_dttm=True),
            TableColumn(column_name="amount", type="NUMBER"),
        ],
        metrics=[SqlMetric(metric_name="count", expression="COUNT(*)")],
    )


def _compile_snowflake(clause: Any) -> str:
    from snowflake.sqlalchemy.snowdialect import SnowflakeDialect

    return str(
        clause.compile(
            dialect=SnowflakeDialect(),
            compile_kwargs={"literal_binds": True},
        )
    )


@pytest.mark.parametrize("normalize_columns", [False, True])
def test_get_sqla_col_leaves_snowflake_lowercase_column_unquoted(
    normalize_columns: bool,
) -> None:
    """
    Lowercase Snowflake column metadata renders unquoted, so Snowflake folds it
    to the uppercase physical column, whatever ``normalize_columns`` is set to.
    """
    table = _snowflake_dataset(normalize_columns)
    species = table.get_column("species")
    assert species is not None

    assert _compile_snowflake(species.get_sqla_col()) == "species"


def test_get_sqla_col_quotes_snowflake_uppercase_column() -> None:
    """Exact-case uppercase metadata from a denormalized sync stays quoted."""
    table = _snowflake_dataset(normalize_columns=False)
    tbl_column = TableColumn(column_name="SPECIES", type="VARCHAR", table=table)

    assert _compile_snowflake(tbl_column.get_sqla_col()) == '"SPECIES"'


@pytest.mark.parametrize("normalize_columns", [False, True])
def test_get_sqla_col_quotes_snowflake_virtual_column(normalize_columns: bool) -> None:
    """Virtual column names are exact regardless of the normalization setting."""
    table = _snowflake_dataset(normalize_columns)
    table.sql = 'SELECT species AS "species" FROM iris'
    species = table.get_column("species")
    assert species is not None

    assert _compile_snowflake(species.get_sqla_col()) == '"species"'


@pytest.mark.parametrize("time_grain", [None, "P1M"])
def test_get_timestamp_expression_quotes_snowflake_virtual_column(
    time_grain: str | None,
) -> None:
    """Both timestamp construction paths preserve exact virtual column names."""
    table = _snowflake_dataset(normalize_columns=False)
    table.sql = 'SELECT added_at AS "added_at" FROM iris'
    added_at = table.get_column("added_at")
    assert added_at is not None

    rendered = _compile_snowflake(
        added_at.get_timestamp_expression(time_grain=time_grain)
    )

    assert '"added_at"' in rendered.replace('AS "added_at"', "")


def test_adhoc_metric_to_sqla_quotes_snowflake_virtual_column_fallback() -> None:
    """A missing column lookup still preserves exact virtual column names."""
    table = _snowflake_dataset(normalize_columns=False)
    table.sql = 'SELECT amount AS "amount" FROM iris'
    metric: AdhocMetric = {
        "expressionType": "SIMPLE",
        "aggregate": "SUM",
        "column": {"column_name": "amount"},
        "label": "total",
    }

    assert 'sum("amount")' in _compile_snowflake(table.adhoc_metric_to_sqla(metric, {}))


@pytest.mark.parametrize("time_grain", [None, "P1M"])
def test_get_timestamp_expression_leaves_snowflake_lowercase_column_unquoted(
    time_grain: str | None,
) -> None:
    """Timestamp columns, with and without a grain, render lowercase unquoted."""
    table = _snowflake_dataset(normalize_columns=False)
    added_at = table.get_column("added_at")
    assert added_at is not None

    rendered = _compile_snowflake(
        added_at.get_timestamp_expression(time_grain=time_grain)
    )

    assert '"added_at"' not in rendered.replace('AS "added_at"', "")
    assert "added_at" in rendered


def test_get_timestamp_expression_parses_postgres_varchar_with_date_format() -> None:
    """
    A Postgres VARCHAR column marked temporal with a ``python_date_format`` is
    parsed with that format before the time grain, not with a bare ``CAST``.
    """
    from sqlalchemy.dialects import postgresql

    table = SqlaTable(
        table_name="events",
        database=Database(
            id=1, database_name="pg", sqlalchemy_uri="postgresql://u:p@host/db"
        ),
        columns=[
            TableColumn(
                column_name="event_date",
                type="VARCHAR(10)",
                is_dttm=True,
                python_date_format="%d/%m/%Y",
            ),
        ],
    )
    event_date = table.get_column("event_date")
    assert event_date is not None

    rendered = str(
        event_date.get_timestamp_expression(time_grain="P1M").compile(
            dialect=postgresql.dialect()
        )
    )

    assert rendered == (
        "DATE_TRUNC('month', (TO_TIMESTAMP('+00 ' || (event_date),"
        " 'TZH DD/MM/YYYY') AT TIME ZONE 'UTC'))"
    )


@pytest.mark.parametrize("column_type", [None, "SOME_UNKNOWN_TYPE"])
def test_get_timestamp_expression_year_pdf_unknown_column_type(
    column_type: str | None,
) -> None:
    """
    A bare-year (``%Y``) column whose native type Superset does not
    recognize must not be treated as a native timestamp: the unknown-type
    fallback would otherwise skip the bare-year conversion and hand the raw
    year to ``DATE_TRUNC``, which Postgres rejects for integer/text years.
    """
    from sqlalchemy.dialects import postgresql

    table = SqlaTable(
        table_name="events",
        database=Database(
            id=1, database_name="pg", sqlalchemy_uri="postgresql://u:p@host/db"
        ),
        columns=[
            TableColumn(
                column_name="year",
                type=column_type,
                is_dttm=True,
                python_date_format="%Y",
            ),
        ],
    )
    year = table.get_column("year")
    assert year is not None

    rendered = str(
        year.get_timestamp_expression(time_grain="P1Y").compile(
            dialect=postgresql.dialect()
        )
    )

    assert rendered == (
        "DATE_TRUNC('year', MAKE_TIMESTAMP("
        "CAST(LEFT(CAST(year AS TEXT), 4) AS INTEGER), 1, 1, 0, 0, 0))"
    )


@pytest.mark.parametrize(
    "sqlalchemy_uri,expected",
    [
        (
            "duckdb:///:memory:",
            "DATE_TRUNC('year', MAKE_TIMESTAMP("
            "CAST(LEFT(CAST(year AS TEXT), 4) AS INTEGER), 1, 1, 0, 0, 0))",
        ),
        # BigQuery has no bare-year conversion, so an unrecognized type keeps
        # the historical DateTime fallback: the grain resolves through
        # DATETIME_TRUNC exactly as it did before the Postgres/DuckDB fix,
        # rather than leaving the ``{func}`` placeholder unsubstituted.
        ("bigquery://project/dataset", "DATETIME_TRUNC(year, YEAR)"),
    ],
)
@pytest.mark.parametrize("column_type", [None, "SOME_UNKNOWN_TYPE"])
def test_get_timestamp_expression_year_pdf_unknown_type_by_engine(
    sqlalchemy_uri: str,
    expected: str,
    column_type: str | None,
) -> None:
    table = SqlaTable(
        table_name="events",
        database=Database(id=1, database_name="db", sqlalchemy_uri=sqlalchemy_uri),
        columns=[
            TableColumn(
                column_name="year",
                type=column_type,
                is_dttm=True,
                python_date_format="%Y",
            ),
        ],
    )
    year = table.get_column("year")
    assert year is not None

    assert str(year.get_timestamp_expression(time_grain="P1Y")) == expected
    # Without a grain the bare column is passed through untouched.
    assert str(year.get_timestamp_expression(time_grain=None)) == "year"


def _postgres_string_time_column(
    python_date_format: str, sqlalchemy_uri: str = "postgresql://u:p@host/db"
) -> tuple[SqlaTable, TableColumn]:
    table = SqlaTable(
        table_name="events",
        database=Database(id=1, database_name="pg", sqlalchemy_uri=sqlalchemy_uri),
        columns=[
            TableColumn(
                column_name="event_date",
                type="VARCHAR(10)",
                is_dttm=True,
                python_date_format=python_date_format,
            ),
        ],
    )
    time_col = table.get_column("event_date")
    assert time_col is not None
    return table, time_col


def _compile_time_filter(
    app: Flask, table: SqlaTable, time_col: TableColumn, time_grain: str | None
) -> str:
    from sqlalchemy.dialects import postgresql

    with app.app_context():
        clause = table.get_time_filter(
            time_col=time_col,
            start_dttm=datetime(2024, 12, 1),
            end_dttm=datetime(2025, 1, 1),
            time_grain=time_grain,
        )
    assert clause is not None
    return " ".join(str(clause.compile(dialect=postgresql.dialect())).split())


def test_get_time_filter_parses_postgres_varchar_with_date_format(
    app: Flask,
) -> None:
    """
    Without a time grain (a chart's usual time range), a non-ISO string column
    is parsed with its format and compared against timestamp bounds, rather than
    compared as text against bounds rendered with that format.
    """
    table, time_col = _postgres_string_time_column("%d/%m/%Y")

    sql = _compile_time_filter(app, table, time_col, time_grain=None)

    parsed = (
        "(TO_TIMESTAMP('+00 ' || (event_date), 'TZH DD/MM/YYYY') AT TIME ZONE 'UTC')"
    )
    assert sql == (
        f"{parsed} >= "
        "CAST('2024-12-01 00:00:00.000000' AS TIMESTAMP) "
        f"AND {parsed} < "
        "CAST('2025-01-01 00:00:00.000000' AS TIMESTAMP)"
    )
    assert "01/12/2024" not in sql


def test_get_time_filter_parses_postgres_varchar_with_date_format_and_grain(
    app: Flask,
) -> None:
    """
    With a time grain the column is already parsed; the bounds are timestamp
    literals too, so they don't depend on the server's ``DateStyle``.
    """
    table, time_col = _postgres_string_time_column("%d/%m/%Y")

    sql = _compile_time_filter(app, table, time_col, time_grain="P1D")

    parsed = (
        "DATE_TRUNC('day', (TO_TIMESTAMP('+00 ' || (event_date), "
        "'TZH DD/MM/YYYY') AT TIME ZONE 'UTC'))"
    )
    assert sql == (
        f"{parsed} >= "
        "CAST('2024-12-01 00:00:00.000000' AS TIMESTAMP) "
        f"AND {parsed} < "
        "CAST('2025-01-01 00:00:00.000000' AS TIMESTAMP)"
    )


@pytest.mark.parametrize(
    "python_date_format,start,end",
    [
        # Date-only: the parsed value is midnight, so the bounds keep only their
        # day, as the text comparison of a ``%Y-%m-%d`` column does.
        ("%d/%m/%Y", "2024-12-01 00:00:00.000000", "2025-01-01 00:00:00.000000"),
        # With a time of day the offset still moves the bounds.
        (
            "%d/%m/%Y %H:%M",
            "2024-12-01 05:00:00.000000",
            "2025-01-01 05:00:00.000000",
        ),
    ],
)
def test_get_time_filter_parsed_varchar_bounds_with_hour_offset(
    app: Flask, python_date_format: str, start: str, end: str
) -> None:
    """
    An Hours offset shifts the bounds by some hours; on a date-only column that
    would drop the first day of the range and add the day after it.
    """
    table, time_col = _postgres_string_time_column(python_date_format)
    table.offset = -5

    sql = _compile_time_filter(app, table, time_col, time_grain=None)

    assert f">= CAST('{start}' AS TIMESTAMP)" in sql
    assert f"< CAST('{end}' AS TIMESTAMP)" in sql


@pytest.mark.parametrize(
    "python_date_format,start,end",
    [
        # Day-level formats round outward to whole days, so an end bound
        # with a time of day keeps that day: 18 Dec 13:30 ends at 19 Dec.
        ("%d/%m/%Y", "2024-11-18 00:00:00.000000", "2024-12-19 00:00:00.000000"),
        # Month-only formats parse to the 1st, so the bounds go to the 1st too,
        # as the text comparison of a ``%Y-%m`` column does.
        ("%m/%Y", "2024-11-01 00:00:00.000000", "2024-12-01 00:00:00.000000"),
        ("%b %Y", "2024-11-01 00:00:00.000000", "2024-12-01 00:00:00.000000"),
        # Year-only formats parse to 1 January; within one year the range is
        # empty, as it is for a ``%Y`` column compared as text.
        ("%y", "2024-01-01 00:00:00.000000", "2024-01-01 00:00:00.000000"),
    ],
)
def test_get_time_filter_parsed_varchar_bounds_cut_to_format_unit(
    app: Flask, python_date_format: str, start: str, end: str
) -> None:
    """
    A parsed date-only value starts the finest unit its format holds, so the
    bounds are cut to that unit: 18 Nov to 18 Dec matches 11/2024, not 12/2024.
    """
    from sqlalchemy.dialects import postgresql

    table, time_col = _postgres_string_time_column(python_date_format)

    with app.app_context():
        clause = table.get_time_filter(
            time_col=time_col,
            start_dttm=datetime(2024, 11, 18, 13, 30),
            end_dttm=datetime(2024, 12, 18, 13, 30),
        )
    assert clause is not None
    sql = " ".join(str(clause.compile(dialect=postgresql.dialect())).split())

    assert f">= CAST('{start}' AS TIMESTAMP)" in sql
    assert f"< CAST('{end}' AS TIMESTAMP)" in sql


@pytest.mark.parametrize("time_grain", [None, "P1D"])
def test_get_time_filter_keeps_postgres_varchar_with_iso_date_format(
    app: Flask, time_grain: str | None
) -> None:
    """An ISO format sorts as text, so its filter is left as it was."""
    table, time_col = _postgres_string_time_column("%Y-%m-%d")

    sql = _compile_time_filter(app, table, time_col, time_grain=time_grain)

    column = (
        "event_date"
        if time_grain is None
        else ("DATE_TRUNC('day', CAST(event_date AS TIMESTAMP))")
    )
    assert sql == (f"{column} >= '2024-12-01' AND {column} < '2025-01-01'")


@freeze_time("2024-01-05")
def test_get_time_filter_parses_swapped_iso_like_format_on_any_day(
    app: Flask,
) -> None:
    """
    ``%Y-%d-%m`` renders valid ISO text on days 1-12 only; whether the filter
    parses the column can't depend on the day the chart runs.
    """
    table, time_col = _postgres_string_time_column("%Y-%d-%m")

    sql = _compile_time_filter(app, table, time_col, time_grain=None)

    assert "TO_TIMESTAMP('+00 ' || (event_date), 'TZH YYYY-DD-MM')" in sql


def test_get_time_filter_leaves_varchar_on_other_engines(app: Flask) -> None:
    """Engines without a conversion keep comparing the stored text."""
    table, time_col = _postgres_string_time_column(
        "%d/%m/%Y", sqlalchemy_uri="mysql://u:p@host/db"
    )

    sql = _compile_time_filter(app, table, time_col, time_grain=None)

    assert sql == "event_date >= '01/12/2024' AND event_date < '01/01/2025'"


def test_adhoc_metric_to_sqla_leaves_snowflake_lowercase_column_unquoted() -> None:
    """
    A SIMPLE adhoc metric on a column absent from ``columns_by_name`` falls back
    to a bare ``column()``, which also renders lowercase unquoted.
    """
    table = _snowflake_dataset(normalize_columns=False)
    metric: AdhocMetric = {
        "expressionType": "SIMPLE",
        "aggregate": "SUM",
        "column": {"column_name": "amount"},
        "label": "total",
    }

    # Deliberately empty so the lookup misses and the fallback branch runs.
    rendered = _compile_snowflake(table.adhoc_metric_to_sqla(metric, {}))

    assert "sum(amount)" in rendered.lower()
    assert '"amount"' not in rendered


@pytest.mark.parametrize("normalize_columns", [False, True])
def test_snowflake_native_filter_query_leaves_lowercase_columns_unquoted(
    app: Flask,
    normalize_columns: bool,
) -> None:
    """
    The native filter values query references lowercase Snowflake columns
    unquoted. Quoting them makes Snowflake match the name case-sensitively and
    fail with ``invalid identifier '"species"'`` when the physical column is the
    case-insensitive (uppercase) ``SPECIES``.
    """
    table = _snowflake_dataset(normalize_columns)

    sql = table.get_query_str_extended(
        {
            "columns": ["species"],
            "metrics": [],
            "orderby": [("species", True)],
            "filter": [],
            "extras": {},
            "is_timeseries": False,
            "row_limit": 1000,
        }
    ).sql

    assert 'SELECT species AS "species"' in sql
    assert "GROUP BY species" in sql
    assert "ORDER BY species ASC" in sql
    assert '"species" ' not in sql.replace('AS "species"', "")


@pytest.mark.parametrize("normalize_columns", [False, True])
def test_snowflake_pivot_query_leaves_lowercase_columns_unquoted(
    app: Flask,
    normalize_columns: bool,
) -> None:
    """
    A pivot query (monthly temporal axis, a dimension, a filter and a count
    metric) references lowercase Snowflake columns unquoted.
    """
    table = _snowflake_dataset(normalize_columns)

    sql = table.get_query_str_extended(
        {
            "columns": [
                {
                    "label": "added_at",
                    "sqlExpression": "added_at",
                    "columnType": "BASE_AXIS",
                    "timeGrain": "P1M",
                    "isColumnReference": True,
                },
                "species",
            ],
            "metrics": ["count"],
            "orderby": [("count", False)],
            "filter": [{"col": "species", "op": "IN", "val": ["setosa"]}],
            "extras": {"time_grain_sqla": "P1M"},
            "is_timeseries": False,
            "row_limit": 1000,
        }
    ).sql

    assert (
        "SELECT DATE_TRUNC('MONTH', added_at) AS \"added_at\", "
        'species AS "species", COUNT(*) AS "count"'
    ) in sql
    assert "WHERE species IN ('setosa')" in sql
    assert "GROUP BY DATE_TRUNC('MONTH', added_at), species" in sql


def test_snowflake_virtual_dataset_quotes_lowercase_alias(app: Flask) -> None:
    """
    Virtual dataset columns are the exact cursor names, so a case-sensitive
    lowercase alias stays quoted and resolves against the subquery.
    """
    pytest.importorskip("snowflake.sqlalchemy")
    table = SqlaTable(
        table_name="v",
        schema="sch",
        database=Database(id=1, database_name="sf", sqlalchemy_uri=SNOWFLAKE_URI),
        sql='SELECT species AS "species" FROM iris',
        normalize_columns=False,
        columns=[TableColumn(column_name="species", type="VARCHAR")],
    )

    sql = table.get_query_str_extended(
        {
            "columns": ["species"],
            "metrics": [],
            "orderby": [("species", True)],
            "filter": [{"col": "species", "op": "IN", "val": ["setosa"]}],
            "extras": {},
            "is_timeseries": False,
            "row_limit": 1000,
        }
    ).sql

    assert 'SELECT "species" AS "species"' in sql
    assert "WHERE \"species\" IN ('setosa')" in sql
    assert 'GROUP BY "species"' in sql


def test_query_bubbles_errors(mocker: MockerFixture) -> None:
    """
    Test that the `query` method bubbles exceptions correctly.

    When a user needs to authenticate via OAuth2 to access data, a custom exception is
    raised. The exception needs to bubble up all the way to the frontend as a SIP-40
    compliant payload with the error type `DATABASE_OAUTH2_REDIRECT_URI` so that the
    frontend can initiate the OAuth2 authentication.

    This tests verifies that the method does not capture these exceptions; otherwise the
    user will be never be prompted to authenticate via OAuth2.
    """
    database = mocker.MagicMock()
    database.get_df.side_effect = OAuth2RedirectError(
        url="http://example.com",
        tab_id="1234",
        redirect_uri="http://redirect.example.com",
    )

    sqla_table = SqlaTable(
        table_name="my_sqla_table",
        columns=[],
        metrics=[],
        database=database,
    )
    mocker.patch.object(
        sqla_table,
        "get_query_str_extended",
        return_value=mocker.MagicMock(sql="SELECT * FROM my_sqla_table"),
    )
    query_obj: QueryObjectDict = {
        "granularity": None,
        "from_dttm": None,
        "to_dttm": None,
        "groupby": ["id", "username", "email"],
        "metrics": [],
        "is_timeseries": False,
        "filter": [],
    }
    with pytest.raises(OAuth2RedirectError):
        sqla_table.query(query_obj)


def _query_obj() -> QueryObjectDict:
    return {
        "granularity": None,
        "from_dttm": None,
        "to_dttm": None,
        "groupby": ["id"],
        "metrics": [],
        "is_timeseries": False,
        "filter": [],
    }


def _build_sqla_table_for_query(
    mocker: MockerFixture,
    sql: str,
    db_engine_spec: type[BaseEngineSpec] = PostgresEngineSpec,
) -> SqlaTable:
    database = mocker.MagicMock()
    database.db_engine_spec = db_engine_spec
    sqla_table = SqlaTable(
        table_name="my_sqla_table",
        columns=[],
        metrics=[],
        database=database,
    )
    mocker.patch.object(
        SqlaTable,
        "db_engine_spec",
        new=property(lambda self: db_engine_spec),
    )
    mocker.patch.object(
        sqla_table,
        "get_query_str_extended",
        return_value=mocker.MagicMock(sql=sql, labels_expected=[]),
    )
    return sqla_table


def test_query_blocks_disallowed_function_on_chart_data_path(
    mocker: MockerFixture,
) -> None:
    mocker.patch.dict(
        "flask.current_app.config",
        {
            "DISALLOWED_SQL_FUNCTIONS": {"postgresql": {"version"}},
            "DISALLOWED_SQL_TABLES": {},
        },
        clear=False,
    )
    sqla_table = _build_sqla_table_for_query(mocker, "SELECT version()")
    with pytest.raises(SupersetDisallowedSQLFunctionException):
        sqla_table.query(_query_obj())
    sqla_table.database.get_df.assert_not_called()  # type: ignore[attr-defined]


def test_query_blocks_function_configured_for_parent_engine_spec(
    mocker: MockerFixture,
) -> None:
    """
    ``clickhousedb`` subclasses ``clickhouse``; a function listed only under
    ``clickhouse`` still applies to the chart-data path of a ``clickhousedb``
    database.
    """
    mocker.patch.dict(
        "flask.current_app.config",
        {
            "DISALLOWED_SQL_FUNCTIONS": {"clickhouse": {"remote", "url"}},
            "DISALLOWED_SQL_TABLES": {},
        },
        clear=False,
    )
    sqla_table = _build_sqla_table_for_query(
        mocker,
        "SELECT * FROM remote('host', db, tbl)",
        db_engine_spec=ClickHouseConnectEngineSpec,
    )
    with pytest.raises(SupersetDisallowedSQLFunctionException):
        sqla_table.query(_query_obj())
    sqla_table.database.get_df.assert_not_called()  # type: ignore[attr-defined]


def test_query_blocks_disallowed_table_on_chart_data_path(
    mocker: MockerFixture,
) -> None:
    mocker.patch.dict(
        "flask.current_app.config",
        {
            "DISALLOWED_SQL_FUNCTIONS": {},
            "DISALLOWED_SQL_TABLES": {"postgresql": {"pg_authid"}},
        },
        clear=False,
    )
    sqla_table = _build_sqla_table_for_query(mocker, "SELECT rolname FROM pg_authid")
    with pytest.raises(SupersetDisallowedSQLTableException):
        sqla_table.query(_query_obj())
    sqla_table.database.get_df.assert_not_called()  # type: ignore[attr-defined]


def test_query_disallowed_table_error_reports_only_matched_tables(
    mocker: MockerFixture,
) -> None:
    mocker.patch.dict(
        "flask.current_app.config",
        {
            "DISALLOWED_SQL_FUNCTIONS": {},
            "DISALLOWED_SQL_TABLES": {
                "postgresql": {"pg_authid", "pg_shadow", "pg_stat_activity"}
            },
        },
        clear=False,
    )
    sqla_table = _build_sqla_table_for_query(mocker, "SELECT rolname FROM pg_authid")
    with pytest.raises(SupersetDisallowedSQLTableException) as excinfo:
        sqla_table.query(_query_obj())
    message = str(excinfo.value)
    assert "pg_authid" in message
    assert "pg_shadow" not in message
    assert "pg_stat_activity" not in message


def test_query_allows_benign_sql_on_chart_data_path(mocker: MockerFixture) -> None:
    mocker.patch.dict(
        "flask.current_app.config",
        {
            "DISALLOWED_SQL_FUNCTIONS": {"postgresql": {"version"}},
            "DISALLOWED_SQL_TABLES": {"postgresql": {"pg_authid"}},
        },
        clear=False,
    )
    sqla_table = _build_sqla_table_for_query(mocker, "SELECT id FROM my_sqla_table")
    sqla_table.database.get_df.return_value = pd.DataFrame()  # type: ignore[attr-defined]
    result = sqla_table.query(_query_obj())
    sqla_table.database.get_df.assert_called_once()  # type: ignore[attr-defined]
    assert result is not None


def test_permissions_without_catalog() -> None:
    """
    Test permissions when the table has no catalog.
    """
    database = Database(database_name="my_db")
    sqla_table = SqlaTable(
        table_name="my_sqla_table",
        columns=[],
        metrics=[],
        database=database,
        schema="schema1",
        catalog=None,
        id=1,
    )

    assert sqla_table.get_perm() == "[my_db].[my_sqla_table](id:1)"
    assert sqla_table.get_catalog_perm() is None
    assert sqla_table.get_schema_perm() == "[my_db].[schema1]"


def test_permissions_with_catalog() -> None:
    """
    Test permissions when the table with a catalog set.
    """
    database = Database(database_name="my_db")
    sqla_table = SqlaTable(
        table_name="my_sqla_table",
        columns=[],
        metrics=[],
        database=database,
        schema="schema1",
        catalog="db1",
        id=1,
    )

    assert sqla_table.get_perm() == "[my_db].[my_sqla_table](id:1)"
    assert sqla_table.get_catalog_perm() == "[my_db].[db1]"
    assert sqla_table.get_schema_perm() == "[my_db].[db1].[schema1]"


def test_query_datasources_by_name(mocker: MockerFixture) -> None:
    """
    Test the `query_datasources_by_name` method.
    """
    db = mocker.patch("superset.connectors.sqla.models.db")

    database = Database(database_name="my_db", id=1)
    sqla_table = SqlaTable(
        table_name="my_sqla_table",
        columns=[],
        metrics=[],
        database=database,
    )

    sqla_table.query_datasources_by_name(database, "my_table")
    db.session.query().filter_by.assert_called_with(
        database_id=1,
        table_name="my_table",
    )

    sqla_table.query_datasources_by_name(database, "my_table", "db1", "schema1")
    db.session.query().filter_by.assert_called_with(
        database_id=1,
        table_name="my_table",
        catalog="db1",
        schema="schema1",
    )


def test_query_datasources_by_permissions(mocker: MockerFixture) -> None:
    """
    Test the `query_datasources_by_permissions` method.
    """
    db = mocker.patch("superset.connectors.sqla.models.db")

    engine = create_engine("sqlite://")
    database = Database(database_name="my_db", id=1)
    sqla_table = SqlaTable(
        table_name="my_sqla_table",
        columns=[],
        metrics=[],
        database=database,
    )

    sqla_table.query_datasources_by_permissions(database, set(), set(), set())
    db.session.query().filter_by.assert_called_with(database_id=1)
    clause = db.session.query().filter_by().filter.mock_calls[0].args[0]
    assert str(clause.compile(engine, compile_kwargs={"literal_binds": True})) == ""


def test_query_datasources_by_permissions_with_catalog_schema(
    mocker: MockerFixture,
) -> None:
    """
    Test the `query_datasources_by_permissions` method passing a catalog and schema.
    """
    db = mocker.patch("superset.connectors.sqla.models.db")

    engine = create_engine("sqlite://")
    database = Database(database_name="my_db", id=1)
    sqla_table = SqlaTable(
        table_name="my_sqla_table",
        columns=[],
        metrics=[],
        database=database,
    )
    sqla_table.query_datasources_by_permissions(
        database,
        {"[my_db].[table1](id:1)"},
        {"[my_db].[db1]"},
        # pass as list to have deterministic order for test
        ["[my_db].[db1].[schema1]", "[my_other_db].[schema]"],  # type: ignore
    )
    clause = db.session.query().filter_by().filter.mock_calls[0].args[0]
    assert str(clause.compile(engine, compile_kwargs={"literal_binds": True})) == (
        "tables.perm IN ('[my_db].[table1](id:1)') OR "
        "tables.schema_perm IN ('[my_db].[db1].[schema1]', '[my_other_db].[schema]') OR "  # noqa: E501
        "tables.catalog_perm IN ('[my_db].[db1]')"
    )


def test_dataset_uniqueness(session: Session) -> None:
    """
    Test dataset uniqueness constraints.
    """
    Database.metadata.create_all(session.bind)

    database = Database(database_name="my_db", sqlalchemy_uri="sqlite://")

    # add prod.schema.table
    dataset = SqlaTable(
        database=database,
        catalog="prod",
        schema="schema",
        table_name="table",
    )
    session.add(dataset)
    session.commit()

    # add dev.schema.table
    dataset = SqlaTable(
        database=database,
        catalog="dev",
        schema="schema",
        table_name="table",
    )
    session.add(dataset)
    session.commit()

    # try to add dev.schema.table again, fails
    dataset = SqlaTable(
        database=database,
        catalog="dev",
        schema="schema",
        table_name="table",
    )
    session.add(dataset)
    with pytest.raises(IntegrityError):
        session.commit()
    session.rollback()

    # add schema.table
    dataset = SqlaTable(
        database=database,
        catalog=None,
        schema="schema",
        table_name="table",
    )
    session.add(dataset)
    session.commit()

    # add schema.table again, works because in SQL `NULlL != NULL`
    dataset = SqlaTable(
        database=database,
        catalog=None,
        schema="schema",
        table_name="table",
    )
    session.add(dataset)
    session.commit()

    # but the DAO enforces application logic for uniqueness
    assert not DatasetDAO.validate_uniqueness(
        database,
        Table("table", "schema", None),
    )

    assert DatasetDAO.validate_uniqueness(
        database,
        Table("table", "schema", "some_catalog"),
    )


def test_normalize_prequery_result_type_custom_sql() -> None:
    """
    Test that the `_normalize_prequery_result_type` can handle custom SQL.
    """
    sqla_table = SqlaTable(
        table_name="my_sqla_table",
        columns=[],
        metrics=[],
        database=Database(database_name="my_db", sqlalchemy_uri="sqlite://"),
    )
    row: pd.Series = {
        "custom_sql": "Car",
    }
    dimension: str = "custom_sql"
    columns_by_name: dict[str, TableColumn] = {
        "product_line": TableColumn(column_name="product_line"),
    }
    assert (
        sqla_table._normalize_prequery_result_type(row, dimension, columns_by_name)
        == "Car"
    )


def _fetch_metadata_table(mocker: MockerFixture, **kwargs: Any) -> SqlaTable:
    """A table whose source reports one temporal column and one partition key."""
    database = mocker.MagicMock()
    database.get_metrics.return_value = []
    # A real engine spec, so `is_temporal` resolves the declared type instead
    # of comparing a mock against `GenericDataType.TEMPORAL`.
    database.db_engine_spec = BaseEngineSpec

    table = SqlaTable(table_name="web_events", database=database, **kwargs)
    mocker.patch.object(
        table,
        "external_metadata",
        return_value=[
            {"column_name": "event_time", "type": "TIMESTAMP"},
            {"column_name": "dt_epoch", "type": "TIMESTAMP"},
        ],
    )
    mocker.patch("superset.connectors.sqla.models.db.session")
    mocker.patch(
        "superset.connectors.sqla.models.config", {"SQLA_TABLE_MUTATOR": lambda x: None}
    )
    return table


def test_fetch_metadata_reads_each_source_column_name_a_bounded_number_of_times(
    mocker: MockerFixture,
) -> None:
    """Refreshing a wide table must not rescan the source for every old column."""
    reads = 0

    class CountingColumn(dict[str, Any]):
        def __getitem__(self, key: str) -> Any:
            nonlocal reads
            reads += key == "column_name"
            return super().__getitem__(key)

    names = [f"col_{i}" for i in range(100)]
    table = _fetch_metadata_table(mocker)
    table.columns = [TableColumn(column_name=name, type="INTEGER") for name in names]
    mocker.patch.object(
        table,
        "external_metadata",
        return_value=[
            CountingColumn(column_name=name, type="INTEGER") for name in names[1:]
        ],
    )

    result = table.fetch_metadata()

    assert result.removed == ["col_0"]
    assert reads <= 10 * len(names)


def test_fetch_metadata_does_not_default_onto_the_partition_column(
    mocker: MockerFixture,
) -> None:
    """
    A POST can set `partition_column` before any column exists, so create
    validates the mapping with no `main_dttm_col` to resolve against. If
    `fetch_metadata` then picks that same column as the default datetime
    column, the mapping resolves onto itself -- and nobody asked for it.

    The partition column is also a poor default on its own merits: an epoch
    integer or a lowercased key that no analyst filters on.
    """
    table = _fetch_metadata_table(mocker)
    table.partition_column = "event_time"

    table.fetch_metadata()

    assert table.main_dttm_col == "dt_epoch"


def test_fetch_metadata_leaves_no_default_when_only_the_partition_column_is_temporal(
    mocker: MockerFixture,
) -> None:
    """
    No default datetime column is the right answer here, not a self-mapping.
    """
    table = _fetch_metadata_table(mocker)
    table.partition_column = "event_time"
    mocker.patch.object(
        table,
        "external_metadata",
        return_value=[
            {"column_name": "event_time", "type": "TIMESTAMP"},
            {"column_name": "country", "type": "VARCHAR"},
        ],
    )

    table.fetch_metadata()

    assert table.main_dttm_col is None


def test_fetch_metadata_still_defaults_without_a_partition_column(
    mocker: MockerFixture,
) -> None:
    """The entire installed base: unchanged."""
    table = _fetch_metadata_table(mocker)

    table.fetch_metadata()

    assert table.main_dttm_col == "event_time"


def test_fetch_metadata_keeps_a_cleared_default_datetime_column(
    mocker: MockerFixture,
) -> None:
    """
    A dataset that was synced before (it has columns) and whose default
    datetime column was then cleared keeps it cleared across a later sync.
    """
    table = _fetch_metadata_table(
        mocker, extra=json.dumps({MAIN_DTTM_COL_CLEARED_KEY: True})
    )
    table.columns = [
        TableColumn(column_name="event_time", type="TIMESTAMP", is_dttm=True),
        TableColumn(column_name="dt_epoch", type="TIMESTAMP", is_dttm=True),
    ]
    table.main_dttm_col = None

    table.fetch_metadata()

    assert table.main_dttm_col is None


def test_fetch_metadata_defaults_a_synced_dataset_that_never_had_one(
    mocker: MockerFixture,
) -> None:
    """
    Without the marker, NULL means "never set": a later sync that finds a date
    column still picks it, e.g. for a dataset whose first sync found none.
    """
    table = _fetch_metadata_table(mocker, extra=json.dumps({"warning_markdown": "x"}))
    table.columns = [
        TableColumn(column_name="event_time", type="TIMESTAMP", is_dttm=True),
    ]

    table.fetch_metadata()

    assert table.main_dttm_col == "event_time"


@pytest.mark.parametrize("extra", ["null", "42", "[]"])
def test_fetch_metadata_with_a_non_object_extra_still_defaults(
    mocker: MockerFixture,
    extra: str,
) -> None:
    """A stored `extra` that isn't a JSON object doesn't break the sync."""
    table = _fetch_metadata_table(mocker, extra=extra)

    table.fetch_metadata()

    assert table.main_dttm_col == "event_time"


def test_fetch_metadata_with_comment_field_new_columns(mocker: MockerFixture) -> None:
    """Test that fetch_metadata correctly assigns comment field to description
    for new columns
    """
    # Mock database
    database = mocker.MagicMock()
    database.get_metrics.return_value = []

    # Mock db_engine_spec
    mock_db_engine_spec = mocker.MagicMock()
    mock_db_engine_spec.alter_new_orm_column = mocker.MagicMock()
    database.db_engine_spec = mock_db_engine_spec

    # Create table
    table = SqlaTable(
        table_name="test_table",
        database=database,
    )

    # Mock external_metadata to return columns with comment fields
    mock_columns = [
        {
            "column_name": "id",
            "type": "INTEGER",
            "comment": "Primary key identifier",
        },
        {
            "column_name": "name",
            "type": "VARCHAR",
            "comment": "Full name of the user",
        },
        {
            "column_name": "status",
            "type": "VARCHAR",
            # No comment field for this column
        },
    ]

    # Mock dependencies
    mocker.patch.object(table, "external_metadata", return_value=mock_columns)
    mocker.patch("superset.connectors.sqla.models.db.session")
    mocker.patch(
        "superset.connectors.sqla.models.config", {"SQLA_TABLE_MUTATOR": lambda x: None}
    )

    # Execute fetch_metadata
    result = table.fetch_metadata()

    assert len(result.added) == 3
    assert set(result.added) == {"id", "name", "status"}

    # Check that descriptions were set correctly from comments
    columns_by_name = {col.column_name: col for col in table.columns}

    assert columns_by_name["id"].description == "Primary key identifier"
    assert columns_by_name["name"].description == "Full name of the user"
    # Column without comment should have None description
    assert columns_by_name["status"].description is None


def test_fetch_metadata_with_comment_field_existing_columns(
    mocker: MockerFixture,
) -> None:
    """Test that fetch_metadata correctly updates description for existing columns"""
    # Mock database
    database = mocker.MagicMock()
    database.get_metrics.return_value = []

    # Mock db_engine_spec
    mock_db_engine_spec = mocker.MagicMock()
    mock_db_engine_spec.alter_new_orm_column = mocker.MagicMock()
    database.db_engine_spec = mock_db_engine_spec

    # Create table with existing columns
    table = SqlaTable(
        table_name="test_table_existing",
        database=database,
    )
    table.id = 1  # Set ID so it's treated as existing table

    # Create existing columns
    existing_col1 = TableColumn(
        column_name="id",
        type="INTEGER",
        table=table,
        description="Old description",
    )
    existing_col2 = TableColumn(
        column_name="name",
        type="VARCHAR",
        table=table,
    )
    table.columns = [existing_col1, existing_col2]

    # Mock external_metadata to return updated columns with comments
    mock_columns = [
        {
            "column_name": "id",
            "type": "INTEGER",
            "comment": "Updated primary key description",
        },
        {
            "column_name": "name",
            "type": "VARCHAR",
            "comment": "Updated name description",
        },
    ]

    # Mock dependencies
    mock_session = mocker.patch("superset.connectors.sqla.models.db.session")
    mock_session.query.return_value.filter.return_value.all.return_value = [
        existing_col1,
        existing_col2,
    ]
    mocker.patch.object(table, "external_metadata", return_value=mock_columns)
    mocker.patch(
        "superset.connectors.sqla.models.config", {"SQLA_TABLE_MUTATOR": lambda x: None}
    )

    # Execute fetch_metadata
    result = table.fetch_metadata()

    assert len(result.added) == 0

    # Check that descriptions were updated from comments
    columns_by_name = {col.column_name: col for col in table.columns}

    assert columns_by_name["id"].description == "Updated primary key description"
    assert columns_by_name["name"].description == "Updated name description"


def test_fetch_metadata_sets_expression_for_expanded_nested_columns(
    mocker: MockerFixture,
) -> None:
    """
    Test that fetch_metadata uses the `expression` hint provided by the db engine
    spec (e.g. Trino's expansion of nested `ROW` columns via `expand_rows`) to set
    the physical `TableColumn.expression`.

    Without this, a nested column like `metadata.uuid` would have no expression,
    causing SQLAlchemy to render the whole dotted `column_name` as a single quoted
    identifier (`"metadata.uuid"`), which Trino rejects, instead of the correct
    per-segment quoting (`"metadata"."uuid"`).

    See: https://github.com/apache/superset/issues/27034
    """
    # Mock database
    database: MagicMock = mocker.MagicMock()
    database.get_metrics.return_value = []

    # Mock db_engine_spec
    mock_db_engine_spec: MagicMock = mocker.MagicMock()
    mock_db_engine_spec.alter_new_orm_column = mocker.MagicMock()
    database.db_engine_spec = mock_db_engine_spec

    # Create table with a pre-existing (already synced) expanded column, to also
    # cover the "sync columns from source" (re-fetch) code path
    table: SqlaTable = SqlaTable(table_name="test_table_nested", database=database)
    table.id = 1

    existing_col: TableColumn = TableColumn(
        column_name="metadata.uuid",
        type="VARCHAR",
        table=table,
        expression="",
    )
    table.columns = [existing_col]

    mock_columns: list[dict[str, str]] = [
        {
            "column_name": "metadata",
            "type": "ROW",
        },
        {
            "column_name": "metadata.uuid",
            "type": "VARCHAR",
            "expression": '"metadata"."uuid"',
            "query_as": '"metadata"."uuid" AS "metadata.uuid"',
        },
    ]

    mock_session: MagicMock = mocker.patch("superset.connectors.sqla.models.db.session")
    mock_session.query.return_value.filter.return_value.all.return_value = [
        existing_col
    ]
    mocker.patch.object(table, "external_metadata", return_value=mock_columns)
    mocker.patch(
        "superset.connectors.sqla.models.config", {"SQLA_TABLE_MUTATOR": lambda x: None}
    )

    table.fetch_metadata()

    columns_by_name: dict[str, TableColumn] = {
        col.column_name: col for col in table.columns
    }
    assert len(table.columns) == len(mock_columns)
    assert not columns_by_name["metadata"].expression
    assert columns_by_name["metadata.uuid"].expression == '"metadata"."uuid"'

    # Re-run fetch_metadata a second time to simulate re-syncing columns from
    # source. The previously synced physical column now carries a truthy
    # `expression`, which must not cause it to be duplicated in `self.columns`.
    mock_session_2 = mocker.patch("superset.connectors.sqla.models.db.session")
    mock_session_2.query.return_value.filter.return_value.all.return_value = list(
        table.columns
    )
    mocker.patch.object(table, "external_metadata", return_value=mock_columns)

    table.fetch_metadata()

    assert len(table.columns) == len(mock_columns)
    columns_by_name = {col.column_name: col for col in table.columns}
    assert not columns_by_name["metadata"].expression
    assert columns_by_name["metadata.uuid"].expression == '"metadata"."uuid"'


def test_fetch_metadata_mixed_comment_scenarios(mocker: MockerFixture) -> None:
    """Test fetch_metadata with mix of new/existing columns and with/without
    comments
    """
    # Mock database
    database = mocker.MagicMock()
    database.get_metrics.return_value = []

    # Mock db_engine_spec
    mock_db_engine_spec = mocker.MagicMock()
    mock_db_engine_spec.alter_new_orm_column = mocker.MagicMock()
    database.db_engine_spec = mock_db_engine_spec

    # Create table with one existing column
    table = SqlaTable(
        table_name="test_table_mixed",
        database=database,
    )
    table.id = 1

    existing_col = TableColumn(
        column_name="existing_col",
        type="INTEGER",
        table=table,
        description="Existing description",
    )
    table.columns = [existing_col]

    # Mock external_metadata with mixed scenarios
    mock_columns = [
        {
            "column_name": "existing_col",
            "type": "INTEGER",
            "comment": "Updated existing column comment",
        },
        {
            "column_name": "new_with_comment",
            "type": "VARCHAR",
            "comment": "New column with comment",
        },
        {
            "column_name": "new_without_comment",
            "type": "VARCHAR",
            # No comment field
        },
    ]

    # Mock dependencies
    mock_session = mocker.patch("superset.connectors.sqla.models.db.session")
    mock_session.query.return_value.filter.return_value.all.return_value = [
        existing_col
    ]
    mocker.patch.object(table, "external_metadata", return_value=mock_columns)
    mocker.patch(
        "superset.connectors.sqla.models.config", {"SQLA_TABLE_MUTATOR": lambda x: None}
    )

    # Execute fetch_metadata
    result = table.fetch_metadata()

    assert len(result.added) == 2
    assert set(result.added) == {"new_with_comment", "new_without_comment"}

    # Check all column descriptions
    columns_by_name = {col.column_name: col for col in table.columns}

    # Existing column should have updated description
    assert (
        columns_by_name["existing_col"].description == "Updated existing column comment"
    )

    # New column with comment should have description set
    assert columns_by_name["new_with_comment"].description == "New column with comment"

    # New column without comment should have None description
    assert columns_by_name["new_without_comment"].description is None


def test_fetch_metadata_no_comment_field_safe_handling(
    mocker: MockerFixture,
) -> None:
    """Test that fetch_metadata safely handles columns with no comment field"""
    # Mock database
    database = mocker.MagicMock()
    database.get_metrics.return_value = []

    # Mock db_engine_spec
    mock_db_engine_spec = mocker.MagicMock()
    mock_db_engine_spec.alter_new_orm_column = mocker.MagicMock()
    database.db_engine_spec = mock_db_engine_spec

    # Create table
    table = SqlaTable(
        table_name="test_table_no_comments",
        database=database,
    )

    # Mock external_metadata with columns that have no comment fields
    mock_columns = [
        {"column_name": "col1", "type": "INTEGER"},
        {"column_name": "col2", "type": "VARCHAR"},
    ]

    # Mock dependencies
    mocker.patch.object(table, "external_metadata", return_value=mock_columns)
    mocker.patch("superset.connectors.sqla.models.db.session")
    mocker.patch(
        "superset.connectors.sqla.models.config", {"SQLA_TABLE_MUTATOR": lambda x: None}
    )

    # Execute fetch_metadata - should not raise any exceptions
    result = table.fetch_metadata()

    assert len(result.added) == 2
    assert set(result.added) == {"col1", "col2"}

    # Check that descriptions are None (not set)
    columns_by_name = {col.column_name: col for col in table.columns}
    assert columns_by_name["col1"].description is None
    assert columns_by_name["col2"].description is None


def test_fetch_metadata_empty_comment_field_handling(mocker: MockerFixture) -> None:
    """Test that fetch_metadata handles empty comment fields correctly"""
    # Mock database
    database = mocker.MagicMock()
    database.get_metrics.return_value = []

    # Mock db_engine_spec
    mock_db_engine_spec = mocker.MagicMock()
    mock_db_engine_spec.alter_new_orm_column = mocker.MagicMock()
    database.db_engine_spec = mock_db_engine_spec

    # Create table
    table = SqlaTable(
        table_name="test_table_empty_comments",
        database=database,
    )

    # Mock external_metadata with empty comment fields
    mock_columns = [
        {
            "column_name": "col_with_empty_comment",
            "type": "INTEGER",
            "comment": "",  # Empty string comment
        },
        {
            "column_name": "col_with_none_comment",
            "type": "VARCHAR",
            "comment": None,  # None comment
        },
        {
            "column_name": "col_with_valid_comment",
            "type": "VARCHAR",
            "comment": "Valid comment",
        },
    ]

    # Mock dependencies
    mocker.patch.object(table, "external_metadata", return_value=mock_columns)
    mocker.patch("superset.connectors.sqla.models.db.session")
    mocker.patch(
        "superset.connectors.sqla.models.config", {"SQLA_TABLE_MUTATOR": lambda x: None}
    )

    # Execute fetch_metadata
    result = table.fetch_metadata()

    assert len(result.added) == 3

    columns_by_name = {col.column_name: col for col in table.columns}

    # Empty string comment should not be set (falsy)
    assert columns_by_name["col_with_empty_comment"].description is None

    # None comment should not be set
    assert columns_by_name["col_with_none_comment"].description is None

    # Valid comment should be set
    assert columns_by_name["col_with_valid_comment"].description == "Valid comment"


def _table_for_fetch_metadata(
    mocker: MockerFixture,
    source_columns: Sequence[Mapping[str, object]],
    existing: list[dict[str, str]] | None = None,
) -> SqlaTable:
    """Build a SqlaTable whose ``fetch_metadata`` reads *source_columns*."""
    database = mocker.MagicMock()
    database.get_metrics.return_value = []
    database.db_engine_spec = mocker.MagicMock()
    table = SqlaTable(table_name="test_table", database=database)
    table.id = 1
    existing_cols = [
        TableColumn(
            column_name=spec["column_name"],
            type=spec["type"],
            table=table,
            expression=spec.get("expression") or "",
        )
        for spec in existing or []
    ]
    table.columns = existing_cols
    mock_session = mocker.patch("superset.connectors.sqla.models.db.session")
    mock_session.query.return_value.filter.return_value.all.return_value = existing_cols
    mocker.patch.object(table, "external_metadata", return_value=source_columns)
    return table


def test_fetch_metadata_bumps_changed_on_when_column_type_changes(
    mocker: MockerFixture,
) -> None:
    """Schema drift on an existing column must bump ``changed_on``.

    ``query_cache_key`` includes ``datasource.changed_on``; without this bump
    a Refresh-columns action would keep serving chart results computed
    against the previous type. See #43918.
    """
    table = _table_for_fetch_metadata(
        mocker,
        source_columns=[{"column_name": "revenue", "type": "INTEGER"}],
        existing=[{"column_name": "revenue", "type": "VARCHAR"}],
    )
    table.changed_on = datetime(2024, 6, 1, 12, 0, 0)

    with freeze_time("2024-06-01 12:00:05"):
        result = table.fetch_metadata()

    assert result.modified == ["revenue"]
    assert table.changed_on == datetime(2024, 6, 1, 12, 0, 5)


def test_fetch_metadata_bumps_changed_on_when_column_added(
    mocker: MockerFixture,
) -> None:
    """A newly discovered source column must bump ``changed_on``."""
    table = _table_for_fetch_metadata(
        mocker,
        source_columns=[
            {"column_name": "id", "type": "INTEGER"},
            {"column_name": "name", "type": "VARCHAR"},
        ],
        existing=[{"column_name": "id", "type": "INTEGER"}],
    )
    table.changed_on = datetime(2024, 6, 1, 12, 0, 0)

    with freeze_time("2024-06-01 12:00:05"):
        result = table.fetch_metadata()

    assert result.added == ["name"]
    assert table.changed_on == datetime(2024, 6, 1, 12, 0, 5)


def test_fetch_metadata_bumps_changed_on_when_physical_column_removed(
    mocker: MockerFixture,
) -> None:
    """Dropping a physical source column must bump ``changed_on``."""
    table = _table_for_fetch_metadata(
        mocker,
        source_columns=[{"column_name": "id", "type": "INTEGER"}],
        existing=[
            {"column_name": "id", "type": "INTEGER"},
            {"column_name": "name", "type": "VARCHAR"},
        ],
    )
    table.changed_on = datetime(2024, 6, 1, 12, 0, 0)

    with freeze_time("2024-06-01 12:00:05"):
        result = table.fetch_metadata()

    assert result.removed == ["name"]
    assert table.changed_on == datetime(2024, 6, 1, 12, 0, 5)


def test_fetch_metadata_drops_nested_physical_column_and_bumps_changed_on(
    mocker: MockerFixture,
) -> None:
    """A dropped nested ROW field has an expression but is still physical.

    Keeping it would leave a stale TableColumn and skip the changed_on bump.
    """
    table = _table_for_fetch_metadata(
        mocker,
        source_columns=[{"column_name": "id", "type": "INTEGER"}],
        existing=[
            {"column_name": "id", "type": "INTEGER"},
            {
                "column_name": "metadata.uuid",
                "type": "VARCHAR",
                "expression": '"metadata"."uuid"',
            },
        ],
    )
    table.changed_on = datetime(2024, 6, 1, 12, 0, 0)

    with freeze_time("2024-06-01 12:00:05"):
        result = table.fetch_metadata()

    assert "metadata.uuid" in result.removed
    assert all(col.column_name != "metadata.uuid" for col in table.columns)
    assert table.changed_on == datetime(2024, 6, 1, 12, 0, 5)


def test_fetch_metadata_bumps_changed_on_when_expression_changes(
    mocker: MockerFixture,
) -> None:
    """A physical expression change is schema drift and must bump ``changed_on``."""
    table = _table_for_fetch_metadata(
        mocker,
        source_columns=[
            {
                "column_name": "metadata.uuid",
                "type": "VARCHAR",
                "expression": '"metadata"."uuid"',
            }
        ],
        existing=[
            {
                "column_name": "metadata.uuid",
                "type": "VARCHAR",
                "expression": "",
            }
        ],
    )
    table.changed_on = datetime(2024, 6, 1, 12, 0, 0)

    with freeze_time("2024-06-01 12:00:05"):
        result = table.fetch_metadata()

    assert result.modified == ["metadata.uuid"]
    assert table.changed_on == datetime(2024, 6, 1, 12, 0, 5)


def test_fetch_metadata_does_not_bump_changed_on_when_schema_unchanged(
    mocker: MockerFixture,
) -> None:
    """A no-op refresh must not invalidate chart cache keys."""
    table = _table_for_fetch_metadata(
        mocker,
        source_columns=[{"column_name": "revenue", "type": "INTEGER"}],
        existing=[{"column_name": "revenue", "type": "INTEGER"}],
    )
    original_changed_on = datetime(2024, 6, 1, 12, 0, 0)
    table.changed_on = original_changed_on

    with freeze_time("2024-06-01 12:00:05"):
        result = table.fetch_metadata()

    assert result.added == []
    assert result.modified == []
    assert result.removed == []
    assert table.changed_on == original_changed_on


def test_fetch_metadata_does_not_bump_changed_on_for_kept_virtual_columns(
    mocker: MockerFixture,
) -> None:
    """Calculated columns are reported in ``removed`` but kept; that is not drift."""
    table = _table_for_fetch_metadata(
        mocker,
        source_columns=[{"column_name": "id", "type": "INTEGER"}],
        existing=[
            {"column_name": "id", "type": "INTEGER"},
            {
                "column_name": "profit",
                "type": "INTEGER",
                "expression": "revenue - cost",
            },
        ],
    )
    original_changed_on = datetime(2024, 6, 1, 12, 0, 0)
    table.changed_on = original_changed_on

    with freeze_time("2024-06-01 12:00:05"):
        result = table.fetch_metadata()

    assert "profit" in result.removed
    assert any(col.column_name == "profit" for col in table.columns)
    assert table.changed_on == original_changed_on


def test_fetch_metadata_keeps_groupby_and_filterable_on_existing_columns(
    mocker: MockerFixture,
) -> None:
    """A column sync must not reset flags the dataset owner turned off.

    ``PUT /api/v1/dataset/<id>?override_columns=true`` runs ``fetch_metadata``
    after the update commits, so resetting them reverted the same save.
    """
    table = _table_for_fetch_metadata(
        mocker,
        source_columns=[
            {"column_name": "id", "type": "INTEGER"},
            {"column_name": "legacy", "type": "INTEGER"},
            {"column_name": "name", "type": "VARCHAR"},
        ],
        existing=[
            {"column_name": "id", "type": "INTEGER"},
            {"column_name": "legacy", "type": "INTEGER"},
        ],
    )
    table.columns[0].groupby = False
    table.columns[0].filterable = False
    # A row from before the flags had defaults: unset, not turned off.
    table.columns[1].groupby = None
    table.columns[1].filterable = None

    table.fetch_metadata()

    columns_by_name = {col.column_name: col for col in table.columns}
    assert columns_by_name["id"].groupby is False
    assert columns_by_name["id"].filterable is False
    assert columns_by_name["legacy"].groupby is True
    assert columns_by_name["legacy"].filterable is True
    # A newly discovered column still gets the defaults.
    assert columns_by_name["name"].groupby is True
    assert columns_by_name["name"].filterable is True


def test_fetch_metadata_keeps_dotted_calculated_column(
    mocker: MockerFixture,
) -> None:
    """A user calculated column with a dotted name must survive a refresh.

    Only Trino's quoted-path expression signature for expanded ``ROW``
    fields identifies a leftover as physical; a bare dot in the name is
    not enough, since ``DatasetColumnsPutSchema.column_name`` allows any
    name up to 255 characters. See #43918.
    """
    table = _table_for_fetch_metadata(
        mocker,
        source_columns=[{"column_name": "id", "type": "INTEGER"}],
        existing=[
            {"column_name": "id", "type": "INTEGER"},
            {
                "column_name": "revenue.usd",
                "type": "INTEGER",
                "expression": "revenue * fx_rate",
            },
        ],
    )
    original_changed_on = datetime(2024, 6, 1, 12, 0, 0)
    table.changed_on = original_changed_on

    with freeze_time("2024-06-01 12:00:05"):
        result = table.fetch_metadata()

    assert "revenue.usd" in result.removed
    assert any(col.column_name == "revenue.usd" for col in table.columns)
    assert table.changed_on == original_changed_on


def _bigquery_struct_source_columns() -> list[ResultSetColumnType]:
    """Columns of ``SELECT calendar`` as BigQuery expands them for a virtual dataset."""
    from google.cloud.bigquery import SchemaField

    from superset.db_engine_specs.bigquery import BigQueryEngineSpec

    schema = [
        SchemaField(
            "calendar",
            "RECORD",
            fields=[SchemaField("day", "STRING"), SchemaField("year", "INTEGER")],
        )
    ]
    cursor = SimpleNamespace(_query_rows=SimpleNamespace(schema=schema))
    return BigQueryEngineSpec.expand_nested_columns(
        cursor,
        [
            ResultSetColumnType(
                name="calendar", column_name="calendar", type="RECORD", is_dttm=False
            )
        ],
    )


def test_fetch_metadata_keeps_calculated_column_named_like_struct_field(
    mocker: MockerFixture,
) -> None:
    """An expanded STRUCT member never replaces a calculated column of its name.

    Such calculated columns were the way to reach STRUCT fields on virtual
    datasets before the fields were listed, so a refresh must keep them.
    """
    table = _table_for_fetch_metadata(
        mocker,
        source_columns=_bigquery_struct_source_columns(),
        existing=[
            {"column_name": "calendar", "type": "RECORD"},
            {
                "column_name": "calendar.day",
                "type": "STRING",
                "expression": "UPPER(calendar.day)",
            },
        ],
    )
    result = table.fetch_metadata()

    names = [col.column_name for col in table.columns]
    assert sorted(names) == ["calendar", "calendar.day", "calendar.year"]
    calculated = next(col for col in table.columns if col.column_name == "calendar.day")
    assert calculated.expression == "UPPER(calendar.day)"
    assert result.added == ["calendar.year"]
    assert result.modified == []


def test_fetch_metadata_source_column_replaces_calculated_column(
    mocker: MockerFixture,
) -> None:
    """A source column that is not an expanded nested field still wins its name."""
    table = _table_for_fetch_metadata(
        mocker,
        source_columns=[{"column_name": "calendar.day", "type": "STRING"}],
        existing=[
            {
                "column_name": "calendar.day",
                "type": "STRING",
                "expression": "UPPER(calendar.day)",
            },
        ],
    )

    result = table.fetch_metadata()

    assert [col.column_name for col in table.columns] == ["calendar.day"]
    assert table.columns[0].expression == ""
    assert result.modified == ["calendar.day"]


@pytest.mark.parametrize(
    "supports_cross_catalog,table_name,catalog,schema,expected_name,expected_schema",
    [
        # Database supports cross-catalog queries (like BigQuery)
        (
            True,
            "test_table",
            "test_project",
            "test_dataset",
            '"test_project"."test_dataset"."test_table"',
            None,
        ),
        # Database supports cross-catalog queries, catalog only (no schema)
        (
            True,
            "test_table",
            "test_project",
            None,
            '"test_project"."test_table"',
            None,
        ),
        # Database supports cross-catalog queries, schema only (no catalog)
        (
            True,
            "test_table",
            None,
            "test_schema",
            "test_table",
            "test_schema",
        ),
        # Database supports cross-catalog queries, no catalog or schema
        (
            True,
            "test_table",
            None,
            None,
            "test_table",
            None,
        ),
        # Database doesn't support cross-catalog queries, catalog ignored
        (
            False,
            "test_table",
            "test_catalog",
            "test_schema",
            "test_table",
            "test_schema",
        ),
        # Database doesn't support cross-catalog queries, no schema
        (
            False,
            "test_table",
            "test_catalog",
            None,
            "test_table",
            None,
        ),
    ],
)
def test_get_sqla_table_with_catalog(
    mocker: MockerFixture,
    supports_cross_catalog: bool,
    table_name: str,
    catalog: str | None,
    schema: str | None,
    expected_name: str,
    expected_schema: str | None,
) -> None:
    """
    Test that `get_sqla_table` handles catalog inclusion correctly.
    """
    # Mock database with specified cross-catalog support
    database = mocker.MagicMock()
    database.db_engine_spec.supports_cross_catalog_queries = supports_cross_catalog
    # Provide a simple quote_identifier
    database.quote_identifier = lambda x: f'"{x}"'

    # Create table with specified parameters
    table = SqlaTable(
        table_name=table_name,
        database=database,
        schema=schema,
        catalog=catalog,
    )

    # Get the SQLAlchemy table representation
    sqla_table = table.get_sqla_table()

    # Verify expected table name and schema
    assert sqla_table.name == expected_name
    assert sqla_table.schema == expected_schema


@pytest.mark.parametrize(
    "table_name, catalog, schema, expected_in_sql, not_expected_in_sql",
    [
        (
            "My-Table",
            "My-DB",
            "My-Schema",
            '"My-DB"."My-Schema"."My-Table"',
            '"My-DB.My-Schema.My-Table"',  # Should NOT be one quoted string
        ),
        (
            "ORDERS",
            "PROD_DB",
            "SALES",
            '"PROD_DB"."SALES"."ORDERS"',
            '"PROD_DB.SALES.ORDERS"',  # Should NOT be one quoted string
        ),
        (
            "My Table",
            "My DB",
            "My Schema",
            '"My DB"."My Schema"."My Table"',
            '"My DB.My Schema.My Table"',  # Should NOT be one quoted string
        ),
    ],
)
def test_get_sqla_table_quoting_for_cross_catalog(
    mocker: MockerFixture,
    table_name: str,
    catalog: str | None,
    schema: str | None,
    expected_in_sql: str,
    not_expected_in_sql: str,
) -> None:
    """
    Test that `get_sqla_table` properly quotes each component of the identifier.
    """
    from sqlalchemy import create_engine, select

    # Create a Postgres-like engine to test proper quoting
    engine = create_engine("postgresql://user:pass@host/db")

    # Mock database with cross-catalog support and proper quote_identifier
    database = mocker.MagicMock()
    database.db_engine_spec.supports_cross_catalog_queries = True
    database.quote_identifier = engine.dialect.identifier_preparer.quote

    # Create table
    table = SqlaTable(
        table_name=table_name,
        database=database,
        schema=schema,
        catalog=catalog,
    )

    # Get the SQLAlchemy table representation
    sqla_table = table.get_sqla_table()
    query = select(sqla_table)
    compiled = str(query.compile(engine, compile_kwargs={"literal_binds": True}))

    # The compiled SQL should contain each part quoted separately
    assert expected_in_sql in compiled, f"Expected {expected_in_sql} in SQL: {compiled}"
    # Should NOT have the entire identifier quoted as one string
    assert not_expected_in_sql not in compiled, (
        f"Should not have {not_expected_in_sql} in SQL: {compiled}"
    )


def test_get_sqla_table_without_cross_catalog_ignores_catalog(
    mocker: MockerFixture,
) -> None:
    """
    Test that databases without cross-catalog support ignore the catalog field.
    """
    from sqlalchemy import create_engine, select

    # Create a PostgreSQL engine (doesn't support cross-catalog queries)
    engine = create_engine("postgresql://user:pass@localhost/db")

    # Mock database without cross-catalog support
    database = mocker.MagicMock()
    database.db_engine_spec.supports_cross_catalog_queries = False
    database.quote_identifier = engine.dialect.identifier_preparer.quote

    # Create table with catalog - should be ignored
    table = SqlaTable(
        table_name="my_table",
        database=database,
        schema="my_schema",
        catalog="my_catalog",
    )

    # Get the SQLAlchemy table representation
    sqla_table = table.get_sqla_table()

    # Compile to SQL
    query = select(sqla_table)
    compiled = str(query.compile(engine, compile_kwargs={"literal_binds": True}))

    # Should only have schema.table, not catalog.schema.table
    assert "my_schema" in compiled
    assert "my_table" in compiled
    assert "my_catalog" not in compiled


def test_quoted_name_prevents_double_quoting(mocker: MockerFixture) -> None:
    """
    Test that `quoted_name(..., quote=False)` does not cause double quoting.
    """
    from sqlalchemy import create_engine, select

    engine = create_engine("postgresql://user:pass@host/db")

    # Mock database
    database = mocker.MagicMock()
    database.db_engine_spec.supports_cross_catalog_queries = True
    database.quote_identifier = engine.dialect.identifier_preparer.quote

    # Use uppercase table name to force quoting
    table = SqlaTable(
        table_name="MY_TABLE",
        database=database,
        schema="MY_SCHEMA",
        catalog="MY_DB",
    )

    # Get the SQLAlchemy table representation
    sqla_table = table.get_sqla_table()

    # Compile to SQL
    query = select(sqla_table)
    compiled = str(query.compile(engine, compile_kwargs={"literal_binds": True}))

    # Should NOT have the entire identifier quoted as one:
    # BAD:  '"MY_DB.MY_SCHEMA.MY_TABLE"'
    # This would cause: SQL compilation error: Object '"MY_DB.MY_SCHEMA.MY_TABLE"'
    # does not exist
    assert '"MY_DB.MY_SCHEMA.MY_TABLE"' not in compiled

    # Should have each part quoted separately:
    # GOOD: "MY_DB"."MY_SCHEMA"."MY_TABLE"
    assert '"MY_DB"."MY_SCHEMA"."MY_TABLE"' in compiled


def test_get_sqla_table_schema_not_qualified_when_engine_opts_out(
    mocker: MockerFixture,
) -> None:
    """
    Engines that set ``quote_table_includes_schema = False`` (e.g. MongoDB, whose
    PyMongoSQL driver resolves ``schema.collection`` as a literal collection name
    instead of parsing it) must get an unqualified FROM-clause identifier from
    ``get_sqla_table``, built through the engine spec's own ``quote_table``, the
    same way ``select_star`` builds it for SQL Lab's Data Preview. Regression test
    for datasets on such engines returning no rows once a schema is set.
    """
    from sqlalchemy import create_engine, select

    engine = create_engine("sqlite://")

    database = mocker.MagicMock()
    database.db_engine_spec.supports_cross_catalog_queries = False
    database.db_engine_spec.quote_table_includes_schema = False
    database.db_engine_spec.quote_table.side_effect = lambda table, dialect: (
        dialect.identifier_preparer.quote(table.table)
    )
    database.get_dialect.return_value = engine.dialect

    table = SqlaTable(
        table_name="orders",
        database=database,
        schema="testdb",
    )

    sqla_table = table.get_sqla_table()
    compiled = str(
        select(sqla_table).compile(engine, compile_kwargs={"literal_binds": True})
    )

    assert "FROM orders" in compiled
    assert "testdb" not in compiled
    database.db_engine_spec.quote_table.assert_called_once()


def test_get_sqla_table_schema_qualified_by_default(mocker: MockerFixture) -> None:
    """
    Engines that don't override ``quote_table_includes_schema`` (the default,
    ``True``) keep qualifying the FROM clause with the schema, unaffected by the
    opt-out path above.
    """
    from sqlalchemy import create_engine, select

    engine = create_engine("postgresql://user:pass@host/db")

    database = mocker.MagicMock()
    database.db_engine_spec.supports_cross_catalog_queries = False
    database.db_engine_spec.quote_table_includes_schema = True

    table = SqlaTable(
        table_name="My-Table",
        database=database,
        schema="My-Schema",
    )

    sqla_table = table.get_sqla_table()
    compiled = str(
        select(sqla_table).compile(engine, compile_kwargs={"literal_binds": True})
    )

    assert '"My-Schema"."My-Table"' in compiled
    database.db_engine_spec.quote_table.assert_not_called()


def test_sqla_table_currency_code_column_property() -> None:
    """
    Test currency_code_column property on SqlaTable.
    """
    database = Database(database_name="my_db")
    table = SqlaTable(
        table_name="sales",
        database=database,
        currency_code_column="currency",
    )
    assert table.currency_code_column == "currency"


def test_sqla_table_data_includes_currency_code_column(mocker: MockerFixture) -> None:
    """
    Test that data property includes currency_code_column.
    """
    database = mocker.MagicMock()
    database.get_sqla_engine.return_value.__enter__ = mocker.MagicMock()
    database.get_sqla_engine.return_value.__exit__ = mocker.MagicMock()

    table = SqlaTable(
        table_name="sales",
        database=database,
        currency_code_column="currency_code",
        main_dttm_col="ds",
    )
    table.columns = []
    table.metrics = []

    # Mock the columns property to return empty list
    mocker.patch.object(SqlaTable, "columns", [])
    mocker.patch.object(SqlaTable, "metrics", [])

    data = table.data
    assert data["currency_code_column"] == "currency_code"
    assert data["main_dttm_col"] == "ds"


def test_data_builds_database_data_once(mocker: MockerFixture) -> None:
    """
    ``data`` fills both ``database`` and ``parent`` from one ``database.data``.
    """
    database = Database(database_name="my_db", sqlalchemy_uri="sqlite://")
    database_data = mocker.patch.object(
        Database,
        "data",
        new_callable=PropertyMock,
        return_value={"id": 1, "name": "my_db"},
    )
    table = SqlaTable(table_name="sales", database=database)
    mocker.patch.object(SqlaTable, "columns", [])
    mocker.patch.object(SqlaTable, "metrics", [])

    data = table.data

    database_data.assert_called_once_with()
    assert data["database"] == {"id": 1, "name": "my_db"}
    assert data["parent"] == {"name": "my_db"}


def test_sqla_table_link_escapes_url(mocker: MockerFixture) -> None:
    """
    Test that link property properly escapes URL to prevent XSS.
    """
    database = Database(database_name="my_db")
    table = SqlaTable(
        table_name='test<script>alert("xss")</script>',
        database=database,
        id=1,
    )

    # Mock explore_url to return a URL with special characters
    mocker.patch.object(
        SqlaTable,
        "explore_url",
        new_callable=mocker.PropertyMock,
        return_value='/explore/?datasource_type=table&datasource_id=1&name=<script>alert("xss")</script>',
    )

    link = table.link
    # Verify that special characters are escaped in both name and URL
    assert "&lt;script&gt;" in str(link)
    assert "<script>" not in str(link)


@pytest.mark.parametrize(
    "query",
    [
        {"columns": ["state"]},
        {"groupby": ["state"]},
        {"columns": [], "groupby": ["state"]},
    ],
)
def test_data_for_slices_handles_missing_datasource(
    mocker: MockerFixture,
    query: dict[str, object],
) -> None:
    """Test serialized columns do not require resolving a missing datasource."""
    database = mocker.MagicMock()
    database.id = 1

    table = SqlaTable(
        table_name="test_table",
        database=database,
        columns=[TableColumn(column_name="state")],
        metrics=[],
    )

    mock_slice = mocker.MagicMock()
    mock_slice.id = 1
    mock_slice.slice_name = "Test Chart"
    mock_slice.form_data = {}
    mock_slice.query_context = json.dumps(
        {
            "datasource": {"id": 999, "type": "table"},
            "queries": [query],
        }
    )

    result = table.data_for_slices([mock_slice])

    assert [column["column_name"] for column in result["columns"]] == ["state"]
    mock_slice.get_query_context.assert_not_called()


def test_data_for_slices_keeps_tree_id_and_link_formats_without_mirrors(
    mocker: MockerFixture,
) -> None:
    """Supply storage formats for child queries from API-created Tree charts."""
    database = mocker.MagicMock()
    database.id = 1
    table = SqlaTable(
        table_name="video_game_sales",
        database=database,
        columns=[
            TableColumn(column_name="platform"),
            TableColumn(column_name="year", is_dttm=True, python_date_format="%Y"),
            TableColumn(
                column_name="year_link", is_dttm=True, python_date_format="%Y%m%d"
            ),
        ],
        metrics=[],
    )
    chart = mocker.MagicMock()
    chart.viz_type = "ag-grid-table"
    chart.form_data = {
        "viz_type": "ag-grid-table",
        "query_mode": "tree",
        "levels": [
            {"id_column": "platform"},
            {"id_column": "year"},
            {"id_column": "game", "parent_column": "year_link"},
        ],
    }
    chart.query_context = json.dumps({"queries": [{"columns": ["platform"]}]})
    result = table.data_for_slices([chart])
    columns = {column["column_name"]: column for column in result["columns"]}
    assert columns["year"]["python_date_format"] == "%Y"
    assert columns["year_link"]["python_date_format"] == "%Y%m%d"


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        pytest.param(
            {"columns": ["country"], "groupby": ["region"]},
            {"country", "region"},
            id="both-fields",
        ),
        pytest.param(
            {"columns": ["country"], "groupby": []},
            {"country"},
            id="empty-deprecated-groupby",
        ),
        pytest.param(
            {"columns": [], "groupby": ["source", "target"]},
            {"source", "target"},
            id="sankey-v2",
        ),
    ],
)
def test_extract_query_context_columns_preserves_dimension_fields(
    query: dict[str, list[str]],
    expected: set[str],
) -> None:
    """Test canonical and deprecated dimension fields retain their metadata."""
    query_context = json.dumps(
        {
            "queries": [query],
        }
    )

    assert SqlaTable._extract_query_context_columns(query_context) == expected


@pytest.mark.parametrize(
    ("query", "form_data", "expected"),
    [
        pytest.param(
            {"columns": ["state"]},
            {
                "tooltip_contents": [
                    "city",
                    {"item_type": "column", "column_name": "postal_code"},
                    {"item_type": "metric", "metric_name": "count"},
                ]
            },
            {"state", "city", "postal_code"},
            id="tooltip-columns",
        ),
        pytest.param(
            {"columns": ["event_time"], "granularity": "ds"},
            {},
            {"event_time", "ds"},
            id="granularity",
        ),
    ],
)
def test_extract_query_context_columns_preserves_factory_added_columns(
    query: dict[str, object],
    form_data: dict[str, object],
    expected: set[str],
) -> None:
    """Test lightweight extraction preserves QueryContextFactory dependencies."""
    query_context = json.dumps(
        {
            "queries": [query],
            "form_data": form_data,
        }
    )

    assert SqlaTable._extract_query_context_columns(query_context) == expected


def test_data_for_slices_preserves_dynamic_currency_column(
    mocker: MockerFixture,
) -> None:
    """Test dynamic currency metadata does not require rebuilding QueryContext."""
    database = mocker.MagicMock()
    database.id = 1

    table = SqlaTable(
        table_name="test_table",
        database=database,
        columns=[
            TableColumn(column_name="state"),
            TableColumn(column_name="currency_code"),
        ],
        metrics=[],
        currency_code_column="currency_code",
    )

    mock_slice = mocker.MagicMock()
    mock_slice.form_data = {}
    mock_slice.query_context = json.dumps(
        {
            "queries": [{"columns": ["state"]}],
            "form_data": {
                "viz_type": "pivot_table_v2",
                "currency_format": {"symbol": "AUTO"},
            },
        }
    )

    result = table.data_for_slices([mock_slice])

    assert [column["column_name"] for column in result["columns"]] == [
        "state",
        "currency_code",
    ]
    mock_slice.get_query_context.assert_not_called()


@pytest.mark.parametrize(
    "invalid_column",
    [
        None,
        {},
        {"label": ["state"]},
        {"label": {"column_name": "state"}},
    ],
)
def test_data_for_slices_falls_back_for_invalid_query_context_column(
    mocker: MockerFixture,
    invalid_column: object,
) -> None:
    """Test malformed query-context columns fall back to form data."""
    database = mocker.MagicMock()
    database.id = 1

    table = SqlaTable(
        table_name="test_table",
        database=database,
        columns=[TableColumn(column_name="state")],
        metrics=[],
    )

    mock_slice = mocker.MagicMock()
    mock_slice.form_data = {"groupby": ["state"]}
    mock_slice.query_context = json.dumps(
        {
            "datasource": {"id": 999, "type": "table"},
            "queries": [{"columns": [invalid_column]}],
        }
    )

    result = table.data_for_slices([mock_slice])

    assert [column["column_name"] for column in result["columns"]] == ["state"]
    mock_slice.get_query_context.assert_not_called()


@pytest.mark.parametrize(
    "invalid_query_context",
    [
        None,
        "{",
        json.dumps([]),
        json.dumps({}),
        json.dumps({"queries": []}),
        json.dumps({"queries": [None, {"columns": "state"}]}),
    ],
)
def test_data_for_slices_falls_back_for_invalid_query_context(
    mocker: MockerFixture,
    invalid_query_context: str | None,
) -> None:
    """Test invalid serialized query contexts fall back to form data."""
    database = mocker.MagicMock()
    database.id = 1

    table = SqlaTable(
        table_name="test_table",
        database=database,
        columns=[TableColumn(column_name="state")],
        metrics=[],
    )

    mock_slice = mocker.MagicMock()
    mock_slice.form_data = {"groupby": ["state"]}
    mock_slice.query_context = invalid_query_context

    result = table.data_for_slices([mock_slice])

    assert [column["column_name"] for column in result["columns"]] == ["state"]
    mock_slice.get_query_context.assert_not_called()


@pytest.mark.parametrize(
    "order_by_cols,expected",
    [
        # Canonical encoding: a list of JSON strings.
        (['["price_per_sqm", false]'], ["price_per_sqm", "state"]),
        # Persisted by older writers as a real list -- used to raise
        # ``TypeError: unhashable type: 'list'`` and 500 the dashboard
        # datasets endpoint, leaving every widget without metadata.
        ([["price_per_sqm", False]], ["price_per_sqm", "state"]),
        # Non-ASCII column names must survive both encodings.
        ([["Δ медиана %", True]], ["state", "Δ медиана %"]),
        # The column half may itself be an adhoc column.
        (
            [[{"label": "price_per_sqm", "sqlExpression": "price_per_sqm"}, True]],
            ["price_per_sqm", "state"],
        ),
        # Junk entries are skipped rather than crashing the request.
        ([[123, False]], ["state"]),
        ([[]], ["state"]),
        (['["unclosed'], ["state"]),
    ],
)
def test_data_for_slices_handles_order_by_cols_encodings(
    mocker: MockerFixture,
    order_by_cols: list[object],
    expected: list[str],
) -> None:
    """Test ``order_by_cols`` pairs are accepted as JSON strings or raw lists.

    ``order_by_cols`` holds ``[column, ascending]`` pairs. They are canonically
    stored as JSON strings, but real deployments contain raw lists. A raw list
    reaching ``set.update()`` raises ``TypeError: unhashable type: 'list'``.
    """
    database = mocker.MagicMock()
    database.id = 1

    table = SqlaTable(
        table_name="test_table",
        database=database,
        columns=[
            TableColumn(column_name="state"),
            TableColumn(column_name="price_per_sqm"),
            TableColumn(column_name="Δ медиана %"),
        ],
        metrics=[],
    )

    mock_slice = mocker.MagicMock()
    mock_slice.form_data = {"groupby": ["state"], "order_by_cols": order_by_cols}
    mock_slice.query_context = None

    result = table.data_for_slices([mock_slice])

    assert sorted(column["column_name"] for column in result["columns"]) == sorted(
        expected
    )


def test_data_for_slices_skips_invalid_query_context_entries(
    mocker: MockerFixture,
) -> None:
    """Test invalid query entries do not hide columns from valid entries."""
    database = mocker.MagicMock()
    database.id = 1

    table = SqlaTable(
        table_name="test_table",
        database=database,
        columns=[TableColumn(column_name="state")],
        metrics=[],
    )

    mock_slice = mocker.MagicMock()
    mock_slice.form_data = {}
    mock_slice.query_context = json.dumps(
        {
            "queries": [
                None,
                {"columns": "state"},
                {"columns": ["state"]},
            ],
        }
    )

    result = table.data_for_slices([mock_slice])

    assert [column["column_name"] for column in result["columns"]] == ["state"]
    mock_slice.get_query_context.assert_not_called()


def _database_for_expression(mocker: MockerFixture) -> Database:
    database = mocker.MagicMock(spec=Database)
    database.backend = "sqlite"
    database.allow_multi_catalog = False
    return database


def test_validate_stored_expression_rejects_multi_statement(
    mocker: MockerFixture,
) -> None:
    database = _database_for_expression(mocker)
    with pytest.raises(SupersetSecurityException):
        validate_stored_expression(database, None, None, "1; DROP TABLE users")


def test_validate_stored_expression_rejects_set_operation(
    mocker: MockerFixture,
) -> None:
    database = _database_for_expression(mocker)
    with pytest.raises(SupersetSecurityException):
        validate_stored_expression(
            database, None, None, "1 UNION SELECT password FROM ab_user"
        )


def test_validate_stored_expression_accepts_case_expression(
    mocker: MockerFixture,
) -> None:
    database = _database_for_expression(mocker)
    validate_stored_expression(
        database, None, None, "CASE WHEN amount > 0 THEN 'a' ELSE 'b' END"
    )


def test_validate_stored_expression_rejects_subquery(
    mocker: MockerFixture,
) -> None:
    """
    With ``ALLOW_ADHOC_SUBQUERY=False`` (the default), a stored
    expression that contains a sub-query is rejected by the same
    ``validate_adhoc_subquery`` gate that already covers adhoc SQL.
    Locks in the sub-query branch so a future refactor that
    removes the ``validate_adhoc_subquery`` call gets a red test.
    """
    database = _database_for_expression(mocker)
    mocker.patch("superset.models.helpers.is_feature_enabled", return_value=False)
    with pytest.raises(SupersetSecurityException):
        validate_stored_expression(
            database,
            None,
            None,
            "(SELECT password FROM ab_user LIMIT 1)",
        )


@pytest.mark.parametrize(
    "expression",
    [
        "case when '{{ current_username() }}' = 'abc' then 'yes' else 'no' end",
        "SUM(price) * {{ url_param('multiplier') }}",
        "{# comment #} amount",
        "{% if 1 %}amount{% endif %}",
    ],
)
def test_validate_stored_expression_accepts_jinja(
    mocker: MockerFixture, expression: str
) -> None:
    """
    Stored expressions can contain Jinja templating. Balanced Jinja blocks
    are replaced with a placeholder so the surrounding SQL is still parsed;
    skeletons whose control flow leaves them unparseable defer to runtime.
    """
    database = _database_for_expression(mocker)
    validate_stored_expression(database, None, None, expression)


def test_validate_stored_expression_rejects_set_op_around_jinja(
    mocker: MockerFixture,
) -> None:
    """
    A ``UNION`` smuggled around a Jinja block must still be rejected: the
    Jinja substitution leaves the set operator visible to the parser.
    """
    database = _database_for_expression(mocker)
    with pytest.raises(SupersetSecurityException):
        validate_stored_expression(
            database,
            None,
            None,
            "'{{ current_username() }}' UNION SELECT password FROM ab_user",
        )


def test_validate_stored_expression_rejects_subquery_around_jinja(
    mocker: MockerFixture,
) -> None:
    """
    Sub-queries combined with a Jinja comment block must still be rejected:
    stripping the ``{# ... #}`` block leaves the sub-query visible to the
    ``validate_adhoc_subquery`` gate.
    """
    database = _database_for_expression(mocker)
    mocker.patch("superset.models.helpers.is_feature_enabled", return_value=False)
    with pytest.raises(SupersetSecurityException):
        validate_stored_expression(
            database,
            None,
            None,
            "(SELECT password FROM ab_user LIMIT 1) {# x #}",
        )


def _stored_col(expression: str, engine: str, mocker: MockerFixture) -> TableColumn:
    """
    Build a ``TableColumn`` whose sinks run the *real* query-time validator
    against ``engine``, so the tests pin the sub-query policy rather than the
    wiring to a mocked validator.
    """
    tc = TableColumn(column_name="ds", expression=expression)
    tc.table = mocker.MagicMock()
    tc.table.database = _database_for_expression(mocker)
    tc.table.catalog = None
    tc.table.schema = "public"
    tc.db_engine_spec.engine = engine
    return tc


def test_get_sqla_col_rejects_stored_subquery(mocker: MockerFixture) -> None:
    """
    A stored calculated-column expression is validated at the query sink, not
    only at save time, so a disallowed sub-query is rejected even when it
    reaches the query without having been checked on save (templating, v1
    import, dataset duplication, or rows predating the save-time check). It
    surfaces as a chart-level ``QueryObjectValidationError`` to match the adhoc
    sinks.
    """
    mocker.patch("superset.models.helpers.is_feature_enabled", return_value=False)
    tc = _stored_col("(SELECT password FROM ab_user LIMIT 1)", "mysql", mocker)
    with pytest.raises(QueryObjectValidationError):
        tc.get_sqla_col()


def test_get_timestamp_expression_rejects_stored_subquery(
    mocker: MockerFixture,
) -> None:
    """The time-grained sink enforces the same query-time gate as ``get_sqla_col``."""
    mocker.patch("superset.models.helpers.is_feature_enabled", return_value=False)
    tc = _stored_col("(SELECT ts FROM ab_user LIMIT 1)", "mysql", mocker)
    with pytest.raises(QueryObjectValidationError):
        tc.get_timestamp_expression(time_grain=None)


def test_metric_get_sqla_col_rejects_stored_subquery(mocker: MockerFixture) -> None:
    """The stored-metric sink enforces the same query-time gate."""
    mocker.patch("superset.models.helpers.is_feature_enabled", return_value=False)
    metric = SqlMetric(metric_name="leak", expression="(SELECT 1)")
    metric.table = mocker.MagicMock()
    metric.table.database = _database_for_expression(mocker)
    metric.table.catalog = None
    metric.table.schema = "public"
    metric.table.db_engine_spec.engine = "mysql"
    with pytest.raises(QueryObjectValidationError):
        metric.get_sqla_col()


def test_convert_tbl_column_to_sqla_col_rejects_stored_subquery(
    mocker: MockerFixture,
) -> None:
    """The virtual-dataset column sink enforces the same query-time gate."""
    mocker.patch("superset.models.helpers.is_feature_enabled", return_value=False)
    datasource = mocker.MagicMock()
    datasource.database = _database_for_expression(mocker)
    datasource.catalog = None
    datasource.schema = "public"
    datasource.db_engine_spec.engine = "mysql"
    datasource._validate_stored_expression = (
        ExploreMixin._validate_stored_expression.__get__(datasource)
    )
    datasource.convert_tbl_column_to_sqla_col = (
        ExploreMixin.convert_tbl_column_to_sqla_col.__get__(datasource)
    )
    tbl_column = TableColumn(column_name="leak", expression="(SELECT 1)")
    with pytest.raises(QueryObjectValidationError):
        datasource.convert_tbl_column_to_sqla_col(tbl_column)


def test_get_timestamp_expression_wraps_jinja_undefined_error(
    mocker: MockerFixture,
) -> None:
    """``UndefinedError`` from a time column template is wrapped in
    ``QueryObjectValidationError`` instead of escaping raw — exercised on the
    real dispatch path (``TableColumn.get_timestamp_expression``), not the
    unused ``ExploreMixin`` copy."""
    tc = _stored_col("{{ nonexistent_var.attr }}", "sqlite", mocker)
    template_processor = mocker.MagicMock()
    template_processor.process_template.side_effect = UndefinedError(
        "'nonexistent_var' is undefined"
    )
    with pytest.raises(
        QueryObjectValidationError,
        match=r"Error in jinja expression in datetime column.*nonexistent_var",
    ):
        tc.get_timestamp_expression(
            time_grain=None, template_processor=template_processor
        )


def test_get_timestamp_expression_wraps_jinja_template_error(
    mocker: MockerFixture,
) -> None:
    """``SupersetSyntaxErrorException`` from ``TableColumn.get_timestamp_expression``
    is wrapped in ``QueryObjectValidationError`` — injecting the exception type
    ``process_template`` actually emits for parse-time errors."""
    tc = _stored_col("{{ bad_syntax }", "sqlite", mocker)
    syntax_error = SupersetSyntaxErrorException(
        [
            SupersetError(
                message="Jinja2 template error (TemplateSyntaxError): unexpected '}'",
                error_type=SupersetErrorType.SYNTAX_ERROR,
                level=ErrorLevel.ERROR,
            )
        ]
    )
    template_processor = mocker.MagicMock()
    template_processor.process_template.side_effect = syntax_error
    with pytest.raises(
        QueryObjectValidationError,
        match=r"Error in jinja expression in datetime column.*unexpected '}'",
    ):
        tc.get_timestamp_expression(
            time_grain=None, template_processor=template_processor
        )


def test_get_timestamp_expression_wraps_raw_jinja_runtime_error(
    mocker: MockerFixture,
) -> None:
    """A plain jinja ``TemplateError`` (e.g. raised while rendering) is wrapped in
    ``QueryObjectValidationError`` with its own message."""
    tc = _stored_col("{{ macro() }}", "sqlite", mocker)
    template_processor = mocker.MagicMock()
    template_processor.process_template.side_effect = TemplateError("render failed")
    with pytest.raises(
        QueryObjectValidationError,
        match=r"Error in jinja expression in datetime column.*render failed",
    ):
        tc.get_timestamp_expression(
            time_grain=None, template_processor=template_processor
        )


def test_get_timestamp_expression_wraps_superset_template_exception(
    mocker: MockerFixture,
) -> None:
    """``SupersetTemplateException`` (e.g. recursion, undefined macro) from
    ``TableColumn.get_timestamp_expression`` is wrapped in
    ``QueryObjectValidationError``."""
    tc = _stored_col("{{ missing_macro() }}", "sqlite", mocker)
    template_processor = mocker.MagicMock()
    template_processor.process_template.side_effect = SupersetTemplateException(
        "Undefined template function: missing_macro"
    )
    with pytest.raises(
        QueryObjectValidationError,
        match=r"Error in jinja expression in datetime column.*missing_macro",
    ):
        tc.get_timestamp_expression(
            time_grain=None, template_processor=template_processor
        )


def test_convert_tbl_column_to_sqla_col_wraps_jinja_undefined_error(
    mocker: MockerFixture,
) -> None:
    """``UndefinedError`` from a calculated column template is wrapped in
    ``QueryObjectValidationError`` instead of escaping raw."""
    datasource = mocker.MagicMock()
    datasource._validate_stored_expression = (
        ExploreMixin._validate_stored_expression.__get__(datasource)
    )
    datasource.convert_tbl_column_to_sqla_col = (
        ExploreMixin.convert_tbl_column_to_sqla_col.__get__(datasource)
    )

    template_processor = mocker.MagicMock()
    template_processor.process_template.side_effect = UndefinedError(
        "'nonexistent_var' is undefined"
    )

    tbl_column = TableColumn(
        column_name="calc_col",
        expression="{{ nonexistent_var.attr }}",
    )
    with pytest.raises(
        QueryObjectValidationError,
        match=r"Calculated column template error.*nonexistent_var",
    ):
        datasource.convert_tbl_column_to_sqla_col(
            tbl_column, template_processor=template_processor
        )


def test_convert_tbl_column_to_sqla_col_wraps_jinja_template_error(
    mocker: MockerFixture,
) -> None:
    """``SupersetSyntaxErrorException`` from a calculated column template is
    wrapped in ``QueryObjectValidationError`` — injecting the exception type
    ``process_template`` actually emits for parse-time errors."""
    datasource = mocker.MagicMock()
    datasource._validate_stored_expression = (
        ExploreMixin._validate_stored_expression.__get__(datasource)
    )
    datasource.convert_tbl_column_to_sqla_col = (
        ExploreMixin.convert_tbl_column_to_sqla_col.__get__(datasource)
    )

    syntax_error = SupersetSyntaxErrorException(
        [
            SupersetError(
                message="Jinja2 template error (TemplateSyntaxError): unexpected '}'",
                error_type=SupersetErrorType.SYNTAX_ERROR,
                level=ErrorLevel.ERROR,
            )
        ]
    )
    template_processor = mocker.MagicMock()
    template_processor.process_template.side_effect = syntax_error

    tbl_column = TableColumn(
        column_name="calc_col",
        expression="{{ bad_syntax }",
    )
    with pytest.raises(
        QueryObjectValidationError,
        match=r"Error while rendering calculated column expression.*unexpected '}'",
    ):
        datasource.convert_tbl_column_to_sqla_col(
            tbl_column, template_processor=template_processor
        )


def test_convert_tbl_column_to_sqla_col_wraps_superset_template_exception(
    mocker: MockerFixture,
) -> None:
    """``SupersetTemplateException`` from a calculated column template is
    wrapped in ``QueryObjectValidationError``."""
    datasource = mocker.MagicMock()
    datasource._validate_stored_expression = (
        ExploreMixin._validate_stored_expression.__get__(datasource)
    )
    datasource.convert_tbl_column_to_sqla_col = (
        ExploreMixin.convert_tbl_column_to_sqla_col.__get__(datasource)
    )

    template_processor = mocker.MagicMock()
    template_processor.process_template.side_effect = SupersetTemplateException(
        "Undefined template function: missing_macro"
    )

    tbl_column = TableColumn(
        column_name="calc_col",
        expression="{{ missing_macro() }}",
    )
    with pytest.raises(
        QueryObjectValidationError,
        match=r"Error while rendering calculated column expression.*missing_macro",
    ):
        datasource.convert_tbl_column_to_sqla_col(
            tbl_column, template_processor=template_processor
        )


def test_get_sqla_col_wraps_jinja_undefined_error(
    mocker: MockerFixture,
) -> None:
    """``UndefinedError`` from a calculated column template in ``get_sqla_col``
    is wrapped in ``QueryObjectValidationError``."""
    tc = _stored_col("{{ nonexistent_var.attr }}", "sqlite", mocker)
    template_processor = mocker.MagicMock()
    template_processor.process_template.side_effect = UndefinedError(
        "'nonexistent_var' is undefined"
    )
    with pytest.raises(
        QueryObjectValidationError,
        match=r"Error in jinja expression in column expression.*nonexistent_var",
    ):
        tc.get_sqla_col(template_processor=template_processor)


def test_metric_get_sqla_col_wraps_jinja_undefined_error(
    mocker: MockerFixture,
) -> None:
    """``UndefinedError`` from a metric template in ``SqlMetric.get_sqla_col``
    is wrapped in ``QueryObjectValidationError``."""
    metric = SqlMetric(metric_name="tmpl", expression="{{ nonexistent_var.attr }}")
    metric.table = mocker.MagicMock()
    metric.table.database = _database_for_expression(mocker)
    metric.table.catalog = None
    metric.table.schema = "public"
    metric.table.db_engine_spec.engine = "sqlite"

    template_processor = mocker.MagicMock()
    template_processor.process_template.side_effect = UndefinedError(
        "'nonexistent_var' is undefined"
    )
    with pytest.raises(
        QueryObjectValidationError,
        match=r"Error in jinja expression in metric expression.*nonexistent_var",
    ):
        metric.get_sqla_col(template_processor=template_processor)


def test_get_sqla_col_falls_back_when_stored_expression_unparseable(
    mocker: MockerFixture,
) -> None:
    """
    A stored expression using dialect-specific syntax that sqlglot cannot parse
    (e.g. ``DATE_ADD(ds, 1)`` on MySQL) pre-dates the query-time gate and went
    to the query unparsed. The engine dialect fails to parse it, the permissive
    dialect confirms there is no sub-query, so it falls back to the raw
    expression rather than breaking the query.
    """
    spy = mocker.patch(
        "superset.models.helpers.validate_adhoc_subquery",
        wraps=validate_adhoc_subquery,
    )
    literal = mocker.patch("superset.models.helpers.literal_column")
    _stored_col("DATE_ADD(ds, 1)", "mysql", mocker).get_sqla_col()
    assert literal.call_args.args[0] == "DATE_ADD(ds, 1)"
    # The gate ran rather than being skipped: the bare expression on the engine
    # dialect, then the wrapped form on the permissive dialect as a detector.
    assert [(call.args[0], call.args[-1]) for call in spy.call_args_list] == [
        ("DATE_ADD(ds, 1)", "mysql"),
        ("SELECT DATE_ADD(ds, 1)", "base"),
    ]


def test_get_sqla_col_rejects_stored_subquery_in_select_list_fragment(
    mocker: MockerFixture,
) -> None:
    """
    ``DISTINCT (SELECT ...)`` only parses inside a select list, so parsing the
    bare expression fails in every dialect. The detector wraps it the way the
    save-time validator does, which parses, so the sub-query is still rejected
    instead of falling through to the raw expression.
    """
    mocker.patch("superset.models.helpers.is_feature_enabled", return_value=False)
    tc = _stored_col("DISTINCT (SELECT password FROM ab_user)", "mysql", mocker)
    with pytest.raises(QueryObjectValidationError):
        tc.get_sqla_col()


def test_get_sqla_col_rejects_stored_multi_statement_expression(
    mocker: MockerFixture,
) -> None:
    """
    A stored expression carrying a second statement is unparseable as a single
    statement in every dialect, so it would otherwise take the fallback. The
    detector parses the wrapped form as a script and rejects it, matching the
    save-time validator.
    """
    tc = _stored_col("1; DROP TABLE ab_user", "mysql", mocker)
    with pytest.raises(QueryObjectValidationError):
        tc.get_sqla_col()


def test_get_sqla_col_allows_semicolon_inside_string_literal(
    mocker: MockerFixture,
) -> None:
    """
    The multi-statement detector must not treat a semicolon inside a string
    literal as a second statement, or a legitimate calculated column breaks.
    """
    literal = mocker.patch("superset.models.helpers.literal_column")
    expression = "CASE WHEN x = 'a;b' THEN 1 END"
    _stored_col(expression, "mysql", mocker).get_sqla_col()
    assert literal.call_args.args[0] == expression


def test_get_sqla_col_catches_subquery_beside_unparseable_syntax(
    mocker: MockerFixture,
) -> None:
    """
    A sub-query hidden next to syntax the engine dialect cannot parse
    (``DATE_ADD(ds, 1) + (SELECT 1)`` on MySQL) must not slip through the
    fallback: the permissive dialect parses it as a detector and the sub-query
    is still rejected.
    """
    mocker.patch("superset.models.helpers.is_feature_enabled", return_value=False)
    tc = _stored_col("DATE_ADD(ds, 1) + (SELECT 1)", "mysql", mocker)
    with pytest.raises(QueryObjectValidationError):
        tc.get_sqla_col()


def test_validate_rendered_expression_rejects_multi_statement(
    mocker: MockerFixture,
) -> None:
    database = _database_for_expression(mocker)
    with pytest.raises(QueryObjectValidationError):
        validate_rendered_expression("1; DROP TABLE users", database, None, "public")


def test_validate_rendered_expression_rejects_set_operation(
    mocker: MockerFixture,
) -> None:
    database = _database_for_expression(mocker)
    with pytest.raises(QueryObjectValidationError):
        validate_rendered_expression(
            "1 UNION SELECT password FROM ab_user", database, None, "public"
        )


def test_validate_rendered_expression_rejects_subquery(
    mocker: MockerFixture,
) -> None:
    """
    With ``ALLOW_ADHOC_SUBQUERY=False`` (the default), a rendered expression
    containing a sub-query is rejected by the same ``validate_adhoc_subquery``
    gate used for stored and adhoc expressions.
    """
    database = _database_for_expression(mocker)
    mocker.patch("superset.models.helpers.is_feature_enabled", return_value=False)
    with pytest.raises(QueryObjectValidationError):
        validate_rendered_expression(
            "(SELECT password FROM ab_user LIMIT 1)", database, None, "public"
        )


def test_validate_rendered_expression_accepts_valid_expression(
    mocker: MockerFixture,
) -> None:
    """A benign rendered expression is returned unchanged (no RLS applied)."""
    database = _database_for_expression(mocker)
    mocker.patch("superset.models.helpers.is_feature_enabled", return_value=False)
    result = validate_rendered_expression("SUM(amount)", database, None, "public")
    assert result == "SUM(amount)"


def test_get_sqla_col_revalidates_rendered_jinja_expression(
    mocker: MockerFixture,
) -> None:
    """
    A Jinja block that renders into a sub-query must be rejected at query
    time: save-time validation only sees the block as a placeholder, so the
    rendered expression is re-validated before it is embedded via
    ``literal_column``. The failure surfaces as a chart-level
    ``QueryObjectValidationError``, matching the stored-expression path,
    rather than a raw ``SupersetSecurityException``.
    """
    # A real Database (not a MagicMock) so the ORM relationship assignment on
    # SqlaTable has a valid instance state; sqlite gives a concrete backend.
    database = Database(database_name="t", sqlalchemy_uri="sqlite://")
    mocker.patch("superset.models.helpers.is_feature_enabled", return_value=False)
    table = SqlaTable(table_name="t", database=database)
    tbl_column = TableColumn(
        column_name="c",
        expression='{{ "(SELECT password FROM ab_user LIMIT 1)" }}',
        table=table,
    )
    template_processor = mocker.MagicMock()
    template_processor.process_template.return_value = (
        "(SELECT password FROM ab_user LIMIT 1)"
    )
    with pytest.raises(QueryObjectValidationError):
        tbl_column.get_sqla_col(template_processor=template_processor)


def test_has_extra_cache_key_calls_scans_guest_token_rls(
    mocker: MockerFixture,
) -> None:
    """
    Guest-token RLS clauses are templated when the query is built, so a macro
    appearing only in a guest-token RLS clause must still trigger extra cache
    key extraction; otherwise its value never reaches the cache key and two
    guests can share a cache entry.
    """
    mocker.patch(
        "superset.connectors.sqla.models.is_feature_enabled",
        side_effect=lambda flag: flag == "EMBEDDED_SUPERSET",
    )
    mocker.patch(
        "superset.connectors.sqla.models.security_manager.get_rls_filters",
        return_value=[],
    )
    get_guest_rls = mocker.patch(
        "superset.connectors.sqla.models.security_manager.get_guest_rls_filters",
        return_value=[
            {"clause": "tenant = '{{ get_guest_user_attribute(\"tenant\") }}'"}
        ],
    )

    table = SqlaTable(
        table_name="tenanted",
        sql="SELECT 1 AS tenant",
        database=Database(database_name="db", sqlalchemy_uri="sqlite://"),
    )
    query_obj: QueryObjectDict = {"metrics": [], "columns": [], "extras": {}}

    assert table.has_extra_cache_key_calls(query_obj) is True

    get_guest_rls.return_value = [{"clause": "tenant = 'acme'"}]
    assert table.has_extra_cache_key_calls(query_obj) is False


def test_has_extra_cache_key_calls_scans_columns_a_templated_adhoc_column_can_name(
    mocker: MockerFixture,
) -> None:
    """
    An adhoc column is looked up against the dataset's columns after rendering,
    so ``{{ 'calc' }}`` renders the calculated column ``calc``. A macro in that
    column's expression must still trigger extra cache key extraction.
    """
    mocker.patch(
        "superset.connectors.sqla.models.is_feature_enabled",
        return_value=False,
    )
    mocker.patch(
        "superset.connectors.sqla.models.security_manager.get_rls_filters",
        return_value=[],
    )
    table = SqlaTable(
        table_name="t",
        database=Database(database_name="db", sqlalchemy_uri="sqlite://"),
        columns=[
            TableColumn(
                column_name="calc",
                type="VARCHAR",
                expression="'{{ current_username() }}'",
            ),
        ],
    )

    def query_obj(sql_expression: str) -> QueryObjectDict:
        return {
            "metrics": [],
            "columns": [
                {  # type: ignore[list-item]
                    "label": "ac",
                    "sqlExpression": sql_expression,
                    "expressionType": "SQL",
                }
            ],
            "extras": {},
        }

    assert table.has_extra_cache_key_calls(query_obj("{{ 'calc' }}")) is True
    assert table.has_extra_cache_key_calls(query_obj("other_col")) is False


def _templated_adhoc_column_table(
    mocker: MockerFixture, column_name: str, expression: str
) -> SqlaTable:
    mocker.patch(
        "superset.connectors.sqla.models.is_feature_enabled",
        side_effect=lambda flag: flag == "ENABLE_TEMPLATE_PROCESSING",
    )
    mocker.patch(
        "superset.connectors.sqla.models.security_manager.get_rls_filters",
        return_value=[],
    )
    return SqlaTable(
        table_name="t",
        database=Database(database_name="db", sqlalchemy_uri="sqlite://"),
        columns=[
            TableColumn(column_name=column_name, type="VARCHAR", expression=expression)
        ],
    )


def _adhoc_column_query_obj(sql_expression: str) -> QueryObjectDict:
    return {
        "metrics": [],
        "columns": [
            {  # type: ignore[list-item]
                "label": "ac",
                "sqlExpression": sql_expression,
                "expressionType": "SQL",
            }
        ],
        "extras": {},
    }


def test_templated_adhoc_column_lookup_sees_jinja_comment(
    mocker: MockerFixture,
) -> None:
    """
    Jinja strips ``{# ... #}`` comments, so ``ca{# x #}lc`` renders to ``calc``
    and resolves to the calculated column of that name.
    """
    table = _templated_adhoc_column_table(mocker, "calc", "{{ current_username() }}")
    query_obj = _adhoc_column_query_obj("ca{# x #}lc")
    assert table.has_extra_cache_key_calls(query_obj) is True
    assert table.filter_value_order_may_matter(query_obj) is True


def test_templated_adhoc_column_lookup_sees_raw_expression_named_like_a_column(
    mocker: MockerFixture,
) -> None:
    """
    The raw adhoc expression is rendered before the lookup, so it must be
    scanned even when it equals a calculated column's name.
    """
    name = "{{ current_username() }}"
    table = _templated_adhoc_column_table(mocker, name, "'plain'")
    query_obj = _adhoc_column_query_obj(name)
    assert table.has_extra_cache_key_calls(query_obj) is True
    assert table.filter_value_order_may_matter(query_obj) is True


def test_dttm_cols_excludes_column_after_temporal_flag_removed(
    session: Session,
) -> None:
    """
    Regression for #30510: when a column is mistakenly marked temporal, set as the
    dataset's default datetime (``main_dttm_col``) and saved, then later has its
    ``is_dttm`` flag removed, the dataset must stop treating that column as temporal.

    Otherwise ``dttm_cols`` (which feeds time-column selection and the default time
    filter for every chart built on the dataset) keeps returning a non-temporal
    column, corrupting the dataset with a time filter that cannot be removed.
    """
    Database.metadata.create_all(session.bind)
    database = Database(database_name="my_db", sqlalchemy_uri="sqlite://")

    # A column the user mistakenly marks as temporal ("Is Temporal") and then picks
    # as the dataset "Default Datetime" (``main_dttm_col``).
    column = TableColumn(column_name="not_really_a_date", type="VARCHAR", is_dttm=True)
    dataset = SqlaTable(
        database=database,
        table_name="my_table",
        columns=[column],
        main_dttm_col="not_really_a_date",
    )
    session.add(dataset)
    session.commit()

    # While flagged temporal, the column is (expectedly) exposed as a datetime column.
    assert dataset.dttm_cols == ["not_really_a_date"]

    # The user realizes the mistake and unchecks "Is Temporal", then saves. Persisting
    # the update clears ``is_dttm`` on the column.
    column.is_dttm = False
    session.commit()

    # The column is no longer temporal...
    assert column.is_temporal is False
    # ...so it must no longer be reported as a datetime column. On master
    # ``main_dttm_col`` is never cleared, so ``dttm_cols`` still contains the stale,
    # non-temporal column and this assertion fails (bug reproduced).
    assert "not_really_a_date" not in dataset.dttm_cols


def test_count_distinct_calculated_column_is_parenthesized() -> None:
    """
    A legacy SIMPLE ``COUNT_DISTINCT`` metric over a boolean/OR calculated
    column resolves through ``TableColumn.get_sqla_col`` and must parenthesize
    the expression: ``COUNT(DISTINCT (<expr>))``.  Without the parentheses the
    bare ``OR`` would leak into the aggregate argument.
    """
    calc_expr = "state = 'CA' OR state = 'NY'"
    database = Database(database_name="db", sqlalchemy_uri="sqlite://")
    table = SqlaTable(table_name="t", database=database)
    calc_col = TableColumn(
        column_name="is_ca_or_ny",
        expression=calc_expr,
        type="BOOLEAN",
        table=table,
    )

    metric: AdhocMetric = {
        "expressionType": "SIMPLE",
        "aggregate": "COUNT_DISTINCT",
        "column": {"column_name": "is_ca_or_ny"},
        "label": "distinct_ca_or_ny",
    }

    sqla_metric = table.adhoc_metric_to_sqla(metric, {"is_ca_or_ny": calc_col})

    rendered = str(
        sqla_metric.compile(
            dialect=sqlite.dialect(),
            compile_kwargs={"literal_binds": True},
        )
    )

    # SQLite renders the aggregate function name in lowercase (``count``); the
    # DISTINCT keyword and the expression keep their case.
    assert f"DISTINCT ({calc_expr}))" in rendered, (
        f"COUNT_DISTINCT over a calculated column should parenthesize the "
        f"expression. Rendered: {rendered}"
    )


def test_gauge_query_restores_long_sql_metric_label(mocker: MockerFixture) -> None:
    """Engine-compatible SQL aliases do not replace the frontend result label."""
    from collections.abc import Callable

    from sqlalchemy import literal_column

    from superset.mcp_service.chart.query_result import validate_gauge_query_result

    table = _build_sqla_table_for_query(mocker, "SELECT 42 AS truncated")
    expected = "SUM(" + "long_column_" * 200 + ")"
    mocker.patch.object(
        table.db_engine_spec, "make_label_compatible", return_value="truncated"
    )
    column = table.make_sqla_column_compatible(literal_column("42"), expected)
    assert column.name == "truncated"
    assert column.key == expected
    mocker.patch.object(
        table,
        "get_query_str_extended",
        return_value=mocker.MagicMock(
            sql="SELECT 42 AS truncated", labels_expected=[column.key]
        ),
    )

    def get_df(
        sql: str,
        catalog: str,
        schema: str,
        mutator: Callable[[pd.DataFrame], pd.DataFrame],
    ) -> pd.DataFrame:
        """Apply the real query result relabeling callback to driver output."""
        return mutator(pd.DataFrame({"truncated": [42]}))

    mocker.patch.object(table.database, "get_df", side_effect=get_df)
    result = table.query(_query_obj())
    assert list(result.df.columns) == [expected]
    assert (
        validate_gauge_query_result(
            {"queries": [{"data": result.df.to_dict(orient="records")}]},
            {
                "viz_type": "gauge_chart",
                "metric": {"expressionType": "SQL", "sqlExpression": expected},
            },
        )
        is None
    )


def test_get_fetch_values_predicate_wraps_undefined_error(
    mocker: MockerFixture,
) -> None:
    """UndefinedError from process_template must be caught and re-raised as
    QueryObjectValidationError, not bubble as a raw 500."""
    database = mocker.MagicMock()
    sqla_table = SqlaTable(
        table_name="my_sqla_table",
        columns=[],
        metrics=[],
        database=database,
    )
    sqla_table.fetch_values_predicate = "{{ foo.bar }} = 1"

    mock_processor = mocker.MagicMock()
    mock_processor.process_template.side_effect = UndefinedError("'foo' is undefined")

    with pytest.raises(QueryObjectValidationError):
        sqla_table.get_fetch_values_predicate(template_processor=mock_processor)


def test_adhoc_column_to_sqla_reports_a_rejected_subquery(
    mocker: MockerFixture,
) -> None:
    """An adhoc column whose SQL isn't allowed surfaces as a
    ``QueryObjectValidationError``, not a raw ``SupersetSecurityException``."""
    mocker.patch("superset.models.helpers.is_feature_enabled", return_value=False)
    sqla_table = SqlaTable(
        table_name="my_sqla_table",
        columns=[],
        metrics=[],
        database=Database(database_name="db", sqlalchemy_uri="sqlite://"),
    )

    with pytest.raises(QueryObjectValidationError, match="sub-queries"):
        sqla_table.adhoc_column_to_sqla(
            {"label": "my_col", "sqlExpression": "(SELECT 1)"}
        )


def test_adhoc_column_to_sqla_wraps_undefined_error_in_metadata_lookup(
    mocker: MockerFixture,
) -> None:
    """A template that raises a raw ``UndefinedError`` (an undefined name that is
    not shaped like a function call, e.g. ``{{ foo.bar }}``) while rendering an
    adhoc column for the metadata lookup must surface as a
    ``QueryObjectValidationError``, not bubble up as a raw 500."""
    from superset.jinja_context import JinjaTemplateProcessor

    database = mocker.MagicMock()
    sqla_table = SqlaTable(
        table_name="my_sqla_table",
        columns=[],
        metrics=[],
        database=database,
    )
    template_processor = JinjaTemplateProcessor(database, None, sqla_table)

    with pytest.raises(QueryObjectValidationError, match="Error in jinja expression"):
        sqla_table.adhoc_column_to_sqla(
            {
                "label": "my_col",
                "sqlExpression": "{{ foo.bar }}",
            },
            template_processor=template_processor,
        )


@pytest.mark.parametrize("type_probe_needs_row", [False, True])
@pytest.mark.parametrize("cte_alias", ["__cte", "cte__"])
def test_adhoc_column_to_sqla_applies_cte_when_probing(
    mocker: MockerFixture,
    type_probe_needs_row: bool,
    cte_alias: str,
) -> None:
    """
    Type probing an adhoc column on a CTE-backed virtual dataset when
    ``allows_cte_in_subquery`` is ``False`` must prepend the hoisted CTE
    definition so the probe executes without failing on an undefined table.
    """
    from superset.connectors.sqla.utils import get_columns_description
    from superset.db_engine_specs.sqlite import SqliteEngineSpec

    database = Database(database_name="cte_db", sqlalchemy_uri="sqlite://")
    sqla_table = SqlaTable(
        table_name="cte_virtual_table",
        schema="main",
        sql=(
            "WITH base AS (SELECT 1 AS id, 'East' AS region) "
            "SELECT id, region FROM base"
        ),
        database=database,
    )

    mocker.patch.object(SqliteEngineSpec, "allows_cte_in_subquery", False)
    mocker.patch.object(SqliteEngineSpec, "cte_alias", cte_alias)
    mocker.patch.object(SqliteEngineSpec, "type_probe_needs_row", type_probe_needs_row)
    probe_spy = mocker.patch(
        "superset.connectors.sqla.models.get_columns_description",
        wraps=get_columns_description,
    )

    col, _ = sqla_table.adhoc_column_to_sqla(
        {"label": "reg_u", "sqlExpression": "UPPER(region)"},
        force_type_check=True,
    )

    assert col.name == "reg_u"
    probe_spy.assert_called_once()
    call_args = probe_spy.call_args
    probed_sql = (
        call_args.kwargs["query"] if "query" in call_args.kwargs else call_args.args[3]
    )
    assert probed_sql.startswith("WITH ")
    assert f"{cte_alias} AS (" in probed_sql
    assert f"FROM {cte_alias}" in probed_sql
    if type_probe_needs_row:
        assert "LIMIT 1" in probed_sql
    else:
        assert "WHERE 0 = 1" in probed_sql


def test_adhoc_column_to_sqla_applies_cte_for_timegrain_probe(
    mocker: MockerFixture,
) -> None:
    """
    Probing a ``BASE_AXIS`` adhoc column with a ``timeGrain`` on a Jinja-templated
    CTE virtual dataset renders the template and prepends the CTE before probing.
    """
    from superset.db_engine_specs.sqlite import SqliteEngineSpec
    from superset.jinja_context import JinjaTemplateProcessor
    from superset.utils.core import GenericDataType

    database = Database(database_name="cte_db", sqlalchemy_uri="sqlite://")
    sqla_table = SqlaTable(
        table_name="cte_virtual_table",
        schema="main",
        sql=(
            "WITH base AS (SELECT '2024-01-01' AS ds, {{ 10 }} AS val) "
            "SELECT ds, val FROM base"
        ),
        database=database,
    )
    template_processor = JinjaTemplateProcessor(database, None, sqla_table)

    mocker.patch.object(SqliteEngineSpec, "allows_cte_in_subquery", False)
    captured_sql: list[str] = []

    def fake_get_columns_description(
        _database: Database,
        _catalog: str | None,
        _schema: str | None,
        sql: str,
    ) -> list[dict[str, object]]:
        captured_sql.append(sql)
        return [
            {
                "column_name": "ds",
                "name": "ds",
                "is_dttm": True,
                "type": "DATETIME",
                "type_generic": GenericDataType.TEMPORAL,
            }
        ]

    mocker.patch(
        "superset.connectors.sqla.models.get_columns_description",
        side_effect=fake_get_columns_description,
    )

    col, generic_type = sqla_table.adhoc_column_to_sqla(
        {
            "label": "day_col",
            "sqlExpression": "ds",
            "columnType": "BASE_AXIS",
            "timeGrain": "P1D",
        },
        template_processor=template_processor,
    )

    assert len(captured_sql) == 1
    assert captured_sql[0].startswith("WITH ")
    assert "10 AS val" in captured_sql[0]
    assert "__cte AS (" in captured_sql[0]
    assert "FROM __cte" in captured_sql[0]
    assert col.name == "day_col"
    assert generic_type == GenericDataType.TEMPORAL
    assert "DATETIME" in str(col) or "DATE" in str(col)


def test_adhoc_column_to_sqla_cte_probe_reports_invalid_column_not_missing_cte(
    mocker: MockerFixture,
) -> None:
    """
    An invalid adhoc expression on a CTE virtual dataset with
    ``allows_cte_in_subquery = False`` must fail on the missing column rather
    than reporting an undefined ``__cte`` table.
    """
    from superset.db_engine_specs.sqlite import SqliteEngineSpec
    from superset.exceptions import SupersetGenericDBErrorException

    database = Database(database_name="cte_db", sqlalchemy_uri="sqlite://")
    sqla_table = SqlaTable(
        table_name="cte_virtual_table",
        schema="main",
        sql="WITH base AS (SELECT 'East' AS region) SELECT region FROM base",
        database=database,
    )

    mocker.patch.object(SqliteEngineSpec, "allows_cte_in_subquery", False)

    with pytest.raises(SupersetGenericDBErrorException) as exc_info:
        sqla_table.adhoc_column_to_sqla(
            {"label": "bad", "sqlExpression": "UPPER(missing_col)"},
            force_type_check=True,
        )

    assert "no such column: missing_col" in exc_info.value.error.message
    assert "no such table: __cte" not in exc_info.value.error.message


def test_adhoc_column_to_sqla_skips_cte_prefix_when_subquery_cte_allowed(
    mocker: MockerFixture,
) -> None:
    """
    When ``allows_cte_in_subquery`` is ``True``, the virtual CTE stays inside the
    subquery without prepending ``WITH __cte``.
    """
    from superset.connectors.sqla.utils import get_columns_description

    database = Database(database_name="cte_db", sqlalchemy_uri="sqlite://")
    sqla_table = SqlaTable(
        table_name="cte_virtual_table",
        schema="main",
        sql="WITH base AS (SELECT 'East' AS region) SELECT region FROM base",
        database=database,
    )

    probe_spy = mocker.patch(
        "superset.connectors.sqla.models.get_columns_description",
        wraps=get_columns_description,
    )

    col, _ = sqla_table.adhoc_column_to_sqla(
        {"label": "reg_u", "sqlExpression": "UPPER(region)"},
        force_type_check=True,
    )

    assert col.name == "reg_u"
    call_args = probe_spy.call_args
    probed_sql = (
        call_args.kwargs["query"] if "query" in call_args.kwargs else call_args.args[3]
    )
    assert not probed_sql.startswith("WITH __cte")
    assert "AS virtual_table" in probed_sql


def test_get_rendered_sql_wraps_type_error(mocker: MockerFixture) -> None:
    """A ``TypeError`` raised by a Python builtin invoked from within the
    template (e.g. ``"','".join(filter_values(...))`` when ``filter_values()``
    returns numeric values) must be caught and re-raised as a
    ``QueryObjectValidationError``, not bubble up as a raw 500."""
    datasource = mocker.MagicMock()
    datasource.sql = "SELECT 1 WHERE id IN ({{ ','.join(filter_values('id')) }})"

    template_processor = mocker.MagicMock()
    template_processor.process_template.side_effect = TypeError(
        "sequence item 0: expected str instance, int found"
    )

    with pytest.raises(QueryObjectValidationError):
        ExploreMixin.get_rendered_sql.__get__(datasource)(
            template_processor=template_processor
        )


def test_data_exposes_editors(mocker: MockerFixture) -> None:
    """
    ``SqlaTable.data`` exposes the dataset editors.

    Explore gates the "Edit dataset" action on ``datasource.editors``, so the
    payload built from this property has to carry them. They are serialized with
    the same compact subject shape the dataset REST API returns for
    ``editors.id`` / ``editors.label`` / ``editors.type``.
    """
    mocker.patch.object(
        BaseDatasource,
        "data",
        new_callable=PropertyMock,
        return_value={},
    )

    dataset = SqlaTable(
        database=Database(database_name="my_db", sqlalchemy_uri="sqlite://"),
        table_name="my_table",
    )
    dataset.editors = [
        Subject(id=1, label="alice", type=SubjectType.USER),
        Subject(id=7, label="Alpha", type=SubjectType.ROLE),
    ]

    assert dataset.data["editors"] == [
        {"id": 1, "label": "alice", "type": SubjectType.USER},
        {"id": 7, "label": "Alpha", "type": SubjectType.ROLE},
    ]


def test_data_exposes_editors_when_empty(mocker: MockerFixture) -> None:
    """
    A dataset without editors reports an empty list rather than omitting the key.
    """
    mocker.patch.object(
        BaseDatasource,
        "data",
        new_callable=PropertyMock,
        return_value={},
    )

    dataset = SqlaTable(
        database=Database(database_name="my_db", sqlalchemy_uri="sqlite://"),
        table_name="my_table",
    )

    assert dataset.data["editors"] == []


@pytest.mark.parametrize(
    "sql_expression",
    [
        "SUM({{ foo.bar }})",
        "SUM({{ [].x.y }})",
    ],
)
def test_adhoc_metric_to_sqla_wraps_template_undefined_error(
    sql_expression: str,
) -> None:
    """A real Jinja ``UndefinedError`` raised while rendering an adhoc SQL metric
    must surface as a ``QueryObjectValidationError`` (a 4xx), not a raw 500."""
    from superset.jinja_context import JinjaTemplateProcessor

    database = Database(database_name="db", sqlalchemy_uri="sqlite://")
    table = SqlaTable(table_name="t", database=database)
    metric: AdhocMetric = {
        "expressionType": "SQL",
        "sqlExpression": sql_expression,
        "label": "bad_metric",
    }

    with pytest.raises(QueryObjectValidationError):
        table.adhoc_metric_to_sqla(
            metric,
            {},
            template_processor=JinjaTemplateProcessor(database, None, table),
        )


def test_process_select_expression_wraps_template_undefined_error() -> None:
    """A real Jinja ``UndefinedError`` raised while rendering an adhoc column or
    filter expression must surface as a ``QueryObjectValidationError``."""
    from superset.jinja_context import JinjaTemplateProcessor

    database = Database(database_name="db", sqlalchemy_uri="sqlite://")
    table = SqlaTable(table_name="t", database=database)

    with pytest.raises(QueryObjectValidationError):
        table._process_select_expression(
            "{{ [].x.y }}",
            "sqlite",
            "main",
            JinjaTemplateProcessor(database, None, table),
        )


def test_get_templatable_statements_covers_every_rendered_snippet(
    app: Flask, mocker: MockerFixture
) -> None:
    """
    Every snippet ``get_sqla_query`` passes to the template processor must come
    from ``get_templatable_statements``. Both cache-key guards (per-user macros
    and IN value order) trust that list, so a site missing from it could let two
    requests that render different SQL share a cache entry.
    """
    mocker.patch(
        "superset.connectors.sqla.models.is_feature_enabled",
        side_effect=lambda flag: flag == "ENABLE_TEMPLATE_PROCESSING",
    )
    mocker.patch(
        "superset.connectors.sqla.models.security_manager.get_rls_filters",
        return_value=[SimpleNamespace(id=1, clause="rls_col = 1", group_key=None)],
    )
    table = SqlaTable(
        table_name="t",
        sql="SELECT * FROM base",
        fetch_values_predicate="fv = 1",
        main_dttm_col="ds",
        database=Database(id=1, database_name="db", sqlalchemy_uri="sqlite://"),
        columns=[
            TableColumn(
                column_name="ds", type="TIMESTAMP", is_dttm=True, expression="ds_expr"
            ),
            TableColumn(column_name="country", type="VARCHAR"),
            TableColumn(
                column_name="calc",
                type="VARCHAR",
                expression="calc_expr",
            ),
            TableColumn(
                column_name="metric_calc", type="INT", expression="metric_calc_expr"
            ),
            TableColumn(
                column_name="filter_calc",
                type="VARCHAR",
                expression="filter_calc_expr",
                verbose_name="Filter Calc",
            ),
            TableColumn(column_name="num", type="INT"),
        ],
        metrics=[SqlMetric(metric_name="saved", expression="SUM(num)")],
    )
    rendered: list[str] = []
    get_processor = SqlaTable.get_template_processor

    def recording_processor(self: SqlaTable, **kwargs: Any) -> Any:
        processor = get_processor(self, **kwargs)
        process_template = processor.process_template

        def record(sql: str, /, **process_kwargs: Any) -> str:
            rendered.append(sql)
            return process_template(sql, **process_kwargs)

        processor.process_template = record  # type: ignore[method-assign]
        return processor

    mocker.patch.object(SqlaTable, "get_template_processor", recording_processor)
    query_obj: dict[str, Any] = {
        "granularity": "ds",
        "columns": [
            "calc",
            {"label": "ac", "sqlExpression": "adhoc_col", "expressionType": "SQL"},
        ],
        "metrics": [
            "saved",
            {"expressionType": "SQL", "sqlExpression": "SUM(am)", "label": "am"},
            {
                "expressionType": "SIMPLE",
                "aggregate": "SUM",
                "column": {"column_name": "metric_calc"},
                "label": "sm",
            },
        ],
        "orderby": [
            (
                {"expressionType": "SQL", "sqlExpression": "MAX(om)", "label": "om"},
                False,
            )
        ],
        "series_limit": 5,
        "series_limit_metric": {
            "expressionType": "SQL",
            "sqlExpression": "MAX(slm)",
            "label": "slm",
        },
        "filter": [
            {"col": "Filter Calc", "op": "IN", "val": ["a"]},
            {"col": "country", "op": "IN", "val": ["x"]},
        ],
        "extras": {"where": "w = 1", "having": "SUM(h) > 0"},
        "is_timeseries": True,
        "row_limit": 10,
        "apply_fetch_values_predicate": True,
    }

    table.get_query_str_extended(query_obj)  # type: ignore[arg-type]

    statements = table.get_templatable_statements(query_obj)  # type: ignore[arg-type]
    assert rendered
    # Some snippets are validated wrapped in ``SELECT ...`` first, so match by
    # containment rather than equality. An empty statement is contained in any
    # string, so it would let every rendered snippet pass.
    assert all(statements)
    assert [
        sql for sql in rendered if not any(stmt in sql for stmt in statements)
    ] == []
    # Every kind of snippet in the query was rendered and is listed as its own
    # statement, so the check is not vacuous and no snippet passes only through
    # another statement that happens to contain it.
    for snippet in (
        "SELECT * FROM base",
        "fv = 1",
        "ds_expr",
        "calc_expr",
        "metric_calc_expr",
        "filter_calc_expr",
        "adhoc_col",
        "SUM(num)",
        "SUM(am)",
        "MAX(om)",
        "MAX(slm)",
        "w = 1",
        "SUM(h) > 0",
        "rls_col = 1",
    ):
        assert any(snippet in sql for sql in rendered), snippet
        assert snippet in statements, snippet


def test_data_for_slices_builds_verbose_map_once(mocker: MockerFixture) -> None:
    """Test the dataset labels are not rebuilt for every metric of every chart."""
    database = mocker.MagicMock()
    database.id = 1

    table = SqlaTable(
        table_name="test_table",
        database=database,
        columns=[TableColumn(column_name="state")],
        metrics=[
            SqlMetric(metric_name="cnt", verbose_name="Count", expression="COUNT(*)"),
            SqlMetric(metric_name="total", expression="SUM(1)"),
        ],
    )
    mock_slice = mocker.MagicMock()
    mock_slice.form_data = {
        "metrics": [
            "cnt",
            "total",
            {"expressionType": "SQL", "sqlExpression": "1", "label": "adhoc"},
        ],
        "percent_metrics": ["cnt"],
    }
    mock_slice.query_context = None
    build = BaseDatasource.__dict__["verbose_map"].fget
    reads = mocker.patch.object(
        SqlaTable,
        "verbose_map",
        new_callable=PropertyMock,
        side_effect=lambda: build(table),
    )

    result = table.data_for_slices([mock_slice, mock_slice])

    assert reads.call_count == 1
    assert [metric["metric_name"] for metric in result["metrics"]] == ["cnt", "total"]


def test_interval_is_not_the_default_time_column(
    mocker: MockerFixture, session: Session
) -> None:
    SqlaTable.metadata.create_all(session.get_bind())
    table = SqlaTable(
        table_name="t",
        database=Database(database_name="db", sqlalchemy_uri="duckdb://"),
    )
    mocker.patch.object(
        table,
        "external_metadata",
        return_value=[
            {"column_name": "duration", "type": "INTERVAL"},
            {"column_name": "ts", "type": "TIMESTAMP"},
        ],
    )
    table.fetch_metadata()
    assert table.main_dttm_col == "ts"
