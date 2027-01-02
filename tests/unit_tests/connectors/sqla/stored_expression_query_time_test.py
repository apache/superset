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
"""
A dataset's fetch values predicate and the expression validator embed the
query-time form of their SQL, the same form saved metrics and calculated
columns are embedded in. With ``ALLOW_ADHOC_SUBQUERY`` on, that form carries
the row-level filter of every table a sub-query reads.

One test per place the SQL is embedded: the filter value list
(``values_for_column``), a chart query that applies the predicate, and
``validate_expression``. Each parses the SQL that was sent to the database and
checks every read of the ruled table sits under the rule's predicate.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any, cast
from unittest.mock import MagicMock

import pytest
from pytest_mock import MockerFixture
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session
from sqlglot import exp

from superset.common.query_object import QueryObject
from superset.connectors.sqla.models import SqlaTable, TableColumn
from superset.exceptions import QueryObjectValidationError
from superset.extensions import feature_flag_manager
from superset.models.core import Database
from superset.models.helpers import SqlExpressionType
from superset.sql.parse import SQLScript
from tests.unit_tests.conftest import with_feature_flags

# warehouse 23 passes the rule, so the largest amount the rule allows is 10
RULE_CLAUSE = "warehouse_id = 23"
PREDICATE = "amount = (SELECT MAX(amount) FROM ruled_sales)"


@pytest.fixture
def orders_dataset(
    mocker: Any,
    session: Session,
    app_context: None,
) -> Iterator[tuple[SqlaTable, list[str]]]:
    """A dataset with no rule of its own, next to a ruled physical table.

    ``ruled_sales`` carries ``warehouse_id = 23``. ``orders`` has no rule, so a
    filtered read of ``ruled_sales`` comes only from the expression under
    test. The second item is the list of statements sent to the database.
    """
    SqlaTable.metadata.create_all(session.get_bind())
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TABLE ruled_sales (warehouse_id INTEGER, amount INTEGER)"
        )
        connection.exec_driver_sql(
            "INSERT INTO ruled_sales VALUES (23, 10), (23, 5), (40, 1000)"
        )
        connection.exec_driver_sql("CREATE TABLE orders (amount INTEGER)")
        connection.exec_driver_sql("INSERT INTO orders VALUES (5), (10), (1000)")
    statements: list[str] = []
    event.listen(
        engine,
        "before_cursor_execute",
        lambda conn, cursor, statement, *args: statements.append(statement),
    )
    database = Database(id=1, database_name="analytic", sqlalchemy_uri="sqlite://")
    mocker.patch.object(database, "_get_sqla_engine", return_value=engine)
    ruled = SqlaTable(id=1, table_name="ruled_sales", schema="main", database=database)
    session.add(ruled)
    session.flush()
    orders = SqlaTable(
        id=2,
        table_name="orders",
        schema="main",
        database=database,
        columns=[TableColumn(column_name="amount", type="INTEGER")],
    )
    session.add(orders)
    session.flush()
    rule = MagicMock(clause=RULE_CLAUSE, group_key=None)
    mocker.patch(
        "superset.connectors.sqla.models.security_manager.get_rls_filters",
        side_effect=lambda dataset: [rule] if dataset.id == ruled.id else [],
    )
    mocker.patch(
        "superset.connectors.sqla.models.security_manager.get_guest_rls_filters",
        return_value=[],
    )
    with session.no_autoflush:
        yield orders, statements
    engine.dispose()


def _reads_of_ruled_sales_are_all_filtered(sql: str) -> bool:
    """Every read of ``ruled_sales`` in ``sql`` sits under its rule.

    A read is "filtered" when the ``SELECT`` that owns it carries the rule on
    its ``WHERE``. Returns ``False`` when there is no read at all, so SQL that
    drops the table can't pass by vacuity.
    """
    parsed = cast(exp.Expression, SQLScript(sql, engine="sqlite").statements[0]._parsed)
    reads = [t for t in parsed.find_all(exp.Table) if t.name == "ruled_sales"]
    if not reads:
        return False
    for table in reads:
        select = table.find_ancestor(exp.Select)
        where = select.args.get("where") if select else None
        if not (where and RULE_CLAUSE in where.sql().replace('"', "")):
            return False
    return True


def _last_read_of_ruled_sales(statements: list[str]) -> str:
    matching = [sql for sql in statements if "ruled_sales" in sql]
    assert matching, statements
    return matching[-1]


@with_feature_flags(ALLOW_ADHOC_SUBQUERY=True)
def test_filter_values_embed_the_query_time_predicate(
    orders_dataset: tuple[SqlaTable, list[str]],
) -> None:
    orders, statements = orders_dataset
    orders.fetch_values_predicate = PREDICATE

    values = orders.values_for_column("amount")

    sql = _last_read_of_ruled_sales(statements)
    assert _reads_of_ruled_sales_are_all_filtered(sql), sql
    assert values == [10]


@with_feature_flags(ALLOW_ADHOC_SUBQUERY=True)
def test_column_values_endpoint_embeds_the_query_time_predicate(
    orders_dataset: tuple[SqlaTable, list[str]],
    client: Any,
    full_api_access: None,
) -> None:
    orders, statements = orders_dataset
    orders.fetch_values_predicate = PREDICATE

    response = client.get(f"/api/v1/datasource/table/{orders.id}/column/amount/values/")

    assert response.status_code == 200, response.json
    assert response.json["result"] == [10]
    sql = _last_read_of_ruled_sales(statements)
    assert _reads_of_ruled_sales_are_all_filtered(sql), sql


@with_feature_flags(ALLOW_ADHOC_SUBQUERY=True)
def test_validate_expression_endpoint_runs_the_query_time_expression(
    orders_dataset: tuple[SqlaTable, list[str]],
    client: Any,
    full_api_access: None,
) -> None:
    orders, statements = orders_dataset

    response = client.post(
        f"/api/v1/datasource/table/{orders.id}/validate_expression/",
        json={"expression": PREDICATE, "expression_type": "where"},
    )

    assert response.status_code == 200, response.json
    assert response.json["result"] == []
    sql = _last_read_of_ruled_sales(statements)
    assert _reads_of_ruled_sales_are_all_filtered(sql), sql


def test_empty_predicate_is_embedded_as_written(
    orders_dataset: tuple[SqlaTable, list[str]],
) -> None:
    orders, _ = orders_dataset
    orders.fetch_values_predicate = ""

    assert str(orders.get_fetch_values_predicate()) == ""


@with_feature_flags(ALLOW_ADHOC_SUBQUERY=True)
def test_chart_query_embeds_the_query_time_predicate(
    orders_dataset: tuple[SqlaTable, list[str]],
) -> None:
    orders, _ = orders_dataset
    orders.fetch_values_predicate = PREDICATE

    result = orders.get_query_result(
        QueryObject(
            datasource=orders,
            columns=["amount"],
            metrics=[],
            apply_fetch_values_predicate=True,
        )
    )

    assert result.status == "success", result.error_message
    assert _reads_of_ruled_sales_are_all_filtered(result.query), result.query
    assert result.df["amount"].to_list() == [10]


@with_feature_flags(ALLOW_ADHOC_SUBQUERY=True)
@pytest.mark.parametrize(
    "expression, expression_type",
    [
        ("(SELECT MAX(amount) FROM ruled_sales)", SqlExpressionType.COLUMN),
        ("SUM((SELECT MAX(amount) FROM ruled_sales))", SqlExpressionType.METRIC),
        (PREDICATE, SqlExpressionType.WHERE),
        (
            "MAX(amount) = (SELECT MAX(amount) FROM ruled_sales)",
            SqlExpressionType.HAVING,
        ),
    ],
)
def test_validate_expression_runs_the_query_time_expression(
    orders_dataset: tuple[SqlaTable, list[str]],
    expression: str,
    expression_type: SqlExpressionType,
) -> None:
    orders, statements = orders_dataset

    result = orders.validate_expression(expression, expression_type)

    assert result == {"valid": True, "errors": []}
    sql = _last_read_of_ruled_sales(statements)
    assert _reads_of_ruled_sales_are_all_filtered(sql), sql


@with_feature_flags(ALLOW_ADHOC_SUBQUERY=True)
def test_predicate_without_a_subquery_is_embedded_as_written(
    orders_dataset: tuple[SqlaTable, list[str]],
) -> None:
    orders, statements = orders_dataset
    orders.fetch_values_predicate = "amount   >=  10"

    values = orders.values_for_column("amount")

    assert sorted(values) == [10, 1000]
    assert "amount   >=  10" in statements[-1]


@with_feature_flags(ALLOW_ADHOC_SUBQUERY=False)
def test_predicate_subquery_is_still_refused_when_the_flag_is_off(
    orders_dataset: tuple[SqlaTable, list[str]],
) -> None:
    orders, statements = orders_dataset
    orders.fetch_values_predicate = PREDICATE

    with pytest.raises(QueryObjectValidationError):
        orders.values_for_column("amount")

    assert not [sql for sql in statements if "ruled_sales" in sql]


def _use_rule(mocker: Any, clause: str | None) -> None:
    """Give ``ruled_sales`` the rule ``clause``, or no rule at all."""
    rules = [MagicMock(clause=clause, group_key=None)] if clause else []
    mocker.patch(
        "superset.connectors.sqla.models.security_manager.get_rls_filters",
        side_effect=lambda dataset: rules if dataset.id == 1 else [],
    )


def _values_cache_key(orders: SqlaTable) -> str:
    from superset.datasource.api import _column_values_cache_key

    return _column_values_cache_key(orders, {"col": "amount"})


@with_feature_flags(ALLOW_ADHOC_SUBQUERY=True)
def test_values_cache_key_tracks_predicate_rules(
    orders_dataset: tuple[SqlaTable, list[str]], mocker: Any
) -> None:
    orders, _ = orders_dataset
    orders.fetch_values_predicate = PREDICATE

    def key(clause: str | None) -> str:
        _use_rule(mocker, clause)
        return _values_cache_key(orders)

    keys = [key("warehouse_id = 23"), key("warehouse_id = 40"), key(None)]
    assert len(set(keys)) == 3
    assert key("warehouse_id = 23") == keys[0]


@with_feature_flags(ALLOW_ADHOC_SUBQUERY=True)
def test_values_cache_key_tracks_rules_of_nested_predicate_tables(
    orders_dataset: tuple[SqlaTable, list[str]], mocker: Any
) -> None:
    orders, _ = orders_dataset
    orders.fetch_values_predicate = (
        "amount IN (SELECT amount FROM (SELECT amount FROM ruled_sales) AS inner_sales)"
    )

    _use_rule(mocker, "warehouse_id = 23")
    first = _values_cache_key(orders)
    _use_rule(mocker, "warehouse_id = 40")

    assert _values_cache_key(orders) != first


def _use_flags(mocker: Any, **flags: bool) -> None:
    mocker.patch.object(feature_flag_manager, "get_feature_flags", return_value=flags)


@pytest.mark.parametrize(
    "templating, predicate",
    [
        # a macro, whose SQL is only known once it runs
        (True, "amount = (SELECT MAX(amount) FROM {{ current_username() }})"),
        # a macro and no sub-query
        (True, "amount = {{ current_user_id() }}"),
        # not parseable as an expression
        (False, "amount = (SELECT MAX(amount) FROM"),
    ],
)
def test_values_cache_key_is_per_viewer_for_an_unreadable_predicate(
    orders_dataset: tuple[SqlaTable, list[str]],
    mocker: Any,
    templating: bool,
    predicate: str,
) -> None:
    orders, _ = orders_dataset
    orders.fetch_values_predicate = predicate
    _use_flags(mocker, ALLOW_ADHOC_SUBQUERY=True, ENABLE_TEMPLATE_PROCESSING=templating)
    viewer = mocker.patch("superset.utils.rls.get_user_id", return_value=1)

    first = _values_cache_key(orders)
    assert _values_cache_key(orders) == first
    viewer.return_value = 2

    assert _values_cache_key(orders) != first


def test_values_cache_key_reads_the_predicate_the_value_query_renders(
    orders_dataset: tuple[SqlaTable, list[str]], mocker: Any
) -> None:
    """The value query renders the predicate without the dataset's template
    parameters, and so does the key."""
    orders, statements = orders_dataset
    orders.template_params = '{"source": "orders"}'
    orders.fetch_values_predicate = (
        "amount = (SELECT MAX(amount) FROM "
        "{% if source is defined %}{{ source }}{% else %}ruled_sales{% endif %})"
    )
    _use_flags(mocker, ALLOW_ADHOC_SUBQUERY=True, ENABLE_TEMPLATE_PROCESSING=True)

    _use_rule(mocker, "warehouse_id = 23")
    first = _values_cache_key(orders)
    assert orders.values_for_column("amount") == [10]
    assert _reads_of_ruled_sales_are_all_filtered(statements[-1]), statements[-1]
    _use_rule(mocker, "warehouse_id = 40")

    assert _values_cache_key(orders) != first


@pytest.mark.parametrize(
    "flag, predicate",
    [
        (True, None),
        (True, ""),
        (True, "amount   >=  10"),
        (False, PREDICATE),
    ],
)
def test_values_cache_key_is_unchanged_without_a_predicate_subquery(
    orders_dataset: tuple[SqlaTable, list[str]],
    mocker: Any,
    flag: bool,
    predicate: str | None,
) -> None:
    orders, _ = orders_dataset
    orders.fetch_values_predicate = predicate
    _use_flags(mocker, ALLOW_ADHOC_SUBQUERY=flag)
    hashed = mocker.patch("superset.datasource.api.hash_from_dict", return_value="hash")

    collector = mocker.spy(SqlaTable, "_get_query_rls_cache_keys")

    assert _values_cache_key(orders) == "col_values:hash"
    # a dataset without a predicate skips the collection
    assert collector.call_count == (1 if predicate else 0)
    assert "predicate_rls" not in hashed.call_args.args[0]


@with_feature_flags(ALLOW_ADHOC_SUBQUERY=True)
def test_column_values_endpoint_caches_per_predicate_rule(
    orders_dataset: tuple[SqlaTable, list[str]],
    client: Any,
    full_api_access: None,
    mocker: Any,
    session: Session,
) -> None:
    from flask_caching.backends import SimpleCache

    orders, statements = orders_dataset
    orders.fetch_values_predicate = PREDICATE
    # ``changed_on`` is part of the key, so save the predicate before the requests
    session.flush()
    mocker.patch("superset.datasource.api.cache_manager", data_cache=SimpleCache())
    url = f"/api/v1/datasource/table/{orders.id}/column/amount/values/"

    def values(clause: str) -> list[int]:
        _use_rule(mocker, clause)
        response = client.get(url)
        assert response.status_code == 200, response.json
        return response.json["result"]

    assert values("warehouse_id = 23") == [10]
    assert values("warehouse_id = 40") == [1000]
    queries = len(statements)
    # the same rule again reads the entry stored for it
    assert values("warehouse_id = 23") == [10]
    assert len(statements) == queries


RULE_KEY = '["rls", null, "main", "ruled_sales", "(warehouse_id = 23)"]'
# A request WHERE that reads ruled_sales also keys table access by viewer.
VIEWER_KEY: str = "subquery-tables-read-by-user-1"


@with_feature_flags(ALLOW_ADHOC_SUBQUERY=True)
def test_expression_rules_are_collected_when_the_time_column_is_unknown(
    orders_dataset: tuple[SqlaTable, list[str]],
    mocker: MockerFixture,
) -> None:
    orders, _ = orders_dataset
    mocker.patch("superset.utils.rls.get_user_id", return_value=1)

    keys = orders._get_query_rls_cache_keys(
        {"granularity": "not_a_time_column", "extras": {"where": PREDICATE}}
    )

    assert keys == [RULE_KEY, VIEWER_KEY]


@with_feature_flags(ALLOW_ADHOC_SUBQUERY=True)
def test_expression_rules_are_collected_for_a_series_limit_prequery(
    orders_dataset: tuple[SqlaTable, list[str]], mocker: Any
) -> None:
    orders, _ = orders_dataset
    mocker.patch("superset.utils.rls.get_user_id", return_value=1)
    # an engine without joins finds the top series with a query of its own
    mocker.patch.object(orders.db_engine_spec, "allows_joins", False)
    collector = mocker.spy(SqlaTable, "_get_query_rls_cache_keys")

    keys = orders._get_query_rls_cache_keys(
        {
            "metrics": [],
            "groupby": ["amount"],
            "series_limit": 5,
            "extras": {"where": PREDICATE},
        }
    )

    assert keys == [RULE_KEY, VIEWER_KEY]
    assert collector.call_count == 2
    prequery = collector.call_args_list[1].args[1]
    assert prequery["row_limit"] == 5
    assert prequery["extras"] == {"where": PREDICATE}


FILTERED_READ = "SELECT * FROM ruled_sales WHERE (warehouse_id = 23)"
FILTERED_SUBQUERY = (
    "(SELECT MAX(amount) FROM "
    "(SELECT * FROM ruled_sales WHERE (warehouse_id = 23)) AS <alias>)"
)
HAVING_PREDICATE = "MAX(amount) = (SELECT MAX(amount) FROM ruled_sales)"


def _use_backend(mocker: Any, orders: SqlaTable, uri: str) -> None:
    """Point the dataset's database at another dialect, without a connection."""
    orders.database.sqlalchemy_uri = uri
    mocker.patch.object(orders.database, "get_default_catalog", return_value=None)
    mocker.patch.object(orders.database, "get_default_schema", return_value="main")


