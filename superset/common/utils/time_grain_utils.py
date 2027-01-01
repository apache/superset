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

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import isodate

from superset.exceptions import QueryObjectValidationError


def _is_duration(value: object) -> bool:
    """Include configured ISO durations, not just the built-in choices."""
    if not isinstance(value, str) or not value.startswith("P"):
        return False
    try:
        isodate.parse_duration(value)
    except (ValueError, OverflowError):
        return False
    return True


def normalize_saved_axes(payload: dict[str, Any], viz_type: object) -> None:
    """Repair conflicting generated pairs only on saved semantic chart replay."""
    source: object = payload.get("datasource")
    if not isinstance(source, dict) or source.get("type") != "semantic_view":
        return
    form: Any = payload.get("form_data") or {}
    queries: Any = payload.get("queries")
    if isinstance(form, dict) and isinstance(queries, list):
        # A subsequent dashboard merge has only the replayed context, not
        # the saved chart that identifies the Box Plot axis exception.
        if viz_type == "box_plot":
            form = payload["form_data"] = {**form, "viz_type": viz_type}
        query: Any
        for query in queries:
            if isinstance(query, dict):
                keep_saved_axis_grain(query, form, viz_type or form.get("viz_type"))


def keep_saved_axis_grain(
    query: dict[str, Any], form: Mapping[str, Any], viz_type: object
) -> bool:
    """Align generated semantic ISO extras with an intentionally grained axis.

    Box Plot builds its own temporal references. Other charts preserve an
    explicit x-axis grain. Never infer either exception on a direct request.
    """
    extras: Any = query.get("extras")
    axis: Any = form.get("x_axis")
    if viz_type != "box_plot" and not isinstance(axis, dict):
        return False
    columns: object = query.get("columns")
    if (
        not isinstance(columns, list)
        or not isinstance(extras, dict)
        or not _is_duration(extras.get("time_grain_sqla"))
    ):
        return False
    column: Any
    for column in columns:
        if (
            isinstance(column, dict)
            and column.get("columnType") == "BASE_AXIS"
            and column.get("isColumnReference") is True
            and _is_duration(column.get("timeGrain"))
            and (
                not query.get("granularity")
                or query["granularity"] == column.get("sqlExpression")
            )
            and (
                viz_type == "box_plot"
                or (
                    axis.get("timeGrain") == column["timeGrain"]
                    and axis.get("sqlExpression") == column.get("sqlExpression")
                )
            )
        ):
            extras["time_grain_sqla"] = column["timeGrain"]
            return True
    return False


def grouping_fields(columns: list[Any]) -> set[str]:
    """Use the physical member, not the display label of a generic axis."""
    name: Any
    return {
        name
        for column in columns
        if isinstance(
            name := column.get("sqlExpression") if isinstance(column, dict) else column,
            str,
        )
    }


def project_grains(extras: dict[str, Any], columns: list[Any]) -> dict[str, Any]:
    """Project a validated grouping onto a derived query without aliasing siblings."""
    result: dict[str, Any] = dict(extras)
    grains: dict[str, str | None] = result.pop("dimension_grains", {})
    selected: set[str] = grouping_fields(columns)
    retained: dict[str, str | None] = {
        key: grain for key, grain in grains.items() if key in selected
    }
    if retained:
        result["dimension_grains"] = retained
    return result


def apply_time_grain_to_base_axis(
    query: dict[str, Any],
    time_grain: str,
) -> None:
    """Propagate a time grain override onto the query's ``BASE_AXIS`` column.

    Charts built on Generic Chart Axes carry their temporal x-axis as an adhoc
    column in ``columns`` whose own ``timeGrain`` drives both the SQL
    ``DATE_TRUNC`` grouping (``SqlaTable.adhoc_column_to_sqla`` reads
    ``col["timeGrain"]``) and the time-comparison join
    (``ExploreMixin.get_time_grain`` prefers ``columns[0]["timeGrain"]`` over
    ``extras``). For those queries ``extras["time_grain_sqla"]`` is never
    consulted, so an override written only there is silently ignored and the
    saved grain keeps winning. Match the ``BASE_AXIS`` gate in
    ``adhoc_column_to_sqla`` regardless of the column's position in the list.
    """
    if time_grain.startswith("calendar:"):
        raise QueryObjectValidationError("Use dimension_grains for a calendar.")
    pinned: dict[str, str | None] = (query.get("extras") or {}).get(
        "dimension_grains", {}
    )
    for column in query.get("columns") or []:
        if isinstance(column, dict) and column.get("columnType") == "BASE_AXIS":
            if column.get("sqlExpression") in pinned:
                continue
            column["timeGrain"] = time_grain
