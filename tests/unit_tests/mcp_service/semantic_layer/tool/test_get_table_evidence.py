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

"""get_table reports row truncation and engine filter status.

Every test goes through the MCP client and the real tool. The fake engine
honors the row limit the tool asks for, as the query engine does.
"""

from __future__ import annotations

import importlib
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Any
from unittest.mock import MagicMock, Mock, patch, PropertyMock

import pyarrow as pa
import pytest
from fastmcp import Client
from flask import current_app
from superset_core.semantic_layers.types import Dimension, Metric

from superset.mcp_service.app import mcp
from superset.utils import json
from tests.unit_tests.mcp_service.chart.query_result_fixtures import (
    chart_data_command_result,
)

get_table_module = importlib.import_module(
    "superset.mcp_service.semantic_layer.tool.get_table"
)

TABLE_ROWS = 10


@pytest.fixture(autouse=True)
def _mock_auth() -> Generator[None, None, None]:
    with (
        patch("superset.mcp_service.auth.get_user_from_request") as get_user,
        patch.object(
            get_table_module, "user_can_view_data_model_metadata", return_value=True
        ),
    ):
        get_user.return_value = Mock(id=1, username="admin")
        yield


def _column(name: str, is_dttm: bool = False) -> MagicMock:
    column = MagicMock()
    column.column_name = name
    column.is_dttm = is_dttm
    return column


def _dataset() -> MagicMock:
    dataset = MagicMock()
    dataset.id = 42
    dataset.table_name = "orders"
    dataset.main_dttm_col = "created_at"
    metric = MagicMock()
    metric.metric_name = "revenue"
    metric.expression = "SUM(amount)"
    metric.verbose_name = None
    metric.d3format = None
    dataset.metrics = [metric]
    dataset.columns = [_column("region"), _column("created_at", is_dttm=True)]
    return dataset


@contextmanager
def _engine(
    *,
    applied: tuple[str, ...] = (),
    rejected: tuple[tuple[str, str], ...] = (),
    template: tuple[str, ...] = (),
    bounds: tuple[datetime | None, datetime | None] = (None, None),
) -> Iterator[list[dict[str, Any]]]:
    """Run get_table against a fake engine that returns up to row_limit rows."""
    executed: list[dict[str, Any]] = []

    def execute(
        datasource_id: int, datasource_type: str, query: dict[str, Any], **_: Any
    ) -> dict[str, Any]:
        executed.append(query)
        rows = [
            {"region": f"r{n}", "revenue": n}
            for n in range(min(query["row_limit"], TABLE_ROWS))
        ]
        result = chart_data_command_result(rows, columns=["region", "revenue"])
        payload = result["queries"][0]
        payload["from_dttm"], payload["to_dttm"] = bounds
        payload["applied_filters"] = [{"column": column} for column in applied]
        payload["rejected_filters"] = [
            {"column": column, "reason": reason} for column, reason in rejected
        ]
        payload["applied_template_filters"] = list(template)
        return result

    with (
        patch("superset.daos.dataset.DatasetDAO.find_by_id", return_value=_dataset()),
        patch.object(get_table_module, "execute_tabular_query", side_effect=execute),
    ):
        yield executed


async def _call(request: dict[str, Any]) -> dict[str, Any]:
    async with Client(mcp) as client:
        result = await client.call_tool(
            "get_table",
            {
                "request": {
                    "dataset_id": 42,
                    "metrics": ["revenue"],
                    "dimensions": ["region"],
                    **request,
                }
            },
        )
    return json.loads(result.content[0].text)


@pytest.mark.asyncio
async def test_more_rows_than_limit_is_truncated() -> None:
    with _engine() as executed:
        data = await _call({"row_limit": 4})

    assert executed[0]["row_limit"] == 5
    assert data["truncated"] is True
    assert data["row_limit"] == 4
    assert data["row_count"] == len(data["data"]) == 4
    assert data["total_rows"] is None
    assert any("More rows matched" in warning for warning in data["warnings"])


@pytest.mark.asyncio
@pytest.mark.parametrize("row_limit", [TABLE_ROWS, TABLE_ROWS + 1])
async def test_all_matching_rows_is_complete(row_limit: int) -> None:
    """A result exactly at the limit is complete when no probe row came back."""
    with _engine() as executed:
        data = await _call({"row_limit": row_limit})

    assert executed[0]["row_limit"] == row_limit + 1
    assert data["truncated"] is False
    assert data["row_count"] == data["total_rows"] == TABLE_ROWS


