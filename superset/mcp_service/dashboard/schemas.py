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
Pydantic schemas for dashboard-related responses

This module contains Pydantic models for serializing dashboard data
in a consistent and type-safe manner.

Example usage:
    # For detailed dashboard info
    dashboard_info = DashboardInfo(
        id=1,
        dashboard_title="Sales Dashboard",
        published=True,
        editors=[SubjectInfo(id=1, label="admin", type="USER")],
        tags=[TagInfo(id=1, name="sales")],
        charts=[DashboardChartSummary(id=1, slice_name="Sales Chart")]
    )

    # For dashboard list responses
    dashboard_list = DashboardList(
        dashboards=[
            DashboardInfo(
                id=1,
                dashboard_title="Sales Dashboard",
                published=True,
                tags=[TagInfo(id=1, name="sales")]
            )
        ],
        count=1,
        total_count=1,
        page=0,
        page_size=10,
        total_pages=1,
        has_next=False,
        has_previous=False,
        columns_requested=["id", "dashboard_title"],
        columns_loaded=["id", "dashboard_title", "published"],
        filters_applied={"published": True},
        pagination=PaginationInfo(
            page=0,
            page_size=10,
            total_count=1,
            total_pages=1,
            has_next=False,
            has_previous=False
        ),
        timestamp=datetime.now(timezone.utc)
    )
