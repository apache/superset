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
Canvas export API for superset-core.

Provides dependency-injected functions that will be replaced by host
implementations during initialization.

Usage:
    from superset_core.canvas.export import (
        can_export_canvas,
        can_export_data,
        run_canvas_widget,
    )

    # The run functions also refuse without the export permission; checking
    # first lets a route answer 403 before it starts work.
    if can_export_canvas(canvas_id) and can_export_data():
        result = run_canvas_widget(canvas_id, node_id, filters, cross_filters)
"""

from collections.abc import Iterator, Mapping
from contextlib import AbstractContextManager
from typing import Any
from uuid import UUID

from superset_core.canvas.export_types import CanvasExportInfo, CanvasWidgetResult


def run_canvas_widget(
    canvas_id: int | UUID,
    node_id: str,
    filters: Mapping[str, Any],
    cross_filters: Mapping[str, Any],
) -> CanvasWidgetResult:
    """
    Run one data widget of a canvas as the current user, with filters applied.

    Checks canvas read access and the data export permission itself. Unlike
    ``iter_canvas_widget_results``, failures raise and ``skipped_reason`` is
    always ``None`` on the returned result. A filter value that passes the shape
    check but is not a valid ``RuntimeFilter``, or more than 100 filters reaching
    the widget, fails the widget rather than being dropped, so this raises.

    :param canvas_id: The canvas ID or UUID.
    :param node_id: The ID of the widget node in the canvas.
    :param filters: Filter values, keyed by the node that sets them.
    :param cross_filters: Cross-filter values, keyed by the node that sets them.
    :returns: The widget's query results.
    :raises Exception: A not-found exception (HTTP 404 semantics) if the canvas
        is missing, unreadable or has the feature flag off, or has no such node;
        a forbidden exception (HTTP 403 semantics) without the data export
        permission; a security exception (HTTP 403 semantics) if the user may not
        access the dataset or semantic view; or a query-failure exception if the
        query fails.
    :raises ValueError: If the node is not a data widget.
    """
    raise NotImplementedError("Function will be replaced during initialization")


def iter_canvas_widget_results(
    canvas_id: int | UUID,
    filters: Mapping[str, Any],
    cross_filters: Mapping[str, Any],
) -> Iterator[CanvasWidgetResult]:
    """
    Yield the results of each data widget on a canvas, with filters applied.

    Widgets come in reading order across all tabs. A widget whose query fails
    yields a result with ``skipped_reason`` set to ``SkipReason.GENERAL`` and
    no queries, logged, instead of raising; this includes a filter value that
    passes the shape check but is not a valid ``RuntimeFilter``, or more than 100
    filters reaching the widget, which fail the widget rather than being dropped.
    A missing or unreadable canvas yields nothing. A Celery soft time limit
    propagates.

    :param canvas_id: The canvas ID or UUID.
    :param filters: Filter values, keyed by the node that sets them.
    :param cross_filters: Cross-filter values, keyed by the node that sets them.
    :returns: An iterator of per-widget results.
    :raises Exception: A forbidden exception (HTTP 403 semantics) without the
        data export permission, raised by the call itself rather than when the
        first result is requested.
    """
    raise NotImplementedError("Function will be replaced during initialization")


def describe_canvas_export(
    canvas_id: int | UUID,
    filters: Mapping[str, Any],
    cross_filters: Mapping[str, Any],
) -> CanvasExportInfo:
    """
    Describe the canvas for an export: title, URL and applied filters.

    ``applied_filters`` lists, in reading order, each filter and cross-filter
    value that converts to a ``RuntimeFilter`` and reaches at least one data
    widget bound to that filter's dataset or semantic view. Each entry's
    ``name`` is the setting node's title and ``display_value`` is the values
    joined, or the time range.

    :param canvas_id: The canvas ID or UUID.
    :param filters: Filter values, keyed by the node that sets them.
    :param cross_filters: Cross-filter values, keyed by the node that sets them.
    :returns: The canvas export metadata.
    :raises Exception: A not-found exception (HTTP 404 semantics) if the canvas
        is missing, unreadable or has the feature flag off.
    """
    raise NotImplementedError("Function will be replaced during initialization")


def can_export_canvas(canvas_id: int | UUID) -> bool:
    """
    Check whether the current user may export a canvas.

    Does not check the data export permission; see ``can_export_data()``.

    :param canvas_id: The canvas ID or UUID.
    :returns: True if the user can read the canvas; False if it does not exist,
        is unreadable, or the feature flag is off.
    """
    raise NotImplementedError("Function will be replaced during initialization")


def can_export_data() -> bool:
    """
    Check whether the current user may export chart data.

    :returns: True if the user holds the export permission.
    """
    raise NotImplementedError("Function will be replaced during initialization")


def as_user(user_id: int) -> AbstractContextManager[None]:
    """
    Run the enclosed block as the given user.

    Background tasks use this because the task framework does not set a user.

    :param user_id: The ID of the user to act as: the requester's ID, recorded
        server-side when the request is made. Never pass a client-supplied value.
    :returns: A context manager that restores the previous user on exit.
    :raises ValueError: On entry, if no user has the given ID or the user is
        inactive.
    """
    raise NotImplementedError("Function will be replaced during initialization")
