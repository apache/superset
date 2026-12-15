---
title: Sandboxed HTML widgets
description: Author a self-contained HTML document on a Canvas using governed data bindings.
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

# Sandboxed HTML widgets

This experimental widget is for custom layouts that declarative widgets cannot
express. Use a standard widget or an ECharts template for ordinary charts.

## Proposed trust model

[SIP-250](https://github.com/apache/superset/issues/47119) is open for discussion.
This prototype would let trusted authors run JavaScript over data fetched with
a viewer’s permissions. The author could see different data from that viewer.
The sandbox isolates the host application, but cannot guarantee confidentiality
of rows sent to the page. Discuss this proposed change to the security model on
the SIP before enabling it in a deployment.

## Enable for trusted authors

Enable both `CANVAS` and `SANDBOXED_WIDGETS` in `FEATURE_FLAGS`, restart Superset
and run `superset init`. Grant `can_write` on `SandboxedWidget` only to trusted
authors who already have the required Canvas and widget permissions. Gamma and
Alpha do not receive this grant by default. Disabling the flag hides the type
and stops the sandbox endpoint and named data requests. Stored content remains.

Creating a document, placing an existing HTML widget, or changing its content,
bindings or schema version requires the extra grant. Publishing a draft rechecks
the grant. Editors can still rename a widget or manage its viewers with their
usual permissions.

An author can influence what a viewer sees and what the page does with the
rows it receives. Review the entire source and all bindings before publishing.
The frame cannot read the host DOM or storage, submit forms, open popups, or
navigate the top window. Browser sandboxing still allows a page to navigate
its own frame, display misleading content or occupy the browser thread. Keep
this mode disabled for untrusted authors or sensitive data.

## Create a page

Open a Canvas draft, choose **Add sandboxed HTML**, and enter a description,
a document and a JSON object of named bindings. Choose **Apply to draft** to
preview in the grid. Select the widget to edit it again. Publishing a change
to a shared widget updates every placement.

MCP authors can use `list_widget_types`, `get_widget_control_schema` and the
same `add` operation through `apply_canvas_draft_ops`. Replace the example
dataset and metric with ones you can read.

```json
{
  "op": "add",
  "widgetType": "superset.sandboxed_html",
  "props": {
    "description": "Revenue by region",
    "source": "<!doctype html><main>Revenue by region</main>",
    "bindings": {
      "sales": {
        "datasetId": 42,
        "metrics": ["sum__revenue"],
        "dimensions": ["region"],
        "rowLimit": 50
      }
    },
    "emits": []
  }
}
```

Replace the document with the following example to display the rows. Each
binding follows the chart data binding schema. Names must begin with a letter
and contain up to 64 ASCII letters, digits or underscores. Each page can
declare 16 bindings and request up to 10,000 rows per binding. The default
`SANDBOXED_WIDGET_MAX_SOURCE_BYTES` is 524288 UTF-8 bytes.

```html
<!doctype html>
<main aria-live="polite">Loading…</main>
<script>
  const widget = window.supersetWidget;
  const output = document.querySelector('main');
  const { theme } = widget.context();
  document.body.style.color = theme.colorText;
  document.body.style.backgroundColor = theme.colorBgContainer;
  let request = 0;
  widget.filters.subscribe(async () => {
    const current = ++request;
    try {
      const { rows } = await widget.data('sales');
      if (current !== request) return;
      output.replaceChildren();
      if (!rows.length) output.textContent = 'No data';
      for (const row of rows) {
        const line = document.createElement('p');
        line.textContent = row.join(' · ');
        output.append(line);
      }
    } catch {
      if (current === request) output.textContent = 'Data unavailable';
    }
  });
</script>
```

## Bridge version 1

The host loads a fixed document from `GET /api/v1/canvas/<id>/sandbox` after
a Canvas read check. A dedicated response sets its own Content Security Policy.
The host validates the frame, opaque origin and session before accepting a
private message port. It passes the already authorized source through that port,
including for draft and version previews. Keep scripts and CSS inline. External
libraries, network requests and remote images are blocked by default.

Use `canvas.WidgetBridgeV1` from `@apache-superset/core` for the type of
`window.supersetWidget`. The bridge accepts 30 calls per 10 seconds and four
concurrent data requests per frame. It logs method and placement identifiers.

- `data(name)` resolves to columns, rows and a row count. The host adds the
  placement's current filters and the server reads the stored binding. Each
  query runs with the viewer's dataset access and row-level security.
  Query text, credentials and draft tokens stay outside the frame.
- `filters.subscribe(callback)` immediately supplies the current filters,
  then sends changes. It returns an unsubscribe function. Declare
  `"emits": ["filter"]` to publish a selection with `filters.publish({ datasetId,
  column, values })` or a time range with `timeRange` in place of `values`.
  Publish `null` to clear it.
- `context()` supplies theme colors, locale and display hints for CSV export,
  query visibility and detail drilldown. Hints never authorize operations.
- `ui.resize(height)` requests 1–4096 pixels within the existing grid cell.
  `ui.openInternal(path)` offers the viewer a link to a numeric Canvas or
  dashboard path such as `/canvas/42/`. The viewer chooses whether to follow it.

`preview_widget` checks for external URLs and undeclared literal binding names.
These warnings are advisory. Use `get_canvas_data` to inspect each binding's
results and open the draft in a browser to review the rendered page.
