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
MCP tool: get_chart_preview
"""

import asyncio
import base64
import logging
import traceback
from collections.abc import Callable
from contextvars import copy_context
from io import BytesIO
from typing import Any, Protocol
from urllib.parse import urlencode

from fastmcp import Context
from flask import g
from PIL import Image
from sqlalchemy.exc import SQLAlchemyError
from superset_core.mcp.decorators import tool, ToolAnnotations

from superset import security_manager
from superset.commands.exceptions import CommandException
from superset.exceptions import (
    OAuth2Error,
    OAuth2RedirectError,
    SupersetException,
    SupersetSecurityException,
)
from superset.extensions import db, event_logger
from superset.mcp_service import guest_scope
from superset.mcp_service.chart import png_capture
from superset.mcp_service.chart.ascii_charts import (
    generate_ascii_chart,
    generate_ascii_table,
)
from superset.mcp_service.chart.chart_helpers import (
    build_query_context_from_form_data,
    canonicalize_operation_form_data,
    find_chart_by_identifier,
)
from superset.mcp_service.chart.chart_utils import (
    DatasetValidationResult,
    validate_chart_dataset,
)
from superset.mcp_service.chart.datasource_resolver import (
    resolve_semantic_view,
    view_not_found_error,
)
from superset.mcp_service.chart.preview_utils import (
    fallback_vega_lite_preview,
    fit_ascii_frame,
    plugin_ascii_preview,
    plugin_table_preview,
    plugin_unsupported_preview,
    plugin_vega_lite_preview,
)
from superset.mcp_service.chart.query_result import (
    first_query_data,
    normalize_chart_query_result,
    null_data_is_empty,
)
from superset.mcp_service.chart.registry import plugin_for_viz_type
from superset.mcp_service.chart.response_preflight import (
    finalize_chart_response,
    time_range_limit_error,
)
from superset.mcp_service.chart.schemas import (
    AccessibilityMetadata,
    ASCIIPreview,
    ChartError,
    ChartPreview,
    GetChartPreviewRequest,
    InteractivePreview,
    PerformanceMetadata,
    PNGPreview,
    TablePreview,
    URLPreview,
    VegaLitePreview,
)
from superset.mcp_service.common.evidence_schemas import (
    FILTER_UNRESOLVED,
    FilterStatus,
)
from superset.mcp_service.common.result_evidence import (
    chart_filter_statuses,
    strict_filter_error,
)
from superset.mcp_service.utils.oauth2_utils import (
    build_oauth2_redirect_message,
    OAUTH2_CONFIG_ERROR_MESSAGE,
)
from superset.mcp_service.utils.tool_errors import (
    internal_error_response,
    MCPValidationError,
    report_tool_error,
)
from superset.mcp_service.utils.url_utils import get_superset_base_url
from superset.superset_typing import Column, Metric
from superset.time_range_limits.policy import (
    TimeRangeLimitError,
    TimeRangeLimitsUnavailableError,
)
from superset.time_range_limits.telemetry import limit_path
from superset.utils.core import DatasourceType

logger = logging.getLogger(__name__)


def _finalize_response(
    response: ChartPreview | ChartError,
) -> ChartPreview | ChartError:
    """Preflight every public preview response without changing its schema."""
    return finalize_chart_response(response)


class ChartLike(Protocol):
    """Protocol for chart-like objects with required attributes for preview."""

    id: int
    slice_name: str | None
    viz_type: str | None
    datasource_id: int
    datasource_type: str
    params: str | None
    digest: str
    uuid: Any


def _build_query_columns(form_data: dict[str, Any]) -> list[Column]:
    """Build query columns list from form_data, including both x_axis and groupby.

    Handles chart-type-specific keys:
    - Standard charts: ``groupby`` + ``x_axis``
    - Pivot tables: ``groupbyColumns`` + ``groupbyRows`` (when ``groupby`` is absent)
    - Mixed timeseries: ``groupby_b`` (secondary groupby)
    """
    x_axis_config: Column | None = form_data.get("x_axis")
    groupby_columns: list[Column] = form_data.get("groupby") or []

    # Pivot tables store dimensions under groupbyColumns / groupbyRows
    if not groupby_columns:
        pivot_rows: list[Column] = form_data.get("groupbyRows") or []
        pivot_cols: list[Column] = form_data.get("groupbyColumns") or []
        groupby_columns = list(pivot_rows) + list(pivot_cols)

    # Mixed timeseries stores secondary groupby under groupby_b
    groupby_b: list[Column] = form_data.get("groupby_b") or []
    for col in groupby_b:
        if col not in groupby_columns:
            groupby_columns.append(col)

    # Deduplicate while preserving order
    seen: set[str] = set()
    columns: list[Column] = []

    def _add_unique(col: Column) -> None:
        key = col if isinstance(col, str) else col.get("label", str(col))
        if key not in seen:
            columns.append(col)
            seen.add(key)

    if x_axis_config and isinstance(x_axis_config, str):
        _add_unique(x_axis_config)
    elif x_axis_config and isinstance(x_axis_config, dict):
        col_name = x_axis_config.get("column_name")
        if col_name and isinstance(col_name, str):
            _add_unique(col_name)

    for col in groupby_columns:
        _add_unique(col)

    return columns


def _build_query_metrics(form_data: dict[str, Any]) -> list[Metric]:
    """Extract metrics from form_data, handling chart-type variations.

    Handles:
    - ``metrics`` (plural) — most chart types
    - ``metric`` (singular) — Pie charts
    - ``metrics_b`` — secondary y-axis in Mixed Timeseries charts
    """
    metrics: list[Metric] = list(form_data.get("metrics") or [])
    if not metrics:
        singular: Metric | None = form_data.get("metric")
        if singular:
            metrics = [singular]

    # Mixed timeseries stores the second y-axis metrics under metrics_b
    metrics_b: list[Metric] = form_data.get("metrics_b") or []
    for m in metrics_b:
        if m not in metrics:
            metrics.append(m)

    return metrics


def _first_query_has_fields(query_context: Any) -> bool:
    """Return True if the rendered query has metrics or columns configured.

    A chart with neither (e.g. a big_number chart saved without a metric)
    cannot be previewed; downstream query execution would only surface a
    generic "empty query" error. Preview strategies render only the first
    query result, so validation must inspect that same query.
    """
    queries = getattr(query_context, "queries", None)
    if not queries:
        # No queries to inspect (or an object without a `.queries`
        # attribute, e.g. a test double) — defer to normal query
        # execution rather than guessing.
        return True
    query = queries[0]
    return bool(query.metrics or query.columns)


def _no_query_fields_error(chart: ChartLike) -> ChartError:
    """Build a clear error for charts with no metrics/columns to query."""
    return ChartError(
        error=(
            f"Chart {chart.slice_name or chart.id!r} "
            f"(viz_type={chart.viz_type!r}) has no metrics or columns "
            "configured, so a preview cannot be generated."
        ),
        error_type="NoQueryFields",
    )


def _preview_row_limit(form_data: dict[str, Any], fallback: int) -> int:
    """Keep plugin previews aligned with their frontend row limits."""
    plugin = plugin_for_viz_type(form_data.get("viz_type"))
    if plugin is None:
        return fallback
    return plugin.preview_row_limit(form_data, fallback)


def _build_chart_description(chart: ChartLike) -> str:
    """Build a human-readable chart description, with hints for special chart types."""
    base = (
        f"Preview of {chart.viz_type or 'chart'}: "
        f"{chart.slice_name or f'Chart {chart.id}'}"
    )
    plugin = plugin_for_viz_type(chart.viz_type)
    if plugin is not None and plugin.preview_note:
        base += f". Note: {plugin.preview_note}"
    return base


class PreviewFormatStrategy:
    """Base class for preview format strategies."""

    def __init__(self, chart: ChartLike, request: GetChartPreviewRequest) -> None:
        self.chart = chart
        self.request = request
        self.filter_status: list[FilterStatus] = []

    def generate(self) -> ChartPreview | ChartError:
        """Generate preview in the specific format."""
        raise NotImplementedError

    def _check_filters(self, result: Any) -> ChartError | None:
        """Record the engine's filter status; refuse unconfirmed strict filters."""
        queries = dict.get(result, "queries") if type(result) is dict else None
        self.filter_status = chart_filter_statuses(
            self.request.extra_form_data,
            queries if type(queries) is list else [],
        )
        if self.request.strict_filters and (
            refusal := strict_filter_error(self.filter_status)
        ):
            return ChartError(error=refusal, error_type="FilterNotApplied")
        return None

    def _query_error(
        self, summary: str, exc: BaseException, error_type: str
    ) -> ChartError:
        """Report a failed preview query with the chart-data API's rule."""
        return internal_error_response(
            ChartError,
            summary,
            exc,
            query=True,
            semantic=getattr(self.chart, "datasource_type", None)
            == DatasourceType.SEMANTIC_VIEW.value,
            error_type=error_type,
        )

    def _authorize_guest_query(self, query_context: Any) -> None:
        """For a guest, attach the dashboard context so raise_for_access
        authorizes the preview query."""
        if (dashboard_id := guest_scope.guest_dashboard_id(self.chart)) is not None:
            guest_scope.authorize_query(query_context, dashboard_id, self.chart)

    def _canonical_form_data(self, form_data: dict[str, Any]) -> dict[str, Any]:
        """Bind saved-preview identity to the resolved chart and datasource."""
        canonical = canonicalize_operation_form_data(
            form_data,
            datasource_id=self.chart.datasource_id,
            datasource_type=self.chart.datasource_type,
            chart_id=self.chart.id,
        )
        if self.chart.viz_type:
            canonical["viz_type"] = self.chart.viz_type
        return canonical

    def _seed_query_context_form_data(self, query_context: Any) -> None:
        """Seed Flask form data before saved-preview query execution."""
        if not hasattr(query_context, "form_data") or not isinstance(
            getattr(query_context, "queries", None), (list, tuple)
        ):
            return
        from superset.charts.data.form_data import set_query_context_form_data

        set_query_context_form_data(
            query_context,
            self.chart.datasource_id,
            self.chart.datasource_type,
        )


