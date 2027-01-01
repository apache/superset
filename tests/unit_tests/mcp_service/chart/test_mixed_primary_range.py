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

"""Comparator-only primary range updates must affect built Query A, never B."""

from copy import deepcopy
from typing import Any
from unittest.mock import Mock, patch

import pytest
from pydantic import ValidationError

from superset.commands.chart.query_context_builder import build_query_context_config
from superset.common.query_context_factory import QueryContextFactory
from superset.connectors.sqla.models import SqlaTable, TableColumn
from superset.mcp_service.chart.schemas import UpdateChartRequest
from superset.mcp_service.chart.tool.update_chart import _build_preview_form_data
from superset.models.core import Database
from superset.utils import json
from tests.unit_tests.mcp_service.chart.test_mixed_copy_merge import (
    mixed_yoy_percentage_config,
    mixed_yoy_percentage_form_data,
)


def candidate(source: dict[str, Any], **changes: Any) -> dict[str, Any]:
    """Run the ordinary same-viz update builder with an explicit full config."""
    config = mixed_yoy_percentage_config(**changes)
    chart = Mock(
        id=42,
        datasource_id=22,
        datasource_type="table",
        params=json.dumps(source),
        slice_name="Mixed",
    )
    with patch(
        "superset.mcp_service.chart.chart_utils.is_column_truly_temporal",
        return_value=True,
    ):
        result = _build_preview_form_data(
            UpdateChartRequest(identifier=42, config=config), chart, config
        )
    assert isinstance(result, dict)
    return result


@pytest.mark.parametrize("time_range", ["2024-01-01 : 2024-04-01", None, "No filter"])
@pytest.mark.parametrize("categorical", [False, True])
@pytest.mark.parametrize("native_axis", [False, True])
def test_primary_range_changes_only_built_query_a(
    app_context: None, time_range: str | None, categorical: bool, native_axis: bool
) -> None:
    """Inspect post-QueryContextFactory queries, not just the stored comparator."""
    source = mixed_yoy_percentage_form_data()
    if categorical:
        source["x_axis"] = "category"
    axis_name = source["x_axis"]
    if native_axis:
        source["x_axis"] = {
            "expressionType": "SQL",
            "columnType": "BASE_AXIS",
            "sqlExpression": axis_name,
            "label": axis_name,
            "isColumnReference": True,
            "timeGrain": "P1M",
        }
    extra = {
        **source["adhoc_filters"][0],
        "subject": "created_at",
        "comparator": "2020-01-01 : 2026-01-01",
    }
    if not categorical:
        source["adhoc_filters"].append(extra)
    before = deepcopy(source)
    changes = {
        "x": {"name": axis_name},
        "time_range": time_range,
        "time_grain": "P1D",
    }
    result = candidate(source, **changes)
    assert "time_range" not in result
    assert "time_range_b" not in result
    assert "granularity_sqla" not in result
    assert result["adhoc_filters_b"] == source["adhoc_filters_b"]
    if not categorical:
        assert extra in result["adhoc_filters"]
    dataset = SqlaTable(
        id=22,
        table_name="events",
        database=Database(database_name="test", sqlalchemy_uri="sqlite://"),
        columns=[
            TableColumn(column_name=name, type="TIMESTAMP", is_dttm=True)
            for name in ("order_date", "created_at")
        ],
    )
    payload = build_query_context_config(result, "mixed_timeseries", 22)
    assert payload is not None
    with patch(
        "superset.daos.datasource.DatasourceDAO.get_datasource", return_value=dataset
    ):
        built = QueryContextFactory().create(**payload)
    primary, secondary = built.queries
    assert {
        "col": "order_date",
        "op": "TEMPORAL_RANGE",
        "val": time_range or "No filter",
    } in primary.filter
    assert {
        "col": "order_date",
        "op": "TEMPORAL_RANGE",
        "val": source["adhoc_filters_b"][0]["comparator"],
    } in secondary.filter
    if not categorical:
        assert {
            "col": "created_at",
            "op": "TEMPORAL_RANGE",
            "val": extra["comparator"],
        } in primary.filter
    assert source == before


@pytest.mark.parametrize(
    "conflict",
    ["top", "since", "binding", "dashboard", "inherited_b", "missing", "ambiguous"],
)
def test_ineffective_primary_range_is_refused(conflict: str) -> None:
    """Do not report a changed JSON value as success when effective queries differ."""
    source = mixed_yoy_percentage_form_data()
    if conflict == "top":
        source["time_range"] = "2020-01-01 : 2021-01-01"
    elif conflict == "since":
        source["since"] = "2020-01-01"
    elif conflict == "binding":
        source["granularity_sqla"] = "order_date"
    elif conflict == "dashboard":
        source["extra_form_data"] = {"time_range": "Last year"}
    elif conflict == "inherited_b":
        for key in (
            "adhoc_filters_b",
            "filters_b",
            "extra_filters_b",
            "where_b",
            "having_b",
        ):
            source.pop(key, None)
    elif conflict == "missing":
        source["adhoc_filters"] = []
    else:
        source["adhoc_filters"].append(deepcopy(source["adhoc_filters"][0]))
    with pytest.raises(ValueError, match="A-only|exactly one|at most one"):
        candidate(source, time_range="2024-01-01 : 2024-04-01")


