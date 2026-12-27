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

"""Unit tests for the list_metrics MCP tool."""

from __future__ import annotations

import contextlib
import importlib
from collections.abc import Generator
from types import ModuleType
from typing import Any
from unittest.mock import AsyncMock, call, MagicMock, Mock, patch, PropertyMock

import pyarrow as pa
import pytest
from fastmcp import Client, Context, FastMCP
from fastmcp.client.client import CallToolResult
from fastmcp.exceptions import ToolError
from pydantic import ValidationError
from superset_core.semantic_layers.types import Dimension, Grains

from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import QueryObjectValidationError, SupersetSecurityException
from superset.mcp_service.app import mcp
from superset.mcp_service.constants import DEFAULT_MAX_RESPONSE_BYTES
from superset.mcp_service.middleware import (
    create_response_size_guard_middleware,
    ResponseSizeGuardMiddleware,
)
from superset.mcp_service.semantic_layer.schemas import ListMetricsRequest
from superset.mcp_service.utils.response_size_utils import get_response_size_bytes
from superset.semantic_layers.dimension_resolution import AmbiguousDimensionError
from superset.semantic_layers.exceptions import SemanticLayerConfigurationError
from superset.semantic_layers.models import SemanticView
from superset.utils import json

list_metrics_module: ModuleType = importlib.import_module(
    "superset.mcp_service.semantic_layer.tool.list_metrics"
)


@pytest.fixture
def mcp_server() -> FastMCP:
    return mcp


@pytest.fixture(autouse=True)
def mock_auth() -> Generator[MagicMock, None, None]:
    with (
        patch("superset.mcp_service.auth.get_user_from_request") as mock_get_user,
        patch.object(
            list_metrics_module,
            "user_can_view_data_model_metadata",
            return_value=True,
        ),
    ):
        mock_user: Mock = Mock()
        mock_user.id = 1
        mock_user.username = "admin"
        mock_get_user.return_value = mock_user
        yield mock_get_user


def _make_metric(name: str, expression: str = "COUNT(*)") -> MagicMock:
    m = MagicMock()
    m.metric_name = name
    m.verbose_name = None
    m.expression = expression
    m.description = None
    m.d3format = None
    m.currency = None
    m.warning_text = None
    return m


def _make_column(name: str) -> MagicMock:
    col = MagicMock()
    col.column_name = name
    col.verbose_name = None
    col.description = None
    col.type = "VARCHAR"
    col.is_dttm = False
    col.groupby = True
    col.filterable = True
    return col


def _make_dataset(dataset_id: int = 1) -> MagicMock:
    ds = MagicMock()
    ds.id = dataset_id
    ds.table_name = f"table_{dataset_id}"
    ds.metrics = [_make_metric("count"), _make_metric("revenue", "SUM(revenue)")]
    ds.columns = [_make_column("region"), _make_column("category")]
    return ds


def _make_view(view_id: int = 5) -> MagicMock:
    view: MagicMock = MagicMock(
        implementation=MagicMock(selection_identity_version=None)
    )
    view.id = view_id
    view.name = f"view_{view_id}"
    view.raise_for_access = MagicMock(return_value=None)
    view.metrics = [_make_metric("bookings"), _make_metric("revenue", "SUM(revenue)")]
    view.columns = [_make_column("listing__country_name"), _make_column("channel")]
    view.get_compatible_dimensions = MagicMock(return_value=["listing__country_name"])
    view.get_compatible_dimension_metadata.side_effect = lambda metrics, dimensions: {
        Dimension(name, name, pa.string())
        for name in view.get_compatible_dimensions(metrics, dimensions)
    }
    return view


@pytest.fixture
def large_metric_catalog() -> Generator[MagicMock, None, None]:
    """Expose a large catalog through the real dimension-name projection."""
    view: MagicMock = _make_view(5)
    view.metrics = [_make_metric(f"metric_{i}") for i in range(60)]
    view.columns = [_make_column(f"dimension_{i}") for i in range(40)]
    dimensions: set[Dimension] = {
        Dimension(
            id=f"dimension_{i}",
            name=f"dimension_{i}",
            type=pa.timestamp("us"),
            definition=f"dimension_{i}",
            grains=frozenset(
                {
                    Grains.HOUR,
                    Grains.DAY,
                    Grains.WEEK,
                    Grains.MONTH,
                    Grains.QUARTER,
                    Grains.YEAR,
                }
            ),
        )
        for i in range(40)
    }
    view.implementation.get_dimensions.return_value = dimensions
    view.implementation.get_metrics.return_value = []
    view.implementation.get_compatible_dimensions.return_value = dimensions
    semantic_view: SemanticView = SemanticView()
    dataset: MagicMock = _make_dataset(1)
    dataset.metrics = [_make_metric(f"builtin_{i}") for i in range(20)]
    dataset.columns = [_make_column(f"column_{i}") for i in range(30)]
    view_dao: MagicMock
    # `implementation` is a plain (non-settable) property resolved through
    # `SemanticBindingMemo`; patch it directly rather than assigning to it, and
    # keep the patch alive across the yield since `get_compatible_dimensions`
    # reads `self.implementation` again when the test later invokes it.
    with (
        patch.object(
            SemanticView,
            "implementation",
            new_callable=PropertyMock,
            return_value=view.implementation,
        ),
        _patched_dataset_search([dataset]) as (_, view_dao, _),
    ):
        view.get_compatible_dimensions.side_effect = (
            semantic_view.get_compatible_dimensions
        )
        view_dao.find_accessible.return_value = [view]
        view_dao.find_by_id.return_value = view
        yield view


