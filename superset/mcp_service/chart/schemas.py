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
Pydantic schemas for chart-related responses
"""

from __future__ import annotations

import difflib
import logging
import math
import re
from collections.abc import Mapping, Sequence
from copy import deepcopy
from datetime import datetime, time
from typing import Annotated, Any, get_args, Literal, Protocol
from uuid import UUID

from pydantic import (
    AliasChoices,
    AliasPath,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    JsonValue,
    model_serializer,
    model_validator,
    PrivateAttr,
    StrictBool,
    StrictInt,
    StrictStr,
    ValidationError,
    WithJsonSchema,
)
from pydantic.json_schema import SkipJsonSchema
from pydantic_core import PydanticCustomError
from typing_extensions import Self, TypedDict

from superset.constants import NO_TIME_RANGE, TimeGrain
from superset.daos.base import ColumnOperator, ColumnOperatorEnum
from superset.mcp_service.common.cache_schemas import (
    CacheStatus,
    CreatedByMeMixin,
    EditedByMeMixin,
    FormDataCacheControl,
    MetadataCacheControl,
    QueryCacheControl,
)
from superset.mcp_service.common.error_schemas import ChartGenerationError, MCPBaseError
from superset.mcp_service.common.evidence_schemas import (
    FilterStatus,
    FROM_DTTM_DESCRIPTION,
    NAIVE_TIME_BOUNDS_DESCRIPTION,
    STRICT_FILTERS_DESCRIPTION,
    TIMEZONE_DESCRIPTION,
    TO_DTTM_DESCRIPTION,
)
from superset.mcp_service.common.pagination_schemas import (
    PaginatedListRequest,
    PaginatedResponse,
)
from superset.mcp_service.common.time_range_validation import (
    EXPLICIT_RANGE_EXAMPLE,
    validate_time_range,
)
from superset.mcp_service.common.version_schemas import (
    ListVersionsRequestFields,
    RestoreVersionRequestFields,
)
from superset.mcp_service.privacy import (
    filter_user_directory_fields,
    strip_user_directory_fields_from_schema,
)
from superset.mcp_service.system.schemas import (
    serialize_subject_object,
    SubjectInfo,
    TagInfo,
)
from superset.mcp_service.utils.response_utils import humanize_timestamp
from superset.mcp_service.utils.sanitization import (
    sanitize_filter_value,
    sanitize_sql_expression,
    sanitize_user_input,
    sanitize_user_input_with_changes,
)
from superset.mcp_service.utils.schema_utils import (
    field_validation_error,
    OmittedMeansUnchanged,
)
from superset.mcp_service.utils.serialization import (
    ExactJsonSafeMapping,
    ExactJsonSafeRows,
    ExactJsonSafeValues,
    OptionalRowCount,
    RowCount,
)
from superset.semantic_layers.access import (
    is_semantic_layers_enabled,
    SemanticLayersDisabledError,
)
from superset.utils import json

logger = logging.getLogger(__name__)

_DASHBOARD_TILE_HINT: str = (
    "Dashboard-only titles (sliceNameOverride) can differ from chart names. "
    "get_dashboard_layout pairs each tile's slice_name with chart_id."
)


class ChartLike(Protocol):
    """Protocol for chart-like objects with expected attributes."""

    id: int
    slice_name: str | None
    viz_type: str | None
    datasource_id: int | None
    datasource_name: str | None
    datasource_type: str | None
    url: str | None
    description: str | None
    cache_timeout: int | None
    form_data: dict[str, Any] | None
    query_context: Any | None
    certified_by: str | None
    certification_details: str | None
    changed_by: Any | None  # User object
    changed_by_name: str | None
    changed_on: str | datetime | None
    changed_on_humanized: str | None
    created_by: Any | None  # User object
    created_by_name: str | None
    created_on: str | datetime | None
    created_on_humanized: str | None
    uuid: str | None
    tags: list[Any] | None
    editors: list[Any] | None


class ChartDashboardInfo(BaseModel):
    """A dashboard that contains the chart."""

    id: int = Field(description="Dashboard ID")
    dashboard_title: str | None = Field(None, description="Dashboard title")
    url: str = Field(description="Dashboard URL")


class ChartInfo(BaseModel):
    """Full chart model with all possible attributes."""

    id: int | None = Field(None, description="Chart ID")
    slice_name: str | None = Field(None, description="Chart name")
    viz_type: str | None = Field(None, description="Visualization type (internal ID)")
    chart_type_display_name: str | None = Field(
        None,
        description=(
            "User-friendly chart type name (e.g. 'Line Chart', 'Pivot Table'). "
            "Prefer this field when referring to chart types; "
            "fall back to viz_type when this field is null."
        ),
    )
    datasource_id: int | None = Field(
        None, description="ID of the dataset (or semantic view) the chart queries"
    )
    datasource_name: str | None = Field(
        None,
        description=(
            "Current name of the dataset (or semantic view) the chart queries, "
            "resolved from the live datasource"
        ),
    )
    datasource_type: str | None = Field(None, description="Datasource type")
    url: str | None = Field(None, description="Chart explore page URL")
    description: str | None = Field(None, description="Chart description")
    cache_timeout: int | None = Field(None, description="Cache timeout")
    changed_on: str | datetime | None = Field(
        None, description="Last modification timestamp"
    )
    changed_on_humanized: str | None = Field(
        None, description="Humanized modification time"
    )
    created_on: str | datetime | None = Field(None, description="Creation timestamp")
    created_on_humanized: str | None = Field(
        None, description="Humanized creation time"
    )
    certified_by: str | None = Field(
        None, description="Name of the person or team who certified this chart"
    )
    certification_details: str | None = Field(
        None, description="Certification details or reason"
    )
    uuid: str | None = Field(None, description="Chart UUID")
    deleted_at: str | datetime | None = Field(
        None,
        description=(
            "When the chart was moved to trash (soft-deleted); null for live "
            "charts. Only populated when listing with deleted_state."
        ),
    )
    tags: list[TagInfo] = Field(default_factory=list, description="Chart tags")
    editors: list[SubjectInfo] = Field(
        default_factory=list, description="Chart editors"
    )
    dashboards: list[ChartDashboardInfo] | None = Field(
        None,
        description=(
            "Dashboards that contain the saved chart and that the current user "
            "can access. The chart may also be on dashboards the user cannot "
            "access. Omitted when it was not looked up, including for a user who "
            "cannot read dashboards. Shortened, possibly to an "
            "empty list, when _truncation_notes names it."
        ),
    )

    # Filters extracted from form_data for easy inspection
    filters: ChartFiltersInfo | None = Field(
        None,
        description=(
            "Structured representation of all filters applied to this chart, "
            "extracted from form_data. Includes adhoc filters, time range, "
            "extra filters, and custom WHERE/HAVING clauses."
        ),
    )

    # Fields for unsaved state support
    form_data: dict[str, Any] | None = Field(
        None,
        description=(
            "The chart's form_data configuration. When form_data_key is provided, "
            "this contains the unsaved (cached) configuration rather than the "
            "saved version."
        ),
    )
    form_data_key: str | None = Field(
        default=None,
        description=(
            "Cache key used to retrieve unsaved form_data. When present, indicates "
            "the form_data came from cache (unsaved edits) rather than the saved chart."
        ),
    )
    is_unsaved_state: bool = Field(
        default=False,
        description=(
            "True if the form_data came from cache (unsaved edits) rather than the "
            "saved chart configuration. When true, the data reflects what the user "
            "sees in the Explore view, not the saved version."
        ),
    )
    permalink_key: str | None = Field(
        default=None,
        description=(
            "Explore permalink key the form_data was read from. When present, the "
            "form_data is the state captured in that permalink rather than the "
            "saved chart."
        ),
    )
    is_permalink_state: bool = Field(
        default=False,
        description=(
            "True if the form_data came from an Explore permalink (a shared "
            "/explore/p/<key>/ link) rather than the saved chart configuration."
        ),
    )

    unavailable_reason: str | None = Field(
        None,
        description="Reason chart data is unavailable, when its feature is disabled",
    )

    model_config = ConfigDict(
        from_attributes=True,
        ser_json_timedelta="iso8601",
        json_schema_extra=strip_user_directory_fields_from_schema,
    )

    @model_serializer(mode="wrap")
    def _filter_fields_by_context(self, serializer: Any, info: Any) -> dict[str, Any]:
        """Filter fields based on serialization context.

        If context contains 'select_columns', only include those fields.
        Otherwise, include all fields (default behavior).
        """
        # Get full serialization
        data: dict[str, Any] = filter_user_directory_fields(serializer(self))
        if data.get("unavailable_reason") is None:
            data.pop("unavailable_reason", None)
        # None means "not looked up"; do not report it as "on no dashboard".
        if data.get("dashboards") is None:
            data.pop("dashboards", None)

        # Check if we have a context with select_columns
        if info.context and isinstance(info.context, dict):
            select_columns = info.context.get("select_columns")
            if select_columns:
                # Filter to only requested fields
                return {
                    k: v
                    for k, v in data.items()
                    if k in select_columns
                    or (k == "unavailable_reason" and v is not None)
                }

        return data


class ChartError(MCPBaseError):
    pass


class ChartCapabilities(BaseModel):
    """Describes what the chart can do for LLM understanding."""

    supports_interaction: bool = Field(description="Chart supports user interaction")
    supports_real_time: bool = Field(description="Chart supports live data updates")
    supports_drill_down: bool = Field(
        description="Chart supports drill-down navigation"
    )
    supports_export: bool = Field(description="Chart can be exported to other formats")
    optimal_formats: list[str] = Field(description="Recommended preview formats")
    data_types: list[str] = Field(
        description="Types of data shown (time_series, categorical, etc)"
    )


class ChartSemantics(BaseModel):
    """Semantic information for LLM reasoning."""

    primary_insight: str = Field(
        description="Main insight or pattern the chart reveals"
    )
    data_story: str = Field(description="Narrative description of what the data shows")
    recommended_actions: list[str] = Field(
        description="Suggested next steps based on data"
    )
    anomalies: list[str] = Field(description="Notable outliers or unusual patterns")
    statistical_summary: dict[str, Any] = Field(
        description="Key statistics (mean, median, trends)"
    )


class PerformanceMetadata(BaseModel):
    """Performance information for LLM cost understanding."""

    query_duration_ms: int = Field(description="Query execution time")
    estimated_cost: str | None = Field(None, description="Resource cost estimate")
    cache_status: str = Field(description="Cache hit/miss status")
    optimization_suggestions: list[str] = Field(
        default_factory=list, description="Performance improvement tips"
    )


class AccessibilityMetadata(BaseModel):
    """Accessibility information for inclusive visualization."""

    color_blind_safe: bool = Field(description="Uses colorblind-safe palette")
    alt_text: str = Field(description="Screen reader description")
    high_contrast_available: bool = Field(description="High contrast version available")


class VersionedResponse(BaseModel):
    """Base class for versioned API responses."""

    schema_version: str = Field("2.0", description="Response schema version")
    api_version: str = Field("v1", description="MCP API version")


DEFAULT_GET_CHART_INFO_COLUMNS: list[str] = [
    "id",
    "datasource_id",
    "slice_name",
    "viz_type",
    "datasource_name",
    "datasource_type",
    "url",
    "description",
    "cache_timeout",
    "changed_on",
    "changed_on_humanized",
    "created_on",
    "created_on_humanized",
    "certified_by",
    "certification_details",
    "uuid",
    "tags",
    "dashboards",
    "filters",
    "form_data_key",
    "is_unsaved_state",
    "permalink_key",
    "is_permalink_state",
]


def normalize_explore_permalink_key(value: Any) -> Any:
    """Return the bare key of an Explore permalink given a key or a full URL."""
    from superset.mcp_service.utils.url_utils import extract_permalink_key_from_url

    if isinstance(value, (bytes, bytearray)):
        value = value.decode()
    if isinstance(value, str) and "/" in value:
        if key := extract_permalink_key_from_url(value):
            return key
        raise ValueError(
            "permalink_key must be an Explore permalink key or a /explore/p/<key>/ URL"
        )
    return value


class GetChartInfoRequest(BaseModel):
    """Request schema for get_chart_info with support for ID, UUID, or form_data_key.

    When form_data_key is provided, the tool will retrieve the unsaved chart state
    from cache, allowing you to explain what the user actually sees (not the saved
    version). This is useful when a user edits a chart in Explore but hasn't saved yet.

    For unsaved charts (no chart ID), provide only form_data_key to retrieve the
    current chart configuration from cache.

    When permalink_key is provided, the tool returns the chart state captured in an
    Explore permalink (/explore/p/<key>/), such as a link a user shared or one
    returned by generate_explore_link.
    """

    model_config = ConfigDict(populate_by_name=True)

    identifier: Annotated[
        int | str | None,
        Field(
            default=None,
            description=(
                "ID or UUID. Optional with form_data_key or permalink_key. "
                + _DASHBOARD_TILE_HINT
            ),
            validation_alias=AliasChoices("identifier", "id", "chart_id"),
        ),
    ]
    form_data_key: str | None = Field(
        default=None,
        description=(
            "Cache key from the Explore URL for unsaved chart state. When a user "
            "edits a chart in Explore but hasn't saved, the current state is stored "
            "with this key. If provided, the tool returns the current unsaved "
            "configuration instead of the saved version. "
            "Can be used alone (without identifier) for unsaved charts."
        ),
    )
    permalink_key: str | None = Field(
        default=None,
        description=(
            "Key of an Explore permalink - the <key> in /explore/p/<key>/ - or the "
            "full permalink URL. Returns the chart state captured in the "
            "permalink instead of the saved version. Permalinks do not expire. "
            "Can be used alone: the chart is resolved from the permalink. Cannot "
            "be combined with form_data_key."
        ),
    )
    dashboard_id: int | None = Field(
        default=None,
        description=(
            "When provided, resolves dashboard-level native filters that are in "
            "scope for this chart on the given dashboard and returns their column, "
            "operator, and value under filters.dashboard_filters. Requires the chart "
            "to be on the dashboard "
            "and the caller to have dashboard access."
        ),
    )
    extra_form_data: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Active dashboard filters the user currently has applied to this chart, "
            "forwarded so the response reports the chart as the user actually views "
            "it. Surfaced under filters.active_filters; this is not a query "
            "(get_chart_info returns metadata only). Format: "
            '{"filters": [{"col": "country", "op": "IN", "val": ["US"]}]}'
        ),
    )
    select_columns: Annotated[
        list[str],
        Field(
            default_factory=lambda: list(DEFAULT_GET_CHART_INFO_COLUMNS),
            description=(
                "Top-level fields to include in the response. Defaults to a lean "
                "set that excludes 'form_data' (the full chart config, can be 50KB+). "
                "Add 'form_data' explicitly when you need the raw chart configuration. "
                "The url field links to the chart's Explore page in Superset."
            ),
            validation_alias=AliasChoices("select_columns", "columns"),
        ),
    ]

    @field_validator("permalink_key", mode="before")
    @classmethod
    def _extract_permalink_key(cls, value: Any) -> Any:
        """Accept a full /explore/p/<key>/ URL as well as the bare key."""
        return normalize_explore_permalink_key(value)

    @model_validator(mode="after")
    def validate_identifier_or_form_data_key(self) -> "GetChartInfoRequest":
        if not self.identifier and not self.form_data_key and not self.permalink_key:
            raise ValueError(
                "At least one of 'identifier', 'form_data_key' or 'permalink_key' "
                "must be provided."
            )
        if self.form_data_key and self.permalink_key:
            raise ValueError(
                "Provide either 'form_data_key' or 'permalink_key', not both."
            )
        return self

    @field_validator("select_columns", mode="before")
    @classmethod
    def _parse_select_columns(cls, value: Any) -> Any:
        from superset.mcp_service.utils.schema_utils import parse_json_or_list

        if value is None:
            return list(DEFAULT_GET_CHART_INFO_COLUMNS)
        parsed = parse_json_or_list(value, "select_columns")
        return parsed if parsed else list(DEFAULT_GET_CHART_INFO_COLUMNS)


def extract_filters_from_form_data(
    form_data: dict[str, Any] | None,
) -> ChartFiltersInfo | None:
    """Extract structured filter information from a chart's form_data.

    Parses adhoc_filters, time_range, extra_filters, and custom
    WHERE/HAVING clauses into a structured ChartFiltersInfo object.
    Returns None if form_data is empty, not a dict, or has no filter-related fields.
    """
    if not form_data or not isinstance(form_data, dict):
        return None

    raw_adhoc = form_data.get("adhoc_filters", [])
    adhoc_filters: list[AdhocFilter] = []
    for f in raw_adhoc or []:
        if not isinstance(f, dict):
            continue
        try:
            adhoc_filters.append(
                AdhocFilter(
                    clause=f.get("clause"),
                    expression_type=f.get("expressionType"),
                    subject=f.get("subject"),
                    operator=f.get("operator"),
                    comparator=f.get("comparator"),
                    sql_expression=f.get("sqlExpression"),
                )
            )
        except (TypeError, ValueError, ValidationError):
            # Skip malformed filter entries (e.g. non-string fields in
            # corrupted cached state, legacy payloads, or Pydantic
            # validation failures from unexpected field types)
            continue

    time_range = form_data.get("time_range")
    granularity_sqla = form_data.get("granularity_sqla")
    raw_extra = form_data.get("extra_filters", [])
    extra_filters: list[dict[str, Any]] = [
        item
        for item in (raw_extra if isinstance(raw_extra, list) else [])
        if isinstance(item, dict)
        and isinstance(item.get("col"), str)
        and item.get("col")
    ]
    # Legacy top-level "filters" payload (older/simpler charts use this
    # instead of adhoc_filters).
    raw_filters = form_data.get("filters", [])
    filters: list[dict[str, Any]] = [
        item
        for item in (raw_filters if isinstance(raw_filters, list) else [])
        if isinstance(item, dict)
        and isinstance(item.get("col"), str)
        and item.get("col")
    ]
    where = form_data.get("where")
    having = form_data.get("having")

    # Only return if there is at least one meaningful filter field
    has_content = (
        adhoc_filters
        or time_range
        or granularity_sqla
        or extra_filters
        or filters
        or where
        or having
    )
    if not has_content:
        return None

    return ChartFiltersInfo(
        adhoc_filters=adhoc_filters,
        time_range=time_range,
        granularity_sqla=granularity_sqla,
        extra_filters=extra_filters,
        filters=filters,
        where=where,
        having=having,
    )


CHART_FORM_DATA_EXCLUDED_FIELD_NAMES = frozenset(
    {
        "all_columns",
        "columns",
        "datasource",
        "datasource_id",
        "datasource_name",
        "datasource_type",
        "entity",
        "form_data_key",
        "groupby",
        "metric",
        "metrics",
        "series",
        "slice_id",
        "viz_type",
        "x",
        "y",
        "size",
    }
)


def resolve_chart_datasource_id(chart: Any) -> int | None:
    """Return the ID of the datasource a chart is joined to."""
    datasource_id = getattr(chart, "datasource_id", None)
    if isinstance(datasource_id, int) and not isinstance(datasource_id, bool):
        return datasource_id
    return None


def resolve_chart_datasource_name(chart: Any) -> str | None:
    """Return the chart's datasource name, read from the live datasource.

    ``Slice.datasource_name`` is a stored, denormalized column that is not
    refreshed when a dataset is renamed or a chart is re-pointed, so it can
    name a table the chart no longer queries. ``Slice.datasource_name_text``
    resolves the name through the type-guarded ``table`` / ``semantic_view``
    relationships instead, and yields ``None`` when the datasource no longer
    exists. Query and saved-query charts, and objects without that resolver
    (row tuples, lightweight stand-ins), fall back to the stored value.
    """
    resolver = getattr(chart, "datasource_name_text", None)
    if callable(resolver) and getattr(chart, "datasource_type", None) not in {
        "query",
        "saved_query",
    }:
        live_name = resolver()
        if live_name is None or isinstance(live_name, str):
            return live_name
    stored_name = getattr(chart, "datasource_name", None)
    return stored_name if isinstance(stored_name, str) else None


def serialize_chart_object(
    chart: ChartLike | None, *, select_columns: list[str] | None = None
) -> ChartInfo | None:
    """Serialize a chart, loading collection relationships only when requested.

    Omitting ``select_columns`` preserves full-object serialization.
    """
    if not chart:
        return None

    from superset.mcp_service.utils.url_utils import chart_explore_url
    from superset.utils import json as utils_json

    chart_id = getattr(chart, "id", None)
    # A trashed chart (listed with deleted_state) has no Explore page.
    chart_url = chart_explore_url(chart)

    # Parse form_data from the chart's params JSON string
    chart_params = getattr(chart, "params", None)
    chart_form_data = None
    if chart_params and isinstance(chart_params, str):
        try:
            chart_form_data = utils_json.loads(chart_params)
        except (TypeError, ValueError):
            pass
    elif isinstance(chart_params, dict):
        chart_form_data = chart_params

    # Extract structured filter information
    filters_info = extract_filters_from_form_data(chart_form_data)

    _viz_type = getattr(chart, "viz_type", None)
    _display_name = None
    if _viz_type:
        try:
            from superset.mcp_service.chart.registry import display_name_for_viz_type
        except ImportError:
            pass
        else:
            try:
                _display_name = display_name_for_viz_type(_viz_type)
            except Exception as exc:  # noqa: BLE001 — third-party plugins may raise
                logger.debug(
                    "Failed to resolve display name for viz_type=%r: %s", _viz_type, exc
                )

    return ChartInfo(
        unavailable_reason=(
            SemanticLayersDisabledError.message
            if getattr(chart, "datasource_type", None) == "semantic_view"
            and not is_semantic_layers_enabled()
            else None
        ),
        id=chart_id,
        slice_name=getattr(chart, "slice_name", None),
        viz_type=_viz_type,
        chart_type_display_name=_display_name,
        datasource_id=resolve_chart_datasource_id(chart),
        datasource_name=resolve_chart_datasource_name(chart),
        datasource_type=getattr(chart, "datasource_type", None),
        url=chart_url,
        description=getattr(chart, "description", None),
        certified_by=getattr(chart, "certified_by", None),
        certification_details=getattr(chart, "certification_details", None),
        cache_timeout=getattr(chart, "cache_timeout", None),
        form_data=chart_form_data,
        filters=filters_info,
        changed_on=getattr(chart, "changed_on", None),
        changed_on_humanized=humanize_timestamp(getattr(chart, "changed_on", None)),
        created_on=getattr(chart, "created_on", None),
        created_on_humanized=humanize_timestamp(getattr(chart, "created_on", None)),
        uuid=str(getattr(chart, "uuid", "")) if getattr(chart, "uuid", None) else None,
        deleted_at=getattr(chart, "deleted_at", None),
        tags=[
            TagInfo.model_validate(tag, from_attributes=True)
            for tag in getattr(chart, "tags", [])
        ]
        if (select_columns is None or "tags" in select_columns)
        and getattr(chart, "tags", None)
        else [],
        editors=[
            info
            for editor in getattr(chart, "editors", [])
            if (info := serialize_subject_object(editor)) is not None
        ]
        if (select_columns is None or "editors" in select_columns)
        and getattr(chart, "editors", None)
        else [],
    )


class ChartFilter(ColumnOperator):
    """Filter object for chart listing."""

    col: Literal[  # pyright: ignore[reportIncompatibleVariableOverride]
        "slice_name",
        "viz_type",
        "datasource_name",
        "datasource_id",
        "editor",
        "created_by_fk",
        "changed_by_fk",
        "dashboards",
    ] = Field(
        ...,
        description="Filter column; see get_schema(model_type='chart'). "
        "For charts on dataset X, use datasource_id (SQL datasets only; eq/ne/in/nin). "
        "To filter by a person, first call find_users "
        "to resolve a name to a user ID, then filter by created_by_fk or "
        "changed_by_fk with that integer ID. To find charts attached to a "
        "specific dashboard, filter by 'dashboards' with an integer "
        "dashboard ID using opr='eq' (other supported operators on "
        "'dashboards': ne, in, nin, is_null, is_not_null — like/sw/gt are "
        "rejected because they don't apply to a collection relationship). "
        "Only dashboards you can access are matched.",
    )
    opr: ColumnOperatorEnum = Field(
        ...,
        description="Operator to use. Use get_schema(model_type='chart') for "
        "available operators.",
    )
    value: str | int | float | bool | list[str | int | float | bool] = Field(
        ..., description="Value to filter by (type depends on col and opr)"
    )

    @model_validator(mode="after")
    def validate_datasource_id_filter(self) -> Self:
        """Restrict dataset ID filters to integer equality and membership."""
        if self.col != "datasource_id":
            return self
        if self.opr not in (
            ColumnOperatorEnum.eq,
            ColumnOperatorEnum.ne,
            ColumnOperatorEnum.in_,
            ColumnOperatorEnum.nin,
        ):
            raise ValueError("datasource_id supports only eq, ne, in, nin operators")
        if self.opr in (ColumnOperatorEnum.in_, ColumnOperatorEnum.nin):
            if not isinstance(self.value, list):
                raise PydanticCustomError(
                    "list_type", "datasource_id in/nin requires a list of integer IDs"
                )
            if not all(type(value) is int for value in self.value):
                raise PydanticCustomError(
                    "int_type", "datasource_id in/nin requires a list of integer IDs"
                )
        elif type(self.value) is not int:
            raise PydanticCustomError(
                "int_type", "datasource_id eq/ne requires a single integer ID"
            )
        return self


class ChartList(PaginatedResponse[ChartFilter]):
    charts: list[ChartInfo]


# --- Simplified schemas for generate_chart tool ---


# Common pieces


def _normalize_group_by_input(v: Any) -> Any:
    """Accept a single ColumnRef/dict/str and normalize to list of dicts."""
    if isinstance(v, str):
        return [{"name": v}]
    if isinstance(v, (dict, ColumnRef)):
        return [v]
    if isinstance(v, list):
        return [{"name": item} if isinstance(item, str) else item for item in v]
    return v


def _top_level_key(alias: str | AliasPath) -> str | None:
    """Extract the top-level dict key from a str or AliasPath."""
    if isinstance(alias, str):
        return alias
    if isinstance(alias, AliasPath) and alias.path and isinstance(alias.path[0], str):
        return alias.path[0]
    return None


def _get_known_fields(model_class: type[BaseModel]) -> set[str]:
    """Collect all valid field names including validation aliases."""
    known: set[str] = set()
    for field_name, field_info in model_class.model_fields.items():
        known.add(field_name)
        alias = field_info.validation_alias
        if isinstance(alias, AliasChoices):
            for choice in alias.choices:
                key = _top_level_key(choice)
                if key:
                    known.add(key)
        elif alias is not None:
            key = _top_level_key(alias)
            if key:
                known.add(key)
    return known


def _check_unknown_fields(data: Any, model_class: type[BaseModel]) -> Any:
    """Raise ValueError for unrecognized fields with 'did you mean?' suggestions.

    Catches fields that would be silently dropped by extra='ignore' and provides
    actionable error messages to help LLMs self-correct parameter names.
    """
    if not isinstance(data, dict):
        return data
    known = _get_known_fields(model_class)
    unknown = set(data.keys()) - known
    if not unknown:
        return data

    messages = []
    for field in sorted(unknown):
        matches = difflib.get_close_matches(field, sorted(known), n=1, cutoff=0.6)
        if matches:
            messages.append(f"Unknown field '{field}' — did you mean '{matches[0]}'?")
        else:
            messages.append(
                f"Unknown field '{field}'. Valid fields: {', '.join(sorted(known))}"
            )
    raise ValueError(" | ".join(messages))


class UnknownFieldCheckMixin(BaseModel):
    """Mixin that rejects unknown fields with 'did you mean?' suggestions."""

    @model_validator(mode="before")
    @classmethod
    def check_unknown_fields(cls, data: Any) -> Any:
        return _check_unknown_fields(data, cls)


class BaseChartConfig(UnknownFieldCheckMixin, OmittedMeansUnchanged):
    """Fields shared by every MCP chart configuration."""

    temporal_column: str | None = Field(
        None,
        description=(
            "Temporal column used to bind dashboard time-range filters. "
            "When omitted, charts without a temporal axis use the dataset's "
            "main temporal column."
        ),
        min_length=1,
        max_length=255,
    )

    @field_validator("temporal_column", mode="before")
    @classmethod
    def sanitize_temporal_column(cls, v: object) -> object:
        """Sanitize temporal column names to prevent SQL injection."""
        if isinstance(v, (bytes, bytearray)):
            v = v.decode()
        if not isinstance(v, str):
            return v
        return sanitize_user_input(
            v,
            "Temporal column",
            max_length=255,
            check_sql_keywords=True,
            allow_empty=True,
        )


class ColumnRef(UnknownFieldCheckMixin, OmittedMeansUnchanged):
    model_config = ConfigDict(extra="ignore", populate_by_name=True, loc_by_alias=False)

    name: str | None = Field(
        None,
        min_length=1,
        max_length=255,
        validation_alias=AliasChoices("name", "column_name", "column"),
    )
    label: str | None = Field(None, max_length=500)
    has_custom_label: bool | None = Field(
        None,
        validation_alias=AliasChoices("has_custom_label", "hasCustomLabel"),
        description=(
            "Native form-data label provenance. False keeps the frontend's "
            "effective result label without treating it as user-authored."
        ),
    )
    dtype: str | None = None
    aggregate: (
        Literal[
            "SUM",
            "COUNT",
            "AVG",
            "MIN",
            "MAX",
            "COUNT_DISTINCT",
            "STDDEV_SAMP",
            "VAR_SAMP",
            "MEDIAN",
            "PERCENTILE",
            # Pre-SIP shorthand, accepted and normalized to the names above by
            # `chart_utils.create_metric_object`; kept here so schema
            # validation doesn't reject them before that normalization runs.
            "STDDEV",
            "VAR",
        ]
        | None
    ) = Field(None, description="SQL aggregate function")
    saved_metric: bool = Field(
        False,
        description="If true, 'name' is a saved metric's exact technical name or "
        "unique trimmed, case-insensitive technical/display name. "
        "When set, 'aggregate' is ignored. "
        "Discover with get_dataset_info or list_metrics.",
    )
    sql_expression: str | None = Field(
        None,
        max_length=2000,
        description=(
            "Custom SQL aggregate expression for an adhoc metric, e.g. "
            "'COUNT(CASE WHEN closed_won THEN 1 END)::numeric / "
            "NULLIF(COUNT(*),0)'. Metric-only — mutually exclusive with "
            "'name', 'aggregate', and 'saved_metric'. Requires 'label'."
        ),
    )

    @property
    def is_metric(self) -> bool:
        """Whether this ref acts as a metric (aggregate, saved, or SQL)."""
        return bool(self.aggregate) or self.saved_metric or bool(self.sql_expression)

    # Must run before ``clear_aggregate_for_saved_metric`` (Pydantic v2 runs
    # ``mode="after"`` validators in source order) so the aggregate/saved
    # conflict surfaces before the cleanup nulls ``aggregate`` out.
    @model_validator(mode="after")
    def validate_metric_shape(self) -> "ColumnRef":
        """Require exactly one of ``name`` or ``sql_expression``; the SQL form
        is mutually exclusive with ``aggregate`` / ``saved_metric`` and
        requires a ``label``.
        """
        if self.sql_expression:
            if self.name is not None:
                raise ValueError(
                    "ColumnRef cannot set both 'name' and 'sql_expression'. "
                    "Use 'sql_expression' alone for a custom SQL metric, or "
                    "'name' (plus optional 'aggregate' / 'saved_metric') for "
                    "a column-based metric."
                )
            if self.aggregate is not None:
                raise ValueError(
                    "ColumnRef cannot combine 'sql_expression' with "
                    "'aggregate' — the SQL expression already includes the "
                    "aggregation."
                )
            if self.saved_metric:
                raise ValueError(
                    "ColumnRef cannot combine 'sql_expression' with "
                    "'saved_metric=True' — use the saved metric's name "
                    "directly instead."
                )
            if not self.label:
                raise ValueError(
                    "ColumnRef with 'sql_expression' requires a 'label' "
                    "(used as the metric's display name)."
                )
        elif self.name is None:
            raise ValueError(
                "ColumnRef requires either 'name' (column / dimension / "
                "saved metric) or 'sql_expression' (custom SQL metric)."
            )
        return self

    @model_validator(mode="after")
    def clear_aggregate_for_saved_metric(self) -> "ColumnRef":
        """Clear aggregate when saved_metric is True since it's ignored."""
        if self.saved_metric and self.aggregate is not None:
            self.aggregate = None
        return self

    @field_validator("name", mode="before")
    @classmethod
    def sanitize_name(cls, v: object) -> object:
        """Sanitize column name to prevent XSS and SQL injection."""
        if isinstance(v, (bytes, bytearray)):
            v = v.decode()
        if not isinstance(v, str):
            return v
        return sanitize_user_input(
            v,
            "Column name",
            max_length=255,
            check_sql_keywords=True,
        )

    @field_validator("label", mode="before")
    @classmethod
    def sanitize_label(cls, v: object) -> object:
        """Sanitize display label to prevent XSS attacks."""
        if isinstance(v, (bytes, bytearray)):
            v = v.decode()
        if not isinstance(v, str):
            return v
        return sanitize_user_input(v, "Label", max_length=500, allow_empty=True)

    @field_validator("sql_expression")
    @classmethod
    def sanitize_sql(cls, v: str | None) -> str | None:
        """Sanitize a custom SQL aggregate expression (XSS, DDL/DML, etc.)."""
        return sanitize_sql_expression(
            v, "SQL expression", max_length=2000, allow_empty=True
        )


class AxisConfig(UnknownFieldCheckMixin, OmittedMeansUnchanged):
    model_config = ConfigDict(extra="ignore")

    title: str | None = Field(None, max_length=200)
    scale: Literal["linear", "log"] | None = "linear"
    format: str | None = Field(
        None,
        description=(
            "D3 format, e.g. ,.2f; currency symbols require verified "
            "currency metadata or user instructions"
        ),
        max_length=50,
    )