"""

from __future__ import annotations

import logging
import math
import re
from datetime import datetime, timezone
from typing import Annotated, Any, cast, Literal, TYPE_CHECKING

from pydantic import (
    AfterValidator,
    AliasChoices,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    field_validator,
    model_serializer,
    model_validator,
    PrivateAttr,
    SerializerFunctionWrapHandler,
    StrictBool,
    StrictFloat,
    StrictInt,
    StrictStr,
    with_config,
)
from pydantic.json_schema import SkipJsonSchema
from pydantic_core import PydanticCustomError
from typing_extensions import TypedDict

from superset.dashboards.tab_url_names import (
    build_active_tabs_param,
    build_tab_url,
    get_tab_tree,
    get_tab_url_paths,
    is_valid_tab_url_name,
    resolve_active_tabs,
    TAB_PATH_SEPARATOR,
    TAB_TYPE,
)
from superset.semantic_layers.access import is_semantic_layers_enabled

if TYPE_CHECKING:
    from superset.connectors.sqla.models import SqlaTable
    from superset.models.core import Database
    from superset.models.dashboard import Dashboard
    from superset.semantic_layers.models import SemanticLayer, SemanticView

from superset.daos.base import ColumnOperator, ColumnOperatorEnum
from superset.dashboards.filter_scope import _is_divider
from superset.exceptions import SupersetSecurityException
from superset.mcp_service.chart.schemas import (
    BigNumberHeadline,
    resolve_chart_datasource_id,
    resolve_chart_datasource_name,
    UnknownFieldCheckMixin,
)
from superset.mcp_service.common.cache_schemas import (
    CreatedByMeMixin,
    EditedByMeMixin,
    MetadataCacheControl,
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
from superset.mcp_service.dashboard.constants import (
    GRID_COLUMN_COUNT,
    GRID_DEFAULT_CHART_WIDTH,
    GRID_MAX_ROW_UNITS,
    GRID_MIN_ROW_UNITS,
)
from superset.mcp_service.dashboard.layout_placement import grid_units
from superset.mcp_service.privacy import (
    filter_user_directory_fields,
    strip_user_directory_fields_from_schema,
    user_can_view_data_model_metadata,
)
from superset.mcp_service.system.schemas import (
    serialize_subject_object,
    SubjectInfo,
    TagInfo,
)
from superset.mcp_service.utils.response_utils import (
    humanize_timestamp,
    OmittedFieldsBuilder,
)
from superset.mcp_service.utils.sanitization import (
    _remove_dangerous_unicode,
    sanitize_user_input,
    sanitize_user_input_with_changes,
)
from superset.mcp_service.utils.schema_utils import (
    field_validation_error,
    OmittedMeansUnchanged,
)
from superset.mcp_service.utils.serialization import JsonSafeRows, OptionalRowCount
from superset.mcp_service.utils.url_utils import get_superset_base_url
from superset.utils.core import DatasourceType
from superset.utils.json import loads as json_loads


class DashboardError(BaseModel):
    """Error response for dashboard operations"""

    error: str = Field(..., description="Error message")
    error_type: str = Field(..., description="Type of error")
    timestamp: str | datetime | None = Field(None, description="Error timestamp")

    model_config = ConfigDict(ser_json_timedelta="iso8601")

    @classmethod
    def create(cls, error: str, error_type: str) -> "DashboardError":
        """Create a standardized DashboardError with timestamp."""
        return cls(
            error=error,
            error_type=error_type,
            timestamp=datetime.now(timezone.utc),
        )


def serialize_tag_object(tag: Any) -> TagInfo | None:
    """Serialize a tag object to TagInfo"""
    if not tag:
        return None

    return TagInfo(
        id=getattr(tag, "id", None),
        name=getattr(tag, "name", None),
        type=getattr(tag, "type", None),
        description=getattr(tag, "description", None),
    )


class DashboardFilter(ColumnOperator):
    """Filter object for dashboard listing."""

    col: Literal[  # pyright: ignore[reportIncompatibleVariableOverride]
        "dashboard_title",
        "published",
        "editor",
        "favorite",
        "created_by_fk",
        "changed_by_fk",
    ] = Field(
        ...,
        description=(
            "Column to filter on. Use "
            "get_schema(model_type='dashboard') for available "
            "filter columns. To filter by a person, first call find_users to "
            "resolve a name to a user ID, then filter by created_by_fk or "
            "changed_by_fk with that integer ID."
        ),
    )
    opr: ColumnOperatorEnum = Field(
        ...,
        description="Operator to use. Use get_schema(model_type='dashboard') for "
        "available operators.",
    )
    value: str | int | float | bool | list[str | int | float | bool] = Field(
        ..., description="Value to filter by (type depends on col and opr)"
    )


class ListDashboardsRequest(
    UnknownFieldCheckMixin,
    EditedByMeMixin,
    CreatedByMeMixin,
    MetadataCacheControl,
    PaginatedListRequest[DashboardFilter],
):
    """Request schema for list_dashboards with clear, unambiguous types."""

    edited_by_me: bool = Field(
        default=False,
        description=(
            "Only dashboards where the current user is a direct USER editor "
            "(the dashboard ownership representation). Does not include access "
            "inherited from roles or groups. Use this for dashboards I own. "
            "Combining with created_by_me returns creator OR owner, not both."
        ),
    )

    # Never silently discard a misspelled scope filter (e.g. owned_by_me).
    model_config = ConfigDict(extra="forbid")

    order_column: Annotated[
        str | None,
        Field(
            default=None,
            description=(
                "Sortable columns: id, dashboard_title, slug, published, "
                "changed_on, created_on; "
                "changed_on_delta_humanized is an alias for changed_on."
            ),
        ),
    ]

    search: Annotated[
        str | None,
        Field(
            default=None,
            description=(
                "Search matches titles and slugs only, not people. Resolve names "
                "with find_users and filter by created_by_fk or changed_by_fk "
                "using the user ID. Mutually exclusive with 'filters'."
            ),
        ),
    ]

    deleted_state: Annotated[
        Literal["include", "only"] | None,
        Field(
            default=None,
            description=(
                "Find soft-deleted dashboards in Recently archived (trash). "
                "Use 'only' for archived dashboards or 'include' for live and "
                "archived dashboards. Omit for live dashboards only (default). "
                "Archived rows have a non-null deleted_at and are limited to "
                "dashboards the caller can edit (admins see all). Some restorable "
                "dashboards may be missing. Only dashboards deleted with SOFT_DELETE "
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


DEFAULT_GET_DASHBOARD_INFO_COLUMNS: list[str] = [
    "id",
    "dashboard_title",
    "slug",
    "description",
    "certified_by",
    "certification_details",
    "published",
    "is_managed_externally",
    "external_url",
    "created_on",
    "changed_on",
    "uuid",
    "embedded_uuid",
    "url",
    "created_on_humanized",
    "changed_on_humanized",
    "chart_count",
    "tags",
    "charts",
    "native_filters",
    "cross_filters_enabled",
    "is_permalink_state",
    "permalink_key",
]


def _validate_filter_value_text(value: str) -> str:
    """Reject unpaired surrogates that cannot be represented in the UTF-8 response."""
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as ex:
        raise ValueError("Filter discovery strings must be valid UTF-8") from ex
    return value


FilterValueText = Annotated[StrictStr, AfterValidator(_validate_filter_value_text)]


def _validate_filter_value_scalar(value: object) -> object:
    """Reject non-JSON scalars without coercing their type or content."""
    if value is not None and type(value) not in (str, int, float, bool):
        raise ValueError("Filter values must be JSON scalars")
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("Filter values must be finite")
    return value


FilterValueScalar = Annotated[
    FilterValueText | StrictBool | StrictInt | StrictFloat | None,
    BeforeValidator(_validate_filter_value_scalar),
]


def _omit_mode_default(schema: dict[str, Any]) -> None:
    """Advertise a presence-sensitive mode without a default to materialize."""
    schema.pop("default", None)


def _omit_mode_default_and_null(schema: dict[str, Any]) -> None:
    """Advertise a non-null presence-sensitive string without a default."""
    _omit_mode_default(schema)
    branches = [b for b in schema.pop("anyOf", []) if b.get("type") != "null"]
    if len(branches) == 1:
        schema.update(branches[0])


class FilterValueRequest(BaseModel):
    """One bounded dropdown listing, literal search, or exact typed probe."""

    model_config = ConfigDict(extra="forbid")

    filter_id: FilterValueText = Field(
        min_length=1, description="Configured native filter ID"
    )
    limit: StrictInt = Field(default=25, ge=1, le=100)
    # Mode is chosen by presence, so neither field advertises a default that a
    # client could fill in and turn a listing into a search or a null probe.
    search: FilterValueText | None = Field(
        default=None, max_length=200, json_schema_extra=_omit_mode_default_and_null
    )
    exact_value: FilterValueScalar = Field(
        default=None, json_schema_extra=_omit_mode_default
    )

    @model_validator(mode="after")
    def _validate_mode(self) -> "FilterValueRequest":
        """Distinguish an explicit null probe from an absent probe."""
        if "search" in self.model_fields_set:
            if self.search is None:
                raise ValueError("search must be a string")
            if "exact_value" in self.model_fields_set:
                raise ValueError("search and exact_value are mutually exclusive")
        return self

    @model_serializer(mode="wrap")
    def _preserve_mode_presence(self, serializer: Any) -> dict[str, Any]:
        """Keep round trips from turning list requests into exact-null probes."""
        data = serializer(self)
        for field in ("search", "exact_value"):
            if field not in self.model_fields_set:
                data.pop(field, None)
        return data


class ProposedFilterValues(BaseModel):
    """Read-only select-ancestor override, validated before use."""

    model_config = ConfigDict(extra="forbid")

    filter_id: FilterValueText = Field(min_length=1)
    values: list[FilterValueScalar] = Field(max_length=20)


FilterValueReason = Literal[
    "row_limit",
    "query_budget",
    "scheduling_budget",
    "response_limit",
    "permission_denied",
    "state_missing",
    "state_invalid",
    "parent_unresolved",
    "proposal_invalid",
    "unsupported_filter",
    "unsupported_target",
    "unsupported_search",
    "query_not_executed",
    "query_failed",
    "invalid_scalar",
]


class NativeFilterAvailableValues(BaseModel):
    """Exact dropdown scalars and the limits of their completeness claim."""

    status: Literal[
        "complete", "truncated", "unavailable", "unsupported", "not_requested"
    ]
    values: list[FilterValueScalar] = Field(default_factory=list)
    query_mode: Literal["list", "contains", "exact"] = "list"
    search: str | None = None
    exact_value: FilterValueScalar = None
    reason: FilterValueReason | None = None
    scope: Literal["filter_selection"] = "filter_selection"

    @model_validator(mode="after")
    def _validate_status(self) -> "NativeFilterAvailableValues":
        """Prevent empty failures from masquerading as complete results."""
        if self.status in ("complete", "not_requested"):
            if self.reason is not None:
                raise ValueError("Complete/not_requested results have no reason")
        elif self.reason is None:
            raise ValueError("Incomplete results require a reason")
        if (
            self.status in ("unavailable", "unsupported", "not_requested")
            and self.values
        ):
            raise ValueError("Unavailable results cannot contain values")
        if self.query_mode == "exact" and "exact_value" not in self.model_fields_set:
            raise ValueError("Exact results must echo exact_value")
        return self

    @model_serializer(mode="wrap")
    def _omit_nonexact_echo(self, serializer: Any) -> dict[str, Any]:
        """Only exact probes include an exact_value echo, including null."""
        data = serializer(self)
        if self.query_mode != "exact":
            data.pop("exact_value", None)
        return data


class FilterValueDiscovery(BaseModel):
    """Pagination of definitions and successful read-only parent previews."""

    scope: Literal["filter_selection"] = "filter_selection"
    total_filter_count: int = Field(ge=0)
    offset: int | None = None
    next_offset: int | None = None
    validated_proposed_filter_values: list[ProposedFilterValues] = Field(
        default_factory=list
    )
    query_count: int = Field(default=0, ge=0, le=20)


class GetDashboardInfoRequest(MetadataCacheControl):
    """Request schema for dashboard identifiers and shared permalink URLs.

    permalink_key retrieves the user's applied filter state, not just defaults.
    """

    model_config = ConfigDict(populate_by_name=True)

    @model_validator(mode="before")
    @classmethod
    def _validate_discovery_identifiers(cls, value: Any) -> Any:
        """Do not hide conflicting identifier aliases on a choice request."""
        if isinstance(value, dict) and value.get("include_filter_values") is True:
            identifiers = [
                value[name]
                for name in ("identifier", "id", "dashboard_id")
                if name in value
            ]
            if any(isinstance(identifier, bool) for identifier in identifiers):
                raise ValueError(
                    "identifier must be a dashboard ID, UUID, slug, or permalink"
                )
            if len({str(identifier) for identifier in identifiers}) > 1:
                raise ValueError("Conflicting dashboard identifier aliases")
        return value

    identifier: Annotated[
        int | str | None,
        Field(
            description=(
                "Dashboard ID, UUID, slug, bare permalink key, or a shared URL "
                "containing /superset/dashboard/p/<key>/. Omit when "
                "permalink_key is provided."
            ),
            default=None,
            validation_alias=AliasChoices("identifier", "id", "dashboard_id"),
        ),
    ]
    permalink_key: str | None = Field(
        default=None,
        description=(
            "Key from a shared dashboard URL such as "
            "'/superset/dashboard/p/<key>/'. Resolves the dashboard and returns "
            "the shared active-tab and filter context; no identifier is required."
        ),
        # Discovery treats an explicit null as invalid state, so a filled-in
        # default must not be able to supply one.
        json_schema_extra=_omit_mode_default,
    )
    tab: str | None = Field(
        default=None,
        description=(
            "Tab ID, URL name path (e.g. regions/emea), or exact title; "
            "returns tab_url."
        ),
    )
    filter_state: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Direct active filters describing the user's dashboard view. "
            'Accepts dashboard dataMask state, e.g. {"dataMask": '
            '{"<configured filter ID>": {"filterState": {"value": ["EMEA"]}}}}, '
            'or {"applied_filters": [{"col": "region", "op": "IN", '
            '"val": ["EMEA"]}]}. Ignored '
            "when permalink_key is provided. Use returned filter_state as context. "
            "Restricted users receive native_filter_values (names, types, values, "
            "labels, exclusion flags), not raw dataMask/column targets. "
            "native_filter_values_incomplete flags unsupported filters/chart state "
            "that cannot be summarized safely. Choice discovery requires dataMask."
        ),
        json_schema_extra=_omit_mode_default,
    )
    include_filter_values: StrictBool = Field(
        default=False,
        description=(
            "Discover dropdown choices for changing selections, not analytical results."
        ),
    )
    # Discovery controls are presence-sensitive, so the schema advertises no
    # defaults a client could fill in and have rejected without opt-in.
    filter_value_requests: list[FilterValueRequest] | None = Field(
        default=None,
        min_length=1,
        max_length=20,
        description="Unique IDs; literal search or strict exact_value, including null.",
        json_schema_extra=_omit_mode_default_and_null,
    )
    filter_values_offset: StrictInt = Field(
        default=0,
        ge=0,
        description="Page 20 filter definitions; incompatible with explicit IDs.",
        json_schema_extra=_omit_mode_default,
    )
    proposed_filter_values: list[ProposedFilterValues] | None = Field(
        default=None,
        min_length=1,
        max_length=20,
        description="Read-only select-ancestor preview; never changes live selections.",
        json_schema_extra=_omit_mode_default_and_null,
    )
    select_columns: Annotated[
        list[str],
        Field(
            default_factory=lambda: list(DEFAULT_GET_DASHBOARD_INFO_COLUMNS),
            description=(
                "Top-level response fields; defaults exclude 'css' (raw CSS, "
                "potentially KBs) and 'filter_state' (shared/applied filter context). "
                "Override with "
                "e.g. ['id','dashboard_title','charts'], or add 'css' for raw CSS. "
                "Charts/native_filters may be capped: check chart_count and "
                "_truncation_notes. For all charts, call list_charts with "
                'request={"filters": [{"col": "dashboards", "opr": "eq", '
                '"value": <dashboard id>}]} and paginate with page/page_size.'
            ),
            validation_alias=AliasChoices("select_columns", "columns"),
        ),
    ]

    @field_validator("select_columns", mode="before")
    @classmethod
    def _parse_select_columns(cls, value: Any) -> Any:
        from superset.mcp_service.utils.schema_utils import parse_json_or_list

        if value is None:
            return list(DEFAULT_GET_DASHBOARD_INFO_COLUMNS)
        parsed = parse_json_or_list(value, "select_columns")
        return parsed if parsed else list(DEFAULT_GET_DASHBOARD_INFO_COLUMNS)

    @model_validator(mode="after")
    def _validate_discovery_controls(self) -> "GetDashboardInfoRequest":
        """Require opt-in and reject ambiguous pagination or duplicate IDs."""
        controls = {
            "filter_value_requests",
            "filter_values_offset",
            "proposed_filter_values",
        }
        supplied = self.model_fields_set & controls
        if supplied and not self.include_filter_values:
            raise ValueError("Discovery controls require include_filter_values=true")
        if (
            self.filter_value_requests is not None
            and "filter_values_offset" in supplied
        ):
            raise ValueError(
                "filter_values_offset cannot accompany filter_value_requests"
            )
        for field in ("filter_value_requests", "proposed_filter_values"):
            items = getattr(self, field)
            if field in supplied and items is None:
                raise ValueError(f"{field} must be a nonempty list")
            if items is not None and len({item.filter_id for item in items}) != len(
                items
            ):
                raise ValueError(f"{field} contains duplicate filter IDs")
        return self

    @model_serializer(mode="wrap")
    def _preserve_discovery_presence(self, serializer: Any) -> dict[str, Any]:
        """Preserve optional-control presence when clients serialize a request."""
        data = serializer(self)
        for field in (
            "filter_value_requests",
            "filter_values_offset",
            "proposed_filter_values",
        ):
            if field not in self.model_fields_set:
                data.pop(field, None)
        if self.include_filter_values:
            for field in ("filter_state", "permalink_key"):
                if field not in self.model_fields_set:
                    data.pop(field, None)
        return data

    @model_validator(mode="after")
    def _require_identifier_or_permalink(self) -> "GetDashboardInfoRequest":
        identifier_is_blank = self.identifier is None or (
            isinstance(self.identifier, str) and not self.identifier.strip()
        )
        permalink_is_blank = (
            self.permalink_key is None or not self.permalink_key.strip()
        )
        if identifier_is_blank and permalink_is_blank:
            raise ValueError("Provide identifier or permalink_key")
        return self


class GetDashboardLayoutRequest(BaseModel):
    """Dashboard layout, optionally scoped."""

    identifier: Annotated[
        int | str | None,
        Field(
            default=None,
            description=(
                "Dashboard ID/UUID/slug or permalink; optional with permalink_key."
            ),
        ),
    ]
    permalink_key: str | None = Field(
        default=None,
        description=("Shared permalink key."),
    )
    include_components: bool = Field(
        default=False,
        description=(
            "Include component coordinates and text previews; ignored with tabs_only."
        ),
    )
    components_limit: int = Field(
        default=100,
        ge=1,
        le=100,
        description="Component page size; only used with include_components=true.",
    )
    components_offset: int = Field(
        default=0,
        ge=0,
        description="Component offset in scope; ignored with tabs_only.",
    )
    tabs_only: bool = Field(
        default=False,
        description=("Only tab_tree (no placements)."),
    )
    tab: str | None = Field(
        default=None,
        description=("Tab subtree: ID, then URL name path (a/b), then exact title."),
    )
    untabbed_only: bool = Field(
        default=False,
        description=(
            "Only charts outside every tab; cannot combine with tab or tabs_only."
        ),
    )

    @model_validator(mode="after")
    def _require_identifier_or_permalink(self) -> "GetDashboardLayoutRequest":
        identifier_is_blank = self.identifier is None or (
            isinstance(self.identifier, str) and not self.identifier.strip()
        )
        permalink_is_blank = (
            self.permalink_key is None or not self.permalink_key.strip()
        )
        if identifier_is_blank and permalink_is_blank:
            raise ValueError("Provide identifier or permalink_key")
        return self


# Per-dataset caps keep responses small enough for LLM context: wide
# datasets can have hundreds of columns, which would dwarf the fields an
# agent actually needs to configure native filters.
MAX_DASHBOARD_DATASET_COLUMNS: int = 100
MAX_DASHBOARD_DATASET_METRICS: int = 50


class GetDashboardDatasetsRequest(BaseModel):
    """Dashboard lookup plus per-dataset detail caps."""

    identifier: Annotated[
        int | str,
        Field(description="Dashboard ID, UUID or slug"),
    ]

    max_columns: int = Field(
        MAX_DASHBOARD_DATASET_COLUMNS,
        ge=0,
        le=MAX_DASHBOARD_DATASET_COLUMNS,
        description="Cap; 0: totals only.",
    )
    max_metrics: int = Field(
        MAX_DASHBOARD_DATASET_METRICS,
        ge=0,
        le=MAX_DASHBOARD_DATASET_METRICS,
        description="Cap; 0: totals only.",
    )


logger = logging.getLogger(__name__)


class NativeFilterSummary(BaseModel):
    """Lightweight summary of a native filter for LLM consumption.

    Extracts only the fields needed to understand what filters are
    available on a dashboard: name, type, and which columns they target.
    """

    id: str | None = Field(None, description="Filter ID")
    name: str | None = Field(None, description="Filter display name")
    filter_type: str | None = Field(
        None, description="Filter type (e.g. filter_select, filter_range)"
    )
    targets: list[dict[str, Any]] = Field(
        default_factory=list,
        description="Filter targets (column name and dataset ID)",
    )
    cascade_parent_ids: list[str] = Field(
        default_factory=list,
        description=(
            "IDs of the direct parent filters that narrow this filter's "
            "choices (its dependencies). Empty when the filter is independent."
        ),
    )


class NativeFilterValueSummary(NativeFilterSummary):
    """Native filter metadata with optional authorized dropdown choices."""

    available_values: NativeFilterAvailableValues | None = None

    @model_serializer(mode="wrap")
    def _omit_unrequested_choices(self, serializer: Any) -> dict[str, Any]:
        """Keep metadata-only native filter summaries backward compatible."""
        data = serializer(self)
        if self.available_values is None:
            data.pop("available_values", None)
        return data


class DashboardChartSummary(BaseModel):
    """Lightweight chart representation for dashboard context.

    Contains only the fields needed for LLMs to understand which charts
    are on a dashboard, omitting verbose fields like form_data, tags,
    editors, and timestamps that bloat the response.
    """

    id: int | None = Field(None, description="Chart ID")
    slice_name: str | None = Field(None, description="Chart name")
    viz_type: str | None = Field(None, description="Visualization type")
    datasource_id: int | None = Field(
        None, description="ID of the dataset (or semantic view) the chart queries"
    )
    datasource_type: str | None = Field(
        None,
        description=(
            "Type of the datasource; datasource_id is only unique within this type"
        ),
    )
    datasource_name: str | None = Field(
        None,
        description=(
            "Current name of the dataset (or semantic view) the chart queries, "
            "resolved from the live datasource"
        ),
    )
    url: str | None = Field(None, description="Chart explore page URL")
    description: str | None = Field(None, description="Chart description")


class DashboardInfo(BaseModel):
    id: int | None = None
    dashboard_title: str | None = None
    slug: str | None = None
    description: str | None = None
    css: str | None = None
    certified_by: str | None = None
    certification_details: str | None = None
    published: bool | None = None
    is_managed_externally: bool | None = None
    external_url: str | None = None
    created_on: str | datetime | None = None
    changed_on: str | datetime | None = None
    uuid: str | None = None
    deleted_at: str | datetime | None = Field(
        None,
        description=(
            "When the dashboard was moved to trash (soft-deleted); null for "
            "live dashboards. Only populated when listing with deleted_state."
        ),
    )
    embedded_uuid: str | None = Field(
        None,
        description=(
            "Embedded UUID for this dashboard. This is the UUID required when "
            "generating guest tokens for embedded dashboards "
            "(resources[].id in the guest token payload). "
            "Only present when the dashboard has been configured for embedding "
            "via the Embed Dashboard UI. Distinct from `uuid` (the internal "
            "dashboard UUID) — using the wrong one causes 403 errors in guest "
            "token validation."
        ),
    )
    url: str | None = None
    tab_url: str | None = Field(
        None, description="Dashboard URL opening on the requested or shared tab"
    )
    created_on_humanized: str | None = None
    changed_on_humanized: str | None = None
    chart_count: int = 0
    editors: list[SubjectInfo] = Field(default_factory=list)
    tags: list[TagInfo] = Field(default_factory=list)
    charts: list[DashboardChartSummary] = Field(
        default_factory=list,
        description=(
            "Charts on this dashboard. May be capped below chart_count "
            "(cap: MCP_RESPONSE_SIZE_CONFIG['max_list_items']) when the full "
            "response would exceed the size budget. "
            "Compare len(charts) to chart_count to detect this. For "
            "dashboards with more charts than the cap, call list_charts "
            "with filters=[{'col': 'dashboards', 'opr': 'eq', "
            "'value': <this dashboard's id>}] and page through with "
            "page/page_size to retrieve the complete list regardless of "
            "size."
        ),
    )

    # Structured filter information extracted from json_metadata
    native_filters: list[NativeFilterSummary] = Field(
        default_factory=list,
        description=(
            "Native filters configured on this dashboard. Extracted from "
            "json_metadata for LLM consumption. Includes filter name/type, "
            "and target columns only when data-model metadata is allowed. "
            "Subject to the same max_list_items cap as charts, though "
            "dashboards rarely have enough native filters to hit it; "
            "operators can raise MCP_RESPONSE_SIZE_CONFIG['max_list_items'] "
            "for tenants that do."
        ),
    )
    cross_filters_enabled: bool | None = Field(
        None,
        description="Whether cross-filtering between charts is enabled.",
    )

    # Omission metadata — tells the agent what was stripped and why
    omitted_fields: dict[str, str] = Field(
        default_factory=dict,
        description=(
            "Fields omitted from this response to reduce size. Keys are field "
            "names, values describe what was omitted and how to access the full "
            "data. Useful filter information has been extracted into "
            "native_filters and cross_filters_enabled above."
        ),
    )

    # Fields for permalink/filter state support
    permalink_key: str | None = Field(
        default=None,
        description=(
            "Permalink key used to retrieve filter state. When present, indicates "
            "the filter_state came from a permalink rather than the default dashboard."
        ),
    )
    filter_state: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Filter state from a permalink snapshot or caller-supplied context. "
            "Contains dataMask (native filter values), activeTabs, anchor, and "
            "urlParams. A shared snapshot does not prove the requesting user "
            "selected these values. For users without "
            "data-model metadata access, dataMask and chartStates are omitted. "
            "native_filter_values provides configured filter names, types and selected "
            "values without targets. native_filter_values_incomplete signals omitted "
            "context; never interpret missing context as an unfiltered dashboard."
        ),
    )
    is_permalink_state: bool = Field(
        default=False,
        description=(
            "True if the filter_state came from a permalink rather than the default "
            "dashboard configuration. When true, the filter_state reflects what the "
            "user sees in the dashboard, not the default filter state."
        ),
    )

    # Raw position_json kept for tab lookups; never serialized.
    _position_json: str | None = PrivateAttr(default=None)

    model_config = ConfigDict(
        from_attributes=True,
        ser_json_timedelta="iso8601",
        json_schema_extra=strip_user_directory_fields_from_schema,
    )

    def find_tab_ids(self, selector: str) -> list[str]:
        """Return the IDs of the tabs matching a tab selector."""
        return find_tab_ids(_parse_position_json(self._position_json), selector)

    def tab_url_for(self, tab_id: str) -> str | None:
        """Return the dashboard URL opening on the given tab."""
        position = _parse_position_json(self._position_json)
        path = get_tab_url_paths(position).get(tab_id) if position else None
        return build_tab_url(self.url, path) if self.url and path else None

    def active_tabs_url(self, active_tabs: list[str]) -> str | None:
        """Return the dashboard URL opening on the given active tab IDs.

        The IDs are resolved the way the browser resolves a permalink's, so a
        lone nested tab ID also opens the tabs enclosing it.
        """
        position = _parse_position_json(self._position_json)
        param = (
            build_active_tabs_param(
                position, resolve_active_tabs(position, active_tabs).tab_ids
            )
            if position
            else None
        )
        return build_tab_url(self.url, param) if self.url and param else None

    @model_serializer(mode="wrap")
    def _filter_fields_by_context(self, serializer: Any, info: Any) -> dict[str, Any]:
        """Filter fields based on serialization context.

        If context contains 'select_columns', only include those fields.
        Otherwise, include all fields (default behavior).
        """
        # Get full serialization
        data = filter_user_directory_fields(serializer(self))

        # Check if we have a context with select_columns
        if info.context and isinstance(info.context, dict):
            select_columns = info.context.get("select_columns")
            if select_columns:
                # Filter to only requested fields
                return {k: v for k, v in data.items() if k in select_columns}

        return data


class DashboardInfoWithFilterValues(DashboardInfo):
    """Dashboard information and optional native filter choices."""

    # These response-only summaries narrow the base model's mutable-list element type.
    native_filters: list[NativeFilterValueSummary] = Field(  # type: ignore[assignment, unused-ignore]
        default_factory=list,
        description=DashboardInfo.model_fields["native_filters"].description,
    )
    filter_value_discovery: FilterValueDiscovery | None = None

    @model_serializer(mode="wrap")
    def _filter_fields_by_context(self, serializer: Any, info: Any) -> dict[str, Any]:
        """Keep metadata-only responses compatible while advertising opt-in fields."""
        data = super()._filter_fields_by_context(serializer, info)
        if self.filter_value_discovery is None:
            data.pop("filter_value_discovery", None)
        return data


class DashboardList(PaginatedResponse[DashboardFilter]):
    dashboards: list[DashboardInfo]


class AddChartToDashboardRequest(BaseModel):
    """Request schema for adding a chart to an existing dashboard."""

    model_config = ConfigDict(populate_by_name=True)

    dashboard_id: int = Field(
        ...,
        description="ID of the dashboard to add the chart to",
        validation_alias=AliasChoices("dashboard_id", "dashboard", "id"),
    )
    chart_id: int = Field(
        ...,
        description="ID of the chart to add to the dashboard",
        validation_alias=AliasChoices("chart_id", "chart"),
    )
    target_tab: str | None = Field(
        None,
        min_length=1,
        description=(
            "Tab to place the chart in. Accepts a tab display name "
            "(e.g. 'Sales') or a tab component ID (e.g. 'TAB-abc123'). "
            "Display-name matching is case-insensitive and strips all emoji; "
            "component ID matching is case-sensitive and exact. "
            "When not found, the error response lists all available tab names. "
            "When omitted on a tabbed dashboard the chart is placed in the "
            "first tab."
        ),
    )


class DashboardMutationErrorFields(BaseModel):
    """Shared error and permission fields for governance mutations."""

    error: str | None = Field(None, description="Error message, if operation failed")
    permission_denied: bool = Field(
        default=False,
        description=(
            "True when the user lacks edit rights on the target dashboard. "
            "Remediation: ask the user to grant access; do not retry as-is."
        ),
    )
    managed_externally: bool = Field(
        default=False,
        description=(
            "True when the mutation was refused because the dashboard is "
            "managed externally. This is not an access denial: permissions "
            "and retries cannot change it; its source of truth is external."
        ),
    )


class AddChartToDashboardResponse(DashboardMutationErrorFields):
    """Response schema for adding chart to dashboard."""

    dashboard: DashboardInfo | None = Field(
        None, description="The updated dashboard info, if successful"
    )
    dashboard_url: str | None = Field(
        None, description="URL to view the updated dashboard"
    )
    position: dict[str, Any] | None = Field(
        None, description="Position information for the added chart"
    )
    permission_denied: bool = Field(
        default=False,
        description=(
            "True when the operation failed because the current user does not "
            "have edit rights on the target dashboard or access to the chart. "
            "Do not retry or create another dashboard to bypass denied chart "
            "access. For a dashboard-edit denial, ask the user before creating "
            "a new dashboard; chart access must still be checked."
        ),
    )


class RemoveChartFromDashboardRequest(BaseModel):
    """Request schema for removing a chart from an existing dashboard."""

    dashboard_id: int = Field(
        ..., description="ID of the dashboard to remove the chart from"
    )
    chart_id: int = Field(
        ..., description="ID of the chart to remove from the dashboard"
    )


class RemoveChartFromDashboardResponse(DashboardMutationErrorFields):
    """Response schema for removing a chart from a dashboard."""

    dashboard: DashboardInfo | None = Field(
        None, description="The updated dashboard info, if successful"
    )
    dashboard_url: str | None = Field(
        None, description="URL to view the updated dashboard"
    )
    removed_layout_keys: list[str] = Field(
        default_factory=list,
        description=(
            "Layout component IDs that were removed from position_json "
            "(the CHART components plus any ROW/COLUMN containers that "
            "became empty as a result)."
        ),
    )
    permission_denied: bool = Field(
        default=False,
        description=(
            "True when the operation failed because the current user does not "
            "have edit rights on the target dashboard. When True, inform the "
            "user — do NOT attempt a workaround without confirming first."
        ),
    )


@with_config(ConfigDict(extra="allow"))
class DashboardMetadataOverrides(TypedDict, total=False):
    cross_filters_enabled: StrictBool


class GenerateDashboardRequest(BaseModel):
    """Request schema for generating a dashboard."""

    model_config = ConfigDict(populate_by_name=True)

    chart_ids: list[int] = Field(
        ...,
        description="List of chart IDs to include in the dashboard",
        min_length=1,
        max_length=250,
    )
    dashboard_title: str | None = Field(
        None,
        description=(
            "Dashboard title; if omitted, empty, or whitespace-only, generated "
            "descriptively from chart names."
        ),
        validation_alias=AliasChoices("dashboard_title", "title", "name"),
    )
    description: str | None = Field(None, description="Description for the dashboard")
    published: bool = Field(
        default=False, description="Whether to publish the dashboard"
    )
    slug: str | None = Field(
        None,
        max_length=255,
        description=(
            "Optional URL slug for the dashboard. When set, the dashboard "
            "is reachable at /dashboard/<slug>/ instead of "
            "/dashboard/<id>/. Must be unique across the instance."
        ),
    )
    position_json: dict[str, Any] | None = Field(
        None,
        description=(
            "Optional explicit dashboard layout (Superset's position_json "
            "dict). When set, replaces the auto-generated layout entirely. "
            "Pass this when you need custom row composition, MARKDOWN "
            "blocks, HEADER components, or specific chart widths/heights. "
            "Omit for an auto-generated 2-column grid from chart_ids. "
            "Each component's parents is recomputed from its children edges "
            "before saving; omitted or incomplete parents arrays are fine."
        ),
    )
    json_metadata_overrides: DashboardMetadataOverrides | None = Field(
        None,
        description=(
            "Optional overrides applied on top of the default "
            "json_metadata. Common fields: label_colors (per-series brand "
            "palette, e.g. {'Electronics': '#4C78A8'}), color_scheme "
            "(named Superset palette), cross_filters_enabled (bool, "
            "default False — set True for interactive dashboards), "
            "shared_label_colors (list of label names for cross-chart "
            "color consistency). Merged shallowly into the defaults; pass "
            "only the keys you want to override."
        ),
    )
    css: str | None = Field(
        None,
        max_length=50000,
        description=(
            "Optional dashboard-level CSS. Useful for hiding chart chrome "
            "(kebab menus, cross-filter chips) on print-ready dashboards, "
            "or tweaking padding/typography. Applied as-is to the "
            "dashboard's css field."
        ),
    )
    sanitization_warnings: SkipJsonSchema[list[str]] = Field(
        default_factory=list,
        description=(
            "Internal: warnings emitted when user input was altered by "
            "sanitization. Populated by the ``mode='before'`` validator "
            "before dashboard_title is rewritten, so the tool can surface "
            "a notice to the caller instead of silently dropping content."
        ),
    )

    @model_validator(mode="before")
    @classmethod
    def _detect_dashboard_title_sanitization(cls, data: Any) -> Any:
        """Reject empty-after-sanitization titles and warn on partial strip.

        Runs before the ``dashboard_title`` field validator rewrites the
        value. If the caller supplied a non-empty title and sanitization
        would strip it entirely (XSS-only content), we raise so the caller
        gets a clear error instead of a blank-titled dashboard. When the
        sanitizer only trims part of the title, we record a warning the
        tool can return alongside the successful result.

        ``sanitization_warnings`` is a server-only field — any value the
        caller supplied is discarded here so the tool cannot be tricked
        into echoing attacker-controlled text back through the response.
        """
        if not isinstance(data, dict):
            return data
        data["sanitization_warnings"] = []
        for key in ("dashboard_title", "title", "name"):
            if key in data:
                raw = data[key]
                break
        else:
            raw = None
        with field_validation_error("dashboard_title"):
            if isinstance(raw, (bytes, bytearray)):
                raw = raw.decode()
            if not isinstance(raw, str):
                return data
            if not raw.strip():
                data[key] = None
                return data
            sanitized, was_modified = sanitize_user_input_with_changes(
                raw, "Dashboard title", max_length=500, allow_empty=True
            )
            if isinstance(sanitized, str):
                sanitized = sanitized.strip()
            if was_modified and not sanitized:
                raise ValueError(
                    "dashboard_title contained only disallowed content "
                    "(HTML/script/URL schemes) and was removed entirely by "
                    "sanitization. Provide a dashboard_title with plain text, "
                    "or omit it to auto-generate one from chart names."
                )
        data[key] = sanitized
        if was_modified:
            data["sanitization_warnings"].append(
                "dashboard_title was modified during sanitization to "
                "remove potentially unsafe content; the stored title "
                "differs from the input."
            )
        return data

    @field_validator("dashboard_title")
    @classmethod
    def normalize_blank_dashboard_title(cls, v: str | None) -> str | None:
        """Use the auto-title fallback for blanks; sanitize nonblank titles above."""
        return v if v and v.strip() else None


class UpdateDashboardRequest(OmittedMeansUnchanged):
    """Request schema for updating an existing dashboard's layout/theme/style.

    All fields are optional; only the fields explicitly passed are applied.
    Use to retroactively set a custom layout, brand palette, or CSS on a
    dashboard that was created via ``generate_dashboard`` (or earlier via
    the REST API) without a full re-create.
    """

    model_config = ConfigDict(populate_by_name=True, loc_by_alias=False)

    identifier: int | str = Field(
        ...,
        description=(
            "Dashboard ID (integer), UUID, or slug. Same identifier shape "
            "accepted by ``get_dashboard_info``."
        ),
    )
    dashboard_title: str | None = Field(
        None,
        max_length=500,
        description="Optional new dashboard title.",
        validation_alias=AliasChoices("dashboard_title", "title", "name"),
    )
    description: str | None = Field(
        None,
        description="Optional new dashboard description.",
    )
    slug: str | None = Field(
        None,
        max_length=255,
        description=("Optional new URL slug. Pass empty string to clear a slug."),
    )
    published: bool | None = Field(
        None,
        description="Optional published flag.",
    )
    position_json: dict[str, Any] | None = Field(
        None,
        description=(
            "Optional replacement layout (Superset's position_json dict). "
            "When set, fully replaces the existing layout and must keep every "
            "dashboard chart reachable from ROOT_ID, with consistent children "
            "and parents. Do not use this field for incremental edits: MCP does "
            "not currently expose the complete raw layout tree needed to safely "
            "round-trip a replacement. Prefer purpose-built dashboard tools."
        ),
    )
    json_metadata_overrides: dict[str, Any] | None = Field(
        None,
        description=(
            "Optional overrides applied on top of the existing "
            "json_metadata. Merged shallowly — pass only the keys you "
            "want to change (e.g. label_colors, color_scheme, "
            "cross_filters_enabled)."
        ),
    )
    css: str | None = Field(
        None,
        max_length=50000,
        description=(
            "Optional new dashboard CSS. Pass empty string to clear existing CSS."
        ),
    )
    tags: list[int] | None = Field(
        None,
        description=(
            "Optional FULL-REPLACEMENT list of tag IDs to associate with the "
            "dashboard. Discover IDs with ``list_tags``. An empty list clears "
            "all custom tags. Omit (None) to leave tags unchanged."
        ),
    )
    cross_filters_enabled: bool | None = Field(
        None,
        description=(
            "Optional toggle for dashboard-wide cross filtering. Typed "
            "convenience for the ``cross_filters_enabled`` json_metadata key."
        ),
    )
    refresh_frequency: int | None = Field(
        None,
        ge=0,
        description=(
            "Optional auto-refresh interval in seconds (0 = off). Typed "
            "convenience for the ``refresh_frequency`` json_metadata key."
        ),
    )
    filter_bar_orientation: Literal["VERTICAL", "HORIZONTAL"] | None = Field(
        None,
        description=(
            "Optional native filter bar orientation. Typed convenience for "
            "the ``filter_bar_orientation`` json_metadata key."
        ),
    )
    sanitization_warnings: SkipJsonSchema[list[str]] = Field(
        default_factory=list,
        description=(
            "Internal: warnings emitted when user input was altered by "
            "sanitization. Populated by the ``mode='before'`` validator "
            "before dashboard_title is rewritten."
        ),
    )

    @model_validator(mode="before")
    @classmethod
    def _detect_dashboard_title_sanitization(cls, data: Any) -> Any:
        """Reject empty-after-sanitization titles and warn on partial strip.

        Mirrors the same guard ``GenerateDashboardRequest`` applies so a
        prompt-injected LLM cannot push XSS payloads through the update
        path that the create path already rejects. Server-only
        ``sanitization_warnings`` is reset here so a caller cannot inject
        warning text.
        """
        if not isinstance(data, dict):
            return data
        data["sanitization_warnings"] = []
        # Must match every AliasChoice on ``dashboard_title`` — otherwise
        # an XSS payload supplied via a different key (e.g. ``name``)
        # would bypass this ``mode='before'`` guard and slip through to
        # Pydantic's alias resolution unsanitized.
        for key in ("dashboard_title", "title", "name"):
            if key in data:
                raw = data[key]
                break
        else:
            raw = None
        with field_validation_error("dashboard_title"):
            if isinstance(raw, (bytes, bytearray)):
                raw = raw.decode()
            if not isinstance(raw, str):
                return data
            if not raw.strip():
                raise PydanticCustomError(
                    "empty_text", "dashboard_title cannot be empty"
                )
            sanitized, was_modified = sanitize_user_input_with_changes(
                raw, "Dashboard title", max_length=500, allow_empty=True
            )
            if isinstance(sanitized, str):
                sanitized = sanitized.strip()
            if was_modified and not sanitized:
                raise ValueError(
                    "dashboard_title contained only disallowed content "
                    "(HTML/script/URL schemes) and was removed entirely by "
                    "sanitization. Provide a dashboard_title with plain text."
                )
        data[key] = sanitized
        if was_modified:
            data["sanitization_warnings"].append(
                "dashboard_title was modified during sanitization to "
                "remove potentially unsafe content; the stored title "
                "differs from the input."
            )
        return data

    @field_validator("dashboard_title")
    @classmethod
    def normalize_blank_dashboard_title(cls, v: str | None) -> str | None:
        """Reject blank updates; nonblank titles are sanitized above."""
        if v is None:
            return v
        if not v.strip():
            raise PydanticCustomError("empty_text", "dashboard_title cannot be empty")
        return v

    @field_validator("slug", mode="before")
    @classmethod
    def normalize_slug(cls, v: object) -> object:
        """Normalize the slug to match the REST DashboardPutSchema contract.

        Mirrors ``BaseDashboardSchema.post_load``: strip, replace spaces with
        hyphens, and drop characters outside ``[\\w-]`` so the tool cannot
        persist slugs the REST update path would have cleaned.

        Whitespace-only inputs normalize to ``""`` (clears the slug), matching
        REST schema behavior. Raises ``ValueError`` when a non-whitespace input
        normalizes to empty (e.g. ``"!!!"``), preventing accidental slug clearing.
        """
        if isinstance(v, (bytes, bytearray)):
            v = v.decode()
        if not isinstance(v, str) or not v:
            return v
        stripped = v.strip()
        if not stripped:
            return ""  # whitespace-only → same as empty string (clears slug)
        normalized = re.sub(r"[^\w\-]+", "", stripped.replace(" ", "-"))
        if not normalized:
            raise ValueError(
                "slug contains only characters that are removed during "
                "normalization; use letters, digits, underscores, or hyphens"
            )
        return normalized


class UpdateDashboardResponse(DashboardMutationErrorFields):
    """Response schema for ``update_dashboard``.

    Distinct from ``GenerateDashboardResponse`` because the semantics
    differ: this response reports which fields actually changed on an
    existing dashboard, rather than describing a newly created one.
    """

    dashboard: DashboardInfo | None = Field(
        None, description="The updated dashboard info, if successful"
    )
    dashboard_url: str | None = Field(None, description="URL to view the dashboard")
    permission_denied: bool = Field(
        default=False,
        description=(
            "True when the user lacks edit rights on the target "
            "dashboard. When True, ``error`` carries the human-readable "
            "explanation and the response is otherwise empty."
        ),
    )
    changed_fields: list[str] = Field(
        default_factory=list,
        description=(
            "Names of fields that were actually applied. Empty when the "
            "request was a no-op or failed before any field was applied."
        ),
    )
    warnings: list[str] = Field(
        default_factory=list,
        description=(
            "Non-fatal advisory messages — for example, that the supplied "
            "title was altered by sanitization."
        ),
    )


class ManageDashboardOwnersRequest(BaseModel):
    """Request schema for explicit add/remove dashboard owner management.

    Unlike ``update_dashboard``'s dropped ``owners`` field (a full-replacement
    list with no safety guard, so an empty or partial list could silently
    orphan a dashboard), this tool takes explicit add/remove operations and
    rejects any change that would leave the dashboard with zero owners.

    "Owners" here means USER-type entries in the dashboard's Subject-based
    ``editors`` list (the ownership model apache/superset#38831 introduced,
    replacing the legacy ``owners`` relationship). Any ROLE- or GROUP-type
    editors already on the dashboard are left untouched by this tool.
    """

    identifier: int | str = Field(
        ...,
        description=(
            "Dashboard ID (integer), UUID, or slug. Same identifier shape "
            "accepted by ``get_dashboard_info``."
        ),
    )
    add_owner_ids: list[int] = Field(
        default_factory=list,
        description=(
            "User IDs to add as dashboard owners. Discover IDs with ``find_users``."
        ),
    )
    remove_owner_ids: list[int] = Field(
        default_factory=list,
        description=(
            "User IDs to remove from dashboard owners. Rejected if it would "
            "leave the dashboard with zero owners, or if an ID is not "
            "currently an owner."
        ),
    )

    @field_validator("identifier", mode="before")
    @classmethod
    def reject_bool_identifier(cls, value: object) -> object:
        """bool is a subclass of int, so identifier=true would coerce to
        dashboard ID 1 and mutate the wrong dashboard; reject it outright."""
        if isinstance(value, bool):
            raise ValueError("identifier must be an integer ID, UUID, or slug string")
        return value

    @field_validator("add_owner_ids", "remove_owner_ids", mode="before")
    @classmethod
    def reject_bool_owner_ids(cls, value: object) -> object:
        """bool is a subclass of int, so a `true`/`false` list element would
        coerce to owner ID 1/0 and add/remove the wrong owner; reject it."""
        if isinstance(value, list) and any(isinstance(item, bool) for item in value):
            raise ValueError("owner ID list items must be integers, not booleans")
        return value

    @model_validator(mode="after")
    def _validate_operations(self) -> "ManageDashboardOwnersRequest":
        if not self.add_owner_ids and not self.remove_owner_ids:
            raise ValueError(
                "At least one of add_owner_ids or remove_owner_ids is required."
            )
        overlap: list[int] = sorted(
            set(self.add_owner_ids) & set(self.remove_owner_ids)
        )
        if overlap:
            raise ValueError(
                "User IDs cannot appear in both add_owner_ids and "
                f"remove_owner_ids: {overlap}."
            )
        return self


class ManageDashboardOwnersResponse(DashboardMutationErrorFields):
    """Response schema for ``manage_dashboard_owners``."""

    owners: list[SubjectInfo] = Field(
        default_factory=list,
        description=(
            "Full list of USER-type editor subjects (dashboard owners) "
            "after the operation. Any ROLE/GROUP-type editors on the "
            "dashboard are not included here."
        ),
    )
    dashboard_url: str | None = Field(None, description="URL to view the dashboard")
    added_owner_ids: list[int] = Field(
        default_factory=list,
        description="User IDs actually added as owners by this call.",
    )
    removed_owner_ids: list[int] = Field(
        default_factory=list,
        description="User IDs actually removed from owners by this call.",
    )
    warnings: list[str] = Field(
        default_factory=list,
        description=(
            "Non-fatal advisory messages, e.g. that a non-admin caller was "
            "automatically re-added as owner after trying to remove "
            "themselves."
        ),
    )


class ManageDashboardRolesRequest(BaseModel):
    """Request schema for explicit add/remove dashboard RBAC role management.

    Unlike ``update_dashboard``'s dropped ``roles`` field (a full-replacement
    access-control list), this tool takes explicit add/remove operations.

    "Roles" here means ROLE-type entries in the dashboard's Subject-based
    ``viewers`` list (the access model apache/superset#38831 introduced,
    replacing the legacy ``roles``/``DASHBOARD_RBAC`` relationship). Any
    USER- or GROUP-type viewers already on the dashboard are left untouched
    by this tool.
    """

    identifier: int | str = Field(
        ...,
        description=(
            "Dashboard ID (integer), UUID, or slug. Same identifier shape "
            "accepted by ``get_dashboard_info``."
        ),
    )
    add_role_ids: list[int] = Field(
        default_factory=list,
        description=(
            "Role IDs to grant dashboard access to. Discover IDs with ``list_roles``."
        ),
    )
    remove_role_ids: list[int] = Field(
        default_factory=list,
        description=(
            "Role IDs to revoke dashboard access from. Rejected if an ID is "
            "not currently assigned to the dashboard."
        ),
    )

    @field_validator("identifier", mode="before")
    @classmethod
    def reject_bool_identifier(cls, value: object) -> object:
        """bool is a subclass of int, so identifier=true would coerce to
        dashboard ID 1 and mutate the wrong dashboard; reject it outright."""
        if isinstance(value, bool):
            raise ValueError("identifier must be an integer ID, UUID, or slug string")
        return value

    @field_validator("add_role_ids", "remove_role_ids", mode="before")
    @classmethod
    def reject_bool_role_ids(cls, value: object) -> object:
        """bool is a subclass of int, so a `true`/`false` list element would
        coerce to role ID 1/0 and grant/revoke the wrong role; reject it."""
        if isinstance(value, list) and any(isinstance(item, bool) for item in value):
            raise ValueError("role ID list items must be integers, not booleans")
        return value

    @model_validator(mode="after")
    def _validate_operations(self) -> "ManageDashboardRolesRequest":
        if not self.add_role_ids and not self.remove_role_ids:
            raise ValueError(
                "At least one of add_role_ids or remove_role_ids is required."
            )
        overlap: list[int] = sorted(set(self.add_role_ids) & set(self.remove_role_ids))
        if overlap:
            raise ValueError(
                "Role IDs cannot appear in both add_role_ids and "
                f"remove_role_ids: {overlap}."
            )
        return self


class ManageDashboardRolesResponse(DashboardMutationErrorFields):
    """Response schema for ``manage_dashboard_roles``."""

    roles: list[SubjectInfo] = Field(
        default_factory=list,
        description=(
            "Full list of ROLE-type viewer subjects (dashboard access "
            "roles) after the operation. Any USER/GROUP-type viewers on "
            "the dashboard are not included here."
        ),
    )
    dashboard_url: str | None = Field(None, description="URL to view the dashboard")
    added_role_ids: list[int] = Field(
        default_factory=list,
        description="Role IDs actually added by this call.",
    )
    removed_role_ids: list[int] = Field(
        default_factory=list,
        description="Role IDs actually removed by this call.",
    )
    viewers_enabled: bool = Field(
        default=False,
        description=(
            "Whether the ENABLE_VIEWERS feature flag is enabled on this "
            "instance. Access checks restrict access to any nonempty viewers "
            "list regardless of this flag, so role changes take effect "
            "either way."
        ),
    )
    warnings: list[str] = Field(
        default_factory=list, description="Non-fatal advisory messages."
    )


class ManageDashboardCertificationRequest(BaseModel):
    """Request schema for setting or clearing dashboard certification.

    ``certified_by`` and ``certification_details`` are independent optional
    fields: omit (None) to leave a field unchanged, pass an empty string to
    clear it, or pass a value to set it — mirrors the ``slug``/``css``
    clear-with-empty-string convention on ``update_dashboard``.
    """

    identifier: int | str = Field(
        ...,
        description=(
            "Dashboard ID (integer), UUID, or slug. Same identifier shape "
            "accepted by ``get_dashboard_info``."
        ),
    )
    certified_by: str | None = Field(
        None,
        max_length=500,
        description=(
            "Person or team certifying this dashboard. Pass an empty string "
            "to clear. Omit (None) to leave unchanged."
        ),
    )
    certification_details: str | None = Field(
        None,
        max_length=5000,
        description=(
            "Details of the certification (why/how it was certified). Pass "
            "an empty string to clear. Omit (None) to leave unchanged."
        ),
    )

    @field_validator("identifier", mode="before")
    @classmethod
    def reject_bool_identifier(cls, value: object) -> object:
        """bool is a subclass of int, so identifier=true would coerce to
        dashboard ID 1 and mutate the wrong dashboard; reject it outright."""
        if isinstance(value, bool):
            raise ValueError("identifier must be an integer ID, UUID, or slug string")
        return value

    @field_validator("certified_by", mode="before")
    @classmethod
    def sanitize_certified_by(cls, v: object) -> object:
        """Sanitize certified_by to prevent XSS; it renders as a UI badge."""
        if isinstance(v, (bytes, bytearray)):
            v = v.decode()
        if not isinstance(v, str):
            return v
        if v == "":
            return v
        sanitized: str | None = sanitize_user_input(
            v, "certified_by", max_length=500, allow_empty=True
        )
        if not sanitized:
            # Empty string means "clear the field", so an input that
            # sanitizes down to nothing (HTML-only or whitespace-only) must
            # not silently erase an existing certification.
            raise PydanticCustomError(
                "empty_certification_text",
                "certified_by has no content left after sanitization; pass "
                'an explicit empty string ("") to clear the field.',
            )
        return sanitized

    @field_validator("certification_details", mode="before")
    @classmethod
    def sanitize_certification_details(cls, v: object) -> object:
        """Sanitize certification_details to prevent XSS; it renders in the
        same CertifiedBadge tooltip as certified_by."""
        if isinstance(v, (bytes, bytearray)):
            v = v.decode()
        if not isinstance(v, str):
            return v
        if v == "":
            return v
        sanitized: str | None = sanitize_user_input(
            v, "certification_details", max_length=5000, allow_empty=True
        )
        if not sanitized:
            # Same guard as certified_by: only an explicit "" may clear.
            raise PydanticCustomError(
                "empty_certification_text",
                "certification_details has no content left after "
                'sanitization; pass an explicit empty string ("") to clear '
                "the field.",
            )
        return sanitized


class ManageDashboardCertificationResponse(DashboardMutationErrorFields):
    """Response schema for ``manage_dashboard_certification``."""

    certified_by: str | None = Field(
        None, description="Certifying person/team after the operation."
    )
    certification_details: str | None = Field(
        None, description="Certification details after the operation."
    )
    dashboard_url: str | None = Field(None, description="URL to view the dashboard")
    changed_fields: list[str] = Field(
        default_factory=list,
        description="Names of fields that were actually applied.",
    )
    warnings: list[str] = Field(
        default_factory=list, description="Non-fatal advisory messages."
    )


class GenerateDashboardResponse(BaseModel):
    """Response schema for dashboard generation."""

    dashboard: DashboardInfo | None = Field(
        None, description="The created dashboard info, if successful"
    )
    dashboard_url: str | None = Field(None, description="URL to view the dashboard")
    error: str | None = Field(None, description="Error message, if creation failed")
    warnings: list[str] = Field(
        default_factory=list,
        description=(
            "Non-fatal advisory messages about the created dashboard — "
            "for example, that the supplied title was altered by "
            "sanitization."
        ),
    )


class DuplicateDashboardRequest(BaseModel):
    """Request schema for duplicating an existing dashboard."""

    model_config = ConfigDict(populate_by_name=True, loc_by_alias=False)

    dashboard_id: Annotated[
        int | str,
        Field(
            description=(
                "Source dashboard identifier - can be numeric ID, UUID string, or slug"
            )
        ),
    ]
    dashboard_title: str = Field(
        ...,
        description="Title for the new (duplicated) dashboard",
        validation_alias=AliasChoices("dashboard_title", "title", "name"),
    )
    duplicate_slices: bool = Field(
        default=True,
        description=(
            "When true (default), every chart on the source dashboard is deep-copied "
            "into a new chart object owned by the caller. When false "
            "the new dashboard references the same charts as the "
            "source; editing them also changes the source dashboard. "
            "Use false only when shared charts are explicitly intended."
        ),
    )
    sanitization_warnings: SkipJsonSchema[list[str]] = Field(
        default_factory=list,
        description=(
            "Internal: warnings emitted when user input was altered by "
            "sanitization. Populated by the ``mode='before'`` validator "
            "before dashboard_title is rewritten, so the tool can surface "
            "a notice to the caller instead of silently dropping content."
        ),
    )

    @model_validator(mode="before")
    @classmethod
    def _detect_dashboard_title_sanitization(cls, data: Any) -> Any:
        """Reject empty-after-sanitization titles and warn on partial strip.

        Sanitizes once before field constraints are applied.
        If the caller supplied a title that sanitization would strip
        entirely (XSS-only content), we raise so the caller gets a clear
        error instead of a blank-titled dashboard. When the sanitizer only
        trims part of the title, we record a warning the tool can return
        alongside the successful result.

        ``sanitization_warnings`` is a server-only field — any value the
        caller supplied is discarded here so the tool cannot be tricked
        into echoing attacker-controlled text back through the response.
        """
        if not isinstance(data, dict):
            return data
        data["sanitization_warnings"] = []
        for key in ("dashboard_title", "title", "name"):
            if key in data:
                raw = data[key]
                break
        else:
            raw = None
        with field_validation_error("dashboard_title"):
            if isinstance(raw, (bytes, bytearray)):
                raw = raw.decode()
            if not isinstance(raw, str):
                return data
            if not raw.strip():
                raise PydanticCustomError(
                    "empty_text", "dashboard_title cannot be empty"
                )
            sanitized, was_modified = sanitize_user_input_with_changes(
                raw, "Dashboard title", max_length=500, allow_empty=True
            )
            if isinstance(sanitized, str):
                sanitized = sanitized.strip()
            if was_modified and not sanitized:
                raise ValueError(
                    "dashboard_title contained only disallowed content "
                    "(HTML/script/URL schemes) and was removed entirely by "
                    "sanitization. Provide a dashboard_title with plain text."
                )
        data[key] = sanitized
        if was_modified:
            data["sanitization_warnings"].append(
                "dashboard_title was modified during sanitization to "
                "remove potentially unsafe content; the stored title "
                "differs from the input."
            )
        return data

    @field_validator("dashboard_title")
    @classmethod
    def reject_blank_dashboard_title(cls, v: str) -> str:
        """Reject blank duplicates; nonblank titles are sanitized above."""
        if not v.strip():
            raise PydanticCustomError("empty_text", "dashboard_title cannot be empty")
        return v


class DuplicateDashboardResponse(BaseModel):
    """Response schema for dashboard duplication."""

    dashboard: DashboardInfo | None = Field(
        None, description="The newly created dashboard info, if successful"
    )
    dashboard_url: str | None = Field(None, description="URL to view the new dashboard")
    duplicated_slices: bool = Field(
        default=False,
        description=(
            "True when the source dashboard's charts were deep-copied into "
            "new chart objects; False when the new dashboard references the "
            "original charts."
        ),
    )
    error: str | None = Field(None, description="Error message, if duplication failed")
    warnings: list[str] = Field(
        default_factory=list,
        description=(
            "Non-fatal advisory messages about the duplicated dashboard — "
            "for example, that the supplied title was altered by "
            "sanitization."
        ),
    )


class ChartPosition(BaseModel):
    """Position and identity of a chart within a dashboard layout."""

    component_id: str | None = Field(
        None, description="Layout component ID for move_dashboard_component"
    )
    chart_id: int | None = Field(None, description="Chart (slice) ID")
    slice_name: str | None = Field(
        None,
        description=(
            "Display name as configured in the layout (sliceNameOverride or sliceName)"
        ),
    )
    tab_id: str | None = Field(
        None,
        description=(
            "ID of the tab that contains this chart, or None for charts not nested "
            "under any TAB component."
        ),
    )
    tab_path: list[str] = Field(
        default_factory=list,
        description=(
            "Names of ancestor tabs (outermost first) so the agent can describe "
            "where the chart lives in nested tab layouts."
        ),
    )
    width: int | None = Field(None, description="Grid column width")
    height: int | None = Field(None, description="Grid row height")

    @model_serializer(mode="wrap")
    def serialize_position(
        self, handler: SerializerFunctionWrapHandler
    ) -> dict[str, Any]:
        """Keep chart identity discovery compact by omitting absent optional fields."""
        return {key: value for key, value in handler(self).items() if value is not None}


class DashboardTab(BaseModel):
    """A tab in a dashboard layout."""

    id: str = Field(..., description="Tab component ID from position_json")
    name: str | None = Field(None, description="Tab display name")
    parent_tab_id: str | None = Field(
        None,
        description=("ID of the enclosing tab when tabs are nested, otherwise None."),
    )
    chart_ids: list[int] = Field(
        default_factory=list,
        description="IDs of charts contained directly or indirectly under this tab",
    )
    url_name: str | None = Field(
        None, description="Tab URL path for the active_tabs URL param"
    )
    url: str | None = Field(None, description="Dashboard URL opening on this tab")


class DashboardTabSummary(BaseModel):
    """Compact tab-tree entry without chart IDs or chart positions."""

    id: str = Field(..., description="Tab component ID from position_json")
    name: str | None = Field(None, description="Tab display name")
    parent_tab_id: str | None = Field(None, description="ID of the enclosing tab")
    depth: int = Field(
        ..., description="Tab nesting depth; top-level tabs have depth 0"
    )
    chart_count: int = Field(
        ...,
        description="Distinct chart IDs directly or indirectly under this tab",
    )
    # No per-tab url here: it would grow large tab trees by about half.
    url_name: str | None = Field(
        None, description="Tab URL path for the active_tabs URL param"
    )


class DashboardLayoutScope(BaseModel):
    """Scope applied to a get_dashboard_layout response."""

    tabs_only: bool = Field(
        False,
        description=(
            "True when chart positions were omitted by request; charts is then "
            "empty regardless of what the dashboard contains."
        ),
    )
    tab_id: str | None = Field(
        None, description="Resolved ID of the tab the response is limited to"
    )
    untabbed_only: bool = Field(
        False, description="True when only charts outside every tab are returned"
    )


class DashboardLayoutComponent(BaseModel):
    """A chart or text component with coordinates derived from tree edges."""

    id: str = Field(description="Layout component ID, not the chart database ID")
    type: Literal["CHART", "MARKDOWN", "HEADER", "DIVIDER"] = Field(
        description="Layout component type"
    )
    tab_id: str | None = Field(None, description="Nearest enclosing tab ID")
    tab_name: str | None = Field(None, description="Nearest enclosing tab label")
    row_id: str | None = Field(None, description="Nearest enclosing ROW ID")
    row_index: int | None = Field(
        None,
        description=(
            "Zero-based index of the nearest ROW within its parent's children "
            "(possibly a COLUMN), or of an unwrapped band in its parent. "
            "Not necessarily a tab/grid index; use row_id for nested placement."
        ),
    )
    column_id: str | None = Field(None, description="Nearest enclosing COLUMN ID")
    parent_id: str | None = Field(None, description="Direct parent container ID")
    column_index: int = Field(
        0, description="Zero-based index in the parent's children"
    )
    width: int | None = Field(
        None, description="Stored width in grid columns, if sized"
    )
    height: int | None = Field(
        None, description="Stored height in grid units, if sized"
    )
    text: str | None = Field(
        None, description="First 200 characters of markdown or header text"
    )
    text_truncated: bool = Field(
        False, description="True when text exceeds 200 characters"
    )

    @model_serializer(mode="wrap")
    def serialize_placement(
        self, handler: SerializerFunctionWrapHandler
    ) -> dict[str, Any]:
        """Omit absent coordinates and false flags to bound discovery size."""
        return {
            key: value
            for key, value in handler(self).items()
            if value is not None and not (key == "text_truncated" and value is False)
        }


class DashboardLayout(BaseModel):
    """Parsed layout data for a dashboard, derived from position_json."""

    id: int | None = Field(None, description="Dashboard ID")
    dashboard_title: str | None = Field(None, description="Dashboard title")
    uuid: str | None = Field(None, description="Dashboard UUID")
    tabs: list[DashboardTab] = Field(
        default_factory=list,
        description=(
            "Tabs declared in the dashboard layout, limited to the selected "
            "subtree when scoped by tab. Empty for untabbed dashboards and when "
            "tabs_only or untabbed_only is requested."
        ),
    )
    tab_tree: list[DashboardTabSummary] = Field(
        default_factory=list,
        description=(
            "Compact tab tree without chart IDs or positions; populated only when "
            "tabs_only is requested."
        ),
    )
    charts: list[ChartPosition] = Field(
        default_factory=list,
        description=(
            "Charts placed in the dashboard layout with their tab context, limited "
            "to the requested scope. Always empty when tabs_only is requested; "
            "see scope."
        ),
    )
    components: list[DashboardLayoutComponent] = Field(
        default_factory=list,
        description=(
            "Chart and text placements in scope; populated only with "
            "include_components=true, paginated after scoping, and empty for tabs_only"
        ),
    )
    components_total: int = Field(
        0,
        description="Total component placements in scope when include_components=true",
    )
    components_next_offset: int | None = Field(
        None, description="Next components_offset in this scope; null on the last page"
    )
    untabbed_chart_count: int = Field(
        0,
        description=(
            "Count of distinct charts outside every tab in the full layout; "
            "untabbed_only lists each placement."
        ),
    )
    scope: DashboardLayoutScope | None = Field(
        None,
        description=(
            "Scope for tabs, tab_tree, charts and components; None for full layout."
        ),
    )
    has_layout: bool = Field(
        default=False,
        description="False when position_json is missing or empty",
    )
    permalink_key: str | None = Field(
        None, description="Resolved key when the input was a dashboard permalink"
    )
    filter_state: dict[str, Any] | None = Field(
        None,
        description=(
            "Shared dashboard state, including activeTabs, anchor, dataMask, "
            "chartStates, and urlParams when present."
        ),
    )
    is_permalink_state: bool = Field(
        False,
        description="True when filter_state was resolved from a dashboard permalink",
    )

    # Parsed position_json kept for tab lookups; never serialized.
    _position: dict[str, Any] | None = PrivateAttr(default=None)

    def find_tab_ids(self, selector: str) -> list[str]:
        """Return the IDs of the tabs matching a tab selector."""
        return find_tab_ids(self._position, selector)

    def with_position_of(self, other: DashboardLayout) -> DashboardLayout:
        """Carry the parsed position_json of another layout over to this one."""
        self._position = other._position
        return self


def _parse_json_metadata(json_metadata_str: str | None) -> dict[str, Any] | None:
    """Parse json_metadata string into a dict, returning None on any failure.

    Handles None/empty input, invalid JSON, and non-dict JSON values
    (e.g. ``"[]"``, ``"123"``) by returning None instead of raising.
    """
    if not json_metadata_str:
        return None
    try:
        metadata = json_loads(json_metadata_str)
    except (ValueError, TypeError):
        return None
    if not isinstance(metadata, dict):
        return None
    return metadata


def native_filter_cascade_parent_ids(
    conf: dict[str, Any], existing_ids: set[str] | None = None
) -> list[str]:
    """Return a filter's direct parent filter IDs, ignoring malformed entries.

    Dividers never have dependencies, so they always report none.
    When projecting a dashboard, omit parents absent from ``existing_ids``.
    """
    if _is_divider(conf):
        return []
    parents = conf.get("cascadeParentIds")
    if not isinstance(parents, list):
        return []
    return [
        parent
        for parent in parents
        if isinstance(parent, str) and (existing_ids is None or parent in existing_ids)
    ]


def _extract_native_filters(
    json_metadata_str: str | None,
    *,
    include_data_model_metadata: bool = False,
) -> list[NativeFilterSummary]:
    """Extract native filter summaries from raw json_metadata string.

    Parses the json_metadata JSON blob and pulls out only the filter
    name, type, parent filter IDs, and optionally targets — dropping verbose
    fields like controlValues, defaultDataMask, and scope. Restricted users keep
    filter names, types, and dependencies, but target columns and dataset IDs
    are data-model metadata.

    Dividers (visual separators with no dataset/column) are stored under
    ``title`` rather than ``name`` and have no ``filterType``; both are
    normalized here so dividers show up with a usable name and a
    ``"divider"`` filter_type instead of ``None``/``None``.
    """
    metadata = _parse_json_metadata(json_metadata_str)
    if metadata is None:
        return []

    native_filters = metadata.get("native_filter_configuration", [])
    if not isinstance(native_filters, list):
        return []

    existing_ids = {
        f["id"]
        for f in native_filters
        if isinstance(f, dict) and isinstance(f.get("id"), str)
    }
    summaries: list[NativeFilterSummary] = []
    for f in native_filters:
        if not isinstance(f, dict):
            continue
        is_divider = _is_divider(f)
        raw_targets = f.get("targets", [])
        if not isinstance(raw_targets, list):
            raw_targets = []
        targets = (
            [t for t in raw_targets if isinstance(t, dict)]
            if include_data_model_metadata
            else []
        )
        summaries.append(
            NativeFilterSummary(
                id=f.get("id"),
                name=f.get("title") if is_divider else f.get("name"),
                filter_type="divider" if is_divider else f.get("filterType"),
                targets=targets,
                cascade_parent_ids=native_filter_cascade_parent_ids(f, existing_ids),
            )
        )
    return summaries


def _extract_cross_filters_enabled(json_metadata_str: str | None) -> bool | None:
    """Extract the cross_filters_enabled flag from json_metadata."""
    metadata = _parse_json_metadata(json_metadata_str)
    if metadata is None:
        return None
    cross_filters = metadata.get("cross_filters_enabled")
    if isinstance(cross_filters, bool):
        return cross_filters
    return None


def _parse_position_json(
    position_json_str: str | None,
) -> dict[str, Any] | None:
    """Parse position_json into a dict, returning None on any failure."""
    if not position_json_str:
        return None
    try:
        data = json_loads(position_json_str)
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    return data


def _record_tab(
    node_id: str,
    meta: dict[str, Any],
    tab_ancestry: tuple[str, ...],
    tabs_by_id: dict[str, DashboardTab],
    url_paths: dict[str, str] | None = None,
    dashboard_url: str | None = None,
) -> None:
    """Register a TAB node into tabs_by_id keyed by component id."""
    raw_text = meta.get("text")
    tab_name = raw_text if isinstance(raw_text, str) else None
    url_name = (url_paths or {}).get(node_id)
    tabs_by_id[node_id] = DashboardTab(
        id=node_id,
        name=tab_name,
        parent_tab_id=tab_ancestry[-1] if tab_ancestry else None,
        url_name=url_name,
        url=build_tab_url(dashboard_url, url_name)
        if dashboard_url and url_name
        else None,
    )


def _record_chart(
    node_id: str,
    meta: dict[str, Any],
    tab_ancestry: tuple[str, ...],
    tabs_by_id: dict[str, DashboardTab],
    charts: list[ChartPosition],
) -> None:
    """Record a CHART node's position and update enclosing tabs."""
    raw_chart_id = meta.get("chartId")
    chart_id = raw_chart_id if isinstance(raw_chart_id, int) else None
    display_name = meta.get("sliceNameOverride") or meta.get("sliceName")
    charts.append(
        ChartPosition(
            component_id=node_id,
            chart_id=chart_id,
            slice_name=display_name if isinstance(display_name, str) else None,
            tab_id=tab_ancestry[-1] if tab_ancestry else None,
            tab_path=[tabs_by_id[t].name or t for t in tab_ancestry if t in tabs_by_id],
            width=grid_units(meta.get("width")),
            height=grid_units(meta.get("height")),
        )
    )
    if chart_id is None:
        return
    for ancestor_id in tab_ancestry:
        tab = tabs_by_id.get(ancestor_id)
        if tab is not None and chart_id not in tab.chart_ids:
            tab.chart_ids.append(chart_id)


