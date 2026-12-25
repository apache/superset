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
"""REST endpoints to apply, undo and measure doctor suggestions (admin only)."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any, Callable

from flask import request, Response
from flask_appbuilder.api import expose, protect, safe
from marshmallow import fields, Schema, validate, ValidationError

from superset.commands.chart.exceptions import ChartNotFoundError
from superset.commands.exceptions import (
    CommandException,
    CommandInvalidError,
    ForbiddenError,
)
from superset.doctor.actions import (
    ActionError,
    ActionNotFoundError,
    AppliedChange,
    apply_suggestion,
    FIELDS,
    measure,
    NOT_GIVEN,
    OBJECTS,
    recent,
    StaleError,
    Suggestion,
    undo,
)
from superset.extensions import event_logger
from superset.views.base_api import (
    BaseSupersetApi,
    statsd_metrics,
    validate_feature_flags,
)


class SuggestionSchema(Schema):
    object_type = fields.String(required=True, validate=validate.OneOf(list(OBJECTS)))
    object_id = fields.Integer(required=True, strict=True)
    field = fields.String(required=True, validate=validate.OneOf(sorted(FIELDS)))
    current = fields.Integer(required=True, allow_none=True, strict=True)
    proposed = fields.Integer(required=True, allow_none=True, strict=True)
    reason = fields.String(load_default="")
    finding_id = fields.String(load_default="")


class ApplySchema(SuggestionSchema):
    # The object's own value the check saw when it ran, null when it had none
    # and inherited one (the finding action's `current`). Optional; if given,
    # the change is refused with 409 when the stored own value differs.
    expected = fields.Integer(allow_none=True, strict=True)
    # The value in effect (own or inherited) the check saw, recorded with the
    # change so the page words it as the confirmation did. Optional.
    effective = fields.Integer(allow_none=True, strict=True)


class AppliedChangeSchema(Schema):
    suggestion = fields.Nested(SuggestionSchema, required=True)
    object_uuid = fields.UUID(required=True)
    applied_version_uuid = fields.UUID(required=True)
    restore_version_uuid = fields.UUID(required=True)
    applied_at = fields.String(required=True)
    # Set by apply when another edit was saved between the check and the update.
    concurrent_edit = fields.Boolean(load_default=False)
    warning = fields.String(load_default="")
    # The newest event log id at apply time, which measure reads from.
    log_id = fields.Integer(load_default=0)
    # The value in effect when the change was applied, null when not known.
    effective = fields.Integer(load_default=None, allow_none=True, strict=True)
    # Set by recent when the object changed after the change was applied.
    stale = fields.Boolean(load_default=False)


class MeasureSchema(Schema):
    object_type = fields.String(required=True, validate=validate.OneOf(list(OBJECTS)))
    object_id = fields.Integer(required=True)
    since = fields.DateTime(required=True)
    log_id = fields.Integer(required=True)


def _applied_change(data: dict[str, Any]) -> AppliedChange:
    return AppliedChange(
        suggestion=Suggestion(**data["suggestion"]),
        object_uuid=str(data["object_uuid"]),
        applied_version_uuid=str(data["applied_version_uuid"]),
        restore_version_uuid=str(data["restore_version_uuid"]),
        applied_at=data["applied_at"],
        concurrent_edit=data["concurrent_edit"],
        warning=data["warning"],
        log_id=data["log_id"],
        effective=data["effective"],
        stale=data["stale"],
    )


class DoctorActionsRestApi(BaseSupersetApi):
    route_base = "/api/v1/doctor/actions"
    resource_name = "doctor_actions"
    class_permission_name = "Doctor"
    method_permission_name = {
        "apply": "write",
        "undo": "write",
        "recent": "read",
        "measure": "read",
    }
    allow_browser_login = True
    openapi_spec_tag = "Doctor"
    openapi_spec_component_schemas = (
        SuggestionSchema,
        ApplySchema,
        AppliedChangeSchema,
    )

    def _run(self, action: Callable[[], Any]) -> Response:
        try:
            return self.response(200, result=action())
        except ValidationError as ex:
            return self.response_400(message=ex.messages)
        except (ActionNotFoundError, ChartNotFoundError):
            return self.response_404()
        except ForbiddenError:
            return self.response_403()
        except StaleError as ex:
            return self.response(409, message=str(ex))
        except CommandInvalidError as ex:
            return self.response_422(message=ex.normalized_messages())
        except (ActionError, CommandException) as ex:
            return self.response_422(message=str(ex))

    @expose("/apply", methods=("POST",))
    @protect()
    @safe
    @validate_feature_flags(["DOCTOR_UI"])
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.apply",
        log_to_statsd=False,
        allow_extra_payload=True,
    )
    def apply(self, *, add_extra_log_payload: Callable[..., None]) -> Response:
        """Apply a suggested setting through the object's update command.
        ---
        post:
          summary: Apply a doctor suggestion
          requestBody:
            required: true
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/ApplySchema'
          responses:
            200:
              description: >-
                The applied change, to pass to undo. `warning` is set when the
                change was saved but needs a look, for example when no version
                was recorded to undo it from
              content:
                application/json:
                  schema:
                    $ref: '#/components/schemas/AppliedChangeSchema'
            400:
              $ref: '#/components/responses/400'
            403:
              $ref: '#/components/responses/403'
            404:
              $ref: '#/components/responses/404'
            409:
              description: >-
                The stored value is not `expected` (it changed since the check
                ran) or not `current` (it changed since the confirmation)
            422:
              $ref: '#/components/responses/422'
        """

        def run() -> dict[str, Any]:
            data = ApplySchema().load(request.json)
            expected = data.pop("expected", NOT_GIVEN)
            effective = data.pop("effective", None)
            record = asdict(apply_suggestion(Suggestion(**data), expected, effective))
            # Kept in the event log so recent can list the change after a reload.
            add_extra_log_payload(applied=record)
            return record

        return self._run(run)

    @expose("/undo", methods=("POST",))
    @protect()
    @safe
    @validate_feature_flags(["DOCTOR_UI"])
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.undo",
        log_to_statsd=False,
        allow_extra_payload=True,
    )
    def undo(self, *, add_extra_log_payload: Callable[..., None]) -> Response:
        """Restore the version from before an applied change.
        ---
        post:
          summary: Undo an applied doctor suggestion
          requestBody:
            required: true
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/AppliedChangeSchema'
          responses:
            200:
              description: >-
                `value`, the restored value, and an empty `warning`
            400:
              $ref: '#/components/responses/400'
            403:
              $ref: '#/components/responses/403'
            404:
              $ref: '#/components/responses/404'
            409:
              description: The object changed after the change was applied
            422:
              $ref: '#/components/responses/422'
        """

        def run() -> dict[str, Any]:
            record = _applied_change(AppliedChangeSchema().load(request.json))
            result = undo(record)
            # Marks the change undone for recent.
            add_extra_log_payload(undone=record.applied_version_uuid)
            return result

        return self._run(run)

    @expose("/recent", methods=("GET",))
    @protect()
    @safe
    @validate_feature_flags(["DOCTOR_UI"])
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.recent",
        log_to_statsd=False,
    )
    def recent(self) -> Response:
        """List changes applied in the last 30 days and not undone.
        ---
        get:
          summary: List recent doctor changes
          description: >-
            Rebuilt from the event log rows of apply and undo of the last 30
            days and checked against each object's version history. A change
            whose object was edited since is listed with `stale` true and
            cannot be undone. Reads at
            most the 100 newest of those rows inside the newest `scan_cap` log
            ids, as the event scan does; a custom EVENT_LOGGER that does not
            write to the logs table leaves it empty.
          responses:
            200:
              description: >-
                `changes`, a list of AppliedChangeSchema records, newest first,
                `notes` on what was not read, and `capped`, true when log ids
                older than the newest `scan_cap` were not read
            403:
              $ref: '#/components/responses/403'
            404:
              $ref: '#/components/responses/404'
        """
        return self._run(recent)

    @expose("/measure", methods=("GET",))
    @protect()
    @safe
    @validate_feature_flags(["DOCTOR_UI"])
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.measure",
        log_to_statsd=False,
    )
    def measure(self) -> Response:
        """Compare cache hit rate and miss latency before and after a change.
        ---
        get:
          summary: Measure the effect of a change from the event log
          parameters:
          - in: query
            name: object_type
            required: true
            schema:
              type: string
          - in: query
            name: object_id
            required: true
            schema:
              type: integer
          - in: query
            name: since
            required: true
            schema:
              type: string
              format: date-time
          - in: query
            name: log_id
            required: true
            description: The `log_id` of the applied change
            schema:
              type: integer
          responses:
            200:
              description: >-
                Adjacent windows of the same length before and after the
                change, the hit rate change in points with a 95% interval, or
                not enough data
            400:
              $ref: '#/components/responses/400'
            403:
              $ref: '#/components/responses/403'
            404:
              $ref: '#/components/responses/404'
        """
        return self._run(lambda: measure(**MeasureSchema().load(request.args)))