@pytest.mark.usefixtures("semantic_layers_enabled")
@pytest.mark.asyncio
async def test_list_metrics_default_page_byte_bound(
    mcp_server: FastMCP,
    large_metric_catalog: MagicMock,
) -> None:
    """Default discovery leaves size headroom without embedded dimensions."""
    async with Client(mcp_server) as client:
        data: dict[str, Any] = json.loads(
            (await client.call_tool("list_metrics", {})).content[0].text
        )
    assert data["success"] is True
    assert data["total_count"] == 80
    assert get_response_size_bytes(data) <= DEFAULT_MAX_RESPONSE_BYTES // 2
    assert data["page_size"] == 25
    assert len(data["metrics"]) == 25
    assert all(metric["compatible_dimensions"] == [] for metric in data["metrics"])
    large_metric_catalog.get_compatible_dimensions.assert_not_called()


@pytest.mark.usefixtures("semantic_layers_enabled")
@pytest.mark.asyncio
async def test_list_metrics_embedded_page_byte_bound(
    mcp_server: FastMCP,
    large_metric_catalog: MagicMock,
) -> None:
    """The largest embedded page fits after grain variants are collapsed."""
    async with Client(mcp_server) as client:
        data: dict[str, Any] = json.loads(
            (
                await client.call_tool(
                    "list_metrics",
                    {
                        "request": {
                            "view_id": 5,
                            "include_compatible_dimensions": True,
                            "page_size": 4,
                        }
                    },
                )
            )
            .content[0]
            .text
        )
    assert data["success"] is True
    assert len(data["metrics"]) == data["page_size"] == 4
    assert data["total_count"] == 60
    metric: dict[str, Any]
    for metric in data["metrics"]:
        assert len(metric["compatible_dimensions"]) == 40
        assert len({dim["name"] for dim in metric["compatible_dimensions"]}) == 40
    assert get_response_size_bytes(data) < DEFAULT_MAX_RESPONSE_BYTES


@pytest.mark.asyncio
async def test_list_metrics_embedded_page_over_cap_rejected(
    mcp_server: FastMCP,
) -> None:
    """Oversized embedded pages fail validation with a recovery suggestion."""
    async with Client(mcp_server) as client:
        with pytest.raises(ToolError, match="get_compatible_dimensions"):
            await client.call_tool(
                "list_metrics",
                {
                    "request": {
                        "include_compatible_dimensions": True,
                        "page_size": 9,
                    }
                },
            )


@pytest.mark.parametrize("max_bytes", [10000, 50000])
def test_embedding_cap_is_independent_of_configured_max_bytes(
    max_bytes: int,
) -> None:
    """The guard honors overrides without changing the fixed embedding cap."""
    app: MagicMock = MagicMock()
    app.config = {"MCP_RESPONSE_SIZE_CONFIG": {"max_bytes": max_bytes}}
    with patch("superset.mcp_service.flask_singleton.get_flask_app", return_value=app):
        guard: ResponseSizeGuardMiddleware | None = (
            create_response_size_guard_middleware()
        )
    assert guard is not None
    assert guard.max_bytes == max_bytes
    assert (
        ListMetricsRequest(include_compatible_dimensions=True, page_size=4).page_size
        == 4
    )
    error: pytest.ExceptionInfo[ValidationError]
    with pytest.raises(ValidationError) as error:
        ListMetricsRequest(include_compatible_dimensions=True, page_size=5)
    message: str = str(error.value)
    assert "MCP_RESPONSE_SIZE_CONFIG['max_bytes']" in message
    assert "50k by default" in message
    assert "page_size <= 4" in message
    assert "get_compatible_dimensions" in message


def _access_denied_exc(message: str = "Access denied") -> SupersetSecurityException:
    return SupersetSecurityException(
        SupersetError(
            message=message,
            error_type=SupersetErrorType.DATASOURCE_SECURITY_ACCESS_ERROR,
            level=ErrorLevel.ERROR,
        )
    )


@contextlib.contextmanager
def _patched_dataset_lookup(
    dataset: MagicMock | None,
) -> Generator[tuple[MagicMock, MagicMock], None, None]:
    """Patch the ``dataset_id``-driven lookup path.

    Covers ``DatasetDAO.find_by_id`` (direct lookup by id) plus the
    ``SemanticViewDAO.find_accessible`` call every ``list_metrics`` request
    makes regardless of scope.
    """
    with (
        patch.object(list_metrics_module, "DatasetDAO") as mock_dao,
        patch.object(list_metrics_module, "SemanticViewDAO") as mock_view_dao,
    ):
        mock_dao.find_by_id.return_value = dataset
        mock_view_dao.find_accessible.return_value = []
        yield mock_dao, mock_view_dao