def find_tab_ids(position: dict[str, Any] | None, selector: str) -> list[str]:
    """Return the IDs of the tabs matching a tab selector.

    Tab IDs take precedence. Otherwise match paths of tab URL names (current
    or previous, e.g. ``regions/emea``) case-insensitively and exact titles
    case-sensitively. A title and a URL name matching different tabs are
    ambiguous, as are duplicate titles.
    """
    if not position or not selector.strip():
        return []
    node = position.get(selector)
    if isinstance(node, dict) and node.get("type") == TAB_TYPE:
        tree = get_tab_tree(position)
        return [selector] if selector in tree.scope_of else []
    title_matches = [
        tab_id
        for tab_id in get_tab_tree(position).order
        if (meta := position[tab_id].get("meta"))
        and isinstance(meta, dict)
        and meta.get("text") == selector
    ]
    path = selector.strip()
    path_matches: list[str] = []
    if all(
        is_valid_tab_url_name(segment.lower())
        for segment in path.split(TAB_PATH_SEPARATOR)
    ):
        resolved = resolve_active_tabs(position, [path])
        if resolved.tab_ids and not resolved.unresolved:
            path_matches = [resolved.tab_ids[-1]]
    if title_matches and path_matches and path_matches[0] not in title_matches:
        # A title naming one tab and a URL name naming another is ambiguous.
        return title_matches + path_matches
    return title_matches or path_matches


