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

# pylint: disable=import-outside-toplevel

from __future__ import annotations

import contextlib
import copy
import re
from contextlib import contextmanager
from datetime import datetime
from typing import Any, cast, TYPE_CHECKING
from unittest.mock import MagicMock, patch

import pytest
from pytest_mock import MockerFixture
from sqlalchemy import create_engine
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm.session import Session
from sqlalchemy.pool import StaticPool
from sqlalchemy.sql.elements import Cast, ColumnElement
from sqlalchemy.sql.visitors import iterate

from superset.superset_typing import AdhocColumn, AdhocMetric, OrderBy
from superset.utils import json
from superset.utils.core import (
    FilterOperator,
    GenericDataType,
    QueryObjectFilterClause,
)
from tests.unit_tests.conftest import with_feature_flags

if TYPE_CHECKING:
    import pandas as pd

    from superset.connectors.sqla.models import SqlaTable
    from superset.jinja_context import BaseTemplateProcessor
    from superset.models.core import Database
    from superset.models.helpers import SqlaQuery


@pytest.fixture
def database(mocker: MockerFixture, session: Session) -> Database:
    from superset.connectors.sqla.models import SqlaTable
    from superset.models.core import Database

    SqlaTable.metadata.create_all(session.get_bind())

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    database = Database(database_name="db", sqlalchemy_uri="sqlite://")

    connection = engine.raw_connection()
    connection.execute("CREATE TABLE t (a INTEGER, b TEXT)")
    connection.execute("INSERT INTO t VALUES (1, 'Alice')")
    connection.execute("INSERT INTO t VALUES (NULL, 'Bob')")
    connection.commit()

    # since we're using an in-memory SQLite database, make sure we always
    # return the same engine where the table was created
    @contextmanager
    def mock_get_sqla_engine(catalog=None, schema=None, **kwargs):
        yield engine

    mocker.patch.object(
        database,
        "get_sqla_engine",
        new=mock_get_sqla_engine,
    )

    return database


def test_values_for_column(database: Database) -> None:
    """
    Test the `values_for_column` method.

    NULL values should be returned as `None`, not `np.nan`, since NaN cannot be
    serialized to JSON.
    """
    import numpy as np
    import pandas as pd

    from superset.connectors.sqla.models import SqlaTable, TableColumn

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[TableColumn(column_name="a")],
    )

    # Mock pd.read_sql_query to return a dataframe with the expected values
    with patch(
        "pandas.read_sql_query",
        return_value=pd.DataFrame({"column_values": [1, np.nan]}),
    ):
        assert table.values_for_column("a") == [1, None]


def test_values_for_column_wraps_query_error(database: Database) -> None:
    """
    A raw DBAPI/SQLAlchemy error raised while querying (or connecting, e.g. a
    broken semantic-layer backend failing its on-connect metadata query)
    should surface as a typed, WARNING-level ``SupersetGenericDBErrorException``
    (400) instead of escaping unhandled.
    """
    from superset.connectors.sqla.models import SqlaTable, TableColumn
    from superset.errors import ErrorLevel
    from superset.exceptions import SupersetGenericDBErrorException

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[TableColumn(column_name="a")],
    )

    with patch(
        "pandas.read_sql_query",
        side_effect=Exception("boom"),
    ):
        with pytest.raises(SupersetGenericDBErrorException) as excinfo:
            table.values_for_column("a")

    assert excinfo.value.status == 400
    assert excinfo.value.error.level == ErrorLevel.WARNING


def test_values_for_column_template_missing_placeholder(database: Database) -> None:
    """
    Engine connection-error templates that need context (hostname, port,
    username) the column-values path can't supply fall back to the plain
    engine message instead of escaping as ``KeyError`` (which would be
    reported as a missing column).
    """
    from superset.connectors.sqla.models import SqlaTable, TableColumn
    from superset.errors import SupersetErrorType
    from superset.exceptions import SupersetGenericDBErrorException

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[TableColumn(column_name="a")],
    )

    with (
        patch("pandas.read_sql_query", side_effect=Exception("Login failed")),
        patch.object(
            database.db_engine_spec,
            "custom_errors",
            {
                re.compile("Login failed"): (
                    'Login to "%(hostname)s" failed.',
                    SupersetErrorType.CONNECTION_ACCESS_DENIED_ERROR,
                    {},
                )
            },
        ),
    ):
        with pytest.raises(SupersetGenericDBErrorException) as excinfo:
            table.values_for_column("a")

    assert excinfo.value.message == "Login failed"


def test_build_like_predicate_is_case_insensitive_and_escaped() -> None:
    import sqlalchemy as sa

    from superset.models.helpers import build_like_predicate

    predicate = build_like_predicate(sa.column("c", sa.String()), "50%")

    # The search term is lower-cased for a case-insensitive match, and the
    # user's ``%`` wildcard is neutralized (autoescape) rather than matching
    # every row.
    postgres_sql = str(
        predicate.compile(
            dialect=sa.dialects.registry.load("postgresql")(),
            compile_kwargs={"literal_binds": True},
        )
    )
    assert "lower(c)" in postgres_sql
    assert "50" in postgres_sql
    # Other engines still get a dialect-native ESCAPE clause, proving they are
    # unaffected by the BigQuery-specific fix.
    assert "ESCAPE" in postgres_sql

    # Regression test: BigQuery's GoogleSQL has no
    # ESCAPE keyword, so the compiled predicate must not emit one.
    from sqlalchemy_bigquery import BigQueryDialect

    bigquery_sql = str(
        predicate.compile(
            dialect=BigQueryDialect(),
            compile_kwargs={"literal_binds": True},
        )
    )
    assert "ESCAPE" not in bigquery_sql


@pytest.mark.parametrize("engine_name", ["mssql", "sybase", "custom_mssql"])
def test_native_like_predicate_escapes_sqlserver_subclass_brackets(
    engine_name: str,
) -> None:
    """Bracket wildcard escaping follows engine inheritance, including Sybase."""
    import sqlalchemy as sa

    from superset.db_engine_specs.mssql import MssqlEngineSpec
    from superset.db_engine_specs.sybase import SybaseEngineSpec
    from superset.models.helpers import build_native_like_predicate

    class CustomMssqlEngineSpec(MssqlEngineSpec):
        """Represent an operator-provided SQL Server derivative."""

        engine = "custom_mssql"

    spec = {
        "mssql": MssqlEngineSpec,
        "sybase": SybaseEngineSpec,
        "custom_mssql": CustomMssqlEngineSpec,
    }[engine_name]
    predicate = build_native_like_predicate(sa.column("name"), "[a-c][", spec)
    compiled = predicate.compile(dialect=sa.dialects.registry.load("mssql")())
    assert "%/[a-c]/[%" in compiled.params.values()
    assert "ESCAPE '/'" in str(compiled)


@pytest.mark.parametrize(
    ("operator", "value"),
    [
        ("IN", "Alice"),
        ("IN", []),
        ("IN", [["Alice"]]),
        ("NOT IN", {"name": "Alice"}),
        ("==", ["Alice"]),
        ("==", {"name": "Alice"}),
        ("ILIKE", ["Alice"]),
        ("==", float("inf")),
    ],
)
def test_malformed_internal_literal_predicates_raise_validation_error(
    database: Database, operator: str, value: Any
) -> None:
    """Private malformed predicates fail validation before SQL compilation."""
    from superset.connectors.sqla.models import SqlaTable, TableColumn
    from superset.exceptions import QueryObjectValidationError

    table = SqlaTable(
        database=database,
        table_name="t",
        columns=[TableColumn(column_name="b", type="TEXT")],
    )
    with pytest.raises(QueryObjectValidationError, match="Literal"):
        table.get_sqla_query(
            columns=["b"],
            metrics=[],
            extras={},
            filter=[{"col": "b", "op": operator, "val": value, "is_literal": True}],
            granularity=None,
            is_timeseries=False,
            orderby=[],
        )


def test_schema_bypassing_query_context_keeps_ordinary_chart_sql(
    database: Database, mocker: MockerFixture
) -> None:
    """The legacy query endpoint and stored contexts cannot activate private flags."""
    from superset.common.query_context_factory import QueryContextFactory
    from superset.connectors.sqla.models import SqlaTable, TableColumn

    table = SqlaTable(
        id=7,
        database=database,
        table_name="t",
        columns=[TableColumn(column_name="b", type="TEXT")],
    )
    factory = QueryContextFactory()
    mocker.patch.object(factory, "_convert_to_model", return_value=table)
    context = factory.create(
        datasource={"id": 7, "type": "table"},
        queries=[
            {
                "columns": ["b"],
                "metrics": [],
                "filters": [
                    {"col": "b", "op": "IN", "val": "Alice", "is_literal": True}
                ],
                "extras": {"preserve_literal_values": True},
            }
        ],
    )
    query = context.queries[0]
    assert "is_literal" not in query.filter[0]
    assert "preserve_literal_values" not in query.extras
    built = table.get_sqla_query(
        columns=query.columns,
        metrics=query.metrics,
        filter=query.filter,
        extras=query.extras,
        granularity=None,
        is_timeseries=False,
        orderby=[],
    )
    ordinary = table.get_sqla_query(
        columns=["b"],
        metrics=[],
        filter=[{"col": "b", "op": "IN", "val": "Alice"}],
        extras={},
        granularity=None,
        is_timeseries=False,
        orderby=[],
    )
    assert str(built.sqla_query) == str(ordinary.sqla_query)
    assert built.sqla_query.compile().params == ordinary.sqla_query.compile().params


def test_build_like_predicate_casts_non_text_columns() -> None:
    import sqlalchemy as sa
    from sqlalchemy_bigquery import BigQueryDialect

    from superset.models.helpers import build_like_predicate

    postgres = sa.dialects.registry.load("postgresql")()

    def compile_sql(predicate: sa.ColumnElement, dialect: sa.engine.Dialect) -> str:
        return str(
            predicate.compile(dialect=dialect, compile_kwargs={"literal_binds": True})
        )

    for column_type in (sa.Numeric(), sa.Integer()):
        sql = compile_sql(
            build_like_predicate(sa.column("n", column_type), "0"), postgres
        )
        assert "lower(CAST(n AS VARCHAR))" in sql

    # String columns are left untouched: no CAST is introduced.
    text_sql = compile_sql(
        build_like_predicate(sa.column("s", sa.String()), "a"), postgres
    )
    assert "lower(s)" in text_sql
    assert "CAST" not in text_sql

    # Untyped expressions (e.g. calculated columns) are cast as well.
    untyped_sql = compile_sql(
        build_like_predicate(sa.literal_column("upper(s)"), "a"), postgres
    )
    assert "lower(CAST(upper(s) AS VARCHAR))" in untyped_sql

    # Dialects that need a length or a unicode type get one.
    oracle_sql = compile_sql(
        build_like_predicate(sa.column("n", sa.Numeric()), "0"),
        sa.dialects.registry.load("oracle")(),
    )
    assert "CAST(n AS VARCHAR2(4000 CHAR))" in oracle_sql
    mssql_sql = compile_sql(
        build_like_predicate(sa.column("n", sa.Numeric()), "0"),
        sa.dialects.registry.load("mssql")(),
    )
    assert "CAST(n AS NVARCHAR(max))" in mssql_sql

    # BigQuery still has no ESCAPE clause for a non-text column.
    bigquery_sql = compile_sql(
        build_like_predicate(sa.column("n", sa.Numeric()), "0"), BigQueryDialect()
    )
    assert "ESCAPE" not in bigquery_sql


@pytest.mark.parametrize(
    "dialect_name",
    ["postgresql", "mysql", "mssql", "oracle", "sqlite"],
)
def test_build_like_predicate_matches_plain_contains(dialect_name: str) -> None:
    """Outside ClickHouse the SQL is identical to ``contains(autoescape=True)``."""
    import sqlalchemy as sa

    from superset.models.helpers import build_like_predicate

    column = sa.column("c", sa.String())
    dialect = sa.dialects.registry.load(dialect_name)()

    def render(predicate: Any) -> str:
        return str(
            sa.select(column)
            .where(predicate)
            .compile(dialect=dialect, compile_kwargs={"literal_binds": True})
        )

    assert render(build_like_predicate(column, "A%_b")) == render(
        sa.func.lower(column).contains("a%_b", autoescape=True)
    )


def test_build_like_predicate_matches_plain_contains_bigquery() -> None:
    import sqlalchemy as sa

    pytest.importorskip("sqlalchemy_bigquery")
    from sqlalchemy_bigquery import BigQueryDialect

    from superset.models.helpers import build_like_predicate

    column = sa.column("c", sa.String())

    def render(predicate: Any) -> str:
        return str(
            sa.select(column)
            .where(predicate)
            .compile(dialect=BigQueryDialect(), compile_kwargs={"literal_binds": True})
        )

    assert render(build_like_predicate(column, "A%_b")) == render(
        sa.func.lower(column).contains("a%_b", autoescape=True)
    )


def test_build_like_predicate_executes_correctly_on_sqlite() -> None:
    import sqlalchemy as sa

    from superset.models.helpers import build_like_predicate

    engine = sa.create_engine("sqlite://")
    table = sa.table("t", sa.column("c", sa.String))
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE t (c TEXT)"))
        for value in ("50%x", "50ax", "A_b", "ab"):
            conn.execute(sa.text("INSERT INTO t VALUES (:v)"), {"v": value})

        def search(term: str) -> list[str]:
            query = sa.select(table.c.c).where(build_like_predicate(table.c.c, term))
            return sorted(row[0] for row in conn.execute(query))

        assert search("a_") == ["A_b"]
        assert search("zz") == []
        assert search("50%") == ["50%x"]


def test_build_like_predicate_clickhouse_uses_backslash_escaping() -> None:
    """
    clickhouse-connect's compiler raises on ``LIKE ... ESCAPE``; ClickHouse
    treats backslash as the LIKE escape character natively, so wildcards are
    escaped in the term itself and no ESCAPE clause is emitted.
    """
    import sqlalchemy as sa

    pytest.importorskip("clickhouse_connect.cc_sqlalchemy.dialect")
    from clickhouse_connect.cc_sqlalchemy.dialect import ClickHouseDialect

    from superset.models.helpers import build_like_predicate

    column = sa.column("c", sa.String())
    predicate = build_like_predicate(column, "50%_a\\B")
    clickhouse_sql = str(
        sa.select(column)
        .where(predicate)
        .compile(dialect=ClickHouseDialect(), compile_kwargs={"literal_binds": True})
    )
    assert "ESCAPE" not in clickhouse_sql
    assert "= 1" not in clickhouse_sql
    # LIKE-level ``\%``, ``\_`` and ``\\`` (each backslash doubled again by the
    # dialect's string-literal rendering); the term is lower-cased.
    assert "50\\\\%\\\\_a\\\\\\\\b" in clickhouse_sql


def test_values_for_column_search(database: Database) -> None:
    """``search`` narrows the distinct-value query in the database."""
    import pandas as pd

    from superset.connectors.sqla.models import SqlaTable, TableColumn

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[TableColumn(column_name="a")],
    )

    with patch(
        "pandas.read_sql_query",
        return_value=pd.DataFrame({"column_values": ["Alice"]}),
    ) as read_sql_query:
        assert table.values_for_column("a", search="ali") == ["Alice"]

    sql = str(read_sql_query.call_args.kwargs["sql"])
    # ``.contains()`` compiles to a concatenated pattern rather than a single
    # ``'%ali%'`` literal, e.g. ``... LIKE '%' || 'ali' || '%'`` on sqlite.
    assert "LIKE" in sql
    assert "'ali'" in sql


def test_values_for_column_without_search_has_no_predicate(
    database: Database,
) -> None:
    """The unsearched list must stay a plain bounded DISTINCT scan."""
    import pandas as pd

    from superset.connectors.sqla.models import SqlaTable, TableColumn

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[TableColumn(column_name="a")],
    )

    with patch(
        "pandas.read_sql_query",
        return_value=pd.DataFrame({"column_values": ["Alice"]}),
    ) as read_sql_query:
        table.values_for_column("a")

    assert "LIKE" not in str(read_sql_query.call_args.kwargs["sql"])


def test_values_for_column_passes_catalog_and_schema(
    mocker: MockerFixture,
    session: Session,
) -> None:
    """
    Test that `values_for_column` forwards the dataset's catalog and schema
    to `database.get_sqla_engine()` so that engine params are adjusted with
    the correct schema context (e.g. for MySQL, Snowflake, Presto).
    """
    import pandas as pd

    from superset.connectors.sqla.models import SqlaTable, TableColumn
    from superset.models.core import Database

    SqlaTable.metadata.create_all(session.get_bind())

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    database = Database(database_name="db", sqlalchemy_uri="sqlite://")

    connection = engine.raw_connection()
    connection.execute("CREATE TABLE t (a INTEGER, b TEXT)")
    connection.execute("INSERT INTO t VALUES (1, 'Alice')")
    connection.commit()

    # Track the catalog/schema values passed to get_sqla_engine
    captured_kwargs: dict[str, str | None] = {}

    @contextmanager
    def mock_get_sqla_engine(catalog=None, schema=None, **kwargs):
        captured_kwargs["catalog"] = catalog
        captured_kwargs["schema"] = schema
        yield engine

    mocker.patch.object(
        database,
        "get_sqla_engine",
        new=mock_get_sqla_engine,
    )

    table = SqlaTable(
        database=database,
        catalog="my_catalog",
        schema="my_schema",
        table_name="t",
        columns=[TableColumn(column_name="a")],
    )

    with patch(
        "pandas.read_sql_query",
        return_value=pd.DataFrame({"column_values": [1]}),
    ):
        table.values_for_column("a")

    assert captured_kwargs["catalog"] == "my_catalog"
    assert captured_kwargs["schema"] == "my_schema"


def test_values_for_column_passes_none_catalog_and_schema(
    mocker: MockerFixture,
    session: Session,
) -> None:
    """
    Test that `values_for_column` forwards None catalog/schema when the
    dataset has no catalog or schema set.
    """
    import pandas as pd

    from superset.connectors.sqla.models import SqlaTable, TableColumn
    from superset.models.core import Database

    SqlaTable.metadata.create_all(session.get_bind())

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    database = Database(database_name="db", sqlalchemy_uri="sqlite://")

    connection = engine.raw_connection()
    connection.execute("CREATE TABLE t (a INTEGER, b TEXT)")
    connection.execute("INSERT INTO t VALUES (1, 'Alice')")
    connection.commit()

    captured_kwargs: dict[str, str | None] = {}

    @contextmanager
    def mock_get_sqla_engine(catalog=None, schema=None, **kwargs):
        captured_kwargs["catalog"] = catalog
        captured_kwargs["schema"] = schema
        yield engine

    mocker.patch.object(
        database,
        "get_sqla_engine",
        new=mock_get_sqla_engine,
    )

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[TableColumn(column_name="a")],
    )

    with patch(
        "pandas.read_sql_query",
        return_value=pd.DataFrame({"column_values": [1]}),
    ):
        table.values_for_column("a")

    assert captured_kwargs["catalog"] is None
    assert captured_kwargs["schema"] is None


def test_values_for_column_with_rls(database: Database) -> None:
    """
    Test the `values_for_column` method with RLS enabled.
    """
    import pandas as pd
    from sqlalchemy.sql.elements import TextClause

    from superset.connectors.sqla.models import SqlaTable, TableColumn

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[
            TableColumn(column_name="a"),
        ],
    )

    # Mock RLS filters and pd.read_sql_query
    with (
        patch.object(
            table,
            "get_sqla_row_level_filters",
            return_value=[
                TextClause("a = 1"),
            ],
        ),
        patch(
            "pandas.read_sql_query",
            return_value=pd.DataFrame({"column_values": [1]}),
        ),
    ):
        assert table.values_for_column("a") == [1]


def test_values_for_column_with_rls_no_values(database: Database) -> None:
    """
    Test the `values_for_column` method with RLS enabled and no values.
    """
    import pandas as pd
    from sqlalchemy.sql.elements import TextClause

    from superset.connectors.sqla.models import SqlaTable, TableColumn

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[
            TableColumn(column_name="a"),
        ],
    )

    # Mock RLS filters and pd.read_sql_query to return empty dataframe
    with (
        patch.object(
            table,
            "get_sqla_row_level_filters",
            return_value=[
                TextClause("a = 2"),
            ],
        ),
        patch(
            "pandas.read_sql_query",
            return_value=pd.DataFrame({"column_values": []}),
        ),
    ):
        assert table.values_for_column("a") == []


def test_values_for_column_calculated(
    mocker: MockerFixture,
    database: Database,
) -> None:
    """
    Test that calculated columns work.
    """
    import pandas as pd

    from superset.connectors.sqla.models import SqlaTable, TableColumn

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[
            TableColumn(
                column_name="starts_with_A",
                expression="CASE WHEN b LIKE 'A%' THEN 'yes' ELSE 'nope' END",
            )
        ],
    )

    # Mock pd.read_sql_query to return expected values for calculated column
    with patch(
        "pandas.read_sql_query",
        return_value=pd.DataFrame({"column_values": ["yes", "nope"]}),
    ):
        assert table.values_for_column("starts_with_A") == ["yes", "nope"]


def test_values_for_column_double_percents(
    mocker: MockerFixture,
    database: Database,
) -> None:
    """
    Test the behavior of `double_percents`.
    """
    import pandas as pd

    from superset.connectors.sqla.models import SqlaTable, TableColumn

    with database.get_sqla_engine() as engine:
        engine.dialect.identifier_preparer._double_percents = "pyformat"

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[
            TableColumn(
                column_name="starts_with_A",
                expression="CASE WHEN b LIKE 'A%' THEN 'yes' ELSE 'nope' END",
            )
        ],
    )

    # Mock pd.read_sql_query to capture the SQL and return expected values
    read_sql_mock = mocker.patch(
        "pandas.read_sql_query",
        return_value=pd.DataFrame({"column_values": ["yes", "nope"]}),
    )

    result = table.values_for_column("starts_with_A")

    assert result == ["yes", "nope"]

    read_sql_mock.assert_called_once()

    # Get the SQL that was passed to read_sql_query
    called_sql = str(read_sql_mock.call_args[1]["sql"])

    # The SQL should have single percents (after replacement)
    assert "LIKE 'A%'" in called_sql
    assert "LIKE 'A%%'" not in called_sql


def test_apply_series_others_grouping(database: Database) -> None:
    """
    Test the `_apply_series_others_grouping` method.

    This method should replace series columns with CASE expressions that
    group remaining series into an "Others" category based on a condition.
    """
    from unittest.mock import Mock

    from superset.connectors.sqla.models import SqlaTable, TableColumn

    # Create a mock table for testing
    table = SqlaTable(
        database=database,
        schema=None,
        table_name="test_table",
        columns=[
            TableColumn(column_name="category", type="TEXT"),
            TableColumn(column_name="metric_col", type="INTEGER"),
            TableColumn(column_name="other_col", type="TEXT"),
        ],
    )

    # Mock SELECT expressions
    category_expr = Mock()
    category_expr.name = "category"
    metric_expr = Mock()
    metric_expr.name = "metric_col"
    other_expr = Mock()
    other_expr.name = "other_col"

    select_exprs = [category_expr, metric_expr, other_expr]

    # Mock GROUP BY columns
    groupby_all_columns = {
        "category": category_expr,
        "other_col": other_expr,
    }

    # Define series columns (only category should be modified)
    groupby_series_columns = {"category": category_expr}

    # Create a condition factory that always returns True
    def always_true_condition(col_name: str, expr) -> bool:
        return True

    # Mock the make_sqla_column_compatible method
    def mock_make_compatible(expr, name=None):
        mock_result = Mock()
        mock_result.name = name
        return mock_result

    with patch.object(
        table, "make_sqla_column_compatible", side_effect=mock_make_compatible
    ):
        # Call the method
        result_select_exprs, result_groupby_columns = (
            table._apply_series_others_grouping(
                select_exprs,
                groupby_all_columns,
                groupby_series_columns,
                always_true_condition,
            )
        )

        # Verify SELECT expressions
        assert len(result_select_exprs) == 3

        # Category (series column) should be replaced with CASE expression
        category_result = result_select_exprs[0]
        assert category_result.name == "category"  # Should be made compatible

        # Metric (non-series column) should remain unchanged
        assert result_select_exprs[1] == metric_expr

        # Other (non-series column) should remain unchanged
        assert result_select_exprs[2] == other_expr

        # Verify GROUP BY columns
        assert len(result_groupby_columns) == 2

        # Category (series column) should be replaced with CASE expression
        assert "category" in result_groupby_columns
        category_groupby_result = result_groupby_columns["category"]
        # After our fix, GROUP BY expressions are NOT wrapped with
        # make_sqla_column_compatible, so it should be a raw CASE expression,
        # not a Mock with .name attribute. Verify it's different from the original
        assert category_groupby_result != category_expr

        # Other (non-series column) should remain unchanged
        assert result_groupby_columns["other_col"] == other_expr


def test_apply_series_others_grouping_with_false_condition(database: Database) -> None:
    """
    Test the `_apply_series_others_grouping` method with a condition that returns False.

    This should result in CASE expressions that always use "Others".
    """
    from unittest.mock import Mock

    from superset.connectors.sqla.models import SqlaTable, TableColumn

    # Create a mock table for testing
    table = SqlaTable(
        database=database,
        schema=None,
        table_name="test_table",
        columns=[TableColumn(column_name="category", type="TEXT")],
    )

    # Mock SELECT expressions
    category_expr = Mock()
    category_expr.name = "category"
    select_exprs = [category_expr]

    # Mock GROUP BY columns
    groupby_all_columns = {"category": category_expr}
    groupby_series_columns = {"category": category_expr}

    # Create a condition factory that always returns False
    def always_false_condition(col_name: str, expr) -> bool:
        return False

    # Mock the make_sqla_column_compatible method
    def mock_make_compatible(expr, name=None):
        mock_result = Mock()
        mock_result.name = name
        return mock_result

    with patch.object(
        table, "make_sqla_column_compatible", side_effect=mock_make_compatible
    ):
        # Call the method
        result_select_exprs, result_groupby_columns = (
            table._apply_series_others_grouping(
                select_exprs,
                groupby_all_columns,
                groupby_series_columns,
                always_false_condition,
            )
        )

        # Verify that the expressions were replaced (we can't test SQL generation
        # in a unit test, but we can verify the structure changed)
        assert len(result_select_exprs) == 1
        assert result_select_exprs[0].name == "category"

        assert len(result_groupby_columns) == 1
        assert "category" in result_groupby_columns
        # GROUP BY expression should be a CASE expression, not the original
        assert result_groupby_columns["category"] != category_expr


def test_apply_series_others_grouping_sql_compilation(database: Database) -> None:
    """
    Test that the `_apply_series_others_grouping` method properly quotes
    the 'Others' literal in both SELECT and GROUP BY clauses.

    This test verifies the fix for the bug where 'Others' was not quoted
    in the GROUP BY clause, causing SQL syntax errors.
    """
    import sqlalchemy as sa

    from superset.connectors.sqla.models import SqlaTable, TableColumn

    # Create a real table instance
    table = SqlaTable(
        database=database,
        schema=None,
        table_name="test_table",
        columns=[
            TableColumn(column_name="name", type="TEXT"),
            TableColumn(column_name="value", type="INTEGER"),
        ],
    )

    # Create real SQLAlchemy expressions
    name_col = sa.column("name")
    value_col = sa.column("value")

    select_exprs = [name_col, value_col]
    groupby_all_columns = {"name": name_col}
    groupby_series_columns = {"name": name_col}

    # Condition factory that checks if a subquery column is not null
    def condition_factory(col_name: str, expr):
        return sa.column("series_limit.name__").is_not(None)

    # Call the method
    result_select_exprs, result_groupby_columns = table._apply_series_others_grouping(
        select_exprs,
        groupby_all_columns,
        groupby_series_columns,
        condition_factory,
    )

    # Get the database dialect from the actual database
    with database.get_sqla_engine() as engine:
        dialect = engine.dialect

        # Test SELECT expression compilation
        select_case_expr = result_select_exprs[0]
        select_sql = str(
            select_case_expr.compile(
                dialect=dialect, compile_kwargs={"literal_binds": True}
            )
        )

        # Test GROUP BY expression compilation
        groupby_case_expr = result_groupby_columns["name"]
        groupby_sql = str(
            groupby_case_expr.compile(
                dialect=dialect, compile_kwargs={"literal_binds": True}
            )
        )

    # Different databases may use different quote characters
    # PostgreSQL/MySQL use single quotes, some might use double quotes
    # The key is that Others should be quoted, not bare

    # Check that 'Others' appears with some form of quotes
    # and not as a bare identifier
    assert " Others " not in select_sql, "Found unquoted 'Others' in SELECT"
    assert " Others " not in groupby_sql, "Found unquoted 'Others' in GROUP BY"

    # Check for common quoting patterns
    has_single_quotes = "'Others'" in select_sql and "'Others'" in groupby_sql
    has_double_quotes = '"Others"' in select_sql and '"Others"' in groupby_sql

    assert has_single_quotes or has_double_quotes, (
        "Others literal should be quoted with either single or double quotes"
    )

    # Verify the structure of the generated SQL
    assert "CASE WHEN" in select_sql
    assert "CASE WHEN" in groupby_sql

    # Check that ELSE is followed by a quoted value
    assert "ELSE " in select_sql
    assert "ELSE " in groupby_sql

    # The key test is that GROUP BY expression doesn't have a label
    # while SELECT might or might not have one depending on the database
    # What matters is that GROUP BY should NOT have label
    assert " AS " not in groupby_sql  # GROUP BY should NOT have label

    # Also verify that if SELECT has a label, it's different from GROUP BY
    if " AS " in select_sql:
        # If labeled, SELECT and GROUP BY should be different
        assert select_sql != groupby_sql


def test_apply_series_others_grouping_no_label_in_groupby(database: Database) -> None:
    """
    Test that GROUP BY expressions don't get wrapped with make_sqla_column_compatible.

    This is a specific test for the bug fix where make_sqla_column_compatible
    was causing issues with literal quoting in GROUP BY clauses.
    """
    from unittest.mock import ANY, call, Mock, patch

    from superset.connectors.sqla.models import SqlaTable, TableColumn

    # Create a table instance
    table = SqlaTable(
        database=database,
        schema=None,
        table_name="test_table",
        columns=[TableColumn(column_name="category", type="TEXT")],
    )

    # Mock expressions
    category_expr = Mock()
    category_expr.name = "category"

    select_exprs = [category_expr]
    groupby_all_columns = {"category": category_expr}
    groupby_series_columns = {"category": category_expr}

    def condition_factory(col_name: str, expr):
        return True

    # Track calls to make_sqla_column_compatible
    with patch.object(
        table, "make_sqla_column_compatible", side_effect=lambda expr, name: expr
    ) as mock_make_compatible:
        result_select_exprs, result_groupby_columns = (
            table._apply_series_others_grouping(
                select_exprs,
                groupby_all_columns,
                groupby_series_columns,
                condition_factory,
            )
        )

        # Verify make_sqla_column_compatible was called for SELECT expressions
        # but NOT for GROUP BY expressions
        calls = mock_make_compatible.call_args_list

        # Should have exactly one call (for the SELECT expression)
        assert len(calls) == 1

        # The call should be for the SELECT expression with the column name
        # Using unittest.mock.ANY to match any CASE expression
        assert calls[0] == call(ANY, "category")

        # Verify the GROUP BY expression was NOT passed through
        # make_sqla_column_compatible - it should be the raw CASE expression
        assert "category" in result_groupby_columns
        # The GROUP BY expression should be different from the SELECT expression
        # because only SELECT gets make_sqla_column_compatible applied


def test_process_orderby_expression_basic(
    mocker: MockerFixture,
    database: Database,
) -> None:
    """
    Test basic ORDER BY expression processing.
    """
    from superset.connectors.sqla.models import SqlaTable

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
    )

    # Mock _process_sql_expression to return a processed SELECT statement
    mocker.patch.object(
        table,
        "_process_sql_expression",
        return_value="SELECT 1 ORDER BY column_name DESC",
    )

    result = table._process_orderby_expression(
        expression="column_name DESC",
        engine="sqlite",
        schema="",
        template_processor=None,
    )

    assert result == "column_name DESC"


def test_process_orderby_expression_with_case_insensitive_order_by(
    mocker: MockerFixture,
    database: Database,
) -> None:
    """
    Test ORDER BY expression processing with case-insensitive matching.
    """
    from superset.connectors.sqla.models import SqlaTable

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
    )

    # Mock with lowercase "order by"
    mocker.patch.object(
        table,
        "_process_sql_expression",
        return_value="SELECT 1 order by column_name ASC",
    )

    result = table._process_orderby_expression(
        expression="column_name ASC",
        engine="sqlite",
        schema="",
        template_processor=None,
    )

    assert result == "column_name ASC"


def test_process_orderby_expression_complex(
    mocker: MockerFixture,
    database: Database,
) -> None:
    """
    Test ORDER BY expression with complex expressions.
    """
    from superset.connectors.sqla.models import SqlaTable

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
    )

    complex_orderby = "CASE WHEN status = 'active' THEN 1 ELSE 2 END, name DESC"
    mocker.patch.object(
        table,
        "_process_sql_expression",
        return_value=f"SELECT 1 ORDER BY {complex_orderby}",
    )

    result = table._process_orderby_expression(
        expression=complex_orderby,
        engine="sqlite",
        schema="",
        template_processor=None,
    )

    assert result == complex_orderby


def test_process_orderby_expression_none(
    mocker: MockerFixture,
    database: Database,
) -> None:
    """
    Test ORDER BY expression processing with None expression.
    """
    from superset.connectors.sqla.models import SqlaTable

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
    )

    # Mock should return None when input is None
    mocker.patch.object(
        table,
        "_process_sql_expression",
        return_value=None,
    )

    result = table._process_orderby_expression(
        expression=None,
        engine="sqlite",
        schema="",
        template_processor=None,
    )

    assert result is None


def test_process_orderby_expression_empty_string(
    mocker: MockerFixture,
    database: Database,
) -> None:
    """
    Test ORDER BY expression processing with empty string.
    """
    from superset.connectors.sqla.models import SqlaTable

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
    )

    # Mock should return None for empty string
    mocker.patch.object(
        table,
        "_process_sql_expression",
        return_value=None,
    )

    result = table._process_orderby_expression(
        expression="",
        engine="sqlite",
        schema="",
        template_processor=None,
    )

    assert result is None


def test_process_orderby_expression_strips_whitespace(
    mocker: MockerFixture,
    database: Database,
) -> None:
    """
    Test that ORDER BY expression processing strips leading/trailing whitespace.
    """
    from superset.connectors.sqla.models import SqlaTable

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
    )

    # Mock with extra whitespace after ORDER BY
    mocker.patch.object(
        table,
        "_process_sql_expression",
        return_value="SELECT 1 ORDER BY   column_name DESC   ",
    )

    result = table._process_orderby_expression(
        expression="column_name DESC",
        engine="sqlite",
        schema="",
        template_processor=None,
    )

    assert result == "column_name DESC"


def test_process_orderby_expression_with_template_processor(
    mocker: MockerFixture,
    database: Database,
) -> None:
    """
    Test ORDER BY expression with template processor.
    """
    from unittest.mock import Mock

    from superset.connectors.sqla.models import SqlaTable

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
    )

    template_processor = Mock()

    # Mock the _process_sql_expression to verify it receives the prefixed expression
    mock_process = mocker.patch.object(
        table,
        "_process_sql_expression",
        return_value="SELECT 1 ORDER BY processed_column DESC",
    )

    result = table._process_orderby_expression(
        expression="column_name DESC",
        engine="sqlite",
        schema="",
        template_processor=template_processor,
    )

    # Verify _process_sql_expression was called with SELECT prefix
    mock_process.assert_called_once()
    expression_arg, context_arg = mock_process.call_args.args
    assert expression_arg == "SELECT 1 ORDER BY column_name DESC"
    assert context_arg.template_processor is template_processor

    assert result == "processed_column DESC"


def _assert_get_sqla_query_does_not_mutate_orderby(
    database: Database,
    sql_expression: str,
    expected_sql_fragment: str,
) -> None:
    """
    Order a query by an ad-hoc SQL metric and assert the caller's orderby
    dicts are left untouched.

    The processed (Jinja-rendered, sqlglot-normalized) expression must not be
    written back into the shared dict, which would change the cache key of a
    rehydrated query context (see issue #37114). ``expected_sql_fragment`` is
    matched against the whitespace-stripped SQL, as sqlglot may normalize the
    output slightly.
    """
    from superset.connectors.sqla.models import SqlaTable, TableColumn

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[TableColumn(column_name="a", type="INTEGER")],
    )

    adhoc_metric: AdhocMetric = {
        "expressionType": "SQL",
        "sqlExpression": sql_expression,
        "label": "my metric",
        "hasCustomLabel": True,
    }
    orderby: list[OrderBy] = [(copy.deepcopy(adhoc_metric), False)]
    original_orderby = copy.deepcopy(orderby)

    query = table.get_sqla_query(
        metrics=[adhoc_metric],
        orderby=orderby,
        is_timeseries=False,
        row_limit=10,
    )

    with database.get_sqla_engine() as engine:
        sql = str(
            query.sqla_query.compile(
                dialect=engine.dialect, compile_kwargs={"literal_binds": True}
            )
        )

    assert expected_sql_fragment in sql.replace(" ", "")
    assert orderby == original_orderby
    assert cast(AdhocMetric, orderby[0][0])["sqlExpression"] == sql_expression


def test_get_sqla_query_does_not_mutate_adhoc_orderby(database: Database) -> None:
    """
    Test that `get_sqla_query` does not mutate ad-hoc ORDER BY entries.
    """
    _assert_get_sqla_query_does_not_mutate_orderby(
        database,
        "SUM(CASE \r\n      WHEN a > 0\r\n      THEN 1\r\n    END)",
        "ORDERBY",
    )


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
def test_get_sqla_query_does_not_mutate_adhoc_orderby_with_jinja(
    database: Database,
) -> None:
    """
    Test that Jinja in an ad-hoc ORDER BY entry is not rendered back.
    """
    _assert_get_sqla_query_does_not_mutate_orderby(
        database,
        "SUM(CASE WHEN a > {{ 1 + 1 }} THEN 1 END)",
        "a>2",
    )


@pytest.mark.parametrize(
    "time_range",
    ["a : b", "2024-02-01 : 2024-01-01"],
)
def test_get_sqla_query_rejects_a_bad_range_in_a_second_temporal_filter(
    database: Database, time_range: str
) -> None:
    """
    Building the SQL parses every temporal filter, not just the one the query
    context was built from, so a bad range in any of them is a bad request.
    """
    from superset.connectors.sqla.models import SqlaTable, TableColumn
    from superset.exceptions import QueryObjectValidationError

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[
            TableColumn(column_name="a", type="INTEGER"),
            TableColumn(column_name="ds", is_dttm=True, type="TIMESTAMP"),
            TableColumn(column_name="other_ds", is_dttm=True, type="TIMESTAMP"),
        ],
    )

    with pytest.raises(QueryObjectValidationError) as excinfo:
        table.get_sqla_query(
            columns=["a"],
            metrics=[],
            granularity="ds",
            is_timeseries=False,
            row_limit=100,
            filter=[
                # The range the query context is built from, which is parsed
                # and reported on well before this point.
                {
                    "col": "ds",
                    "op": FilterOperator.TEMPORAL_RANGE,
                    "val": "2024-01-01 : 2024-12-31",
                },
                {
                    "col": "other_ds",
                    "op": FilterOperator.TEMPORAL_RANGE,
                    "val": time_range,
                },
            ],
        )

    assert "other_ds" in excinfo.value.message