@contextlib.contextmanager
def _patched_dataset_search(
    datasets: list[MagicMock],
) -> Generator[tuple[MagicMock, MagicMock, MagicMock], None, None]:
    """Patch the search-driven lookup path.

    Covers the unscoped/searched query path: ``DatasetDAO._apply_base_filter``
    applied to a ``db.session.query(...).options(...)`` chain, as used when no
    ``dataset_id``/``view_id`` narrows the request.
    """
    with (
        patch.object(list_metrics_module, "DatasetDAO") as mock_dao,
        patch.object(list_metrics_module, "SemanticViewDAO") as mock_view_dao,
        patch.object(list_metrics_module, "db") as mock_db,
    ):
        mock_view_dao.find_accessible.return_value = []
        mock_query: MagicMock = MagicMock()
        mock_db.session.query.return_value.options.return_value = mock_query
        mock_dao._apply_base_filter.return_value = mock_query
        mock_query.all.return_value = datasets
        yield mock_dao, mock_view_dao, mock_db


@pytest.mark.asyncio
async def test_list_metrics_builtin_happy_path(mcp_server: FastMCP) -> None:
    """list_metrics returns builtin metrics when only datasets exist."""
    mock_ds: MagicMock = _make_dataset(42)

    with _patched_dataset_lookup(mock_ds):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "list_metrics",
                {"request": {"dataset_id": 42, "include_compatible_dimensions": False}},
            )
        data = json.loads(result.content[0].text)

    assert data["success"] is True
    assert data["total_count"] == 2
    metrics = data["metrics"]
    assert {m["name"] for m in metrics} == {"count", "revenue"}
    assert all(m["source"] == "builtin" for m in metrics)
    assert all(m["dataset_id"] == 42 for m in metrics)


@pytest.mark.usefixtures("semantic_layers_enabled")
@pytest.mark.asyncio
async def test_list_metrics_mutual_exclusion_validation(mcp_server: FastMCP) -> None:
    """list_metrics returns a validation error when dataset_id and view_id coexist."""
    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "list_metrics",
            {"request": {"dataset_id": 1, "view_id": 2}},
        )
    data = json.loads(result.content[0].text)

    assert data["success"] is False
    assert data["error_type"] == "ValidationError"


@pytest.mark.asyncio
async def test_list_metrics_privacy_check(mcp_server: FastMCP) -> None:
    """list_metrics returns an error when the user lacks data-model metadata access."""
    with patch.object(
        list_metrics_module,
        "user_can_view_data_model_metadata",
        return_value=False,
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool("list_metrics", {})
        data = json.loads(result.content[0].text)

    assert data["success"] is False
    assert data["error_type"] == "DataModelMetadataRestricted"


@pytest.mark.asyncio
async def test_list_metrics_search_filter(mcp_server: FastMCP) -> None:
    """list_metrics filters metrics by search term."""
    mock_ds: MagicMock = _make_dataset(1)

    with _patched_dataset_search([mock_ds]):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "list_metrics",
                {"request": {"search": "revenue"}},
            )
        data = json.loads(result.content[0].text)

    assert data["success"] is True
    # Only the "revenue" metric should match the search
    metrics = data["metrics"]
    assert len(metrics) == 1
    assert metrics[0]["name"] == "revenue"


@pytest.mark.usefixtures("semantic_layers_enabled")
@pytest.mark.asyncio
async def test_list_metrics_external_includes_verbose_name(
    mcp_server: FastMCP,
) -> None:
    """External metrics include verbose_name, matching the builtin path."""
    mock_view: MagicMock = _make_view(5)
    mock_view.implementation.configure_mock(
        selection_identity_version="cube-member-id-v1"
    )
    mock_view.metrics[0].verbose_name = "Bookings Count"

    with patch.object(list_metrics_module, "SemanticViewDAO") as mock_view_dao:
        mock_view_dao.find_by_id.return_value = mock_view

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "list_metrics",
                {"request": {"view_id": 5, "include_compatible_dimensions": False}},
            )
        data = json.loads(result.content[0].text)

    metrics = {m["name"]: m for m in data["metrics"]}
    assert metrics["bookings"]["verbose_name"] == "Bookings Count"
    assert metrics["bookings"]["semantic_selection_version"] == "cube-member-id-v1"


@pytest.mark.usefixtures("semantic_layers_enabled")
@pytest.mark.asyncio
async def test_list_metrics_external_access_denied(mcp_server: FastMCP) -> None:
    """An explicit view_id lookup surfaces AccessDenied instead of InternalError."""
    mock_view = _make_view(5)
    mock_view.raise_for_access.side_effect = _access_denied_exc()

    with patch.object(list_metrics_module, "SemanticViewDAO") as mock_view_dao:
        mock_view_dao.find_by_id.return_value = mock_view

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "list_metrics",
                {"request": {"view_id": 5}},
            )
        data = json.loads(result.content[0].text)

    assert data["success"] is False
    assert data["error_type"] == "AccessDenied"


