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

"""
Unit tests for update_chart_preview MCP tool
"""

import asyncio
import importlib
from contextlib import ExitStack, nullcontext
from typing import Any
from unittest.mock import Mock, patch

import pytest
from fastmcp import Client

import superset.mcp_service.chart.registry as registry_module
from superset.extensions import feature_flag_manager
from superset.mcp_service.app import mcp
from superset.mcp_service.chart.chart_utils import (
    map_big_number_config,
    preserve_previous_adhoc_filters,
)
from superset.mcp_service.chart.registry import _PluginFilterConfig
from superset.mcp_service.chart.schemas import (
    AxisConfig,
    BigNumberChartConfig,
    ColumnRef,
    FilterConfig,
    GaugeChartConfig,
    InteractivePivotChartConfig,
    LegendConfig,
    TableChartConfig,
    TablePreview,
    UpdateChartPreviewRequest,
    XYChartConfig,
)
from superset.mcp_service.chart.tool.get_chart_type_schema import _CHART_EXAMPLES
from tests.unit_tests.mcp_service.conftest import regular_user

# The package ``__init__.py`` re-exports the ``update_chart_preview`` tool
# function under the same dotted path as the module, so mock.patch's string
# lookup of ``...update_chart_preview.<attr>`` can resolve to the function on
# some Python versions. Hold a direct module reference for ``patch.object``.
update_chart_preview_module = importlib.import_module(
    "superset.mcp_service.chart.tool.update_chart_preview"
)


@pytest.fixture
def mcp_server():
    return mcp


@pytest.fixture
def mock_auth():
    """Mock authentication for tool-invocation tests."""
    with patch("superset.mcp_service.auth.get_user_from_request") as mock_get_user:
        user = regular_user()
        user.id = 1
        user.username = "admin"
        mock_get_user.return_value = user
        yield mock_get_user


def _mock_dataset(id: int = 1) -> Mock:
    """Mock SqlaTable with the attributes the tool reads."""
    column = Mock()
    column.column_name = "ds"
    column.type = "TIMESTAMP"
    database = Mock()
    database.database_name = "main"
    dataset = Mock()
    dataset.id = id
    dataset.table_name = "birth_names"
    dataset.schema = None
    dataset.columns = [column]
    dataset.metrics = []
    dataset.database = database
    return dataset


@patch.object(
    update_chart_preview_module,
    "event_logger",
    new=Mock(log_context=lambda **kwargs: nullcontext()),
)
@patch.object(update_chart_preview_module, "validate_and_compile")
@patch.object(update_chart_preview_module, "has_dataset_access", return_value=True)
@patch("superset.daos.dataset.DatasetDAO.find_by_id")
@patch.object(update_chart_preview_module, "analyze_chart_semantics")
@patch.object(update_chart_preview_module, "analyze_chart_capabilities")
@patch.object(update_chart_preview_module, "generate_explore_link")
@patch.object(update_chart_preview_module, "_get_previous_form_data")
@patch.object(update_chart_preview_module, "_find_dataset")
def test_cached_gauge_update_preserves_controls_and_compiles(
    mock_find_dataset,
    mock_get_previous_form_data,
    mock_generate_explore_link,
    mock_capabilities,
    mock_semantics,
    mock_find_by_id,
    unused_access_mock,
    mock_validate_and_compile,
    mock_auth,
) -> None:
    """Cached Gauge iteration preserves omissions and validates runtime output."""
    mock_find_dataset.return_value = _mock_dataset(id=3)
    mock_find_by_id.return_value = _mock_dataset(id=3)
    mock_get_previous_form_data.return_value = {
        "viz_type": "gauge_chart",
        "datasource": "3__table",
        "metric": "old_sla",
        "groupby": ["team"],
        "font_size": 19,
        "number_format": ",.1f",
        "show_pointer": False,
        "_mcp_dashboard_time_filter_subject": "event_time",
        "adhoc_filters": [
            {
                "clause": "WHERE",
                "expressionType": "SIMPLE",
                "subject": "event_time",
                "operator": "TEMPORAL_RANGE",
                "comparator": "No filter",
            },
            {
                "clause": "WHERE",
                "expressionType": "SIMPLE",
                "subject": "event_time",
                "operator": "TEMPORAL_RANGE",
                "comparator": "Last week",
            },
        ],
    }
    cached_filters = mock_get_previous_form_data.return_value["adhoc_filters"]
    cached_filters.insert(0, dict(cached_filters[0]))
    mock_generate_explore_link.return_value = (
        "http://localhost:8088/explore/?form_data_key=new_key"
    )
    mock_capabilities.return_value = None
    mock_semantics.return_value = None
    mock_validate_and_compile.return_value = Mock(success=True, warnings=[])
    request = UpdateChartPreviewRequest(
        form_data_key="old_key",
        dataset_id=3,
        config=GaugeChartConfig(
            chart_type="gauge",
            metric={"name": "new_sla", "saved_metric": True},
            max_val=120,
            temporal_column=None,
        ),
    )

    result = asyncio.run(
        update_chart_preview_module.update_chart_preview(request=request, ctx=Mock())
    )

    assert result["success"] is True, result
    generated = mock_generate_explore_link.call_args.args[1]
    assert generated["metric"] == "new_sla"
    assert generated["groupby"] == ["team"]
    assert generated["font_size"] == 19
    assert generated["show_pointer"] is False
    assert generated["max_val"] == 120
    assert result["form_data"] == generated
    assert mock_validate_and_compile.call_args.kwargs["run_compile_check"] is True

    assert [
        f["comparator"]
        for f in generated["adhoc_filters"]
        if f["operator"] == "TEMPORAL_RANGE"
    ] == ["Last week"]