def _extract_layout_from_position(
    position_json_str: str | None,
    dashboard_url: str | None = None,
) -> tuple[list[DashboardTab], list[ChartPosition]]:
    """Walk position_json and return (tabs, chart_positions).

    ``dashboard_url`` is the absolute dashboard URL; when given, every tab gets
    a ``url`` that opens the dashboard on that tab.

    Traverses the component tree iteratively starting from ROOT_ID. Tab
    ancestry is tracked so chart placement and nested tab references stay
    accurate. Malformed or missing nodes are skipped silently — partial
    data is more useful than an exception here, since agents call this
    tool defensively after seeing the omitted_fields hint.
    """
    position = _parse_position_json(position_json_str)
    if not position or "ROOT_ID" not in position:
        return [], []

    tabs_by_id: dict[str, DashboardTab] = {}
    charts: list[ChartPosition] = []
    url_paths = get_tab_url_paths(position)

    stack: list[tuple[str, tuple[str, ...]]] = [("ROOT_ID", ())]
    visited: set[str] = set()

    while stack:
        node_id, tab_ancestry = stack.pop()
        if node_id in visited:
            continue
        visited.add(node_id)

        node = position.get(node_id)
        if not isinstance(node, dict):
            continue

        node_type = node.get("type")
        raw_meta = node.get("meta")
        meta: dict[str, Any] = raw_meta if isinstance(raw_meta, dict) else {}
        next_ancestry = tab_ancestry

        if node_type == "TAB":
            _record_tab(
                node_id, meta, tab_ancestry, tabs_by_id, url_paths, dashboard_url
            )
            next_ancestry = tab_ancestry + (node_id,)
        elif node_type == "CHART":
            _record_chart(node_id, meta, tab_ancestry, tabs_by_id, charts)

        children = node.get("children")
        if isinstance(children, list):
            for child_id in reversed(children):
                if isinstance(child_id, str):
                    stack.append((child_id, next_ancestry))

    # Recorded depth first in ``children`` order, the order the dashboard shows
    # its tabs in; position_json's key order is not.
    return list(tabs_by_id.values()), charts


