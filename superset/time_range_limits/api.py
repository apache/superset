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

import dataclasses
import logging
from datetime import datetime
from typing import Any, TYPE_CHECKING

from flask import current_app, g, request, Response
from flask_appbuilder.api import expose, protect, safe
from flask_babel import gettext as _
from marshmallow import ValidationError
from werkzeug.exceptions import HTTPException

from superset import security_manager
from superset.charts.schemas import ChartDataQueryContextSchema
from superset.commands.chart.exceptions import (
    TimeRangeAmbiguousError,
    TimeRangeParseFailError,
)
from superset.commands.exceptions import CommandException, CommandInvalidError
from superset.common.utils.time_range_utils import (
    get_dataset_now,
    get_dataset_parser_now,
    get_dataset_zone,
    load_optional_datasource,
)
from superset.daos.exceptions import DatasourceNotFound
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import (
    QueryObjectValidationError,
    SupersetErrorException,
    SupersetErrorsException,
)
from superset.extensions import event_logger
from superset.time_range_limits.enforcement import (
    is_non_temporal_query_context,
    request_date_ranges,
    RequestRanges,
    SourcedRange,
)
from superset.time_range_limits.notice import acknowledge_editor_notice
from superset.time_range_limits.policy import (
    bound_payload,
    check_time_ranges,
    CheckedRange,
    date_range_failures,
    failure_payload,
    FEATURE_FLAG,
    global_limits_payload,
    midnight,
    naive_bound,
    parse_check_levels,
    resolve_time_range_limits,
    ResolvedTimeRangeLimits,
    server_timezone,
    TimeRangeLimitsInvalidError,
    TimeRangeLimitsUnavailableError,
    unavailable_error,
    without_stored_value,
)
from superset.time_range_limits.schemas import (
    ChartRangesRequestSchema,
    ChartRangesResponseSchema,
    TimeRangeCheckRequestSchema,
    TimeRangeCheckResponseSchema,
    TimeRangeLimitsResponseSchema,
)
from superset.utils.core import DatasourceType, error_msg_from_exception, get_user_id
from superset.utils.date_parser import get_since_until, reference_now
from superset.utils.dates import repeated_bound_offsets
from superset.utils.error_sanitization import sanitize_superset_errors
from superset.views.base_api import (
    BaseSupersetApi,
    statsd_metrics,
    validate_feature_flags,
)
from superset.views.error_handling import (
    get_error_level_from_status,
    json_error_response,
)

if TYPE_CHECKING:
    from zoneinfo import ZoneInfo

    from superset.explorables.base import Explorable

logger = logging.getLogger(__name__)


