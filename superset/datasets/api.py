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
from __future__ import annotations

import logging
import time
from collections.abc import Callable
from datetime import datetime
from io import BytesIO
from typing import Any, ClassVar, TYPE_CHECKING
from zipfile import is_zipfile, ZipFile

from flask import after_this_request, current_app as app, request, Response
from flask_appbuilder import permission_name
from flask_appbuilder.api import expose, protect, rison as parse_rison, safe
from flask_appbuilder.api.schemas import get_item_schema
from flask_appbuilder.const import API_RESULT_RES_KEY, API_SELECT_COLUMNS_RIS_KEY
from flask_appbuilder.models.sqla.interface import SQLAInterface
from flask_babel import gettext as _, ngettext
from jinja2.exceptions import TemplateError
from marshmallow import ValidationError
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm.exc import MultipleResultsFound

from superset import db, event_logger, is_feature_enabled, security_manager
from superset.commands.dataset.bulk_create import BulkCreateDatasetsCommand
from superset.commands.dataset.create import CreateDatasetCommand
from superset.commands.dataset.delete import DeleteDatasetCommand
from superset.commands.dataset.duplicate import DuplicateDatasetCommand
from superset.commands.dataset.exceptions import (
    DatasetAccessDeniedError,
    DatasetCreateFailedError,
    DatasetDeleteFailedError,
    DatasetDuplicateFailedError,
    DatasetForbiddenError,
    DatasetInvalidError,
    DatasetLogicalDuplicateError,
    DatasetNotFoundError,
    DatasetRefreshFailedError,
    DatasetRestoreFailedError,
    DatasetSoftDeletedTwinExistsError,
    DatasetUpdateFailedError,
)
from superset.commands.dataset.export import ExportDatasetsCommand
from superset.commands.dataset.importers.dispatcher import ImportDatasetsCommand
from superset.commands.dataset.refresh import RefreshDatasetCommand
from superset.commands.dataset.restore import RestoreDatasetCommand
from superset.commands.dataset.update import UpdateDatasetCommand
from superset.commands.dataset.warm_up_cache import DatasetWarmUpCacheCommand
from superset.commands.deletion_retention.purge_impact import (
    DatasetPurgeImpact,
    PurgeImpactChangedError,
)
from superset.commands.exceptions import CommandException
from superset.commands.importers.exceptions import NoValidFilesFoundError
from superset.commands.importers.v1.utils import (
    get_contents_from_bundle,
    open_import_bundle,
)
from superset.commands.purge import (
    collect_dataset_impact,
    PurgeArchivedCommand,
    serialize_dataset_purge_impact,
    SoftDeleteBinding,
)
from superset.connectors.sqla.models import SqlaTable
from superset.connectors.sqla.partition_mapping import preview_partition_mapping
from superset.connectors.sqla.partition_validation import validate_partition_data
from superset.constants import MODEL_API_RW_METHOD_PERMISSION_MAP, RouteMethod
from superset.daos.dashboard import DashboardDAO
from superset.daos.dataset import DatasetDAO
from superset.databases.filters import DatabaseFilter
from superset.datasets.column_usage import find_column_usage
from superset.datasets.filters import (
    DatasetCertifiedFilter,
    DatasetDeletedRecencyFilter,
    DatasetDeletedStateFilter,
    DatasetEditableFilter,
    DatasetIsNullOrEmptyFilter,
)
from superset.datasets.schemas import (
    ColumnUsageRequestSchema,
    DatasetBulkCreateResultSchema,
    DatasetBulkCreateSchema,
    DatasetCacheWarmUpRequestSchema,
    DatasetCacheWarmUpResponseSchema,
    DatasetDrillInfoSchema,
    DatasetDuplicateSchema,
    DatasetPostSchema,
    DatasetPurgeImpactSchema,
    DatasetPurgeRequestSchema,
    DatasetPutSchema,
    DatasetRelatedObjectsResponse,
    get_delete_ids_schema,
    get_drill_info_schema,
    get_export_ids_schema,
    get_related_objects_ids_schema,
    GetOrCreateDatasetSchema,
    openapi_spec_methods_override,
    PartitionMappingPreviewSchema,
)
from superset.db_engine_specs.exceptions import SupersetDBAPIProgrammingError
from superset.errors import SupersetErrorType
from superset.exceptions import (
    OAuth2RedirectError,
    SupersetGenericDBErrorException,
    SupersetParseError,
    SupersetSecurityException,
    SupersetSyntaxErrorException,
    SupersetTemplateException,
    SupersetTimeoutException,
)
from superset.extensions import cache_manager
from superset.jinja_context import BaseTemplateProcessor, get_template_processor
from superset.subjects.filters import FilterRelatedSubjects, subject_type_filter
from superset.time_range_limits.policy import (
    dataset_limits_payload,
    FEATURE_FLAG,
    TimeRangeLimitError,
    TimeRangeLimitsUnavailableError,
    without_stored_value,
)
from superset.time_range_limits.save_check import (
    dataset_save_check,
    editor_fields,
    load_stored_levels,
    proposed_policy,
    ProposedPolicyError,
    unchecked_save_check,
)
from superset.time_range_limits.schemas import (
    get_time_range_limits_charts_schema,
    TimeRangeLimitsChartsSchema,
    TimeRangeLimitsDatasetLimitsSchema,
)
from superset.time_range_limits.telemetry import limit_scope
from superset.utils import json
from superset.utils.core import (
    FilterOperator,
    get_user_id,
    parse_boolean_string,
    send_export_zip,
    write_zip_entry,
)
from superset.versioning.api_helpers import (
    concurrency_token_from,
    current_entity_version_info,
    entity_concurrency_token,
    EntityVersionInfo,
    get_version_endpoint,
    list_versions_endpoint,
    lock_entity_for_update,
    restore_version_endpoint,
)
from superset.versioning.db_errors import is_lock_contention_error
from superset.versioning.etag import (
    is_conditional_write,
    raise_for_stale_write,
    set_version_etag,
    StaleEntityError,
)
from superset.versioning.schemas import VersionListItemSchema
from superset.views.base import DatasourceFilter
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
    handle_api_exception,
    json_error_response,
)
from superset.views.filters import (
    BaseFilterRelatedUsers,
    FilterRelatedUsers,
    SoftDeleteApiMixin,
)

if TYPE_CHECKING:
    from superset.db_engine_specs.base import BaseEngineSpec
    from superset.models.core import Database

logger = logging.getLogger(__name__)


def _connection_failure_cause(ex: BaseException) -> OperationalError | None:
    """
    Find a connection-invalidating ``OperationalError`` in the cause chain.

    ``RefreshDatasetCommand``'s ``@transaction`` decorator wraps any
    ``SQLAlchemyError`` (e.g. a dropped/"SSL connection has been closed
    unexpectedly" ``OperationalError`` from the metadata database) into a
    ``DatasetRefreshFailedError`` via ``raise ... from ex``, so the original
    error is one ``__cause__`` link down. ``connection_invalidated`` is
    SQLAlchemy's own signal -- based on dialect inspection of the DBAPI
    error -- that the connection itself was lost, as opposed to a
    query-level failure that should keep being treated as a real error.
    """
    seen: set[int] = set()
    cause = ex.__cause__
    while cause is not None and id(cause) not in seen:
        seen.add(id(cause))
        if isinstance(cause, OperationalError) and cause.connection_invalidated:
            return cause
        cause = cause.__cause__
    return None


_DATASET_PURGE_BINDING = SoftDeleteBinding(
    dao=DatasetDAO,
    not_found=DatasetNotFoundError,
    forbidden=DatasetForbiddenError,
    delete_failed=DatasetDeleteFailedError,
    impact_collector=collect_dataset_impact,
)


#: How long one preview budget lasts, in seconds.
PREVIEW_RATE_LIMIT_WINDOW = 60


#: Error types an engine spec's ``extract_errors`` assigns to SQL the caller
#: can fix. They decide an HTTP status (422 rather than 500), so an engine-spec
#: regex mapped to one of these types must not match a permission, capacity or
#: configuration failure. One mapping is ambiguous by nature: Snowflake reports
#: a missing object and one the role has no grant on with the same "does not
#: exist or not authorized" message, mapped to ``OBJECT_DOES_NOT_EXIST_ERROR``.
_USER_SQL_ERROR_TYPES = frozenset(
    {
        SupersetErrorType.COLUMN_DOES_NOT_EXIST_ERROR,
        SupersetErrorType.TABLE_DOES_NOT_EXIST_ERROR,
        SupersetErrorType.SCHEMA_DOES_NOT_EXIST_ERROR,
        SupersetErrorType.OBJECT_DOES_NOT_EXIST_ERROR,
        SupersetErrorType.SYNTAX_ERROR,
    }
)


def _refresh_engine_spec(database: Database | None) -> type[BaseEngineSpec] | None:
    """The database's engine spec, or None if it cannot be resolved."""
    if database is None:
        return None
    try:
        return database.db_engine_spec
    except Exception:  # pylint: disable=broad-except
        logger.warning("Could not resolve engine spec for refresh error", exc_info=True)
        return None


def _refresh_database_name(database: Database | None) -> str | None:
    """
    The database's name for the engine spec's messages, or None if it cannot
    be read: after the refresh's rollback the row is expired, and reloading it
    can fail for the same reason the refresh did.
    """
    if database is None:
        return None
    try:
        return database.database_name
    except Exception:  # pylint: disable=broad-except
        logger.warning("Could not read database name for refresh error", exc_info=True)
        return None


def _is_engine_user_sql_error(
    cause: BaseException,
    engine_spec: type[BaseEngineSpec] | None,
    database_name: str | None,
) -> bool:
    """
    Whether the database's engine spec classifies a driver error as user SQL.

    Not every driver raises ``ProgrammingError`` for bad SQL: SQLite reports an
    unknown column as ``sqlite3.OperationalError``, the same class it uses for
    a database file it cannot open. The engine spec's ``custom_errors`` tell
    the two apart by message, so ask it rather than widening the class check.
    """
    if engine_spec is None or not isinstance(cause, Exception):
        return False
    try:
        errors = engine_spec.extract_errors(cause, database_name=database_name)
    except Exception:  # pylint: disable=broad-except
        logger.warning("Could not classify refresh error", exc_info=True)
        return False
    return any(error.error_type in _USER_SQL_ERROR_TYPES for error in errors)


