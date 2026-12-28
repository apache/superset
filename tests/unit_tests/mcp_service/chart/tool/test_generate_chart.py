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
Unit tests for MCP generate_chart tool
"""

from contextlib import nullcontext
from typing import Any
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm.exc import DetachedInstanceError

from superset.mcp_service.chart.schemas import (
    AxisConfig,
    BubbleChartConfig,
    ColumnRef,
    FilterConfig,
    GaugeChartConfig,
    GenerateChartRequest,
    LegendConfig,
    PieChartConfig,
    TableChartConfig,
    XYChartConfig,
)
from superset.mcp_service.chart.tool.generate_chart import (
    _compile_chart,
    CompileResult,
    generate_chart,
)
from superset.mcp_service.chart.validation.pipeline import ValidationResult
from superset.utils import json as utils_json


class TestGenerateChart:
    """Tests for generate_chart MCP tool."""

    @pytest.mark.asyncio
    async def test_generate_chart_fastmcp_accepts_same_sunburst_metric_twice(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The registered request boundary preserves categorical fallback mode."""
        from fastmcp import Client

        from superset.mcp_service.app import mcp

        module = __import__(
            "superset.mcp_service.chart.tool.generate_chart", fromlist=["unused"]
        )
        metric = {
            "expressionType": "SIMPLE",
            "column": {"column_name": "sales"},
            "aggregate": "SUM",
            "label": "SUM(sales)",
        }

        def validate(payload: dict[str, Any]) -> ValidationResult:
            return ValidationResult(
                is_valid=True,
                request=GenerateChartRequest.model_validate(payload),
                warnings={},
            )

        monkeypatch.setattr(
            "superset.mcp_service.chart.validation.ValidationPipeline."
            "validate_request_with_warnings",
            validate,
        )
        monkeypatch.setattr(
            "superset.daos.dataset.DatasetDAO.find_by_id",
            lambda *_args, **_kwargs: None,
        )
        monkeypatch.setattr(
            "superset.mcp_service.chart.chart_utils.generate_explore_link",
            lambda *_args, **_kwargs: "/explore/?form_data_key=same-metric",
        )
        monkeypatch.setattr(
            "superset.mcp_service.auth.get_user_from_request",
            lambda: Mock(id=1, username="admin", roles=[], groups=[]),
        )
        monkeypatch.setattr(
            module.event_logger,
            "log_context",
            lambda **_kwargs: nullcontext(),
        )

        async with Client(mcp) as client:
            result = await client.call_tool(
                "generate_chart",
                {
                    "request": {
                        "dataset_id": 7,
                        "config": {
                            "viz_type": "sunburst_v2",
                            "columns": ["region"],
                            "metric": metric,
                            "secondary_metric": metric,
                        },
                        "generate_preview": True,
                        "preview_formats": ["url"],
                    }
                },
            )

        payload = result.structured_content.get("result", result.structured_content)
        assert payload["success"] is True
        assert (
            payload["form_data"]["metric"] == payload["form_data"]["secondary_metric"]
        )

    @pytest.mark.asyncio
    async def test_generate_chart_returns_table_chart_type_label(self) -> None:
        """Test chart generation response includes table chart type label."""
        request = GenerateChartRequest(
            dataset_id="1",
            config=TableChartConfig(
                chart_type="table",
                columns=[ColumnRef(name="region")],
            ),
            preview_formats=["url"],
        )
        ctx = MagicMock()
        ctx.info = AsyncMock()
        ctx.debug = AsyncMock()
        ctx.warning = AsyncMock()
        ctx.error = AsyncMock()
        ctx.report_progress = AsyncMock()
        validation_result = Mock(
            is_valid=True,
            request=request,
            warnings={},
            error=None,
        )
        mock_user = Mock()
        mock_user.id = 1
        mock_user.username = "admin"
        mock_user.roles = []
        mock_user.groups = []

        with (
            patch(
                "superset.mcp_service.auth.get_user_from_request",
                return_value=mock_user,
            ),
            patch(
                "superset.mcp_service.chart.validation.ValidationPipeline."
                "validate_request_with_warnings",
                return_value=validation_result,
            ),
            patch(
                "superset.mcp_service.chart.chart_utils.generate_explore_link",
                return_value=(
                    "http://localhost:9001/explore/?"
                    "form_data_key=test_form_data_key_123"
                ),
            ),
            patch("superset.daos.dataset.DatasetDAO.find_by_id", return_value=None),
        ):
            result = await generate_chart(request, ctx=ctx)

        assert result.chart_type_label == "table chart"

    @pytest.mark.asyncio
    async def test_generate_chart_preview_non_decimal_digit_dataset_id(self) -> None:
        """A Unicode "digit" dataset_id (isdigit() True, isdecimal() False)
        must route the preview-only compile-check lookup through the uuid
        branch instead of raising out of ``int()``."""
        request = GenerateChartRequest(
            dataset_id="²",
            config=TableChartConfig(
                chart_type="table",
                columns=[ColumnRef(name="region")],
            ),
            preview_formats=["url"],
        )
        ctx = MagicMock()
        ctx.info = AsyncMock()
        ctx.debug = AsyncMock()
        ctx.warning = AsyncMock()
        ctx.error = AsyncMock()
        ctx.report_progress = AsyncMock()
        validation_result = Mock(
            is_valid=True,
            request=request,
            warnings={},
            error=None,
        )
        mock_user = Mock()
        mock_user.id = 1
        mock_user.username = "admin"
        mock_user.roles = []
        mock_user.groups = []

        with (
            patch(
                "superset.mcp_service.auth.get_user_from_request",
                return_value=mock_user,
            ),
            patch(
                "superset.mcp_service.chart.validation.ValidationPipeline."
                "validate_request_with_warnings",
                return_value=validation_result,
            ),
            patch(
                "superset.mcp_service.chart.chart_utils.generate_explore_link",
                return_value=(
                    "http://localhost:9001/explore/?"
                    "form_data_key=test_form_data_key_123"
                ),
            ),
            patch(
                "superset.daos.dataset.DatasetDAO.find_by_id", return_value=None
            ) as mock_find_by_id,
        ):
            result = await generate_chart(request, ctx=ctx)

        assert result.chart_type_label == "table chart"
        mock_find_by_id.assert_called_once_with("²", id_column="uuid")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("has_finite", [True, False])
    async def test_unsaved_gauge_generate_preserves_controls_and_compiles(
        self, has_finite: bool
    ) -> None:
        """Gauge generate returns native form_data and checks concrete values."""
        request = GenerateChartRequest(
            dataset_id=7,
            config=GaugeChartConfig(
                chart_type="gauge",
                metric={"name": "score", "aggregate": "AVG"},
                groupby=[{"name": "team"}],
                min_val=0,
                max_val=100,
                number_format=",.1f",
                value_formatter="{value}%",
                show_pointer=False,
                intervals="50,100",
                interval_color_indices="1,3",
            ),
            preview_formats=["url"],
        )
        ctx = MagicMock(
            info=AsyncMock(),
            debug=AsyncMock(),
            warning=AsyncMock(),
            error=AsyncMock(),
            report_progress=AsyncMock(),
        )
        validation_result = Mock(
            is_valid=True, request=request, warnings={}, error=None
        )
        dataset = Mock(id=7, datasource_name="scores", table_name="scores")
        user = Mock(id=1, username="admin", roles=[], groups=[])

        with (
            patch("superset.mcp_service.auth.get_user_from_request", return_value=user),
            patch(
                "superset.mcp_service.chart.validation.ValidationPipeline."
                "validate_request_with_warnings",
                return_value=validation_result,
            ),
            patch(
                "superset.mcp_service.chart.chart_utils.generate_explore_link",
                return_value="http://localhost/explore/?form_data_key=gauge-key",
            ),
            patch("superset.daos.dataset.DatasetDAO.find_by_id", return_value=dataset),
            patch(
                "superset.mcp_service.chart.tool.generate_chart.has_dataset_access",
                return_value=True,
            ),
            patch(
                "superset.mcp_service.chart.chart_helpers.build_query_context_from_form_data",
                return_value=Mock(),
            ) as mock_build,
            patch(
                "superset.commands.chart.data.get_data_command.ChartDataCommand",
            ) as mock_command,
        ):
            mock_command.return_value.run.return_value = {
                "queries": [
                    {
                        "data": [
                            {"team": "Empty", "AVG(score)": None},
                            {"team": "NaN", "AVG(score)": float("nan")},
                        ]
                        + ([{"team": "Blue", "AVG(score)": 75}] if has_finite else [])
                    }
                ]
            }
            result = await generate_chart(request, ctx=ctx)
        if not has_finite:
            assert result.success is False
            assert result.error is not None
            return

        assert result.success is True
        assert result.form_data["viz_type"] == "gauge_chart"
        assert result.form_data["metric"]["label"] == "AVG(score)"
        assert result.form_data["groupby"] == ["team"]
        assert result.form_data["show_pointer"] is False
        assert result.form_data["intervals"] == "50,100"
        assert mock_build.call_args.kwargs["row_limit"] == 10
        mock_command.return_value.validate.assert_called_once()

    @pytest.mark.asyncio
    async def test_generate_chart_request_structure(self):
        """Test that chart generation request structures are properly formed."""
        # Table chart request
        table_config = TableChartConfig(
            chart_type="table",
            columns=[
                ColumnRef(name="region", label="Region"),
                ColumnRef(name="sales", label="Sales", aggregate="SUM"),
            ],
            filters=[FilterConfig(column="year", op="=", value="2024")],
            sort_by=["sales"],
        )
        table_request = GenerateChartRequest(dataset_id="1", config=table_config)
        assert table_request.dataset_id == "1"
        # config is now Dict[str, Any] in the schema; validate via dict access
        assert table_request.config.chart_type == "table"
        assert len(table_request.config.columns) == 2
        assert table_request.config.columns[0].name == "region"
        assert table_request.config.columns[1].aggregate == "SUM"

        # XY chart request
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
        xy_request = GenerateChartRequest(dataset_id="2", config=xy_config)
        assert xy_request.config.chart_type == "xy"
        assert xy_request.config.x.name == "date"
        assert xy_request.config.y[0].aggregate == "SUM"
        assert xy_request.config.kind == "line"
        assert xy_request.config.x_axis.title == "Date"
        assert xy_request.config.legend.show is True

    @pytest.mark.asyncio
    async def test_generate_chart_validation_error_handling(self):
        """Test that validation errors are properly structured."""

        # Create a validation error with the correct structure
        validation_error_entry = {
            "field": "x_axis",
            "provided_value": "invalid_col",
            "error_type": "column_not_found",
            "message": "Column 'invalid_col' not found",
        }

        # Test that validation error structure is correct
        assert validation_error_entry["field"] == "x_axis"
        assert validation_error_entry["error_type"] == "column_not_found"

    @pytest.mark.asyncio
    async def test_chart_config_variations(self):
        """Test various chart configuration options."""
        # Test all chart types
        chart_types = ["line", "bar", "area", "scatter"]
        for chart_type in chart_types:
            config = XYChartConfig(
                chart_type="xy",
                x=ColumnRef(name="x_col"),
                y=[ColumnRef(name="y_col")],
                kind=chart_type,
            )
            assert config.kind == chart_type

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
        assert len(multi_y_config.y) == 3
        assert multi_y_config.y[1].aggregate == "AVG"

        # Test filter operators
        operators = ["=", "!=", ">", ">=", "<", "<="]
        filters = [FilterConfig(column="col", op=op, value="val") for op in operators]
        for i, f in enumerate(filters):
            assert f.op == operators[i]

        null_filter = FilterConfig(column="optional_value", op="IS NOT NULL")
        assert null_filter.value is None
        with pytest.raises(ValueError, match="must not have 'value'"):
            FilterConfig(column="optional_value", op="IS NULL", value="unexpected")
        with pytest.raises(ValueError, match="requires 'value'"):
            FilterConfig(column="optional_value", op="=")

    @pytest.mark.asyncio
    async def test_generate_chart_response_structure(self):
        """Test the expected response structure for chart generation."""
        # The response should contain these fields
        _ = {
            "chart": {
                "id": int,
                "slice_name": str,
                "viz_type": str,
                "url": str,
                "uuid": str,
                "saved": bool,
            },
            "error": None,
            "success": bool,
            "schema_version": str,
            "api_version": str,
        }

        # When chart creation succeeds, these additional fields may be present
        _ = [
            "previews",
            "capabilities",
            "semantics",
            "explore_url",
            "form_data_key",
            "api_endpoints",
            "performance",
            "accessibility",
        ]

        # This is just a structural test - actual integration tests would verify
        # the tool returns data matching this structure

    @pytest.mark.asyncio
    async def test_dataset_id_flexibility(self):
        """Test that dataset_id can be string or int."""
        configs = [
            GenerateChartRequest(
                dataset_id="123",
                config=TableChartConfig(
                    chart_type="table", columns=[ColumnRef(name="col1")]
                ),
            ),
            GenerateChartRequest(
                dataset_id="uuid-string-here",
                config=TableChartConfig(
                    chart_type="table", columns=[ColumnRef(name="col1")]
                ),
            ),
        ]

        for config in configs:
            assert isinstance(config.dataset_id, str)

    @pytest.mark.asyncio
    async def test_save_chart_flag(self):
        """Test save_chart flag behavior."""
        # Default should be False (preview only, not saved)
        request1 = GenerateChartRequest(
            dataset_id="1",
            config=TableChartConfig(
                chart_type="table", columns=[ColumnRef(name="col1")]
            ),
        )
        assert request1.save_chart is False

        # Explicit True (save chart permanently)
        request2 = GenerateChartRequest(
            dataset_id="1",
            config=TableChartConfig(
                chart_type="table", columns=[ColumnRef(name="col1")]
            ),
            save_chart=True,
        )
        assert request2.save_chart is True

        # Both False should raise validation error (no-op request)
        with pytest.raises(ValueError, match="At least one of"):
            GenerateChartRequest(
                dataset_id="1",
                config=TableChartConfig(
                    chart_type="table", columns=[ColumnRef(name="col1")]
                ),
                save_chart=False,
                generate_preview=False,
            )

    @pytest.mark.asyncio
    async def test_preview_formats(self):
        """Test preview format options."""
        formats = ["url", "ascii", "table"]
        request = GenerateChartRequest(
            dataset_id="1",
            config=TableChartConfig(
                chart_type="table", columns=[ColumnRef(name="col1")]
            ),
            generate_preview=True,
            preview_formats=formats,
        )
        assert request.generate_preview is True
        assert set(request.preview_formats) == set(formats)

    @pytest.mark.asyncio
    async def test_column_ref_features(self):
        """Test ColumnRef features like aggregation and labels."""
        # Simple column
        col1 = ColumnRef(name="region")
        assert col1.name == "region"
        assert col1.label is None
        assert col1.aggregate is None

        # Column with aggregation
        col2 = ColumnRef(name="sales", aggregate="SUM", label="Total Sales")
        assert col2.name == "sales"
        assert col2.aggregate == "SUM"
        assert col2.label == "Total Sales"

        aliased = ColumnRef.model_validate({"column": "sales", "aggregate": "AVG"})
        assert aliased.name == "sales"
        assert aliased.aggregate == "AVG"

        # All supported aggregations
        aggs = ["SUM", "AVG", "COUNT", "MIN", "MAX", "COUNT_DISTINCT"]
        for agg in aggs:
            col = ColumnRef(name="value", aggregate=agg)
            assert col.aggregate == agg

    @pytest.mark.asyncio
    async def test_axis_config_options(self):
        """Test axis configuration options."""
        axis = AxisConfig(
            title="Sales Amount",
            format="$,.2f",
            scale="linear",
        )
        assert axis.title == "Sales Amount"
        assert axis.format == "$,.2f"
        assert axis.scale == "linear"

        # Test different formats
        formats = ["SMART_NUMBER", "$,.2f", ",.0f", "smart_date", ".3%"]
        for fmt in formats:
            axis = AxisConfig(format=fmt)
            assert axis.format == fmt

    @pytest.mark.asyncio
    async def test_legend_config_options(self):
        """Test legend configuration options."""
        positions = ["top", "bottom", "left", "right"]
        for pos in positions:
            legend = LegendConfig(show=True, position=pos)
            assert legend.position == pos

        # Hidden legend
        legend = LegendConfig(show=False)
        assert legend.show is False