@pytest.mark.parametrize(
    "filters,message",
    [
        pytest.param(
            [
                {"col": "ds", "val": "2024-01-01 : 2024-12-31"},
                {"col": "other_ds", "val": "a : b"},
            ],
            "Cannot parse time string [a]",
            id="unreadable range in the last temporal filter",
        ),
        pytest.param(
            [
                {"col": "other_ds", "val": "a : b"},
                {"col": "ds", "val": "2024-01-01 : 2024-12-31"},
            ],
            "Cannot parse time string [a]",
            id="unreadable range in an earlier temporal filter",
        ),
        pytest.param(
            [
                {"col": "ds", "val": "2024-01-01 : 2024-12-31"},
                {"col": "other_ds", "val": "2024-02-01 : 2024-01-01"},
            ],
            "From date cannot be larger than to date",
            id="reversed range in the last temporal filter",
        ),
        pytest.param(
            [{"col": "ds", "val": "2024-02-01T00:00:00Z : 2024-01-01"}],
            "From date cannot be larger than to date",
            id="reversed range mixing an offset-aware and an offset-naive bound",
        ),
    ],
)
def test_processing_time_offsets_rejects_a_bad_temporal_range(
    database: Database, filters: list[dict[str, str]], message: str
) -> None:
    """
    A time comparison parses the temporal filters twice, once to find the
    enclosing range and once to shift each of them, and neither is covered by
    the parsing the query context was built from.

    The two ways a range fails arrive as different exceptions, so both have to
    be caught for the answer to be a 400. A range the parser cannot read raises
    ``TimeRangeParseFailError``, which is a marshmallow ``ValidationError``; a
    range whose bounds are the wrong way round raises a bare ``ValueError``.
    Bounds mixing an offset-aware and an offset-naive value are ordered by wall
    clock, so the mixed case is reversed rather than incomparable.
    """
    import pandas as pd

    from superset.common.query_object import QueryObject
    from superset.connectors.sqla.models import SqlaTable, TableColumn
    from superset.exceptions import QueryObjectValidationError

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[
            TableColumn(column_name="a", type="INTEGER"),
            TableColumn(column_name="ds", is_dttm=True, type="TIMESTAMP"),
            TableColumn(column_name="other_ds", is_dttm=True, type="TIMESTAMP"),
        ],
    )
    query_object = QueryObject(
        datasource=table,
        columns=["a"],
        metrics=[],
        is_timeseries=False,
        row_limit=10,
        time_offsets=["1 week ago"],
        from_dttm=datetime(2024, 1, 1),
        to_dttm=datetime(2024, 12, 31),
        filters=[
            {"col": flt["col"], "op": FilterOperator.TEMPORAL_RANGE, "val": flt["val"]}
            for flt in filters
        ],
    )

    with pytest.raises(QueryObjectValidationError) as excinfo:
        # The index column is absent from the frame, which is what sends a
        # relative offset down the branch that shifts every temporal filter.
        table.processing_time_offsets(pd.DataFrame({"a": [1, 2]}), query_object)

    assert message in excinfo.value.message


@pytest.mark.parametrize(
    "offset,message",
    [
        pytest.param(
            "2024-01-01:2024-12-31",
            "Cannot parse time string [2024-01-01:2024-12-31]",
            id="colon without the surrounding spaces",
        ),
        pytest.param(
            "2024-02-01 : 2024-01-01",
            "From date cannot be larger than to date",
            id="reversed bounds",
        ),
    ],
)
@with_feature_flags(DATE_RANGE_TIMESHIFTS_ENABLED=True)
def test_processing_time_offsets_rejects_a_bad_date_range_offset(
    database: Database, offset: str, message: str
) -> None:
    """
    A date-range time offset that cannot be used is a bad request too.

    ``is_valid_date_range`` splits the offset on ``:`` while the range parser
    wants ``" : "``, so an offset written without the spaces passes the check
    and is then sent down this branch, where it cannot be read. That failure is
    a marshmallow ``ValidationError``, which is not a ``ValueError``, while
    reversed bounds fail as a bare ``ValueError``.
    """
    import pandas as pd

    from superset.common.query_object import QueryObject
    from superset.connectors.sqla.models import SqlaTable, TableColumn
    from superset.exceptions import QueryObjectValidationError

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[
            TableColumn(column_name="a", type="INTEGER"),
            TableColumn(column_name="ds", is_dttm=True, type="TIMESTAMP"),
        ],
    )
    query_object = QueryObject(
        datasource=table,
        columns=["a"],
        metrics=[],
        is_timeseries=False,
        row_limit=10,
        time_offsets=[offset],
        from_dttm=datetime(2024, 1, 1),
        to_dttm=datetime(2024, 12, 31),
        filters=[
            {
                "col": "ds",
                "op": FilterOperator.TEMPORAL_RANGE,
                "val": "2024-01-01 : 2024-12-31",
            }
        ],
    )

    with pytest.raises(QueryObjectValidationError) as excinfo:
        table.processing_time_offsets(pd.DataFrame({"a": [1, 2]}), query_object)

    assert message in excinfo.value.message


def test_cache_key_stable_across_query_build(database: Database) -> None:
    """
    Test that `QueryObject.cache_key()` is unchanged by building the query.
    """
    from superset.common.query_object import QueryObject
    from superset.connectors.sqla.models import SqlaTable, TableColumn

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[TableColumn(column_name="a", type="INTEGER")],
    )

    adhoc_metric: AdhocMetric = {
        "expressionType": "SQL",
        "sqlExpression": "SUM(CASE \r\n  WHEN a > 0\r\n  THEN a\r\nEND)",
        "label": "my metric",
        "hasCustomLabel": True,
    }
    query_obj = QueryObject(
        datasource=table,
        columns=[],
        metrics=[adhoc_metric],
        orderby=[(copy.deepcopy(adhoc_metric), False)],
        is_timeseries=False,
        row_limit=10,
    )

    cache_key_before = query_obj.cache_key()
    table.get_query_str_extended(query_obj.to_dict())

    assert query_obj.cache_key() == cache_key_before


def test_process_select_expression_basic(
    mocker: MockerFixture,
    database: Database,
) -> None:
    """
    Test basic SELECT expression processing.
    """
    from superset.connectors.sqla.models import SqlaTable

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
    )

    # Mock _process_sql_expression to return a processed SELECT statement
    mocker.patch.object(
        table,
        "_process_sql_expression",
        return_value="SELECT COUNT(*)",
    )

    result = table._process_select_expression(
        expression="COUNT(*)",
        engine="sqlite",
        schema="",
        template_processor=None,
    )

    assert result == "COUNT(*)"


def test_process_select_expression_with_case_insensitive_select(
    mocker: MockerFixture,
    database: Database,
) -> None:
    """
    Test SELECT expression processing with case-insensitive matching.
    """
    from superset.connectors.sqla.models import SqlaTable

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
    )

    # Mock with lowercase "select"
    mocker.patch.object(
        table,
        "_process_sql_expression",
        return_value="select column_name",
    )

    result = table._process_select_expression(
        expression="column_name",
        engine="sqlite",
        schema="",
        template_processor=None,
    )

    assert result == "column_name"


def test_process_select_expression_complex(
    mocker: MockerFixture,
    database: Database,
) -> None:
    """
    Test SELECT expression with complex expressions.
    """
    from superset.connectors.sqla.models import SqlaTable

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
    )

    complex_select = "CASE WHEN status = 'active' THEN 1 ELSE 0 END"
    mocker.patch.object(
        table,
        "_process_sql_expression",
        return_value=f"SELECT {complex_select}",
    )

    result = table._process_select_expression(
        expression=complex_select,
        engine="sqlite",
        schema="",
        template_processor=None,
    )

    assert result == complex_select


def test_process_select_expression_none(
    mocker: MockerFixture,
    database: Database,
) -> None:
    """
    Test SELECT expression processing with None expression.
    """
    from superset.connectors.sqla.models import SqlaTable

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
    )

    # Mock should return None when input is None
    mocker.patch.object(
        table,
        "_process_sql_expression",
        return_value=None,
    )

    result = table._process_select_expression(
        expression=None,
        engine="sqlite",
        schema="",
        template_processor=None,
    )

    assert result is None


def test_process_select_expression_empty_string(
    mocker: MockerFixture,
    database: Database,
) -> None:
    """
    Test SELECT expression processing with empty string.
    """
    from superset.connectors.sqla.models import SqlaTable

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
    )

    # Mock should return None for empty string
    mocker.patch.object(
        table,
        "_process_sql_expression",
        return_value=None,
    )

    result = table._process_select_expression(
        expression="",
        engine="sqlite",
        schema="",
        template_processor=None,
    )

    assert result is None


def test_process_select_expression_strips_whitespace(
    mocker: MockerFixture,
    database: Database,
) -> None:
    """
    Test that SELECT expression processing strips leading/trailing whitespace.
    """
    from superset.connectors.sqla.models import SqlaTable

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
    )

    # Mock with extra whitespace after SELECT
    mocker.patch.object(
        table,
        "_process_sql_expression",
        return_value="SELECT   column_name   ",
    )

    result = table._process_select_expression(
        expression="column_name",
        engine="sqlite",
        schema="",
        template_processor=None,
    )

    assert result == "column_name"


def test_process_select_expression_with_template_processor(
    mocker: MockerFixture,
    database: Database,
) -> None:
    """
    Test SELECT expression with template processor.
    """
    from unittest.mock import Mock

    from superset.connectors.sqla.models import SqlaTable

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
    )

    template_processor = Mock()

    # Mock the _process_sql_expression to verify it receives the prefixed expression
    mock_process = mocker.patch.object(
        table,
        "_process_sql_expression",
        return_value="SELECT processed_expression",
    )

    result = table._process_select_expression(
        expression="some_expression",
        engine="sqlite",
        schema="",
        template_processor=template_processor,
    )

    # Verify _process_sql_expression was called with SELECT prefix
    mock_process.assert_called_once()
    expression_arg, context_arg = mock_process.call_args.args
    assert expression_arg == "SELECT some_expression"
    assert context_arg.template_processor is template_processor

    assert result == "processed_expression"


def test_process_select_expression_distinct_column(
    mocker: MockerFixture,
    database: Database,
) -> None:
    """
    Test SELECT expression with DISTINCT keyword (e.g., "distinct owners").

    This test ensures that expressions like "distinct owners" used in adhoc
    metrics or columns are properly parsed and validated.
    """
    from superset.connectors.sqla.models import SqlaTable

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
    )

    # Mock _process_sql_expression to return a processed SELECT with DISTINCT
    mocker.patch.object(
        table,
        "_process_sql_expression",
        return_value="SELECT DISTINCT owners",
    )

    result = table._process_select_expression(
        expression="distinct owners",
        engine="sqlite",
        schema="",
        template_processor=None,
    )

    assert result == "DISTINCT owners"


def test_process_select_expression_end_to_end(database: Database) -> None:
    """
    End-to-end test that verifies the regex split works with real sqlglot processing.

    This test does NOT mock _process_sql_expression, allowing the full flow
    through sqlglot parsing and validation to ensure the regex extraction works.
    """
    from superset.connectors.sqla.models import SqlaTable

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
    )

    # Test various real-world expressions
    test_cases = [
        # (input, expected_output)
        ("COUNT(*)", "COUNT(*)"),
        ("DISTINCT owners", "DISTINCT owners"),
        ("column_name", "column_name"),
        (
            "CASE WHEN status = 'active' THEN 1 ELSE 0 END",
            "CASE WHEN status = 'active' THEN 1 ELSE 0 END",
        ),
        ("SUM(amount) / COUNT(*)", "SUM(amount) / COUNT(*)"),
        ("UPPER(name)", "UPPER(name)"),
    ]

    for expression, expected in test_cases:
        result = table._process_select_expression(
            expression=expression,
            engine="sqlite",
            schema="",
            template_processor=None,
        )
        # sqlglot may normalize the SQL slightly, so we check the result exists
        # and doesn't contain the SELECT prefix
        assert result is not None, f"Failed to process: {expression}"
        assert not result.upper().startswith("SELECT"), (
            f"Result still has SELECT prefix: {result}"
        )
        # The result should contain the core expression (case-insensitive check)
        assert expected.replace(" ", "").lower() in result.replace(" ", "").lower(), (
            f"Expected '{expected}' to be in result '{result}' for input '{expression}'"
        )


def test_reapply_query_filters_with_granularity(database: Database) -> None:
    """
    Test that _reapply_query_filters correctly applies filters with granularity.

    When granularity is provided, both time_filters and where_clause_and should
    be combined in the WHERE clause.
    """
    import sqlalchemy as sa

    from superset.connectors.sqla.models import SqlaTable, TableColumn

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="test_table",
        columns=[TableColumn(column_name="value", type="INTEGER")],
    )

    # Create a simple query
    qry = sa.select(sa.column("value"))

    # Create mock filter conditions
    time_filter = sa.column("time_col") >= "2025-01-01"
    where_filter = sa.column("value") > 10

    time_filters = [time_filter]
    where_clause_and = [where_filter]
    having_clause_and: list[ColumnElement] = []

    # Call the method
    result_qry = table._reapply_query_filters(
        qry=qry,
        apply_fetch_values_predicate=False,
        template_processor=None,
        granularity="time_col",
        time_filters=time_filters,
        where_clause_and=where_clause_and,
        having_clause_and=having_clause_and,
    )

    # Compile the query to SQL
    with database.get_sqla_engine() as engine:
        sql = str(
            result_qry.compile(
                dialect=engine.dialect, compile_kwargs={"literal_binds": True}
            )
        )

    # Verify WHERE clause is present
    assert "WHERE" in sql
    # Both filters should be in the query
    assert "time_col" in sql
    assert "value" in sql


def test_reapply_query_filters_without_granularity(database: Database) -> None:
    """
    Test that _reapply_query_filters works correctly without granularity.

    This test verifies the bug fix where time_filters was not initialized
    when granularity is None. The method should handle empty time_filters
    gracefully and only apply where_clause_and.
    """
    import sqlalchemy as sa

    from superset.connectors.sqla.models import SqlaTable, TableColumn

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="test_table",
        columns=[TableColumn(column_name="value", type="INTEGER")],
    )

    # Create a simple query
    qry = sa.select(sa.column("value"))

    # Empty time_filters (as would happen without granularity)
    time_filters: list[ColumnElement] = []
    where_filter = sa.column("value") > 10
    where_clause_and = [where_filter]
    having_clause_and: list[ColumnElement] = []

    # Call the method with granularity=None
    result_qry = table._reapply_query_filters(
        qry=qry,
        apply_fetch_values_predicate=False,
        template_processor=None,
        granularity=None,
        time_filters=time_filters,
        where_clause_and=where_clause_and,
        having_clause_and=having_clause_and,
    )

    # Compile the query to SQL
    with database.get_sqla_engine() as engine:
        sql = str(
            result_qry.compile(
                dialect=engine.dialect, compile_kwargs={"literal_binds": True}
            )
        )

    # Verify WHERE clause is present with the where_filter
    assert "WHERE" in sql
    assert "value" in sql


def test_reapply_query_filters_with_having_clause(database: Database) -> None:
    """
    Test that _reapply_query_filters correctly applies HAVING clause.

    HAVING clauses are used for filtering on aggregated metrics.
    """
    import sqlalchemy as sa

    from superset.connectors.sqla.models import SqlaTable, TableColumn

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="test_table",
        columns=[TableColumn(column_name="value", type="INTEGER")],
    )

    # Create a query with GROUP BY
    qry = sa.select(sa.column("category"), sa.func.sum(sa.column("value"))).group_by(
        sa.column("category")
    )

    # Create HAVING condition
    having_filter = sa.func.sum(sa.column("value")) > 100
    having_clause_and = [having_filter]

    # Call the method
    result_qry = table._reapply_query_filters(
        qry=qry,
        apply_fetch_values_predicate=False,
        template_processor=None,
        granularity=None,
        time_filters=[],
        where_clause_and=[],
        having_clause_and=having_clause_and,
    )

    # Compile the query to SQL
    with database.get_sqla_engine() as engine:
        sql = str(
            result_qry.compile(
                dialect=engine.dialect, compile_kwargs={"literal_binds": True}
            )
        )

    # Verify HAVING clause is present
    assert "HAVING" in sql
    assert "sum" in sql.lower()


def test_reapply_query_filters_with_fetch_values_predicate(database: Database) -> None:
    """
    Test that _reapply_query_filters applies fetch_values_predicate when enabled.

    Fetch values predicate is used for filtering specific column values.
    """
    from unittest.mock import Mock

    import sqlalchemy as sa

    from superset.connectors.sqla.models import SqlaTable, TableColumn

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="test_table",
        columns=[TableColumn(column_name="value", type="INTEGER")],
    )

    fetch_predicate = sa.column("value").in_([1, 2, 3])
    table.fetch_values_predicate = True

    mock_template_processor = Mock()
    with patch.object(
        table, "get_fetch_values_predicate", return_value=fetch_predicate
    ):
        # Create a simple query
        qry = sa.select(sa.column("value"))

        result_qry = table._reapply_query_filters(
            qry=qry,
            apply_fetch_values_predicate=True,
            template_processor=mock_template_processor,
            granularity=None,
            time_filters=[],
            where_clause_and=[],
            having_clause_and=[],
        )

        # Compile the query to SQL
        with database.get_sqla_engine() as engine:
            sql = str(
                result_qry.compile(
                    dialect=engine.dialect, compile_kwargs={"literal_binds": True}
                )
            )

        # Verify WHERE clause with IN condition is present
        assert "WHERE" in sql
        assert "IN" in sql


def test_reapply_query_filters_with_empty_filters(database: Database) -> None:
    """
    Test that _reapply_query_filters handles empty filter lists gracefully.

    This is an edge case test to ensure the method doesn't fail when
    all filter lists are empty.
    """
    import sqlalchemy as sa

    from superset.connectors.sqla.models import SqlaTable, TableColumn

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="test_table",
        columns=[TableColumn(column_name="value", type="INTEGER")],
    )

    # Create a simple query
    qry = sa.select(sa.column("value"))

    # All empty filter lists
    time_filters: list[ColumnElement] = []
    where_clause_and: list[ColumnElement] = []
    having_clause_and: list[ColumnElement] = []

    # Call the method with empty filters
    result_qry = table._reapply_query_filters(
        qry=qry,
        apply_fetch_values_predicate=False,
        template_processor=None,
        granularity=None,
        time_filters=time_filters,
        where_clause_and=where_clause_and,
        having_clause_and=having_clause_and,
    )

    # Should not raise an error
    # Compile the query to verify it's valid
    with database.get_sqla_engine() as engine:
        sql = str(
            result_qry.compile(
                dialect=engine.dialect, compile_kwargs={"literal_binds": True}
            )
        )

    # Query should be valid without WHERE or HAVING
    assert "SELECT" in sql
    assert "value" in sql


def test_adhoc_column_to_sqla_with_column_reference(database: Database) -> None:
    """
    Test that adhoc_column_to_sqla properly handles column references
    by looking up the column in metadata instead of quoting and processing through
    SQLGlot.

    This tests the fix for column names with spaces being properly handled
    without going through SQLGlot which could misinterpret "column AS alias" patterns.
    """
    from superset.connectors.sqla.models import SqlaTable, TableColumn

    table = SqlaTable(
        table_name="test_table",
        database=database,
        columns=[
            TableColumn(column_name="Customer Name", type="TEXT"),
        ],
    )

    # Test: Column reference with spaces should be found in metadata
    col_with_spaces: AdhocColumn = {
        "sqlExpression": "Customer Name",
        "label": "Customer Name",
        "isColumnReference": True,
    }

    result, generic_type = table.adhoc_column_to_sqla(col_with_spaces)

    # Should return a valid SQLAlchemy column
    assert result is not None
    # TEXT column should resolve to STRING generic type
    assert generic_type == GenericDataType.STRING
    result_str = str(result)

    # The column name should be present (may or may not be quoted depending on dialect)
    assert "Customer Name" in result_str or '"Customer Name"' in result_str


def test_virtual_dataset_calculated_column_selected_via_templated_adhoc_dimension(
    database: Database,
) -> None:
    """
    Calculated columns on virtual datasets must be resolvable when the column
    reference comes from a templated `sqlExpression` (e.g. using `filter_values`).

    Regression test for cases where selecting a calculated column by name would
    fall back to treating the resolved name as a bare identifier (breaking SQL
    execution because the calculated expression is not present in the virtual
    dataset's FROM subquery).
    """
    from superset.connectors.sqla.models import SqlaTable, TableColumn

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="virtual_t",
        # Non-empty `sql` makes the table a virtual dataset.
        sql="SELECT random_value, category FROM t",
        columns=[
            TableColumn(column_name="random_value", type="INTEGER"),
            TableColumn(column_name="category", type="TEXT"),
            TableColumn(
                column_name="gt_or_lt_50",
                type="TEXT",
                expression=(
                    "CASE WHEN random_value > 50 THEN 'GT 50' ELSE 'LT 50' END"
                ),
            ),
        ],
    )

    class DummyTemplateProcessor:
        def process_template(self, sql_expression: str) -> str:
            # Only resolve the templated column name; leave other expressions
            # (like the calculated column's CASE expression) untouched.
            if "filter_values('aggregation')" in sql_expression:
                return "gt_or_lt_50"
            return sql_expression

    adhoc_col: AdhocColumn = {
        "sqlExpression": (
            "{{ filter_values('aggregation')[0] if "
            "filter_values('aggregation') else \"'Total'\" }}"
        ),
        "label": "breakdown_by",
        "isColumnReference": True,
    }

    result, _ = table.adhoc_column_to_sqla(
        adhoc_col,
        template_processor=cast("BaseTemplateProcessor", DummyTemplateProcessor()),
    )
    assert result is not None

    # The calculated column expression should be inlined (not treated as a bare
    # identifier), so SQL must contain the CASE expression.
    with database.get_sqla_engine() as engine:
        sql = str(
            result.compile(
                dialect=engine.dialect,
                compile_kwargs={"literal_binds": True},
            )
        )

    assert "CASE WHEN" in sql
    assert "random_value" in sql
    assert "'GT 50'" in sql
    assert "'LT 50'" in sql
    assert "gt_or_lt_50" not in sql


def test_adhoc_column_to_sqla_preserves_column_type_for_time_grain(
    database: Database,
) -> None:
    """
    Test that adhoc_column_to_sqla preserves column type info in column references.

    This tests the fix where column references now look up metadata first, preserving
    type information needed for time grain operations. Previously, quoting the column
    name before metadata lookup would cause the column to not be found, resulting in
    NULL type and failing to apply time grain transformations properly.

    The test verifies that:
    1. Column metadata is found by looking up the unquoted column name
    2. The column type (DATE) is preserved when creating the SQLAlchemy column
    3. The get_timestamp_expr method is properly called with the column type info
    """
    from superset.connectors.sqla.models import SqlaTable, TableColumn

    # Create a table with a temporal column
    table = SqlaTable(
        table_name="test_table",
        database=database,
        columns=[
            TableColumn(
                column_name="local_date",
                type="DATE",
                is_dttm=True,
            )
        ],
    )

    # Test with a DATE column reference with time grain
    date_col: AdhocColumn = {
        "sqlExpression": "local_date",
        "label": "local_date",
        "isColumnReference": True,
        "timeGrain": "P1D",  # Daily time grain
        "columnType": "BASE_AXIS",
    }

    # Should not raise ColumnNotFoundException
    result, generic_type = table.adhoc_column_to_sqla(date_col)

    assert result is not None
    # DATE column maps to the TEMPORAL generic type
    assert generic_type == GenericDataType.TEMPORAL
    result_str = str(result)

    # Verify the column name is present (may be quoted depending on dialect)
    assert "local_date" in result_str


def test_adhoc_column_to_sqla_with_temporal_column_types(database: Database) -> None:
    """
    Test that adhoc_column_to_sqla correctly handles different temporal column types.

    This verifies that for different temporal types (DATE, DATETIME, TIMESTAMP),
    the column metadata is properly found and the column type is preserved,
    allowing time grain operations to work correctly.
    """
    from superset.connectors.sqla.models import SqlaTable, TableColumn

    # Test different temporal types
    temporal_types = ["DATE", "DATETIME", "TIMESTAMP"]

    for type_name in temporal_types:
        table = SqlaTable(
            table_name="test_table",
            database=database,
            columns=[
                TableColumn(
                    column_name="time_col",
                    type=type_name,
                    is_dttm=True,
                )
            ],
        )

        time_col: AdhocColumn = {
            "sqlExpression": "time_col",
            "label": "time_col",
            "isColumnReference": True,
            "timeGrain": "P1D",
            "columnType": "BASE_AXIS",
        }

        result, _ = table.adhoc_column_to_sqla(time_col)

        assert result is not None
        result_str = str(result)

        # Verify the column name is present
        assert "time_col" in result_str


def test_get_temporal_column_for_filter() -> None:
    """Test _get_temporal_column_for_filter method with multiple strategies."""
    from superset.common.query_object import QueryObject
    from superset.connectors.sqla.models import SqlaTable
    from superset.utils.core import FilterOperator

    table = SqlaTable()
    # Test Strategy 1: Use column from existing TEMPORAL_RANGE filter
    query_object = QueryObject(
        datasource=table,
        filters=[
            {
                "col": "date_column",
                "op": FilterOperator.TEMPORAL_RANGE,
                "val": "2024-01-01 : 2024-12-31",
            }
        ],
    )
    result = table._get_temporal_column_for_filter(query_object, None)
    assert result == "date_column"

    # Test Strategy 1 with dict column (sqlExpression)
    query_object = QueryObject(
        datasource=table,
        filters=[
            {
                "col": {"label": "custom_date", "sqlExpression": "DATE(created_at)"},
                "op": FilterOperator.TEMPORAL_RANGE,
                "val": "2024-01-01 : 2024-12-31",
            }
        ],
    )
    result = table._get_temporal_column_for_filter(query_object, None)
    assert result == "custom_date"

    # Test Strategy 2: Use explicitly set granularity
    query_object = QueryObject(
        datasource=table,
        granularity="created_at",
        filters=[],
    )
    result = table._get_temporal_column_for_filter(query_object, None)
    assert result == "created_at"

    # Test Strategy 3: Use x_axis_label if it exists
    query_object = QueryObject(
        datasource=table,
        filters=[],
    )
    result = table._get_temporal_column_for_filter(query_object, "timestamp_col")
    assert result == "timestamp_col"

    # Test no temporal column found
    query_object = QueryObject(
        datasource=table,
        filters=[],
    )
    result = table._get_temporal_column_for_filter(query_object, None)
    assert result is None


def test_adhoc_column_with_spaces_generates_quoted_sql(database: Database) -> None:
    """
    Test that column names with spaces are properly quoted in the generated SQL.

    This verifies that even though we look up columns using unquoted names,
    the final SQL still properly quotes column names that need quoting (like those with
    spaces).
    """

    from superset.connectors.sqla.models import SqlaTable, TableColumn

    table = SqlaTable(
        table_name="test_table",
        database=database,
        columns=[
            TableColumn(column_name="Customer Name", type="TEXT"),
            TableColumn(column_name="Order Total", type="NUMERIC"),
        ],
    )

    # Test column reference with spaces
    col_with_spaces: AdhocColumn = {
        "sqlExpression": "Customer Name",
        "label": "Customer Name",
        "isColumnReference": True,
    }

    result, _ = table.adhoc_column_to_sqla(col_with_spaces)

    # Compile the column to SQL to see how it's rendered
    with database.get_sqla_engine() as engine:
        sql = str(
            result.compile(
                dialect=engine.dialect, compile_kwargs={"literal_binds": True}
            )
        )

    # The SQL should quote the column name (SQLite uses double quotes)
    # Column names with spaces MUST be quoted in SQL
    assert '"Customer Name"' in sql, f"Expected quoted column name in SQL: {sql}"

    # Also test that it works in a query context
    col_numeric: AdhocColumn = {
        "sqlExpression": "Order Total",
        "label": "Order Total",
        "isColumnReference": True,
    }

    result_numeric, _ = table.adhoc_column_to_sqla(col_numeric)

    with database.get_sqla_engine() as engine:
        sql_numeric = str(
            result_numeric.compile(
                dialect=engine.dialect, compile_kwargs={"literal_binds": True}
            )
        )

    assert '"Order Total"' in sql_numeric, (
        f"Expected quoted column name in SQL: {sql_numeric}"
    )


def test_adhoc_column_with_spaces_in_full_query(database: Database) -> None:
    """
    Test that column names with spaces work correctly in a full SELECT query.

    This demonstrates that the fix properly handles column names with spaces
    throughout the entire query generation process, with proper quoting in the final
    SQL.
    """
    import sqlalchemy as sa

    from superset.connectors.sqla.models import SqlaTable, TableColumn

    table = SqlaTable(
        table_name="test_table",
        database=database,
        columns=[
            TableColumn(column_name="Customer Name", type="TEXT"),
            TableColumn(column_name="Order Total", type="NUMERIC"),
        ],
    )

    # Create adhoc columns for both columns with spaces
    customer_col: AdhocColumn = {
        "sqlExpression": "Customer Name",
        "label": "Customer Name",
        "isColumnReference": True,
    }

    order_col: AdhocColumn = {
        "sqlExpression": "Order Total",
        "label": "Order Total",
        "isColumnReference": True,
    }

    # Get SQLAlchemy columns
    customer_sqla, _ = table.adhoc_column_to_sqla(customer_col)
    order_sqla, _ = table.adhoc_column_to_sqla(order_col)

    # Build a full query
    tbl = table.get_sqla_table()
    query = sa.select(customer_sqla, order_sqla).select_from(tbl)

    # Compile to SQL
    with database.get_sqla_engine() as engine:
        sql = str(
            query.compile(
                dialect=engine.dialect, compile_kwargs={"literal_binds": True}
            )
        )

    # Verify both column names are quoted in the final SQL
    assert '"Customer Name"' in sql, f"Customer Name not properly quoted in SQL: {sql}"
    assert '"Order Total"' in sql, f"Order Total not properly quoted in SQL: {sql}"

    # Verify SELECT and FROM clauses are present
    assert "SELECT" in sql
    assert "FROM" in sql


def test_orderby_adhoc_column(database: Database) -> None:
    """
    Test that orderby works with adhoc column labels.

    When orderby contains a string that matches the label of an adhoc column
    in the columns list, it should correctly convert to a SQLAlchemy column
    instead of raising QueryObjectValidationError.
    """
    from superset.connectors.sqla.models import SqlaTable, TableColumn

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[
            TableColumn(column_name="a"),
            TableColumn(column_name="b"),
        ],
    )

    # Should not raise QueryObjectValidationError
    result = table.get_sqla_query(
        columns=[
            {"expressionType": "SQL", "label": "custom_col", "sqlExpression": "a + 1"},
            "b",
        ],
        orderby=[("custom_col", False)],  # Order by adhoc column label
        metrics=[],
        extras={},
        filter=[],
        granularity=None,
        is_timeseries=False,
    )
    assert result is not None

    # Verify the SQL contains the expression from the adhoc column
    sql = str(result.sqla_query)
    assert "ORDER BY" in sql.upper()


def test_orderby_adhoc_column_label_takes_precedence_over_saved_metric(
    database: Database,
) -> None:
    """
    Test that orderby by an adhoc column label resolves to the selected column.
    """
    from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn

    table: SqlaTable = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[
            TableColumn(column_name="a"),
            TableColumn(column_name="b"),
        ],
        metrics=[
            SqlMetric(metric_name="custom_col", expression="SUM(a)"),
        ],
    )

    result = table.get_sqla_query(
        columns=[
            {"expressionType": "SQL", "label": "custom_col", "sqlExpression": "a + 1"},
            "b",
        ],
        orderby=[("custom_col", False)],
        metrics=[],
        extras={},
        filter=[],
        granularity=None,
        is_timeseries=False,
    )

    sql = str(result.sqla_query).upper()
    assert "ORDER BY" in sql
    assert "SUM(A)" not in sql


@pytest.mark.parametrize("aggregate", [None, "MEDIAN", ["SUM"], {"op": "SUM"}])
def test_adhoc_metric_to_sqla_invalid_simple_aggregate_raises_validation_error(
    database: Database,
    aggregate: Any,
) -> None:
    """
    Test that malformed SIMPLE adhoc metrics fail with a validation error.
    """
    from superset.connectors.sqla.models import SqlaTable, TableColumn
    from superset.exceptions import QueryObjectValidationError

    table: SqlaTable = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[
            TableColumn(column_name="a"),
        ],
    )
    metric: AdhocMetric = {
        "expressionType": "SIMPLE",
        "column": {"column_name": "a"},
        "label": "Invalid metric",
    }
    if aggregate is not None:
        metric["aggregate"] = aggregate

    with pytest.raises(QueryObjectValidationError):
        table.adhoc_metric_to_sqla(metric, {})


@pytest.mark.parametrize(
    "aggregate,expected_substring",
    [
        ("MEDIAN", "percentile_cont"),
        ("STDDEV_SAMP", "stddev_samp"),
        ("VAR_SAMP", "var_samp"),
    ],
)
def test_adhoc_metric_to_sqla_extended_aggregate_on_supported_engine(
    aggregate: str,
    expected_substring: str,
) -> None:
    """
    MEDIAN/STDDEV_SAMP/VAR_SAMP compile correctly end-to-end on an engine that
    supports them (Postgres), via the same `adhoc_metric_to_sqla` path every
    other aggregate uses -- no pivot-table-specific code involved.
    """
    from superset.connectors.sqla.models import SqlaTable, TableColumn
    from superset.models.core import Database

    pg_database = Database(database_name="pg", sqlalchemy_uri="postgresql://u:p@h/d")
    table = SqlaTable(
        database=pg_database,
        schema=None,
        table_name="t",
        columns=[TableColumn(column_name="sales")],
    )
    metric: AdhocMetric = {
        "expressionType": "SIMPLE",
        "column": {"column_name": "sales"},
        "aggregate": aggregate,
        "label": f"{aggregate} sales",
    }

    sqla_metric = table.adhoc_metric_to_sqla(metric, {})

    assert expected_substring in str(sqla_metric).lower()


def test_adhoc_metric_to_sqla_extended_aggregate_on_unsupported_engine_raises_specific_error(  # noqa: E501
    database: Database,
) -> None:
    """
    A recognized extended aggregate (MEDIAN) that this engine (SQLite, via the
    `database` fixture) has no verified expression for raises a specific
    "not supported on this database" error, distinct from the generic
    "invalid aggregate" error a bogus aggregate name gets -- callers should be
    able to tell "this isn't a real thing" from "this engine can't do it"
    without emitting unverified SQL either way.
    """
    from superset.connectors.sqla.models import SqlaTable, TableColumn
    from superset.exceptions import QueryObjectValidationError

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[TableColumn(column_name="a")],
    )
    metric: AdhocMetric = {
        "expressionType": "SIMPLE",
        "column": {"column_name": "a"},
        "aggregate": "MEDIAN",
        "label": "Median a",
    }

    with pytest.raises(QueryObjectValidationError, match="not supported"):
        table.adhoc_metric_to_sqla(metric, {})


@pytest.mark.parametrize("sql_expression", [None, "", "   "])
def test_adhoc_metric_to_sqla_invalid_sql_expression_raises_validation_error(
    database: Database,
    sql_expression: str | None,
) -> None:
    """
    Test that malformed SQL adhoc metrics fail with a validation error.
    """
    from superset.connectors.sqla.models import SqlaTable, TableColumn
    from superset.exceptions import QueryObjectValidationError

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[
            TableColumn(column_name="a"),
        ],
    )
    metric: AdhocMetric = {
        "expressionType": "SQL",
        "label": "Invalid metric",
    }
    if sql_expression is not None:
        metric["sqlExpression"] = sql_expression

    with pytest.raises(QueryObjectValidationError):
        table.adhoc_metric_to_sqla(metric, {})


def test_get_sqla_query_allows_aggregate_wrapped_custom_sql_metric_with_columns(
    database: Database,
) -> None:
    """
    An aggregate Custom SQL metric builds a grouped query.
    """
    from superset.connectors.sqla.models import SqlaTable, TableColumn

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[
            TableColumn(column_name="lon"),
            TableColumn(column_name="lat"),
            TableColumn(column_name="confirmed"),
            TableColumn(column_name="predicted"),
        ],
    )
    metric: AdhocMetric = {
        "expressionType": "SQL",
        "sqlExpression": "MAX(GREATEST(confirmed, predicted))",
        "label": "weight",
    }

    result = table.get_sqla_query(
        columns=["lon", "lat"],
        metrics=[metric],
        extras={},
        filter=[],
        granularity=None,
        is_timeseries=False,
    )
    assert result is not None


@pytest.mark.parametrize(
    "expression",
    [
        "'WIP'",
        "NULL",
        "(this_week - last_week) / last_week",
    ],
)
def test_get_sqla_query_allows_nonaggregate_custom_sql_metric_with_groupby(
    database: Database,
    expression: str,
) -> None:
    """
    A constant, or an expression over grouped columns only, is valid SQL under a
    GROUP BY, so building the query must not reject it (#46641).
    """
    from superset.connectors.sqla.models import SqlaTable, TableColumn

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[
            TableColumn(column_name="franchise"),
            TableColumn(column_name="this_week"),
            TableColumn(column_name="last_week"),
        ],
    )
    metric: AdhocMetric = {
        "expressionType": "SQL",
        "sqlExpression": expression,
        "label": "m",
    }

    result = table.get_sqla_query(
        columns=["franchise", "this_week", "last_week"],
        metrics=[metric],
        extras={},
        filter=[],
        granularity=None,
        is_timeseries=False,
    )
    assert result is not None


def test_get_sqla_query_allows_nonaggregate_custom_sql_metric_without_dimensions(
    database: Database,
) -> None:
    """
    A dimensionless query (e.g. Big Number) built from a non-aggregate Custom
    SQL metric alone is valid SQL and must not be blocked: there is no
    ``GROUP BY`` for the expression to conflict with.
    """
    from superset.connectors.sqla.models import SqlaTable, TableColumn

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[
            TableColumn(column_name="confirmed"),
            TableColumn(column_name="predicted"),
        ],
    )
    metric: AdhocMetric = {
        "expressionType": "SQL",
        "sqlExpression": "GREATEST(confirmed, predicted)",
        "label": "weight",
    }

    result = table.get_sqla_query(
        metrics=[metric],
        extras={},
        filter=[],
        granularity=None,
        is_timeseries=False,
    )
    assert result is not None


