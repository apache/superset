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
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from flask_appbuilder import Model
from jinja2.exceptions import TemplateError
from pytest_mock import MockerFixture
from sqlalchemy.dialects import sqlite

from superset.commands.dataset.exceptions import DatasetNotFoundError
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import (
    SupersetParseError,
    SupersetSecurityException,
    SupersetTemplateException,
)
from superset.models import sql_lab as sql_lab_module
from superset.models.core import Database
from superset.models.sql_lab import Query, SavedQuery
from superset.superset_typing import AdhocColumn, QueryObjectDict


@pytest.mark.parametrize(
    "klass",
    [
        Query,
        SavedQuery,
    ],
)
@pytest.mark.parametrize(
    ("exception", "should_warn"),
    [
        # Original silent handler — security/parse/template errors are
        # expected during list rendering and produce no log noise.
        (
            SupersetSecurityException(
                SupersetError(
                    error_type=SupersetErrorType.QUERY_SECURITY_ACCESS_ERROR,
                    message="",
                    level=ErrorLevel.ERROR,
                )
            ),
            False,
        ),
        (
            SupersetParseError(
                sql="INVALID SQL",
                message="Invalid SQL syntax",
            ),
            False,
        ),
        (TemplateError, False),
        # ``{{ dataset(id) }}`` referencing a deleted dataset previously
        # bubbled up through ``sql_tables`` and broke saved-query list
        # endpoints (see issue #32771). The new handler swallows it but
        # logs a warning so the underlying breakage is still observable —
        # pinned here so a future refactor that collapses the case into
        # the silent handler fails this test.
        (DatasetNotFoundError("Dataset 1 not found!"), True),
        (SupersetTemplateException("Template rendering failed"), True),
    ],
)
def test_sql_tables_mixin_sql_tables_exception(
    klass: type[Model],
    exception: Exception,
    should_warn: bool,
    mocker: MockerFixture,
) -> None:
    mocker.patch(
        "superset.models.sql_lab.process_jinja_sql",
        side_effect=exception,
    )
    warning_spy = mocker.spy(sql_lab_module.logger, "warning")

    assert klass(sql="SELECT 1", database=MagicMock()).sql_tables == []

    if should_warn:
        assert warning_spy.call_count == 1, (
            f"{type(exception).__name__} should hit the warning-logging "
            "handler; if this fails, the case was likely collapsed into "
            "the silent first-handler clause."
        )
    else:
        warning_spy.assert_not_called()


@pytest.mark.parametrize(
    "klass",
    [
        Query,
        SavedQuery,
    ],
)
@pytest.mark.parametrize(
    "invalid_sql",
    [
        "SELECT * FROM table WHERE invalid syntax",
        "INVALID SQL STATEMENT",
        "SELECT * FROM; DROP TABLE users;",
        "",
        None,
    ],
)
def test_sql_tables_mixin_invalid_sql_returns_empty_list(
    klass: type[Model],
    invalid_sql: str,
    mocker: MockerFixture,
) -> None:
    """Test that SqlTablesMixin returns empty list when SQL parsing fails."""
    mocker.patch(
        "superset.models.sql_lab.process_jinja_sql",
        side_effect=SupersetParseError(
            sql=invalid_sql or "INVALID SQL",
            message=f"Failed to parse SQL: {invalid_sql}",
        ),
    )

    instance = (
        klass(sql=invalid_sql, database=MagicMock())
        if invalid_sql is not None
        else klass(database=MagicMock())
    )
    assert instance.sql_tables == []


def _query_with_column(column: dict[str, Any]) -> Query:
    """Build an unsaved-dataset ``Query`` exposing a single result column."""
    query = Query(
        database=Database(database_name="db", sqlalchemy_uri="sqlite://"),
        database_id=1,
        sql="SELECT ds FROM t",
    )
    query.extra = {"columns": [column]}
    return query