class TimeRangeLimitsRestApi(BaseSupersetApi):
    method_permission_name = {"get": "read"}
    allow_browser_login = True
    class_permission_name = "TimeRangeLimits"
    resource_name = "time_range_limits"
    openapi_spec_tag = "Time Range Limits"
    openapi_spec_component_schemas = (TimeRangeLimitsResponseSchema,)

    @expose("/", methods=("GET",))
    @validate_feature_flags([FEATURE_FLAG])
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.get",
        log_to_statsd=True,
    )
    def get(self) -> Response:
        """
        Get the global time range limits and the time grains a rule may use.
        ---
        get:
          summary: Get the global time range limits
          responses:
            200:
              description: The global time range limits
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        $ref: '#/components/schemas/TimeRangeLimitsResponseSchema'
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
            return self.response(200, result=global_limits_payload())
        except TimeRangeLimitsUnavailableError as ex:
            return json_error_response([ex.error], status=ex.status)


def _errors(errors: list[SupersetError]) -> dict[str, Any]:
    return {
        "errors": [
            dataclasses.asdict(error) for error in sanitize_superset_errors(errors)
        ]
    }


def _chart_data_error(ex: Exception) -> tuple[int, dict[str, Any]]:
    """
    The status and JSON body ``POST /api/v1/chart/data`` answers when building or
    checking its query context raises ``ex``: its own mapping, then the JSON of
    the app's error handlers.
    """
    if isinstance(ex, DatasourceNotFound):
        return 404, {"message": "Not found"}
    if isinstance(ex, QueryObjectValidationError):
        return 400, {"message": ex.message}
    if isinstance(ex, ValidationError):
        return 400, {
            "message": _(
                "Request is incorrect: %(error)s", error=ex.normalized_messages()
            )
        }
    if isinstance(ex, SupersetErrorException):
        return ex.status, _errors([ex.error])
    if isinstance(ex, SupersetErrorsException):
        return ex.status, _errors(ex.errors)
    if isinstance(ex, CommandException):
        return ex.status, _errors(
            [
                SupersetError(
                    message=ex.message,
                    error_type=SupersetErrorType.GENERIC_COMMAND_ERROR,
                    level=get_error_level_from_status(ex.status),
                    extra=ex.normalized_messages()
                    if isinstance(ex, CommandInvalidError)
                    else {},
                )
            ]
        )
    status = (ex.code or 500) if isinstance(ex, HTTPException) else 500
    return status, _errors(
        [
            SupersetError(
                message=error_msg_from_exception(ex),
                error_type=SupersetErrorType.GENERIC_BACKEND_ERROR,
                level=ErrorLevel.ERROR,
            )
        ]
    )


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _range(
    query_index: int, sourced: SourcedRange, zone: ZoneInfo | None
) -> dict[str, Any]:
    since, until, offset, origins = sourced
    return {
        "since": _iso(since),
        "until": _iso(until),
        **repeated_bound_offsets(since, until, zone),
        "time_offset": offset,
        "source": [
            {"kind": kind, "query_index": query_index, "index": index}
            for kind, index in origins
        ]
        or None,
    }


def _answer(
    key: Any,
    found: RequestRanges,
    datasource: Explorable,
    *,
    non_temporal: bool = False,
) -> dict[str, Any]:
    if found.dashboard_unreadable:
        return _error_answer(
            key,
            503,
            _errors([unavailable_error(source="dashboard", field="dashboardId")]),
        )
    zone = get_dataset_zone(datasource)
    return {
        "key": key,
        "status": "ok",
        "ranges": [_range(index, sourced, zone) for index, sourced in found.ranges],
        "dataset_id": datasource.id
        if datasource.type == DatasourceType.TABLE
        else None,
        "dashboard_id": found.dashboard.id if found.dashboard is not None else None,
        **({"non_temporal": True} if non_temporal else {}),
    }


def _error_answer(key: Any, status: int, body: dict[str, Any]) -> dict[str, Any]:
    return {"key": key, "status": "error", "error": {"status": status, "body": body}}


def _modern_ranges(key: Any, body: Any) -> tuple[dict[str, Any], Explorable | None]:
    """
    One modern chart's answer: its query context built and its access checked
    as ``POST /api/v1/chart/data`` does (``QueryContextProcessor.raise_for_access``
    up to the time range limits check), then its ranges. With the answer, the
    datasource the ranges were read on, ``None`` when it couldn't be read.
    """
    try:
        try:
            query_context = ChartDataQueryContextSchema().load(body)
        except KeyError as ex:
            raise ValidationError("Request is incorrect") from ex
        datasource = query_context.datasource
        if datasource.type == DatasourceType.QUERY:
            security_manager.raise_for_access(query=datasource, allow_editorship=False)
        else:
            security_manager.raise_for_access(query_context=query_context)
        for query in query_context.queries:
            query.validate()
        found = request_date_ranges(query_context)
        non_temporal = (
            not found.dashboard_unreadable
            and not found.ranges
            and is_non_temporal_query_context(query_context)
        )
    except Exception as ex:  # pylint: disable=broad-except
        logger.info("Chart ranges of %s not read", key, exc_info=True)
        return _error_answer(key, *_chart_data_error(ex)), None
    return _answer(key, found, datasource, non_temporal=non_temporal), datasource


_OPEN_TIME_FILTER_RANGE: dict[str, Any] = {
    "since": None,
    "until": None,
    "time_offset": None,
    "source": [{"kind": "time_range", "query_index": 0, "index": None}],
}


def _judged_limits(
    answer: dict[str, Any],
    levels: dict[str, Any],
    now: datetime,
    zone: ZoneInfo | None,
) -> ResolvedTimeRangeLimits | None:
    """
    The limits the query check holds one chart to: the global policy, the
    policy of the chart's dataset, and the dashboard's only when the server
    applies it. ``None`` when no level sets a rule. Raises
    ``TimeRangeLimitsInvalidError`` when a level can't be used.
    """
    dataset = next(
        (
            item
            for item in levels["datasets"]
            if answer["dataset_id"] is not None and item["id"] == answer["dataset_id"]
        ),
        None,
    )
    if dataset is not None and dataset.get("error"):
        raise TimeRangeLimitsInvalidError("The dataset's policy can't be loaded")
    chart_levels = [
        {"source": "global", "policy": levels["global_"]},
        {"source": "dataset", "policy": dataset["policy"] if dataset else None},
    ]
    if answer["dashboard_id"] is not None:
        chart_levels.append({"source": "dashboard", "policy": levels["dashboard"]})
    return resolve_time_range_limits(parse_check_levels(chart_levels), now, zone)


def _parse(chart_range: dict[str, Any], bound: str) -> datetime | None:
    """A bound of one of ``_range``'s answers, on the pass its offset names."""
    if not (value := chart_range[bound]):
        return None
    return datetime.fromisoformat(value + chart_range.get(f"{bound}_offset", ""))