def test_get_sqla_query_allows_jinja_templated_custom_sql_metric_with_columns(
    database: Database,
) -> None:
    """
    A Jinja-templated Custom SQL metric may render to an aggregate at runtime
    and can't be judged statically, so the guard must skip it and let the
    grouped query build normally (#38913).
    """
    from superset.connectors.sqla.models import SqlaTable, TableColumn

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[
            TableColumn(column_name="lon"),
            TableColumn(column_name="lat"),
            TableColumn(column_name="confirmed"),
            TableColumn(column_name="predicted"),
        ],
    )
    metric: AdhocMetric = {
        "expressionType": "SQL",
        "sqlExpression": "{{ 'SUM(confirmed)' }}",
        "label": "weight",
    }

    result = table.get_sqla_query(
        columns=["lon", "lat"],
        metrics=[metric],
        extras={},
        filter=[],
        granularity=None,
        is_timeseries=False,
    )
    assert result is not None

    # Confirm the Jinja templating actually rendered to an aggregate (as
    # opposed to the guard's skip merely letting raw, unrendered Jinja
    # through unchecked).
    with database.get_sqla_engine() as engine:
        sql = str(
            result.sqla_query.compile(
                dialect=engine.dialect,
                compile_kwargs={"literal_binds": True},
            )
        )
    assert "SUM(confirmed)" in sql
    assert "{{" not in sql


def test_get_sqla_query_virtual_dataset_filter_values_drill_to_detail(
    database: Database,
) -> None:
    """
    Regression for #35263: a Jinja-templated virtual dataset that calls
    ``filter_values()`` in its own SQL must see filters sent in the native
    ``{col, op, val}`` format that Drill to Detail/Drill by use, not just
    the ``adhoc_filters`` format used by ordinary chart/explore requests.
    Without this, Jinja-based datasets return zero rows when drilled into,
    even though the parent chart shows data for the selected value.
    """
    from superset.connectors.sqla.models import SqlaTable, TableColumn

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        sql=(
            "SELECT a, b FROM t WHERE 1=1 "
            "{% if filter_values('b') %} "
            "AND b IN {{ filter_values('b') | where_in }} "
            "{% endif %}"
        ),
        columns=[
            TableColumn(column_name="a", type="INTEGER"),
            TableColumn(column_name="b", type="TEXT"),
        ],
    )

    result = table.get_sqla_query(
        columns=["a", "b"],
        metrics=[],
        extras={},
        filter=[{"col": "b", "op": "IN", "val": ["Alice"]}],
        granularity=None,
        is_timeseries=False,
    )
    assert result is not None

    with database.get_sqla_engine() as engine:
        sql = str(
            result.sqla_query.compile(
                dialect=engine.dialect,
                compile_kwargs={"literal_binds": True},
            )
        )

    assert "'Alice'" in sql, (
        "filter_values() should resolve native drill-to-detail-style "
        f"filters inside a virtual dataset's own SQL. Generated SQL: {sql}"
    )

    # The assertion above can pass even when filter_values() itself is
    # broken, because get_sqla_query() independently applies the native
    # filter as an outer WHERE predicate on top of whatever the virtual
    # dataset's own SQL renders to. Pull the virtual dataset's own rendered
    # SQL directly out of the compiled query (rather than re-rendering it
    # via a separately constructed template processor, which would not
    # catch get_sqla_query() failing to forward the filter to the template
    # processor it builds internally) to confirm filter_values() actually
    # resolved the native filter *inside* the templated subquery.
    virtual_table_from = result.sqla_query.get_final_froms()[0]
    rendered_inner_sql = virtual_table_from.element.element.text
    assert "'Alice'" in rendered_inner_sql, (
        "filter_values() should render the native drill-to-detail-style "
        "filter directly into the virtual dataset's own templated SQL, "
        f"not just the outer query. Rendered SQL: {rendered_inner_sql}"
    )


def test_adhoc_metric_normalizes_rendered_sql_once(
    database: Database,
    mocker: MockerFixture,
) -> None:
    from superset.connectors.sqla.models import SqlaTable

    table = SqlaTable(database=database, schema=None, table_name="t")
    normalizer: MagicMock = mocker.patch.object(
        table.db_engine_spec,
        "normalize_custom_sql_metric",
        return_value="SELECT DATE_TRUNC('quarter', a)",
    )
    template_processor: MagicMock = MagicMock()

    def render_unit(expression: str) -> str:
        return expression.replace("{{ unit }}", "QUARTER")

    template_processor.process_template.side_effect = render_unit
    metric: AdhocMetric = {
        "expressionType": "SQL",
        "sqlExpression": "DATE_TRUNC('{{ unit }}', a)",
        "label": "quarter",
    }

    result: ColumnElement = table.adhoc_metric_to_sqla(
        metric,
        {},
        template_processor=template_processor,
    )

    assert "DATE_TRUNC('quarter', a)" in str(result)
    normalizer.assert_called_once_with("SELECT DATE_TRUNC('QUARTER', a)")


def test_processed_orderby_uses_metric_normalizer_once(
    database: Database,
    mocker: MockerFixture,
) -> None:
    from superset.connectors.sqla.models import SqlaTable

    table = SqlaTable(database=database, schema=None, table_name="t")
    normalizer: MagicMock = MagicMock(
        return_value="SELECT 1 ORDER BY DATE_TRUNC('quarter', a)"
    )
    mocker.patch.object(
        table.database.db_engine_spec,
        "normalize_custom_sql_metric",
        normalizer,
    )

    expression: str | None = table._process_metric_orderby_expression(
        expression="DATE_TRUNC('QUARTER', a)",
        engine=database.backend,
        schema="",
        template_processor=None,
    )

    assert expression == "DATE_TRUNC('quarter', a)"
    normalizer.assert_called_once_with("SELECT 1 ORDER BY DATE_TRUNC('QUARTER', a)")


def test_metric_normalization_preserves_post_validation_rls_expression(
    database: Database,
    mocker: MockerFixture,
) -> None:
    from superset.connectors.sqla.models import SqlaTable
    from superset.db_engine_specs.postgres import PostgresEngineSpec

    table = SqlaTable(database=database, schema=None, table_name="t")
    mocker.patch.object(
        table.database.db_engine_spec,
        "normalize_custom_sql_metric",
        PostgresEngineSpec.normalize_custom_sql_metric,
    )
    mocker.patch(
        "superset.models.helpers.validate_adhoc_subquery",
        return_value=(
            "SELECT (SELECT DATE_TRUNC('QUARTER', created_at) FROM orders "
            "WHERE tenant_id = 7)"
        ),
    )

    result = table._process_metric_select_expression(
        expression="(SELECT DATE_TRUNC('QUARTER', created_at) FROM orders)",
        engine="postgresql",
        schema="public",
        template_processor=None,
    )

    assert result is not None
    assert "tenant_id = 7" in result
    assert "DATE_TRUNC('quarter', created_at)" in result


def test_generic_postgresql_expression_does_not_use_metric_normalizer(
    database: Database,
    mocker: MockerFixture,
) -> None:
    from superset.connectors.sqla.models import SqlaTable

    table = SqlaTable(database=database, schema=None, table_name="t")
    normalizer: MagicMock = mocker.patch.object(
        table.database.db_engine_spec,
        "normalize_custom_sql_metric",
    )

    result: str | None = table._process_select_expression(
        expression="created_at -- trailing",
        engine="postgresql",
        schema="public",
        template_processor=None,
    )

    assert result is not None
    assert "/* trailing */" in result
    normalizer.assert_not_called()


def test_extras_where_is_parenthesized(
    database: Database,
) -> None:
    """
    Test that extras.where is wrapped in parentheses when composed with other
    filters.

    Without parentheses, an extras.where containing OR operators combined
    with other filters via AND could produce unexpected evaluation order due
    to SQL operator precedence (AND binds tighter than OR). Wrapping in
    parentheses ensures the expression is treated as a single logical unit.
    """
    from unittest.mock import patch

    from sqlalchemy import text as sa_text

    from superset.connectors.sqla.models import SqlaTable, TableColumn

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[
            TableColumn(column_name="a", type="INTEGER"),
            TableColumn(column_name="b", type="TEXT"),
        ],
    )

    with (
        patch.object(
            table,
            "get_sqla_row_level_filters",
            return_value=[sa_text("(b = 'restricted')")],
        ),
        patch.object(
            table,
            "_process_select_expression",
            return_value="1 = 1 OR 1 = 1",
        ),
    ):
        sqla_query = table.get_sqla_query(
            columns=["a"],
            extras={"where": "1=1 OR 1=1"},
            is_timeseries=False,
            metrics=[],
        )

        with database.get_sqla_engine() as engine:
            sql = str(
                sqla_query.sqla_query.compile(
                    dialect=engine.dialect,
                    compile_kwargs={"literal_binds": True},
                )
            )

        assert "(1 = 1 OR 1 = 1)" in sql, (
            f"extras.where should be wrapped in parentheses. Generated SQL: {sql}"
        )

        assert "b = 'restricted'" in sql, (
            f"Additional filters should be present in query. Generated SQL: {sql}"
        )


def test_extras_having_is_parenthesized(
    database: Database,
) -> None:
    """
    Test that extras.having is wrapped in parentheses when composed with
    other HAVING filters, to ensure correct evaluation order.
    """
    from unittest.mock import patch

    from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[
            TableColumn(column_name="a", type="INTEGER"),
            TableColumn(column_name="b", type="TEXT"),
        ],
        metrics=[
            SqlMetric(metric_name="cnt", expression="COUNT(*)"),
        ],
    )

    with patch.object(
        table,
        "_process_select_expression",
        return_value="COUNT(*) > 0 OR 1 = 1",
    ):
        sqla_query = table.get_sqla_query(
            groupby=["b"],
            metrics=["cnt"],
            extras={"having": "COUNT(*) > 0 OR 1=1"},
            is_timeseries=False,
        )

        with database.get_sqla_engine() as engine:
            sql = str(
                sqla_query.sqla_query.compile(
                    dialect=engine.dialect,
                    compile_kwargs={"literal_binds": True},
                )
            )

        assert "(COUNT(*) > 0 OR 1 = 1)" in sql, (
            f"extras.having should be wrapped in parentheses. Generated SQL: {sql}"
        )


def test_calculated_column_filter_is_parenthesized(
    database: Database,
) -> None:
    """
    Test that calculated column expressions containing OR are wrapped in
    parentheses when used in WHERE filters.

    Without parentheses, a calculated column expression like
    ``status = 'active' OR status = 'pending'`` combined with other filters
    via AND would produce unexpected evaluation order due to SQL operator
    precedence (AND binds tighter than OR), potentially dropping time range
    and other filters. Same class of bug as fixed in PR #38183 for
    extras.where/having, but on the calculated column filter path.
    """
    from superset.connectors.sqla.models import SqlaTable, TableColumn

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[
            TableColumn(column_name="a", type="INTEGER"),
            TableColumn(
                column_name="is_active",
                expression="status = 'active' OR status = 'pending'",
                type="BOOLEAN",
            ),
        ],
    )

    sqla_query = table.get_sqla_query(
        columns=["a"],
        filter=[
            {
                "col": "is_active",
                "op": "IS TRUE",
                "val": None,
            },
        ],
        extras={},
        is_timeseries=False,
        metrics=[],
    )

    with database.get_sqla_engine() as engine:
        sql = str(
            sqla_query.sqla_query.compile(
                dialect=engine.dialect,
                compile_kwargs={"literal_binds": True},
            )
        )

    assert "(status = 'active' OR status = 'pending')" in sql, (
        f"Calculated column expression should be wrapped in parentheses. "
        f"Generated SQL: {sql}"
    )


def test_calculated_column_nested_or_and_is_parenthesized(
    database: Database,
) -> None:
    """
    Test that calculated column expressions with nested OR/AND combinations
    are correctly parenthesized as a single unit in WHERE filters.
    """
    from superset.connectors.sqla.models import SqlaTable, TableColumn

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[
            TableColumn(column_name="a", type="INTEGER"),
            TableColumn(
                column_name="is_target",
                expression=(
                    "(status = 'active' AND region = 'US') "
                    "OR (status = 'pending' AND region = 'EU')"
                ),
                type="BOOLEAN",
            ),
        ],
    )

    sqla_query = table.get_sqla_query(
        columns=["a"],
        filter=[
            {
                "col": "is_target",
                "op": "IS TRUE",
                "val": None,
            },
        ],
        extras={},
        is_timeseries=False,
        metrics=[],
    )

    with database.get_sqla_engine() as engine:
        sql = str(
            sqla_query.sqla_query.compile(
                dialect=engine.dialect,
                compile_kwargs={"literal_binds": True},
            )
        )

    assert (
        "((status = 'active' AND region = 'US') "
        "OR (status = 'pending' AND region = 'EU'))"
    ) in sql, (
        f"Nested OR/AND expression should be wrapped in parentheses. "
        f"Generated SQL: {sql}"
    )


def test_calculated_column_non_boolean_filter_is_parenthesized(
    database: Database,
) -> None:
    """
    Test that non-boolean calculated column expressions are parenthesized
    when used with IN filters.
    """
    from superset.connectors.sqla.models import SqlaTable, TableColumn

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[
            TableColumn(column_name="a", type="INTEGER"),
            TableColumn(
                column_name="full_name",
                expression="first_name || ' ' || last_name",
                type="TEXT",
            ),
        ],
    )

    sqla_query = table.get_sqla_query(
        columns=["a"],
        filter=[
            {
                "col": "full_name",
                "op": "IN",
                "val": ["John Doe", "Jane Doe"],
            },
        ],
        extras={},
        is_timeseries=False,
        metrics=[],
    )

    with database.get_sqla_engine() as engine:
        sql = str(
            sqla_query.sqla_query.compile(
                dialect=engine.dialect,
                compile_kwargs={"literal_binds": True},
            )
        )

    assert "(first_name || ' ' || last_name)" in sql, (
        f"Non-boolean calculated column should be wrapped in parentheses. "
        f"Generated SQL: {sql}"
    )


def test_get_sqla_query_in_filter_preserves_float_precision(
    database: Database,
) -> None:
    """
    Test that mixing integer and float values in an "IN" filter does not
    truncate the float value's decimal precision when the compiled query
    binds parameters (see #33206).
    """
    from superset.connectors.sqla.models import SqlaTable, TableColumn

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[
            TableColumn(column_name="global_sales", type="FLOAT"),
        ],
    )

    sqla_query = table.get_sqla_query(
        columns=["global_sales"],
        filter=[
            {
                "col": "global_sales",
                "op": "IN",
                "val": [33, 29.02],
            },
        ],
        extras={},
        is_timeseries=False,
        metrics=[],
    )

    with database.get_sqla_engine() as engine:
        sql = str(
            sqla_query.sqla_query.compile(
                dialect=engine.dialect,
                compile_kwargs={"literal_binds": True},
            )
        )

    # The decimal value must retain its precision in the compiled SQL,
    # rather than being silently truncated to the integer 29.
    assert "29.02" in sql, (
        f"Expected float value 29.02 to be preserved in the IN clause, "
        f"but it was likely truncated. Generated SQL: {sql}"
    )


def test_get_sqla_query_in_filter_preserves_float_precision_with_null(
    database: Database,
) -> None:
    """
    Test that mixing integer and float values with a NULL in an "IN" filter
    does not truncate the float value's decimal precision, even though this
    triggers the separate `eq_without_none` code path (see #33206).
    """
    from superset.connectors.sqla.models import SqlaTable, TableColumn

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[
            TableColumn(column_name="global_sales", type="FLOAT"),
        ],
    )

    sqla_query = table.get_sqla_query(
        columns=["global_sales"],
        filter=[
            {
                "col": "global_sales",
                "op": "IN",
                "val": [33, 29.02, None],
            },
        ],
        extras={},
        is_timeseries=False,
        metrics=[],
    )

    with database.get_sqla_engine() as engine:
        sql = str(
            sqla_query.sqla_query.compile(
                dialect=engine.dialect,
                compile_kwargs={"literal_binds": True},
            )
        )

    # The decimal value must retain its precision in the compiled SQL,
    # rather than being silently truncated to the integer 29, even when
    # the filter list also contains a NULL value.
    assert "29.02" in sql, (
        f"Expected float value 29.02 to be preserved in the IN clause "
        f"even with a NULL present, but it was likely truncated. "
        f"Generated SQL: {sql}"
    )


@pytest.mark.parametrize(
    "flt",
    [
        pytest.param({"col": "region", "op": "IN"}, id="in-missing-val"),
        pytest.param({"col": "region", "op": "NOT IN"}, id="not-in-missing-val"),
        pytest.param({"col": "region", "op": "IN", "val": None}, id="in-val-none"),
        pytest.param(
            {"col": "region", "op": "NOT IN", "val": None}, id="not-in-val-none"
        ),
    ],
)
def test_get_sqla_query_in_filter_without_value_raises_validation_error(
    database: Database,
    flt: dict[str, Any],
) -> None:
    """
    An IN / NOT IN filter with no value must raise a QueryObjectValidationError
    (surfaced to the client as a 4xx) rather than an AssertionError (a 500).
    The filter must not be silently dropped, as that would widen the results.
    """
    from superset.connectors.sqla.models import SqlaTable, TableColumn
    from superset.exceptions import QueryObjectValidationError

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[
            TableColumn(column_name="region", type="VARCHAR(255)"),
            TableColumn(column_name="created_at", type="TIMESTAMP", is_dttm=True),
        ],
    )

    with pytest.raises(QueryObjectValidationError, match="region"):
        table.get_sqla_query(
            columns=["region"],
            filter=[
                {"col": "created_at", "op": "TEMPORAL_RANGE", "val": "No filter"},
                flt,  # type: ignore[list-item]
            ],
            extras={},
            is_timeseries=False,
            metrics=[],
        )


@pytest.mark.parametrize(
    "flt",
    [
        pytest.param({"col": "ip", "op": "IN"}, id="in-missing-val"),
        pytest.param({"col": "ip", "op": "NOT IN"}, id="not-in-missing-val"),
        pytest.param({"col": "ip", "op": "IN", "val": None}, id="in-val-none"),
        pytest.param({"col": "ip", "op": "NOT IN", "val": None}, id="not-in-val-none"),
    ],
)
def test_get_sqla_query_in_filter_without_value_advanced_data_type(
    mocker: MockerFixture,
    database: Database,
    flt: dict[str, Any],
) -> None:
    """
    With ENABLE_ADVANCED_DATA_TYPES on, an IN / NOT IN filter with no value on an
    advanced-data-type column must raise a QueryObjectValidationError rather than
    passing ``None`` to ``translate_type`` (a TypeError, i.e. a 500).
    """
    from superset.connectors.sqla.models import SqlaTable, TableColumn
    from superset.exceptions import QueryObjectValidationError

    mocker.patch(
        "superset.models.helpers.feature_flag_manager.is_feature_enabled",
        side_effect=lambda feature: feature == "ENABLE_ADVANCED_DATA_TYPES",
    )

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[
            TableColumn(
                column_name="ip",
                type="VARCHAR(255)",
                advanced_data_type="internet_address",
            ),
        ],
    )

    with pytest.raises(QueryObjectValidationError, match="ip"):
        table.get_sqla_query(
            columns=["ip"],
            filter=[flt],  # type: ignore[list-item]
            extras={},
            is_timeseries=False,
            metrics=[],
        )


@pytest.mark.parametrize("op", ["IN", "NOT IN"])
def test_get_sqla_query_in_filter_with_value_builds_query(
    database: Database,
    op: str,
) -> None:
    """
    A valid IN / NOT IN filter keeps building the expected IN clause.
    """
    from superset.connectors.sqla.models import SqlaTable, TableColumn

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[TableColumn(column_name="region", type="VARCHAR(255)")],
    )

    sqla_query = table.get_sqla_query(
        columns=["region"],
        filter=[{"col": "region", "op": op, "val": ["EMEA", "APAC"]}],
        extras={},
        is_timeseries=False,
        metrics=[],
    )

    with database.get_sqla_engine() as engine:
        sql = str(
            sqla_query.sqla_query.compile(
                dialect=engine.dialect,
                compile_kwargs={"literal_binds": True},
            )
        )

    assert f"region {op} ('EMEA', 'APAC')" in sql


def test_multiple_calculated_columns_each_parenthesized(
    database: Database,
) -> None:
    """
    Test that multiple calculated columns used as filters are each
    independently wrapped in parentheses.
    """
    from superset.connectors.sqla.models import SqlaTable, TableColumn

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[
            TableColumn(column_name="a", type="INTEGER"),
            TableColumn(
                column_name="is_active",
                expression="status = 'active' OR status = 'pending'",
                type="BOOLEAN",
            ),
            TableColumn(
                column_name="is_premium",
                expression="tier = 'gold' OR tier = 'platinum'",
                type="BOOLEAN",
            ),
        ],
    )

    sqla_query = table.get_sqla_query(
        columns=["a"],
        filter=[
            {
                "col": "is_active",
                "op": "IS TRUE",
                "val": None,
            },
            {
                "col": "is_premium",
                "op": "IS TRUE",
                "val": None,
            },
        ],
        extras={},
        is_timeseries=False,
        metrics=[],
    )

    with database.get_sqla_engine() as engine:
        sql = str(
            sqla_query.sqla_query.compile(
                dialect=engine.dialect,
                compile_kwargs={"literal_binds": True},
            )
        )

    assert "(status = 'active' OR status = 'pending')" in sql, (
        f"First calculated column should be parenthesized. Generated SQL: {sql}"
    )
    assert "(tier = 'gold' OR tier = 'platinum')" in sql, (
        f"Second calculated column should be parenthesized. Generated SQL: {sql}"
    )


CALC_EXPR = "state = 'CA' OR state = 'NY'"


def _calc_table(database: Database) -> SqlaTable:
    """A table with a boolean/OR calculated column and a ``count`` metric."""
    from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn

    return SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[
            TableColumn(column_name="a", type="INTEGER"),
            TableColumn(
                column_name="is_ca_or_ny",
                expression=CALC_EXPR,
                type="BOOLEAN",
            ),
        ],
        metrics=[SqlMetric(metric_name="count", expression="COUNT(*)")],
    )


def _compile(database: Database, sqla_query: SqlaQuery) -> str:
    with database.get_sqla_engine() as engine:
        return str(
            sqla_query.sqla_query.compile(
                dialect=engine.dialect,
                compile_kwargs={"literal_binds": True},
            )
        )


def test_calculated_column_dimension_is_parenthesized_in_select(
    database: Database,
) -> None:
    """
    A calculated column used as a SELECT dimension is parenthesized, so a bare
    ``OR`` inside the expression cannot leak into surrounding SQL.
    """
    table = _calc_table(database)

    sqla_query = table.get_sqla_query(
        columns=["is_ca_or_ny"],
        metrics=[],
        extras={},
        is_timeseries=False,
    )
    sql = _compile(database, sqla_query)

    assert f"({CALC_EXPR}) AS" in sql, (
        f"Calculated dimension should be parenthesized in SELECT. SQL: {sql}"
    )


def test_physical_column_is_not_parenthesized(
    database: Database,
) -> None:
    """
    Only expression (calculated) columns are wrapped; a physical column must be
    emitted unchanged, with no ``(col)``. Guards against a future hoist of the
    ``Grouping`` wrap outside the ``if expression:`` branch of the converters.
    """
    table = _calc_table(database)

    sqla_query = table.get_sqla_query(
        columns=["a"],
        metrics=[],
        extras={},
        is_timeseries=False,
    )
    sql = _compile(database, sqla_query)

    assert "a AS a" in sql, f"Physical column should be selected as-is. SQL: {sql}"
    assert "(a)" not in sql, f"Physical column must not be parenthesized. SQL: {sql}"


def test_calculated_column_groupby_is_parenthesized(
    database: Database,
) -> None:
    """
    A calculated column used in GROUP BY is parenthesized.
    """
    table = _calc_table(database)

    sqla_query = table.get_sqla_query(
        groupby=["is_ca_or_ny"],
        metrics=["count"],
        extras={},
        is_timeseries=False,
    )
    sql = _compile(database, sqla_query)

    group_by = sql.split("GROUP BY", 1)[1]
    assert f"({CALC_EXPR})" in group_by, (
        f"Calculated column should be parenthesized in GROUP BY. SQL: {sql}"
    )


def test_calculated_column_orderby_parenthesized_with_alias_allowed(
    database: Database,
) -> None:
    """
    With ``allows_alias_in_orderby`` (default), the calculated column stays a
    ``Label`` in ORDER BY; both the SELECT projection and the ORDER BY carry the
    parenthesized expression.
    """
    table = _calc_table(database)

    sqla_query = table.get_sqla_query(
        groupby=["is_ca_or_ny"],
        metrics=["count"],
        orderby=[("is_ca_or_ny", False)],
        extras={},
        is_timeseries=False,
    )
    sql = _compile(database, sqla_query)

    assert f"({CALC_EXPR}) AS is_ca_or_ny" in sql, (
        f"Calculated dimension should be parenthesized in SELECT. SQL: {sql}"
    )
    order_by = sql.split("ORDER BY", 1)[1]
    assert f"({CALC_EXPR})" in order_by, (
        f"ORDER BY should carry the parenthesized expression. SQL: {sql}"
    )


def test_calculated_column_orderby_is_parenthesized_raw_expression(
    database: Database,
    mocker: MockerFixture,
) -> None:
    """
    When the engine does not allow aliases in ORDER BY, the raw calculated
    expression is emitted there and must be parenthesized.
    """
    table = _calc_table(database)
    mocker.patch.object(table.db_engine_spec, "allows_alias_in_orderby", False)

    sqla_query = table.get_sqla_query(
        groupby=["is_ca_or_ny"],
        metrics=["count"],
        orderby=[("is_ca_or_ny", False)],
        extras={},
        is_timeseries=False,
    )
    sql = _compile(database, sqla_query)

    order_by = sql.split("ORDER BY", 1)[1]
    assert f"({CALC_EXPR})" in order_by, (
        f"Raw calculated expression in ORDER BY should be parenthesized. SQL: {sql}"
    )


def test_calculated_column_orderby_parenthesized_without_alias_in_select(
    database: Database,
    mocker: MockerFixture,
) -> None:
    """
    On engines where ``get_allows_alias_in_select`` is False, the calculated
    column is emitted as a bare ``Grouping`` (no ``Label``) and must still be
    parenthesized in both SELECT and ORDER BY.
    """
    table = _calc_table(database)
    mocker.patch.object(
        table.db_engine_spec, "get_allows_alias_in_select", return_value=False
    )

    sqla_query = table.get_sqla_query(
        groupby=["is_ca_or_ny"],
        metrics=["count"],
        orderby=[("is_ca_or_ny", False)],
        extras={},
        is_timeseries=False,
    )
    sql = _compile(database, sqla_query)

    assert f"({CALC_EXPR})" in sql, (
        f"Bare-Grouping calculated column should be parenthesized. SQL: {sql}"
    )
    assert f"({CALC_EXPR}) AS is_ca_or_ny" not in sql, (
        f"No SELECT alias expected when aliases are disabled. SQL: {sql}"
    )
    order_by = sql.split("ORDER BY", 1)[1]
    assert f"({CALC_EXPR})" in order_by, (
        f"ORDER BY should carry the parenthesized expression. SQL: {sql}"
    )


def test_calculated_column_series_limit_join_on_is_parenthesized(
    database: Database,
) -> None:
    """
    Correctness regression: when a boolean/OR calculated column is a series
    (top-N) dimension, the series-limit JOIN ON predicate is
    ``(<expr>) = <inner col>``.  Without the parentheses it mis-parses as
    ``state = 'CA' OR state = 'NY' = <inner col>`` -> ``state = 'CA' OR
    (state = 'NY' = <inner col>)``, which changes the join membership.
    """
    table = _calc_table(database)

    sqla_query = table.get_sqla_query(
        groupby=["is_ca_or_ny"],
        metrics=["count"],
        series_columns=["is_ca_or_ny"],
        series_limit=10,
        extras={},
        is_timeseries=False,
    )
    sql = _compile(database, sqla_query)

    # The main join is a plain equality against the ranking subquery; the
    # calculated expression must stay parenthesized.
    assert f"({CALC_EXPR}) = series_limit.is_ca_or_ny__" in sql, (
        f"Series-limit JOIN ON should compare the parenthesized expression. SQL: {sql}"
    )
    # The bare (mis-parsing) form must be absent.
    assert "OR state = 'NY' = is_ca_or_ny__" not in sql, (
        f"Series-limit JOIN ON must not emit the bare, mis-parsing form. SQL: {sql}"
    )


def test_series_limit_others_with_shortened_series_label(
    database: Database,
    mocker: MockerFixture,
) -> None:
    """
    "Group remaining as Others" finds the series column of the limit subquery
    when the engine shortens its label, as Oracle before 12.2 does past 30 bytes.
    """
    from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn

    column_name = "c" * 29
    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[TableColumn(column_name=column_name, type="INTEGER")],
        metrics=[SqlMetric(metric_name="count", expression="COUNT(*)")],
    )
    mocker.patch.object(
        table.db_engine_spec,
        "make_label_compatible",
        side_effect=lambda label, _database=None: (
            f"short_{len(label)}" if len(label) > 30 else label
        ),
    )

    sqla_query = table.get_sqla_query(
        groupby=[column_name],
        metrics=["count"],
        series_columns=[column_name],
        series_limit=10,
        group_others_when_limit_reached=True,
        extras={},
        is_timeseries=False,
    )
    sql = _compile(database, sqla_query)

    assert "AS short_31" in sql


def _series_limit_null_table(database: Database) -> SqlaTable:
    from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn

    return SqlaTable(
        database=database,
        schema=None,
        table_name="series_limit_null_t",
        columns=[TableColumn(column_name="category", type="TEXT")],
        metrics=[SqlMetric(metric_name="count", expression="COUNT(*)")],
    )


def _run_series_limit_query(
    database: Database, *, group_others: bool, series_limit: int
) -> set[tuple[Any, int]]:
    """Execute the generated series-limit SQL against real rows in SQLite.

    The NULL group is the largest (5 rows), then "A" (3), then "B" (1).
    """
    import sqlite3

    table = _series_limit_null_table(database)
    sqla_query = table.get_sqla_query(
        groupby=["category"],
        metrics=["count"],
        series_columns=["category"],
        series_limit=series_limit,
        group_others_when_limit_reached=group_others,
        extras={},
        is_timeseries=False,
    )
    sql = _compile(database, sqla_query)

    connection = sqlite3.connect(":memory:")
    connection.execute("CREATE TABLE series_limit_null_t (category TEXT)")
    connection.executemany(
        "INSERT INTO series_limit_null_t VALUES (?)",
        [(None,)] * 5 + [("A",)] * 3 + [("B",)],
    )
    return set(connection.execute(sql).fetchall())


def test_series_limit_keeps_null_group_in_top_series(database: Database) -> None:
    """
    The NULL group ranks first, so a series limit of 2 must return it
    alongside "A". Joining the ranking subquery with plain ``=`` can never
    match NULL, so the largest series silently disappeared from the chart.
    """
    assert _run_series_limit_query(database, group_others=False, series_limit=2) == {
        (None, 5),
        ("A", 3),
    }


def test_series_limit_others_keeps_null_group_out_of_others(
    database: Database,
) -> None:
    """
    With "Group remaining as Others", the top-ranked NULL group keeps its
    own series and only "B" folds into "Others". Checking whether the
    joined ranking column IS NOT NULL mislabels the matched NULL group as
    "Others" and merges it with the genuinely remaining series.
    """
    assert _run_series_limit_query(database, group_others=True, series_limit=2) == {
        (None, 5),
        ("A", 3),
        ("Others", 1),
    }


def test_series_limit_others_keeps_top_null_group_with_limit_one(
    database: Database,
) -> None:
    """
    When the limit is 1, only the NULL group is a top series, so "A" and
    "B" fold into "Others" while the NULL group stays separate.
    """
    assert _run_series_limit_query(database, group_others=True, series_limit=1) == {
        (None, 5),
        ("Others", 4),
    }


def test_series_limit_join_keeps_plain_equality(database: Database) -> None:
    """
    The ranking subquery must not be joined with IS NOT DISTINCT FROM:
    PostgreSQL cannot hash or merge join on it, so every series-limit query
    would nested-loop over the whole table, and Redshift does not support
    it at all. The main join stays a plain equality (hashable everywhere);
    NULL-containing top series are matched by a second join restricted to
    tuples that contain a NULL, using the portable ``= OR both IS NULL``
    form.
    """
    table = _series_limit_null_table(database)
    sqla_query = table.get_sqla_query(
        groupby=["category"],
        metrics=["count"],
        series_columns=["category"],
        series_limit=10,
        extras={},
        is_timeseries=False,
    )
    sql = _compile(database, sqla_query)

    assert "IS NOT DISTINCT FROM" not in sql.upper(), sql
    assert "category = series_limit.category__" in sql, sql
    assert "AS series_limit_null ON" in sql, sql
    assert "series_limit_null.superset_series_limit_has_null__" in sql, sql
    assert "category IS NULL" in sql, sql
    assert "series_limit_null.category__ IS NULL" in sql, sql
    # The has-NULL flag is wrapped in MAX() so it is an aggregate: a bare
    # expression over the group-by expressions is rejected by MySQL under
    # ONLY_FULL_GROUP_BY.
    assert "max(CASE WHEN (category IS NULL) THEN 1 ELSE 0 END)" in sql, sql
    # Series columns break metric ties at the cutoff, so both joins of the
    # ranking subquery pick the same winners among tied series.
    assert "ORDER BY mme_inner__ DESC, category__" in sql, sql

    # The same query must compile for the MySQL dialect, MAX() included.
    from sqlalchemy.dialects import mysql

    mysql_sql = str(
        sqla_query.sqla_query.compile(
            dialect=mysql.dialect(), compile_kwargs={"literal_binds": True}
        )
    )
    assert "max(CASE WHEN (category IS NULL) THEN 1 ELSE 0 END)" in mysql_sql, mysql_sql
    assert "ORDER BY mme_inner__ DESC, category__" in mysql_sql, mysql_sql


def test_series_limit_null_join_can_be_disabled_by_engine_spec(
    database: Database,
    mocker: MockerFixture,
) -> None:
    """
    Engines whose joins only accept plain equalities (Druid) opt out of the
    NULL-safe second join via ``supports_series_limit_null_join``. The query
    then keeps the single plain-equality join -- no second join, no marker
    or has-NULL columns -- and a NULL-containing top series folds into
    "Others" as it did before the second join existed.
    """
    import sqlite3

    table = _series_limit_null_table(database)
    mocker.patch.object(table.db_engine_spec, "supports_series_limit_null_join", False)

    for group_others in (False, True):
        sqla_query = table.get_sqla_query(
            groupby=["category"],
            metrics=["count"],
            series_columns=["category"],
            series_limit=2,
            group_others_when_limit_reached=group_others,
            extras={},
            is_timeseries=False,
        )
        sql = _compile(database, sqla_query)

        assert sql.count(" JOIN ") == 1, sql
        assert "category = series_limit.category__" in sql, sql
        assert "AS series_limit_null" not in sql, sql
        assert "superset_series_limit_has_null__" not in sql, sql
        assert "superset_series_limit_match__" not in sql, sql
        # LEFT JOIN only when grouping others, INNER JOIN otherwise.
        assert ("LEFT OUTER JOIN" in sql) is group_others, sql

        if group_others:
            connection = sqlite3.connect(":memory:")
            connection.execute("CREATE TABLE series_limit_null_t (category TEXT)")
            connection.executemany(
                "INSERT INTO series_limit_null_t VALUES (?)",
                [(None,)] * 5 + [("A",)] * 3 + [("B",)],
            )
            # The NULL group ranks first but cannot match the plain
            # equality join, so it folds into "Others" with "B".
            assert set(connection.execute(sql).fetchall()) == {
                ("A", 3),
                ("Others", 6),
            }, sql


def test_series_limit_multi_dimension_null_groups(database: Database) -> None:
    """
    With two series dimensions, a top series may contain a NULL in either
    dimension. Only the exact top tuples are kept: (None, "C") shares its
    NULL dimension with the top (None, "A") but is not itself a top series,
    so it must still fold into "Others".
    """
    import sqlite3

    from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="series_limit_null_t",
        columns=[
            TableColumn(column_name="category", type="TEXT"),
            TableColumn(column_name="subcategory", type="TEXT"),
        ],
        metrics=[SqlMetric(metric_name="count", expression="COUNT(*)")],
    )
    rows = [(None, "A")] * 5 + [("B", None)] * 3 + [(None, "C"), ("D", "E")]

    for group_others, expected in (
        (False, {(None, "A", 5), ("B", None, 3)}),
        (True, {(None, "A", 5), ("B", None, 3), ("Others", "Others", 2)}),
    ):
        sqla_query = table.get_sqla_query(
            groupby=["category", "subcategory"],
            metrics=["count"],
            series_columns=["category", "subcategory"],
            series_limit=2,
            group_others_when_limit_reached=group_others,
            extras={},
            is_timeseries=False,
        )
        sql = _compile(database, sqla_query)
        connection = sqlite3.connect(":memory:")
        connection.execute(
            "CREATE TABLE series_limit_null_t (category TEXT, subcategory TEXT)"
        )
        connection.executemany("INSERT INTO series_limit_null_t VALUES (?, ?)", rows)
        assert set(connection.execute(sql).fetchall()) == expected, sql


def test_top_groups_predicate_matches_null_group(database: Database) -> None:
    """
    The prequery path (engines without joins/subqueries) builds the top
    groups predicate from the prequery result. A NULL group in that result
    must become ``IS NULL``; comparing against a null/NaN value with ``=``
    never matches, dropping the group the same way.
    """
    import pandas as pd

    from superset.connectors.sqla.models import TableColumn

    table = _series_limit_null_table(database)
    category_col = next(
        column for column in table.columns if column.column_name == "category"
    )
    assert isinstance(category_col, TableColumn)
    gby_obj = table.convert_tbl_column_to_sqla_col(tbl_column=category_col)

    for null_value in (None, float("nan")):
        df = pd.DataFrame({"category": [null_value, "A"]}, dtype=object)
        predicate = table._get_top_groups(
            df,
            ["category"],
            {"category": gby_obj},
            {"category": category_col},
        )
        with database.get_sqla_engine() as engine:
            sql = str(
                predicate.compile(
                    dialect=engine.dialect,
                    compile_kwargs={"literal_binds": True},
                )
            )
        assert "category IS NULL" in sql, sql
        assert "category = 'A'" in sql, sql


def test_top_groups_predicate_matches_null_temporal_group(
    database: Database,
) -> None:
    """
    A NULL in a temporal column comes back from the prequery as ``pd.NaT``,
    which is neither None nor a float NaN. It must still become ``IS NULL``
    in the top groups predicate rather than a ``= ?`` comparison that never
    matches.
    """
    import pandas as pd

    from superset.connectors.sqla.models import TableColumn

    table = _series_limit_null_table(database)
    category_col = next(
        column for column in table.columns if column.column_name == "category"
    )
    assert isinstance(category_col, TableColumn)
    gby_obj = table.convert_tbl_column_to_sqla_col(tbl_column=category_col)

    df = pd.DataFrame({"category": pd.to_datetime([None, "2024-01-01"])})
    predicate = table._get_top_groups(
        df,
        ["category"],
        {"category": gby_obj},
        {"category": category_col},
    )
    with database.get_sqla_engine() as engine:
        sql = str(predicate.compile(dialect=engine.dialect))
    assert "category IS NULL" in sql, sql