def _filtered_subquery(alias: str) -> str:
    """The sub-query of the predicate once its table carries the rule."""
    return FILTERED_SUBQUERY.replace("<alias>", alias)


def _condition(sql: str, engine: str) -> exp.Expression:
    """Parse ``sql`` where a predicate is embedded: on a ``WHERE``."""
    statement = SQLScript(f"SELECT 1 WHERE {sql}", engine).statements[0]  # noqa: S608
    select = cast(exp.Select, statement._parsed)
    return select.args["where"].this


@with_feature_flags(ALLOW_ADHOC_SUBQUERY=True)
def test_predicate_stays_a_comparison_on_mssql(
    orders_dataset: tuple[SqlaTable, list[str]], mocker: Any
) -> None:
    """T-SQL reads ``amount = (...)`` in a select list as an alias."""
    orders, _ = orders_dataset
    _use_backend(mocker, orders, "mssql+pymssql://")
    orders.fetch_values_predicate = PREDICATE

    predicate = str(orders.get_fetch_values_predicate())

    assert predicate == "amount = " + _filtered_subquery("[ruled_sales]")
    condition = _condition(predicate, "mssql")
    assert isinstance(condition, exp.EQ)
    assert isinstance(condition.left, exp.Column)
    assert isinstance(condition.right, exp.Subquery)
    assert not list(condition.find_all(exp.Alias))
    # the embedded text reads back as the same condition
    assert _condition(condition.sql(dialect="tsql"), "mssql") == condition