@pytest.mark.asyncio
async def test_server_row_cap_without_room_to_probe_is_unknown() -> None:
    with (
        patch.dict(current_app.config, {"SQL_MAX_ROW": 5}),
        _engine() as executed,
    ):
        data = await _call({"row_limit": 8})

    assert executed[0]["row_limit"] == 5
    assert data["truncated"] is None
    assert data["row_limit"] == 5
    assert data["total_rows"] is None
    assert any("may be incomplete" in warning for warning in data["warnings"])


@pytest.mark.asyncio
async def test_filter_status_comes_from_the_engine_report() -> None:
    """A known column the engine still drops is rejected, not applied."""
    request = {
        "filters": [
            {"col": "region", "op": "==", "val": "r1"},
            {"col": "created_at", "op": ">=", "val": "2024-01-01"},
        ],
        "time_range": "2024-01-01 : 2024-02-01",
    }
    with _engine(
        applied=("created_at",),
        rejected=(("region", "not_in_datasource"),),
        bounds=(datetime(2024, 1, 1), datetime(2024, 2, 1)),
    ):
        data = await _call(request)

    assert data["filter_status"] == [
        {
            "col": "region",
            "op": "==",
            "status": "rejected",
            "reason": "not_in_datasource",
        },
        {"col": "created_at", "op": ">=", "status": "applied", "reason": None},
        {
            "col": "created_at",
            "op": "TEMPORAL_RANGE",
            "status": "applied",
            "reason": None,
        },
    ]
    assert any("region" in warning for warning in data["warnings"])


@pytest.mark.asyncio
async def test_template_consumed_and_unreported_filters_are_unresolved() -> None:
    request = {
        "filters": [
            {"col": "region", "op": "==", "val": "r1"},
            {"col": "created_at", "op": ">=", "val": "2024-01-01"},
        ],
    }
    with _engine(template=("region",)):
        data = await _call(request)

    assert [(s["col"], s["status"]) for s in data["filter_status"]] == [
        ("region", "unresolved"),
        ("created_at", "unresolved"),
    ]
    assert len(data["data"]) == TABLE_ROWS


@pytest.mark.asyncio
async def test_strict_filters_blocks_rows_for_unapplied_filters() -> None:
    request = {
        "filters": [{"col": "region", "op": "==", "val": "r1"}],
        "strict_filters": True,
    }
    with _engine(rejected=(("region", "not_in_datasource"),)):
        data = await _call(request)

    assert data["error_type"] == "FilterNotApplied"
    assert "data" not in data
    assert "region" in data["error"]


@pytest.mark.asyncio
async def test_strict_filters_returns_rows_when_every_filter_applied() -> None:
    request = {
        "filters": [{"col": "region", "op": "==", "val": "r1"}],
        "strict_filters": True,
    }
    with _engine(applied=("region",)):
        data = await _call(request)

    assert data["success"] is True
    assert data["filter_status"][0]["status"] == "applied"


@pytest.mark.asyncio
async def test_time_range_without_engine_bounds_is_unresolved() -> None:
    with _engine():
        data = await _call({"time_range": "Last week"})

    assert data["filter_status"] == [
        {
            "col": "created_at",
            "op": "TEMPORAL_RANGE",
            "status": "unresolved",
            "reason": "the engine reported no time bounds for this range",
        }
    ]


@pytest.mark.asyncio
async def test_response_carries_metric_definitions_and_effective_filters() -> None:
    request = {
        "filters": [{"col": "region", "op": "==", "val": "r1"}],
        "time_range": "2024-01-01 : 2024-02-01",
    }
    with _engine(
        applied=("region",),
        bounds=(datetime(2024, 1, 1), datetime(2024, 2, 1)),
    ):
        data = await _call(request)

    assert data["metric_definitions"] == [
        {
            "name": "revenue",
            "expression": "SUM(amount)",
            "verbose_name": None,
            "d3format": None,
        }
    ]
    assert [
        (item["col"], item["op"], item["val"]) for item in data["applied_filters"]
    ] == [
        ("region", "==", "r1"),
        ("created_at", "TEMPORAL_RANGE", "2024-01-01 : 2024-02-01"),
    ]
    assert data["from_dttm"] == "2024-01-01T00:00:00"
    assert data["to_dttm"] == "2024-02-01T00:00:00"


