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
"""Tests for superset.views.utils module"""

from typing import Any
from unittest.mock import patch

import pytest
from flask import current_app
from sqlalchemy.orm.session import Session

from superset import db
from superset.connectors.sqla.models import Database, SqlaTable
from superset.models.dashboard import Dashboard
from superset.models.slice import Slice
from superset.utils import json
from superset.views.utils import get_dashboard_extra_filters, get_form_data


def test_get_form_data_handles_non_json_body_with_json_content_type() -> None:
    """get_form_data returns gracefully when Content-Type claims JSON but the
    body isn't parseable JSON, instead of letting Werkzeug's BadRequest escape.

    This is the shape of the request context an MCP tool call runs in when a
    chart/dataset SQL template calls the ``filter_values()`` Jinja macro: the
    Content-Type header says ``application/json`` but the body is not a JSON
    chart-data payload.
    """
    with current_app.test_request_context(
        data="not-json-at-all", content_type="application/json"
    ):
        form_data, slc = get_form_data()

    assert form_data == {}
    assert slc is None


def test_get_form_data_handles_non_dict_json_body() -> None:
    """get_form_data coerces a well-formed but non-object JSON body to {}.

    ``request.get_json()`` happily returns a scalar or list for valid JSON
    that isn't a JSON object (e.g. ``null`` or ``42``). Downstream code treats
    the parsed body as a mapping, so a non-dict result must not leak through.
    """
    with current_app.test_request_context(data="42", content_type="application/json"):
        form_data, slc = get_form_data()

    assert form_data == {}
    assert slc is None


def test_get_dashboard_extra_filters_includes_native_filter_defaults(
    session: Session,
) -> None:
    """Native filter defaults are included in dashboard cache warming."""
    Dashboard.metadata.create_all(session.get_bind())

    dataset = SqlaTable(
        table_name="extra_filters_table",
        database=Database(database_name="extra_filters_db", sqlalchemy_uri="sqlite://"),
    )
    db.session.add(dataset)
    db.session.flush()

    chart = Slice(
        slice_name="chart_with_native_filter",
        datasource_id=dataset.id,
        datasource_type="table",
    )
    dashboard = Dashboard(
        dashboard_title="native_filter_dash",
        slices=[chart],
        published=True,
        json_metadata=json.dumps(
            {
                "native_filter_configuration": [
                    {
                        "id": "NATIVE_FILTER-1",
                        "name": "Region filter",
                        "type": "NATIVE_FILTER",
                        "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
                        "targets": [{"column": {"name": "region"}}],
                        "defaultDataMask": {
                            "extraFormData": {
                                "filters": [
                                    {"col": "region", "op": "IN", "val": ["APAC"]}
                                ]
                            },
                            "filterState": {"value": ["APAC"]},
                        },
                        "controlValues": {},
                    }
                ]
            }
        ),
        position_json="{}",
    )
    db.session.add_all([chart, dashboard])
    db.session.flush()

    with (
        patch("superset.charts.data.dashboard_filter_context._check_dashboard_access"),
        patch("superset.views.utils.security_manager.raise_for_access"),
    ):
        extra_filters = get_dashboard_extra_filters(chart.id, dashboard.id)

    assert extra_filters == [{"col": "region", "op": "IN", "val": ["APAC"]}]

    legacy_filter = {"col": "country", "op": "in", "val": ["Brazil"]}
    metadata = json.loads(dashboard.json_metadata)
    metadata["default_filters"] = json.dumps({"legacy-filter": {"country": ["Brazil"]}})
    metadata["filter_scopes"] = {}
    dashboard.json_metadata = json.dumps(metadata)

    with (
        patch("superset.charts.data.dashboard_filter_context._check_dashboard_access"),
        patch("superset.views.utils.security_manager.raise_for_access"),
        patch(
            "superset.views.utils.build_extra_filters",
            return_value=[legacy_filter],
        ),
    ):
        extra_filters = get_dashboard_extra_filters(chart.id, dashboard.id)

    assert extra_filters == [
        legacy_filter,
        {"col": "region", "op": "IN", "val": ["APAC"]},
    ]


def test_get_dashboard_extra_filters_denies_unauthorized_dashboard(
    session: Session,
) -> None:
    """
    A chart can legitimately be reused across multiple dashboards, so
    chart-membership on a dashboard is not an entitlement check for that
    dashboard. A caller who can access the chart but not the dashboard it's
    also placed on must not have that dashboard's filter configuration
    pulled into their request.
    """
    Dashboard.metadata.create_all(session.get_bind())

    dataset = SqlaTable(
        table_name="unauthorized_dash_table",
        database=Database(
            database_name="unauthorized_dash_db", sqlalchemy_uri="sqlite://"
        ),
    )
    db.session.add(dataset)
    db.session.flush()

    chart = Slice(
        slice_name="shared_chart",
        datasource_id=dataset.id,
        datasource_type="table",
    )
    dashboard = Dashboard(
        dashboard_title="dashboard_caller_cant_access",
        slices=[chart],
        published=True,
        json_metadata=json.dumps(
            {
                "default_filters": json.dumps(
                    {"legacy-filter": {"country": ["Brazil"]}}
                ),
                "filter_scopes": {},
            }
        ),
        position_json="{}",
    )
    db.session.add_all([chart, dashboard])
    db.session.flush()

    from unittest.mock import MagicMock

    from superset.exceptions import SupersetSecurityException

    with (
        patch("superset.charts.data.dashboard_filter_context._check_dashboard_access"),
        patch(
            "superset.views.utils.security_manager.raise_for_access",
            side_effect=SupersetSecurityException(MagicMock()),
        ),
        patch(
            "superset.views.utils.build_extra_filters",
            return_value=[{"col": "country", "op": "in", "val": ["Brazil"]}],
        ),
    ):
        extra_filters = get_dashboard_extra_filters(chart.id, dashboard.id)

    assert extra_filters == []


_SQLLAB_FILTERS = [{"col": "region", "op": "IN", "val": ["North"]}]


@pytest.mark.parametrize(
    "body",
    [
        # Running a query
        {"templateParams": json.dumps({"_filters": _SQLLAB_FILTERS})},
        # Formatting a query
        {"template_params": json.dumps({"_filters": _SQLLAB_FILTERS})},
        # Estimating its cost
        {"template_params": {"_filters": _SQLLAB_FILTERS}},
    ],
    ids=["execute", "format_sql", "estimate"],
)
def test_get_form_data_reads_sqllab_filters(body: dict[str, Any]) -> None:
    """The ``_filters`` template parameter of each SQL Lab request shape is
    read into ``filters``, so ``filter_values`` sees them when rendering."""
    with current_app.test_request_context(json=body):
        form_data, _ = get_form_data()

    assert form_data["filters"] == _SQLLAB_FILTERS


def test_get_form_data_ignores_invalid_sqllab_template_params() -> None:
    """Template params that are not a JSON object add no filters."""
    with current_app.test_request_context(json={"template_params": "not json"}):
        form_data, _ = get_form_data()

    assert "filters" not in form_data
