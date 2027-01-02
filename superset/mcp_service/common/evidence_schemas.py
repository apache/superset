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

"""Response schemas shared by the MCP data tools to report result evidence."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

FILTER_APPLIED: Literal["applied"] = "applied"
FILTER_REJECTED: Literal["rejected"] = "rejected"
FILTER_UNRESOLVED: Literal["unresolved"] = "unresolved"


class FilterStatus(BaseModel):
    """What the query engine reported for one requested filter.

    ``applied``: the engine reported the filter in the generated query.
    ``rejected``: the engine dropped it (for example, the column is not on the
    datasource or there is no temporal column for a time range).
    ``unresolved``: the engine did not confirm it, or a dataset Jinja template
    consumed it, so the tool cannot verify how it constrained the rows.
    """

    col: str
    op: str
    status: Literal["applied", "rejected", "unresolved"] = Field(...)
    reason: str | None = Field(None, description="Why not applied")


STRICT_FILTERS_DESCRIPTION = (
    "If true, return a FilterNotApplied error instead of rows unless the "
    "engine applied every filter. Use for reporting."
)

TIMEZONE_DESCRIPTION = (
    "Timezone of from_dttm/to_dttm. For naive bounds (naive_time_bounds=true) "
    "this is the server clock relative ranges were resolved on; null when the "
    "result has no bounds or the semantic view provider determines the zone."
)
NAIVE_TIME_BOUNDS_DESCRIPTION = (
    "True when from_dttm/to_dttm carry no UTC offset: they are compared with "
    "column values as wall-clock literals, with no timezone conversion."
    " Null for semantic views."
)
FROM_DTTM_DESCRIPTION = (
    "Resolved inclusive start of the query engine's primary time range; null "
    "when there is no lower bound. See timezone and naive_time_bounds."
)
TO_DTTM_DESCRIPTION = (
    "Resolved exclusive end of the query engine's primary time range; null "
    "when there is no upper bound. Rows at to_dttm are not included."
)


class MetricDefinition(BaseModel):
    """How one requested metric is computed, so a result can be audited."""

    name: str = Field(description="Metric name as requested")
    expression: str | None = Field(
        None,
        description=(
            "Definition of a saved metric: SQL for a dataset, or the provider's "
            "own expression for a semantic view (may not be SQL); null when the "
            "source does not expose it"
        ),
    )
    verbose_name: str | None = Field(None, description="Display name")
    d3format: str | None = Field(None, description="Number format")


METRIC_DEFINITIONS_DESCRIPTION = (
    "Definition of each requested metric, in request order: report these with "
    "the numbers"
)


def metric_definitions(
    metrics: list[object], requested: list[str]
) -> list[MetricDefinition]:
    """Definitions of the requested metrics, from the source's metric objects."""
    by_name = {
        getattr(metric, "metric_name", None): metric
        for metric in metrics
        if isinstance(getattr(metric, "metric_name", None), str)
    }
    definitions: list[MetricDefinition] = []
    for name in requested:
        metric = by_name.get(name)
        if metric is None:
            continue
        expression = getattr(metric, "expression", None)
        verbose_name = getattr(metric, "verbose_name", None)
        d3format = getattr(metric, "d3format", None)
        definitions.append(
            MetricDefinition(
                name=name,
                expression=expression if isinstance(expression, str) else None,
                verbose_name=verbose_name if isinstance(verbose_name, str) else None,
                d3format=d3format if isinstance(d3format, str) else None,
            )
        )
    return definitions
