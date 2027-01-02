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

import inspect
from typing import Any, TYPE_CHECKING

from flask import request
from flask_appbuilder import expose
from flask_appbuilder.api import rison as parse_rison
from flask_appbuilder.security.decorators import has_access_api
from flask_babel import lazy_gettext as _

from superset import event_logger
from superset.commands.chart.exceptions import (
    ChartNotFoundError,
    TimeRangeAmbiguousError,
    TimeRangeParseFailError,
)
from superset.common.utils.time_range_utils import (
    get_dataset_parser_now,
    get_dataset_zone,
    get_since_until_from_time_range,
    load_optional_datasource,
)
from superset.daos.chart import ChartDAO
from superset.daos.datasource import DatasourceDAO
from superset.daos.exceptions import DatasourceNotFound
from superset.exceptions import QueryObjectValidationError
from superset.legacy import update_time_range
from superset.superset_typing import FlaskResponse
from superset.utils import json
from superset.utils.dates import repeated_bound_offsets
from superset.utils.error_sanitization import redact_sensitive_query_fields
from superset.views.base import api, BaseSupersetView
from superset.views.error_handling import handle_api_exception

if TYPE_CHECKING:
    from superset.common.query_context_factory import QueryContextFactory

get_time_range_schema = {
    "type": ["string", "array"],
    "items": {
        "type": "object",
        "properties": {
            "timeRange": {"type": "string"},
            "shift": {"type": "string"},
        },
    },
}