@with_feature_flags(ALLOW_ADHOC_SUBQUERY=True)
def test_chart_query_keeps_the_predicate_a_comparison_on_mssql(
    orders_dataset: tuple[SqlaTable, list[str]], mocker: Any
) -> None:
    orders, _ = orders_dataset
    _use_backend(mocker, orders, "mssql+pymssql://")
    orders.fetch_values_predicate = PREDICATE
    query = QueryObject(
        datasource=orders,
        columns=["amount"],
        metrics=[],
        apply_fetch_values_predicate=True,
    )

    sql = orders.get_query_str_extended(query.to_dict()).sql

    parsed = cast(exp.Select, SQLScript(sql, "mssql").statements[0]._parsed)
    condition = parsed.args["where"].this
    assert isinstance(condition, exp.EQ), sql
    assert FILTERED_READ in sql


@with_feature_flags(ALLOW_ADHOC_SUBQUERY=True)
@pytest.mark.parametrize(
    "expression, expression_type, expected",
    [
        (
            PREDICATE,
            SqlExpressionType.WHERE,
            "amount = " + _filtered_subquery("[ruled_sales]"),
        ),
        (
            HAVING_PREDICATE,
            SqlExpressionType.HAVING,
            "MAX(amount) = " + _filtered_subquery("[ruled_sales]"),
        ),
        # a select-list expression is still read as one, alias included
        (
            PREDICATE,
            SqlExpressionType.COLUMN,
            _filtered_subquery("[ruled_sales]") + " AS amount",
        ),
    ],
)
def test_validate_expression_parses_a_condition_as_one_on_mssql(
    orders_dataset: tuple[SqlaTable, list[str]],
    mocker: Any,
    expression: str,
    expression_type: SqlExpressionType,
    expected: str,
) -> None:
    orders, _ = orders_dataset
    _use_backend(mocker, orders, "mssql+pymssql://")
    execute = mocker.patch.object(
        SqlaTable,
        "_execute_validation_query",
        return_value={"valid": True, "errors": []},
    )

    assert orders.validate_expression(expression, expression_type)["valid"]

    # the last argument is the expression the validation query embeds
    assert execute.call_args.args[-1] == expected