def _is_user_sql_error(ex: Exception, database: Database | None) -> bool:
    """
    Whether a refresh failure was caused by the dataset's own SQL being rejected.

    ``get_columns_description`` wraps every failure, connection errors included,
    in ``SupersetGenericDBErrorException``. Wrapped infrastructure failures
    carry their driver error as the cause, while rejected user SQL carries a
    parse error or a DBAPI programming/data error, or a driver error that the
    database's engine spec maps to a user SQL error type. A generic error
    raised directly (e.g. an empty virtual dataset query) has no cause at all.
    """
    if ex.__cause__ is None and ex.__context__ is None:
        return True
    engine_spec = _refresh_engine_spec(database)
    database_name = _refresh_database_name(database)
    cause: BaseException | None = ex
    seen: set[int] = set()
    while cause is not None and id(cause) not in seen:
        seen.add(id(cause))
        if isinstance(cause, SupersetParseError):
            return True
        if any(
            cls.__name__ in {"ProgrammingError", "DataError"}
            for cls in type(cause).__mro__
        ):
            return True
        # Only driver errors are classified by message, not ``ex`` itself:
        # ``ex`` is Superset's wrapper, and one raised while handling another
        # failure (a ``__context__`` only) could carry text that matches a
        # user-SQL pattern while its cause is an outage.
        if cause is not ex and _is_engine_user_sql_error(
            cause, engine_spec, database_name
        ):
            return True
        cause = cause.__cause__ or cause.__context__
    return False


#: What a column refresh raises when running the dataset's SQL fails, whether
#: the SQL itself was rejected or the database could not run it;
#: ``_is_user_sql_error`` tells the two apart.
_REFRESH_SQL_ERRORS = (
    SupersetGenericDBErrorException,
    SupersetDBAPIProgrammingError,
    SupersetParseError,
)


def _mark_update_saved(response: Response, version_uuid: str | None) -> Response:
    """
    Say on an error response that the update before the failed refresh was
    saved: ``saved: true`` in a JSON body, and the saved version's ``ETag``.
    """
    if response.is_json:
        response.set_data(json.dumps({**response.get_json(), "saved": True}))
    return set_version_etag(response, version_uuid)


def _refreshed_database(command: RefreshDatasetCommand) -> Database | None:
    """
    The database of the dataset a failed refresh loaded, to pick the engine
    spec. None if the command never loaded it, or if reading it back after the
    rollback fails, so the driver error is what gets reported either way.
    """
    if (dataset := command.model) is None:
        return None
    try:
        return dataset.database
    except Exception:  # pylint: disable=broad-except
        logger.warning("Could not load database for refresh error", exc_info=True)
        return None


def _consume_preview_rate_limit(dataset_id: int) -> bool:
    """
    Fixed-window per-user, per-dataset throttle on the preview endpoint.

    Debouncing on the client is a courtesy, not a guard: a held keydown, or a
    handful of owners with the editor open, becomes sustained load on a
    production cluster. Returns False once the window's budget is spent.

    Counting is `add` then `inc` rather than read-then-write so it is atomic
    where it matters: on Redis those are `SETNX` and `INCR`, so concurrent
    previews cannot each read the same sub-limit value and all be let through.

    The window comes from the *key*, not from the entry's lifetime. Each
    `PREVIEW_RATE_LIMIT_WINDOW`-second bucket gets its own key, so a counter
    that outlives its bucket is simply never read again, and the next request
    starts from zero. Keying it this way is what makes "fixed window" true
    rather than aspirational, because the TTL alone cannot carry that promise on
    either supported backend:

    - cachelib's generic `inc` is a read-modify-write whose `set` restamps
      `CACHE_DEFAULT_TIMEOUT` -- a day, by default. On SimpleCache or
      FileSystemCache, retrying after the budget was spent kept renewing a
      day-long lockout.
    - on Redis `INCR` leaves the TTL alone, but if the key expires between a
      losing `add` and the `inc`, `INCR` recreates it with *no* TTL at all. That
      counter never resets, so past the limit the owner was 429'd permanently.

    The entry still carries a lifetime, now twice the window, purely so spent
    buckets are evicted rather than accumulating.

    Both calls go to the cachelib backend rather than the Flask-Caching wrapper
    around it, which proxies `add` but not `inc`.
    """
    limit = app.config.get("PARTITION_TRANSFORM_PREVIEW_RATE_LIMIT", 30)
    if not limit:
        return True

    user_id = get_user_id() or 0
    bucket = int(time.time()) // PREVIEW_RATE_LIMIT_WINDOW
    key = f"partition_mapping_preview:{user_id}:{dataset_id}:{bucket}"
    backend = cache_manager.cache.cache
    try:
        if backend.add(key, 1, timeout=PREVIEW_RATE_LIMIT_WINDOW * 2):
            # First request in this bucket.
            return True
        used = backend.inc(key)
    except Exception:  # pylint: disable=broad-except  # noqa: BLE001
        # A cache outage must not take the editor down with it.
        return True
    # `inc` reports None when the backend could not count -- a null cache, or a
    # write that failed. Unenforceable is not the same as spent.
    return used is None or used <= limit


