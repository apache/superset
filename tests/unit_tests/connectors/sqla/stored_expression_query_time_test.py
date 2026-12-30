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