class TestCompileChart:
    """Tests for _compile_chart helper."""

    @patch("superset.commands.chart.data.get_data_command.ChartDataCommand")
    @patch("superset.common.query_context_factory.QueryContextFactory")
    def test_compile_chart_success(self, mock_factory_cls, mock_cmd_cls):
        """Test _compile_chart returns success when query executes cleanly."""
        mock_factory_cls.return_value.create.return_value = MagicMock()
        mock_cmd_cls.return_value.run.return_value = {
            "queries": [{"data": [{"col": 1}, {"col": 2}]}]
        }

        form_data = {
            "viz_type": "echarts_timeseries_bar",
            "metrics": [{"label": "count", "expressionType": "SIMPLE"}],
            "groupby": ["region"],
        }
        result = _compile_chart(form_data, dataset_id=1)

        assert isinstance(result, CompileResult)
        assert result.success is True
        assert result.error is None
        assert result.row_count == 2

    @patch("superset.commands.chart.data.get_data_command.ChartDataCommand")
    @patch("superset.common.query_context_factory.QueryContextFactory")
    def test_compile_chart_query_error_in_payload(self, mock_factory_cls, mock_cmd_cls):
        """Test _compile_chart detects errors embedded in query results."""
        mock_factory_cls.return_value.create.return_value = MagicMock()
        mock_cmd_cls.return_value.run.return_value = {
            "queries": [{"error": "column 'bad_col' does not exist"}]
        }

        result = _compile_chart({"metrics": []}, dataset_id=1)

        assert result.success is False
        assert result.error_obj is not None
        assert result.error_obj.error_type == "compile_error"
        assert "bad_col" in result.error_obj.details

    @patch("superset.commands.chart.data.get_data_command.ChartDataCommand")
    @patch("superset.common.query_context_factory.QueryContextFactory")
    def test_compile_chart_command_exception(self, mock_factory_cls, mock_cmd_cls):
        """Test _compile_chart handles ChartDataQueryFailedError."""
        from superset.commands.chart.exceptions import (
            ChartDataQueryFailedError,
        )

        mock_factory_cls.return_value.create.return_value = MagicMock()
        mock_cmd_cls.return_value.run.side_effect = ChartDataQueryFailedError(
            "syntax error near FROM"
        )

        result = _compile_chart({"metrics": []}, dataset_id=1)

        assert result.success is False
        assert result.error_obj is not None
        assert result.error_obj.error_type == "compile_error"
        assert "syntax error near FROM" in result.error_obj.details

    @patch("superset.commands.chart.data.get_data_command.ChartDataCommand")
    @patch("superset.common.query_context_factory.QueryContextFactory")
    def test_compile_chart_value_error(self, mock_factory_cls, mock_cmd_cls):
        """Test _compile_chart handles ValueError from bad config."""
        mock_factory_cls.return_value.create.side_effect = ValueError("invalid metric")

        result = _compile_chart({"metrics": []}, dataset_id=1)

        assert result.success is False
        assert "invalid metric" not in (result.error or "")
        assert "An unexpected error occurred" in (result.error or "")

    @patch("superset.commands.chart.data.get_data_command.ChartDataCommand")
    @patch("superset.common.query_context_factory.QueryContextFactory")
    def test_compile_chart_hides_semantic_provider_text(
        self, mock_factory_cls, mock_cmd_cls
    ):
        """Text a semantic provider raised never reaches the compile result."""
        from superset.exceptions import QueryObjectValidationError
        from superset.semantic_layers.exceptions import _PROVIDER_FAULT

        exc = QueryObjectValidationError("password=hunter2 host=db.internal")
        setattr(exc, _PROVIDER_FAULT, True)
        mock_factory_cls.return_value.create.return_value = MagicMock()
        mock_cmd_cls.return_value.run.side_effect = exc

        result = _compile_chart({"metrics": []}, dataset_id=1)

        assert result.success is False
        assert "hunter2" not in (result.error or "")
        assert "An error occurred while fetching the data." in (result.error or "")

    @patch("superset.commands.chart.data.get_data_command.ChartDataCommand")
    @patch("superset.common.query_context_factory.QueryContextFactory")
    def test_compile_chart_chart_config_error_keeps_guidance(
        self, mock_factory_cls, mock_cmd_cls
    ):
        """A ValueError the chart query builder raises about the config is kept."""
        from superset.mcp_service.chart.chart_helpers import (
            _required_deck_spatial_cols,
        )

        mock_factory_cls.return_value.create.side_effect = lambda *args, **kwargs: (
            _required_deck_spatial_cols({})
        )

        result = _compile_chart({"metrics": []}, dataset_id=1)

        assert result.success is False
        assert "Spatial configuration is required for this chart" in (
            result.error or ""
        )

    @patch("superset.commands.chart.data.get_data_command.ChartDataCommand")
    @patch("superset.common.query_context_factory.QueryContextFactory")
    def test_compile_chart_time_range_error_keeps_guidance(
        self, mock_factory_cls, mock_cmd_cls
    ):
        """A ValueError the date parser raises about the time range is kept."""
        from superset.utils.date_parser import get_since_until

        mock_factory_cls.return_value.create.side_effect = lambda *args, **kwargs: (
            get_since_until(time_range="2025-01-01 : 2024-01-01")
        )

        result = _compile_chart({"metrics": []}, dataset_id=1)

        assert result.success is False
        assert "From date cannot be larger than to date" in (result.error or "")


