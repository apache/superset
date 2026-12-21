---
title: Canvas widget renderer
description: The contract between preview_widget and a widget renderer service.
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

# Canvas widget renderer

The MCP tool `preview_widget` answers from a canvas widget's query. To also
show what the widget looks like, a deployment points
`CANVAS_WIDGET_RENDERER_URL` at a renderer service, which draws widgets from
their props and rows, ideally in a page it keeps warm between requests.
Superset ships no renderer. Its tests run `preview_widget` against
[a small stub renderer](https://github.com/apache/superset/blob/master/tests/unit_tests/mcp_service/canvas/tool/test_preview_widget_renderer_contract.py)
that follows this contract.

## Request

For any widget type, `preview_widget` sends `POST <url>/render/<widget type>`,
the type URL-encoded: an extension's widget goes to
`<url>/render/extensions.<publisher>.<extension>.<type>`. The body is a JSON
object, sent as `application/json`, with these fields:

| Field             | What it holds                                                                                                  |
| ----------------- | -------------------------------------------------------------------------------------------------------------- |
| `widgetType`      | The widget type.                                                                                               |
| `props`           | The widget's props, as saved.                                                                                  |
| `rows`            | The rows the widget's query returned, as the caller may see them; empty for widgets without a query.           |
| `theme`           | The theme to draw with: the dark theme when the caller asked for `dark`.                                       |
| `scheme`          | The canvas's categorical color scheme, if set; `null` otherwise.                                               |
| `labelColors`     | The canvas's fixed colors by series label.                                                                     |
| `width`, `height` | The placement's size on the canvas page, in pixels.                                                            |
| `layers`          | What to return: `checks` always, `outline` when the caller asks for it, `image` unless the caller declines it. |

## Answer

The renderer answers a widget it draws with status 200 and a JSON object.
Every field is optional:

| Field             | What it holds                                                                                                       |
| ----------------- | ------------------------------------------------------------------------------------------------------------------- |
| `png`             | The widget as a base64 PNG, as a string, when `layers` has `image`.                                                 |
| `width`, `height` | The PNG's size in pixels, as integers.                                                                              |
| `outline`         | The widget as text, in the YAML shape of [Playwright's aria snapshots](https://playwright.dev/docs/aria-snapshots), when `layers` has `outline`. |
| `checks`          | Problems the drawn widget shows, each a `kind` and a plain `message`.                                               |
| `warnings`        | Short repair hints, as strings.                                                                                     |
| `error`           | Why the widget couldn't be drawn, when it couldn't. The preview reports it as the widget's error, with no image.    |
| `option`          | For `echarts` widgets, the option as drawn, as an object: bindings resolved, theme applied.                         |

A renderer that drives its page with Playwright gets the outline from
`locator.aria_snapshot()`. The check kinds are:

| `kind`     | Meaning                                                    |
| ---------- | ---------------------------------------------------------- |
| `empty`    | Nothing shows: no text, no control, no painted pixel.      |
| `overflow` | Content is larger than a box that scrolls.                 |
| `clipped`  | Content is larger than a box that cuts it off.             |
| `error`    | The widget shows an error, or a field marked invalid.      |
| `busy`     | The widget was still loading or changing when it was read. |

## Types a renderer doesn't draw

A renderer that doesn't draw a type answers 404 or 501. The preview then keeps
its rows and carries a warning saying the widget wasn't checked visually.
Superset also logs each of these answers at `WARNING`, with the renderer's base
URL (without credentials or query string), the widget type and the status. A
wrong base URL answers 404 for every type too: when every type gets a 404,
check `CANVAS_WIDGET_RENDERER_URL`.

## When a renderer fails

Any other status of 400 or more, a connection error, no answer within 15
seconds, an answer that isn't a JSON object, or an `error` that isn't a
non-blank string: the preview keeps its rows and carries a warning saying the
renderer could not check the widget. Superset logs what kind of failure it
was, without the URL or the answer.

## Limits

Superset passes on only the fields above, of the types above, and drops the
rest:

- `outline`: up to 400 lines and 40,000 characters. A longer one is cut, with a
  last line saying how many lines were left out.
- `checks`: up to twenty, each of a kind above, with a `message` of up to 300
  characters.
- `warnings`: up to ten, of up to 500 characters each.
- `error`: up to 500 characters.

The contract has no actions: it draws and reads a widget, but doesn't operate
it.