def test_calculated_column_top_groups_predicate_is_parenthesized(
    database: Database,
) -> None:
    """
    Correctness regression for the series top-N prequery predicate built by
    ``_get_top_groups`` (``<groupby expr> == value``).  The calculated column
    expression must be parenthesized so ``(<expr>) = <value>`` is produced.
    """
    import pandas as pd

    from superset.connectors.sqla.models import TableColumn

    table = _calc_table(database)
    calc_col = next(c for c in table.columns if c.column_name == "is_ca_or_ny")
    assert isinstance(calc_col, TableColumn)

    gby_obj = table.convert_tbl_column_to_sqla_col(tbl_column=calc_col)
    df = pd.DataFrame({"is_ca_or_ny": [1]})

    predicate = table._get_top_groups(
        df,
        ["is_ca_or_ny"],
        {"is_ca_or_ny": gby_obj},
        {"is_ca_or_ny": calc_col},
    )

    with database.get_sqla_engine() as engine:
        sql = str(
            predicate.compile(
                dialect=engine.dialect,
                compile_kwargs={"literal_binds": True},
            )
        )

    assert f"({CALC_EXPR}) = 1" in sql, (
        f"Top-N prequery predicate should be parenthesized. SQL: {sql}"
    )
    assert "OR state = 'NY' = 1" not in sql, (
        f"Top-N prequery predicate must not emit the bare form. SQL: {sql}"
    )


def test_calculated_column_reference_adhoc_filter_single_parenthesized(
    database: Database,
) -> None:
    """
    A WHERE filter whose ``col`` is an adhoc column referencing a saved
    calculated column (``isColumnReference=True``) is parenthesized exactly
    once: the converter wraps it and the filter loop's ``_is_parenthesized``
    guard prevents a redundant second ``Grouping`` (``((...))``).
    """
    table = _calc_table(database)

    sqla_query = table.get_sqla_query(
        columns=["a"],
        filter=[
            {
                "col": {
                    "label": "is_ca_or_ny",
                    "sqlExpression": "is_ca_or_ny",
                    "isColumnReference": True,
                },
                "op": "==",
                "val": 1,
            },
        ],
        metrics=[],
        extras={},
        is_timeseries=False,
    )
    sql = _compile(database, sqla_query)

    assert f"({CALC_EXPR}) = 1" in sql, (
        f"Adhoc calc-column-reference filter should be parenthesized. SQL: {sql}"
    )
    assert f"(({CALC_EXPR}))" not in sql, (
        f"Adhoc calc-column-reference filter must not be double-wrapped. SQL: {sql}"
    )


def test_calculated_column_adhoc_expression_filter_by_label_is_parenthesized(
    database: Database,
) -> None:
    """
    A bare adhoc SQL-expression column (containing ``OR``, not a column
    reference) that is selected as a dimension and then filtered by its
    *label* must be parenthesized in the WHERE clause. Here ``flt_col`` is a
    label string rather than an adhoc dict, so the wrap is gated on whether
    ``sqla_col`` itself came from an adhoc expression, not on
    ``is_adhoc_column(flt_col)``.
    """
    table = _calc_table(database)
    adhoc_col: Any = {
        "label": "or_expr",
        "sqlExpression": CALC_EXPR,
    }

    sqla_query = table.get_sqla_query(
        columns=[adhoc_col],
        filter=[{"col": "or_expr", "op": "==", "val": 1}],
        metrics=[],
        extras={},
        is_timeseries=False,
    )
    sql = _compile(database, sqla_query)

    where = sql.split("WHERE", 1)[1]
    assert f"({CALC_EXPR}) = 1" in where, (
        f"Adhoc expression filtered by label should be parenthesized. SQL: {sql}"
    )
    assert "OR state = 'NY' = 1" not in where, (
        f"Adhoc expression filtered by label must not emit the bare form. SQL: {sql}"
    )


def test_calculated_column_query_dimension_is_parenthesized(
    database: Database,
) -> None:
    """
    SQL Lab virtual datasets (``superset.models.sql_lab.Query``) inherit
    ``ExploreMixin.convert_tbl_column_to_sqla_col``; a calculated column
    resolved through that path is parenthesized (edit #1 blast radius).
    """
    from superset.connectors.sqla.models import TableColumn
    from superset.models.sql_lab import Query

    query = Query(database=database, sql="SELECT state FROM t")
    calc_col = TableColumn(
        column_name="is_ca_or_ny",
        expression=CALC_EXPR,
        type="BOOLEAN",
    )

    col = query.convert_tbl_column_to_sqla_col(tbl_column=calc_col)

    with database.get_sqla_engine() as engine:
        sql = str(
            col.compile(
                dialect=engine.dialect,
                compile_kwargs={"literal_binds": True},
            )
        )

    assert f"({CALC_EXPR})" in sql, (
        f"Query (SQL Lab) calculated column should be parenthesized. SQL: {sql}"
    )


def test_calculated_column_with_trailing_comment_closes_paren_on_new_line(
    database: Database,
) -> None:
    """
    A calculated column whose expression ends in a single-line comment must not
    have ``Grouping``'s closing paren swallowed by that comment. The paren is
    emitted on a new line so the SQL stays valid (``(expr -- c\\n)``).
    """
    from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[
            TableColumn(column_name="a", type="INTEGER"),
            TableColumn(
                column_name="is_ca_or_ny",
                expression=f"{CALC_EXPR} -- coasts",
                type="BOOLEAN",
            ),
        ],
        metrics=[SqlMetric(metric_name="count", expression="COUNT(*)")],
    )

    sqla_query = table.get_sqla_query(
        columns=["is_ca_or_ny"],
        metrics=[],
        extras={},
        is_timeseries=False,
    )
    sql = _compile(database, sqla_query)

    # The closing paren (and the AS alias) land on the line after the comment,
    # not inside it — otherwise the paren would be commented out.
    assert "-- coasts\n) AS" in sql, (
        f"Closing paren must not be swallowed by the trailing comment. SQL: {sql}"
    )


TEMPORAL_CALC_EXPR = "a + b"


def _temporal_calc_table(
    database: Database, expression: str = TEMPORAL_CALC_EXPR
) -> SqlaTable:
    """A table whose temporal column is calculated from an expression."""
    from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn

    return SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[
            TableColumn(column_name="a", type="INTEGER"),
            TableColumn(
                column_name="ds_calc",
                expression=expression,
                type="TIMESTAMP",
                is_dttm=True,
            ),
        ],
        metrics=[SqlMetric(metric_name="count", expression="COUNT(*)")],
    )


def test_calculated_temporal_column_time_range_filter_with_grain_is_parenthesized(
    database: Database,
) -> None:
    """
    With a time grain, the time-range filter resolves a calculated temporal
    column through ``TableColumn.get_timestamp_expression``; the expression is
    parenthesized there too, so it can't mix with the grain template.
    """
    table = _temporal_calc_table(database)
    time_col = table.get_column("ds_calc")
    assert time_col is not None

    time_filter = table.get_time_filter(
        time_col=time_col,
        start_dttm=datetime(2024, 1, 1),
        end_dttm=datetime(2024, 2, 1),
        time_grain="P1D",
    )
    assert time_filter is not None

    with database.get_sqla_engine() as engine:
        sql = str(
            time_filter.compile(
                dialect=engine.dialect,
                compile_kwargs={"literal_binds": True},
            )
        )

    assert f"({TEMPORAL_CALC_EXPR})" in sql, (
        f"Time-range filter should parenthesize the expression. SQL: {sql}"
    )


def test_calculated_temporal_column_grain_filter_is_parenthesized(
    database: Database,
) -> None:
    """
    A temporal-range filter with a ``grain`` on a calculated temporal column
    (the ``filter_grain`` path in ``get_sqla_query``) and the time-grain
    SELECT expression both parenthesize the expression.
    """
    table = _temporal_calc_table(database)

    sqla_query = table.get_sqla_query(
        columns=[],
        metrics=["count"],
        granularity="ds_calc",
        from_dttm=datetime(2024, 1, 1),
        to_dttm=datetime(2024, 2, 1),
        filter=[
            {
                "col": "ds_calc",
                "op": "TEMPORAL_RANGE",
                "val": "2024-01-01 : 2024-02-01",
                "grain": "P1D",
            }
        ],
        extras={"time_grain_sqla": "P1D"},
        is_timeseries=True,
    )
    sql = _compile(database, sqla_query)

    select, where = sql.split("WHERE", 1)
    assert f"({TEMPORAL_CALC_EXPR})" in select, (
        f"Time-grain SELECT expression should be parenthesized. SQL: {sql}"
    )
    assert f"({TEMPORAL_CALC_EXPR})" in where, (
        f"Grain filter should parenthesize the expression. SQL: {sql}"
    )
    assert f"DATETIME({TEMPORAL_CALC_EXPR}," not in sql, (
        f"Grain template must not embed the bare expression. SQL: {sql}"
    )


def test_calculated_temporal_column_epoch_template_is_parenthesized(
    database: Database,
) -> None:
    """
    An epoch-format calculated temporal column is embedded in the engine's
    epoch template without a grain; it is parenthesized there as well.
    """
    table = _temporal_calc_table(database)
    time_col = table.get_column("ds_calc")
    assert time_col is not None
    time_col.python_date_format = "epoch_s"

    with database.get_sqla_engine() as engine:
        sql = str(
            time_col.get_timestamp_expression(time_grain=None).compile(
                dialect=engine.dialect,
                compile_kwargs={"literal_binds": True},
            )
        )

    assert f"({TEMPORAL_CALC_EXPR})" in sql, (
        f"Epoch template should parenthesize the expression. SQL: {sql}"
    )


def test_calculated_temporal_column_trailing_comment_closes_paren_on_new_line(
    database: Database,
) -> None:
    """
    A calculated temporal column ending in a single-line comment keeps its
    closing paren out of the comment on the time-grain path too.
    """
    table = _temporal_calc_table(database, f"{TEMPORAL_CALC_EXPR} -- shifted")
    time_col = table.get_column("ds_calc")
    assert time_col is not None

    with database.get_sqla_engine() as engine:
        sql = str(
            time_col.get_timestamp_expression(time_grain="P1D").compile(
                dialect=engine.dialect,
                compile_kwargs={"literal_binds": True},
            )
        )

    assert "-- shifted\n)" in sql, (
        f"Closing paren must not be swallowed by the trailing comment. SQL: {sql}"
    )


def test_query_timestamp_expression_is_parenthesized(database: Database) -> None:
    """
    ``ExploreMixin.get_timestamp_expression`` (the SQL Lab ``Query`` path)
    parenthesizes a rendered column expression before the grain template
    embeds it.
    """
    from superset.models.sql_lab import Query

    query = Query(database=database, sql="SELECT a, b FROM t")
    template_processor = MagicMock()
    template_processor.process_template.side_effect = lambda sql, **kwargs: sql

    expr = query.get_timestamp_expression(
        {"column_name": TEMPORAL_CALC_EXPR, "type": "TIMESTAMP"},
        time_grain="P1D",
        template_processor=template_processor,
    )

    with database.get_sqla_engine() as engine:
        sql = str(
            expr.compile(
                dialect=engine.dialect,
                compile_kwargs={"literal_binds": True},
            )
        )

    assert f"({TEMPORAL_CALC_EXPR})" in sql, (
        f"Query timestamp expression should be parenthesized. SQL: {sql}"
    )


@pytest.mark.parametrize("expression", ["ds", "DATE(ds)", "(a + b)"])
def test_calculated_temporal_column_atomic_expression_is_not_regrouped(
    database: Database, expression: str
) -> None:
    """
    A calculated temporal column that is already a single operand (a bare
    column, one function call, or already parenthesized) is embedded in the
    time-grain template as is, without a redundant extra pair of parentheses.
    """
    table = _temporal_calc_table(database, expression)
    time_col = table.get_column("ds_calc")
    assert time_col is not None

    with database.get_sqla_engine() as engine:
        sql = str(
            time_col.get_timestamp_expression(time_grain="P1D").compile(
                dialect=engine.dialect,
                compile_kwargs={"literal_binds": True},
            )
        )

    assert expression in sql, sql
    assert f"(({expression}))" not in sql, sql
    if not expression.startswith("("):
        assert f"({expression})" not in sql, sql


@pytest.mark.parametrize("expression", ["a + b", "CASE WHEN a > 0 THEN a ELSE b END"])
def test_calculated_temporal_column_non_atomic_expression_is_grouped(
    database: Database, expression: str
) -> None:
    """
    Anything that isn't provably a single operand (a top-level operator, a
    ``CASE``) is still parenthesized in the time-grain template.
    """
    table = _temporal_calc_table(database, expression)
    time_col = table.get_column("ds_calc")
    assert time_col is not None

    with database.get_sqla_engine() as engine:
        sql = str(
            time_col.get_timestamp_expression(time_grain="P1D").compile(
                dialect=engine.dialect,
                compile_kwargs={"literal_binds": True},
            )
        )

    assert f"({expression})" in sql, sql


@pytest.mark.parametrize("comment", ["-- shifted", "# shifted", "// shifted"])
def test_grouped_literal_column_keeps_closing_paren_out_of_line_comment(
    comment: str,
) -> None:
    """
    Every single-line comment marker (``--``, MySQL's ``#``, Snowflake's
    ``//``) ends the expression on its own line, so the closing paren isn't
    commented out.
    """
    from superset.models.helpers import grouped_literal_column

    sql = str(grouped_literal_column(f"a + b {comment}").compile())
    assert sql == f"(a + b {comment}\n)"


def test_query_timestamp_expression_atomic_is_not_regrouped(
    database: Database,
) -> None:
    """
    ``ExploreMixin.get_timestamp_expression`` leaves a bare column name as is
    rather than wrapping it in parentheses.
    """
    from superset.models.sql_lab import Query

    query = Query(database=database, sql="SELECT a, b FROM t")
    template_processor = MagicMock()
    template_processor.process_template.side_effect = lambda sql, **kwargs: sql

    expr = query.get_timestamp_expression(
        {"column_name": "ds", "type": "TIMESTAMP"},
        time_grain="P1D",
        template_processor=template_processor,
    )

    with database.get_sqla_engine() as engine:
        sql = str(
            expr.compile(
                dialect=engine.dialect,
                compile_kwargs={"literal_binds": True},
            )
        )

    assert "(ds)" not in sql, sql
    assert "ds" in sql, sql


def _run_probe(
    database: Database,
    type_probe_needs_row: bool = False,
) -> str:
    """
    Run adhoc_column_to_sqla with a mocked get_columns_description and
    return the SQL that was passed to it.

    ``type_probe_needs_row`` is patched onto the database's real engine spec
    class so every other method keeps working normally.
    """
    from unittest.mock import patch

    from superset.connectors.sqla.models import SqlaTable, TableColumn

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[TableColumn(column_name="a", type="INTEGER")],
    )

    adhoc_col: AdhocColumn = {
        "sqlExpression": "round(a / 50) * 50 / 1000",
        "label": "Duration",
        "columnType": "BASE_AXIS",
        "timeGrain": "P1D",
    }
    captured: list[str] = []

    def fake_get_columns_description(
        db: object,
        catalog: object,
        schema: object,
        sql: str,
    ) -> list[dict[str, object]]:
        captured.append(sql)
        return [
            {
                "column_name": "Duration",
                "name": "Duration",
                "type": "FLOAT",
                "is_dttm": False,
            }
        ]

    spec_cls = database.db_engine_spec
    with (
        patch(
            "superset.connectors.sqla.models.get_columns_description",
            side_effect=fake_get_columns_description,
        ),
        patch.object(spec_cls, "type_probe_needs_row", type_probe_needs_row),
    ):
        result, _ = table.adhoc_column_to_sqla(adhoc_col)

    assert result is not None
    assert len(captured) == 1, "Expected exactly one type-probe query"
    return captured[0]


def test_adhoc_column_type_probe_uses_where_false(database: Database) -> None:
    """
    Most engines populate cursor.description from query-plan metadata, so the
    probe uses WHERE FALSE — zero rows read, no table scan.

    SQLAlchemy renders sa.false() differently per dialect:
      - Most databases:  WHERE false
      - SQLite:          WHERE 0 = 1
    """
    probe_sql = _run_probe(database, type_probe_needs_row=False).lower()

    always_false_patterns = ("where false", "where 0 = 1")
    assert any(p in probe_sql for p in always_false_patterns), (
        f"Probe query should use a WHERE false condition to avoid scanning the "
        f"table, but got: {probe_sql}"
    )
    assert "limit" not in probe_sql, (
        f"WHERE false probe must not contain LIMIT, but got: {probe_sql}"
    )


def test_adhoc_column_type_probe_propagates_db_error(database: Database) -> None:
    """
    A real DB/connectivity failure during the type-probe (surfaced by
    get_columns_description as a SupersetGenericDBErrorException) must propagate
    unchanged. It must NOT be relabeled as ColumnNotFoundException, which would
    cause the calling adhoc-filter code in models/helpers.py to silently drop
    the filter as if the column didn't exist.
    """
    from unittest.mock import patch

    from superset.connectors.sqla.models import SqlaTable, TableColumn
    from superset.exceptions import (
        ColumnNotFoundException,
        SupersetGenericDBErrorException,
    )

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[TableColumn(column_name="a", type="INTEGER")],
    )

    adhoc_col: AdhocColumn = {
        "sqlExpression": "round(a / 50) * 50 / 1000",
        "label": "Duration",
        "columnType": "BASE_AXIS",
        "timeGrain": "P1D",
    }

    db_error_message = "SSL error: unexpected eof while reading"

    with patch(
        "superset.connectors.sqla.models.get_columns_description",
        side_effect=SupersetGenericDBErrorException(db_error_message),
    ):
        with pytest.raises(SupersetGenericDBErrorException) as excinfo:
            table.adhoc_column_to_sqla(adhoc_col, force_type_check=True)

    assert db_error_message in str(excinfo.value)
    assert not isinstance(excinfo.value, ColumnNotFoundException)


def test_adhoc_column_type_probe_db_error_names_the_expression(
    database: Database,
) -> None:
    """
    A database rejecting a user-authored adhoc expression (e.g. an unsupported
    function) is reported against the expression, as a warning-level error.
    """
    from unittest.mock import patch

    from superset.connectors.sqla.models import SqlaTable, TableColumn
    from superset.errors import ErrorLevel
    from superset.exceptions import SupersetGenericDBErrorException

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[TableColumn(column_name="a", type="INTEGER")],
    )
    adhoc_col: AdhocColumn = {
        "sqlExpression": "DATE_PARSE(a, '%Y%m%d')",
        "label": "d",
        "columnType": "BASE_AXIS",
        "timeGrain": "P1D",
    }

    with patch(
        "superset.connectors.sqla.models.get_columns_description",
        side_effect=SupersetGenericDBErrorException("no such function: DATE_PARSE"),
    ):
        with pytest.raises(SupersetGenericDBErrorException) as excinfo:
            table.adhoc_column_to_sqla(adhoc_col, force_type_check=True)

    assert "DATE_PARSE(a, '%Y%m%d')" in excinfo.value.error.message
    assert "no such function: DATE_PARSE" in excinfo.value.error.message
    assert excinfo.value.error.level == ErrorLevel.WARNING


def test_adhoc_column_type_probe_uses_limit_1_for_row_dependent_engines(
    database: Database,
) -> None:
    """
    Druid and Pinot build cursor.description by inspecting the first returned
    row. WHERE FALSE yields no rows, so description stays None. These engines
    must fall back to LIMIT 1.
    """
    from superset.db_engine_specs.druid import DruidEngineSpec
    from superset.db_engine_specs.pinot import PinotEngineSpec

    for spec_cls in (DruidEngineSpec, PinotEngineSpec):
        assert spec_cls.type_probe_needs_row is True, (
            f"{spec_cls.__name__} must declare type_probe_needs_row = True"
        )

    probe_sql = _run_probe(database, type_probe_needs_row=True).lower()

    assert "limit 1" in probe_sql, (
        f"Row-dependent engines: probe should use LIMIT 1, got: {probe_sql}"
    )
    always_false_patterns = ("where false", "where 0 = 1")
    assert not any(p in probe_sql for p in always_false_patterns), (
        f"Row-dependent engines: probe must NOT use WHERE false, got: {probe_sql}"
    )


def _adhoc_col_with_probed_type(
    database: Database,
    probed_type: str,
    probed_is_dttm: bool = False,
) -> "GenericDataType | None":
    """
    Run adhoc_column_to_sqla against a mocked DB probe that returns
    ``probed_type``, and return the resolved generic type.

    Uses an expression (not a bare column name) so the metadata-lookup branch
    is skipped and the probe branch runs.
    """
    from superset.connectors.sqla.models import SqlaTable, TableColumn

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[TableColumn(column_name="pending_duration_seconds", type="BIGINT")],
    )
    adhoc_col: AdhocColumn = {
        "sqlExpression": "CAST(FLOOR(pending_duration_seconds / 86400) AS BIGINT)",
        "label": "Pending Days",
    }

    def fake_get_columns_description(
        db: object,
        catalog: object,
        schema: object,
        sql: str,
    ) -> list[dict[str, object]]:
        """Return a single-column description mirroring SupersetResultSet output."""
        # Mirror what SupersetResultSet.columns builds: it derives type_generic
        # from the native type via db_engine_spec.get_column_spec().
        spec = table.db_engine_spec.get_column_spec(native_type=probed_type)
        type_generic = spec.generic_type if spec else None
        return [
            {
                "column_name": "Pending Days",
                "name": "Pending Days",
                "type": probed_type,
                "type_generic": type_generic,
                "is_dttm": probed_is_dttm,
            }
        ]

    with patch(
        "superset.connectors.sqla.models.get_columns_description",
        side_effect=fake_get_columns_description,
    ):
        _, generic_type = table.adhoc_column_to_sqla(
            adhoc_col,
            force_type_check=True,
        )
    return generic_type


def test_adhoc_column_to_sqla_returns_numeric_type_from_probe(
    database: Database,
) -> None:
    """
    Regression: when the adhoc SQL expression casts to a numeric type,
    adhoc_column_to_sqla must surface the NUMERIC generic type from the DB
    probe so downstream filter-value coercion unquotes numeric values.
    """
    assert _adhoc_col_with_probed_type(database, "BIGINT") == GenericDataType.NUMERIC


def test_adhoc_column_to_sqla_returns_string_type_from_probe(
    database: Database,
) -> None:
    """String-typed adhoc expressions should report the STRING generic type."""
    assert _adhoc_col_with_probed_type(database, "VARCHAR") == GenericDataType.STRING


def test_adhoc_column_to_sqla_skips_probe_when_not_forced(
    database: Database,
) -> None:
    """
    Without ``force_type_check`` and no time grain, the probe is skipped and
    the returned generic type is None (there's no cheap way to infer it).
    """
    from superset.connectors.sqla.models import SqlaTable, TableColumn

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[TableColumn(column_name="a", type="INTEGER")],
    )
    adhoc_col: AdhocColumn = {
        "sqlExpression": "CAST(a AS BIGINT)",
        "label": "a_bigint",
    }

    def _should_not_be_called(*_: object, **__: object) -> list[dict[str, object]]:
        """Sentinel that fails if the DB probe is unexpectedly triggered."""
        raise AssertionError("probe should not run without force_type_check")

    with patch(
        "superset.connectors.sqla.models.get_columns_description",
        side_effect=_should_not_be_called,
    ):
        _, generic_type = table.adhoc_column_to_sqla(adhoc_col)

    assert generic_type is None


class _FakeClickHouseConnectCursor:
    """
    Mimics clickhouse-connect 0.14.1's ``cursor.py``: the empty-result
    metadata fallback -- which backfills ``cursor.description`` for a
    legitimate zero-row result -- only runs when the executed operation
    string starts with ``SELECT``/``WITH`` after stripping whitespace. A
    leading SQL comment (e.g. from SQL_QUERY_MUTATOR) defeats that check.
    """

    def __init__(self, real_description: list[tuple[object, ...]]) -> None:
        self._real_description = real_description
        self.description: list[tuple[object, ...]] | None = None
        self.arraysize = 0
        self.executed: list[str] = []

    def execute(self, operation: str, *args: object, **kwargs: object) -> None:
        self.executed.append(operation)
        if operation.strip().upper().startswith(("SELECT", "WITH")):
            self.description = self._real_description
        else:
            self.description = []

    def fetchall(self) -> list[tuple[object, ...]]:
        return []


def _mutate_with_attribution_comments(sql_: str, is_split: bool = False) -> str:
    """
    Mirrors a typical SQL_QUERY_MUTATOR: leading query-hash/workspace
    attribution comments plus a trailing query-hash comment.
    """
    return (
        "-- query hash: abc123\n"
        "-- workspace_slug: acme-corp\n"
        f"{sql_}\n"
        "-- query hash: abc123"
    )


def _run_probe_with_real_cursor(
    database: Database,
    adhoc_col: AdhocColumn,
    mocker: MockerFixture,
    *,
    with_comment_safe_retry: bool,
) -> _FakeClickHouseConnectCursor:
    """
    Exercise the real ``get_columns_description`` (not mocked out, unlike
    ``_run_probe``) against a fake cursor that reproduces clickhouse-connect
    0.14.1's comment-sensitive empty-result metadata fallback, with a mutator
    that adds leading and trailing SQL comments like Preset's
    SQL_QUERY_MUTATOR does.
    """
    from superset.connectors.sqla.models import SqlaTable, TableColumn
    from superset.db_engine_specs.clickhouse import ClickHouseConnectEngineSpec

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[TableColumn(column_name="a", type="INTEGER")],
    )

    real_description: list[tuple[object, ...]] = [
        ("Duration", "Float64", None, None, None, None, None)
    ]
    cursor = _FakeClickHouseConnectCursor(real_description)

    @contextmanager
    def mock_get_raw_connection(catalog=None, schema=None, **kwargs):
        connection = MagicMock()
        connection.cursor.return_value = cursor
        yield connection

    spec_cls = database.db_engine_spec
    mocker.patch.object(database, "get_raw_connection", new=mock_get_raw_connection)
    mocker.patch.object(
        database,
        "mutate_sql_based_on_config",
        new=_mutate_with_attribution_comments,
    )

    patches: list[Any] = [
        patch.object(spec_cls, "type_probe_needs_row", False),
    ]
    if with_comment_safe_retry:
        patches.append(
            patch.object(
                spec_cls,
                "get_column_description_retry_sql",
                new=classmethod(
                    lambda cls, sql: (
                        ClickHouseConnectEngineSpec.get_column_description_retry_sql(
                            sql
                        )
                    )
                ),
            )
        )

    with contextlib.ExitStack() as stack:
        for p in patches:
            stack.enter_context(p)
        table.adhoc_column_to_sqla(adhoc_col)

    return cursor


@pytest.mark.parametrize(
    "adhoc_col",
    [
        pytest.param(
            {
                "sqlExpression": "round(a / 50) * 50 / 1000",
                "label": "Duration",
                "columnType": "BASE_AXIS",
                "timeGrain": "P1D",
            },
            id="simple_expression",
        ),
        pytest.param(
            {
                "sqlExpression": "arrayElement(splitByChar(',', 'a,b,c'), 1)",
                "label": "Duration",
                "columnType": "BASE_AXIS",
                "timeGrain": "P1D",
            },
            id="array_syntax_expression",
        ),
    ],
)
def test_adhoc_column_type_probe_survives_query_mutator_comments_on_clickhouse(
    database: Database,
    mocker: MockerFixture,
    adhoc_col: AdhocColumn,
) -> None:
    """
    clickhouse-connect 0.14.1 only backfills ``cursor.description`` for a
    zero-row result when the executed operation string starts with
    SELECT/WITH after stripping whitespace. SQL_QUERY_MUTATOR prepends
    query-attribution comments (query hash, workspace_slug) ahead of the
    SELECT keyword and appends a trailing query-hash comment, which used to
    make adhoc_column_to_sqla's WHERE FALSE type probe come back with an
    empty cursor.description and raise ColumnNotFoundException at
    superset/connectors/sqla/models.py:~1705 -- even though the underlying
    expression is completely valid and zero rows are read.

    The fix (ClickHouseConnectEngineSpec.get_column_description_retry_sql)
    must resolve this WITHOUT falling back to a real-row probe, which would
    reintroduce ClickHouse's max_rows_to_read failures on huge tables.
    """
    cursor = _run_probe_with_real_cursor(
        database, adhoc_col, mocker, with_comment_safe_retry=True
    )

    # One or more comment-prefixed attempts (which the fake driver -- like
    # the real one -- can't read metadata from), followed by the
    # comment-safe wrapped retry as the last execution.
    assert len(cursor.executed) >= 2
    *earlier_attempts, retry = cursor.executed

    for attempt in earlier_attempts:
        assert "query hash" in attempt, "mutator comments must be applied"
        assert not attempt.strip().upper().startswith(("SELECT", "WITH")), (
            "prior attempts should still be comment-prefixed, reproducing the bug"
        )

    assert retry.strip().upper().startswith("SELECT"), (
        "retry must start with a bare SELECT so clickhouse-connect's "
        "empty-result fallback triggers"
    )
    assert "-- query hash: abc123" in retry, (
        "retry must preserve the mutator's comments verbatim -- no security/"
        "audit information should be dropped"
    )
    assert "-- workspace_slug: acme-corp" in retry
    # apply_limit_to_sql reformats the query (via sqlglot), so WHERE and its
    # condition can land on separate lines -- match loosely on whitespace.
    always_false_pattern = re.compile(r"where\s+(false|0\s*=\s*1)", re.IGNORECASE)
    assert always_false_pattern.search(retry), (
        f"retry must still be a zero-row probe (WHERE false), got: {retry}"
    )
    assert retry.strip().lower().endswith("limit 0"), (
        f"outer wrapper must also guarantee zero rows, got: {retry}"
    )


def test_adhoc_column_type_probe_raises_without_comment_safe_retry_hook(
    database: Database,
    mocker: MockerFixture,
) -> None:
    """
    Companion negative-control for the test above: confirms the failure mode this
    fix addresses. Without an engine-spec hook to retry with a comment-safe
    query, a comment-mutated zero-row probe against a clickhouse-connect-like
    driver raises ColumnNotFoundException, exactly as it did before this fix.
    """
    from superset.exceptions import ColumnNotFoundException

    adhoc_col: AdhocColumn = {
        "sqlExpression": "round(a / 50) * 50 / 1000",
        "label": "Duration",
        "columnType": "BASE_AXIS",
        "timeGrain": "P1D",
    }

    with pytest.raises(ColumnNotFoundException):
        _run_probe_with_real_cursor(
            database, adhoc_col, mocker, with_comment_safe_retry=False
        )


def _normalize_df_datasource(column: object) -> MagicMock:
    """Bind ``ExploreMixin.normalize_df`` to a minimal datasource exposing a
    single temporal ``column`` via ``get_column``."""
    from superset.models.helpers import ExploreMixin

    datasource = MagicMock()
    datasource.offset = 0
    datasource.enforce_numerical_metrics = False
    datasource.columns = [column]
    datasource.get_column = lambda name: {"ts": column}.get(name)
    for method in (
        "_python_date_format",
        "_collect_dttm_labels",
        "_offset_only_dttm_cols",
        "normalize_df",
    ):
        setattr(datasource, method, getattr(ExploreMixin, method).__get__(datasource))
    return datasource


def _raw_query_object() -> MagicMock:
    """A query object for a raw/unaggregated query: ``columns`` holds the plain
    physical column name (no base-axis adhoc wrapper, no granularity)."""
    query_object = MagicMock()
    query_object.columns = ["ts"]
    query_object.granularity = None
    query_object.time_shift = None
    query_object.time_offsets = []
    query_object.inner_from_dttm = None
    return query_object


@pytest.mark.parametrize(
    "python_date_format,values",
    [
        ("epoch_s", [1577836800, 1609459200, 1640995200]),
        ("epoch_ms", [1577836800000, 1609459200000, 1640995200000]),
        ("epoch_us", [1577836800000000, 1609459200000000, 1640995200000000]),
    ],
)
def test_normalize_df_applies_python_date_format_to_unaggregated_columns(
    python_date_format: str, values: list[int]
) -> None:
    """A temporal column selected in a raw/unaggregated query is a plain column
    name rather than a base-axis adhoc column, so it is excluded from
    ``get_base_axis_labels``. It must still receive its ``python_date_format``,
    so an epoch column (seconds, milliseconds, or microseconds) is converted
    to datetimes the same way it is for aggregated charts."""
    import pandas as pd
    from pandas.api.types import is_datetime64_any_dtype

    ts_col = MagicMock(
        column_name="ts",
        is_dttm=True,
        python_date_format=python_date_format,
        datetime_format=None,
    )
    datasource = _normalize_df_datasource(ts_col)

    # values are 2020-01-01, 2021-01-01, 2022-01-01 in python_date_format's unit
    df = pd.DataFrame({"ts": values})

    result = datasource.normalize_df(df, _raw_query_object())

    assert is_datetime64_any_dtype(result["ts"])
    assert result["ts"][0].strftime("%Y-%m-%d") == "2020-01-01"
    assert result["ts"][2].strftime("%Y-%m-%d") == "2022-01-01"


def test_normalize_df_replaces_infinity_without_downcasting_warning() -> None:
    """Replacing +/-inf in an object column must not emit pandas' silent
    downcasting ``FutureWarning``, and must still yield a float column."""
    import warnings

    import numpy as np
    import pandas as pd

    ts_col = MagicMock(
        column_name="ts", is_dttm=True, python_date_format=None, datetime_format=None
    )
    datasource = _normalize_df_datasource(ts_col)
    df = pd.DataFrame(
        {
            "metric": pd.Series([1.0, np.inf, -np.inf, 2.0], dtype=object),
            "count": pd.Series([1, 2, -np.inf, 4], dtype=object),
            "label": ["a", "b", "c", "d"],
        }
    )

    with warnings.catch_warnings():
        warnings.simplefilter("error", FutureWarning)
        result = datasource.normalize_df(df, _raw_query_object())

    assert result["metric"].dtype == np.float64
    assert result["metric"].isna().tolist() == [False, True, True, False]
    assert result["count"].dtype == np.float64
    assert result["label"].dtype == "str"


@pytest.mark.parametrize(
    "datetime_format,value",
    [
        ("epoch_s", 32503680000),
        ("epoch_ms", 32503680000000),
        ("epoch_us", 32503680000000000),
    ],
)
def test_retry_temporal_join_values_at_wider_resolution_epoch(
    datetime_format: str, value: int
) -> None:
    """Epoch values outside pandas' nanosecond range (here 3000-01-01) are
    retried at the resolution matching the declared epoch format."""
    import pandas as pd

    from superset.models.helpers import (
        _retry_temporal_join_values_at_wider_resolution,
    )

    converted = _retry_temporal_join_values_at_wider_resolution(
        pd.Series([value, None], name="ts"), "ts", datetime_format
    )

    assert converted[0] == pd.Timestamp("3000-01-01")
    assert pd.isna(converted[1])


def test_normalize_df_handles_dict_shaped_columns() -> None:
    """Some datasources expose columns as dicts rather than objects. The raw
    temporal-column lookup must read is_dttm and python_date_format from either
    shape, the same way the base-axis path already does."""
    import pandas as pd
    from pandas.api.types import is_datetime64_any_dtype

    ts_col = {"column_name": "ts", "is_dttm": True, "python_date_format": "epoch_s"}
    datasource = _normalize_df_datasource(ts_col)

    df = pd.DataFrame({"ts": [1577836800, 1609459200]})

    result = datasource.normalize_df(df, _raw_query_object())

    assert is_datetime64_any_dtype(result["ts"])
    assert result["ts"][0].strftime("%Y-%m-%d") == "2020-01-01"


def test_normalize_df_leaves_unconfigured_integer_dttm_columns_untouched() -> None:
    """A column flagged temporal but with no ``python_date_format`` must not be
    coerced: a plain integer column would otherwise be reinterpreted as
    nanoseconds since the epoch (1577836800 -> 1970-01-01 00:00:01.5...). Only
    columns that declare a format are normalized."""
    import pandas as pd
    from pandas.api.types import is_datetime64_any_dtype

    int_col = MagicMock(
        column_name="ts",
        is_dttm=True,
        python_date_format=None,
        datetime_format=None,
    )
    datasource = _normalize_df_datasource(int_col)

    df = pd.DataFrame({"ts": [1577836800, 1609459200, 1640995200]})

    result = datasource.normalize_df(df, _raw_query_object())

    assert not is_datetime64_any_dtype(result["ts"])
    assert result["ts"].tolist() == [1577836800, 1609459200, 1640995200]


def test_normalize_df_without_get_column_is_a_noop() -> None:
    """Not every datasource exposes ``get_column``; for those, the temporal
    lookup must short-circuit instead of raising, leaving the data untouched."""
    import pandas as pd
    from pandas.api.types import is_datetime64_any_dtype

    from superset.models.helpers import ExploreMixin

    class _NoGetColumnDatasource:
        """A datasource that does not implement ``get_column``."""

        offset = 0
        enforce_numerical_metrics = False
        columns: list[object] = []

    datasource = _NoGetColumnDatasource()
    for method in (
        "_python_date_format",
        "_collect_dttm_labels",
        "_offset_only_dttm_cols",
        "normalize_df",
    ):
        setattr(datasource, method, getattr(ExploreMixin, method).__get__(datasource))

    df = pd.DataFrame({"ts": [1577836800, 1609459200]})

    result = datasource.normalize_df(df, _raw_query_object())  # type: ignore[attr-defined]

    assert not is_datetime64_any_dtype(result["ts"])
    assert result["ts"].tolist() == [1577836800, 1609459200]


def test_normalize_df_normalizes_base_axis_temporal_columns() -> None:
    """The aggregated path: a base-axis temporal column is normalized, and the
    raw-column pass does not re-add it (it is already collected)."""
    import pandas as pd
    from pandas.api.types import is_datetime64_any_dtype

    ts_col = MagicMock(
        column_name="ts",
        is_dttm=True,
        python_date_format="epoch_s",
        datetime_format=None,
    )
    datasource = _normalize_df_datasource(ts_col)

    query_object = MagicMock()
    query_object.columns = [
        {"label": "ts", "sqlExpression": "ts", "columnType": "BASE_AXIS"}
    ]
    query_object.granularity = None
    query_object.time_shift = None

    df = pd.DataFrame({"ts": [1577836800, 1609459200]})

    result = datasource.normalize_df(df, query_object)

    assert is_datetime64_any_dtype(result["ts"])
    assert result["ts"][0].strftime("%Y-%m-%d") == "2020-01-01"


