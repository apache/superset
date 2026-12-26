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

import contextlib
import logging
import re
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any, Callable, TYPE_CHECKING

from flask import (
    current_app as app,
    has_request_context,
    make_response,
    request,
    Response,
)
from flask_appbuilder.api import expose, protect
from flask_babel import gettext as _
from flask_caching.backends import NullCache
from marshmallow import Schema, ValidationError
from sqlalchemy.exc import DBAPIError, OperationalError
from werkzeug.utils import secure_filename

from superset import is_feature_enabled, security_manager
from superset.charts.api import ChartRestApi
from superset.charts.client_processing import apply_client_processing
from superset.charts.data.dashboard_filter_context import (
    apply_dashboard_filter_context,
    DashboardFilterContext,
    get_dashboard_filter_context,
)
from superset.charts.data.form_data import (
    set_form_data,
    set_query_context_form_data,
)
from superset.charts.data.tree_export import (
    apply_tree_export,
    is_tree_export,
    resolve_tree_export_parents,
    tree_export_uses_streaming,
)
from superset.charts.schemas import ChartDataQueryContextSchema, ChartDataStopSchema
from superset.commands.chart.data.get_data_command import ChartDataCommand
from superset.commands.chart.data.streaming_export_command import (
    StreamingCSVExportCommand,
)
from superset.commands.chart.exceptions import (
    ChartDataCacheLoadError,
    ChartDataQueryFailedError,
)
from superset.commands.streaming_export.base import encode_csv_stream
from superset.commands.tasks.exceptions import TaskCreateFailedError
from superset.common.chart_data import ChartDataResultFormat, ChartDataResultType
from superset.common.chart_data_timing import (
    cache_age_seconds,
    ChartDataExecutionResult,
    datasource_engine,
    to_ms,
)
from superset.common.query_context_factory import QueryContextFactory
from superset.common.query_serialization import serialize_query
from superset.connectors.sqla.models import BaseDatasource
from superset.constants import CACHE_DISABLED_TIMEOUT, SemanticCacheStatus
from superset.daos.chart import ChartDAO
from superset.daos.exceptions import DatasourceNotFound
from superset.data_export.enqueue import (
    enqueue_full_export,
    EnqueueRefusal,
    FEATURE_FLAG as FULL_EXPORT_FEATURE_FLAG,
    KIND_CHART,
)
from superset.data_export.schemas import (
    ChartFullExportPostSchema,
    FullExportQueuedResponseSchema,
)
from superset.databases.error_provenance import is_database_engine_error
from superset.errors import SupersetErrorType
from superset.exceptions import (
    QueryObjectValidationError,
    SemanticViewGuestRLSUnsupportedError,
    SupersetSecurityException,
)
from superset.extensions import cache_manager, db, event_logger
from superset.models.sql_lab import Query
from superset.semantic_layers.access import (
    CHART_VIEW_UNAVAILABLE_MESSAGE,
    SemanticLayersDisabledError,
)
from superset.semantic_layers.chart_types import pin_saved_chart_type
from superset.semantic_layers.exceptions import SemanticLayerQueryRejectedError
from superset.tasks.async_queries import submit_chart_data_query_tasks
from superset.tasks.guest import get_current_guest_subscriber_key
from superset.tasks.query_cancel import cancel_chart_query_for_user
from superset.time_range_limits.policy import FEATURE_FLAG
from superset.utils import json
from superset.utils.core import (
    create_zip,
    DatasourceType,
    get_user_id,
)
from superset.utils.decorators import logs_context
from superset.utils.download_reason import check_download_reason
from superset.utils.error_sanitization import (
    redact_sensitive_query_fields,
    sanitize_error_message,
)
from superset.utils.hashing import hash_from_dict
from superset.utils.timing_metrics import (
    emit_pre_handler_timer,
    start_pre_handler_timer,
    timed,
)
from superset.views.base import CsvResponse, generate_download_headers, XlsxResponse
from superset.views.base_api import statsd_metrics

if TYPE_CHECKING:
    from superset.common.query_context import QueryContext
    from superset.models.slice import Slice

logger = logging.getLogger(__name__)

# Post-processing operators that rearrange the rows the query returned without
# deriving anything new from them. An uncapped export streams those same rows,
# so nothing is missing from the file -- only its layout differs from the
# chart's. Kept apart from the computing operators so an export is not
# reported as incomplete for pivoting, which nearly every chart does.
RESHAPING_OPERATIONS = frozenset(
    {
        "flatten",
        "pivot",
        "rename",
        "select",
        "sort",
        "sort_index",
        "tree_rows",
    }
)


