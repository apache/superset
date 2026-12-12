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

"""Ordering rules for semantic queries: default order and sortable metrics."""

from collections.abc import Collection, Iterable
from dataclasses import replace
from typing import Any

import pyarrow as pa
from flask_babel import gettext as _
from superset_core.semantic_layers.types import (
    DimensionSelection,
    OrderDirection,
    SemanticQuery,
)


def unselected_sort_metric(
    orderby: Iterable[Any],
    *,
    selected_metrics: Collection[Any],
    metric_names: Collection[str],
    dimension_names: Collection[str],
) -> str | None:
    """Return the first view metric that *orderby* sorts by but the query omits.

    A provider can sort only by metrics the query selects, and one that ignores
    an unselected metric sort key would return an arbitrary top N. A name that
    is also a dimension orders by the dimension. Only ``orderby`` is checked:
    a group limit's ``series_limit_metric`` may rank by any view metric, which
    is how Box Plot's "Series limit by" works.
    """
    entry: Any
    for entry in orderby:
        if not isinstance(entry, (list, tuple)) or not entry:
            continue
        element: Any = entry[0]
        if (
            isinstance(element, str)
            and element in metric_names
            and element not in dimension_names
            and element not in selected_metrics
        ):
            return element
    return None


def unselected_sort_metric_message(metric_label: str) -> str:
    """Explain the refusal of a sort by a metric the chart does not query."""
    return _(
        "Cannot sort by metric %(metric)s because it is not among the "
        "chart's metrics. Add it to the chart's metrics or change the "
        "sort.",
        metric=metric_label,
    )


def default_order_dimension(query: SemanticQuery) -> DimensionSelection | None:
    """Return the dimension an unordered query sorts by, or ``None``.

    This is the default stated on ``SemanticQuery``: the first selected date,
    timestamp or time dimension, used only when the query has no ``order``.
    """
    if query.order:
        return None
    return next(
        (
            dimension
            for dimension in query.dimensions
            if pa.types.is_date(dimension.type)
            or pa.types.is_timestamp(dimension.type)
            or pa.types.is_time(dimension.type)
        ),
        None,
    )


def with_default_order(query: SemanticQuery) -> SemanticQuery:
    """Return *query* with its default chronological order filled in.

    The provider receives this order on dispatch, and the semantic cache uses
    it to decide which cached rows a query may reuse.
    """
    dimension: DimensionSelection | None = default_order_dimension(query)
    if dimension is None:
        return query
    return replace(query, order=[(dimension, OrderDirection.ASC)])
