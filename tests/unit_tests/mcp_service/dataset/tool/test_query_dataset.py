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

"""Tests for the query_dataset MCP tool."""

from __future__ import annotations

import asyncio
import importlib
from collections.abc import Generator
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, Mock, patch
from uuid import UUID
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pytest
import pytz
from dateutil import tz as dateutil_tz
from fastmcp import Client, FastMCP
from fastmcp.exceptions import ToolError
from sqlalchemy.exc import OperationalError

from superset.commands.chart.exceptions import ChartDataQueryFailedError
from superset.commands.exceptions import CommandException
from superset.exceptions import OAuth2Error, SupersetException
from superset.mcp_service.app import mcp
from superset.mcp_service.auth import is_tool_visible_to_current_user
from superset.mcp_service.dataset.schemas import DatasetError
from superset.mcp_service.dataset_scope import OUT_OF_SCOPE_ERROR
from superset.mcp_service.privacy import tool_requires_data_model_metadata_access
from superset.utils import json
from superset.utils.core import FilterValues, GenericDataType
from superset.utils.date_parser import get_since_until
from superset.utils.error_sanitization import GENERIC_ERROR_MESSAGE
from tests.unit_tests.mcp_service.chart.query_result_fixtures import (
    chart_data_command_result,
    HostileTimezone,
)


class HostileRuntimeError(RuntimeError):
    calls = 0

    def __str__(self) -> str:
        type(self).calls += 1
        return "round21-hostile-runtime-secret"

    def __repr__(self) -> str:
        type(self).calls += 1
        return "round21-hostile-runtime-secret"


query_dataset_module = importlib.import_module(
    "superset.mcp_service.dataset.tool.query_dataset"
)


@pytest.fixture
def mcp_server() -> FastMCP:
    return mcp


@pytest.fixture(autouse=True)
def mock_auth() -> Generator[MagicMock, None, None]:
    """Mock authentication and metadata access for all tests."""
    with (
        patch("superset.mcp_service.auth.get_user_from_request") as mock_get_user,
        patch.object(
            query_dataset_module,
            "user_can_view_data_model_metadata",
            return_value=True,
        ),
    ):
        mock_user = Mock()
        mock_user.id = 1
        mock_user.username = "admin"
        mock_get_user.return_value = mock_user
        yield mock_get_user


def _make_column(name: str, is_dttm: bool = False) -> MagicMock:
    """Build a mock SqlaTable column with the given name and datetime flag."""
    col = MagicMock()
    col.column_name = name
    col.is_dttm = is_dttm
    col.verbose_name = None
    col.type = "VARCHAR"
    col.groupby = True
    col.filterable = True
    col.description = None
    return col


def _make_metric(name: str, expression: str = "COUNT(*)") -> MagicMock:
    """Build a mock SqlMetric with the given name and SQL expression."""
    metric = MagicMock()
    metric.metric_name = name
    metric.verbose_name = None
    metric.expression = expression
    metric.description = None
    metric.d3format = None
    return metric


def _make_dataset(
    dataset_id: int = 1,
    table_name: str = "orders",
    columns: list[Any] | None = None,
    metrics: list[Any] | None = None,
    main_dttm_col: str | None = None,
) -> MagicMock:
    """Build a mock SqlaTable dataset with default columns and metrics."""
    ds = MagicMock()
    ds.id = dataset_id
    ds.table_name = table_name
    ds.uuid = f"test-uuid-{dataset_id}"
    ds.main_dttm_col = main_dttm_col
    ds.database = MagicMock()
    ds.database.database_name = "examples"
    ds.columns = columns or [
        _make_column("category"),
        _make_column("region"),
        _make_column("order_date", is_dttm=True),
    ]
    ds.metrics = metrics or [
        _make_metric("count", "COUNT(*)"),
        _make_metric("total_revenue", "SUM(revenue)"),
    ]
    ds.get_time_grains.return_value = [
        {"duration": None, "name": "Original value"},
        {"duration": "P1D", "name": "Day"},
        {"duration": "P1W", "name": "Week"},
        {"duration": "P1M", "name": "Month"},
        {"duration": "P3M", "name": "Quarter"},
        {"duration": "P1Y", "name": "Year"},
    ]
    return ds


def _dataset_error_at_test_limit(limit: int) -> DatasetError:
    timestamp = datetime(2026, 9, 3, tzinfo=timezone.utc)
    empty = DatasetError(error="", error_type="", timestamp=timestamp)
    response = DatasetError(
        error="x" * (limit - len(empty.model_dump_json().encode())),
        error_type="",
        timestamp=timestamp,
    )
    assert len(response.model_dump_json().encode()) == limit
    return response


@pytest.mark.asyncio
@pytest.mark.parametrize("extra_byte", [False, True], ids=["exact", "plus-one"])
async def test_query_dataset_mcp_entry_preflights_every_error_return(
    mcp_server: FastMCP,
    monkeypatch: pytest.MonkeyPatch,
    extra_byte: bool,
) -> None:
    """The public union preserves an exact error and bounds the next byte."""
    query_result_module = importlib.import_module(
        "superset.mcp_service.chart.query_result"
    )
    limit = 4 * 1024
    monkeypatch.setattr(query_result_module, "MAX_QUERY_RESULT_VALUE_BYTES", limit)
    response = _dataset_error_at_test_limit(limit)
    if extra_byte:
        response.error += "x"

    async def error_result(*_args: Any, **_kwargs: Any) -> DatasetError:
        return response

    monkeypatch.setattr(query_dataset_module, "_query_dataset", error_result)
    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "query_dataset",
            {"request": {"dataset_id": 1, "metrics": ["count"]}},
        )

    returned = DatasetError.model_validate(json.loads(result.content[0].text))
    if extra_byte:
        assert returned.error_type == "InvalidQueryResult"
        assert len(returned.model_dump_json().encode()) < 1_000
    else:
        assert returned.error_type == response.error_type
        assert returned.error == response.error