class DatasetRestApi(SoftDeleteApiMixin, BaseSupersetModelRestApi):
    datamodel = SQLAInterface(SqlaTable)

    restore_command_cls: ClassVar[type[RestoreDatasetCommand]] = RestoreDatasetCommand
    soft_delete_not_found_errors: ClassVar[tuple[type[Exception], ...]] = (
        DatasetNotFoundError,
    )
    soft_delete_forbidden_errors: ClassVar[tuple[type[Exception], ...]] = (
        DatasetForbiddenError,
    )
    restore_failed_errors: ClassVar[tuple[type[Exception], ...]] = (
        DatasetRestoreFailedError,
    )
    restore_conflict_errors: ClassVar[tuple[type[Exception], ...]] = (
        DatasetLogicalDuplicateError,
    )
    soft_delete_logger: ClassVar[logging.Logger] = logger
    base_filters = [["id", DatasourceFilter, lambda: []]]

    resource_name = "dataset"
    allow_browser_login = True
    class_permission_name = "Dataset"
    # Custom methods (``restore``) need an explicit entry; FAB's @protect()
    # decorator falls back to ``can_<method>_<class>`` (i.e.
    # ``can_restore_Dataset``) when the mapping is missing, which standard
    # roles don't carry. Mirrors the permission model documented for
    # ``DELETE`` / ``bulk_delete``: endpoint-level ``can_write`` plus
    # resource-level ``raise_for_editorship``. See themes/api.py for the
    # established pattern.
    method_permission_name = {
        **MODEL_API_RW_METHOD_PERMISSION_MAP,
        "restore": "write",
        "bulk_create": "write",
        "restore_version": "write",
        "purge": "write",
        "purge_impact": "write",
        # Preview reads a mapping the caller is entitled to *save*, so it is
        # authorized the same way the PUT behind it is: ``can_write`` plus
        # ``raise_for_editorship``. Without this entry a custom role holding
        # ``can_write`` on Dataset -- enough to store the mapping -- is denied
        # the preview of it unless an operator grants a second permission.
        "partition_mapping_preview": "write",
        "column_usage": "write",
    }
    include_route_methods = RouteMethod.REST_MODEL_VIEW_CRUD_SET | {
        RouteMethod.EXPORT,
        RouteMethod.IMPORT,
        RouteMethod.RELATED,
        RouteMethod.DISTINCT,
        "bulk_delete",
        "bulk_create",
        "bulk_related_objects",
        "restore",
        "purge",
        "purge_impact",
        "refresh",
        "related_objects",
        "column_usage",
        "duplicate",
        "get_or_create_dataset",
        "warm_up_cache",
        "get_drill_info",
        "partition_mapping_preview",
        "list_versions",
        "get_version",
        "activity",
        "restore_version",
        "get_time_range_limits",
        "get_time_range_limits_charts",
    }
    list_columns = [
        "id",
        "uuid",
        "database.id",
        "database.database_name",
        "database.uuid",
        "changed_by_name",
        "changed_by.first_name",
        "changed_by.last_name",
        "changed_by.id",
        "changed_on_utc",
        "changed_on_delta_humanized",
        "default_endpoint",
        "description",
        "datasource_type",
        "explore_url",
        "extra",
        "kind",
        "editors.id",
        "editors.label",
        "editors.type",
        "catalog",
        "schema",
        "sql",
        "table_name",
    ]
    list_select_columns = list_columns + ["changed_on", "changed_by_fk"]
    order_columns = [
        "table_name",
        "catalog",
        "schema",
        "changed_by.first_name",
        "changed_on_delta_humanized",
        "database.database_name",
        # Exposed so the Recently-Deleted view can sort archived datasets by
        # deletion time.
        "deleted_at",
    ]
    show_select_columns = [
        "id",
        "database.database_name",
        "database.id",
        "database.uuid",
        "table_name",
        "sql",
        "filter_select_enabled",
        "fetch_values_predicate",
        "catalog",
        "schema",
        "description",
        "main_dttm_col",
        "currency_code_column",
        "partition_column",
        "partition_mapped_column",
        "normalize_columns",
        "always_filter_main_dttm",
        "offset",
        "default_endpoint",
        "cache_timeout",
        "is_sqllab_view",
        "template_params",
        "select_star",
        "editors.id",
        "editors.label",
        "editors.type",
        "columns.advanced_data_type",
        "columns.changed_on",
        "columns.column_name",
        "columns.created_on",
        "columns.description",
        "columns.expression",
        "columns.filterable",
        "columns.groupby",
        "columns.id",
        "columns.is_active",
        "columns.extra",
        "columns.is_dttm",
        # Without these the editor reopens a saved mapping as if it had no
        # transform, and the next save writes that emptiness back.
        "columns.partition_value_transform",
        "columns.partition_transform_is_monotonic",
        "columns.python_date_format",
        "columns.type",
        "columns.uuid",
        "columns.verbose_name",
        "metrics.changed_on",
        "metrics.created_on",
        "metrics.d3format",
        "metrics.currency",
        "metrics.description",
        "metrics.expression",
        "metrics.extra",
        "metrics.id",
        "metrics.metric_name",
        "metrics.metric_type",
        "metrics.uuid",
        "metrics.verbose_name",
        "metrics.warning_text",
        "folders",
        "datasource_type",
        "url",
        "extra",
        "kind",
        "created_on",
        "created_on_humanized",
        "created_by.first_name",
        "created_by.last_name",
        "changed_on",
        "changed_on_humanized",
        "changed_by.first_name",
        "changed_by.last_name",
    ]
    show_columns = show_select_columns + [
        "columns.type_generic",
        # Engine-supplied pre-fill for the editor's value transform input.
        "partition_value_transform_default",
        # The resolved mapping summary, which is what Explore's pruning
        # indicator reads. Saving a dataset from Explore reloads this endpoint
        # and replaces the chart's datasource with the response wholesale -- it
        # is a replacement, not a merge -- so anything the summary carries and
        # this payload does not is lost on an unrelated save and the glyphs
        # vanish until the page is reloaded. Recomputing it client-side from
        # `columns` is not an option: `data_for_slices` prunes the partition
        # column on dashboards, which is why the summary is self-contained.
        "partition_filter_mapping",
        # Whether the engine's tables are partition-directory laid out, which is
        # what decides whether the editor offers partition filter mapping.
        "supports_partition_filter_mapping",
        "database.backend",
        "database.allow_multi_catalog",
        "columns.advanced_data_type",
        # Certification/warning metadata is stored serialized in the ``extra``
        # column and surfaced through model properties. Exposing them keeps this
        # payload consistent with the datasource serialization used by Explore,
        # so clients hydrating from this endpoint don't lose the badges.
        "columns.certification_details",
        "columns.certified_by",
        "columns.is_certified",
        "columns.warning_markdown",
        "metrics.certification_details",
        "metrics.certified_by",
        "metrics.is_certified",
        "metrics.warning_markdown",
        # Listed here as well as in `show_select_columns` -- the latter drives
        # the query, this drives what is actually serialized for a related
        # model. `columns.advanced_data_type` above is in both for the same
        # reason. Without it the editor reopens a saved mapping as if it had no
        # transform, and the next save writes that emptiness back.
        "columns.partition_value_transform",
        "columns.partition_transform_is_monotonic",
        "is_managed_externally",
        "uid",
        "uuid",
        "datasource_name",
        "name",
        "column_formats",
        "granularity_sqla",
        "time_grain_sqla",
        "order_by_choices",
        "verbose_map",
    ]
    add_model_schema = DatasetPostSchema()
    edit_model_schema = DatasetPutSchema()
    duplicate_model_schema = DatasetDuplicateSchema()
    add_columns = [
        "database",
        "catalog",
        "schema",
        "table_name",
        "sql",
        "editors",
        # `DatasetPostSchema` accepts these, so POST does persist a mapping;
        # listing them keeps `/_info` and the generated spec honest about it.
        "partition_column",
        "partition_mapped_column",
    ]
    edit_columns = [
        "table_name",
        "sql",
        "filter_select_enabled",
        "fetch_values_predicate",
        "catalog",
        "schema",
        "description",
        "main_dttm_col",
        "currency_code_column",
        "partition_column",
        "partition_mapped_column",
        "normalize_columns",
        "always_filter_main_dttm",
        "offset",
        "default_endpoint",
        "cache_timeout",
        "is_sqllab_view",
        "template_params",
        "editors",
        "columns",
        "metrics",
        "extra",
    ]
    openapi_spec_tag = "Datasets"

    base_related_field_filters = {
        "changed_by": [["id", BaseFilterRelatedUsers, lambda: []]],
        "database": [["id", DatabaseFilter, lambda: []]],
        "editors": [
            [
                "type",
                subject_type_filter("SUBJECTS_RELATED_TYPES"),
                lambda: [],
            ]
        ],
    }
    related_field_filters = {
        "changed_by": RelatedFieldFilter("first_name", FilterRelatedUsers),
        "database": "database_name",
        "editors": RelatedFieldFilter("label", FilterRelatedSubjects),
    }
    text_field_rel_fields = {
        "editors": "label",
    }
    extra_fields_rel_fields = {
        "editors": ["type", "active", "secondary_label", "img"],
    }
    search_filters = {
        "deleted_at": [DatasetDeletedRecencyFilter],
        "sql": [DatasetIsNullOrEmptyFilter],
        "id": [
            DatasetCertifiedFilter,
            DatasetDeletedStateFilter,
            DatasetEditableFilter,
        ],
    }
    search_columns = [
        "id",
        "uuid",
        "database",
        "editors",
        "catalog",
        "schema",
        "sql",
        "table_name",
        "created_by",
        "changed_by",
        # Exposed so the Recently-Deleted view can filter archived datasets by a
        # deletion-time cutoff (e.g. ``deleted_at`` ``gt`` cutoff).
        "deleted_at",
        "uuid",
    ]
    allowed_rel_fields = {"database", "created_by", "changed_by", "editors"}
    allowed_distinct_fields = {"catalog", "schema"}

    apispec_parameter_schemas = {
        "get_export_ids_schema": get_export_ids_schema,
        "get_related_objects_ids_schema": get_related_objects_ids_schema,
        "get_time_range_limits_charts_schema": (get_time_range_limits_charts_schema),
    }
    openapi_spec_component_schemas = (
        DatasetBulkCreateSchema,
        DatasetBulkCreateResultSchema,
        ColumnUsageRequestSchema,
        DatasetCacheWarmUpRequestSchema,
        DatasetCacheWarmUpResponseSchema,
        DatasetRelatedObjectsResponse,
        DatasetPurgeImpactSchema,
        DatasetPurgeRequestSchema,
        DatasetDuplicateSchema,
        GetOrCreateDatasetSchema,
        PartitionMappingPreviewSchema,
        VersionListItemSchema,
        TimeRangeLimitsChartsSchema,
        TimeRangeLimitsDatasetLimitsSchema,
    )

    openapi_spec_methods = openapi_spec_methods_override
    """ Overrides GET methods OpenApi descriptions """

    list_outer_default_load = True
    show_outer_default_load = True

    def get_list_headless(self, **kwargs: Any) -> Response:
        response = super().get_list_headless(**kwargs)
        # TODO: Double-serialization note: `response.json` deserializes the
        # response body back from bytes (produced by
        # `super().get_list_headless()`), and then `self.response(200, **payload)`
        # re-serializes it. For large dataset lists this is noticeable overhead.
        # A follow-up improvement: override `_get_list_response_object` (or the
        # equivalent Flask-AppBuilder hook) instead of `get_list_headless`, so the
        # RLS data can be injected *before* the response is built rather than
        # after. The current approach is functional; this TODO is an
        # optimization to revisit.
        if response.status_code == 200:
            try:
                payload = response.json
                if payload and API_RESULT_RES_KEY in payload:
                    dataset_ids = [
                        item["id"]
                        for item in payload[API_RESULT_RES_KEY]
                        if "id" in item
                    ]
                    rls_map = DatasetDAO.get_rls_filters_for_datasets(dataset_ids)
                    can_read_rls = security_manager.can_access(
                        "can_read", "Row Level Security"
                    )
                    for item in payload[API_RESULT_RES_KEY]:
                        filters = rls_map.get(item.get("id"), [])
                        if can_read_rls:
                            item["rls_filters"] = filters
                        else:
                            item["rls_filters"] = [
                                {
                                    "id": f["id"],
                                    "name": f["name"],
                                    "filter_type": f["filter_type"],
                                    "group_key": f.get("group_key"),
                                }
                                for f in filters
                            ]
                    response = self.response(200, **payload)
            except Exception:  # noqa: BLE001
                logger.warning(
                    "Failed to annotate dataset list with RLS info",
                    exc_info=True,
                )
        return response

    @expose("/", methods=("POST",))
    @protect()
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.post",
        log_to_statsd=False,
    )
    @requires_json
    def post(self) -> Response:
        """Create a new dataset.
        ---
        post:
          summary: Create a new dataset
          requestBody:
            description: Dataset schema
            required: true
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/{{self.__class__.__name__}}.post'
          responses:
            201:
              description: Dataset added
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
            new_model = CreateDatasetCommand(item).run()
            return self.response(
                201,
                id=new_model.id,
                result=item,
                data=new_model.data,
                uuid=new_model.uuid,
            )
        except OAuth2RedirectError:
            # Must reach the client unchanged to start the OAuth2 dance;
            # ``@safe`` isn't used on this endpoint since it would otherwise
            # swallow this into an opaque 500 that drops the ``url``/``tab_id``
            # extras the frontend needs.
            raise
        except DatasetSoftDeletedTwinExistsError as ex:
            return self.response_422(message=str(ex))
        except DatasetInvalidError as ex:
            return self.response_422(message=ex.normalized_messages())
        except DatasetCreateFailedError as ex:
            logger.warning(
                "Error creating model %s: %s",
                self.__class__.__name__,
                str(ex),
                exc_info=True,
            )
            return self.response_422(message=str(ex))
        except SupersetTimeoutException as ex:
            # ``CreateDatasetCommand`` deliberately re-raises this, along with
            # other infra-level failures, unchanged instead of coercing it
            # into a 422 "invalid table"/"invalid sql" error. Of that group,
            # only the timeout has a status (408) worth surfacing distinctly;
            # the ``SupersetDBAPIError`` subclasses inherit the base class's
            # 500 and fall through to the broad ``except Exception`` below so
            # their raw driver/connection text isn't echoed to the client.
            logger.warning("Error creating dataset: %s", ex, exc_info=True)
            return self.response(ex.status, message=str(ex))
        except Exception:  # pylint: disable=broad-except
            # ``@safe`` isn't used on this endpoint (it would swallow the
            # ``OAuth2RedirectError`` re-raised above into an opaque 500), so
            # replicate its behavior here for any other unexpected exception:
            # log the full error server-side, but don't echo internal details
            # (ORM/driver error text, connection info) back to the caller.
            logger.exception("Unexpected error in DatasetRestApi.post")
            return self.response_500(message="Fatal error")

    @expose("/bulk", methods=("POST",))
    @protect()
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.bulk_create",
        log_to_statsd=False,
    )
    @requires_json
    def bulk_create(self) -> Response:
        """Register up to 100 tables or views, preserving individual results.
        ---
        post:
          summary: Register multiple tables or views as datasets
          requestBody:
            required: true
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/DatasetBulkCreateSchema'
          responses:
            200:
              description: Batch processed; inspect each result for its outcome
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      results:
                        type: array
                        items:
                          $ref: '#/components/schemas/DatasetBulkCreateResultSchema'
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            500:
              $ref: '#/components/responses/500'
        """
        try:
            data = DatasetBulkCreateSchema().load(request.json)
        except ValidationError as ex:
            return self.response_400(message=ex.messages)
        try:
            results = BulkCreateDatasetsCommand(data).run()
        except OAuth2RedirectError:
            raise
        except SupersetTimeoutException as ex:
            # Same mapping as the single create: the timeout keeps its 408,
            # while ``SupersetDBAPIError`` subclasses fall through to the
            # generic 500 below so driver text isn't echoed to the client.
            logger.warning("Error creating datasets: %s", ex, exc_info=True)
            return self.response(ex.status, message=str(ex))
        except Exception:  # pylint: disable=broad-except
            logger.exception("Unexpected error in DatasetRestApi.bulk_create")
            return self.response_500(message="Fatal error")
        return self.response(200, results=results)

    def _lock_contention_response(self) -> Response:
        """The shared retryable 409 for a conditional save losing a lock race.

        In the direct lock-acquisition and validator-read catches, the
        rollback is LOAD-BEARING for lock-wait-timeout: with
        ``innodb_rollback_on_timeout`` OFF (the MySQL default) a 1205
        rolls back only the failing STATEMENT -- the transaction is still
        alive and still holds any entity row lock already acquired, and
        this rollback is what releases it. For a deadlock (1213) InnoDB
        already rolled the transaction back and this clears the aborted
        session before responding. The decorated command-failure path
        already rolls back before raising; this shared cleanup is a
        harmless no-op on that path, not an additional required rollback.
        """
        db.session.rollback()  # pylint: disable=consider-using-transaction
        return self.response(
            409,
            message=_(
                "Another save is in progress for this dataset. Retry the same request."
            ),
        )

    def _refresh_after_update(self, pk: int) -> str | None:
        """
        Refresh a just-updated dataset's columns from its SQL.

        Returns None on success, or the message for a refresh that failed
        after the update committed: the edit is saved either way, so the
        message says so. A failure ``/refresh`` reports as 422 gets that
        treatment here; anything else (a connection failure, say) is raised
        unchanged, and the caller marks its response as saved.
        """
        command = RefreshDatasetCommand(pk)
        try:
            command.run()
        except DatasetRefreshFailedError as ex:
            logger.exception(
                "Error refreshing dataset during update %s: %s",
                self.__class__.__name__,
                str(ex),
            )
            return _("The dataset was saved, but its columns could not be refreshed.")
        except _REFRESH_SQL_ERRORS as ex:
            if not _is_user_sql_error(ex, _refreshed_database(command)):
                raise
            logger.warning(
                "Error refreshing dataset during update %s: %s",
                self.__class__.__name__,
                ex.message,
            )
            return _(
                "The dataset was saved, but its columns could not be refreshed "
                "from its SQL: %(error)s",
                error=ex.message,
            )
        return None

    @expose("/<pk>", methods=("PUT",))
    @protect()
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.put",
        log_to_statsd=False,
    )
    @requires_json
    def put(self, pk: int) -> Response:  # noqa: C901
        """Update a dataset.
        ---
        put:
          summary: Update a dataset
          parameters:
          - in: path
            schema:
              type: integer
            name: pk
          - in: query
            schema:
              type: boolean
            name: override_columns
          - in: header
            schema:
              type: string
            name: If-Match
            description: >-
              Optional optimistic-concurrency guard. Pass the ``ETag``
              returned by a prior read of this dataset; the update is
              rejected with 412 if the dataset has changed since, or
              with a retryable 409 if a concurrent save won a lock race
              (see those responses for which action each calls for).
          requestBody:
            description: Dataset schema
            required: true
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/{{self.__class__.__name__}}.put'
          responses:
            200:
              description: Dataset changed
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
                          update (null if the dataset had no prior history).
                          Matches the ``version_number`` field of the list
                          versions endpoint. Unstable under retention
                          pruning — see ``old_transaction_id`` for a stable
                          identifier.
                      new_version:
                        type: integer
                        nullable: true
                        description: >-
                          0-based version_number of the newly-live row after
                          this update. Can equal ``old_version`` when no
                          versioned column changed, or when retention
                          pruning dropped an older closed row in the same
                          commit.
                      old_transaction_id:
                        type: integer
                        nullable: true
                        description: >-
                          Continuum transaction_id of the live row before
                          this update. Stable across retention pruning.
                      new_transaction_id:
                        type: integer
                        nullable: true
                        description: >-
                          Continuum transaction_id of the live row after
                          this update. When this differs from
                          ``old_transaction_id`` the update produced a new
                          version row (regardless of whether ``new_version``
                          changed).
                      old_version_uuid:
                        type: string
                        format: uuid
                        nullable: true
                        description: >-
                          Deterministic version_uuid of the live row before
                          this update. Null when version capture is disabled
                          or the dataset has no version rows yet.
                      new_version_uuid:
                        type: string
                        format: uuid
                        nullable: true
                        description: >-
                          Deterministic version_uuid of the live row after
                          this update. Null when version capture is disabled.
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
                A concurrent save on this dataset won a database lock
                race, so this conditional request could not be applied.
                The client's ``If-Match`` token is NOT proven stale:
                unlike a 412, the correct action is to retry the SAME
                request (with backoff; a few attempts, then surface the
                conflict) rather than refetch the entity for a new
                token.
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      message:
                        type: string
            412:
              description: >-
                The dataset changed since the version identified by the
                request's ``If-Match`` header; the update was not
                applied. The token is stale: refetch the entity to pick
                up the current version before retrying — retrying the
                same request unchanged will fail again (contrast the
                retryable 409 above).
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      message:
                        type: string
            422:
              $ref: '#/components/responses/422'
            500:
              $ref: '#/components/responses/500'
            503:
              $ref: '#/components/responses/503'
        """
        override_columns = (
            parse_boolean_string(request.args["override_columns"])
            if "override_columns" in request.args
            else False
        )
        try:
            item = self.edit_model_schema.load(request.json)
        # This validates custom Schema with custom validations
        except ValidationError as error:
            return self.response_400(message=error.messages)

        # Serialise conditional saves on this dataset: the guard below reads
        # the live version, the command writes, and the two must not interleave
        # with another request's. Only a conditional save pays for the locks; an
        # unconditional PUT behaves exactly as it did before the guard existed.
        # The validator's transaction id uses a locking read. The displayed
        # version number and lazy child reads can still observe an older
        # MySQL REPEATABLE READ snapshot; see lock_entity_for_update.
        conditional: bool = is_conditional_write()
        if conditional:
            # Blocking here is the serialisation doing its job; LOSING the
            # race at this acquisition (deadlock, or lock-wait timeout
            # after ``innodb_lock_wait_timeout``) is the most common
            # contention outcome of all three lock points and maps to the
            # same retryable 409 -- not an uncaught 500. The locked entity
            # is HELD for the rest of the request: the session's identity
            # map references clean objects weakly, so discarding the
            # return value could let the refreshed object be collected and
            # the command's find_by_id re-read a stale row on MySQL
            # REPEATABLE READ (see lock_entity_for_update).
            try:
                _locked_entity: SqlaTable | None = lock_entity_for_update(SqlaTable, pk)
            except OperationalError as ex:
                if not is_lock_contention_error(ex):
                    raise
                return self._lock_contention_response()

        # Live version identifiers before the update (empty + query-free when
        # ``ENABLE_VERSIONING_CAPTURE`` is off). On the conditional path the
        # live transaction id is read under an exclusive row lock: a plain
        # read is served from the request's REPEATABLE READ snapshot on MySQL
        # and can miss a concurrent commit, letting a stale If-Match token
        # pass the guard. A lock race lost at that read (deadlock / lock
        # wait) proves concurrent CONTENTION, not that this request's token
        # is stale — so it maps to a retryable 409, and the client should
        # retry the SAME request. (A deadlock at Continuum's version-row
        # insert inside the command is classified by the
        # DatasetUpdateFailedError handler below via ``__cause__`` and
        # returns the same 409.)
        try:
            old_info: EntityVersionInfo = current_entity_version_info(
                SqlaTable, pk, lock_for_stale_check=conditional
            )
        except OperationalError as ex:
            if not (conditional and is_lock_contention_error(ex)):
                raise
            return self._lock_contention_response()

        try:
            raise_for_stale_write(concurrency_token_from(old_info))
        except StaleEntityError:
            return set_version_etag(
                self.response(
                    412,
                    message=_(
                        "The dataset was changed by another user or browser tab "
                        "after you opened it. Reopen it to pick up the latest "
                        "version, then reapply your changes."
                    ),
                ),
                concurrency_token_from(old_info),
            )

        try:
            # Two commands, two commits, two Continuum transactions for an
            # ``override_columns`` save — deliberately NOT merged into one
            # transaction. A single-transaction design was attempted and
            # reverted: ``DBEventLogger`` writes request logs through the
            # SHARED scoped session and calls ``commit()`` /
            # ``rollback()`` on it mid-request (superset/utils/log.py),
            # so any save held uncommitted across a logged sub-action can
            # be committed half-done (Postgres/MySQL) or rolled back
            # entirely on a transient logger failure (SQLite's
            # "database is locked"). Until the event logger gets its own
            # session, per-command commit boundaries are the only shape
            # whose failure modes are honest. Consequence the
            # version-history UI must tolerate: one logical save can
            # surface as two version transactions stamped the same second.
            changed_model = UpdateDatasetCommand(pk, item, override_columns).run()
            # Capture the post-update identifiers BEFORE the refresh:
            # RefreshDatasetCommand commits its own transaction, so reading
            # afterwards would attribute the refresh's version to the
            # user's update (and old→new would span two transactions).
            new_info = current_entity_version_info(
                SqlaTable, changed_model.id, changed_model.uuid
            )
            etag_version_uuid = concurrency_token_from(new_info)
            if override_columns:
                try:
                    refresh_error = self._refresh_after_update(pk)
                except Exception:
                    # Whichever handler answers this error keeps its status and
                    # message, but the update is committed: the response has to
                    # say so and carry the saved version's ETag too.
                    after_this_request(
                        lambda response: _mark_update_saved(response, etag_version_uuid)
                    )
                    raise
                if refresh_error is not None:
                    # The update is committed and the refresh rolled back, so
                    # the live version is the update's: hand its ETag back, or
                    # the editor's next save is refused as a stale tab.
                    return set_version_etag(
                        self.response(422, message=refresh_error, saved=True),
                        etag_version_uuid,
                    )
                # The ETag must reflect the entity's *current live* version,
                # which after the refresh is the refresh's transaction —
                # re-read it rather than reusing the pre-refresh uuid.
                etag_version_uuid = entity_concurrency_token(
                    SqlaTable, changed_model.id, changed_model.uuid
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
            set_version_etag(response, etag_version_uuid)
        except DatasetNotFoundError:
            response = self.response_404()
        except DatasetForbiddenError:
            response = self.response_403()
        except DatasetInvalidError as ex:
            response = self.response_422(message=ex.normalized_messages())
        except DatasetSoftDeletedTwinExistsError as ex:
            response = self.response_422(message=str(ex))
        except DatasetUpdateFailedError as ex:
            # The gap lock the conditional path's locking read takes on a
            # zero-live-row range can deadlock against another conditional
            # writer at Continuum's version-row INSERT inside the command;
            # on_error chains the driver error as __cause__, and the update
            # transaction has rolled back. (The post-commit override_columns
            # refresh raises its own exception type and cannot reach this
            # branch.) Same retryable classification as the read-point
            # handler above: the token is not proven stale.
            if conditional and is_lock_contention_error(ex.__cause__):
                return self._lock_contention_response()
            logger.exception(
                "Error updating model %s: %s",
                self.__class__.__name__,
                str(ex),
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
        """Delete a dataset.

        When the ``SOFT_DELETE`` feature flag is enabled, marks the dataset
        as deleted (sets ``deleted_at``) and hides it from list/detail
        endpoints and relationship loads; the row is preserved and
        recoverable via ``POST /api/v1/dataset/<uuid>/restore`` by an editor
        or admin. With the flag disabled (the default), the dataset is
        permanently hard-deleted and is not recoverable.
        ---
        delete:
          summary: Delete a dataset (soft delete, recoverable via restore,
            when the SOFT_DELETE feature flag is enabled; permanent otherwise)
          parameters:
          - in: path
            schema:
              type: integer
            name: pk
          responses:
            200:
              description: Dataset delete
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
            DeleteDatasetCommand([pk]).run()
            return self.response(200, message="OK")
        except DatasetNotFoundError:
            return self.response_404()
        except DatasetForbiddenError:
            return self.response_403()
        except DatasetDeleteFailedError as ex:
            logger.error(
                "Error deleting model %s: %s",
                self.__class__.__name__,
                str(ex),
                exc_info=True,
            )
            return self.response_422(message=str(ex))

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
        """Download multiple datasets as YAML files.
        ---
        get:
          summary: Download multiple datasets as YAML files
          parameters:
          - in: query
            name: q
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/get_export_ids_schema'
          responses:
            200:
              description: Dataset export
              content:
                text/plain:
                  schema:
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
        requested_ids = kwargs["rison"]

        timestamp = datetime.now().strftime("%Y%m%dT%H%M%S")
        root = f"dataset_export_{timestamp}"
        filename = f"{root}.zip"

        buf = BytesIO()
        with ZipFile(buf, "w") as bundle:
            try:
                for file_name, file_content in ExportDatasetsCommand(
                    requested_ids
                ).run():
                    write_zip_entry(
                        bundle, f"{root}/{file_name}", file_content().encode()
                    )
            except DatasetNotFoundError:
                return self.response_404()
        buf.seek(0)

        return send_export_zip(buf, filename)

    @expose("/duplicate", methods=("POST",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.duplicate",
        log_to_statsd=False,
    )
    @requires_json
    def duplicate(self) -> Response:
        """Duplicate a dataset.
        ---
        post:
          summary: Duplicate a dataset
          requestBody:
            description: Dataset schema
            required: true
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/DatasetDuplicateSchema'
          responses:
            201:
              description: Dataset duplicated
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      id:
                        type: number
                      result:
                        $ref: '#/components/schemas/DatasetDuplicateSchema'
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
            item = self.duplicate_model_schema.load(request.json)
        # This validates custom Schema with custom validations
        except ValidationError as error:
            return self.response_400(message=error.messages)

        try:
            new_model = DuplicateDatasetCommand(item).run()
            return self.response(201, id=new_model.id, result=item)
        except DatasetAccessDeniedError:
            return self.response_403()
        except DatasetInvalidError as ex:
            return self.response_422(
                message=(
                    ex.normalized_messages()
                    if isinstance(ex, ValidationError)
                    else str(ex)
                )
            )
        except (DatasetCreateFailedError, DatasetDuplicateFailedError) as ex:
            logger.warning(
                "Error creating model %s: %s",
                self.__class__.__name__,
                str(ex),
                exc_info=True,
            )
            return self.response_422(message=str(ex))

    @expose("/<pk>/refresh", methods=("PUT",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.refresh",
        log_to_statsd=False,
    )
    def refresh(self, pk: int) -> Response:
        """Refresh and update columns of a dataset.
        ---
        put:
          summary: Refresh and update columns of a dataset
          parameters:
          - in: path
            schema:
              type: integer
            name: pk
          responses:
            200:
              description: Dataset delete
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
        command = RefreshDatasetCommand(pk)
        try:
            command.run()
            return self.response(200, message="OK")
        except DatasetNotFoundError:
            return self.response_404()
        except DatasetForbiddenError:
            return self.response_403()
        except DatasetRefreshFailedError as ex:
            if _connection_failure_cause(ex) is not None:
                # The metadata database dropped/invalidated a pooled
                # connection mid-request (e.g. "SSL connection has been
                # closed unexpectedly"). That is a transient infra blip, not
                # a dataset/Superset bug: log at warning so it doesn't read
                # as an unhandled error in Sentry, while still returning the
                # same typed 422 the client already handles.
                logger.warning(
                    "Transient database connection error refreshing dataset %s: %s",
                    self.__class__.__name__,
                    str(ex),
                    exc_info=True,
                )
            else:
                logger.error(
                    "Error refreshing dataset %s: %s",
                    self.__class__.__name__,
                    str(ex),
                    exc_info=True,
                )
            return self.response_422(message=str(ex))
        except _REFRESH_SQL_ERRORS as ex:
            if not _is_user_sql_error(ex, _refreshed_database(command)):
                # Connection and other infrastructure failures stay loud.
                raise
            # The dataset's own SQL is unrunnable (ambiguous column, malformed
            # SELECT, ...) -- a caller-correctable condition, not a server
            # fault. Left to escape, ``@safe`` would log it at ERROR and
            # return a 500.
            logger.warning(
                "Error refreshing dataset %s: %s",
                self.__class__.__name__,
                ex.message,
            )
            return self.response_422(message=ex.message)

    @expose("/<pk>/detect_datetime_formats", methods=("POST",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: (
            f"{self.__class__.__name__}.detect_datetime_formats"
        ),
        log_to_statsd=False,
    )
    def detect_datetime_formats(self, pk: int) -> Response:
        """Detect and store datetime formats for dataset columns.
        ---
        post:
          summary: Detect datetime formats for dataset columns
          parameters:
          - in: path
            schema:
              type: integer
            name: pk
          - in: query
            schema:
              type: boolean
            name: force
            description: Force re-detection even if formats already exist
          responses:
            200:
              description: Datetime formats detected
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      message:
                        type: string
                      formats:
                        type: object
                        additionalProperties:
                          type: string
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            404:
              $ref: '#/components/responses/404'
            500:
              $ref: '#/components/responses/500'
        """
        # pylint: disable=import-outside-toplevel
        from superset.datasets.datetime_format_detector import DatetimeFormatDetector

        try:
            # Get force parameter from query string
            force = parse_boolean_string(request.args.get("force", "false"))

            # Get dataset
            dataset = DatasetDAO.find_by_id(pk)
            if not dataset:
                return self.response_404()

            # Check editorship
            try:
                security_manager.raise_for_editorship(dataset)
            except Exception:  # pylint: disable=broad-except
                return self.response_403()

            # Detect formats
            detector = DatetimeFormatDetector()
            formats = detector.detect_all_formats(dataset, force=force)

            return self.response(
                200,
                message="Datetime formats detected successfully",
                formats=formats,
            )
        except Exception:  # pylint: disable=broad-except
            logger.exception(
                "Error detecting datetime formats for dataset %s",
                pk,
            )
            return self.response_500(
                message="An error occurred while processing the request."
            )

    @expose("/<id_or_uuid>/related_objects", methods=("GET",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: (
            f"{self.__class__.__name__}.related_objects"
        ),
        log_to_statsd=False,
    )
    def related_objects(self, id_or_uuid: str) -> Response:
        """Get charts and dashboards count associated to a dataset.
        ---
        get:
          summary: Get charts and dashboards count associated to a dataset
          parameters:
          - in: path
            name: id_or_uuid
            schema:
              type: string
          responses:
            200:
            200:
              description: Query result
              content:
                application/json:
                  schema:
                    $ref: "#/components/schemas/DatasetRelatedObjectsResponse"
            401:
              $ref: '#/components/responses/401'
            404:
              $ref: '#/components/responses/404'
            500:
              $ref: '#/components/responses/500'
        """
        dataset = DatasetDAO.find_by_id_or_uuid(id_or_uuid)
        if not dataset:
            return self.response_404()
        data = DatasetDAO.get_related_objects(dataset.id)
        return self.response(200, **self._related_objects_payload(data))

    @expose("/related_objects/", methods=("GET",))
    @protect()
    @safe
    @statsd_metrics
    @parse_rison(get_related_objects_ids_schema)
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: (
            f"{self.__class__.__name__}.bulk_related_objects"
        ),
        log_to_statsd=False,
    )
    def bulk_related_objects(self, **kwargs: Any) -> Response:
        """Get charts and dashboards associated to multiple datasets.
        ---
        get:
          summary: Get charts and dashboards associated to multiple datasets
          description: >-
            Aggregates the charts built on any of the requested datasets and the
            dashboards that depend on them, through those charts or through a
            native filter or display control targeting a dataset. Each chart and
            dashboard is listed once even if it depends on several of the
            datasets. Requested datasets the user cannot see are ignored; the
            response is 404 only when none of them are visible.
          parameters:
          - in: query
            name: q
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/get_related_objects_ids_schema'
          responses:
            200:
              description: Query result
              content:
                application/json:
                  schema:
                    $ref: "#/components/schemas/DatasetRelatedObjectsResponse"
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            404:
              $ref: '#/components/responses/404'
            500:
              $ref: '#/components/responses/500'
        """
        datasets = DatasetDAO.find_by_ids(kwargs["rison"])
        if not datasets:
            return self.response_404()
        data = DatasetDAO.get_related_objects_for_datasets(
            [dataset.id for dataset in datasets]
        )
        return self.response(200, **self._related_objects_payload(data))

    @staticmethod
    def _related_objects_payload(data: dict[str, Any]) -> dict[str, Any]:
        """
        Serialize related charts and dashboards.

        ``count`` is the full number of dependents so the caller can warn about
        the real blast radius; ``result`` only lists the ones the current user
        can access and ``restricted_count`` says how many were withheld.
        """
        charts = [
            {
                "id": chart.id,
                "slice_name": chart.slice_name,
                "viz_type": chart.viz_type,
            }
            for chart in data["charts"]
            if security_manager.can_access_chart(chart)
        ]
        dashboards = [
            {
                "id": dashboard.id,
                "json_metadata": dashboard.json_metadata,
                "slug": dashboard.slug,
                "title": dashboard.dashboard_title,
            }
            for dashboard in data["dashboards"]
            if security_manager.can_access_dashboard(dashboard)
        ]
        return {
            "charts": {
                "count": len(data["charts"]),
                "restricted_count": len(data["charts"]) - len(charts),
                "result": charts,
            },
            "dashboards": {
                "count": len(data["dashboards"]),
                "restricted_count": len(data["dashboards"]) - len(dashboards),
                "result": dashboards,
            },
        }

    @expose("/<int:pk>/column_usage", methods=("POST",))
    @protect()
    @safe
    @statsd_metrics
    @requires_json
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.column_usage",
        log_to_statsd=False,
    )
    def column_usage(self, pk: int) -> Response:
        """Find what references the given columns of a dataset.
        ---
        post:
          summary: List the objects that reference the given dataset columns
          description: >-
            Read-only. Scans the metrics and calculated columns of the dataset, and
            the charts and dashboard native filters built on it that the
            caller can access. A reference found inside SQL is reported with
            certainty `possible`.
          parameters:
          - in: path
            schema:
              type: integer
            name: pk
            description: The dataset ID
          requestBody:
            required: true
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/ColumnUsageRequestSchema'
          responses:
            200:
              description: >-
                `metrics`, `calculated_columns`, `charts` and `dashboards`
                lists; every entry maps each matched column to `exact` or
                `possible`.
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        type: object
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
        dataset = DatasetDAO.find_by_id(pk)
        if not dataset or not security_manager.can_access_datasource(dataset):
            return self.response_404()
        try:
            security_manager.raise_for_editorship(dataset)
        except SupersetSecurityException:
            return self.response_403()
        try:
            payload = ColumnUsageRequestSchema().load(request.json)
        except ValidationError as error:
            return self.response_400(message=error.messages)

        related = DatasetDAO.get_related_objects(dataset.id)
        charts = [c for c in related["charts"] if security_manager.can_access_chart(c)]
        dashboards = [
            d for d in related["dashboards"] if security_manager.can_access_dashboard(d)
        ]
        return self.response(
            200,
            result=find_column_usage(dataset, payload["columns"], charts, dashboards),
        )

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
        """Bulk delete datasets.

        When the ``SOFT_DELETE`` feature flag is enabled, marks each dataset
        as deleted (sets ``deleted_at``) and hides it from list/detail
        endpoints and relationship loads; rows are preserved and recoverable
        via ``POST /api/v1/dataset/<uuid>/restore`` by an editor or admin.
        With the flag disabled (the default), the datasets are permanently
        hard-deleted and are not recoverable.
        ---
        delete:
          summary: Bulk delete datasets (soft delete, recoverable via restore,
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
              description: Dataset bulk delete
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
            422:
              $ref: '#/components/responses/422'
            500:
              $ref: '#/components/responses/500'
        """
        item_ids = kwargs["rison"]
        try:
            DeleteDatasetCommand(item_ids).run()
            return self.response(
                200,
                message=ngettext(
                    "Deleted %(num)d dataset",
                    "Deleted %(num)d datasets",
                    num=len(item_ids),
                ),
            )
        except DatasetNotFoundError:
            return self.response_404()
        except DatasetForbiddenError:
            return self.response_403()
        except DatasetDeleteFailedError as ex:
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
        """Restore a soft-deleted dataset.
        ---
        post:
          summary: Restore a soft-deleted dataset
          parameters:
          - in: path
            schema:
              type: string
              format: uuid
            name: uuid
          responses:
            200:
              description: Dataset restored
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

    @expose("/<uuid>/purge-impact", methods=("GET",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.purge_impact",
        log_to_statsd=False,
    )
    def purge_impact(self, uuid: str) -> Response:
        """Preview the dependency impact of purging an archived dataset.
        ---
        get:
          summary: Preview the dependency impact of purging an archived dataset
          description: >-
            Report the charts and dashboards that depend on an archived
            dataset, with an impact token that must be echoed back on the
            purge request. Limited to owners and admins (same audience as
            restore).
          parameters:
          - in: path
            schema:
              type: string
              format: uuid
            name: uuid
          responses:
            200:
              description: Dependency impact of purging the dataset
              content:
                application/json:
                  schema:
                    $ref: '#/components/schemas/DatasetPurgeImpactSchema'
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            404:
              $ref: '#/components/responses/404'
            500:
              $ref: '#/components/responses/500'
        """
        try:
            impact: DatasetPurgeImpact = PurgeArchivedCommand(
                uuid, _DATASET_PURGE_BINDING
            ).preview_dataset_impact()
            return self.response(200, **serialize_dataset_purge_impact(impact))
        except DatasetNotFoundError:
            return self.response_404()
        except DatasetForbiddenError:
            return self.response_403()
        except Exception:  # noqa: BLE001
            logger.exception("Unable to collect dataset purge impact")
            return self.response_500(
                message="The dependency impact could not be determined"
            )

    @expose("/<uuid>/purge", methods=("POST",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.purge",
        log_to_statsd=False,
    )
    @requires_json
    def purge(self, uuid: str) -> Response:
        """Permanently delete a soft-deleted (archived) dataset.
        ---
        post:
          summary: Permanently delete a soft-deleted dataset
          description: >-
            Irreversibly remove an archived dataset and its dependents. Limited
            to owners and admins (same audience as restore).
          parameters:
          - in: path
            schema:
              type: string
              format: uuid
            name: uuid
          requestBody:
            description: Confirmed dependency impact
            required: true
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/DatasetPurgeRequestSchema'
          responses:
            200:
              description: Dataset permanently deleted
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
              description: Dataset dependency impact changed
              content:
                application/json:
                  schema:
                    type: object
                    required: [message, reason, impact]
                    properties:
                      message:
                        type: string
                      reason:
                        type: string
                        enum: [purge_impact_changed]
                      impact:
                        $ref: '#/components/schemas/DatasetPurgeImpactSchema'
            422:
              $ref: '#/components/responses/422'
            500:
              $ref: '#/components/responses/500'
        """
        try:
            body: dict[str, Any] = DatasetPurgeRequestSchema().load(request.json)
            confirmed_impact_token: str = body["confirmed_impact_token"]
            PurgeArchivedCommand(
                uuid,
                _DATASET_PURGE_BINDING,
                confirmed_impact_token=confirmed_impact_token,
            ).run()
            return self.response(200, message="OK")
        except ValidationError as ex:
            return self.response_400(message=ex.messages)
        except PurgeImpactChangedError as ex:
            return self.response(
                409,
                message=str(ex),
                reason="purge_impact_changed",
                impact=serialize_dataset_purge_impact(ex.impact),
            )
        except DatasetNotFoundError:
            return self.response_404()
        except DatasetForbiddenError:
            return self.response_403()
        except DatasetDeleteFailedError as ex:
            logger.error(
                "Error purging model %s: %s",
                self.__class__.__name__,
                str(ex),
                exc_info=True,
            )
            return self.response_422(message=str(ex))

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
        """Import dataset(s) with associated databases.

        When the ``SOFT_DELETE`` feature flag is enabled and an imported
        dataset's UUID matches an existing **soft-deleted** dataset, the
        import restores that dataset and applies the upload's contents —
        **even when ``overwrite`` is not set**. Active datasets keep the
        usual contract (never mutated without ``overwrite=true``); a
        soft-deleted UUID match is treated as an explicit request to bring
        the dataset back. Requires ``can_write`` and editorship of the
        deleted row (or admin). See UPDATING.md for details.
        ---
        post:
          summary: Import dataset(s) with associated databases
          requestBody:
            required: true
            content:
              multipart/form-data:
                schema:
                  type: object
                  properties:
                    formData:
                      description: upload file (ZIP or YAML)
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
                      description: overwrite existing datasets?
                      type: boolean
                    sync_columns:
                      description: sync columns?
                      type: boolean
                    sync_metrics:
                      description: sync metrics?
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
              description: Dataset import result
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
        sync_columns = request.form.get("sync_columns") == "true"
        sync_metrics = request.form.get("sync_metrics") == "true"
        ssh_tunnel_passwords = parse_json_form_field("ssh_tunnel_passwords")
        ssh_tunnel_private_keys = parse_json_form_field("ssh_tunnel_private_keys")
        ssh_tunnel_priv_key_passwords = parse_json_form_field(
            "ssh_tunnel_private_key_passwords"
        )
        encrypted_extra_secrets = parse_json_form_field("encrypted_extra_secrets")

        command = ImportDatasetsCommand(
            contents,
            passwords=passwords,
            overwrite=overwrite,
            ignore_unknown_fields=ignore_unknown_fields,
            sync_columns=sync_columns,
            sync_metrics=sync_metrics,
            ssh_tunnel_passwords=ssh_tunnel_passwords,
            ssh_tunnel_private_keys=ssh_tunnel_private_keys,
            ssh_tunnel_priv_key_passwords=ssh_tunnel_priv_key_passwords,
            encrypted_extra_secrets=encrypted_extra_secrets,
        )
        try:
            command.run()
        except CommandException as ex:
            # CommandException handler for expected, client-caused failures.
            return command_exception_response(ex)
        return self.response(200, message="OK", warnings=command.warnings)

    @expose("/get_or_create/", methods=("POST",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: (
            f"{self.__class__.__name__}.get_or_create_dataset"
        ),
        log_to_statsd=False,
    )
    def get_or_create_dataset(self) -> Response:
        """Retrieve a dataset by name, or create it if it does not exist.
        ---
        post:
          summary: Retrieve a table by name, or create it if it does not exist
          requestBody:
            required: true
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/GetOrCreateDatasetSchema'
          responses:
            200:
              description: The ID of the table
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        type: object
                        properties:
                          table_id:
                            type: integer
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            422:
              $ref: '#/components/responses/422'
            500:
              $ref: '#/components/responses/500'
        """
        try:
            body = GetOrCreateDatasetSchema().load(request.json)
        except ValidationError as ex:
            return self.response(400, message=ex.messages)
        table_name = body["table_name"]
        database_id = body["database_id"]
        # Dual-path lookup. When the caller specifies ``schema``, query the
        # full ``(database_id, catalog, schema, table_name)`` uniqueness key
        # — this is the path that fixes #30377 by disambiguating datasets
        # that share a ``table_name`` across schemas/catalogs. When the
        # caller omits ``schema``, fall back to the legacy schema-agnostic
        # ``get_table_by_name`` so external callers that relied on
        # schema-blind matching still find their dataset (typically a
        # physical Postgres/MySQL table stored with a non-NULL schema).
        # If two datasets share the ``table_name`` across schemas and the
        # caller omits ``schema``, surface a 400 with an actionable message
        # instead of the original 500 ``MultipleResultsFound``. The same guard
        # applies when the caller supplies ``schema`` but two legacy rows still
        # match with ``catalog=None`` (the composite unique constraint treats
        # NULL catalogs as distinct), so both branches catch the exception.
        # Catalog follows the same literal-pass rule: existing datasets
        # created before multi-catalog support landed are stored with
        # ``catalog=None``, so applying ``database.get_default_catalog()``
        # would miss them.
        schema = body.get("schema") or None
        catalog = body.get("catalog") or None
        if schema:
            try:
                table = DatasetDAO.get_table_by_catalog_schema_and_name(
                    database_id,
                    table_name,
                    schema=schema,
                    catalog=catalog,
                    skip_base_filter=True,
                )
            except MultipleResultsFound:
                return self.response_400(
                    message=(
                        f"Multiple datasets named '{table_name}' exist in "
                        f"schema '{schema}' of this database with no catalog "
                        "set. These are duplicate legacy rows; contact an "
                        "admin to remove the duplicates."
                    )
                )
        else:
            try:
                table = DatasetDAO.get_table_by_name(database_id, table_name)
            except MultipleResultsFound:
                return self.response_400(
                    message=(
                        f"Multiple datasets named '{table_name}' exist in this "
                        "database across different schemas. Specify the "
                        "'schema' field to disambiguate."
                    )
                )
        if table:
            return self.response(200, result={"table_id": table.id})

        body["database"] = database_id
        try:
            tbl = CreateDatasetCommand(body).run()
            return self.response(200, result={"table_id": tbl.id})
        except DatasetSoftDeletedTwinExistsError as ex:
            # Share the archived dataset's recovery guidance with POST /dataset/.
            return self.response_422(message=str(ex))
        except DatasetInvalidError as ex:
            return self.response_422(message=ex.normalized_messages())
        except DatasetCreateFailedError as ex:
            logger.warning(
                "Error creating model %s: %s",
                self.__class__.__name__,
                str(ex),
                exc_info=True,
            )
            return self.response_422(message=ex.message)

    @expose("/warm_up_cache", methods=("PUT",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.warm_up_cache",
        log_to_statsd=False,
    )
    def warm_up_cache(self) -> Response:
        """Warm up the cache for each chart powered by the given table.
        ---
        put:
          summary: Warm up the cache for each chart powered by the given table
          description: >-
            Warms up the cache for the table.
            Note for slices a force refresh occurs.
            In terms of the `extra_filters` these can be obtained from records in the JSON
            encoded `logs.json` column associated with the `explore` action.
          requestBody:
            description: >-
              Identifies the database and table to warm up cache for, and any
              additional dashboard or filter context to use.
            required: true
            content:
              application/json:
                schema:
                  $ref: "#/components/schemas/DatasetCacheWarmUpRequestSchema"
          responses:
            200:
              description: Each chart's warmup status
              content:
                application/json:
                  schema:
                    $ref: "#/components/schemas/DatasetCacheWarmUpResponseSchema"
            400:
              $ref: '#/components/responses/400'
            404:
              $ref: '#/components/responses/404'
            500:
              $ref: '#/components/responses/500'
        """  # noqa: E501
        try:
            body = DatasetCacheWarmUpRequestSchema().load(request.json)
        except ValidationError as error:
            return self.response_400(message=error.messages)
        try:
            result = DatasetWarmUpCacheCommand(
                body["db_name"],
                body["table_name"],
                body.get("dashboard_id"),
                body.get("extra_filters"),
            ).run()
            return self.response(200, result=result)
        except CommandException as ex:
            return self.response(ex.status, message=ex.message)

    @expose("/<id_or_uuid>", methods=("GET",))
    @protect()
    @safe
    @parse_rison(get_item_schema)
    @statsd_metrics
    @handle_api_exception
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.get",
        log_to_statsd=False,
    )
    def get(self, id_or_uuid: str, **kwargs: Any) -> Response:
        """Get a dataset.
        ---
        get:
          summary: Get a dataset
          description: Get a dataset by ID
          parameters:
          - in: path
            schema:
              type: string
            description: Either the id of the dataset, or its uuid
            name: id_or_uuid
          - in: query
            name: q
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/get_item_schema'
          - in: query
            name: include_rendered_sql
            description: >-
              Should Jinja macros from sql, metrics and columns be rendered
              and included in the response
            schema:
              type: boolean
          responses:
            200:
              description: Dataset object has been returned.
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      id:
                        description: The item id
                        type: string
                      result:
                        $ref: '#/components/schemas/{{self.__class__.__name__}}.get'
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            422:
              $ref: '#/components/responses/422'
            500:
              $ref: '#/components/responses/500'
        """
        table = DatasetDAO.find_by_id_or_uuid(id_or_uuid)
        if not table:
            return self.response_404()

        response: dict[str, Any] = {}
        args = kwargs.get("rison", {})
        select_cols = args.get(API_SELECT_COLUMNS_RIS_KEY, [])
        pruned_select_cols = [col for col in select_cols if col in self.show_columns]
        self.set_response_key_mappings(
            response,
            self.get,
            args,
            **{API_SELECT_COLUMNS_RIS_KEY: pruned_select_cols},
        )
        if pruned_select_cols:
            show_model_schema = self.model2schemaconverter.convert(pruned_select_cols)
        else:
            show_model_schema = self.show_model_schema

        response["id"] = table.id
        response[API_RESULT_RES_KEY] = show_model_schema.dump(table, many=False)

        # remove folders from response if `DATASET_FOLDERS` is disabled, so that it's
        # possible to inspect if the feature is supported or not
        if (
            not is_feature_enabled("DATASET_FOLDERS")
            and "folders" in response[API_RESULT_RES_KEY]
        ):
            del response[API_RESULT_RES_KEY]["folders"]

        if parse_boolean_string(request.args.get("include_rendered_sql")):
            try:
                processor = get_template_processor(table.database, table)
                response["result"] = self.render_dataset_fields(
                    response["result"], processor
                )
            except SupersetTemplateException as ex:
                return self.response(ex.status, message=str(ex))

        detailed_rls = DatasetDAO.get_rls_filters_for_dataset(table.id)
        if security_manager.can_access("can_read", "Row Level Security"):
            response[API_RESULT_RES_KEY]["rls_filters"] = detailed_rls
        else:
            response[API_RESULT_RES_KEY]["rls_filters"] = [
                {
                    "id": f["id"],
                    "name": f["name"],
                    "filter_type": f["filter_type"],
                    "group_key": f.get("group_key"),
                }
                for f in detailed_rls
            ]

        result = set_version_etag(
            self.response(200, **response),
            entity_concurrency_token(SqlaTable, table.id, table.uuid),
        )
        # The ETag tracks the dataset's own version, but the body also carries
        # data that changes without a new version, such as the RLS rules
        # linked to the dataset. Keep browsers from storing it, so that a
        # conditional request answered 304 never brings back a stale body.
        result.headers["Cache-Control"] = "no-store"
        return result

    @expose("/<int:pk>/partition_mapping/preview/", methods=("POST",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: (
            f"{self.__class__.__name__}.partition_mapping_preview"
        ),
        log_to_statsd=False,
    )
    def partition_mapping_preview(self, pk: int) -> Response:
        """Preview the predicate a partition value transform would emit.
        ---
        post:
          summary: Preview a partition filter mapping
          description: >-
            Evaluate a partition value transform at sample values and return
            the predicate that would be appended to queries. The predicate is
            built by the same code the query path uses, so the preview cannot
            drift from what a chart emits. Parse and denylist checks run
            before anything reaches the engine, so an unparseable transform
            costs no query.
          parameters:
          - in: path
            schema:
              type: integer
            name: pk
            description: The dataset ID
          requestBody:
            required: true
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/PartitionMappingPreviewSchema'
          responses:
            200:
              description: Preview result
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        type: object
                        properties:
                          valid:
                            type: boolean
                            description: >-
                              Expression/predicate evaluation succeeded;
                              not a guarantee of partition correspondence.
                          reason:
                            type: string
                            description: >-
                              Why predicate evaluation was declined.
                              Absent on evaluation success.
                              The editor branches on this to decide how to
                              present the failure.
                            enum:
                            - unbucketed_epoch
                            - unconfigured
                            - validation
                            - parse
                            - operator
                            - resolution
                            - offset
                            - escaping
                            - transform_escaping
                            - engine
                            - type
                          data_validation:
                            type: object
                            properties:
                              status:
                                type: string
                                enum:
                                - not_checked
                                - matched
                                - mismatch
                                - inconclusive
                                - refused
                              checked_rows:
                                type: integer
                              skipped_rows:
                                type: integer
                              mismatch_count:
                                type: integer
                              partitions_checked:
                                type: integer
                              partitions_requested:
                                type: integer
                              inconclusive_keys:
                                type: array
                                description: >-
                                  Partition keys whose rows could not be read,
                                  present when the status is inconclusive.
                                items:
                                  type: string
                              message:
                                type: string
                              examples:
                                type: array
                                items:
                                  type: object
                                  properties:
                                    source_value:
                                      type: string
                                    stored_key:
                                      type: string
                                    transformed_value:
                                      type: string
                                      nullable: true
                          sample_input:
                            type: string
                          emitted_predicate:
                            type: string
                          error:
                            type: string
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            404:
              $ref: '#/components/responses/404'
            429:
              description: Too many preview requests for this dataset
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      message:
                        type: string
            500:
              $ref: '#/components/responses/500'
        """
        if not is_feature_enabled("PARTITION_FILTER_MAPPING"):
            return self.response_404()

        dataset = DatasetDAO.find_by_id(pk)
        if not dataset:
            return self.response_404()
        try:
            security_manager.raise_for_editorship(dataset)
        except SupersetSecurityException:
            return self.response_403()

        try:
            payload = PartitionMappingPreviewSchema().load(request.json)
        except ValidationError as error:
            return self.response_400(message=error.messages)

        if not _consume_preview_rate_limit(pk):
            return self.response(
                429,
                message=_(
                    "Too many preview requests for this dataset. "
                    "Wait a moment and try again."
                ),
            )

        result = preview_partition_mapping(
            dataset,
            mapped_column=payload["mapped_column"],
            value_transform=payload["value_transform"],
            sample_values=payload["sample_values"],
            operator=FilterOperator(payload["operator"]),
            is_monotonic=payload["is_monotonic"],
            partition_column=payload["partition_column"],
        )
        result["data_validation"] = {"status": "not_checked"}
        if keys := payload["validation_partition_values"]:
            try:
                result["data_validation"] = validate_partition_data(
                    dataset,
                    mapped_column=payload["mapped_column"],
                    partition_column=payload["partition_column"],
                    value_transform=payload["value_transform"],
                    partition_values=keys,
                )
            except SupersetSecurityException:
                return self.response_403()
            except (TimeRangeLimitError, TimeRangeLimitsUnavailableError):
                pass
        return self.response(200, result=result)

    @expose("/<int:pk>/drill_info/", methods=("GET",))
    @protect()
    @parse_rison(get_drill_info_schema)
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: (
            f"{self.__class__.__name__}.get_drill_info"
        ),
        log_to_statsd=False,
    )
    def get_drill_info(self, pk: int, **kwargs: Any) -> Response:
        """Get dataset drill info.
        ---
        get:
          summary: Get dataset drill info
          parameters:
          - in: path
            schema:
              type: integer
            name: pk
            description: The dataset ID
          responses:
            200:
              description: Dataset drill info
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        type: object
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
        dashboard_id = kwargs["rison"].get("dashboard_id")
        drill_info_select_columns = [
            "id",
            "table_name",
            "editors.label",
            "editors.type",
            "created_by.first_name",
            "created_by.last_name",
            "created_on_humanized",
            "changed_by.first_name",
            "changed_by.last_name",
            "changed_on_humanized",
            "columns.column_name",
            "columns.verbose_name",
            "columns.groupby",
            "metrics.metric_name",
            "metrics.verbose_name",
        ]
        dataset_schema = DatasetDrillInfoSchema()

        # First try with regular access
        dataset: SqlaTable | None = self.datamodel.get(
            pk,
            self._base_filters,
            drill_info_select_columns,
            self.show_outer_default_load,
        )
        if dataset:
            return self.response(200, result=dataset_schema.dump(dataset))

        # Embedded user must pass a dash ID
        if not dashboard_id and security_manager.is_guest_user():
            return self.response_403()
        # RBAC user must pass a dash ID for fallback validation
        if not dashboard_id:
            return self.response_404()

        # Lazy load the dashboard and dataset for RBAC/embedded access check
        dashboard = DashboardDAO.find_by_id(dashboard_id, skip_base_filter=True)
        dataset_ = DatasetDAO.find_by_id(pk, skip_base_filter=True)
        if not (dashboard and dataset_):
            return self.response_404()
        if not security_manager.can_drill_dataset_via_dashboard_access(
            dataset_,
            dashboard,
        ):
            return self.response_403()
        # Load dataset again skipping base filters
        # We don't use `dataset_` to avoid lazy loading columns
        dataset = self.datamodel.get(
            pk,
            None,
            drill_info_select_columns,
            self.show_outer_default_load,
        )
        return self.response(200, result=dataset_schema.dump(dataset))

    @expose("/<int:pk>/time_range_limits/", methods=("GET",))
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
    def get_time_range_limits(self, pk: int) -> Response:
        """Get the time range limits of a dataset.
        ---
        get:
          summary: Get the time range limits of a dataset
          parameters:
          - in: path
            schema:
              type: integer
            name: pk
            description: The dataset ID
          responses:
            200:
              description: The global and dataset time range limits
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        $ref: '#/components/schemas/TimeRangeLimitsDatasetLimitsSchema'
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            404:
              $ref: '#/components/responses/404'
            503:
              $ref: '#/components/responses/503'
        """  # noqa: E501
        table = DatasetDAO.find_by_id(pk)
        if not table:
            return self.response_404()
        try:
            return self.response(200, result=dataset_limits_payload(table))
        except TimeRangeLimitsUnavailableError as ex:
            return json_error_response(
                [without_stored_value(ex.error, keep_for_level_editor=True)],
                status=ex.status,
            )

    @expose("/<int:pk>/time_range_limits/charts/", methods=("GET",))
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
    @parse_rison(get_time_range_limits_charts_schema)
    def get_time_range_limits_charts(self, pk: int, **kwargs: Any) -> Response:
        """List the charts on a dataset that a dataset policy would refuse.
        ---
        get:
          summary: List the charts on a dataset that a dataset policy would refuse
          description: >-
            Checks the saved charts on the dataset that the user can see against
            a proposed dataset policy, as chart data queries outside a dashboard
            are checked. Also answers what the editor shows for the policy:
            field errors and what it enforces with the global policy. A policy
            with field errors (one the dataset update refuses with 422) checks
            no chart. Writes nothing and runs no data query.
          parameters:
          - in: path
            schema:
              type: integer
            name: pk
            description: The dataset ID
          - in: query
            name: q
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/get_time_range_limits_charts_schema'
          responses:
            200:
              description: The charts the policy would refuse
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
        """  # noqa: E501
        table = DatasetDAO.find_by_id(pk)
        if not table:
            return self.response_404()
        try:
            security_manager.raise_for_editorship(table)
        except SupersetSecurityException:
            return self.response_403()
        try:
            with limit_scope(dataset_id=table.id):
                levels = load_stored_levels([table])
                policy, field_errors = proposed_policy(
                    kwargs["rison"],
                    table.extra,
                    "dataset",
                    lambda: levels.datasets[table.id],
                    levels.global_limits,
                )
                fields = editor_fields(
                    policy, field_errors, levels.global_limits, "dataset"
                )
                # A policy the PUT would refuse checks no chart, so its field
                # errors come back at once.
                result = (
                    {**unchecked_save_check(), "truncated": False}
                    if field_errors
                    else dataset_save_check(table, levels, policy, datetime.now())
                )
        except TimeRangeLimitsUnavailableError as ex:
            return json_error_response(
                [without_stored_value(ex.error, keep_for_level_editor=True)],
                status=ex.status,
            )
        except ProposedPolicyError as ex:
            return self.response_400(message=ex.messages)
        return self.response(200, result={**result, **fields})

    @staticmethod
    def render_dataset_fields(
        data: dict[str, Any], processor: BaseTemplateProcessor
    ) -> dict[str, Any]:
        """
        Renders Jinja macros in the ``sql``, ``metrics`` and ``columns`` fields.

        :param data: Dataset info to be rendered
        :param processor: A ``TemplateProcessor`` instance
        :return: Rendered dataset data
        """

        def render_item_list(item_list: list[dict[str, Any]]) -> list[dict[str, Any]]:
            return [
                (
                    {
                        **item,
                        "rendered_expression": processor.process_template(
                            item["expression"]
                        ),
                    }
                    if item.get("expression")
                    else item
                )
                for item in item_list
            ]

        items: list[tuple[str, str, str, Callable[[Any], Any]]] = [
            ("query", "sql", "rendered_sql", processor.process_template),
            ("metric", "metrics", "metrics", render_item_list),
            ("calculated column", "columns", "columns", render_item_list),
        ]
        for item_type, key, new_key, func in items:
            if not data.get(key):
                continue

            try:
                data[new_key] = func(data[key])
            except (TemplateError, SupersetSyntaxErrorException) as ex:
                template_exception = SupersetTemplateException(
                    f"Unable to render expression from dataset {item_type}.",
                )
                raise template_exception from ex

        return data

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
        """List version history for a dataset.
        ---
        get:
          summary: Return the version history for a dataset
          parameters:
          - in: path
            schema:
              type: string
              format: uuid
            name: uuid_str
            description: Dataset UUID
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
        return list_versions_endpoint(self, SqlaTable, uuid_str)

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
        """Return the dataset's state at a specific version.
        ---
        get:
          summary: Read-only snapshot of the dataset at a given version
          description: >-
            Returns the dataset's scalar fields plus reconstructed
            ``columns`` and ``metrics`` lists as they were at the target
            version. Does not modify live state.
          parameters:
          - in: path
            schema:
              type: string
              format: uuid
            name: uuid_str
            description: Dataset UUID
          - in: path
            schema:
              type: string
              format: uuid
            name: version_uuid_str
            description: Version UUID as returned by the list endpoint
          responses:
            200:
              description: Snapshot of the dataset at the target version
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        type: object
                        description: >-
                          The dataset's scalar fields at the target version
                          (entity-specific keys), plus `columns` / `metrics`
                          as they were at that version, plus a `_version`
                          block with the version-level metadata.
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
        return get_version_endpoint(self, SqlaTable, uuid_str, version_uuid_str)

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
        """Return the activity stream for a dataset.
        ---
        get:
          summary: Get a dataset's activity stream
          description: >-
            A dataset's own edits only. Datasets have no transitive layer in
            V2 — chart and dashboard edits that touch this dataset do NOT
            appear here. ``?include=self`` and ``?include=all`` return the
            dataset's own edits; ``?include=related`` returns an empty stream
            (a dataset has no related entities to fan out to).
          parameters:
          - in: path
            schema:
              type: string
              format: uuid
            name: uuid_str
            description: Dataset UUID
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

        return activity_endpoint(self, SqlaTable, uuid_str, request.args)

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
        """Restore a dataset to a previous version.
        ---
        post:
          summary: Revert a dataset to an earlier version (non-destructive)
          parameters:
          - in: path
            schema:
              type: string
              format: uuid
            name: uuid_str
            description: Dataset UUID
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
              returned by a prior read of this dataset (or of its version
              list); the restore is refused with 412 if the dataset has
              changed since. Without the header the restore runs
              unconditionally.
          responses:
            200:
              description: Dataset was restored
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
                The dataset changed since the version identified by the
                request's ``If-Match`` header; nothing was restored. The
                response's ``ETag`` carries the live version: refetch the
                dataset before retrying, since the same request will fail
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
        from superset.commands.dataset.restore_version import (
            RestoreDatasetVersionCommand,
        )

        return restore_version_endpoint(
            self,
            SqlaTable,
            RestoreDatasetVersionCommand,
            uuid_str,
            version_uuid_str,
        )