def _route_x_axis_key(data: Any, column_keys: tuple[str, ...]) -> Any:
    """Route an ``x_axis`` payload to the column field or to axis styling.

    Native ``form_data`` names the x-axis column ``x_axis``, and models that
    accept it as a column alias also expose an ``x_axis`` styling field, so a
    single input key would otherwise feed both. The payload's shape decides:
    a bare string, or a non-empty mapping that names no styling field, is a
    column reference and is moved to ``x``; anything else stays put and
    configures the axis. Keying off the styling names rather than the column
    names keeps a mistyped styling key ("sort_by") reported against
    ``AxisConfig``, where the caller meant it, instead of against ``ColumnRef``.
    """
    if not isinstance(data, dict) or "x_axis" not in data:
        return data
    value = data["x_axis"]
    is_column_ref = isinstance(value, str) or (
        isinstance(value, dict)
        and bool(value)
        and not set(value) & set(AxisConfig.model_fields)
    )
    if not is_column_ref:
        return data
    data = dict(data)
    column = data.pop("x_axis")
    if any(data.get(key) is not None for key in column_keys):
        raise ValueError(
            "'x_axis' was read as the x-axis column, but "
            f"{' / '.join(repr(key) for key in column_keys)} names it too. "
            "Pass the column once, and use 'x_axis' only for axis styling "
            "(title, scale, format)."
        )
    data["x"] = {"name": column} if isinstance(column, str) else column
    return data


class LegendConfig(UnknownFieldCheckMixin):
    model_config = ConfigDict(extra="ignore")

    show: bool = True
    position: Literal["top", "bottom", "left", "right"] | None = "right"


class CurrencyFormat(UnknownFieldCheckMixin):
    """Currency symbol and placement applied to numeric values."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    symbol: str = Field(
        ...,
        description=(
            "Currency code or symbol established by user instructions "
            "or verified source metadata. Do not infer currency from "
            "CPC, sales, revenue or other metric names. "
            "'AUTO' uses the currency found in the data; it needs the dataset's "
            "currency_code_column. "
            "Omit currency_format when unknown."
        ),
        max_length=20,
    )
    symbol_position: Literal["prefix", "suffix"] = Field(
        "prefix",
        description="Whether to render the symbol before or after the value",
        validation_alias=AliasChoices("symbol_position", "symbolPosition"),
    )

    def to_form_data(self) -> dict[str, str]:
        return {"symbol": self.symbol, "symbolPosition": self.symbol_position}


LEGEND_POSITION_LITERAL = Literal["top", "bottom", "left", "right"]


class FilterConfig(UnknownFieldCheckMixin, OmittedMeansUnchanged):
    model_config = ConfigDict(extra="ignore", populate_by_name=True, loc_by_alias=False)

    column: str = Field(
        ...,
        min_length=1,
        max_length=255,
        validation_alias=AliasChoices("column", "col"),
    )
    clause: Literal["WHERE"] = Field(
        "WHERE",
        description=(
            "Query clause for this SIMPLE filter. Only WHERE is supported; "
            "SIMPLE HAVING cannot be represented without changing semantics."
        ),
    )
    op: Literal[
        "=",
        ">",
        "<",
        ">=",
        "<=",
        "!=",
        "LIKE",
        "ILIKE",
        "NOT LIKE",
        "IN",
        "NOT IN",
        "IS NULL",
        "IS NOT NULL",
    ] = Field(
        ...,
        description=(
            "LIKE/ILIKE use % wildcards. IN/NOT IN take a list. "
            "IS NULL/IS NOT NULL omit value."
        ),
        validation_alias=AliasChoices("op", "operator", "opr"),
    )
    value: str | int | float | bool | list[str | int | float | bool] | None = Field(
        None,
        description="For IN/NOT IN, provide a list. Omit for null operators.",
        validation_alias=AliasChoices("value", "val"),
    )

    @model_validator(mode="after")
    def validate_value(self) -> "FilterConfig":
        """Null checks have no comparator; every other operator requires one."""
        if self.op in {"IS NULL", "IS NOT NULL"}:
            if self.value is not None:
                raise ValueError(f"Filter operator {self.op!r} must not have 'value'.")
        elif self.value is None:
            raise ValueError(f"Filter operator {self.op!r} requires 'value'.")
        return self

    @field_validator("column", mode="before")
    @classmethod
    def sanitize_column(cls, v: object) -> object:
        """Sanitize filter column name to prevent injection attacks."""
        if isinstance(v, (bytes, bytearray)):
            v = v.decode()
        if not isinstance(v, str):
            return v
        return sanitize_user_input(
            v, "Filter column", max_length=255, check_sql_keywords=True
        )

    @field_validator("value")
    @classmethod
    def sanitize_value(
        cls, v: str | int | float | bool | list[str | int | float | bool]
    ) -> str | int | float | bool | list[str | int | float | bool]:
        """Sanitize filter value to prevent XSS and SQL injection attacks."""
        if isinstance(v, list):
            return [sanitize_filter_value(item, max_length=1000) for item in v]
        return sanitize_filter_value(v, max_length=1000)

    @model_validator(mode="after")
    def validate_value_type_matches_operator(self) -> FilterConfig:
        """Validate that value type matches the operator requirements."""
        if self.op in ("IN", "NOT IN"):
            if not isinstance(self.value, list):
                raise ValueError(
                    f"Operator '{self.op}' requires a list of values, "
                    f"got {type(self.value).__name__}"
                )
        elif isinstance(self.value, list):
            raise ValueError(
                f"Operator '{self.op}' requires a single value, not a list"
            )
        return self


class SortByConfig(UnknownFieldCheckMixin, OmittedMeansUnchanged):
    """Sort specification with explicit direction.

    Accepts either this object or a bare column-name string in `sort_by`
    lists. Bare strings default to descending, which matches the
    sort-by-metric "top N" pattern most commonly used for tables.
    """

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    column: str = Field(
        ...,
        min_length=1,
        max_length=255,
        validation_alias=AliasChoices("column", "col"),
        description="Column to sort by",
    )
    ascending: bool = Field(
        False,
        description="Sort ascending. Defaults to False (descending) to match "
        "the typical sort-by-metric top-N use case.",
    )
    saved_metric: bool | None = Field(
        None,
        description="Whether this sort target is a saved dataset metric",
    )


class GanttSortByConfig(UnknownFieldCheckMixin):
    """One physical-column ordering applied before Gantt rendering."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True, loc_by_alias=False)

    column: str = Field(
        ...,
        min_length=1,
        max_length=255,
        validation_alias=AliasChoices("column", "col"),
        description="Physical dataset column used to order Gantt tasks",
    )
    ascending: bool = Field(
        True,
        description="Sort this column ascending when true, descending when false",
    )

    @field_validator("column", mode="before")
    @classmethod
    def sanitize_column(cls, value: object) -> object:
        """Sanitize the order column like every other dimension name."""
        if isinstance(value, (bytes, bytearray)):
            value = value.decode()
        if not isinstance(value, str):
            return value
        return sanitize_user_input(
            value,
            "Gantt order column",
            max_length=255,
            check_sql_keywords=True,
        )


# Actual chart types
class PieChartConfig(BaseChartConfig):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    chart_type: Literal["pie"] = "pie"
    dimension: ColumnRef = Field(
        ...,
        description="Category column for slices",
        validation_alias=AliasChoices("dimension", "groupby"),
    )
    metric: ColumnRef = Field(
        ...,
        description="Value metric (use aggregate e.g. SUM, COUNT for ad-hoc, "
        "or set saved_metric=True for a saved dataset metric)",
    )
    donut: bool = False
    show_labels: bool = True
    label_type: Literal[
        "key",
        "value",
        "percent",
        "key_value",
        "key_percent",
        "key_value_percent",
        "value_percent",
    ] = "key_value_percent"
    sort_by_metric: bool = True
    show_legend: bool = True
    filters: list[FilterConfig] | None = Field(
        None,
        description="Structured filters (column/op/value). "
        "Do NOT use adhoc_filters or raw SQL expressions.",
    )
    row_limit: int = Field(100, description="Max slices", ge=1, le=10000)
    number_format: str = Field("SMART_NUMBER", max_length=50)
    date_format: str = Field(
        "smart_date",
        description="Date format for date dimension labels (e.g. 'smart_date', "
        "'%Y-%m-%d')",
        max_length=50,
    )
    currency_format: CurrencyFormat | None = Field(
        None,
        description="Currency symbol applied to the metric value",
    )
    color_scheme: str | None = Field(
        None,
        description=(
            "Superset color scheme ID (e.g. 'supersetColors', 'lyftColors', "
            "'googleCategory10c', 'd3Category10'). Defaults to 'supersetColors'."
        ),
        max_length=100,
    )
    legend_orientation: LEGEND_POSITION_LITERAL = Field(
        "top", description="Legend placement around the chart"
    )
    show_total: bool = Field(False, description="Show total in center")
    labels_outside: bool = True
    outer_radius: int = Field(70, description="Outer radius % (1-100)", ge=1, le=100)
    inner_radius: int = Field(
        30, description="Donut inner radius % (1-100)", ge=1, le=100
    )

    @model_validator(mode="after")
    def reject_sql_expression_on_dimensions(self) -> "PieChartConfig":
        """sql_expression and saved_metric are metric-only; reject on the dimension."""
        _reject_sql_expression_on_dimension(self.dimension, "dimension")
        if self.dimension and self.dimension.saved_metric:
            raise ValueError(
                "dimension cannot use saved_metric=True; "
                "saved metrics belong in the 'metric' field"
            )
        return self


def _adapt_native_single_metric_form_data(data: Any) -> Any:  # noqa: C901
    """Adapt bounded native single-metric controls before strict validation."""
    if not isinstance(data, dict):
        return data
    data = dict(data)

    # ``gauge`` is the public MCP discriminator; ``gauge_chart`` remains
    # the native frontend viz_type and is accepted only as an input alias.
    if data.get("chart_type") == "gauge_chart" or (
        "chart_type" not in data and data.get("viz_type") == "gauge_chart"
    ):
        data["chart_type"] = "gauge"
    data.pop("viz_type", None)

    # These identify the Explore/chart envelope, not visualization controls.
    for key in (
        "datasource",
        "datasource_id",
        "datasource_name",
        "datasource_type",
        "form_data_key",
        "slice_id",
        "slice_name",
        "url",
    ):
        data.pop(key, None)
    data.pop("_mcp_dashboard_time_filter_subject", None)

    metric = data.get("metric")
    if isinstance(metric, str):
        data["metric"] = {"name": metric, "saved_metric": True}
    elif isinstance(metric, dict) and metric.get("expressionType") in {
        "SIMPLE",
        "SQL",
    }:
        expression_type = metric.get("expressionType")
        if expression_type == "SQL":
            data["metric"] = {
                "sql_expression": metric.get("sqlExpression"),
                "label": metric.get("label"),
            }
        else:
            if not isinstance(metric.get("aggregate"), str):
                raise ValueError("Native SIMPLE metrics require an aggregate")
            column = metric.get("column")
            column_name = (
                column.get("column_name") or column.get("columnName")
                if isinstance(column, dict)
                else None
            )
            data["metric"] = {
                "name": column_name,
                "aggregate": metric.get("aggregate"),
                "label": metric.get("label"),
            }

    groupby = data.get("groupby")
    if isinstance(groupby, str):
        groupby = [groupby]
    if isinstance(groupby, list):
        data["groupby"] = [
            {"name": value} if isinstance(value, str) else value for value in groupby
        ]

    if isinstance(data.get("time_range"), str):
        data["time_range"] = validate_time_range(data["time_range"]) or None

    # Supported native SIMPLE filters are represented by FilterConfig.
    # SQL adhoc filters remain intentionally unsupported on the typed MCP
    # surface. TEMPORAL_RANGE is represented by time_range/granularity.
    if "adhoc_filters" in data:
        if "filters" in data:
            raise ValueError("Use either filters or adhoc_filters, not both")
        native_filters = data.pop("adhoc_filters")
        if not isinstance(native_filters, list):
            raise ValueError("adhoc_filters must be a list")
        filters: list[dict[str, Any]] = []
        for index, filter_ in enumerate(native_filters):
            if not isinstance(filter_, dict):
                raise ValueError(f"adhoc_filters[{index}] must be an object")
            if filter_.get("expressionType") not in (None, "SIMPLE"):
                raise ValueError(
                    f"adhoc_filters[{index}] must use expressionType='SIMPLE'"
                )
            if str(filter_.get("clause", "WHERE")).upper() != "WHERE":
                raise ValueError(f"adhoc_filters[{index}] must use clause='WHERE'")
            operator = filter_.get("operator") or filter_.get("op")
            subject = filter_.get("subject") or filter_.get("col")
            comparator = filter_.get("comparator", filter_.get("val"))
            if operator == "TEMPORAL_RANGE":
                if not isinstance(subject, str) or not subject:
                    raise ValueError(f"adhoc_filters[{index}] has no temporal subject")
                if not isinstance(comparator, str):
                    raise ValueError(
                        f"adhoc_filters[{index}] requires a temporal comparator"
                    )
                comparator = validate_time_range(comparator) or NO_TIME_RANGE
                if comparator == NO_TIME_RANGE:
                    if data.get("temporal_column") not in (None, subject):
                        raise ValueError(
                            f"adhoc_filters[{index}] conflicts with another "
                            "dashboard temporal binding"
                        )
                    data["temporal_column"] = subject
                    continue
                if (
                    data.get("granularity_sqla") not in (None, subject)
                    and data.get("time_range") != NO_TIME_RANGE
                ) or data.get("time_range") not in (
                    None,
                    NO_TIME_RANGE,
                    comparator,
                ):
                    raise ValueError(
                        f"adhoc_filters[{index}] conflicts with another temporal "
                        "range; multiple distinct temporal ranges are not supported"
                    )
                data["granularity_sqla"] = subject
                data["time_range"] = comparator
                continue
            if operator == "==":
                operator = "="
            if operator not in get_args(FilterConfig.model_fields["op"].annotation):
                raise ValueError(
                    f"adhoc_filters[{index}] uses unsupported operator {operator!r}"
                )
            filters.append({"column": subject, "op": operator, "value": comparator})
        data["filters"] = filters
    return data


class GaugeChartConfig(BaseChartConfig):
    """Config for gauge charts (viz_type ``gauge_chart``).

    Matches the frontend Gauge buildQuery contract: a single ``metric`` whose
    value the dial displays, plus an optional multi ``groupby`` — with no
    groupby the dial has one pointer; with a groupby it has one pointer per row
    (capped at the frontend's 10). ``min_val``/``max_val`` fix the dial scale
    (both default to auto).
    """

    model_config = ConfigDict(
        extra="ignore", populate_by_name=True, allow_inf_nan=False
    )

    chart_type: Literal["gauge"] = "gauge"
    metric: ColumnRef = Field(
        ...,
        description="Value metric the dial displays (use aggregate e.g. AVG, "
        "SUM for ad-hoc, or set saved_metric=True for a saved dataset metric)",
    )
    groupby: list[ColumnRef] | None = Field(
        None,
        description="Optional category columns; each row adds a pointer to the dial. "
        "Omit for a single-value gauge.",
    )
    sort_by_metric: bool = Field(
        True,
        description="Order the pointers by the metric descending, so a row_limit "
        "keeps the top-N pointers deterministically rather than an arbitrary set",
    )
    row_limit: int = Field(10, description="Max pointers", ge=1, le=10)
    min_val: float | None = Field(
        None, description="Minimum value of the dial scale (default: auto)"
    )
    max_val: float | None = Field(
        None, description="Maximum value of the dial scale (default: auto)"
    )
    filters: list[FilterConfig] | None = Field(
        None,
        description="Structured filters (column/op/value). "
        "Do NOT use adhoc_filters or raw SQL expressions.",
    )
    color_scheme: str | None = Field(
        None,
        description=(
            "Superset color scheme ID (e.g. 'supersetColors', 'lyftColors', "
            "'googleCategory10c', 'd3Category10'). Defaults to 'supersetColors'."
        ),
        max_length=100,
    )
    font_size: int = Field(15, description="Gauge text size", ge=10, le=20)
    number_format: str = Field(
        "SMART_NUMBER", description="D3 number format", max_length=50
    )
    currency_format: CurrencyFormat | None = Field(
        None, description="Currency symbol applied to the gauge value"
    )
    value_formatter: str = Field(
        "{value}",
        description="Value template; {value} is replaced with the formatted metric",
        max_length=200,
    )
    start_angle: float = Field(225, description="Gauge start angle in degrees")
    end_angle: float = Field(-45, description="Gauge end angle in degrees")
    show_pointer: bool = Field(True, description="Show the gauge pointer")
    animation: bool = Field(True, description="Animate gauge value changes")
    show_axis_tick: bool = Field(False, description="Show minor axis ticks")
    show_split_line: bool = Field(False, description="Show axis split lines")
    split_number: int = Field(10, description="Number of axis segments", ge=3, le=30)
    show_progress: bool = Field(True, description="Show the progress arc")
    overlap: bool = Field(
        True, description="Overlap progress arcs when multiple groups are present"
    )
    round_cap: bool = Field(False, description="Use rounded progress-arc caps")
    intervals: str = Field(
        "",
        description="Comma-separated interval upper bounds",
        max_length=1000,
    )
    interval_color_indices: str = Field(
        "",
        description="Comma-separated 1-based color indices for intervals",
        max_length=1000,
    )
    time_range: str | None = Field(
        None,
        description="Optional Superset time range applied to the gauge query",
        max_length=1000,
    )
    granularity_sqla: str | None = Field(
        None,
        description="Temporal column associated with time_range in native form_data",
        min_length=1,
        max_length=255,
    )

    @model_validator(mode="before")
    @classmethod
    def adapt_native_form_data(cls, data: Any) -> Any:
        """Accept bounded native form data without weakening typed validation."""
        return _adapt_native_single_metric_form_data(data)

    @field_validator("time_range")
    @classmethod
    def validate_gauge_time_range(cls, value: str | None) -> str | None:
        """Validate time ranges with the shared MCP parser contract."""
        return validate_time_range(value)

    @model_validator(mode="after")
    def reject_metric_style_groupby(self) -> "GaugeChartConfig":
        """Require one numeric metric role and unique dimension roles."""
        _require_metric_role(self.metric, "metric")
        seen: set[str] = set()
        for i, col in enumerate(self.groupby or []):
            _reject_sql_expression_on_dimension(col, f"groupby[{i}]")
            if col.is_metric:
                raise ValueError(
                    f"groupby[{i}] must be a plain column, not a metric; drop "
                    "'aggregate'/'saved_metric' (metrics belong in the 'metric' "
                    "field)"
                )
            if col.name is None:
                raise ValueError(f"groupby[{i}] requires a column name")
            normalized_name = col.name.casefold()
            if normalized_name in seen:
                raise ValueError(
                    f"groupby[{i}] duplicates the dimension role '{col.name}'"
                )
            seen.add(normalized_name)
        return self

    @model_validator(mode="after")
    def reject_inverted_bounds(self) -> "GaugeChartConfig":
        """A min at or above max produces an inverted/degenerate dial scale."""
        if (
            self.min_val is not None
            and self.max_val is not None
            and self.min_val >= self.max_val
        ):
            raise ValueError(
                f"min_val ({self.min_val}) must be less than max_val ({self.max_val})"
            )
        return self

    @model_validator(mode="after")
    def validate_intervals(self) -> "GaugeChartConfig":
        """Keep interval bounds finite, ordered, and aligned with color picks."""

        def parse_numbers(value: str, field_name: str) -> list[float]:
            if not value.strip():
                return []
            try:
                parsed = [float(part.strip()) for part in value.split(",")]
            except ValueError as ex:
                raise ValueError(
                    f"{field_name} must be a comma-separated list of numbers"
                ) from ex
            if not all(math.isfinite(number) for number in parsed):
                raise ValueError(f"{field_name} values must be finite")
            return parsed

        bounds = parse_numbers(self.intervals, "intervals")
        color_indices = parse_numbers(
            self.interval_color_indices, "interval_color_indices"
        )
        if any(not number.is_integer() or number < 1 for number in color_indices):
            raise ValueError("interval_color_indices must contain positive integers")
        if color_indices and len(color_indices) != len(bounds):
            raise ValueError(
                "interval_color_indices must have the same length as intervals"
            )
        if any(left >= right for left, right in zip(bounds, bounds[1:], strict=False)):
            raise ValueError("intervals must be strictly increasing")
        if self.min_val is not None and any(bound <= self.min_val for bound in bounds):
            raise ValueError("intervals must be greater than min_val")
        if self.max_val is not None and any(bound > self.max_val for bound in bounds):
            raise ValueError("intervals must not exceed max_val")
        return self


class TreemapChartUpdateConfig(BaseChartConfig):
    """Config for treemap charts (viz_type ``treemap_v2``).

    Matches the frontend Treemap buildQuery contract: one ``metric`` sizing
    the tiles plus an ordered ``groupby`` hierarchy — the first column is the
    outermost level and each subsequent column nests inside it. When
    ``sort_by_metric`` is set, tiles are ordered by the metric descending.
    """

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    # Required even though every other field is optional: this partial model
    # sits beside the discriminated ``ChartConfig`` union in the update
    # requests. With a defaulted discriminator any config that failed the
    # discriminated branch — including one that simply omitted
    # ``chart_type`` — would fall through to this model and silently rewrite
    # an existing chart of another type into a Treemap.
    chart_type: Literal["treemap_v2"] = Field(
        ...,
        description="Chart type discriminator; must be 'treemap_v2'",
    )
    groupby: list[ColumnRef] | None = Field(
        None,
        min_length=1,
        max_length=20,
        description="Ordered category columns forming the treemap hierarchy "
        "(first = outermost level; order defines nesting)",
    )
    metric: ColumnRef | None = Field(
        None,
        description="Value metric sizing the tiles (use aggregate e.g. SUM, "
        "COUNT for ad-hoc, or set saved_metric=True for a saved dataset metric)",
    )
    sort_by_metric: bool = Field(
        True,
        description="Order tiles by the metric descending (frontend default)",
    )
    row_limit: int = Field(100, description="Max rows queried", ge=1, le=10000)
    filters: list[FilterConfig] | None = Field(
        None,
        description="Structured filters (column/op/value). "
        "Do NOT use adhoc_filters or raw SQL expressions.",
    )
    color_scheme: str | None = Field(
        None,
        description=(
            "Superset color scheme ID (e.g. 'supersetColors', 'lyftColors', "
            "'googleCategory10c', 'd3Category10'). Defaults to 'supersetColors'."
        ),
        max_length=100,
    )

    show_labels: bool = True
    show_upper_labels: bool = True
    label_type: Literal["key", "Key", "value", "key_value"] = "key_value"
    label_position: Literal[
        "top",
        "left",
        "right",
        "bottom",
        "inside",
        "insideLeft",
        "insideRight",
        "insideTop",
        "insideBottom",
        "insideTopLeft",
        "insideBottomLeft",
        "insideTopRight",
        "insideBottomRight",
    ] = "insideTopLeft"
    number_format: str = Field("SMART_NUMBER", max_length=100)
    date_format: str = Field("smart_date", max_length=100)
    currency_format: CurrencyFormat | None = None
    time_range: str | None = Field(None, max_length=1000)
    granularity_sqla: str | None = Field(None, min_length=1, max_length=255)
    template_params: str | None = Field(None, max_length=10000)

    @model_validator(mode="before")
    @classmethod
    def adapt_native_form_data(cls, data: Any) -> Any:
        """Accept native hierarchy and saved, SIMPLE, and SQL metric inputs."""
        return _adapt_native_single_metric_form_data(data)

    @field_validator("time_range")
    @classmethod
    def validate_treemap_time_range(cls, value: str | None) -> str | None:
        """Validate time ranges using the shared parser."""
        return validate_time_range(value)

    @model_validator(mode="after")
    def reject_metric_style_groupby(self) -> "TreemapChartUpdateConfig":
        """groupby entries are hierarchy dimensions, not metrics."""
        names = [col.name for col in self.groupby or []]
        if len(set(names)) != len(names):
            raise ValueError("groupby must contain unique hierarchy columns")
        metric_label = (self.metric.label or self.metric.name) if self.metric else None
        if (
            self.metric
            and metric_label in names
            and (self.metric.label or self.metric.saved_metric)
        ):
            raise ValueError(
                "metric output label must not collide with hierarchy columns"
            )
        for i, col in enumerate(self.groupby or []):
            _reject_sql_expression_on_dimension(col, f"groupby[{i}]")
            if col.is_metric:
                raise ValueError(
                    f"groupby[{i}] must be a plain column, not a metric; drop "
                    "'aggregate'/'saved_metric' (metrics belong in the 'metric' "
                    "field)"
                )
        return self


class SunburstStandardizedControls(UnknownFieldCheckMixin):
    """Bounded shared controls retained by Explore across viz changes."""

    model_config = ConfigDict(extra="ignore")

    metrics: list[JsonValue] = Field(default_factory=list)
    columns: list[JsonValue] = Field(default_factory=list)


class SunburstStandardizedFormData(UnknownFieldCheckMixin):
    """Validated shape of Explore's cross-plugin UI memory."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    controls: SunburstStandardizedControls
    memorized_form_data: list[tuple[str, dict[str, JsonValue]]] = Field(
        default_factory=list,
        validation_alias=AliasChoices("memorized_form_data", "memorizedFormData"),
        serialization_alias="memorizedFormData",
    )


_NATIVE_COLUMN_META_MAX_DEPTH = 8
_NATIVE_COLUMN_META_MAX_CONTAINER_ITEMS = 128
_NATIVE_COLUMN_META_MAX_TOTAL_VALUES = 512
_NATIVE_COLUMN_META_MAX_KEY_BYTES = 1_024
_NATIVE_COLUMN_META_MAX_STRING_BYTES = 16 * 1_024
_NATIVE_COLUMN_META_MAX_TOTAL_STRING_BYTES = 64 * 1_024
_NATIVE_COLUMN_META_MAX_INT_BITS = 64
_NATIVE_METRIC_ALLOWED_KEYS = frozenset(
    {
        "aggregate",
        "column",
        "datasourceWarning",
        "expressionType",
        "hasCustomLabel",
        "label",
        "optionName",
        "sqlExpression",
    }
)
_NATIVE_METRIC_EXPRESSION_TYPES = frozenset({"SIMPLE", "SQL"})
_NATIVE_METRIC_DISCRIMINATOR_KEYS = frozenset(
    {
        "column",
        "datasourceWarning",
        "hasCustomLabel",
        "optionName",
        "sqlExpression",
    }
)
_NATIVE_METRIC_MISSING = object()
_NATIVE_METRIC_INPUT_KEYS = frozenset(
    {"metric", "metrics", "secondary_metric", "secondaryMetric"}
)
_NATIVE_METRIC_INVALID_VALUE = b"invalid native metric value"
_NATIVE_METRIC_INVALID_KEY = "__invalid_native_metric_key__"
_NATIVE_METRIC_SANITIZE_MAX_DEPTH = 16
_NATIVE_METRIC_SANITIZE_MAX_VALUES = 1_024
_NATIVE_METRIC_ERROR_STRING_LENGTH = 128


def _native_column_meta_string_bytes(value: str, *, key: bool = False) -> int:
    """Return exact UTF-8 size for a trusted built-in string."""
    kind = "key" if key else "string"
    try:
        size = len(str.encode(value, "utf-8"))
    except UnicodeEncodeError as ex:
        raise ValueError(
            f"Sunburst native metric column metadata {kind} is invalid"
        ) from ex
    limit = (
        _NATIVE_COLUMN_META_MAX_KEY_BYTES
        if key
        else _NATIVE_COLUMN_META_MAX_STRING_BYTES
    )
    if size > limit:
        raise ValueError(f"Sunburst native metric column metadata {kind} is too long")
    return size


def _sanitize_native_metric_dict(
    value: dict[Any, Any],
    depth: int,
    remaining: list[int],
    ancestors: set[int],
) -> tuple[Any, bool]:
    """Project one exact dictionary through built-in operations only."""
    value_id = id(value)
    if value_id in ancestors:
        return _NATIVE_METRIC_INVALID_VALUE, True
    if dict.__len__(value) > _NATIVE_COLUMN_META_MAX_CONTAINER_ITEMS:
        return {
            f"invalid_{index}": _NATIVE_METRIC_INVALID_VALUE
            for index in range(_NATIVE_COLUMN_META_MAX_CONTAINER_ITEMS + 1)
        }, True

    ancestors.add(value_id)
    projected: dict[str, Any] = {}
    requires_rejection = False
    for key, item in dict.items(value):
        if type(key) is not str:
            projected[_NATIVE_METRIC_INVALID_KEY] = _NATIVE_METRIC_INVALID_VALUE
            requires_rejection = True
            continue
        try:
            key_size = len(str.encode(key, "utf-8"))
        except UnicodeEncodeError:
            key_size = _NATIVE_COLUMN_META_MAX_KEY_BYTES + 1
        if (
            str.__len__(key) > _NATIVE_COLUMN_META_MAX_KEY_BYTES
            or key_size > _NATIVE_COLUMN_META_MAX_KEY_BYTES
        ):
            projected["x" * (_NATIVE_COLUMN_META_MAX_KEY_BYTES + 1)] = (
                _NATIVE_METRIC_INVALID_VALUE
            )
            requires_rejection = True
            continue
        projected_item, item_requires_rejection = _sanitize_native_metric_value(
            item,
            depth=depth + 1,
            remaining=remaining,
            ancestors=ancestors,
        )
        projected[key] = projected_item
        requires_rejection = requires_rejection or item_requires_rejection
    ancestors.remove(value_id)
    return projected, requires_rejection


def _sanitize_native_metric_list(
    value: list[Any],
    depth: int,
    remaining: list[int],
    ancestors: set[int],
) -> tuple[Any, bool]:
    """Project one exact list through built-in operations only."""
    value_id = id(value)
    if value_id in ancestors:
        return _NATIVE_METRIC_INVALID_VALUE, True
    if list.__len__(value) > _NATIVE_COLUMN_META_MAX_CONTAINER_ITEMS:
        return [_NATIVE_METRIC_INVALID_VALUE] * (
            _NATIVE_COLUMN_META_MAX_CONTAINER_ITEMS + 1
        ), True

    ancestors.add(value_id)
    projected_items: list[Any] = []
    requires_rejection = False
    for index in range(list.__len__(value)):
        projected_item, item_requires_rejection = _sanitize_native_metric_value(
            list.__getitem__(value, index),
            depth=depth + 1,
            remaining=remaining,
            ancestors=ancestors,
        )
        projected_items.append(projected_item)
        requires_rejection = requires_rejection or item_requires_rejection
    ancestors.remove(value_id)
    return projected_items, requires_rejection


def _sanitize_native_metric_scalar(value: Any) -> tuple[Any, bool] | None:
    """Project an exact scalar, or signal that ``value`` is a container."""
    value_type = type(value)
    if value_type is str:
        try:
            encoded_size = len(str.encode(value, "utf-8"))
        except UnicodeEncodeError:
            return _NATIVE_METRIC_INVALID_VALUE, True
        if (
            str.__len__(value) > _NATIVE_COLUMN_META_MAX_STRING_BYTES
            or encoded_size > _NATIVE_COLUMN_META_MAX_STRING_BYTES * 4
        ):
            return "x" * (_NATIVE_COLUMN_META_MAX_STRING_BYTES + 1), True
        return (
            str.__getitem__(value, slice(0, _NATIVE_METRIC_ERROR_STRING_LENGTH)),
            False,
        )
    if value_type is int and int.bit_length(value) > _NATIVE_COLUMN_META_MAX_INT_BITS:
        return 1 << (_NATIVE_COLUMN_META_MAX_INT_BITS + 1), True
    if value_type in (int, float, bool, type(None), ColumnRef):
        return value, False
    return None


def _sanitize_native_metric_value(
    value: Any,
    *,
    depth: int = 0,
    remaining: list[int] | None = None,
    ancestors: set[int] | None = None,
) -> tuple[Any, bool]:
    """Build a bounded exact-type projection without dispatching object hooks."""
    if remaining is None:
        remaining = [_NATIVE_METRIC_SANITIZE_MAX_VALUES]
    if ancestors is None:
        ancestors = set()
    remaining[0] -= 1
    if remaining[0] < 0 or depth > _NATIVE_METRIC_SANITIZE_MAX_DEPTH:
        return _NATIVE_METRIC_INVALID_VALUE, True

    if (scalar := _sanitize_native_metric_scalar(value)) is not None:
        return scalar
    value_type = type(value)
    if value_type is dict:
        return _sanitize_native_metric_dict(value, depth, remaining, ancestors)
    if value_type is list:
        return _sanitize_native_metric_list(value, depth, remaining, ancestors)
    return _NATIVE_METRIC_INVALID_VALUE, True


def _metric_paths_in_dict_require_safe_rejection(
    value: dict[Any, Any], depth: int, remaining: list[int], seen: set[int]
) -> bool:
    """Inspect metric-bearing paths of one exact dictionary."""
    value_id = id(value)
    if value_id in seen:
        return False
    seen.add(value_id)
    for key, nested in dict.items(value):
        if type(key) is not str:
            return True
        if key in _NATIVE_METRIC_INPUT_KEYS:
            if _sanitize_native_metric_value(nested)[1]:
                return True
        elif _native_metric_paths_require_safe_rejection(
            nested, depth=depth + 1, remaining=remaining, seen=seen
        ):
            return True
    return False


def _metric_paths_in_list_require_safe_rejection(
    value: list[Any], depth: int, remaining: list[int], seen: set[int]
) -> bool:
    """Inspect metric-bearing paths of one exact list."""
    value_id = id(value)
    if value_id in seen:
        return False
    seen.add(value_id)
    return any(
        _native_metric_paths_require_safe_rejection(
            list.__getitem__(value, index),
            depth=depth + 1,
            remaining=remaining,
            seen=seen,
        )
        for index in range(list.__len__(value))
    )


def _native_metric_paths_require_safe_rejection(
    value: Any,
    *,
    depth: int = 0,
    remaining: list[int] | None = None,
    seen: set[int] | None = None,
) -> bool:
    """Find unsafe metric subtrees without consuming non-exact containers."""
    if remaining is None:
        remaining = [_NATIVE_METRIC_SANITIZE_MAX_VALUES]
    if seen is None:
        seen = set()
    remaining[0] -= 1
    if remaining[0] < 0 or depth > _NATIVE_METRIC_SANITIZE_MAX_DEPTH:
        return False
    if type(value) is dict:
        return _metric_paths_in_dict_require_safe_rejection(
            value, depth, remaining, seen
        )
    if type(value) is list:
        return _metric_paths_in_list_require_safe_rejection(
            value, depth, remaining, seen
        )
    return False


def _replace_exact_dict_contents(
    value: dict[Any, Any], replacement: dict[str, Any]
) -> None:
    """Replace exact-dict input through built-in operations only."""
    dict.clear(value)
    for key, item in dict.items(replacement):
        dict.__setitem__(value, key, item)


def _sanitize_rejected_native_metric_config(
    data: dict[str, Any], original_data: dict[str, Any] | None
) -> dict[str, Any]:
    """Project a rejected config and replace Pydantic's retained input."""
    projected, _ = _sanitize_native_metric_value(data)
    if type(projected) is not dict:
        projected = {_NATIVE_METRIC_INVALID_KEY: _NATIVE_METRIC_INVALID_VALUE}
    if original_data is not None:
        _replace_exact_dict_contents(original_data, projected)
    return projected