class ChartDataRestApi(ChartRestApi):
    include_route_methods = {"get_data", "data", "data_full_export", "stop_data"}

    # ``stop_data`` is a custom method, so FAB's @protect() would otherwise fall
    # back to ``can_stop_data_Chart`` — a permission no standard role carries.
    # Map it to the same "can_read on Chart" that fetching chart data needs:
    # cancelling a query you started requires no privilege beyond starting it,
    # and ``cancel_chart_query_for_user`` confines it to the caller's own query.
    method_permission_name = {
        **ChartRestApi.method_permission_name,
        "stop_data": "read",
        # Same "can_read on Chart" as fetching the data: an uncapped export
        # returns the rows the caller can already query, and carries its own
        # export-permission check on top (see ``_has_export_permission``).
        "data_full_export": "read",
    }

    openapi_spec_component_schemas: tuple[type[Schema], ...] = (
        ChartRestApi.openapi_spec_component_schemas
        + (
            ChartDataStopSchema,
            ChartFullExportPostSchema,
            FullExportQueuedResponseSchema,
        )
    )

    def _datasource_not_found_response(self, chart: Slice | None) -> Response:
        """Explain unavailable views only for an already access-filtered chart."""
        if (
            chart
            and chart.datasource_type == "semantic_view"
            and chart.semantic_view is None
        ):
            return self.response(404, message=CHART_VIEW_UNAVAILABLE_MESSAGE)
        return self.response_404()

    def _metadata_db_unavailable_response(self, ex: OperationalError) -> Response:
        """
        Build a 503 for a statement timeout or connection-level failure while
        querying Superset's own metadata database. This is a transient
        availability issue, so it is logged as a warning and not surfaced as
        an unhandled 500.
        """
        logger.warning("Metadata database error while serving chart data: %s", ex)
        # Postgres leaves the transaction aborted after a timeout; roll back so
        # later writes in this request (e.g. the event logger) can succeed.
        db.session.rollback()  # pylint: disable=consider-using-transaction
        return self.response(
            503,
            message=_("A database error occurred. Please try again shortly."),
        )

    def _execution_operational_error_response(self, ex: OperationalError) -> Response:
        """
        Map a metadata-DB ``OperationalError`` raised while executing the chart
        query (permission lookups, async task creation) to the same 503 as one
        raised while building the query context. An error the analytics
        database's engine raised is not a metadata-DB outage, so it propagates
        unchanged.
        """
        if is_database_engine_error(ex):
            raise ex
        return self._metadata_db_unavailable_response(ex)

    def _task_create_failed_response(self, ex: TaskCreateFailedError) -> Response:
        """
        Map a failed async task creation to the 503 when a metadata-DB
        ``OperationalError`` caused it.

        ``SubmitTaskCommand`` runs the Task lookup and insert in its own
        transaction, which re-raises any SQLAlchemy error as
        ``TaskCreateFailedError``, so a timeout there never reaches the
        ``OperationalError`` handler. Any other cause propagates unchanged.
        """
        cause = ex.__cause__
        if isinstance(cause, OperationalError) and not is_database_engine_error(cause):
            return self._metadata_db_unavailable_response(cause)
        raise ex

    @expose("/<int:pk>/data/", methods=("GET",))
    @start_pre_handler_timer
    @protect()
    @emit_pre_handler_timer("chart_data.auth")
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.data",
        log_to_statsd=False,
        allow_extra_payload=True,
    )
    def get_data(  # noqa: C901
        self,
        pk: int,
        add_extra_log_payload: Callable[..., None] = lambda **kwargs: None,
    ) -> Response:
        """
        Take a chart ID and uses the query context stored when the chart was saved
        to return payload data response.
        ---
        get:
          summary: Return payload data response for a chart
          description: >-
            Takes a chart ID and uses the query context stored when the chart was saved
            to return payload data response. When filters_dashboard_id is provided,
            the chart's compiled SQL includes in scope dashboard filter
            default values.
          parameters:
          - in: path
            schema:
              type: integer
            name: pk
            description: The chart ID
          - in: query
            name: format
            description: The format in which the data should be returned
            schema:
              type: string
          - in: query
            name: type
            description: The type in which the data should be returned
            schema:
              type: string
          - in: query
            name: force
            description: Should the queries be forced to load from the source
            schema:
                type: boolean
          - in: query
            name: filters_dashboard_id
            description: >-
              Dashboard ID whose filter defaults should be applied to the
              chart's query context. The chart must belong to the specified dashboard.
              Only in scope filters with static default values are applied; filters that
              require a database query (I.E. defaultToFirstItem) or have no default are
              reported in the dashboard_filters response metadata.
            schema:
              type: integer
          - in: query
            name: download_reason
            description: >-
              Why the data is being downloaded. Required when the
              REQUIRE_DOWNLOAD_REASON setting is enabled; recorded in the
              event log.
            schema:
              type: string
          responses:
            200:
              description: Query result
              content:
                application/json:
                  schema:
                    $ref: "#/components/schemas/ChartDataResponseSchema"
            202:
              description: Async job details
              content:
                application/json:
                  schema:
                    $ref: "#/components/schemas/ChartDataAsyncResponseSchema"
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
            503:
              description: Metadata database temporarily unavailable
        """
        try:
            with timed("chart_data.chart_lookup"):
                chart = self.datamodel.get(pk, self._base_filters)
        except OperationalError as ex:
            return self._metadata_db_unavailable_response(ex)
        if not chart:
            return self.response_404()

        try:
            json_body = json.loads(chart.query_context)
        except (TypeError, json.JSONDecodeError):
            json_body = None

        if json_body is None:
            return self.response_400(
                message=_(
                    "Chart has no query context saved. Please save the chart again."
                )
            )

        # The saved chart's type is authoritative for a replayed context.
        pin_saved_chart_type(json_body, chart.datasource_type, chart.viz_type)

        # override saved query context
        json_body["result_format"] = request.args.get(
            "format", ChartDataResultFormat.JSON
        )
        json_body["result_type"] = request.args.get("type", ChartDataResultType.FULL)
        if json_body["result_format"] in ChartDataResultFormat.table_like():
            check_download_reason()  # 400 via the SupersetErrorException handler
        json_body["force"] = request.args.get("force")

        if chart.datasource_type == "semantic_view":
            # Semantic views bind this chart as ``slice_`` below, and the guest
            # payload check then requires ``form_data.slice_id`` to match it. A
            # saved context is replayed verbatim, so it can lack the id or, after
            # "Save as", carry the source chart's; stamp it as the browser does.
            saved_form_data: object = json_body.get("form_data")
            json_body["form_data"] = {
                **(saved_form_data if isinstance(saved_form_data, dict) else {}),
                "slice_id": chart.id,
            }

        # Apply dashboard filter context when filters_dashboard_id is provided
        dashboard_filter_context: DashboardFilterContext | None = None
        filters_dashboard_id: int | None
        if "filters_dashboard_id" in request.args:
            raw = request.args.get("filters_dashboard_id")
            try:
                filters_dashboard_id = int(raw)
            except (ValueError, TypeError):
                return self.response_400(
                    message="filters_dashboard_id must be an integer"
                )
        else:
            filters_dashboard_id = None

        if filters_dashboard_id is not None:
            try:
                with timed("chart_data.dashboard_filters"):
                    dashboard_filter_context = get_dashboard_filter_context(
                        dashboard_id=filters_dashboard_id,
                        chart_id=pk,
                    )
            except ValueError as error:
                return self.response_400(message=str(error))
            except SupersetSecurityException:
                return self.response_403()
            except OperationalError as ex:
                return self._metadata_db_unavailable_response(ex)

        try:
            with timed("chart_data.query_context.build"):
                if dashboard_filter_context is None:
                    query_context = self._create_query_context_from_form(json_body)
                else:
                    query_context = self._create_query_context_from_form(
                        json_body,
                        dashboard_filter_context=dashboard_filter_context,
                    )
            if is_feature_enabled(FEATURE_FLAG):
                set_query_context_form_data(
                    query_context,
                    query_context.datasource.id,
                    query_context.datasource.type,
                )
            query_context.limit_slice_id = chart.id
            if dashboard_filter_context is not None:
                # get_dashboard_filter_context checked the chart is on it.
                query_context.limit_dashboard_id = filters_dashboard_id
            if query_context.datasource.type == "semantic_view":
                query_context.slice_ = chart
            command = ChartDataCommand(query_context)
            with timed("chart_data.query_context.validate"):
                command.validate()
        except SemanticLayersDisabledError as error:
            return self.response(404, message=str(error))
        except DatasourceNotFound:
            return self._datasource_not_found_response(chart)
        except SupersetSecurityException as ex:
            if isinstance(ex, SemanticViewGuestRLSUnsupportedError):
                return self.response(403, message=ex.error.message)
            if (
                ex.error.error_type
                == SupersetErrorType.SEMANTIC_EXECUTION_REFUSED_ERROR
            ):
                raise
            return self.response_403()
        except QueryObjectValidationError as error:
            return self.response_400(message=error.message)
        except ValidationError as error:
            return self.response_400(
                message=_(
                    "Request is incorrect: %(error)s", error=error.normalized_messages()
                )
            )
        except OperationalError as ex:
            return self._metadata_db_unavailable_response(ex)

        try:
            form_data = json.loads(chart.params)
        except (TypeError, json.JSONDecodeError):
            form_data = {}
        if not isinstance(form_data, dict):
            form_data = {}

        try:
            # TODO: support CSV, SQL query and other non-JSON types
            if self._should_run_async(json_body, query_context):
                return self._run_async(json_body, command, add_extra_log_payload)

            return self._get_data_response(
                command=command,
                form_data=form_data,
                datasource=query_context.datasource,
                add_extra_log_payload=add_extra_log_payload,
                dashboard_filter_context=dashboard_filter_context,
                slice_=chart,
            )
        except OperationalError as ex:
            return self._execution_operational_error_response(ex)
        except TaskCreateFailedError as ex:
            return self._task_create_failed_response(ex)

    @expose("/data", methods=("POST",))
    @start_pre_handler_timer
    @protect()
    @emit_pre_handler_timer("chart_data.auth")
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.data",
        log_to_statsd=False,
        allow_extra_payload=True,
    )
    def data(  # noqa: C901
        self, add_extra_log_payload: Callable[..., None] = lambda **kwargs: None
    ) -> Response:
        """
        Take a query context constructed in the client and return payload
        data response for the given query
        ---
        post:
          summary: Return payload data response for the given query
          description: >-
            Takes a query context constructed in the client and returns payload data
            response for the given query.
          parameters:
          - in: query
            name: download_reason
            description: >-
              Why the data is being downloaded. Required when the
              REQUIRE_DOWNLOAD_REASON setting is enabled; recorded in the
              event log.
            schema:
              type: string
          requestBody:
            description: >-
              A query context consists of a datasource from which to fetch data
              and one or many query objects.
            required: true
            content:
              application/json:
                schema:
                  $ref: "#/components/schemas/ChartDataQueryContextSchema"
          responses:
            200:
              description: Query result
              content:
                application/json:
                  schema:
                    $ref: "#/components/schemas/ChartDataResponseSchema"
            202:
              description: Async job details
              content:
                application/json:
                  schema:
                    $ref: "#/components/schemas/ChartDataAsyncResponseSchema"
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            500:
              $ref: '#/components/responses/500'
            503:
              description: Metadata database temporarily unavailable
        """
        json_body = None
        is_download = False
        if request.is_json:
            json_body = request.json
        elif request.form.get("form_data"):
            # File exports (CSV, XLSX, JSON) submit regular form data
            is_download = True
            with contextlib.suppress(TypeError, json.JSONDecodeError):
                json_body = json.loads(request.form["form_data"])
        if json_body is None:
            return self.response_400(message=_("Request is not JSON"))

        if json_body.get("result_format") in ChartDataResultFormat.table_like():
            check_download_reason()  # 400 via the SupersetErrorException handler

        filename, expected_rows = self._extract_export_params_from_request()
        try:
            with timed("chart_data.query_context.build"):
                query_context = self._create_query_context_from_form(
                    json_body, expected_rows=expected_rows
                )
            query_context.is_download = is_download
            command = ChartDataCommand(query_context)
            with timed("chart_data.query_context.validate"):
                command.validate()
        except SemanticLayersDisabledError as error:
            return self.response(404, message=str(error))
        except DatasourceNotFound:
            form_data: object = json_body.get("form_data")
            datasource: object = json_body.get("datasource")
            chart: Slice | None = (
                ChartDAO.find_by_id(form_data["slice_id"])
                if isinstance(datasource, dict)
                and datasource.get("type") == "semantic_view"
                and isinstance(form_data, dict)
                and form_data.get("slice_id") is not None
                else None
            )
            return self._datasource_not_found_response(chart)
        except SupersetSecurityException as ex:
            if isinstance(ex, SemanticViewGuestRLSUnsupportedError):
                return self.response(403, message=ex.error.message)
            if (
                ex.error.error_type
                == SupersetErrorType.SEMANTIC_EXECUTION_REFUSED_ERROR
            ):
                raise
            return self.response_403()
        except QueryObjectValidationError as error:
            return self.response_400(message=error.message)
        except ValidationError as error:
            return self.response_400(
                message=_(
                    "Request is incorrect: %(error)s", error=error.normalized_messages()
                )
            )
        except OperationalError as ex:
            return self._metadata_db_unavailable_response(ex)

        form_data = json_body.get("form_data")

        try:
            # TODO: support CSV, SQL query and other non-JSON types
            if self._should_run_async(json_body, query_context):
                return self._run_async(json_body, command, add_extra_log_payload)

            return self._get_data_response(
                command,
                form_data=form_data,
                datasource=query_context.datasource,
                add_extra_log_payload=add_extra_log_payload,
                filename=filename,
                expected_rows=expected_rows,
            )
        except OperationalError as ex:
            return self._execution_operational_error_response(ex)
        except TaskCreateFailedError as ex:
            return self._task_create_failed_response(ex)

    @expose("/data/full_export/", methods=("POST",))
    @protect()
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: (
            f"{self.__class__.__name__}.data_full_export"
        ),
        log_to_statsd=False,
    )
    def data_full_export(self) -> Response:
        """
        Queue an uncapped export of a chart's data.
        ---
        post:
          summary: Queue an uncapped export of a chart's data
          description: >-
            Runs the query without the server's row cap -- neither ROW_LIMIT
            nor SQL_MAX_ROW applies, though a smaller limit the chart sets for
            itself still does -- in the background, and delivers the result
            as an expiring download link, emailed to the requester and
            resolvable through /api/v1/data_export/status/{job_id}/. Requires
            the ALLOW_UNCAPPED_DATA_EXPORT feature flag, export storage and a
            Celery worker. The rows are the query's own: post-processing
            (pivoting, forecasts, totals) is not applied.
          requestBody:
            description: >-
              The same query context the chart data endpoint accepts, under
              `query_context`. A `row_limit` below the server cap is the
              chart's own and still applies; the cap itself does not.
            required: true
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/ChartFullExportPostSchema'
          responses:
            202:
              description: Export queued
              content:
                application/json:
                  schema:
                    $ref: '#/components/schemas/FullExportQueuedResponseSchema'
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            404:
              $ref: '#/components/responses/404'
            409:
              description: An export of this chart is already in progress
            500:
              $ref: '#/components/responses/500'
        """
        if not is_feature_enabled(FULL_EXPORT_FEATURE_FLAG):
            return self.response_404()
        if not self._has_export_permission():
            return self.response_403()
        # An uncapped export is a data export like any other, so it answers to
        # REQUIRE_DOWNLOAD_REASON too; the reason rides the query string and
        # the event logger folds it into the action log.
        check_download_reason()  # 400 via the SupersetErrorException handler

        try:
            body = ChartFullExportPostSchema().load(request.get_json(silent=True) or {})
        except ValidationError as error:
            return self.response_400(message=error.messages)

        json_body = body["query_context"]
        query_context, refusal = self._full_export_context(json_body)
        if refusal is not None:
            return refusal
        assert query_context is not None

        if query_context.result_type != ChartDataResultType.FULL:
            # A post-processed result (a pivot table, a forecast) is computed
            # from the whole frame in memory, which is exactly what an
            # uncapped export cannot do. The raw rows are available; the
            # post-processed shape is not.
            return self.response_400(
                message=_(
                    "An uncapped export returns the query's own rows, so it is "
                    "not available for a post-processed result. Export the "
                    "chart's raw data instead."
                )
            )

        outcome = enqueue_full_export(
            kind=KIND_CHART,
            target=self._full_export_target(query_context, json_body),
            payload=self._full_export_payload(query_context, json_body, body["format"]),
        )
        if isinstance(outcome, EnqueueRefusal):
            return self.response(outcome.status, message=outcome.message)
        return self.response(202, job_id=outcome.job_id)

    def _full_export_context(
        self, json_body: dict[str, Any]
    ) -> tuple[QueryContext | None, Response | None]:
        """Build and authorize the query context, or the response to return.

        The access check for the chart's data happens here, before anything is
        queued -- the worker checks again before it runs, since a job can sit
        queued while roles or RLS rules change.
        """
        try:
            query_context = self._create_query_context_from_form(
                json_body,
                # A full export streams, so a Tree table's child-level date
                # filters have to go into the SQL. Left in the ``tree_rows``
                # fold they would never be applied: the worker runs the query
                # and no post-processing, so rows outside the child range
                # would be exported with nothing in the email to say so.
                expected_rows=app.config["CSV_STREAMING_ROW_THRESHOLD"],
            )
            ChartDataCommand(query_context).validate()
        except SemanticLayersDisabledError as error:
            return None, self.response(404, message=str(error))
        except DatasourceNotFound:
            return None, self.response_404()
        except SupersetSecurityException:
            return None, self.response_403()
        except QueryObjectValidationError as error:
            return None, self.response_400(message=error.message)
        except ValidationError as error:
            return None, self.response_400(
                message=_(
                    "Request is incorrect: %(error)s", error=error.normalized_messages()
                )
            )
        if query_context.datasource.type == DatasourceType.SEMANTIC_VIEW.value:
            # Its provider query is produced when the chart runs, so
            # get_query_str always raises: the worker could only ever fail,
            # after answering 202 and sending a failure email.
            return None, self.response_400(
                message=_("An uncapped export is not available for a semantic view.")
            )
        return query_context, self._resolve_tree_parents(query_context)

    def _resolve_tree_parents(self, query_context: QueryContext) -> Response | None:
        """Constrain a Tree table's export to the parent IDs it resolves.

        The normal export does this in ``_get_data_response``; without it the
        file holds rows the chart would not show, and the leftover second
        query makes the email claim a secondary query was dropped.

        Returns the response to send instead, or ``None`` to go ahead.
        """
        rows = query_context.queries[0]
        kept = len(rows.filter)
        # Read before the resolution collapses the two queries into one. Only
        # the server's cap makes a full parent list a problem: a parent limit
        # the chart set for itself is kept, on screen and in the file alike,
        # so reaching it is the chart working as configured
        # (``apply_tree_export`` writes ``min(its limit, SQL_MAX_ROW)``).
        parents_limit = (
            query_context.queries[1].row_limit
            if len(query_context.queries) > 1
            else None
        )
        if parents_limit != app.config["SQL_MAX_ROW"]:
            parents_limit = None
        try:
            resolve_tree_export_parents(query_context)
        except QueryObjectValidationError as error:
            return self.response_400(message=error.message)

        # ``serialize_query`` sends the raw ``cache_values`` query, and
        # ``QueryObject`` only aliases that dict's filter list when it was
        # non-empty (``self.filter = filters or []``). So the parent-ID filter
        # appended above reaches the worker by accident, or not at all: carry
        # it over explicitly.
        raw = query_context.cache_values["queries"][0]
        raw_filters = raw.get("filters") or []
        resolved = rows.filter[kept:]
        # ``resolved``, not the list below: when the two are the same object
        # the parent filter is already in ``raw_filters``, so the difference
        # is empty and the check would never see it.
        if self._parents_were_truncated(resolved, parents_limit):
            # An ``IN`` list that came back at the cap may be missing parents,
            # and their whole subtrees would be absent from a file that says
            # it holds every row.
            return self.response_400(
                message=_(
                    "A full export is not available for this chart: it has "
                    "more parent rows than the server cap, so the export "
                    "cannot tell which subtrees it would leave out. Narrow "
                    "the chart's filters, or export it without the full "
                    "option."
                )
            )
        if added := [flt for flt in resolved if flt not in raw_filters]:
            raw["filters"] = raw_filters + added
        return None

    @staticmethod
    def _parents_were_truncated(
        resolved: Sequence[Mapping[str, Any]], parents_limit: int | None
    ) -> bool:
        """Whether the resolved parent-ID list ran into the parent query's cap.

        A list exactly as long as that cap cannot be told apart from one the
        cap cut short.
        """
        if not parents_limit:
            return False
        return any(
            isinstance(flt.get("val"), list) and len(flt["val"]) >= parents_limit
            for flt in resolved
        )

    @staticmethod
    def _full_export_target(
        query_context: QueryContext, json_body: dict[str, Any]
    ) -> str:
        """What the one-export-at-a-time lock is keyed on.

        Per chart, so a saved chart cannot be queued twice at once. An unsaved
        chart in Explore has no id, and its datasource alone is too coarse:
        two Explore tabs on the same dataset are different charts and should
        not block each other. The query itself identifies it instead. (The
        lock is per user as well, so one user's export never blocks another's
        -- see ``export_lock_params``.)
        """
        if (slice_ := query_context.slice_) is not None:
            return f"slice:{slice_.id}"
        return f"query:{hash_from_dict(json_body)}"

    def _full_export_payload(
        self,
        query_context: QueryContext,
        json_body: dict[str, Any],
        export_format: str,
    ) -> dict[str, Any]:
        """What the worker rebuilds the export from."""
        slice_ = query_context.slice_
        row_limit = self._authored_row_limit(json_body, query_context)
        payload: dict[str, Any] = {
            "format": export_format,
            "query_context": self._uncapped_query_payload(query_context, row_limit),
            "label": (
                slice_.slice_name
                if slice_ is not None and slice_.slice_name
                else _("Chart")
            ),
            "slice_id": slice_.id if slice_ is not None else None,
        }
        if note := self._partial_note(query_context, row_limit):
            payload["partial_note"] = note
        return payload

    @staticmethod
    def _partial_note(query_context: QueryContext, row_limit: int | None) -> str | None:
        """How the file differs from the chart, for the email to say.

        The export streams the query's own rows straight from the warehouse,
        so anything the chart computes afterwards is absent. ``result_type``
        does not catch this: a forecast, a rolling window or a time comparison
        is still a FULL result, it just has work queued behind the query.

        Post-processing is read operator by operator rather than treated as
        one lump. Almost every chart has some -- a plain bar chart pivots and
        flattens -- so "this file is missing post-processing such as forecasts"
        would be wrong far more often than right. Reshaping leaves the query's
        own rows intact and is described as a difference in layout; only
        operators that compute new values are reported as missing.
        """
        query = query_context.queries[0]
        operations = [
            rule.get("operation")
            for rule in (getattr(query, "post_processing", None) or [])
            if isinstance(rule, dict)
        ]
        # Named individually so a chart is never told it is missing a forecast
        # it never asked for. An operator absent from both this mapping and
        # ``RESHAPING_OPERATIONS`` falls back to the generic phrase below.
        computed = {
            "prophet": _("forecast values"),
            "rolling": _("rolling-window values"),
            "cum": _("cumulative totals"),
            "compare": _("comparison series"),
            "contribution": _("contribution percentages"),
            "diff": _("period-over-period differences"),
            "resample": _("filled-in time points"),
            "rank": _("rank columns"),
        }

        omitted = []
        if len(query_context.queries) > 1:
            # The others are the secondary queries a chart runs alongside its
            # main one (totals, a time comparison), and there is one file.
            omitted.append(_("its secondary queries"))
        # ``dict.fromkeys`` to keep the chart's own order without repeats.
        omitted.extend(
            computed[operation]
            for operation in dict.fromkeys(operations)
            if operation in computed
        )
        if any(
            operation not in computed and operation not in RESHAPING_OPERATIONS
            for operation in operations
        ):
            omitted.append(_("other values the chart computes after its query"))
        if getattr(query, "time_offsets", None):
            omitted.append(_("time-comparison series"))

        reshaped = any(operation in RESHAPING_OPERATIONS for operation in operations)
        # A chart's own Row limit is kept, so "export all rows" can hand back
        # far fewer than the query has. The control carries a default, which
        # most charts never change, so saying nothing leaves that looking like
        # a bug in the export rather than the chart's own setting.
        capped = (
            _(
                "The chart limits its query to %(limit)s rows, so that is what "
                "this file holds. Raise or clear the chart's row limit to "
                "export everything.",
                limit=f"{row_limit:,}",
            )
            if row_limit is not None
            else None
        )
        if not omitted:
            if not reshaped:
                return capped
            # Nothing is missing, but a pivot table's file is not laid out
            # like the pivot table, which is worth saying before someone
            # opens it expecting the grid they were looking at.
            layout = _(
                "This file holds the rows the chart's query returns, one row "
                "per group, rather than the layout shown on screen."
            )
            return f"{layout} {capped}" if capped else layout
        note = _(
            "This file holds the rows the chart's query returns, without %(omitted)s.",
            # Joined with a plain comma rather than a translated conjunction:
            # assembling a sentence out of translated fragments is what
            # translators cannot work with.
            omitted=", ".join(str(item) for item in omitted),
        )
        if reshaped:
            # Kept out of the f-string: Babel does not extract a gettext call
            # nested inside one, so written that way this sentence would never
            # reach a translator.
            layout = _("They are laid out one row per group.")
            note = f"{note} {layout}"
        return f"{note} {capped}" if capped else note

    @staticmethod
    def _authored_row_limit(
        json_body: dict[str, Any], query_context: QueryContext | None = None
    ) -> int | None:
        """The row limit the chart asks for itself, or ``None`` if only the
        server's was in play.

        Read from the request body rather than the built ``QueryObject``,
        because by then the two cases are indistinguishable: an absent limit
        has become ``ROW_LIMIT`` and a larger one has been clamped to the
        server cap. A limit the chart configures is part of what the chart
        *is* -- a "Top 10" bar chart is ten rows -- so an uncapped export
        keeps it and takes off only the cap.
        """
        tree_export = is_tree_export(json_body.get("form_data"))
        if tree_export:
            # ``apply_tree_export`` swapped the request's queries for the Tree
            # table's own flat export query, so the body's ``queries[0]`` is
            # the on-screen page query and its page size is not a limit anyone
            # chose for the export. The substituted query carries SQL_MAX_ROW,
            # which the cap rule below removes.
            authored = query_context.queries[0].row_limit if query_context else None
        else:
            queries = json_body.get("queries") or [{}]
            # The body's query context is a bare dict on the request schema,
            # so its row limit is never coerced: a JSON string would reach the
            # comparison below and raise.
            raw_limit = queries[0].get("row_limit")
            try:
                authored = int(raw_limit) if raw_limit is not None else None
            except (TypeError, ValueError):
                authored = None
        if not authored:
            # Falsy covers both an absent limit and the explicit 0 that
            # ``apply_max_row_limit`` reads as "the server's default".
            return None
        # Tree mode hides the server-pagination control but keeps whatever it
        # was set to (``resetOnHide: false``), so a table switched into Tree
        # can still carry it. Its own export query is written with
        # ``SQL_MAX_ROW`` regardless, so that is the cap to compare against --
        # the same rule the Row limit control applies in Tree mode
        # (``!isTreeMode(state) && ...`` in the AG Grid control panel).
        # Measured against the larger paginated cap, the injected limit would
        # read as the chart's own and bound the export at 100k.
        server_pagination = not tree_export and bool(
            (json_body.get("form_data") or {}).get("server_pagination")
        )
        cap = app.config[
            "TABLE_VIZ_MAX_ROW_SERVER" if server_pagination else "SQL_MAX_ROW"
        ]
        # At or above the cap it was the cap that bound the chart, so there is
        # nothing of the chart's own to preserve.
        return authored if authored < cap else None

    @staticmethod
    def _uncapped_query_payload(
        query_context: QueryContext, row_limit: int | None
    ) -> dict[str, Any]:
        """Serialize ``query_context``'s first query with the server cap off.

        ``row_limit=None`` plus ``preserve_null_row_limit`` is what survives
        the broker: rebuilt in the worker, the query object keeps a null limit
        instead of falling back to ``ROW_LIMIT``, so the SQL it generates
        carries no ``LIMIT`` clause at all. A limit the chart set for itself
        is passed through instead, and bounds the export as it bounds the
        chart.
        """
        serialized = serialize_query(query_context, 0)
        payload: dict[str, Any] = {
            **serialized,
            "query": {**serialized["query"], "row_limit": row_limit},
            "preserve_null_row_limit": True,
        }
        return payload

    @expose("/data/stop", methods=("POST",))
    @protect()
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.stop_data",
        log_to_statsd=False,
    )
    def stop_data(self) -> Response:
        """
        Cancel a running chart-data query.
        ---
        post:
          summary: Cancel a running chart-data query
          description: >-
            Cancels the warehouse query started by a chart-data request that
            carried the given `client_id`, for databases whose engine supports
            query cancellation. The `client_id` is resolved only within the
            requesting user's own in-flight queries, so it cannot be used to
            reach another user's query.
          requestBody:
            required: true
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/ChartDataStopSchema'
          responses:
            200:
              description: Cancellation outcome
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        type: object
                        properties:
                          stopped:
                            type: boolean
                            description: >-
                              Whether the engine reported the query cancelled.
                              False when there was no such in-flight query for
                              this user, or the engine could not cancel it.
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
            body = ChartDataStopSchema().load(request.json)
        except ValidationError as error:
            return self.response_400(message=error.messages)

        stopped = cancel_chart_query_for_user(body["client_id"])
        return self.response(200, result={"stopped": stopped})

    @staticmethod
    def _should_run_async(
        json_body: dict[str, Any],
        query_context: QueryContext,
    ) -> bool:
        """Whether this chart-data request should run asynchronously.

        Async is opt-in per request: the client sets ``async_mode`` (an absent flag
        is treated as synchronous, so programmatic API clients keep the synchronous
        200 flow). It is only available when ``GLOBAL_ASYNC_QUERIES`` is enabled, the
        result is a full JSON payload, and caching is on (async delivery reads the
        result back from the DATA cache).

        A ``NullCache`` DATA backend can never satisfy the read-back, so async is
        refused for it and the request runs synchronously — otherwise every chart
        would schedule tasks, succeed, and then loop on an uncacheable re-request.

        Async also requires a subscribe-able identity — an authenticated user or
        an embedded guest — because the task is observed/cancelled through a
        per-principal subscription (see ``superset.tasks.subscription``). A fully
        anonymous request (public dashboard viewed directly, no login and no guest
        token) has no principal, so it would schedule a task it could never poll
        or cancel; those requests run synchronously instead.

        The principal must also be able to *observe* task state: chart completion is
        read from ``GET /api/v1/task/status_changes``, which is gated by
        ``can_read Task`` (the websocket transport is likewise gated by
        ``can_read Realtime``). An authenticated Gamma user has ``Task`` by default;
        an embedded guest on the default ``Public`` role does not, so guest async
        works only when the operator grants the guest role ``can_read Task`` — and
        otherwise falls back to sync rather than returning a 202 the guest can never
        resolve. See ``UPDATING.md`` for the guest-role grants required to enable
        embedded async.

        The eligibility check reads :meth:`QueryContext.get_cache_timeout`, which
        only resolves the explicitly configured chart/dataset/database TTL. That is
        deliberately the un-floored value: only an explicit
        ``CACHE_DISABLED_TIMEOUT`` should refuse async, whereas the floored
        :meth:`QueryContextProcessor.get_cache_timeout` also folds in config
        fallbacks and the async minimum TTL that the scheduled task later applies.

        A value list the time range limits gave a window of its own runs
        synchronously too. Its window depends on the clock, so the task and the
        client's read-back could pick different windows and cache keys, and the
        read-back would run the query again.
        """
        return (
            not query_context.limit_value_list_window
            and bool(json_body.get("async_mode"))
            and is_feature_enabled("GLOBAL_ASYNC_QUERIES")
            and query_context.result_format == ChartDataResultFormat.JSON
            and query_context.result_type == ChartDataResultType.FULL
            # Column and time grain options are read from datasource metadata;
            # a task would run them down the data path instead.
            and not any(
                (query.result_type or query_context.result_type)
                in ChartDataResultType.datasource_metadata()
                for query in query_context.queries
            )
            and query_context.get_cache_timeout() != CACHE_DISABLED_TIMEOUT
            and not isinstance(cache_manager.data_cache.cache, NullCache)
            and (
                get_user_id() is not None
                or get_current_guest_subscriber_key() is not None
            )
            # The client must be able to read task status to observe completion;
            # otherwise the 202 is unresolvable (e.g. a guest on the default Public
            # role). Fall back to sync when it can't.
            and security_manager.can_access("can_read", "Task")
        )

    def _run_async(
        self,
        form_data: dict[str, Any],
        command: ChartDataCommand,
        add_extra_log_payload: Callable[..., None] | None = None,
    ) -> Response:
        """
        Execute command as an async query.
        """
        # First, look for the chart query results in the cache,
        # but only if we're not forcing a refresh.
        if not form_data.get("force"):
            try:
                result = command.execute(force_cached=True)
                if result is not None:
                    # Log is_cached if extra payload callback is provided.
                    # This indicates no async job was triggered - data was already
                    # cached and a synchronous response is being returned immediately.
                    self._log_is_cached(result.materialize(), add_extra_log_payload)
                    self._log_query_details(result, add_extra_log_payload)
                    return self._send_chart_response(result)
            except ChartDataCacheLoadError:
                pass
            except (
                ChartDataQueryFailedError,
                SemanticLayerQueryRejectedError,
                QueryObjectValidationError,
            ) as exc:
                return self.response_400(message=sanitize_error_message(exc.message))
        # Otherwise, kick off background GTF tasks (one per QueryObject) to run the
        # chart query. The client polls /api/v1/task/status_changes, aggregates the
        # tasks' statuses, and on success re-issues this same request — now served
        # synchronously from the per-query DATA cache the tasks populated.
        with timed("chart_data.async.submit"):
            job = submit_chart_data_query_tasks(command.query_context, get_user_id())
        if add_extra_log_payload:
            # The queries run in a worker, so this row has no per-query details;
            # mark it so cache hit rates can account for it.
            add_extra_log_payload(
                db_engine=datasource_engine(command.query_context.datasource),
                async_submitted=True,
            )
        return self.response(202, **job)

    def _send_chart_response(  # noqa: C901
        self,
        result: dict[Any, Any] | ChartDataExecutionResult,
        form_data: dict[str, Any] | None = None,
        datasource: BaseDatasource | Query | None = None,
        filename: str | None = None,
        expected_rows: int | None = None,
        dashboard_filter_context: DashboardFilterContext | None = None,
        slice_: Slice | None = None,
    ) -> Response:
        if isinstance(result, ChartDataExecutionResult):
            execution_result: ChartDataExecutionResult | None = result
            materialized_result = result.materialize()
        else:
            execution_result = None
            materialized_result = result

        result_type = materialized_result["query_context"].result_type
        result_format = materialized_result["query_context"].result_format

        # Post-process the data so it matches the data presented in the chart.
        # This is needed for sending reports based on text charts that do the
        # post-processing of data, eg, the pivot table.
        if result_type == ChartDataResultType.POST_PROCESSED:
            materialized_result = apply_client_processing(
                materialized_result,
                form_data,
                datasource,
            )

        if result_format in ChartDataResultFormat.table_like():
            # Verify user has permission to export file
            if not self._has_export_permission():
                return self.response_403()

            if not materialized_result["queries"]:
                return self.response_400(_("Empty query result"))

            is_csv_format = result_format == ChartDataResultFormat.CSV

            # A chart's saved query context rarely carries a slice_id in its
            # form data, so the query context factory can't resolve the slice
            # for it; routes that already hold the chart pass it explicitly
            # and the factory-resolved slice covers the rest.
            slice_ = slice_ or materialized_result["query_context"].slice_

            # Streaming for large datasets is decided *before* the regular
            # query execution above, in ``_should_stream_before_execution``
            # (see its caller in ``_get_data_response``). By this point
            # ``command.execute()`` has already run the query and fetched
            # every row into ``materialized_result``, so there is no longer
            # any memory/latency benefit to re-running the same SQL through
            # ``StreamingCSVExportCommand`` -- doing so only pays for a
            # second round trip and, on warehouses such as Redshift that
            # restrict a connection to a single open (named) cursor, risks
            # a `psycopg2.errors.InvalidCursorState: opening multiple
            # cursors from within the same client connection is not
            # allowed` if the two queries' cursors ever overlap. Fall
            # through to the regular (already-fetched) CSV response below
            # instead of re-executing.

            export_filename = filename or self._get_default_export_filename(
                form_data, slice_
            )
            # `generate_download_headers` always appends the format extension,
            # so strip a matching one here to avoid doubled extensions (e.g.
            # "chart.csv.csv") if the caller already included it.
            export_filename = re.sub(
                r"\.(csv|xlsx|zip)$", "", export_filename, flags=re.IGNORECASE
            )

            if len(materialized_result["queries"]) == 1:
                # return single query results
                data = materialized_result["queries"][0]["data"]
                if is_csv_format:
                    return CsvResponse(
                        data, headers=generate_download_headers("csv", export_filename)
                    )

                return XlsxResponse(
                    data, headers=generate_download_headers("xlsx", export_filename)
                )

            # return multi-query results bundled as a zip file
            def _process_data(query_data: Any) -> Any:
                if result_format == ChartDataResultFormat.CSV:
                    # CSV data is already encoded to bytes by the query context
                    # processor, honoring the CSV_EXPORT encoding config.
                    if isinstance(query_data, str):
                        encoding = app.config["CSV_EXPORT"].get("encoding", "utf-8")
                        return query_data.encode(encoding)
                return query_data

            files = {
                f"query_{idx + 1}.{result_format}": _process_data(query["data"])
                for idx, query in enumerate(materialized_result["queries"])
            }
            return Response(
                create_zip(files),
                headers=generate_download_headers("zip", export_filename),
                mimetype="application/zip",
            )

        if result_format == ChartDataResultFormat.JSON:
            queries = materialized_result["queries"]
            if execution_result and app.config.get("CHART_DATA_INCLUDE_TIMING"):
                for query, query_result in zip(
                    queries, execution_result.queries, strict=True
                ):
                    query["timing"] = query_result.timing.as_public_dict()

            # Drop the generated SQL unless the principal has "can view query
            # on Dashboard"; guest (embedded) responses also drop stacktraces
            # and raw driver errors. See ``redact_sensitive_query_fields``.
            redact_sensitive_query_fields(queries)

            payload: dict[str, Any] = {"result": queries}
            if dashboard_filter_context is not None:
                payload["dashboard_filters"] = dashboard_filter_context.to_dict()

            # The timer is the inner context so ``serialize`` measures only
            # json.dumps, not the event log write on ``log_context`` exit.
            with (
                event_logger.log_context(f"{self.__class__.__name__}.json_dumps"),
                timed("chart_data.response.serialize"),
            ):
                response_data = json.dumps(
                    payload,
                    default=json.json_int_dttm_ser,
                    ignore_nan=True,
                )
            resp = make_response(response_data, 200)
            resp.headers["Content-Type"] = "application/json; charset=utf-8"
            resp.headers["X-Superset-Semantic-Cache"] = SemanticCacheStatus.combine(
                query.get("semantic_cache_status") for query in queries
            ).value
            return resp

        return self.response_400(message=f"Unsupported result_format: {result_format}")

    @staticmethod
    def _get_default_export_filename(
        form_data: dict[str, Any] | None,
        slice_: Slice | None = None,
    ) -> str:
        """
        Build a fallback export filename (without extension) from the chart's
        name so downloaded files are easy to identify, instead of the
        generic timestamp-only default used by ``generate_download_headers``.

        The name comes from the first usable candidate: an explicit
        ``slice_name`` in the form data, the name of the chart the export
        was requested for, the ``viz_type``, and finally a generic "export".

        Used whenever the client hasn't supplied an explicit filename, by
        both the streaming and non-streaming chart data export responses.
        """
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        candidates = (
            form_data.get("slice_name") if form_data else None,
            slice_.slice_name if slice_ is not None else None,
            form_data.get("viz_type") if form_data else None,
        )

        chart_name = "export"
        for candidate in candidates:
            if not isinstance(candidate, str):
                continue
            # secure_filename strips a name written entirely in a non-latin
            # alphabet down to an empty string; skip such candidates so the
            # filename keeps a meaningful segment.
            if safe_candidate := secure_filename(candidate):
                chart_name = safe_candidate
                break

        # Chart names can be up to 250 characters; cap the name segment so
        # the whole filename (prefix, timestamp and extension included)
        # stays within the 255-character single-component limit common to
        # NTFS, ext4 and APFS.
        chart_name = chart_name[:150]

        return secure_filename(f"superset_{chart_name}_{timestamp}")

    def _log_is_cached(
        self,
        result: dict[str, Any],
        add_extra_log_payload: Callable[..., None] | None,
    ) -> None:
        """
        Log is_cached values from query results to event logger.

        Extracts is_cached from each query in the result and logs it.
        If there's a single query, logs the boolean value directly.
        If multiple queries, logs as a list.
        """
        if add_extra_log_payload and result and "queries" in result:
            is_cached_values = [query.get("is_cached") for query in result["queries"]]
            if len(is_cached_values) == 1:
                add_extra_log_payload(is_cached=is_cached_values[0])
            elif is_cached_values:
                add_extra_log_payload(is_cached=is_cached_values)

    @staticmethod
    def _log_query_details(
        result: ChartDataExecutionResult,
        add_extra_log_payload: Callable[..., None] | None,
    ) -> None:
        """
        Log how the request's queries were served, for cache and latency analysis.

        Per-query values are lists aligned with ``queries``, like ``is_cached``.
        They are read from the query payloads and the timing sidecar, so nothing
        is added to the API response. ``cache_age_s`` is set on cache hits and
        ``query_ms`` (time spent fetching from the datasource) on misses.
        """
        if not add_extra_log_payload or not result.queries:
            return
        # A query that ran is not a hit, even if it replaced a loaded cache entry.
        ages = [
            cache_age_seconds(query.payload.get("cached_dttm"))
            if query.timing.data_acquisition_ns is None
            else None
            for query in result.queries
        ]
        add_extra_log_payload(
            db_engine=datasource_engine(result.query_context.datasource),
            cache_age_s=[None if age is None else round(age) for age in ages],
            row_count=[query.payload.get("rowcount") for query in result.queries],
            query_ms=[
                to_ms(query.timing.data_acquisition_ns) for query in result.queries
            ],
        )

    @event_logger.log_this
    def _get_data_response(
        self,
        command: ChartDataCommand,
        force_cached: bool = False,
        form_data: dict[str, Any] | None = None,
        datasource: BaseDatasource | Query | None = None,
        filename: str | None = None,
        expected_rows: int | None = None,
        add_extra_log_payload: Callable[..., None] | None = None,
        dashboard_filter_context: DashboardFilterContext | None = None,
        slice_: Slice | None = None,
    ) -> Response:
        """Get data response and optionally log is_cached information."""
        query_context = command.query_context
        if (
            query_context.result_format in ChartDataResultFormat.table_like()
            and not self._has_export_permission()
        ):
            return self.response_403()
        try:
            resolve_tree_export_parents(query_context)
            if self._should_stream_before_execution(query_context, expected_rows):
                # The client already decided to stream this export, so skip the
                # regular execution: it would run the full query and hold every
                # row in memory only to discard the result, and the streaming
                # command runs the query again anyway. On large exports that
                # first pass is long enough for proxies to drop the idle
                # connection before the first byte is sent. It shares the try
                # below with the regular execution so failures raised while
                # validating access or building the SQL (the streaming command
                # validates and compiles synchronously, before the generator
                # starts) map to the usual chart-data 4xx responses instead of
                # escaping as a 500.
                return self._create_streaming_csv_response(
                    {"query_context": query_context},
                    form_data,
                    filename=filename,
                    expected_rows=expected_rows,
                    slice_=slice_ or query_context.slice_,
                )

            with timed("chart_data.command.execute"):
                result = command.execute(force_cached=force_cached)
        except ChartDataCacheLoadError as exc:
            return self.response_422(message=sanitize_error_message(exc.message))
        except (
            ChartDataQueryFailedError,
            SemanticLayerQueryRejectedError,
            QueryObjectValidationError,
        ) as exc:
            return self.response_400(message=sanitize_error_message(exc.message))
        except DBAPIError as ex:
            if not is_database_engine_error(ex):
                # e.g. a Superset metadata-DB failure: keep it a 5xx
                raise
            # Query execution failures are wrapped as ChartDataQueryFailedError, so a
            # raw DBAPIError here comes from acquiring a connection outside query
            # execution (e.g. dialect initialization while computing the cache key).
            logger.warning(
                "Database error while acquiring chart data payload", exc_info=True
            )
            return self.response_422(
                message=_("There was an error connecting to the database")
            )

            # Log is_cached if extra payload callback is provided
        materialized_result = result.materialize()
        if add_extra_log_payload and materialized_result.get("queries"):
            is_cached_values = [
                query.get("is_cached") for query in materialized_result["queries"]
            ]
            add_extra_log_payload(is_cached=is_cached_values)
        self._log_query_details(result, add_extra_log_payload)

        try:
            return self._send_chart_response(
                result,
                form_data,
                datasource,
                filename,
                expected_rows,
                dashboard_filter_context=dashboard_filter_context,
                slice_=slice_,
            )
        except QueryObjectValidationError as exc:
            # Client-side post-processing (e.g. the pivot table) raises this
            # when a groupby/metric label the chart requested isn't actually
            # a column of the query result -- a malformed/stale request, not
            # a server bug, so map it to the usual chart-data 4xx instead of
            # escaping as a 500.
            return self.response_400(message=sanitize_error_message(exc.message))

    def _extract_export_params_from_request(self) -> tuple[str | None, int | None]:
        """Extract filename and expected_rows from request for streaming exports."""
        filename = request.form.get("filename")
        if filename:
            # Sanitize the user-supplied filename before it is used in the
            # Content-Disposition header (consistent with the generated-name
            # path). secure_filename may reduce a name consisting entirely of
            # unsupported characters to an empty string, in which case fall back
            # to the generated default downstream.
            filename = secure_filename(filename) or None
        if filename:
            logger.info("FRONTEND PROVIDED FILENAME: %s", filename)

        expected_rows = None
        if expected_rows_str := request.form.get("expected_rows"):
            try:
                expected_rows = int(expected_rows_str)
                logger.info("FRONTEND PROVIDED EXPECTED ROWS: %d", expected_rows)
            except (ValueError, TypeError):
                logger.warning("Invalid expected_rows value: %s", expected_rows_str)

        return filename, expected_rows

    @staticmethod
    def _as_int(value: Any) -> int | None:
        """Coerce a request-supplied id to an int, or None when it isn't one."""
        try:
            return int(value)
        except (TypeError, ValueError, OverflowError):
            return None

    def _map_form_data_datasource_to_dataset_id(
        self, form_data: dict[str, Any], **_: Any
    ) -> dict[str, Any]:
        inner = form_data.get("form_data", {})
        return {
            # dashboardId / slice_id are request-supplied; keep them as ints (or
            # None) rather than passing arbitrary strings into the log context.
            "dashboard_id": self._as_int(inner.get("dashboardId")),
            "dataset_id": (
                form_data.get("datasource", {}).get("id")
                if isinstance(form_data.get("datasource"), dict)
                and form_data.get("datasource", {}).get("type")
                == DatasourceType.TABLE.value
                else None
            ),
            "slice_id": self._as_int(inner.get("slice_id")),
        }

    @logs_context(context_func=_map_form_data_datasource_to_dataset_id)
    def _create_query_context_from_form(
        self,
        form_data: dict[str, Any],
        dashboard_filter_context: DashboardFilterContext | None = None,
        *,
        expected_rows: int | None = None,
    ) -> QueryContext:
        """
        Create the query context from the form data.

        :param form_data: The chart form data
        :returns: The query context
        :raises ValidationError: If the request is incorrect
        """

        try:
            schema: ChartDataQueryContextSchema = ChartDataQueryContextSchema()
            schema.query_context_factory = QueryContextFactory(
                authorize_semantic_before_metadata=True,
                # Dashboard chart requests carry the dashboard id in the query
                # string; Explore's never do, even for a chart opened from one.
                dashboard_render=has_request_context()
                and "dashboard_id" in request.args,
            )
            extra_form_data = (
                dashboard_filter_context.extra_form_data
                if dashboard_filter_context
                else None
            )
            prepared = apply_tree_export(
                form_data,
                lambda: expected_rows,
                dashboard_extra_form_data=extra_form_data,
            )
            if prepared is form_data and extra_form_data:
                apply_dashboard_filter_context(prepared, extra_form_data)
            if has_request_context() and request.method == "GET":
                set_form_data(prepared)
            return schema.load(prepared)
        except KeyError as ex:
            raise ValidationError("Request is incorrect") from ex
        except ValueError as ex:
            raise ValidationError(str(ex)) from ex

    @staticmethod
    def _has_export_permission() -> bool:
        """Whether the current user may export chart data as a file."""
        if is_feature_enabled("GRANULAR_EXPORT_CONTROLS"):
            return security_manager.can_access("can_export_data", "Superset")
        return security_manager.can_access("can_csv", "Superset")

    @staticmethod
    def _supports_streaming_csv(query_context: QueryContext) -> bool:
        """Whether the datasource can run SQL-backed streaming CSV exports.

        Semantic views execute through a semantic layer provider rather than a
        SQLAlchemy database engine and raise in ``get_query_str()``, so they
        must use the non-streaming ``ChartDataCommand`` export path.
        """
        return query_context.datasource.type != DatasourceType.SEMANTIC_VIEW

    @staticmethod
    def _should_stream_before_execution(
        query_context: QueryContext, expected_rows: int | None
    ) -> bool:
        """
        Whether a CSV export can go straight to streaming without executing first.

        The frontend only sends ``expected_rows`` when it has decided to stream,
        comparing its row count against the same ``CSV_STREAMING_ROW_THRESHOLD``.
        Only raw data (``FULL``) qualifies: post-processed results such as pivot
        tables need the regular execution path. Multi-query contexts also stay
        on the regular path: the streaming command exports a single query,
        while the regular path bundles every query into a zip.

        A configured ``row_limit`` is also checked, so clients that don't send
        ``expected_rows`` (e.g. calling this API directly) still stream once the
        requested row count is large enough. This decision must be made before
        ``command.execute()`` runs the query: by the time a row count can be
        read back from an executed result, the whole result set is already
        fetched into memory, so re-running the same SQL through
        ``StreamingCSVExportCommand`` afterwards would only add a redundant
        second query -- and, on warehouses that restrict a connection to a
        single open cursor (e.g. Redshift), risks
        ``psycopg2.errors.InvalidCursorState: opening multiple cursors from
        within the same client connection is not allowed`` if the two
        queries' cursors ever overlap.
        """
        if len(query_context.queries) != 1:
            return False
        if query_context.result_format != ChartDataResultFormat.CSV:
            return False
        if query_context.result_type != ChartDataResultType.FULL:
            return False
        if not ChartDataRestApi._supports_streaming_csv(query_context):
            return False
        threshold = app.config.get("CSV_STREAMING_ROW_THRESHOLD", 100000)
        if expected_rows is not None and expected_rows >= threshold:
            return True
        if tree_export_uses_streaming(query_context.form_data):
            return True
        form_data = query_context.form_data or {}
        row_limit = form_data.get("row_limit")
        return row_limit is not None and int(row_limit) >= threshold

    def _create_streaming_csv_response(
        self,
        result: dict[Any, Any],
        form_data: dict[str, Any] | None = None,
        filename: str | None = None,
        expected_rows: int | None = None,
        slice_: Slice | None = None,
    ) -> Response:
        """Create a streaming CSV response for large datasets."""
        query_context = result["query_context"]

        # Use filename from frontend if provided, otherwise generate one
        if not filename:
            filename = f"{self._get_default_export_filename(form_data, slice_)}.csv"
        else:
            # Sanitize the client-provided filename before placing it in the
            # Content-Disposition header to avoid header/path injection.
            filename = secure_filename(filename) or "export.csv"

        logger.info("Creating streaming CSV response: %s", filename)
        if expected_rows:
            logger.info("Using expected_rows from frontend: %d", expected_rows)

        # Execute streaming command
        # TODO: Make chunk size configurable via SUPERSET_CONFIG
        chunk_size = 1024
        command = StreamingCSVExportCommand(query_context, chunk_size)
        command.validate()

        # Get the callable that returns the generator
        csv_generator_callable = command.run()

        # Get encoding from config
        encoding = app.config.get("CSV_EXPORT", {}).get("encoding", "utf-8")

        # Create response with streaming headers
        response = Response(
            # Call the callable to get generator
            encode_csv_stream(csv_generator_callable(), encoding),
            # Use content_type (not mimetype) so the charset is set verbatim;
            # passing a charset via mimetype makes Werkzeug append a second
            # charset, producing a malformed doubled Content-Type header.
            content_type=f"text/csv; charset={encoding}",
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",  # Disable nginx buffering
            },
            direct_passthrough=False,  # Flask must iterate generator
        )

        # Force chunked transfer encoding
        response.implicit_sequence_conversion = False

        return response
