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

"""Pie chart type plugin."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, ClassVar

from superset.mcp_service.chart.chart_utils import (
    _pie_chart_what,
    _summarize_filters,
    map_pie_config,
)
from superset.mcp_service.chart.guidance import ChartGuidance
from superset.mcp_service.chart.plugin import BaseChartPlugin
from superset.mcp_service.chart.schemas import ColumnRef, PieChartConfig
from superset.mcp_service.chart.validation.dataset_validator import DatasetValidator
from superset.mcp_service.common.error_schemas import ChartGenerationError


class PieChartPlugin(BaseChartPlugin):
    """Plugin for pie chart type."""

    chart_type = "pie"
    display_name = "Pie / Donut Chart"
    guidance: ClassVar[ChartGuidance | None] = ChartGuidance(
        goals=("part_to_whole",),
        question=("What share of the total does each of a few categories hold?"),
        data=(
            "One categorical `dimension` with 2 to about 6 values and one "
            "additive, nonnegative `metric`. The categories must be mutually "
            "exclusive and together make up the whole."
        ),
        method=(
            "Each slice angle is value / sum of the returned values. `row_limit` "
            "or a filter therefore changes the denominator, and the shares still "
            "add to 100%. Angle and area are read less accurately than length, so "
            "differences of a few percentage points are not visible without "
            "labels."
        ),
        avoid=(
            "Negative values; averages, ratios or distinct counts; overlapping "
            "categories; many or nearly equal slices; comparing several pies."
        ),
        alternatives={
            "xy": (
                "there are more categories, or close values have to be ranked "
                "(kind='bar')"
            ),
            "treemap_v2": ("there are many categories or a hierarchy"),
            "sunburst": ("the parts split into nested levels"),
        },
    )
    native_viz_types: ClassVar[Mapping[str, str]] = {
        "pie": "Pie Chart",
    }

    def pre_validate(
        self,
        config: dict[str, Any],
    ) -> ChartGenerationError | None:
        missing_fields = []

        if "dimension" not in config and "groupby" not in config:
            missing_fields.append("'dimension' (category column for slices)")
        if "metric" not in config:
            missing_fields.append("'metric' (value metric for slice sizes)")

        if missing_fields:
            return ChartGenerationError(
                error_type="missing_pie_fields",
                message=(
                    f"Pie chart missing required fields: {', '.join(missing_fields)}"
                ),
                details=(
                    "Pie charts require a dimension (categories) and a metric (values)"
                ),
                suggestions=[
                    "Add 'dimension' field: {'name': 'category_column'}",
                    "Add 'metric' field: {'name': 'value_column', 'aggregate': 'SUM'}",
                    "Example: {'chart_type': 'pie', 'dimension': {'name': 'product'}, "
                    "'metric': {'name': 'revenue', 'aggregate': 'SUM'}}",
                ],
                error_code="MISSING_PIE_FIELDS",
            )

        return None

    def extract_column_refs(self, config: Any) -> list[ColumnRef]:
        if not isinstance(config, PieChartConfig):
            return []
        refs: list[ColumnRef] = [config.dimension, config.metric]
        if config.filters:
            for f in config.filters:
                refs.append(ColumnRef(name=f.column))
        return refs

    def to_form_data(
        self, config: Any, dataset_id: int | str | None = None
    ) -> dict[str, Any]:
        return map_pie_config(config)

    def generate_name(self, config: Any, dataset_name: str | None = None) -> str:
        what = _pie_chart_what(config)
        context = _summarize_filters(config.filters)
        return self._with_context(what, context)

    def resolve_viz_type(self, config: Any) -> str:
        return "pie"

    def normalize_column_refs(self, config: Any, dataset_context: Any) -> Any:
        config_dict = config.model_dump(exclude_unset=True)

        if config_dict.get("dimension"):
            dim = config_dict["dimension"]
            if not dim.get("sql_expression") and not dim.get("saved_metric"):
                dim["name"] = DatasetValidator.get_canonical_column_name(
                    dim["name"], dataset_context
                )
        if config_dict.get("metric"):
            if config_dict["metric"].get("sql_expression"):
                pass
            elif config_dict["metric"].get("saved_metric"):
                config_dict["metric"]["name"] = (
                    DatasetValidator.get_canonical_metric_name(
                        config_dict["metric"]["name"], dataset_context
                    )
                )
            else:
                config_dict["metric"]["name"] = (
                    DatasetValidator.get_canonical_column_name(
                        config_dict["metric"]["name"], dataset_context
                    )
                )
        DatasetValidator.normalize_filters(config_dict, dataset_context)
        return PieChartConfig.model_validate(config_dict)

    def schema_error_hint(self) -> ChartGenerationError | None:
        return ChartGenerationError(
            error_type="pie_validation_error",
            message="Pie chart configuration validation failed",
            details=(
                "The pie chart configuration is missing required "
                "fields or has invalid structure"
            ),
            suggestions=[
                "Ensure 'dimension' field has 'name' for the slice label",
                "Ensure 'metric' field has 'name' and 'aggregate'",
                "Example: {'chart_type': 'pie', 'dimension': {'name': 'category'}, "
                "'metric': {'name': 'revenue', 'aggregate': 'SUM'}}",
            ],
            error_code="PIE_VALIDATION_ERROR",
        )
