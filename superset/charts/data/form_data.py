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

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, TYPE_CHECKING

from flask import g

if TYPE_CHECKING:
    from superset.common.query_context import QueryContext
    from superset.common.query_object import QueryObject


def set_form_data(form_data: dict[str, Any]) -> None:
    """Expose chart data request fields to Jinja template macros."""
    g.form_data = form_data


def _serialize_query(
    query: QueryObject,
    form_data: dict[str, Any],
    time_range: str | None = None,
) -> dict[str, Any]:
    """Serialize query fields consumed by the Jinja form-data fallback.

    ``time_range`` is an optional overlay for callers that deliberately leave
    ``QueryObject.time_range`` unset (tabular queries, so relative ranges keep
    ``from_dttm``/``to_dttm`` in the cache key). Chart and async callers omit
    it so ``get_time_filter()`` matches the chart-data API: a TEMPORAL_RANGE
    filter alone is not a published time range.
    """
    query_data = dict(query.to_dict())
    # A range the query context factory moved out of a TEMPORAL_RANGE filter
    # goes back into that filter, as the request sent it, not out as
    # ``time_range``. Every ``QueryObject`` has the list; the tolerant read is for
    # callers that pass a stand-in without it.
    range_filters = getattr(query, "folded_time_range_filters", None)
    if not isinstance(range_filters, list):
        range_filters = []
    query_data["filters"] = [*query.filter, *range_filters]
    resolved = time_range
    if resolved is None and not range_filters:
        resolved = query.time_range
    if resolved is not None:
        query_data["time_range"] = resolved
    if url_params := form_data.get("url_params"):
        query_data["url_params"] = url_params
    return query_data


def set_query_context_form_data(
    query_context: QueryContext,
    datasource_id: int | str,
    datasource_type: str,
    time_range: str | None = None,
) -> None:
    """Expose a programmatically-created query like a chart data API request."""
    form_data = query_context.form_data or {}
    set_form_data(
        {
            "datasource": {"id": datasource_id, "type": datasource_type},
            "queries": [
                _serialize_query(query, form_data, time_range)
                for query in query_context.queries
            ],
            "form_data": form_data,
            "result_type": getattr(query_context, "result_type", None),
            "chart_has_base_axis": getattr(query_context, "chart_has_base_axis", None),
        }
    )


@contextmanager
def scoped_query_context_form_data(
    query_context: QueryContext,
    datasource_id: int | str,
    datasource_type: str,
) -> Iterator[None]:
    """
    Expose a programmatically-created query like a chart data API request for
    the duration of the block, then put back whatever ``g.form_data`` held.

    For callers that run several query contexts in one app context (such as
    cache warm-up over a dashboard's charts), so one chart's fields are not
    read by the next.
    """
    missing = object()
    previous = getattr(g, "form_data", missing)
    set_query_context_form_data(query_context, datasource_id, datasource_type)
    try:
        yield
    finally:
        if previous is missing:
            g.pop("form_data", None)
        else:
            g.form_data = previous


def set_checked_form_data(query_context: QueryContext) -> None:
    """
    Expose the first query the time range limits checked to the Jinja macros
    that read the request's form data, which can carry keys the check never
    reads.
    """
    from superset.time_range_limits.enforcement import first_checked_query

    query = first_checked_query(query_context)
    g.form_data_checked = (
        _serialize_query(query, query_context.form_data or {}) if query else {}
    )