def test_primary_range_omission_and_invalid_input() -> None:
    """Omission retains both windows; malformed ranges use the shared validator."""
    source = mixed_yoy_percentage_form_data()
    assert candidate(source)["adhoc_filters"] == source["adhoc_filters"]
    with pytest.raises(ValidationError):
        mixed_yoy_percentage_config(time_range="not a date range")


@pytest.mark.parametrize("clear", [False, True])
def test_primary_range_executes_a_and_b_comparisons(
    app_context: None, clear: bool
) -> None:
    """The comparator edit executes A's requested bounds without moving B's window."""
    import sqlite3
    from datetime import timedelta
    from types import SimpleNamespace

    import pandas as pd

    from superset.connectors.sqla.models import SqlMetric
    from superset.exceptions import QueryObjectValidationError
    from superset.models.helpers import QueryResult
    from superset.superset_typing import QueryObjectDict

    source = mixed_yoy_percentage_form_data()
    for suffix in ("", "_b"):
        source[f"adhoc_filters{suffix}"][0]["comparator"] = "2024-01-01 : 2025-01-01"
    result = candidate(
        source,
        time_range=None if clear else "2024-01-01 : 2024-04-01",
        time_grain="P1M",
    )
    dataset = SqlaTable(
        id=22,
        table_name="events",
        main_dttm_col="order_date",
        database=Database(database_name="test", sqlalchemy_uri="sqlite://"),
        columns=[
            TableColumn(column_name="order_date", type="TIMESTAMP", is_dttm=True),
            TableColumn(column_name="sales", type="FLOAT"),
        ],
        metrics=[
            SqlMetric(metric_name=name, expression="SUM(sales)")
            for name in ("new_primary", "new_secondary", "ranking")
        ],
    )
    payload = build_query_context_config(result, "mixed_timeseries", 22)
    assert payload is not None
    with patch(
        "superset.daos.datasource.DatasourceDAO.get_datasource", return_value=dataset
    ):
        built = QueryContextFactory().create(**payload)
    with sqlite3.connect(":memory:") as connection:
        connection.execute("CREATE TABLE events (order_date TEXT, sales FLOAT)")
        connection.executemany(
            "INSERT INTO events VALUES (?, ?)",
            [
                (f"{year}-{month:02d}-01 00:00:00", 10 if year == 2023 else 20)
                for year in (2023, 2024)
                for month in range(1, 13)
            ],
        )

        def execute(request: QueryObjectDict) -> QueryResult:
            """Execute generated SQL against deterministic rows."""
            sql = dataset.get_query_str(request)
            return QueryResult(
                duration=timedelta(),
                df=pd.read_sql_query(sql, connection),
                query=sql,
                sql_shifted_temporal_labels=set(),
            )

        for index, query in enumerate(built.queries):
            frame = dataset.normalize_df(execute(query.to_dict()).df, query)
            with (
                patch(
                    "superset.common.utils.query_cache_manager.QueryCacheManager.get",
                    return_value=SimpleNamespace(is_loaded=False),
                ),
                patch.object(dataset, "query", side_effect=execute),
            ):
                if clear and index == 0:
                    with pytest.raises(
                        QueryObjectValidationError, match="enclosed time range"
                    ):
                        dataset.processing_time_offsets(frame, query)
                    continue
                compared = dataset.processing_time_offsets(frame, query)["df"]
            output = query.exec_post_processing(compared)
            assert len(output) == (3 if index == 0 else 12)
            if index == 1:
                assert output["1 year ago"].tolist() == [1.0] * 12


@pytest.mark.parametrize("override", ["__time_range", "__time_col"])
def test_legacy_time_override_is_refused_after_effective_normalization(
    app_context: None,
    override: str,
) -> None:
    """The MCP QueryContext consumes legacy overrides that defeat A-only edits."""
    from superset.mcp_service.chart.chart_helpers import (
        build_query_context_from_form_data,
    )

    source = mixed_yoy_percentage_form_data()
    source["adhoc_filters"][0]["comparator"] = "2024-01-01 : 2024-04-01"
    source["extra_filters"] = [
        {
            "col": override,
            "op": "==",
            "val": "2024-01-01 : 2025-01-01"
            if override == "__time_range"
            else "order_date",
        }
    ]
    before = deepcopy(source)
    dataset = SqlaTable(
        id=22,
        table_name="events",
        database=Database(database_name="test", sqlalchemy_uri="sqlite://"),
        columns=[TableColumn(column_name="order_date", type="TIMESTAMP", is_dttm=True)],
    )
    with patch(
        "superset.daos.datasource.DatasourceDAO.get_datasource", return_value=dataset
    ):
        context = build_query_context_from_form_data(deepcopy(source))
    primary, secondary = context.queries
    if override == "__time_range":
        assert str(primary.from_dttm).startswith("2024-01-01")
        assert str(primary.to_dttm).startswith("2025-01-01")
    else:
        assert primary.granularity == "order_date"
        assert not any(f["col"] == "order_date" for f in primary.filter)
    assert secondary is not primary
    with pytest.raises(ValueError, match="A-only"):
        candidate(source, time_range="2024-01-01 : 2024-04-01")
    assert source == before
