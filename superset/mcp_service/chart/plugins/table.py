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

"""Table chart type plugin."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, ClassVar

from superset.common.form_data_query_context import (
    _table_time_offsets,
    is_raw_query_mode,
)
from superset.mcp_service.chart.chart_helpers import _metric_label
from superset.mcp_service.chart.chart_utils import (
    _summarize_filters,
    _table_chart_what,
    map_table_config,
)
from superset.mcp_service.chart.guidance import ChartGuidance
from superset.mcp_service.chart.plugin import BaseChartPlugin
from superset.mcp_service.chart.schemas import (
    _metric_display_label,
    ColumnRef,
    TableChartConfig,
)
from superset.mcp_service.chart.sunburst import _metric_query_identity
from superset.mcp_service.chart.validation.dataset_validator import DatasetValidator
from superset.mcp_service.common.error_schemas import (
    ChartGenerationError,
    DatasetContext,
)
from superset.utils.core import as_list


def _retain_sort(existing: dict[str, Any], merged: dict[str, Any]) -> None:
    """Carry a saved sort over to an update that keeps the table's query mode.

    A relabeled sort metric is recognized by its definition: its column and
    aggregate, or its SQL. The label decides only when there is no definition to
    match on. A sort metric is dropped when the update removed it from the table,
    or gave its label to a different metric. A metric the saved table ranked by
    without displaying it was never part of the replaced columns, so it is kept.
    """
    if is_raw_query_mode(existing) != is_raw_query_mode(merged):
        return
    if is_raw_query_mode(merged):
        if existing.get("order_by_cols"):
            merged["order_by_cols"] = existing["order_by_cols"]
        return
    saved = next(iter(as_list(existing.get("timeseries_limit_metric") or [])), None)
    if saved is None:
        return
    label = _metric_label(saved)
    identity = _metric_query_identity(saved)
    displayed = {_metric_label(metric): metric for metric in merged["metrics"]}
    relabeled = [
        metric
        for metric in merged["metrics"]
        if identity and _metric_query_identity(metric) == identity
    ]
    if relabeled:
        same_label = displayed.get(label)
        saved = same_label if same_label in relabeled else relabeled[0]
    elif label in displayed and identity is None:
        saved = displayed[label]
    elif label in displayed or any(
        _metric_label(metric) == label
        or (identity and _metric_query_identity(metric) == identity)
        for metric in as_list(existing.get("metrics") or [])
    ):
        return
    merged["timeseries_limit_metric"] = saved
    if "order_desc" in existing:
        merged["order_desc"] = existing["order_desc"]


def _normalize_aggregate_sort(
    config: TableChartConfig, config_dict: dict[str, Any]
) -> None:
    """Keep an aggregate sort attached to its metric after canonicalization.

    Renaming a metric to its canonical name can detach a sort that names it, so
    match against the original columns and point at the canonical one.
    ``config_dict["columns"]`` must already hold canonical names.
    """
    if not (aggregate_sort := config.resolve_aggregate_sort()):
        return
    sort_by = config_dict["sort_by"]
    for index, col in enumerate(config.columns):
        if col is aggregate_sort[0]:
            label = _metric_display_label(
                ColumnRef.model_validate(config_dict["columns"][index])
            )
            if isinstance(sort_by[0], str):
                sort_by[0] = label
            else:
                sort_by[0]["column"] = label


def _normalize_sort_by(
    config: TableChartConfig,
    config_dict: dict[str, Any],
    dataset_context: DatasetContext,
) -> None:
    """Resolve saved metric sorts and raw-table physical column sorts separately."""
    get_canonical_metric = DatasetValidator.get_canonical_metric_name
    for sort in config_dict.get("sort_by") or []:
        if isinstance(sort, dict) and sort.get("saved_metric"):
            sort["column"] = get_canonical_metric(sort["column"], dataset_context)

    # Only raw tables use order_by_cols as physical column references.
    sort_by = config_dict.get("sort_by")
    if sort_by and (
        config.query_mode == "raw" or not any(col.is_metric for col in config.columns)
    ):
        get_physical = DatasetValidator.get_canonical_physical_column_name
        for index, key in enumerate(sort_by):
            if isinstance(key, str):
                sort_by[index] = get_physical(key, dataset_context) or key
            elif not key.get("saved_metric"):
                name = key["column"]
                key["column"] = get_physical(name, dataset_context) or name


class TableChartPlugin(BaseChartPlugin):
    """Plugin for table chart type."""

    query_role_keys = BaseChartPlugin.query_role_keys | {"percent_metrics"}
    chart_type = "table"
    display_name = "Table"
    guidance: ClassVar[ChartGuidance | None] = ChartGuidance(
        goals=("lookup",),
        question=("What are the exact values, or which individual records match?"),
        data=(
            "Any mix of `columns`. Use `query_mode` 'raw' for records and "
            "'aggregate' for grouped metrics. Suits several metrics with different "
            "units, or text that has to be read."
        ),
        method=(
            "Nothing is encoded visually, so values are exact but patterns are "
            "hard to see. In raw mode set `sort_by` together with `row_limit`, "
            "because a limited result without an order is an arbitrary subset. "
            "With metrics the table ranks by the one metric in `sort_by`, or by "
            "the first metric descending by default. On updates, omitting "
            "`sort_by` keeps a compatible saved sort. Pass an empty list to "
            "clear it."
        ),
        avoid=(
            "The answer is a trend, a shape or a relative size; large results that "
            "nobody will read row by row."
        ),
        alternatives={
            "pivot_table": ("values are cross-tabulated by two or more dimensions"),
            "xy": ("the pattern matters more than the exact values"),
            "big_number": ("there is only one value"),
        },
    )
    native_viz_types: ClassVar[Mapping[str, str]] = {
        "table": "Table",
        "ag-grid-table": "Interactive Table",
    }
    supports_column_append = True

    def prepare_query_form_data(self, form_data: dict[str, Any]) -> None:
        """Resolve inherited offsets before the filter merge removes their source."""
        if (form_data.get("extra_form_data") or {}).get("time_compare"):
            form_data["time_compare"] = _table_time_offsets(form_data)

    def pre_validate(
        self,
        config: dict[str, Any],
    ) -> ChartGenerationError | None:
        columns = (
            config.get("columns") or config.get("all_columns") or config.get("groupby")
        )
        if not columns:
            return ChartGenerationError(
                error_type="missing_columns",
                message="Table chart missing required field: columns",
                details=(
                    "Table charts require a 'columns' array to specify which "
                    "columns to display"
                ),
                suggestions=[
                    "Add 'columns' field with array of column specifications",
                    "Example: 'columns': [{'name': 'product'}, {'name': 'sales', "
                    "'aggregate': 'SUM'}]",
                    "Each column can have optional 'aggregate' for metrics",
                ],
                error_code="MISSING_COLUMNS",
            )

        if not isinstance(columns, list):
            return ChartGenerationError(
                error_type="invalid_columns_format",
                message="Columns must be a list",
                details="The 'columns' field must be an array of column specifications",
                suggestions=[
                    "Ensure columns is an array: 'columns': [...]",
                    "Each column should be an object with 'name' field",
                ],
                error_code="INVALID_COLUMNS_FORMAT",
            )

        return None

    def extract_column_refs(self, config: Any) -> list[ColumnRef]:
        if not isinstance(config, TableChartConfig):
            return []
        refs: list[ColumnRef] = list(config.columns)
        if config.filters:
            for f in config.filters:
                refs.append(ColumnRef(name=f.column))
        aggregate_sort = config.resolve_aggregate_sort()
        if aggregate_sort and aggregate_sort[0] not in config.columns:
            refs.append(aggregate_sort[0])
        return refs

    def to_form_data(
        self, config: Any, dataset_id: int | str | None = None
    ) -> dict[str, Any]:
        return map_table_config(config)

    def finalize_update_form_data(
        self,
        existing_form_data: dict[str, Any],
        new_form_data: dict[str, Any],
        merged: dict[str, Any],
        config: Any,
    ) -> dict[str, Any]:
        """Keep an omitted sort, and percent metrics for same-viz aggregates."""
        # Both table variants share the sort controls, so a switch keeps them.
        if (
            existing_form_data.get("viz_type") in self.native_viz_types
            and "sort_by" not in config.model_fields_set
        ):
            _retain_sort(existing_form_data, merged)
        if (
            existing_form_data.get("viz_type") == new_form_data.get("viz_type")
            and merged.get("query_mode") == "aggregate"
            and "percent_metrics" not in new_form_data
            and "percent_metrics" in existing_form_data
        ):
            merged["percent_metrics"] = existing_form_data["percent_metrics"]
        return merged

    def generate_name(self, config: Any, dataset_name: str | None = None) -> str:
        what = _table_chart_what(config, dataset_name)
        context = _summarize_filters(config.filters)
        return self._with_context(what, context)

    def resolve_viz_type(self, config: Any) -> str:
        return getattr(config, "viz_type", "table")

    def resolve_update_config(
        self,
        config: Any,
        existing_form_data: dict[str, Any],
        *,
        dataset_rebind: bool,
    ) -> Any:
        """Keep the saved table variant when the update does not name one."""
        if (
            not isinstance(config, TableChartConfig)
            or "viz_type" in config.model_fields_set
        ):
            return config
        saved_viz_type = existing_form_data.get("viz_type")
        if saved_viz_type not in self.native_viz_types:
            return config
        # model_copy marks the viz_type as set, which carries it through the
        # exclude_unset rebuild in normalize_column_refs.
        return config.model_copy(update={"viz_type": saved_viz_type})

    def normalize_column_refs(self, config: Any, dataset_context: Any) -> Any:
        # Preserve which nested column formatting fields were explicitly supplied.
        # Round-tripping them through model_dump/model_validate would materialize
        # omitted optional fields as None, turning a partial update into a clear.
        config_dict = config.model_dump(exclude={"column_config"}, exclude_unset=True)
        get_canonical = DatasetValidator.get_canonical_column_name
        get_canonical_metric = DatasetValidator.get_canonical_metric_name
        raw_column_names: dict[str, str] = {}

        for col in config_dict.get("columns") or []:
            if col.get("saved_metric"):
                col["name"] = get_canonical_metric(col["name"], dataset_context)
            elif not col.get("sql_expression"):
                original_name = col["name"]
                col["name"] = get_canonical(original_name, dataset_context)
                if not col.get("aggregate") and not col.get("label"):
                    raw_column_names[original_name] = col["name"]

        _normalize_sort_by(config, config_dict, dataset_context)
        _normalize_aggregate_sort(config, config_dict)

        DatasetValidator.normalize_filters(config_dict, dataset_context)
        normalized = TableChartConfig.model_validate(config_dict)
        if config.column_config is not None:
            normalized.column_config = {
                raw_column_names.get(label, label): column_config
                for label, column_config in config.column_config.items()
            }
            normalized.__pydantic_fields_set__.add("column_config")
        return normalized

    def schema_error_hint(self) -> ChartGenerationError | None:
        return ChartGenerationError(
            error_type="table_validation_error",
            message="Table chart configuration validation failed",
            details=(
                "The table chart configuration is missing required "
                "fields or has invalid structure"
            ),
            suggestions=[
                "Ensure 'columns' field is an array of column specifications",
                "Each column needs {'name': 'column_name'}",
                "Optional: add 'aggregate' for metrics",
                "Example: 'columns': [{'name': 'product'}, "
                "{'name': 'sales', 'aggregate': 'SUM'}]",
            ],
            error_code="TABLE_VALIDATION_ERROR",
        )
