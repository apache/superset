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

# Canvas PDF preview and export

## Setup

- Enable `FEATURE_FLAGS = {"CANVAS_PDF_EXPORT": True}` in your Superset configuration.
- Install the project's Playwright dependency and Chromium in the backend environment.
- Set `WEBDRIVER_BASEURL` to a URL reachable by the rendering browser.
- Serve compiled frontend assets containing the internal `/dashboard/v2/print/:key/` route.
- Allow concurrent server requests: PDF generation waits for Chromium to fetch the
  snapshot and widget data from the same application.
- Configure proxy/request deadlines to exceed `CANVAS_PDF_RENDER_TIMEOUT`.
- A custom Talisman CSP must allow `frame-src 'self' blob:` for inline PDF preview.
  Keep `object-src 'none'`; no external PDF viewer service is used.

The existing backend rejects anonymous and embedded guest users and enforces
Dashboard read access. Widget data requests use the requesting user's permissions.

## User workflow and retention

1. Add Canvas content, apply filters, then choose **Print / Export PDF**.
2. Inspect the generated PDF. Its page boundaries are Chromium's actual output.
3. Edit paper, orientation or margins and select **Apply settings**. Invalid or
   unapplied settings disable download. A previous PDF remains visible during a
   replacement, but cannot be downloaded until generation succeeds.
4. **Download PDF** saves the displayed bytes without regenerating them.
5. Close preview to release its browser resources. Reopen to capture updated
   content and filters.

Changed PDF settings display a prominent warning immediately above the old PDF.
The application Download button stays disabled until Apply succeeds; the native
browser viewer may still allow saving its displayed old version.

A request that stalls for two minutes stops waiting, displays a specific timeout
message, and offers Retry or Close. Server-side rendering has its own configured
deadline; stopping the client wait does not guarantee server cancellation.
Failures show a reference ID for support and, when available, the affected block
names/IDs and whether rendering failed or did not finish. Reference IDs are also
written to backend failure logs. Raw SQL, renderer exception text and stack traces
are not returned in block diagnostics. If failure occurs before block readiness
is available, the preview explicitly says that no individual block was identified.

Margin inputs support millimetres and inches (1 inch = 25.4 mm). Defaults are
inches with both margin-link checkboxes checked and a single **All margins**
field set to **1 inch**. Switching units only changes input presentation; the
print contract continues to use millimetres.
Apply settings, Download PDF and Close are above the viewer so they can be reached
without scrolling past the PDF. A4 defines paper dimensions, not a mandatory
margin; use 1 inch when that is the desired report convention.

Margins appear beneath paper size, orientation and units, grouped top/bottom and
left/right. The **Link top and bottom** checkbox uses the top value for both
sides; **Link left and right** does the same using the left value. Checking both
shows a single **All margins** input and uses the top value for all four sides.
Unchecking a pair restores separate inputs with their shared value. Page margins
repeat on every PDF page, including pages continuing long Markdown and tables.
Print tables distribute width equally across columns so long values do not
squeeze neighbouring columns; very wide tables still benefit from landscape
paper, a larger paper size or fewer configured columns.

Configuration and filters are frozen for the session; query results are not.
Regeneration can observe updated database data. The server deletes temporary
snapshots after generation or expiry. PDFs are not stored server-side. There is
no application-defined PDF expiry timer: the open browser session owns its Blob.
Closing a preview cannot revoke files already downloaded by a user.

Markdown, ECharts, balloons, metric tiles, filter summaries and semantic HTML tables have
print adaptations. Tabs and carousel slides print all sections in authored order;
collapsible bodies are expanded. Unsupported widgets fail explicitly. A table
prints the rows returned by its query, not necessarily every row in the dataset.
Browser pagination and native PDF viewing vary; custom fonts and very large
documents require particular care.

Balloons print as static SVG illustrations with category labels and metric
values, not animations. Filters print their applied selection (or **All values**),
not a dropdown. A Filter Bar is a container: add Filter children and use its
Apply button before opening preview to capture pending selections.

## Structure components

- **Tabs** groups widgets into named panes; Canvas shows the selected pane,
  while PDF prints every pane in order with section headings.
- **Collapsible** puts content behind an expand/collapse toggle; PDF expands
  the content so it remains accessible without interaction.
- **Carousel** groups widgets into slides, showing one slide at a time on
  Canvas; PDF prints all slides in order.
- **Filter Bar** arranges Filter children horizontally or vertically and
  applies their pending changes together. It does not create a filter by itself.

For ECharts configured through the Form controls, select a dataset, grouping
dimension, metric and required chart type (bar, line or scatter). Missing axes
are derived from the grouping dimensions. Chart type cannot be cleared; existing
widgets without a type must select one before their configuration validates.

## Verification

Run focused frontend Jest tests for `printing`, `CanvasPrint`,
`CanvasPrintPreview`, `CanvasPrintSettings`, `DashboardHeader`, and routes.
Run backend tests under `tests/unit_tests/canvas_print/`.

With a running application and Chromium, verify:

- A short document has the selected paper dimensions and no navigation/chat UI.
- A deterministic 100-row table has no missing/duplicated rows, repeats its
  header, and continues without clipping across pages.
- Long Markdown fragments across pages; charts and their titles fit within the
  printable height. Check nested containers and content wider than the page.
- Portrait/landscape and margins affect actual PDF placement. Check top/bottom
  margins on every page, not only the first and last: document padding is not
  sufficient proof of per-page margins.
- Applied filters and row-level security work for a non-admin user. Query errors
  and unsupported widgets fail instead of disappearing from the output.
- Download sends no new generation POST and its bytes match the preview response.
- Feature-off, expired snapshot, busy renderer, render timeout and missing
  Chromium produce actionable errors. Closing during generation is safe.
- Inline preview works under the deployed CSP and under an application-root
  prefix such as `/superset`.

Generated-PDF parsing or rendered-page comparisons are needed to assert page
count, geometry, text and clipping; jsdom and a `%PDF-` signature check cannot
establish correct pagination. These checks require a configured runtime and are
not replaced by mocked workflow tests.
