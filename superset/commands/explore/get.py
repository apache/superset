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
import contextlib
import logging
from abc import ABC
from typing import Any, cast, Optional

from flask import request
from flask_babel import lazy_gettext as _
from sqlalchemy.exc import SQLAlchemyError

from superset import db
from superset.commands.base import BaseCommand
from superset.commands.explore.form_data.get import GetFormDataCommand
from superset.commands.explore.form_data.parameters import (
    CommandParameters as FormDataCommandParameters,
)
from superset.commands.explore.parameters import CommandParameters
from superset.commands.explore.permalink.get import GetExplorePermalinkCommand
from superset.connectors.sqla.models import BaseDatasource, SqlaTable
from superset.daos.dataset import DatasetDAO
from superset.daos.datasource import DatasourceDAO
from superset.daos.exceptions import DatasourceNotFound
from superset.exceptions import SupersetException
from superset.explore.exceptions import WrongEndpointError
from superset.explore.permalink.exceptions import ExplorePermalinkGetFailedError
from superset.extensions import security_manager
from superset.models.dashboard import Dashboard
from superset.models.slice import Slice
from superset.models.sql_lab import Query
from superset.superset_typing import ExplorableData
from superset.utils import core as utils, json
from superset.views.utils import (
    get_datasource_info,
    get_form_data,
    sanitize_datasource_data,
)

logger = logging.getLogger(__name__)


def _dashboard_bound_dashboard(
    slc: "Slice", dashboard_id: Optional[int]
) -> Optional[Dashboard]:
    """
    Return the dashboard whose viewer grant covers loading ``slc`` in a
    bootstrap request bound to it, or None when the grant does not apply.

    A bootstrap request is bound to a dashboard when it carries the
    dashboard's id (``dashboard_id``), which the frontend sends when
    a chart is opened in Explore from the dashboard page. The grant is
    the request-bound one chart-data requests already use: listed
    viewers of a published dashboard may read its member charts and
    their datasources while ``VIEWER_PROMISCUOUS_MODE`` is on (with
    ``ENABLE_VIEWERS``). It never applies to a bare chart load, to a
    chart that is not a member of the named dashboard, or to dashboard
    editors, who the grant deliberately excludes.
    """
    if dashboard_id is None:
        return None

    dashboard = db.session.query(Dashboard).filter_by(id=dashboard_id).one_or_none()
    if (
        dashboard is None
        or slc not in dashboard.slices
        or not security_manager.has_promiscuous_dashboard_access(dashboard)
        or not security_manager.can_access_dashboard(dashboard)
    ):
        return None

    return dashboard


def _authorize_datasource(
    datasource: "BaseDatasource | Query",
    slc: Optional["Slice"],
    dashboard_id: Optional[int] = None,
) -> None:
    """
    Raise if the current user cannot access the resource being explored.

    Split out of ``GetExploreCommand.run()`` so the authorship-bypass
    routing below is testable without a request context.
    """
    if slc:
        if _dashboard_bound_dashboard(slc, dashboard_id) is None:
            security_manager.raise_for_access(chart=slc)
        # Chart access — standalone, or through the dashboard's viewer
        # grant on a bound load — covers only the chart's own datasource.
        # The request's form_data can name a different one, which then
        # needs its own check.
        if (slc.datasource_id, slc.datasource_type) == (
            datasource.id,
            datasource.type,
        ):
            return

    if isinstance(datasource, Query):
        # A "query" datasource_type resolves to the actual SQL Lab
        # Query row, not a registered dataset -- its .perm is a
        # synthetic string no role is ever granted, so the generic
        # datasource_access check below would always fail here.
        # Route it through the same query-authorship bypass the
        # explore/create-chart form-data step already applies (see
        # superset/explore/utils.py::check_query_access), so the
        # Explore page for that transition actually opens for the
        # query's own author.
        #
        # The Query is still passed as ``datasource`` too: the
        # ``EXTRA_RAISE_FOR_ACCESS_BYPASS`` hook only ever receives
        # ``datasource`` (never ``query``), and before this reroute the
        # Explore GET handed it the Query under that name. Dropping it
        # would silently stop a deployment's custom bypass from seeing
        # the query at all. The author bypass returns before the generic
        # ``datasource`` perm check at the tail of ``raise_for_access``,
        # so this does not weaken anything for anyone else.
        #
        # Editorship stays off for everyone else: a dataset named after a
        # table the query reads is a decoy any dataset creator can make.
        security_manager.raise_for_access(
            query=datasource,
            datasource=datasource,
            allow_query_authorship_bypass=True,
            allow_editorship=False,
        )
    else:
        security_manager.raise_for_access(datasource=datasource)