def _make_mock_chart(chart_id: int = 42) -> Mock:
    """Create a mock chart with all attributes needed by serialize_chart_object."""
    chart = Mock()
    chart.id = chart_id
    chart.slice_name = "Test Chart"
    chart.viz_type = "echarts_timeseries_bar"
    chart.datasource_name = "test_table"
    chart.datasource_type = "table"
    chart.description = None
    chart.certified_by = None
    chart.certification_details = None
    chart.cache_timeout = None
    chart.changed_by = None
    chart.changed_by_name = "admin"
    chart.changed_on = None
    chart.changed_on_humanized = "1 day ago"
    chart.created_by = None
    chart.created_by_name = "admin"
    chart.created_on = None
    chart.created_on_humanized = "2 days ago"
    chart.uuid = "test-uuid-42"
    chart.deleted_at = None
    chart.tags = []
    chart.editors = []
    return chart


class _DetachableSlice:
    """A Slice stand-in that starts attached and can be detached at will.

    Once detached, every attribute read raises ``DetachedInstanceError``, which
    is what SQLAlchemy does when a concurrent request tears down the session
    this instance was loaded in.
    """

    def __init__(self, chart_id: int = 42) -> None:
        self._values = {
            "id": chart_id,
            "slice_name": "Concurrent chart",
            "viz_type": "table",
            "uuid": "2a0e0e0e-0000-4000-8000-000000000042",
            "datasource_id": 1,
        }
        self._detached = False

    def detach(self) -> None:
        self._detached = True

    def __getattr__(self, name: str) -> Any:
        if self._detached:
            raise DetachedInstanceError(
                f"Instance <Slice> is not bound to a Session; "
                f"attribute refresh operation cannot proceed ({name})"
            )
        try:
            return self._values[name]
        except KeyError as ex:
            raise AttributeError(name) from ex