@with_feature_flags(ALLOW_ADHOC_SUBQUERY=True)
@pytest.mark.parametrize(
    "uri, expected",
    [
        ("sqlite://", "amount = " + _filtered_subquery('"ruled_sales"')),
        ("postgresql://", "amount = " + _filtered_subquery('"ruled_sales"')),
        ("mysql://", "amount = " + _filtered_subquery("`ruled_sales`")),
    ],
)
def test_predicate_renders_the_same_in_or_out_of_a_select_list(
    orders_dataset: tuple[SqlaTable, list[str]],
    mocker: Any,
    uri: str,
    expected: str,
) -> None:
    """Where a select list reads a comparison as one, both contexts agree."""
    orders, _ = orders_dataset
    _use_backend(mocker, orders, uri)
    orders.fetch_values_predicate = PREDICATE

    assert str(orders.get_fetch_values_predicate()) == expected
    assert orders._validate_stored_expression(PREDICATE) == expected
    assert orders._validate_stored_expression(PREDICATE, predicate=True) == expected


@with_feature_flags(ALLOW_ADHOC_SUBQUERY=True)
@pytest.mark.parametrize(
    "predicate",
    [
        f"{PREDICATE} GROUP BY amount",
        f"{PREDICATE} ORDER BY amount",
        f"{PREDICATE} LIMIT 1",
    ],
)
def test_predicate_with_a_trailing_clause_is_refused_when_rewritten(
    orders_dataset: tuple[SqlaTable, list[str]], predicate: str
) -> None:
    """Text that is more than one condition can't be put back as one."""
    orders, _ = orders_dataset

    with pytest.raises(QueryObjectValidationError, match="cannot be safely rewritten"):
        orders._validate_stored_expression(predicate, predicate=True)


@with_feature_flags(ALLOW_ADHOC_SUBQUERY=True)
@pytest.mark.parametrize(
    "predicate",
    [
        # no sub-query
        "amount   >=  10",
        # a sub-query on a table without row filters
        "amount = (SELECT MAX(amount) FROM orders)",
        # not parseable as a condition
        "amount = (SELECT MAX(amount) FROM",
        "",
    ],
)
def test_predicate_that_needs_no_rewrite_is_returned_as_written(
    orders_dataset: tuple[SqlaTable, list[str]], predicate: str
) -> None:
    orders, _ = orders_dataset

    assert orders._validate_stored_expression(predicate, predicate=True) == predicate


@with_feature_flags(ALLOW_ADHOC_SUBQUERY=True)
def test_predicate_of_two_statements_is_refused(
    orders_dataset: tuple[SqlaTable, list[str]],
) -> None:
    orders, _ = orders_dataset

    with pytest.raises(QueryObjectValidationError, match="single SQL statement"):
        orders._validate_stored_expression(f"{PREDICATE}; SELECT 1", predicate=True)


def test_predicate_subquery_is_refused_as_a_condition_when_the_flag_is_off(
    orders_dataset: tuple[SqlaTable, list[str]], mocker: Any
) -> None:
    orders, _ = orders_dataset
    _use_flags(mocker, ALLOW_ADHOC_SUBQUERY=False)

    with pytest.raises(QueryObjectValidationError, match="sub-queries"):
        orders._validate_stored_expression(PREDICATE, predicate=True)


def test_validate_expression_reads_an_empty_condition_as_written(
    orders_dataset: tuple[SqlaTable, list[str]], mocker: Any
) -> None:
    orders, _ = orders_dataset
    collector = mocker.spy(SqlaTable, "_validate_stored_expression")
    execute = mocker.patch.object(
        SqlaTable,
        "_execute_validation_query",
        return_value={"valid": True, "errors": []},
    )

    assert orders.validate_expression("", SqlExpressionType.WHERE)["valid"]

    collector.assert_not_called()
    assert execute.call_args.args[-1] == ""


@with_feature_flags(ALLOW_ADHOC_SUBQUERY=True)
def test_validate_expression_reports_a_condition_it_cannot_put_back(
    orders_dataset: tuple[SqlaTable, list[str]],
) -> None:
    orders, statements = orders_dataset
    expression = f"{PREDICATE} GROUP BY amount"

    result = orders.validate_expression(expression, SqlExpressionType.WHERE)

    assert result == {
        "valid": False,
        "errors": [
            {
                "message": "Custom SQL fields cannot be safely rewritten "
                "with RLS filters.",
                "line_number": 1,
                "start_column": 0,
                "end_column": len(expression),
            }
        ],
    }
    assert not [sql for sql in statements if "ruled_sales" in sql]


MARKER = "fetch_values_predicate_query_time:1"


def _chart_query(**kwargs: Any) -> dict[str, Any]:
    return {"columns": ["amount"], "metrics": [], **kwargs}


def _chart_extra_keys(orders: SqlaTable, **kwargs: Any) -> list[Any]:
    return sorted(orders.get_extra_cache_keys(cast(Any, _chart_query(**kwargs))))


def _chart_marker(orders: SqlaTable, **kwargs: Any) -> str | None:
    return orders.get_fetch_values_predicate_cache_key(
        cast(Any, _chart_query(**kwargs))
    )


@with_feature_flags(ALLOW_ADHOC_SUBQUERY=True)
def test_chart_key_marks_a_query_that_embeds_the_rewritten_predicate(
    orders_dataset: tuple[SqlaTable, list[str]],
) -> None:
    """The key carries the same row filters whether the query embeds the stored
    text or the rewritten one, so the marker is what tells the results apart."""
    orders, _ = orders_dataset
    orders.fetch_values_predicate = PREDICATE

    assert _chart_marker(orders, apply_fetch_values_predicate=True) == MARKER
    assert _chart_extra_keys(orders, apply_fetch_values_predicate=True) == [RULE_KEY]


