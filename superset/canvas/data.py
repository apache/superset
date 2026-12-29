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
A placement's data, queried on the server from its stored ``dataBinding``.

The binding always comes from the canvas (or draft) definition; a caller only
adds runtime filters, which narrow the binding's own source: a dataset, or a
semantic view. The canvas page, MCP tools and anything else reading a
placement therefore run the same query.
This stands in for SIP-231's ``build_queries`` until widgets declare their own.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, NamedTuple

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
    ValidationError,
)

from superset.canvas.field_metadata import bound_field_metadata, FieldMetadata
from superset.exceptions import QueryObjectValidationError
from superset.widgets.controls import (
    ColumnFilter,
    FilterScalar,
    parse_binding_filters,
    parse_time_range,
)

# The query object spells equality differently from the binding.
QUERY_OPERATOR = {"=": "=="}


TABLE = "table"
SEMANTIC_VIEW = "semantic_view"


class Source(NamedTuple):
    """A binding's or filter's source, as the chart data pipeline names it."""

    type: str
    id: int

    @property
    def noun(self) -> str:
        return "semantic view" if self.type == SEMANTIC_VIEW else "dataset"

    @property
    def label(self) -> str:
        return f"{self.noun} {self.id}"


SOURCE_KEYS = {"datasetId": TABLE, "semanticViewId": SEMANTIC_VIEW}


def source_of(value: Any) -> Source | None:
    """The source ``value`` (a binding or a filter's props) names, if one."""
    if not isinstance(value, dict):
        return None
    for key, source_type in SOURCE_KEYS.items():
        source_id = value.get(key)
        if type(source_id) is int and source_id > 0:
            return Source(source_type, source_id)
    return None