@pytest.mark.usefixtures("semantic_layers_enabled")
@pytest.mark.asyncio
async def test_list_metrics_external_per_metric_compatible_dimensions(
    mcp_server: FastMCP,
) -> None:
    """External metrics resolve compatible_dimensions per metric, not view-wide."""
    mock_view = _make_view(5)

    def _compatible_dimensions(
        selected_metrics: list[str], selected_dimensions: list[str]
    ) -> list[str]:
        return ["listing__country_name"] if selected_metrics == ["bookings"] else []

    mock_view.get_compatible_dimensions.side_effect = _compatible_dimensions

    with patch.object(list_metrics_module, "SemanticViewDAO") as mock_view_dao:
        mock_view_dao.find_by_id.return_value = mock_view

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "list_metrics",
                {
                    "request": {
                        "view_id": 5,
                        "include_compatible_dimensions": True,
                        "page_size": 4,
                    }
                },
            )
        data = json.loads(result.content[0].text)

    assert data["success"] is True
    metrics = {m["name"]: m for m in data["metrics"]}
    assert [d["name"] for d in metrics["bookings"]["compatible_dimensions"]] == [
        "listing__country_name"
    ]
    assert metrics["bookings"]["compatible_dimensions"][0]["grains"] == []
    assert (
        metrics["bookings"]["compatible_dimensions"][0]["allows_default_grain"] is True
    )
    assert metrics["bookings"]["compatible_dimensions"][0]["omitted_grain"] == "native"
    assert metrics["revenue"]["compatible_dimensions"] == []
    assert mock_view.get_compatible_dimensions.call_args_list == [
        call(["bookings"], []),
        call(["revenue"], []),
    ]


@pytest.mark.usefixtures("semantic_layers_enabled")
@pytest.mark.asyncio
async def test_list_metrics_external_compatible_dimensions_are_sorted(
    mcp_server: FastMCP,
) -> None:
    """Dimension order (and so response truncation) ignores set iteration order."""
    mock_view: MagicMock = _make_view(5)
    # A list stands in for a set whose iteration order varies with the hash seed.
    mock_view.get_compatible_dimension_metadata.side_effect = lambda *_: [
        Dimension(name, name, pa.string()) for name in ("zeta", "alpha", "mid")
    ]

    with patch.object(list_metrics_module, "SemanticViewDAO") as mock_view_dao:
        mock_view_dao.find_by_id.return_value = mock_view

        async with Client(mcp_server) as client:
            result: CallToolResult = await client.call_tool(
                "list_metrics",
                {
                    "request": {
                        "view_id": 5,
                        "include_compatible_dimensions": True,
                        "page_size": 4,
                    }
                },
            )
        data: dict[str, Any] = json.loads(result.content[0].text)

    assert data["success"] is True
    metric: dict[str, Any]
    for metric in data["metrics"]:
        assert [d["name"] for d in metric["compatible_dimensions"]] == [
            "alpha",
            "mid",
            "zeta",
        ]


@pytest.mark.asyncio
async def test_list_metrics_pagination_is_stable(mcp_server: FastMCP) -> None:
    """Metrics are sorted deterministically before pagination is applied."""
    mock_ds: MagicMock = MagicMock()
    mock_ds.id = 1
    mock_ds.table_name = "table_1"
    mock_ds.metrics = [_make_metric("zzz_metric"), _make_metric("aaa_metric")]
    mock_ds.columns = []

    with _patched_dataset_search([mock_ds]):
        async with Client(mcp_server) as client:
            page_1 = await client.call_tool(
                "list_metrics", {"request": {"page": 1, "page_size": 1}}
            )
            page_2 = await client.call_tool(
                "list_metrics", {"request": {"page": 2, "page_size": 1}}
            )
        data_1 = json.loads(page_1.content[0].text)
        data_2 = json.loads(page_2.content[0].text)

    assert data_1["metrics"][0]["name"] == "aaa_metric"
    assert data_2["metrics"][0]["name"] == "zzz_metric"


@pytest.mark.asyncio
async def test_list_metrics_search_no_match_returns_empty(mcp_server: FastMCP) -> None:
    """A search term that matches nothing returns an empty (not error) result."""
    mock_ds: MagicMock = _make_dataset(1)

    with _patched_dataset_search([mock_ds]):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "list_metrics",
                {"request": {"search": "no_such_metric_anywhere"}},
            )
        data: dict[str, Any] = json.loads(result.content[0].text)

    assert data["success"] is True
    assert data["metrics"] == []
    assert data["total_count"] == 0


@pytest.mark.asyncio
async def test_list_metrics_nonexistent_dataset_id_returns_empty(
    mcp_server: FastMCP,
) -> None:
    """A dataset_id that doesn't resolve to a dataset returns an empty result.

    The tool degrades gracefully (empty list) rather than raising NotFound,
    since dataset_id here is a scoping filter, not a required lookup key.
    """
    with patch.object(list_metrics_module, "DatasetDAO") as mock_dao:
        mock_dao.find_by_id.return_value = None

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "list_metrics",
                {"request": {"dataset_id": 999999}},
            )
        data = json.loads(result.content[0].text)

    assert data["success"] is True
    assert data["metrics"] == []
    assert data["total_count"] == 0
    mock_dao.find_by_id.assert_called_once()


@pytest.mark.usefixtures("semantic_layers_enabled")
@pytest.mark.asyncio
async def test_list_metrics_nonexistent_view_id_returns_empty(
    mcp_server: FastMCP,
) -> None:
    """A view_id that doesn't resolve to a view returns an empty result."""
    with patch.object(list_metrics_module, "SemanticViewDAO") as mock_view_dao:
        mock_view_dao.find_by_id.return_value = None

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "list_metrics",
                {"request": {"view_id": 999999}},
            )
        data = json.loads(result.content[0].text)

    assert data["success"] is True
    assert data["metrics"] == []
    assert data["total_count"] == 0
    mock_view_dao.find_by_id.assert_called_once()