def _judge(
    answer: dict[str, Any],
    levels: dict[str, Any],
    now: datetime,
    *,
    open_time_filter: bool,
    explore: bool,
    zone: ZoneInfo | None = None,
) -> dict[str, Any]:
    """
    One chart's ranges judged as the query check would: every failure of every
    range, in order. A range open at both ends that fails first is
    ``unbounded``, any other failure ``invalid``. An open Time Range filter
    adds an open range first. ``explore`` words an open range as Explore does.
    """
    if answer.get("non_temporal"):
        return {"judgement": {"status": "valid"}, "limits": {"earliest_start": None}}
    unavailable = {
        "judgement": {"status": "unavailable"},
        "limits": {"earliest_start": None},
    }
    try:
        limits = _judged_limits(answer, levels, now, zone)
    except TimeRangeLimitsInvalidError:
        return unavailable
    if limits is None:
        return {"judgement": {"status": "valid"}, "limits": {"earliest_start": None}}
    ranges = [_OPEN_TIME_FILTER_RANGE] if open_time_filter else []
    ranges += answer["ranges"]
    failures: list[dict[str, Any]] = []
    try:
        for chart_range in ranges:
            failures += [
                {**failure_payload(failure), "range": chart_range}
                for failure in date_range_failures(
                    _parse(chart_range, "since"),
                    _parse(chart_range, "until"),
                    limits,
                    time_offset=chart_range["time_offset"],
                    dashboard_id=answer["dashboard_id"],
                    filter_preview=explore,
                )
            ]
    except ValueError:
        return unavailable
    judged_limits = {"earliest_start": bound_payload(limits.earliest_start, end=False)}
    if not failures:
        return {"judgement": {"status": "valid"}, "limits": judged_limits}
    first = failures[0]
    both_open = first["range"]["since"] is None and first["range"]["until"] is None
    status = (
        "unbounded" if first["reason"] == "UNBOUNDED_RANGE" and both_open else "invalid"
    )
    return {
        "judgement": {"status": status, "failures": failures},
        "limits": judged_limits,
    }


