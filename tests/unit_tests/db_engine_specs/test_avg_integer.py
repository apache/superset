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
"""AVG() of integer columns must keep its fraction on truncating engines."""

import pytest
import sqlalchemy as sa

from superset.db_engine_specs.db2 import Db2EngineSpec
from superset.db_engine_specs.ibmi import IBMiEngineSpec
from superset.db_engine_specs.mssql import AzureSynapseSpec, MssqlEngineSpec
from superset.db_engine_specs.postgres import PostgresEngineSpec
from superset.db_engine_specs.redshift import RedshiftEngineSpec


def _render(expr: sa.ColumnElement) -> str:
    return str(expr.compile(compile_kwargs={"literal_binds": True})).lower()


@pytest.mark.parametrize(
    "spec,expected_cast",
    [
        (MssqlEngineSpec, "numeric(38, 6)"),
        (AzureSynapseSpec, "numeric(38, 6)"),
        (RedshiftEngineSpec, "numeric(38, 6)"),
        (Db2EngineSpec, "numeric(31, 6)"),
        (IBMiEngineSpec, "numeric(31, 6)"),
    ],
)
@pytest.mark.parametrize(
    "native_type",
    ["INTEGER", "BIGINT", "SMALLINT", "TINYINT", "INT", "BIT", "BOOLEAN"],
)
def test_avg_casts_integer_inputs(spec, expected_cast, native_type) -> None:
    rendered = _render(spec.get_avg_expression(sa.column("rating"), native_type))
    assert f"avg(cast(rating as {expected_cast}))" in rendered


@pytest.mark.parametrize(
    "native_type", ["DECIMAL(38,10)", "FLOAT", "DOUBLE", "MONEY", None, ""]
)
def test_avg_leaves_non_integer_inputs_alone(native_type) -> None:
    rendered = _render(
        MssqlEngineSpec.get_avg_expression(sa.column("amount"), native_type)
    )
    assert rendered == "avg(amount)"


def test_avg_unchanged_on_fractional_engine() -> None:
    rendered = _render(
        PostgresEngineSpec.get_avg_expression(sa.column("rating"), "INTEGER")
    )
    assert rendered == "avg(rating)"


def test_avg_unwraps_labelled_calculated_column() -> None:
    labelled = sa.column("rating").label("rating")
    rendered = _render(MssqlEngineSpec.get_avg_expression(labelled, "INTEGER"))
    assert "avg(cast(rating as numeric(38, 6)))" in rendered
    assert "as rating" not in rendered


@pytest.mark.parametrize(
    "spec,element,expected",
    [
        # Only a Label may be unwrapped; other wrappers keep their meaning.
        (MssqlEngineSpec, -sa.column("rating"), "avg(cast(-rating as numeric(38, 6)))"),
        (PostgresEngineSpec, -sa.column("rating"), "avg(-rating)"),
        (
            MssqlEngineSpec,
            sa.distinct(sa.column("rating")),
            "avg(distinct cast(rating as numeric(38, 6)))",
        ),
        (PostgresEngineSpec, sa.distinct(sa.column("rating")), "avg(distinct rating)"),
        (PostgresEngineSpec, sa.column("rating").label("rating"), "avg(rating)"),
        (MssqlEngineSpec, sa.column("rating"), "avg(cast(rating as numeric(38, 6)))"),
    ],
)
def test_avg_preserves_non_label_wrappers(spec, element, expected) -> None:
    assert _render(spec.get_avg_expression(element, "INTEGER")) == expected


def test_adhoc_avg_metric_casts_on_mssql_dataset() -> None:
    from superset.connectors.sqla.models import SqlaTable, TableColumn
    from superset.models.core import Database

    table = SqlaTable(
        table_name="reviews",
        database=Database(
            id=1,
            database_name="ms",
            sqlalchemy_uri="mssql+pymssql://user:pass@host/db",
        ),
        columns=[TableColumn(column_name="rating", type="INTEGER")],
    )
    from superset.superset_typing import AdhocMetric

    metric: AdhocMetric = {
        "expressionType": "SIMPLE",
        "aggregate": "AVG",
        "column": {"column_name": "rating", "type": "INTEGER"},
        "label": "avg_rating",
    }
    rendered = _render(table.adhoc_metric_to_sqla(metric, {"rating": table.columns[0]}))
    assert "avg(cast(rating as numeric(38, 6)))" in rendered


