---
title: Canvas
description: Read and operate widgets on the open canvas, whatever renders them.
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

The `canvas` namespace of `@apache-superset/core` lets an extension render a
widget type on a canvas, know which canvas the user has open, and read and
operate the widgets on it the way the user sees them.

## Reading a widget

`canvas.inspectWidget(nodeId, options)` reads a placement on the open canvas,
whatever renders it: a built-in widget, an ECharts chart, a table, or an
extension's own renderer. It waits for the widget to stop loading and drawing,
then returns the layers asked for:

| Layer     | What it holds                                                                                                       |
| --------- | ------------------------------------------------------------------------------------------------------------------- |
| `outline` | The widget as text: the roles, names, values and states assistive technology reads, one element per line.            |
| `checks`  | Problems the page shows, each a `kind` and a plain `message`.                                                         |
| `picture` | A PNG data URL of the widget, drawn the way **Download as image** draws a chart. Only when asked for.                |

`outline` and `checks` are the default. Ask for `picture` only when a picture
is needed: the text layers are cheaper, and they work for every model.

```ts
import { canvas } from '@apache-superset/core';

const { outline, checks } = await canvas.inspectWidget('revenue-by-region');
```

The outline follows the YAML shape of
[Playwright's aria snapshots](https://playwright.dev/docs/aria-snapshots), so an
outline taken in the browser reads like one Superset's server takes with
Playwright. Elements that take input carry a ref:

```yaml
- heading "Revenue by region" [level=3]
- combobox "Region" [ref=e3]
- table "Revenue":
  - rowgroup:
    - row "Region Revenue":
      - columnheader "Region"
      - columnheader "Revenue"
  - rowgroup:
    - row "EMEA 1,200":
      - cell "EMEA"
      - cell "1,200"
```

A chart drawn on a `<canvas>` has no text of its own. ECharts writes a
description of the chart onto its container when the option enables
[`aria`](https://echarts.apache.org/en/option.html#aria), and the outline then
shows it as an `img` with that name. Without it, the `checks` still tell a blank
chart from a drawn one.

The checks read the page's structure and layout, never what its text says, so
they hold in every language:

| `kind`     | Found when                                                                       |
| ---------- | -------------------------------------------------------------------------------- |
| `empty`    | The widget takes no space, shows no text, control or painted pixel, or a drawing on a `<canvas>` is blank. |
| `overflow` | Content is larger than a box that scrolls.                                       |
| `clipped`  | Content is larger than a box that cuts it off.                                   |
| `error`    | An element with the `alert` role shows, or a field is marked `aria-invalid`.     |
| `busy`     | Part of the widget is still `aria-busy`, or still changing, when the wait ends.  |

## Acting on a widget

`canvas.actOnWidget(ref, action, options)` acts on an element an outline gave a
ref, then reads the widget again and returns its new outline and checks. It
fires the events a person's mouse and keyboard fire, so React-controlled fields
take the change as their own.

```ts
const { outline } = await canvas.inspectWidget('filters');
// - combobox "Region" [ref=e3]
const after = await canvas.actOnWidget('e3', {
  type: 'select',
  values: ['EMEA'],
});
```

| Action                              | What it does                                                                                                                   |
| ----------------------------------- | ------------------------------------------------------------------------------------------------------------------------------ |
| `{ type: 'click' }`                 | Presses the element.                                                                                                           |
| `{ type: 'type', text }`            | Replaces a text field's value.                                                                                                 |
| `{ type: 'select', values }`        | Picks options by label or value in a select or combobox, or the matching option, radio, tab or menu item of a listbox, radio group, tab list or menu. |

A combobox is operated by keyboard, as the ARIA combobox pattern has a person do
it, so the options can live in a popup elsewhere on the page. Refs stay valid
while their element stays on the page; when it is gone, `actOnWidget` rejects,
and a fresh `inspectWidget` gives new refs.

## Widget renderer contract

The MCP tool `preview_widget` answers from a widget's query. To also show what
the widget looks like, a deployment points `CANVAS_WIDGET_RENDERER_URL` at a
renderer service, which draws widgets from their props and rows, ideally in a
page it keeps warm between requests. Superset ships no renderer.

For any widget type, `preview_widget` sends
`POST <url>/render/<widget type>`, the type URL-encoded: an extension's widget
goes to `<url>/render/extensions.<publisher>.<extension>.<type>`. The JSON body:

| Field         | What it holds                                                                                    |
| ------------- | ------------------------------------------------------------------------------------------------ |
| `widgetType`  | The widget type.                                                                                 |
| `props`       | The widget's props, as saved.                                                                    |
| `rows`        | The rows the widget's query returned, as the caller may see them; empty for widgets without a query. |
| `theme`       | The theme to draw with: the dark theme when the caller asked for `dark`.                         |
| `scheme`      | The canvas's categorical color scheme, if set.                                                   |
| `labelColors` | The canvas's fixed colors by series label.                                                       |
| `width`, `height` | The placement's size on the canvas page, in pixels.                                         |
| `layers`      | What to return: `checks` always, `outline` when asked for, `image` unless declined.              |

The renderer answers with JSON. Every field is optional:

| Field             | What it holds                                                                                          |
| ----------------- | ------------------------------------------------------------------------------------------------------ |
| `png`             | The widget as a base64 PNG, with its `width` and `height`.                                             |
| `outline`         | The widget as text, in the YAML shape of [Playwright's aria snapshots](https://playwright.dev/docs/aria-snapshots). |
| `checks`          | Problems the drawn widget shows, each a `kind` and a `message`, as listed above.                       |
| `warnings`        | Short repair hints, as strings.                                                                        |
| `error`           | Why the widget couldn't be drawn, when it couldn't.                                                    |
| `option`          | For `echarts` widgets, the option as drawn: bindings resolved, theme applied.                          |

A renderer that draws widgets with Superset's frontend can produce `outline`
and `checks` with `canvas.inspectWidget` in its page; one that drives the page
with Playwright gets the same outline from `locator.aria_snapshot()`.

A renderer that doesn't draw a type answers 404 or 501. The preview then keeps
its rows and carries a warning saying the widget wasn't checked visually.
Superset passes on only these fields, cuts an outline at 400 lines and checks
at twenty, and gives up on a renderer after 15 seconds. Acting on a widget
isn't part of the contract: in an open page, `canvas.actOnWidget` does that.

## Canvas API Reference

| Method / Event                                   | Description                                                                          |
| ------------------------------------------------ | ------------------------------------------------------------------------------------ |
| `registerWidgetRenderer(widgetType, component)`  | Register the component that renders a widget type. Returns a `Disposable`.           |
| `getActiveCanvas()`                              | The canvas the user has open, if any.                                                |
| `onDidChangeActiveCanvas(listener)`              | Subscribe to the open canvas changing. Returns a `Disposable`.                       |
| `inspectWidget(nodeId, options?)`                | Read a placement on the open canvas: `outline`, `checks` and, when asked, `picture`. |
| `actOnWidget(ref, action, options?)`             | Click, type or select on an element an outline gave a ref, then read the widget again. |

`options` takes `layers` (default `['outline', 'checks']`) and `timeout`, the
milliseconds to wait for the widget to settle (default 5000).