URL_PREVIEW_FILTER_REASON = (
    "a url preview runs no query and its link does not carry extra_form_data"
)


def _preview_form_data_key(chart: Any, request: GetChartPreviewRequest) -> str | None:
    """Retain cached state, including the legacy key-as-identifier input."""
    if request.form_data_key:
        return request.form_data_key
    if not chart.id and isinstance(request.identifier, str):
        return request.identifier
    return None


def _preview_explore_url(chart: Any, request: GetChartPreviewRequest) -> str:
    params: dict[str, Any] = {}
    if key := _preview_form_data_key(chart, request):
        params["form_data_key"] = key
    if chart.id:
        params["slice_id"] = chart.id
    if not params:
        return ""
    return f"{get_superset_base_url()}/explore/?{urlencode(params)}"


class URLPreviewStrategy(PreviewFormatStrategy):
    """Generate URL-based preview with explore link."""

    def generate(self) -> URLPreview | ChartError:
        # No query runs and the link does not carry extra_form_data, so no
        # requested filter is confirmed.
        self.filter_status = [
            status.model_copy(
                update={
                    "status": FILTER_UNRESOLVED,
                    "reason": URL_PREVIEW_FILTER_REASON,
                }
            )
            for status in chart_filter_statuses(self.request.extra_form_data, [])
        ]
        # Relative bounds and time-column aliases are not represented by the
        # query filter extractor, but a slice-only URL cannot carry them either.
        self.filter_status.extend(
            FilterStatus(
                col=column,
                op="==",
                status=FILTER_UNRESOLVED,
                reason=URL_PREVIEW_FILTER_REASON,
            )
            for key, column in (
                ("relative_start", "relative_start"),
                ("relative_end", "relative_end"),
                ("time_column", "__time_col"),
            )
            if key in (self.request.extra_form_data or {})
        )
        if self.request.strict_filters and (
            refusal := strict_filter_error(self.filter_status)
        ):
            return ChartError(error=refusal, error_type="FilterNotApplied")
        chart = self.chart
        explore_url = _preview_explore_url(chart, self.request)
        if not explore_url:
            return ChartError(
                error="URL preview requires a saved chart or cached form_data_key",
                error_type="UnsupportedFormat",
            )
        return URLPreview(
            preview_url=explore_url,
            width=self.request.width or 800,
            height=self.request.height or 600,
        )


class ASCIIPreviewStrategy(PreviewFormatStrategy):
    """Generate ASCII art preview."""

    def generate(self) -> ASCIIPreview | ChartError:
        try:
            from superset.commands.chart.data.get_data_command import ChartDataCommand
            from superset.utils import json as utils_json

            form_data = self._canonical_form_data(
                utils_json.loads(self.chart.params) if self.chart.params else {}
            )

            logger.info("Chart form_data keys: %s", list(form_data.keys()))
            logger.info("Chart viz_type: %s", self.chart.viz_type)
            logger.info("Chart datasource_id: %s", self.chart.datasource_id)
            logger.info("Chart datasource_type: %s", self.chart.datasource_type)

            if self.chart.datasource_id is None:
                return ChartError(
                    error="Chart has no datasource_id - cannot generate preview",
                    error_type="InvalidChart",
                )

            query_context = build_query_context_from_form_data(
                form_data,
                chart=self.chart,
                extra_form_data=self.request.extra_form_data,
                row_limit=_preview_row_limit(form_data, 50),
                order_desc=form_data.get("order_desc", True),
                force=False,
            )

            if not _first_query_has_fields(query_context):
                return _no_query_fields_error(self.chart)

            self._authorize_guest_query(query_context)
            self._seed_query_context_form_data(query_context)
            command = ChartDataCommand(query_context)
            command.validate()
            result = command.run()
            result = self._check_filters(result) or normalize_chart_query_result(
                result, form_data
            )
            if isinstance(result, ChartError):
                return result
            data, result_error = first_query_data(
                result, none_as_empty=null_data_is_empty(self.chart.viz_type)
            )
            if result_error is not None:
                return result_error
            assert data is not None

            ascii_chart = plugin_ascii_preview(
                data,
                form_data,
                self.request.ascii_width or 80,
                self.request.ascii_height or 20,
            )
            if isinstance(ascii_chart, str):
                # Plugin renderers may ignore the frame; clip like the unsaved
                # path so the reported width/height describe the content.
                ascii_chart = fit_ascii_frame(
                    ascii_chart,
                    self.request.ascii_width or 80,
                    self.request.ascii_height or 20,
                )
            if ascii_chart is None:
                ascii_chart = generate_ascii_chart(
                    data,
                    self.chart.viz_type or "table",
                    self.request.ascii_width or 80,
                    self.request.ascii_height or 20,
                )

            if isinstance(ascii_chart, ChartError):
                return ascii_chart
            return ASCIIPreview(
                ascii_content=ascii_chart,
                width=self.request.ascii_width or 80,
                height=self.request.ascii_height or 20,
            )

        except (TimeRangeLimitError, TimeRangeLimitsUnavailableError) as ex:
            return time_range_limit_error(ex)
        except (
            CommandException,
            SupersetException,
            ValueError,
            KeyError,
            AttributeError,
            TypeError,
        ) as e:
            return self._query_error(
                "Failed to generate ASCII preview", e, "ASCIIError"
            )


