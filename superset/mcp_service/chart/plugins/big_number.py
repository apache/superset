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

"""Big number chart type plugin."""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from typing import Any, ClassVar

from superset.mcp_service.chart.chart_utils import (
    _big_number_chart_what,
    _summarize_filters,
    is_column_truly_temporal,
    map_big_number_config,
)
from superset.mcp_service.chart.guidance import ChartGuidance
from superset.mcp_service.chart.plugin import BaseChartPlugin
from superset.mcp_service.chart.schemas import BigNumberChartConfig, ColumnRef
from superset.mcp_service.chart.validation.dataset_validator import DatasetValidator
from superset.mcp_service.common.error_schemas import ChartGenerationError


class BigNumberChartPlugin(BaseChartPlugin):
    """Plugin for big_number chart type."""

    chart_type = "big_number"
    display_name = "Big Number"
    guidance: ClassVar[ChartGuidance | None] = ChartGuidance(
        goals=(
            "single_value",
            "trend",
        ),
        question=("What is the current value of one KPI, and is it rising or falling?"),
        data=(
            "One `metric`. For context add `temporal_column`, `show_trendline`, "
            "`time_grain` and `compare_lag`."
        ),
        method=(
            "Without a trendline the metric is computed once over all rows. With a "
            "trendline the headline comes from the time buckets through "
            "`aggregation`, whose default is the last bucket, often an incomplete "
            "period. Summing or averaging buckets is wrong for ratios, averages "
            "and distinct counts: use 'raw', which computes the metric over the "
            "full period. `compare_lag` always compares the last bucket with the "
            "one that many buckets earlier, as (last - earlier) / |earlier|. It is "
            "unstable near zero and shows 0% when the earlier value is zero."
        ),
        avoid=(
            "Comparing categories; a value that means nothing without its "
            "breakdown or target."
        ),
        alternatives={
            "bullet": ("the value has a target"),
            "xy": ("the shape of the history matters"),
            "table": ("several KPIs with different units are listed"),
        },
    )
    native_viz_types: ClassVar[Mapping[str, str]] = {
        "big_number": "Big Number with Trendline",
        "big_number_total": "Big Number",
    }
    TRENDLINE_VIZ_TYPE = "big_number"
    # Period-over-period KPIs share the singular-metric query contract.
    additional_viz_types = frozenset({"pop_kpi"})

    def pre_validate(
        self,
        config: dict[str, Any],
    ) -> ChartGenerationError | None:
        if "metric" not in config:
            return ChartGenerationError(
                error_type="missing_metric",
                message="Big Number chart missing required field: metric",
                details=(
                    "Big Number charts require a 'metric' field "
                    "specifying the value to display"
                ),
                suggestions=[
                    "Add 'metric' with name and aggregate: "
                    "{'name': 'revenue', 'aggregate': 'SUM'}",
                    "The aggregate function is required (SUM, COUNT, AVG, MIN, MAX)",
                    "Example: {'chart_type': 'big_number', "
                    "'metric': {'name': 'sales', 'aggregate': 'SUM'}}",
                ],
                error_code="MISSING_BIG_NUMBER_METRIC",
            )

        metric = config.get("metric", {})
        if not isinstance(metric, dict):
            return ChartGenerationError(
                error_type="invalid_metric_type",
                message="Big Number metric must be a dict with 'name' and 'aggregate'",
                details=(
                    f"The 'metric' field must be an object, got {type(metric).__name__}"
                ),
                suggestions=[
                    "Use a dict: {'name': 'col', 'aggregate': 'SUM'}",
                    "Valid aggregates: SUM, COUNT, AVG, MIN, MAX",
                ],
                error_code="INVALID_BIG_NUMBER_METRIC_TYPE",
            )
        if metric.get("sql_expression"):
            label = metric.get("label")
            if not isinstance(label, str) or not label.strip():
                return ChartGenerationError(
                    error_type="missing_sql_metric_label",
                    message="SQL expression metrics require a non-empty 'label'",
                    details=(
                        "When using a custom SQL expression as the Big Number metric, "
                        "a human-readable 'label' string is required so Superset can "
                        "display the metric name."
                    ),
                    suggestions=[
                        "Add 'label': e.g. {'sql_expression': 'SUM(a)/SUM(b)', "
                        "'label': 'Conversion Rate'}",
                        "The label must be a non-empty string",
                    ],
                    error_code="MISSING_SQL_METRIC_LABEL",
                )
        elif not metric.get("aggregate") and not metric.get("saved_metric"):
            return ChartGenerationError(
                error_type="missing_metric_aggregate",
                message=(
                    "Big Number metric must include an aggregate function "
                    "or reference a saved metric"
                ),
                details=(
                    "The metric must have an 'aggregate' field or 'saved_metric': true"
                ),
                suggestions=[
                    "Add 'aggregate': {'name': 'col', 'aggregate': 'SUM'}",
                    "Or use a saved metric: {'name': 'metric', 'saved_metric': true}",
                    "Valid aggregates: SUM, COUNT, AVG, MIN, MAX",
                ],
                error_code="MISSING_BIG_NUMBER_AGGREGATE",
            )

        show_trendline = config.get("show_trendline", False)
        temporal_column = config.get("temporal_column")
        if show_trendline and not temporal_column:
            return ChartGenerationError(
                error_type="missing_temporal_column",
                message="Trendline requires a temporal column",
                details=(
                    "When 'show_trendline' is True, "
                    "a 'temporal_column' must be specified"
                ),
                suggestions=[
                    "Add 'temporal_column': 'date_column_name'",
                    "Or set 'show_trendline': false for number only",
                    "Use get_dataset_info to find temporal columns",
                ],
                error_code="MISSING_TEMPORAL_COLUMN",
            )

        return None

    def extract_column_refs(self, config: Any) -> list[ColumnRef]:
        if not isinstance(config, BigNumberChartConfig):
            return []
        refs: list[ColumnRef] = [config.metric]
        # temporal_column is a str field, not a ColumnRef — validate it exists
        if config.temporal_column:
            refs.append(ColumnRef(name=config.temporal_column))
        if config.filters:
            for f in config.filters:
                refs.append(ColumnRef(name=f.column))
        return refs

    def to_form_data(
        self, config: Any, dataset_id: int | str | None = None
    ) -> dict[str, Any]:
        return map_big_number_config(config, dataset_id=dataset_id)

    def apply_temporal_columns(
        self,
        config: Any,
        form_data: dict[str, Any],
        temporal_columns: set[str],
    ) -> None:
        """Reject an unpublished time-column type before saving its time filter."""
        if config.temporal_column and not is_column_truly_temporal(
            config.temporal_column, None, temporal_columns=temporal_columns
        ):
            raise ValueError(
                f"Big Number temporal column '{config.temporal_column}' "
                "is not temporal in the semantic view"
            )

    def post_map_validate(
        self,
        config: Any,
        form_data: dict[str, Any],
        dataset_id: int | str | None = None,
    ) -> ChartGenerationError | None:
        """Verify the trendline temporal column is a real temporal SQL type.

        This check was previously baked into map_config_to_form_data() in
        chart_utils.py as a special case. Moving it here keeps the dispatcher
        clean and makes the constraint explicit and discoverable.
        """
        if not isinstance(config, BigNumberChartConfig):
            return None
        if not (config.show_trendline and config.temporal_column):
            return None

        if not is_column_truly_temporal(config.temporal_column, dataset_id):
            return ChartGenerationError(
                error_type="non_temporal_trendline_column",
                message=(
                    f"Big Number trendline requires a temporal SQL column; "
                    f"'{config.temporal_column}' is not temporal."
                ),
                details=(
                    f"Column '{config.temporal_column}' does not have a temporal "
                    f"SQL type (DATE, DATETIME, TIMESTAMP). The trendline requires "
                    f"a true temporal column for DATE_TRUNC to work."
                ),
                suggestions=[
                    "Use get_dataset_info to find columns with temporal SQL types",
                    "Set 'show_trendline': false to use any column as the metric",
                    "If the column contains dates stored as integers, "
                    "consider casting it in a virtual dataset",
                ],
                error_code="NON_TEMPORAL_TRENDLINE_COLUMN",
            )

        return None

    def generate_name(self, config: Any, dataset_name: str | None = None) -> str:
        what = _big_number_chart_what(config)
        context = _summarize_filters(getattr(config, "filters", None))
        return self._with_context(what, context)

    def resolve_viz_type(self, config: Any) -> str:
        if getattr(config, "trendline_time_column", None):
            return self.TRENDLINE_VIZ_TYPE
        return "big_number_total"

    def resolve_update_config(
        self,
        config: Any,
        existing_form_data: dict[str, Any],
        *,
        dataset_rebind: bool,
    ) -> Any:
        """Keep a saved trendline when the update does not name the setting."""
        if (
            not isinstance(config, BigNumberChartConfig)
            or "show_trendline" in config.model_fields_set
            or existing_form_data.get("viz_type") != self.TRENDLINE_VIZ_TYPE
        ):
            return config
        if "temporal_column" in config.model_fields_set:
            return config.model_copy(update={"show_trendline": True})
        # The saved trendline column belongs to the previous dataset on a rebind.
        if dataset_rebind:
            return config
        # The query builder imports this helper after plugin loading.
        from superset.mcp_service.chart.chart_helpers import (
            resolve_big_number_columns,
        )

        # Explore saves the column as x_axis; the mapper as granularity_sqla.
        saved_columns = resolve_big_number_columns(existing_form_data)
        saved_column = saved_columns[0] if saved_columns else None
        if saved_column is None:
            return config
        # An adhoc SQL x_axis has no column name 'temporal_column' can carry,
        # so the saved expression rides along as inherited context.
        if not isinstance(saved_column, str):
            resolved = config.model_copy()
            resolved._inherited_time_column = deepcopy(saved_column)
            return resolved
        resolved = config.model_copy(
            update={"show_trendline": True, "temporal_column": saved_column}
        )
        # The caller did not name the column, so the merge must keep treating
        # it as omitted; a named temporal column replaces saved time filters.
        resolved.__pydantic_fields_set__.discard("temporal_column")
        return resolved

    def normalize_column_refs(self, config: Any, dataset_context: Any) -> Any:
        config_dict = config.model_dump(exclude_unset=True)
        # resolve_update_config inherits the saved trendline column without
        # marking it as set, so carry it through the rebuild the same way.
        inherited_temporal_column = (
            config.temporal_column
            if "temporal_column" not in config.model_fields_set
            else None
        )
        if inherited_temporal_column:
            config_dict["temporal_column"] = inherited_temporal_column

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
        if config_dict.get("temporal_column"):
            config_dict["temporal_column"] = DatasetValidator.get_canonical_column_name(
                config_dict["temporal_column"], dataset_context
            )
        DatasetValidator.normalize_filters(config_dict, dataset_context)
        normalized = BigNumberChartConfig.model_validate(config_dict)
        if inherited_temporal_column:
            normalized.__pydantic_fields_set__.discard("temporal_column")
        normalized._inherited_time_column = deepcopy(config._inherited_time_column)
        return normalized

    def schema_error_hint(self) -> ChartGenerationError | None:
        return ChartGenerationError(
            error_type="big_number_validation_error",
            message="Big Number chart configuration validation failed",
            details=(
                "The Big Number chart configuration is missing required "
                "fields or has invalid structure"
            ),
            suggestions=[
                "Ensure 'metric' field has 'name' and 'aggregate'",
                "Example: 'metric': {'name': 'revenue', 'aggregate': 'SUM'}",
                "For trendline: add show_trendline=true and temporal_column='col'",
                "Without trendline: just provide the metric",
            ],
            error_code="BIG_NUMBER_VALIDATION_ERROR",
        )

    def resolve_query_fields(
        self, form_data: Mapping[str, Any], viz_type: str
    ) -> tuple[list[Any], list[Any]] | None:
        metric = form_data.get("metric")
        if not metric:
            # Some saved/migrated form_data stores the metric under the
            # plural "metrics" key even for single-metric chart types.
            plural_metrics = form_data.get("metrics") or []
            metric = plural_metrics[0] if plural_metrics else None
        columns: list[Any] = []
        if viz_type == self.TRENDLINE_VIZ_TYPE:
            # The query builder imports this helper after plugin loading.
            from superset.mcp_service.chart.chart_helpers import (
                resolve_big_number_columns,
            )

            columns = resolve_big_number_columns(dict(form_data))
        return ([metric] if metric else []), columns

    def build_query_dicts(
        self,
        form_data: dict[str, Any],
        *,
        viz_type: str,
        engine: str,
        row_limit: int | None,
        order_desc: bool | None,
    ) -> list[dict[str, Any]] | None:
        """Use the shared native builder for temporal and result operators."""
        return None
