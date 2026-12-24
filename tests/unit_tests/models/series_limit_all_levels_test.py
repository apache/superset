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
A rollup level that does not group by the series columns (the grand total of a
grouping-sets fallback) must still be limited to the top series, so non-additive
totals agree with the native GROUPING SETS query.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from unittest.mock import MagicMock, patch

import pandas as pd
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm.session import Session

from superset.common.query_context_processor import QueryContextProcessor
from superset.common.query_object import QueryObject
from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn
from superset.models.core import Database
from superset.models.helpers import QueryResult, SQLA_QUERY_KEYS

INSERT_ROWS = (
    "INSERT INTO orders VALUES "
    "('a', 'x', 10), ('a', 'y', 20), ('b', 'x', 30), ('b', 'y', 40), "
    "('c', 'x', 1), ('c', 'y', 2)"
)
AVG: list[Any] = [
    {"expressionType": "SQL", "sqlExpression": "AVG(amount)", "label": "avg"}
]


def _total(session: Session, **overrides: Any) -> float:
    SqlaTable.metadata.create_all(session.get_bind())
    table = SqlaTable(
        database=Database(database_name="db", sqlalchemy_uri="sqlite://"),
        schema=None,
        table_name="orders",
        columns=[
            TableColumn(column_name="region", type="TEXT"),
            TableColumn(column_name="product", type="TEXT"),
            TableColumn(column_name="amount", type="FLOAT"),
        ],
        metrics=[SqlMetric(metric_name="m", expression="1")],
    )
    query_obj: dict[str, Any] = {
        "metrics": AVG,
        "is_timeseries": False,
        "row_limit": None,
        "filter": [],
        "extras": {},
        "orderby": [],
        "columns": [],
        "series_columns": ["region"],
        "series_limit": 2,
        "series_limit_metric": AVG[0],
        "order_desc": True,
    }
    query_obj.update(overrides)
    sqla_query = table.get_sqla_query(**query_obj).sqla_query
    with table.database.get_sqla_engine() as engine:
        sql = str(
            sqla_query.compile(
                dialect=engine.dialect, compile_kwargs={"literal_binds": True}
            )
        )
    with create_engine("sqlite://").begin() as connection:
        connection.exec_driver_sql(
            "CREATE TABLE orders (region TEXT, product TEXT, amount FLOAT)"
        )
        connection.exec_driver_sql(INSERT_ROWS)
        rows = connection.exec_driver_sql(sql).fetchall()
    assert len(rows) == 1, sql
    return rows[0][-1]


def test_grand_total_level_ignores_series_limit_by_default(session: Session) -> None:
    assert _total(session) == pytest.approx(103 / 6)


def test_grand_total_level_is_limited_to_top_series(session: Session) -> None:
    # Top two regions by AVG are b (35) and a (15): (10+20+30+40) / 4 = 25.
    assert _total(session, extras={"series_limit_all_levels": True}) == 25.0


def test_fallback_row_limit_keeps_the_same_leaf_groups_at_every_level(
    session: Session,
) -> None:
    """
    The top two leaf groups are (NULL, z) and one of the tied (a, y) / (b, x).
    Every level must keep the NULL group and settle the tie in column order, as
    the native query does, even though the levels select the columns in
    different orders.
    """
    SqlaTable.metadata.create_all(session.get_bind())
    table = SqlaTable(
        database=Database(database_name="db", sqlalchemy_uri="sqlite://"),
        table_name="orders",
        columns=[
            TableColumn(column_name="region", type="TEXT"),
            TableColumn(column_name="product", type="TEXT"),
            TableColumn(column_name="amount", type="FLOAT"),
        ],
    )
    source = create_engine("sqlite://")
    with source.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TABLE orders (region TEXT, product TEXT, amount FLOAT)"
        )
        connection.exec_driver_sql(
            "INSERT INTO orders VALUES (NULL, 'z', 40), (NULL, 'z', 60), "
            "('a', 'y', 10), ('b', 'x', 10), ('c', 'w', 1)"
        )

    def run(query: QueryObject) -> QueryResult:
        query_obj: dict[str, Any] = {
            k: v for k, v in query.to_dict().items() if k in SQLA_QUERY_KEYS
        }
        sqla_query = table.get_sqla_query(**query_obj).sqla_query
        sql = str(
            sqla_query.compile(
                dialect=source.dialect, compile_kwargs={"literal_binds": True}
            )
        )
        with source.connect() as connection:
            rows = connection.exec_driver_sql(sql)
            df = pd.DataFrame(rows.fetchall(), columns=list(rows.keys()))
        return QueryResult(df=df, query=sql, duration=timedelta(0))

    processor = QueryContextProcessor(MagicMock())
    processor._qc_datasource = table
    query = QueryObject(
        datasource=table,
        columns=["region", "product"],
        metrics=AVG,
        row_limit=2,
        is_timeseries=False,
        grouping_sets=[["region", "product"], ["product"], ["region"], []],
    )
    with (
        patch.object(SqlaTable, "get_query_result", side_effect=run),
        patch(
            "superset.common.query_context_processor.chart_query_cancel_requested",
            return_value=False,
        ),
    ):
        df = processor._grouping_sets_fallback(query).df

    rows = {
        (
            None if pd.isna(row["region"]) else row["region"],
            None if pd.isna(row["product"]) else row["product"],
            row["avg"],
        )
        for row in df.to_dict("records")
    }
    assert len(df) == 7
    assert rows == {
        (None, "z", 50.0),
        ("a", "y", 10.0),
        (None, "y", 10.0),
        (None, None, 50.0),
        ("a", None, 10.0),
        (None, None, 110 / 3),
    }
