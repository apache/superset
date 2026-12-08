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
adds runtime filters, which narrow the binding's own dataset. The canvas page,
MCP tools and anything else reading a placement therefore run the same query.
This stands in for SIP-231's ``build_queries`` until widgets declare their own.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
    ValidationError,
)
from superset_core.canvas import StoredWidget, WidgetResolver

from superset.exceptions import QueryObjectValidationError
from superset.widgets.controls import (
    ColumnFilter,
    FilterScalar,
    parse_binding_filters,
    parse_time_range,
)

# The query object spells equality differently from the binding.
QUERY_OPERATOR = {"=": "=="}


class RuntimeFilter(BaseModel):
    """A filter value reaching the placement, as the canvas filter bus has it:
    the values a ``filter.select`` picked, or the range a ``filter.time_range``
    picked."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    dataset_id: int = Field(alias="datasetId")
    column: str = Field(min_length=1)
    values: list[FilterScalar] = Field(default_factory=list, max_length=10_000)
    time_range: str | None = Field(
        default=None, alias="timeRange", min_length=1, max_length=255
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
        return self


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


@dataclass(frozen=True)
class ResolvedPlacement:
    binding: dict[str, Any]
    # The node's ``widgetId`` as stored, ``None`` for an inline widget.
    widget_id: str | None
    # The stored entity, when the node holds one.
    widget: StoredWidget | None


def resolve_placement(
    definition: dict[str, Any], placement_id: str, resolver: WidgetResolver
) -> ResolvedPlacement:
    """
    Find a placement's ``dataBinding``, from its widget entity when the node
    holds one and from the node's own props otherwise.
    """
    # Imported here: superset.commands.* imports this module.
    from superset.commands.canvas.exceptions import (
        CanvasPlacementNotFoundError,
        CanvasPlacementUnboundError,
    )

    node = definition["nodes"].get(placement_id)
    if node is None:
        raise CanvasPlacementNotFoundError()
    props = node.get("props") or {}
    widget_id = node.get("widgetId") or None
    widget: StoredWidget | None = None
    if widget_id:
        widget = resolver.widgets({widget_id}).get(widget_id)
        props = widget.props if widget is not None else {}
    binding = props.get("dataBinding")
    if not isinstance(binding, dict) or not isinstance(binding.get("datasetId"), int):
        raise CanvasPlacementUnboundError()
    return ResolvedPlacement(binding, widget_id, widget)


def binding_dataset_id(props: dict[str, Any]) -> int | None:
    binding = props.get("dataBinding")
    if not isinstance(binding, dict):
        return None
    dataset_id = binding.get("datasetId")
    return dataset_id if isinstance(dataset_id, int) and dataset_id > 0 else None


def query_context_payload(
    binding: dict[str, Any],
    runtime_filters: list[RuntimeFilter] | None = None,
) -> dict[str, Any]:
    """A chart data query context for ``binding``, narrowed by the runtime
    filters on the binding's dataset."""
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
    for runtime in runtime_filters or []:
        if runtime.dataset_id != binding["datasetId"]:
            continue
        if runtime.time_range is not None:
            filters.append(
                {
                    "col": runtime.column,
                    "op": "TEMPORAL_RANGE",
                    "val": runtime.time_range,
                }
            )
        elif runtime.values:
            filters.append({"col": runtime.column, "op": "IN", "val": runtime.values})

    def label(metric: Any) -> Any:
        return metric.get("label") if isinstance(metric, dict) else metric

    orderby = [
        [
            next((m for m in metrics if label(m) == key["field"]), key["field"]),
            not key.get("descending", False),
        ]
        for key in binding.get("orderBy") or []
    ]
    return {
        "datasource": {"id": binding["datasetId"], "type": "table"},
        "queries": [
            {
                "columns": [d for d in binding.get("dimensions") or [] if d],
                "metrics": metrics,
                "filters": filters,
                "extras": {
                    key: " AND ".join(clauses)
                    for key, clauses in (("where", where), ("having", having))
                    if clauses
                },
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


def run_binding(
    binding: dict[str, Any],
    runtime_filters: list[RuntimeFilter] | None = None,
) -> PlacementData:
    """
    Run a binding's query as the caller, through the chart data pipeline:
    dataset access, row level security and caching apply as for any chart.

    Raises what ``ChartDataCommand`` raises: ``SupersetSecurityException``
    without dataset access, ``DatasourceNotFound``, ``QueryObjectValidationError``
    or ``ChartDataQueryFailedError``.
    """
    from superset.charts.schemas import ChartDataQueryContextSchema
    from superset.commands.chart.data.get_data_command import ChartDataCommand

    payload = query_context_payload(binding, runtime_filters)
    query_context = ChartDataQueryContextSchema().load(payload)
    command = ChartDataCommand(query_context)
    command.validate()
    # The pipeline runs a time range on any column: on a text column it
    # compares as text and quietly matches nothing.
    temporal = getattr(query_context.datasource, "dttm_cols", None)
    if temporal is not None and (
        not_temporal := sorted(
            {
                str(query_filter["col"])
                for query_filter in payload["queries"][0]["filters"]
                if query_filter["op"] == "TEMPORAL_RANGE"
                and query_filter["col"] not in temporal
            }
        )
    ):
        raise QueryObjectValidationError(
            "A time range filters on "
            + ", ".join(not_temporal)
            + ", which is not a temporal column of the dataset"
        )
    result = command.run()["queries"][0]
    # The query pipeline drops a filter on a column the dataset doesn't have
    # and reports it; the rows would otherwise pass for filtered ones.
    if rejected := [
        str(rejected["column"]) for rejected in result.get("rejected_filters") or []
    ]:
        raise QueryObjectValidationError(
            "The dataset has no column "
            + ", ".join(sorted(set(rejected)))
            + ", which the chart filters on"
        )
    return PlacementData(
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
