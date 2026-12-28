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
Unit tests for get_chart_preview MCP tool
"""

import importlib
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy.exc import OperationalError

from superset.common.db_query_status import QueryStatus
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import SupersetSecurityException
from superset.mcp_service.chart.schemas import (
    AccessibilityMetadata,
    ASCIIPreview,
    ChartError,
    ChartPreview,
    GetChartPreviewRequest,
    InteractivePreview,
    PerformanceMetadata,
    TablePreview,
    URLPreview,
    VegaLitePreview,
)
from superset.mcp_service.chart.tool.get_chart_preview import (
    _build_chart_description,
    _build_query_columns,
    _build_query_metrics,
    _first_query_has_fields,
    _no_query_fields_error,
    ASCIIPreviewStrategy,
    PreviewFormatStrategy,
    TablePreviewStrategy,
    VegaLitePreviewStrategy,
)
from superset.utils import json as utils_json
from superset.utils.core import GenericDataType
from tests.unit_tests.mcp_service.chart.query_result_fixtures import (
    chart_data_command_result,
)


def test_preview_documentation_excludes_row_completeness() -> None:
    """Preview documentation must not promise evidence absent from its schema."""
    row_evidence = {"truncated", "row_limit", "total_rows"}
    assert row_evidence.isdisjoint(ChartPreview.model_fields)
    docs = (
        Path(__file__).resolve().parents[5]
        / "docs/admin_docs/configuration/mcp-server.mdx"
    ).read_text(encoding="utf-8")
    evidence_section = docs.split("### Result evidence in the other data tools", 1)[1]
    evidence_section = evidence_section.split("\n### ", 1)[0]
    normalized = " ".join(evidence_section.split())
    assert (
        "`get_chart_preview` does not report `truncated`, `row_limit` or `total_rows`."
        in normalized
    )
    assert (
        "Use `get_chart_data` to check whether a chart result is complete."
        in normalized
    )


@pytest.mark.parametrize(
    "strategy_class,preview_format",
    [
        (ASCIIPreviewStrategy, "ascii"),
        (TablePreviewStrategy, "table"),
        (VegaLitePreviewStrategy, "vega_lite"),
    ],
)
def test_saved_virtual_dataset_previews_seed_all_jinja_form_data_macros(
    app: Any,
    strategy_class: type[PreviewFormatStrategy],
    preview_format: str,
) -> None:
    """Saved preview strategies seed url_param/filter_values/get_filters inputs."""
    from flask import g

    from superset.common.query_object import QueryObject
    from superset.jinja_context import ExtraCache

    query = QueryObject(
        columns=["region"],
        metrics=["count"],
        filters=[{"col": "region", "op": "IN", "val": ["North"]}],
    )
    query_context = SimpleNamespace(
        queries=[query],
        form_data={"url_params": {"tenant": "acme"}},
    )
    events: list[str] = []

    class ChartDataCommand:
        def __init__(self, built_query_context: object) -> None:
            events.append("construct")
            assert built_query_context is query_context
            # Construction may initialize datasource/query processors, so all
            # three virtual-dataset Jinja inputs must already be available.
            assert g.form_data["queries"][0]["url_params"] == {"tenant": "acme"}
            cache = ExtraCache(
                query_context_filters=g.form_data["queries"][0]["filters"]
            )
            assert cache.url_param("tenant", escape_result=False) == "acme"
            assert cache.filter_values("region") == ["North"]
            assert cache.get_filters("region") == [
                {"col": "region", "op": "IN", "val": ["North"]}
            ]

        def validate(self) -> None:
            events.append("validate")

        def run(self) -> dict[str, Any]:
            events.append("run")
            return chart_data_command_result(
                [{"region": "North", "count": float("nan")}],
                columns=["region", "count"],
                coltypes=[GenericDataType.STRING, GenericDataType.NUMERIC],
            )

    chart = SimpleNamespace(
        id=17,
        slice_name="Virtual dataset chart",
        viz_type="table",
        datasource_id=9,
        datasource_type="table",
        params=utils_json.dumps(
            {
                "viz_type": "table",
                "groupby": ["region"],
                "metrics": ["count"],
                "url_params": {"tenant": "acme"},
            }
        ),
    )

    with (
        app.app_context(),
        patch(
            "superset.mcp_service.chart.tool.get_chart_preview."
            "build_query_context_from_form_data",
            return_value=query_context,
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand",
            ChartDataCommand,
        ),
    ):
        result = strategy_class(
            chart,
            GetChartPreviewRequest(identifier=17, format=preview_format),
        ).generate()

    assert not isinstance(result, ChartError)
    assert events == ["construct", "validate", "run"]


@pytest.mark.parametrize(
    "strategy_class,preview_format",
    [
        (ASCIIPreviewStrategy, "ascii"),
        (TablePreviewStrategy, "table"),
        (VegaLitePreviewStrategy, "vega_lite"),
    ],
)
def test_saved_preview_seeding_keeps_strict_first_query_result_validation(
    strategy_class: type[PreviewFormatStrategy],
    preview_format: str,
) -> None:
    query_context = MagicMock()

    class ChartDataCommand:
        def __init__(self, built_query_context: object) -> None:
            assert built_query_context is query_context

        def validate(self) -> None:
            pass

        def run(self) -> dict[str, Any]:
            return {"queries": []}

    chart = SimpleNamespace(
        id=18,
        slice_name="Malformed saved result",
        viz_type="table",
        datasource_id=9,
        datasource_type="table",
        params=utils_json.dumps(
            {"viz_type": "table", "groupby": ["region"], "metrics": ["count"]}
        ),
    )

    with (
        patch(
            "superset.mcp_service.chart.tool.get_chart_preview."
            "build_query_context_from_form_data",
            return_value=query_context,
        ),
        patch(
            "superset.charts.data.form_data.set_query_context_form_data",
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand",
            ChartDataCommand,
        ),
    ):
        result = strategy_class(
            chart,
            GetChartPreviewRequest(identifier=18, format=preview_format),
        ).generate()

    assert isinstance(result, ChartError)
    assert result.error_type == "InvalidQueryResult"
    assert result.error_type == "InvalidQueryResult"


@pytest.mark.parametrize(
    "strategy_class,preview_format",
    [
        (ASCIIPreviewStrategy, "ascii"),
        (TablePreviewStrategy, "table"),
        (VegaLitePreviewStrategy, "vega_lite"),
    ],
)
def test_saved_previews_validate_hostile_secondary_results_without_hooks(
    strategy_class: type[PreviewFormatStrategy], preview_format: str
) -> None:
    class HostileList(list[object]):
        def __iter__(self):
            raise AssertionError("hostile secondary list hook executed")

    command = MagicMock()
    command.run.return_value = {
        "queries": [{"data": [{"region": "North"}]}, {"data": HostileList()}]
    }
    chart = SimpleNamespace(
        id=19,
        slice_name="Hostile secondary result",
        viz_type="table",
        datasource_id=9,
        datasource_type="table",
        params=utils_json.dumps(
            {"viz_type": "table", "groupby": ["region"], "metrics": ["count"]}
        ),
    )

    with (
        patch(
            "superset.mcp_service.chart.tool.get_chart_preview."
            "build_query_context_from_form_data",
            return_value=MagicMock(),
        ),
        patch("superset.charts.data.form_data.set_query_context_form_data"),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand",
            return_value=command,
        ),
    ):
        result = strategy_class(
            chart,
            GetChartPreviewRequest(identifier=19, format=preview_format),
        ).generate()

    assert isinstance(result, ChartError)


@pytest.mark.parametrize(
    "strategy_class,preview_format",
    [
        (ASCIIPreviewStrategy, "ascii"),
        (TablePreviewStrategy, "table"),
        (VegaLitePreviewStrategy, "vega_lite"),
    ],
)
@pytest.mark.parametrize(
    "value",
    [10**5000, b"\xff" * 65_537, QueryStatus.SUCCESS],
    ids=["huge-int", "oversized-bytes", "query-status"],
)
def test_saved_previews_reject_noncanonical_scalars_before_rendering(
    strategy_class: type[PreviewFormatStrategy], preview_format: str, value: Any
) -> None:
    command = MagicMock()
    command.run.return_value = {
        "queries": [
            {
                "data": [{"value": value}],
                "colnames": ["value"],
                "coltypes": [0],
            }
        ]
    }
    chart = SimpleNamespace(
        id=20,
        slice_name="Invalid scalar",
        viz_type="table",
        datasource_id=9,
        datasource_type="table",
        params=utils_json.dumps({"viz_type": "table", "all_columns": ["value"]}),
    )

    with (
        patch(
            "superset.mcp_service.chart.tool.get_chart_preview."
            "build_query_context_from_form_data",
            return_value=MagicMock(),
        ),
        patch("superset.charts.data.form_data.set_query_context_form_data"),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand",
            return_value=command,
        ),
    ):
        result = strategy_class(
            chart,
            GetChartPreviewRequest(identifier=20, format=preview_format),
        ).generate()

    assert isinstance(result, ChartError)
    assert result.error_type == "InvalidQueryResult"


@pytest.mark.parametrize(
    "strategy_class,preview_format",
    [
        (ASCIIPreviewStrategy, "ascii"),
        (TablePreviewStrategy, "table"),
        (VegaLitePreviewStrategy, "vega_lite"),
    ],
)
def test_saved_previews_reject_hostile_enum_without_dispatching_hooks(
    strategy_class: type[PreviewFormatStrategy], preview_format: str
) -> None:
    from enum import Enum

    class HostileEnum(Enum):
        VALUE = "hostile"

        def __getattribute__(self, name):
            if name == "value":
                raise AssertionError("hostile enum value hook executed")
            return object.__getattribute__(self, name)

        def __str__(self):
            raise AssertionError("hostile enum string hook executed")

    command = MagicMock()
    command.run.return_value = {
        "queries": [{"data": [], "metadata": HostileEnum.VALUE}]
    }
    chart = SimpleNamespace(
        id=20,
        slice_name="Hostile enum result",
        viz_type="table",
        datasource_id=9,
        datasource_type="table",
        params=utils_json.dumps(
            {"viz_type": "table", "groupby": ["region"], "metrics": ["count"]}
        ),
    )

    with (
        patch(
            "superset.mcp_service.chart.tool.get_chart_preview."
            "build_query_context_from_form_data",
            return_value=MagicMock(),
        ),
        patch("superset.charts.data.form_data.set_query_context_form_data"),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand",
            return_value=command,
        ),
    ):
        result = strategy_class(
            chart,
            GetChartPreviewRequest(identifier=20, format=preview_format),
        ).generate()

    assert isinstance(result, ChartError)
    assert result.error_type == "InvalidQueryResult"


def _gauge_chart() -> SimpleNamespace:
    """Build a saved Gauge chart with its native form_data controls."""
    return SimpleNamespace(
        id=104,
        slice_name="SLA Gauge",
        viz_type="gauge_chart",
        datasource_id=1,
        datasource_type="table",
        params=utils_json.dumps(
            {
                "viz_type": "gauge_chart",
                "metric": "saved_sla",
                "groupby": ["team"],
                "row_limit": 3,
                "min_val": 0,
                "max_val": 100,
                "value_formatter": "{value}%",
            }
        ),
    )


@patch("superset.commands.chart.data.get_data_command.ChartDataCommand")
@patch(
    "superset.mcp_service.chart.tool.get_chart_preview."
    "build_query_context_from_form_data"
)
def test_saved_gauge_ascii_preview_uses_native_row_limit_and_renderer(
    mock_build_query_context, mock_command
) -> None:
    query_context = SimpleNamespace(
        queries=[SimpleNamespace(metrics=["saved_sla"], columns=["team"])]
    )
    mock_build_query_context.return_value = query_context
    mock_command.return_value.validate.return_value = None
    mock_command.return_value.run.return_value = {
        "queries": [{"data": [{"team": "Blue", "saved_sla": 88}]}]
    }

    preview = ASCIIPreviewStrategy(
        _gauge_chart(), GetChartPreviewRequest(identifier=104, format="ascii")
    ).generate()

    assert isinstance(preview, ASCIIPreview)
    assert "Gauge Chart" in preview.ascii_content
    assert "Blue" in preview.ascii_content
    assert "88%" in preview.ascii_content
    assert mock_build_query_context.call_args.kwargs["row_limit"] == 3


def _bubble_chart() -> SimpleNamespace:
    """Build a saved Bubble chart with its native form_data controls."""
    return SimpleNamespace(
        id=109,
        slice_name="GDP vs life expectancy",
        viz_type="bubble_v2",
        datasource_id=1,
        datasource_type="table",
        params=utils_json.dumps(
            {
                "viz_type": "bubble_v2",
                "entity": "country",
                "series": "continent",
                "x": {"label": "AVG(gdp)"},
                "y": {"label": "AVG(life_expectancy)"},
                "size": {"label": "SUM(population)"},
                "row_limit": 100,
            }
        ),
    )


@patch("superset.commands.chart.data.get_data_command.ChartDataCommand")
@patch(
    "superset.mcp_service.chart.tool.get_chart_preview."
    "build_query_context_from_form_data"
)
def test_saved_chart_preview_forwards_its_own_sort_direction(
    mock_build_query_context, mock_command
) -> None:
    """The preview must not assert a sort direction the chart did not ask for.

    These strategies used to pass a hardcoded order_desc=True. Since an
    explicit argument outranks form_data in the query builder, that silently
    flipped a saved ascending sort to descending — with a row limit, it
    changes which rows come back, not just their order.
    """
    chart = _bubble_chart()
    chart.params = utils_json.dumps(
        {
            "viz_type": "bubble_v2",
            "entity": "country",
            "x": {"label": "AVG(gdp)"},
            "y": {"label": "AVG(life_expectancy)"},
            "size": {"label": "SUM(population)"},
            "orderby": {"label": "SUM(population)"},
            "order_desc": False,
            "row_limit": 1,
        }
    )
    mock_build_query_context.return_value = SimpleNamespace(
        queries=[SimpleNamespace(metrics=["SUM(population)"], columns=["country"])]
    )
    mock_command.return_value.validate.return_value = None
    mock_command.return_value.run.return_value = {
        "queries": [{"data": [{"country": "France", "SUM(population)": 67000000}]}]
    }

    VegaLitePreviewStrategy(
        chart, GetChartPreviewRequest(identifier=109, format="vega_lite")
    ).generate()

    assert mock_build_query_context.call_args.kwargs["order_desc"] is False


@patch("superset.commands.chart.data.get_data_command.ChartDataCommand")
@patch(
    "superset.mcp_service.chart.tool.get_chart_preview."
    "build_query_context_from_form_data"
)
def test_saved_bubble_vega_preview_encodes_its_three_metrics(
    mock_build_query_context, mock_command
) -> None:
    """A saved bubble chart must reach the bubble renderer, not the fallback.

    The generic spec builder reads positions off the first columns it finds,
    which for bubble result rows means x=country, y=continent and no size or
    color encoding at all.
    """
    mock_build_query_context.return_value = SimpleNamespace(
        queries=[
            SimpleNamespace(
                metrics=["AVG(gdp)", "AVG(life_expectancy)", "SUM(population)"],
                columns=["country", "continent"],
            )
        ]
    )
    mock_command.return_value.validate.return_value = None
    mock_command.return_value.run.return_value = {
        "queries": [
            {
                "data": [
                    {
                        "country": "France",
                        "continent": "Europe",
                        "AVG(gdp)": 44.5,
                        "AVG(life_expectancy)": 82.5,
                        "SUM(population)": 67000000,
                    }
                ]
            }
        ]
    }

    preview = VegaLitePreviewStrategy(
        _bubble_chart(), GetChartPreviewRequest(identifier=109, format="vega_lite")
    ).generate()

    assert isinstance(preview, VegaLitePreview)
    assert preview.specification["mark"] == "circle"
    encoding = preview.specification["encoding"]
    assert encoding["x"]["field"] == "AVG(gdp)"
    assert encoding["y"]["field"] == "AVG(life_expectancy)"
    assert encoding["size"]["field"] == "SUM(population)"
    assert encoding["color"]["field"] == "continent"


@patch("superset.commands.chart.data.get_data_command.ChartDataCommand")
@patch(
    "superset.mcp_service.chart.tool.get_chart_preview."
    "build_query_context_from_form_data"
)
def test_saved_gauge_vega_preview_surfaces_runtime_metric_error(
    mock_build_query_context, mock_command
) -> None:
    mock_build_query_context.return_value = SimpleNamespace(
        queries=[SimpleNamespace(metrics=["saved_sla"], columns=["team"])]
    )
    mock_command.return_value.validate.return_value = None
    mock_command.return_value.run.return_value = {
        "queries": [{"data": [{"team": "Blue", "saved_sla": "bad"}]}]
    }

    preview = VegaLitePreviewStrategy(
        _gauge_chart(), GetChartPreviewRequest(identifier=104, format="vega_lite")
    ).generate()

    assert isinstance(preview, ChartError)
    assert preview.error_type == "NonNumericGaugeMetric"


@pytest.mark.parametrize("guest", [False, True], ids=["signed-in", "guest"])
@patch("superset.commands.chart.data.get_data_command.ChartDataCommand")
@patch(
    "superset.mcp_service.chart.tool.get_chart_preview."
    "build_query_context_from_form_data"
)
def test_late_plugin_preview_error_keeps_guidance_for_signed_in_user(
    mock_build_query_context: MagicMock, mock_command: MagicMock, guest: bool
) -> None:
    """A plugin refusal found while building the spec keeps its text.

    The spec builder re-resolves the plugin from the chart's own viz_type and
    raises the plugin's message; the preview reports it like the direct path
    does for a signed-in user, and gives an embedded guest the generic text.
    """
    from superset.mcp_service.chart.schemas import ChartError
    from superset.utils.error_sanitization import GENERIC_ERROR_MESSAGE

    mock_build_query_context.return_value = SimpleNamespace(
        queries=[SimpleNamespace(metrics=["saved_sla"], columns=["team"])]
    )
    mock_command.return_value.validate.return_value = None
    mock_command.return_value.run.return_value = {
        "queries": [{"data": [{"team": "Blue", "saved_sla": 88}]}]
    }
    guidance = "Gauge metric 'saved_sla' must be numeric"
    with (
        patch(
            "superset.mcp_service.chart.tool.get_chart_preview."
            "plugin_vega_lite_preview",
            side_effect=[
                None,
                ChartError(error=guidance, error_type="NonNumericGaugeMetric"),
            ],
        ),
        patch(
            "superset.mcp_service.chart.tool.get_chart_preview."
            "fallback_vega_lite_preview",
            return_value=None,
        ),
        patch(
            "superset.utils.error_sanitization.is_sanitization_required",
            return_value=guest,
        ),
    ):
        preview = VegaLitePreviewStrategy(
            _gauge_chart(), GetChartPreviewRequest(identifier=104, format="vega_lite")
        ).generate()

    assert isinstance(preview, ChartError)
    assert preview.error_type == "VegaLiteGenerationError"
    if guest:
        assert guidance not in preview.error
        assert str(GENERIC_ERROR_MESSAGE) in preview.error
    else:
        assert preview.error.startswith(
            f"Failed to generate Vega-Lite preview: {guidance}"
        )


class TestPreviewXAxisInQueryContext:
    """Tests for x_axis inclusion in preview query context columns.

    When generating chart previews (table, vega_lite), the query context must
    include both x_axis and groupby columns. Previously only groupby was used,
    causing series charts with group_by to lose the x_axis dimension.
    """

    def test_table_preview_includes_x_axis_and_groupby(self):
        """Test that table preview builds columns with both x_axis and groupby."""
        form_data = {
            "x_axis": "territory",
            "groupby": ["year"],
            "metrics": [{"label": "SUM(sales)"}],
        }

        x_axis_config = form_data.get("x_axis")
        groupby_columns = form_data.get("groupby", [])
        columns = groupby_columns.copy()
        if x_axis_config and isinstance(x_axis_config, str):
            if x_axis_config not in columns:
                columns.insert(0, x_axis_config)

        assert columns == ["territory", "year"]

    def test_vega_lite_preview_includes_x_axis_and_groupby(self):
        """Test that vega_lite preview builds columns with both x_axis and groupby."""
        form_data = {
            "x_axis": "platform",
            "groupby": ["genre"],
            "metrics": [{"label": "SUM(global_sales)"}],
        }

        x_axis_config = form_data.get("x_axis")
        groupby_columns = form_data.get("groupby", [])
        columns = groupby_columns.copy()
        if x_axis_config and isinstance(x_axis_config, str):
            if x_axis_config not in columns:
                columns.insert(0, x_axis_config)

        assert columns == ["platform", "genre"]

    def test_preview_x_axis_dict_format(self):
        """Test preview column building with x_axis as dict."""
        form_data = {
            "x_axis": {"column_name": "order_date"},
            "groupby": ["region"],
            "metrics": [{"label": "SUM(revenue)"}],
        }

        x_axis_config = form_data.get("x_axis")
        groupby_columns = form_data.get("groupby", [])
        columns = groupby_columns.copy()
        if x_axis_config and isinstance(x_axis_config, str):
            if x_axis_config not in columns:
                columns.insert(0, x_axis_config)
        elif x_axis_config and isinstance(x_axis_config, dict):
            col_name = x_axis_config.get("column_name")
            if col_name and col_name not in columns:
                columns.insert(0, col_name)

        assert columns == ["order_date", "region"]

    def test_preview_no_groupby_x_axis_only(self):
        """Test preview with x_axis but no groupby."""
        form_data = {
            "x_axis": "date",
            "metrics": [{"label": "SUM(sales)"}],
        }

        x_axis_config = form_data.get("x_axis")
        groupby_columns = form_data.get("groupby", [])
        columns = groupby_columns.copy()
        if x_axis_config and isinstance(x_axis_config, str):
            if x_axis_config not in columns:
                columns.insert(0, x_axis_config)

        assert columns == ["date"]

    def test_preview_no_x_axis_groupby_only(self):
        """Test preview with groupby but no x_axis (e.g., table chart)."""
        form_data = {
            "groupby": ["category", "region"],
            "metrics": [{"label": "COUNT(*)"}],
        }

        x_axis_config = form_data.get("x_axis")
        groupby_columns = form_data.get("groupby", [])
        columns = groupby_columns.copy()
        if x_axis_config and isinstance(x_axis_config, str):
            if x_axis_config not in columns:
                columns.insert(0, x_axis_config)

        assert columns == ["category", "region"]

    def test_preview_x_axis_not_duplicated(self):
        """Test x_axis isn't duplicated if already in groupby."""
        form_data = {
            "x_axis": "territory",
            "groupby": ["territory", "year"],
            "metrics": [{"label": "SUM(sales)"}],
        }

        x_axis_config = form_data.get("x_axis")
        groupby_columns = form_data.get("groupby", [])
        columns = groupby_columns.copy()
        if x_axis_config and isinstance(x_axis_config, str):
            if x_axis_config not in columns:
                columns.insert(0, x_axis_config)

        assert columns == ["territory", "year"]


