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

"""Histogram chart type plugin."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast, ClassVar

from superset.mcp_service.chart.chart_utils import (
    _summarize_filters,
    map_histogram_config,
)
from superset.mcp_service.chart.guidance import ChartGuidance
from superset.mcp_service.chart.plugin import BaseChartPlugin
from superset.mcp_service.chart.schemas import (
    ChartError,
    ColumnRef,
    DEFAULT_HISTOGRAM_BINS,
    HistogramChartConfig,
    VegaLitePreview,
)
from superset.mcp_service.chart.validation.dataset_validator import (
    DatasetValidator,
    is_numeric_column,
)
from superset.mcp_service.common.error_schemas import ChartGenerationError


class HistogramChartPlugin(BaseChartPlugin):
    """Plugin for histogram chart type."""

    query_role_keys = BaseChartPlugin.query_role_keys | {"column"}
    chart_type = "histogram"
    allows_empty_result = True
    display_name = "Histogram"
    guidance: ClassVar[ChartGuidance | None] = ChartGuidance(
        goals=("distribution",),
        question=(
            "How are the values of one numeric column distributed: center, spread, "
            "skew, separate peaks?"
        ),
        data=(
            "One numeric `column` read from rows, not a metric. Use `groupby` for "
            "2 or 3 groups. Works best with at least about 50 rows."
        ),
        method=(
            "Values are counted in `bins` intervals of equal width between the "
            "minimum and the maximum. The default of 5 is usually too coarse: "
            "start near log2(n) + 1 (Sturges), or a bin width of 2 * IQR / n^(1/3) "
            "(Freedman-Diaconis) for skewed data. `normalize` divides by the count "
            "of all groups together. Only `row_limit` rows are read, so a large "
            "table is a sample, and not a random one."
        ),
        avoid=(
            "Categorical or already aggregated values; identifiers; extreme "
            "outliers, which push all other rows into one bin unless filtered."
        ),
        alternatives={
            "box_plot": ("many groups are compared"),
            "xy": ("values belong to categories, not to a numeric range (kind='bar')"),
        },
    )
    native_viz_types: ClassVar[Mapping[str, str]] = {
        "histogram_v2": "Histogram",
    }

    def pre_validate(
        self,
        config: dict[str, Any],
    ) -> ChartGenerationError | None:
        if "column" not in config:
            return ChartGenerationError(
                error_type="missing_histogram_fields",
                message="Histogram missing required field: 'column'",
                details=(
                    "Histograms bin the values of a single numeric column "
                    "into frequency buckets"
                ),
                suggestions=[
                    "Add 'column' field: {'name': 'numeric_column'}",
                    "Example: {'chart_type': 'histogram', "
                    "'column': {'name': 'trip_duration'}, 'bins': 10}",
                ],
                error_code="MISSING_HISTOGRAM_FIELDS",
            )
        return None

    def extract_column_refs(self, config: Any) -> list[ColumnRef]:
        if not isinstance(config, HistogramChartConfig):
            return []
        refs: list[ColumnRef] = [config.column]
        refs.extend(config.groupby or [])
        if config.filters:
            for f in config.filters:
                refs.append(ColumnRef(name=f.column))
        return refs

    def to_form_data(
        self, config: Any, dataset_id: int | str | None = None
    ) -> dict[str, Any]:
        return map_histogram_config(config)

    def generate_name(self, config: Any, dataset_name: str | None = None) -> str:
        what = f"Distribution of {config.column.label or config.column.name}"
        if config.groupby:
            what += " by " + ", ".join(g.label or g.name for g in config.groupby)
        context = _summarize_filters(config.filters)
        return self._with_context(what, context)

    def post_map_validate(
        self,
        config: Any,
        form_data: dict[str, Any],
        dataset_id: int | str | None = None,
    ) -> ChartGenerationError | None:
        """Require a numeric binned column, mirroring the Explore UI.

        The frontend control panel restricts the histogram column to
        ``GenericDataType.Numeric``; without this check an LLM picking a
        text column passes pre-validation and only fails at query time.
        """
        if not isinstance(config, HistogramChartConfig) or dataset_id is None:
            return None

        dataset_context = DatasetValidator._get_dataset_context(dataset_id)
        if dataset_context is None:
            return None

        col_info, _ambiguity = DatasetValidator._resolve_metadata_entry(
            config.column.name or "", dataset_context.available_columns
        )
        if col_info is None:
            # Column existence is validated separately; don't double-report.
            return None

        if is_numeric_column(col_info):
            return None

        numeric_columns = sorted(
            col["name"]
            for col in dataset_context.available_columns
            if is_numeric_column(col)
        )
        return ChartGenerationError(
            error_type="non_numeric_histogram_column",
            message=(
                f"Histograms bin numeric values; column "
                f"'{config.column.name}' has type "
                f"{col_info.get('type', 'UNKNOWN')}."
            ),
            details=(
                "The Explore UI restricts the histogram column to numeric "
                "columns; non-numeric columns fail or produce meaningless "
                "bins at query time."
            ),
            suggestions=(
                [f"Numeric columns in this dataset: {', '.join(numeric_columns)}"]
                if numeric_columns
                else ["Use get_dataset_info to inspect the dataset's columns"]
            )
            + ["For category frequencies, use chart_type='xy' with kind='bar'"],
            error_code="NON_NUMERIC_HISTOGRAM_COLUMN",
        )

    def resolve_viz_type(self, config: Any) -> str:
        return "histogram_v2"

    def normalize_column_refs(self, config: Any, dataset_context: Any) -> Any:
        config_dict = config.model_dump(exclude_unset=True)

        column = config_dict.get("column")
        if column and not column.get("sql_expression"):
            column["name"] = DatasetValidator.get_canonical_column_name(
                column["name"], dataset_context
            )
        for col in config_dict.get("groupby") or []:
            if not col.get("sql_expression") and not col.get("saved_metric"):
                col["name"] = DatasetValidator.get_canonical_column_name(
                    col["name"], dataset_context
                )
        DatasetValidator.normalize_filters(config_dict, dataset_context)
        return HistogramChartConfig.model_validate(config_dict)

    def schema_error_hint(self) -> ChartGenerationError | None:
        return ChartGenerationError(
            error_type="histogram_validation_error",
            message="Histogram configuration validation failed",
            details=(
                "The histogram configuration is missing required fields or "
                "has invalid structure"
            ),
            suggestions=[
                "Ensure 'column' has 'name' pointing at a numeric column",
                "'bins' must be between 1 and 1000 (default 5)",
                "Example: {'chart_type': 'histogram', "
                "'column': {'name': 'fare_amount'}, 'bins': 20, "
                "'groupby': [{'name': 'payment_type'}]}",
            ],
            error_code="HISTOGRAM_VALIDATION_ERROR",
        )

    def resolve_query_fields(
        self, form_data: Mapping[str, Any], viz_type: str
    ) -> tuple[list[Any], list[Any]] | None:
        raw_groupby = form_data.get("groupby") or []
        groupby = [raw_groupby] if isinstance(raw_groupby, str) else list(raw_groupby)
        column = form_data.get("column")
        columns = [*groupby, column] if column else groupby
        # Frontend buildQuery adds an aggregate for adhoc HAVING filters.
        # MCP also honors the top-level having expression.
        has_having = bool(form_data.get("having")) or any(
            isinstance(filter_, Mapping) and filter_.get("clause") == "HAVING"
            for filter_ in form_data.get("adhoc_filters") or []
        )
        metrics: list[Any] = (
            [
                {
                    "expressionType": "SQL",
                    "sqlExpression": "COUNT(*)",
                    "label": "COUNT(*)",
                }
            ]
            if has_having
            else []
        )
        return metrics, columns

    def build_query_dicts(
        self,
        form_data: dict[str, Any],
        *,
        viz_type: str,
        engine: str,
        row_limit: int | None,
        order_desc: bool | None,
    ) -> list[dict[str, Any]] | None:
        from superset.mcp_service.chart.chart_helpers import build_single_query_dict
        from superset.mcp_service.chart.query_result import column_result_label

        metrics, columns = cast(
            tuple[list[Any], list[Any]],
            self.resolve_query_fields(form_data, viz_type),
        )
        query = build_single_query_dict(
            form_data,
            columns,
            metrics,
            row_limit=row_limit,
            order_desc=order_desc,
        )
        if not metrics:
            # Like the frontend, leave metrics unset: an empty list would make
            # ``get_sqla_query`` GROUP BY the columns and bin distinct values.
            query.pop("metrics", None)
        if (
            form_data.get("column")
            and columns
            and (column := column_result_label(columns[-1]))
        ):
            # Mirror histogramOperator so rows are the binned chart output.
            try:
                bins = int(float(form_data.get("bins", DEFAULT_HISTOGRAM_BINS)))
            except (TypeError, ValueError, OverflowError):
                bins = DEFAULT_HISTOGRAM_BINS
            groupby = [
                label
                for value in columns[:-1]
                if (label := column_result_label(value)) is not None
            ]
            query["post_processing"] = [
                {
                    "operation": "histogram",
                    "options": {
                        "column": column,
                        "groupby": groupby,
                        "bins": bins,
                        "cumulative": bool(form_data.get("cumulative")),
                        "normalize": bool(form_data.get("normalize")),
                    },
                }
            ]
        return [query]

    def vega_lite_preview(
        self, data: list[Any], form_data: dict[str, Any]
    ) -> VegaLitePreview | ChartError | None:
        """Return the histogram-specific Vega-Lite preview."""
        from superset.mcp_service.chart.preview_utils import (
            generate_histogram_vega_lite_preview,
        )

        return generate_histogram_vega_lite_preview(data, form_data)