class RuntimeFilter(BaseModel):
    """A filter value reaching the placement, as the canvas filter bus has it:
    the values a ``filter.select`` picked, or the range a ``filter.time_range``
    picked."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    dataset_id: int | None = Field(default=None, alias="datasetId")
    semantic_view_id: int | None = Field(default=None, alias="semanticViewId")
    column: str = Field(min_length=1)
    values: list[FilterScalar] = Field(default_factory=list, max_length=10_000)
    time_range: str | None = Field(
        default=None, alias="timeRange", min_length=1, max_length=255
    )
    semantic_selection_version: str | None = Field(
        default=None,
        alias="semanticSelectionVersion",
        max_length=255,
        description=(
            "For a semantic view, the selection version the filter's column was "
            "picked under; a versioned view refuses a filter without its current one."
        ),
    )
    exclude: bool = Field(
        default=False,
        description="Keep the rows whose value is not one of values.",
    )

    @field_validator("time_range")
    @classmethod
    def _resolvable_time_range(cls, value: str | None) -> str | None:
        return parse_time_range(value) if value is not None else value

    @model_validator(mode="after")
    def _values_or_time_range(self) -> RuntimeFilter:
        # Refused rather than read as "no filter": a misspelt key would
        # otherwise show unfiltered data under a filtered title.
        if self.time_range is None and "values" not in self.model_fields_set:
            raise ValueError("A filter takes values or a timeRange")
        if self.values and self.time_range is not None:
            raise ValueError("A filter takes either values or a timeRange, not both")
        # A range is always kept: there is no "outside this range" filter.
        if self.exclude and self.time_range is not None:
            raise ValueError("A timeRange filter cannot exclude")
        return self

    @model_validator(mode="after")
    def _one_source(self) -> RuntimeFilter:
        if (self.dataset_id is None) == (self.semantic_view_id is None):
            raise ValueError(
                "A filter takes exactly one of datasetId or semanticViewId"
            )
        return self

    @property
    def source(self) -> Source:
        if self.semantic_view_id is not None:
            return Source(SEMANTIC_VIEW, self.semantic_view_id)
        return Source(TABLE, self.dataset_id or 0)


class PlacementDataRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    runtime_filters: list[RuntimeFilter] = Field(default_factory=list, max_length=100)


@dataclass(frozen=True)
class PlacementData:
    rows: list[dict[str, Any]]
    # The query that produced the rows, as the datasource ran it.
    query: str | None
    language: str | None
    # Each column's ``GenericDataType``, by name: rows carry temporal values as
    # epoch milliseconds, which only the type tells apart from a number.
    coltypes: dict[str, int] = field(default_factory=dict)
    fields: dict[str, FieldMetadata] = field(default_factory=dict)


def _query_filter(runtime: RuntimeFilter) -> dict[str, Any]:
    if runtime.time_range is not None:
        return {
            "col": runtime.column,
            "op": "TEMPORAL_RANGE",
            "val": runtime.time_range,
        }
    op = "NOT IN" if runtime.exclude else "IN"
    return {"col": runtime.column, "op": op, "val": runtime.values}


def query_context_payload(
    binding: dict[str, Any],
    runtime_filters: list[RuntimeFilter] | None = None,
) -> dict[str, Any]:
    """A chart data query context for ``binding``, narrowed by the runtime
    filters on the binding's own source."""
    source = source_of(binding)
    if source is None:
        raise QueryObjectValidationError(
            "The chart has no datasetId or semanticViewId to query"
        )
    metrics = [m for m in binding.get("metrics") or [] if m not in (None, "")]
    filters: list[dict[str, Any]] = []
    where: list[str] = []
    having: list[str] = []
    # A filter the binding's schema doesn't accept is refused, never skipped:
    # skipping it would show unfiltered data under a filtered title.
    try:
        fixed = parse_binding_filters(binding.get("filters") or [])
    except ValidationError as ex:
        raise QueryObjectValidationError(_filter_error(ex)) from ex
    for fixed_filter in fixed:
        if isinstance(fixed_filter, ColumnFilter):
            filters.append(
                {
                    "col": fixed_filter.column,
                    "op": QUERY_OPERATOR.get(fixed_filter.op, fixed_filter.op),
                    "val": fixed_filter.value,
                }
            )
        else:
            clauses = having if fixed_filter.clause == "HAVING" else where
            clauses.append(f"({fixed_filter.sql})")
    filters.extend(
        _query_filter(runtime)
        for runtime in runtime_filters or []
        if runtime.source == source and (runtime.time_range or runtime.values)
    )

    def label(metric: Any) -> Any:
        return metric.get("label") if isinstance(metric, dict) else metric

    columns: list[Any] = [d for d in binding.get("dimensions") or [] if d]
    if (grain := binding.get("timeGrain")) and columns:
        # The x-axis column as Explore sends it, so the dataset truncates it
        # to the grain and the row keeps the column's name.
        columns[0] = {
            "columnType": "BASE_AXIS",
            "expressionType": "SQL",
            "sqlExpression": columns[0],
            "label": columns[0],
            "isColumnReference": True,
            "timeGrain": grain,
        }
        # A trend reads in period order; the database keeps none.
        binding = {
            **binding,
            "orderBy": binding.get("orderBy") or [{"field": columns[0]["label"]}],
        }
    orderby = [
        [
            next((m for m in metrics if label(m) == key["field"]), key["field"]),
            not key.get("descending", False),
        ]
        for key in binding.get("orderBy") or []
    ]
    extras: dict[str, str] = {
        key: " AND ".join(clauses)
        for key, clauses in (("where", where), ("having", having))
        if clauses
    }
    if source.type == SEMANTIC_VIEW and (
        version := binding.get("semanticSelectionVersion")
    ):
        extras["semantic_selection_version"] = version
    return {
        "datasource": {"id": source.id, "type": source.type},
        "queries": [
            {
                "columns": columns,
                "metrics": metrics,
                "filters": filters,
                "extras": extras,
                "orderby": orderby,
                "row_limit": binding.get("rowLimit") or 1000,
            }
        ],
        "result_format": "json",
        "result_type": "full",
    }


