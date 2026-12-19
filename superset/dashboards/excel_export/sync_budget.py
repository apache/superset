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
"""Plan and size dashboard Excel exports served in the HTTP response."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from celery.exceptions import SoftTimeLimitExceeded
from flask import current_app

from superset.dashboards.excel_export import email
from superset.dashboards.excel_export.layout import get_charts_in_layout_order
from superset.dashboards.excel_export.workbook import (
    resolve_query_context,
    ResolvedQueryContexts,
)
from superset.semantic_layers.chart_types import (
    saved_chart_form_data,
    semantic_chart_refusal,
)
from superset.sql.parse import has_aggregate
from superset.utils import json
from superset.utils.core import AdhocMetricExpressionType

logger = logging.getLogger(__name__)

# Post-processing operations that return at most as many rows as they receive.
# Any other step is unbounded for planning: ``resample`` fills every period in
# the range, ``prophet`` appends forecast periods, and operations registered
# through ``EXTRA_PANDAS_POSTPROCESSING_OPS`` are unknown.
_ROW_PRESERVING_OPERATIONS = frozenset(
    {
        "aggregate",
        "boxplot",
        "compare",
        "contribution",
        "cum",
        "diff",
        "flatten",
        "geodetic_parse",
        "geohash_decode",
        "geohash_encode",
        "histogram",
        "pivot",
        "rank",
        "rename",
        "rolling",
        "select",
        "sort",
    }
)


@dataclass(frozen=True)
class InlineExportPlan:
    """Queries planned for a direct download and their row budget."""

    #: Resolved query contexts by chart id. ``None`` marks a chart with no
    #: query context, which the workbook lists as such.
    query_contexts: ResolvedQueryContexts
    #: Combined row limit of the charts in ``query_contexts``.
    requested_rows: int
    #: Configured limit for direct downloads.
    max_rows: int
    #: Charts left out of the download, mapped to an ``email.ERROR_*`` reason.
    #: A chart is never in both this and ``query_contexts``.
    skipped: dict[int, str] = field(default_factory=dict)

    @property
    def fits_row_budget(self) -> bool:
        """Return whether the export can run during the request."""
        return self.requested_rows <= self.max_rows

    @property
    def needs_background_export(self) -> bool:
        """Return whether only a queued export has any chart to run.

        True when no chart has a query to run and at least one was left out
        for having no known row bound, which only the queued export can run.
        The download would hold nothing but the summary sheet.
        """
        return email.ERROR_UNBOUNDED in self.skipped.values() and all(
            query_context is None for query_context in self.query_contexts.values()
        )


@dataclass(frozen=True)
class _Dataset:
    """What a chart's dataset contributes to sizing its queries."""

    #: SQL of every saved metric, by metric name.
    metric_expressions: dict[str, str]
    #: Database backend, so metric SQL is parsed in its own dialect.
    engine: str


def _dataset_of(chart: Any) -> _Dataset:
    """Describe the chart's dataset, falling back to an empty one."""
    try:
        datasource = chart.datasource
        metrics = getattr(datasource, "metrics", None) or []
        database = getattr(datasource, "database", None)
        return _Dataset(
            metric_expressions={
                metric.metric_name: metric.expression
                for metric in metrics
                if metric.expression
            },
            engine=getattr(database, "backend", None) or "base",
        )
    except Exception:  # pylint: disable=broad-except
        # Without the dataset no metric can be proven to aggregate, which only
        # costs the query its row limit instead of a single row.
        logger.warning(
            "Could not read the dataset of chart %s while planning Excel export",
            getattr(chart, "id", None),
            exc_info=True,
        )
        return _Dataset(metric_expressions={}, engine="base")


def _aggregates(metric: Any, dataset: _Dataset) -> bool:
    """Return whether a metric provably collapses the rows it reads."""
    if isinstance(metric, str):
        expression = dataset.metric_expressions.get(metric)
    elif not isinstance(metric, dict):
        return False
    elif metric.get("expressionType") == AdhocMetricExpressionType.SIMPLE:
        # A simple metric is the column wrapped in the requested aggregation.
        return bool(metric.get("aggregate"))
    else:
        expression = metric.get("sqlExpression")
    if not isinstance(expression, str):
        return False
    # Custom SQL need not aggregate: `amount` is a valid metric expression and
    # returns one row per source row, so an unprovable expression is not one.
    return has_aggregate(expression, dataset.engine, fail_open=False)


def _returns_single_row(query: dict[str, Any], chart: Any) -> bool:
    """Return whether the query provably returns exactly one aggregate row."""
    if (
        query.get("columns") != []
        # ``QueryObject`` promotes the deprecated ``groupby`` into ``columns``.
        or query.get("groupby")
        or query.get("is_timeseries")
    ):
        # Anything grouped returns one row per group, bounded by the row limit.
        return False
    metrics = query.get("metrics")
    if not isinstance(metrics, list) or not metrics:
        return False
    dataset = _dataset_of(chart)
    return all(_aggregates(metric, dataset) for metric in metrics)