class TablePreviewStrategy(PreviewFormatStrategy):
    """Generate table preview of chart data."""

    def generate(self) -> TablePreview | ChartError:
        if (
            unsupported := plugin_unsupported_preview(self.chart.viz_type, "table")
        ) is not None:
            return unsupported
        try:
            from superset.commands.chart.data.get_data_command import ChartDataCommand
            from superset.utils import json as utils_json

            form_data = self._canonical_form_data(
                utils_json.loads(self.chart.params) if self.chart.params else {}
            )

            if self.chart.datasource_id is None:
                return ChartError(
                    error="Chart has no datasource_id - cannot generate table preview",
                    error_type="InvalidChart",
                )

            query_context = build_query_context_from_form_data(
                form_data,
                chart=self.chart,
                extra_form_data=self.request.extra_form_data,
                row_limit=_preview_row_limit(form_data, 20),
                order_desc=form_data.get("order_desc", True),
                force=False,
            )

            if not _first_query_has_fields(query_context):
                return _no_query_fields_error(self.chart)

            self._authorize_guest_query(query_context)
            self._seed_query_context_form_data(query_context)
            command = ChartDataCommand(query_context)
            command.validate()
            result = command.run()
            if (refusal := self._check_filters(result)) is not None:
                return refusal

            result = normalize_chart_query_result(result, form_data)
            if isinstance(result, ChartError):
                return result
            data, result_error = first_query_data(
                result, none_as_empty=null_data_is_empty(self.chart.viz_type)
            )
            if result_error is not None:
                return result_error
            assert data is not None

            if (plugin_preview := plugin_table_preview(data, form_data)) is not None:
                return plugin_preview

            table_data = generate_ascii_table(data, 120)

            return TablePreview(
                table_data=table_data,
                row_count=len(data),
            )

        except (TimeRangeLimitError, TimeRangeLimitsUnavailableError) as ex:
            return time_range_limit_error(ex)
        except (
            CommandException,
            SupersetException,
            ValueError,
            KeyError,
            AttributeError,
            TypeError,
        ) as e:
            return self._query_error(
                "Failed to generate table preview", e, "TableError"
            )