def _build_omitted_fields(
    json_metadata_str: str | None, position_json_str: str | None
) -> dict[str, str]:
    """Build omission metadata describing which fields were stripped and why.

    Uses the shared OmittedFieldsBuilder utility so the pattern is consistent
    across all MCP tool serializers.
    """

    return (
        OmittedFieldsBuilder()
        .add_raw_field(
            "position_json",
            raw_value=position_json_str,
            reason=(
                "Internal layout tree with component positions/hierarchy. "
                "Call get_dashboard_layout(identifier) to retrieve parsed tabs "
                "and chart positions on demand."
            ),
        )
        .add_extracted_field(
            "json_metadata",
            raw_value=json_metadata_str,
            reason=(
                "native_filters and cross_filters_enabled extracted into "
                "dedicated fields above."
            ),
        )
        .build()
    )


def serialize_chart_summary(
    chart: Any,
    *,
    include_data_model_metadata: bool = False,
) -> DashboardChartSummary | None:
    """Serialize a chart to a lightweight summary for dashboard context."""
    if not chart:
        return None

    chart_id = getattr(chart, "id", None)
    chart_url = None
    if chart_id is not None:
        chart_url = f"{get_superset_base_url()}/explore/?slice_id={chart_id}"

    return DashboardChartSummary(
        id=chart_id,
        slice_name=getattr(chart, "slice_name", None),
        viz_type=getattr(chart, "viz_type", None),
        datasource_id=resolve_chart_datasource_id(chart)
        if include_data_model_metadata
        else None,
        datasource_type=getattr(chart, "datasource_type", None)
        if include_data_model_metadata
        else None,
        datasource_name=resolve_chart_datasource_name(chart)
        if include_data_model_metadata
        else None,
        url=chart_url,
        description=getattr(chart, "description", None),
    )


def _native_filter_value_is_valid(filter_type: str, value: Any) -> bool:
    """Validate display-value shapes without interpreting them as predicates."""
    if value is None:
        return True
    if filter_type == "filter_time":
        return isinstance(value, str)
    if filter_type == "filter_range":
        return (
            isinstance(value, list)
            and len(value) == 2
            and all(
                item is None
                or (isinstance(item, (int, float)) and not isinstance(item, bool))
                for item in value
            )
        )
    if filter_type == "filter_timegrain":
        return (
            isinstance(value, list)
            and len(value) <= 1
            and all(isinstance(item, str) for item in value)
        )
    # Select values may be JSON scalars or flat scalar lists, never nested metadata.
    values = value if isinstance(value, list) else [value]
    return all(
        item is None or isinstance(item, (str, int, float, bool)) for item in values
    )


def redact_filter_state_data_model_metadata(
    filter_state: dict[str, Any],
    native_filters: list[NativeFilterSummary] | None = None,
) -> dict[str, Any]:
    """Hide raw metadata, retaining known native filters' display values.

    Match IDs and types against dashboard configuration, not caller-supplied
    mask metadata. Time-column and custom filters can carry column names even
    in their value or label, and therefore are not projected.
    """
    result = {
        key: value
        for key, value in filter_state.items()
        if key
        not in {
            "dataMask",
            "chartStates",
            "native_filter_values",
            "native_filter_values_incomplete",
        }
    }
    if native_filters is None or not (
        {"dataMask", "chartStates"} & filter_state.keys()
    ):
        return result

    summaries: list[dict[str, Any]] = []
    mask = filter_state.get("dataMask", {})
    incomplete = bool(filter_state.get("chartStates")) or not isinstance(mask, dict)
    known_filters = {item.id: item for item in native_filters}
    for filter_id, entry in mask.items() if isinstance(mask, dict) else []:
        native_filter = known_filters.get(filter_id)
        if (
            native_filter is None
            or native_filter.filter_type
            not in {
                "filter_select",
                "filter_range",
                "filter_time",
                "filter_timegrain",
            }
            or not isinstance(entry, dict)
            or not isinstance(entry.get("filterState"), dict)
            or "value" not in entry["filterState"]
        ):
            incomplete = True
            continue
        extra = entry.get("extraFormData", {})
        # Filter IDs survive type changes. A saved time-column mask can contain
        # column names even when the dashboard config describes a supported type.
        if not isinstance(extra, dict) or "granularity_sqla" in extra:
            incomplete = True
            continue
        # A display value does not describe SQL predicates or wildcard
        # matching. Signal that the summary cannot express these semantics.
        predicates = extra.get("filters", [])
        supported_ops = {
            "filter_select": ("IN", "NOT IN"),
            "filter_range": (">=", "<=", "=="),
        }.get(native_filter.filter_type, ())
        if (
            extra.get("adhoc_filters")
            or not isinstance(predicates, list)
            or any(
                not isinstance(predicate, dict)
                or predicate.get("op") not in supported_ops
                for predicate in predicates
            )
        ):
            incomplete = True
        state = entry["filterState"]
        value = state.get("value")
        # Cleared or not-yet-applied masks can retain display values without
        # predicates. Keep that context, but do not claim it is complete.
        if not extra and value is not None and value != []:
            incomplete = True
        if not _native_filter_value_is_valid(native_filter.filter_type, value):
            incomplete = True
            continue
        summary = {
            "id": filter_id,
            "name": native_filter.name,
            "filter_type": native_filter.filter_type,
            "value": value,
        }
        if isinstance(state.get("label"), str):
            summary["label"] = state["label"]
        if isinstance(state.get("excludeFilterValues"), bool):
            summary["excludeFilterValues"] = state["excludeFilterValues"]
        summaries.append(summary)
    result["native_filter_values"] = summaries
    result["native_filter_values_incomplete"] = incomplete
    return result


def _safe_user_label(value: Any) -> str | None:
    """Coerce a `*_by_name` model attribute to a display string or None.

    The Dashboard model exposes ``created_by_name`` / ``changed_by_name``
    as plain strings, but some serializer call sites pass through
    objects (User instances, Mocks in tests) — defensive coercion keeps
    the response a valid string and avoids leaking ``repr(user)``.
    """
    if isinstance(value, str) and value:
        return value
    return None


def _dashboard_absolute_url(dashboard: Any) -> str | None:
    """Build the absolute dashboard URL the same way dashboard_serializer does."""
    relative_url = getattr(dashboard, "url", None)  # e.g. "/dashboard/{slug_or_id}/"
    if not isinstance(relative_url, str) or not relative_url:
        return None
    return f"{get_superset_base_url()}{relative_url}"


def dashboard_serializer(dashboard: "Dashboard") -> DashboardInfo:
    include_data_model_metadata = user_can_view_data_model_metadata()
    base_url = get_superset_base_url()
    relative_url = dashboard.url  # e.g. "/dashboard/{slug_or_id}/"
    absolute_url = f"{base_url}{relative_url}" if relative_url else None
    json_metadata_str = getattr(dashboard, "json_metadata", None)
    position_json_str = getattr(dashboard, "position_json", None)

    info = DashboardInfo(
        id=dashboard.id,
        dashboard_title=dashboard.dashboard_title or "Untitled",
        slug=dashboard.slug or "",
        description=dashboard.description,
        css=dashboard.css,
        certified_by=dashboard.certified_by,
        certification_details=dashboard.certification_details,
        published=dashboard.published,
        is_managed_externally=dashboard.is_managed_externally,
        external_url=dashboard.external_url,
        created_on=dashboard.created_on,
        changed_on=dashboard.changed_on,
        uuid=str(dashboard.uuid) if dashboard.uuid else None,
        embedded_uuid=str(dashboard.embedded[0].uuid) if dashboard.embedded else None,
        url=absolute_url,
        created_on_humanized=dashboard.created_on_humanized,
        changed_on_humanized=dashboard.changed_on_humanized,
        chart_count=len(dashboard.slices) if dashboard.slices else 0,
        native_filters=_extract_native_filters(
            json_metadata_str,
            include_data_model_metadata=include_data_model_metadata,
        ),
        cross_filters_enabled=_extract_cross_filters_enabled(json_metadata_str),
        omitted_fields=_build_omitted_fields(
            json_metadata_str,
            position_json_str,
        ),
        editors=[
            info
            for editor in dashboard.editors
            if (info := serialize_subject_object(editor)) is not None
        ]
        if dashboard.editors
        else [],
        tags=[
            TagInfo.model_validate(tag, from_attributes=True) for tag in dashboard.tags
        ]
        if dashboard.tags
        else [],
        charts=[
            summary
            for chart in dashboard.slices
            if (
                summary := serialize_chart_summary(
                    chart,
                    include_data_model_metadata=include_data_model_metadata,
                )
            )
            is not None
        ]
        if dashboard.slices
        else [],
    )
    position_json = position_json_str if isinstance(position_json_str, str) else None
    info._position_json = position_json
    return info


def serialize_dashboard_object(dashboard: Any) -> DashboardInfo:
    """Simple dashboard serializer that safely handles object attributes."""

    # Construct URL from id/slug (the model's @property isn't available on
    # column-only query tuples returned by DAO.list with select_columns)
    dashboard_id = getattr(dashboard, "id", None)
    slug = getattr(dashboard, "slug", None)
    dashboard_url = None
    if dashboard_id is not None:
        dashboard_url = f"{get_superset_base_url()}/dashboard/{slug or dashboard_id}/"

    json_metadata_str = getattr(dashboard, "json_metadata", None)
    position_json_str = getattr(dashboard, "position_json", None)
    include_data_model_metadata = user_can_view_data_model_metadata()

    return DashboardInfo(
        id=dashboard_id,
        dashboard_title=getattr(dashboard, "dashboard_title", None),
        slug=slug or "",
        url=dashboard_url,
        published=getattr(dashboard, "published", None),
        changed_on=getattr(dashboard, "changed_on", None),
        changed_on_humanized=humanize_timestamp(getattr(dashboard, "changed_on", None)),
        created_on=getattr(dashboard, "created_on", None),
        created_on_humanized=humanize_timestamp(getattr(dashboard, "created_on", None)),
        description=getattr(dashboard, "description", None),
        css=getattr(dashboard, "css", None),
        certified_by=getattr(dashboard, "certified_by", None),
        certification_details=getattr(dashboard, "certification_details", None),
        deleted_at=getattr(dashboard, "deleted_at", None),
        native_filters=_extract_native_filters(
            json_metadata_str,
            include_data_model_metadata=include_data_model_metadata,
        ),
        cross_filters_enabled=_extract_cross_filters_enabled(json_metadata_str),
        omitted_fields=_build_omitted_fields(json_metadata_str, position_json_str),
        is_managed_externally=getattr(dashboard, "is_managed_externally", None),
        external_url=getattr(dashboard, "external_url", None),
        uuid=str(getattr(dashboard, "uuid", ""))
        if getattr(dashboard, "uuid", None)
        else None,
        chart_count=len(getattr(dashboard, "slices", [])),
        editors=[
            info
            for editor in getattr(dashboard, "editors", [])
            if (info := serialize_subject_object(editor)) is not None
        ]
        if getattr(dashboard, "editors", None)
        else [],
        tags=[
            TagInfo.model_validate(tag, from_attributes=True)
            for tag in getattr(dashboard, "tags", [])
        ]
        if getattr(dashboard, "tags", None)
        else [],
        charts=[
            summary
            for chart in getattr(dashboard, "slices", [])
            if (
                summary := serialize_chart_summary(
                    chart,
                    include_data_model_metadata=include_data_model_metadata,
                )
            )
            is not None
        ]
        if getattr(dashboard, "slices", None)
        else [],
    )


def dashboard_layout_serializer(
    dashboard: "Dashboard", *, include_components: bool = False
) -> DashboardLayout:
    """Serialize a Dashboard model to a parsed DashboardLayout."""
    position_json_str = getattr(dashboard, "position_json", None)
    from superset.mcp_service.dashboard.layout_placement import (
        describe_layout_components,
    )

    tabs, charts = _extract_layout_from_position(
        position_json_str, _dashboard_absolute_url(dashboard)
    )
    components = []
    if include_components:
        position = _parse_position_json(position_json_str)
        if position is not None:
            components = describe_layout_components(position)
    untabbed_chart_ids = {
        chart.chart_id
        for chart in charts
        if chart.tab_id is None and chart.chart_id is not None
    }
    layout = DashboardLayout(
        id=dashboard.id,
        dashboard_title=dashboard.dashboard_title or "Untitled",
        uuid=str(dashboard.uuid) if dashboard.uuid else None,
        tabs=tabs,
        charts=charts,
        components=[DashboardLayoutComponent(**component) for component in components],
        untabbed_chart_count=len(untabbed_chart_ids),
        has_layout=bool(position_json_str),
    )
    layout._position = _parse_position_json(position_json_str)
    return layout


class DeleteDashboardRequest(BaseModel):
    """Request schema for delete_dashboard."""

    identifier: int | str = Field(
        ...,
        description="Dashboard identifier - numeric ID, UUID string, or slug.",
    )

    @field_validator("identifier", mode="before")
    @classmethod
    def reject_bool_identifier(cls, value: object) -> object:
        """bool is a subclass of int, so identifier=true would coerce to
        dashboard ID 1 and delete the wrong object; reject it outright."""
        if isinstance(value, bool):
            raise ValueError("identifier must be an integer ID, UUID, or slug string")
        return value


class DeleteDashboardResponse(DashboardMutationErrorFields):
    """Result of a delete_dashboard operation."""

    success: bool = Field(description="Whether the dashboard was deleted")
    deleted_id: int | None = Field(None, description="ID of the deleted dashboard")
    deleted_name: str | None = Field(None, description="Title of the deleted dashboard")
    soft_deleted: bool = Field(
        False,
        description=(
            "True when the dashboard was soft-deleted (moved to trash, because "
            "the SOFT_DELETE feature flag is enabled) and can be restored by an "
            "owner or Admin. False means the delete was permanent."
        ),
    )
    message: str | None = Field(None, description="Human-readable outcome message")
    error_type: str | None = Field(None, description="Type of error if failed")
    permission_denied: bool = Field(
        False,
        description=(
            "True when the caller lacks permission to delete the dashboard (do "
            "not retry; ask the user)."
        ),
    )


# ---------------------------------------------------------------------------
# manage_native_filters schemas
# ---------------------------------------------------------------------------

# The JSON scalars a filter_select selection can hold. Mirrors the value array
# the frontend stores in a native filter's ``filterState.value``.
FilterSelectValue = bool | int | float | str | None


def _reject_bool_dataset_id(value: object) -> object:
    """bool is a subclass of int, so dataset_id=true would coerce to dataset ID 1
    and target the wrong dataset; reject it outright."""
    if isinstance(value, bool):
        raise ValueError("dataset_id must be an integer dataset ID")
    return value


# Add/update fields valid only for specific filter types. Fields not listed in
# any of these sets (name, description, scope_chart_ids) apply to every type.
_TYPE_SPECIFIC_FILTER_FIELDS: dict[str, frozenset[str]] = {
    "filter_select": frozenset(
        {
            "dataset_id",
            "column",
            "multi_select",
            "default_to_first_item",
            "auto_select_single_value",
            "default_value",
            "enable_empty_filter",
            "sort_ascending",
            "sort_metric",
            "search_all_options",
            "cascade_parent_ids",
        }
    ),
    "filter_range": frozenset(
        {"dataset_id", "column", "enable_empty_filter", "cascade_parent_ids"}
    ),
    "filter_time": frozenset({"default_time_range", "cascade_parent_ids"}),
    "filter_timegrain": frozenset({"dataset_id", "enable_empty_filter"}),
    "filter_timecolumn": frozenset({"dataset_id", "enable_empty_filter"}),
}


