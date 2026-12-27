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
# pylint: disable=too-many-lines
import logging
from collections.abc import Callable
from contextvars import ContextVar
from datetime import datetime
from io import BytesIO
from typing import Any, cast, ClassVar, Optional
from zipfile import is_zipfile, ZipFile

from flask import current_app, redirect, request, Response, url_for
from flask_appbuilder import permission_name
from flask_appbuilder.api import (
    expose,
    merge_response_func,
    protect,
    rison as parse_rison,
    safe,
)
from flask_appbuilder.const import (
    API_DESCRIPTION_COLUMNS_RIS_KEY,
    API_LABEL_COLUMNS_RIS_KEY,
    API_LIST_COLUMNS_RIS_KEY,
    API_LIST_TITLE_RIS_KEY,
    API_ORDER_COLUMNS_RIS_KEY,
    API_SELECT_COLUMNS_RIS_KEY,
    API_SELECT_SEL_COLUMNS_RIS_KEY,
)
from flask_appbuilder.hooks import before_request
from flask_appbuilder.models.sqla.interface import SQLAInterface
from flask_babel import ngettext
from marshmallow import Schema, ValidationError
from sqlalchemy import asc, case, desc
from sqlalchemy.orm import Query
from sqlalchemy.orm.util import AliasedClass
from werkzeug.wrappers import Response as WerkzeugResponse
from werkzeug.wsgi import FileWrapper

from superset import is_feature_enabled
from superset.charts.filters import (
    ChartAllTextFilter,
    ChartCertifiedFilter,
    ChartCreatedByMeFilter,
    ChartDatasourceFilter,
    ChartDeletedRecencyFilter,
    ChartDeletedStateFilter,
    ChartEditableFilter,
    ChartFavoriteFilter,
    ChartFilter,
    ChartHasCreatedByFilter,
    ChartOwnedCreatedFavoredByMeFilter,
    ChartTagIdFilter,
    ChartTagNameFilter,
)
from superset.charts.matrixify import get_matrixify_dimension_columns
from superset.charts.schemas import (
    chart_get_list_schema,
    CHART_SCHEMAS,
    ChartCacheWarmUpRequestSchema,
    ChartGetResponseSchema,
    ChartPostSchema,
    ChartPutSchema,
    get_delete_ids_schema,
    get_export_ids_schema,
    get_fav_star_ids_schema,
    openapi_spec_methods_override,
    screenshot_query_schema,
    thumbnail_query_schema,
)
from superset.commands.chart.create import CreateChartCommand
from superset.commands.chart.delete import DeleteChartCommand
from superset.commands.chart.exceptions import (
    ChartAccessDeniedError,
    ChartCreateFailedError,
    ChartDeleteFailedError,
    ChartForbiddenError,
    ChartInvalidError,
    ChartNotFoundError,
    ChartQueryContextBasisChangedError,
    ChartRestoreFailedError,
    ChartUpdateFailedError,
    DashboardsForbiddenError,
)
from superset.commands.chart.export import ExportChartsCommand
from superset.commands.chart.fave import AddFavoriteChartCommand
from superset.commands.chart.importers.dispatcher import ImportChartsCommand
from superset.commands.chart.restore import RestoreChartCommand
from superset.commands.chart.unfave import DelFavoriteChartCommand
from superset.commands.chart.update import UpdateChartCommand
from superset.commands.chart.warm_up_cache import ChartWarmUpCacheCommand
from superset.commands.dataset.exceptions import DatasetNotFoundError
from superset.commands.exceptions import CommandException, TagForbiddenError
from superset.commands.importers.exceptions import (
    IncorrectFormatError,
    NoValidFilesFoundError,
)
from superset.commands.importers.v1.utils import (
    get_contents_from_bundle,
    open_import_bundle,
)
from superset.commands.purge import SoftDeleteBinding
from superset.constants import (
    MODEL_API_RW_METHOD_PERMISSION_MAP,
    RouteMethod,
    SKIP_VISIBILITY_FILTER_CLASSES,
)
from superset.daos.chart import ChartDAO
from superset.daos.datasource import Datasource, DatasourceDAO
from superset.daos.exceptions import DatasourceNotFound, DatasourceTypeNotSupportedError
from superset.dashboards.filters import DashboardAccessFilter
from superset.datasource.api import column_values_response
from superset.exceptions import (
    ScreenshotImageNotAvailableException,
    SupersetSecurityException,
)
from superset.extensions import db, event_logger, security_manager
from superset.models.dashboard import Dashboard, dashboard_slices
from superset.models.slice import Slice
from superset.security.manager import (
    attach_extra_editors,
    attach_extra_editors_to_rows,
)
from superset.semantic_layers.access import (
    is_semantic_image_unavailable,
    semantic_image_refusal_message,
    SemanticLayersDisabledError,
)
from superset.semantic_layers.import_export import SemanticReferenceError
from superset.subjects.filters import (
    FilterRelatedSubjects,
    subject_type_filter,
)
from superset.tasks.thumbnails import cache_chart_thumbnail
from superset.tasks.utils import get_current_user
from superset.utils import json
from superset.utils.core import (
    DatasourceType,
    parse_boolean_string,
    send_export_zip,
    write_zip_entry,
)
from superset.utils.screenshots import (
    ChartScreenshot,
    DEFAULT_CHART_WINDOW_SIZE,
    ScreenshotCachePayload,
)
from superset.utils.urls import get_url_path
from superset.versioning.api_helpers import (
    current_entity_etag_uuid,
    current_entity_version_info,
    get_version_endpoint,
    list_versions_endpoint,
    restore_version_endpoint,
)
from superset.versioning.etag import set_version_etag
from superset.versioning.schemas import VersionListItemSchema
from superset.views.base_api import (
    BaseSupersetModelRestApi,
    parse_json_form_field,
    RelatedFieldFilter,
    requires_form_data,
    requires_json,
    statsd_metrics,
    validate_feature_flags,
)
from superset.views.error_handling import (
    command_exception_response,
    handle_metadata_db_error,
)
from superset.views.filters import (
    BaseFilterRelatedUsers,
    FilterRelatedUsers,
    scope_query_to_restore_audience,
    SoftDeleteApiMixin,
)

logger = logging.getLogger(__name__)

_CHART_PURGE_BINDING = SoftDeleteBinding(
    dao=ChartDAO,
    not_found=ChartNotFoundError,
    forbidden=ChartForbiddenError,
    delete_failed=ChartDeleteFailedError,
)

_viz_type_order: ContextVar[dict[str, int] | None] = ContextVar(
    "chart_viz_type_order", default=None
)


# Nested ``dashboards`` fields the caller requested when it opted into
# archived dashboards; ``None`` when it did not opt in.
_include_archived_dashboards: ContextVar[frozenset[str] | None] = ContextVar(
    "chart_include_archived_dashboards", default=None
)
_ARCHIVED_DASHBOARD_FIELDS = ("id", "dashboard_title")


class ChartSQLAInterface(SQLAInterface):
    """Chart model interface with request-scoped display viz type ordering."""

    def apply_order_by(
        self,
        query: Query,
        order_column: str,
        order_direction: str,
        aliases_mapping: dict[str, AliasedClass] | None = None,
        bypass_many_to_many: bool = False,
        add_pk: bool = False,
    ) -> Query:
        viz_type_order = _viz_type_order.get()
        if order_column != "viz_type" or not viz_type_order:
            return super().apply_order_by(
                query,
                order_column,
                order_direction,
                aliases_mapping=aliases_mapping,
                bypass_many_to_many=bypass_many_to_many,
                add_pk=add_pk,
            )

        order_expression = case(
            viz_type_order,
            value=Slice.viz_type,
            else_=len(viz_type_order),
        )
        direction = asc if order_direction == "asc" else desc
        order_by_columns = [direction(order_expression), direction(Slice.viz_type)]
        primary_key = self.get_pk()
        if add_pk and primary_key is not None:
            order_by_columns.append(direction(primary_key))
        return query.order_by(*order_by_columns)


