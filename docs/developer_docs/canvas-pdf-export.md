---
title: Canvas PDF preview and export
---

Enable `CANVAS` and `CANVAS_PDF_EXPORT` in `FEATURE_FLAGS`. Open a published
Canvas and choose **Print / Export PDF** in its toolbar menu. Change the paper,
orientation, or margins, then select **Apply settings** to regenerate. **Download
PDF** saves the exact bytes shown in the preview. Drafts and historical version
previews are not supported. When `GRANULAR_EXPORT_CONTROLS` is enabled, users
need `can_export_image` on `Superset` to generate or retrieve a PDF.

## Deployment

Run a Celery worker using the same Superset configuration and metadata database
as the web process. Use a prefork worker so Celery can enforce soft and hard task
limits. Include `superset.tasks.canvas_print` in the worker's imports if you
supply a custom import list. Install Superset's `playwright` extra and install
the corresponding Chromium version on the worker with
`python -m playwright install chromium`. The rendering browser must be able to
reach Superset at `WEBDRIVER_BASEURL`.

Set `DATA_CACHE_CONFIG` to a shared backend, such as Redis. In-memory and null
caches cannot deliver the worker's PDF to the web process. The preview iframe loads
the authenticated, same-origin PDF result URL. Allow same-origin frames if
you customize your Content Security Policy. The download button is available
even in browsers that cannot show a PDF inline.

Queue expiry and worker rendering time are controlled by
`CANVAS_PDF_QUEUE_TIMEOUT` and `CANVAS_PDF_RENDER_TIMEOUT`. Job and result expiry
are controlled by `CANVAS_PDF_JOB_TTL`, which should allow time to queue, render,
and retrieve the file. `CANVAS_PDF_MAX_REQUEST_BYTES` and `CANVAS_PDF_MAX_BYTES`
bound the submission and generated artifact. Closing a preview stops polling;
any already queued job can still finish within its deadlines.

## Rendering behavior

The server captures published widget configuration and resolves filter scopes
at submission. Applying new print settings reuses that snapshot and reruns data
queries under the requesting user's permissions. The metastore retains job and
snapshot records until expiry and pruning. PDF bytes expire in the shared cache;
the browser retains a copy for download while the preview is open.

Supported content includes Markdown, ECharts, metric tiles, tables, filters,
groups, and all panes in tabs. Tables use printable HTML and repeat headers across
pages where Chromium supports fragmentation. Very wide tables can still need
landscape orientation. Markdown images must finish loading before printing.
Unsupported widgets, query failures, and active customizations fail explicitly.

For a smoke test, add Markdown and a table with at least 100 rows to a published
Canvas, apply a filter, and open the preview. Verify the visible rows and repeated
headers, then switch orientation and apply settings. Download the displayed PDF
and compare it with the successful result response. Repeat as a non-admin Canvas
viewer and confirm that data permissions are preserved.