def _validate_native_metric_string(
    value: Any, field: str, max_length: int
) -> str | None:
    """Validate one optional exact string in the closed native metric wrapper."""
    if value is None:
        return None
    if type(value) is not str:
        raise ValueError(f"Sunburst native metric {field} must be a string")
    try:
        encoded_size = len(str.encode(value, "utf-8"))
    except UnicodeEncodeError as ex:
        raise ValueError(f"Sunburst native metric {field} is invalid") from ex
    if str.__len__(value) > max_length or encoded_size > max_length * 4:
        raise ValueError(f"Sunburst native metric {field} is too long")
    return value


def _inspect_native_metric_expression_type(value: Any) -> tuple[object, bool]:
    """Inspect an exact wrapper without hashing or comparing hostile objects."""
    if type(value) is not dict:
        return _NATIVE_METRIC_MISSING, False
    if dict.__len__(value) > len(_NATIVE_METRIC_ALLOWED_KEYS):
        raise ValueError("Sunburst native metric has too many fields")
    expression_type: object = _NATIVE_METRIC_MISSING
    has_native_discriminator = False
    for key, item in dict.items(value):
        if type(key) is not str:
            raise ValueError("Sunburst native metric keys must be strings")
        _validate_native_metric_string(key, "field name", 255)
        if key in _NATIVE_METRIC_DISCRIMINATOR_KEYS:
            has_native_discriminator = True
        if key == "expressionType":
            if type(item) is not str:
                raise ValueError(
                    "Sunburst native metric expressionType must be a string"
                )
            if item not in _NATIVE_METRIC_EXPRESSION_TYPES:
                raise ValueError(
                    "Sunburst native metric expressionType must be SIMPLE or SQL"
                )
            expression_type = item
    return expression_type, has_native_discriminator


def _validate_native_metric_column_value(value: Any) -> None:
    """Validate a wrapper column without dispatching container or scalar hooks."""
    if type(value) is str:
        _validate_native_metric_string(value, "column", 255)
    elif type(value) is dict:
        _validate_bounded_native_column_meta(value)
    elif value is not None:
        raise ValueError("Sunburst native metric column must be a string or object")


def _validate_native_metric_item(key: str, item: Any) -> object:
    """Validate one value after its wrapper key is known to be an exact string."""
    if key == "expressionType":
        if type(item) is not str:
            raise ValueError("Sunburst native metric expressionType must be a string")
        _validate_native_metric_string(item, "expressionType", 10)
        return item
    if key in ("label", "optionName"):
        _validate_native_metric_string(item, key, 500)
    elif key == "sqlExpression":
        _validate_native_metric_string(item, key, 2_000)
    elif key == "aggregate":
        _validate_native_metric_string(item, key, 32)
    elif key in ("datasourceWarning", "hasCustomLabel"):
        if item is not None and type(item) is not bool:
            raise ValueError(f"Sunburst native metric {key} must be a boolean")
    elif key == "column":
        _validate_native_metric_column_value(item)
    return _NATIVE_METRIC_MISSING


def _validate_native_metric_wrapper(value: Any) -> dict[str, Any]:
    """Validate and copy the closed native metric wrapper without calling hooks."""
    if type(value) is not dict:
        raise ValueError("Sunburst native metric must be a string or object")
    if dict.__len__(value) > len(_NATIVE_METRIC_ALLOWED_KEYS):
        raise ValueError("Sunburst native metric has too many fields")

    validated: dict[str, Any] = {}
    expression_type: object = _NATIVE_METRIC_MISSING
    for key, item in dict.items(value):
        if type(key) is not str:
            raise ValueError("Sunburst native metric keys must be strings")
        _validate_native_metric_string(key, "field name", 255)
        if key not in _NATIVE_METRIC_ALLOWED_KEYS:
            raise ValueError(f"Unknown Sunburst native metric field: {key}")
        item_expression_type = _validate_native_metric_item(key, item)
        if item_expression_type is not _NATIVE_METRIC_MISSING:
            expression_type = item_expression_type
        validated[key] = item

    if expression_type is _NATIVE_METRIC_MISSING:
        raise ValueError("Sunburst native metric requires expressionType")
    if expression_type not in _NATIVE_METRIC_EXPRESSION_TYPES:
        raise ValueError("Sunburst native metric expressionType must be SIMPLE or SQL")
    return validated


def _validate_non_dict_native_metric(value: Any) -> ColumnRef:
    """Accept an existing model while rejecting hook-bearing dict subclasses."""
    if type(value) is ColumnRef:
        return value
    raise ValueError("Sunburst native metric must be a string or object")


def _native_column_meta_dict_children(
    value: dict[Any, Any], depth: int
) -> tuple[list[tuple[Any, int]], int]:
    """Read exact-dict children while validating bounded primitive keys."""
    if dict.__len__(value) > _NATIVE_COLUMN_META_MAX_CONTAINER_ITEMS:
        raise ValueError("Sunburst native metric column metadata object is too large")
    children: list[tuple[Any, int]] = []
    string_bytes = 0
    for key, nested in dict.items(value):
        if type(key) is not str:
            raise ValueError(
                "Sunburst native metric column metadata keys must be strings"
            )
        string_bytes += _native_column_meta_string_bytes(key, key=True)
        children.append((nested, depth + 1))
    return children, string_bytes


def _native_column_meta_list_children(
    value: list[Any], depth: int
) -> list[tuple[Any, int]]:
    """Read exact-list children without dispatching subclass hooks."""
    if list.__len__(value) > _NATIVE_COLUMN_META_MAX_CONTAINER_ITEMS:
        raise ValueError("Sunburst native metric column metadata array is too large")
    return [
        (list.__getitem__(value, index), depth + 1)
        for index in range(list.__len__(value))
    ]


def _validate_native_column_meta_scalar(value: Any) -> int:
    """Validate one exact JSON scalar and return its string-byte contribution."""
    value_type = type(value)
    if value_type is str:
        return _native_column_meta_string_bytes(value)
    if value_type is int:
        if int.bit_length(value) > _NATIVE_COLUMN_META_MAX_INT_BITS:
            raise ValueError(
                "Sunburst native metric column metadata integer is too large"
            )
        return 0
    if value_type is float:
        if not math.isfinite(value):
            raise ValueError(
                "Sunburst native metric column metadata number must be finite"
            )
        return 0
    if value_type not in (bool, type(None)):
        raise ValueError(
            "Sunburst native metric column metadata contains an invalid value"
        )
    return 0


def _validate_bounded_native_column_meta(value: Any) -> Any:
    """Validate an extensible frontend ColumnMeta object without invoking hooks."""
    if type(value) is not dict:
        raise ValueError("Sunburst native metric column must be an object")

    total_values = 0
    total_string_bytes = 0
    stack: list[tuple[Any, int]] = [(value, 0)]
    while stack:
        item, depth = stack.pop()
        total_values += 1
        if total_values > _NATIVE_COLUMN_META_MAX_TOTAL_VALUES:
            raise ValueError("Sunburst native metric column metadata is too large")
        if depth > _NATIVE_COLUMN_META_MAX_DEPTH:
            raise ValueError(
                "Sunburst native metric column metadata is too deeply nested"
            )

        item_type = type(item)
        if item_type is dict:
            children, key_bytes = _native_column_meta_dict_children(item, depth)
            total_string_bytes += key_bytes
            stack.extend(children)
        elif item_type is list:
            stack.extend(_native_column_meta_list_children(item, depth))
        else:
            total_string_bytes += _validate_native_column_meta_scalar(item)

        if total_string_bytes > _NATIVE_COLUMN_META_MAX_TOTAL_STRING_BYTES:
            raise ValueError("Sunburst native metric column metadata is too large")
    return value


class SunburstNativeMetricColumn(BaseModel):
    """Owned projection of the frontend's intentionally extensible ColumnMeta."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    column_name: StrictStr = Field(
        ...,
        min_length=1,
        max_length=255,
        validation_alias=AliasChoices("column_name", "columnName"),
    )
    type: StrictStr | None = Field(None, max_length=255)

    @model_validator(mode="before")
    @classmethod
    def validate_bounded_column_meta(cls, value: Any) -> Any:
        """Bound the full open object before projecting the fields we own."""
        projected, requires_safe_rejection = _sanitize_native_metric_value(value)
        if requires_safe_rejection:
            if type(value) is dict:
                if type(projected) is not dict:
                    projected = {
                        _NATIVE_METRIC_INVALID_KEY: _NATIVE_METRIC_INVALID_VALUE
                    }
                _replace_exact_dict_contents(value, projected)
                value = projected
            else:
                # Let Pydantic reject the safe scalar so the original subclass
                # is not retained as the input of an in-validator exception.
                return projected
        value = _validate_bounded_native_column_meta(value)
        snake_name = dict.get(value, "column_name", _NATIVE_METRIC_MISSING)
        camel_name = dict.get(value, "columnName", _NATIVE_METRIC_MISSING)
        if (
            snake_name is not _NATIVE_METRIC_MISSING
            and camel_name is not _NATIVE_METRIC_MISSING
        ):
            if type(snake_name) is not str or type(camel_name) is not str:
                raise ValueError(
                    "column_name and columnName must both be exact strings"
                )
            if snake_name != camel_name:
                raise ValueError(
                    "column_name and columnName must match when both are provided"
                )
        return value


class XYNativeMetricColumn(UnknownFieldCheckMixin):
    """Closed legacy ColumnMeta projection retained for native XY axes."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    column_name: StrictStr = Field(
        ...,
        min_length=1,
        max_length=255,
        validation_alias=AliasChoices("column_name", "columnName"),
    )
    id: StrictInt | None = Field(None, ge=0)
    type: StrictStr | None = Field(None, max_length=255)
    type_generic: StrictInt | None = Field(None, ge=0, le=10)
    groupby: StrictBool | None = None
    is_dttm: StrictBool | None = None
    filterable: StrictBool | None = None
    verbose_name: StrictStr | None = Field(None, max_length=500)
    description: StrictStr | None = Field(None, max_length=2000)
    expression: StrictStr | None = Field(None, max_length=2000)
    database_expression: StrictStr | None = Field(None, max_length=2000)
    python_date_format: StrictStr | None = Field(None, max_length=255)
    option_name: StrictStr | None = Field(
        None,
        max_length=500,
        validation_alias=AliasChoices("option_name", "optionName"),
    )
    filter_by: StrictStr | None = Field(
        None,
        max_length=255,
        validation_alias=AliasChoices("filter_by", "filterBy"),
    )
    value: StrictStr | None = Field(None, max_length=500)
    advanced_data_type: StrictStr | None = Field(None, max_length=255)
    uuid: StrictStr | None = Field(None, max_length=64)


class SunburstLegacySavedFields(BaseModel):
    """Known obsolete controls tolerated only while reading saved Sunbursts."""

    model_config = ConfigDict(extra="forbid")

    country_fieldtype: StrictStr | None = Field(None, max_length=255)
    entity: StrictStr | None = Field(None, max_length=255)
    granularity: StrictStr | None = Field(None, max_length=255)
    limit: StrictInt | StrictStr | None = None
    markup_type: Literal["markdown", "html"] | None = None
    show_bubbles: StrictBool | None = None

    @field_validator("limit")
    @classmethod
    def validate_legacy_limit(cls, value: int | str | None) -> int | str | None:
        """Bound the ignored legacy row limit and reject non-numeric strings."""
        if value is None:
            return None
        if isinstance(value, str):
            if not value.isascii() or not value.isdigit():
                raise ValueError("legacy Sunburst limit must be an integer")
            numeric_value = int(value)
        else:
            numeric_value = value
        if not 1 <= numeric_value <= 50000:
            raise ValueError("legacy Sunburst limit must be between 1 and 50000")
        return value


_NATIVE_FORM_DATA_MARKER = "_mcp_native_form_data"
# Provenance key the MCP mapper writes for its generated dashboard time binding.
MCP_DASHBOARD_TIME_FILTER_SUBJECT = "_mcp_dashboard_time_filter_subject"
_SUNBURST_IGNORED_LEGACY_FIELDS = frozenset(
    {
        "country_fieldtype",
        "entity",
        "granularity",
        "limit",
        "markup_type",
        "show_bubbles",
    }
)