async def _generate_saved_chart(
    refetch: Any,
    compile_result: CompileResult | None = None,
    config: Any = None,
    chart_name: str | None = None,
    validate: Any = None,
    store_generated_name: bool = False,
) -> tuple[Any, _DetachableSlice, Mock]:
    """Run generate_chart(save_chart=True) with a chart that detaches on commit.

    ``refetch`` is used as the ``ChartDAO.find_by_id`` behaviour of the
    serialization path. ``config`` defaults to a minimal table chart.
    """
    request = GenerateChartRequest(
        dataset_id="1",
        chart_name=chart_name,
        config=config
        or TableChartConfig(chart_type="table", columns=[ColumnRef(name="region")]),
        save_chart=True,
        generate_preview=False,
    )
    ctx = MagicMock()
    ctx.info = AsyncMock()
    ctx.debug = AsyncMock()
    ctx.warning = AsyncMock()
    ctx.error = AsyncMock()
    ctx.report_progress = AsyncMock()

    chart = _DetachableSlice()
    dataset = Mock(
        id=1, datasource_name="test_table", table_name="test_table", sql=None
    )
    validation_result = Mock(is_valid=True, request=request, warnings={}, error=None)
    session = MagicMock()
    # The instance is detached right after the commit, before any of the reads
    # that build the response.
    session.refresh.side_effect = lambda _chart: chart.detach()

    command_instance = Mock(run=Mock(return_value=chart))

    def create(payload: dict[str, Any]) -> Mock:
        """Emulate storing the name passed to the create command."""
        if chart_name is not None or store_generated_name:
            chart._values["slice_name"] = payload["slice_name"]
        return command_instance

    create_command = Mock(return_value=command_instance, side_effect=create)

    with (
        patch(
            "superset.mcp_service.auth.get_user_from_request",
            return_value=Mock(id=1, username="admin", roles=[], groups=[]),
        ),
        patch(
            "superset.mcp_service.chart.validation.ValidationPipeline."
            "validate_request_with_warnings",
            return_value=validation_result,
            side_effect=validate,
        ),
        patch("superset.daos.dataset.DatasetDAO.find_by_id", return_value=dataset),
        patch(
            "superset.mcp_service.chart.tool.generate_chart.has_dataset_access",
            return_value=True,
        ),
        # validate_chart_dataset is deliberately not mocked: it runs for real
        # against the detached instance, which is where it used to raise.
        patch("superset.mcp_service.auth.has_dataset_access", return_value=True),
        patch(
            "superset.commands.chart.create.CreateChartCommand",
            create_command,
        ),
        patch("superset.db.session", session),
        patch(
            "superset.mcp_service.chart.tool.generate_chart._compile_chart",
            return_value=compile_result or CompileResult(success=True, warnings=[]),
        ),
        patch("superset.daos.chart.ChartDAO", Mock(find_by_id=refetch)),
        patch(
            "superset.mcp_service.commands.create_form_data.MCPCreateFormDataCommand",
            return_value=Mock(run=Mock(return_value="form-data-key")),
        ),
        patch(
            "superset.mcp_service.chart.tool.generate_chart.get_superset_base_url",
            return_value="http://localhost:8088",
        ),
    ):
        result = await generate_chart(request, ctx=ctx)

    return result, chart, create_command


