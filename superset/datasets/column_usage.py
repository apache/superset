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

import re
from collections.abc import Iterable
from functools import lru_cache
from typing import Any, TYPE_CHECKING

from superset.dashboards.dataset_references import (
    coerce_dataset_id,
    DATASET_TARGETING_KEYS,
    parse_dashboard_metadata,
)
from superset.sql.parse import extract_expression_column_names
from superset.utils import json

if TYPE_CHECKING:
    from superset.connectors.sqla.models import SqlaTable
    from superset.models.dashboard import Dashboard
    from superset.models.slice import Slice

EXACT = "exact"
POSSIBLE = "possible"

COLUMN_PARAM_KEYS = (
    "groupby",
    "columns",
    "all_columns",
    "x_axis",
    "granularity_sqla",
    "series",
    "entity",
)
ADHOC_PARAM_KEYS = ("metric", "metrics", "adhoc_filters")
SQL_PARAM_KEYS = ("where", "having")
IGNORED_PARAM_KEYS = (
    "viz_type",
    "datasource",
    "slice_id",
    "dashboards",
    "queryFields",
    "url_params",
)
NAME_PARAM_KEYS = frozenset(
    {
        "column_config",
        "end_time",
        "entity",
        "geojson",
        "granularity",
        "granularity_sqla",
        "groupbyColumns",
        "groupbyRows",
        "id",
        "legacy_order_by",
        "name",
        "order_by_cols",
        "orderby",
        "parent",
        "series",
        "size",
        "source",
        "source_category",
        "start_time",
        "target",
        "target_category",
        "temporal_columns_lookup",
        "x",
        "x_axis",
        "x_axis_sort",
        "y",
        "y_axis",
    }
)
NAME_KEY_WORDS = frozenset(
    {
        "col",
        "cols",
        "column",
        "columns",
        "dimension",
        "dimensions",
        "groupby",
        "metric",
        "metrics",
        "spatial",
        "subject",
    }
)
SETTING_KEY_WORDS = frozenset(
    {"color", "format", "label", "mode", "order", "position", "sort", "title", "type"}
)
VALUE_KEYS = (
    "aggregate",
    "clause",
    "comparator",
    "expressionType",
    "label",
    "operator",
    "type",
    "val",
)
MAX_DEPTH = 10

Hits = dict[str, str]


@lru_cache(maxsize=256)
def _expression_columns(expression: str, engine: str | None) -> frozenset[str]:
    names = extract_expression_column_names(expression, engine)
    if names is None:
        lowered = expression.lower()
        quoted = re.findall(r'"([^"]+)"|`([^`]+)`|\[([^\]]+)\]', lowered)
        return frozenset(re.findall(r"\w+", lowered)).union(
            part for groups in quoted for part in groups if part
        )
    return frozenset(names)


def _holds_names(key: str) -> bool:
    if key in NAME_PARAM_KEYS or key in COLUMN_PARAM_KEYS + ADHOC_PARAM_KEYS:
        return True
    words = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", key).lower().split("_")
    while len(words) > 1 and (words[-1].isdigit() or len(words[-1]) <= 1):
        words.pop()
    return words[-1] in NAME_KEY_WORDS and not SETTING_KEY_WORDS.intersection(words)


def _add(hits: Hits, name: str, certainty: str) -> None:
    if hits.get(name) != EXACT:
        hits[name] = certainty


def _scan_exact(
    item: Any, wanted: set[str], hits: Hits, names: bool, depth: int = 0
) -> None:
    if depth > MAX_DEPTH:
        return
    if names and isinstance(item, str) and item.lower() in wanted:
        _add(hits, item.lower(), EXACT)
    elif isinstance(item, list):
        for entry in item:
            _scan_exact(entry, wanted, hits, names, depth + 1)
    elif isinstance(item, dict):
        column = item.get("column")
        if isinstance(column, dict):
            _scan_exact(column.get("column_name"), wanted, hits, True, depth + 1)
        _scan_exact(item.get("subject"), wanted, hits, True, depth + 1)


def _scan_possible(  # noqa: C901
    value: Any,
    wanted: set[str],
    engine: str | None,
    metric_columns: dict[str, frozenset[str]],
    hits: Hits,
    depth: int = 0,
    shadow: bool = True,
    names: bool = True,
) -> None:
    if depth > MAX_DEPTH:
        return
    if isinstance(value, str):
        if not names:
            return
        lowered = value.lower()
        for name in metric_columns.get(lowered, ()):
            _add(hits, name, POSSIBLE)
        if lowered in wanted and not (shadow and lowered in metric_columns):
            _add(hits, lowered, POSSIBLE)
        if value.startswith("["):
            try:
                decoded = json.loads(value)
            except (ValueError, RecursionError):
                return
            _scan_possible(
                decoded, wanted, engine, metric_columns, hits, depth + 1, shadow
            )
    elif isinstance(value, list):
        for entry in value:
            _scan_possible(
                entry, wanted, engine, metric_columns, hits, depth + 1, shadow, names
            )
    elif isinstance(value, dict):
        if isinstance(sql := value.get("sqlExpression"), str):
            for name in _expand(
                _expression_columns(sql, engine), wanted, metric_columns
            ):
                _add(hits, name, POSSIBLE)
        for key, entry in value.items():
            if names and isinstance(key, str) and key.lower() in wanted:
                _add(hits, key.lower(), POSSIBLE)
            if key not in VALUE_KEYS:
                _scan_possible(
                    entry,
                    wanted,
                    engine,
                    metric_columns,
                    hits,
                    depth + 1,
                    shadow,
                    names or (isinstance(key, str) and _holds_names(key)),
                )


