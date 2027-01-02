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
Shared chart utilities for MCP tools

This module contains shared logic for chart configuration mapping and explore link
generation that can be used by both generate_chart and generate_explore_link tools.
"""

import logging
import math
from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from typing import Any, cast, TYPE_CHECKING

from pydantic import TypeAdapter, ValidationError
from sqlalchemy.exc import SQLAlchemyError

if TYPE_CHECKING:
    from superset.connectors.sqla.models import SqlaTable
    from superset.semantic_layers.models import SemanticView

from superset.constants import NO_TIME_RANGE, TimeGrain
from superset.daos.exceptions import DatasourceNotFound, DatasourceValueIsIncorrect
from superset.exceptions import SupersetSecurityException
from superset.mcp_service.chart.schemas import (
    _get_known_fields,
    BigNumberChartConfig,
    BoxPlotChartConfig,
    BubbleChartConfig,
    BulletChartConfig,
    ChartCapabilities,
    ChartConfig,
    ChartSemantics,
    ColumnRef,
    CurrencyFormat,
    FilterConfig,
    FunnelChartConfig,
    GanttChartConfig,
    GaugeChartConfig,
    HandlebarsChartConfig,
    HeatmapChartConfig,
    HistogramChartConfig,
    MCP_DASHBOARD_TIME_FILTER_SUBJECT,
    MixedTimeseriesChartConfig,
    PieChartConfig,
    PivotTableChartConfig,
    RadarChartConfig,
    resolve_bullet_order_target,
    SankeyChartConfig,
    SortByConfig,
    SunburstChartConfig,
    TableChartConfig,
    TreemapChartConfig,
    TreemapChartUpdateConfig,
    WaterfallChartConfig,
    XYChartConfig,
)
from superset.mcp_service.chart.validation.dataset_validator import (
    is_dataset_column_temporal,
    resolve_exact_first_casefold,
)
from superset.mcp_service.common.error_schemas import DatasetContext
from superset.mcp_service.utils.response_utils import humanize_identifier
from superset.mcp_service.utils.tool_errors import (
    log_tool_exception,
    tool_error_message,
)
from superset.mcp_service.utils.url_utils import get_superset_base_url
from superset.utils import json
from superset.utils.core import DatasourceType, FilterOperator, remove_duplicates
from superset.utils.hashing import md5_non_security

logger = logging.getLogger(__name__)


def _orm_column_name(candidate: Any) -> str:
    """Return an ORM dataset column's name for exact-first resolution."""
    return str(candidate.column_name)


@dataclass
class DatasetValidationResult:
    """Result of dataset accessibility validation."""

    is_valid: bool
    dataset_id: int | str | None
    dataset_name: str | None
    warnings: list[str]
    error: str | None = None


def validate_chart_semantic_view(
    datasource_id: int | None,
    check_access: bool = True,
) -> DatasetValidationResult:
    """Resolve and authorize a saved semantic source before ordinary chart reads.

    With ``check_access=False`` (embedded guests) only existence is checked: a
    guest is authorized later by the dashboard-scoped query check, which also
    refuses guest row-level security on semantic views. Callers passing False
    must run that check (``ChartDataCommand.validate()``) before executing.
    """
    # Avoid app-init regression: DatasourceDAO imports Database encrypted columns.
    from superset.daos.datasource import DatasourceDAO

    if datasource_id is not None:
        try:
            view: SemanticView = cast(
                "SemanticView",
                DatasourceDAO.get_datasource(
                    DatasourceType.SEMANTIC_VIEW, datasource_id
                ),
            )
            if check_access:
                view.raise_for_access()
            return DatasetValidationResult(True, datasource_id, view.name, [])
        except (
            DatasourceNotFound,
            DatasourceValueIsIncorrect,
            SupersetSecurityException,
        ):
            pass
    return DatasetValidationResult(
        False,
        datasource_id,
        None,
        [],
        error="Semantic view not found or not accessible.",
    )


def validate_chart_dataset(
    datasource_id: int | None,
    check_access: bool = True,
) -> DatasetValidationResult:
    """
    Validate that a chart's dataset exists and is accessible.

    This shared utility should be called by MCP tools after creating or retrieving
    charts to detect issues like missing or deleted datasets early.

    Takes the datasource id rather than the chart so that callers holding an ORM
    instance read it while that instance is attached; reading it here can raise
    ``DetachedInstanceError`` when a concurrent request has torn down the session.

    Args:
        datasource_id: The chart's ``datasource_id``, or None if it has none
        check_access: Whether to also check user permissions (default True)

    Returns:
        DatasetValidationResult with validation status and any warnings
    """
    from superset.daos.dataset import DatasetDAO
    from superset.mcp_service.auth import has_dataset_access

    warnings: list[str] = []

    # Check if chart has a datasource reference
    if datasource_id is None:
        return DatasetValidationResult(
            is_valid=False,
            dataset_id=None,
            dataset_name=None,
            warnings=[],
            error="Chart has no dataset reference (datasource_id is None)",
        )

    # Skip the DatasourceFilter base filter when not checking access, so the
    # lookup is a true existence check (it otherwise denies a guest outright).
    try:
        dataset = DatasetDAO.find_by_id(
            datasource_id, skip_base_filter=not check_access
        )

        if dataset is None:
            return DatasetValidationResult(
                is_valid=False,
                dataset_id=datasource_id,
                dataset_name=None,
                warnings=[],
                error=(
                    f"Dataset (ID: {datasource_id}) has been deleted or does not "
                    f"exist. The chart will not render correctly. "
                    f"Consider updating the chart to use a different dataset."
                ),
            )

        dataset_name = getattr(dataset, "table_name", None) or getattr(
            dataset, "name", None
        )

        # Check if it's a virtual dataset (SQL Lab query)
        is_virtual = bool(getattr(dataset, "sql", None))
        if is_virtual:
            warnings.append(
                f"This chart uses a virtual dataset (SQL-based). "
                f"If the dataset '{dataset_name}' is deleted, this chart will break."
            )

        # Check access permissions if requested
        if check_access and not has_dataset_access(dataset):
            return DatasetValidationResult(
                is_valid=False,
                dataset_id=datasource_id,
                dataset_name=dataset_name,
                warnings=warnings,
                error=(
                    f"Access denied to dataset '{dataset_name}' (ID: {datasource_id}). "
                    f"You do not have permission to view this dataset."
                ),
            )

        return DatasetValidationResult(
            is_valid=True,
            dataset_id=datasource_id,
            dataset_name=dataset_name,
            warnings=warnings,
            error=None,
        )

    except (AttributeError, ValueError, RuntimeError, SQLAlchemyError) as e:
        summary = f"Error validating dataset (ID: {datasource_id})"
        log_tool_exception(summary, e, dataset_id=datasource_id)
        return DatasetValidationResult(
            is_valid=False,
            dataset_id=datasource_id,
            dataset_name=None,
            warnings=[],
            error=tool_error_message(summary, e),
        )


def _basic_explore_url(
    base_url: str, datasource_type: str, datasource_id: int | str
) -> str:
    """Plain Explore URL for a datasource, used when no form_data can be stored."""
    return (
        f"{base_url}/explore/?datasource_type={datasource_type}"
        f"&datasource_id={datasource_id}"
    )


def generate_explore_link(
    dataset_id: int | str,
    form_data: dict[str, Any],
    prefer_permalink: bool = True,
    datasource_type: str = "table",
) -> str:
    """Generate an explore link for the given dataset and form data.

    Prefers a durable explore permalink (DB-backed key-value store, does not
    expire) over an ephemeral form_data_key (Redis cache, expires in ~24h).
    Falls back to the form_data_key approach if permalink creation fails, then
    to a plain dataset URL as a last resort.

    Set ``prefer_permalink=False`` for callers that depend on a ``form_data_key``
    in the returned URL (e.g. preview flows that extract and re-cache the key);
    this skips the permalink path and returns an ``/explore/?form_data_key=...``
    URL directly.
    """
    from superset.commands.exceptions import CommandException
    from superset.commands.explore.form_data.parameters import CommandParameters
    from superset.commands.explore.permalink.create import CreateExplorePermalinkCommand
    from superset.daos.dataset import DatasetDAO
    from superset.exceptions import SupersetException
    from superset.explore.permalink.exceptions import ExplorePermalinkCreateFailedError
    from superset.mcp_service.commands.create_form_data import (
        MCPCreateFormDataCommand,
    )
    from superset.utils.core import DatasourceType

    base_url: str = get_superset_base_url()
    numeric_dataset_id: int | None = None
    dataset: SqlaTable | None = None

    try:
        source_found: bool = False
        if datasource_type == DatasourceType.SEMANTIC_VIEW.value:
            # Non-table Explorables (semantic views) were resolved by the caller
            # through the Explorable registry; only the numeric id is needed here.
            numeric_dataset_id = int(dataset_id)
            source_found = True
        elif datasource_type != DatasourceType.TABLE.value:
            # Preserve other families without treating their IDs as table IDs
            # or creating form state for a source this helper cannot resolve.
            return _basic_explore_url(base_url, datasource_type, dataset_id)
        elif isinstance(dataset_id, int) or (
            isinstance(dataset_id, str) and dataset_id.isdecimal()
        ):
            numeric_dataset_id = (
                int(dataset_id) if isinstance(dataset_id, str) else dataset_id
            )
            dataset = DatasetDAO.find_by_id(numeric_dataset_id)
        else:
            # Try UUID lookup using DAO flexible method
            dataset = DatasetDAO.find_by_id(dataset_id, id_column="uuid")
            if dataset:
                numeric_dataset_id = dataset.id

        if not (source_found or dataset) or numeric_dataset_id is None:
            # Fallback to basic explore URL
            return _basic_explore_url(base_url, datasource_type, dataset_id)

        # Bind operation-owned fields to this unsaved Explore state. The local
        # import avoids the chart_utils -> chart_helpers -> schemas cycle.
        from superset.mcp_service.chart.chart_helpers import (
            canonicalize_operation_form_data,
        )

        form_data_with_datasource = canonicalize_operation_form_data(
            form_data,
            datasource_id=numeric_dataset_id,
            datasource_type=datasource_type,
        )

        # Try durable permalink first (DB-backed key-value store, does not expire).
        # CreateExplorePermalinkCommand wraps its internal failures (encode/create/
        # SQLAlchemy errors) into ExplorePermalinkCreateFailedError, so catch only
        # those expected modes here — letting programming errors (TypeError, etc.)
        # surface instead of being silently masked by the form_data_key fallback.
        # Callers that need a form_data_key URL opt out via prefer_permalink=False.
        if prefer_permalink:
            try:
                state = {"formData": form_data_with_datasource}
                permalink_key = CreateExplorePermalinkCommand(state=state).run()
                return f"{base_url}/explore/p/{permalink_key}/"
            except (
                ExplorePermalinkCreateFailedError,
                SQLAlchemyError,
            ) as permalink_e:
                logger.debug(
                    "Permalink generation failed, falling back to form_data_key: %s",
                    permalink_e,
                )

        # Fall back to ephemeral form_data_key (Redis-backed cache)
        cmd_params = CommandParameters(
            datasource_type=DatasourceType(datasource_type),
            datasource_id=numeric_dataset_id,
            chart_id=0,  # 0 for new charts
            tab_id=None,
            form_data=json.dumps(form_data_with_datasource),
        )
        form_data_key = MCPCreateFormDataCommand(cmd_params).run()
        return f"{base_url}/explore/?form_data_key={form_data_key}"

    except (
        CommandException,
        SupersetException,
        SQLAlchemyError,
    ) as e:
        # Fallback to basic explore URL with numeric ID if available. Only the
        # expected failure modes of dataset lookup / form_data creation are caught
        # here; programming errors propagate to the tool handler so they aren't
        # silently masked behind a fallback URL.
        logger.debug("Explore link generation fallback due to: %s", e)
        if numeric_dataset_id is not None:
            return _basic_explore_url(base_url, datasource_type, numeric_dataset_id)
        return _basic_explore_url(base_url, datasource_type, dataset_id)


def _find_dataset_by_id_or_uuid(dataset_id: int | str | None) -> "SqlaTable | None":
    """Look up a dataset by numeric ID or UUID string.

    Shared by callers that resolve a dataset from the ``dataset_id | str | None``
    shape accepted throughout this module; each caller decides its own behavior
    for a missing dataset_id or dataset (raise vs. default vs. None).

    Delegates to ``DatasetDAO.find_by_id_or_uuid`` (also used by the dataset
    API) instead of reimplementing the id/uuid dispatch here.
    """
    if not dataset_id:
        return None
    from superset.daos.dataset import DatasetDAO  # avoid circular import

    return DatasetDAO.find_by_id_or_uuid(str(dataset_id))


def is_column_truly_temporal(
    column_name: str,
    dataset_id: int | str | None,
    dataset: "SqlaTable | None" = None,
    temporal_columns: set[str] | None = None,
) -> bool:
    """
    Check if a column is truly temporal, mirroring TableColumn.is_temporal
    using the shared dataset temporal predicate.

    Args:
        column_name: Name of the column to check
        dataset_id: Dataset ID to look up column metadata
        dataset: Optional pre-fetched dataset, reused as-is to avoid a
            redundant DAO lookup when the caller already resolved it.
        temporal_columns: Published temporal column names from an authorized
            semantic view. An empty set means no columns are temporal.

    Returns:
        True if the column should be treated as temporal, False otherwise
    """

    if temporal_columns is not None:
        return column_name.lower() in {name.lower() for name in temporal_columns}

    if not dataset_id and dataset is None:
        return True  # Default to temporal if we can't check (backward compatible)

    try:
        if dataset is None:
            dataset = _find_dataset_by_id_or_uuid(dataset_id)

        if not dataset:
            return True  # Default to temporal if dataset not found

        column, ambiguous_matches = resolve_exact_first_casefold(
            column_name,
            dataset.columns,
            _orm_column_name,
        )
        if ambiguous_matches:
            logger.warning(
                "Ambiguous temporal column reference %r in dataset %s: %s",
                column_name,
                dataset_id,
                ", ".join(repr(name) for name in ambiguous_matches),
            )
            return False
        if column is not None:
            db_engine_spec = dataset.database.db_engine_spec
            return is_dataset_column_temporal(column, column_name, db_engine_spec)

        return True  # Default if column not found

    except (ValueError, AttributeError) as e:
        logger.warning(
            "Error checking column type for '%s' in dataset %s: %s",
            column_name,
            dataset_id,
            e,
        )
        return True  # Default to temporal on error (backward compatible)


def map_config_to_form_data(
    config: ChartConfig,
    dataset_id: int | str | None = None,
    *,
    include_disabled: bool = False,
    temporal_columns: set[str] | None = None,
) -> dict[str, Any]:
    """Map chart config to Superset form_data via the plugin registry.

    The previous per-chart-type if/elif chain has been replaced by a
    single registry lookup. Cross-field constraints (e.g. BigNumber trendline
    temporal check) are now owned by each plugin's post_map_validate() method
    rather than being baked into this dispatcher.
    """
    # Local import: plugins call map_*_config from their to_form_data() methods,
    # so chart_utils is loaded before plugins finish registering. A top-level
    # import of registry here would trigger plugin loading mid-import = cycle.
    from superset.mcp_service.chart.registry import get_registry

    chart_type = getattr(config, "chart_type", None)
    plugin = (
        get_registry().get(chart_type, include_disabled=include_disabled)
        if chart_type
        else None
    )

    if plugin is None:
        if chart_type is None:
            raise ValueError(f"Unsupported config type: {type(config)}")
        raise ValueError(
            f"Unsupported config type: {type(config)} (chart_type={chart_type!r})"
        )

    form_data = plugin.to_form_data(config, dataset_id=dataset_id)

    # A semantic target has authoritative temporal metadata but no dataset ID.
    # Let the owning plugin adjust any fallback fields it mapped.
    if temporal_columns is not None:
        plugin.apply_temporal_columns(config, form_data, temporal_columns)

    # Run post-map validation (e.g. BigNumber trendline temporal type check).
    # Raise ValueError to preserve backward-compatible error handling in callers.
    # Include details and suggestions so callers logging str(e) surface actionable
    # context (e.g. BigNumber trendline guidance) rather than just the headline.
    error = plugin.post_map_validate(config, form_data, dataset_id=dataset_id)
    if error is not None:
        parts = [error.message]
        if error.details:
            parts.append(error.details)
        if error.suggestions:
            parts.append("Suggestions: " + "; ".join(error.suggestions))
        raise ValueError(" ".join(parts))

    _bind_dashboard_time_range_filter(
        form_data, config, dataset_id, temporal_columns=temporal_columns
    )
    if plugin.binds_time_range_to_temporal_filter:
        _apply_time_range_to_bound_filter(form_data, config)
    return form_data


def _apply_time_range_to_bound_filter(
    form_data: dict[str, Any], config: ChartConfig
) -> None:
    """Set an explicit ``time_range`` on the generated dashboard time binding.

    Charts whose frontend reads time only through adhoc filters (for example
    Bullet) would otherwise ignore an explicit range once the binding falls
    back to the dataset's main temporal column.
    """
    if "time_range" not in getattr(config, "model_fields_set", set()):
        return
    subject = form_data.get(MCP_DASHBOARD_TIME_FILTER_SUBJECT)
    if not isinstance(subject, str) or not subject:
        return
    comparator = getattr(config, "time_range", None) or NO_TIME_RANGE
    for filter_ in form_data.get("adhoc_filters") or []:
        if (
            isinstance(filter_, dict)
            and filter_.get("operator") == FilterOperator.TEMPORAL_RANGE.value
            and filter_.get("subject") == subject
            and filter_.get("comparator") == NO_TIME_RANGE
        ):
            filter_["comparator"] = comparator
            break


def _add_adhoc_filters(
    form_data: dict[str, Any], filters: Sequence[FilterConfig] | None
) -> None:
    """Add adhoc filters to form_data if any are specified."""
    if filters:
        form_data["adhoc_filters"] = [
            {
                "clause": filter_config.clause,
                "expressionType": "SIMPLE",
                "subject": filter_config.column,
                "operator": map_filter_operator(filter_config.op),
                "comparator": filter_config.value,
            }
            for filter_config in filters
            if filter_config is not None
        ]