class SunburstChartConfig(BaseChartConfig):
    """Config for the ECharts Sunburst plugin (viz_type ``sunburst_v2``)."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    chart_type: Literal["sunburst"] = "sunburst"
    viz_type: Literal["sunburst_v2"] = Field(
        "sunburst_v2",
        description="Exact Superset frontend visualization tag",
    )
    hierarchy: list[ColumnRef] = Field(
        ...,
        min_length=1,
        description=(
            "Hierarchy dimensions in ring order, from the innermost/root level "
            "to the outermost/leaf level"
        ),
        validation_alias=AliasChoices("hierarchy", "columns", "groupby"),
    )
    metric: ColumnRef = Field(
        ...,
        description=(
            "Primary metric used to size arcs. Use aggregate for a SIMPLE "
            "adhoc metric, saved_metric=True for a dataset metric, or "
            "sql_expression plus label for a SQL metric."
        ),
    )
    secondary_metric: ColumnRef | None = Field(
        None,
        description=(
            "Optional metric whose ratio to the primary metric drives the "
            "sequential color scale (for example, profit/revenue represents "
            "margin). When omitted, arc colors are categorical."
        ),
        validation_alias=AliasChoices("secondary_metric", "secondaryMetric"),
    )
    filters: list[FilterConfig] | None = Field(
        None,
        description=(
            "Structured WHERE filters (column/op/value/clause). An omitted list is "
            "preserved on updates; an explicit [] clears saved filters."
        ),
    )
    time_range: str | None = Field(
        None,
        min_length=1,
        max_length=1000,
        description=(
            "Superset time range, for example 'Last year', "
            f"{EXPLICIT_RANGE_EXAMPLE}, or 'No filter'"
        ),
    )
    time_grain: TimeGrain | None = Field(
        None,
        description="Optional bucket for temporal hierarchy columns",
        validation_alias=AliasChoices("time_grain", "time_grain_sqla"),
    )
    sort_by_metric: bool = Field(
        False,
        description=(
            "Order hierarchy rows by the primary metric descending before "
            "applying row_limit, matching the frontend buildQuery transform"
        ),
    )
    row_limit: int = Field(10000, description="Maximum hierarchy rows", ge=1, le=50000)
    color_scheme: str | None = Field(
        None,
        max_length=100,
        description="Categorical scheme used when secondary_metric is omitted",
    )
    linear_color_scheme: str | None = Field(
        None,
        max_length=100,
        description="Sequential scheme used when secondary_metric is present",
    )
    show_labels: bool = False
    show_labels_threshold: float = Field(
        5,
        ge=0,
        le=100,
        description="Minimum arc size in percentage points for showing a label",
    )
    show_total: bool = False
    show_null_values: bool = Field(
        True,
        description="Keep null-valued hierarchy nodes in the rendered tree",
    )
    label_type: Literal["key", "value", "key_value"] = "key"
    number_format: str = Field("SMART_NUMBER", min_length=1, max_length=50)
    date_format: str = Field("smart_date", min_length=1, max_length=50)
    currency_format: CurrencyFormat | None = None
    # Bounded native Explore envelope/UI state. These keys occur in real saved
    # form_data and are safe to round-trip, but remain typed so native mode does
    # not become an escape hatch for arbitrary plugin keys or malformed nesting.
    annotation_layers: list[dict[str, JsonValue]] | None = None
    dashboard_id: int | None = Field(
        None,
        validation_alias=AliasChoices("dashboard_id", "dashboardId"),
        serialization_alias="dashboardId",
    )
    dashboards: list[int] | None = None
    datasource: str | None = Field(None, min_length=1, max_length=255)
    extra_form_data: dict[str, JsonValue] | None = None
    slice_id: int | None = None
    url_params: dict[str, JsonValue] | None = None
    standardized_form_data: SunburstStandardizedFormData | None = Field(
        None,
        validation_alias=AliasChoices("standardized_form_data", "standardizedFormData"),
        serialization_alias="standardizedFormData",
    )
    since: str | None = Field(None, max_length=1000)
    until: str | None = Field(None, max_length=1000)
    time_compare: str | list[str] | None = None
    compare_lag: int | str | None = None
    compare_suffix: str | None = Field(None, max_length=255)

    @staticmethod
    def _looks_like_native_form_data(data: Any) -> bool:
        """Identify saved Explore payloads without weakening typed typo checks."""
        if type(data) is not dict:
            return False
        native_marker = dict.get(data, _NATIVE_FORM_DATA_MARKER)
        viz_type = dict.get(data, "viz_type")
        if not (
            (type(native_marker) is bool and native_marker)
            or (type(viz_type) is str and viz_type == "sunburst_v2")
        ):
            return False
        metric = dict.get(data, "metric")
        expression_type, has_native_discriminator = (
            _inspect_native_metric_expression_type(metric)
        )
        return (
            any(
                key in data
                for key in (
                    "adhoc_filters",
                    "annotation_layers",
                    "datasource",
                    "extra_form_data",
                    "since",
                    "slice_id",
                    "standardizedFormData",
                    "until",
                )
            )
            or type(metric) is str
            or expression_type is not _NATIVE_METRIC_MISSING
            or has_native_discriminator
        )

    @staticmethod
    def _coerce_native_metric(
        value: Any, *, allow_extensible_column_meta: bool = True
    ) -> Any:
        """Accept saved metric names and native SIMPLE/SQL metric objects."""
        if type(value) is str:
            return {"name": value, "saved_metric": True}
        if type(value) is dict:
            expression_type, has_native_discriminator = (
                _inspect_native_metric_expression_type(value)
            )
            if expression_type is _NATIVE_METRIC_MISSING:
                if has_native_discriminator:
                    raise ValueError("Sunburst native metric requires expressionType")
                return value
            value = _validate_native_metric_wrapper(value)
        else:
            return _validate_non_dict_native_metric(value)

        expression_type = value.get("expressionType")
        label = value.get("label")
        has_custom_label = value.get("hasCustomLabel")
        if expression_type == "SQL":
            sql_expression = value.get("sqlExpression")
            return {
                "sql_expression": sql_expression,
                # The frontend still assigns a result label when the label is
                # not custom. Preserve a nonempty native label first, then use
                # the SQL expression as the same effective fallback.
                "label": label or sql_expression,
                "has_custom_label": has_custom_label,
            }
        if expression_type == "SIMPLE":
            column = value.get("column")
            if type(column) is dict:
                column_model = (
                    SunburstNativeMetricColumn
                    if allow_extensible_column_meta
                    else XYNativeMetricColumn
                )
                column_metadata = column_model.model_validate(column)
                name = column_metadata.column_name
                dtype = column_metadata.type
            elif type(column) is str:
                name = column
                dtype = None
            else:
                raise ValueError(
                    "Sunburst SIMPLE metric column must be a column name or object"
                )
            return {
                "name": name,
                "aggregate": value.get("aggregate"),
                "label": label,
                "has_custom_label": has_custom_label,
                "dtype": dtype,
            }
        return value

    @staticmethod
    def _coerce_native_hierarchy(data: dict[str, Any]) -> None:
        """Normalize native ``columns``/``groupby`` dimension shortcuts."""
        hierarchy_key = next(
            (key for key in ("hierarchy", "columns", "groupby") if key in data),
            None,
        )
        if hierarchy_key is None:
            return
        hierarchy = data[hierarchy_key]
        if isinstance(hierarchy, (str, dict)):
            hierarchy = [hierarchy]
        if isinstance(hierarchy, list):
            data[hierarchy_key] = [
                {"name": item} if isinstance(item, str) else item for item in hierarchy
            ]
        if hierarchy_key != "groupby":
            # Saved Sunburst payloads sometimes retain an empty groupby from a
            # previous plugin. The explicit columns/hierarchy control wins.
            data.pop("groupby", None)

    @staticmethod
    def _coerce_native_filter(
        native_filter: Any, temporal_ranges: list[tuple[Any, Any]]
    ) -> dict[str, Any] | None:
        """Convert one native SIMPLE filter, collecting temporal predicates."""
        if not isinstance(native_filter, dict):
            raise ValueError("Each Sunburst native adhoc_filter must be an object")
        allowed_keys = {
            "clause",
            "comparator",
            "datasourceWarning",
            "expressionType",
            "filterOptionName",
            "isExtra",
            "operator",
            "sqlExpression",
            "subject",
        }
        if unknown := set(native_filter) - allowed_keys:
            raise ValueError(
                "Unknown Sunburst native adhoc_filter field(s): "
                + ", ".join(sorted(unknown))
            )
        if native_filter.get("expressionType") != "SIMPLE":
            raise ValueError(
                "Sunburst native adhoc_filters round-trip supports SIMPLE filters "
                "only; express filters with the typed 'filters' field"
            )
        operator = native_filter.get("operator")
        clause = native_filter.get("clause", "WHERE")
        if not isinstance(clause, str) or clause != "WHERE":
            raise ValueError(
                "Sunburst native SIMPLE filter clause must be 'WHERE'; "
                "SIMPLE HAVING is unsupported because the shared query mapper "
                "cannot preserve HAVING semantics"
            )
        if operator == "TEMPORAL_RANGE":
            temporal_ranges.append(
                (native_filter.get("subject"), native_filter.get("comparator"))
            )
            return None
        mapped_operator = "=" if operator == "==" else operator
        comparator = native_filter.get("comparator")
        if mapped_operator in {"IS NULL", "IS NOT NULL"}:
            comparator = None
        return {
            "column": native_filter.get("subject"),
            "clause": clause,
            "op": mapped_operator,
            "value": comparator,
        }

    @staticmethod
    def _discard_legacy_saved_fields(data: dict[str, Any]) -> None:
        """Validate and ignore only the known obsolete saved-chart controls."""
        legacy = {
            key: data[key] for key in _SUNBURST_IGNORED_LEGACY_FIELDS if key in data
        }
        if legacy:
            SunburstLegacySavedFields.model_validate(legacy)
            for key in legacy:
                data.pop(key, None)

    @classmethod
    def _coerce_native_filters(cls, data: dict[str, Any]) -> None:
        """Round-trip native saved filters into the typed filter contract."""
        native_filters = data.pop("adhoc_filters", None)
        if native_filters is None or "filters" in data:
            return
        if not isinstance(native_filters, list):
            raise ValueError("Sunburst native adhoc_filters must be a list")
        temporal_ranges: list[tuple[Any, Any]] = []
        filters = [
            converted
            for native_filter in native_filters or []
            if (converted := cls._coerce_native_filter(native_filter, temporal_ranges))
            is not None
        ]
        cls._promote_native_temporal_range(data, temporal_ranges)
        data["filters"] = filters

    @staticmethod
    def _promote_native_temporal_range(
        data: dict[str, Any], temporal_ranges: list[tuple[Any, Any]]
    ) -> None:
        """Promote native TEMPORAL_RANGE predicates to the single typed range.

        The typed contract carries one ``temporal_column``/``time_range`` pair.
        Neutral ("No filter") predicates restrict nothing. More than one
        distinct restricting predicate, or a restricting predicate that
        disagrees with an explicit native time subject or range, cannot be
        represented and is rejected rather than silently dropped.
        """
        if not temporal_ranges:
            return
        restricting = list(
            dict.fromkeys(
                (subject, comparator)
                for subject, comparator in temporal_ranges
                if comparator not in (None, "", NO_TIME_RANGE)
            )
        )
        if len(restricting) > 1:
            raise ValueError(
                "Sunburst supports one temporal range; native adhoc_filters "
                "contain multiple distinct TEMPORAL_RANGE predicates. Keep one "
                "temporal range or express the chart with the typed fields"
            )
        subject, comparator = restricting[0] if restricting else temporal_ranges[0]
        if not restricting:
            if "temporal_column" not in data and "granularity_sqla" not in data:
                data["temporal_column"] = subject
            data.setdefault("time_range", comparator)
            return

        bound_subject = data.get("temporal_column", data.get("granularity_sqla"))
        existing_range = data.get("time_range")
        if bound_subject not in (None, subject) or existing_range not in (
            None,
            NO_TIME_RANGE,
            comparator,
        ):
            raise ValueError(
                "Sunburst native TEMPORAL_RANGE on "
                f"{subject!r} conflicts with the saved temporal binding; "
                "multiple distinct temporal ranges are not supported"
            )
        if "temporal_column" not in data and "granularity_sqla" not in data:
            data["temporal_column"] = subject
        if existing_range == NO_TIME_RANGE or "time_range" not in data:
            data["time_range"] = comparator

    @model_validator(mode="before")
    @classmethod
    def accept_native_form_data(cls, data: Any) -> Any:
        """Translate native saved Sunburst form_data into the typed contract."""
        if not isinstance(data, dict):
            return data
        original_data = data if type(data) is dict else None
        data = dict(data)
        if _native_metric_paths_require_safe_rejection(data):
            data = _sanitize_rejected_native_metric_config(data, original_data)
        is_native_form_data = cls._looks_like_native_form_data(data)
        data.pop(_NATIVE_FORM_DATA_MARKER, None)

        if is_native_form_data:
            # The MCP mapper records the generated dashboard time-binding
            # subject in its own form data; it is provenance, not a control.
            marker_present = MCP_DASHBOARD_TIME_FILTER_SUBJECT in data
            marker = data.pop(MCP_DASHBOARD_TIME_FILTER_SUBJECT, None)
            if marker_present and (not isinstance(marker, str) or not marker):
                raise ValueError(
                    f"{MCP_DASHBOARD_TIME_FILTER_SUBJECT} must be a non-empty "
                    "physical column name"
                )
            cls._discard_legacy_saved_fields(data)
            cls._coerce_native_hierarchy(data)

            for key in ("metric", "secondary_metric", "secondaryMetric"):
                if key in data and data[key] is not None:
                    data[key] = cls._coerce_native_metric(data[key])

            # Native saved filters can be round-tripped when they use the SIMPLE
            # controls. SQL filter clauses intentionally remain outside the typed
            # MCP filter contract rather than being accepted as arbitrary SQL.
            cls._coerce_native_filters(data)

            if "time_range" not in data and (data.get("since") or data.get("until")):
                data["time_range"] = (
                    f"{data.get('since') or ''} : {data.get('until') or ''}"
                )
            if "temporal_column" not in data and "granularity_sqla" in data:
                data["temporal_column"] = data["granularity_sqla"]
            data.pop("granularity_sqla", None)
        # Native mode intentionally accepts only the explicitly typed keys
        # above. Leave unknown keys in place so UnknownFieldCheckMixin rejects
        # typos and stale type-specific payload rather than silently dropping it.
        return data

    @field_validator("time_range", mode="before")
    @classmethod
    def sanitize_time_range(cls, value: object) -> object:
        """Sanitize a human-readable Superset time-range expression."""
        if isinstance(value, (bytes, bytearray)):
            value = value.decode()
        if not isinstance(value, str):
            return value
        return sanitize_user_input(
            value,
            "Time range",
            max_length=1000,
            allow_empty=True,
        )

    @model_validator(mode="after")
    def validate_roles(self) -> "SunburstChartConfig":
        """Enforce dimension/metric roles and unique query output labels."""
        hierarchy_names: list[str] = []
        for index, dimension in enumerate(self.hierarchy):
            _reject_sql_expression_on_dimension(dimension, f"hierarchy[{index}]")
            if dimension.saved_metric or dimension.aggregate:
                raise ValueError(
                    f"hierarchy[{index}] must be a physical dimension column, "
                    "not a metric"
                )
            hierarchy_names.append(dimension.name or "")

        folded_hierarchy = [name.casefold() for name in hierarchy_names]
        if len(folded_hierarchy) != len(set(folded_hierarchy)):
            raise ValueError("Sunburst hierarchy dimensions must be unique")

        metrics = [("metric", self.metric)]
        if self.secondary_metric is not None:
            metrics.append(("secondary_metric", self.secondary_metric))
        for role, metric in metrics:
            if not metric.is_metric:
                raise ValueError(
                    f"{role} must define aggregate, saved_metric=True, or "
                    "sql_expression with label"
                )

        output_labels: list[tuple[str, str]] = [
            (f"hierarchy[{index}]", name) for index, name in enumerate(hierarchy_names)
        ]
        output_labels.extend(
            (role, _metric_display_label(metric)) for role, metric in metrics
        )
        seen: dict[str, str] = {}
        for role, label in output_labels:
            folded = label.casefold()
            if folded in seen:
                if (
                    role == "secondary_metric"
                    and seen[folded] == "metric"
                    and self.secondary_metric is not None
                    and _same_metric_query_reference(self.metric, self.secondary_metric)
                ):
                    # The native control deliberately treats selecting the
                    # primary metric again as categorical-color mode. It also
                    # produces only one result column, so this one intentional
                    # duplicate is not an ambiguous query-output alias.
                    continue
                raise ValueError(
                    f"Duplicate Sunburst query output label {label!r}: "
                    f"{role} conflicts with {seen[folded]}. Use a unique metric label."
                )
            seen[folded] = role

        # The final mapped form-data state validates the temporal column/grain
        # pair. This permits update requests that change only the grain while
        # preserving an existing temporal column.
        return self


class TreemapChartConfig(TreemapChartUpdateConfig):
    """Complete Treemap configuration required for generation and compilation."""

    # Restored to a default here: this model is only ever reached through the
    # discriminated union, which already requires the key in client payloads,
    # and internal call sites construct it directly.
    chart_type: Literal["treemap_v2"] = "treemap_v2"
    groupby: list[ColumnRef] = Field(
        ...,
        min_length=1,
        max_length=20,
        description="Ordered hierarchy columns, outermost first",
    )
    metric: ColumnRef = Field(..., description="Metric sizing the hierarchy tiles")


class BubbleChartConfig(BaseChartConfig):
    """Config for bubble charts (viz_type ``bubble_v2``).

    Matches the frontend Bubble buildQuery contract: an ``entity`` dimension
    identifies each bubble, three separate metrics position and size it
    (``x``, ``y``, ``size``), and an optional ``series`` dimension colours the
    bubbles by group.
    """

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    chart_type: Literal["bubble_v2"] = "bubble_v2"
    entity: ColumnRef = Field(
        ...,
        description="Category column identifying each bubble (e.g. country)",
    )
    x: ColumnRef = Field(
        ...,
        description="Metric for the bubble's horizontal position (use "
        "aggregate e.g. AVG, or saved_metric=True for a saved metric)",
    )
    y: ColumnRef = Field(
        ...,
        description="Metric for the bubble's vertical position",
    )
    size: ColumnRef = Field(
        ...,
        description="Metric for the bubble's size (diameter)",
    )
    series: ColumnRef | None = Field(
        None,
        description="Optional category column colouring the bubbles by group",
    )
    row_limit: int = Field(10000, description="Max bubbles queried", ge=1, le=100000)
    filters: list[FilterConfig] | None = Field(
        None,
        description="Structured filters (column/op/value). "
        "Do NOT use adhoc_filters or raw SQL expressions.",
    )
    color_scheme: str | None = Field(
        None,
        description=(
            "Superset color scheme ID (e.g. 'supersetColors', 'lyftColors', "
            "'googleCategory10c', 'd3Category10'). Defaults to 'supersetColors'."
        ),
        max_length=100,
    )

    @model_validator(mode="after")
    def reject_metric_style_dimensions(self) -> "BubbleChartConfig":
        """entity and series are dimensions, not metrics."""
        dims = [(self.entity, "entity")]
        if self.series is not None:
            dims.append((self.series, "series"))
        for col, name in dims:
            _reject_sql_expression_on_dimension(col, name)
            if col.is_metric:
                raise ValueError(
                    f"{name} must be a plain column, not a metric; drop "
                    "'aggregate'/'saved_metric' (metrics belong in the 'x', "
                    "'y', or 'size' fields)"
                )
        return self

    @model_validator(mode="after")
    def record_implicit_metric_aggregate(self) -> "BubbleChartConfig":
        """x, y and size are metric slots, so a bare column is summed.

        ``create_metric_object`` applies that default when it builds the
        form_data. Recording it here keeps the aggregate-compatibility check
        from skipping the ref — SUM of a text column is then rejected with a
        clear message instead of failing in the database.
        """
        for field_name in ("x", "y", "size"):
            col: ColumnRef = getattr(self, field_name)
            if not col.is_metric:
                setattr(self, field_name, col.model_copy(update={"aggregate": "SUM"}))
        return self


class FunnelChartConfig(BaseChartConfig):
    """Config for funnel charts (viz_type ``funnel``).

    Matches the frontend Funnel buildQuery contract: a single ``groupby``
    dimension whose values become the funnel stages and one ``metric`` sizing
    each stage. When ``sort_by_metric`` is set the query orders stages by the
    metric descending (largest stage first).
    """

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    chart_type: Literal["funnel"] = "funnel"
    dimension: ColumnRef = Field(
        ...,
        description="Category column whose values become the funnel stages",
        validation_alias=AliasChoices("dimension", "groupby"),
    )
    metric: ColumnRef = Field(
        ...,
        description="Value metric sizing each stage (use aggregate e.g. SUM, "
        "COUNT for ad-hoc, or set saved_metric=True for a saved dataset metric)",
    )
    sort_by_metric: bool = Field(
        True,
        description="Order stages by the metric descending (frontend default)",
    )
    row_limit: int = Field(10, description="Max funnel stages", ge=1, le=10000)
    filters: list[FilterConfig] | None = Field(
        None,
        description="Structured filters (column/op/value). "
        "Do NOT use adhoc_filters or raw SQL expressions.",
    )
    color_scheme: str | None = Field(
        None,
        description=(
            "Superset color scheme ID (e.g. 'supersetColors', 'lyftColors', "
            "'googleCategory10c', 'd3Category10'). Defaults to 'supersetColors'."
        ),
        max_length=100,
    )

    @model_validator(mode="after")
    def reject_sql_expression_on_dimensions(self) -> "FunnelChartConfig":
        """aggregate, saved_metric and sql_expression are metric-only markers;
        reject them on the dimension."""
        _reject_sql_expression_on_dimension(self.dimension, "dimension")
        if self.dimension and self.dimension.is_metric:
            raise ValueError(
                "dimension must be a plain column, not a metric; drop "
                "'aggregate'/'saved_metric' (metrics belong in the 'metric' field)"
            )
        return self

    @model_validator(mode="after")
    def require_metric_role(self) -> "FunnelChartConfig":
        """Reject a bare column metric instead of silently summing it."""
        _require_metric_role(self.metric, "metric")
        return self


class HeatmapChartConfig(BaseChartConfig):
    """Config for heatmap charts (viz_type ``heatmap_v2``).

    Matches the frontend Heatmap buildQuery contract: an ``x_axis`` column, a
    single ``groupby`` column for the Y axis, and one ``metric`` colouring each
    cell. ``normalize_across`` drives the server-side rank normalization
    (whole heatmap, per-x, or per-y).
    """

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    chart_type: Literal["heatmap_v2"] = "heatmap_v2"
    x_axis: ColumnRef = Field(
        ...,
        description="Column along the X axis",
    )
    y_axis: ColumnRef = Field(
        ...,
        description="Column along the Y axis (form_data 'groupby'; single-select)",
        validation_alias=AliasChoices("y_axis", "groupby"),
    )
    metric: ColumnRef = Field(
        ...,
        description="Value metric colouring each cell (use aggregate e.g. SUM, "
        "COUNT for ad-hoc, or set saved_metric=True for a saved dataset metric)",
    )
    normalize_across: Literal["heatmap", "x", "y"] = Field(
        "heatmap",
        description="Range the cell colour is normalized against: the whole "
        "'heatmap', each 'x' column, or each 'y' row (frontend default: "
        "'heatmap'). Only takes effect when normalized=true.",
    )
    normalized: bool = Field(
        False,
        description="Colour cells by rank within 'normalize_across' rather than "
        "the raw metric value. When false (the default) 'normalize_across' has "
        "no visual effect.",
    )
    row_limit: int = Field(
        10000, description="Max rows queried (cells = X × Y)", ge=1, le=100000
    )
    filters: list[FilterConfig] | None = Field(
        None,
        description="Structured filters (column/op/value). "
        "Do NOT use adhoc_filters or raw SQL expressions.",
    )

    @model_validator(mode="after")
    def reject_metric_style_dimensions(self) -> "HeatmapChartConfig":
        """x_axis and y_axis are dimensions, not metrics."""
        for col, name in ((self.x_axis, "x_axis"), (self.y_axis, "y_axis")):
            _reject_sql_expression_on_dimension(col, name)
            if col and col.is_metric:
                raise ValueError(
                    f"{name} must be a plain column, not a metric; drop "
                    "'aggregate'/'saved_metric' (metrics belong in the 'metric' "
                    "field)"
                )
        return self


class RadarChartConfig(BaseChartConfig):
    """Config for radar charts (viz_type ``radar``).

    Matches the frontend Radar buildQuery contract: multiple ``metrics``
    become the radar axes (indicators), and an optional ``groupby`` splits the
    data into one polygon per category. With no groupby the whole dataset is a
    single polygon. The query orders by the first metric descending.
    """

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    chart_type: Literal["radar"] = "radar"
    metrics: list[ColumnRef] = Field(
        ...,
        min_length=1,
        description="Value metrics forming the radar axes (one axis per "
        "metric; radars read best with 3 or more)",
    )
    groupby: list[ColumnRef] | None = Field(
        None,
        description="Optional category columns; each row becomes one polygon. "
        "Omit for a single-polygon radar. On update, omitting it keeps the "
        "saved grouping; pass [] to clear it.",
    )
    row_limit: int = Field(10, description="Max series polygons", ge=1, le=10000)
    filters: list[FilterConfig] | None = Field(
        None,
        description="Structured filters (column/op/value). "
        "Do NOT use adhoc_filters or raw SQL expressions.",
    )
    color_scheme: str | None = Field(
        None,
        description=(
            "Superset color scheme ID (e.g. 'supersetColors', 'lyftColors', "
            "'googleCategory10c', 'd3Category10'). Defaults to 'supersetColors'."
        ),
        max_length=100,
    )

    @model_validator(mode="after")
    def reject_metric_style_groupby(self) -> "RadarChartConfig":
        """groupby entries are dimensions, not metrics."""
        for i, col in enumerate(self.groupby or []):
            _reject_sql_expression_on_dimension(col, f"groupby[{i}]")
            if col.is_metric:
                raise ValueError(
                    f"groupby[{i}] must be a plain column, not a metric; drop "
                    "'aggregate'/'saved_metric' (metrics belong in the 'metrics' "
                    "field)"
                )
        return self

    @model_validator(mode="after")
    def record_implicit_metric_aggregate(self) -> "RadarChartConfig":
        """Each axis is a metric slot, so a bare column is summed.

        ``create_metric_object`` applies that default when it builds the
        form_data. Recording it here keeps the aggregate-compatibility check
        from skipping the ref — SUM of a text column is then rejected with a
        clear message instead of rendering a polygon of zeros.
        """
        self.metrics = [
            col if col.is_metric else col.model_copy(update={"aggregate": "SUM"})
            for col in self.metrics
        ]
        return self


class SankeyChartConfig(BaseChartConfig):
    """Config for sankey charts (viz_type ``sankey_v2``).

    Matches the frontend Sankey buildQuery contract: a ``source`` and a
    ``target`` column define the edges of the flow diagram and one ``metric``
    weights each edge. When ``sort_by_metric`` is set the query orders by the
    metric descending.
    """

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    chart_type: Literal["sankey_v2"] = "sankey_v2"
    source: ColumnRef = Field(
        ...,
        description="Column used as the source (origin) node of each edge",
    )
    target: ColumnRef = Field(
        ...,
        description="Column used as the target (destination) node of each edge",
    )
    metric: ColumnRef = Field(
        ...,
        description="Metric weighting each edge (use aggregate e.g. SUM, "
        "COUNT for ad-hoc, or set saved_metric=True for a saved dataset metric)",
    )
    sort_by_metric: bool = Field(
        False,
        description="Order edges by the metric descending, so a row_limit keeps "
        "the heaviest edges. Off by default, matching Explore: the shared "
        "'Sort by metric' checkbox starts unchecked for Sankey.",
    )
    row_limit: int = Field(10000, description="Max edges queried", ge=1, le=100000)
    filters: list[FilterConfig] | None = Field(
        None,
        description="Structured filters (column/op/value). "
        "Do NOT use adhoc_filters or raw SQL expressions.",
    )
    color_scheme: str | None = Field(
        None,
        description=(
            "Superset color scheme ID (e.g. 'supersetColors', 'lyftColors', "
            "'googleCategory10c', 'd3Category10'). Defaults to 'supersetColors'."
        ),
        max_length=100,
    )

    @model_validator(mode="after")
    def reject_metric_style_nodes(self) -> "SankeyChartConfig":
        """source and target are node dimensions, not metrics."""
        for col, name in ((self.source, "source"), (self.target, "target")):
            _reject_sql_expression_on_dimension(col, name)
            if col and col.is_metric:
                raise ValueError(
                    f"{name} must be a plain node column, not a metric; "
                    "drop 'aggregate'/'saved_metric' (metrics belong in "
                    "the 'metric' field)"
                )
        return self

    @model_validator(mode="after")
    def record_implicit_metric_aggregate(self) -> "SankeyChartConfig":
        """metric is a metric slot, so a bare column is summed (as in Bubble).

        ``create_metric_object`` applies that default when it builds the
        form_data. Recording it here keeps the aggregate-compatibility check
        from skipping the ref, so SUM of a text column is rejected with a
        clear message instead of failing in the database.
        """
        if not self.metric.is_metric:
            self.metric = self.metric.model_copy(update={"aggregate": "SUM"})
        return self


class PivotTableChartConfig(BaseChartConfig):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    chart_type: Literal["pivot_table"] = "pivot_table"
    rows: list[ColumnRef] = Field(
        ...,
        min_length=1,
        description="Row grouping columns",
        validation_alias=AliasChoices("rows", "groupby", "dimension"),
    )
    columns: list[ColumnRef] | None = Field(
        None, description="Column groups for cross-tabulation"
    )
    metrics: list[ColumnRef] = Field(
        ...,
        min_length=1,
        description="Metrics (use aggregate e.g. SUM, COUNT, AVG for ad-hoc, "
        "or set saved_metric=True for saved dataset metrics)",
    )
    aggregate_function: Literal[
        "Metric",
        "Sum",
        "Average",
        "Median",
        "Sample Variance",
        "Sample Standard Deviation",
        "Minimum",
        "Maximum",
        "Count",
        "Count Unique Values",
        "List Unique Values",
        "First",
        "Last",
        "Sum as Fraction of Total",
        "Sum as Fraction of Rows",
        "Sum as Fraction of Columns",
        "Count as Fraction of Total",
        "Count as Fraction of Rows",
        "Count as Fraction of Columns",
    ] = Field(
        "Metric",
        description="Totals aggregation. 'Metric' keeps the database-computed "
        "totals (correct for non-additive metrics such as COUNT_DISTINCT); the "
        "other values re-aggregate the displayed cells.",
    )
    show_row_totals: bool = True
    show_column_totals: bool = True
    transpose: bool = False
    combine_metric: bool = Field(False, description="Metrics side by side in columns")
    filters: list[FilterConfig] | None = Field(
        None,
        description="Structured filters (column/op/value). "
        "Do NOT use adhoc_filters or raw SQL expressions.",
    )
    row_limit: int = Field(10000, description="Max cells", ge=1, le=50000)
    value_format: str = Field("SMART_NUMBER", max_length=50)
    date_format: str | None = Field(
        None,
        description="Date format for date columns (e.g. 'smart_date', '%Y-%m-%d')",
        max_length=50,
    )
    currency_format: CurrencyFormat | None = Field(
        None,
        description="Currency symbol applied to numeric metric values",
    )

    @model_validator(mode="after")
    def reject_sql_expression_on_dimensions(self) -> "PivotTableChartConfig":
        """sql_expression is metric-only; reject it on rows and columns."""
        for i, col in enumerate(self.rows):
            _reject_sql_expression_on_dimension(col, f"rows[{i}]")
        if self.columns:
            for i, col in enumerate(self.columns):
                _reject_sql_expression_on_dimension(col, f"columns[{i}]")
        return self


class InteractivePivotChartConfig(BaseChartConfig):
    """Config for an extension-provided AG Grid interactive pivot visualization.

    This is intentionally separate from :class:`PivotTableChartConfig`, which
    targets the OSS ``pivot_table_v2`` visualization.
    """

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    chart_type: Literal["interactive_pivot"] = "interactive_pivot"
    rows: list[ColumnRef] = Field(
        ...,
        min_length=1,
        description=(
            "Dimensions placed in the AG Grid Rows side-panel bucket, in nesting order"
        ),
    )
    columns: list[ColumnRef] = Field(
        default_factory=list,
        description=(
            "Dimensions placed in the AG Grid Column Labels side-panel bucket"
        ),
    )
    metrics: list[ColumnRef] = Field(
        ...,
        min_length=1,
        description=(
            "Value columns. Each metric's aggregate controls the SQL aggregation "
            "and its AG Grid group rollup (AVG/MIN/MAX map to avg/min/max; additive "
            "aggregates roll up with sum)."
        ),
    )
    time_grain: TimeGrain | None = Field(
        None,
        description=(
            "PT1H, P1D, P1W, P1M, P3M, or P1Y for the grouped dimension named "
            "by temporal_column"
        ),
        validation_alias=AliasChoices("time_grain", "time_grain_sqla"),
    )
    filters: list[FilterConfig] | None = Field(
        None,
        description=(
            "Structured filters (column/op/value). Do NOT use adhoc_filters or "
            "raw SQL expressions."
        ),
    )
    series_limit: int | None = Field(
        None,
        description="Maximum number of pivot series",
        ge=0,
        le=50000,
    )
    series_limit_metric: ColumnRef | None = Field(
        None,
        description="Metric used to rank series when a series/cell limit applies",
    )
    sort_descending: bool = Field(
        True,
        description="Sort the series-limit metric descending",
        validation_alias=AliasChoices("sort_descending", "order_desc"),
    )
    row_limit: int = Field(10000, description="Maximum returned cells", ge=1, le=50000)
    show_row_group_counts: bool = Field(
        True,
        description="Show record counts beside row-group labels",
        validation_alias=AliasChoices("show_row_group_counts", "rowGroupCounts"),
    )
    show_row_totals: bool = Field(
        False,
        description="Show grand-total rows",
        validation_alias=AliasChoices("show_row_totals", "rowTotals"),
    )
    show_column_totals: bool = Field(
        False,
        description="Show grand-total columns",
        validation_alias=AliasChoices("show_column_totals", "colTotals"),
    )
    show_column_subtotals: bool = Field(
        False,
        description="Show subtotal columns for nested pivot groups",
        validation_alias=AliasChoices("show_column_subtotals", "colSubTotals"),
    )
    value_format: str = Field(
        "SMART_NUMBER",
        max_length=50,
        validation_alias=AliasChoices("value_format", "valueFormat"),
    )
    date_format: str | None = Field(
        None,
        description="D3 format for temporal dimensions (for example, '%Y-%m-%d')",
        max_length=50,
    )
    currency_format: CurrencyFormat | None = Field(
        None,
        description="Currency symbol applied to numeric metric values",
    )
    column_sort: Literal["key_a_to_z", "key_z_to_a"] | None = Field(
        None,
        description="Alphabetic ordering for generated pivot columns",
        validation_alias=AliasChoices("column_sort", "colOrder"),
    )
    allow_render_html: bool = Field(
        True,
        description="Render applicable cell values as HTML",
    )
    expand_pivot_groups: bool = Field(
        False,
        description="Expand generated pivot column groups initially",
    )
    comparison_period: str | None = Field(
        None,
        min_length=1,
        max_length=100,
        description=(
            "Relative time shift such as '1 year ago'. Must be paired with "
            "comparison_type."
        ),
        validation_alias=AliasChoices("comparison_period", "time_compare"),
    )
    comparison_type: Literal["values", "difference", "percentage", "ratio"] | None = (
        Field(
            None,
            description=(
                "How to present the comparison period: raw values, difference, "
                "percentage change, or ratio"
            ),
        )
    )

    @model_validator(mode="before")
    @classmethod
    def normalize_comparison_period(cls, data: Any) -> Any:
        """Accept native single-item ``time_compare`` arrays on round trips."""
        if not isinstance(data, dict):
            return data
        if isinstance(data.get("comparison_period"), list):
            raise ValueError("comparison_period must be a single string")
        if isinstance(data.get("time_compare"), list):
            periods = data["time_compare"]
            if len(periods) > 1:
                raise ValueError(
                    "interactive_pivot supports one comparison period; pass a "
                    "single value"
                )
            data["time_compare"] = periods[0] if periods else None
        return data

    @field_validator("comparison_period", mode="before")
    @classmethod
    def sanitize_comparison_period(cls, value: object) -> object:
        """Sanitize the relative time-shift label."""
        if isinstance(value, (bytes, bytearray)):
            value = value.decode()
        if not isinstance(value, str):
            return value
        return sanitize_user_input(
            value,
            "Comparison period",
            max_length=100,
            allow_empty=False,
        )

    @model_validator(mode="after")
    def validate_interactive_pivot(self) -> "InteractivePivotChartConfig":
        """Validate dimension roles and paired comparison controls."""
        for field_name, refs in (("rows", self.rows), ("columns", self.columns)):
            for index, ref in enumerate(refs):
                _reject_sql_expression_on_dimension(ref, f"{field_name}[{index}]")
                if ref.saved_metric:
                    raise ValueError(
                        f"{field_name}[{index}] cannot use saved_metric=True; "
                        "saved metrics belong in the 'metrics' field"
                    )

        dimension_names = [ref.name for ref in [*self.rows, *self.columns]]
        if len(dimension_names) != len(set(dimension_names)):
            raise ValueError(
                "A dimension cannot appear in both rows and columns or more than "
                "once in either bucket"
            )

        if self.time_grain:
            if not self.temporal_column:
                raise ValueError(
                    "time_grain requires temporal_column to identify the grouped "
                    "temporal dimension"
                )
            if self.temporal_column.lower() not in {
                name.lower() for name in dimension_names if name
            }:
                raise ValueError(
                    "temporal_column must appear in rows or columns when time_grain "
                    "is set"
                )

        if self.series_limit_metric and not self.series_limit_metric.is_metric:
            raise ValueError(
                "series_limit_metric must define an aggregate, saved_metric=True, "
                "or sql_expression"
            )

        if bool(self.comparison_period) != bool(self.comparison_type):
            raise ValueError(
                "comparison_period and comparison_type must be provided together"
            )

        return self


class MixedTimeseriesChartConfig(BaseChartConfig):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    chart_type: Literal["mixed_timeseries"] = "mixed_timeseries"
    # ``x_axis`` is also accepted for this field, but it arrives through
    # ``disambiguate_x_axis`` rather than an alias -- see _route_x_axis_key.
    x: ColumnRef = Field(..., description="Shared temporal X-axis column")
    time_grain: TimeGrain | None = Field(
        None,
        description="PT1H, P1D, P1W, P1M, P1Y",
        validation_alias=AliasChoices("time_grain", "time_grain_sqla"),
    )
    # Primary series (Query A)
    y: list[ColumnRef] = Field(
        ...,
        min_length=1,
        description="Primary Y-axis metrics",
        validation_alias=AliasChoices("y", "metrics"),
    )
    primary_kind: Literal["line", "bar", "area", "scatter"] = "line"
    group_by: list[ColumnRef] | None = Field(
        None,
        description="Primary series group by",
        validation_alias=AliasChoices("group_by", "groupby", "series", "dimension"),
    )
    # Secondary series (Query B)
    y_secondary: list[ColumnRef] = Field(
        ...,
        min_length=1,
        description="Secondary Y-axis metrics",
        validation_alias=AliasChoices("y_secondary", "metrics_b"),
    )
    secondary_kind: Literal["line", "bar", "area", "scatter"] = "bar"
    group_by_secondary: list[ColumnRef] | None = Field(
        None,
        description="Secondary series group by",
        validation_alias=AliasChoices(
            "group_by_secondary", "groupby_b", "groupby_secondary"
        ),
    )
    # Display options
    show_legend: bool = True
    legend_orientation: LEGEND_POSITION_LITERAL = Field(
        "top", description="Legend placement around the chart"
    )
    show_value: bool = Field(False, description="Show data labels on each data point")
    x_axis: AxisConfig | None = None
    y_axis: AxisConfig | None = None
    y_axis_secondary: AxisConfig | None = None
    color_scheme: str | None = Field(
        None,
        description=(
            "Superset color scheme ID (e.g. 'supersetColors', 'lyftColors'). "
            "When omitted, Superset's default scheme is used."
        ),
        max_length=100,
    )
    currency_format: CurrencyFormat | None = Field(
        None,
        description="Currency symbol applied to primary metric values",
    )
    currency_format_secondary: CurrencyFormat | None = Field(
        None,
        description="Currency symbol applied to secondary metric values",
    )
    filters: list[FilterConfig] | None = Field(
        None,
        description="Structured filters (column/op/value). "
        "Do NOT use adhoc_filters or raw SQL expressions.",
    )
    filters_secondary: list[FilterConfig] | None = Field(
        None,
        description="Structured filters for Query B; [] explicitly clears them",
        validation_alias=AliasChoices("filters_secondary", "filters_b"),
    )
    adhoc_filters_b: list[dict[str, object]] | None = Field(
        None,
        description=(
            "Native Query B filter state returned by Superset. Key presence, "
            "including [] or null, overrides Query A during native round trips."
        ),
    )
    time_range: str | None = Field(
        None,
        max_length=1000,
        description="Update only Query A's existing temporal filter. Requires an "
        "unambiguous saved binding and independent B filters; not a chart-wide range.",
    )

    @field_validator("time_range")
    @classmethod
    def validate_primary_time_range(cls, value: str | None) -> str | None:
        """Use the shared time-range parser for primary Mixed updates."""
        return validate_time_range(value)

    time_range_b: str | None = None
    granularity_sqla_b: str | None = None
    time_grain_sqla_b: TimeGrain | None = None
    temporal_columns_lookup_b: dict[str, bool] | None = None
    orderby_b: list[tuple[object, bool]] | None = None
    order_desc_b: bool | None = None
    row_limit_b: int | None = Field(None, ge=1, le=50000)
    row_offset_b: int | None = Field(None, ge=0)
    limit_b: int | None = Field(None, ge=0, le=50000)
    series_limit_b: int | None = Field(None, ge=0, le=50000)
    series_limit_metric_b: ColumnRef | None = None
    timeseries_limit_metric_b: ColumnRef | None = None
    annotation_layers_b: list[dict[str, object]] | None = None
    time_compare_b: list[str] | None = None
    rolling_type_b: str | None = None
    rolling_periods_b: int | None = None
    min_periods_b: int | None = None
    resample_rule_b: str | None = None
    resample_method_b: str | None = None
    row_limit: int = Field(10000, description="Max data points", ge=1, le=50000)

    @model_validator(mode="before")
    @classmethod
    def disambiguate_x_axis(cls, data: Any) -> Any:
        """Send an ``x_axis`` payload to ``x`` or to the styling field."""
        return _route_x_axis_key(data, ("x",))

    @field_validator("group_by", "group_by_secondary", mode="before")
    @classmethod
    def wrap_single_group_by(cls, v: Any) -> Any:
        return _normalize_group_by_input(v)

    @model_validator(mode="after")
    def reject_sql_expression_on_dimensions(self) -> "MixedTimeseriesChartConfig":
        """sql_expression is metric-only; reject it on x and group_by lists."""
        if (
            "filters_secondary" in self.model_fields_set
            and "adhoc_filters_b" in self.model_fields_set
            and self.filters_secondary is not None
            and self.adhoc_filters_b is not None
        ):
            raise ValueError(
                "Use either filters_secondary/filters_b or native "
                "adhoc_filters_b, not both"
            )
        _reject_sql_expression_on_dimension(self.x, "x")
        for field_name, group in (
            ("group_by", self.group_by),
            ("group_by_secondary", self.group_by_secondary),
        ):
            if group:
                for i, col in enumerate(group):
                    _reject_sql_expression_on_dimension(col, f"{field_name}[{i}]")
        return self


class HandlebarsChartConfig(BaseChartConfig):
    model_config = ConfigDict(extra="ignore")

    chart_type: Literal["handlebars"] = Field(
        ...,
        description=(
            "Chart type discriminator - MUST be 'handlebars' for custom HTML "
            "template charts. Handlebars charts render query results using "
            "Handlebars templates, enabling fully custom layouts like KPI cards, "
            "leaderboards, and formatted reports."
        ),
    )
    handlebars_template: str = Field(
        ...,
        description=(
            "Handlebars HTML template string. Data is available as {{data}} array. "
            "Built-in helpers: {{dateFormat val format='YYYY-MM-DD'}}, "
            "{{formatNumber val}}, {{stringify obj}}. "
            "Example: '<ul>{{#each data}}<li>{{this.name}}: {{this.value}}</li>"
            "{{/each}}</ul>'"
        ),
        min_length=1,
        max_length=50000,
    )
    query_mode: Literal["aggregate", "raw"] = Field(
        "aggregate",
        description=(
            "Query mode: 'aggregate' groups data with metrics, "
            "'raw' returns individual rows"
        ),
    )
    columns: list[ColumnRef] | None = Field(
        None,
        description=(
            "Columns to display in raw mode (query_mode='raw'). "
            "Each column specifies a column name to include in the query results."
        ),
    )
    groupby: list[ColumnRef] | None = Field(
        None,
        description=(
            "Columns to group by in aggregate mode (query_mode='aggregate'). "
            "These become the dimensions for aggregation."
        ),
        validation_alias=AliasChoices("groupby", "group_by"),
    )
    metrics: list[ColumnRef] | None = Field(
        None,
        description=(
            "Metrics to aggregate in aggregate mode. "
            "Each must have an aggregate function (e.g., SUM, COUNT)."
        ),
    )
    filters: list[FilterConfig] | None = Field(None, description="Filters to apply")
    row_limit: int = Field(
        1000,
        description="Maximum number of rows",
        ge=1,
        le=50000,
    )
    order_desc: bool = Field(True, description="Sort in descending order")
    style_template: str | None = Field(
        None,
        description="Optional CSS styles to apply to the rendered template",
        max_length=10000,
    )

    @model_validator(mode="after")
    def reject_sql_expression_on_dimensions(self) -> "HandlebarsChartConfig":
        """sql_expression is metric-only; reject it on raw columns and groupby."""
        if self.columns:
            for i, col in enumerate(self.columns):
                _reject_sql_expression_on_dimension(col, f"columns[{i}]")
        if self.groupby:
            for i, col in enumerate(self.groupby):
                _reject_sql_expression_on_dimension(col, f"groupby[{i}]")
        return self

    @model_validator(mode="after")
    def validate_query_fields(self) -> "HandlebarsChartConfig":
        """Validate that the right fields are provided for the query mode."""
        if self.query_mode == "raw":
            if not self.columns:
                raise ValueError(
                    "Handlebars chart in 'raw' query mode requires 'columns' field. "
                    "Specify which columns to include in the query results."
                )
            if self.metrics:
                raise ValueError(
                    "Handlebars chart in 'raw' query mode does not use 'metrics'. "
                    "Remove 'metrics' or switch to 'aggregate' query mode."
                )
            if self.groupby:
                raise ValueError(
                    "Handlebars chart in 'raw' query mode does not use 'groupby'. "
                    "Remove 'groupby' or switch to 'aggregate' query mode."
                )
        if self.query_mode == "aggregate":
            if not self.metrics:
                raise ValueError(
                    "Handlebars chart in 'aggregate' query mode requires 'metrics' "
                    "field. Specify at least one metric with an aggregate function."
                )
            # SQL metrics are filtered out by ``is_metric``, so every entry in
            # ``missing_agg`` is a name-bearing column ref.
            missing_agg = [m.name or "" for m in self.metrics if not m.is_metric]
            if missing_agg:
                raise ValueError(
                    f"Handlebars chart in 'aggregate' query mode requires an "
                    f"aggregate function on every metric. Missing aggregate for: "
                    f"{', '.join(missing_agg)}. "
                    f"Use one of: SUM, COUNT, AVG, MIN, MAX, COUNT_DISTINCT, etc."
                )
        return self


class BigNumberChartConfig(BaseChartConfig):
    model_config = ConfigDict(extra="ignore")

    # A saved SQL expression time column is inherited update context, never
    # typed authoring input: 'temporal_column' only names dataset columns.
    _inherited_time_column: dict[str, Any] | None = PrivateAttr(default=None)

    @property
    def trendline_time_column(self) -> str | dict[str, Any] | None:
        """Return the authored trendline column or the inherited native one."""
        if self.show_trendline and self.temporal_column:
            return self.temporal_column
        return self._inherited_time_column

    chart_type: Literal["big_number"] = Field(
        ...,
        description=(
            "Chart type discriminator - MUST be 'big_number'. "
            "Creates Big Number charts that display a single prominent "
            "metric value. Set show_trendline=True with a temporal_column "
            "for a number with trendline, or leave show_trendline=False "
            "for a standalone number."
        ),
    )
    metric: ColumnRef = Field(
        ...,
        description=(
            "The metric to display as a big number. "
            "Must include an aggregate function (e.g., SUM, COUNT)."
        ),
    )
    time_grain: TimeGrain | None = Field(
        None,
        description=(
            "Time granularity for trendline data. "
            "Common values: PT1H (hour), P1D (day), P1W (week), "
            "P1M (month), P1Y (year)."
        ),
    )
    show_trendline: bool = Field(
        False,
        description=(
            "Show a trendline below the big number. "
            "Requires 'temporal_column' to be set."
        ),
    )
    subheader: str | None = Field(
        None,
        description="Subtitle text displayed below the big number",
        max_length=500,
    )
    y_axis_format: str | None = Field(
        None,
        description=(
            "Number format string for the metric value "
            "(e.g., ',.2f' for decimals, ',.0f' for integers, "
            "'.2%' for percentages)"
        ),
        max_length=50,
    )
    time_format: str | None = Field(
        None,
        description=(
            "Date format string for trendline x-axis labels "
            "(e.g. 'smart_date', '%Y-%m-%d'). Only applies when "
            "show_trendline=True."
        ),
        max_length=50,
    )
    currency_format: CurrencyFormat | None = Field(
        None,
        description="Currency symbol applied to the metric value",
    )
    color_scheme: str | None = Field(
        None,
        description=(
            "Superset color scheme ID for the trendline (e.g. 'supersetColors'). "
            "When omitted, Superset's default scheme is used."
        ),
        max_length=100,
    )
    start_y_axis_at_zero: bool = Field(
        True,
        description="Anchor trendline y-axis at zero",
    )
    compare_lag: int | None = Field(
        None,
        description=(
            "Number of time periods to compare against. "
            "Displays a percentage change vs the prior period."
        ),
        ge=1,
    )
    aggregation: (
        Literal["LAST_VALUE", "sum", "mean", "min", "max", "median", "raw"] | None
    ) = Field(
        None,
        description=(
            "How the single big-number value is computed from the trendline "
            "data points. Only applies when show_trendline=True. "
            "Options: "
            "'sum' = Total (Sum) — add all data points; use for all-time totals. "
            "'LAST_VALUE' = most recent data point "
            "(frontend default when this field is absent). "
            "'mean' = Average (Mean). "
            "'min' = Minimum. "
            "'max' = Maximum. "
            "'median' = Median. "
            "'raw' = Overall value — single aggregate across the full period; best for "
            "non-additive metrics like ratios, averages, or distinct counts. "
            "DIAGNOSIS: if a Big Number with Trendline shows an unexpectedly low value "
            "(e.g. yesterday's revenue instead of all-time total), "
            "inspect form_data['aggregation'] "
            "— when absent or 'LAST_VALUE' the chart shows only the last data point. "
            "Fix by setting aggregation='sum'. "
            "IMPORTANT: when updating aggregation, always include "
            "show_trendline=True and temporal_column to preserve the trendline."
        ),
    )
    filters: list[FilterConfig] | None = Field(
        None,
        description="Filters to apply",
    )

    @model_validator(mode="after")
    def validate_trendline_fields(self) -> Self:
        """Validate trendline requires temporal column."""
        if self.show_trendline and not self.temporal_column:
            raise ValueError(
                "Big Number chart with show_trendline=True requires "
                "'temporal_column'. Specify a date/time column for "
                "the trendline x-axis."
            )
        if self.compare_lag and not self.show_trendline:
            raise ValueError(
                "compare_lag requires show_trendline=True. "
                "Period comparison is only available for "
                "trendline charts."
            )
        if self.aggregation and not self.show_trendline:
            raise ValueError(
                "aggregation requires show_trendline=True. "
                "The aggregation field only applies to Big Number with "
                "Trendline charts. Set show_trendline=True and provide "
                "a temporal_column, or omit aggregation."
            )
        return self

    @model_validator(mode="after")
    def validate_metric_aggregate(self) -> Self:
        """Ensure metric resolves to a metric expression (aggregate, saved,
        or sql_expression)."""
        if not self.metric.is_metric:
            raise ValueError(
                "Big Number metric must include an aggregate function, "
                "reference a saved metric, or carry a sql_expression. "
                "Set 'aggregate' (e.g., SUM, COUNT, AVG), 'saved_metric': true, "
                "or 'sql_expression' (with a 'label')."
            )
        return self


class TableColumnConfig(UnknownFieldCheckMixin, OmittedMeansUnchanged):
    """Display formatting supported by the MCP table-chart schema."""

    model_config = ConfigDict(
        extra="ignore",
        populate_by_name=True,
        json_schema_extra={"additionalProperties": False},
    )

    column_width: int | None = Field(
        None,
        alias="columnWidth",
        description="Minimum column width in pixels.",
        ge=0,
    )
    d3_number_format: str | None = Field(
        None,
        alias="d3NumberFormat",
        description="D3 number format, for example ',.2f', ',.0f', or '.1%'.",
        min_length=1,
        max_length=100,
    )
    d3_time_format: str | None = Field(
        None,
        alias="d3TimeFormat",
        description="D3 time format, for example '%Y-%m-%d' or '%b %d, %Y'.",
        min_length=1,
        max_length=100,
    )
    currency_format: CurrencyFormat | None = Field(
        None,
        alias="currencyFormat",
        description=(
            "Currency symbol for a numeric column. No effect on percent metrics, "
            "text or dates."
        ),
    )

    def to_form_data(self) -> dict[str, Any]:
        """Return only the settings that were given, with the frontend's names."""
        settings = self.model_dump(by_alias=True, exclude_unset=True)
        if self.currency_format is not None:
            settings["currencyFormat"] = self.currency_format.to_form_data()
        return settings


