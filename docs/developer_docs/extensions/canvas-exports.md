---
title: Canvas exports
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

# Canvas exports

The `superset_core.canvas.export` module lets extensions export the data of canvas widgets, with the same rows the widget shows, and write it somewhere else, such as a file or a spreadsheet service. The host runs the queries, so data access rules apply to every call. These functions run in the backend. Your extension sends the filter values from its frontend to its own backend route.

## Functions

Import them from `superset_core.canvas.export`.

| Signature | Purpose |
| --- | --- |
| `run_canvas_widget(canvas_id: int \| UUID, node_id: str, filters: Mapping[str, Any], cross_filters: Mapping[str, Any]) -> CanvasWidgetResult` | Runs one data widget as the current user. Checks the data export permission. Failures raise. |
| `iter_canvas_widget_results(canvas_id: int \| UUID, filters: Mapping[str, Any], cross_filters: Mapping[str, Any]) -> Iterator[CanvasWidgetResult]` | Yields one result per data widget, across all tabs, in reading order. Checks the data export permission. A failing widget yields a skipped result. |
| `describe_canvas_export(canvas_id: int \| UUID, filters: Mapping[str, Any], cross_filters: Mapping[str, Any]) -> CanvasExportInfo` | Returns the title, URL and applied filters that accompany a canvas export. |
| `can_export_canvas(canvas_id: int \| UUID) -> bool` | Checks that the current user can read the canvas. |
| `can_export_data() -> bool` | Checks that the current user holds the data export permission. |
| `as_user(user_id: int) -> AbstractContextManager[None]` | Runs the enclosed block as the given user. Pass the requester's ID, recorded server-side when the request is made, never a client-supplied value. |

## Result types

Import them from `superset_core.canvas` or `superset_core.canvas.export_types`. All are frozen dataclasses except the enums.

- `CanvasWidgetResult`: `node_id`, `widget_id`, `title`, `queries` (a list of `WidgetQueryResult`) and `skipped_reason`.
- `CanvasExportInfo`: `title`, `url` and `applied_filters` (a list of `AppliedFilter`).
- `WidgetQueryResult`: `colnames`, `coltypes` (a list of `GenericDataType`) and `data` (a list of row dicts) for one query.
- `AppliedFilter`: a filter `name` and its `display_value`.
- `GenericDataType`: `NUMERIC`, `STRING`, `TEMPORAL`, `BOOLEAN` or `MULTI_VALUE`.
- `SkipReason`: `general-exception`.

## Building the inputs

`filters` and `cross_filters` map the ID of the node that sets a value to that value. Build them in the frontend from `canvas.getWidget(nodeId)` or `canvas.getWidgets()`. Each widget has a `filters` list and a `crossFilters` list of `{ filterNodeId, value }` entries. Collapse each list into a map from `filterNodeId` to `value`.

A widget-menu command receives `{ canvasId, nodeId }`. Send these with the two maps to your backend route.

Superset decides which values reach which widget. It ignores values from nodes that do not reach the widget, or that are not in the canvas. It also ignores values it cannot turn into a filter. A value that has the right shape but is invalid, such as a time range that does not parse, fails the widget. Cross-filters are applied. If cross-filters are turned off in the canvas settings, they are ignored.

## Published canvas only

Every function reads the published canvas. It does not see a draft or an older version. Hide your menu item while the page shows either one. Listen to `canvas.onDidChangeActiveCanvas`, and dispose your widget-menu registration while `canvas.getActiveCanvas()` has a `draft` or a `previewedVersion`. Register it again when neither is set.

A canvas published after the page loaded is not detected. The export reads the newest published canvas.

## Errors

The host raises its own exception classes, which extensions cannot import. Catch them by meaning:

| Function | Raises |
| --- | --- |
| `run_canvas_widget` | A not-found exception (HTTP 404 semantics) for a missing or unreadable canvas, the CANVAS feature flag being off, a node that does not exist, or a node whose widget type or entity does not resolve. A `ValueError` for a node that is not a data widget. A pydantic `ValidationError` for a filter value that passes the shape check but is invalid, or when more than 100 filters reach the widget; treat it as HTTP 400. A forbidden exception (HTTP 403 semantics) when the user lacks the data export permission. A security exception (HTTP 403 semantics) when the user may not access the dataset or semantic view, and a query-failure exception when the query fails. |
| `iter_canvas_widget_results` | A forbidden exception (HTTP 403 semantics) when the user lacks the data export permission, raised by the call itself, before any result is requested. Nothing for a failing widget, including one with an invalid filter value, which yields a result skipped with `SkipReason.GENERAL` instead. A missing or unreadable canvas yields no results; a Celery soft time limit propagates. |
| `describe_canvas_export` | A not-found exception (HTTP 404 semantics) for a missing or unreadable canvas. |
| `can_export_canvas` | Never raises; returns `False` when the canvas is missing or unreadable. |
| `as_user` | A `ValueError` on entry when no user has the given ID or the user is inactive. |

## Permissions

Every function checks that the user can read the canvas. A canvas that is missing, unreadable, or hidden by the `CANVAS` feature flag counts as not found. Data access, row-level security and caching apply to each widget as on screen.

`run_canvas_widget` and `iter_canvas_widget_results` also check the data export permission, and refuse with a forbidden exception without it. `describe_canvas_export` does not, as it returns no data. Call `can_export_canvas(canvas_id)` and `can_export_data()` first anyway, so your route can return a 403 before it starts work, and so your frontend can hide the menu item.

## Background tasks

The [task framework](./tasks.md) does not set a user in background tasks. Wrap the work in `as_user` so queries run with the permissions of the user who started the export. Take `user_id` from the request's authenticated user and store it with the task; never accept it from the client. Check `can_export_canvas` and `can_export_data` before queuing the task. Inside `as_user`, the run functions check the data export permission again, so a permission removed after the task was queued still stops the export.

```python
from superset_core.canvas.export import (
    as_user,
    describe_canvas_export,
    iter_canvas_widget_results,
)

with as_user(user_id):
    info = describe_canvas_export(canvas_id, filters, cross_filters)
    for result in iter_canvas_widget_results(canvas_id, filters, cross_filters):
        if result.skipped_reason is not None:
            continue
        for query in result.queries:
            ...
```
