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
The bytes each CSV export path writes for the same data.

Charts and SQL Lab each have a buffered and a streamed export. These tests run
the same rows through all four and compare whole files, including the places
where the paths differ, so that a refactor of the writers shows any change.
A difference recorded here describes the output; it is not a requirement.
"""

import sqlite3
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pandas as pd
import pytest
from flask import current_app
from pytest_mock import MockerFixture
from sqlalchemy.orm.session import Session

from superset.charts.client_processing import apply_client_processing
from superset.commands.sql_lab.export import SqlResultExportCommand
from superset.commands.sql_lab.streaming_export_command import (
    StreamingSqlResultExportCommand,
)
from superset.commands.streaming_export.base import encode_csv_stream
from superset.common.chart_data import ChartDataResultFormat, ChartDataResultType
from superset.db_engine_specs.base import BaseEngineSpec
from superset.result_set import SupersetResultSet
from superset.sqllab.limiting_factor import LimitingFactor
from superset.utils.core import extract_dataframe_dtypes

BOM = b"\xef\xbb\xbf"

# name, city, quantity, discount (an integer that can be null), price
ROWS: list[tuple[Any, ...]] = [
    ("plain", "Köln", 1, 5, 1.5),
    ('comma, "quote"', "two\nlines", 2, None, 2.0),
    ("=1+1", None, 3, 7, None),
    ("|pipe", "-5", 4, 8, 0.1),
]
LAB_SQL = "SELECT name, city, quantity, discount, price FROM sales ORDER BY quantity"
CHART_QUERY: dict[str, Any] = {
    "columns": ["name", "city", "quantity", "discount", "price"],
    "metrics": [],
    "orderby": [("quantity", True)],
    "is_timeseries": False,
}

Export = Callable[..., bytes]


@pytest.fixture
def datasource(session: Session, tmp_path: Path, mocker: MockerFixture) -> Any:
    """A dataset with labels for ``name`` and ``total`` on a real SQLite table."""
    from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn
    from superset.models.core import Database

    path = tmp_path / "sales.db"
    connection = sqlite3.connect(path)
    connection.execute(
        "CREATE TABLE sales "
        "(name TEXT, city TEXT, quantity INTEGER, discount INTEGER, price REAL)"
    )
    connection.executemany("INSERT INTO sales VALUES (?, ?, ?, ?, ?)", ROWS)
    connection.commit()
    connection.close()

    # The streamed exports open a session of their own to read the metadata.
    mocker.patch("superset.commands.streaming_export.base.db")
    SqlaTable.metadata.create_all(session.get_bind())
    table = SqlaTable(
        table_name="sales",
        database=Database(database_name="sales", sqlalchemy_uri=f"sqlite:///{path}"),
        columns=[
            TableColumn(column_name="name", type="TEXT", verbose_name="Name"),
            TableColumn(column_name="city", type="TEXT"),
            TableColumn(column_name="quantity", type="INTEGER"),
            TableColumn(column_name="discount", type="INTEGER"),
            TableColumn(column_name="price", type="REAL"),
        ],
        metrics=[
            SqlMetric(
                metric_name="total", verbose_name="Total", expression="SUM(quantity)"
            )
        ],
    )
    session.add(table)
    session.flush()
    return table


def _set_csv_export(mocker: MockerFixture, config: dict[str, Any]) -> None:
    mocker.patch.dict(current_app.config, {"CSV_EXPORT": config})


def _encode(chunks: Any) -> bytes:
    """Encode streamed chunks as both API endpoints do."""
    encoding = current_app.config["CSV_EXPORT"].get("encoding", "utf-8")
    return b"".join(encode_csv_stream(chunks, encoding))


def _serialize(
    df: pd.DataFrame,
    datasource: Any,
    result_type: ChartDataResultType = ChartDataResultType.FULL,
) -> bytes:
    """Write a chart's query result as the buffered export does."""
    # Avoid app-init regression: QueryContextProcessor imports SQL dataset models.
    from superset.common.query_context_processor import QueryContextProcessor

    query_context: Any = SimpleNamespace(
        datasource=datasource,
        result_format=ChartDataResultFormat.CSV,
        result_type=result_type,
        form_data={},
    )
    data = QueryContextProcessor(query_context).get_data(
        df, extract_dataframe_dtypes(df, datasource)
    )
    assert isinstance(data, bytes)
    return data