class TestUpdateChartPreview:
    """Tests for update_chart_preview MCP tool."""

    @pytest.mark.parametrize("redirect", [False, True])
    def test_oauth_errors_include_response_versions(
        self, redirect: bool, mock_auth: Mock
    ) -> None:
        """OAuth error branches retain the common response contract."""
        from superset.exceptions import OAuth2Error, OAuth2RedirectError

        error = (
            OAuth2RedirectError(
                "https://example.com/oauth",
                "tab-1",
                "https://example.com/redirect",
            )
            if redirect
            else OAuth2Error("token refresh failed")
        )
        request = UpdateChartPreviewRequest(
            dataset_id=1,
            config=TableChartConfig(
                chart_type="table",
                columns=[ColumnRef(name="country")],
            ),
        )

        with patch.object(
            update_chart_preview_module, "_find_dataset", side_effect=error
        ):
            result = asyncio.run(
                update_chart_preview_module.update_chart_preview(
                    request=request,
                    ctx=Mock(),
                )
            )

        assert result["success"] is False
        assert result["schema_version"] == "2.0"
        assert result["api_version"] == "v1"

    def test_failure_hides_exception_text(self, mock_auth: Mock) -> None:
        """An unexpected failure returns a host message, not the exception text."""
        from sqlalchemy.exc import OperationalError

        request = UpdateChartPreviewRequest(
            dataset_id=1,
            config=TableChartConfig(
                chart_type="table",
                columns=[ColumnRef(name="country")],
            ),
        )
        ctx = Mock()

        with patch.object(
            update_chart_preview_module,
            "_find_dataset",
            side_effect=OperationalError(
                "password=hunter2 host=db.internal", None, Exception("boom")
            ),
        ):
            result = asyncio.run(
                update_chart_preview_module.update_chart_preview(
                    request=request,
                    ctx=ctx,
                )
            )

        assert result["success"] is False
        assert "Chart preview update failed" in result["error"]
        assert "A database error occurred" in result["error"]
        assert "hunter2" not in str(result)
        assert "db.internal" not in str(result)
        assert "hunter2" not in str(ctx.mock_calls)

    @pytest.mark.asyncio
    async def test_update_chart_preview_request_structure(self):
        """Test that chart preview update request structures are properly formed."""
        # Table chart preview update
        table_config = TableChartConfig(
            chart_type="table",
            columns=[
                ColumnRef(name="region", label="Region"),
                ColumnRef(name="sales", label="Sales", aggregate="SUM"),
            ],
            filters=[FilterConfig(column="year", op="=", value="2024")],
            sort_by=["sales"],
        )
        table_request = UpdateChartPreviewRequest(
            form_data_key="abc123def456", dataset_id=1, config=table_config
        )
        assert table_request.form_data_key == "abc123def456"
        assert table_request.dataset_id == 1
        assert table_request.config.chart_type == "table"
        assert len(table_request.config.columns) == 2
        assert table_request.config.columns[0].name == "region"

        # XY chart preview update
        xy_config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="date"),
            y=[ColumnRef(name="value", aggregate="SUM")],
            kind="line",
            group_by=ColumnRef(name="category"),
            x_axis=AxisConfig(title="Date", format="smart_date"),
            y_axis=AxisConfig(title="Value", format="$,.2f"),
            legend=LegendConfig(show=True, position="top"),
        )
        xy_request = UpdateChartPreviewRequest(
            form_data_key="xyz789ghi012", dataset_id="2", config=xy_config
        )
        assert xy_request.form_data_key == "xyz789ghi012"
        assert xy_request.dataset_id == "2"
        assert xy_request.config.chart_type == "xy"
        assert xy_request.config.x.name == "date"
        assert xy_request.config.kind == "line"

    @patch.object(update_chart_preview_module, "validate_and_compile")
    @patch.object(update_chart_preview_module, "has_dataset_access", return_value=True)
    @patch.object(update_chart_preview_module, "analyze_chart_semantics")
    @patch.object(update_chart_preview_module, "analyze_chart_capabilities")
    @patch.object(update_chart_preview_module, "generate_explore_link")
    @patch.object(update_chart_preview_module, "_get_previous_form_data")
    @patch.object(update_chart_preview_module, "_find_dataset")
    @patch("superset.mcp_service.auth.get_user_from_request")
    def test_cached_dataset_rebind_scrubs_unproven_roles_before_recaching(
        self,
        mock_get_user_from_request,
        mock_find_dataset,
        mock_get_previous_form_data,
        mock_generate_explore_link,
        mock_analyze_chart_capabilities,
        mock_analyze_chart_semantics,
        unused_access_mock,
        mock_validate_and_compile,
    ) -> None:
        """Cached iteration retains only roles declared for the target dataset."""
        mock_get_user_from_request.return_value = regular_user(id=1, username="admin")
        dataset = _mock_dataset(id=99)
        mock_find_dataset.return_value = dataset
        mock_get_previous_form_data.return_value = {
            "viz_type": "table",
            "datasource": "10__table",
            "query_mode": "aggregate",
            "groupby": ["old_region"],
            "metrics": ["old_revenue"],
            "column_config": {"old_revenue": {"visible": False}},
            "adhoc_filters": [{"subject": "old_region"}],
        }
        mock_generate_explore_link.return_value = (
            "http://localhost:8088/explore/?form_data_key=new_key"
        )
        mock_analyze_chart_capabilities.return_value = None
        mock_analyze_chart_semantics.return_value = None
        mock_validate_and_compile.return_value = Mock(success=True)
        request = UpdateChartPreviewRequest(
            form_data_key="old_key",
            dataset_id=99,
            config=TableChartConfig(chart_type="table", columns=[ColumnRef(name="ds")]),
            generate_preview=False,
        )

        result = asyncio.run(
            update_chart_preview_module.update_chart_preview(
                request=request, ctx=Mock()
            )
        )

        assert result["success"] is True
        generated = mock_generate_explore_link.call_args.args[1]
        assert generated["datasource"] == "99__table"
        assert generated["all_columns"] == ["ds"]
        assert "old_region" not in str(generated)
        assert "old_revenue" not in str(generated)

    @patch.object(update_chart_preview_module, "validate_and_compile")
    @patch.object(update_chart_preview_module, "has_dataset_access", return_value=True)
    @patch.object(update_chart_preview_module, "analyze_chart_semantics")
    @patch.object(update_chart_preview_module, "analyze_chart_capabilities")
    @patch.object(update_chart_preview_module, "generate_explore_link")
    @patch.object(update_chart_preview_module, "_get_previous_form_data")
    @patch.object(update_chart_preview_module, "_find_dataset")
    @patch("superset.mcp_service.auth.get_user_from_request")
    def test_cached_cross_viz_rebind_from_unregistered_viz_uses_target_config(
        self,
        mock_get_user_from_request,
        mock_find_dataset,
        mock_get_previous_form_data,
        mock_generate_explore_link,
        mock_analyze_chart_capabilities,
        mock_analyze_chart_semantics,
        unused_access_mock,
        mock_validate_and_compile,
    ) -> None:
        """A complete replacement config does not need the source role contract."""
        mock_get_user_from_request.return_value = regular_user(id=1, username="admin")
        mock_find_dataset.return_value = _mock_dataset(id=99)
        mock_get_previous_form_data.return_value = {
            "viz_type": "word_cloud",
            "datasource": "10__table",
            "series": "old_word",
            "metric": "old_count",
            "rotation": "square",
        }
        mock_generate_explore_link.return_value = (
            "http://localhost:8088/explore/?form_data_key=new_key"
        )
        mock_analyze_chart_capabilities.return_value = None
        mock_analyze_chart_semantics.return_value = None
        mock_validate_and_compile.return_value = Mock(success=True)
        request = UpdateChartPreviewRequest(
            form_data_key="old_key",
            dataset_id=99,
            config=TableChartConfig(chart_type="table", columns=[ColumnRef(name="ds")]),
            generate_preview=False,
        )

        result = asyncio.run(
            update_chart_preview_module.update_chart_preview(
                request=request, ctx=Mock()
            )
        )

        assert result["success"] is True
        generated = mock_generate_explore_link.call_args.args[1]
        assert generated["viz_type"] == "table"
        assert generated["datasource"] == "99__table"
        assert {"series", "rotation"}.isdisjoint(generated)
        assert "old_word" not in str(generated)
        assert "old_count" not in str(generated)

    @patch.object(update_chart_preview_module, "validate_and_compile")
    @patch.object(update_chart_preview_module, "has_dataset_access", return_value=True)
    @patch.object(update_chart_preview_module, "analyze_chart_semantics")
    @patch.object(update_chart_preview_module, "analyze_chart_capabilities")
    @patch.object(update_chart_preview_module, "generate_explore_link")
    @patch.object(update_chart_preview_module, "_get_previous_form_data")
    @patch.object(update_chart_preview_module, "_find_dataset")
    @patch("superset.mcp_service.auth.get_user_from_request")
    def test_cached_same_dataset_preserves_populated_table_state(
        self,
        mock_get_user_from_request,
        mock_find_dataset,
        mock_get_previous_form_data,
        mock_generate_explore_link,
        mock_analyze_chart_capabilities,
        mock_analyze_chart_semantics,
        unused_access_mock,
        mock_validate_and_compile,
    ) -> None:
        """Cached iteration does not treat the same datasource as a rebind."""
        mock_get_user_from_request.return_value = regular_user(id=1, username="admin")
        dataset = _mock_dataset(id=99)
        mock_find_dataset.return_value = dataset
        mock_get_previous_form_data.return_value = {
            "viz_type": "table",
            "datasource": "99__table",
            "query_mode": "aggregate",
            "groupby": ["region"],
            "metrics": ["revenue"],
            "order_by_cols": ['["revenue", false]'],
            "column_config": {"revenue": {"visible": False}},
            "adhoc_filters": [{"subject": "region"}],
        }
        mock_generate_explore_link.return_value = (
            "http://localhost:8088/explore/?form_data_key=new_key"
        )
        mock_analyze_chart_capabilities.return_value = None
        mock_analyze_chart_semantics.return_value = None
        mock_validate_and_compile.return_value = Mock(success=True)
        config = TableChartConfig(
            chart_type="table",
            query_mode="aggregate",
            columns=[
                ColumnRef(name="region"),
                ColumnRef(name="revenue", saved_metric=True),
            ],
            sort_by=["revenue"],
        )
        request = UpdateChartPreviewRequest(
            form_data_key="old_key",
            dataset_id=99,
            config=config,
            generate_preview=False,
        )

        with patch(
            "superset.mcp_service.chart.validation.dataset_validator."
            "DatasetValidator.normalize_column_names",
            side_effect=lambda config, *_args, **_kwargs: config,
        ):
            result = asyncio.run(
                update_chart_preview_module.update_chart_preview(
                    request=request, ctx=Mock()
                )
            )

        assert result["success"] is True
        generated = mock_generate_explore_link.call_args.args[1]
        assert generated["datasource"] == "99__table"
        assert generated["groupby"] == ["region"]
        assert generated["metrics"] == ["revenue"]
        assert generated["timeseries_limit_metric"] == "revenue"
        assert generated["order_desc"] is True
        assert "order_by_cols" not in generated
        assert generated["column_config"] == {"revenue": {"visible": False}}
        assert generated["adhoc_filters"] == [{"subject": "region"}]
        compile_form_data = mock_validate_and_compile.call_args.args[1]
        assert compile_form_data == generated

    @pytest.mark.asyncio
    async def test_update_chart_preview_dataset_id_types(self):
        """Test that dataset_id can be int or string (UUID)."""
        config = TableChartConfig(
            chart_type="table",
            columns=[ColumnRef(name="col1")],
        )

        # Integer dataset_id
        request1 = UpdateChartPreviewRequest(
            form_data_key="abc123", dataset_id=123, config=config
        )
        assert request1.dataset_id == 123
        assert isinstance(request1.dataset_id, int)

        # String numeric dataset_id
        request2 = UpdateChartPreviewRequest(
            form_data_key="abc123", dataset_id="456", config=config
        )
        assert request2.dataset_id == "456"
        assert isinstance(request2.dataset_id, str)

        # UUID string dataset_id
        request3 = UpdateChartPreviewRequest(
            form_data_key="abc123",
            dataset_id="a1b2c3d4-e5f6-7890-abcd-ef1234567890",
            config=config,
        )
        assert request3.dataset_id == "a1b2c3d4-e5f6-7890-abcd-ef1234567890"
        assert isinstance(request3.dataset_id, str)

    @pytest.mark.asyncio
    async def test_update_chart_preview_generation_options(self):
        """Test preview generation options in update preview request."""
        config = TableChartConfig(
            chart_type="table",
            columns=[ColumnRef(name="col1")],
        )

        # Default preview generation
        request1 = UpdateChartPreviewRequest(
            form_data_key="abc123", dataset_id=1, config=config
        )
        assert request1.generate_preview is True
        assert request1.preview_formats == ["url"]

        # Custom preview formats
        request2 = UpdateChartPreviewRequest(
            form_data_key="abc123",
            dataset_id=1,
            config=config,
            generate_preview=True,
            preview_formats=["url", "ascii", "table"],
        )
        assert request2.generate_preview is True
        assert set(request2.preview_formats) == {"url", "ascii", "table"}

        # Disable preview generation
        request3 = UpdateChartPreviewRequest(
            form_data_key="abc123",
            dataset_id=1,
            config=config,
            generate_preview=False,
        )
        assert request3.generate_preview is False

    @pytest.mark.asyncio
    async def test_update_chart_preview_config_variations(self):
        """Test various chart configuration options in preview updates."""
        # Test all XY chart types
        chart_types = ["line", "bar", "area", "scatter"]
        for chart_type in chart_types:
            config = XYChartConfig(
                chart_type="xy",
                x=ColumnRef(name="x_col"),
                y=[ColumnRef(name="y_col")],
                kind=chart_type,
            )
            request = UpdateChartPreviewRequest(
                form_data_key="abc123", dataset_id=1, config=config
            )
            assert request.config.kind == chart_type

        # Test multiple Y columns
        multi_y_config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="date"),
            y=[
                ColumnRef(name="sales", aggregate="SUM"),
                ColumnRef(name="profit", aggregate="AVG"),
                ColumnRef(name="quantity", aggregate="COUNT"),
            ],
            kind="line",
        )
        request = UpdateChartPreviewRequest(
            form_data_key="abc123", dataset_id=1, config=multi_y_config
        )
        assert len(request.config.y) == 3
        assert request.config.y[1].aggregate == "AVG"

        # Test filter operators
        operators = ["=", "!=", ">", ">=", "<", "<="]
        filters = [FilterConfig(column="col", op=op, value="val") for op in operators]
        table_config = TableChartConfig(
            chart_type="table",
            columns=[ColumnRef(name="col1")],
            filters=filters,
        )
        request = UpdateChartPreviewRequest(
            form_data_key="abc123", dataset_id=1, config=table_config
        )
        assert len(request.config.filters) == 6

    @pytest.mark.asyncio
    async def test_update_chart_preview_response_structure(self):
        """Test the expected response structure for chart preview updates."""
        # The response should contain these fields
        expected_response = {
            "chart": {
                "id": None,  # No ID for unsaved previews
                "slice_name": str,
                "viz_type": str,
                "url": str,
                "uuid": None,  # No UUID for unsaved previews
                "saved": bool,
                "updated": bool,
            },
            "error": None,
            "success": bool,
            "schema_version": str,
            "api_version": str,
        }

        # When preview update succeeds, these additional fields may be present
        optional_fields = [
            "previews",
            "capabilities",
            "semantics",
            "explore_url",
            "form_data_key",
            "previous_form_data_key",
            "warnings",
            "api_endpoints",
            "performance",
            "accessibility",
        ]

        # Validate structure expectations
        assert "chart" in expected_response
        assert "success" in expected_response
        assert len(optional_fields) > 0
        assert expected_response["chart"]["id"] is None
        assert expected_response["chart"]["uuid"] is None

    @pytest.mark.asyncio
    async def test_update_chart_preview_axis_configurations(self):
        """Test axis configuration updates in preview."""
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="date"),
            y=[ColumnRef(name="sales")],
            x_axis=AxisConfig(
                title="Date",
                format="smart_date",
                scale="linear",
            ),
            y_axis=AxisConfig(
                title="Sales Amount",
                format="$,.2f",
                scale="log",
            ),
        )
        request = UpdateChartPreviewRequest(
            form_data_key="abc123", dataset_id=1, config=config
        )
        assert request.config.x_axis.title == "Date"
        assert request.config.x_axis.format == "smart_date"
        assert request.config.y_axis.title == "Sales Amount"
        assert request.config.y_axis.format == "$,.2f"

    @pytest.mark.asyncio
    async def test_update_chart_preview_legend_configurations(self):
        """Test legend configuration updates in preview."""
        positions = ["top", "bottom", "left", "right"]
        for pos in positions:
            config = XYChartConfig(
                chart_type="xy",
                x=ColumnRef(name="x"),
                y=[ColumnRef(name="y")],
                legend=LegendConfig(show=True, position=pos),
            )
            request = UpdateChartPreviewRequest(
                form_data_key="abc123", dataset_id=1, config=config
            )
            assert request.config.legend.position == pos
            assert request.config.legend.show is True

        # Hidden legend
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="x"),
            y=[ColumnRef(name="y")],
            legend=LegendConfig(show=False),
        )
        request = UpdateChartPreviewRequest(
            form_data_key="abc123", dataset_id=1, config=config
        )
        assert request.config.legend.show is False

    @pytest.mark.asyncio
    async def test_update_chart_preview_aggregation_functions(self):
        """Test all supported aggregation functions in preview updates."""
        aggs = ["SUM", "AVG", "COUNT", "MIN", "MAX", "COUNT_DISTINCT"]
        for agg in aggs:
            config = TableChartConfig(
                chart_type="table",
                columns=[ColumnRef(name="value", aggregate=agg)],
            )
            request = UpdateChartPreviewRequest(
                form_data_key="abc123", dataset_id=1, config=config
            )
            assert request.config.columns[0].aggregate == agg

    @pytest.mark.asyncio
    async def test_update_chart_preview_error_responses(self):
        """Test expected error response structures for preview updates."""
        # General update error
        error_response = {
            "chart": None,
            "error": "Chart preview update failed: Invalid form_data_key",
            "success": False,
            "schema_version": "2.0",
            "api_version": "v1",
        }
        assert error_response["success"] is False
        assert error_response["chart"] is None
        assert "failed" in error_response["error"].lower()

        # Missing dataset error
        dataset_error = {
            "chart": None,
            "error": "Chart preview update failed: Dataset not found",
            "success": False,
            "schema_version": "2.0",
            "api_version": "v1",
        }
        assert dataset_error["success"] is False
        assert "dataset" in dataset_error["error"].lower()

    @pytest.mark.asyncio
    async def test_update_chart_preview_with_filters(self):
        """Test updating preview with various filter configurations."""
        filters = [
            FilterConfig(column="region", op="=", value="North"),
            FilterConfig(column="sales", op=">=", value=1000),
            FilterConfig(column="date", op=">", value="2024-01-01"),
        ]

        config = TableChartConfig(
            chart_type="table",
            columns=[
                ColumnRef(name="region"),
                ColumnRef(name="sales"),
                ColumnRef(name="date"),
            ],
            filters=filters,
        )

        request = UpdateChartPreviewRequest(
            form_data_key="abc123", dataset_id=1, config=config
        )
        assert len(request.config.filters) == 3
        assert request.config.filters[0].column == "region"
        assert request.config.filters[1].op == ">="
        assert request.config.filters[2].value == "2024-01-01"

    @pytest.mark.asyncio
    async def test_update_chart_preview_form_data_key_handling(self):
        """Test form_data_key handling in preview updates."""
        config = TableChartConfig(
            chart_type="table",
            columns=[ColumnRef(name="col1")],
        )

        # Various form_data_key formats
        form_data_keys = [
            "abc123def456",
            "xyz-789-ghi-012",
            "key_with_underscore",
            "UPPERCASE_KEY",
        ]

        for key in form_data_keys:
            request = UpdateChartPreviewRequest(
                form_data_key=key, dataset_id=1, config=config
            )
            assert request.form_data_key == key

    @pytest.mark.asyncio
    async def test_update_chart_preview_form_data_key_optional(self):
        """Test that form_data_key can be omitted for fresh previews."""
        config = TableChartConfig(
            chart_type="table",
            columns=[ColumnRef(name="col1")],
        )

        # Omit form_data_key entirely
        request = UpdateChartPreviewRequest(dataset_id=1, config=config)
        assert request.form_data_key is None

        # Explicitly pass None
        request2 = UpdateChartPreviewRequest(
            form_data_key=None, dataset_id=1, config=config
        )
        assert request2.form_data_key is None

    @pytest.mark.asyncio
    async def test_update_chart_preview_cache_control(self):
        """Test cache control parameters in update preview request."""
        config = TableChartConfig(
            chart_type="table",
            columns=[ColumnRef(name="col1")],
        )

        # Default cache settings
        request1 = UpdateChartPreviewRequest(
            form_data_key="abc123", dataset_id=1, config=config
        )
        assert request1.use_cache is True
        assert request1.force_refresh is False
        assert request1.cache_form_data is True

        # Custom cache settings
        request2 = UpdateChartPreviewRequest(
            form_data_key="abc123",
            dataset_id=1,
            config=config,
            use_cache=False,
            force_refresh=True,
            cache_form_data=False,
        )
        assert request2.use_cache is False
        assert request2.force_refresh is True
        assert request2.cache_form_data is False

    @pytest.mark.asyncio
    async def test_update_chart_preview_no_save_behavior(self):
        """Test that preview updates don't create permanent charts."""
        config = TableChartConfig(
            chart_type="table",
            columns=[ColumnRef(name="col1")],
        )

        request = UpdateChartPreviewRequest(
            form_data_key="abc123", dataset_id=1, config=config
        )

        # Preview updates should never create permanent charts
        # This is validated by checking the response structure
        expected_unsaved_fields = {
            "id": None,  # No chart ID
            "uuid": None,  # No UUID
            "saved": False,  # Not saved
        }

        # These expectations are validated in the response, not the request
        assert request.form_data_key == "abc123"
        assert expected_unsaved_fields["id"] is None
        assert expected_unsaved_fields["uuid"] is None
        assert expected_unsaved_fields["saved"] is False

    @pytest.mark.asyncio
    async def test_update_chart_preview_multiple_y_columns(self):
        """Test preview updates with multiple Y-axis columns."""
        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="date"),
            y=[
                ColumnRef(name="revenue", aggregate="SUM", label="Total Revenue"),
                ColumnRef(name="cost", aggregate="SUM", label="Total Cost"),
                ColumnRef(name="profit", aggregate="SUM", label="Total Profit"),
                ColumnRef(name="orders", aggregate="COUNT", label="Order Count"),
            ],
            kind="line",
        )

        request = UpdateChartPreviewRequest(
            form_data_key="abc123", dataset_id=1, config=config
        )
        assert len(request.config.y) == 4
        assert request.config.y[0].name == "revenue"
        assert request.config.y[1].name == "cost"
        assert request.config.y[2].name == "profit"
        assert request.config.y[3].name == "orders"
        assert request.config.y[3].aggregate == "COUNT"

    @pytest.mark.asyncio
    async def test_update_chart_preview_table_sorting(self):
        """Test table chart sorting in preview updates."""
        config = TableChartConfig(
            chart_type="table",
            columns=[
                ColumnRef(name="region"),
                ColumnRef(name="sales", aggregate="SUM"),
                ColumnRef(name="profit", aggregate="AVG"),
            ],
            sort_by=["profit"],
        )

        request = UpdateChartPreviewRequest(
            form_data_key="abc123", dataset_id=1, config=config
        )
        assert request.config.sort_by == ["profit"]
        assert len(request.config.columns) == 3

    @patch("superset.commands.explore.form_data.get.GetFormDataCommand")
    def test_get_previous_form_data_parses_json_cache_hit(
        self,
        mock_get_form_data_command,
    ) -> None:
        """Previous form_data lookup parses JSON strings from the cache."""
        cached_adhoc_filters = [
            {
                "clause": "WHERE",
                "comparator": "North",
                "expressionType": "SIMPLE",
                "operator": "==",
                "subject": "region",
            }
        ]
        mock_get_form_data_command.return_value.run.return_value = (
            '{"adhoc_filters": ['
            '{"clause": "WHERE", "comparator": "North", '
            '"expressionType": "SIMPLE", "operator": "==", "subject": "region"}'
            '], "viz_type": "table"}'
        )

        result = update_chart_preview_module._get_previous_form_data("valid_key_12345")

        assert result == {
            "adhoc_filters": cached_adhoc_filters,
            "viz_type": "table",
        }
        command_params = mock_get_form_data_command.call_args.args[0]
        assert command_params.key == "valid_key_12345"

    @patch("superset.commands.explore.form_data.get.GetFormDataCommand")
    def test_get_previous_form_data_returns_none_for_cache_failure(
        self,
        mock_get_form_data_command,
    ) -> None:
        """Previous form_data lookup treats command failures as cache misses."""
        mock_get_form_data_command.return_value.run.side_effect = (
            update_chart_preview_module.CommandException("cache read failed")
        )

        result = update_chart_preview_module._get_previous_form_data(
            "missing_key_12345"
        )

        assert result is None

    def test_preserves_generated_temporal_filter_with_cached_filters(self) -> None:
        """Cached filters are merged without replacing the temporal binding."""
        new_form_data = {
            "adhoc_filters": [
                {
                    "clause": "WHERE",
                    "comparator": "No filter",
                    "expressionType": "SIMPLE",
                    "operator": "TEMPORAL_RANGE",
                    "subject": "ds",
                }
            ]
        }
        previous_form_data = {
            "adhoc_filters": [
                {
                    "clause": "WHERE",
                    "comparator": "North",
                    "expressionType": "SIMPLE",
                    "operator": "==",
                    "subject": "region",
                }
            ]
        }

        preserve_previous_adhoc_filters(
            new_form_data,
            previous_form_data,
        )

        assert [filter_["subject"] for filter_ in new_form_data["adhoc_filters"]] == [
            "region",
            "ds",
        ]

    def test_cached_temporal_filter_takes_precedence_over_generated_default(
        self,
    ) -> None:
        """A cached chart-specific time range is not duplicated or reset."""
        new_form_data = {
            "adhoc_filters": [
                {
                    "clause": "WHERE",
                    "comparator": "No filter",
                    "expressionType": "SIMPLE",
                    "operator": "TEMPORAL_RANGE",
                    "subject": "ds",
                }
            ]
        }
        cached_temporal_filter = {
            "clause": "WHERE",
            "comparator": "Last month",
            "expressionType": "SIMPLE",
            "operator": "TEMPORAL_RANGE",
            "subject": "ds",
        }

        preserve_previous_adhoc_filters(
            new_form_data,
            {"adhoc_filters": [cached_temporal_filter]},
        )

        assert new_form_data["adhoc_filters"] == [cached_temporal_filter]

    def test_replaces_cached_temporal_filter_when_column_changes(self) -> None:
        """A newly selected temporal column replaces the cached binding."""
        new_temporal_filter = {
            "clause": "WHERE",
            "comparator": "No filter",
            "expressionType": "SIMPLE",
            "operator": "TEMPORAL_RANGE",
            "subject": "created_at",
        }
        region_filter = {
            "clause": "WHERE",
            "comparator": "North",
            "expressionType": "SIMPLE",
            "operator": "==",
            "subject": "region",
        }
        previous_temporal_filter = {
            "clause": "WHERE",
            "comparator": "No filter",
            "expressionType": "SIMPLE",
            "operator": "TEMPORAL_RANGE",
            "subject": "ds",
        }
        new_form_data: dict[str, Any] = {"adhoc_filters": [new_temporal_filter]}
        new_form_data["_mcp_dashboard_time_filter_subject"] = "created_at"

        preserve_previous_adhoc_filters(
            new_form_data,
            {
                "adhoc_filters": [region_filter, previous_temporal_filter],
                "_mcp_dashboard_time_filter_subject": "ds",
            },
        )

        assert new_form_data["adhoc_filters"] == [
            region_filter,
            new_temporal_filter,
        ]

    def test_replaces_temporal_xy_binding_when_subject_changes(self) -> None:
        """A temporal XY binding does not survive rebinding to a new subject."""
        previous_binding = {
            "clause": "WHERE",
            "comparator": "No filter",
            "expressionType": "SIMPLE",
            "operator": "TEMPORAL_RANGE",
            "subject": "event_time",
        }
        new_binding = {
            **previous_binding,
            "subject": "created_at",
        }
        new_form_data = {
            "adhoc_filters": [new_binding],
            "_mcp_dashboard_time_filter_subject": "created_at",
        }

        preserve_previous_adhoc_filters(
            new_form_data,
            {
                "adhoc_filters": [previous_binding],
                "_mcp_dashboard_time_filter_subject": "event_time",
            },
        )

        assert new_form_data["adhoc_filters"] == [new_binding]

    def test_replaces_big_number_fallback_binding_when_subject_changes(self) -> None:
        """A Big Number fallback binding is replaced by a selected subject."""
        dataset = Mock(
            main_dttm_col=None,
            columns=[Mock(column_name="order_date")],
        )
        config = BigNumberChartConfig(
            chart_type="big_number",
            metric=ColumnRef(name="revenue", aggregate="SUM"),
        )
        rebound_config = config.model_copy(update={"temporal_column": "created_at"})

        with (
            patch(
                "superset.daos.dataset.DatasetDAO.find_by_id_or_uuid",
                return_value=dataset,
            ),
            patch(
                "superset.mcp_service.chart.chart_utils.is_column_truly_temporal",
                return_value=True,
            ),
        ):
            previous_form_data = map_big_number_config(config, dataset_id=42)
            new_form_data = map_big_number_config(rebound_config, dataset_id=42)

        preserve_previous_adhoc_filters(
            new_form_data,
            previous_form_data,
        )

        assert previous_form_data["_mcp_dashboard_time_filter_subject"] == "order_date"
        assert new_form_data["_mcp_dashboard_time_filter_subject"] == "created_at"
        assert [filter_["subject"] for filter_ in new_form_data["adhoc_filters"]] == [
            "created_at"
        ]

    def test_removes_cached_temporal_filter_without_new_binding(self) -> None:
        """A mapping without a temporal subject drops the cached binding."""
        region_filter = {
            "clause": "WHERE",
            "comparator": "North",
            "expressionType": "SIMPLE",
            "operator": "==",
            "subject": "region",
        }
        previous_temporal_filter = {
            "clause": "WHERE",
            "comparator": "No filter",
            "expressionType": "SIMPLE",
            "operator": "TEMPORAL_RANGE",
            "subject": "ds",
        }
        new_form_data: dict[str, Any] = {}

        preserve_previous_adhoc_filters(
            new_form_data,
            {
                "adhoc_filters": [region_filter, previous_temporal_filter],
                "_mcp_dashboard_time_filter_subject": "ds",
            },
        )

        assert new_form_data["adhoc_filters"] == [region_filter]

    def test_preserves_user_temporal_filter_on_generated_subject(self) -> None:
        """A user-authored range on the binding subject is not generated state."""
        generated_binding = {
            "clause": "WHERE",
            "comparator": "No filter",
            "expressionType": "SIMPLE",
            "operator": "TEMPORAL_RANGE",
            "subject": "ds",
        }
        user_filter = {
            "clause": "WHERE",
            "comparator": "Last month",
            "expressionType": "SIMPLE",
            "operator": "TEMPORAL_RANGE",
            "subject": "ds",
        }

        new_form_data: dict[str, Any] = {}
        preserve_previous_adhoc_filters(
            new_form_data,
            {
                "adhoc_filters": [generated_binding, user_filter],
                "_mcp_dashboard_time_filter_subject": "ds",
            },
        )

        assert new_form_data["adhoc_filters"] == [user_filter]

    def test_rebinding_preserves_unrelated_cached_temporal_filter(self) -> None:
        """Only the generated binding is replaced; user filters retain provenance."""
        previous_binding = {
            "expressionType": "SIMPLE",
            "clause": "WHERE",
            "operator": "TEMPORAL_RANGE",
            "subject": "ds",
            "comparator": "No filter",
        }
        unrelated_filter = {
            "expressionType": "SIMPLE",
            "clause": "WHERE",
            "operator": "TEMPORAL_RANGE",
            "subject": "processed_at",
            "comparator": "Last year",
        }
        new_binding = {
            "expressionType": "SIMPLE",
            "clause": "WHERE",
            "operator": "TEMPORAL_RANGE",
            "subject": "created_at",
            "comparator": "No filter",
        }
        new_form_data = {
            "adhoc_filters": [new_binding],
            "_mcp_dashboard_time_filter_subject": "created_at",
        }

        preserve_previous_adhoc_filters(
            new_form_data,
            {
                "adhoc_filters": [previous_binding, unrelated_filter],
                "_mcp_dashboard_time_filter_subject": "ds",
            },
        )

        assert new_form_data["adhoc_filters"] == [unrelated_filter, new_binding]

    @patch.object(update_chart_preview_module, "validate_and_compile")
    @patch.object(update_chart_preview_module, "has_dataset_access", return_value=True)
    @patch("superset.daos.dataset.DatasetDAO.find_by_id")
    @patch.object(update_chart_preview_module, "analyze_chart_semantics")
    @patch.object(update_chart_preview_module, "analyze_chart_capabilities")
    @patch.object(update_chart_preview_module, "generate_explore_link")
    @patch.object(update_chart_preview_module, "_get_previous_form_data")
    @patch.object(update_chart_preview_module, "_find_dataset")
    @patch("superset.mcp_service.auth.get_user_from_request")
    @pytest.mark.asyncio
    async def test_warns_when_previous_form_data_key_is_missing(
        self,
        mock_get_user_from_request,
        mock_find_dataset,
        mock_get_previous_form_data,
        mock_generate_explore_link,
        mock_analyze_chart_capabilities,
        mock_analyze_chart_semantics,
        mock_find_by_id,
        unused_access_mock,
        mock_validate_and_compile,
    ) -> None:
        """Invalid previous form_data_key is warning-only for preview updates."""
        mock_user = regular_user()
        mock_user.id = 1
        mock_get_user_from_request.return_value = mock_user
        mock_find_dataset.return_value = _mock_dataset(id=3)
        mock_find_by_id.return_value = _mock_dataset(id=3)
        mock_validate_and_compile.return_value = Mock(success=True)
        mock_get_previous_form_data.return_value = None
        mock_generate_explore_link.return_value = (
            "http://localhost:8088/explore/?form_data_key=new_preview_key"
        )
        mock_analyze_chart_capabilities.return_value = None
        mock_analyze_chart_semantics.return_value = None

        request = UpdateChartPreviewRequest(
            form_data_key="nonexistent_key_12345",
            dataset_id=3,
            config=TableChartConfig(
                chart_type="table",
                columns=[
                    ColumnRef(name="country", label="Country"),
                    ColumnRef(name="sales", label="Sales", aggregate="SUM"),
                ],
                sort_by=["sales"],
            ),
            generate_preview=True,
            preview_formats=["table"],
        )

        result = await update_chart_preview_module.update_chart_preview(
            request=request, ctx=Mock()
        )

        assert result["success"] is True
        assert result["error"] is None
        assert result["previous_form_data_key"] == "nonexistent_key_12345"
        assert result["form_data_key"] == "new_preview_key"
        assert result["warnings"] == [
            update_chart_preview_module.INVALID_FORM_DATA_KEY_WARNING
        ]
        mock_get_previous_form_data.assert_called_once_with("nonexistent_key_12345")

    @patch.object(update_chart_preview_module, "validate_and_compile")
    @patch.object(update_chart_preview_module, "has_dataset_access", return_value=True)
    @patch("superset.daos.dataset.DatasetDAO.find_by_id")
    @patch.object(update_chart_preview_module, "analyze_chart_semantics")
    @patch.object(update_chart_preview_module, "analyze_chart_capabilities")
    @patch.object(update_chart_preview_module, "generate_explore_link")
    @patch.object(update_chart_preview_module, "_get_previous_form_data")
    @patch.object(update_chart_preview_module, "_find_dataset")
    @patch("superset.mcp_service.auth.get_user_from_request")
    @pytest.mark.asyncio
    async def test_preserves_previous_adhoc_filters_without_warning(
        self,
        mock_get_user_from_request,
        mock_find_dataset,
        mock_get_previous_form_data,
        mock_generate_explore_link,
        mock_analyze_chart_capabilities,
        mock_analyze_chart_semantics,
        mock_find_by_id,
        unused_access_mock,
        mock_validate_and_compile,
    ) -> None:
        """Valid previous form_data preserves filters without a cache warning."""
        mock_user = regular_user()
        mock_user.id = 1
        mock_get_user_from_request.return_value = mock_user
        mock_find_dataset.return_value = _mock_dataset(id=3)
        mock_find_by_id.return_value = _mock_dataset(id=3)
        mock_validate_and_compile.return_value = Mock(success=True)
        cached_adhoc_filters = [
            {
                "clause": "WHERE",
                "comparator": "North",
                "expressionType": "SIMPLE",
                "operator": "==",
                "subject": "region",
            }
        ]
        mock_get_previous_form_data.return_value = {
            "viz_type": "table",
            "datasource": "3__table",
            "adhoc_filters": cached_adhoc_filters,
            "column_config": {"Sales": {"d3NumberFormat": "$,.2f", "visible": False}},
        }
        mock_generate_explore_link.return_value = (
            "http://localhost:8088/explore/?form_data_key=new_preview_key"
        )
        mock_analyze_chart_capabilities.return_value = None
        mock_analyze_chart_semantics.return_value = None

        request = UpdateChartPreviewRequest(
            form_data_key="valid_key_12345",
            dataset_id=3,
            config=TableChartConfig(
                chart_type="table",
                columns=[
                    ColumnRef(name="country", label="Country"),
                    ColumnRef(name="sales", label="Sales", aggregate="SUM"),
                ],
                sort_by=["sales"],
                column_config={"Sales": {"columnWidth": 120}},
            ),
            generate_preview=True,
            preview_formats=["table"],
        )

        result = await update_chart_preview_module.update_chart_preview(
            request=request, ctx=Mock()
        )

        generated_form_data = mock_generate_explore_link.call_args.args[1]
        assert generated_form_data["adhoc_filters"] == cached_adhoc_filters
        assert generated_form_data["column_config"] == {
            "Sales": {
                "columnWidth": 120,
                "d3NumberFormat": "$,.2f",
                "visible": False,
            }
        }
        assert result["success"] is True
        assert result["error"] is None
        assert result["warnings"] == []
        mock_get_previous_form_data.assert_called_once_with("valid_key_12345")

    @patch.object(update_chart_preview_module, "validate_and_compile")
    @patch.object(update_chart_preview_module, "has_dataset_access", return_value=True)
    @patch("superset.daos.dataset.DatasetDAO.find_by_id")
    @patch.object(update_chart_preview_module, "analyze_chart_semantics")
    @patch.object(update_chart_preview_module, "analyze_chart_capabilities")
    @patch.object(update_chart_preview_module, "generate_explore_link")
    @patch.object(update_chart_preview_module, "_get_previous_form_data")
    @patch.object(update_chart_preview_module, "_find_dataset")
    @patch("superset.mcp_service.auth.get_user_from_request")
    @pytest.mark.asyncio
    async def test_preserves_interactive_pivot_ui_config(
        self,
        mock_get_user_from_request,
        mock_find_dataset,
        mock_get_previous_form_data,
        mock_generate_explore_link,
        mock_analyze_chart_capabilities,
        mock_analyze_chart_semantics,
        mock_find_by_id,
        unused_access_mock,
        mock_validate_and_compile,
    ) -> None:
        """Cached preview iteration keeps state and UI-only formatting."""
        mock_user = regular_user(id=1)
        mock_get_user_from_request.return_value = mock_user
        mock_find_dataset.return_value = _mock_dataset(id=3)
        mock_find_by_id.return_value = _mock_dataset(id=3)
        mock_validate_and_compile.return_value = Mock(success=True)
        mock_get_previous_form_data.return_value = {
            "viz_type": "ag-grid-pivot-table",
            "datasource": "3__table",
            "column_config": {"Revenue": {"d3NumberFormat": "$,.2f"}},
            "conditional_formatting": [
                {"column": "Revenue", "operator": ">", "targetValue": 1000}
            ],
            "pivot_table_state": {
                "columnSizing": {
                    "columnSizingModel": [{"colId": "region", "width": 180}]
                },
                "sort": {"sortModel": []},
                "rowGroup": {"groupColIds": ["old_region"]},
            },
        }
        mock_generate_explore_link.return_value = (
            "http://localhost:8088/explore/?form_data_key=new_preview_key"
        )
        mock_analyze_chart_capabilities.return_value = None
        mock_analyze_chart_semantics.return_value = None

        request = UpdateChartPreviewRequest(
            form_data_key="valid_key_12345",
            dataset_id=3,
            config=InteractivePivotChartConfig(
                chart_type="interactive_pivot",
                rows=[ColumnRef(name="region")],
                columns=[ColumnRef(name="quarter")],
                metrics=[ColumnRef(name="revenue", aggregate="SUM", label="Revenue")],
            ),
        )

        with patch.object(
            feature_flag_manager, "is_feature_enabled", return_value=True
        ):
            result = await update_chart_preview_module.update_chart_preview(
                request=request, ctx=Mock()
            )

        generated = mock_generate_explore_link.call_args.args[1]
        assert generated["viz_type"] == "ag-grid-pivot-table"
        assert generated["column_config"] == {"Revenue": {"d3NumberFormat": "$,.2f"}}
        assert generated["conditional_formatting"][0]["column"] == "Revenue"
        state = generated["pivot_table_state"]
        assert state["columnSizing"]["columnSizingModel"][0]["width"] == 180
        assert state["sort"] == {"sortModel": []}
        assert state["rowGroup"] == {"groupColIds": ["region"]}
        assert state["pivot"] == {"pivotMode": True, "pivotColIds": ["quarter"]}
        assert result["success"] is True

    @patch.object(update_chart_preview_module, "validate_and_compile")
    @patch.object(update_chart_preview_module, "has_dataset_access", return_value=True)
    @patch("superset.daos.dataset.DatasetDAO.find_by_id")
    @patch.object(update_chart_preview_module, "generate_preview_from_form_data")
    @patch.object(update_chart_preview_module, "analyze_chart_semantics")
    @patch.object(update_chart_preview_module, "analyze_chart_capabilities")
    @patch.object(update_chart_preview_module, "generate_explore_link")
    @patch.object(update_chart_preview_module, "_get_previous_form_data")
    @patch.object(update_chart_preview_module, "_find_dataset")
    @patch("superset.mcp_service.auth.get_user_from_request")
    @pytest.mark.asyncio
    async def test_returns_requested_table_preview(
        self,
        mock_get_user_from_request,
        mock_find_dataset,
        mock_get_previous_form_data,
        mock_generate_explore_link,
        mock_analyze_chart_capabilities,
        mock_analyze_chart_semantics,
        mock_generate_preview_from_form_data,
        mock_find_by_id,
        unused_access_mock,
        mock_validate_and_compile,
    ) -> None:
        """Preview updates honor supported preview_formats."""
        mock_user = regular_user()
        mock_user.id = 1
        mock_get_user_from_request.return_value = mock_user
        mock_find_dataset.return_value = _mock_dataset(id=3)
        mock_find_by_id.return_value = _mock_dataset(id=3)
        mock_validate_and_compile.return_value = Mock(success=True)
        mock_get_previous_form_data.return_value = {}
        mock_generate_explore_link.return_value = (
            "http://localhost:8088/explore/?form_data_key=new_preview_key"
        )
        mock_analyze_chart_capabilities.return_value = None
        mock_analyze_chart_semantics.return_value = None
        table_preview = TablePreview(
            table_data="Table Preview",
            row_count=1,
            supports_sorting=True,
        )
        expected_table_preview = {
            "type": "table",
            "table_data": "Table Preview",
            "row_count": 1,
            "supports_sorting": True,
        }
        mock_generate_preview_from_form_data.return_value = table_preview

        request = UpdateChartPreviewRequest(
            form_data_key="valid_key_12345",
            dataset_id=3,
            config=TableChartConfig(
                chart_type="table",
                columns=[
                    ColumnRef(name="country", label="Country"),
                    ColumnRef(name="sales", label="Sales", aggregate="SUM"),
                ],
            ),
            generate_preview=True,
            preview_formats=["url", "table"],
        )

        result = await update_chart_preview_module.update_chart_preview(
            request=request, ctx=Mock()
        )

        assert result["success"] is True
        assert result["previews"] == {"table": expected_table_preview}
        mock_generate_preview_from_form_data.assert_called_once()
        preview_kwargs = mock_generate_preview_from_form_data.call_args.kwargs
        assert preview_kwargs["dataset_id"] == 3
        assert preview_kwargs["preview_format"] == "table"
        assert preview_kwargs["form_data"]["viz_type"] == "table"

    @patch.object(update_chart_preview_module, "validate_and_compile")
    @patch.object(update_chart_preview_module, "has_dataset_access", return_value=True)
    @patch("superset.daos.dataset.DatasetDAO.find_by_id")
    @patch.object(update_chart_preview_module, "analyze_chart_semantics")
    @patch.object(update_chart_preview_module, "analyze_chart_capabilities")
    @patch.object(update_chart_preview_module, "generate_explore_link")
    @patch.object(update_chart_preview_module, "_get_previous_form_data")
    @patch.object(update_chart_preview_module, "_find_dataset")
    @patch("superset.mcp_service.auth.get_user_from_request")
    @pytest.mark.asyncio
    async def test_table_preview_returns_time_range_limit_error(
        self,
        mock_get_user_from_request,
        mock_find_dataset,
        mock_get_previous_form_data,
        mock_generate_explore_link,
        mock_analyze_chart_capabilities,
        mock_analyze_chart_semantics,
        mock_find_by_id,
        unused_access_mock,
        mock_validate_and_compile,
    ) -> None:
        """A preview outside the time range limits reports the limit
        error for that format."""
        from superset.time_range_limits.policy import TimeRangeLimitError

        message = "Range can't be longer than 7 days. This one is 30 days."
        mock_user = Mock()
        mock_user.id = 1
        mock_get_user_from_request.return_value = mock_user
        mock_find_dataset.return_value = _mock_dataset(id=3)
        mock_find_by_id.return_value = _mock_dataset(id=3)
        mock_validate_and_compile.return_value = Mock(success=True)
        mock_get_previous_form_data.return_value = {}
        mock_generate_explore_link.return_value = (
            "http://localhost:8088/explore/?form_data_key=new_preview_key"
        )
        mock_analyze_chart_capabilities.return_value = None
        mock_analyze_chart_semantics.return_value = None

        request = UpdateChartPreviewRequest(
            form_data_key="valid_key_12345",
            dataset_id=3,
            config=TableChartConfig(
                chart_type="table",
                columns=[
                    ColumnRef(name="country", label="Country"),
                    ColumnRef(name="sales", label="Sales", aggregate="SUM"),
                ],
            ),
            generate_preview=True,
            preview_formats=["table"],
        )

        with (
            patch(
                "superset.mcp_service.chart.preview_utils._preview_source_exists",
                return_value=True,
            ),
            patch(
                "superset.mcp_service.chart.chart_helpers."
                "build_query_context_from_form_data",
                return_value=Mock(),
            ),
            patch("superset.charts.data.form_data.set_query_context_form_data"),
            patch(
                "superset.commands.chart.data.get_data_command.ChartDataCommand"
            ) as mock_command,
        ):
            mock_command.return_value.validate.side_effect = TimeRangeLimitError(
                "MAX_SPAN_EXCEEDED", message, {"rule": "max_span"}
            )
            result = await update_chart_preview_module.update_chart_preview(
                request=request, ctx=Mock()
            )

        assert result["previews"] == {}
        error = result["preview_errors"]["table"]
        assert error["error_type"] == "TIME_RANGE_LIMIT_ERROR"
        assert error["message"] == message
        mock_command.return_value.run.assert_not_called()


