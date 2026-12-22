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
from __future__ import annotations

import io
import sqlite3
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
from pytest_mock import MockerFixture
from sqlalchemy.orm.session import Session

from superset.common.chart_data import ChartDataResultFormat, ChartDataResultType
from superset.common.query_context import QueryContext
from superset.common.query_context_factory import QueryContextFactory
from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn
from superset.db_engine_specs.sqlite import SqliteEngineSpec
from superset.models.core import Database

ROLLUP_QUERY: dict[str, Any] = {
    "columns": ["a", "b"],
    "metrics": ["avg_v"],
    "orderby": [["avg_v", True]],
    "row_limit": 3,
    "grouping_sets": [["a", "b"], ["a"], []],
}


@pytest.fixture
def table(session: Session, tmp_path: Path) -> SqlaTable:
    path = tmp_path / "pivot.db"
    connection = sqlite3.connect(path)
    connection.execute("CREATE TABLE t (a TEXT, b TEXT, v INTEGER)")
    connection.executemany(
        "INSERT INTO t VALUES (?, ?, ?)",
        [("x", "p", 1), ("x", "q", 2), ("y", "p", 3), ("y", "q", 4)],
    )
    connection.commit()
    connection.close()

    SqlaTable.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    database = Database(database_name="db", sqlalchemy_uri=f"sqlite:///{path}")
    sqla_table = SqlaTable(
        table_name="t",
        database=database,
        columns=[
            TableColumn(column_name="a", type="TEXT", groupby=True),
            TableColumn(column_name="b", type="TEXT", groupby=True),
            TableColumn(column_name="v", type="INTEGER"),
        ],
        metrics=[SqlMetric(metric_name="avg_v", expression="AVG(v)")],
    )
    session.add(database)
    session.add(sqla_table)
    session.flush()
    return sqla_table


def create_context(
    table: SqlaTable,
    result_type: ChartDataResultType,
    result_format: ChartDataResultFormat,
) -> QueryContext:
    return QueryContextFactory().create(
        datasource={"type": "table", "id": table.id},
        queries=[dict(ROLLUP_QUERY)],
        form_data={"viz_type": "pivot_table_v2"},
        result_type=result_type,
        result_format=result_format,
        force=True,
    )


@pytest.mark.parametrize(
    "result_type, result_format",
    [
        (ChartDataResultType.FULL, ChartDataResultFormat.CSV),
        (ChartDataResultType.FULL, ChartDataResultFormat.XLSX),
        (ChartDataResultType.RESULTS, ChartDataResultFormat.CSV),
        (ChartDataResultType.RESULTS, ChartDataResultFormat.XLSX),
    ],
)
def test_plain_export_of_rollup_query_has_only_leaf_rows(
    table: SqlaTable,
    result_type: ChartDataResultType,
    result_format: ChartDataResultFormat,
) -> None:
    context = create_context(table, result_type, result_format)
    data = context.get_payload()["queries"][0]["data"]

    if result_format == ChartDataResultFormat.CSV:
        df = pd.read_csv(io.BytesIO(data), encoding="utf-8-sig")
    else:
        df = pd.read_excel(io.BytesIO(data))

    assert list(df.columns) == ["a", "b", "avg_v"]
    assert df.values.tolist() == [["x", "p", 1.0], ["x", "q", 2.0], ["y", "p", 3.0]]


@pytest.mark.parametrize(
    "result_type, result_format",
    [
        (ChartDataResultType.FULL, ChartDataResultFormat.JSON),
        (ChartDataResultType.POST_PROCESSED, ChartDataResultFormat.CSV),
        (ChartDataResultType.POST_PROCESSED, ChartDataResultFormat.XLSX),
    ],
)
def test_chart_and_pivoted_export_keep_rollup_levels(
    table: SqlaTable,
    result_type: ChartDataResultType,
    result_format: ChartDataResultFormat,
) -> None:
    context = create_context(table, result_type, result_format)

    assert context.queries[0].grouping_sets == ROLLUP_QUERY["grouping_sets"]


@pytest.mark.parametrize(
    "result_type, result_format, native",
    [
        (ChartDataResultType.FULL, ChartDataResultFormat.CSV, False),
        (ChartDataResultType.RESULTS, ChartDataResultFormat.XLSX, False),
        (ChartDataResultType.FULL, ChartDataResultFormat.JSON, True),
        (ChartDataResultType.POST_PROCESSED, ChartDataResultFormat.CSV, True),
    ],
)
def test_native_grouping_sets_sql_only_for_chart_and_pivoted_export(
    mocker: MockerFixture,
    table: SqlaTable,
    result_type: ChartDataResultType,
    result_format: ChartDataResultFormat,
    native: bool,
) -> None:
    mocker.patch.object(SqliteEngineSpec, "supports_grouping_sets", True)
    context = create_context(table, result_type, result_format)

    sql = table.get_query_str(context.queries[0].to_dict())

    assert ("GROUPING SETS" in sql) is native
    assert ("LIMIT 3" in sql) is not native
