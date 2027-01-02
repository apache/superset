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

"""Pydantic schemas for semantic layer MCP tools."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from superset.mcp_service.chart.schemas import DataColumn, PerformanceMetadata
from superset.mcp_service.common.cache_schemas import CacheStatus
from superset.mcp_service.common.error_schemas import MCPBaseError
from superset.mcp_service.common.evidence_schemas import (
    FilterStatus,
    METRIC_DEFINITIONS_DESCRIPTION,
    MetricDefinition,
    NAIVE_TIME_BOUNDS_DESCRIPTION,
    STRICT_FILTERS_DESCRIPTION,
    TIMEZONE_DESCRIPTION,
)
from superset.mcp_service.common.metric_currency import DiscoveredMetricCurrency
from superset.mcp_service.common.time_range_validation import (
    calendar_dates_to_time_range,
    END_DATE_DESCRIPTION,
    EXPLICIT_RANGE_EXAMPLE,
    normalize_time_grain,
    START_DATE_DESCRIPTION,
    validate_time_range,
)
from superset.mcp_service.utils.serialization import (
    JsonSafeRows,
    OptionalRowCount,
    RowCount,
)

# ---------------------------------------------------------------------------
# Shared error schema
# ---------------------------------------------------------------------------


class SemanticLayerError(MCPBaseError):
    """Error response returned by semantic layer tools."""

    success: Literal[False] = False

    @classmethod
    def create(
        cls, *, error: str, error_type: str, error_code: str | None = None
    ) -> "SemanticLayerError":
        return cls(error=error, error_type=error_type, error_code=error_code)


class ListSemanticViewsRequest(BaseModel):
    """Search stored semantic sources without loading provider metadata."""

    model_config = ConfigDict(extra="forbid")

    search: str | None = Field(default=None, max_length=200)
    page: int = Field(default=1, ge=1, strict=True)
    page_size: int = Field(default=25, ge=1, le=100, strict=True)


class SemanticViewSource(BaseModel):
    """Workspace-local semantic view identity."""

    type: Literal["semantic_view"] = "semantic_view"
    id: int


class SemanticViewSummary(BaseModel):
    """Stored source identity only; not a claim of query readiness."""

    source: SemanticViewSource
    uuid: UUID
    name: str
    provider: str


class SemanticViewPage(BaseModel):
    """Bounded source summaries without members, configuration or total counts."""

    sources: list[SemanticViewSummary]
    page: int
    page_size: int
    has_more: bool
    next_page: int | None


# ---------------------------------------------------------------------------
# Dimension info (returned inside MetricInfo.compatible_dimensions)
# ---------------------------------------------------------------------------


class DimensionInfo(BaseModel):
    """Metadata for a single dimension / column."""

    name: str
    verbose_name: str | None = None
    description: str | None = None
    type: str | None = None
    is_dttm: bool = False
    groupby: bool = True
    filterable: bool = True
    grains: list[str] | None = None
    allows_default_grain: bool | None = None
    omitted_grain: str | None = None
    ungrained_filter: str | None = None
    source: Literal["builtin", "external"] = "builtin"


# ---------------------------------------------------------------------------
# Metric info
# ---------------------------------------------------------------------------


class MetricInfo(BaseModel):
    """Metadata for a single metric, including compatible dimensions."""

    name: str
    verbose_name: str | None = None
    description: str | None = None
    expression: str | None = None
    d3format: str | None = None
    currency: DiscoveredMetricCurrency = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description="Saved currency formatting; omitted when no symbol is configured.",
    )
    warning_text: str | None = None
    source: Literal["builtin", "external"] = "builtin"
    dataset_id: int | None = None
    dataset_name: str | None = None
    view_id: int | None = None
    view_name: str | None = None
    semantic_selection_version: str | None = None
    compatible_dimensions: list[DimensionInfo] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# list_metrics
# ---------------------------------------------------------------------------


# Measured with get_response_size_bytes on this schema, 40 dimensions per
# metric: with short descriptive text on every metric and dimension,
# page_size=4 serializes to ~39 KB, 5 to ~48 KB, 6 to ~58 KB and 8 to ~77 KB
# (about ~27 / ~34 / ~41 / ~55 KB with names only), against the
# response-size guard's default MCP_RESPONSE_SIZE_CONFIG['max_bytes'] of
# 50,000 bytes. 4 is the largest page size with real margin in both variants;
# 8 (the old cap) already exceeds the default even with no descriptions at
# all. The fixed page cap is not a guarantee for every payload or
# operator-configured limit.
EMBEDDED_DIMENSIONS_MAX_PAGE_SIZE: int = 4


class ListMetricsRequest(BaseModel):
    """Request schema for list_metrics."""

    search: str | None = Field(
        default=None,
        description=(
            "Optional search string to filter metrics by name, "
            "display name, or description."
        ),
    )
    dataset_id: int | None = Field(
        default=None,
        description="Filter to metrics from a specific built-in dataset.",
    )
    view_id: int | None = Field(
        default=None,
        description="Filter to metrics from a specific semantic view.",
    )
    include_compatible_dimensions: bool = Field(
        default=False,
        description=(
            "Embed compatible dimensions only when explicitly requested. "
            "Use get_compatible_dimensions for the full per-metric list. "
            "When True, set page_size to at most 8, including built-in datasets."
        ),
    )
    page: int = Field(default=1, ge=1, description="1-based page number.")
    page_size: int = Field(
        default=25, ge=1, le=500, description="Number of metrics per page."
    )

    @model_validator(mode="after")
    def validate_embedded_dimensions_page_size(self) -> "ListMetricsRequest":
        """Reject embedded pages that risk exceeding the MCP response guard."""
        if (
            self.include_compatible_dimensions
            and self.page_size > EMBEDDED_DIMENSIONS_MAX_PAGE_SIZE
        ):
            raise ValueError(
                "Embedded compatible dimensions require "
                f"page_size <= {EMBEDDED_DIMENSIONS_MAX_PAGE_SIZE}: each "
                "metric's dimension list can consume several KB or more, "
                "and the MCP response guard uses "
                "MCP_RESPONSE_SIZE_CONFIG['max_bytes'] (~50k by default). "
                "This fixed page cap does not guarantee that every response fits. "
                "Reduce page_size or use include_compatible_dimensions=false "
                "and get_compatible_dimensions for the chosen metric."
            )
        return self


class MetricDiscoveryRefusal(BaseModel):
    """A discovery refusal for a semantic view the caller is allowed to see."""

    view_id: int = Field(
        description="ID of the visible semantic view that refused discovery."
    )


class MetricList(BaseModel):
    """Response schema for list_metrics."""

    metrics: list[MetricInfo]
    total_count: int
    page: int
    page_size: int
    total_pages: int
    success: Literal[True] = True
    incomplete: bool = Field(
        default=False,
        description=(
            "Some sources could not be discovered; "
            "counts and pages cover only usable metrics."
        ),
    )
    refused_views: list[MetricDiscoveryRefusal] = Field(
        default_factory=list,
        description=(
            "Visible views that refused discovery, "
            "independent of the requested metric page."
        ),
    )


# ---------------------------------------------------------------------------
# get_table
# ---------------------------------------------------------------------------


class GetTableFilter(BaseModel):
    """A single filter clause for get_table."""

    col: str = Field(..., description="Column or dimension name to filter on.")
    op: str = Field(
        default="==",
        description=(
            "Filter operator. Common values: '==', '!=', '>', '<', '>=', '<=', "
            "'IN', 'NOT IN', 'LIKE', 'ILIKE', 'TEMPORAL_RANGE'."
        ),
    )
    val: Any = Field(
        default=None,
        description="Filter value. Use a list for 'IN'/'NOT IN' operators.",
    )

    grain: str | None = Field(
        default=None,
        description=(
            "Semantic-view ISO grain; null is native, omit for the default. "
            "Compares whole buckets with ==, !=, IN, NOT IN; refused on ranges "
            "(>, >=, <, <=, TEMPORAL_RANGE), which compare raw values."
        ),
    )

    @model_validator(mode="after")
    def _validate_temporal_range_val(self) -> "GetTableFilter":
        """Validate a filter comparator before it reaches the shared parser.

        Unlike optional top-level defaults, blank filter values are invalid.
        """
        if self.op == "TEMPORAL_RANGE" and isinstance(self.val, str):
            self.val = validate_time_range(self.val, allow_empty=False)
        return self


class GetTableRequest(BaseModel):
    """Request schema for get_table."""

    semantic_selection_version: str | None = Field(
        default=None,
        description=(
            "Identity version returned by list_metrics for this view. Supply only "
            "after explicitly selecting its current member IDs; never infer legacy IDs."
        ),
    )

    dataset_id: int | None = Field(
        default=None,
        description=(
            "Built-in dataset ID to query. Obtained from list_metrics response "
            "when source='builtin'. Provide either this or view_id."
        ),
    )
    view_id: int | None = Field(
        default=None,
        description=(
            "External semantic view ID to query. Obtained from list_metrics "
            "response when source='external'. Provide either this or dataset_id."
        ),
    )
    metrics: list[str] = Field(
        default_factory=list,
        description=(
            "Metric names to compute. All metrics must come from the same "
            "data source (dataset or semantic view)."
        ),
    )
    dimensions: list[str] = Field(
        default_factory=list,
        description="Dimension or column names to group by.",
    )
    dimension_grains: dict[str, str | None] = Field(
        default_factory=dict,
        description=(
            "Semantic-view ISO grains by selected dimension; null is native, "
            "omitted keys use defaults."
        ),
    )
    filters: list[GetTableFilter] = Field(
        default_factory=list,
        description="Optional filters to apply.",
    )
    time_range: str | None = Field(
        default=None,
        description=(
            "Optional time range string. Use Superset relative shorthands "
            "like 'Last 7 days', 'Last 30 days', 'Last year', 'Current "
            "week', 'previous calendar year', or an ISO-8601 range like "
            f"{EXPLICIT_RANGE_EXAMPLE}; for calendar dates use start_date and "
            "end_date instead. Requires a temporal dimension. '[year]'-style "
            "shorthands mean 'Last <unit>'."
        ),
    )
    start_date: date | None = Field(default=None, description=START_DATE_DESCRIPTION)
    end_date: date | None = Field(default=None, description=END_DATE_DESCRIPTION)
    time_column: str | None = Field(
        default=None,
        description=(
            "Name of the temporal column/dimension to apply time_range to. "
            "If omitted: a dataset's main_dttm_col; on a view, the one "
            "temporal dimension selected, else the view's default, else the "
            "only one the selected metrics and dimensions reach. Otherwise "
            "refused."
        ),
    )
    time_grain: str | None = Field(
        default=None,
        description=(
            "Optional time grain for the temporal dimension, as an ISO-8601 "
            "duration (P1D, P1W, P1M, P3M, P1Y, PT1H, PT1M, PT1S) or its name "
            "(day, week, month, quarter, year, hour, minute, second). Applies "
            "to time_column when set, otherwise to the single temporal "
            "dimension in dimensions. Semantic views only; a view's "
            "queryable grains are listed in get_table validation errors."
        ),
    )

    @field_validator("time_grain")
    @classmethod
    def normalize_time_grain(cls, value: str | None) -> str | None:
        """Normalize grain names while leaving durations for view validation."""
        return normalize_time_grain(value)

    row_limit: int = Field(
        default=1000,
        ge=1,
        le=50000,
        description="Maximum number of rows to return.",
    )
    order_by: list[str] = Field(
        default_factory=list,
        description="Column/metric names to sort by.",
    )
    order_desc: bool = Field(
        default=True,
        description="Sort descending when True (default).",
    )
    use_cache: bool = Field(default=True, description="Use query cache when available.")
    force_refresh: bool = Field(
        default=False,
        description="Force a cache refresh even when cached results exist.",
    )
    strict_filters: bool = Field(default=False, description=STRICT_FILTERS_DESCRIPTION)

    @field_validator("time_range")
    @classmethod
    def _validate_time_range(cls, v: str | None) -> str | None:
        return validate_time_range(v)

    @model_validator(mode="after")
    def _apply_calendar_dates(self) -> "GetTableRequest":
        self.time_range = calendar_dates_to_time_range(
            self.time_range, self.start_date, self.end_date
        )
        return self


class GetTableResponse(BaseModel):
    """Response schema for get_table."""

    columns: list[DataColumn]
    data: JsonSafeRows
    row_count: RowCount
    total_rows: OptionalRowCount = Field(
        None, description="Matching rows if known: row_count unless truncated"
    )
    row_limit: int | None = Field(None, description="Row limit the query ran with")
    truncated: bool | None = Field(
        None,
        description=(
            "True: not every matching row is returned. False: all rows "
            "returned. Null: unknown (server or response-validation row cap)."
        ),
    )
    applied_filters: list[GetTableFilter] = Field(
        default_factory=list,
        description=(
            "Requested filters, with time_range last as a TEMPORAL_RANGE filter "
            "on the time column; see filter_status"
        ),
    )
    filter_status: list[FilterStatus] = Field(
        default_factory=list,
        description=(
            "Engine status of each requested filter, in order, with time_range "
            "last as a TEMPORAL_RANGE filter on the time column"
        ),
    )
    from_dttm: datetime | None = Field(
        None,
        description=(
            "Resolved inclusive start of the query engine's primary time range. "
            "Null means no primary lower bound is available. ISO 8601; naive "
            "values are in Superset's logical time coordinates, not necessarily UTC. "
            "On cache hits, these are current-request bounds; cached rows can reflect "
            "an earlier relative range. Check cache_status.cache_hit."
        ),
    )
    to_dttm: datetime | None = Field(
        None,
        description=(
            "Resolved exclusive end of the query engine's primary time range. "
            "Null means no primary upper bound is available. Report these bounds when "
            "describing results; do not infer dates from relative expressions. "
            "Additional filters and datasource timezone adjustments still apply. "
            "On cache hits, these are current-request bounds; cached rows can reflect "
            "an earlier relative range. Check cache_status.cache_hit."
        ),
    )
    metric_definitions: list[MetricDefinition] = Field(
        default_factory=list, description=METRIC_DEFINITIONS_DESCRIPTION
    )
    timezone: str | None = Field(None, description=TIMEZONE_DESCRIPTION)
    naive_time_bounds: bool | None = Field(
        None, description=NAIVE_TIME_BOUNDS_DESCRIPTION
    )
    summary: str
    source: Literal["builtin", "external"]
    dataset_id: int | None = None
    dataset_name: str | None = None
    view_id: int | None = None
    view_name: str | None = None
    performance: PerformanceMetadata | None = None
    cache_status: CacheStatus | None = None
    warnings: list[str] = Field(default_factory=list)
    success: Literal[True] = True


# ---------------------------------------------------------------------------
# get_compatible_dimensions
# ---------------------------------------------------------------------------


class GetCompatibleDimensionsRequest(BaseModel):
    """Request schema for get_compatible_dimensions."""

    selected_metrics: list[str] = Field(
        default_factory=list,
        description="Metric names already selected.",
    )
    selected_dimensions: list[str] = Field(
        default_factory=list,
        description="Dimension names already selected.",
    )
    dimension_grains: dict[str, str | None] = Field(
        default_factory=dict,
        description=(
            "Explicit grains by selected dimension name; null means native, "
            "omitted keys use the declared default. External semantic views only."
        ),
    )
    dataset_id: int | None = Field(
        default=None,
        description="Built-in dataset ID to query. Provide either this or view_id.",
    )
    view_id: int | None = Field(
        default=None,
        description="Semantic view ID to query. Provide either this or dataset_id.",
    )


class CompatibleDimensionsResponse(BaseModel):
    """Response schema for get_compatible_dimensions."""

    compatible_dimensions: list[DimensionInfo]
    source: Literal["builtin", "external"]
    success: Literal[True] = True


# ---------------------------------------------------------------------------
# get_compatible_metrics
# ---------------------------------------------------------------------------


class GetCompatibleMetricsRequest(BaseModel):
    """Request schema for get_compatible_metrics."""

    selected_metrics: list[str] = Field(
        default_factory=list,
        description="Metric names already selected.",
    )
    selected_dimensions: list[str] = Field(
        default_factory=list,
        description="Dimension names already selected.",
    )
    dimension_grains: dict[str, str | None] = Field(
        default_factory=dict,
        description=(
            "Explicit grains by selected dimension name; null means native, "
            "omitted keys use the declared default. External semantic views only."
        ),
    )
    dataset_id: int | None = Field(
        default=None,
        description="Built-in dataset ID to query. Provide either this or view_id.",
    )
    view_id: int | None = Field(
        default=None,
        description="Semantic view ID to query. Provide either this or dataset_id.",
    )


class CompatibleMetricsResponse(BaseModel):
    """Response schema for get_compatible_metrics."""

    compatible_metrics: list[MetricInfo]
    source: Literal["builtin", "external"]
    success: Literal[True] = True
