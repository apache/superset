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
def test_saved_view_names_fold_non_ascii_case(
    dashboard: Dashboard, test_client, login_as
) -> None:
    """Names differing only in non-ASCII case collide on every database."""
    login_as("alpha")
    resp = test_client.post(_url(dashboard), json={"name": "Été", "data_mask": {}})
    assert resp.status_code == 201
    for duplicate in ("Été", "été", "ÉTÉ"):
        resp = test_client.post(
            _url(dashboard), json={"name": duplicate, "data_mask": {}}
        )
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
@pytest.mark.parametrize(
    "method,suffix,payload",
    [
        ("get", "", None),
        ("post", "", {"name": "Anonymous", "data_mask": {}}),
        ("get", "00000000-0000-0000-0000-000000000001/resolved", None),
        ("put", "00000000-0000-0000-0000-000000000001", {"is_default": True}),
        ("delete", "00000000-0000-0000-0000-000000000001", None),
    ],
)
def test_saved_views_refuse_anonymous_users(
    dashboard: Dashboard,
    test_client,
    method: str,
    suffix: str,
    payload: dict[str, Any] | None,
) -> None:
    # FAB may reject before the command, depending on the Public role's grants.
    response = getattr(test_client, method)(_url(dashboard, suffix), json=payload)
    assert response.status_code in (401, 403)
    assert "result" not in response.json


@with_feature_flags(DASHBOARD_SAVED_VIEWS=True)
@pytest.mark.parametrize("constraint", ["limit", "default"])
def test_concurrent_saved_view_writes(
    dashboard: Dashboard, monkeypatch: pytest.MonkeyPatch, constraint: str
) -> None:
    """Concurrent requests cannot exceed the limit or create two defaults."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier, BrokenBarrierError

    from superset import security_manager
    from superset.commands.dashboard.saved_view.create import (
        CreateDashboardSavedViewCommand,
    )
    from superset.commands.dashboard.saved_view.exceptions import (
        DashboardSavedViewInvalidError,
    )
    from superset.daos.dashboard_saved_view import DashboardSavedViewDAO
    from superset.utils.core import override_user

    if db.engine.dialect.name == "sqlite":
        pytest.skip("SQLite does not support row-level FOR UPDATE locks")
    dashboard_id = dashboard.id
    owner_id = security_manager.find_user(username="alpha").id
    barrier = Barrier(2)
    method = "count_for_user" if constraint == "limit" else "set_default"
    original = getattr(DashboardSavedViewDAO, method)

    def overlap(*args: Any, **kwargs: Any) -> Any:
        result = original(*args, **kwargs)
        try:
            barrier.wait(timeout=1)
        except BrokenBarrierError:
            # With the owner lock, the second request waits outside this check.
            pass
        return result

    monkeypatch.setattr(DashboardSavedViewDAO, method, staticmethod(overlap))
    monkeypatch.setitem(
        app.config,
        "DASHBOARD_SAVED_VIEWS_MAX_PER_USER",
        1 if constraint == "limit" else 25,
    )
    db.session.commit()

    def save(index: int) -> bool:
        with app.app_context():
            user = security_manager.find_user(username="alpha")
            with override_user(user):
                try:
                    CreateDashboardSavedViewCommand(
                        dashboard_id,
                        {
                            "name": f"Concurrent {index}",
                            "data_mask": {},
                            "is_default": True,
                        },
                    ).run()
                    return True
                except DashboardSavedViewInvalidError:
                    return False
                finally:
                    db.session.remove()

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(save, [1, 2]))
    views = DashboardSavedViewDAO.find_for_user(dashboard_id, owner_id)
    assert sum(results) == (1 if constraint == "limit" else 2)
    assert len(views) == (1 if constraint == "limit" else 2)
    assert sum(view.is_default for view in views) == 1


@with_feature_flags(DASHBOARD_SAVED_VIEWS=True)
def test_default_pointer_api_contract_and_delete_cascade(
    dashboard: Dashboard, test_client, login_as
) -> None:
    """Computed flags survive list/resolve/update and deletion clears the pointer."""
    from superset.models.dashboard_saved_view import DashboardSavedViewDefault

    login_as("alpha")
    first = test_client.post(
        _url(dashboard),
        json={"name": "First", "data_mask": _mask("Last week"), "is_default": True},
    ).json["result"]
    pointer_uuid = (
        db.session.query(DashboardSavedViewDefault)
        .filter_by(dashboard_id=dashboard.id)
        .one()
        .uuid
    )
    second = test_client.post(
        _url(dashboard), json={"name": "Second", "data_mask": _mask("Last month")}
    ).json["result"]
    assert first["is_default"] is True
    assert second["is_default"] is False
    resp = test_client.put(_url(dashboard, second["id"]), json={"is_default": True})
    assert resp.status_code == 200
    assert resp.json["result"]["is_default"] is True
    views = test_client.get(_url(dashboard)).json["result"]
    assert {v["name"]: v["is_default"] for v in views} == {
        "First": False,
        "Second": True,
    }
    pointer = (
        db.session.query(DashboardSavedViewDefault)
        .filter_by(dashboard_id=dashboard.id)
        .one()
    )
    assert pointer.uuid == pointer_uuid
    resolved = test_client.get(_url(dashboard, f"{second['id']}/resolved"))
    assert resolved.status_code == 200
    assert resolved.json["result"]["view"]["id"] == second["id"]
    assert resolved.json["result"]["view"]["is_default"] is True
    assert test_client.delete(_url(dashboard, second["id"])).status_code == 200
    assert (
        db.session.query(DashboardSavedViewDefault)
        .filter_by(dashboard_id=dashboard.id)
        .count()
        == 0
    )
    remaining = test_client.get(_url(dashboard)).json["result"]
    assert [v["is_default"] for v in remaining] == [False]


def test_default_pointer_migration_constraints(app_context) -> None:
    """The migrated schema enforces one pointer and cascades its three owners."""
    from sqlalchemy import inspect

    inspector = inspect(db.engine)
    assert "is_default" not in {
        column["name"] for column in inspector.get_columns("dashboard_saved_views")
    }
    table = "dashboard_saved_view_defaults"
    assert inspector.get_pk_constraint(table)["constrained_columns"] == ["uuid"]
    assert any(
        set(constraint["column_names"]) == {"user_id", "dashboard_id"}
        for constraint in inspector.get_unique_constraints(table)
    )
    fks = inspector.get_foreign_keys(table)
    assert {tuple(fk["constrained_columns"]) for fk in fks} == {
        ("user_id",),
        ("dashboard_id",),
        ("saved_view_id",),
    }
    assert all(fk["options"]["ondelete"] == "CASCADE" for fk in fks)


@with_feature_flags(DASHBOARD_SAVED_VIEWS=True)
def test_saved_views_require_continued_dashboard_access(
    dashboard: Dashboard, test_client: Any, login_as: Any
) -> None:
    """Owning a saved view grants no access to an unpublished dashboard."""
    login_as("alpha")
    url = _url(dashboard)
    created = test_client.post(url, json={"name": "Personal", "data_mask": {}})
    assert created.status_code == 201
    view_url = url + created.json["result"]["id"]
    dashboard.published = False
    db.session.commit()

    assert test_client.get(url).status_code == 403
    assert (
        test_client.post(url, json={"name": "Other", "data_mask": {}}).status_code
        == 403
    )
    assert test_client.get(f"{view_url}/resolved").status_code == 403
    assert test_client.put(view_url, json={"name": "Renamed"}).status_code == 403
    assert test_client.delete(view_url).status_code == 403
