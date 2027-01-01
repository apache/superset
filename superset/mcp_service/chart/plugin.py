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

"""
ChartTypePlugin protocol and BaseChartPlugin base class.

Each chart type owns its pre-validation, column extraction, form_data mapping,
and post-map validation in a single plugin class. This eliminates the previous
pattern of 4 separate dispatch points (schema_validator.py, dataset_validator.py,
chart_utils.py, pipeline.py) that had to be updated in sync whenever a new chart
type was added.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, ClassVar, Protocol, runtime_checkable

from superset.common.form_data_query_context import (
    MIXED_TIMESERIES_SECONDARY_QUERY_KEYS,
    SHARED_FORM_DATA_QUERY_ROLE_KEYS,
)
from superset.mcp_service.chart.guidance import ChartGuidance
from superset.mcp_service.chart.schemas import (
    ChartError,
    ColumnRef,
    TablePreview,
    VegaLitePreview,
)
from superset.mcp_service.common.error_schemas import (
    ChartGenerationError,
    DatasetContext,
)

# Query builders intentionally accept multiple native and legacy role names.
# A replacement config must clear the whole vocabulary before applying the
# chart mapper's canonical roles; otherwise a hidden alias can win a fallback
# (raw ``all_columns`` over aggregate metrics, plural ``metrics`` over a Pie's
# singular ``metric``, or primary roles leaking into Mixed Timeseries query B).
# Keeping the vocabulary here makes every registered native viz type acquire
# identical alias-cleanup semantics without parallel per-tool allowlists.
# Registered MCP builders add these roles outside the shared extractor.  They
# form the backend half of the vocabulary: x-axis charts promote ``x_axis``,
# Histogram promotes ``column``, Pivot consumes its two axis buckets, and Table
# adds percent metrics to the selected metrics.  Every registered target drops
# the union because the server fallback also sees a single form-data mapping;
# a role left by another viz must never become an accidental query input.
_REGISTERED_PRIMARY_QUERY_ROLE_KEYS = frozenset(
    {
        "column",
        "entity",
        "groupbyColumns",
        "groupbyRows",
        "percent_metrics",
        "series_columns",
        "x_axis",
    }
)
REGISTERED_PLUGIN_QUERY_ROLE_KEYS = (
    _REGISTERED_PRIMARY_QUERY_ROLE_KEYS
    | {
        # Mixed Timeseries constructs query B by retaining every ``*_b`` key and
        # removing its suffix before calling the shared builder.  Deriving these
        # names from the primary contract prevents the secondary vocabulary from
        # drifting when a shared or registered role is added.
        f"{key}_b"
        for key in SHARED_FORM_DATA_QUERY_ROLE_KEYS
        | _REGISTERED_PRIMARY_QUERY_ROLE_KEYS
    }
    | MIXED_TIMESERIES_SECONDARY_QUERY_KEYS
)
QUERY_ROLE_KEYS = SHARED_FORM_DATA_QUERY_ROLE_KEYS | REGISTERED_PLUGIN_QUERY_ROLE_KEYS

DEFAULT_COMPILE_ROW_LIMIT = 10


def capped_compile_row_limit(
    form_data: Mapping[str, Any], cap: int = DEFAULT_COMPILE_ROW_LIMIT
) -> int:
    """Cap compile samples, falling back to the cap for invalid saved limits."""
    value = form_data.get("row_limit")
    if isinstance(value, bool):
        return cap
    try:
        limit = int(value or cap)
    except (TypeError, ValueError, OverflowError):
        return cap
    return min(cap, limit) if limit > 0 else cap


@runtime_checkable
class ChartTypePlugin(Protocol):
    """
    Protocol that every chart-type plugin must satisfy.

    Implementing all of these methods in a single class guarantees that adding a
    new chart type requires only one new file — the plugin — rather than edits
    across multiple separate files.
    """

    #: Discriminator value matching ChartConfig's chart_type field.
    chart_type: str

    #: Human-readable name shown to users (e.g. "Line / Bar / Area / Scatter").
    display_name: str

    #: When to choose this chart type and how to read it. Built-in plugins must
    #: declare it (see test_chart_guidance.py); None is for extension plugins.
    guidance: ClassVar[ChartGuidance | None]

    #: Maps every Superset-internal viz_type this plugin can produce to a
    #: user-facing display name, e.g. {"echarts_timeseries_line": "Line Chart"}.
    #: Used by the registry to resolve display names for existing charts without
    #: needing a separate JSON mapping file.
    native_viz_types: ClassVar[Mapping[str, str]]

    #: Every form-data key that can act as a query field for this plugin,
    #: including legacy aliases and mutually exclusive query-mode controls.
    #: Same-viz replacement updates remove this complete set before overlaying
    #: freshly mapped state so hidden controls cannot change the resulting query.
    query_role_keys: ClassVar[frozenset[str]]

    def pre_validate(
        self,
        config: dict[str, Any],
    ) -> ChartGenerationError | None:
        """
        Early validation of the raw config dict before Pydantic parsing.

        Called by SchemaValidator before attempting to parse the request.
        Should check that required top-level keys are present and well-typed.

        Returns None if valid, ChartGenerationError if invalid.
        """
        ...

    def extract_column_refs(
        self,
        config: Any,
    ) -> list[ColumnRef]:
        """
        Extract all column references from a parsed chart config.

        Called by DatasetValidator to validate that all referenced columns exist
        in the dataset. Must cover every field that holds a column name,
        including filters.

        Returns a list of ColumnRef objects (may be empty).
        """
        ...

    def to_form_data(
        self,
        config: Any,
        dataset_id: int | str | None = None,
    ) -> dict[str, Any]:
        """
        Map a parsed chart config to Superset's internal form_data dict.

        Replaces the if/elif chain in chart_utils.map_config_to_form_data().

        Returns a Superset form_data dict ready for caching and rendering.
        """
        ...

    def apply_temporal_columns(
        self,
        config: Any,
        form_data: dict[str, Any],
        temporal_columns: set[str],
    ) -> None:
        """Correct mapped time-axis fields using authorized view metadata."""
        ...

    def post_map_validate(
        self,
        config: Any,
        form_data: dict[str, Any],
        dataset_id: int | str | None = None,
    ) -> ChartGenerationError | None:
        """
        Validate the mapped form_data after to_form_data() runs.

        Use this for cross-field constraints that can only be checked once
        form_data is assembled (e.g. BigNumber trendline requires a temporal
        column whose type must be verified against the dataset).

        Returns None if valid, ChartGenerationError if invalid.
        """
        ...

    def nested_metric_paths(
        self, form_data: Mapping[str, Any]
    ) -> list[tuple[str, ...]]:
        """Expose plugin-owned native metric controls outside shared query aliases."""
        ...

    def encode_metric_replacement(self, path: tuple[str, ...], metric: Any) -> Any:
        """Encode a replacement for a plugin-owned native metric path."""
        ...

    def normalize_column_refs(
        self,
        config: Any,
        dataset_context: Any,
    ) -> Any:
        """
        Return a new config with column names normalized to canonical dataset casing.

        Called by DatasetValidator.normalize_column_names(). The default
        implementation (in BaseChartPlugin) returns the config unchanged; plugins
        with column fields override this to fix case sensitivity mismatches.

        Returns a new config object (or the original if no normalization needed).
        """
        ...

    def get_runtime_warnings(
        self,
        config: Any,
        dataset_id: int | str,
    ) -> tuple[list[str], list[str]]:
        """
        Return chart-type-specific runtime warnings and suggestions.

        Called by RuntimeValidator to collect per-type warnings. Warnings are
        informational only — they never block chart generation. The default
        implementation returns empty lists; plugins override this to emit
        chart-type-specific warnings (e.g. XY cardinality checks).

        Returns a (warnings, suggestions) tuple — both may be empty.
        """
        ...

    def generate_name(
        self,
        config: Any,
        dataset_name: str | None = None,
    ) -> str:
        """
        Return a descriptive chart name for the given config.

        Called by chart_utils.generate_chart_name(). The name should follow
        the standard format conventions documented in that function. Plugins
        that do not override this return the generic fallback "Chart".
        """
        ...

    def resolve_viz_type(self, config: Any) -> str:
        """
        Return the Superset-internal viz_type string for this config.

        Called by chart_utils._resolve_viz_type(). The returned string must
        match a registered Superset viz plugin (e.g. "echarts_timeseries_line").
        Plugins that do not override this return "unknown".
        """
        ...

    def schema_error_hint(self) -> ChartGenerationError | None:
        """
        Return a user-friendly error for Pydantic discriminated-union parse failures.

        Called by SchemaValidator when Pydantic cannot parse the config union and
        the chart_type is known. Returning None falls back to the generic error.
        """
        ...

    # ------------------------------------------------------------------
    # Shared lifecycle contract
    #
    # Every MCP chart tool (compile, get_chart_data and its exports,
    # get_chart_preview, generate/update previews, update_chart) resolves
    # the owning plugin through ``registry.plugin_for_viz_type`` and calls the
    # hooks below instead of branching on viz_type. ``BaseChartPlugin``
    # provides defaults that select the shared generic behavior.
    # ------------------------------------------------------------------

    #: Saved-chart viz types this plugin interprets but never produces
    #: (legacy or sibling variants). Used only for viz_type ownership lookup.
    additional_viz_types: ClassVar[frozenset[str]]

    #: Whether update_chart_preview must execute the query before returning.
    requires_compile_check: ClassVar[bool]

    #: Whether a dataset-only rebind (no new config) must be rejected because
    #: saved query roles cannot be trusted on another dataset.
    requires_config_for_dataset_rebind: ClassVar[bool]

    #: Roles named in the guidance returned when such a rebind is rejected.
    dataset_rebind_roles: ClassVar[str]

    #: Whether a replacement config on another dataset is merged by the
    #: plugin's own rebind contract (``merge_update_form_data`` with
    #: ``dataset_rebind=True``) instead of the shared inherited-state pruning.
    strict_dataset_rebind: ClassVar[bool]

    #: Whether the update tools' merge (``merge_form_data_for_update``) hands
    #: same-viz, same-dataset updates to ``merge_update_form_data`` instead of
    #: the shared overlay followed by ``finalize_update_form_data``.
    owns_update_merge: ClassVar[bool]

    #: Whether cached form_data that names no datasource must be treated as
    #: belonging to another dataset, so none of its query roles are inherited.
    unbound_form_data_is_rebind: ClassVar[bool]

    #: Whether get_chart_data (JSON, CSV and XLSX) applies
    #: ``normalize_query_result`` before returning rows.
    normalize_data_results: ClassVar[bool]

    #: Whether an empty result is a valid, renderable preview.
    allows_empty_result: ClassVar[bool]

    #: Whether get_chart_data returns a successful response for zero rows.
    allows_empty_data_result: ClassVar[bool]

    #: Whether saved-chart Vega-Lite previews take the requested width,
    #: height and chart description instead of the spec's own frame.
    resizes_saved_preview: ClassVar[bool]

    #: Whether update_chart may append columns to the saved chart
    #: (``add_columns``) instead of requiring a complete replacement config.
    supports_column_append: ClassVar[bool]

    #: Whether a Vega-Lite preview can represent this chart, so capability
    #: metadata may advertise the ``vega_lite`` format.
    supports_vega_lite_preview: ClassVar[bool]

    #: Caveat appended to saved-chart preview descriptions, if any.
    preview_note: ClassVar[str | None]

    #: Whether a query whose ``data`` is null reads as an empty result (True)
    #: or is rejected as a malformed result (False) by chart-data and saved
    #: preview consumers.
    null_data_is_empty: ClassVar[bool]

    #: Error code, message and suggestions reported when compile-time result
    #: normalization rejects the query output.
    invalid_result_error_code: ClassVar[str]
    invalid_result_message: ClassVar[str]
    invalid_result_suggestions: ClassVar[tuple[str, ...]]

    #: Whether chart-data consumers convert temporal and duration result
    #: values to the JSON numbers and text the frontend ``transformProps``
    #: receives, instead of the generic scalar serialization.
    temporal_json_numbers: ClassVar[bool]

    #: Whether an explicit ``time_range`` sets the comparator of the generated
    #: dashboard temporal filter instead of being ignored by the binding.
    binds_time_range_to_temporal_filter: ClassVar[bool]

    #: Whether the compile check's validation tier also resolves every column
    #: and saved-metric reference of the canonical native QueryObjects (saved
    #: native roles the typed config does not model) against the dataset.
    validates_native_references: ClassVar[bool]

    def resolve_query_fields(
        self, form_data: Mapping[str, Any], viz_type: str
    ) -> tuple[list[Any], list[Any]] | None:
        """Return (metrics, columns) for form_data, or None for the shared roles."""
        ...

    def build_query_dicts(
        self,
        form_data: dict[str, Any],
        *,
        viz_type: str,
        engine: str,
        row_limit: int | None,
        order_desc: bool | None,
    ) -> list[dict[str, Any]] | None:
        """Return QueryContext query dicts, or None to use the shared builder."""
        ...

    def prepare_query_form_data(self, form_data: dict[str, Any]) -> None:
        """Resolve chart-specific state before extra_form_data is consumed."""
        ...

    def secondary_query_form_data(
        self, form_data: Mapping[str, Any]
    ) -> dict[str, Any] | None:
        """Return unprepared form_data for a secondary query, or None.

        Called before filter preparation. The returned form_data is prepared
        independently (its own filters and extra_form_data merge) and handed to
        the shared builder as the secondary query's form_data.
        """
        ...

    def normalize_query_result(self, result: Any, form_data: Mapping[str, Any]) -> Any:
        """Validate the chart-data envelope; return it, a copy, or a ChartError."""
        ...

    def compile_row_limit(self, form_data: Mapping[str, Any]) -> int:
        """Row limit used by the compile check."""
        ...

    def preview_row_limit(self, form_data: Mapping[str, Any], fallback: int) -> int:
        """Row limit used by saved-chart previews."""
        ...

    def ascii_preview(
        self,
        data: list[Any],
        form_data: dict[str, Any],
        width: int,
        height: int = 20,
    ) -> str | ChartError | None:
        """Return chart-specific ASCII content, or None for the generic preview."""
        ...

    def table_preview(
        self, data: list[Any], form_data: dict[str, Any]
    ) -> TablePreview | ChartError | None:
        """Return a chart-specific table preview, or None for the generic one."""
        ...

    def unsupported_preview(self, preview_format: str) -> ChartError | None:
        """Return an error when preview_format cannot represent this chart.

        Called before any query executes, so an unsupported format fails fast
        with a chart-specific explanation instead of a misleading fallback.
        """
        ...

    def vega_lite_preview(
        self, data: list[Any], form_data: dict[str, Any]
    ) -> VegaLitePreview | ChartError | None:
        """Return a chart-specific Vega-Lite preview, or None for the generic one."""
        ...

    def validate_form_data_state(
        self,
        form_data: Mapping[str, Any],
        dataset_context: DatasetContext | None = None,
    ) -> ChartGenerationError | None:
        """Validate chart-specific invariants of the final form_data.

        Runs before the compile check. Without a dataset context only the
        dataset-independent invariants are checked.
        """
        ...

    def resolve_update_config(
        self,
        config: Any,
        existing_form_data: dict[str, Any],
        *,
        dataset_rebind: bool,
    ) -> Any:
        """Complete a partial update config from the saved form_data."""
        ...

    def prepare_update_mapping(self, config: Any) -> Any:
        """Separate merge-only instructions from a same-type config's fresh mapping."""
        ...

    def merge_update_form_data(
        self,
        existing_form_data: dict[str, Any],
        new_form_data: dict[str, Any],
        config: Any,
        *,
        dataset_rebind: bool,
    ) -> dict[str, Any] | None:
        """Merge same-viz update form_data, or None for the shared merge."""
        ...

    def finalize_update_form_data(
        self,
        existing_form_data: dict[str, Any],
        new_form_data: dict[str, Any],
        merged: dict[str, Any],
        config: Any,
    ) -> dict[str, Any]:
        """Apply chart-specific semantics after the shared update overlay.

        Called by the update tools' merge (``merge_form_data_for_update``) for
        same-viz and cross-viz updates that ``merge_update_form_data`` did not
        own. ``existing_form_data`` is the saved state after any dataset-rebind
        pruning. Return the final form_data (``merged`` or a replacement).
        """
        ...

    def normalize_saved_form_data(
        self,
        form_data: Mapping[str, Any],
        dataset_context: Callable[[], DatasetContext | None],
    ) -> dict[str, Any] | None:
        """Canonicalize dataset references in final merged update form_data.

        Merged update state can carry saved native controls the typed config
        never saw. ``dataset_context`` lazily builds the target dataset's
        context. Return a normalized copy, or None to keep it unchanged.
        """
        ...

    def validate_merged_form_data(
        self,
        form_data: Mapping[str, Any],
        dataset_id: int | str | None,
        dataset_context: Callable[[], Any] | None = None,
        update_config: Any = None,
    ) -> Any | None:
        """Validate the final merged update state.

        ``update_config`` is the request config (None for a dataset-only
        update), so a plugin can tell explicitly supplied controls from saved
        ones. Return the config the merged state implies (replacing the request
        config for compile and persistence), or None to keep the request
        config. Raise ``ValueError`` when the merged state is invalid.
        """
        ...

    def sanitize_data_rows(
        self, data: list[Any], form_data: Mapping[str, Any]
    ) -> tuple[list[Any], ChartError | None]:
        """Return the rows get_chart_data (JSON, CSV, XLSX) exposes, or an error."""
        ...