@pytest.mark.asyncio
async def test_query_dataset_mcp_entry_bounds_dynamic_command_error(
    mcp_server: FastMCP,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A dynamically amplified command error cannot bypass the finalizer."""
    query_result_module = importlib.import_module(
        "superset.mcp_service.chart.query_result"
    )
    limit = 4 * 1024
    monkeypatch.setattr(query_result_module, "MAX_QUERY_RESULT_VALUE_BYTES", limit)
    monkeypatch.setattr(
        query_dataset_module,
        "resolve_dataset",
        MagicMock(side_effect=CommandException("dynamic:" + "x" * limit)),
    )

    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "query_dataset",
            {"request": {"dataset_id": 1, "metrics": ["count"]}},
        )

    returned = DatasetError.model_validate(json.loads(result.content[0].text))
    assert returned.error_type == "QueryError"
    assert len(returned.model_dump_json().encode()) < 4_096


@pytest.mark.asyncio
@pytest.mark.parametrize("failure_point", ["before_await", "startup_logging"])
async def test_query_dataset_mcp_entry_bounds_uncaught_dynamic_exception(
    mcp_server: FastMCP,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    failure_point: str,
) -> None:
    """Uncaught producer failures become one finalized, fixed-schema error."""
    secret = "round20-dataset-secret-" + "x" * (20 * 1024)

    if failure_point == "before_await":

        def fail_before_await(*_args: Any, **_kwargs: Any) -> None:
            raise RuntimeError(secret)

        monkeypatch.setattr(query_dataset_module, "_query_dataset", fail_before_await)
    else:

        async def fail_startup_logging(*_args: Any, **_kwargs: Any) -> None:
            raise RuntimeError(secret)

        monkeypatch.setattr(query_dataset_module.Context, "info", fail_startup_logging)

    original_finalizer = query_dataset_module.finalize_query_dataset_response
    finalizer = MagicMock(wraps=original_finalizer)
    log_exception = MagicMock(wraps=query_dataset_module.logger.exception)
    caplog.set_level("ERROR", logger=query_dataset_module.__name__)
    monkeypatch.setattr(
        query_dataset_module, "finalize_query_dataset_response", finalizer
    )
    monkeypatch.setattr(query_dataset_module.logger, "exception", log_exception)

    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "query_dataset",
            {"request": {"dataset_id": 1, "metrics": ["count"]}},
        )

    assert isinstance(result.structured_content, dict)
    payload = result.structured_content.get("result", result.structured_content)
    returned = DatasetError.model_validate(payload)
    wire = returned.model_dump_json().encode()
    assert returned.error_type == "InternalError"
    assert returned.error == "An internal error occurred while querying the dataset."
    assert payload["error"] == returned.error
    assert len(wire) < 1_000
    assert secret.encode() not in wire
    assert secret not in repr(result.structured_content)
    assert secret not in "".join(
        block.text for block in result.content if hasattr(block, "text")
    )
    finalizer.assert_called_once()
    log_exception.assert_called_once_with(
        "Unhandled exception while querying a dataset", exc_info=False
    )
    assert secret not in repr(log_exception.call_args)
    assert "Unhandled exception while querying a dataset" in caplog.text
    assert secret not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure_stage", ["runtime-error", "context-enter", "context-exit"]
)
async def test_query_dataset_contains_hostile_unexpected_failures_without_hooks(
    mcp_server: FastMCP,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    failure_stage: str,
) -> None:
    """Unexpected inner-stage failures reach the fixed public containment layer."""
    failure = HostileRuntimeError("stored-secret")
    if failure_stage == "runtime-error":
        monkeypatch.setattr(
            query_dataset_module,
            "resolve_dataset",
            MagicMock(side_effect=failure),
        )
    else:

        class FailingContextManager:
            def __enter__(self) -> None:
                if failure_stage == "context-enter":
                    raise failure

            def __exit__(self, *_args: Any) -> None:
                if failure_stage == "context-exit":
                    raise failure

        monkeypatch.setattr(
            query_dataset_module,
            "event_logger",
            SimpleNamespace(log_context=lambda **_kwargs: FailingContextManager()),
        )

    original_finalizer = query_dataset_module.finalize_query_dataset_response
    finalizer = MagicMock(wraps=original_finalizer)
    log_exception = MagicMock(wraps=query_dataset_module.logger.exception)
    monkeypatch.setattr(
        query_dataset_module, "finalize_query_dataset_response", finalizer
    )
    monkeypatch.setattr(query_dataset_module.logger, "exception", log_exception)
    caplog.set_level("ERROR", logger=query_dataset_module.__name__)
    HostileRuntimeError.calls = 0

    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "query_dataset",
            {"request": {"dataset_id": 1, "metrics": ["count"]}},
        )

    assert isinstance(result.structured_content, dict)
    payload = result.structured_content.get("result", result.structured_content)
    returned = DatasetError.model_validate(payload)
    wire = returned.model_dump_json().encode()
    assert returned.error_type == "InternalError"
    assert len(wire) < 1_000
    assert "stored-secret" not in repr(result.structured_content)
    assert "round21-hostile" not in caplog.text
    assert HostileRuntimeError.calls == 0
    finalizer.assert_called_once()
    log_exception.assert_called_once_with(
        "Unhandled exception while querying a dataset", exc_info=False
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("failure_stage", ["finalizer", "logger"])
async def test_query_dataset_contains_finalizer_and_logger_failures(
    mcp_server: FastMCP,
    monkeypatch: pytest.MonkeyPatch,
    failure_stage: str,
) -> None:
    """Containment remains structured when its finalizer or logger fails."""
    hostile = HostileRuntimeError("stored-secret")
    if failure_stage == "finalizer":

        async def known_result(*_args: Any, **_kwargs: Any) -> DatasetError:
            return DatasetError.create(error="known", error_type="KnownError")

        monkeypatch.setattr(query_dataset_module, "_query_dataset", known_result)
        finalizer = MagicMock(side_effect=hostile)
        monkeypatch.setattr(
            query_dataset_module, "finalize_query_dataset_response", finalizer
        )
    else:

        def producer_failure(*_args: Any, **_kwargs: Any) -> None:
            raise hostile

        monkeypatch.setattr(query_dataset_module, "_query_dataset", producer_failure)
        original_finalizer = query_dataset_module.finalize_query_dataset_response
        finalizer = MagicMock(wraps=original_finalizer)
        monkeypatch.setattr(
            query_dataset_module, "finalize_query_dataset_response", finalizer
        )
        monkeypatch.setattr(
            query_dataset_module.logger,
            "exception",
            MagicMock(side_effect=RuntimeError("logger-secret")),
        )
    HostileRuntimeError.calls = 0

    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "query_dataset",
            {"request": {"dataset_id": 1, "metrics": ["count"]}},
        )

    assert isinstance(result.structured_content, dict)
    payload = result.structured_content.get("result", result.structured_content)
    returned = DatasetError.model_validate(payload)
    wire = returned.model_dump_json().encode()
    assert returned.error_type == "InternalError"
    assert len(wire) < 1_000
    assert b"stored-secret" not in wire
    assert b"logger-secret" not in wire
    assert HostileRuntimeError.calls == 0
    finalizer.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "system_failure",
    [asyncio.CancelledError(), KeyboardInterrupt(), SystemExit(), GeneratorExit()],
)
async def test_query_dataset_preserves_base_exception_propagation(
    monkeypatch: pytest.MonkeyPatch,
    system_failure: BaseException,
) -> None:
    """The public containment boundary catches Exception, not BaseException."""
    from superset.mcp_service.dataset.schemas import QueryDatasetRequest

    def fail(*_args: Any, **_kwargs: Any) -> None:
        raise system_failure

    monkeypatch.setattr(query_dataset_module, "_query_dataset", fail)
    with pytest.raises(type(system_failure)):
        await query_dataset_module._finalized_query_dataset(
            QueryDatasetRequest(dataset_id=1, metrics=["count"]), MagicMock()
        )


def _mock_command_result(
    data: list[dict[str, Any]] | None = None,
    colnames: list[str] | None = None,
) -> dict[str, Any]:
    """Build the result dict that ChartDataCommand.run() returns."""
    data = data or [
        {"category": "Electronics", "count": 42},
        {"category": "Clothing", "count": 17},
    ]
    colnames = colnames or ["category", "count"]
    return chart_data_command_result(
        data,
        columns=colnames,
        coltypes=[
            GenericDataType.STRING if column == "category" else GenericDataType.NUMERIC
            for column in colnames
        ],
    )


@pytest.mark.asyncio
async def test_query_dataset_success(mcp_server: FastMCP) -> None:
    """Happy path: metrics + columns returns data."""
    dataset = _make_dataset()
    result_data = _mock_command_result()

    with (
        patch.object(
            query_dataset_module,
            "resolve_dataset",
            return_value=dataset,
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand.validate",
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand.run",
            return_value=result_data,
        ),
        patch(
            "superset.common.query_context_factory.QueryContextFactory.create",
            return_value=MagicMock(),
        ),
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "query_dataset",
                {
                    "request": {
                        "dataset_id": 1,
                        "metrics": ["count"],
                        "columns": ["category"],
                    }
                },
            )

    data = json.loads(result.content[0].text)
    assert data["dataset_id"] == 1
    assert data["dataset_name"] == "orders"
    assert data["from_dttm"] is None
    assert data["to_dttm"] is None
    assert data["row_count"] == 2
    assert len(data["data"]) == 2
    assert data["data"][0]["category"] == "Electronics"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fold,zoneinfo_iso",
    [
        (0, "2024-10-27T01:30:00.123456+01:00"),
        (1, "2024-10-27T01:30:00.123456+00:00"),
    ],
)
async def test_query_dataset_normalizes_supported_producer_timezones(
    mcp_server: FastMCP,
    monkeypatch: pytest.MonkeyPatch,
    fold: int,
    zoneinfo_iso: str,
) -> None:
    dataset = _make_dataset(
        columns=[_make_column("created_at", is_dttm=True)],
    )
    dublin_fold: datetime = datetime(
        2024,
        10,
        27,
        1,
        30,
        0,
        123456,
        tzinfo=dateutil_tz.gettz("Europe/Dublin"),
        fold=1,
    )
    # Capture the producer offset before normalization or hostile hooks.
    dublin_iso: str = dublin_fold.isoformat()
    zoneinfo_fold: datetime = datetime(
        2024, 10, 27, 1, 30, 0, 123456, tzinfo=ZoneInfo("Europe/Dublin"), fold=fold
    )
    result_data = chart_data_command_result(
        [
            {
                "created_at": pd.Timestamp(
                    2024, 1, 2, 3, 4, 5, tz=dateutil_tz.tzoffset("IST", 19_800)
                )
            },
            {
                "created_at": pd.Timestamp(
                    2024, 1, 2, 3, 4, 5, tz=pytz.FixedOffset(-240)
                )
            },
            {
                "created_at": pd.Timestamp(
                    2024, 1, 2, 3, 4, 5, tz=dateutil_tz.gettz("US/Pacific")
                )
            },
            {"created_at": dublin_fold},
            {
                "created_at": datetime(
                    2024,
                    3,
                    10,
                    2,
                    30,
                    tzinfo=dateutil_tz.gettz("America/New_York"),
                )
            },
            {
                "created_at": datetime(
                    2040,
                    7,
                    1,
                    12,
                    tzinfo=dateutil_tz.gettz("America/New_York"),
                )
            },
            {
                "created_at": datetime(
                    2024,
                    1,
                    1,
                    12,
                    tzinfo=dateutil_tz.gettz("Etc/GMT+3"),
                )
            },
            {"created_at": zoneinfo_fold},
        ],
        columns=["created_at"],
        coltypes=[GenericDataType.TEMPORAL],
    )

    def hostile_timezone_hook(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("dateutil timezone hook executed")

    for zone_name in ("Europe/Dublin", "America/New_York", "Etc/GMT+3"):
        timezone_value = dateutil_tz.gettz(zone_name)
        assert timezone_value is not None
        for method_name in ("utcoffset", "dst", "tzname", "fromutc"):
            monkeypatch.setattr(
                type(timezone_value), method_name, hostile_timezone_hook
            )

    with (
        patch.object(query_dataset_module, "resolve_dataset", return_value=dataset),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand.validate"
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand.run",
            return_value=result_data,
        ),
        patch(
            "superset.common.query_context_factory.QueryContextFactory.create",
            return_value=MagicMock(),
        ),
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "query_dataset",
                {
                    "request": {
                        "dataset_id": 1,
                        "columns": ["created_at"],
                    }
                },
            )

    data = json.loads(result.content[0].text)
    assert data["data"] == [
        {"created_at": "2024-01-02T03:04:05+05:30"},
        {"created_at": "2024-01-02T03:04:05-04:00"},
        {"created_at": "2024-01-02T03:04:05-08:00"},
        {"created_at": dublin_iso},
        {"created_at": "2024-03-10T02:30:00-04:00"},
        {"created_at": "2040-07-01T12:00:00-05:00"},
        {"created_at": "2024-01-01T12:00:00-03:00"},
        {"created_at": zoneinfo_iso},
    ]
    assert data["performance"]["cache_status"] == "fresh"
    assert data["cache_status"]["cache_hit"] is False


@pytest.mark.asyncio
async def test_query_dataset_rejects_hostile_timezone_without_hooks(
    mcp_server: FastMCP,
) -> None:
    """The dataset entry point rejects an untrusted timezone without hooks."""
    hostile = HostileTimezone()
    dataset = _make_dataset(columns=[_make_column("created_at", is_dttm=True)])
    frame = pd.DataFrame(index=range(1))
    frame["created_at"] = pd.Series(
        [datetime(2024, 1, 1, tzinfo=hostile)], dtype=object
    )
    result_data = chart_data_command_result(
        columns=["created_at"],
        coltypes=[GenericDataType.TEMPORAL],
        frame=frame,
    )

    with (
        patch.object(query_dataset_module, "resolve_dataset", return_value=dataset),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand.validate"
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand.run",
            return_value=result_data,
        ),
        patch(
            "superset.common.query_context_factory.QueryContextFactory.create",
            return_value=MagicMock(),
        ),
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "query_dataset",
                {"request": {"dataset_id": 1, "columns": ["created_at"]}},
            )

    data = json.loads(result.content[0].text)
    assert data["error_type"] == "InvalidQueryResult"
    assert hostile.calls == 0


@pytest.mark.asyncio
async def test_query_dataset_uses_authoritative_coltypes_and_late_samples(
    mcp_server: FastMCP,
) -> None:
    dataset = _make_dataset(
        columns=[
            _make_column("event_time", is_dttm=True),
            _make_column("enabled"),
            _make_column("amount"),
            _make_column("identity"),
        ],
    )
    rows: list[dict[str, Any]] = [
        {"event_time": None, "enabled": None, "amount": None, "identity": None}
        for _ in range(5)
    ]
    rows.extend(
        [
            {
                "event_time": pd.Timestamp("2024-01-02T03:04:05Z"),
                "enabled": True,
                "amount": Decimal("1.00"),
                "identity": True,
            },
            {
                "event_time": None,
                "enabled": False,
                "amount": Decimal("1.0"),
                "identity": 1,
            },
            {
                "event_time": None,
                "enabled": True,
                "amount": Decimal("2.00"),
                "identity": False,
            },
            {
                "event_time": None,
                "enabled": False,
                "amount": None,
                "identity": 0,
            },
        ]
    )
    result_data = chart_data_command_result(
        rows,
        columns=["event_time", "enabled", "amount", "identity"],
        coltypes=[
            GenericDataType.TEMPORAL,
            GenericDataType.BOOLEAN,
            GenericDataType.NUMERIC,
            GenericDataType.STRING,
        ],
    )

    with (
        patch.object(query_dataset_module, "resolve_dataset", return_value=dataset),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand.validate"
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand.run",
            return_value=result_data,
        ),
        patch(
            "superset.common.query_context_factory.QueryContextFactory.create",
            return_value=MagicMock(),
        ),
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "query_dataset",
                {
                    "request": {
                        "dataset_id": 1,
                        "columns": ["event_time", "enabled", "amount", "identity"],
                    }
                },
            )

    data = json.loads(result.content[0].text)
    assert [column["data_type"] for column in data["columns"]] == [
        "temporal",
        "boolean",
        "numeric",
        "string",
    ]
    assert data["columns"][0]["sample_values"] == ["2024-01-02T03:04:05+00:00"]
    assert data["columns"][1]["sample_values"] == [True, False, True]
    assert data["columns"][2]["unique_count"] == 2
    assert data["columns"][3]["unique_count"] == 4


@pytest.mark.asyncio
async def test_query_dataset_preserves_authoritative_coltypes_for_empty_data(
    mcp_server: FastMCP,
) -> None:
    dataset = _make_dataset(
        columns=[
            _make_column("event_time", is_dttm=True),
            _make_column("enabled"),
        ],
    )
    result_data = chart_data_command_result(
        rows=[],
        columns=["event_time", "enabled"],
        coltypes=[GenericDataType.TEMPORAL, GenericDataType.BOOLEAN],
    )

    with (
        patch.object(query_dataset_module, "resolve_dataset", return_value=dataset),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand.validate"
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand.run",
            return_value=result_data,
        ),
        patch(
            "superset.common.query_context_factory.QueryContextFactory.create",
            return_value=MagicMock(),
        ),
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "query_dataset",
                {
                    "request": {
                        "dataset_id": 1,
                        "columns": ["event_time", "enabled"],
                    }
                },
            )

    data = json.loads(result.content[0].text)
    assert data["data"] == []
    assert [column["data_type"] for column in data["columns"]] == [
        "temporal",
        "boolean",
    ]


@pytest.mark.asyncio
async def test_query_dataset_normalizes_post_materialization_infinity(
    mcp_server: FastMCP,
) -> None:
    dataset = _make_dataset()
    result_data = chart_data_command_result(
        [{"category": "Electronics", "count": 1.0}],
        columns=["category", "count"],
        coltypes=[GenericDataType.STRING, GenericDataType.NUMERIC],
    )
    result_data["queries"][0]["data"][0]["count"] = float("inf")

    with (
        patch.object(query_dataset_module, "resolve_dataset", return_value=dataset),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand.validate"
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand.run",
            return_value=result_data,
        ),
        patch(
            "superset.common.query_context_factory.QueryContextFactory.create",
            return_value=MagicMock(),
        ),
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "query_dataset",
                {
                    "request": {
                        "dataset_id": 1,
                        "metrics": ["count"],
                        "columns": ["category"],
                    }
                },
            )

    data = json.loads(result.content[0].text)
    assert data["data"] == [{"category": "Electronics", "count": None}]


@pytest.mark.asyncio
async def test_query_dataset_normalizes_nan_producer_data(
    mcp_server: FastMCP,
) -> None:
    dataset = _make_dataset()
    result_data = chart_data_command_result(
        [{"category": "Electronics", "count": np.float64("nan")}],
        columns=["category", "count"],
        coltypes=[GenericDataType.STRING, GenericDataType.NUMERIC],
    )

    with (
        patch.object(query_dataset_module, "resolve_dataset", return_value=dataset),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand.validate"
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand.run",
            return_value=result_data,
        ),
        patch(
            "superset.common.query_context_factory.QueryContextFactory.create",
            return_value=MagicMock(),
        ),
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "query_dataset",
                {
                    "request": {
                        "dataset_id": 1,
                        "metrics": ["count"],
                        "columns": ["category"],
                    }
                },
            )

    data = json.loads(result.content[0].text)
    assert data["data"] == [{"category": "Electronics", "count": None}]
    assert data["columns"][1]["null_count"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "value,expected", [({1: "a"}, {"1": "a"}), ([1.0, float("inf")], [1.0, None])]
)
async def test_query_dataset_normalizes_nested_warehouse_cells(
    mcp_server: FastMCP,
    value: Any,
    expected: Any,
) -> None:
    """Return nested ClickHouse maps and arrays without losing the whole query."""
    dataset = _make_dataset()
    result_data = chart_data_command_result(
        [{"category": "Electronics", "count": value}],
        columns=["category", "count"],
        coltypes=[GenericDataType.STRING, GenericDataType.NUMERIC],
    )

    with (
        patch.object(query_dataset_module, "resolve_dataset", return_value=dataset),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand.validate"
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand.run",
            return_value=result_data,
        ),
        patch(
            "superset.common.query_context_factory.QueryContextFactory.create",
            return_value=MagicMock(),
        ),
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "query_dataset",
                {
                    "request": {
                        "dataset_id": 1,
                        "metrics": ["count"],
                        "columns": ["category"],
                    }
                },
            )

    data = json.loads(result.content[0].text)
    assert data["data"] == [{"category": "Electronics", "count": expected}]
    assert data["columns"][1]["sample_values"] == [expected]


@pytest.mark.asyncio
async def test_query_dataset_rejects_oversized_projected_response(
    mcp_server: FastMCP,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The source may fit while repeated column samples exceed the budget."""
    dataset = _make_dataset(columns=[_make_column("value")])
    cell = "x" * 100
    result_data = chart_data_command_result(
        [{"value": cell} for _ in range(10)],
        columns=["value"],
        coltypes=[GenericDataType.STRING],
    )
    monkeypatch.setattr(
        "superset.mcp_service.chart.query_result.MAX_QUERY_RESULT_VALUE_BYTES",
        1_500,
    )
    assert query_dataset_module.validate_query_result_envelope(result_data) is None

    with (
        patch.object(query_dataset_module, "resolve_dataset", return_value=dataset),
        patch.object(
            query_dataset_module,
            "execute_tabular_query",
            return_value=result_data,
        ),
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "query_dataset",
                {
                    "request": {
                        "dataset_id": 1,
                        "columns": ["value"],
                    }
                },
            )

    data = json.loads(result.content[0].text)
    assert data["error_type"] == "InvalidQueryResult"
    assert len(DatasetError.model_validate(data).model_dump_json().encode()) < 1_000


@pytest.mark.asyncio
async def test_query_dataset_normalizes_real_period_and_interval(
    mcp_server: FastMCP,
) -> None:
    dataset = _make_dataset(columns=[_make_column("period"), _make_column("interval")])
    result_data = chart_data_command_result(
        [
            {
                "period": pd.Period("2026-09", freq="M"),
                "interval": pd.Interval(1, 3, closed="right"),
            }
        ],
        columns=["period", "interval"],
        coltypes=[GenericDataType.STRING, GenericDataType.STRING],
    )

    with (
        patch.object(query_dataset_module, "resolve_dataset", return_value=dataset),
        patch.object(
            query_dataset_module,
            "execute_tabular_query",
            return_value=result_data,
        ),
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "query_dataset",
                {"request": {"dataset_id": 1, "columns": ["period", "interval"]}},
            )

    data = json.loads(result.content[0].text)
    assert data["data"] == [{"period": "2026-09", "interval": "(1, 3]"}]


@pytest.mark.asyncio
async def test_query_dataset_rejects_hostile_data_before_generic_consumers(
    mcp_server: FastMCP,
) -> None:
    class HostileValue:
        def __str__(self) -> str:
            raise AssertionError("hostile formatter hook executed")

    dataset = _make_dataset()
    result_data = {
        "query_context": object(),
        "queries": [
            {
                "data": [{"category": "Electronics", "count": 1}],
                "colnames": ["category", "count"],
                "coltypes": [GenericDataType.STRING, GenericDataType.NUMERIC],
                "is_cached": False,
            },
            {
                "data": [{"danger": HostileValue()}],
                "colnames": ["danger"],
                "coltypes": [GenericDataType.STRING],
                "is_cached": False,
            },
        ],
    }

    with (
        patch.object(query_dataset_module, "resolve_dataset", return_value=dataset),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand.validate"
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand.run",
            return_value=result_data,
        ),
        patch(
            "superset.common.query_context_factory.QueryContextFactory.create",
            return_value=MagicMock(),
        ),
        patch.object(
            query_dataset_module,
            "format_data_columns",
            side_effect=AssertionError("generic formatter was called"),
        ) as mock_formatter,
        patch.object(
            query_dataset_module,
            "get_cache_status_from_result",
            side_effect=AssertionError("cache formatter was called"),
        ) as mock_cache_formatter,
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "query_dataset",
                {
                    "request": {
                        "dataset_id": 1,
                        "metrics": ["count"],
                        "columns": ["category"],
                    }
                },
            )

    data = json.loads(result.content[0].text)
    assert data["error_type"] == "InvalidQueryResult"
    mock_formatter.assert_not_called()
    mock_cache_formatter.assert_not_called()


