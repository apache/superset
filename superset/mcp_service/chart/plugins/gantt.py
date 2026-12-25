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

"""ECharts Gantt chart type plugin."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, ClassVar

from pydantic import ValidationError

from superset.exceptions import QueryObjectValidationError
from superset.mcp_service.chart.chart_utils import _summarize_filters, map_gantt_config
from superset.mcp_service.chart.guidance import ChartGuidance
from superset.mcp_service.chart.plugin import BaseChartPlugin
from superset.mcp_service.chart.schemas import (
    ChartError,
    ColumnRef,
    GanttChartConfig,
    VegaLitePreview,
)
from superset.mcp_service.chart.validation.dataset_validator import (
    AmbiguousDatasetReferenceError,
    DatasetValidator,
    GanttSemanticNormalizationError,
)
from superset.mcp_service.common.error_schemas import ChartGenerationError


class GanttChartPlugin(BaseChartPlugin):
    """Plugin matching ``plugin-chart-echarts/src/Gantt``."""

    query_role_keys = BaseChartPlugin.query_role_keys | {
        "start_time",
        "end_time",
        "y_axis",
        "tooltip_columns",
        "tooltip_metrics",
    }
    chart_type = "gantt"
    display_name = "Gantt Chart"
    guidance: ClassVar[ChartGuidance | None] = ChartGuidance(
        goals=("schedule",),
        question=("When does each task start and end, and which tasks overlap?"),
        data=(
            "One row per interval with temporal `start_time` and `end_time` "
            "columns and a `category` for the row label. Intervals with the same "
            "`category` share a row and can hide each other, unless "
            "`subcategories` splits them by `series`. Use `series` for color. "
            "About 50 rows or fewer stay readable."
        ),
        method=(
            "Bar position and length show start and elapsed time. Elapsed time "
            "includes nights and weekends, so it is not effort. Dependencies and "
            "the critical path are not calculated."
        ),
        avoid=(
            "Events without a duration; rows with a missing end or an end before "
            "the start; total durations by category."
        ),
        alternatives={
            "xy": ("durations are summed or compared (kind='bar')"),
            "table": ("dates are looked up"),
        },
    )
    native_viz_types: ClassVar[Mapping[str, str]] = {
        "gantt_chart": "Gantt Chart",
    }
    allows_empty_result = True
    strict_dataset_rebind = True
    resizes_saved_preview = True

    def pre_validate(self, config: dict[str, Any]) -> ChartGenerationError | None:
        aliases = {
            "start_time": ("start_time", "startTime", "start"),
            "end_time": ("end_time", "endTime", "end"),
            "category": ("category", "task", "y_axis", "yAxis"),
        }
        missing = [
            name
            for name, keys in aliases.items()
            if not any(key in config for key in keys)
        ]
        if not missing:
            return None
        return ChartGenerationError(
            error_type="missing_gantt_fields",
            message=f"Gantt chart missing required fields: {', '.join(missing)}",
            details=(
                "A Gantt task needs temporal start/end columns and one task/category "
                "dimension (the frontend's y_axis control)."
            ),
            suggestions=[
                "Add start_time: {'name': 'start_time'}",
                "Add end_time: {'name': 'end_time'}",
                "Add category: {'name': 'task_name'}",
            ],
            error_code="MISSING_GANTT_FIELDS",
        )

    def extract_column_refs(self, config: Any) -> list[ColumnRef]:
        if not isinstance(config, GanttChartConfig):
            return []
        refs = [config.start_time, config.end_time, config.category]
        if config.series:
            refs.append(config.series)
        refs.extend(config.tooltip_columns)
        refs.extend(config.tooltip_metrics)
        refs.extend(ColumnRef(name=order.column) for order in config.order_by)
        refs.extend(ColumnRef(name=filter_.column) for filter_ in config.filters or [])
        return refs

    def to_form_data(
        self, config: Any, dataset_id: int | str | None = None
    ) -> dict[str, Any]:
        return map_gantt_config(config)

    def post_map_validate(
        self,
        config: Any,
        form_data: dict[str, Any],
        dataset_id: int | str | None = None,
    ) -> ChartGenerationError | None:
        """Enforce the temporal controls declared by the frontend contract."""
        if not isinstance(config, GanttChartConfig) or dataset_id is None:
            return None
        dataset_context = DatasetValidator._get_dataset_context(dataset_id)
        if dataset_context is None:
            return None

        non_temporal: list[str] = []
        updates: dict[str, Any] = {}
        for field, ref in (
            ("start_time", config.start_time),
            ("end_time", config.end_time),
        ):
            name = ref.name or ""
            column, matches = DatasetValidator._resolve_column_entry(
                name, dataset_context.available_columns
            )
            if matches:
                return DatasetValidator._build_ambiguous_reference_error(
                    AmbiguousDatasetReferenceError(name, matches, "physical column")
                )
            # Existence validation owns missing columns; avoid double-reporting.
            if column is not None and not column.get("is_temporal", False):
                non_temporal.append(name)
            elif column is not None and column["name"] != name:
                updates[field] = ref.model_copy(update={"name": column["name"]})
                if config.temporal_column == name:
                    updates["temporal_column"] = column["name"]

        if not non_temporal:
            if updates:
                # Map the generated dashboard time filter with the same physical name.
                form_data.update(map_gantt_config(config.model_copy(update=updates)))
            return None
        temporal_columns = sorted(
            column["name"]
            for column in dataset_context.available_columns
            if column.get("is_temporal", False)
        )
        return ChartGenerationError(
            error_type="non_temporal_gantt_time_column",
            message=(
                "Gantt start_time and end_time must be temporal columns; "
                f"non-temporal: {', '.join(non_temporal)}"
            ),
            details=(
                "The Explore control panel restricts both fields to Temporal. "
                "Using strings or numeric IDs would produce invalid task intervals."
            ),
            suggestions=(
                [f"Temporal columns in this dataset: {', '.join(temporal_columns)}"]
                if temporal_columns
                else ["Use get_dataset_info to inspect temporal dataset columns"]
            ),
            error_code="NON_TEMPORAL_GANTT_TIME_COLUMN",
        )

    def normalize_column_refs(  # noqa: C901
        self, config: Any, dataset_context: Any
    ) -> Any:
        explicit_fields = set(config.model_fields_set)
        config_dict = config.model_dump()

        def canonical_column(name: str, context: Any) -> str:
            try:
                return (
                    DatasetValidator.get_canonical_physical_column_name(name, context)
                    or name
                )
            except AmbiguousDatasetReferenceError as ex:
                raise GanttSemanticNormalizationError(f"Gantt {ex}") from ex

        def canonical_metric(name: str, _context: Any) -> str:
            try:
                return DatasetValidator.get_canonical_metric_name(name, dataset_context)
            except AmbiguousDatasetReferenceError as ex:
                raise GanttSemanticNormalizationError(f"Gantt {ex}") from ex

        if temporal_column := config_dict.get("temporal_column"):
            config_dict["temporal_column"] = canonical_column(
                temporal_column, dataset_context
            )
        for key in ("start_time", "end_time", "category", "series"):
            if ref := config_dict.get(key):
                ref["name"] = canonical_column(ref["name"], dataset_context)
        for ref in config_dict.get("tooltip_columns") or []:
            ref["name"] = canonical_column(ref["name"], dataset_context)
        for ref in config_dict.get("tooltip_metrics") or []:
            if ref.get("sql_expression"):
                continue
            resolver = canonical_metric if ref.get("saved_metric") else canonical_column
            ref["name"] = resolver(ref["name"], dataset_context)
        for order in config_dict.get("order_by") or []:
            order["column"] = canonical_column(order["column"], dataset_context)
        DatasetValidator.normalize_filters(config_dict, dataset_context)
        try:
            normalized = GanttChartConfig.model_validate(config_dict)
        except ValidationError as ex:
            reasons = "; ".join(error["msg"] for error in ex.errors()[:3])
            raise GanttSemanticNormalizationError(
                "Gantt column normalization produced an invalid semantic "
                f"configuration: {reasons}"
            ) from ex
        # ``model_dump()`` necessarily contains defaults, but mapping relies on
        # ``model_fields_set`` to distinguish omitted presentation controls from
        # explicitly supplied default values. Keep that request-level intent
        # after canonicalizing column names.
        normalized.model_fields_set.clear()
        normalized.model_fields_set.update(explicit_fields)
        return normalized

    def generate_name(self, config: Any, dataset_name: str | None = None) -> str:
        category = config.category.label or config.category.name
        what = f"{category} schedule"
        if config.series:
            what += f" by {config.series.label or config.series.name}"
        return self._with_context(what, _summarize_filters(config.filters))

    def resolve_viz_type(self, config: Any) -> str:
        return "gantt_chart"

    def schema_error_hint(self) -> ChartGenerationError | None:
        return ChartGenerationError(
            error_type="gantt_validation_error",
            message="Gantt chart configuration validation failed",
            details=(
                "Gantt requires distinct temporal start/end columns and one "
                "task/category dimension."
            ),
            suggestions=[
                "Use start_time and end_time ColumnRefs for temporal columns",
                "Use category (aliases: task, y_axis) for the task row dimension",
                "tooltip_metrics must be aggregate or saved metrics",
                "Use series to color tasks; subcategories=True requires series",
            ],
            error_code="GANTT_VALIDATION_ERROR",
        )

    def build_query_dicts(
        self,
        form_data: dict[str, Any],
        *,
        viz_type: str,
        engine: str,
        row_limit: int | None,
        order_desc: bool | None,
    ) -> list[dict[str, Any]] | None:
        from superset.mcp_service.chart.chart_helpers import (
            build_single_query_dict,
            resolve_gantt_query_fields,
        )

        try:
            columns, metrics, orderby, series_columns = resolve_gantt_query_fields(
                form_data
            )
        except ValueError as ex:
            raise QueryObjectValidationError(str(ex)) from ex
        query = build_single_query_dict(
            form_data, columns, metrics, row_limit=row_limit
        )
        query["orderby"] = orderby
        query["series_columns"] = series_columns
        return [query]

    def vega_lite_preview(
        self, data: list[Any], form_data: dict[str, Any]
    ) -> VegaLitePreview | ChartError | None:
        from superset.mcp_service.chart.preview_utils import (
            _generate_gantt_vega_lite_preview,
        )

        return _generate_gantt_vega_lite_preview(data, form_data)

    def merge_update_form_data(
        self,
        existing_form_data: dict[str, Any],
        new_form_data: dict[str, Any],
        config: Any,
        *,
        dataset_rebind: bool,
    ) -> dict[str, Any] | None:
        from superset.mcp_service.chart.chart_utils import merge_gantt_update_form_data

        if not isinstance(config, GanttChartConfig):
            return None
        return merge_gantt_update_form_data(
            existing_form_data, new_form_data, config, dataset_rebind
        )

    def validate_merged_form_data(
        self,
        form_data: Mapping[str, Any],
        dataset_id: int | str | None,
        dataset_context: Callable[[], Any] | None = None,
        update_config: Any = None,
    ) -> Any | None:
        from superset.mcp_service.chart.chart_utils import validate_gantt_form_data

        return validate_gantt_form_data(
            form_data,
            dataset_id,
            dataset_context=dataset_context() if dataset_context else None,
        )

    def finalize_update_form_data(
        self,
        existing_form_data: dict[str, Any],
        new_form_data: dict[str, Any],
        merged: dict[str, Any],
        config: Any,
    ) -> dict[str, Any]:
        from superset.mcp_service.chart.chart_utils import (
            _preserve_gantt_adhoc_filters,
        )

        # The Gantt mapper owns its complete control surface: the typed schema
        # rejects unmodeled native controls, so saved state is inherited only
        # through the modeled controls and the presentation allowlist the
        # update tools apply with merge_gantt_ui_config. An explicit filters
        # list, including [], keeps the mapper's generated time binding.
        merged = dict(new_form_data)
        if (
            isinstance(config, GanttChartConfig)
            and config.filters is None
            and existing_form_data.get("viz_type") == new_form_data.get("viz_type")
        ):
            _preserve_gantt_adhoc_filters(merged, existing_form_data, config)
        return merged