def test_normalize_df_dedups_column_in_granularity_and_columns() -> None:
    """When the same temporal column is both the ``granularity`` and a selected
    column, it is collected once (via the base path) and the raw pass does not
    re-add it, so it is normalized a single time."""
    import pandas as pd
    from pandas.api.types import is_datetime64_any_dtype

    ts_col = MagicMock(
        column_name="ts",
        is_dttm=True,
        python_date_format="epoch_s",
        datetime_format=None,
    )
    datasource = _normalize_df_datasource(ts_col)

    query_object = MagicMock()
    query_object.columns = ["ts"]
    query_object.granularity = "ts"
    query_object.time_shift = None

    assert datasource._collect_dttm_labels(query_object) == (("ts", "epoch_s"),)

    df = pd.DataFrame({"ts": [1577836800, 1609459200]})

    result = datasource.normalize_df(df, query_object)

    assert is_datetime64_any_dtype(result["ts"])
    assert result["ts"][0].strftime("%Y-%m-%d") == "2020-01-01"


def test_normalize_df_normalizes_legacy_time_column() -> None:
    """The legacy ``__timestamp`` column is normalized using the granularity
    column's python_date_format."""
    import pandas as pd
    from pandas.api.types import is_datetime64_any_dtype

    from superset.utils.core import DTTM_ALIAS

    ts_col = MagicMock(
        column_name="ts",
        is_dttm=True,
        python_date_format="epoch_s",
        datetime_format=None,
    )
    datasource = _normalize_df_datasource(ts_col)

    query_object = MagicMock()
    query_object.columns = []
    query_object.granularity = "ts"
    query_object.time_shift = None

    df = pd.DataFrame({DTTM_ALIAS: [1577836800, 1609459200]})

    result = datasource.normalize_df(df, query_object)

    assert is_datetime64_any_dtype(result[DTTM_ALIAS])
    assert result[DTTM_ALIAS][0].strftime("%Y-%m-%d") == "2020-01-01"


def test_normalize_df_applies_offset_to_all_temporal_columns() -> None:
    """Regression test for issue #23167: the dataset HOURS OFFSET must be applied
    to every temporal column a query returns, not only the selected time column.
    Two native-datetime temporal columns (neither declaring a
    ``python_date_format``) must both be shifted by the dataset offset."""
    import pandas as pd

    from superset.models.helpers import ExploreMixin

    created = MagicMock(
        column_name="created",
        is_dttm=True,
        python_date_format=None,
        datetime_format=None,
    )
    expired = MagicMock(
        column_name="expired",
        is_dttm=True,
        python_date_format=None,
        datetime_format=None,
    )
    columns = {"created": created, "expired": expired}

    datasource = MagicMock()
    datasource.offset = 4
    datasource.enforce_numerical_metrics = False
    datasource.columns = list(columns.values())
    datasource.get_column = lambda name: columns.get(name)
    for method in (
        "_python_date_format",
        "_collect_dttm_labels",
        "_offset_only_dttm_cols",
        "normalize_df",
    ):
        setattr(datasource, method, getattr(ExploreMixin, method).__get__(datasource))

    query_object = MagicMock()
    query_object.columns = ["created", "expired"]
    query_object.granularity = None
    query_object.time_shift = None

    df = pd.DataFrame(
        {
            "created": pd.to_datetime(["2020-01-01 00:00:00", "2020-01-02 00:00:00"]),
            "expired": pd.to_datetime(["2020-06-01 12:00:00", "2020-06-02 12:00:00"]),
        }
    )

    result = datasource.normalize_df(df, query_object)

    assert (
        result["created"].tolist()
        == pd.to_datetime(["2020-01-01 04:00:00", "2020-01-02 04:00:00"]).tolist()
    )
    assert (
        result["expired"].tolist()
        == pd.to_datetime(["2020-06-01 16:00:00", "2020-06-02 16:00:00"]).tolist()
    )


def test_normalize_df_offset_skips_unconfigured_integer_temporal_columns() -> None:
    """The offset extension for native-datetime temporal columns must not touch a
    temporal column whose values arrive as plain integers with no declared
    format: such a column cannot be safely interpreted as a datetime, so it is
    left untouched rather than reinterpreted as nanoseconds (see issue #23167)."""
    import pandas as pd
    from pandas.api.types import is_datetime64_any_dtype

    from superset.models.helpers import ExploreMixin

    int_col = MagicMock(
        column_name="ts",
        is_dttm=True,
        python_date_format=None,
        datetime_format=None,
    )
    datasource = MagicMock()
    datasource.offset = 4
    datasource.enforce_numerical_metrics = False
    datasource.columns = [int_col]
    datasource.get_column = lambda name: {"ts": int_col}.get(name)
    for method in (
        "_python_date_format",
        "_collect_dttm_labels",
        "_offset_only_dttm_cols",
        "normalize_df",
    ):
        setattr(datasource, method, getattr(ExploreMixin, method).__get__(datasource))

    query_object = MagicMock()
    query_object.columns = ["ts"]
    query_object.granularity = None
    query_object.time_shift = None

    df = pd.DataFrame({"ts": [1577836800, 1609459200, 1640995200]})

    result = datasource.normalize_df(df, query_object)

    assert not is_datetime64_any_dtype(result["ts"])
    assert result["ts"].tolist() == [1577836800, 1609459200, 1640995200]


def test_normalize_df_offset_applied_once_for_already_collected_column() -> None:
    """A column already handled by ``_collect_dttm_labels`` (here, the
    granularity column, which also declares a ``python_date_format`` and
    arrives as a native datetime in the dataframe) must not be re-added by
    ``_offset_only_dttm_cols``: the dataset HOURS OFFSET must shift it by
    exactly one offset, not two (see issue #23167)."""
    import pandas as pd

    ts_col = MagicMock(
        column_name="ts",
        is_dttm=True,
        python_date_format="epoch_s",
        datetime_format=None,
    )
    datasource = _normalize_df_datasource(ts_col)
    datasource.offset = 4

    query_object = MagicMock()
    query_object.columns = []
    query_object.granularity = "ts"
    query_object.time_shift = None

    df = pd.DataFrame(
        {"ts": pd.to_datetime(["2020-01-01 00:00:00", "2020-01-02 00:00:00"])}
    )

    # The granularity column is already collected, so the raw/offset-only
    # pass must be a no-op for it.
    already_collected = {
        label for label, _ in datasource._collect_dttm_labels(query_object)
    }
    assert datasource._offset_only_dttm_cols(df, query_object, already_collected) == []

    result = datasource.normalize_df(df, query_object)

    assert (
        result["ts"].tolist()
        == pd.to_datetime(["2020-01-01 04:00:00", "2020-01-02 04:00:00"]).tolist()
    )


def test_adhoc_column_to_sqla_returns_type_from_column_metadata(
    database: Database,
) -> None:
    """
    When the adhoc ``sqlExpression`` resolves to a real column in the dataset,
    the returned generic type comes from that column's ``type`` — not from a
    DB probe.
    """
    from superset.connectors.sqla.models import SqlaTable, TableColumn

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[TableColumn(column_name="amount", type="BIGINT")],
    )
    adhoc_col: AdhocColumn = {
        "sqlExpression": "amount",
        "label": "amount",
        "isColumnReference": True,
    }

    def _should_not_be_called(*_: object, **__: object) -> list[dict[str, object]]:
        """Sentinel that fails if the DB probe runs despite metadata resolution."""
        raise AssertionError(
            "probe should not run when the column resolves from metadata"
        )

    with patch(
        "superset.connectors.sqla.models.get_columns_description",
        side_effect=_should_not_be_called,
    ):
        _, generic_type = table.adhoc_column_to_sqla(
            adhoc_col,
            force_type_check=True,
        )

    assert generic_type == GenericDataType.NUMERIC


def test_numeric_adhoc_filter_value_is_unquoted_in_where_clause(
    database: Database,
) -> None:
    """
    End-to-end regression for the cross-filter bug: an IN-filter on an adhoc
    numeric expression must render the value as an int (``IN (3)``) rather
    than a string (``IN ('3')``).

    Before the fix, filter value coercion defaulted to STRING for adhoc
    columns because the filter path could not discover the column's type.
    """
    from superset.connectors.sqla.models import SqlaTable, TableColumn

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[TableColumn(column_name="pending_duration_seconds", type="BIGINT")],
    )
    adhoc_col: AdhocColumn = {
        "sqlExpression": (
            "CAST(FLOOR(pending_duration_seconds / (60 * 60 * 24)) AS BIGINT)"
        ),
        "label": "Pending Days",
    }

    def fake_get_columns_description(
        *_: object, **__: object
    ) -> list[dict[str, object]]:
        """Return a BIGINT column description for the numeric adhoc expression."""
        return [
            {
                "column_name": "Pending Days",
                "name": "Pending Days",
                "type": "BIGINT",
                "type_generic": GenericDataType.NUMERIC,
                "is_dttm": False,
            }
        ]

    with patch(
        "superset.connectors.sqla.models.get_columns_description",
        side_effect=fake_get_columns_description,
    ):
        sqla_query = table.get_sqla_query(
            columns=["pending_duration_seconds"],
            filter=[{"col": adhoc_col, "op": "IN", "val": ["3"]}],
            is_timeseries=False,
            row_limit=10,
        )

    with database.get_sqla_engine() as engine:
        sql = str(
            sqla_query.sqla_query.compile(
                dialect=engine.dialect,
                compile_kwargs={"literal_binds": True},
            )
        )

    # The numeric value should be emitted without quotes.
    assert "IN (3)" in sql, f"Expected numeric IN-list, got SQL: {sql}"
    assert "IN ('3')" not in sql, f"Value should not be quoted, got SQL: {sql}"


def test_filter_by_verbose_name_resolves_to_column(
    database: Database,
) -> None:
    """
    A filter whose "col" value matches a column's verbose_name
    (e.g. the label emitted by "Drill to detail by") must resolve to that
    column and produce a WHERE clause on the underlying column_name.
    """
    from superset.connectors.sqla.models import SqlaTable, TableColumn

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[
            TableColumn(
                column_name="country_code",
                verbose_name="Country",
                type="TEXT",
            ),
            TableColumn(column_name="b", type="TEXT"),
        ],
    )

    sqla_query = table.get_sqla_query(
        columns=["b"],
        # Filter uses the verbose label, as "Drill to detail by" does.
        filter=[{"col": "Country", "op": "==", "val": "US"}],
        is_timeseries=False,
        row_limit=10,
    )

    with database.get_sqla_engine() as engine:
        sql = str(
            sqla_query.sqla_query.compile(
                dialect=engine.dialect,
                compile_kwargs={"literal_binds": True},
            )
        )

    # The filter should be translated to a WHERE clause on the real column.
    assert "WHERE" in sql, f"Expected WHERE clause, got SQL: {sql}"
    assert "country_code" in sql, f"Expected filter on 'country_code', got SQL: {sql}"
    assert "'US'" in sql, f"Expected filter value 'US', got SQL: {sql}"


def test_format_time_humanized_activates_non_english_locale(
    mocker: MockerFixture,
) -> None:
    """Regression for #28331: `_format_time_humanized` must call
    `humanize.i18n.activate(locale)` before formatting when the user's locale
    is not English. The original report described last-modified strings on
    the chart editor header always rendering in English regardless of the
    user's language setting.
    """
    from datetime import datetime, timedelta

    from superset.models.helpers import AuditMixinNullable

    mocker.patch(
        "superset.models.helpers.get_locale",
        return_value="es",  # Spanish
    )
    mock_activate = mocker.patch("superset.models.helpers.humanize.i18n.activate")
    mock_deactivate = mocker.patch("superset.models.helpers.humanize.i18n.deactivate")

    # Detached instance — we only need the method, not a session-bound row.
    instance = AuditMixinNullable()
    result = instance._format_time_humanized(datetime.now() - timedelta(hours=2))

    mock_activate.assert_called_once_with("es")
    mock_deactivate.assert_called_once()
    assert isinstance(result, str), f"expected str, got {type(result).__name__}"
    assert result, "_format_time_humanized returned empty string"


def test_format_time_humanized_skips_activation_for_english(
    mocker: MockerFixture,
) -> None:
    """Companion to the #28331 regression: for English, humanize already
    defaults to English, so the i18n.activate call is intentionally skipped
    as a perf optimization. This pins that fast-path so a future refactor
    doesn't accidentally start calling activate('en') unconditionally."""
    from datetime import datetime, timedelta

    from superset.models.helpers import AuditMixinNullable

    mocker.patch(
        "superset.models.helpers.get_locale",
        return_value="en",
    )
    mock_activate = mocker.patch("superset.models.helpers.humanize.i18n.activate")

    instance = AuditMixinNullable()
    instance._format_time_humanized(datetime.now() - timedelta(hours=2))

    mock_activate.assert_not_called()


# -----------------------------------------------------------------------------
# _process_sql_expression denylist gate (adhoc expression validation)
# -----------------------------------------------------------------------------


def _patch_disallowed(
    mocker: MockerFixture,
    functions: dict[str, set[str]] | None = None,
    tables: dict[str, set[str]] | None = None,
) -> None:
    """Inject the engine-keyed denylists into the live Flask app config that
    `_process_sql_expression` consults via `app.config[...]`."""
    mocker.patch.dict(
        "flask.current_app.config",
        {
            "DISALLOWED_SQL_FUNCTIONS": functions or {},
            "DISALLOWED_SQL_TABLES": tables or {},
        },
        clear=False,
    )


def test_process_sql_expression_rejects_disallowed_function(
    mocker: MockerFixture, database: Database
) -> None:
    """Adhoc expressions are user-controlled SQL incorporated into the final
    query via `literal_column(...)`. A function name on the operator's
    DISALLOWED_SQL_FUNCTIONS list must be rejected at validation time,
    before the rendered SQL is handed to the database."""
    from superset.connectors.sqla.models import SqlaTable
    from superset.exceptions import SupersetDisallowedSQLFunctionException
    from superset.models.helpers import SqlExpressionContext

    _patch_disallowed(mocker, functions={database.db_engine_spec.engine: {"version"}})
    table = SqlaTable(database=database, schema=None, table_name="t")
    with pytest.raises(SupersetDisallowedSQLFunctionException):
        table._process_sql_expression(
            "version()",
            SqlExpressionContext("postgresql", "", None),
        )


def test_process_sql_expression_rejects_disallowed_function_in_aggregate(
    mocker: MockerFixture, database: Database
) -> None:
    """A denylisted function wrapped in a legitimate aggregate
    (`MAX(version())`) must still be rejected: the wrapper is the obvious
    bypass attempt."""
    from superset.connectors.sqla.models import SqlaTable
    from superset.exceptions import SupersetDisallowedSQLFunctionException
    from superset.models.helpers import SqlExpressionContext

    _patch_disallowed(mocker, functions={database.db_engine_spec.engine: {"version"}})
    table = SqlaTable(database=database, schema=None, table_name="t")
    with pytest.raises(SupersetDisallowedSQLFunctionException):
        table._process_sql_expression(
            "MAX(version())",
            SqlExpressionContext("postgresql", "", None),
        )


def test_process_sql_expression_rejects_backend_keyed_function_for_doris(
    mocker: MockerFixture,
) -> None:
    """Adhoc metrics honor the URL backend even when the spec uses another name."""
    from superset.connectors.sqla.models import SqlaTable
    from superset.db_engine_specs.doris import DorisEngineSpec
    from superset.exceptions import SupersetDisallowedSQLFunctionException
    from superset.models.core import Database

    _patch_disallowed(mocker, functions={"doris": {"version"}})
    database = Database(database_name="test", sqlalchemy_uri="doris://host/db")
    assert database.backend == "doris"
    assert database.db_engine_spec is DorisEngineSpec
    assert database.db_engine_spec.engine == "pydoris"
    table = SqlaTable(database=database, schema=None, table_name="t")
    metric: AdhocMetric = {
        "expressionType": "SQL",
        "sqlExpression": "version()",
        "label": "version",
    }
    with pytest.raises(SupersetDisallowedSQLFunctionException):
        table.adhoc_metric_to_sqla(metric, {})


@pytest.mark.parametrize(
    "expression",
    [
        "remote('host', db, tbl)",
        "url('http://example.com/data', 'CSV')",
    ],
)
def test_process_sql_expression_rejects_function_configured_for_parent_spec(
    mocker: MockerFixture, expression: str
) -> None:
    """``clickhousedb`` subclasses ``clickhouse``: a function listed only under
    ``clickhouse`` must still be rejected for a ``clickhousedb`` database."""
    from superset.connectors.sqla.models import SqlaTable
    from superset.db_engine_specs.clickhouse import ClickHouseConnectEngineSpec
    from superset.exceptions import SupersetDisallowedSQLFunctionException
    from superset.models.core import Database
    from superset.models.helpers import SqlExpressionContext

    _patch_disallowed(mocker, functions={"clickhouse": {"remote", "url"}})
    database = Database(
        database_name="ch", sqlalchemy_uri="clickhousedb://user:pw@host:8123/db"
    )
    assert database.db_engine_spec is ClickHouseConnectEngineSpec
    table = SqlaTable(database=database, schema=None, table_name="t")
    with pytest.raises(SupersetDisallowedSQLFunctionException):
        table._process_sql_expression(
            expression,
            SqlExpressionContext(database.backend, "", None),
        )


@with_feature_flags(ALLOW_ADHOC_SUBQUERY=True)
def test_process_sql_expression_rejects_disallowed_table(
    mocker: MockerFixture, database: Database
) -> None:
    """Adhoc subqueries that reference a denylisted table must be rejected,
    and the raised exception must carry only the tables actually found in
    the expression (matching the canonical execution-time gate in
    `superset.sql_lab._validate_query`). The branch is only reachable when
    `ALLOW_ADHOC_SUBQUERY=True`; otherwise `validate_adhoc_subquery` rejects
    the subquery first."""
    from superset.connectors.sqla.models import SqlaTable
    from superset.exceptions import SupersetDisallowedSQLTableException
    from superset.models.helpers import SqlExpressionContext

    _patch_disallowed(
        mocker, tables={"postgresql": {"pg_authid", "pg_shadow", "pg_stat_activity"}}
    )
    table = SqlaTable(database=database, schema=None, table_name="t")
    with pytest.raises(SupersetDisallowedSQLTableException) as exc_info:
        table._process_sql_expression(
            "(SELECT id FROM pg_authid)",
            SqlExpressionContext("postgresql", "", None),
        )
    # Assert on substring (set repr ordering): only the offending table is
    # echoed back to the user, not the full operator denylist.
    message = exc_info.value.error.message
    assert "pg_authid" in message
    assert "pg_shadow" not in message
    assert "pg_stat_activity" not in message


def test_process_sql_expression_allows_benign_expression(
    mocker: MockerFixture, database: Database
) -> None:
    """Negative control: a benign aggregate over a regular column must pass
    even when denylists are configured."""
    from superset.connectors.sqla.models import SqlaTable
    from superset.models.helpers import SqlExpressionContext

    _patch_disallowed(
        mocker,
        functions={"postgresql": {"version"}},
        tables={"postgresql": {"pg_authid"}},
    )
    table = SqlaTable(database=database, schema=None, table_name="t")
    result = table._process_sql_expression(
        "SUM(amount)",
        SqlExpressionContext("postgresql", "", None),
    )
    assert result is not None
    assert "SUM" in result.upper()


def test_process_sql_expression_no_gate_when_denylists_empty(
    mocker: MockerFixture, database: Database
) -> None:
    """When neither DISALLOWED_SQL_FUNCTIONS nor DISALLOWED_SQL_TABLES has an
    entry for the engine, the new gate must not run an extra parse: any
    SQL that passes the pre-existing `sanitize_clause` validation is
    accepted."""
    from superset.connectors.sqla.models import SqlaTable
    from superset.models.helpers import SqlExpressionContext

    _patch_disallowed(mocker, functions={}, tables={})
    table = SqlaTable(database=database, schema=None, table_name="t")
    result = table._process_sql_expression(
        "version()",
        SqlExpressionContext("postgresql", "", None),
    )
    assert result is not None


def test_resolve_denylist_schema_uses_query_aware_resolution(
    mocker: MockerFixture, database: Database
) -> None:
    """A datasource without an explicit schema resolves the denylist schema
    through the query-aware ``get_default_schema_for_query`` (matching the SQL
    Lab / executor gate), not the static inspector-based ``get_default_schema``."""
    from superset.connectors.sqla.models import SqlaTable

    query_aware = mocker.patch.object(
        database, "get_default_schema_for_query", return_value="resolved"
    )
    static = mocker.patch.object(database, "get_default_schema")
    table = SqlaTable(database=database, schema=None, table_name="t")

    assert table._resolve_denylist_schema("SELECT 1") == "resolved"
    query_aware.assert_called_once()
    static.assert_not_called()


def test_resolve_denylist_schema_memoizes_across_expressions(
    mocker: MockerFixture, database: Database
) -> None:
    """The resolved schema is cached per datasource so adhoc-expression
    validation, which runs once per column/metric/order-by, does not re-resolve
    (and re-probe) the schema for every expression."""
    from superset.connectors.sqla.models import SqlaTable

    query_aware = mocker.patch.object(
        database, "get_default_schema_for_query", return_value="resolved"
    )
    table = SqlaTable(database=database, schema=None, table_name="t")

    # Distinct expression shapes (column / metric / order-by) mirror a real
    # request, where validation runs once per selected field with different
    # SQL each time. Caching must be keyed on the datasource instance, not the
    # SQL string, so a single resolution still covers all of them.
    for sql in ("price", "SUM(price)", "created_at DESC"):
        assert table._resolve_denylist_schema(sql) == "resolved"
    query_aware.assert_called_once()


def test_resolve_denylist_schema_explicit_schema_skips_probe(
    mocker: MockerFixture, database: Database
) -> None:
    """A dynamic datasource schema needs no probe Query or inspector round-trip."""
    from superset.connectors.sqla.models import SqlaTable

    mocker.patch.object(database.db_engine_spec, "supports_dynamic_schema", True)
    query_aware = mocker.patch.object(database, "get_default_schema_for_query")
    table = SqlaTable(database=database, schema="analytics", table_name="t")

    assert table._resolve_denylist_schema("SELECT 1") == "analytics"
    query_aware.assert_not_called()


def test_get_sqla_query_dotted_struct_column_bigquery(
    mocker: MockerFixture,
    session: Session,
) -> None:
    """
    A BigQuery STRUCT field registered with a dotted ``column_name``
    (e.g. ``forecasts.original.total_cost``) must be quoted per-segment in the
    drill-to-detail / samples SELECT (e.g. ```forecasts`.`original`.`total_cost```),
    not collapsed into a single quoted identifier (```forecasts.original```),
    which BigQuery rejects with "Unrecognized name".
    """
    bigquery = pytest.importorskip("sqlalchemy_bigquery")

    from superset.connectors.sqla.models import SqlaTable, TableColumn
    from superset.models.core import Database

    SqlaTable.metadata.create_all(session.get_bind())

    dialect = bigquery.BigQueryDialect()

    @contextmanager
    def fake_engine(*args, **kwargs):
        engine = MagicMock()
        engine.dialect = dialect
        yield engine

    database = Database(database_name="bq", sqlalchemy_uri="bigquery://project")
    mocker.patch.object(database, "get_sqla_engine", new=fake_engine)

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="orders",
        columns=[
            TableColumn(column_name="id", type="INTEGER"),
            TableColumn(column_name="forecasts.original.total_cost", type="FLOAT"),
        ],
    )

    # Mirror the drill-to-detail / samples path: select physical columns with no
    # groupby/metrics so the column-selection branch in ``get_sqla_query`` runs.
    sqlaq = table.get_sqla_query(
        columns=["id", "forecasts.original.total_cost"],
        is_timeseries=False,
        row_limit=100,
    )
    sql = str(
        sqlaq.sqla_query.compile(
            dialect=dialect,
            compile_kwargs={"literal_binds": True},
        )
    )

    # The dotted STRUCT path must be quoted per-segment so BigQuery resolves the
    # nested field, and must not appear as a single merged identifier.
    assert "`forecasts`.`original`.`total_cost`" in sql
    # ```forecasts.original``` is a substring of the broken form
    # ```forecasts.original`.`total_cost``` (the regression), so this negative
    # assertion catches the actual failure mode, not just an exact-string match.
    assert "`forecasts.original`" not in sql


def test_get_sqla_query_grouping_sets_preserves_bigquery_mutated_label(
    mocker: MockerFixture,
    session: Session,
) -> None:
    """
    A pivot table with a non-additive metric issues a `grouping_sets` query
    (see plugin-chart-pivot-table/src/plugin/buildQuery.ts), whose rollup
    levels are expressed in terms of each column's original, unmutated label
    (e.g. a Custom SQL row labelled "Test Row"). BigQuery mutates SQL aliases
    that contain non-word characters, so the same column's `Label.name` ends
    up as something like "Test_Row_<hash>". Looking up each level's columns by
    that mutated name instead of the original label silently drops the column
    from every rollup level, producing a `GROUP BY GROUPING SETS` clause that
    doesn't cover a selected, non-aggregated column.
    """
    bigquery = pytest.importorskip("sqlalchemy_bigquery")

    from superset.connectors.sqla.models import SqlaTable, TableColumn
    from superset.models.core import Database

    SqlaTable.metadata.create_all(session.get_bind())

    dialect = bigquery.BigQueryDialect()

    @contextmanager
    def fake_engine(*args, **kwargs):
        engine = MagicMock()
        engine.dialect = dialect
        yield engine

    database = Database(database_name="bq", sqlalchemy_uri="bigquery://project")
    mocker.patch.object(database, "get_sqla_engine", new=fake_engine)

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="orders",
        columns=[TableColumn(column_name="amount", type="FLOAT")],
    )

    row_col: AdhocColumn = {
        "sqlExpression": "some_column",
        "label": "Test Row",
    }
    metric: AdhocMetric = {
        "expressionType": "SIMPLE",
        "column": {"column_name": "amount"},
        "aggregate": "AVG",
        "label": "avg_amount",
    }

    sqlaq = table.get_sqla_query(
        columns=[row_col],
        metrics=[metric],
        extras={},
        filter=[],
        granularity=None,
        is_timeseries=False,
        grouping_sets=[["Test Row"], []],
    )
    sql = str(
        sqlaq.sqla_query.compile(
            dialect=dialect, compile_kwargs={"literal_binds": True}
        )
    )

    # Before the fix, looking up each level's columns by the BigQuery-mutated
    # alias (e.g. "Test_Row_<hash>") instead of the original "Test Row" label
    # sent by the frontend silently dropped the column from every level,
    # producing `GROUPING SETS ((), ())` -- a GROUP BY that doesn't cover the
    # selected, non-aggregated "some_column" expression.
    assert "GROUPING SETS((some_column), ())" in sql


def _pivot_rollup_sql(
    *, row_limit: int | None, order_desc: bool = True, with_time: bool = False
) -> str:
    from datetime import datetime

    from superset.connectors.sqla.models import SqlaTable, TableColumn
    from superset.models.core import Database

    pg_database = Database(database_name="pg", sqlalchemy_uri="postgresql://u:p@h/d")
    columns = [
        TableColumn(column_name="region", type="TEXT"),
        TableColumn(column_name="topic", type="TEXT"),
        TableColumn(column_name="sales", type="FLOAT"),
    ]
    if with_time:
        columns.append(TableColumn(column_name="ds", type="DATETIME", is_dttm=True))
    table = SqlaTable(
        database=pg_database, schema=None, table_name="t", columns=columns
    )
    metric: AdhocMetric = {
        "expressionType": "SIMPLE",
        "column": {"column_name": "sales"},
        "aggregate": "SUM",
        "label": "sum_sales",
    }
    time_kwargs: dict[str, Any] = (
        {
            "granularity": "ds",
            "from_dttm": datetime(2026, 1, 1),
            "to_dttm": datetime(2027, 1, 1),
        }
        if with_time
        else {}
    )
    sqlaq = table.get_sqla_query(
        columns=["region", "topic"],
        metrics=[metric],
        extras={},
        filter=[],
        is_timeseries=False,
        grouping_sets=[["region", "topic"], ["region"], []],
        row_limit=row_limit,
        order_desc=order_desc,
        **time_kwargs,
    )
    return str(
        sqlaq.sqla_query.compile(
            dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
        )
    )


def test_get_sqla_query_grouping_sets_bounds_leaf_groups_to_row_limit() -> None:
    """
    A GROUPING SETS rollup with a row limit bounds the leaf groups (#47655): the
    leaf level groups every row/column dimension and is otherwise unbounded, so a
    high-cardinality pivot can exhaust the server. The top ``row_limit`` leaf
    groups are joined back under every level via the NULL-safe double join, so
    subtotals cover only the kept groups and the result is capped at
    ``row_limit * number_of_levels``.
    """
    sql = _pivot_rollup_sql(row_limit=1000)

    assert "GROUPING SETS" in sql
    assert "LIMIT 1000" in sql
    # NULL-safe double join with marker columns, not IS NOT DISTINCT FROM, which
    # PostgreSQL cannot hash/merge join (it degenerates to a nested loop).
    assert "series_limit_null" in sql
    assert "superset_series_limit_match__" in sql
    assert "IS NOT DISTINCT FROM" not in sql
    assert (
        "series_limit.superset_series_limit_match__ = 1 OR "
        "series_limit_null.superset_series_limit_match__ = 1" in sql
    )


def test_get_sqla_query_grouping_sets_without_row_limit_is_unbounded() -> None:
    """
    With no row limit the rollup query keeps its original shape: no leaf-ranking
    join is added, so an unlimited pivot is byte-identical to before (#47655).
    """
    sql = _pivot_rollup_sql(row_limit=None)

    assert "GROUPING SETS" in sql
    assert "series_limit_null" not in sql
    assert "LIMIT" not in sql


@pytest.mark.parametrize("order_desc,direction", [(True, "DESC"), (False, "ASC")])
def test_get_sqla_query_grouping_sets_leaf_ranking_respects_time_filter_and_sort(
    order_desc: bool, direction: str
) -> None:
    """
    The leaf-ranking subquery ranks groups within the chart's time range and
    honors the sort direction (#47655 review): the time predicate lives in
    ``time_filters``, separate from the row filters, and an ascending pivot keeps
    the smallest groups, not the largest.
    """
    sql = _pivot_rollup_sql(row_limit=2, order_desc=order_desc, with_time=True)

    # Isolate the first leaf-ranking subquery joined back as series_limit.
    inner = sql.split("LEFT OUTER JOIN (", 1)[1].split(") AS series_limit", 1)[0]
    assert "ds >=" in inner
    assert f"ORDER BY mme_inner__ {direction}" in inner
    assert "LIMIT 2" in inner


def test_temporal_epoch_string_filter_is_coerced_for_bigquery() -> None:
    """
    Drill-to-detail can send JavaScript timestamp strings for temporal values.
    BigQuery DATE filters must receive a DATE literal instead of the raw string.
    """
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec
    from superset.models.helpers import ExploreMixin

    value = ExploreMixin.filter_values_handler(
        values="1778630400000",
        operator=FilterOperator.EQUALS,
        target_generic_type=GenericDataType.TEMPORAL,
        target_native_type="DATE",
        db_engine_spec=BigQueryEngineSpec,
    )

    assert isinstance(value, ColumnElement)
    assert str(value) == "CAST('2026-05-13' AS DATE)"


def test_temporal_negative_epoch_string_filter_is_coerced_for_bigquery() -> None:
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec
    from superset.models.helpers import ExploreMixin

    value = ExploreMixin.filter_values_handler(
        values="-1778630400000",
        operator=FilterOperator.EQUALS,
        target_generic_type=GenericDataType.TEMPORAL,
        target_native_type="DATE",
        db_engine_spec=BigQueryEngineSpec,
    )

    assert isinstance(value, ColumnElement)
    assert str(value) == "CAST('1913-08-22' AS DATE)"


@pytest.mark.parametrize("value", [1778630400000, 1778630400000.0])
def test_temporal_numeric_filter_is_coerced_for_bigquery(
    value: int | float,
) -> None:
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec
    from superset.models.helpers import ExploreMixin

    result = ExploreMixin.filter_values_handler(
        values=value,
        operator=FilterOperator.EQUALS,
        target_generic_type=GenericDataType.TEMPORAL,
        target_native_type="DATE",
        db_engine_spec=BigQueryEngineSpec,
    )

    assert isinstance(result, ColumnElement)
    assert str(result) == "CAST('2026-05-13' AS DATE)"


def test_temporal_overflow_epoch_filter_is_not_coerced() -> None:
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec
    from superset.models.helpers import ExploreMixin

    value = "999999999999999999999999999999999999999"

    result = ExploreMixin.filter_values_handler(
        values=value,
        operator=FilterOperator.EQUALS,
        target_generic_type=GenericDataType.TEMPORAL,
        target_native_type="DATE",
        db_engine_spec=BigQueryEngineSpec,
    )

    assert result == value


def test_temporal_epoch_filter_is_not_coerced_without_engine_literal() -> None:
    from superset.db_engine_specs.base import BaseEngineSpec
    from superset.models.helpers import ExploreMixin

    result = ExploreMixin.filter_values_handler(
        values="1778630400000",
        operator=FilterOperator.EQUALS,
        target_generic_type=GenericDataType.TEMPORAL,
        target_native_type="UNKNOWN_TYPE",
        db_engine_spec=BaseEngineSpec,
    )

    assert result == "1778630400000"


@pytest.mark.parametrize(
    "operator",
    [FilterOperator.IN, FilterOperator.NOT_IN],
)
def test_temporal_epoch_string_filter_list_is_coerced_for_bigquery(
    operator: FilterOperator,
) -> None:
    """
    Cross-filtering can send JavaScript timestamp strings inside IN lists.
    BigQuery DATE filters must receive DATE literals instead of raw strings.
    """
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec
    from superset.models.helpers import ExploreMixin

    values = ExploreMixin.filter_values_handler(
        values=["1777248000000"],
        operator=operator,
        target_generic_type=GenericDataType.TEMPORAL,
        target_native_type="DATE",
        is_list_target=True,
        db_engine_spec=BigQueryEngineSpec,
    )

    assert isinstance(values, list)
    assert len(values) == 1
    assert isinstance(values[0], ColumnElement)
    assert str(values[0]) == "CAST('2026-04-27' AS DATE)"


def test_temporal_epoch_string_filter_list_is_coerced_for_clickhouse() -> None:
    from superset.db_engine_specs.clickhouse import ClickHouseEngineSpec
    from superset.models.helpers import ExploreMixin

    values = ExploreMixin.filter_values_handler(
        values=["1777248000000"],
        operator=FilterOperator.IN,
        target_generic_type=GenericDataType.TEMPORAL,
        target_native_type="Date",
        is_list_target=True,
        db_engine_spec=ClickHouseEngineSpec,
    )

    assert isinstance(values, list)
    assert len(values) == 1
    assert isinstance(values[0], ColumnElement)
    assert str(values[0]) == "toDate('2026-04-27')"


@pytest.mark.parametrize(
    "operator",
    [FilterOperator.IN, FilterOperator.NOT_IN],
)
@pytest.mark.parametrize(
    "values",
    [[0, 1], [False, True], ["false", "true"]],
)
def test_boolean_filter_values_coerced_for_databricks(
    operator: FilterOperator,
    values: list[Any],
) -> None:
    """
    Native dashboard filters on boolean columns build `IN` clauses through
    `filter_values_handler` (#36765). Databricks rejects `col IN (0)` with
    DATATYPE_MISMATCH, and the Hive/Databricks drivers render bound Python
    booleans as integers, so values must coerce to boolean keywords.
    """
    from sqlalchemy import Boolean, Column

    from superset.db_engine_specs.databricks import DatabricksBaseEngineSpec
    from superset.db_engine_specs.spark import SparkEngineSpec
    from superset.models.helpers import ExploreMixin

    for db_engine_spec in (DatabricksBaseEngineSpec, SparkEngineSpec):
        coerced = ExploreMixin.filter_values_handler(
            values=values,
            operator=operator,
            target_generic_type=GenericDataType.BOOLEAN,
            is_list_target=True,
            db_engine_spec=db_engine_spec,
        )
        assert isinstance(coerced, list)
        assert len(coerced) == 2
        assert all(isinstance(value, ColumnElement) for value in coerced)
        # the coerced values compile to boolean keywords and never reach the
        # driver as bind parameters (which pyhive renders as 0/1)
        compiled = Column("is_test_user", Boolean).in_(coerced).compile()
        assert str(compiled) == "is_test_user IN (false, true)"
        assert compiled.params == {}


@pytest.mark.parametrize(
    "target_type,expected",
    [
        ("DATE", "TO_DATE('2026-05-13', 'YYYY-MM-DD')"),
        (
            "TIMESTAMP",
            "TO_TIMESTAMP('2026-05-13 00:00:00.000000', 'YYYY-MM-DD HH24:MI:SS.US')",
        ),
    ],
)
def test_temporal_epoch_string_filter_is_coerced_for_postgres(
    target_type: str,
    expected: str,
) -> None:
    from superset.db_engine_specs.postgres import PostgresEngineSpec
    from superset.models.helpers import ExploreMixin

    value = ExploreMixin.filter_values_handler(
        values="1778630400000",
        operator=FilterOperator.EQUALS,
        target_generic_type=GenericDataType.TEMPORAL,
        target_native_type=target_type,
        db_engine_spec=PostgresEngineSpec,
    )

    assert isinstance(value, ColumnElement)
    assert str(value) == expected


def test_temporal_epoch_string_filter_list_is_coerced_for_postgres() -> None:
    from superset.db_engine_specs.postgres import PostgresEngineSpec
    from superset.models.helpers import ExploreMixin

    values = ExploreMixin.filter_values_handler(
        values=["1777248000000"],
        operator=FilterOperator.IN,
        target_generic_type=GenericDataType.TEMPORAL,
        target_native_type="DATE",
        is_list_target=True,
        db_engine_spec=PostgresEngineSpec,
    )

    assert isinstance(values, list)
    assert len(values) == 1
    assert isinstance(values[0], ColumnElement)
    assert str(values[0]) == "TO_DATE('2026-04-27', 'YYYY-MM-DD')"


def test_non_temporal_numeric_string_filter_is_not_coerced() -> None:
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec
    from superset.models.helpers import ExploreMixin

    value = ExploreMixin.filter_values_handler(
        values="1778630400000",
        operator=FilterOperator.EQUALS,
        target_generic_type=GenericDataType.STRING,
        target_native_type="DATE",
        db_engine_spec=BigQueryEngineSpec,
    )

    assert value == "1778630400000"


def test_temporal_range_filter_value_is_not_coerced() -> None:
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec
    from superset.models.helpers import ExploreMixin

    value = ExploreMixin.filter_values_handler(
        values="No filter",
        operator=FilterOperator.TEMPORAL_RANGE,
        target_generic_type=GenericDataType.TEMPORAL,
        target_native_type="DATE",
        db_engine_spec=BigQueryEngineSpec,
    )

    assert value == "No filter"


