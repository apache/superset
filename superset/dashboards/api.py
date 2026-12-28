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
import functools
import logging
import os
import tempfile
import time
import uuid
from collections.abc import Callable
from datetime import datetime
from io import BytesIO
from typing import Any, cast, ClassVar
from zipfile import is_zipfile, ZipFile

import rison
from flask import (
    after_this_request,
    current_app,
    g,
    redirect,
    request,
    Response,
    send_file,
    stream_with_context,
    url_for,
)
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
)
from flask_appbuilder.models.sqla.interface import SQLAInterface
from flask_babel import gettext, ngettext
from marshmallow import ValidationError
from sqlalchemy.exc import DBAPIError
from werkzeug.wrappers import Response as WerkzeugResponse
from werkzeug.wsgi import ClosingIterator, FileWrapper

from superset import db, is_feature_enabled
from superset.charts.schemas import ChartEntityResponseSchema
from superset.commands.chart.exceptions import ChartNotFoundError
from superset.commands.dashboard.copy import CopyDashboardCommand
from superset.commands.dashboard.create import CreateDashboardCommand
from superset.commands.dashboard.delete import (
    DeleteDashboardCommand,
    DeleteEmbeddedDashboardCommand,
)
from superset.commands.dashboard.exceptions import (
    DashboardAccessDeniedError,
    DashboardChartCustomizationsUpdateFailedError,
    DashboardColorsConfigUpdateFailedError,
    DashboardCopyError,
    DashboardCreateFailedError,
    DashboardDeleteFailedError,
    DashboardForbiddenError,
    DashboardInvalidError,
    DashboardNativeFiltersUpdateFailedError,
    DashboardNotFoundError,
    DashboardRefreshPolicyInvalidError,
    DashboardRestoreFailedError,
    DashboardSlugConflictError,
    DashboardTimeRangeLimitsShapeError,
    DashboardUpdateFailedError,
)
from superset.commands.dashboard.export import ExportDashboardsCommand
from superset.commands.dashboard.export_example import (
    ExportExampleCommand,
    ExportExampleSemanticViewError,
)
from superset.commands.dashboard.fave import AddFavoriteDashboardCommand
from superset.commands.dashboard.importers.dispatcher import ImportDashboardsCommand
from superset.commands.dashboard.permalink.create import CreateDashboardPermalinkCommand
from superset.commands.dashboard.permalink.get import GetDashboardPermalinkCommand
from superset.commands.dashboard.restore import RestoreDashboardCommand
from superset.commands.dashboard.time_range_limits import (
    UpdateDashboardTimeRangeLimitsCommand,
)
from superset.commands.dashboard.unfave import DelFavoriteDashboardCommand
from superset.commands.dashboard.update import (
    UpdateDashboardChartCustomizationsCommand,
    UpdateDashboardColorsConfigCommand,
    UpdateDashboardCommand,
    UpdateDashboardNativeFiltersCommand,
)
from superset.commands.database.exceptions import DatasetValidationError
from superset.commands.dataset.exceptions import DatasetNotFoundError
from superset.commands.distributed_lock.acquire import AcquireDistributedLock
from superset.commands.distributed_lock.release import ReleaseDistributedLock
from superset.commands.exceptions import CommandException, TagForbiddenError
from superset.commands.importers.exceptions import NoValidFilesFoundError
from superset.commands.importers.v1.utils import (
    get_contents_from_bundle,
    open_import_bundle,
)
from superset.commands.purge import SoftDeleteBinding
from superset.connectors.sqla.models import BaseDatasource
from superset.constants import MODEL_API_RW_METHOD_PERMISSION_MAP, RouteMethod
from superset.daos.dashboard import DashboardDAO, EmbeddedDashboardDAO
from superset.dashboards.excel_export.download_link import (
    download_path,
    get_export_status,
    resolve_download_link,
    STATUS_ERROR,
    STATUS_READY,
    STATUS_RUNNING,
)
from superset.dashboards.excel_export.storage import is_background_export_available
from superset.dashboards.excel_export.sync_budget import (
    InlineExportPlan,
    plan_inline_export,
)
from superset.dashboards.excel_export.workbook import (
    build_workbook,
    EXPORT_MODE_DATA,
    EXPORT_MODE_IMAGES,
)
from superset.dashboards.filter_scope import derive_json_metadata
from superset.dashboards.filters import (
    DashboardAccessFilter,
    DashboardCertifiedFilter,
    DashboardCreatedByMeFilter,
    DashboardDeletedRecencyFilter,
    DashboardDeletedStateFilter,
    DashboardEditableFilter,
    DashboardFavoriteFilter,
    DashboardHasCreatedByFilter,
    DashboardTagIdFilter,
    DashboardTagNameFilter,
    DashboardTitleOrSlugFilter,
)
from superset.dashboards.permalink.exceptions import DashboardPermalinkGetFailedError
from superset.dashboards.permalink.types import DashboardPermalinkState
from superset.dashboards.schemas import (
    CacheScreenshotSchema,
    DashboardCacheScreenshotResponseSchema,
    DashboardChartCustomizationsConfigUpdateSchema,
    DashboardColorsConfigUpdateSchema,
    DashboardCopySchema,
    DashboardDatasetSchema,
    DashboardExportXlsxPostSchema,
    DashboardExportXlsxResponseSchema,
    DashboardGetResponseSchema,
    DashboardNativeFiltersConfigUpdateSchema,
    DashboardPostSchema,
    DashboardPutSchema,
    DashboardScreenshotPostSchema,
    DashboardTimeRangeLimitsPutSchema,
    EmbeddedDashboardConfigSchema,
    EmbeddedDashboardResponseSchema,
    get_delete_ids_schema,
    get_export_ids_schema,
    get_fav_star_ids_schema,
    GetFavStarIdsSchema,
    openapi_spec_methods_override,
    screenshot_query_schema,
    TabsPayloadSchema,
    thumbnail_query_schema,
    TimeRangeAdjustmentsImportErrorSchema,
    TimeRangeAdjustmentsResponseSchema,
)
from superset.databases.error_provenance import is_database_engine_error
from superset.distributed_lock import DistributedLock
from superset.exceptions import (
    AcquireDistributedLockFailedException,
    LockAlreadyHeldException,
    ReleaseDistributedLockFailedException,
    ScreenshotImageNotAvailableException,
    SupersetSecurityException,
)
from superset.extensions import event_logger, security_manager
from superset.models.dashboard import Dashboard
from superset.models.embedded_dashboard import EmbeddedDashboard
from superset.security.guest_token import GuestToken
from superset.security.manager import (
    attach_extra_editors,
    attach_extra_editors_to_rows,
    remember_view_access,
)
from superset.semantic_layers.access import (
    is_semantic_image_unavailable,
    semantic_image_refusal_message,
)
from superset.semantic_layers.import_export import SemanticReferenceError
from superset.semantic_layers.models import SemanticView
from superset.subjects.filters import (
    FilterRelatedSubjects,
    subject_type_filter,
)
from superset.tasks.export_dashboard_excel import (
    export_dashboard_excel,
    EXPORT_LOCK_NAMESPACE,
    export_lock_params,
    EXPORT_LOCK_TTL_SECONDS,
    guest_lock_slot,
)
from superset.tasks.guest import get_current_guest_subscriber_key
from superset.tasks.thumbnails import (
    cache_dashboard_screenshot,
    cache_dashboard_thumbnail,
)
from superset.tasks.utils import get_current_user
from superset.time_range_limits.adjustments import TimeRangeAdjustmentsRequiredError
from superset.time_range_limits.policy import (
    dashboard_limits_payload,
    FEATURE_FLAG,
    readable_dataset_policies,
    TimeRangeLimitsUnavailableError,
    with_unit_repair_details,
    without_stored_value,
)
from superset.time_range_limits.save_check import (
    chart_datasets,
    dashboard_save_check,
    DATASET_SAVE_CHECK_MAX_CHARTS,
    editor_fields,
    load_stored_levels,
    proposed_policy,
    ProposedPolicyError,
    stored_dashboard_limits,
    unchecked_save_check,
)
from superset.time_range_limits.schemas import (
    get_time_range_limits_charts_schema,
    TimeRangeLimitsChartsSchema,
    TimeRangeLimitsDashboardSchema,
)
from superset.time_range_limits.telemetry import limit_scope
from superset.utils import json
from superset.utils.core import (
    get_user_id,
    parse_boolean_string,
    send_export_zip,
    write_zip_entry,
)
from superset.utils.download_reason import (
    check_download_reason,
    DownloadReasonRequiredError,
)
from superset.utils.file import get_filename
from superset.utils.hashing import hash_from_str
from superset.utils.i18n import (
    is_asset_translation_enabled,
    translate_many,
)
from superset.utils.pdf import build_pdf_from_screenshots
from superset.utils.screenshots import (
    DashboardScreenshot,
    DEFAULT_DASHBOARD_WINDOW_SIZE,
    ScreenshotCacheError,
    ScreenshotCachePayload,
    StatusValues,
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
from superset.views.custom_tags_api_mixin import CustomTagsOptimizationMixin
from superset.views.error_handling import (
    command_exception_response,
    handle_api_exception,
    handle_metadata_db_error,
    json_error_response,
)
from superset.views.filters import (
    BaseFilterRelatedUsers,
    FilterRelatedUsers,
    SoftDeleteApiMixin,
)

logger = logging.getLogger(__name__)


def _never_cache(response: WerkzeugResponse) -> WerkzeugResponse:
    """The download URL is a bearer credential with a TTL of its own, a cached
    status would strand a poller, and a workbook carries dashboard data; keep
    all of them out of every cache."""
    response.cache_control.no_store = True
    response.cache_control.no_cache = True
    response.cache_control.private = True
    response.cache_control.max_age = 0
    response.headers["Pragma"] = "no-cache"
    return response


def _link_backend_matches(uploaded_backend: str | None) -> bool:
    """Whether the configured export storage backend is the one that uploaded
    the linked file (links refuse to serve across a storage migration). An
    unconfigured backend is not a mismatch: that case is answered with the
    download endpoint's explicit 501."""
    storage_backend = current_app.config["EXPORT_STORAGE"].get("backend")
    if storage_backend is None or uploaded_backend is None:
        return True
    backend_cls = type(storage_backend)
    configured = f"{backend_cls.__module__}.{backend_cls.__qualname__}"
    return uploaded_backend == configured


SCREENSHOT_API_LOCK_NAMESPACE = "dashboard_screenshot_api"
SCREENSHOT_API_LOCK_WAIT_SECONDS = 1.0
SCREENSHOT_API_LOCK_RETRY_SECONDS = 0.05
# A short reservation grace coalesces one user action fanning out across multiple
# web workers. Explicit force requests can still replace an abandoned generation
# after this bound instead of waiting for the full computing TTL.
SCREENSHOT_API_FORCE_RETRY_SECONDS = 1.0
# Keep a crashed producer from retaining its reservation for the global 30-second
# lock default. This still gives ordinary broker publication twice the coalescing
# window before another forced request can take over.
SCREENSHOT_API_LOCK_TTL_SECONDS = 2

_DASHBOARD_PURGE_BINDING = SoftDeleteBinding(
    dao=DashboardDAO,
    not_found=DashboardNotFoundError,
    forbidden=DashboardForbiddenError,
    delete_failed=DashboardDeleteFailedError,
)


def with_dashboard(
    f: Callable[[BaseSupersetModelRestApi, Dashboard], Response],
) -> Callable[[BaseSupersetModelRestApi, str], Response]:
    """
    A decorator that looks up the dashboard by id or slug and passes it to the api.
    Route must include an <id_or_slug> parameter.
    Responds with 403 or 404 without calling the route, if necessary.
    """

    def wraps(self: BaseSupersetModelRestApi, id_or_slug: str) -> Response:
        try:
            dash = DashboardDAO.get_by_id_or_slug(id_or_slug)
            return f(self, dash)
        except DashboardAccessDeniedError:
            return self.response_403()
        except DashboardNotFoundError:
            return self.response_404()

    return functools.update_wrapper(wraps, f)


# Base columns (everything except tags)
BASE_LIST_COLUMNS = [
    "id",
    "uuid",
    "published",
    "status",
    "slug",
    "description",
    "url",
    "certified_by",
    "certification_details",
    "changed_by.first_name",
    "changed_by.last_name",
    "changed_by.id",
    "changed_by_name",
    "changed_on_utc",
    "changed_on_delta_humanized",
    "created_on_delta_humanized",
    "created_by.first_name",
    "created_by.id",
    "created_by.last_name",
    "dashboard_title",
    "localized_title",
    "editors.id",
    "editors.label",
    "editors.type",
    "viewers.id",
    "viewers.label",
    "viewers.type",
    "is_managed_externally",
    "uuid",
]

# Full tags (current behavior - includes all tag types)
FULL_TAG_LIST_COLUMNS = BASE_LIST_COLUMNS + [
    "tags.id",
    "tags.name",
    "tags.type",
]

# Custom tags only
CUSTOM_TAG_LIST_COLUMNS = BASE_LIST_COLUMNS + [
    "custom_tags.id",
    "custom_tags.name",
    "custom_tags.type",
]

# Fields dropped from a dashboard member dataset when the caller cannot access
# that datasource on its own: everything describing the dataset's schema,
# connection, and query construction. The identifying fields the dashboard
# needs to render its charts are kept. This is a stricter version of the
# narrowing DashboardDatasetSchema.post_dump already applies to guest users.
# ``chart_display_labels`` is deliberately absent: it is authorized per member
# chart when built and carries label strings only, never the dataset's schema.
DASHBOARD_DATASET_INACCESSIBLE_FIELDS = (
    "metadata_error",
    "sql",
    "select_star",
    "fetch_values_predicate",
    "template_params",
    "params",
    "perm",
    "edit_url",
    "database",
    "parent",
    "semantic_view_features",
    "columns",
    "column_names",
    "column_types",
    "metrics",
    "verbose_map",
    "order_by_choices",
    "main_dttm_col",
    "granularity_sqla",
    "time_grain_sqla",
    # The partition filter mapping names two of the dataset's columns and
    # carries the raw value transform in `evaluated_transform`, so it is the
    # same class of disclosure as `columns` and `main_dttm_col` above. Only the
    # dataset editor and Explore's pruning indicator read it; nothing in the
    # dashboard does, so dropping it costs a caller in this branch nothing.
    "partition_column",
    "partition_mapped_column",
    "partition_filter_mapping",
)


# pylint: disable=too-many-public-methods
class DashboardRestApi(
    SoftDeleteApiMixin, CustomTagsOptimizationMixin, BaseSupersetModelRestApi
):
    datamodel = SQLAInterface(Dashboard)

    restore_command_cls: ClassVar[type[RestoreDashboardCommand]] = (
        RestoreDashboardCommand
    )
    soft_delete_not_found_errors: ClassVar[tuple[type[Exception], ...]] = (
        DashboardNotFoundError,
    )
    soft_delete_forbidden_errors: ClassVar[tuple[type[Exception], ...]] = (
        DashboardForbiddenError,
    )
    restore_failed_errors: ClassVar[tuple[type[Exception], ...]] = (
        DashboardRestoreFailedError,
    )
    restore_conflict_errors: ClassVar[tuple[type[Exception], ...]] = (
        DashboardSlugConflictError,
    )
    soft_delete_logger: ClassVar[logging.Logger] = logger
    purge_binding: ClassVar[SoftDeleteBinding] = _DASHBOARD_PURGE_BINDING
    purge_failed_errors: ClassVar[tuple[type[Exception], ...]] = (
        DashboardDeleteFailedError,
    )

    include_route_methods = RouteMethod.REST_MODEL_VIEW_CRUD_SET | {
        RouteMethod.EXPORT,
        RouteMethod.IMPORT,
        RouteMethod.RELATED,
        "bulk_delete",  # not using RouteMethod since locally defined
        "restore",
        "purge",
        "favorite_status",
        "add_favorite",
        "remove_favorite",
        "get_charts",
        "get_datasets",
        "get_tabs",
        "get_embedded",
        "set_embedded",
        "delete_embedded",
        "thumbnail",
        "copy_dash",
        "cache_dashboard_screenshot",
        "screenshot",
        "put_filters",
        "put_chart_customizations",
        "put_colors",
        "get_time_range_limits",
        "get_time_range_limits_charts",
        "put_time_range_limits",
        "export_as_example",
        "export_xlsx",
        "export_xlsx_status",
        "download_xlsx",
        "list_versions",
        "get_version",
        "activity",
        "restore_version",
    }
    resource_name = "dashboard"
    allow_browser_login = True

    class_permission_name = "Dashboard"
    # Custom methods (``restore``) need an explicit entry; FAB's @protect()
    # decorator falls back to ``can_<method>_<class>`` (i.e.
    # ``can_restore_Dashboard``) when the mapping is missing, which standard
    # roles don't carry. Mirrors the permission model documented for
    # ``DELETE`` / ``bulk_delete``: endpoint-level ``can_write`` plus
    # resource-level ``raise_for_editorship``. See themes/api.py for the
    # established pattern.
    method_permission_name = {
        **MODEL_API_RW_METHOD_PERMISSION_MAP,
        "restore": "write",
        "restore_version": "write",
        # Reuse the dashboard ``can_export`` permission (the frontend gates the
        # menu item on it) instead of the ``can_export_xlsx`` FAB would otherwise
        # derive from the method name.
        "export_xlsx": "export",
        # Polling status of an export you already requested is the same
        # capability as requesting it, not a distinct permission.
        "export_xlsx_status": "export",
        "purge": "write",
    }

    # Default list_columns (used if config not set)
    list_columns = FULL_TAG_LIST_COLUMNS

    def __init__(self) -> None:
        # Configure custom tags optimization (mixin handles the logic)
        self._setup_custom_tags_optimization(
            config_key="DASHBOARD_LIST_CUSTOM_TAGS_ONLY",
            full_columns=FULL_TAG_LIST_COLUMNS,
            custom_columns=CUSTOM_TAG_LIST_COLUMNS,
        )
        super().__init__()

    @expose("/", methods=("GET",))
    @protect()
    @safe
    @permission_name("get")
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
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.get_list",
        log_to_statsd=False,
    )
    @handle_api_exception
    def get_list(self, **kwargs: Any) -> Response:
        """Get a list of dashboards.
        ---
        get:
          summary: Get a list of dashboards
          parameters:
          - in: query
            name: q
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/get_list_schema'
          responses:
            200:
              description: Dashboards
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
                          $ref: >-
                            #/components/schemas/{{self.__class__.__name__}}.get_list
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            422:
              $ref: '#/components/responses/422'
            500:
              $ref: '#/components/responses/500'
        """
        return super().get_list(**kwargs)

    def pre_get_list(self, data: dict[str, Any]) -> None:
        """Attach ``extra_editors`` to each row, matching the single-object GET."""
        super().pre_get_list(data)
        attach_extra_editors_to_rows(data, Dashboard)

    list_select_columns = list_columns + ["changed_on", "created_on", "changed_by_fk"]
    order_columns = [
        "changed_by.first_name",
        "changed_on_delta_humanized",
        "created_by.first_name",
        "dashboard_title",
        # Exposed so the Recently-Deleted view can sort archived dashboards by
        # deletion time.
        "deleted_at",
        "published",
        "changed_on",
    ]

    add_columns = [
        "certified_by",
        "certification_details",
        "dashboard_title",
        "slug",
        "description",
        "editors",
        "viewers",
        "position_json",
        "css",
        "theme_id",
        "json_metadata",
        "published",
    ]
    edit_columns = add_columns

    search_columns = (
        "created_by",
        "changed_by",
        "dashboard_title",
        "id",
        "is_managed_externally",
        "uuid",
        "editors",
        "viewers",
        "published",
        "slug",
        "description",
        # Exposed so the Recently-Deleted view can filter archived dashboards by
        # a deletion-time cutoff (e.g. ``deleted_at`` ``gt`` cutoff).
        "deleted_at",
        "tags",
        "uuid",
    )
    search_filters = {
        "deleted_at": [DashboardDeletedRecencyFilter],
        "dashboard_title": [DashboardTitleOrSlugFilter],
        "id": [
            DashboardFavoriteFilter,
            DashboardCertifiedFilter,
            DashboardEditableFilter,
            DashboardDeletedStateFilter,
        ],
        "created_by": [DashboardCreatedByMeFilter, DashboardHasCreatedByFilter],
        "tags": [DashboardTagIdFilter, DashboardTagNameFilter],
    }

    base_order = ("changed_on", "desc")

    add_model_schema = DashboardPostSchema()
    edit_model_schema = DashboardPutSchema()
    update_filters_model_schema = DashboardNativeFiltersConfigUpdateSchema()
    update_chart_customizations_model_schema = (
        DashboardChartCustomizationsConfigUpdateSchema()
    )
    update_colors_model_schema = DashboardColorsConfigUpdateSchema()
    chart_entity_response_schema = ChartEntityResponseSchema()
    dashboard_get_response_schema = DashboardGetResponseSchema()
    dashboard_dataset_schema = DashboardDatasetSchema()
    tab_schema = TabsPayloadSchema()
    embedded_response_schema = EmbeddedDashboardResponseSchema()
    embedded_config_schema = EmbeddedDashboardConfigSchema()

    base_filters = [
        ["id", DashboardAccessFilter, lambda: []],
    ]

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
            [
                "type",
                subject_type_filter("SUBJECTS_RELATED_TYPES_DASHBOARDS"),
                lambda: [],
            ]
        ],
        "viewers": [
            [
                "type",
                subject_type_filter("SUBJECTS_RELATED_TYPES_DASHBOARDS"),
                lambda: [],
            ]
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

    openapi_spec_tag = "Dashboards"
    """ Override the name set for this collection of endpoints """
    openapi_spec_component_schemas = (
        ChartEntityResponseSchema,
        DashboardCacheScreenshotResponseSchema,
        DashboardCopySchema,
        DashboardGetResponseSchema,
        DashboardDatasetSchema,
        TimeRangeAdjustmentsImportErrorSchema,
        TimeRangeAdjustmentsResponseSchema,
        DashboardExportXlsxPostSchema,
        DashboardExportXlsxResponseSchema,
        TabsPayloadSchema,
        GetFavStarIdsSchema,
        EmbeddedDashboardResponseSchema,
        DashboardScreenshotPostSchema,
        VersionListItemSchema,
        DashboardChartCustomizationsConfigUpdateSchema,
        DashboardColorsConfigUpdateSchema,
        DashboardNativeFiltersConfigUpdateSchema,
        DashboardTimeRangeLimitsPutSchema,
        TimeRangeLimitsChartsSchema,
        TimeRangeLimitsDashboardSchema,
    )
    apispec_parameter_schemas = {
        "get_delete_ids_schema": get_delete_ids_schema,
        "get_export_ids_schema": get_export_ids_schema,
        "thumbnail_query_schema": thumbnail_query_schema,
        "get_fav_star_ids_schema": get_fav_star_ids_schema,
        "get_time_range_limits_charts_schema": (get_time_range_limits_charts_schema),
    }
    openapi_spec_methods = openapi_spec_methods_override
    """ Overrides GET methods OpenApi descriptions """

    def __repr__(self) -> str:
        """Deterministic string representation of the API instance for etag_cache."""
        # pylint: disable=consider-using-f-string
        return "Superset.dashboards.api.DashboardRestApi@v{}{}".format(
            current_app.config["VERSION_STRING"],
            current_app.config["VERSION_SHA"],
        )

    @expose("/<id_or_slug>", methods=("GET",))
    @protect()
    @safe
    @statsd_metrics
    @remember_view_access
    @handle_metadata_db_error
    @with_dashboard
    @event_logger.log_this_with_extra_payload
    @handle_metadata_db_error
    # pylint: disable=arguments-differ,arguments-renamed
    def get(
        self,
        dash: Dashboard,
        add_extra_log_payload: Callable[..., None] = lambda **kwargs: None,
    ) -> Response:
        """Get a dashboard.
        ---
        get:
          summary: Get a dashboard
          parameters:
          - in: path
            schema:
              type: string
            name: id_or_slug
            description: Either the id of the dashboard, or its slug
          - in: query
            name: q
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/get_item_schema'
          responses:
            200:
              description: Dashboard
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        $ref: '#/components/schemas/DashboardGetResponseSchema'
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            404:
              $ref: '#/components/responses/404'
        """
        columns: list[str] | None = None
        if q := request.args.get("q"):
            try:
                args = rison.loads(q)
            except Exception:
                return self.response_400(message="Invalid rison query parameter")
            if isinstance(args, dict):
                columns = args.get("columns")

        if columns:
            schema_fields = self.dashboard_get_response_schema.fields
            key_to_name = {
                field.data_key or name: name for name, field in schema_fields.items()
            }
            only = [key_to_name[c] for c in columns if c in key_to_name]
            schema = DashboardGetResponseSchema(only=only)
        else:
            schema = self.dashboard_get_response_schema

        result = schema.dump(dash)
        if json_metadata := result.get("json_metadata"):
            # The stored scope caches (``chartsInScope``, ``tabsInScope``,
            # ``chart_configuration``) go stale as soon as the layout changes;
            # derive them so callers see the same document the dashboard client
            # computes for itself.
            result["json_metadata"] = derive_json_metadata(dash, json_metadata)
        if "charts" in result:
            # Only name the member charts the caller can access, consistent with
            # the per-object narrowing applied to the dashboard's datasets and
            # charts sub-resources. The check reads each chart's editors and
            # viewers, so load them for the whole set first.
            DashboardDAO.prefetch_chart_access(dash)
            dashboard_grant = security_manager.has_promiscuous_dashboard_access(dash)
            result["charts"] = [
                slc.chart
                for slc in dash.slices
                if dashboard_grant or security_manager.can_access_chart(slc)
            ]
        attach_extra_editors(result, dash)
        add_extra_log_payload(
            dashboard_id=dash.id, action=f"{self.__class__.__name__}.get"
        )
        etag = current_entity_etag_uuid(Dashboard, dash.id, dash.uuid)
        if etag and "charts" in result:
            etag = f"{etag}-{hash_from_str(json.dumps(result['charts']))}"
        return set_version_etag(self.response(200, result=result), etag)

    @expose("/<id_or_slug>/datasets", methods=("GET",))
    @protect()
    @handle_api_exception
    @statsd_metrics
    @remember_view_access
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.get_datasets",
        log_to_statsd=False,
    )
    def get_datasets(self, id_or_slug: str) -> Response:
        """Get dashboard's datasets.
        ---
        get:
          summary: Get dashboard's datasets
          description: >-
            Returns a list of a dashboard's datasets. Each dataset includes only
            the information necessary to render the dashboard's charts.
          parameters:
          - in: path
            schema:
              type: string
            name: id_or_slug
            description: Either the id of the dashboard, or its slug
          responses:
            200:
              description: Dashboard dataset definitions
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        type: array
                        items:
                          $ref: '#/components/schemas/DashboardDatasetSchema'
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
            # Reuse the same permission decision for labels and metadata narrowing.
            # Every dataset here belongs to the dashboard, so a promiscuous
            # viewer of it may read them all.
            dashboard_grant = security_manager.has_promiscuous_dashboard_access(
                DashboardDAO.get_by_id_or_slug(id_or_slug)
            )
            can_access_datasource = functools.cache(
                (lambda _datasource: True)
                if dashboard_grant
                else security_manager.can_access_datasource
            )
            datasets = DashboardDAO.get_datasets_for_dashboard(
                id_or_slug, can_access_datasource=can_access_datasource
            )
            result = [
                self._serialize_dashboard_dataset(
                    datasource, payload, can_access_datasource=can_access_datasource
                )
                for datasource, payload in datasets
            ]
            return self.response(200, result=result)
        except DBAPIError as ex:
            # Building a dataset payload can open a live connection to the
            # analytics database (e.g. to compile the select-star SQL). A
            # failure there, such as bad credentials or a user without a
            # default role, is a configuration problem rather than a bug.
            # Errors that did not come from a Database model engine are
            # re-raised so genuine defects still surface.
            if not is_database_engine_error(ex):
                raise
            logger.warning(
                "Error connecting to a database of dashboard %s to build its datasets",
                id_or_slug,
                exc_info=True,
            )
            return self.response(
                422,
                message=gettext("There was an error connecting to the database"),
            )
        except (TypeError, ValueError) as err:
            raise DatasetValidationError(err) from err

    def _serialize_dashboard_dataset(
        self,
        datasource: BaseDatasource | SemanticView,
        payload: dict[str, Any],
        *,
        can_access_datasource: Callable[[BaseDatasource | SemanticView], bool]
        | None = None,
    ) -> dict[str, Any]:
        """Dump a member dataset, narrowed when the caller cannot access it."""
        serialized = self.dashboard_dataset_schema.dump(payload)
        if isinstance(datasource, SemanticView):
            # Redux keys dashboard datasets by Slice.form_data["datasource"],
            # whereas SemanticView.uid is the provider's independent identity.
            serialized["uid"] = f"{datasource.id}__{datasource.type}"
        access_check = can_access_datasource or security_manager.can_access_datasource
        if not access_check(datasource):
            for key in DASHBOARD_DATASET_INACCESSIBLE_FIELDS:
                serialized.pop(key, None)
        return serialized

    def _serialize_dashboard_chart(
        self, chart: Any, *, dashboard_grant: bool = False
    ) -> dict[str, Any]:
        """Dump a member chart, narrowed when the caller cannot access it.

        :param dashboard_grant: Whether the dashboard grants its member charts
            to the caller (``VIEWER_PROMISCUOUS_MODE``)
        """
        serialized = self.chart_entity_response_schema.dump(chart)
        if not (dashboard_grant or security_manager.can_access_chart(chart)):
            serialized.pop("form_data", None)
        return serialized

    @expose("/<id_or_slug>/tabs", methods=("GET",))
    @protect()
    @safe
    @statsd_metrics
    @remember_view_access
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.get_tabs",
        log_to_statsd=False,
    )
    def get_tabs(self, id_or_slug: str) -> Response:
        """Get dashboard's tabs.
        ---
        get:
          summary: Get dashboard's tabs
          description: >-
            Returns a list of a dashboard's tabs and dashboard's nested tree structure for associated tabs.
          parameters:
          - in: path
            schema:
              type: string
            name: id_or_slug
            description: Either the id of the dashboard, or its slug
          responses:
            200:
              description: Dashboard tabs
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        type: object
                        items:
                          $ref: '#/components/schemas/TabsPayloadSchema'
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            404:
              $ref: '#/components/responses/404'
        """  # noqa: E501
        try:
            tabs = DashboardDAO.get_tabs_for_dashboard(id_or_slug)
            native_filters = DashboardDAO.get_native_filter_configuration(id_or_slug)

            result = self.tab_schema.dump(tabs)
            result["native_filters"] = native_filters

            return self.response(200, result=result)

        except (TypeError, ValueError) as err:
            return self.response_400(
                message=gettext(
                    "Tab schema is invalid, caused by: %(error)s", error=str(err)
                )
            )
        except DashboardAccessDeniedError:
            return self.response_403()
        except DashboardNotFoundError:
            return self.response_404()

    @expose("/<id_or_slug>/charts", methods=("GET",))
    @protect()
    @safe
    @statsd_metrics
    @remember_view_access
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.get_charts",
        log_to_statsd=False,
    )
    @handle_metadata_db_error
    def get_charts(self, id_or_slug: str) -> Response:
        """Get a dashboard's chart definitions.
        ---
        get:
          summary: Get a dashboard's chart definitions.
          parameters:
          - in: path
            schema:
              type: string
            name: id_or_slug
          responses:
            200:
              description: Dashboard chart definitions
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        type: array
                        items:
                          $ref: '#/components/schemas/ChartEntityResponseSchema'
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            404:
              $ref: '#/components/responses/404'
        """
        try:
            charts = DashboardDAO.get_charts_for_dashboard(id_or_slug)
            dashboard_grant = security_manager.has_promiscuous_dashboard_access(
                DashboardDAO.get_by_id_or_slug(id_or_slug)
            )
            # This is the payload the dashboard actually renders from, so it is
            # where batching has to happen: resolve every chart name up front and
            # the per-chart ``localized_name`` lookups below read from the request
            # memo instead of calling the translation hook once per chart.
            if is_asset_translation_enabled():
                translate_many(
                    (chart.slice_name for chart in charts),
                    model_name="Slice",
                    field_name="slice_name",
                )
            result = [
                self._serialize_dashboard_chart(chart, dashboard_grant=dashboard_grant)
                for chart in charts
            ]
            return self.response(200, result=result)
        except DashboardAccessDeniedError:
            return self.response_403()
        except DashboardNotFoundError:
            return self.response_404()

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
        """Create a new dashboard.
        ---
        post:
          summary: Create a new dashboard
          requestBody:
            description: Dashboard schema
            required: true
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/{{self.__class__.__name__}}.post'
          responses:
            201:
              description: Dashboard added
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
            404:
              $ref: '#/components/responses/404'
            422:
              $ref: '#/components/responses/422'
            500:
              $ref: '#/components/responses/500'
            503:
              $ref: '#/components/responses/503'
        """
        try:
            item = self.add_model_schema.load(request.json)
        # This validates custom Schema with custom validations
        except ValidationError as error:
            return self.response_400(message=error.messages)
        try:
            new_model = CreateDashboardCommand(item).run()
            # The id only exists once the command has run, so the event
            # logger cannot derive it from the route.
            add_extra_log_payload(dashboard_id=new_model.id)
            return self.response(201, id=new_model.id, result=item, uuid=new_model.uuid)
        except DashboardTimeRangeLimitsShapeError as ex:
            return self.response_400(message=ex.normalized_messages())
        except DashboardInvalidError as ex:
            if ex.errors is not None:
                return self.response(
                    422, message=ex.normalized_messages(), errors=ex.errors
                )
            return self.response_422(message=ex.normalized_messages())
        except TimeRangeLimitsUnavailableError as ex:
            return json_error_response([ex.error], status=ex.status)
        except DashboardCreateFailedError as ex:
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
        """Update a dashboard.
        ---
        put:
          summary: Update a dashboard
          parameters:
          - in: path
            schema:
              type: integer
            name: pk
          requestBody:
            description: Dashboard schema
            required: true
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/{{self.__class__.__name__}}.put'
          responses:
            200:
              description: Dashboard changed
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      id:
                        type: number
                      result:
                        $ref: '#/components/schemas/{{self.__class__.__name__}}.put'
                      last_modified_time:
                        type: number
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
            503:
              $ref: '#/components/responses/503'
        """
        try:
            item = self.edit_model_schema.load(request.json)
        # This validates custom Schema with custom validations
        except ValidationError as error:
            return self.response_400(message=error.messages)

        # Live version identifiers before the update (empty + query-free when
        # ``ENABLE_VERSIONING_CAPTURE`` is off).
        old_info = current_entity_version_info(Dashboard, pk)

        try:
            changed_model = UpdateDashboardCommand(pk, item).run()
            last_modified_time = changed_model.changed_on.replace(
                microsecond=0
            ).timestamp()
            new_info = current_entity_version_info(
                Dashboard, changed_model.id, changed_model.uuid
            )
            response = self.response(
                200,
                id=changed_model.id,
                result=item,
                last_modified_time=last_modified_time,
                old_version=old_info.version,
                new_version=new_info.version,
                old_transaction_id=old_info.transaction_id,
                new_transaction_id=new_info.transaction_id,
                old_version_uuid=old_info.version_uuid,
                new_version_uuid=new_info.version_uuid,
            )
            set_version_etag(response, new_info.version_uuid)
        except DashboardNotFoundError:
            response = self.response_404()
        except DashboardForbiddenError:
            response = self.response_403()
        except TagForbiddenError as ex:
            response = self.response(403, message=str(ex))
        except DashboardTimeRangeLimitsShapeError as ex:
            return self.response_400(message=ex.normalized_messages())
        except DashboardInvalidError as ex:
            if ex.errors is not None:
                return self.response(
                    422, message=ex.normalized_messages(), errors=ex.errors
                )
            return self.response_422(message=ex.normalized_messages())
        except TimeRangeLimitsUnavailableError as ex:
            return json_error_response([ex.error], status=ex.status)
        except DashboardUpdateFailedError as ex:
            logger.error(
                "Error updating model %s: %s",
                self.__class__.__name__,
                str(ex),
                exc_info=True,
            )
            response = self.response_422(message=str(ex))
        return response

    @expose("/<pk>/filters", methods=("PUT",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.put_filters",
        log_to_statsd=False,
    )
    @requires_json
    def put_filters(self, pk: int) -> Response:
        """
        Modify native filters configuration for a dashboard.
        ---
        put:
          summary: Update native filters configuration for a dashboard.
          parameters:
          - in: path
            schema:
              type: integer
            name: pk
          requestBody:
            description: Native filters configuration
            required: true
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/DashboardNativeFiltersConfigUpdateSchema'
          responses:
            200:
              description: Dashboard native filters updated
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        type: array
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
            503:
              $ref: '#/components/responses/503'
        """
        try:
            item = self.update_filters_model_schema.load(request.json, partial=True)
        except ValidationError as error:
            return self.response_400(message=error.messages)

        try:
            configuration = UpdateDashboardNativeFiltersCommand(pk, item).run()
            response = self.response(
                200,
                result=configuration,
            )
        except DashboardNotFoundError:
            response = self.response_404()
        except DashboardForbiddenError:
            response = self.response_403()
        except TagForbiddenError as ex:
            response = self.response(403, message=str(ex))
        except DashboardInvalidError as ex:
            if ex.errors is not None:
                return self.response(
                    422, message=ex.normalized_messages(), errors=ex.errors
                )
            return self.response_422(message=ex.normalized_messages())
        except TimeRangeLimitsUnavailableError as ex:
            return json_error_response(
                [without_stored_value(ex.error)], status=ex.status
            )
        except DashboardNativeFiltersUpdateFailedError as ex:
            logger.error(
                "Error changing native filters for dashboard %s: %s",
                self.__class__.__name__,
                str(ex),
                exc_info=True,
            )
            response = self.response_422(message=str(ex))
        return response

    @expose("/<pk>/chart_customizations", methods=("PUT",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: (
            f"{self.__class__.__name__}.put_chart_customizations"
        ),
        log_to_statsd=False,
    )
    @requires_json
    def put_chart_customizations(self, pk: int) -> Response:
        """
        Modify chart customizations configuration for a dashboard.
        ---
        put:
          summary: Update chart customizations configuration for a dashboard.
          parameters:
          - in: path
            schema:
              type: integer
            name: pk
          requestBody:
            description: Chart customizations configuration
            required: true
            content:
              application/json:
                schema:
                  $ref: >-
                    #/components/schemas/DashboardChartCustomizationsConfigUpdateSchema
          responses:
            200:
              description: Dashboard chart customizations updated
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        type: array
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
            item = self.update_chart_customizations_model_schema.load(
                request.json, partial=True
            )
        except ValidationError as error:
            return self.response_400(message=error.messages)

        try:
            configuration = UpdateDashboardChartCustomizationsCommand(pk, item).run()
            response = self.response(
                200,
                result=configuration,
            )
        except DashboardNotFoundError:
            response = self.response_404()
        except DashboardForbiddenError:
            response = self.response_403()
        except TagForbiddenError as ex:
            response = self.response(403, message=str(ex))
        except DashboardInvalidError as ex:
            if ex.errors is not None:
                return self.response(
                    422, message=ex.normalized_messages(), errors=ex.errors
                )
            return self.response_422(message=ex.normalized_messages())
        except DashboardChartCustomizationsUpdateFailedError as ex:
            logger.error(
                "Error changing chart customizations for dashboard %s: %s",
                self.__class__.__name__,
                str(ex),
                exc_info=True,
            )
            response = self.response_422(message=str(ex))
        return response

    @expose("/<pk>/colors", methods=("PUT",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.put_colors",
        log_to_statsd=False,
    )
    @requires_json
    def put_colors(self, pk: int) -> Response:
        """
        Modify colors configuration for a dashboard.
        ---
        put:
          summary: Update colors configuration for a dashboard.
          parameters:
          - in: path
            schema:
              type: integer
            name: pk
          - in: query
            name: mark_updated
            schema:
              type: boolean
              description: Whether to update the dashboard changed_on field
          requestBody:
            description: Colors configuration
            required: true
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/DashboardColorsConfigUpdateSchema'
          responses:
            200:
              description: Dashboard colors updated
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        type: array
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
            item = self.update_colors_model_schema.load(request.json, partial=True)
        except ValidationError as error:
            return self.response_400(message=error.messages)

        try:
            mark_updated = parse_boolean_string(
                request.args.get("mark_updated", "true")
            )
            UpdateDashboardColorsConfigCommand(pk, item, mark_updated).run()
            response = self.response(200)
        except DashboardNotFoundError:
            response = self.response_404()
        except DashboardForbiddenError:
            response = self.response_403()
        except DashboardInvalidError as ex:
            if ex.errors is not None:
                return self.response(
                    422, message=ex.normalized_messages(), errors=ex.errors
                )
            return self.response_422(message=ex.normalized_messages())
        except DashboardColorsConfigUpdateFailedError as ex:
            logger.error(
                "Error changing color configuration for dashboard %s: %s",
                self.__class__.__name__,
                str(ex),
                exc_info=True,
            )
            response = self.response_422(message=str(ex))
        return response

    @expose("/<id_or_slug>/time_range_limits/", methods=("GET",))
    @validate_feature_flags([FEATURE_FLAG])
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: (
            f"{self.__class__.__name__}.get_time_range_limits"
        ),
        log_to_statsd=False,
    )
    @with_dashboard
    def get_time_range_limits(self, dash: Dashboard) -> Response:
        """Get the time range limits that apply to a dashboard.
        ---
        get:
          summary: Get the time range limits of a dashboard
          parameters:
          - in: path
            schema:
              type: string
            name: id_or_slug
            description: Either the id of the dashboard, or its slug
          responses:
            200:
              description: The global, dashboard and effective time range limits
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        $ref: '#/components/schemas/TimeRangeLimitsDashboardSchema'
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            404:
              $ref: '#/components/responses/404'
            503:
              $ref: '#/components/responses/503'
        """
        try:
            with limit_scope(dashboard_id=dash.id):
                return self.response(
                    200, result=dashboard_limits_payload(dash, datetime.now())
                )
        except TimeRangeLimitsUnavailableError as ex:
            return json_error_response(
                [
                    with_unit_repair_details(
                        without_stored_value(
                            ex.error, keep_for_level_editor=True, dashboard=dash
                        ),
                        dash,
                    )
                ],
                status=ex.status,
            )

    @expose("/<id_or_slug>/time_range_limits/charts/", methods=("GET",))
    @validate_feature_flags([FEATURE_FLAG])
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: (
            f"{self.__class__.__name__}.get_time_range_limits_charts"
        ),
        log_to_statsd=False,
    )
    @with_dashboard
    @parse_rison(get_time_range_limits_charts_schema)
    def get_time_range_limits_charts(self, dash: Dashboard, **kwargs: Any) -> Response:
        """List the charts and filter defaults a dashboard policy would refuse.
        ---
        get:
          summary: List the charts and filter defaults a dashboard policy would refuse
          description: >-
            Checks the dashboard's saved charts and time range filter defaults
            against a proposed dashboard policy, as chart data queries are
            checked. Also answers what the editor shows for the policy: field
            errors, what it enforces with the global policy, and the dataset
            rules that are stricter. A policy with field errors (one the
            limits PUT refuses with 422) checks no chart. Writes nothing and
            runs no data query.
          parameters:
          - in: path
            schema:
              type: string
            name: id_or_slug
            description: Either the id of the dashboard, or its slug
          - in: query
            name: q
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/get_time_range_limits_charts_schema'
          responses:
            200:
              description: The charts and filter defaults the policy would refuse
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        $ref: '#/components/schemas/TimeRangeLimitsChartsSchema'
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            404:
              $ref: '#/components/responses/404'
            503:
              $ref: '#/components/responses/503'
        """
        try:
            security_manager.raise_for_editorship(dash)
        except SupersetSecurityException:
            return self.response_403()
        try:
            with limit_scope(dashboard_id=dash.id):
                slices = dash.slices
                DashboardDAO.prefetch_chart_access(dash)
                charts = [
                    chart
                    for chart in slices
                    if security_manager.can_access_chart(chart)
                ]
                charts.sort(key=lambda chart: chart.id)
                truncated = len(charts) > DATASET_SAVE_CHECK_MAX_CHARTS
                charts = charts[:DATASET_SAVE_CHECK_MAX_CHARTS]
                levels = load_stored_levels(chart_datasets(charts))
                policy, field_errors = proposed_policy(
                    kwargs["rison"],
                    dash.json_metadata,
                    "dashboard",
                    lambda: stored_dashboard_limits(dash),
                    levels.global_limits,
                )
                fields = editor_fields(
                    policy,
                    field_errors,
                    levels.global_limits,
                    "dashboard",
                    readable_dataset_policies(dash),
                )
                # A policy the PUT would refuse checks no chart, so its field
                # errors come back at once.
                result = (
                    unchecked_save_check()
                    if field_errors
                    else dashboard_save_check(
                        dash,
                        levels,
                        policy,
                        datetime.now(),
                        charts,
                    )
                )
        except TimeRangeLimitsUnavailableError as ex:
            return json_error_response(
                [
                    without_stored_value(
                        ex.error, keep_for_level_editor=True, dashboard=dash
                    )
                ],
                status=ex.status,
            )
        except ProposedPolicyError as ex:
            return self.response_400(message=ex.messages)
        return self.response(200, result={**result, "truncated": truncated, **fields})

    @expose("/<id_or_slug>/time_range_limits/", methods=("PUT",))
    @validate_feature_flags([FEATURE_FLAG])
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: (
            f"{self.__class__.__name__}.put_time_range_limits"
        ),
        log_to_statsd=False,
    )
    @requires_json
    @with_dashboard
    def put_time_range_limits(self, dash: Dashboard) -> Response:
        """Replace or remove the time range limits of a dashboard.
        ---
        put:
          summary: Replace or remove the time range limits of a dashboard
          parameters:
          - in: path
            schema:
              type: string
            name: id_or_slug
            description: Either the id of the dashboard, or its slug
          requestBody:
            description: The dashboard's time range limits
            required: true
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/DashboardTimeRangeLimitsPutSchema'
          responses:
            200:
              description: The global, dashboard and effective time range limits
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        $ref: '#/components/schemas/TimeRangeLimitsDashboardSchema'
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
            503:
              $ref: '#/components/responses/503'
        """
        try:
            item = DashboardTimeRangeLimitsPutSchema().load(request.json)
        except ValidationError as error:
            return self.response_400(message=error.messages)

        try:
            with limit_scope(dashboard_id=dash.id):
                result = UpdateDashboardTimeRangeLimitsCommand(
                    dash, item["policy"]
                ).run()
        except DashboardForbiddenError:
            return self.response_403()
        except DashboardInvalidError as ex:
            return self.response_422(message=ex.normalized_messages())
        except TimeRangeLimitsUnavailableError as ex:
            return json_error_response(
                [without_stored_value(ex.error)], status=ex.status
            )
        except DashboardUpdateFailedError as ex:
            logger.error(
                "Error updating time range limits for dashboard %s: %s",
                dash.id,
                str(ex),
                exc_info=True,
            )
            return self.response_422(message=str(ex))
        return self.response(200, result=result)

    @expose("/<pk>", methods=("DELETE",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.delete",
        log_to_statsd=False,
    )
    def delete(self, pk: int) -> Response:
        """Delete a dashboard.

        When the ``SOFT_DELETE`` feature flag is enabled, marks the dashboard
        as deleted (sets ``deleted_at``) and hides it from list/detail
        endpoints; the row is preserved and recoverable via
        ``POST /api/v1/dashboard/<uuid>/restore`` by an editor or admin.
        With the flag disabled (the default), the dashboard is permanently
        hard-deleted and is not recoverable.
        ---
        delete:
          summary: Delete a dashboard (soft delete, recoverable via restore,
            when the SOFT_DELETE feature flag is enabled; permanent otherwise)
          parameters:
          - in: path
            schema:
              type: integer
            name: pk
          responses:
            200:
              description: Dashboard deleted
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
            DeleteDashboardCommand([pk]).run()
            return self.response(200, message="OK")
        except DashboardNotFoundError:
            return self.response_404()
        except DashboardForbiddenError:
            return self.response_403()
        except DashboardDeleteFailedError as ex:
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
        """Bulk delete dashboards.

        When the ``SOFT_DELETE`` feature flag is enabled, marks each dashboard
        as deleted (sets ``deleted_at``) and hides it from list/detail
        endpoints; rows are preserved and recoverable via
        ``POST /api/v1/dashboard/<uuid>/restore`` by an editor or admin.
        With the flag disabled (the default), the dashboards are permanently
        hard-deleted and are not recoverable.
        ---
        delete:
          summary: Bulk delete dashboards (soft delete, recoverable via restore,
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
              description: Dashboard bulk delete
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
            DeleteDashboardCommand(item_ids).run()
            return self.response(
                200,
                message=ngettext(
                    "Deleted %(num)d dashboard",
                    "Deleted %(num)d dashboards",
                    num=len(item_ids),
                ),
            )
        except DashboardNotFoundError:
            return self.response_404()
        except DashboardForbiddenError:
            return self.response_403()
        except DashboardDeleteFailedError as ex:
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
        """Restore a soft-deleted dashboard.
        ---
        post:
          summary: Restore a soft-deleted dashboard
          parameters:
          - in: path
            schema:
              type: string
              format: uuid
            name: uuid
          responses:
            200:
              description: Dashboard restored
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
        """Permanently delete a soft-deleted (archived) dashboard.
        ---
        post:
          summary: Permanently delete a soft-deleted dashboard
          description: >-
            Irreversibly remove an archived dashboard and its dependents.
            Limited to owners and admins (same audience as restore).
          parameters:
          - in: path
            schema:
              type: string
              format: uuid
            name: uuid
          responses:
            200:
              description: Dashboard permanently deleted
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
        """Download multiple dashboards as YAML files.
        ---
        get:
          summary: Download multiple dashboards as YAML files
          parameters:
          - in: query
            name: q
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/get_export_ids_schema'
          responses:
            200:
              description: Dashboard export
              content:
                text/plain:
                  schema:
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
            500:
              $ref: '#/components/responses/500'
        """
        # A bundle carries dataset SQL and database metadata a viewer never
        # sees; with ``can_export`` on Public, FAB would serve it unauthenticated.
        if get_user_id() is None:
            return self.response_403()

        requested_ids = kwargs["rison"]

        timestamp = datetime.now().strftime("%Y%m%dT%H%M%S")
        root = f"dashboard_export_{timestamp}"
        filename = f"{root}.zip"

        buf = BytesIO()
        with ZipFile(buf, "w") as bundle:
            try:
                for file_name, file_content in ExportDashboardsCommand(
                    requested_ids
                ).run():
                    write_zip_entry(
                        bundle, f"{root}/{file_name}", file_content().encode()
                    )
            except (DashboardNotFoundError, ChartNotFoundError, DatasetNotFoundError):
                # The nested chart and dataset exports hide rows the caller
                # cannot access, so mirror their bare 404 without naming them.
                return self.response_404()
            except SemanticReferenceError as ex:
                return self.response(ex.status, message=ex.message)
        buf.seek(0)

        return send_export_zip(buf, filename)

    @expose("/<pk>/export_as_example/", methods=("GET",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: (
            f"{self.__class__.__name__}.export_as_example"
        ),
        log_to_statsd=False,
    )
    def export_as_example(self, pk: int) -> Response:
        """Export dashboard as example bundle (Parquet + YAML ZIP).
        ---
        get:
          summary: Export dashboard as example bundle
          description: >-
            Exports a dashboard with its charts and datasets in the example
            format used by the Superset example loading system. The export
            includes Parquet data files and YAML configuration files.
            Charts and native-filter targets that use semantic views are not supported.
          parameters:
          - in: path
            schema:
              type: integer
            name: pk
            description: The dashboard id
          - in: query
            name: export_data
            schema:
              type: boolean
              default: true
            description: Whether to include Parquet data files
          - in: query
            name: sample_rows
            schema:
              type: integer
            description: Limit data export to this many rows per dataset
          responses:
            200:
              description: Example bundle ZIP file
              content:
                application/zip:
                  schema:
                    type: string
                    format: binary
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            404:
              $ref: '#/components/responses/404'
            422:
              description: The dashboard contains unsupported semantic-view assets
            500:
              $ref: '#/components/responses/500'
        """
        # Gated by its own ``can_export_as_example`` permission. Like the bundle
        # export, it is refused for sessions with no user id.
        if get_user_id() is None:
            return self.response_403()

        # Get optional query params
        export_data = request.args.get("export_data", "true").lower() == "true"
        sample_rows = request.args.get("sample_rows", type=int)

        # Build ZIP from command output
        buf = BytesIO()
        try:
            with ZipFile(buf, "w") as bundle:
                for filename, content_fn in ExportExampleCommand(
                    pk, export_data, sample_rows
                ).run():
                    bundle.writestr(filename, content_fn())
        except DashboardNotFoundError:
            return self.response_404()
        except ExportExampleSemanticViewError as ex:
            return self.response_422(message=str(ex))

        buf.seek(0)

        # Generate filename from dashboard slug or ID
        if dashboard := self.datamodel.get(pk):
            # Sanitize slug for filename
            slug = dashboard.slug or f"dashboard_{pk}"
            safe_name = "".join(c if c.isalnum() or c in "._-" else "_" for c in slug)
        else:
            safe_name = f"dashboard_{pk}"

        filename = f"{safe_name}_example.zip"

        return send_export_zip(buf, filename)

    @expose("/<pk>/export_xlsx/", methods=("POST",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.export_xlsx",
        log_to_statsd=False,
    )
    def export_xlsx(self, pk: int) -> WerkzeugResponse:  # noqa: C901
        """Export all of a dashboard's chart data to an Excel workbook.
        ---
        post:
          summary: Export dashboard chart data to Excel
          description: >-
            Writes each chart to a worksheet. With export storage configured,
            the work is queued: the requesting user is emailed a download link
            when they have an address on file, and either way the returned job
            id can be polled at export_xlsx/status/<job_id>/ for status and,
            once ready, the download link. Without export storage, eligible
            data workbooks are returned in the response.
          parameters:
          - in: path
            schema:
              type: integer
            name: pk
            description: The dashboard id
          - in: query
            name: download_reason
            description: >-
              Why the data is being downloaded. Required when the
              REQUIRE_DOWNLOAD_REASON setting is enabled; recorded in the
              event log.
            schema:
              type: string
          requestBody:
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/DashboardExportXlsxPostSchema'
          responses:
            200:
              description: The exported workbook, built during this request
              content:
                application/vnd.openxmlformats-officedocument.spreadsheetml.sheet:
                  schema:
                    type: string
                    format: binary
            202:
              description: Export task accepted
              content:
                application/json:
                  schema:
                    $ref: '#/components/schemas/DashboardExportXlsxResponseSchema'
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
        # Keep the request guards and two delivery paths together.
        # Resolve the path once so its checks and delivery cannot diverge.
        queued = is_background_export_available()
        try:
            # Tolerate an empty/non-JSON body (e.g. a POST with no Content-Type);
            # request.json would otherwise raise 415.
            payload = DashboardExportXlsxPostSchema().load(
                request.get_json(silent=True) or {}
            )
        except ValidationError as error:
            return self.response_400(message=error.messages)

        # Dashboard-wide Excel export is a data download like any other.
        # ``@safe`` would turn the 400 SupersetErrorException into a generic 500,
        # so render the SIP-40 envelope directly (same as ``requires_json``).
        try:
            check_download_reason()
        except DownloadReasonRequiredError as ex:
            return json_error_response([ex.error], status=ex.status)

        # Image exports require the screenshot feature flags; data exports do not.
        if payload.get("mode") == "images" and not (
            is_feature_enabled("ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS")
            and is_feature_enabled("ENABLE_DASHBOARD_DOWNLOAD_WEBDRIVER_SCREENSHOT")
        ):
            return self.response_404()

        # The webdriver cannot render without a real user identity (guest or
        # anonymous); same predicate the UI hides the option on.
        if payload.get("mode") == "images" and get_user_id() is None:
            return self.response(403, message="Image export requires a signed-in user.")

        dashboard = cast(Dashboard, self.datamodel.get(pk, self._base_filters))
        if not dashboard:
            return self.response_404()
        try:
            security_manager.raise_for_access(dashboard=dashboard)
        except SupersetSecurityException:
            return self.response_403()

        # A requester with no email on file (e.g. an embedded/guest session)
        # still gets a usable export: a queued export is polled at
        # export_xlsx_status/<job_id>/, and a direct download needs no email.
        if not dashboard.slices:
            return self.response_400(
                message=gettext("Dashboard has no charts to export.")
            )

        active_data_mask = payload.get("active_data_mask", {})
        mode = payload.get("mode", "data")

        if not queued and mode == EXPORT_MODE_IMAGES:
            # Webdriver rendering is too slow and unbounded for a web request.
            return self.response_400(
                message=gettext(
                    "Exporting images to Excel requires background exports. "
                    "Ask an administrator to enable them, or export the "
                    "dashboard's data instead."
                )
            )

        # Allow one export per user and dashboard across web and worker processes.
        # The TTL releases the lock if normal cleanup fails.
        # A guest/embedded requester has no DB-backed user id (GuestUser carries
        # no ``id`` attribute at all), so guests get a stable slot derived from
        # their token; the task reconstructs the guest (with the token's RLS
        # rules and resource claims) from the token payload passed alongside.
        user_id = get_user_id()
        guest_token_payload = (
            getattr(g.user, "guest_token", None) if user_id is None else None
        )
        lock_params = export_lock_params(
            user_id or guest_lock_slot(guest_token_payload), dashboard.id
        )
        acquire_lock = AcquireDistributedLock(
            EXPORT_LOCK_NAMESPACE,
            lock_params,
            ttl_seconds=EXPORT_LOCK_TTL_SECONDS,
        )
        try:
            acquire_lock.run()
        except LockAlreadyHeldException:
            return self.response(
                202,
                message="An Excel export for this dashboard is already in progress.",
            )
        # Every release is checked against this acquisition's token, so an export
        # that outlives the TTL cannot delete the lock of whoever acquired next.
        lock_token = acquire_lock.token

        job_id = str(uuid.uuid4())
        if queued:
            return self._export_xlsx_queued(
                dashboard,
                user_id,
                guest_token_payload,
                active_data_mask,
                mode,
                job_id,
                lock_params,
                lock_token,
            )

        # Plan after locking because query-context resolution can be expensive.
        # Release here unless the inline exporter takes over cleanup.
        lock_delegated = False
        try:
            plan: InlineExportPlan = plan_inline_export(dashboard)
            if not plan.fits_row_budget:
                return self.response_400(
                    message=gettext(
                        "This dashboard has too much data to download directly. "
                        "Ask an administrator to enable background exports, or "
                        "lower the row limits of its charts."
                    )
                )
            if plan.needs_background_export:
                return self.response_400(
                    message=gettext(
                        "None of this dashboard's charts can be downloaded "
                        "directly. Ask an administrator to enable background "
                        "exports."
                    )
                )
            lock_delegated = True
            return self._export_xlsx_inline(
                dashboard,
                active_data_mask,
                job_id,
                lock_params,
                lock_token,
                plan,
            )
        finally:
            if not lock_delegated:
                try:
                    ReleaseDistributedLock(
                        EXPORT_LOCK_NAMESPACE, lock_params, token=lock_token
                    ).run()
                except Exception:  # pylint: disable=broad-except
                    # The TTL is the fallback if release fails.
                    logger.exception(
                        "Failed to release in-flight export lock for dashboard %s",
                        dashboard.id,
                    )

    def _export_xlsx_queued(  # pylint: disable=too-many-arguments
        self,
        dashboard: Dashboard,
        user_id: int | None,
        guest_token: GuestToken | None,
        active_data_mask: dict[str, Any],
        mode: str,
        job_id: str,
        lock_params: dict[str, int],
        lock_token: str,
    ) -> WerkzeugResponse:
        """Queue an export for upload and delivery by email or status polling."""
        try:
            export_dashboard_excel.apply_async(
                kwargs={
                    "dashboard_id": dashboard.id,
                    "user_id": user_id,
                    "active_data_mask": active_data_mask,
                    "job_id": job_id,
                    "mode": mode,
                    "guest_token": guest_token,
                    "lock_token": lock_token,
                },
                task_id=job_id,
            )
        except Exception:
            # No task will release the lock if enqueueing fails.
            ReleaseDistributedLock(
                EXPORT_LOCK_NAMESPACE, lock_params, token=lock_token
            ).run()
            raise
        return self.response(202, job_id=job_id)

    @staticmethod
    def _export_xlsx_inline(  # pylint: disable=too-many-arguments
        dashboard: Dashboard,
        active_data_mask: dict[str, Any],
        job_id: str,
        lock_params: dict[str, int],
        lock_token: str,
        plan: InlineExportPlan,
    ) -> WerkzeugResponse:
        """Build a planned data export and return it in the response."""
        tmp_path: str | None = None
        try:
            file_descriptor, tmp_path = tempfile.mkstemp(
                suffix=".xlsx", prefix=f"dash-export-{job_id}-"
            )
            os.close(file_descriptor)

            build_workbook(
                tmp_path,
                dashboard,
                active_data_mask,
                job_id,
                EXPORT_MODE_DATA,
                g.user,
                query_contexts=plan.query_contexts,
                skipped_charts=plan.skipped,
            )
            # A dashboard may be untitled; fall back the same way the task does.
            filename = get_filename(
                dashboard.dashboard_title or f"Dashboard {dashboard.id}",
                dashboard.id,
                skip_id=False,
            )
            response = send_file(
                tmp_path,
                mimetype=(
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                ),
                as_attachment=True,
                download_name=f"{filename}.xlsx",
                conditional=False,
                max_age=0,
            )
        except Exception:
            if tmp_path and os.path.exists(tmp_path):
                os.remove(tmp_path)
            raise
        finally:
            try:
                ReleaseDistributedLock(
                    EXPORT_LOCK_NAMESPACE, lock_params, token=lock_token
                ).run()
            except Exception:  # pylint: disable=broad-except
                # The TTL is the fallback if release fails.
                logger.exception(
                    "Failed to release in-flight export lock for dashboard %s",
                    dashboard.id,
                )

        assert tmp_path is not None

        def cleanup() -> None:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)

        response.response = ClosingIterator(response.response, [cleanup])
        # Same cache policy as a download from export storage.
        after_this_request(_never_cache)
        return response

    @expose("/export_xlsx/status/<uuid:job_id>/", methods=("GET",))
    @protect()
    @safe
    @statsd_metrics
    def export_xlsx_status(self, job_id: uuid.UUID) -> WerkzeugResponse:
        """Poll the status of an in-flight or completed Excel export.
        ---
        get:
          summary: Poll the status of a dashboard Excel export job
          description: >-
            For a session with no email address to be notified at (e.g. an
            embedded/guest session), the frontend polls this endpoint with the
            job_id from the export_xlsx response instead of waiting for an
            email. Behind the same @protect() as the export request itself,
            unlike the login-free download_xlsx stream (which also has to
            work when clicked from a plain email link, possibly with no
            active session at all).
          parameters:
          - in: path
            schema:
              type: string
              format: uuid
            name: job_id
            description: The job_id from the export_xlsx response
          responses:
            200:
              description: >-
                Job status: {"status": "pending"} while queued,
                {"status": "running"} once a worker has started executing,
                {"status": "ready", "download_url": "..."} once the file is
                available, or {"status": "error", "message": "..."} if the
                export failed.
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
        """
        after_this_request(_never_cache)
        payload = get_export_status(job_id)
        if payload is None:
            return self.response(200, status="pending")
        if payload.get("status") == STATUS_READY:
            # Never report ready for a link the download endpoint will refuse:
            # an unset backend (config cleared since upload) 501s there, and a
            # mismatched backend 410s. Both mean the file cannot be served.
            storage_backend = current_app.config["EXPORT_STORAGE"].get("backend")
            if storage_backend is None or not _link_backend_matches(
                payload.get("backend")
            ):
                return self.response(
                    200, status=STATUS_ERROR, message="This download has expired."
                )
            return self.response(
                200, status=STATUS_READY, download_url=download_path(job_id)
            )
        if payload.get("status") == STATUS_ERROR:
            return self.response(
                200, status=STATUS_ERROR, message=payload.get("message")
            )
        if payload.get("status") == STATUS_RUNNING:
            return self.response(200, status=STATUS_RUNNING)
        return self.response(200, status="pending")

    def get_method_permission(self, method_name: str) -> str:
        # download_xlsx is intentionally login-free (no @protect): the
        # unguessable job_id is the credential, and dashboard access was
        # already checked when the export was requested. Map it to no
        # permission so FAB neither requires auth nor advertises a security
        # requirement for it in the OpenAPI spec.
        if method_name == "download_xlsx":
            return ""
        return super().get_method_permission(method_name)

    @expose("/export_xlsx/download/<uuid:job_id>/", methods=("GET",))
    @safe
    @statsd_metrics
    def download_xlsx(self, job_id: uuid.UUID) -> WerkzeugResponse:
        """Stream a completed Excel export from storage.
        ---
        get:
          summary: Download a completed dashboard Excel export
          security: []
          description: >-
            Intentionally requires no login: the unguessable job_id, emailed
            only to the original requester (or handed to their own session
            via export_xlsx_status), is the credential. The dashboard access
            check already ran once, when the export was requested -- see
            security_manager.raise_for_access in export_xlsx. The file
            streams through Superset with the deployment's own storage
            credentials instead of redirecting to a signed storage URL, so
            it works for ambient identities that cannot sign (e.g. workload
            identity federation) and never mints a bearer URL Superset
            cannot observe or revoke.
          parameters:
          - in: path
            schema:
              type: string
              format: uuid
            name: job_id
            description: The job_id from the export_xlsx response
          responses:
            200:
              description: The .xlsx file as an attachment
            410:
              description: The link is unknown, expired, or the export failed
            501:
              description: Excel export is not configured on this server
        """
        after_this_request(_never_cache)
        resolved = resolve_download_link(job_id)
        if resolved is None:
            return self.response(410, message="This download link has expired.")
        bucket, key, uploaded_backend = resolved
        storage_backend = current_app.config["EXPORT_STORAGE"].get("backend")
        if storage_backend is None:
            # A link can only exist if a backend was configured when the export
            # ran, so reaching this means the config was cleared since then.
            return self.response(
                501, message="Excel export is not configured on this server."
            )
        if not _link_backend_matches(uploaded_backend):
            # Don't read another backend's upload; expire the link instead.
            return self.response(410, message="This download link has expired.")
        try:
            # Existence is checked eagerly, so a missing object is a clean 410.
            size, chunks = storage_backend.download(bucket, key)
        except FileNotFoundError:
            return self.response(410, message="This download link has expired.")
        return Response(
            stream_with_context(chunks),
            mimetype=(
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            ),
            headers={
                # With a declared length, a stream that dies midway is a
                # failed download in the browser, not a corrupt file.
                "Content-Length": str(size),
                "Content-Disposition": f'attachment; filename="{job_id}.xlsx"',
            },
        )

    def _validate_permalink_for_dashboard(
        self, permalink_key: str, dashboard: Dashboard
    ) -> WerkzeugResponse | None:
        """
        Resolve (and access-check, as the calling user) a caller-supplied
        permalink key, and confirm it belongs to `dashboard`.

        A permalink key is resolved as the calling user, before it's ever
        handed to the (potentially more-privileged) screenshot executor --
        otherwise a caller with access only to `dashboard` could pass the
        permalink key of a dashboard they can't access and have it rendered
        under the executor's identity.

        :returns: An error response if the key doesn't resolve, isn't
            accessible to the caller, or belongs to a different dashboard;
            ``None`` if it's valid for `dashboard`.
        """
        try:
            permalink_value = GetDashboardPermalinkCommand(permalink_key).run()
        except DashboardPermalinkGetFailedError:
            return self.response_404()
        except DashboardAccessDeniedError:
            return self.response_403()
        if not permalink_value:
            return self.response_404()
        try:
            permalink_dashboard = DashboardDAO.get_by_id_or_slug(
                permalink_value["dashboardId"]
            )
        except DashboardAccessDeniedError:
            return self.response_403()
        except DashboardNotFoundError:
            return self.response_404()
        if permalink_dashboard.id != dashboard.id:
            return self.response_403()
        return None

    @expose("/<pk>/cache_dashboard_screenshot/", methods=("POST",))
    @validate_feature_flags(["THUMBNAILS", "ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS"])
    @protect()
    @parse_rison(screenshot_query_schema)
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: (
            f"{self.__class__.__name__}.cache_dashboard_screenshot"
        ),
        log_to_statsd=False,
    )
    def cache_dashboard_screenshot(  # noqa: C901
        self, pk: int, **kwargs: Any
    ) -> WerkzeugResponse:
        """Compute and cache a screenshot.
        ---
        post:
          summary: Compute and cache a screenshot
          parameters:
          - in: path
            schema:
              type: integer
            name: pk
          requestBody:
            content:
              application/json:
                  schema:
                    $ref: '#/components/schemas/DashboardScreenshotPostSchema'
          responses:
            200:
              description: Existing dashboard screenshot task status
              content:
                application/json:
                  schema:
                    $ref: "#/components/schemas/DashboardCacheScreenshotResponseSchema"
            202:
              description: Dashboard async result
              content:
                application/json:
                  schema:
                    $ref: "#/components/schemas/DashboardCacheScreenshotResponseSchema"
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            404:
              $ref: '#/components/responses/404'
            500:
              $ref: '#/components/responses/500'
            503:
              description: Screenshot cache unavailable
        """
        if is_feature_enabled(
            "GRANULAR_EXPORT_CONTROLS"
        ) and not security_manager.can_access("can_export_image", "Superset"):
            return self.response_403()
        try:
            payload = CacheScreenshotSchema().load(request.json)
        except ValidationError as error:
            return self.response_400(message=error.messages)
        dashboard = cast(Dashboard, self.datamodel.get(pk, self._base_filters))
        if not dashboard:
            return self.response_404()
        if is_semantic_image_unavailable(dashboard):
            return self.response(404, message=semantic_image_refusal_message(dashboard))

        window_size = (
            kwargs["rison"].get("window_size") or DEFAULT_DASHBOARD_WINDOW_SIZE
        )
        # Don't shrink the image if thumb_size is not specified
        thumb_size = kwargs["rison"].get("thumb_size") or window_size
        force = kwargs["rison"].get("force", False)
        dashboard_state: DashboardPermalinkState = {
            "dataMask": payload.get("dataMask", {}),
            "activeTabs": payload.get("activeTabs", []),
            "anchor": payload.get("anchor", ""),
            "urlParams": payload.get("urlParams", []),
        }
        if payload.get("chartStates"):
            dashboard_state["chartStates"] = payload["chartStates"]

        # if the permalink key is provided, dashboard_state will be ignored
        # else, create a permalink key from the dashboard_state
        permalink_key = payload.get("permalinkKey", None)
        if permalink_key:
            if error_response := self._validate_permalink_for_dashboard(
                permalink_key, dashboard
            ):
                return error_response
        else:
            permalink_key = CreateDashboardPermalinkCommand(
                dashboard_id=str(dashboard.id),
                state=dashboard_state,
            ).run()

        dashboard_url = get_url_path("Superset.dashboard_permalink", key=permalink_key)
        screenshot_obj = DashboardScreenshot(dashboard_url, dashboard.digest)
        cache_scope = f"dashboard:{dashboard.id}"
        request_cache_key = screenshot_obj.get_api_request_cache_key(
            window_size,
            thumb_size,
            permalink_key,
            cache_scope,
            guest_key=get_current_guest_subscriber_key(),
        )

        def build_response(
            status_code: int,
            cache_key: str,
            cache_payload: ScreenshotCachePayload,
        ) -> WerkzeugResponse:
            return self.response(
                status_code,
                cache_key=cache_key,
                dashboard_url=dashboard_url,
                image_url=get_url_path(
                    "DashboardRestApi.screenshot",
                    pk=dashboard.id,
                    digest=cache_key,
                ),
                task_timeout_seconds=(
                    2 * current_app.config["THUMBNAIL_COMPUTING_CACHE_TTL"]
                ),
                task_updated_at=cache_payload.get_timestamp(),
                task_status=cache_payload.get_status(),
            )

        def get_current_cache_key() -> str | None:
            return screenshot_obj.get_current_api_generation_cache_key(
                request_cache_key,
                cache_scope,
            )

        def get_generation(
            cache_key: str | None = None,
        ) -> tuple[str | None, ScreenshotCachePayload | None]:
            cache_key = cache_key or get_current_cache_key()
            return (
                cache_key,
                (
                    screenshot_obj.get_from_cache_key(
                        cache_key,
                        raise_on_error=True,
                    )
                    if cache_key
                    else None
                ),
            )

        def force_needs_new_generation(cache_payload: ScreenshotCachePayload) -> bool:
            """A forced download cannot join a generation carrying an older capture."""
            if not force or cache_payload.is_updated():
                return False
            try:
                cache_payload.get_image()
            except ScreenshotImageNotAvailableException:
                return False
            return True

        def should_enqueue(cache_payload: ScreenshotCachePayload) -> bool:
            if force_needs_new_generation(cache_payload):
                return True
            # The read path only serves the current digest, so re-render a
            # finished entry carrying another (or none). In-progress entries are
            # left alone: the worker stamps the current digest when it renders.
            if (
                not cache_payload.is_in_progress()
                and cache_payload.get_digest() != screenshot_obj.digest
            ):
                return True
            return cache_payload.should_enqueue_task(
                force,
                expected_scope=cache_scope,
                force_retry_after_seconds=SCREENSHOT_API_FORCE_RETRY_SECONDS,
                # Only DashboardScreenshot opts in: a stale-but-valid UPDATED
                # generation older than THUMBNAIL_UPDATED_CACHE_TTL enqueues a
                # refresh while the old generation stays servable.
                check_updated_staleness=screenshot_obj.supports_updated_staleness,
            )

        try:
            observed_cache_key, observed_payload = get_generation()
        except ScreenshotCacheError:
            logger.exception("Screenshot cache read failed: %s", request_cache_key)
            return self.response(
                503,
                message=gettext("Screenshot cache is unavailable"),
            )

        if (
            observed_cache_key
            and observed_payload
            and not should_enqueue(observed_payload)
        ):
            return build_response(200, observed_cache_key, observed_payload)

        # Publish Pending before broker I/O so contenders can join it without
        # waiting for the producer lock's full lease. Keep broker publication
        # inside the lock to coalesce simultaneous forced requests, but never
        # mutate the pointer after broker I/O because the lease may have expired.
        lock_deadline = time.monotonic() + SCREENSHOT_API_LOCK_WAIT_SECONDS
        while True:
            lock_response: WerkzeugResponse | None = None
            try:
                with DistributedLock(
                    namespace=SCREENSHOT_API_LOCK_NAMESPACE,
                    request_cache_key=request_cache_key,
                    ttl_seconds=SCREENSHOT_API_LOCK_TTL_SECONDS,
                ):
                    try:
                        cache_key, cached_payload = get_generation()
                    except ScreenshotCacheError:
                        logger.exception(
                            "Screenshot cache read failed: %s",
                            request_cache_key,
                        )
                        lock_response = self.response(
                            503,
                            message=gettext("Screenshot cache is unavailable"),
                        )
                        return lock_response

                    cache_payload = cached_payload or ScreenshotCachePayload(
                        scope=cache_scope
                    )
                    if cached_payload is not None:
                        if cache_key is None:
                            logger.error(
                                "Screenshot generation payload has no cache key: %s",
                                request_cache_key,
                            )
                            lock_response = self.response(
                                503,
                                message=gettext("Screenshot cache is unavailable"),
                            )
                            return lock_response
                        if not force_needs_new_generation(cache_payload) and (
                            cache_key != observed_cache_key
                            or not should_enqueue(cache_payload)
                        ):
                            lock_response = build_response(
                                200, cache_key, cache_payload
                            )
                            return lock_response

                    logger.info("Triggering screenshot ASYNC")
                    next_cache_key = screenshot_obj.get_next_api_generation_cache_key(
                        request_cache_key,
                        cache_key,
                    )
                    cache_payload = ScreenshotCachePayload(
                        scope=cache_scope, digest=screenshot_obj.digest
                    )
                    cache_payload.pending()
                    # A force-less staleness refresh of a still-valid capture must
                    # not publish an imageless successor: carry the prior
                    # generation's last-good image onto this in-progress payload so
                    # the read path keeps serving it while the refresh renders, and
                    # a failed render retains it (ERROR keeps the image) instead of
                    # leaving image_url at 404 for the error backoff. Any valid,
                    # scope- and digest-matching retained image qualifies -- not
                    # only UPDATED -- so the image also survives a retry that
                    # rotates to a fresh generation after a prior render failed
                    # (whose predecessor is ERROR, still carrying the last-good
                    # bytes). The successor stays PENDING, so concurrent producers
                    # still coalesce and the worker still recomputes it. Skipped for
                    # an explicit force (the caller asked to discard the capture),
                    # for a scope mismatch (must never serve another object's
                    # image), and for a digest mismatch (the worker stamps the
                    # current digest on this entry before it renders, so only an
                    # image produced under that same digest may be carried over).
                    if (
                        not force
                        and cached_payload is not None
                        and cached_payload.get_scope() == cache_scope
                        and cached_payload.get_digest() == screenshot_obj.digest
                        and cached_payload.get_invalid_image_reason() is None
                    ):
                        try:
                            cache_payload.retain_image(
                                cached_payload.get_image().read()
                            )
                        except ScreenshotImageNotAvailableException:
                            pass
                    try:
                        screenshot_obj.store_cache_payload(
                            next_cache_key,
                            cache_payload,
                        )
                        # Make the reservation visible before broker I/O. A
                        # failed publish is converted to terminal Error, and an
                        # explicit force can replace an abandoned reservation
                        # after the producer lease.
                        published = screenshot_obj.set_current_api_generation_cache_key(
                            request_cache_key,
                            next_cache_key,
                            cache_scope,
                            cache_key,
                        )
                    except ScreenshotCacheError:
                        logger.exception(
                            "Screenshot task preparation failed: %s",
                            next_cache_key,
                        )
                        lock_response = self.response(
                            503,
                            message=gettext("Screenshot cache is unavailable"),
                        )
                        return lock_response

                    if not published:
                        try:
                            winner_cache_key, winner_payload = get_generation()
                        except ScreenshotCacheError:
                            logger.exception(
                                "Screenshot generation winner read failed: %s",
                                request_cache_key,
                            )
                            lock_response = self.response(
                                503,
                                message=gettext("Screenshot cache is unavailable"),
                            )
                            return lock_response
                        if winner_cache_key is None or winner_payload is None:
                            logger.error(
                                "Screenshot generation publication lost without a "
                                "readable winner: %s",
                                request_cache_key,
                            )
                            lock_response = self.response(
                                503,
                                message=gettext("Screenshot cache is unavailable"),
                            )
                            return lock_response
                        if force_needs_new_generation(winner_payload):
                            if time.monotonic() >= lock_deadline:
                                lock_response = self.response(
                                    503,
                                    message=gettext(
                                        "Screenshot request is temporarily unavailable"
                                    ),
                                )
                                return lock_response
                            continue
                        lock_response = build_response(
                            200,
                            winner_cache_key,
                            winner_payload,
                        )
                        return lock_response

                    guest_user = security_manager.get_current_guest_user_if_guest()
                    try:
                        cache_dashboard_screenshot.delay(
                            username=get_current_user(),
                            guest_token=guest_user.guest_token if guest_user else None,
                            dashboard_id=dashboard.id,
                            dashboard_url=dashboard_url,
                            thumb_size=thumb_size,
                            window_size=window_size,
                            cache_key=next_cache_key,
                            # The API selected a unique generation. Duplicate
                            # deliveries should never force a completed result
                            # to recompute.
                            force=False,
                        )
                    except Exception:  # pylint: disable=broad-except
                        screenshot_obj.mark_cache_error_if_incomplete(
                            next_cache_key,
                            cache_scope,
                        )
                        raise
                    lock_response = build_response(202, next_cache_key, cache_payload)
                    return lock_response
            except ReleaseDistributedLockFailedException:
                if lock_response is not None:
                    logger.warning(
                        "Screenshot request completed but its producer lock could "
                        "not be released: %s",
                        request_cache_key,
                        exc_info=True,
                    )
                    return lock_response
                logger.exception(
                    "Could not release screenshot producer lock: %s",
                    request_cache_key,
                )
                return self.response(
                    503,
                    message=gettext("Screenshot request is temporarily unavailable"),
                )
            except LockAlreadyHeldException:
                try:
                    cache_key = get_current_cache_key()
                except ScreenshotCacheError:
                    logger.exception(
                        "Screenshot request pointer read failed while awaiting "
                        "producer: %s",
                        request_cache_key,
                    )
                    return self.response(
                        503,
                        message=gettext("Screenshot cache is unavailable"),
                    )

                if cache_key and cache_key != observed_cache_key:
                    try:
                        _, current_payload = get_generation(cache_key)
                    except ScreenshotCacheError:
                        logger.exception(
                            "Screenshot cache read failed while awaiting producer: %s",
                            request_cache_key,
                        )
                        return self.response(
                            503,
                            message=gettext("Screenshot cache is unavailable"),
                        )
                    if current_payload is None:
                        logger.error(
                            "Published screenshot generation has no payload: %s",
                            cache_key,
                        )
                        return self.response(
                            503,
                            message=gettext("Screenshot cache is unavailable"),
                        )
                    if not force_needs_new_generation(current_payload):
                        return build_response(200, cache_key, current_payload)
                if time.monotonic() >= lock_deadline:
                    logger.warning(
                        "Timed out waiting for screenshot producer: %s",
                        request_cache_key,
                    )
                    return self.response(
                        503,
                        message=gettext(
                            "Screenshot request is temporarily unavailable"
                        ),
                    )
                time.sleep(SCREENSHOT_API_LOCK_RETRY_SECONDS)
            except AcquireDistributedLockFailedException:
                logger.exception(
                    "Could not coordinate screenshot request: %s",
                    request_cache_key,
                )
                return self.response(
                    503,
                    message=gettext("Screenshot request is temporarily unavailable"),
                )

    @expose("/<pk>/screenshot/<digest>/", methods=("GET",))
    @validate_feature_flags(["THUMBNAILS", "ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS"])
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.screenshot",
        log_to_statsd=False,
    )
    def screenshot(self, pk: int, digest: str) -> WerkzeugResponse:
        """Get a computed dashboard screenshot from cache.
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
          - in: query
            name: download_format
            schema:
              type: string
              enum: [png, pdf]
          responses:
            200:
              description: Dashboard thumbnail image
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
        dashboard = self.datamodel.get(pk, self._base_filters)

        # Making sure the dashboard still exists
        if not dashboard:
            return self.response_404()
        if is_semantic_image_unavailable(dashboard):
            return self.response(404, message=semantic_image_refusal_message(dashboard))

        download_format = request.args.get("download_format", "png")

        # fetch the dashboard screenshot using the current user and cache if set

        if cache_payload := DashboardScreenshot.get_from_cache_key(digest):
            # The digest is caller-supplied and cache entries are shared across
            # every dashboard (and, via the same backend, charts) -- without
            # this check any cache_key learned for one dashboard would serve
            # its image under a different, merely-accessible `pk`.
            if cache_payload.get_scope() != f"dashboard:{dashboard.id}":
                return self.response_404()
            try:
                image = cache_payload.get_image()
            except ScreenshotImageNotAvailableException:
                return self.response(
                    404,
                    message=gettext("Not found"),
                    extra={"task_status": cache_payload.get_status()},
                )
            # Refuse an image not rendered under the current request's digest
            # (mirrors the chart read path). A finished entry never becomes
            # servable, so report Error to stop pollers; an in-progress one keeps
            # its status because the worker stamps the current digest.
            if cache_payload.get_digest() != dashboard.digest:
                status = (
                    cache_payload.get_status()
                    if cache_payload.is_in_progress()
                    else StatusValues.ERROR.value
                )
                return self.response(
                    404, message=gettext("Not found"), extra={"task_status": status}
                )

            filename = get_filename(
                dashboard.dashboard_title or "screenshot", dashboard.id, skip_id=True
            )
            if download_format == "pdf":
                pdf_img = image.getvalue()
                # Convert the screenshot to PDF
                pdf_data = build_pdf_from_screenshots([pdf_img])

                return Response(
                    pdf_data,
                    mimetype="application/pdf",
                    headers={
                        "Content-Disposition": f'attachment; filename="{filename}.pdf"'
                    },
                    direct_passthrough=True,
                )
            if download_format == "png":
                return Response(
                    FileWrapper(image),
                    mimetype="image/png",
                    headers={
                        "Content-Disposition": f'attachment; filename="{filename}.png"'
                    },
                    direct_passthrough=True,
                )
        return self.response_404()

    @expose("/<pk>/thumbnail/<digest>/", methods=("GET",))
    @validate_feature_flags(["THUMBNAILS"])
    @protect()
    @safe
    @parse_rison(thumbnail_query_schema)
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.thumbnail",
        log_to_statsd=False,
    )
    def thumbnail(self, pk: int, digest: str, **kwargs: Any) -> WerkzeugResponse:
        """Compute async or get already computed dashboard thumbnail from cache.
        ---
        get:
          summary: Get dashboard's thumbnail
          description: >-
            Computes async or get already computed dashboard thumbnail from cache.
          parameters:
          - in: path
            schema:
              type: integer
            name: pk
          - in: path
            name: digest
            description: A hex digest that makes this dashboard unique
            schema:
              type: string
          responses:
            200:
              description: Dashboard thumbnail image
              content:
               image/*:
                 schema:
                   type: string
                   format: binary
            202:
              description: Thumbnail does not exist on cache, fired async to compute
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      message:
                        type: string
            302:
              description: Redirects to the current digest
            401:
              $ref: '#/components/responses/401'
            404:
              $ref: '#/components/responses/404'
            422:
              $ref: '#/components/responses/422'
            500:
              $ref: '#/components/responses/500'
        """
        dashboard = cast(Dashboard, self.datamodel.get(pk, self._base_filters))
        if not dashboard:
            return self.response_404()
        if is_semantic_image_unavailable(dashboard):
            return self.response(404, message=semantic_image_refusal_message(dashboard))

        current_user = get_current_user()
        dashboard_url = get_url_path(
            "Superset.dashboard", dashboard_id_or_slug=dashboard.id
        )
        if dashboard.digest != digest:
            self.incr_stats("redirect", self.thumbnail.__name__)
            return redirect(
                url_for(
                    f"{self.__class__.__name__}.thumbnail",
                    pk=pk,
                    digest=dashboard.digest,
                )
            )
        screenshot_obj = DashboardScreenshot(dashboard_url, dashboard.digest)
        cache_key = screenshot_obj.get_cache_key()
        cache_payload = (
            screenshot_obj.get_from_cache_key(cache_key) or ScreenshotCachePayload()
        )
        image_url = get_url_path(
            "DashboardRestApi.thumbnail", pk=dashboard.id, digest=cache_key
        )

        # No check_updated_staleness here on purpose: this high-traffic card-list
        # thumbnail path must never opt into updated-staleness recompute.
        if cache_payload.should_trigger_task():
            self.incr_stats("async", self.thumbnail.__name__)
            logger.info(
                "Triggering thumbnail compute (dashboard id: %s) ASYNC",
                str(dashboard.id),
            )
            cache_dashboard_thumbnail.delay(
                current_user=current_user,
                dashboard_id=dashboard.id,
                force=False,
                cache_key=cache_key,
            )
            return self.response(
                202,
                cache_key=cache_key,
                dashboard_url=dashboard_url,
                image_url=image_url,
                task_updated_at=cache_payload.get_timestamp(),
                task_status=cache_payload.get_status(),
            )

        self.incr_stats("from_cache", self.thumbnail.__name__)
        try:
            image = cache_payload.get_image()
            # Validate the BytesIO object is properly initialized
            if not image or not hasattr(image, "read"):
                logger.warning(
                    "Thumbnail image object is invalid for dashboard %s",
                    str(dashboard.id),
                )
                return self.response_404()
            # Additional validation: ensure the BytesIO has content
            if image.getbuffer().nbytes == 0:
                logger.warning(
                    "Thumbnail image is empty for dashboard %s",
                    str(dashboard.id),
                )
                return self.response_404()
            # Reset position to ensure reading from start
            image.seek(0)
        except ScreenshotImageNotAvailableException:
            return self.response_404()
        except Exception as ex:  # pylint: disable=broad-except
            logger.warning(
                "Error retrieving thumbnail for dashboard %s: %s",
                str(dashboard.id),
                str(ex),
                exc_info=True,
            )
            return self.response_404()
        return Response(
            FileWrapper(image),
            mimetype="image/png",
            direct_passthrough=True,
        )

    @expose("/favorite_status/", methods=("GET",))
    @protect()
    @safe
    @statsd_metrics
    @parse_rison(get_fav_star_ids_schema)
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: (
            f"{self.__class__.__name__}.favorite_status"
        ),
        log_to_statsd=False,
    )
    def favorite_status(self, **kwargs: Any) -> Response:
        """Check favorited dashboards for current user.
        ---
        get:
          summary: Check favorited dashboards for current user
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
        dashboards = DashboardDAO.find_by_ids(requested_ids)
        if not dashboards:
            return self.response_404()

        favorited_dashboard_ids = DashboardDAO.favorited_ids(dashboards)
        res = [
            {"id": request_id, "value": request_id in favorited_dashboard_ids}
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
        """Mark the dashboard as favorite for the current user.
        ---
        post:
          summary: Mark the dashboard as favorite for the current user
          parameters:
          - in: path
            schema:
              type: integer
            name: pk
          responses:
            200:
              description: Dashboard added to favorites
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
            AddFavoriteDashboardCommand(pk).run()

        except DashboardNotFoundError:
            return self.response_404()
        except DashboardAccessDeniedError:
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
        """Remove the dashboard from the user favorite list.
        ---
        delete:
          summary: Remove the dashboard from the user favorite list
          parameters:
          - in: path
            schema:
              type: integer
            name: pk
          responses:
            200:
              description: Dashboard removed from favorites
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
            DelFavoriteDashboardCommand(pk).run()
        except DashboardNotFoundError:
            return self.response_404()
        except DashboardAccessDeniedError:
            return self.response_403()

        return self.response(200, result="OK")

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
        """Import dashboard(s) with associated charts/datasets/databases.

        When the ``SOFT_DELETE`` feature flag is enabled and an imported
        dashboard's UUID matches an existing **soft-deleted** dashboard, the
        import restores that dashboard and applies the upload's contents —
        **even when ``overwrite`` is not set**. Active dashboards keep the
        usual contract (never mutated without ``overwrite=true``); a
        soft-deleted UUID match is treated as an explicit request to bring
        the dashboard back. Requires ``can_write`` and editorship of the
        deleted row (or admin). See UPDATING.md for details.
        ---
        post:
          summary: Import dashboard(s) with associated charts/datasets/databases
          requestBody:
            required: true
            content:
              multipart/form-data:
                schema:
                  type: object
                  properties:
                    formData:
                      description: upload file (ZIP or JSON)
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
                      description: overwrite existing dashboards?
                      type: boolean
                    overwrite_all:
                      description: >-
                        overwrite all existing assets within the dashboard?
                      type: boolean
                    adjust_time_ranges:
                      description: >-
                        apply the changes a dashboard's time ranges need to fit
                        the time range limits? Without it, an import that needs
                        them answers 422 listing the changes, and nothing is
                        imported.
                      type: boolean
                    time_range_adjustments_fingerprint:
                      description: >-
                        the time_range_adjustments_fingerprint of the 422 the
                        caller agreed to. With it, adjust_time_ranges applies
                        only those changes and answers a new 422 if they changed
                        since; without it, whatever changes are needed.
                      type: string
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
              description: Dashboard import result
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
              description: >-
                The file is invalid or needs confirmation from the caller (an
                overwrite, a password, or time range changes). Nothing is
                imported. For time range changes, errors[0].extra maps each
                dashboard file to {"time_range_adjustments": [...]} and holds
                time_range_adjustments_fingerprint.
              content:
                application/json:
                  schema:
                    $ref: '#/components/schemas/TimeRangeAdjustmentsImportErrorSchema'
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

        passwords = parse_json_form_field("passwords")
        overwrite = request.form.get("overwrite") == "true"
        ignore_unknown_fields = parse_boolean_string(
            request.form.get("ignore_unknown_fields", "false")
        )
        overwrite_all = parse_boolean_string(request.form.get("overwrite_all", "false"))

        ssh_tunnel_passwords = parse_json_form_field("ssh_tunnel_passwords")
        ssh_tunnel_private_keys = parse_json_form_field("ssh_tunnel_private_keys")
        ssh_tunnel_priv_key_passwords = parse_json_form_field(
            "ssh_tunnel_private_key_passwords"
        )
        encrypted_extra_secrets = parse_json_form_field("encrypted_extra_secrets")

        command = ImportDashboardsCommand(
            contents,
            passwords=passwords,
            overwrite=overwrite,
            ignore_unknown_fields=ignore_unknown_fields,
            overwrite_all=overwrite_all,
            adjust_time_ranges=request.form.get("adjust_time_ranges") == "true",
            time_range_adjustments_fingerprint=request.form.get(
                "time_range_adjustments_fingerprint"
            ),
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

    @expose("/<id_or_slug>/embedded", methods=("GET",))
    @protect()
    @safe
    @permission_name("read")
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.get_embedded",
        log_to_statsd=False,
    )
    @with_dashboard
    def get_embedded(self, dashboard: Dashboard) -> Response:
        """Get the dashboard's embedded configuration.
        ---
        get:
          summary: Get the dashboard's embedded configuration
          parameters:
          - in: path
            schema:
              type: string
            name: id_or_slug
            description: The dashboard id or slug
          responses:
            200:
              description: Result contains the embedded dashboard config
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        $ref: '#/components/schemas/EmbeddedDashboardResponseSchema'
            401:
              $ref: '#/components/responses/401'
            500:
              $ref: '#/components/responses/500'
        """
        if not dashboard.embedded:
            return self.response(404)
        embedded: EmbeddedDashboard = dashboard.embedded[0]
        result = self.embedded_response_schema.dump(embedded)
        return self.response(200, result=result)

    @expose("/<id_or_slug>/embedded", methods=["POST", "PUT"])
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.set_embedded",
        log_to_statsd=False,
    )
    @with_dashboard
    def set_embedded(self, dashboard: Dashboard) -> Response:
        """Set a dashboard's embedded configuration.
        ---
        post:
          summary: Set a dashboard's embedded configuration
          description: >-
            Sets a dashboard's embedded configuration. Requires the
            can_set_embedded permission and editorship of the dashboard;
            dashboard view access alone is not sufficient.
          parameters:
          - in: path
            schema:
              type: string
            name: id_or_slug
            description: The dashboard id or slug
          requestBody:
            description: The embedded configuration to set
            required: true
            content:
              application/json:
                schema: EmbeddedDashboardConfigSchema
          responses:
            200:
              description: Successfully set the configuration
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        $ref: '#/components/schemas/EmbeddedDashboardResponseSchema'
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            500:
              $ref: '#/components/responses/500'
        put:
          description: >-
            Sets a dashboard's embedded configuration. Requires the
            can_set_embedded permission and editorship of the dashboard;
            dashboard view access alone is not sufficient.
          parameters:
          - in: path
            schema:
              type: string
            name: id_or_slug
            description: The dashboard id or slug
          requestBody:
            description: The embedded configuration to set
            required: true
            content:
              application/json:
                schema: EmbeddedDashboardConfigSchema
          responses:
            200:
              description: Successfully set the configuration
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        $ref: '#/components/schemas/EmbeddedDashboardResponseSchema'
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            500:
              $ref: '#/components/responses/500'
        """
        # The can_set_embedded permission alone is not enough: changing the
        # embedded configuration of a dashboard requires editorship of that
        # dashboard, matching delete_embedded. Admins are deemed editors
        # of every dashboard.
        try:
            security_manager.raise_for_editorship(dashboard)
        except SupersetSecurityException:
            return self.response_403()
        try:
            body = self.embedded_config_schema.load(request.json)

            embedded = EmbeddedDashboardDAO.upsert(
                dashboard,
                body["allowed_domains"],
            )
            db.session.commit()  # pylint: disable=consider-using-transaction

            result = self.embedded_response_schema.dump(embedded)
            return self.response(200, result=result)
        except ValidationError as error:
            db.session.rollback()  # pylint: disable=consider-using-transaction
            return self.response_400(message=error.messages)

    @expose("/<id_or_slug>/embedded", methods=("DELETE",))
    @protect()
    @safe
    @permission_name("set_embedded")
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: (
            f"{self.__class__.__name__}.delete_embedded"
        ),
        log_to_statsd=False,
    )
    @with_dashboard
    def delete_embedded(self, dashboard: Dashboard) -> Response:
        """Delete a dashboard's embedded configuration.
        ---
        delete:
          summary: Delete a dashboard's embedded configuration
          parameters:
          - in: path
            schema:
              type: string
            name: id_or_slug
            description: The dashboard id or slug
          responses:
            200:
              description: Successfully removed the configuration
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      message:
                        type: string
            401:
              $ref: '#/components/responses/401'
            500:
              $ref: '#/components/responses/500'
        """
        try:
            DeleteEmbeddedDashboardCommand(dashboard).run()
        except DashboardForbiddenError:
            return self.response_403()
        return self.response(200, message="OK")

    @expose("/<id_or_slug>/copy/", methods=("POST",))
    @protect()
    @safe
    @permission_name("write")
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.copy_dash",
        log_to_statsd=False,
    )
    @with_dashboard
    def copy_dash(self, original_dash: Dashboard) -> Response:
        """Create a copy of an existing dashboard.
        ---
        post:
          summary: Create a copy of an existing dashboard
          description: >-
            Settings merge with the source by default. Set replace_metadata to true
            to use json_metadata as complete settings, as for a version fork.
            Chart-specific settings are pruned and remapped in both modes.
          parameters:
          - in: path
            schema:
              type: string
            name: id_or_slug
            description: The dashboard id or slug
          requestBody:
            required: true
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/DashboardCopySchema'
          responses:
            200:
              description: Id of new dashboard and last modified time
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      id:
                        type: number
                      last_modified_time:
                        type: number
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            404:
              $ref: '#/components/responses/404'
            422:
              description: >-
                Invalid parameters, with message mapping fields to errors and
                errors listing each refresh setting with its code. A copy is a
                new dashboard, so with AUTO_REFRESH_POLICY enabled its refresh
                settings must fit the administrator's current limits. When only
                those limits are broken and a valid standard interval is
                available, refresh_policy_adjustments lists the changes
                ({field, old, new}, in seconds) that fit them, and
                adjusted_refresh_settings holds the auto_refresh_policy and
                refresh_frequency to send in json_metadata to copy within them.
                Once the refresh settings are valid, a copy is also refused
                when its time ranges need changes to fit the time range limits
                and the request has not agreed to them. Then message describes
                the changes and time_range_adjustments lists them. Nothing is
                copied.
              content:
                application/json:
                  schema:
                    allOf:
                    - $ref: '#/components/schemas/TimeRangeAdjustmentsResponseSchema'
                    - type: object
                      properties:
                        errors:
                          type: array
                          items:
                            type: object
                        refresh_policy_adjustments:
                          type: array
                          items:
                            type: object
                            properties:
                              field:
                                type: string
                              old:
                                type: integer
                              new:
                                type: integer
                        adjusted_refresh_settings:
                          type: object
            500:
              $ref: '#/components/responses/500'
            503:
              $ref: '#/components/responses/503'
        """
        try:
            data = DashboardCopySchema().load(request.json)
        except ValidationError as error:
            return self.response_400(message=error.messages)

        # Read before the copy: its rollback expires ``original_dash``.
        source_id: int = original_dash.id
        try:
            dash = CopyDashboardCommand(original_dash, data).run()
        except DashboardForbiddenError:
            return self.response_403()
        except DashboardRefreshPolicyInvalidError as ex:
            fitted = (
                {
                    "refresh_policy_adjustments": [
                        adjustment.payload() for adjustment in ex.fitted.adjustments
                    ],
                    "adjusted_refresh_settings": ex.fitted.settings,
                }
                if ex.fitted
                else {}
            )
            return self.response(
                422, message=ex.normalized_messages(), errors=ex.errors, **fitted
            )
        except DashboardTimeRangeLimitsShapeError as ex:
            return self.response_400(message=ex.normalized_messages())
        except DashboardInvalidError as ex:
            if ex.errors is not None:
                return self.response(
                    422, message=ex.normalized_messages(), errors=ex.errors
                )
            return self.response_422(message=ex.normalized_messages())
        except TimeRangeAdjustmentsRequiredError as ex:
            return self.response(
                422,
                message=ex.message,
                time_range_adjustments=ex.payload(),
                time_range_adjustments_fingerprint=ex.fingerprint,
            )
        except TimeRangeLimitsUnavailableError as ex:
            return json_error_response([ex.error], status=ex.status)
        except DashboardCopyError:
            logger.error("Error copying dashboard %s", source_id, exc_info=True)
            return self.response_400()

        return self.response(
            200,
            result={
                "id": dash.id,
                "last_modified_time": dash.changed_on.replace(
                    microsecond=0
                ).timestamp(),
            },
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
        """List version history for a dashboard.
        ---
        get:
          summary: Return the version history for a dashboard
          parameters:
          - in: path
            schema:
              type: string
              format: uuid
            name: uuid_str
            description: Dashboard UUID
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
        return list_versions_endpoint(self, Dashboard, uuid_str)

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
        """Return the dashboard's state at a specific version.
        ---
        get:
          summary: Read-only snapshot of the dashboard at a given version
          parameters:
          - in: path
            schema:
              type: string
              format: uuid
            name: uuid_str
            description: Dashboard UUID
          - in: path
            schema:
              type: string
              format: uuid
            name: version_uuid_str
            description: Version UUID as returned by the list endpoint
          - in: query
            name: include_restore_impact
            schema:
              type: boolean
              default: false
            description: Include the current count of charts a restore would detach
          responses:
            200:
              description: Snapshot of the dashboard at the target version
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        type: object
                        description: >-
                          The dashboard's scalar fields at the target version
                          (entity-specific keys), plus a `_version` block
                          with the version-level metadata.
                        properties:
                          _restore_impact:
                            type: object
                            description: Current membership impact when requested
                            properties:
                              removed_chart_count:
                                type: integer
                                minimum: 0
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
        return get_version_endpoint(
            self,
            Dashboard,
            uuid_str,
            version_uuid_str,
            include_restore_impact=request.args.get("include_restore_impact") == "true",
        )

    @expose("/<uuid_str>/activity/", methods=("GET",))
    @protect()
    @safe
    @validate_feature_flags(["VERSION_HISTORY"])
    @permission_name("get")
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.activity",
        log_to_statsd=False,
    )
    def activity(self, uuid_str: str) -> Response:
        """Return the cross-entity activity stream for a dashboard.
        ---
        get:
          summary: Activity stream — dashboard own edits + transitive
            chart-on-dashboard and dataset-via-chart edits, time-bounded
            by association windows
          parameters:
          - in: path
            schema:
              type: string
              format: uuid
            name: uuid_str
            description: Dashboard UUID
          - in: query
            schema:
              type: string
              format: date-time
            name: since
            description: Lower bound on issued_at (ISO 8601, UTC)
          - in: query
            schema:
              type: string
              format: date-time
            name: until
            description: Upper bound on issued_at (ISO 8601, UTC)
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

        return activity_endpoint(self, Dashboard, uuid_str, request.args)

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
        """Restore a dashboard to a previous version.
        ---
        post:
          summary: Revert a dashboard to an earlier version (non-destructive)
          parameters:
          - in: path
            schema:
              type: string
              format: uuid
            name: uuid_str
            description: Dashboard UUID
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
              returned by a prior read of this dashboard (or of its version
              list); the restore is refused with 412 if the dashboard has
              changed since. Without the header the restore runs
              unconditionally.
          responses:
            200:
              description: Dashboard was restored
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
            409:
              description: >-
                A chart the restore was linking or unlinking was permanently
                deleted while the restore ran. Nothing was changed; retry the
                same request.
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      message:
                        type: string
            412:
              description: >-
                The dashboard changed since the version identified by the
                request's ``If-Match`` header; nothing was restored. The
                response's ``ETag`` carries the live version: refetch the
                dashboard before retrying, since the same request will fail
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
            503:
              $ref: '#/components/responses/503'
        """
        # pylint: disable=import-outside-toplevel
        # Local import: the command module transitively imports the
        # versioning bootstrap graph; see changes/listener.py.
        from superset.commands.dashboard.restore_version import (
            RestoreDashboardVersionCommand,
        )

        return restore_version_endpoint(
            self,
            Dashboard,
            RestoreDashboardVersionCommand,
            uuid_str,
            version_uuid_str,
        )
