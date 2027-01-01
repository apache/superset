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
import dataclasses
import logging
import math
import time
from typing import Any, cast

from flask import current_app as app, g, make_response, request, Response
from flask_appbuilder.api import expose, protect, rison, safe
from flask_appbuilder.api.schemas import get_list_schema
from marshmallow import ValidationError
from sqlalchemy.exc import OperationalError
from superset_core.semantic_layers.errors import SemanticViewConfigurationError
from superset_core.semantic_layers.types import Dimension, Grain
from superset_core.semantic_layers.view import CompatibilityEvidence

from superset import event_logger, is_feature_enabled, security_manager
from superset.commands.datasource.list import GetCombinedDatasourceListCommand
from superset.commands.exceptions import CommandException
from superset.common.chart_data import ChartDataResultFormat
from superset.common.tabular_query import (
    build_query_dict,
    execute_tabular_query,
    resolve_explorable,
    ResolvedExplorable,
    TabularQueryValidationError,
    validate_names,
    validate_query_names,
)
from superset.connectors.sqla.models import BaseDatasource, SqlaTable
from superset.constants import CACHE_DISABLED_TIMEOUT
from superset.daos.datasource import DatasourceDAO
from superset.daos.exceptions import DatasourceNotFound, DatasourceTypeNotSupportedError
from superset.databases.utils import is_connection_failure as _is_connection_failure
from superset.datasource.schemas import DatasourceQuerySchema
from superset.errors import SupersetErrorType
from superset.exceptions import (
    QueryObjectValidationError,
    SupersetException,
    SupersetGenericDBErrorException,
    SupersetSecurityException,
)
from superset.explorables.capabilities import (
    declared_capabilities,
    ExplorableCapabilities,
    project_operation_flags,
)
from superset.extensions import cache_manager
from superset.models.sql_lab import Query
from superset.semantic_layers.access import SemanticLayersDisabledError
from superset.semantic_layers.capabilities import supported_view_feature_names
from superset.semantic_layers.dimension_resolution import (
    AmbiguousDimensionError,
    dimension_support,
    dimensions_by_name,
    DimensionSupport,
    GrainSelectionError,
    has_grain_options,
    select_dimension,
)
from superset.semantic_layers.exceptions import (
    configuration_recovery_message,
    SemanticLayerConfigurationError,
    SemanticLayerExecutionError,
    SemanticLayerQueryRejectedError,
)
from superset.semantic_layers.execution import user_cache_partition
from superset.semantic_layers.mapper import SUPPORTED_FILTER_OPERATORS
from superset.semantic_layers.models import SemanticView
from superset.superset_typing import FlaskResponse, TimeWindow
from superset.time_range_limits.enforcement import column_values_window
from superset.time_range_limits.policy import (
    TimeRangeLimitError,
    TimeRangeLimitsUnavailableError,
)
from superset.utils import json
from superset.utils.cache import (
    default_data_cache_timeout,
    effective_cache_timeout,
    ONE_YEAR,
)
from superset.utils.cache_keys import add_impersonation_cache_key_if_needed
from superset.utils.core import (
    apply_max_row_limit,
    DatasourceType,
    FilterOperator,
    parse_boolean_string,
    SqlExpressionType,
)
from superset.utils.error_sanitization import (
    redact_sensitive_query_fields,
    sanitize_error_message,
    sanitize_superset_errors,
)
from superset.utils.hashing import hash_from_dict
from superset.views.base_api import BaseSupersetApi, protect_read, statsd_metrics

logger = logging.getLogger(__name__)


def _valid_grain_projection(
    cached: dict[str, Any], catalog: dict[str, Dimension]
) -> bool:
    """An old or partial advisory answer must not restore unsupported choices."""
    if not isinstance(cached, dict):
        return False
    support: Any = cached.get("dimension_support")
    if cached.get("_grain_format") != 1 or not isinstance(support, dict):
        return False
    compatible: Any = cached.get("compatible_dimensions")
    if not isinstance(compatible, list) or any(
        not isinstance(key, str) or key not in support for key in compatible
    ):
        return False
    name: str
    record: Any
    for name, record in support.items():
        if name not in catalog or not isinstance(record, dict):
            return False
        if has_grain_options(catalog[name]):
            options: Any = record.get("grain_options")
            if not isinstance(options, list):
                return False
            ids: set[str] = set()
            option: Any
            for option in options:
                if (
                    not isinstance(option, dict)
                    or not isinstance(option.get("id"), str)
                    or option["id"] in ids
                ):
                    return False
                ids.add(option["id"])
    return True


def _connection_failure_cause(ex: BaseException) -> OperationalError | None:
    """
    Find a connection-failure ``OperationalError`` anywhere in the cause chain.

    pandas wraps query-time driver errors in ``DatabaseError``, so the
    ``OperationalError`` may be several ``__cause__`` links deep.
    """
    seen: set[int] = set()
    cause = ex.__cause__
    while cause is not None and id(cause) not in seen:
        seen.add(id(cause))
        if isinstance(cause, OperationalError) and _is_connection_failure(cause):
            return cause
        cause = cause.__cause__
    return None


# Cache lifetime for search-filtered column values, in seconds.
SEARCH_CACHE_TIMEOUT = 60


class _HttpError(Exception):
    """Carry an HTTP status and response payload out of the resolve helper."""

    def __init__(
        self, status: int, message: str, *, error: dict[str, Any] | None = None
    ) -> None:
        super().__init__(message)
        self.status: int = status
        self.payload: dict[str, Any] = {"message": message}
        if error is not None:
            self.payload["errors"] = [error]


