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
"""Resolve authorized semantic chart targets and validate saved references."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, cast, TYPE_CHECKING
from uuid import UUID

from superset.daos.datasource import DatasourceDAO
from superset.daos.exceptions import DatasourceNotFound, DatasourceValueIsIncorrect
from superset.exceptions import SupersetSecurityException
from superset.mcp_service.chart.schemas import ChartConfig, ColumnRef
from superset.mcp_service.chart.validation.dataset_validator import DatasetValidator
from superset.mcp_service.common.error_schemas import (
    ChartGenerationError,
    DatasetContext,
)
from superset.utils import json
from superset.utils.core import DatasourceType

if TYPE_CHECKING:
    from superset.mcp_service.chart.plugin import ChartTypePlugin
    from superset.semantic_layers.models import SemanticView

logger: logging.Logger = logging.getLogger(__name__)

SEMANTIC_VIEW_ADHOC_ERROR: str = "semantic_view_adhoc_not_supported"
SEMANTIC_VIEW_SORT_METRIC_ERROR: str = "semantic_view_sort_metric_not_in_chart"
VIEW_NOT_FOUND_ERROR: str = "view_not_found"


@dataclass(frozen=True)
class ChartDatasource:
    """Carry an authorized semantic view and its family-qualified identity."""

    explorable: SemanticView
    datasource_type: DatasourceType
    id: int
    name: str

    @property
    def form_data_datasource(self) -> str:
        """Return the source identity expected by Explore."""
        return f"{self.id}__{self.datasource_type.value}"

    @property
    def explore_url_path(self) -> str:
        """Return the basic Explore path for the resolved source."""
        return (
            f"/explore/?datasource_type={self.datasource_type.value}"
            f"&datasource_id={self.id}"
        )


def resolve_semantic_view(view_id: int | str | UUID) -> ChartDatasource | None:
    """Resolve and authorize a view before exposing metadata."""
    # The registry's selected model is SemanticView; no cross-family fallback.
    try:
        view: SemanticView = cast(
            "SemanticView",
            DatasourceDAO.get_datasource(
                DatasourceType.SEMANTIC_VIEW,
                str(view_id) if isinstance(view_id, UUID) else view_id,
            ),
        )
        view.raise_for_access()
    except (DatasourceNotFound, DatasourceValueIsIncorrect, SupersetSecurityException):
        return None

    return ChartDatasource(
        explorable=view,
        datasource_type=DatasourceType.SEMANTIC_VIEW,
        id=view.id,
        name=view.name,
    )


def stamp_new_semantic_selections(
    form_data: dict[str, Any], target: ChartDatasource
) -> None:
    """Stamp freshly selected members, never retained selections from a saved chart."""
    version: str | None = target.explorable.implementation.selection_identity_version
    if isinstance(version, str):
        form_data["semantic_selection_version"] = version


def build_context_from_explorable(target: ChartDatasource) -> DatasetContext:
    """Adapt authorized host metadata without assuming table columns."""
    view: SemanticView = target.explorable
    return DatasetContext(
        id=target.id,
        table_name=target.name,
        schema=None,
        database_name="",
        available_columns=[
            {
                "name": column.column_name,
                "type": column.type,
                "is_temporal": column.is_dttm,
                "is_numeric": False,
            }
            for column in view.columns
        ],
        available_metrics=[
            {
                "name": metric.metric_name,
                "expression": metric.expression,
                "description": metric.description,
            }
            for metric in view.metrics
        ],
    )


def view_not_found_error(view_id: int | str | UUID) -> ChartGenerationError:
    """Describe a missing or inaccessible view without protected metadata."""
    return ChartGenerationError(
        error_type=VIEW_NOT_FOUND_ERROR,
        error_code="MCP_SEMANTIC_VIEW_NOT_FOUND",
        message=f"Semantic view not found: {view_id}.",
        details=(
            "No matching semantic view is visible to you; "
            "view and dataset IDs are unrelated."
        ),
        suggestions=[
            "Use the view_id returned by list_metrics for the semantic view",
            "Check that you have access to the semantic view",
        ],
    )


def validate_semantic_view_config(
    config: ChartConfig,
    target: ChartDatasource,
    *,
    validate_temporal_values: bool = True,
) -> tuple[bool, ChartGenerationError | None, DatasetContext]:
    """Reject ad-hoc expressions and validate saved names against the view."""
    context: DatasetContext = build_context_from_explorable(target)
    ref: ColumnRef
    for ref in DatasetValidator._extract_column_references(config):
        if ref.aggregate or ref.sql_expression:
            expression: str = (
                f"{ref.aggregate}({ref.name})"
                if ref.aggregate
                else str(ref.sql_expression)
            )
            return (
                False,
                ChartGenerationError(
                    error_type=SEMANTIC_VIEW_ADHOC_ERROR,
                    error_code="MCP_SEMANTIC_VIEW_ADHOC_NOT_SUPPORTED",
                    message=(
                        f"Ad-hoc expression '{expression}' is not supported "
                        "on semantic views."
                    ),
                    details="Use the view's predefined metrics and dimensions.",
                    suggestions=[
                        'Use {"name": "<metric>", "saved_metric": true}',
                        "Use get_compatible_dimensions to select dimensions",
                        "Saved metrics: "
                        + ", ".join(
                            metric["name"] for metric in context.available_metrics[:15]
                        ),
                    ],
                ),
                context,
            )
    valid: bool
    error: ChartGenerationError | None
    valid, error = DatasetValidator.validate_against_dataset(
        config,
        target.id,
        dataset_context=context,
        validate_temporal_values=validate_temporal_values,
    )
    return valid, error, context


def _saved_dimension_name(value: object) -> object:
    """Extract a saved column name without accepting an ad-hoc expression."""
    if not isinstance(value, dict):
        return value
    if value.get("expressionType") not in (None, "SIMPLE") or value.get(
        "sqlExpression"
    ):
        return value
    return value.get("column_name")


def normalize_semantic_gantt_form_data(form_data: dict[str, Any]) -> dict[str, Any]:
    """Persist validated Gantt saved columns as queryable semantic names."""
    if form_data.get("viz_type") != "gantt_chart":
        return form_data
    normalized: dict[str, Any] = dict(form_data)
    key: str
    for key in ("start_time", "end_time", "y_axis", "series"):
        if key in normalized:
            normalized[key] = _saved_dimension_name(normalized[key])
    for key in ("series", "tooltip_columns"):
        values: object = normalized.get(key)
        if isinstance(values, list):
            normalized[key] = [_saved_dimension_name(column) for column in values]
    return normalized


def _gantt_column_shape_error(form_data: dict[str, Any]) -> ChartGenerationError | None:
    """Reject Gantt role shapes the query builder cannot consume."""
    if form_data.get("viz_type") != "gantt_chart":
        return None
    from superset.mcp_service.chart.chart_helpers import resolve_gantt_query_fields

    try:
        resolve_gantt_query_fields(normalize_semantic_gantt_form_data(form_data))
    except ValueError:
        return ChartGenerationError(
            error_type="column_not_found",
            message="The chart contains dimensions not available on the target view.",
            details="A retained Gantt query role has an invalid shape.",
        )
    return None


def validate_semantic_view_form_data(
    form_data: dict[str, Any],
    target: ChartDatasource,
    *,
    temporal_form_data: dict[str, Any] | None = None,
) -> ChartGenerationError | None:
    """Validate retained query roles before a semantic rebind or preview."""
    # Avoid plugin-loading cycles: plugins import schemas and their validators.
    from superset.mcp_service.chart.chart_helpers import (
        _SORT_METRIC_VIZ_TYPES,
        resolve_sort_metric,
    )
    from superset.mcp_service.chart.registry import plugin_for_viz_type

    viz_type: object = form_data.get("viz_type")
    plugin: ChartTypePlugin | None = (
        plugin_for_viz_type(viz_type) if isinstance(viz_type, str) else None
    )
    if plugin is None:
        return ChartGenerationError(
            error_type="unsupported_chart_type",
            message="The chart type is not supported for semantic-view validation.",
            details=(
                "Retained query roles cannot be validated for an unknown chart type."
            ),
            suggestions=[
                "Provide a complete configuration using a supported chart type"
            ],
        )
    context: DatasetContext = build_context_from_explorable(target)
    state_error: ChartGenerationError | None = plugin.validate_form_data_state(
        form_data, context
    )
    if state_error is not None:
        return state_error
    metrics: set[str] = {metric["name"] for metric in context.available_metrics}
    columns: set[str] = {column["name"] for column in context.available_columns}
    filter_error: ChartGenerationError | None = _validate_semantic_filters(form_data)
    if filter_error is not None:
        return filter_error
    metric_values: list[object] = [
        *(form_data.get("metrics") or []),
        *(form_data.get("metrics_b") or []),
        *(form_data.get("tooltip_metrics") or []),
        *(form_data.get("percent_metrics") or []),
    ] + [
        form_data[key]
        for key in (
            "metric",
            "secondary_metric",
            "timeseries_limit_metric",
            "timeseries_limit_metric_b",
            "series_limit_metric",
            "x",
            "y",
            "size",
        )
        if form_data.get(key) is not None
    ]
    sort_metric: object = resolve_sort_metric(form_data)
    if sort_metric is not None:
        metric_values.append(sort_metric)
    if any(
        not isinstance(value, str) or value not in metrics for value in metric_values
    ):
        return ChartGenerationError(
            error_type=SEMANTIC_VIEW_ADHOC_ERROR,
            error_code="MCP_SEMANTIC_VIEW_ADHOC_NOT_SUPPORTED",
            message="The chart must use saved metrics from the selected view.",
            details="A retained metric is not a saved metric on the selected view.",
            suggestions=["Provide a complete configuration valid for the target view"],
        )
    shape_error: ChartGenerationError | None = _gantt_column_shape_error(form_data)
    if shape_error is not None:
        return shape_error
    dimensions: list[object] = [
        (
            _saved_dimension_name(dimension)
            if viz_type == "gantt_chart"
            and key in ("start_time", "end_time", "y_axis", "series", "tooltip_columns")
            else dimension
        )
        for key in (
            "groupby",
            "groupby_b",
            "columns",
            "all_columns",
            "entity",
            "series",
            "groupbyRows",
            "groupbyColumns",
            "start_time",
            "end_time",
            "y_axis",
            "tooltip_columns",
            "column",
        )
        for dimension in (
            [form_data[key]]
            if isinstance(form_data.get(key), (str, dict))
            else form_data.get(key) or []
        )
    ] + [form_data[key] for key in ("x_axis", "granularity_sqla") if form_data.get(key)]
    if any(not isinstance(value, str) or value not in columns for value in dimensions):
        return ChartGenerationError(
            error_type="column_not_found",
            message="The chart contains dimensions not available on the target view.",
            details="A retained dimension is absent from the selected view.",
            suggestions=["Provide a complete configuration valid for the target view"],
        )
    # Bubble's orderby was validated as a single saved metric above, not tuples.
    ordering_data: dict[str, Any] = (
        {**form_data, "orderby": []}
        if viz_type in _SORT_METRIC_VIZ_TYPES
        else form_data
    )
    ordering_error: ChartGenerationError | None = _validate_semantic_ordering(
        ordering_data, columns | metrics
    )
    if ordering_error is not None:
        return ordering_error
    sort_error: ChartGenerationError | None = _unselected_sort_metric_error(
        form_data, target, metrics, columns
    )
    if sort_error is not None:
        return sort_error
    # avoid circular import: compile imports schemas, whose plugins load validators.
    from superset.mcp_service.chart.compile import _validate_adhoc_filter_columns

    # Retained B filters must remain valid even on single-query chart types.
    # Preserve the other containers for the shared final-form validation.
    return _validate_adhoc_filter_columns(
        {
            **form_data,
            "adhoc_filters": [
                *(form_data.get("adhoc_filters") or []),
                *(form_data.get("adhoc_filters_b") or []),
            ],
        },
        context,
        temporal_form_data=temporal_form_data,
    )


def _unselected_sort_metric_error(
    form_data: dict[str, Any],
    target: ChartDatasource,
    metric_names: set[str],
    dimension_names: set[str],
) -> ChartGenerationError | None:
    """Refuse the sort the semantic query would reject at preview time.

    The shared builder mirrors the frontend's buildQuery, including
    ``normalizeOrderBy`` copying a series limit metric into ``orderby``, so the
    rule sees the ordering the chart will actually request. Box Plot keeps its
    series limit metric out of ``orderby`` and may rank by any view metric.
    """
    from superset.mcp_service.chart.chart_helpers import (
        build_query_dicts_from_form_data,
    )
    from superset.semantic_layers.ordering import (
        unselected_sort_metric,
        unselected_sort_metric_message,
    )

    try:
        # No id: a semantic view has no database engine, so the builder's
        # engine lookup would refetch the view only to fall back to "base".
        queries: list[dict[str, Any]] = build_query_dicts_from_form_data(
            form_data, None, target.datasource_type.value
        )
    except (KeyError, TypeError, ValueError):
        # Query-shape failures surface from the compile check or the preview.
        logger.debug("Skipped the semantic sort check: query build failed")
        return None
    query: dict[str, Any]
    for query in queries:
        if query.get("is_window_totals"):
            # A paged table's window query selects only its percent metrics;
            # the host adds the page's sort metrics to it before it runs.
            continue
        name: str | None = unselected_sort_metric(
            query.get("orderby") or [],
            selected_metrics=query.get("metrics") or [],
            metric_names=metric_names,
            dimension_names=dimension_names,
        )
        if name is None:
            continue
        label: str = next(
            (
                metric.verbose_name or name
                for metric in target.explorable.metrics
                if metric.metric_name == name
            ),
            name,
        )
        return ChartGenerationError(
            error_type=SEMANTIC_VIEW_SORT_METRIC_ERROR,
            error_code="MCP_SEMANTIC_VIEW_SORT_METRIC_NOT_IN_CHART",
            message=unselected_sort_metric_message(label),
            details=f"The chart's ordering uses metric '{name}'.",
            suggestions=[
                f"Add '{name}' to the chart's metrics",
                "Sort or rank by one of the chart's metrics",
            ],
        )
    return None


def _validate_semantic_filters(
    form_data: dict[str, Any],
) -> ChartGenerationError | None:
    """Reject retained SQL expressions before validating dimension references."""
    if form_data.get("where") or form_data.get("having"):
        return ChartGenerationError(
            error_type=SEMANTIC_VIEW_ADHOC_ERROR,
            error_code="MCP_SEMANTIC_VIEW_ADHOC_NOT_SUPPORTED",
            message="SQL WHERE/HAVING expressions are not supported on semantic views.",
            details="Replace SQL expressions with simple dimension filters.",
        )
    filter_value: object
    for filter_value in [
        *(form_data.get("adhoc_filters") or []),
        *(form_data.get("adhoc_filters_b") or []),
    ]:
        if (
            not isinstance(filter_value, dict)
            or filter_value.get("expressionType") not in (None, "SIMPLE")
            or filter_value.get("sqlExpression")
        ):
            return ChartGenerationError(
                error_type=SEMANTIC_VIEW_ADHOC_ERROR,
                error_code="MCP_SEMANTIC_VIEW_ADHOC_NOT_SUPPORTED",
                message="SQL filters are not supported on semantic views.",
                details="Replace SQL expressions with simple dimension filters.",
                suggestions=["Use simple filters on saved dimensions"],
            )
    return None


def _validate_semantic_ordering(
    form_data: dict[str, Any], names: set[str]
) -> ChartGenerationError | None:
    """Accept only named saved references in retained native sort controls."""
    entry: object
    for entry in [
        *(form_data.get("order_by_cols") or []),
        *(form_data.get("orderby") or []),
        *(form_data.get("orderby_b") or []),
    ]:
        try:
            ordering: object = json.loads(entry) if isinstance(entry, str) else entry
        except ValueError:
            ordering = None
        if (
            not isinstance(ordering, (list, tuple))
            or len(ordering) != 2
            or not isinstance(ordering[0], str)
            or ordering[0] not in names
            or not isinstance(ordering[1], bool)
        ):
            return ChartGenerationError(
                error_type=SEMANTIC_VIEW_ADHOC_ERROR,
                error_code="MCP_SEMANTIC_VIEW_ADHOC_NOT_SUPPORTED",
                message="Semantic sorting requires a saved metric or dimension.",
                details="Replace retained sort expressions with target view names.",
            )
    return None
