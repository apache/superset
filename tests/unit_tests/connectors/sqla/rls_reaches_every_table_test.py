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
Every real read of a ruled table in a generated chart query carries that
table's row-level filter, across the expression shapes that reference a table
without the outer ``FROM`` doing so: a sub-query in a saved metric or
calculated column, a sub-query typed as an ad-hoc metric, dataset SQL built on
a CTE, and dataset SQL whose CTE is named like the ruled table.

The check is structural: for each shape, the generated SQL is parsed and every
read of the ruled table must sit under the rule's predicate. It guards the
contract that a filter reaches the table wherever it is read, not only on the
dataset's outer query, so a new expression sink can't quietly read the table
unfiltered.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any, cast
from unittest.mock import MagicMock

import pytest
from flask_appbuilder.security.sqla.models import User
from pytest_mock import MockerFixture
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlglot import exp

from superset import security_manager
from superset.common.query_object import QueryObject
from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn
from superset.models.core import Database
from superset.sql.parse import SQLScript
from superset.superset_typing import AdhocMetric, QueryObjectDict
from superset.utils.core import override_user
from tests.unit_tests.conftest import with_feature_flags

# warehouse 23 passes the rule; warehouse 40's rows must never reach a result
RULE_CLAUSE = "warehouse_id = 23"
SUBQUERY = "(SELECT SUM(amount) FROM secret_sales)"


@pytest.fixture
def ruled_virtual_dataset(
    mocker: Any,
    session: Session,
    app_context: None,
) -> Iterator[tuple[SqlaTable, MagicMock]]:
    """A virtual dataset on a database that holds one ruled physical table.

    The physical table ``secret_sales`` carries ``warehouse_id = 23``. The
    virtual dataset reads nothing itself (``SELECT 1``), so any filtered read
    of ``secret_sales`` comes only from the expression under test.
    """
    SqlaTable.metadata.create_all(session.get_bind())
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TABLE secret_sales (warehouse_id INTEGER, amount INTEGER)"
        )
        connection.exec_driver_sql(
            "INSERT INTO secret_sales VALUES (23, 10), (23, 5), (40, 1000)"
        )
    database = Database(id=1, database_name="analytic", sqlalchemy_uri="sqlite://")
    mocker.patch.object(database, "_get_sqla_engine", return_value=engine)
    physical = SqlaTable(
        id=1, table_name="secret_sales", schema="main", database=database
    )
    session.add(physical)
    session.flush()
    virtual = SqlaTable(
        id=2,
        table_name="virtual",
        sql="SELECT 1 AS one",
        schema="main",
        database=database,
        columns=[TableColumn(column_name="one", type="INTEGER")],
    )
    rule = MagicMock(clause=RULE_CLAUSE, group_key=None)
    mocker.patch(
        "superset.connectors.sqla.models.security_manager.get_rls_filters",
        side_effect=lambda dataset: [rule] if dataset.id == physical.id else [],
    )
    mocker.patch(
        "superset.connectors.sqla.models.security_manager.get_guest_rls_filters",
        return_value=[],
    )
    with session.no_autoflush:
        yield virtual, rule
    engine.dispose()


def _reads_of_secret_sales_are_all_filtered(sql: str) -> bool:
    """Every real read of ``secret_sales`` in ``sql`` sits under its rule.

    A read is "filtered" when the ``SELECT`` that owns it carries the rule on
    its ``WHERE`` (the RLS sub-query wraps the table in
    ``SELECT * FROM secret_sales WHERE (warehouse_id = 23)``). A reference that
    resolves to a same-named CTE, not the physical table, is not a read: those
    are skipped, matching how ``apply_rls`` picks the tables to rewrite.

    Returns ``False`` when there is no real read at all, so a shape that drops
    the table entirely can't pass by vacuity.
    """
    parsed = cast(exp.Expression, SQLScript(sql, engine="sqlite").statements[0]._parsed)
    cte_names = {cte.alias_or_name for cte in parsed.find_all(exp.CTE)}
    reads = [
        t
        for t in parsed.find_all(exp.Table)
        if t.name == "secret_sales" and (t.db or t.name not in cte_names)
    ]
    if not reads:
        return False
    for table in reads:
        select = table.find_ancestor(exp.Select)
        where = select.args.get("where") if select else None
        if not (where and "warehouse_id = 23" in where.sql().replace('"', "")):
            return False
    return True


