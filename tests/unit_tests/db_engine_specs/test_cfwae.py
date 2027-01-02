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

import re
from datetime import datetime
from unittest.mock import Mock

import pytest
from sqlalchemy import column, create_engine, select

from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn
from superset.constants import PASSWORD_MASK, TimeGrain
from superset.db_engine_specs.cfwae import CloudflareWorkersAnalyticsEngineSpec
from superset.exceptions import QueryObjectValidationError
from superset.models.core import Database
from superset.sql.parse import SQLStatement, Table
from tests.unit_tests.db_engine_specs.utils import assert_convert_dttm


def test_connection_uri_round_trip() -> None:
    """Editing the masked, hostless URI preserves the token and engine selection."""
    database = Database(database_name="wae")
    uri = "cfwae://account-id:test-token@"
    database.set_sqlalchemy_uri(uri)
    masked = database.safe_sqlalchemy_uri()
    assert masked == f"cfwae://account-id:{PASSWORD_MASK}@"
    database.set_sqlalchemy_uri(masked)
    assert database.sqlalchemy_uri_decrypted == uri
    assert database.db_engine_spec is CloudflareWorkersAnalyticsEngineSpec


def test_dataset_count_metric() -> None:
    """New datasets get WAE's native stored-row count."""
    metrics = CloudflareWorkersAnalyticsEngineSpec.get_metrics(
        Mock(), Mock(), Table("events")
    )
    assert metrics == [
        {
            "metric_name": "count",
            "verbose_name": "COUNT()",
            "metric_type": "count",
            "expression": "COUNT()",
        }
    ]


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("COUNT(*)", "COUNT()"),
        ("SUM(double1) / COUNT(*)", "SUM(double1) / COUNT()"),
        ("COUNT(DISTINCT blob1)", "COUNT(DISTINCT blob1)"),
    ],
)
def test_saved_count_metric_compilation(expression: str, expected: str) -> None:
    """Compile saved metric SQL through Superset and the installed WAE dialect."""
    pytest.importorskip("sqlalchemy_cf_analytics_engine")
    database = Database(database_name="wae", sqlalchemy_uri="cfwae://")
    dataset = SqlaTable(table_name="events", database=database)
    metric = SqlMetric(metric_name="result", expression=expression, table=dataset)
    statement = select(metric.get_sqla_col())
    assert (
        database.compile_sqla_query(statement).strip()
        == f"SELECT ({expected}) AS result"
    )


def test_metric_labels_are_valid_wae_aliases() -> None:
    """Chart display names can contain spaces, punctuation, or non-ASCII text."""
    compatible = CloudflareWorkersAnalyticsEngineSpec.make_label_compatible
    assert compatible("requests_per_hour") == "requests_per_hour"
    labels = [
        "Revenue",
        "2xx",
        "requests-per_hour",
        "select",
        "Estimated requests",
        "SUM(double1)",
        "Durée",
    ]
    aliases = [compatible(label) for label in labels]
    assert all(re.fullmatch(r"[a-z_][a-z0-9_]*", alias) for alias in aliases)
    assert all(alias != label for alias, label in zip(aliases, labels, strict=True))
    assert len(set(aliases)) == len(labels)


def test_metric_labels_compile_unquoted() -> None:
    """Use aliases the WAE dialect emits without identifier quotes."""
    pytest.importorskip("sqlalchemy_cf_analytics_engine")
    dialect = create_engine("cfwae://").dialect
    for label in ("requests_per_hour", "Revenue", "2xx", "requests-per_hour", "select"):
        alias = CloudflareWorkersAnalyticsEngineSpec.make_label_compatible(label)
        sql = select(column("double1").label(alias)).compile(dialect=dialect)
        assert str(sql) == f"SELECT double1 AS {alias}"


def test_sql_lab_limit_before_format_json() -> None:
    """SQL Lab discovers the driver's SQLGlot plugin when adding a row limit."""
    pytest.importorskip("sqlalchemy_cf_analytics_engine")
    statement = SQLStatement("SELECT blob1 FROM api_requests FORMAT JSON", "cfwae")
    statement.set_limit_value(2)
    assert statement.format().endswith("LIMIT 2\nFORMAT JSON")


@pytest.mark.parametrize(
    ("grain", "unit"), [(TimeGrain.HOUR, "HOUR"), (TimeGrain.DAY, "DAY")]
)
def test_timestamp_grouping(grain: TimeGrain, unit: str) -> None:
    """Compile each supported Explore time grain."""
    expression = CloudflareWorkersAnalyticsEngineSpec.get_timestamp_expr(
        column("timestamp"), None, grain
    )
    assert str(expression) == f"toStartOfInterval(timestamp, INTERVAL '1' {unit})"


@pytest.mark.parametrize(
    ("column_type", "boundary", "expected"),
    [
        ("DATETIME", "2026-12-02T02:15:00", "toDateTime('2026-12-02 02:15:00')"),
        ("DATETIME", "2026-12-01T21:15:00-05:00", "toDateTime('2026-12-02 02:15:00')"),
        ("VARCHAR", "2026-12-02T02:15:00.5", None),
    ],
)
def test_timestamp_filter(
    column_type: str, boundary: str, expected: str | None
) -> None:
    """Convert native timestamps to UTC and leave other column types to Superset."""
    assert_convert_dttm(
        CloudflareWorkersAnalyticsEngineSpec,
        column_type,
        expected,
        datetime.fromisoformat(boundary),
    )


def test_dataset_time_filter() -> None:
    """Explore compares the raw timestamp against half-open UTC bounds."""
    dataset = SqlaTable(
        table_name="events",
        database=Database(database_name="wae", sqlalchemy_uri="cfwae://"),
    )
    timestamp = TableColumn(column_name="timestamp", type="DATETIME", table=dataset)
    predicate = dataset.get_time_filter(
        timestamp,
        datetime.fromisoformat("2026-12-02T00:00:00+02:00"),
        datetime.fromisoformat("2026-12-03T00:00:00+02:00"),
    )
    assert str(predicate) == (
        "timestamp >= toDateTime('2026-12-01 22:00:00') AND "
        "timestamp < toDateTime('2026-12-02 22:00:00')"
    )


def test_fractional_timestamp_filter() -> None:
    """A boundary between seconds must not silently include a different event."""
    with pytest.raises(QueryObjectValidationError, match="whole seconds"):
        CloudflareWorkersAnalyticsEngineSpec.convert_dttm(
            "DATETIME", datetime(2026, 12, 2, 0, 0, 0, 1)
        )


def test_timestamp_axis_alias() -> None:
    """A time axis named timestamp must leave the raw column visible to WHERE."""
    dataset = SqlaTable(
        table_name="events",
        database=Database(database_name="wae", sqlalchemy_uri="cfwae+httpx://"),
        columns=[TableColumn(column_name="timestamp", type="DATETIME")],
    )
    bucket = dataset.db_engine_spec.get_timestamp_expr(
        column("timestamp"), None, TimeGrain.DAY
    ).label("timestamp")
    dataset.rename_shadowing_aliases(select(bucket))
    assert bucket.name != "timestamp"