@pytest.mark.parametrize(
    "flag, rule, predicate, query, expected",
    [
        # the predicate is not applied
        (True, RULE_CLAUSE, PREDICATE, {}, []),
        (True, RULE_CLAUSE, PREDICATE, {"apply_fetch_values_predicate": False}, []),
        # not applied, next to another expression that reads the ruled table
        (
            True,
            RULE_CLAUSE,
            PREDICATE,
            {"extras": {"where": PREDICATE}},
            [RULE_KEY, VIEWER_KEY],
        ),
        # applied, but its tables carry no row filters
        (True, None, PREDICATE, {"apply_fetch_values_predicate": True}, []),
        (
            True,
            RULE_CLAUSE,
            "amount = (SELECT MAX(amount) FROM orders)",
            {"apply_fetch_values_predicate": True},
            [],
        ),
        # applied, without a sub-query
        (
            True,
            RULE_CLAUSE,
            "amount   >=  10",
            {"apply_fetch_values_predicate": True},
            [],
        ),
        # applied without a sub-query, next to an expression that has one
        (
            True,
            RULE_CLAUSE,
            "amount   >=  10",
            {"apply_fetch_values_predicate": True, "extras": {"where": PREDICATE}},
            [RULE_KEY, VIEWER_KEY],
        ),
        # no predicate to apply
        (
            True,
            RULE_CLAUSE,
            None,
            {"apply_fetch_values_predicate": True, "extras": {"where": PREDICATE}},
            [RULE_KEY, VIEWER_KEY],
        ),
        (True, RULE_CLAUSE, "", {"apply_fetch_values_predicate": True}, []),
        # sub-queries are refused, so nothing is rewritten
        (False, RULE_CLAUSE, PREDICATE, {"apply_fetch_values_predicate": True}, []),
    ],
)
def test_chart_key_is_not_marked_when_the_predicate_is_not_rewritten(
    orders_dataset: tuple[SqlaTable, list[str]],
    mocker: Any,
    flag: bool,
    rule: str | None,
    predicate: str | None,
    query: dict[str, Any],
    expected: list[str],
) -> None:
    orders, _ = orders_dataset
    orders.fetch_values_predicate = predicate
    _use_flags(mocker, ALLOW_ADHOC_SUBQUERY=flag)
    _use_rule(mocker, rule)
    mocker.patch("superset.utils.rls.get_user_id", return_value=1)
    collector = mocker.spy(SqlaTable, "_get_query_rls_cache_keys")

    assert _chart_marker(orders, **query) is None
    # the predicate's own row filters are only collected when it is applied
    applied = bool(query.get("apply_fetch_values_predicate") and predicate)
    assert collector.call_count == (1 if applied else 0)
    assert _chart_extra_keys(orders, **query) == expected


@with_feature_flags(ALLOW_ADHOC_SUBQUERY=True, ENABLE_TEMPLATE_PROCESSING=True)
def test_chart_key_marker_reads_the_predicate_the_chart_query_renders(
    orders_dataset: tuple[SqlaTable, list[str]],
) -> None:
    """A chart query renders the predicate with the dataset's template
    parameters, and the marker follows that rendering."""
    orders, _ = orders_dataset
    orders.fetch_values_predicate = "amount = (SELECT MAX(amount) FROM {{ source }})"

    orders.template_params = '{"source": "ruled_sales"}'
    assert _chart_marker(orders, apply_fetch_values_predicate=True) == MARKER
    orders.template_params = '{"source": "orders"}'
    assert _chart_marker(orders, apply_fetch_values_predicate=True) is None


def _chart_cache_key(orders: SqlaTable, **kwargs: Any) -> str | None:
    from superset.common.query_context_factory import QueryContextFactory

    context = QueryContextFactory().create(
        datasource={"id": orders.id, "type": "table"},
        queries=[_chart_query(**kwargs)],
    )
    return context.query_cache_key(context.queries[0])


@with_feature_flags(ALLOW_ADHOC_SUBQUERY=True)
def test_chart_cache_key_changes_only_for_a_rewritten_predicate(
    orders_dataset: tuple[SqlaTable, list[str]], mocker: Any
) -> None:
    """Through the chart key itself: without the marker, the key of a chart
    that embeds a rewritten predicate differs, and every other key is equal."""
    orders, _ = orders_dataset
    orders.fetch_values_predicate = PREDICATE
    queries: list[dict[str, Any]] = [
        {"apply_fetch_values_predicate": True},
        {},
        {"extras": {"where": PREDICATE}},
        {"apply_fetch_values_predicate": True, "row_limit": 5},
    ]

    marked = [_chart_cache_key(orders, **query) for query in queries]
    mocker.patch.object(
        SqlaTable, "get_fetch_values_predicate_cache_key", return_value=None
    )
    unmarked = [_chart_cache_key(orders, **query) for query in queries]

    assert all(marked)
    assert all(unmarked)
    assert [a == b for a, b in zip(marked, unmarked, strict=True)] == [
        False,
        True,
        True,
        False,
    ]


@with_feature_flags(ALLOW_ADHOC_SUBQUERY=True)
def test_chart_cache_key_material_gains_only_the_marker(
    orders_dataset: tuple[SqlaTable, list[str]], mocker: Any
) -> None:
    """The hashed material of a marked key is the unmarked material plus one
    entry, and a query that is not marked hashes nothing more."""
    orders, _ = orders_dataset
    orders.fetch_values_predicate = PREDICATE
    hashed = mocker.patch(
        "superset.common.query_object.hash_from_dict", return_value="hash"
    )

    def material(**query: Any) -> dict[str, Any]:
        _chart_cache_key(orders, **query)
        return dict(hashed.call_args.args[0])

    marked = material(apply_fetch_values_predicate=True)
    assert marked.pop("fetch_values_predicate") == MARKER
    assert "fetch_values_predicate" not in material()
    assert "fetch_values_predicate" not in material(extras={"where": PREDICATE})

    mocker.patch.object(
        SqlaTable, "get_fetch_values_predicate_cache_key", return_value=None
    )
    assert material(apply_fetch_values_predicate=True) == marked


def test_chart_cache_key_of_another_datasource_type_has_no_marker(
    app_context: None, mocker: Any
) -> None:
    """Only a dataset has a fetch values predicate to look up."""
    from superset.common.chart_data import ChartDataResultFormat, ChartDataResultType
    from superset.common.query_context import QueryContext
    from superset.models.sql_lab import Query

    mocker.patch(
        "superset.common.query_context_processor.security_manager.get_rls_cache_key",
        return_value=[],
    )
    hashed = mocker.patch(
        "superset.common.query_object.hash_from_dict", return_value="hash"
    )
    datasource = MagicMock(spec=Query)
    datasource.uid = "1__query"
    datasource.database = None
    datasource.changed_on = None
    datasource.verbose_map = {}
    datasource.get_extra_cache_keys.return_value = []
    query = QueryObject(
        datasource=datasource,
        columns=["amount"],
        metrics=[],
        apply_fetch_values_predicate=True,
    )
    context = QueryContext(
        datasource=datasource,
        queries=[query],
        slice_=None,
        form_data=None,
        result_type=ChartDataResultType.FULL,
        result_format=ChartDataResultFormat.JSON,
        cache_values={},
    )

    assert context.query_cache_key(query) == "hash"
    assert "fetch_values_predicate" not in hashed.call_args.args[0]


