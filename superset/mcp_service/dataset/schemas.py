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
Pydantic schemas for dataset-related responses
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_serializer,
    model_validator,
    StrictBool,
)
from pydantic_core import PydanticCustomError

from superset.daos.base import ColumnOperator, ColumnOperatorEnum
from superset.mcp_service.chart.schemas import (
    DataColumn,
    PerformanceMetadata,
    UnknownFieldCheckMixin,
)
from superset.mcp_service.common.cache_schemas import (
    CacheStatus,
    CreatedByMeMixin,
    EditedByMeMixin,
    MetadataCacheControl,
    QueryCacheControl,
)
from superset.mcp_service.common.evidence_schemas import (
    FilterStatus,
    METRIC_DEFINITIONS_DESCRIPTION,
    MetricDefinition,
    NAIVE_TIME_BOUNDS_DESCRIPTION,
    STRICT_FILTERS_DESCRIPTION,
    TIMEZONE_DESCRIPTION,
)
from superset.mcp_service.common.metric_currency import (
    DiscoveredMetricCurrency,
    MetricCurrency,
)
from superset.mcp_service.common.pagination_schemas import (
    PaginatedListRequest,
    PaginatedResponse,
)
from superset.mcp_service.common.time_range_validation import (
    calendar_dates_to_time_range,
    END_DATE_DESCRIPTION,
    EXPLICIT_RANGE_EXAMPLE,
    normalize_time_grain,
    START_DATE_DESCRIPTION,
    validate_time_range,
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
from superset.mcp_service.utils.schema_utils import (
    field_validation_error,
    OmittedMeansUnchanged,
)
from superset.mcp_service.utils.serialization import (
    JsonSafeRows,
    OptionalRowCount,
    RowCount,
)
from superset.sql.parse import has_aggregate
from superset.utils import json
from superset.utils.number_format import is_valid_d3_format


class DatasetFilter(ColumnOperator):
    """Filter object for dataset listing."""

    col: Literal[  # pyright: ignore[reportIncompatibleVariableOverride]
        "uuid",
        "table_name",
        "schema",
        "database_name",
        "editor",
        "created_by_fk",
        "changed_by_fk",
        "certified",
    ] = Field(
        ...,
        description="Filter column; see get_schema(model_type='dataset'). "
        "For people, resolve names to IDs with find_users; filter by "
        "created_by_fk or changed_by_fk with that integer ID. "
        "'certified' is a boolean flag (eq with true or false) for datasets "
        "whose extra JSON carries a certification block.",
    )
    opr: ColumnOperatorEnum = Field(
        ...,
        description="Operator to use. Use get_schema(model_type='dataset') for "
        "available operators.",
    )
    value: str | int | float | bool | list[str | int | float | bool] = Field(
        ..., description="Value to filter by (type depends on col and opr)"
    )

    @model_validator(mode="after")
    def certified_values_must_be_booleans(self) -> "DatasetFilter":
        """Reject unsupported ``certified`` filters with caller-facing guidance.

        Validating here, rather than in the DAO, keeps the message visible to
        MCP callers instead of being sanitized into a generic error.
        """
        if self.col != "certified":
            return self
        if self.opr != ColumnOperatorEnum.eq:
            raise PydanticCustomError(
                "literal_error", "Filter 'certified' only supports 'eq'."
            )
        if not isinstance(self.value, bool):
            raise PydanticCustomError(
                "bool_type", "Filter value for 'certified' must be true or false."
            )
        return self

    @model_validator(mode="after")
    def uuid_values_must_be_uuids(self) -> "DatasetFilter":
        """Reject malformed UUIDs before they reach the database.

        ``uuid`` is a binary column, so an unparseable value fails deep in the
        driver as a system-class error — paging operators over what is really a
        caller mistake, such as a truncated UUID.
        """
        if self.col != "uuid" or self.opr in {
            ColumnOperatorEnum.is_null,
            ColumnOperatorEnum.is_not_null,
        }:
            # Null checks ignore the value, which get_schema advertises for uuid
            # and callers must still supply because the field is required.
            return self
        values = self.value if isinstance(self.value, list) else [self.value]
        for value in values:
            try:
                UUID(str(value))
            except (ValueError, AttributeError, TypeError) as ex:
                raise ValueError(
                    f"Filter value for 'uuid' must be a UUID, got {value!r}."
                ) from ex
        return self


class TableColumnInfo(BaseModel):
    column_name: str = Field(..., description="Column name")
    is_calculated: bool = False
    verbose_name: str | None = Field(None, description="Verbose name")
    type: str | None = Field(None, description="Column type")
    is_dttm: bool | None = Field(None, description="Is datetime column")
    groupby: bool | None = Field(None, description="Is groupable")
    filterable: bool | None = Field(None, description="Is filterable")
    description: str | None = Field(None, description="Column description")
    expression: str | None = Field(
        None,
        description="SQL expression of a calculated column; null for physical columns",
    )

    @model_serializer(mode="wrap")
    def _filter_column_fields_by_context(
        self, serializer: Any, info: Any
    ) -> dict[str, Any]:
        """Filter column fields based on serialization context.

        If context contains 'column_fields', only include those fields plus
        column_name (always required). Keeps wide datasets small when the
        caller only needs column_name + type.
        """
        data = serializer(self)
        if info.context and isinstance(info.context, dict):
            column_fields = info.context.get("column_fields")
            if column_fields is not None:
                requested = set(column_fields)
                requested.add("column_name")
                return {k: v for k, v in data.items() if k in requested}
        return data


class SqlMetricInfo(BaseModel):
    metric_name: str = Field(
        ...,
        description=(
            "Saved metric name. In chart configs, reference as "
            '{"name": "<metric_name>", "saved_metric": true}.'
        ),
    )
    verbose_name: str | None = Field(None, description="Verbose name")
    expression: str | None = Field(None, description="SQL expression")
    description: str | None = Field(None, description="Metric description")
    d3format: str | None = Field(None, description="D3 format string")
    currency: DiscoveredMetricCurrency = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description="Saved currency formatting; omitted when no symbol is configured.",
    )


# Count and truncation fields reported alongside each member list.
_MEMBER_COUNT_FIELDS: dict[str, tuple[str, ...]] = {
    "columns": ("total_column_count", "columns_truncated"),
    "metrics": ("total_metric_count", "metrics_truncated"),
}


