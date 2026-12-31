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

"""Pivot table chart type plugin."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, ClassVar

from superset.mcp_service.chart.chart_utils import (
    _pivot_table_what,
    _summarize_filters,
    map_pivot_table_config,
)
from superset.mcp_service.chart.guidance import ChartGuidance
from superset.mcp_service.chart.plugin import BaseChartPlugin
from superset.mcp_service.chart.schemas import ColumnRef, PivotTableChartConfig
from superset.mcp_service.chart.validation.dataset_validator import DatasetValidator
from superset.mcp_service.common.error_schemas import ChartGenerationError


class PivotTableChartPlugin(BaseChartPlugin):
    """Plugin for pivot_table chart type."""

    chart_type = "pivot_table"
    display_name = "Pivot Table"
    guidance: ClassVar[ChartGuidance | None] = ChartGuidance(
        goals=(
            "lookup",
            "comparison",
        ),
        question=(
            "What are the exact values for each combination of two or more dimensions?"
        ),
        data=(
            "`rows`, optional `columns` and one or more `metrics`. Keep the "
            "`columns` dimension to about 12 values so that the table fits on "
            "screen."
        ),
        method=(
            "Totals use `aggregate_function`. With 'Metric', if every metric is a "
            "plain SUM or COUNT of a column, totals come from the returned cells, "
            "without those beyond `row_limit`. Otherwise (saved metrics, minimums, "
            "maximums, averages, ratios, distinct counts) the database computes each "
            "level for all metrics. 'Sum' or 'Average' combine the displayed cells: a "
            "sum of averages is meaningless, and an average of averages ignores "
            "group sizes. The 'Sum as Fraction of' options give row, column or "
            "total shares."
        ),
        avoid=(
            "Finding a pattern in many cells; a high-cardinality `columns` "
            "dimension; a single dimension."
        ),
        alternatives={
            "heatmap_v2": ("the pattern across cells matters more than the values"),
            "table": ("there is one dimension, or individual records are needed"),
            "interactive_pivot": (
                "readers regroup the data themselves and the type is available"
            ),
        },
    )
    native_viz_types: ClassVar[Mapping[str, str]] = {
        "pivot_table_v2": "Pivot Table",
    }
    query_role_keys = BaseChartPlugin.query_role_keys | {
        "groupbyColumns",
        "groupbyRows",
    }

    def pre_validate(
        self,
        config: dict[str, Any],
    ) -> ChartGenerationError | None:
        missing_fields = []

        if not (config.get("rows") or config.get("groupby") or config.get("dimension")):
            missing_fields.append("'rows' (row grouping columns)")
        if not config.get("metrics"):
            missing_fields.append("'metrics' (aggregation metrics)")

        if missing_fields:
            return ChartGenerationError(
                error_type="missing_pivot_fields",
                message=(
                    f"Pivot table missing required fields: {', '.join(missing_fields)}"
                ),
                details="Pivot tables require row groupings and metrics",
                suggestions=[
                    "Add 'rows' field: [{'name': 'category'}]",
                    "Add 'metrics' field: [{'name': 'sales', 'aggregate': 'SUM'}]",
                    "Optional 'columns' for cross-tabulation: [{'name': 'region'}]",
                ],
                error_code="MISSING_PIVOT_FIELDS",
            )

        rows_val = (
            config.get("rows") or config.get("groupby") or config.get("dimension") or []
        )
        if not isinstance(rows_val, list):
            return ChartGenerationError(
                error_type="invalid_rows_format",
                message="Rows must be a list of columns",
                details="The 'rows' field must be an array of column specifications",
                suggestions=[
                    "Wrap row columns in array: 'rows': [{'name': 'category'}]",
                ],
                error_code="INVALID_ROWS_FORMAT",
            )

        if not isinstance(config.get("metrics", []), list):
            return ChartGenerationError(
                error_type="invalid_metrics_format",
                message="Metrics must be a list",
                details="The 'metrics' field must be an array of metric specifications",
                suggestions=[
                    "Wrap metrics in array: 'metrics': [{'name': 'sales', "
                    "'aggregate': 'SUM'}]",
                ],
                error_code="INVALID_METRICS_FORMAT",
            )

        return None

    def extract_column_refs(self, config: Any) -> list[ColumnRef]:
        if not isinstance(config, PivotTableChartConfig):
            return []
        refs: list[ColumnRef] = list(config.rows)
        refs.extend(config.metrics)
        if config.columns:
            refs.extend(config.columns)
        if config.filters:
            for f in config.filters:
                refs.append(ColumnRef(name=f.column))
        return refs

    def to_form_data(
        self, config: Any, dataset_id: int | str | None = None
    ) -> dict[str, Any]:
        return map_pivot_table_config(config)

    def generate_name(self, config: Any, dataset_name: str | None = None) -> str:
        what = _pivot_table_what(config)
        context = _summarize_filters(config.filters)
        return self._with_context(what, context)

    def resolve_viz_type(self, config: Any) -> str:
        return "pivot_table_v2"

    def normalize_column_refs(self, config: Any, dataset_context: Any) -> Any:
        config_dict = config.model_dump(exclude_unset=True)

        def _norm_col_list(key: str) -> None:
            if config_dict.get(key):
                for col in config_dict[key]:
                    if col.get("sql_expression"):
                        continue
                    if col.get("saved_metric"):
                        col["name"] = DatasetValidator.get_canonical_metric_name(
                            col["name"], dataset_context
                        )
                    else:
                        col["name"] = DatasetValidator.get_canonical_column_name(
                            col["name"], dataset_context
                        )

        _norm_col_list("rows")
        _norm_col_list("metrics")
        _norm_col_list("columns")
        DatasetValidator.normalize_filters(config_dict, dataset_context)
        return PivotTableChartConfig.model_validate(config_dict)

    def schema_error_hint(self) -> ChartGenerationError | None:
        return ChartGenerationError(
            error_type="pivot_table_validation_error",
            message="Pivot table configuration validation failed",
            details=(
                "The pivot table configuration is missing required "
                "fields or has invalid structure"
            ),
            suggestions=[
                "Ensure 'rows' field is an array of column specs",
                "Ensure 'metrics' field is an array with aggregate funcs",
                "Optional: add 'columns' for column grouping",
                "Example: {'chart_type': 'pivot_table', "
                "'rows': [{'name': 'region'}], "
                "'metrics': [{'name': 'revenue', 'aggregate': 'SUM'}]}",
            ],
            error_code="PIVOT_TABLE_VALIDATION_ERROR",
        )