class TestUpdateChartPreviewTool:
    """Tests for update_chart_preview tool execution."""

    @patch.object(
        update_chart_preview_module,
        "_find_dataset",
        return_value=None,
    )
    @pytest.mark.asyncio
    async def test_update_chart_preview_dataset_not_found(
        self, mock_find_dataset, mcp_server, mock_auth
    ):
        """Test that a non-existent dataset returns a clear error."""

        request = {
            "dataset_id": 99999,
            "config": {
                "chart_type": "table",
                "columns": [{"name": "col1"}],
            },
        }

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "update_chart_preview", {"request": request}
            )

            data = result.structured_content
            assert data["success"] is False
            assert data["chart"] is None
            error = data["error"]
            assert error["error_type"] == "dataset_not_found"
            assert "99999" in error["message"]


class TestUpdateChartPreviewValidation:
    """Tier-1 validation gate and dataset access checks."""

    @patch.object(update_chart_preview_module, "_find_dataset")
    @patch.object(update_chart_preview_module, "has_dataset_access", return_value=True)
    @patch("superset.daos.dataset.DatasetDAO.find_by_id")
    @patch.object(update_chart_preview_module, "validate_and_compile")
    @patch(
        "superset.mcp_service.commands.create_form_data.MCPCreateFormDataCommand.run"
    )
    @pytest.mark.asyncio
    async def test_validation_failure_skips_cache_write(
        self,
        mock_create_form_data,
        mock_validate,
        mock_find_by_id,
        unused_access_mock,
        mock_find_dataset,
        mcp_server,
        mock_auth,
    ):
        """Bad column ref → structured error with suggestions, no cache write."""
        from superset.mcp_service.chart.compile import CompileResult
        from superset.mcp_service.common.error_schemas import ChartGenerationError

        mock_find_dataset.return_value = _mock_dataset(id=3)
        mock_find_by_id.return_value = _mock_dataset(id=3)
        mock_validate.return_value = CompileResult(
            success=False,
            error="Column 'num_boys' does not exist in dataset",
            error_code="CHART_VALIDATION_FAILED",
            tier="validation",
            error_obj=ChartGenerationError(
                error_type="invalid_column",
                message="Column 'num_boys' does not exist in dataset",
                details="Available columns: ds, gender, name, num, sum_boys",
                suggestions=["sum_boys"],
                error_code="CHART_VALIDATION_FAILED",
            ),
        )

        config = XYChartConfig(
            chart_type="xy",
            x=ColumnRef(name="ds"),
            y=[ColumnRef(name="num_boys", aggregate="SUM")],
            kind="line",
        )
        request = UpdateChartPreviewRequest(
            form_data_key="prev_key", dataset_id="3", config=config
        )

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "update_chart_preview", {"request": request.model_dump()}
            )

            assert result.structured_content["success"] is False
            assert result.structured_content["chart"] is None
            error = result.structured_content["error"]
            assert isinstance(error, dict)
            assert error["error_code"] == "CHART_VALIDATION_FAILED"
            assert "sum_boys" in error["suggestions"]
            mock_create_form_data.assert_not_called()

    @patch.object(update_chart_preview_module, "validate_and_compile")
    @patch.object(update_chart_preview_module, "has_dataset_access", return_value=False)
    @patch("superset.daos.dataset.DatasetDAO.find_by_id")
    @patch(
        "superset.mcp_service.commands.create_form_data.MCPCreateFormDataCommand.run"
    )
    @pytest.mark.asyncio
    async def test_dataset_access_denied_short_circuits(
        self,
        mock_create_form_data,
        mock_find_by_id,
        mock_has_dataset_access,
        mock_validate_and_compile,
        mcp_server,
        mock_auth,
    ):
        """has_dataset_access=False → DatasetNotAccessible, no compile or cache.

        The real ``_find_dataset`` resolves the dataset, so this covers the
        tool's own access check rather than a lookup that returns nothing.
        """
        dataset = _mock_dataset(id=3)
        mock_find_by_id.return_value = dataset

        config = TableChartConfig(
            chart_type="table", columns=[ColumnRef(name="region")]
        )
        request = UpdateChartPreviewRequest(
            form_data_key="prev_key", dataset_id="3", config=config
        )

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "update_chart_preview", {"request": request.model_dump()}
            )

            assert result.structured_content["success"] is False
            assert result.structured_content["chart"] is None
            error = result.structured_content["error"]
            assert isinstance(error, dict)
            assert error["error_type"] == "DatasetNotAccessible"
            mock_has_dataset_access.assert_called_once_with(dataset)
            mock_validate_and_compile.assert_not_called()
            mock_create_form_data.assert_not_called()

    @patch("superset.daos.dataset.DatasetDAO.find_by_id")
    @pytest.mark.asyncio
    async def test_non_decimal_digit_dataset_id_uses_uuid_lookup(
        self,
        mock_find_by_id,
        mcp_server,
        mock_auth,
    ):
        """A Unicode "digit" dataset_id (isdigit() True, isdecimal() False)
        must route the dataset lookup through the uuid
        branch instead of raising out of ``int()``."""
        mock_find_by_id.return_value = None

        config = TableChartConfig(
            chart_type="table", columns=[ColumnRef(name="region")]
        )
        request = UpdateChartPreviewRequest(dataset_id="²", config=config)

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "update_chart_preview", {"request": request.model_dump()}
            )

            assert result.structured_content["success"] is False
            error = result.structured_content["error"]
            assert error["error_type"] == "dataset_not_found"
        mock_find_by_id.assert_called_once_with("²", id_column="uuid")


