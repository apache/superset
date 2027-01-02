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

"""Schemas for SQL Lab MCP tools."""

from typing import Any

from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_serializer,
)
from pydantic_core import PydanticCustomError

from superset.mcp_service.utils.serialization import (
    JsonSafeRows,
    OptionalRowCount,
    RowCount,
)


class _SchemaFieldNormalizer(BaseModel):
    """Mixin that renames schema_name → schema in JSON output.

    Pydantic serializes using field names by default, but the MCP/API
    convention uses the alias ``schema``.  Adding this as a base class
    to any response model that carries a ``schema_name`` field with
    ``alias="schema"`` keeps the JSON key consistent.
    """

    @model_serializer(mode="wrap", when_used="json")
    def _normalize_schema_field(self, serializer: Any, _info: Any) -> dict[str, Any]:
        data = serializer(self)
        if "schema_name" in data:
            data["schema"] = data.pop("schema_name")
        return data


class ExecuteSqlRequest(BaseModel):
    """Request schema for executing SQL queries."""

    model_config = ConfigDict(populate_by_name=True)

    database_id: int = Field(
        ..., description="Database connection ID to execute query against"
    )
    sql: str = Field(
        ...,
        description="SQL query to execute (supports Jinja2 {{ var }} template syntax)",
        validation_alias=AliasChoices("sql", "query"),
    )
    schema_name: str | None = Field(
        None, description="Schema to use for query execution", alias="schema"
    )
    catalog: str | None = Field(None, description="Catalog name for query execution")
    limit: int | None = Field(
        default=None,
        description=(
            "Maximum rows returned by the last statement. "
            "Omitted: respects SQL LIMIT. "
            "If set, caps its outer LIMIT at min(SQL LIMIT, "
            "this value), adding a LIMIT if absent. "
            "Never raises stricter SQL limits or changes inner limits. "
            "Explicit limits also obey server SQL_MAX_ROW."
        ),
        ge=1,
        le=10000,
    )
    timeout: int = Field(
        default=30, description="Query timeout in seconds", ge=1, le=300
    )
    template_params: dict[str, Any] | None = Field(
        None, description="Jinja2 template parameters for SQL rendering"
    )
    dry_run: bool = Field(
        default=False,
        description="Return transformed SQL without executing (for debugging)",
    )
    force_refresh: bool = Field(
        default=False,
        description=(
            "Bypass cache and re-execute query. "
            "IMPORTANT: Only set to true when the user EXPLICITLY requests "
            "fresh/updated data (e.g., 'refresh', 'get latest', 're-run'). "
            "Default to false to reduce database load."
        ),
    )

    @field_validator("sql")
    @classmethod
    def sql_not_empty(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("SQL query cannot be empty")
        return v.strip()


class ColumnInfo(BaseModel):
    """Column metadata information."""

    name: str = Field(..., description="Column name")
    type: str = Field(..., description="Column data type")
    is_nullable: bool | None = Field(None, description="Whether column allows NULL")

    @field_validator("is_nullable", mode="before")
    @classmethod
    def coerce_is_nullable(cls, v: Any) -> bool | None:
        """Coerce non-boolean values (e.g. Athena's 'UNKNOWN') to None."""
        if v is None or isinstance(v, bool):
            return v
        if isinstance(v, (int, float)):
            if v == 1:
                return True
            if v == 0:
                return False
            return None
        if isinstance(v, str):
            lowered = v.strip().lower()
            if lowered in ("true", "1", "yes"):
                return True
            if lowered in ("false", "0", "no"):
                return False
            return None
        return None


class StatementData(BaseModel):
    """Row data and column metadata for a single SQL statement."""

    rows: JsonSafeRows = Field(..., description="Result rows as list of dictionaries")
    columns: list[ColumnInfo] = Field(..., description="Column metadata information")


class StatementInfo(BaseModel):
    """Information about a single SQL statement execution."""

    original_sql: str = Field(..., description="Original SQL as submitted")
    executed_sql: str | None = Field(
        None,
        description=(
            "SQL after transformations (RLS, mutations, limits). "
            "Null when identical to original_sql; use original_sql in that case."
        ),
    )
    row_count: RowCount = Field(..., description="Number of rows returned/affected")
    truncated: bool | None = Field(
        False,
        description=(
            "True: rows were omitted by the limit or fetch cap. Null: the "
            "result filled a server row cap that left no room to check for more"
        ),
    )
    execution_time_ms: float | None = Field(
        None, description="Statement execution time in milliseconds"
    )
    data: StatementData | None = Field(
        None,
        description=(
            "Row data and column metadata for this statement. "
            "Present for earlier data-bearing statements (e.g., SELECT). "
            "Null for the last data-bearing statement, whose rows/columns "
            "are returned only at the top level, and for statements "
            "without data (e.g., SET, UPDATE)."
        ),
    )


class ExecuteSqlResponse(BaseModel):
    """Response schema for SQL execution results."""

    success: bool = Field(..., description="Whether query executed successfully")
    query_id: int | None = Field(
        None,
        description=(
            "Query history ID of this run; null for dry runs, errors before "
            "a run is recorded, or when cache-hit history could not be recorded"
        ),
    )
    rows: JsonSafeRows | None = Field(
        None,
        description=(
            "Last data-bearing statement's result rows as list of dictionaries. "
            "Earlier results are in statements[].data.rows."
        ),
    )
    columns: list[ColumnInfo] | None = Field(
        None,
        description=(
            "Last data-bearing statement's column metadata. "
            "Earlier metadata is in statements[].data.columns."
        ),
    )
    row_count: OptionalRowCount = Field(None, description="Number of rows returned")
    row_limit: int | None = Field(
        None, description="Row limit the last statement ran with, after SQL_MAX_ROW"
    )
    truncated: bool | None = Field(
        None,
        description=(
            "True: a statement returned fewer rows than matched. False: every "
            "matching row is returned. Null: unknown (a server row cap left no "
            "room to check)."
        ),
    )
    affected_rows: OptionalRowCount = Field(
        None, description="Number of rows affected (for DML queries)"
    )
    execution_time: float | None = Field(
        None, description="Query execution time in seconds"
    )
    error: str | None = Field(None, description="Error message if query failed")
    error_type: str | None = Field(None, description="Type of error if failed")
    statements: list[StatementInfo] | None = Field(
        None,
        description=(
            "Execution metadata for every statement, including single-statement "
            "queries. Data is included only for earlier data-bearing statements; "
            "the last data-bearing result is at the top level."
        ),
    )
    result_statement_index: int | None = Field(
        None,
        description="Zero-based index of the statement owning top-level rows/columns.",
    )
    multi_statement_warning: str | None = Field(
        None,
        description=(
            "Warning when multiple data-bearing statements were executed. "
            "The top-level rows/columns contain only the last "
            "data-bearing statement's results. "
            "Earlier results are in statements[].data; the last data-bearing "
            "statement's data is null to avoid duplicating the top-level result."
        ),
    )
    rewritten_sql: str | None = Field(
        None,
        description=(
            "Rendered ROUND retry SQL before RLS/limits. Saving freezes template "
            "values; apply the cast to the original template to keep it dynamic."
        ),
    )
    sql_rewrite_warning: str | None = Field(
        None, description="Explanation when a failed query was retried with a cast"
    )
    template_warning: str | None = Field(
        None,
        description=(
            "Warning when template_params was supplied but Jinja2 rendering "
            "is disabled on this Superset instance. The query was executed "
            "with literal '{{ var }}' placeholders unrendered."
        ),
    )


class SaveSqlQueryRequest(BaseModel):
    """Request schema for saving a SQL query."""

    model_config = ConfigDict(populate_by_name=True)

    database_id: int = Field(
        ..., description="Database connection ID the query runs against"
    )
    label: str = Field(
        ...,
        description="Name for the saved query (shown in Saved Queries list)",
        min_length=1,
        max_length=256,
    )
    sql: str = Field(
        ...,
        description="SQL query text to save",
    )
    schema_name: str | None = Field(
        None,
        description="Schema the query targets",
        alias="schema",
    )
    catalog: str | None = Field(None, description="Catalog name (if applicable)")
    description: str | None = Field(
        None, description="Optional description of the query"
    )

    @field_validator("sql")
    @classmethod
    def sql_not_empty(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("SQL query cannot be empty")
        return v.strip()

    @field_validator("label", mode="before")
    @classmethod
    def label_not_empty(cls, v: object) -> object:
        """Trim labels and reject blanks before checking their length."""
        if isinstance(v, (bytes, bytearray)):
            v = v.decode()
        if not isinstance(v, str):
            return v
        if not v.strip():
            raise PydanticCustomError("empty_text", "Label cannot be empty")
        return v.strip()


class SaveSqlQueryResponse(_SchemaFieldNormalizer):
    """Response schema for a saved SQL query."""

    model_config = ConfigDict(populate_by_name=True)

    id: int = Field(..., description="Saved query ID")
    label: str = Field(..., description="Query name")
    sql: str = Field(..., description="SQL query text")
    database_id: int = Field(..., description="Database ID")
    schema_name: str | None = Field(None, description="Schema name", alias="schema")
    catalog: str | None = Field(None, description="Catalog name (if applicable)")
    description: str | None = Field(None, description="Query description")
    url: str = Field(
        ...,
        description=(
            "URL to open this saved query in SQL Lab (e.g., /sqllab?savedQueryId=42)"
        ),
    )


class OpenSqlLabRequest(BaseModel):
    """Request schema for opening SQL Lab with context."""

    model_config = ConfigDict(populate_by_name=True)

    database_connection_id: int = Field(
        ...,
        description="Database connection ID to use in SQL Lab",
        validation_alias=AliasChoices("database_connection_id", "database_id"),
    )
    schema_name: str | None = Field(
        None, description="Default schema to select in SQL Lab", alias="schema"
    )
    dataset_in_context: str | None = Field(
        None, description="Dataset name/table to provide as context"
    )
    sql: str | None = Field(
        None,
        description="SQL to pre-populate in the editor",
        validation_alias=AliasChoices("sql", "query"),
    )
    title: str | None = Field(
        None,
        description=(
            "Title for the SQL Lab tab. Generate a succinct, descriptive label "
            "(roughly 3-6 words) from the conversation context or the query "
            "intent — e.g. 'Top customers by revenue Q3' — instead of leaving "
            "the tab untitled. Avoid generic names like 'Untitled Query'."
        ),
        max_length=256,
    )

    @field_validator("title", mode="before")
    @classmethod
    def title_strip_or_none(cls, v: object) -> object:
        """Normalize tab titles before enforcing the persisted length cap."""
        if isinstance(v, (bytes, bytearray)):
            v = v.decode()
        # Whitespace-only would render as a blank tab label; fall back to
        # SQL Lab's default "Untitled Query N" naming instead.
        if not isinstance(v, str):
            return v
        stripped = v.strip()
        return stripped or None


class SqlLabResponse(_SchemaFieldNormalizer):
    """Response schema for SQL Lab URL generation."""

    model_config = ConfigDict(populate_by_name=True)

    url: str = Field(..., description="URL to open SQL Lab with context")
    database_id: int = Field(..., description="Database ID used")
    schema_name: str | None = Field(None, description="Schema selected", alias="schema")
    title: str | None = Field(None, description="Query title")
    error: str | None = Field(None, description="Error message if failed")
