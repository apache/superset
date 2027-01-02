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
from typing import Optional
from unittest import mock

import pytest
import sqlalchemy as sa
from pytest_mock import MockerFixture
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine.url import make_url

from superset.db_engine_specs.redshift import RedshiftEngineSpec
from tests.unit_tests.db_engine_specs.utils import assert_convert_dttm
from tests.unit_tests.fixtures.common import dttm  # noqa: F401


@pytest.mark.parametrize(
    "target_type,expected_result",
    [
        ("Date", "TO_DATE('2019-01-02', 'YYYY-MM-DD')"),
        (
            "DateTime",
            "TO_TIMESTAMP('2019-01-02 03:04:05.678900', 'YYYY-MM-DD HH24:MI:SS.US')",
        ),
        (
            "TimeStamp",
            "TO_TIMESTAMP('2019-01-02 03:04:05.678900', 'YYYY-MM-DD HH24:MI:SS.US')",
        ),
        ("UnknownType", None),
    ],
)
def test_convert_dttm(
    target_type: str,
    expected_result: Optional[str],
    dttm: datetime,  # noqa: F811
) -> None:
    from superset.db_engine_specs.redshift import (
        RedshiftEngineSpec as spec,  # noqa: N813
    )

    assert_convert_dttm(spec, target_type, expected_result, dttm)


@pytest.mark.parametrize(
    "table_name,schema_name,expected_table,expected_schema",
    [
        ("BPO_mytest_2", "MySchema", "bpo_mytest_2", "myschema"),
        ("MY_TABLE", None, "my_table", None),
        ("already_lower", "lower_schema", "already_lower", "lower_schema"),
    ],
)
def test_normalize_table_name_for_upload(
    table_name: str,
    schema_name: Optional[str],
    expected_table: str,
    expected_schema: Optional[str],
) -> None:
    """
    Test that table and schema names are normalized to lowercase for Redshift.

    Redshift folds unquoted identifiers to lowercase, so we need to normalize
    table names to ensure consistent behavior when checking table existence
    and performing replace operations.
    """
    normalized_table, normalized_schema = (
        RedshiftEngineSpec.normalize_table_name_for_upload(table_name, schema_name)
    )

    assert normalized_table == expected_table
    assert normalized_schema == expected_schema


def test_extended_aggregation_func_inherited_from_postgres() -> None:
    """
    Redshift is a Postgres fork and inherits STDDEV_SAMP/VAR_SAMP from
    `PostgresBaseEngineSpec` -- its documented SQL function reference matches
    Postgres for these functions, though this has not been separately
    verified against a live Redshift instance (see the SIP doc for caveats).

    MEDIAN is overridden rather than inherited (see
    `RedshiftEngineSpec._extended_aggregations`): unlike Postgres, Redshift
    documents a native `MEDIAN(x)` function, so Redshift emits that directly
    instead of Postgres's `percentile_cont(0.5) WITHIN GROUP (ORDER BY col)`
    spelling -- which also sidesteps Redshift's documented restriction
    against more than one sort-based aggregate with a different ORDER BY in
    the same query, e.g. `MEDIAN(sales)` alongside `MEDIAN(margin)`.
    """
    from sqlalchemy import column

    col = column("sales")

    median_func = RedshiftEngineSpec.get_extended_aggregation_func("MEDIAN")
    assert median_func is not None
    assert (
        str(median_func(col).compile(compile_kwargs={"literal_binds": True}))
        == "median(sales)"
    )

    for aggregate in ("STDDEV_SAMP", "VAR_SAMP"):
        assert RedshiftEngineSpec.get_extended_aggregation_func(aggregate) is not None


def test_normalize_custom_sql_metric_date_trunc_unit() -> None:
    expression: str = "DATE_TRUNC('QUARTER', created_at)"

    assert RedshiftEngineSpec.normalize_custom_sql_metric(expression) == (
        "DATE_TRUNC('quarter', created_at)"
    )


def test_date_trunc_metric_matches_quarter_grouping_in_complete_query() -> None:
    metric: sa.ColumnElement = sa.literal_column(
        RedshiftEngineSpec.normalize_custom_sql_metric(
            "CASE WHEN DATE_TRUNC('QUARTER', created_at) = '2024-01-01' "
            "THEN COUNT(*) END"
        )
    ).label("quarter_metric")
    quarter: sa.ColumnElement = RedshiftEngineSpec.get_timestamp_expr(
        col=sa.column("created_at"),
        pdf=None,
        time_grain="P3M",
    )
    query: sa.Select = (
        sa.select(quarter, metric).select_from(sa.table("orders")).group_by(quarter)
    )

    sql: str = str(query.compile(dialect=postgresql.dialect()))

    assert "DATE_TRUNC('QUARTER'" not in sql
    assert sql.count("DATE_TRUNC('quarter'") >= 2