def _schema_row_limit(value: Any) -> int | None:
    """Coerce a row limit the way ``ChartDataQueryContextSchema`` does.

    Its ``row_limit`` is a non-strict ``fields.Integer``, so the execution path
    accepts every value ``int()`` converts -- ``"1000"`` and ``1000.0`` included.
    Planning has to read those the same way or it rejects an export that would
    have run. ``None`` marks a limit the schema would refuse, which leaves the
    query unbounded as far as planning can tell.
    """
    try:
        row_limit = int(value)
    except (TypeError, ValueError):
        return None
    # ``Range(min=0)`` rejects a negative limit.
    return row_limit if row_limit >= 0 else None


def _post_processing_adds_no_rows(query: dict[str, Any]) -> bool:
    """Return whether every post-processing step keeps the query's row bound."""
    steps = query.get("post_processing") or []
    if not isinstance(steps, list):
        return False
    # ``QueryObject`` drops empty steps before running the rest.
    return all(
        isinstance(step, dict) and step.get("operation") in _ROW_PRESERVING_OPERATIONS
        for step in steps
        if step
    )


def _finite_row_limit(query: Any, chart: Any) -> int | None:
    """Return a safe upper bound for one query's result rows."""
    if not isinstance(query, dict):
        return None
    # Grouping sets do not apply row_limit and may fan out into several queries.
    if query.get("grouping_sets"):
        return None
    # Checked before the single-row case: resampling one row can still fill
    # every period of the time range.
    if not _post_processing_adds_no_rows(query):
        return None
    if _returns_single_row(query, chart):
        return 1
    # An omitted, null or zero limit runs under the configured default.
    default_row_limit: int = current_app.config["ROW_LIMIT"]
    if (raw_row_limit := query.get("row_limit")) is None:
        return default_row_limit
    row_limit = _schema_row_limit(raw_row_limit)
    if row_limit is None:
        return None
    return row_limit or default_row_limit


def _chart_row_total(query_context: dict[str, Any], chart: Any) -> int | None:
    """Rows a chart's queries may return, or ``None`` if any is unbounded."""
    total = 0
    for query in query_context["queries"]:
        row_limit = _finite_row_limit(query, chart)
        if row_limit is None:
            return None
        total += row_limit
    return total


def plan_inline_export(dashboard: Any) -> InlineExportPlan:
    """Resolve a dashboard's queries and calculate its direct-download size.

    A chart whose queries cannot be bounded is left out of the download and
    listed on the summary sheet, so one such chart (a pivot table with
    non-additive metrics always uses grouping sets) does not block the rest.
    """
    query_contexts: ResolvedQueryContexts = {}
    skipped: dict[int, str] = {}
    requested_rows = 0
    for chart in get_charts_in_layout_order(dashboard):
        if semantic_chart_refusal(
            chart.datasource_type,
            chart.viz_type,
            form_data=saved_chart_form_data(chart),
        ):
            skipped[chart.id] = email.ERROR_UNSUPPORTED_CHART_TYPE
            continue
        try:
            form_data = json.loads(chart.params or "{}")
        except (TypeError, ValueError):
            form_data = {}
        if not isinstance(form_data, dict):
            form_data = {}
        datasource_b = form_data.get("datasource_b")
        if (
            form_data.get("use_secondary_dataset")
            and isinstance(datasource_b, str)
            and datasource_b
        ):
            skipped[chart.id] = email.ERROR_MULTI_DATASET_PARTIAL
            continue
        try:
            query_context = resolve_query_context(chart)
        except SoftTimeLimitExceeded:
            raise
        except Exception:  # pylint: disable=broad-except
            # Same reason the queued export reports for a failed chart.
            logger.exception("Skipping chart %s while planning Excel export", chart.id)
            skipped[chart.id] = email.ERROR_GENERAL
            continue
        if query_context is None:
            query_contexts[chart.id] = None
            continue
        chart_rows = _chart_row_total(query_context, chart)
        if chart_rows is None:
            logger.info(
                "Leaving chart %s out of a direct Excel export: its queries "
                "have no row bound known before they run",
                chart.id,
            )
            skipped[chart.id] = email.ERROR_UNBOUNDED
            continue
        query_contexts[chart.id] = query_context
        requested_rows += chart_rows
    return InlineExportPlan(
        query_contexts=query_contexts,
        requested_rows=requested_rows,
        max_rows=current_app.config["EXCEL_EXPORT_SYNC_MAX_ROWS"],
        skipped=skipped,
    )