class GetExploreCommand(BaseCommand, ABC):
    def __init__(
        self,
        params: CommandParameters,
    ) -> None:
        self._permalink_key = params.permalink_key
        self._form_data_key = params.form_data_key
        self._datasource_id = params.datasource_id
        self._datasource_type = params.datasource_type
        self._slice_id = params.slice_id
        self._dashboard_id = params.dashboard_id

    # pylint: disable=too-many-locals,too-many-branches,too-many-statements
    def run(self) -> Optional[dict[str, Any]]:  # noqa: C901
        initial_form_data = {}
        permalink_chart_state = None
        if self._permalink_key is not None:
            command = GetExplorePermalinkCommand(self._permalink_key)
            permalink_value = command.run()
            if not permalink_value:
                raise ExplorePermalinkGetFailedError()
            state = permalink_value["state"]
            initial_form_data = state["formData"]
            url_params = state.get("urlParams")
            if url_params:
                initial_form_data["url_params"] = dict(url_params)
            permalink_chart_state = state.get("chartState")
        elif self._form_data_key:
            parameters = FormDataCommandParameters(key=self._form_data_key)
            value = GetFormDataCommand(parameters).run()
            initial_form_data = json.loads(value) if value else {}

        message = None

        if not initial_form_data:
            if self._slice_id:
                initial_form_data["slice_id"] = self._slice_id
                if self._form_data_key:
                    message = _(
                        "Form data not found in cache, reverting to chart metadata."
                    )
            elif self._datasource_id:
                initial_form_data["datasource"] = (
                    f"{self._datasource_id}__{self._datasource_type}"
                )
                if self._form_data_key:
                    message = _(
                        "Form data not found in cache, reverting to dataset metadata."
                    )

        form_data, slc = get_form_data(
            slice_id=self._slice_id,
            use_slice_data=True,
            initial_form_data=initial_form_data,
        )
        if slc is None and self._dashboard_id is not None:
            # ``get_form_data`` drops a chart the caller cannot access on
            # its own. A load bound to a dashboard can still be covered
            # by the dashboard's viewer grant, so retry the slice load
            # with that binding before giving up on the chart.
            # Prefer the slice ``get_form_data`` tried: it reads
            # ``form_data["slice_id"]`` before the ``slice_id`` param, so
            # retrying the param could pick a different chart than the
            # one ``get_form_data`` dropped.
            bound_slice_id = form_data.get("slice_id") or self._slice_id
            if isinstance(bound_slice_id, int) and not isinstance(bound_slice_id, bool):
                bound_slc = (
                    db.session.query(Slice).filter_by(id=bound_slice_id).one_or_none()
                )
                if bound_slc and _dashboard_bound_dashboard(
                    bound_slc, self._dashboard_id
                ):
                    slice_form_data = bound_slc.form_data.copy()
                    slice_form_data.update(form_data)
                    form_data = slice_form_data
                    slc = bound_slc
        try:
            self._datasource_id, self._datasource_type = get_datasource_info(
                self._datasource_id, self._datasource_type, form_data
            )
        except SupersetException:
            self._datasource_id = None
            # fallback unknown datasource to table type
            self._datasource_type = SqlaTable.type

        datasource: Optional[BaseDatasource] = None

        if self._datasource_id is not None:
            with contextlib.suppress(DatasourceNotFound):
                datasource = DatasourceDAO.get_datasource(
                    cast(str, self._datasource_type), self._datasource_id
                )

        datasource_name = _("[Missing Dataset]")

        if datasource:
            datasource_name = datasource.name
            _authorize_datasource(datasource, slc, self._dashboard_id)

        viz_type = form_data.get("viz_type")
        if (
            not viz_type
            and datasource
            and getattr(datasource, "default_endpoint", None)
        ):
            raise WrongEndpointError(redirect=datasource.default_endpoint)

        form_data["datasource"] = (
            str(self._datasource_id) + "__" + cast(str, self._datasource_type)
        )

        # On explore, merge legacy/extra filters and URL params into the form data
        utils.convert_legacy_filters_into_adhoc(form_data)
        utils.merge_extra_filters(form_data)
        utils.merge_request_params(form_data, request.args)

        datasource_data: ExplorableData = {
            "type": self._datasource_type or "unknown",
            "name": datasource_name,
            "columns": [],
            "metrics": [],
            "database": {"id": 0, "backend": ""},
        }
        try:
            if datasource:
                datasource_data = datasource.data
        except SupersetException as ex:
            message = ex.message
        except SQLAlchemyError:
            message = "SQLAlchemy error"

        if isinstance(datasource, SqlaTable) and self._datasource_id is not None:
            try:
                detailed_rls = DatasetDAO.get_rls_filters_for_dataset(
                    self._datasource_id
                )
                if security_manager.can_access("can_read", "Row Level Security"):
                    datasource_data["rls_filters"] = detailed_rls
                else:
                    datasource_data["rls_filters"] = [
                        {
                            "id": f["id"],
                            "name": f["name"],
                            "filter_type": f["filter_type"],
                            "group_key": f.get("group_key"),
                        }
                        for f in detailed_rls
                    ]
            except Exception:  # pylint: disable=broad-except
                datasource_data["rls_filters"] = []

        metadata = None

        if slc:
            metadata = {
                "created_on_humanized": slc.created_on_humanized,
                "changed_on_humanized": slc.changed_on_humanized,
                "editors": [editor.label for editor in slc.editors],
                "dashboards": [
                    {"id": dashboard.id, "dashboard_title": dashboard.dashboard_title}
                    for dashboard in slc.dashboards
                ],
            }
            if slc.created_by:
                metadata["created_by"] = slc.created_by.get_full_name()
            if slc.changed_by:
                metadata["changed_by"] = slc.changed_by.get_full_name()

        result: dict[str, Any] = {
            "dataset": sanitize_datasource_data(datasource_data),
            "form_data": form_data,
            "slice": slc.data if slc else None,
            "message": message,
            "metadata": metadata,
        }
        if permalink_chart_state:
            result["chartState"] = permalink_chart_state
        return result

    def validate(self) -> None:
        pass