class VegaLitePreviewStrategy(PreviewFormatStrategy):
    """Generate Vega-Lite specification for interactive chart preview."""

    def _get_form_data(self) -> dict[str, Any] | None:
        """Extract form_data from chart params."""
        try:
            if hasattr(self.chart, "params") and self.chart.params:
                from superset.utils import json as utils_json

                return utils_json.loads(self.chart.params)
            return None
        except (ValueError, TypeError):
            return None

    def _create_plugin_preview(
        self, data: Any, form_data: dict[str, Any]
    ) -> VegaLitePreview | ChartError | None:
        """Return the owning plugin's preview framed for this saved chart."""
        preview = plugin_vega_lite_preview(data, form_data)
        plugin = plugin_for_viz_type(form_data.get("viz_type"))
        if not isinstance(preview, VegaLitePreview) or plugin is None:
            return preview
        if plugin.resizes_saved_preview:
            preview.specification.update(
                {
                    "description": (
                        "Chart preview for "
                        f"{getattr(self.chart, 'slice_name', 'Untitled Chart')}"
                    ),
                    "width": self.request.width or 400,
                    "height": self.request.height or 300,
                }
            )
        return preview

    def generate(self) -> VegaLitePreview | ChartError:  # noqa: C901
        """Generate Vega-Lite JSON specification from chart data."""
        if (
            unsupported := plugin_unsupported_preview(self.chart.viz_type, "vega_lite")
        ) is not None:
            return unsupported
        try:
            # Get chart data directly using the same logic as get_chart_data tool
            # but without calling the MCP tool wrapper
            from superset.commands.chart.data.get_data_command import ChartDataCommand
            from superset.daos.chart import ChartDAO
            from superset.utils import json as utils_json

            # Get the chart object if we don't have form_data access
            if not hasattr(self.chart, "params") or not self.chart.params:
                # Fetch full chart details
                chart_obj = None
                if self.chart.id is None:
                    return ChartError(
                        error="Chart has no ID - cannot generate Vega-Lite preview",
                        error_type="InvalidChart",
                    )

                if isinstance(self.chart.id, int):
                    chart_obj = ChartDAO.find_by_id(self.chart.id)
                else:
                    chart_obj = ChartDAO.find_by_id(self.chart.id, id_column="uuid")

                if not chart_obj:
                    return ChartError(
                        error=f"Chart {self.chart.id} not found for data retrieval",
                        error_type="ChartNotFound",
                    )

                form_data = self._canonical_form_data(
                    utils_json.loads(chart_obj.params) if chart_obj.params else {}
                )
            else:
                form_data = self._canonical_form_data(
                    utils_json.loads(self.chart.params) if self.chart.params else {}
                )

            query_context = build_query_context_from_form_data(
                form_data,
                chart=self.chart,
                extra_form_data=self.request.extra_form_data,
                row_limit=_preview_row_limit(form_data, 1000),
                order_desc=form_data.get("order_desc", True),
                force=self.request.force_refresh,
            )

            # Execute the query
            self._authorize_guest_query(query_context)
            self._seed_query_context_form_data(query_context)
            command = ChartDataCommand(query_context)
            command.validate()
            result = command.run()
            if (refusal := self._check_filters(result)) is not None:
                return refusal

            result = normalize_chart_query_result(result, form_data)
            if isinstance(result, ChartError):
                return result
            data, result_error = first_query_data(
                result, none_as_empty=null_data_is_empty(self.chart.viz_type)
            )
            if result_error is not None:
                return result_error
            assert data is not None

            # Extract data from result
            chart_data = data

            plugin = plugin_for_viz_type(form_data.get("viz_type"))
            if not chart_data and not (plugin and plugin.allows_empty_result):
                return ChartError(
                    error="No data available for Vega-Lite visualization",
                    error_type="NoDataError",
                )
            # Plugin-owned previews share the unsaved-chart renderer, subject
            # to the plugin's explicit empty-result contract.
            if (
                plugin_preview := self._create_plugin_preview(chart_data, form_data)
            ) is not None:
                return plugin_preview
            if not isinstance(chart_data, list):
                return ChartError(
                    error="Chart result data is not an array of rows",
                    error_type="InvalidResultData",
                )

            if (
                fallback := fallback_vega_lite_preview(chart_data, form_data)
            ) is not None:
                return fallback

            # Convert Superset chart type to Vega-Lite specification
            vega_spec = self._create_vega_lite_spec(chart_data)

            return VegaLitePreview(
                type="vega_lite",
                specification=vega_spec,
                supports_streaming=False,
            )

        except (TimeRangeLimitError, TimeRangeLimitsUnavailableError) as ex:
            return time_range_limit_error(ex)
        except (
            CommandException,
            SupersetException,
            ValueError,
            KeyError,
            AttributeError,
            TypeError,
        ) as e:
            return self._query_error(
                "Failed to generate Vega-Lite preview", e, "VegaLiteGenerationError"
            )

    def _create_vega_lite_spec(self, data: list[Any]) -> dict[str, Any]:
        """Create Vega-Lite specification from chart data."""
        form_data = self._get_form_data() or {}
        viz_type = (
            getattr(self.chart, "viz_type", None)
            or form_data.get("viz_type")
            or "table"
        )
        plugin_preview = self._create_plugin_preview(
            data, {**form_data, "viz_type": viz_type}
        )
        if isinstance(plugin_preview, ChartError):
            raise MCPValidationError(plugin_preview.error)
        if plugin_preview is not None:
            return plugin_preview.specification

        # Get data fields and analyze types
        first_row = data[0] if data else {}
        fields = list(first_row.keys()) if first_row else []
        field_types = self._analyze_field_types(data, fields)

        # Determine chart type based on Superset viz_type
        # Basic Vega-Lite specification
        spec = {
            "$schema": "https://vega.github.io/schema/vega-lite/v5.json",
            "description": (
                f"Chart preview for "
                f"{getattr(self.chart, 'slice_name', 'Untitled Chart')}"
            ),
            "data": {"values": data},
            "width": self.request.width or 400,
            "height": self.request.height or 300,
        }

        # Configure visualization based on chart type
        chart_spec = self._get_chart_spec_for_type(viz_type, fields, field_types)
        spec.update(chart_spec)

        return spec

    def _get_chart_spec_for_type(
        self, viz_type: str, fields: list[str], field_types: dict[str, str]
    ) -> dict[str, Any]:
        """Get chart specification based on visualization type."""
        chart_type_mapping = {
            "line": [
                "echarts_timeseries_line",
                "echarts_timeseries",
                "echarts_timeseries_smooth",
                "echarts_timeseries_step",
                "line",
            ],
            "bar": [
                "echarts_timeseries_bar",
                "echarts_timeseries_column",
                "bar",
                "column",
                # Waterfall is a bar-mark construction; a bar preview is the
                # closest faithful approximation.
                "waterfall",
            ],
            "area": ["echarts_area", "area"],
            "scatter": ["echarts_timeseries_scatter", "scatter"],
            "pie": ["pie"],
            "big_number": ["big_number", "big_number_total"],
            "histogram": ["histogram", "histogram_v2"],
            "box_plot": ["box_plot"],
            "heatmap": ["heatmap", "heatmap_v2", "cal_heatmap"],
            "funnel": ["funnel"],
            "gauge": ["gauge_chart"],
            "mixed": ["mixed_timeseries"],
            "table": ["table"],
        }

        for chart_type, viz_types in chart_type_mapping.items():
            if viz_type in viz_types:
                method_name = f"_{chart_type}_chart_spec"
                if hasattr(self, method_name):
                    return getattr(self, method_name)(fields, field_types)

        # Default fallback
        logger.info("Unknown chart type '%s', using scatter plot fallback", viz_type)
        return self._scatter_chart_spec(fields, field_types)

    def _analyze_field_types(
        self, data: list[Any], fields: list[str]
    ) -> dict[str, str]:
        """Analyze data fields to determine appropriate Vega-Lite types."""
        field_types: dict[str, str] = {}

        if not data or not fields:
            return field_types

        try:
            # Sample a few rows to determine types
            sample_size = min(10, len(data))

            for field in fields:
                field_type = "nominal"  # default

                try:
                    # Collect sample values
                    sample_values = self._get_sample_values(data, field, sample_size)

                    if not sample_values:
                        field_types[field] = "nominal"
                        continue

                    # Determine field type based on sample values
                    field_type = self._determine_field_type(sample_values)
                    field_types[field] = field_type

                except (TypeError, ValueError, KeyError, AttributeError) as e:
                    logger.warning("Error analyzing field '%s': %s", field, e)
                    field_types[field] = "nominal"  # Safe default

        except (TypeError, ValueError, KeyError, AttributeError) as e:
            logger.warning("Error in field type analysis: %s", e)
            return dict.fromkeys(fields, "nominal")

        return field_types

    def _get_sample_values(
        self, data: list[Any], field: str, sample_size: int
    ) -> list[Any]:
        """Get sample values for a field from the data."""
        sample_values = []
        for row in data[:sample_size]:
            if isinstance(row, dict) and field in row:
                val = row[field]
                if val is not None:
                    sample_values.append(val)
        return sample_values

    def _determine_field_type(self, sample_values: list[Any]) -> str:
        """Determine the field type based on sample values."""
        # Check for temporal fields (dates)
        if any(
            isinstance(val, str) and self._looks_like_date(val) for val in sample_values
        ):
            return "temporal"
        # Check for numeric fields
        elif all(
            isinstance(val, (int, float)) and not isinstance(val, bool)
            for val in sample_values
        ):
            return "quantitative"
        # Check for ordinal fields (limited unique values)
        elif len({str(val) for val in sample_values}) <= 10:
            # Could be ordinal or nominal, default to nominal for safety
            return "nominal"
        else:
            return "nominal"

    def _looks_like_date(self, value: str) -> bool:
        """Quick heuristic to detect date-like strings."""
        if not isinstance(value, str):
            return False

        # Common date patterns
        date_indicators = [
            "-",
            "/",
            "T",
            ":",
            "jan",
            "feb",
            "mar",
            "apr",
            "may",
            "jun",
            "jul",
            "aug",
            "sep",
            "oct",
            "nov",
            "dec",
            "monday",
            "tuesday",
            "wednesday",
            "thursday",
            "friday",
            "saturday",
            "sunday",
        ]

        value_lower = value.lower()
        return any(indicator in value_lower for indicator in date_indicators)

    def _line_chart_spec(
        self, fields: list[str], field_types: dict[str, str] | None = None
    ) -> dict[str, Any]:
        """Create line chart specification."""
        field_types = field_types or {}

        # Try to get original field mappings from chart form_data
        form_data = self._get_form_data()

        # Extract original x/y field mappings
        x_field = form_data.get("x_axis") if form_data else None
        if not x_field:
            # Fallback to guessing from aggregated fields
            x_field = fields[0] if fields else "x"

        # For y-axis, we need to use the aggregated field name from data
        y_field = fields[1] if len(fields) > 1 else fields[0] if fields else "y"

        # Better type detection for x-axis
        x_type = field_types.get(x_field, "nominal")
        # Override if we know it's the x_axis from form_data (likely temporal)
        if form_data and x_field == form_data.get("x_axis"):
            if any(
                kw in x_field.lower() for kw in ["date", "time", "year", "month", "day"]
            ):
                x_type = "temporal"

        y_type = field_types.get(y_field, "quantitative")

        return {
            "mark": {"type": "line", "point": True, "tooltip": True},
            "encoding": {
                "x": {"field": x_field, "type": x_type, "title": x_field},
                "y": {"field": y_field, "type": y_type, "title": y_field},
                "tooltip": [
                    {"field": f, "type": field_types.get(f, "nominal")}
                    for f in fields[:5]
                ],
            },
        }

    def _bar_chart_spec(
        self, fields: list[str], field_types: dict[str, str] | None = None
    ) -> dict[str, Any]:
        """Create bar chart specification."""
        field_types = field_types or {}
        x_field = fields[0] if fields else "x"
        y_field = fields[1] if len(fields) > 1 else fields[0] if fields else "y"

        x_type = field_types.get(x_field, "nominal")
        y_type = field_types.get(y_field, "quantitative")

        return {
            "mark": {"type": "bar", "tooltip": True},
            "encoding": {
                "x": {"field": x_field, "type": x_type, "title": x_field},
                "y": {"field": y_field, "type": y_type, "title": y_field},
                "tooltip": [
                    {"field": f, "type": field_types.get(f, "nominal")}
                    for f in fields[:5]
                ],
            },
        }

    def _area_chart_spec(
        self, fields: list[str], field_types: dict[str, str] | None = None
    ) -> dict[str, Any]:
        """Create area chart specification."""
        field_types = field_types or {}
        x_field = fields[0] if fields else "x"
        y_field = fields[1] if len(fields) > 1 else fields[0] if fields else "y"

        x_type = field_types.get(
            x_field,
            "temporal"
            if "date" in x_field.lower() or "time" in x_field.lower()
            else "nominal",
        )
        y_type = field_types.get(y_field, "quantitative")

        return {
            "mark": {"type": "area", "tooltip": True},
            "encoding": {
                "x": {"field": x_field, "type": x_type, "title": x_field},
                "y": {"field": y_field, "type": y_type, "title": y_field},
                "tooltip": [
                    {"field": f, "type": field_types.get(f, "nominal")}
                    for f in fields[:5]
                ],
            },
        }

    def _scatter_chart_spec(
        self, fields: list[str], field_types: dict[str, str] | None = None
    ) -> dict[str, Any]:
        """Create scatter plot specification."""
        field_types = field_types or {}
        x_field = fields[0] if fields else "x"
        y_field = fields[1] if len(fields) > 1 else fields[0] if fields else "y"

        x_type = field_types.get(x_field, "quantitative")
        y_type = field_types.get(y_field, "quantitative")

        return {
            "mark": {"type": "circle", "size": 100, "tooltip": True},
            "encoding": {
                "x": {"field": x_field, "type": x_type, "title": x_field},
                "y": {"field": y_field, "type": y_type, "title": y_field},
                "tooltip": [
                    {"field": f, "type": field_types.get(f, "nominal")}
                    for f in fields[:5]
                ],
            },
        }

    def _table_chart_spec(
        self, fields: list[str], field_types: dict[str, str] | None = None
    ) -> dict[str, Any]:
        """Create table-like visualization (using text marks)."""
        field_types = field_types or {}
        # For table data, create a simple dot plot
        y_field = fields[0] if fields else "index"

        return {
            "mark": {"type": "circle", "size": 50},
            "encoding": {
                "y": {
                    "field": y_field,
                    "type": field_types.get(y_field, "nominal"),
                    "title": y_field,
                },
                "tooltip": [
                    {"field": f, "type": field_types.get(f, "nominal")}
                    for f in fields[:10]
                ],
            },
        }

    def _pie_chart_spec(
        self, fields: list[str], field_types: dict[str, str] | None = None
    ) -> dict[str, Any]:
        """Create pie chart specification using arc marks."""
        field_types = field_types or {}
        category_field = fields[0] if fields else "category"
        value_field = fields[1] if len(fields) > 1 else fields[0] if fields else "value"

        return {
            "mark": {"type": "arc", "tooltip": True},
            "encoding": {
                "theta": {
                    "field": value_field,
                    "type": field_types.get(value_field, "quantitative"),
                },
                "color": {
                    "field": category_field,
                    "type": field_types.get(category_field, "nominal"),
                    "title": category_field,
                },
                "tooltip": [
                    {"field": f, "type": field_types.get(f, "nominal")}
                    for f in fields[:5]
                ],
            },
        }

    def _big_number_spec(
        self, fields: list[str], field_types: dict[str, str] | None = None
    ) -> dict[str, Any]:
        """Create big number visualization using text mark."""
        field_types = field_types or {}
        value_field = fields[0] if fields else "value"

        return {
            "mark": {
                "type": "text",
                "fontSize": 48,
                "fontWeight": "bold",
                "align": "center",
                "baseline": "middle",
                "tooltip": True,
            },
            "encoding": {
                "text": {
                    "field": value_field,
                    "type": field_types.get(value_field, "quantitative"),
                    "format": ",.0f",
                },
                "tooltip": [
                    {"field": f, "type": field_types.get(f, "nominal")}
                    for f in fields[:3]
                ],
            },
        }

    def _histogram_spec(
        self, fields: list[str], field_types: dict[str, str] | None = None
    ) -> dict[str, Any]:
        """Create histogram using bar marks with binned data."""
        x_field = fields[0] if fields else "value"

        return {
            "mark": {"type": "bar", "tooltip": True},
            "encoding": {
                "x": {
                    "field": x_field,
                    "type": "quantitative",
                    "bin": {"maxbins": 20},
                    "title": x_field,
                },
                "y": {"aggregate": "count", "type": "quantitative", "title": "Count"},
                "tooltip": [{"field": f, "type": "nominal"} for f in fields[:3]],
            },
        }

    def _box_plot_spec(
        self, fields: list[str], field_types: dict[str, str] | None = None
    ) -> dict[str, Any]:
        """Create box plot approximation using error bars."""
        x_field = fields[0] if fields else "category"
        y_field = fields[1] if len(fields) > 1 else fields[0] if fields else "value"

        return {
            "mark": {"type": "boxplot", "tooltip": True},
            "encoding": {
                "x": {"field": x_field, "type": "nominal", "title": x_field},
                "y": {"field": y_field, "type": "quantitative", "title": y_field},
                "tooltip": [{"field": f, "type": "nominal"} for f in fields[:5]],
            },
        }

    def _heatmap_spec(
        self, fields: list[str], field_types: dict[str, str] | None = None
    ) -> dict[str, Any]:
        """Create heatmap using rect marks."""
        x_field = fields[0] if fields else "x"
        y_field = fields[1] if len(fields) > 1 else "y"
        color_field = (
            fields[2] if len(fields) > 2 else fields[1] if len(fields) > 1 else "value"
        )

        return {
            "mark": {"type": "rect", "tooltip": True},
            "encoding": {
                "x": {"field": x_field, "type": "nominal", "title": x_field},
                "y": {"field": y_field, "type": "nominal", "title": y_field},
                "color": {
                    "field": color_field,
                    "type": "quantitative",
                    "scale": {"scheme": "blues"},
                    "title": color_field,
                },
                "tooltip": [{"field": f, "type": "nominal"} for f in fields[:5]],
            },
        }

    def _funnel_spec(
        self, fields: list[str], field_types: dict[str, str] | None = None
    ) -> dict[str, Any]:
        """Create funnel chart using horizontal bars."""
        stage_field = fields[0] if fields else "stage"
        value_field = fields[1] if len(fields) > 1 else fields[0] if fields else "value"

        return {
            "mark": {"type": "bar", "tooltip": True},
            "encoding": {
                "y": {
                    "field": stage_field,
                    "type": "nominal",
                    "sort": "-x",
                    "title": stage_field,
                },
                "x": {
                    "field": value_field,
                    "type": "quantitative",
                    "title": value_field,
                },
                "color": {
                    "field": value_field,
                    "type": "quantitative",
                    "scale": {"scheme": "viridis"},
                },
                "tooltip": [{"field": f, "type": "nominal"} for f in fields[:5]],
            },
        }

    def _gauge_chart_spec(
        self, fields: list[str], field_types: dict[str, str] | None = None
    ) -> dict[str, Any]:
        """Create gauge chart using arc marks."""
        value_field = fields[0] if fields else "value"

        return {
            "mark": {
                "type": "arc",
                "innerRadius": 50,
                "outerRadius": 80,
                "tooltip": True,
            },
            "encoding": {
                "theta": {
                    "field": value_field,
                    "type": "quantitative",
                    "scale": {"range": [0, 6.28]},
                },
                "color": {
                    "field": value_field,
                    "type": "quantitative",
                    "scale": {"scheme": "redyellowgreen"},
                },
                "tooltip": [{"field": f, "type": "nominal"} for f in fields[:3]],
            },
        }

    def _mixed_chart_spec(
        self, fields: list[str], field_types: dict[str, str] | None = None
    ) -> dict[str, Any]:
        """Create mixed timeseries using layered marks."""
        x_field = fields[0] if fields else "date"
        y_field = fields[1] if len(fields) > 1 else fields[0] if fields else "value"

        return {
            "layer": [
                {
                    "mark": {"type": "line", "tooltip": True},
                    "encoding": {
                        "x": {"field": x_field, "type": "temporal", "title": x_field},
                        "y": {
                            "field": y_field,
                            "type": "quantitative",
                            "title": y_field,
                        },
                        "tooltip": [
                            {"field": f, "type": "nominal"} for f in fields[:5]
                        ],
                    },
                },
                {
                    "mark": {"type": "point", "filled": True, "size": 50},
                    "encoding": {
                        "x": {"field": x_field, "type": "temporal"},
                        "y": {"field": y_field, "type": "quantitative"},
                    },
                },
            ]
        }