class ChartRangesRestApi(BaseSupersetApi):
    """The time ranges chart data requests will be checked against, on the
    chart data route's own permission."""

    method_permission_name = {"chart_ranges": "read"}
    allow_browser_login = True
    class_permission_name = "Chart"
    resource_name = "time_range_limits"
    openapi_spec_tag = "Time Range Limits"
    openapi_spec_component_schemas = (
        ChartRangesRequestSchema,
        ChartRangesResponseSchema,
    )

    @expose("/chart_ranges/", methods=("POST",))
    @validate_feature_flags([FEATURE_FLAG])
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.chart_ranges",
        log_to_statsd=False,
    )
    def chart_ranges(self) -> Response:
        """
        Get the time ranges each chart's data request will be checked against.
        ---
        post:
          summary: Get the time ranges of chart data requests, without running them
          description: >-
            Each entry is the body a chart sends to its data route. Each chart
            gets its ranges, as the time range limits check of that route
            reads them, or the status and body that route answers with. With
            the caller's policies in `levels`, each chart also gets its
            judgement and the earliest start it allows. No query runs.
          requestBody:
            required: true
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/ChartRangesRequestSchema'
          responses:
            200:
              description: Each chart's ranges or error, and the server clock
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        $ref: '#/components/schemas/ChartRangesResponseSchema'
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            404:
              $ref: '#/components/responses/404'
        """
        body = request.get_json(silent=True)
        if body is None:
            return self.response_400(message=_("Request is not JSON"))
        try:
            data = ChartRangesRequestSchema().load(body)
        except ValidationError as error:
            return self.response_400(message=error.messages)
        entries = [entry if isinstance(entry, dict) else {} for entry in data["charts"]]
        read = [
            _modern_ranges(entry.get("key"), entry.get("query_context"))
            for entry in entries
        ]
        answers = [answer for answer, _datasource in read]
        # Read after every range is built, as the query check reads it after its
        # ranges, so the call's own run time never breaks a look-forward bound.
        now = datetime.now()
        if (levels := data.get("levels")) is not None:
            for entry, (answer, datasource) in zip(entries, read, strict=True):
                if answer["status"] == "ok":
                    answer.update(
                        _judge(
                            answer,
                            levels,
                            # The query check measures a dataset with a timezone
                            # from that zone's clock, as its ranges are on it.
                            get_dataset_now(datasource) or now,
                            open_time_filter=entry.get("open_time_filter") is True,
                            explore=entry.get("wording") == "explore",
                            zone=get_dataset_zone(datasource),
                        )
                    )
        return self.response(
            200,
            result={
                "now": now.isoformat(),
                "today": midnight(now).isoformat(),
                "timezone": server_timezone(now),
                "charts": answers,
            },
        )


def _checked_range(
    key: str,
    time_range: str,
    now: datetime | None = None,
    zone: ZoneInfo | None = None,
) -> CheckedRange:
    """One range resolved as ``/api/v1/time_range/`` resolves it, or its error."""
    try:
        with reference_now(now):
            since, until = get_since_until(
                relative_start=current_app.config["DEFAULT_RELATIVE_START_TIME"],
                relative_end=current_app.config["DEFAULT_RELATIVE_END_TIME"],
                time_range=time_range,
            )
        since, until = naive_bound(since, zone), naive_bound(until, zone)
    except (
        ValueError,
        OverflowError,
        TimeRangeParseFailError,
        TimeRangeAmbiguousError,
    ) as error:
        return CheckedRange(
            key, error=_("Unexpected time range: %(error)s", error=error)
        )
    return CheckedRange(key, since, until)


