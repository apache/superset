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
`<url>/render/extensions.<publisher>.<extension>.<type>`. A query string in the
URL is kept, after the path. A `chart` widget, which places a saved chart, is
not sent: its rows come from the chart's own query, which the preview doesn't
run, so the preview answers `rendered: false` with a `not_rendered_reason`
pointing at the chart instead. The
body is a JSON object, sent as `application/json`, with these fields:

| Field             | What it holds                                                                                                  |
| ----------------- | -------------------------------------------------------------------------------------------------------------- |
| `widgetType`      | The widget type.                                                                                               |
| `props`           | The widget's props, at its type's current version, as the canvas page draws them.                              |
| `rows`            | The rows the widget's query returned, as the caller may see them; empty for widgets without a query.           |
| `coltypes`        | Each column's type, by name: `0` numeric, `1` string, `2` temporal, `3` boolean.                               |
| `fields`          | Display hints for the fields the query selects, by name: `role`, `verbose_name`, `d3format`, `currency`.       |
| `theme`           | The theme to draw with: the dark theme when the caller asked for `dark`.                                       |
| `scheme`          | The canvas's categorical color scheme, if set; `null` otherwise.                                               |
| `labelColors`     | The canvas's fixed colors by series label.                                                                     |
| `width`, `height` | The placement's size on the canvas page, in pixels.                                                            |
| `layers`          | What to return: `checks` always, `outline` when the caller asks for it, `image` unless the caller declines it. |

The rows come as the canvas page gets them: dates and times as epoch
milliseconds, which `coltypes` tells apart from numbers, and `NaN` as `null`.

## Answer

The renderer answers a widget it draws with status 200 and a JSON object.
Every field is optional, but an answer needs at least one of `png` (when
`layers` has `image`), `outline` (when it has `outline`), `checks` or
`option`, or the preview answers `rendered: false`.

| Field             | What it holds                                                                                                                                    |
| ----------------- | ------------------------------------------------------------------------------------------------------------------------------------------------ |
| `png`             | The widget as a base64 PNG, as a string.                                                                                                         |
| `width`, `height` | The PNG's size in pixels, as integers.                                                                                                           |
| `outline`         | The widget as text, in the YAML shape of [Playwright's aria snapshots](https://playwright.dev/docs/aria-snapshots).                              |
| `checks`          | Problems the drawn widget shows, each a `kind` and a plain `message`; an empty list when it shows none.                                          |
| `warnings`        | Short repair hints, as strings.                                                                                                                  |
| `error`           | Why the widget couldn't be drawn, when it couldn't, as a message. The preview reports it as the widget's error, with no image.                  |
| `option`          | For a widget drawn with ECharts, such as `echarts`, the option as drawn, as an object: bindings resolved, theme applied.                         |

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
its rows and answers `rendered: false`, with a `not_rendered_reason` naming the
type.
Superset also logs each of these answers at `WARNING`, with the renderer's base
URL (without credentials or query string), the widget type and the status. A
wrong base URL answers 404 for every type too: when every type gets a 404,
check `CANVAS_WIDGET_RENDERER_URL`.

## When a renderer fails

The preview keeps its rows and answers `rendered: false`, with a
`not_rendered_reason`, when the renderer:

- answers with a status outside 200–299, other than 404 and 501;
- can't be reached, takes more than 15 seconds to accept the connection, or
  goes 15 seconds at a time without sending anything;
- answers with something other than a JSON object;
- answers with an `error` that isn't a message, such as `true` or a list (an
  empty `error`, `null`, `false` or `0` counts as none);
- answers with none of the fields an answer needs.

Superset logs what kind of failure it was, without the URL or the answer.

## Limits

Superset passes on only the fields above, of the types above, and drops the
rest. It counts sizes the way the tool's response does, as JSON in which every
non-ASCII character takes six bytes:

- `outline`: up to 400 lines and 20,000 bytes. A longer one is cut, and a last
  line says how many lines were left out.
- `checks`: up to twenty, of a kind above, each `message` up to 300
  characters, and up to 8,000 bytes together.
- `warnings`: up to ten, of up to 500 characters each.
- `error`: up to 500 characters.

The contract has no actions: it draws and reads a widget, but doesn't operate
it.

## Security

The request carries rows the caller may see and props that editors wrote,
such as a markdown widget's text. Draw only from them: a page that loads
anything else, or holds credentials, would do it from the renderer's place on
the network and show the result to the caller. Keep the renderer where only
Superset reaches it.
