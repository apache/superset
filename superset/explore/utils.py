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
from typing import Optional

from jinja2.exceptions import TemplateError

from superset import db, security_manager
from superset.commands.chart.exceptions import (
    ChartAccessDeniedError,
    ChartNotFoundError,
)
from superset.commands.dataset.exceptions import (
    DatasetAccessDeniedError,
    DatasetNotFoundError,
)
from superset.commands.exceptions import (
    DatasourceNotFoundValidationError,
    DatasourceTypeInvalidError,
    QueryNotFoundValidationError,
)
from superset.daos.chart import ChartDAO
from superset.daos.dataset import DatasetDAO
from superset.daos.query import QueryDAO
from superset.daos.semantic_layer import SemanticViewDAO
from superset.exceptions import SupersetTemplateException
from superset.models.dashboard import Dashboard
from superset.models.slice import Slice
from superset.semantic_layers.access import (
    is_semantic_layers_enabled,
    SemanticLayersDisabledError,
)
from superset.semantic_layers.models import SemanticView
from superset.utils.core import DatasourceType


def check_dataset_access(dataset_id: int) -> Optional[bool]:
    if dataset_id:
        # Access checks below, no need to validate them twice as they can be expensive.
        dataset = DatasetDAO.find_by_id(dataset_id, skip_base_filter=True)
        if dataset:
            can_access_datasource = security_manager.can_access_datasource(dataset)
            if can_access_datasource:
                return True
            raise DatasetAccessDeniedError()
    raise DatasetNotFoundError()


def check_query_access(query_id: int) -> Optional[bool]:
    if query_id:
        # Access checks below, no need to validate them twice as they can be expensive.
        query = QueryDAO.find_by_id(query_id, skip_base_filter=True)
        if query:
            try:
                # This is the one-time explore/create-chart transition the
                # query-authorship bypass in raise_for_access is meant to
                # cover; see allow_query_authorship_bypass's docstring there.
                # Editorship of a dataset named after a table the query reads
                # does not authorize it, as on the chart-data path.
                security_manager.raise_for_access(
                    query=query,
                    allow_query_authorship_bypass=True,
                    allow_editorship=False,
                )
            except TemplateError as ex:
                # raise_for_access() Jinja-renders the query's SQL to resolve
                # the tables it touches; a malformed template surfaces here as
                # a raw jinja2 exception rather than a Superset one.
                raise SupersetTemplateException(str(ex)) from ex
            return True
    raise QueryNotFoundValidationError()


def check_semantic_view_access(view_id: int) -> bool:
    """Authorize a semantic source without treating its ID as a table ID."""
    if not is_semantic_layers_enabled():
        raise SemanticLayersDisabledError()
    view: SemanticView | None = SemanticViewDAO.find_by_id(
        view_id, skip_base_filter=True
    )
    if view is None:
        raise DatasetNotFoundError()
    if not security_manager.can_access_datasource(view):
        raise DatasetAccessDeniedError()
    return True


ACCESS_FUNCTION_MAP = {
    DatasourceType.TABLE: check_dataset_access,
    DatasourceType.SEMANTIC_VIEW: check_semantic_view_access,
    DatasourceType.QUERY: check_query_access,
}


def check_datasource_access(
    datasource_id: int, datasource_type: DatasourceType
) -> Optional[bool]:
    if datasource_id:
        try:
            return ACCESS_FUNCTION_MAP[datasource_type](datasource_id)
        except KeyError as ex:
            raise DatasourceTypeInvalidError() from ex
    raise DatasourceNotFoundValidationError()


def dashboard_bound_dashboard(
    slc: Slice, dashboard_id: Optional[int]
) -> Optional[Dashboard]:
    """
    Return the dashboard whose viewer grant covers ``slc`` on a request
    bound to it, or None when the grant does not apply.

    A request is bound to a dashboard when it carries the dashboard's id
    (``dashboard_id``), which the frontend sends when a chart is opened
    in Explore from the dashboard page. The grant is the request-bound
    one chart-data requests already use: listed viewers of a published
    dashboard may read its member charts and their datasources while
    ``VIEWER_PROMISCUOUS_MODE`` is on (with ``ENABLE_VIEWERS``). It never
    applies to a bare chart load, to a chart that is not a member of the
    named dashboard, or to dashboard editors, who the grant deliberately
    excludes.
    """
    if dashboard_id is None:
        return None

    dashboard = db.session.query(Dashboard).filter_by(id=dashboard_id).one_or_none()
    if (
        dashboard is None
        or not security_manager.has_promiscuous_dashboard_access(dashboard)
        or slc not in dashboard.slices
        or not security_manager.can_access_dashboard(dashboard)
    ):
        return None

    return dashboard


def check_access(
    datasource_id: int,
    chart_id: Optional[int],
    datasource_type: DatasourceType,
    dashboard_id: Optional[int] = None,
) -> Optional[bool]:
    if dashboard_id is not None and chart_id:
        # A dashboard-bound Explore session (bootstrap, form-data store
        # and reload) is covered by the dashboard's viewer grant, but
        # only for the member chart's own datasource: naming a different
        # datasource falls through to the regular checks below.
        chart = ChartDAO.find_by_id(chart_id, skip_base_filter=True)
        if (
            chart is not None
            and (chart.datasource_id, chart.datasource_type)
            == (datasource_id, DatasourceType(datasource_type).value)
            and dashboard_bound_dashboard(chart, dashboard_id) is not None
        ):
            return True
    check_datasource_access(datasource_id, datasource_type)
    if not chart_id:
        return True
    # Access checks below, no need to validate them twice as they can be expensive.
    chart = ChartDAO.find_by_id(chart_id, skip_base_filter=True)
    if chart:
        can_access_chart = security_manager.is_editor(
            chart
        ) or security_manager.can_access("can_read", "Chart")
        if can_access_chart:
            return True
        raise ChartAccessDeniedError()
    raise ChartNotFoundError()