class TableChartConfig(BaseChartConfig):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    chart_type: Literal["table"] = "table"
    viz_type: Literal["table", "ag-grid-table"] = Field(
        "table", description="'ag-grid-table' for interactive features"
    )
    query_mode: Literal["aggregate", "raw"] | None = Field(
        None,
        description=(
            "Query mode: 'raw' returns individual rows without aggregation, "
            "'aggregate' groups data using metrics. "
            "When set to 'raw', all columns are treated as plain columns regardless "
            "of any aggregate settings. "
            "Defaults to auto-detection: 'raw' if no column has an aggregate "
            "function, 'aggregate' otherwise."
        ),
    )
    columns: list[ColumnRef] = Field(
        ...,
        min_length=1,
        description="Columns with unique labels",
        validation_alias=AliasChoices("columns", "all_columns", "groupby"),
    )
    filters: list[FilterConfig] | None = Field(
        None,
        description="Structured filters (column/op/value). "
        "Do NOT use adhoc_filters or raw SQL expressions.",
    )
    sort_by: list[str | SortByConfig] | None = Field(
        None,
        description="Columns to sort by. Each entry is either a column-name "
        "string (defaults to descending) or a SortByConfig object with "
        "explicit `ascending`. Descending matches the sort-by-metric "
        "top-N pattern most common for tables. Raw tables accept several "
        "columns. A table with metrics accepts exactly one metric: name it by "
        "its label, or set saved_metric=true to rank by a dataset saved metric's "
        "own name, displayed or not. Without sort_by it ranks by the first metric, "
        "descending.",
        validation_alias=AliasChoices("sort_by", "order_by_cols", "order_by"),
    )
    row_limit: int = Field(1000, description="Max rows returned", ge=1, le=50000)
    color_scheme: str | None = Field(
        None,
        description=(
            "Superset color scheme ID applied to conditional/cell formatting "
            "(e.g. 'supersetColors')."
        ),
        max_length=100,
    )
    column_config: dict[str, "TableColumnConfig"] | None = Field(
        None,
        description=(
            "Per-column display settings, keyed by the result column label "
            "(for a raw column this is usually its column name; for a metric, use "
            "its label). Use columnWidth for minimum width in pixels, "
            "d3NumberFormat for D3 number formats such as ',.2f' or '.1%', "
            "d3TimeFormat for D3 time formats such as '%Y-%m-%d', and "
            "currencyFormat for a currency symbol. Example: "
            "{'Total Sales': {'columnWidth': 120, 'd3NumberFormat': ',.2f'}, "
            "'Order Date': {'d3TimeFormat': '%Y-%m-%d'}}."
        ),
    )

    @model_validator(mode="after")
    def reject_sql_expression_in_raw_mode(self) -> "TableChartConfig":
        """In raw mode every column is a plain selection, so a SQL metric
        there would yield ``None`` in ``form_data['all_columns']``."""
        if self.query_mode == "raw":
            for i, col in enumerate(self.columns):
                if col.sql_expression:
                    raise ValueError(
                        f"sql_expression is not allowed on columns[{i}] when "
                        f"query_mode='raw'. Switch to query_mode='aggregate' "
                        f"(or omit query_mode) to use a SQL metric."
                    )
        return self

    @model_validator(mode="after")
    def validate_unique_column_labels(self) -> "TableChartConfig":
        """Ensure all column labels are unique."""
        # Key is (saved_metric, label) so a saved metric and a regular column
        # with the same input name are not flagged as duplicates — saved metrics
        # resolve to their actual casing from the dataset during normalization.
        labels_seen: dict[tuple[bool, str], str] = {}
        duplicates = []

        for i, col in enumerate(self.columns):
            # Generate the label that will be used (same logic as create_metric_object)
            if col.sql_expression:
                # SQL metrics carry a required label; use it verbatim.
                label = col.label or ""
            elif col.saved_metric:
                label = col.label or col.name or ""
            elif col.aggregate:
                label = col.label or f"{col.aggregate}({col.name})"
            else:
                label = col.label or col.name or ""

            key = (col.saved_metric, label)
            if key in labels_seen:
                duplicates.append(f"columns[{i}]: '{label}'")
            else:
                labels_seen[key] = f"columns[{i}]"

        if duplicates:
            raise ValueError(
                f"Duplicate column/metric labels: {', '.join(duplicates)}. "
                f"Please make sure all columns and metrics have a unique label. "
                f"Use the 'label' field to provide custom names for columns."
            )

        return self

    @model_validator(mode="after")
    def validate_aggregate_sort(self) -> "TableChartConfig":
        """Reject sorts an aggregate table would silently ignore."""
        self.resolve_aggregate_sort()
        return self

    def resolve_aggregate_sort(self) -> tuple[ColumnRef, bool] | None:
        """Return the ``(metric, ascending)`` an aggregate table ranks by.

        Aggregate tables order their query by one metric only, so any other
        ``sort_by`` raises. Returns ``None`` for raw tables and without a sort.
        """
        metrics = [col for col in self.columns if col.is_metric]
        if self.query_mode == "raw" or not metrics or not self.sort_by:
            return None
        available = ", ".join(repr(_metric_display_label(col)) for col in metrics)
        if len(self.sort_by) > 1:
            raise _table_sort_error(
                "sort_by supports only one metric when the table has metrics. "
                f"Keep one of: {available}."
            )
        entry = self.sort_by[0]
        sort = entry if isinstance(entry, SortByConfig) else SortByConfig(column=entry)
        if sort.saved_metric:
            # The name is the metric's own, never a label: a label may repeat the
            # name of another saved metric, which this model cannot look up.
            if any(
                _metric_display_label(col) == sort.column
                for col in metrics
                if not col.saved_metric
            ):
                raise _table_sort_error(
                    f"sort_by saved metric '{sort.column}' has the same name as the "
                    "label of a different metric in this table. Change that label."
                )
            return ColumnRef(name=sort.column, saved_metric=True), sort.ascending
        dimensions = [col for col in self.columns if not col.is_metric]
        metric = _match_table_sort_metric(sort.column, metrics, dimensions)
        if metric is None:
            raise _table_sort_error(
                f"sort_by '{sort.column}' is not a metric of this table. "
                f"Sort by one of: {available}, or set saved_metric=true on the "
                "sort entry to rank by a saved metric that is not displayed."
            )
        return metric, sort.ascending


def _table_sort_error(detail: str) -> PydanticCustomError:
    """Build a sort error whose type has client-safe text in ``_REASONS``."""
    return PydanticCustomError("table_sort_metric", "{detail}", {"detail": detail})


def _match_table_sort_metric(
    target: str, metrics: list[ColumnRef], dimensions: list[ColumnRef]
) -> ColumnRef | None:
    """Find the metric a table sort names, preferring its displayed label."""
    folded = target.casefold()
    for matches in (
        [col for col in metrics if _metric_display_label(col) == target],
        [col for col in metrics if _metric_display_label(col).casefold() == folded],
    ):
        if len(matches) == 1:
            return matches[0]
    if any(
        folded == (name or "").casefold()
        for d in dimensions
        for name in (d.name, d.label)
    ):
        raise _table_sort_error(
            f"sort_by '{target}' is a dimension, but a table with metrics can only "
            "be sorted by a metric. Sort by a metric, or use query_mode='raw' to "
            "sort individual rows by any column."
        )
    matches = [
        col
        for col in metrics
        if folded
        in {
            name.casefold()
            for name in (
                col.label,
                col.name,
                col.sql_expression,
                *(
                    (
                        f"{col.aggregate}({col.name})",
                        f"{normalize_metric_aggregate(col.aggregate)}({col.name})",
                    )
                    if col.aggregate
                    else ()
                ),
            )
            if name
        }
    ]
    if len(matches) > 1:
        labels = ", ".join(repr(_metric_display_label(col)) for col in matches)
        raise _table_sort_error(
            f"sort_by '{target}' matches several metrics. Use one label: {labels}."
        )
    return matches[0] if matches else None


def _require_metric_role(col: ColumnRef, position: str) -> None:
    """Raise unless a metric-position ColumnRef resolves to a metric
    (aggregate, saved metric, or sql_expression) rather than a bare column."""
    if not col.is_metric:
        raise ValueError(
            f"{position} must define an aggregate, saved_metric=True, or a "
            "sql_expression"
        )


def _reject_sql_expression_on_dimension(col: ColumnRef | None, position: str) -> None:
    """Raise if a dimension-position ColumnRef carries ``sql_expression``;
    SQL adhoc metrics belong on metric positions only."""
    if col is not None and col.sql_expression:
        raise ValueError(
            f"sql_expression is only supported on metrics, not on '{position}' "
            f"(which is a dimension). Use 'name' for dimension columns."
        )


def _validate_distinct_gantt_roles(roles: Mapping[str, str | None]) -> None:
    """Require Gantt query-result roles to have distinct canonical labels."""
    seen: dict[str, str] = {}
    for role, name in roles.items():
        if name is None:
            continue
        canonical_name = name.casefold()
        if previous_role := seen.get(canonical_name):
            raise ValueError(
                f"{previous_role} and {role} must reference different columns"
            )
        seen[canonical_name] = role


def _metric_display_label(col: ColumnRef) -> str:
    """Return the display label for a metric column reference."""
    if col.sql_expression:
        return col.label or ""
    if col.saved_metric:
        return col.label or col.name or ""
    if col.aggregate:
        return col.label or f"{col.aggregate}({col.name})"
    return col.label or col.name or ""


def _require_unique_bullet_order_match(
    matches: list[tuple[str, int | None]], target: str, role: str
) -> tuple[str, int | None] | None:
    """Return a unique sort-role match or reject ambiguity."""
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise ValueError(f"ambiguous {role}: {target}")
    return None


def normalize_metric_aggregate(aggregate: str | None) -> str:
    """Return the native aggregate, including defaulting and shorthand aliases."""
    aliases = {"STDDEV": "STDDEV_SAMP", "VAR": "VAR_SAMP"}
    native = aliases.get((aggregate or "SUM").upper(), (aggregate or "SUM").upper())
    valid = {
        "SUM",
        "COUNT",
        "AVG",
        "MIN",
        "MAX",
        "COUNT_DISTINCT",
        "STDDEV_SAMP",
        "VAR_SAMP",
        "MEDIAN",
        "PERCENTILE",
    }
    return native if native in valid else "SUM"


def _bullet_metric_output_label(metric: ColumnRef) -> str:
    """Return the field name emitted by Bullet's native metric shape."""
    if metric.saved_metric:
        # Saved metrics are serialized as a bare metric-name string; a
        # ColumnRef display label does not change the query output alias.
        return metric.name or ""
    if metric.sql_expression:
        return metric.label or ""
    return (
        metric.label or f"{normalize_metric_aggregate(metric.aggregate)}({metric.name})"
    )


def resolve_bullet_order_target(
    target: str,
    dimensions: Sequence[ColumnRef | str | dict[str, Any]],
    metric: ColumnRef,
) -> tuple[str, int | None]:
    """Resolve a Bullet sort target to one actual query output role.

    Physical dimension names and the emitted metric label are authoritative.
    Friendly dimension labels and a metric's source name are accepted only as
    secondary input aliases. This makes an exact physical name win when, for
    example, another dimension uses that name as its display label.
    Inherited native dimensions use their query output labels instead.
    """

    from superset.mcp_service.chart.chart_helpers import _column_label

    physical = [
        (
            dimension.name
            if isinstance(dimension, ColumnRef)
            else _column_label(dimension)
        )
        or ""
        for dimension in dimensions
    ]
    metric_output = _bullet_metric_output_label(metric)

    # Exact actual output fields are always preferred, with physical columns
    # taking precedence over all display/source aliases.
    for index, name in enumerate(physical):
        if target == name:
            return "dimension", index
    if target == metric_output:
        return "metric", None

    actual_matches: list[tuple[str, int | None]] = [
        ("dimension", index)
        for index, name in enumerate(physical)
        if name.casefold() == target.casefold()
    ]
    if metric_output.casefold() == target.casefold():
        actual_matches.append(("metric", None))
    if match := _require_unique_bullet_order_match(
        actual_matches, target, "actual output"
    ):
        return match

    aliases: list[tuple[str, int | None, str]] = [
        ("dimension", index, dimension.label)
        for index, dimension in enumerate(dimensions)
        if isinstance(dimension, ColumnRef) and dimension.label
    ]
    for alias in (metric.name, metric.label):
        if alias and alias != metric_output:
            aliases.append(("metric", None, alias))

    exact_aliases = [(kind, index) for kind, index, alias in aliases if alias == target]
    if match := _require_unique_bullet_order_match(
        exact_aliases, target, "display alias"
    ):
        return match

    folded_aliases = [
        (kind, index)
        for kind, index, alias in aliases
        if alias.casefold() == target.casefold()
    ]
    if match := _require_unique_bullet_order_match(
        folded_aliases, target, "display alias"
    ):
        return match
    raise ValueError(f"unknown: {target}")


def _coerce_sort_item(item: Any) -> Any:
    if isinstance(item, str):
        return SortByConfig(column=item, ascending=False)
    if (
        isinstance(item, (list, tuple))
        and len(item) == 2
        and isinstance(item[0], str)
        and isinstance(item[1], bool)
    ):
        return SortByConfig(column=item[0], ascending=item[1])
    if isinstance(item, dict):
        return SortByConfig(**item)
    return item


def _same_metric_query_reference(left: ColumnRef, right: ColumnRef) -> bool:
    """Compare validated metric query semantics, excluding presentation labels."""
    if left.sql_expression is not None or right.sql_expression is not None:
        return (
            left.sql_expression is not None
            and right.sql_expression is not None
            and left.sql_expression == right.sql_expression
        )
    if left.saved_metric or right.saved_metric:
        return left.saved_metric and right.saved_metric and left.name == right.name
    aggregate_aliases = {"STDDEV": "STDDEV_SAMP", "VAR": "VAR_SAMP"}
    return (
        left.aggregate is not None
        and right.aggregate is not None
        and left.name == right.name
        and aggregate_aliases.get(left.aggregate, left.aggregate)
        == aggregate_aliases.get(right.aggregate, right.aggregate)
    )


class XYChartConfig(BaseChartConfig):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    chart_type: Literal["xy"] = "xy"
    # ``x_axis`` is also accepted for this field, but it arrives through
    # ``disambiguate_x_axis`` rather than an alias -- see _route_x_axis_key.
    x: ColumnRef | None = Field(
        None,
        description=(
            "X-axis column. If omitted, defaults to the dataset's "
            "primary datetime column (main_dttm_col)."
        ),
        validation_alias=AliasChoices("x", "x_column"),
    )
    y: list[ColumnRef] = Field(
        ...,
        min_length=1,
        description="Y-axis metrics (unique labels)",
        validation_alias=AliasChoices("y", "metrics"),
    )
    kind: Literal["line", "bar", "area", "scatter"] = "line"
    time_grain: TimeGrain | None = Field(
        None,
        description="PT1S, PT1M, PT1H, P1D, P1W, P1M, P3M, P1Y",
        validation_alias=AliasChoices("time_grain", "time_grain_sqla"),
    )
    orientation: Literal["vertical", "horizontal"] | None = Field(
        None,
        description="Bar orientation (only for kind='bar')",
        validation_alias=AliasChoices("orientation", "chart_orientation"),
    )
    stacked: bool = Field(
        False,
        validation_alias=AliasChoices("stacked", "stack"),
    )
    group_by: list[ColumnRef] | None = Field(
        None,
        description="Series breakdown columns",
        validation_alias=AliasChoices(
            "group_by", "groupby", "series", "breakdown", "dimension"
        ),
    )
    x_axis: AxisConfig | None = None
    y_axis: AxisConfig | None = None
    legend: LegendConfig | None = Field(
        None,
        validation_alias=AliasChoices("legend", "show_legend"),
    )
    legend_orientation: LEGEND_POSITION_LITERAL | None = Field(
        None,
        description="Legend placement around the chart",
    )
    x_axis_time_format: str | None = Field(
        None,
        description=(
            "Date format for temporal x-axis labels (e.g. 'smart_date', "
            "'%Y-%m-%d'). Only applies when the x-axis column is temporal."
        ),
        max_length=50,
    )
    show_value: bool = Field(False, description="Show data labels on each data point")
    currency_format: CurrencyFormat | None = Field(
        None,
        description="Currency symbol applied to metric values",
    )
    color_scheme: str | None = Field(
        None,
        description=(
            "Superset color scheme ID (e.g. 'supersetColors', 'lyftColors', "
            "'googleCategory10c', 'd3Category10'). When omitted, Superset's "
            "default scheme is used."
        ),
        max_length=100,
    )
    filters: list[FilterConfig] | None = Field(
        None,
        description="Structured filters (column/op/value). "
        "Do NOT use adhoc_filters or raw SQL expressions.",
    )
    row_limit: int = Field(10000, description="Max data points", ge=1, le=50000)
    series_limit: int | None = Field(
        None,
        description=(
            "Max number of series to show when group_by is set. "
            "Limits the distinct values rendered as separate lines/bars. "
            "Only applies when group_by is specified."
        ),
        ge=1,
        le=10000,
    )
    sort_by: (
        SortByConfig
        | str
        | tuple[str, bool]
        | Annotated[list[SortByConfig | str], Field(max_length=1)]
        | None
    ) = Field(
        None,
        description=(
            "Sort by the x column or one y metric; a bare name sorts "
            "descending, or pass [column, ascending]."
        ),
        validation_alias=AliasChoices(
            "sort_by", "x_axis_sort", "order_by", "order_by_cols"
        ),
    )

    @field_validator("sort_by", mode="before")
    @classmethod
    def coerce_sort_by(cls, v: Any) -> Any:
        """Coerce bare string, dict, pair, or single-item list into SortByConfig."""
        if v is None:
            return None
        if isinstance(v, (list, tuple)):
            if not v:
                return None
            if len(v) == 2 and isinstance(v[0], str) and isinstance(v[1], bool):
                return _coerce_sort_item(v)
            if len(v) > 1:
                raise ValueError("XY charts support only a single sort column")
            return _coerce_sort_item(v[0])
        return _coerce_sort_item(v)

    series_limit_metric: ColumnRef | None = Field(
        None,
        description="Metric used to rank limited series; null clears it",
    )
    timeseries_limit_metric: ColumnRef | None = Field(
        None,
        description="Native timeseries ranking metric; null clears it",
    )

    @field_validator("series_limit_metric", "timeseries_limit_metric", mode="before")
    @classmethod
    def coerce_series_ranking_metric(cls, value: Any) -> Any:
        """Accept the same native metric references as the Y-axis."""
        if isinstance(value, str) or (
            isinstance(value, dict) and "expressionType" in value
        ):
            return SunburstChartConfig._coerce_native_metric(
                value, allow_extensible_column_meta=False
            )
        return value

    @field_validator("series_limit_metric", "timeseries_limit_metric")
    @classmethod
    def validate_series_ranking_metric(
        cls, value: ColumnRef | None
    ) -> ColumnRef | None:
        """Reject dimension references where the query expects a metric."""
        if value is not None and not value.is_metric:
            raise ValueError(
                "Series ranking requires an aggregate, saved metric, or SQL metric"
            )
        return value

    @model_validator(mode="before")
    @classmethod
    def disambiguate_x_axis(cls, data: Any) -> Any:
        """Send an ``x_axis`` payload to ``x`` or to the styling field."""
        return _route_x_axis_key(data, ("x", "x_column"))

    @field_validator("group_by", mode="before")
    @classmethod
    def wrap_single_group_by(cls, v: Any) -> Any:
        return _normalize_group_by_input(v)

    @field_validator("x", mode="before")
    @classmethod
    def coerce_x_column_name(cls, v: Any) -> Any:
        """Accept a bare column name string for the x-axis."""
        return {"name": v} if isinstance(v, str) else v

    @field_validator("y", mode="before")
    @classmethod
    def coerce_y_column_names(cls, v: Any) -> Any:
        """Accept typed and native SIMPLE/SQL y-axis metrics."""
        values = _normalize_group_by_input(v)
        if values is None:
            return values
        return [
            SunburstChartConfig._coerce_native_metric(
                value, allow_extensible_column_meta=False
            )
            if isinstance(value, dict) and "expressionType" in value
            else value
            for value in values
        ]

    @field_validator("legend", mode="before")
    @classmethod
    def coerce_legend_flag(cls, v: Any) -> Any:
        """Accept the form_data-style show_legend boolean."""
        return {"show": v} if isinstance(v, bool) else v

    @model_validator(mode="after")
    def reject_sql_expression_on_dimensions(self) -> "XYChartConfig":
        """sql_expression is metric-only; reject it on x and group_by."""
        _reject_sql_expression_on_dimension(self.x, "x")
        if self.group_by:
            for i, col in enumerate(self.group_by):
                _reject_sql_expression_on_dimension(col, f"group_by[{i}]")
        return self

    @model_validator(mode="after")
    def validate_unique_column_labels(self) -> "XYChartConfig":
        """Ensure all column labels are unique across x, y, and group_by."""
        # Key is (saved_metric, label) so a saved metric and a regular column
        # with the same input name are not flagged as duplicates — saved metrics
        # resolve to their actual casing from the dataset during normalization.
        labels_seen: dict[tuple[bool, str], str] = {}
        duplicates: list[str] = []

        # Add x-axis label if present (x may be None, resolved later).
        # The dimension validator rejects sql_expression on x, so name is set.
        if self.x is not None:
            x_label = self.x.label or self.x.name or ""
            labels_seen[(self.x.saved_metric, x_label)] = "x"

        # Check Y-axis labels
        for i, col in enumerate(self.y):
            label = _metric_display_label(col)
            key = (col.saved_metric, label)
            if key in labels_seen:
                duplicates.append(
                    f"y[{i}]: '{label}' (conflicts with {labels_seen[key]})"
                )
            else:
                labels_seen[key] = f"y[{i}]"

        # Check group_by labels if present
        if self.group_by:
            for i, col in enumerate(self.group_by):
                if self.x is not None and col.name == self.x.name:
                    # map_xy_config() strips group_by entries that match x
                    # to prevent Superset "duplicate label" errors, so
                    # we allow them through validation.
                    continue
                group_label = col.label or col.name or ""
                group_key = (col.saved_metric, group_label)
                if group_key in labels_seen:
                    duplicates.append(
                        f"group_by[{i}]: '{group_label}' "
                        f"(conflicts with {labels_seen[group_key]})"
                    )
                else:
                    labels_seen[group_key] = f"group_by[{i}]"

        if duplicates:
            raise ValueError(
                f"Duplicate column/metric labels: {', '.join(duplicates)}. "
                f"Please make sure all columns and metrics have a unique label. "
                f"Use the 'label' field to provide custom names for columns."
            )

        return self


class BulletChartConfig(BaseChartConfig):
    """Config for bullet charts (viz_type ``bullet``)."""

    # Semantic field names are exposed to MCP clients; validation aliases and the
    # native adapter accept saved Explore ``form_data`` without weakening the
    # unknown-field checks that catch misspelled controls.
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    # Saved query roles are internal sort context, never typed authoring input.
    # Keeping them out of dimensions preserves omission and native SQL shapes.
    _inherited_groupby: list[str | dict[str, Any]] | None = PrivateAttr(default=None)

    @property
    def order_dimensions(self) -> Sequence[ColumnRef | str | dict[str, Any]]:
        """Return authored dimensions or the inherited native sort hierarchy."""
        if self.dimensions is None and self._inherited_groupby is not None:
            return self._inherited_groupby
        return self.dimensions or []

    chart_type: Literal["bullet"] = "bullet"
    metric: ColumnRef = Field(
        ...,
        description="Numeric measure shown by each bullet bar",
    )
    dimensions: list[ColumnRef] | None = Field(
        None,
        validation_alias=AliasChoices("dimensions", "groupby"),
        description=(
            "Category hierarchy; one bullet row per unique combination. Omit to "
            "keep the saved hierarchy on update; [] clears it."
        ),
        max_length=20,
    )
    filters: list[FilterConfig] | None = Field(None, max_length=100)
    time_range: str | None = Field(
        None,
        min_length=1,
        max_length=1000,
        description=(
            f"Superset time range, e.g. 'Last 30 days' or {EXPLICIT_RANGE_EXAMPLE}"
        ),
    )
    row_limit: int = Field(
        10000,
        ge=1,
        le=50000,
        description="Maximum bullet rows",
    )
    order_by: list[SortByConfig] = Field(
        default_factory=list,
        validation_alias=AliasChoices("order_by", "orderby", "order_by_cols"),
        max_length=20,
        description="Row order by a dimension name or the metric output label/name",
    )

    # Presentation fields map one-for-one onto Bullet/transformProps.ts controls.
    ranges: list[float] = Field(
        default_factory=list,
        max_length=100,
        description="Qualitative range thresholds shaded behind the measure",
    )
    range_labels: list[str] = Field(
        default_factory=list,
        validation_alias=AliasChoices("range_labels", "rangeLabels"),
        max_length=100,
    )
    markers: list[float] = Field(
        default_factory=list,
        max_length=100,
        description="Target values drawn as point markers",
    )
    marker_labels: list[str] = Field(
        default_factory=list,
        validation_alias=AliasChoices("marker_labels", "markerLabels"),
        max_length=100,
    )
    marker_lines: list[float] = Field(
        default_factory=list,
        validation_alias=AliasChoices("marker_lines", "markerLines"),
        max_length=100,
        description="Reference values drawn as vertical lines",
    )
    marker_line_labels: list[str] = Field(
        default_factory=list,
        validation_alias=AliasChoices("marker_line_labels", "markerLineLabels"),
        max_length=100,
    )
    y_axis_format: str = Field(
        "SMART_NUMBER",
        validation_alias=AliasChoices("y_axis_format", "yAxisFormat"),
        max_length=100,
    )
    show_labels: bool = Field(
        False,
        validation_alias=AliasChoices("show_labels", "showLabels"),
    )
    show_legend: bool = Field(
        False,
        validation_alias=AliasChoices("show_legend", "showLegend"),
    )

    @staticmethod
    def _native_metric_label(value: dict[str, Any]) -> Any:
        """Derive the output label used by native metrics and metric sorts."""
        return value.get("label") or (
            value.get("sqlExpression") if value.get("expressionType") == "SQL" else None
        )

    @classmethod
    def _adapt_native_metric(cls, value: Any) -> Any:
        """Translate QueryFormMetric shapes into the shared ColumnRef contract."""
        if isinstance(value, str):
            return {"name": value, "saved_metric": True}
        if not isinstance(value, dict):
            return value
        if "expressionType" not in value:
            # QueryObject's documented legacy saved-metric representation is a
            # label-only object. Keep this adapter deliberately narrow: objects
            # carrying ad-hoc fields must declare expressionType explicitly, and
            # semantic ColumnRef objects continue through normal validation.
            if set(value) == {"label"}:
                label = value["label"]
                if not isinstance(label, str) or not label or len(label) > 255:
                    raise ValueError(
                        "legacy saved metric label must be a non-empty string of "
                        "at most 255 characters"
                    )
                return {"name": label, "saved_metric": True}
            return value
        expression_type = value.get("expressionType")
        if expression_type == "SQL":
            return {
                "sql_expression": value.get("sqlExpression"),
                "label": cls._native_metric_label(value),
            }
        if expression_type != "SIMPLE":
            raise ValueError("metric.expressionType must be 'SIMPLE' or 'SQL'")
        column = value.get("column")
        if isinstance(column, dict):
            name = column.get("column_name")
        else:
            name = column
        return {
            "name": name,
            "aggregate": value.get("aggregate"),
            "label": value.get("label"),
        }

    @staticmethod
    def _canonical_dimension_alias(value: Any, field_name: str) -> list[str]:
        """Canonicalize semantic/native dimension aliases for conflict checks."""
        if not isinstance(value, list):
            raise ValueError(f"{field_name} must be an array")
        canonical: list[str] = []
        for index, item in enumerate(value):
            name: str | None
            if isinstance(item, str):
                name = item
            elif isinstance(item, ColumnRef):
                name = item.name
            elif isinstance(item, dict):
                name = next(
                    (
                        item[key]
                        for key in ("name", "column_name", "column")
                        if isinstance(item.get(key), str)
                    ),
                    None,
                )
            else:
                name = None
            if not name:
                raise ValueError(
                    f"{field_name}[{index}] must identify a physical column"
                )
            canonical.append(name)
        return canonical

    @classmethod
    def _adapt_native_order_by(cls, value: Any) -> Any:  # noqa: C901
        if value is None:
            return []
        if not isinstance(value, list):
            raise ValueError("order_by must be an array")
        result: list[Any] = []
        for index, entry in enumerate(value):
            if isinstance(entry, str):
                if len(entry) > 2000:
                    raise ValueError(f"order_by[{index}] is too long")
                try:
                    entry = json.loads(entry)
                except json.JSONDecodeError:
                    # A bare output/column name is the ergonomic typed form.
                    result.append({"column": entry, "ascending": False})
                    continue
            if isinstance(entry, dict):
                result.append(entry)
                continue
            if not isinstance(entry, (list, tuple)) or len(entry) != 2:
                raise ValueError(
                    f"order_by[{index}] must be [column, ascending_boolean]"
                )
            target, ascending = entry
            if isinstance(target, dict):
                target = cls._native_metric_label(target) or target.get("metric_name")
            if not isinstance(target, str) or not target:
                raise ValueError(f"order_by[{index}] needs a column or metric label")
            if not isinstance(ascending, bool):
                raise ValueError(f"order_by[{index}] ascending value must be boolean")
            result.append({"column": target, "ascending": ascending})
        return result

    @staticmethod
    def _adapt_native_filters(data: dict[str, Any]) -> None:  # noqa: C901
        if "adhoc_filters" not in data:
            return
        if "filters" in data:
            raise ValueError("Use either filters or native adhoc_filters, not both")
        raw_filters = data.pop("adhoc_filters")
        if not isinstance(raw_filters, list):
            raise ValueError("adhoc_filters must be an array")
        filters: list[dict[str, Any]] = []
        temporal_pairs: list[tuple[str, str]] = []
        inert_subjects: set[str] = set()
        for index, raw_filter in enumerate(raw_filters):
            if not isinstance(raw_filter, dict):
                raise ValueError(f"adhoc_filters[{index}] must be an object")
            if raw_filter.get("expressionType") != "SIMPLE":
                raise ValueError(
                    f"adhoc_filters[{index}] must use expressionType='SIMPLE'"
                )
            if raw_filter.get("clause") not in (None, "WHERE"):
                raise ValueError(f"adhoc_filters[{index}] must use clause='WHERE'")
            subject = raw_filter.get("subject")
            operator = raw_filter.get("operator")
            comparator = raw_filter.get("comparator")
            if operator == "TEMPORAL_RANGE":
                if not isinstance(subject, str) or not subject:
                    raise ValueError(
                        f"adhoc_filters[{index}] temporal filter needs subject"
                    )
                if not isinstance(comparator, str) or not comparator:
                    raise ValueError(
                        f"adhoc_filters[{index}] temporal filter needs a range"
                    )
                if comparator.casefold() == "no filter":
                    inert_subjects.add(subject)
                else:
                    temporal_pairs.append((subject, comparator))
                continue
            if not isinstance(operator, str):
                raise ValueError(f"adhoc_filters[{index}] needs an operator")
            operator_map = {
                "==": "=",
                "EQUALS": "=",
                "NOT_EQUALS": "!=",
                "LESS_THAN": "<",
                "LESS_THAN_OR_EQUAL": "<=",
                "GREATER_THAN": ">",
                "GREATER_THAN_OR_EQUAL": ">=",
                "NOT_IN": "NOT IN",
                "IS_NULL": "IS NULL",
                "IS_NOT_NULL": "IS NOT NULL",
            }
            operator = operator_map.get(operator, operator)
            filters.append({"column": subject, "op": operator, "value": comparator})
        if len(temporal_pairs) > 1:
            raise ValueError(
                "Multiple active native temporal filters cannot be represented by "
                "a single temporal_column/time_range pair"
            )
        if temporal_pairs:
            subject, comparator = temporal_pairs[0]
            if data.get("temporal_column") not in (None, subject) or data.get(
                "time_range"
            ) not in (None, "No filter", comparator):
                raise ValueError(
                    "Native temporal filter conflicts with temporal_column/time_range"
                )
            data["temporal_column"] = subject
            data["time_range"] = comparator
        elif len(inert_subjects) == 1:
            data.setdefault("temporal_column", next(iter(inert_subjects)))
        data["filters"] = filters

    @model_validator(mode="before")
    @classmethod
    def adapt_native_form_data(cls, raw: Any) -> Any:  # noqa: C901
        """Accept recognized saved Bullet form_data and reject ambiguous state."""
        if not isinstance(raw, dict):
            return raw
        data = dict(raw)
        # Null means no hierarchy was supplied, not a conflicting alias or a
        # request to clear saved dimensions. Only an explicit [] clears them.
        for key in ("dimensions", "groupby"):
            if data.get(key) is None:
                data.pop(key, None)
        if "dimensions" in data and "groupby" in data:
            dimensions = cls._canonical_dimension_alias(
                data["dimensions"], "dimensions"
            )
            groupby = cls._canonical_dimension_alias(data["groupby"], "groupby")
            if dimensions != groupby:
                raise ValueError(
                    "Conflicting Bullet dimension aliases: 'dimensions' and "
                    "native 'groupby' must identify the same physical columns in "
                    "the same order; provide only one or make them equivalent"
                )
            # Avoid relying on AliasChoices precedence or JSON key order.
            data.pop("groupby")
        # The request normalizer maps viz_type to chart_type before this model
        # runs and records native provenance with the shared marker instead.
        native_marker = data.pop(_NATIVE_FORM_DATA_MARKER, False)
        if data.get("viz_type") == "bullet" or native_marker is True:
            from superset.mcp_service.chart.preview_utils import (
                _bullet_numeric_control_tokens,
            )

            data.setdefault("chart_type", "bullet")
            data.pop("viz_type", None)
            # Saved Explore controls are lenient; newly authored typed lists
            # still undergo the strict List[float] validation below.
            for control in ("ranges", "markers", "marker_lines"):
                if control in data:
                    data[control] = _bullet_numeric_control_tokens(
                        data[control], control
                    )
        for key in (
            "annotation_layers",
            "dashboards",
            "datasource",
            "datasource_id",
            "datasource_type",
            "extra_form_data",
            "slice_id",
            "slice_name",
        ):
            data.pop(key, None)

        if (marker_key := "_mcp_dashboard_time_filter_subject") in data:
            marker = data.pop(marker_key)
            if not isinstance(marker, str) or not marker:
                raise ValueError(f"{marker_key} must be a physical column name")
            raw_filters = data.get("adhoc_filters")
            if not isinstance(raw_filters, list):
                raise ValueError(
                    f"{marker_key} requires an adhoc_filters array containing its "
                    "generated binding"
                )
            provenance_matches = [
                filter_
                for filter_ in raw_filters
                if isinstance(filter_, dict)
                and filter_.get("subject") == marker
                and filter_.get("operator") == "TEMPORAL_RANGE"
            ]
            if len(provenance_matches) != 1:
                raise ValueError(
                    f"{marker_key} must match exactly one TEMPORAL_RANGE filter "
                    f"for subject {marker!r}; found {len(provenance_matches)}"
                )
            data.setdefault("temporal_column", marker)

        if "metric" in data:
            data["metric"] = cls._adapt_native_metric(data["metric"])
        for key in ("groupby", "dimensions"):
            if key in data:
                if not isinstance(data[key], list):
                    raise ValueError(f"{key} must be an array")
                data[key] = [
                    {"name": item} if isinstance(item, str) else item
                    for item in data[key]
                ]
        # Native extractQueryFields concatenates orderby and order_by_cols in
        # key order; AliasChoices would keep only the first alias present.
        order_keys = [
            key for key in data if key in ("order_by", "orderby", "order_by_cols")
        ]
        if order_keys:
            ordering: list[Any] = []
            for key in order_keys:
                ordering.extend(cls._adapt_native_order_by(data.pop(key)))
            data["order_by"] = ordering
        cls._adapt_native_filters(data)
        return data

    @field_validator("ranges", "markers", "marker_lines", mode="before")
    @classmethod
    def tokenize_native_numeric_lists(cls, value: Any) -> Any:
        """Parse numeric controls without creating values for empty tokens."""
        if value is None:
            return []
        if isinstance(value, str):
            return [token.strip() for token in value.split(",") if token.strip()]
        return value

    @field_validator(
        "range_labels", "marker_labels", "marker_line_labels", mode="before"
    )
    @classmethod
    def tokenize_native_label_lists(cls, value: Any) -> Any:
        """Parse label controls while preserving positional empty tokens."""
        if value is None or value == "":
            return []
        if isinstance(value, str):
            return [token.strip() for token in value.split(",")]
        return value

    @field_validator("ranges", "markers", "marker_lines")
    @classmethod
    def reject_non_finite_values(cls, values: list[float]) -> list[float]:
        if any(not math.isfinite(value) for value in values):
            raise ValueError("Bullet thresholds and markers must be finite numbers")
        return values

    @field_validator("range_labels", "marker_labels", "marker_line_labels")
    @classmethod
    def validate_presentation_labels(cls, labels: list[str]) -> list[str]:
        result: list[str] = []
        for label in labels:
            if "," in label:
                raise PydanticCustomError(
                    "bullet_label_comma",
                    "Bullet labels cannot contain commas because the frontend "
                    "comma-separated controls have no escaping",
                )
            if label == "":
                result.append("")
                continue
            sanitized = sanitize_user_input(
                label, "Bullet label", max_length=200, allow_empty=True
            )
            result.append(sanitized or "")
        return result

    @field_validator("time_range", mode="before")
    @classmethod
    def sanitize_time_range(cls, value: object) -> object:
        """Sanitize the time range before enforcing its text length limit."""
        if isinstance(value, (bytes, bytearray)):
            value = value.decode()
        if not isinstance(value, str):
            return value
        return sanitize_user_input(
            value, "Time range", max_length=1000, allow_empty=True
        )

    @model_validator(mode="after")
    def validate_roles_and_outputs(self) -> "BulletChartConfig":  # noqa: C901
        dimensions = self.dimensions or []
        seen_names: set[str] = set()
        for index, dimension in enumerate(dimensions):
            _reject_sql_expression_on_dimension(dimension, f"dimensions[{index}]")
            if dimension.saved_metric or dimension.aggregate:
                raise ValueError(
                    f"dimensions[{index}] must be a physical dimension, not a metric"
                )
            name = dimension.name or ""
            if name in seen_names:
                raise ValueError(f"Duplicate Bullet dimension: {name!r}")
            seen_names.add(name)

        # ``map_bullet_config`` deliberately emits physical groupby names. The
        # frontend therefore reads dimension results under those names even when
        # a friendly ``ColumnRef.label`` was supplied. Only the metric is emitted
        # with an output alias. Keep validation aligned with those actual result
        # fields instead of treating dimension display labels as SQL aliases.
        if self.dimensions is None and self._inherited_groupby is not None:
            # An omitted hierarchy keeps the saved native dimensions, whose
            # query output labels share the result row with the metric.
            from superset.mcp_service.chart.chart_helpers import _column_label

            seen_names = {
                label
                for dimension in self._inherited_groupby
                if (label := _column_label(dimension))
            }
        if (metric_output := _bullet_metric_output_label(self.metric)) in seen_names:
            raise ValueError(
                f"Bullet metric output label {metric_output!r} conflicts with a "
                "dimension (its physical output name); provide a unique metric label"
            )

        if self.dimensions is None and self._inherited_groupby is None:
            # Partial updates resolve the saved hierarchy before mapping.
            # Creation validates with an empty hierarchy in map_bullet_config.
            return self
        resolved_order: list[tuple[str, int | None]] = []
        for item in self.order_by:
            try:
                resolved_order.append(
                    resolve_bullet_order_target(
                        item.column, self.order_dimensions, self.metric
                    )
                )
            except ValueError as ex:
                raise ValueError(
                    f"order_by must reference a Bullet dimension or metric output; {ex}"
                ) from ex
        if len(resolved_order) != len(set(resolved_order)):
            raise ValueError("order_by cannot contain duplicate outputs")
        return self