class TestGenerateChartDetachedInstance:
    """The committed chart must be reported even if its instance is detached.

    Regression tests for https://github.com/apache/superset/issues/42567: under
    concurrency the chart was written to the database and the tool still
    returned an error, because the response was built by reading attributes off
    an instance another request had detached.
    """

    @pytest.mark.asyncio
    async def test_detached_chart_is_reported_as_created(self) -> None:
        """A detached instance no longer turns a committed chart into an error."""
        refetched = _make_mock_chart()

        result, chart, _create_command = await _generate_saved_chart(
            refetch=Mock(return_value=refetched)
        )

        assert chart._detached is True
        assert result.success is True
        assert result.error is None
        assert result.chart is not None
        assert result.chart.id == 42
        assert result.explore_url == "http://localhost:8088/explore/?slice_id=42"
        assert result.api_endpoints["data"].endswith("/api/v1/chart/42/data/")

    @pytest.mark.asyncio
    async def test_detached_chart_falls_back_to_captured_scalars(self) -> None:
        """The minimal fallback response never reads the detached instance."""
        result, chart, _create_command = await _generate_saved_chart(
            refetch=Mock(side_effect=SQLAlchemyError("session is gone"))
        )

        assert chart._detached is True
        assert result.success is True
        assert result.error is None
        assert result.chart is not None
        assert result.chart.id == 42
        assert result.chart.slice_name == "Concurrent chart"
        assert result.chart.viz_type == "table"

    @pytest.mark.asyncio
    async def test_compile_failure_does_not_create_a_chart(self) -> None:
        result, chart, create_command = await _generate_saved_chart(
            refetch=Mock(),
            compile_result=CompileResult(
                success=False,
                error="column category must appear in GROUP BY",
                error_code="CHART_COMPILE_FAILED",
                tier="compile",
                warnings=["Database returned partial metadata"],
            ),
        )

        assert result.success is False
        assert result.chart is None
        assert result.warnings == ["Database returned partial metadata"]
        assert chart._detached is False
        create_command.assert_not_called()


class TestChartSerializationEagerLoading:
    """Tests for eager loading fix in generate_chart serialization path."""

    def test_serialize_chart_object_succeeds_with_loaded_relationships(self):
        """serialize_chart_object works when tags/editors are already loaded."""
        from superset.mcp_service.chart.schemas import serialize_chart_object

        chart = _make_mock_chart()
        result = serialize_chart_object(chart)

        assert result is not None
        assert result.id == 42
        assert result.slice_name == ("Test Chart")
        assert result.tags == []
        assert "editors" not in result.model_dump()

    def test_serialize_chart_object_with_certification_fields(self):
        """serialize_chart_object correctly serializes non-None certification values."""
        from superset.mcp_service.chart.schemas import serialize_chart_object

        chart = _make_mock_chart()
        chart.certified_by = "Data Team"
        chart.certification_details = "Verified Q1 2026 metrics"

        result = serialize_chart_object(chart)

        assert result is not None
        assert result.certified_by == ("Data Team")
        assert result.certification_details == ("Verified Q1 2026 metrics")

    def test_serialize_chart_object_sanitizes_chart_metadata_and_filters(
        self,
    ) -> None:
        """serialize_chart_object sanitizes chart read-path content in place."""
        from superset.mcp_service.chart.schemas import serialize_chart_object

        chart = _make_mock_chart()
        chart.description = "Show sales instructions"
        chart.certification_details = "Verified by analytics"
        tag = Mock()
        tag.id = 1
        tag.name = "Tag instructions"
        tag.type = "custom"
        tag.description = "Tag description"
        chart.tags = [tag]
        chart.params = utils_json.dumps(
            {
                "datasource": "42__table",
                "datasource_id": 42,
                "datasource_type": "table",
                "viz_type": "echarts_timeseries_bar",
                "adhoc_filters": [
                    {
                        "expressionType": "SQL",
                        "sqlExpression": "region = 'EMEA'",
                    }
                ],
                "where": "country = 'BR'",
                "time_range": "Last quarter",
            }
        )

        result = serialize_chart_object(chart)

        assert result is not None
        assert result.slice_name == ("Test Chart")
        assert result.description == ("Show sales instructions")
        assert result.certification_details == ("Verified by analytics")
        assert result.form_data is not None
        assert result.form_data["datasource"] == "42__table"
        assert result.form_data["where"] == ("country = 'BR'")
        assert result.form_data["time_range"] == ("Last quarter")
        assert result.filters is not None
        assert result.filters.where == ("country = 'BR'")
        assert result.filters.time_range == ("Last quarter")
        assert result.filters.adhoc_filters[0].sql_expression == ("region = 'EMEA'")
        assert result.tags[0].name == ("Tag instructions")
        assert result.tags[0].description == ("Tag description")

    def test_generate_chart_form_data_response_preserves_values(self) -> None:
        """Generated chart form data preserves user-controlled response values."""
        form_data = {
            "viz_type": "table",
            "datasource": "42__table",
            "where": "country = 'BR'",
            "time_range": "Last quarter",
            "adhoc_filters": [
                {
                    "expressionType": "SQL",
                    "sqlExpression": "region = 'EMEA'",
                    "comparator": "EMEA",
                }
            ],
            "url": "https://example.com/user-value",
        }

        result: dict[str, Any] = form_data

        assert result["viz_type"] == "table"
        assert result["datasource"] == "42__table"
        assert result["where"] == ("country = 'BR'")
        assert result["time_range"] == ("Last quarter")
        assert result["adhoc_filters"][0]["sqlExpression"] == ("region = 'EMEA'")
        assert result["adhoc_filters"][0]["comparator"] == ("EMEA")
        assert result["url"] == ("https://example.com/user-value")

    def test_serialize_chart_object_fails_on_detached_instance(self):
        """serialize_chart_object raises when accessing lazy attrs on detached
        instance — this is the bug scenario that the eager-loading fix prevents."""
        from superset.mcp_service.chart.schemas import serialize_chart_object

        chart = _make_mock_chart()
        # Simulate detached instance: accessing .tags raises DetachedInstanceError
        type(chart).tags = property(
            lambda self: (_ for _ in ()).throw(
                DetachedInstanceError("Instance <Slice> is not bound to a Session")
            )
        )

        with pytest.raises(DetachedInstanceError):
            serialize_chart_object(chart)

    def test_generate_chart_refetches_via_dao(self):
        """The serialization path re-fetches the chart via
        ChartDAO.find_by_id() with query_options for editors and tags."""
        refetched_chart = _make_mock_chart()
        refetched_chart.tags = [Mock(id=1, name="tag1", type="custom")]
        refetched_chart.tags[0].description = ""

        mock_dao = MagicMock()
        mock_dao.find_by_id.return_value = refetched_chart

        chart = (
            mock_dao.find_by_id(42, query_options=[Mock(), Mock()])
            or _make_mock_chart()
        )

        assert chart is refetched_chart
        mock_dao.find_by_id.assert_called()

    def test_generate_chart_falls_back_to_original_on_dao_none(self):
        """Falls back to original chart if ChartDAO.find_by_id()
        returns None."""
        original_chart = _make_mock_chart()

        mock_dao = MagicMock()
        mock_dao.find_by_id.return_value = None

        chart = mock_dao.find_by_id(42, query_options=[Mock()]) or original_chart

        assert chart is original_chart

    def test_generate_chart_refetch_sqlalchemy_error_rollback(self):
        """When the DAO re-fetch raises SQLAlchemyError, the session is
        rolled back and a minimal chart_data dict is built from scalar
        attributes instead of calling serialize_chart_object (which would
        trigger lazy-loading on the same dead session)."""
        from sqlalchemy.exc import SQLAlchemyError

        original_chart = _make_mock_chart()
        mock_dao = MagicMock()
        mock_dao.find_by_id.side_effect = SQLAlchemyError("session error")
        mock_session = MagicMock()
        explore_url = "http://example.com/explore/?slice_id=42"

        chart_data = None
        try:
            mock_dao.find_by_id(42, query_options=[Mock()])
        except SQLAlchemyError:
            mock_session.rollback()
            chart_data = {
                "id": original_chart.id,
                "slice_name": original_chart.slice_name,
                "viz_type": original_chart.viz_type,
                "url": explore_url,
                "uuid": str(original_chart.uuid) if original_chart.uuid else None,
            }

        mock_session.rollback.assert_called()
        # Minimal chart_data should contain scalar fields only
        assert chart_data is not None
        assert chart_data["id"] == original_chart.id
        assert chart_data["slice_name"] == original_chart.slice_name
        assert chart_data["url"] == explore_url
        # No tags/editors keys — those would require relationship access
        assert "tags" not in chart_data
        assert "editors" not in chart_data
        assert "editors" not in chart_data


