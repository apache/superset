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
from io import BytesIO
from typing import Any, Optional
from zipfile import ZipFile

from flask import current_app, request, Response
from flask_appbuilder.api import (
    expose,
    permission_name,
    protect,
    rison as parse_rison,
    safe,
)
from flask_appbuilder.hooks import before_request
from flask_appbuilder.models.sqla.interface import SQLAInterface
from flask_babel import gettext, ngettext
from marshmallow import ValidationError
from werkzeug.datastructures import FileStorage

from superset import is_feature_enabled, security_manager
from superset.commands.dashboard.exceptions import (
    DashboardAccessDeniedError,
    DashboardNotFoundError,
)
from superset.commands.importers.v1.utils import (
    get_contents_from_bundle,
    open_import_bundle,
)
from superset.commands.report.create import CreateReportScheduleCommand
from superset.commands.report.delete import DeleteReportScheduleCommand
from superset.commands.report.exceptions import (
    ReportConfigConflictError,
    ReportConfigUpdateFailedError,
    ReportScheduleCeleryNotConfiguredError,
    ReportScheduleCreateFailedError,
    ReportScheduleDeleteFailedError,
    ReportScheduleExecuteNowFailedError,
    ReportScheduleForbiddenError,
    ReportScheduleInvalidError,
    ReportScheduleNotFoundError,
    ReportScheduleUpdateFailedError,
)
from superset.commands.report.execute_now import ExecuteReportScheduleNowCommand
from superset.commands.report.export import ExportReportSchedulesCommand
from superset.commands.report.importers.dispatcher import (
    ImportReportSchedulesCommand,
)
from superset.commands.report.update import UpdateReportScheduleCommand
from superset.commands.report.update_config import UpdateReportConfigCommand
from superset.constants import MODEL_API_RW_METHOD_PERMISSION_MAP, RouteMethod
from superset.daos.dashboard import DashboardDAO
from superset.daos.report import ReportConfigDAO
from superset.databases.filters import DatabaseFilter
from superset.exceptions import SupersetException
from superset.extensions import event_logger
from superset.integrations.teams.destinations import list_teams_destinations
from superset.reports.filters import (
    ReportScheduleAllTextFilter,
    ReportScheduleFilter,
    ReportTargetChartFilter,
    ReportTargetDashboardFilter,
)
from superset.reports.models import ReportCreationMethod, ReportSchedule
from superset.reports.schemas import (
    get_delete_ids_schema,
    get_export_ids_schema,
    get_rendered_charts_schema,
    get_slack_channels_schema,
    openapi_spec_methods_override,
    ReportConfigImpactedSchema,
    ReportConfigurationSchema,
    ReportScheduleExecuteResponseSchema,
    ReportSchedulePostSchema,
    ReportSchedulePutSchema,
    ReportScheduleSubscribeSchema,
)
from superset.subjects.filters import FilterRelatedSubjects, subject_type_filter
from superset.tasks.types import FixedExecutor
from superset.time_range_limits.enforcement import report_rendered_chart_ids
from superset.time_range_limits.policy import (
    FEATURE_FLAG,
    TimeRangeLimitsUnavailableError,
)
from superset.utils.core import (
    parse_boolean_string,
    send_export_zip,
    write_zip_entry,
)
from superset.utils.slack import (
    get_channels_with_search,
    SlackChannelListingClientError,
)
from superset.views.base_api import (
    BaseSupersetModelRestApi,
    RelatedFieldFilter,
    requires_json,
    statsd_metrics,
    validate_feature_flags,
)
from superset.views.error_handling import json_error_response
from superset.views.filters import BaseFilterRelatedUsers, FilterRelatedUsers

logger = logging.getLogger(__name__)


