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
"""Asynchronous Canvas PDF submission, owner-scoped polling and retrieval."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from flask import current_app, request, Response
from flask_appbuilder.api import expose, protect, safe
from marshmallow import ValidationError
from pydantic import ValidationError as PydanticValidationError
from werkzeug.utils import secure_filename

from superset import is_feature_enabled, security_manager
from superset.canvas.data import run_binding
from superset.canvas_print.jobs import (
    artifact_key,
    create_job,
    filters_for_node,
    get_job,
    get_snapshot,
    save_job,
)
from superset.canvas_print.schemas import CanvasPdfRequestSchema
from superset.commands.canvas_print.exceptions import CanvasPdfSnapshotNotFoundError
from superset.extensions import cache_manager
from superset.tasks.canvas_print import generate_canvas_pdf
from superset.views.base_api import BaseSupersetApi, validate_feature_flags


class CanvasPrintRestApi(BaseSupersetApi):
    """Queue PDF generation; browser callbacks never wait on a web renderer."""

    resource_name = "canvas_print"
    allow_browser_login = True
    class_permission_name = "Canvas"
    method_permission_name = {
        "submit": "read",
        "status": "read",
        "snapshot": "read",
        "data": "read",
        "result": "read",
    }
    openapi_spec_tag = "Canvas Print"

    @staticmethod
    def _can_export() -> bool:
        """Apply the same image export policy as dashboard PDF downloads."""
        return not security_manager.is_guest_user() and (
            not is_feature_enabled("GRANULAR_EXPORT_CONTROLS")
            or security_manager.can_access("can_export_image", "Superset")
        )

    @expose("/pdf", methods=("POST",))
    @validate_feature_flags(["CANVAS", "CANVAS_PDF_EXPORT"])
    @protect()
    @safe
    def submit(self) -> Response:
        """Submit a published Canvas revision for background PDF generation."""
        if not self._can_export():
            return self.response_403()
        if current_app.config["DATA_CACHE_CONFIG"].get("CACHE_TYPE") in (
            None,
            "NullCache",
            "SimpleCache",
        ):
            return self.response(
                503, message="Canvas PDF requires a shared data cache."
            )
        if not current_app.config.get("CELERY_CONFIG"):
            return self.response(503, message="Canvas PDF requires a Celery worker.")
        if (
            request.content_length is None
            or request.content_length
            > current_app.config["CANVAS_PDF_MAX_REQUEST_BYTES"]
        ):
            return self.response(413, message="Request body too large.")
        try:
            payload = CanvasPdfRequestSchema().load(request.get_json(silent=True) or {})
            key, job = create_job(payload)
        except (ValidationError, PydanticValidationError, ValueError) as ex:
            return self.response(400, message=str(ex))
        except CanvasPdfSnapshotNotFoundError:
            return self.response_404()
        try:
            timeout = current_app.config["CANVAS_PDF_RENDER_TIMEOUT"]
            generate_canvas_pdf.apply_async(
                args=[str(key), job["ownerId"]],
                task_id=str(key),
                soft_time_limit=timeout,
                time_limit=timeout + 25,
                expires=current_app.config["CANVAS_PDF_QUEUE_TIMEOUT"],
            )
        except Exception:  # pylint: disable=broad-except
            job.update(
                status="failed", error="PDF worker unavailable.", errorStatus=503
            )
            job.pop("snapshot", None)
            save_job(key, job)
            return self.response(503, message="PDF worker unavailable.")
        return self.response(202, job_id=str(key), snapshot_id=job["snapshotId"])

    @expose("/jobs/<uuid:key>", methods=("GET",))
    @validate_feature_flags(["CANVAS", "CANVAS_PDF_EXPORT"])
    @protect()
    @safe
    def status(self, key: UUID) -> Response:
        """Read a job's state without exposing document or query contents."""
        try:
            job = get_job(key)
        except CanvasPdfSnapshotNotFoundError:
            return self.response_404()
        age = (
            datetime.now() - datetime.fromisoformat(job["createdAt"])
        ).total_seconds()
        limit = (
            current_app.config["CANVAS_PDF_QUEUE_TIMEOUT"]
            + current_app.config["CANVAS_PDF_RENDER_TIMEOUT"]
            + 30
        )
        if job["status"] in ("queued", "running") and age > limit:
            return self.response(
                200, status="failed", error="PDF job timed out.", error_status=504
            )
        return self.response(
            200,
            status=job["status"],
            error=job.get("error"),
            error_status=job.get("errorStatus"),
            blocks=job.get("blocks", []),
        )

    @expose("/snapshot/<uuid:key>", methods=("GET",))
    @validate_feature_flags(["CANVAS", "CANVAS_PDF_EXPORT"])
    @protect()
    @safe
    def snapshot(self, key: UUID) -> Response:
        """Load the frozen print document only for its requesting user."""
        try:
            job = get_job(key)
            snapshot = get_snapshot(job)
            return self.response(
                200,
                result={
                    "snapshot": {**snapshot, "jobId": str(key)},
                    "settings": job["settings"],
                    "title": job["title"],
                },
            )
        except CanvasPdfSnapshotNotFoundError:
            return self.response_404()

    @expose("/snapshot/<uuid:key>/data/<node_id>", methods=("POST",))
    @validate_feature_flags(["CANVAS", "CANVAS_PDF_EXPORT"])
    @protect()
    @safe
    def data(self, key: UUID, node_id: str) -> Response:
        """Query only the server-frozen binding with captured scoped filters."""
        try:
            job = get_job(key)
            snapshot = get_snapshot(job)
            node = snapshot.get("nodes", {}).get(node_id)
            binding = (node or {}).get("props", {}).get("dataBinding")
            if not binding:
                return self.response_404()
            result = run_binding(binding, filters_for_node(snapshot, node_id))
            return self.response(
                200, result={"rows": result.rows, "coltypes": result.coltypes}
            )
        except CanvasPdfSnapshotNotFoundError:
            return self.response_404()

    @expose("/jobs/<uuid:key>/result", methods=("GET",))
    @validate_feature_flags(["CANVAS", "CANVAS_PDF_EXPORT"])
    @protect()
    @safe
    def result(self, key: UUID) -> Response:
        """Return the same generated bytes for preview and download."""
        if not self._can_export():
            return self.response_403()
        try:
            job = get_job(key)
        except CanvasPdfSnapshotNotFoundError:
            return self.response_404()
        if job["status"] != "ready":
            return self.response(409, message="PDF is not ready.")
        pdf = cache_manager.data_cache.get(artifact_key(key))
        if not isinstance(pdf, bytes):
            return self.response(410, message="PDF expired. Regenerate the preview.")
        response = Response(pdf, mimetype="application/pdf")
        filename = secure_filename(job["title"] or "canvas-report") or "canvas-report"
        response.headers["Content-Disposition"] = f'inline; filename="{filename}.pdf"'
        response.headers["Cache-Control"] = "no-store"
        return response