def _column_values_cache_key(
    datasource: BaseDatasource | SemanticView, query: dict[str, Any]
) -> str:
    """Bind a value query to its producer guarantee and existing security scope."""
    material: dict[str, Any] = dict(query)
    if isinstance(datasource, SemanticView):
        material["metadata_version"] = datasource.metadata_generation
        discriminator: tuple[str, str] | None = datasource.result_cache_discriminator
        if discriminator is not None:
            material["semantic_result_version"] = discriminator
        # Semantic views have no database, so the per-user key below never
        # applies to them; partition with the same rule as the chart result
        # cache so the two caches cannot drift apart.
        if (partition := user_cache_partition()) is not None:
            material["semantic_user"] = partition
    elif isinstance(datasource, (SqlaTable, Query)) and datasource.database:
        # Honor optional impersonation/user partitions as well as the
        # mandatory OAuth connection identity partition below.
        add_impersonation_cache_key_if_needed(datasource.database, material)
        if (
            datasource.database.impersonate_user
            and datasource.database.is_oauth2_enabled()
        ):
            # Only impersonating connections pass the caller's OAuth token to
            # the engine. Keep that identity partition even with per-user caching off.
            material["oauth_user_id"] = getattr(getattr(g, "user", None), "id", None)
        engine_spec = datasource.database.db_engine_spec
        if engine_spec.has_fetch_memory_cap():
            material["fetch_memory_cap"] = engine_spec.get_fetch_memory_cap()
    material.update(
        uid=datasource.uid,
        rls=security_manager.get_rls_cache_key(datasource),
        changed_on=str(getattr(datasource, "changed_on", "")),
    )
    # The canonical RLS key contains raw clauses, not their rendered values.
    if isinstance(datasource, SqlaTable) and (
        rendered_rls := datasource.get_rendered_rls_cache_key()
    ):
        material["rendered_rls"] = rendered_rls
    # Executing a virtual dataset (or a SQL Lab query) also injects the RLS of
    # the tables its SQL reads, which ``get_rls_cache_key`` does not cover.
    # Only added when non-empty, so keys without inner rules keep their bytes.
    if isinstance(datasource, (SqlaTable, Query)) and (
        inner_rls := datasource.get_inner_rls_cache_key()
    ):
        material["inner_rls"] = inner_rls
    # The value query embeds the fetch values predicate, and a sub-query in it
    # carries the row filters of the tables it reads. Collected the way the
    # chart cache key collects them for a query that applies the predicate,
    # rendering the predicate with the template processor the value query uses.
    # Only added when non-empty, so other keys keep their bytes.
    if (
        isinstance(datasource, SqlaTable)
        and datasource.fetch_values_predicate
        and (
            predicate_rls := datasource._get_query_rls_cache_keys(  # pylint: disable=protected-access
                {"apply_fetch_values_predicate": True},
                template_processor=datasource.get_template_processor(),
            )
        )
    ):
        material["predicate_rls"] = predicate_rls
    return "col_values:" + hash_from_dict(material)


def _datasource_cache_timeout(datasource: Any) -> int:
    """The data cache timeout for a datasource, where 0 means never expire."""
    # A SQL Lab query has no timeout setting; its ``cache_timeout`` is a fixed
    # 0, so it falls back to the default rather than never expiring.
    if isinstance(datasource, Query):
        return default_data_cache_timeout(app.config)[0]
    return effective_cache_timeout(None, datasource, app.config)[0]


def get_cached_column_values(
    datasource: BaseDatasource | SemanticView,
    *,
    column_name: str,
    limit: int,
    denormalize_column: bool,
    array_elements: bool = False,
    search: str | None = None,
    selection_version: str | None = None,
    force: bool = False,
    time_window: TimeWindow | None = None,
) -> tuple[list[Any], bool]:
    """Return a column's distinct values through the shared ``data_cache`` entry.

    Used by the column-values endpoint and by callers that read the same
    values (e.g. the MCP filter validation), so they share cache entries and
    a heavy virtual dataset's DISTINCT query runs once per key, not once per
    caller (#39342).

    Callers must have authorized the datasource (``raise_for_access``) first:
    the key partitions entries by effective RLS (the datasource's own rules and
    those of the tables its SQL reads), by OAuth2 caller identity when impersonation
    is enabled, and, when per-user caching is enabled (``CACHE_QUERY_BY_USER``,
    ``CACHE_IMPERSONATION`` with impersonation, or the database's
    ``per_user_caching``), by user. None of these partitions is an access check;
    authorization still happens before any lookup. ``search`` must already be
    stripped, with ``None`` for "no search", so equal queries produce equal keys.

    Returns ``(values, cache_hit)``. ``force`` skips the read and refreshes
    the entry. ``time_window`` (column, start, end) bounds the values by time,
    see ``column_values_window``; it is part of the key only when set.
    """
    calendar: dict[str, tuple[str, str]] = {}
    cacheable: bool = True
    if isinstance(datasource, SemanticView):
        member: Dimension | None = dimensions_by_name(
            datasource._unique_dimensions
        ).get(column_name)
        if member and isinstance(member.ungrained_filter, Grain):
            grain: Grain | None = select_dimension(
                member, member.ungrained_filter
            ).grain
            if grain and grain.kind == "calendar":
                if grain.definition:
                    calendar["calendar"] = (grain.representation, grain.definition)
                else:
                    cacheable = False
    cache_key: str = _column_values_cache_key(
        datasource,
        {
            **calendar,
            **(
                {"semantic_selection_version": selection_version}
                if selection_version is not None
                else {}
            ),
            "col": column_name,
            "limit": limit,
            "denorm": denormalize_column,
            "elements": array_elements,
            "q": search,
            **(
                {
                    "time_window": [
                        time_window[0],
                        time_window[1].isoformat(),
                        time_window[2].isoformat(),
                    ]
                }
                if time_window is not None
                else {}
            ),
        },
    )
    timeout: int = (
        _datasource_cache_timeout(datasource) if cacheable else CACHE_DISABLED_TIMEOUT
    )
    cached: list[Any] | None
    if (
        timeout != CACHE_DISABLED_TIMEOUT
        and not force
        and (cached := cache_manager.data_cache.get(cache_key)) is not None
    ):
        logger.debug(
            "column-values cache HIT: uid=%s col=%s", datasource.uid, column_name
        )
        return cached, True
    payload: list[Any] = datasource.values_for_column(
        column_name=column_name,
        limit=limit,
        denormalize_column=denormalize_column,
        array_elements=array_elements,
        search=search,
        time_window=time_window,
    )

    # Warn before caching very large payloads (high-cardinality columns)
    # so operators can spot cache-memory pressure before Redis OOMs.
    # Threshold is operator-tunable; defaults to 100k rows.
    warn_threshold: int = app.config.get("FILTER_VALUES_CACHE_WARN_THRESHOLD", 100_000)
    payload_size: int
    if (payload_size := len(payload)) > warn_threshold:
        logger.warning(
            "column-values payload exceeds cache-warn threshold: "
            "uid=%s col=%s rows=%d threshold=%d",
            datasource.uid,
            column_name,
            payload_size,
            warn_threshold,
        )

    # Bound each distinct search term's lifetime instead of retaining one
    # entry per keystroke for the full default timeout.
    # A timeout of 0 means "never expire", so it is bounded too.
    if search:
        timeout = (
            SEARCH_CACHE_TIMEOUT if timeout == 0 else min(timeout, SEARCH_CACHE_TIMEOUT)
        )
    if timeout != CACHE_DISABLED_TIMEOUT:
        cache_manager.data_cache.set(cache_key, payload, timeout=timeout)
    logger.debug("column-values cache MISS: uid=%s col=%s", datasource.uid, column_name)
    return payload, False