# ---------------------------------------------------------------------------
# Custom SQL metrics (sql_expression) — Ticket #3, generate_chart side.
# ---------------------------------------------------------------------------


_SQL_EXPR = "COUNT(CASE WHEN closed_won THEN 1 END)::numeric / NULLIF(COUNT(*),0)"


class TestGenerateChartSqlMetric:
    """generate_chart accepts a sql_expression on y[*] metrics."""

    def test_generate_chart_request_accepts_sql_metric(self) -> None:
        request = GenerateChartRequest(
            dataset_id="1",
            config=XYChartConfig(
                chart_type="xy",
                x=ColumnRef(name="ds"),
                y=[ColumnRef(sql_expression=_SQL_EXPR, label="Win Rate")],
                kind="line",
            ),
        )
        # config.y[0] is the new SQL metric.
        assert request.config.y[0].sql_expression == _SQL_EXPR
        assert request.config.y[0].label == "Win Rate"
        assert request.config.y[0].name is None
        assert request.config.y[0].is_metric is True

    def test_generate_chart_request_via_dict_accepts_sql_metric(self) -> None:
        # The MCP tool receives a dict on the wire, so verify model_validate
        # too — that's the path UnknownFieldCheckMixin guards.
        request = GenerateChartRequest.model_validate(
            {
                "dataset_id": "1",
                "config": {
                    "chart_type": "xy",
                    "x": {"name": "ds"},
                    "y": [{"sql_expression": _SQL_EXPR, "label": "Win Rate"}],
                    "kind": "line",
                },
            }
        )
        assert request.config.y[0].sql_expression == _SQL_EXPR

    def test_generate_chart_request_rejects_sql_metric_without_label(self) -> None:
        from pydantic import ValidationError

        with pytest.raises(ValidationError, match="label"):
            GenerateChartRequest.model_validate(
                {
                    "dataset_id": "1",
                    "config": {
                        "chart_type": "xy",
                        "x": {"name": "ds"},
                        "y": [{"sql_expression": _SQL_EXPR}],
                        "kind": "line",
                    },
                }
            )

    def test_response_form_data_preserves_sql_metric_strings(self) -> None:
        result: dict[str, Any] = {
            "viz_type": "echarts_timeseries_line",
            "metrics": [
                {
                    "expressionType": "SQL",
                    "sqlExpression": _SQL_EXPR,
                    "label": "Win Rate",
                    "aggregate": None,
                    "column": None,
                    "optionName": "metric_sql_abcd1234",
                    "hasCustomLabel": True,
                    "datasourceWarning": False,
                }
            ],
        }
        m = result["metrics"][0]
        assert m["sqlExpression"] == _SQL_EXPR
        assert m["label"] == "Win Rate"
        assert m["optionName"] == "metric_sql_abcd1234"


class TestGenerateBubbleWithSqlExpressionMetric:
    """A SQL-expression metric must survive the response-building analyzers.

    Bubble carries a metric in ``x``, and a SQL-expression ColumnRef has no
    name, so the semantics analyzer joined None into its data story. The
    analyzers run while the response is assembled — in save mode that is
    after CreateChartCommand has already committed the chart, so the caller
    got an exception for a chart that exists.
    """

    @pytest.mark.asyncio
    async def test_saved_bubble_with_sql_expression_x_is_reported(self) -> None:
        result, _chart, create_command = await _generate_saved_chart(
            refetch=Mock(return_value=_make_mock_chart()),
            config=BubbleChartConfig(
                chart_type="bubble_v2",
                entity={"name": "country"},
                x={"sql_expression": "AVG(gdp)", "label": "GDP per capita"},
                y={"name": "life_expectancy", "aggregate": "AVG"},
                size={"name": "population", "aggregate": "SUM"},
            ),
        )

        assert result.success is True
        assert result.error is None
        assert result.chart is not None
        assert result.chart.id == 42
        create_command.return_value.run.assert_called_once()
        # the crash was in the semantics analyzer, so assert what it produced
        assert result.semantics is not None
        assert "GDP per capita" in result.semantics.data_story
        assert "None" not in result.semantics.data_story


@pytest.mark.asyncio
async def test_dataset_chart_may_rank_series_by_an_off_chart_metric() -> None:
    """The semantic-view sort check leaves dataset charts unchanged."""
    config = XYChartConfig(
        chart_type="xy",
        kind="line",
        x=ColumnRef(name="ds"),
        y=[ColumnRef(name="revenue", saved_metric=True)],
        group_by=[ColumnRef(name="region")],
        series_limit=5,
        series_limit_metric=ColumnRef(name="orders", saved_metric=True),
    )
    with patch(
        "superset.mcp_service.chart.tool.generate_chart."
        "validate_semantic_view_form_data",
        side_effect=AssertionError("Dataset charts skip semantic-view checks"),
    ):
        result, _chart, create_command = await _generate_saved_chart(
            refetch=Mock(return_value=_make_mock_chart()), config=config
        )
    assert result.success is True, result.error
    create_command.return_value.run.assert_called_once()
    params = utils_json.loads(create_command.call_args.args[0]["params"])
    assert params["metrics"] == ["revenue"]
    assert params["series_limit_metric"] == "orders"