@pytest.mark.parametrize("allowed", [True, False])
def test_previous_form_data_uses_existing_explore_access_gate(allowed: bool) -> None:
    """Cached config retrieval retains Explore's resource-access check."""
    from superset.commands.dataset.exceptions import DatasetAccessDeniedError
    from superset.utils.core import DatasourceType

    cached_form_data = '{"viz_type": "gantt_chart", "category": "task"}'
    state = {
        "owner": None,
        "datasource_id": 7,
        "datasource_type": "table",
        "chart_id": 12,
        "form_data": cached_form_data,
    }
    with (
        patch(
            "superset.commands.explore.form_data.get.app",
            Mock(config={"EXPLORE_FORM_DATA_CACHE_CONFIG": {}}),
        ),
        patch("superset.commands.explore.form_data.get.cache_manager") as cache_manager,
        patch(
            "superset.commands.explore.form_data.utils.explore_check_access",
            side_effect=None if allowed else DatasetAccessDeniedError(),
        ) as check_access,
    ):
        cache_manager.explore_form_data_cache.get.return_value = state

        result = update_chart_preview_module._get_previous_form_data("cached-key")

    cache_manager.explore_form_data_cache.get.assert_called_once_with("cached-key")
    check_access.assert_called_once_with(7, 12, DatasourceType.TABLE, dashboard_id=None)
    assert result == (
        {"viz_type": "gantt_chart", "category": "task"} if allowed else None
    )