def _chart_buffered(datasource: Any, **query: Any) -> bytes:
    from superset.common.query_object import QueryObject

    query_object = QueryObject(datasource=datasource, **(query or CHART_QUERY))
    return _serialize(datasource.get_query_result(query_object).df, datasource)


def _chart_streamed(datasource: Any, **query: Any) -> bytes:
    from superset.commands.chart.data.streaming_export_command import (
        StreamingCSVExportCommand,
    )
    from superset.common.query_object import QueryObject

    query_object = QueryObject(datasource=datasource, **(query or CHART_QUERY))
    query_context: Any = SimpleNamespace(datasource=datasource, queries=[query_object])
    return _encode(StreamingCSVExportCommand(query_context).run()())


def _lab_query(mocker: MockerFixture, database: Any) -> None:
    """Have both SQL Lab commands find a query that ran on ``database``."""
    query = MagicMock(
        select_sql=LAB_SQL,
        database=database,
        catalog=None,
        schema=None,
        results_key=None,
        limit=None,
        limiting_factor=LimitingFactor.NOT_LIMITED,
    )
    for module in ("export", "streaming_export_command"):
        db = mocker.patch(f"superset.commands.sql_lab.{module}.db")
        found = db.session.query.return_value.filter_by.return_value
        found.one_or_none.return_value = query


def _lab_buffered() -> bytes:
    data: Any = SqlResultExportCommand("client_id").run()["data"]
    return data


def _lab_streamed() -> bytes:
    return _encode(StreamingSqlResultExportCommand("client_id").run()())


def _export_all(mocker: MockerFixture, datasource: Any) -> dict[str, bytes]:
    _lab_query(mocker, datasource.database)
    return {
        "chart buffered": _chart_buffered(datasource),
        "chart streamed": _chart_streamed(datasource),
        "lab buffered": _lab_buffered(),
        "lab streamed": _lab_streamed(),
    }


def test_csv_output_with_the_default_config(
    mocker: MockerFixture, datasource: Any
) -> None:
    """
    All paths quote, escape formulas and write the byte order mark alike.

    They differ in the line endings, in the labels of a chart's columns and in
    how a chart writes an integer column that holds a null.
    """
    assert current_app.config["CSV_EXPORT"] == {"encoding": "utf-8-sig"}

    buffered = (
        "name,city,quantity,discount,price\n"
        "plain,Köln,1,5,1.5\n"
        '"comma, ""quote""","two\nlines",2,,2.0\n'
        "'=1+1,,3,7,\n"
        "'\\|pipe,-5,4,8,0.1\n"
    )
    chart = (
        "Name,city,quantity,discount,price\n"
        "plain,Köln,1,5.0,1.5\n"
        '"comma, ""quote""","two\nlines",2,,2.0\n'
        "'=1+1,,3,7.0,\n"
        "'\\|pipe,-5,4,8.0,0.1\n"
    )
    streamed = (
        "name,city,quantity,discount,price\r\n"
        "plain,Köln,1,5,1.5\r\n"
        '"comma, ""quote""","two\nlines",2,,2.0\r\n'
        "'=1+1,,3,7,\r\n"
        "'\\|pipe,-5,4,8,0.1\r\n"
    )
    assert _export_all(mocker, datasource) == {
        "chart buffered": BOM + chart.encode(),
        "chart streamed": BOM + streamed.encode(),
        "lab buffered": BOM + buffered.encode(),
        "lab streamed": BOM + streamed.encode(),
    }