@pytest.mark.asyncio
async def test_query_dataset_exposes_filters_to_jinja_macros(
    mcp_server: FastMCP,
) -> None:
    """The MCP query path populates the form data read by dataset Jinja macros.

    Uses the real QueryContextFactory so ``_apply_granularity`` strips the
    TEMPORAL_RANGE filter; execute_tabular_query overlays the original range.
    """
    from flask import g

    from tests.unit_tests.charts.data.form_data_test import (
        assert_request_dependent_jinja_macros,
    )

    dataset = _make_dataset(7, main_dttm_col="order_date")
    observed: dict[str, bool] = {}

    def run_query(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        processed_filters = g.form_data["queries"][0]["filters"] or []
        assert all(
            (flt.get("op") if isinstance(flt, dict) else None) != "TEMPORAL_RANGE"
            for flt in processed_filters
        )
        # query_dataset has no url_params; skip that chart-only assertion.
        assert_request_dependent_jinja_macros(expected_url_param=None)
        observed["ran"] = True
        return _mock_command_result()

    with (
        patch.object(query_dataset_module, "resolve_dataset", return_value=dataset),
        patch(
            "superset.common.query_context_factory.QueryContextFactory._convert_to_model",
            return_value=dataset,
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand.validate",
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand.run",
            side_effect=run_query,
        ),
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "query_dataset",
                {
                    "request": {
                        "dataset_id": 7,
                        "metrics": ["count"],
                        "columns": ["region"],
                        "filters": [
                            {
                                "col": "region",
                                "op": "IN",
                                "val": ["North"],
                            }
                        ],
                        "time_range": "Last week",
                    }
                },
            )

    assert not result.is_error
    assert observed["ran"] is True


@pytest.mark.asyncio
async def test_query_dataset_not_found(mcp_server: FastMCP) -> None:
    """Dataset ID that doesn't exist returns error."""
    with patch.object(
        query_dataset_module,
        "resolve_dataset",
        return_value=None,
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "query_dataset",
                {
                    "request": {
                        "dataset_id": 999,
                        "metrics": ["count"],
                    }
                },
            )

    data = json.loads(result.content[0].text)
    assert data["error_type"] == "NotFound"
    assert "999" in data["error"]


@pytest.mark.asyncio
async def test_query_dataset_invalid_metric(mcp_server: FastMCP) -> None:
    """Unknown metric name returns validation error with suggestions."""
    dataset = _make_dataset()

    with patch.object(
        query_dataset_module,
        "resolve_dataset",
        return_value=dataset,
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "query_dataset",
                {
                    "request": {
                        "dataset_id": 1,
                        "metrics": ["countt"],  # typo
                    }
                },
            )

    data = json.loads(result.content[0].text)
    assert data["error_type"] == "ValidationError"
    assert "countt" in data["error"]
    # Should suggest "count" as a close match
    assert "count" in data["error"]


def _make_temporal_dataset() -> MagicMock:
    from superset.db_engine_specs.sqlite import SqliteEngineSpec

    dataset = _make_dataset()
    dataset.database.db_engine_spec = SqliteEngineSpec
    for column in dataset.columns:
        if column.column_name == "order_date":
            column.type = "DATETIME"
    return dataset


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad_value",
    ["2000", "not-a-date", "2000-01-01😀12:30:00", "2000-01-01T12:00:00+00:99", 10**30],
)
async def test_query_dataset_rejects_invalid_temporal_filter_value(
    mcp_server: FastMCP, bad_value: str | int
) -> None:
    """A non-date comparator on a temporal column never reaches the query."""
    dataset = _make_temporal_dataset()

    with (
        patch.object(query_dataset_module, "resolve_dataset", return_value=dataset),
        patch.object(query_dataset_module, "execute_tabular_query") as execute,
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "query_dataset",
                {
                    "request": {
                        "dataset_id": 1,
                        "metrics": ["count"],
                        "filters": [
                            {"col": "order_date", "op": ">=", "val": bad_value}
                        ],
                    }
                },
            )

    data = json.loads(result.content[0].text)
    assert data["error_type"] == "ValidationError"
    assert "order_date" in data["error"]
    assert "not a valid date" in data["error"]
    execute.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "filter_",
    [
        {"col": "order_date", "op": ">=", "val": "2000-01-01"},
        {"col": "order_date", "op": ">=", "val": 946684800000},
        {"col": "order_date", "op": "IS NULL"},
        {"col": "category", "op": "==", "val": "2000"},
    ],
)
async def test_query_dataset_keeps_valid_filters(
    mcp_server: FastMCP, filter_: dict[str, Any]
) -> None:
    dataset = _make_temporal_dataset()
    captured_queries: list[dict[str, Any]] = []

    def capture_create(**kwargs: Any) -> MagicMock:
        captured_queries.extend(kwargs.get("queries", []))
        return MagicMock()

    with (
        patch.object(query_dataset_module, "resolve_dataset", return_value=dataset),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand.validate",
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand.run",
            return_value=_mock_command_result(),
        ),
        patch(
            "superset.common.query_context_factory.QueryContextFactory.create",
            side_effect=capture_create,
        ),
    ):
        async with Client(mcp_server) as client:
            await client.call_tool(
                "query_dataset",
                {
                    "request": {
                        "dataset_id": 1,
                        "metrics": ["count"],
                        "filters": [filter_],
                    }
                },
            )

    assert [f["col"] for f in captured_queries[0]["filters"]] == [filter_["col"]]


@pytest.mark.asyncio
async def test_query_dataset_invalid_column(mcp_server: FastMCP) -> None:
    """Unknown column name returns validation error."""
    dataset = _make_dataset()

    with patch.object(
        query_dataset_module,
        "resolve_dataset",
        return_value=dataset,
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "query_dataset",
                {
                    "request": {
                        "dataset_id": 1,
                        "columns": ["nonexistent_col"],
                        "metrics": ["count"],
                    }
                },
            )

    data = json.loads(result.content[0].text)
    assert data["error_type"] == "ValidationError"
    assert "nonexistent_col" in data["error"]


@pytest.mark.asyncio
async def test_query_dataset_no_metrics_no_columns(mcp_server: FastMCP) -> None:
    """Providing neither metrics nor columns raises validation error."""
    from fastmcp.exceptions import ToolError

    async with Client(mcp_server) as client:
        with pytest.raises(ToolError, match="metrics.*columns"):
            await client.call_tool(
                "query_dataset",
                {
                    "request": {
                        "dataset_id": 1,
                        "metrics": [],
                        "columns": [],
                    }
                },
            )


@pytest.mark.asyncio
async def test_query_dataset_with_time_range(mcp_server: FastMCP) -> None:
    """time_range is converted to TEMPORAL_RANGE filter + granularity."""
    dataset = _make_dataset(main_dttm_col="order_date")
    result_data = _mock_command_result()
    captured_queries: list[dict[str, Any]] = []

    def capture_create(**kwargs):
        captured_queries.extend(kwargs.get("queries", []))
        return MagicMock()

    with (
        patch.object(
            query_dataset_module,
            "resolve_dataset",
            return_value=dataset,
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand.validate",
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand.run",
            return_value=result_data,
        ),
        patch(
            "superset.common.query_context_factory.QueryContextFactory.create",
            side_effect=capture_create,
        ),
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "query_dataset",
                {
                    "request": {
                        "dataset_id": 1,
                        "metrics": ["count"],
                        "time_range": "Last 7 days",
                    }
                },
            )

    assert len(captured_queries) == 1
    query_dict = captured_queries[0]
    # Should have TEMPORAL_RANGE filter
    temporal_filters = [f for f in query_dict["filters"] if f["op"] == "TEMPORAL_RANGE"]
    assert len(temporal_filters) == 1
    assert temporal_filters[0]["col"] == "order_date"
    assert temporal_filters[0]["val"] == "Last 7 days"
    # Should set granularity
    assert query_dict["granularity"] == "order_date"
    # applied_filters in response must include the synthesized TEMPORAL_RANGE filter
    data = json.loads(result.content[0].text)
    resp_filters = data["applied_filters"]
    temporal_resp = [f for f in resp_filters if f["op"] == "TEMPORAL_RANGE"]
    assert len(temporal_resp) == 1
    assert temporal_resp[0]["col"] == "order_date"
    assert temporal_resp[0]["val"] == "Last 7 days"


@pytest.mark.asyncio
async def test_query_dataset_time_range_no_temporal_column(mcp_server: FastMCP) -> None:
    """time_range without a temporal column returns error."""
    dataset = _make_dataset(main_dttm_col=None)

    with patch.object(
        query_dataset_module,
        "resolve_dataset",
        return_value=dataset,
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "query_dataset",
                {
                    "request": {
                        "dataset_id": 1,
                        "metrics": ["count"],
                        "time_range": "Last 7 days",
                    }
                },
            )

    data = json.loads(result.content[0].text)
    assert data["error_type"] == "ValidationError"
    assert "temporal column" in data["error"].lower()


@pytest.mark.asyncio
@pytest.mark.parametrize("guest", [False, True], ids=["signed_in", "guest"])
async def test_query_dataset_reversed_time_range(
    mcp_server: FastMCP, guest: bool
) -> None:
    """A reversed explicit time_range (since > until) resolves to a clean
    ValidationError rather than a generic UnexpectedError.

    An explicit ``"<start> : <end>"`` range where start > end passes the
    pydantic-level validate_time_range guard unchanged (by design) and reaches
    the real get_since_until(), which raises
    ``ValueError("From date cannot be larger than to date")``. The tool must
    surface that as an actionable ValidationError, not swallow it into the
    catch-all UnexpectedError arm.
    """
    dataset = _make_dataset(main_dttm_col="order_date")
    reversed_range = "2024-01-01T00:00:00 : 2020-01-01T00:00:00"

    def create_with_real_parser(**kwargs):
        # Exercise the real parser on the reversed range exactly as the query
        # pipeline would, letting its genuine ValueError propagate.
        for query in kwargs.get("queries", []):
            for filt in query.get("filters", []):
                if filt.get("op") == "TEMPORAL_RANGE":
                    get_since_until(time_range=filt["val"])
        return MagicMock()

    notifications: list[str] = []

    async def log_handler(message: Any) -> None:
        """Capture caller-visible notifications."""
        notifications.append(str(message.data))

    with (
        patch(
            "superset.utils.error_sanitization.is_sanitization_required",
            return_value=guest,
        ),
        patch.object(
            query_dataset_module,
            "resolve_dataset",
            return_value=dataset,
        ),
        patch(
            "superset.common.query_context_factory.QueryContextFactory.create",
            side_effect=create_with_real_parser,
        ),
    ):
        async with Client(mcp_server, log_handler=log_handler) as client:
            result = await client.call_tool(
                "query_dataset",
                {
                    "request": {
                        "dataset_id": 1,
                        "metrics": ["count"],
                        "time_range": reversed_range,
                    }
                },
            )

    data = json.loads(result.content[0].text)
    assert data["error_type"] == "ValidationError"
    guidance = "From date cannot be larger than to date"
    if guest:
        assert str(GENERIC_ERROR_MESSAGE) in data["error"]
        assert guidance not in data["error"]
        assert all(guidance not in text for text in notifications)
    else:
        assert guidance in data["error"]
        assert any(guidance in text for text in notifications)