class PreviewFormatGenerator:
    """Factory for generating different preview formats."""

    STRATEGIES = {
        "url": URLPreviewStrategy,
        "ascii": ASCIIPreviewStrategy,
        "table": TablePreviewStrategy,
        "vega_lite": VegaLitePreviewStrategy,
    }

    def __init__(self, chart: ChartLike, request: GetChartPreviewRequest) -> None:
        self.chart = chart
        self.request = request
        self.filter_status: list[FilterStatus] = []

    def generate(
        self,
    ) -> (
        URLPreview
        | InteractivePreview
        | ASCIIPreview
        | VegaLitePreview
        | TablePreview
        | ChartError
    ):
        """Generate preview using the appropriate strategy."""
        strategy_class = self.STRATEGIES.get(self.request.format)

        if not strategy_class:
            return ChartError(
                error=f"Unsupported preview format: {self.request.format}",
                error_type="UnsupportedFormat",
            )

        strategy = strategy_class(self.chart, self.request)
        content = strategy.generate()
        self.filter_status = strategy.filter_status
        return content


def _nothing_to_forget() -> None:
    """Stand-in unregistration when a render is not inside an MCP tool call."""


def _bind_to_tool_call(
    handle: png_capture.CaptureHandle | None, timeout: float | None
) -> tuple[float | None, Callable[[], None], bool]:
    """Tie a capture to the MCP tool call it runs in, if any.

    Returns the absolute capture deadline on the running loop, the function
    that unregisters the kill-on-abandonment hook, and whether the call has
    already ended (so the capture must not start).
    """
    from superset.mcp_service.worker import active_call

    loop = asyncio.get_running_loop()
    # Anchor before any binding/submission work can consume the budget.
    started = loop.time()
    call = active_call()
    if call is not None and timeout is not None:
        timeout = png_capture.capture_budget(timeout, call.remaining())
    deadline = None if timeout is None else started + timeout
    forget = (
        _nothing_to_forget
        if call is None or handle is None
        else call.on_abandon(handle.request_kill)
    )
    ended = (handle is not None and handle.killed) or (
        timeout is not None and timeout <= 0
    )
    return deadline, forget, ended


