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
"""Filter values an export receives, checked and scoped per widget.

The shape rule here is the server half of `runtimeFilters` in the canvas page,
pinned to it by a shared case file.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from superset.canvas.data import PlacementDataRequest, RuntimeFilter


def shape_runtime_filter(value: Any) -> dict[str, Any] | None:
    """Return the filter in its sent form, or None when it narrows nothing.

    A `values` list decides the select form, even when empty; otherwise a
    non-empty `timeRange` string decides the time range form.
    """
    if not isinstance(value, dict):
        return None
    column = value.get("column")
    if not isinstance(column, str) or not column:
        return None
    dataset_id = value.get("datasetId")
    semantic_view_id = value.get("semanticViewId")
    # Exactly one source, as the page's `columnFilterSource` requires.
    if _is_id(dataset_id) == _is_id(semantic_view_id):
        return None
    source: dict[str, Any]
    if _is_id(dataset_id):
        source = {"datasetId": dataset_id}
    else:
        source = {"semanticViewId": semantic_view_id}
        version = value.get("semanticSelectionVersion")
        if isinstance(version, str):
            source["semanticSelectionVersion"] = version
    values = value.get("values")
    if isinstance(values, list):
        if not values:
            return None
        return {**source, "column": column, "values": values}
    time_range = value.get("timeRange")
    if isinstance(time_range, str) and time_range:
        return {**source, "column": column, "timeRange": time_range}
    return None


def _is_id(value: Any) -> bool:
    # `type(...) is int` rejects bool, as the page's Number.isInteger does.
    return type(value) is int and value > 0


@dataclass(frozen=True)
class ReachingValue:
    """A runtime filter and the node whose value it came from."""

    source_node_id: str
    runtime_filter: RuntimeFilter


def reaching_values(
    scopes: dict[str, dict[str, list[str]]],
    node_id: str,
    filters: Mapping[str, Any],
    cross_filters: Mapping[str, Any],
) -> list[ReachingValue]:
    """Return the filter values scoped to `node_id`, filters before cross-filters.

    Raises pydantic's ValidationError for a value that has the sent shape but is
    not a valid filter, and for more runtime filters than a placement accepts.
    """
    reaching: list[ReachingValue] = []
    for scope_key, values in (
        ("filterScopes", filters),
        ("crossFilterScopes", cross_filters),
    ):
        for source, targets in scopes.get(scope_key, {}).items():
            if node_id not in targets or source not in values:
                continue
            shaped = shape_runtime_filter(values[source])
            if shaped is not None:
                reaching.append(
                    ReachingValue(source, RuntimeFilter.model_validate(shaped))
                )
    PlacementDataRequest(runtime_filters=[item.runtime_filter for item in reaching])
    return reaching