@pytest.mark.asyncio
@pytest.mark.parametrize("guest", [False, True], ids=["signed_in", "guest"])
@pytest.mark.parametrize(
    ("time_range", "guidance"),
    [
        ("foo : bar", "Cannot parse time string [foo"),
        ("3 days : now", "Time string is ambiguous"),
        ("Last 3000 years : today", "Date arithmetic out of range"),
    ],
    ids=["unparsable", "ambiguous", "out_of_range"],
)
async def test_query_dataset_unparsable_time_range(
    mcp_server: FastMCP, guest: bool, time_range: str, guidance: str
) -> None:
    """An explicit range the parser cannot read is a ValidationError with the
    parser's text for a signed-in user, not an internal error.

    The ranges carry the separator, so the request guard leaves them to the
    parser, which raises ``TimeRangeParseFailError``,
    ``TimeRangeAmbiguousError`` or ``DateArithmeticOutOfRangeError``.
    The client is also notified, as for the request guard's ValueError.
    """
    dataset: Any = _make_dataset(main_dttm_col="order_date")
    notifications: list[str] = []

    async def log_handler(message: Any) -> None:
        notifications.append(str(message.data))

    def create_with_real_parser(**kwargs: Any) -> MagicMock:
        for query in kwargs.get("queries", []):
            for filt in query.get("filters", []):
                if filt.get("op") == "TEMPORAL_RANGE":
                    get_since_until(time_range=filt["val"])
        return MagicMock()

    with (
        patch(
            "superset.utils.error_sanitization.is_sanitization_required",
            return_value=guest,
        ),
        patch.object(
            query_dataset_module,
            "resolve_dataset",
            return_value=dataset,
        ),
        patch(
            "superset.common.query_context_factory.QueryContextFactory.create",
            side_effect=create_with_real_parser,
        ),
    ):
        async with Client(mcp_server, log_handler=log_handler) as client:
            result: Any = await client.call_tool(
                "query_dataset",
                {
                    "request": {
                        "dataset_id": 1,
                        "metrics": ["count"],
                        "time_range": time_range,
                    }
                },
            )

    data: dict[str, Any] = json.loads(result.content[0].text)
    assert data["error_type"] == "ValidationError"
    assert any(data["error"] in text for text in notifications)
    if guest:
        assert str(GENERIC_ERROR_MESSAGE) in data["error"]
        assert guidance not in data["error"]
    else:
        assert guidance in data["error"]


_QUERY_LEAK_MARKER = "password=hunter2 host=db.internal"
_SANITIZATION_REQUIRED = "superset.utils.error_sanitization.is_sanitization_required"


async def _query_failing_with(
    mcp_server: FastMCP, exception: Exception, guest: bool
) -> tuple[dict[str, Any], str, list[str]]:
    """Run query_dataset with execution raising ``exception``; return the
    parsed response, its raw text and the ctx notifications."""
    notifications: list[str] = []

    async def log_handler(log_message: Any) -> None:
        notifications.append(str(log_message.data))

    with (
        patch.object(
            query_dataset_module, "resolve_dataset", return_value=_make_dataset()
        ),
        patch.object(
            query_dataset_module, "execute_tabular_query", side_effect=exception
        ),
        patch(_SANITIZATION_REQUIRED, return_value=guest),
    ):
        async with Client(mcp_server, log_handler=log_handler) as client:
            result = await client.call_tool(
                "query_dataset",
                {"request": {"dataset_id": 1, "metrics": ["count"]}},
            )

    text = result.content[0].text
    return json.loads(text), text, notifications


@pytest.mark.asyncio
@pytest.mark.parametrize("guest", [False, True], ids=["signed_in", "guest"])
@pytest.mark.parametrize(
    "exception, error_type, summary",
    [
        (
            ChartDataQueryFailedError(
                f'column "x" does not exist {_QUERY_LEAK_MARKER}'
            ),
            "QueryError",
            "Query execution failed",
        ),
        (
            CommandException(_QUERY_LEAK_MARKER),
            "QueryError",
            "Query execution failed",
        ),
        (
            SupersetException(_QUERY_LEAK_MARKER),
            "QueryError",
            "Query execution failed",
        ),
    ],
    ids=["chart_data_query_failed", "command", "superset"],
)
async def test_query_dataset_superset_error_text_for_principal(
    mcp_server: FastMCP,
    exception: Exception,
    error_type: str,
    summary: str,
    guest: bool,
) -> None:
    """A Superset exception's message (the engine error for a failed query)
    reaches a signed-in user, who needs it to fix the query. An embedded guest
    gets the generic message in the response and every notification."""
    data, text, notifications = await _query_failing_with(mcp_server, exception, guest)

    assert data["error_type"] == error_type
    assert data["error"].startswith(f"{summary}: ")
    assert notifications
    if guest:
        assert data["error"].startswith(f"{summary}: {GENERIC_ERROR_MESSAGE}")
        assert _QUERY_LEAK_MARKER not in text
        assert all(_QUERY_LEAK_MARKER not in n for n in notifications)
        assert any(str(GENERIC_ERROR_MESSAGE) in n for n in notifications)
    else:
        assert _QUERY_LEAK_MARKER in data["error"]
        assert any(_QUERY_LEAK_MARKER in n for n in notifications)


@pytest.mark.asyncio
@pytest.mark.parametrize("guest", [False, True], ids=["signed_in", "guest"])
@pytest.mark.parametrize(
    "exception, error_type, summary, reason",
    [
        (
            OAuth2Error(_QUERY_LEAK_MARKER),
            "OAuth2Error",
            "OAuth2 authentication error",
            "Something went wrong while doing OAuth2",
        ),
        (
            OperationalError("SELECT 1", {}, Exception(_QUERY_LEAK_MARKER)),
            "DatabaseError",
            "Database error",
            "A database error occurred.",
        ),
        (
            ValueError(_QUERY_LEAK_MARKER),
            "ValidationError",
            "The query request was rejected",
            "An unexpected error occurred.",
        ),
    ],
    ids=["oauth2", "sqlalchemy", "value_error"],
)
async def test_query_dataset_failure_text_not_sent(
    mcp_server: FastMCP,
    exception: Exception,
    error_type: str,
    summary: str,
    reason: str,
    guest: bool,
) -> None:
    """Driver, SQLAlchemy and provider text stays in the server log for every
    principal; OAuth2Error keeps its upstream detail out of its message."""
    data, text, notifications = await _query_failing_with(mcp_server, exception, guest)

    assert data["error_type"] == error_type
    assert data["error"].startswith(summary)
    if not guest:
        assert f": {reason}" in data["error"]
    assert _QUERY_LEAK_MARKER not in text
    assert notifications
    assert all(_QUERY_LEAK_MARKER not in n for n in notifications)


@pytest.mark.asyncio
async def test_query_dataset_reversed_extra_temporal_filter(
    mcp_server: FastMCP,
) -> None:
    """The limits read a reversed extra temporal filter as a query error;
    the tool still answers a ValidationError with the parser's message."""
    from superset.time_range_limits.enforcement import _filter_range

    dataset = _make_dataset(main_dttm_col="order_date")
    reversed_range = "2024-01-01T00:00:00 : 2020-01-01T00:00:00"

    def create_with_limit_parser(**kwargs):
        for query in kwargs.get("queries", []):
            for filt in query.get("filters", []):
                if filt.get("op") == "TEMPORAL_RANGE":
                    _filter_range(filt["val"], query)
        return MagicMock()

    with (
        patch.object(
            query_dataset_module,
            "resolve_dataset",
            return_value=dataset,
        ),
        patch(
            "superset.common.query_context_factory.QueryContextFactory.create",
            side_effect=create_with_limit_parser,
        ),
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "query_dataset",
                {
                    "request": {
                        "dataset_id": 1,
                        "metrics": ["count"],
                        "time_range": reversed_range,
                    }
                },
            )

    data = json.loads(result.content[0].text)
    assert data["error_type"] == "ValidationError"
    assert "From date cannot be larger than to date" in data["error"]


async def _query_with_side_effect(
    mcp_server: FastMCP, side_effect: Any
) -> dict[str, Any]:
    with (
        patch.object(
            query_dataset_module,
            "resolve_dataset",
            return_value=_make_dataset(main_dttm_col="order_date"),
        ),
        patch(
            "superset.common.query_context_factory.QueryContextFactory.create",
            side_effect=side_effect,
        ),
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "query_dataset",
                {"request": {"dataset_id": 1, "metrics": ["count"]}},
            )
    return json.loads(result.content[0].text)


@pytest.mark.asyncio
async def test_query_dataset_other_query_object_error_is_a_query_error(
    mcp_server: FastMCP,
) -> None:
    from superset.exceptions import QueryObjectValidationError

    data = await _query_with_side_effect(
        mcp_server, QueryObjectValidationError("Columns missing in dataset: nope")
    )

    assert data["error_type"] == "QueryError"
    assert "Columns missing in dataset: nope" in data["error"]


@pytest.mark.asyncio
async def test_query_dataset_unparsable_filter_range_message_is_bounded(
    mcp_server: FastMCP,
) -> None:
    from superset.time_range_limits.enforcement import _filter_range

    def limit_parse(*args: Any, **kwargs: Any) -> None:
        with patch(
            "superset.time_range_limits.enforcement.get_since_until_from_time_range",
            side_effect=ValueError("x" * 5000),
        ):
            _filter_range("2024-01-01 : 2020-01-01", {})

    data = await _query_with_side_effect(mcp_server, limit_parse)

    assert data["error_type"] == "ValidationError"
    assert 0 < len(data["error"]) < 1000


@pytest.mark.asyncio
async def test_query_dataset_with_filters(mcp_server: FastMCP) -> None:
    """User-provided filters are passed through to the query."""
    dataset = _make_dataset()
    result_data = _mock_command_result()
    captured_queries: list[dict[str, Any]] = []

    def capture_create(**kwargs):
        captured_queries.extend(kwargs.get("queries", []))
        return MagicMock()

    with (
        patch.object(
            query_dataset_module,
            "resolve_dataset",
            return_value=dataset,
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand.validate",
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand.run",
            return_value=result_data,
        ),
        patch(
            "superset.common.query_context_factory.QueryContextFactory.create",
            side_effect=capture_create,
        ),
    ):
        async with Client(mcp_server) as client:
            await client.call_tool(
                "query_dataset",
                {
                    "request": {
                        "dataset_id": 1,
                        "metrics": ["count"],
                        "filters": [
                            {"col": "category", "op": "==", "val": "Electronics"}
                        ],
                    }
                },
            )

    assert len(captured_queries) == 1
    filters = captured_queries[0]["filters"]
    assert len(filters) == 1
    assert filters[0]["col"] == "category"
    assert filters[0]["op"] == "=="
    assert filters[0]["val"] == "Electronics"


@pytest.mark.asyncio
async def test_query_dataset_empty_results(mcp_server: FastMCP) -> None:
    """Query that returns no data gives a response with row_count=0."""
    dataset = _make_dataset()
    empty_result = chart_data_command_result(rows=[], columns=[])

    with (
        patch.object(
            query_dataset_module,
            "resolve_dataset",
            return_value=dataset,
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand.validate",
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand.run",
            return_value=empty_result,
        ),
        patch(
            "superset.common.query_context_factory.QueryContextFactory.create",
            return_value=MagicMock(),
        ),
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "query_dataset",
                {
                    "request": {
                        "dataset_id": 1,
                        "metrics": ["count"],
                    }
                },
            )

    data = json.loads(result.content[0].text)
    assert data["row_count"] == 0
    assert data["data"] == []
    assert "no data" in data["summary"].lower()


@pytest.mark.asyncio
async def test_query_dataset_by_uuid(mcp_server: FastMCP) -> None:
    """UUID-based lookup works."""
    dataset = _make_dataset()
    result_data = _mock_command_result()

    with (
        patch.object(
            query_dataset_module,
            "resolve_dataset",
            return_value=dataset,
        ) as mock_resolve,
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand.validate",
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand.run",
            return_value=result_data,
        ),
        patch(
            "superset.common.query_context_factory.QueryContextFactory.create",
            return_value=MagicMock(),
        ),
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "query_dataset",
                {
                    "request": {
                        "dataset_id": "a1b2c3d4-5678-90ab-cdef-1234567890ab",
                        "metrics": ["count"],
                    }
                },
            )

    # Verify the resolve function was called with the UUID
    mock_resolve.assert_called_once()
    call_args = mock_resolve.call_args
    assert call_args[0][0] == "a1b2c3d4-5678-90ab-cdef-1234567890ab"

    data = json.loads(result.content[0].text)
    assert data["dataset_id"] == 1


@pytest.mark.asyncio
async def test_query_dataset_permission_denied(mcp_server: FastMCP) -> None:
    """Permission denied from ChartDataCommand.validate() returns error."""
    from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
    from superset.exceptions import SupersetSecurityException

    dataset = _make_dataset()

    with (
        patch.object(
            query_dataset_module,
            "resolve_dataset",
            return_value=dataset,
        ),
        patch(
            "superset.common.query_context_factory.QueryContextFactory.create",
            return_value=MagicMock(),
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand.validate",
            side_effect=SupersetSecurityException(
                SupersetError(
                    message="Access denied",
                    error_type=SupersetErrorType.DATASOURCE_SECURITY_ACCESS_ERROR,
                    level=ErrorLevel.WARNING,
                )
            ),
        ),
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "query_dataset",
                {
                    "request": {
                        "dataset_id": 1,
                        "metrics": ["count"],
                    }
                },
            )

    data = json.loads(result.content[0].text)
    assert data["error_type"] == "QueryError"


@pytest.mark.asyncio
async def test_query_dataset_order_by_valid(mcp_server: FastMCP) -> None:
    """order_by with valid column/metric names passes through."""
    dataset = _make_dataset()
    result_data = _mock_command_result()
    captured_queries: list[dict[str, Any]] = []

    def capture_create(**kwargs):
        captured_queries.extend(kwargs.get("queries", []))
        return MagicMock()

    with (
        patch.object(
            query_dataset_module,
            "resolve_dataset",
            return_value=dataset,
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand.validate",
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand.run",
            return_value=result_data,
        ),
        patch(
            "superset.common.query_context_factory.QueryContextFactory.create",
            side_effect=capture_create,
        ),
    ):
        async with Client(mcp_server) as client:
            await client.call_tool(
                "query_dataset",
                {
                    "request": {
                        "dataset_id": 1,
                        "metrics": ["count"],
                        "columns": ["category"],
                        "order_by": ["count"],
                        "order_desc": True,
                    }
                },
            )

    assert len(captured_queries) == 1
    orderby = captured_queries[0].get("orderby", [])
    assert len(orderby) == 1
    assert orderby[0][0] == "count"
    # order_desc=True -> ascending=False
    assert orderby[0][1] is False


