---
title: Canvas
sidebar_position: 6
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

# Canvas

A canvas places widgets: containers and text it stores itself, and saved widgets (rows of the `widgets` table) it references by UUID. An extension takes part in canvases by registering a widget type on the backend (`@widget` from `superset_core.widgets`) and its renderer on the frontend (`canvas.registerWidgetRenderer` from `@apache-superset/core`). Everything on this page sits behind the `CANVAS` feature flag, and only the import paths it names are supported.

## Placements on the backend

An extension's own endpoint that serves its widget where a canvas places it, such as a route that answers a frame for a placement, reads the placement through `superset_core.canvas.placements`, so the caller reaches only what the canvas's own endpoints would show them:

```python
from superset_core.canvas import placements

try:
    widget_id, widget = placements.load_placed_widget(
        canvas_id, placement_id, draft_token, version=previewed_version
    )
except placements.PlacementNotFoundError:
    return self.response_404()
if widget.widget_type != MY_WIDGET_TYPE:
    return self.response_404()
can_change = widget_id in placements.editable_widgets({widget_id}, draft_token)
```

- `load_placed_widget(canvas_id, placement_id, draft_token=None, *, version=None)` answers the saved widget's UUID and its content (`StoredWidget`) as the canvas stores it, as the caller's draft of the canvas holds it, or as the saved version the canvas page previews placed it. The page names that version in `X-Canvas-Version` (`getActiveCanvas().previewedVersion?.uuid` on the frontend); only the canvas's editors can read one, and a draft wins over it. A canvas, draft, version or placement the caller can't read looks the same as one that doesn't exist, and so do a placement that stores its own content, such as text, and one whose widget's type isn't available to the request (see below): all raise `PlacementNotFoundError`.
- `editable_widgets(widget_ids, draft_token=None)` answers which of the saved widgets the current user may change, as canvases decide it. It needs `can_write` on Canvas, where `load_placed_widget` needs only `can_read` unless it is given a draft token; a role without it may change none. Without a draft token the answer is the widget's own editorship, not whether the caller may edit a canvas that places it. Pass the draft token the widget was read with, so a widget the draft created and has not saved yet counts as the caller's.

Neither reads a widget the caller can't. To read a saved widget on its own, use `superset_core.widgets.daos.WidgetDAO`, whose access filter applies.

## A widget type that isn't available

A widget type can answer `is_available()`, a class method on `superset_core.widgets.Widget` that the host asks on every lookup; it answers `True` unless the type overrides it. While it answers `False`, the type is treated as one that isn't registered: no canvas can add it, its placements show as unavailable and keep what they store, the placement data route answers 404, and `load_placed_widget` raises `PlacementNotFoundError` for them. The MCP tools leave it out too, as [MCP](../mcp.md) describes. Keep the answer cheap and in-process, such as a feature flag or a setting already loaded for the request; a check that raises makes the type unavailable.