class Api(BaseSupersetView):
    query_context_factory = None

    @event_logger.log_this
    @api
    @handle_api_exception
    @has_access_api
    @expose("/v1/query/", methods=("POST",))
    def query(self) -> FlaskResponse:
        """
        Take a query_obj constructed in the client and returns payload data response
        for the given query_obj.

        raises SupersetSecurityException: If the user cannot access the resource
        """
        raw_query_context = request.form.get("query_context")
        if raw_query_context is None:
            raise QueryObjectValidationError(_("query_context is required"))
        try:
            query_context_params = json.loads(raw_query_context)
        except ValueError as ex:
            raise QueryObjectValidationError(
                _("query_context must be valid JSON")
            ) from ex
        if not isinstance(query_context_params, dict):
            raise QueryObjectValidationError(_("query_context must be a JSON object"))
        factory = self.get_query_context_factory()
        self._validate_query_context_shape(factory, query_context_params)
        query_context = factory.create(**query_context_params)
        query_context.raise_for_access()
        result = query_context.get_payload()
        payload_json = result["queries"]
        # These are the same query-context payloads ``/api/v1/chart/data``
        # returns, including the generated SQL under ``query``, so apply the same
        # "can view query on Dashboard" and guest redaction before responding.
        redact_sensitive_query_fields(payload_json)
        return self.json_response(payload_json)

    @event_logger.log_this
    @api
    @handle_api_exception
    @has_access_api
    @expose("/v1/form_data/", methods=("GET",))
    def query_form_data(self) -> FlaskResponse:
        """
        Get the form_data stored in the database for existing slice.
        params: slice_id: integer
        """
        form_data: dict[str, Any] = {}
        if slice_id := request.args.get("slice_id"):
            # Reuse ChartDAO.get_by_id_or_uuid so this endpoint applies the
            # same ChartFilter (dataset-scoped) as ChartRestApi.get. Both a
            # missing chart and a chart the caller cannot access surface as
            # ChartNotFoundError, mapped to 404 so the status code cannot be
            # used to distinguish the two cases.
            try:
                form_data = ChartDAO.get_by_id_or_uuid(slice_id).form_data.copy()
            except ChartNotFoundError:
                return self.json_response({}, 404)

        update_time_range(form_data)

        return self.json_response(form_data)

    @api
    @handle_api_exception
    @has_access_api
    @parse_rison(get_time_range_schema)
    @expose("/v1/time_range/", methods=("GET",))
    def time_range(self, **kwargs: Any) -> FlaskResponse:
        """
        Get actually time range from human-readable string or datetime expression.

        Optional query params ``datasource_id`` and ``datasource_type`` resolve
        relative ranges on that dataset's timezone clock. A bound in the hour
        that clock repeats when it goes back also gets its UTC offset, in
        ``since_offset`` or ``until_offset``.
        """
        time_ranges = kwargs["rison"]
        try:
            datasource = load_optional_datasource(
                request.args.get("datasource_id"),
                request.args.get("datasource_type"),
            )
        except QueryObjectValidationError as error:
            return self.json_response({"message": error.message}, 400)
        except DatasourceNotFound:
            return self.json_response({"message": "Not found"}, 404)
        try:
            if isinstance(time_ranges, str):
                time_ranges = [{"timeRange": time_ranges}]

            now = get_dataset_parser_now(datasource) if datasource is not None else None
            zone = get_dataset_zone(datasource) if datasource is not None else None
            rv = []
            for time_range in time_ranges:
                since, until = get_since_until_from_time_range(
                    time_range=time_range["timeRange"],
                    time_shift=time_range.get("shift"),
                    now=now,
                )
                rv.append(
                    {
                        "since": since.isoformat() if since else "",
                        "until": until.isoformat() if until else "",
                        "timeRange": time_range["timeRange"],
                        "shift": time_range.get("shift"),
                        **repeated_bound_offsets(since, until, zone),
                    }
                )
            return self.json_response({"result": rv})
        except (ValueError, TimeRangeParseFailError, TimeRangeAmbiguousError) as error:
            error_msg = {"message": _("Unexpected time range: %(error)s", error=error)}
            return self.json_response(error_msg, 400)

    @staticmethod
    def _validate_query_context_shape(
        factory: QueryContextFactory, params: dict[str, Any]
    ) -> None:
        """
        Reject a ``query_context`` that cannot be passed to ``factory.create``.

        Binding the keys against the factory signature and checking the types of
        the required members turns user-fixable input errors into a 400 without
        guarding the ``create`` call itself, so internal errors still surface.
        """
        signature = inspect.signature(factory.create)
        try:
            signature.bind(**params)
        except TypeError as ex:
            unexpected = sorted(set(params) - set(signature.parameters))
            missing = sorted(
                name
                for name, parameter in signature.parameters.items()
                if parameter.default is inspect.Parameter.empty and name not in params
            )
            details = []
            if unexpected:
                details.append(f"unexpected keys: {', '.join(unexpected)}")
            if missing:
                details.append(f"missing keys: {', '.join(missing)}")
            raise QueryObjectValidationError(
                _("query_context is invalid: %(details)s", details="; ".join(details))
            ) from ex

        datasource = params["datasource"]
        if (
            not isinstance(datasource, dict)
            or "id" not in datasource
            or not isinstance(datasource.get("type"), str)
            or datasource["type"] not in DatasourceDAO.sources
        ):
            raise QueryObjectValidationError(
                _(
                    "query_context is invalid: %(details)s",
                    details="datasource must be an object with an id and a valid type",
                )
            )
        form_data = params.get("form_data")
        if form_data is not None and not isinstance(form_data, dict):
            raise QueryObjectValidationError(
                _(
                    "query_context is invalid: %(details)s",
                    details="form_data must be an object",
                )
            )
        queries = params["queries"]
        if not isinstance(queries, list) or not all(
            isinstance(query, dict) for query in queries
        ):
            raise QueryObjectValidationError(
                _(
                    "query_context is invalid: %(details)s",
                    details="queries must be a list of objects",
                )
            )

    def get_query_context_factory(self) -> QueryContextFactory:
        if self.query_context_factory is None:
            # pylint: disable=import-outside-toplevel
            from superset.common.query_context_factory import QueryContextFactory

            self.query_context_factory = QueryContextFactory(
                authorize_semantic_before_metadata=True
            )
        return self.query_context_factory