def adhoc_filters_to_query_filters(
    adhoc_filters: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Convert adhoc filter format to QueryObject filter format.

    Adhoc filters use ``{subject, operator, comparator}`` keys while
    ``QueryContextFactory`` expects ``{col, op, val}`` (QueryObjectFilterClause).
    Delegates to the shared builder so the MCP and dashboard-export paths stay in
    sync (single source of truth).
    """
    from superset.common.form_data_query_context import (
        adhoc_filters_to_query_filters as _shared,
    )

    return _shared(adhoc_filters)


def _add_table_sort(form_data: dict[str, Any], config: TableChartConfig) -> None:
    """Write ``sort_by`` to the control the table's query mode reads."""
    # The frontend reads ``order_by_cols`` in raw mode only. In aggregate mode it
    # ranks by ``timeseries_limit_metric``, or else by the first metric.
    if aggregate_sort := config.resolve_aggregate_sort():
        sort_metric, ascending = aggregate_sort
        form_data["timeseries_limit_metric"] = create_metric_object(sort_metric)
        form_data["order_desc"] = not ascending
    elif config.sort_by:
        form_data["order_by_cols"] = [
            json.dumps(
                [entry.column, entry.ascending]
                if isinstance(entry, SortByConfig)
                else [entry, False]
            )
            for entry in config.sort_by
        ]


def map_table_config(config: TableChartConfig) -> dict[str, Any]:
    """Map table chart config to form_data with defensive validation."""
    # Early validation to prevent empty charts
    if not config.columns:
        raise ValueError("Table chart must have at least one column")

    # Use the viz_type from config (defaults to "table", can be "ag-grid-table")
    form_data: dict[str, Any] = {
        "viz_type": config.viz_type,
    }

    # When query_mode is explicitly set to "raw", force raw mode for all columns.
    # Aggregate settings on individual columns are ignored in this case.
    if config.query_mode == "raw":
        column_names = [col.name for col in config.columns]
        form_data.update(
            {
                "all_columns": column_names,
                "columns": column_names,
                "query_mode": "raw",
                "include_time": False,
                "order_desc": True,
            }
        )
    else:
        # Auto-detect or explicit "aggregate": separate columns with aggregates
        # from raw columns and build the appropriate form_data.
        raw_columns = []
        aggregated_metrics = []

        for col in config.columns:
            if col.is_metric:
                # Saved metric or column with aggregation - treat as metric
                aggregated_metrics.append(create_metric_object(col))
            else:
                # No aggregation - treat as raw column
                raw_columns.append(col.name)

        # Final validation - ensure we have some data to display
        if not raw_columns and not aggregated_metrics:
            raise ValueError(
                "Table chart configuration resulted in no displayable columns"
            )

        # Handle raw columns (no aggregation)
        if raw_columns and not aggregated_metrics:
            # Pure raw columns - show individual rows
            # Include both "all_columns" (Superset table viz) and "columns"
            # (QueryContextFactory validation) to avoid "Empty query?" errors
            form_data.update(
                {
                    "all_columns": raw_columns,
                    "columns": raw_columns,
                    "query_mode": "raw",
                    "include_time": False,
                    "order_desc": True,
                }
            )

        # Handle aggregated columns only
        elif aggregated_metrics and not raw_columns:
            # Pure aggregation - show totals
            form_data.update(
                {
                    "metrics": aggregated_metrics,
                    "query_mode": "aggregate",
                }
            )

        # Handle mixed columns (raw + aggregated)
        else:
            # Mixed mode - group by raw columns, aggregate metrics
            form_data.update(
                {
                    "all_columns": raw_columns,
                    "metrics": aggregated_metrics,
                    "groupby": raw_columns,
                    "query_mode": "aggregate",
                }
            )

    _add_adhoc_filters(form_data, config.filters)

    _add_table_sort(form_data, config)

    form_data["row_limit"] = config.row_limit
    add_color_scheme(form_data, config.color_scheme)
    if config.column_config is not None:
        form_data["column_config"] = {
            label: column.to_form_data()
            for label, column in config.column_config.items()
        }

    return form_data


def merge_table_column_config(
    existing_form_data: Mapping[str, Any], new_form_data: dict[str, Any]
) -> None:
    """Merge MCP table formatting without discarding UI-only settings.

    An omitted ``column_config`` preserves the saved value, an explicit empty
    mapping clears it, and a non-empty mapping updates only the supplied labels
    and properties. The nested merge is important because the Superset UI stores
    additional column settings that the MCP schema does not expose.
    """
    table_viz_types = {"table", "ag-grid-table"}
    if (
        existing_form_data.get("viz_type") not in table_viz_types
        or new_form_data.get("viz_type") not in table_viz_types
    ):
        return

    if "column_config" not in new_form_data:
        if "column_config" in existing_form_data:
            new_form_data["column_config"] = existing_form_data["column_config"]
        return

    new_column_config = new_form_data["column_config"]
    if not isinstance(new_column_config, dict) or not new_column_config:
        return

    existing_column_config = existing_form_data.get("column_config")
    if not isinstance(existing_column_config, dict):
        return

    merged_column_config = dict(existing_column_config)
    for label, settings in new_column_config.items():
        existing_settings = existing_column_config.get(label)
        if isinstance(existing_settings, dict) and isinstance(settings, dict):
            merged_column_config[label] = {**existing_settings, **settings}
        else:
            merged_column_config[label] = settings
    new_form_data["column_config"] = merged_column_config


def merge_interactive_pivot_ui_config(
    existing_form_data: Mapping[str, Any], new_form_data: dict[str, Any]
) -> None:
    """Preserve UI-managed Interactive Pivot config during MCP replacement.

    Rows, columns, and metric aggregation are declarative MCP fields, so their
    three state sections come from ``new_form_data``. Other state sections
    (column sizing/order, filters, sorting, and pagination) are managed by the
    grid UI and survive an update. Formatting controls that MCP cannot express
    also survive rather than being erased by an unrelated config change.
    """
    viz_type = "ag-grid-pivot-table"
    if (
        existing_form_data.get("viz_type") != viz_type
        or new_form_data.get("viz_type") != viz_type
    ):
        return
    for key in ("column_config", "conditional_formatting"):
        if key in existing_form_data and key not in new_form_data:
            new_form_data[key] = existing_form_data[key]

    existing_state = existing_form_data.get("pivot_table_state")
    new_state = new_form_data.get("pivot_table_state")
    if isinstance(existing_state, dict) and isinstance(new_state, dict):
        new_form_data["pivot_table_state"] = {**existing_state, **new_state}


_GANTT_PRESENTATION_KEYS = frozenset(
    {
        "color_scheme",
        "legendMargin",
        "legendOrientation",
        "legendSort",
        "legendType",
        "show_extra_controls",
        "show_legend",
        "subcategories",
        "tooltipTimeFormat",
        "tooltipValuesFormat",
        "x_axis_time_bounds",
        "x_axis_time_format",
        "x_axis_title",
        "x_axis_title_margin",
        "y_axis_title",
        "y_axis_title_margin",
        "zoomable",
    }
)


_GAUGE_FORM_DATA_FIELD_MAP: dict[str, str] = {
    "groupby": "groupby",
    "sort_by_metric": "sort_by_metric",
    "row_limit": "row_limit",
    "min_val": "min_val",
    "max_val": "max_val",
    "color_scheme": "color_scheme",
    "font_size": "font_size",
    "number_format": "number_format",
    "currency_format": "currency_format",
    "value_formatter": "value_formatter",
    "start_angle": "start_angle",
    "end_angle": "end_angle",
    "show_pointer": "show_pointer",
    "animation": "animation",
    "show_axis_tick": "show_axis_tick",
    "show_split_line": "show_split_line",
    "split_number": "split_number",
    "show_progress": "show_progress",
    "overlap": "overlap",
    "round_cap": "round_cap",
    "intervals": "intervals",
    "interval_color_indices": "interval_color_indices",
    "time_range": "time_range",
    "granularity_sqla": "granularity_sqla",
}

_GAUGE_PRESENTATION_FORM_DATA_KEYS = frozenset(
    {
        "min_val",
        "max_val",
        "color_scheme",
        "font_size",
        "number_format",
        "currency_format",
        "value_formatter",
        "start_angle",
        "end_angle",
        "show_pointer",
        "animation",
        "show_axis_tick",
        "show_split_line",
        "split_number",
        "show_progress",
        "overlap",
        "round_cap",
        "intervals",
        "interval_color_indices",
        "interval_colors",
    }
)


def validate_gantt_form_data(
    form_data: Mapping[str, Any],
    dataset_id: int | str | None = None,
    dataset_context: DatasetContext | None = None,
) -> GanttChartConfig | None:
    """Adapt and validate final native Gantt state after presentation merging.

    Update requests are typed before native UI state is preserved, so validating
    only the request can miss conflicts introduced by the merge. When dataset
    metadata is available, run the adapted final state through canonical column
    resolution as well; this catches aliases that resolve to the same physical
    column rather than comparing native strings in isolation.
    """
    if form_data.get("viz_type") != "gantt_chart":
        return None

    from superset.mcp_service.chart.validation.dataset_validator import (
        DatasetValidator,
        GanttSemanticNormalizationError,
    )

    try:
        config = GanttChartConfig.model_validate(dict(form_data))
    except ValidationError as ex:
        reasons = "; ".join(error["msg"] for error in ex.errors()[:3])
        raise GanttSemanticNormalizationError(
            f"Merged Gantt form data is invalid: {reasons}"
        ) from ex

    if dataset_id is None:
        return config
    return DatasetValidator.normalize_column_names(
        config,
        dataset_id,
        dataset_context=dataset_context,
    )


def _preserve_gantt_adhoc_filters(
    new_form_data: dict[str, Any],
    previous_form_data: dict[str, Any],
    config: GanttChartConfig,
) -> None:
    """Reconcile Gantt's single time binding while preserving omitted predicates."""
    previous_filters = previous_form_data.get("adhoc_filters")
    if not isinstance(previous_filters, list) or not previous_filters:
        return

    generated_filters = new_form_data.get("adhoc_filters", [])
    # The marker identifies a temporal subject, not ownership of its current
    # comparator: Explore edits and earlier MCP updates may set an active range
    # on that same subject. Only discard inactive placeholders here; reconcile
    # active predicates below using the fields explicitly supplied by the caller.
    merged_filters = [
        filter_
        for filter_ in previous_filters
        if not (
            isinstance(filter_, dict)
            and filter_.get("operator") == FilterOperator.TEMPORAL_RANGE.value
            and new_form_data.get(MCP_DASHBOARD_TIME_FILTER_SUBJECT)
            and filter_.get("comparator") == NO_TIME_RANGE
            and filter_.get("expressionType") == "SIMPLE"
            and filter_.get("clause") == "WHERE"
        )
    ]
    native_temporal = [
        filter_
        for filter_ in merged_filters
        if isinstance(filter_, dict)
        and filter_.get("operator") == FilterOperator.TEMPORAL_RANGE.value
        and filter_.get("expressionType") == "SIMPLE"
        and filter_.get("clause") == "WHERE"
    ]
    if len(native_temporal) == 1:
        if {"temporal_column", "time_range"} & config.model_fields_set:
            # An explicit temporal update replaces the one native time predicate.
            merged_filters.remove(native_temporal[0])
        else:
            # Keep an Explore-authored range instead of adding a second binding.
            generated_filters = [
                filter_
                for filter_ in generated_filters
                if not (
                    isinstance(filter_, dict)
                    and filter_.get("operator") == FilterOperator.TEMPORAL_RANGE.value
                )
            ]
            # The retained predicate is user-owned, not a generated binding.
            new_form_data.pop(MCP_DASHBOARD_TIME_FILTER_SUBJECT, None)

    for generated_filter in generated_filters:
        if not isinstance(generated_filter, dict):
            if generated_filter not in merged_filters:
                merged_filters.append(generated_filter)
            continue

        # Replace an equivalent cached filter rather than deduplicating it: an
        # unchanged temporal subject can still have a newly supplied comparator.
        merged_filters = [
            previous_filter
            for previous_filter in merged_filters
            if not (
                isinstance(previous_filter, dict)
                and previous_filter.get("clause") == generated_filter.get("clause")
                and previous_filter.get("expressionType")
                == generated_filter.get("expressionType")
                and previous_filter.get("subject") == generated_filter.get("subject")
                and previous_filter.get("operator") == generated_filter.get("operator")
            )
        ]
        merged_filters.append(generated_filter)

    new_form_data["adhoc_filters"] = merged_filters


def merge_gantt_ui_config(
    previous_form_data: Mapping[str, Any], new_form_data: dict[str, Any]
) -> GanttChartConfig | None:
    """Preserve omitted native Gantt presentation and dependent series state.

    ``subcategories`` is only meaningful with ``series``. An omitted pair is
    preserved together, an explicit series replacement keeps an omitted valid
    subcategory setting, and explicit series removal disables subcategories.
    """
    if (
        previous_form_data.get("viz_type") != "gantt_chart"
        or new_form_data.get("viz_type") != "gantt_chart"
    ):
        return None
    series_was_supplied = "series" in new_form_data
    subcategories_was_supplied = "subcategories" in new_form_data

    if not series_was_supplied and "series" in previous_form_data:
        new_form_data["series"] = previous_form_data["series"]

    for key in _GANTT_PRESENTATION_KEYS:
        if key not in new_form_data and key in previous_form_data:
            new_form_data[key] = previous_form_data[key]

    if not new_form_data.get("series") and new_form_data.get("subcategories"):
        # Explicit series removal wins over an omitted or stale presentation
        # value. Persisting subcategories=True without series cannot be rendered
        # coherently by the frontend.
        new_form_data["subcategories"] = False
    elif (
        not series_was_supplied
        and not subcategories_was_supplied
        and not new_form_data.get("series")
    ):
        # Do not carry forward an already-inconsistent native payload.
        new_form_data.pop("subcategories", None)

    # Every caller gets the same post-merge semantic gate. Product paths run
    # this helper again with dataset metadata before query, cache, or persistence
    # so physical aliases are resolved canonically as well.
    return validate_gantt_form_data(new_form_data)


def _without_generated_dashboard_time_filter(
    form_data: dict[str, Any],
) -> list[Any]:
    """Return cached filters without the mapper-owned temporal binding."""
    generated_subject = form_data.get(MCP_DASHBOARD_TIME_FILTER_SUBJECT)
    return [
        filter_
        for filter_ in form_data.get("adhoc_filters") or []
        if not (
            generated_subject
            and isinstance(filter_, dict)
            and filter_.get("operator") == FilterOperator.TEMPORAL_RANGE.value
            and filter_.get("subject") == generated_subject
            and filter_.get("comparator") == NO_TIME_RANGE
            and filter_.get("clause") == "WHERE"
            and filter_.get("expressionType") == "SIMPLE"
        )
    ]


def resolve_treemap_update_config(
    config: ChartConfig | TreemapChartUpdateConfig,
    existing: dict[str, Any],
    *,
    dataset_rebind: bool = False,
) -> ChartConfig:
    """Fill omitted required roles only from an authorized same-dataset Treemap."""
    if not isinstance(config, TreemapChartUpdateConfig) or isinstance(
        config, TreemapChartConfig
    ):
        return config
    values = config.model_dump(exclude_unset=True)
    if existing.get("viz_type") == "treemap_v2" and not dataset_rebind:
        for field in ("groupby", "metric"):
            if field not in config.model_fields_set and field in existing:
                values[field] = existing[field]
    resolved = TreemapChartConfig.model_validate(values)
    resolved.__pydantic_fields_set__ = set(config.model_fields_set)
    return resolved


_TREEMAP_PRESENTATION_KEYS = frozenset(
    {
        "color_scheme",
        "show_labels",
        "show_upper_labels",
        "label_type",
        "label_position",
        "number_format",
        "date_format",
        "currency_format",
    }
)


def _merge_treemap_filters(
    existing: dict[str, Any],
    patch: dict[str, Any],
    config: TreemapChartConfig,
    dataset_rebind: bool,
) -> None:
    """Separate explicit filter/temporal changes from mapper-generated defaults."""
    fields = config.model_fields_set
    if "temporal_column" in fields and config.temporal_column is None:
        patch["adhoc_filters"] = _without_generated_dashboard_time_filter(patch)
        patch.pop(MCP_DASHBOARD_TIME_FILTER_SUBJECT, None)
    if dataset_rebind:
        return
    if "temporal_column" not in fields:
        # Discard the mapper's default binding before removing its provenance.
        patch["adhoc_filters"] = _without_generated_dashboard_time_filter(patch)
        patch.pop(MCP_DASHBOARD_TIME_FILTER_SUBJECT, None)
        if "filters" in fields and config.filters:
            if subject := existing.get(MCP_DASHBOARD_TIME_FILTER_SUBJECT):
                patch[MCP_DASHBOARD_TIME_FILTER_SUBJECT] = subject
            preserve_previous_adhoc_filters(patch, existing)
    if "filters" not in fields:
        if "temporal_column" in fields:
            inherited = (
                []
                if dataset_rebind
                else _without_generated_dashboard_time_filter(existing)
            )
            patch["adhoc_filters"] = [*inherited, *patch.get("adhoc_filters", [])]
        else:
            patch.pop("adhoc_filters", None)


def _merge_treemap_form_data(
    existing: dict[str, Any],
    generated: dict[str, Any],
    config: TreemapChartConfig,
    dataset_rebind: bool,
) -> dict[str, Any]:
    """Apply only explicit controls; never inherit query roles across datasets."""
    fields = config.model_fields_set
    merged = {
        key: value
        for key, value in existing.items()
        if not dataset_rebind or key in _TREEMAP_PRESENTATION_KEYS
    }
    patch = dict(generated)
    for field in type(config).model_fields:
        if field not in fields and (
            not dataset_rebind or field in _TREEMAP_PRESENTATION_KEYS
        ):
            patch.pop(field, None)
    _merge_treemap_filters(existing, patch, config, dataset_rebind)
    merged.update(patch)
    for field in fields:
        if getattr(config, field) is None:
            merged.pop(field, None)
    if "filters" in fields and not config.filters:
        merged.pop("adhoc_filters", None)
        merged.pop(MCP_DASHBOARD_TIME_FILTER_SUBJECT, None)
    if "temporal_column" in fields and config.temporal_column is None:
        merged.pop(MCP_DASHBOARD_TIME_FILTER_SUBJECT, None)
    # Clear the full shared query vocabulary, not just the legacy role aliases.
    from superset.mcp_service.chart.registry import query_role_keys_for_viz_type

    for key in query_role_keys_for_viz_type("treemap_v2") - {"metric", "groupby"}:
        merged.pop(key, None)
    return merged


def merge_chart_form_data(
    existing_form_data: dict[str, Any],
    new_form_data: dict[str, Any],
    config: ChartConfig,
    *,
    dataset_rebind: bool = False,
) -> dict[str, Any]:
    """Merge update form_data while preserving omitted same-viz controls.

    A viz-type change never inherits old controls. Dataset rebinds similarly
    drop query roles and filters; Gauge presentation controls remain safe to
    preserve because they do not reference the old dataset.
    """
    if existing_form_data.get("viz_type") != new_form_data.get("viz_type"):
        converted = dict(new_form_data)
        if converted.get("mcp_geographic"):
            _apply_geographic_temporal_update(converted, config)
        return converted
    # Loading the registry at module scope cycles through plugin imports.
    from superset.mcp_service.chart.registry import plugin_for_viz_type

    if (plugin := plugin_for_viz_type(new_form_data.get("viz_type"))) is not None:
        plugin_merged = plugin.merge_update_form_data(
            existing_form_data,
            new_form_data,
            config,
            dataset_rebind=dataset_rebind,
        )
        if plugin_merged is not None:
            return plugin_merged
    if dataset_rebind:
        return dict(new_form_data)
    return _merge_shared_form_data(existing_form_data, new_form_data, config)


def _merge_shared_form_data(
    existing_form_data: dict[str, Any],
    new_form_data: dict[str, Any],
    config: ChartConfig,
) -> dict[str, Any]:
    """Overlay same-viz, same-dataset update form_data on the saved controls."""
    fields_set = config.model_fields_set
    if "filters" not in fields_set:
        preserve_previous_adhoc_filters(new_form_data, existing_form_data)
    merged = {**existing_form_data, **new_form_data}
    # Preserve the shared color/limit controls when omitted. Chart-specific
    # presentation defaults retain their existing mapper behavior.
    for field in ("color_scheme", "row_limit"):
        if field not in fields_set and field in existing_form_data:
            merged[field] = existing_form_data[field]
    # An explicitly empty collection clears the control rather than
    # falling through to the inherited value.
    for config_field, form_data_field in (
        ("filters", "adhoc_filters"),
        ("group_by", "groupby"),
        ("group_by_secondary", "groupby_b"),
        ("sort_by", "order_by_cols"),
    ):
        if config_field in fields_set and getattr(config, config_field, None) == []:
            merged.pop(form_data_field, None)
    return merged


def merge_gantt_update_form_data(
    existing_form_data: dict[str, Any],
    new_form_data: dict[str, Any],
    config: GanttChartConfig,
    dataset_rebind: bool,
) -> dict[str, Any]:
    """Preserve omitted Gantt tooltip, ordering, limit and UI controls."""
    merged = dict(new_form_data)
    if not dataset_rebind:
        for config_field, form_key in (
            ("tooltip_columns", "tooltip_columns"),
            ("tooltip_metrics", "tooltip_metrics"),
            ("order_by", "order_by_cols"),
            ("row_limit", "row_limit"),
        ):
            if (
                config_field not in config.model_fields_set
                and form_key in existing_form_data
            ):
                merged[form_key] = existing_form_data[form_key]
        merge_gantt_ui_config(existing_form_data, merged)
        if config.filters is None:
            _preserve_gantt_adhoc_filters(merged, existing_form_data, config)
    return merged


def merge_gauge_update_form_data(  # noqa: C901
    existing_form_data: dict[str, Any],
    new_form_data: dict[str, Any],
    config: GaugeChartConfig,
    dataset_rebind: bool,
) -> dict[str, Any]:
    """Preserve omitted Gauge controls; a rebind keeps only presentation keys."""
    fields_set = config.model_fields_set
    if dataset_rebind:
        merged = {
            key: value
            for key, value in existing_form_data.items()
            if key in _GAUGE_PRESENTATION_FORM_DATA_KEYS
        }
    else:
        merged = dict(existing_form_data)

    patch = dict(new_form_data)
    for config_field, form_data_field in _GAUGE_FORM_DATA_FIELD_MAP.items():
        if config_field not in fields_set:
            patch.pop(form_data_field, None)

    filters_explicit = "filters" in fields_set
    temporal_explicit = "temporal_column" in fields_set
    if not filters_explicit:
        if temporal_explicit:
            preserved_filters = (
                []
                if dataset_rebind
                else _without_generated_dashboard_time_filter(existing_form_data)
            )
            generated_filters = patch.get("adhoc_filters", [])
            patch["adhoc_filters"] = [*preserved_filters, *generated_filters]
            if config.temporal_column is None:
                patch.pop(MCP_DASHBOARD_TIME_FILTER_SUBJECT, None)
        else:
            patch.pop("adhoc_filters", None)
            patch.pop(MCP_DASHBOARD_TIME_FILTER_SUBJECT, None)

    merged.update(patch)
    if (
        "interval_color_indices" in fields_set
        and "interval_colors" in existing_form_data
    ):
        # Explicit palette indices supersede saved literal interval colors.
        merged.pop("interval_colors", None)
    if filters_explicit:
        if config.filters == [] and not (temporal_explicit and config.temporal_column):
            merged.pop("adhoc_filters", None)
        if MCP_DASHBOARD_TIME_FILTER_SUBJECT not in patch:
            merged.pop(MCP_DASHBOARD_TIME_FILTER_SUBJECT, None)
    for nullable_field in (
        "color_scheme",
        "currency_format",
        "time_range",
        "granularity_sqla",
    ):
        if nullable_field in fields_set and getattr(config, nullable_field) is None:
            merged.pop(_GAUGE_FORM_DATA_FIELD_MAP[nullable_field], None)
    if temporal_explicit and config.temporal_column is None:
        merged.pop(MCP_DASHBOARD_TIME_FILTER_SUBJECT, None)
    if subject := merged.get(MCP_DASHBOARD_TIME_FILTER_SUBJECT):
        seen_binding = False
        filters = []
        for filter_ in merged.get("adhoc_filters", []):
            is_binding = (
                isinstance(filter_, dict)
                and filter_.get("subject") == subject
                and filter_.get("operator") == FilterOperator.TEMPORAL_RANGE.value
                and filter_.get("comparator") == NO_TIME_RANGE
                and filter_.get("clause") == "WHERE"
                and filter_.get("expressionType") == "SIMPLE"
            )
            if not is_binding or not seen_binding:
                filters.append(filter_)
            seen_binding = seen_binding or is_binding
        merged["adhoc_filters"] = filters
    return merged


def create_metric_object(col: ColumnRef) -> dict[str, Any] | str:
    """Create a metric object for a column with enhanced validation.

    For saved metrics, returns the metric name as a plain string which
    Superset's query engine resolves via its metrics_by_name lookup.
    For custom SQL metrics, returns a SQL adhoc dict (expressionType="SQL").
    For ad-hoc column metrics, returns a SIMPLE expression dict.
    """
    if col.sql_expression:
        has_custom_label = (
            col.has_custom_label if col.has_custom_label is not None else True
        )
        return {
            "aggregate": None,
            "column": None,
            "expressionType": "SQL",
            "sqlExpression": col.sql_expression,
            "label": col.label,
            "optionName": (
                "metric_sql_"
                + md5_non_security(col.sql_expression.encode("utf-8")).hexdigest()[:8]
            ),
            "hasCustomLabel": has_custom_label,
            "datasourceWarning": False,
        }

    if col.saved_metric:
        return col.name  # type: ignore[return-value]

    # Ensure aggregate is valid - default to SUM if not specified or invalid
    valid_aggregates = {
        "SUM",
        "COUNT",
        "AVG",
        "MIN",
        "MAX",
        "COUNT_DISTINCT",
        "STDDEV_SAMP",
        "VAR_SAMP",
        "MEDIAN",
        "PERCENTILE",
    }
    # Accept the pre-SIP shorthand names too, mapped onto the real,
    # unambiguous aggregate names Superset actually supports (bare
    # "STDDEV"/"VAR" are ambiguous between sample and population statistics,
    # and differ by engine -- see docs/sip/median-stddev-variance-aggregates.md).
    aggregate_aliases = {"STDDEV": "STDDEV_SAMP", "VAR": "VAR_SAMP"}
    aggregate = aggregate_aliases.get(
        (col.aggregate or "SUM").upper(), col.aggregate or "SUM"
    )

    # Validate aggregate function (final safety check)
    if aggregate.upper() not in valid_aggregates:
        aggregate = "SUM"  # Safe fallback

    label = col.label or f"{aggregate.upper()}({col.name})"
    has_custom_label = (
        col.has_custom_label if col.has_custom_label is not None else bool(col.label)
    )
    return {
        "aggregate": aggregate.upper(),
        "column": {
            "column_name": col.name,
        },
        "expressionType": "SIMPLE",
        "label": label,
        "optionName": f"metric_{col.name}",
        "sqlExpression": None,
        "hasCustomLabel": has_custom_label,
        "datasourceWarning": False,
    }


def add_axis_config(form_data: dict[str, Any], config: XYChartConfig) -> None:
    """Add axis configurations to form_data."""
    if config.x_axis:
        if config.x_axis.title:
            form_data["x_axis_title"] = config.x_axis.title
        if config.x_axis.format:
            form_data["x_axis_format"] = config.x_axis.format

    if config.y_axis:
        if config.y_axis.title:
            form_data["y_axis_title"] = config.y_axis.title
        if config.y_axis.format:
            form_data["y_axis_format"] = config.y_axis.format
        if config.y_axis.scale == "log":
            form_data["y_axis_scale"] = "log"


def add_legend_config(form_data: dict[str, Any], config: XYChartConfig) -> None:
    """Add legend configuration to form_data."""
    if config.legend:
        if not config.legend.show:
            form_data["show_legend"] = False
        if config.legend.position:
            # Canonical form_data key is camelCase; the echarts plugins read
            # `legendOrientation` directly off form_data.
            form_data["legendOrientation"] = config.legend.position
    if config.legend_orientation:
        form_data["legendOrientation"] = config.legend_orientation


def add_color_scheme(form_data: dict[str, Any], color_scheme: str | None) -> None:
    """Add color scheme to form_data when set."""
    if color_scheme:
        form_data["color_scheme"] = color_scheme


def add_currency_format(
    form_data: dict[str, Any],
    currency_format: CurrencyFormat | None,
    key: str = "currency_format",
) -> None:
    """Add currency format to form_data under the given key when set."""
    if currency_format:
        form_data[key] = currency_format.to_form_data()


def add_xy_data_label_options(
    form_data: dict[str, Any], config: XYChartConfig, x_is_temporal: bool
) -> None:
    """Apply XY-specific data-label and time-format options when set."""
    if config.x_axis_time_format and x_is_temporal:
        form_data["x_axis_time_format"] = config.x_axis_time_format
    if config.show_value:
        form_data["show_value"] = True


def add_orientation_config(form_data: dict[str, Any], config: XYChartConfig) -> None:
    """Add orientation configuration to form_data for bar charts.

    Only applies when kind='bar' and an explicit orientation is set.
    When orientation is None (the default), Superset uses its own default
    (vertical bars).
    """
    if config.kind == "bar" and config.orientation:
        form_data["orientation"] = config.orientation


def _match_y_metric_label(y_cols: list[ColumnRef], sort_lower: str) -> str | None:
    """Find matching metric label for sort_by among Y-axis metrics."""
    aggregate_aliases = {"STDDEV": "STDDEV_SAMP", "VAR": "VAR_SAMP"}
    for y_col in y_cols:
        metric_obj = create_metric_object(y_col)
        metric_label = (
            metric_obj
            if isinstance(metric_obj, str)
            else (metric_obj.get("label") or "")
        )
        agg = y_col.aggregate or ""
        norm_agg = aggregate_aliases.get(agg.upper(), agg.upper())
        col_name = (y_col.name or "").lower()
        col_label = (y_col.label or "").lower()
        sql_expr = (y_col.sql_expression or "").lower()
        metric_label_lower = metric_label.lower()

        agg_matches: set[str] = set()
        if agg and y_col.name:
            agg_matches.add(f"{agg}({y_col.name})".lower())
        if norm_agg and y_col.name:
            agg_matches.add(f"{norm_agg}({y_col.name})".lower())

        if (
            sort_lower == col_name
            or sort_lower == metric_label_lower
            or (col_label and sort_lower == col_label)
            or (sort_lower in agg_matches)
            or (sql_expr and sort_lower == sql_expr)
        ):
            return metric_label
    return None


def add_xy_sort_config(
    form_data: dict[str, Any], config: XYChartConfig, x_is_temporal: bool
) -> None:
    """Apply sort configuration to form_data for XY charts.

    When ``config.sort_by`` is present:
    - If ``x_is_temporal``: records a warning in ``form_data["_mcp_warnings"]``
      and does not override temporal sorting.
    - If ``group_by`` is set: records a warning and ignores ``sort_by`` because
      x-axis sort applies only to single-series charts in Superset.
    - If the sort target does not match the x-axis column or a y-axis metric:
      records a warning and does not apply ``x_axis_sort``.
    - If valid and non-temporal: resolves the sort target to the corresponding
      metric label (or dimension column name) and sets ``form_data["x_axis_sort"]``
      and ``form_data["x_axis_sort_asc"]``.
    When ``config.sort_by`` is not specified, maintains existing default behavior.
    """
    if not config.sort_by:
        return

    sort_entry = config.sort_by
    if not isinstance(sort_entry, SortByConfig):
        from superset.mcp_service.chart.schemas import _coerce_sort_item

        coerced = _coerce_sort_item(sort_entry)
        if not isinstance(coerced, SortByConfig):
            return
        sort_entry = coerced

    if x_is_temporal:
        x_name = config.x.name if config.x else "x"
        form_data.setdefault("_mcp_warnings", []).append(
            f"sort_by='{sort_entry.column}' was ignored because the x-axis "
            f"column '{x_name}' is temporal. Temporal charts sort "
            f"chronologically by the time axis."
        )
        return

    if form_data.get("groupby"):
        form_data.setdefault("_mcp_warnings", []).append(
            f"sort_by='{sort_entry.column}' was ignored because group_by is "
            "set; the x-axis sort applies only to single-series charts."
        )
        return

    sort_lower = sort_entry.column.lower()
    x_name = (config.x.name or "").lower() if config.x else None
    x_label = (config.x.label or "").lower() if config.x else None

    # If sorting by the x-axis dimension itself (case-insensitive check)
    if config.x and (
        (x_name and sort_lower == x_name) or (x_label and sort_lower == x_label)
    ):
        sort_target = config.x.name or config.x.label
    else:
        # Match against y metrics (by column name, metric label, agg expr, or sql)
        matched_label = _match_y_metric_label(config.y, sort_lower)
        if not matched_label:
            form_data.setdefault("_mcp_warnings", []).append(
                f"sort_by='{sort_entry.column}' was ignored: XY charts can "
                "only sort by the x-axis or a y-axis metric."
            )
            return
        sort_target = matched_label

    form_data["x_axis_sort"] = sort_target
    form_data["x_axis_sort_asc"] = sort_entry.ascending
    form_data.pop("x_axis_sort_series_type", None)
    form_data.pop("x_axis_sort_series_ascending", None)


def configure_temporal_handling(
    form_data: dict[str, Any],
    x_is_temporal: bool,
    time_grain: TimeGrain | str | None,
) -> None:
    """Configure form_data based on whether x-axis column is temporal.

    For temporal columns, enables standard time series handling.
    For non-temporal columns (e.g., BIGINT year), disables DATE_TRUNC
    by setting categorical sorting options.

    Stores any warnings in ``form_data["_mcp_warnings"]``.
    """
    if x_is_temporal:
        form_data["granularity_sqla"] = form_data.get("x_axis")
        if time_grain:
            form_data["time_grain_sqla"] = (
                time_grain.value if isinstance(time_grain, TimeGrain) else time_grain
            )
    else:
        # Non-temporal column - disable temporal handling to prevent DATE_TRUNC
        form_data["x_axis_sort_series_type"] = "name"
        form_data["x_axis_sort_series_ascending"] = True
        form_data["time_grain_sqla"] = None
        form_data["granularity_sqla"] = None
        if time_grain:
            form_data.setdefault("_mcp_warnings", []).append(
                f"time_grain='{time_grain}' was ignored because the x-axis "
                f"column is not a temporal type. time_grain only applies to "
                f"DATE/DATETIME/TIMESTAMP columns, or other column types "
                f"explicitly marked as temporal (is_dttm) with a "
                f"python_date_format on the dataset."
            )


def _ensure_temporal_adhoc_filter(form_data: dict[str, Any], column: str) -> None:
    """Ensure a TEMPORAL_RANGE adhoc filter exists for the given column.

    Mirrors the Explore UI behavior: when a temporal column is set as
    the x-axis, a TEMPORAL_RANGE filter must be present so dashboard
    time-range filters can bind to it.  Without this filter, Explore
    shows a warning dialog asking the user to add it manually.
    """
    existing = form_data.get("adhoc_filters", [])
    if any(
        f.get("operator") == FilterOperator.TEMPORAL_RANGE.value
        and f.get("subject") == column
        for f in existing
    ):
        return
    existing.append(
        {
            "clause": "WHERE",
            "expressionType": "SIMPLE",
            "subject": column,
            "operator": FilterOperator.TEMPORAL_RANGE.value,
            "comparator": NO_TIME_RANGE,
        }
    )
    form_data["adhoc_filters"] = existing


def _has_generated_temporal_filter(form_data: dict[str, Any], column: str) -> bool:
    """Return whether form data contains the neutral generated time binding."""
    return any(
        isinstance(filter_, dict)
        and filter_.get("operator") == FilterOperator.TEMPORAL_RANGE.value
        and filter_.get("subject") == column
        and filter_.get("comparator") == NO_TIME_RANGE
        for filter_ in form_data.get("adhoc_filters", [])
    )


def _ensure_generated_temporal_binding(form_data: dict[str, Any], column: str) -> None:
    """Add a neutral time filter and record its generated provenance."""
    _ensure_temporal_adhoc_filter(form_data, column)
    if _has_generated_temporal_filter(form_data, column):
        form_data[MCP_DASHBOARD_TIME_FILTER_SUBJECT] = column


def _uses_mapper_owned_temporal_binding(
    form_data: dict[str, Any],
    dataset_id: int | str | None,
    temporal_columns: set[str] | None = None,
) -> bool:
    """Whether a mapper supplied a validated natural time-filter binding."""
    existing_binding = form_data.get(MCP_DASHBOARD_TIME_FILTER_SUBJECT)
    if not isinstance(existing_binding, str) or not any(
        isinstance(filter_, dict)
        and filter_.get("operator") == FilterOperator.TEMPORAL_RANGE.value
        and filter_.get("subject") == existing_binding
        for filter_ in form_data.get("adhoc_filters", [])
    ):
        return False
    # Mappers such as Gantt own their natural time field even though it is
    # neither x_axis nor granularity_sqla. Validate the physical type rather
    # than trusting the internal marker alone.
    return _is_temporal_for_dashboard_binding(
        existing_binding, dataset_id, temporal_columns=temporal_columns
    )


def _bind_explicit_temporal_column(
    form_data: dict[str, Any],
    config: ChartConfig,
    dataset_id: int | str | None,
    temporal_columns: set[str] | None = None,
) -> bool:
    """Bind an explicit time subject and report whether fallback is disabled."""
    if "temporal_column" not in config.model_fields_set:
        return False
    if temporal_column := getattr(config, "temporal_column", None):
        if _is_temporal_for_dashboard_binding(
            temporal_column, dataset_id, temporal_columns=temporal_columns
        ):
            granularity = form_data.get("granularity_sqla")
            if isinstance(granularity, str) and granularity != temporal_column:
                # QueryContextFactory gives granularity precedence over a temporal
                # filter, so a different granularity would bind both columns.
                form_data["granularity_sqla"] = None
            _ensure_temporal_adhoc_filter(form_data, temporal_column)
            form_data[MCP_DASHBOARD_TIME_FILTER_SUBJECT] = temporal_column
    # Explicit null disables fallback binding; omission permits the dataset main
    # temporal column to provide dashboard-filter compatibility.
    return True


def _bind_dashboard_time_range_filter(
    form_data: dict[str, Any],
    config: ChartConfig,
    dataset_id: int | str | None,
    temporal_columns: set[str] | None = None,
) -> None:
    """Bind charts without time configuration to a temporal filter subject."""
    if _uses_mapper_owned_temporal_binding(
        form_data, dataset_id, temporal_columns=temporal_columns
    ):
        return
    if _bind_explicit_temporal_column(
        form_data, config, dataset_id, temporal_columns=temporal_columns
    ):
        return

    dataset = None
    if dataset_id:
        try:
            dataset = _find_dataset_by_id_or_uuid(dataset_id)
        except (AttributeError, RuntimeError, ValueError, SQLAlchemyError) as ex:
            logger.debug(
                "Could not resolve dataset %s for dashboard time binding: %s",
                dataset_id,
                ex,
            )
            return

    granularity = form_data.get("granularity_sqla")
    if isinstance(granularity, str) and _is_temporal_for_dashboard_binding(
        granularity, dataset_id, dataset, temporal_columns=temporal_columns
    ):
        # Temporal XY mappers create the neutral filter before this binding pass.
        # Record its provenance so preview updates can replace it if the subject
        # changes, without treating user-authored temporal ranges as generated.
        if _has_generated_temporal_filter(form_data, granularity):
            form_data[MCP_DASHBOARD_TIME_FILTER_SUBJECT] = granularity
        return

    x_axis = form_data.get("x_axis")
    if isinstance(x_axis, str) and _is_temporal_for_dashboard_binding(
        x_axis, dataset_id, dataset, temporal_columns=temporal_columns
    ):
        _ensure_temporal_adhoc_filter(form_data, x_axis)
        form_data[MCP_DASHBOARD_TIME_FILTER_SUBJECT] = x_axis
        return

    main_dttm_col = getattr(dataset, "main_dttm_col", None)
    if isinstance(main_dttm_col, str) and _is_temporal_for_dashboard_binding(
        main_dttm_col, dataset_id, dataset, temporal_columns=temporal_columns
    ):
        _ensure_temporal_adhoc_filter(form_data, main_dttm_col)
        form_data[MCP_DASHBOARD_TIME_FILTER_SUBJECT] = main_dttm_col


def _is_temporal_for_dashboard_binding(
    column: str,
    dataset_id: int | str | None,
    dataset: "SqlaTable | None" = None,
    temporal_columns: set[str] | None = None,
) -> bool:
    """Check temporal metadata without making chart mapping fail on lookup errors."""
    try:
        if temporal_columns is not None:
            return is_column_truly_temporal(
                column, dataset_id, dataset=dataset, temporal_columns=temporal_columns
            )
        return is_column_truly_temporal(column, dataset_id, dataset=dataset)
    except (AttributeError, RuntimeError, ValueError, SQLAlchemyError) as ex:
        logger.debug(
            "Could not validate temporal column %s for dataset %s: %s",
            column,
            dataset_id,
            ex,
        )
        return False


def _resolve_default_x_axis(
    config: XYChartConfig, dataset_id: int | str | None
) -> tuple[XYChartConfig, "SqlaTable | None"]:
    """Resolve x-axis to the dataset's main_dttm_col when x is omitted.

    Returns the (possibly updated) config alongside the dataset fetched while
    resolving the default, if any, so callers can reuse it (e.g. passing it
    into is_column_truly_temporal) instead of re-querying DatasetDAO for the
    same dataset_id.
    """
    if config.x is not None:
        return config, None

    if not dataset_id:
        raise ValueError("x-axis column is required when dataset_id is not provided")

    dataset = _find_dataset_by_id_or_uuid(dataset_id)

    if not dataset or not dataset.main_dttm_col:
        raise ValueError(
            "x-axis column is required: dataset has no primary datetime "
            "column (main_dttm_col). Please specify the x-axis column "
            "explicitly."
        )
    from superset.mcp_service.chart.schemas import ColumnRef

    return (
        config.model_copy(update={"x": ColumnRef(name=dataset.main_dttm_col)}),
        dataset,
    )


def _add_xy_limits(form_data: dict[str, Any], config: XYChartConfig) -> None:
    """Map row/series limits and explicit series-ranking metrics."""
    form_data["row_limit"] = config.row_limit
    if config.series_limit is not None:
        form_data["series_limit"] = config.series_limit
        metrics = form_data.get("metrics") or []
        if (
            metrics
            and not {"series_limit_metric", "timeseries_limit_metric"}
            & config.model_fields_set
        ):
            form_data["series_limit_metric"] = metrics[0]
    for key in ("series_limit_metric", "timeseries_limit_metric"):
        if key in config.model_fields_set:
            metric = getattr(config, key)
            if metric is not None:
                form_data[key] = create_metric_object(metric)
            else:
                form_data.pop(key, None)


def map_xy_config(  # noqa: C901
    config: XYChartConfig,
    dataset_id: int | str | None = None,
    *,
    temporal_columns: set[str] | None = None,
) -> dict[str, Any]:
    """Map XY chart config to form_data with defensive validation."""
    # Early validation to prevent empty charts
    if not config.y:
        raise ValueError("XY chart must have at least one Y-axis metric")

    # Resolve x-axis default: use dataset's main_dttm_col when x is omitted.
    config, resolved_dataset = _resolve_default_x_axis(config, dataset_id)

    # ``_resolve_default_x_axis`` guarantees x is set.
    if config.x is None or config.x.name is None:
        raise ValueError("XY chart requires an x-axis with a resolvable column name")

    # Check if x-axis column is truly temporal (based on actual SQL type).
    # Reuse the dataset fetched above (if any) to avoid a second DAO lookup.
    x_is_temporal = is_column_truly_temporal(
        config.x.name,
        dataset_id,
        dataset=resolved_dataset,
        temporal_columns=temporal_columns,
    )

    # Map chart kind to viz_type - always use the same viz types
    # The temporal vs non-temporal handling is done via form_data configuration
    viz_type_map = {
        "line": "echarts_timeseries_line",
        "bar": "echarts_timeseries_bar",
        "area": "echarts_area",
        "scatter": "echarts_timeseries_scatter",
    }

    if not x_is_temporal:
        logger.info(
            "X-axis column '%s' is not temporal (dataset_id=%s), "
            "configuring as categorical dimension",
            config.x.name,
            dataset_id,
        )

    # Convert Y columns to metrics with validation
    metrics = []
    for col in config.y:
        # SQL metrics carry sql_expression instead of name.
        if not col.sql_expression and not (col.name and col.name.strip()):
            raise ValueError("Y-axis column name cannot be empty")
        metrics.append(create_metric_object(col))

    # Final validation - ensure we have metrics to display
    if not metrics:
        raise ValueError("XY chart configuration resulted in no displayable metrics")

    form_data: dict[str, Any] = {
        "viz_type": viz_type_map.get(config.kind, "echarts_timeseries_line"),
        "metrics": metrics,
        "x_axis": config.x.name,
    }

    # Configure temporal handling based on whether column is truly temporal
    configure_temporal_handling(form_data, x_is_temporal, config.time_grain)

    # Only add groupby columns that differ from x_axis to avoid
    # "Duplicate column/metric labels" errors in Superset.
    if config.group_by:
        groupby_columns = [c.name for c in config.group_by if c.name != config.x.name]
        if groupby_columns:
            form_data["groupby"] = groupby_columns

    _add_adhoc_filters(form_data, config.filters)

    # A shared explicit temporal_column is the dashboard binding source of truth.
    # Defer to _bind_dashboard_time_range_filter instead of also binding the
    # temporal x-axis, which would apply the dashboard range to both columns.
    if x_is_temporal and not config.temporal_column:
        _ensure_temporal_adhoc_filter(form_data, config.x.name)

    _add_xy_limits(form_data, config)

    # Add stacking configuration
    if getattr(config, "stacked", False):
        form_data["stack"] = "Stack"

    # Add configurations
    add_axis_config(form_data, config)
    add_legend_config(form_data, config)
    add_orientation_config(form_data, config)
    add_color_scheme(form_data, config.color_scheme)
    add_currency_format(form_data, config.currency_format)
    add_xy_data_label_options(form_data, config, x_is_temporal)
    add_xy_sort_config(form_data, config, x_is_temporal)

    return form_data


def map_pie_config(config: PieChartConfig) -> dict[str, Any]:
    """Map pie chart config to Superset form_data."""
    metric = create_metric_object(config.metric)

    form_data: dict[str, Any] = {
        "viz_type": "pie",
        "groupby": [config.dimension.name],
        "metric": metric,
        "color_scheme": config.color_scheme or "supersetColors",
        "show_labels": config.show_labels,
        "show_legend": config.show_legend,
        "legendOrientation": config.legend_orientation,
        "label_type": config.label_type,
        "number_format": config.number_format,
        "date_format": config.date_format,
        "sort_by_metric": config.sort_by_metric,
        "row_limit": config.row_limit,
        "donut": config.donut,
        "show_total": config.show_total,
        "labels_outside": config.labels_outside,
        "outerRadius": config.outer_radius,
        "innerRadius": config.inner_radius,
    }

    add_currency_format(form_data, config.currency_format)
    _add_adhoc_filters(form_data, config.filters)

    return form_data


_SUNBURST_NATIVE_PASSTHROUGH = {
    "annotation_layers": "annotation_layers",
    "dashboard_id": "dashboardId",
    "dashboards": "dashboards",
    "datasource": "datasource",
    "extra_form_data": "extra_form_data",
    "slice_id": "slice_id",
    "url_params": "url_params",
    "since": "since",
    "until": "until",
    "time_compare": "time_compare",
    "compare_lag": "compare_lag",
    "compare_suffix": "compare_suffix",
}


def _copy_sunburst_native_envelope(
    form_data: dict[str, Any], config: SunburstChartConfig
) -> None:
    """Copy explicitly supplied typed native state into the mapped payload."""
    for field_name, form_key in _SUNBURST_NATIVE_PASSTHROUGH.items():
        if field_name not in config.model_fields_set:
            continue
        value = getattr(config, field_name)
        # Mapping envelope fields are optional at the request boundary but
        # must be mappings whenever serialized into form data.
        if field_name in {"extra_form_data", "url_params"} and value is None:
            continue
        form_data[form_key] = value

    if (
        "standardized_form_data" in config.model_fields_set
        and config.standardized_form_data is not None
    ):
        form_data["standardizedFormData"] = config.standardized_form_data.model_dump(
            by_alias=True, mode="json"
        )


def map_gauge_config(config: GaugeChartConfig) -> dict[str, Any]:
    """Map gauge config to Superset form_data (viz_type ``gauge_chart``).

    Matches the frontend Gauge buildQuery contract: a single ``metric`` and an
    optional ``groupby`` list (one pointer per row). ``min_val``/``max_val`` fix
    the dial scale; both default to ``None`` (auto), mirroring the frontend
    defaults.
    """
    form_data: dict[str, Any] = {
        "viz_type": "gauge_chart",
        "groupby": [g.name for g in (config.groupby or [])],
        "metric": create_metric_object(config.metric),
        "sort_by_metric": config.sort_by_metric,
        "row_limit": config.row_limit,
        "min_val": config.min_val,
        "max_val": config.max_val,
        "color_scheme": config.color_scheme or "supersetColors",
        "font_size": config.font_size,
        "number_format": config.number_format,
        "value_formatter": config.value_formatter,
        "start_angle": config.start_angle,
        "end_angle": config.end_angle,
        "show_pointer": config.show_pointer,
        "animation": config.animation,
        "show_axis_tick": config.show_axis_tick,
        "show_split_line": config.show_split_line,
        "split_number": config.split_number,
        "show_progress": config.show_progress,
        "overlap": config.overlap,
        "round_cap": config.round_cap,
        "intervals": config.intervals,
        "interval_color_indices": config.interval_color_indices,
    }
    if config.time_range is not None:
        form_data["time_range"] = config.time_range
    if config.granularity_sqla is not None:
        form_data["granularity_sqla"] = config.granularity_sqla
    add_currency_format(form_data, config.currency_format)
    _add_adhoc_filters(form_data, config.filters)
    return form_data


def map_treemap_config(config: TreemapChartConfig) -> dict[str, Any]:
    """Map treemap config to Superset form_data (viz_type ``treemap_v2``).

    Matches the frontend Treemap buildQuery contract: one ``metric`` plus an
    ordered ``groupby`` hierarchy (first column outermost). When
    ``sort_by_metric`` is set the query orders by the metric descending.
    """
    form_data: dict[str, Any] = {
        "viz_type": "treemap_v2",
        "groupby": [g.name for g in config.groupby],
        "metric": create_metric_object(config.metric),
        "sort_by_metric": config.sort_by_metric,
        "row_limit": config.row_limit,
        "color_scheme": config.color_scheme or "supersetColors",
    }
    for key in _TREEMAP_PRESENTATION_KEYS | {
        "time_range",
        "granularity_sqla",
        "template_params",
    }:
        value = getattr(config, key)
        if value is not None:
            form_data[key] = (
                value.to_form_data() if isinstance(value, CurrencyFormat) else value
            )
    _add_adhoc_filters(form_data, config.filters)
    return form_data


def map_bubble_config(config: BubbleChartConfig) -> dict[str, Any]:
    """Map bubble config to Superset form_data (viz_type ``bubble_v2``).

    Matches the frontend Bubble buildQuery contract: an ``entity`` dimension
    plus three separate metric keys — ``x``, ``y``, ``size`` — that the query
    layer aliases into ``metrics``; an optional ``series`` dimension colours
    the bubbles by group.
    """
    form_data: dict[str, Any] = {
        "viz_type": "bubble_v2",
        "entity": config.entity.name,
        "x": create_metric_object(config.x),
        "y": create_metric_object(config.y),
        "size": create_metric_object(config.size),
        "row_limit": config.row_limit,
        "color_scheme": config.color_scheme or "supersetColors",
    }
    if config.series:
        form_data["series"] = config.series.name
    _add_adhoc_filters(form_data, config.filters)
    return form_data


def map_sunburst_config(config: SunburstChartConfig) -> dict[str, Any]:
    """Map typed Sunburst config to the ECharts ``sunburst_v2`` form_data.

    The frontend control panel stores hierarchy levels under ``columns`` and
    metrics under singular ``metric`` / ``secondary_metric`` keys.  Its
    buildQuery adds primary-metric descending ordering when ``sort_by_metric``
    is enabled; server-side query builders mirror that transform separately.
    """
    form_data: dict[str, Any] = {
        "viz_type": "sunburst_v2",
        "columns": [dimension.name for dimension in config.hierarchy],
        "metric": create_metric_object(config.metric),
        "sort_by_metric": config.sort_by_metric,
        "row_limit": config.row_limit,
        "show_labels": config.show_labels,
        "show_labels_threshold": config.show_labels_threshold,
        "show_total": config.show_total,
        "show_null_values": config.show_null_values,
        "label_type": config.label_type,
        "number_format": config.number_format,
        "date_format": config.date_format,
    }
    if config.secondary_metric is not None:
        form_data["secondary_metric"] = create_metric_object(config.secondary_metric)
    if config.color_scheme is not None:
        form_data["color_scheme"] = config.color_scheme
    if config.linear_color_scheme is not None:
        form_data["linear_color_scheme"] = config.linear_color_scheme
    if config.time_range is not None:
        form_data["time_range"] = config.time_range
    if config.temporal_column is not None:
        form_data["granularity_sqla"] = config.temporal_column
    if config.time_grain is not None:
        form_data["time_grain_sqla"] = config.time_grain.value

    _copy_sunburst_native_envelope(form_data, config)

    add_currency_format(form_data, config.currency_format)
    _add_adhoc_filters(form_data, config.filters)
    return form_data


# Sunburst fields with explicit omission/clear semantics. Mapper defaults must
# not overwrite same-viz state when the typed field was omitted, while explicit
# clears must also beat the shared preservation registry on cross-viz updates.
# Required query roles (hierarchy and metric) are deliberately absent: a full
# replacement always updates them.
_SUNBURST_UPDATE_FIELD_KEYS: dict[str, str] = {
    "time_range": "time_range",
    "time_grain": "time_grain_sqla",
    "temporal_column": "granularity_sqla",
    "sort_by_metric": "sort_by_metric",
    "row_limit": "row_limit",
    "color_scheme": "color_scheme",
    "linear_color_scheme": "linear_color_scheme",
    "show_labels": "show_labels",
    "show_labels_threshold": "show_labels_threshold",
    "show_total": "show_total",
    "show_null_values": "show_null_values",
    "label_type": "label_type",
    "number_format": "number_format",
    "date_format": "date_format",
    "currency_format": "currency_format",
    "extra_form_data": "extra_form_data",
    "url_params": "url_params",
    "standardized_form_data": "standardizedFormData",
}


# Presentation controls emitted sparsely by chart mappers need three-way update
# semantics: omitted preserves saved native state, an explicit value replaces
# it, and explicit ``None``/``False`` clears a truthy saved value when the mapper
# has no canonical false/null representation. Required query roles are absent:
# a replacement config owns those through the plugin contract. Optional grouping
# and ordering retain saved state unless their modeled fields are supplied.
# Paths below also cover nested axis/legend models so an omitted nested property
# is not mistaken for an explicit clear of the whole control.
_MODELED_UPDATE_CONTROL_PATHS: dict[str, dict[str, tuple[tuple[str, ...], ...]]] = {
    "GaugeChartConfig": {
        key: ((key,),)
        for key in (
            "sort_by_metric",
            "row_limit",
            "min_val",
            "max_val",
            "color_scheme",
            "font_size",
            "number_format",
            "currency_format",
            "value_formatter",
            "start_angle",
            "end_angle",
            "show_pointer",
            "animation",
            "show_axis_tick",
            "show_split_line",
            "split_number",
            "show_progress",
            "overlap",
            "round_cap",
            "intervals",
            "interval_color_indices",
            "time_range",
            "granularity_sqla",
        )
    },
    "BubbleChartConfig": {
        "series": (("series",),),
        "row_limit": (("row_limit",),),
        "color_scheme": (("color_scheme",),),
    },
    "PieChartConfig": {
        "color_scheme": (("color_scheme",),),
        "show_labels": (("show_labels",),),
        "show_legend": (("show_legend",),),
        "legendOrientation": (("legend_orientation",),),
        "label_type": (("label_type",),),
        "number_format": (("number_format",),),
        "date_format": (("date_format",),),
        "sort_by_metric": (("sort_by_metric",),),
        "row_limit": (("row_limit",),),
        "donut": (("donut",),),
        "show_total": (("show_total",),),
        "labels_outside": (("labels_outside",),),
        "outerRadius": (("outer_radius",),),
        "innerRadius": (("inner_radius",),),
        "currency_format": (("currency_format",),),
    },
    "RadarChartConfig": {
        "groupby": (("groupby",),),
        "row_limit": (("row_limit",),),
        "color_scheme": (("color_scheme",),),
    },
    "HeatmapChartConfig": {
        "normalize_across": (("normalize_across",),),
        "normalized": (("normalized",),),
        "row_limit": (("row_limit",),),
    },
    "FunnelChartConfig": {
        key: ((key,),) for key in ("sort_by_metric", "row_limit", "color_scheme")
    },
    "TableChartConfig": {
        "order_by_cols": (("sort_by",),),
        "row_limit": (("row_limit",),),
        "color_scheme": (("color_scheme",),),
        "column_config": (("column_config",),),
    },
    "XYChartConfig": {
        "series_limit_metric": (("series_limit_metric",), ("timeseries_limit_metric",)),
        "timeseries_limit_metric": (
            ("series_limit_metric",),
            ("timeseries_limit_metric",),
        ),
        "groupby": (("group_by",),),
        "row_limit": (("row_limit",),),
        "series_limit": (("series_limit",),),
        "stack": (("stacked",),),
        "orientation": (("orientation",),),
        "x_axis_title": (("x_axis", "title"),),
        "x_axis_format": (("x_axis", "format"),),
        "y_axis_title": (("y_axis", "title"),),
        "y_axis_format": (("y_axis", "format"),),
        "y_axis_scale": (("y_axis", "scale"),),
        "show_legend": (("legend", "show"),),
        "legendOrientation": (("legend", "position"), ("legend_orientation",)),
        "x_axis_time_format": (("x_axis_time_format",),),
        "show_value": (("show_value",),),
        "currency_format": (("currency_format",),),
        "color_scheme": (("color_scheme",),),
    },
    "HistogramChartConfig": {
        "bins": (("bins",),),
        "normalize": (("normalize",),),
        "cumulative": (("cumulative",),),
        "row_limit": (("row_limit",),),
    },
    "BoxPlotChartConfig": {
        "whiskerOptions": (
            ("whisker_type",),
            ("percentile_low",),
            ("percentile_high",),
        ),
        "row_limit": (("row_limit",),),
        "number_format": (("number_format",),),
        "date_format": (("date_format",),),
    },
    "GanttChartConfig": {
        "tooltip_columns": (("tooltip_columns",),),
        "tooltip_metrics": (("tooltip_metrics",),),
        "order_by_cols": (("order_by",),),
        "row_limit": (("row_limit",),),
    },
    "SankeyChartConfig": {
        "sort_by_metric": (("sort_by_metric",),),
        "row_limit": (("row_limit",),),
        "color_scheme": (("color_scheme",),),
    },
    "WaterfallChartConfig": {
        "show_total": (("show_total",),),
        "show_legend": (("show_legend",),),
        "increase_label": (("increase_label",),),
        "decrease_label": (("decrease_label",),),
        "total_label": (("total_label",),),
        "x_axis_time_format": (("x_axis_time_format",),),
        "y_axis_format": (("y_axis_format",),),
        "currency_format": (("currency_format",),),
        "row_limit": (("row_limit",),),
    },
    "BigNumberChartConfig": {
        "subheader": (("subheader",),),
        "y_axis_format": (("y_axis_format",),),
        "time_format": (("time_format",),),
        "currency_format": (("currency_format",),),
        "color_scheme": (("color_scheme",),),
        "start_y_axis_at_zero": (("start_y_axis_at_zero",),),
        "compare_lag": (("compare_lag",),),
        "aggregation": (("aggregation",),),
    },
    "HandlebarsChartConfig": {
        "row_limit": (("row_limit",),),
        "order_desc": (("order_desc",),),
        "styleTemplate": (("style_template",),),
    },
    "PivotTableChartConfig": {
        "aggregateFunction": (("aggregate_function",),),
        "rowTotals": (("show_row_totals",),),
        "colTotals": (("show_column_totals",),),
        "transposePivot": (("transpose",),),
        "combineMetric": (("combine_metric",),),
        "valueFormat": (("value_format",),),
        "date_format": (("date_format",),),
        "currency_format": (("currency_format",),),
        "row_limit": (("row_limit",),),
    },
    "InteractivePivotChartConfig": {
        "order_desc": (("sort_descending",),),
        "row_limit": (("row_limit",),),
        "rowGroupCounts": (("show_row_group_counts",),),
        "rowTotals": (("show_row_totals",),),
        "colTotals": (("show_column_totals",),),
        "colSubTotals": (("show_column_subtotals",),),
        "valueFormat": (("value_format",),),
        "date_format": (("date_format",),),
        "currency_format": (("currency_format",),),
        "colOrder": (("column_sort",),),
        "allow_render_html": (("allow_render_html",),),
        "expand_pivot_groups": (("expand_pivot_groups",),),
        "time_compare": (("comparison_period",),),
        "comparison_type": (("comparison_type",),),
    },
    "MixedTimeseriesChartConfig": {
        "zoomable": (),
        "rich_tooltip": (),
        "yAxisIndex": (),
        "yAxisIndexB": (),
        "groupby": (("group_by",),),
        "groupby_b": (("group_by_secondary",),),
        "seriesType": (("primary_kind",),),
        "area": (("primary_kind",),),
        "seriesTypeB": (("secondary_kind",),),
        "areaB": (("secondary_kind",),),
        "show_legend": (("show_legend",),),
        "legendOrientation": (("legend_orientation",),),
        "show_value": (("show_value",),),
        "color_scheme": (("color_scheme",),),
        "currency_format": (("currency_format",),),
        "currency_format_secondary": (("currency_format_secondary",),),
        "x_axis_title": (("x_axis", "title"),),
        "x_axis_time_format": (("x_axis", "format"),),
        "y_axis_title": (("y_axis", "title"),),
        "y_axis_format": (("y_axis", "format"),),
        "logAxis": (("y_axis", "scale"),),
        "yAxisTitleSecondary": (("y_axis_secondary", "title"),),
        "y_axis_format_secondary": (("y_axis_secondary", "format"),),
        "logAxisSecondary": (("y_axis_secondary", "scale"),),
        "row_limit": (("row_limit",),),
    },
}


def _model_path_was_set(config: Any, path: tuple[str, ...]) -> bool:
    """Return whether every component of a Pydantic model path was supplied."""
    current = config
    for field_name in path:
        if field_name not in getattr(current, "model_fields_set", set()):
            return False
        current = getattr(current, field_name, None)
        if current is None:
            # An explicit null parent clears all of its mapped descendants.
            return True
    return True


def _apply_modeled_update_semantics(
    existing_form_data: Mapping[str, Any],
    new_form_data: dict[str, Any],
    config: Any,
) -> set[str]:
    """Preserve truly omitted modeled controls and return explicit clears."""
    explicit_clears: set[str] = set()
    controls = _MODELED_UPDATE_CONTROL_PATHS.get(type(config).__name__, {})
    for form_key, paths in controls.items():
        if any(_model_path_was_set(config, path) for path in paths):
            if form_key not in new_form_data:
                explicit_clears.add(form_key)
            continue
        if form_key in existing_form_data:
            new_form_data[form_key] = existing_form_data[form_key]
        else:
            new_form_data.pop(form_key, None)
    return explicit_clears


_TEMPORAL_FORM_DATA_KEYS = frozenset(
    {
        "granularity",
        "granularity_sqla",
        "since",
        "time_grain",
        "time_grain_sqla",
        "time_range",
        "until",
    }
)


def _is_temporal_filter(filter_: Any) -> bool:
    """Return whether a native, adhoc, or legacy filter carries a time range."""
    return isinstance(filter_, dict) and (
        filter_.get("operator") == FilterOperator.TEMPORAL_RANGE.value
        or filter_.get("op") == FilterOperator.TEMPORAL_RANGE.value
        or filter_.get("col") in {"__time_col", "__time_grain", "__time_range"}
    )


def _without_temporal_filters(value: Any) -> Any:
    """Copy a filter list without temporal predicates, preserving other shapes."""
    if not isinstance(value, list):
        return value
    return [filter_ for filter_ in value if not _is_temporal_filter(filter_)]


def _scrub_temporal_form_data(form_data: Mapping[str, Any]) -> dict[str, Any]:
    """Remove every source capable of reconstructing explicitly cleared time state."""
    scrubbed = dict(form_data)
    for key in _TEMPORAL_FORM_DATA_KEYS:
        scrubbed.pop(key, None)
    scrubbed.pop(MCP_DASHBOARD_TIME_FILTER_SUBJECT, None)

    for key in ("adhoc_filters", "extra_filters", "filters"):
        if key in scrubbed:
            scrubbed[key] = _without_temporal_filters(scrubbed[key])

    extra_form_data = scrubbed.get("extra_form_data")
    if isinstance(extra_form_data, dict):
        cleaned_extra = dict(extra_form_data)
        for key in _TEMPORAL_FORM_DATA_KEYS:
            cleaned_extra.pop(key, None)
        for key in ("adhoc_filters", "extra_filters", "filters"):
            if key in cleaned_extra:
                cleaned_extra[key] = _without_temporal_filters(cleaned_extra[key])
        scrubbed["extra_form_data"] = cleaned_extra
    elif extra_form_data is None:
        scrubbed.pop("extra_form_data", None)
    return scrubbed


# One bounded registry owns state that may survive a form-data replacement.
# Query roles and plugin-specific controls are deliberately absent. This keeps
# cross-viz transitions preview/save-safe without chart-by-chart allowlists that
# can drift as new plugins are registered.
FORM_DATA_UPDATE_PRESERVE_KEYS: dict[str, frozenset[str]] = {
    "envelope": frozenset(
        {
            "dashboardId",
            "dashboards",
            "datasource",
            "extra_form_data",
            "semantic_selection_sources",
            "semantic_selection_version",
            "slice_id",
            "slice_name",
            "standardizedFormData",
            "url_params",
        }
    ),
    "presentation": frozenset(
        {
            "color_scheme",
            "currency_format",
            "date_format",
            "legendOrientation",
            "linear_color_scheme",
            "number_format",
            "show_legend",
        }
    ),
    "filters": frozenset({"adhoc_filters", "extra_filters", "filters"}),
    "time": frozenset(
        {
            "granularity_sqla",
            "since",
            "time_grain_sqla",
            "time_range",
            "until",
        }
    ),
}
_FORM_DATA_UPDATE_PRESERVE_KEYS = frozenset().union(
    *FORM_DATA_UPDATE_PRESERVE_KEYS.values()
)


_SAVED_PREDICATE_FORM_DATA_KEYS = frozenset(
    {"adhoc_filters", "extra_filters", "filters", "having", "where"}
)


def _merge_preserved_adhoc_filters(
    existing_form_data: Mapping[str, Any],
    new_form_data: Mapping[str, Any],
    *,
    drop_existing_temporal: bool,
) -> list[Any] | None:
    """Merge omitted structured filters while removing stale time bindings."""
    previous = existing_form_data.get("adhoc_filters")
    generated = new_form_data.get("adhoc_filters")
    if not isinstance(previous, list):
        return list(generated) if isinstance(generated, list) else None

    previous_binding = existing_form_data.get(MCP_DASHBOARD_TIME_FILTER_SUBJECT)
    new_binding = new_form_data.get(MCP_DASHBOARD_TIME_FILTER_SUBJECT)
    merged: list[Any] = []
    for filter_ in previous:
        is_temporal = (
            isinstance(filter_, dict)
            and filter_.get("operator") == FilterOperator.TEMPORAL_RANGE.value
        )
        stale_generated_binding = (
            is_temporal
            and previous_binding
            and previous_binding != new_binding
            and filter_.get("subject") == previous_binding
            and filter_.get("comparator") == NO_TIME_RANGE
        )
        if (drop_existing_temporal and is_temporal) or stale_generated_binding:
            continue
        merged.append(filter_)

    for filter_ in generated if isinstance(generated, list) else []:
        if isinstance(filter_, dict):
            same_filter = any(
                isinstance(previous_filter, dict)
                and previous_filter.get("clause") == filter_.get("clause")
                and previous_filter.get("expressionType")
                == filter_.get("expressionType")
                and previous_filter.get("subject") == filter_.get("subject")
                and previous_filter.get("operator") == filter_.get("operator")
                for previous_filter in merged
            )
            if same_filter:
                continue
        elif filter_ in merged:
            continue
        merged.append(filter_)
    return merged


def _merge_allowlisted_form_data(
    existing_form_data: Mapping[str, Any],
    new_form_data: Mapping[str, Any],
) -> dict[str, Any]:
    """Start from mapped target state and add only registry-approved omissions."""
    merged = dict(new_form_data)
    for key in _FORM_DATA_UPDATE_PRESERVE_KEYS:
        if key not in merged and key in existing_form_data:
            merged[key] = existing_form_data[key]
    return merged


def merge_form_data_for_update(
    existing_form_data: dict[str, Any],
    new_form_data: dict[str, Any],
    config: Any,
    *,
    dataset_rebind: bool = False,
) -> dict[str, Any]:
    """Merge mapped updates without leaking query roles across visualizations.

    Same-viz updates retain native controls outside the simplified MCP schema by
    starting from saved form data. Cross-viz updates remain bounded by the
    shared preservation registry. Explicit clears are applied last.

    A dataset rebind prunes every dataset-bound role from the saved state and
    then merges as a same-dataset update, unless the owning plugin declares a
    strict rebind contract (``strict_dataset_rebind``), in which case its
    ``merge_update_form_data`` hook receives ``dataset_rebind=True``. Plugins
    that declare ``owns_update_merge`` merge same-viz updates themselves;
    every other update takes the shared overlay and then the plugin's
    ``finalize_update_form_data`` hook.
    """
    from superset.mcp_service.chart.registry import plugin_for_viz_type

    plugin = plugin_for_viz_type(new_form_data.get("viz_type"))
    if dataset_rebind and not (plugin is not None and plugin.strict_dataset_rebind):
        existing_form_data = scrub_dataset_bound_form_data(
            existing_form_data,
            target_viz_type=new_form_data.get("viz_type"),
        )
        dataset_rebind = False

    same_viz = existing_form_data.get("viz_type") == new_form_data.get("viz_type")
    if same_viz and plugin is not None and (dataset_rebind or plugin.owns_update_merge):
        plugin_merged = plugin.merge_update_form_data(
            existing_form_data,
            new_form_data,
            config,
            dataset_rebind=dataset_rebind,
        )
        if plugin_merged is not None:
            return plugin_merged
    if dataset_rebind:
        # A strict rebind never inherits saved state the plugin did not merge.
        return dict(new_form_data)

    merged = overlay_update_form_data(existing_form_data, new_form_data, config)
    if plugin is not None:
        merged = plugin.finalize_update_form_data(
            existing_form_data, new_form_data, merged, config
        )
    return merged


def overlay_update_form_data(  # noqa: C901
    existing_form_data: dict[str, Any],
    new_form_data: dict[str, Any],
    config: Any,
) -> dict[str, Any]:
    """Overlay a same-dataset update on the saved state with shared semantics."""
    same_viz = existing_form_data.get("viz_type") == new_form_data.get("viz_type")
    explicit_control_clears = (
        _apply_modeled_update_semantics(existing_form_data, new_form_data, config)
        if same_viz
        else set()
    )
    if same_viz:
        from superset.mcp_service.chart.registry import (
            query_role_keys_for_viz_type,
        )

        # Strip every target-owned query role first, then overlay the mapper's
        # complete replacement. This removes mutually exclusive aliases (for
        # example Pie ``metrics`` vs ``metric`` and raw vs aggregate table
        # roles) without dropping unmodeled native presentation controls.
        query_role_keys = query_role_keys_for_viz_type(
            str(new_form_data.get("viz_type"))
        )
        merged = {
            key: value
            for key, value in existing_form_data.items()
            if key not in query_role_keys
        }
        merged.update(new_form_data)
    else:
        merged = _merge_allowlisted_form_data(existing_form_data, new_form_data)

    for key in explicit_control_clears:
        merged.pop(key, None)

    fields_set: set[str] = getattr(config, "model_fields_set", set())
    requested_filters = getattr(config, "filters", None)
    if requested_filters is not None:
        # Legacy ``filters``/``where``/``having`` are reconstructed into adhoc
        # filters at query time, so an explicit clear or replacement removes
        # every saved source the new form data does not set itself.
        for key in _SAVED_PREDICATE_FORM_DATA_KEYS - new_form_data.keys():
            merged.pop(key, None)
    else:
        filters = _merge_preserved_adhoc_filters(
            existing_form_data,
            new_form_data,
            drop_existing_temporal=bool({"temporal_column", "time_range"} & fields_set),
        )
        if filters is not None:
            merged["adhoc_filters"] = filters
    return merged


def retain_mixed_timeseries_secondary_update_state(
    existing_form_data: Mapping[str, Any],
    new_form_data: Mapping[str, Any],
    config: MixedTimeseriesChartConfig | None = None,
) -> dict[str, Any]:
    """Return saved query-B controls a same-viz Mixed Timeseries update keeps.

    Query B inherits unsuffixed controls only when the suffixed key is absent.
    Preserve explicit native clears for controls the typed mapper did not
    replace, so []/None never turns into accidental inheritance from query A.
    Valid modeled secondary controls and comparison state are also retained;
    malformed controls and stale replacement roles remain fail-closed.
    """
    from superset.common.form_data_query_context import (
        MIXED_TIMESERIES_SECONDARY_QUERY_KEYS,
    )

    fields_set = config.model_fields_set if config is not None else set()
    replaced: set[str] = set()
    for fields, keys in (
        (
            {"group_by_secondary"},
            {"groupby_b", "columns_b", "all_columns_b", "series_columns_b"},
        ),
        (
            {"filters_secondary", "adhoc_filters_b"},
            {"adhoc_filters_b", "filters_b", "extra_filters_b", "where_b", "having_b"},
        ),
        ({"orderby_b"}, {"orderby_b", "order_by_cols_b"}),
        (
            {"series_limit_metric_b", "timeseries_limit_metric_b"},
            {"series_limit_metric_b", "timeseries_limit_metric_b"},
        ),
    ):
        if fields & fields_set:
            replaced.update(keys)
    retained: dict[str, Any] = {}
    for key in MIXED_TIMESERIES_SECONDARY_QUERY_KEYS - replaced:
        if key in new_form_data or key not in existing_form_data:
            continue
        value = existing_form_data[key]
        is_explicit_clear = value is None or value in ([], {}, "")
        is_valid_comparison = key == "comparison_type_b" and value in {
            "values",
            "difference",
            "percentage",
            "ratio",
        }
        is_valid_list_state = key in {
            "adhoc_filters_b",
            "annotation_layers_b",
            "time_compare_b",
        } and isinstance(value, list)
        is_valid_native_control = (
            key in {"truncate_metric_b", "group_others_when_limit_reached_b"}
            and isinstance(value, bool)
            or key in {"where_b", "having_b"}
            and isinstance(value, str)
            or key
            in {
                "series_columns_b",
                "columns_b",
                "order_by_cols_b",
                "filters_b",
                "extra_filters_b",
            }
            and isinstance(value, list)
            or key in {"custom_params_b", "extra_form_data_b"}
            and isinstance(value, dict)
        )
        is_valid_modeled_control = False
        if field := MixedTimeseriesChartConfig.model_fields.get(
            {"groupby_b": "group_by_secondary"}.get(key, key)
        ):
            try:
                validation_value = value
                if key in {"series_limit_metric_b", "timeseries_limit_metric_b"}:
                    # Validate the native wire representation as a metric while
                    # retaining the original saved name or adhoc object.
                    validation_value = XYChartConfig.coerce_series_ranking_metric(value)
                TypeAdapter(field.rebuild_annotation()).validate_python(
                    validation_value
                )
                is_valid_modeled_control = True
            except ValueError:
                pass
        if (
            is_explicit_clear
            or is_valid_comparison
            or is_valid_list_state
            or is_valid_modeled_control
            or is_valid_native_control
        ):
            retained[key] = value
    return retained


def _physical_axis_name(axis: Any) -> str | None:
    """Resolve saved physical axis references without treating SQL as a column."""
    if isinstance(axis, str):
        return axis
    if isinstance(axis, Mapping):
        if isinstance(name := axis.get("column_name"), str):
            return name
        expression = axis.get("sqlExpression")
        if (
            axis.get("columnType") == "BASE_AXIS"
            and isinstance(expression, str)
            and (axis.get("isColumnReference") is True or expression.isidentifier())
            and axis.get("label") == expression
        ):
            return expression
    return None


def _retain_axis_time_binding(
    existing: Mapping[str, Any],
    merged: dict[str, Any],
    config: XYChartConfig | MixedTimeseriesChartConfig,
) -> None:
    """Keep native binding/absence on grain edits and restated axis selections."""
    fields = config.model_fields_set
    old_subject = (
        existing.get(MCP_DASHBOARD_TIME_FILTER_SUBJECT)
        or existing.get("granularity_sqla")
        or _physical_axis_name(existing.get("x_axis"))
    )
    column_changed = "temporal_column" in fields and (
        config.temporal_column is None or config.temporal_column != old_subject
    )
    axis_changed = config.x is not None and config.x.name != _physical_axis_name(
        existing.get("x_axis")
    )
    keys: list[str] = []
    if not column_changed and not axis_changed:
        keys.extend(
            (
                "granularity_sqla",
                MCP_DASHBOARD_TIME_FILTER_SUBJECT,
                "x_axis_sort_series_type",
                "x_axis_sort_series_ascending",
            )
        )
    if "time_grain" not in fields:
        if not axis_changed:
            keys.append("time_grain_sqla")
    elif config.time_grain is None:
        merged.pop("time_grain_sqla", None)
    for key in keys:
        if key in existing:
            merged[key] = existing[key]
        else:
            merged.pop(key, None)


def _apply_mixed_primary_time_range(
    existing: Mapping[str, Any],
    merged: dict[str, Any],
    config: MixedTimeseriesChartConfig,
) -> None:
    """Edit one existing A comparator only when its effective bounds stay A-only."""
    if "time_range" not in config.model_fields_set:
        return
    from superset.common.form_data_query_context import (
        retain_mixed_timeseries_secondary_form_data,
    )
    from superset.mcp_service.utils.tool_errors import MCPValidationError
    from superset.utils.core import merge_extra_filters

    guidance = (
        "Cannot apply an A-only time_range to this saved binding. "
        "Use a full configuration in Explore."
    )
    # Query-level bounds override every predicate, while an explicit time
    # column makes the factory remove the axis predicate. Neither can be
    # repaired by a comparator-only edit.
    effective = deepcopy(dict(merged))
    merge_extra_filters(effective)
    if any(
        effective.get(key)
        for key in ("time_range", "since", "until", "granularity", "granularity_sqla")
    ) or (merged.get("extra_form_data") or {}).get("time_range"):
        raise MCPValidationError(guidance)
    temporal = [
        f for f in existing.get("adhoc_filters", []) or [] if _is_temporal_filter(f)
    ]
    subject = existing.get(MCP_DASHBOARD_TIME_FILTER_SUBJECT) or _physical_axis_name(
        existing.get("x_axis")
    )
    matches = [f for f in temporal if f.get("subject") == subject]
    if not matches and len(temporal) == 1:
        matches = temporal
    if len(matches) != 1:
        raise MCPValidationError(guidance)
    subject = matches[0]["subject"]
    filters = deepcopy(merged.get("adhoc_filters") or [])
    targets = [
        f for f in filters if _is_temporal_filter(f) and f.get("subject") == subject
    ]
    if len(targets) != 1:
        raise MCPValidationError(guidance)
    secondary_before = retain_mixed_timeseries_secondary_form_data(merged)
    targets[0]["comparator"] = config.time_range or NO_TIME_RANGE
    candidate = {**merged, "adhoc_filters": filters}
    if retain_mixed_timeseries_secondary_form_data(candidate) != secondary_before:
        raise MCPValidationError(guidance)
    merged["adhoc_filters"] = filters


def finalize_mixed_timeseries_update_form_data(  # noqa: C901
    existing: Mapping[str, Any],
    mapped: Mapping[str, Any],
    merged: dict[str, Any],
    config: MixedTimeseriesChartConfig,
) -> dict[str, Any]:
    """Retain omitted native roles without reviving replaced alias families."""
    merged.update(
        retain_mixed_timeseries_secondary_update_state(existing, mapped, config)
    )
    fields_set = config.model_fields_set
    # Explicit B replacements must also block unsuffixed A aliases from
    # filling the missing keys in retainFormDataSuffix at query time.
    if "orderby_b" in fields_set:
        merged["order_by_cols_b"] = []
    if {"series_limit_metric_b", "timeseries_limit_metric_b"} & fields_set:
        for key in ("series_limit_metric_b", "timeseries_limit_metric_b"):
            if key not in fields_set:
                merged[key] = None
    _retain_mixed_temporal_filters(existing, mapped, merged, config)
    _apply_mixed_primary_time_range(existing, merged, config)
    primary_families: tuple[tuple[set[str], set[str]], ...] = (
        ({"group_by"}, {"columns", "series_columns", "series"}),
        (
            set(),
            {
                "orderby",
                "order_by_cols",
                "series_limit_metric",
                "timeseries_limit_metric",
            },
        ),
    )
    for fields, keys in primary_families:
        if not fields & fields_set:
            for key in keys & existing.keys():
                merged[key] = existing[key]

    for key in ("metrics", "metrics_b"):
        previous = existing.get(key)
        if not isinstance(previous, list):
            continue
        merged[key] = [
            next((old for old in previous if _same_native_metric(old, metric)), metric)
            for metric in merged.get(key, [])
        ]
    return merged


def _retain_mixed_temporal_filters(  # noqa: C901
    existing: Mapping[str, Any],
    mapped: Mapping[str, Any],
    merged: dict[str, Any],
    config: MixedTimeseriesChartConfig | XYChartConfig,
    *,
    secondary: bool = True,
) -> None:
    """Apply caller time edits to native predicates, never inferred default ranges."""
    fields_set = config.model_fields_set
    for suffix, filter_fields, column_field in (
        ("", {"filters"}, "temporal_column"),
        ("_b", {"filters_secondary", "adhoc_filters_b"}, "granularity_sqla_b"),
    ):
        if suffix and not secondary:
            continue
        key = f"adhoc_filters{suffix}"
        if suffix and key in fields_set:
            # Native filters are the complete Query B predicate state, unlike
            # simplified filters_secondary, which cannot express time ranges.
            # Keep an empty list for null too, blocking Query A inheritance.
            merged[key] = config.adhoc_filters_b or []
            continue
        previous = existing.get(key)
        if not isinstance(previous, list):
            continue
        replace_filters = bool(filter_fields & fields_set) and (
            bool(suffix) or config.filters is not None
        )
        range_field = f"time_range{suffix}"
        range_set = range_field in fields_set and not (not suffix and secondary)
        column_set = column_field in fields_set
        if not replace_filters and not range_set and not column_set:
            continue
        temporal = [
            dict(filter_) for filter_ in previous if _is_temporal_filter(filter_)
        ]
        if not temporal:
            continue
        column = getattr(config, column_field) if column_set else None
        old_subject = (
            existing.get(f"{MCP_DASHBOARD_TIME_FILTER_SUBJECT}{suffix}")
            or existing.get(f"granularity_sqla{suffix}")
            or _physical_axis_name(existing.get("x_axis"))
        )
        if (
            column
            and column != old_subject
            and any(f.get("subject") == column for f in temporal)
        ):
            # The destination already owns a window. Retire the old binding
            # rather than moving a second, silently narrowing predicate onto it.
            temporal = [f for f in temporal if f.get("subject") != old_subject]
        for index, filter_ in enumerate(temporal):
            if (
                column
                and column != old_subject
                and (len(temporal) == 1 or filter_.get("subject") == old_subject)
            ):
                # The new binding wins, but its neutral mapper comparator
                # must not erase the saved range on a column-only edit.
                binding = next(
                    (
                        f
                        for f in mapped.get(key, []) or []
                        if _is_temporal_filter(f) and f.get("subject") == column
                    ),
                    filter_,
                )
                temporal[index] = {
                    **binding,
                    "subject": column,
                    "comparator": filter_.get("comparator", NO_TIME_RANGE),
                }
            if range_set:
                temporal[index]["comparator"] = (
                    getattr(config, range_field) or NO_TIME_RANGE
                )
        if column_set and column is None and not suffix:
            # Explicit null disables the primary dashboard time binding.
            temporal = []
        # A top-level time_range alone does not constrain a categorical query.
        # Keep the actual date predicates, including "No filter" for range clears.
        merged[key] = [
            *(_without_temporal_filters(merged.get(key)) or []),
            *temporal,
        ]


def _same_native_metric(previous: Any, requested: Any) -> bool:
    """Compare query identity and label provenance, not generated UI metadata."""
    if not isinstance(previous, dict) or not isinstance(requested, dict):
        return isinstance(previous, str) and previous == requested
    keys = ("expressionType", "aggregate", "sqlExpression", "label", "hasCustomLabel")
    return all(previous.get(key) == requested.get(key) for key in keys) and (
        (previous.get("column") or {}).get("column_name")
        == (requested.get("column") or {}).get("column_name")
    )


def finalize_sunburst_update_form_data(  # noqa: C901
    existing_form_data: Mapping[str, Any],
    new_form_data: Mapping[str, Any],
    merged: dict[str, Any],
    config: SunburstChartConfig,
) -> dict[str, Any]:
    """Apply Sunburst omission, explicit-clear and temporal-pair semantics."""
    same_viz = existing_form_data.get("viz_type") == new_form_data.get("viz_type")
    fields_set: set[str] = getattr(config, "model_fields_set", set())
    temporal_fields = {"time_grain", "temporal_column"}
    for field_name, form_key in _SUNBURST_UPDATE_FIELD_KEYS.items():
        if field_name in temporal_fields:
            continue
        if field_name not in fields_set:
            if same_viz:
                if form_key in existing_form_data:
                    merged[form_key] = existing_form_data[form_key]
                else:
                    merged.pop(form_key, None)
            continue

        value = getattr(config, field_name)
        if value is None:
            merged.pop(form_key, None)
            if field_name == "time_range":
                # The generic query-context mapper reconstructs time_range from
                # these legacy keys. A clear must remove all three sources.
                merged.pop("since", None)
                merged.pop("until", None)

    # A null temporal control is an atomic clear. Apply it after every merge so
    # cached/native aliases and extra-form-data overrides cannot recreate time
    # state in QueryContextFactory.
    explicit_temporal_clear = any(
        field_name in fields_set and getattr(config, field_name) is None
        for field_name in ("temporal_column", "time_grain", "time_range")
    )
    if explicit_temporal_clear:
        merged = _scrub_temporal_form_data(merged)

    # Merge the temporal subject and grain as one final-state control pair.
    temporal_set = "temporal_column" in fields_set
    grain_set = "time_grain" in fields_set
    if temporal_set and config.temporal_column is not None:
        merged["granularity_sqla"] = config.temporal_column

    if grain_set and config.time_grain is not None:
        merged["time_grain_sqla"] = config.time_grain.value

    if "time_range" in fields_set and config.time_range is not None:
        merged["time_range"] = config.time_range

    for key in ("extra_form_data", "standardizedFormData", "url_params"):
        if merged.get(key) is None:
            merged.pop(key, None)

    # Do not discard an orphan grain here. The final-form-data validator must
    # see and reject it consistently across immediate, preview-first, and
    # cached update paths instead of letting the query builder silently ignore
    # a request that cannot be represented by the frontend contract.
    return merged


_DATASET_BOUND_FORM_DATA_KEYS = frozenset(
    {
        *_TEMPORAL_FORM_DATA_KEYS,
        MCP_DASHBOARD_TIME_FILTER_SUBJECT,
        "adhoc_filters",
        "annotation_layers",
        "column_config",
        "conditional_formatting",
        "extra_filters",
        "extra_form_data",
        "filters",
        # Legacy top-level free-form SQL predicates are reconstructed into
        # adhoc filters at query time, so they bind columns of the old dataset.
        "having",
        "pivot_table_state",
        "standardizedFormData",
        "temporal_columns_lookup",
        "where",
    }
)

_GANTT_DATASET_ROLE_KEYS = frozenset(
    {
        "end_time",
        "order_by_cols",
        "series",
        "series_columns",
        "start_time",
        "tooltip_columns",
        "tooltip_metrics",
        "y_axis",
    }
)
_DATASET_REBIND_EXTRA_ROLE_CONTRACTS: dict[str, frozenset[str]] = {
    # ``gantt_chart`` is the native ECharts viz type. Keep ``gantt`` for
    # compatibility with pre-release payloads produced by the MCP adapter.
    "gantt_chart": _GANTT_DATASET_ROLE_KEYS,
    "gantt": _GANTT_DATASET_ROLE_KEYS,
    "country_map": frozenset({"entity", "metric", "series_columns"}),
    "world_map": frozenset({"entity", "metric", "secondary_metric", "series_columns"}),
}
_DECK_DATASET_ROLE_KEYS = frozenset(
    {
        "breakpoint_metric",
        "cross_filter_column",
        "dimension",
        "end_spatial",
        "entity",
        "geojson",
        "line_column",
        "line_width",
        "metric",
        "point_radius_fixed",
        "series_columns",
        "size",
        "spatial",
        "start_spatial",
        "tooltip_columns",
        "tooltip_contents",
    }
)


def _dataset_rebind_query_roles(form_data: Mapping[str, Any]) -> frozenset[str]:
    """Return the complete query-role contract or fail closed for an unknown viz."""
    from superset.mcp_service.chart.plugin import QUERY_ROLE_KEYS
    from superset.mcp_service.chart.registry import query_role_keys_for_viz_type

    viz_type = str(form_data.get("viz_type") or "")
    if registered_roles := query_role_keys_for_viz_type(viz_type):
        return QUERY_ROLE_KEYS | registered_roles
    if viz_type.startswith("deck_"):
        return QUERY_ROLE_KEYS | _DECK_DATASET_ROLE_KEYS
    if viz_type in _DATASET_REBIND_EXTRA_ROLE_CONTRACTS:
        return QUERY_ROLE_KEYS | _DATASET_REBIND_EXTRA_ROLE_CONTRACTS[viz_type]
    if not viz_type and not (
        set(form_data) & (QUERY_ROLE_KEYS | _DATASET_BOUND_FORM_DATA_KEYS)
    ):
        # Empty/minimal params occur on old charts and carry no stale dataset
        # references. Canonical identity can be rebound safely.
        return QUERY_ROLE_KEYS
    raise ValueError(
        "Dataset-only rebind is unsupported for visualization "
        f"{viz_type or '<missing>'!r}: no complete dataset role contract is "
        "registered. Provide a typed chart config with the dataset update."
    )


def scrub_dataset_bound_form_data(
    form_data: Mapping[str, Any],
    *,
    target_viz_type: Any = None,
) -> dict[str, Any]:
    """Remove saved values that can reference columns from another dataset.

    When ``target_viz_type`` names a different visualization, the replacement
    starts from the mapped target config and the cross-viz merge inherits only
    the shared preservation registry. The source viz's role contract is then
    irrelevant, so only registry keys that are not dataset-bound are kept.
    """
    source_viz_type = form_data.get("viz_type")
    if target_viz_type is not None and target_viz_type != source_viz_type:
        return {
            key: value
            for key, value in form_data.items()
            if key == "viz_type"
            or (
                key in _FORM_DATA_UPDATE_PRESERVE_KEYS
                and key not in _DATASET_BOUND_FORM_DATA_KEYS
            )
        }
    query_roles = _dataset_rebind_query_roles(form_data)
    return {
        key: value
        for key, value in form_data.items()
        if key not in query_roles and key not in _DATASET_BOUND_FORM_DATA_KEYS
    }


def map_funnel_config(config: FunnelChartConfig) -> dict[str, Any]:
    """Map funnel config to Superset form_data (viz_type ``funnel``).

    Matches the frontend Funnel buildQuery contract: a single ``groupby``
    dimension (the funnel stages) and one ``metric``; when ``sort_by_metric``
    is set the query orders by that metric descending.
    """
    form_data: dict[str, Any] = {
        "viz_type": "funnel",
        "groupby": [config.dimension.name],
        "metric": create_metric_object(config.metric),
        "sort_by_metric": config.sort_by_metric,
        "row_limit": config.row_limit,
        "color_scheme": config.color_scheme or "supersetColors",
    }
    _add_adhoc_filters(form_data, config.filters)
    return form_data


def map_heatmap_config(config: HeatmapChartConfig) -> dict[str, Any]:
    """Map heatmap config to Superset form_data (viz_type ``heatmap_v2``).

    Matches the frontend Heatmap buildQuery contract: an ``x_axis`` column and
    a single ``groupby`` Y column form the two axes, one ``metric`` colours
    the cells, and ``normalize_across`` selects the rank-normalization range.
    The Y axis is a single-select ``groupby`` (not a list).
    """
    form_data: dict[str, Any] = {
        "viz_type": "heatmap_v2",
        "x_axis": config.x_axis.name,
        "groupby": config.y_axis.name,
        "metric": create_metric_object(config.metric),
        "normalize_across": config.normalize_across,
        "normalized": config.normalized,
        "row_limit": config.row_limit,
    }
    _add_adhoc_filters(form_data, config.filters)
    return form_data


def map_radar_config(config: RadarChartConfig) -> dict[str, Any]:
    """Map radar config to Superset form_data (viz_type ``radar``).

    Matches the frontend Radar buildQuery contract: multiple ``metrics`` form
    the axes and an optional ``groupby`` list splits the data into one polygon
    per category. ``sort_by_metric`` makes the shared query builder order by
    the first metric descending (as ``Radar/buildQuery.ts`` does), so a
    row_limit keeps the top-N polygons deterministically.
    """
    form_data: dict[str, Any] = {
        "viz_type": "radar",
        "metrics": [create_metric_object(m) for m in config.metrics],
        "groupby": [g.name for g in (config.groupby or [])],
        "sort_by_metric": True,
        "row_limit": config.row_limit,
        "color_scheme": config.color_scheme or "supersetColors",
    }
    _add_adhoc_filters(form_data, config.filters)
    return form_data


def map_sankey_config(config: SankeyChartConfig) -> dict[str, Any]:
    """Map sankey config to Superset form_data (viz_type ``sankey_v2``).

    Matches the frontend Sankey buildQuery contract: a ``source`` and
    ``target`` column form the edges and one ``metric`` weights each edge.

    ``source`` and ``target`` are the control names the frontend reads. On the
    backend, ``_sankey_query`` in ``superset/common/form_data_query_context.py``
    builds the query from them: it groups by source and target and, when a row
    limit is set, orders by the metric descending (only when
    ``sort_by_metric`` is set) followed by source and target ascending.
    ``groupby`` is emitted as well, as every sibling mapper does, because MCP
    helpers such as ``resolve_groupby`` read grouping columns from ``groupby``
    and have no alias for ``source``/``target``.
    """
    form_data: dict[str, Any] = {
        "viz_type": "sankey_v2",
        "source": config.source.name,
        "target": config.target.name,
        "groupby": [config.source.name, config.target.name],
        "metric": create_metric_object(config.metric),
        "sort_by_metric": config.sort_by_metric,
        "row_limit": config.row_limit,
        "color_scheme": config.color_scheme or "supersetColors",
    }
    # Ordering is not set here: _sankey_query derives it from sort_by_metric,
    # source and target when it builds the query.
    _add_adhoc_filters(form_data, config.filters)
    return form_data


def map_histogram_config(config: "HistogramChartConfig") -> dict[str, Any]:
    """Map histogram config to Superset form_data (viz_type histogram_v2).

    Matches the frontend Histogram buildQuery contract: a single ``column``
    string to bin, ``groupby`` name list for series, plus bins/normalize/
    cumulative passed straight through to the histogram post-processing
    operator.
    """
    form_data: dict[str, Any] = {
        "viz_type": "histogram_v2",
        "column": config.column.name,
        "groupby": [g.name for g in (config.groupby or [])],
        "bins": config.bins,
        "normalize": config.normalize,
        "cumulative": config.cumulative,
        "row_limit": config.row_limit,
    }
    _add_adhoc_filters(form_data, config.filters)
    return form_data


# The exact strings the frontend boxplotOperator understands; the percentile
# variant must match its PERCENTILE_REGEX: "<low>/<high> percentiles".
_WHISKER_TYPE_TO_OPTION = {
    "tukey": "Tukey",
    "min_max": "Min/max (no outliers)",
}


def map_box_plot_config(config: "BoxPlotChartConfig") -> dict[str, Any]:
    """Map box plot config to Superset form_data (viz_type box_plot).

    Matches the frontend BoxPlot buildQuery contract: ``columns`` are the
    distribute-across values (one box per value), ``groupby`` the series
    dimensions, and ``whiskerOptions`` one of the strings the
    boxplotOperator post-processor parses.
    """
    if config.whisker_type == "percentile":
        whisker_options = (
            f"{config.percentile_low}/{config.percentile_high} percentiles"
        )
    else:
        whisker_options = _WHISKER_TYPE_TO_OPTION[config.whisker_type]

    form_data: dict[str, Any] = {
        "viz_type": "box_plot",
        "columns": [c.name for c in config.distribute_across],
        "groupby": [d.name for d in (config.dimensions or [])],
        "metrics": [create_metric_object(m) for m in config.metrics],
        "whiskerOptions": whisker_options,
        "row_limit": config.row_limit,
        "number_format": config.number_format,
        "date_format": config.date_format,
    }
    _add_adhoc_filters(form_data, config.filters)
    return form_data


def map_waterfall_config(config: WaterfallChartConfig) -> dict[str, Any]:
    """Map waterfall config to Superset form_data (viz_type waterfall).

    Matches the frontend Waterfall buildQuery contract: a single ``x_axis``
    column, an optional single-select ``groupby`` breakdown, and one
    ``metric``; the query orders by the axis columns ascending, which the
    frontend derives from these keys.
    """
    form_data: dict[str, Any] = {
        "viz_type": "waterfall",
        "x_axis": config.x_axis.name,
        "groupby": [config.breakdown.name] if config.breakdown else [],
        "metric": create_metric_object(config.metric),
        "show_total": config.show_total,
        "show_legend": config.show_legend,
        "increase_label": config.increase_label,
        "decrease_label": config.decrease_label,
        "total_label": config.total_label,
        "x_axis_time_format": config.x_axis_time_format,
        "y_axis_format": config.y_axis_format,
        "row_limit": config.row_limit,
    }
    # Bucket a temporal x_axis: the grain (time_grain_sqla) needs the temporal
    # column it applies to (granularity_sqla), mirroring the xy path's
    # configure_temporal_handling and the frontend buildQuery's
    # `x_axis || granularity_sqla`. Providing time_grain signals temporal
    # intent; Superset ignores both for a non-temporal column.
    if config.time_grain:
        form_data["time_grain_sqla"] = config.time_grain.value
        form_data["granularity_sqla"] = config.x_axis.name
    add_currency_format(form_data, config.currency_format)
    _add_adhoc_filters(form_data, config.filters)
    return form_data


def map_gantt_config(config: GanttChartConfig) -> dict[str, Any]:
    """Map typed Gantt config to the exact ECharts Gantt form-data contract."""
    form_data: dict[str, Any] = {
        "viz_type": "gantt_chart",
        "start_time": config.start_time.name,
        "end_time": config.end_time.name,
        "y_axis": config.category.name,
        "tooltip_columns": [column.name for column in config.tooltip_columns],
        "tooltip_metrics": [
            create_metric_object(metric) for metric in config.tooltip_metrics
        ],
        "order_by_cols": [
            json.dumps([order.column, order.ascending]) for order in config.order_by
        ],
        "row_limit": config.row_limit,
    }
    if config.series is not None:
        form_data["series"] = config.series.name
    elif "series" in config.model_fields_set:
        # Preserve explicit removal intent for update merges. Native Gantt treats
        # null the same as an absent series control.
        form_data["series"] = None
    if config.time_range is not None:
        form_data["time_range"] = config.time_range

    # Only explicitly supplied presentation fields are persisted. Update paths
    # merge native values for omitted controls; fresh charts use frontend defaults.
    presentation_fields = {
        "color_scheme": ("color_scheme", config.color_scheme),
        "show_legend": ("show_legend", config.show_legend),
        "legend_orientation": ("legendOrientation", config.legend_orientation),
        "legend_type": ("legendType", config.legend_type),
        "legend_margin": ("legendMargin", config.legend_margin),
        "legend_sort": ("legendSort", config.legend_sort),
        "zoomable": ("zoomable", config.zoomable),
        "subcategories": ("subcategories", config.subcategories),
        "show_extra_controls": (
            "show_extra_controls",
            config.show_extra_controls,
        ),
        "x_axis_time_bounds": (
            "x_axis_time_bounds",
            list(config.x_axis_time_bounds) if config.x_axis_time_bounds else None,
        ),
        "x_axis_time_format": ("x_axis_time_format", config.x_axis_time_format),
        "tooltip_time_format": ("tooltipTimeFormat", config.tooltip_time_format),
        "tooltip_values_format": (
            "tooltipValuesFormat",
            config.tooltip_values_format,
        ),
        "x_axis_title": ("x_axis_title", config.x_axis_title),
        "x_axis_title_margin": (
            "x_axis_title_margin",
            config.x_axis_title_margin,
        ),
        "y_axis_title": ("y_axis_title", config.y_axis_title),
        "y_axis_title_margin": (
            "y_axis_title_margin",
            config.y_axis_title_margin,
        ),
    }
    for field_name, (form_key, value) in presentation_fields.items():
        if field_name in config.model_fields_set:
            form_data[form_key] = value

    _add_adhoc_filters(form_data, config.filters)
    temporal_binding = config.temporal_column or config.start_time.name
    if temporal_binding:
        _ensure_generated_temporal_binding(form_data, temporal_binding)
        if config.time_range:
            for filter_ in form_data.get("adhoc_filters", []):
                if (
                    isinstance(filter_, dict)
                    and filter_.get("operator") == FilterOperator.TEMPORAL_RANGE.value
                    and filter_.get("subject") == temporal_binding
                    and filter_.get("comparator") == NO_TIME_RANGE
                ):
                    filter_["comparator"] = config.time_range
    return form_data


def map_big_number_config(
    config: BigNumberChartConfig, dataset_id: int | str | None = None
) -> dict[str, Any]:
    """Map big number chart config to Superset form_data."""
    # Determine viz_type: big_number (with trendline) or big_number_total
    time_column = config.trendline_time_column
    viz_type = "big_number" if time_column else "big_number_total"

    metric = create_metric_object(config.metric)
    form_data: dict[str, Any] = {
        "viz_type": viz_type,
        "metric": metric,
    }

    if config.subheader:
        form_data["subheader"] = config.subheader

    if config.y_axis_format:
        form_data["y_axis_format"] = config.y_axis_format

    add_color_scheme(form_data, config.color_scheme)
    add_currency_format(form_data, config.currency_format)

    # Trendline-specific fields
    if viz_type == "big_number":
        # Big Number with trendline uses granularity_sqla for the temporal column
        # (unlike XY charts which use x_axis). This is how Superset's
        # big_number viz determines the time column for the trendline.
        # An inherited SQL expression stays under x_axis, where Explore saved it.
        if isinstance(time_column, str):
            form_data["granularity_sqla"] = time_column
        else:
            form_data["x_axis"] = time_column
        form_data["show_trend_line"] = True
        form_data["start_y_axis_at_zero"] = config.start_y_axis_at_zero

        if config.time_grain:
            form_data["time_grain_sqla"] = config.time_grain.value

        if config.compare_lag is not None:
            form_data["compare_lag"] = config.compare_lag

        if config.time_format:
            form_data["time_format"] = config.time_format

        if config.aggregation is not None:
            form_data["aggregation"] = config.aggregation

    _add_adhoc_filters(form_data, config.filters)

    # Bind a TEMPORAL_RANGE adhoc filter so dashboard time-range filters have
    # a column to apply to — mirrors the Explore UI's `BigNumberTotal` control
    # panel, which exposes an `adhoc_filters` control even though there's no
    # dedicated time-column control for the total variant.
    if temporal_column := _resolve_big_number_temporal_column(config, dataset_id):
        _ensure_generated_temporal_binding(form_data, temporal_column)

    return form_data


def _resolve_big_number_temporal_column(
    config: BigNumberChartConfig, dataset_id: int | str | None
) -> str | None:
    """Resolve the column to bind a Big Number's TEMPORAL_RANGE filter to.

    Matches the Explore UI default: use the dataset's main_dttm_col, or its
    first temporal column when no main column is configured. Guards candidates
    with is_column_truly_temporal (the same check map_xy_config applies to its
    x-axis) so a non-temporal column never gets a TEMPORAL_RANGE filter. The
    dataset is fetched at most once here and reused by the temporal checks
    instead of letting them re-query by dataset_id.
    """
    if config.temporal_column:
        if is_column_truly_temporal(config.temporal_column, dataset_id):
            return config.temporal_column
        return None

    try:
        dataset = _find_dataset_by_id_or_uuid(dataset_id)
    except SQLAlchemyError:
        logger.warning(
            "Unable to resolve a temporal column for dataset %s",
            dataset_id,
            exc_info=True,
        )
        return None
    if not dataset:
        return None

    candidates: list[str] = []
    if dataset.main_dttm_col:
        candidates.append(dataset.main_dttm_col)
    candidates.extend(
        column.column_name for column in dataset.columns if column.column_name
    )
    for temporal_column in remove_duplicates(candidates):
        if is_column_truly_temporal(temporal_column, dataset_id, dataset=dataset):
            return temporal_column
    return None


def map_handlebars_config(config: HandlebarsChartConfig) -> dict[str, Any]:
    """Map handlebars chart config to Superset form_data."""
    form_data: dict[str, Any] = {
        "viz_type": "handlebars",
        # Persist under the camelCase key the Handlebars renderer reads
        # (`formData.handlebarsTemplate`); the snake_case `handlebars_template`
        # is the tool's request-contract field, not the persisted form_data key.
        "handlebarsTemplate": config.handlebars_template,
        "row_limit": config.row_limit,
        "order_desc": config.order_desc,
    }

    if config.style_template:
        form_data["styleTemplate"] = config.style_template

    if config.query_mode == "raw":
        form_data["query_mode"] = "raw"
        if config.columns:
            form_data["all_columns"] = [col.name for col in config.columns]
    else:
        form_data["query_mode"] = "aggregate"
        if config.groupby:
            form_data["groupby"] = [col.name for col in config.groupby]
        if config.metrics:
            form_data["metrics"] = [create_metric_object(col) for col in config.metrics]
    if config.filters:
        form_data["adhoc_filters"] = [
            {
                "clause": "WHERE",
                "expressionType": "SIMPLE",
                "subject": filter_config.column,
                "operator": map_filter_operator(filter_config.op),
                "comparator": filter_config.value,
            }
            for filter_config in config.filters
            if filter_config is not None
        ]

    return form_data


def map_pivot_table_config(config: PivotTableChartConfig) -> dict[str, Any]:
    """Map pivot table config to Superset form_data."""
    if not config.rows:
        raise ValueError("Pivot table must have at least one row grouping column")
    if not config.metrics:
        raise ValueError("Pivot table must have at least one metric")

    metrics = [create_metric_object(col) for col in config.metrics]

    form_data: dict[str, Any] = {
        "viz_type": "pivot_table_v2",
        "groupbyRows": [col.name for col in config.rows],
        "groupbyColumns": [col.name for col in config.columns]
        if config.columns
        else [],
        "metrics": metrics,
        "aggregateFunction": config.aggregate_function,
        "rowTotals": config.show_row_totals,
        "colTotals": config.show_column_totals,
        "transposePivot": config.transpose,
        "combineMetric": config.combine_metric,
        "valueFormat": config.value_format,
        "metricsLayout": "COLUMNS",
        "rowOrder": "key_a_to_z",
        "colOrder": "key_a_to_z",
        "row_limit": config.row_limit,
    }

    if config.date_format:
        form_data["date_format"] = config.date_format

    add_currency_format(form_data, config.currency_format)
    _add_adhoc_filters(form_data, config.filters)

    return form_data


_MIXED_SERIES_TYPE_MAP = {
    "line": "line",
    "bar": "bar",
    "area": "line",  # area uses line type with area=True
    "scatter": "scatter",
}


def _apply_axis_to_form_data(
    form_data: dict[str, Any],
    axis_config: Any,
    title_key: str,
    format_key: str,
    log_key: str | None = None,
) -> None:
    """Apply a single axis configuration to form_data."""
    if not axis_config:
        return
    if axis_config.title is not None:
        form_data[title_key] = axis_config.title
    if axis_config.format:
        form_data[format_key] = axis_config.format
    if log_key and axis_config.scale == "log":
        form_data[log_key] = True


def _add_mixed_axis_config(
    form_data: dict[str, Any],
    config: MixedTimeseriesChartConfig,
) -> None:
    """Add axis configurations to mixed timeseries form_data."""
    _apply_axis_to_form_data(
        form_data, config.x_axis, "x_axis_title", "x_axis_time_format"
    )
    _apply_axis_to_form_data(
        form_data, config.y_axis, "y_axis_title", "y_axis_format", "logAxis"
    )
    _apply_axis_to_form_data(
        form_data,
        config.y_axis_secondary,
        "yAxisTitleSecondary",
        "y_axis_format_secondary",
        "logAxisSecondary",
    )


def map_mixed_timeseries_config(  # noqa: C901
    config: MixedTimeseriesChartConfig,
    dataset_id: int | str | None = None,
) -> dict[str, Any]:
    """Map mixed timeseries chart config to Superset form_data."""
    if "time_range" in config.model_fields_set:
        from superset.mcp_service.utils.tool_errors import MCPValidationError

        raise MCPValidationError(
            "Primary Mixed time_range edits an existing Query A filter only. "
            "Use duplicate_chart/update_chart on a saved chart "
            "or configure it in Explore."
        )
    if not config.y:
        raise ValueError("Mixed timeseries must have at least one primary metric")
    if not config.y_secondary:
        raise ValueError("Mixed timeseries must have at least one secondary metric")

    # x rejects sql_expression at validation, so name is set.
    if config.x.name is None:
        raise ValueError("Mixed timeseries chart requires an x-axis column name")
    x_is_temporal = is_column_truly_temporal(config.x.name, dataset_id)

    form_data: dict[str, Any] = {
        "viz_type": "mixed_timeseries",
        "x_axis": config.x.name,
        # Query A
        "metrics": [create_metric_object(col) for col in config.y],
        "seriesType": _MIXED_SERIES_TYPE_MAP.get(config.primary_kind, "line"),
        "area": config.primary_kind == "area",
        "yAxisIndex": 0,
        # Query B
        "metrics_b": [create_metric_object(col) for col in config.y_secondary],
        # Explore defaults B's grouping independently of query A.
        "groupby_b": [],
        "seriesTypeB": _MIXED_SERIES_TYPE_MAP.get(config.secondary_kind, "bar"),
        "areaB": config.secondary_kind == "area",
        "yAxisIndexB": 1,
        # Display
        "show_legend": config.show_legend,
        "legendOrientation": config.legend_orientation,
        "zoomable": True,
        "rich_tooltip": True,
    }

    if config.show_value:
        form_data["show_value"] = True

    add_color_scheme(form_data, config.color_scheme)
    add_currency_format(form_data, config.currency_format)
    add_currency_format(
        form_data, config.currency_format_secondary, key="currency_format_secondary"
    )

    # Configure temporal handling
    configure_temporal_handling(form_data, x_is_temporal, config.time_grain)

    if "group_by" in config.model_fields_set:
        form_data["groupby"] = []
    # Primary groupby (Query A)
    if config.group_by:
        groupby = [c.name for c in config.group_by if c.name != config.x.name]
        if groupby:
            form_data["groupby"] = groupby

    # Secondary groupby (Query B)
    if config.group_by_secondary:
        groupby_b = [
            c.name for c in config.group_by_secondary if c.name != config.x.name
        ]
        if groupby_b:
            form_data["groupby_b"] = groupby_b

    form_data["row_limit"] = config.row_limit

    _add_mixed_axis_config(form_data, config)

    _add_adhoc_filters(form_data, config.filters)

    fields_set = config.model_fields_set
    if "adhoc_filters_b" in fields_set:
        form_data["adhoc_filters_b"] = config.adhoc_filters_b
    elif "filters_secondary" in fields_set:
        form_data["adhoc_filters_b"] = [
            {
                "clause": "WHERE",
                "expressionType": "SIMPLE",
                "subject": filter_config.column,
                "operator": map_filter_operator(filter_config.op),
                "comparator": filter_config.value,
            }
            for filter_config in config.filters_secondary or []
        ]

    secondary_controls = {
        "time_range_b": config.time_range_b,
        "granularity_sqla_b": config.granularity_sqla_b,
        "time_grain_sqla_b": (
            config.time_grain_sqla_b.value if config.time_grain_sqla_b else None
        ),
        "temporal_columns_lookup_b": config.temporal_columns_lookup_b,
        "orderby_b": config.orderby_b,
        "order_desc_b": config.order_desc_b,
        "row_limit_b": config.row_limit_b,
        "row_offset_b": config.row_offset_b,
        "limit_b": config.limit_b,
        "series_limit_b": config.series_limit_b,
        "series_limit_metric_b": (
            create_metric_object(config.series_limit_metric_b)
            if config.series_limit_metric_b
            else None
        ),
        "timeseries_limit_metric_b": (
            create_metric_object(config.timeseries_limit_metric_b)
            if config.timeseries_limit_metric_b
            else None
        ),
        "annotation_layers_b": config.annotation_layers_b,
        "time_compare_b": config.time_compare_b,
        "rolling_type_b": config.rolling_type_b,
        "rolling_periods_b": config.rolling_periods_b,
        "min_periods_b": config.min_periods_b,
        "resample_rule_b": config.resample_rule_b,
        "resample_method_b": config.resample_method_b,
    }
    for key, value in secondary_controls.items():
        if key in fields_set:
            form_data[key] = value

    return form_data


def map_filter_operator(op: str) -> str:
    """Map filter operator to Superset format."""
    operator_map = {
        "=": "==",
        ">": ">",
        "<": "<",
        ">=": ">=",
        "<=": "<=",
        "!=": "!=",
        "LIKE": "LIKE",
        "ILIKE": "ILIKE",
        "NOT LIKE": "NOT LIKE",
        "IN": "IN",
        "NOT IN": "NOT IN",
        "IS NULL": "IS NULL",
        "IS NOT NULL": "IS NOT NULL",
    }
    return operator_map.get(op, op)


def _humanize_column(col: ColumnRef) -> str:
    """Return a human-readable label for a column reference."""
    if col.label:
        return col.label
    if col.sql_expression:
        return col.sql_expression
    name = humanize_identifier(col.name or "")
    if col.saved_metric:
        return name
    if col.aggregate:
        return f"{col.aggregate.capitalize()}({name})"
    return name


def _summarize_filters(
    filters: list[FilterConfig] | None,
) -> str | None:
    """Extract a short context string from filter configs."""
    if not filters:
        return None
    parts: list[str] = []
    for f in filters[:2]:
        col = getattr(f, "column", "")
        val = getattr(f, "value", "")
        if isinstance(val, list):
            val = ", ".join(str(v) for v in val[:3])
        parts.append(f"{humanize_identifier(str(col)) or str(col)} {val}")
    return ", ".join(parts) if parts else None


def _truncate(name: str, max_length: int = 60) -> str:
    """Truncate to *max_length*, preserving the en-dash context portion."""
    if len(name) <= max_length:
        return name
    if " \u2013 " in name:
        what, _context = name.split(" \u2013 ", 1)
        if len(what) <= max_length:
            return what
    return name[: max_length - 1] + "\u2026"


def _table_chart_what(config: TableChartConfig, dataset_name: str | None) -> str:
    """Build the descriptive fragment for a table chart."""
    has_agg = any(col.is_metric for col in config.columns)
    if has_agg:
        metrics = [col for col in config.columns if col.is_metric]
        what = ", ".join(_humanize_column(m) for m in metrics[:2])
        return f"{what} Summary"
    if dataset_name:
        return f"{dataset_name} Records"
    cols = ", ".join(_humanize_column(c) for c in config.columns[:3])
    return f"{cols} Table"


def _xy_chart_what(config: XYChartConfig) -> str:
    """Build the descriptive fragment for an XY chart."""
    primary_metric = _humanize_column(config.y[0]) if config.y else "Value"
    dimension = _humanize_column(config.x) if config.x else "Dimension"

    if config.kind in ("line", "area") and not config.group_by:
        return f"{primary_metric} Over Time"
    if config.group_by:
        group_label = _humanize_column(config.group_by[0])
        return f"{primary_metric} by {group_label}"
    if config.kind == "scatter":
        return f"{primary_metric} vs {dimension}"
    return f"{primary_metric} by {dimension}"


_GRAIN_MAP: dict[str, str] = {
    "PT1H": "Hourly",
    "P1D": "Daily",
    "P1W": "Weekly",
    "P1M": "Monthly",
    "P3M": "Quarterly",
    "P1Y": "Yearly",
}


def _xy_chart_context(config: XYChartConfig) -> str | None:
    """Build context (time grain / filters) for an XY chart name."""
    parts: list[str] = []
    if config.time_grain:
        grain_val = (
            config.time_grain.value
            if hasattr(config.time_grain, "value")
            else str(config.time_grain)
        )
        grain_str = _GRAIN_MAP.get(grain_val, grain_val)
        parts.append(grain_str)
    if filter_ctx := _summarize_filters(config.filters):
        parts.append(filter_ctx)
    return ", ".join(parts) if parts else None


def _pie_chart_what(config: PieChartConfig) -> str:
    """Build the 'what' portion for a pie chart name."""
    dim = config.dimension.name
    metric_label = (
        config.metric.label or config.metric.name or config.metric.sql_expression
    )
    return f"{metric_label} by {dim}"


def _gauge_chart_what(config: GaugeChartConfig) -> str:
    """Build the 'what' portion for a gauge chart name."""
    metric_label = (
        config.metric.label or config.metric.name or config.metric.sql_expression
    )
    if config.groupby:
        dims = ", ".join(g.name for g in config.groupby if g.name)
        if dims:
            return f"{metric_label} by {dims}"
    return f"{metric_label}"


def _bubble_chart_what(config: BubbleChartConfig) -> str:
    """Build the 'what' portion for a bubble chart name."""
    x_label = config.x.label or config.x.name or config.x.sql_expression
    y_label = config.y.label or config.y.name or config.y.sql_expression
    return f"{config.entity.name}: {x_label} vs {y_label}"


def _funnel_chart_what(config: FunnelChartConfig) -> str:
    """Build the 'what' portion for a funnel chart name."""
    dim = config.dimension.name
    metric_label = (
        config.metric.label or config.metric.name or config.metric.sql_expression
    )
    return f"{dim} by {metric_label}"


def _heatmap_chart_what(config: HeatmapChartConfig) -> str:
    """Build the 'what' portion for a heatmap chart name."""
    metric_label = (
        config.metric.label or config.metric.name or config.metric.sql_expression
    )
    return f"{config.x_axis.name} vs {config.y_axis.name} by {metric_label}"


def _radar_chart_what(config: RadarChartConfig) -> str:
    """Build the 'what' portion for a radar chart name."""
    metric_labels = ", ".join(
        (m.label or m.name or m.sql_expression or "") for m in config.metrics
    )
    if config.groupby:
        dims = ", ".join(g.name for g in config.groupby if g.name)
        if dims:
            return f"{metric_labels} by {dims}"
    return f"{metric_labels}"


def _sankey_chart_what(config: SankeyChartConfig) -> str:
    """Build the 'what' portion for a sankey chart name."""
    metric_label = (
        config.metric.label or config.metric.name or config.metric.sql_expression
    )
    return f"{config.source.name} to {config.target.name} by {metric_label}"


def _pivot_table_what(config: PivotTableChartConfig) -> str:
    """Build the 'what' portion for a pivot table chart name."""
    # Pivot rows reject sql_expression at validation, so name is set.
    row_names = ", ".join(r.name or "" for r in config.rows)
    return f"Pivot Table \u2013 {row_names}"


def _mixed_timeseries_what(config: MixedTimeseriesChartConfig) -> str:
    """Build the 'what' portion for a mixed timeseries chart name."""
    primary = (
        (config.y[0].label or config.y[0].name or config.y[0].sql_expression)
        if config.y
        else "primary"
    )
    secondary = (
        (
            config.y_secondary[0].label
            or config.y_secondary[0].name
            or config.y_secondary[0].sql_expression
        )
        if config.y_secondary
        else "secondary"
    )
    return f"{primary} + {secondary}"


def _treemap_chart_what(config: TreemapChartConfig) -> str:
    """Build the 'what' portion for a treemap chart name."""
    metric_label = (
        config.metric.label or config.metric.name or config.metric.sql_expression
    )
    dims = ", ".join(g.name for g in config.groupby if g.name)
    if dims:
        return f"{metric_label} by {dims}"
    return f"{metric_label}"


def _handlebars_chart_what(config: HandlebarsChartConfig) -> str:
    """Build the 'what' portion for a handlebars chart name.

    Uses parentheses instead of en-dash to avoid collision with
    ``generate_chart_name``'s ``\u2013`` context separator.
    """
    if config.query_mode == "raw" and config.columns:
        # Raw columns reject sql_expression at validation, so col.name is set.
        cols = ", ".join(col.name or "" for col in config.columns[:3])
        return f"Handlebars ({cols})"
    elif config.metrics:
        # Prefer raw column name for back-compat with existing chart names;
        # SQL metrics fall back to label, then the expression itself.
        metrics = ", ".join(
            col.name or col.label or col.sql_expression or ""
            for col in config.metrics[:3]
        )
        return f"Handlebars ({metrics})"
    return "Handlebars Chart"


def _big_number_chart_what(config: BigNumberChartConfig) -> str:
    """Build the 'what' portion for a big number chart name.

    Uses parentheses instead of en-dash to avoid collision with
    ``generate_chart_name``'s ``\u2013`` context separator.
    """
    if config.metric.label:
        metric_label = config.metric.label
    elif config.metric.sql_expression:
        metric_label = config.metric.sql_expression
    elif config.metric.aggregate:
        metric_label = f"{config.metric.aggregate}({config.metric.name})"
    else:
        metric_label = config.metric.name or ""
    if config.trendline_time_column:
        return f"Big Number ({metric_label}, trendline)"
    return f"Big Number ({metric_label})"


def generate_chart_name(
    config: Any,
    dataset_name: str | None = None,
) -> str:
    """Generate a descriptive chart name following a standard format.

    Delegates to each plugin's ``generate_name()`` method.
    See each plugin's ``generate_name`` for chart-type-specific format conventions.
    An en-dash followed by context (filters / time grain) is appended by the plugin
    when such information is available.
    """
    from superset.mcp_service.chart.registry import get_registry

    plugin = get_registry().get(getattr(config, "chart_type", ""))
    if plugin is None:
        return "Chart"
    return _truncate(plugin.generate_name(config, dataset_name))


def _resolve_viz_type(config: Any) -> str:
    """Resolve the Superset viz_type from a chart config object."""
    from superset.mcp_service.chart.registry import get_registry

    plugin = get_registry().get(getattr(config, "chart_type", ""))
    if plugin is None:
        return "unknown"
    return plugin.resolve_viz_type(config)


TABLE_VIZ_TYPE_LABELS = {
    "table": "table chart",
    "ag-grid-table": "interactive table chart",
}


def get_table_chart_type_label(viz_type: str | None) -> str | None:
    """Return a user-facing label for table-family Superset viz types."""
    return TABLE_VIZ_TYPE_LABELS.get(viz_type) if viz_type is not None else None


def _as_column_list(value: Any) -> list[Any]:
    """Normalize a config field that holds one column or a list of them.

    Most chart configs type ``y`` as a list, but some (bubble) carry a single
    column, so the shared analyzers below must accept either shape.
    """
    if value is None:
        return []
    if isinstance(value, list):
        return list(value)
    return [value]


_NATIVE_TEMPORAL_ROLE_FIELDS: dict[str, frozenset[str]] = {
    # Typed ``x`` is persisted as native x_axis/granularity_sqla for XY and
    # Mixed Timeseries. Waterfall exposes the typed field as ``x_axis``.
    "x_axis": frozenset({"x", "x_axis"}),
    "granularity_sqla": frozenset({"x", "x_axis", "temporal_column"}),
    # Chart plugins may designate a chart-specific query role as the implicit
    # dashboard-time subject.
    "start_time": frozenset({"start_time"}),
}


def _bullet_token_list(values: Sequence[str | int | float]) -> str:
    """Serialize typed Bullet controls to the frontend's comma-separated form."""
    tokens: list[str] = []
    for value in values:
        if isinstance(value, float):
            token = repr(value)
            # ``100`` parses back to the same binary float as ``100.0`` and
            # preserves the frontend's established compact integer spelling.
            if token.endswith(".0") and not (
                value == 0.0 and math.copysign(1.0, value) < 0
            ):
                token = token[:-2]
            tokens.append(token)
        else:
            tokens.append(str(value))
    return ",".join(tokens)


def map_bullet_config(config: BulletChartConfig) -> dict[str, Any]:  # noqa: C901
    """Map typed Bullet config to ``Bullet/buildQuery`` and transformProps.

    The frontend buildQuery replaces the generic query fields with exactly one
    metric and the groupby hierarchy. Presentation controls stay in native
    snake_case form_data; the chart plugin camelizes them for transformProps.
    """
    if (
        config.dimensions is None
        and config._inherited_groupby is None
        and config.order_by
    ):
        # An update resolves its saved hierarchy before mapping. Without one,
        # creation must validate sort targets against an empty hierarchy.
        BulletChartConfig.model_validate(
            {**config.model_dump(exclude_unset=True), "dimensions": []}
        )
    metric = create_metric_object(config.metric)
    form_data: dict[str, Any] = {
        "viz_type": "bullet",
        "metric": metric,
    }

    # Optional semantic/query fields are emitted only when explicitly supplied.
    # This lets update_chart and update_chart_preview preserve native saved state,
    # while an explicit empty value still clears it through the generic merge path.
    # The row limit always carries the schema default so a new chart is bounded;
    # update merging restores the saved limit when the caller omits it.
    if "dimensions" in config.model_fields_set:
        form_data["groupby"] = [dimension.name for dimension in config.dimensions or []]
    form_data["row_limit"] = config.row_limit
    if "time_range" in config.model_fields_set:
        form_data["time_range"] = config.time_range

    if config.order_by:
        dimensions = config.order_dimensions
        orderby: list[list[Any]] = []
        for order in config.order_by:
            role, index = resolve_bullet_order_target(
                order.column, dimensions, config.metric
            )
            if role == "metric":
                order_target: Any = metric
            else:
                if index is None:  # Defensive: resolver pairs dimensions with indexes.
                    raise ValueError("Bullet dimension order target has no index")
                dimension = dimensions[index]
                order_target = (
                    dimension.name if isinstance(dimension, ColumnRef) else dimension
                )
            orderby.append([order_target, order.ascending])
        form_data["orderby"] = orderby
    elif "order_by" in config.model_fields_set:
        form_data["orderby"] = []

    presentation_fields: dict[str, tuple[str, Any]] = {
        "ranges": ("ranges", _bullet_token_list(config.ranges)),
        "range_labels": (
            "range_labels",
            _bullet_token_list(config.range_labels),
        ),
        "markers": ("markers", _bullet_token_list(config.markers)),
        "marker_labels": (
            "marker_labels",
            _bullet_token_list(config.marker_labels),
        ),
        "marker_lines": (
            "marker_lines",
            _bullet_token_list(config.marker_lines),
        ),
        "marker_line_labels": (
            "marker_line_labels",
            _bullet_token_list(config.marker_line_labels),
        ),
        "y_axis_format": ("y_axis_format", config.y_axis_format),
        "show_labels": ("show_labels", config.show_labels),
        "show_legend": ("show_legend", config.show_legend),
    }
    for field_name, (form_key, value) in presentation_fields.items():
        if field_name in config.model_fields_set:
            form_data[form_key] = value

    _add_adhoc_filters(form_data, config.filters)
    if config.filters == [] and "filters" in config.model_fields_set:
        form_data["adhoc_filters"] = []
    if config.time_range and config.temporal_column:
        _ensure_temporal_adhoc_filter(form_data, config.temporal_column)
        for filter_ in form_data.get("adhoc_filters", []):
            if (
                isinstance(filter_, dict)
                and filter_.get("operator") == FilterOperator.TEMPORAL_RANGE.value
                and filter_.get("subject") == config.temporal_column
                and filter_.get("comparator") == NO_TIME_RANGE
            ):
                filter_["comparator"] = config.time_range
    return form_data


def _normalize_native_filter_aliases(form_data: Mapping[str, Any]) -> dict[str, Any]:
    """Fold legacy WHERE, HAVING, and filter predicates into adhoc controls."""
    from superset.utils.core import form_data_to_adhoc, simple_filter_to_adhoc

    normalized = dict(form_data)
    legacy_filters = [
        form_data_to_adhoc(normalized, clause)
        for clause in ("having", "where")
        if normalized.get(clause)
    ]
    legacy_filters.extend(
        simple_filter_to_adhoc(filter_, "where")
        for filter_ in normalized.get("filters") or []
        if filter_ is not None
    )
    if legacy_filters:
        normalized["adhoc_filters"] = [
            *legacy_filters,
            *(normalized.get("adhoc_filters") or []),
        ]
    for key in ("where", "having", "filters"):
        normalized.pop(key, None)
    return normalized


def _normalize_bullet_query_aliases(form_data: Mapping[str, Any]) -> dict[str, Any]:
    """Fold inherited native predicates and ordering into canonical controls."""
    from superset.mcp_service.chart.chart_helpers import _parse_orderby

    normalized = _normalize_native_filter_aliases(form_data)
    if "groupby" in normalized and not isinstance(normalized["groupby"], list):
        # Bullet/buildQuery and transformProps read ensureIsArray(groupby).
        normalized["groupby"] = bullet_groupby_list(normalized["groupby"])
    if "order_by_cols" in normalized:
        # Native extractQueryFields concatenates both aliases in key order.
        ordering: list[Any] = []
        for key, value in normalized.items():
            if key == "order_by_cols":
                ordering.extend(_parse_orderby(value))
            elif key == "orderby":
                ordering.extend(value or [])
        normalized["orderby"] = ordering
    normalized.pop("order_by_cols", None)
    return normalized


def _normalize_band_thresholds(value: Any) -> list[float]:
    """
    Tokenize a Bullet ``ranges`` value the way Explore does, so equivalent
    spellings (``"50, 100"``, ``"50.0,100,"``, ``[50, 100]``) compare equal.
    Blank and non-finite tokens are dropped.
    """
    if value is None:
        return []
    tokens = value.split(",") if isinstance(value, str) else list(value)
    numbers: list[float] = []
    for token in tokens:
        if isinstance(token, bool):
            continue
        try:
            number = float(token.strip() if isinstance(token, str) else token)
        except (TypeError, ValueError):
            continue
        if math.isfinite(number):
            numbers.append(number)
    return numbers


def merge_bullet_form_data(
    existing_form_data: Mapping[str, Any], new_form_data: dict[str, Any]
) -> None:
    """Preserve omitted native Bullet controls across update tool paths.

    Query roles and every UI control have an explicit typed representation.
    Mappers emit optional fields only when the caller supplied them, so copying
    the bounded native keys below preserves omitted state while explicit empty,
    false, null, and zero-like values remain authoritative.
    """
    if (
        existing_form_data.get("viz_type") != "bullet"
        or new_form_data.get("viz_type") != "bullet"
    ):
        return
    existing_form_data = _normalize_bullet_query_aliases(existing_form_data)
    preserved_keys = {
        "groupby",
        "adhoc_filters",
        "time_range",
        "row_limit",
        "orderby",
        "ranges",
        "range_labels",
        "markers",
        "marker_labels",
        "marker_lines",
        "marker_line_labels",
        # Explore-only per-band colors; the typed config does not model them,
        # so keep them as opaque saved state across MCP updates.
        "range_colors",
        "y_axis_format",
        "show_labels",
        "show_legend",
        "url_params",
        # Native query context (dashboard/native filter predicates and time
        # overrides) that buildQueryObject applies on top of the controls.
        "extra_form_data",
        "extra_filters",
        MCP_DASHBOARD_TIME_FILTER_SUBJECT,
    }

    # Threshold and label arrays are one frontend control pair. If callers
    # replace the values without replacing their labels, clear the stale labels
    # instead of accidentally reassigning them by position.
    dependent_controls = {
        "ranges": "range_labels",
        "markers": "marker_labels",
        "marker_lines": "marker_line_labels",
    }
    for values_key, labels_key in dependent_controls.items():
        if values_key in new_form_data and labels_key not in new_form_data:
            new_form_data[labels_key] = ""
    # Per-band colors are applied by position, so replacing the thresholds
    # without colors must not re-apply the old colors to the new bands. Repeating
    # the saved thresholds leaves the bands unchanged, so their colors are kept.
    if (
        "ranges" in new_form_data
        and "range_colors" not in new_form_data
        and _normalize_band_thresholds(new_form_data["ranges"])
        != _normalize_band_thresholds(existing_form_data.get("ranges"))
    ):
        new_form_data["range_colors"] = []

    preserve_orderby = (
        "orderby" not in new_form_data and "orderby" in existing_form_data
    )
    for key in preserved_keys:
        if (
            key == MCP_DASHBOARD_TIME_FILTER_SUBJECT
            and "adhoc_filters" in new_form_data
        ):
            # The marker describes a mapper-generated temporal filter. Do not
            # retain stale provenance when an explicit filter update removed it.
            continue
        if key in existing_form_data and key not in new_form_data:
            new_form_data[key] = existing_form_data[key]
    if preserve_orderby:
        new_form_data["orderby"] = _orderby_for_final_output_roles(
            existing_form_data, new_form_data
        )


def _bullet_output_labels(
    form_data: Mapping[str, Any],
) -> tuple[set[str], dict[str, Any]]:
    """Return a Bullet state's dimension output labels and metric outputs."""
    from superset.mcp_service.chart.chart_helpers import _column_label, _metric_label

    dimensions = {
        label
        for column in bullet_groupby_list(form_data.get("groupby"))
        if (label := _column_label(column)) is not None
    }
    metrics = form_data.get("metrics") or []
    if not isinstance(metrics, (list, tuple)):
        metrics = [metrics]
    metric_outputs = {
        label: metric
        for metric in [form_data.get("metric"), *metrics]
        if (label := _metric_label(metric)) is not None
    }
    return dimensions, metric_outputs


def bullet_groupby_list(groupby: Any) -> list[Any]:
    """Normalize a saved Bullet hierarchy like the frontend ``ensureIsArray``."""
    if groupby is None:
        return []
    return list(groupby) if isinstance(groupby, (list, tuple)) else [groupby]


def _orderby_for_final_output_roles(
    existing_form_data: Mapping[str, Any], new_form_data: Mapping[str, Any]
) -> Any:
    """Drop sorts on removed output roles and rebind inherited metric expressions.

    Native ordering may also rank by a saved metric or column that is not a
    displayed output (``get_sqla_query`` resolves it independently). Those
    sorters never named a Bullet role, so a role change does not remove them.
    """
    from superset.mcp_service.chart.chart_helpers import _column_label, _metric_label

    saved = existing_form_data.get("orderby")
    if not isinstance(saved, list):
        return saved
    outputs, metric_outputs = _bullet_output_labels(new_form_data)
    outputs.update(metric_outputs)
    previous_dimensions, previous_metrics = _bullet_output_labels(existing_form_data)
    previous_outputs = previous_dimensions | set(previous_metrics)
    retained = []
    for entry in saved:
        if isinstance(entry, (list, tuple)) and entry:
            target = entry[0]
            label = (
                _metric_label(target)
                or _column_label(target)
                or target.get("metric_name")
                if isinstance(target, Mapping)
                else target
            )
            if (
                isinstance(label, str)
                and label not in outputs
                and label in previous_outputs
            ):
                continue
            if (
                isinstance(target, Mapping)
                and isinstance(label, str)
                and label in metric_outputs
            ):
                # Label equality identifies an output role, not expression
                # equality: execute the final metric, never the saved expression.
                entry = [metric_outputs[label], *entry[1:]]
        retained.append(entry)
    return retained


def _filter_identity(filter_: Any) -> tuple[Any, ...] | None:
    """Return the native identity used when one filter replaces another."""
    if not isinstance(filter_, Mapping):
        return None
    return (
        filter_.get("clause"),
        filter_.get("expressionType"),
        filter_.get("subject"),
        filter_.get("operator"),
    )


def _temporal_binding_filter(filters: list[Any], subject: Any) -> dict[str, Any] | None:
    """Find the unique filter owned by a recorded MCP temporal marker."""
    if subject is None:
        return None
    if not isinstance(subject, str) or not subject:
        raise ValueError(
            "MCP temporal binding provenance subject must be a non-empty string"
        )
    matches = [
        filter_
        for filter_ in filters
        if isinstance(filter_, dict)
        and filter_.get("subject") == subject
        and filter_.get("operator") == FilterOperator.TEMPORAL_RANGE.value
    ]
    if len(matches) != 1:
        raise ValueError(
            "MCP temporal binding provenance must match exactly one "
            f"TEMPORAL_RANGE filter for subject {subject!r}; found {len(matches)}"
        )
    return matches[0]


def _append_or_replace_filter(filters: list[Any], filter_: Any) -> None:
    """Append a filter, replacing the same native role when identifiable."""
    identity = _filter_identity(filter_)
    if identity is None:
        if filter_ not in filters:
            filters.append(filter_)
        return
    filters[:] = [item for item in filters if _filter_identity(item) != identity]
    filters.append(filter_)


def _native_temporal_subject_changed(
    existing_form_data: Mapping[str, Any],
    new_form_data: Mapping[str, Any],
    explicit_fields: set[str],
) -> bool:
    """Return whether an authoritative native temporal role was replaced.

    Mapping a partial update can propose a dataset fallback binding even when
    the caller only changed filters. That proposal is not authoritative. A
    changed x/granularity/chart-specific role is authoritative only when its
    corresponding typed field was actually supplied.
    """
    for native_key, typed_fields in _NATIVE_TEMPORAL_ROLE_FIELDS.items():
        if explicit_fields.isdisjoint(typed_fields):
            continue
        existing_value = existing_form_data.get(native_key)
        incoming_value = new_form_data.get(native_key)
        if existing_value != incoming_value:
            return True
    return False


def _native_temporal_binding(
    form_data: Mapping[str, Any], filters: list[Any]
) -> tuple[str | None, dict[str, Any] | None]:
    """Resolve one binding for a trusted native temporal role, if present."""
    for native_key in _NATIVE_TEMPORAL_ROLE_FIELDS:
        subject = form_data.get(native_key)
        if not isinstance(subject, str) or not subject:
            continue
        matches = [
            filter_
            for filter_ in filters
            if isinstance(filter_, dict)
            and filter_.get("subject") == subject
            and filter_.get("operator") == FilterOperator.TEMPORAL_RANGE.value
        ]
        if len(matches) > 1:
            raise ValueError(
                "An authoritative native temporal subject must match at most one "
                f"TEMPORAL_RANGE filter for subject {subject!r}; found "
                f"{len(matches)}"
            )
        if matches:
            return subject, matches[0]
    return None, None


def merge_update_form_data(  # noqa: C901
    existing_form_data: Mapping[str, Any],
    new_form_data: dict[str, Any],
    config: ChartConfig,
) -> None:
    """Apply the shared omission/provenance contract for chart updates.

    Mapper-generated neutral temporal bindings are infrastructure, not evidence
    that the caller supplied ``filters`` or changed a saved time-range binding.
    This helper is used by immediate saves, preview-first saved updates, and
    cached-preview updates so omission, clear, replacement, and temporal
    overrides have identical behavior.

    State never crosses a visualization boundary: a viz-type change starts from
    the mapper's output, so the previous chart's predicates are not restored.
    """
    # A missing saved viz_type is a boundary too, matching merge_chart_form_data.
    if existing_form_data.get("viz_type") != new_form_data.get("viz_type"):
        return
    existing_form_data = _normalize_native_filter_aliases(existing_form_data)
    # The initial overlay may carry legacy keys from saved form data. Filter
    # omission/replacement below owns the complete canonical predicate sequence.
    for key in ("where", "having", "filters"):
        new_form_data.pop(key, None)
    existing_filters = list(existing_form_data.get("adhoc_filters") or [])
    incoming_filters = list(new_form_data.get("adhoc_filters") or [])
    existing_subject = existing_form_data.get(MCP_DASHBOARD_TIME_FILTER_SUBJECT)
    incoming_subject = new_form_data.get(MCP_DASHBOARD_TIME_FILTER_SUBJECT)
    existing_binding = _temporal_binding_filter(existing_filters, existing_subject)
    incoming_binding = _temporal_binding_filter(incoming_filters, incoming_subject)

    explicit_fields = set(getattr(config, "model_fields_set", set()))
    filters_explicit = "filters" in explicit_fields
    range_explicit = "time_range" in explicit_fields
    subject_explicit = "temporal_column" in explicit_fields
    native_subject_changed = _native_temporal_subject_changed(
        existing_form_data, new_form_data, explicit_fields
    )
    subject_authoritative = subject_explicit or native_subject_changed
    if incoming_binding is None:
        native_subject, native_binding = _native_temporal_binding(
            new_form_data, incoming_filters
        )
        if native_binding is not None:
            incoming_subject = native_subject
            incoming_binding = native_binding
    incoming_user_filters = [
        filter_ for filter_ in incoming_filters if filter_ is not incoming_binding
    ]
    temporal_explicit = range_explicit or subject_authoritative
    if (
        existing_binding is None
        and incoming_binding is not None
        and isinstance(incoming_subject, str)
        and "filters" not in explicit_fields
        and temporal_explicit
    ):
        # A saved temporal filter that Explore wrote has no MCP provenance
        # marker. When it is the only native filter for the incoming subject,
        # the update replaces it in place instead of appending a duplicate.
        native_matches = [
            filter_
            for filter_ in existing_filters
            if isinstance(filter_, dict)
            and filter_.get("subject") == incoming_subject
            and filter_.get("operator") == FilterOperator.TEMPORAL_RANGE.value
        ]
        if len(native_matches) == 1:
            existing_binding = native_matches[0]
            existing_subject = incoming_subject
    if (
        existing_binding is None
        and existing_subject is None
        and range_explicit
        and not subject_authoritative
        and "filters" not in explicit_fields
    ):
        # A range-only update on an unmarked chart adopts its saved temporal
        # filter even when Explore bound it to a column other than the mapper's
        # proposed subject. Zero or several native ranges stay ambiguous, so the
        # proposed binding is added instead of guessing which one to rewrite.
        unmarked_matches = [
            filter_
            for filter_ in existing_filters
            if isinstance(filter_, dict)
            and filter_.get("operator") == FilterOperator.TEMPORAL_RANGE.value
            and filter_.get("expressionType") == "SIMPLE"
            and filter_.get("clause") == "WHERE"
            and isinstance(filter_.get("subject"), str)
        ]
        if len(unmarked_matches) == 1:
            existing_binding = unmarked_matches[0]
            existing_subject = existing_binding["subject"]

    chosen_binding: dict[str, Any] | None = None
    chosen_subject: Any = None
    if not filters_explicit:
        # Omission is byte-faithful: keep the native sequence in its exact order,
        # including SQL/HAVING objects and a provenance-owned binding at any index.
        merged_filters = list(existing_filters)
        chosen_binding = existing_binding
        chosen_subject = existing_subject
        if temporal_explicit:
            if subject_authoritative:
                chosen_binding = incoming_binding
                chosen_subject = incoming_subject
            elif existing_binding is not None:
                # A range-only update belongs to the saved subject, even when
                # mapping the partial config proposed the dataset main_dttm.
                chosen_binding = dict(existing_binding)
                chosen_subject = existing_subject
            else:
                chosen_binding = incoming_binding
                chosen_subject = incoming_subject

            if chosen_binding is not None:
                chosen_binding = dict(chosen_binding)
                if range_explicit:
                    chosen_binding["comparator"] = (
                        getattr(config, "time_range", None) or NO_TIME_RANGE
                    )
                elif existing_binding is not None:
                    # Subject-only replacement preserves the saved active or
                    # neutral range instead of resetting it to No filter.
                    chosen_binding["comparator"] = existing_binding.get(
                        "comparator", NO_TIME_RANGE
                    )
            if existing_binding is not None:
                binding_index = next(
                    index
                    for index, filter_ in enumerate(merged_filters)
                    if filter_ is existing_binding
                )
                if chosen_binding is None:
                    merged_filters.pop(binding_index)
                else:
                    # A temporal override changes infrastructure in place instead
                    # of moving it past surrounding native filters.
                    merged_filters[binding_index] = chosen_binding
            elif chosen_binding is not None:
                merged_filters.append(chosen_binding)
    else:
        # An explicit filter array replaces the saved native sequence. The mapper
        # deliberately emits [] for an explicit clear; otherwise retain its
        # generated temporal binding after the replacement filters.
        merged_filters = list(incoming_user_filters)
        if incoming_user_filters or temporal_explicit:
            if subject_authoritative:
                chosen_binding = incoming_binding
                chosen_subject = incoming_subject
            elif range_explicit and existing_binding is not None:
                chosen_binding = dict(existing_binding)
                chosen_subject = existing_subject
            elif range_explicit:
                # With no saved binding to rewrite, an explicit range uses the
                # mapper's generated binding rather than being dropped.
                chosen_binding = incoming_binding
                chosen_subject = incoming_subject
            else:
                # A filter-only replacement keeps the saved provenance binding.
                # The mapper's incoming binding may merely be a dataset fallback
                # and must not reset the saved subject or active range.
                chosen_binding = existing_binding
                chosen_subject = existing_subject
            if chosen_binding is not None:
                chosen_binding = dict(chosen_binding)
                if range_explicit:
                    chosen_binding["comparator"] = (
                        getattr(config, "time_range", None) or NO_TIME_RANGE
                    )
                elif subject_authoritative and existing_binding is not None:
                    chosen_binding["comparator"] = existing_binding.get(
                        "comparator", NO_TIME_RANGE
                    )
            if chosen_binding is not None:
                _append_or_replace_filter(merged_filters, chosen_binding)

    # Materialize exactly when saved state had the key or the caller made the
    # controls authoritative. An omitted update must not turn a missing native
    # filter key into [] merely because its mapper proposed a neutral binding.
    if filters_explicit or "adhoc_filters" in existing_form_data or temporal_explicit:
        new_form_data["adhoc_filters"] = merged_filters
    else:
        new_form_data.pop("adhoc_filters", None)
    if chosen_binding is not None and isinstance(chosen_subject, str):
        new_form_data[MCP_DASHBOARD_TIME_FILTER_SUBJECT] = chosen_subject
    else:
        new_form_data.pop(MCP_DASHBOARD_TIME_FILTER_SUBJECT, None)


# The shared preservation registry may carry envelope, presentation, and time
# keys over from another visualization. Bullet does not model them, so they are
# opaque persisted state rather than misspelled typed fields.
_BULLET_UNMODELED_PRESERVED_KEYS = (
    FORM_DATA_UPDATE_PRESERVE_KEYS["envelope"]
    | FORM_DATA_UPDATE_PRESERVE_KEYS["presentation"]
    | FORM_DATA_UPDATE_PRESERVE_KEYS["time"]
) - _get_known_fields(BulletChartConfig)
# Explore-authored Bullet controls the typed config does not model. They are
# preserved on update but excluded from the typed validation copy.
_BULLET_UNMODELED_NATIVE_KEYS = frozenset({"range_colors"})


def _strip_inherited_bullet_roles(
    validation_data: dict[str, Any], update_config: ChartConfig | None
) -> list[Any] | None:
    """Drop omitted native query roles; return the inherited hierarchy, if any."""
    if update_config is not None and not isinstance(update_config, BulletChartConfig):
        return None
    inherited_groupby: list[Any] | None = None
    if update_config is None or update_config.dimensions is None:
        inherited_groupby = bullet_groupby_list(validation_data.pop("groupby", None))
    if update_config is None or "filters" not in update_config.model_fields_set:
        validation_data.pop("adhoc_filters", None)
        validation_data.pop(MCP_DASHBOARD_TIME_FILTER_SUBJECT, None)
    if update_config is None or "order_by" not in update_config.model_fields_set:
        # An inherited sort may rank by an independent saved metric; the
        # native query contract validates it, not the authoring schema.
        for order_key in ("orderby", "order_by_cols"):
            validation_data.pop(order_key, None)
    return inherited_groupby


def validate_merged_bullet_form_data(
    form_data: Mapping[str, Any],
    update_config: ChartConfig | None = None,
) -> BulletChartConfig | None:
    """Validate final Bullet controls without reinterpreting inherited query roles.

    Saved Explore state may contain SQL dimensions and SQL WHERE/SIMPLE HAVING
    filters beyond the typed authoring surface. Omitted roles are validated by
    the native query contract and compilation, not as newly authored physical
    columns or SIMPLE WHERE filters. Only this validation copy excludes them
    and native query metadata; compiled and persisted form data stays intact.
    Explicit replacements, including ``[]``, retain strict typed validation.
    """
    if form_data.get("viz_type") != "bullet":
        return None
    validation_data = dict(form_data)
    for native_query_key in ("url_params", "extra_form_data", "extra_filters"):
        validation_data.pop(native_query_key, None)
    for preserved_key in (
        _BULLET_UNMODELED_PRESERVED_KEYS | _BULLET_UNMODELED_NATIVE_KEYS
    ):
        validation_data.pop(preserved_key, None)
    if not validation_data.get(MCP_DASHBOARD_TIME_FILTER_SUBJECT):
        # A null marker records an explicit subject clear with no binding to
        # validate; it is not an authored physical column.
        validation_data.pop(MCP_DASHBOARD_TIME_FILTER_SUBJECT, None)
    inherited_groupby = _strip_inherited_bullet_roles(validation_data, update_config)
    validated = BulletChartConfig.model_validate(validation_data)
    if inherited_groupby is not None:
        # The final query keeps the saved hierarchy, so the metric output label
        # must not collide with any inherited dimension output.
        validated._inherited_groupby = inherited_groupby
        validated.validate_roles_and_outputs()
    return validated


def analyze_chart_capabilities(  # noqa: C901
    viz_type: str | None, config: Any
) -> ChartCapabilities:
    """Analyze chart capabilities based on type and configuration."""
    if not viz_type:
        viz_type = _resolve_viz_type(config)

    # Determine interaction capabilities based on chart type
    interactive_types = [
        "echarts_timeseries_line",
        "echarts_timeseries_bar",
        "echarts_area",
        "echarts_timeseries_scatter",
        "deck_scatter",
        "deck_hex",
        "ag-grid-table",  # AG Grid tables are interactive
        "ag-grid-pivot-table",
        "sunburst_v2",
    ]

    supports_interaction = viz_type == "bullet" or viz_type in interactive_types
    supports_drill_down = viz_type in [
        "table",
        "pivot_table_v2",
        "ag-grid-table",
        "ag-grid-pivot-table",
    ]
    supports_real_time = viz_type in [
        "echarts_timeseries_line",
        "echarts_timeseries_bar",
    ]

    # Determine optimal formats
    optimal_formats = ["url"]  # Always include static image
    if viz_type == "bullet":
        # These are the formats implemented by both saved and transient Bullet
        # preview paths. Table explicitly rejects Bullet's layered semantics.
        optimal_formats.extend(["vega_lite", "ascii"])
    else:
        if supports_interaction:
            from superset.mcp_service.chart.preview_utils import (
                plugin_unsupported_preview,
            )
            from superset.mcp_service.chart.registry import plugin_for_viz_type

            optimal_formats.append("interactive")
            owner = plugin_for_viz_type(viz_type)
            if (
                owner is None or owner.supports_vega_lite_preview
            ) and plugin_unsupported_preview(viz_type, "vega_lite") is None:
                optimal_formats.append("vega_lite")
        optimal_formats.extend(["ascii", "table"])

    # Classify data types
    data_types = []
    if viz_type == "bullet":
        data_types.append("metric")
        if getattr(config, "dimensions", None):
            data_types.append("categorical")
    if hasattr(config, "x") and config.x:
        data_types.append("categorical" if not config.x.is_metric else "metric")
    if hasattr(config, "y") and config.y:
        data_types.extend(["metric"] * len(_as_column_list(config.y)))
    if isinstance(config, SunburstChartConfig):
        data_types.extend(["categorical", "hierarchical", "metric"])
    if "time" in viz_type or "timeseries" in viz_type:
        data_types.append("time_series")

    return ChartCapabilities(
        supports_interaction=supports_interaction,
        supports_real_time=supports_real_time,
        supports_drill_down=supports_drill_down,
        supports_export=True,  # All charts can be exported
        optimal_formats=optimal_formats,
        data_types=(
            remove_duplicates(data_types)
            if viz_type == "bullet"
            else list(set(data_types))
        ),
    )


def analyze_chart_semantics(viz_type: str | None, config: Any) -> ChartSemantics:
    """Generate semantic understanding of the chart."""
    if not viz_type:
        viz_type = _resolve_viz_type(config)

    # Generate primary insight based on chart type
    insights_map = {
        "echarts_timeseries_line": "Shows trends and changes over time",
        "echarts_timeseries_bar": "Compares values across categories or time periods",
        "table": "Displays detailed data in tabular format",
        "ag-grid-table": (
            "Interactive table with advanced features like column resizing, "
            "sorting, filtering, and server-side pagination"
        ),
        "country_map": "Colors regional boundaries by an aggregated metric",
        "world_map": "Colors countries by a metric with optional metric-sized bubbles",
        "deck_scatter": (
            "Plots numeric latitude/longitude locations with optional sized points"
        ),
        "pie": "Shows proportional relationships within a dataset",
        "echarts_area": "Emphasizes cumulative totals and part-to-whole relationships",
        "pivot_table_v2": (
            "Cross-tabulates data with rows, columns, and aggregated metrics "
            "for multi-dimensional analysis"
        ),
        "ag-grid-pivot-table": (
            "Interactively cross-tabulates data with AG Grid row groups, pivot "
            "columns, value aggregation, and side-panel reconfiguration"
        ),
        "mixed_timeseries": (
            "Combines two different chart types on the same time axis "
            "for comparing related metrics with different scales"
        ),
        "handlebars": (
            "Renders data using a custom Handlebars HTML template for "
            "fully flexible layouts like KPI cards, leaderboards, and reports"
        ),
        "big_number": (
            "Displays a key metric with a trendline showing "
            "how the value changes over time"
        ),
        "big_number_total": (
            "Highlights a single key metric value as a prominent number"
        ),
        "sunburst_v2": (
            "Shows hierarchical part-to-whole relationships, with each ring "
            "adding a deeper categorical level"
        ),
    }

    primary_insight = insights_map.get(
        viz_type, f"Visualizes data using {viz_type} format"
    )

    # Generate data story
    columns = []
    # SQL metrics have no name; fall back to label or the expression. Bubble
    # puts a metric in x as well as y, so both sides need the fallback.
    if hasattr(config, "x") and config.x:
        columns.append(config.x.name or config.x.label or config.x.sql_expression)
    if hasattr(config, "y") and config.y:
        columns.extend(
            [
                col.name or col.label or col.sql_expression
                for col in _as_column_list(config.y)
            ]
        )
    if isinstance(config, SunburstChartConfig):
        columns.extend(dimension.name for dimension in config.hierarchy)
        columns.append(
            config.metric.name or config.metric.label or config.metric.sql_expression
        )

    if columns:
        ellipsis = "..." if len(columns) > 3 else ""
        data_story = (
            f"This {viz_type} chart analyzes {', '.join(columns[:3])}{ellipsis}"
        )
    else:
        data_story = "This chart provides insights into the selected dataset"

    # Generate recommended actions
    recommended_actions = [
        "Review data patterns and trends",
        "Consider filtering or drilling down for more detail",
        "Export chart for reporting or sharing",
    ]

    if viz_type in ["echarts_timeseries_line", "echarts_timeseries_bar"]:
        recommended_actions.append("Analyze seasonal patterns or cyclical trends")

    return ChartSemantics(
        primary_insight=primary_insight,
        data_story=data_story,
        recommended_actions=recommended_actions,
        anomalies=[],  # Would need actual data analysis to populate
        statistical_summary={},  # Would need actual data analysis to populate
    )


def preserve_previous_adhoc_filters(
    new_form_data: dict[str, Any], previous_form_data: dict[str, Any]
) -> None:
    """Preserve saved filters without dropping mapper-generated bindings.

    Saved predicates the caller did not mention survive the update, while the
    bindings generated for the new config are appended when they are not
    already represented. A stale temporal binding is dropped when the config
    rebinds the time filter to a different subject.
    """
    previous_filters = previous_form_data.get("adhoc_filters")
    if not isinstance(previous_filters, list) or not previous_filters:
        return

    generated_filters = new_form_data.get("adhoc_filters", [])
    previous_binding = previous_form_data.get(MCP_DASHBOARD_TIME_FILTER_SUBJECT)
    new_binding = new_form_data.get(MCP_DASHBOARD_TIME_FILTER_SUBJECT)
    merged_filters = [
        filter_
        for filter_ in previous_filters
        if not (
            previous_binding
            and previous_binding != new_binding
            and isinstance(filter_, dict)
            and filter_.get("operator") == FilterOperator.TEMPORAL_RANGE.value
            and filter_.get("subject") == previous_binding
            and filter_.get("comparator") == NO_TIME_RANGE
        )
    ]
    for generated_filter in generated_filters:
        if not isinstance(generated_filter, dict):
            if generated_filter not in merged_filters:
                merged_filters.append(generated_filter)
            continue

        # A saved temporal predicate on the same subject wins over the
        # generated default, so only the comparator-insensitive match is
        # treated as already represented for TEMPORAL_RANGE.
        is_same_filter = any(
            isinstance(previous_filter, dict)
            and previous_filter.get("clause") == generated_filter.get("clause")
            and previous_filter.get("expressionType")
            == generated_filter.get("expressionType")
            and previous_filter.get("subject") == generated_filter.get("subject")
            and previous_filter.get("operator") == generated_filter.get("operator")
            and (
                generated_filter.get("operator") == FilterOperator.TEMPORAL_RANGE.value
                or previous_filter.get("comparator")
                == generated_filter.get("comparator")
            )
            for previous_filter in merged_filters
        )
        if not is_same_filter:
            merged_filters.append(generated_filter)

    new_form_data["adhoc_filters"] = merged_filters


def _apply_geographic_temporal_update(
    form_data: dict[str, Any], config: ChartConfig
) -> None:
    """Apply explicit time changes after native controls have been merged."""
    if "temporal_column" not in config.model_fields_set:
        return
    # Native granularity takes precedence over the requested adhoc binding.
    form_data.pop("granularity_sqla", None)
    if config.temporal_column is None:
        form_data["adhoc_filters"] = _without_generated_dashboard_time_filter(form_data)
        form_data.pop(MCP_DASHBOARD_TIME_FILTER_SUBJECT, None)


def merge_geographic_update_form_data(  # noqa: C901
    existing: dict[str, Any],
    mapped: dict[str, Any],
    config: ChartConfig,
    *,
    dataset_rebind: bool,
) -> dict[str, Any]:
    """Preserve omitted native controls; clear explicit nullable roles and filters.

    Rebinding drops old dataset references and Jinja/query state. All optional
    roles are remapped from the complete target-dataset config.
    """
    if dataset_rebind:
        existing = {
            key: value
            for key, value in existing.items()
            if key
            in {
                "linear_color_scheme",
                "number_format",
                "max_bubble_size",
                "point_unit",
                "color_by",
                "color_picker",
                "color_scheme",
                "y_axis_format",
                "map_renderer",
                "maplibre_style",
                "mapbox_style",
                "min_radius",
                "max_radius",
                "multiplier",
            }
        }
    field_map = {
        "country": "select_country",
        "region_format": "region_format",
        "country_format": "country_fieldtype",
        "entity": "entity",
        "metric": "metric",
        "secondary_metric": "secondary_metric",
        "dimension": "dimension",
        "show_bubbles": "show_bubbles",
        "max_bubble_size": "max_bubble_size",
        "sort_by_metric": "sort_by_metric",
        "linear_color_scheme": "linear_color_scheme",
        "number_format": "number_format",
        "row_limit": "row_limit",
        "time_range": "time_range",
        "point_unit": "point_unit",
    }
    fields = config.model_fields_set
    patch = dict(mapped)
    if "temporal_column" in fields and config.temporal_column is None:
        patch["adhoc_filters"] = _without_generated_dashboard_time_filter(patch)
    elif "temporal_column" not in fields and not dataset_rebind:
        # Omission keeps the saved dashboard-time binding instead of remapping
        # it to the dataset default the mapper generated for this update.
        # An absent marker also preserves an explicitly cleared binding.
        saved_binding = [
            filter_
            for filter_ in existing.get("adhoc_filters") or []
            if filter_ not in _without_generated_dashboard_time_filter(existing)
        ]
        patch["adhoc_filters"] = [
            *saved_binding,
            *_without_generated_dashboard_time_filter(patch),
        ]
        if binding := existing.get(MCP_DASHBOARD_TIME_FILTER_SUBJECT):
            patch[MCP_DASHBOARD_TIME_FILTER_SUBJECT] = binding
        else:
            patch.pop(MCP_DASHBOARD_TIME_FILTER_SUBJECT, None)
    # Native UI-only presentation controls are not part of this public config.
    for key in (
        "color_by",
        "color_picker",
        "color_scheme",
        "y_axis_format",
        "map_renderer",
        "maplibre_style",
        "mapbox_style",
        "viewport",
        "autozoom",
        "min_radius",
        "max_radius",
        "multiplier",
    ):
        if key in existing:
            patch.pop(key, None)
    for source, target in field_map.items():
        if source not in fields and target in existing:
            patch.pop(target, None)
    if not {"radius", "radius_metric"} & fields and "point_radius_fixed" in existing:
        patch.pop("point_radius_fixed", None)
    if "filters" not in fields:
        source_form = dict(existing)
        if "temporal_column" in fields:
            source_form["adhoc_filters"] = _without_generated_dashboard_time_filter(
                existing
            )
        preserve_previous_adhoc_filters(patch, source_form)
    merged = {**existing, **patch}
    _apply_geographic_temporal_update(merged, config)
    if "time_range" in fields and getattr(config, "time_range", None) is None:
        merged.pop("time_range", None)
    if "filters" in fields:
        merged["adhoc_filters"] = patch.get("adhoc_filters", [])
        for key in ("filters", "where", "having"):
            merged.pop(key, None)
    return merged