def native_filter_supports_cascade(filter_type: str | None) -> bool:
    """Allow stored native plugins, excluding core types without dependencies.

    Plugin registration and capability metadata live in the frontend registry,
    not the backend. Preserve its NativeFilter default for stored plugin types.
    """
    return bool(filter_type) and filter_type not in {
        "filter_timegrain",
        "filter_timecolumn",
        "divider",
    }


_ALL_TYPE_SPECIFIC_FILTER_FIELDS: frozenset[str] = frozenset().union(
    *_TYPE_SPECIFIC_FILTER_FIELDS.values()
)


def validate_native_filter_type_fields(
    data: dict[str, Any], filter_type: str | None, *, is_divider: bool = False
) -> None:
    """Reject non-null inapplicable fields consistently on add and update."""
    if is_divider and data.get("scope_chart_ids") is not None:
        raise ValueError(
            "Divider does not support scope_chart_ids; dividers are always in scope."
        )
    allowed = _TYPE_SPECIFIC_FILTER_FIELDS.get(filter_type or "", frozenset())
    if not is_divider and native_filter_supports_cascade(filter_type):
        allowed = allowed | {"cascade_parent_ids"}
    invalid_fields = sorted(
        field
        for field in _ALL_TYPE_SPECIFIC_FILTER_FIELDS
        if data.get(field) is not None and field not in allowed
    )
    if invalid_fields:
        valid_types = sorted(
            type_name
            for type_name, fields in _TYPE_SPECIFIC_FILTER_FIELDS.items()
            if fields & set(invalid_fields)
        )
        type_label = "divider" if is_divider else filter_type
        raise ValueError(
            f"Filter has type '{type_label}'; fields "
            f"{invalid_fields} only apply to {', '.join(valid_types)} filters."
        )


class _NativeFilterTypeFieldsSpec(BaseModel):
    """Validate type-specific fields before Pydantic discards unknown fields."""

    @model_validator(mode="before")
    @classmethod
    def _reject_inapplicable_fields(cls, data: Any) -> Any:
        """Apply the same compatibility rule used for existing filters."""
        if isinstance(data, dict):
            filter_type = data.get("filter_type")
            validate_native_filter_type_fields(
                data, filter_type, is_divider=filter_type == "divider"
            )
        return data


class BaseNewFilterSpec(_NativeFilterTypeFieldsSpec):
    """Common fields shared by all new native filter specs."""

    name: str = Field(..., min_length=1, description="Filter display name")
    description: str = Field("", description="Optional filter description")
    scope_chart_ids: list[int] | None = Field(
        None,
        description=(
            "IDs of charts on the dashboard this filter applies to. Omit to "
            "apply it to all charts on the dashboard."
        ),
    )
    cascade_parent_ids: list[str] | None = Field(
        None,
        description="Direct parent filter IDs that narrow this filter's choices.",
    )

    @field_validator("dataset_id", mode="before", check_fields=False)
    @classmethod
    def reject_bool_dataset_id(cls, value: object) -> object:
        return _reject_bool_dataset_id(value)


class FilterSelectSpec(BaseNewFilterSpec):
    """Spec for a new dropdown (filter_select) native filter."""

    filter_type: Literal["filter_select"] = Field(
        ..., description="Discriminator - must be 'filter_select'"
    )
    dataset_id: int = Field(..., description="ID of the dataset to filter on")
    column: str = Field(..., min_length=1, description="Dataset column name")
    multi_select: bool = Field(True, description="Allow multiple values")
    default_to_first_item: bool = Field(False, description="Default to first option")
    auto_select_single_value: bool = Field(False, description="Select sole option")
    enable_empty_filter: bool = Field(
        False, description="Require a value before the filter is applied"
    )
    sort_ascending: bool | None = Field(
        None,
        description=(
            "Sort filter values ascending (True) or descending (False). "
            "When omitted, values are not explicitly sorted."
        ),
    )
    sort_metric: str | None = Field(
        None,
        min_length=1,
        description="Saved metric to sort values by, instead of by value",
    )
    search_all_options: bool = Field(
        False, description="Query the database on search rather than client-side"
    )
    default_value: list[FilterSelectValue] | None = Field(
        None,
        description=(
            "Default selected value(s), shown when a viewer opens the "
            "dashboard unchanged. Omit for no default. Mutually exclusive "
            "with default_to_first_item."
        ),
    )

    @model_validator(mode="after")
    def _validate_default_value_compat(self) -> "FilterSelectSpec":
        if self.default_to_first_item and self.default_value is not None:
            raise ValueError(
                "default_to_first_item and default_value are mutually "
                "exclusive; set at most one."
            )
        return self


class FilterTimeSpec(BaseNewFilterSpec):
    """Spec for a new time range (filter_time) native filter."""

    filter_type: Literal["filter_time"] = Field(
        ..., description="Discriminator - must be 'filter_time'"
    )
    default_time_range: str | None = Field(
        None,
        description=(
            "Default time range value, e.g. 'Last week', 'Last month', "
            f"{EXPLICIT_RANGE_EXAMPLE}. When omitted the filter has no default."
        ),
    )

    @field_validator("default_time_range")
    @classmethod
    def _validate_default_time_range(cls, v: str | None) -> str | None:
        return validate_time_range(v)


class FilterRangeSpec(BaseNewFilterSpec):
    """Spec for a new numerical range (filter_range) native filter."""

    filter_type: Literal["filter_range"] = Field(
        ..., description="Discriminator - must be 'filter_range'"
    )
    dataset_id: int = Field(..., description="ID of the dataset to filter on")
    column: str = Field(
        ...,
        min_length=1,
        description="Name of the numeric dataset column to filter on",
    )
    enable_empty_filter: bool = Field(
        False, description="Require a value before the filter is applied"
    )


class FilterTimeGrainSpec(BaseNewFilterSpec):
    """Spec for a new time grain (filter_timegrain) native filter."""

    filter_type: Literal["filter_timegrain"] = Field(
        ..., description="Discriminator - must be 'filter_timegrain'"
    )
    dataset_id: int = Field(
        ...,
        description=(
            "ID of the dataset whose supported time grains this filter "
            "offers and validates selections against"
        ),
    )
    enable_empty_filter: bool = Field(
        False, description="Require a value before the filter is applied"
    )


class FilterTimeColumnSpec(BaseNewFilterSpec):
    """Spec for a new time column (filter_timecolumn) native filter."""

    filter_type: Literal["filter_timecolumn"] = Field(
        ..., description="Discriminator - must be 'filter_timecolumn'"
    )
    dataset_id: int = Field(
        ..., description="ID of the dataset whose temporal columns it offers"
    )
    enable_empty_filter: bool = Field(
        False, description="Require a value before the filter is applied"
    )


class DividerSpec(_NativeFilterTypeFieldsSpec):
    """Spec for a new filter-bar divider.

    A divider is a visual separator with a title and description used to
    group related filters in the filter bar. Unlike the other filter
    types it has no dataset, column, or chart scope.
    """

    filter_type: Literal["divider"] = Field(
        ..., description="Discriminator - must be 'divider'"
    )
    name: str = Field(..., min_length=1, description="Divider title")
    description: str = Field("", description="Optional divider description")


NewNativeFilterSpec = Annotated[
    FilterSelectSpec
    | FilterTimeSpec
    | FilterRangeSpec
    | FilterTimeGrainSpec
    | FilterTimeColumnSpec
    | DividerSpec,
    Field(discriminator="filter_type"),
]


class NativeFilterUpdateSpec(BaseModel):
    """Partial update for an existing native filter or divider.

    Only ``id`` is required; any other provided field is merged into the
    existing filter configuration. Fields that only apply to one filter
    type (e.g. ``multi_select`` for filter_select, ``default_time_range``
    for filter_time) are rejected when used on the wrong filter type; for
    a divider, every type-specific field (dataset_id, column,
    multi_select, etc.) is rejected since it has none of them.
    """

    id: str = Field(
        ..., min_length=1, description="ID of the filter or divider to update"
    )
    name: str | None = Field(
        None,
        min_length=1,
        description="New display name (title, for a divider)",
    )
    description: str | None = Field(None, description="New description")
    dataset_id: int | None = Field(
        None,
        description=("New target dataset ID (not filter_time)"),
    )
    column: str | None = Field(
        None,
        min_length=1,
        description="New target column name (filter_select, filter_range only)",
    )
    multi_select: bool | None = Field(
        None, description="Allow multiple values (filter_select only)"
    )
    default_to_first_item: bool | None = Field(
        None, description="Default to first item (filter_select only)"
    )
    auto_select_single_value: bool | None = Field(
        None, description="Select sole option (filter_select only)"
    )
    enable_empty_filter: bool | None = Field(
        None,
        description=("Require a value (not filter_time)"),
    )
    sort_ascending: bool | None = Field(
        None, description="Sort values ascending/descending (filter_select only)"
    )
    sort_metric: str | None = Field(
        None,
        description="Saved metric to sort by (filter_select only); '' clears it",
    )
    search_all_options: bool | None = Field(
        None, description="Search all options in the database (filter_select only)"
    )
    default_value: list[FilterSelectValue] | None = Field(
        None,
        description=(
            "New default value(s) (filter_select only). Empty list clears "
            "it. Mutually exclusive with default_to_first_item=True; if "
            "already enabled, also pass default_to_first_item=False here."
        ),
    )
    default_time_range: str | None = Field(
        None, description="Default time range (filter_time only)"
    )
    scope_chart_ids: list[int] | None = Field(
        None,
        description=(
            "Chart IDs this filter should apply to. Replaces the current "
            "scope. All IDs must belong to charts on the dashboard."
        ),
    )
    cascade_parent_ids: list[str] | None = Field(
        None,
        description=(
            "Direct parent filter IDs narrowing this filter's choices; "
            "replaces current parents, [] clears."
        ),
    )

    @field_validator("default_time_range")
    @classmethod
    def _validate_default_time_range(cls, v: str | None) -> str | None:
        return validate_time_range(v)

    @model_validator(mode="after")
    def _validate_default_value_compat(self) -> "NativeFilterUpdateSpec":
        if self.default_to_first_item and self.default_value is not None:
            raise ValueError(
                "default_to_first_item and default_value are mutually "
                "exclusive; set at most one in the same update."
            )
        return self

    @field_validator("dataset_id", mode="before")
    @classmethod
    def reject_bool_dataset_id(cls, value: object) -> object:
        return _reject_bool_dataset_id(value)


class ManageNativeFiltersRequest(BaseModel):
    """Request schema for the manage_native_filters tool."""

    dashboard_id: int = Field(..., description="ID of the dashboard to modify")
    add: list[NewNativeFilterSpec] = Field(
        default_factory=list,
        description=(
            "New filters to create. Supported types: filter_select "
            "(dropdown), filter_time (time range), filter_range (numerical "
            "range), filter_timegrain (time grain), filter_timecolumn "
            "(time column; these two take no column), and divider (a "
            "title/description-only separator; no dataset or column). "
            "Non-null inapplicable fields are rejected on add and update."
        ),
    )
    update: list[NativeFilterUpdateSpec] = Field(
        default_factory=list,
        description="Partial updates to existing filters, addressed by filter ID",
    )
    remove: list[str] = Field(
        default_factory=list,
        description="IDs of filters to delete from the dashboard",
    )
    reorder: list[str] | None = Field(
        None,
        description=(
            "Complete ordered list of filter IDs defining the new filter "
            "order. Must include every filter that remains on the dashboard "
            "(after removals); newly added filters are appended "
            "automatically and may be omitted."
        ),
    )

    @model_validator(mode="after")
    def _require_at_least_one_operation(self) -> "ManageNativeFiltersRequest":
        """Reject requests that specify no add/update/remove/reorder operation.

        ``reorder`` is checked with ``is None`` (not falsiness) so an explicit
        empty list still counts as a reorder operation, matching how the tool's
        payload builder treats ``reorder is not None``.
        """
        if (
            not self.add
            and not self.update
            and not self.remove
            and self.reorder is None
        ):
            raise ValueError(
                "At least one operation (add, update, remove, reorder) is required"
            )
        return self


class ManageNativeFiltersResponse(DashboardMutationErrorFields):
    """Response schema for the manage_native_filters tool."""

    dashboard_id: int | None = Field(None, description="ID of the dashboard")
    dashboard_url: str | None = Field(
        None, description="URL to view the updated dashboard"
    )
    added_filter_ids: list[str] = Field(
        default_factory=list,
        description=(
            "Server-generated IDs of the newly created filters, in request order"
        ),
    )
    updated_filter_ids: list[str] = Field(
        default_factory=list, description="IDs of the filters that were updated"
    )
    removed_filter_ids: list[str] = Field(
        default_factory=list, description="IDs of the filters that were removed"
    )
    filters: list[NativeFilterSummary] = Field(
        default_factory=list,
        description="Final native filter configuration after the operation, in order",
    )
    permission_denied: bool = Field(
        default=False,
        description=(
            "True when the operation failed because the current user does "
            "not have edit rights on the target dashboard."
        ),
    )


# ---------------------------------------------------------------------------
# manage_dashboard_markdown schemas
# ---------------------------------------------------------------------------


class DashboardComponentPlacement(BaseModel):
    """Shared placement selector for charts and markdown/header/divider tiles."""

    model_config = ConfigDict(extra="forbid")

    target_tab: str | None = Field(
        None,
        min_length=1,
        description=(
            "Tab ID/label, or GRID_ID for untabbed. If omitted, use the row/beside "
            "destination, else the existing component's section; new components "
            "default to the first tab or grid."
        ),
    )
    row: str | Annotated[int, Field(strict=True, ge=0)] | None = Field(
        None,
        description=(
            "ROW/COLUMN ID to join, or zero-based tab/grid child index. "
            "An integer inserts a new ROW for charts/markdown or a band for "
            "headers/dividers; omit to append."
        ),
    )
    column: int | None = Field(
        None,
        strict=True,
        ge=0,
        description=(
            "Child insertion index (default append). For headers/dividers without "
            "row, the tab/grid band index; cannot accompany an integer row for bands."
        ),
    )
    beside: str | None = Field(
        None,
        min_length=1,
        description="Chart or tile ID to insert after, or before with before=true",
    )
    before: bool = Field(False, description="Insert before rather than after beside")

    @model_validator(mode="after")
    def validate_selectors(self) -> "DashboardComponentPlacement":
        """Reject conflicting destination selectors."""
        if self.beside is not None and (
            self.row is not None or self.column is not None
        ):
            raise ValueError("beside cannot be combined with row or column")
        if self.before and self.beside is None:
            raise ValueError("before requires beside")
        return self


class BaseNewDashboardComponentSpec(BaseModel):
    """Common placement fields shared by all new markdown/header/divider specs."""

    model_config = ConfigDict(extra="forbid")

    target_tab: str | None = Field(
        None,
        description=(
            "Tab to add the component to, by display name or component ID "
            "(see get_dashboard_layout). Omit for the first tab, or the grid "
            "if there are no tabs."
        ),
    )

    placement: DashboardComponentPlacement | None = Field(
        None,
        description="Row/index or beside placement; default insertion if omitted",
    )

    @model_validator(mode="after")
    def validate_placement_tab(self) -> "BaseNewDashboardComponentSpec":
        """Require one unambiguous tab selector for an addition."""
        if (
            self.placement is not None
            and self.target_tab is not None
            and self.placement.target_tab is not None
            and self.target_tab != self.placement.target_tab
        ):
            raise ValueError("target_tab conflicts with placement.target_tab")
        return self


class MarkdownComponentSpec(BaseNewDashboardComponentSpec):
    """Spec for a new markdown/text tile; defaults to its own new row."""

    component_type: Literal["markdown"] = Field(
        ..., description="Discriminator - must be 'markdown'"
    )
    code: str = Field(
        ..., min_length=1, description="Markdown (and safe inline HTML) source"
    )
    width: int = Field(
        GRID_DEFAULT_CHART_WIDTH,
        ge=1,
        le=GRID_COLUMN_COUNT,
        description=(
            f"Tile width in grid columns (1-{GRID_COLUMN_COUNT}, "
            f"default {GRID_DEFAULT_CHART_WIDTH})"
        ),
    )
    height: int = Field(
        50,
        ge=GRID_MIN_ROW_UNITS,
        le=GRID_MAX_ROW_UNITS,
        description=(
            f"Tile height in grid units ({GRID_MIN_ROW_UNITS}-"
            f"{GRID_MAX_ROW_UNITS}; one unit is "
            "8 pixels; default 50)"
        ),
    )


_HEADER_TEXT_MAX_LENGTH = 500


def _sanitize_header_text(value: str) -> str:
    """Normalize header text, which the frontend renders as plain React text.

    React escapes the value on render, so HTML stripping or entity escaping
    here would only corrupt legitimate text such as ``Revenue < 1M`` (the
    dashboard builder stores whatever the user types). Only length and
    invisible/control characters are enforced.
    """
    text = _remove_dangerous_unicode(value).strip()
    if not text:
        raise ValueError("text cannot be empty.")
    if len(text) > _HEADER_TEXT_MAX_LENGTH:
        raise ValueError(
            f"text too long ({len(text)} characters). Maximum allowed length "
            f"is {_HEADER_TEXT_MAX_LENGTH} characters."
        )
    return text


class HeaderComponentSpec(BaseNewDashboardComponentSpec):
    """Spec for a new full-width section header band."""

    component_type: Literal["header"] = Field(
        ..., description="Discriminator - must be 'header'"
    )
    text: str = Field(..., min_length=1, description="Header display text")
    header_size: Literal["SMALL_HEADER", "MEDIUM_HEADER", "LARGE_HEADER"] = Field(
        "MEDIUM_HEADER", description="Header text size"
    )
    background: Literal["BACKGROUND_TRANSPARENT", "BACKGROUND_WHITE"] = Field(
        "BACKGROUND_TRANSPARENT", description="Header band background"
    )

    @field_validator("text")
    @classmethod
    def sanitize_text(cls, v: str) -> str:
        """Normalize header text; it renders as plain React text."""
        return _sanitize_header_text(v)


class DividerComponentSpec(BaseNewDashboardComponentSpec):
    """Spec for a new full-width horizontal divider; it has no content."""

    component_type: Literal["divider"] = Field(
        ..., description="Discriminator - must be 'divider'"
    )


