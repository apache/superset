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

"""Regression tests for the Explore bootstrap endpoint (issue 46003).

With ``ENABLE_VIEWERS`` and ``VIEWER_PROMISCUOUS_MODE``, listed viewers of
a published dashboard may read its member charts and their datasources on
requests bound to that dashboard. Opening a member chart in Explore is
such a request: the page carries ``dashboard_id``, and the bootstrap
must serve the chart to a dashboard viewer who holds no dataset
permission. The binding is required — a bare ``slice_id`` load, a load
bound to a dashboard the chart is not a member of, an editor's load, and
any load with promiscuous mode off must keep serving no chart, and a user
with neither dashboard access nor dataset permission must still be
denied (the per-datasource check added for CVE-2025-55675).
"""

from typing import Any

import pytest
from flask_appbuilder.security.sqla.models import Role, User

from superset import db, security_manager
from superset.connectors.sqla.models import SqlaTable
from superset.models.core import Database
from superset.models.dashboard import Dashboard
from superset.models.slice import Slice
from superset.subjects.models import Subject
from superset.subjects.types import SubjectType
from superset.utils import json
from tests.conftest import with_config
from tests.integration_tests.conftest import with_feature_flags
from tests.integration_tests.test_app import app, login

VIEWER_ROLE_NAME = "ExploreBoundViewerRole"
EDITOR_ROLE_NAME = "ExploreBoundEditorRole"
OUTSIDER_ROLE_NAME = "ExploreBoundOutsiderRole"
VIEWER_USERNAME = "explore_bound_viewer"
EDITOR_USERNAME = "explore_bound_editor"
OUTSIDER_USERNAME = "explore_bound_outsider"
USER_PASSWORD = "password"  # noqa: S105


def _seed_role_permissions(role: Role) -> None:
    """Give a fresh role the Gamma permission set minus data grants.

    Dashboard viewer/editor roles in a real deployment are built on a
    base role such as Gamma; the copy keeps every route permission while
    dropping database/schema/datasource access, which is the grant under
    test.
    """
    data_perms = {
        "database_access",
        "schema_access",
        "datasource_access",
        "all_database_access",
        "all_datasource_access",
    }
    gamma = security_manager.find_role("Gamma")
    for pvm in gamma.permissions:
        if pvm.permission.name not in data_perms:
            security_manager.add_permission_role(role, pvm)
    db.session.commit()


def _get_or_create_role(name: str) -> Role:
    role = security_manager.find_role(name)
    if role is None:
        role = security_manager.add_role(name)
    if not role.permissions:
        _seed_role_permissions(role)
    return role


def _get_or_create_user(username: str, role: Role) -> User:
    user = security_manager.find_user(username)
    if user is None:
        user = security_manager.add_user(
            username,
            "first",
            "last",
            f"{username}@example.com",
            role,
            password=USER_PASSWORD,
        )
    return user


def _role_subject(role: Role) -> Subject:
    return (
        db.session.query(Subject)
        .filter_by(role_id=role.id, type=SubjectType.ROLE)
        .one()
    )


