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

"""ECharts Bullet chart type plugin."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from copy import deepcopy
from typing import Any, ClassVar

from superset.mcp_service.chart.chart_utils import (
    _bind_explicit_temporal_column,
    _summarize_filters,
    bullet_groupby_list,
    map_bullet_config,
)
from superset.mcp_service.chart.guidance import ChartGuidance
from superset.mcp_service.chart.plugin import BaseChartPlugin
from superset.mcp_service.chart.schemas import (
    BulletChartConfig,
    ChartError,
    ColumnRef,
    MCP_DASHBOARD_TIME_FILTER_SUBJECT,
    resolve_bullet_order_target,
    TablePreview,
    VegaLitePreview,
)
from superset.mcp_service.chart.validation.dataset_validator import (
    AmbiguousDatasetReferenceError,
    DatasetValidator,
    is_numeric_column,
    resolve_dataset_column,
)
from superset.mcp_service.common.error_schemas import (
    ChartGenerationError,
    DatasetContext,
)
from superset.mcp_service.utils.tool_errors import safe_error


def _canonical_reference(
    name: str,
    context: DatasetContext,
    role: str,
) -> str:
    """Resolve in the role's namespace and keep Bullet's ambiguity diagnostics."""
    try:
        if role == "saved metric":
            return DatasetValidator.get_canonical_metric_name(name, context)
        return (
            DatasetValidator.get_canonical_physical_column_name(name, context) or name
        )
    except AmbiguousDatasetReferenceError as ex:
        raise AmbiguousDatasetReferenceError(name, ex.matches, f"Bullet {role}") from ex


def _ambiguous_reference_error(error: ValueError) -> ChartGenerationError:
    return ChartGenerationError(
        error_type="ambiguous_bullet_reference",
        message="A Bullet field name is ambiguous in dataset metadata.",
        details=safe_error(error).message,
        suggestions=["Use get_dataset_info and copy the exact-case field name"],
        error_code="AMBIGUOUS_BULLET_REFERENCE",
    )


def _render_model_error(rows: Any, form_data: Mapping[str, Any]) -> ChartError | None:
    """Validate Bullet result rows without requiring a backend preview formatter."""
    from superset.mcp_service.chart.preview_utils import (
        BulletOutputError,
        resolve_bullet_render_model,
    )
    from superset.mcp_service.chart.response_preflight import (
        bounded_exception_message,
    )

    try:
        # Every consumer passes through here; preview renderers re-resolve with
        # the label bound, so raw-data fetches keep the shared result limits.
        resolve_bullet_render_model(
            rows, dict(form_data), validate_format=False, bound_labels=False
        )
    except BulletOutputError as ex:
        return ChartError(error=bounded_exception_message(ex), error_type=ex.error_type)
    return None


def _unsupported_table_preview() -> ChartError:
    return ChartError(
        error=(
            "Table previews cannot represent Bullet ranges, markers, "
            "labels, and legend semantics"
        ),
        error_type="UnsupportedFormat",
    )


def _normalize_order_by(config: BulletChartConfig, config_dict: dict[str, Any]) -> None:
    """Follow canonical role outputs while deferring unresolved inherited sorts."""
    # Sort targets may use ergonomic role names or labels. Canonicalize
    # physical-name targets and leave explicit display labels untouched.
    # A merged validation copy omits native dimensions; its native sorts
    # belong to query-contract validation, not physical-column resolution.
    metric = config_dict["metric"]
    for order in config_dict.get("order_by") or []:
        try:
            role, index = resolve_bullet_order_target(
                order["column"], config.order_dimensions, config.metric
            )
        except ValueError:
            if config.dimensions is None and config._inherited_groupby is None:
                # Partial update dimension sorts need the saved hierarchy;
                # metric targets can already follow the canonical output.
                continue
            raise
        if role == "dimension" and index is not None:
            if config.dimensions is not None:
                order["column"] = config_dict["dimensions"][index]["name"]
        elif not metric.get("sql_expression") and not metric.get("label"):
            order["column"] = metric["name"]


class BulletChartPlugin(BaseChartPlugin):
    """Plugin matching ``plugin-chart-echarts/src/Bullet``."""

    chart_type = "bullet"
    display_name = "Bullet Chart"
    guidance: ClassVar[ChartGuidance | None] = ChartGuidance(
        goals=(
            "target",
            "comparison",
        ),
        question=(
            "How close is a measure to its target, and which performance band is it in?"
        ),
        data=(
            "One numeric `metric` plus reference values the user or the source "
            "supplies: `ranges`, `markers` or `marker_lines`. Optional "
            "`dimensions` add one row per combination; keep to about 15 rows with "
            "a comparable scale."
        ),
        method=(
            "The measure is a bar length on a linear scale, with `ranges` shaded "
            "behind it and targets drawn as marks on the same scale. Without "
            "`ranges` a single band up to 110% of the largest measure is drawn, "
            "which is not a target. All rows share the same reference values, so "
            "compare a ratio such as attainment when targets differ by row."
        ),
        avoid=(
            "No real target or threshold is known (do not invent one); rows "
            "measured in different units."
        ),
        alternatives={
            "gauge": ("one value on a fixed scale should stand out"),
            "big_number": ("there is no target, only a value"),
            "xy": ("many categories are compared without a target"),
        },
    )
    native_viz_types: ClassVar[Mapping[str, str]] = {
        "bullet": "Bullet Chart",
    }
    # Bullet/transformProps.ts converts temporal values with Number().
    temporal_json_numbers = True
    # The frontend renders an empty result (a zero measure when ungrouped).
    allows_empty_result = True
    allows_empty_data_result = True
    # A null ``data`` array is a malformed producer result, not an empty chart.
    null_data_is_empty = False
    # Updates merge filter provenance plus Bullet's bounded native controls;
    # no other saved control is carried into the typed Bullet state.
    owns_update_merge = True
    binds_time_range_to_temporal_filter = True
    validates_native_references = True
    invalid_result_error_code = "MALFORMED_BULLET_OUTPUT"
    invalid_result_message = (
        "Bullet query output does not contain a usable sizing measure."
    )

    def pre_validate(self, config: dict[str, Any]) -> ChartGenerationError | None:
        if "metric" in config:
            return None
        return ChartGenerationError(
            error_type="missing_bullet_fields",
            message="Bullet chart missing required field: metric",
            details=(
                "A Bullet chart measures one numeric aggregate or saved/SQL metric; "
                "optional dimensions split it into one row per group."
            ),
            suggestions=[
                "Add metric: {'name': 'revenue', 'aggregate': 'SUM'}",
                "For a saved metric use {'name': 'revenue', 'saved_metric': true}",
                "Add dimensions: [{'name': 'region'}] for grouped bullet rows",
            ],
            error_code="MISSING_BULLET_FIELDS",
        )

    def extract_column_refs(self, config: Any) -> list[ColumnRef]:
        if not isinstance(config, BulletChartConfig):
            return []
        refs = [config.metric, *(config.dimensions or [])]
        refs.extend(ColumnRef(name=filter_.column) for filter_ in config.filters or [])
        # order_by is constrained to role outputs by the schema, so those names
        # are already represented by metric/dimension refs and must not be
        # reinterpreted as physical columns.
        return refs

    def to_form_data(
        self, config: Any, dataset_id: int | str | None = None
    ) -> dict[str, Any]:
        if not isinstance(config, BulletChartConfig):
            raise TypeError("BulletChartPlugin requires BulletChartConfig")
        return map_bullet_config(config)

    def post_map_validate(
        self,
        config: Any,
        form_data: dict[str, Any],
        dataset_id: int | str | None = None,
    ) -> ChartGenerationError | None:
        """Require an unambiguous numeric metric output for Number(...)."""
        if not isinstance(config, BulletChartConfig) or dataset_id is None:
            return None
        dataset_context = DatasetValidator._get_dataset_context(dataset_id)
        if dataset_context is None:
            return None

        try:
            normalized = self.normalize_column_refs(config, dataset_context)
        except AmbiguousDatasetReferenceError as ex:
            return _ambiguous_reference_error(ex)

        if error := self._validate_metric_type(normalized.metric, dataset_context):
            return error
        if normalized != config:
            # Direct mapping can receive a config that never went through the
            # validation pipeline. Bind its time filter to the resolved name too.
            form_data.update(map_bullet_config(normalized))
            if normalized.temporal_column != config.temporal_column:
                _bind_explicit_temporal_column(
                    form_data,
                    normalized,
                    dataset_id,
                    temporal_columns={
                        column["name"]
                        for column in dataset_context.available_columns
                        if column.get("is_temporal")
                    },
                )
        return None

    @staticmethod
    def _validate_metric_type(
        metric: ColumnRef, dataset_context: DatasetContext
    ) -> ChartGenerationError | None:
        if metric.saved_metric or metric.sql_expression:
            # Saved/SQL metric result types are determined by their expressions;
            # Tier-2 compile validation remains authoritative.
            return None
        if (metric.aggregate or "SUM") in {"COUNT", "COUNT_DISTINCT"}:
            return None
        try:
            column = resolve_dataset_column(metric.name or "", dataset_context)
        except ValueError as ex:
            return _ambiguous_reference_error(ex)
        if column is None or is_numeric_column(column):
            return None
        return ChartGenerationError(
            error_type="non_numeric_bullet_metric",
            message=(
                f"Bullet metric {metric.name!r} must produce a number; dataset "
                f"type is {column.get('type', 'UNKNOWN')}."
            ),
            details=(
                "Bullet/transformProps.ts converts the metric result with Number(). "
                "A non-numeric MIN/MAX or default SUM would render an invalid bar."
            ),
            suggestions=[
                "Use COUNT or COUNT_DISTINCT for a text column",
                "Choose a numeric dataset column",
                "Use a saved or SQL metric that returns a numeric value",
            ],
            error_code="NON_NUMERIC_BULLET_METRIC",
        )

    def normalize_column_refs(
        self, config: Any, dataset_context: DatasetContext
    ) -> Any:
        if not isinstance(config, BulletChartConfig):
            return config
        explicit_fields = set(config.model_fields_set)
        config_dict = config.model_dump(exclude_unset=True)
        metric = config_dict["metric"]
        if not metric.get("sql_expression"):
            metric["name"] = (
                DatasetValidator.get_canonical_metric_name(
                    metric["name"], dataset_context
                )
                if metric.get("saved_metric")
                else _canonical_reference(
                    metric["name"], dataset_context, "metric column"
                )
            )
        for dimension in config_dict.get("dimensions") or []:
            dimension["name"] = _canonical_reference(
                dimension["name"], dataset_context, "dimension"
            )
        if temporal := config_dict.get("temporal_column"):
            config_dict["temporal_column"] = _canonical_reference(
                temporal, dataset_context, "temporal column"
            )
        for filter_ in config_dict.get("filters") or []:
            filter_["column"] = _canonical_reference(
                filter_["column"], dataset_context, "filter column"
            )

        _normalize_order_by(config, config_dict)

        normalized = BulletChartConfig.model_validate(config_dict)
        normalized._inherited_groupby = deepcopy(config._inherited_groupby)
        normalized.validate_roles_and_outputs()
        normalized.model_fields_set.clear()
        normalized.model_fields_set.update(explicit_fields)
        return normalized

    def generate_name(self, config: Any, dataset_name: str | None = None) -> str:
        metric = config.metric.label or config.metric.name or "Metric"
        what = f"{metric} bullet"
        if config.dimensions:
            what += " by " + ", ".join(
                dimension.label or dimension.name or "dimension"
                for dimension in config.dimensions
            )
        return self._with_context(what, _summarize_filters(config.filters))

    def resolve_viz_type(self, config: Any) -> str:
        return "bullet"

    def schema_error_hint(self) -> ChartGenerationError | None:
        return ChartGenerationError(
            error_type="bullet_validation_error",
            message="Bullet chart configuration validation failed",
            details=(
                "Bullet requires one numeric metric and optional unique physical "
                "dimensions. Threshold/marker labels are optional; missing marker "
                "labels fall back to formatted values."
            ),
            suggestions=[
                "Use metric with aggregate, saved_metric, or sql_expression + label",
                "Use dimensions (alias: groupby) for row hierarchy",
                "Use ranges, markers, and marker_lines for comparison targets",
            ],
            error_code="BULLET_VALIDATION_ERROR",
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
        """Mirror ``Bullet/buildQuery``: one metric over the groupby hierarchy.

        The frontend keeps only explicitly saved ordering; it never applies
        the legacy top-N metric ordering of unadapted visualizations.
        """
        from superset.common.form_data_query_context import (
            build_query_objects_from_form_data,
        )

        queries = build_query_objects_from_form_data(
            form_data,
            viz_type=viz_type,
            row_limit=row_limit,
            order_desc=order_desc,
            filters_prepared=True,
        )
        query = queries[0]
        metric = form_data.get("metric")
        query["columns"] = bullet_groupby_list(form_data.get("groupby"))
        query["metrics"] = [metric] if metric else []
        if not form_data.get("orderby") and not form_data.get("order_by_cols"):
            query["orderby"] = []
        return queries

    def normalize_query_result(self, result: Any, form_data: Mapping[str, Any]) -> Any:
        """Reject results that cannot size a Bullet chart without guessing."""
        from superset.mcp_service.chart.query_result import first_query_data

        rows, failure = first_query_data(
            result, none_as_empty=False, temporal_json_numbers=True
        )
        if failure is not None:
            return failure
        assert rows is not None
        if (error := _render_model_error(rows, form_data)) is not None:
            return error
        return result

    def sanitize_data_rows(
        self, data: list[Any], form_data: Mapping[str, Any]
    ) -> tuple[list[Any], ChartError | None]:
        """Expose validated rows independently of backend preview formatter support."""
        from superset.mcp_service.chart.preview_utils import (
            _safe_enum_backing,
            BulletOutputError,
            resolve_bullet_render_model,
        )
        from superset.mcp_service.chart.response_preflight import (
            bounded_exception_message,
        )

        try:
            model = resolve_bullet_render_model(
                data, dict(form_data), validate_format=False, bound_labels=False
            )
        except BulletOutputError as ex:
            return [], ChartError(
                error=bounded_exception_message(ex), error_type=ex.error_type
            )
        if not data:
            # The strict model's zero-valued ungrouped row is a render-only
            # frontend fallback, not source query data, so an empty query
            # exposes no rows to get-data and exports.
            return [], None
        # The strict model retains exact result keys while replacing unselected
        # values with None and normalizing the dimensions. Its float measure is
        # render-only: exported rows keep the validated source metric so exact
        # BIGINT/Decimal values are not rounded to binary64.
        # An ungrouped model keeps only the rendered first row; every later
        # source row was validated by the same resolver and stays exported.
        model_rows = list(model.rows)
        if not model.dimensions:
            try:
                for source in data[len(model_rows) :]:
                    model_rows.extend(
                        resolve_bullet_render_model(
                            [source],
                            dict(form_data),
                            validate_format=False,
                            bound_labels=False,
                        ).rows
                    )
            except BulletOutputError as ex:
                return [], ChartError(
                    error=bounded_exception_message(ex), error_type=ex.error_type
                )
        rows: list[Any] = []
        for source, row in zip(data, model_rows, strict=True):
            exposed = dict(row)
            if model.metric_field in source:
                exposed[model.metric_field] = _safe_enum_backing(
                    source[model.metric_field]
                )
            rows.append(exposed)
        return rows, None

    def ascii_preview(
        self,
        data: list[Any],
        form_data: dict[str, Any],
        width: int,
        height: int = 20,
    ) -> str | ChartError | None:
        from superset.mcp_service.chart.preview_utils import (
            _generate_ascii_bullet_chart,
            BulletOutputError,
        )
        from superset.mcp_service.chart.response_preflight import (
            bounded_exception_message,
        )

        try:
            return _generate_ascii_bullet_chart(data, form_data)
        except BulletOutputError as ex:
            return ChartError(
                error=bounded_exception_message(ex), error_type=ex.error_type
            )

    def table_preview(
        self, data: list[Any], form_data: dict[str, Any]
    ) -> TablePreview | ChartError | None:
        return _unsupported_table_preview()

    def unsupported_preview(self, preview_format: str) -> ChartError | None:
        if preview_format == "table":
            return _unsupported_table_preview()
        return None

    def vega_lite_preview(
        self, data: list[Any], form_data: dict[str, Any]
    ) -> VegaLitePreview | ChartError | None:
        from superset.mcp_service.chart.preview_utils import (
            _generate_bullet_vega_lite_preview,
            BulletOutputError,
        )
        from superset.mcp_service.chart.response_preflight import (
            bounded_exception_message,
        )

        try:
            return _generate_bullet_vega_lite_preview(data, form_data)
        except BulletOutputError as ex:
            return ChartError(
                error=bounded_exception_message(ex), error_type=ex.error_type
            )

    def resolve_update_config(
        self,
        config: Any,
        existing_form_data: dict[str, Any],
        *,
        dataset_rebind: bool,
    ) -> Any:
        """Resolve sort targets against the saved hierarchy before mapping."""
        if not isinstance(config, BulletChartConfig) or config.dimensions is not None:
            return config
        if not config.order_by:
            return config
        dimensions = (
            bullet_groupby_list(existing_form_data.get("groupby"))
            if not dataset_rebind and existing_form_data.get("viz_type") == "bullet"
            else []
        )
        resolved = config.model_copy(deep=True)
        resolved._inherited_groupby = deepcopy(dimensions)
        return resolved.validate_roles_and_outputs()

    def merge_update_form_data(
        self,
        existing_form_data: dict[str, Any],
        new_form_data: dict[str, Any],
        config: Any,
        *,
        dataset_rebind: bool,
    ) -> dict[str, Any] | None:
        """Merge filter provenance and preserve omitted native Bullet controls."""
        if not isinstance(config, BulletChartConfig) or dataset_rebind:
            return None
        from superset.mcp_service.chart.chart_utils import (
            _normalize_bullet_query_aliases,
            merge_bullet_form_data,
            merge_update_form_data,
        )

        saved_form_data = existing_form_data
        if "orderby" in new_form_data:
            # An explicit ordering replaces every saved ordering alias, so a
            # stale or malformed saved alias is never parsed or inherited.
            existing_form_data = {
                key: value
                for key, value in existing_form_data.items()
                if key not in {"orderby", "order_by_cols"}
            }
        if existing_form_data.get("viz_type") == "bullet":
            existing_form_data = _normalize_bullet_query_aliases(existing_form_data)
        merged = dict(new_form_data)
        if "row_limit" not in config.model_fields_set:
            # The mapper always emits the schema default; an omitted limit
            # keeps the saved value instead.
            merged.pop("row_limit", None)
        merge_update_form_data(existing_form_data, merged, config)
        merge_bullet_form_data(existing_form_data, merged)
        if "row_limit" not in merged and "row_limit" in new_form_data:
            merged["row_limit"] = new_form_data["row_limit"]
        # Like the shared overlay, unmodeled native presentation controls
        # survive a same-viz update; query roles of other visualizations and
        # legacy predicate aliases (already folded into adhoc filters) do not.
        # The time-binding provenance marker follows the merged filters, so it
        # is never restored once the merge decided the filter sequence.
        excluded = {"where", "having", "filters"}
        if "adhoc_filters" in merged:
            excluded.add(MCP_DASHBOARD_TIME_FILTER_SUBJECT)
        for key, value in saved_form_data.items():
            if (
                key not in merged
                and key not in self.query_role_keys
                and key not in excluded
            ):
                merged[key] = value
        return merged

    def validate_merged_form_data(
        self,
        form_data: Mapping[str, Any],
        dataset_id: int | str | None,
        dataset_context: Callable[[], Any] | None = None,
        update_config: Any = None,
    ) -> Any | None:
        """Validate the merged state; canonicalize it when dataset metadata exists."""
        from superset.mcp_service.chart.chart_utils import (
            validate_merged_bullet_form_data,
        )

        merged = validate_merged_bullet_form_data(form_data, update_config)
        if merged is None or dataset_context is None or dataset_id is None:
            return merged
        return DatasetValidator.normalize_column_names(
            merged, dataset_id, dataset_context=dataset_context()
        )