@pytest.mark.asyncio
async def test_query_dataset_order_by_invalid(mcp_server: FastMCP) -> None:
    """order_by with an unknown name returns validation error."""
    dataset = _make_dataset()

    with patch.object(
        query_dataset_module,
        "resolve_dataset",
        return_value=dataset,
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "query_dataset",
                {
                    "request": {
                        "dataset_id": 1,
                        "metrics": ["count"],
                        "order_by": ["nonexistent"],
                    }
                },
            )

    data = json.loads(result.content[0].text)
    assert data["error_type"] == "ValidationError"
    assert "nonexistent" in data["error"]


@pytest.mark.asyncio
async def test_query_dataset_time_column_override(mcp_server: FastMCP) -> None:
    """Explicit time_column overrides dataset main_dttm_col."""
    dataset = _make_dataset(main_dttm_col="order_date")
    result_data = _mock_command_result()
    captured_queries: list[dict[str, Any]] = []

    def capture_create(**kwargs):
        captured_queries.extend(kwargs.get("queries", []))
        return MagicMock()

    with (
        patch.object(
            query_dataset_module,
            "resolve_dataset",
            return_value=dataset,
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand.validate",
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand.run",
            return_value=result_data,
        ),
        patch(
            "superset.common.query_context_factory.QueryContextFactory.create",
            side_effect=capture_create,
        ),
    ):
        async with Client(mcp_server) as client:
            await client.call_tool(
                "query_dataset",
                {
                    "request": {
                        "dataset_id": 1,
                        "metrics": ["count"],
                        "time_range": "Last 30 days",
                        "time_column": "order_date",
                    }
                },
            )

    assert len(captured_queries) == 1
    query_dict = captured_queries[0]
    assert query_dict["granularity"] == "order_date"
    temporal_filters = [f for f in query_dict["filters"] if f["op"] == "TEMPORAL_RANGE"]
    assert temporal_filters[0]["col"] == "order_date"


@pytest.mark.asyncio
async def test_query_dataset_non_dttm_time_column_warns(mcp_server: FastMCP) -> None:
    """Using a non-datetime column for time_range produces a warning."""
    dataset = _make_dataset(main_dttm_col=None)
    result_data = _mock_command_result()

    with (
        patch.object(
            query_dataset_module,
            "resolve_dataset",
            return_value=dataset,
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand.validate",
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand.run",
            return_value=result_data,
        ),
        patch(
            "superset.common.query_context_factory.QueryContextFactory.create",
            return_value=MagicMock(),
        ),
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "query_dataset",
                {
                    "request": {
                        "dataset_id": 1,
                        "metrics": ["count"],
                        "time_range": "Last 7 days",
                        "time_column": "category",
                    }
                },
            )

    data = json.loads(result.content[0].text)
    assert len(data["warnings"]) > 0
    assert "not marked as a datetime" in data["warnings"][0]


@pytest.mark.asyncio
async def test_query_dataset_invalid_filter_column(mcp_server: FastMCP) -> None:
    """Filter on a column that doesn't exist returns validation error."""
    dataset = _make_dataset()

    with patch.object(
        query_dataset_module,
        "resolve_dataset",
        return_value=dataset,
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "query_dataset",
                {
                    "request": {
                        "dataset_id": 1,
                        "metrics": ["count"],
                        "filters": [
                            {
                                "col": "nonexistent",
                                "op": "==",
                                "val": "test",
                            }
                        ],
                    }
                },
            )

    data = json.loads(result.content[0].text)
    assert data["error_type"] == "ValidationError"
    assert "nonexistent" in data["error"]


@pytest.mark.asyncio
async def test_query_dataset_metadata_access_denied_no_suggestions(
    mcp_server: FastMCP,
) -> None:
    """Users without data-model metadata access cannot probe column/metric names.

    The privacy gate must fire before the validation step that returns close-match
    suggestions, so restricted users cannot enumerate schema details via typos.
    """
    dataset = _make_dataset()

    with (
        patch.object(
            query_dataset_module,
            "resolve_dataset",
            return_value=dataset,
        ),
        patch.object(
            query_dataset_module,
            "user_can_view_data_model_metadata",
            return_value=False,
        ),
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "query_dataset",
                {
                    "request": {
                        "dataset_id": 1,
                        # Typo that would normally trigger close-match suggestions
                        "metrics": ["countt"],
                    }
                },
            )

    data = json.loads(result.content[0].text)
    # Must be denied before returning any schema suggestions
    assert data["error_type"] == "DataModelMetadataRestricted"
    # Must NOT contain column/metric name suggestions
    assert "countt" not in data.get("error", "")
    assert "count" not in data.get("error", "")


@pytest.mark.asyncio
async def test_query_dataset_metadata_access_denied_nonexistent_dataset(
    mcp_server: FastMCP,
) -> None:
    """Metadata-restricted users must not be able to probe dataset existence.

    The privacy gate fires before the DAO lookup, so a restricted caller
    always receives DataModelMetadataRestricted — never NotFound — regardless
    of whether the requested dataset ID exists.
    """
    with patch.object(
        query_dataset_module,
        "user_can_view_data_model_metadata",
        return_value=False,
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "query_dataset",
                {
                    "request": {
                        # Use a dataset_id that does not exist
                        "dataset_id": 999999,
                        "metrics": ["count"],
                    }
                },
            )

    data = json.loads(result.content[0].text)
    # Must receive restricted error, not a NotFound that leaks existence
    assert data["error_type"] == "DataModelMetadataRestricted"
    assert data["error_type"] != "NotFound"


@pytest.mark.asyncio
async def test_query_dataset_registered_tool_requires_metadata_access(
    mcp_server: FastMCP,
) -> None:
    """The tool object FastMCP actually registers carries the data-model
    metadata marker, so ``is_tool_visible_to_current_user`` can hide it from
    restricted users at ``tools/list`` time — matching list_datasets and
    get_dataset_info.
    """
    tool = await mcp_server.get_tool("query_dataset")
    assert tool is not None
    assert tool_requires_data_model_metadata_access(tool.fn) is True


@pytest.mark.asyncio
async def test_query_dataset_hidden_from_tools_list_when_metadata_restricted(
    mcp_server: FastMCP, app: Any
) -> None:
    """query_dataset is hidden from tools/list for metadata-restricted users,
    mirroring list_datasets and get_dataset_info.
    """
    from flask import g

    tool = await mcp_server.get_tool("query_dataset")
    assert tool is not None

    app.config["MCP_RBAC_ENABLED"] = True
    try:
        with app.app_context():
            g.user = Mock(username="restricted-user")

            with (
                patch(
                    "superset.mcp_service.auth.security_manager.can_access",
                    return_value=True,
                ),
                patch(
                    "superset.mcp_service.privacy.user_can_view_data_model_metadata",
                    return_value=False,
                ),
            ):
                assert is_tool_visible_to_current_user(tool) is False

            with (
                patch(
                    "superset.mcp_service.auth.security_manager.can_access",
                    return_value=True,
                ),
                patch(
                    "superset.mcp_service.privacy.user_can_view_data_model_metadata",
                    return_value=True,
                ),
            ):
                assert is_tool_visible_to_current_user(tool) is True
    finally:
        app.config.pop("MCP_RBAC_ENABLED", None)


class TestQueryDatasetBracketShorthandNormalization:
    """QueryDatasetRequest normalizes bracket-shorthand time ranges.

    LLM clients sometimes pass values like '[year]' or '[quarter]' after
    seeing grain tokens in dashboard filter contexts.  Passed through
    unnormalized, these separator-less tokens match none of
    get_since_until()'s recognized prefixes and silently resolve to an
    unbounded range (matching the whole table) instead of raising an
    error.  The schema validator maps day-and-up units ('[day]' through
    '[year]') to the canonical 'Last <unit>' form, and sub-day units
    ('[second]'/'[minute]'/'[hour]') to an explicit DATEADD/DATETIME
    expression, so get_since_until() resolves them to an actual bounded
    range.
    """

    def test_year_bracket_normalized(self) -> None:
        from superset.mcp_service.dataset.schemas import QueryDatasetRequest

        req = QueryDatasetRequest.model_validate(
            {"dataset_id": 1, "metrics": ["count"], "time_range": "[year]"}
        )
        assert req.time_range == "Last year"

    def test_quarter_bracket_normalized(self) -> None:
        from superset.mcp_service.dataset.schemas import QueryDatasetRequest

        req = QueryDatasetRequest.model_validate(
            {"dataset_id": 1, "metrics": ["count"], "time_range": "[quarter]"}
        )
        assert req.time_range == "Last quarter"

    def test_month_bracket_normalized(self) -> None:
        from superset.mcp_service.dataset.schemas import QueryDatasetRequest

        req = QueryDatasetRequest.model_validate(
            {"dataset_id": 1, "metrics": ["count"], "time_range": "[month]"}
        )
        assert req.time_range == "Last month"

    def test_week_bracket_normalized(self) -> None:
        from superset.mcp_service.dataset.schemas import QueryDatasetRequest

        req = QueryDatasetRequest.model_validate(
            {"dataset_id": 1, "metrics": ["count"], "time_range": "[week]"}
        )
        assert req.time_range == "Last week"

    def test_day_bracket_normalized(self) -> None:
        from superset.mcp_service.dataset.schemas import QueryDatasetRequest

        req = QueryDatasetRequest.model_validate(
            {"dataset_id": 1, "metrics": ["count"], "time_range": "[day]"}
        )
        assert req.time_range == "Last day"

    def test_hour_bracket_normalized(self) -> None:
        """'[hour]' maps to an explicit DATEADD/DATETIME expression.

        A bare 'Last hour' can't be used as-is: get_since_until() resolves
        its since-expression against 'now' but its default until-expression
        against 'today' (midnight), so since ends up after until and raises
        a "From date cannot be larger than to date" error. The validator
        applies the same rewrite to both spellings -- see
        test_bare_sub_day_last_normalized below.
        """
        from superset.mcp_service.dataset.schemas import QueryDatasetRequest

        req = QueryDatasetRequest.model_validate(
            {"dataset_id": 1, "metrics": ["count"], "time_range": "[hour]"}
        )
        assert req.time_range == "DATEADD(DATETIME('now'), -1, HOUR) : DATETIME('now')"

    def test_minute_bracket_normalized(self) -> None:
        from superset.mcp_service.dataset.schemas import QueryDatasetRequest

        req = QueryDatasetRequest.model_validate(
            {"dataset_id": 1, "metrics": ["count"], "time_range": "[minute]"}
        )
        assert (
            req.time_range == "DATEADD(DATETIME('now'), -1, MINUTE) : DATETIME('now')"
        )

    def test_second_bracket_normalized(self) -> None:
        from superset.mcp_service.dataset.schemas import QueryDatasetRequest

        req = QueryDatasetRequest.model_validate(
            {"dataset_id": 1, "metrics": ["count"], "time_range": "[second]"}
        )
        assert (
            req.time_range == "DATEADD(DATETIME('now'), -1, SECOND) : DATETIME('now')"
        )

    @pytest.mark.parametrize(
        "value,expected",
        [
            ("Last hour", "DATEADD(DATETIME('now'), -1, HOUR) : DATETIME('now')"),
            (
                "Last 15 minutes",
                "DATEADD(DATETIME('now'), -15, MINUTE) : DATETIME('now')",
            ),
            (
                "Last 30 seconds",
                "DATEADD(DATETIME('now'), -30, SECOND) : DATETIME('now')",
            ),
        ],
    )
    def test_bare_sub_day_last_normalized(self, value: str, expected: str) -> None:
        """Sub-day 'Last ...' gets the same rewrite as its bracket form.

        Without it these reach get_since_until() as-is and raise "From date
        cannot be larger than to date" from deep in the query path, rather
        than being resolved to the range the caller asked for.
        """
        from superset.mcp_service.dataset.schemas import QueryDatasetRequest

        req = QueryDatasetRequest.model_validate(
            {"dataset_id": 1, "metrics": ["count"], "time_range": value}
        )
        assert req.time_range == expected

    def test_bracket_uppercase_normalized(self) -> None:
        from superset.mcp_service.dataset.schemas import QueryDatasetRequest

        req = QueryDatasetRequest.model_validate(
            {"dataset_id": 1, "metrics": ["count"], "time_range": "[YEAR]"}
        )
        assert req.time_range == "Last year"

    def test_bracket_with_whitespace_normalized(self) -> None:
        from superset.mcp_service.dataset.schemas import QueryDatasetRequest

        req = QueryDatasetRequest.model_validate(
            {"dataset_id": 1, "metrics": ["count"], "time_range": "  [year]  "}
        )
        assert req.time_range == "Last year"

    def test_valid_superset_range_unchanged(self) -> None:
        from superset.mcp_service.dataset.schemas import QueryDatasetRequest

        req = QueryDatasetRequest.model_validate(
            {"dataset_id": 1, "metrics": ["count"], "time_range": "Last 7 days"}
        )
        assert req.time_range == "Last 7 days"

    def test_iso_range_unchanged(self) -> None:
        from superset.mcp_service.dataset.schemas import QueryDatasetRequest

        req = QueryDatasetRequest.model_validate(
            {
                "dataset_id": 1,
                "metrics": ["count"],
                "time_range": "2024-01-01 : 2024-12-31",
            }
        )
        assert req.time_range == "2024-01-01 : 2024-12-31"

    def test_non_bracket_value_is_stripped(self) -> None:
        """Non-bracket values must be trimmed too, not just the lookup key.

        Otherwise leading/trailing whitespace around an otherwise valid
        relative range (e.g. from an LLM) would propagate to
        get_since_until() and could cause avoidable parse failures.
        """
        from superset.mcp_service.dataset.schemas import QueryDatasetRequest

        req = QueryDatasetRequest.model_validate(
            {"dataset_id": 1, "metrics": ["count"], "time_range": "  Last 7 days  "}
        )
        assert req.time_range == "Last 7 days"

    def test_time_range_field_description_examples_are_parseable(self) -> None:
        """Every relative shorthand named in the time_range field description
        must actually resolve to a bounded range via get_since_until().

        Regression guard: the description previously named 'this week' as
        an example, but that value has no ' : ' separator and matches none
        of get_since_until()'s recognized prefixes, so it silently resolved
        to an unbounded range (matching the whole table) instead of the
        current period. 'Current week' is the working equivalent.
        """
        from superset.mcp_service.dataset.schemas import QueryDatasetRequest

        description = QueryDatasetRequest.model_fields["time_range"].description or ""
        for example in [
            "Last 7 days",
            "Last month",
            "Last year",
            "Last quarter",
            "Current week",
            "previous calendar year",
        ]:
            assert f"'{example}'" in description, (
                f"{example!r} missing from time_range field description"
            )
            since, until = get_since_until(time_range=example)
            assert since is not None, f"{example!r} did not resolve to a bounded range"
            assert until is not None
            assert since < until

    def test_none_unchanged(self) -> None:
        from superset.mcp_service.dataset.schemas import QueryDatasetRequest

        req = QueryDatasetRequest.model_validate(
            {"dataset_id": 1, "metrics": ["count"], "time_range": None}
        )
        assert req.time_range is None