class BaseChartPlugin:
    """
    Base class providing sensible defaults for all ChartTypePlugin methods.

    Concrete plugins extend this and override only what they need.  Default
    implementations: ``pre_validate`` → None (valid), ``extract_column_refs`` → [],
    ``post_map_validate`` → None, ``normalize_column_refs`` → config unchanged,
    ``get_runtime_warnings`` → ([], []), ``generate_name`` → "Chart",
    ``resolve_viz_type`` → "unknown", ``schema_error_hint`` → None.
    ``to_form_data`` raises ``NotImplementedError`` and must be overridden.
    """

    chart_type: str = ""
    display_name: str = ""
    guidance: ClassVar[ChartGuidance | None] = None
    # Subclasses must override this with their own class attribute.
    native_viz_types: ClassVar[Mapping[str, str]] = {}
    query_role_keys: ClassVar[frozenset[str]] = QUERY_ROLE_KEYS
    additional_viz_types: ClassVar[frozenset[str]] = frozenset()
    requires_compile_check: ClassVar[bool] = False
    requires_config_for_dataset_rebind: ClassVar[bool] = False
    dataset_rebind_roles: ClassVar[str] = "roles"
    strict_dataset_rebind: ClassVar[bool] = False
    owns_update_merge: ClassVar[bool] = False
    unbound_form_data_is_rebind: ClassVar[bool] = False
    normalize_data_results: ClassVar[bool] = False
    allows_empty_result: ClassVar[bool] = False
    allows_empty_data_result: ClassVar[bool] = False
    resizes_saved_preview: ClassVar[bool] = False
    supports_column_append: ClassVar[bool] = False
    supports_vega_lite_preview: ClassVar[bool] = True
    preview_note: ClassVar[str | None] = None
    null_data_is_empty: ClassVar[bool] = True
    invalid_result_error_code: ClassVar[str] = "INVALID_CHART_RESULT"
    invalid_result_message: ClassVar[str] = "Chart query returned invalid values"
    temporal_json_numbers: ClassVar[bool] = False
    binds_time_range_to_temporal_filter: ClassVar[bool] = False
    validates_native_references: ClassVar[bool] = False
    invalid_result_suggestions: ClassVar[tuple[str, ...]] = (
        "Use a numeric-producing metric",
        "Check the metric alias and SQL expression",
    )

    def is_available(self) -> bool:
        """Return whether the host deployment provides this visualization."""
        return True

    def pre_validate(
        self,
        config: dict[str, Any],
    ) -> ChartGenerationError | None:
        return None

    def extract_column_refs(
        self,
        config: Any,
    ) -> list[ColumnRef]:
        return []

    def to_form_data(
        self,
        config: Any,
        dataset_id: int | str | None = None,
    ) -> dict[str, Any]:
        raise NotImplementedError(
            f"{self.__class__.__name__}.to_form_data() is not implemented"
        )

    def apply_temporal_columns(
        self,
        config: Any,
        form_data: dict[str, Any],
        temporal_columns: set[str],
    ) -> None:
        """Leave mapped form data unchanged when this plugin has no time axis."""

    def post_map_validate(
        self,
        config: Any,
        form_data: dict[str, Any],
        dataset_id: int | str | None = None,
    ) -> ChartGenerationError | None:
        return None

    def nested_metric_paths(
        self, form_data: Mapping[str, Any]
    ) -> list[tuple[str, ...]]:
        """Shared top-level aliases cover plugins without nested metric controls."""
        return []

    def encode_metric_replacement(self, path: tuple[str, ...], metric: Any) -> Any:
        """Ordinary native metric slots store the metric directly."""
        return metric

    def normalize_column_refs(
        self,
        config: Any,
        dataset_context: Any,
    ) -> Any:
        return config

    def get_runtime_warnings(
        self,
        config: Any,
        dataset_id: int | str,
    ) -> tuple[list[str], list[str]]:
        return [], []

    def generate_name(
        self,
        config: Any,
        dataset_name: str | None = None,
    ) -> str:
        return "Chart"

    def resolve_viz_type(self, config: Any) -> str:
        return "unknown"

    def schema_error_hint(self) -> ChartGenerationError | None:
        return None

    def resolve_query_fields(
        self, form_data: Mapping[str, Any], viz_type: str
    ) -> tuple[list[Any], list[Any]] | None:
        return None

    def build_query_dicts(
        self,
        form_data: dict[str, Any],
        *,
        viz_type: str,
        engine: str,
        row_limit: int | None,
        order_desc: bool | None,
    ) -> list[dict[str, Any]] | None:
        return None

    def prepare_query_form_data(self, form_data: dict[str, Any]) -> None:
        """Leave form data unchanged unless a chart needs pre-merge normalization."""

    def secondary_query_form_data(
        self, form_data: Mapping[str, Any]
    ) -> dict[str, Any] | None:
        return None

    def normalize_query_result(self, result: Any, form_data: Mapping[str, Any]) -> Any:
        return result

    def compile_row_limit(self, form_data: Mapping[str, Any]) -> int:
        return 2

    def preview_row_limit(self, form_data: Mapping[str, Any], fallback: int) -> int:
        return fallback

    def ascii_preview(
        self,
        data: list[Any],
        form_data: dict[str, Any],
        width: int,
        height: int = 20,
    ) -> str | ChartError | None:
        return None

    def table_preview(
        self, data: list[Any], form_data: dict[str, Any]
    ) -> TablePreview | ChartError | None:
        return None

    def unsupported_preview(self, preview_format: str) -> ChartError | None:
        return None

    def vega_lite_preview(
        self, data: list[Any], form_data: dict[str, Any]
    ) -> VegaLitePreview | ChartError | None:
        return None

    def validate_form_data_state(
        self,
        form_data: Mapping[str, Any],
        dataset_context: DatasetContext | None = None,
    ) -> ChartGenerationError | None:
        return None

    def resolve_update_config(
        self,
        config: Any,
        existing_form_data: dict[str, Any],
        *,
        dataset_rebind: bool,
    ) -> Any:
        return config

    def prepare_update_mapping(self, config: Any) -> Any:
        """Keep ordinary configs unchanged before mapping a same-type update."""
        return config

    def merge_update_form_data(
        self,
        existing_form_data: dict[str, Any],
        new_form_data: dict[str, Any],
        config: Any,
        *,
        dataset_rebind: bool,
    ) -> dict[str, Any] | None:
        return None

    def finalize_update_form_data(
        self,
        existing_form_data: dict[str, Any],
        new_form_data: dict[str, Any],
        merged: dict[str, Any],
        config: Any,
    ) -> dict[str, Any]:
        return merged

    def normalize_saved_form_data(
        self,
        form_data: Mapping[str, Any],
        dataset_context: Callable[[], DatasetContext | None],
    ) -> dict[str, Any] | None:
        return None

    def validate_merged_form_data(
        self,
        form_data: Mapping[str, Any],
        dataset_id: int | str | None,
        dataset_context: Callable[[], Any] | None = None,
        update_config: Any = None,
    ) -> Any | None:
        return None

    def sanitize_data_rows(
        self, data: list[Any], form_data: Mapping[str, Any]
    ) -> tuple[list[Any], ChartError | None]:
        return data, None

    @staticmethod
    def _with_context(what: str, context: str | None) -> str:
        """Combine a 'what' label and optional context with an en-dash."""
        return f"{what} – {context}" if context else what
