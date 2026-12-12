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

from dataclasses import asdict
from datetime import datetime, timezone

from flask import request, Response
from flask_appbuilder.api import expose, protect, safe
from flask_appbuilder.hooks import before_request

from superset import is_feature_enabled
from superset.doctor.checks import redact, Result, run_checks
from superset.doctor.export import build_bundle, to_markdown
from superset.extensions import event_logger
from superset.views.base_api import BaseSupersetApi, statsd_metrics


class DoctorRestApi(BaseSupersetApi):
    """
    Doctor checks, never run with write=True.

    Admin only: "Doctor" is in ADMIN_ONLY_VIEW_MENUS.
    """

    allow_browser_login = True
    class_permission_name = "Doctor"
    method_permission_name = {"get": "read", "export": "read"}
    resource_name = "doctor"
    openapi_spec_tag = "Doctor"

    @before_request
    def ensure_doctor_enabled(self) -> Response | None:
        if not is_feature_enabled("DOCTOR_UI"):
            return self.response_404()
        return None

    def _run(self) -> list[Result] | Response:
        """The results, or a 422 when DOCTOR_EXTRA_CHECKS cannot be loaded."""
        try:
            return run_checks(verbose=True)
        except (ImportError, TypeError, ValueError) as ex:
            reason = (str(ex).splitlines() or [type(ex).__name__])[0]
            return self.response_422(
                message=redact(f"DOCTOR_EXTRA_CHECKS is invalid: {reason}")
            )

    @expose("/", methods=("GET",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.get",
        log_to_statsd=False,
    )
    def get(self) -> Response:
        """Run the doctor checks.
        ---
        get:
          summary: Run the doctor checks
          responses:
            200:
              description: Check results, with credentials redacted
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      results:
                        type: array
                        items:
                          type: object
                      generated_at:
                        type: string
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            422:
              $ref: '#/components/responses/422'
        """
        results = self._run()
        if isinstance(results, Response):
            return results
        return self.response(
            200,
            results=[asdict(result) for result in results],
            generated_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        )

    @expose("/export/", methods=("GET",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.export",
        log_to_statsd=False,
    )
    def export(self) -> Response:
        """Export the results for review.
        ---
        get:
          summary: Export the results, an environment summary and a review prompt
          parameters:
          - in: query
            name: format
            schema:
              type: string
              enum: [markdown, json]
              default: markdown
          responses:
            200:
              description: The report as a Markdown file or a JSON object
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            422:
              $ref: '#/components/responses/422'
        """
        export_format = request.args.get("format", "markdown")
        if export_format not in ("markdown", "json"):
            return self.response_400(message="format must be markdown or json")
        results = self._run()
        if isinstance(results, Response):
            return results
        bundle = build_bundle(results)
        if export_format == "json":
            return self.response(200, **bundle)
        return Response(
            to_markdown(bundle),
            mimetype="text/markdown",
            headers={"Content-Disposition": "attachment; filename=superset-doctor.md"},
        )