class TestQueryDatasetTimeRangeValidation:
    """QueryDatasetRequest.time_range rejects values get_since_until()
    would otherwise silently resolve to an unbounded, full-table range.

    See the shared validator in
    superset.mcp_service.common.time_range_validation. Complements
    TestQueryDatasetBracketShorthandNormalization above, which only
    covers the eight recognized bracket tokens -- this class covers the
    open class of previously-silent, non-bracket values the shared
    validator now rejects.
    """

    @pytest.mark.parametrize(
        "bad_value",
        ["banana", "this week", "this month", "last week", "yesterday", "[decade]"],
    )
    def test_previously_silent_values_now_raise(self, bad_value: str) -> None:
        """These values used to silently return an unfiltered, full-table
        result (empty warnings, success: true). They must now raise a
        ValidationError instead."""
        from pydantic import ValidationError

        from superset.mcp_service.dataset.schemas import QueryDatasetRequest

        with pytest.raises(ValidationError, match="Unrecognized time_range"):
            QueryDatasetRequest.model_validate(
                {"dataset_id": 1, "metrics": ["count"], "time_range": bad_value}
            )


class TestQueryDatasetTemporalRangeFilterValidation:
    """A TEMPORAL_RANGE spelled out longhand in `filters` gets the same
    validation as the dedicated `time_range` field.

    query_dataset forwards request.filters into the query verbatim, and
    TEMPORAL_RANGE values resolve through get_since_until() just like
    time_range does -- so validating only time_range would leave the
    identical silent full-table match reachable through this field.
    """

    @staticmethod
    def _request(val: Any) -> dict[str, Any]:
        return {
            "dataset_id": 1,
            "metrics": ["count"],
            "filters": [{"col": "ts", "op": "TEMPORAL_RANGE", "val": val}],
        }

    @pytest.mark.parametrize(
        "bad_value",
        ["banana", "this month", "last week", "[decade]", "Last nonsense"],
    )
    def test_malformed_temporal_range_filter_rejected(self, bad_value: str) -> None:
        from pydantic import ValidationError

        from superset.mcp_service.dataset.schemas import QueryDatasetRequest

        with pytest.raises(ValidationError, match="Unrecognized time_range"):
            QueryDatasetRequest.model_validate(self._request(bad_value))

    def test_temporal_range_filter_normalizes_like_time_range(self) -> None:
        from superset.mcp_service.dataset.schemas import QueryDatasetRequest

        req = QueryDatasetRequest.model_validate(self._request("Last hour"))
        assert req.filters[0].val == (
            "DATEADD(DATETIME('now'), -1, HOUR) : DATETIME('now')"
        )

    @pytest.mark.parametrize("good_value", ["Last 7 days", "2024-01-01 : 2024-12-31"])
    def test_valid_temporal_range_filter_unchanged(self, good_value: str) -> None:
        from superset.mcp_service.dataset.schemas import QueryDatasetRequest

        req = QueryDatasetRequest.model_validate(self._request(good_value))
        assert req.filters[0].val == good_value

    def test_non_temporal_operator_value_untouched(self) -> None:
        """Only TEMPORAL_RANGE goes through the time grammar -- 'banana' is
        a perfectly good value to compare a text column against."""
        from superset.mcp_service.dataset.schemas import QueryDatasetRequest

        req = QueryDatasetRequest.model_validate(
            {
                "dataset_id": 1,
                "metrics": ["count"],
                "filters": [{"col": "fruit", "op": "==", "val": "banana"}],
            }
        )
        assert req.filters[0].val == "banana"

    def test_non_string_temporal_value_left_to_downstream(self) -> None:
        """A non-string val isn't a time_range expression at all; the time
        grammar has nothing to say about it."""
        from superset.mcp_service.dataset.schemas import QueryDatasetRequest

        req = QueryDatasetRequest.model_validate(self._request(None))
        assert req.filters[0].val is None


@pytest.mark.asyncio
async def test_query_dataset_bracket_year_resolves_without_parse_error(
    mcp_server: FastMCP,
) -> None:
    """'[year]' as time_range must resolve to a bounded range.

    Regression test: LLM clients passing '[year]' verbatim reach
    get_since_until(time_range="[year]") unnormalized. That string contains
    no ' : ' separator and matches none of get_since_until()'s recognized
    prefixes, so it falls through to the unbounded default -- (None, today)
    -- silently matching the entire table rather than raising an error.
    The schema validator now maps '[year]' to 'Last year' before the query
    context is built, so the range is actually bounded.
    """
    dataset = _make_dataset(main_dttm_col="order_date")
    result_data = _mock_command_result()
    captured_queries: list[dict[str, Any]] = []

    def capture_create(**kwargs):
        captured_queries.extend(kwargs.get("queries", []))
        return MagicMock()

    with (
        patch.object(
            query_dataset_module,
            "resolve_dataset",
            return_value=dataset,
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand.validate",
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand.run",
            return_value=result_data,
        ),
        patch(
            "superset.common.query_context_factory.QueryContextFactory.create",
            side_effect=capture_create,
        ),
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "query_dataset",
                {
                    "request": {
                        "dataset_id": 1,
                        "metrics": ["count"],
                        "time_range": "[year]",
                    }
                },
            )

    data = json.loads(result.content[0].text)
    # Must succeed (no error_type) and forward the normalized value
    assert "error_type" not in data or data.get("error_type") is None
    assert len(captured_queries) == 1
    temporal_filters = [
        f for f in captured_queries[0]["filters"] if f["op"] == "TEMPORAL_RANGE"
    ]
    assert len(temporal_filters) == 1
    assert temporal_filters[0]["val"] == "Last year"
    # Exercise the real parser (not mocked above) to prove the normalized
    # value is actually parseable, not just forwarded unchanged.
    since, until = get_since_until(time_range=temporal_filters[0]["val"])
    assert since is not None
    assert until is not None
    assert since < until


@pytest.mark.asyncio
async def test_query_dataset_bracket_hour_resolves_without_parse_error(
    mcp_server: FastMCP,
) -> None:
    """'[hour]' as time_range must resolve to a bounded range.

    Regression test: like '[year]', a raw '[hour]' token has no ' : '
    separator and matches none of get_since_until()'s recognized prefixes,
    so it silently falls through to (None, today) rather than raising an
    error. Unlike the other bracket shorthands, '[hour]' also can't simply
    normalize to 'Last hour': get_since_until() resolves that expression's
    since-clause against 'now' but its until-clause against 'today'
    (midnight), which raises "From date cannot be larger than to date" for
    any sub-day unit. The schema validator instead maps '[hour]' to an
    explicit DATEADD/DATETIME range that resolves both ends against 'now'.
    """
    dataset = _make_dataset(main_dttm_col="order_date")
    result_data = _mock_command_result()
    captured_queries: list[dict[str, Any]] = []

    def capture_create(**kwargs):
        captured_queries.extend(kwargs.get("queries", []))
        return MagicMock()

    with (
        patch.object(
            query_dataset_module,
            "resolve_dataset",
            return_value=dataset,
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand.validate",
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand.run",
            return_value=result_data,
        ),
        patch(
            "superset.common.query_context_factory.QueryContextFactory.create",
            side_effect=capture_create,
        ),
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "query_dataset",
                {
                    "request": {
                        "dataset_id": 1,
                        "metrics": ["count"],
                        "time_range": "[hour]",
                    }
                },
            )

    data = json.loads(result.content[0].text)
    assert "error_type" not in data or data.get("error_type") is None
    assert len(captured_queries) == 1
    temporal_filters = [
        f for f in captured_queries[0]["filters"] if f["op"] == "TEMPORAL_RANGE"
    ]
    assert len(temporal_filters) == 1
    assert (
        temporal_filters[0]["val"]
        == "DATEADD(DATETIME('now'), -1, HOUR) : DATETIME('now')"
    )
    # Exercise the real parser (not mocked above) to prove the normalized
    # value is actually parseable, not just forwarded unchanged.
    since, until = get_since_until(time_range=temporal_filters[0]["val"])
    assert since is not None
    assert until is not None
    assert since < until


@pytest.mark.parametrize(
    ("expression", "expected_start", "expected_end"),
    [
        ("Last month", "2026-06-17T00:00:00", "2026-07-17T00:00:00"),
        ("Last year", "2025-07-17T00:00:00", "2026-07-17T00:00:00"),
        ("previous calendar month", "2026-06-01T00:00:00", "2026-07-01T00:00:00"),
        ("Current year", "2026-01-01T00:00:00", "2027-01-01T00:00:00"),
        ("2025-06-01 : 2025-07-01", "2025-06-01T00:00:00", "2025-07-01T00:00:00"),
        ("No filter", None, None),
    ],
)
@pytest.mark.parametrize("use_filter", [False, True])
@pytest.mark.parametrize("result_kind", ["fresh", "cached", "empty"])
@pytest.mark.asyncio
@pytest.mark.usefixtures("utc_timezone")
async def test_query_dataset_returns_engine_time_bounds(
    mcp_server: FastMCP,
    expression: str,
    expected_start: str | None,
    expected_end: str | None,
    use_filter: bool,
    result_kind: str,
) -> None:
    """Resolve MCP inputs with the real factory and serialize execution bounds."""

    from flask import current_app
    from freezegun import freeze_time

    from superset.common.chart_data import ChartDataResultType
    from superset.common.query_object_factory import QueryObjectFactory
    from superset.mcp_service.chart import query_result as query_result_module

    dataset = _make_dataset(main_dttm_col="order_date")

    def execute(
        datasource_id: int, datasource_type: str, query_dict: dict[str, Any], **_: Any
    ) -> dict[str, Any]:
        """Use production date resolution in place of database execution."""
        factory = QueryObjectFactory(current_app.config, MagicMock())
        query = factory.create(
            parent_result_type=ChartDataResultType.FULL,
            **query_dict,
        )
        payload = _mock_command_result()
        result = payload["queries"][0]

        def plain_datetime(value: datetime | None) -> datetime | None:
            if value is None:
                return None
            # Match the validator's exact datetime type, which freezegun swaps
            # for its own class while the clock is frozen.
            return query_result_module.datetime(
                value.year,
                value.month,
                value.day,
                value.hour,
                value.minute,
                value.second,
                value.microsecond,
                value.tzinfo,
            )

        result.update(
            from_dttm=plain_datetime(query.from_dttm),
            to_dttm=plain_datetime(query.to_dttm),
        )
        result["is_cached"] = result_kind == "cached"
        if result_kind == "empty":
            result.update(data=[], colnames=[], coltypes=[], rowcount=0)
        return payload

    request: dict[str, Any] = {"dataset_id": 1, "metrics": ["count"]}
    if use_filter:
        request["filters"] = [
            {"col": "order_date", "op": "TEMPORAL_RANGE", "val": expression}
        ]
    else:
        request["time_range"] = expression

    # Freeze for the whole request, not temporarily inside the worker: changing
    # a process-wide clock mid-call also changes another thread's deadline clock.
    with (
        freeze_time("2026-07-17 12:34:56", real_asyncio=True),
        patch.object(query_dataset_module, "resolve_dataset", return_value=dataset),
        patch.object(
            query_dataset_module, "execute_tabular_query", side_effect=execute
        ),
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool("query_dataset", {"request": request})

    data = json.loads(result.content[0].text)
    assert data["from_dttm"] == expected_start
    assert data["to_dttm"] == expected_end
    assert data["applied_filters"][0]["val"] == expression.strip()


@pytest.mark.parametrize("empty", [False, True])
@pytest.mark.asyncio
@pytest.mark.usefixtures("utc_timezone")
async def test_query_dataset_reexecutes_across_rollover(
    mcp_server: FastMCP, empty: bool
) -> None:
    """A relative range that rolls over re-executes, so bounds match the rows.

    Sharing one cache entry across the rollover reported the requesting range
    while serving the earlier range's rows.
    """
    from datetime import timedelta

    from flask import current_app
    from flask_caching import Cache
    from freezegun import freeze_time
    from pandas import DataFrame

    from superset.common.chart_data import ChartDataResultType
    from superset.common.query_context_processor import QueryContextProcessor
    from superset.common.query_object import QueryObject
    from superset.common.query_object_factory import QueryObjectFactory
    from superset.constants import CacheRegion
    from superset.models.helpers import QueryResult

    dataset = _make_dataset(main_dttm_col="order_date")
    dataset.column_names = ["count"]
    context = MagicMock(datasource=dataset, force=False)
    processor = QueryContextProcessor(context)
    cache = Cache(current_app, config={"CACHE_TYPE": "SimpleCache"})
    rows = [] if empty else [{"count": 3}]
    source_result = QueryResult(
        df=DataFrame(rows, columns=["count"]),
        query="SELECT COUNT(*) AS count FROM orders",
        duration=timedelta(0),
        applied_filter_columns=["order_date"],
    )
    keys: list[str] = []

    def execute(
        datasource_id: int, datasource_type: str, query_dict: dict[str, Any], **_: Any
    ) -> dict[str, Any]:
        """Acquire through production cache handling; adapt its dataframe payload."""
        query = QueryObjectFactory(current_app.config, MagicMock()).create(
            parent_result_type=ChartDataResultType.FULL, **query_dict
        )
        keys.append(query.cache_key())
        payload = processor.get_df_payload(query)
        frame = payload.pop("df")
        payload.update(
            data=frame.to_dict(orient="records"),
            colnames=list(frame.columns),
            coltypes=[GenericDataType.NUMERIC for _ in frame.columns],
        )
        return {"queries": [payload]}

    with (
        patch.object(query_dataset_module, "resolve_dataset", return_value=dataset),
        patch.object(
            query_dataset_module, "execute_tabular_query", side_effect=execute
        ),
        patch.dict(
            "superset.common.utils.query_cache_manager._cache",
            {CacheRegion.DATA: cache},
        ),
        patch.object(processor, "query_cache_key", side_effect=QueryObject.cache_key),
        patch.object(processor, "get_cache_timeout", return_value=300),
        patch.object(processor, "get_annotation_data", return_value={}),
        patch.object(
            processor, "get_query_result", return_value=source_result
        ) as get_query_result,
    ):
        async with Client(mcp_server) as client:
            request = {
                "request": {
                    "dataset_id": 1,
                    "metrics": ["count"],
                    "time_range": "Last month",
                }
            }
            with freeze_time("2026-07-17 23:59:59"):
                fresh = await client.call_tool("query_dataset", request)
            with freeze_time("2026-07-18 00:00:01"):
                cached = await client.call_tool("query_dataset", request)
                stored = cache.get(keys[0])
                assert stored is not None
                assert "from_dttm" not in stored
                assert "to_dttm" not in stored

    assert get_query_result.call_count == 2
    assert keys[0] != keys[1]
    fresh_data = json.loads(fresh.content[0].text)
    cached_data = json.loads(cached.content[0].text)
    assert fresh_data["data"] == cached_data["data"] == rows
    assert fresh_data["cache_status"]["cache_hit"] is False
    assert cached_data["cache_status"]["cache_hit"] is False
    assert fresh_data["from_dttm"] == "2026-06-17T00:00:00"
    assert fresh_data["to_dttm"] == "2026-07-17T00:00:00"
    assert cached_data["from_dttm"] == "2026-06-18T00:00:00"
    assert cached_data["to_dttm"] == "2026-07-18T00:00:00"
    assert cached_data["performance"]["cache_status"] == (
        "no_data" if empty else "fresh"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "dimensions",
    [
        ["address.city.name"],
        ["event_name"],
        ["address.city.name", "address.postal_code"],
        ["address.city.name", "event_name", "address.postal_code"],
    ],
)
async def test_query_dataset_unregistered_dimension_is_actionable(
    mcp_server: FastMCP, dimensions: list[str]
) -> None:
    """Unregistered struct paths and wrong-dataset names explain how to recover."""
    dataset = _make_dataset(
        table_name="example_events",
        columns=[_make_column("address"), _make_column("channel")],
    )
    with (
        patch.object(query_dataset_module, "resolve_dataset", return_value=dataset),
        patch.object(query_dataset_module, "execute_tabular_query") as execute,
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "query_dataset",
                {
                    "request": {
                        "dataset_id": 1,
                        "metrics": ["count"],
                        "columns": dimensions,
                    }
                },
            )
    data = json.loads(result.content[0].text)
    assert data["error_type"] == "ValidationError"
    for dimension in dimensions:
        assert dimension in data["error"]
    assert "example_events" in data["error"]
    assert "Available columns: address, channel" in data["error"]
    assert "get_dataset_info" in data["error"]
    dotted_dimensions = [name for name in dimensions if "." in name]
    if dotted_dimensions:
        assert "not registered" in data["error"]
        for guidance in (
            "query_dataset requires exact registered column names",
            "registering a parent struct does not expose its nested fields",
            "Refresh the dataset columns",
            "add a calculated column",
            "Use execute_sql",
        ):
            assert data["error"].count(guidance) == 1
    else:
        assert "nested fields" not in data["error"]
    execute.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["sqlite", "bigquery"])
