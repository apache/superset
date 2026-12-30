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

"""Narrow native metric replacement, shared by chart update and duplication."""

from collections import Counter
from copy import deepcopy
from dataclasses import dataclass
from typing import Any, cast, TYPE_CHECKING

from superset.common.form_data_query_context import (
    build_query_objects_from_form_data,
    FORM_DATA_QUERY_FIELD_ALIASES,
    retain_mixed_timeseries_secondary_form_data,
)
from superset.mcp_service.chart.chart_utils import (
    _same_native_metric,
    create_metric_object,
)
from superset.mcp_service.chart.registry import plugin_for_viz_type
from superset.mcp_service.chart.schemas import MetricReplacement
from superset.mcp_service.utils.tool_errors import MCPValidationError
from superset.superset_typing import AdhocMetric
from superset.utils import json
from superset.utils.core import get_metric_name

if TYPE_CHECKING:
    from superset.mcp_service.chart.plugin import ChartTypePlugin


@dataclass(frozen=True)
class MetricSlot:
    """An active scalar or list position in one effective query."""

    key: str
    index: int | None
    metric: Any
    path: tuple[str, ...] = ()


def metric_slots(form_data: dict[str, Any]) -> list[MetricSlot]:
    """Use registered query builders to select active roles from the shared aliases.

    Unique probe names prevent query extraction's label deduplication from hiding
    ambiguous slots. Probes never leave this function or touch a datasource.
    Extra roles are the existing table percentage and Gantt tooltip controls.
    """
    viz_type: str = str(form_data.get("viz_type") or "")
    plugin: ChartTypePlugin | None = plugin_for_viz_type(viz_type)
    if plugin is None:
        raise MCPValidationError(
            "replace_metrics requires a registered owning chart plugin"
        )
    roles: set[str] = {
        key for key, role in FORM_DATA_QUERY_FIELD_ALIASES.items() if role == "metrics"
    }
    roles.update(("metrics", "percent_metrics", "tooltip_metrics"))
    probe: dict[str, Any] = deepcopy(form_data)
    slots: dict[str, MetricSlot] = {}
    for key in sorted(roles):
        value: Any = form_data.get(key)
        if value is None:
            continue
        values: list[Any] = value if isinstance(value, list) else [value]
        names: list[str] = []
        for index, metric in enumerate(values):
            name: str = f"__mcp_metric_slot_{len(slots)}__"
            slots[name] = MetricSlot(
                key, index if isinstance(value, list) else None, metric
            )
            names.append(name)
        probe[key] = names if isinstance(value, list) else names[0]
    for path in plugin.nested_metric_paths(form_data):
        parent: dict[str, Any] = probe
        for part in path[:-1]:
            parent = parent[part]
        name = f"__mcp_metric_slot_{len(slots)}__"
        slots[name] = MetricSlot(path[0], None, parent[path[-1]], path)
        parent[path[-1]] = name
    queries: list[dict[str, Any]] | None = plugin.build_query_dicts(
        probe, viz_type=viz_type, engine="", row_limit=None, order_desc=None
    )
    if queries is None:
        queries = build_query_objects_from_form_data(probe)
    active: set[str] = {
        get_metric_name(metric)
        for query in queries
        for metric in query.get("metrics") or []
    }
    return [slot for name, slot in slots.items() if name in active]


