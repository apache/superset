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

import copy
import logging
import re
import time
from collections.abc import Callable, Sequence
from contextlib import nullcontext
from datetime import timedelta
from functools import partial
from typing import Any, cast, ClassVar, TYPE_CHECKING

import pandas as pd
import pyarrow as pa
from flask import current_app, g
from flask_babel import gettext as _
from jinja2.exceptions import TemplateError
from pandas.api.types import infer_dtype

from superset.charts.data.form_data import set_checked_form_data
from superset.common.chart_data import ChartDataResultFormat, ChartDataResultType
from superset.common.chart_data_timing import (
    QueryAcquisitionResult,
    QueryAcquisitionTiming,
    QueryContextExecutionResult,
)
from superset.common.db_query_status import QueryStatus
from superset.common.grouping_sets import grouping_marker_label
from superset.common.query_actions import (
    get_query_results_with_timing,
    prepare_query_object,
    validate_raw_row_support,
)
from superset.common.utils.query_cache_manager import QueryCacheManager
from superset.common.utils.time_range_utils import (
    get_dataset_now,
    get_since_until_from_time_range,
    get_time_range_from_filters,
)
from superset.connectors.sqla.models import SqlaTable
from superset.constants import (
    CACHE_DISABLED_TIMEOUT,
    CacheRegion,
)
from superset.daos.annotation_layer import AnnotationLayerDAO
from superset.daos.chart import ChartDAO
from superset.dataframe import df_to_records
from superset.db_engine_specs.base import reuse_discovered_default_schema
from superset.errors import SupersetErrorType
from superset.exceptions import (
    CacheLoadError,
    QueryObjectValidationError,
    QueryObjectValidationMessage,
    SemanticResultCompletenessError,
    SupersetException,
    SupersetGenericDBErrorException,
    SupersetSecurityException,
    SupersetTemplateException,
    TimeOffsetQueryFailedException,
)
from superset.explorables.base import Explorable
from superset.extensions import cache_manager, feature_flag_manager, security_manager
from superset.models.core import track_default_schema_cache_reads
from superset.models.helpers import ExploreMixin, QueryResult
from superset.models.sql_lab import Query
from superset.semantic_layers.exceptions import (
    SemanticLayerExecutionError,
    SemanticLayerQueryRejectedError,
)
from superset.semantic_layers.models import SemanticView
from superset.superset_typing import AdhocColumn, AdhocMetric, Column
from superset.tasks.query_cancel import (
    cancellable_chart_query,
    chart_query_cancel_requested,
    chart_query_run,
)
from superset.time_range_limits.enforcement import (
    apply_request_dashboard,
    check_query_context_date_ranges,
    mark_interval_overlap,
    request_dashboard,
)
from superset.time_range_limits.policy import (
    FEATURE_FLAG,
    TimeRangeLimitError,
    TimeRangeLimitsUnavailableError,
)
from superset.time_range_limits.telemetry import limit_scope
from superset.utils import csv, excel, json
from superset.utils.cache import (
    default_data_cache_timeout,
    generate_cache_key,
    set_and_log_cache,
)
from superset.utils.cache_keys import embedded_guest_cache_key
from superset.utils.core import (
    ANNOTATION_SOURCE_TYPES_WITH_CHART_REFERENCE,
    AnnotationType,
    DatasourceType,
    DTTM_ALIAS,
    error_msg_from_exception,
    FilterOperator,
    GenericDataType,
    get_column_name,
    get_column_names_from_columns,
    get_column_names_from_metrics,
    get_user_email,
    get_user_id,
    get_username,
    is_adhoc_column,
    is_adhoc_metric,
)
from superset.utils.fetch_memory_cap import fetch_memory_cap_disabled
from superset.utils.pandas_postprocessing.utils import unescape_separator
from superset.utils.timing_metrics import (
    chart_tags,
    elapsed_ms,
    emit_incr,
    emit_timing,
    NANOSECONDS_PER_MILLISECOND,
    now_ns,
    timed,
)

if TYPE_CHECKING:
    from sqlalchemy.engine import Engine

    from superset.common.query_context import QueryContext
    from superset.common.query_object import QueryObject
    from superset.daos.datasource import Datasource
    from superset.db_engine_specs.base import BaseEngineSpec
    from superset.models.dashboard import Dashboard
    from superset.models.slice import Slice

logger = logging.getLogger(__name__)

# Two row and two column dimensions with totals and subtotals can need
# (2 + 1) * (2 + 1) rollup levels. Requests with more levels are refused.
MAX_SEMANTIC_PIVOT_LEVELS: int = 9
MAX_SEMANTIC_PIVOT_ROWS_PER_LEVEL: int = 10000


def _window_rules(post_processing: Any) -> list[dict[str, Any]]:
    """The ``contribution`` rules that declare a row-limit window."""
    return [
        rule
        for rule in post_processing or []
        if isinstance(rule, dict)
        and rule.get("operation") == "contribution"
        and (rule.get("options") or {}).get("window_row_limit") is not None
    ]


def sums_window_natively(datasource: Any) -> bool:
    """Whether the datasource sums a window in SQL, over its percentage metrics
    only. A SQL query's groups do not depend on the metrics it selects; other
    datasources' window reads also select their pages' metrics."""
    return isinstance(datasource, ExploreMixin)


def declares_window(query: QueryObject) -> bool:
    """Whether the query is one page of a paged "Row limit" percentage chart."""
    return bool(_window_rules(getattr(query, "post_processing", None)))


def _wire_window_totals(
    queries: list[QueryObject],
    cache_values: dict[str, Any],
    window_idx: int,
    select_page_metrics: bool = False,
) -> list[int]:
    """Give every page that declares a window the window-totals query.

    The declared ``window_row_limit`` is set to the window query's own
    (processed) ``row_limit`` on both the ``QueryObject`` and its
    ``cache_values`` entry, so each page's cache key names the window its
    shares were computed over -- also when a caller overrode the limits or the
    server capped them. The window's metrics are set the same way, as
    ``window_metrics``: the page's shares divide by their sums, so pages over
    windows with other metrics get other keys. They are stored by definition,
    in the window's own order, since a series limit without a metric of its own
    ranks the window's groups by its first metric.

    With ``select_page_metrics``, the window also selects its pages' metrics,
    on the ``QueryObject`` and in its ``cache_values`` entry: where the groups
    a read returns depend on the metrics it selects (a semantic view over
    several facts), only the page's metrics give the page's groups. One window
    serves every page of a request, so pages that select different metrics are
    refused: any one page's metrics would give another page the wrong groups.
    Pages are compared by metric definition, since different metrics can share
    a label. The window takes the last page's metric order, so the same pages
    in another order can read it under another cache key.
    """
    window = queries[window_idx]
    limit = window.row_limit
    raw_queries = cache_values.get("queries", [])
    raw_window = raw_queries[window_idx] if window_idx < len(raw_queries) else None
    if select_page_metrics:
        page_metric_sets = {
            frozenset(
                json.dumps(metric, sort_keys=True) for metric in query.metrics or []
            )
            for index, query in enumerate(queries)
            if index != window_idx and declares_window(query)
        }
        if len(page_metric_sets) > 1:
            raise QueryObjectValidationError(
                _(
                    "Percentages over the row limit on this datasource need "
                    "every page of the request to select the same metrics."
                )
            )
    # The window's metrics before this call widens them. Normalization runs
    # more than once per request, so on a later run they already hold the
    # page's metrics; widening again gives the same window.
    base_metrics = (
        list(zip(window.metrics or [], window.metric_names, strict=True))
        if select_page_metrics
        else []
    )
    pages: list[int] = []
    for index, query in enumerate(queries):
        if index == window_idx or not declares_window(query):
            continue
        raw = raw_queries[index] if index < len(raw_queries) else None
        for rule in [
            *_window_rules(query.post_processing),
            *_window_rules(
                raw.get("post_processing") if isinstance(raw, dict) else None
            ),
        ]:
            rule["options"]["window_row_limit"] = limit
        pages.append(index)
        if select_page_metrics:
            # The page's metrics in the page's order, then any percentage
            # metric the page does not show.
            page_labels = set(query.metric_names)
            window.metrics = [
                *(query.metrics or []),
                *(metric for metric, label in base_metrics if label not in page_labels),
            ]
            if isinstance(raw_window, dict):
                raw_window["metrics"] = list(window.metrics)
    # Stamped after the loop: with ``select_page_metrics`` the window's final
    # metrics are known only once every page has widened it.
    window_metrics = list(window.metrics or [])
    for index in pages:
        raw = raw_queries[index] if index < len(raw_queries) else None
        for rule in [
            *_window_rules(queries[index].post_processing),
            *_window_rules(
                raw.get("post_processing") if isinstance(raw, dict) else None
            ),
        ]:
            rule["options"]["window_metrics"] = window_metrics
    return pages


def normalize_contribution_totals(
    queries: list[QueryObject],
    cache_values: dict[str, Any],
    select_page_metrics: bool = False,
) -> tuple[list[int], int | None]:
    """Identify contribution queries and normalize the totals query in place.

    Returns the indices of queries whose contribution post-processing needs a
    shared totals row, and the index of the totals query itself (or ``None``).

    Two kinds of totals query exist:

    - A window-totals query (``is_window_totals``) sums the first ``row_limit``
      rows. It serves only the contribution queries that declare a
      ``window_row_limit``: the pages of a paged chart in "Row limit" mode.
      Its ``row_limit`` is the window, so it is kept.
    - Otherwise the first query with metrics, no columns and no
      post-processing is an "All records" totals query. It serves every
      contribution query that declares no window, and its ``row_limit`` is
      cleared on both the ``QueryObject`` and the matching ``cache_values``
      entry so cache keys align with cached results.

    A page declaring a window without a window-totals query is given no
    totals, and its contribution step then refuses rather than dividing by the
    page alone. Shared by ``QueryContext`` and ``QueryContextProcessor`` so the
    two stay in lockstep.
    """
    window_idx = next(
        (
            index
            for index, query in enumerate(queries)
            if getattr(query, "is_window_totals", False)
        ),
        None,
    )
    if window_idx is not None:
        pages = _wire_window_totals(
            queries, cache_values, window_idx, select_page_metrics
        )
        return pages, window_idx

    queries_needing_totals: list[int] = []
    totals_idx: int | None = None

    for index, query in enumerate(queries):
        if not declares_window(query) and any(
            pp.get("operation") == "contribution"
            for pp in getattr(query, "post_processing", None) or []
        ):
            queries_needing_totals.append(index)

        if (
            totals_idx is None
            and not query.columns
            and query.metrics
            and not query.post_processing
        ):
            totals_idx = index

    if queries_needing_totals and totals_idx is not None:
        queries[totals_idx].row_limit = None
        raw_queries = cache_values.get("queries", [])
        if totals_idx < len(raw_queries) and isinstance(raw_queries[totals_idx], dict):
            raw_queries[totals_idx]["row_limit"] = None

    return queries_needing_totals, totals_idx