SOURCE_CHART_ID = 7
BASE_ANNOTATION_CONTEXT: dict[str, Any] = {
    "user_id": None,
    "source_rls": {str(SOURCE_CHART_ID): []},
    "semantic_filter_protocol": "semantic-null-filters-v2",
    "source_versions": {},
}
PREDICATE_RULES_COMPONENT = "source_fetch_values_predicate_rls"
# what a host hashes for a source whose queries embed the rewritten predicate
MARKED_SOURCE: dict[str, Any] = {
    "source_fetch_values_predicate": {str(SOURCE_CHART_ID): MARKER},
    PREDICATE_RULES_COMPONENT: {str(SOURCE_CHART_ID): [RULE_KEY]},
}


def _rule_key(clause: str) -> str:
    return f'["rls", null, "main", "ruled_sales", "({clause})"]'


def _layer(value: int = SOURCE_CHART_ID, **kwargs: Any) -> dict[str, Any]:
    return {
        "name": f"layer {value}",
        "sourceType": "line",
        "annotationType": "EVENT",
        "value": value,
        **kwargs,
    }


def _source_chart(
    orders: SqlaTable, *queries: dict[str, Any], chart_id: int = SOURCE_CHART_ID
) -> Any:
    """A chart on ``orders`` whose saved query context holds ``queries``."""
    from superset.models.slice import Slice
    from superset.utils import json

    return Slice(
        id=chart_id,
        datasource_type="table",
        datasource_id=orders.id,
        query_context=json.dumps(
            {
                "datasource": {"id": orders.id, "type": "table"},
                "queries": [_chart_query(**query) for query in queries],
            }
        ),
    )


def _use_charts(mocker: Any, *charts: Any) -> MagicMock:
    by_id = {chart.id: chart for chart in charts}
    return mocker.patch(
        "superset.common.query_context_processor.ChartDAO.find_by_id",
        side_effect=by_id.get,
    )


def _annotation_material(orders: SqlaTable, *layers: dict[str, Any]) -> dict[str, Any]:
    """The annotation part of what a host chart on ``orders`` hashes for its key.

    The host query does not apply the predicate itself.
    """
    from unittest.mock import patch

    with patch(
        "superset.common.query_object.hash_from_dict", return_value="hash"
    ) as hashed:
        _chart_cache_key(orders, annotation_layers=list(layers))
    material = dict(hashed.call_args.args[0])
    assert "fetch_values_predicate" not in material
    return material["annotation_context"]


@pytest.mark.parametrize("source_type", ["line", "table"])
@with_feature_flags(ALLOW_ADHOC_SUBQUERY=True)
def test_host_cache_key_changes_when_only_the_annotation_source_applies_the_predicate(
    orders_dataset: tuple[SqlaTable, list[str]], mocker: Any, source_type: str
) -> None:
    """Annotation rows are stored on the host chart's entry, so the host key
    follows the marker of the source chart's queries, through the chart key."""
    orders, _ = orders_dataset
    orders.fetch_values_predicate = PREDICATE
    _use_charts(mocker, _source_chart(orders, {"apply_fetch_values_predicate": True}))
    layer = _layer(sourceType=source_type)

    marked = _chart_cache_key(orders, annotation_layers=[layer])
    assert _annotation_material(orders, layer) == (
        BASE_ANNOTATION_CONTEXT | MARKED_SOURCE
    )

    mocker.patch.object(
        SqlaTable, "get_fetch_values_predicate_cache_key", return_value=None
    )
    assert marked
    assert _chart_cache_key(orders, annotation_layers=[layer]) != marked
    assert _annotation_material(orders, layer) == BASE_ANNOTATION_CONTEXT


@pytest.mark.parametrize(
    "predicate, saved_queries",
    [
        # the source chart does not apply the predicate
        (PREDICATE, [{}]),
        (PREDICATE, [{"apply_fetch_values_predicate": False}]),
        (PREDICATE, [{"extras": {"where": PREDICATE}}]),
        # applied, without a sub-query to rewrite
        ("amount   >=  10", [{"apply_fetch_values_predicate": True}]),
        # no predicate to apply
        (None, [{"apply_fetch_values_predicate": True}]),
        ("", [{"apply_fetch_values_predicate": True}]),
    ],
)
@with_feature_flags(ALLOW_ADHOC_SUBQUERY=True)
def test_host_cache_key_material_is_unchanged_for_an_unmarked_annotation_source(
    orders_dataset: tuple[SqlaTable, list[str]],
    mocker: Any,
    predicate: str | None,
    saved_queries: list[dict[str, Any]],
) -> None:
    """A host whose annotation source embeds no rewritten predicate hashes
    exactly what it hashed before, and so keeps its key."""
    orders, _ = orders_dataset
    orders.fetch_values_predicate = predicate
    _use_charts(mocker, _source_chart(orders, *saved_queries))

    assert _annotation_material(orders, _layer()) == BASE_ANNOTATION_CONTEXT


@with_feature_flags(ALLOW_ADHOC_SUBQUERY=True)
def test_annotation_source_chart_is_only_loaded_again_for_a_dataset_with_a_predicate(
    orders_dataset: tuple[SqlaTable, list[str]], mocker: Any
) -> None:
    orders, _ = orders_dataset
    chart = _source_chart(orders, {"apply_fetch_values_predicate": True})
    built = mocker.spy(type(chart), "get_query_context")

    orders.fetch_values_predicate = None
    find = _use_charts(mocker, chart)
    assert _annotation_material(orders, _layer()) == BASE_ANNOTATION_CONTEXT
    assert find.call_count == 1
    assert built.call_count == 0

    orders.fetch_values_predicate = PREDICATE
    find.reset_mock()
    assert _annotation_material(orders, _layer()) != BASE_ANNOTATION_CONTEXT
    assert find.call_count == 2
    assert built.call_count == 1


@with_feature_flags(ALLOW_ADHOC_SUBQUERY=True)
def test_host_cache_key_marks_each_annotation_source_on_its_own(
    orders_dataset: tuple[SqlaTable, list[str]], mocker: Any
) -> None:
    """Of several layers, only the ones whose source applies the predicate are
    marked, in any query of the source chart, and a deleted chart is not."""
    orders, _ = orders_dataset
    orders.fetch_values_predicate = PREDICATE
    _use_charts(
        mocker,
        _source_chart(orders, {}, {"apply_fetch_values_predicate": True}),
        _source_chart(orders, {}, chart_id=8),
    )

    material = _annotation_material(
        orders,
        _layer(8),
        _layer(),
        _layer(9),
        _layer(sourceType="NATIVE"),
    )

    assert material == BASE_ANNOTATION_CONTEXT | {
        "source_rls": {"8": [], "7": [], "9": None},
        "source_fetch_values_predicate": {"7": MARKER},
        PREDICATE_RULES_COMPONENT: {"7": [RULE_KEY]},
    }