NewDashboardComponentSpec = Annotated[
    MarkdownComponentSpec | HeaderComponentSpec | DividerComponentSpec,
    Field(discriminator="component_type"),
]


class DashboardComponentUpdateSpec(BaseModel):
    """Partial update for an existing markdown/header/divider component.

    ``id`` and at least one non-null update field are required. Provided
    fields are merged into the existing component. Fields that only apply to
    one component type (e.g. ``code`` for markdown, ``text``/``header_size``
    for header) are rejected when used against the wrong component type.
    A component's type cannot be changed; remove and re-add instead.
    """

    model_config = ConfigDict(extra="forbid")

    id: str = Field(..., min_length=1, description="ID of the component to update")
    code: str | None = Field(
        None, min_length=1, description="New markdown source (markdown only)"
    )
    width: int | None = Field(
        None,
        ge=1,
        le=GRID_COLUMN_COUNT,
        description="New tile width in grid columns (markdown only)",
    )
    height: int | None = Field(
        None,
        ge=GRID_MIN_ROW_UNITS,
        le=GRID_MAX_ROW_UNITS,
        description=(
            f"New tile height in 8-pixel grid units ({GRID_MIN_ROW_UNITS}-"
            f"{GRID_MAX_ROW_UNITS}; "
            "markdown only)"
        ),
    )
    text: str | None = Field(None, description="New header text (header only)")
    header_size: Literal["SMALL_HEADER", "MEDIUM_HEADER", "LARGE_HEADER"] | None = (
        Field(None, description="New header text size (header only)")
    )
    background: Literal["BACKGROUND_TRANSPARENT", "BACKGROUND_WHITE"] | None = Field(
        None, description="New header band background (header only)"
    )

    @field_validator("text")
    @classmethod
    def sanitize_text(cls, v: str | None) -> str | None:
        """Normalize header text; it renders as plain React text."""
        return None if v is None else _sanitize_header_text(v)

    @model_validator(mode="after")
    def _require_update_field(self) -> "DashboardComponentUpdateSpec":
        """Reject updates that cannot change any component metadata."""
        if not any(
            getattr(self, field) is not None
            for field in (
                "code",
                "width",
                "height",
                "text",
                "header_size",
                "background",
            )
        ):
            raise ValueError(
                "At least one non-null update field besides id is required"
            )
        return self


class DashboardComponentSummary(BaseModel):
    """Summary of a markdown/header/divider component for LLM consumption."""

    id: str = Field(description="Layout component ID")
    component_type: Literal["markdown", "header", "divider"] = Field(
        description="Component type"
    )
    meta: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "Component metadata (e.g. code/width/height for markdown; "
            "text/headerSize/background for header; empty for divider)"
        ),
    )


class ManageDashboardMarkdownRequest(BaseModel):
    """Request schema for the manage_dashboard_markdown tool."""

    model_config = ConfigDict(extra="forbid")

    dashboard_id: int = Field(
        ..., strict=True, gt=0, description="ID of the dashboard to modify"
    )
    add: list[NewDashboardComponentSpec] = Field(
        default_factory=list,
        description="New markdown/header/divider components to create.",
    )
    update: list[DashboardComponentUpdateSpec] = Field(
        default_factory=list,
        description="Partial updates to existing components, addressed by component ID",
    )
    remove: list[str] = Field(
        default_factory=list,
        description="IDs of markdown/header/divider components to delete",
    )

    @model_validator(mode="after")
    def _require_at_least_one_operation(self) -> "ManageDashboardMarkdownRequest":
        """Reject requests with no component operations."""
        if not self.add and not self.update and not self.remove:
            raise ValueError("At least one operation (add, update, remove) is required")
        return self


class ManageDashboardMarkdownResponse(DashboardMutationErrorFields):
    """Response schema for the manage_dashboard_markdown tool."""

    dashboard_id: int | None = Field(None, description="ID of the dashboard")
    dashboard_url: str | None = Field(
        None, description="URL to view the updated dashboard"
    )
    added_component_ids: list[str] = Field(
        default_factory=list,
        description=(
            "Server-generated IDs of the newly created components, in request order"
        ),
    )
    updated_component_ids: list[str] = Field(
        default_factory=list, description="IDs of the components that were updated"
    )
    removed_component_ids: list[str] = Field(
        default_factory=list, description="IDs of the components that were removed"
    )
    components: list[DashboardComponentSummary] = Field(
        default_factory=list,
        description=(
            "All markdown/header/divider components on the dashboard after "
            "the operation"
        ),
    )


class MoveDashboardComponentRequest(BaseModel):
    """Move one existing chart or text tile without rewriting position_json."""

    model_config = ConfigDict(extra="forbid")

    dashboard_id: int = Field(..., strict=True, gt=0, description="Dashboard to modify")
    component_id: str = Field(
        ..., min_length=1, description="Layout component ID from get_dashboard_layout"
    )
    placement: DashboardComponentPlacement = Field(
        description="Destination tab, row/index or beside selector"
    )
    width: int | None = Field(
        None,
        strict=True,
        ge=1,
        le=GRID_COLUMN_COUNT,
        description="Optional width for a chart or markdown tile",
    )
    height: int | None = Field(
        None,
        strict=True,
        ge=GRID_MIN_ROW_UNITS,
        le=GRID_MAX_ROW_UNITS,
        description="Optional height for a chart or markdown tile",
    )


class MoveDashboardComponentResponse(DashboardMutationErrorFields):
    """Receipt for a component move, or a structured refusal without a write."""

    dashboard_id: int | None = Field(None, description="Dashboard ID")
    dashboard_url: str | None = Field(None, description="URL of the updated dashboard")
    component: DashboardLayoutComponent | None = Field(
        None, description="Placement after the move"
    )


# ---------------------------------------------------------------------------
# apply_dashboard_filters schemas
# ---------------------------------------------------------------------------


def _reject_bool_range_bound(value: object) -> object:
    """Reject boolean bounds before they can be coerced to integers."""
    if isinstance(value, bool):
        raise ValueError("range bounds must be numbers or null, not booleans")
    return value


class ApplyFilterValueSpec(BaseModel):
    """A value to apply to one existing native filter.

    Exactly one of ``values`` (filter_select), ``time_range``
    (filter_time), ``range`` (filter_range), ``time_grain``
    (filter_timegrain), or ``time_column`` (filter_timecolumn) must be
    supplied, and it must match the target filter's type. An empty
    ``values`` list, a ``[null, null]`` range, or an empty ``time_grain`` or
    ``time_column`` list clears that filter's current value.
    """

    filter_name_or_id: str = Field(
        ...,
        min_length=1,
        description=(
            "The filter to apply a value to, given as either its display "
            "name (matched case-insensitively) or its filter ID. Use "
            "get_dashboard_info to list a dashboard's native filters."
        ),
    )
    values: list[FilterSelectValue] | None = Field(
        None,
        description=(
            "Values to select, for a filter_select filter; each must exist "
            "in the filter's column. Pass an empty list to clear the "
            "filter's current selection."
        ),
    )
    time_range: str | None = Field(
        None,
        description=(
            "Time range to apply, for a filter_time filter, e.g. "
            f"'Last week', 'Last month', {EXPLICIT_RANGE_EXAMPLE}. Pass "
            "'No filter' to clear the filter."
        ),
    )
    range: (
        list[Annotated[int | float | None, BeforeValidator(_reject_bool_range_bound)]]
        | None
    ) = Field(
        None,
        min_length=2,
        max_length=2,
        description=(
            "[lower, upper] bounds to apply, for a filter_range filter. "
            "Either bound may be null to leave that side unbounded. Pass "
            "[null, null] to clear the filter."
        ),
    )
    time_grain: list[Annotated[str, Field(min_length=1)]] | None = Field(
        None,
        max_length=1,
        description=(
            "Time grain to apply, for a filter_timegrain filter, as a list "
            "with at most one datasource-supported duration, e.g. ['P1D']. "
            "Custom engine and semantic-layer durations are accepted. "
            "Pass an empty list to "
            "clear the filter."
        ),
    )
    time_column: list[Annotated[str, Field(min_length=1)]] | None = Field(
        None,
        max_length=1,
        description=(
            "Temporal column to apply, for a filter_timecolumn filter, as a "
            "list with at most one column name, e.g. ['ship_date']. Pass an "
            "empty list to clear the filter."
        ),
    )

    @field_validator("time_range")
    @classmethod
    def _validate_time_range(cls, v: str | None) -> str | None:
        """Validate the time range with the shared dashboard parser."""
        return validate_time_range(v)

    @field_validator("range")
    @classmethod
    def _validate_range_order(
        cls, v: list[int | float | None] | None
    ) -> list[int | float | None] | None:
        """Reject non-finite bounds and a lower bound greater than the upper bound."""
        try:
            finite = v is None or all(
                bound is None or math.isfinite(bound) for bound in v
            )
        except OverflowError:
            finite = False
        if not finite:
            raise ValueError("range bounds must be finite numbers or null.")
        if v is not None and v[0] is not None and v[1] is not None and v[0] > v[1]:
            raise ValueError(
                f"range lower bound {v[0]} cannot be greater than upper bound {v[1]}."
            )
        return v

    @model_validator(mode="after")
    def _require_exactly_one_value(self) -> "ApplyFilterValueSpec":
        """Require exactly one value field.

        Presence is tested with ``is None`` rather than truthiness so an
        empty ``values``/``time_grain``/``time_column`` list, or a
        ``[null, null]`` range, still count as a supplied value: that is how
        a caller clears a filter_select, filter_timegrain, filter_timecolumn,
        or filter_range selection.
        """
        supplied = [
            name
            for name, value in (
                ("values", self.values),
                ("time_range", self.time_range),
                ("range", self.range),
                ("time_grain", self.time_grain),
                ("time_column", self.time_column),
            )
            if value is not None
        ]
        if len(supplied) != 1:
            raise ValueError(
                "Provide exactly one of values (filter_select), time_range "
                "(filter_time), range (filter_range), time_grain "
                "(filter_timegrain), or time_column (filter_timecolumn) for "
                f"filter '{self.filter_name_or_id}'; "
                f"got {supplied or 'neither'}."
            )
        return self


class ApplyDashboardFiltersRequest(BaseModel):
    """Request schema for the apply_dashboard_filters tool."""

    dashboard_id: int = Field(..., description="ID of the dashboard to filter")
    base_permalink_key: str | None = Field(
        None,
        min_length=1,
        description=(
            "For follow-up turns, pass the previous response's permalink_key "
            "to keep prior filter selections. New values replace the same "
            "filter's prior entry; unmentioned filters persist. Omit to start "
            "from dashboard defaults. Invalid, expired, inaccessible, or "
            "wrong-dashboard keys fail rather than resetting filters."
        ),
    )
    filters: list[ApplyFilterValueSpec] = Field(
        ...,
        min_length=1,
        description=(
            "Values to apply, one entry per native filter. Filters that are "
            "not listed keep their base permalink value when base_permalink_key "
            "is supplied, otherwise the dashboard's default value."
        ),
    )


class AppliedFilterSummary(BaseModel):
    """One filter's resolved value in an apply_dashboard_filters result."""

    id: str = Field(description="ID of the filter the value was applied to")
    name: str | None = Field(None, description="Filter display name")
    filter_type: str | None = Field(
        None,
        description=(
            "Filter type (filter_select, filter_time, filter_range, "
            "filter_timegrain, or filter_timecolumn)"
        ),
    )
    values: list[FilterSelectValue] | None = Field(
        None, description="Selected values, for a filter_select filter"
    )
    time_range: str | None = Field(
        None, description="Applied time range, for a filter_time filter"
    )
    range: list[int | float | None] | None = Field(
        None, description="Applied [lower, upper] bounds, for a filter_range filter"
    )
    time_grain: list[Annotated[str, Field(min_length=1)]] | None = Field(
        None, description="Applied time grain, for a filter_timegrain filter"
    )
    time_column: list[Annotated[str, Field(min_length=1)]] | None = Field(
        None,
        description=(
            "Applied time column, for a filter_timecolumn filter ([] when "
            "cleared). A selected column is omitted for callers without "
            "data-model metadata access, as on read."
        ),
    )


class ApplyDashboardFiltersResponse(BaseModel):
    """Response schema for the apply_dashboard_filters tool."""

    dashboard_id: int | None = Field(None, description="ID of the dashboard")
    dashboard_url: str | None = Field(
        None,
        description=(
            "Shareable '/dashboard/p/<key>/' permalink URL that opens the "
            "dashboard with the requested filter values applied."
        ),
    )
    permalink_key: str | None = Field(
        None,
        description=(
            "Key of the created permalink. On the next turn, pass this as "
            "base_permalink_key to apply_dashboard_filters to preserve these "
            "selections while adding or replacing filters. Also pass it to "
            "get_dashboard_info or get_dashboard_layout as permalink_key to "
            "read the applied filter state."
        ),
    )
    applied_filters: list[AppliedFilterSummary] = Field(
        default_factory=list,
        description="The filters that received a value, in request order",
    )
    live_update_pushed: bool = Field(
        default=False,
        description=(
            "True when a realtime notification was published to the caller. "
            "This does not confirm browser delivery or application. "
            "Open dashboard_url as the fallback."
        ),
    )
    error: str | None = Field(None, description="Error message, if the call failed")
    permission_denied: bool = Field(
        default=False,
        description=(
            "True when the caller lacks read access to the dashboard (do not "
            "retry; ask the user)."
        ),
    )


# ---------------------------------------------------------------------------
# get_dashboard_datasets schemas
# ---------------------------------------------------------------------------


class DashboardDatasetColumn(BaseModel):
    """Lean column representation for dashboard dataset context."""

    column_name: str = Field(..., description="Column name")
    verbose_name: str | None = Field(None, description="Verbose (display) name")
    type: str | None = Field(None, description="Column data type")
    is_dttm: bool | None = Field(None, description="Is datetime column")


class DashboardDatasetMetric(BaseModel):
    """Lean metric representation for dashboard dataset context."""

    metric_name: str = Field(..., description="Saved metric name")
    verbose_name: str | None = Field(None, description="Verbose (display) name")
    expression: str | None = Field(None, description="SQL expression")


class DashboardDatasetDatabaseInfo(BaseModel):
    """Database connection summary for a dashboard dataset."""

    id: int | None = Field(None, description="Database ID")
    name: str | None = Field(None, description="Database name")
    backend: str | None = Field(None, description="Database backend (engine)")


class DashboardDatasetSemanticLayerInfo(BaseModel):
    """Semantic layer summary for a dashboard's semantic view."""

    # SemanticLayer is keyed by UUID (it has no integer id); views carry an
    # integer id, so the two are addressed differently on purpose.
    uuid: str | None = Field(None, description="Semantic layer UUID")
    name: str | None = Field(None, description="Semantic layer name")


class DashboardDatasetSummary(BaseModel):
    """A dataset or semantic view used by a dashboard's charts."""

    model_config = ConfigDict(populate_by_name=True)

    id: int | None = Field(None, description="Dataset ID")
    uuid: str | None = Field(None, description="Dataset UUID")
    datasource_type: Literal["table", "semantic_view"] = Field(
        "table",
        description="Explorable kind: table for a SQL dataset, "
        "semantic_view for a semantic-layer view",
    )
    name: str | None = Field(None, description="Explorable display name")
    semantic_layer: DashboardDatasetSemanticLayerInfo | None = Field(
        None, description="Semantic layer the view belongs to; None for SQL datasets"
    )
    table_name: str | None = Field(None, description="Table name")
    schema_name: str | None = Field(None, description="Schema name", alias="schema")
    database: DashboardDatasetDatabaseInfo | None = Field(
        None, description="Database the dataset belongs to"
    )
    chart_count: int = Field(
        0, description="Number of charts on the dashboard using this dataset"
    )
    columns: list[DashboardDatasetColumn] = Field(
        default_factory=list, description="Dataset columns"
    )
    metrics: list[DashboardDatasetMetric] = Field(
        default_factory=list, description="Dataset metrics"
    )
    total_column_count: int = Field(
        0, description="Total number of columns on the dataset"
    )
    total_metric_count: int = Field(
        0, description="Total number of metrics on the dataset"
    )
    columns_truncated: bool = Field(
        False,
        description=(
            "True when the columns list was truncated to keep the response small"
        ),
    )
    metrics_truncated: bool = Field(
        False,
        description=(
            "True when the metrics list was truncated to keep the response small"
        ),
    )

    @model_serializer(mode="wrap")
    def _rename_schema_field(self, serializer: Any, info: Any) -> dict[str, Any]:
        """Serialize 'schema_name' as 'schema' to match API conventions."""
        data = serializer(self)
        if "schema_name" in data:
            data["schema"] = data.pop("schema_name")
        return data


class DashboardDatasets(BaseModel):
    """Response schema for get_dashboard_datasets."""

    id: int | None = Field(None, description="Dashboard ID")
    dashboard_title: str | None = Field(None, description="Dashboard title")
    uuid: str | None = Field(None, description="Dashboard UUID")
    dataset_count: int = Field(
        0, description="Number of accessible datasets used by the dashboard"
    )
    inaccessible_dataset_count: int = Field(
        0,
        description=(
            "Number of datasets used by the dashboard that the current user "
            "cannot access or whose metadata could not be loaded "
            "(excluded from 'datasets')"
        ),
    )
    datasets: list[DashboardDatasetSummary] = Field(
        default_factory=list,
        description="Datasets used by the dashboard's charts",
    )