VIEW_METRIC_DEFINITION = "measure(orders.amount, agg: sum)"


class _ProviderView:
    """A provider view whose metric definition is not SQL."""

    features: frozenset[Any] = frozenset()
    selection_identity_version: str | None = None
    preferred_temporal_dimension: str | None = None

    def __init__(self) -> None:
        """Expose a dimension and a provider-native metric expression."""
        self.dimension = Dimension(
            id="customers.region", name="region", type=pa.utf8(), definition="region"
        )
        self.metric = Metric(
            id="orders.revenue",
            name="revenue",
            type=pa.float64(),
            definition=VIEW_METRIC_DEFINITION,
        )

    def validate_selection_version(self, version: object) -> None:
        """Accept the unversioned fixture selection."""
        return None

    def uid(self) -> str:
        """Return the stable fixture identity."""
        return "provider_view"

    def get_dimensions(self) -> set[Dimension]:
        """Return the selectable dimensions."""
        return {self.dimension}

    def get_metrics(self) -> set[Metric]:
        """Return the selectable metrics."""
        return {self.metric}

    def get_compatible_dimensions(
        self, metrics: set[Metric], dimensions: set[Any]
    ) -> set[Dimension]:
        """Allow the fixture dimension with its metric."""
        return {self.dimension}

    def get_compatibility_evidence(self) -> None:
        """Leave compatibility evidence unspecified."""
        return None


@contextmanager
def _view_engine() -> Iterator[list[int | None]]:
    """Run get_table on an external view; the mapper turns the limit into a query."""
    from superset.semantic_layers import mapper
    from superset.semantic_layers.models import SemanticView

    view = SemanticView(id=5, name="orders_view", configuration="{}")
    provider_limits: list[int | None] = []

    def execute(
        datasource_id: int, datasource_type: str, query: dict[str, Any], **_: Any
    ) -> dict[str, Any]:
        """Map the tool query and return rows up to the provider limit."""
        assert (datasource_id, datasource_type) == (5, "semantic_view")
        query_object = mapper.ValidatedQueryObject(
            datasource=view,
            metrics=query["metrics"],
            columns=query["columns"],
            row_limit=query["row_limit"],
        )
        (semantic_query,) = mapper.map_query_object(query_object)
        provider_limits.append(semantic_query.limit)
        rows = [
            {"region": f"r{n}", "revenue": n}
            for n in range(min(semantic_query.limit or TABLE_ROWS, TABLE_ROWS))
        ]
        return chart_data_command_result(rows, columns=["region", "revenue"])

    with (
        patch.object(get_table_module, "is_semantic_layers_enabled", return_value=True),
        patch.object(
            SemanticView,
            "implementation",
            new_callable=PropertyMock,
            return_value=_ProviderView(),
        ),
        patch.object(SemanticView, "raise_for_access", return_value=None),
        patch(
            "superset.daos.semantic_layer.SemanticViewDAO.find_by_id", return_value=view
        ),
        patch.object(get_table_module, "execute_tabular_query", side_effect=execute),
    ):
        yield provider_limits


@pytest.mark.asyncio
@pytest.mark.parametrize("row_limit", [4, TABLE_ROWS, TABLE_ROWS + 1])
async def test_external_view_probes_through_the_mapper(row_limit: int) -> None:
    """A view query asks the provider for one probe row and reports its metric."""
    with _view_engine() as provider_limits:
        async with Client(mcp) as client:
            result = await client.call_tool(
                "get_table",
                {
                    "request": {
                        "view_id": 5,
                        "metrics": ["revenue"],
                        "dimensions": ["region"],
                        "row_limit": row_limit,
                    }
                },
            )
        data = json.loads(result.content[0].text)

    assert provider_limits == [row_limit + 1]
    assert data["source"] == "external"
    assert data["row_count"] == len(data["data"]) == min(row_limit, TABLE_ROWS)
    assert data["truncated"] is (row_limit < TABLE_ROWS)
    assert data["total_rows"] == (None if row_limit < TABLE_ROWS else TABLE_ROWS)
    assert data["metric_definitions"] == [
        {
            "name": "revenue",
            "expression": VIEW_METRIC_DEFINITION,
            "verbose_name": None,
            "d3format": None,
        }
    ]
