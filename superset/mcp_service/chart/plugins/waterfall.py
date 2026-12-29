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

"""Waterfall chart type plugin."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, ClassVar

from superset.mcp_service.chart.chart_utils import (
    _summarize_filters,
    is_column_truly_temporal,
    map_waterfall_config,
)
from superset.mcp_service.chart.guidance import ChartGuidance
from superset.mcp_service.chart.plugin import BaseChartPlugin
from superset.mcp_service.chart.schemas import ColumnRef, WaterfallChartConfig
from superset.mcp_service.chart.validation.dataset_validator import DatasetValidator
from superset.mcp_service.common.error_schemas import ChartGenerationError


class WaterfallChartPlugin(BaseChartPlugin):
    """Plugin for waterfall chart type."""

    query_role_keys = BaseChartPlugin.query_role_keys | {"x_axis"}
    chart_type = "waterfall"
    display_name = "Waterfall Chart"
    guidance: ClassVar[ChartGuidance | None] = ChartGuidance(
        goals=(
            "comparison",
            "part_to_whole",
        ),
        question=("Which increases and decreases lead to the net change?"),
        data=(
            "An `x_axis` with about 3 to 15 steps, drawn in ascending order, so "
            "use dates, numbers or zero-padded names such as '01. Price', and one "
            "additive `metric` that holds the signed change of each step, not its "
            "level. An optional `breakdown` splits each step into contributors."
        ),
        method=(
            "Bars float from the running total, so each start equals the previous "
            "end and the final total is the sum of all steps. A metric that is "
            "already a level, such as month-end balance, would be added up again: "
            "compute the difference in the dataset first."
        ),
        avoid=(
            "Levels instead of changes; averages, ratios or distinct counts; many "
            "steps."
        ),
        alternatives={
            "xy": ("the level over time matters"),
            "funnel": ("a population only shrinks through ordered stages"),
        },
    )
    native_viz_types: ClassVar[Mapping[str, str]] = {
        "waterfall": "Waterfall Chart",
    }

    def pre_validate(
        self,
        config: dict[str, Any],
    ) -> ChartGenerationError | None:
        missing_fields = []
        if "x_axis" not in config:
            missing_fields.append(
                "'x_axis' (period/category column, one step per value)"
            )
        if "metric" not in config:
            missing_fields.append("'metric' (value whose per-step change is plotted)")

        if missing_fields:
            return ChartGenerationError(
                error_type="missing_waterfall_fields",
                message=(
                    f"Waterfall missing required fields: {', '.join(missing_fields)}"
                ),
                details=(
                    "Waterfall charts show how sequential increases and "
                    "decreases across the x_axis values accumulate into a total"
                ),
                suggestions=[
                    "Add 'x_axis': {'name': 'month'}",
                    "Add 'metric': {'name': 'revenue_delta', 'aggregate': 'SUM'}",
                    "Example: {'chart_type': 'waterfall', "
                    "'x_axis': {'name': 'month'}, "
                    "'metric': {'name': 'revenue_delta', 'aggregate': 'SUM'}}",
                ],
                error_code="MISSING_WATERFALL_FIELDS",
            )
        return None

    def extract_column_refs(self, config: Any) -> list[ColumnRef]:
        if not isinstance(config, WaterfallChartConfig):
            return []
        refs: list[ColumnRef] = [config.x_axis, config.metric]
        if config.breakdown:
            refs.append(config.breakdown)
        if config.filters:
            for f in config.filters:
                refs.append(ColumnRef(name=f.column))
        return refs

    def to_form_data(
        self, config: Any, dataset_id: int | str | None = None
    ) -> dict[str, Any]:
        return map_waterfall_config(config)

    def apply_temporal_columns(
        self,
        config: Any,
        form_data: dict[str, Any],
        temporal_columns: set[str],
    ) -> None:
        """Reject a time grain when the published x-axis is categorical."""
        if config.time_grain and not is_column_truly_temporal(
            config.x_axis.name or "", None, temporal_columns=temporal_columns
        ):
            raise ValueError(
                f"Waterfall time_grain requires a temporal x_axis, but "
                f"'{config.x_axis.name}' is not temporal in the semantic view"
            )

    def generate_name(self, config: Any, dataset_name: str | None = None) -> str:
        metric_name = config.metric.label or config.metric.name
        axis = config.x_axis.label or config.x_axis.name
        what = f"{metric_name} waterfall by {axis}"
        if config.breakdown:
            what += f" ({config.breakdown.label or config.breakdown.name})"
        context = _summarize_filters(config.filters)
        return self._with_context(what, context)

    def post_map_validate(
        self,
        config: Any,
        form_data: dict[str, Any],
        dataset_id: int | str | None = None,
    ) -> ChartGenerationError | None:
        """Reject time_grain on a non-temporal x_axis.

        The mapper sets time_grain_sqla/granularity_sqla when time_grain is
        given; applying DATE_TRUNC to a non-temporal x_axis (e.g. a category
        or a BIGINT year) errors or produces nonsense at query time. Only
        validated when time_grain is set and dataset context is available.
        """
        if not isinstance(config, WaterfallChartConfig):
            return None
        if not config.time_grain or dataset_id is None:
            return None
        if is_column_truly_temporal(config.x_axis.name or "", dataset_id):
            return None
        return ChartGenerationError(
            error_type="non_temporal_waterfall_grain",
            message=(
                f"time_grain='{config.time_grain}' requires a temporal "
                f"x_axis, but '{config.x_axis.name}' is not a DATE/DATETIME/"
                "TIMESTAMP column."
            ),
            details=(
                "time_grain buckets a temporal x_axis; for a category or "
                "numeric x_axis, omit time_grain (each value is already one "
                "waterfall step)."
            ),
            suggestions=[
                "Remove time_grain for a non-temporal x_axis",
                "Use get_dataset_info to find a temporal column for x_axis",
            ],
            error_code="NON_TEMPORAL_WATERFALL_GRAIN",
        )

    def resolve_viz_type(self, config: Any) -> str:
        return "waterfall"

    def normalize_column_refs(self, config: Any, dataset_context: Any) -> Any:
        config_dict = config.model_dump(exclude_unset=True)

        for key in ("x_axis", "breakdown"):
            col = config_dict.get(key)
            if col and not col.get("sql_expression") and not col.get("saved_metric"):
                col["name"] = DatasetValidator.get_canonical_column_name(
                    col["name"], dataset_context
                )
        if metric := config_dict.get("metric"):
            if metric.get("sql_expression"):
                pass
            elif metric.get("saved_metric"):
                metric["name"] = DatasetValidator.get_canonical_metric_name(
                    metric["name"], dataset_context
                )
            else:
                metric["name"] = DatasetValidator.get_canonical_column_name(
                    metric["name"], dataset_context
                )
        DatasetValidator.normalize_filters(config_dict, dataset_context)
        return WaterfallChartConfig.model_validate(config_dict)

    def schema_error_hint(self) -> ChartGenerationError | None:
        return ChartGenerationError(
            error_type="waterfall_validation_error",
            message="Waterfall configuration validation failed",
            details=(
                "The waterfall configuration is missing required fields or "
                "has invalid structure"
            ),
            suggestions=[
                "Ensure 'x_axis' has 'name' pointing at a period/category "
                "column (often temporal)",
                "Ensure 'metric' has 'name' and 'aggregate' (or saved_metric=True)",
                "'breakdown' (alias: groupby) is a single optional category column",
                "Example: {'chart_type': 'waterfall', "
                "'x_axis': {'name': 'month'}, "
                "'metric': {'name': 'revenue_delta', 'aggregate': 'SUM'}, "
                "'breakdown': {'name': 'region'}}",
            ],
            error_code="WATERFALL_VALIDATION_ERROR",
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
        from superset.common.form_data_query_context import (
            normalize_time_column,
            waterfall_orderby,
        )
        from superset.mcp_service.chart.chart_helpers import (
            build_single_query_dict,
            normalize_groupby,
            resolve_shared_metrics,
        )

        # Match Waterfall buildQuery: the x-axis category (or legacy time
        # column) plus breakdown, ordered by those columns so the running total
        # and grand total follow the axis, with an optional x_axis_sort leading.
        axis = form_data.get("x_axis") or form_data.get("granularity_sqla")
        columns = list(axis) if isinstance(axis, list) else [axis] if axis else []
        columns.extend(normalize_groupby(form_data))
        query = build_single_query_dict(
            form_data, columns, resolve_shared_metrics(form_data), row_limit=row_limit
        )
        query["orderby"] = waterfall_orderby(
            form_data, columns, query.get("metrics") or []
        )
        # Bind the time grain to the SQL time column, as extractExtras does.
        granularity = form_data.get("granularity", form_data.get("granularity_sqla"))
        if granularity is not None:
            query["granularity"] = granularity
        if form_data.get("time_grain_sqla") is not None:
            query.setdefault("extras", {})["time_grain_sqla"] = form_data[
                "time_grain_sqla"
            ]
        return [normalize_time_column(form_data, query)]