@pytest.fixture(scope="module")
def explore_bound_fixtures():
    """Dataset + chart + published dashboard.

    The viewer role is a viewer subject of the dashboard, the editor role
    an editor subject; a second published dashboard (also viewable by the
    viewer role) does not contain the chart.
    """
    with app.app_context():
        viewer_role = _get_or_create_role(VIEWER_ROLE_NAME)
        editor_role = _get_or_create_role(EDITOR_ROLE_NAME)
        viewer = _get_or_create_user(VIEWER_USERNAME, viewer_role)
        editor = _get_or_create_user(EDITOR_USERNAME, editor_role)
        outsider = _get_or_create_user(
            OUTSIDER_USERNAME, _get_or_create_role(OUTSIDER_ROLE_NAME)
        )

        database = db.session.query(Database).filter_by(database_name="examples").one()
        existing = (
            db.session.query(SqlaTable)
            .filter_by(table_name="explore_bound_dataset", database_id=database.id)
            .one_or_none()
        )
        dataset = existing or SqlaTable(
            table_name="explore_bound_dataset",
            database=database,
            schema=None,
            catalog=None,
        )
        if existing is None:
            db.session.add(dataset)
        db.session.flush()

        existing_chart = (
            db.session.query(Slice)
            .filter_by(slice_name="Explore bound chart")
            .one_or_none()
        )
        chart = existing_chart or Slice(
            slice_name="Explore bound chart",
            datasource_type="table",
            datasource_id=dataset.id,
            viz_type="table",
            params=json.dumps({"datasource": f"{dataset.id}__table"}),
        )
        if existing_chart is None:
            db.session.add(chart)
        db.session.flush()

        def _get_or_create_dashboard(slug: str, title: str) -> Dashboard:
            found = db.session.query(Dashboard).filter_by(slug=slug).one_or_none()
            if found is None:
                found = Dashboard(dashboard_title=title, slug=slug, published=True)
                db.session.add(found)
                db.session.flush()
            return found

        dashboard = _get_or_create_dashboard(
            "explore-bound-dashboard", "Explore bound dashboard"
        )
        dashboard.slices = [chart]
        dashboard.viewers = [_role_subject(viewer_role)]
        dashboard.editors = [_role_subject(editor_role)]
        other_dashboard = _get_or_create_dashboard(
            "explore-bound-other-dashboard", "Explore bound other dashboard"
        )
        other_dashboard.slices = []
        other_dashboard.viewers = [_role_subject(viewer_role)]
        db.session.commit()

        ids = {
            "created_dataset": existing is None,
            "dataset_id": dataset.id,
            "chart_id": chart.id,
            "dashboard_id": dashboard.id,
            "other_dashboard_id": other_dashboard.id,
            "user_ids": [viewer.id, editor.id, outsider.id],
        }
        yield ids

        def _delete(model, pk: int) -> None:
            # Re-fetch in the teardown session: request handling may have
            # loaded its own instances of the same rows, and deleting the
            # fixture's detached instances would collide with them.
            instance = db.session.query(model).filter_by(id=pk).one_or_none()
            if instance is not None:
                db.session.delete(instance)

        _delete(Dashboard, ids["dashboard_id"])
        _delete(Dashboard, ids["other_dashboard_id"])
        _delete(Slice, ids["chart_id"])
        if ids["created_dataset"]:
            _delete(SqlaTable, ids["dataset_id"])
        for user_id in ids["user_ids"]:
            _delete(User, user_id)
        db.session.commit()


def _bootstrap(test_client, username: str, query: str) -> dict[str, Any]:
    login(test_client, username=username, password=USER_PASSWORD)
    resp = test_client.get(f"api/v1/explore/?{query}")
    assert resp.status_code == 200
    return json.loads(resp.data.decode("utf-8"))["result"]


@pytest.mark.usefixtures("explore_bound_fixtures")
@with_feature_flags(ENABLE_VIEWERS=True)
@with_config({"VIEWER_PROMISCUOUS_MODE": True})
def test_explore_bound_bootstrap_allows_dashboard_viewer(
    explore_bound_fixtures, test_client
):
    """A dashboard viewer opening a member chart in Explore from the
    dashboard gets the chart and its dataset."""
    result = _bootstrap(
        test_client,
        VIEWER_USERNAME,
        f"slice_id={explore_bound_fixtures['chart_id']}"
        f"&dashboard_id={explore_bound_fixtures['dashboard_id']}",
    )
    assert result["slice"]["slice_id"] == explore_bound_fixtures["chart_id"]
    assert (
        result["form_data"]["datasource"]
        == f"{explore_bound_fixtures['dataset_id']}__table"
    )