class DatasetInfo(BaseModel):
    id: int | None = Field(None, description="Dataset ID")
    table_name: str | None = Field(None, description="Table name")
    schema_name: str | None = Field(None, description="Schema name", alias="schema")
    database_name: str | None = Field(None, description="Database name")
    description: str | None = Field(None, description="Dataset description")
    certified_by: str | None = Field(
        None, description="Name of the person or team who certified this dataset"
    )
    certification_details: str | None = Field(
        None, description="Certification details or reason"
    )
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
    tags: list[TagInfo] = Field(default_factory=list, description="Dataset tags")
    editors: list[SubjectInfo] = Field(
        default_factory=list, description="Dataset editors"
    )
    is_virtual: bool | None = Field(
        None, description="Whether the dataset is virtual (uses SQL)"
    )
    database_id: int | None = Field(None, description="Database ID")
    uuid: str | None = Field(None, description="Dataset UUID")
    deleted_at: str | datetime | None = Field(
        None,
        description=(
            "When the dataset was moved to trash (soft-deleted); null for live "
            "datasets. Only populated when listing with deleted_state."
        ),
    )
    schema_perm: str | None = Field(None, description="Schema permission string")
    url: str | None = Field(None, description="Explore view URL for this dataset")
    sql: str | None = Field(None, description="SQL for virtual datasets")
    main_dttm_col: str | None = Field(None, description="Main datetime column")
    currency_code_column: str | None = Field(
        None, description="Column holding each row's currency code"
    )
    partition_column: str | None = Field(
        None, description="Physical column the engine partitions on"
    )
    partition_mapped_column: str | None = Field(
        None,
        description=(
            "Column whose filters are mirrored onto the partition column; "
            "null means the main datetime column"
        ),
    )
    offset: float | None = Field(None, description="Offset")
    cache_timeout: int | None = Field(None, description="Cache timeout")
    params: dict[str, Any | None] | None = Field(None, description="Extra params")
    template_params: dict[str, Any | None] | None = Field(
        None, description="Template params"
    )
    extra: dict[str, Any | None] | None = Field(None, description="Extra metadata")
    columns: list[TableColumnInfo] = Field(
        default_factory=list, description="Columns in the dataset"
    )
    metrics: list[SqlMetricInfo] = Field(
        default_factory=list,
        description="Saved metrics (pre-defined aggregations). "
        "NOT columns — use saved_metric=true in chart configs.",
    )
    is_favorite: bool | None = Field(
        None, description="Whether this dataset is favorited by the current user"
    )
    total_column_count: int | None = Field(
        None,
        description=(
            "Number of columns the dataset has; compare with len(columns) and "
            "columns_truncated"
        ),
    )
    total_metric_count: int | None = Field(
        None,
        description=(
            "Number of saved metrics the dataset has; compare with len(metrics) "
            "and metrics_truncated"
        ),
    )
    columns_truncated: bool = Field(
        False,
        description=(
            "True when the response size guard returned fewer columns than "
            "total_column_count; _truncated_lists names how to page the rest"
        ),
    )
    metrics_truncated: bool = Field(
        False,
        description=(
            "True when the response size guard returned fewer metrics than "
            "total_metric_count; _truncated_lists names how to page the rest"
        ),
    )
    model_config = ConfigDict(
        from_attributes=True,
        ser_json_timedelta="iso8601",
        populate_by_name=True,  # Allow both 'schema' (alias) and 'schema_name' (field)
        json_schema_extra=strip_user_directory_fields_from_schema,
    )

    @model_serializer(mode="wrap")
    def _filter_fields_by_context(self, serializer: Any, info: Any) -> dict[str, Any]:
        """Filter fields based on serialization context.

        If context contains 'select_columns', only include those fields.
        Otherwise, include all fields (default behavior).
        """
        # Get full serialization
        data = filter_user_directory_fields(serializer(self))

        # Normalize alias: Pydantic serializes as 'schema_name' (field name)
        # but the DAO column and API convention is 'schema'
        if "schema_name" in data:
            data["schema"] = data.pop("schema_name")
        # Only get_dataset_info counts members; elsewhere omit the fields.
        for count, truncated in _MEMBER_COUNT_FIELDS.values():
            if data.get(count) is None:
                data.pop(count, None)
                data.pop(truncated, None)

        # Check if we have a context with select_columns
        if info.context and isinstance(info.context, dict):
            select_columns = info.context.get("select_columns")
            if select_columns:
                requested_fields = set(select_columns)
                # The counts travel with the lists they describe.
                for member, extras in _MEMBER_COUNT_FIELDS.items():
                    if member in requested_fields:
                        requested_fields.update(extras)

                # Filter to only requested fields
                return {k: v for k, v in data.items() if k in requested_fields}

        # No filtering - return all fields
        return data


class DatasetList(PaginatedResponse[DatasetFilter]):
    datasets: list[DatasetInfo]


class ListDatasetsRequest(
    UnknownFieldCheckMixin,
    EditedByMeMixin,
    CreatedByMeMixin,
    MetadataCacheControl,
    PaginatedListRequest[DatasetFilter],
):
    """Request schema for list_datasets with clear, unambiguous types."""

    model_config = ConfigDict(extra="forbid")

    # Unlike its siblings, this schema does NOT parse JSON-string `filters`/
    # `select_columns` into lists; it relies on Pydantic's native list
    # validation instead. Preserved intentionally; see
    # test_list_datasets_with_string_filters.

    order_column: Annotated[
        str | None,
        Field(
            default=None,
            description=(
                "Sortable columns: id, table_name, schema, changed_on, created_on; "
                "changed_on_delta_humanized is an alias for changed_on."
            ),
        ),
    ]

    search: Annotated[
        str | None,
        Field(
            default=None,
            description=(
                "Case-insensitive substring search of schema, SQL, table name, "
                "and description. A complete UUID is an exact UUID lookup; "
                "or use a uuid filter. Compare candidate descriptions "
                "and metadata. Mutually exclusive with 'filters'."
            ),
        ),
    ]

    certified: Annotated[
        StrictBool | None,
        Field(
            default=None,
            description=(
                "Use true to return only certified datasets (preferred for governed "
                "semantic-layer assets), false to return only uncertified datasets; "
                "omit to return both (default)."
            ),
        ),
    ]
    deleted_state: Annotated[
        Literal["include", "only"] | None,
        Field(
            default=None,
            description=(
                "Find soft-deleted datasets in Recently archived (trash). "
                "Use 'only' for archived datasets or 'include' for live and "
                "archived datasets. Omit for live datasets only (default). "
                "Archived rows have a non-null deleted_at and are limited to "
                "datasets the caller can edit (admins see all). Some restorable "
                "datasets may be missing. Only datasets deleted with SOFT_DELETE "
                "enabled can appear in trash."
            ),
        ),
    ]

    @field_validator("filters", mode="before")
    @classmethod
    def parse_filters(cls, v: Any) -> Any:
        return v

    @field_validator("select_columns", mode="before")
    @classmethod
    def parse_select_columns(cls, v: Any) -> Any:
        return v


class DatasetError(BaseModel):
    error: str = Field(..., description="Error message")
    error_type: str = Field(..., description="Type of error")
    timestamp: str | datetime | None = Field(None, description="Error timestamp")
    model_config = ConfigDict(ser_json_timedelta="iso8601")

    @classmethod
    def create(cls, error: str, error_type: str) -> "DatasetError":
        """Create a standardized DatasetError with timestamp."""
        return cls(
            error=error,
            error_type=error_type,
            timestamp=datetime.now(timezone.utc),
        )


DEFAULT_GET_DATASET_INFO_COLUMNS: list[str] = [
    "id",
    "table_name",
    "schema",
    "database_name",
    "database_id",
    "uuid",
    "is_virtual",
    "description",
    "main_dttm_col",
    "currency_code_column",
    "sql",
    "url",
    "columns",
    "metrics",
]

DEFAULT_GET_DATASET_INFO_COLUMN_FIELDS: list[str] = [
    "column_name",
    "type",
    "is_dttm",
    "is_calculated",
]


class DatasetDiscoveryRequest(BaseModel):
    """Read a summary or one bounded page of a selected dataset's members."""

    model_config = ConfigDict(extra="forbid")

    section: Literal["summary", "columns", "metrics"] = "summary"
    search: str | None = Field(default=None, max_length=200)
    page: int = Field(default=1, ge=1, strict=True)
    page_size: int = Field(default=25, ge=1, le=100, strict=True)


class DatasetDiscoverySource(BaseModel):
    """Identity of a SQL dataset for internal and public consumers."""

    type: Literal["table"] = "table"
    id: int
    uuid: UUID | None


class DatasetDiscoverySummary(BaseModel):
    """Dataset identity and description without SQL or member relationships."""

    uuid: UUID | None
    name: str
    description: str | None
    is_virtual: bool
    main_dttm_col: str | None


class DatasetSummaryResponse(BaseModel):
    """Summary response for progressive dataset discovery."""

    source: DatasetDiscoverySource
    section: Literal["summary"] = "summary"
    summary: DatasetDiscoverySummary