def _compile(column_element) -> str:
    return str(
        column_element.compile(
            dialect=sqlite.dialect(),
            compile_kwargs={"literal_binds": True},
        )
    )


@pytest.mark.parametrize(
    (
        "catalog",
        "schema",
        "database_name",
        "default_catalog",
        "expected",
    ),
    [
        (None, "s1", "db", None, "[db].[s1]"),
        ("cat", "s1", "db", None, "[db].[cat].[s1]"),
        (None, "s1", "db", "defcat", "[db].[defcat].[s1]"),
        (None, None, "db", None, ""),
    ],
)
def test_query_schema_perm(
    catalog,
    schema,
    database_name,
    default_catalog,
    expected,
) -> None:
    """Query.schema_perm yields the canonical bracketed permission string.

    Regression test for the schema_access explore fix: the property must
    delegate to security_manager.get_schema_perm (which produces the format
    created by sync_permissions) so that can_access_schema can match granted
    schema_access, and must not raise when the schema is unset. When the
    query's catalog is unset, the database default catalog is used so the
    produced perm agrees with the catalog-qualified form granted by
    sync_permissions.
    """
    database = MagicMock()
    database.database_name = database_name
    database.get_default_catalog.return_value = default_catalog
    query = Query(sql="SELECT * FROM t1", schema=schema, catalog=catalog)
    query.database = database
    with patch.object(
        sql_lab_module.security_manager,
        "get_schema_perm",
        return_value=expected or None,
    ) as mock_get_schema_perm:
        result = query.schema_perm
        assert result == expected
        effective_catalog = catalog if catalog is not None else default_catalog
        mock_get_schema_perm.assert_called_once_with(
            database_name, effective_catalog, schema
        )


def test_query_schema_perm_guards_unset_database() -> None:
    """schema_perm returns "" instead of raising when the database is unset.

    Transient queries may be built from just a database_id with the relationship
    never loaded; accessing database.database_name would raise AttributeError.
    """
    query = Query(sql="SELECT * FROM t1", schema="s1", database_id=1)
    assert query.schema_perm == ""


def test_adhoc_column_to_sqla_applies_time_grain_for_unsaved_dataset() -> None:
    """
    Selecting a time grain on a chart backed by an unsaved SQL Lab query must
    wrap the temporal column in the engine's time-grain expression.

    Regression test for issue #38529: the ``Query`` datasource previously
    emitted the raw column without applying the requested grain because the
    temporal metadata from the query result columns was never consulted.
    """
    query = _query_with_column(
        {"column_name": "ds", "is_dttm": True, "type": "TIMESTAMP"}
    )

    col: AdhocColumn = {
        "sqlExpression": "ds",
        "label": "ds",
        "isColumnReference": True,
        "timeGrain": "P1D",
        "columnType": "BASE_AXIS",
    }

    result, _ = query.adhoc_column_to_sqla(col)

    # SQLite's P1D (DAY) grain wraps the column in ``DATETIME(..., 'start of day')``.
    compiled = _compile(result)
    assert "DATETIME" in compiled
    assert "start of day" in compiled
    assert "ds" in compiled


def test_adhoc_column_to_sqla_skips_time_grain_without_base_axis() -> None:
    """
    The grain must only be applied for the base axis column; a temporal column
    with a ``timeGrain`` but no ``BASE_AXIS`` type is emitted as the raw column.
    """
    query = _query_with_column(
        {"column_name": "ds", "is_dttm": True, "type": "TIMESTAMP"}
    )

    col: AdhocColumn = {
        "sqlExpression": "ds",
        "label": "ds",
        "isColumnReference": True,
        "timeGrain": "P1D",
    }

    result, _ = query.adhoc_column_to_sqla(col)

    assert "start of day" not in _compile(result)


