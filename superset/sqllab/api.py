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
import logging
from datetime import datetime
from typing import Any, cast, Optional
from urllib import parse

from flask import current_app as app, request, Response
from flask_appbuilder import permission_name
from flask_appbuilder.api import expose, protect, rison as parse_rison, safe
from flask_appbuilder.models.sqla.interface import SQLAInterface
from jinja2.exceptions import TemplateError
from marshmallow import ValidationError
from werkzeug.utils import secure_filename

from superset import is_feature_enabled
from superset.commands.sql_lab.estimate import QueryEstimationCommand
from superset.commands.sql_lab.execute import CommandResult, ExecuteSqlCommand
from superset.commands.sql_lab.export import SqlResultExportCommand
from superset.commands.sql_lab.results import SqlExecutionResultsCommand
from superset.commands.sql_lab.streaming_export_command import (
    StreamingSqlResultExportCommand,
)
from superset.commands.streaming_export.base import encode_csv_stream
from superset.constants import MODEL_API_RW_METHOD_PERMISSION_MAP
from superset.daos.database import DatabaseDAO
from superset.daos.query import QueryDAO
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import SupersetErrorException
from superset.extensions import event_logger, security_manager
from superset.jinja_context import get_template_processor
from superset.models.sql_lab import Query
from superset.sql.parse import SQLScript
from superset.sql_lab import get_sql_results
from superset.sqllab.command_status import SqlJsonExecutionStatus
from superset.sqllab.exceptions import (
    QueryIsForbiddenToAccessException,
    SqlLabException,
)
from superset.sqllab.execution_context_convertor import ExecutionContextConvertor
from superset.sqllab.query_render import SqlQueryRenderImpl
from superset.sqllab.schemas import (
    EstimateQueryCostSchema,
    ExecutePayloadSchema,
    FormatQueryPayloadSchema,
    QueryExecutionResponseSchema,
    QueryWarningSchema,
    sql_lab_get_results_schema,
    SQLLabBootstrapSchema,
)
from superset.sqllab.sql_json_executer import (
    ASynchronousSqlJsonExecutor,
    SqlJsonExecutor,
    SynchronousSqlJsonExecutor,
)
from superset.sqllab.sqllab_execution_context import SqlJsonExecutionContext
from superset.sqllab.utils import bootstrap_sqllab_data
from superset.sqllab.validators import CanAccessQueryValidatorImpl
from superset.superset_typing import FlaskResponse
from superset.utils import core as utils, json
from superset.utils.download_reason import check_download_reason
from superset.views.base import CsvResponse, generate_download_headers, json_success
from superset.views.base_api import BaseSupersetApi, requires_json, statsd_metrics

logger = logging.getLogger(__name__)