DEFAULT_HISTOGRAM_BINS: int = 5


class HistogramChartConfig(BaseChartConfig):
    """Config for histogram charts (viz_type ``histogram_v2``)."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    chart_type: Literal["histogram"] = "histogram"
    column: ColumnRef = Field(
        ...,
        description="Numeric column to bin (a physical dataset column)",
    )
    groupby: list[ColumnRef] | None = Field(
        None,
        description="Optional dimensions to split the distribution into series",
    )
    bins: int = Field(
        DEFAULT_HISTOGRAM_BINS, description="Number of histogram bins", ge=1, le=1000
    )
    normalize: bool = Field(False, description="Normalize bin counts to proportions")
    cumulative: bool = Field(False, description="Accumulate bin counts left to right")
    filters: list[FilterConfig] | None = Field(
        None,
        description="Structured filters (column/op/value). "
        "Do NOT use adhoc_filters or raw SQL expressions.",
    )
    row_limit: int = Field(10000, description="Max rows sampled", ge=1, le=100000)

    @model_validator(mode="after")
    def reject_metric_style_column(self) -> "HistogramChartConfig":
        """The binned column is a physical column, not a metric."""
        _reject_sql_expression_on_dimension(self.column, "column")
        if self.column and self.column.saved_metric:
            raise ValueError(
                "column cannot use saved_metric=True; histograms bin a "
                "physical numeric column"
            )
        for i, col in enumerate(self.groupby or []):
            _reject_sql_expression_on_dimension(col, f"groupby[{i}]")
            if col.saved_metric:
                raise ValueError(
                    f"groupby[{i}] cannot use saved_metric=True; "
                    "saved metrics are not dimensions"
                )
        return self


class BoxPlotChartConfig(BaseChartConfig):
    """Config for box plot charts (viz_type ``box_plot``)."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    chart_type: Literal["box_plot"] = "box_plot"
    metrics: list[ColumnRef] = Field(
        ...,
        min_length=1,
        description="Metrics whose distributions are plotted (use aggregate "
        "e.g. AVG, SUM for ad-hoc, or saved_metric=True for saved metrics)",
    )
    distribute_across: list[ColumnRef] = Field(
        ...,
        min_length=1,
        validation_alias=AliasChoices("distribute_across", "columns"),
        description="Columns whose distinct values form the SAMPLES inside "
        "each box (typically a temporal column such as month) — the "
        "distribution is computed across these values; maps to the "
        "frontend's 'Distribute across' control (form_data 'columns'). "
        "This does NOT split boxes; use 'dimensions' for that.",
    )
    dimensions: list[ColumnRef] | None = Field(
        None,
        validation_alias=AliasChoices("dimensions", "groupby"),
        description="Columns whose values split the chart into boxes — one "
        "box per value on the x-axis (form_data 'groupby'). Omit for a "
        "single box showing each metric's overall distribution.",
    )
    whisker_type: Literal["tukey", "min_max", "percentile"] = Field(
        "tukey",
        description="Whisker algorithm: 'tukey' (1.5 IQR), 'min_max' (no "
        "outliers), or 'percentile' (requires percentile_low/percentile_high)",
    )
    percentile_low: int | None = Field(
        None, description="Lower whisker percentile (0-100)", ge=0, le=100
    )
    percentile_high: int | None = Field(
        None, description="Upper whisker percentile (0-100)", ge=0, le=100
    )
    filters: list[FilterConfig] | None = Field(
        None,
        description="Structured filters (column/op/value). "
        "Do NOT use adhoc_filters or raw SQL expressions.",
    )
    row_limit: int = Field(
        10000,
        description="Max grouped rows (frontend shared default)",
        ge=1,
        le=50000,
    )
    number_format: str = Field("SMART_NUMBER", max_length=50)
    date_format: str = Field("smart_date", max_length=50)

    @model_validator(mode="before")
    @classmethod
    def accept_frontend_whisker_options(cls, data: Any) -> Any:
        """Translate the frontend's whiskerOptions strings ('Tukey',
        'Min/max (no outliers)', '<low>/<high> percentiles') so configs
        copied from existing Superset form_data are accepted rather than
        refused."""
        if isinstance(data, dict) and "whiskerOptions" in data:
            raw = str(data.pop("whiskerOptions"))
            if "whisker_type" in data:
                # Explicit whisker_type wins; the alias is consumed so the
                # unknown-field check doesn't reject the request.
                return data
            if raw == "Tukey":
                data["whisker_type"] = "tukey"
            elif raw == "Min/max (no outliers)":
                data["whisker_type"] = "min_max"
            else:
                match = re.fullmatch(r"(\d{1,3})/(\d{1,3}) percentiles", raw)
                if not match:
                    raise ValueError(
                        f"Unsupported whiskerOptions value: {raw!r}. Use "
                        "whisker_type ('tukey'|'min_max'|'percentile') instead."
                    )
                data["whisker_type"] = "percentile"
                data.setdefault("percentile_low", int(match.group(1)))
                data.setdefault("percentile_high", int(match.group(2)))
        return data

    @model_validator(mode="after")
    def validate_percentiles_and_dimensions(self) -> "BoxPlotChartConfig":
        if self.whisker_type == "percentile":
            if self.percentile_low is None or self.percentile_high is None:
                raise ValueError(
                    "whisker_type='percentile' requires both percentile_low "
                    "and percentile_high"
                )
            if self.percentile_low >= self.percentile_high:
                raise ValueError("percentile_low must be less than percentile_high")
        elif self.percentile_low is not None or self.percentile_high is not None:
            raise ValueError(
                "percentile_low/percentile_high only apply when "
                "whisker_type='percentile'"
            )
        for i, col in enumerate(self.distribute_across):
            _reject_sql_expression_on_dimension(col, f"distribute_across[{i}]")
            if col.saved_metric:
                raise ValueError(
                    f"distribute_across[{i}] cannot use saved_metric=True; "
                    "saved metrics belong in the 'metrics' field"
                )
        for i, col in enumerate(self.dimensions or []):
            _reject_sql_expression_on_dimension(col, f"dimensions[{i}]")
            if col.saved_metric:
                raise ValueError(
                    f"dimensions[{i}] cannot use saved_metric=True; "
                    "saved metrics belong in the 'metrics' field"
                )
        return self


class WaterfallChartConfig(BaseChartConfig):
    """Config for waterfall charts (viz_type ``waterfall``)."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    chart_type: Literal["waterfall"] = "waterfall"
    x_axis: ColumnRef = Field(
        ...,
        description="Category or period column along the x-axis (often "
        "temporal, e.g. month); each value is one waterfall step",
    )
    metric: ColumnRef = Field(
        ...,
        description="Metric whose per-step change is plotted (use aggregate "
        "e.g. SUM for ad-hoc, or saved_metric=True for a saved metric)",
    )
    breakdown: ColumnRef | None = Field(
        None,
        validation_alias=AliasChoices("breakdown", "groupby"),
        description="Optional single category column that breaks each "
        "x-axis period into per-category steps (form_data 'groupby'; the "
        "frontend Breakdowns control is single-select)",
    )
    time_grain: TimeGrain | None = Field(
        None,
        description="Time bucket for a temporal x_axis (PT1H, P1D, P1W, "
        "P1M, P1Y); each bucket becomes one waterfall step. Ignored for a "
        "non-temporal x_axis.",
        validation_alias=AliasChoices("time_grain", "time_grain_sqla"),
    )
    show_total: bool = Field(
        True, description="Append a total bar per period (frontend default)"
    )
    show_legend: bool = Field(
        False, description="Show the legend (frontend default: off)"
    )
    increase_label: str = Field("Increase", max_length=50)
    decrease_label: str = Field("Decrease", max_length=50)
    total_label: str = Field("Total", max_length=50)
    x_axis_time_format: str = Field(
        "smart_date",
        description="Time format for a temporal x-axis (e.g. 'smart_date', '%Y-%m-%d')",
        max_length=50,
    )
    y_axis_format: str = Field("SMART_NUMBER", max_length=50)
    currency_format: CurrencyFormat | None = Field(
        None,
        description="Currency symbol applied to the metric value",
    )
    filters: list[FilterConfig] | None = Field(
        None,
        description="Structured filters (column/op/value). "
        "Do NOT use adhoc_filters or raw SQL expressions.",
    )
    row_limit: int = Field(
        10000,
        description="Max grouped rows (frontend shared default)",
        ge=1,
        le=50000,
    )

    @model_validator(mode="before")
    @classmethod
    def unwrap_list_breakdown(cls, data: Any) -> Any:
        """Accept the native form_data shape where ``groupby`` is a list.

        The frontend Breakdowns control is single-select but stores its value
        as a one-item list (e.g. ``["region"]``), so a config round-tripped
        from existing waterfall form_data sends a list. Unwrap a length-1
        list to the single value; reject longer lists rather than silently
        dropping breakdowns. Native form_data also names physical columns as
        bare strings, so a bare string in groupby/breakdown/x_axis is coerced to
        ``{"name": ...}``.
        """

        def _coerce(value: Any) -> Any:
            if isinstance(value, list):
                if len(value) > 1:
                    raise ValueError(
                        "waterfall breakdown is single-select; pass at most one column"
                    )
                value = value[0] if value else None
            if isinstance(value, str):
                return {"name": value}
            return value

        if isinstance(data, dict):
            for key in ("groupby", "breakdown"):
                if key in data:
                    data[key] = _coerce(data[key])
            # x_axis is a bare column name in native form_data too.
            if isinstance(data.get("x_axis"), str):
                data["x_axis"] = {"name": data["x_axis"]}
        return data

    @model_validator(mode="after")
    def reject_metric_style_dimensions(self) -> "WaterfallChartConfig":
        """x_axis and breakdown are dimensions, not metrics."""
        for ref, field_name in ((self.x_axis, "x_axis"), (self.breakdown, "breakdown")):
            if ref is None:
                continue
            _reject_sql_expression_on_dimension(ref, field_name)
            if ref.saved_metric:
                raise ValueError(
                    f"{field_name} cannot use saved_metric=True; "
                    "saved metrics belong in the 'metric' field"
                )
        return self


class GanttChartConfig(BaseChartConfig):
    """Typed contract for the ECharts Gantt visualization.

    The field names intentionally describe Gantt semantics while validation
    aliases accept the native keys used by ``Gantt/buildQuery.ts`` and saved
    Explore ``form_data``.
    """

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    chart_type: Literal["gantt"] = "gantt"
    start_time: ColumnRef = Field(
        ...,
        description="Temporal column containing each task's start timestamp",
        validation_alias=AliasChoices("start_time", "startTime", "start"),
    )
    end_time: ColumnRef = Field(
        ...,
        description="Temporal column containing each task's end timestamp",
        validation_alias=AliasChoices("end_time", "endTime", "end"),
    )
    category: ColumnRef = Field(
        ...,
        description=(
            "Task/category dimension shown as the Gantt row label (native y_axis)"
        ),
        validation_alias=AliasChoices("category", "task", "y_axis", "yAxis"),
    )
    series: ColumnRef | None = Field(
        None,
        description="Optional dimension used for color series and legend entries",
    )
    subcategories: bool = Field(
        False,
        description=(
            "Split each category into separate rows for series values; requires series"
        ),
    )
    tooltip_columns: list[ColumnRef] = Field(
        default_factory=list,
        description="Additional physical columns included in task tooltips",
        max_length=50,
    )
    tooltip_metrics: list[ColumnRef] = Field(
        default_factory=list,
        description=("Additional aggregate or saved metrics included in task tooltips"),
        max_length=50,
    )
    order_by: list[GanttSortByConfig] = Field(
        default_factory=list,
        description=(
            "Stable task ordering. Native order_by_cols JSON pairs are also "
            "accepted for saved-form-data round trips."
        ),
        validation_alias=AliasChoices("order_by", "order_by_cols"),
        max_length=100,
    )
    filters: list[FilterConfig] | None = Field(
        None,
        description=(
            "Structured filters (column/op/value). Native SIMPLE adhoc_filters "
            "are adapted; free-form SQL filters are rejected."
        ),
    )
    time_range: str | None = Field(
        None,
        max_length=1000,
        description=(
            "Optional bounded Superset time range applied to the chart, such as "
            f"'Last 30 days' or {EXPLICIT_RANGE_EXAMPLE}"
        ),
    )
    row_limit: int = Field(
        10000,
        ge=1,
        le=50000,
        description="Maximum number of task rows returned",
    )

    # Presentation controls read by Gantt/transformProps.ts.
    color_scheme: str | None = Field(None, max_length=100)
    show_legend: bool = True
    legend_orientation: LEGEND_POSITION_LITERAL = Field(
        "top",
        validation_alias=AliasChoices("legend_orientation", "legendOrientation"),
    )
    legend_type: Literal["plain", "scroll"] = Field(
        "scroll",
        validation_alias=AliasChoices("legend_type", "legendType"),
    )
    legend_margin: int | None = Field(
        None,
        ge=0,
        le=1000,
        validation_alias=AliasChoices("legend_margin", "legendMargin"),
    )
    legend_sort: Literal["asc", "desc"] | None = Field(
        None,
        validation_alias=AliasChoices("legend_sort", "legendSort"),
    )
    zoomable: bool = False
    show_extra_controls: bool = False
    x_axis_time_bounds: tuple[str | None, str | None] | None = Field(
        None,
        description="Optional daily HH:MM:SS lower/upper bounds for the time axis",
    )
    x_axis_time_format: str = Field("smart_date", max_length=100)
    tooltip_time_format: str = Field(
        "smart_date",
        max_length=100,
        validation_alias=AliasChoices("tooltip_time_format", "tooltipTimeFormat"),
    )
    tooltip_values_format: str = Field(
        "SMART_NUMBER",
        max_length=100,
        validation_alias=AliasChoices("tooltip_values_format", "tooltipValuesFormat"),
    )
    x_axis_title: str | None = Field(None, max_length=200)
    x_axis_title_margin: int | None = Field(None, ge=0, le=1000)
    y_axis_title: str | None = Field(None, max_length=200)
    y_axis_title_margin: int | None = Field(None, ge=0, le=1000)

    @model_validator(mode="before")
    @classmethod
    def adapt_native_form_data(cls, raw: Any) -> Any:  # noqa: C901
        """Adapt bounded, recognized native Gantt form data without typo drops."""
        if not isinstance(raw, dict):
            return raw
        data = dict(raw)

        if "y_axis_title_position" in data:
            raise ValueError(
                "y_axis_title_position is unsupported by Gantt; the frontend "
                "always centers the Y-axis title"
            )

        # Request normalization maps viz_type before this validator, while direct
        # model validation may still carry the native discriminator.
        if data.get("viz_type") == "gantt_chart":
            data.setdefault("chart_type", "gantt")
            data.pop("viz_type", None)
        if data.get("chart_type") == "gantt_chart":
            data["chart_type"] = "gantt"

        # Saved chart transport metadata is not visualization configuration.
        # Keep this allowlist deliberately narrow so misspelled controls still fail.
        for key in (
            "annotation_layers",
            "dashboards",
            "datasource",
            "extra_form_data",
            "slice_id",
            "slice_name",
        ):
            data.pop(key, None)

        marker_key = "_mcp_dashboard_time_filter_subject"
        marker_present = marker_key in data
        marker = data.pop(marker_key, None)
        if marker_present and (not isinstance(marker, str) or not marker):
            raise ValueError(f"{marker_key} must be a non-empty physical column name")

        for key in (
            "start_time",
            "startTime",
            "start",
            "end_time",
            "endTime",
            "end",
            "category",
            "task",
            "y_axis",
            "yAxis",
            "series",
        ):
            if isinstance(data.get(key), str):
                data[key] = {"name": data[key]}

        for key in ("tooltip_columns",):
            if key in data and isinstance(data[key], list):
                data[key] = [
                    {"name": item} if isinstance(item, str) else item
                    for item in data[key]
                ]
        if isinstance(data.get("tooltip_metrics"), list):
            data["tooltip_metrics"] = [
                cls._adapt_native_tooltip_metric(item, index)
                for index, item in enumerate(data["tooltip_metrics"])
            ]

        if "adhoc_filters" in data:
            if "filters" in data:
                raise ValueError(
                    "Use either filters or native adhoc_filters for Gantt, not both"
                )
            native_filters = data.pop("adhoc_filters")
            if not isinstance(native_filters, list):
                raise ValueError("adhoc_filters must be an array")
            if len(native_filters) > 100:
                raise ValueError("adhoc_filters accepts at most 100 entries")
            filters: list[dict[str, Any]] = []
            temporal_filters: list[tuple[int, str, Any]] = []
            allowed_filter_keys = {
                "clause",
                "comparator",
                "datasourceWarning",
                "expressionType",
                "filterOptionName",
                "isExtra",
                "isNew",
                "operator",
                "operatorId",
                "sqlExpression",
                "subject",
            }
            for index, native_filter in enumerate(native_filters):
                if not isinstance(native_filter, dict):
                    raise ValueError(f"adhoc_filters[{index}] must be an object")
                if native_filter.get("expressionType") != "SIMPLE":
                    raise ValueError(
                        f"adhoc_filters[{index}] must use expressionType='SIMPLE'; "
                        "free-form SQL filters are not supported by typed Gantt"
                    )
                unknown_filter_keys = set(native_filter) - allowed_filter_keys
                if unknown_filter_keys:
                    raise ValueError(
                        f"adhoc_filters[{index}] has unsupported fields: "
                        f"{', '.join(sorted(unknown_filter_keys))}"
                    )
                if native_filter.get("clause") not in (None, "WHERE"):
                    raise ValueError(f"adhoc_filters[{index}] must use clause='WHERE'")
                for metadata_key in ("isExtra", "isNew", "datasourceWarning"):
                    metadata_value = native_filter.get(metadata_key)
                    if metadata_value is not None and not isinstance(
                        metadata_value, bool
                    ):
                        raise ValueError(
                            f"adhoc_filters[{index}].{metadata_key} must be boolean"
                        )
                for metadata_key, max_length in (
                    ("filterOptionName", 500),
                    ("operatorId", 100),
                ):
                    metadata_value = native_filter.get(metadata_key)
                    if metadata_value is not None and (
                        not isinstance(metadata_value, str)
                        or not metadata_value
                        or len(metadata_value) > max_length
                    ):
                        raise ValueError(
                            f"adhoc_filters[{index}].{metadata_key} must be a "
                            "non-empty string"
                        )
                if native_filter.get("sqlExpression") is not None:
                    raise ValueError(
                        f"adhoc_filters[{index}].sqlExpression must be null for "
                        "expressionType='SIMPLE'"
                    )
                subject = native_filter.get("subject")
                operator = native_filter.get("operator")
                operator_id = native_filter.get("operatorId")
                comparator = native_filter.get("comparator")
                if not isinstance(operator, str) or not operator:
                    raise ValueError(
                        f"adhoc_filters[{index}].operator must be a non-empty string"
                    )
                operator_id_map: dict[str, str | None] = {
                    "EQUALS": "==",
                    "NOT_EQUALS": "!=",
                    "LESS_THAN": "<",
                    "LESS_THAN_OR_EQUAL": "<=",
                    "GREATER_THAN": ">",
                    "GREATER_THAN_OR_EQUAL": ">=",
                    "IN": "IN",
                    "NOT_IN": "NOT IN",
                    "LIKE": "LIKE",
                    "ILIKE": "ILIKE",
                    "IS_NOT_NULL": "IS NOT NULL",
                    "IS_NULL": "IS NULL",
                    "TEMPORAL_RANGE": "TEMPORAL_RANGE",
                    # These are real Explore operator IDs, but FilterConfig and
                    # the shared query-filter contract cannot represent them
                    # without changing their meaning. Reject them explicitly.
                    "LATEST_PARTITION": None,
                    "IS_TRUE": None,
                    "IS_FALSE": None,
                    "CONTAINS_ANY": None,
                    "CONTAINS_ALL": None,
                    "IS_EMPTY": None,
                    "IS_NOT_EMPTY": None,
                    "LENGTH_EQUALS": None,
                    "LENGTH_GREATER_THAN": None,
                    "LENGTH_LESS_THAN": None,
                    "LENGTH_GREATER_THAN_OR_EQUALS": None,
                    "LENGTH_LESS_THAN_OR_EQUALS": None,
                }
                if operator_id is not None:
                    if operator_id not in operator_id_map:
                        raise ValueError(
                            f"adhoc_filters[{index}].operatorId {operator_id!r} "
                            "is not a recognized Explore operator ID"
                        )
                    expected_operator = operator_id_map[operator_id]
                    if expected_operator is None:
                        raise ValueError(
                            f"adhoc_filters[{index}].operatorId {operator_id!r} "
                            "is not supported by typed Gantt filters"
                        )
                    if operator != expected_operator:
                        raise ValueError(
                            f"adhoc_filters[{index}] has contradictory operator "
                            f"{operator!r} for operatorId {operator_id!r}; expected "
                            f"{expected_operator!r}"
                        )

                supported_operators = {
                    expected
                    for expected in operator_id_map.values()
                    if expected is not None
                } | {"NOT LIKE"}
                if operator not in supported_operators:
                    raise ValueError(
                        f"adhoc_filters[{index}].operator {operator!r} is not "
                        "supported by typed Gantt filters"
                    )
                if operator == "TEMPORAL_RANGE":
                    if not isinstance(subject, str) or not subject:
                        raise ValueError(
                            f"adhoc_filters[{index}] temporal filter needs subject"
                        )
                    if not isinstance(comparator, str) or not comparator:
                        raise ValueError(
                            f"adhoc_filters[{index}] temporal comparator must "
                            "be a non-empty string"
                        )
                    temporal_filters.append((index, subject, comparator))
                    continue
                if not isinstance(subject, str) or not subject:
                    raise ValueError(f"adhoc_filters[{index}] needs subject")
                if operator in {"IS NULL", "IS NOT NULL"}:
                    if comparator is not None:
                        raise ValueError(
                            f"adhoc_filters[{index}] operator {operator!r} must not "
                            "define comparator"
                        )
                elif operator in {"IN", "NOT IN"}:
                    if not isinstance(comparator, list) or not comparator:
                        raise ValueError(
                            f"adhoc_filters[{index}] operator {operator!r} requires "
                            "a non-empty comparator array"
                        )
                elif comparator is None or isinstance(comparator, (dict, list)):
                    raise ValueError(
                        f"adhoc_filters[{index}] operator {operator!r} requires "
                        "a scalar comparator"
                    )
                filters.append(
                    {
                        "column": subject,
                        "op": "=" if operator == "==" else operator,
                        "value": comparator,
                    }
                )
            data["filters"] = filters or None

            if len(temporal_filters) > 1:
                indexes = ", ".join(str(item[0]) for item in temporal_filters)
                raise ValueError(
                    "Typed Gantt supports at most one TEMPORAL_RANGE adhoc filter; "
                    f"found filters at indexes {indexes}"
                )
            if temporal_filters:
                index, subject, comparator = temporal_filters[0]
                configured_subject = data.get("temporal_column")
                if configured_subject is not None and configured_subject != subject:
                    raise ValueError(
                        f"temporal_column conflicts with adhoc_filters[{index}].subject"
                    )
                data["temporal_column"] = subject
                if marker_present and marker != subject:
                    raise ValueError(
                        f"{marker_key} conflicts with adhoc_filters[{index}].subject"
                    )
                if comparator not in (None, "", "No filter"):
                    configured_range = data.get("time_range")
                    if configured_range is not None and configured_range != comparator:
                        raise ValueError(
                            "time_range conflicts with "
                            f"adhoc_filters[{index}].comparator"
                        )
                    data["time_range"] = comparator
            elif marker_present:
                raise ValueError(
                    f"{marker_key} requires a matching TEMPORAL_RANGE adhoc filter"
                )
        elif marker_present:
            raise ValueError(
                f"{marker_key} requires a matching TEMPORAL_RANGE adhoc filter"
            )
        return data

    @staticmethod
    def _adapt_native_tooltip_metric(metric: Any, index: int) -> Any:  # noqa: C901
        """Convert one bounded native QueryFormMetric into a typed metric ref."""
        if isinstance(metric, str):
            return {"name": metric, "saved_metric": True}
        if not isinstance(metric, dict):
            raise ValueError(
                f"tooltip_metrics[{index}] must be a saved metric name or object"
            )
        # Typed ColumnRef objects do not carry the frontend discriminator and
        # must continue through normal Pydantic validation unchanged.
        if "expressionType" not in metric:
            return metric

        allowed_keys = {
            "aggregate",
            "column",
            "datasourceWarning",
            "expressionType",
            "hasCustomLabel",
            "isNew",
            "label",
            "optionName",
            "sqlExpression",
        }
        if unknown := set(metric) - allowed_keys:
            raise ValueError(
                f"tooltip_metrics[{index}] has unsupported fields: "
                f"{', '.join(sorted(unknown))}"
            )
        option_name = metric.get("optionName")
        if option_name is not None and (
            not isinstance(option_name, str)
            or not option_name
            or len(option_name) > 500
        ):
            raise ValueError(
                f"tooltip_metrics[{index}].optionName must be a non-empty string"
            )
        datasource_warning = metric.get("datasourceWarning")
        if datasource_warning is not None and not isinstance(datasource_warning, bool):
            raise ValueError(
                f"tooltip_metrics[{index}].datasourceWarning must be boolean"
            )
        custom_label = metric.get("hasCustomLabel")
        if custom_label is not None and not isinstance(custom_label, bool):
            raise ValueError(f"tooltip_metrics[{index}].hasCustomLabel must be boolean")
        is_new = metric.get("isNew")
        if is_new is not None and not isinstance(is_new, bool):
            raise ValueError(f"tooltip_metrics[{index}].isNew must be boolean")

        expression_type = metric.get("expressionType")
        label = metric.get("label")
        if label is not None and (not isinstance(label, str) or not label):
            raise ValueError(
                f"tooltip_metrics[{index}].label must be a non-empty string"
            )
        if expression_type == "SIMPLE":
            aggregate = metric.get("aggregate")
            column = metric.get("column")
            if not isinstance(aggregate, str) or not aggregate:
                raise ValueError(
                    f"tooltip_metrics[{index}] SIMPLE metric needs aggregate"
                )
            if not isinstance(column, dict):
                raise ValueError(f"tooltip_metrics[{index}] SIMPLE metric needs column")
            # QueryFormMetric embeds the selected frontend Column metadata.
            # Keep this allowlist aligned with the frontend Column contract and
            # the additional fields emitted by TableColumn.data.
            allowed_column_keys = {
                "advanced_data_type",
                "certification_details",
                "certified_by",
                "columnName",
                "column_name",
                "database_expression",
                "description",
                "expression",
                "filterBy",
                "filterable",
                "groupby",
                "id",
                "is_certified",
                "is_dttm",
                "optionName",
                "python_date_format",
                "type",
                "type_generic",
                "uuid",
                "value",
                "verbose_name",
                "warning_markdown",
            }
            unknown_column_keys = set(column) - allowed_column_keys
            if unknown_column_keys:
                raise ValueError(
                    f"tooltip_metrics[{index}].column has unsupported fields: "
                    f"{', '.join(sorted(unknown_column_keys))}"
                )
            boolean_fields = {"filterable", "groupby", "is_certified", "is_dttm"}
            for metadata_key in boolean_fields & column.keys():
                if not isinstance(column[metadata_key], bool):
                    raise ValueError(
                        f"tooltip_metrics[{index}].column.{metadata_key} "
                        "must be boolean"
                    )
            if "id" in column and (
                isinstance(column["id"], bool)
                or not isinstance(column["id"], int)
                or column["id"] < 0
            ):
                raise ValueError(
                    f"tooltip_metrics[{index}].column.id must be a non-negative integer"
                )
            if "type_generic" in column:
                type_generic = column["type_generic"]
                if type_generic is not None and (
                    isinstance(type_generic, bool)
                    or not isinstance(type_generic, int)
                    or type_generic not in range(5)
                ):
                    raise ValueError(
                        f"tooltip_metrics[{index}].column.type_generic must be "
                        "null or a GenericDataType value from 0 through 4"
                    )

            nullable_string_fields = {
                "advanced_data_type",
                "certification_details",
                "certified_by",
                "database_expression",
                "description",
                "expression",
                "python_date_format",
                "type",
                "uuid",
                "verbose_name",
                "warning_markdown",
            }
            for metadata_key in nullable_string_fields & column.keys():
                metadata_value = column[metadata_key]
                if metadata_value is not None and (
                    not isinstance(metadata_value, str) or len(metadata_value) > 2000
                ):
                    raise ValueError(
                        f"tooltip_metrics[{index}].column.{metadata_key} must be "
                        "null or a string of at most 2000 characters"
                    )

            string_fields = {
                "columnName",
                "column_name",
                "filterBy",
                "optionName",
                "value",
            }
            for metadata_key in string_fields & column.keys():
                metadata_value = column[metadata_key]
                if (
                    not isinstance(metadata_value, str)
                    or not metadata_value
                    or len(metadata_value) > 2000
                ):
                    raise ValueError(
                        f"tooltip_metrics[{index}].column.{metadata_key} must be "
                        "a non-empty string of at most 2000 characters"
                    )
            column_name = column.get("column_name") or column.get("columnName")
            if not isinstance(column_name, str) or not column_name:
                raise ValueError(f"tooltip_metrics[{index}].column needs column_name")
            if (
                column.get("column_name") is not None
                and column.get("columnName") is not None
                and column["column_name"] != column["columnName"]
            ):
                raise ValueError(
                    f"tooltip_metrics[{index}].column has conflicting column names"
                )
            column_type = column.get("type")
            if isinstance(column_type, str) and len(column_type) > 255:
                raise ValueError(
                    f"tooltip_metrics[{index}].column.type must be at most 255 "
                    "characters"
                )
            if metric.get("sqlExpression") is not None:
                raise ValueError(
                    f"tooltip_metrics[{index}] SIMPLE metric cannot set sqlExpression"
                )
            if custom_label is True and label is None:
                raise ValueError(
                    f"tooltip_metrics[{index}] custom label requires label"
                )
            default_label = f"{aggregate.upper()}({column_name})"
            typed_label = label if custom_label or label != default_label else None
            return {
                "name": column_name,
                "aggregate": aggregate,
                "label": typed_label,
            }
        if expression_type == "SQL":
            sql_expression = metric.get("sqlExpression")
            if not isinstance(sql_expression, str) or not sql_expression:
                raise ValueError(
                    f"tooltip_metrics[{index}] SQL metric needs sqlExpression"
                )
            if metric.get("aggregate") is not None or metric.get("column") is not None:
                raise ValueError(
                    f"tooltip_metrics[{index}] SQL metric cannot set "
                    "aggregate or column"
                )
            if custom_label is True and label is None:
                raise ValueError(
                    f"tooltip_metrics[{index}] custom label requires label"
                )
            # ColumnRef requires an output alias for SQL metrics. The frontend's
            # getMetricLabel uses sqlExpression when no custom label is present,
            # so using that exact fallback keeps the query-result key stable.
            return {"sql_expression": sql_expression, "label": label or sql_expression}
        raise ValueError(
            f"tooltip_metrics[{index}].expressionType must be 'SIMPLE' or 'SQL'"
        )

    @field_validator("start_time", "end_time", "category", "series", mode="before")
    @classmethod
    def coerce_single_column(cls, value: Any) -> Any:
        """Accept native bare physical-column names."""
        return {"name": value} if isinstance(value, str) else value

    @field_validator("tooltip_columns", mode="before")
    @classmethod
    def coerce_tooltip_columns(cls, value: Any) -> Any:
        if not isinstance(value, list):
            return value
        return [{"name": item} if isinstance(item, str) else item for item in value]

    @field_validator("order_by", mode="before")
    @classmethod
    def parse_native_order_by(cls, value: Any) -> Any:
        """Parse the frontend's JSON ``[column, ascending]`` strings safely."""
        if value is None:
            return []
        if not isinstance(value, list):
            raise ValueError("order_by must be an array")
        if len(value) > 100:
            raise ValueError("order_by accepts at most 100 entries")

        from superset.utils import json as utils_json

        parsed: list[Any] = []
        for index, item in enumerate(value):
            if isinstance(item, str):
                if len(item) > 1000:
                    raise ValueError(f"order_by[{index}] is too long")
                try:
                    item = utils_json.loads(item)
                except (TypeError, ValueError) as ex:
                    raise ValueError(f"order_by[{index}] is not valid JSON") from ex
            if isinstance(item, (list, tuple)):
                if (
                    len(item) != 2
                    or not isinstance(item[0], str)
                    or not item[0]
                    or not isinstance(item[1], bool)
                ):
                    raise ValueError(
                        f"order_by[{index}] must be [column, ascending_boolean]"
                    )
                item = {"column": item[0], "ascending": item[1]}
            parsed.append(item)
        return parsed

    @field_validator("time_range")
    @classmethod
    def validate_gantt_time_range(cls, value: str | None) -> str | None:
        return validate_time_range(value)

    @field_validator("x_axis_time_bounds")
    @classmethod
    def validate_time_bounds(
        cls, value: tuple[str | None, str | None] | None
    ) -> tuple[str | None, str | None] | None:
        if value is None:
            return None
        value = (value[0] or None, value[1] or None)
        for bound in value:
            if bound is None:
                continue
            try:
                time.fromisoformat(bound)
            except ValueError as ex:
                raise ValueError("x_axis_time_bounds values must use HH:MM:SS") from ex
            if len(bound) != 8:
                raise ValueError("x_axis_time_bounds values must use HH:MM:SS")
        return value

    @model_validator(mode="after")
    def validate_gantt_roles(self) -> "GanttChartConfig":
        """Keep metric and dimension roles aligned with the frontend controls."""
        dimension_fields: list[tuple[str, ColumnRef | None]] = [
            ("start_time", self.start_time),
            ("end_time", self.end_time),
            ("category", self.category),
            ("series", self.series),
        ]
        dimension_fields.extend(
            (f"tooltip_columns[{index}]", column)
            for index, column in enumerate(self.tooltip_columns)
        )
        for field_name, column in dimension_fields:
            _reject_sql_expression_on_dimension(column, field_name)
            if column is not None and column.saved_metric:
                raise ValueError(
                    f"{field_name} cannot use saved_metric=True; it is a dimension"
                )
            if column is not None and column.aggregate:
                raise ValueError(
                    f"{field_name} cannot define aggregate; it is a dimension"
                )

        for index, metric in enumerate(self.tooltip_metrics):
            if not metric.is_metric:
                raise ValueError(
                    f"tooltip_metrics[{index}] must define aggregate, "
                    "saved_metric=True, or sql_expression"
                )

        _validate_distinct_gantt_roles(
            {
                "start_time": self.start_time.name,
                "end_time": self.end_time.name,
                "category": self.category.name,
            }
        )

        if self.subcategories and self.series is None:
            raise ValueError("subcategories=True requires series")
        if (
            self.series is not None
            and self.series.name is not None
            and self.category.name is not None
            and self.series.name.casefold() == self.category.name.casefold()
        ):
            raise ValueError("series and category must reference different columns")

        order_names = [item.column.casefold() for item in self.order_by]
        if len(order_names) != len(set(order_names)):
            raise ValueError("order_by cannot contain duplicate columns")
        return self


