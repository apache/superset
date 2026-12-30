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

"""Gauge chart type plugin."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, ClassVar

from superset.common.form_data_query_context import GAUGE_METRIC_ALIASES
from superset.mcp_service.chart.chart_utils import (
    _gauge_chart_what,
    _summarize_filters,
    map_gauge_config,
)
from superset.mcp_service.chart.plugin import BaseChartPlugin, capped_compile_row_limit
from superset.mcp_service.chart.query_result import (
    metric_query_identity,
    metric_result_label,
)
from superset.mcp_service.chart.schemas import (
    ChartError,
    ColumnRef,
    GaugeChartConfig,
    VegaLitePreview,
)
from superset.mcp_service.chart.validation.dataset_validator import (
    DatasetValidator,
    is_numeric_column,
)
from superset.mcp_service.common.error_schemas import ChartGenerationError


class GaugeChartPlugin(BaseChartPlugin):
    """Plugin for gauge chart type."""

    chart_type = "gauge"
    allows_empty_result = True
    display_name = "Gauge Chart"
    native_viz_types: ClassVar[Mapping[str, str]] = {
        "gauge_chart": "Gauge Chart",
    }
    requires_compile_check = True
    strict_dataset_rebind = True
    requires_config_for_dataset_rebind = True
    invalid_result_error_code = "INVALID_GAUGE_RESULT"
    invalid_result_message = "Gauge metric query returned invalid values"

    def nested_metric_paths(
        self, form_data: Mapping[str, Any]
    ) -> list[tuple[str, ...]]:
        """Include native bounds in metric swaps and their collision checks."""
        return [(key,) for key in GAUGE_METRIC_ALIASES if form_data.get(key)]

    def validate_merged_form_data(
        self,
        form_data: Mapping[str, Any],
        dataset_id: int | str | None,
        dataset_context: Callable[[], Any] | None = None,
        update_config: Any = None,
    ) -> None:
        """Don't let a retained bound shadow a new dial metric during deduplication."""
        metric: Any = form_data.get("metric")
        label: str | None = metric_result_label(metric)
        identity: tuple[str, ...] | None = metric_query_identity(metric)
        for key in GAUGE_METRIC_ALIASES:
            bound: Any = form_data.get(key)
            if (
                label
                and label == metric_result_label(bound)
                and (identity is None or identity != metric_query_identity(bound))
            ):
                raise ValueError(
                    f"Gauge metric label conflicts with {key}. "
                    "Use a distinct label or edit the bound in Explore."
                )

    def pre_validate(
        self,
        config: dict[str, Any],
    ) -> ChartGenerationError | None:
        if "metric" not in config:
            return ChartGenerationError(
                error_type="missing_gauge_fields",
                message="Gauge chart missing required field: 'metric'",
                details=(
                    "Gauge charts display one metric on a dial. Add a 'metric'; "
                    "an optional 'groupby' renders one dial per category."
                ),
                suggestions=[
                    "Add 'metric' field: {'name': 'progress', 'aggregate': 'AVG'}",
                    "Example: {'chart_type': 'gauge', "
                    "'metric': {'name': 'progress', 'aggregate': 'AVG'}}",
                ],
                error_code="MISSING_GAUGE_FIELDS",
            )
        return None

    def extract_column_refs(self, config: Any) -> list[ColumnRef]:
        if not isinstance(config, GaugeChartConfig):
            return []
        refs: list[ColumnRef] = [config.metric]
        if config.groupby:
            refs.extend(config.groupby)
        if config.granularity_sqla:
            refs.append(ColumnRef(name=config.granularity_sqla))
        if config.filters:
            for f in config.filters:
                refs.append(ColumnRef(name=f.column))
        return refs

    def to_form_data(
        self, config: Any, dataset_id: int | str | None = None
    ) -> dict[str, Any]:
        return map_gauge_config(config)

    def generate_name(self, config: Any, dataset_name: str | None = None) -> str:
        what = _gauge_chart_what(config)
        context = _summarize_filters(config.filters)
        return self._with_context(what, context)

    def resolve_viz_type(self, config: Any) -> str:
        return "gauge_chart"

    def post_map_validate(
        self,
        config: Any,
        form_data: dict[str, Any],
        dataset_id: int | str | None = None,
    ) -> ChartGenerationError | None:
        """Reject definitively non-numeric SIMPLE Gauge metrics.

        Saved and SQL metrics remain supported because their output type is not
        reliably inferable from metadata; compile/data result validation checks
        their concrete values instead.
        """
        if not isinstance(config, GaugeChartConfig):
            return None
        metric = config.metric
        if (
            dataset_id is None
            or metric.saved_metric
            or metric.sql_expression
            or metric.aggregate in {"COUNT", "COUNT_DISTINCT"}
            or metric.name is None
        ):
            return None
        dataset_context = DatasetValidator._get_dataset_context(dataset_id)
        if dataset_context is None:
            return None
        column = next(
            (
                candidate
                for candidate in dataset_context.available_columns
                if candidate["name"] == metric.name
            ),
            None,
        )
        if column is None or is_numeric_column(column):
            return None
        type_name = str(column.get("type") or "UNKNOWN")
        if type_name.strip().upper() in {"", "UNKNOWN"}:
            return None
        return ChartGenerationError(
            error_type="non_numeric_gauge_metric",
            message="Gauge metric must produce numeric values",
            details=(
                f"{metric.aggregate}({metric.name}) uses a non-numeric "
                f"column of type {type_name}."
            ),
            suggestions=[
                "Choose a numeric dataset column",
                "Use COUNT or COUNT_DISTINCT for a categorical column",
                "Use a saved or SQL metric that returns a numeric value",
            ],
            error_code="NON_NUMERIC_GAUGE_METRIC",
        )

    def normalize_column_refs(self, config: Any, dataset_context: Any) -> Any:
        config_dict = config.model_dump(exclude_unset=True)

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
        for col in config_dict.get("groupby") or []:
            if not col.get("sql_expression") and not col.get("saved_metric"):
                col["name"] = DatasetValidator.get_canonical_column_name(
                    col["name"], dataset_context
                )
        if config_dict.get("granularity_sqla"):
            config_dict["granularity_sqla"] = (
                DatasetValidator.get_canonical_column_name(
                    config_dict["granularity_sqla"], dataset_context
                )
            )
        DatasetValidator.normalize_filters(config_dict, dataset_context)
        return GaugeChartConfig.model_validate(config_dict)

    def schema_error_hint(self) -> ChartGenerationError | None:
        return ChartGenerationError(
            error_type="gauge_validation_error",
            message="Gauge chart configuration validation failed",
            details=(
                "The gauge chart configuration is missing required "
                "fields or has invalid structure"
            ),
            suggestions=[
                "Ensure 'metric' field has 'name' and 'aggregate'",
                "Example: {'chart_type': 'gauge', "
                "'metric': {'name': 'progress', 'aggregate': 'AVG'}}",
            ],
            error_code="GAUGE_VALIDATION_ERROR",
        )

    def normalize_query_result(self, result: Any, form_data: Mapping[str, Any]) -> Any:
        from superset.mcp_service.chart.query_result import (
            normalize_gauge_query_result,
        )

        return normalize_gauge_query_result(result, form_data)

    def compile_row_limit(self, form_data: Mapping[str, Any]) -> int:
        return capped_compile_row_limit(form_data)

    def preview_row_limit(self, form_data: Mapping[str, Any], fallback: int) -> int:
        value = form_data.get("row_limit", 10)
        return value if isinstance(value, int) and 1 <= value <= 10 else 10

    def ascii_preview(
        self, data: list[Any], form_data: dict[str, Any], width: int, height: int = 20
    ) -> str | ChartError | None:
        from superset.mcp_service.chart.preview_utils import (
            generate_gauge_ascii_preview,
        )

        return generate_gauge_ascii_preview(data, form_data, width)

    def vega_lite_preview(
        self, data: list[Any], form_data: dict[str, Any]
    ) -> VegaLitePreview | ChartError | None:
        from superset.mcp_service.chart.preview_utils import (
            generate_gauge_vega_lite_preview,
        )

        return generate_gauge_vega_lite_preview(data, form_data)

    def merge_update_form_data(
        self,
        existing_form_data: dict[str, Any],
        new_form_data: dict[str, Any],
        config: Any,
        *,
        dataset_rebind: bool,
    ) -> dict[str, Any] | None:
        from superset.mcp_service.chart.chart_utils import merge_gauge_update_form_data

        if not isinstance(config, GaugeChartConfig):
            return None
        return merge_gauge_update_form_data(
            existing_form_data, new_form_data, config, dataset_rebind
        )

    def finalize_update_form_data(
        self,
        existing_form_data: dict[str, Any],
        new_form_data: dict[str, Any],
        merged: dict[str, Any],
        config: Any,
    ) -> dict[str, Any]:
        # An omitted group_by keeps the cached breakdown; an explicit value,
        # including [], is already the mapper's replacement.
        if (
            isinstance(config, GaugeChartConfig)
            and "groupby" not in config.model_fields_set
            and existing_form_data.get("viz_type") == new_form_data.get("viz_type")
            and "groupby" in existing_form_data
        ):
            merged = {**merged, "groupby": existing_form_data["groupby"]}
        if (
            isinstance(config, GaugeChartConfig)
            and "interval_color_indices" in config.model_fields_set
            and "interval_colors" in merged
        ):
            # Explicit palette indices supersede saved literal interval colors
            # on the same-dataset overlay path, as they do on the rebind merge.
            merged = {k: v for k, v in merged.items() if k != "interval_colors"}
        if (
            isinstance(config, GaugeChartConfig)
            and "filters" not in config.model_fields_set
            and "temporal_column" in config.model_fields_set
            and existing_form_data.get("viz_type") == new_form_data.get("viz_type")
            and isinstance(existing_form_data.get("adhoc_filters"), list)
        ):
            # Cached non-generated filters survive a temporal-column change;
            # only the generated time binding is replaced.
            from superset.mcp_service.chart.chart_utils import (
                merge_gauge_update_form_data,
            )

            gauge_merged = merge_gauge_update_form_data(
                existing_form_data, new_form_data, config, False
            )
            merged = {**merged, "adhoc_filters": gauge_merged.get("adhoc_filters", [])}
            for key in set(existing_form_data) - set(gauge_merged):
                if key.startswith("_mcp_"):
                    merged.pop(key, None)
        return merged