@pytest.mark.asyncio
async def test_list_metrics_search_unicode_matches(mcp_server: FastMCP) -> None:
    """Unicode search strings match against unicode descriptions correctly."""
    mock_ds: MagicMock = _make_dataset(1)
    mock_ds.metrics[1].description = "café blend revenue – daily"

    with _patched_dataset_search([mock_ds]):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "list_metrics",
                {"request": {"search": "café"}},
            )
        data = json.loads(result.content[0].text)

    assert data["success"] is True
    metrics: list[dict[str, Any]] = data["metrics"]
    assert len(metrics) == 1
    assert metrics[0]["name"] == "revenue"


@pytest.mark.asyncio
async def test_list_metrics_search_special_characters_no_crash(
    mcp_server: FastMCP,
) -> None:
    """Search strings with regex-special characters are treated as plain text."""
    mock_ds = _make_dataset(1)

    with _patched_dataset_search([mock_ds]):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "list_metrics",
                {"request": {"search": "rev$enue%^&*()[.*]"}},
            )
        data = json.loads(result.content[0].text)

    assert data["success"] is True
    assert data["metrics"] == []
    assert data["total_count"] == 0


# ---------------------------------------------------------------------------
# Pagination edge cases
#
# list_metrics hand-rolls its own pagination (list slicing) instead of using
# ModelListCore, but the request schema still enforces page >= 1 and
# 1 <= page_size <= 500 (superset/mcp_service/semantic_layer/schemas.py).
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_list_metrics_page_zero_rejected(mcp_server: FastMCP) -> None:
    """page must be >= 1; page=0 is rejected before the tool body runs."""
    async with Client(mcp_server) as client:
        with pytest.raises(ToolError, match="greater than or equal to 1"):
            await client.call_tool("list_metrics", {"request": {"page": 0}})


@pytest.mark.asyncio
async def test_list_metrics_negative_page_rejected(mcp_server: FastMCP) -> None:
    """Negative page numbers are rejected the same way as page=0."""
    async with Client(mcp_server) as client:
        with pytest.raises(ToolError, match="greater than or equal to 1"):
            await client.call_tool("list_metrics", {"request": {"page": -1}})


@pytest.mark.asyncio
async def test_list_metrics_page_size_zero_rejected(mcp_server: FastMCP) -> None:
    """page_size must be >= 1; page_size=0 is rejected before the tool body
    runs, surfacing as a structured ToolError rather than a raw 500."""
    async with Client(mcp_server) as client:
        with pytest.raises(ToolError, match="greater than or equal to 1"):
            await client.call_tool("list_metrics", {"request": {"page_size": 0}})


@pytest.mark.asyncio
async def test_list_metrics_page_size_over_max_rejected(mcp_server: FastMCP) -> None:
    """page_size above the 500 ceiling is rejected, not silently clamped."""
    async with Client(mcp_server) as client:
        with pytest.raises(ToolError, match="less than or equal to 500"):
            await client.call_tool("list_metrics", {"request": {"page_size": 501}})


@pytest.mark.asyncio
@pytest.mark.parametrize("page_size", [9, 25, 500])
async def test_builtin_embedded_metrics_reject_oversized_pages(
    mcp_server: FastMCP, page_size: int
) -> None:
    """Dataset scoping must not bypass the embedded page cap."""
    mock_ds: MagicMock = _make_dataset(42)
    with _patched_dataset_lookup(mock_ds):
        async with Client(mcp_server) as client:
            with pytest.raises(ToolError, match="page_size <= 4"):
                await client.call_tool(
                    "list_metrics",
                    {
                        "request": {
                            "dataset_id": 42,
                            "page_size": page_size,
                            "include_compatible_dimensions": True,
                        }
                    },
                )


@pytest.mark.asyncio
async def test_builtin_embedded_metrics_realistic_byte_bound(
    mcp_server: FastMCP,
) -> None:
    """Twenty metrics with thirty columns require bounded, lossless pages."""
    dataset: MagicMock = _make_dataset(42)
    dataset.metrics = [_make_metric(f"builtin_{i}") for i in range(20)]
    dataset.columns = [_make_column(f"column_{i}") for i in range(30)]
    names: list[str] = []
    page: int
    metric: dict[str, Any]
    with _patched_dataset_lookup(dataset):
        async with Client(mcp_server) as client:
            with pytest.raises(ToolError, match="page_size <= 4"):
                await client.call_tool(
                    "list_metrics",
                    {
                        "request": {
                            "dataset_id": 42,
                            "include_compatible_dimensions": True,
                        }
                    },
                )
            for page in (1, 2, 3, 4, 5):
                result: Any = await client.call_tool(
                    "list_metrics",
                    {
                        "request": {
                            "dataset_id": 42,
                            "include_compatible_dimensions": True,
                            "page_size": 4,
                            "page": page,
                        }
                    },
                )
                data: dict[str, Any] = json.loads(result.content[0].text)
                assert data["success"] is True
                assert data["total_count"] == 20
                assert data["total_pages"] == 5
                assert data["page_size"] == 4
                assert len(data["metrics"]) == 4
                assert get_response_size_bytes(data) < DEFAULT_MAX_RESPONSE_BYTES
                for metric in data["metrics"]:
                    assert len(metric["compatible_dimensions"]) == 30
                    names.append(metric["name"])
    assert len(names) == len(set(names)) == 20