class ReportScheduleRestApi(BaseSupersetModelRestApi):
    datamodel = SQLAInterface(ReportSchedule)

    def ensure_access_list_write_access(self, column_name: str) -> Optional[Response]:
        """Only admins may search users for the per-schedule executors."""
        if (
            column_name in {"run_as", "run_alert_query_as"}
            and not security_manager.is_admin()
        ):
            return self.response_403()
        return super().ensure_access_list_write_access(column_name)

    @before_request
    def ensure_alert_reports_enabled(self) -> Optional[Response]:
        if not is_feature_enabled("ALERT_REPORTS"):
            return self.response_404()
        return None

    include_route_methods = RouteMethod.REST_MODEL_VIEW_CRUD_SET | {
        RouteMethod.EXPORT,
        RouteMethod.IMPORT,
        RouteMethod.RELATED,
        "bulk_delete",
        "teams_destinations",
        "slack_channels",  # not using RouteMethod since locally defined
        "subscribe",
        "execute",  # not using RouteMethod since locally defined
        "get_configuration",
        "put_configuration",
        "rendered_charts",
    }
    class_permission_name = "ReportSchedule"
    method_permission_name = {
        **MODEL_API_RW_METHOD_PERMISSION_MAP,
        "get_configuration": "read",
        "teams_destinations": "read",
        "rendered_charts": "read",
        "put_configuration": "write",
    }
    resource_name = "report"
    allow_browser_login = True

    extra_fields_rel_fields = {
        **BaseSupersetModelRestApi.extra_fields_rel_fields,
        "created_by": ["email", "active"],
        "editors": ["type", "active", "secondary_label", "img"],
        "dashboard": ["published"],
        "run_as": ["email", "active"],
        "run_alert_query_as": ["email", "active"],
    }

    base_filters = [
        ["id", ReportScheduleFilter, lambda: []],
    ]

    show_columns = [
        "id",
        "active",
        "chart.id",
        "chart.slice_name",
        "chart.viz_type",
        "context_markdown",
        "creation_method",
        "crontab",
        "custom_width",
        "dashboard.dashboard_title",
        "dashboard.id",
        "database.database_name",
        "database.id",
        "description",
        "editors.id",
        "editors.label",
        "editors.type",
        "extra",
        "force_screenshot",
        "grace_period",
        "include_cta",
        "last_eval_dttm",
        "last_state",
        "last_value",
        "last_value_row_json",
        "log_retention",
        "name",
        "editors.id",
        "editors.label",
        "editors.type",
        "recipients.id",
        "recipients.recipient_config_json",
        "recipients.type",
        "report_format",
        "run_as_type",
        "run_alert_query_as_type",
        "run_alert_query_as.first_name",
        "run_alert_query_as.id",
        "run_alert_query_as.last_name",
        "run_as.first_name",
        "run_as.id",
        "run_as.last_name",
        "sql",
        "timezone",
        "type",
        "validator_config_json",
        "validator_type",
        "working_timeout",
        "email_subject",
        "retry_on_failure",
        "retry_max_attempts",
        "send_failed_reports",
        "retry_notify_owners",
        "retry_notify_recipients",
    ]
    show_select_columns = show_columns + [
        "chart.datasource_id",
        "chart.datasource_type",
    ]
    list_columns = [
        "active",
        "changed_by.first_name",
        "changed_by.last_name",
        "changed_on",
        "changed_on_delta_humanized",
        "chart_id",
        "created_by.first_name",
        "created_by.last_name",
        "created_on",
        "creation_method",
        "crontab",
        "crontab_humanized",
        "dashboard_id",
        "description",
        "editors.id",
        "editors.label",
        "editors.type",
        "extra",
        "id",
        "last_eval_dttm",
        "last_state",
        "name",
        "recipients.id",
        "recipients.type",
        "report_format",
        "run_as_type",
        "run_as.id",
        "timezone",
        "type",
        "retry_on_failure",
        "retry_max_attempts",
        "send_failed_reports",
        "retry_notify_owners",
        "retry_notify_recipients",
    ]
    add_columns = [
        "active",
        "chart",
        "context_markdown",
        "creation_method",
        "crontab",
        "custom_width",
        "dashboard",
        "database",
        "description",
        "editors",
        "extra",
        "force_screenshot",
        "grace_period",
        "include_cta",
        "log_retention",
        "name",
        "recipients",
        "report_format",
        "run_alert_query_as",
        "run_as",
        "run_as_type",
        "run_alert_query_as_type",
        "sql",
        "timezone",
        "type",
        "validator_config_json",
        "validator_type",
        "working_timeout",
        "retry_on_failure",
        "retry_max_attempts",
        "send_failed_reports",
        "retry_notify_owners",
        "retry_notify_recipients",
    ]
    edit_columns = add_columns
    add_model_schema = ReportSchedulePostSchema()
    edit_model_schema = ReportSchedulePutSchema()
    subscribe_schema = ReportScheduleSubscribeSchema()

    order_columns = [
        "active",
        "description",
        "created_by.first_name",
        "changed_by.first_name",
        "changed_on",
        "changed_on_delta_humanized",
        "created_on",
        "crontab",
        "last_eval_dttm",
        "name",
        "type",
        "crontab_humanized",
    ]
    search_columns = [
        "name",
        "active",
        "changed_by",
        "created_by",
        "editors",
        "type",
        "last_state",
        "creation_method",
        "dashboard_id",
        "chart_id",
    ]
    search_filters = {"name": [ReportScheduleAllTextFilter]}
    allowed_rel_fields = {
        "chart",
        "dashboard",
        "database",
        "created_by",
        "changed_by",
        "editors",
        "run_as",
        "run_alert_query_as",
    }

    base_related_field_filters = {
        # Narrower than ordinary chart/dashboard visibility: a scheduled report
        # renders as the deployment's configured executor, not as its author.
        "chart": [["id", ReportTargetChartFilter, lambda: []]],
        "dashboard": [["id", ReportTargetDashboardFilter, lambda: []]],
        "database": [["id", DatabaseFilter, lambda: []]],
        "created_by": [["id", BaseFilterRelatedUsers, lambda: []]],
        "changed_by": [["id", BaseFilterRelatedUsers, lambda: []]],
        "run_as": [["id", BaseFilterRelatedUsers, lambda: []]],
        "run_alert_query_as": [["id", BaseFilterRelatedUsers, lambda: []]],
        "editors": [
            [
                "type",
                subject_type_filter("SUBJECTS_RELATED_TYPES_ALERT_REPORTS"),
                lambda: [],
            ]
        ],
    }
    text_field_rel_fields = {
        "dashboard": "dashboard_title",
        "chart": "slice_name",
        "database": "database_name",
        "editors": "label",
    }
    related_field_filters = {
        "dashboard": "dashboard_title",
        "chart": "slice_name",
        "database": "database_name",
        "created_by": RelatedFieldFilter("first_name", FilterRelatedUsers),
        "changed_by": RelatedFieldFilter("first_name", FilterRelatedUsers),
        "run_as": RelatedFieldFilter("first_name", FilterRelatedUsers),
        "run_alert_query_as": RelatedFieldFilter("first_name", FilterRelatedUsers),
        "editors": RelatedFieldFilter("label", FilterRelatedSubjects),
    }

    apispec_parameter_schemas = {
        "get_delete_ids_schema": get_delete_ids_schema,
        "get_export_ids_schema": get_export_ids_schema,
        "get_slack_channels_schema": get_slack_channels_schema,
        "get_rendered_charts_schema": get_rendered_charts_schema,
    }
    openapi_spec_component_schemas = (
        ReportConfigurationSchema,
        ReportConfigImpactedSchema,
    )
    openapi_spec_tag = "Report Schedules"
    openapi_spec_methods = openapi_spec_methods_override

    configuration_schema = ReportConfigurationSchema()
    impacted_schedule_schema = ReportConfigImpactedSchema()

    @expose("/configuration/", methods=("GET",))
    @protect()
    @safe
    @permission_name("read")
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: (
            f"{self.__class__.__name__}.get_configuration"
        ),
        log_to_statsd=False,
    )
    def get_configuration(self) -> Response:
        """Get the global Alerts & Reports configuration.
        ---
        get:
          summary: Get the global Alerts & Reports configuration
          description: >-
            Returns the values in effect for every setting: the stored value when
            an admin saved one, otherwise the legacy application config or
            feature flag fallback.
          responses:
            200:
              description: Alerts & Reports configuration
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      default_executor:
                        type: string
                        nullable: true
                        description: >-
                          Fixed default execution account, visible only to admins.
                      result:
                        $ref: '#/components/schemas/ReportConfigurationSchema'
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            500:
              $ref: '#/components/responses/500'
        """
        config = ReportConfigDAO.get_effective_config()
        # Only disclose a fixed execution identity to administrators. Other
        # executor strategies depend on the schedule and cannot be named here.
        executors = current_app.config["ALERT_REPORTS_EXECUTORS"]
        default_executor = None
        if (
            security_manager.is_admin()
            and executors
            and isinstance(executors[0], FixedExecutor)
        ):
            default_executor = executors[0].username
        return self.response(
            200,
            result=self.configuration_schema.dump(config),
            default_executor=default_executor,
        )

    @expose("/configuration/", methods=("PUT",))
    @protect()
    @safe
    @permission_name("write")
    @statsd_metrics
    @requires_json
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: (
            f"{self.__class__.__name__}.put_configuration"
        ),
        log_to_statsd=False,
    )
    def put_configuration(self) -> Response:
        """Update the global Alerts & Reports configuration.
        ---
        put:
          summary: Update the global Alerts & Reports configuration
          description: >-
            Admin only. Absent fields keep their value and ``null`` clears a
            field without restoring its legacy fallback. Recipient restrictions
            and minimum intervals are validated against existing alerts/reports.
            When any conflicts, the configuration is not saved and the impacted
            schedules are returned.
          requestBody:
            description: Alerts & Reports configuration
            required: true
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/ReportConfigurationSchema'
          responses:
            200:
              description: Configuration updated
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        $ref: '#/components/schemas/ReportConfigurationSchema'
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            422:
              description: Existing schedules conflict with the configuration
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      message:
                        type: string
                      impacted_schedules:
                        type: array
                        items:
                          $ref: '#/components/schemas/ReportConfigImpactedSchema'
            500:
              $ref: '#/components/responses/500'
        """
        if not security_manager.is_admin():
            return self.response_403()
        try:
            item = self.configuration_schema.load(request.json)
        except ValidationError as error:
            return self.response_400(message=error.messages)
        try:
            config = UpdateReportConfigCommand(item).run()
            return self.response(200, result=self.configuration_schema.dump(config))
        except ReportConfigConflictError as ex:
            return self.response(
                422,
                message=str(ex),
                impacted_schedules=self.impacted_schedule_schema.dump(
                    ex.impacted_schedules, many=True
                ),
            )
        except ReportConfigUpdateFailedError as ex:
            logger.error(
                "Error updating the Alerts & Reports configuration: %s",
                str(ex),
                exc_info=True,
            )
            return self.response_422(message=str(ex))

    @expose("/<int:pk>", methods=("DELETE",))
    @protect()
    @safe
    @permission_name("delete")
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.delete",
        log_to_statsd=False,
    )
    def delete(self, pk: int) -> Response:
        """Delete a report schedule.
        ---
        delete:
          summary: Delete a report schedule
          parameters:
          - in: path
            schema:
              type: integer
            name: pk
            description: The report schedule pk
          responses:
            200:
              description: Item deleted
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      message:
                        type: string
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
            DeleteReportScheduleCommand([pk]).run()
            return self.response(200, message="OK")
        except ReportScheduleNotFoundError:
            return self.response_404()
        except ReportScheduleForbiddenError:
            return self.response_403()
        except ReportScheduleDeleteFailedError as ex:
            logger.error(
                "Error deleting report schedule %s: %s",
                self.__class__.__name__,
                str(ex),
                exc_info=True,
            )
            return self.response_422(message=str(ex))

    @expose("/subscribe", methods=("POST",))
    @protect()
    @statsd_metrics
    @permission_name("subscribe")
    @requires_json
    def subscribe(self) -> Response:
        """Subscribe the current user to a chart or dashboard report.
        ---
        post:
          summary: Subscribe to a chart or dashboard report
          description: >-
            Creates a report schedule locked to the authenticated user's email.
            ``creation_method`` is derived server-side from the payload
            (chart → charts, dashboard → dashboards). ``recipients`` are not
            accepted and are always set to the requesting user's email address.
          requestBody:
            description: Report schedule subscription schema
            required: true
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/{{self.__class__.__name__}}.post'
          responses:
            201:
              description: Report schedule subscription created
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
            item = self.subscribe_schema.load(request.json)
        except ValidationError as error:
            return self.response_400(message=error.messages)

        # Derive creation_method server-side from the payload
        if item.get("dashboard") is not None:
            item["creation_method"] = ReportCreationMethod.DASHBOARDS
        elif item.get("chart") is not None:
            item["creation_method"] = ReportCreationMethod.CHARTS
        else:
            return self.response_400(
                message={"_schema": ["Either chart or dashboard is required"]}
            )

        try:
            new_model = CreateReportScheduleCommand(item).run()
            return self.response(201, id=new_model.id, result=item)
        except ReportScheduleNotFoundError as ex:
            return self.response_400(message=str(ex))
        except ReportScheduleInvalidError as ex:
            return self.response_422(message=ex.normalized_messages())
        except ReportScheduleCreateFailedError as ex:
            logger.error(
                "Error creating report schedule %s: %s",
                self.__class__.__name__,
                str(ex),
                exc_info=True,
            )
            return self.response_422(message=str(ex))

    @expose("/", methods=("POST",))
    @protect()
    @statsd_metrics
    @permission_name("post")
    @requires_json
    def post(
        self,
    ) -> Response:
        """Create a new report schedule.
        ---
        post:
          summary: Create a new report schedule
          requestBody:
            description: Report Schedule schema
            required: true
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/{{self.__class__.__name__}}.post'
          responses:
            201:
              description: Report schedule added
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
            # normally this would be covered by a decorator, however
            # due to this model being formatted incorrectly the data
            # needed some manipulation.
            event_logger.log_with_context(
                action="ReportScheduleRestApi.post",
                dashboard_id=request.json.get("dashboard", None),
                chart_id=request.json.get("chart", None),
                report_format=request.json.get("report_format", None),
                active=request.json.get("active", None),
            )
        # This validates custom Schema with custom validations
        except ValidationError as error:
            return self.response_400(message=error.messages)
        try:
            new_model = CreateReportScheduleCommand(item).run()
            return self.response(201, id=new_model.id, result=item)
        except ReportScheduleNotFoundError as ex:
            return self.response_400(message=str(ex))
        except ReportScheduleInvalidError as ex:
            return self.response_422(message=ex.normalized_messages())
        except TimeRangeLimitsUnavailableError as ex:
            return json_error_response([ex.error], status=ex.status)
        except ReportScheduleCreateFailedError as ex:
            logger.error(
                "Error creating report schedule %s: %s",
                self.__class__.__name__,
                str(ex),
                exc_info=True,
            )
            return self.response_422(message=str(ex))

    @expose("/<int:pk>", methods=("PUT",))
    @protect()
    @safe
    @statsd_metrics
    @permission_name("put")
    @requires_json
    def put(self, pk: int) -> Response:
        """Update a report schedule.
        ---
        put:
          summary: Update a report schedule
          parameters:
          - in: path
            schema:
              type: integer
            name: pk
            description: The Report Schedule pk
          requestBody:
            description: Report Schedule schema
            required: true
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/{{self.__class__.__name__}}.put'
          responses:
            200:
              description: Report Schedule changed
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      id:
                        type: number
                      result:
                        $ref: '#/components/schemas/{{self.__class__.__name__}}.put'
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
            # normally this would be covered by a decorator, however
            # due to this model being formatted incorrectly the data
            # needed some manipulation.
            event_logger.log_with_context(
                action="ReportScheduleRestApi.put",
                dashboard_id=request.json.get("dashboard", None),
                chart_id=request.json.get("chart", None),
                report_format=request.json.get("report_format", None),
                active=request.json.get("active", None),
            )
        # This validates custom Schema with custom validations
        except ValidationError as error:
            return self.response_400(message=error.messages)
        try:
            new_model = UpdateReportScheduleCommand(pk, item).run()
            return self.response(200, id=new_model.id, result=item)
        except ReportScheduleNotFoundError:
            return self.response_404()
        except ReportScheduleInvalidError as ex:
            return self.response_422(message=ex.normalized_messages())
        except TimeRangeLimitsUnavailableError as ex:
            return json_error_response([ex.error], status=ex.status)
        except ReportScheduleForbiddenError:
            return self.response_403()
        except ReportScheduleUpdateFailedError as ex:
            logger.error(
                "Error updating report %s: %s",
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
        """Bulk delete report schedules.
        ---
        delete:
          summary: Bulk delete report schedules
          parameters:
          - in: query
            name: q
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/get_delete_ids_schema'
          responses:
            200:
              description: Report Schedule bulk delete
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
            DeleteReportScheduleCommand(item_ids).run()
            return self.response(
                200,
                message=ngettext(
                    "Deleted %(num)d report schedule",
                    "Deleted %(num)d report schedules",
                    num=len(item_ids),
                ),
            )
        except ReportScheduleNotFoundError:
            return self.response_404()
        except ReportScheduleForbiddenError:
            return self.response_403()
        except ReportScheduleDeleteFailedError as ex:
            return self.response_422(message=str(ex))

    @expose("/teams_destinations/", methods=("GET",))
    @protect()
    @safe
    @statsd_metrics
    def teams_destinations(self) -> Response:
        """List approved Teams destinations using Reports read permissions.
        ---
        get:
          summary: List approved Teams alert destinations
          responses:
            200:
              description: Approved destinations and installation availability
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
                            key:
                              type: string
                            label:
                              type: string
                            available:
                              type: boolean
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
        """
        return self.response(200, result=list_teams_destinations())

    @expose("/rendered_charts/", methods=("GET",))
    @validate_feature_flags([FEATURE_FLAG])
    @protect()
    @parse_rison(get_rendered_charts_schema)
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: (
            f"{self.__class__.__name__}.rendered_charts"
        ),
        log_to_statsd=False,
    )
    def rendered_charts(self, **kwargs: Any) -> Response:
        """List the charts of a dashboard a report renders.
        ---
        get:
          summary: List the charts of a dashboard a report renders
          description: >-
            Splits the dashboard's charts into those a report with the given
            dashboard state (anchor, hash, activeTabs) renders and those it
            doesn't, as a report save checks the report's time range filters.
          parameters:
          - in: query
            name: q
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/get_rendered_charts_schema'
          responses:
            200:
              description: The chart ids the report renders and hides
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        type: object
                        properties:
                          rendered:
                            type: array
                            items:
                              type: integer
                          hidden:
                            type: array
                            items:
                              type: integer
                          unplaced_rendered:
                            type: boolean
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            404:
              $ref: '#/components/responses/404'
        """
        params = kwargs["rison"]
        try:
            dashboard = DashboardDAO.get_by_id_or_slug(str(params["dashboard_id"]))
        except DashboardAccessDeniedError:
            return self.response_403()
        except DashboardNotFoundError:
            return self.response_404()
        result = report_rendered_chart_ids(
            dashboard,
            params.get("dashboard_state"),
            is_feature_enabled("ALERT_REPORT_TABS"),
        )
        return self.response(200, result=result)

    @expose("/slack_channels/", methods=("GET",))
    @protect()
    @parse_rison(get_slack_channels_schema)
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: (
            f"{self.__class__.__name__}.slack_channels"
        ),
        log_to_statsd=False,
    )
    def slack_channels(self, **kwargs: Any) -> Response:
        """Get slack channels.
        ---
        get:
          summary: Get slack channels
          description: Get slack channels
          parameters:
            - in: query
              name: q
              content:
                application/json:
                  schema:
                    $ref: '#/components/schemas/get_slack_channels_schema'
          responses:
            200:
              description: Slack channels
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
                            id:
                              type: string
                            name:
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
            params = kwargs.get("rison", {})
            search_string = params.get("search_string")
            types = params.get("types", [])
            exact_match = params.get("exact_match", False)
            force = params.get("force", False)
            page = params.get("page")
            page_size = params.get("page_size")
            channels = get_channels_with_search(
                search_string=search_string,
                types=types,
                exact_match=exact_match,
                force=force,
            )
            # Paginate at the API layer so large workspaces (tens of thousands of
            # channels) never ship the full list to the browser at once. The
            # filtered set is served from the warm cache, so slicing is cheap.
            count = len(channels)
            if page is not None and page_size is not None:
                start = page * page_size
                channels = channels[start : start + page_size]
            return self.response(200, count=count, result=channels)
        except SlackChannelListingClientError as ex:
            # Permanent token/client-setup failures are expected, already-handled
            # noise (e.g. a revoked bot token), so log at WARNING to keep error
            # monitoring clear of an actionable-looking signal.
            logger.warning("Error fetching slack channels %s", str(ex))
            return self.response_422(message=str(ex))
        except SupersetException as ex:
            # Transient listing failures (rate limits, transport errors) mean
            # Slack is unavailable, so keep ERROR to preserve an actionable signal.
            logger.error("Error fetching slack channels %s", str(ex))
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
        """Download multiple alert/report schedules as YAML files.
        ---
        get:
          summary: Download multiple alert/report schedules as YAML files
          parameters:
          - in: query
            name: q
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/get_export_ids_schema'
          responses:
            200:
              description: Report schedule export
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
            422:
              $ref: '#/components/responses/422'
            500:
              $ref: '#/components/responses/500'
        """
        requested_ids = kwargs["rison"]
        timestamp = datetime.now().strftime("%Y%m%dT%H%M%S")
        root = f"report_export_{timestamp}"
        filename = f"{root}.zip"
        buf = BytesIO()
        with ZipFile(buf, "w") as bundle:
            try:
                for file_name, file_content in ExportReportSchedulesCommand(
                    requested_ids
                ).run():
                    write_zip_entry(
                        bundle, f"{root}/{file_name}", file_content().encode()
                    )
            except ReportScheduleNotFoundError:
                return self.response_404()
        buf.seek(0)
        return send_export_zip(buf, filename)

    @expose("/import/", methods=("POST",))
    @protect()
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.import_",
        log_to_statsd=False,
    )
    def import_(self) -> Response:
        """Import alert/report schedules from a ZIP file.

        Imported schedules are always created inactive, so importing a
        bundle never starts sending notifications by surprise.
        ---
        post:
          summary: Import alert/report schedules from a ZIP file
          requestBody:
            required: true
            content:
              multipart/form-data:
                schema:
                  type: object
                  properties:
                    formData:
                      type: string
                      format: binary
                    overwrite:
                      type: string
                    ignore_unknown_fields:
                      description: >-
                        skip fields this Superset version doesn't recognise;
                        skipped fields are returned in `warnings`
                      type: boolean
          responses:
            200:
              description: Report schedule imported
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
        if not upload or not isinstance(upload, FileStorage):
            return self.response_400()
        with open_import_bundle(upload) as bundle:
            contents = get_contents_from_bundle(bundle)
        if not contents:
            raise ValidationError(
                "No valid report schedule files found in the uploaded zip"
            )
        overwrite = request.form.get("overwrite") == "true"
        ignore_unknown_fields = parse_boolean_string(
            request.form.get("ignore_unknown_fields", "false")
        )
        command = ImportReportSchedulesCommand(
            contents,
            overwrite=overwrite,
            ignore_unknown_fields=ignore_unknown_fields,
        )
        command.run()
        return self.response(
            200,
            message="Report schedule imported successfully",
            warnings=command.warnings,
        )

    @expose("/<int:pk>/execute", methods=("POST",))
    @protect()
    @safe
    @permission_name("execute")
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.execute",
        log_to_statsd=False,
    )
    def execute(self, pk: int) -> Response:
        """Execute a report schedule immediately.
        ---
        post:
          summary: Execute a report schedule immediately
          parameters:
          - in: path
            schema:
              type: integer
            name: pk
            description: The report schedule pk
          responses:
            200:
              description: Report schedule execution started
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      execution_id:
                        type: string
                        description: UUID to track the execution status
                      message:
                        type: string
                        description: Success message
            403:
              $ref: '#/components/responses/403'
            404:
              $ref: '#/components/responses/404'
            422:
              $ref: '#/components/responses/422'
            500:
              $ref: '#/components/responses/500'
            503:
              description: Celery backend not configured
        """
        try:
            execution_id = ExecuteReportScheduleNowCommand(pk).run()
            response_schema = ReportScheduleExecuteResponseSchema()
            return self.response(
                200,
                **response_schema.dump(
                    {
                        "execution_id": execution_id,
                        "message": gettext(
                            "Report schedule execution started successfully"
                        ),
                    }
                ),
            )
        except ReportScheduleNotFoundError:
            return self.response_404()
        except ReportScheduleForbiddenError:
            return self.response_403()
        except ReportScheduleCeleryNotConfiguredError as ex:
            logger.error(
                "Celery backend not configured for report schedule execution: %s",
                str(ex),
            )
            return self.response(503, message=str(ex))
        except ReportScheduleExecuteNowFailedError as ex:
            logger.error(
                "Error executing report schedule %s: %s",
                self.__class__.__name__,
                str(ex),
                exc_info=True,
            )
            return self.response_422(message=str(ex))
