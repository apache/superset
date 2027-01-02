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

"""query_dataset results carry the evidence needed to audit them.

Each call goes through the MCP client and the real tool: metric definitions,
cache status with its age and key, and a cache key that binds the caller's
security context, computed by the real query context processor.
"""

from __future__ import annotations

import importlib
from collections.abc import Generator
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import MagicMock, Mock, patch

import pytest
from fastmcp import Client

from superset.mcp_service.app import mcp
from superset.utils import json
from tests.unit_tests.mcp_service.chart.query_result_fixtures import (
    chart_data_command_result,
)

query_dataset_module = importlib.import_module(
    "superset.mcp_service.dataset.tool.query_dataset"
)


@pytest.fixture(autouse=True)
def _mock_auth() -> Generator[None, None, None]:
    with (
        patch("superset.mcp_service.auth.get_user_from_request") as get_user,
        patch.object(
            query_dataset_module, "user_can_view_data_model_metadata", return_value=True
        ),
    ):
        get_user.return_value = Mock(id=1, username="admin")
        yield


def _dataset() -> MagicMock:
    dataset = MagicMock()
    dataset.id = 7
    dataset.table_name = "orders"
    dataset.main_dttm_col = None
    region = MagicMock(column_name="region", is_dttm=False, type="VARCHAR")
    region.python_date_format = None
    dataset.columns = [region]
    revenue = MagicMock(
        metric_name="revenue",
        expression="SUM(amount) - SUM(refunds)",
        verbose_name="Net revenue",
        d3format="$,.2f",
    )
    orders = MagicMock(
        metric_name="orders", expression="COUNT(*)", verbose_name=None, d3format=None
    )
    dataset.metrics = [orders, revenue]
    dataset.database = MagicMock(db_engine_spec=None)
    return dataset


def _payload(*, cache_key: str, cached_dttm: str | None) -> dict[str, Any]:
    result = chart_data_command_result([{"region": "east", "revenue": 10}])
    query = result["queries"][0]
    query["cache_key"] = cache_key
    query["is_cached"] = cached_dttm is not None
    query["cached_dttm"] = cached_dttm
    query["queried_dttm"] = cached_dttm or datetime.now(timezone.utc).isoformat()
    return result


async def _call(request: dict[str, Any]) -> dict[str, Any]:
    async with Client(mcp) as client:
        result = await client.call_tool(
            "query_dataset",
            {
                "request": {
                    "dataset_id": 7,
                    "metrics": ["revenue"],
                    "columns": ["region"],
                    **request,
                }
            },
        )
    return json.loads(result.content[0].text)


@pytest.mark.asyncio
async def test_response_carries_each_requested_metric_definition() -> None:
    with (
        patch.object(query_dataset_module, "resolve_dataset", return_value=_dataset()),
        patch.object(
            query_dataset_module,
            "execute_tabular_query",
            return_value=_payload(cache_key="k1", cached_dttm=None),
        ),
    ):
        data = await _call({})

    assert data["metric_definitions"] == [
        {
            "name": "revenue",
            "expression": "SUM(amount) - SUM(refunds)",
            "verbose_name": "Net revenue",
            "d3format": "$,.2f",
        }
    ]


@pytest.mark.asyncio
async def test_cache_bypass_and_cached_reads_are_two_results_of_one_request() -> None:
    """force_refresh re-runs the query; the next read is the cached copy.

    Both carry the same cache key (same request and security context), so a
    client may compare them; the cached one reports its age, read from a
    naive UTC timestamp as older cache entries store it.
    """
    naive_two_minutes_ago = (
        (datetime.now(timezone.utc) - timedelta(minutes=2))
        .replace(tzinfo=None)
        .isoformat()
    )
    payloads = [
        _payload(cache_key="same-key", cached_dttm=None),
        _payload(cache_key="same-key", cached_dttm=naive_two_minutes_ago),
    ]
    with (
        patch.object(query_dataset_module, "resolve_dataset", return_value=_dataset()),
        patch.object(
            query_dataset_module, "execute_tabular_query", side_effect=payloads
        ) as execute,
    ):
        fresh = await _call({"force_refresh": True})
        cached = await _call({})

    assert execute.call_args_list[0].kwargs["force"] is True
    assert execute.call_args_list[1].kwargs["force"] is False
    assert fresh["cache_status"]["cache_hit"] is False
    assert fresh["cache_status"]["refreshed"] is True
    assert fresh["cache_status"]["queried_at"] is not None
    assert cached["cache_status"]["cache_hit"] is True
    assert 100 <= cached["cache_status"]["cache_age_seconds"] <= 600
    assert fresh["cache_status"]["cache_key"] == cached["cache_status"]["cache_key"]


@pytest.mark.asyncio
async def test_results_from_different_security_contexts_are_not_comparable(
    app_context: None,
) -> None:
    """The reported key is the processor's key, which binds row level security.

    Two callers under different RLS get different keys for the same request,
    so their results are never served from, or compared as, one cache entry.
    """
    from superset.common.query_context_processor import QueryContextProcessor
    from superset.common.query_object import QueryObject

    datasource = MagicMock()
    datasource.uid = "table__7"
    datasource.changed_on = None
    datasource.get_extra_cache_keys.return_value = []
    datasource.database.db_engine_spec.has_fetch_memory_cap.return_value = False
    processor = QueryContextProcessor(
        MagicMock(datasource=datasource, force=False, result_type="full")
    )

    def engine_key(rls: list[str]) -> dict[str, Any]:
        query = QueryObject(datasource=datasource, columns=["region"])
        with patch(
            "superset.common.query_context_processor.security_manager",
            new_callable=MagicMock,
        ) as security:
            security.get_rls_cache_key.return_value = rls
            key = processor.query_cache_key(query)
        assert key is not None
        return _payload(cache_key=key, cached_dttm=None)

    with (
        patch("superset.common.query_object.add_impersonation_cache_key_if_needed"),
        patch.object(query_dataset_module, "resolve_dataset", return_value=_dataset()),
    ):
        keys = []
        for rls in (["region = 'east'"], ["region = 'east'"], ["region = 'west'"]):
            with patch.object(
                query_dataset_module,
                "execute_tabular_query",
                return_value=engine_key(rls),
            ):
                keys.append((await _call({}))["cache_status"]["cache_key"])

    same_context, again, other_context = keys
    assert same_context == again
    assert same_context != other_context