@pytest.mark.parametrize(
    "target_type,expected",
    [
        (
            "DATETIME",
            "CAST('2026-05-13T14:30:00.123000' AS DATETIME)",
        ),
        (
            "TIMESTAMP",
            "CAST('2026-05-13T14:30:00.123000' AS TIMESTAMP)",
        ),
    ],
)
def test_temporal_epoch_string_filter_is_coerced_for_datetime_bigquery(
    target_type: str,
    expected: str,
) -> None:
    """Sub-second epoch precision survives DATETIME / TIMESTAMP coercion."""
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec
    from superset.models.helpers import ExploreMixin

    value = ExploreMixin.filter_values_handler(
        values="1778682600123",
        operator=FilterOperator.EQUALS,
        target_generic_type=GenericDataType.TEMPORAL,
        target_native_type=target_type,
        db_engine_spec=BigQueryEngineSpec,
    )

    assert isinstance(value, ColumnElement)
    assert str(value) == expected


def test_temporal_non_numeric_string_filter_is_not_coerced() -> None:
    """Non-integer temporal strings pass through without epoch coercion."""
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec
    from superset.models.helpers import ExploreMixin

    value = ExploreMixin.filter_values_handler(
        values="2025-12-20",
        operator=FilterOperator.EQUALS,
        target_generic_type=GenericDataType.TEMPORAL,
        target_native_type="DATE",
        db_engine_spec=BigQueryEngineSpec,
    )

    assert value == "2025-12-20"


def test_simple_metric_quotes_column_requiring_quoting(database: Database) -> None:
    """
    Regression for #30637: a SIMPLE adhoc metric that aggregates a column whose
    name requires identifier quoting (e.g. it contains a space) must render the
    column with the dialect's quote characters, otherwise the emitted SQL is
    invalid for dialects that need quoting.

    This exercises the metric compilation path named in the issue
    (``adhoc_metric_to_sqla`` -> ``TableColumn.get_sqla_col`` -> ``column()``),
    asserting the identifier is quoted rather than emitted bare.
    """
    from superset.connectors.sqla.models import SqlaTable, TableColumn

    column_name = "Amount HT"
    table = SqlaTable(
        database=database,
        schema=None,
        table_name="test_table",
        columns=[TableColumn(column_name=column_name, type="INTEGER")],
    )
    columns_by_name = {col.column_name: col for col in table.columns}

    metric: AdhocMetric = {
        "expressionType": "SIMPLE",
        "aggregate": "SUM",
        "column": {"column_name": column_name},
        "label": "total",
    }

    sqla_metric = table.adhoc_metric_to_sqla(metric, columns_by_name)

    with database.get_sqla_engine() as engine:
        dialect = engine.dialect

    rendered = str(
        sqla_metric.compile(dialect=dialect, compile_kwargs={"literal_binds": True})
    )

    # The spaced identifier must be quoted (double quotes for the SQLite/ANSI
    # dialect used here) and must never appear bare.
    assert f'"{column_name}"' in rendered, (
        f"Expected quoted identifier in rendered metric SQL, got: {rendered}"
    )
    assert f"SUM({column_name})" not in rendered, (
        f"Column requiring quoting was emitted unquoted: {rendered}"
    )


def test_explore_mixin_adhoc_metric_quotes_snowflake_query_column(
    database: Database,
) -> None:
    """
    ``ExploreMixin.adhoc_metric_to_sqla`` serves SQL Lab ``Query`` datasources,
    whose column names are the exact cursor names, so a lowercase Snowflake
    column stays quoted.
    """
    snowdialect = pytest.importorskip("snowflake.sqlalchemy.snowdialect")
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec
    from superset.models.helpers import ExploreMixin

    datasource = MagicMock()
    datasource.database = database
    datasource.db_engine_spec = SnowflakeEngineSpec
    datasource.normalize_columns = False
    datasource.sqla_aggregations = ExploreMixin.sqla_aggregations
    for method in ("adhoc_metric_to_sqla", "make_sqla_column_compatible"):
        setattr(datasource, method, getattr(ExploreMixin, method).__get__(datasource))

    metric: AdhocMetric = {
        "expressionType": "SIMPLE",
        "aggregate": "SUM",
        "column": {"column_name": "amount"},
        "label": "total",
    }

    # A SQL Lab ``Query`` has no ``is_virtual``.
    del datasource.is_virtual

    rendered = str(
        datasource.adhoc_metric_to_sqla(metric, {}).compile(
            dialect=snowdialect.SnowflakeDialect(),
            compile_kwargs={"literal_binds": True},
        )
    )

    assert 'sum("amount")' in rendered


@pytest.mark.parametrize(
    "column_name,expected",
    [("name", "name"), ("NAME", '"NAME"')],
)
@pytest.mark.parametrize("datasource_kind", ["physical", "virtual", "query"])
def test_convert_tbl_column_snowflake_quotes_only_exact_names(
    database: Database,
    mocker: MockerFixture,
    column_name: str,
    expected: str,
    datasource_kind: str,
) -> None:
    """
    Physical metadata uses dialect quoting; virtual and Query names are exact.
    """
    snowdialect = pytest.importorskip("snowflake.sqlalchemy.snowdialect")
    from superset.connectors.sqla.models import SqlaTable, TableColumn
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec
    from superset.models.core import Database
    from superset.models.sql_lab import Query

    mocker.patch.object(
        Database,
        "get_db_engine_spec",
        return_value=SnowflakeEngineSpec,
    )
    table = SqlaTable(
        database=database,
        table_name="bug_test",
        normalize_columns=False,
    )
    tbl_column = TableColumn(column_name=column_name, type="VARCHAR", table=table)

    if datasource_kind == "virtual":
        table.sql = 'SELECT name AS "name" FROM iris'
    datasource = Query(database=database) if datasource_kind == "query" else table
    if datasource_kind != "physical":
        expected = f'"{column_name}"'

    rendered = str(
        datasource.convert_tbl_column_to_sqla_col(tbl_column).compile(
            dialect=snowdialect.SnowflakeDialect(),
            compile_kwargs={"literal_binds": True},
        )
    )

    assert rendered == expected


@pytest.mark.parametrize(
    "native_type",
    [
        "UUID",
        "uuid",
        "Nullable(UUID)",
        "uniqueidentifier",
        "LowCardinality(UUID)",
        "LowCardinality(Nullable(UUID))",
    ],
)
@pytest.mark.parametrize(
    "op",
    ["LIKE", "ILIKE", "NOT LIKE", "NOT ILIKE"],
)
def test_like_filter_on_uuid_column_casts_to_string(
    database: Database, native_type: str, op: str
) -> None:
    """
    LIKE-family filters on native UUID columns must cast the column to string.

    UUID columns map to ``GenericDataType.STRING``, so the generic-type guard
    alone skips the string cast — but engines such as PostgreSQL and ClickHouse
    reject LIKE/ILIKE against a raw UUID column (issue #41795: table chart
    server-pagination search fails with e.g. "Illegal type UUID of argument of
    function ilike"). The native column type must force the cast.
    """
    from superset.connectors.sqla.models import SqlaTable, TableColumn

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[TableColumn(column_name="event_id", type=native_type)],
    )

    result = table.get_sqla_query(
        columns=["event_id"],
        metrics=[],
        extras={},
        filter=[{"col": "event_id", "op": op, "val": "abc%"}],
        granularity=None,
        is_timeseries=False,
        orderby=[],
    )
    whereclause: ColumnElement = result.sqla_query.whereclause
    assert any(isinstance(node, Cast) for node in iterate(whereclause)), (
        f"Expected a Cast node in the filter expression: {whereclause}"
    )


@pytest.mark.parametrize(
    "native_type",
    ["TIME", "time", "TIME WITH TIME ZONE", "time(3)", "INTERVAL", "interval"],
)
@pytest.mark.parametrize(
    "op",
    ["LIKE", "ILIKE", "NOT LIKE", "NOT ILIKE"],
)
def test_like_filter_on_time_column_casts_to_string(
    database: Database, native_type: str, op: str
) -> None:
    """
    LIKE-family filters on TIME columns must cast the column to string.

    TIME (time of day only) maps to ``GenericDataType.STRING`` rather than
    temporal, so the generic-type guard alone skips the string cast, but
    PostgreSQL rejects LIKE/ILIKE against a raw TIME column ("operator does
    not exist: time ~~* unknown"). Like native UUID columns, it gets the cast.
    """
    from superset.connectors.sqla.models import SqlaTable, TableColumn

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[TableColumn(column_name="opens_at", type=native_type)],
    )

    result = table.get_sqla_query(
        columns=["opens_at"],
        metrics=[],
        extras={},
        filter=[{"col": "opens_at", "op": op, "val": "09:%"}],
        granularity=None,
        is_timeseries=False,
        orderby=[],
    )
    whereclause: ColumnElement = result.sqla_query.whereclause
    assert any(isinstance(node, Cast) for node in iterate(whereclause)), (
        f"Expected a Cast node in the filter expression: {whereclause}"
    )


@pytest.mark.parametrize(
    ("native_type", "expects_cast"),
    [("TIME", True), ("time(3)", True), ("INTERVAL", True), ("TEXT", False)],
)
@pytest.mark.parametrize("op", ["LIKE", "ILIKE", "NOT LIKE", "NOT ILIKE"])
def test_like_filter_on_adhoc_column_follows_dataset_column_type(
    database: Database, native_type: str, expects_cast: bool, op: str
) -> None:
    """
    An adhoc (dict) filter column that refers to a dataset column has no native
    type in the filter loop, so the LIKE cast decision falls back to the
    SQLAlchemy type of the expression: a TIME column is cast, a string column
    is not.
    """
    from superset.connectors.sqla.models import SqlaTable, TableColumn

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[TableColumn(column_name="opens_at", type=native_type)],
    )

    result = table.get_sqla_query(
        columns=["opens_at"],
        metrics=[],
        extras={},
        filter=[
            {
                "col": AdhocColumn(
                    label="opens_at",
                    sqlExpression="opens_at",
                ),
                "op": op,
                "val": "09:%",
            }
        ],
        granularity=None,
        is_timeseries=False,
        orderby=[],
    )
    whereclause: ColumnElement = result.sqla_query.whereclause
    has_cast = any(isinstance(node, Cast) for node in iterate(whereclause))
    assert has_cast is expects_cast, str(whereclause)


@pytest.mark.parametrize(
    ("probed_type", "expects_cast"),
    [
        ("TIME", True),
        ("TIME WITH TIME ZONE", True),
        ("INTERVAL", True),
        ("VARCHAR", False),
    ],
)
@pytest.mark.parametrize("op", ["LIKE", "ILIKE", "NOT LIKE", "NOT ILIKE"])
def test_like_filter_on_adhoc_expression_follows_probed_type(
    database: Database, probed_type: str, expects_cast: bool, op: str
) -> None:
    """
    An inline adhoc filter expression that isn't a dataset column (such as
    ``CAST(ts AS TIME)``) only learns its type from the DB probe. A probed TIME
    expression is cast to a string for LIKE/ILIKE, a probed string one is not.
    """
    from superset.connectors.sqla.models import SqlaTable, TableColumn

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[TableColumn(column_name="ts", type="TIMESTAMP", is_dttm=True)],
    )

    def fake_get_columns_description(
        db: object, catalog: object, schema: object, sql: str
    ) -> list[dict[str, object]]:
        spec = table.db_engine_spec.get_column_spec(native_type=probed_type)
        return [
            {
                "column_name": "opens_at",
                "name": "opens_at",
                "type": probed_type,
                "type_generic": spec.generic_type if spec else None,
                "is_dttm": False,
            }
        ]

    with patch(
        "superset.connectors.sqla.models.get_columns_description",
        side_effect=fake_get_columns_description,
    ):
        result = table.get_sqla_query(
            columns=["ts"],
            metrics=[],
            extras={},
            filter=[
                {
                    "col": AdhocColumn(
                        label="opens_at",
                        sqlExpression="CAST(ts AS TIME)",
                    ),
                    "op": op,
                    "val": "09:%",
                }
            ],
            granularity=None,
            is_timeseries=False,
            orderby=[],
        )
    whereclause: ColumnElement = result.sqla_query.whereclause
    has_cast = any(isinstance(node, Cast) for node in iterate(whereclause))
    assert has_cast is expects_cast, str(whereclause)


def test_like_filter_on_string_column_does_not_cast(database: Database) -> None:
    """
    LIKE-family filters on plain string columns must not add a redundant cast.
    """
    from superset.connectors.sqla.models import SqlaTable, TableColumn

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[TableColumn(column_name="b", type="TEXT")],
    )

    result = table.get_sqla_query(
        columns=["b"],
        metrics=[],
        extras={},
        filter=[{"col": "b", "op": "ILIKE", "val": "abc%"}],
        granularity=None,
        is_timeseries=False,
        orderby=[],
    )
    whereclause: ColumnElement = result.sqla_query.whereclause
    assert not any(isinstance(node, Cast) for node in iterate(whereclause)), (
        f"Unexpected Cast node in the filter expression: {whereclause}"
    )


# Rows used by the NULL-handling tests for negated filters. ``state`` is the
# column that is selected back out; the other columns are the filter targets for
# the column-type cases (``ip`` and ``port`` carry the advanced data types). The
# last row is NULL in every filtered column.
_NEGATION_COLUMNS = ("id", "state", "n", "flag", "ts", "uid", "ip", "port")
_NEGATION_ROWS = [
    (
        1,
        "CA",
        1,
        1,
        "2024-01-01 00:00:00",
        "aaaaaaaa-0000-0000-0000-000000000001",
        16843009,  # 1.1.1.1
        80,
    ),
    (
        2,
        "NY",
        2,
        0,
        "2024-02-01 00:00:00",
        "bbbbbbbb-0000-0000-0000-000000000002",
        3232235777,  # 192.168.1.1
        443,
    ),
    (
        3,
        "TX",
        3,
        0,
        "2024-03-01 00:00:00",
        "cccccccc-0000-0000-0000-000000000003",
        3232236033,  # 192.168.2.1
        8080,
    ),
    (4, None, None, None, None, None, None, None),
]


def _negation_table(database: Database) -> SqlaTable:
    """Create ``negation_t`` holding the ``_NEGATION_ROWS`` and register it."""
    from sqlalchemy import text

    from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn

    with database.get_sqla_engine() as engine:
        with engine.begin() as connection:
            connection.execute(text("DROP TABLE IF EXISTS negation_t"))
            connection.execute(
                text(
                    "CREATE TABLE negation_t (id INTEGER, state TEXT, n INTEGER, "
                    "flag BOOLEAN, ts TIMESTAMP, uid UUID, ip INTEGER, port INTEGER, "
                    "state_copy TEXT)"
                )
            )
            for row in _NEGATION_ROWS:
                connection.execute(
                    text(
                        "INSERT INTO negation_t "
                        "(id, state, n, flag, ts, uid, ip, port) "
                        "VALUES (:id, :state, :n, :flag, :ts, :uid, :ip, :port)"
                    ),
                    dict(zip(_NEGATION_COLUMNS, row, strict=True)),
                )
            connection.execute(text("UPDATE negation_t SET state_copy = state"))

    return SqlaTable(
        database=database,
        schema=None,
        table_name="negation_t",
        columns=[
            TableColumn(column_name="id", type="INTEGER"),
            TableColumn(column_name="state", type="TEXT"),
            TableColumn(column_name="n", type="INTEGER"),
            TableColumn(column_name="flag", type="BOOLEAN"),
            TableColumn(column_name="ts", type="TIMESTAMP", is_dttm=True),
            TableColumn(column_name="uid", type="UUID"),
            TableColumn(
                column_name="ip", type="INTEGER", advanced_data_type="internet_address"
            ),
            TableColumn(column_name="port", type="INTEGER", advanced_data_type="port"),
            TableColumn(
                column_name="state_copy",
                type="TEXT",
                advanced_data_type="null_aware_type",
            ),
            TableColumn(
                column_name="upper_state", type="TEXT", expression="UPPER(state)"
            ),
        ],
        metrics=[SqlMetric(metric_name="sum_n", expression="SUM(n)")],
    )


def _run_negation_query(
    database: Database, table: SqlaTable, flt: QueryObjectFilterClause, **kwargs: Any
) -> tuple[str, set[str | None]]:
    """
    Build ``flt`` with the real ``get_sqla_query``, compile it and run it on
    SQLite. Returns the compiled SQL and the ``state`` values of the surviving
    rows (``None`` for the all-NULL row).
    """
    query = table.get_sqla_query(
        **{
            "columns": ["state"],
            "metrics": [],
            "extras": {},
            "filter": [flt],
            "granularity": None,
            "is_timeseries": False,
            **kwargs,
        }
    )
    sql = database.compile_sqla_query(query.sqla_query)
    with database.get_sqla_engine() as engine:
        with engine.connect() as connection:
            return sql, {row[0] for row in connection.exec_driver_sql(sql).fetchall()}


def _states_matching_filter(
    database: Database, flt: QueryObjectFilterClause
) -> set[str | None]:
    """The ``state`` values of the ``_NEGATION_ROWS`` that survive ``flt``."""
    return _run_negation_query(database, _negation_table(database), flt)[1]


@pytest.mark.parametrize(
    "flt",
    [
        pytest.param({"col": "state", "op": "!=", "val": "CA"}, id="not-equals-text"),
        pytest.param(
            {"col": "state", "op": "NOT LIKE", "val": "%C%"}, id="not-like-text"
        ),
        pytest.param(
            {"col": "state", "op": "NOT ILIKE", "val": "%c%"}, id="not-ilike-text"
        ),
    ],
)
def test_negated_filter_keeps_null_rows(
    database: Database, flt: QueryObjectFilterClause
) -> None:
    """
    ``!=``, ``NOT LIKE`` and ``NOT ILIKE`` only exclude the rows they name.

    In SQL ``NULL != 'CA'`` is not true, so a bare ``state != 'CA'`` would also
    drop the row whose ``state`` is NULL. A negated filter must keep it.
    """
    assert _states_matching_filter(database, flt) == {"NY", "TX", None}


@pytest.mark.parametrize(
    "flt",
    [
        pytest.param({"col": "n", "op": "!=", "val": 1}, id="not-equals-numeric"),
        pytest.param({"col": "n", "op": "!=", "val": "1"}, id="not-equals-numeric-str"),
        pytest.param({"col": "flag", "op": "!=", "val": True}, id="not-equals-boolean"),
        pytest.param(
            {"col": "ts", "op": "!=", "val": "2024-01-01 00:00:00"},
            id="not-equals-temporal",
        ),
        pytest.param(
            {"col": "upper_state", "op": "!=", "val": "CA"},
            id="not-equals-calculated-column",
        ),
        pytest.param(
            {
                "col": {
                    "expressionType": "SQL",
                    "sqlExpression": "UPPER(state)",
                    "label": "upper_state_expr",
                },
                "op": "!=",
                "val": "CA",
            },
            id="not-equals-adhoc-sql-column",
        ),
        pytest.param(
            {"col": "n", "op": "NOT LIKE", "val": "1%"},
            id="not-like-numeric-cast-to-string",
        ),
        pytest.param(
            {"col": "n", "op": "NOT ILIKE", "val": "1%"},
            id="not-ilike-numeric-cast-to-string",
        ),
        pytest.param(
            {"col": "uid", "op": "NOT LIKE", "val": "aaaaaaaa%"},
            id="not-like-uuid-cast-to-string",
        ),
        pytest.param(
            {"col": "uid", "op": "NOT ILIKE", "val": "AAAAAAAA%"},
            id="not-ilike-uuid-cast-to-string",
        ),
    ],
)
def test_negated_filter_keeps_null_rows_across_column_types(
    database: Database, flt: QueryObjectFilterClause
) -> None:
    """
    The NULL row is kept for numeric, boolean, temporal, UUID, calculated and
    ad-hoc SQL expression columns, including the LIKE paths that cast the column
    to a string first.
    """
    assert _states_matching_filter(database, flt) == {"NY", "TX", None}


@pytest.mark.parametrize(
    "flt, expected",
    [
        pytest.param({"col": "state", "op": "==", "val": "CA"}, {"CA"}, id="equals"),
        pytest.param({"col": "state", "op": "IN", "val": ["CA"]}, {"CA"}, id="in"),
        pytest.param({"col": "state", "op": "LIKE", "val": "%C%"}, {"CA"}, id="like"),
        pytest.param({"col": "state", "op": "ILIKE", "val": "%c%"}, {"CA"}, id="ilike"),
        pytest.param(
            {"col": "state", "op": "IS NULL", "val": None}, {None}, id="is-null"
        ),
        pytest.param(
            {"col": "state", "op": "IS NOT NULL", "val": None},
            {"CA", "NY", "TX"},
            id="is-not-null",
        ),
        pytest.param(
            {"col": "n", "op": ">", "val": 1}, {"NY", "TX"}, id="greater-than"
        ),
        pytest.param(
            {"col": "state", "op": "NOT IN", "val": ["CA", None]},
            {"NY", "TX"},
            id="not-in-with-explicit-null-operand",
        ),
        pytest.param(
            {"col": "state", "op": "!=", "val": None},
            {"CA", "NY", "TX"},
            id="not-equals-null-operand",
        ),
        pytest.param(
            {"col": "state", "op": "!=", "val": "<NULL>"},
            {"CA", "NY", "TX"},
            id="not-equals-null-marker-operand",
        ),
        pytest.param(
            {"col": "state", "op": "==", "val": None},
            {None},
            id="equals-null-operand",
        ),
    ],
)
def test_filters_with_unchanged_null_semantics(
    database: Database, flt: QueryObjectFilterClause, expected: set[str | None]
) -> None:
    """
    Operators that are not negated comparisons, and negated operators given an
    explicit NULL operand, keep their NULL handling: ``!= NULL`` still means
    ``IS NOT NULL`` and ``NOT IN (..., NULL)`` still excludes the NULL row.
    """
    assert _states_matching_filter(database, flt) == expected


@pytest.mark.parametrize(
    "flt",
    [
        pytest.param({"col": "state", "op": "!=", "val": ""}, id="empty-string"),
        pytest.param({"col": "n", "op": "!=", "val": 0}, id="zero"),
        pytest.param({"col": "flag", "op": "!=", "val": False}, id="false"),
        pytest.param({"col": "state", "op": "!=", "val": ["XX"]}, id="one-item-list"),
        pytest.param(
            {"col": "state", "op": "!=", "val": ["XX", "CA"]}, id="multi-item-list"
        ),
    ],
)
def test_negated_filter_with_falsy_or_list_operand_keeps_null_rows(
    database: Database, flt: QueryObjectFilterClause
) -> None:
    """
    A falsy operand (``0``, ``False``, ``""``) is a real value, not an absent one,
    so the NULL row is kept. A list operand for a scalar ``!=`` collapses to its
    first item and is treated the same way.
    """
    states = _states_matching_filter(database, flt)
    assert None in states


@pytest.mark.parametrize("val", [[], [None]], ids=["empty-list", "list-of-null"])
def test_not_equals_with_empty_operand_stays_is_not_null(
    database: Database, val: list[None]
) -> None:
    """A list operand with no usable item collapses to NULL and stays IS NOT NULL."""
    flt = cast(QueryObjectFilterClause, {"col": "state", "op": "!=", "val": val})
    assert _states_matching_filter(database, flt) == {"CA", "NY", "TX"}


def test_not_equals_on_metric_keeps_null_aggregates(database: Database) -> None:
    """
    A ``!=`` filter on a metric is applied in HAVING; a group whose aggregate is
    NULL is kept alongside the groups with a different aggregate.
    """
    table = _negation_table(database)
    # SUM(n) per state: CA=1, NY=2, TX=3, NULL state -> NULL
    sql, states = _run_negation_query(
        database,
        table,
        {"col": "sum_n", "op": "!=", "val": 1},
        columns=[],
        groupby=["state"],
        metrics=["sum_n"],
    )
    assert "HAVING" in sql
    assert states == {"NY", "TX", None}


@pytest.mark.parametrize(
    "flt, expected",
    [
        pytest.param(
            {"col": "sum_n", "op": "==", "val": 1}, {"CA"}, id="equals-aggregate"
        ),
        pytest.param(
            {"col": "sum_n", "op": "!=", "val": None},
            {"CA", "NY", "TX"},
            id="not-equals-null-operand",
        ),
    ],
)
def test_metric_filters_with_unchanged_null_semantics(
    database: Database, flt: QueryObjectFilterClause, expected: set[str | None]
) -> None:
    """``==`` on a metric and ``!= NULL`` on a metric keep their behavior."""
    _, states = _run_negation_query(
        database,
        _negation_table(database),
        flt,
        columns=[],
        groupby=["state"],
        metrics=["sum_n"],
    )
    assert states == expected


@pytest.mark.parametrize(
    "flt, null_target",
    [
        pytest.param(
            {"col": "upper_state", "op": "!=", "val": "CA"},
            r"my_isnull\(\(?UPPER\(state\)\)?\)",
            id="not-equals-calculated-column",
        ),
        pytest.param(
            {"col": "n", "op": "NOT LIKE", "val": "1%"},
            r"my_isnull\(n\)",
            id="not-like-checks-column-before-cast",
        ),
        pytest.param(
            {"col": "n", "op": "NOT ILIKE", "val": "1%"},
            r"my_isnull\(n\)",
            id="not-ilike-checks-column-before-cast",
        ),
        pytest.param(
            {"col": "state", "op": "!=", "val": "CA"},
            r"my_isnull\(state\)",
            id="not-equals-plain-column",
        ),
    ],
)
def test_negated_filter_null_check_uses_engine_spec_hook(
    mocker: MockerFixture,
    database: Database,
    flt: QueryObjectFilterClause,
    null_target: str,
) -> None:
    """
    The NULL check comes from the engine spec's ``handle_null_filter`` hook, so
    engines with their own NULL syntax (e.g. KQL ``isnull(col)``) get it, and it
    is applied to the filtered column itself rather than to its string cast.
    """
    from sqlalchemy import func

    from superset.connectors.sqla.models import SqlaTable
    from superset.db_engine_specs.sqlite import SqliteEngineSpec

    class NullFunctionEngineSpec(SqliteEngineSpec):
        @classmethod
        def handle_null_filter(cls, sqla_col: Any, op: FilterOperator) -> Any:
            if op == FilterOperator.IS_NULL:
                return func.my_isnull(sqla_col)
            return super().handle_null_filter(sqla_col, op)

    mocker.patch.object(
        SqlaTable, "db_engine_spec", new=property(lambda self: NullFunctionEngineSpec)
    )
    table = _negation_table(database)
    query = table.get_sqla_query(
        columns=["state"],
        metrics=[],
        extras={},
        filter=[flt],
        granularity=None,
        is_timeseries=False,
    )
    sql = database.compile_sqla_query(query.sqla_query)

    assert re.search(null_target, sql), sql
    assert "IS NULL" not in sql.upper()


@pytest.fixture
def advanced_data_types(mocker: MockerFixture) -> None:
    mocker.patch(
        "superset.models.helpers.feature_flag_manager.is_feature_enabled",
        side_effect=lambda feature: feature == "ENABLE_ADVANCED_DATA_TYPES",
    )


@pytest.mark.usefixtures("advanced_data_types")
@pytest.mark.parametrize(
    "flt",
    [
        pytest.param({"col": "ip", "op": "!=", "val": "1.1.1.1"}, id="ip-not-equals"),
        pytest.param({"col": "ip", "op": "NOT IN", "val": ["1.1.1.1"]}, id="ip-not-in"),
        pytest.param({"col": "port", "op": "!=", "val": "80"}, id="port-not-equals"),
    ],
)
def test_negated_advanced_data_type_filter_keeps_null_rows(
    database: Database, flt: QueryObjectFilterClause
) -> None:
    """``!=`` / ``NOT IN`` on internet address and port columns keep NULL rows."""
    states = _states_matching_filter(database, flt)
    assert None in states
    assert "CA" not in states


@pytest.mark.usefixtures("advanced_data_types")
@pytest.mark.parametrize(
    "flt, expected_with_null",
    [
        pytest.param(
            {"col": "ip", "op": "!=", "val": "192.168.1.0/24"},
            {"CA", "TX", None},
            id="ip-not-equals-cidr-range",
        ),
        pytest.param(
            {"col": "port", "op": "NOT IN", "val": ["80", "443"]},
            {"TX", None},
            id="port-not-in-multiple",
        ),
    ],
)
def test_negated_advanced_data_type_filter_keeps_null_rows_with_ranges_and_lists(
    database: Database,
    flt: QueryObjectFilterClause,
    expected_with_null: set[str | None],
) -> None:
    """The CIDR-range ``!=`` and multi-value port ``NOT IN`` forms keep NULL rows."""
    assert _states_matching_filter(database, flt) == expected_with_null


@pytest.mark.usefixtures("advanced_data_types")
def test_ip_not_in_cidr_range_keeps_null_row(database: Database) -> None:
    """The NULL row survives a CIDR-range ``NOT IN``."""
    flt: QueryObjectFilterClause = {
        "col": "ip",
        "op": "NOT IN",
        "val": ["192.168.1.0/24"],
    }
    assert None in _states_matching_filter(database, flt)


@pytest.mark.usefixtures("advanced_data_types")
@pytest.mark.parametrize(
    "flt, expected",
    [
        pytest.param(
            {"col": "ip", "op": "==", "val": "1.1.1.1"}, {"CA"}, id="ip-equals"
        ),
        pytest.param({"col": "ip", "op": "IN", "val": ["1.1.1.1"]}, {"CA"}, id="ip-in"),
        pytest.param(
            {"col": "ip", "op": "==", "val": "192.168.1.0/24"},
            {"NY"},
            id="ip-equals-cidr-range",
        ),
        pytest.param(
            {"col": "port", "op": "==", "val": "80"}, {"CA"}, id="port-equals"
        ),
        pytest.param(
            {"col": "port", "op": "IN", "val": ["80", "443"]},
            {"CA", "NY"},
            id="port-in",
        ),
    ],
)
def test_advanced_data_type_filters_with_unchanged_null_semantics(
    database: Database, flt: QueryObjectFilterClause, expected: set[str | None]
) -> None:
    """Non-negated operators on advanced data type columns are unchanged."""
    assert _states_matching_filter(database, flt) == expected


@pytest.mark.usefixtures("advanced_data_types")
def test_ip_not_in_cidr_range_non_null_rows_unchanged(database: Database) -> None:
    """
    A CIDR-range ``NOT IN`` matches the non-NULL rows outside the range: the
    range exclusion is ``(col > end) OR (col < start)``, so the rows below and
    above ``192.168.1.0/24`` match and only the row inside the range is excluded.
    """
    flt: QueryObjectFilterClause = {
        "col": "ip",
        "op": "NOT IN",
        "val": ["192.168.1.0/24"],
    }
    assert _states_matching_filter(database, flt) - {None} == {"CA", "TX"}


@pytest.fixture
def null_aware_advanced_data_type(
    mocker: MockerFixture, advanced_data_types: None
) -> None:
    """
    Register a custom advanced data type whose translation understands NULL
    operands: ``!= NULL`` / ``NOT IN (NULL)`` become ``IS NOT NULL`` (the plugin
    request contract allows NULL values).
    """
    from flask import current_app
    from sqlalchemy import and_

    from superset.advanced_data_type.types import (
        AdvancedDataType,
        AdvancedDataTypeRequest,
        AdvancedDataTypeResponse,
    )

    def translate_type(req: AdvancedDataTypeRequest) -> AdvancedDataTypeResponse:
        return {
            "values": list(req["values"]),
            "error_message": "",
            "display_value": "",
            "valid_filter_operators": [],
        }

    def translate_filter(col: Any, op: FilterOperator, values: list[Any]) -> Any:
        non_null = [value for value in values if value is not None]
        if op == FilterOperator.EQUALS:
            return col == values[0]
        if op == FilterOperator.IN:
            return col.in_(non_null)
        if op == FilterOperator.NOT_EQUALS:
            return col.isnot(None) if values[0] is None else col != values[0]
        if not non_null:
            return col.isnot(None)
        if len(non_null) < len(values):
            return and_(col.isnot(None), ~col.in_(non_null))
        return ~col.in_(non_null)

    mocker.patch.dict(
        current_app.config["ADVANCED_DATA_TYPES"],
        {
            "null_aware_type": AdvancedDataType(
                verbose_name="null aware",
                description="translates NULL operands itself",
                valid_data_types=["str"],
                translate_type=translate_type,
                translate_filter=translate_filter,
            )
        },
    )


@pytest.mark.usefixtures("null_aware_advanced_data_type")
@pytest.mark.parametrize(
    "flt, expected",
    [
        pytest.param(
            {"col": "state_copy", "op": "!=", "val": None},
            {"CA", "NY", "TX"},
            id="not-equals-null-operand",
        ),
        pytest.param(
            {"col": "state_copy", "op": "NOT IN", "val": [None]},
            {"CA", "NY", "TX"},
            id="not-in-only-null",
        ),
        pytest.param(
            {"col": "state_copy", "op": "NOT IN", "val": ["CA", None]},
            {"NY", "TX"},
            id="not-in-with-explicit-null",
        ),
        pytest.param(
            {"col": "state_copy", "op": "==", "val": "CA"}, {"CA"}, id="equals"
        ),
    ],
)
def test_custom_advanced_data_type_explicit_null_translation_is_not_wrapped(
    database: Database, flt: QueryObjectFilterClause, expected: set[str | None]
) -> None:
    """
    A plugin that translates an explicit NULL operand itself (``IS NOT NULL``) is
    not wrapped with a keep-NULL disjunct, which would make it match every row.
    """
    assert _states_matching_filter(database, flt) == expected


@pytest.mark.usefixtures("null_aware_advanced_data_type")
@pytest.mark.parametrize(
    "flt",
    [
        pytest.param({"col": "state_copy", "op": "!=", "val": "CA"}, id="not-equals"),
        pytest.param({"col": "state_copy", "op": "NOT IN", "val": ["CA"]}, id="not-in"),
    ],
)
def test_custom_advanced_data_type_negation_with_value_keeps_null_rows(
    database: Database, flt: QueryObjectFilterClause
) -> None:
    """The same plugin, given a non-NULL operand, gets its negation wrapped."""
    assert _states_matching_filter(database, flt) == {"NY", "TX", None}


def test_get_sqla_query_calculated_column_inlined_in_raw_records(
    database: Database,
) -> None:
    """Regression test for #34784: a calculated column selected as an adhoc
    column in a raw-records query (no groupby/metrics) must have its stored
    SQL expression inlined, not emitted as a bare column reference."""
    from superset.connectors.sqla.models import SqlaTable, TableColumn

    table: SqlaTable = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[
            TableColumn(column_name="a", type="INTEGER"),
            TableColumn(column_name="b", type="TEXT"),
            TableColumn(
                column_name="name_test",
                type="TEXT",
                expression="CASE WHEN a > 0 THEN 'positive' ELSE 'non-positive' END",
            ),
        ],
    )

    # No metrics/groupby => the ``elif columns:`` branch runs.
    adhoc_col: AdhocColumn = {
        "sqlExpression": "name_test",
        "label": "name_test",
        "isColumnReference": True,
    }
    sqlaq: SqlaQuery = table.get_sqla_query(
        columns=[adhoc_col],
        is_timeseries=False,
        row_limit=10,
    )

    with database.get_sqla_engine() as engine:
        sql: str = str(
            sqlaq.sqla_query.compile(
                dialect=engine.dialect,
                compile_kwargs={"literal_binds": True},
            )
        )

    # The stored expression must be inlined rather than emitted as a bare
    # ``name_test`` reference.
    assert "CASE WHEN a > 0" in sql
    assert "'positive'" in sql
    assert "'non-positive'" in sql


def test_values_for_column_uses_read_limit_retry(
    mocker: MockerFixture,
    database: Database,
) -> None:
    """
    Physical-table datasets run filter-value SQL through the database
    read-limit retry so engines like ClickHouse can bound the read when the
    engine rejects it.
    """
    import pandas as pd

    from superset.connectors.sqla.models import SqlaTable, TableColumn

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[TableColumn(column_name="a")],
    )

    retry = mocker.patch.object(
        database,
        "run_with_sampling_read_limit_retry",
        side_effect=lambda sql, run: run(sql),
    )
    with patch(
        "pandas.read_sql_query",
        return_value=pd.DataFrame({"column_values": [1]}),
    ):
        table.values_for_column("a")

    retry.assert_called_once()


def test_values_for_column_virtual_dataset_skips_read_limit_retry(
    mocker: MockerFixture,
    database: Database,
) -> None:
    """
    Virtual datasets embed user-authored SQL and must stay governed by
    operator read limits.
    """
    import pandas as pd

    from superset.connectors.sqla.models import SqlaTable, TableColumn

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="virtual_t",
        sql="SELECT a FROM t",
        columns=[TableColumn(column_name="a")],
    )

    retry = mocker.patch.object(
        database,
        "run_with_sampling_read_limit_retry",
        side_effect=lambda sql, run: run(sql),
    )
    with patch(
        "pandas.read_sql_query",
        return_value=pd.DataFrame({"column_values": [1]}),
    ):
        table.values_for_column("a")

    retry.assert_not_called()


def test_get_query_str_extended_does_not_alter_system_sampling_sql(
    database: Database,
) -> None:
    """
    The bounded-read override is a retry-time concern; the generated (and
    user-visible) statement for a samples request must stay unmodified.
    """
    from superset.connectors.sqla.models import SqlaTable, TableColumn

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[TableColumn(column_name="a")],
    )

    query_str_ext = table.get_query_str_extended(
        {
            "columns": ["a"],
            "extras": {"system_sampling": True},
            "is_timeseries": False,
            "row_limit": 10,
        }
    )
    assert "SETTINGS" not in query_str_ext.sql


def test_query_system_sampling_uses_read_limit_retry(
    mocker: MockerFixture,
    database: Database,
) -> None:
    """
    The system_sampling extras marker (set by the samples query action)
    routes execution through the read-limit retry; ordinary chart queries
    are untouched.
    """
    import pandas as pd

    from superset.connectors.sqla.models import SqlaTable, TableColumn

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[TableColumn(column_name="a")],
    )
    retry = mocker.patch.object(
        database,
        "run_with_sampling_read_limit_retry",
        side_effect=lambda sql, run: run(sql),
    )
    mocker.patch.object(database, "get_df", return_value=pd.DataFrame({"a": [1]}))

    table.query(
        {
            "columns": ["a"],
            "extras": {"system_sampling": True},
            "is_timeseries": False,
            "row_limit": 10,
        }
    )
    retry.assert_called_once()

    retry.reset_mock()
    table.query({"columns": ["a"], "is_timeseries": False, "row_limit": 10})
    retry.assert_not_called()


def test_query_system_sampling_skips_virtual_dataset(
    mocker: MockerFixture,
    database: Database,
) -> None:
    """
    Even sample requests do not receive the retry on virtual datasets.
    """
    import pandas as pd

    from superset.connectors.sqla.models import SqlaTable, TableColumn

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="virtual_t",
        sql="SELECT a FROM t",
        columns=[TableColumn(column_name="a")],
    )
    retry = mocker.patch.object(
        database,
        "run_with_sampling_read_limit_retry",
        side_effect=lambda sql, run: run(sql),
    )
    mocker.patch.object(database, "get_df", return_value=pd.DataFrame({"a": [1]}))

    table.query(
        {
            "columns": ["a"],
            "extras": {"system_sampling": True},
            "is_timeseries": False,
            "row_limit": 10,
        }
    )
    retry.assert_not_called()