def test_adhoc_column_to_sqla_skips_time_grain_for_non_temporal_column() -> None:
    """
    A non-temporal column must not be wrapped in a time-grain expression even
    when a ``timeGrain`` is requested for the base axis.
    """
    query = _query_with_column(
        {"column_name": "ds", "is_dttm": False, "type": "VARCHAR"}
    )

    col: AdhocColumn = {
        "sqlExpression": "ds",
        "label": "ds",
        "isColumnReference": True,
        "timeGrain": "P1D",
        "columnType": "BASE_AXIS",
    }

    result, _ = query.adhoc_column_to_sqla(col)

    assert "start of day" not in _compile(result)


@pytest.fixture
def snowflake_query(mocker: MockerFixture) -> Query:
    """Expose exact lowercase result names without a SqlaTable relationship."""
    # The Snowflake dialect is an optional extra, not part of 7.0's test
    # requirements, and the virtual-dataset RLS path asks the database for its
    # default schema, which would otherwise open a connection.
    pytest.importorskip("snowflake.sqlalchemy")
    mocker.patch.object(Database, "get_default_schema", return_value="schema")
    query = Query(
        database=Database(
            database_name="snowflake",
            sqlalchemy_uri="snowflake://user:password@account/database/schema",
        ),
        sql='SELECT ts AS "ts", name AS "name" FROM events',
    )
    query.extra = {
        "columns": [
            {"column_name": "ts", "is_dttm": True, "type": "TIMESTAMP"},
            {"column_name": "name", "is_dttm": False, "type": "VARCHAR"},
        ],
    }
    return query


@pytest.mark.parametrize("use_temporal_filter", [True, False])
def test_snowflake_query_quotes_grained_timestamp(
    snowflake_query: Query, use_temporal_filter: bool
) -> None:
    """Both temporal filters and the x-axis must preserve result-set casing."""
    query_object: QueryObjectDict = {
        "columns": ["name"] if use_temporal_filter else ["ts", "name"],
        "metrics": [],
        "is_timeseries": False,
        "granularity": "ts",
        "filter": [
            {
                "col": "ts",
                "op": "TEMPORAL_RANGE",
                "val": "2020-01-01 : 2021-01-01",
                "grain": "P1M",
            },
        ]
        if use_temporal_filter
        else [],
        "extras": {} if use_temporal_filter else {"time_grain_sqla": "P1M"},
        "orderby": [],
        "row_limit": 10,
    }
    sql = snowflake_query.get_query_str_extended(query_object).sql

    outer_sql = (
        sql.split("WHERE", 1)[1] if use_temporal_filter else sql.split("FROM", 1)[0]
    )
    assert "DATE_TRUNC('MONTH', \"ts\")" in outer_sql
    assert "DATE_TRUNC('MONTH', ts)" not in sql


def test_snowflake_query_quotes_legacy_timeseries(snowflake_query: Query) -> None:
    """The ungrained timestamp and GROUP BY retain exact lowercase names."""
    sql = snowflake_query.get_query_str_extended(
        {
            "columns": ["name"],
            "metrics": [
                {"expressionType": "SQL", "sqlExpression": "COUNT(*)", "label": "cnt"},
            ],
            "granularity": "ts",
            "is_timeseries": True,
            "extras": {},
            "from_dttm": datetime(2020, 1, 1),
            "to_dttm": datetime(2021, 1, 1),
            "filter": [],
            "orderby": [],
            "row_limit": 10,
        },
    ).sql

    assert '"ts" AS "__timestamp"' in sql
    assert 'GROUP BY "name", "ts"' in sql
    assert 'WHERE "ts" >=' in sql
    assert 'AND "ts" <' in sql


def test_snowflake_query_column_quotes_exact_name(snowflake_query: Query) -> None:
    """Direct TableColumn compilation also preserves SQL Lab result names."""
    from snowflake.sqlalchemy import snowdialect

    name_column = snowflake_query.get_column("name")
    assert name_column is not None
    assert name_column.table is None
    sql = str(
        name_column.get_sqla_col().compile(dialect=snowdialect.SnowflakeDialect())
    )

    assert sql == '"name"'