@pytest.mark.usefixtures("explore_bound_fixtures")
@with_feature_flags(ENABLE_VIEWERS=True)
@with_config({"VIEWER_PROMISCUOUS_MODE": True})
def test_explore_non_numeric_dashboard_id_serves_no_chart(
    explore_bound_fixtures, test_client
):
    """A non-numeric ``dashboard_id`` parses to no binding at all: the
    dashboard page id the frontend used to send is a per-page nanoid,
    not the dashboard's id, so it must fail closed rather than bind to
    a wrong dashboard (issue 46003)."""
    result = _bootstrap(
        test_client,
        VIEWER_USERNAME,
        f"slice_id={explore_bound_fixtures['chart_id']}"
        "&dashboard_id=V1StGXR8_Z5jdHi6B-myT",
    )
    assert result["slice"] is None


@pytest.mark.usefixtures("explore_bound_fixtures")
@with_feature_flags(ENABLE_VIEWERS=True)
@with_config({"VIEWER_PROMISCUOUS_MODE": True})
def test_explore_unbound_bootstrap_serves_no_chart(explore_bound_fixtures, test_client):
    """Without the dashboard binding the same viewer is served no chart:
    the grant is request-bound, not a standing chart grant."""
    result = _bootstrap(
        test_client,
        VIEWER_USERNAME,
        f"slice_id={explore_bound_fixtures['chart_id']}",
    )
    assert result["slice"] is None


@pytest.mark.usefixtures("explore_bound_fixtures")
@with_feature_flags(ENABLE_VIEWERS=True)
@with_config({"VIEWER_PROMISCUOUS_MODE": True})
def test_explore_wrong_dashboard_binding_serves_no_chart(
    explore_bound_fixtures, test_client
):
    """Binding to a dashboard the chart is not a member of grants nothing,
    even when the viewer may view that dashboard."""
    result = _bootstrap(
        test_client,
        VIEWER_USERNAME,
        f"slice_id={explore_bound_fixtures['chart_id']}"
        f"&dashboard_id={explore_bound_fixtures['other_dashboard_id']}",
    )
    assert result["slice"] is None


@pytest.mark.usefixtures("explore_bound_fixtures")
@with_feature_flags(ENABLE_VIEWERS=True)
@with_config({"VIEWER_PROMISCUOUS_MODE": True})
def test_explore_bound_bootstrap_serves_no_chart_to_dashboard_editor(
    explore_bound_fixtures, test_client
):
    """A dashboard editor is not a listed viewer: the promiscuous grant
    deliberately excludes editors, so the editor is served no chart."""
    result = _bootstrap(
        test_client,
        EDITOR_USERNAME,
        f"slice_id={explore_bound_fixtures['chart_id']}"
        f"&dashboard_id={explore_bound_fixtures['dashboard_id']}",
    )
    assert result["slice"] is None


@pytest.mark.usefixtures("explore_bound_fixtures")
@with_feature_flags(ENABLE_VIEWERS=True)
@with_config({"VIEWER_PROMISCUOUS_MODE": False})
def test_explore_bound_bootstrap_requires_promiscuous_mode(
    explore_bound_fixtures, test_client
):
    """With ``VIEWER_PROMISCUOUS_MODE`` off, the binding alone grants
    nothing."""
    result = _bootstrap(
        test_client,
        VIEWER_USERNAME,
        f"slice_id={explore_bound_fixtures['chart_id']}"
        f"&dashboard_id={explore_bound_fixtures['dashboard_id']}",
    )
    assert result["slice"] is None


@pytest.mark.usefixtures("explore_bound_fixtures")
def test_explore_http_denies_dataset_only_request_from_outsider(
    explore_bound_fixtures, test_client
):
    """A direct dataset-only Explore request from a user with neither
    dashboard access nor dataset permission is denied with 403 — the
    CVE-2025-55675 check itself, exercised over HTTP."""
    login(test_client, username=OUTSIDER_USERNAME, password=USER_PASSWORD)
    resp = test_client.get(
        f"api/v1/explore/?datasource_id={explore_bound_fixtures['dataset_id']}"
        "&datasource_type=table"
    )
    assert resp.status_code == 403


