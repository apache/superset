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
"""REST API for canvases."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from datetime import datetime
from functools import wraps
from io import BytesIO
from typing import Any
from uuid import UUID
from zipfile import is_zipfile, ZipFile

from flask import request, Response
from flask_appbuilder.api import expose, protect, rison as parse_rison, safe
from flask_appbuilder.hooks import before_request
from flask_appbuilder.models.sqla.interface import SQLAInterface
from flask_babel import ngettext
from marshmallow import ValidationError
from pydantic import TypeAdapter, ValidationError as PydanticValidationError
from superset_core.canvas import GridPlacement
from superset_core.widgets import Widget

from superset import is_feature_enabled
from superset.canvas.data import PlacementDataRequest
from superset.canvas.definition.registry import get_widget_types
from superset.canvas.definition.render import render_context
from superset.canvas.definition.schemas import (
    CanvasDefinition,
    CommitDraftRequest,
    DEFINITION_VERSION,
    DraftOperationsRequest,
    Operation,
)
from superset.canvas.definition.scopes import resolve_scopes
from superset.canvas.definition.validation import request_pointer
from superset.canvas.definition.versions import DefinitionVersionError
from superset.canvas.filters import (
    CanvasAccessFilter,
    CanvasAllTextFilter,
    CanvasEditableFilter,
)
from superset.canvas.query_errors import CanvasQueryFailedError
from superset.canvas.schemas import (
    CanvasDuplicateSchema,
    CanvasFromDashboardSchema,
    CanvasPostSchema,
    CanvasPutSchema,
    get_delete_ids_schema,
    get_export_ids_schema,
)
from superset.canvas.versions import version_snapshot
from superset.commands.canvas.convert_dashboard import (
    ConvertDashboardToCanvasCommand,
    report_payload,
)
from superset.commands.canvas.create import CreateCanvasCommand
from superset.commands.canvas.delete import DeleteCanvasCommand
from superset.commands.canvas.draft import (
    ApplyCanvasDraftOperationsCommand,
    CommitCanvasDraftCommand,
    CreateCanvasDraftCommand,
    DeleteCanvasDraftCommand,
    draft_payload,
    has_open_draft,
    load_draft,
    RebaseCanvasDraftCommand,
    RewindCanvasDraftCommand,
    save_notes,
)
from superset.commands.canvas.duplicate import DuplicateCanvasCommand
from superset.commands.canvas.exceptions import (
    CanvasCreateFailedError,
    CanvasDeleteFailedError,
    CanvasDraftNotFoundError,
    CanvasForbiddenError,
    CanvasInvalidError,
    CanvasNotFoundError,
    CanvasPlacementNotFoundError,
    CanvasPlacementUnboundError,
    CanvasUpdateFailedError,
    CanvasVersionNotFoundError,
    DefinitionConflictError,
    DefinitionInvalidError,
    DraftConflictError,
)
from superset.commands.canvas.export import ExportCanvasesCommand
from superset.commands.canvas.importers.dispatcher import ImportCanvasesCommand
from superset.commands.canvas.placement_data import GetPlacementDataCommand
from superset.commands.canvas.restore_version import RestoreCanvasVersionCommand
from superset.commands.canvas.update import UpdateCanvasCommand
from superset.commands.chart.exceptions import ChartNotFoundError
from superset.commands.dashboard.exceptions import (
    DashboardAccessDeniedError,
    DashboardNotFoundError,
)
from superset.commands.dataset.exceptions import DatasetNotFoundError
from superset.commands.exceptions import CommandException
from superset.commands.importers.exceptions import NoValidFilesFoundError
from superset.commands.importers.v1.utils import (
    get_contents_from_bundle,
    open_import_bundle,
)
from superset.constants import MODEL_API_RW_METHOD_PERMISSION_MAP, RouteMethod
from superset.daos.canvas import CanvasDAO
from superset.exceptions import SupersetSecurityException
from superset.extensions import event_logger, security_manager, stats_logger_manager
from superset.models.canvas import Canvas
from superset.subjects.filters import FilterRelatedSubjects, subject_type_filter
from superset.utils import json
from superset.utils.core import (
    get_user_id,
    parse_boolean_string,
    send_export_zip,
    write_zip_entry,
)
from superset.utils.log import get_object_ids_from_view_args
from superset.versioning.api_helpers import (
    list_versions_endpoint,
    PathEntityResponseError,
    resolve_endpoint_path_entity,
    stale_restore_message,
)
from superset.versioning.etag import (
    is_conditional_write,
    set_version_etag,
    set_version_etag_by_uuid,
    StaleEntityError,
)
from superset.versioning.schemas import VersionListItemSchema
from superset.views.base_api import (
    BaseSupersetModelRestApi,
    parse_json_form_field,
    RelatedFieldFilter,
    statsd_metrics,
    validate_feature_flags,
)
from superset.views.error_handling import command_exception_response
from superset.views.filters import BaseFilterRelatedUsers, FilterRelatedUsers

logger = logging.getLogger(__name__)


def _report_canvas_error(
    api: CanvasRestApi,
    ex: Exception,
    status: int,
    scope: str = "command",
) -> None:
    """Count and record a canvas failure.

    A canvas route already logs the request, but ``_handle_canvas_errors`` is
    the innermost decorator: it turns the exception into a response before the
    route's own event logger runs, so the failure's type never reaches that
    row. This writes a separate one.

    Only the exception class name, the status, the scope and the canvas id are
    recorded. The message is left out on purpose -- a command error can quote
    user input -- and ``include_request_data=False`` keeps the request body,
    which is an ops array for draft writes and filter values for placement
    data, out of ``logs.json``.

    Reporting never changes the outcome of a request, and never masks the error
    being reported, so every failure here is swallowed.
    """
    try:
        error_type = type(ex).__name__
        canvas_id = get_object_ids_from_view_args(api, request.view_args or {}).get(
            "canvas_id"
        )
        if canvas_id is None:
            # A draft route names its canvas nowhere in the URL -- the token
            # is a header, deliberately -- so the failure would otherwise be
            # the one row that cannot be attributed, which is the opposite of
            # what is wanted. Resolve it from the draft, and only on the error
            # path, so the extra read costs nothing in the normal case. The
            # token itself never reaches the payload.
            # Not when the draft is the very thing reported missing: the
            # lookup would just fail again, and a client polling an expired
            # draft would pay for that read on every attempt.
            token = (
                None
                if isinstance(ex, CanvasDraftNotFoundError)
                else request.headers.get(DRAFT_TOKEN_HEADER)
            )
            if token:
                try:
                    canvas_id = load_draft(token).canvas_id
                except Exception:  # pylint: disable=broad-except
                    # The draft may be the very thing that was missing. An
                    # unattributed report is still worth far more than none,
                    # so this must not take the counter and the row with it.
                    canvas_id = None
        # The class name is a Python identifier from a closed set, so the key
        # space stays bounded. The canvas id deliberately stays out of it:
        # per-canvas analysis is what ``logs.canvas_id`` is for.
        stats_logger_manager.instance.incr(f"canvas.error.{error_type}")
        # Only unexpected failures get a log line. The counter and the row
        # already cover the expected ones, and a draft 404 or an edit conflict
        # is ordinary traffic -- warning on each would bury the failures worth
        # reading among them.
        if status >= 500:
            logger.warning(
                "Canvas request failed: error_type=%s status=%s scope=%s canvas_id=%s",
                error_type,
                status,
                scope,
                canvas_id,
            )
        event_logger.log_with_context(
            action="canvas_error",
            log_to_statsd=False,
            include_request_data=False,
            canvas_id=canvas_id,
            error_type=error_type,
            status=status,
            scope=scope,
        )
    except Exception:  # pylint: disable=broad-except
        logger.debug("Canvas error reporting failed", exc_info=True)


def _handle_canvas_errors(
    f: Callable[..., Response],
) -> Callable[..., Response]:
    @wraps(f)
    def wrapped(self: CanvasRestApi, *args: Any, **kwargs: Any) -> Response:
        try:
            return f(self, *args, **kwargs)
        except (
            CanvasNotFoundError,
            CanvasPlacementNotFoundError,
            CanvasVersionNotFoundError,
        ) as ex:
            _report_canvas_error(self, ex, 404)
            return self.response_404()
        except CanvasDraftNotFoundError as ex:
            _report_canvas_error(self, ex, 404)
            return self.response(404, message="Not found", error_type=ex.recovery_type)
        except CanvasForbiddenError as ex:
            _report_canvas_error(self, ex, 403)
            return self.response_403()
        except CanvasInvalidError as ex:
            _report_canvas_error(self, ex, 422)
            return self.response_422(message=ex.normalized_messages())
        except (
            DefinitionConflictError,
            DefinitionInvalidError,
            DraftConflictError,
        ) as ex:
            _report_canvas_error(self, ex, ex.status)
            return self.response(ex.status, **ex.to_payload())
        except CanvasPlacementUnboundError as ex:
            _report_canvas_error(self, ex, 422)
            return self.response_422(message=str(ex.message))
        except DefinitionVersionError as ex:
            _report_canvas_error(self, ex, 422)
            return self.response_422(message=str(ex))
        except (
            CanvasCreateFailedError,
            CanvasUpdateFailedError,
            CanvasDeleteFailedError,
        ) as ex:
            _report_canvas_error(self, ex, 422)
            logger.exception("Canvas write failed")
            return self.response_422(message=str(ex))

    return wrapped


# Adds fields to the request's own log row. ``allow_extra_payload=True`` hands a
# route one of these: the draft routes need it because a draft is named by a
# header, so there is no canvas id in the URL for the event logger to resolve on
# its own, and ``post`` needs it because the id does not exist until the command
# has run.
LogPayload = Callable[..., None]

# Draft tokens travel in a header, never in a URL, so they stay out of logs.
DRAFT_TOKEN_HEADER = "X-Canvas-Draft"  # noqa: S105
# Reads a placement as a version saved it, for previewing that version.
VERSION_HEADER = "X-Canvas-Version"


def _draft_token() -> str:
    token = request.headers.get(DRAFT_TOKEN_HEADER, "")
    if not token:
        raise CanvasDraftNotFoundError()
    return token


def _pydantic_errors(ex: PydanticValidationError) -> list[dict[str, Any]]:
    """Request errors as JSON-pointer paths into the request body."""
    return [
        {"path": request_pointer(error["loc"]), "message": error["msg"]}
        for error in ex.errors()
    ]


def describe_widget(widget: type[Widget]) -> dict[str, Any]:
    """How a widget takes part in a canvas: nesting, child layout, roles."""

    def names(types: frozenset[str] | None) -> list[str] | None:
        return sorted(types) if types is not None else None

    behavior, ui = widget.behavior, widget.ui
    return {
        "id": widget.widget_type,
        "name": widget.name,
        "schemaVersion": widget.schema_version,
        "container": behavior.container,
        "structural": behavior.structural,
        "createdElsewhere": behavior.created_elsewhere,
        "acceptedChildren": names(behavior.accepted_children),
        "allowedParents": names(behavior.allowed_parents),
        "gridColumns": behavior.grid_columns,
        "childLayout": behavior.child_layout_model.model_json_schema(by_alias=True)
        if behavior.child_layout_model is not None
        else None,
        "filter": behavior.filter,
        "emitsFilters": behavior.emits_filters,
        "customization": behavior.customization,
        "filterable": behavior.filterable,
        "boundsFilterScope": behavior.bounds_filter_scope,
        "defaultSize": list(ui.default_size) if ui.default_size else None,
        "showTitle": ui.show_title,
        "colSpan": {"min": ui.min_col_span, "max": ui.max_col_span},
        "rowSpan": {"min": ui.min_row_span, "max": ui.max_row_span},
    }


def _editable(canvases: Iterable[Canvas]) -> set[int]:
    """
    The ids of the ``canvases`` the current user may change.

    Both gates the write route applies: the route-level ``can_write`` on
    Canvas that ``@protect()`` enforces, and the object-level editorship
    ``ApplyCanvasOperationsCommand.validate`` enforces. Checking only
    editorship would advertise editing to a role the route itself refuses.
    """
    if not security_manager.can_access("can_write", "Canvas"):
        return set()
    editable = set()
    for canvas in canvases:
        try:
            security_manager.raise_for_editorship(canvas)
        except SupersetSecurityException:
            continue
        editable.add(canvas.id)
    return editable


def _can_edit(canvas: Canvas) -> bool:
    """Whether the current user may change ``canvas``; see ``_editable``."""
    return canvas.id in _editable([canvas])


def _get_canvas(id_or_uuid: str) -> Canvas:
    canvas = CanvasDAO.find_by_id_or_uuid(id_or_uuid)
    if canvas is None:
        raise CanvasNotFoundError()
    return canvas


class CanvasRestApi(BaseSupersetModelRestApi):
    datamodel = SQLAInterface(Canvas)

    @before_request
    def ensure_canvas_enabled(self) -> Response | None:
        if not is_feature_enabled("CANVAS"):
            return self.response_404()
        return None

    include_route_methods = RouteMethod.REST_MODEL_VIEW_CRUD_SET | {
        RouteMethod.EXPORT,
        RouteMethod.IMPORT,
        RouteMethod.RELATED,
        "bulk_delete",
        "from_dashboard",
        "duplicate",
        "get_definition",
        "get_definition_changes",
        "get_schema",
        "create_draft",
        "get_draft",
        "get_draft_save_notes",
        "apply_draft_operations",
        "undo_draft",
        "redo_draft",
        "rebase_draft",
        "commit_draft",
        "delete_draft",
        "get_placement_data",
        "list_versions",
        "get_version",
        "restore_version",
    }
    resource_name = "canvas"
    allow_browser_login = True
    class_permission_name = "Canvas"
    method_permission_name = {
        **MODEL_API_RW_METHOD_PERMISSION_MAP,
        "from_dashboard": "write",
        "duplicate": "write",
        "get_definition": "read",
        "get_definition_changes": "read",
        "get_schema": "read",
        "create_draft": "write",
        "get_draft": "write",
        "get_draft_save_notes": "write",
        "apply_draft_operations": "write",
        "undo_draft": "write",
        "redo_draft": "write",
        "rebase_draft": "write",
        "commit_draft": "write",
        "delete_draft": "write",
        "get_placement_data": "read",
        "restore_version": "write",
        "export": "export",
    }
    openapi_spec_tag = "Canvases"
    openapi_spec_component_schemas = (CanvasDuplicateSchema, CanvasFromDashboardSchema)

    base_filters = [["id", CanvasAccessFilter, lambda: []]]

    _subject_columns = ["editors.id", "editors.label", "editors.type"]
    _viewer_columns = ["viewers.id", "viewers.label", "viewers.type"]
    _audit_columns = [
        "changed_by.first_name",
        "changed_by.id",
        "changed_by.last_name",
        "changed_on_delta_humanized",
        "created_by.first_name",
        "created_by.id",
        "created_by.last_name",
    ]
    _metadata_columns = [
        "slug",
        "css",
        "theme_id",
        "certified_by",
        "certification_details",
        "is_managed_externally",
        "external_url",
    ]
    show_columns = [
        "id",
        "uuid",
        "title",
        "description",
        "revision",
        "url",
        *_metadata_columns,
        "theme.id",
        "theme.theme_name",
        "theme.json_data",
        *_subject_columns,
        *_viewer_columns,
        *_audit_columns,
    ]
    list_columns = [
        "id",
        "uuid",
        "title",
        "description",
        "url",
        "slug",
        "certified_by",
        "certification_details",
        "changed_on",
        *_subject_columns,
        *_viewer_columns,
        *_audit_columns,
    ]
    list_select_columns = list_columns + ["changed_by_fk", "created_on"]
    add_columns = [
        "title",
        "description",
        "editors",
        "viewers",
        *_metadata_columns,
        "definition",
    ]
    edit_columns = ["title", "description", "editors", "viewers", *_metadata_columns]
    order_columns = ["title", "changed_on"]
    search_columns = ["title", "id", "slug"]
    search_filters = {"title": [CanvasAllTextFilter], "id": [CanvasEditableFilter]}

    add_model_schema = CanvasPostSchema()
    edit_model_schema = CanvasPutSchema()
    apispec_parameter_schemas = {
        "get_delete_ids_schema": get_delete_ids_schema,
        "get_export_ids_schema": get_export_ids_schema,
    }

    allowed_rel_fields = {"created_by", "changed_by", "editors", "viewers"}
    order_rel_fields = {"editors": ("label", "asc"), "viewers": ("label", "asc")}
    text_field_rel_fields = {"editors": "label", "viewers": "label"}
    extra_fields_rel_fields = {
        "editors": ["type", "active", "secondary_label", "img"],
        "viewers": ["type", "active", "secondary_label", "img"],
    }
    related_field_filters = {
        "created_by": RelatedFieldFilter("first_name", FilterRelatedUsers),
        "changed_by": RelatedFieldFilter("first_name", FilterRelatedUsers),
        "editors": RelatedFieldFilter("label", FilterRelatedSubjects),
        "viewers": RelatedFieldFilter("label", FilterRelatedSubjects),
    }
    base_related_field_filters = {
        "created_by": [["id", BaseFilterRelatedUsers, lambda: []]],
        "changed_by": [["id", BaseFilterRelatedUsers, lambda: []]],
        "editors": [
            ["type", subject_type_filter("SUBJECTS_RELATED_TYPES_CANVASES"), lambda: []]
        ],
        "viewers": [
            ["type", subject_type_filter("SUBJECTS_RELATED_TYPES_CANVASES"), lambda: []]
        ],
    }

    def pre_get_list(self, data: dict[str, Any]) -> None:
        """
        Say on each row whether the current user may change that canvas, on the
        terms the canvas page's ``canEdit`` uses. Editorship can come through a
        role or a group, so a client can't work it out from ``editors``.
        """
        super().pre_get_list(data)
        ids = data.get("ids", [])
        # Iterated only past the can_write check, so a caller without it
        # reads nothing.
        editable = _editable(CanvasDAO.find_for_editorship(ids))
        for row, row_id in zip(data.get("result", []), ids, strict=False):
            row["can_edit"] = row_id in editable

    @expose("/", methods=("POST",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.post",
        log_to_statsd=False,
        include_request_data=False,
        # The canvas has no id until the command runs, so the route reports it.
        allow_extra_payload=True,
    )
    @_handle_canvas_errors
    def post(self, *, add_extra_log_payload: LogPayload) -> Response:
        """Create a canvas.
        ---
        post:
          summary: Create a canvas
          requestBody:
            required: true
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/{{self.__class__.__name__}}.post'
          responses:
            201:
              description: Canvas created
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      id:
                        type: number
                      uuid:
                        type: string
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            422:
              $ref: '#/components/responses/422'
        """
        try:
            item = self.add_model_schema.load(request.json or {})
        except ValidationError as error:
            return self.response_400(message=error.messages)
        canvas = CreateCanvasCommand(item).run()
        add_extra_log_payload(canvas_id=canvas.id)
        return self.response(201, id=canvas.id, uuid=str(canvas.uuid))

    @expose("/from_dashboard/<id_or_slug>", methods=("POST",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: (
            f"{self.__class__.__name__}.from_dashboard"
        ),
        log_to_statsd=False,
    )
    @_handle_canvas_errors
    def from_dashboard(self, id_or_slug: str) -> Response:
        """Create a canvas from a dashboard.
        ---
        post:
          summary: Create a canvas showing what a dashboard shows
          description: >-
            Copies the dashboard's layout, charts, native filters and settings
            into a new canvas and leaves the dashboard as it is. The charts stay
            the same saved charts. Anything the canvas does not model, such as
            cross-filtering, is listed in `report` rather than blocking the
            conversion.
          parameters:
          - in: path
            schema:
              type: string
            name: id_or_slug
            description: The dashboard id or slug
          requestBody:
            required: false
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/CanvasFromDashboardSchema'
          responses:
            201:
              description: The new canvas and the conversion report
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      id:
                        type: integer
                      uuid:
                        type: string
                      report:
                        type: array
                        items:
                          type: object
                          properties:
                            code:
                              type: string
                            message:
                              type: string
                            source:
                              type: string
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            404:
              $ref: '#/components/responses/404'
            422:
              $ref: '#/components/responses/422'
        """
        try:
            item = CanvasFromDashboardSchema().load(request.get_json(silent=True) or {})
        except ValidationError as error:
            return self.response_400(message=error.messages)
        try:
            converted = ConvertDashboardToCanvasCommand(
                id_or_slug, item.get("title"), item.get("slug")
            ).run()
        except DashboardNotFoundError:
            return self.response_404()
        except DashboardAccessDeniedError:
            return self.response_403()
        return self.response(
            201,
            id=converted.canvas.id,
            uuid=str(converted.canvas.uuid),
            report=report_payload(converted.report),
        )

    @expose("/<id_or_uuid>/duplicate", methods=("POST",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.duplicate",
        log_to_statsd=False,
        include_request_data=False,
        allow_extra_payload=True,
    )
    @_handle_canvas_errors
    def duplicate(
        self, id_or_uuid: str, *, add_extra_log_payload: LogPayload
    ) -> Response:
        """Duplicate a canvas.
        ---
        post:
          summary: Duplicate a canvas
          description: >-
            Creates a copy of the canvas owned by the caller, carrying its
            definition, description, CSS and theme. Only an editor of the
            canvas may duplicate it, as with dashboard copy: a viewer is
            refused, since a copy would make them the editor of widgets
            shared with them only through this canvas. The copy does not
            carry the source's slug, certification, external management,
            editors or viewers. A canvas the caller cannot read is
            reported as not found.
          parameters:
          - in: path
            schema:
              type: string
            name: id_or_uuid
            description: The canvas id or uuid
          requestBody:
            required: false
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/CanvasDuplicateSchema'
          responses:
            201:
              description: The new canvas
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      id:
                        type: integer
                      uuid:
                        type: string
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            404:
              $ref: '#/components/responses/404'
            422:
              $ref: '#/components/responses/422'
        """
        try:
            item = CanvasDuplicateSchema().load(request.get_json(silent=True) or {})
        except ValidationError as error:
            return self.response_400(message=error.messages)
        canvas = DuplicateCanvasCommand(id_or_uuid, item.get("title")).run()
        add_extra_log_payload(canvas_id=canvas.id)
        return self.response(201, id=canvas.id, uuid=str(canvas.uuid))

    @expose("/<int:pk>", methods=("PUT",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.put",
        log_to_statsd=False,
    )
    @_handle_canvas_errors
    def put(self, pk: int) -> Response:
        """Update a canvas' title, description and sharing.
        ---
        put:
          summary: Update a canvas' title, description and sharing
          parameters:
          - in: path
            schema:
              type: integer
            name: pk
          requestBody:
            required: true
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/{{self.__class__.__name__}}.put'
          responses:
            200:
              description: Canvas updated
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            404:
              $ref: '#/components/responses/404'
            422:
              $ref: '#/components/responses/422'
        """
        try:
            item = self.edit_model_schema.load(request.json or {})
        except ValidationError as error:
            return self.response_400(message=error.messages)
        canvas = UpdateCanvasCommand(pk, item).run()
        return self.response(200, id=canvas.id)

    @expose("/<int:pk>", methods=("DELETE",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.delete",
        log_to_statsd=False,
    )
    @_handle_canvas_errors
    def delete(self, pk: int) -> Response:
        """Delete a canvas.
        ---
        delete:
          summary: Delete a canvas
          description: >-
            Deletes the canvas and its operation log. The widgets it placed
            are separate entities and are not deleted.
          parameters:
          - in: path
            schema:
              type: integer
            name: pk
          responses:
            200:
              description: Canvas deleted
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            404:
              $ref: '#/components/responses/404'
            422:
              $ref: '#/components/responses/422'
        """
        DeleteCanvasCommand([pk]).run()
        return self.response(200, message="OK")

    @expose("/", methods=("DELETE",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.bulk_delete",
        log_to_statsd=False,
    )
    @parse_rison(get_delete_ids_schema)
    @_handle_canvas_errors
    def bulk_delete(self, **kwargs: Any) -> Response:
        """Delete canvases.
        ---
        delete:
          summary: Delete canvases
          parameters:
          - in: query
            name: q
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/get_delete_ids_schema'
          responses:
            200:
              description: Canvases deleted
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            404:
              $ref: '#/components/responses/404'
            422:
              $ref: '#/components/responses/422'
        """
        ids = kwargs["rison"]
        DeleteCanvasCommand(ids).run()
        return self.response(
            200,
            message=ngettext(
                "Deleted %(num)d canvas", "Deleted %(num)d canvases", num=len(ids)
            ),
        )

    @expose("/<id_or_uuid>/definition", methods=("GET",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: (
            f"{self.__class__.__name__}.get_definition"
        ),
        log_to_statsd=False,
    )
    @_handle_canvas_errors
    def get_definition(self, id_or_uuid: str) -> Response:
        """Get a canvas' definition.
        ---
        get:
          summary: Get a canvas' definition
          parameters:
          - in: path
            schema:
              type: string
              description: The canvas id or UUID
            name: id_or_uuid
          responses:
            200:
              description: The definition, its revision and resolved filter scopes
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        type: object
                        properties:
                          version:
                            type: integer
                          revision:
                            type: integer
                          definition:
                            type: object
                          filterScopes:
                            type: object
                            description: >-
                              The node ids each filter drives, resolved from
                              the tree and the definition's scope overrides
                          crossFilterScopes:
                            type: object
                            description: >-
                              The node ids each cross-filter source drives;
                              empty while cross-filters are turned off
                          customizationScopes:
                            type: object
                            description: The node ids each customization drives
                          eventScopes:
                            type: object
                            description: >-
                              The node ids each node's events of any other
                              kind reach: its auto scope
                          placements:
                            type: object
                            description: >-
                              Resolved grid position of every node on a grid,
                              auto-placed nodes included
                          layouts:
                            type: object
                            description: >-
                              The stored layout of every node on a grid, which
                              placement is resolved from, for a client that
                              previews a drag before writing it
                          childOrder:
                            type: object
                            description: >-
                              The children of each grid in reading order, keyed
                              by the container node id, with the root grid
                              under the key root. Reading order decides which
                              widget yields to which, and placing a widget
                              rewrites it
                          widgetTypes:
                            type: object
                            description: The widget type of each resolvable node
                          gridColumns:
                            type: object
                            description: The column count of each grid container
                          chromeRows:
                            type: object
                            description: >-
                              The rows each container keeps above its grid for
                              its own chrome, for a client that previews a drop
                              and has to grow the container the way the write
                              will
                          layoutConstraints:
                            type: object
                            description: >-
                              The span limits each node's widget declares, for
                              a client that lets the user resize
                          titles:
                            type: object
                            description: >-
                              The title shown above each placement of a widget
                              entity: its name, unless the widget labels itself
                          widgets:
                            type: object
                            description: >-
                              The widgets placements hold by UUID, with their
                              widgetType, schemaVersion, name and props
                          canEdit:
                            type: boolean
                            description: >-
                              Whether the current user may apply operations to
                              this canvas
                          openDraft:
                            type: boolean
                            description: >-
                              Whether the current user has a draft of this
                              canvas open, which Edit resumes
            401:
              $ref: '#/components/responses/401'
            404:
              $ref: '#/components/responses/404'
        """
        canvas = _get_canvas(id_or_uuid)
        definition = CanvasDAO.load(canvas)
        can_edit = _can_edit(canvas)
        return self.response(
            200,
            result={
                "version": canvas.definition_version,
                "revision": canvas.revision,
                "definition": definition,
                "canEdit": can_edit,
                "openDraft": can_edit and has_open_draft(canvas),
                **resolve_scopes(definition),
                **render_context(definition),
            },
        )

    @expose("/<id_or_uuid>/definition/changes", methods=("GET",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: (
            f"{self.__class__.__name__}.get_definition_changes"
        ),
        log_to_statsd=False,
    )
    @_handle_canvas_errors
    def get_definition_changes(self, id_or_uuid: str) -> Response:
        """Get the operations applied to a canvas' definition since a revision.
        ---
        get:
          summary: Get a canvas' definition changes since a revision
          description: >-
            Returns every operation applied after `since`, grouped by revision.
            Responds 409 with `stale` when `since` predates the retained
            operation log; the client should reload the whole definition.
          parameters:
          - in: path
            schema:
              type: string
              description: The canvas id or UUID
            name: id_or_uuid
          - in: query
            schema:
              type: integer
              minimum: 0
            name: since
            required: true
          responses:
            200:
              description: Operations applied since the given revision
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            404:
              $ref: '#/components/responses/404'
            409:
              description: The operation log no longer covers `since`
        """
        since = request.args.get("since", type=int)
        if since is None or since < 0:
            return self.response_400(message="`since` must be a revision number")

        canvas = _get_canvas(id_or_uuid)
        current = canvas.revision
        if since >= current:
            return self.response(200, result={"revision": current, "changes": []})

        oldest = CanvasDAO.oldest_logged_revision(canvas.id)
        if oldest is None or oldest > since + 1:
            raise DefinitionConflictError(current, [], stale=True)

        changes: dict[int, list[dict[str, Any]]] = {}
        # Bounded by the revision reported, so a commit landing after it was
        # read is not handed out as part of it.
        for row in CanvasDAO.ops_since(canvas.id, since, until=current):
            changes.setdefault(row.revision, []).append(row.op_dict)
        return self.response(
            200,
            result={
                "revision": current,
                "changes": [
                    {"revision": revision, "ops": ops}
                    for revision, ops in changes.items()
                ],
            },
        )

    @expose("/<id_or_uuid>/draft", methods=("POST",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.create_draft",
        log_to_statsd=False,
    )
    @_handle_canvas_errors
    def create_draft(self, id_or_uuid: str) -> Response:
        """Start a draft of a canvas, or resume the caller's open one.
        ---
        post:
          summary: Start a private draft of a canvas
          description: >-
            Copies the canvas's current definition into a draft only the caller
            can see. Send the returned token in the `X-Canvas-Draft` header to
            read, change, commit or delete the draft; it never goes in a URL.
            If the caller already has a draft of this canvas open, that draft
            is returned instead with `resumed` set, rebased onto the canvas if
            it changed since; `dropped` lists operations that no longer apply.
          parameters:
          - in: path
            schema:
              type: string
            name: id_or_uuid
          responses:
            200:
              description: The caller's open draft, resumed
            201:
              description: The draft's token and revisions
            403:
              $ref: '#/components/responses/403'
            404:
              $ref: '#/components/responses/404'
        """
        draft = CreateCanvasDraftCommand(id_or_uuid).run()
        return self.response(
            200 if draft.resumed else 201,
            result={
                "token": draft.token,
                **draft_payload(draft, resolved=False),
                "resumed": draft.resumed,
                "dropped": draft.dropped,
                "unchecked": draft.unchecked,
            },
        )

    @expose("/draft", methods=("GET",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.get_draft",
        log_to_statsd=False,
        allow_extra_payload=True,
    )
    @_handle_canvas_errors
    def get_draft(self, *, add_extra_log_payload: LogPayload) -> Response:
        """Get the draft named by the `X-Canvas-Draft` header.
        ---
        get:
          summary: Get a canvas draft
          responses:
            200:
              description: The draft's definition, revisions and resolved layout
            404:
              $ref: '#/components/responses/404'
        """
        draft = load_draft(_draft_token())
        add_extra_log_payload(canvas_id=draft.canvas_id)
        return self.response(200, result=draft_payload(draft))

    @expose("/draft/notes", methods=("GET",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: (
            f"{self.__class__.__name__}.get_draft_save_notes"
        ),
        log_to_statsd=False,
        allow_extra_payload=True,
    )
    @_handle_canvas_errors
    def get_draft_save_notes(self, *, add_extra_log_payload: LogPayload) -> Response:
        """Get the notes the draft's widgets give before it is saved.
        ---
        get:
          summary: Get a canvas draft's save notes
          description: >-
            For each widget the draft named by the `X-Canvas-Draft` header
            would save, the plain-text notes its widget type gives the editor
            before saving, such as what it asks of viewers. Read-only; they
            never block a commit.
          responses:
            200:
              description: The widgets that give notes, with their notes
            404:
              $ref: '#/components/responses/404'
        """
        draft = load_draft(_draft_token())
        add_extra_log_payload(canvas_id=draft.canvas_id)
        return self.response(200, result=save_notes(draft))

    @expose("/draft", methods=("PATCH",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: (
            f"{self.__class__.__name__}.apply_draft_operations"
        ),
        log_to_statsd=False,
        include_request_data=False,
        allow_extra_payload=True,
    )
    @_handle_canvas_errors
    def apply_draft_operations(self, *, add_extra_log_payload: LogPayload) -> Response:
        """Apply operations to the draft named by the `X-Canvas-Draft` header.
        ---
        patch:
          summary: Apply operations to a canvas draft
          description: >-
            Operations on the canvas definition, validated in full and
            applied to the draft only; the canvas changes when the draft is
            committed. `revision` must be the draft's current revision.
          responses:
            200:
              description: The draft after the write
            404:
              $ref: '#/components/responses/404'
            409:
              description: The draft changed since `revision`
            422:
              description: An operation failed or produced an invalid definition
        """
        try:
            body = DraftOperationsRequest.model_validate(request.get_json(silent=True))
        except PydanticValidationError as ex:
            # A malformed ops payload is a real failure mode for an agent
            # writing to a draft, and otherwise leaves no trace.
            _report_canvas_error(self, ex, 400, scope="draft_ops")
            return self.response(400, message=_pydantic_errors(ex))
        draft, ops = ApplyCanvasDraftOperationsCommand(
            _draft_token(), body.revision, body.ops
        ).run()
        add_extra_log_payload(canvas_id=draft.canvas_id)
        return self.response(200, result={**draft_payload(draft), "ops": ops})

    @expose("/draft/undo", methods=("POST",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.undo_draft",
        log_to_statsd=False,
        allow_extra_payload=True,
    )
    @_handle_canvas_errors
    def undo_draft(self, *, add_extra_log_payload: LogPayload) -> Response:
        """Step the draft named by the `X-Canvas-Draft` header back one request.
        ---
        post:
          summary: Undo the last change to a canvas draft
          description: >-
            Takes the operations of the most recent request off the draft and
            rebuilds it from the rest, one request at a time. A request that
            changed only a widget's props is a step like any other. Does
            nothing when there is nothing to undo. Rejected with 409 if the
            draft moved on, or if the canvas has changed since the draft
            started, which a rebuild cannot replay against.
          requestBody:
            required: true
            content:
              application/json:
                schema:
                  type: object
                  required: [revision]
                  properties:
                    revision:
                      type: integer
          responses:
            200:
              description: The draft after the step, as the definition response
            400:
              $ref: '#/components/responses/400'
            404:
              $ref: '#/components/responses/404'
            409:
              description: The draft or the canvas changed
        """
        return self._rewind_draft(forward=False, report=add_extra_log_payload)

    @expose("/draft/redo", methods=("POST",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.redo_draft",
        log_to_statsd=False,
        allow_extra_payload=True,
    )
    @_handle_canvas_errors
    def redo_draft(self, *, add_extra_log_payload: LogPayload) -> Response:
        """Put back the request the draft last stepped off.
        ---
        post:
          summary: Redo the last undone change to a canvas draft
          description: >-
            Reapplies the request undo last removed. Any new change to the
            draft discards what was undone, so this does nothing once the
            draft has moved on in another direction.
          requestBody:
            required: true
            content:
              application/json:
                schema:
                  type: object
                  required: [revision]
                  properties:
                    revision:
                      type: integer
          responses:
            200:
              description: The draft after the step, as the definition response
            400:
              $ref: '#/components/responses/400'
            404:
              $ref: '#/components/responses/404'
            409:
              description: The draft or the canvas changed
        """
        return self._rewind_draft(forward=True, report=add_extra_log_payload)

    def _rewind_draft(self, forward: bool, report: LogPayload) -> Response:
        try:
            body = CommitDraftRequest.model_validate(request.get_json(silent=True))
        except PydanticValidationError as ex:
            return self.response(400, message=_pydantic_errors(ex))
        draft = RewindCanvasDraftCommand(
            _draft_token(), body.revision, forward=forward
        ).run()
        report(canvas_id=draft.canvas_id)
        return self.response(200, result=draft_payload(draft))

    @expose("/draft/rebase", methods=("POST",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.rebase_draft",
        log_to_statsd=False,
        allow_extra_payload=True,
    )
    @_handle_canvas_errors
    def rebase_draft(self, *, add_extra_log_payload: LogPayload) -> Response:
        """Carry the draft named by the `X-Canvas-Draft` header onto the canvas.
        ---
        post:
          summary: Rebase a canvas draft onto the latest canvas
          description: >-
            Replays the draft's operations on the canvas as it is published
            now, so a draft whose canvas changed since it started can be
            committed. Operations that no longer apply are left out and listed
            in `dropped`; the rest are kept. Does nothing if the canvas has not
            changed. `revision` must be the draft's current revision.
          requestBody:
            required: true
            content:
              application/json:
                schema:
                  type: object
                  required: [revision]
                  properties:
                    revision:
                      type: integer
          responses:
            200:
              description: The draft after the rebase, as the definition response
            400:
              $ref: '#/components/responses/400'
            404:
              $ref: '#/components/responses/404'
            409:
              description: The draft changed since `revision`
        """
        try:
            body = CommitDraftRequest.model_validate(request.get_json(silent=True))
        except PydanticValidationError as ex:
            return self.response(400, message=_pydantic_errors(ex))
        draft = RebaseCanvasDraftCommand(_draft_token(), body.revision).run()
        add_extra_log_payload(canvas_id=draft.canvas_id)
        return self.response(
            200,
            result={
                **draft_payload(draft),
                "dropped": draft.dropped,
                "unchecked": draft.unchecked,
            },
        )

    @expose("/draft/commit", methods=("POST",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.commit_draft",
        log_to_statsd=False,
        allow_extra_payload=True,
    )
    @_handle_canvas_errors
    def commit_draft(self, *, add_extra_log_payload: LogPayload) -> Response:
        """Publish the draft named by the `X-Canvas-Draft` header.
        ---
        post:
          summary: Commit a canvas draft
          description: >-
            Replays the draft's operations on the canvas and deletes the draft.
            Rejected with 409 for a stale draft revision, or if the canvas or
            a widget the draft changed was saved since the draft started.
            An empty draft closes without a write and returns the published
            revision observed by the command.
          responses:
            200:
              description: The canvas revision after the commit
            404:
              $ref: '#/components/responses/404'
            409:
              description: The draft, canvas, or a changed widget conflicts
            422:
              description: An operation no longer applies
        """
        try:
            body = CommitDraftRequest.model_validate(request.get_json(silent=True))
        except PydanticValidationError as ex:
            return self.response(400, message=_pydantic_errors(ex))
        draft = load_draft(_draft_token())
        # Read before the commit, which deletes the draft.
        add_extra_log_payload(canvas_id=draft.canvas_id)
        result = CommitCanvasDraftCommand(draft.token, body.revision).run()
        return self.response(
            200,
            result={
                "canvasId": draft.canvas_id,
                "revision": result.revision,
            },
        )

    @expose("/draft", methods=("DELETE",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.delete_draft",
        log_to_statsd=False,
        allow_extra_payload=True,
    )
    @_handle_canvas_errors
    def delete_draft(self, *, add_extra_log_payload: LogPayload) -> Response:
        """Discard the draft named by the `X-Canvas-Draft` header.
        ---
        delete:
          summary: Delete a canvas draft
          responses:
            200:
              description: Deleted
            404:
              $ref: '#/components/responses/404'
        """
        # The command returns the draft it discarded, which is what makes a
        # discarded draft attributable to the canvas it was abandoning.
        draft = DeleteCanvasDraftCommand(_draft_token()).run()
        add_extra_log_payload(canvas_id=draft.canvas_id)
        return self.response(200, message="OK")

    @expose("/<id_or_uuid>/placement/<placement_id>/data", methods=("POST",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: (
            f"{self.__class__.__name__}.get_placement_data"
        ),
        log_to_statsd=False,
        include_request_data=False,
    )
    @_handle_canvas_errors
    def get_placement_data(self, id_or_uuid: str, placement_id: str) -> Response:
        """Run a placement's query and return its data.
        ---
        post:
          summary: Get a placement's data
          description: >-
            Runs the query the placement's stored `dataBinding` describes, as
            the caller, narrowed by `runtime_filters` on the binding's source.
            With the `X-Canvas-Draft` header, reads the placement from the
            caller's draft of this canvas; with `X-Canvas-Version`, from that
            version of it, which only its editors can read. Each dataset
            includes the query that ran when the caller can view queries.
          parameters:
          - in: path
            schema:
              type: string
              description: The canvas id or UUID
            name: id_or_uuid
          - in: path
            schema:
              type: string
            name: placement_id
          requestBody:
            content:
              application/json:
                schema:
                  type: object
                  properties:
                    runtime_filters:
                      type: array
                      items:
                        type: object
                        required: [column]
                        allOf:
                          - oneOf:
                              - required: [datasetId]
                              - required: [semanticViewId]
                          - oneOf:
                              - required: [values]
                              - required: [timeRange]
                        properties:
                          datasetId:
                            type: integer
                          semanticViewId:
                            type: integer
                          column:
                            type: string
                          values:
                            type: array
                            items: {}
                          timeRange:
                            type: string
                          semanticSelectionVersion:
                            type: string
                            description: >-
                              For a semantic view, the selection version the
                              filter's column was picked under; a versioned
                              view refuses a filter without its current one.
          responses:
            200:
              description: The placement's datasets
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        type: object
                        properties:
                          datasets:
                            type: array
                            items:
                              type: object
                              properties:
                                name:
                                  type: string
                                row_count:
                                  type: integer
                                inline_data:
                                  type: array
                                  items:
                                    type: object
                                coltypes:
                                  type: object
                                  additionalProperties:
                                    type: integer
                                fields:
                                  type: object
                                  description: >-
                                    Display metadata for selected, unambiguous
                                    datasource fields.
                                  additionalProperties:
                                    type: object
                                    required: [role]
                                    properties:
                                      role:
                                        type: string
                                        enum: [metric, dimension]
                                      verbose_name:
                                        type: string
                                      d3format:
                                        type: string
                                      currency:
                                        type: object
                                        required: [symbol]
                                        properties:
                                          symbol:
                                            type: string
                                            description: >-
                                              ISO code, AUTO, or custom text;
                                              never inferred.
                                          symbolPosition:
                                            type: string
                                query:
                                  type: string
                                language:
                                  type: string
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            404:
              $ref: '#/components/responses/404'
            422:
              $ref: '#/components/responses/422'
        """
        try:
            body = PlacementDataRequest.model_validate(
                request.get_json(silent=True) or {}
            )
        except PydanticValidationError as ex:
            _report_canvas_error(self, ex, 400, scope="placement_data")
            return self.response(400, message=_pydantic_errors(ex))
        token = request.headers.get(DRAFT_TOKEN_HEADER) or None
        try:
            version = UUID(request.headers[VERSION_HEADER])
        except KeyError:
            version = None
        except ValueError as ex:
            _report_canvas_error(self, ex, 400, scope="placement_data")
            return self.response_400(message="Invalid version UUID")
        try:
            data = GetPlacementDataCommand(
                id_or_uuid, placement_id, body.runtime_filters, token, version
            ).run()
        except CanvasQueryFailedError as ex:
            # A failing widget query otherwise leaves no backend trace at all.
            error = ex.error
            if error.reason == "missing_datasource":
                _report_canvas_error(self, ex, 404, scope="placement_data")
                return self.response(404, message=error.message)
            if error.status >= 500:
                logger.warning("Canvas placement query failed", exc_info=True)
            _report_canvas_error(self, ex, error.status, scope="placement_data")
            return self.response(error.status, **error.rest_payload())
        dataset: dict[str, Any] = {
            "name": "main",
            "row_count": len(data.rows),
            "inline_data": data.rows,
            "coltypes": data.coltypes,
            "fields": data.fields,
        }
        # Classic charts gate "View query" on the same permission.
        if data.query and security_manager.can_access("can_view_query", "Dashboard"):
            dataset["query"] = data.query
            dataset["language"] = data.language
        return Response(
            json.dumps(
                {"result": {"datasets": [dataset]}},
                default=json.json_int_dttm_ser,
                ignore_nan=True,
            ),
            status=200,
            mimetype="application/json",
        )

    @expose("/<uuid_str>/versions/", methods=("GET",))
    @protect()
    @safe
    @validate_feature_flags(["VERSION_HISTORY"])
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.list_versions",
        log_to_statsd=False,
    )
    def list_versions(self, uuid_str: str) -> Response:
        """List a canvas' versions.
        ---
        get:
          summary: List the saved versions of a canvas
          description: >-
            Every save of the canvas (a draft commit, a metadata update or a
            restore) is a version. Only the canvas' editors can read them.
          parameters:
          - in: path
            schema:
              type: string
              format: uuid
            name: uuid_str
            description: Canvas UUID
          responses:
            200:
              description: Version history ordered by oldest first
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        type: array
                        items:
                          $ref: '#/components/schemas/VersionListItemSchema'
                      count:
                        type: integer
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            404:
              $ref: '#/components/responses/404'
        """
        return list_versions_endpoint(self, Canvas, uuid_str)

    @expose("/<uuid_str>/versions/<version_uuid_str>/", methods=("GET",))
    @protect()
    @safe
    @validate_feature_flags(["VERSION_HISTORY"])
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.get_version",
        log_to_statsd=False,
    )
    @_handle_canvas_errors
    def get_version(self, uuid_str: str, version_uuid_str: str) -> Response:
        """Get a canvas as a version saved it.
        ---
        get:
          summary: Read-only snapshot of a canvas at a given version
          parameters:
          - in: path
            schema:
              type: string
              format: uuid
            name: uuid_str
            description: Canvas UUID
          - in: path
            schema:
              type: string
              format: uuid
            name: version_uuid_str
            description: Version UUID as returned by the list endpoint
          responses:
            200:
              description: >-
                The canvas' fields at the version, its definition rendered
                like the definition route's response under `rendered`, and a
                `_version` block with the version's metadata. Widgets placed
                by UUID are rendered with their current content; placements
                of widgets deleted since, or that the canvas no longer places
                and the caller may not place, are left out and listed in
                `skippedPlacements`.
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        type: object
                        properties:
                          rendered:
                            type: object
                          _version:
                            $ref: '#/components/schemas/VersionListItemSchema'
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            404:
              $ref: '#/components/responses/404'
            422:
              $ref: '#/components/responses/422'
        """
        try:
            canvas, _ = resolve_endpoint_path_entity(self, Canvas, uuid_str)
        except PathEntityResponseError as exc:
            return exc.response
        try:
            version_uuid = UUID(version_uuid_str)
        except ValueError:
            return self.response_400(message="Invalid version UUID")
        snapshot = version_snapshot(canvas, version_uuid)
        definition = snapshot["definition"]
        snapshot["_version"] = VersionListItemSchema().dump(snapshot["_version"])
        snapshot["rendered"] = {
            "version": definition["version"],
            "revision": snapshot["revision"],
            "definition": definition,
            **resolve_scopes(definition),
            **render_context(definition),
        }
        return set_version_etag_by_uuid(
            self.response(200, result=snapshot),
            Canvas,
            canvas.uuid,
            entity_id=canvas.id,
        )

    @expose("/<uuid_str>/versions/<version_uuid_str>/restore", methods=("POST",))
    @protect()
    @safe
    @validate_feature_flags(["VERSION_HISTORY"])
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: (
            f"{self.__class__.__name__}.restore_version"
        ),
        log_to_statsd=False,
    )
    @_handle_canvas_errors
    def restore_version(self, uuid_str: str, version_uuid_str: str) -> Response:
        """Restore a canvas to an earlier version.
        ---
        post:
          summary: Make an earlier version the canvas' latest one
          description: >-
            The restore is a new save, so no history is lost. Placements of
            widgets deleted since the version, or that the caller may not
            place, are left out and listed in `skippedPlacements`. Open
            drafts of the canvas can no longer be committed.
          parameters:
          - in: path
            schema:
              type: string
              format: uuid
            name: uuid_str
            description: Canvas UUID
          - in: path
            schema:
              type: string
              format: uuid
            name: version_uuid_str
            description: Version UUID as returned by the list endpoint
          - in: header
            schema:
              type: string
            name: If-Match
            required: false
            description: >-
              Optional optimistic-concurrency guard. Pass the ``ETag``
              returned by a prior read of this canvas' version list; the
              restore is refused with 412 if the canvas was saved since.
              Without the header the restore runs unconditionally.
          responses:
            200:
              description: The canvas' revision after the restore
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        type: object
                        properties:
                          revision:
                            type: integer
                          skippedPlacements:
                            type: array
                            items:
                              type: string
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            404:
              $ref: '#/components/responses/404'
            412:
              description: >-
                The canvas was saved since the version identified by the
                request's ``If-Match`` header; nothing was restored. The
                response's ``ETag`` carries the live version: refetch the
                history before retrying, since the same request will fail
                again.
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      message:
                        type: string
            422:
              $ref: '#/components/responses/422'
        """
        try:
            canvas_uuid = UUID(uuid_str)
            version_uuid = UUID(version_uuid_str)
        except ValueError:
            return self.response_400(message="Invalid UUID")
        try:
            result = RestoreCanvasVersionCommand(
                canvas_uuid,
                version_uuid,
                enforce_if_match=is_conditional_write(),
            ).run()
        except StaleEntityError as ex:
            return set_version_etag(
                self.response(412, message=stale_restore_message(Canvas)),
                ex.current_version_uuid,
            )
        return set_version_etag_by_uuid(
            self.response(
                200,
                result={
                    "revision": result.revision,
                    "skippedPlacements": result.skipped_placements,
                },
            ),
            Canvas,
            canvas_uuid,
        )

    @expose("/export/", methods=("GET",))
    @protect()
    @safe
    @statsd_metrics
    @parse_rison(get_export_ids_schema)
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.export",
        log_to_statsd=False,
    )
    def export(self, **kwargs: Any) -> Response:
        """Download canvases as YAML files, with the widgets, theme, charts
        and datasets they reference.
        ---
        get:
          summary: Download canvases as YAML files
          parameters:
          - in: query
            name: q
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/get_export_ids_schema'
          responses:
            200:
              description: Canvas export
              content:
                application/zip:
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
            422:
              $ref: '#/components/responses/422'
            500:
              $ref: '#/components/responses/500'
        """
        # A bundle carries dataset SQL and database metadata a viewer never
        # sees; with ``can_export`` on Public, FAB would serve it
        # unauthenticated.
        if get_user_id() is None:
            return self.response_403()

        requested_ids = kwargs["rison"]
        timestamp = datetime.now().strftime("%Y%m%dT%H%M%S")
        root = f"canvas_export_{timestamp}"
        filename = f"{root}.zip"
        buf = BytesIO()
        with ZipFile(buf, "w") as bundle:
            try:
                for file_name, file_content in ExportCanvasesCommand(
                    requested_ids
                ).run():
                    write_zip_entry(
                        bundle, f"{root}/{file_name}", file_content().encode()
                    )
            except (CanvasNotFoundError, ChartNotFoundError, DatasetNotFoundError):
                # The nested chart and dataset exports hide rows the caller
                # cannot access, so mirror their bare 404 without naming them.
                return self.response_404()
        buf.seek(0)
        return send_export_zip(buf, filename)

    @expose("/import/", methods=("POST",))
    @protect()
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.import_",
        log_to_statsd=False,
        # The form carries secrets.
        include_request_data=False,
    )
    def import_(self) -> Response:
        """Import canvases with their widgets, theme, charts and datasets.

        A canvas whose UUID already exists is updated in place when
        ``overwrite`` is set and the caller may edit it; sharing is never
        imported, so a new canvas belongs to the importer. Related
        databases, datasets, charts and themes are reused rather than
        overwritten unless ``overwrite_all`` is also set.
        ---
        post:
          summary: Import canvases from a ZIP file
          requestBody:
            required: true
            content:
              multipart/form-data:
                schema:
                  type: object
                  properties:
                    formData:
                      description: upload file (ZIP)
                      type: string
                      format: binary
                    passwords:
                      description: >-
                        JSON map of passwords for each featured database in
                        the ZIP file, keyed by its path in the bundle.
                      type: string
                    overwrite:
                      description: overwrite existing canvases and widgets?
                      type: boolean
                    overwrite_all:
                      description: >-
                        overwrite all existing assets within the canvas?
                      type: boolean
                    ignore_unknown_fields:
                      description: >-
                        skip fields this Superset version doesn't recognise;
                        skipped fields are returned in `warnings`
                      type: boolean
                    ssh_tunnel_passwords:
                      description: >-
                        JSON map of passwords for each ssh_tunnel associated
                        to a featured database in the ZIP file, keyed by its
                        path in the bundle.
                      type: string
                    ssh_tunnel_private_keys:
                      description: >-
                        JSON map of private_keys for each ssh_tunnel
                        associated to a featured database in the ZIP file,
                        keyed by its path in the bundle.
                      type: string
                    ssh_tunnel_private_key_passwords:
                      description: >-
                        JSON map of private_key_passwords for each ssh_tunnel
                        associated to a featured database in the ZIP file,
                        keyed by its path in the bundle.
                      type: string
                    encrypted_extra_secrets:
                      description: >-
                        JSON map of sensitive values for
                        masked_encrypted_extra fields, keyed by file path
                        in the bundle.
                      type: string
          responses:
            200:
              description: Canvas import result
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      message:
                        type: string
                      warnings:
                        description: >-
                          import warnings: fields skipped because this
                          Superset version doesn't recognise them, as
                          `<file>: <field path>`, and references that
                          could not be resolved here (a deleted chart,
                          dataset or saved widget, say) kept as
                          placeholders, as full sentences
                        type: array
                        items:
                          type: string
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            422:
              $ref: '#/components/responses/422'
            500:
              $ref: '#/components/responses/500'
        """
        upload = request.files.get("formData")
        if not upload:
            return self.response_400()
        if is_zipfile(upload):
            with open_import_bundle(upload) as bundle:
                contents = get_contents_from_bundle(bundle)
        else:
            upload.seek(0)
            contents = {upload.filename: upload.read()}

        if not contents:
            raise NoValidFilesFoundError()

        command = ImportCanvasesCommand(
            contents,
            passwords=parse_json_form_field("passwords"),
            overwrite=request.form.get("overwrite") == "true",
            overwrite_all=parse_boolean_string(
                request.form.get("overwrite_all", "false")
            ),
            ignore_unknown_fields=parse_boolean_string(
                request.form.get("ignore_unknown_fields", "false")
            ),
            ssh_tunnel_passwords=parse_json_form_field("ssh_tunnel_passwords"),
            ssh_tunnel_private_keys=parse_json_form_field("ssh_tunnel_private_keys"),
            # The form field is ``ssh_tunnel_private_key_passwords``, as
            # on every other import endpoint and in the import modal;
            # only the import command's keyword keeps the shorter name.
            ssh_tunnel_priv_key_passwords=parse_json_form_field(
                "ssh_tunnel_private_key_passwords"
            ),
            encrypted_extra_secrets=parse_json_form_field("encrypted_extra_secrets"),
        )
        try:
            command.run()
        except CommandException as ex:
            return command_exception_response(ex)
        return self.response(200, message="OK", warnings=command.warnings)

    @expose("/schema", methods=("GET",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.get_schema",
        log_to_statsd=False,
    )
    def get_schema(self) -> Response:
        """Get the canvas definition contract.
        ---
        get:
          summary: Get the canvas definition schema and widget behavior
          description: >-
            JSON Schemas for the definition, its operations and grid placement,
            plus how each registered widget takes part in a canvas: nesting,
            child layout and filter roles. A widget's props schema is served
            by the widget API.
          responses:
            200:
              description: The canvas contract
            401:
              $ref: '#/components/responses/401'
        """
        return self.response(
            200,
            result={
                "version": DEFINITION_VERSION,
                "definition": CanvasDefinition.model_json_schema(by_alias=True),
                "operation": TypeAdapter(Operation).json_schema(by_alias=True),
                "gridPlacement": GridPlacement.model_json_schema(by_alias=True),
                "widgets": [describe_widget(w) for w in get_widget_types().values()],
            },
        )