def _filter_error(ex: ValidationError) -> str:
    first = ex.errors()[0]
    loc = first["loc"]
    if not loc or not isinstance(loc[0], int):
        return f"The chart's filters are not valid: {first['msg']}"
    field_path = ".".join(str(part) for part in loc[1:])
    where = f"filter {loc[0]}" + (f" ({field_path})" if field_path else "")
    return f"The chart's {where} is not valid: {first['msg']}"


def temporal_columns(datasource: Any) -> set[str]:
    """The names of the source's temporal columns: a dataset's ``dttm_cols``,
    or the typed dimensions of a semantic view, which has none."""
    if (temporal := getattr(datasource, "dttm_cols", None)) is not None:
        return {str(name) for name in temporal}
    return {
        str(column.column_name)
        for column in getattr(datasource, "columns", None) or []
        if getattr(column, "is_dttm", False)
    }


VIEW_PROVIDER_MISSING = (
    "This widget's semantic view uses a provider that is not installed here."
)
VIEW_VERSION_CHANGED = (
    "This widget's semantic view changed; an editor has to update the widget."
)
FILTER_VERSION_CHANGED = (
    "A filter's semantic view changed; an editor has to update the filter."
)
FILTER_VERSION_MISSING = (
    "A filter on this widget's semantic view doesn't say which selection "
    "version its column was picked under."
)


def _check_view_provider(datasource: Any) -> None:
    # pylint: disable=import-outside-toplevel
    from superset.semantic_layers.registry import registry

    layer = getattr(datasource, "semantic_layer", None)
    if layer is not None and layer.type not in registry:
        raise QueryObjectValidationError(VIEW_PROVIDER_MISSING)


def _check_view_provider_before_load(view_id: int) -> None:
    """
    Refuse a view whose provider is gone before the query context is built:
    building it reads the view's columns from the provider, which fails with
    nothing a viewer can act on. Access is checked first, so the refusal
    tells nothing about a view the caller can't read; where that check needs
    the completed query context, the provider is checked after it.
    """
    # pylint: disable=import-outside-toplevel
    from superset.common.query_context_factory import (
        authorize_semantic_view_before_metadata,
    )
    from superset.daos.datasource import DatasourceDAO
    from superset.utils.core import DatasourceType

    view = DatasourceDAO.get_datasource(DatasourceType.SEMANTIC_VIEW, view_id)
    if authorize_semantic_view_before_metadata(view):
        _check_view_provider(view)


def _check_semantic_view(
    datasource: Any,
    payload: dict[str, Any],
    applied_filters: list[RuntimeFilter],
) -> None:
    """
    Refuse, in plain words, what the pipeline would refuse with instructions
    for Explore and the API, which a canvas viewer can't act on: a view whose
    provider is gone, or whose members were selected under an older version.

    A filter applied to the view is held to the same version: the pipeline checks
    only the binding's, so a filter picked under an older one would apply
    its column to whatever member now carries that name.
    """
    _check_view_provider(datasource)
    implementation = getattr(datasource, "implementation", None)
    current = getattr(implementation, "selection_identity_version", None)
    if current is None:
        return
    given = payload["queries"][0]["extras"].get("semantic_selection_version")
    if given != current:
        raise QueryObjectValidationError(VIEW_VERSION_CHANGED)
    for runtime in applied_filters:
        if runtime.semantic_selection_version is None:
            raise QueryObjectValidationError(FILTER_VERSION_MISSING)
        if runtime.semantic_selection_version != current:
            raise QueryObjectValidationError(FILTER_VERSION_CHANGED)