@pytest.mark.parametrize(
    "query_context",
    [
        None,
        "",
        '{"datasource": {"id": 2, "type": "table"}}',
        '{"datasource": {"id": 2, "type": "table"}, "queries": "none"',
    ],
)
@with_feature_flags(ALLOW_ADHOC_SUBQUERY=True)
def test_annotation_source_without_a_usable_query_context_is_not_marked(
    orders_dataset: tuple[SqlaTable, list[str]],
    mocker: Any,
    query_context: str | None,
) -> None:
    """Such a layer fetches nothing, so there is no result to mark."""
    orders, _ = orders_dataset
    orders.fetch_values_predicate = PREDICATE
    chart = _source_chart(orders, {"apply_fetch_values_predicate": True})
    chart.query_context = query_context
    chart.table = orders
    _use_charts(mocker, chart)

    material = _annotation_material(orders, _layer())

    assert "source_fetch_values_predicate" not in material


@with_feature_flags(ALLOW_ADHOC_SUBQUERY=True, ENABLE_TEMPLATE_PROCESSING=True)
def test_annotation_source_marker_reads_the_query_the_layer_runs(
    orders_dataset: tuple[SqlaTable, list[str]], mocker: Any
) -> None:
    """The layer's overrides are applied before the marker is looked up, as
    they are before the source chart's queries run."""
    orders, _ = orders_dataset
    orders.fetch_values_predicate = (
        "amount = (SELECT MAX(amount) FROM "
        "{{ 'ruled_sales' if time_grain == 'P1D' else 'orders' }})"
    )
    _use_charts(mocker, _source_chart(orders, {"apply_fetch_values_predicate": True}))

    assert _annotation_material(orders, _layer()) == BASE_ANNOTATION_CONTEXT
    assert (
        _annotation_material(orders, _layer(overrides={"time_grain_sqla": "P1D"}))
        == BASE_ANNOTATION_CONTEXT | MARKED_SOURCE
    )


@with_feature_flags(ALLOW_ADHOC_SUBQUERY=True)
def test_annotation_source_is_marked_when_its_queries_cannot_be_built(
    orders_dataset: tuple[SqlaTable, list[str]], mocker: Any
) -> None:
    """A source that applies the predicate and whose queries cannot be read
    is keyed with the marked results, under the rules of the stored predicate
    when it reads a ruled table."""
    orders, _ = orders_dataset
    orders.fetch_values_predicate = PREDICATE
    chart = _source_chart(orders, {"apply_fetch_values_predicate": True})
    _use_charts(mocker, chart)
    mocker.patch.object(
        type(chart),
        "get_query_context",
        side_effect=QueryObjectValidationError("unreadable"),
    )

    assert _annotation_material(orders, _layer()) == (
        BASE_ANNOTATION_CONTEXT | MARKED_SOURCE
    )

    _use_rule(mocker, None)
    assert _annotation_material(orders, _layer()) == BASE_ANNOTATION_CONTEXT | {
        "source_fetch_values_predicate": {str(SOURCE_CHART_ID): MARKER}
    }


@with_feature_flags(ALLOW_ADHOC_SUBQUERY=True)
def test_annotation_source_chart_removed_between_reads_is_not_marked(
    orders_dataset: tuple[SqlaTable, list[str]], mocker: Any
) -> None:
    orders, _ = orders_dataset
    orders.fetch_values_predicate = PREDICATE
    chart = _source_chart(orders, {"apply_fetch_values_predicate": True})
    mocker.patch(
        "superset.common.query_context_processor.ChartDAO.find_by_id",
        side_effect=[chart, None],
    )

    assert _annotation_material(orders, _layer()) == BASE_ANNOTATION_CONTEXT


def test_annotation_source_of_another_datasource_type_is_not_looked_up(
    orders_dataset: tuple[SqlaTable, list[str]], mocker: Any
) -> None:
    """Only a dataset has a fetch values predicate marker to look up."""
    from superset.common.query_context_processor import QueryContextProcessor
    from superset.models.sql_lab import Query

    orders, _ = orders_dataset
    source = MagicMock(spec=Query, fetch_values_predicate=PREDICATE)
    source.get_inner_rls_cache_key.return_value = []
    mocker.patch.object(
        QueryContextProcessor, "_annotation_source_datasource", return_value=source
    )
    mocker.patch(
        "superset.common.query_context_processor.security_manager.get_rls_cache_key",
        return_value=[],
    )
    find = _use_charts(mocker)

    material = _annotation_material(orders, _layer())

    assert "source_fetch_values_predicate" not in material
    assert PREDICATE_RULES_COMPONENT not in material
    find.assert_not_called()


@with_feature_flags(ALLOW_ADHOC_SUBQUERY=True)
def test_host_cache_key_follows_the_rules_of_the_annotation_source_predicate(
    orders_dataset: tuple[SqlaTable, list[str]], mocker: Any
) -> None:
    """Annotation rows are stored on the host chart's entry, and the marker is
    the same under any rule, so the host key also holds the row filters of the
    tables the source predicate reads, as the source chart's own key does."""
    orders, _ = orders_dataset
    orders.fetch_values_predicate = PREDICATE
    _use_charts(mocker, _source_chart(orders, {"apply_fetch_values_predicate": True}))
    layer = _layer()

    def keys(clause: str | None) -> tuple[str | None, str | None]:
        _use_rule(mocker, clause)
        return (
            _chart_cache_key(orders, annotation_layers=[layer]),
            _chart_cache_key(orders, apply_fetch_values_predicate=True),
        )

    by_rule = [keys("warehouse_id = 23"), keys("warehouse_id = 40"), keys(None)]
    hosts = [host for host, _ in by_rule]
    sources = [source for _, source in by_rule]

    assert all(hosts)
    assert len(set(sources)) == 3
    assert len(set(hosts)) == 3
    assert keys("warehouse_id = 23") == by_rule[0]

    _use_rule(mocker, "warehouse_id = 40")
    assert _annotation_material(orders, layer) == BASE_ANNOTATION_CONTEXT | {
        "source_fetch_values_predicate": {str(SOURCE_CHART_ID): MARKER},
        PREDICATE_RULES_COMPONENT: {
            str(SOURCE_CHART_ID): [_rule_key("warehouse_id = 40")]
        },
    }


@with_feature_flags(ALLOW_ADHOC_SUBQUERY=True, ENABLE_TEMPLATE_PROCESSING=True)
def test_host_cache_key_holds_the_rules_of_each_query_that_applies_the_predicate(
    orders_dataset: tuple[SqlaTable, list[str]], mocker: Any
) -> None:
    """The rules are collected per query the layer runs, with that query's
    other expressions, as the source chart's own key collects them. A query
    that does not apply the predicate adds nothing."""
    orders, _ = orders_dataset
    orders.fetch_values_predicate = (
        "amount = (SELECT MAX(amount) FROM "
        "{{ 'ruled_sales' if row_limit == 5 else 'orders' }})"
    )
    collected = mocker.spy(SqlaTable, "_get_query_rls_cache_keys")
    applied = {"apply_fetch_values_predicate": True}
    _use_charts(
        mocker,
        _source_chart(
            orders,
            applied | {"row_limit": 5},
            applied | {"row_limit": 6},
            {"row_limit": 7, "extras": {"where": PREDICATE}},
        ),
    )

    material = _annotation_material(orders, _layer())

    assert material == BASE_ANNOTATION_CONTEXT | MARKED_SOURCE
    whole_queries = [
        call.args[1]["row_limit"]
        for call in collected.call_args_list
        if call.args[1].get("row_limit") in (5, 6, 7)
        and call.kwargs.get("template_processor") is None
    ]
    assert whole_queries == [5]