class DatasetDiscoveryColumn(BaseModel):
    """Safe column metadata; excludes expressions and row values."""

    column_name: str
    verbose_name: str | None
    description: str | None
    type: str | None
    filterable: bool
    groupby: bool
    is_dttm: bool
    is_calculated: bool = False


class DatasetDiscoveryMetric(BaseModel):
    """Saved metric metadata without its SQL expression."""

    metric_name: str
    verbose_name: str | None
    description: str | None
    d3format: str | None
    currency: DiscoveredMetricCurrency = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description="Saved currency formatting; omitted when no symbol is configured.",
    )


class DatasetColumnPage(BaseModel):
    """A bounded page; repeat the request with next_page to continue."""

    source: DatasetDiscoverySource
    section: Literal["columns"] = "columns"
    items: list[DatasetDiscoveryColumn]
    page: int
    page_size: int
    has_more: bool
    next_page: int | None


class DatasetMetricPage(BaseModel):
    """A bounded page of saved metrics, not ad-hoc metric definitions."""

    source: DatasetDiscoverySource
    section: Literal["metrics"] = "metrics"
    items: list[DatasetDiscoveryMetric]
    page: int
    page_size: int
    has_more: bool
    next_page: int | None


class GetDatasetInfoRequest(MetadataCacheControl):
    """Request schema for get_dataset_info with support for ID or UUID."""

    model_config = ConfigDict(populate_by_name=True)

    identifier: Annotated[
        int | str,
        Field(
            description="Dataset identifier - can be numeric ID or UUID string",
            validation_alias=AliasChoices("identifier", "id", "dataset_id"),
        ),
    ]
    select_columns: Annotated[
        list[str],
        Field(
            default_factory=lambda: list(DEFAULT_GET_DATASET_INFO_COLUMNS),
            description=(
                "Top-level fields to include in the response. "
                "Default set: 'id', 'table_name', 'schema', 'database_name', "
                "'database_id', 'uuid', 'is_virtual', 'description', "
                "'main_dttm_col', 'currency_code_column', 'sql', 'url', "
                "'columns', 'metrics'. "
                "Additional available fields: 'certified_by', "
                "'certification_details', 'changed_on', 'changed_on_humanized', "
                "'created_on', 'created_on_humanized', 'tags', 'schema_perm', "
                "'offset', 'cache_timeout', 'params', 'template_params', "
                "'extra', 'is_favorite'. "
                "Pass an explicit list to select only what you need "
                "(e.g. ['id', 'table_name', 'columns', 'metrics'])."
            ),
            validation_alias=AliasChoices("select_columns", "columns"),
        ),
    ]
    column_fields: Annotated[
        list[str],
        Field(
            default_factory=lambda: list(DEFAULT_GET_DATASET_INFO_COLUMN_FIELDS),
            description=(
                "Per-column fields to include for entries in 'columns'. Defaults "
                "to ['column_name','type','is_dttm','is_calculated']. "
                "Request 'verbose_name','groupby','filterable','description' "
                "or 'expression' (SQL) explicitly when needed."
            ),
        ),
    ]

    discovery: DatasetDiscoveryRequest | None = Field(
        default=None,
        description=(
            "Opt into progressive metadata: summary (default), columns or metrics. "
            "Member pages default to 25, at most 100; use next_page to continue. "
            "Cannot be combined with select_columns or column_fields. "
            "Omit discovery to retain the legacy response."
        ),
    )

    @model_validator(mode="after")
    def discovery_excludes_legacy_selection(self) -> GetDatasetInfoRequest:
        """Defaults are compatible; explicitly supplied legacy selectors are not."""
        if self.discovery is not None and self.model_fields_set & {
            "select_columns",
            "column_fields",
        }:
            raise ValueError("discovery cannot be combined with legacy field selectors")
        return self

    @field_validator("select_columns", mode="before")
    @classmethod
    def _parse_select_columns(cls, value: Any) -> Any:
        from superset.mcp_service.utils.schema_utils import parse_json_or_list

        if value is None:
            return list(DEFAULT_GET_DATASET_INFO_COLUMNS)
        parsed = parse_json_or_list(value, "select_columns")
        return parsed if parsed else list(DEFAULT_GET_DATASET_INFO_COLUMNS)

    @field_validator("column_fields", mode="before")
    @classmethod
    def _parse_column_fields(cls, value: Any) -> Any:
        from superset.mcp_service.utils.schema_utils import parse_json_or_list

        if value is None or value == "":
            return list(DEFAULT_GET_DATASET_INFO_COLUMN_FIELDS)
        parsed = parse_json_or_list(value, "column_fields")
        return parsed


class CreateDatasetMetric(BaseModel):
    """Metric definition for dataset creation."""

    metric_name: str = Field(..., description="Name of the metric")
    expression: str = Field(
        ...,
        description="Aggregate SQL expression for the metric, e.g. SUM(amount)",
    )
    verbose_name: str | None = None
    description: str | None = None
    metric_type: str | None = None
    d3format: str | None = None
    warning_text: str | None = None

    @field_validator("expression")
    @classmethod
    def expression_must_aggregate(cls, value: str) -> str:
        if not has_aggregate(value):
            raise ValueError(
                "saved metrics must aggregate rows; wrap a row-level column in "
                "an aggregate such as MAX(column), or omit the saved metric and "
                "use the dataset column directly"
            )
        return value

    @field_validator("d3format")
    @classmethod
    def d3format_must_be_valid(cls, value: str | None) -> str | None:
        if not is_valid_d3_format(value):
            raise ValueError(
                "Invalid number format: must be a d3-format specifier or a "
                "supported named format"
            )
        return value


class CreateDatasetCalculatedColumn(BaseModel):
    """Calculated column definition for dataset creation."""

    column_name: str = Field(..., description="Name of the calculated column")
    expression: str = Field(..., description="SQL expression for the column")
    verbose_name: str | None = None
    description: str | None = None
    type: str | None = None
    advanced_data_type: str | None = None
    is_dttm: bool | None = None


