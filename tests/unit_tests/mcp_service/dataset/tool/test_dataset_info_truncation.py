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

"""Oversized get_dataset_info results keep their counts and name a continuation.

The request goes through the MCP client and the real response size guard, so
the assertions cover what a client reads after the guard trims metadata.
"""

from __future__ import annotations

import importlib
from collections.abc import Generator
from typing import Any
from unittest.mock import MagicMock, Mock, patch

import pytest
from fastmcp import Client, FastMCP

from superset.mcp_service.app import mcp
from superset.mcp_service.middleware import ResponseSizeGuardMiddleware
from superset.utils import json

get_dataset_info_module = importlib.import_module(
    "superset.mcp_service.dataset.tool.get_dataset_info"
)

COLUMNS = 300
METRICS = 60


@pytest.fixture(autouse=True)
def _mock_auth() -> Generator[None, None, None]:
    with (
        patch("superset.mcp_service.auth.get_user_from_request") as get_user,
        patch.object(
            get_dataset_info_module,
            "user_can_view_data_model_metadata",
            return_value=True,
        ),
    ):
        get_user.return_value = Mock(id=1, username="admin")
        yield


def _dataset(columns: int, metrics: int) -> MagicMock:
    dataset = MagicMock()
    dataset.id = 7
    dataset.table_name = "wide_table"
    dataset.schema = "main"
    dataset.description = None
    dataset.certified_by = None
    dataset.certification_details = None
    dataset.changed_on = None
    dataset.changed_on_humanized = None
    dataset.created_on = None
    dataset.created_on_humanized = None
    dataset.tags = []
    dataset.editors = []
    dataset.is_virtual = False
    dataset.database_id = 1
    dataset.schema_perm = "[examples].[main]"
    dataset.url = "/explore/?datasource_type=table&datasource_id=7"
    dataset.database = MagicMock()
    dataset.database.database_name = "examples"
    dataset.sql = None
    dataset.main_dttm_col = None
    dataset.currency_code_column = None
    dataset.partition_column = None
    dataset.partition_mapped_column = None
    dataset.offset = 0
    dataset.cache_timeout = 0
    dataset.params = {}
    dataset.template_params = {}
    dataset.extra = {}
    dataset.uuid = "dataset-uuid-7"
    dataset.deleted_at = None
    dataset.columns = []
    for index in range(columns):
        column = MagicMock()
        column.column_name = f"column_with_a_long_descriptive_name_{index:04d}"
        column.verbose_name = None
        column.type = "VARCHAR"
        column.is_dttm = False
        column.groupby = True
        column.filterable = True
        column.description = None
        column.expression = None
        dataset.columns.append(column)
    dataset.metrics = []
    for index in range(metrics):
        metric = MagicMock()
        metric.metric_name = f"metric_{index:03d}"
        metric.verbose_name = None
        metric.expression = f"SUM(column_with_a_long_descriptive_name_{index:04d})"
        metric.description = None
        metric.d3format = None
        dataset.metrics.append(metric)
    return dataset


async def _call(
    dataset: MagicMock, max_bytes: int, request: dict[str, Any] | None = None
) -> tuple[dict[str, Any], Any]:
    guarded = FastMCP("dataset-info-truncation")
    guarded.mount(mcp)
    guarded.add_middleware(ResponseSizeGuardMiddleware(max_bytes=max_bytes))
    with patch("superset.daos.dataset.DatasetDAO.find_by_id", return_value=dataset):
        async with Client(guarded) as client:
            result = await client.call_tool(
                "get_dataset_info",
                {"request": {"identifier": 7, **(request or {})}},
            )
    return json.loads(result.content[0].text), result


@pytest.mark.asyncio
async def test_oversized_dataset_reports_counts_and_continuations() -> None:
    data, result = await _call(_dataset(COLUMNS, METRICS), max_bytes=12_000)

    assert result.structured_content == data
    assert data["_response_truncated"] is True
    assert data["total_column_count"] == COLUMNS
    assert data["total_metric_count"] == METRICS
    assert data["columns_truncated"] is True
    assert len(data["columns"]) < COLUMNS
    lists = data["_truncated_lists"]
    assert lists["columns"] == {
        "returned": len(data["columns"]),
        "total": COLUMNS,
        "continuation": {
            "tool": "get_dataset_info",
            "arguments": {
                "request": {
                    "identifier": 7,
                    "discovery": {"section": "columns", "page": 1, "page_size": 100},
                }
            },
        },
    }
    if data["metrics_truncated"]:
        assert lists["metrics"]["total"] == METRICS
        assert lists["metrics"]["continuation"]["arguments"]["request"][
            "discovery"
        ] == {
            "section": "metrics",
            "page": 1,
            "page_size": 100,
        }
    else:
        assert len(data["metrics"]) == METRICS
        assert "metrics" not in lists


@pytest.mark.asyncio
async def test_complete_dataset_reports_counts_without_truncation() -> None:
    data, _ = await _call(_dataset(5, 2), max_bytes=1_000_000)

    assert "_response_truncated" not in data
    assert data["total_column_count"] == len(data["columns"]) == 5
    assert data["total_metric_count"] == len(data["metrics"]) == 2
    assert data["columns_truncated"] is False
    assert data["metrics_truncated"] is False


@pytest.mark.asyncio
async def test_counts_travel_with_selected_lists() -> None:
    data, _ = await _call(
        _dataset(5, 2), max_bytes=1_000_000, request={"select_columns": ["columns"]}
    )

    assert set(data) == {"columns", "total_column_count", "columns_truncated"}
    assert data["total_column_count"] == 5