async def test_query_dataset_registered_dotted_groupby(
    mcp_server: FastMCP, engine: str
) -> None:
    """Registered dotted names reach SQL generation without MCP sanitization.

    SQLite treats the dot as part of a literal identifier, not a struct path.
    Splitting every dotted dimension into SQL identifiers would break this case.
    """
    from sqlalchemy.dialects.sqlite import dialect

    from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn
    from superset.models.core import Database

    sql_dialect = (
        pytest.importorskip("sqlalchemy_bigquery").BigQueryDialect()
        if engine == "bigquery"
        else dialect()
    )
    database = Database(
        database_name="test",
        sqlalchemy_uri="bigquery://test-project"
        if engine == "bigquery"
        else "sqlite://",
    )
    mock_engine = MagicMock()
    mock_engine.dialect = sql_dialect
    engine_context = MagicMock()
    engine_context.__enter__.return_value = mock_engine
    dimension = "address.city.name"
    dataset = SqlaTable(
        id=1,
        table_name="example_locations",
        database=database,
        columns=[TableColumn(column_name=dimension, type="TEXT")],
        metrics=[SqlMetric(metric_name="count", expression="COUNT(*)")],
    )
    compiled: list[str] = []

    def compile_query(
        dataset_id: int, datasource_type: str, query: dict[str, Any], **kwargs: Any
    ) -> dict[str, Any]:
        """Exercise the real dataset SQL builder without a warehouse connection."""
        assert query["columns"] == [dimension]
        sqla_query = dataset.get_sqla_query(
            groupby=query["columns"], metrics=query["metrics"], is_timeseries=False
        )
        compiled.append(str(sqla_query.sqla_query.compile(dialect=sql_dialect)))
        return _mock_command_result(
            data=[{dimension: "Sports", "count": 2}], colnames=[dimension, "count"]
        )

    with (
        patch.object(query_dataset_module, "resolve_dataset", return_value=dataset),
        patch.object(database, "get_sqla_engine", return_value=engine_context),
        patch.object(dataset, "get_sqla_row_level_filters", return_value=[]),
        patch.object(
            query_dataset_module, "execute_tabular_query", side_effect=compile_query
        ),
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "query_dataset",
                {
                    "request": {
                        "dataset_id": 1,
                        "metrics": ["count"],
                        "columns": [dimension],
                    }
                },
            )
    data = json.loads(result.content[0].text)
    assert data["data"] == [{dimension: "Sports", "count": 2}]
    assert len(compiled) == 1
    if engine == "bigquery":
        assert "`address`.`city`.`name`" in compiled[0]
        assert "GROUP BY" in compiled[0]
    else:
        assert 'GROUP BY "address.city.name"' in compiled[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("column_count", [0, 12])
async def test_query_dataset_available_columns_preview(
    mcp_server: FastMCP, column_count: int
) -> None:
    """Dimension errors bound the preview and handle datasets without columns."""
    dataset = _make_dataset()
    dataset.columns = [_make_column(f"col_{i:02}") for i in range(column_count)]
    with patch.object(query_dataset_module, "resolve_dataset", return_value=dataset):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "query_dataset",
                {"request": {"dataset_id": 1, "columns": ["missing"]}},
            )
    data = json.loads(result.content[0].text)
    assert data["error_type"] == "ValidationError"
    if column_count:
        assert "col_00" in data["error"]
        assert "col_09" in data["error"]
        assert "col_10" not in data["error"]
        assert "(and 2 more)" in data["error"]
    else:
        assert "Available columns: (none)" in data["error"]
    assert "get_dataset_info with this dataset_id" in data["error"]


@pytest.mark.asyncio
@pytest.mark.parametrize("identifier", [1, "1", "00000000-0000-0000-0000-000000000001"])
@pytest.mark.parametrize("in_scope", [True, False])
async def test_scope_refuses_out_of_scope_query_and_admits_in_scope_one(
    mcp_server: FastMCP,
    identifier: int | str,
    in_scope: bool,
) -> None:
    """The authenticated MCP entry point refuses rather than queries a substitute.

    The in-scope case is what proves the refusal is a decision and not a
    wholesale block: an implementation reading the wrong identifier field would
    refuse both ways and still satisfy the negative case alone.
    """
    dataset_uuid: UUID = UUID("00000000-0000-0000-0000-000000000001")
    dataset: MagicMock = _make_dataset()
    dataset.uuid = dataset_uuid
    scope: frozenset[UUID] = frozenset({dataset_uuid}) if in_scope else frozenset()
    with (
        patch(
            "superset.mcp_service.dataset_scope.get_dataset_scope",
            return_value=scope,
        ),
        patch("superset.daos.dataset.DatasetDAO.find_by_id", return_value=dataset),
        patch.object(query_dataset_module, "execute_tabular_query") as execute,
    ):
        async with Client(mcp_server) as client:
            if in_scope:
                await client.call_tool(
                    "query_dataset",
                    {"request": {"dataset_id": identifier, "metrics": ["count"]}},
                )
            else:
                # The client re-raises the base ToolError across the
                # transport; what matters is that the explanation survives it.
                with pytest.raises(ToolError) as excinfo:
                    await client.call_tool(
                        "query_dataset",
                        {"request": {"dataset_id": identifier, "metrics": ["count"]}},
                    )
                assert OUT_OF_SCOPE_ERROR in str(excinfo.value)
        assert execute.called is in_scope


@pytest.mark.asyncio
async def test_query_dataset_returns_time_range_limit_error(
    mcp_server: FastMCP,
) -> None:
    """A query outside the time range limits keeps its own error type."""
    from superset.time_range_limits.policy import TimeRangeLimitError

    message = "Range can't be longer than 7 days. This one is 30 days."
    dataset = _make_dataset()

    with (
        patch.object(query_dataset_module, "resolve_dataset", return_value=dataset),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand.validate",
            side_effect=TimeRangeLimitError(
                "MAX_SPAN_EXCEEDED", message, {"rule": "max_span"}
            ),
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand.run",
        ) as run,
        patch(
            "superset.common.query_context_factory.QueryContextFactory.create",
            return_value=MagicMock(),
        ),
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "query_dataset",
                {"request": {"dataset_id": 1, "metrics": ["count"]}},
            )

    payload = result.structured_content.get("result", result.structured_content)
    assert payload["error_type"] == "TIME_RANGE_LIMIT_ERROR"
    assert payload["error"] == message
    run.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("storage_format", "filter_"),
    [
        ("%Y%m%d", {"col": "order_date", "op": "==", "val": "20000101"}),
        (
            "%Y-%m-%dT%H:%M:%S.%fZ",
            {"col": "order_date", "op": "==", "val": "2000-01-01T00:00:00.000Z"},
        ),
        (
            "%Y-%m-%dT%H:%M:%S%z",
            {"col": "order_date", "op": "IN", "val": ["2000-01-01T00:00:00+00:00"]},
        ),
        (
            "%Y-%m-%dT%H:%M:%S%z",
            {"col": "order_date", "op": "NOT IN", "val": ["2000-01-01T00:00:00Z"]},
        ),
        ("epoch_s", {"col": "order_date", "op": "==", "val": "946684800"}),
        ("epoch_ms", {"col": "order_date", "op": "==", "val": "946684800000"}),
        (None, {"col": "order_date", "op": "IN", "val": ["2000-01-01", None]}),
        (None, {"col": "order_date", "op": "NOT IN", "val": [None, "2000-01-01"]}),
    ],
)
async def test_query_dataset_storage_format_and_null_membership(
    mcp_server: FastMCP, storage_format: str | None, filter_: dict[str, Any]
) -> None:
    dataset = _make_temporal_dataset()
    if storage_format:
        column = next(c for c in dataset.columns if c.column_name == "order_date")
        column.type = "BIGINT" if storage_format.startswith("epoch_") else "VARCHAR"
        column.python_date_format = storage_format
    await _assert_query_dataset_filter_preserved(mcp_server, dataset, filter_)


async def _assert_query_dataset_filter_preserved(
    mcp_server: FastMCP, dataset: MagicMock, filter_: dict[str, Any]
) -> None:
    """Assert accepted comparators reach the query context without rewriting."""
    captured_queries: list[dict[str, Any]] = []

    def capture_create(**kwargs: Any) -> MagicMock:
        captured_queries.extend(kwargs.get("queries", []))
        return MagicMock()

    with (
        patch.object(query_dataset_module, "resolve_dataset", return_value=dataset),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand.validate",
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand.run",
            return_value=_mock_command_result(),
        ),
        patch(
            "superset.common.query_context_factory.QueryContextFactory.create",
            side_effect=capture_create,
        ),
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "query_dataset",
                {
                    "request": {
                        "dataset_id": 1,
                        "metrics": ["count"],
                        "filters": [filter_],
                    }
                },
            )

    data = json.loads(result.content[0].text)
    assert "error" not in data, data
    assert captured_queries[0]["filters"] == [filter_]