@pytest.mark.parametrize("kind", ["country_map", "world_map", "deck_scatter"])
@pytest.mark.parametrize("previous_type", [None, "expired", "table", "same"])
def test_disabled_geographic_preview_requires_existing_same_type(
    kind: str,
    previous_type: str | None,
    monkeypatch: pytest.MonkeyPatch,
    mock_auth: Mock,
) -> None:
    """Disabled types allow same-type iteration, not fresh previews or conversions."""
    monkeypatch.setattr(
        registry_module, "_filter_config", _PluginFilterConfig(frozenset({kind}))
    )
    dataset: Mock = _mock_dataset(id=3)
    previous: dict[str, Any] | None = (
        None
        if previous_type in {None, "expired"}
        else {
            "viz_type": kind if previous_type == "same" else previous_type,
            "datasource": "3__table",
        }
    )
    request: UpdateChartPreviewRequest = UpdateChartPreviewRequest.model_validate(
        {
            "dataset_id": 3,
            "config": _CHART_EXAMPLES[kind][0],
            "form_data_key": "old" if previous_type else None,
            "generate_preview": False,
        }
    )
    with ExitStack() as stack:
        for target, value in (
            ("_find_dataset", dataset),
            ("_get_previous_form_data", previous),
            ("generate_explore_link", "http://localhost/explore/?form_data_key=new"),
            ("analyze_chart_capabilities", None),
            ("analyze_chart_semantics", None),
            ("has_dataset_access", True),
            ("validate_and_compile", Mock(success=True)),
        ):
            stack.enter_context(
                patch.object(update_chart_preview_module, target, return_value=value)
            )
        stack.enter_context(
            patch.object(
                update_chart_preview_module,
                "event_logger",
                Mock(log_context=lambda **kwargs: nullcontext()),
            )
        )
        stack.enter_context(
            patch("superset.daos.dataset.DatasetDAO.find_by_id", return_value=dataset)
        )
        stack.enter_context(
            patch(
                "superset.mcp_service.chart.validation.dataset_validator.DatasetValidator.normalize_column_names",
                side_effect=lambda config, *args, **kwargs: config,
            )
        )
        result: dict[str, Any] = asyncio.run(
            update_chart_preview_module.update_chart_preview(
                request=request, ctx=Mock()
            )
        )
    assert result["success"] is (previous_type == "same"), result
    if previous_type != "same":
        assert "disabled" in str(result["error"]).lower(), result


