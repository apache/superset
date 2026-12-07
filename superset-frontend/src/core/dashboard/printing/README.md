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

# Dashboard v2 printing

## Preview and download

Enable `CANVAS_PDF_EXPORT`, add content to Canvas, and select **Print / Export
PDF** in the header. Preview captures the Canvas definition and applied filters
once. Choose a paper size, orientation and margins; **Apply settings** transforms
that same snapshot and requests a replacement PDF. Data queries run again, so
database results can change. Editing settings never updates Canvas layouts.

**Download PDF** saves the exact Blob displayed in the preview, without another
generation request. Invalid settings, loading, errors, and unapplied changes
disable download. Closing preview aborts its client request and releases Blob
URLs. Reopening captures a new session. Client cancellation does not guarantee
that a synchronous server render stops.

`printApi.ts` submits `{ snapshot, layout, title }` to
`POST /api/v1/canvas_print/pdf` and receives PDF bytes. The backend stores only
the temporary snapshot, not a downloadable PDF resource. The authenticated
render browser visits `/dashboard/v2/print/:key/`, whose frontend page retrieves
`{ result: payload }` from the owner-scoped snapshot endpoint. This page omits
navigation and chat UI and exposes exactly one `.canvas-print-document` marker.
Fetch failures and rendering exceptions must signal `data-print-status="failed"`
rather than leave Chromium waiting for readiness.

See [Canvas PDF export setup and verification](../../../../../docs/developer_docs/canvas-pdf-export.md)
for runtime requirements and manual pagination checks.

Frontend helpers that freeze the live Canvas, derive a print layout, and
render that layout for the browser's print engine. `CanvasPrintView` consumes
the detached snapshot and never replaces or mutates the active dashboard
provider.

```ts
const snapshot = captureCanvasSnapshot(provider); // read-only
const layout = transformPrintLayout(snapshot, {
  paper: 'A4',
  orientation: 'portrait',
  marginsMm: { top: 10, right: 10, bottom: 10, left: 10 },
});
return <CanvasPrintView snapshot={snapshot} layout={layout} />;
```

## Contract

- `CanvasSnapshot`: a detached JSON copy of every node reachable from the
  root, in the provider's own flat `{ id → DashboardNode }` shape, plus every
  live value on `VALUE_CHANGED_EVENT` shaped like `FilterValueChangedPayload`.
- `PrintLayout`: rows of `PrintItem`s at one printable width. An item has
  only `nodeId`, `type`, `widthPx`, a height policy, and (for containers)
  `sections`. Widget configuration (props and style) stays in the snapshot,
  so the two always travel together.

Both carry `version` (`PRINT_CONTRACT_VERSION`).

`CanvasPrintView` renders from the supplied snapshot and layout without
reading or replacing the live provider. Its root exposes
`data-print-status="loading" | "ready" | "failed"` for the rendering browser.
Query-bound widgets use the shared Canvas query client and the captured filter
values/scopes. Tables are rendered as semantic HTML so rows can continue over
page boundaries; successful empty results show an explicit empty state.

Supported leaf widgets are Markdown, ECharts, static labelled balloons, AG Grid-backed tables, metric
tiles, and filter summaries. Other leaf widget types remain visible as an
unsupported-widget error and mark the document failed rather than disappearing
from the PDF.

Print CSS keeps ordinary blocks together where possible, lets long tables
continue with repeated headers, and does not clip content-height widgets.
Chromium decides final page breaks after the continuous layout is rendered.
Margins use CSS `@page` rules and matching Chromium PDF options, not root padding,
so top and bottom margins repeat on every page. The document width is the
printable content width; margins must not be subtracted again inside it.

## Units

All layout numbers are CSS px. Page settings are millimetres, converted
once in `resolvePrintableArea` at 96 px/in (1 mm = 96 / 25.4 px). Content
width and height are floored so nothing overflows by a fraction of a pixel.
A4 portrait with 10 mm margins is 718 × 1046 px.

## Rules

**Reading order.** Root-grid children are placed with the canvas's own
`packChildLayout`, so omitted `col`/`row` resolve exactly as drawn. They are
then sorted by start row, start column, and `children` index. Flow
containers (everything except the root grid) keep `children` order.

**Bands.** Root-grid blocks whose row ranges overlap form one band. Blocks
never move between bands, so nothing moves above content drawn above it.

**Width.** A block's preferred width is its `colSpan` share of the
printable width, net of gaps. It is raised to a per-type minimum readable
width (`MIN_READABLE_WIDTH_PX`: chart 320, table 480, text 240, tile 160,
filter 200, container 320, other 280) and capped at the available width.

**Wrapping.** Within a band, blocks are packed greedily left to right. A
block joins a row only if its width plus one gap fits. If the band fits on
one row, widths are kept, so space the author left empty stays empty. If it
wrapped, each row is stretched to the full width.

**Height.**

- Text, tables, filters and every container: `{ policy: 'content' }`.
- Everything else: `{ policy: 'fixed', px }` from its canvas height,
  bounded between 120 px and one printable page height.
- On the root grid, `rowSpan` counts row tracks:
  `rowSpan × (rowUnit + gap) − gap`.
- In a flow, `rowSpan` is already px; if it's unset, the default is 360 px
  (the canvas flexes such widgets instead).

**Containers.** Containers are traversed recursively. Each section is the
container's width minus `containerInsetPx` (16 px) on each side, and its
children are laid out one per row in authored order.

- `tabs` / `carousel`: every pane/slide, in order, with its `props.label`
  if one is set. `index` lets the renderer apply its own localized
  fallback ("Tab 2").
- `collapsible`: its body is printed even when `props.collapsed` is set.
  Pass `{ collapsed: 'omit' }` to drop it.
- Horizontal `filter.bar`: filters sit side by side at their minimum width
  and wrap, mirroring its `flex-wrap` on the canvas.
- Any other container (e.g. one an extension contributes) prints as one
  body section.

## Filters

Capture records values as-is and does not resolve scope. Each source's
`props.scope` is already in the captured node tree, and the print query
adapter applies it when building a query. Draft selections in a `filter.bar`
that haven't been applied aren't on the event bus, so they aren't captured.

## Limitations

- Content heights are policies, not measurements. Pagination and the final
  height of text, tables and containers are left to the browser's print
  layout.
- Nested containers lay their children out one per row. Only the root grid
  keeps widgets side by side, because only the root has a grid.
- Minimum widths are estimates, not measured from rendered content.
- Snapshot capture does not include viewer-only state such as the active
  tab, an AG Grid's sort order, or chart zoom.