async def _run_png_render(
    render: Callable[[], PNGPreview | ChartError],
    *,
    handle: png_capture.CaptureHandle | None = None,
    timeout: float | None = None,
    on_done: Callable[[], None] | None = None,
) -> PNGPreview | ChartError:
    """Run the blocking PNG render in a worker thread with error mapping.

    With a ``handle``, a timeout or cancellation kills the capture's browser so
    the worker returns promptly instead of holding its slot until Playwright
    gives up. ``on_done`` runs when the worker thread finishes (or immediately
    if it never started), never earlier, so a slot is not freed while a browser
    still runs.

    Inside an MCP tool call this coroutine is not cancelled when the caller
    disconnects or the call's deadline passes: the call is abandoned instead,
    so abandonment kills the browser too, and the timeout is cut to end before
    the call's deadline.

    Chart-level access denials raised inside render() surface as Forbidden,
    not as a rendering failure. Browser errors may contain credentials or page data,
    so only sanitized diagnostics are logged.
    """
    deadline, forget, call_ended = _bind_to_tool_call(handle, timeout)
    timeout = (
        None
        if deadline is None
        else max(0.0, deadline - asyncio.get_running_loop().time())
    )

    def finished() -> None:
        # Abandonment can still kill the browser until the worker has exited.
        forget()
        if on_done:
            on_done()

    if call_ended:
        finished()
        return ChartError(
            error="PNG chart rendering was not started: the tool call has ended.",
            error_type="Cancelled",
        )
    context = copy_context()
    try:
        worker = png_capture.get_executor().submit(context.run, render)
    except BaseException:
        finished()
        raise
    worker.add_done_callback(lambda _: finished())
    waiting = asyncio.wrap_future(worker)
    # The caller may leave before the worker raises. Retrieve late exceptions
    # without letting asyncio log browser URLs or an unredacted traceback.
    waiting.add_done_callback(
        lambda done: None if done.cancelled() else done.exception()
    )
    try:
        remaining = (
            None
            if deadline is None
            else max(0.0, deadline - asyncio.get_running_loop().time())
        )
        done, _ = await asyncio.wait({waiting}, timeout=remaining)
        if not done:
            return await _stop_timed_out_capture(waiting, handle, timeout)
        return waiting.result()
    except asyncio.CancelledError:
        if handle is not None:
            handle.request_kill()
        raise
    except SupersetSecurityException:
        return ChartError(error="Chart access denied", error_type="Forbidden")
    except Exception as ex:
        error = png_capture.capture_failure_error(ex)
        _log_png_render_failure(ex, error)
        return error


def _log_png_render_failure(ex: Exception, error: ChartError) -> None:
    """Log actionable failures without browser text, source lines or locals."""
    from superset.utils.webdriver import PlaywrightError

    # Playwright tracebacks include navigation URLs, including credentials.
    logger.error("PNG chart rendering failed (%s): %s", type(ex).__name__, error.error)
    if not isinstance(ex, PlaywrightError):
        # An empty source line prevents traceback.format_list fetching it from
        # disk. Exception messages, source and locals may contain private data.
        frames = [
            (frame.f_code.co_filename, lineno, frame.f_code.co_name, "")
            for frame, lineno in traceback.walk_tb(ex.__traceback__)
        ]
        logger.debug(
            "PNG render traceback:\n%s", "".join(traceback.format_list(frames))
        )


async def _stop_timed_out_capture(
    waiting: asyncio.Future[PNGPreview | ChartError],
    handle: png_capture.CaptureHandle | None,
    timeout: float | None,
) -> ChartError:
    """Request teardown and wait only within the remaining tool budget."""
    logger.error("PNG chart capture exceeded %ss; killing its browser", timeout)
    if handle is not None:
        from superset.mcp_service.worker import active_call

        handle.request_kill()
        grace = float(png_capture.KILL_GRACE_SECONDS)
        if (call := active_call()) is not None:
            # Leave time for the PNG Timeout reply, even when metadata I/O or
            # process teardown cannot finish before the enclosing deadline.
            grace = max(0.0, png_capture.capture_budget(grace, call.remaining()))
        await asyncio.wait({waiting}, timeout=grace)
        if not waiting.done():
            logger.error("PNG capture worker did not exit within its teardown budget")
    return ChartError(
        error=(
            f"PNG chart rendering timed out after {timeout:.3g} seconds; browser "
            "teardown was requested. Try a smaller chart or viewport, or another "
            "preview format."
        ),
        error_type="Timeout",
    )


def _png_request_error(
    chart_id: int, request: GetChartPreviewRequest
) -> ChartError | None:
    """Reject requests the PNG renderer cannot serve, before any admission."""
    if (
        not chart_id
        or request.form_data_key
        or request.extra_form_data
        or guest_scope.is_guest_read()
    ):
        return ChartError(
            error="PNG previews require a saved chart and a non-guest user, "
            "without unsaved state or extra filters.",
            error_type="UnsupportedFormat",
        )
    if not isinstance(getattr(getattr(g, "user", None), "id", None), int):
        return ChartError(error="Authentication required", error_type="Forbidden")
    width = 800 if request.width is None else request.width
    height = 600 if request.height is None else request.height
    if not (64 <= width <= 4096 and 64 <= height <= 4096):
        return ChartError(
            error="PNG dimensions must be between 64 and 4096 pixels.",
            error_type="ValidationError",
        )
    return png_capture.prerequisite_error()


async def _generate_png_preview(
    chart_id: int, request: GetChartPreviewRequest
) -> PNGPreview | ChartError:
    """Render saved charts as the caller in an isolated browser and app context."""
    if not png_capture.png_preview_enabled():
        return png_capture.disabled_error()
    if (invalid := _png_request_error(chart_id, request)) is not None:
        return invalid
    user_id: int = g.user.id
    width = 800 if request.width is None else request.width
    height = 600 if request.height is None else request.height
    try:
        timeout = png_capture.capture_timeout_seconds()
    except (TypeError, ValueError, OverflowError):
        return ChartError(
            error="MCP_PNG_PREVIEW_TIMEOUT_SECONDS must be a positive, finite number.",
            error_type="ConfigurationError",
        )
    if (denied := png_capture.admission.acquire(user_id)) is not None:
        return denied.error
    handle = png_capture.CaptureHandle()

    def render() -> PNGPreview | ChartError:
        from superset import is_feature_enabled
        from superset.mcp_service.auth import _mcp_tool_call_context
        from superset.utils.core import override_user
        from superset.utils.screenshots import (
            PNG_MAGIC_BYTES,
            validate_screenshot_image,
        )
        from superset.utils.urls import get_url_path
        from superset.utils.webdriver import WebDriverPlaywright

        # Resolve ORM objects in a fresh context; neither the request session nor
        # Flask's mutable g is shared with the rendering worker.
        with _mcp_tool_call_context():
            user = security_manager.get_user_by_id(user_id)
            if user is None or not user.is_active:
                return ChartError(
                    error="Authentication required", error_type="Forbidden"
                )
            with override_user(user):
                chart = find_chart_by_identifier(chart_id)
                if chart is None:
                    return ChartError(error="Chart not found", error_type="NotFound")
                security_manager.raise_for_access(chart=chart)
                if is_feature_enabled(
                    "GRANULAR_EXPORT_CONTROLS"
                ) and not security_manager.can_access("can_export_image", "Superset"):
                    return ChartError(
                        error="Image export is not permitted", error_type="Forbidden"
                    )
                url = get_url_path(
                    "Superset.slice", slice_id=chart_id, standalone="true"
                )
                manager = png_capture.TrackedBrowserManager(handle)
                try:
                    driver = WebDriverPlaywright(
                        "",
                        (width, height),
                        require_complete_capture=True,
                        browser_manager=manager,
                    )
                    image = driver.get_screenshot(url, "chart-container", user=user)
                    if (
                        image is None
                        or not image.startswith(PNG_MAGIC_BYTES)
                        or validate_screenshot_image(image)
                    ):
                        return ChartError(
                            error="Chart rendering failed", error_type="RenderError"
                        )
                    with Image.open(BytesIO(image)) as rendered:
                        image_width, image_height = rendered.size
                    return PNGPreview(
                        data=base64.b64encode(image).decode("ascii"),
                        width=image_width,
                        height=image_height,
                    )
                finally:
                    manager._cleanup()

    return await _run_png_render(
        render,
        handle=handle,
        timeout=timeout,
        on_done=lambda: png_capture.admission.release(user_id),
    )