def test_every_path_applies_separator_decimal_and_encoding(
    mocker: MockerFixture, datasource: Any
) -> None:
    """``sep``, ``decimal`` and ``encoding`` work in all four exports."""
    _set_csv_export(mocker, {"sep": ";", "decimal": ",", "encoding": "latin-1"})

    for path, data in _export_all(mocker, datasource).items():
        header, first, *_ = data.decode("latin-1").splitlines()
        assert header.lower() == "name;city;quantity;discount;price", path
        discount = "5,0" if path == "chart buffered" else "5"
        assert first == f"plain;Köln;1;{discount};1,5", path


def test_only_buffered_paths_apply_the_other_csv_export_options(
    mocker: MockerFixture, datasource: Any
) -> None:
    """The streamed exports ignore options that belong to ``DataFrame.to_csv``."""
    _set_csv_export(
        mocker, {"na_rep": "N/A", "quotechar": "'", "lineterminator": "\r\n"}
    )

    files = _export_all(mocker, datasource)

    assert files["chart buffered"].decode().split("\r\n")[2:4] == [
        "'comma, \"quote\"','two\nlines',2,N/A,2.0",
        "'''=1+1',N/A,3,7.0,N/A",
    ]
    assert files["lab buffered"].decode().split("\r\n")[2:4] == [
        "'comma, \"quote\"','two\nlines',2,N/A,2.0",
        "'''=1+1',N/A,3,7,N/A",
    ]
    for path in ("chart streamed", "lab streamed"):
        assert files[path].decode().split("\r\n")[2:4] == [
            '"comma, ""quote""","two\nlines",2,,2.0',
            "'=1+1,,3,7,",
        ], path


def test_only_the_buffered_chart_export_applies_labels_and_post_processing(
    datasource: Any,
) -> None:
    """The streamed file holds the result of the SQL query, under its own names."""
    query: dict[str, Any] = {
        "columns": ["name"],
        "metrics": ["total"],
        "orderby": [("total", True)],
        "is_timeseries": False,
        "post_processing": [
            {
                "operation": "cum",
                "options": {"operator": "sum", "columns": {"total": "total"}},
            }
        ],
    }

    assert _chart_buffered(datasource, **query) == BOM + (
        b'Name,Total\nplain,1\n"comma, ""quote""",3\n\'=1+1,6\n\'\\|pipe,10\n'
    )
    assert _chart_streamed(datasource, **query) == BOM + (
        b'name,total\r\nplain,1\r\n"comma, ""quote""",2\r\n\'=1+1,3\r\n\'\\|pipe,4\r\n'
    )


def test_sql_lab_booleans_and_timestamps(
    mocker: MockerFixture, app_context: None
) -> None:
    """Values that SQLite has no type for, as other drivers return them."""
    _set_csv_export(mocker, {})
    mocker.patch("superset.commands.streaming_export.base.db")
    rows = [
        (True, datetime(2024, 1, 2), datetime(2024, 1, 2)),
        (False, datetime(2024, 2, 3), datetime(2024, 2, 3, 4, 5, 6, 7000)),
    ]
    names = ["flag", "day", "moment"]
    result = MagicMock()
    result.keys.return_value = names
    result.fetchmany.side_effect = [rows, []]
    engine = MagicMock()
    connection = engine.connect.return_value.__enter__.return_value
    connection.execution_options.return_value.exec_driver_sql.return_value = result
    database = MagicMock()
    database.db_engine_spec.engine = "postgresql"
    database.get_sqla_engine.return_value.__enter__.return_value = engine
    description: Any = [(name, None, None, None, None, None, None) for name in names]
    database.get_df.return_value = SupersetResultSet(
        rows, description, BaseEngineSpec
    ).to_pandas_df()
    _lab_query(mocker, database)

    # pandas leaves out a time that is midnight in the whole column.
    assert _lab_buffered().decode() == (
        "flag,day,moment\n"
        "True,2024-01-02,2024-01-02 00:00:00.000\n"
        "False,2024-02-03,2024-02-03 04:05:06.007\n"
    )
    assert _lab_streamed().decode() == (
        "flag,day,moment\r\n"
        "True,2024-01-02 00:00:00,2024-01-02 00:00:00\r\n"
        "False,2024-02-03 00:00:00,2024-02-03 04:05:06.007000\r\n"
    )