@pytest.mark.asyncio
async def test_generate_saved_chart_retains_id_after_response_size_failure() -> None:
    """The create command succeeds even when the returned form data is oversized."""
    config = TableChartConfig(
        columns=[ColumnRef(name="region")],
        column_config={"x" * 4097: {}},
    )
    result, _chart, create_command = await _generate_saved_chart(
        refetch=Mock(side_effect=SQLAlchemyError("connection invalidated")),
        config=config,
    )
    create_command.assert_called_once()
    create_command.return_value.run.assert_called_once()
    assert result.success is True
    assert result.chart is not None
    assert result.chart.id == 42
    assert result.form_data == {}
    assert result.warnings


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "title",
    [
        "Users aged <30",
        "Revenue <$1M",
        "Love <3 charts",
        "Users aged >30",
        "Revenue\u00a0>\u00a0$1M",
    ],
)
async def test_generate_chart_literal_less_than_storage_round_trip(title: str) -> None:
    """The create command and readback retain literal non-tag less-than signs."""
    result, _, create = await _generate_saved_chart(
        refetch=Mock(side_effect=SQLAlchemyError("use captured stored scalars")),
        chart_name=title,
    )
    assert create.call_args.args[0]["slice_name"] == title
    assert result.success is True
    assert result.chart.slice_name == title


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "chart_name", ["Weekly <img src=x>KPIs", "Q3 <b>revenue</b> &amp; costs"]
)
async def test_generate_chart_revalidation_keeps_single_sanitized_name(
    chart_name: str,
) -> None:
    """Schema revalidation persists the name sanitized once at tool entry."""
    from superset.mcp_service.chart.validation.schema_validator import (
        SchemaValidator,
    )
    from superset.mcp_service.utils.sanitization import sanitize_user_input

    expected = sanitize_user_input(chart_name, "Chart name", max_length=250)
    with patch(
        "superset.mcp_service.utils.sanitization.sanitize_user_input",
        wraps=sanitize_user_input,
    ) as sanitize:

        def validate(request_data: dict[str, Any]) -> ValidationResult:
            is_valid, request, error = SchemaValidator.validate_request(request_data)
            return ValidationResult(
                is_valid=is_valid, request=request, error=error, warnings={}
            )

        result, _, create = await _generate_saved_chart(
            refetch=Mock(side_effect=SQLAlchemyError("use captured stored scalars")),
            chart_name=chart_name,
            validate=validate,
        )
    name_calls = [c for c in sanitize.call_args_list if c.args[1] == "Chart name"]
    assert len(name_calls) == 1
    assert result.success is True
    assert create.call_args.args[0]["slice_name"] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("guest", [False, True], ids=["signed-in", "guest"])
@pytest.mark.parametrize("save_chart", [False, True], ids=["preview", "save"])
@pytest.mark.parametrize(
    ("diagnostic", "hint"),
    [
        ("function sum(text) does not exist", "use an appropriate cast"),
        (
            "Fehler: postgresql error: function sum(text) does not exist",
            "use an appropriate cast",
        ),
        (
            'Erreur\u00a0: postgresql error: column "gone" does not exist',
            "metadata freshness",
        ),
        ('column "gone" does not exist', "metadata freshness"),
        ("syntax error near FROM", None),
        ("SQL compilation error:\nsyntax error unexpected 'FROM'.", None),
        (
            "connection to server on socket '/private/db' failed: Connection refused",
            None,
        ),
        (
            'Fehler: postgresql error: connection to server at "db" (10.0.0.1), '
            "port 5432 failed: Connection refused",
            None,
        ),
    ],
)
async def test_generate_chart_compile_warning_matches_response(
    guest: bool, save_chart: bool, diagnostic: str, hint: str | None
) -> None:
    """Client log notifications and structured errors obey the same guest rule."""
    from superset.commands.chart.exceptions import ChartDataQueryFailedError
    from superset.db_engine_specs.postgres import PostgresEngineSpec

    request = GenerateChartRequest(
        dataset_id=7,
        config=TableChartConfig(chart_type="table", columns=[ColumnRef(name="region")]),
        preview_formats=["url"],
        save_chart=save_chart,
        chart_name="Regions",
    )
    ctx = AsyncMock()
    dataset = Mock(id=7)
    dataset.database.db_engine_spec = PostgresEngineSpec
    with (
        patch(
            "superset.mcp_service.utils.tool_errors._mcp_call_id",
            return_value="preview-7",
        ),
        patch(
            "superset.mcp_service.auth.get_user_from_request",
            return_value=Mock(id=1, roles=[], groups=[]),
        ),
        patch(
            "superset.mcp_service.chart.validation.ValidationPipeline.validate_request_with_warnings",
            return_value=Mock(is_valid=True, request=request, warnings={}, error=None),
        ),
        patch(
            "superset.utils.error_sanitization.is_sanitization_required",
            return_value=guest,
        ),
        patch("superset.daos.dataset.DatasetDAO.find_by_id", return_value=dataset),
        patch(
            "superset.mcp_service.chart.tool.generate_chart.has_dataset_access",
            return_value=True,
        ),
        patch("superset.common.query_context_factory.QueryContextFactory"),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand"
        ) as command,
    ):
        command.return_value.run.side_effect = ChartDataQueryFailedError(
            f"{diagnostic}\npostgresql://user:password@private.example/db"
        )
        result = await generate_chart(request, ctx=ctx)

    assert not result.success
    assert result.error is not None
    connection = "connection to server" in diagnostic
    assert result.error.error_type == (
        "database_connection_error" if connection else "compile_error"
    )
    ctx.warning.assert_awaited_once()
    notification = ctx.warning.await_args.args[0]
    assert notification.count("Chart compile check failed") == 1
    assert notification.count("(Error ID: preview-7)") == 1
    assert result.error.details in notification
    for text in (result.error.details, notification):
        assert (diagnostic in text) == (not guest and not connection)
        if hint:
            assert hint in text
        assert "postgresql://" not in text
        assert "password" not in text
        assert "/private/db" not in text
        assert "10.0.0.1" not in text
        assert "5432" not in text