@pytest.mark.parametrize("dataset_type", [None, "", "   "])
def test_adhoc_avg_metric_falls_back_to_metric_type(dataset_type) -> None:
    """A dataset column without a type must not hide the metric's type.

    The column exists in the dataset but carries no type, while the
    adhoc metric still knows it is an integer, so the cast must apply.
    """
    from superset.connectors.sqla.models import SqlaTable, TableColumn
    from superset.models.core import Database
    from superset.superset_typing import AdhocMetric

    table = SqlaTable(
        table_name="reviews",
        database=Database(
            id=1,
            database_name="ms",
            sqlalchemy_uri="mssql+pymssql://user:pass@host/db",
        ),
        columns=[TableColumn(column_name="rating", type=dataset_type)],
    )
    metric: AdhocMetric = {
        "expressionType": "SIMPLE",
        "aggregate": "AVG",
        "column": {"column_name": "rating", "type": "INTEGER"},
        "label": "avg_rating",
    }
    rendered = _render(table.adhoc_metric_to_sqla(metric, {"rating": table.columns[0]}))
    assert "avg(cast(rating as numeric(38, 6)))" in rendered


def test_adhoc_avg_metric_dataset_type_wins_over_metric_type() -> None:
    """A typed dataset column stays authoritative over the metric's type."""
    from superset.connectors.sqla.models import SqlaTable, TableColumn
    from superset.models.core import Database
    from superset.superset_typing import AdhocMetric

    table = SqlaTable(
        table_name="reviews",
        database=Database(
            id=1,
            database_name="ms",
            sqlalchemy_uri="mssql+pymssql://user:pass@host/db",
        ),
        columns=[TableColumn(column_name="rating", type="DECIMAL(38,10)")],
    )
    metric: AdhocMetric = {
        "expressionType": "SIMPLE",
        "aggregate": "AVG",
        "column": {"column_name": "rating", "type": "INTEGER"},
        "label": "avg_rating",
    }
    rendered = _render(table.adhoc_metric_to_sqla(metric, {"rating": table.columns[0]}))
    assert "avg(rating)" in rendered
    assert "cast" not in rendered


@pytest.mark.parametrize(
    "column_type,metric_type,expect_cast",
    [
        # SQL Lab: the query's own column type drives the cast even when
        # the request's metric column carries no type.
        ("INTEGER", None, True),
        # A known non-integer column type wins over the metric's type.
        ("DECIMAL(38,10)", "INTEGER", False),
        # A blank column type falls back to the metric's type.
        ("   ", "INTEGER", True),
    ],
)
def test_adhoc_avg_metric_sql_lab_uses_query_column_type(
    column_type, metric_type, expect_cast
) -> None:
    from superset.connectors.sqla.models import TableColumn
    from superset.models.core import Database
    from superset.models.sql_lab import Query
    from superset.superset_typing import AdhocMetric

    query = Query(
        database=Database(
            id=1,
            database_name="ms",
            sqlalchemy_uri="mssql+pymssql://user:pass@host/db",
        ),
        sql="SELECT rating FROM reviews",
    )
    metric: AdhocMetric = {
        "expressionType": "SIMPLE",
        "aggregate": "AVG",
        "column": {"column_name": "rating", "type": metric_type},
        "label": "avg_rating",
    }
    column = TableColumn(column_name="rating", type=column_type)
    rendered = _render(query.adhoc_metric_to_sqla(metric, {"rating": column}))
    assert ("cast(rating as numeric(38, 6))" in rendered) is expect_cast