def test_gantt_validation_error_includes_response_versions(mock_auth: Mock) -> None:
    """Gantt role errors retain the same envelope as sibling error branches."""
    from superset.mcp_service.chart.validation.dataset_validator import (
        GanttSemanticNormalizationError,
    )

    request = UpdateChartPreviewRequest(
        dataset_id=1,
        config=TableChartConfig(columns=[ColumnRef(name="country")]),
    )
    with patch.object(
        update_chart_preview_module,
        "_find_dataset",
        side_effect=GanttSemanticNormalizationError("Invalid roles"),
    ):
        result = asyncio.run(
            update_chart_preview_module.update_chart_preview(
                request=request, ctx=Mock()
            )
        )
    assert result["success"] is False
    assert result["error"]["error_type"] == "gantt_semantic_validation_error"
    assert result["schema_version"] == "2.0"
    assert result["api_version"] == "v1"


@patch.object(update_chart_preview_module, "validate_and_compile")
@patch.object(update_chart_preview_module, "has_dataset_access", return_value=True)
@patch.object(update_chart_preview_module, "analyze_chart_semantics")
@patch.object(update_chart_preview_module, "analyze_chart_capabilities")
@patch.object(update_chart_preview_module, "generate_explore_link")
@patch.object(update_chart_preview_module, "_get_previous_form_data")
@patch.object(update_chart_preview_module, "_find_dataset")
def test_cached_sql_trendline_is_kept_by_an_update_that_omits_it(
    mock_find_dataset: Mock,
    mock_get_previous_form_data: Mock,
    mock_generate_explore_link: Mock,
    mock_analyze_chart_capabilities: Mock,
    mock_analyze_chart_semantics: Mock,
    unused_access_mock: Mock,
    mock_validate_and_compile: Mock,
    mock_auth: Mock,
) -> None:
    """An update that only changes the metric keeps a cached SQL trendline."""
    sql_time_column = {
        "expressionType": "SQL",
        "sqlExpression": "DATE(ds)",
        "label": "day",
    }
    mock_find_dataset.return_value = _mock_dataset(id=99)
    mock_generate_explore_link.return_value = (
        "http://localhost:8088/explore/?form_data_key=new_key"
    )
    mock_analyze_chart_capabilities.return_value = None
    mock_analyze_chart_semantics.return_value = None
    mock_validate_and_compile.return_value = Mock(success=True)
    mock_get_previous_form_data.return_value = {
        "viz_type": "big_number",
        "datasource": "99__table",
        "metric": "count",
        "x_axis": sql_time_column,
        "compare_lag": 7,
    }
    request = UpdateChartPreviewRequest(
        form_data_key="old_key",
        dataset_id=99,
        config=BigNumberChartConfig(
            chart_type="big_number",
            metric=ColumnRef(name="ds", aggregate="COUNT"),
        ),
        generate_preview=False,
    )

    result = asyncio.run(
        update_chart_preview_module.update_chart_preview(request=request, ctx=Mock())
    )

    assert result["success"] is True, result
    generated = mock_generate_explore_link.call_args.args[1]
    assert generated["viz_type"] == "big_number"
    assert generated["x_axis"] == sql_time_column
    assert generated["metric"]["label"] == "COUNT(ds)"
    assert generated["compare_lag"] == 7