def _use_rules(mocker: Any, clauses: dict[int, str]) -> None:
    """Give each dataset id in ``clauses`` its one rule."""
    mocker.patch(
        "superset.connectors.sqla.models.security_manager.get_rls_filters",
        side_effect=lambda dataset: (
            [MagicMock(clause=clauses[dataset.id], group_key=None)]
            if dataset.id in clauses
            else []
        ),
    )


@with_feature_flags(ALLOW_ADHOC_SUBQUERY=True, ENABLE_TEMPLATE_PROCESSING=True)
def test_host_cache_key_holds_the_rules_of_every_layer_on_one_source_chart(
    orders_dataset: tuple[SqlaTable, list[str]], mocker: Any, session: Session
) -> None:
    """Two layers can run the same source chart under different overrides, and
    the host stores the rows of both. A predicate whose template reads another
    table for each then has rules per layer, and the host key holds them all,
    in the same order whichever layer comes first."""
    orders, _ = orders_dataset
    returns = SqlaTable(
        id=3, table_name="ruled_returns", schema="main", database=orders.database
    )
    session.add(returns)
    session.flush()
    orders.fetch_values_predicate = (
        "amount = (SELECT MAX(amount) FROM "
        "{{ 'ruled_sales' if time_grain == 'P1D' else 'ruled_returns' }})"
    )
    _use_charts(mocker, _source_chart(orders, {"apply_fetch_values_predicate": True}))
    daily = _layer(name="daily", overrides={"time_grain_sqla": "P1D"})
    monthly = _layer(name="monthly", overrides={"time_grain_sqla": "P1M"})

    def host(sales: str, returned: str) -> tuple[str | None, list[str]]:
        _use_rules(mocker, {1: sales, returns.id: returned})
        return (
            _chart_cache_key(orders, annotation_layers=[daily, monthly]),
            _annotation_material(orders, daily, monthly)[PREDICATE_RULES_COMPONENT][
                str(SOURCE_CHART_ID)
            ],
        )

    def returns_key(clause: str) -> str:
        return _rule_key(clause).replace("ruled_sales", "ruled_returns")

    key, rules = host("warehouse_id = 23", "warehouse_id = 7")
    assert key
    assert rules == sorted(
        [_rule_key("warehouse_id = 23"), returns_key("warehouse_id = 7")]
    )
    assert _annotation_material(orders, monthly, daily) == _annotation_material(
        orders, daily, monthly
    )

    # only the rule of the table the first layer's query reads
    first_key, first_rules = host("warehouse_id = 40", "warehouse_id = 7")
    assert first_key
    assert first_key != key
    assert first_rules == sorted(
        [_rule_key("warehouse_id = 40"), returns_key("warehouse_id = 7")]
    )

    # only the rule of the table the second layer's query reads
    second_key, second_rules = host("warehouse_id = 23", "warehouse_id = 8")
    assert second_key
    assert second_key not in (key, first_key)
    assert second_rules == sorted(
        [_rule_key("warehouse_id = 23"), returns_key("warehouse_id = 8")]
    )

    assert host("warehouse_id = 23", "warehouse_id = 7") == (key, rules)

    # one layer alone holds what it held before: its own query's rules
    _use_rules(mocker, {1: "warehouse_id = 23", returns.id: "warehouse_id = 7"})
    assert _annotation_material(orders, daily) == (
        BASE_ANNOTATION_CONTEXT | MARKED_SOURCE
    )


@with_feature_flags(ALLOW_ADHOC_SUBQUERY=True, EMBEDDED_SUPERSET=True)
def test_host_cache_key_differs_for_embedded_guests_under_different_rules(
    orders_dataset: tuple[SqlaTable, list[str]], mocker: Any
) -> None:
    """Every embedded guest has the same user id, so the rules their tokens
    put on the table the source predicate reads are what keys them apart."""
    orders, _ = orders_dataset
    orders.fetch_values_predicate = PREDICATE
    _use_rule(mocker, None)
    _use_charts(mocker, _source_chart(orders, {"apply_fetch_values_predicate": True}))
    layer = _layer()
    guest: dict[str, list[dict[str, Any]]] = {"rules": []}
    mocker.patch(
        "superset.connectors.sqla.models.security_manager.get_guest_rls_filters",
        side_effect=lambda dataset: [
            rule for rule in guest["rules"] if rule["dataset"] == dataset.id
        ],
    )
    mocker.patch(
        "superset.utils.rls.security_manager.get_current_guest_user_if_guest",
        side_effect=lambda: MagicMock(guest_token={"rls_rules": guest["rules"]}),
    )

    def as_guest(clause: str) -> tuple[str | None, dict[str, Any]]:
        # scoped to ``ruled_sales``, which neither chart is built on
        guest["rules"] = [{"dataset": 1, "clause": clause}]
        return (
            _chart_cache_key(orders, annotation_layers=[layer]),
            _annotation_material(orders, layer),
        )

    first_key, first = as_guest("warehouse_id = 23")
    second_key, second = as_guest("warehouse_id = 40")

    assert first["user_id"] == second["user_id"]
    assert first_key
    assert second_key
    assert first_key != second_key
    assert first[PREDICATE_RULES_COMPONENT] == {
        str(SOURCE_CHART_ID): [_rule_key("warehouse_id = 23")]
    }
    assert second[PREDICATE_RULES_COMPONENT] == {
        str(SOURCE_CHART_ID): [_rule_key("warehouse_id = 40")]
    }
    assert as_guest("warehouse_id = 23") == (first_key, first)


def test_host_cache_key_holds_the_rendered_row_filters_of_an_annotation_source(
    orders_dataset: tuple[SqlaTable, list[str]], mocker: Any
) -> None:
    """A source whose own row filters are templated adds their rendered form
    under its own entry, next to the entries for its predicate."""
    orders, _ = orders_dataset
    _use_charts(mocker, _source_chart(orders, {}))
    mocker.patch.object(
        SqlaTable, "get_rendered_rls_cache_key", return_value=["(tenant = 1)"]
    )

    assert _annotation_material(orders, _layer()) == BASE_ANNOTATION_CONTEXT | {
        "source_rendered_rls": {str(SOURCE_CHART_ID): ["(tenant = 1)"]}
    }