def test_select_star_returns_unmodified_sql(
    mocker: MockerFixture,
    database: Database,
) -> None:
    """
    select_star output is displayed in SQL Lab, returned by the API, and
    persisted as CTAS result-fetch SQL, so it must never carry the
    bounded-read override.
    """
    from superset.sql.parse import Table

    retry_sql = mocker.patch.object(database, "sampling_read_limit_retry_sql")
    sql = database.select_star(Table("t"), limit=10, latest_partition=False)

    retry_sql.assert_not_called()
    assert "SETTINGS" not in sql


def test_adhoc_type_probe_does_not_get_sampling_retry(
    mocker: MockerFixture,
    database: Database,
) -> None:
    """
    The adhoc expression type probe is a zero-row WHERE FALSE query and must
    never be routed through the sampling read-limit retry.
    """
    from superset.connectors.sqla.models import SqlaTable, TableColumn

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[TableColumn(column_name="a", type="INTEGER")],
    )
    retry = mocker.patch.object(
        database,
        "run_with_sampling_read_limit_retry",
        side_effect=lambda sql, run: run(sql),
    )
    mocker.patch(
        "superset.connectors.sqla.models.get_columns_description",
        return_value=[{"is_dttm": False, "type_generic": GenericDataType.NUMERIC}],
    )

    adhoc_col: AdhocColumn = {
        "sqlExpression": "a + 1",
        "label": "probe_me",
        "columnType": "BASE_AXIS",
        "timeGrain": "P1D",
    }
    table.adhoc_column_to_sqla(adhoc_col)

    retry.assert_not_called()


def test_filter_adhoc_column(database: Database) -> None:
    """
    Test that filter works with adhoc column labels.
    When filter contains a string that matches the label of an adhoc column
    in the columns list, it should correctly convert to a SQLAlchemy column
    instead of raising QueryObjectValidationError.
    """
    from superset.connectors.sqla.models import SqlaTable, TableColumn

    table = SqlaTable(
        table_name="test_table",
        database=database,
        columns=[
            TableColumn(column_name="name", type="TEXT"),
            TableColumn(column_name="real_name", type="TEXT"),
        ],
    )

    # Should not raise QueryObjectValidationError
    result = table.get_sqla_query(
        columns=[
            "name",
            {
                "expressionType": "SQL",
                "label": "full_name",
                "sqlExpression": "real_name",
            },
        ],
        orderby=[],
        metrics=[],
        extras={},
        filter=[
            {"col": "full_name", "op": "ILIKE", "val": "Zona%"}
        ],  # Filter by adhoc column label
        granularity=None,
        is_timeseries=False,
    )
    assert result is not None

    # Verify the WHERE predicate uses the resolved adhoc expression and value.
    with database.get_sqla_engine() as engine:
        sql = str(
            result.sqla_query.compile(
                dialect=engine.dialect,
                compile_kwargs={"literal_binds": True},
            )
        )

    assert "real_name AS full_name" in sql
    assert "WHERE" in sql
    # The adhoc column resolved by label is parenthesized in the WHERE clause,
    # consistent with inline adhoc columns, to guard operator precedence.
    assert "lower((real_name)) LIKE lower('Zona%')" in sql


def test_get_query_result_wraps_post_processing_type_error(
    database: "Database",
) -> None:
    """
    A raw TypeError from pandas inside exec_post_processing (e.g. resample.mean()
    on a DataFrame that contains object-dtype columns) must be surfaced as
    QueryObjectValidationError (400) rather than propagating as a system 500.
    """
    from datetime import timedelta
    from unittest.mock import patch

    import pandas as pd

    from superset.common.query_object import QueryObject
    from superset.connectors.sqla.models import SqlaTable
    from superset.exceptions import QueryObjectValidationError
    from superset.models.helpers import QueryResult

    table = SqlaTable(table_name="t", database=database)

    # DatetimeIndex + object-dtype "category" column causes
    # df.resample("1D").mean() to raise TypeError in pandas ≥ 2.x
    df = pd.DataFrame(
        {"metric": [1.0, 2.0], "category": ["a", "b"]},
        index=pd.to_datetime(["2023-01-01", "2023-01-03"]),
    )

    query_object = QueryObject(
        row_limit=10,
        post_processing=[
            {"operation": "resample", "options": {"method": "mean", "rule": "1D"}}
        ],
    )

    with (
        patch.object(
            table,
            "query",
            return_value=QueryResult(
                df=df,
                query="SELECT 1",
                duration=timedelta(0),
                sql_shifted_temporal_labels=set(),
            ),
        ),
        patch.object(table, "normalize_df", return_value=df),
        pytest.raises(QueryObjectValidationError),
    ):
        table.get_query_result(query_object)


def _run_state_filter(database: Database, op: FilterOperator, val: Any) -> set[Any]:
    """
    Build a query through ``get_sqla_query`` for a single filter on a ``state``
    column that holds a NULL row, execute it, and return the distinct values.
    """
    from sqlalchemy import text

    from superset.connectors.sqla.models import SqlaTable, TableColumn

    with database.get_sqla_engine() as engine, engine.begin() as connection:
        connection.execute(text("CREATE TABLE states (state TEXT)"))
        for state in ("CA", "NY", "TX", None):
            connection.execute(text("INSERT INTO states VALUES (:s)"), {"s": state})

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="states",
        columns=[TableColumn(column_name="state", type="TEXT")],
    )
    query = table.get_sqla_query(
        columns=["state"],
        metrics=[],
        extras={},
        filter=[{"col": "state", "op": op, "val": val}],
        granularity=None,
        is_timeseries=False,
    )
    sql = database.compile_sqla_query(query.sqla_query)
    with database.get_sqla_engine() as engine, engine.connect() as connection:
        return {row[0] for row in connection.execute(text(sql))}


@pytest.mark.parametrize(
    "selected,expected",
    [
        (["CA"], {"NY", "TX", None}),
        (["CA", "NY"], {"TX", None}),
    ],
)
def test_not_in_filter_keeps_null_rows(
    database: Database,
    selected: list[str],
    expected: set[Any],
) -> None:
    """
    A ``NOT IN`` list without NULL only excludes the listed values, so rows whose
    value is NULL must still be returned (SQL three-valued logic would otherwise
    drop them, since ``NULL NOT IN (...)`` is not true).
    """
    assert _run_state_filter(database, FilterOperator.NOT_IN, selected) == expected


@pytest.mark.parametrize(
    "selected,expected",
    [
        (["CA", None], {"NY", "TX"}),
        ([None], {"CA", "NY", "TX"}),
        # the NULL placeholder is coerced to NULL before the condition is built
        (["CA", "<NULL>"], {"NY", "TX"}),
    ],
)
def test_not_in_filter_with_null_operand_excludes_null_rows(
    database: Database,
    selected: list[str | None],
    expected: set[Any],
) -> None:
    """
    A ``NOT IN`` list that contains NULL explicitly excludes the NULL rows.
    """
    assert _run_state_filter(database, FilterOperator.NOT_IN, selected) == expected


def test_not_in_filter_excludes_selected_values(database: Database) -> None:
    """
    Values named in a ``NOT IN`` list are never returned.
    """
    result = _run_state_filter(database, FilterOperator.NOT_IN, ["CA", "NY"])

    assert "CA" not in result
    assert "NY" not in result
    assert "TX" in result


@pytest.mark.parametrize(
    "selected,expected",
    [
        (["1"], {2, 3, None}),
        ([1, 2], {3, None}),
        ([1, None], {2, 3}),
    ],
)
def test_not_in_filter_on_numeric_column_keeps_null_rows(
    database: Database,
    selected: list[Any],
    expected: set[Any],
) -> None:
    """
    The NULL handling of ``NOT IN`` also applies to numeric columns, where the
    selected values are coerced before the condition is built.
    """
    from sqlalchemy import text

    from superset.connectors.sqla.models import SqlaTable, TableColumn

    with database.get_sqla_engine() as engine, engine.begin() as connection:
        connection.execute(text("CREATE TABLE nums (n INTEGER)"))
        for number in (1, 2, 3, None):
            connection.execute(text("INSERT INTO nums VALUES (:n)"), {"n": number})

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="nums",
        columns=[TableColumn(column_name="n", type="INTEGER")],
    )
    query = table.get_sqla_query(
        columns=["n"],
        metrics=[],
        extras={},
        filter=[{"col": "n", "op": FilterOperator.NOT_IN, "val": selected}],
        granularity=None,
        is_timeseries=False,
    )
    sql = database.compile_sqla_query(query.sqla_query)
    with database.get_sqla_engine() as engine, engine.connect() as connection:
        assert {row[0] for row in connection.execute(text(sql))} == expected


def test_not_in_filter_null_check_uses_the_engine_spec_hook(
    database: Database, mocker: MockerFixture
) -> None:
    """
    The NULL check that keeps NULL rows for ``NOT IN`` is built by the engine
    spec, so KQL gets ``isnull(col)`` rather than a SQL-style ``IS NULL``.
    """
    from unittest.mock import PropertyMock

    from superset.connectors.sqla.models import SqlaTable, TableColumn
    from superset.db_engine_specs.kusto import KustoKqlEngineSpec

    def compile_not_in() -> str:
        table = SqlaTable(
            database=database,
            schema=None,
            table_name="states",
            columns=[TableColumn(column_name="state", type="TEXT")],
        )
        query = table.get_sqla_query(
            columns=["state"],
            metrics=[],
            extras={},
            filter=[{"col": "state", "op": FilterOperator.NOT_IN, "val": ["CA"]}],
            granularity=None,
            is_timeseries=False,
        )
        return str(query.sqla_query.compile(compile_kwargs={"literal_binds": True}))

    assert "state IS NULL" in compile_not_in()

    mocker.patch.object(
        SqlaTable,
        "db_engine_spec",
        new_callable=PropertyMock,
        return_value=KustoKqlEngineSpec,
    )
    kql = compile_not_in()
    assert "isnull(state)" in kql
    assert "IS NULL" not in kql


@pytest.mark.parametrize("with_schema", [True, False], ids=["schema", "no-schema"])
def test_find_existing_from_dict_finds_the_row_import_from_dict_updates(
    session: Session, with_schema: bool
) -> None:
    """
    Test `find_existing_from_dict` returns the row `import_from_dict` updates, also
    when the dict has no `schema` (then any schema matches), without changing the
    dict.
    """
    from superset.connectors.sqla.models import SqlaTable
    from superset.models.core import Database

    SqlaTable.metadata.create_all(session.get_bind())
    database = Database(database_name="db", sqlalchemy_uri="sqlite://")
    table = SqlaTable(table_name="t", schema="public", database=database)
    session.add(table)
    session.flush()

    dict_rep = {"table_name": "t", "database_id": database.id, "columns": []}
    if with_schema:
        dict_rep["schema"] = "public"
    before = dict(dict_rep)

    assert SqlaTable.find_existing_from_dict(dict_rep) is table
    assert Database.find_existing_from_dict({"database_name": "db"}) is database
    assert dict_rep == before
    assert SqlaTable.import_from_dict(dict_rep) is table
    assert session.query(SqlaTable).count() == 1


def test_find_existing_from_dict_parent_and_reparenting(session: Session) -> None:
    """
    Test the parent filter: a `uuid` in another database matches only with
    `allow_reparenting`, as in `import_from_dict`.
    """
    from superset.connectors.sqla.models import SqlaTable
    from superset.models.core import Database

    SqlaTable.metadata.create_all(session.get_bind())
    database = Database(database_name="db", sqlalchemy_uri="sqlite://")
    elsewhere = Database(database_name="elsewhere", sqlalchemy_uri="sqlite://")
    table = SqlaTable(table_name="t", database=database)
    session.add_all([table, elsewhere])
    session.flush()

    dict_rep = {"table_name": "moved", "uuid": table.uuid}
    assert SqlaTable.find_existing_from_dict(dict_rep, parent=elsewhere) is None
    assert (
        SqlaTable.find_existing_from_dict(
            dict_rep, parent=elsewhere, allow_reparenting=True
        )
        is table
    )
    assert (
        SqlaTable.import_from_dict(
            dict(dict_rep), parent=elsewhere, allow_reparenting=True
        )
        is table
    )
    assert table.database_id == elsewhere.id


def test_get_query_result_leaves_a_custom_operation_fault_unwrapped(
    database: "Database",
) -> None:
    """
    A fault inside a custom operation must not be reported as a bad request.

    An operation registered through ``EXTRA_PANDAS_POSTPROCESSING_OPS`` is the
    operator's own code. ``exec_post_processing`` leaves its exceptions alone,
    and this path must not convert them either, or a bug in that operation
    answers 400 and tells the caller their request was malformed.
    """
    from datetime import timedelta
    from unittest.mock import patch

    import pandas as pd

    from superset.common.query_object import QueryObject
    from superset.connectors.sqla.models import SqlaTable
    from superset.exceptions import QueryObjectValidationError
    from superset.models.helpers import QueryResult

    def _raise_type_error(df: pd.DataFrame, **options: Any) -> pd.DataFrame:
        raise TypeError("a fault inside the operator's own code")

    table = SqlaTable(table_name="t", database=database)
    df = pd.DataFrame({"metric": [1.0, 2.0]})

    query_object = QueryObject(
        row_limit=10,
        post_processing=[{"operation": "_raise_type_error"}],
    )

    with (
        patch.object(
            table,
            "query",
            return_value=QueryResult(
                df=df,
                query="SELECT 1",
                duration=timedelta(0),
                sql_shifted_temporal_labels=set(),
            ),
        ),
        patch.object(table, "normalize_df", return_value=df),
        patch.dict(
            "superset.common.query_object.current_app.config",
            {"EXTRA_PANDAS_POSTPROCESSING_OPS": [_raise_type_error]},
        ),
        pytest.raises(TypeError, match="operator's own code") as excinfo,
    ):
        table.get_query_result(query_object)

    assert not isinstance(excinfo.value, QueryObjectValidationError)


COMPARISON_COLUMN = "COUNT(*)__2026-05-12 : 2026-06-12"
RELATIVE_COMPARISON_COLUMN = "COUNT(*)__1 week ago"
OFFSET_VALUES = {"date_range": "2026-05-12 : 2026-06-12", "relative": "1 week ago"}


def _date_range_comparison_frame(
    database: Database,
    x_axis: str,
    *,
    grouped: bool = False,
    empty_window: bool = False,
    offsets: tuple[str, ...] = ("date_range",),
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """
    Run a date-range time comparison on a chart whose x-axis column is ``x_axis``.

    The datasource query is stubbed to return the rows of the shifted window, one
    per day (and per ``grp`` series when ``grouped``), labelled with the x-axis
    column exactly as the real query would label them. ``empty_window`` makes the
    shifted window return no rows. ``offsets`` lists, in request order, the kinds of
    offset to compare against: ``"date_range"`` and/or ``"relative"`` (one week
    ago, only with ``grouped``); the stub answers each offset's query with the
    rows of that offset's own window. Returns the main frame, then the frame after
    ``processing_time_offsets``.
    """
    from datetime import timedelta

    import pandas as pd

    from superset.common.query_object import QueryObject
    from superset.connectors.sqla.models import SqlaTable, TableColumn
    from superset.models.helpers import QueryResult

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="events",
        columns=[
            TableColumn(column_name=x_axis, is_dttm=True, type="TIMESTAMP"),
            TableColumn(column_name="grp", type="TEXT"),
        ],
    )
    metric: AdhocMetric = {
        "expressionType": "SQL",
        "sqlExpression": "COUNT(*)",
        "label": "COUNT(*)",
    }
    columns: list[Any] = [
        {
            "label": x_axis,
            "sqlExpression": x_axis,
            "columnType": "BASE_AXIS",
            "timeGrain": "P1D",
        }
    ]
    if grouped:
        columns.append("grp")
    query_object = QueryObject(
        datasource=table,
        columns=columns,
        metrics=[metric],
        row_limit=1000,
        time_offsets=[OFFSET_VALUES[offset] for offset in offsets],
        filters=[
            {
                "col": x_axis,
                "op": FilterOperator.TEMPORAL_RANGE,
                "val": "2026-06-12 : 2026-07-12",
            }
        ],
    )

    if grouped:
        # three days for each of two series; series "a" counts 10 per day in the
        # shifted window and series "b" counts 20, so the totals are 30 and 60.
        days = list(pd.date_range("2026-06-12", periods=3, freq="D"))
        main_df = pd.DataFrame(
            {
                x_axis: [day for day in days for _ in "ab"],
                "grp": ["a", "b"] * 3,
                "COUNT(*)": range(6),
            }
        )
        shifted_days = list(pd.date_range("2026-05-12", periods=3, freq="D"))
        shifted_df = pd.DataFrame(
            {
                x_axis: [day for day in shifted_days for _ in "ab"],
                "grp": ["a", "b"] * 3,
                "COUNT(*)": [10, 20] * 3,
            }
        )
    else:
        main_df = pd.DataFrame(
            {
                x_axis: pd.date_range("2026-06-12", periods=30, freq="D"),
                "COUNT(*)": range(30),
            }
        )
        shifted_df = pd.DataFrame(
            {
                x_axis: pd.date_range("2026-05-12", periods=31, freq="D"),
                "COUNT(*)": [10] * 31,
            }
        )
    if empty_window:
        shifted_df = shifted_df.iloc[0:0]

    shifted_frames = {"date_range": shifted_df}
    if grouped:
        # the same three days one week earlier, counting 100 + 10 * day for
        # series "a" and one more for series "b"
        week_before = list(pd.date_range("2026-06-05", periods=3, freq="D"))
        shifted_frames["relative"] = pd.DataFrame(
            {
                x_axis: [day for day in week_before for _ in "ab"],
                "grp": ["a", "b"] * 3,
                "COUNT(*)": [100, 101, 110, 111, 120, 121],
            }
        )

    with patch.object(
        table,
        "query",
        side_effect=[
            QueryResult(
                df=shifted_frames[offset],
                query="SELECT 1",
                duration=timedelta(0),
                sql_shifted_temporal_labels=set(),
            )
            for offset in offsets
        ],
    ):
        result = table.processing_time_offsets(main_df.copy(), query_object)

    return main_df, result["df"]


@with_feature_flags(DATE_RANGE_TIMESHIFTS_ENABLED=True)
def test_date_range_time_comparison_with_custom_named_x_axis(
    database: Database,
) -> None:
    """
    A temporal x-axis column behaves the same whatever it is named.

    A date-range offset is aggregated to a single total and broadcast across the
    main series, so every row must carry the shifted window's total. When the
    x-axis column was not one of ``ds``/``__timestamp``/``dttm`` it was joined as
    an ordinary key instead, the shifted window's timestamps matched nothing, and
    the comparison column came back null on every row.
    """
    main_df, df = _date_range_comparison_frame(database, "event_ts")

    assert list(df.columns) == ["event_ts", "COUNT(*)", COMPARISON_COLUMN]
    assert len(df) == len(main_df)
    assert df[COMPARISON_COLUMN].tolist() == [310] * len(main_df)


@with_feature_flags(DATE_RANGE_TIMESHIFTS_ENABLED=True)
def test_date_range_time_comparison_with_legacy_named_x_axis(
    database: Database,
) -> None:
    """
    Control for the custom-named x-axis test: the same chart with the x-axis
    column named ``__timestamp`` broadcasts the shifted window's total.
    """
    main_df, df = _date_range_comparison_frame(database, "__timestamp")

    assert list(df.columns) == ["__timestamp", "COUNT(*)", COMPARISON_COLUMN]
    assert len(df) == len(main_df)
    assert df[COMPARISON_COLUMN].tolist() == [310] * len(main_df)


@pytest.mark.parametrize("x_axis", ["event_ts", "__timestamp"])
@with_feature_flags(DATE_RANGE_TIMESHIFTS_ENABLED=True)
def test_date_range_time_comparison_with_a_series_keeps_one_row_per_series(
    database: Database, x_axis: str
) -> None:
    """
    With a series dimension each main row gets exactly one comparison value: its
    series' total over the shifted window.

    The shifted frame holds one row per day and series. Left joined on the series
    alone it would repeat every main row once per shifted day and carry a single
    day's value, so it has to be totalled per series first.
    """
    main_df, df = _date_range_comparison_frame(database, x_axis, grouped=True)

    assert len(df) == len(main_df)
    totals = {"a": 30, "b": 60}
    assert df[COMPARISON_COLUMN].tolist() == df["grp"].map(totals).tolist()


@with_feature_flags(DATE_RANGE_TIMESHIFTS_ENABLED=True)
def test_date_range_time_comparison_of_an_empty_window_matches_legacy_axis_name(
    database: Database,
) -> None:
    """
    An empty shifted window gives the same comparison column whatever the x-axis
    column is named.

    The stand-in for an empty result is a single all-null row, which is totalled
    like any other shifted window when the x-axis is recognised as temporal.
    """
    import pandas as pd

    _, custom = _date_range_comparison_frame(database, "event_ts", empty_window=True)
    _, legacy = _date_range_comparison_frame(database, "__timestamp", empty_window=True)

    assert len(custom) == len(legacy)
    pd.testing.assert_series_equal(
        custom[COMPARISON_COLUMN].reset_index(drop=True),
        legacy[COMPARISON_COLUMN].reset_index(drop=True),
    )


@pytest.mark.parametrize(
    "offsets",
    [
        pytest.param(("date_range", "relative"), id="date range first"),
        pytest.param(("relative", "date_range"), id="relative first"),
    ],
)
@with_feature_flags(DATE_RANGE_TIMESHIFTS_ENABLED=True)
def test_date_range_and_relative_comparisons_on_a_series_chart_in_either_order(
    database: Database, offsets: tuple[str, ...]
) -> None:
    """
    A date-range comparison does not disturb a relative one on a series chart,
    whichever comes first.

    The relative comparison builds its join column from the first column of the
    frame, so the frame has to keep the time column first after the date-range
    join, not the series column that join indexes on.
    """
    main_df, df = _date_range_comparison_frame(
        database, "event_ts", grouped=True, offsets=offsets
    )

    assert len(df) == len(main_df)
    assert list(df.columns[: len(main_df.columns)]) == list(main_df.columns)

    totals = {"a": 30, "b": 60}
    assert df[COMPARISON_COLUMN].tolist() == df["grp"].map(totals).tolist()

    # a week earlier, series "a" counted 100 + 10 * day and series "b" one more
    first_day = main_df["event_ts"].min()
    expected = [
        100 + 10 * (day - first_day).days + (grp == "b")
        for day, grp in zip(df["event_ts"], df["grp"], strict=True)
    ]
    assert df[RELATIVE_COMPARISON_COLUMN].tolist() == expected


@pytest.mark.parametrize("row_offset", [0, 2])
def test_time_comparison_keeps_groups_outside_offset_period_top_rows(
    database: Database, row_offset: int
) -> None:
    """
    A row limit selects the main period's top groups, so the comparison query
    must not re-apply that limit under the offset period's own ordering.

    The main page holds groups ``a`` and ``b``. In the previous period ``b``
    and ``c`` outrank ``a``, so limiting the offset query to the page size
    drops ``a`` and its comparison value comes back null even though the
    previous period has a value for it. The stub honours the filters, ordering
    and limit it is handed, the way the real query would.
    """
    from datetime import timedelta

    import pandas as pd

    from superset.common.query_object import QueryObject
    from superset.connectors.sqla.models import SqlaTable, TableColumn
    from superset.models.helpers import QueryResult

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="events",
        columns=[
            TableColumn(column_name="event_ts", is_dttm=True, type="TIMESTAMP"),
            TableColumn(column_name="grp", type="TEXT"),
        ],
    )
    metric: AdhocMetric = {
        "expressionType": "SQL",
        "sqlExpression": "COUNT(*)",
        "label": "COUNT(*)",
    }
    query_object = QueryObject(
        datasource=table,
        columns=[
            {
                "label": "event_ts",
                "sqlExpression": "event_ts",
                "columnType": "BASE_AXIS",
                "timeGrain": "P1D",
            },
            "grp",
        ],
        metrics=[metric],
        orderby=[(metric, False)],
        row_limit=2,
        row_offset=row_offset,
        time_offsets=["1 week ago"],
        filters=[
            {
                "col": "event_ts",
                "op": FilterOperator.TEMPORAL_RANGE,
                "val": "2026-06-12 : 2026-06-13",
            }
        ],
    )
    main_df = pd.DataFrame(
        {
            "event_ts": pd.to_datetime(["2026-06-12", "2026-06-12"]),
            "grp": ["a", "b"],
            "COUNT(*)": [100, 90],
        }
    )
    previous = pd.DataFrame(
        {
            "event_ts": pd.to_datetime(["2026-06-05"] * 3),
            "grp": ["a", "b", "c"],
            "COUNT(*)": [40, 90, 80],
        }
    )
    seen: list[dict[str, Any]] = []

    def fake_query(query_dict: dict[str, Any]) -> QueryResult:
        seen.append(query_dict)
        frame = previous
        for flt in query_dict.get("filter", []):
            if flt.get("op") == FilterOperator.IN:
                frame = frame[frame[flt["col"]].isin(flt["val"])]
        if query_dict.get("orderby"):
            frame = frame.sort_values("COUNT(*)", ascending=False)
        if query_dict.get("row_limit"):
            frame = frame.iloc[: query_dict["row_limit"]]
        return QueryResult(
            df=frame.reset_index(drop=True),
            query="SELECT 1",
            duration=timedelta(0),
            sql_shifted_temporal_labels=set(),
        )

    with patch.object(table, "query", side_effect=fake_query):
        result = table.processing_time_offsets(main_df.copy(), query_object)

    df = result["df"].sort_values("grp").reset_index(drop=True)
    assert df["grp"].tolist() == ["a", "b"]
    assert df[RELATIVE_COMPARISON_COLUMN].tolist() == [40, 90]
    assert seen[0]["row_limit"] is None
    assert seen[0]["row_offset"] == 0
    assert not seen[0].get("orderby")


@pytest.mark.parametrize(
    "big,expect_big_filter",
    [
        # A nullable BIGINT reaches the frame as float64; at this magnitude
        # the float is a rounded value no stored integer equals, so filtering
        # the offset query on it would drop the group it means to keep.
        (3.334664809862924e17, False),
        # Exactly representable floats still bound the offset query.
        (1000.0, True),
    ],
)
def test_time_comparison_skips_in_filter_for_inexact_float_groups(
    database: Database, big: float, expect_big_filter: bool
) -> None:
    """The main-page IN filter is skipped only for inexact float groups."""
    from datetime import timedelta

    import pandas as pd

    from superset.common.query_object import QueryObject
    from superset.connectors.sqla.models import SqlaTable, TableColumn
    from superset.models.helpers import QueryResult

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="events",
        columns=[
            TableColumn(column_name="event_ts", is_dttm=True, type="TIMESTAMP"),
            TableColumn(column_name="grp", type="TEXT"),
            TableColumn(column_name="big", type="BIGINT"),
        ],
    )
    metric: AdhocMetric = {
        "expressionType": "SQL",
        "sqlExpression": "COUNT(*)",
        "label": "COUNT(*)",
    }
    query_object = QueryObject(
        datasource=table,
        columns=[
            {
                "label": "event_ts",
                "sqlExpression": "event_ts",
                "columnType": "BASE_AXIS",
                "timeGrain": "P1D",
            },
            "grp",
            "big",
        ],
        metrics=[metric],
        row_limit=2,
        time_offsets=["1 week ago"],
        filters=[
            {
                "col": "event_ts",
                "op": FilterOperator.TEMPORAL_RANGE,
                "val": "2026-06-12 : 2026-06-13",
            }
        ],
    )
    main_df = pd.DataFrame(
        {
            "event_ts": pd.to_datetime(["2026-06-12"]),
            "grp": ["a"],
            "big": [big],
            "COUNT(*)": [100],
        }
    )
    previous = pd.DataFrame(
        {
            "event_ts": pd.to_datetime(["2026-06-05"]),
            "grp": ["a"],
            "big": [big],
            "COUNT(*)": [40],
        }
    )
    seen: list[dict[str, Any]] = []

    def fake_query(query_dict: dict[str, Any]) -> QueryResult:
        seen.append(query_dict)
        return QueryResult(
            df=previous.copy(),
            query="SELECT 1",
            duration=timedelta(0),
            sql_shifted_temporal_labels=set(),
        )

    with patch.object(table, "query", side_effect=fake_query):
        result = table.processing_time_offsets(main_df.copy(), query_object)

    in_filters = {
        flt["col"]: flt["val"]
        for flt in seen[0].get("filter", [])
        if flt.get("op") == FilterOperator.IN
    }
    assert in_filters["grp"] == ["a"]
    assert ("big" in in_filters) is expect_big_filter
    # Only when every dimension got its filter is the offset query
    # unbounded; a skipped dimension keeps the row cap as the bound.
    assert seen[0]["row_limit"] == (None if expect_big_filter else 2)
    assert result["df"][RELATIVE_COMPARISON_COLUMN].tolist() == [40]


def _offset_query_dict(
    database: Database,
    *,
    columns: list[Any],
    main_df: Any,
    metric: AdhocMetric | None = None,
    row_limit: int = 2,
    **query_kwargs: Any,
) -> dict[str, Any]:
    """Run ``processing_time_offsets`` against a stub and return its query."""
    from datetime import timedelta

    from superset.common.query_object import QueryObject
    from superset.connectors.sqla.models import SqlaTable, TableColumn
    from superset.models.helpers import QueryResult

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="events",
        columns=[
            TableColumn(column_name="event_ts", is_dttm=True, type="TIMESTAMP"),
            TableColumn(column_name="grp", type="TEXT"),
        ],
    )
    metric = metric or {
        "expressionType": "SQL",
        "sqlExpression": "COUNT(*)",
        "label": "COUNT(*)",
    }
    query_object = QueryObject(
        datasource=table,
        columns=columns,
        metrics=[metric],
        orderby=[(metric, False)],
        row_limit=row_limit,
        time_offsets=["1 week ago"],
        filters=[
            {
                "col": "event_ts",
                "op": FilterOperator.TEMPORAL_RANGE,
                "val": "2026-06-12 : 2026-06-13",
            }
        ],
        **query_kwargs,
    )
    seen: list[dict[str, Any]] = []

    def fake_query(query_dict: dict[str, Any]) -> QueryResult:
        seen.append(query_dict)
        return QueryResult(
            df=main_df.copy(),
            query="SELECT 1",
            duration=timedelta(0),
            sql_shifted_temporal_labels=set(),
        )

    with patch.object(table, "query", side_effect=fake_query):
        table.processing_time_offsets(main_df.copy(), query_object)
    return seen[0]


_BASE_AXIS: AdhocColumn = {
    "label": "event_ts",
    "sqlExpression": "event_ts",
    "columnType": "BASE_AXIS",
    "timeGrain": "P1D",
}


@pytest.mark.parametrize(
    "columns,query_kwargs",
    [
        # Adhoc-only groupby: no dimension can take an IN filter.
        (
            [
                _BASE_AXIS,
                {"label": "grp", "sqlExpression": "UPPER(grp)"},
            ],
            {},
        ),
        # No dimension besides the time axis.
        ([_BASE_AXIS], {}),
        # The series column is skipped under "group others".
        (
            [_BASE_AXIS, "grp"],
            {"series_columns": ["grp"], "group_others_when_limit_reached": True},
        ),
    ],
    ids=["adhoc-only", "time-only", "group-others"],
)
def test_time_comparison_keeps_row_cap_when_unbounded(
    database: Database,
    columns: list[Any],
    query_kwargs: dict[str, Any],
) -> None:
    """
    When no IN filter can bound the offset query to the main page, the
    previous ``row_limit + row_offset`` cap (with the chart ordering) stays
    as the bound instead of pulling every group in the offset period.
    """
    import pandas as pd

    main_df = pd.DataFrame(
        {
            "event_ts": pd.to_datetime(["2026-06-12", "2026-06-12"]),
            "grp": ["a", "b"],
            "COUNT(*)": [100, 90],
        }
    )
    query_dict = _offset_query_dict(
        database, columns=columns, main_df=main_df, **query_kwargs
    )

    assert query_dict["row_limit"] == 2
    assert query_dict["row_offset"] == 0
    assert query_dict.get("orderby")
    assert not [
        flt
        for flt in query_dict.get("filter", [])
        if flt.get("op") == FilterOperator.IN
    ]


def test_time_comparison_keeps_row_cap_for_oversized_in_list(
    database: Database,
) -> None:
    """
    Oracle rejects IN lists longer than 1,000 items, so a main page wider
    than that keeps the capped, unrestricted offset query instead of
    failing on such engines.
    """
    import pandas as pd

    main_df = pd.DataFrame(
        {
            "event_ts": pd.to_datetime(["2026-06-12"] * 1001),
            "grp": [f"g{i}" for i in range(1001)],
            "COUNT(*)": [1] * 1001,
        }
    )
    query_dict = _offset_query_dict(
        database, columns=[_BASE_AXIS, "grp"], main_df=main_df, row_limit=2000
    )

    assert query_dict["row_limit"] == 2000
    assert not [
        flt
        for flt in query_dict.get("filter", [])
        if flt.get("op") == FilterOperator.IN
    ]


def test_time_comparison_keeps_row_cap_for_cross_group_metric(
    database: Database,
) -> None:
    """
    A ratio-to-total metric aggregates across groups; restricting the
    offset query to the main page in its WHERE clause would change its
    denominator, so it keeps the capped, unrestricted offset query.
    """
    import pandas as pd

    metric: AdhocMetric = {
        "expressionType": "SQL",
        "sqlExpression": "COUNT(*) * 1.0 / SUM(COUNT(*)) OVER ()",
        "label": "share",
    }
    main_df = pd.DataFrame(
        {
            "event_ts": pd.to_datetime(["2026-06-12", "2026-06-12"]),
            "grp": ["a", "b"],
            "share": [0.6, 0.4],
        }
    )
    query_dict = _offset_query_dict(
        database, columns=[_BASE_AXIS, "grp"], main_df=main_df, metric=metric
    )

    assert query_dict["row_limit"] == 2
    assert not [
        flt
        for flt in query_dict.get("filter", [])
        if flt.get("op") == FilterOperator.IN
    ]


def test_time_comparison_keeps_row_cap_for_full_range(database: Database) -> None:
    """A full-range comparison gets no group filters, so the cap still applies."""
    import pandas as pd

    query = _offset_query_dict(
        database,
        columns=["grp"],
        main_df=pd.DataFrame({"grp": ["a", "b"], "COUNT(*)": [3, 2]}),
        time_compare_full_range=True,
    )
    assert query["row_limit"] == 2
    assert query["row_offset"] == 0
    assert query["orderby"]
    assert not [
        flt for flt in query.get("filter", []) if flt.get("op") == FilterOperator.IN
    ]


def test_time_comparison_skips_in_filter_for_datetime_dimension(
    database: Database,
) -> None:
    """
    A time column grouped with no time grain sits in the main frame as
    datetimes; filtering the offset query to those main-period timestamps
    would match nothing in the offset period, so it is left unfiltered
    (and the row cap stays as the bound) while plain dimensions still
    get their IN filter.
    """
    import pandas as pd

    main_df = pd.DataFrame(
        {
            "event_ts": pd.to_datetime(["2026-06-12", "2026-06-12"]),
            "grp": ["a", "b"],
            "other_ts": pd.to_datetime(["2026-06-12 08:00", "2026-06-12 09:00"]),
            "COUNT(*)": [100, 90],
        }
    )
    query_dict = _offset_query_dict(
        database, columns=[_BASE_AXIS, "grp", "other_ts"], main_df=main_df
    )

    in_filters = {
        flt["col"]: flt["val"]
        for flt in query_dict.get("filter", [])
        if flt.get("op") == FilterOperator.IN
    }
    assert in_filters == {"grp": ["a", "b"]}
    assert query_dict["row_limit"] == 2


def test_time_comparison_keeps_offset_only_grouping_column(
    database: Database,
) -> None:
    """
    A column the offset query groups by but the main frame does not carry
    must stay in the offset grouping.

    The main frame groups by ``a`` only, while the query (and therefore the
    offset clone) groups by ``a`` and ``b``. There are no main-page values
    for ``b`` to bound it with, but dropping ``b`` from the offset grouping
    -- or keeping the main page's row cap, which is sized in ``a`` groups --
    loses ``b`` groups in the offset period and the rows no longer line up
    with the main frame. Bounding ``a`` to the main page is enough to drop
    the cap, the way the time axis needs no IN filter either.
    """
    from datetime import timedelta

    import pandas as pd

    from superset.common.query_object import QueryObject
    from superset.connectors.sqla.models import SqlaTable, TableColumn
    from superset.models.helpers import QueryResult

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="events",
        columns=[
            TableColumn(column_name="event_ts", is_dttm=True, type="TIMESTAMP"),
            TableColumn(column_name="a", type="TEXT"),
            TableColumn(column_name="b", type="TEXT"),
        ],
    )
    metric: AdhocMetric = {
        "expressionType": "SQL",
        "sqlExpression": "COUNT(*)",
        "label": "COUNT(*)",
    }
    query_object = QueryObject(
        datasource=table,
        columns=[_BASE_AXIS, "a", "b"],
        metrics=[metric],
        orderby=[(metric, False)],
        row_limit=2,
        time_offsets=["1 week ago"],
        filters=[
            {
                "col": "event_ts",
                "op": FilterOperator.TEMPORAL_RANGE,
                "val": "2026-06-12 : 2026-06-13",
            }
        ],
    )
    main_df = pd.DataFrame(
        {
            "event_ts": pd.to_datetime(["2026-06-12", "2026-06-12"]),
            "a": ["p", "q"],
            "COUNT(*)": [100, 90],
        }
    )
    previous = pd.DataFrame(
        {
            "event_ts": pd.to_datetime(["2026-06-05"] * 4),
            "a": ["p", "p", "q", "r"],
            "b": ["u", "v", "u", "u"],
            "COUNT(*)": [40, 30, 90, 80],
        }
    )
    seen: list[dict[str, Any]] = []

    def fake_query(query_dict: dict[str, Any]) -> QueryResult:
        seen.append(query_dict)
        frame = previous
        for flt in query_dict.get("filter", []):
            if flt.get("op") == FilterOperator.IN:
                frame = frame[frame[flt["col"]].isin(flt["val"])]
        if query_dict.get("orderby"):
            frame = frame.sort_values("COUNT(*)", ascending=False)
        if query_dict.get("row_limit"):
            frame = frame.iloc[: query_dict["row_limit"]]
        return QueryResult(
            df=frame.reset_index(drop=True),
            query="SELECT 1",
            duration=timedelta(0),
            sql_shifted_temporal_labels=set(),
        )

    with patch.object(table, "query", side_effect=fake_query):
        result = table.processing_time_offsets(main_df.copy(), query_object)

    # The offset grouping still contains the offset-only column, bounded
    # only by the main page's ``a`` values and no row cap.
    assert "b" in seen[0]["columns"]
    assert seen[0]["row_limit"] is None
    assert not seen[0].get("orderby")
    in_filters = {
        flt["col"]: flt["val"]
        for flt in seen[0].get("filter", [])
        if flt.get("op") == FilterOperator.IN
    }
    assert in_filters == {"a": ["p", "q"]}

    df = result["df"].sort_values(["a", "b"]).reset_index(drop=True)
    rows = zip(df["a"], df["b"], df[RELATIVE_COMPARISON_COLUMN], strict=False)
    assert list(rows) == [
        ("p", "u", 40),
        ("p", "v", 30),
        ("q", "u", 90),
    ]