def run_binding(
    binding: dict[str, Any],
    runtime_filters: list[RuntimeFilter] | None = None,
) -> PlacementData:
    """
    Run a binding's query as the caller, through the chart data pipeline:
    source access, row level security and caching apply as for any chart.

    Raises what ``ChartDataCommand`` raises: ``SupersetSecurityException``
    without source access, ``DatasourceNotFound``, ``QueryObjectValidationError``
    or ``ChartDataQueryFailedError``.
    """
    from superset import security_manager
    from superset.charts.schemas import ChartDataQueryContextSchema
    from superset.commands.chart.data.get_data_command import ChartDataCommand
    from superset.common.query_context_factory import QueryContextFactory

    payload = query_context_payload(binding, runtime_filters)
    schema = ChartDataQueryContextSchema()
    # Refuse a semantic view before its provider is asked for metadata, as
    # the chart data API does.
    schema.query_context_factory = QueryContextFactory(
        authorize_semantic_before_metadata=True
    )
    source = source_of(binding)
    if source is not None and source.type == SEMANTIC_VIEW:
        _check_view_provider_before_load(source.id)
    query_context = schema.load(payload)
    command = ChartDataCommand(query_context)
    if source is not None and source.type == SEMANTIC_VIEW:
        # Access before the version, even where the early check was skipped,
        # and the version before validate(), which refuses a stale one with
        # instructions for Explore and the API.
        security_manager.raise_for_access(query_context=query_context)
        _check_semantic_view(
            query_context.datasource,
            payload,
            [
                runtime
                for runtime in runtime_filters or []
                if runtime.source == source and (runtime.time_range or runtime.values)
            ],
        )
    command.validate()
    noun = source.noun if source is not None else "dataset"
    # The pipeline runs a time range on any column: on a text column it
    # compares as text and quietly matches nothing. A semantic view's columns
    # come from its provider, so they are read only when a range needs them.
    ranged = {
        str(query_filter["col"])
        for query_filter in payload["queries"][0]["filters"]
        if query_filter["op"] == "TEMPORAL_RANGE"
    }
    if ranged and (
        not_temporal := sorted(ranged - temporal_columns(query_context.datasource))
    ):
        raise QueryObjectValidationError(
            "A time range filters on "
            + ", ".join(not_temporal)
            + f", which is not a temporal column of the {noun}"
        )
    # A grain on a text column would truncate nothing, or fail in the database.
    grained = [
        column["label"]
        for column in payload["queries"][0]["columns"]
        if isinstance(column, dict) and column.get("timeGrain")
    ]
    if grained and (
        not_grainable := sorted(
            set(grained) - temporal_columns(query_context.datasource)
        )
    ):
        raise QueryObjectValidationError(
            "A time grain groups "
            + ", ".join(not_grainable)
            + f", which is not a temporal column of the {noun}"
        )
    # A grain the database has no expression for fails while building the SQL.
    engine_spec = getattr(query_context.datasource, "db_engine_spec", None)
    if (
        grained
        and engine_spec is not None
        and (grain := binding.get("timeGrain"))
        not in engine_spec.get_time_grain_expressions()
    ):
        raise QueryObjectValidationError(
            f"The dataset's database has no {grain} time grain"
        )
    result = command.run()["queries"][0]
    # The query pipeline drops a filter on a column the source doesn't have
    # and reports it; the rows would otherwise pass for filtered ones.
    if rejected := [
        str(rejected["column"]) for rejected in result.get("rejected_filters") or []
    ]:
        raise QueryObjectValidationError(
            f"The {noun} has no column "
            + ", ".join(sorted(set(rejected)))
            + ", which the chart filters on"
        )
    return PlacementData(
        fields=bound_field_metadata(
            query_context.datasource, binding, result.get("colnames") or []
        ),
        rows=result.get("data") or [],
        query=result.get("query") or None,
        language=getattr(query_context.datasource, "query_language", None),
        coltypes={
            name: int(coltype)
            for name, coltype in zip(
                result.get("colnames") or [],
                result.get("coltypes") or [],
                strict=False,
            )
        },
    )