def _form_data_payload(fixtures: dict[str, Any], dashboard_id: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "datasource_id": fixtures["dataset_id"],
        "datasource_type": "table",
        "chart_id": fixtures["chart_id"],
        "form_data": json.dumps(
            {
                "datasource": f"{fixtures['dataset_id']}__table",
                "slice_id": fixtures["chart_id"],
                "viz_type": "table",
                "row_limit": 123,
                **({"dashboardId": dashboard_id} if dashboard_id else {}),
            }
        ),
    }
    if dashboard_id:
        payload["dashboard_id"] = dashboard_id
    return payload


@pytest.mark.usefixtures("explore_bound_fixtures")
@with_feature_flags(ENABLE_VIEWERS=True)
@with_config({"VIEWER_PROMISCUOUS_MODE": True})
def test_explore_bound_form_data_round_trip_allows_dashboard_viewer(
    explore_bound_fixtures, test_client
):
    """A dashboard viewer in bound Explore can store form data, update it,
    read it back, and reload the bootstrap from its key: without the
    binding on these steps the viewer gets no form_data_key and a reload
    drops the edits."""
    login(test_client, username=VIEWER_USERNAME, password=USER_PASSWORD)
    dashboard_id = explore_bound_fixtures["dashboard_id"]

    resp = test_client.post(
        "api/v1/explore/form_data",
        json=_form_data_payload(explore_bound_fixtures, dashboard_id),
    )
    assert resp.status_code == 201
    key = json.loads(resp.data.decode("utf-8"))["key"]

    resp = test_client.put(
        f"api/v1/explore/form_data/{key}",
        json=_form_data_payload(explore_bound_fixtures, dashboard_id),
    )
    assert resp.status_code == 200

    resp = test_client.get(
        f"api/v1/explore/form_data/{key}?dashboard_id={dashboard_id}"
    )
    assert resp.status_code == 200
    stored = json.loads(json.loads(resp.data.decode("utf-8"))["form_data"])
    assert stored["row_limit"] == 123

    result = _bootstrap(
        test_client,
        VIEWER_USERNAME,
        f"form_data_key={key}&dashboard_id={dashboard_id}",
    )
    assert result["slice"]["slice_id"] == explore_bound_fixtures["chart_id"]
    assert result["form_data"]["row_limit"] == 123


@pytest.mark.usefixtures("explore_bound_fixtures")
@with_feature_flags(ENABLE_VIEWERS=True)
@with_config({"VIEWER_PROMISCUOUS_MODE": True})
def test_explore_form_data_without_binding_denies_dashboard_viewer(
    explore_bound_fixtures, test_client
):
    """Storing form data without the dashboard binding stays denied for a
    viewer with no dataset permission, as does binding to a dashboard
    the chart is not a member of."""
    login(test_client, username=VIEWER_USERNAME, password=USER_PASSWORD)

    resp = test_client.post(
        "api/v1/explore/form_data",
        json=_form_data_payload(explore_bound_fixtures, None),
    )
    assert resp.status_code == 403

    resp = test_client.post(
        "api/v1/explore/form_data",
        json=_form_data_payload(
            explore_bound_fixtures, explore_bound_fixtures["other_dashboard_id"]
        ),
    )
    assert resp.status_code == 403


@pytest.mark.usefixtures("explore_bound_fixtures")
@with_feature_flags(ENABLE_VIEWERS=True)
@with_config({"VIEWER_PROMISCUOUS_MODE": True})
def test_explore_bound_form_data_denies_dashboard_editor(
    explore_bound_fixtures, test_client
):
    """A dashboard editor is not a listed viewer: the bound form-data
    store stays denied, matching the bootstrap."""
    login(test_client, username=EDITOR_USERNAME, password=USER_PASSWORD)
    resp = test_client.post(
        "api/v1/explore/form_data",
        json=_form_data_payload(
            explore_bound_fixtures, explore_bound_fixtures["dashboard_id"]
        ),
    )
    assert resp.status_code == 403