def _serialize_dashboard_dataset(
    datasource: SqlaTable | SemanticView,
    chart_count: int,
    datasource_type: Literal["table", "semantic_view"] = "table",
    *,
    max_columns: int = MAX_DASHBOARD_DATASET_COLUMNS,
    max_metrics: int = MAX_DASHBOARD_DATASET_METRICS,
) -> DashboardDatasetSummary:
    """Serialize a datasource to a lean, LLM-safe dataset summary.

    Columns and metrics are sorted by name before capping: the ORM
    relationships declare no ordering, so truncation would otherwise keep
    whichever rows the engine returned first.
    """
    all_columns = sorted(
        getattr(datasource, "columns", None) or [],
        key=lambda column: getattr(column, "column_name", None) or "",
    )
    all_metrics = sorted(
        getattr(datasource, "metrics", None) or [],
        key=lambda metric: getattr(metric, "metric_name", None) or "",
    )

    columns = [
        DashboardDatasetColumn(
            column_name=getattr(column, "column_name", None) or "",
            verbose_name=getattr(column, "verbose_name", None),
            type=getattr(column, "type", None),
            is_dttm=getattr(column, "is_dttm", None),
        )
        for column in all_columns[:max_columns]
    ]
    metrics = [
        DashboardDatasetMetric(
            metric_name=getattr(metric, "metric_name", None) or "",
            verbose_name=getattr(metric, "verbose_name", None),
            expression=getattr(metric, "expression", None),
        )
        for metric in all_metrics[:max_metrics]
    ]

    is_view: bool = datasource_type == DatasourceType.SEMANTIC_VIEW
    layer: SemanticLayer | None = (
        getattr(datasource, "semantic_layer", None) if is_view else None
    )
    layer_info: DashboardDatasetSemanticLayerInfo | None = (
        DashboardDatasetSemanticLayerInfo(
            uuid=str(layer.uuid) if getattr(layer, "uuid", None) else None,
            name=getattr(layer, "name", None),
        )
        if layer is not None
        else None
    )
    database: Database | None = (
        None if is_view else getattr(datasource, "database", None)
    )
    database_info = (
        DashboardDatasetDatabaseInfo(
            id=getattr(database, "id", None),
            name=getattr(database, "database_name", None),
            backend=getattr(database, "backend", None),
        )
        if database is not None
        else None
    )

    dataset_uuid = getattr(datasource, "uuid", None)
    return DashboardDatasetSummary(
        id=getattr(datasource, "id", None),
        uuid=str(dataset_uuid) if dataset_uuid else None,
        datasource_type=datasource_type,
        name=getattr(datasource, "name" if is_view else "table_name", None),
        semantic_layer=layer_info,
        table_name=None if is_view else getattr(datasource, "table_name", None),
        schema_name=None if is_view else getattr(datasource, "schema", None),
        database=database_info,
        chart_count=chart_count,
        columns=columns,
        metrics=metrics,
        total_column_count=len(all_columns),
        total_metric_count=len(all_metrics),
        columns_truncated=len(all_columns) > max_columns,
        metrics_truncated=len(all_metrics) > max_metrics,
    )


def _has_dashboard_dataset_access(
    datasource: SqlaTable | SemanticView, datasource_type: str
) -> bool:
    """Use view permissions separately from BaseDatasource-only table checks.

    security_manager.can_access_datasource expects a BaseDatasource; semantic
    views implement their own view-or-layer permission rule in raise_for_access.
    """
    # Preserve the serializer's deferred auth import during MCP initialization.
    from superset.mcp_service.auth import has_dataset_access

    if datasource_type != DatasourceType.SEMANTIC_VIEW:
        return has_dataset_access(cast("SqlaTable", datasource))
    try:
        datasource.raise_for_access()
        return True
    except SupersetSecurityException:
        return False
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Error checking semantic view access for id=%s: %s", datasource.id, exc
        )
        return False


def dashboard_datasets_serializer(
    dashboard: "Dashboard",
    *,
    max_columns: int = MAX_DASHBOARD_DATASET_COLUMNS,
    max_metrics: int = MAX_DASHBOARD_DATASET_METRICS,
) -> DashboardDatasets:
    """List the datasets and semantic views used by a dashboard's charts.

    Groups the dashboard's charts by datasource (mirroring
    ``Dashboard.datasets_trimmed_for_slices``) but keeps the full column and
    metric lists (capped, with configurable caps) since native-filter
    configuration regularly needs columns that no chart references. Datasets
    the current user cannot access, or whose semantic provider metadata cannot
    be loaded, are excluded and only counted. Provider failures are logged.
    Each entry identifies its datasource_type and display name, with
    semantic_layer metadata for views and database metadata for tables.
    """

    slices_by_datasource: dict[tuple[int, str], list[Any]] = {}
    for slc in getattr(dashboard, "slices", None) or []:
        datasource_id = getattr(slc, "datasource_id", None)
        datasource_type = getattr(slc, "datasource_type", None) or ""
        if datasource_id is None:
            continue
        slices_by_datasource.setdefault((datasource_id, datasource_type), []).append(
            slc
        )

    semantic_layers_enabled: bool = is_semantic_layers_enabled()
    datasets: list[DashboardDatasetSummary] = []
    inaccessible_count: int = 0
    for (_, source_type), slices in slices_by_datasource.items():
        if source_type == DatasourceType.SEMANTIC_VIEW and not semantic_layers_enabled:
            continue
        kind: Literal["table", "semantic_view"] = (
            "semantic_view" if source_type == DatasourceType.SEMANTIC_VIEW else "table"
        )
        relationship_name: str = (
            "semantic_view" if kind == "semantic_view" else "datasource"
        )
        datasource: SqlaTable | SemanticView | None = next(
            (
                getattr(slc, relationship_name, None)
                for slc in slices
                if getattr(slc, relationship_name, None) is not None
            ),
            None,
        )
        if datasource is None:
            continue
        if not _has_dashboard_dataset_access(datasource, kind):
            inaccessible_count += 1
            continue
        try:
            summary: DashboardDatasetSummary = _serialize_dashboard_dataset(
                datasource,
                len(slices),
                kind,
                max_columns=max_columns,
                max_metrics=max_metrics,
            )
        except Exception as exc:  # noqa: BLE001
            if kind != "semantic_view":
                raise
            # Provider discovery can fail independently of other datasources.
            logger.warning(
                "Could not serialize semantic view id=%s: %s", datasource.id, exc
            )
            inaccessible_count += 1
            continue
        datasets.append(summary)

    datasets.sort(key=lambda dataset: dataset.id or 0)

    return DashboardDatasets(
        id=dashboard.id,
        dashboard_title=dashboard.dashboard_title or "Untitled",
        uuid=str(dashboard.uuid) if dashboard.uuid else None,
        dataset_count=len(datasets),
        inaccessible_dataset_count=inaccessible_count,
        datasets=datasets,
    )


# ---------------------------------------------------------------------------
# restore_dashboard schemas
# ---------------------------------------------------------------------------


class RestoreDashboardRequest(BaseModel):
    """Request schema for restore_dashboard."""

    identifier: int | str = Field(
        ...,
        description="Dashboard identifier - numeric ID or UUID string.",
    )

    @field_validator("identifier", mode="before")
    @classmethod
    def reject_bool_identifier(cls, value: object) -> object:
        """bool is a subclass of int, so identifier=true would coerce to
        dashboard ID 1 and target the wrong object; reject it outright."""
        if isinstance(value, bool):
            raise ValueError("identifier must be an integer ID or UUID string")
        return value


class RestoreDashboardResponse(DashboardMutationErrorFields):
    """Result of a restore_dashboard operation."""

    success: bool = Field(description="Whether the dashboard was restored from trash")
    restored_id: int | None = Field(None, description="ID of the restored dashboard")
    restored_name: str | None = Field(
        None, description="Title of the restored dashboard"
    )
    message: str | None = Field(None, description="Human-readable outcome message")
    error_type: str | None = Field(None, description="Type of error if failed")
    permission_denied: bool = Field(
        False,
        description=(
            "True when the caller lacks permission to restore the dashboard (do "
            "not retry; ask the user)."
        ),
    )


class ListDashboardVersionsRequest(ListVersionsRequestFields):
    """Request schema for list_dashboard_versions."""


class RestoreDashboardVersionRequest(RestoreVersionRequestFields):
    """Request schema for restore_dashboard_version."""


class GetDashboardDataRequest(BaseModel):
    """Request schema for get_dashboard_data."""

    model_config = ConfigDict(populate_by_name=True)

    identifier: int | str = Field(
        ...,
        description="Dashboard identifier - numeric ID, UUID string, or slug.",
        validation_alias=AliasChoices("identifier", "id", "dashboard_id"),
    )
    applied_filters: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Active dashboard filters to apply, keyed by chart id. Each value is "
            "extra_form_data merged into that chart's query, e.g. "
            '{"56": {"filters": [{"col": "country", "op": "IN", "val": ["US"]}]}}. '
            "Charts without an entry are queried unfiltered."
        ),
    )
    max_charts: int = Field(
        default=15,
        ge=1,
        le=30,
        description=(
            "Maximum number of charts to fetch data for, selected in dashboard "
            "layout (reading) order so the most prominent charts are covered "
            "first. If the dashboard has more, the response is truncated and "
            "charts_truncated is set."
        ),
    )
    fetch_row_limit: int = Field(
        default=100,
        ge=1,
        le=1000,
        description=(
            "Requested input row limit per query, subject to server caps. Only "
            "sample_rows output rows are returned per chart. total_rows is null "
            "when retrieval is capped or post-processing leaves input coverage "
            "unverified; truncated is true in either case."
        ),
    )
    sample_rows: int = Field(
        default=10,
        ge=0,
        le=20,
        description="Number of example data rows to include per chart.",
    )
    time_budget_seconds: float = Field(
        default=25.0,
        gt=0,
        le=60,
        description=(
            "Soft wall-clock budget for fetching charts. When reached, returns "
            "the charts gathered so far (in layout order) and sets "
            "charts_truncated; at least one chart is always attempted."
        ),
    )

    @field_validator("identifier", mode="before")
    @classmethod
    def reject_bool_identifier(cls, value: object) -> object:
        """bool is a subclass of int, so identifier=true would coerce to
        dashboard ID 1 and target the wrong object; reject it outright."""
        if isinstance(value, bool):
            raise ValueError("identifier must be an integer ID or UUID string")
        return value


class DashboardChartQueryData(BaseModel):
    """One query layer's data for a multi-query chart (e.g. Mixed Timeseries)."""

    query_index: int = Field(..., description="Zero-based query position")
    columns: list[str] = Field(default_factory=list, description="Result column names")
    sample_data: JsonSafeRows = Field(
        default_factory=list, description="A few example data rows"
    )
    row_count: OptionalRowCount = Field(None, description="Rows returned by this query")
    total_rows: OptionalRowCount = Field(
        None, description="Total rows available for this query when known"
    )
    truncated: bool = Field(
        False,
        description=(
            "True when query retrieval is capped or input coverage is unverified"
        ),
    )


class DashboardChartData(BaseModel):
    """Compact per-chart data summary for a dashboard-wide insights payload."""

    chart_id: int = Field(..., description="Chart id")
    chart_name: str = Field(..., description="Chart name")
    chart_type: str = Field(..., description="Chart viz type")
    columns: list[str] = Field(default_factory=list, description="Result column names")
    column_labels: dict[str, str] = Field(
        default_factory=dict,
        description=(
            "Display label for each returned column that has one; "
            "use these names when talking to the user"
        ),
    )
    sample_data: JsonSafeRows = Field(
        default_factory=list, description="A few example data rows"
    )
    row_count: OptionalRowCount = Field(None, description="Rows returned by the query")
    total_rows: OptionalRowCount = Field(
        None,
        description=(
            "Total rows available when known; null when retrieval is capped with "
            "no authoritative total or post-processing leaves input coverage "
            "unverified (see truncated)"
        ),
    )
    truncated: bool = Field(
        False,
        description="True when retrieval is capped or input coverage is unverified",
    )
    fetch_row_limit: int | None = Field(
        None,
        description=(
            "Row limit applied for this data retrieval, "
            "not necessarily the saved chart limit"
        ),
    )
    sample_rows_limit: int | None = Field(
        None, description="Maximum example rows included in sample_data"
    )
    completeness_note: str | None = Field(
        None,
        description=(
            "Limits on interpreting this retrieval as the full chart population"
        ),
    )
    queries: list[DashboardChartQueryData] | None = Field(
        None,
        description="Per-query layers for multi-query charts; null for single-query",
    )
    headline: BigNumberHeadline | None = Field(
        None,
        description=(
            "Big Number charts only (big_number, big_number_total): the headline "
            "number the chart displays, computed from the full result rather than "
            "sample_data. Report this as the chart's value; do not derive it from "
            "the sample rows. Null for other chart types."
        ),
    )
    filtered: bool = Field(
        False, description="Whether active filters were applied to this chart"
    )
    ignored_extra_form_data_keys: list[str] = Field(
        default_factory=list,
        description=(
            "applied_filters keys that were accepted but not applied to the query"
        ),
    )
    error: str | None = Field(
        None, description="Set when this chart's data could not be retrieved"
    )
    error_type: str | None = Field(
        None,
        description="Chart error type; NoData means the query matched no rows",
    )


class DashboardData(BaseModel):
    """Bounded, filter-aware data across a dashboard's charts.

    Assembles a compact view of each chart's underlying data (columns, a few
    sample rows, and row counts), selected in dashboard layout order, so an
    agent can answer analytical questions about the whole dashboard from a
    single call, instead of fetching each chart separately.
    """

    completeness_note: str = Field(
        default=(
            "Example rows are not the full population. Query post-processing may "
            "collapse or replace input rows capped by fetch_row_limit. For affected "
            "queries, total_rows is unknown and truncated=true means input coverage "
            "is unverified, not observed truncation. Verify the saved configuration "
            "and source aggregates before making full-population claims."
        ),
        description="Shared guidance for interpreting per-chart retrieval coverage",
    )

    dashboard_id: int = Field(..., description="Dashboard id")
    dashboard_name: str = Field(..., description="Dashboard title")
    chart_count: int = Field(..., description="Total number of charts on the dashboard")
    charts_returned: int = Field(
        ..., description="Number of charts included in this response"
    )
    charts_truncated: bool = Field(
        False,
        description="True when the dashboard has more charts than max_charts",
    )
    charts: list[DashboardChartData] = Field(
        default_factory=list, description="Per-chart data summaries"
    )
    schema_version: str = Field("1.0", description="Response schema version")
    api_version: str = Field("v1", description="MCP API version")


# ---------------------------------------------------------------------------
# Saved dashboard views (personal named filter selections)
# ---------------------------------------------------------------------------


class DashboardViewInfo(BaseModel):
    """One of the calling user's saved views of a dashboard."""

    id: str = Field(description="View ID (UUID)")
    name: str = Field(description="View name")
    is_default: bool = Field(
        description="True when the dashboard opens with this view for the user"
    )
    filters: str = Field(
        description="Summary of the saved selections, e.g. 'Region: EMEA'"
    )


class DashboardViewReference(BaseModel):
    """Identifies a dashboard, and optionally one of the user's views on it."""

    model_config = ConfigDict(populate_by_name=True)

    dashboard_id: int | str = Field(
        ...,
        description="Dashboard ID, UUID or slug",
        validation_alias=AliasChoices("dashboard_id", "identifier", "id"),
    )

    @field_validator("dashboard_id", mode="before")
    @classmethod
    def reject_bool_dashboard_id(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError("dashboard_id must be an integer ID, UUID or slug")
        return value


class ListSavedViewsRequest(DashboardViewReference):
    """Request schema for list_saved_views."""


class ListSavedViewsResponse(BaseModel):
    """Response schema for list_saved_views."""

    dashboard_id: int | None = Field(None, description="Dashboard ID")
    views: list[DashboardViewInfo] = Field(
        default_factory=list, description="The user's views, sorted by name"
    )
    max_count: int | None = Field(
        None, description="How many views a user can keep on one dashboard"
    )
    error: str | None = Field(None, description="Error message, if any")


class CreateSavedViewRequest(DashboardViewReference):
    """Request schema for create_saved_view."""

    name: str = Field(
        ...,
        min_length=1,
        max_length=250,
        description="View name, unique per user and dashboard",
    )
    permalink_key: str | None = Field(
        None,
        min_length=1,
        description=(
            "Filter selections to save: an apply_dashboard_filters "
            "permalink_key (or permalink URL). Omit to save the dashboard's "
            "default selections."
        ),
    )
    is_default: bool = Field(
        False, description="Open the dashboard with this view for the user"
    )

    @field_validator("name")
    @classmethod
    def reject_blank_name(cls, value: str) -> str:
        """Match the REST API's rejection of whitespace-only view names."""
        if not value.strip():
            raise ValueError("Name cannot be blank")
        return value


class CreateSavedViewResponse(BaseModel):
    """Response schema for create_saved_view."""

    dashboard_id: int | None = Field(None, description="Dashboard ID")
    view: DashboardViewInfo | None = Field(None, description="The saved view")
    error: str | None = Field(None, description="Error message, if any")


class ApplySavedViewRequest(DashboardViewReference):
    """Request schema for apply_saved_view."""

    view_id: str | None = Field(
        None, min_length=1, description="View ID from list_saved_views"
    )
    view_name: str | None = Field(
        None,
        min_length=1,
        description="View name (case-insensitive), instead of view_id",
    )
    include_data: bool = Field(
        True,
        description=(
            "Also return the charts' data with the view applied, as "
            "get_dashboard_data does"
        ),
    )
    max_charts: int = Field(
        default=15, ge=1, le=30, description="Charts to fetch data for"
    )
    sample_rows: int = Field(
        default=10, ge=0, le=20, description="Example rows per chart"
    )

    @model_validator(mode="after")
    def require_one_view(self) -> "ApplySavedViewRequest":
        if bool(self.view_id) == bool(self.view_name):
            raise ValueError("Pass exactly one of view_id or view_name")
        return self


class SkippedViewFilter(BaseModel):
    """A saved selection that could not be applied."""

    filter_id: str = Field(description="Filter ID")
    filter_name: str = Field(description="Filter name")
    reason: Literal["filter_removed", "values_missing"] = Field(
        description=(
            "filter_removed: the filter is no longer on the dashboard; "
            "values_missing: the listed values no longer exist"
        )
    )
    values: list[Any] = Field(default_factory=list, description="Skipped values")


class ApplySavedViewResponse(BaseModel):
    """Response schema for apply_saved_view."""

    dashboard_id: int | None = Field(None, description="Dashboard ID")
    view: DashboardViewInfo | None = Field(None, description="The applied view")
    dashboard_url: str | None = Field(
        None,
        description="Permalink URL opening the dashboard with the view applied",
    )
    permalink_key: str | None = Field(
        None, description="Permalink key, usable as a base_permalink_key"
    )
    skipped: list[SkippedViewFilter] = Field(
        default_factory=list,
        description="Saved selections left out; the rest was applied",
    )
    data: DashboardData | None = Field(
        None, description="Chart data with the view applied (include_data)"
    )
    error: str | None = Field(None, description="Error message, if any")


class SetMyDefaultSavedViewRequest(DashboardViewReference):
    """Request schema for set_my_default_saved_view."""

    view_id: str | None = Field(
        None,
        min_length=1,
        description="View to open the dashboard with; omit both to clear",
    )
    view_name: str | None = Field(
        None, min_length=1, description="View name, instead of view_id"
    )

    @model_validator(mode="after")
    def at_most_one_view(self) -> "SetMyDefaultSavedViewRequest":
        if self.view_id and self.view_name:
            raise ValueError("Pass at most one of view_id or view_name")
        return self


class SetMyDefaultSavedViewResponse(BaseModel):
    """Response schema for set_my_default_saved_view."""

    dashboard_id: int | None = Field(None, description="Dashboard ID")
    default_view: DashboardViewInfo | None = Field(
        None, description="The default view, or null when cleared"
    )
    error: str | None = Field(None, description="Error message, if any")