async def _get_chart_preview_internal(  # noqa: C901
    request: GetChartPreviewRequest,
    ctx: Context,
) -> ChartPreview | ChartError:
    """
    Get a preview of a chart in the requested format.

    This tool can return text previews for direct LLM responses, Explore URLs
    for interactive inspection, tabular data, or Vega-Lite specifications.

    Supports lookup by:
    - Numeric ID (e.g., 123)
    - UUID string (e.g., "a1b2c3d4-e5f6-7890-abcd-ef1234567890")

    Returns a ChartPreview in the requested format or ChartError on error.
    """
    try:
        await ctx.report_progress(1, 3, "Looking up chart")

        with event_logger.log_context(action="mcp.get_chart_preview.chart_lookup"):
            chart: Any = None

            # Handle unsaved chart (form_data_key only, no identifier)
            if not request.identifier and request.form_data_key:
                with event_logger.log_context(
                    action="mcp.get_chart_preview.unsaved_chart_from_cache"
                ):
                    await ctx.info(
                        "No chart identifier - creating transient chart from "
                        "form_data_key=%s" % (request.form_data_key,)
                    )
                    from superset.commands.explore.form_data.get import (
                        GetFormDataCommand,
                    )
                    from superset.commands.explore.form_data.parameters import (
                        CommandParameters,
                    )
                    from superset.utils import json as utils_json

                    try:
                        cmd_params = CommandParameters(key=request.form_data_key)
                        form_data_json = GetFormDataCommand(cmd_params).run()
                        if form_data_json:
                            form_data = utils_json.loads(form_data_json)

                            class TransientChartFromKey:
                                def __init__(self, fd: dict[str, Any]):
                                    self.id = 0
                                    self.slice_name = "Unsaved Chart Preview"
                                    self.viz_type = fd.get("viz_type", "table")
                                    ds = fd.get("datasource", "")
                                    parts = str(ds).split("__") if ds else []
                                    self.datasource_id = (
                                        int(parts[0])
                                        if len(parts) == 2
                                        else fd.get("datasource_id")
                                    )
                                    self.datasource_type = (
                                        parts[1]
                                        if len(parts) == 2
                                        else fd.get("datasource_type", "table")
                                    )
                                    self.params = utils_json.dumps(fd)
                                    self.form_data = fd
                                    self.uuid = None

                            chart = TransientChartFromKey(form_data)
                    except (
                        CommandException,
                        ValueError,
                        KeyError,
                        AttributeError,
                        TypeError,
                    ) as e:
                        logger.warning(
                            "Failed to get form data for key %s: %s",
                            request.form_data_key,
                            e,
                        )
                        return ChartError(
                            error="No cached chart data found for form_data_key. "
                            "The cache may have expired.",
                            error_type="NotFound",
                        )

            else:
                await ctx.debug(
                    "Looking up chart: identifier=%s" % (request.identifier,)
                )
                if request.identifier is None:
                    return ChartError(
                        error="Chart identifier is required",
                        error_type="ValidationError",
                    )
                chart = find_chart_by_identifier(request.identifier)

                # Eagerly refresh all attributes while the session is still
                # active.  SQLAlchemy expires object attributes after any
                # commit; if a downstream operation commits before the strategy
                # classes access chart attributes, a DetachedInstanceError will
                # be raised.  Calling refresh() here ensures all column values
                # are loaded into the object's __dict__ upfront.
                if chart is not None:
                    db.session.refresh(chart)

                # If not found and looks like a form_data_key, try transient
                if (
                    not chart
                    and isinstance(request.identifier, str)
                    and len(request.identifier) > 8
                ):
                    # This might be a form_data_key
                    from superset.commands.explore.form_data.get import (
                        GetFormDataCommand,
                    )
                    from superset.commands.explore.form_data.parameters import (
                        CommandParameters,
                    )

                    try:
                        cmd_params = CommandParameters(key=request.identifier)
                        cmd = GetFormDataCommand(cmd_params)
                        form_data_json = cmd.run()
                        if form_data_json:
                            from superset.utils import json as utils_json

                            form_data = utils_json.loads(form_data_json)

                            class TransientChart:
                                def __init__(self, form_data: dict[str, Any]):
                                    self.id = 0
                                    self.slice_name = "Unsaved Chart Preview"
                                    self.viz_type = form_data.get("viz_type", "table")
                                    self.datasource_id = None
                                    self.datasource_type = "table"
                                    self.params = utils_json.dumps(form_data)
                                    self.form_data = form_data
                                    self.uuid = None

                            chart = TransientChart(form_data)
                    except (
                        CommandException,
                        ValueError,
                        KeyError,
                        AttributeError,
                        TypeError,
                    ) as e:
                        # Form data key not found or invalid
                        logger.debug(
                            "Failed to get form data for key %s: %s",
                            request.identifier,
                            e,
                        )

        if not chart:
            await ctx.warning("Chart not found: identifier=%s" % (request.identifier,))
            is_form_data_key = (
                isinstance(request.identifier, str)
                and len(request.identifier) > 8
                and not request.identifier.isdigit()
            )
            if is_form_data_key:
                recovery = (
                    "If using a form_data_key, it may have expired — "
                    "use generate_explore_link to get a fresh key, "
                    "or use list_charts to find a saved chart by ID."
                )
            else:
                recovery = "Use list_charts to get valid chart IDs."
            display_id = str(request.identifier)[:200]
            return ChartError(
                error=f"No chart found with identifier: {display_id}. {recovery}",
                error_type="NotFound",
            )

        await ctx.info(
            "Chart found successfully: chart_id=%s, chart_name=%s, viz_type=%s"
            % (
                getattr(chart, "id", None),
                getattr(chart, "slice_name", None),
                getattr(chart, "viz_type", None),
            )
        )

        # Log all chart attributes for debugging
        logger.info(
            "Chart object type: %s, id value: %s, id type: %s",
            type(chart).__name__,
            getattr(chart, "id", "NO_ID"),
            type(getattr(chart, "id", None)),
        )
        logger.info("Generating preview for chart %s", getattr(chart, "id", "NO_ID"))
        logger.info("Chart datasource_id: %s", getattr(chart, "datasource_id", "NONE"))

        # Transient charts have a falsy id of 0, so skip the pre-check for them.
        # Table guests keep the existence check but skip RBAC (dashboard-authorized).
        if getattr(chart, "id", None):
            if chart.datasource_type == DatasourceType.SEMANTIC_VIEW.value:
                # Semantic IDs must not inherit a colliding table's access result.
                if resolve_semantic_view(chart.datasource_id) is None:
                    return ChartError(
                        error=view_not_found_error(chart.datasource_id).message,
                        error_type="DatasetNotAccessible",
                    )
            else:
                validation_result: DatasetValidationResult = validate_chart_dataset(
                    chart.datasource_id, check_access=not guest_scope.is_guest_read()
                )
                if not validation_result.is_valid:
                    await ctx.warning(
                        "Chart found but dataset is not accessible: %s"
                        % (validation_result.error,)
                    )
                    return ChartError(
                        error=validation_result.error
                        or "Chart's dataset is not accessible. Dataset may be deleted.",
                        error_type="DatasetNotAccessible",
                    )
                # Log any warnings (e.g., virtual dataset warnings)
                warning: str
                for warning in validation_result.warnings:
                    await ctx.warning("Dataset warning: %s" % (warning,))

        # Unsaved charts already loaded their cached state above. For saved
        # charts, apply cached edits only when they load successfully.
        if request.form_data_key and getattr(chart, "id", None):
            with event_logger.log_context(
                action="mcp.get_chart_preview.unsaved_state_override"
            ):
                await ctx.info(
                    "Retrieving unsaved chart state from cache: form_data_key=%s"
                    % (request.form_data_key,)
                )
                from superset.commands.explore.form_data.get import (
                    GetFormDataCommand,
                )
                from superset.commands.explore.form_data.parameters import (
                    CommandParameters,
                )

                try:
                    cmd_params = CommandParameters(key=request.form_data_key)
                    cached_form_data = GetFormDataCommand(cmd_params).run()
                    if cached_form_data:
                        from superset.utils import json as utils_json

                        parsed = utils_json.loads(cached_form_data)
                        if not isinstance(parsed, dict):
                            raise ValueError("Cached form data must be an object")
                        chart.params = cached_form_data
                        if "viz_type" in parsed:
                            chart.viz_type = parsed["viz_type"]
                        await ctx.info(
                            "Chart params overridden with unsaved state from cache"
                        )
                    else:
                        request = request.model_copy(update={"form_data_key": None})
                        await ctx.warning(
                            "form_data_key provided but no cached data found. "
                            "The cache may have expired. Using saved chart "
                            "configuration."
                        )
                except (CommandException, ValueError, KeyError) as e:
                    request = request.model_copy(update={"form_data_key": None})
                    await report_tool_error(
                        ctx,
                        "Failed to retrieve cached form_data; using saved chart "
                        "configuration",
                        e,
                        level="warning",
                        identifier=request.identifier,
                    )

        import time

        start_time = time.time()

        await ctx.report_progress(2, 3, f"Generating {request.format} preview")
        await ctx.debug(
            "Preview generation parameters: chart_id=%s, viz_type=%s, "
            "datasource_id=%s, width=%s, height=%s"
            % (
                chart.id,
                chart.viz_type,
                chart.datasource_id,
                request.width,
                request.height,
            )
        )

        # Handle different preview formats using strategy pattern
        with event_logger.log_context(
            action="mcp.get_chart_preview.preview_generation"
        ):
            generator = PreviewFormatGenerator(chart, request)
            content = (
                await _generate_png_preview(chart.id, request)
                if request.format == "png"
                else generator.generate()
            )

        if isinstance(content, ChartError):
            await ctx.error(
                "Preview generation failed: chart_id=%s, format=%s, error=%s, "
                "error_type=%s"
                % (
                    chart.id,
                    request.format,
                    content.error,
                    content.error_type,
                )
            )
            return content

        await ctx.report_progress(3, 3, "Building response")

        with event_logger.log_context(action="mcp.get_chart_preview.metadata"):
            execution_time = int((time.time() - start_time) * 1000)
            performance = PerformanceMetadata(
                query_duration_ms=execution_time,
                cache_status="miss",
                optimization_suggestions=[],
            )

            accessibility = AccessibilityMetadata(
                color_blind_safe=True,
                alt_text=f"Preview of {chart.slice_name or f'Chart {chart.id}'}",
                high_contrast_available=False,
            )

        await ctx.debug(
            "Preview generation completed: execution_time_ms=%s, content_type=%s"
            % (
                execution_time,
                type(content).__name__,
            )
        )

        # Create backward-compatible response with enhanced metadata
        result = ChartPreview(
            chart_id=chart.id,
            chart_name=chart.slice_name or f"Chart {chart.id}",
            chart_type=chart.viz_type or "unknown",
            explore_url=_preview_explore_url(chart, request),
            form_data_key=_preview_form_data_key(chart, request),
            content=content,
            chart_description=_build_chart_description(chart),
            accessibility=accessibility,
            performance=performance,
            filter_status=generator.filter_status,
        )

        return result

    except SQLAlchemyError as e:
        # Catch DetachedInstanceError and other SQLAlchemy errors that can
        # surface when the ORM session expires or commits mid-request.
        await report_tool_error(
            ctx,
            "Database session error while generating chart preview",
            e,
            identifier=request.identifier,
        )
        return ChartError(
            error="Database session error while generating chart preview. "
            "Please retry the request.",
            error_type="InternalError",
        )
    except (
        CommandException,
        SupersetException,
        ValueError,
        KeyError,
        AttributeError,
        TypeError,
    ) as e:
        await report_tool_error(
            ctx,
            "Failed to get chart preview",
            e,
            identifier=request.identifier,
            format=request.format,
        )
        return internal_error_response(
            ChartError,
            "Failed to get chart preview",
            e,
            log=False,
            error_type="InternalError",
        )