def _assert_template_filter_status(result: Any, strict: bool) -> None:
    """A template-consumed filter is unresolved; strict mode refuses rows."""
    if strict:
        assert isinstance(result, ChartError)
        assert result.error_type == "FilterNotApplied"
        return
    assert isinstance(result, ChartPreview)
    assert [status.status for status in result.filter_status] == ["unresolved"]
    assert "template" in (result.filter_status[0].reason or "")


class TestGetChartPreview:
    """Tests for get_chart_preview MCP tool."""

    @pytest.mark.asyncio
    async def test_get_chart_preview_request_structure(self):
        """Test that preview request structures are properly formed."""
        # Numeric ID request
        request1 = GetChartPreviewRequest(identifier=123, format="url")
        assert request1.identifier == 123
        assert request1.format == "url"
        # Default dimensions are set
        assert request1.width == 800
        assert request1.height == 600

        # String ID request
        request2 = GetChartPreviewRequest(identifier="456", format="ascii")
        assert request2.identifier == "456"
        assert request2.format == "ascii"

        # UUID request
        request3 = GetChartPreviewRequest(
            identifier="a1b2c3d4-e5f6-7890-abcd-ef1234567890", format="table"
        )
        assert request3.identifier == "a1b2c3d4-e5f6-7890-abcd-ef1234567890"
        assert request3.format == "table"

        # Default format
        request4 = GetChartPreviewRequest(identifier=789)
        assert request4.format == "ascii"  # default

    @pytest.mark.asyncio
    async def test_preview_format_types(self):
        """Test different preview format types."""
        formats = ["url", "ascii", "table"]
        for fmt in formats:
            request = GetChartPreviewRequest(identifier=1, format=fmt)
            assert request.format == fmt

    @pytest.mark.asyncio
    async def test_url_preview_structure(self):
        """Test URLPreview response structure."""
        preview = URLPreview(
            preview_url="http://example.com/explore/?slice_id=123",
            width=800,
            height=600,
        )
        assert preview.type == "url"
        assert preview.preview_url == "http://example.com/explore/?slice_id=123"
        assert preview.width == 800
        assert preview.height == 600
        assert preview.supports_interaction is True

    @pytest.mark.asyncio
    async def test_ascii_preview_structure(self):
        """Test ASCIIPreview response structure."""
        ascii_art = """
┌─────────────────────────┐
│    Sales by Region      │
├─────────────────────────┤
│ North  ████████ 45%     │
│ South  ██████   30%     │
│ East   ████     20%     │
│ West   ██       5%      │
└─────────────────────────┘
"""
        preview = ASCIIPreview(
            ascii_content=ascii_art.strip(),
            width=25,
            height=8,
        )
        assert preview.type == "ascii"
        assert "Sales by Region" in preview.ascii_content
        assert preview.width == 25
        assert preview.height == 8

    @pytest.mark.asyncio
    async def test_table_preview_structure(self):
        """Test TablePreview response structure."""
        table_content = """
| Region | Sales  | Profit |
|--------|--------|--------|
| North  | 45000  | 12000  |
| South  | 30000  | 8000   |
| East   | 20000  | 5000   |
| West   | 5000   | 1000   |
"""
        preview = TablePreview(
            table_data=table_content.strip(),
            row_count=4,
            supports_sorting=True,
        )
        assert preview.type == "table"
        assert "Region" in preview.table_data
        assert "North" in preview.table_data
        assert preview.row_count == 4
        assert preview.supports_sorting is True

    @pytest.mark.asyncio
    async def test_chart_preview_response_structure(self):
        """Test the expected response structure for chart preview."""
        # Core fields that should always be present
        _ = [
            "chart_id",
            "chart_name",
            "chart_type",
            "explore_url",
            "content",  # Union of URLPreview | ASCIIPreview | TablePreview
            "chart_description",
            "accessibility",
            "performance",
        ]

        # Versioning fields
        _ = [
            "schema_version",
            "api_version",
        ]

        # This is a structural test - actual integration tests would verify
        # the tool returns data matching this structure

    def test_table_preview_converts_saved_adhoc_filters_to_query_filters(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Saved chart adhoc filters should constrain table previews."""
        query_context_factory_module = importlib.import_module(
            "superset.common.query_context_factory"
        )
        get_data_command_module = importlib.import_module(
            "superset.commands.chart.data.get_data_command"
        )

        captured_query_contexts: list[dict[str, Any]] = []

        class QueryContextFactory:
            def create(self, **kwargs: Any) -> object:
                captured_query_contexts.append(kwargs)
                return SimpleNamespace(form_data=kwargs.get("form_data"), queries=[])

        class ChartDataCommand:
            def __init__(self, query_context: object) -> None:
                self.query_context = query_context

            def validate(self) -> None:
                pass

            def run(self) -> dict[str, Any]:
                return chart_data_command_result(
                    [{"gender": "boy", "count": 1}],
                    columns=["gender", "count"],
                    coltypes=[GenericDataType.STRING, GenericDataType.NUMERIC],
                )

        monkeypatch.setattr(
            query_context_factory_module,
            "QueryContextFactory",
            QueryContextFactory,
        )
        monkeypatch.setattr(
            get_data_command_module, "ChartDataCommand", ChartDataCommand
        )

        adhoc_filter = {
            "clause": "WHERE",
            "expressionType": "SIMPLE",
            "subject": "gender",
            "operator": "==",
            "comparator": "boy",
        }
        chart = SimpleNamespace(
            id=0,
            slice_name="Unsaved Chart Preview",
            viz_type="table",
            datasource_id=1,
            datasource_type="table",
            params=utils_json.dumps(
                {
                    "viz_type": "table",
                    "groupby": ["gender"],
                    "metrics": ["count"],
                    "adhoc_filters": [adhoc_filter],
                }
            ),
        )

        preview = TablePreviewStrategy(
            chart,
            GetChartPreviewRequest(identifier=1, format="table"),
        ).generate()

        assert isinstance(preview, TablePreview)
        query = captured_query_contexts[0]["queries"][0]
        assert query["filters"] == [{"col": "gender", "op": "==", "val": "boy"}]
        assert "adhoc_filters" not in query

    def test_table_preview_uses_singular_metric(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Preview query construction should handle charts without metrics[]."""
        query_context_factory_module = importlib.import_module(
            "superset.common.query_context_factory"
        )
        get_data_command_module = importlib.import_module(
            "superset.commands.chart.data.get_data_command"
        )

        captured_query_contexts: list[dict[str, Any]] = []

        class QueryContextFactory:
            def create(self, **kwargs: Any) -> object:
                captured_query_contexts.append(kwargs)
                return SimpleNamespace(form_data=kwargs.get("form_data"), queries=[])

        class ChartDataCommand:
            def __init__(self, query_context: object) -> None:
                self.query_context = query_context

            def validate(self) -> None:
                pass

            def run(self) -> dict[str, Any]:
                return {
                    "queries": [
                        {
                            "data": [{"count": 10}],
                            "colnames": ["count"],
                            "coltypes": [0],
                            "rowcount": 1,
                        }
                    ]
                }

        monkeypatch.setattr(
            query_context_factory_module,
            "QueryContextFactory",
            QueryContextFactory,
        )
        monkeypatch.setattr(
            get_data_command_module, "ChartDataCommand", ChartDataCommand
        )

        metric = {"label": "count", "expressionType": "SIMPLE"}
        chart = SimpleNamespace(
            id=0,
            slice_name="Big Number Preview",
            viz_type="big_number",
            datasource_id=1,
            datasource_type="table",
            params=utils_json.dumps(
                {
                    "viz_type": "big_number",
                    "metric": metric,
                }
            ),
        )

        preview = TablePreviewStrategy(
            chart,
            GetChartPreviewRequest(identifier=1, format="table"),
        ).generate()

        assert isinstance(preview, TablePreview)
        query = captured_query_contexts[0]["queries"][0]
        assert query["columns"] == []
        assert query["metrics"] == [metric]

    def test_ascii_preview_uses_shared_query_builder(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """ASCII preview should use chart-type-aware query construction."""
        query_context_factory_module = importlib.import_module(
            "superset.common.query_context_factory"
        )
        get_data_command_module = importlib.import_module(
            "superset.commands.chart.data.get_data_command"
        )

        captured_query_contexts: list[dict[str, Any]] = []

        class QueryContextFactory:
            def create(self, **kwargs: Any) -> object:
                captured_query_contexts.append(kwargs)
                return SimpleNamespace(form_data=kwargs.get("form_data"), queries=[])

        class ChartDataCommand:
            def __init__(self, query_context: object) -> None:
                self.query_context = query_context

            def validate(self) -> None:
                pass

            def run(self) -> dict[str, Any]:
                return {
                    "queries": [
                        {
                            "data": [{"count": 10}],
                            "colnames": ["count"],
                            "coltypes": [0],
                            "rowcount": 1,
                        }
                    ]
                }

        monkeypatch.setattr(
            query_context_factory_module,
            "QueryContextFactory",
            QueryContextFactory,
        )
        monkeypatch.setattr(
            get_data_command_module, "ChartDataCommand", ChartDataCommand
        )

        metric = {"label": "count", "expressionType": "SIMPLE"}
        chart = SimpleNamespace(
            id=0,
            slice_name="Big Number Preview",
            viz_type="big_number",
            datasource_id=1,
            datasource_type="table",
            params=utils_json.dumps(
                {
                    "viz_type": "big_number",
                    "metric": metric,
                }
            ),
        )

        preview = ASCIIPreviewStrategy(
            chart,
            GetChartPreviewRequest(identifier=1, format="ascii"),
        ).generate()

        assert isinstance(preview, ASCIIPreview)
        query = captured_query_contexts[0]["queries"][0]
        assert query["columns"] == []
        assert query["metrics"] == [metric]
        assert query["row_limit"] == 50

    def test_ascii_preview_ignores_populated_query_after_empty_first_query(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Preview validation must match the first query result it renders."""
        query_context_factory_module = importlib.import_module(
            "superset.common.query_context_factory"
        )
        get_data_command_module = importlib.import_module(
            "superset.commands.chart.data.get_data_command"
        )

        class QueryContextFactory:
            def create(self, **kwargs: Any) -> object:
                queries = [
                    SimpleNamespace(metrics=q.get("metrics"), columns=q.get("columns"))
                    for q in kwargs["queries"]
                ]
                queries.append(SimpleNamespace(metrics=["secondary"], columns=[]))
                return SimpleNamespace(queries=queries)

        command_calls: list[str] = []

        class ChartDataCommand:
            def __init__(self, query_context: object) -> None:
                self.query_context = query_context

            def validate(self) -> None:
                command_calls.append("validate")

            def run(self) -> dict[str, Any]:
                command_calls.append("run")
                raise AssertionError("ChartDataCommand.run() should not be called")

        monkeypatch.setattr(
            query_context_factory_module,
            "QueryContextFactory",
            QueryContextFactory,
        )
        monkeypatch.setattr(
            get_data_command_module, "ChartDataCommand", ChartDataCommand
        )

        chart = SimpleNamespace(
            id=96,
            slice_name="Big Number Preview",
            viz_type="big_number",
            datasource_id=1,
            datasource_type="table",
            params=utils_json.dumps({"viz_type": "big_number"}),
        )

        preview = ASCIIPreviewStrategy(
            chart,
            GetChartPreviewRequest(identifier=96, format="ascii"),
        ).generate()

        assert isinstance(preview, ChartError)
        assert preview.error_type == "NoQueryFields"
        assert "no metrics or columns" in preview.error
        assert command_calls == []

    def test_ascii_preview_handles_none_data_gracefully(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A query result with an explicit ``"data": None`` (as opposed to a
        missing key) must not crash ASCII rendering."""
        query_context_factory_module = importlib.import_module(
            "superset.common.query_context_factory"
        )
        get_data_command_module = importlib.import_module(
            "superset.commands.chart.data.get_data_command"
        )

        class QueryContextFactory:
            def create(self, **kwargs: Any) -> object:
                return SimpleNamespace(form_data=kwargs.get("form_data"), queries=[])

        class ChartDataCommand:
            def __init__(self, query_context: object) -> None:
                self.query_context = query_context

            def validate(self) -> None:
                pass

            def run(self) -> dict[str, Any]:
                return {
                    "queries": [
                        {
                            "data": None,
                            "colnames": [],
                            "coltypes": [],
                            "rowcount": 0,
                        }
                    ]
                }

        monkeypatch.setattr(
            query_context_factory_module,
            "QueryContextFactory",
            QueryContextFactory,
        )
        monkeypatch.setattr(
            get_data_command_module, "ChartDataCommand", ChartDataCommand
        )

        chart = SimpleNamespace(
            id=103,
            slice_name="Line Chart Preview",
            viz_type="echarts_timeseries_line",
            datasource_id=1,
            datasource_type="table",
            params=utils_json.dumps(
                {
                    "viz_type": "echarts_timeseries_line",
                    "metrics": ["count"],
                    "x_axis": "date",
                }
            ),
        )

        preview = ASCIIPreviewStrategy(
            chart,
            GetChartPreviewRequest(identifier=103, format="ascii"),
        ).generate()

        assert isinstance(preview, ASCIIPreview)
        assert "No data" in preview.ascii_content

    @pytest.mark.asyncio
    async def test_form_data_key_overrides_saved_params_for_table_preview(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """form_data_key should drive table preview query construction."""
        from contextlib import nullcontext

        get_chart_preview_module = importlib.import_module(
            "superset.mcp_service.chart.tool.get_chart_preview"
        )
        query_context_factory_module = importlib.import_module(
            "superset.common.query_context_factory"
        )
        get_data_command_module = importlib.import_module(
            "superset.commands.chart.data.get_data_command"
        )
        get_form_data_module = importlib.import_module(
            "superset.commands.explore.form_data.get"
        )

        class AsyncContext:
            async def debug(self, *args: Any, **kwargs: Any) -> None:
                pass

            async def error(self, *args: Any, **kwargs: Any) -> None:
                pass

            async def info(self, *args: Any, **kwargs: Any) -> None:
                pass

            async def report_progress(self, *args: Any, **kwargs: Any) -> None:
                pass

            async def warning(self, *args: Any, **kwargs: Any) -> None:
                pass

        captured_query_contexts: list[dict[str, Any]] = []

        class QueryContextFactory:
            def create(self, **kwargs: Any) -> object:
                captured_query_contexts.append(kwargs)
                return SimpleNamespace(form_data=kwargs.get("form_data"), queries=[])

        class ChartDataCommand:
            def __init__(self, query_context: object) -> None:
                self.query_context = query_context

            def validate(self) -> None:
                pass

            def run(self) -> dict[str, Any]:
                return {
                    "queries": [
                        {
                            "data": [{"gender": "boy", "count": 1}],
                            "colnames": ["gender", "count"],
                            "coltypes": [0, 0],
                            "rowcount": 1,
                        }
                    ]
                }

        saved_filter = {
            "clause": "WHERE",
            "expressionType": "SIMPLE",
            "subject": "gender",
            "operator": "==",
            "comparator": "girl",
        }
        cached_filter = {
            "clause": "WHERE",
            "expressionType": "SIMPLE",
            "subject": "gender",
            "operator": "==",
            "comparator": "boy",
        }
        chart = SimpleNamespace(
            id=42,
            slice_name="Saved Chart Preview",
            viz_type="table",
            datasource_id=1,
            datasource_type="table",
            params=utils_json.dumps(
                {
                    "viz_type": "table",
                    "groupby": ["gender"],
                    "metrics": ["count"],
                    "adhoc_filters": [saved_filter],
                }
            ),
        )

        monkeypatch.setattr(
            get_chart_preview_module,
            "find_chart_by_identifier",
            lambda identifier: chart,
        )
        monkeypatch.setattr(
            get_chart_preview_module,
            "validate_chart_dataset",
            lambda *args, **kwargs: SimpleNamespace(
                is_valid=True,
                warnings=[],
                error=None,
            ),
        )
        monkeypatch.setattr(
            get_chart_preview_module.db.session,
            "refresh",
            lambda chart: None,
        )
        monkeypatch.setattr(
            get_chart_preview_module.event_logger,
            "log_context",
            lambda **kwargs: nullcontext(),
        )
        monkeypatch.setattr(
            query_context_factory_module,
            "QueryContextFactory",
            QueryContextFactory,
        )
        monkeypatch.setattr(
            get_data_command_module,
            "ChartDataCommand",
            ChartDataCommand,
        )
        monkeypatch.setattr(
            get_form_data_module.GetFormDataCommand,
            "__init__",
            lambda self, cmd_params: None,
        )
        monkeypatch.setattr(
            get_form_data_module.GetFormDataCommand,
            "run",
            lambda self: utils_json.dumps(
                {
                    "viz_type": "table",
                    "groupby": ["gender"],
                    "metrics": ["count"],
                    "adhoc_filters": [cached_filter],
                }
            ),
        )

        result = await get_chart_preview_module._get_chart_preview_internal(
            GetChartPreviewRequest(
                identifier=42,
                form_data_key="cached-key",
                format="table",
            ),
            AsyncContext(),
        )

        assert isinstance(result, ChartPreview)
        query = captured_query_contexts[0]["queries"][0]
        assert query["filters"] == [{"col": "gender", "op": "==", "val": "boy"}]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("preview_format", ["table", "ascii", "vega_lite"])
    async def test_extra_form_data_filters_reach_preview_query(
        self,
        monkeypatch: pytest.MonkeyPatch,
        preview_format: str,
    ) -> None:
        """extra_form_data (e.g. a dashboard's active native filters) must merge
        into the preview query so the preview reflects the filtered view, for
        every render format (each strategy builds its own query context)."""
        from contextlib import nullcontext

        get_chart_preview_module = importlib.import_module(
            "superset.mcp_service.chart.tool.get_chart_preview"
        )
        query_context_factory_module = importlib.import_module(
            "superset.common.query_context_factory"
        )
        get_data_command_module = importlib.import_module(
            "superset.commands.chart.data.get_data_command"
        )

        class AsyncContext:
            async def debug(self, *args: Any, **kwargs: Any) -> None:
                pass

            async def error(self, *args: Any, **kwargs: Any) -> None:
                pass

            async def info(self, *args: Any, **kwargs: Any) -> None:
                pass

            async def report_progress(self, *args: Any, **kwargs: Any) -> None:
                pass

            async def warning(self, *args: Any, **kwargs: Any) -> None:
                pass

        captured_query_contexts: list[dict[str, Any]] = []

        class QueryContextFactory:
            def create(self, **kwargs: Any) -> object:
                captured_query_contexts.append(kwargs)
                return object()

        class ChartDataCommand:
            def __init__(self, query_context: object) -> None:
                self.query_context = query_context

            def validate(self) -> None:
                pass

            def run(self) -> dict[str, Any]:
                return {
                    "queries": [
                        {
                            "data": [{"gender": "girl", "count": 1}],
                            "colnames": ["gender", "count"],
                            "rowcount": 1,
                        }
                    ]
                }

        chart = SimpleNamespace(
            id=42,
            slice_name="Saved Chart Preview",
            viz_type="table",
            datasource_id=1,
            datasource_type="table",
            params=utils_json.dumps(
                {
                    "viz_type": "table",
                    "groupby": ["gender"],
                    "metrics": ["count"],
                    "adhoc_filters": [],
                }
            ),
        )

        monkeypatch.setattr(
            get_chart_preview_module,
            "find_chart_by_identifier",
            lambda identifier: chart,
        )
        monkeypatch.setattr(
            get_chart_preview_module,
            "validate_chart_dataset",
            lambda *args, **kwargs: SimpleNamespace(
                is_valid=True,
                warnings=[],
                error=None,
            ),
        )
        monkeypatch.setattr(
            get_chart_preview_module.db.session,
            "refresh",
            lambda chart: None,
        )
        monkeypatch.setattr(
            get_chart_preview_module.event_logger,
            "log_context",
            lambda **kwargs: nullcontext(),
        )
        monkeypatch.setattr(
            query_context_factory_module,
            "QueryContextFactory",
            QueryContextFactory,
        )
        monkeypatch.setattr(
            get_data_command_module,
            "ChartDataCommand",
            ChartDataCommand,
        )

        await get_chart_preview_module._get_chart_preview_internal(
            GetChartPreviewRequest(
                identifier=42,
                format=preview_format,
                extra_form_data={
                    "filters": [{"col": "gender", "op": "==", "val": "girl"}]
                },
            ),
            AsyncContext(),
        )

        # Each strategy builds its own query context; assert the forwarded filter
        # reached the query regardless of render format (the capture happens before
        # any format-specific rendering).
        query = captured_query_contexts[0]["queries"][0]
        assert {
            "col": "gender",
            "op": "==",
            "val": "girl",
            "isExtra": True,
        } in query["filters"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("preview_format", ["table", "ascii", "vega_lite"])
    @pytest.mark.parametrize("strict", [False, True])
    async def test_preview_reports_engine_filter_status(
        self,
        monkeypatch: pytest.MonkeyPatch,
        preview_format: str,
        strict: bool,
    ) -> None:
        """A filter a virtual dataset template consumed is unresolved, and
        strict_filters refuses the preview, in every render format."""
        from contextlib import nullcontext

        get_chart_preview_module = importlib.import_module(
            "superset.mcp_service.chart.tool.get_chart_preview"
        )
        query_context_factory_module = importlib.import_module(
            "superset.common.query_context_factory"
        )
        get_data_command_module = importlib.import_module(
            "superset.commands.chart.data.get_data_command"
        )

        class AsyncContext:
            async def debug(self, *args: Any, **kwargs: Any) -> None:
                pass

            async def error(self, *args: Any, **kwargs: Any) -> None:
                pass

            async def info(self, *args: Any, **kwargs: Any) -> None:
                pass

            async def report_progress(self, *args: Any, **kwargs: Any) -> None:
                pass

            async def warning(self, *args: Any, **kwargs: Any) -> None:
                pass

        captured_query_contexts: list[dict[str, Any]] = []

        class QueryContextFactory:
            def create(self, **kwargs: Any) -> object:
                captured_query_contexts.append(kwargs)
                return object()

        class ChartDataCommand:
            def __init__(self, query_context: object) -> None:
                self.query_context = query_context

            def validate(self) -> None:
                pass

            def run(self) -> dict[str, Any]:
                result = chart_data_command_result(
                    [{"gender": "girl", "count": 1}],
                    columns=["gender", "count"],
                    coltypes=[GenericDataType.STRING, GenericDataType.NUMERIC],
                )
                result["queries"][0]["applied_template_filters"] = ["gender"]
                return result

        chart = SimpleNamespace(
            id=42,
            slice_name="Saved Chart Preview",
            viz_type="table",
            datasource_id=1,
            datasource_type="table",
            params=utils_json.dumps(
                {
                    "viz_type": "table",
                    "groupby": ["gender"],
                    "metrics": ["count"],
                    "adhoc_filters": [],
                }
            ),
        )

        monkeypatch.setattr(
            get_chart_preview_module,
            "find_chart_by_identifier",
            lambda identifier: chart,
        )
        monkeypatch.setattr(
            get_chart_preview_module,
            "validate_chart_dataset",
            lambda *args, **kwargs: SimpleNamespace(
                is_valid=True,
                warnings=[],
                error=None,
            ),
        )
        monkeypatch.setattr(
            get_chart_preview_module.db.session,
            "refresh",
            lambda chart: None,
        )
        monkeypatch.setattr(
            get_chart_preview_module.event_logger,
            "log_context",
            lambda **kwargs: nullcontext(),
        )
        monkeypatch.setattr(
            query_context_factory_module,
            "QueryContextFactory",
            QueryContextFactory,
        )
        monkeypatch.setattr(
            get_data_command_module,
            "ChartDataCommand",
            ChartDataCommand,
        )

        result = await get_chart_preview_module._get_chart_preview_internal(
            GetChartPreviewRequest(
                identifier=42,
                format=preview_format,
                extra_form_data={
                    "filters": [{"col": "gender", "op": "==", "val": "girl"}]
                },
                strict_filters=strict,
            ),
            AsyncContext(),
        )

        _assert_template_filter_status(result, strict)

    @pytest.mark.parametrize("strict", [False, True])
    def test_url_preview_reports_filters_unresolved(
        self, monkeypatch: pytest.MonkeyPatch, strict: bool
    ) -> None:
        """A url preview runs no query, so its extra filters are unresolved
        and strict_filters refuses it, as in the formats that query."""
        get_chart_preview_module = importlib.import_module(
            "superset.mcp_service.chart.tool.get_chart_preview"
        )
        monkeypatch.setattr(
            get_chart_preview_module,
            "get_superset_base_url",
            lambda: "https://bi.example.test",
        )
        chart = SimpleNamespace(id=42, datasource_id=1, datasource_type="table")
        generator = get_chart_preview_module.PreviewFormatGenerator(
            chart,
            GetChartPreviewRequest(
                identifier=42,
                format="url",
                extra_form_data={
                    "filters": [{"col": "gender", "op": "==", "val": "girl"}],
                    "time_range": "No filter",
                },
                strict_filters=strict,
            ),
        )

        content = generator.generate()

        assert [
            (status.col, status.status, status.reason)
            for status in generator.filter_status
        ] == [
            (
                "gender",
                "unresolved",
                "a url preview runs no query and its link does not carry "
                "extra_form_data",
            ),
            (
                "__time_range",
                "unresolved",
                "a url preview runs no query and its link does not carry "
                "extra_form_data",
            ),
        ]
        if strict:
            assert isinstance(content, ChartError)
            assert content.error_type == "FilterNotApplied"
            assert "gender" in content.error
        else:
            assert isinstance(content, URLPreview)
            assert content.preview_url.endswith("/explore/?slice_id=42")

    @pytest.mark.parametrize("strict", [False, True])
    def test_url_preview_reset_only_is_unresolved(
        self, monkeypatch: pytest.MonkeyPatch, strict: bool
    ) -> None:
        """A slice-only link cannot remove the saved chart's restrictive range."""
        module = importlib.import_module(
            "superset.mcp_service.chart.tool.get_chart_preview"
        )
        monkeypatch.setattr(
            module, "get_superset_base_url", lambda: "https://bi.example.test"
        )
        chart = SimpleNamespace(
            id=42,
            datasource_id=1,
            datasource_type="table",
            params='{"time_range": "Last week"}',
        )
        generator = module.PreviewFormatGenerator(
            chart,
            GetChartPreviewRequest(
                identifier=42,
                format="url",
                extra_form_data={"time_range": "No filter"},
                strict_filters=strict,
            ),
        )

        content = generator.generate()

        assert len(generator.filter_status) == 1
        status = generator.filter_status[0]
        assert status.col == "__time_range"
        assert status.status == "unresolved"
        assert status.reason == module.URL_PREVIEW_FILTER_REASON
        if strict:
            assert isinstance(content, ChartError)
            assert content.error_type == "FilterNotApplied"
        else:
            assert isinstance(content, URLPreview)
            assert content.preview_url.endswith("/explore/?slice_id=42")

    @pytest.mark.asyncio
    async def test_preview_dimensions(self):
        """Test preview dimensions in response."""
        # Standard dimensions that may appear in preview responses
        standard_sizes = [
            (800, 600),  # Default
            (1200, 800),  # Large
            (400, 300),  # Small
            (1920, 1080),  # Full HD
        ]

        for width, height in standard_sizes:
            # URL preview with dimensions
            url_preview = URLPreview(
                preview_url="http://example.com/explore/?slice_id=123",
                width=width,
                height=height,
            )
            assert url_preview.width == width
            assert url_preview.height == height

    @pytest.mark.asyncio
    async def test_error_response_structures(self):
        """Test error response structures."""
        # Error responses typically follow this structure
        error_response = {
            "error_type": "not_found",
            "message": "Chart not found",
            "details": "No chart found with ID 999",
            "chart_id": 999,
        }
        assert error_response["error_type"] == "not_found"
        assert error_response["chart_id"] == 999

        # Preview generation error structure
        preview_error = {
            "error_type": "preview_error",
            "message": "Failed to generate preview",
            "details": "Screenshot service unavailable",
        }
        assert preview_error["error_type"] == "preview_error"

    @pytest.mark.asyncio
    async def test_accessibility_metadata(self):
        """Test accessibility metadata structure."""
        from superset.mcp_service.chart.schemas import AccessibilityMetadata

        metadata = AccessibilityMetadata(
            color_blind_safe=True,
            alt_text="Bar chart showing sales by region",
            high_contrast_available=False,
        )
        assert metadata.color_blind_safe is True
        assert "sales by region" in metadata.alt_text
        assert metadata.high_contrast_available is False

    @pytest.mark.asyncio
    async def test_performance_metadata(self):
        """Test performance metadata structure."""
        from superset.mcp_service.chart.schemas import PerformanceMetadata

        metadata = PerformanceMetadata(
            query_duration_ms=150,
            cache_status="hit",
            optimization_suggestions=["Consider adding an index on date column"],
        )
        assert metadata.query_duration_ms == 150
        assert metadata.cache_status == "hit"
        assert len(metadata.optimization_suggestions) == 1


class TestChartPreviewValuePreservation:
    """Tests for chart preview read-path value preservation."""

    def test_chart_preview_preserves_ascii_and_alt_text(self) -> None:
        """ASCII preview values and operational URLs remain exact."""
        preview = ChartPreview(
            chart_id=3,
            chart_name="Regional Trend",
            chart_type="line",
            explore_url="http://localhost:8088/explore/?slice_id=3",
            content=ASCIIPreview(ascii_content="North > South", width=20, height=5),
            chart_description="Preview of line: Regional Trend",
            accessibility=AccessibilityMetadata(
                color_blind_safe=True,
                alt_text="Preview of Regional Trend",
                high_contrast_available=False,
            ),
            performance=PerformanceMetadata(query_duration_ms=8, cache_status="miss"),
        )

        result = preview

        assert result.chart_name == ("Regional Trend")
        assert result.explore_url == "http://localhost:8088/explore/?slice_id=3"
        assert result.chart_description == ("Preview of line: Regional Trend")
        assert result.content.ascii_content == ("North > South")
        assert result.accessibility.alt_text == ("Preview of Regional Trend")

    def test_chart_preview_preserves_vega_lite_data_values(self):
        """Vega-Lite descriptions and row string values remain exact."""
        preview = ChartPreview(
            chart_id=4,
            chart_name="Category Share",
            chart_type="pie",
            explore_url="http://localhost:8088/explore/?slice_id=4",
            content=VegaLitePreview(
                specification={
                    "$schema": "https://vega.github.io/schema/vega-lite/v5.json",
                    "description": "Pie chart for category share",
                    "data": {
                        "values": [
                            {
                                "category": "Retail",
                                "url": "https://example.com/retail",
                                "value": 10,
                            },
                            {"category": "Enterprise", "value": 20},
                        ]
                    },
                }
            ),
            chart_description="Preview of pie: Category Share",
            accessibility=AccessibilityMetadata(
                color_blind_safe=True,
                alt_text="Preview of Category Share",
                high_contrast_available=False,
            ),
            performance=PerformanceMetadata(query_duration_ms=11, cache_status="miss"),
            format="vega_lite",
        )

        result = preview
        specification = result.content.specification

        assert specification["$schema"] == (
            "https://vega.github.io/schema/vega-lite/v5.json"
        )
        assert specification["description"] == ("Pie chart for category share")
        assert specification["data"]["values"][0]["category"] == ("Retail")
        assert specification["data"]["values"][0]["url"] == (
            "https://example.com/retail"
        )
        assert specification["data"]["values"][0]["value"] == 10

    def test_chart_preview_leaves_non_mapping_vega_lite_data_unchanged(
        self,
    ) -> None:
        """Non-mapping Vega-Lite data should not be treated as inline values."""
        preview = ChartPreview(
            chart_id=4,
            chart_name="Category Share",
            chart_type="pie",
            explore_url="http://localhost:8088/explore/?slice_id=4",
            content=VegaLitePreview(
                specification={
                    "description": "Pie chart for category share",
                    "data": "named_dataset",
                }
            ),
            chart_description="Preview of pie: Category Share",
            accessibility=AccessibilityMetadata(
                color_blind_safe=True,
                alt_text="Preview of Category Share",
                high_contrast_available=False,
            ),
            performance=PerformanceMetadata(query_duration_ms=11, cache_status="miss"),
            format="vega_lite",
        )

        result = preview
        specification = result.content.specification

        assert specification["description"] == ("Pie chart for category share")
        assert specification["data"] == "named_dataset"

    def test_chart_preview_preserves_table_content(self):
        preview = ChartPreview(
            chart_id=5,
            chart_name="Top Customers",
            chart_type="table",
            explore_url="/explore/?slice_id=5",
            content=TablePreview(
                table_data="Customer | Revenue\nAcme | 100",
                row_count=1,
                supports_sorting=True,
            ),
            chart_description="Preview of table: Top Customers",
            accessibility=AccessibilityMetadata(
                color_blind_safe=True,
                alt_text="Top customer revenue table",
                high_contrast_available=False,
            ),
            performance=PerformanceMetadata(query_duration_ms=9, cache_status="miss"),
        )

        result = preview

        assert result.content.table_data == ("Customer | Revenue\nAcme | 100")
        assert result.content.row_count == 1
        assert result.content.supports_sorting is True

    def test_chart_preview_preserves_interactive_html_and_urls(self):
        preview = ChartPreview(
            chart_id=6,
            chart_name="Interactive Trend",
            chart_type="line",
            explore_url="/explore/?slice_id=6",
            content=InteractivePreview(
                html_content="<div>Revenue by region</div>",
                preview_url="/superset/explore/?slice_id=6&standalone=1",
                width=800,
                height=600,
            ),
            chart_description="Interactive preview",
            accessibility=AccessibilityMetadata(
                color_blind_safe=True,
                alt_text="Interactive revenue trend",
                high_contrast_available=False,
            ),
            performance=PerformanceMetadata(query_duration_ms=13, cache_status="hit"),
            format="interactive",
            width=800,
            height=600,
        )

        result = preview

        assert result.content.html_content == ("<div>Revenue by region</div>")
        assert (
            result.content.preview_url == "/superset/explore/?slice_id=6&standalone=1"
        )
        assert result.explore_url == "/explore/?slice_id=6"

    @pytest.mark.asyncio
    async def test_chart_types_support(self):
        """Test that various chart types are supported."""
        chart_types = [
            "echarts_timeseries_line",
            "echarts_timeseries_bar",
            "echarts_area",
            "echarts_timeseries_scatter",
            "table",
            "pie",
            "big_number",
            "big_number_total",
            "pivot_table_v2",
            "dist_bar",
            "box_plot",
        ]

        # All chart types should be previewable
        for _chart_type in chart_types:
            # This would be tested in integration tests
            pass

    @pytest.mark.asyncio
    async def test_ascii_art_variations(self):
        """Test ASCII art generation for different chart types."""
        # Line chart ASCII
        _ = """
Sales Trend
│
│     ╱╲
│    ╱  ╲
│   ╱    ╲
│  ╱      ╲
│ ╱        ╲
└────────────
  Jan  Feb  Mar
"""

        # Bar chart ASCII
        _ = """
Sales by Region
│
│ ████ North
│ ███  South
│ ██   East
│ █    West
└────────────
"""

        # Pie chart ASCII
        _ = """
Market Share
  ╭─────╮
 ╱       ╲
│  45%    │
│ North   │
╰─────────╯
"""

        # These demonstrate the expected ASCII formats for different chart types


def test_build_query_columns_standard_groupby():
    form_data = {"x_axis": "date", "groupby": ["region"]}
    assert _build_query_columns(form_data) == ["date", "region"]


def test_build_query_columns_pivot_table():
    """Pivot tables use groupbyColumns/groupbyRows instead of groupby."""
    form_data = {
        "groupbyRows": ["product"],
        "groupbyColumns": ["region"],
        "metrics": [{"label": "SUM(sales)"}],
    }
    columns = _build_query_columns(form_data)
    assert "product" in columns
    assert "region" in columns


def test_build_query_columns_mixed_timeseries_groupby_b():
    """Mixed timeseries stores secondary groupby under groupby_b."""
    form_data = {
        "x_axis": "date",
        "groupby": ["series_a"],
        "groupby_b": ["series_b"],
    }
    columns = _build_query_columns(form_data)
    assert "date" in columns
    assert "series_a" in columns
    assert "series_b" in columns


def test_build_query_columns_no_duplicates():
    form_data = {
        "x_axis": "date",
        "groupby": ["date", "region"],
    }
    columns = _build_query_columns(form_data)
    assert columns.count("date") == 1


def test_build_query_metrics_plural():
    form_data = {"metrics": [{"label": "SUM(sales)"}, {"label": "COUNT(*)"}]}
    assert _build_query_metrics(form_data) == [
        {"label": "SUM(sales)"},
        {"label": "COUNT(*)"},
    ]


def test_build_query_metrics_singular_for_pie():
    """Pie charts use metric (singular) instead of metrics."""
    form_data = {"metric": "SUM(amount)"}
    assert _build_query_metrics(form_data) == ["SUM(amount)"]


def test_build_query_metrics_mixed_timeseries():
    """Mixed timeseries stores secondary metrics under metrics_b."""
    form_data = {
        "metrics": [{"label": "SUM(revenue)"}],
        "metrics_b": [{"label": "AVG(cost)"}],
    }
    result = _build_query_metrics(form_data)
    assert {"label": "SUM(revenue)"} in result
    assert {"label": "AVG(cost)"} in result


def test_build_query_metrics_empty():
    assert _build_query_metrics({}) == []


def test_first_query_has_fields_true_with_metrics():
    query_context = SimpleNamespace(
        queries=[SimpleNamespace(metrics=["count"], columns=[])]
    )
    assert _first_query_has_fields(query_context) is True


def test_first_query_has_fields_true_with_columns():
    query_context = SimpleNamespace(
        queries=[SimpleNamespace(metrics=[], columns=["region"])]
    )
    assert _first_query_has_fields(query_context) is True


def test_first_query_has_fields_false_when_both_empty():
    query_context = SimpleNamespace(queries=[SimpleNamespace(metrics=[], columns=[])])
    assert _first_query_has_fields(query_context) is False


def test_first_query_has_fields_ignores_later_populated_query():
    # Preview strategies render only the first query result, so a populated
    # secondary mixed-timeseries query must not make an empty preview valid.
    query_context = SimpleNamespace(
        queries=[
            SimpleNamespace(metrics=[], columns=[]),
            SimpleNamespace(metrics=["count"], columns=[]),
        ]
    )
    assert _first_query_has_fields(query_context) is False


def test_first_query_has_fields_defers_when_queries_attr_missing():
    # Test doubles / unexpected objects without a `.queries` attribute
    # should not be treated as "no fields" — defer to normal execution.
    assert _first_query_has_fields(object()) is True


def test_no_query_fields_error_mentions_chart_and_viz_type():
    chart = SimpleNamespace(id=96, slice_name="Total Sales", viz_type="big_number")
    error = _no_query_fields_error(chart)
    assert error.error_type == "NoQueryFields"
    assert "Total Sales" in error.error
    assert "big_number" in error.error


def test_build_query_columns_pivot_overlapping_rows_and_columns():
    """Overlapping values in groupbyRows and groupbyColumns are deduplicated."""
    form_data = {
        "groupbyRows": ["country", "region"],
        "groupbyColumns": ["region", "city"],
    }
    columns = _build_query_columns(form_data)
    assert columns.count("region") == 1
    assert "country" in columns
    assert "city" in columns


def test_build_chart_description_standard():
    chart = MagicMock(viz_type="line", slice_name="Sales Trend", id=1)
    desc = _build_chart_description(chart)
    assert desc == "Preview of line: Sales Trend"


def test_build_chart_description_handlebars():
    chart = MagicMock(viz_type="handlebars", slice_name="My Template", id=2)
    desc = _build_chart_description(chart)
    assert "Handlebars" in desc
    assert "raw underlying data" in desc
    assert "template rendering" in desc


class TestDetachedInstanceError:
    """Tests that DetachedInstanceError is handled gracefully.

    When the SQLAlchemy session commits mid-request, ORM objects expire and
    become detached.  Accessing lazy attributes on a detached Slice raises
    DetachedInstanceError.  The tool must:
    1. Call db.session.refresh() immediately after loading the chart so all
       column values are loaded upfront before any downstream operation.
    2. Catch SQLAlchemyError (the base class) and return a ChartError
       instead of propagating the exception.
    """

    @pytest.mark.asyncio
    async def test_session_refresh_called_after_chart_load(self):
        """db.session.refresh() is invoked right after find_chart_by_identifier."""
        import importlib
        from contextlib import nullcontext
        from unittest.mock import MagicMock, patch

        from superset.mcp_service.chart.schemas import URLPreview
        from superset.utils import json

        get_chart_preview_module = importlib.import_module(
            "superset.mcp_service.chart.tool.get_chart_preview"
        )

        mock_chart = MagicMock()
        mock_chart.id = 42
        mock_chart.slice_name = "Sales Chart"
        mock_chart.viz_type = "table"
        mock_chart.datasource_id = 1
        mock_chart.datasource_type = "table"
        mock_chart.params = "{}"

        refresh_calls: list[object] = []

        def _fake_refresh(obj: object) -> None:
            refresh_calls.append(obj)

        url_preview = URLPreview(
            preview_url="http://localhost/explore/?slice_id=42",
            width=800,
            height=600,
        )

        with (
            patch.object(
                get_chart_preview_module,
                "find_chart_by_identifier",
                return_value=mock_chart,
            ),
            patch.object(
                get_chart_preview_module.db,
                "session",
                **{"refresh.side_effect": _fake_refresh},
            ),
            patch.object(
                get_chart_preview_module,
                "validate_chart_dataset",
                return_value=MagicMock(is_valid=True, warnings=[]),
            ),
            patch.object(
                get_chart_preview_module.event_logger,
                "log_context",
                return_value=nullcontext(),
            ),
            # Return a real URLPreview so Pydantic model validation succeeds
            patch.object(
                get_chart_preview_module.PreviewFormatGenerator,
                "generate",
                return_value=url_preview,
            ),
            patch(
                "superset.mcp_service.utils.url_utils.get_superset_base_url",
                return_value="http://localhost",
            ),
        ):
            from fastmcp import Client

            from superset.mcp_service.app import mcp
            from superset.mcp_service.chart.schemas import GetChartPreviewRequest

            with patch("superset.mcp_service.auth.get_user_from_request") as mu:
                mu.return_value = MagicMock(id=1, username="admin")
                with patch(
                    "superset.mcp_service.auth.check_tool_permission", return_value=True
                ):
                    async with Client(mcp) as client:
                        response = await client.call_tool(
                            "get_chart_preview",
                            {
                                "request": GetChartPreviewRequest(
                                    identifier=42, format="url"
                                ).model_dump()
                            },
                        )

        data = json.loads(response.content[0].text)
        # The tool should succeed — not return a ChartError
        assert "error_type" not in data, (
            f"Expected ChartPreview but got ChartError: {data.get('error')}"
        )
        assert data.get("chart_id") == 42

        assert len(refresh_calls) == 1, (
            "db.session.refresh() should be called once after loading the chart"
        )
        assert refresh_calls[0] is mock_chart

    @pytest.mark.asyncio
    async def test_detached_instance_error_returns_chart_error(self):
        """DetachedInstanceError during preview generation returns ChartError."""
        import importlib
        from contextlib import nullcontext
        from unittest.mock import MagicMock, patch

        from sqlalchemy.orm.exc import DetachedInstanceError

        get_chart_preview_module = importlib.import_module(
            "superset.mcp_service.chart.tool.get_chart_preview"
        )

        mock_chart = MagicMock()
        mock_chart.id = 7
        mock_chart.slice_name = "Broken Chart"
        mock_chart.viz_type = "bar"
        mock_chart.datasource_id = 3
        mock_chart.datasource_type = "table"
        mock_chart.params = "{}"

        with (
            patch.object(
                get_chart_preview_module,
                "find_chart_by_identifier",
                return_value=mock_chart,
            ),
            patch.object(
                get_chart_preview_module.db,
                "session",
                **{"refresh.return_value": None},
            ),
            patch.object(
                get_chart_preview_module,
                "validate_chart_dataset",
                return_value=MagicMock(is_valid=True, warnings=[]),
            ),
            patch.object(
                get_chart_preview_module.event_logger,
                "log_context",
                return_value=nullcontext(),
            ),
            # Simulate the session expiring inside the strategy
            patch.object(
                get_chart_preview_module.PreviewFormatGenerator,
                "generate",
                side_effect=DetachedInstanceError(),
            ),
            patch(
                "superset.mcp_service.utils.url_utils.get_superset_base_url",
                return_value="http://localhost",
            ),
        ):
            from fastmcp import Client

            from superset.mcp_service.app import mcp
            from superset.mcp_service.chart.schemas import GetChartPreviewRequest
            from superset.utils import json

            with patch("superset.mcp_service.auth.get_user_from_request") as mu:
                mu.return_value = MagicMock(id=1, username="admin")
                with patch(
                    "superset.mcp_service.auth.check_tool_permission", return_value=True
                ):
                    async with Client(mcp) as client:
                        response = await client.call_tool(
                            "get_chart_preview",
                            {
                                "request": GetChartPreviewRequest(
                                    identifier=7, format="ascii"
                                ).model_dump()
                            },
                        )

        data = json.loads(response.content[0].text)
        assert data["error_type"] == "InternalError"
        assert "session" in data["error"].lower() or "retry" in data["error"].lower()


def _guest_strategy() -> PreviewFormatStrategy:
    chart = MagicMock()
    return PreviewFormatStrategy(chart, GetChartPreviewRequest(identifier=1))


def test_authorize_guest_query_attaches_dashboard_context() -> None:
    """For a guest, the preview query is pinned to the token's dashboard so
    raise_for_access can authorize it."""
    strategy = _guest_strategy()
    query_context = MagicMock()

    with (
        patch("superset.mcp_service.guest_scope.guest_dashboard_id", return_value=6),
        patch("superset.mcp_service.guest_scope.authorize_query") as mock_authorize,
    ):
        strategy._authorize_guest_query(query_context)

    mock_authorize.assert_called_once_with(query_context, 6, strategy.chart)


def test_authorize_guest_query_noop_for_non_guest() -> None:
    """A non-guest has no dashboard id, so nothing is attached."""
    strategy = _guest_strategy()

    with (
        patch("superset.mcp_service.guest_scope.guest_dashboard_id", return_value=None),
        patch("superset.mcp_service.guest_scope.authorize_query") as mock_authorize,
    ):
        strategy._authorize_guest_query(MagicMock())

    mock_authorize.assert_not_called()


@pytest.mark.parametrize("stored_viz_type", [None, "table", "gauge_chart"])
@pytest.mark.parametrize(
    "strategy", [ASCIIPreviewStrategy, TablePreviewStrategy, VegaLitePreviewStrategy]
)
def test_saved_gauge_dispatch_and_validation_agree(
    stored_viz_type: str | None, strategy: type[PreviewFormatStrategy]
) -> None:
    """Saved chart identity drives query construction and numeric validation."""
    chart = _gauge_chart()
    form_data = utils_json.loads(chart.params)
    form_data["viz_type"] = stored_viz_type
    chart.params = utils_json.dumps(form_data)
    with (
        patch(
            "superset.mcp_service.chart.tool.get_chart_preview.build_query_context_from_form_data"
        ) as build,
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand"
        ) as command,
    ):
        build.return_value = SimpleNamespace(
            queries=[SimpleNamespace(metrics=["saved_sla"])]
        )
        command.return_value.run.return_value = {
            "queries": [{"data": [{"team": "Blue", "saved_sla": "bad"}]}]
        }
        result = strategy(chart, GetChartPreviewRequest(identifier=104)).generate()
    assert isinstance(result, ChartError)
    assert result.error_type == "NonNumericGaugeMetric"
    assert build.call_args.args[0]["viz_type"] == "gauge_chart"


@pytest.mark.parametrize(
    "strategy", [ASCIIPreviewStrategy, TablePreviewStrategy, VegaLitePreviewStrategy]
)
def test_saved_gauge_preview_skips_empty_aggregate_groups(
    strategy: type[PreviewFormatStrategy],
) -> None:
    """Every saved preview format retains the finite dial from mixed query output."""
    chart = _gauge_chart()
    with (
        patch(
            "superset.mcp_service.chart.tool.get_chart_preview.build_query_context_from_form_data"
        ) as build,
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand"
        ) as command,
    ):
        build.return_value = SimpleNamespace(
            queries=[SimpleNamespace(metrics=["saved_sla"])]
        )
        command.return_value.run.return_value = {
            "queries": [
                {
                    "data": [
                        {"team": "Empty", "saved_sla": None},
                        {"team": "NaN", "saved_sla": float("nan")},
                        {"team": "Blue", "saved_sla": 42},
                    ]
                }
            ]
        }
        result = strategy(chart, GetChartPreviewRequest(identifier=104)).generate()
    assert not isinstance(result, ChartError)
    if isinstance(result, VegaLitePreview):
        assert [row["saved_sla"] for row in result.specification["data"]["values"]] == [
            42
        ]
    elif isinstance(result, TablePreview):
        assert result.row_count == 1
        assert "Blue" in result.table_data
        assert "Empty" not in result.table_data
    else:
        assert "Blue" in result.ascii_content
        assert "Empty" not in result.ascii_content


@pytest.mark.parametrize(
    ("viz_type", "form_data", "expects_empty_preview"),
    [
        (
            "bubble_v2",
            {"entity": "name", "x": "x_metric", "y": "y_metric", "size": "size"},
            True,
        ),
        ("gauge_chart", {"metric": "count"}, True),
        ("bar", {"x_axis": "region", "metrics": ["count"]}, False),
        (
            "gantt_chart",
            {"start_time": "start_time", "end_time": "end_time", "y_axis": "task"},
            True,
        ),
    ],
)
def test_saved_vega_preview_empty_result_honors_allows_empty_result(
    viz_type: str, form_data: dict[str, Any], expects_empty_preview: bool
) -> None:
    """Only plugins declaring ``allows_empty_result`` render an empty result;
    every other saved chart keeps the explicit NoDataError response."""
    chart = SimpleNamespace(
        id=1,
        slice_name="Empty",
        viz_type=viz_type,
        datasource_id=1,
        datasource_type="table",
        params=utils_json.dumps({**form_data, "viz_type": viz_type}),
    )
    strategy = VegaLitePreviewStrategy(
        chart, GetChartPreviewRequest(identifier=1, format="vega_lite")
    )
    with (
        patch(
            "superset.mcp_service.chart.tool.get_chart_preview."
            "build_query_context_from_form_data",
            return_value=object(),
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand"
        ) as command,
        patch.object(strategy, "_authorize_guest_query"),
    ):
        command.return_value.run.return_value = {"queries": [{"data": []}]}
        preview = strategy.generate()

    if expects_empty_preview:
        assert isinstance(preview, VegaLitePreview)
        assert preview.specification["data"]["values"] == []
    else:
        assert isinstance(preview, ChartError)
        assert preview.error_type == "NoDataError"


@pytest.mark.parametrize("viz_type", ["funnel", "sankey", "radar", "unknown"])
@patch("superset.commands.chart.data.get_data_command.ChartDataCommand")
@patch(
    "superset.mcp_service.chart.tool.get_chart_preview."
    "build_query_context_from_form_data"
)
def test_saved_preview_fallback_dispatch(
    mock_build_query_context: MagicMock, mock_command: MagicMock, viz_type: str
) -> None:
    """Saved previews use funnel, unsupported, or generic fallback contracts."""
    chart = SimpleNamespace(
        id=109,
        viz_type=viz_type,
        params=utils_json.dumps(
            {"viz_type": viz_type, "groupby": ["stage"], "metric": "value"}
        ),
        datasource_id=1,
        datasource_type="table",
    )
    mock_build_query_context.return_value = SimpleNamespace(
        queries=[SimpleNamespace(metrics=["value"], columns=["stage"])]
    )
    mock_command.return_value.run.return_value = {
        "queries": [{"data": [{"stage": "Visit", "value": 10}]}]
    }
    result = VegaLitePreviewStrategy(
        chart, GetChartPreviewRequest(identifier=109, format="vega_lite")
    ).generate()
    if viz_type in ("sankey", "radar"):
        assert isinstance(result, ChartError)
        assert result.error_type == "UnsupportedFormat"
    else:
        assert isinstance(result, VegaLitePreview)
        if viz_type == "funnel":
            assert result.specification["encoding"]["y"]["field"] == "stage"


@pytest.mark.asyncio
@pytest.mark.parametrize("user_id", [11, 29])
async def test_png_preview_renders_as_caller_in_isolated_context(
    png_preview_enabled, user_id
):
    import base64
    import threading
    from io import BytesIO

    from flask import g
    from PIL import Image

    module = importlib.import_module(
        "superset.mcp_service.chart.tool.get_chart_preview"
    )
    caller_thread = threading.get_ident()
    g.user = SimpleNamespace(id=user_id)
    g.request_marker = "request-only"
    user = SimpleNamespace(id=user_id, is_active=True)
    chart = SimpleNamespace(id=104)
    png = BytesIO()
    Image.new("RGB", (80, 60), "white").save(png, format="PNG")

    def screenshot(url, element, *, user):
        assert threading.get_ident() != caller_thread
        assert g.user.id == user_id
        assert not hasattr(g, "request_marker")
        assert user.id == user_id
        assert url == "http://localhost/superset/slice/104/?standalone=true"
        assert element == "chart-container"
        return png.getvalue()

    with (
        patch.object(module, "security_manager", new=MagicMock()) as manager,
        patch.object(module, "find_chart_by_identifier", return_value=chart),
        patch.object(module.guest_scope, "is_guest_read", return_value=False),
        patch("superset.is_feature_enabled", return_value=False),
        patch(
            "superset.utils.urls.get_url_path",
            return_value="http://localhost/superset/slice/104/?standalone=true",
        ),
        patch(
            "superset.mcp_service.chart.png_capture.TrackedBrowserManager"
        ) as browser_manager,
        patch("superset.utils.webdriver.WebDriverPlaywright") as driver,
    ):
        manager.get_user_by_id.return_value = user
        driver.return_value.get_screenshot.side_effect = screenshot
        result = await module._generate_png_preview(
            104, GetChartPreviewRequest(identifier=104, format="png")
        )
        assert base64.b64decode(result.data) == png.getvalue()
        assert (result.width, result.height) == (80, 60)
        manager.raise_for_access.assert_called_once_with(chart=chart)
        browser_manager.return_value._cleanup.assert_called_once()
        assert (
            driver.call_args.kwargs["browser_manager"] is browser_manager.return_value
        )
        assert g.request_marker == "request-only"
        assert g.user.id == user_id


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "guest,kwargs",
    [
        (True, {}),
        (False, {"form_data_key": "unsaved"}),
        (False, {"extra_form_data": {"filters": []}}),
    ],
)
async def test_png_preview_rejects_unpropagated_context(
    png_preview_enabled, guest, kwargs
):
    module = importlib.import_module(
        "superset.mcp_service.chart.tool.get_chart_preview"
    )
    with (
        patch.object(module.guest_scope, "is_guest_read", return_value=guest),
        patch(
            "superset.mcp_service.chart.png_capture.TrackedBrowserManager"
        ) as manager,
    ):
        result = await module._generate_png_preview(
            104, GetChartPreviewRequest(identifier=104, format="png", **kwargs)
        )
        assert result.error_type == "UnsupportedFormat"
        manager.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("strict", [False, True])
async def test_png_preview_with_filters_never_returns_empty_filter_status(
    png_preview_enabled, strict
):
    """A png preview cannot apply extra_form_data, so the tool refuses it
    instead of returning an image whose filter_status is silently empty."""
    from contextlib import nullcontext
    from io import BytesIO

    from flask import g
    from PIL import Image

    module = importlib.import_module(
        "superset.mcp_service.chart.tool.get_chart_preview"
    )
    g.user = SimpleNamespace(id=11)
    chart = SimpleNamespace(
        id=104,
        slice_name="Saved Chart Preview",
        viz_type="table",
        datasource_id=1,
        datasource_type="table",
        params=utils_json.dumps({"viz_type": "table"}),
    )
    png = BytesIO()
    Image.new("RGB", (80, 60), "white").save(png, format="PNG")
    ctx = MagicMock()
    for method in ("debug", "error", "info", "report_progress", "warning"):
        setattr(ctx, method, AsyncMock())

    with (
        patch.object(module, "security_manager", new=MagicMock()) as manager,
        patch.object(module, "find_chart_by_identifier", return_value=chart),
        patch.object(
            module,
            "validate_chart_dataset",
            return_value=SimpleNamespace(is_valid=True, warnings=[], error=None),
        ),
        patch.object(module.db.session, "refresh"),
        patch.object(
            module.event_logger, "log_context", side_effect=lambda **_: nullcontext()
        ),
        patch.object(module.guest_scope, "is_guest_read", return_value=False),
        patch("superset.is_feature_enabled", return_value=False),
        patch(
            "superset.utils.urls.get_url_path",
            return_value="http://localhost/superset/slice/104/?standalone=true",
        ),
        patch(
            "superset.mcp_service.chart.png_capture.TrackedBrowserManager"
        ) as browser_manager,
        patch("superset.utils.webdriver.WebDriverPlaywright") as driver,
    ):
        manager.get_user_by_id.return_value = SimpleNamespace(id=11, is_active=True)
        driver.return_value.get_screenshot.return_value = png.getvalue()
        result = await module._get_chart_preview_internal(
            GetChartPreviewRequest(
                identifier=104,
                format="png",
                extra_form_data={
                    "filters": [{"col": "gender", "op": "==", "val": "girl"}]
                },
                strict_filters=strict,
            ),
            ctx,
        )

    assert isinstance(result, ChartError), (
        "png preview returned content with filter_status "
        f"{getattr(result, 'filter_status', None)!r}"
    )
    assert result.error_type == "UnsupportedFormat"
    browser_manager.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["denied", "missing", "inactive", "export"])
async def test_png_preview_authorizes_before_browser(png_preview_enabled, failure):
    from flask import g

    module = importlib.import_module(
        "superset.mcp_service.chart.tool.get_chart_preview"
    )
    g.user = SimpleNamespace(id=11)
    with (
        patch.object(module, "security_manager", new=MagicMock()) as manager,
        patch.object(
            module,
            "find_chart_by_identifier",
            return_value=None if failure == "missing" else SimpleNamespace(id=104),
        ),
        patch.object(module.guest_scope, "is_guest_read", return_value=False),
        patch("superset.is_feature_enabled", return_value=failure == "export"),
        patch(
            "superset.mcp_service.chart.png_capture.TrackedBrowserManager"
        ) as browser,
    ):
        manager.get_user_by_id.return_value = SimpleNamespace(
            id=11, is_active=failure != "inactive"
        )
        manager.can_access.return_value = False
        if failure == "denied":
            # raise_for_access raises SupersetSecurityException on denial; the
            # message must not leak into the client-facing error.
            manager.raise_for_access.side_effect = SupersetSecurityException(
                SupersetError(
                    message="secret denied URL",
                    error_type=SupersetErrorType.GENERIC_BACKEND_ERROR,
                    level=ErrorLevel.ERROR,
                )
            )
        result = await module._generate_png_preview(
            104, GetChartPreviewRequest(identifier=104, format="png")
        )
        assert isinstance(result, ChartError)
        assert "secret" not in result.error
        if failure == "denied":
            # Authorization denials must surface as Forbidden, not RenderError.
            assert result.error_type == "Forbidden"
        browser.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("image", [None, b"not an image", b"\xff\xd8\xffjpeg"])
async def test_png_preview_cleans_up_failed_capture(png_preview_enabled, image):
    from flask import g

    module = importlib.import_module(
        "superset.mcp_service.chart.tool.get_chart_preview"
    )
    g.user = SimpleNamespace(id=11)
    with (
        patch.object(module, "security_manager", new=MagicMock()) as manager,
        patch.object(
            module, "find_chart_by_identifier", return_value=SimpleNamespace(id=104)
        ),
        patch.object(module.guest_scope, "is_guest_read", return_value=False),
        patch("superset.is_feature_enabled", return_value=False),
        patch(
            "superset.utils.urls.get_url_path",
            return_value="http://localhost/chart/104",
        ),
        patch(
            "superset.mcp_service.chart.png_capture.TrackedBrowserManager"
        ) as browser,
        patch("superset.utils.webdriver.WebDriverPlaywright") as driver,
    ):
        manager.get_user_by_id.return_value = SimpleNamespace(id=11, is_active=True)
        driver.return_value.get_screenshot.return_value = image
        result = await module._generate_png_preview(
            104, GetChartPreviewRequest(identifier=104, format="png")
        )
        assert result.error_type == "RenderError"
        browser.return_value._cleanup.assert_called_once()


@pytest.mark.asyncio
async def test_png_preview_cleans_up_browser_exception(png_preview_enabled):
    from flask import g

    module = importlib.import_module(
        "superset.mcp_service.chart.tool.get_chart_preview"
    )
    g.user = SimpleNamespace(id=11)
    with (
        patch.object(module, "security_manager", new=MagicMock()) as manager,
        patch.object(
            module, "find_chart_by_identifier", return_value=SimpleNamespace(id=104)
        ),
        patch.object(module.guest_scope, "is_guest_read", return_value=False),
        patch("superset.is_feature_enabled", return_value=False),
        patch(
            "superset.utils.urls.get_url_path",
            return_value="http://localhost/chart/104",
        ),
        patch(
            "superset.mcp_service.chart.png_capture.TrackedBrowserManager"
        ) as browser,
        patch("superset.utils.webdriver.WebDriverPlaywright") as driver,
    ):
        manager.get_user_by_id.return_value = SimpleNamespace(id=11, is_active=True)
        driver.return_value.get_screenshot.side_effect = RuntimeError(
            "sensitive page data"
        )
        result = await module._generate_png_preview(
            104, GetChartPreviewRequest(identifier=104, format="png")
        )
        assert result.error_type == "RenderError"
        assert "sensitive" not in result.error
        browser.return_value._cleanup.assert_called_once()


@pytest.mark.asyncio
async def test_png_worker_preserves_parent_mcp_orm_session(png_preview_enabled):
    from flask import g
    from flask_appbuilder.security.sqla.models import User
    from sqlalchemy import inspect

    from superset.extensions import db
    from superset.mcp_service.auth import _mcp_tool_call_context
    from superset.mcp_service.session_scope import mcp_session_scopefunc

    module = importlib.import_module(
        "superset.mcp_service.chart.tool.get_chart_preview"
    )
    with patch.object(db.session.registry, "scopefunc", mcp_session_scopefunc):
        with _mcp_tool_call_context():
            g.user = SimpleNamespace(id=11)
            parent_session = db.session()
            parent_key = mcp_session_scopefunc()
            parent_entity = User(username="parent-only")
            parent_session.add(parent_entity)
            worker_keys = []

            def lookup(id):
                worker_keys.append(mcp_session_scopefunc())
                assert db.session() is not parent_session
                return SimpleNamespace(id=id, is_active=False)

            with (
                patch.object(module, "security_manager", new=MagicMock()) as manager,
                patch.object(module.guest_scope, "is_guest_read", return_value=False),
            ):
                manager.get_user_by_id.side_effect = lookup
                result = await module._generate_png_preview(
                    104, GetChartPreviewRequest(identifier=104, format="png")
                )
                assert worker_keys
                assert worker_keys[0] != parent_key
                assert result.error_type == "Forbidden"
                assert db.session() is parent_session
                assert inspect(parent_entity).session is parent_session
                parent_session.expunge(parent_entity)


@pytest.mark.asyncio
@pytest.mark.parametrize("dimension", [0, 63, 4097])
@pytest.mark.parametrize("field", ["width", "height"])
async def test_png_preview_rejects_invalid_viewport(
    png_preview_enabled, dimension, field
):
    from flask import g

    module = importlib.import_module(
        "superset.mcp_service.chart.tool.get_chart_preview"
    )
    g.user = SimpleNamespace(id=11)
    with (
        patch.object(module.guest_scope, "is_guest_read", return_value=False),
        patch(
            "superset.mcp_service.chart.png_capture.TrackedBrowserManager"
        ) as browser,
    ):
        result = await module._generate_png_preview(
            104,
            GetChartPreviewRequest(identifier=104, format="png", **{field: dimension}),
        )
        assert result.error_type == "ValidationError"
        browser.assert_not_called()


@pytest.mark.asyncio
async def test_png_preview_passes_default_response_size_guard():
    import base64
    import os
    from io import BytesIO
    from unittest.mock import AsyncMock

    from PIL import Image

    from superset.mcp_service.chart.schemas import PNGPreview
    from superset.mcp_service.mcp_config import MCP_RESPONSE_SIZE_CONFIG
    from superset.mcp_service.middleware import ResponseSizeGuardMiddleware
    from superset.mcp_service.utils.response_size_utils import get_response_size_bytes

    # Actual PNG bytes with enough detail to exceed the default text budget.
    png = BytesIO()
    Image.frombytes("L", (800, 600), os.urandom(800 * 600)).save(png, format="PNG")
    preview = PNGPreview(
        data=base64.b64encode(png.getvalue()).decode("ascii"), width=800, height=600
    )
    response = {"content": preview.model_dump()}
    assert get_response_size_bytes(response) > MCP_RESPONSE_SIZE_CONFIG["max_bytes"]
    context = MagicMock()
    context.message.name = "get_chart_preview"
    context.message.arguments = {"identifier": 104, "format": "png"}
    call_next = AsyncMock(return_value=response)
    middleware = ResponseSizeGuardMiddleware(
        max_bytes=MCP_RESPONSE_SIZE_CONFIG["max_bytes"],
        excluded_tools=MCP_RESPONSE_SIZE_CONFIG["excluded_tools"],
    )
    result = await middleware.on_call_tool(context, call_next)
    assert PNGPreview.model_validate(result["content"]) == preview
    call_next.assert_awaited_once_with(context)


@pytest.mark.asyncio
async def test_png_workers_do_not_starve_auth_or_release_on_cancellation():
    import asyncio
    import threading
    from contextvars import ContextVar

    module = importlib.import_module(
        "superset.mcp_service.chart.tool.get_chart_preview"
    )
    started = [threading.Event(), threading.Event(), threading.Event()]
    release = threading.Event()
    marker = ContextVar("png_test_marker", default=None)
    marker.set("caller")

    def render(index):
        assert marker.get() == "caller"
        started[index].set()
        assert release.wait(timeout=10)
        return None

    tasks = [
        asyncio.create_task(module._run_png_render(lambda i=i: render(i)))
        for i in range(3)
    ]
    try:
        for event in started[:2]:
            assert await asyncio.to_thread(event.wait, 5)
        assert not started[2].is_set()
        tasks[0].cancel()
        with pytest.raises(asyncio.CancelledError):
            await tasks[0]
        assert not started[2].is_set()
        assert await asyncio.wait_for(asyncio.to_thread(lambda: "auth"), 1) == "auth"
    finally:
        release.set()
        await asyncio.gather(*tasks, return_exceptions=True)
    assert started[2].is_set()


@pytest.mark.asyncio
@pytest.mark.parametrize("size", [800, 4096])
async def test_png_response_budget_over_real_mcp_transport(size):
    import base64
    import os
    from io import BytesIO

    from fastmcp import Client, FastMCP
    from fastmcp.exceptions import ToolError
    from PIL import Image

    from superset.mcp_service.middleware import ResponseSizeGuardMiddleware

    png = BytesIO()
    Image.frombytes("L", (size, size), os.urandom(size * size)).save(png, format="PNG")
    encoded = base64.b64encode(png.getvalue()).decode("ascii")
    server = FastMCP("PNG budget test")
    server.add_middleware(ResponseSizeGuardMiddleware())

    @server.tool
    def get_chart_preview() -> dict:
        return {
            "content": {"type": "png", "data": encoded, "width": size, "height": size}
        }

    async with Client(server) as client:
        if size == 4096:
            with pytest.raises(ToolError, match="PNG preview.*1000000.*smaller"):
                await client.call_tool("get_chart_preview")
        else:
            result = await client.call_tool("get_chart_preview")
            assert result.data["content"]["data"] == encoded


@pytest.mark.asyncio
async def test_png_over_budget_rejection_is_audited():
    from unittest.mock import AsyncMock, patch

    from fastmcp.exceptions import ToolError

    from superset.mcp_service.middleware import ResponseSizeGuardMiddleware
    from superset.mcp_service.utils.response_size_utils import get_response_size_bytes

    response = {"content": {"type": "png", "data": "A" * 4000}}
    actual_bytes = get_response_size_bytes(response)
    budget = actual_bytes - 1
    middleware = ResponseSizeGuardMiddleware(png_max_bytes=budget)
    context = MagicMock()
    context.message.name = "get_chart_preview"
    with (
        patch("superset.mcp_service.middleware.get_user_id", return_value=7),
        patch("superset.mcp_service.middleware.event_logger") as mock_event_logger,
        patch(
            "superset.mcp_service.middleware.run_in_metadata_thread",
            new=AsyncMock(side_effect=lambda fn, *args, **kwargs: fn(*args, **kwargs)),
        ) as mock_hop,
        pytest.raises(ToolError, match="PNG preview"),
    ):
        await middleware.on_call_tool(context, AsyncMock(return_value=response))

    # The audit write must hop off the transport loop rather than run inline.
    mock_hop.assert_awaited_once()
    assert mock_hop.await_args.args[0] is mock_event_logger.log
    mock_event_logger.log.assert_called_once()
    kwargs = mock_event_logger.log.call_args.kwargs
    assert kwargs["user_id"] == 7
    assert kwargs["action"] == "mcp_response_size_exceeded"
    assert kwargs["curated_payload"] == {
        "tool": "get_chart_preview",
        "actual_bytes": actual_bytes,
        "max_bytes": budget,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("preview_type", ["ascii", "table", "vega_lite"])
async def test_non_png_previews_keep_text_response_budget(preview_type):
    from unittest.mock import AsyncMock

    from fastmcp.exceptions import ToolError

    from superset.mcp_service.mcp_config import MCP_RESPONSE_SIZE_CONFIG
    from superset.mcp_service.middleware import ResponseSizeGuardMiddleware

    middleware = ResponseSizeGuardMiddleware(
        excluded_tools=MCP_RESPONSE_SIZE_CONFIG["excluded_tools"],
    )
    context = MagicMock()
    context.message.name = "get_chart_preview"
    # The returned format, not caller-supplied arguments, chooses the limit.
    context.message.arguments = {"format": "png"}
    response = {"content": {"type": preview_type, "data": "x" * 60_000}}
    with pytest.raises(ToolError):
        await middleware.on_call_tool(context, AsyncMock(return_value=response))


@pytest.mark.asyncio
@pytest.mark.parametrize("headroom", [0, -1])
async def test_png_budget_counts_metadata_at_exact_boundary(headroom):
    from unittest.mock import AsyncMock

    from fastmcp.exceptions import ToolError

    from superset.mcp_service.middleware import ResponseSizeGuardMiddleware
    from superset.mcp_service.utils.response_size_utils import get_response_size_bytes

    response = {"chart_name": "A chart", "content": {"type": "png", "data": "AAAA"}}
    budget = get_response_size_bytes(response) + headroom
    middleware = ResponseSizeGuardMiddleware(png_max_bytes=budget)
    context = MagicMock()
    context.message.name = "get_chart_preview"
    call_next = AsyncMock(return_value=response)
    if headroom < 0:
        with pytest.raises(ToolError, match="PNG preview"):
            await middleware.on_call_tool(context, call_next)
    else:
        assert await middleware.on_call_tool(context, call_next) is response


@pytest.mark.parametrize(
    "strategy_class,preview_format",
    [
        (ASCIIPreviewStrategy, "ascii"),
        (TablePreviewStrategy, "table"),
        (VegaLitePreviewStrategy, "vega_lite"),
    ],
)
def test_saved_preview_returns_time_range_limit_error(
    app: Any,
    strategy_class: type[PreviewFormatStrategy],
    preview_format: str,
) -> None:
    """A preview outside the time range limits keeps its own error type."""
    from superset.common.query_object import QueryObject
    from superset.time_range_limits.policy import TimeRangeLimitError

    message = "Range can't be longer than 7 days. This one is 30 days."
    query_context = SimpleNamespace(
        queries=[QueryObject(columns=["region"], metrics=["count"])],
        form_data={},
    )

    class ChartDataCommand:
        def __init__(self, built_query_context: object) -> None: ...

        def validate(self) -> None:
            raise TimeRangeLimitError(
                "MAX_SPAN_EXCEEDED", message, {"rule": "max_span"}
            )

        def run(self) -> dict[str, Any]:
            raise AssertionError("the query must not run")

    chart = SimpleNamespace(
        id=17,
        slice_name="Guarded chart",
        viz_type="table",
        datasource_id=9,
        datasource_type="table",
        params=utils_json.dumps(
            {"viz_type": "table", "groupby": ["region"], "metrics": ["count"]}
        ),
    )

    with (
        app.app_context(),
        patch(
            "superset.mcp_service.chart.tool.get_chart_preview."
            "build_query_context_from_form_data",
            return_value=query_context,
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand",
            ChartDataCommand,
        ),
    ):
        result = strategy_class(
            chart,
            GetChartPreviewRequest(identifier=17, format=preview_format),
        ).generate()

    assert isinstance(result, ChartError)
    assert result.error_type == "TIME_RANGE_LIMIT_ERROR"
    assert result.message == message


@pytest.mark.parametrize(
    ("chart_id", "identifier", "key", "expected_query"),
    [
        (0, None, "cached-key", "form_data_key=cached-key"),
        (0, "legacy-cached-key", None, "form_data_key=legacy-cached-key"),
        (42, 42, "edited-key", "form_data_key=edited-key&slice_id=42"),
        (42, 42, None, "slice_id=42"),
        (0, None, "key&slice_id=99", "form_data_key=key%26slice_id%3D99"),
    ],
)
def test_url_preview_preserves_cached_state(
    chart_id: int,
    identifier: int | str | None,
    key: str | None,
    expected_query: str,
) -> None:
    from superset.mcp_service.chart.tool.get_chart_preview import URLPreviewStrategy

    request = GetChartPreviewRequest(
        identifier=identifier, form_data_key=key, format="url"
    )
    chart = SimpleNamespace(id=chart_id)
    with patch(
        "superset.mcp_service.chart.tool.get_chart_preview.get_superset_base_url",
        return_value="https://superset.example",
    ):
        result = URLPreviewStrategy(chart, request).generate()
    assert isinstance(result, URLPreview)
    assert result.preview_url == f"https://superset.example/explore/?{expected_query}"


@pytest.mark.asyncio
async def test_unsaved_preview_returns_renderable_cached_state(monkeypatch) -> None:
    from contextlib import nullcontext
    from unittest.mock import AsyncMock

    module = importlib.import_module(
        "superset.mcp_service.chart.tool.get_chart_preview"
    )
    form_data = {
        "datasource": "443__table",
        "viz_type": "echarts_timeseries_line",
        "metrics": ["close_rate"],
        "x_axis": "closedate",
        "time_range": "2024-11-23 : 2026-11-23",
    }
    monkeypatch.setattr(module.event_logger, "log_context", lambda **kw: nullcontext())
    with (
        patch(
            "superset.commands.explore.form_data.get.GetFormDataCommand.run",
            return_value=utils_json.dumps(form_data),
        ),
        patch.object(
            module, "get_superset_base_url", return_value="https://superset.example"
        ),
    ):
        result = await module._get_chart_preview_internal(
            GetChartPreviewRequest(form_data_key="cached-key", format="url"),
            AsyncMock(),
        )
    assert isinstance(result, ChartPreview), result
    assert result.chart_id == 0
    assert result.form_data_key == "cached-key"
    assert (
        result.explore_url
        == "https://superset.example/explore/?form_data_key=cached-key"
    )
    assert isinstance(result.content, URLPreview)
    assert result.content.preview_url == result.explore_url


@pytest.mark.asyncio
@pytest.mark.parametrize("cached", [None, "invalid json", "[]", ValueError("expired")])
async def test_saved_preview_drops_unloaded_cache_key(monkeypatch, cached) -> None:
    from contextlib import nullcontext
    from unittest.mock import AsyncMock

    module = importlib.import_module(
        "superset.mcp_service.chart.tool.get_chart_preview"
    )
    params = utils_json.dumps({"viz_type": "table", "metrics": ["count"]})
    chart = SimpleNamespace(
        id=42,
        slice_name="Saved chart",
        viz_type="table",
        params=params,
        datasource_id=1,
        datasource_type="table",
    )
    monkeypatch.setattr(module, "find_chart_by_identifier", lambda identifier: chart)
    monkeypatch.setattr(module.db.session, "refresh", lambda chart: None)
    monkeypatch.setattr(
        module,
        "validate_chart_dataset",
        lambda *a, **kw: SimpleNamespace(is_valid=True, warnings=[]),
    )
    monkeypatch.setattr(module.event_logger, "log_context", lambda **kw: nullcontext())
    request = GetChartPreviewRequest(
        identifier=42, form_data_key="expired-key", format="url"
    )
    with (
        patch("superset.commands.explore.form_data.get.GetFormDataCommand.run") as load,
        patch.object(
            module, "get_superset_base_url", return_value="https://superset.example"
        ),
    ):
        if isinstance(cached, Exception):
            load.side_effect = cached
        else:
            load.return_value = cached
        result = await module._get_chart_preview_internal(request, AsyncMock())
    assert isinstance(result, ChartPreview), result
    assert result.form_data_key is None
    assert result.explore_url == "https://superset.example/explore/?slice_id=42"
    assert isinstance(result.content, URLPreview)
    assert result.content.preview_url == result.explore_url
    assert chart.params == params
    assert request.form_data_key == "expired-key"


def test_transient_url_preview_without_cached_state_is_rejected() -> None:
    from superset.mcp_service.chart.tool.get_chart_preview import URLPreviewStrategy

    result = URLPreviewStrategy(
        SimpleNamespace(id=0), GetChartPreviewRequest(identifier=42, format="url")
    ).generate()
    assert isinstance(result, ChartError)
    assert result.error_type == "UnsupportedFormat"


async def _call_preview_raising(
    exc: Exception, *, guest: bool = False
) -> tuple[str, list[str]]:
    """Call get_chart_preview with a preview generator that raises ``exc``.

    Returns the response text and the ctx notifications the client received.
    """
    from contextlib import nullcontext

    from fastmcp import Client

    from superset.mcp_service.app import mcp

    get_chart_preview_module = importlib.import_module(
        "superset.mcp_service.chart.tool.get_chart_preview"
    )
    mock_chart = MagicMock(
        id=7,
        slice_name="Broken Chart",
        viz_type="bar",
        datasource_id=3,
        datasource_type="table",
        params="{}",
    )
    notifications: list[str] = []

    async def log_handler(message: Any) -> None:
        notifications.append(str(message.data))

    with (
        patch.object(
            get_chart_preview_module,
            "find_chart_by_identifier",
            return_value=mock_chart,
        ),
        patch.object(get_chart_preview_module.db, "session"),
        patch.object(
            get_chart_preview_module,
            "validate_chart_dataset",
            return_value=MagicMock(is_valid=True, warnings=[]),
        ),
        patch.object(
            get_chart_preview_module.event_logger,
            "log_context",
            return_value=nullcontext(),
        ),
        patch.object(
            get_chart_preview_module.PreviewFormatGenerator,
            "generate",
            side_effect=exc,
        ),
        patch(
            "superset.mcp_service.utils.url_utils.get_superset_base_url",
            return_value="http://localhost",
        ),
        patch(
            "superset.utils.error_sanitization.is_sanitization_required",
            return_value=guest,
        ),
        patch("superset.mcp_service.auth.get_user_from_request") as mock_user,
        patch("superset.mcp_service.auth.check_tool_permission", return_value=True),
    ):
        mock_user.return_value = MagicMock(id=1, username="admin")
        async with Client(mcp, log_handler=log_handler) as client:
            response = await client.call_tool(
                "get_chart_preview",
                {
                    "request": GetChartPreviewRequest(
                        identifier=7, format="ascii"
                    ).model_dump()
                },
            )
    return response.content[0].text, notifications


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("exc", "host_text"),
    [
        (
            ValueError("password=hunter2 host=db.internal"),
            "An unexpected error occurred",
        ),
        (
            OperationalError(
                "password=hunter2 host=db.internal", None, Exception("boom")
            ),
            "Database session error while generating chart preview",
        ),
    ],
)
async def test_chart_preview_failure_hides_exception_text(
    exc: Exception, host_text: str
) -> None:
    """Non-Superset failures reach the client and ctx only as host messages."""
    text, notifications = await _call_preview_raising(exc)

    data = utils_json.loads(text)
    assert data["error_type"] == "InternalError"
    assert host_text in data["error"]
    assert notifications
    for client_text in [text, *notifications]:
        assert "hunter2" not in client_text
        assert "db.internal" not in client_text


@pytest.mark.asyncio
@pytest.mark.parametrize("guest", [False, True], ids=["signed-in", "guest"])
async def test_chart_preview_engine_error_is_redacted_for_guests(
    guest: bool,
) -> None:
    """Engine error text reaches a signed-in user but never an embedded guest."""
    from superset.commands.chart.exceptions import ChartDataQueryFailedError
    from superset.utils.error_sanitization import GENERIC_ERROR_MESSAGE

    engine_text = 'relation "secret_schema.orders" does not exist'
    text, notifications = await _call_preview_raising(
        ChartDataQueryFailedError(f"Error: {engine_text}"), guest=guest
    )

    data = utils_json.loads(text)
    assert data["error_type"] == "InternalError"
    assert notifications
    if guest:
        assert str(GENERIC_ERROR_MESSAGE) in data["error"]
        for client_text in [text, *notifications]:
            assert "secret_schema" not in client_text
    else:
        assert engine_text in data["error"]