class TimeRangeCheckRestApi(BaseSupersetApi):
    """Check time ranges against the limits a caller holds, on the permission
    of ``/api/v1/time_range/``."""

    method_permission_name = {"check": "time_range"}
    allow_browser_login = True
    class_permission_name = "Api"
    resource_name = "time_range_limits"
    openapi_spec_tag = "Time Range Limits"
    openapi_spec_component_schemas = (
        TimeRangeCheckRequestSchema,
        TimeRangeCheckResponseSchema,
    )

    @expose("/check/", methods=("POST",))
    @validate_feature_flags([FEATURE_FLAG])
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.check",
        log_to_statsd=False,
    )
    def check(self) -> Response:
        """
        Check time ranges against time range limits.
        ---
        post:
          summary: Check time ranges against time range limits
          description: >-
            Resolves each time range as /api/v1/time_range/ does and checks it
            against the policy levels in the request. Returns the resolved
            limits with their words, and every rule each range breaks, with
            its message. Reads no stored policy; the chart data check stays
            the one that refuses a query.
          requestBody:
            required: true
            content:
              application/json:
                schema:
                  $ref: '#/components/schemas/TimeRangeCheckRequestSchema'
          responses:
            200:
              description: The limits, each range's answer and the server clock
              content:
                application/json:
                  schema:
                    type: object
                    properties:
                      result:
                        $ref: '#/components/schemas/TimeRangeCheckResponseSchema'
            400:
              $ref: '#/components/responses/400'
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            404:
              $ref: '#/components/responses/404'
        """
        body = request.get_json(silent=True)
        if body is None:
            return self.response_400(message=_("Request is not JSON"))
        try:
            data = TimeRangeCheckRequestSchema().load(body)
        except ValidationError as error:
            return self.response_400(message=error.messages)
        datasource = None
        if (requested := data.get("datasource")) is not None:
            try:
                datasource = load_optional_datasource(
                    requested.get("id"), requested.get("type")
                )
            except QueryObjectValidationError as error:
                return self.response_400(message=error.message)
            except DatasourceNotFound:
                return self.response_404()
        parser_now = (
            get_dataset_parser_now(datasource) if datasource is not None else None
        )
        zone = get_dataset_zone(datasource) if datasource is not None else None
        ranges = [
            _checked_range(entry["key"], entry["time_range"], parser_now, zone)
            for entry in data["ranges"]
        ]
        # Read after every range is resolved, as chart_ranges does, so the
        # call's own run time never breaks a look-forward bound.
        now = (
            get_dataset_now(datasource) or datetime.now()
            if datasource is not None
            else datetime.now()
        )
        timezone = zone.key if zone is not None else None
        return self.response(
            200,
            result=check_time_ranges(
                data["levels"],
                ranges,
                now,
                on_dashboard=data["on_dashboard"],
                timezone=timezone,
                zone=zone,
            ),
        )


class EditorNoticeRestApi(BaseSupersetApi):
    """Acknowledge the time range limits notice, on the dashboard read
    permission every dashboard editor has."""

    method_permission_name = {"put_notice": "read"}
    allow_browser_login = True
    class_permission_name = "Dashboard"
    resource_name = "time_range_limits"
    openapi_spec_tag = "Time Range Limits"

    @expose("/notice/", methods=("PUT",))
    @validate_feature_flags([FEATURE_FLAG])
    @protect()
    @safe
    @statsd_metrics
    @event_logger.log_this_with_context(
        action=lambda self, *args, **kwargs: f"{self.__class__.__name__}.put_notice",
        log_to_statsd=False,
    )
    def put_notice(self) -> Response:
        """
        Acknowledge the time range limits notice.
        ---
        put:
          summary: Acknowledge the time range limits notice
          description: >-
            Stores the current global time range limits as the ones the
            current user acknowledged, so their editor notice hides until the
            limits get stricter. The request body is ignored.
          responses:
            200:
              description: The limits are acknowledged
              content:
                application/json:
                  schema:
                    type: object
            401:
              $ref: '#/components/responses/401'
            403:
              $ref: '#/components/responses/403'
            404:
              $ref: '#/components/responses/404'
            503:
              $ref: '#/components/responses/503'
        """
        user_id = get_user_id()
        if security_manager.is_guest_user() or g.user.is_anonymous or user_id is None:
            return self.response_403()
        try:
            acknowledge_editor_notice(user_id)
        except TimeRangeLimitsUnavailableError as ex:
            return json_error_response(
                [without_stored_value(ex.error)], status=ex.status
            )
        return self.response(200)