def test_catalog_support() -> None:
    """
    Redshift supports catalogs (databases), without qualifying table names.

    Migration ``e6d0a676a087`` relies on ``supports_catalog``: without it the
    migration is a no-op.
    """
    assert RedshiftEngineSpec.supports_catalog
    assert RedshiftEngineSpec.supports_dynamic_catalog
    assert not RedshiftEngineSpec.supports_cross_catalog_queries


def test_adjust_engine_params() -> None:
    """
    Test `adjust_engine_params`.

    The method can be used to adjust the catalog (database) dynamically.
    """
    adjusted = RedshiftEngineSpec.adjust_engine_params(
        make_url("redshift+psycopg2://user:password@host:5439/dev"),
        {},
        catalog="prod",
    )
    assert adjusted == (
        make_url("redshift+psycopg2://user:password@host:5439/prod"),
        {},
    )

    # IAM connections carry the database in connect_args too
    adjusted = RedshiftEngineSpec.adjust_engine_params(
        make_url("redshift+redshift_connector://host:5439/dev"),
        {"iam": True, "database": "dev"},
        catalog="prod",
    )
    assert adjusted == (
        make_url("redshift+redshift_connector://host:5439/prod"),
        {"iam": True, "database": "prod"},
    )

    # without a catalog nothing changes
    adjusted = RedshiftEngineSpec.adjust_engine_params(
        make_url("redshift+psycopg2://user:password@host:5439/dev"),
        {"database": "dev"},
    )
    assert adjusted == (
        make_url("redshift+psycopg2://user:password@host:5439/dev"),
        {"database": "dev"},
    )


def test_get_default_catalog() -> None:
    """
    Test `get_default_catalog`.
    """
    from superset.models.core import Database

    database = Database(
        database_name="redshift",
        sqlalchemy_uri="redshift+psycopg2://user:password@host:5439/dev",
    )
    assert RedshiftEngineSpec.get_default_catalog(database) == "dev"

    # IAM connections pass the database in connect_args instead of the URL
    database = Database(
        database_name="redshift",
        sqlalchemy_uri="redshift+redshift_connector://",
        extra='{"engine_params": {"connect_args": {"iam": true, "database": "dev"}}}',
    )
    assert RedshiftEngineSpec.get_default_catalog(database) == "dev"

    database = Database(
        database_name="redshift",
        sqlalchemy_uri="redshift+redshift_connector://",
    )
    assert RedshiftEngineSpec.get_default_catalog(database) is None


def test_get_catalog_names(mocker: MockerFixture) -> None:
    """
    Test `get_catalog_names`.

    Catalogs are read from SVV_REDSHIFT_DATABASES, which also lists databases
    created from datashares.
    """
    from superset.models.core import Database

    database = Database(
        database_name="redshift",
        sqlalchemy_uri="redshift+psycopg2://user:password@host:5439/dev",
    )
    inspector = mocker.MagicMock()
    execute = inspector.engine.connect().__enter__().execute
    execute.return_value = [("dev",), ("prod",), ("shared_db",)]

    assert RedshiftEngineSpec.get_catalog_names(database, inspector) == {
        "dev",
        "prod",
        "shared_db",
    }
    assert "svv_redshift_databases" in str(execute.call_args.args[0])


def test_iam_catalog_is_fixed() -> None:
    database = mock.Mock(
        encrypted_extra='{"aws_iam": {"enabled": true, "db_name": "dev"}}'
    )
    uri = make_url("redshift+psycopg2://host:5439/dev")
    inspector = mock.Mock()
    spec = RedshiftEngineSpec
    assert spec.get_default_catalog(database) == "dev"
    assert spec.get_catalog_names(database, inspector) == {"dev"}
    inspector.engine.connect.assert_not_called()
    assert spec.get_catalog_for_connection(database, uri, None) == "dev"
    assert spec.get_catalog_for_connection(database, uri, "dev") == "dev"
    with pytest.raises(ValueError, match="database-specific"):
        spec.get_catalog_for_connection(database, uri, "prod")

    database.encrypted_extra = '{"aws_iam": {"enabled": false, "db_name": "dev"}}'
    assert spec.get_catalog_for_connection(database, uri, "prod") == "prod"


