# Licensed to the Apache Software Foundation (ASF) under one
# or more contributor license agreements.  See the NOTICE file
# distributed with this work for additional information
# regarding copyright ownership.  The ASF licenses this file
# to you under the Apache License, Version 2.0 (the
# "License"); you may not use this file except in compliance
# with the License.  You may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing,
# software distributed under the License is distributed on an
# "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied.  See the License for the
# specific language governing permissions and limitations
# under the License.
from __future__ import annotations

import logging
from uuid import UUID, uuid4

from flask import current_app as app, request, Response
from flask_appbuilder.api import expose, protect, safe
from marshmallow import ValidationError
from werkzeug.utils import secure_filename

from superset.canvas_print.schemas import CanvasPdfRequestSchema
from superset.commands.canvas_print.exceptions import (
    CanvasPdfRenderError,
    CanvasPdfSnapshotNotFoundError,
)
from superset.commands.canvas_print.export_pdf import ExportCanvasPdfCommand
from superset.commands.canvas_print.snapshot import GetCanvasPrintSnapshotCommand
from superset.commands.exceptions import CommandException
from superset.extensions import event_logger
from superset.views.base_api import (
    BaseSupersetApi,
    statsd_metrics,
    validate_feature_flags,
)

logger = logging.getLogger(__name__)

DEFAULT_FILENAME = "canvas-report"


class CanvasPrintRestApi(BaseSupersetApi):
    """Backend PDF generation for Dashboard v2 (Canvas) print export.

    Canvas documents are not persisted, so the client posts the print snapshot
    and layout. The server stores them as a short-lived snapshot owned by the
    requesting user, opens ``/dashboard/v2/print/<key>/`` in headless Chromium
    signed in as that user, prints the page to PDF, and returns the bytes.

    Print page contract: the page fetches ``GET /api/v1/canvas_print/snapshot/<key>``
    and renders ``CanvasPrintView``, whose root ``.canvas-print-document`` element
    sets ``data-print-status`` to ``ready`` or ``failed``. The browser calls back
    into this server (``WEBDRIVER_BASEURL``), so the web server must handle more
    than one request at a time, and its timeout must exceed
    ``CANVAS_PDF_RENDER_TIMEOUT``.
    """

    resource_name = "canvas_print"
    allow_browser_login = True
    # Reuse the Dashboard read permission
    class_permission_name = "Dashboard"
    method_permission_name = {"export_pdf": "read", "get_snapshot": "read"}
    openapi_spec_tag = "Canvas Print (experimental)"

    @expose("/pdf", methods=("POST",))
    @validate_feature_flags(["CANVAS_PDF_EXPORT"])
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.export_pdf",
        log_to_statsd=False,
        snapshot=None,
        layout=None,
    )
    def export_pdf(self) -> Response:
        """Generate a PDF from a Canvas print snapshot.
        ---
        post:
          summary: Render a Canvas print snapshot to PDF
          requestBody:
            required: true
            content:
              application/json:
                schema:
                  type: object
                  required: [snapshot, layout]
                  properties:
                    snapshot:
                      type: object
                      description: CanvasSnapshot from captureCanvasSnapshot
                    layout:
                      type: object
                      description: >-
                        PrintLayout from transformPrintLayout; its area carries
                        the resolved page size and margins
                    title:
                      type: string
                      nullable: true
          responses:
            200:
              description: The generated PDF
              content:
                application/pdf:
                  schema:
                    type: string
                    format: binary
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            404:
              $ref: '#/components/responses/404'
            413:
              description: Request body too large
            422:
              $ref: '#/components/responses/422'
            429:
              description: Too many concurrent exports
            503:
              description: PDF generation is unavailable on this server
            504:
              description: PDF generation timed out
        """
        max_bytes = app.config["CANVAS_PDF_MAX_REQUEST_BYTES"]
        try:
            reference_id = str(
                UUID(request.headers.get("X-Canvas-Print-Reference", ""))
            )
        except ValueError:
            reference_id = str(uuid4())
        if request.content_length is None or request.content_length > max_bytes:
            return self.response(413, message="Request body is too large.")
        try:
            payload = CanvasPdfRequestSchema().load(request.get_json(silent=True) or {})
        except ValidationError as ex:
            return self.response_400(message=ex.messages)
        try:
            logger.info("Canvas PDF generation reference_id=%s", reference_id)
            pdf = ExportCanvasPdfCommand(payload).run()
        except CommandException as ex:
            blocks = ex.blocks if isinstance(ex, CanvasPdfRenderError) else []
            logger.warning(
                "Canvas PDF failed reference_id=%s status=%s blocks=%s",
                reference_id,
                ex.status,
                blocks,
            )
            return self.response(
                ex.status,
                message=str(ex.message),
                reference_id=reference_id,
                blocks=blocks,
            )

        filename = secure_filename(payload.get("title") or "") or DEFAULT_FILENAME
        response = Response(pdf, mimetype="application/pdf")
        response.headers["Content-Disposition"] = (
            f'attachment; filename="{filename}.pdf"'
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    @expose("/snapshot/<uuid:key>", methods=("GET",))
    @validate_feature_flags(["CANVAS_PDF_EXPORT"])
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: (
            f"{self.__class__.__name__}.get_snapshot"
        ),
        log_to_statsd=False,
    )
    def get_snapshot(self, key: UUID) -> Response:
        """Return a temporary print snapshot to the user who created it.

        Called by the print route that the rendering browser opens.
        ---
        get:
          summary: Get a temporary Canvas print snapshot
          parameters:
          - in: path
            name: key
            required: true
            schema:
              type: string
              format: uuid
          responses:
            200:
              description: The snapshot and layout
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        type: object
            401:
              $ref: '#/components/responses/401'
            404:
              $ref: '#/components/responses/404'
        """
        try:
            value = GetCanvasPrintSnapshotCommand(key).run()
        except CanvasPdfSnapshotNotFoundError:
            return self.response_404()
        return self.response(200, result=value)