class SqlLabRestApi(BaseSupersetApi):
    method_permission_name = MODEL_API_RW_METHOD_PERMISSION_MAP
    datamodel = SQLAInterface(Query)

    resource_name = "sqllab"
    allow_browser_login = True

    class_permission_name = "SQLLab"

    estimate_model_schema = EstimateQueryCostSchema()
    warning_model_schema = QueryWarningSchema()
    execute_model_schema = ExecutePayloadSchema()
    format_model_schema = FormatQueryPayloadSchema()

    apispec_parameter_schemas = {
        "sql_lab_get_results_schema": sql_lab_get_results_schema,
    }
    openapi_spec_tag = "SQL Lab"
    openapi_spec_component_schemas = (
        EstimateQueryCostSchema,
        ExecutePayloadSchema,
        FormatQueryPayloadSchema,
        QueryExecutionResponseSchema,
        QueryWarningSchema,
        SQLLabBootstrapSchema,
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
        """Get the bootstrap data for SqlLab
        ---
        get:
          summary: Get the bootstrap data for SqlLab page
          description: >-
            Assembles SQLLab bootstrap data (active_tab, databases, queries,
            tab_state_ids) in a single endpoint. The data can be assembled
            from the current user's id.
          responses:
            200:
              description: Returns the initial bootstrap data for SqlLab
              content:
                application/json:
                  schema:
                    $ref: '#/components/schemas/SQLLabBootstrapSchema'
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            500:
              $ref: '#/components/responses/500'
        """
        user_id = utils.get_user_id()
        # TODO: Replace with a command class once fully migrated to SPA
        result = bootstrap_sqllab_data(user_id)

        return json_success(
            json.dumps(
                {"result": result},
                default=json.json_iso_dttm_ser,
                ignore_nan=True,
            ),
            200,
        )

    @expose("/estimate/", methods=("POST",))
    @protect()
    @statsd_metrics
    @requires_json
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: (
            f"{self.__class__.__name__}.estimate_query_cost"
        ),
        log_to_statsd=False,
    )
    def estimate_query_cost(self) -> Response:
        """Estimate the SQL query execution cost.
        ---
        post:
          summary: Estimate the SQL query execution cost
          requestBody:
            description: SQL query and params
            required: true
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/EstimateQueryCostSchema'
          responses:
            200:
              description: >-
                Formatted manual estimate, or a warning decision when check_warning
                is true. The action is proceed when this check does not require
                confirmation. A confirm action includes a warning or unavailable
                reason, a nonempty message, and optional plain-text label/value details.
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        oneOf:
                          - type: array
                            items:
                              type: object
                          - type: object
                            required:
                              - action
                            properties:
                              action:
                                type: string
                                enum: [proceed]
                          - type: object
                            required:
                              - action
                              - reason
                              - message
                            properties:
                              action:
                                type: string
                                enum: [confirm]
                              reason:
                                type: string
                                enum: [warning, unavailable]
                              message:
                                type: string
                                minLength: 1
                              details:
                                type: array
                                items:
                                  type: object
                                  required:
                                    - label
                                    - value
                                  properties:
                                    label:
                                      type: string
                                    value:
                                      type: string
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
            model = self.estimate_model_schema.load(request.json)
        except ValidationError as error:
            return self.response_400(message=error.messages)

        command = QueryEstimationCommand(model)
        result = command.run()
        return self.response(200, result=result)

    @expose("/warning/", methods=("POST",))
    @protect()
    @permission_name("execute_sql_query")
    @statsd_metrics
    @requires_json
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.query_warning",
        log_to_statsd=False,
    )
    def query_warning(self) -> Response:
        """Assess SQL for the connection's configured warning audience.
        ---
        post:
          summary: Check for advisory warnings before executing SQL
          description: >-
            Requires SQL execution permission and access to the queried data.
            Users outside the connection's warning audience receive proceed
            without an assessment. This endpoint does not execute the submitted
            query or grant access to manual estimation.
          requestBody:
            required: true
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/QueryWarningSchema'
          responses:
            200:
              description: Advisory decision, not authorization to execute SQL
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      prepared_query_id:
                        type: string
                        format: uuid
                        description: Owned execution preparation identifier
                      result:
                        oneOf:
                          - type: object
                            required:
                              - action
                            properties:
                              action:
                                type: string
                                enum: [proceed]
                          - type: object
                            required:
                              - action
                              - reason
                              - message
                            properties:
                              action:
                                type: string
                                enum: [confirm]
                              reason:
                                type: string
                                enum: [warning, unavailable]
                              message:
                                type: string
                                minLength: 1
                              details:
                                type: array
                                items:
                                  type: object
                                  required:
                                    - label
                                    - value
                                  properties:
                                    label:
                                      type: string
                                    value:
                                      type: string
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
            model = self.warning_model_schema.load(request.json)
        except ValidationError as error:
            return self.response_400(message=error.messages)
        if execution := model.get("execution"):
            if execution.get("prepared_query_id"):
                return self.response_400(
                    message="Cannot prepare an existing preparation"
                )
            context = SqlJsonExecutionContext(execution)
            command = self._create_sql_json_command(context, None)
            try:
                return self.response(200, **command.prepare_warning())
            except SqlLabException as ex:
                return self.response(ex.status, errors=[ex.to_dict()])
        model["check_warning"] = True
        return self.response(200, result=QueryEstimationCommand(model).run())

    @expose("/warning/<client_id>", methods=("DELETE",))
    @protect()
    @permission_name("execute_sql_query")
    @statsd_metrics
    def discard_query_warning(self, client_id: str) -> Response:
        """Discard an owned preparation without cancelling an already dispatched query.
        ---
        delete:
          summary: Discard an unexecuted SQL Lab preparation
          parameters:
            - in: path
              name: client_id
              required: true
              schema:
                type: string
          responses:
            200:
              description: The owned preparation was discarded or no longer exists
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
        """
        from superset.sqllab.query_preparation import discard_preparation

        discard_preparation(client_id)
        return self.response(200)

    @expose("/format_sql/", methods=("POST",))
    @statsd_metrics
    @protect()
    @permission_name("read")
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.format",
        log_to_statsd=False,
    )
    def format_sql(self) -> FlaskResponse:
        """Format the SQL query.
        ---
        post:
          summary: Format SQL code
          requestBody:
            description: SQL query
            required: true
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/FormatQueryPayloadSchema'
          responses:
            200:
              description: Format SQL result
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        type: string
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
            model = self.format_model_schema.load(request.json)
            sql = model["sql"]
            template_params = model.get("template_params")
            database_id = model.get("database_id")
            database_engine = None

            # Process Jinja templates if template_params are provided
            if database_id is not None:
                database = DatabaseDAO.find_by_id(database_id)

                if database:
                    database_engine = database.db_engine_spec.engine

                    if template_params:
                        try:
                            template_params = (
                                json.loads(template_params)
                                if isinstance(template_params, str)
                                else template_params
                            )
                            if not isinstance(template_params, dict):
                                logger.warning(
                                    "template_params is not a dict: %s."
                                    " Skipping processing",
                                    type(template_params).__name__,
                                )
                                template_params = None
                            if template_params:
                                # Check access before rendering the Jinja
                                # template (mirrors the SQL Lab execute path).
                                security_manager.raise_for_access(
                                    database=database,
                                    sql=sql,
                                    template_params=template_params,
                                    force_dataset_match=True,
                                )
                                template_processor = get_template_processor(
                                    database=database
                                )
                                sql = template_processor.process_template(
                                    sql, **template_params
                                )
                        except json.JSONDecodeError:
                            logger.warning(
                                "Invalid template parameter %s. Skipping processing",
                                str(template_params),
                            )
                        except TemplateError as ex:
                            raise SupersetErrorException(
                                SupersetError(
                                    message=str(ex),
                                    error_type=SupersetErrorType.GENERIC_COMMAND_ERROR,
                                    level=ErrorLevel.ERROR,
                                ),
                                status=400,
                            ) from ex

            result = SQLScript(sql, model.get("engine", database_engine)).format()
            return self.response(200, result=result)
        except ValidationError as error:
            return self.response_400(message=error.messages)

    @expose("/export/<string:client_id>/")
    @protect()
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.export_csv",
        log_to_statsd=False,
    )
    def export_csv(self, client_id: str) -> CsvResponse:
        """Export the SQL query results to a CSV.
        ---
        get:
          summary: Export the SQL query results to a CSV
          parameters:
          - in: path
            schema:
              type: integer
            name: client_id
            description: The SQL query result identifier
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
              description: SQL query results
              content:
                text/csv:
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
            500:
              $ref: '#/components/responses/500'
        """
        if is_feature_enabled(
            "GRANULAR_EXPORT_CONTROLS"
        ) and not security_manager.can_access("can_export_data", "Superset"):
            return self.response_403()
        check_download_reason()  # 400 via the SupersetErrorException handler
        result = SqlResultExportCommand(client_id=client_id).run()

        query, data, row_count = result["query"], result["data"], result["count"]

        quoted_csv_name = parse.quote(query.name)
        response = CsvResponse(
            data, headers=generate_download_headers("csv", quoted_csv_name)
        )
        event_info = {
            "event_type": "data_export",
            "client_id": client_id,
            "row_count": row_count,
            "database": query.database.name,
            "catalog": query.catalog,
            "schema": query.schema,
            "sql": query.sql,
            "exported_format": "csv",
        }
        event_rep = repr(event_info)
        logger.debug(
            "CSV exported: %s", event_rep, extra={"superset_event": event_info}
        )
        return response

    @expose("/export_streaming/", methods=("POST",))
    @protect()
    @permission_name("export_csv")
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: (
            f"{self.__class__.__name__}.export_streaming_csv"
        ),
        log_to_statsd=False,
    )
    def export_streaming_csv(self) -> Response:
        """Export SQL query results using streaming for large datasets.
        ---
        post:
          summary: Export SQL query results to CSV with streaming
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
            description: Export parameters
            required: true
            content:
              application/x-www-form-urlencoded:
                schema:
                  type: object
                  properties:
                    client_id:
                      type: string
                      description: The SQL query result identifier
                    filename:
                      type: string
                      description: Optional filename for the export
                    expected_rows:
                      type: integer
                      description: Optional expected row count for progress tracking
          responses:
            200:
              description: Streaming CSV export
              content:
                text/csv:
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
            500:
              $ref: '#/components/responses/500'
        """
        if is_feature_enabled(
            "GRANULAR_EXPORT_CONTROLS"
        ) and not security_manager.can_access("can_export_data", "Superset"):
            return self.response_403()
        check_download_reason()  # 400 via the SupersetErrorException handler
        # Extract parameters from form data
        client_id = request.form.get("client_id")
        filename = request.form.get("filename")

        if not client_id:
            return self.response_400(message="client_id is required")

        expected_rows = None
        if expected_rows_str := request.form.get("expected_rows"):
            try:
                expected_rows = int(expected_rows_str)
            except (ValueError, TypeError):
                logger.warning("Invalid expected_rows value: %s", expected_rows_str)

        return self._create_streaming_csv_response(client_id, filename, expected_rows)

    def _create_streaming_csv_response(
        self,
        client_id: str,
        filename: str | None = None,
        expected_rows: int | None = None,
    ) -> Response:
        """Create a streaming CSV response for large SQL Lab result sets."""
        # Execute streaming command
        # TODO: Make chunk size configurable via SUPERSET_CONFIG
        chunk_size = 1024
        command = StreamingSqlResultExportCommand(client_id, chunk_size)
        command.validate()

        if filename:
            # Sanitize the user-supplied filename before it is used in the
            # Content-Disposition header (consistent with the generated-name
            # path below). secure_filename may reduce a name consisting entirely
            # of unsafe characters to an empty string, in which case we fall
            # back to the generated default.
            filename = secure_filename(filename) or None

        if not filename:
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            filename = secure_filename(f"sqllab_{client_id}_{timestamp}.csv")

        # Get the callable that returns the generator
        csv_generator_callable = command.run()

        # Get encoding from config
        encoding = app.config.get("CSV_EXPORT", {}).get("encoding", "utf-8")

        # Create response with streaming headers
        response = Response(
            # Call the callable to get generator
            encode_csv_stream(csv_generator_callable(), encoding),
            mimetype=f"text/csv; charset={encoding}",
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",  # Disable nginx buffering
            },
            direct_passthrough=False,  # Flask must iterate generator
        )

        # Force chunked transfer encoding
        response.implicit_sequence_conversion = False

        logger.info(
            "SQL Lab streaming CSV export started: client_id=%s, filename=%s",
            client_id,
            filename,
        )

        return response

    @expose("/results/")
    @protect()
    @statsd_metrics
    @parse_rison(sql_lab_get_results_schema)
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.get_results",
        log_to_statsd=False,
    )
    def get_results(self, **kwargs: Any) -> FlaskResponse:
        """Get the result of a SQL query execution.
        ---
        get:
          summary: Get the result of a SQL query execution
          parameters:
          - in: query
            name: q
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/sql_lab_get_results_schema'
          responses:
            200:
              description: SQL query execution result
              content:
                application/json:
                  schema:
                    $ref: '#/components/schemas/QueryExecutionResponseSchema'
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            404:
              $ref: '#/components/responses/404'
            410:
              $ref: '#/components/responses/410'
            500:
              $ref: '#/components/responses/500'
        """
        params = kwargs["rison"]
        key = params.get("key")
        rows = params.get("rows")
        result = SqlExecutionResultsCommand(key=key, rows=rows).run()

        # Using pessimistic json serialization since some database drivers can return
        # unserializeable types at times
        payload = json.dumps(
            result,
            default=json.pessimistic_json_iso_dttm_ser,
            ignore_nan=True,
        )
        return json_success(payload, 200)

    @expose("/execute/", methods=("POST",))
    @protect()
    @statsd_metrics
    @requires_json
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.get_results",
        log_to_statsd=False,
    )
    def execute_sql_query(self) -> FlaskResponse:
        """Execute a SQL query.
        ---
        post:
          summary: Execute a SQL query
          requestBody:
            description: SQL query and params
            required: true
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/ExecutePayloadSchema'
          responses:
            200:
              description: Query execution result
              content:
                application/json:
                  schema:
                    $ref: '#/components/schemas/QueryExecutionResponseSchema'
            202:
              description: Query execution result, query still running
              content:
                application/json:
                  schema:
                    $ref: '#/components/schemas/QueryExecutionResponseSchema'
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
            self.execute_model_schema.load(request.json)
        except ValidationError as error:
            return self.response_400(message=error.messages)

        try:
            log_params = {
                "user_agent": cast(Optional[str], request.headers.get("USER_AGENT"))
            }
            execution_context = SqlJsonExecutionContext(request.json)
            command = self._create_sql_json_command(execution_context, log_params)
            command_result: CommandResult = command.run()

            response_status = (
                202
                if command_result["status"] == SqlJsonExecutionStatus.QUERY_IS_RUNNING
                else 200
            )
            # return the execution result without special encoding
            return json_success(command_result["payload"], response_status)
        except SqlLabException as ex:
            payload = {"errors": [ex.to_dict()]}

            response_status = (
                403 if isinstance(ex, QueryIsForbiddenToAccessException) else ex.status
            )
            return self.response(response_status, **payload)

    @staticmethod
    def _create_sql_json_command(
        execution_context: SqlJsonExecutionContext, log_params: Optional[dict[str, Any]]
    ) -> ExecuteSqlCommand:
        query_dao = QueryDAO()
        sql_json_executor = SqlLabRestApi._create_sql_json_executor(
            execution_context, query_dao
        )
        execution_context_convertor = ExecutionContextConvertor()
        execution_context_convertor.set_max_row_in_display(
            int(app.config.get("DISPLAY_MAX_ROW"))
        )
        return ExecuteSqlCommand(
            execution_context,
            query_dao,
            DatabaseDAO(),
            CanAccessQueryValidatorImpl(),
            SqlQueryRenderImpl(get_template_processor),
            sql_json_executor,
            execution_context_convertor,
            app.config["SQLLAB_CTAS_NO_LIMIT"],
            log_params,
        )

    @staticmethod
    def _create_sql_json_executor(
        execution_context: SqlJsonExecutionContext, query_dao: QueryDAO
    ) -> SqlJsonExecutor:
        sql_json_executor: SqlJsonExecutor
        if execution_context.is_run_asynchronous():
            sql_json_executor = ASynchronousSqlJsonExecutor(query_dao, get_sql_results)
        else:
            sql_json_executor = SynchronousSqlJsonExecutor(
                query_dao,
                get_sql_results,
                app.config.get("SQLLAB_TIMEOUT"),
                is_feature_enabled("SQLLAB_BACKEND_PERSISTENCE"),
            )
        return sql_json_executor