def _run(virtual: SqlaTable, query: QueryObjectDict) -> str:
    result = virtual.get_query_result(
        QueryObject(
            datasource=virtual,
            columns=query.get("columns", []),
            metrics=query.get("metrics", []),
            orderby=query.get("orderby"),
            extras=query.get("extras"),
        )
    )
    assert result.status == "success", result.error_message
    return result.query


@with_feature_flags(ALLOW_ADHOC_SUBQUERY=True)
def test_saved_metric_subquery_reaches_the_ruled_table(
    ruled_virtual_dataset: tuple[SqlaTable, MagicMock],
) -> None:
    virtual, _ = ruled_virtual_dataset
    virtual.metrics = [SqlMetric(metric_name="m", expression=f"SUM({SUBQUERY})")]
    sql = _run(virtual, {"columns": [], "metrics": ["m"]})
    assert _reads_of_secret_sales_are_all_filtered(sql), sql


@with_feature_flags(ALLOW_ADHOC_SUBQUERY=True)
def test_adhoc_metric_subquery_reaches_the_ruled_table(
    mocker: MockerFixture,
    session: Session,
    ruled_virtual_dataset: tuple[SqlaTable, MagicMock],
) -> None:
    virtual, _ = ruled_virtual_dataset
    adhoc = cast(
        AdhocMetric,
        {"expressionType": "SQL", "sqlExpression": f"SUM({SUBQUERY})", "label": "m"},
    )
    physical: SqlaTable = (
        session.query(SqlaTable).filter_by(table_name="secret_sales").one()
    )
    viewer: User = User(id=1, username="viewer")
    mocker.patch.object(
        security_manager,
        "_has_view_access",
        side_effect=lambda user, perm, view: (
            user is viewer and perm == "datasource_access" and view == physical.perm
        ),
    )
    with override_user(viewer):
        sql: str = _run(virtual, {"columns": [], "metrics": [adhoc]})
    assert _reads_of_secret_sales_are_all_filtered(sql), sql


@with_feature_flags(ALLOW_ADHOC_SUBQUERY=True)
def test_calculated_column_subquery_reaches_the_ruled_table(
    ruled_virtual_dataset: tuple[SqlaTable, MagicMock],
) -> None:
    virtual, _ = ruled_virtual_dataset
    virtual.columns = [
        TableColumn(column_name="one", type="INTEGER"),
        TableColumn(column_name="c", expression=SUBQUERY),
    ]
    sql = _run(virtual, {"columns": ["c"], "metrics": []})
    assert _reads_of_secret_sales_are_all_filtered(sql), sql


@with_feature_flags(ALLOW_ADHOC_SUBQUERY=True)
def test_dataset_sql_cte_reaches_the_ruled_table(
    ruled_virtual_dataset: tuple[SqlaTable, MagicMock],
) -> None:
    virtual, _ = ruled_virtual_dataset
    virtual.sql = "WITH c AS (SELECT * FROM secret_sales) SELECT warehouse_id FROM c"
    sql = _run(virtual, {"columns": ["warehouse_id"], "metrics": []})
    assert _reads_of_secret_sales_are_all_filtered(sql), sql


@with_feature_flags(ALLOW_ADHOC_SUBQUERY=True)
def test_dataset_sql_cte_named_like_the_ruled_table_reaches_it(
    ruled_virtual_dataset: tuple[SqlaTable, MagicMock],
) -> None:
    virtual, _ = ruled_virtual_dataset
    virtual.sql = (
        "WITH secret_sales AS (SELECT * FROM main.secret_sales) "
        "SELECT warehouse_id FROM secret_sales"
    )
    sql = _run(virtual, {"columns": ["warehouse_id"], "metrics": []})
    assert _reads_of_secret_sales_are_all_filtered(sql), sql