# Discriminated union for runtime validation (not exposed in JSON Schema)
def _omit_inherited_descriptions(schema: dict[str, Any]) -> None:
    """Drop field descriptions the published parent schema already carries.

    The geographic references and filters only tighten bounds on the shared
    ``ColumnRef``/``FilterConfig`` fields, whose descriptions appear in the
    same tool schema.
    """
    for prop in schema.get("properties", {}).values():
        prop.pop("description", None)


class GeographicColumnRef(ColumnRef):
    """Closed ColumnRef for geographic roles."""

    model_config = ConfigDict(
        extra="forbid",
        populate_by_name=True,
        strict=True,
        json_schema_extra=_omit_inherited_descriptions,
    )
    dtype: str | None = Field(None, max_length=128)


GeographicFilterValue = Annotated[str, Field(max_length=1000)] | int | float | bool


class GeographicFilterConfig(FilterConfig):
    """Closed FilterConfig with bounded values."""

    model_config = ConfigDict(
        extra="forbid",
        populate_by_name=True,
        strict=True,
        allow_inf_nan=False,
        json_schema_extra=_omit_inherited_descriptions,
    )
    value: (
        GeographicFilterValue
        | Annotated[list[GeographicFilterValue], Field(max_length=1000)]
        | None
    ) = Field(None, validation_alias=AliasChoices("value", "val"))


class GeographicChartConfig(BaseChartConfig):
    """Bounded controls shared by geographic visualizations."""

    model_config = ConfigDict(extra="forbid", strict=True)
    filters: list[GeographicFilterConfig] | None = Field(None, max_length=100)
    row_limit: int = Field(10000, ge=1, le=10000)
    time_range: str | None = Field(None, max_length=1000)

    @field_validator("time_range")
    @classmethod
    def validate_geographic_time_range(cls, value: str | None) -> str | None:
        """Reject time expressions the query parser would silently ignore."""
        return validate_time_range(value)

    @model_validator(mode="after")
    def validate_geographic_roles(self) -> "GeographicChartConfig":
        """Reject metric dimensions and unaggregated metric roles."""
        for field in ("entity", "latitude", "longitude", "dimension"):
            ref = getattr(self, field, None)
            if ref is not None and (not ref.name or ref.is_metric):
                raise ValueError(
                    f"{field} requires a named dataset column, not a metric"
                )
        for field in ("metric", "secondary_metric", "radius_metric"):
            ref = getattr(self, field, None)
            if ref is not None and not ref.is_metric:
                raise ValueError(
                    f"{field} requires aggregate, saved_metric, or sql_expression"
                )
        # These helpers import chart schemas, so defer to avoid a cycle.
        from superset.mcp_service.chart.chart_utils import create_metric_object
        from superset.mcp_service.chart.query_result import metric_result_label

        dimensions = {
            ref.name
            for field in ("entity", "latitude", "longitude", "dimension")
            if (ref := getattr(self, field, None)) is not None
        }
        seen_metrics: dict[str | None, ColumnRef] = {}
        for field in ("metric", "secondary_metric", "radius_metric"):
            ref = getattr(self, field, None)
            if ref is None:
                continue
            label = metric_result_label(create_metric_object(ref))
            if self.chart_type == "deck_scatter" and label in {
                "position",
                "weight",
                "extraProps",
            }:
                raise ValueError(
                    f"Metric alias {label!r} conflicts with a native spatial field"
                )
            if label in dimensions:
                raise ValueError(
                    f"Metric alias {label!r} conflicts with a geographic column"
                )
            if label in seen_metrics and seen_metrics[label] != ref:
                raise ValueError(f"Distinct geographic metrics share alias {label!r}")
            seen_metrics[label] = ref
        return self


class CountryMapChartConfig(GeographicChartConfig):
    """Regional choropleth joined against the bundled country boundaries."""

    chart_type: Literal["country_map"]
    country: Literal["usa", "canada", "australia", "japan", "uk"] = Field(
        ..., description="Bundled boundary set. Only these countries are supported."
    )
    region_format: Literal["name", "abbreviation", "iso_3166_2"] = Field(
        ...,
        description="Explicit source format; abbreviation means the ISO suffix. "
        "Names match bundled boundary names, not geocoding or fuzzy matching.",
    )
    entity: GeographicColumnRef
    metric: GeographicColumnRef
    linear_color_scheme: str = Field("schemeBlues", min_length=1, max_length=100)
    number_format: str = Field("SMART_NUMBER", min_length=1, max_length=100)


class WorldMapChartConfig(GeographicChartConfig):
    """Country choropleth with optional metric-sized bubbles.

    The plugin checks the bubble metric after omitted update controls merge.
    """

    chart_type: Literal["world_map"]
    entity: GeographicColumnRef
    country_format: Literal["name", "cca2", "cca3", "cioc"]
    metric: GeographicColumnRef
    secondary_metric: GeographicColumnRef | None = None
    show_bubbles: bool = False
    max_bubble_size: int = Field(25, ge=1, le=100)
    sort_by_metric: bool = True
    linear_color_scheme: str = Field("schemeBlues", min_length=1, max_length=100)


class DeckScatterChartConfig(GeographicChartConfig):
    """Geographic points from numeric longitude and latitude columns."""

    chart_type: Literal["deck_scatter"]
    latitude: GeographicColumnRef
    longitude: GeographicColumnRef
    dimension: GeographicColumnRef | None = None
    radius_metric: GeographicColumnRef | None = None
    radius: int = Field(1000, ge=1, le=1000000)
    point_unit: Literal[
        "square_m",
        "square_km",
        "square_miles",
        "radius_m",
        "radius_km",
        "radius_miles",
    ] = "radius_m"

    @model_validator(mode="after")
    def validate_coordinates(self) -> "DeckScatterChartConfig":
        """Require distinct coordinates and protect computed spatial fields."""
        if self.latitude.name == self.longitude.name:
            raise ValueError("latitude and longitude must reference different columns")
        if self.dimension is not None and self.dimension.name in {
            "position",
            "weight",
            "extraProps",
        }:
            raise ValueError(
                f"Dimension column {self.dimension.name!r} "
                "conflicts with a native spatial field"
            )
        if self.dimension is not None and self.dimension.name in {
            self.latitude.name,
            self.longitude.name,
        }:
            raise ValueError(
                f"Dimension column {self.dimension.name!r} reuses a coordinate "
                "column; choose a separate category column"
            )
        return self


CHART_TYPE_DISCRIMINATOR: str = "chart_type"


ChartConfig = Annotated[
    XYChartConfig
    | BulletChartConfig
    | TableChartConfig
    | PieChartConfig
    | SunburstChartConfig
    | GaugeChartConfig
    | TreemapChartConfig
    | BubbleChartConfig
    | FunnelChartConfig
    | HeatmapChartConfig
    | RadarChartConfig
    | SankeyChartConfig
    | PivotTableChartConfig
    | InteractivePivotChartConfig
    | MixedTimeseriesChartConfig
    | HandlebarsChartConfig
    | BigNumberChartConfig
    | HistogramChartConfig
    | BoxPlotChartConfig
    | WaterfallChartConfig
    | GanttChartConfig
    | CountryMapChartConfig
    | WorldMapChartConfig
    | DeckScatterChartConfig,
    Field(
        discriminator=CHART_TYPE_DISCRIMINATOR,
        description=(
            "Chart configuration - specify chart_type as 'xy', 'bullet', 'table', "
            "'pie', 'sunburst', 'gauge', 'treemap_v2', 'bubble_v2', 'funnel', "
            "'heatmap_v2', 'radar', 'sankey_v2', "
            "'pivot_table', "
            "'interactive_pivot', 'mixed_timeseries', 'handlebars', "
            "'big_number', 'histogram', 'box_plot', 'waterfall', or 'gantt'"
        ),
    ),
]


def _chart_type_values(*config_types: Any) -> list[str]:
    """Return discriminator values from Annotated models or unions, in order."""
    values: list[str] = []
    for config_type in config_types:
        union_type = get_args(config_type)[0]
        for model in get_args(union_type) or (union_type,):
            for value in get_args(
                model.model_fields[CHART_TYPE_DISCRIMINATOR].annotation
            ):
                if value not in values:
                    values.append(value)
    return values


CHART_TYPE_VALUES: list[str] = _chart_type_values(ChartConfig)

# Tool input schemas advertise ``config`` as a compact discriminated reference.
# Inlining every chart type's schema made each chart tool grow by several kB
# per registered type; the per-type schemas and examples are served by
# get_chart_type_schema instead. Server-side validation is unchanged: fields
# typed with these annotations still validate against the full ChartConfig
# discriminated union.
CHART_CONFIG_DESCRIPTION = (
    "Chart configuration. chart_type selects the chart type; call "
    "get_chart_type_schema(chart_type) for that type's fields and examples."
)
CHART_CONFIG_REFERENCE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"chart_type": {"type": "string", "enum": CHART_TYPE_VALUES}},
    "required": ["chart_type"],
    "additionalProperties": True,
}


def chart_config_reference_schema(*, nullable: bool = False) -> WithJsonSchema:
    """Return the compact ``config`` schema annotation for chart tool inputs."""
    if not nullable:
        return WithJsonSchema(deepcopy(CHART_CONFIG_REFERENCE_SCHEMA))
    return WithJsonSchema(
        {"anyOf": [deepcopy(CHART_CONFIG_REFERENCE_SCHEMA), {"type": "null"}]}
    )


# Superset viz_type values that LLM clients routinely send where this API
# expects its chart_type discriminator. Extend this observed-pattern map when
# recurring session traces show additional unambiguous aliases. Each maps to
# (chart_type, kind); kind is only meaningful for the xy family.
_VIZ_TYPE_TO_CHART_TYPE: dict[str, tuple[str, str | None]] = {
    "bar": ("xy", "bar"),
    "dist_bar": ("xy", "bar"),
    "echarts_timeseries_bar": ("xy", "bar"),
    "line": ("xy", "line"),
    "echarts_timeseries_line": ("xy", "line"),
    "echarts_timeseries_smooth": ("xy", "line"),
    "area": ("xy", "area"),
    "echarts_area": ("xy", "area"),
    "scatter": ("xy", "scatter"),
    "echarts_timeseries_scatter": ("xy", "scatter"),
    "bullet": ("bullet", None),
    "ag-grid-table": ("table", None),
    "big_number_total": ("big_number", None),
    "gauge_chart": ("gauge", None),
    "pivot_table_v2": ("pivot_table", None),
    "ag-grid-pivot-table": ("interactive_pivot", None),
    "histogram_v2": ("histogram", None),
    "sunburst_v2": ("sunburst", None),
    "gantt_chart": ("gantt", None),
}


def _normalize_chart_target_alias(data: dict[str, Any]) -> dict[str, Any]:
    """Copy legacy target vocabulary without changing its datasource family."""
    data = dict(data)
    if "datasource_type" in data and (
        (data.get("dataset_id") is not None and data["datasource_type"] != "table")
        or (
            data.get("view_id") is not None
            and data["datasource_type"] != "semantic_view"
        )
    ):
        raise ValueError("datasource_type conflicts with the explicit chart target")
    if "datasource_id" in data:
        source_type: object = data.get("datasource_type", "table")
        if source_type not in ("table", "semantic_view"):
            raise ValueError("datasource_type must be table or semantic_view")
        target_key: str = "view_id" if source_type == "semantic_view" else "dataset_id"
        other_key: str = "dataset_id" if target_key == "view_id" else "view_id"
        source_id: object = data.pop("datasource_id")
        if data.get(other_key) is not None or (
            source_type == "semantic_view"
            and data.get(target_key) is not None
            and data[target_key] != source_id
        ):
            raise ValueError("datasource_id conflicts with the explicit chart target")
        # Keep explicit dataset_id precedence for backward compatibility with
        # legacy table requests; semantic targets have no such legacy contract.
        if data.get(target_key) is None:
            data[target_key] = source_id
    return data


def _normalize_chart_request_input(data: Any) -> Any:  # noqa: C901
    """Accept common Superset REST/form_data vocabulary in chart requests.

    LLM clients reliably reach for Superset's public field names —
    ``datasource_id``, ``viz_type``, and concrete viz plugin names such as
    ``echarts_timeseries_bar`` — before consulting this API's schema. Each
    rejection costs the client a model round trip, so the unambiguous
    synonyms are translated instead of refused.
    """
    if not isinstance(data, dict):
        return data
    data = _normalize_chart_target_alias(data)
    config = data.get("config")
    if isinstance(config, dict):
        config = dict(config)
        data["config"] = config
        viz_type = config.get("viz_type")
        # Explore form data always carries ``viz_type``; typed requests use
        # ``chart_type``. Only native payloads get native metric semantics.
        is_native_payload = isinstance(viz_type, str)
        if viz_type in ("sunburst_v2", "bullet"):
            # The discriminator normalization below removes viz_type before the
            # nested model runs. Carry native provenance through that boundary
            # so saved Explore payloads retain their bounded round-trip mode.
            config[_NATIVE_FORM_DATA_MARKER] = True
        if isinstance(viz_type, str) and "chart_type" not in config:
            config["chart_type"] = viz_type
        chart_type = config.get("chart_type")
        if isinstance(chart_type, str) and chart_type in _VIZ_TYPE_TO_CHART_TYPE:
            mapped_type, kind = _VIZ_TYPE_TO_CHART_TYPE[chart_type]
            config["chart_type"] = mapped_type
            if kind is not None:
                config.setdefault("kind", kind)
            if mapped_type == "table":
                config.setdefault("viz_type", chart_type)
            else:
                config.pop("viz_type", None)
        elif config.get("chart_type") != "table":
            config.pop("viz_type", None)

        if config.get("chart_type") == "xy":
            # Native Timeseries form data uses ``x_axis`` for the semantic
            # query column, while the typed MCP contract uses the same spelling
            # for AxisConfig presentation state. Disambiguate before the
            # discriminated union runs: scalars and native query-column objects
            # become ``x``; title/format/scale mappings remain ``x_axis``.
            if "x_axis" in config and config["x_axis"] is not None:
                native_x_axis = config["x_axis"]
                is_native_column = not isinstance(native_x_axis, dict) or bool(
                    {
                        "column",
                        "column_name",
                        "columnName",
                        "expressionType",
                        "sqlExpression",
                    }
                    & set(native_x_axis)
                )
                if is_native_column:
                    if "x" in config:
                        raise ValueError(
                            "XY config cannot provide both semantic x and native "
                            "x_axis query columns"
                        )
                    if isinstance(native_x_axis, dict):
                        allowed_x_axis_keys = {
                            "column",
                            "column_name",
                            "columnName",
                            "columnType",
                            "expressionType",
                            "label",
                            "sqlExpression",
                            "timeGrain",
                        }
                        if unknown := set(native_x_axis) - allowed_x_axis_keys:
                            raise ValueError(
                                "Unknown XY native x_axis field(s): "
                                + ", ".join(sorted(unknown))
                            )
                        expression_type = native_x_axis.get("expressionType")
                        if expression_type == "SIMPLE":
                            column = native_x_axis.get("column")
                            if isinstance(column, dict):
                                column = XYNativeMetricColumn.model_validate(
                                    column
                                ).column_name
                            native_x_axis = {
                                "name": native_x_axis.get("column_name")
                                or native_x_axis.get("columnName")
                                or column,
                            }
                        elif (
                            expression_type == "SQL"
                            and native_x_axis.get("columnType") == "BASE_AXIS"
                        ):
                            if not {"time_grain", "time_grain_sqla"} & config.keys():
                                if "timeGrain" in native_x_axis:
                                    config["time_grain"] = native_x_axis["timeGrain"]
                            native_x_axis = {
                                "name": native_x_axis.get("sqlExpression"),
                                "label": native_x_axis.get("label"),
                            }
                        elif expression_type == "SQL":
                            native_x_axis = {
                                "sql_expression": native_x_axis.get("sqlExpression"),
                                "label": native_x_axis.get("label"),
                            }
                        elif "column_name" in native_x_axis:
                            native_x_axis = {
                                **native_x_axis,
                                "name": native_x_axis.get("column_name"),
                            }
                    config["x"] = native_x_axis
                    config.pop("x_axis", None)

            def collect_axis_config(
                field_name: str,
                native_keys: dict[str, str],
            ) -> None:
                axis = config.get(field_name)
                axis_state = dict(axis) if isinstance(axis, dict) else {}
                found = isinstance(axis, dict)
                for native_key, typed_key in native_keys.items():
                    if native_key in config:
                        axis_state[typed_key] = config.pop(native_key)
                        found = True
                if found:
                    config[field_name] = axis_state

            collect_axis_config(
                "x_axis",
                {"x_axis_title": "title", "x_axis_format": "format"},
            )
            collect_axis_config(
                "y_axis",
                {
                    "y_axis_title": "title",
                    "y_axis_format": "format",
                    "y_axis_scale": "scale",
                },
            )
            if "legendOrientation" in config:
                config["legend_orientation"] = config.pop("legendOrientation")

            # These native query/presentation values are deterministically
            # reconstructed from semantic x plus dataset temporal metadata.
            config.pop("granularity_sqla", None)
            config.pop("x_axis_sort_series_type", None)
            config.pop("x_axis_sort_series_ascending", None)

            # In native form data, metric strings are saved-metric references
            # and SIMPLE/SQL objects carry expressionType metadata. The typed
            # ``metrics`` alias of ``y`` keeps its column-with-default-SUM
            # semantics, so only native payloads are rewritten here.
            if is_native_payload and "y" not in config and "metrics" in config:
                raw_metrics = config.pop("metrics")
                metrics = (
                    raw_metrics if isinstance(raw_metrics, list) else [raw_metrics]
                )
                config["y"] = [
                    (
                        {"name": metric, "saved_metric": True}
                        if isinstance(metric, str)
                        else SunburstChartConfig._coerce_native_metric(
                            metric, allow_extensible_column_meta=False
                        )
                    )
                    for metric in metrics
                ]
    return data


class ChartRequestNormalizerMixin(BaseModel):
    """Mixin translating Superset-vocabulary synonyms before validation."""

    @model_validator(mode="before")
    @classmethod
    def _normalize_request_vocabulary(cls, data: Any) -> Any:
        """Normalize Superset-style request keys before Pydantic validation."""
        return _normalize_chart_request_input(data)


class ListChartsRequest(
    UnknownFieldCheckMixin,
    EditedByMeMixin,
    CreatedByMeMixin,
    MetadataCacheControl,
    PaginatedListRequest[ChartFilter],
):
    """Request schema for list_charts with clear, unambiguous types."""

    model_config = ConfigDict(extra="forbid")

    search: str | None = Field(
        default=None,
        description=(
            "Search chart names and descriptions. Cannot be used together "
            "with 'filters'. " + _DASHBOARD_TILE_HINT
        ),
    )

    order_column: Annotated[
        str | None,
        Field(
            default=None,
            description=(
                "Sortable columns: id, slice_name, viz_type, description, "
                "changed_on, created_on; "
                "changed_on_delta_humanized is an alias for changed_on."
            ),
        ),
    ]

    certified: Annotated[
        StrictBool | None,
        Field(
            default=None,
            description=(
                "Filter by governance certification status. Use true to return "
                "only certified charts (preferred when selecting governed "
                "assets), false to return only uncertified charts, or omit to "
                "return both (default)."
            ),
        ),
    ]

    deleted_state: Annotated[
        Literal["include", "only"] | None,
        Field(
            default=None,
            description=(
                "Find soft-deleted charts in Recently archived (trash). "
                "Use 'only' for archived charts or 'include' for live and "
                "archived charts. Omit for live charts only (default). "
                "Archived rows have a non-null deleted_at and are limited to "
                "charts the caller can edit (admins see all). Some restorable "
                "charts may be missing. Only charts deleted with SOFT_DELETE "
                "enabled can appear in trash."
            ),
        ),
    ]
    order_direction: Annotated[
        Literal["asc", "desc"],
        Field(
            default="asc", description="Direction to order results ('asc' or 'desc')"
        ),
    ]


# The tool input models
class ChartTargetMixin(BaseModel):
    """Shared ``dataset_id`` / ``view_id`` target for the chart-building tools.

    Table datasets and semantic views live in unrelated id spaces (both can
    have id 1), so a bare integer cannot say which one is meant. Callers name
    the target explicitly and exactly one of the two must be present.
    """

    dataset_id: int | str | None = Field(
        None,
        description=(
            "Table dataset ID or UUID. For a semantic view use view_id "
            "(separate ID space)."
        ),
    )
    view_id: Annotated[int, Field(strict=True, gt=0)] | UUID | None = Field(
        None,
        description=(
            "Semantic view UUID or legacy numeric ID (the view_id from list_metrics / "
            "get_compatible_dimensions / get_compatible_metrics for "
            "source='external'). Charts on a semantic view may only use the "
            "view's saved metrics and dimension names; ad-hoc aggregates "
            "and custom SQL are rejected."
        ),
    )

    @model_validator(mode="after")
    def _exactly_one_chart_target(self) -> "ChartTargetMixin":
        """Require an unambiguous source family for generation."""
        if (self.dataset_id is None) == (self.view_id is None):
            raise ValueError(
                "Provide exactly one of dataset_id (table dataset) or view_id "
                "(semantic view)."
            )
        return self


class ChartNameMixin(BaseModel):
    """Share chart-name normalization and server-only sanitization notices."""

    chart_name: str | None = Field(
        None,
        description="Auto-generates if omitted",
        max_length=250,
        validation_alias=AliasChoices("chart_name", "name", "title", "slice_name"),
    )
    sanitization_warnings: SkipJsonSchema[list[str]] = Field(
        default_factory=list,
        description=(
            "Internal: warnings emitted when user input was altered by "
            "sanitization. Populated by the ``mode='before'`` validator "
            "before chart_name is rewritten, so the tool can surface a "
            "notice to the caller instead of silently dropping content."
        ),
    )

    @model_validator(mode="before")
    @classmethod
    def _detect_chart_name_sanitization(cls, data: Any) -> Any:
        """Record a warning when chart_name sanitization alters user input.

        Sanitizes once before field constraints are applied, so we
        can compare the caller's raw input against the sanitizer output
        and tell the tool whether to notify the caller. Empty-after-
        sanitization is rejected with a ValueError so the caller gets a
        clear error instead of a silently auto-generated name.

        ``sanitization_warnings`` is a server-only field — any value the
        caller supplied is discarded here so the tool cannot be tricked
        into echoing attacker-controlled text back through the response.
        """
        if not isinstance(data, dict):
            return data
        data["sanitization_warnings"] = []
        for key in ("chart_name", "name", "title", "slice_name"):
            if key in data:
                raw = data[key]
                break
        else:
            raw = None
        with field_validation_error("chart_name"):
            if isinstance(raw, (bytes, bytearray)):
                raw = raw.decode()
            if not isinstance(raw, str):
                return data
            if not raw.strip():
                data[key] = None
                return data
            sanitized, was_modified = sanitize_user_input_with_changes(
                raw, "Chart name", max_length=250, allow_empty=True
            )
            if isinstance(sanitized, str):
                sanitized = sanitized.strip()
            if was_modified and not sanitized:
                raise ValueError(
                    "chart_name contained only disallowed content "
                    "(HTML/script/URL schemes) and was removed entirely by "
                    "sanitization. Provide a chart_name with plain text, or "
                    "omit it to auto-generate one."
                )
        data[key] = sanitized
        if was_modified:
            data["sanitization_warnings"].append(
                "chart_name was modified during sanitization to remove "
                "potentially unsafe content; the stored name differs "
                "from the input."
            )
        return data

    @field_validator("chart_name")
    @classmethod
    def normalize_blank_chart_name(cls, v: str | None) -> str | None:
        """Keep the optional-name fallback; nonblank names are sanitized above."""
        return v if v and v.strip() else None


class GenerateChartRequest(
    ChartRequestNormalizerMixin, ChartTargetMixin, QueryCacheControl, ChartNameMixin
):
    model_config = ConfigDict(populate_by_name=True)

    config: Annotated[ChartConfig, chart_config_reference_schema()] = Field(
        ..., description=CHART_CONFIG_DESCRIPTION
    )
    save_chart: bool = Field(default=False, description="Save permanently in Superset")
    generate_preview: bool = True
    preview_formats: list[Literal["url", "ascii", "vega_lite", "table"]] = Field(
        default_factory=lambda: ["url"],
    )

    @model_validator(mode="after")
    def validate_cache_timeout(self) -> "GenerateChartRequest":
        """Validate cache timeout is non-negative."""
        if (
            hasattr(self, "cache_timeout")
            and self.cache_timeout is not None
            and self.cache_timeout < 0
        ):
            raise ValueError(
                "cache_timeout must be non-negative (0 or positive integer)"
            )
        return self

    @model_validator(mode="after")
    def validate_save_or_preview(self) -> "GenerateChartRequest":
        """Ensure at least one of save_chart or generate_preview is enabled."""
        if not self.save_chart and not self.generate_preview:
            raise ValueError(
                "At least one of 'save_chart' or 'generate_preview' must be True. "
                "A request with both set to False would be a no-op."
            )
        return self


class MetricReplacement(OmittedMeansUnchanged):
    """Replace exactly one active native metric without remapping other controls."""

    model_config = ConfigDict(extra="forbid")

    query: Literal["A", "B"] | None = Field(
        None, description="Mixed query to search; omit to search both (must be unique)"
    )
    old: str = Field(
        ..., min_length=1, description="Exact effective metric name or label"
    )
    new: ColumnRef = Field(
        ..., description="Replacement saved, aggregate or SQL metric"
    )


class MetricReplacementMixin(BaseModel):
    """Shared narrow metric replacement input for chart copy and update."""

    replace_metrics: list[MetricReplacement] | None = Field(
        None,
        min_length=1,
        description="Pure metric swaps preserving native controls. Mutually exclusive "
        "with config; swaps plus style/date/structural edits require full config.",
    )

    @model_validator(mode="after")
    def validate_metric_patch(self) -> "MetricReplacementMixin":
        """Keep replacement, additive and full-configuration edits unambiguous."""
        if self.replace_metrics is not None and (
            getattr(self, "config", None) is not None
            or getattr(self, "add_columns", None) is not None
        ):
            raise ValueError("Use replace_metrics without config or add_columns")
        return self


class DuplicateChartRequest(
    MetricReplacementMixin,
    UnknownFieldCheckMixin,
    ChartRequestNormalizerMixin,
    OmittedMeansUnchanged,
    ChartNameMixin,
):
    """Copy a saved chart, optionally applying update-style configuration."""

    model_config = ConfigDict(populate_by_name=True, loc_by_alias=False)

    identifier: int | str = Field(
        ...,
        description="Source chart UUID (preferred) or legacy numeric ID; not a title",
        validation_alias=AliasChoices("identifier", "id", "chart_id"),
    )
    config: Annotated[
        ChartConfig | TreemapChartUpdateConfig | None,
        chart_config_reference_schema(nullable=True),
    ] = Field(
        None,
        description=(
            f"{CHART_CONFIG_DESCRIPTION} Omit for an exact saved-state copy. "
            "Overrides merge like update_chart on the same datasource. Mixed "
            "requires x and complete y/y_secondary arrays, including untouched "
            "metrics. Use saved_metric=true for dataset metrics. Omit unchanged "
            "optional controls. Semantic overrides follow update reselection rules."
        ),
    )
    form_data_key: str | None = Field(
        None,
        min_length=1,
        description="Duplicate preview key to save or replay exactly. No config or "
        "replace_metrics with a key; chart_name changes model metadata only.",
    )
    save_chart: bool = Field(
        False,
        description="Persist a new standalone chart only when explicitly requested",
    )
    generate_preview: bool = Field(
        True, description="Generate preview output; does not control persistence"
    )
    preview_formats: list[Literal["url", "ascii", "vega_lite", "table"]] = Field(
        default_factory=lambda: ["url"],
        description=(
            "Preview representations. URL shows the full chart; Mixed non-URL "
            "renderers may show only Query A."
        ),
    )

    @model_validator(mode="after")
    def validate_save_or_preview(self) -> "DuplicateChartRequest":
        """Require output or persistence, as for generate_chart."""
        if not self.save_chart and not self.generate_preview and not self.form_data_key:
            raise ValueError(
                "At least one of 'save_chart' or 'generate_preview' must be True. "
                "A request with both set to False would be a no-op."
            )
        if self.form_data_key is not None and (
            self.config is not None or self.replace_metrics is not None
        ):
            raise ValueError(
                "Use form_data_key without config or replace_metrics; "
                "make a fresh duplicate preview for changes"
            )
        return self


