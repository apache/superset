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
"""Generate Canvas PDFs outside web workers, with bounded Celery execution."""

from __future__ import annotations

import logging
from datetime import datetime
from uuid import UUID

from celery.exceptions import SoftTimeLimitExceeded
from flask import current_app, has_app_context

from superset import security_manager
from superset.canvas_print.jobs import artifact_key, get_job, save_job
from superset.canvas_print.renderer import render_canvas_pdf
from superset.commands.canvas_print.exceptions import CanvasPdfRenderError
from superset.extensions import cache_manager, celery_app
from superset.utils.core import override_user
from superset.utils.urls import get_url_path

logger = logging.getLogger(__name__)


@celery_app.task(name="canvas_pdf", soft_time_limit=60, time_limit=75)
def generate_canvas_pdf(key_string: str, owner_id: int) -> None:
    """Render a committed snapshot as its requester and publish cached bytes."""
    if has_app_context():
        _generate_canvas_pdf(UUID(key_string), owner_id)
        return

    # Spawned Celery workers can call run() without Superset's task wrapper.
    from superset.tasks.celery_app import flask_app

    with flask_app.app_context():
        _generate_canvas_pdf(UUID(key_string), owner_id)


def _generate_canvas_pdf(key: UUID, owner_id: int) -> None:
    """Process a queued job within the worker's Flask application context."""
    user = security_manager.get_user_by_id(owner_id)
    if user is None or not user.is_active:
        return
    with override_user(user):
        job = get_job(key)
        if job["status"] != "queued":
            return
        job["status"] = "running"
        job["startedAt"] = datetime.now().isoformat()
        save_job(key, job)
        try:
            remaining = (
                datetime.fromisoformat(job["expiresAt"]) - datetime.now()
            ).total_seconds()
            timeout = min(current_app.config["CANVAS_PDF_RENDER_TIMEOUT"], remaining)
            if timeout <= 0:
                raise SoftTimeLimitExceeded()
            pdf = render_canvas_pdf(
                get_url_path("CanvasView.print_view", key=str(key)),
                user,
                job["area"],
                timeout,
            )
            if len(pdf) > current_app.config["CANVAS_PDF_MAX_BYTES"]:
                raise CanvasPdfRenderError()
            remaining = int(
                (
                    datetime.fromisoformat(job["expiresAt"]) - datetime.now()
                ).total_seconds()
            )
            if remaining <= 0 or not cache_manager.data_cache.set(
                artifact_key(key), pdf, timeout=remaining
            ):
                raise CanvasPdfRenderError()
            job["status"] = "ready"
        except SoftTimeLimitExceeded:
            job.update(
                status="failed", error="PDF generation timed out.", errorStatus=504
            )
        except Exception as ex:  # pylint: disable=broad-except
            logger.exception("Canvas PDF job failed: %s", key)
            job.update(
                status="failed",
                error="PDF generation failed.",
                errorStatus=getattr(ex, "status", 422),
                blocks=getattr(ex, "blocks", []),
            )
        finally:
            # The initial snapshot remains until expiry for Apply settings.
            save_job(key, job)
