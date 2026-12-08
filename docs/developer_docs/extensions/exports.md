---
title: Exports
sidebar_position: 12
---

<!--
Licensed to the Apache Software Foundation (ASF) under one
or more contributor license agreements.  See the NOTICE file
distributed with this work for additional information
regarding copyright ownership.  The ASF licenses this file
to you under the Apache License, Version 2.0 (the
"License"); you may not use this file except in compliance
with the License.  You may obtain a copy of the License at

  http://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing,
software distributed under the License is distributed on an
"AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
KIND, either express or implied.  See the License for the
specific language governing permissions and limitations
under the License.
-->

# Exports

The `superset_core.exports` module lets extensions read chart and dashboard data and write it somewhere else, such as a file or a spreadsheet service. The host runs the queries, so data access rules apply to every call.

## Functions

Import them from `superset_core.exports.export`.

| Signature | Purpose |
| --- | --- |
| `run_query_context(payload: dict[str, Any]) -> list[ChartQueryResult]` | Runs a chart query context, as sent to `/api/v1/chart/data`, as the current user. |
| `iter_dashboard_chart_results(dashboard_id: UUID, active_data_mask: dict[str, Any]) -> Iterator[ChartResult]` | Yields the result of each chart on a dashboard, with the active filters applied. |
| `describe_dashboard_export(dashboard_id: UUID, active_data_mask: dict[str, Any]) -> DashboardExportInfo` | Returns the title, links and applied filters that accompany a dashboard export. |
| `build_tab_name(raw: str, used: set[str], max_len: int) -> str` | Returns a sheet tab name within `max_len` that is unique case-insensitively. Pass one `used` set for the whole spreadsheet, empty or holding lowercased names. Each call adds the lowercased name it returns. A collision gets a `~N` suffix. `max_len` must be at least 4, or a `ValueError` is raised. |
| `can_export_data() -> bool` | Checks that the current user holds the export permission. |
| `can_export_dashboard(dashboard_id: UUID) -> bool` | Checks that the current user holds the dashboard export permission and can access the dashboard. It does not check the data export permission. |
| `as_user(user_id: int) -> AbstractContextManager[None]` | Runs the enclosed block as the given user. Pass the requester's ID, recorded server-side when the request is made, never a client-supplied value. |

`active_data_mask` is the dashboard's active filter state, keyed by filter ID.

Dashboard identifiers passed to these functions are `uuid.UUID` objects. `ChartResult.chart_id` and the keys in `DashboardExportInfo.chart_urls` are chart `uuid.UUID` objects. Superset resolves dashboard UUIDs to its internal integer IDs before applying filters and running queries. The `as_user(user_id)` argument and the `run_query_context(payload)` request body keep their existing types. If a menu supplies an integer dashboard ID, resolve the dashboard through `superset_core.common.daos.DashboardDAO` and pass its `uuid` to the export functions.

`run_query_context` always returns JSON rows and ignores the payload's `result_format`. Its `result_type` must be `full` (the default), `results`, `post_processed`, `samples` or `drill_detail`; types that return no rows, such as `query` or `columns`, raise a `ValueError`. A malformed payload raises a `ValidationError`.

Each query can override `result_type`. A missing or null query-level type inherits the context's type. Client processing applies only to queries whose effective type is `post_processed`, and it leaves numbers unformatted, with empty pivot cells as `None`; raw query results in the same payload keep their original rows and column types. Results remain in query order.

While it runs, the payload is the form data that Jinja macros such as `url_param` and `filter_values` read. Inside an HTTP request those macros read the request instead, so call `run_query_context` from a background task.

With `post_processed`, the rows are the table the chart displays, such as a pivot table. Hierarchical column names are joined with spaces. A pivot with multiple row dimensions exports each dimension as a separate leading column, preserving its values even when joining them with spaces would produce identical labels. Named dimensions use their index names; unnamed dimensions use `row_1`, `row_2`, and so on. A single row dimension uses a blank (`""`) column name. Default positional indexes, such as those of Table charts, are omitted. Duplicate column names receive a ` (1)`, ` (2)`, and so on suffix so every value has a unique record key. `colnames` and `coltypes` describe the exported rows.

## Result types

Import them from `superset_core.exports.types`. All are frozen dataclasses except the enums.