def scan_chart_params(
    params: dict[str, Any],
    wanted: set[str],
    engine: str | None = None,
    metric_columns: dict[str, frozenset[str]] | None = None,
) -> Hits:
    hits: Hits = {}
    for key in COLUMN_PARAM_KEYS + ADHOC_PARAM_KEYS:
        _scan_exact(params.get(key), wanted, hits, key in COLUMN_PARAM_KEYS)
    for key, value in params.items():
        if key in SQL_PARAM_KEYS and isinstance(value, str):
            derived = metric_columns or {}
            for name in _expand(_expression_columns(value, engine), wanted, derived):
                _add(hits, name, POSSIBLE)
        elif key not in IGNORED_PARAM_KEYS:
            _scan_possible(
                value,
                wanted,
                engine,
                metric_columns or {},
                hits,
                shadow="metric" in key.lower(),
                names=_holds_names(key),
            )
    return hits


def scan_dashboard_filters(
    json_metadata: str | None, dataset_id: int, wanted: set[str]
) -> dict[str, set[str]]:
    found: dict[str, set[str]] = {}
    metadata = parse_dashboard_metadata(json_metadata)
    for key in DATASET_TARGETING_KEYS:
        entries = metadata.get(key)
        for entry in entries if isinstance(entries, list) else []:
            targets = entry.get("targets") if isinstance(entry, dict) else None
            for target in targets if isinstance(targets, list) else []:
                if not isinstance(target, dict):
                    continue
                column = target.get("column")
                name = column.get("name") if isinstance(column, dict) else None
                if (
                    isinstance(name, str)
                    and target.get("datasourceType") in (None, "table")
                    and name.lower() in wanted
                    and coerce_dataset_id(target.get("datasetId")) == dataset_id
                ):
                    label = str(entry.get("name") or entry.get("id") or "")
                    found.setdefault(label, set()).add(name.lower())
    return found


def _expand(
    names: frozenset[str], wanted: set[str], derived: dict[str, frozenset[str]]
) -> set[str]:
    """Wanted columns in ``names``, plus those behind derived names in it."""
    found = set(names & wanted)
    for name in names:
        found |= derived.get(name, frozenset())
    return found


def _dataset_references(
    dataset: SqlaTable, wanted: set[str], engine: str | None
) -> tuple[
    list[tuple[str, frozenset[str]]],
    list[tuple[str, frozenset[str]]],
    dict[str, frozenset[str]],
]:
    """Calculated columns and metrics referencing a wanted column.

    Also returns the wanted columns behind each calculated column and metric
    name, so a chart or metric using one of them by name is reported too.
    """
    derived: dict[str, frozenset[str]] = {}
    calculated: list[tuple[str, frozenset[str]]] = []
    for column in dataset.columns:
        if column.expression and (
            hit := _expression_columns(column.expression, engine) & wanted
        ):
            derived[column.column_name.lower()] = hit
            calculated.append((column.column_name, hit))

    metrics: list[tuple[str, frozenset[str]]] = []
    metric_columns: dict[str, frozenset[str]] = {}
    for metric in dataset.metrics:
        names = _expression_columns(metric.expression or "", engine)
        hit = frozenset(_expand(names, wanted, derived))
        metric_columns[metric.metric_name.lower()] = hit
        if hit:
            metrics.append((metric.metric_name, hit))
    return calculated, metrics, {**derived, **metric_columns}


def find_column_usage(
    dataset: SqlaTable,
    columns: Iterable[str],
    charts: Iterable[Slice],
    dashboards: Iterable[Dashboard],
) -> dict[str, list[dict[str, Any]]]:
    requested: dict[str, list[str]] = {}
    for name in columns:
        requested.setdefault(name.lower(), []).append(name)
    wanted = set(requested)
    engine = dataset.database.backend if dataset.database else None

    def entry(hits: Hits, **fields: Any) -> dict[str, Any]:
        matched = {
            name: certainty
            for lowered, certainty in sorted(hits.items())
            for name in requested[lowered]
        }
        return {**fields, "columns": matched}

    calculated_hits, metric_hits, metric_columns = _dataset_references(
        dataset, wanted, engine
    )
    calculated = [
        entry(dict.fromkeys(hit, POSSIBLE), column_name=name)
        for name, hit in calculated_hits
    ]
    metrics = [
        entry(dict.fromkeys(hit, POSSIBLE), metric_name=name)
        for name, hit in metric_hits
    ]

    chart_rows: list[dict[str, Any]] = []
    for chart in charts:
        try:
            params = json.loads(chart.params or "{}")
        except (ValueError, RecursionError):
            continue
        if isinstance(params, dict) and (
            hits := scan_chart_params(params, wanted, engine, metric_columns)
        ):
            chart_rows.append(entry(hits, id=chart.id, slice_name=chart.slice_name))

    dashboard_rows: list[dict[str, Any]] = []
    for dashboard in dashboards:
        if filters := scan_dashboard_filters(
            dashboard.json_metadata, dataset.id, wanted
        ):
            dashboard_rows.append(
                entry(
                    dict.fromkeys(set().union(*filters.values()), EXACT),
                    id=dashboard.id,
                    title=dashboard.dashboard_title,
                    filters=sorted(filters),
                )
            )

    return {
        "metrics": metrics,
        "calculated_columns": calculated,
        "charts": chart_rows,
        "dashboards": dashboard_rows,
    }