# Top row of the EXPLAIN example in
# https://docs.aws.amazon.com/redshift/latest/dg/r_EXPLAIN.html
REDSHIFT_EXPLAIN_TOP_ROW = (
    "XN Hash Join DS_DIST_OUTER  (cost=2.52..58653620.93 rows=8712 width=43)"
)


def test_estimate_statement_cost() -> None:
    cursor = mock.MagicMock()
    cursor.fetchone.return_value = (REDSHIFT_EXPLAIN_TOP_ROW,)

    result = RedshiftEngineSpec.estimate_statement_cost(
        mock.MagicMock(), "SELECT * FROM event JOIN venue USING (venueid)", cursor
    )

    cursor.execute.assert_called_once_with(
        "EXPLAIN SELECT * FROM event JOIN venue USING (venueid)"
    )
    assert result == {
        "startup_cost_units": 2.52,
        "cost_units": 58653620.93,
        "rows_output": 8712,
    }


@pytest.mark.parametrize("row", [None, ("QUERY PLAN",)])
def test_estimate_statement_cost_unparseable(row: Optional[tuple[str]]) -> None:
    cursor = mock.MagicMock()
    cursor.fetchone.return_value = row

    assert RedshiftEngineSpec.estimate_statement_cost(
        mock.MagicMock(), "SELECT 1", cursor
    ) == {"startup_cost_units": None, "cost_units": None, "rows_output": None}


def test_query_cost_formatter() -> None:
    assert RedshiftEngineSpec.query_cost_formatter(
        [
            {
                "startup_cost_units": 2.52,
                "cost_units": 58653620.93,
                "rows_output": 8712,
            },
            {"startup_cost_units": None, "cost_units": None, "rows_output": None},
        ]
    ) == [
        {
            "Start-up cost": "2.52",
            "Total cost": "58,653,620.93",
            "Estimated output rows": "8,712",
        },
        {
            "Start-up cost": "",
            "Total cost": "",
            "Estimated output rows": "",
        },
    ]


def test_get_allow_cost_estimate() -> None:
    assert RedshiftEngineSpec.get_allow_cost_estimate({}) is True


def test_epoch_ms_to_dttm_keeps_milliseconds() -> None:
    """
    DB Eng Specs (redshift): ``bigint / 1000`` is INT8 / INT8, which Redshift
    returns as INT8, so the inherited template dropped the milliseconds.
    Dividing by a decimal literal keeps them.
    """
    assert RedshiftEngineSpec.epoch_ms_to_dttm() == (
        "(timestamp 'epoch' + ({col}) / 1000.0 * interval '1 second')"
    )
    assert "/1000)" not in RedshiftEngineSpec.epoch_ms_to_dttm()


def test_epoch_us_to_dttm_keeps_microseconds() -> None:
    """
    DB Eng Specs (redshift): the inherited microsecond template divided by
    1000 twice in integer arithmetic and kept whole seconds only.
    """
    assert RedshiftEngineSpec.epoch_us_to_dttm() == (
        "(timestamp 'epoch' + floor(({col}) / 1000000.0) * interval '1 second'"
        " + (({col}) - floor(({col}) / 1000000.0) * 1000000) / 1000000.0"
        " * interval '1 second')"
    )
    assert "/1000)" not in RedshiftEngineSpec.epoch_us_to_dttm()


def test_epoch_to_dttm_unchanged() -> None:
    """DB Eng Specs (redshift): epoch seconds keep the Postgres template."""
    assert RedshiftEngineSpec.epoch_to_dttm() == (
        "(timestamp 'epoch' + ({col}) * interval '1 second')"
    )


@pytest.mark.parametrize(
    "pdf,expected",
    [
        (
            "epoch_ms",
            "DATE_TRUNC('second', "
            "(timestamp 'epoch' + (ts) / 1000.0 * interval '1 second'))",
        ),
        (
            "epoch_us",
            "DATE_TRUNC('second', "
            "(timestamp 'epoch' + floor((ts) / 1000000.0) * interval '1 second'"
            " + ((ts) - floor((ts) / 1000000.0) * 1000000) / 1000000.0"
            " * interval '1 second'))",
        ),
    ],
)
def test_get_timestamp_expr_epoch_subsecond(pdf: str, expected: str) -> None:
    """DB Eng Specs (redshift): epoch_ms/epoch_us columns feed the time grain."""
    col = sa.column("ts", type_=sa.BigInteger())
    expr = RedshiftEngineSpec.get_timestamp_expr(col, pdf, "PT1S")
    assert str(expr.compile(dialect=postgresql.dialect())) == expected