class CreateDatasetRequest(BaseModel):
    """Request schema for create_dataset to register a physical table as a dataset."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    database_id: Annotated[
        int,
        Field(
            description="ID of the database connection to register the table against"
        ),
    ]
    schema_: Annotated[
        str | None,
        Field(
            default=None,
            alias="schema",
            serialization_alias="schema",
            max_length=250,
            description="Schema (namespace) where the table lives, e.g. 'public'. "
            "Omit or pass None for databases without schema namespaces (e.g. SQLite).",
        ),
    ]
    catalog: Annotated[
        str | None,
        Field(
            default=None,
            max_length=250,
            description="Catalog where the table lives. Omit for databases without "
            "catalog support.",
        ),
    ]
    table_name: Annotated[
        str,
        Field(
            min_length=1,
            max_length=250,
            description="Name of the physical table to register as a dataset",
        ),
    ]
    editors: Annotated[
        list[int] | None,
        Field(
            default=None,
            description="Optional list of editor user IDs. "
            "Defaults to the calling user.",
        ),
    ]

    @field_validator("schema_", "catalog", mode="before")
    @classmethod
    def _normalize_optional_str(cls, v: object) -> object:
        """Strip whitespace and convert blank strings to None.

        Non-string values pass through unchanged so Pydantic's type validation
        rejects them, rather than silently treating a malformed value (e.g. an
        int or dict) as an omitted namespace.
        """
        if isinstance(v, (bytes, bytearray)):
            v = v.decode()
        if isinstance(v, str):
            return v.strip() or None
        return v

    @field_validator("table_name", mode="before")
    @classmethod
    def _strip_table_name(cls, v: object) -> object:
        """Strip leading/trailing whitespace from table_name."""
        if isinstance(v, (bytes, bytearray)):
            v = v.decode()
        if isinstance(v, str):
            return v.strip()
        return v


class CreateVirtualDatasetRequest(BaseModel):
    """Request schema for create_virtual_dataset."""

    model_config = ConfigDict(populate_by_name=True)

    database_id: int = Field(
        ...,
        description="ID of the database connection to use. "
        "Use list_databases to find valid IDs.",
    )
    sql: str = Field(
        ...,
        description="SQL query to save as a virtual dataset. "
        "Can be a JOIN, CTE, aggregation, or any valid SELECT.",
    )
    dataset_name: str = Field(
        ...,
        min_length=1,
        max_length=250,
        description="Name for the new virtual dataset.",
    )
    schema_name: str | None = Field(
        None,
        alias="schema",
        description="Schema to associate with the dataset (optional).",
    )
    catalog: str | None = Field(
        None,
        description="Catalog to associate with the dataset (optional).",
    )
    description: str | None = Field(
        None,
        description="Human-readable description of the dataset (optional).",
    )
    currency_code_column: str | None = Field(
        None,
        max_length=250,
        description="Column holding each row's currency code, for charts with "
        "currency symbol 'AUTO' (optional).",
    )
    metrics: list[CreateDatasetMetric] | None = Field(
        None,
        description="Optional list of saved metrics to create. Each metric "
        "must have 'metric_name' and 'expression'.",
    )
    calculated_columns: list[CreateDatasetCalculatedColumn] | None = Field(
        None,
        description="Optional list of calculated columns to create. Each column "
        "must have 'column_name' and 'expression'.",
    )

    @field_validator("sql")
    @classmethod
    def sql_must_not_be_empty(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("sql must not be empty")
        return v.strip()

    @field_validator("dataset_name", mode="before")
    @classmethod
    def dataset_name_must_not_be_empty(cls, v: object) -> object:
        """Trim names and reject blanks before checking their length."""
        if isinstance(v, (bytes, bytearray)):
            v = v.decode()
        if isinstance(v, str):
            if not v.strip():
                raise PydanticCustomError(
                    "empty_text", "dataset_name must not be empty"
                )
            return v.strip()
        return v


class CreateVirtualDatasetResponse(BaseModel):
    """Response schema for create_virtual_dataset."""

    id: int | None = Field(
        None,
        description="Dataset ID. Pass this as dataset_id to generate_chart "
        "or generate_explore_link. None if creation failed.",
    )
    dataset_name: str = Field(..., description="Name of the created dataset.")
    sql: str = Field(..., description="SQL query stored in the dataset.")
    database_id: int = Field(..., description="Database ID used.")
    columns: list[str] = Field(
        default_factory=list,
        description="Column names available for charting. "
        "Use these when building chart configs.",
    )
    url: str | None = Field(
        None,
        description="URL to view/edit the dataset in Superset. None if failed.",
    )
    warnings: list[str] = Field(
        default_factory=list,
        description="Problems that did not stop the dataset from being created.",
    )
    error: str | None = Field(
        None,
        description="Error message if creation failed, otherwise null.",
    )


UPDATABLE_METRIC_FIELDS: frozenset[str] = frozenset(
    {
        "metric_name",
        "expression",
        "verbose_name",
        "description",
        "d3format",
        "metric_type",
        "currency",
        "warning_text",
        "extra",
    }
)


class DatasetMetricProperties(OmittedMeansUnchanged):
    """Dataset identifier and writable saved-metric properties."""

    model_config = ConfigDict(populate_by_name=True)

    dataset_id: int | str = Field(
        ...,
        description="Dataset identifier — numeric ID or UUID string. "
        "Use list_datasets to find valid IDs.",
    )
    metric_name: str | None = Field(
        None,
        max_length=255,
        description="New metric name, unique within the dataset. "
        "Only pass this to rename the metric.",
    )
    expression: str | None = Field(
        None,
        description="New SQL aggregation expression (e.g. 'SUM(revenue)').",
    )
    verbose_name: str | None = Field(
        None, max_length=1024, description="Human-friendly display label."
    )
    description: str | None = Field(None, description="Metric description.")
    d3format: str | None = Field(
        None,
        min_length=1,
        max_length=128,
        description="D3 number format string (e.g. ',.2f', '.1%').",
    )
    metric_type: str | None = Field(
        None,
        min_length=1,
        max_length=32,
        description="Metric type (e.g. 'count', 'sum').",
    )
    currency: MetricCurrency | None = Field(
        None, description="Currency formatting configuration."
    )
    warning_text: str | None = Field(
        None, description="Warning shown to users of this metric."
    )
    extra: str | None = Field(
        None, description="JSON-encoded string with extra metric metadata."
    )

    @field_validator("metric_name", mode="before")
    @classmethod
    def reject_blank_metric_name(cls, value: object) -> object:
        """Reject blank names before the length cap without trimming valid names."""
        if isinstance(value, (bytes, bytearray)):
            try:
                value = value.decode()
            except UnicodeDecodeError:
                return value  # Let Pydantic report its string_unicode error.
        if isinstance(value, str) and not value.strip():
            raise PydanticCustomError("empty_text", "metric_name cannot be empty")
        return value

    @field_validator("d3format")
    @classmethod
    def d3format_must_be_valid(cls, value: str | None) -> str | None:
        if not is_valid_d3_format(value):
            raise ValueError(
                "Invalid number format: must be a d3-format specifier or a "
                "supported named format"
            )
        return value

    def updates(self) -> dict[str, Any]:
        """Return only the metric properties explicitly provided by the caller.

        ``exclude_unset`` distinguishes "not provided" (leave the stored value
        alone) from an explicit ``null`` (clear the stored value).
        """
        return self.model_dump(
            exclude_unset=True,
            include=set(UPDATABLE_METRIC_FIELDS),
        )

    @model_validator(mode="after")
    def validate_updates(self) -> "DatasetMetricProperties":
        """Require at least one updatable property and reject empty/invalid values.

        Guards against no-op requests, empty ``metric_name``/``expression``, and
        malformed ``extra`` JSON before the update reaches the command layer.
        """
        provided = self.model_fields_set & UPDATABLE_METRIC_FIELDS
        if not provided:
            raise ValueError(
                "At least one metric property must be provided to update. "
                f"Updatable properties: {sorted(UPDATABLE_METRIC_FIELDS)}."
            )
        if "metric_name" in provided and self.metric_name is None:
            with field_validation_error("metric_name"):
                raise PydanticCustomError(
                    "empty_text", "metric_name cannot be empty or null"
                )
        if "expression" in provided and not (self.expression or "").strip():
            raise ValueError("expression cannot be empty or null")
        if "extra" in provided and self.extra is not None:
            try:
                json.loads(self.extra)
            except (ValueError, TypeError) as ex:
                raise ValueError("extra must be a valid JSON-encoded string") from ex
        return self


class UpdateDatasetMetricRequest(DatasetMetricProperties):
    """Request schema for update_dataset_metric."""

    metric: int | str = Field(
        ...,
        description="Metric to update — numeric metric ID, metric UUID, or "
        "metric_name (e.g. 'sum_revenue'). Numeric strings are treated as IDs. "
        "Use get_dataset_info to discover a dataset's saved metrics.",
    )


class CreateDatasetMetricRequest(DatasetMetricProperties):
    """Request schema for create_dataset_metric."""

    metric_name: str = Field(
        ..., max_length=255, description="Metric name, unique within the dataset."
    )
    expression: str = Field(
        ..., description="SQL aggregation expression (e.g. 'SUM(revenue)')."
    )


class DeleteDatasetMetricRequest(BaseModel):
    """Request schema for delete_dataset_metric."""

    dataset_id: int | str = Field(
        ..., description="Dataset identifier — numeric ID or UUID string."
    )
    metric: int | str = Field(
        ..., description="Metric ID, UUID, or metric_name. Numeric strings are IDs."
    )


class DatasetMetricDetail(SqlMetricInfo):
    """Full saved-metric details, including identifiers."""

    id: int | None = Field(None, description="Metric ID")
    uuid: str | None = Field(None, description="Metric UUID")
    metric_type: str | None = Field(None, description="Metric type")
    currency: MetricCurrency | None = Field(
        None, description="Currency formatting configuration"
    )
    warning_text: str | None = Field(None, description="Warning text")
    extra: str | None = Field(
        None, description="JSON-encoded string with extra metric metadata"
    )


class UpdateDatasetMetricResponse(BaseModel):
    """Response schema for update_dataset_metric."""

    dataset_id: int | None = Field(None, description="Dataset ID")
    dataset_name: str | None = Field(None, description="Dataset name")
    metric: DatasetMetricDetail | None = Field(
        None, description="The metric after the update. None if the update failed."
    )
    updated_properties: list[str] = Field(
        default_factory=list,
        description="Names of the metric properties that were updated.",
    )
    url: str | None = Field(
        None, description="Explore URL for the dataset. None if the update failed."
    )
    error: str | None = Field(
        None, description="Error message if the update failed, otherwise null."
    )


class CreateDatasetMetricResponse(BaseModel):
    """Response schema for create_dataset_metric."""

    dataset_id: int | None = Field(None, description="Dataset ID")
    dataset_name: str | None = Field(None, description="Dataset name")
    metric: DatasetMetricDetail | None = Field(
        None, description="Created metric, or null if creation failed."
    )
    url: str | None = Field(None, description="Explore URL for the dataset")
    error: str | None = Field(None, description="Error message, or null on success")


class MetricChartReference(BaseModel):
    """An accessible chart referencing a saved metric by name."""

    id: int = Field(..., description="Chart ID")
    uuid: str | None = Field(None, description="Chart UUID")
    slice_name: str = Field(..., description="Chart name")


class DeleteDatasetMetricResponse(BaseModel):
    """Response schema for delete_dataset_metric."""

    dataset_id: int | None = Field(None, description="Dataset ID")
    dataset_name: str | None = Field(None, description="Dataset name")
    metric: DatasetMetricDetail | None = Field(
        None, description="Deleted metric, or null if deletion failed."
    )
    affected_charts: list[MetricChartReference] = Field(
        default_factory=list,
        description="Accessible charts referencing the deleted metric by name. "
        "Their definitions are not modified and may need repair.",
    )
    error: str | None = Field(None, description="Error message, or null on success")


UPDATABLE_COLUMN_FIELDS: frozenset[str] = frozenset(
    {
        "column_name",
        "expression",
        "verbose_name",
        "description",
        "type",
        "is_dttm",
        "groupby",
        "filterable",
        "python_date_format",
    }
)

# Properties tied to a physical column's identity in the source table. Changing
# them on a physical column breaks it rather than editing it.
PHYSICAL_COLUMN_LOCKED_FIELDS: frozenset[str] = frozenset({"column_name", "expression"})


class DatasetColumnProperties(OmittedMeansUnchanged):
    """Dataset identifier and writable column properties."""

    model_config = ConfigDict(populate_by_name=True)

    dataset_id: int | str = Field(
        ...,
        description="Dataset identifier — numeric ID or UUID string. "
        "Use list_datasets to find valid IDs.",
    )

    @field_validator("dataset_id", mode="before")
    @classmethod
    def reject_bool_identifiers(cls, value: object) -> object:
        """bool is a subclass of int, so true would coerce to ID 1."""
        if isinstance(value, bool):
            raise ValueError("identifier must be an integer ID or string")
        return value

    column_name: str | None = Field(
        None,
        max_length=255,
        description="New column name, unique within the dataset. Only pass this "
        "to rename a calculated column; physical columns cannot be renamed.",
    )
    expression: str | None = Field(
        None,
        description="SQL expression evaluated per row, e.g. "
        "\"CASE WHEN amount > 100 THEN 'large' ELSE 'small' END\". "
        "Only calculated columns have an expression.",
    )
    verbose_name: str | None = Field(
        None, max_length=1024, description="Human-friendly display label."
    )
    description: str | None = Field(None, description="Column description.")
    type: str | None = Field(
        None,
        description="SQL type of the expression's result (e.g. 'VARCHAR', "
        "'DOUBLE', 'TIMESTAMP'). Helps Superset pick filters and formatting.",
    )
    is_dttm: bool | None = Field(
        None, description="Whether the column is temporal (usable as a time axis)."
    )
    groupby: bool | None = Field(
        None, description="Whether the column can be used as a dimension."
    )
    filterable: bool | None = Field(
        None, description="Whether the column can be filtered on."
    )
    python_date_format: str | None = Field(
        None,
        min_length=1,
        max_length=255,
        description="Python strftime format of a temporal string column "
        "(e.g. '%Y-%m-%d'), or 'epoch_s' / 'epoch_ms' for epoch values.",
    )

    @field_validator("groupby", "filterable")
    @classmethod
    def reject_null_flags(cls, value: bool | None) -> bool | None:
        """Reject an explicit null; omit the field to leave it unchanged."""
        if value is None:
            raise ValueError("value must be true or false; omit the field instead")
        return value

    @field_validator("column_name", mode="before")
    @classmethod
    def reject_blank_column_name(cls, value: object) -> object:
        """Reject blank names before the length cap without trimming valid names."""
        if isinstance(value, (bytes, bytearray)):
            try:
                value = value.decode()
            except UnicodeDecodeError:
                return value  # Let Pydantic report its string_unicode error.
        if isinstance(value, str) and not value.strip():
            raise PydanticCustomError("empty_text", "column_name cannot be empty")
        return value

    @field_validator("python_date_format")
    @classmethod
    def python_date_format_must_be_valid(cls, value: str | None) -> str | None:
        from superset.utils.dates import is_valid_python_date_format

        if value is not None and not is_valid_python_date_format(value):
            raise ValueError(
                "Invalid python_date_format: must be a strftime format such as "
                "'%Y-%m-%d' (or a non-ISO one such as '%d/%m/%Y' on databases "
                "that can parse it, e.g. PostgreSQL), or 'epoch_s' / 'epoch_ms' "
                "/ 'epoch_us'"
            )
        return value

    def updates(self) -> dict[str, Any]:
        """Return only the column properties explicitly provided by the caller.

        ``exclude_unset`` distinguishes "not provided" (leave the stored value
        alone) from an explicit ``null`` (clear the stored value).
        """
        return self.model_dump(
            exclude_unset=True,
            include=set(UPDATABLE_COLUMN_FIELDS),
        )

    @model_validator(mode="after")
    def validate_updates(self) -> "DatasetColumnProperties":
        """Require at least one updatable property and reject empty values."""
        provided = self.model_fields_set & UPDATABLE_COLUMN_FIELDS
        if not provided:
            raise ValueError(
                "At least one column property must be provided to update. "
                f"Updatable properties: {sorted(UPDATABLE_COLUMN_FIELDS)}."
            )
        if "column_name" in provided and self.column_name is None:
            with field_validation_error("column_name"):
                raise PydanticCustomError(
                    "empty_text", "column_name cannot be empty or null"
                )
        if "expression" in provided and not (self.expression or "").strip():
            raise ValueError(
                "expression cannot be empty or null; use delete_dataset_column "
                "to remove a calculated column"
            )
        return self


class UpdateDatasetColumnRequest(DatasetColumnProperties):
    """Request schema for update_dataset_column."""

    column: int | str = Field(
        ...,
        description="Column to update — numeric column ID, column UUID, or "
        "column_name (e.g. 'order_size'). Numeric strings are treated as IDs. "
        "Use get_dataset_info to discover a dataset's columns.",
    )

    @field_validator("column", mode="before")
    @classmethod
    def reject_bool_column(cls, value: object) -> object:
        """bool is a subclass of int, so true would coerce to ID 1."""
        if isinstance(value, bool):
            raise ValueError("identifier must be an integer ID or string")
        return value


class CreateDatasetColumnRequest(DatasetColumnProperties):
    """Request schema for create_dataset_column."""

    column_name: str = Field(
        ..., max_length=255, description="Column name, unique within the dataset."
    )
    expression: str = Field(
        ...,
        description="SQL expression evaluated per row, e.g. "
        "\"CASE WHEN amount > 100 THEN 'large' ELSE 'small' END\".",
    )


class DeleteDatasetColumnRequest(BaseModel):
    """Request schema for delete_dataset_column."""

    dataset_id: int | str = Field(
        ..., description="Dataset identifier — numeric ID or UUID string."
    )
    column: int | str = Field(
        ...,
        description="Calculated column ID, UUID, or column_name. Numeric strings "
        "are IDs.",
    )

    @field_validator("dataset_id", "column", mode="before")
    @classmethod
    def reject_bool_identifiers(cls, value: object) -> object:
        """bool is a subclass of int, so true would coerce to ID 1."""
        if isinstance(value, bool):
            raise ValueError("identifier must be an integer ID or string")
        return value


class DatasetColumnDetail(TableColumnInfo):
    """Full column details, including identifiers."""

    id: int | None = Field(None, description="Column ID")
    uuid: str | None = Field(None, description="Column UUID")
    python_date_format: str | None = Field(
        None, description="Python date format of a temporal string column"
    )
    is_calculated: bool = Field(
        False, description="Whether the column is calculated (has an expression)"
    )


class UpdateDatasetColumnResponse(BaseModel):
    """Response schema for update_dataset_column."""

    dataset_id: int | None = Field(None, description="Dataset ID")
    dataset_name: str | None = Field(None, description="Dataset name")
    column: DatasetColumnDetail | None = Field(
        None, description="The column after the update. None if the update failed."
    )
    updated_properties: list[str] = Field(
        default_factory=list,
        description="Names of the column properties that were updated.",
    )
    url: str | None = Field(
        None, description="Explore URL for the dataset. None if the update failed."
    )
    error: str | None = Field(
        None, description="Error message if the update failed, otherwise null."
    )


class CreateDatasetColumnResponse(BaseModel):
    """Response schema for create_dataset_column."""

    dataset_id: int | None = Field(None, description="Dataset ID")
    dataset_name: str | None = Field(None, description="Dataset name")
    column: DatasetColumnDetail | None = Field(
        None, description="Created column, or null if creation failed."
    )
    url: str | None = Field(None, description="Explore URL for the dataset")
    error: str | None = Field(None, description="Error message, or null on success")


class DeleteDatasetColumnResponse(BaseModel):
    """Response schema for delete_dataset_column."""

    dataset_id: int | None = Field(None, description="Dataset ID")
    dataset_name: str | None = Field(None, description="Dataset name")
    column: DatasetColumnDetail | None = Field(
        None, description="Deleted column, or null if deletion failed."
    )
    affected_charts: list[MetricChartReference] = Field(
        default_factory=list,
        description="Accessible charts referencing the deleted column by name. "
        "Their definitions are not modified and may need repair.",
    )
    error: str | None = Field(None, description="Error message, or null on success")


class DeleteDatasetRequest(BaseModel):
    """Request schema for delete_dataset."""

    identifier: int | str = Field(
        ...,
        description=(
            "Dataset identifier - numeric ID or UUID string (NOT the table name)."
        ),
    )

    @field_validator("identifier", mode="before")
    @classmethod
    def reject_bool_identifier(cls, value: object) -> object:
        """bool is a subclass of int, so identifier=true would coerce to
        dataset ID 1 and delete the wrong object; reject it outright."""
        if isinstance(value, bool):
            raise ValueError("identifier must be an integer ID or UUID string")
        return value


class DeleteDatasetResponse(BaseModel):
    """Result of a delete_dataset operation."""

    success: bool = Field(description="Whether the dataset was deleted")
    deleted_id: int | None = Field(None, description="ID of the deleted dataset")
    deleted_name: str | None = Field(
        None, description="Table name of the deleted dataset"
    )
    soft_deleted: bool = Field(
        False,
        description=(
            "True when the dataset was soft-deleted (moved to trash, because the "
            "SOFT_DELETE feature flag is enabled) and can be restored by an "
            "owner or Admin. False means the delete was permanent."
        ),
    )
    affected_chart_count: int = Field(
        0,
        description=(
            "Number of charts (visible to the caller) built on this dataset. "
            "They stop working while the dataset is deleted."
        ),
    )
    affected_dashboard_count: int = Field(
        0,
        description=(
            "Number of dashboards (visible to the caller) using this dataset "
            "through charts, native filters, or display controls."
        ),
    )
    message: str | None = Field(None, description="Human-readable outcome message")
    error: str | None = Field(None, description="Error message if the delete failed")
    error_type: str | None = Field(None, description="Type of error if failed")
    permission_denied: bool = Field(
        False,
        description=(
            "True when the caller lacks permission to delete the dataset (do not "
            "retry; ask the user)."
        ),
    )


class RestoreDatasetRequest(BaseModel):
    """Request schema for restore_dataset."""

    identifier: int | str = Field(
        ...,
        description=(
            "Dataset identifier - numeric ID or UUID string (NOT the table name)."
        ),
    )

    @field_validator("identifier", mode="before")
    @classmethod
    def reject_bool_identifier(cls, value: object) -> object:
        """bool is a subclass of int, so identifier=true would coerce to
        dataset ID 1 and target the wrong object; reject it outright."""
        if isinstance(value, bool):
            raise ValueError("identifier must be an integer ID or UUID string")
        return value


class RestoreDatasetResponse(BaseModel):
    """Result of a restore_dataset operation."""

    success: bool = Field(description="Whether the dataset was restored from trash")
    restored_id: int | None = Field(None, description="ID of the restored dataset")
    restored_name: str | None = Field(
        None, description="Table name of the restored dataset"
    )
    message: str | None = Field(None, description="Human-readable outcome message")
    error: str | None = Field(None, description="Error message if the restore failed")
    error_type: str | None = Field(None, description="Type of error if failed")
    permission_denied: bool = Field(
        False,
        description=(
            "True when the caller lacks permission to restore the dataset (do not "
            "retry; ask the user)."
        ),
    )


UPDATABLE_DATASET_FIELDS: frozenset[str] = frozenset(
    {
        "table_name",
        "sql",
        "description",
        "main_dttm_col",
        "currency_code_column",
        "cache_timeout",
    }
)


class UpdateDatasetRequest(OmittedMeansUnchanged):
    """Request schema for update_dataset."""

    model_config = ConfigDict(populate_by_name=True)

    dataset_id: int | str = Field(
        ...,
        description="Dataset identifier — numeric ID or UUID string. "
        "Use list_datasets to find valid IDs.",
        validation_alias=AliasChoices("dataset_id", "identifier"),
    )
    table_name: str | None = Field(
        None,
        max_length=250,
        description="New dataset name. For a virtual dataset this is just its "
        "label; for a physical dataset it must match an existing table.",
    )
    sql: str | None = Field(
        None,
        description="New SQL for a virtual dataset. Rejected for physical "
        "datasets. Columns are re-synced from the new query unless "
        "sync_columns is false.",
    )
    description: str | None = Field(None, description="Dataset description.")
    main_dttm_col: str | None = Field(
        None,
        description="Default datetime column; must be one of the dataset's "
        "columns (after re-sync, when columns are re-synced).",
    )
    currency_code_column: str | None = Field(
        None,
        max_length=250,
        description="Column holding each row's currency code, for charts with "
        "currency symbol 'AUTO'. Same rule as main_dttm_col; null clears it.",
    )
    cache_timeout: int | None = Field(
        None,
        ge=-1,
        description="Cache timeout in seconds. 0 means the cache never expires, "
        "-1 bypasses the cache, null falls back to the database default.",
    )
    sync_columns: bool | None = Field(
        None,
        description="Re-sync the column list from the data source. Defaults "
        "to true when sql changes and false otherwise. Pass true alone to "
        "pick up schema changes in the underlying table or query.",
    )

    @field_validator("table_name", mode="before")
    @classmethod
    def reject_blank_table_name(cls, value: object) -> object:
        """Reject blank names before the length cap without trimming valid names."""
        if isinstance(value, (bytes, bytearray)):
            try:
                value = value.decode()
            except UnicodeDecodeError:
                return value  # Let Pydantic report its string_unicode error.
        if isinstance(value, str) and not value.strip():
            raise PydanticCustomError("empty_text", "table_name cannot be empty")
        return value

    @field_validator("dataset_id", mode="before")
    @classmethod
    def reject_bool_identifier(cls, value: object) -> object:
        """bool is a subclass of int, so dataset_id=true would coerce to
        dataset ID 1 and update the wrong object; reject it outright."""
        if isinstance(value, bool):
            raise ValueError("dataset_id must be an integer ID or UUID string")
        return value

    @field_validator("cache_timeout", mode="before")
    @classmethod
    def reject_bool_cache_timeout(cls, value: object) -> object:
        """bool is a subclass of int, so cache_timeout=true would set a
        one-second timeout; reject it outright."""
        if isinstance(value, bool):
            raise ValueError("cache_timeout must be an integer or null")
        return value

    def updates(self) -> dict[str, Any]:
        """Return only the dataset properties explicitly provided by the caller.

        ``exclude_unset`` distinguishes "not provided" (leave the stored value
        alone) from an explicit ``null`` (clear the stored value).
        """
        return self.model_dump(
            exclude_unset=True,
            include=set(UPDATABLE_DATASET_FIELDS),
        )

    @model_validator(mode="after")
    def validate_updates(self) -> "UpdateDatasetRequest":
        """Require at least one change and reject values that would corrupt
        the dataset (an empty name, or clearing sql, which silently turns a
        virtual dataset into a physical one)."""
        provided = self.model_fields_set & UPDATABLE_DATASET_FIELDS
        if not provided and self.sync_columns is not True:
            raise ValueError(
                "At least one dataset property must be provided to update, or "
                "sync_columns must be true. Updatable properties: "
                f"{sorted(UPDATABLE_DATASET_FIELDS)}."
            )
        if "table_name" in provided and self.table_name is None:
            with field_validation_error("table_name"):
                raise PydanticCustomError(
                    "empty_text", "table_name cannot be empty or null"
                )
        if "sql" in provided and not (self.sql or "").strip():
            raise ValueError("sql cannot be empty or null")
        return self


class UpdateDatasetResponse(BaseModel):
    """Response schema for update_dataset."""

    dataset_id: int | None = Field(None, description="Dataset ID")
    dataset_name: str | None = Field(None, description="Dataset name after update")
    updated_properties: list[str] = Field(
        default_factory=list,
        description="Names of the dataset properties that were updated.",
    )
    columns_synced: bool = Field(
        False, description="Whether columns were re-synced from the data source."
    )
    added_columns: list[str] = Field(
        default_factory=list, description="Columns added by the re-sync."
    )
    removed_columns: list[str] = Field(
        default_factory=list,
        description="Columns removed by the re-sync. Charts that use them "
        "will fail until they are updated.",
    )
    warnings: list[str] = Field(
        default_factory=list,
        description="Problems that did not undo the update but need attention.",
    )
    url: str | None = Field(
        None, description="Explore URL for the dataset. None if the update failed."
    )
    error: str | None = Field(
        None, description="Error message if the update failed, otherwise null."
    )
    permission_denied: bool = Field(
        False,
        description=(
            "True when the caller lacks permission to update the dataset (do not "
            "retry; ask the user)."
        ),
    )


VALID_FILTER_OPS = Literal[
    "==",
    "!=",
    ">",
    "<",
    ">=",
    "<=",
    "LIKE",
    "NOT LIKE",
    "ILIKE",
    "NOT ILIKE",
    "IN",
    "NOT IN",
    "IS NULL",
    "IS NOT NULL",
    "IS TRUE",
    "IS FALSE",
    "TEMPORAL_RANGE",
]


class QueryDatasetFilter(BaseModel):
    """A single filter condition for dataset queries."""

    col: str = Field(..., description="Column name to filter on")
    op: VALID_FILTER_OPS = Field(
        ...,
        description=(
            'Filter operator. Use "==" for equals, "!=" for not equals, '
            '"IN" / "NOT IN" for membership, "IS NULL" / "IS NOT NULL", '
            '"LIKE" for pattern matching, "TEMPORAL_RANGE" for time filters.'
        ),
    )
    val: Any = Field(
        default=None,
        description="Filter value (omit for IS NULL/IS NOT NULL)",
    )

    @model_validator(mode="after")
    def _validate_temporal_range_val(self) -> "QueryDatasetFilter":
        """Validate a filter comparator before it reaches the shared parser.

        Unlike optional top-level defaults, blank filter values are invalid.
        """
        if self.op == "TEMPORAL_RANGE" and isinstance(self.val, str):
            self.val = validate_time_range(self.val, allow_empty=False)
        return self


# Kept as the public name of the shared filter status model.
QueryDatasetFilterStatus = FilterStatus


class QueryDatasetRequest(QueryCacheControl):
    """Request schema for query_dataset tool."""

    dataset_id: int | str = Field(
        ...,
        description="Dataset identifier — numeric ID or UUID string.",
    )
    metrics: list[str] = Field(
        default_factory=list,
        description=(
            "Saved metric names to compute (e.g. ['count', 'avg_revenue']). "
            "Use get_dataset_info to discover available metrics."
        ),
    )
    columns: list[str] = Field(
        default_factory=list,
        description=(
            "Column/dimension names for GROUP BY or SELECT "
            "(e.g. ['category', 'region']). "
            "Use get_dataset_info to discover available columns."
        ),
    )
    filters: list[QueryDatasetFilter] = Field(
        default_factory=list,
        description=(
            'Filter conditions (e.g. [{"col": "status", "op": "==", "val": "active"}]).'
        ),
    )
    time_range: str | None = Field(
        default=None,
        description=(
            "Time range filter. Use Superset relative shorthands like "
            "'Last 7 days', 'Last month', 'Last year', 'Last quarter', "
            "'Current week', 'previous calendar year', or an ISO-8601 range "
            f"like {EXPLICIT_RANGE_EXAMPLE}; for calendar dates use start_date "
            "and end_date instead. Requires a temporal column on the dataset. "
            "'[year]'-style shorthands mean 'Last <unit>'."
        ),
    )
    start_date: date | None = Field(default=None, description=START_DATE_DESCRIPTION)
    end_date: date | None = Field(default=None, description=END_DATE_DESCRIPTION)
    time_column: str | None = Field(
        default=None,
        description=(
            "Temporal column for time_range and time_grain. "
            "Defaults to the dataset's main datetime column."
        ),
    )
    time_grain: str | None = Field(
        default=None,
        description=(
            "Optional time grain as an ISO-8601 duration (P1D, P1W, P1M, P3M, "
            "P1Y, PT1H, PT1M, PT1S) or grain name (day, week, month, quarter, "
            "year, hour, minute, second). Applies to time_column, else the "
            "first datetime column in columns, else main_dttm_col."
        ),
    )
    order_by: list[str] | None = Field(
        default=None,
        description="Column or metric names to sort results by.",
    )
    order_desc: bool = Field(
        default=True,
        description="Sort descending (True) or ascending (False).",
    )
    row_limit: int = Field(
        default=1000,
        ge=1,
        le=50000,
        description="Maximum number of rows to return (default 1000, max 50000).",
    )
    strict_filters: bool = Field(default=False, description=STRICT_FILTERS_DESCRIPTION)

    @field_validator("time_range")
    @classmethod
    def _validate_time_range(cls, v: str | None) -> str | None:
        return validate_time_range(v)

    @field_validator("time_grain")
    @classmethod
    def _normalize_time_grain(cls, value: str | None) -> str | None:
        """Normalize grain names while leaving durations for dataset validation."""
        return normalize_time_grain(value)

    @model_validator(mode="after")
    def _apply_calendar_dates(self) -> "QueryDatasetRequest":
        """Turn inclusive start_date/end_date into a half-open time_range."""
        self.time_range = calendar_dates_to_time_range(
            self.time_range, self.start_date, self.end_date
        )
        return self

    @model_validator(mode="after")
    def validate_metrics_or_columns(self) -> "QueryDatasetRequest":
        """At least one of metrics or columns must be provided."""
        if not self.metrics and not self.columns:
            raise ValueError(
                "At least one of 'metrics' or 'columns' must be provided. "
                "Use get_dataset_info to discover available metrics and columns."
            )
        return self


class QueryDatasetResponse(BaseModel):
    """Response schema for query_dataset tool."""

    model_config = ConfigDict(ser_json_timedelta="iso8601")

    dataset_id: int = Field(..., description="Dataset ID")
    dataset_name: str = Field(..., description="Dataset name")
    columns: list[DataColumn] = Field(
        default_factory=list, description="Column metadata for returned data"
    )
    data: JsonSafeRows = Field(default_factory=list, description="Query result rows")
    row_count: RowCount = Field(0, description="Number of rows returned")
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
    summary: str = Field("", description="Human-readable summary of the results")
    performance: PerformanceMetadata | None = Field(
        None, description="Query performance metadata"
    )
    cache_status: CacheStatus | None = Field(
        None, description="Cache hit/miss information"
    )
    applied_filters: list[QueryDatasetFilter] = Field(
        default_factory=list,
        description="Requested filters, including time_range; see filter_status",
    )
    filter_status: list[QueryDatasetFilterStatus] = Field(
        default_factory=list,
        description="Engine status of each applied_filters entry, in order",
    )
    warnings: list[str] = Field(
        default_factory=list, description="Any warnings encountered during execution"
    )


def _parse_json_field(obj: Any, field_name: str) -> dict[str, Any] | None:
    """Parse a field that may be stored as a JSON string into a dict."""
    value = getattr(obj, field_name, None)
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            if isinstance(parsed, dict):
                return parsed
        except (ValueError, TypeError):
            pass
        return None
    return value


def _calculated_expression(column: Any) -> str | None:
    """Return a calculated column's SQL expression, or None for physical columns."""
    expression = getattr(column, "expression", None)
    if isinstance(expression, str) and expression.strip():
        return expression
    return None