class DatasourceRestApi(BaseSupersetApi):
    allow_browser_login = True
    class_permission_name = "Datasource"
    method_permission_name = {
        "combined_list": "read",
        # Both new routes share can_query. Notably `datasource_info` is NOT
        # named `get`: PUBLIC_ROLE_PERMISSIONS already grants
        # ("can_get", "Datasource") for chart rendering, so a method named
        # `get` would expose datasource metadata to unauthenticated users
        # wherever PUBLIC_ROLE_LIKE = "Public".
        "query": "query",
        "datasource_info": "query",
    }
    resource_name = "datasource"
    openapi_spec_tag = "Datasources"
    openapi_spec_component_schemas = (DatasourceQuerySchema,)

    @expose(
        "/<datasource_type>/<int:datasource_id>/column/<column_name>/values/",
        methods=("GET",),
    )
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: (
            f"{self.__class__.__name__}.get_column_values"
        ),
        log_to_statsd=False,
    )
    def get_column_values(
        self, datasource_type: str, datasource_id: int, column_name: str
    ) -> FlaskResponse:
        """Get possible values for a datasource column.
        ---
        get:
          summary: Get possible values for a datasource column
          parameters:
          - in: path
            schema:
              type: string
            name: datasource_type
            description: The type of datasource
          - in: path
            schema:
              type: integer
            name: datasource_id
            description: The id of the datasource
          - in: path
            schema:
              type: string
            name: column_name
            description: The name of the column to get values for
          - in: query
            schema:
              type: string
            name: q
            description: >-
              Optional substring search for SQL dataset columns and text semantic
              dimensions. Semantic non-text dimensions return the bounded page
              without server-side search. Case sensitivity follows the datasource
              or semantic provider.
          - in: query
            schema:
              type: string
            name: semantic_selection_version
            description: >-
              Identity version from the saved or explicitly initialized field
              selections. Required for versioned semantic views; never infer it
              from current datasource metadata for legacy selections.
          responses:
            200:
              description: A List of distinct values for the column
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      suggestions_status:
                        type: string
                        enum: [unavailable_versioned_view]
                        description: >-
                          Selection provenance is missing or stale for this
                          versioned semantic view; reselect fields or enter
                          values manually.
                      result:
                        type: array
                        items:
                          oneOf:
                            - type: string
                            - type: integer
                            - type: number
                            - type: boolean
                            - type: object
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            404:
              $ref: '#/components/responses/404'
            500:
              description: >-
                Unexpected error, or the analytics database refused or dropped
                the connection (the response then carries a typed `errors`
                list). Deliberately not 502/503/504, which SupersetClient
                retries.
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      message:
                        type: string
                      errors:
                        type: array
                        items:
                          type: object
        """
        try:
            datasource = DatasourceDAO.get_datasource(
                DatasourceType(datasource_type), datasource_id
            )
            datasource.raise_for_access()
        except ValueError:
            return self.response(
                400, message=f"Invalid datasource type: {datasource_type}"
            )
        except DatasourceTypeNotSupportedError as ex:
            return self.response(400, message=ex.message)
        except (DatasourceNotFound, SemanticLayersDisabledError) as ex:
            return self.response(404, message=ex.message)
        except SupersetSecurityException as ex:
            return self.response(403, message=ex.message)

        try:
            return self._column_values_response(
                datasource, datasource_type, column_name
            )
        except SupersetSecurityException as ex:
            return self.response(403, message=ex.message, errors=[ex.to_dict()])
        except SupersetGenericDBErrorException as ex:
            database = getattr(datasource, "database", None)
            if database is not None and (cause := _connection_failure_cause(ex)):
                return self._database_unavailable_response(
                    datasource, database, column_name, cause
                )
            logger.warning(
                "column-values: query failed: uid=%s col=%s",
                datasource.uid,
                column_name,
                exc_info=True,
            )
            # The engine error can quote the compiled query (virtual dataset
            # SQL, fetch-values predicate, RLS clauses), so serialize the
            # guest-sanitized error.
            errors = sanitize_superset_errors([ex.error])
            return self.response(
                400,
                message=errors[0].message,
                errors=[error.to_dict() for error in errors],
            )

    def _database_unavailable_response(
        self,
        datasource: BaseDatasource,
        database: Any,
        column_name: str,
        ex: OperationalError,
    ) -> FlaskResponse:
        """Typed, guest-sanitized 500 for a refused/dropped DB connection."""
        logger.warning(
            "column-values: database unavailable: uid=%s col=%s",
            datasource.uid,
            column_name,
            exc_info=True,
        )
        errors = database.db_engine_spec.extract_errors(
            ex, database_name=database.database_name
        )
        # The engine error can quote the compiled query (virtual dataset
        # SQL / WHERE), so serialize the guest-sanitized list.
        errors = sanitize_superset_errors(errors)
        return self.response(
            500,
            message=errors[0].message,
            errors=[error.to_dict() for error in errors],
        )

    def _column_values_response(
        self, datasource: BaseDatasource, datasource_type: str, column_name: str
    ) -> FlaskResponse:
        """Return suggestions for an authorized datasource, gating before cache."""
        # A saved display title may equal a different member's stable ID.
        # Check the caller's selection version before cache access or value
        # retrieval. The marker is the caller's assertion, not proof of
        # provenance: anyone can copy it from datasource metadata. It only
        # prevents stale-title collisions; authorization is enforced above.
        selection_version: str | None = None
        if datasource_type == DatasourceType.SEMANTIC_VIEW.value:
            selection_version = cast(
                SemanticView, datasource
            ).implementation.selection_identity_version
            if (
                selection_version is not None
                and request.args.get("semantic_selection_version") != selection_version
            ):
                return self.response(
                    200,
                    result=[],
                    suggestions_status="unavailable_versioned_view",
                )

        row_limit: int = apply_max_row_limit(app.config["FILTER_SELECT_ROW_LIMIT"])
        denormalize_column: bool = not datasource.normalize_columns
        # Element-level operators (Contains any / Contains all) request the
        # distinct array *elements* rather than distinct whole arrays.
        array_elements: bool = parse_boolean_string(request.args.get("array_elements"))
        # Server-side search. Without it the client can only match against the
        # bounded first page, so a value beyond ``FILTER_SELECT_ROW_LIMIT`` is
        # unfindable on a high-cardinality column.
        search: str | None = (request.args.get("q") or "").strip() or None

        # Cache distinct column-value results so a dashboard with many filters
        # backed by the same (often heavy) virtual dataset doesn't re-execute
        # the wrapping query per filter (#39342).
        #
        # Key fields:
        # - ``rls`` — raw own-RLS clauses and grouping from the canonical
        #   helper; ``rendered_rls`` adds the effective own predicates when
        #   supported cache-varying macros occur. ``inner_rls`` binds injected
        #   predicates to the tables read inside virtual/SQL Lab SQL.
        #   Equal RLS scopes can share an entry without a blanket user-id key.
        # - ``changed_on`` — auto-busts cached entries when the dataset's
        #   underlying SQL is edited.
        # - ``uid`` / ``col`` / ``limit`` / ``denorm`` — basic query-shape
        #   isolation so different inputs never collide.
        # - ``semantic_result_version`` — opt-in producer guarantee, omitted
        #   for SDK-default providers to preserve their legacy key bytes.
        force: bool = parse_boolean_string(request.args.get("force"))
        try:
            time_window = column_values_window(datasource)
        except (TimeRangeLimitError, TimeRangeLimitsUnavailableError) as ex:
            return self.response(
                ex.status,
                errors=[
                    dataclasses.asdict(error)
                    for error in sanitize_superset_errors([ex.error])
                ],
            )
        try:
            payload, cache_hit = get_cached_column_values(
                datasource,
                column_name=column_name,
                limit=row_limit,
                denormalize_column=denormalize_column,
                array_elements=array_elements,
                search=search,
                selection_version=selection_version,
                force=force,
                time_window=time_window,
            )
        except (SemanticLayerQueryRejectedError, SemanticLayerExecutionError) as ex:
            return self.response(ex.status, message=ex.message)
        except QueryObjectValidationError as ex:
            # Validation errors can quote dataset SQL; embedded guests get the
            # same generic text as the chart-data API.
            return self.response(400, message=sanitize_error_message(str(ex)))
        except KeyError:
            return self.response(
                400, message=f"Column name {column_name} does not exist"
            )
        except NotImplementedError:
            return self.response(
                400,
                message=(
                    "Unable to get column values for "
                    f"datasource type: {datasource_type}"
                ),
            )
        except OperationalError as ex:
            # The analytics database refused or dropped the connection (e.g.
            # MySQL 1040 "Too many connections"). That is the customer
            # database's condition, not a Superset bug: answer with a typed
            # error and a warning instead of an unhandled 500 + ERROR. Query
            # level failures (bad virtual dataset SQL, statement timeouts) are
            # not connection failures and keep propagating.
            #
            # This deliberately stays a 500 rather than 502/503/504:
            # SupersetClient retries those three times by default, which would
            # hit an already saturated database repeatedly.
            database = getattr(datasource, "database", None)
            if database is None or not _is_connection_failure(ex):
                raise
            return self._database_unavailable_response(
                datasource, database, column_name, ex
            )

        response: Response = self.response(200, result=payload, limit=row_limit)
        response.headers["X-Cache-Status"] = "HIT" if cache_hit else "MISS"
        return response

    @expose(
        "/<datasource_type>/<int:datasource_id>/validate_expression/",
        methods=("POST",),
    )
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: (
            f"{self.__class__.__name__}.validate_expression"
        ),
        log_to_statsd=False,
    )
    def validate_expression(
        self, datasource_type: str, datasource_id: int
    ) -> FlaskResponse:
        """Validate a SQL expression against a datasource.
        ---
        post:
          summary: Validate a SQL expression against a datasource
          parameters:
          - in: path
            schema:
              type: string
            name: datasource_type
            description: The type of datasource
          - in: path
            schema:
              type: integer
            name: datasource_id
            description: The id of the datasource
          requestBody:
            required: true
            content:
              application/json:
                schema:
                  type: object
                  properties:
                    expression:
                      type: string
                      description: The SQL expression to validate
                    expression_type:
                      type: string
                      enum: [column, metric, where, having]
                      description: The type of SQL expression
                      default: where
                    clause:
                      type: string
                      enum: [WHERE, HAVING]
                      description: SQL clause type for filter expressions
                  required:
                    - expression
          responses:
            200:
              description: Validation result
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        type: array
                        description: Empty array for success, errors for failure
                        items:
                          type: object
                          properties:
                            message:
                              type: string
                            line_number:
                              type: integer
                            start_column:
                              type: integer
                            end_column:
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
        try:
            # Get datasource
            datasource = self._get_datasource_for_validation(
                datasource_type, datasource_id
            )

            # Parse and validate request
            expression, expression_type_enum = self._parse_validation_request()

            # Perform validation
            result = datasource.validate_expression(
                expression=expression,
                expression_type=expression_type_enum,
            )

            # Convert our format to match frontend expectations
            if result["valid"]:
                return self.response(200, result=[])
            else:
                return self.response(200, result=result["errors"])

        except ValueError as ex:
            return self.response(400, message=str(ex))
        except DatasourceTypeNotSupportedError as ex:
            return self.response(400, message=ex.message)
        except (DatasourceNotFound, SemanticLayersDisabledError) as ex:
            return self.response(404, message=ex.message)
        except SupersetSecurityException as ex:
            return self.response(403, message=ex.message)
        except NotImplementedError:
            return self.response(
                400,
                message=(
                    "Unable to validate expression for "
                    f"datasource type: {datasource_type}"
                ),
            )
        except Exception as ex:
            return self.response(500, message=f"Error validating expression: {str(ex)}")

    def _get_datasource_for_validation(
        self, datasource_type: str, datasource_id: int
    ) -> BaseDatasource:
        """Get datasource for validation endpoint. Raises exceptions on error."""
        try:
            datasource = DatasourceDAO.get_datasource(
                DatasourceType(datasource_type), datasource_id
            )
            datasource.raise_for_access()
            return datasource
        except ValueError:
            raise ValueError(f"Invalid datasource type: {datasource_type}") from None
        # Let other exceptions propagate as-is

    def _parse_validation_request(self) -> tuple[str, SqlExpressionType]:
        """Parse and validate request data. Raises ValueError on error."""
        request_data = request.json or {}
        expression = request_data.get("expression")
        expression_type = request_data.get("expression_type", "where")

        if not expression:
            raise ValueError("Expression is required")

        # Convert string expression_type to SqlExpressionType enum
        expression_type_enum = self._convert_expression_type_for_validation(
            expression_type
        )

        return expression, expression_type_enum

    def _convert_expression_type_for_validation(
        self, expression_type: str
    ) -> SqlExpressionType:
        """Convert expression type to enum. Raises ValueError on error."""
        try:
            return SqlExpressionType(expression_type)
        except ValueError:
            raise ValueError(
                f"Invalid expression type: {expression_type}. "
                f"Valid types are: column, metric, where, having"
            ) from None

    @expose(
        "/<datasource_type>/<int:datasource_id>/compatible",
        methods=("POST",),
    )
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.compatible",
        log_to_statsd=False,
    )
    def compatible(self, datasource_type: str, datasource_id: int) -> FlaskResponse:
        """Return compatible members, refusing unknown selected names with a 400.

        Non-string entries in selection lists do not select datasource members.
        ---
        post:
          summary: Get compatible metrics and dimensions
          parameters:
          - in: path
            schema:
              type: string
            name: datasource_type
          - in: path
            schema:
              type: integer
            name: datasource_id
          requestBody:
            required: true
            content:
              application/json:
                schema:
                  type: object
                  properties:
                    selected_metrics:
                      type: array
                      items:
                        type: string
                    selected_dimensions:
                      type: array
                      items:
                        type: string
                    dimension_grains:
                      type: object
                      description: >-
                        Selected dimensions mapped to grain_options IDs;
                        null explicitly requests native values.
                      additionalProperties:
                        type: string
                        nullable: true
          responses:
            200:
              description: Compatible metrics and dimensions
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        type: object
                        properties:
                          compatible_metrics:
                            type: array
                            items:
                              type: string
                          compatible_dimensions:
                            type: array
                            items:
                              type: string
                          dimension_support:
                            type: object
                            description: >-
                              Per-dimension supported grains and omission defaults.
                            additionalProperties:
                              type: object
                          compatibility_evidence:
                            type: object
                            description: >-
                              Optional finite authority for member suggestions.
                              Absent for legacy providers. Unknown or expired
                              evidence must not disable member choices.
                            properties:
                              format_version:
                                type: integer
                              quality:
                                type: string
                                enum: [known, partial, unknown]
                              metadata_generation:
                                type: string
                              valid_for_ms:
                                type: integer
                                minimum: 0
            422:
              description: >-
                Saved semantic configuration needs field re-selection;
                includes error_type and recovery identifiers.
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
            datasource = DatasourceDAO.get_datasource(
                DatasourceType(datasource_type), datasource_id
            )
            datasource.raise_for_access()
        except ValueError:
            return self.response(
                400, message=f"Invalid datasource type: {datasource_type}"
            )
        except DatasourceTypeNotSupportedError as ex:
            return self.response(400, message=ex.message)
        except (DatasourceNotFound, SemanticLayersDisabledError) as ex:
            return self.response(404, message=ex.message)
        except SupersetSecurityException as ex:
            return self.response(403, message=ex.message)

        body: Any = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            return self.response(400, message="The request body must be an object")
        raw_metrics: object = body.get("selected_metrics", [])
        raw_dimensions: object = body.get("selected_dimensions", [])
        if not isinstance(raw_metrics, list) or not isinstance(raw_dimensions, list):
            return self.response(
                400, message="selected_metrics and selected_dimensions must be lists"
            )

        dimension_grains: Any = body.get("dimension_grains", {})
        if not isinstance(dimension_grains, dict) or any(
            not isinstance(key, str)
            or (value is not None and not isinstance(value, str))
            for key, value in dimension_grains.items()
        ):
            return self.response(
                400, message="dimension_grains must map names to grains or null"
            )

        selected_metrics: list[str] = [
            name for name in raw_metrics if isinstance(name, str)
        ]
        selected_dimensions: list[str] = [
            name for name in raw_dimensions if isinstance(name, str)
        ]

        try:
            return self._compatible_result(
                datasource, selected_metrics, selected_dimensions, dimension_grains
            )
        except (SemanticLayerConfigurationError, SemanticViewConfigurationError):
            return self.response(
                422,
                message=configuration_recovery_message(),
                error_type="SemanticViewConfigurationError",
                recovery={
                    "id": datasource.id,
                    "name": datasource.name,
                    "semantic_layer_uuid": str(datasource.semantic_layer_uuid),
                }
                if isinstance(datasource, SemanticView)
                else None,
            )
        except QueryObjectValidationError as ex:
            message: str = (
                str(ex)
                if isinstance(ex, (GrainSelectionError, AmbiguousDimensionError))
                else "Unable to validate compatibility."
            )
            return self.response(400, message=message)

    def _compatible_result(  # noqa: C901
        self,
        datasource: BaseDatasource | SemanticView,
        selected_metrics: list[str],
        selected_dimensions: list[str],
        dimension_grains: dict[str, str | None],
    ) -> FlaskResponse:
        """Validate the live selection before serving or storing compatibility."""
        # Check names before the result cache: live datasource members can change
        # without invalidating a previously cached compatibility result.
        selection_errors: list[str] = []
        if selected_metrics:
            selection_errors.extend(
                validate_names(
                    selected_metrics,
                    {metric.metric_name for metric in datasource.metrics},
                    "metric",
                )
            )
        if selected_dimensions:
            try:
                selection_errors.extend(
                    validate_names(
                        selected_dimensions,
                        {dimension.column_name for dimension in datasource.columns},
                        "dimension",
                    )
                )
            except AmbiguousDimensionError as ex:
                return self.response(400, message=str(ex))
        if selection_errors:
            return self.response(400, message="; ".join(selection_errors))

        try:
            datasource_uid: str = datasource.uid
            metadata_version: str | None = (
                datasource.metadata_generation
                if isinstance(datasource, SemanticView)
                else None
            )
        except SupersetSecurityException as ex:
            return self.response(403, message=ex.message, errors=[ex.to_dict()])

        # Validate grains against the same advisory selection the lookup uses,
        # so an unpinned REJECT field beside a pinned one is skipped, not refused.
        advisory: list[str] | None = None
        if isinstance(datasource, SemanticView) and dimension_grains:
            advisory = datasource.advisory_dimension_names(
                selected_dimensions, dimension_grains
            )
            datasource._compat_selection(selected_metrics, advisory, dimension_grains)

        # Build a stable cache key from the datasource identity and the
        # (sorted) selection so that order differences don't cause cache misses.
        semantic: bool = isinstance(datasource, SemanticView)
        catalog: dict[str, Dimension] = (
            dimensions_by_name(datasource._unique_dimensions)
            if isinstance(datasource, SemanticView)
            else {}
        )
        cache_key: str = (
            "compatible:v5:" if semantic else "compatible:v4:"
        ) + hash_from_dict(
            {
                "uid": datasource_uid,
                "changed_on": str(getattr(datasource, "changed_on", "")),
                "metadata_version": metadata_version,
                "m": sorted(selected_metrics),
                "d": sorted(selected_dimensions),
                "grains": dimension_grains,
                **(
                    {
                        "catalog": {
                            name: dimension_support(catalog[name])
                            for name in sorted(catalog)
                        }
                    }
                    if semantic
                    else {}
                ),
            }
        )

        timeout: int = _datasource_cache_timeout(datasource)
        evidence_started: float = time.monotonic()
        created_at: float = time.time()
        evidence: CompatibilityEvidence | None = (
            datasource.get_compatibility_evidence()
            if isinstance(datasource, SemanticView)
            else None
        )
        # An invalid opted-in capability cannot supply negative evidence.
        if evidence is not None and not isinstance(evidence, CompatibilityEvidence):
            evidence = CompatibilityEvidence("unknown", 0)
        cached: dict[str, Any] | None
        if (
            timeout != CACHE_DISABLED_TIMEOUT
            and (cached := cache_manager.data_cache.get(cache_key)) is not None
            and (not semantic or _valid_grain_projection(cached, catalog))
        ):
            if semantic:
                cached = {
                    key: value
                    for key, value in cached.items()
                    if key != "_grain_format"
                }
            if evidence is None and "compatibility_evidence" not in cached:
                return self.response(200, result=cached)
            if evidence is not None:
                cached_evidence: Any = cached.get("compatibility_evidence", {})
                cache_read_at: float = time.time()
                expires_at: Any = cached.get("_expires_at")
                cached_at: Any = cached.get("_created_at")
                if (
                    isinstance(cached_evidence, dict)
                    and cached_evidence.get("format_version") == 1
                    and cached_evidence.get("metadata_generation") == metadata_version
                    and evidence.quality in ("known", "partial")
                    # Exclusions proven under one quality are not reused under
                    # another, even within the same metadata generation.
                    and cached_evidence.get("quality") == evidence.quality
                    and type(expires_at) in (int, float)
                    and type(cached_at) in (int, float)
                    and math.isfinite(expires_at)
                    and math.isfinite(cached_at)
                    and cached_at <= cache_read_at < expires_at
                ):
                    remaining: int = min(
                        int((expires_at - cache_read_at) * 1000),
                        evidence.valid_for_ms
                        - int((time.monotonic() - evidence_started) * 1000),
                    )
                    if remaining > 0:
                        result_from_cache: dict[str, Any] = {
                            key: value
                            for key, value in cached.items()
                            if key not in ("_expires_at", "_created_at")
                        }
                        result_from_cache["compatibility_evidence"] = {
                            **cached_evidence,
                            "valid_for_ms": remaining,
                        }
                        return self.response(200, result=result_from_cache)

        try:
            result: dict[str, Any] = {}
            if isinstance(datasource, SemanticView):
                if advisory is None:
                    advisory = datasource.advisory_dimension_names(
                        selected_dimensions, dimension_grains
                    )
                # Unknown or already-spent evidence replaces the member lists
                # below, so the metrics lookup would be discarded. The dimension
                # lookup still runs because it feeds dimension_support.
                if (
                    evidence is None
                    or evidence.quality != "unknown"
                    and evidence.valid_for_ms > 0
                ):
                    result["compatible_metrics"] = datasource.get_compatible_metrics(
                        selected_metrics, advisory, dimension_grains
                    )
                support: dict[str, DimensionSupport] = {
                    dimension.name: dimension_support(
                        dimension, catalog.get(dimension.name)
                    )
                    for dimension in datasource.get_compatible_dimension_metadata(
                        selected_metrics, advisory, dimension_grains
                    )
                }
                result["compatible_dimensions"] = sorted(support)
                result["dimension_support"] = support
            else:
                result["compatible_metrics"] = datasource.get_compatible_metrics(
                    selected_metrics, selected_dimensions
                )
                result["compatible_dimensions"] = datasource.get_compatible_dimensions(
                    selected_metrics, selected_dimensions
                )
        except AmbiguousDimensionError as ex:
            return self.response(400, message=str(ex))
        except (SemanticLayerQueryRejectedError, SemanticLayerExecutionError) as ex:
            return self.response(ex.status, message=ex.message)

        if evidence is not None:
            valid_for_ms: int = max(
                0,
                evidence.valid_for_ms
                - int((time.monotonic() - evidence_started) * 1000),
            )
            quality: str = evidence.quality if valid_for_ms > 0 else "unknown"
            if quality == "unknown":
                valid_for_ms = 0
                # Member suggestions are advisory. Preserve the separate grain
                # declarations; unknown member evidence never grants a grain.
                result["compatible_metrics"] = sorted(
                    metric.metric_name for metric in datasource.metrics
                )
                result["compatible_dimensions"] = sorted(
                    column.column_name for column in datasource.columns
                )
            result["compatibility_evidence"] = {
                "format_version": 1,
                "quality": quality,
                "metadata_generation": metadata_version,
                "valid_for_ms": valid_for_ms,
            }
            if timeout != CACHE_DISABLED_TIMEOUT and valid_for_ms > 0:
                cache_manager.data_cache.set(
                    cache_key,
                    {
                        **result,
                        "_grain_format": 1,
                        "_created_at": created_at,
                        # The entry never outlives its TTL; bound before float math.
                        "_expires_at": created_at
                        + min(evidence.valid_for_ms, (timeout or ONE_YEAR) * 1000)
                        / 1000,
                    },
                    # 0 never expires, so the evidence is capped at a year.
                    timeout=min(timeout or ONE_YEAR, max(1, valid_for_ms // 1000)),
                )
        elif timeout != CACHE_DISABLED_TIMEOUT:
            cache_manager.data_cache.set(
                cache_key,
                {**result, "_grain_format": 1} if semantic else result,
                timeout=timeout,
            )

        return self.response(200, result=result)

    def _resolve_for_query(
        self, datasource_type: str, datasource_id: int, payload: dict[str, Any]
    ) -> ResolvedExplorable:
        """Resolve + authorize, translating DAO/security errors to HTTP."""
        try:
            return resolve_explorable(
                datasource_type,
                datasource_id,
                time_column=payload.get("time_column"),
                has_time_range=bool(payload.get("time_range")),
            )
        except DatasourceTypeNotSupportedError as ex:
            raise _HttpError(400, ex.message) from ex
        except (DatasourceNotFound, SemanticLayersDisabledError) as ex:
            raise _HttpError(404, ex.message) from ex
        except SupersetSecurityException as ex:
            if (
                ex.error.error_type
                == SupersetErrorType.SEMANTIC_EXECUTION_REFUSED_ERROR
            ):
                raise _HttpError(403, ex.message, error=ex.to_dict()) from ex
            raise _HttpError(403, ex.message) from ex
        except TabularQueryValidationError as ex:
            raise _HttpError(400, str(ex)) from ex

    @expose("/<datasource_type>/<int:datasource_id>/query", methods=("POST",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.query",
        log_to_statsd=False,
    )
    def query(self, datasource_type: str, datasource_id: int) -> FlaskResponse:
        """Query a datasource using metric and dimension names.
        ---
        post:
          summary: Query a datasource by its semantic definitions
          parameters:
          - in: path
            schema:
              type: string
            name: datasource_type
          - in: path
            schema:
              type: integer
            name: datasource_id
          requestBody:
            required: true
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/DatasourceQuerySchema'
          responses:
            200:
              description: Query result
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        type: array
                        items:
                          type: object
                application/vnd.apache.arrow.stream:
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
        """
        try:
            payload = DatasourceQuerySchema().load(request.json or {})
        except ValidationError as ex:
            return self.response_400(message=ex.messages)

        try:
            resolved = self._resolve_for_query(datasource_type, datasource_id, payload)
        except _HttpError as ex:
            return self.response(ex.status, **ex.payload)
        except ValueError:
            return self.response(
                400, message=f"Invalid datasource type: {datasource_type}"
            )

        if errors := validate_query_names(
            resolved.valid_metrics,
            resolved.valid_dimensions,
            metrics=payload["metrics"],
            dimensions=payload["dimensions"],
            filters=payload["filters"],
            order_names=[term["column"] for term in payload["order"]],
            metrics_full_list_hint=(
                f"GET /api/v1/datasource/{datasource_type}/{datasource_id}"
            ),
        ):
            return self.response_400(message="; ".join(errors))

        return self._execute_and_respond(resolved, payload)

    def _execute_and_respond(
        self, resolved: ResolvedExplorable, payload: dict[str, Any]
    ) -> FlaskResponse:
        """Run the query and render it in the requested result format."""
        database = getattr(resolved.explorable, "database", None)
        if (
            payload["offset"]
            and database
            and not database.db_engine_spec.supports_offset
        ):
            # get_sqla_query drops row_offset for these engines, so the request
            # would return the first page again under a 200.
            return self.response_400(
                message=(
                    f"{database.db_engine_spec.engine} does not support offset "
                    "pagination."
                )
            )

        grain_column = resolved.resolve_grain_column(
            payload["time_column"], payload["dimensions"]
        )
        if payload["time_grain"]:
            if not grain_column:
                # Silently dropping the grain would return unbucketed rows that
                # look correct, so refuse instead.
                return self.response_400(
                    message=(
                        "time_grain requires a temporal column. Set time_column, "
                        "include a datetime dimension, or provide time_range."
                    )
                )
            supported = {
                grain["duration"] for grain in resolved.explorable.get_time_grains()
            }
            if payload["time_grain"] not in supported:
                # Unsupported grains reach get_timestamp_expr, which raises
                # NotImplementedError rather than a validation error.
                return self.response_400(
                    message=(
                        f"Unsupported time_grain: '{payload['time_grain']}'. "
                        f"Supported: {', '.join(sorted(g for g in supported if g))}."
                    )
                )

        try:
            query_dict = self._build_query_dict(resolved, payload, grain_column)
        except ValidationError as ex:
            return self.response_400(message=ex.messages)
        except ValueError as ex:
            return self.response_400(message=str(ex))

        return self._run(resolved, payload, query_dict)

    @staticmethod
    def _build_query_dict(
        resolved: ResolvedExplorable, payload: dict[str, Any], grain_column: str | None
    ) -> dict[str, Any]:
        return build_query_dict(
            time_column=resolved.time_column,
            metrics=payload["metrics"],
            dimensions=payload["dimensions"],
            filters=payload["filters"],
            time_range=payload["time_range"],
            time_grain=payload["time_grain"],
            grain_column=grain_column,
            semantic_selection_version=payload.get("semantic_selection_version"),
            rewrite_one_sided_time_range=(
                resolved.explorable.type == DatasourceType.SEMANTIC_VIEW.value
            ),
            limit=payload["limit"],
            offset=payload["offset"],
            order=[(term["column"], term["descending"]) for term in payload["order"]],
            # No wire field for this; follow the leading term's direction.
            order_desc=(
                payload["order"][0]["descending"] if payload["order"] else True
            ),
        )

    def _run(
        self,
        resolved: ResolvedExplorable,
        payload: dict[str, Any],
        query_dict: dict[str, Any],
    ) -> FlaskResponse:
        result_format = payload["result_format"]

        try:
            result = execute_tabular_query(
                int(resolved.explorable.id),
                str(resolved.explorable.type),
                query_dict,
                result_format=result_format,
                use_cache=payload["use_cache"],
                force=payload["force"],
                cache_timeout=payload["cache_timeout"],
                time_range=payload.get("time_range"),
            )
        except SupersetSecurityException as ex:
            return self.response(403, message=ex.message)
        except (TimeRangeLimitError, TimeRangeLimitsUnavailableError) as ex:
            return self.response(
                ex.status,
                errors=[
                    dataclasses.asdict(error)
                    for error in sanitize_superset_errors([ex.error])
                ],
            )
        except (ValueError, QueryObjectValidationError) as ex:
            return self.response_400(message=str(ex))
        except CommandException as ex:
            return self.response_400(message=ex.message or str(ex))

        queries = result.get("queries") or []
        if result_format == ChartDataResultFormat.ARROW:
            if len(queries) != 1:
                return self.response_400(
                    message="Arrow result format supports exactly one query."
                )
            return Response(
                queries[0]["data"],
                mimetype="application/vnd.apache.arrow.stream",
            )
        # The JSON payload carries the generated SQL under ``query``. Apply the
        # same redaction as ``/api/v1/chart/data``: the SQL is returned only to
        # principals with "can view query on Dashboard".
        redact_sensitive_query_fields(queries)
        response = make_response(
            json.dumps(
                {"result": queries},
                default=json.json_int_dttm_ser,
                ignore_nan=True,
            ),
            200,
        )
        response.headers["Content-Type"] = "application/json; charset=utf-8"
        return response

    @expose("/<datasource_type>/<int:datasource_id>", methods=("GET",))
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: (
            f"{self.__class__.__name__}.datasource_info"
        ),
        log_to_statsd=False,
    )
    def datasource_info(
        self, datasource_type: str, datasource_id: int
    ) -> FlaskResponse:
        """Get datasource metadata and query capabilities.
        ---
        get:
          summary: Get datasource metadata and capabilities
          parameters:
          - in: path
            schema:
              type: string
            name: datasource_type
          - in: path
            schema:
              type: integer
            name: datasource_id
          responses:
            200:
              description: Datasource metadata plus a capabilities block
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        type: object
                        properties:
                          capabilities:
                            type: object
                            properties:
                              operations:
                                type: array
                                description: >-
                                  Optional declared host operations, not access
                                  grants. Absent preserves legacy behavior;
                                  an empty array declares no operations.
                                  Clients must ignore unrecognized values.
                                items:
                                  type: string
                                  enum:
                                    - RAW_ROWS
                                    - ADHOC_METRICS
                                    - ROW_SAMPLE
                                    - FILTERED_ROWS
                                    - SQL_HANDOFF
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
            resolved = self._resolve_for_query(datasource_type, datasource_id, {})
        except _HttpError as ex:
            return self.response(ex.status, **ex.payload)
        except ValueError:
            return self.response(
                400, message=f"Invalid datasource type: {datasource_type}"
            )

        try:
            datasource = resolved.explorable
            is_semantic_view = (
                DatasourceType(datasource_type) == DatasourceType.SEMANTIC_VIEW
            )
            supported_operators = (
                SUPPORTED_FILTER_OPERATORS
                if is_semantic_view
                else {op.value for op in FilterOperator}
            )
            result: dict[str, Any] = dict(datasource.data)
            declaration: ExplorableCapabilities | None = declared_capabilities(
                datasource
            )
            features: list[str] = (
                sorted(declaration.features)
                if declaration is not None and declaration.features is not None
                else sorted(
                    supported_view_feature_names(
                        getattr(
                            getattr(datasource, "implementation", None),
                            "features",
                            None,
                        )
                    )
                )
            )
            capabilities: dict[str, Any] = {
                "is_rls_supported": datasource.is_rls_supported,
                "query_language": datasource.query_language,
                "supports_samples": getattr(datasource, "supports_samples", True),
                "supports_drill_to_detail": getattr(
                    datasource, "supports_drill_to_detail", True
                ),
                # Datasets accept ad-hoc metrics; semantic views reject them in the
                # mapper, since the provider owns metric definitions.
                "supports_adhoc_metrics": not is_semantic_view,
                "time_grains": datasource.get_time_grains(),
                "supported_operators": sorted(supported_operators),
                "features": features,
            }
            if declaration is not None:
                capabilities["operations"] = declaration.names
                project_operation_flags(capabilities, declaration)
                project_operation_flags(result, declaration)
                if declaration.supported_operators is not None:
                    capabilities["supported_operators"] = sorted(
                        declaration.supported_operators
                    )
            result["capabilities"] = capabilities
            return self.response(200, result=result)
        except SupersetSecurityException as ex:
            return self.response(403, message=ex.message)
        except (ValueError, SupersetException) as ex:
            return self.response_400(message=str(ex))

    @expose("/", methods=("GET",))
    @protect_read("Dataset", "SemanticView")
    @safe
    @statsd_metrics
    @rison(get_list_schema)
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.combined_list",
        log_to_statsd=False,
    )
    def combined_list(self, **kwargs: Any) -> FlaskResponse:
        """List datasets and semantic views combined.
        ---
        get:
          summary: List datasets and semantic views combined
          parameters:
          - in: query
            name: q
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/get_list_schema'
          responses:
            200:
              description: Combined list of datasets and semantic views
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            500:
              $ref: '#/components/responses/500'
        """
        can_read_datasets = security_manager.can_access("can_read", "Dataset")
        can_read_sv = is_feature_enabled(
            "SEMANTIC_LAYERS"
        ) and security_manager.can_access("can_read", "SemanticView")

        if not can_read_datasets and not can_read_sv:
            return self.response(403, message="Access denied")

        try:
            result = GetCombinedDatasourceListCommand(
                args=kwargs.get("rison", {}),
                can_read_datasets=can_read_datasets,
                can_read_semantic_views=can_read_sv,
            ).run()
        except ValueError as ex:
            return self.response(400, message=str(ex))

        return self.response(200, **result)