PIVOT_ROWS = pd.DataFrame(
    {
        "country": ["Germany", "Germany", "Italy", "Italy"],
        "name": ["a", "b", "a", "b"],
        "total": [1, 2, 3, 5],
    }
)


@pytest.mark.parametrize(
    ("options", "expected"),
    [
        (
            {"groupbyRows": ["country", "name"], "groupbyColumns": []},
            "country,Name,Total\nGermany,a,1\nGermany,b,2\nItaly,a,3\nItaly,b,5\n",
        ),
        (
            {"groupbyRows": ["country"], "groupbyColumns": ["name"]},
            ",Total a,Total b\nGermany,1,2\nItaly,3,5\n",
        ),
        (
            {
                "groupbyRows": ["country"],
                "groupbyColumns": ["name"],
                "rowTotals": True,
                "colTotals": True,
            },
            (
                ",Total a,Total b,Total Subtotal,Total (Sum)\n"
                "Germany,1,2,3,3\nItaly,3,5,8,8\nTotal (Sum),4,7,11,11\n"
            ),
        ),
        (
            {
                "groupbyRows": ["country"],
                "groupbyColumns": ["name"],
                "metricsLayout": "ROWS",
            },
            ",country,a,b\nTotal,Germany,1,2\nTotal,Italy,3,5\n",
        ),
    ],
)
def test_pivoted_csv(datasource: Any, options: dict[str, Any], expected: str) -> None:
    """The file is written, read back, pivoted and written again."""
    assert _pivot(PIVOT_ROWS, datasource, **options) == expected


def test_pivoted_csv_with_configured_separators(
    mocker: MockerFixture, datasource: Any
) -> None:
    """Both writes and the read in between use the configured separators."""
    _set_csv_export(mocker, {"sep": ";", "decimal": ",", "encoding": "utf-8"})
    df = PIVOT_ROWS.assign(total=[1.5, 2.25, 3.0, 5.5])

    assert (
        _pivot(df, datasource, groupbyRows=["country"], groupbyColumns=["name"])
        == ";Total a;Total b\nGermany;1,5;2,25\nItaly;3,0;5,5\n"
    )


def test_pivoted_csv_of_a_timestamp_metric(datasource: Any) -> None:
    """A timestamp is text by the time it is pivoted, so it is kept as it is."""
    df = pd.DataFrame(
        {
            "country": ["Germany", "Italy"],
            "total": pd.to_datetime(["2024-01-02 03:04:05", "2024-02-03 00:00:00"]),
        }
    )

    assert (
        _pivot(df, datasource, groupbyRows=["country"], groupbyColumns=[])
        == ",Total\nGermany,2024-01-02 03:04:05\nItaly,2024-02-03 00:00:00\n"
    )


def _pivot(df: pd.DataFrame, datasource: Any, **options: Any) -> str:
    """Export ``df`` as a pivot table's **Export to pivoted .CSV** does."""
    query = {
        "result_format": ChartDataResultFormat.CSV,
        "colnames": list(df.columns),
        "data": _serialize(df.copy(), datasource, ChartDataResultType.POST_PROCESSED),
    }
    form_data = {"viz_type": "pivot_table_v2", "metrics": ["total"], **options}
    result = apply_client_processing({"queries": [query]}, form_data, datasource)
    return result["queries"][0]["data"]