class ChartRestApi(SoftDeleteApiMixin, BaseSupersetModelRestApi):
    datamodel = ChartSQLAInterface(Slice)

    restore_command_cls: ClassVar[type[RestoreChartCommand]] = RestoreChartCommand
    soft_delete_not_found_errors: ClassVar[tuple[type[Exception], ...]] = (
        ChartNotFoundError,
    )
    soft_delete_forbidden_errors: ClassVar[tuple[type[Exception], ...]] = (
        ChartForbiddenError,
    )
    restore_failed_errors: ClassVar[tuple[type[Exception], ...]] = (
        ChartRestoreFailedError,
    )
    soft_delete_logger: ClassVar[logging.Logger] = logger
    purge_binding: ClassVar[SoftDeleteBinding] = _CHART_PURGE_BINDING
    purge_failed_errors: ClassVar[tuple[type[Exception], ...]] = (
        ChartDeleteFailedError,
    )

    resource_name = "chart"
    allow_browser_login = True

    @before_request(only=["thumbnail", "screenshot", "cache_screenshot"])
    def ensure_thumbnails_enabled(self) -> Optional[Response]:
        if not is_feature_enabled("THUMBNAILS"):
            return self.response_404()
        return None

    include_route_methods = RouteMethod.REST_MODEL_VIEW_CRUD_SET | {
        RouteMethod.EXPORT,
        RouteMethod.IMPORT,
        RouteMethod.RELATED,
        "bulk_delete",  # not using RouteMethod since locally defined
        "restore",
        "purge",
        "viz_types",
        "deck_layers",
        "matrixify_values",
        "favorite_status",
        "add_favorite",
        "remove_favorite",
        "thumbnail",
        "screenshot",
        "cache_screenshot",
        "warm_up_cache",
        "list_versions",
        "get_version",
        "activity",
        "restore_version",
    }
    class_permission_name = "Chart"
    # Custom methods (``restore``) need an explicit entry; FAB's @protect()
    # decorator falls back to ``can_<method>_<class>`` (i.e.
    # ``can_restore_Chart``) when the mapping is missing, which standard
    # roles don't carry. Mirrors the permission model documented for
    # ``DELETE`` / ``bulk_delete``: endpoint-level ``can_write`` plus
    # resource-level ``raise_for_ownership``. See themes/api.py for the
    # established pattern.
    method_permission_name = {
        **MODEL_API_RW_METHOD_PERMISSION_MAP,
        "restore": "write",
        "restore_version": "write",
        "purge": "write",
        # Reuses the same "can_read on Chart" permission as ``get``, so any
        # principal (including an embedded guest) who can already fetch a
        # single chart's metadata can resolve a Multiple Layers container's
        # declared layers too.
        "deck_layers": "read",
        # Likewise: a viewer who can render the chart may learn which of its
        # Matrixify axis values their own row-level security lets through.
        "matrixify_values": "read",
    }

    list_columns = [
        "is_managed_externally",
        "certified_by",
        "certification_details",
        "cache_timeout",
        "changed_by.first_name",
        "changed_by.last_name",
        "changed_by.id",
        "changed_by_name",
        "changed_on_delta_humanized",
        "changed_on_dttm",
        "changed_on_utc",
        "created_by.first_name",
        "created_by.id",
        "created_by.last_name",
        "created_by_name",
        "created_on_delta_humanized",
        "datasource_id",
        "datasource_name_text",
        "datasource_type",
        "datasource_url",
        "description",
        "description_markeddown",
        "edit_url",
        "form_data",
        "id",
        "last_saved_at",
        "last_saved_by.id",
        "last_saved_by.first_name",
        "last_saved_by.last_name",
        "editors.id",
        "editors.label",
        "editors.type",
        "viewers.id",
        "viewers.label",
        "viewers.type",
        "dashboards.id",
        "dashboards.dashboard_title",
        "params",
        "slice_name",
        "localized_name",
        "slice_url",
        "table.default_endpoint",
        "table.table_name",
        "thumbnail_url",
        "url",
        "viz_type",
        "tags.id",
        "tags.name",
        "tags.type",
        "uuid",
    ]
    list_select_columns = list_columns + [
        "changed_by_fk",
        "changed_on",
        "created_on",
        "table.schema",
        "table.database_id",
        "table.catalog",
    ]
    order_columns = [
        "changed_by.first_name",
        "changed_on_delta_humanized",
        "datasource_id",
        "datasource_name",
        # Exposed so the Recently-Deleted view can sort archived charts by
        # deletion time.
        "deleted_at",
        "last_saved_at",
        "last_saved_by.id",
        "last_saved_by.first_name",
        "last_saved_by.last_name",
        "slice_name",
        "viz_type",
    ]
    search_columns = [
        "created_by",
        "changed_by",
        "last_saved_at",
        "last_saved_by",
        "datasource_id",
        "datasource_name",
        "datasource_type",
        # Exposed so the Recently-Deleted view can filter archived charts by a
        # deletion-time cutoff (e.g. ``deleted_at`` ``gt`` cutoff).
        "deleted_at",
        "description",
        "id",
        "uuid",
        "editors",
        "dashboards",
        "slice_name",
        "viz_type",
        "tags",
        "uuid",
    ]
    base_order = ("changed_on", "desc")
    base_filters = [["id", ChartFilter, lambda: []]]
    search_filters = {
        "deleted_at": [ChartDeletedRecencyFilter],
        "id": [
            ChartFavoriteFilter,
            ChartCertifiedFilter,
            ChartEditableFilter,
            ChartDeletedStateFilter,
            ChartOwnedCreatedFavoredByMeFilter,
        ],
        "slice_name": [ChartAllTextFilter],
        "datasource_id": [ChartDatasourceFilter],
        "created_by": [ChartHasCreatedByFilter, ChartCreatedByMeFilter],
        "tags": [ChartTagNameFilter, ChartTagIdFilter],
    }
    # Will just affect _info endpoint
    edit_columns = ["slice_name"]
    add_columns = edit_columns

    add_model_schema = ChartPostSchema()
    edit_model_schema = ChartPutSchema()
    chart_get_response_schema = ChartGetResponseSchema()

    openapi_spec_tag = "Charts"
    """ Override the name set for this collection of endpoints """
    # Annotated as a variable-length tuple (matching the declaration in
    # BaseSupersetApi) so subclasses can extend it with their own schemas
    # without tripping mypy's override check on an inferred fixed-length type.
    openapi_spec_component_schemas: tuple[type[Schema], ...] = CHART_SCHEMAS + (
        VersionListItemSchema,
    )

    apispec_parameter_schemas = {
        "chart_get_list_schema": chart_get_list_schema,
        "screenshot_query_schema": screenshot_query_schema,
        "get_delete_ids_schema": get_delete_ids_schema,
        "get_export_ids_schema": get_export_ids_schema,
        "get_fav_star_ids_schema": get_fav_star_ids_schema,
    }
    """ Add extra schemas to the OpenAPI components schema section """
    openapi_spec_methods = openapi_spec_methods_override
    """ Overrides GET methods OpenApi descriptions """

    order_rel_fields = {
        "slices": ("slice_name", "asc"),
        "editors": ("label", "asc"),
        "viewers": ("label", "asc"),
    }
    text_field_rel_fields = {
        "editors": "label",
        "viewers": "label",
    }
    base_related_field_filters = {
        "created_by": [["id", BaseFilterRelatedUsers, lambda: []]],
        "changed_by": [["id", BaseFilterRelatedUsers, lambda: []]],
        "editors": [
            ["type", subject_type_filter("SUBJECTS_RELATED_TYPES_CHARTS"), lambda: []]
        ],
        "viewers": [
            ["type", subject_type_filter("SUBJECTS_RELATED_TYPES_CHARTS"), lambda: []]
        ],
    }
    related_field_filters = {
        "created_by": RelatedFieldFilter("first_name", FilterRelatedUsers),
        "changed_by": RelatedFieldFilter("first_name", FilterRelatedUsers),
        "editors": RelatedFieldFilter("label", FilterRelatedSubjects),
        "viewers": RelatedFieldFilter("label", FilterRelatedSubjects),
    }

    allowed_rel_fields = {
        "created_by",
        "changed_by",
        "editors",
        "viewers",
    }
    extra_fields_rel_fields = {
        "editors": ["type", "active", "secondary_label", "img"],
        "viewers": ["type", "active", "secondary_label", "img"],
    }

    @expose("/<id_or_uuid>", methods=["GET"])
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.get",
        log_to_statsd=False,
    )
    @handle_metadata_db_error
    def get(self, id_or_uuid: str) -> Response:
        """Gets a chart
        ---
        get:
          description: >-
            Get a chart
          parameters:
          - in: path
            schema:
              type: string
            name: id_or_uuid
            description: Either the id of the chart, or its uuid
          responses:
            200:
              description: Chart
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        $ref: '#/components/schemas/ChartGetResponseSchema'
            302:
              description: Redirects to the current digest
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            404:
              $ref: '#/components/responses/404'
        """
        # pylint: disable=arguments-differ
        try:
            dash = ChartDAO.get_by_id_or_uuid(id_or_uuid)
            result = self.chart_get_response_schema.dump(dash)
            if resolver := current_app.config.get("EXTRA_OWNERS_RESOLVER"):
                result["extra_owners"] = resolver(dash)
            attach_extra_editors(result, dash)

            return set_version_etag(
                self.response(200, result=result),
                current_entity_etag_uuid(Slice, dash.id, dash.uuid),
            )
        except ChartNotFoundError:
            return self.response_404()

    def pre_get_list(self, data: dict[str, Any]) -> None:
        """Attach extra editors and optionally accessible archived dashboards."""
        super().pre_get_list(data)
        attach_extra_editors_to_rows(data, Slice)
        fields = _include_archived_dashboards.get()
        if fields and is_feature_enabled("SOFT_DELETE"):
            self._append_archived_dashboards(data, fields)

    def _requested_dashboard_fields(self, args: dict[str, Any]) -> frozenset[str]:
        """Nested ``dashboards`` fields FAB will serialize for this request.

        Mirrors FAB's ``_handle_columns_args`` + ``get_list_headless``: the
        explicit selection (``select_columns`` or ``columns``; both nonempty
        is a 400 before this matters) is pruned to ``list_columns``, and an
        empty pruned selection falls back to the default list schema.
        """
        requested = (
            args.get(API_SELECT_SEL_COLUMNS_RIS_KEY)
            or args.get(API_SELECT_COLUMNS_RIS_KEY)
            or []
        )
        pruned = [column for column in requested if column in self.list_columns]
        return frozenset(
            column.split(".", 1)[1]
            for column in pruned or self.list_columns
            if column.startswith("dashboards.")
        )

    @staticmethod
    def _append_archived_dashboards(
        data: dict[str, Any], fields: frozenset[str]
    ) -> None:
        """Mark serialized dashboards live and append archived memberships.

        Reads ``dashboard_slices`` directly (never ``Slice``, whose list-scoped
        bypass is already released) in one projection over the page's chart
        IDs. The Dashboard visibility skip is attached to this statement only,
        so no session state changes and no Dashboard entity is loaded.
        Archived dashboards must pass both normal dashboard read access and
        the archive enumeration audience.
        """
        rows: list[dict[str, Any]] = data.get("result", [])
        ids: list[int] = data.get("ids", [])
        # Guests never enumerate archives (``is_editor`` denies them outright);
        # deny explicitly rather than relying on a guest having no user id.
        if security_manager.is_guest_user():
            return
        eligible_rows = [
            (row, row_id)
            for row, row_id in zip(rows, ids, strict=False)
            if "dashboards" in row
        ]
        if not eligible_rows:
            return
        query = (
            db.session.query(
                dashboard_slices.c.slice_id,
                Dashboard.id,
                Dashboard.dashboard_title,
            )
            .select_from(dashboard_slices)
            .join(Dashboard, Dashboard.id == dashboard_slices.c.dashboard_id)
            .filter(
                dashboard_slices.c.slice_id.in_([row_id for _, row_id in eligible_rows])
            )
            .filter(Dashboard.deleted_at.is_not(None))
            .execution_options(**{SKIP_VISIBILITY_FILTER_CLASSES: {Dashboard}})
        )
        query = DashboardAccessFilter("id", SQLAInterface(Dashboard)).apply(query, None)
        query = scope_query_to_restore_audience(query, Dashboard, "only")
        query = query.order_by(
            dashboard_slices.c.slice_id, Dashboard.dashboard_title, Dashboard.id
        )
        archived: dict[int, list[dict[str, Any]]] = {}
        for slice_id, dashboard_id, title in query.all():
            values = {"id": dashboard_id, "dashboard_title": title}
            archived.setdefault(slice_id, []).append(
                {
                    **{
                        field: values[field]
                        for field in _ARCHIVED_DASHBOARD_FIELDS
                        if field in fields
                    },
                    "archived": True,
                }
            )
        for row, row_id in eligible_rows:
            row["dashboards"] = [
                {**dashboard, "archived": False} for dashboard in row["dashboards"]
            ] + archived.get(row_id, [])

    @expose("/", methods=("GET",))
    @protect()
    @safe
    @permission_name("get")
    @parse_rison(chart_get_list_schema)
    @merge_response_func(
        BaseSupersetModelRestApi.merge_order_columns, API_ORDER_COLUMNS_RIS_KEY
    )
    @merge_response_func(
        BaseSupersetModelRestApi.merge_list_label_columns, API_LABEL_COLUMNS_RIS_KEY
    )
    @merge_response_func(
        BaseSupersetModelRestApi.merge_description_columns,
        API_DESCRIPTION_COLUMNS_RIS_KEY,
    )
    @merge_response_func(
        BaseSupersetModelRestApi.merge_list_columns, API_LIST_COLUMNS_RIS_KEY
    )
    @merge_response_func(
        BaseSupersetModelRestApi.merge_list_title, API_LIST_TITLE_RIS_KEY
    )
    def get_list(self, **kwargs: Any) -> Response:
        """Get a list of charts.
        ---
        get:
          summary: Get a list of charts
          parameters:
          - in: query
            name: q
            description: >-
              Rison-encoded list query. viz_type_order may contain up to 256
              unique visualization type slugs, each at most 250 characters,
              in the display-name order to use when sorting by viz_type.
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/chart_get_list_schema'
          responses:
            200:
              description: Charts
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      ids:
                        type: array
                        items:
                          type: integer
                      count:
                        type: integer
                      result:
                        type: array
                        items:
                          allOf:
                          - $ref: >-
                              #/components/schemas/{{self.__class__.__name__}}.get_list
                          - type: object
                            properties:
                              dashboards:
                                type: array
                                items:
                                  type: object
                                  properties:
                                    archived:
                                      type: boolean
                                      description: >-
                                        Present when archived dashboard expansion
                                        is enabled for the request. True for
                                        archived dashboards; false for live ones.
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            422:
              $ref: '#/components/responses/422'
            500:
              $ref: '#/components/responses/500'
        """
        return self.get_list_headless(**kwargs)

    def get_list_headless(self, **kwargs: Any) -> Response:
        """Scope dashboard expansion and display ordering to this list request."""
        args = kwargs.get("rison", {})
        archived_token = _include_archived_dashboards.set(
            self._requested_dashboard_fields(args)
            if args.get("include_archived_dashboards", False)
            else None
        )
        try:
            viz_types = args.get("viz_type_order")
            if args.get("order_column") != "viz_type" or not viz_types:
                return super().get_list_headless(**kwargs)

            token = _viz_type_order.set(
                {viz_type: index for index, viz_type in enumerate(viz_types)}
            )
            try:
                return super().get_list_headless(**kwargs)
            finally:
                _viz_type_order.reset(token)
        finally:
            _include_archived_dashboards.reset(archived_token)

    @expose("/<pk>/deck_layers/", methods=("GET",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.deck_layers",
        log_to_statsd=False,
    )
    def deck_layers(self, pk: int) -> Response:
        """Gets the sub-layer charts declared by a deck.gl Multiple Layers chart
        ---
        get:
          summary: >-
            Get the sub-layer charts declared by a deck.gl Multiple Layers chart
          description: >-
            Multiple Layers charts (viz_type "deck_multi") reference other
            saved charts as layers via their `deck_slices` config, but those
            layer charts typically sit on no dashboard of their own, so a
            per-layer `GET /api/v1/chart/<id>` can 404 for a principal
            (e.g. an embedded guest) who is only entitled to the container.
            This endpoint gates on the container chart and resolves the
            layers it declares, mirroring the access the legacy explore_json
            pipeline granted server-side.
          parameters:
          - in: path
            schema:
              type: integer
            name: pk
            description: The id of the Multiple Layers container chart
          responses:
            200:
              description: The container's declared layer charts
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        type: array
                        items:
                          type: object
                          properties:
                            slice_id:
                              type: integer
                            viz_type:
                              type: string
                            params:
                              type: string
                            datasource_id:
                              type: integer
                            datasource_type:
                              type: string
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            404:
              $ref: '#/components/responses/404'
            500:
              $ref: '#/components/responses/500'
        """
        try:
            container = ChartDAO.get_by_id_or_uuid(str(pk))
        except ChartNotFoundError:
            return self.response_404()

        try:
            container_params = json.loads(container.params or "{}")
        except (TypeError, ValueError):
            container_params = {}

        deck_slice_ids = [
            slice_id
            for slice_id in container_params.get("deck_slices", [])
            if isinstance(slice_id, int)
        ]
        if not deck_slice_ids:
            return self.response(200, result=[])

        # The container's own access has already been checked above. Layer
        # charts sit on no dashboard of their own, so for an embedded guest
        # (the intended use case, mirroring what the legacy explore_json
        # pipeline granted server-side) they are resolved without the base
        # filter. An ordinary logged-in principal is not entitled to read an
        # arbitrary chart's params/datasource just by naming it in a
        # container they can edit, so the base filter still applies to them:
        # a referenced layer they can't otherwise read is silently omitted
        # below rather than leaked.
        layers = ChartDAO.find_by_ids(
            deck_slice_ids, skip_base_filter=security_manager.is_guest_user()
        )
        layers_by_id = {layer.id: layer for layer in layers}
        result = [
            {
                "slice_id": slice_id,
                "viz_type": layers_by_id[slice_id].viz_type,
                "params": layers_by_id[slice_id].params,
                "datasource_id": layers_by_id[slice_id].datasource_id,
                "datasource_type": layers_by_id[slice_id].datasource_type,
            }
            for slice_id in deck_slice_ids
            if slice_id in layers_by_id
        ]
        return self.response(200, result=result)

    @expose("/<pk>/matrixify_values/<column_name>/", methods=("GET",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: (
            f"{self.__class__.__name__}.matrixify_values"
        ),
        log_to_statsd=False,
    )
    def matrixify_values(self, pk: int, column_name: str) -> Response:
        """Gets the values of a Matrixify axis column the current viewer may see
        ---
        get:
          summary: >-
            Get the values of a chart's Matrixify axis column the current
            viewer may see
          description: >-
            A Matrixify (subplot grid) chart stores the values of its row and
            column axes in its params at design time, so they reflect the
            author's row-level security, not the viewer's. This endpoint
            returns the distinct values of one axis column under the
            requesting viewer's row-level security, so the client can drop
            stored values the viewer is not entitled to before it builds the
            grid. It gates on access to the chart itself (directly, through
            an embedded guest token, or through `dashboard_id` for a listed
            viewer of a published dashboard), and only serves columns the
            chart's own Matrixify axes name.
          parameters:
          - in: path
            schema:
              type: integer
            name: pk
            description: The id of the Matrixify chart
          - in: path
            schema:
              type: string
            name: column_name
            description: A column one of the chart's Matrixify axes splits on
          - in: query
            schema:
              type: integer
            name: dashboard_id
            description: >-
              The dashboard the chart is rendered on, for viewers whose access
              to the chart comes from the dashboard rather than its dataset
          - in: query
            schema:
              type: boolean
            name: force
            description: Bypass the column-values cache
          responses:
            200:
              description: The axis values the viewer may see
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        type: array
                        items:
                          oneOf:
                            - type: string
                            - type: integer
                            - type: number
                            - type: boolean
                            - type: object
                      limit:
                        type: integer
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            404:
              $ref: '#/components/responses/404'
            500:
              $ref: '#/components/responses/500'
        """
        chart = db.session.query(Slice).filter(Slice.id == pk).one_or_none()
        if chart is None:
            return self.response_404()

        try:
            datasource = DatasourceDAO.get_datasource(
                DatasourceType(chart.datasource_type), chart.datasource_id
            )
        except (
            ValueError,
            DatasourceNotFound,
            DatasourceTypeNotSupportedError,
            SemanticLayersDisabledError,
        ):
            return self.response_404()

        if not self._can_read_matrixify_values(
            chart, datasource, request.args.get("dashboard_id", type=int)
        ):
            return self.response_404()

        try:
            params = json.loads(chart.params or "{}")
        except (TypeError, ValueError):
            params = {}
        if column_name not in get_matrixify_dimension_columns(params):
            return self.response_400(
                message=f"Column {column_name} is not a Matrixify axis of this chart"
            )

        try:
            security_manager.raise_for_unsupported_guest_rls(datasource)
            return column_values_response(
                self, datasource, chart.datasource_type, column_name
            )
        except SupersetSecurityException as ex:
            return self.response(403, message=ex.message, errors=[ex.to_dict()])

    @staticmethod
    def _can_read_matrixify_values(
        chart: Slice, datasource: Datasource, dashboard_id: Optional[int]
    ) -> bool:
        """
        Whether the current principal may query this chart's data.

        Mirrors the entitlements a chart-data request for the chart accepts:
        access to its datasource, the chart-level promiscuous grant, the
        dashboard-level promiscuous grant when the request is bound to a
        dashboard the chart is on, or an embedded guest token naming one of
        its dashboards. Owning or viewing the chart alone is not enough, as
        it is not enough to load the chart's data.
        """
        if security_manager.is_guest_user():
            return security_manager.can_access_chart(chart)
        try:
            datasource.raise_for_access()
            return True
        except SupersetSecurityException:
            pass
        if security_manager.has_promiscuous_chart_access(chart):
            return True
        if dashboard_id is None:
            return False
        dashboard = (
            db.session.query(Dashboard)
            .filter(Dashboard.id == dashboard_id)
            .one_or_none()
        )
        return bool(
            dashboard
            and chart in dashboard.slices
            and security_manager.has_promiscuous_dashboard_access(dashboard)
            and security_manager.can_access_dashboard(dashboard)
        )

    @expose("/", methods=("POST",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.post",
        log_to_statsd=False,
        allow_extra_payload=True,
    )
    @requires_json
    def post(
        self,
        add_extra_log_payload: Callable[..., None] = lambda **kwargs: None,
    ) -> Response:
        """Create a new chart.
        ---
        post:
          summary: Create a new chart
          requestBody:
            description: Chart schema
            required: true
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/{{self.__class__.__name__}}.post'
          responses:
            201:
              description: Chart added
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      id:
                        type: number
                      result:
                        $ref: '#/components/schemas/{{self.__class__.__name__}}.post'
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            422:
              $ref: '#/components/responses/422'
            500:
              $ref: '#/components/responses/500'
        """
        try:
            item = self.add_model_schema.load(request.json)
        # This validates custom Schema with custom validations
        except ValidationError as error:
            return self.response_400(message=error.messages)
        try:
            new_model = CreateChartCommand(item).run()
            # The id only exists once the command has run, so the event
            # logger cannot derive it from the route.
            add_extra_log_payload(slice_id=new_model.id)
            return self.response(201, id=new_model.id, result=item, uuid=new_model.uuid)
        except DashboardsForbiddenError as ex:
            return self.response(ex.status, message=ex.message)
        except ChartForbiddenError:
            return self.response_403()
        except ChartInvalidError as ex:
            return self.response_422(message=ex.normalized_messages())
        except ChartCreateFailedError as ex:
            logger.error(
                "Error creating model %s: %s",
                self.__class__.__name__,
                str(ex),
                exc_info=True,
            )
            return self.response_422(message=str(ex))

    @expose("/<pk>", methods=("PUT",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.put",
        log_to_statsd=False,
    )
    @requires_json
    def put(self, pk: int) -> Response:
        """Update a chart.
        ---
        put:
          summary: Update a chart
          parameters:
          - in: path
            schema:
              type: integer
            name: pk
          requestBody:
            description: Chart schema
            required: true
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/{{self.__class__.__name__}}.put'
          responses:
            200:
              description: Chart changed
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      id:
                        type: number
                      result:
                        $ref: '#/components/schemas/{{self.__class__.__name__}}.put'
                      old_version:
                        type: integer
                        nullable: true
                        description: >-
                          0-based version_number of the live row before this
                          update. Unstable under retention pruning — see
                          old_transaction_id for a stable identifier.
                      new_version:
                        type: integer
                        nullable: true
                        description: >-
                          0-based version_number of the newly-live row after
                          this update. Can equal old_version when no
                          versioned column changed, or when retention
                          pruning dropped an older closed row in the same
                          commit.
                      old_transaction_id:
                        type: integer
                        nullable: true
                        description: Continuum transaction_id of the live
                          row before this update. Stable across pruning.
                      new_transaction_id:
                        type: integer
                        nullable: true
                        description: Continuum transaction_id of the live
                          row after this update. Differs from
                          old_transaction_id when the update produced a new
                          version row.
                      old_version_uuid:
                        type: string
                        format: uuid
                        nullable: true
                        description: Deterministic version_uuid of the live
                          row before this update. Null when version capture
                          is disabled or the entity has no version rows yet.
                      new_version_uuid:
                        type: string
                        format: uuid
                        nullable: true
                        description: Deterministic version_uuid of the live
                          row after this update. Null when version capture
                          is disabled.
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
        try:
            item = self.edit_model_schema.load(request.json)
        # This validates custom Schema with custom validations
        except ValidationError as error:
            return self.response_400(message=error.messages)

        normalization_changes: object = item.pop("normalization_changes", None)

        # Live version identifiers before the update (empty + query-free when
        # ``ENABLE_VERSIONING_CAPTURE`` is off, so this stays inert under the
        # kill-switch).
        old_info = current_entity_version_info(Slice, pk)

        try:
            changed_model = UpdateChartCommand(
                pk, item, normalization_changes=normalization_changes
            ).run()
            new_info = current_entity_version_info(
                Slice, changed_model.id, changed_model.uuid
            )
            response = self.response(
                200,
                id=changed_model.id,
                result=item,
                old_version=old_info.version,
                new_version=new_info.version,
                old_transaction_id=old_info.transaction_id,
                new_transaction_id=new_info.transaction_id,
                old_version_uuid=old_info.version_uuid,
                new_version_uuid=new_info.version_uuid,
            )
            set_version_etag(response, new_info.version_uuid)
        except ChartNotFoundError:
            response = self.response_404()
        except ChartForbiddenError:
            response = self.response_403()
        except DashboardsForbiddenError as ex:
            response = self.response(ex.status, message=ex.message)
        except TagForbiddenError as ex:
            response = self.response(403, message=str(ex))
        except ChartInvalidError as ex:
            response = self.response_422(message=ex.normalized_messages())
        except ChartQueryContextBasisChangedError as ex:
            # Expected when sessions race to save a chart's query context, so it
            # isn't logged as an error. ``reason`` tells the client which 422 it is.
            logger.info("Refused a query context built from an older chart %s", pk)
            response = self.response(
                422, message=str(ex), reason="query_context_basis_changed"
            )
        except ChartUpdateFailedError as ex:
            logger.error(
                "Error updating model %s: %s",
                self.__class__.__name__,
                str(ex),
                exc_info=True,
            )
            response = self.response_422(message=str(ex))

        return response

    @expose("/<pk>", methods=("DELETE",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.delete",
        log_to_statsd=False,
    )
    def delete(self, pk: int) -> Response:
        """Delete a chart.

        When the ``SOFT_DELETE`` feature flag is enabled, marks the chart as
        deleted (sets ``deleted_at``) and hides it from list/detail endpoints
        and relationship loads; the row is preserved and recoverable via
        ``POST /api/v1/chart/<uuid>/restore`` by an owner or admin. With the
        flag disabled (the default), the chart is permanently hard-deleted
        and is not recoverable.
        ---
        delete:
          summary: Delete a chart (soft delete, recoverable via restore, when
            the SOFT_DELETE feature flag is enabled; permanent otherwise)
          parameters:
          - in: path
            schema:
              type: integer
            name: pk
          responses:
            200:
              description: Chart delete
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      message:
                        type: string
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
        try:
            DeleteChartCommand([pk]).run()
            return self.response(200, message="OK")
        except ChartNotFoundError:
            return self.response_404()
        except ChartForbiddenError:
            return self.response_403()
        except ChartDeleteFailedError as ex:
            logger.error(
                "Error deleting model %s: %s",
                self.__class__.__name__,
                str(ex),
                exc_info=True,
            )
            return self.response_422(message=str(ex))

    @expose("/", methods=("DELETE",))
    @protect()
    @safe
    @statsd_metrics
    @parse_rison(get_delete_ids_schema)
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.bulk_delete",
        log_to_statsd=False,
    )
    def bulk_delete(self, **kwargs: Any) -> Response:
        """Bulk delete charts.

        When the ``SOFT_DELETE`` feature flag is enabled, marks each chart as
        deleted (sets ``deleted_at``) and hides it from list/detail endpoints
        and relationship loads; rows are preserved and recoverable via
        ``POST /api/v1/chart/<uuid>/restore`` by an owner or admin. With the
        flag disabled (the default), the charts are permanently hard-deleted
        and are not recoverable.
        ---
        delete:
          summary: Bulk delete charts (soft delete, recoverable via restore,
            when the SOFT_DELETE feature flag is enabled; permanent otherwise)
          parameters:
          - in: query
            name: q
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/get_delete_ids_schema'
          responses:
            200:
              description: Charts bulk delete
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      message:
                        type: string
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
        item_ids = kwargs["rison"]
        try:
            DeleteChartCommand(item_ids).run()
            return self.response(
                200,
                message=ngettext(
                    "Deleted %(num)d chart", "Deleted %(num)d charts", num=len(item_ids)
                ),
            )
        except ChartNotFoundError:
            return self.response_404()
        except ChartForbiddenError:
            return self.response_403()
        except ChartDeleteFailedError as ex:
            return self.response_422(message=str(ex))

    @expose("/<uuid>/restore", methods=("POST",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.restore",
        log_to_statsd=False,
    )
    def restore(self, uuid: str) -> Response:
        """Restore a soft-deleted chart.
        ---
        post:
          summary: Restore a soft-deleted chart
          parameters:
          - in: path
            schema:
              type: string
              format: uuid
            name: uuid
          responses:
            200:
              description: Chart restored
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      message:
                        type: string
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
        return self._restore_soft_deleted(uuid)

    @expose("/<uuid>/purge", methods=("POST",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.purge",
        log_to_statsd=False,
    )
    def purge(self, uuid: str) -> Response:
        """Permanently delete a soft-deleted (archived) chart.
        ---
        post:
          summary: Permanently delete a soft-deleted chart
          description: >-
            Irreversibly remove an archived chart and its dependents. Limited to
            owners and admins (same audience as restore).
          parameters:
          - in: path
            schema:
              type: string
              format: uuid
            name: uuid
          responses:
            200:
              description: Chart permanently deleted
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      message:
                        type: string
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
        return self._purge_soft_deleted(uuid)

    @expose("/<pk>/cache_screenshot/", methods=("GET",))
    @protect()
    @parse_rison(screenshot_query_schema)
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: (
            f"{self.__class__.__name__}.cache_screenshot"
        ),
        log_to_statsd=False,
    )
    def cache_screenshot(self, pk: int, **kwargs: Any) -> WerkzeugResponse:
        """Compute and cache a screenshot.
        ---
        get:
          summary: Compute and cache a screenshot
          parameters:
          - in: path
            schema:
              type: integer
            name: pk
          - in: query
            name: q
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/screenshot_query_schema'
          responses:
            200:
                description: Chart async result
                content:
                  application/json:
                    schema:
                      $ref: "#/components/schemas/ChartCacheScreenshotResponseSchema"
            202:
              description: Chart screenshot task created
              content:
                application/json:
                  schema:
                    $ref: "#/components/schemas/ChartCacheScreenshotResponseSchema"
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            404:
              $ref: '#/components/responses/404'
            500:
              $ref: '#/components/responses/500'
        """
        if is_feature_enabled(
            "GRANULAR_EXPORT_CONTROLS"
        ) and not security_manager.can_access("can_export_image", "Superset"):
            return self.response_403()
        rison_dict = kwargs["rison"]
        force = rison_dict.get("force")
        window_size = rison_dict.get("window_size") or DEFAULT_CHART_WINDOW_SIZE

        # Don't shrink the image if thumb_size is not specified
        thumb_size = rison_dict.get("thumb_size") or window_size

        chart = cast(Slice, self.datamodel.get(pk, self._base_filters))
        if not chart:
            return self.response_404()
        if is_semantic_image_unavailable(chart):
            return self.response(404, message=semantic_image_refusal_message(chart))

        chart_url = get_url_path("Superset.slice", slice_id=chart.id)
        screenshot_obj = ChartScreenshot(chart_url, chart.digest)
        cache_key = screenshot_obj.get_cache_key(window_size, thumb_size)
        cache_payload = (
            screenshot_obj.get_from_cache_key(cache_key) or ScreenshotCachePayload()
        )
        image_url = get_url_path(
            "ChartRestApi.screenshot", pk=chart.id, digest=cache_key
        )

        # The screenshot endpoint only serves an entry whose stored digest
        # matches the chart's current digest, and entries written before the
        # digest was recorded have none. Re-render such a finished entry instead
        # of returning an image_url that cannot be served. In-progress entries
        # are not forced, so polling does not restart a render that is already
        # running; the worker stamps the current digest when it renders.
        if (
            not cache_payload.is_in_progress()
            and cache_payload.get_digest() != screenshot_obj.digest
        ):
            force = True

        def build_response(status_code: int) -> WerkzeugResponse:
            return self.response(
                status_code,
                cache_key=cache_key,
                chart_url=chart_url,
                image_url=image_url,
                task_updated_at=cache_payload.get_timestamp(),
                task_status=cache_payload.get_status(),
            )

        if cache_payload.should_trigger_task(
            force,
            expected_scope=f"chart:{chart.id}",
            check_updated_staleness=screenshot_obj.supports_updated_staleness,
        ):
            logger.info("Triggering screenshot ASYNC")
            if force:
                # A forced capture stays unavailable until its replacement renders,
                # so polling image_url cannot mistake the previous image for success.
                cache_payload.pending()
                cache_payload.set_scope(f"chart:{chart.id}")
                screenshot_obj.cache.set(cache_key, cache_payload.to_dict())
            # Leave force-less retries untouched: the worker must still see the
            # expired state and retain its last-good image if rendering fails.
            # Pre-writing fresh COMPUTING would make the worker skip the render.
            cache_chart_thumbnail.delay(
                current_user=get_current_user(),
                chart_id=chart.id,
                window_size=window_size,
                thumb_size=thumb_size,
                force=force,
            )
            return build_response(202)
        return build_response(200)

    @expose("/<pk>/screenshot/<digest>/", methods=("GET",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.screenshot",
        log_to_statsd=False,
    )
    def screenshot(self, pk: int, digest: str) -> WerkzeugResponse:
        """Get a computed screenshot from cache.
        ---
        get:
          summary: Get a computed screenshot from cache
          parameters:
          - in: path
            schema:
              type: integer
            name: pk
          - in: path
            schema:
              type: string
            name: digest
          responses:
            200:
              description: Chart screenshot image
              content:
               image/*:
                 schema:
                   type: string
                   format: binary
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            404:
              $ref: '#/components/responses/404'
            500:
              $ref: '#/components/responses/500'
        """
        if is_feature_enabled(
            "GRANULAR_EXPORT_CONTROLS"
        ) and not security_manager.can_access("can_export_image", "Superset"):
            return self.response_403()
        chart = self.datamodel.get(pk, self._base_filters)

        if not chart:
            return self.response_404()
        if is_semantic_image_unavailable(chart):
            return self.response(404, message=semantic_image_refusal_message(chart))

        if cache_payload := ChartScreenshot.get_from_cache_key(digest):
            # The digest is caller-supplied and cache entries are shared
            # across every chart (and, via the same backend, dashboards) --
            # without this check any cache_key learned for one chart would
            # serve its image under a different, merely-accessible `pk`.
            if cache_payload.get_scope() != f"chart:{chart.id}":
                return self.response_404()
            # Bind the served entry to the current request's render key. The
            # cache key is caller-supplied and a chart's digest captures the
            # rendering context (see superset.thumbnails.digest), so recompute
            # the digest for the current request and refuse a mismatch,
            # mirroring the thumbnail endpoint's digest binding.
            if cache_payload.get_digest() != chart.digest:
                return self.response_404()
            # Serve whenever a valid image is present instead of gating on
            # status == UPDATED. A failed retry leaves the entry in an
            # ERROR/COMPUTING backoff while still carrying the retained last-good
            # image; requiring UPDATED here would 404 that image for up to a day.
            # get_from_cache_key validates whatever image is present regardless of
            # status (see ScreenshotCachePayload.get_invalid_image_reason), so a
            # corrupt/blank retained image is rejected as a cache miss and only
            # genuinely valid bytes reach this point.
            try:
                image = cache_payload.get_image()
            except ScreenshotImageNotAvailableException:
                return self.response_404()
            return Response(
                FileWrapper(image),
                mimetype="image/png",
                direct_passthrough=True,
            )
        return self.response_404()

    @expose("/<pk>/thumbnail/<digest>/", methods=("GET",))
    @protect()
    @parse_rison(thumbnail_query_schema)
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.thumbnail",
        log_to_statsd=False,
    )
    def thumbnail(self, pk: int, digest: str, **kwargs: Any) -> WerkzeugResponse:
        """Compute or get already computed chart thumbnail from cache.
        ---
        get:
          summary: Get chart thumbnail
          description: Compute or get already computed chart thumbnail from cache.
          parameters:
          - in: path
            schema:
              type: integer
            name: pk
          - in: path
            name: digest
            description: A hex digest that makes this chart unique
            schema:
              type: string
          responses:
            200:
              description: Chart thumbnail image
              content:
               image/*:
                 schema:
                   type: string
                   format: binary
            302:
              description: Redirects to the current digest
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            404:
              $ref: '#/components/responses/404'
            500:
              $ref: '#/components/responses/500'
        """
        if is_feature_enabled(
            "GRANULAR_EXPORT_CONTROLS"
        ) and not security_manager.can_access("can_export_image", "Superset"):
            return self.response_403()
        chart = cast(Slice, self.datamodel.get(pk, self._base_filters))
        if not chart:
            return self.response_404()
        if is_semantic_image_unavailable(chart):
            return self.response(404, message=semantic_image_refusal_message(chart))

        current_user = get_current_user()
        if chart.digest != digest:
            self.incr_stats("redirect", self.thumbnail.__name__)
            return redirect(
                url_for(
                    f"{self.__class__.__name__}.thumbnail", pk=pk, digest=chart.digest
                )
            )
        url = get_url_path("Superset.slice", slice_id=chart.id)
        screenshot_obj = ChartScreenshot(url, chart.digest)
        cache_key = screenshot_obj.get_cache_key()
        cache_payload = (
            screenshot_obj.get_from_cache_key(cache_key) or ScreenshotCachePayload()
        )

        # No check_updated_staleness here on purpose: this high-traffic card-list
        # thumbnail path must never opt into updated-staleness recompute.
        if cache_payload.should_trigger_task():
            self.incr_stats("async", self.thumbnail.__name__)
            logger.info(
                "Triggering thumbnail compute (chart id: %s) ASYNC", str(chart.id)
            )
            # Preserve a last-good image through retries. The worker rechecks the
            # expired state and discards retained bytes if their scope differs.
            cache_chart_thumbnail.delay(
                current_user=current_user,
                chart_id=chart.id,
                force=False,
            )
            return self.response(
                202,
                task_updated_at=cache_payload.get_timestamp(),
                task_status=cache_payload.get_status(),
            )
        self.incr_stats("from_cache", self.thumbnail.__name__)
        try:
            image = cache_payload.get_image()
        except ScreenshotImageNotAvailableException:
            return self.response_404()
        return Response(
            FileWrapper(image),
            mimetype="image/png",
            direct_passthrough=True,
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
        """Download multiple charts as YAML files.
        ---
        get:
          summary: Download multiple charts as YAML files
          parameters:
          - in: query
            name: q
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/get_export_ids_schema'
          responses:
            200:
              description: A zip file with chart(s), dataset(s) and database(s) as YAML
              content:
                application/zip:
                  schema:
                    type: string
                    format: binary
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            404:
              $ref: '#/components/responses/404'
            500:
              $ref: '#/components/responses/500'
        """
        requested_ids = kwargs["rison"]
        timestamp = datetime.now().strftime("%Y%m%dT%H%M%S")
        root = f"chart_export_{timestamp}"
        filename = f"{root}.zip"

        buf = BytesIO()
        with ZipFile(buf, "w") as bundle:
            try:
                for file_name, file_content in ExportChartsCommand(requested_ids).run():
                    write_zip_entry(
                        bundle, f"{root}/{file_name}", file_content().encode()
                    )
            except ChartNotFoundError:
                return self.response_404()
            except DatasetNotFoundError:
                # The dataset DAO hides datasets the caller cannot access, so
                # mirror the dataset export's bare 404 without naming it.
                return self.response_404()
            except SemanticReferenceError as ex:
                return self.response(ex.status, message=ex.message)
        buf.seek(0)

        return send_export_zip(buf, filename)

    @expose("/favorite_status/", methods=("GET",))
    @protect()
    @safe
    @parse_rison(get_fav_star_ids_schema)
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: (
            f"{self.__class__.__name__}.favorite_status"
        ),
        log_to_statsd=False,
    )
    def favorite_status(self, **kwargs: Any) -> Response:
        """Check favorited charts for current user.
        ---
        get:
          summary: Check favorited charts for current user
          parameters:
          - in: query
            name: q
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/get_fav_star_ids_schema'
          responses:
            200:
              description:
              content:
                application/json:
                  schema:
                    $ref: "#/components/schemas/GetFavStarIdsSchema"
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            404:
              $ref: '#/components/responses/404'
            500:
              $ref: '#/components/responses/500'
        """
        requested_ids = kwargs["rison"]
        charts = ChartDAO.find_by_ids(requested_ids)
        if not charts:
            return self.response_404()
        favorited_chart_ids = ChartDAO.favorited_ids(charts)
        res = [
            {"id": request_id, "value": request_id in favorited_chart_ids}
            for request_id in requested_ids
        ]
        return self.response(200, result=res)

    @expose("/<pk>/favorites/", methods=("POST",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.add_favorite",
        log_to_statsd=False,
    )
    def add_favorite(self, pk: int) -> Response:
        """Mark the chart as favorite for the current user.
        ---
        post:
          summary: Mark the chart as favorite for the current user
          parameters:
          - in: path
            schema:
              type: integer
            name: pk
          responses:
            200:
              description: Chart added to favorites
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
            500:
              $ref: '#/components/responses/500'
        """
        try:
            AddFavoriteChartCommand(pk).run()
        except ChartNotFoundError:
            return self.response_404()
        except (ChartAccessDeniedError, ChartForbiddenError):
            return self.response_403()

        return self.response(200, result="OK")

    @expose("/<pk>/favorites/", methods=("DELETE",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: (
            f"{self.__class__.__name__}.remove_favorite"
        ),
        log_to_statsd=False,
    )
    def remove_favorite(self, pk: int) -> Response:
        """Remove the chart from the user favorite list.
        ---
        delete:
          summary: Remove the chart from the user favorite list
          parameters:
          - in: path
            schema:
              type: integer
            name: pk
          responses:
            200:
              description: Chart removed from favorites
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
            500:
              $ref: '#/components/responses/500'
        """
        try:
            DelFavoriteChartCommand(pk).run()
        except ChartNotFoundError:
            return self.response_404()
        except (ChartAccessDeniedError, ChartForbiddenError):
            return self.response_403()

        return self.response(200, result="OK")

    def _pre_related_check(self, column_name: str) -> Optional[Response]:
        """Restrict the editors related field to users with write access."""
        if (
            column_name == "editors"
            and not security_manager.can_access_all_datasources()
        ):
            return self.response_403()
        return None

    @expose("/warm_up_cache", methods=("PUT",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.warm_up_cache",
        log_to_statsd=False,
    )
    def warm_up_cache(self) -> Response:
        """Warm up the cache for the chart.
        ---
        put:
          summary: Warm up the cache for the chart
          description: >-
            Warms up the cache for the chart.
            Note for slices a force refresh occurs.
            In terms of the `extra_filters` these can be obtained from records in the JSON
            encoded `logs.json` column associated with the `explore` action.
          requestBody:
            description: >-
              Identifies the chart to warm up cache for, and any additional dashboard or
              filter context to use.
            required: true
            content:
              application/json:
                schema:
                  $ref: "#/components/schemas/ChartCacheWarmUpRequestSchema"
          responses:
            200:
              description: Each chart's warmup status
              content:
                application/json:
                  schema:
                    $ref: "#/components/schemas/ChartCacheWarmUpResponseSchema"
            400:
              $ref: '#/components/responses/400'
            404:
              $ref: '#/components/responses/404'
            500:
              $ref: '#/components/responses/500'
        """  # noqa: E501
        try:
            body = ChartCacheWarmUpRequestSchema().load(request.json)
        except ValidationError as error:
            return self.response_400(message=error.messages)
        try:
            result = ChartWarmUpCacheCommand(
                body["chart_id"],
                body.get("dashboard_id"),
                body.get("extra_filters"),
            ).run()
            return self.response(200, result=[result])
        except (CommandException, SemanticLayersDisabledError) as ex:
            return self.response(ex.status, message=ex.message)

    @expose("/import/", methods=("POST",))
    @protect()
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.import_",
        log_to_statsd=False,
        # The form carries secrets.
        include_request_data=False,
    )
    @requires_form_data
    def import_(self) -> Response:
        """Import chart(s) with associated datasets and databases.

        When the ``SOFT_DELETE`` feature flag is enabled and an imported
        chart's UUID matches an existing **soft-deleted** chart, the import
        restores that chart and applies the upload's contents — **even when
        ``overwrite`` is not set**. Active charts keep the usual contract
        (never mutated without ``overwrite=true``); a soft-deleted UUID match
        is treated as an explicit request to bring the chart back. Requires
        ``can_write`` and ownership of the deleted row (or admin). See
        UPDATING.md for details.
        ---
        post:
          summary: Import chart(s) with associated datasets and databases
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
                        JSON map of passwords for each featured database in the
                        ZIP file. If the ZIP includes a database config in the path
                        `databases/MyDatabase.yaml`, the password should be provided
                        in the following format:
                        `{"databases/MyDatabase.yaml": "my_password"}`.
                      type: string
                    overwrite:
                      description: overwrite existing charts?
                      type: boolean
                    ssh_tunnel_passwords:
                      description: >-
                        JSON map of passwords for each ssh_tunnel associated to a
                        featured database in the ZIP file. If the ZIP includes a
                        ssh_tunnel config in the path `databases/MyDatabase.yaml`,
                        the password should be provided in the following format:
                        `{"databases/MyDatabase.yaml": "my_password"}`.
                      type: string
                    ssh_tunnel_private_keys:
                      description: >-
                        JSON map of private_keys for each ssh_tunnel associated to a
                        featured database in the ZIP file. If the ZIP includes a
                        ssh_tunnel config in the path `databases/MyDatabase.yaml`,
                        the private_key should be provided in the following format:
                        `{"databases/MyDatabase.yaml": "my_private_key"}`.
                      type: string
                    ssh_tunnel_private_key_passwords:
                      description: >-
                        JSON map of private_key_passwords for each ssh_tunnel associated
                        to a featured database in the ZIP file. If the ZIP includes a
                        ssh_tunnel config in the path `databases/MyDatabase.yaml`,
                        the private_key should be provided in the following format:
                        `{"databases/MyDatabase.yaml": "my_private_key_password"}`.
                      type: string
                    encrypted_extra_secrets:
                      description: >-
                        JSON map of sensitive values for masked_encrypted_extra fields
                        of featured databases. Keys are file paths (e.g.,
                        "databases/db.yaml") and values are JSON objects mapping
                        JSONPath expressions to secrets.
                      type: string
                    ignore_unknown_fields:
                      description: >-
                        skip fields this Superset version doesn't recognise;
                        skipped fields are returned in `warnings`
                      type: boolean
          responses:
            200:
              description: Chart import result
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      message:
                        type: string
                      warnings:
                        description: >-
                          fields skipped because this Superset version doesn't
                          recognise them, as `<file>: <field path>`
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
        if not is_zipfile(upload):
            raise IncorrectFormatError("Not a ZIP file")
        with open_import_bundle(upload) as bundle:
            contents = get_contents_from_bundle(bundle)

        if not contents:
            raise NoValidFilesFoundError()

        passwords = parse_json_form_field("passwords")
        overwrite = request.form.get("overwrite") == "true"
        ignore_unknown_fields = parse_boolean_string(
            request.form.get("ignore_unknown_fields", "false")
        )
        ssh_tunnel_passwords = parse_json_form_field("ssh_tunnel_passwords")
        ssh_tunnel_private_keys = parse_json_form_field("ssh_tunnel_private_keys")
        ssh_tunnel_priv_key_passwords = parse_json_form_field(
            "ssh_tunnel_private_key_passwords"
        )
        encrypted_extra_secrets = parse_json_form_field("encrypted_extra_secrets")

        command = ImportChartsCommand(
            contents,
            passwords=passwords,
            overwrite=overwrite,
            ignore_unknown_fields=ignore_unknown_fields,
            ssh_tunnel_passwords=ssh_tunnel_passwords,
            ssh_tunnel_private_keys=ssh_tunnel_private_keys,
            ssh_tunnel_priv_key_passwords=ssh_tunnel_priv_key_passwords,
            encrypted_extra_secrets=encrypted_extra_secrets,
        )
        try:
            command.run()
        except CommandException as ex:
            # Return the same well-formed error body as the global
            # CommandException handler for expected, client-caused failures.
            return command_exception_response(ex)
        return self.response(200, message="OK", warnings=command.warnings)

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
        """List version history for a chart.
        ---
        get:
          summary: Return the version history for a chart
          parameters:
          - in: path
            schema:
              type: string
              format: uuid
            name: uuid_str
            description: Chart UUID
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
        return list_versions_endpoint(self, Slice, uuid_str)

    @expose(
        "/<uuid_str>/versions/<version_uuid_str>/",
        methods=("GET",),
    )
    @protect()
    @safe
    @validate_feature_flags(["VERSION_HISTORY"])
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.get_version",  # noqa: E501
        log_to_statsd=False,
    )
    def get_version(self, uuid_str: str, version_uuid_str: str) -> Response:
        """Return the chart's state at a specific version.
        ---
        get:
          summary: Read-only snapshot of the chart at a given version
          parameters:
          - in: path
            schema:
              type: string
              format: uuid
            name: uuid_str
            description: Chart UUID
          - in: path
            schema:
              type: string
              format: uuid
            name: version_uuid_str
            description: Version UUID as returned by the list endpoint
          responses:
            200:
              description: Snapshot of the chart at the target version
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        type: object
                        description: >-
                          The chart's scalar fields at the target version
                          (entity-specific keys), plus a `_version` block
                          with the version-level metadata.
                        properties:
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
        """
        return get_version_endpoint(self, Slice, uuid_str, version_uuid_str)

    @expose("/<uuid_str>/activity/", methods=("GET",))
    @protect()
    @safe
    @validate_feature_flags(["VERSION_HISTORY"])
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.activity",
        log_to_statsd=False,
    )
    def activity(self, uuid_str: str) -> Response:
        """Return the cross-entity activity stream for a chart.
        ---
        get:
          summary: Activity stream — chart own edits + datasets the
            chart pointed at during association
          parameters:
          - in: path
            schema:
              type: string
              format: uuid
            name: uuid_str
            description: Chart UUID
          - in: query
            schema:
              type: string
              format: date-time
            name: since
          - in: query
            schema:
              type: string
              format: date-time
            name: until
          - in: query
            schema:
              type: string
              enum: [self, related, all]
              default: all
            name: include
          - in: query
            schema:
              type: string
            name: q
            description: >-
              Case-insensitive search over the full history (summary,
              entity name, kind, path, values) — applied before
              pagination, so `count` reflects the matches.
          - in: query
            schema:
              type: integer
              minimum: 0
              default: 0
            name: page
          - in: query
            schema:
              type: integer
              minimum: 1
              maximum: 200
              default: 25
            name: page_size
          responses:
            200:
              description: Activity stream ordered newest-first
              content:
                application/json:
                  schema: ActivityResponseSchema
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            404:
              $ref: '#/components/responses/404'
        """
        # pylint: disable=import-outside-toplevel
        from superset.versioning.activity import activity_endpoint

        return activity_endpoint(self, Slice, uuid_str, request.args)

    @expose(
        "/<uuid_str>/versions/<version_uuid_str>/restore",
        methods=("POST",),
    )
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
    def restore_version(self, uuid_str: str, version_uuid_str: str) -> Response:
        """Restore a chart to a previous version.
        ---
        post:
          summary: Revert a chart to an earlier version (non-destructive)
          parameters:
          - in: path
            schema:
              type: string
              format: uuid
            name: uuid_str
            description: Chart UUID
          - in: path
            schema:
              type: string
              format: uuid
            name: version_uuid_str
            description: >-
              Version UUID as returned by the list-versions endpoint.
              Stable across retention pruning.
          - in: header
            schema:
              type: string
            name: If-Match
            required: false
            description: >-
              Optional optimistic-concurrency guard. Pass the ``ETag``
              returned by a prior read of this chart (or of its version
              list); the restore is refused with 412 if the chart has
              changed since. Without the header the restore runs
              unconditionally.
          responses:
            200:
              description: Chart was restored
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      message:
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
                The chart changed since the version identified by the
                request's ``If-Match`` header; nothing was restored. The
                response's ``ETag`` carries the live version: refetch the
                chart before retrying, since the same request will fail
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
        # pylint: disable=import-outside-toplevel
        # Local import: the command module transitively imports the
        # versioning bootstrap graph; see changes/listener.py.
        from superset.commands.chart.restore_version import (
            RestoreChartVersionCommand,
        )

        return restore_version_endpoint(
            self, Slice, RestoreChartVersionCommand, uuid_str, version_uuid_str
        )