@pytest.mark.asyncio
@pytest.mark.parametrize("operator", ["IN", "NOT IN", "==", "!="])
@pytest.mark.parametrize("sentinel", ["<NULL>", "<empty string>", "\t<NULL>\n"])
async def test_query_dataset_temporal_sentinels_are_preserved(
    mcp_server: FastMCP, operator: str, sentinel: str
) -> None:
    """Explore sentinels remain valid through the public dataset query tool."""
    value = [sentinel, "2000-01-01"] if operator in {"IN", "NOT IN"} else sentinel
    await _assert_query_dataset_filter_preserved(
        mcp_server,
        _make_temporal_dataset(),
        {"col": "order_date", "op": operator, "val": value},
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("operator", ["IN", "NOT IN", "==", "!="])
async def test_query_dataset_unformatted_temporal_text_is_compared_as_string(
    mcp_server: FastMCP, operator: str
) -> None:
    """The temporal UI flag alone must not restrict VARCHAR string predicates."""
    from superset.connectors.sqla.models import SqlaTable
    from superset.db_engine_specs.sqlite import SqliteEngineSpec

    dataset = _make_temporal_dataset()
    column = next(c for c in dataset.columns if c.column_name == "order_date")
    column.type = "VARCHAR"
    column.is_dttm = True
    column.python_date_format = None
    value: FilterValues = (
        ["FY2000", "not-a-date"] if operator in {"IN", "NOT IN"} else "FY2000"
    )
    await _assert_query_dataset_filter_preserved(
        mcp_server, dataset, {"col": "order_date", "op": operator, "val": value}
    )
    assert (
        SqlaTable.filter_values_handler(
            value,
            operator,
            GenericDataType.STRING,
            "VARCHAR",
            is_list_target=operator in {"IN", "NOT IN"},
            db_engine_spec=SqliteEngineSpec,
        )
        == value
    )


@pytest.mark.asyncio
async def test_query_dataset_rejects_stored_month_case_mismatch(
    mcp_server: FastMCP,
) -> None:
    """Stored-name case mismatches must be rejected before query execution."""
    dataset = _make_temporal_dataset()
    for column in dataset.columns:
        if column.column_name == "order_date":
            column.type = "VARCHAR"
            column.python_date_format = "%d-%b-%Y"
    with (
        patch.object(query_dataset_module, "resolve_dataset", return_value=dataset),
        patch.object(query_dataset_module, "execute_tabular_query") as execute,
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "query_dataset",
                {
                    "request": {
                        "dataset_id": 1,
                        "metrics": ["count"],
                        "filters": [
                            {"col": "order_date", "op": "==", "val": "01-JAN-2000"}
                        ],
                    }
                },
            )
    data = json.loads(result.content[0].text)
    assert data["error_type"] == "ValidationError"
    assert "stored date format" in data["error"]
    execute.assert_not_called()


def _warehouse_failure(kind: str) -> Exception:
    """Raise the exceptions ``ChartDataCommand`` really produces for a failed run."""
    from sqlalchemy.exc import OperationalError, ProgrammingError

    from superset.commands.chart.data.get_data_command import ChartDataCommand

    query_context = MagicMock()
    query_context.result_type = "full"
    command = ChartDataCommand(query_context)
    message = "window functions are not allowed in GROUP BY"
    try:
        if kind == "payload_error":
            # A statement the warehouse rejected comes back as a payload error.
            command._raise_for_query_error({"error": message})
        elif kind == "programming_error":
            raise command._query_failed(
                ProgrammingError("SELECT 1", {}, Exception(message))
            ) from ProgrammingError("SELECT 1", {}, Exception(message))
        else:
            cause = OperationalError("SELECT 1", {}, Exception("connection refused"))
            raise command._query_failed(cause) from cause
    except Exception as ex:  # noqa: BLE001
        return ex
    raise AssertionError("expected a failure")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "expected_level"),
    [
        ("payload_error", "warning"),
        ("programming_error", "warning"),
        ("operational_error", "error"),
    ],
)
async def test_query_dataset_warehouse_failure_log_level(
    mcp_server: FastMCP, kind: str, expected_level: str
) -> None:
    """A warehouse-rejected query logs at warning; a connection fault at error."""
    failure = _warehouse_failure(kind)
    with (
        patch.object(query_dataset_module, "resolve_dataset") as resolve,
        patch.object(
            query_dataset_module, "execute_tabular_query", side_effect=failure
        ),
        patch.object(query_dataset_module.Context, "warning") as warning,
        patch.object(query_dataset_module.Context, "error") as error,
    ):
        resolve.return_value = _make_dataset()
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "query_dataset",
                {"request": {"dataset_id": 1, "metrics": ["count"]}},
            )

    assert json.loads(result.content[0].text)["error_type"] == "QueryError"
    logged = {"warning": warning, "error": error}
    for level, mock in logged.items():
        failed = [c for c in mock.call_args_list if "Query failed" in str(c)]
        assert bool(failed) == (level == expected_level)


@pytest.mark.asyncio
async def test_query_dataset_metadata_programming_error_stays_error(
    mcp_server: FastMCP,
) -> None:
    """A ProgrammingError outside the command (metadata DB) is not downgraded."""
    from sqlalchemy.exc import ProgrammingError

    with (
        patch.object(
            query_dataset_module,
            "resolve_dataset",
            side_effect=ProgrammingError(
                "SELECT", {}, Exception("permission denied for table tables")
            ),
        ),
        patch.object(query_dataset_module.Context, "warning") as warning,
        patch.object(query_dataset_module.Context, "error") as error,
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "query_dataset",
                {"request": {"dataset_id": 1, "metrics": ["count"]}},
            )

    assert json.loads(result.content[0].text)["error_type"] == "DatabaseError"
    assert any("Database error" in str(c) for c in error.call_args_list)
    assert not any("Database error" in str(c) for c in warning.call_args_list)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("raw_grain", "expected_grain"),
    [("P1M", "P1M"), ("month", "P1M"), ("WEEK", "P1W")],
)
async def test_query_dataset_time_grain_builds_base_axis_column(
    mcp_server: FastMCP,
    raw_grain: str,
    expected_grain: str,
) -> None:
    """time_grain normalizes grain names and emits a BASE_AXIS column."""
    ds = _make_dataset(main_dttm_col="order_date")
    query_result = chart_data_command_result(
        rows=[{"order_date": "2026-01-01", "count": 42}],
        columns=["order_date", "count"],
    )
    with (
        patch.object(query_dataset_module, "resolve_dataset", return_value=ds),
        patch.object(
            query_dataset_module, "execute_tabular_query", return_value=query_result
        ) as execute_mock,
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "query_dataset",
                {
                    "request": {
                        "dataset_id": 1,
                        "metrics": ["count"],
                        "columns": ["category"],
                        "time_grain": raw_grain,
                    }
                },
            )

    payload = json.loads(result.content[0].text)
    assert payload["row_count"] == 1
    query_dict = execute_mock.call_args.args[2]
    assert query_dict["extras"]["time_grain_sqla"] == expected_grain
    assert query_dict["columns"][0] == {
        "label": "order_date",
        "sqlExpression": "order_date",
        "isColumnReference": True,
        "columnType": "BASE_AXIS",
        "timeGrain": expected_grain,
    }
    assert query_dict["columns"][1:] == ["category"]


@pytest.mark.asyncio
async def test_query_dataset_time_grain_column_precedence(
    mcp_server: FastMCP,
) -> None:
    """Explicit time_column takes precedence over columns and main_dttm_col."""
    ds = _make_dataset(
        columns=[
            _make_column("order_date", is_dttm=True),
            _make_column("ship_date", is_dttm=True),
            _make_column("category"),
        ],
        main_dttm_col="order_date",
    )
    query_result = chart_data_command_result(
        rows=[{"ship_date": "2026-01-01", "count": 5}],
        columns=["ship_date", "count"],
    )
    with (
        patch.object(query_dataset_module, "resolve_dataset", return_value=ds),
        patch.object(
            query_dataset_module, "execute_tabular_query", return_value=query_result
        ) as execute_mock,
    ):
        async with Client(mcp_server) as client:
            await client.call_tool(
                "query_dataset",
                {
                    "request": {
                        "dataset_id": 1,
                        "metrics": ["count"],
                        "columns": ["order_date"],
                        "time_column": "ship_date",
                        "time_grain": "P1M",
                    }
                },
            )

    query_dict = execute_mock.call_args.args[2]
    assert query_dict["columns"][0]["sqlExpression"] == "ship_date"
    assert query_dict["columns"][0]["timeGrain"] == "P1M"


@pytest.mark.asyncio
async def test_query_dataset_time_grain_uses_column_datetime_before_main(
    mcp_server: FastMCP,
) -> None:
    """A datetime column in columns wins over main_dttm_col by default."""
    ds = _make_dataset(
        columns=[
            _make_column("order_date", is_dttm=True),
            _make_column("ship_date", is_dttm=True),
            _make_column("category"),
        ],
        main_dttm_col="order_date",
    )
    query_result = chart_data_command_result(
        rows=[{"ship_date": "2026-01-01", "count": 5}],
        columns=["ship_date", "count"],
    )
    with (
        patch.object(query_dataset_module, "resolve_dataset", return_value=ds),
        patch.object(
            query_dataset_module, "execute_tabular_query", return_value=query_result
        ) as execute_mock,
    ):
        async with Client(mcp_server) as client:
            await client.call_tool(
                "query_dataset",
                {
                    "request": {
                        "dataset_id": 1,
                        "metrics": ["count"],
                        "columns": ["category", "ship_date"],
                        "time_grain": "P1M",
                    }
                },
            )

    query_dict = execute_mock.call_args.args[2]
    assert query_dict["columns"][0]["sqlExpression"] == "ship_date"
    assert query_dict["columns"][1:] == ["category"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("request_extra", "main_dttm_col", "expected_substring"),
    [
        ({"time_grain": "P99Y"}, "order_date", "Unsupported time_grain: 'P99Y'"),
        (
            {"time_column": "missing_col", "time_grain": "P1M"},
            "order_date",
            "does not exist on this dataset",
        ),
        (
            {"time_column": "category", "time_grain": "P1M"},
            "order_date",
            "not marked as a datetime column",
        ),
        (
            {"columns": ["category"], "time_grain": "P1M"},
            None,
            "time_grain requires a temporal column",
        ),
    ],
)
async def test_query_dataset_time_grain_validation_errors(
    mcp_server: FastMCP,
    request_extra: dict[str, Any],
    main_dttm_col: str | None,
    expected_substring: str,
) -> None:
    """Invalid time_grain or temporal column selections return ValidationError."""
    ds = _make_dataset(main_dttm_col=main_dttm_col)
    with (
        patch.object(query_dataset_module, "resolve_dataset", return_value=ds),
        patch.object(query_dataset_module, "execute_tabular_query") as execute_mock,
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "query_dataset",
                {
                    "request": {
                        "dataset_id": 1,
                        "metrics": ["count"],
                        **request_extra,
                    }
                },
            )

    payload = json.loads(result.content[0].text)
    assert payload["error_type"] == "ValidationError"
    assert expected_substring in payload["error"]
    execute_mock.assert_not_called()


@pytest.mark.asyncio
async def test_query_dataset_time_grain_rejects_stale_main_dttm_col(
    mcp_server: FastMCP,
) -> None:
    """Stale main_dttm_col missing from dataset.columns returns ValidationError."""
    ds = _make_dataset(main_dttm_col="removed_date")
    ds.dttm_cols = ["order_date", "removed_date"]
    with (
        patch.object(query_dataset_module, "resolve_dataset", return_value=ds),
        patch.object(query_dataset_module, "execute_tabular_query") as execute_mock,
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "query_dataset",
                {
                    "request": {
                        "dataset_id": 1,
                        "metrics": ["count"],
                        "time_grain": "P1M",
                    }
                },
            )

    payload = json.loads(result.content[0].text)
    assert payload["error_type"] == "ValidationError"
    assert "time_grain requires a temporal column" in payload["error"]
    execute_mock.assert_not_called()


@pytest.mark.asyncio
async def test_query_dataset_time_grain_rejects_double_bucket_with_time_range(
    mcp_server: FastMCP,
) -> None:
    """Refuse time_grain when columns includes both grain_column and granularity."""
    ds = _make_dataset(
        columns=[
            _make_column("category"),
            _make_column("order_date", is_dttm=True),
            _make_column("ship_date", is_dttm=True),
        ],
        main_dttm_col="order_date",
    )
    with (
        patch.object(query_dataset_module, "resolve_dataset", return_value=ds),
        patch.object(query_dataset_module, "execute_tabular_query") as execute_mock,
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "query_dataset",
                {
                    "request": {
                        "dataset_id": 1,
                        "metrics": ["count"],
                        "columns": ["ship_date", "order_date"],
                        "time_range": "2026-01-01 : 2026-04-01",
                        "time_grain": "P1M",
                    }
                },
            )

    payload = json.loads(result.content[0].text)
    assert payload["error_type"] == "ValidationError"
    assert "would bucket both 'ship_date'" in payload["error"]
    assert "'order_date'" in payload["error"]
    execute_mock.assert_not_called()


@pytest.mark.asyncio
async def test_query_dataset_time_grain_with_time_range(
    mcp_server: FastMCP,
) -> None:
    """time_grain combines with time_range using the same temporal column."""
    ds = _make_dataset(main_dttm_col="order_date")
    query_result = chart_data_command_result(
        rows=[{"order_date": "2026-01-01", "count": 12}],
        columns=["order_date", "count"],
    )
    with (
        patch.object(query_dataset_module, "resolve_dataset", return_value=ds),
        patch.object(
            query_dataset_module, "execute_tabular_query", return_value=query_result
        ) as execute_mock,
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "query_dataset",
                {
                    "request": {
                        "dataset_id": 1,
                        "metrics": ["count"],
                        "time_range": "2026-01-01 : 2026-04-01",
                        "time_grain": "P1M",
                    }
                },
            )

    payload = json.loads(result.content[0].text)
    assert payload["row_count"] == 1
    query_dict = execute_mock.call_args.args[2]
    assert query_dict["granularity"] == "order_date"
    assert query_dict["extras"]["time_grain_sqla"] == "P1M"
    assert query_dict["columns"][0]["sqlExpression"] == "order_date"
    assert query_dict["columns"][0]["timeGrain"] == "P1M"
    assert {
        "col": "order_date",
        "op": "TEMPORAL_RANGE",
        "val": "2026-01-01 : 2026-04-01",
    } in query_dict["filters"]


@pytest.mark.parametrize("guest", [False, True], ids=["signed_in", "guest"])
def test_time_range_error_is_cut_to_the_message_budget(guest: bool) -> None:
    """The parser echoes the caller's range, and ``time_range`` has no length
    limit, so a long range is cut like other MCP error text."""
    from superset.commands.chart.exceptions import TimeRangeParseFailError
    from superset.mcp_service.utils.tool_errors import MAX_MESSAGE_BYTES

    with patch(_SANITIZATION_REQUIRED, return_value=guest):
        error: DatasetError = query_dataset_module._time_range_error(
            TimeRangeParseFailError("x" * 5000)
        )

    assert error.error_type == "ValidationError"
    assert len(error.error.encode("utf-8")) <= MAX_MESSAGE_BYTES + len(
        "Invalid request: ..."
    )
    if guest:
        assert "xxx" not in error.error
