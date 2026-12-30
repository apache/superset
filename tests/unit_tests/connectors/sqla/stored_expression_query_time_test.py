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


@with_feature_flags(ALLOW_ADHOC_SUBQUERY=True)
def test_expression_rules_are_collected_when_the_time_column_is_unknown(
    orders_dataset: tuple[SqlaTable, list[str]],
) -> None:
    orders, _ = orders_dataset

    keys = orders._get_query_rls_cache_keys(
        {"granularity": "not_a_time_column", "extras": {"where": PREDICATE}}
    )

    assert keys == [RULE_KEY]


@with_feature_flags(ALLOW_ADHOC_SUBQUERY=True)
def test_expression_rules_are_collected_for_a_series_limit_prequery(
    orders_dataset: tuple[SqlaTable, list[str]], mocker: Any
) -> None:
    orders, _ = orders_dataset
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

    assert keys == [RULE_KEY]
    assert collector.call_count == 2
    prequery = collector.call_args_list[1].args[1]
    assert prequery["row_limit"] == 5
    assert prequery["extras"] == {"where": PREDICATE}
