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
from collections.abc import Iterator
from typing import Any

import pytest

from superset import db
from superset.models.dashboard import Dashboard
from superset.models.dashboard_saved_view import DashboardSavedView
from superset.utils import json
from tests.integration_tests.conftest import with_feature_flags
from tests.integration_tests.fixtures.world_bank_dashboard import (
    load_world_bank_dashboard_with_slices,  # noqa: F401
    load_world_bank_data,  # noqa: F401
)
from tests.integration_tests.test_app import app  # noqa: F401

FILTER_ID = "NATIVE_FILTER-saved-view-test"


@pytest.fixture
def dashboard(load_world_bank_dashboard_with_slices) -> Iterator[Dashboard]:  # noqa: F811
    dash = db.session.query(Dashboard).filter_by(slug="world_health").one()
    dashboard_id = dash.id
    original_metadata = dash.json_metadata
    original_published = dash.published
    # Non-admin viewers only see published dashboards.
    dash.published = True
    metadata = json.loads(original_metadata or "{}")
    metadata["native_filter_configuration"] = [
        {
            "id": FILTER_ID,
            "name": "Region",
            "type": "NATIVE_FILTER",
            "filterType": "filter_time",
            "targets": [{}],
            "controlValues": {},
        }
    ]
    dash.json_metadata = json.dumps(metadata)
    db.session.commit()
    yield dash
    db.session.query(DashboardSavedView).filter_by(dashboard_id=dashboard_id).delete()
    dash = db.session.get(Dashboard, dashboard_id)
    dash.json_metadata = original_metadata
    dash.published = original_published
    db.session.commit()


def _mask(time_range: str) -> dict[str, Any]:
    return {
        FILTER_ID: {
            "extraFormData": {"time_range": time_range},
            "filterState": {"value": time_range},
        }
    }


def _url(dashboard: Dashboard, suffix: str = "") -> str:
    return f"api/v1/dashboard/{dashboard.id}/saved_views/{suffix}"


@with_feature_flags(DASHBOARD_SAVED_VIEWS=True)
def test_saved_view_lifecycle(dashboard: Dashboard, test_client, login_as) -> None:
    login_as("alpha")
    resp = test_client.get(_url(dashboard))
    assert resp.status_code == 200
    assert resp.json["result"] == []
    assert resp.json["max_count"] == 25

    resp = test_client.post(
        _url(dashboard),
        json={"name": "Last week", "data_mask": _mask("Last week"), "is_default": True},
    )
    assert resp.status_code == 201
    view = resp.json["result"]
    assert view["name"] == "Last week"
    assert view["is_default"] is True
    assert view["filter_names"] == {FILTER_ID: "Region"}

    resp = test_client.put(
        _url(dashboard, view["id"]),
        json={"name": "Last month", "data_mask": _mask("Last month")},
    )
    assert resp.status_code == 200
    assert resp.json["result"]["name"] == "Last month"

    resp = test_client.get(_url(dashboard, f"{view['id']}/resolved"))
    assert resp.status_code == 200
    assert resp.json["result"]["skipped"] == []
    assert resp.json["result"]["data_mask"][FILTER_ID]["filterState"] == {
        "value": "Last month"
    }

    # The slug addresses the same views.
    resp = test_client.get(f"api/v1/dashboard/{dashboard.slug}/saved_views/")
    assert [item["name"] for item in resp.json["result"]] == ["Last month"]

    resp = test_client.delete(_url(dashboard, view["id"]))
    assert resp.status_code == 200
    assert test_client.get(_url(dashboard)).json["result"] == []


@with_feature_flags(DASHBOARD_SAVED_VIEWS=True)
def test_saved_views_are_private(dashboard: Dashboard, test_client, login_as) -> None:
    login_as("admin")
    resp = test_client.post(
        _url(dashboard), json={"name": "Mine", "data_mask": _mask("Last week")}
    )
    assert resp.status_code == 201
    view_id = resp.json["result"]["id"]
    test_client.get("/logout/")

    login_as("alpha")
    assert test_client.get(_url(dashboard)).json["result"] == []
    assert test_client.get(_url(dashboard, f"{view_id}/resolved")).status_code == 404
    assert (
        test_client.put(_url(dashboard, view_id), json={"name": "x"}).status_code == 404
    )
    assert test_client.delete(_url(dashboard, view_id)).status_code == 404


@with_feature_flags(DASHBOARD_SAVED_VIEWS=True)
def test_saved_view_validation(dashboard: Dashboard, test_client, login_as) -> None:
    login_as("alpha")
    assert (
        test_client.post(
            _url(dashboard), json={"name": " ", "data_mask": {}}
        ).status_code
        == 400
    )
    assert test_client.post(_url(dashboard), json={"name": "x"}).status_code == 400
    assert (
        test_client.post(
            _url(dashboard), json={"name": "x", "data_mask": {}}
        ).status_code
        == 201
    )
    resp = test_client.post(_url(dashboard), json={"name": "X", "data_mask": {}})
    assert resp.status_code == 422
    assert "name" in resp.json["message"]


@with_feature_flags(DASHBOARD_SAVED_VIEWS=True)
def test_saved_views_unknown_dashboard(test_client, login_as) -> None:
    login_as("alpha")
    assert test_client.get("api/v1/dashboard/9999999/saved_views/").status_code == 404


@with_feature_flags(DASHBOARD_SAVED_VIEWS=False)
def test_saved_views_disabled(dashboard: Dashboard, test_client, login_as) -> None:
    login_as("alpha")
    assert test_client.get(_url(dashboard)).status_code == 404


@with_feature_flags(DASHBOARD_SAVED_VIEWS=True)
def test_saved_views_refuse_anonymous_users(dashboard: Dashboard, test_client):
    # The test config gives the Public role Gamma's permissions, so the request
    # passes the permission check and is refused because nobody is signed in.
    assert test_client.get(_url(dashboard)).status_code == 403