@pytest.mark.parametrize("scope", [{}, {"view_id": 42}])
def test_external_embedded_metrics_retain_page_ceiling(scope: dict[str, int]) -> None:
    """Unscoped and view-scoped requests can carry external dimensions."""
    with pytest.raises(ValidationError, match="page_size <= 4"):
        ListMetricsRequest(**scope, include_compatible_dimensions=True, page_size=9)


@pytest.mark.asyncio
async def test_list_metrics_page_size_at_max_accepted(mcp_server: FastMCP) -> None:
    """page_size == 500 (the max) is accepted and echoed back."""
    mock_ds: MagicMock = _make_dataset(42)

    with _patched_dataset_lookup(mock_ds):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "list_metrics",
                {"request": {"dataset_id": 42, "page_size": 500}},
            )
        data = json.loads(result.content[0].text)

    assert data["success"] is True
    assert data["page_size"] == 500
    assert data["total_count"] == 2


@pytest.mark.asyncio
async def test_list_metrics_page_beyond_last_page_returns_empty(
    mcp_server: FastMCP,
) -> None:
    """Requesting a page past the end returns an empty page, not an error.

    Unlike the ModelListCore-backed list tools, MetricList has no
    has_next/has_previous fields — only metrics, total_count, page,
    page_size, and total_pages.
    """
    mock_ds: MagicMock = _make_dataset(42)

    with _patched_dataset_lookup(mock_ds):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "list_metrics",
                {"request": {"dataset_id": 42, "page": 9999, "page_size": 50}},
            )
        data = json.loads(result.content[0].text)

    assert data["success"] is True
    assert data["metrics"] == []
    assert data["total_count"] == 2
    assert data["page"] == 9999
    assert data["total_pages"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("error_class", [RuntimeError, QueryObjectValidationError])
async def test_list_metrics_unexpected_error_is_sanitized(
    mcp_server: FastMCP,
    error_class: type[Exception],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Outer failures retain diagnostics only in server logs, not MCP messages."""
    error: Exception = error_class("provider-private-detail")
    message: str = "Unable to retrieve metrics."
    notify: AsyncMock
    client: Client
    with (
        patch.object(list_metrics_module.DatasetDAO, "find_by_id", side_effect=error),
        patch.object(Context, "error", new_callable=AsyncMock) as notify,
    ):
        async with Client(mcp_server) as client:
            result: CallToolResult = await client.call_tool(
                "list_metrics", {"request": {"dataset_id": 42}}
            )
        data: dict[str, object] = json.loads(result.content[0].text)

    assert data["success"] is False
    assert data["error_type"] == "InternalError"
    assert data["error"] == message
    assert data["message"] == message
    assert "provider-private-detail" not in str(result)
    notify.assert_awaited_once_with(message)
    assert f"{error_class.__name__}: provider-private-detail" in caplog.text


@pytest.mark.usefixtures("semantic_layers_enabled")
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error_class", [RuntimeError, QueryObjectValidationError, AmbiguousDimensionError]
)
@pytest.mark.parametrize("failure_site", ["columns", "compatibility"])
async def test_list_metrics_partial_failure_keeps_only_safe_warning(
    mcp_server: FastMCP,
    error_class: type[Exception],
    failure_site: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """One broken view does not hide healthy metrics or expose provider details."""
    safe: bool = error_class is AmbiguousDimensionError
    detail: str = (
        "Semantic dimension 'x' has ambiguous variants for grain 'day'."
        if safe
        else "provider-private-detail"
    )
    error: Exception = error_class(detail)
    view: MagicMock = _make_view(5)
    healthy_view: MagicMock = _make_view(6)
    if failure_site == "compatibility":
        view.get_compatible_dimensions.side_effect = error
    warning: AsyncMock
    notify: AsyncMock
    daos: tuple[MagicMock, MagicMock, MagicMock]
    client: Client
    with (
        _patched_dataset_search([]) as daos,
        patch.object(
            type(view),
            "columns",
            new_callable=PropertyMock,
            create=True,
            return_value=view.columns,
            side_effect=error if failure_site == "columns" else None,
        ),
        patch.object(Context, "warning", new_callable=AsyncMock) as warning,
        patch.object(Context, "error", new_callable=AsyncMock) as notify,
    ):
        daos[1].find_accessible.return_value = [view, healthy_view]
        async with Client(mcp_server) as client:
            result: CallToolResult = await client.call_tool(
                "list_metrics",
                {"request": {"include_compatible_dimensions": True, "page_size": 4}},
            )
        data: dict[str, Any] = json.loads(result.content[0].text)

    assert data["success"] is True
    assert data["total_count"] == 2
    assert data["incomplete"] is True
    assert data["refused_views"] == []
    assert {metric["view_id"] for metric in data["metrics"]} == {6}
    assert {metric["name"] for metric in data["metrics"]} == {"bookings", "revenue"}
    notify.assert_not_awaited()
    if safe:
        warning.assert_awaited_once_with(
            f"Could not load metrics for view id=5: {detail}"
        )
    else:
        warning.assert_awaited_once_with(
            "Unable to retrieve metrics for semantic view id=5."
        )
        assert "provider-private-detail" not in str(result)
        assert f"{error_class.__name__}: provider-private-detail" in caplog.text


@pytest.mark.usefixtures("semantic_layers_enabled")
@pytest.mark.asyncio
@pytest.mark.parametrize("scoped", [False, True])
@pytest.mark.parametrize("failure_site", ["metrics", "columns", "compatibility"])
async def test_list_metrics_configuration_failure_preserves_recovery(
    mcp_server: FastMCP, scoped: bool, failure_site: str
) -> None:
    """Skipped obsolete views mark discovery incomplete; explicit lookups fail."""
    error: SemanticLayerConfigurationError = SemanticLayerConfigurationError()
    view: MagicMock = _make_view(5)
    if failure_site == "compatibility":
        view.get_compatible_dimension_metadata.side_effect = [
            {Dimension("channel", "channel", pa.string())},
            error,
        ]
    else:
        setattr(type(view), failure_site, PropertyMock(side_effect=error))
    request: dict[str, object] = {"include_compatible_dimensions": True, "page_size": 4}
    if scoped:
        request["view_id"] = 5
    daos: tuple[MagicMock, MagicMock, MagicMock]
    warning: AsyncMock
    client: Client
    with (
        _patched_dataset_search([]) as daos,
        patch.object(Context, "warning", new_callable=AsyncMock) as warning,
    ):
        daos[1].find_accessible.return_value = [view, _make_view(6)]
        daos[1].find_by_id.return_value = view
        async with Client(mcp_server) as client:
            result: CallToolResult = await client.call_tool(
                "list_metrics", {"request": request}
            )
    data: dict[str, Any] = json.loads(result.content[0].text)
    if scoped:
        assert data["success"] is False
        assert data["error_type"] == "SemanticViewConfigurationError"
        assert "Re-select fields" in data["error"]
        assert "owner" in data["error"]
        assert "re-add" not in data["error"]
        assert "metrics" not in data
        warning.assert_not_awaited()
        view.raise_for_access.assert_called_once()
    else:
        assert data["success"] is True
        assert data["incomplete"] is True
        assert data["refused_views"] == []
        assert data["total_count"] == 2
        assert {(metric["view_id"], metric["name"]) for metric in data["metrics"]} == {
            (6, "bookings"),
            (6, "revenue"),
        }
        warning.assert_awaited_once()
        assert warning.await_args is not None
        warning_text: str = warning.await_args.args[0]
        assert "view 5 (view_5)" in warning_text
        assert "Re-select fields" in warning_text
        assert "owner" in warning_text
        assert "re-add" not in warning_text
        view.raise_for_access.assert_not_called()


@pytest.mark.usefixtures("semantic_layers_enabled")
@pytest.mark.asyncio
@pytest.mark.parametrize("scoped", [False, True])
@pytest.mark.parametrize("failure_site", ["metrics", "columns", "compatibility"])
async def test_list_metrics_refusal_over_http(
    mcp_server: FastMCP, scoped: bool, failure_site: str
) -> None:
    """Unscoped discovery marks refusals; scoped requests still fail closed."""
    from tests.unit_tests.mcp_service.test_mcp_e2e_smoke import _asgi_client

    message: str = "This data source can't be queried in the current context."
    refusal: SupersetSecurityException = SupersetSecurityException(
        SupersetError(
            message=message,
            error_type=SupersetErrorType.SEMANTIC_EXECUTION_REFUSED_ERROR,
            level=ErrorLevel.ERROR,
            extra={"reason": "method_not_supported"},
        )
    )
    view: MagicMock = _make_view(5)
    if failure_site == "compatibility":
        view.get_compatible_dimensions.side_effect = [["channel"], refusal]
    else:
        setattr(type(view), failure_site, PropertyMock(side_effect=refusal))
    request: dict[str, object] = {"include_compatible_dimensions": True, "page_size": 4}
    if scoped:
        request["view_id"] = 5
    daos: tuple[MagicMock, MagicMock, MagicMock]
    client: Client
    with _patched_dataset_search([_make_dataset()]) as daos:
        daos[1].find_accessible.return_value = [_make_view(6), view]
        daos[1].find_by_id.return_value = view
        async with _asgi_client(mcp_server) as client:
            result: CallToolResult = await client.call_tool(
                "list_metrics", {"request": request}
            )
    data: dict[str, Any] = json.loads(result.content[0].text)
    if scoped:
        assert data["success"] is False
        assert data["error_type"] == "AccessDenied"
        assert data["error"] == message
        assert "metrics" not in data
        assert "refused_views" not in data
        view.raise_for_access.assert_called_once()
    else:
        assert data["success"] is True
        assert data["incomplete"] is True
        assert data["refused_views"] == [{"view_id": 5}]
        assert data["total_count"] == 4
        assert len(data["metrics"]) == 4
        assert {metric["source"] for metric in data["metrics"]} == {
            "builtin",
            "external",
        }
        assert {
            metric["view_id"]
            for metric in data["metrics"]
            if metric["source"] == "external"
        } == {6}
        assert "method_not_supported" not in str(result)
        assert "view_5" not in str(result)
        view.raise_for_access.assert_not_called()


@pytest.mark.usefixtures("semantic_layers_enabled")
@pytest.mark.asyncio
@pytest.mark.parametrize("page", [1, 2, 3])
@pytest.mark.parametrize("has_usable_metrics", [True, False])
async def test_partial_catalog_paginates_only_usable_metrics(
    mcp_server: FastMCP, page: int, has_usable_metrics: bool
) -> None:
    """Refusal markers survive pagination, including an entirely refused catalog."""
    view: MagicMock = _make_view(5)
    type(view).metrics = PropertyMock(
        side_effect=_access_denied_exc("private-provider-detail")
    )
    daos: tuple[MagicMock, MagicMock, MagicMock]
    client: Client
    with _patched_dataset_search(
        [_make_dataset()] if has_usable_metrics else []
    ) as daos:
        daos[1].find_accessible.return_value = (
            [view, _make_view(6)] if has_usable_metrics else [view]
        )
        async with Client(mcp_server) as client:
            result: CallToolResult = await client.call_tool(
                "list_metrics", {"request": {"page": page, "page_size": 2}}
            )
    data: dict[str, Any] = json.loads(result.content[0].text)
    assert data["success"] is True
    assert data["incomplete"] is True
    assert data["refused_views"] == [{"view_id": 5}]
    assert data["total_count"] == (4 if has_usable_metrics else 0)
    assert data["total_pages"] == (2 if has_usable_metrics else 1)
    assert len(data["metrics"]) == (2 if has_usable_metrics and page < 3 else 0)
    assert "private-provider-detail" not in str(result)


@pytest.mark.usefixtures("semantic_layers_enabled")
@pytest.mark.asyncio
async def test_complete_catalog_has_no_refusals(mcp_server: FastMCP) -> None:
    """Healthy discovery explicitly distinguishes a complete catalog."""
    client: Client
    daos: tuple[MagicMock, MagicMock, MagicMock]
    with _patched_dataset_search([_make_dataset()]) as daos:
        daos[1].find_accessible.return_value = [_make_view(6)]
        async with Client(mcp_server) as client:
            result: CallToolResult = await client.call_tool(
                "list_metrics", {"request": {}}
            )
    data: dict[str, Any] = json.loads(result.content[0].text)
    assert {metric["source"] for metric in data["metrics"]} == {"builtin", "external"}
    assert data["incomplete"] is False
    assert data["refused_views"] == []


@pytest.mark.parametrize("source", ["builtin", "external"])
@pytest.mark.parametrize("search", ["Gross Margin", "  gRoSs MaRgIn  ", "gross_margin"])
def test_search_metric_display_name(source: str, search: str) -> None:
    """Discovery returns both canonical identity and display name for either source."""
    metric = _make_metric("gross_margin")
    metric.verbose_name = "Gross Margin"
    request = ListMetricsRequest(
        search=search, dataset_id=1 if source == "builtin" else None
    )
    if source == "builtin":
        dataset = _make_dataset()
        dataset.metrics = [metric]
        with patch.object(
            list_metrics_module.DatasetDAO, "find_by_id", return_value=dataset
        ):
            results = list_metrics_module._collect_builtin_metrics(request)
    else:
        view = _make_view()
        view.metrics = [metric]
        results = list_metrics_module._collect_view_metrics(view, request)
    assert [(result.name, result.verbose_name) for result in results] == [
        ("gross_margin", "Gross Margin")
    ]


@pytest.mark.parametrize("text", [None, "", "Gross Margin"])
def test_blank_metric_search_is_absent(text: str | None) -> None:
    """Blank search places no constraint even on absent metadata fields."""
    assert list_metrics_module._matches_search(text, "  \t ") is True


@pytest.mark.usefixtures("semantic_layers_enabled")
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "currency",
    [
        None,
        {},
        {"symbol": "EUR", "symbolPosition": "suffix"},
        {"symbol": "AUTO"},
        {"symbol": "credits"},
    ],
)
async def test_external_metric_format_metadata(
    mcp_server: FastMCP, currency: dict[str, str] | None
) -> None:
    """External metric discovery includes provider formats, without null noise."""
    from superset.semantic_layers.models import MetricMetadata

    view = _make_view(5)
    view.metrics = [
        MetricMetadata(
            metric_name="bookings",
            expression="COUNT(*)",
            d3format=",.2f",
            currency=currency,
        )
    ]
    with patch.object(list_metrics_module, "SemanticViewDAO") as dao:
        dao.find_by_id.return_value = view
        async with Client(mcp_server) as client:
            result = await client.call_tool("list_metrics", {"request": {"view_id": 5}})
    data = json.loads(result.content[0].text)
    assert data["success"] is True
    metric = data["metrics"][0]
    assert metric["d3format"] == ",.2f"
    if currency:
        assert metric["currency"]["symbol"] == currency["symbol"]
    else:
        assert "currency" not in metric


@pytest.mark.asyncio
async def test_builtin_metric_format_metadata(mcp_server: FastMCP) -> None:
    """Saved metric discovery exposes currency without changing other metrics."""
    dataset = _make_dataset(42)
    dataset.metrics[1].currency = {"symbol": "USD", "symbolPosition": "prefix"}
    dataset.metrics[1].d3format = ",.2f"
    with patch("superset.daos.dataset.DatasetDAO.find_by_id", return_value=dataset):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "list_metrics", {"request": {"dataset_id": 42}}
            )
    data = json.loads(result.content[0].text)
    assert data["success"] is True
    metrics = {metric["name"]: metric for metric in data["metrics"]}
    assert metrics["revenue"]["currency"] == {
        "symbol": "USD",
        "symbolPosition": "prefix",
    }
    assert metrics["revenue"]["d3format"] == ",.2f"
    assert "currency" not in metrics["count"]