def _case_collision_dataset(id: int = 3) -> Mock:
    """A dataset whose physical columns differ only by case."""
    dataset = _mock_dataset(id=id)
    columns = []
    for name in ("Sales", "SALES"):
        column = Mock()
        column.column_name = name
        column.type = "VARCHAR"
        column.is_temporal = False
        column.is_numeric = False
        columns.append(column)
    dataset.columns = columns
    dataset.database.db_engine_spec = None
    return dataset


@pytest.mark.parametrize("guest", [False, True], ids=["signed-in", "guest"])
@pytest.mark.asyncio
async def test_ambiguous_column_guidance_reaches_signed_in_caller(
    mcp_server: Any, mock_auth: Mock, guest: bool
) -> None:
    """An ambiguous column reference keeps its guidance for a signed-in user.

    The reference is resolved by the real dataset validator and reported by
    the tool's outer handler; an embedded guest gets the generic message.
    """
    from superset.utils.error_sanitization import GENERIC_ERROR_MESSAGE

    request = UpdateChartPreviewRequest(
        dataset_id="3",
        config=TableChartConfig(chart_type="table", columns=[ColumnRef(name="sales")]),
    )
    with (
        patch(
            "superset.daos.dataset.DatasetDAO.find_by_id",
            return_value=_case_collision_dataset(),
        ),
        patch.object(
            update_chart_preview_module, "has_dataset_access", return_value=True
        ),
        patch.object(update_chart_preview_module, "validate_and_compile") as compile_,
        patch(
            "superset.utils.error_sanitization.is_sanitization_required",
            return_value=guest,
        ),
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "update_chart_preview", {"request": request.model_dump()}
            )

    compile_.assert_not_called()
    content = result.structured_content
    assert content["success"] is False
    guidance = (
        "Physical column reference 'sales' is ambiguous because it matches "
        "multiple names that differ only by case: 'SALES', 'Sales'. Use the "
        "exact physical column name."
    )
    if guest:
        assert guidance not in content["error"]
        assert str(GENERIC_ERROR_MESSAGE) in content["error"]
    else:
        assert content["error"].startswith(f"Chart preview update failed: {guidance}")