@tool(
    tags=["data"],
    class_permission_name="Chart",
    annotations=ToolAnnotations(
        title="Get chart preview",
        readOnlyHint=True,
        destructiveHint=False,
        openWorldHint=False,
    ),
)
@limit_path("mcp")
async def get_chart_preview(
    request: GetChartPreviewRequest, ctx: Context
) -> ChartPreview | ChartError:
    """Get chart preview by ID or UUID.

    Returns preview URL or formatted content (ascii, table, vega_lite, png).

    PNG renders saved charts as the calling non-guest user; unsaved state and
    extra filters are unsupported. It may be disabled, rate limited or busy
    (error types Disabled, RateLimited, ServerBusy): use another format then.

    Pass extra_form_data (e.g. a dashboard's active native filters) to render
    the preview over the filtered data rather than the full dataset.

    When format includes 'url', the returned preview_url uses the same scheme
    as the configured instance URL (HTTPS in production/staging, HTTP in local
    development).
    """
    await ctx.info(
        "Starting chart preview generation: identifier=%s, format=%s, width=%s, "
        "height=%s"
        % (
            request.identifier,
            request.format,
            request.width,
            request.height,
        )
    )
    await ctx.debug(
        "Cache control settings: use_cache=%s, force_refresh=%s, cache_timeout=%s"
        % (
            request.use_cache,
            request.force_refresh,
            request.cache_timeout,
        )
    )

    try:
        result = await _get_chart_preview_internal(request, ctx)

        if isinstance(result, ChartPreview):
            await ctx.info(
                "Chart preview generated successfully: chart_id=%s, format=%s, "
                "has_preview_url=%s"
                % (
                    getattr(result, "chart_id", None),
                    getattr(result.content, "type", None),
                    bool(getattr(result, "preview_url", None)),
                )
            )
        else:
            await ctx.warning(
                "Chart preview generation failed: error_type=%s, error=%s"
                % (result.error_type, result.error)
            )

        return _finalize_response(result)
    except OAuth2RedirectError as ex:
        await ctx.warning(
            "Chart preview requires OAuth authentication: identifier=%s"
            % request.identifier
        )
        return _finalize_response(
            ChartError(
                error=build_oauth2_redirect_message(ex),
                error_type="OAUTH2_REDIRECT",
            )
        )
    except OAuth2Error:
        await ctx.error(
            "OAuth2 configuration error: identifier=%s" % request.identifier
        )
        return _finalize_response(
            ChartError(
                error=OAUTH2_CONFIG_ERROR_MESSAGE,
                error_type="OAUTH2_REDIRECT_ERROR",
            )
        )
    except (
        SupersetException,
        CommandException,
        SQLAlchemyError,
        KeyError,
        ValueError,
        TypeError,
        AttributeError,
    ) as e:
        await report_tool_error(
            ctx,
            "Failed to generate chart preview",
            e,
            identifier=request.identifier,
        )
        return _finalize_response(
            internal_error_response(
                ChartError,
                "Failed to generate chart preview",
                e,
                log=False,
                error_type="InternalError",
            )
        )