def window_totals_frame(
    df: pd.DataFrame, labels: Sequence[str], strict: bool = True
) -> pd.DataFrame:
    """Sum each metric column of a window into a single row.

    Mirrors how ``contribution`` totals the rows it is given (nulls count as
    zero), after converting object columns to numbers: semantic views return
    nullable integers as Python objects, some drivers return ``Decimal`` or
    numeric strings. A missing or non-numeric metric is refused, since it
    would otherwise give a 0% share without any error. An empty window sums to
    zero.

    With ``strict`` off, a non-numeric metric is left out instead: a window
    that also selects its pages' other metrics cannot tell them from the
    percentage metrics, and the page's ``contribution`` step refuses a
    percentage metric with no total.
    """
    if df.empty:
        return pd.DataFrame([dict.fromkeys(labels, 0)], columns=list(labels))
    if missing := [label for label in labels if label not in df.columns]:
        raise QueryObjectValidationError(
            _(
                "Cannot compute percentages over the row limit: the result has "
                "no %(columns)s column.",
                columns=", ".join(missing),
            )
        )
    sums: dict[str, Any] = {}
    for label in labels:
        try:
            values = pd.to_numeric(df[label])
        except (TypeError, ValueError) as ex:
            if not strict:
                continue
            raise QueryObjectValidationError(
                _(
                    "Cannot compute percentages over the row limit: %(column)s "
                    "is not numeric.",
                    column=label,
                )
            ) from ex
        sums[label] = values.sum()
    return pd.DataFrame([sums], columns=list(sums))


def is_summable(series: pd.Series) -> bool:
    """
    Whether a column holds values the contribution totals can be summed over.

    A dtype-kind test alone is not enough. `decimal.Decimal` metrics -- how
    drivers such as psycopg2 hand back NUMERIC/DECIMAL columns -- are stored
    with an object dtype, so they fall outside the numeric kinds even though
    they sum and divide perfectly well. Omitting them leaves the totals
    dictionary without an entry for the metric, and `contribution()` then
    reads back `None` and writes a zero contribution instead of the real
    percentage.
    """
    if series.dtype.kind in "biufc":
        return True
    return infer_dtype(series, skipna=True) == "decimal"


def _resolve_override(overrides: dict[str, Any], key: str, inherited: Any) -> Any:
    """Return the value an annotation layer override resolves to.

    An absent key means "no override". A key stored as ``None`` means
    "inherit from the host chart", which is what the layer popover checkboxes
    write, and resolves to ``inherited``. Any other value is used as given.
    """
    if key not in overrides:
        return None
    value = overrides[key]
    return inherited if value is None else value


def _host_time_range(host_query: QueryObject | None) -> str | None:
    """Return the host chart's time range expression, or ``None`` without one."""
    if host_query is None:
        return None
    has_temporal_filter = any(
        flt.get("op") == FilterOperator.TEMPORAL_RANGE for flt in host_query.filter
    )
    if not host_query.time_range and not has_temporal_filter:
        return None
    return get_time_range_from_filters(
        host_query.time_range, host_query.filter, host_query.columns
    )


def _host_time_grain(host_query: QueryObject | None) -> str | None:
    """Return the host chart's time grain, or ``None`` when it has none.

    Charts with a generic x-axis carry the grain on their BASE_AXIS column;
    legacy charts carry it in ``extras["time_grain_sqla"]``.
    """
    if host_query is None:
        return None
    for column in host_query.columns:
        if is_adhoc_column(column) and column.get("columnType") == "BASE_AXIS":
            if grain := column.get("timeGrain"):
                return grain
    return host_query.extras.get("time_grain_sqla")


def _apply_time_range(
    query_context: QueryContext, time_range: str, annotation_layer: dict[str, Any]
) -> None:
    """Run every query of an annotation source chart over ``time_range``.

    Mirrors ``QueryContextFactory._apply_filters``: the range is written to
    ``time_range`` and to every TEMPORAL_RANGE filter, which is where charts
    with a generic x-axis read it, and ``from_dttm``/``to_dttm`` are
    recomputed for charts on the legacy ``granularity`` path. A source query
    without a TEMPORAL_RANGE filter gets one on the layer's time column when
    that column belongs to the source dataset.

    An Interval layer whose start (``timeColumn``) and end
    (``intervalEndColumn``) columns both belong to the source dataset keeps
    every interval that overlaps the range instead: its TEMPORAL_RANGE
    filters on those two columns are replaced by ``start < until`` and
    ``end >= since``, so an interval that begins before the range and runs
    into it is not dropped.
    """
    column_names = query_context.datasource.column_names
    time_column = annotation_layer.get("timeColumn")
    end_column = annotation_layer.get("intervalEndColumn")
    interval_columns = (
        (time_column, end_column)
        if annotation_layer.get("annotationType") == AnnotationType.INTERVAL
        and isinstance(time_column, str)
        and isinstance(end_column, str)
        and time_column in column_names
        and end_column in column_names
        else None
    )
    for query_object in query_context.queries:
        query_object.time_range = time_range
        query_object.folded_time_range_filters = []
        if interval_columns:
            _apply_interval_overlap(query_object, *interval_columns)
            continue
        temporal_filters = [
            flt
            for flt in query_object.filter
            if flt.get("op") == FilterOperator.TEMPORAL_RANGE
        ]
        if temporal_filters:
            for flt in temporal_filters:
                flt["val"] = time_range
        elif isinstance(time_column, str) and time_column in column_names:
            query_object.filter.append(
                {
                    "col": time_column,
                    "op": FilterOperator.TEMPORAL_RANGE,
                    "val": time_range,
                }
            )
        else:
            logger.debug(
                "Annotation source query has no TEMPORAL_RANGE filter and the "
                "layer time column %r is not a column of the source dataset; "
                "no time range filter was added",
                time_column,
            )
        query_object.from_dttm, query_object.to_dttm = get_since_until_from_time_range(
            time_range,
            query_object.time_shift,
            query_object.extras,
            now=get_dataset_now(query_object.datasource),
        )


def _apply_interval_overlap(
    query_object: QueryObject, start_column: str, end_column: str
) -> None:
    """Filter an Interval source query on overlap with its ``time_range``.

    Each bound becomes a one-sided TEMPORAL_RANGE filter, so the source
    dataset's own date handling still applies. They replace the filters on
    the start and end columns only; a TEMPORAL_RANGE filter on any other
    column is the source chart's own and is kept. The bounds are left unshifted
    because the query's ``time_shift`` is applied when each filter is rendered.
    ``from_dttm``/``to_dttm`` are cleared so a legacy ``granularity`` bound
    on the start column does not drop the intervals again.
    """
    time_range = query_object.time_range
    since, until = get_since_until_from_time_range(
        time_range,
        extras=query_object.extras,
        now=get_dataset_now(query_object.datasource),
    )
    query_object.filter = [
        flt
        for flt in query_object.filter
        if flt.get("op") != FilterOperator.TEMPORAL_RANGE
        or flt.get("col") not in (start_column, end_column)
    ]
    # Each bound is keyed on the logical range, so a relative range keeps its
    # cache key as the clock advances.
    logical_values: dict[str, str] = {}
    for column, bound, logical in (
        (start_column, until and f" : {until}", f"overlap : {time_range}"),
        (end_column, since and f"{since} : ", f"{time_range} : overlap"),
    ):
        if bound:
            query_object.filter.append(
                {"col": column, "op": FilterOperator.TEMPORAL_RANGE, "val": bound}
            )
            logical_values[bound] = logical
    query_object.logical_filter_values = logical_values
    query_object.from_dttm = query_object.to_dttm = None
    mark_interval_overlap(query_object, start_column, end_column, since, until)


def _apply_time_grain(query_context: QueryContext, time_grain: str) -> None:
    """Run every query of an annotation source chart at ``time_grain``.

    Charts with a generic x-axis read the grain from their BASE_AXIS column;
    legacy charts read ``extras["time_grain_sqla"]``.
    """
    for query_object in query_context.queries:
        query_object.extras["time_grain_sqla"] = time_grain
        for column in query_object.columns:
            if is_adhoc_column(column) and column.get("columnType") == "BASE_AXIS":
                column["timeGrain"] = time_grain


def _apply_annotation_overrides(
    query_context: QueryContext,
    annotation_layer: dict[str, Any],
    host_query: QueryObject | None,
) -> None:
    """Apply an annotation layer's ``overrides`` to its source chart queries.

    Each override key is either absent (the source chart's own setting is
    kept), ``None`` (the host chart's setting is inherited; the layer popover
    checkboxes store this) or an explicit value (applied as given).
    """
    overrides = annotation_layer.get("overrides") or {}
    time_range = _resolve_override(
        overrides, "time_range", _host_time_range(host_query)
    )
    if isinstance(time_range, str) and time_range:
        _apply_time_range(query_context, time_range, annotation_layer)
    # The popover stores ``granularity`` next to ``time_grain_sqla``, but it
    # names the host dataset's time column, which the source dataset may not
    # have, so only the grain is applied.
    time_grain = _resolve_override(
        overrides, "time_grain_sqla", _host_time_grain(host_query)
    )
    if isinstance(time_grain, str) and time_grain:
        _apply_time_grain(query_context, time_grain)


def _prepare_annotation_source(
    query_context: QueryContext,
    annotation_layer: dict[str, Any],
    host_query: QueryObject | None,
) -> None:
    """Shape an annotation source chart's queries into the ones that run.

    Shared by ``QueryContextProcessor.get_viz_annotation_data``, which runs
    them, and ``QueryContextProcessor._annotation_source_scope``, which keys
    the annotation cache on them, so the key always matches the executed
    query.
    """
    # Only the source chart's rows are used. Dropping its own annotation
    # layers also stops charts that annotate each other (A -> B -> A) from
    # recursing.
    for query_object in query_context.queries:
        query_object.annotation_layers = []
    _apply_annotation_overrides(query_context, annotation_layer, host_query)


