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
"""Visualization compatibility policy for semantic-view charts and images."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TYPE_CHECKING

from flask_babel import lazy_gettext as _
from flask_babel.speaklater import LazyString

from superset.common.utils.time_grain_utils import normalize_saved_axes
from superset.exceptions import QueryObjectValidationError
from superset.utils import json

if TYPE_CHECKING:
    from superset.common.query_context import QueryContext

UNSUPPORTED_SEMANTIC_CHART_TYPES: dict[str, LazyString] = {
    "histogram_v2": _(
        "Histogram is not yet supported on semantic views. "
        "Use a Bar or Table chart with an explicit count metric."
    ),
    "cal_heatmap": _(
        "Calendar Heatmap is not yet supported on semantic views. "
        "Use a Line or Bar chart."
    ),
    "time_table": _(
        "Time-series Table is not yet supported on semantic views. "
        "Use a Table chart with an explicit time dimension."
    ),
    "time_pivot": _(
        "Time-series Period Pivot is not yet supported on semantic views. "
        "Use a Line or Bar chart."
    ),
    "rose": _(
        "Nightingale Rose is not yet supported on semantic views. "
        "Use a Line or Bar chart."
    ),
    "horizon": _(
        "Horizon is not yet supported on semantic views. Use a Line or Bar chart."
    ),
    "paired_ttest": _(
        "Paired t-test is not yet supported on semantic views. "
        "Use a Table chart to inspect the metric by time."
    ),
}

PARTITION_TIME_SERIES_REFUSAL: LazyString = _(
    "Partition time-series options are not yet supported on semantic views. "
    'Choose "Not Time Series" or use a Line or Bar chart.'
)


def _refusal(viz_type: str, form_data: Mapping[str, Any] | None) -> LazyString | None:
    """Return the refusal for a chart type and its options, if any.

    Partition sends a time-series query for every option except "Not Time
    Series". Semantic views return no timestamp column for it, so most of those
    options compute wrong values. Aggregate Sum is refused too: it means a sum
    of per-period values, which a semantic view's whole-range value matches
    only for additive metrics. This guards what Explore sends; it is not an
    access-control boundary.
    """
    if message := UNSUPPORTED_SEMANTIC_CHART_TYPES.get(viz_type):
        return message
    time_series_option: object = (form_data or {}).get("time_series_option")
    if viz_type == "partition" and time_series_option not in (None, "not_time"):
        return PARTITION_TIME_SERIES_REFUSAL
    return None


def saved_chart_form_data(chart: Any) -> dict[str, Any]:
    """Return a semantic chart's saved options, or ``{}``.

    Ordinary charts are not parsed, and malformed saved options read as empty
    so one bad chart cannot fail an export or image request.
    """
    if chart.datasource_type != "semantic_view":
        return {}
    try:
        params: object = json.loads(chart.params or "{}")
    except (TypeError, ValueError):
        return {}
    return params if isinstance(params, dict) else {}


def validate_semantic_chart_type(
    datasource_type: str,
    viz_type: object,
    *,
    form_data: Mapping[str, Any] | None = None,
) -> None:
    """Reject visualizations whose input contract semantic views cannot supply."""
    if datasource_type != "semantic_view" or viz_type is None:
        return
    if not isinstance(viz_type, str):
        raise QueryObjectValidationError(str(_("Chart type must be a string.")))
    if message := _refusal(viz_type, form_data):
        raise QueryObjectValidationError(str(message))


def semantic_chart_refusal(
    datasource_type: object,
    viz_type: object,
    *,
    form_data: Mapping[str, Any] | None = None,
) -> str | None:
    """Return why a chart cannot run on a semantic view, or ``None``."""
    if datasource_type != "semantic_view" or not isinstance(viz_type, str):
        return None
    message: LazyString | None = _refusal(viz_type, form_data)
    return str(message) if message else None


def validate_query_context_chart_type(query_context: QueryContext) -> None:
    """Refuse a query context whose chart type semantic views cannot supply.

    The request's ``viz_type`` and options win, so Explore can switch a saved
    chart to a supported type or option; the saved chart's type and options are
    the fallback when the request carries no type.
    """
    datasource_type: str = query_context.datasource.type
    if datasource_type != "semantic_view":
        return
    form_data: Mapping[str, Any] = query_context.form_data or {}
    viz_type: object = form_data.get("viz_type")
    if not viz_type and query_context.slice_ is not None:
        viz_type = query_context.slice_.viz_type
        form_data = saved_chart_form_data(query_context.slice_)
    validate_semantic_chart_type(datasource_type, viz_type, form_data=form_data)
    if viz_type == "mixed_timeseries" and any(
        query.extras.get("dimension_grains") for query in query_context.queries
    ):
        _validate_shared_axis(query_context, form_data.get("x_axis"))


def _validate_shared_axis(query_context: QueryContext, axis: object) -> None:
    """Compare bound grains: narrowing can change an omitted axis default."""
    from superset.semantic_layers.mapper import validate_mapped_grains

    name: object = axis
    if isinstance(axis, Mapping):
        # Match the legacy physical references normalized by _x_axis_column.
        name = axis.get("column_name")
        if not isinstance(name, str) or not name:
            name = axis.get("sqlExpression")
    if not isinstance(name, str) or len(query_context.queries) != 2:
        return
    grains: set[str | None] = {
        member.grain.representation if member.grain else None
        for query in query_context.queries
        for member in validate_mapped_grains(query)[0].dimensions
        if member.name == name
    }
    if len(grains) > 1:
        raise QueryObjectValidationError(
            "Mixed charts require one grain for the shared axis."
        )


def pin_saved_chart_type(
    payload: dict[str, Any], datasource_type: object, viz_type: object
) -> None:
    """Stamp a refused saved chart's type onto a replayed query context.

    A saved query context is replayed verbatim, so its ``form_data.viz_type``
    can be stale after the chart's type changed. Replace refused types and
    retain the Box Plot type for dashboard axis replay. Other supported
    charts keep their saved export post-processing.
    """
    saved_form_data: dict[str, Any] = payload.get("form_data") or {}
    if datasource_type == "semantic_view":
        normalize_saved_axes(payload, viz_type)
    if (
        semantic_chart_refusal(datasource_type, viz_type) is None
        and semantic_chart_refusal(datasource_type, saved_form_data.get("viz_type"))
        is None
    ):
        return
    payload["form_data"] = {**saved_form_data, "viz_type": viz_type}