def _query_states(form_data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Freeze original effective A/B roles, respecting explicit falsey B controls."""
    states: dict[str, dict[str, Any]] = {"A": deepcopy(form_data)}
    if form_data.get("viz_type") == "mixed_timeseries":
        states["B"] = retain_mixed_timeseries_secondary_form_data(deepcopy(form_data))
        # Each side uses the timeseries builder; do not fan out a second time.
        for state in states.values():
            state["viz_type"] = "echarts_timeseries_line"
    return states


def _setting_references(value: Any) -> set[str]:
    """Read native metric/order values without scanning SQL or arbitrary objects."""
    if isinstance(value, str):
        if value.startswith("["):
            try:
                return _setting_references(json.loads(value))
            except ValueError:
                pass
        return {value}
    if isinstance(value, dict):
        try:
            return {get_metric_name(cast(AdhocMetric, value))}
        except ValueError:
            return set()
    if isinstance(value, list):
        return set().union(*(_setting_references(entry) for entry in value))
    return set()


def _reference_warnings(
    state: dict[str, Any], old: str, suffix: str, original: dict[str, Any]
) -> list[str]:
    """Name retained ranking, sorting and formatting references; never rewrite them."""

    def source_path(key: str) -> str:
        """Identify an actual saved control, including inherited Query B state."""
        return (
            key + suffix
            if not suffix or key + suffix in original
            else key + " (inherited by Query B)"
        )

    paths: list[str] = []
    for key in (
        "orderby",
        "order_by_cols",
        "series_limit_metric",
        "timeseries_limit_metric",
        "x_axis_sort",
    ):
        if old in _setting_references(state.get(key)):
            paths.append(source_path(key))
    if old in (state.get("column_config") or {}):
        paths.append(f"{source_path('column_config')}.{old}")
    for index, rule in enumerate(state.get("conditional_formatting") or []):
        if isinstance(rule, dict) and any(
            rule.get(key) == old for key in ("column", "metric")
        ):
            paths.append(f"{source_path('conditional_formatting')}[{index}]")
    return [
        f"{path} still references {old}; review it with a full config or in Explore."
        for path in paths
    ]


def replace_native_metrics(  # noqa: C901
    form_data: dict[str, Any], replacements: list[MetricReplacement]
) -> tuple[dict[str, Any], list[str]]:
    """Apply simultaneous exact swaps, rejecting ambiguity and new label collisions."""
    plugin: ChartTypePlugin | None = plugin_for_viz_type(form_data.get("viz_type"))
    if plugin is None:
        raise MCPValidationError(
            "replace_metrics requires a registered owning chart plugin"
        )
    states: dict[str, dict[str, Any]] = _query_states(form_data)
    slots: dict[str, list[MetricSlot]] = {
        query: metric_slots(state) for query, state in states.items()
    }
    if not any(slots.values()):
        raise MCPValidationError(
            "This chart has no active metric roles for replace_metrics"
        )
    selected: dict[tuple[str, str, int | None], tuple[MetricSlot, Any]] = {}
    for replacement in replacements:
        if replacement.query is not None and replacement.query not in states:
            raise MCPValidationError("Query B is only supported for Mixed charts")
        matches: list[tuple[str, MetricSlot]] = [
            (query, slot)
            for query, query_slots in slots.items()
            if replacement.query is None or replacement.query == query
            for slot in query_slots
            if get_metric_name(slot.metric) == replacement.old
        ]
        if len(matches) != 1:
            query_disambiguates: bool = len(matches) > 1 and len(
                {query for query, _ in matches}
            ) == len(matches)
            guidance: str = (
                "specify query A/B to select one query."
                if query_disambiguates
                else "use an exact name; use a full config to edit ambiguous "
                "roles within one query."
            )
            raise MCPValidationError(
                f"Metric {replacement.old!r} matched {len(matches)} active slots; "
                + guidance
            )
        query: str
        slot: MetricSlot
        query, slot = matches[0]
        identity: tuple[str, str, int | None] = (query, slot.key, slot.index)
        if identity in selected:
            raise MCPValidationError(f"Duplicate replacement target: {replacement.old}")
        new: dict[str, Any] | str = create_metric_object(replacement.new)
        selected[identity] = (
            slot,
            slot.metric if _same_native_metric(slot.metric, new) else new,
        )

    for query, query_slots in slots.items():
        labels: Counter[str] = Counter(
            get_metric_name(slot.metric) for slot in query_slots
        )
        final: list[str] = [
            get_metric_name(
                selected.get((query, slot.key, slot.index), (slot, slot.metric))[1]
            )
            for slot in query_slots
        ]
        for label, count in Counter(final).items():
            changed_to_label: bool = any(
                query == target[0]
                and get_metric_name(new) == label
                and new != slot.metric
                for target, (slot, new) in selected.items()
            )
            if count > 1 and (count > labels[label] or changed_to_label):
                raise MCPValidationError(
                    f"Replacement creates duplicate metric label {label!r} "
                    f"in Query {query}"
                )

    candidate: dict[str, Any] = deepcopy(form_data)
    warnings: list[str] = []
    for (query, key, index), (slot, new) in selected.items():
        if new == slot.metric:
            continue
        suffix: str = "_b" if query == "B" else ""
        if "B" in states and f"{key}_b" not in candidate:
            candidate[f"{key}_b"] = deepcopy(states["B"].get(key))
        destination: str = key + suffix
        if slot.path:
            parent: dict[str, Any] = candidate
            for part in slot.path[:-1]:
                parent = parent[part]
            parent[slot.path[-1]] = deepcopy(
                plugin.encode_metric_replacement(slot.path, new)
            )
        elif index is None:
            candidate[destination] = deepcopy(new)
        else:
            candidate[destination][index] = deepcopy(new)
        warnings.extend(
            _reference_warnings(
                states[query], get_metric_name(slot.metric), suffix, form_data
            )
        )
    return candidate, list(dict.fromkeys(warnings))