class GenerateExploreLinkRequest(
    ChartRequestNormalizerMixin, ChartTargetMixin, FormDataCacheControl
):
    model_config = ConfigDict(populate_by_name=True)

    config: Annotated[
        ChartConfig | None, chart_config_reference_schema(nullable=True)
    ] = Field(
        None,
        description=(
            f"{CHART_CONFIG_DESCRIPTION} Optional; omit to get a default "
            "explore URL that opens the dataset in Superset without a "
            "preconfigured chart."
        ),
    )


class UpdateChartRequest(
    MetricReplacementMixin,
    ChartRequestNormalizerMixin,
    OmittedMeansUnchanged,
    QueryCacheControl,
    ChartNameMixin,
):
    model_config = ConfigDict(populate_by_name=True, loc_by_alias=False)

    identifier: int | str = Field(
        ...,
        description="Chart ID or UUID",
        validation_alias=AliasChoices("identifier", "id", "chart_id"),
    )
    config: Annotated[
        ChartConfig | TreemapChartUpdateConfig | None,
        chart_config_reference_schema(nullable=True),
    ] = Field(
        None,
        description=(
            f"{CHART_CONFIG_DESCRIPTION} Optional; omit to only update chart_name. "
            "Outdated semantic tables require all columns reselected and explicit "
            "filters ([] to clear). Unverified retained selections refuse with "
            "Explore recovery guidance."
        ),
    )
    add_columns: list[ColumnRef] | None = Field(
        None,
        description=(
            "Table columns or metrics to append while preserving every existing "
            "column and metric. Use this instead of config.columns when adding "
            "columns to an existing table chart."
        ),
    )
    dataset_id: int | None = Field(
        None,
        description=(
            "Target dataset ID to rebind the chart to a different dataset. "
            "When omitted, the chart retains its existing dataset. "
            "Can be combined with config to simultaneously change the dataset "
            "and visualization. Changing datasets requires a complete config with "
            "roles valid on the target dataset; dataset-only rebinds are rejected."
        ),
    )
    view_id: Annotated[int, Field(strict=True, gt=0)] | UUID | None = Field(
        None,
        description=(
            "Target semantic view UUID or legacy numeric ID for a rebind. "
            "Mutually exclusive with dataset_id. When both are omitted the chart "
            "keeps its existing datasource (table dataset or semantic view)."
        ),
    )

    @model_validator(mode="after")
    def _at_most_one_rebind_target(self) -> "UpdateChartRequest":
        """Reject conflicting replacement source families."""
        if self.dataset_id is not None and self.view_id is not None:
            raise ValueError(
                "Provide at most one of dataset_id (table dataset) or view_id "
                "(semantic view) to rebind a chart."
            )
        return self

    generate_preview: bool = Field(
        default=True,
        description=(
            "When True (default), returns a preview explore URL so the user "
            "can review changes before saving. When False, persists the "
            "update immediately."
        ),
    )
    preview_formats: list[Literal["url", "ascii", "vega_lite", "table"]] = Field(
        default_factory=lambda: ["url"],
        description=(
            "Extra preview formats to render after saving. Only used when "
            "generate_preview=False. When generate_preview=True, the preview "
            "is always an explore URL."
        ),
    )

    @model_validator(mode="after")
    def validate_column_patch(self) -> "UpdateChartRequest":
        """Keep full-config replacement and additive table updates unambiguous."""
        if self.config is not None and self.add_columns is not None:
            raise ValueError(
                "Use either 'config' to change the visualization or 'add_columns' "
                "to append table columns, not both."
            )
        if self.add_columns == []:
            raise ValueError("'add_columns' must contain at least one column")
        return self


class UpdateChartPreviewRequest(ChartRequestNormalizerMixin, FormDataCacheControl):
    model_config = ConfigDict(populate_by_name=True)

    form_data_key: str | None = Field(
        None,
        description=(
            "Existing form_data_key to update"
            " (omit for fresh preview from config + dataset_id)"
        ),
    )
    dataset_id: int | str = Field(..., description="Dataset ID or UUID")
    config: Annotated[
        ChartConfig | TreemapChartUpdateConfig, chart_config_reference_schema()
    ] = Field(..., description=CHART_CONFIG_DESCRIPTION)
    generate_preview: bool = True
    preview_formats: list[Literal["url", "ascii", "vega_lite", "table"]] = Field(
        default_factory=lambda: ["url"],
    )


class UpdateChartPreviewResponse(TypedDict, total=False):
    """Output fields returned while iterating on a cached chart preview."""

    chart: dict[str, Any] | None
    previews: dict[str, Any]
    preview_errors: dict[str, Any]
    capabilities: dict[str, Any] | None
    semantics: dict[str, Any] | None
    explore_url: str
    form_data_key: str
    form_data: dict[str, Any]
    previous_form_data_key: str | None
    warnings: list[str]
    api_endpoints: dict[str, str]
    performance: dict[str, Any] | None
    accessibility: dict[str, Any] | None
    success: bool
    error: str | dict[str, Any] | None
    schema_version: str
    api_version: str


class GetChartDataRequest(QueryCacheControl):
    """Request for chart data with cache control.

    When form_data_key is provided, the tool will use the unsaved chart configuration
    from cache to query data, allowing you to get data for what the user actually sees
    (not the saved version). This is useful when a user edits a chart in Explore but
    hasn't saved yet.

    For unsaved charts (no chart ID), provide only form_data_key to query data using
    the current chart configuration from cache.

    permalink_key queries the state captured in an Explore permalink.
    """

    model_config = ConfigDict(populate_by_name=True)

    identifier: int | str | None = Field(
        default=None,
        description=(
            "Chart identifier (ID, UUID). "
            "Optional when form_data_key or permalink_key is provided."
        ),
        validation_alias=AliasChoices("identifier", "id", "chart_id"),
    )
    form_data_key: str | None = Field(
        default=None,
        description=(
            "The form_data_key= URL parameter for unsaved Explore state. "
            "For /explore/p/<key>/ links use permalink_key instead. "
            "Can be used alone (without identifier) for unsaved charts."
        ),
    )

    permalink_key: str | None = Field(
        default=None,
        description=(
            "Explore permalink key (<key> in /explore/p/<key>/) or full URL. "
            "Queries the state it captured; identifier is optional. Not "
            "combinable with form_data_key."
        ),
    )

    @field_validator("permalink_key", mode="before")
    @classmethod
    def _extract_permalink_key(cls, value: Any) -> Any:
        """Accept a full /explore/p/<key>/ URL as well as the bare key."""
        return normalize_explore_permalink_key(value)

    @model_validator(mode="after")
    def validate_identifier_or_form_data_key(self) -> "GetChartDataRequest":
        if not self.identifier and not self.form_data_key and not self.permalink_key:
            raise ValueError(
                "At least one of 'identifier', 'form_data_key' or 'permalink_key' "
                "must be provided."
            )
        if self.form_data_key and self.permalink_key:
            raise ValueError(
                "Provide either 'form_data_key' or 'permalink_key', not both."
            )
        return self

    limit: int | None = Field(
        default=None,
        description=(
            "Maximum rows; defaults to the chart's row limit. The response reports "
            "row_limit and limit_reached. If limit_reached, more rows may exist: "
            "raise the limit before ranking (top/bottom N) or narrowing."
        ),
    )
    extra_form_data: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Extra form data merged into the query (e.g. dashboard filters). "
            "Applied: filters, adhoc_filters, time_range, granularity_sqla, "
            "time_grain_sqla; other keys are listed as ignored in "
            'the response. Filter: {"filters": [{"col": "country", "op": "IN", '
            '"val": ["US"]}]}. Time range: {"time_range": "2025-01-01 : '
            '2026-01-01"} or "Last quarter".'
        ),
    )

    @field_validator("extra_form_data")
    @classmethod
    def validate_extra_form_data(
        cls, value: dict[str, Any] | None
    ) -> dict[str, Any] | None:
        """Reject malformed filter lists, which would otherwise be dropped."""
        if not value:
            return value
        filters = value.get("filters")
        if filters is not None and not (
            isinstance(filters, list)
            and all(
                isinstance(f, dict) and f.get("col") and f.get("op") for f in filters
            )
        ):
            raise ValueError(
                "extra_form_data.filters must be a list of objects like "
                '{"col": "country", "op": "IN", "val": ["US"]}.'
            )
        adhoc_filters = value.get("adhoc_filters")
        # Mirrors split_adhoc_filters_into_base_filters, which drops other items.
        if adhoc_filters is not None and not (
            isinstance(adhoc_filters, list)
            and all(
                isinstance(f, dict)
                and (f.get("expressionType"), f.get("clause"))
                in [("SIMPLE", "WHERE"), ("SQL", "WHERE"), ("SQL", "HAVING")]
                for f in adhoc_filters
            )
        ):
            raise ValueError(
                "extra_form_data.adhoc_filters must be a list of objects with "
                'expressionType "SIMPLE" and clause "WHERE", or expressionType '
                '"SQL" and clause "WHERE" or "HAVING".'
            )
        return value

    format: Literal["json", "csv", "excel"] = Field(
        default="json", description="Data export format"
    )
    strict_filters: bool = Field(default=False, description=STRICT_FILTERS_DESCRIPTION)


class DataColumn(BaseModel):
    """Enhanced column metadata with semantic information."""

    name: str = Field(..., description="Column name")
    display_name: str = Field(..., description="Human-readable column name")
    data_type: str = Field(..., description="Inferred data type")
    sample_values: ExactJsonSafeValues = Field(
        description="Representative sample values"
    )
    null_count: int = Field(
        description="Number of null values. Approximate — see 'statistics.sampled_rows'"
        " if the source result set was larger than the row cap used to compute it."
    )
    unique_count: int = Field(
        description="Number of unique values. Approximate — see "
        "'statistics.sampled_rows' if the source result set was larger than the "
        "row cap used to compute it."
    )
    statistics: ExactJsonSafeMapping | None = Field(
        None,
        description="Additional column statistics, when available. May include "
        "'sampled_rows' (any column type) when null_count/unique_count were "
        "computed on a row-capped sample rather than the full result set.",
    )
    semantic_type: str | None = Field(
        None, description="Semantic type (currency, percentage, etc)"
    )


class ChartQueryResult(BaseModel):
    """Data returned by one query in a chart's query context."""

    query_index: int = Field(description="Zero-based query position")
    columns: list[str] = Field(description="Column names returned by the query")
    data: ExactJsonSafeRows = Field(description="Actual data rows")
    row_count: RowCount = Field(description="Rows returned")
    total_rows: OptionalRowCount = Field(
        None, description="Total available rows; null when unknown"
    )
    limit_reached: bool = Field(
        False, description="True when this query may have been cut by its row limit"
    )
    truncated: bool | None = Field(
        None,
        description=(
            "True: more rows matched than returned. False: every matching row "
            "is returned. Null: unknown"
        ),
    )
    cache_status: CacheStatus | None = Field(
        None, description="Cache status of this query"
    )


class BigNumberHeadline(BaseModel):
    """The single headline number a Big Number chart displays.

    The data rows are a time series for the trendline variant, so the displayed
    number is not any one row: it is derived from the series by the chart's
    aggregation (for example, the sum over all weekly rows). `value` is null,
    with `reason` set, when it cannot be computed exactly.
    """

    value: int | float | str | None = Field(
        None,
        description=(
            "The headline number as the chart displays it; null when it could "
            "not be computed exactly (see reason)"
        ),
    )
    aggregation: str | None = Field(
        None,
        description=(
            "How the value was derived: 'total' for a Big Number chart, "
            "otherwise the chart's aggregation applied to the trend series "
            "(LAST_VALUE, sum, mean, min, max, median, or raw)"
        ),
    )
    rows_used: int | None = Field(
        None,
        description="Count of non-null values aggregated; null if not applicable",
    )
    reason: str | None = Field(
        None, description="Why value is null; null when a value is present"
    )


class ChartData(BaseModel):
    """Rich chart data response with statistical insights."""

    # Basic information
    chart_id: int
    chart_name: str
    chart_type: str

    # Internal handoff to the dashboard tool; not part of the public chart payload.
    _query_row_limits: list[int | None] = PrivateAttr(default_factory=list)
    _query_post_processing: list[list[str]] = PrivateAttr(default_factory=list)
    _query_time_offsets: list[list[Any]] = PrivateAttr(default_factory=list)
    _display_labels: dict[str, str] = PrivateAttr(default_factory=dict)

    # Enhanced data description
    columns: list[DataColumn] = Field(description="Rich column metadata")
    data: ExactJsonSafeRows = Field(description="Actual data rows")
    query_results: list[ChartQueryResult] | None = Field(
        None,
        description=(
            "All query results for multi-query charts. The top-level columns and data "
            "fields remain aliases for the first query for backward compatibility."
        ),
    )

    headline: BigNumberHeadline | None = Field(
        None,
        description=(
            "Big Number charts only (big_number, big_number_total): the headline "
            "number the chart displays, computed from the full result rather than "
            "the sample rows. Report this as the chart's value; do not derive it "
            "from the rows. Null for other chart types."
        ),
    )

    # Data insights
    row_count: RowCount = Field(description="Rows returned in data")
    total_rows: OptionalRowCount = Field(
        description=(
            "Matching rows of the first query before output slicing when known; "
            "null when input coverage is unknown"
        )
    )
    row_limit: int | None = Field(
        None,
        description=(
            "Effective row limit: the smaller of the query and output slice limits"
        ),
    )
    truncated: bool | None = Field(
        None,
        description=(
            "True: more rows matched than any query returned. False: every "
            "query returned all matching rows. Null: unknown (input counts are "
            "unavailable or a row cap prevented a completeness check)."
        ),
    )
    limit_reached: bool = Field(
        False,
        description=(
            "True when any query may be cut by its row limit: its raw SQL row count "
            "reached the limit, or its output after post-processing exceeded it. "
            "More rows may exist, so re-read with a higher limit before ranking or "
            "narrowing."
        ),
    )

    ignored_extra_form_data_keys: list[str] = Field(
        default_factory=list,
        description=(
            "extra_form_data keys that were accepted but not applied to the query"
        ),
    )
    filter_status: list[FilterStatus] = Field(
        default_factory=list,
        description=(
            "Engine status of each extra_form_data filter, in order; time_range "
            "is reported as __time_range"
        ),
    )
    from_dttm: datetime | None = Field(None, description=FROM_DTTM_DESCRIPTION)
    to_dttm: datetime | None = Field(None, description=TO_DTTM_DESCRIPTION)
    timezone: str | None = Field(None, description=TIMEZONE_DESCRIPTION)
    naive_time_bounds: bool | None = Field(
        None, description=NAIVE_TIME_BOUNDS_DESCRIPTION
    )

    data_freshness: datetime | None = Field(description="When data was last updated")

    # LLM-friendly summaries
    summary: str = Field(description="Human-readable data summary")
    insights: list[str] = Field(
        description=(
            "Key patterns discovered in the data, plus any accuracy caveats "
            "about how the data was retrieved (e.g. a missing query_context)"
        )
    )
    data_quality: dict[str, Any] = Field(
        description=(
            "Data quality assessment. Sampled completeness includes "
            "completeness_is_approximate=true and sampled_rows."
        )
    )
    recommended_visualizations: list[str] = Field(
        description="Suggested chart types for this data"
    )

    # Performance and metadata
    performance: PerformanceMetadata = Field(description="Query performance metrics")
    cache_status: CacheStatus | None = Field(
        None, description="Cache usage information"
    )

    # Export format fields
    csv_data: str | None = Field(None, description="CSV content when format='csv'")
    excel_data: str | None = Field(
        None, description="Base64-encoded Excel content when format='excel'"
    )
    format: str | None = Field(
        None, description="Export format used (json, csv, excel)"
    )

    # Inherit versioning
    schema_version: str = Field("2.0", description="Response schema version")
    api_version: str = Field("v1", description="MCP API version")


class GetChartPreviewRequest(QueryCacheControl):
    """Request for chart preview with cache control.

    When form_data_key is provided, the tool will render a preview using the unsaved
    chart configuration from cache, allowing you to preview what the user actually sees
    (not the saved version). This is useful when a user edits a chart in Explore but
    hasn't saved yet.

    For unsaved charts (no chart ID), provide only form_data_key to render a preview
    using the current chart configuration from cache.
    """

    model_config = ConfigDict(populate_by_name=True)

    identifier: int | str | None = Field(
        default=None,
        description=(
            "Chart identifier (ID, UUID). "
            "Optional when form_data_key is provided (for unsaved charts)."
        ),
        validation_alias=AliasChoices("identifier", "id", "chart_id"),
    )
    form_data_key: str | None = Field(
        default=None,
        description=(
            "Cache key for retrieving unsaved chart state. When a user "
            "edits a chart in Explore but hasn't saved, the current state is stored "
            "with this key. If provided, the tool renders a preview using this "
            "configuration instead of the saved chart configuration. "
            "Can be used alone (without identifier) for unsaved charts."
        ),
    )

    @model_validator(mode="after")
    def validate_identifier_or_form_data_key(self) -> "GetChartPreviewRequest":
        if not self.identifier and not self.form_data_key:
            raise ValueError(
                "At least one of 'identifier' or 'form_data_key' must be provided."
            )
        return self

    format: Literal["url", "ascii", "table", "vega_lite", "png"] = Field(
        default="ascii",
        description=(
            "Preview format: 'ascii' for text art (default), "
            "'url' for explore link, "
            "'table' for data table, "
            "'vega_lite' for interactive JSON specification, "
            "'png' for a rendered saved chart (authenticated users only; "
            "no unsaved state or extra filters)"
        ),
    )
    width: int | None = Field(
        default=800,
        description="Preview width in pixels (for url, vega_lite, and png formats)",
    )
    height: int | None = Field(
        default=600,
        description="Preview height in pixels (for url, vega_lite, and png formats)",
    )
    ascii_width: int | None = Field(
        default=80, description="ASCII chart width in characters (for ascii format)"
    )
    ascii_height: int | None = Field(
        default=20, description="ASCII chart height in lines (for ascii format)"
    )

    strict_filters: bool = Field(default=False, description=STRICT_FILTERS_DESCRIPTION)
    extra_form_data: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Extra form data to merge into the preview query, typically from "
            "dashboard native filters, so the preview reflects the filtered view. "
            'Format: {"filters": [{"col": "country", "op": "IN", "val": ["US"]}]}'
        ),
    )


class PNGPreview(BaseModel):
    """Rendered chart image, encoded without a shared thumbnail cache."""

    type: Literal["png"] = "png"
    mime_type: Literal["image/png"] = "image/png"
    data: str = Field(..., description="Base64-encoded PNG image")
    width: int = Field(..., description="Rendered PNG width in pixels")
    height: int = Field(..., description="Rendered PNG height in pixels")


# Discriminated union preview formats for type safety
class URLPreview(BaseModel):
    """URL-based preview format."""

    type: Literal["url"] = "url"
    preview_url: str = Field(
        ...,
        description=(
            "Explore URL for opening the chart. "
            "The scheme matches the configured instance URL "
            "(HTTPS in production/staging, HTTP in local development)."
        ),
    )
    width: int = Field(..., description="Requested Explore viewport width in pixels")
    height: int = Field(..., description="Requested Explore viewport height in pixels")
    supports_interaction: bool = Field(
        True, description="Explore URL supports chart interaction"
    )


class InteractivePreview(BaseModel):
    """Interactive HTML preview with JavaScript controls."""

    type: Literal["interactive"] = "interactive"
    html_content: str = Field(..., description="Embeddable HTML with Plotly/D3")
    preview_url: str = Field(..., description="Iframe-compatible URL")
    width: int = Field(..., description="Viewport width")
    height: int = Field(..., description="Viewport height")
    supports_pan: bool = Field(True, description="Supports pan interaction")
    supports_zoom: bool = Field(True, description="Supports zoom interaction")
    supports_hover: bool = Field(True, description="Supports hover details")


class ASCIIPreview(BaseModel):
    """ASCII art text representation."""

    type: Literal["ascii"] = "ascii"
    ascii_content: str = Field(..., description="Unicode art representation")
    width: int = Field(..., description="Character width")
    height: int = Field(..., description="Line height")
    supports_color: bool = Field(False, description="Uses ANSI color codes")


class VegaLitePreview(BaseModel):
    """Vega-Lite grammar of graphics specification."""

    type: Literal["vega_lite"] = "vega_lite"
    specification: dict[str, Any] = Field(..., description="Vega-Lite JSON spec")
    data_url: str | None = Field(None, description="External data URL")
    supports_streaming: bool = Field(False, description="Supports live data updates")


class TablePreview(BaseModel):
    """Tabular data preview format."""

    type: Literal["table"] = "table"
    table_data: str = Field(..., description="Formatted table content")
    row_count: int = Field(..., description="Number of rows displayed")
    supports_sorting: bool = Field(False, description="Table supports sorting")


# Modern discriminated union using | syntax
ChartPreviewContent = Annotated[
    URLPreview
    | InteractivePreview
    | ASCIIPreview
    | VegaLitePreview
    | TablePreview
    | PNGPreview,
    Field(discriminator="type"),
]


class GenerateChartResponse(BaseModel):
    """Comprehensive chart creation response with rich metadata."""

    # Core chart information
    chart: ChartInfo | None = Field(None, description="Complete chart metadata")

    # Multiple preview formats available
    previews: dict[str, ChartPreviewContent] = Field(
        default_factory=dict,
        description="Available preview formats keyed by format type",
    )
    preview_errors: dict[str, ChartError] = Field(
        default_factory=dict,
        description=(
            "Structured failures for requested preview formats that could not be "
            "rendered faithfully"
        ),
    )

    # LLM-friendly capabilities
    capabilities: ChartCapabilities | None = Field(
        None, description="Chart interaction capabilities"
    )
    semantics: ChartSemantics | None = Field(
        None, description="Semantic chart understanding"
    )

    # Navigation and context
    explore_url: str | None = Field(None, description="Edit chart in Superset")
    chart_type_label: str | None = Field(
        None,
        description=(
            "User-facing chart type label derived from the rendered visualization type"
        ),
    )
    embed_code: str | None = Field(None, description="HTML embed snippet")
    api_endpoints: dict[str, str] = Field(
        default_factory=dict, description="Related API endpoints for data/updates"
    )

    # Form data for rendering charts in external clients (chatbot rendering)
    form_data: dict[str, Any] = Field(
        default_factory=dict,
        description="Complete form_data configuration for rendering the chart",
    )
    form_data_key: str | None = Field(
        None,
        description="Cache key for the form_data, used in explore URLs",
    )

    # Performance and accessibility
    performance: PerformanceMetadata | None = Field(
        None, description="Performance metrics"
    )
    accessibility: AccessibilityMetadata | None = Field(
        None, description="Accessibility info"
    )

    # Success/error handling
    success: bool = Field(True, description="Whether chart creation succeeded")
    error: ChartGenerationError | None = Field(
        None, description="Error details if creation failed"
    )
    warnings: list[str] = Field(default_factory=list, description="Non-fatal warnings")

    # Inherit versioning
    schema_version: str = Field("2.0", description="Response schema version")
    api_version: str = Field("v1", description="MCP API version")


class ChartPreview(BaseModel):
    """Enhanced chart preview with discriminated union content."""

    chart_id: int
    form_data_key: str | None = Field(
        None, description="Cached chart state used to render this preview"
    )
    chart_name: str
    chart_type: str = Field(description="Type of chart visualization")
    explore_url: str = Field(description="URL to open chart in Superset for editing")

    # Type-safe preview content
    content: ChartPreviewContent = Field(
        description="Preview content in requested format"
    )

    # Rich metadata
    chart_description: str = Field(
        description="Human-readable description of the chart"
    )
    filter_status: list[FilterStatus] = Field(
        default_factory=list,
        description="Engine status of each extra_form_data filter, in order",
    )
    accessibility: AccessibilityMetadata = Field(
        description="Accessibility information"
    )
    performance: PerformanceMetadata = Field(description="Performance metrics")

    # Inherit versioning
    schema_version: str = Field("2.0", description="Response schema version")
    api_version: str = Field("v1", description="MCP API version")


class GetChartSqlRequest(BaseModel):
    """Request schema for get_chart_sql.

    Returns the rendered SQL query that a chart would execute, without actually
    running it. Useful for understanding what SQL a chart generates.

    Provide a chart identifier (ID or UUID). Optionally provide form_data_key
    to get the SQL for the unsaved chart state from the Explore view.
    """

    model_config = ConfigDict(populate_by_name=True)

    identifier: int | str | None = Field(
        default=None,
        description=(
            "Chart identifier - can be numeric ID or UUID string. "
            "Optional when form_data_key is provided (for unsaved charts)."
        ),
        validation_alias=AliasChoices("identifier", "id", "chart_id"),
    )
    form_data_key: str | None = Field(
        default=None,
        description=(
            "Cache key for retrieving unsaved chart state. When a user "
            "edits a chart in Explore but hasn't saved, the current state is stored "
            "with this key. If provided, the tool returns the SQL for the unsaved "
            "configuration instead of the saved version. "
            "Can be used alone (without identifier) for unsaved charts."
        ),
    )
    extra_form_data: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Extra form data to merge into the chart query before rendering SQL, "
            "typically from dashboard native filters. Same format accepted by "
            "get_chart_data. Format: "
            '{"filters": [{"col": "country", "op": "IN", "val": ["US"]}]}'
        ),
    )

    @model_validator(mode="after")
    def validate_identifier_or_form_data_key(self) -> "GetChartSqlRequest":
        if not self.identifier and not self.form_data_key:
            raise ValueError(
                "At least one of 'identifier' or 'form_data_key' must be provided."
            )
        return self


class GetChartPerformanceRequest(BaseModel):
    """Request schema for get_chart_performance."""

    model_config = ConfigDict(populate_by_name=True)

    identifier: int | str = Field(
        ...,
        description="Chart identifier - numeric ID or UUID string.",
        validation_alias=AliasChoices("identifier", "id", "chart_id"),
    )


class ChartPerformance(BaseModel):
    """Data cache settings of a chart."""

    chart_id: int = Field(..., description="Chart ID")
    chart_name: str | None = Field(None, description="Chart name")
    cache_timeout: int = Field(..., description="Effective data cache timeout (s)")
    cache_timeout_source: str = Field(
        ...,
        description=(
            "Where the timeout comes from: chart, dataset (its own timeout or "
            "its database's), DATA_CACHE_CONFIG or CACHE_DEFAULT_TIMEOUT"
        ),
    )
    cache_backend: str = Field(..., description="DATA_CACHE_CONFIG CACHE_TYPE")
    notes: list[str] = Field(default_factory=list, description="Caveats")


class ChartSql(BaseModel):
    """Response containing the rendered SQL for a chart."""

    chart_id: int | None = Field(None, description="Chart ID (null for unsaved charts)")
    chart_name: str | None = Field(
        None, description="Chart name (null for unsaved charts)"
    )
    sql: str = Field(..., description="The rendered SQL query for this chart")
    language: str | None = Field(None, description="Query language (e.g. 'sql')")
    datasource_name: str | None = Field(
        None, description="Name of the datasource the chart queries"
    )
    error: str | None = Field(
        None,
        description=(
            "Validation or parse error if the SQL could not be fully generated. "
            "When present, 'sql' may still contain a partial query."
        ),
    )


class AdhocFilter(BaseModel):
    """A single adhoc filter configured on a chart."""

    clause: str | None = Field(None, description="SQL clause: WHERE or HAVING")
    expression_type: str | None = Field(
        None,
        description=(
            "Filter expression type: SIMPLE for column-based filters, "
            "SQL for free-form SQL expressions"
        ),
    )
    subject: str | None = Field(
        None, description="Column name the filter applies to (SIMPLE filters)"
    )
    operator: str | None = Field(
        None,
        description="Filter operator (e.g. '==', '!=', 'IN', 'NOT IN', 'LIKE', '>')",
    )
    comparator: Any | None = Field(
        None, description="Filter value(s) to compare against"
    )
    sql_expression: str | None = Field(
        None,
        description="Free-form SQL expression (SQL expression type filters only)",
    )

    model_config = ConfigDict(extra="ignore")


class AppliedDashboardFilter(BaseModel):
    """A dashboard-level native filter resolved against a specific chart.

    Returned when get_chart_info is called with a dashboard_id. Values come
    from the filter's default state on the saved dashboard (not a permalink).
    """

    id: str | None = Field(None, description="Native filter ID")
    name: str | None = Field(None, description="Filter display name")
    filter_type: str | None = Field(
        None, description="Native filter type (e.g. filter_select, filter_range)"
    )
    column: str | None = Field(None, description="Target column the filter applies to")
    operator: str | None = Field(
        None,
        description=(
            "Filter operator as stored in extra_form_data (e.g. 'IN', '==', 'LIKE', "
            "or 'TIME_RANGE' for temporal filters with no target column)"
        ),
    )
    value: Any | None = Field(
        None, description="Filter value(s) from the default data mask"
    )
    status: str = Field(
        ...,
        description=(
            "Whether the filter contributes to the chart query: 'applied', "
            "'not_applied', or 'not_applied_uses_default_to_first_item_prequery'"
        ),
    )


class ChartFiltersInfo(BaseModel):
    """Structured representation of all filters applied to a chart."""

    adhoc_filters: list[AdhocFilter] = Field(
        default_factory=list,
        description=(
            "Adhoc filters configured on the chart. These are the primary "
            "filters visible in the chart's filter panel."
        ),
    )
    time_range: str | None = Field(
        None,
        description=(
            "Time range filter applied to the chart "
            f"(e.g. 'Last 7 days', 'No filter', {EXPLICIT_RANGE_EXAMPLE})"
        ),
    )
    granularity_sqla: str | None = Field(
        None,
        description="Temporal column used for time-based filtering",
    )
    extra_filters: list[dict[str, Any]] = Field(
        default_factory=list,
        description=("Extra filters applied from dashboard context or URL parameters"),
    )
    filters: list[dict[str, Any]] = Field(
        default_factory=list,
        description=(
            "Legacy top-level filters payload (older/simpler charts). "
            "These are plain column-operator-value dicts, distinct from "
            "adhoc_filters which use the newer expressionType format."
        ),
    )
    where: str | None = Field(
        None,
        description="Custom WHERE clause applied to the chart query",
    )
    having: str | None = Field(
        None,
        description="Custom HAVING clause applied to the chart query",
    )
    dashboard_filters: list[AppliedDashboardFilter] = Field(
        default_factory=list,
        description=(
            "Dashboard-level native filters in scope for this chart on the "
            "dashboard passed via get_chart_info's dashboard_id argument. Empty "
            "when no dashboard_id was provided or no native filter targets this "
            "chart."
        ),
    )

    active_filters: list[dict[str, Any]] = Field(
        default_factory=list,
        description=(
            "Dashboard native filters the user currently has ACTIVE on this chart "
            "(live selections forwarded from the dashboard via extra_form_data), "
            "distinct from saved/default filters. Active time ranges are reported "
            "separately under active_time_range."
        ),
    )
    active_time_range: str | None = Field(
        None,
        description=(
            "Dashboard time-range filter the user currently has ACTIVE on this "
            "chart, forwarded via extra_form_data.time_range."
        ),
    )


class RestoreChartRequest(BaseModel):
    """Request schema for restore_chart."""

    identifier: int | str = Field(
        ...,
        description=("Numeric chart ID or UUID (no slug). " + _DASHBOARD_TILE_HINT),
    )

    @field_validator("identifier", mode="before")
    @classmethod
    def reject_bool_identifier(cls, value: object) -> object:
        """bool is a subclass of int, so identifier=true would coerce to
        chart ID 1 and target the wrong object; reject it outright."""
        if isinstance(value, bool):
            raise ValueError("identifier must be an integer ID or UUID string")
        return value


class RestoreChartResponse(BaseModel):
    """Result of a restore_chart operation."""

    success: bool = Field(description="Whether the chart was restored from trash")
    restored_id: int | None = Field(None, description="ID of the restored chart")
    restored_name: str | None = Field(None, description="Name of the restored chart")
    message: str | None = Field(None, description="Human-readable outcome message")
    error: str | None = Field(None, description="Error message if the restore failed")
    error_type: str | None = Field(None, description="Type of error if failed")
    permission_denied: bool = Field(
        False,
        description=(
            "True when the caller lacks permission to restore the chart (do not "
            "retry; ask the user)."
        ),
    )


class ListChartVersionsRequest(ListVersionsRequestFields):
    """Request schema for list_chart_versions."""


class RestoreChartVersionRequest(RestoreVersionRequestFields):
    """Request schema for restore_chart_version."""


# Rebuild ChartInfo so Pydantic can resolve the ChartFiltersInfo forward reference.
ChartInfo.model_rebuild()


class DeleteChartRequest(BaseModel):
    """Request schema for delete_chart."""

    identifier: int | str = Field(
        ...,
        description=("Numeric chart ID or UUID (no slug). " + _DASHBOARD_TILE_HINT),
    )

    @field_validator("identifier", mode="before")
    @classmethod
    def reject_bool_identifier(cls, value: object) -> object:
        """bool is a subclass of int, so identifier=true would coerce to
        chart ID 1 and delete the wrong object; reject it outright."""
        if isinstance(value, bool):
            raise ValueError("identifier must be an integer ID or UUID string")
        return value


class DeleteChartResponse(BaseModel):
    """Result of a delete_chart operation."""

    success: bool = Field(description="Whether the chart was deleted")
    deleted_id: int | None = Field(None, description="ID of the deleted chart")
    deleted_name: str | None = Field(None, description="Name of the deleted chart")
    soft_deleted: bool = Field(
        False,
        description=(
            "True when the chart was soft-deleted (moved to trash, because the "
            "SOFT_DELETE feature flag is enabled) and can be restored by an "
            "owner or Admin. False means the delete was permanent."
        ),
    )
    message: str | None = Field(None, description="Human-readable outcome message")
    error: str | None = Field(None, description="Error message if the delete failed")
    error_type: str | None = Field(None, description="Type of error if failed")
    permission_denied: bool = Field(
        False,
        description=(
            "True when the caller lacks permission to delete the chart (do not "
            "retry; ask the user)."
        ),
    )