def test_time_comparison_offset_query_keeps_having_on_grouped_column(
    database: Database,
) -> None:
    """
    The offset query groups by ``b``, which the main frame does not carry,
    and the chart's ``extras["having"]`` filters on that same column. The
    HAVING clause must travel with the grouping into the offset query, or
    the offset series includes ``b`` groups the main query filtered out.
    """
    from datetime import timedelta

    import pandas as pd

    from superset.common.query_object import QueryObject
    from superset.connectors.sqla.models import SqlaTable, TableColumn
    from superset.models.helpers import QueryResult

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="events",
        columns=[
            TableColumn(column_name="event_ts", is_dttm=True, type="TIMESTAMP"),
            TableColumn(column_name="a", type="TEXT"),
            TableColumn(column_name="b", type="TEXT"),
        ],
    )
    metric: AdhocMetric = {
        "expressionType": "SQL",
        "sqlExpression": "COUNT(*)",
        "label": "COUNT(*)",
    }
    query_object = QueryObject(
        datasource=table,
        columns=[_BASE_AXIS, "a", "b"],
        metrics=[metric],
        orderby=[(metric, False)],
        row_limit=2,
        time_offsets=["1 week ago"],
        extras={"having": "b <> 'v'"},
        filters=[
            {
                "col": "event_ts",
                "op": FilterOperator.TEMPORAL_RANGE,
                "val": "2026-06-12 : 2026-06-13",
            }
        ],
    )
    main_df = pd.DataFrame(
        {
            "event_ts": pd.to_datetime(["2026-06-12", "2026-06-12"]),
            "a": ["p", "q"],
            "COUNT(*)": [100, 90],
        }
    )
    seen: list[dict[str, Any]] = []

    def fake_query(query_dict: dict[str, Any]) -> QueryResult:
        seen.append(query_dict)
        return QueryResult(
            df=main_df.copy(),
            query="SELECT 1",
            duration=timedelta(0),
            sql_shifted_temporal_labels=set(),
        )

    with patch.object(table, "query", side_effect=fake_query):
        table.processing_time_offsets(main_df.copy(), query_object)

    assert "b" in seen[0]["columns"]
    assert seen[0]["extras"].get("having") == "b <> 'v'"

    # And the clause must survive SQL generation for that offset query, not
    # just sit in the dict: compile the query the offset path built.
    sqla_query = table.get_sqla_query(
        columns=seen[0]["columns"],
        metrics=seen[0]["metrics"],
        extras=seen[0]["extras"],
        filter=seen[0]["filter"],
        granularity="event_ts",
        orderby=[],
        row_limit=None,
    )
    sql = _compile(database, sqla_query)
    assert "HAVING" in sql, sql
    assert "b <> 'v'" in sql, sql


def test_get_from_clause_aliases_unnamed_projections_for_trino(
    mocker: MockerFixture,
    database: Database,
) -> None:
    """
    A virtual dataset saved from Trino's ``SELECT count(*) ...`` has a column
    named ``_col0``. The inner SQL must alias the expression with that name, or
    the outer ``SELECT _col0 FROM (...) AS virtual_table`` can't resolve it.
    Jinja is rendered first, so the alias lands in the rendered SQL.
    """
    from superset.connectors.sqla.models import SqlaTable, TableColumn
    from superset.db_engine_specs.trino import TrinoEngineSpec
    from superset.jinja_context import get_template_processor
    from superset.models.core import Database as DatabaseModel

    mocker.patch.object(
        DatabaseModel,
        "db_engine_spec",
        new_callable=mocker.PropertyMock,
        return_value=TrinoEngineSpec,
    )
    table = SqlaTable(
        database=database,
        schema=None,
        table_name="virtual_t",
        sql="SELECT b, count(*) FROM t WHERE a > {{ 0 }} GROUP BY b",
        columns=[TableColumn(column_name="b"), TableColumn(column_name="_col1")],
    )

    from_clause, cte = table.get_from_clause(get_template_processor(database, table))

    assert cte is None
    inner_sql = " ".join(str(from_clause.element).split())
    assert inner_sql == "SELECT b, count(*) AS _col1 FROM t WHERE a > 0 GROUP BY b"


def test_get_from_clause_leaves_sql_verbatim_by_default(database: Database) -> None:
    """
    Engines that don't override ``alias_unnamed_projections`` get the virtual
    dataset SQL unchanged.
    """
    from superset.connectors.sqla.models import SqlaTable, TableColumn

    sql = "SELECT b, count(*) FROM t GROUP BY b"
    table = SqlaTable(
        database=database,
        schema=None,
        table_name="virtual_t",
        sql=sql,
        columns=[TableColumn(column_name="b")],
    )

    from_clause, _ = table.get_from_clause()

    assert str(from_clause.element).strip() == sql


def test_group_others_preserves_orderby_limit_and_offset(database: Database) -> None:
    """
    When ``group_others_when_limit_reached=True`` reconstructs the outer SELECT,
    it must preserve ``ORDER BY``, ``LIMIT`` (``row_limit``), and ``OFFSET``
    (``row_offset``) alongside re-applied filters.
    """
    table = _calc_table(database)

    sqla_query = table.get_sqla_query(
        groupby=["a", "is_ca_or_ny"],
        metrics=["count"],
        series_columns=["a"],
        series_limit=5,
        group_others_when_limit_reached=True,
        filter=[{"col": "a", "op": ">", "val": 0}],
        orderby=[("count", False)],
        row_limit=50,
        row_offset=10,
        extras={},
        is_timeseries=False,
    )
    sql = _compile(database, sqla_query)

    assert "CASE WHEN" in sql, sql
    assert "ELSE 'Others'" in sql, sql
    outer_tail = sql.rsplit("GROUP BY", 1)[1]
    assert "ORDER BY count DESC" in outer_tail, sql
    assert "LIMIT 50" in outer_tail, sql
    assert "OFFSET 10" in outer_tail, sql


def test_group_others_prequery_preserves_outer_orderby_limit_and_offset(
    database: Database,
    mocker: MockerFixture,
) -> None:
    """
    On non-join engines, ``group_others_when_limit_reached=True`` must preserve
    the outer ``ORDER BY`` (even when ``series_limit_metric`` sets a prequery
    order), ``LIMIT``, and ``OFFSET``.
    """
    from datetime import timedelta

    import pandas as pd

    from superset.models.helpers import QueryResult

    table = _calc_table(database)
    mocker.patch.object(table.db_engine_spec, "allows_joins", False)
    mocker.patch.object(
        table,
        "query",
        return_value=QueryResult(
            df=pd.DataFrame({"a": [1, 2], "count": [10, 5]}),
            query="SELECT a, COUNT(*) AS count FROM t GROUP BY a LIMIT 2",
            duration=timedelta(0),
            sql_shifted_temporal_labels=set(),
        ),
    )

    sqla_query = table.get_sqla_query(
        groupby=["a"],
        metrics=["count"],
        series_columns=["a"],
        series_limit=2,
        series_limit_metric="count",
        group_others_when_limit_reached=True,
        orderby=[("a", True)],
        row_limit=25,
        row_offset=5,
        extras={},
        is_timeseries=False,
    )
    sql = _compile(database, sqla_query)

    assert "CASE WHEN" in sql, sql
    outer_tail = sql.rsplit("GROUP BY", 1)[1]
    assert "ORDER BY a ASC" in outer_tail, sql
    assert "LIMIT 25" in outer_tail, sql
    assert "OFFSET 5" in outer_tail, sql


@pytest.mark.parametrize(
    ("allows_alias_in_orderby", "allows_hidden_cc_in_orderby"),
    [
        (True, False),
        (False, False),
        (True, True),
    ],
)
def test_group_others_series_column_orderby_targets_case_expression(
    database: Database,
    mocker: MockerFixture,
    allows_alias_in_orderby: bool,
    allows_hidden_cc_in_orderby: bool,
) -> None:
    """
    Ordering by a series dimension with ``group_others_when_limit_reached=True``
    must reference the rewritten CASE expression / alias rather than the raw
    source expression that is no longer in GROUP BY.
    """
    table = _calc_table(database)
    mocker.patch.object(
        table.db_engine_spec, "allows_alias_in_orderby", allows_alias_in_orderby
    )
    mocker.patch.object(
        table.db_engine_spec,
        "allows_hidden_cc_in_orderby",
        allows_hidden_cc_in_orderby,
    )

    sqla_query = table.get_sqla_query(
        groupby=["is_ca_or_ny"],
        metrics=["count"],
        series_columns=["is_ca_or_ny"],
        series_limit=2,
        group_others_when_limit_reached=True,
        orderby=[("is_ca_or_ny", False)],
        row_limit=10,
        extras={},
        is_timeseries=False,
    )
    sql = _compile(database, sqla_query)

    order_by = sql.rsplit("GROUP BY", 1)[1].split("ORDER BY", 1)[1]
    if allows_alias_in_orderby:
        assert "is_ca_or_ny" in order_by, sql
        assert CALC_EXPR not in order_by, sql
    else:
        assert "CASE WHEN" in order_by, sql
    assert "LIMIT 10" in order_by, sql


def test_group_others_respects_supports_offset_flag(
    database: Database,
    mocker: MockerFixture,
) -> None:
    """
    When an engine disables SQL ``OFFSET`` (``supports_offset=False``),
    re-applying ordering and limits keeps ``ORDER BY`` and ``LIMIT`` without
    emitting ``OFFSET``.
    """
    table = _calc_table(database)
    mocker.patch.object(table.db_engine_spec, "supports_offset", False)

    sqla_query = table.get_sqla_query(
        groupby=["a"],
        metrics=["count"],
        series_columns=["a"],
        series_limit=5,
        group_others_when_limit_reached=True,
        orderby=[("count", False)],
        row_limit=50,
        row_offset=10,
        extras={},
        is_timeseries=False,
    )
    sql = _compile(database, sqla_query)

    outer_tail = sql.rsplit("GROUP BY", 1)[1]
    assert "ORDER BY count DESC" in outer_tail, sql
    assert "LIMIT 50" in outer_tail, sql
    # SQLite always renders OFFSET 0 after LIMIT; check the statement itself
    assert sqla_query.sqla_query._offset_clause is None, sql
    assert "OFFSET 10" not in outer_tail, sql


@pytest.mark.parametrize(
    "name,sql",
    [
        ("database", "SELECT a FROM t WHERE a = {{ database }}"),
        ("table", "SELECT a FROM t WHERE a = {{ table }}"),
        ("query", "SELECT a FROM t WHERE a = {{ query }}"),
        # Jinja binds ``self`` to the template, so only the context is checked
        ("self", "SELECT a FROM t WHERE a = {{ 1 }}"),
    ],
)
@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
def test_template_params_can_use_any_name(
    database: Database, name: str, sql: str
) -> None:
    """
    A dataset template param is a template variable, whatever it is called.
    Names that match the internal arguments of ``get_template_processor`` and
    ``BaseTemplateProcessor.__init__`` must not collide with them.
    """
    from superset.connectors.sqla.models import SqlaTable, TableColumn

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="virtual_t",
        sql=sql,
        template_params=json.dumps({name: 1}),
        columns=[TableColumn(column_name="a", type="INTEGER")],
    )

    query_str = table.get_query_str_extended(
        {
            "columns": ["a"],
            "is_timeseries": False,
            "row_limit": 10,
        }
    )
    assert "WHERE a = 1" in query_str.sql

    processor = table._get_cache_key_template_processor({"columns": ["a"]}, [])
    assert processor._context[name] == 1
    assert processor.process_template(sql) == "SELECT a FROM t WHERE a = 1"


@pytest.mark.parametrize(
    "name,sql",
    [
        ("database", "SELECT a FROM t WHERE a = {{ database | default(1) }}"),
        ("table", "SELECT a FROM t WHERE a = {{ table | default(1) }}"),
        ("query", "SELECT a FROM t WHERE a = {{ query | default(1) }}"),
    ],
)
@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
def test_access_check_render_matches_chart_render(
    database: Database, name: str, sql: str
) -> None:
    """
    The define-time access check renders a dataset's SQL with the params that
    ``template_params_for_access_check`` keeps, and the chart renders it with
    the dataset's own template params. Both must produce the same SQL for a
    param named after a positional-only argument of the template processor.
    """
    from superset.connectors.sqla.models import SqlaTable, TableColumn
    from superset.jinja_context import get_template_processor
    from superset.models.helpers import template_params_for_access_check

    params = {name: 2}
    table = SqlaTable(
        database=database,
        schema=None,
        table_name="virtual_t",
        sql=sql,
        template_params=json.dumps(params),
        columns=[TableColumn(column_name="a", type="INTEGER")],
    )

    checked = get_template_processor(database).process_template(
        sql, **template_params_for_access_check(params)
    )
    executed = table.get_query_str_extended(
        {"columns": ["a"], "is_timeseries": False, "row_limit": 10}
    ).sql

    assert checked == "SELECT a FROM t WHERE a = 2"
    assert "WHERE a = 2" in executed


def _build_sqlite_orders_table(db_path: str) -> SqlaTable:
    import sqlite3

    from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn
    from superset.models.core import Database as DatabaseModel

    conn = sqlite3.connect(db_path)
    try:
        conn.execute("CREATE TABLE orders (ds TEXT, region TEXT, amount INTEGER)")
        conn.executemany(
            "INSERT INTO orders VALUES (?, ?, ?)",
            [
                ("2026-04-25", "US", 777),  # 1 week before custom date range
                ("2026-05-02", "US", 500),  # custom date range 2026-05-01 : 2026-05-08
                ("2026-06-12", "US", 999),  # 1 month + 1 week before main range
                ("2026-06-19", "US", 200),  # 1 month before main range
                ("2026-07-12", "US", 10),  # 1 week before main range
                ("2026-07-19", "US", 100),  # main range 2026-07-18 : 2026-07-25
            ],
        )
        conn.commit()
    finally:
        conn.close()

    sqlite_db = DatabaseModel(
        database_name="tmp_sqlite_offsets",
        sqlalchemy_uri=f"sqlite:///{db_path}",
    )
    return SqlaTable(
        id=1,
        table_name="orders",
        database=sqlite_db,
        columns=[
            TableColumn(column_name="ds", type="DATE", is_dttm=True),
            TableColumn(column_name="region", type="TEXT", is_dttm=False),
        ],
        metrics=[SqlMetric(metric_name="sales", expression="SUM(amount)")],
        main_dttm_col="ds",
    )


@pytest.mark.parametrize("granularity", ["ds", None])
def test_processing_time_offsets_multiple_relative_offsets_do_not_compound(
    tmp_path: Any,
    granularity: str | None,
) -> None:
    """Each relative offset shifts the original filter independently."""
    from unittest.mock import Mock

    from superset.common.chart_data import ChartDataResultType
    from superset.common.query_object_factory import QueryObjectFactory

    tbl = _build_sqlite_orders_table(str(tmp_path / "orders.db"))
    factory = QueryObjectFactory(
        app_configurations={"ROW_LIMIT": 100},
        _datasource_dao=Mock(get_datasource=Mock(return_value=tbl)),
    )
    original_filter = [
        {
            "col": "ds",
            "op": FilterOperator.TEMPORAL_RANGE,
            "val": "2026-07-18 : 2026-07-25",
        }
    ]
    qo = factory.create(
        parent_result_type=ChartDataResultType.FULL,
        datasource={"type": "table", "id": 1},
        granularity=granularity,
        columns=["region"],
        metrics=["sales"],
        filters=copy.deepcopy(original_filter),
        time_offsets=["1 week ago", "1 month ago"],
    )

    main_result = tbl.query(qo.to_dict())
    offsets_result = tbl.processing_time_offsets(main_result.df.copy(), qo)
    records = offsets_result["df"].to_dict(orient="records")

    assert records == [
        {
            "region": "US",
            "sales": 100,
            "sales__1 week ago": 10,
            "sales__1 month ago": 200,
        }
    ]
    assert qo.filter == original_filter


@with_feature_flags(DATE_RANGE_TIMESHIFTS_ENABLED=True)
def test_processing_time_offsets_mixed_date_range_and_relative_stay_independent(
    tmp_path: Any,
) -> None:
    """A preceding date-range offset must not alter a later relative offset."""
    from unittest.mock import Mock

    from superset.common.chart_data import ChartDataResultType
    from superset.common.query_object_factory import QueryObjectFactory

    tbl = _build_sqlite_orders_table(str(tmp_path / "orders.db"))
    factory = QueryObjectFactory(
        app_configurations={"ROW_LIMIT": 100},
        _datasource_dao=Mock(get_datasource=Mock(return_value=tbl)),
    )
    qo = factory.create(
        parent_result_type=ChartDataResultType.FULL,
        datasource={"type": "table", "id": 1},
        granularity="ds",
        columns=["region"],
        metrics=["sales"],
        filters=[
            {
                "col": "ds",
                "op": FilterOperator.TEMPORAL_RANGE,
                "val": "2026-07-18 : 2026-07-25",
            }
        ],
        time_offsets=["2026-05-01 : 2026-05-08", "1 week ago"],
    )

    main_result = tbl.query(qo.to_dict())
    offsets_result = tbl.processing_time_offsets(main_result.df.copy(), qo)
    records = offsets_result["df"].to_dict(orient="records")

    assert records == [
        {
            "region": "US",
            "sales": 100,
            "sales__2026-05-01 : 2026-05-08": 500,
            "sales__1 week ago": 10,
        }
    ]


@with_feature_flags(DATE_RANGE_TIMESHIFTS_ENABLED=True)
def test_processing_time_offsets_date_range_does_not_drop_secondary_temporal_filter(
    database: Database,
) -> None:
    """Date-range filter replacement keeps temporal filters for later offsets."""
    from datetime import timedelta
    from unittest.mock import Mock

    import pandas as pd

    from superset.common.chart_data import ChartDataResultType
    from superset.common.query_object_factory import QueryObjectFactory
    from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn
    from superset.models.helpers import QueryResult

    tbl = SqlaTable(
        id=1,
        database=database,
        table_name="events",
        columns=[
            TableColumn(column_name="ds", is_dttm=True, type="TIMESTAMP"),
            TableColumn(column_name="updated_at", is_dttm=True, type="TIMESTAMP"),
        ],
        metrics=[SqlMetric(metric_name="sales", expression="COUNT(*)")],
        main_dttm_col="ds",
    )
    factory = QueryObjectFactory(
        app_configurations={"ROW_LIMIT": 100},
        _datasource_dao=Mock(get_datasource=Mock(return_value=tbl)),
    )
    qo = factory.create(
        parent_result_type=ChartDataResultType.FULL,
        datasource={"type": "table", "id": 1},
        columns=[
            {
                "label": "ds",
                "sqlExpression": "ds",
                "columnType": "BASE_AXIS",
                "timeGrain": "P1D",
            }
        ],
        metrics=["sales"],
        filters=[
            {
                "col": "ds",
                "op": FilterOperator.TEMPORAL_RANGE,
                "val": "2026-07-18 : 2026-07-25",
            },
            {
                "col": "updated_at",
                "op": FilterOperator.TEMPORAL_RANGE,
                "val": "2026-07-01 : 2026-08-01",
            },
        ],
        time_offsets=["2026-05-01 : 2026-05-08", "1 week ago"],
    )

    main_df = pd.DataFrame(
        {"ds": pd.date_range("2026-07-18", periods=2, freq="D"), "sales": [1, 2]}
    )
    captured_filters: list[list[dict[str, Any]]] = []

    def stub_query(qo_dict: dict[str, Any]) -> QueryResult:
        captured_filters.append(copy.deepcopy(qo_dict["filter"]))
        return QueryResult(
            df=pd.DataFrame(
                {
                    "ds": pd.date_range("2026-07-11", periods=2, freq="D"),
                    "sales": [3, 4],
                }
            ),
            query="SELECT 1",
            duration=timedelta(0),
            sql_shifted_temporal_labels=set(),
        )

    with patch.object(tbl, "query", side_effect=stub_query):
        tbl.processing_time_offsets(main_df, qo)

    assert len(captured_filters) == 2
    assert captured_filters[0] == [
        {
            "col": "ds",
            "op": FilterOperator.TEMPORAL_RANGE,
            "val": "2026-05-01 00:00:00 : 2026-05-08 00:00:00",
        }
    ]
    assert captured_filters[1] == [
        {
            "col": "ds",
            "op": FilterOperator.TEMPORAL_RANGE,
            "val": "2026-07-11 00:00:00 : 2026-07-18 00:00:00",
        },
        {
            "col": "updated_at",
            "op": FilterOperator.TEMPORAL_RANGE,
            "val": "2026-07-01 : 2026-08-01",
        },
    ]


@pytest.mark.parametrize(
    "filter_columns, expected_reads",
    [([], 0), ([""], 0), (["a", "b", "a", "missing"], 1)],
)
def test_get_sqla_query_reads_column_names_at_most_once(
    database: Database,
    mocker: MockerFixture,
    filter_columns: list[str],
    expected_reads: int,
) -> None:
    """
    ``column_names`` is rebuilt on each access, so filters must not re-read it.
    """
    from superset.connectors.sqla.models import SqlaTable, TableColumn

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="t",
        columns=[TableColumn(column_name="a"), TableColumn(column_name="b")],
    )
    column_names = mocker.patch.object(
        SqlaTable,
        "column_names",
        new_callable=mocker.PropertyMock,
        return_value=["a", "b"],
    )

    result = table.get_sqla_query(
        columns=["a"],
        filter=[{"col": col, "op": "==", "val": "1"} for col in filter_columns],
        is_timeseries=False,
    )

    assert column_names.call_count == expected_reads
    known = [col for col in filter_columns if col in ("a", "b")]
    assert result.applied_filter_columns == known
    assert result.rejected_filter_columns == [
        col for col in filter_columns if col == "missing"
    ]


def _make_resample_sqlite_table(
    database: Database,
    *,
    with_row: bool = False,
    extra: str | None = None,
) -> SqlaTable:
    """Create a SQLite-backed table for end-to-end resample query tests."""
    from sqlalchemy import text

    from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn

    with database.get_sqla_engine() as engine, engine.begin() as conn:
        conn.execute(
            text("CREATE TABLE resample_events (ds TEXT, city TEXT, val REAL)")
        )
        if with_row:
            conn.execute(
                text(
                    "INSERT INTO resample_events (ds, city, val) "
                    "VALUES ('2024-01-02 00:00:00', 'NYC', 5.0)"
                )
            )

    return SqlaTable(
        database=database,
        schema=None,
        table_name="resample_events",
        main_dttm_col="ds",
        extra=extra,
        columns=[
            TableColumn(column_name="ds", type="DATETIME", is_dttm=True),
            TableColumn(column_name="city", type="TEXT"),
        ],
        metrics=[SqlMetric(metric_name="total", expression="SUM(val)")],
    )


def test_get_query_result_resample_fill_time_range_empty_sql_result(
    database: Database,
) -> None:
    """Zero-row SQL results with fill_time_range expand into daily buckets."""
    import pandas as pd

    from superset.common.db_query_status import QueryStatus
    from superset.common.query_object import QueryObject
    from superset.utils.core import DTTM_ALIAS

    table = _make_resample_sqlite_table(database)
    query_object = QueryObject(
        datasource=table,
        granularity="ds",
        is_timeseries=True,
        from_dttm=datetime(2024, 1, 1),
        to_dttm=datetime(2024, 1, 5),
        metrics=["total"],
        post_processing=[
            {
                "operation": "pivot",
                "options": {
                    "index": [DTTM_ALIAS],
                    "columns": [],
                    "aggregates": {"total": {"operator": "mean"}},
                },
            },
            {
                "operation": "resample",
                "options": {
                    "rule": "1D",
                    "method": "asfreq",
                    "fill_value": 0,
                    "fill_time_range": True,
                },
            },
            {"operation": "flatten"},
        ],
    )

    result = table.get_query_result(query_object)

    assert result.status == QueryStatus.SUCCESS
    assert result.sql_rowcount == 0
    assert result.df[DTTM_ALIAS].tolist() == list(
        pd.date_range("2024-01-01", "2024-01-04", freq="1D")
    )
    assert result.df["total"].tolist() == [0.0, 0.0, 0.0, 0.0]


def test_get_query_result_resample_fill_time_range_empty_custom_fill_value(
    database: Database,
) -> None:
    """A zero-row DatetimeIndex result respects the configured asfreq fill_value."""
    from datetime import timedelta

    import pandas as pd

    from superset.common.db_query_status import QueryStatus
    from superset.common.query_object import QueryObject
    from superset.connectors.sqla.models import SqlaTable
    from superset.models.helpers import QueryResult
    from superset.utils.core import DTTM_ALIAS

    table = SqlaTable(table_name="t", database=database)
    empty_df = pd.DataFrame(
        {"total": pd.Series([], dtype="float64")},
        index=pd.DatetimeIndex([], name=DTTM_ALIAS),
    )
    query_object = QueryObject(
        datasource=table,
        from_dttm=datetime(2024, 1, 1),
        to_dttm=datetime(2024, 1, 4),
        metrics=["total"],
        post_processing=[
            {
                "operation": "resample",
                "options": {
                    "rule": "1D",
                    "method": "asfreq",
                    "fill_value": 42,
                    "fill_time_range": True,
                },
            }
        ],
    )

    with patch.object(
        table,
        "query",
        return_value=QueryResult(
            df=empty_df,
            query="SELECT 1",
            duration=timedelta(0),
            status=QueryStatus.SUCCESS,
        ),
    ):
        result = table.get_query_result(query_object)

    assert result.df.index.equals(pd.date_range("2024-01-01", "2024-01-03", freq="1D"))
    assert result.df["total"].tolist() == [42.0, 42.0, 42.0]


@pytest.mark.parametrize(
    "post_processing,pivot_cols,time_offsets",
    [
        ([], [], []),
        (
            [
                {
                    "operation": "resample",
                    "options": {
                        "rule": "1D",
                        "method": "asfreq",
                        "fill_value": 0,
                        "fill_time_range": False,
                    },
                }
            ],
            [],
            [],
        ),
        (
            [
                {
                    "operation": "pivot",
                    "options": {
                        "index": ["__timestamp"],
                        "columns": [],
                        "aggregates": {"total": {"operator": "mean"}},
                    },
                },
                {
                    "operation": "resample",
                    "options": {
                        "rule": "1D",
                        "method": "asfreq",
                        "fill_value": 0,
                        "fill_time_range": True,
                    },
                },
                {"operation": "flatten"},
            ],
            [],
            ["1 week ago"],
        ),
        (
            [
                {
                    "operation": "rolling",
                    "options": {
                        "rolling_type": "mean",
                        "window": 2,
                        "min_periods": 1,
                        "columns": {"total": "total"},
                    },
                }
            ],
            [],
            [],
        ),
        (
            [
                {
                    "operation": "custom_empty_op",
                    "options": {},
                },
                {
                    "operation": "resample",
                    "options": {
                        "rule": "1D",
                        "method": "asfreq",
                        "fill_value": 0,
                        "fill_time_range": True,
                    },
                },
            ],
            [],
            [],
        ),
        (
            [
                {
                    "operation": "custom_empty_op",
                    "options": ["bad"],
                },
                {
                    "operation": "resample",
                    "options": {
                        "rule": "1D",
                        "method": "asfreq",
                        "fill_value": 0,
                        "fill_time_range": True,
                    },
                },
            ],
            [],
            [],
        ),
        (
            [
                {
                    "operation": "pivot",
                    "options": {
                        "index": ["__timestamp"],
                        "columns": [],
                        "aggregates": {"total": {"operator": "mean"}},
                    },
                },
                {
                    "operation": "resample",
                    "options": {
                        "rule": "1D",
                        "method": "asfreq",
                        "fill_value": 0,
                        "fill_time_range": True,
                    },
                },
                {
                    "operation": "custom_empty_op",
                    "options": {},
                },
                {"operation": "flatten"},
            ],
            [],
            [],
        ),
        (
            [
                {
                    "operation": "pivot",
                    "options": {
                        "index": ["__timestamp"],
                        "columns": ["city"],
                        "aggregates": {"total": {"operator": "mean"}},
                    },
                },
                {
                    "operation": "resample",
                    "options": {
                        "rule": "1D",
                        "method": "asfreq",
                        "fill_value": 0,
                        "fill_time_range": True,
                    },
                },
            ],
            ["city"],
            [],
        ),
    ],
)
def test_get_query_result_empty_skips_non_fill_or_unsupported_pipelines(
    app: Any,
    database: Database,
    post_processing: list[dict[str, Any] | None],
    pivot_cols: list[str],
    time_offsets: list[str],
) -> None:
    """Ordinary empty queries and custom/unsupported ops keep empty behavior."""
    from superset.common.db_query_status import QueryStatus
    from superset.common.query_object import QueryObject

    custom_called = False

    def custom_empty_op(df: Any) -> Any:
        nonlocal custom_called
        custom_called = True
        return df

    table = _make_resample_sqlite_table(database)
    query_object = QueryObject(
        datasource=table,
        granularity="ds",
        is_timeseries=True,
        columns=["__timestamp", *pivot_cols] if pivot_cols else [],
        from_dttm=datetime(2024, 1, 1),
        to_dttm=datetime(2024, 1, 5),
        metrics=["total"],
        time_offsets=time_offsets,
        post_processing=post_processing,
    )

    with patch.dict(
        app.config,
        {"EXTRA_PANDAS_POSTPROCESSING_OPS": [custom_empty_op]},
    ):
        result = table.get_query_result(query_object)

    assert result.status == QueryStatus.SUCCESS
    assert result.df.empty
    assert not custom_called


def test_get_query_result_empty_skips_schemaless_df_and_malformed_step(
    database: Database,
) -> None:
    """Schema-less empty DataFrames and non-dict post-processing steps stay empty."""
    from datetime import timedelta

    import pandas as pd

    from superset.common.db_query_status import QueryStatus
    from superset.common.query_object import QueryObject
    from superset.connectors.sqla.models import SqlaTable
    from superset.models.helpers import QueryResult
    from superset.utils.core import DTTM_ALIAS

    table = SqlaTable(table_name="t", database=database)
    resample_spec = {
        "operation": "resample",
        "options": {
            "rule": "1D",
            "method": "asfreq",
            "fill_value": 0,
            "fill_time_range": True,
        },
    }

    # 1. Successful query returning a completely schema-less empty DataFrame
    schemaless_qo = QueryObject(
        datasource=table,
        from_dttm=datetime(2024, 1, 1),
        to_dttm=datetime(2024, 1, 5),
        metrics=["total"],
        post_processing=[resample_spec],
    )
    with patch.object(
        table,
        "query",
        return_value=QueryResult(
            df=pd.DataFrame(),
            query="SELECT 1",
            duration=timedelta(0),
            status=QueryStatus.SUCCESS,
        ),
    ):
        schemaless_result = table.get_query_result(schemaless_qo)
    assert schemaless_result.status == QueryStatus.SUCCESS
    assert schemaless_result.df.empty

    # 2. Malformed non-dict entry in post_processing on an empty DatetimeIndex frame
    malformed_qo = QueryObject(
        datasource=table,
        from_dttm=datetime(2024, 1, 1),
        to_dttm=datetime(2024, 1, 5),
        metrics=["total"],
        post_processing=[resample_spec],
    )
    malformed_qo.post_processing = ["not-a-dict", resample_spec]  # type: ignore[list-item]
    dt_empty = pd.DataFrame(
        {"total": pd.Series([], dtype="float64")},
        index=pd.DatetimeIndex([], name=DTTM_ALIAS),
    )
    with patch.object(
        table,
        "query",
        return_value=QueryResult(
            df=dt_empty,
            query="SELECT 1",
            duration=timedelta(0),
            status=QueryStatus.SUCCESS,
        ),
    ):
        malformed_result = table.get_query_result(malformed_qo)
    assert malformed_result.status == QueryStatus.SUCCESS
    assert malformed_result.df.empty


def test_get_query_result_resample_fill_time_range_empty_with_supported_followup(
    database: Database,
) -> None:
    """Supported timeseries follow-ups run on filled empty resample output."""
    import pandas as pd

    from superset.common.db_query_status import QueryStatus
    from superset.common.query_object import QueryObject
    from superset.utils.core import DTTM_ALIAS

    table = _make_resample_sqlite_table(database)
    query_object = QueryObject(
        datasource=table,
        granularity="ds",
        is_timeseries=True,
        from_dttm=datetime(2024, 1, 1),
        to_dttm=datetime(2024, 1, 5),
        metrics=["total"],
        post_processing=[
            {
                "operation": "pivot",
                "options": {
                    "index": [DTTM_ALIAS],
                    "columns": [],
                    "aggregates": {"total": {"operator": "mean"}},
                },
            },
            {
                "operation": "resample",
                "options": {
                    "rule": "1D",
                    "method": "asfreq",
                    "fill_value": 0,
                    "fill_time_range": True,
                },
            },
            {
                "operation": "rolling",
                "options": {
                    "rolling_type": "mean",
                    "window": 2,
                    "min_periods": 1,
                    "columns": {"total": "total"},
                },
            },
            {"operation": "flatten"},
        ],
    )

    result = table.get_query_result(query_object)

    assert result.status == QueryStatus.SUCCESS
    assert result.df[DTTM_ALIAS].tolist() == list(
        pd.date_range("2024-01-01", "2024-01-04", freq="1D")
    )
    assert result.df["total"].tolist() == [0.0, 0.0, 0.0, 0.0]


def test_get_query_result_failed_empty_query_does_not_fill_resample(
    database: Database,
) -> None:
    """A failed query must not synthesize time buckets even with fill_time_range."""
    from superset.common.db_query_status import QueryStatus
    from superset.common.query_object import QueryObject
    from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn
    from superset.utils.core import DTTM_ALIAS

    table = SqlaTable(
        database=database,
        schema=None,
        table_name="missing_resample_table",
        main_dttm_col="ds",
        columns=[TableColumn(column_name="ds", type="DATETIME", is_dttm=True)],
        metrics=[SqlMetric(metric_name="total", expression="SUM(val)")],
    )
    query_object = QueryObject(
        datasource=table,
        granularity="ds",
        is_timeseries=True,
        from_dttm=datetime(2024, 1, 1),
        to_dttm=datetime(2024, 1, 5),
        metrics=["total"],
        post_processing=[
            {
                "operation": "pivot",
                "options": {
                    "index": [DTTM_ALIAS],
                    "columns": [],
                    "aggregates": {"total": {"operator": "mean"}},
                },
            },
            {
                "operation": "resample",
                "options": {
                    "rule": "1D",
                    "method": "asfreq",
                    "fill_value": 0,
                    "fill_time_range": True,
                },
            },
            {"operation": "flatten"},
        ],
    )

    result = table.get_query_result(query_object)

    assert result.status == QueryStatus.FAILED
    assert result.df.empty


def test_get_query_result_resample_fill_time_range_empty_timezone_bounds(
    database: Database,
) -> None:
    """Empty resample preserves dataset display timezone and exclusive upper bound."""
    from datetime import timezone

    import pandas as pd

    from superset.common.query_object import QueryObject
    from superset.utils.core import DTTM_ALIAS

    table = _make_resample_sqlite_table(
        database, extra='{"timezone": "America/New_York"}'
    )
    query_object = QueryObject(
        datasource=table,
        granularity="ds",
        is_timeseries=True,
        from_dttm=datetime(2024, 1, 1, 5, tzinfo=timezone.utc),
        to_dttm=datetime(2024, 1, 5, 5, tzinfo=timezone.utc),
        metrics=["total"],
        post_processing=[
            {
                "operation": "pivot",
                "options": {
                    "index": [DTTM_ALIAS],
                    "columns": [],
                    "aggregates": {"total": {"operator": "mean"}},
                },
            },
            {
                "operation": "resample",
                "options": {
                    "rule": "1D",
                    "method": "asfreq",
                    "fill_value": 0,
                    "fill_time_range": True,
                },
            },
            {"operation": "flatten"},
        ],
    )

    result = table.get_query_result(query_object)

    assert result.df[DTTM_ALIAS].tolist() == list(
        pd.date_range("2024-01-01", "2024-01-04", freq="1D")
    )
    assert result.df["total"].tolist() == [0.0, 0.0, 0.0, 0.0]


def test_get_query_result_resample_fill_time_range_empty_validates_max_rows(
    database: Database,
) -> None:
    """Empty resample path still enforces MAX_RESAMPLE_ROWS validation."""
    from superset.common.query_object import QueryObject
    from superset.exceptions import QueryObjectValidationError
    from superset.utils.core import DTTM_ALIAS

    table = _make_resample_sqlite_table(database)
    query_object = QueryObject(
        datasource=table,
        granularity="ds",
        is_timeseries=True,
        from_dttm=datetime(2024, 1, 1),
        to_dttm=datetime(2024, 2, 1),
        metrics=["total"],
        post_processing=[
            {
                "operation": "pivot",
                "options": {
                    "index": [DTTM_ALIAS],
                    "columns": [],
                    "aggregates": {"total": {"operator": "mean"}},
                },
            },
            {
                "operation": "resample",
                "options": {
                    "rule": "1s",
                    "method": "asfreq",
                    "fill_value": 0,
                    "fill_time_range": True,
                },
            },
            {"operation": "flatten"},
        ],
    )

    with pytest.raises(QueryObjectValidationError):
        table.get_query_result(query_object)


def test_get_query_result_resample_fill_time_range_non_empty_unchanged(
    database: Database,
) -> None:
    """Non-empty query results keep existing fill_time_range resample behavior."""
    import pandas as pd

    from superset.common.db_query_status import QueryStatus
    from superset.common.query_object import QueryObject
    from superset.utils.core import DTTM_ALIAS

    table = _make_resample_sqlite_table(database, with_row=True)
    query_object = QueryObject(
        datasource=table,
        granularity="ds",
        is_timeseries=True,
        from_dttm=datetime(2024, 1, 1),
        to_dttm=datetime(2024, 1, 5),
        metrics=["total"],
        post_processing=[
            {
                "operation": "pivot",
                "options": {
                    "index": [DTTM_ALIAS],
                    "columns": [],
                    "aggregates": {"total": {"operator": "mean"}},
                },
            },
            {
                "operation": "resample",
                "options": {
                    "rule": "1D",
                    "method": "asfreq",
                    "fill_value": 0,
                    "fill_time_range": True,
                },
            },
            {"operation": "flatten"},
        ],
    )

    result = table.get_query_result(query_object)

    assert result.status == QueryStatus.SUCCESS
    assert result.df[DTTM_ALIAS].tolist() == list(
        pd.date_range("2024-01-01", "2024-01-04", freq="1D")
    )
    assert result.df["total"].tolist() == [0.0, 5.0, 0.0, 0.0]
