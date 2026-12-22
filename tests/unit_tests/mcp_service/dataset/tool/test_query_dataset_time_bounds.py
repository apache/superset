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

"""query_dataset report periods: inclusive end dates and generated SQL bounds.

Each request goes through the MCP client and the real tool. The engine stub
compiles the tool's query with a real SQLite ``SqlaTable`` and resolves the
bounds with Superset's date parser, so the assertions cover the SQL the
warehouse would receive and the bounds the client reads.
"""

from __future__ import annotations

import importlib
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Any, cast
from unittest.mock import Mock, patch

import pytest
from fastmcp import Client

from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn
from superset.mcp_service.app import mcp
from superset.models.core import Database
from superset.superset_typing import QueryObjectDict
from superset.utils import json
from superset.utils.date_parser import get_since_until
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
        patch(
            "superset.connectors.sqla.models.security_manager.get_guest_rls_filters",
            return_value=[],
        ),
        patch(
            "superset.connectors.sqla.models.security_manager.is_guest_user",
            return_value=False,
        ),
        patch(
            "superset.connectors.sqla.models.security_manager.get_rls_filters",
            return_value=[],
        ),
    ):
        get_user.return_value = Mock(id=1, username="admin")
        yield


def _dataset() -> SqlaTable:
    return SqlaTable(
        id=7,
        table_name="orders",
        columns=[
            TableColumn(column_name="order_date", is_dttm=1, type="TIMESTAMP"),
            TableColumn(column_name="region", type="VARCHAR"),
        ],
        metrics=[SqlMetric(metric_name="count", expression="COUNT(*)")],
        main_dttm_col="order_date",
        database=Database(id=1, database_name="db", sqlalchemy_uri="sqlite://"),
    )


@contextmanager
def _engine(dataset: SqlaTable) -> Iterator[list[str]]:
    """Compile each executed query to SQL and report the parser's bounds."""
    compiled: list[str] = []

    def execute(
        datasource_id: int, datasource_type: str, query: dict[str, Any], **_: Any
    ) -> dict[str, Any]:
        time_range = next(
            item["val"]
            for item in query["filters"]
            if item.get("op") == "TEMPORAL_RANGE"
        )
        from_dttm, to_dttm = get_since_until(time_range=time_range)
        query_obj = {
            "granularity": query["granularity"],
            "from_dttm": from_dttm,
            "to_dttm": to_dttm,
            "is_timeseries": False,
            "filter": query["filters"],
            "metrics": query["metrics"],
            "columns": query["columns"],
            "row_limit": query["row_limit"],
        }
        compiled.append(
            dataset.get_query_str_extended(
                cast(QueryObjectDict, query_obj), mutate=False
            ).sql
        )
        result = chart_data_command_result([{"region": "east", "count": 3}])
        payload = result["queries"][0]
        payload["from_dttm"], payload["to_dttm"] = from_dttm, to_dttm
        payload["applied_filters"] = []
        return result

    with (
        patch.object(query_dataset_module, "resolve_dataset", return_value=dataset),
        patch.object(
            query_dataset_module, "execute_tabular_query", side_effect=execute
        ),
    ):
        yield compiled


async def _call(request: dict[str, Any]) -> dict[str, Any]:
    async with Client(mcp) as client:
        result = await client.call_tool(
            "query_dataset",
            {
                "request": {
                    "dataset_id": 7,
                    "metrics": ["count"],
                    "columns": ["region"],
                    **request,
                }
            },
        )
    return json.loads(result.content[0].text)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "start_date,end_date,lower,upper",
    [
        # Last day of a 30-day month: the end day is included.
        ("2026-04-01", "2026-04-30", "2026-04-01 00:00:00", "2026-05-01 00:00:00"),
        # The US daylight-saving change week (clocks move on 2026-03-08):
        # naive bounds are wall-clock literals, never shifted an hour.
        ("2026-03-08", "2026-03-14", "2026-03-08 00:00:00", "2026-03-15 00:00:00"),
        # A leap day closes February 2024.
        ("2024-02-01", "2024-02-29", "2024-02-01 00:00:00", "2024-03-01 00:00:00"),
    ],
)
async def test_inclusive_end_date_generates_half_open_sql_bounds(
    app: Any, start_date: str, end_date: str, lower: str, upper: str
) -> None:
    with _engine(_dataset()) as compiled:
        data = await _call({"start_date": start_date, "end_date": end_date})

    sql = compiled[0]
    assert f"order_date >= '{lower}'" in sql
    assert f"order_date < '{upper}'" in sql
    assert data["from_dttm"] == datetime.fromisoformat(lower).isoformat()
    assert data["to_dttm"] == datetime.fromisoformat(upper).isoformat()
    assert data["naive_time_bounds"] is True
    assert data["timezone"] == datetime.now().astimezone().tzname()
    assert not any("excludes its end" in warning for warning in data["warnings"])


@pytest.mark.asyncio
async def test_explicit_range_ending_on_month_end_warns_the_day_is_excluded(
    app: Any,
) -> None:
    with _engine(_dataset()) as compiled:
        data = await _call({"time_range": "2026-03-01 : 2026-03-31"})

    assert "order_date < '2026-03-31 00:00:00'" in compiled[0]
    assert data["to_dttm"] == "2026-03-31T00:00:00"
    assert any(
        "excludes its end" in warning and "end_date" in warning
        for warning in data["warnings"]
    )


@pytest.mark.asyncio
async def test_time_range_and_calendar_dates_together_are_refused(app: Any) -> None:
    with _engine(_dataset()) as compiled:
        async with Client(mcp) as client:
            with pytest.raises(Exception, match="not both"):
                await client.call_tool(
                    "query_dataset",
                    {
                        "request": {
                            "dataset_id": 7,
                            "metrics": ["count"],
                            "time_range": "Last week",
                            "start_date": "2026-01-01",
                            "end_date": "2026-01-31",
                        }
                    },
                )
    assert compiled == []