class QueryContextProcessor:
    """
    The query context contains the query object and additional fields necessary
    to retrieve the data payload for a given viz.
    """

    _query_context: QueryContext
    _qc_datasource: Explorable

    def __init__(self, query_context: QueryContext):
        self._query_context = query_context
        self._qc_datasource = query_context.datasource

    cache_type: ClassVar[str] = "df"
    enforce_numerical_metrics: ClassVar[bool] = True

    def get_df_payload(
        self, query_obj: QueryObject, force_cached: bool | None = False
    ) -> dict[str, Any]:
        """Return the historical dataframe payload without timing metadata."""
        return self.get_df_payload_result(query_obj, force_cached).payload

    @staticmethod
    def _force_marker_key(nonce: str, cache_key: str) -> str:
        """Cache key for the per-(nonce, cache_key) forced-refresh marker.

        Deliberately distinct from the result cache key so the fresh result still
        lands under the normal ``cache_key`` and non-forced loads stay warm.
        """
        return f"gtf-force-nonce:{nonce}:{cache_key}"

    def _force_nonce(self, query_obj: QueryObject) -> str | None:
        """The forced-refresh nonce for a query: its per-query token (the async
        task's UUID, set on the read-back) if present, else the context-level token
        (legacy/single-query fallback)."""
        return (
            getattr(query_obj, "force_nonce", None) or self._query_context.force_nonce
        )

    def _resolve_forced_query(
        self, query_obj: QueryObject, cache_key: str | None
    ) -> bool:
        """Resolve ``QueryContext.force`` through an optional idempotency nonce.

        A forced chart-data request in the async (GTF) flow is issued twice: the
        async submit schedules the recompute, then a follow-up request reads the
        warmed result. Re-running the force on that second request would recompute
        the identical query (double execution). When a nonce is present (the async
        task's UUID, carried per-query on the read-back — see :meth:`_force_nonce`),
        the first execution records a marker (keyed by nonce + cache_key) once its
        result is cached; any later request carrying the same nonce sees the marker
        and reads the cache instead of recomputing. A brand new force refresh uses a
        new task (new nonce), so it genuinely recomputes.

        Without a nonce (synchronous forced refresh, legacy callers) force is
        honored verbatim.

        :returns: whether the source query should be forced (cache bypassed)
        """
        if not self._query_context.force:
            return False
        nonce = self._force_nonce(query_obj)
        if not nonce or not cache_key:
            return True
        # Marker present => this forced refresh already computed and cached its
        # result; read it rather than recomputing. Best-effort like the query
        # cache itself: a marker read failure degrades to "absent" (force), never
        # an error.
        try:
            marker = cache_manager.data_cache.get(
                self._force_marker_key(nonce, cache_key)
            )
        except Exception:  # noqa: BLE001  pylint: disable=broad-except
            logger.warning("Force-nonce marker read failed; forcing recompute")
            return True
        return marker is None

    def _mark_force_executed(
        self, query_obj: QueryObject, cache_key: str | None, persisted: bool
    ) -> None:
        """Record that this ``force_nonce``'s recompute has been cached.

        No-op unless this is a nonce-bearing forced refresh whose fresh result was
        actually persisted (``persisted``). Gating on persistence is essential: if
        the result was silently skipped (oversized value) or the backend write
        failed, an old value may still sit under the normal cache key — writing the
        marker anyway would let a follow-up read stop forcing and serve that stale
        value. Best-effort: a marker write failure is logged and swallowed, costing
        at worst one extra recompute. The marker shares the result's TTL, so the
        two expire together.
        """
        nonce = self._force_nonce(query_obj)
        if not (persisted and self._query_context.force and nonce and cache_key):
            return
        try:
            # A False return (backend reported a failed write) or an exception are
            # both benign here — the result is cached, so a missing marker only
            # costs one extra recompute on the follow-up read, never stale data.
            if (
                cache_manager.data_cache.set(
                    self._force_marker_key(nonce, cache_key),
                    1,
                    timeout=self.get_cache_timeout(),
                )
                is False
            ):
                logger.warning(
                    "Force-nonce marker write reported failure; may recompute once more"
                )
        except Exception:  # noqa: BLE001  pylint: disable=broad-except
            logger.warning("Force-nonce marker write failed; may recompute once more")

    def get_df_payload_result(  # noqa: C901
        self, query_obj: QueryObject, force_cached: bool | None = False
    ) -> QueryAcquisitionResult:
        """Acquire a dataframe and return timing as a typed sidecar."""
        metrics_start_ns = now_ns()
        phases: dict[str, int] = {}
        tags = self._metric_tags()
        try:
            result = self._get_df_payload_result(query_obj, force_cached, phases, tags)
        finally:
            self._emit_acquisition_metrics(phases, metrics_start_ns, tags)
        return result

    def _resolve_annotations(  # noqa: PLR0913
        self,
        *,
        query_obj: QueryObject,
        cache: QueryCacheManager,
        annotation_key: str | None,
        annotation_force_query: bool,
        force_cached: bool | None,
        phases: dict[str, int],
        live_cache_key: Callable[[str], str | None] | None = None,
    ) -> dict[str, Any]:
        """
        Resolve annotation data under its own cache entry, marking ``cache`` as
        failed on a validation error and adding the time to
        ``phases["data_acquisition_ns"]`` unless the payload came from the cache.
        """
        annotation_data: dict[str, Any] = {}
        if (
            query_obj
            and query_obj.annotation_layers
            and cache.status != QueryStatus.FAILED
        ):
            annotation_start_ns = time.perf_counter_ns()
            served_from_cache: list[bool] = []
            queried = True
            try:
                with timed("chart_data.query.annotations"):
                    annotation_data = self._get_annotation_data_cached(
                        query_obj=query_obj,
                        cache_key=annotation_key,
                        force_query=annotation_force_query,
                        force_cached=force_cached,
                        timeout=self.get_cache_timeout(),
                        datasource_uid=self._qc_datasource.uid,
                        live_cache_key=live_cache_key,
                        served_from_cache=served_from_cache,
                    )
            except SemanticResultCompletenessError:
                raise
            except CacheLoadError:
                # A cache-only read that found no entry fetched nothing.
                queried = False
                raise
            except QueryObjectValidationError as ex:
                cache.error_message = QueryObjectValidationMessage(ex)
                cache.status = QueryStatus.FAILED
            finally:
                # Annotation work is part of data acquisition, summed with the
                # dataframe time when both ran. A payload read from the cache
                # queried no datasource, so a full cache hit keeps reporting
                # no acquisition time (and so its cache age).
                if queried and not served_from_cache:
                    phases["data_acquisition_ns"] = phases.get(
                        "data_acquisition_ns", 0
                    ) + max(0, time.perf_counter_ns() - annotation_start_ns)
        return annotation_data

    @staticmethod
    def _schema_moved(schema_reads: list[tuple[Engine, str]]) -> bool:
        """
        Whether execution discovered a default schema other than the one a
        cold worker borrowed while computing its cache keys.
        """
        return any(
            engine.dialect.default_schema_name is not None
            and engine.dialect.default_schema_name != shared_schema
            for engine, shared_schema in schema_reads
        )

    def _live_annotation_key(
        self,
        query_obj: QueryObject,
        schema_reads: list[tuple[Engine, str]],
        cache_key: str,
    ) -> str | None:
        """
        The key to store annotation records under after a live fetch: bound to
        the live RLS, as the dataframe entry is, when the schema moved.
        """
        if self._schema_moved(schema_reads):
            return self.annotation_cache_key(query_obj)
        return cache_key

    def _metric_tags(self) -> dict[str, str] | None:
        """Chart tags for the existing cache/query metrics (opt-in, see chart_tags)."""
        if not current_app.config.get("STATS_LOGGER_CACHE_DETAIL"):
            return None
        slice_ = getattr(self._query_context, "slice_", None)
        return chart_tags(getattr(slice_, "id", None))

    def _get_df_payload_result(
        self,
        query_obj: QueryObject,
        force_cached: bool | None,
        phases: dict[str, int],
        tags: dict[str, str] | None = None,
    ) -> QueryAcquisitionResult:
        """
        Acquire a dataframe, recording phase starts and durations in ``phases``
        so the caller can emit them even when a phase raises.
        """
        query_planning_start_ns = time.perf_counter_ns()
        phases["planning_start_ns"] = query_planning_start_ns
        if query_obj:
            # Always validate the query object before generating cache key
            # This ensures sanitize_clause() is called and extras are normalized
            query_obj.validate()

        with (
            timed("chart_data.cache.key"),
            track_default_schema_cache_reads() as schema_reads,
        ):
            cache_key = self.query_cache_key(query_obj)
            annotation_key = self.annotation_cache_key(query_obj)
        timeout = self.get_cache_timeout()
        force_query = (
            self._resolve_forced_query(query_obj, cache_key)
            or timeout == CACHE_DISABLED_TIMEOUT
        )
        if query_obj:
            # Datasources that run their own caching (semantic containment)
            # must honor the same resolved chart/custom timeout and force
            # decision as the result cache, not the datasource-level default.
            query_obj.force_query = force_query
            query_obj.cache_timeout = timeout
        # Resolved separately from the dataframe's force_query, against its own
        # annotation_key. A forced GTF refresh's nonce marker is per (nonce,
        # cache_key): the dataframe's marker is keyed on cache_key, so once it's
        # set, force_query goes False for every subsequent request carrying that
        # nonce, including a request for a *different* annotation access scope
        # (its own annotation_key) that has never actually forced-refreshed its
        # own entry. Reusing the dataframe's force_query there would read that
        # scope's existing annotation cache entry instead of refreshing it.
        annotation_force_query = (
            self._resolve_forced_query(query_obj, annotation_key)
            or timeout == CACHE_DISABLED_TIMEOUT
        )
        query_planning_ns = max(0, time.perf_counter_ns() - query_planning_start_ns)
        phases["planning_ns"] = query_planning_ns

        cache_bypassed = (
            not cache_key
            or force_query
            or not QueryCacheManager.reads_backend(CacheRegion.DATA)
        )
        cache_resolution_start_ns = time.perf_counter_ns()
        cache = self._read_result_cache(
            cache_key,
            force_query=force_query,
            force_cached=force_cached,
            bypassed=cache_bypassed,
            start_ns=cache_resolution_start_ns,
            tags=tags,
        )

        # Entries without any filter reporting predate applied/rejected metadata.
        # Rejected-only results are complete too (e.g. incompatible dashboard filters).
        if (
            query_obj
            and cache_key
            and cache.is_loaded
            and not cache.applied_filter_columns
            and not cache.rejected_filter_columns
            and query_obj.filter
            and len(query_obj.filter) > 0
        ):
            cache.is_loaded = False

        cache_resolution_ns = max(0, time.perf_counter_ns() - cache_resolution_start_ns)
        self._emit_cache_outcome(
            bypassed=cache_bypassed,
            hit=cache.is_loaded,
            cache_resolution_ns=cache_resolution_ns,
            tags=tags,
        )

        if query_obj and cache_key and not cache.is_loaded:
            data_acquisition_start_ns = time.perf_counter_ns()
            phases["data_acquisition_start_ns"] = data_acquisition_start_ns
            try:
                if invalid_columns := [
                    col
                    for col in get_column_names_from_columns(query_obj.columns)
                    + get_column_names_from_metrics(query_obj.metrics or [])
                    if (
                        col not in self._qc_datasource.column_names
                        and col != DTTM_ALIAS
                    )
                ]:
                    raise QueryObjectValidationError(
                        _(
                            "Fields missing in semantic view: %(invalid_columns)s. "
                            "Reselect them from the semantic view; they may have "
                            "been renamed or removed.",
                            invalid_columns=invalid_columns,
                        )
                        if self._qc_datasource.type == DatasourceType.SEMANTIC_VIEW
                        else _(
                            "Columns missing in dataset: %(invalid_columns)s",
                            invalid_columns=invalid_columns,
                        )
                    )

                # Make the warehouse query cancellable by its owner for the span
                # of its execution, so Explore's Stop button kills the query
                # rather than just abandoning the response. No-op for engines
                # without cancel support, and for requests carrying no client_id.
                with cancellable_chart_query(
                    self._query_context.client_id,
                    getattr(self._qc_datasource, "database", None),
                    honor_stop_intent=self._query_context.honor_stop_intent,
                ):
                    query_result = self.get_query_result(query_obj)
            except SemanticResultCompletenessError:
                raise
            except QueryObjectValidationError as ex:
                # Keep the type: ChartDataCommand reads it to answer 400.
                cache.error_message = QueryObjectValidationMessage(ex)
                cache.status = QueryStatus.FAILED
            finally:
                phases["data_acquisition_ns"] = max(
                    0, time.perf_counter_ns() - data_acquisition_start_ns
                )

            if cache.status != QueryStatus.FAILED:
                # Bind the stored rows to the live RLS.
                cache_key = (
                    cast(str, self.query_cache_key(query_obj))
                    if self._schema_moved(schema_reads)
                    else cache_key
                )
                cache.set_query_result(
                    key=cache_key,
                    query_result=query_result,
                    force_query=force_query,
                    timeout=self.get_cache_timeout(),
                    datasource_uid=self._qc_datasource.uid,
                    region=CacheRegion.DATA,
                )
                # Record — only if the fresh result was actually persisted — that
                # this forced refresh ran, so a follow-up request carrying the same
                # nonce reads the freshly-cached result instead of recomputing it.
                self._mark_force_executed(query_obj, cache_key, cache.result_persisted)

        # Annotation data is fetched per requesting user (and, for chart-backed
        # layers, scoped by the referenced chart datasource's RLS), so it is
        # resolved and cached under its own entry — independent of whether the
        # (shareable) dataframe above was a hit or a miss — rather than forcing
        # every viewer of the same chart onto their own full dataframe copy.
        annotation_data = self._resolve_annotations(
            query_obj=query_obj,
            cache=cache,
            annotation_key=annotation_key,
            annotation_force_query=annotation_force_query,
            force_cached=force_cached,
            phases=phases,
            live_cache_key=partial(self._live_annotation_key, query_obj, schema_reads),
        )

        payload_assembly_start_ns = time.perf_counter_ns()
        phases["payload_assembly_start_ns"] = payload_assembly_start_ns
        # the N-dimensional DataFrame has converted into flat DataFrame
        # by `flatten operator`, "comma" in the column is escaped by `escape_separator`
        # the result DataFrame columns should be unescaped
        label_map = {
            unescape_separator(col): [
                unescape_separator(col) for col in re.split(r"(?<!\\),\s", col)
            ]
            for col in cache.df.columns.values
        }
        label_map.update(
            {
                column_name: [
                    (
                        str(query_obj.columns[idx])
                        if not is_adhoc_column(query_obj.columns[idx])
                        else cast(AdhocColumn, query_obj.columns[idx])["sqlExpression"]
                    ),
                ]
                for idx, column_name in enumerate(query_obj.column_names)
            }
        )
        label_map.update(
            {
                metric_name: [
                    (
                        str(query_obj.metrics[idx])
                        if not is_adhoc_metric(query_obj.metrics[idx])
                        else (
                            str(sql_expression)
                            if cast(AdhocMetric, query_obj.metrics[idx]).get(
                                "expressionType"
                            )
                            == "SQL"
                            and (
                                sql_expression := cast(
                                    AdhocMetric, query_obj.metrics[idx]
                                ).get("sqlExpression")
                            )
                            else metric_name
                        )
                    ),
                ]
                for idx, metric_name in enumerate(query_obj.metric_names)
                if query_obj and query_obj.metrics
            }
        )
        cache.df.columns = [unescape_separator(col) for col in cache.df.columns.values]

        warning: str | None = None
        if cache.bq_memory_limited:
            row_count = cache.bq_memory_limited_row_count
            chart_id = (self._query_context.form_data or {}).get("slice_id", "")
            prefix = f"Chart {chart_id}: " if chart_id else ""
            warning = _(
                "%(prefix)sResults truncated to %(row_count)s rows"
                " due to memory constraints.",
                prefix=prefix,
                row_count=f"{row_count:,}",
            )

        payload = {
            "cache_key": cache_key,
            "cached_dttm": cache.cache_dttm,
            "queried_dttm": cache.queried_dttm,
            # The TTL the served value was stored with; it can differ from the
            # timeout resolved for this request (async floor, per-request TTL,
            # settings changed since the write).
            "cache_timeout": (
                cache.cache_timeout
                if cache.cache_timeout is not None
                else self.get_cache_timeout()
            ),
            "df": cache.df,
            "applied_template_filters": cache.applied_template_filters,
            "applied_filter_columns": cache.applied_filter_columns,
            "rejected_filter_columns": cache.rejected_filter_columns,
            "annotation_data": annotation_data,
            "error": cache.error_message,
            "is_cached": cache.is_cached,
            "semantic_cache_status": getattr(cache, "semantic_cache_status", None),
            "query": cache.query,
            "status": cache.status,
            "stacktrace": cache.stacktrace,
            "rowcount": len(cache.df.index),
            "sql_rowcount": cache.sql_rowcount,
            "from_dttm": query_obj.from_dttm,
            "to_dttm": query_obj.to_dttm,
            "label_map": label_map,
            "warning": warning,
        }
        payload_assembly_ns = max(0, time.perf_counter_ns() - payload_assembly_start_ns)
        phases["payload_assembly_ns"] = payload_assembly_ns
        timing = QueryAcquisitionTiming(
            query_planning_ns=query_planning_ns,
            cache_resolution_ns=cache_resolution_ns,
            data_acquisition_ns=phases.get("data_acquisition_ns"),
            payload_assembly_ns=payload_assembly_ns,
        )
        return QueryAcquisitionResult(payload=payload, timing=timing)

    @classmethod
    def _read_result_cache(
        cls,
        cache_key: str | None,
        force_query: bool,
        force_cached: bool | None,
        bypassed: bool,
        start_ns: int,
        tags: dict[str, str] | None = None,
    ) -> QueryCacheManager:
        """
        Read the results cache, counting the outcome when a forced-cache read
        finds nothing and raises ``CacheLoadError`` (which is re-raised).
        """
        try:
            return QueryCacheManager.get(
                key=cache_key,
                region=CacheRegion.DATA,
                force_query=force_query,
                force_cached=force_cached,
            )
        except CacheLoadError:
            cls._emit_cache_outcome(
                bypassed=bypassed,
                hit=False,
                cache_resolution_ns=max(0, time.perf_counter_ns() - start_ns),
                tags=tags,
            )
            raise

    @staticmethod
    def _emit_cache_outcome(
        bypassed: bool,
        hit: bool,
        cache_resolution_ns: int,
        tags: dict[str, str] | None = None,
    ) -> None:
        """
        Count the results cache outcome and time real cache reads.

        A forced or keyless query never reads the cache backend, so its
        near-zero lookup time is kept out of the cache read distribution.
        """
        if bypassed:
            emit_incr("chart_data.cache.bypass", tags)
            return
        emit_timing(
            "chart_data.cache.get",
            cache_resolution_ns / NANOSECONDS_PER_MILLISECOND,
            tags,
        )
        emit_incr("chart_data.cache.hit" if hit else "chart_data.cache.miss", tags)

    @staticmethod
    def _emit_acquisition_metrics(
        phases: dict[str, int],
        started_ns: int,
        tags: dict[str, str] | None = None,
    ) -> None:
        """
        Emit the per-query acquisition phases as StatsD timers.

        Runs in both the synchronous request and the async worker, so the
        distributions cover every executed chart-data query. Runs on failure
        too: a phase that started but did not finish is measured up to the
        failure. ``chart_data.query.data_acquisition`` is only emitted when the
        datasource was actually queried (a cache miss or bypass).
        """
        now = now_ns()

        def phase_ms(name: str) -> float | None:
            if (duration := phases.get(f"{name}_ns")) is None:
                if (start := phases.get(f"{name}_start_ns")) is None:
                    return None
                duration = max(0, now - start)
            return duration / NANOSECONDS_PER_MILLISECOND

        for name, key in (
            ("planning", "chart_data.query.planning"),
            ("data_acquisition", "chart_data.query.data_acquisition"),
            ("payload_assembly", "chart_data.query.payload_assembly"),
        ):
            if (value := phase_ms(name)) is not None:
                emit_timing(key, value, tags)
        emit_timing("chart_data.query.total", elapsed_ms(started_ns), tags)

    def _is_download(self) -> bool:
        """Whether the result is downloaded rather than rendered."""
        return (
            self._query_context.result_format in ChartDataResultFormat.table_like()
            or getattr(self._query_context, "is_download", False) is True
        )

    def query_cache_key(self, query_obj: QueryObject, **kwargs: Any) -> str | None:
        """
        Returns a QueryObject cache key for objects in self.queries

        This key covers the dataframe alone; annotation-layer data has its own
        key, see :meth:`annotation_cache_key`. An annotated chart's dataframe
        is shared across viewers only when neither RLS nor collected extras
        apply to its datasource; otherwise its key carries the viewer.
        """
        datasource: Explorable = self._qc_datasource
        # Reject unenforceable restrictions before provider identity or cache reads.
        rls: list[str] = security_manager.get_rls_cache_key(datasource)
        extra_cache_keys = datasource.get_extra_cache_keys(query_obj.to_dict())
        if (
            query_obj
            and query_obj.annotation_layers
            and "annotation_context" not in kwargs
            and (rls or extra_cache_keys)
        ):
            kwargs["viewer"] = self._viewer_identity()

        # Downloads fetch past an engine's memory cap (see
        # ``_execute_query_object``), so key them apart: a capped on-screen
        # result must not be served as an export, and an uncapped export must
        # not reach the browser. Rendered results also bind the configured
        # budget so changing it cannot reuse results fetched under another cap.
        database = getattr(datasource, "database", None)
        db_engine_spec = getattr(database, "db_engine_spec", None)
        if db_engine_spec and db_engine_spec.has_fetch_memory_cap():
            kwargs["fetch_memory_cap"] = (
                False if self._is_download() else db_engine_spec.get_fetch_memory_cap()
            )

        cache_key = (
            query_obj.cache_key(
                datasource=datasource.uid,
                extra_cache_keys=extra_cache_keys,
                rls=rls,
                changed_on=datasource.changed_on,
                **kwargs,
            )
            if query_obj
            else None
        )
        return cache_key

    @staticmethod
    def _viewer_identity() -> tuple[int | None, str | None, str | None]:
        """The requesting user, for cache entries kept per viewer."""
        return get_user_id(), get_username(), get_user_email()

    def annotation_cache_key(self, query_obj: QueryObject) -> str | None:
        """
        Cache key for this query's annotation-layer payload, or ``None`` when
        the query has no annotation layers or when some layer's access scope
        could not be resolved (the payload is then never cached, see
        :meth:`_annotation_source_scope`).

        Annotation payloads are fetched under the requesting user's access
        scope, which is a stricter security requirement than the dataframe
        itself has. Keying them separately from :meth:`query_cache_key` keeps
        that scoping from forcing every distinct viewer of an annotated chart
        onto their own full copy of the (potentially much larger) shared
        dataframe. Native layers can still share entries across equal grants.
        """
        if not query_obj or not query_obj.annotation_layers:
            return None
        # A chart-backed layer's access check publishes that chart's checked
        # form data. The host query renders after this key is computed, so
        # what the host published is put back, also when deriving a scope
        # raises.
        missing = object()
        host_checked_form_data = getattr(g, "form_data_checked", missing)
        try:
            annotation_context = self._annotation_cache_context(query_obj)
        finally:
            if host_checked_form_data is missing:
                g.pop("form_data_checked", None)
            else:
                g.form_data_checked = host_checked_form_data
        if annotation_context is None:
            return None
        return self.query_cache_key(query_obj, annotation_context=annotation_context)

    @reuse_discovered_default_schema()
    def _annotation_cache_context(
        self, query_obj: QueryObject
    ) -> dict[str, Any] | None:
        """
        Cache-key material binding annotation data to its security *scope* so
        users with the same access share a cache entry and users with a
        different scope — or no access — never read each other's data.

        * NATIVE layers: the ``can_read`` permission on ``Annotation``, the
          only user-dependent dimension of these global records.
        * Chart-backed (``line``/``table``) layers: see
          :meth:`_annotation_source_scope`, recorded per *layer* (not per
          referenced chart) since two layers can reference the same chart
          with different overrides, and so different scopes.

        Returns ``None`` when any layer's scope cannot be resolved, meaning
        the payload must not be cached at all.
        """
        context: dict[str, Any] = {}

        if any(
            layer.get("sourceType") == "NATIVE" for layer in query_obj.annotation_layers
        ):
            context["annotation_read"] = security_manager.can_access(
                "can_read", "Annotation"
            )

        source_scope: list[dict[str, Any]] = []
        for layer in query_obj.annotation_layers:
            if (
                layer.get("sourceType")
                not in ANNOTATION_SOURCE_TYPES_WITH_CHART_REFERENCE
            ):
                continue
            if (scope := self._annotation_source_scope(layer, query_obj)) is None:
                return None
            source_scope.append({"value": str(layer.get("value")), **scope})
        if source_scope:
            # Identity macros may appear in chart-backed source SQL or RLS.
            # Their formatting must not determine whether rows can be shared.
            context["viewer"] = self._viewer_identity()
            context["source_scope"] = source_scope

        return context

    def _annotation_source_scope(
        self, layer: dict[str, Any], host_query: QueryObject | None = None
    ) -> dict[str, Any] | None:
        """
        Access and data-identity cache-key material for one chart-backed
        annotation layer, or ``None`` when it cannot be resolved.

        ``None`` means "do not cache": a missing chart, a chart with neither
        a saved query context nor a resolvable datasource, or any error while
        deriving the scope would otherwise collapse an authorized and a
        denied requester onto one shared identity, letting the latter read
        the former's warmed payload. The caller fetches live instead. A
        referenced chart whose own caching is disabled
        (``CACHE_DISABLED_TIMEOUT``) is ``None`` too: its rows are never
        shared through its own cache, so they must not be shared through the
        host chart's annotation entry either.

        ``access`` keeps a user denied the referenced chart's datasource from
        reading an authorized user's cached payload. When the chart has a
        saved query context, this runs the *same* authorization path
        :meth:`get_viz_annotation_data` executes
        (``QueryContext.raise_for_access``) rather than the coarser
        :meth:`SecurityManager.can_access_datasource` — a requester whose
        access comes from a dashboard/viewer-promiscuous-mode bypass (which
        depends on the chart's own saved ``form_data``, e.g. its
        ``slice_id``/``dashboardId``) would otherwise still fail that coarser,
        context-free check and collapse onto the same denied scope as a
        genuinely unauthorized requester, letting the latter read the
        former's cached payload. ``data_key`` is the annotation chart's own
        query cache key(s) — derived from the same, override-applied and
        result-type-prepared query objects actually executed (see
        :func:`_prepare_annotation_source` and
        :func:`~superset.common.query_actions.prepare_query_object`), so it
        captures the datasource version, RLS clauses, and any per-user
        Jinja/virtual-dataset RLS material exactly as the live fetch would,
        including material an override only introduces at a finer grain or
        that a samples query's cleared metrics only expose at execution.
        Reusing this logic avoids re-deriving it and automatically inherits
        any future correctness fixes made there.

        ``host_query`` is the query of the chart drawing the layer. An
        override that inherits the host's time range or grain makes the
        executed query depend on it, so it is passed through here as well:
        two host charts with different ranges get different ``data_key``
        values instead of sharing one. The override keeps the logical
        ``time_range`` on each query object, so ``QueryObject.cache_key`` keys
        a relative range such as "Last week" on the expression rather than
        on bounds that are resolved afresh on every request.
        """
        layer_value = layer.get("value")
        try:
            chart = (
                ChartDAO.find_by_id(layer_value) if layer_value is not None else None
            )
            if chart is None:
                return None

            # The saved query context is what the live fetch executes and
            # authorizes against, so it is consulted first, independent of
            # the chart's own datasource pointer: a chart can have its
            # ``datasource_id`` cleared while its saved query context still
            # targets a valid dataset, and the live fetch would still work.
            annotation_query_context = chart.get_query_context()
            if annotation_query_context is not None:
                if (
                    annotation_query_context.get_cache_timeout()
                    == CACHE_DISABLED_TIMEOUT
                ):
                    return None
                # Key on the query ``get_viz_annotation_data`` runs, whose
                # overrides may inherit the host chart's time range and grain.
                _prepare_annotation_source(annotation_query_context, layer, host_query)
                # Checked against the same time range limits as the live fetch.
                apply_request_dashboard(
                    annotation_query_context, request_dashboard(self._query_context)
                )
                try:
                    annotation_query_context.raise_for_access()
                    access: Any = True
                except SupersetSecurityException:
                    access = False
                # A denied requester never reads or writes a cached payload,
                # so skip deriving a data identity (which can render the
                # dataset's Jinja) for a resource they cannot access.
                # Keyed on the query object the fetch will execute: a samples
                # or drill-detail result type rewrites the saved query (e.g.
                # clears its metrics) before running it, and that can change
                # the per-user Jinja material the key has to carry.
                data_key: Any = (
                    [
                        annotation_query_context.query_cache_key(
                            prepare_query_object(
                                annotation_query_context,
                                query_object,
                                query_object.result_type
                                or annotation_query_context.result_type,
                            )
                        )
                        for query_object in annotation_query_context.queries
                    ]
                    if access
                    else None
                )
                annotation_datasource: Any = annotation_query_context.datasource
                # The chart's own key dedupes and sorts its Jinja material, so
                # two requesters whose templated RLS renders differently can
                # still share it. The rendered and inner RLS keep them apart.
                dynamic_rls: dict[str, list[str]] = (
                    self._datasource_dynamic_rls(annotation_datasource)
                    if access
                    else {}
                )
            else:
                # Fall back to the RLS-clause identity when the chart has no
                # saved query context to key on. resolved_datasource, not
                # datasource: the latter is pinned to table-backed
                # datasources and resolves to None for a semantic-view-backed
                # chart.
                datasource = chart.resolved_datasource
                if datasource is None:
                    return None
                if CACHE_DISABLED_TIMEOUT in (
                    chart.cache_timeout,
                    datasource.cache_timeout,
                ):
                    return None
                access = security_manager.can_access_datasource(datasource)
                data_key = self._datasource_rls_data_key(datasource)
                annotation_datasource = datasource
                dynamic_rls = {}
            scope: dict[str, Any] = {
                "access": access,
                "data_key": data_key,
                **dynamic_rls,
            }
            # Guests share a user id, so the identity they get on the source's
            # own connection is what keeps their entries apart.
            if isinstance(annotation_datasource, (SqlaTable, Query)) and (
                embedded_identity := embedded_guest_cache_key(
                    annotation_datasource.database
                )
            ):
                scope["embedded_identity"] = embedded_identity
            # Semantic-view results are versioned by the layer's metadata
            # generation and result discriminator, which the datasource-level
            # key material above does not carry.
            if isinstance(annotation_datasource, SemanticView):
                scope.update(self._semantic_view_scope(annotation_datasource))
        except Exception:  # noqa: BLE001  pylint: disable=broad-except
            # Derivation can fail well beyond SupersetException: the DAO
            # lookup and lazy ``datasource`` load are themselves live DB
            # queries, and the RLS lookup / a virtual dataset's
            # get_extra_cache_keys() renders Jinja, either of which can raise
            # a driver/template error. None of that should ever 500 the whole
            # chart-data request; fail closed instead. A fallback scope
            # shared by every requester whose derivation failed would still
            # be a shared identity, so the answer is "no caching", not a
            # substitute key.
            logger.warning(
                "Could not derive annotation cache key for chart %s; "
                "annotation data for this request will not be cached",
                layer_value,
                exc_info=True,
            )
            return None
        return scope

    @staticmethod
    def _semantic_view_scope(semantic_view: SemanticView) -> dict[str, Any]:
        """Version material a semantic view adds to an annotation cache scope."""
        scope: dict[str, Any] = {
            "metadata_version": semantic_view.metadata_generation,
            # Separates entries written before NULL filter selections were
            # preserved from those written after.
            "semantic_filter_protocol": "semantic-null-filters-v2",
            # Semantic sources with an empty Sort by rank series by the first
            # metric; keeps entries written before that ranking apart.
            "semantic_series_rank": "first-metric-v1",
        }
        if (discriminator := semantic_view.result_cache_discriminator) is not None:
            scope["result_version"] = discriminator
        return scope

    @staticmethod
    def _datasource_dynamic_rls(datasource: Any) -> dict[str, list[str]]:
        """
        Requester-dependent RLS of a datasource for annotation cache keys:
        guest or templated own-table RLS as rendered, and RLS injected into the
        tables a virtual dataset's SQL reads. Empty when it has neither.
        """
        extra: dict[str, list[str]] = {}
        if isinstance(datasource, SqlaTable) and (
            rendered_rls := datasource.get_rendered_rls_cache_key()
        ):
            extra["rendered_rls"] = rendered_rls
        if isinstance(datasource, (SqlaTable, Query)) and (
            inner_rls := datasource.get_inner_rls_cache_key()
        ):
            extra["inner_rls"] = inner_rls
        return extra

    @classmethod
    def _datasource_rls_data_key(cls, datasource: Datasource) -> Any:
        """
        RLS identity of a datasource for annotation cache keys. Guest or
        templated own-table RLS and RLS injected into the tables a virtual
        dataset's SQL reads can differ between requesters that share a user id
        (or have none), so they are part of the identity alongside the static
        clauses. Absent those, this is just the static clauses.
        """
        static_rls = security_manager.get_rls_cache_key(datasource)
        extra = cls._datasource_dynamic_rls(datasource)
        return {"rls": static_rls, **extra} if extra else static_rls

    def _get_annotation_data_cached(
        self,
        query_obj: QueryObject,
        cache_key: str | None,
        force_query: bool,
        force_cached: bool | None,
        timeout: int | None,
        datasource_uid: str | None,
        live_cache_key: Callable[[str], str | None] | None = None,
        served_from_cache: list[bool] | None = None,
    ) -> dict[str, Any]:
        """
        Fetch this query's annotation-layer payload, cached under its own
        (user/RLS-scoped) entry, separate from the shared dataframe cache.

        :param live_cache_key: called with ``cache_key`` after a live fetch;
            returns the key to store the payload under once execution has
            settled its schema, or ``None`` to skip storing it
        :param served_from_cache: ``True`` is appended to it when the payload
            is read from the cache

        A ``None`` ``cache_key`` means some layer's access scope could not be
        resolved (see :meth:`_annotation_source_scope`), so there is no key
        under which a cached payload could be safely shared: an unresolved
        scope looks the same for an authorized and a denied requester. The
        payload is fetched live on normal reads. Cache-only probes report a miss.

        ``force_query`` takes precedence over ``force_cached``, as it does in
        ``QueryCacheManager.get``: with caching disabled, a cache-only read has
        already run the dataframe query live, so the payload is fetched live
        as well instead of reporting a miss.
        """
        if cache_key is None:
            if force_cached and not force_query:
                raise CacheLoadError("Annotation data is not cacheable")
            return self.get_annotation_data(query_obj)

        if not force_query:
            try:
                cached_value = cache_manager.data_cache.get(cache_key)
            except Exception as ex:  # noqa: BLE001  pylint: disable=broad-except
                logger.warning(
                    "Error reading annotation cache: %s",
                    error_msg_from_exception(ex),
                )
                cached_value = None
            if cached_value is not None:
                stats_logger = current_app.config["STATS_LOGGER"]
                stats_logger.incr("loading_from_cache")
                annotation_data = cached_value.get("annotation_data", {})
                stats_logger.incr("loaded_from_cache")
                if served_from_cache is not None:
                    served_from_cache.append(True)
                return annotation_data

        if force_cached and not force_query:
            logger.warning(
                "force_cached (annotation data): value not found for key %s",
                cache_key,
            )
            raise CacheLoadError("Error loading annotation data from cache")

        annotation_data = self.get_annotation_data(query_obj)
        if live_cache_key is not None:
            live_key = live_cache_key(cache_key)
            if live_key is None:
                return annotation_data
            cache_key = live_key
        persisted = set_and_log_cache(
            cache_manager.data_cache,
            cache_key,
            {"annotation_data": annotation_data},
            timeout,
            datasource_uid,
        )
        # Mirrors the dataframe path's own marker write: only if the fresh
        # value actually persisted, so a follow-up request carrying the same
        # nonce reads this entry instead of forcing another recompute.
        self._mark_force_executed(query_obj, cache_key, persisted)
        return annotation_data

    def get_query_result(self, query_object: QueryObject) -> QueryResult:
        """
        Returns a pandas dataframe based on the query object.

        This method delegates to the datasource's get_query_result method,
        which handles query execution, normalization, time offsets, and
        post-processing.

        When the query requests rollup ``grouping_sets`` but the engine does not
        support native ``GROUPING SETS``, fall back to one query per level and
        concatenate the results with ``GROUPING()``-equivalent markers, so the
        combined result matches the shape the native path produces (SIP.md,
        phase 3b). Engines that support it run the single native query.
        """
        if query_object.is_window_totals:
            return self._window_totals_result(query_object)
        if query_object.grouping_sets and not self._supports_grouping_sets():
            return self._grouping_sets_fallback(query_object)
        return self._execute_query_object(query_object)

    def _window_totals_result(self, query_object: QueryObject) -> QueryResult:
        """Sum each metric over the first ``row_limit`` rows of the query.

        Its grouping, filters and ordering are the page's.

        - SQL datasources sum in the database, over the same ordered and
          limited subquery the pages are cut from, and return one row. The
          query's metrics are the percentage metrics.
        - Semantic views have no "sum of the first N rows" request, so the
          grouped window is read -- the read an unpaged chart with the same row
          limit makes -- and summed here. The query also selects its pages'
          metrics (see ``normalize_contribution_totals``), since the groups
          such a read returns can depend on the metrics it selects; its
          numeric metrics are summed. The read is bounded by
          ``SQL_MAX_ROW``, the limit unpaged charts have; a provider signals an
          incomplete result by raising, which propagates.

        Time comparison is refused: offset metrics are joined to the window's
        groups after the query, so SQL cannot sum them, and reading the window
        instead would rely on engine truncation signals that are not reliable.
        """
        if query_object.grouping_sets:
            # A rollup has no single "first N rows" (and its query has no LIMIT).
            raise QueryObjectValidationError(
                _("Percentages over the row limit do not support rollups.")
            )
        if query_object.time_offsets:
            raise QueryObjectValidationError(
                _(
                    "Percentages over the row limit of a paged table cannot be "
                    "combined with time comparison. Compute percentages over "
                    "all records, or turn off server pagination."
                )
            )
        sql = sums_window_natively(self._qc_datasource)
        if sql:
            result = self._execute_query_object(query_object)
        else:
            result = self._read_and_sum_window(query_object)
        if result.status == QueryStatus.FAILED:
            return result
        result.df = window_totals_frame(
            result.df, query_object.metric_names, strict=sql
        )
        return result

    def _read_and_sum_window(self, query_object: QueryObject) -> QueryResult:
        max_rows = current_app.config["SQL_MAX_ROW"]
        if not query_object.row_limit or query_object.row_limit > max_rows:
            raise QueryObjectValidationError(
                _(
                    "Percentages over the row limit of a paged table can be "
                    "computed for at most %(max_rows)s rows on this "
                    "datasource. Lower the row limit, or compute "
                    "percentages over all records.",
                    max_rows=f"{max_rows:,}",
                )
            )
        window = copy.copy(query_object)
        window.is_window_totals = False
        # Select the metrics the window is ordered by, so the provider orders
        # the same rows the pages show; only the percentage metrics are summed.
        # Every grouping column counts by its label, ad hoc ones included (a
        # time-grained axis is an ad hoc column named after its dimension).
        selected = set(query_object.metric_names) | {
            get_column_name(column) for column in query_object.columns
        }
        window.metrics = [
            *(query_object.metrics or []),
            *(
                element
                for element, _ascending in query_object.orderby
                if isinstance(element, str) and element not in selected
            ),
        ]
        return self._execute_query_object(window)

    def _execute_query_object(self, query_object: QueryObject) -> QueryResult:
        """Run one statement on the datasource, unless its owner asked to stop.

        Every statement of a chart-data run passes through here, so a Stop
        that lands before the run starts, or between two of its statements,
        is honoured at the next one instead of being lost. Cancelling the
        statement executing right now is ``cancellable_chart_query``'s job.
        """
        if self._stop_requested():
            return self._stopped_query_result()
        with fetch_memory_cap_disabled() if self._is_download() else nullcontext():
            try:
                result = self._qc_datasource.get_query_result(query_object)
            except TimeOffsetQueryFailedException:
                self._honor_recorded_stop()
                if self._stop_requested():
                    return self._stopped_query_result()
                raise
        # A Stop that kills a statement the datasource ran internally (e.g. a
        # time-offset subquery) leaves a partial frame behind with a SUCCESS
        # status; recheck so that result is never served or cached. Dashboard
        # renders recheck only here, where a leave could cache a chart without
        # its shifted series.
        if query_object.time_offsets:
            self._honor_recorded_stop()
        if self._stop_requested():
            return self._stopped_query_result()
        return result

    def _stop_requested(self) -> bool:
        """Whether the run's owner asked to stop it, for runs that check.

        Dashboard renders don't: their only Stop is the viewer leaving, which
        cancels the statement executing through its handle, and nobody is left
        waiting on whatever the run would still do. The exception is a statement
        whose empty result would pass for "no data"; see
        ``_honor_recorded_stop``.
        """
        return self._query_context.honor_stop_intent and (
            chart_query_cancel_requested(self._query_context.client_id)
        )

    def _honor_recorded_stop(self) -> None:
        """Make a dashboard render honour a Stop recorded by this point.

        For use after a statement that feeds the chart's query (a time offset,
        the contribution totals). Cancelling one leaves an empty frame that reads
        as "no data", so the rest of the run would succeed and cache a chart
        that is missing it. Costs one registry read, and none for runs that
        check for a Stop anyway.
        """
        if not self._query_context.honor_stop_intent:
            self._query_context.honor_stop_intent = chart_query_cancel_requested(
                self._query_context.client_id
            )

    @staticmethod
    def _stopped_query_result() -> QueryResult:
        """The result of a statement skipped because the run was stopped.

        Reported as FAILED rather than a dedicated status: the payload and
        cache paths treat anything else as a result worth serving and caching,
        and a stopped run must not leave an empty frame behind as a hit.
        """
        return QueryResult(
            df=pd.DataFrame(),
            query="",
            duration=timedelta(0),
            status=QueryStatus.FAILED,
            error_message=_("Query was stopped"),
        )

    def _supports_grouping_sets(self) -> bool:
        engine_spec: BaseEngineSpec | None = getattr(
            self._qc_datasource, "db_engine_spec", None
        )
        return bool(engine_spec and engine_spec.supports_grouping_sets)

    def _limit_level_by_rows(self, sub_query: QueryObject) -> None:
        """
        Limit a rollup level to the chart's top ``row_limit`` leaf groups, as the
        native GROUPING SETS query does, by expressing the row limit as a series
        limit over every dimension. An explicit series limit takes precedence, and
        semantic views (no engine spec) bound their levels separately.
        """
        engine_spec: type[BaseEngineSpec] | None = getattr(
            self._qc_datasource, "db_engine_spec", None
        )
        if (
            sub_query.row_limit
            and not sub_query.series_limit
            and sub_query.columns
            # The time pseudo-column is not a real column the join can rank by.
            and DTTM_ALIAS not in sub_query.columns
            and engine_spec
            and engine_spec.allows_joins
            and engine_spec.allows_subqueries
            # A plain-equality join would drop groups with a NULL dimension.
            and engine_spec.supports_series_limit_null_join
        ):
            sub_query.series_columns = sub_query.columns
            sub_query.series_limit = sub_query.row_limit
            # The native path ranks by the main metric and has no "Others" group.
            sub_query.series_limit_metric = None
            sub_query.group_others_when_limit_reached = False

    @staticmethod
    def _limit_level_by_series(sub_query: QueryObject) -> None:
        """
        Limit a rollup level to the same top series as the native GROUPING SETS
        query, whose series-limit join sits under every level, so totals agree
        across engines even for levels that do not select the series columns.
        """
        if sub_query.series_limit and sub_query.series_columns:
            sub_query.extras = {**sub_query.extras, "series_limit_all_levels": True}

    def _grouping_sets_fallback(self, query_object: QueryObject) -> QueryResult:
        """
        Emulate a GROUPING SETS query on engines without native support: run one
        query per rollup level and concatenate, tagging each level's rows with
        the same per-column markers the native path emits.

        This issues one sequential query per rollup level. Semantic pivots are
        capped at nine levels; other datasources retain their existing fallback
        behavior. The level count grows with the pivot's row/column dimensions.
        """
        levels: list[list[str]] = query_object.grouping_sets
        is_semantic_pivot: bool = (
            query_object.datasource is not None
            and query_object.datasource.type == "semantic_view"
        )
        semantic_row_limit: int | None = None
        if is_semantic_pivot:
            if len(levels) > MAX_SEMANTIC_PIVOT_LEVELS:
                raise QueryObjectValidationError(
                    _(
                        "Pivot Table has too many rollup levels for a semantic view. "
                        "Remove row or column dimensions and try again."
                    )
                )
            if query_object.row_offset:
                raise QueryObjectValidationError(
                    _(
                        "Pivot Table pagination is not supported on semantic views. "
                        "Clear the row offset and try again."
                    )
                )
            semantic_row_limit = max(
                1,
                min(
                    query_object.row_limit or MAX_SEMANTIC_PIVOT_ROWS_PER_LEVEL,
                    current_app.config["ROW_LIMIT"],
                    MAX_SEMANTIC_PIVOT_ROWS_PER_LEVEL,
                ),
            )
        # Use the same label derivation as the native path (physical column name
        # or adhoc column label) so both column kinds are represented and each
        # label maps back to its own column, in the same order as the source
        # list.
        all_labels: list[str] = [get_column_name(col) for col in query_object.columns]
        label_to_column: dict[str, Column] = dict(
            zip(all_labels, query_object.columns, strict=True)
        )

        frames: list[pd.DataFrame] = []
        result: QueryResult | None = None
        for level in levels:
            level_labels: set[str] = set(level)
            sub_query = copy.copy(query_object)
            sub_query.grouping_sets = []
            self._limit_level_by_rows(sub_query)
            self._limit_level_by_series(sub_query)
            sub_query.columns = [
                label_to_column[label] for label in all_labels if label in level_labels
            ]
            # Semantic pivots bound every level and refuse a result that reaches
            # the limit. Other datasources limit the leaf groups instead (see
            # `_limit_level_by_rows`): a plain LIMIT per level would keep
            # different groups at each one. The native path
            # applies `row_offset` exactly once,
            # to the combined multi-level result (see the unconditional
            # `qry.offset()` call in models/helpers.py). Applying the same
            # offset to each per-level sub-query independently would apply it
            # once per level instead of once overall, and can silently drop
            # low-row-count levels (e.g. the single grand-total row) entirely.
            # Zero it here and apply it once after concatenation instead.
            sub_query.row_limit = semantic_row_limit if is_semantic_pivot else None
            sub_query.row_offset = 0
            result = self._execute_query_object(sub_query)
            if result.status == QueryStatus.FAILED:
                # A level that failed (or was stopped) ends the whole query:
                # carrying on would let a later level's status overwrite it,
                # and an incomplete concatenation would be cached as success.
                return result
            if semantic_row_limit is not None and len(result.df) >= semantic_row_limit:
                raise QueryObjectValidationError(
                    _(
                        "Pivot Table level reached the row limit on a semantic "
                        "view; it may be complete or truncated. Add filters or "
                        "remove row or column dimensions and try again."
                    )
                )
            level_df = result.df.copy()
            for label in all_labels:
                level_df[grouping_marker_label(label)] = (
                    0 if label in level_labels else 1
                )
            frames.append(level_df)

        if result is None:  # no levels requested; nothing to do
            return self._execute_query_object(query_object)

        result.df = pd.concat(frames, ignore_index=True) if frames else result.df
        if query_object.row_offset:
            result.df = result.df.iloc[query_object.row_offset :].reset_index(drop=True)
        return result

    def get_data(
        self, df: pd.DataFrame, coltypes: list[GenericDataType]
    ) -> str | bytes | list[dict[str, Any]]:
        if self._query_context.result_format == ChartDataResultFormat.ARROW:
            return self._to_arrow_ipc(df)

        if self._query_context.result_format in ChartDataResultFormat.table_like():
            include_index = not isinstance(df.index, pd.RangeIndex)
            columns = list(df.columns)
            datasource_data = self._qc_datasource.data
            verbose_map = datasource_data.get("verbose_map", {})
            if verbose_map:
                df.columns = [verbose_map.get(column, column) for column in columns]

            result = None
            if self._query_context.result_format == ChartDataResultFormat.CSV:
                result = csv.df_to_escaped_csv(
                    df, index=include_index, **current_app.config["CSV_EXPORT"]
                )
                # Encode using the configured CSV_EXPORT encoding (default utf-8)
                # so dashboard chart exports honor the same encoding as SQL Lab.
                result = result.encode(
                    current_app.config["CSV_EXPORT"].get("encoding", "utf-8")
                )
            elif self._query_context.result_format == ChartDataResultFormat.XLSX:
                excel.apply_column_types(df, coltypes)
                form_data = self._query_context.form_data
                export_kwargs = {
                    **current_app.config["EXCEL_EXPORT"],
                    "index": include_index,
                }
                # Reports request a post-processed workbook. Table and Pivot
                # XLSX are read back and written again in apply_client_processing,
                # which is where fractions, formats, and conditional formatting
                # belong. Decorating this copy only to throw it away wastes the
                # openpyxl pass. An empty frame is returned unchanged, so it
                # still needs the decorations here.
                viz_type = (
                    form_data.get("viz_type") if isinstance(form_data, dict) else None
                )
                client_rewrites_workbook = (
                    self._query_context.result_type
                    == ChartDataResultType.POST_PROCESSED
                    and viz_type in {"table", "pivot_table_v2"}
                    and len(df) > 0
                )
                # Explore and dashboard downloads (RESULTS / FULL) are this
                # response. Formats and default bars are written with
                # xlsxwriter; openpyxl runs only for custom rules on frames
                # small enough to reload. Percent formats stay off this path:
                # pivot percent fractions are produced later, during client
                # processing.
                if isinstance(form_data, dict) and not client_rewrites_workbook:
                    from superset.utils.excel_conditional import write_explore_xlsx
                    from superset.utils.excel_display import attach_datasource_formats

                    resolved_verbose = (
                        verbose_map if isinstance(verbose_map, dict) else None
                    )
                    result = write_explore_xlsx(
                        df,
                        attach_datasource_formats(form_data, datasource_data),
                        include_index=include_index,
                        number_format=None,
                        export_kwargs=export_kwargs,
                        verbose_map=resolved_verbose,
                    )
                else:
                    result = excel.df_to_excel(
                        df,
                        **export_kwargs,
                    )
            return result or ""

        # QueryObject post-processing has completed before this materialization
        # boundary. Canonicalize its trusted missing/non-finite scalar outputs,
        # while downstream envelope validation still rejects injected infinity.
        # Chart consumers do arithmetic on decimals, so keep them JSON numbers.
        return df_to_records(df)

    @staticmethod
    def _to_arrow_ipc(df: pd.DataFrame) -> bytes:
        """Serialize to an Arrow IPC stream for throughput-sensitive callers.

        Serialization happens at response time rather than in the cache, so
        Arrow and JSON requests for the same query share cache entries and no
        cache-key versioning is needed.
        """
        table = pa.Table.from_pandas(df, preserve_index=False)
        sink = pa.BufferOutputStream()
        with pa.ipc.new_stream(sink, table.schema) as writer:
            writer.write_table(table)
        return sink.getvalue().to_pybytes()

    def ensure_totals_available(
        self,
        queries_needing_totals: Sequence[int] | None = None,
        totals_idx: int | None = None,
    ) -> None:
        if queries_needing_totals is None or totals_idx is None:
            queries_needing_totals, totals_idx = (
                self._query_context.prepare_contribution_totals()
            )

        # A query typed as datasource metadata (column or time grain options)
        # is answered from the datasource and never runs its post-processing,
        # so it needs no totals; don't run a totals query on its behalf.
        queries_needing_totals = [
            idx
            for idx in queries_needing_totals or []
            if (
                self._query_context.queries[idx].result_type
                or self._query_context.result_type
            )
            not in ChartDataResultType.datasource_metadata()
        ]

        if not queries_needing_totals or totals_idx is None:
            return

        totals_query = self._query_context.queries[totals_idx]
        totals_timeout: int = self.get_cache_timeout()
        totals_query.cache_timeout = totals_timeout
        totals_query.force_query = (
            self._resolve_forced_query(totals_query, self.query_cache_key(totals_query))
            or totals_timeout == CACHE_DISABLED_TIMEOUT
        )

        if totals_query.is_window_totals:
            # Read through the result cache: every page of the window shares
            # this one entry, and the request's own read of the window query
            # below is a cache hit. A forced refresh, or a disabled cache, runs
            # it twice, as it does the all-records totals query.
            payload = self.get_df_payload(totals_query)
            if payload["status"] == QueryStatus.FAILED:
                raise QueryObjectValidationError(
                    _(
                        "Could not compute percentages over the row limit: %(error)s",
                        error=payload["error"],
                    )
                )
            df = payload["df"]
        else:
            # The totals query is a warehouse query of its own, run before the
            # chart's main queries; give Stop the same reach over it.
            with cancellable_chart_query(
                self._query_context.client_id,
                getattr(self._qc_datasource, "database", None),
                honor_stop_intent=self._query_context.honor_stop_intent,
            ):
                result = self._query_context.get_query_result(totals_query)
            self._honor_recorded_stop()
            if result.status == QueryStatus.FAILED and not self._stop_requested():
                raise SupersetGenericDBErrorException(
                    result.error_message or _("Totals query failed")
                )
            df = result.df

        totals = {col: df[col].sum() for col in df.columns if is_summable(df[col])}

        for idx in queries_needing_totals:
            query = self._query_context.queries[idx]
            if hasattr(query, "post_processing") and query.post_processing:
                for pp in query.post_processing:
                    if pp.get("operation") == "contribution":
                        # ``options`` is optional in the post-processing schema,
                        # so a ``{"operation": "contribution"}`` entry with no
                        # options is valid input; create it rather than raising
                        # KeyError (which escapes as a 500).
                        pp.setdefault("options", {})["contribution_totals"] = totals

    def get_payload(
        self,
        cache_query_context: bool | None = False,
        force_cached: bool = False,
    ) -> dict[str, Any]:
        """Returns the query results with both metadata and data"""
        result = self.get_payload_result(cache_query_context, force_cached)
        return_value: dict[str, Any] = {
            "queries": [query.payload for query in result.queries],
        }
        if result.cache_key is not None:
            return_value["cache_key"] = result.cache_key
        return return_value

    def get_payload_result(
        self,
        cache_query_context: bool | None = False,
        force_cached: bool = False,
    ) -> QueryContextExecutionResult:
        """Return query results with timing kept outside query payloads."""
        # One chart-data run can be several warehouse statements (totals, the
        # grouping-sets fallback, one query object after another). Scope the
        # run so a Stop issued before or between them is honoured at the next
        # statement, and the recorded intent is cleared once the run is over.
        with chart_query_run(
            self._query_context.client_id,
            honor_stop_intent=self._query_context.honor_stop_intent,
        ):
            return self._run_payload_result(cache_query_context, force_cached)

    def _run_payload_result(
        self,
        cache_query_context: bool | None = False,
        force_cached: bool = False,
    ) -> QueryContextExecutionResult:
        queries_needing_totals, totals_idx = (
            self._query_context.prepare_contribution_totals()
        )

        # Skip ensure_totals_available when force_cached=True
        # This prevents recalculating contribution_totals from cached results
        if not force_cached:
            if queries_needing_totals and totals_idx is not None:
                with timed("chart_data.totals"):
                    self.ensure_totals_available(queries_needing_totals, totals_idx)
            else:
                self.ensure_totals_available(queries_needing_totals, totals_idx)

            # Update cache_values to reflect modifications made by
            # ensure_totals_available()
            # This ensures cache keys are generated from the actual query state
            # We merge the original query dict with the updated query dict to preserve
            # any fields that might not be in to_dict() but were in the original request
            self._query_context.cache_values["queries"] = [
                {**cached_query, **query.to_dict()}
                for cached_query, query in zip(
                    self._query_context.cache_values["queries"],
                    self._query_context.queries,
                    strict=True,
                )
            ]

        query_results = tuple(
            get_query_results_with_timing(
                query_obj.result_type or self._query_context.result_type,
                self._query_context,
                query_obj,
                force_cached,
            )
            for query_obj in self._query_context.queries
        )

        cache_key = None
        if cache_query_context:
            cache_key = self.cache_key()
            set_and_log_cache(
                cache_manager.cache,
                cache_key,
                {
                    "data": {
                        # setting form_data into query context cache value as well
                        # so that it can be used to reconstruct form_data field
                        # for query context object when reading from cache
                        "form_data": self._query_context.form_data,
                        **self._query_context.cache_values,
                    },
                },
                self.get_cache_timeout(),
            )

        return QueryContextExecutionResult(queries=query_results, cache_key=cache_key)

    def get_cache_timeout(self) -> int:
        """
        Determine the cache timeout (in seconds) for this query context.

        Priority chain (highest to lowest):
          1. ``custom_cache_timeout`` — explicit per-request override.
          2. ``NATIVE_FILTER_OPTIONS_CACHE_TIMEOUT`` — when the request is a
             native filter option query and the operator has configured an
             independent TTL for filter options.
          3. Slice-level or datasource-level timeout, via
             :meth:`QueryContext.get_cache_timeout`.
          4. ``DATA_CACHE_CONFIG["CACHE_DEFAULT_TIMEOUT"]``.
          5. ``CACHE_DEFAULT_TIMEOUT`` — global fallback.

        For an async execution the result is cached then read back by a follow-up
        request, so the resolved timeout is finally floored to
        ``GLOBAL_ASYNC_QUERIES_MIN_CACHE_TTL`` to prevent a short TTL from evicting
        the result before it is fetched (see :meth:`_apply_async_min_cache_ttl`).
        """
        return self._apply_async_min_cache_ttl(self._resolve_cache_timeout())

    def _resolve_cache_timeout(self) -> int:
        # Step 1: Request-level custom timeout (e.g., Force refresh bypass)
        if self._query_context.custom_cache_timeout is not None:
            return self._query_context.custom_cache_timeout

        # Step 2: Native filter option query override.
        native_filter_timeout: int | None = current_app.config.get(
            "NATIVE_FILTER_OPTIONS_CACHE_TIMEOUT"
        )
        if native_filter_timeout is not None and self._is_native_filter_options_query(
            self._query_context.form_data or {}
        ):
            return native_filter_timeout

        # Step 3: Slice, Dataset, or Database timeouts
        if (cache_timeout := self._query_context.get_cache_timeout()) is not None:
            return cache_timeout

        # Steps 4 and 5: DATA_CACHE_CONFIG, then the global fallback.
        return default_data_cache_timeout(current_app.config)[0]

    def _apply_async_min_cache_ttl(self, timeout: int) -> int:
        """Floor an async execution's result-cache TTL (no-op otherwise).

        Only applies when this query context runs on the async path; a longer
        timeout is kept as-is, and ``0`` (flask-caching "cache forever") is already
        above any floor so it is left untouched. Synchronous requests are never
        floored, even when GLOBAL_ASYNC_QUERIES is enabled.
        """
        if not self._query_context.is_async_execution:
            return timeout
        min_ttl: int = current_app.config.get("GLOBAL_ASYNC_QUERIES_MIN_CACHE_TTL", 0)
        if 0 < timeout < min_ttl:
            return min_ttl
        return timeout

    @staticmethod
    def _is_native_filter_options_query(form_data: dict[str, Any]) -> bool:
        """
        Return ``True`` if this request is a native filter option query.

        Native filter option queries are generated by the dashboard native
        filter system when "Dynamically search all filter values" is enabled.
        They share the ``/api/v1/chart/data`` endpoint with regular chart
        queries but have different freshness requirements, especially for
        datasets whose visible values may change frequently, including
        RLS-constrained datasets.

        Detection is based on two stable fields that are exclusively set by
        the native filter system:

        * ``native_filter_id`` — set in
          ``nativeFilters/utils.ts::getFormData()`` (line 105); only ever
          present for native filter requests.
        * ``viz_type`` starting with ``"filter_"`` — the canonical prefix for
          all native filter plugins (``filter_select``, ``filter_range``,
          ``filter_time``, ``filter_timegrain``, ``filter_timecolumn``).

        .. important::
           We intentionally do **not** check ``form_data["metrics"]``.
           ``getFormData()`` in ``nativeFilters/utils.ts`` line 95
           unconditionally sets ``metrics: ["count"]`` in ``form_data``
           for every native filter request, regardless of ``sortMetric``
           configuration.  A condition on ``not form_data.get("metrics")``
           would therefore always evaluate to ``False`` in production and
           silently prevent the override from ever applying.
        """
        return bool(form_data.get("native_filter_id")) and str(
            form_data.get("viz_type", "")
        ).startswith("filter_")

    def cache_key(self, **extra: Any) -> str:
        """
        The QueryContext cache key is made out of the key/values from
        self.cached_values, plus any other key/values in `extra`. It includes only data
        required to rehydrate a QueryContext object.
        """
        key_prefix = "qc-"
        cache_dict = self._query_context.cache_values.copy()
        cache_dict.update(extra)

        return generate_cache_key(cache_dict, key_prefix)

    def get_annotation_data(self, query_obj: QueryObject) -> dict[str, Any]:
        annotation_data: dict[str, Any] = self.get_native_annotation_data(query_obj)
        chart_layers = [
            layer
            for layer in query_obj.annotation_layers
            if layer["sourceType"] in ANNOTATION_SOURCE_TYPES_WITH_CHART_REFERENCE
        ]
        dashboard = request_dashboard(self._query_context) if chart_layers else None
        for annotation_layer in chart_layers:
            name = annotation_layer["name"]
            annotation_data[name] = self.get_viz_annotation_data(
                annotation_layer,
                self._query_context.force,
                dashboard,
                host_query=query_obj,
            )
        if chart_layers and feature_flag_manager.is_feature_enabled(FEATURE_FLAG):
            # Each layer's chart query set its own checked form data.
            set_checked_form_data(self._query_context)
        return annotation_data

    @staticmethod
    def get_native_annotation_data(query_obj: QueryObject) -> dict[str, Any]:
        annotation_data = {}
        annotation_layers = [
            layer
            for layer in query_obj.annotation_layers
            if layer["sourceType"] == "NATIVE"
        ]
        layer_ids = [layer["value"] for layer in annotation_layers]
        # Enforce the annotation read permission before returning layer records.
        if layer_ids and not security_manager.can_access("can_read", "Annotation"):
            raise QueryObjectValidationError(
                _("You don't have access to annotation layers")
            )
        layer_objects = {
            layer_object.id: layer_object
            for layer_object in AnnotationLayerDAO.find_by_ids(layer_ids)
        }

        # annotations
        for layer in annotation_layers:
            layer_id = layer["value"]
            layer_name = layer["name"]
            # A request may reference a layer id that does not exist; treat it
            # as a validation error rather than failing on the missing key.
            if (layer_object := layer_objects.get(layer_id)) is None:
                raise QueryObjectValidationError(
                    _(
                        "Annotation layer with ID %(layer_id)s was not found",
                        layer_id=layer_id,
                    )
                )
            columns = [
                "start_dttm",
                "end_dttm",
                "short_descr",
                "long_descr",
                "json_metadata",
            ]
            records = [
                {column: getattr(annotation, column) for column in columns}
                for annotation in layer_object.annotation
            ]
            result = {"columns": columns, "records": records}
            annotation_data[layer_name] = result
        return annotation_data

    def check_annotation_layers(self) -> None:
        """
        Check the charts behind the chart-referencing annotation layers of every
        query that loads them against the time range limits, without SQL. A
        layer whose chart can't be built is skipped. A layer the user can't access
        raises the error its load would raise.
        """
        if not feature_flag_manager.is_feature_enabled(FEATURE_FLAG):
            return
        chart_layers = [
            (query_obj, annotation_layer)
            for query_obj in self._query_context.queries
            if (query_obj.result_type or self._query_context.result_type)
            not in (
                ChartDataResultType.QUERY,
                ChartDataResultType.COLUMNS,
                ChartDataResultType.TIMEGRAINS,
            )
            for annotation_layer in query_obj.annotation_layers
            if annotation_layer.get("sourceType")
            in ANNOTATION_SOURCE_TYPES_WITH_CHART_REFERENCE
        ]
        if not chart_layers:
            return
        dashboard = request_dashboard(self._query_context)
        for query_obj, annotation_layer in chart_layers:
            self.check_annotation_layer(
                annotation_layer,
                self._query_context.force,
                dashboard,
                host_query=query_obj,
            )

    @staticmethod
    def check_annotation_layer(
        annotation_layer: dict[str, Any],
        force: bool,
        dashboard: Dashboard | None = None,
        host_query: QueryObject | None = None,
    ) -> None:
        """
        Check the chart behind one annotation layer against the time range
        limits, without SQL, as ``get_viz_annotation_data`` would check it
        when it loads the layer. ``dashboard`` is the one whose limits apply to
        the chart that shows the layer, ``host_query`` the query that draws it.
        """
        try:
            chart = QueryContextProcessor._annotation_chart(annotation_layer)
            query_context = QueryContextProcessor._annotation_query_context(
                chart, annotation_layer, force, dashboard, host_query
            )
            with limit_scope(chart_id=chart.id):
                query_context.raise_for_access()
        except (TimeRangeLimitError, TimeRangeLimitsUnavailableError):
            raise
        except SupersetSecurityException as ex:
            if (
                ex.error.error_type
                == SupersetErrorType.SEMANTIC_EXECUTION_REFUSED_ERROR
            ):
                raise
            raise QueryObjectValidationError(error_msg_from_exception(ex)) from ex
        except Exception:  # pylint: disable=broad-except
            logger.debug(
                "Annotation layer %s not checked", annotation_layer.get("name")
            )

    @staticmethod
    def _annotation_chart(annotation_layer: dict[str, Any]) -> Slice:
        if not (chart := ChartDAO.find_by_id(annotation_layer["value"])):
            raise QueryObjectValidationError(
                _(
                    "Chart with ID %(chart_id)s (referenced by annotation layer "
                    "'%(layer_name)s') was not found. Please verify that the "
                    "chart exists and is accessible.",
                    chart_id=annotation_layer["value"],
                    layer_name=annotation_layer["name"],
                )
            )
        return chart

    @staticmethod
    def _annotation_query_context(
        chart: Slice,
        annotation_layer: dict[str, Any],
        force: bool,
        dashboard: Dashboard | None = None,
        host_query: QueryObject | None = None,
    ) -> QueryContext:
        """
        Build the query context an annotation layer runs: the source chart's
        query context with the layer's overrides applied, checked against the
        limits of ``dashboard``. ``host_query`` is the query of the chart drawing
        the layer; the overrides may inherit its time range and time grain.
        """
        if not (query_context := chart.get_query_context()):
            raise QueryObjectValidationError(
                _(
                    "The query context for chart ID %(chart_id)s (referenced "
                    "by annotation layer '%(layer_name)s') was not found. "
                    "Please ensure the chart is properly configured and has a "
                    "valid query context.",
                    chart_id=chart.id,
                    layer_name=annotation_layer["name"],
                )
            )

        _prepare_annotation_source(query_context, annotation_layer, host_query)

        query_context.force = force
        apply_request_dashboard(query_context, dashboard)
        return query_context

    @staticmethod
    def get_viz_annotation_data(
        annotation_layer: dict[str, Any],
        force: bool,
        dashboard: Dashboard | None = None,
        host_query: QueryObject | None = None,
    ) -> dict[str, Any]:
        """Run the chart an annotation layer is sourced from and return its rows.

        ``host_query`` is the query of the chart drawing the layer; the layer's
        ``overrides`` may inherit its time range and time grain.
        """
        # pylint: disable=import-outside-toplevel
        from superset.commands.chart.data.get_data_command import ChartDataCommand

        chart = QueryContextProcessor._annotation_chart(annotation_layer)
        try:
            query_context = QueryContextProcessor._annotation_query_context(
                chart, annotation_layer, force, dashboard, host_query
            )
            with limit_scope(chart_id=chart.id):
                command = ChartDataCommand(query_context)
                command.validate()
                payload = command.run()
            return {"records": payload["queries"][0]["data"]}
        except (
            TimeRangeLimitError,
            TimeRangeLimitsUnavailableError,
            SemanticLayerQueryRejectedError,
            SemanticLayerExecutionError,
            SemanticResultCompletenessError,
        ):
            raise
        except SupersetSecurityException as ex:
            if (
                ex.error.error_type
                == SupersetErrorType.SEMANTIC_EXECUTION_REFUSED_ERROR
            ):
                raise
            raise QueryObjectValidationError(error_msg_from_exception(ex)) from ex
        except SupersetException as ex:
            raise QueryObjectValidationError(error_msg_from_exception(ex)) from ex

    def raise_for_access(self) -> None:
        """
        Raise an exception if the user cannot access the resource.

        :raises SupersetSecurityException: If the user cannot access the resource
        """
        # Evaluate access before validating the queries: query validation
        # renders the request's filter expressions, so the access decision must
        # come first to avoid rendering caller-supplied input for a resource the
        # caller is not allowed to access.
        if self._qc_datasource.type == DatasourceType.QUERY:
            try:
                # Query-backed chart-data runs the stored query's raw SQL, so
                # editorship of a same-named dataset must not authorize its
                # tables -- otherwise a no-table decoy dataset named after a
                # table would let its editor read that table through a
                # persisted query. ``allow_editorship=False`` stops honoring
                # editorship while keeping the regular catalog/schema/
                # datasource_access checks this ongoing-fetch path has always
                # used (it is deliberately not the stricter
                # ``force_dataset_match`` that SQL Lab execution uses).
                security_manager.raise_for_access(
                    query=self._qc_datasource, allow_editorship=False
                )
            except TemplateError as ex:
                raise SupersetTemplateException(str(ex)) from ex
        else:
            security_manager.raise_for_access(query_context=self._query_context)

        # Refuse raw-row requests the source does not support before validating
        # the queries, so the caller gets that refusal instead of guidance on
        # the query's filters or time shift, and after the access decision.
        validate_raw_row_support(self._query_context)

        for query in self._query_context.queries:
            query.validate()

        check_query_context_date_ranges(self._query_context)
        self.check_annotation_layers()
        if feature_flag_manager.is_feature_enabled(FEATURE_FLAG):
            set_checked_form_data(self._query_context)