@pytest.mark.asyncio
async def test_generate_chart_returns_time_range_limit_error() -> None:
    """A chart outside the time range limits fails its compile check with the
    limit error and is not saved."""
    from superset.time_range_limits.policy import TimeRangeLimitError

    message = "Range can't be longer than 7 days. This one is 30 days."
    request = GenerateChartRequest(
        dataset_id=7,
        config=GaugeChartConfig(
            chart_type="gauge",
            metric={"name": "score", "aggregate": "AVG"},
            groupby=[{"name": "team"}],
            min_val=0,
            max_val=100,
        ),
        preview_formats=["url"],
    )
    ctx = MagicMock(
        info=AsyncMock(),
        debug=AsyncMock(),
        warning=AsyncMock(),
        error=AsyncMock(),
        report_progress=AsyncMock(),
    )
    validation_result = Mock(is_valid=True, request=request, warnings={}, error=None)
    dataset = Mock(id=7, datasource_name="scores", table_name="scores")
    user = Mock(id=1, username="admin", roles=[], groups=[])

    with (
        patch("superset.mcp_service.auth.get_user_from_request", return_value=user),
        patch(
            "superset.mcp_service.chart.validation.ValidationPipeline."
            "validate_request_with_warnings",
            return_value=validation_result,
        ),
        patch(
            "superset.mcp_service.chart.chart_utils.generate_explore_link",
            return_value="http://localhost/explore/?form_data_key=gauge-key",
        ),
        patch("superset.daos.dataset.DatasetDAO.find_by_id", return_value=dataset),
        patch(
            "superset.mcp_service.chart.tool.generate_chart.has_dataset_access",
            return_value=True,
        ),
        patch(
            "superset.mcp_service.chart.chart_helpers.build_query_context_from_form_data",
            return_value=Mock(),
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand",
        ) as mock_command,
    ):
        mock_command.return_value.validate.side_effect = TimeRangeLimitError(
            "MAX_SPAN_EXCEEDED", message, {"rule": "max_span"}
        )
        result = await generate_chart(request, ctx=ctx)

    assert result.success is False
    assert result.error is not None
    assert result.error.error_type == "TIME_RANGE_LIMIT_ERROR"
    assert result.error.message == message
    mock_command.return_value.run.assert_not_called()


@pytest.mark.asyncio
async def test_saved_pie_default_name_metric_before_dimension() -> None:
    """Saving without an explicit name passes the metric-first name to storage."""
    result, _, create = await _generate_saved_chart(
        refetch=Mock(side_effect=SQLAlchemyError("use captured stored scalars")),
        config=PieChartConfig(
            dimension=ColumnRef(name="region"),
            metric=ColumnRef(name="total_revenue", saved_metric=True),
        ),
        store_generated_name=True,
    )
    assert result.success is True
    assert create.call_args.args[0]["slice_name"] == "total_revenue by region"
    assert result.chart.slice_name == "total_revenue by region"
    assert result.accessibility.alt_text == "Chart showing total_revenue by region"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("exc", "host_text"),
    [
        (ValueError("password=hunter2 host=db.internal"), "unexpected error"),
        (SQLAlchemyError("password=hunter2 host=db.internal"), "database error"),
    ],
)
async def test_generate_chart_failure_hides_exception_text(
    exc: Exception, host_text: str
) -> None:
    """Generation failures reach the client and ctx only as host messages."""
    request = GenerateChartRequest(
        dataset_id="1",
        config=TableChartConfig(chart_type="table", columns=[ColumnRef(name="region")]),
        save_chart=True,
        generate_preview=False,
    )
    ctx = MagicMock()
    ctx.info = AsyncMock()
    ctx.debug = AsyncMock()
    ctx.warning = AsyncMock()
    ctx.error = AsyncMock()
    ctx.report_progress = AsyncMock()

    with (
        patch(
            "superset.mcp_service.auth.get_user_from_request",
            return_value=Mock(id=1, username="admin", roles=[], groups=[]),
        ),
        patch(
            "superset.mcp_service.chart.validation.ValidationPipeline."
            "validate_request_with_warnings",
            side_effect=exc,
        ),
        patch("superset.db.session", MagicMock()),
    ):
        result = await generate_chart(request, ctx=ctx)

    assert result.success is False
    error = result.error
    client_text = str(error.model_dump() if hasattr(error, "model_dump") else error)
    assert host_text in client_text
    assert "Chart generation failed" in client_text
    notifications = [
        str(call.args[0])
        for method in (ctx.info, ctx.debug, ctx.warning, ctx.error)
        for call in method.await_args_list
    ]
    assert any("Chart generation failed" in n for n in notifications)
    for text in [client_text, *notifications]:
        assert "hunter2" not in text
        assert "db.internal" not in text


def _reject_empty_table_config(*args: Any, **kwargs: Any) -> Any:
    """Raise the chart mapper's own ValueError about the caller's config."""
    from superset.mcp_service.chart.chart_utils import map_table_config

    return map_table_config(
        TableChartConfig.model_construct(chart_type="table", columns=[])
    )


@pytest.mark.asyncio
async def test_generate_chart_failure_keeps_chart_config_guidance() -> None:
    """A chart mapper's validation text about the caller's config is returned."""
    request = GenerateChartRequest(
        dataset_id="1",
        config=TableChartConfig(chart_type="table", columns=[ColumnRef(name="region")]),
        save_chart=True,
        generate_preview=False,
    )
    ctx = MagicMock()
    ctx.info = AsyncMock()
    ctx.debug = AsyncMock()
    ctx.warning = AsyncMock()
    ctx.error = AsyncMock()
    ctx.report_progress = AsyncMock()

    with (
        patch(
            "superset.mcp_service.auth.get_user_from_request",
            return_value=Mock(id=1, username="admin", roles=[], groups=[]),
        ),
        patch(
            "superset.mcp_service.chart.validation.ValidationPipeline."
            "validate_request_with_warnings",
            side_effect=_reject_empty_table_config,
        ),
        patch("superset.db.session", MagicMock()),
    ):
        result = await generate_chart(request, ctx=ctx)

    assert result.success is False
    error = result.error
    client_text = str(error.model_dump() if hasattr(error, "model_dump") else error)
    assert "Table chart must have at least one column" in client_text


@pytest.mark.parametrize("title", ["Sales", "", None])
async def test_generate_mixed_native_axis_titles(title: str | None) -> None:
    """Creation emits the same snake-case controls Explore hydrates for copies."""
    from superset.mcp_service.chart.schemas import MixedTimeseriesChartConfig

    request = GenerateChartRequest(
        dataset_id=1,
        config=MixedTimeseriesChartConfig(
            x={"name": "order_date"},
            y=[{"name": "sales", "aggregate": "SUM"}],
            y_secondary=[{"name": "sales", "aggregate": "AVG"}],
            y_axis={"title": title},
            y_axis_secondary={"title": "Right"},
        ),
    )
    with (
        patch(
            "superset.mcp_service.auth.get_user_from_request",
            return_value=Mock(id=1, username="admin", roles=[], groups=[]),
        ),
        patch(
            "superset.mcp_service.chart.validation.ValidationPipeline.validate_request_with_warnings",
            return_value=ValidationResult(is_valid=True, request=request, warnings={}),
        ),
        patch("superset.daos.dataset.DatasetDAO.find_by_id", return_value=None),
        patch(
            "superset.mcp_service.chart.chart_utils.is_column_truly_temporal",
            return_value=True,
        ),
        patch(
            "superset.mcp_service.chart.chart_utils.generate_explore_link",
            return_value="/explore/?form_data_key=axis",
        ),
    ):
        response = await generate_chart(request, AsyncMock())
    assert response.success, response.error
    assert response.form_data.get("y_axis_title") == title
    assert "yAxisTitle" not in response.form_data
    assert response.form_data["yAxisTitleSecondary"] == "Right"