def _certification_fields(
    extra: dict[str, Any] | None,
) -> tuple[str | None, str | None]:
    """Extract ``(certified_by, certification_details)`` from parsed ``extra``.

    Datasets carry the certification badge inside ``extra`` as
    ``{"certification": {"certified_by": ..., "details": ...}}`` — there are no
    ``certified_by``/``certification_details`` attributes on ``SqlaTable``
    (see ``CertificationMixin`` and ``DatasetCertifiedFilter``, which matches
    ``SqlaTable.extra`` LIKE '%"certification":%'). The stored key is
    ``details``; it maps to the ``certification_details`` field. Malformed
    values degrade to ``None`` instead of raising.
    """
    certification = extra.get("certification") if isinstance(extra, dict) else None
    if not isinstance(certification, dict):
        return None, None
    certified_by = certification.get("certified_by")
    certification_details = certification.get("details")
    return (
        certified_by if isinstance(certified_by, str) else None,
        certification_details if isinstance(certification_details, str) else None,
    )


def serialize_dataset_object(dataset: Any) -> DatasetInfo | None:
    if not dataset:
        return None

    from superset.mcp_service.utils.url_utils import (
        get_superset_base_url,
        resolvable_url,
    )

    params = getattr(dataset, "params", None)
    if isinstance(params, str):
        try:
            params = json.loads(params)
        except (json.JSONDecodeError, TypeError):
            params = None
    from superset.connectors.sqla.models import _is_calculated_column

    columns = [
        TableColumnInfo(
            column_name=getattr(col, "column_name", None) or "",
            verbose_name=getattr(col, "verbose_name", None),
            type=getattr(col, "type", None),
            is_dttm=getattr(col, "is_dttm", None),
            groupby=getattr(col, "groupby", None),
            filterable=getattr(col, "filterable", None),
            description=getattr(col, "description", None),
            expression=(expression := _calculated_expression(col)),
            is_calculated=expression is not None and _is_calculated_column(col),
        )
        for col in getattr(dataset, "columns", [])
    ]
    metrics = [
        SqlMetricInfo(
            metric_name=getattr(metric, "metric_name", None) or "",
            verbose_name=getattr(metric, "verbose_name", None),
            expression=getattr(metric, "expression", None),
            description=getattr(metric, "description", None),
            d3format=getattr(metric, "d3format", None),
            currency=getattr(metric, "currency", None),
        )
        for metric in getattr(dataset, "metrics", [])
    ]
    extra = _parse_json_field(dataset, "extra")
    certified_by, certification_details = _certification_fields(extra)
    return DatasetInfo(
        id=getattr(dataset, "id", None),
        table_name=getattr(dataset, "table_name", None),
        schema_name=getattr(dataset, "schema", None),
        database_name=getattr(dataset.database, "database_name", None)
        if getattr(dataset, "database", None)
        else None,
        description=getattr(dataset, "description", None),
        certified_by=certified_by,
        certification_details=certification_details,
        changed_on=getattr(dataset, "changed_on", None),
        changed_on_humanized=humanize_timestamp(getattr(dataset, "changed_on", None)),
        created_on=getattr(dataset, "created_on", None),
        created_on_humanized=humanize_timestamp(getattr(dataset, "created_on", None)),
        tags=[
            TagInfo.model_validate(tag, from_attributes=True)
            for tag in getattr(dataset, "tags", [])
        ]
        if getattr(dataset, "tags", None)
        else [],
        editors=[
            info
            for editor in getattr(dataset, "editors", [])
            if (info := serialize_subject_object(editor)) is not None
        ]
        if getattr(dataset, "editors", None)
        else [],
        is_virtual=getattr(dataset, "is_virtual", None),
        database_id=getattr(dataset, "database_id", None),
        uuid=str(getattr(dataset, "uuid", ""))
        if getattr(dataset, "uuid", None)
        else None,
        deleted_at=getattr(dataset, "deleted_at", None),
        schema_perm=getattr(dataset, "schema_perm", None),
        # A trashed dataset has no Explore page.
        url=resolvable_url(
            dataset,
            f"{get_superset_base_url()}/explore/"
            f"?datasource_type=table&datasource_id={getattr(dataset, 'id', None)}"
            if getattr(dataset, "id", None)
            else None,
        ),
        sql=getattr(dataset, "sql", None),
        main_dttm_col=getattr(dataset, "main_dttm_col", None),
        currency_code_column=getattr(dataset, "currency_code_column", None),
        partition_column=getattr(dataset, "partition_column", None),
        partition_mapped_column=getattr(dataset, "partition_mapped_column", None),
        offset=getattr(dataset, "offset", None),
        cache_timeout=getattr(dataset, "cache_timeout", None),
        params=params,
        template_params=_parse_json_field(dataset, "template_params"),
        extra=extra,
        columns=columns,
        metrics=metrics,
        is_favorite=getattr(dataset, "is_favorite", None),
    )
