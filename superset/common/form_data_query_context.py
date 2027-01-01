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
Synthesize a query context from a chart's saved form data (``params``).

A chart's ``query_context`` is normally generated client-side by each viz
plugin's ``buildQuery`` and only persisted when the chart is (re-)saved in
Explore. Charts that predate that behavior keep their ``params`` (form data) but
carry no ``query_context``, so server-side consumers that need to run the query
(e.g. the dashboard Excel export) have nothing to execute.

This module rebuilds query contexts from form data — columns, metrics, filters,
ordering, temporal state, limits, query fan-out, and registered visualization
post-processing — mirroring the shared frontend extractor and explicit plugin
``buildQuery`` adapters. MCP compile, SQL, preview, and data fallback products
consume the same QueryObject contract as the legacy common fallback.

The mirrored logic lives on the frontend in
``superset-frontend/plugins/*/buildQuery.ts`` and
``superset-frontend/packages/superset-ui-core/src/query/`` (field extraction,
``processFilters``). The adapter tests pin the Python QueryObject dictionaries;
the per-helper pointers below must still be kept in sync when frontend contracts
change.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from superset.common.utils.time_grain_utils import (
    grouping_fields,
    keep_saved_axis_grain,
    project_grains,
)
from superset.exceptions import QueryObjectValidationError
from superset.utils import json
from superset.utils.core import (
    as_list,
    DTTM_ALIAS,
    get_column_name,
    get_metric_name,
    remove_duplicates,
    to_int,
)

# Keep this mapping identical to ``queryFieldAliases`` in
# ``superset-ui-core/src/query/extractQueryFields.ts``.  It is the shared
# frontend contract for every form-data key that can contribute a metric,
# column, or ordering expression to a QueryObject.  Server-side consumers and
# MCP replacement cleanup import this contract rather than maintaining partial
# chart-specific copies.
FORM_DATA_QUERY_FIELD_ALIASES: dict[str, str] = {
    "metric": "metrics",
    "metric_2": "metrics",
    "secondary_metric": "metrics",
    "left_metric": "metrics",
    "right_metric": "metrics",
    "open": "metrics",
    "close": "metrics",
    "high": "metrics",
    "low": "metrics",
    "x": "metrics",
    "y": "metrics",
    "size": "metrics",
    "all_columns": "columns",
    "series": "groupby",
    "order_by_cols": "orderby",
}

# ``query_mode`` changes which roles the shared extractor honors.  The two
# series-limit names are consumed directly by buildQueryObject (the latter is
# the legacy spelling), so they belong to the same authoritative vocabulary
# even though they do not pass through extractQueryFields.
SHARED_FORM_DATA_QUERY_ROLE_KEYS = frozenset(
    {
        *FORM_DATA_QUERY_FIELD_ALIASES,
        *FORM_DATA_QUERY_FIELD_ALIASES.values(),
        "query_mode",
        "series_limit_metric",
        "series_columns",
        "timeseries_limit_metric",
    }
)


# Mixed Timeseries builds query B by stripping ``_b`` from every suffixed
# control before passing it through the same shared query builder as query A.
# This is the complete dataset/query vocabulary exposed by the frontend query
# and advanced-analytics sections.  Key presence is significant: an explicit
# ``[]``/``None`` on a suffixed control overrides the unsuffixed value rather
# than falling back to query A.
MIXED_TIMESERIES_SECONDARY_QUERY_KEYS = frozenset(
    {
        "adhoc_filters_b",
        "all_columns_b",
        "annotation_layers_b",
        "annotations_b",
        "columns_b",
        "comparison_type_b",
        "custom_params_b",
        "extra_filters_b",
        "extra_form_data_b",
        "filters_b",
        "granularity_b",
        "granularity_sqla_b",
        "group_others_when_limit_reached_b",
        "groupby_b",
        "having_b",
        "limit_b",
        "metrics_b",
        "min_periods_b",
        "order_by_cols_b",
        "order_desc_b",
        "orderby_b",
        "query_mode_b",
        "resample_method_b",
        "resample_rule_b",
        "rolling_periods_b",
        "rolling_type_b",
        "row_limit_b",
        "row_offset_b",
        "series_columns_b",
        "series_limit_b",
        "series_limit_metric_b",
        "temporal_columns_lookup_b",
        "time_compare_b",
        "time_grain_b",
        "time_grain_sqla_b",
        "time_range_b",
        "timeseries_limit_metric_b",
        "truncate_metric_b",
        "url_params_b",
        "where_b",
    }
)


def query_fields_from_form_data(  # noqa: C901
    form_data: dict[str, Any],
    aliases: dict[str, str] | None = None,
) -> tuple[list[Any], list[Any], list[list[Any]]]:
    """Extract columns, metrics, and ordering using the frontend contract.

    This is the Python equivalent of ``extractQueryFields.ts``.  Registered
    chart builders may add or replace fields afterward, but the shared alias,
    query-mode, concatenation, de-duplication, and JSON-ordering behavior stays
    consistent across frontend and backend query construction.
    """
    query_aliases = {**FORM_DATA_QUERY_FIELD_ALIASES, **(aliases or {})}
    query_mode = form_data.get("query_mode")
    columns: list[Any] = []
    metrics: list[Any] = []
    orderby: list[Any] = []

    def append_values(target: list[Any], value: Any) -> None:
        target.extend(value if isinstance(value, list) else [value])

    for key, value in form_data.items():
        if key == "query_mode" or value is None:
            continue
        normalized = query_aliases.get(key, key)
        if query_mode == "aggregate" and normalized == "columns":
            continue
        if query_mode == "raw" and normalized in {"groupby", "metrics"}:
            continue
        if normalized == "groupby":
            normalized = "columns"
        if normalized == "metrics":
            append_values(metrics, value)
        elif normalized == "columns":
            append_values(columns, value)
        elif normalized == "orderby":
            append_values(orderby, value)

    def deduplicate(values: list[Any], labeler: Any) -> list[Any]:
        result: list[Any] = []
        labels: list[Any] = []
        for value in values:
            if value == "":
                continue
            try:
                label = labeler(value)
            except (AttributeError, KeyError, TypeError, ValueError):
                label = value
            if label in labels:
                continue
            labels.append(label)
            result.append(value)
        return result

    parsed_orderby: list[list[Any]] = []
    for value in orderby:
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except (TypeError, ValueError):
                # Saved raw-table controls can retain stale malformed entries.
                # The frontend skips them, and callers extracting only columns
                # or metrics must not fail on an ordering value they discard.
                continue
        if isinstance(value, (list, tuple)):
            parsed_orderby.append(list(value))

    return (
        deduplicate(columns, get_column_name),
        deduplicate(metrics, get_metric_name),
        parsed_orderby,
    )


# Suffix Pie's contribution operator appends when renaming the metric column,
# mirroring ``CONTRIBUTION_SUFFIX`` in
# ``superset-frontend/plugins/plugin-chart-echarts/src/Pie/constants.ts``.
PIE_CONTRIBUTION_SUFFIX = "__contribution"


def adhoc_filters_to_query_filters(
    adhoc_filters: list[dict[str, Any]],
    where_only: bool = False,
) -> list[dict[str, Any]]:
    """
    Convert ``SIMPLE`` adhoc filters into QueryObject filter clauses.

    Adhoc filters use ``{subject, operator, comparator}`` while a query object
    expects ``{col, op, val}``; free-form ``SQL`` filters have no ``{col, op,
    val}`` equivalent and are handled separately (see
    :func:`freeform_where_having`).

    By default ``SIMPLE HAVING`` is rejected because a QueryObject filter would
    silently change it to ``WHERE`` semantics. Pass ``where_only=True`` for the
    legacy export behavior that converts only ``WHERE`` filters, matching the
    frontend's ``processFilters`` (``superset-ui-core/src/query/processFilters.ts``).
    """
    result: list[dict[str, Any]] = []
    for flt in adhoc_filters or []:
        if flt.get("expressionType") != "SIMPLE":
            continue
        clause = flt.get("clause") or "WHERE"
        if type(clause) is not str:
            raise ValueError("SIMPLE filter clause must be 'WHERE' or 'HAVING'")
        clause = str.upper(clause)
        if clause not in {"WHERE", "HAVING"}:
            raise ValueError("SIMPLE filter clause must be 'WHERE' or 'HAVING'")
        if clause == "HAVING" and not where_only:
            raise ValueError(
                "SIMPLE HAVING filters are unsupported; they cannot be mapped "
                "to a query filter without changing HAVING semantics"
            )
        if where_only and clause != "WHERE":
            continue
        result.append(
            {
                "col": flt.get("subject"),
                "op": flt.get("operator"),
                "val": flt.get("comparator"),
                **({"grain": flt["timeGrain"]} if flt.get("timeGrain") else {}),
            }
        )
    return result


def _sanitize_clause(clause: str) -> str:
    """
    Parenthesize a free-form SQL clause, terminating a trailing line comment.

    Mirrors ``sanitizeClause`` (``superset-ui-core/src/query/processFilters.ts``):
    a clause containing ``--`` gets a newline appended *inside* the parentheses,
    so a predicate ending in a comment (``sales > 0 -- note``) does not comment
    out the closing paren and everything joined after it.
    """
    if "--" in clause:
        clause = f"{clause}\n"
    return f"({clause})"


def freeform_where_having(form_data: dict[str, Any]) -> dict[str, str]:
    """
    Collect free-form SQL predicates into a query ``extras`` mapping.

    Mirrors ``processFilters`` on the frontend
    (``superset-ui-core/src/query/processFilters.ts``): ``SQL`` adhoc filters (and
    a legacy top-level ``where``) join into ``extras.where`` / ``extras.having`` by
    clause, so a chart restricted by a custom SQL predicate exports the same rows
    it displays instead of the full, unrestricted result.
    """
    where: list[str] = []
    having: list[str] = []
    if form_data.get("where"):
        where.append(form_data["where"])
    for flt in form_data.get("adhoc_filters") or []:
        if flt.get("expressionType") == "SQL" and flt.get("sqlExpression"):
            clause = (flt.get("clause") or "WHERE").upper()
            (having if clause == "HAVING" else where).append(flt["sqlExpression"])

    extras: dict[str, str] = {}
    if where:
        extras["where"] = " AND ".join(_sanitize_clause(clause) for clause in where)
    if having:
        extras["having"] = " AND ".join(_sanitize_clause(clause) for clause in having)
    return extras


def columns_from_form_data(form_data: dict[str, Any]) -> list[Any]:
    """
    Derive the query's grouping/raw columns from form data.

    Handles raw-mode tables (``all_columns``/``columns``), an ``x_axis`` (string
    or adhoc column), and ``groupby`` dimensions, de-duplicating while preserving
    order.
    """
    columns, _, _ = query_fields_from_form_data(form_data)

    x_axis = form_data.get("x_axis")
    if isinstance(x_axis, str) and x_axis and x_axis not in columns:
        columns.insert(0, x_axis)
    elif isinstance(x_axis, dict):
        col_name = x_axis.get("column_name")
        if col_name and col_name not in columns:
            columns.insert(0, col_name)
    return columns


def is_raw_query_mode(form_data: dict[str, Any]) -> bool:
    """
    Whether the chart runs in raw (non-aggregated) mode, mirroring the frontend's
    ``getQueryMode`` (``plugin-chart-table/src/buildQuery.ts``): an explicit
    ``query_mode`` wins, otherwise the presence of ``all_columns`` implies raw mode.
    """
    if mode := form_data.get("query_mode"):
        return mode == "raw"
    return bool(form_data.get("all_columns"))


# Viz types whose frontend ``buildQuery`` orders by the metric only when
# ``sort_by_metric`` is set, and otherwise sends no ``orderby`` at all.
_SORT_BY_METRIC_ONLY_VIZ_TYPES = frozenset({"sunburst_v2"})


def _sort_descending(values: Mapping[str, Any]) -> bool:
    """
    Whether the sort metric orders descending, given form data or a query.

    Every control panel that has ``order_desc`` defaults it to True, and the
    frontend fills a missing value from that default before it builds the query
    (``applyDefaultFormData``), so a chart with no saved direction sorts
    descending. Only a missing key takes the default: a saved null or 0 is
    falsy there too, and sorts ascending (``!order_desc``), as on a dashboard.
    Explore instead replaces a saved null with the default when it loads the
    chart.
    """
    return bool(values.get("order_desc", True))


def orderby_from_form_data(
    form_data: dict[str, Any], metrics: list[Any], viz_type: str | None = None
) -> list[list[Any]]:
    """
    Derive ordering so a ``row_limit`` returns the chart's top-N, not an
    arbitrary N.

    Raw-mode tables order by ``order_by_cols`` (stored as JSON ``[col, asc]``
    pairs). Aggregate charts order by the configured sort metric
    (``timeseries_limit_metric``, or the first metric when ``sort_by_metric`` is
    set), otherwise fall back to the first metric descending — matching the
    table/pie ``buildQuery`` defaults. The sort metric's direction comes from
    ``order_desc``, descending when the form data has no such key, for every
    ``viz_type``.

    ``order_by_cols`` is a raw-mode-only control (``resetOnHide: false`` in the
    plugin control panels), so an aggregate chart can carry a stale value from a
    previous raw-mode configuration. Aggregate mode must ignore it, mirroring the
    frontend, where ``plugin-chart-table/src/buildQuery.ts:136-145`` overrides
    ``orderby`` with the sort metric (``order_by_cols`` reaches ``orderby`` only
    via the alias in ``extractQueryFields.ts``, then gets overwritten in aggregate
    mode).
    """
    if is_raw_query_mode(form_data):
        parsed: list[list[Any]] = []
        for entry in form_data.get("order_by_cols") or []:
            if isinstance(entry, str):
                try:
                    entry = json.loads(entry)
                except (TypeError, ValueError):
                    continue
            # The frontend rejects malformed ordering JSON.  The best-effort
            # server fallback instead drops only the malformed entry so an old
            # saved chart remains executable.
            if isinstance(entry, (list, tuple)) and len(entry) == 2:
                parsed.append(list(entry))
        return parsed

    if not metrics:
        return []

    # Sunburst's frontend adds ordering only when sort_by_metric is enabled. Do
    # not apply the generic aggregate-chart fallback when it is explicitly
    # false, or compile/preview selects different rows from Explore.
    if viz_type in _SORT_BY_METRIC_ONLY_VIZ_TYPES and not form_data.get(
        "sort_by_metric"
    ):
        return []

    # The drag-and-drop "sort by" control persists a list; the frontend unwraps it
    # with ``ensureIsArray(...)[0]`` (``plugin-chart-table/src/buildQuery.ts:67``).
    # Read raw, a list would nest inside ``orderby`` and fail the query.
    raw_sort_metric = form_data.get("series_limit_metric") or form_data.get(
        "timeseries_limit_metric"
    )
    sort_metric = (
        next(iter(as_list(raw_sort_metric)), None) if raw_sort_metric else None
    ) or (metrics[0] if form_data.get("sort_by_metric") else None)
    if sort_metric is not None:
        return [[sort_metric, not _sort_descending(form_data)]]
    # No explicit sort metric: default to the first metric, descending.
    return [[metrics[0], False]]


def _pie_contribution_post_processing(metrics: list[Any]) -> list[dict[str, Any]]:
    """
    Pie's ``contribution`` post-processing operator, or ``[]`` when it can't apply.

    ``plugins/plugin-chart-echarts/src/Pie/buildQuery.ts`` attaches this operator
    unconditionally — it is not gated on ``percent_metrics`` or a contribution
    mode — and ``Pie/transformProps.ts`` reads the renamed column. Rebuilding a
    pie without it drops the percentage column that a saved-context pie carries,
    so two pies on one dashboard would export different columns based only on
    whether they had been re-saved in Explore.
    """
    if not metrics:
        return []
    try:
        label = get_metric_name(metrics[0])
    except ValueError:
        # A metric this malformed will fail the query anyway; leave the operator
        # off rather than turning a rebuild into an error before it runs.
        return []
    return [
        {
            "operation": "contribution",
            "options": {
                "columns": [label],
                "rename_columns": [f"{label}{PIE_CONTRIBUTION_SUFFIX}"],
            },
        }
    ]


def _as_list(value: Any) -> list[Any]:
    """Return the frontend ``ensureIsArray`` representation of a value."""
    if value is None:
        return []
    return list(value) if isinstance(value, (list, tuple)) else [value]


def _label(value: Any, *, metric: bool = False) -> str:
    """Resolve a frontend-compatible query-field label."""
    try:
        return get_metric_name(value) if metric else get_column_name(value)
    except (AttributeError, KeyError, TypeError, ValueError):
        if isinstance(value, Mapping):
            return str(
                value.get("label")
                or value.get("column_name")
                or value.get("sqlExpression")
                or value
            )
        return str(value)


def _deduplicate_fields(values: list[Any], *, metric: bool = False) -> list[Any]:
    """Deduplicate query fields by their frontend-visible label."""
    result: list[Any] = []
    labels: set[str] = set()
    for value in values:
        if value is None or value == "":
            continue
        label = _label(value, metric=metric)
        if label in labels:
            continue
        labels.add(label)
        result.append(value)
    return result


def retain_mixed_timeseries_secondary_form_data(
    form_data: Mapping[str, Any],
) -> dict[str, Any]:
    """Mirror ``retainFormDataSuffix(formData, '_b')``, with one exception.

    Suffixed values are installed first, including falsey values, and shared
    unsuffixed controls fill only keys that query B did not explicitly set.
    The exception is ``order_desc``. Query B has its own "Sort descending"
    control, which the app fills from its default before building the query
    (``applyDefaultFormData``), so an unsaved ``order_desc_b`` is left missing
    (descending) rather than taking query A's direction, as on a dashboard.
    ``retainFormDataSuffix`` alone, given sparse form data, would copy A's.
    """
    secondary: dict[str, Any] = {}
    for key, value in form_data.items():
        if key.endswith("_b"):
            secondary[key[:-2]] = value
    for key, value in form_data.items():
        if not key.endswith("_b") and key not in secondary:
            secondary[key] = value
    if "order_desc_b" not in form_data:
        secondary.pop("order_desc", None)
    secondary_filter_keys = {
        "adhoc_filters": "adhoc_filters_b",
        "extra_filters": "extra_filters_b",
        "filters": "filters_b",
        "having": "having_b",
        "where": "where_b",
    }
    if any(suffixed in form_data for suffixed in secondary_filter_keys.values()):
        # The frontend exposes adhoc_filters_b, while saved/server payloads can
        # carry equivalent legacy aliases. Treat the family atomically: an
        # explicit clear in any B alias must not be repopulated by query A's
        # differently named filter representation.
        for primary, suffixed in secondary_filter_keys.items():
            if suffixed not in form_data:
                secondary.pop(primary, None)
    return secondary


def _base_query_object(  # noqa: C901
    form_data: dict[str, Any],
    *,
    row_limit: int | None,
    order_desc: bool | None,
    filters_prepared: bool,
) -> dict[str, Any]:
    """Build the shared frontend-equivalent portion of a QueryObject."""
    columns, metrics, orderby = query_fields_from_form_data(form_data)
    query: dict[str, Any] = {"columns": columns}
    if form_data.get("query_mode") != "raw":
        # Like ``extractQueryFields``: raw mode leaves metrics undefined. An
        # empty list would make ``get_sqla_query`` GROUP BY the columns.
        query["metrics"] = metrics
    if orderby:
        query["orderby"] = orderby

    if filters_prepared:
        query["filters"] = list(form_data.get("filters") or [])
        for clause in ("where", "having"):
            if form_data.get(clause):
                query[clause] = form_data[clause]
        if form_data.get("extras"):
            query["extras"] = dict(form_data["extras"])
    else:
        filters = adhoc_filters_to_query_filters(
            form_data.get("adhoc_filters", []), where_only=True
        )
        filters.extend(
            filter_
            for filter_ in form_data.get("filters") or []
            if isinstance(filter_, dict) and filter_.get("col") is not None
        )
        query["filters"] = filters
        if extras := freeform_where_having(form_data):
            query["extras"] = extras

    extras = dict(query.get("extras") or {})
    if form_data.get("time_grain_sqla") is not None:
        extras["time_grain_sqla"] = form_data["time_grain_sqla"]
    if extras:
        query["extras"] = extras

    effective_limit = row_limit if row_limit is not None else form_data.get("row_limit")
    if effective_limit is not None:
        query["row_limit"] = effective_limit
    if form_data.get("row_offset") is not None:
        query["row_offset"] = form_data["row_offset"]
    if order_desc is not None:
        query["order_desc"] = order_desc
    elif "order_desc" in form_data:
        # The frontend sends a saved null as is, and the query treats it as
        # false: the sort metric and the series-limit ranking both ascend.
        # Dropped, it would become True in ``QueryObject``, so send False.
        saved = form_data["order_desc"]
        query["order_desc"] = False if saved is None else saved

    time_range = form_data.get("time_range")
    if not time_range and (form_data.get("since") or form_data.get("until")):
        time_range = f"{form_data.get('since') or ''} : {form_data.get('until') or ''}"
    if time_range:
        query["time_range"] = time_range
    for key in ("since", "until", "annotation_layers", "url_params", "custom_params"):
        if form_data.get(key) is not None:
            query[key] = form_data[key]

    granularity = form_data.get("granularity") or form_data.get("granularity_sqla")
    if granularity:
        query["granularity"] = granularity
    series_limit = form_data.get("series_limit", form_data.get("limit"))
    if series_limit is not None:
        query["series_limit"] = series_limit
    series_limit_metric = form_data.get("series_limit_metric")
    if series_limit_metric is None:
        series_limit_metric = form_data.get("timeseries_limit_metric")
    if series_limit_metric is not None:
        query["series_limit_metric"] = series_limit_metric
    if form_data.get("group_others_when_limit_reached") is not None:
        query["group_others_when_limit_reached"] = form_data[
            "group_others_when_limit_reached"
        ]
    return query


def _temporalized_columns(form_data: dict[str, Any], columns: list[Any]) -> list[Any]:
    """Apply the pivot BASE_AXIS temporal-column contract."""
    time_grain = form_data.get("time_grain_sqla")
    temporal_lookup = form_data.get("temporal_columns_lookup")
    if not isinstance(temporal_lookup, Mapping):
        temporal_lookup = {}
    result: list[Any] = []
    for column in columns:
        if (
            isinstance(column, str)
            and time_grain
            and (
                temporal_lookup.get(column)
                or form_data.get("granularity_sqla") == column
            )
        ):
            result.append(
                {
                    "timeGrain": time_grain,
                    "columnType": "BASE_AXIS",
                    "sqlExpression": column,
                    "label": column,
                    "expressionType": "SQL",
                }
            )
        else:
            result.append(column)
    return result


def _sunburst_temporal_grain(form_data: dict[str, Any], query: dict[str, Any]) -> None:
    """Mirror Sunburst buildQuery: grain only its temporal hierarchy levels.

    Each temporal level becomes the BASE_AXIS column reference
    ``normalizeTimeColumn`` emits for a physical x-axis. A grain with neither a
    temporal level nor a legacy ``granularity`` subject is dormant when the
    lookup is present. Without a lookup, preserve the grain for legacy semantic
    views that infer their single temporal dimension.
    """
    extras = dict(query.get("extras") or {})
    time_grain = extras.get("time_grain_sqla")
    temporal_lookup = form_data.get("temporal_columns_lookup")
    if not isinstance(temporal_lookup, Mapping):
        temporal_lookup = {}
    subject = query.get("granularity")
    grained = False
    columns: list[Any] = []
    for column in _as_list(query.get("columns")):
        if (
            time_grain
            and isinstance(column, str)
            and (subject == column or temporal_lookup.get(column))
        ):
            grained = True
            columns.append(
                {
                    "timeGrain": time_grain,
                    "columnType": "BASE_AXIS",
                    "sqlExpression": column,
                    "label": column,
                    "expressionType": "SQL",
                    "isColumnReference": True,
                }
            )
        else:
            columns.append(column)
    query["columns"] = columns
    if (
        not grained
        and not query.get("granularity")
        and form_data.get("temporal_columns_lookup") is not None
        and "time_grain_sqla" in extras
    ):
        del extras["time_grain_sqla"]
        if extras:
            query["extras"] = extras
        else:
            query.pop("extras", None)


def _box_temporalized_columns(
    form_data: dict[str, Any], columns: list[Any]
) -> list[Any]:
    """Convert only physical columns confirmed temporal by Box Plot metadata."""
    time_grain = form_data.get("time_grain_sqla")
    temporal_lookup = form_data.get("temporal_columns_lookup")
    if not time_grain or not isinstance(temporal_lookup, Mapping):
        return columns
    # A semantic view accepts only its own dimensions, so mark the grained
    # column as a reference to one rather than custom SQL.
    reference: dict[str, bool] = (
        {"isColumnReference": True}
        if str(form_data.get("datasource") or "").endswith("__semantic_view")
        else {}
    )
    return [
        {
            "timeGrain": time_grain,
            "columnType": "BASE_AXIS",
            "sqlExpression": column,
            "label": column,
            "expressionType": "SQL",
            **reference,
        }
        if isinstance(column, str) and temporal_lookup.get(column) is True
        else column
        for column in columns
    ]


def _table_temporalized_columns(
    form_data: dict[str, Any], columns: list[Any]
) -> list[Any]:
    """Apply table grain to temporal group-bys and promote the first axis.

    Table's builder treats only physical columns named in
    ``temporal_columns_lookup`` as temporal and moves the first match to the
    front.
    """
    extra_form_data = form_data.get("extra_form_data")
    time_grain = (
        extra_form_data.get("time_grain_sqla")
        if isinstance(extra_form_data, Mapping)
        and extra_form_data.get("time_grain_sqla")
        else form_data.get("time_grain_sqla")
    )
    temporal_lookup = form_data.get("temporal_columns_lookup") or {}
    if not time_grain or not isinstance(temporal_lookup, Mapping):
        return columns

    first_temporal_column: dict[str, Any] | None = None
    result: list[Any] = []
    for column in columns:
        if isinstance(column, str) and temporal_lookup.get(column):
            temporal_column = {
                "timeGrain": time_grain,
                "columnType": "BASE_AXIS",
                "sqlExpression": column,
                "label": column,
                "expressionType": "SQL",
                "isColumnReference": True,
            }
            first_temporal_column = first_temporal_column or temporal_column
            result.append(temporal_column)
        else:
            result.append(column)
    if first_temporal_column:
        result.remove(first_temporal_column)
        result.insert(0, first_temporal_column)
        return result
    return columns


def _histogram_query(form_data: dict[str, Any], query: dict[str, Any]) -> None:
    groupby = _as_list(form_data.get("groupby"))
    column = form_data.get("column")
    query["columns"] = [*groupby, *([column] if column is not None else [])]
    query["post_processing"] = [
        {
            "operation": "histogram",
            "options": {
                "column": _label(column),
                "groupby": [_label(value) for value in groupby],
                "bins": int(form_data.get("bins", 5)),
                "cumulative": form_data.get("cumulative", False),
                "normalize": form_data.get("normalize", False),
            },
        }
    ]
    if any(
        isinstance(filter_, dict) and filter_.get("clause") == "HAVING"
        for filter_ in form_data.get("adhoc_filters") or []
    ):
        query["metrics"] = [
            {
                "expressionType": "SQL",
                "sqlExpression": "COUNT(*)",
                "label": "COUNT(*)",
            }
        ]
    else:
        # Leave metrics unset, like the frontend: an empty list would make
        # ``get_sqla_query`` GROUP BY the column and bin distinct values only.
        query.pop("metrics", None)


def _box_plot_query(form_data: dict[str, Any], query: dict[str, Any]) -> None:
    distributed = _as_list(form_data.get("columns"))
    if not distributed and form_data.get("granularity_sqla"):
        distributed = [form_data["granularity_sqla"]]
    groupby = _as_list(form_data.get("groupby"))
    query["columns"] = [*_box_temporalized_columns(form_data, distributed), *groupby]
    query["series_columns"] = groupby
    whisker = form_data.get("whiskerOptions")
    if not whisker:
        query["post_processing"] = []
        return
    whisker_type = "tukey"
    percentiles: list[int] | None = None
    if whisker == "Min/max (no outliers)":
        whisker_type = "min/max"
    elif isinstance(whisker, str) and whisker.endswith(" percentiles"):
        low, high = whisker.removesuffix(" percentiles").split("/", 1)
        whisker_type = "percentile"
        percentiles = [int(low), int(high)]
    options: dict[str, Any] = {
        "whisker_type": whisker_type,
        "percentiles": percentiles,
        "groupby": [_label(value) for value in groupby],
        "metrics": [_label(value, metric=True) for value in query.get("metrics") or []],
    }
    # Mirrors boxplotOperator.ts: these styles draw a density curve.
    if form_data.get("distribution_style") in {"violin", "ridgeline"}:
        bandwidth = form_data.get("density_bandwidth")
        options["density_points"] = 100
        options["density_bandwidth"] = 1.0 if bandwidth is None else float(bandwidth)
    query["post_processing"] = [{"operation": "boxplot", "options": options}]


_PIVOT_ADDITIVE_AGGREGATES = frozenset({"SUM", "COUNT", "MIN", "MAX"})


# Mirrors RESULT_AGGREGATIONS in plugin-chart-pivot-table's resultAggregation.ts.
# Any of these makes the chart reduce every scope from leaf rows client-side, so
# no GROUPING SETS query is built. Absence, an unrecognized value, or "Metric"
# keeps database-computed totals.
_PIVOT_RESULT_AGGREGATIONS = frozenset(
    {
        "Count",
        "Count Unique Values",
        "List Unique Values",
        "Sum",
        "Average",
        "Median",
        "Sample Variance",
        "Sample Standard Deviation",
        "Minimum",
        "Maximum",
        "First",
        "Last",
        "Sum as Fraction of Total",
        "Sum as Fraction of Rows",
        "Sum as Fraction of Columns",
        "Count as Fraction of Total",
        "Count as Fraction of Rows",
        "Count as Fraction of Columns",
    }
)


def _all_metrics_additive(metrics: list[Any]) -> bool:
    """Mirror Pivot's conservative additive-metric fast-path."""
    return bool(metrics) and all(
        isinstance(metric, Mapping)
        and metric.get("expressionType") == "SIMPLE"
        and metric.get("aggregate") in _PIVOT_ADDITIVE_AGGREGATES
        for metric in metrics
    )


def _pivot_grouping_sets(
    form_data: dict[str, Any], rows: list[Any], columns: list[Any]
) -> list[list[str]]:
    """Enumerate the rollup levels requested by Pivot's frontend builder."""
    row_prefixes = [[], *(rows[: index + 1] for index in range(len(rows)))]
    column_prefixes = [
        [],
        *(columns[: index + 1] for index in range(len(columns))),
    ]
    show_values_as = form_data.get("showValuesAs")
    needs_rows_collapsed = show_values_as in {"percent_col", "percent_total"}
    needs_columns_collapsed = show_values_as in {"percent_row", "percent_total"}

    # The metric pseudo-dimension sits first on the axis chosen by
    # `metricsLayout`, so the fully collapsed level on that axis is drawn as
    # each metric group's Subtotal line and is also requested by that axis's
    # own subtotal toggle. Combined metrics draw no such line.
    metrics_on_rows = form_data.get("metricsLayout") == "ROWS"
    combine_metric = bool(form_data.get("combineMetric"))
    needs_metric_row_subtotal = (
        not combine_metric and bool(form_data.get("rowSubTotals")) and metrics_on_rows
    )
    needs_metric_column_subtotal = (
        not combine_metric
        and bool(form_data.get("colSubTotals"))
        and not metrics_on_rows
    )

    def row_prefix_needed(prefix: list[Any]) -> bool:
        if len(prefix) == len(rows):
            return True
        if not prefix:
            return (
                bool(form_data.get("colTotals"))
                or needs_rows_collapsed
                or needs_metric_row_subtotal
            )
        return bool(form_data.get("rowSubTotals"))

    def column_prefix_needed(prefix: list[Any]) -> bool:
        if len(prefix) == len(columns):
            return True
        if not prefix:
            return (
                bool(form_data.get("rowTotals"))
                or needs_columns_collapsed
                or needs_metric_column_subtotal
            )
        return bool(form_data.get("colSubTotals"))

    levels = [
        (row_prefix, column_prefix)
        for row_prefix in row_prefixes
        if row_prefix_needed(row_prefix)
        for column_prefix in column_prefixes
        if column_prefix_needed(column_prefix)
    ]
    if combine_metric:

        def forced_denominator(level: tuple[list[Any], list[Any]]) -> bool:
            row_prefix, column_prefix = level
            return (needs_rows_collapsed and not row_prefix) or (
                needs_columns_collapsed and not column_prefix
            )

        if metrics_on_rows:
            levels = [
                level
                for level in levels
                if len(level[0]) == len(rows) or forced_denominator(level)
            ]
        else:
            levels = [
                level
                for level in levels
                if len(level[1]) == len(columns) or forced_denominator(level)
            ]

    return [
        [_label(value) for value in _deduplicate_fields([*row_prefix, *column_prefix])]
        for row_prefix, column_prefix in levels
    ]


def _pivot_query(form_data: dict[str, Any], query: dict[str, Any]) -> None:
    rows = _as_list(form_data.get("groupbyRows"))
    columns = _as_list(form_data.get("groupbyColumns"))
    if form_data.get("transposePivot"):
        rows, columns = columns, rows
    query["columns"] = _temporalized_columns(
        form_data, _deduplicate_fields([*rows, *columns])
    )
    # The backend only applies `series_limit` to the columns named in
    # `series_columns`, and silently ignores the limit when there are none.
    # Mirror the frontend Pivot buildQuery: the limit keeps the top N
    # (post-transpose) row groups, built with the same column handling as
    # `columns` so the labels match. Semantic views hide the control and
    # drop a saved limit, so they are left alone.
    if (
        to_int(query.get("series_limit")) > 0
        and rows
        and not str(form_data.get("datasource") or "").endswith("__semantic_view")
    ):
        query["series_columns"] = _temporalized_columns(
            form_data, _deduplicate_fields(rows)
        )
    metric = query.get("series_limit_metric") or next(
        iter(query.get("metrics") or []), None
    )
    query["orderby"] = (
        [[metric, not _sort_descending(query)]] if metric is not None else []
    )
    if form_data.get("aggregateFunction") in _PIVOT_RESULT_AGGREGATIONS:
        return
    if not _all_metrics_additive(query.get("metrics") or []):
        query["grouping_sets"] = _pivot_grouping_sets(form_data, rows, columns)


def waterfall_orderby(
    form_data: Mapping[str, Any], columns: list[Any], metrics: list[Any]
) -> list[list[Any]]:
    """Mirror the Waterfall ``buildQuery`` ORDER BY clause.

    The grouping columns are always tiebreakers (ascending) so each category's
    rows stay contiguous. When ``x_axis_sort`` is set it leads: a key that is
    already a grouping column or a selected metric is referenced by label,
    while any other dataset column is wrapped in MIN() so an aggregated query
    can order by it without widening the GROUP BY (#42372). A key that is
    itself a grouping column is dropped from the tiebreakers, since repeating
    a column in ORDER BY is rejected by some engines (e.g. SQL Server).
    """
    base = [[column, True] for column in columns]
    sort_key = form_data.get("x_axis_sort")
    if not sort_key:
        return base
    ascending = form_data.get("x_axis_sort_asc")
    ascending = True if ascending is None else bool(ascending)
    sort_by: Any
    if any(_label(column) == sort_key for column in columns):
        sort_by = sort_key
        base = [entry for entry in base if _label(entry[0]) != sort_key]
    elif any(_label(metric, metric=True) == sort_key for metric in metrics):
        sort_by = sort_key
    else:
        sort_by = {
            "expressionType": "SIMPLE",
            "column": {"column_name": sort_key},
            "aggregate": "MIN",
            "label": sort_key,
            "hasCustomLabel": True,
        }
    return [[sort_by, ascending], *base]


def _waterfall_query(form_data: dict[str, Any], query: dict[str, Any]) -> None:
    x_axis = form_data.get("x_axis") or form_data.get("granularity_sqla")
    columns = [*_as_list(x_axis), *_as_list(form_data.get("groupby"))]
    query["columns"] = _deduplicate_fields(columns)
    query["orderby"] = waterfall_orderby(
        form_data, query["columns"], query.get("metrics") or []
    )


def _gantt_query(form_data: dict[str, Any], query: dict[str, Any]) -> None:
    groupby = _as_list(form_data.get("series"))
    orderby = query_fields_from_form_data(form_data)[2]
    columns = [
        form_data.get("start_time"),
        form_data.get("end_time"),
        form_data.get("y_axis"),
        *groupby,
        *_as_list(form_data.get("tooltip_columns")),
        *(entry[0] for entry in orderby if entry),
    ]
    query["columns"] = _deduplicate_fields(columns)
    query["metrics"] = _as_list(form_data.get("tooltip_metrics"))
    query["orderby"] = orderby
    query["series_columns"] = groupby


def _normalize_query_orderby(query: dict[str, Any]) -> None:
    """Mirror ``normalizeOrderBy`` while retaining limit-direction controls."""
    orderby = query.get("orderby")
    if (
        isinstance(orderby, list)
        and orderby
        and isinstance(orderby[0], (list, tuple))
        and len(orderby[0]) == 2
        and orderby[0][0]
        and isinstance(orderby[0][1], bool)
    ):
        return
    metric = (
        query.get("series_limit_metric")
        or query.get("legacy_order_by")
        or next(iter(query.get("metrics") or []), None)
    )
    if metric is None:
        query.pop("orderby", None)
        return
    query["orderby"] = [[metric, not _sort_descending(query)]]


_TIME_COMPARISON_TYPES = frozenset({"values", "difference", "percentage", "ratio"})


def _metric_offset_map(
    form_data: dict[str, Any],
    metric_labels: list[str],
    offsets: list[Any] | None = None,
) -> dict[str, str]:
    """Return the frontend time-comparison metric label map."""
    if form_data.get("comparison_type") not in _TIME_COMPARISON_TYPES:
        return {}
    return {
        f"{metric}__{offset}": metric
        for metric in metric_labels
        for offset in (
            offsets if offsets is not None else _as_list(form_data.get("time_compare"))
        )
    }


def _table_time_offsets(form_data: dict[str, Any]) -> list[Any]:
    """Resolve Table custom/inherited shifts like its frontend query adapter."""
    raw_offsets = _as_list(form_data.get("time_compare"))
    offsets = [offset for offset in raw_offsets if offset not in {"custom", "inherit"}]
    if "custom" in raw_offsets and form_data.get("start_date_offset") is not None:
        offsets.append(form_data["start_date_offset"])
    extra_form_data = form_data.get("extra_form_data")
    if isinstance(extra_form_data, Mapping) and extra_form_data.get("time_compare"):
        inherited = extra_form_data["time_compare"]
        if inherited not in offsets:
            offsets = [inherited]
    return offsets


def _x_axis_column(form_data: Mapping[str, Any]) -> Any | None:
    """Return a supported x-axis column, excluding legacy granularity.

    ``column_name`` mappings are normalized for old server/native payloads.
    """
    x_axis = form_data.get("x_axis")
    if isinstance(x_axis, str):
        return x_axis if x_axis else None
    if isinstance(x_axis, Mapping):
        if isinstance(column_name := x_axis.get("column_name"), str) and column_name:
            return column_name
        # Frontend SQL adhoc columns remain objects in the QueryObject.
        return x_axis if x_axis else None
    return None


def _frontend_x_axis_column(form_data: Mapping[str, Any]) -> Any | None:
    """Normalize saved physical references before the frontend column predicate."""
    x_axis = _x_axis_column(form_data)
    if isinstance(x_axis, str):
        return x_axis if x_axis else None
    if (
        isinstance(x_axis, Mapping)
        and "sqlExpression" in x_axis
        and "label" in x_axis
        and x_axis.get("expressionType") in {None, "SQL"}
    ):
        return x_axis
    return None


def normalize_time_column(
    form_data: Mapping[str, Any], query: dict[str, Any]
) -> dict[str, Any]:
    """Apply the final shared frontend ``normalizeTimeColumn`` mutator."""
    x_axis = _frontend_x_axis_column(form_data)
    columns = query.get("columns")
    if x_axis is None or not isinstance(columns, list):
        return query

    axis_index: int | None = None
    for index, column in enumerate(columns):
        if isinstance(x_axis, str) and isinstance(column, str) and column == x_axis:
            axis_index = index
            break
        if (
            isinstance(x_axis, Mapping)
            and isinstance(column, Mapping)
            and column.get("sqlExpression") == x_axis.get("sqlExpression")
        ):
            axis_index = index
            break
    if axis_index is None:
        return query

    normalized = dict(query)
    normalized_columns = list(columns)
    grain = (query.get("extras") or {}).get("time_grain_sqla")
    if isinstance(columns[axis_index], Mapping):
        normalized_axis = {
            "columnType": "BASE_AXIS",
            **({"timeGrain": grain} if grain is not None else {}),
            **columns[axis_index],
        }
    else:
        normalized_axis = {
            "columnType": "BASE_AXIS",
            "sqlExpression": x_axis,
            "label": x_axis,
            "expressionType": "SQL",
            "isColumnReference": True,
            **({"timeGrain": grain} if grain is not None else {}),
        }
    normalized_columns[axis_index] = normalized_axis
    normalized["columns"] = normalized_columns
    normalized.pop("is_timeseries", None)
    if str(form_data.get("datasource")).endswith("__semantic_view"):
        keep_saved_axis_grain(normalized, form_data, form_data.get("viz_type"))
    return normalized


def _finalize_query_objects(
    form_data: Mapping[str, Any], queries: list[dict[str, Any]], *, mixed: bool = False
) -> list[dict[str, Any]]:
    """Run shared query-context mutators after every visualization adapter."""
    result: list[dict[str, Any]] = [
        normalize_time_column(form_data, query) for query in queries
    ]
    datasource: object = form_data.get("datasource")
    if isinstance(datasource, str) and not datasource.endswith("__semantic_view"):
        return result
    secondary: object = form_data.get("extra_form_data_b")
    if "dimension_grains_b" in form_data or (
        isinstance(secondary, Mapping) and "dimension_grains" in secondary
    ):
        raise QueryObjectValidationError("Mixed charts share one dimension_grains map.")
    extra: object = form_data.get("extra_form_data")
    overrides: Mapping[str, Any] = extra if isinstance(extra, Mapping) else {}
    if "dimension_grains" not in form_data and "dimension_grains" not in overrides:
        return result
    if (
        mixed
        and form_data.get("x_axis")
        and result[0].get("extras", {}).get("time_grain_sqla")
        != result[1].get("extras", {}).get("time_grain_sqla")
    ):
        raise QueryObjectValidationError(
            "Mixed charts require one grain for the shared axis."
        )
    return _project_dimension_grains(form_data, overrides, result, mixed)


def _project_dimension_grains(
    form_data: Mapping[str, Any],
    overrides: Mapping[str, Any],
    result: list[dict[str, Any]],
    mixed: bool,
) -> list[dict[str, Any]]:
    """Validate saved and override selections before projecting either one."""
    # Mixed has two primary queries. Totals and rollups are projections, not
    # additional selections that can legitimize a stale saved field.
    primary: list[dict[str, Any]] = result if mixed else result[:1]
    selected: set[str] = set().union(
        *(grouping_fields(q.get("columns") or []) for q in primary)
    )
    grains: dict[str, str | None] = {}
    source: Mapping[str, Any]
    for source in (form_data, overrides):
        candidate: object = source.get("dimension_grains", {})
        if not isinstance(candidate, dict) or not candidate.keys() <= selected:
            raise QueryObjectValidationError(
                "dimension_grains requires selected dimensions."
            )
        grains.update(candidate)
    query: dict[str, Any]
    for query in result:
        extras: dict[str, Any] = dict(query.get("extras") or {})
        version: object = form_data.get("semantic_selection_version")
        if isinstance(version, str):
            extras["semantic_selection_version"] = version
        if "dimension_grains" in extras:
            raise QueryObjectValidationError("Supply only one dimension_grains map.")
        projected: dict[str, Any] = project_grains(
            {**extras, "dimension_grains": grains}, query.get("columns") or []
        )
        if projected:
            query["extras"] = projected
    return result


def _x_axis_label(
    form_data: Mapping[str, Any], *, frontend_strict: bool = False
) -> str | None:
    """Mirror getXAxisColumn/getXAxisLabel for explicit and legacy axes."""
    explicit = (
        _frontend_x_axis_column(form_data)
        if frontend_strict
        else _x_axis_column(form_data)
    )
    if explicit:
        return _label(explicit)
    if form_data.get("granularity_sqla"):
        return DTTM_ALIAS
    return None


def _rename_operator(
    form_data: dict[str, Any],
    query: dict[str, Any],
    *,
    x_axis_label: str | None,
) -> dict[str, Any] | None:
    """Mirror the ECharts ``renameOperator`` for Timeseries and Mixed charts."""
    metrics = list(query.get("metrics") or [])
    metric_labels = [_label(metric, metric=True) for metric in metrics]
    series_columns = query.get("series_columns")
    columns = _as_list(
        series_columns if series_columns is not None else query.get("columns")
    )
    time_offsets = _as_list(form_data.get("time_compare"))
    offset_map = _metric_offset_map(form_data, metric_labels)
    is_time_comparison = bool(offset_map)
    truncate_metric = form_data.get("truncate_metric")

    should_rename = (
        bool(metrics)
        and bool(x_axis_label)
        and (
            is_time_comparison
            or (
                (bool(columns) or len(time_offsets) > 1)
                and "truncate_metric" in form_data
                and bool(truncate_metric)
            )
        )
    )
    if not should_rename:
        return None

    renamed: dict[str, str | None] = {}
    comparison_type = form_data.get("comparison_type")
    if is_time_comparison:
        # Tooltip metrics keep their own label at the top level of the pivot, so
        # renaming a shifted column to that label would fail as a duplicate.
        top_level_labels = {
            *metric_labels,
            *(
                _label(metric, metric=True)
                for metric in _as_list(form_data.get("tooltip_metrics"))
            ),
        }
        for metric_with_offset, metric_only in offset_map.items():
            offset_label = next(
                (
                    str(offset)
                    for offset in time_offsets
                    if metric_with_offset.endswith(f"__{offset}")
                ),
                None,
            )
            source = (
                metric_with_offset
                if comparison_type == "values"
                else f"{comparison_type}__{metric_only}__{metric_with_offset}"
            )
            target = (
                f"{metric_only}, {offset_label}" if len(metrics) > 1 else offset_label
            )
            if target not in top_level_labels:
                renamed[source] = target

    if (
        comparison_type not in {"difference", "percentage", "ratio"}
        and len(metrics) == 1
        and not is_time_comparison
    ):
        renamed[metric_labels[0]] = None
    if not renamed:
        return None
    return {
        "operation": "rename",
        "options": {"columns": renamed, "level": 0, "inplace": True},
    }


def _contribution_columns(
    form_data: dict[str, Any], plotted_labels: list[str]
) -> list[str]:
    """
    Labels of the plotted metric columns present when the contribution runs.

    Mirrors the frontend ``contributionOperator``. With a derived comparison
    type, the compare operator drops the original columns and adds one named
    ``<type>__<metric>__<metric>__<offset>`` per metric and offset.
    """
    offset_map = _metric_offset_map(form_data, plotted_labels)
    if not offset_map:
        return plotted_labels
    comparison_type = form_data.get("comparison_type")
    if comparison_type == "values":
        return [*plotted_labels, *offset_map]
    return [
        f"{comparison_type}__{metric}__{metric_with_offset}"
        for metric_with_offset, metric in offset_map.items()
    ]


def _timeseries_post_processing(  # noqa: C901
    form_data: dict[str, Any],
    query: dict[str, Any],
    *,
    x_axis_label: str | None,
    groupby: list[Any],
    mixed: bool,
    sort_metric: Any = None,
) -> tuple[list[dict[str, Any]], list[Any]]:
    """Build the Timeseries/Mixed operator pipeline in frontend order."""
    metric_labels = [_label(value, metric=True) for value in query.get("metrics") or []]
    sort_metric_label = (
        _label(sort_metric, metric=True) if sort_metric is not None else None
    )
    offset_map = _metric_offset_map(form_data, metric_labels)
    time_offsets = _as_list(form_data.get("time_compare")) if offset_map else []
    post_processing: list[dict[str, Any]] = []

    if x_axis_label and metric_labels:
        aggregate_labels = (
            [*offset_map.values(), *offset_map] if offset_map else list(metric_labels)
        )
        if not offset_map and sort_metric_label is not None:
            aggregate_labels.append(sort_metric_label)
        post_processing.append(
            {
                "operation": "pivot",
                "options": {
                    "index": [x_axis_label],
                    "columns": [_label(value) for value in groupby],
                    "aggregates": {
                        label: {"operator": "mean"} for label in aggregate_labels
                    },
                    "drop_missing_columns": not form_data.get(
                        "show_empty_columns", False
                    ),
                },
            }
        )

    if form_data.get("resample_method") and form_data.get("resample_rule"):
        zero_fill = form_data["resample_method"] == "zerofill"
        post_processing.append(
            {
                "operation": "resample",
                "options": {
                    "method": "asfreq" if zero_fill else form_data["resample_method"],
                    "rule": form_data["resample_rule"],
                    "fill_value": 0 if zero_fill else None,
                    **(
                        {"fill_time_range": True}
                        if form_data.get("resample_fill_time_range")
                        else {}
                    ),
                },
            }
        )

    rolling_labels = (
        [*offset_map.values(), *offset_map] if offset_map else metric_labels
    )
    columns_map = {label: label for label in rolling_labels}
    rolling_type = form_data.get("rolling_type")
    if rolling_type == "cumsum":
        post_processing.append(
            {
                "operation": "cum",
                "options": {"operator": "sum", "columns": columns_map},
            }
        )
    elif rolling_type in {"sum", "mean", "std"}:
        post_processing.append(
            {
                "operation": "rolling",
                "options": {
                    "rolling_type": rolling_type,
                    "window": int(form_data.get("rolling_periods") or 1),
                    "min_periods": int(form_data.get("min_periods") or 0),
                    "columns": columns_map,
                },
            }
        )

    comparison_type = form_data.get("comparison_type")
    if offset_map and comparison_type != "values":
        post_processing.append(
            {
                "operation": "compare",
                "options": {
                    "source_columns": list(offset_map.values()),
                    "compare_columns": list(offset_map),
                    "compare_type": comparison_type,
                    "drop_original_columns": True,
                },
            }
        )

    if not mixed and form_data.get("contributionMode"):
        post_processing.append(
            {
                "operation": "contribution",
                "options": {
                    "orientation": form_data["contributionMode"],
                    "time_shifts": time_offsets,
                },
            }
        )

    if rename := _rename_operator(form_data, query, x_axis_label=x_axis_label):
        post_processing.append(rename)

    if not mixed:
        sortable = {
            x_axis_label or "",
            *metric_labels,
            sort_metric_label or "",
        }
        if (
            "x_axis_sort" in form_data
            and "x_axis_sort_asc" in form_data
            and form_data.get("x_axis_sort") in sortable
            and not groupby
        ):
            options: dict[str, Any] = {"ascending": form_data.get("x_axis_sort_asc")}
            if form_data.get("x_axis_sort") == x_axis_label:
                options["is_sort_index"] = True
            else:
                options["by"] = form_data.get("x_axis_sort")
            post_processing.append({"operation": "sort", "options": options})

    post_processing.append({"operation": "flatten"})
    if not mixed and form_data.get("forecastEnabled") and x_axis_label:
        x_axis = _x_axis_column(form_data)
        axis_grain = x_axis.get("timeGrain") if isinstance(x_axis, Mapping) else None
        time_grain = (
            axis_grain
            or (query.get("extras") or {}).get("time_grain_sqla")
            or form_data.get("time_grain_sqla")
            or "P1D"
        )
        post_processing.append(
            {
                "operation": "prophet",
                "options": {
                    "time_grain": time_grain,
                    "periods": int(form_data.get("forecastPeriods") or 0),
                    "confidence_interval": float(
                        form_data.get("forecastInterval") or 0
                    ),
                    "yearly_seasonality": form_data.get("forecastSeasonalityYearly"),
                    "weekly_seasonality": form_data.get("forecastSeasonalityWeekly"),
                    "daily_seasonality": form_data.get("forecastSeasonalityDaily"),
                    "index": x_axis_label,
                },
            }
        )
    return post_processing, time_offsets


def _add_tooltip_metrics(
    form_data: dict[str, Any],
    query: dict[str, Any],
    post_processing: list[dict[str, Any]],
    plotted_labels: list[str],
) -> None:
    """Query the tooltip metrics and carry them, uncomputed, through the pivot."""
    tooltip_metrics = _as_list(form_data.get("tooltip_metrics"))
    if not tooltip_metrics:
        return
    tooltip_labels = [_label(metric, metric=True) for metric in tooltip_metrics]
    query["metrics"] = _deduplicate_fields(
        [*(query.get("metrics") or []), *tooltip_metrics], metric=True
    )
    has_tooltip_only = not set(tooltip_labels).issubset(plotted_labels)
    for operation in post_processing:
        if operation["operation"] == "pivot":
            # With time comparison, the shifted tooltip columns are kept too.
            for label in [
                *tooltip_labels,
                *_metric_offset_map(form_data, tooltip_labels),
            ]:
                operation["options"]["aggregates"].setdefault(
                    label, {"operator": "mean"}
                )
        elif operation["operation"] == "contribution" and has_tooltip_only:
            # Row contribution divides by the sum of every numeric column unless
            # told which to use, so leave tooltip-only metrics out.
            operation["options"]["columns"] = _contribution_columns(
                form_data, plotted_labels
            )


def _timeseries_query(
    form_data: dict[str, Any],
    query: dict[str, Any],
    *,
    supports_tooltip_metrics: bool,
) -> None:
    """
    Apply the Timeseries/Mixed query contract to ``query`` in place.

    Mixed charts ignore ``tooltip_metrics``, as in the frontend. The caller
    decides, because the viz type isn't always part of ``form_data``.
    """
    groupby = _as_list(form_data.get("groupby"))
    x_axis = _x_axis_column(form_data)
    x_axis_label = _x_axis_label(form_data)
    query["columns"] = _deduplicate_fields([*_as_list(x_axis), *groupby])
    query["series_columns"] = groupby
    if not x_axis:
        query["is_timeseries"] = True

    # Timeseries includes its sort-only metric in the SELECT when no series is
    # present. This lets the post-processing sort operator use a metric not
    # otherwise displayed.
    sort_metric = form_data.get("timeseries_limit_metric")
    if isinstance(sort_metric, list):
        sort_metric = next(iter(sort_metric), None)
    if (
        not groupby
        and sort_metric is not None
        and _label(sort_metric, metric=True) == form_data.get("x_axis_sort")
        and _label(sort_metric, metric=True)
        not in {_label(metric, metric=True) for metric in query.get("metrics") or []}
    ):
        extra_metric = sort_metric
    else:
        extra_metric = None
    _normalize_query_orderby(query)
    plotted_labels = [
        _label(metric, metric=True) for metric in query.get("metrics") or []
    ]
    post_processing, time_offsets = _timeseries_post_processing(
        form_data,
        query,
        x_axis_label=x_axis_label,
        groupby=groupby,
        mixed=form_data.get("viz_type") == "mixed_timeseries",
        sort_metric=extra_metric,
    )
    if extra_metric is not None:
        query.setdefault("metrics", []).append(extra_metric)

    if supports_tooltip_metrics:
        _add_tooltip_metrics(form_data, query, post_processing, plotted_labels)
    query["post_processing"] = post_processing
    query["time_offsets"] = time_offsets
    if form_data.get("viz_type") != "mixed_timeseries":
        query["time_compare_full_range"] = bool(
            time_offsets and form_data.get("time_compare_full_range")
        )


def _big_number_queries(
    form_data: dict[str, Any], query: dict[str, Any]
) -> list[dict[str, Any]]:
    """Mirror Big Number with Trendline's one/two-query contract."""
    explicit_x_axis = _frontend_x_axis_column(form_data) or _x_axis_column(form_data)
    time_column = _as_list(explicit_x_axis)
    x_axis_label = (
        _label(explicit_x_axis)
        if explicit_x_axis
        else _x_axis_label(form_data, frontend_strict=True)
    )
    query["columns"] = time_column
    if not time_column:
        query["is_timeseries"] = True
    metric_labels = [_label(value, metric=True) for value in query.get("metrics") or []]
    post_processing: list[dict[str, Any]] = []
    if x_axis_label and metric_labels:
        post_processing.append(
            {
                "operation": "pivot",
                "options": {
                    "index": [x_axis_label],
                    "columns": [],
                    "aggregates": {
                        label: {"operator": "mean"} for label in metric_labels
                    },
                    "drop_missing_columns": not form_data.get(
                        "show_empty_columns", False
                    ),
                },
            }
        )
    if form_data.get("resample_method") and form_data.get("resample_rule"):
        zero_fill = form_data["resample_method"] == "zerofill"
        post_processing.append(
            {
                "operation": "resample",
                "options": {
                    "method": "asfreq" if zero_fill else form_data["resample_method"],
                    "rule": form_data["resample_rule"],
                    "fill_value": 0 if zero_fill else None,
                    **(
                        {"fill_time_range": True}
                        if form_data.get("resample_fill_time_range")
                        else {}
                    ),
                },
            }
        )
    rolling_type = form_data.get("rolling_type")
    columns_map = {label: label for label in metric_labels}
    if rolling_type == "cumsum":
        post_processing.append(
            {"operation": "cum", "options": {"operator": "sum", "columns": columns_map}}
        )
    elif rolling_type in {"sum", "mean", "std"}:
        post_processing.append(
            {
                "operation": "rolling",
                "options": {
                    "rolling_type": rolling_type,
                    "window": int(form_data.get("rolling_periods") or 1),
                    "min_periods": int(form_data.get("min_periods") or 0),
                    "columns": columns_map,
                },
            }
        )
    post_processing.append({"operation": "flatten"})
    query["post_processing"] = post_processing
    queries = [query]
    if form_data.get("aggregation") == "raw":
        overall = dict(query)
        overall.update(
            {
                "columns": [],
                "is_timeseries": False,
                "post_processing": [],
            }
        )
        queries.append(overall)
    return queries


def _align_table_grain(form: dict[str, Any], query: dict[str, Any]) -> None:
    """Match the dashboard grain already placed on the selected time field."""
    override: object = form.get("extra_form_data")
    if not isinstance(override, Mapping) or not (query.get("extras") or {}).get(
        "time_grain_sqla"
    ):
        return
    field: object = query.get("granularity")
    axis: Any
    for axis in query["columns"]:
        if (
            isinstance(axis, dict)
            and axis.get("isColumnReference")
            and axis.get("timeGrain")
            and axis["timeGrain"] == override.get("time_grain_sqla")
            and (not field or field == axis.get("sqlExpression"))
        ):
            query["extras"]["time_grain_sqla"] = axis["timeGrain"]
            return


def _table_queries(  # noqa: C901
    form_data: dict[str, Any], query: dict[str, Any]
) -> list[dict[str, Any]]:
    if is_raw_query_mode(form_data):
        # The extractor already applies the raw-mode contract, including native
        # ``order_by_cols`` parsing. Do not synthesize metric ordering.
        query["columns"] = list(
            form_data.get("all_columns") or form_data.get("columns") or []
        )
        if raw_orderby := orderby_from_form_data(form_data, [], "table"):
            query["orderby"] = raw_orderby
        else:
            query.pop("orderby", None)
        return [query]

    metrics = list(query.get("metrics") or [])
    query["columns"] = _table_temporalized_columns(
        form_data, list(query.get("columns") or [])
    )
    if str(form_data.get("datasource")).endswith("__semantic_view"):
        _align_table_grain(form_data, query)
    percent_metrics = _as_list(form_data.get("percent_metrics"))
    for metric in percent_metrics:
        if _label(metric, metric=True) not in {
            _label(existing, metric=True) for existing in metrics
        }:
            metrics.append(metric)
    query["metrics"] = metrics
    query["orderby"] = orderby_from_form_data(form_data, metrics, "table")
    post_processing: list[dict[str, Any]] = []
    resolved_offsets = _table_time_offsets(form_data)
    comparison_enabled = (
        form_data.get("comparison_type") in _TIME_COMPARISON_TYPES
        and bool(metrics)
        and bool(_as_list(form_data.get("time_compare")))
    )
    contribution: dict[str, Any] | None = None
    if percent_metrics:
        base_labels = [_label(metric, metric=True) for metric in percent_metrics]
        labels = [
            label
            for metric_label in base_labels
            for label in (
                [
                    metric_label,
                    *(f"{metric_label}__{offset}" for offset in resolved_offsets),
                ]
                if comparison_enabled
                else [metric_label]
            )
        ]
        labels = remove_duplicates(labels)
        contribution = {
            "operation": "contribution",
            "options": {
                "columns": labels,
                "rename_columns": [f"%{label}" for label in labels],
            },
        }
        post_processing.append(contribution)

    metric_labels = [_label(metric, metric=True) for metric in metrics]
    offset_map = _metric_offset_map(form_data, metric_labels, resolved_offsets)
    time_offsets = resolved_offsets if offset_map else []
    if offset_map and form_data.get("comparison_type") != "values":
        post_processing.append(
            {
                "operation": "compare",
                "options": {
                    "source_columns": list(offset_map.values()),
                    "compare_columns": list(offset_map),
                    "compare_type": form_data.get("comparison_type"),
                    "drop_original_columns": True,
                },
            }
        )
    if post_processing:
        query["post_processing"] = post_processing
    else:
        query.pop("post_processing", None)
    query["time_offsets"] = time_offsets

    is_download = form_data.get("result_format") in {"csv", "xlsx"} or (
        form_data.get("result_format") == "json"
        and form_data.get("result_type") == "results"
    )
    if is_download:
        if form_data.get("row_limit") is not None:
            query["row_limit"] = int(form_data["row_limit"])
        query["row_offset"] = 0
    elif form_data.get("server_pagination"):
        page_size = int(form_data.get("server_page_length") or 0)
        configured_limit = int(query.get("row_limit") or 0)
        query["row_limit"] = (
            min(page_size, configured_limit)
            if page_size > 0 and configured_limit
            else configured_limit or page_size
        )
        query["row_offset"] = 0

    # The summary row is a display feature: a CSV or Excel export skips its query so a
    # plain export is one file (several queries are bundled into a zip). The all-records
    # query stays: the contribution step uses it as the denominator for the percent
    # metrics, so skipping it would compute them over only the exported rows. Mirrors
    # the Table plugin's buildQuery.
    is_file_export = form_data.get("result_format") in {"csv", "xlsx"}
    queries = [query]
    # 0 (no row limit) asks for the effective limit: the server resolves it for
    # the window query and sets the page's declared window to match.
    window_row_limit = int(form_data.get("row_limit") or 0)
    if (
        contribution
        and form_data.get("server_pagination")
        and not is_download
        and (form_data.get("percent_metric_calculation") or "row_limit") == "row_limit"
    ):
        # "Row limit" percentages are shares of the first `row_limit` rows, and
        # a paged request holds one page of them: declare that window on the
        # page's rule and ask for the percent metrics' totals over it. The
        # summary row keeps the undeclared rule. Mirrors the Table plugin's
        # buildQuery.
        page_contribution = {
            **contribution,
            "options": {
                **contribution["options"],
                "window_row_limit": window_row_limit,
            },
        }
        query["post_processing"] = [
            page_contribution if rule is contribution else rule
            for rule in query["post_processing"]
        ]
        window_totals = dict(query)
        window_totals.update(
            {
                "metrics": percent_metrics,
                "row_limit": window_row_limit,
                "row_offset": 0,
                "post_processing": [],
                "is_window_totals": True,
            }
        )
        queries.append(window_totals)
    if form_data.get("percent_metric_calculation") == "all_records" and percent_metrics:
        all_records = dict(query)
        all_records.update(
            {
                "columns": [],
                "metrics": percent_metrics,
                "post_processing": [],
                "row_limit": 0,
                "row_offset": 0,
                "orderby": [],
                "is_timeseries": False,
            }
        )
        queries.append(all_records)
    if not is_file_export and form_data.get("show_totals") and metrics:
        totals_aggregate = form_data.get("totals_aggregate")
        if totals_aggregate not in {"SUM", "AVG"}:
            totals_aggregate = None
        totals_metrics = [
            {
                **metric,
                "aggregate": totals_aggregate,
            }
            if totals_aggregate
            and isinstance(metric, dict)
            and metric.get("expressionType") == "SIMPLE"
            else metric
            for metric in metrics
        ]
        totals = dict(query)
        totals.update(
            {
                "columns": [],
                "metrics": totals_metrics,
                "row_limit": 0,
                "row_offset": 0,
                "post_processing": [contribution] if contribution else [],
            }
        )
        totals.pop("order_desc", None)
        totals.pop("orderby", None)
        queries.append(totals)
    if form_data.get("server_pagination") and not is_download:
        rowcount = dict(query)
        rowcount.update(
            {
                "time_offsets": [],
                "row_limit": int(form_data.get("row_limit") or 0),
                "row_offset": 0,
                "post_processing": [],
                "is_rowcount": True,
            }
        )
        queries.insert(1, rowcount)
    return queries


def _sankey_query(form_data: dict[str, Any], query: dict[str, Any]) -> None:
    """Mirror ``plugin-chart-echarts/src/Sankey/buildQuery.ts``.

    The query groups by the source and target node columns (Explore-saved
    charts carry them only as ``source``/``target``, not ``groupby``). The
    metric comes first in the ordering (descending) only when
    ``sort_by_metric`` is set; source and target always follow, ascending.
    Ordering applies only when the effective row limit is set, otherwise the
    query keeps its base ordering.
    """
    nodes = [col for key in ("source", "target") if (col := form_data.get(key))]
    if nodes:
        query["columns"] = nodes
    orderby: list[list[Any]] = []
    if form_data.get("sort_by_metric") and (metric := form_data.get("metric")):
        orderby.append([metric, False])
    orderby.extend([col, True] for col in nodes)
    if query.get("row_limit") and orderby:
        query["orderby"] = orderby


def _radar_query(form_data: dict[str, Any], query: dict[str, Any]) -> None:
    """Mirror ``plugin-chart-echarts/src/Radar/buildQuery.ts``.

    Orders by ``series_limit_metric``, else the first metric, always descending:
    the frontend ignores ``order_desc`` (and ``timeseries_limit_metric``) here.
    """
    metric = next(iter(_as_list(form_data.get("series_limit_metric"))), None) or next(
        iter(query.get("metrics") or []), None
    )
    if metric:
        query["orderby"] = [[metric, False]]


def _word_cloud_query(form_data: dict[str, Any], query: dict[str, Any]) -> None:
    """Mirror ``plugin-chart-word-cloud/src/plugin/buildQuery.ts``.

    The ``series`` control is the grouping column (shared ``series`` alias). With
    a non-zero row limit, order by the metric descending when ``sort_by_metric``
    is set, then by the series ascending unless ``sort_by_series`` is false.
    """
    metric, series = form_data.get("metric"), form_data.get("series")
    orderby: list[list[Any]] = []
    if form_data.get("sort_by_metric") and metric:
        orderby.append([metric, False])
    if form_data.get("sort_by_series") is not False and series:
        orderby.append([series, True])
    if query.get("row_limit") not in (None, 0) and orderby:
        query["orderby"] = orderby


def _treemap_query(form_data: dict[str, Any], query: dict[str, Any]) -> None:
    """Apply Treemap's bounded metric and hierarchy ordering contract."""
    hierarchy = _as_list(form_data.get("groupby"))
    metric = form_data.get("metric")
    query["columns"] = hierarchy
    query["metrics"] = [metric] if metric is not None else []
    granularity = form_data.get("granularity", form_data.get("granularity_sqla"))
    if granularity is not None:
        query["granularity"] = granularity
    ordering = [[metric, False]] if form_data.get("sort_by_metric") and metric else []
    ordering.extend(
        [column, True] for column in hierarchy if isinstance(column, str) and column
    )
    try:
        bounded = float(query.get("row_limit") or 0) != 0
    except (ValueError, TypeError):
        bounded = True
    query.pop("orderby", None)
    if bounded and ordering:
        query["orderby"] = ordering


def _bubble_query(form_data: dict[str, Any], query: dict[str, Any]) -> None:
    """Preserve Bubble's entity/series roles and explicit sort-metric direction."""
    query["columns"] = _deduplicate_fields(
        [*_as_list(form_data.get("entity")), *_as_list(form_data.get("series"))]
    )
    query.pop("orderby", None)
    if sort_metric := next(iter(_as_list(form_data.get("orderby"))), None):
        query["orderby"] = [[sort_metric, not _sort_descending(query)]]


def _entity_map_query(
    form_data: dict[str, Any], query: dict[str, Any], *, world_map: bool
) -> None:
    """Group World/Country Map queries by their ``entity`` role.

    Mirrors the World Map and Country Map ``buildQuery`` transforms: the
    ``entity`` control is the only grouping column, Country Map selects one
    ``metric``, and World Map adds a distinct ``secondary_metric`` and orders by
    the primary metric only when ``sort_by_metric`` is enabled.
    """
    entity = form_data.get("entity")
    query["columns"] = [entity] if entity else []
    metric = form_data.get("metric")
    metrics = [metric] if metric else []
    if world_map:
        secondary_metric = form_data.get("secondary_metric")
        if secondary_metric and (
            not metric
            or _label(secondary_metric, metric=True) != _label(metric, metric=True)
        ):
            metrics.append(secondary_metric)
        query.pop("orderby", None)
        if form_data.get("sort_by_metric") and metric:
            query["orderby"] = [[metric, False]]
    query["metrics"] = metrics


def build_query_objects_from_form_data(  # noqa: C901
    form_data: dict[str, Any],
    *,
    viz_type: str | None = None,
    row_limit: int | None = None,
    order_desc: bool | None = None,
    filters_prepared: bool = False,
    secondary_form_data: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Build frontend-equivalent QueryObject dictionaries from form data.

    Every real MCP product path and the legacy common fallback share this
    extractor and the chart adapters below. This prevents compile/SQL/preview
    and saved/fallback data paths from silently selecting different fields.
    """
    effective_viz = viz_type or str(form_data.get("viz_type") or "")
    extraction_form_data = form_data
    if is_raw_query_mode(form_data):
        # ``extractQueryFields`` is strict, while the legacy server fallback has
        # always kept old saved tables executable by dropping malformed order
        # entries. Normalize that bounded raw-table input before invoking the
        # shared extractor; valid entries still use the centralized contract.
        extraction_form_data = {
            **form_data,
            "query_mode": "raw",
            "order_by_cols": orderby_from_form_data(form_data, [], effective_viz),
        }
    query = _base_query_object(
        extraction_form_data,
        row_limit=row_limit,
        order_desc=order_desc,
        filters_prepared=filters_prepared,
    )

    if effective_viz in {"table", "ag-grid-table"}:
        return _finalize_query_objects(form_data, _table_queries(form_data, query))
    if effective_viz == "histogram_v2":
        _histogram_query(form_data, query)
    elif effective_viz == "box_plot":
        _box_plot_query(form_data, query)
    elif effective_viz == "pivot_table_v2":
        _pivot_query(form_data, query)
    elif effective_viz == "waterfall":
        _waterfall_query(form_data, query)
    elif effective_viz in {"gantt", "gantt_chart"}:
        _gantt_query(form_data, query)
    elif effective_viz.startswith("echarts_timeseries") or effective_viz in {
        "echarts_area",
        "mixed_timeseries",
    }:
        _timeseries_query(
            form_data,
            query,
            supports_tooltip_metrics=effective_viz != "mixed_timeseries",
        )
    elif effective_viz == "big_number":
        return _finalize_query_objects(form_data, _big_number_queries(form_data, query))
    elif effective_viz == "big_number_total":
        query["columns"] = []
    elif effective_viz == "handlebars":
        _normalize_query_orderby(query)
    elif effective_viz == "pie":
        if form_data.get("sort_by_metric") and form_data.get("metric") is not None:
            query["orderby"] = [[form_data["metric"], False]]
        query["post_processing"] = _pie_contribution_post_processing(
            list(query.get("metrics") or [])
        )
    elif effective_viz in {"gauge_chart", "funnel"}:
        if form_data.get("sort_by_metric") and form_data.get("metric") is not None:
            query["orderby"] = [[form_data["metric"], False]]
    elif effective_viz == "treemap_v2":
        _treemap_query(form_data, query)
    elif effective_viz == "sankey_v2":
        _sankey_query(form_data, query)
    elif effective_viz == "radar":
        _radar_query(form_data, query)
    elif effective_viz == "word_cloud":
        _word_cloud_query(form_data, query)
    elif effective_viz == "sunburst_v2":
        _sunburst_temporal_grain(form_data, query)
        if not form_data.get("sort_by_metric"):
            query["orderby"] = []
        elif form_data.get("metric") is not None:
            query["orderby"] = [[form_data["metric"], False]]
    elif effective_viz in {"bubble", "bubble_v2"}:
        _bubble_query(form_data, query)
    elif effective_viz in {"world_map", "country_map"}:
        _entity_map_query(form_data, query, world_map=effective_viz == "world_map")
    elif effective_viz == "ag-grid-pivot-table":
        query["columns"] = _temporalized_columns(
            form_data, _as_list(form_data.get("groupby"))
        )

    elif not query.get("orderby"):
        # Unadapted visualizations retain the legacy top-N ordering fallback.
        # Handled adapters may deliberately leave ordering empty.
        query["orderby"] = orderby_from_form_data(
            form_data, list(query.get("metrics") or []), effective_viz
        )

    if effective_viz != "mixed_timeseries":
        return _finalize_query_objects(form_data, [query])

    secondary = secondary_form_data or retain_mixed_timeseries_secondary_form_data(
        form_data
    )
    # Query A's saved ordering references metrics query B may not select, so the
    # secondary series orders by ``orderby_b`` or not at all.
    if (orderby_b := form_data.get("orderby_b")) is not None:
        secondary["orderby"] = orderby_b
    elif "orderby_b" not in form_data:
        secondary.pop("orderby", None)
    query_b = _base_query_object(
        secondary,
        row_limit=row_limit,
        order_desc=None,
        filters_prepared=filters_prepared,
    )
    # The shared x-axis is deliberately sourced from the complete form data;
    # Query B's suffixed vocabulary does not include an independent x-axis.
    secondary["x_axis"] = form_data.get("x_axis")
    _timeseries_query(secondary, query_b, supports_tooltip_metrics=False)
    return _finalize_query_objects(form_data, [query, query_b], mixed=True)


def build_query_context_from_form_data(
    form_data: dict[str, Any],
    datasource: dict[str, Any],
    viz_type: str | None = None,
) -> dict[str, Any]:
    """
    Build a query-context payload (the JSON shape ``ChartDataQueryContextSchema``
    loads) from a chart's form data and datasource reference.

    :param form_data: The chart's saved ``params`` parsed to a dict.
    :param datasource: ``{"id": <int>, "type": "table"}`` datasource reference.
    :param viz_type: The chart's viz type, used for viz-specific handling.
    :returns: A query-context dict with the frontend-equivalent query count.
    """
    if viz_type == "sunburst_v2":
        # Sunburst's typed/native contract rejects SIMPLE HAVING because the
        # frontend query mapper ignores it and a QueryObject filter would turn
        # it into WHERE. Validate before the export-compatible where-only pass.
        adhoc_filters_to_query_filters(form_data.get("adhoc_filters", []))

    # Export resolves the source separately; saved controls can predate a switch.
    controls: dict[str, Any] = form_data
    if datasource.get("type") and "id" in datasource:
        controls = {
            **form_data,
            "datasource": f"{datasource['id']}__{datasource['type']}",
        }
    queries: list[dict[str, Any]] = build_query_objects_from_form_data(
        controls, viz_type=viz_type
    )
    # The legacy export fallback has always sent an explicit no-filter range.
    # Keep that stable while MCP's direct QueryObject path may omit the field,
    # matching JSON.stringify's handling of frontend ``undefined``. A query whose
    # range lives in a TEMPORAL_RANGE filter gets none, as from the frontend:
    # the server copies any ``time_range`` over that filter's range.
    for query in queries:
        if not any(
            filter_.get("op") == "TEMPORAL_RANGE"
            for filter_ in query.get("filters") or []
        ):
            query.setdefault("time_range", "No filter")
        query.setdefault("orderby", [])

    return {
        "datasource": datasource,
        "queries": queries,
        "form_data": form_data,
    }