- `ChartQueryResult`: `colnames`, `coltypes` (a list of `GenericDataType`) and `data` (a list of row dicts) for one query.
- `ChartResult`: `chart_id` (a chart UUID), `chart_name`, `queries` (a list of `ChartQueryResult`) and `skipped_reason`.
- `DashboardExportInfo`: `title`, `permalink_url`, `applied_filters` and `chart_urls` (chart UUID to URL).
- `AppliedFilter`: a filter `name` and its `display_value`.
- `GenericDataType`: `NUMERIC`, `STRING`, `TEMPORAL`, `BOOLEAN` or `MULTI_VALUE`.
- `SkipReason`: `no-query-context`, `unbounded-query` or `general-exception`. `iter_dashboard_chart_results` never returns `unbounded-query`; only Superset's own Excel export planning sets it.

`iter_dashboard_chart_results` does not raise when a chart query fails. It yields a `ChartResult` with `skipped_reason` set and an empty `queries` list, then continues with the next chart. A chart without a UUID and a Celery soft timeout propagate to the caller.

## Errors

The host raises its own exception classes, which extensions cannot import. Catch them by meaning:

| Function | Raises |
| --- | --- |
| `run_query_context` | A security exception (HTTP 403 semantics) when the user may not access the datasource. A marshmallow `ValidationError` for a malformed payload, and a `ValueError` for a result type without rows. A query-failure exception when the query is invalid, fails in the database or cannot be loaded from the cache. |
| `iter_dashboard_chart_results` | Nothing for a failing chart, which yields a skipped result instead. A missing dashboard, or one the user cannot access, yields no results. A chart without a UUID raises `ValueError`; a Celery soft time limit propagates. |
| `describe_dashboard_export` | A not-found exception (HTTP 404 semantics) for a missing dashboard, a security exception (HTTP 403 semantics) when the user cannot access it, and `ValueError` if a chart has no UUID. |
| `run_canvas_widget` | A not-found exception (HTTP 404 semantics) for a missing or unreadable canvas, the CANVAS feature flag being off, a node that does not exist, or a node whose widget type or entity does not resolve. A `ValueError` for a node that is not a data widget. A pydantic `ValidationError` (not marshmallow's) for a filter value that passes the shape check but is invalid, or when more than 100 filters reach the widget; treat it as HTTP 400. A security exception (HTTP 403 semantics) and query-failure exceptions from the query, as for `run_query_context`. |
| `iter_canvas_widget_results` | Nothing for a failing widget, including one with an invalid filter value, which yields a result skipped with `SkipReason.GENERAL` instead. A missing or unreadable canvas yields no results; a Celery soft time limit propagates. |
| `describe_canvas_export` | A not-found exception (HTTP 404 semantics) for a missing or unreadable canvas. |
| `can_export_canvas` | Never raises; returns `False` when the canvas is missing or unreadable. |
| `as_user` | A `ValueError` on entry when no user has the given ID. |

`applied_filters` from `describe_dashboard_export` lists the dashboard's native filters only, by their configured names. Cross-filters are not included, because exports do not apply them. A filter is listed only when the export applies it, by the same rules as the query: an entry in `active_data_mask` needs non-empty `extraFormData`, and a filter with no entry is listed with its saved default.

URLs from `describe_dashboard_export` resolve inside Celery workers, so they are safe to use in background tasks.

## Permissions

`run_query_context` and `iter_dashboard_chart_results` check data access: the datasource, row-level security and dashboard membership. They do not check the export permission. Your extension must check it:

- Call `can_export_data()` before `run_query_context`.
- Call both `can_export_data()` and `can_export_dashboard(dashboard_id)` before any dashboard export. `can_export_dashboard` covers the dashboard export permission and dashboard access, not the data export permission.

Return a 403 from your endpoint when the check fails.

## Background tasks

The [task framework](./tasks.md) does not set a user in background tasks. Wrap the work in `as_user` so queries run with the permissions of the user who started the export:

```python
from superset_core.exports.export import as_user, iter_dashboard_chart_results

with as_user(user_id):
    for chart in iter_dashboard_chart_results(dashboard_id, active_data_mask):
        ...
```

Take `user_id` from the request's authenticated user and store it with the task; never accept it from the client. Check `can_export_data` and `can_export_dashboard` before queuing the task, and again inside `as_user` if the task may run long after the request.

## Example

An endpoint that exports the data of a single chart. See [REST API Endpoints](./contribution-types.md#rest-api-endpoints) for the registration pattern.

```python
from flask import request, Response
from flask_appbuilder.api import expose, permission_name, protect, safe
from superset_core.exports.export import can_export_data, run_query_context
from superset_core.rest_api.api import RestApi
from superset_core.rest_api.decorators import api


@api(id="chart_export_api", name="Chart Export API", description="Exports chart data")
class ChartExportAPI(RestApi):
    class_permission_name = "chart_export_api"

    @expose("/export", methods=("POST",))
    @protect()
    @safe
    @permission_name("read")
    def export(self) -> Response:
        if not can_export_data():
            return self.response(403, message="Export not permitted")
        results = run_query_context(request.json["query_context"])
        rows = [result.data for result in results]
        return self.response(200, result={"rows": rows})
```

## Canvas widgets

The `superset_core.canvas.export` module exports the data of canvas widgets, with the same rows the widget shows. These functions run in the backend. Your extension sends the filter values from its frontend to its own backend route.

| Signature | Purpose |
| --- | --- |
| `run_canvas_widget(canvas_id: int \| UUID, node_id: str, filters: Mapping[str, Any], cross_filters: Mapping[str, Any]) -> CanvasWidgetResult` | Runs one data widget as the current user. Failures raise. |
| `iter_canvas_widget_results(canvas_id: int \| UUID, filters: Mapping[str, Any], cross_filters: Mapping[str, Any]) -> Iterator[CanvasWidgetResult]` | Yields one result per data widget, across all tabs, in reading order. A failing widget yields a skipped result. |
| `describe_canvas_export(canvas_id: int \| UUID, filters: Mapping[str, Any], cross_filters: Mapping[str, Any]) -> CanvasExportInfo` | Returns the title, URL and applied filters that accompany a canvas export. |
| `can_export_canvas(canvas_id: int \| UUID) -> bool` | Checks that the current user can read the canvas. |

`CanvasWidgetResult` has `node_id`, `widget_id`, `title`, `queries` (a list of `ChartQueryResult`) and `skipped_reason`. `CanvasExportInfo` has `title`, `url` and `applied_filters` (a list of `AppliedFilter`). Import both from `superset_core.canvas.export_types`.

### Building the inputs

`filters` and `cross_filters` map the ID of the node that sets a value to that value. Build them in the frontend from `canvas.getWidget(nodeId)` or `canvas.getWidgets()`. Each widget has a `filters` list and a `crossFilters` list of `{ filterNodeId, value }` entries. Collapse each list into a map from `filterNodeId` to `value`.

A widget-menu command receives `{ canvasId, nodeId }`. Send these with the two maps to your backend route.

Superset decides which values reach which widget. It ignores values from nodes that do not reach the widget, or that are not in the canvas. It also ignores values it cannot turn into a filter. A value that has the right shape but is invalid, such as a time range that does not parse, fails the widget. Cross-filters are applied, unlike in dashboard exports. If cross-filters are turned off in the canvas settings, they are ignored.

### Published canvas only

Every function reads the published canvas. It does not see a draft or an older version. Hide your menu item while the page shows either one. Listen to `canvas.onDidChangeActiveCanvas`, and dispose your widget-menu registration while `canvas.getActiveCanvas()` has a `draft` or a `previewedVersion`. Register it again when neither is set.

A canvas published after the page loaded is not detected. The export reads the newest published canvas.

### Permissions

Every function checks that the user can read the canvas. A canvas that is missing, unreadable, or hidden by the `CANVAS` feature flag counts as not found. Data access, row-level security and caching apply to each widget as on screen.

These functions do not check the export permission. Call both `can_export_canvas(canvas_id)` and `can_export_data()` before any export, and return a 403 when either is false.

### Background tasks

Run canvas exports inside `as_user`, as described in [Background tasks](#background-tasks). Take `user_id` from the authenticated request, never from the client.

```python
from superset_core.canvas.export import (
    describe_canvas_export,
    iter_canvas_widget_results,
)
from superset_core.exports.export import as_user

with as_user(user_id):
    info = describe_canvas_export(canvas_id, filters, cross_filters)
    for result in iter_canvas_widget_results(canvas_id, filters, cross_filters):
        if result.skipped_reason is not None:
            continue
        for query in result.queries:
            ...
```
