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
from typing import Any, Callable

import pytest
from flask import current_app
from pytest_mock import MockerFixture
from sqlalchemy.orm.session import Session

from superset import db, security_manager
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import SupersetSecurityException
from superset.utils import json

VALID_POLICY = {
    "auto_refresh_allowed": True,
    "minimum_refresh_interval": 30,
    "maximum_refresh_interval": 3600,
}
PROHIBITED = {"auto_refresh_allowed": False}
USER_ID = 7


def without(value: int) -> list[list[Any]]:
    """Without."""
    return [
        [v, str(v)]
        for v in [0, 10, 30, 60, 300, 1800, 3600, 21600, 43200, 86400]
        if v != value
    ]


@pytest.fixture
def make_dashboard(session: Session, mocker: MockerFixture) -> Callable[..., Any]:
    """Make dashboard."""
    from superset.models.dashboard import Dashboard

    mocker.patch(
        "superset.commands.dashboard.update.security_manager.raise_for_editorship"
    )
    mocker.patch("superset.commands.utils.security_manager.is_admin", return_value=True)
    mocker.patch(
        "superset.dashboards.api.DashboardDAO.get_by_id_or_slug",
        side_effect=lambda id_or_slug: db.session.get(Dashboard, int(id_or_slug)),
    )
    Dashboard.metadata.create_all(db.session.get_bind())  # pylint: disable=no-member
    user = security_manager.user_model(
        id=USER_ID, username="owner", first_name="o", last_name="o", email="o@o.o"
    )
    db.session.add(user)
    db.session.commit()
    mocker.patch("flask_login.utils._get_user", return_value=user)

    def make(metadata: dict[str, Any] | None = None) -> Dashboard:
        """Make."""
        dashboard = Dashboard(
            dashboard_title="my dashboard",
            json_metadata=json.dumps(metadata) if metadata is not None else None,
        )
        db.session.add(dashboard)
        db.session.commit()
        return dashboard

    return make


def history() -> list[dict[str, Any]]:
    """History."""
    from superset.models.core import Log

    rows = (
        db.session.query(Log)
        .filter_by(action="dashboard_refresh_policy_changed")
        .order_by(Log.id)
        .all()
    )
    return [
        {
            "user_id": row.user_id,
            "dashboard_id": row.dashboard_id,
            **json.loads(row.json),
        }
        for row in rows
    ]


def stored(dashboard: Any) -> dict[str, Any]:
    """Stored."""
    db.session.refresh(dashboard)
    return json.loads(dashboard.json_metadata or "{}")


def put(client: Any, dashboard: Any, metadata: Any, **body: Any) -> Any:
    """Put."""
    return client.put(
        f"/api/v1/dashboard/{dashboard.id}",
        json={"json_metadata": json.dumps(metadata), **body},
    )


def copy(client: Any, dashboard: Any, metadata: dict[str, Any]) -> Any:
    """Copy."""
    return client.post(
        f"/api/v1/dashboard/{dashboard.id}/copy/",
        json={"dashboard_title": "copy", "json_metadata": json.dumps(metadata)},
    )


def post(client: Any, metadata: Any) -> Any:
    """Post."""
    return client.post(
        "/api/v1/dashboard/",
        json={"dashboard_title": "new", "json_metadata": json.dumps(metadata)},
    )


def error_codes(response: Any) -> list[tuple[str, str]]:
    """Error codes."""
    return [(error["field"], error["code"]) for error in response.json["errors"]]


@pytest.mark.parametrize("method", ["put", "copy", "post"])
@pytest.mark.parametrize(
    "limit, bound, enabled, rejected",
    [
        (0, 60, True, False),
        (300, 60, True, True),
        (300, 300, True, False),
        (300, 1800, True, False),
        (300, 60, False, False),
    ],
)
def test_api_enforces_administrator_minimum(
    make_dashboard: Callable[..., Any],
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    method: str,
    limit: int,
    bound: int,
    enabled: bool,
    rejected: bool,
) -> None:
    """Apply the configured minimum on all three API write routes."""
    from superset.extensions import feature_flag_manager

    dashboard = make_dashboard({"auto_refresh_policy": VALID_POLICY})
    mocker.patch.dict(
        current_app.config, {"SUPERSET_DASHBOARD_PERIODICAL_REFRESH_LIMIT": limit}
    )
    mocker.patch.dict(
        feature_flag_manager._feature_flags, {"AUTO_REFRESH_POLICY": enabled}
    )
    policy = {"minimum_refresh_interval": None, "maximum_refresh_interval": bound}
    metadata = {"auto_refresh_policy": policy}
    if method == "post":
        response = post(client, metadata)
    else:
        write = put if method == "put" else copy
        response = write(client, dashboard, metadata)
    if rejected:
        assert response.status_code == 422
        assert error_codes(response) == [(MAX, "invalid_boundary")]
        assert stored(dashboard)["auto_refresh_policy"] == VALID_POLICY
    else:
        assert response.status_code == (201 if method == "post" else 200)
        if method == "put":
            assert stored(dashboard)["auto_refresh_policy"] == policy


@pytest.mark.parametrize("method", ["put", "copy", "post"])
@pytest.mark.parametrize(
    "limit, frequency, enabled, policy, rejected",
    [
        (300, 60, True, {}, True),
        (300, 10, True, {}, True),
        (300, 0, True, {}, False),
        (300, 300, True, {}, False),
        (0, 60, True, {}, False),
        (300, 60, False, {}, False),
        (300, 60, True, None, False),
    ],
)
def test_api_enforces_administrator_minimum_for_default_frequency(
    make_dashboard: Callable[..., Any],
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    method: str,
    limit: int,
    frequency: int,
    enabled: bool,
    policy: dict[str, Any] | None,
    rejected: bool,
) -> None:
    """Refuse a policy default below the minimum when both bounds are No limit."""
    from superset.extensions import feature_flag_manager

    dashboard = make_dashboard({"refresh_frequency": 0})
    mocker.patch.dict(
        current_app.config, {"SUPERSET_DASHBOARD_PERIODICAL_REFRESH_LIMIT": limit}
    )
    mocker.patch.dict(
        feature_flag_manager._feature_flags, {"AUTO_REFRESH_POLICY": enabled}
    )
    metadata = {"auto_refresh_policy": policy, "refresh_frequency": frequency}
    if method == "post":
        response = post(client, metadata)
    else:
        write = put if method == "put" else copy
        response = write(client, dashboard, metadata)
    if rejected:
        assert response.status_code == 422
        assert error_codes(response) == [(FREQ, "below_minimum")]
        assert response.json["errors"][0]["message"] == (
            "The interval must be at least the administrator's minimum of 5 minutes."
        )
        assert stored(dashboard) == {"refresh_frequency": 0}
    else:
        assert response.status_code == (201 if method == "post" else 200)
        if method == "put":
            assert stored(dashboard)["refresh_frequency"] == frequency


ADMIN_MINIMUM_ERROR = {
    "field": "json_metadata.refresh_frequency",
    "code": "below_minimum",
    "message": "The interval must be at least the administrator's minimum of "
    "5 minutes.",
}


@pytest.mark.parametrize(
    "saved",
    [
        pytest.param(
            {"auto_refresh_policy": {"auto_refresh_allowed": True}}, id="allowed"
        ),
        pytest.param({"auto_refresh_policy": {}}, id="empty-policy"),
    ],
)
@pytest.mark.parametrize("method", ["put", "copy"])
def test_api_preserves_only_omitted_default_below_administrator_minimum(
    make_dashboard: Callable[..., Any],
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    method: str,
    saved: dict[str, Any],
) -> None:
    """A low default survives omission, but a copy or echo must meet the limit."""
    from superset.extensions import feature_flag_manager

    saved = {**saved, "refresh_frequency": 60}
    dashboard = make_dashboard(saved)
    mocker.patch.dict(
        current_app.config, {"SUPERSET_DASHBOARD_PERIODICAL_REFRESH_LIMIT": 300}
    )
    mocker.patch.dict(
        feature_flag_manager._feature_flags, {"AUTO_REFRESH_POLICY": True}
    )
    if method == "copy":
        response = copy(client, dashboard, saved)
        assert response.status_code == 422
        assert error_codes(response) == [(FREQ, "below_minimum")]
        assert response.json["adjusted_refresh_settings"] == {
            **saved,
            "refresh_frequency": 300,
        }
    else:
        response = put(client, dashboard, saved)
        assert response.status_code == 422
        assert response.json["errors"] == [ADMIN_MINIMUM_ERROR]
    response = client.put(
        f"/api/v1/dashboard/{dashboard.id}", json={"dashboard_title": "renamed"}
    )
    assert response.status_code == 200
    assert dashboard.dashboard_title == "renamed"
    assert {key: stored(dashboard)[key] for key in saved} == saved
    response = put(client, dashboard, {"refresh_frequency": 60})
    assert response.status_code == 422
    assert response.json["errors"] == [ADMIN_MINIMUM_ERROR]
    response = put(
        client,
        dashboard,
        {"auto_refresh_policy": {"maximum_refresh_interval": 3600}},
    )
    assert response.status_code == 200
    assert stored(dashboard)["refresh_frequency"] == 60


@pytest.mark.parametrize("frequency", [0, 300])
def test_api_way_out_of_a_stored_default_below_administrator_minimum(
    make_dashboard: Callable[..., Any],
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    frequency: int,
) -> None:
    """ "Don't refresh" or a default at the minimum saves."""
    from superset.extensions import feature_flag_manager

    dashboard = make_dashboard(
        {"auto_refresh_policy": {"auto_refresh_allowed": True}, "refresh_frequency": 60}
    )
    mocker.patch.dict(
        current_app.config, {"SUPERSET_DASHBOARD_PERIODICAL_REFRESH_LIMIT": 300}
    )
    mocker.patch.dict(
        feature_flag_manager._feature_flags, {"AUTO_REFRESH_POLICY": True}
    )
    response = put(
        client, dashboard, {"refresh_frequency": frequency}, dashboard_title="ok"
    )
    assert response.status_code == 200
    assert stored(dashboard)["refresh_frequency"] == frequency
    assert dashboard.dashboard_title == "ok"


@pytest.mark.parametrize(
    "enabled, saved",
    [
        pytest.param(True, {"refresh_frequency": 60}, id="no-policy"),
        pytest.param(
            False,
            {
                "auto_refresh_policy": {"auto_refresh_allowed": True},
                "refresh_frequency": 60,
            },
            id="flag-off",
        ),
    ],
)
def test_unrelated_save_keeps_a_low_default_without_policy_or_flag(
    make_dashboard: Callable[..., Any],
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    enabled: bool,
    saved: dict[str, Any],
) -> None:
    """Without a policy, or with the flag off, a low stored default doesn't
    block unrelated saves."""
    from superset.extensions import feature_flag_manager

    dashboard = make_dashboard(saved)
    mocker.patch.dict(
        current_app.config, {"SUPERSET_DASHBOARD_PERIODICAL_REFRESH_LIMIT": 300}
    )
    mocker.patch.dict(
        feature_flag_manager._feature_flags, {"AUTO_REFRESH_POLICY": enabled}
    )
    response = client.put(
        f"/api/v1/dashboard/{dashboard.id}", json={"dashboard_title": "renamed"}
    )
    assert response.status_code == 200
    assert {key: stored(dashboard)[key] for key in saved} == saved


BOUND_MINIMUM_MESSAGE = (
    "The interval must be at least the administrator's minimum of 1 minute."
)


@pytest.mark.parametrize(
    "bounds",
    [
        pytest.param({"minimum_refresh_interval": 30}, id="shortest"),
        pytest.param({"maximum_refresh_interval": 30}, id="longest"),
        pytest.param(
            {"minimum_refresh_interval": 30, "maximum_refresh_interval": 30},
            id="both",
        ),
    ],
)
@pytest.mark.parametrize("frequency", [0, 300])
def test_api_preserves_only_omitted_bounds_below_administrator_minimum(
    make_dashboard: Callable[..., Any],
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    bounds: dict[str, int],
    frequency: int,
) -> None:
    """Omitted low bounds still constrain a new default, even at zero."""
    from superset.extensions import feature_flag_manager

    fields = [f"json_metadata.auto_refresh_policy.{key}" for key in bounds]
    saved = {
        "auto_refresh_policy": {"auto_refresh_allowed": True, **bounds},
        "refresh_frequency": frequency,
    }
    dashboard = make_dashboard(saved)
    mocker.patch.dict(
        current_app.config, {"SUPERSET_DASHBOARD_PERIODICAL_REFRESH_LIMIT": 60}
    )
    mocker.patch.dict(
        feature_flag_manager._feature_flags, {"AUTO_REFRESH_POLICY": True}
    )
    expected = [
        {"field": field, "code": "invalid_boundary", "message": BOUND_MINIMUM_MESSAGE}
        for field in fields
    ]

    response = client.put(
        f"/api/v1/dashboard/{dashboard.id}", json={"dashboard_title": "renamed"}
    )
    assert response.status_code == 200
    assert dashboard.dashboard_title == "renamed"
    assert stored(dashboard) == saved
    response = put(client, dashboard, saved)
    assert response.status_code == 422
    assert response.json["errors"] == expected
    for key, error in zip(bounds, expected, strict=True):
        response = put(
            client,
            dashboard,
            {"auto_refresh_policy": {"auto_refresh_allowed": True, key: 30}},
        )
        assert response.status_code == 422
        assert response.json["errors"] == [error]
    response = put(client, dashboard, {"refresh_frequency": 0 if frequency else 300})
    if not frequency and "maximum_refresh_interval" in bounds:
        assert response.status_code == 422
        assert error_codes(response) == [(FREQ, "above_maximum")]
    else:
        assert response.status_code == 200
        assert stored(dashboard)["refresh_frequency"] == (0 if frequency else 300)
    assert stored(dashboard)["auto_refresh_policy"] == saved["auto_refresh_policy"]


def test_api_repairs_individual_low_settings(
    make_dashboard: Callable[..., Any],
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """A partial repair inherits low active values, but reactivation checks both."""
    from superset.extensions import feature_flag_manager

    mocker.patch.dict(
        current_app.config, {"SUPERSET_DASHBOARD_PERIODICAL_REFRESH_LIMIT": 60}
    )
    mocker.patch.dict(
        feature_flag_manager._feature_flags, {"AUTO_REFRESH_POLICY": True}
    )
    bounds = {"minimum_refresh_interval": 10, "maximum_refresh_interval": 30}
    dashboard = make_dashboard({"auto_refresh_policy": bounds, "refresh_frequency": 30})
    response = put(
        client, dashboard, {"auto_refresh_policy": {"maximum_refresh_interval": 300}}
    )
    assert response.status_code == 200
    assert stored(dashboard)["auto_refresh_policy"] == {
        **bounds,
        "maximum_refresh_interval": 300,
    }
    assert stored(dashboard)["refresh_frequency"] == 30
    response = put(client, dashboard, {"refresh_frequency": 60})
    assert response.status_code == 200
    assert stored(dashboard)["auto_refresh_policy"]["minimum_refresh_interval"] == 10
    response = put(
        client,
        dashboard,
        {
            "auto_refresh_policy": {"auto_refresh_allowed": False},
            "refresh_frequency": 0,
        },
    )
    assert response.status_code == 200
    response = put(client, dashboard, {"auto_refresh_policy": {}})
    assert response.status_code == 422
    assert error_codes(response) == [(MIN, "invalid_boundary")]


@pytest.mark.parametrize("fixed", [None, 60])
def test_api_way_out_of_stored_bounds_below_administrator_minimum(
    make_dashboard: Callable[..., Any],
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    fixed: int | None,
) -> None:
    """A bound set to no limit or at least the minimum saves."""
    from superset.extensions import feature_flag_manager

    dashboard = make_dashboard(
        {
            "auto_refresh_policy": {
                "auto_refresh_allowed": True,
                "minimum_refresh_interval": 30,
                "maximum_refresh_interval": 30,
            },
            "refresh_frequency": 0,
        }
    )
    mocker.patch.dict(
        current_app.config, {"SUPERSET_DASHBOARD_PERIODICAL_REFRESH_LIMIT": 60}
    )
    mocker.patch.dict(
        feature_flag_manager._feature_flags, {"AUTO_REFRESH_POLICY": True}
    )
    response = put(
        client,
        dashboard,
        {
            "auto_refresh_policy": {
                "auto_refresh_allowed": True,
                "minimum_refresh_interval": fixed,
                "maximum_refresh_interval": 30,
            }
        },
    )
    assert response.status_code == 422
    assert error_codes(response) == [(MAX, "invalid_boundary")]

    policy = {
        "auto_refresh_allowed": True,
        "minimum_refresh_interval": fixed,
        "maximum_refresh_interval": None if fixed is None else 3600,
    }
    response = put(
        client, dashboard, {"auto_refresh_policy": policy}, dashboard_title="ok"
    )
    assert response.status_code == 200
    assert stored(dashboard)["auto_refresh_policy"] == policy
    assert dashboard.dashboard_title == "ok"


@pytest.mark.parametrize(
    "enabled, policy",
    [
        pytest.param(
            True,
            {"auto_refresh_allowed": False, "minimum_refresh_interval": 30},
            id="prohibited",
        ),
        pytest.param(
            False,
            {"auto_refresh_allowed": True, "minimum_refresh_interval": 30},
            id="flag-off",
        ),
    ],
)
def test_unrelated_save_keeps_a_low_bound_when_prohibited_or_flag_off(
    make_dashboard: Callable[..., Any],
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    enabled: bool,
    policy: dict[str, Any],
) -> None:
    """A low stored bound doesn't block unrelated saves while auto-refresh is
    prohibited or the flag is off."""
    from superset.extensions import feature_flag_manager

    saved = {"auto_refresh_policy": policy, "refresh_frequency": 0}
    dashboard = make_dashboard(saved)
    mocker.patch.dict(
        current_app.config, {"SUPERSET_DASHBOARD_PERIODICAL_REFRESH_LIMIT": 60}
    )
    mocker.patch.dict(
        feature_flag_manager._feature_flags, {"AUTO_REFRESH_POLICY": enabled}
    )
    response = client.put(
        f"/api/v1/dashboard/{dashboard.id}", json={"dashboard_title": "renamed"}
    )
    assert response.status_code == 200
    assert stored(dashboard) == saved


@pytest.mark.parametrize("policy", [{}, {"auto_refresh_policy": None}])
@pytest.mark.parametrize("frequency", ["60", 60.5, -5, 45])
def test_no_policy_behaves_as_before(
    make_dashboard: Callable[..., Any],
    client: Any,
    full_api_access: None,
    policy: dict[str, Any],
    frequency: Any,
) -> None:
    """Check no policy behaves as before."""
    dashboard = make_dashboard({})
    metadata = {**policy, "refresh_frequency": frequency}

    assert put(client, dashboard, metadata).status_code == 200
    assert stored(dashboard)["refresh_frequency"] == frequency
    assert "auto_refresh_policy" not in stored(dashboard)
    assert copy(client, dashboard, metadata).status_code == 200
    assert post(client, metadata).status_code == 201
    assert history() == []


def test_policy_examples(
    make_dashboard: Callable[..., Any], client: Any, full_api_access: None
) -> None:
    """Check policy examples."""
    dashboard = make_dashboard({})
    valid = {"refresh_frequency": 60, "auto_refresh_policy": VALID_POLICY}
    assert put(client, dashboard, valid).status_code == 200
    assert stored(dashboard)["auto_refresh_policy"] == VALID_POLICY

    response = put(client, dashboard, {**valid, "refresh_frequency": 10})

    assert response.status_code == 422
    assert response.json["errors"] == [
        {
            "field": "json_metadata.refresh_frequency",
            "code": "below_minimum",
            "message": "Refresh frequency must be 30 seconds or greater.",
        }
    ]
    assert response.json["message"] == {
        "json_metadata.refresh_frequency": [
            "Refresh frequency must be 30 seconds or greater."
        ]
    }
    assert stored(dashboard)["refresh_frequency"] == 60


MIN = "json_metadata.auto_refresh_policy.minimum_refresh_interval"
MAX = "json_metadata.auto_refresh_policy.maximum_refresh_interval"
FREQ = "json_metadata.refresh_frequency"
POLICY = "json_metadata.auto_refresh_policy"


@pytest.mark.parametrize(
    "policy, frequency, expected",
    [
        ("x", 0, [("json_metadata.auto_refresh_policy", "invalid_policy")]),
        ({"zz": 1}, 45, [("json_metadata.auto_refresh_policy.zz", "invalid_policy")]),
        (
            {"auto_refresh_allowed": "true"},
            45,
            [
                (
                    "json_metadata.auto_refresh_policy.auto_refresh_allowed",
                    "invalid_policy",
                )
            ],
        ),
        ({"minimum_refresh_interval": 0}, 0, [(MIN, "invalid_boundary")]),
        ({"minimum_refresh_interval": -1}, 0, [(MIN, "invalid_boundary")]),
        ({"minimum_refresh_interval": 1.5}, 0, [(MIN, "invalid_boundary")]),
        ({"minimum_refresh_interval": "30"}, 0, [(MIN, "invalid_boundary")]),
        ({"minimum_refresh_interval": True}, 0, [(MIN, "invalid_boundary")]),
        (
            {"maximum_refresh_interval": {"value": 30, "unit": "seconds"}},
            0,
            [(MAX, "invalid_boundary")],
        ),
        (
            {"maximum_refresh_interval": {"value": 1, "unit": "days"}},
            0,
            [(MAX, "invalid_boundary")],
        ),
        (
            {"maximum_refresh_interval": {"value": 30, "unit": "seconds", "x": 1}},
            0,
            [(MAX, "invalid_boundary")],
        ),
        ({"minimum_refresh_interval": 45}, 0, [(MIN, "invalid_boundary")]),
        (
            {"maximum_refresh_interval": 7200},
            0,
            [(MAX, "invalid_boundary")],
        ),
        (
            {
                "minimum_refresh_interval": 3600,
                "maximum_refresh_interval": 30,
            },
            0,
            [
                (MIN, "minimum_greater_than_maximum"),
                (MAX, "minimum_greater_than_maximum"),
            ],
        ),
        (
            {
                "auto_refresh_allowed": False,
                "minimum_refresh_interval": 3600,
                "maximum_refresh_interval": 30,
            },
            0,
            [
                (MIN, "minimum_greater_than_maximum"),
                (MAX, "minimum_greater_than_maximum"),
            ],
        ),
        (PROHIBITED, 60, [(FREQ, "auto_refresh_prohibited")]),
        ({}, "60", [(FREQ, "invalid_refresh_frequency")]),
        ({}, 60.0, []),
        ({}, 60.5, [(FREQ, "invalid_refresh_frequency")]),
        ({}, -5, [(FREQ, "invalid_refresh_frequency")]),
        ({}, 45, [(FREQ, "custom_not_allowed")]),
        ({"minimum_refresh_interval": 30}, 10, [(FREQ, "below_minimum")]),
        (
            {"maximum_refresh_interval": 3600},
            21600,
            [(FREQ, "above_maximum")],
        ),
        ({"minimum_refresh_interval": 60}, 60, []),
    ],
)
def test_put_rules(
    make_dashboard: Callable[..., Any],
    client: Any,
    full_api_access: None,
    policy: Any,
    frequency: Any,
    expected: list[tuple[str, str]],
) -> None:
    """Check put rules."""
    dashboard = make_dashboard({})
    response = put(
        client,
        dashboard,
        {"auto_refresh_policy": policy, "refresh_frequency": frequency},
    )

    if expected:
        assert response.status_code == 422
        assert error_codes(response) == expected
        assert stored(dashboard) == {}
    else:
        assert response.status_code == 200
        assert stored(dashboard)["auto_refresh_policy"] == policy


def test_equal_bounds_are_accepted(
    make_dashboard: Callable[..., Any], client: Any, full_api_access: None
) -> None:
    """Equal minimum and maximum bounds are accepted."""
    dashboard = make_dashboard({})
    policy = {
        "minimum_refresh_interval": 60,
        "maximum_refresh_interval": 60,
    }
    response = put(
        client, dashboard, {"auto_refresh_policy": policy, "refresh_frequency": 60}
    )
    assert response.status_code == 200


@pytest.mark.parametrize("frequency, status", [(45, 422), (60, 200)])
def test_empty_policy_defaults(
    make_dashboard: Callable[..., Any],
    client: Any,
    full_api_access: None,
    frequency: int,
    status: int,
) -> None:
    """Check empty policy defaults."""
    dashboard = make_dashboard({})
    response = put(
        client, dashboard, {"auto_refresh_policy": {}, "refresh_frequency": frequency}
    )
    assert response.status_code == status
    if status == 422:
        assert error_codes(response) == [(FREQ, "custom_not_allowed")]


def test_prohibited_keeps_bounds_and_rechecks_them(
    make_dashboard: Callable[..., Any], client: Any, full_api_access: None
) -> None:
    """Check prohibited keeps bounds and rechecks them."""
    dashboard = make_dashboard({})
    off = {"auto_refresh_allowed": False, "minimum_refresh_interval": 45}

    assert (
        put(client, dashboard, {"auto_refresh_policy": PROHIBITED}).status_code == 200
    )
    response = put(
        client, dashboard, {"auto_refresh_policy": PROHIBITED, "refresh_frequency": 60}
    )
    assert error_codes(response) == [(FREQ, "auto_refresh_prohibited")]
    assert put(client, dashboard, {"auto_refresh_policy": off}).status_code == 200

    response = put(
        client,
        dashboard,
        {"auto_refresh_policy": {**off, "auto_refresh_allowed": True}},
    )
    assert response.status_code == 422
    assert error_codes(response) == [(MIN, "invalid_boundary")]


def test_put_merges_the_stored_policy(
    make_dashboard: Callable[..., Any], client: Any, full_api_access: None
) -> None:
    """Check put merges the stored policy."""
    policy = {"minimum_refresh_interval": 30}
    dashboard = make_dashboard({"auto_refresh_policy": policy, "stagger_time": 5})

    assert put(client, dashboard, {"color_scheme": "blue"}).status_code == 200
    metadata = stored(dashboard)
    assert metadata["auto_refresh_policy"] == policy
    assert metadata["color_scheme"] == "blue"
    assert metadata["stagger_time"] == 5

    response = put(client, dashboard, {"refresh_frequency": 10})
    assert error_codes(response) == [(FREQ, "below_minimum")]

    assert put(client, dashboard, {"auto_refresh_policy": None}).status_code == 200
    assert "auto_refresh_policy" not in stored(dashboard)
    assert put(client, dashboard, {"refresh_frequency": 45}).status_code == 200


KEPT_INVERTED = {
    "auto_refresh_allowed": False,
    "minimum_refresh_interval": 3600,
    "maximum_refresh_interval": 60,
}
KEPT_VALID = {
    "auto_refresh_allowed": False,
    "minimum_refresh_interval": 60,
    "maximum_refresh_interval": 3600,
}
ALLOW_ONLY = {"auto_refresh_allowed": True}


@pytest.mark.parametrize("method", ["put", "copy"])
def test_allow_only_policy_restores_and_rechecks_the_kept_limits(
    method: str, make_dashboard: Callable[..., Any], client: Any, full_api_access: None
) -> None:
    """An "allow" without limits keeps the stored limits and checks them again."""
    write = put if method == "put" else copy
    dashboard = make_dashboard({"auto_refresh_policy": KEPT_INVERTED})

    response = write(client, dashboard, {"auto_refresh_policy": ALLOW_ONLY})
    assert response.status_code == 422
    assert error_codes(response) == [
        (MIN, "minimum_greater_than_maximum"),
        (MAX, "minimum_greater_than_maximum"),
    ]
    assert stored(dashboard)["auto_refresh_policy"] == KEPT_INVERTED
    assert history() == []

    dashboard.json_metadata = json.dumps({"auto_refresh_policy": KEPT_VALID})
    db.session.commit()
    response = write(client, dashboard, {"auto_refresh_policy": ALLOW_ONLY})
    assert response.status_code in (200, 201)
    target = (
        dashboard
        if method == "put"
        else db.session.get(type(dashboard), response.json["result"]["id"])
    )
    assert stored(target)["auto_refresh_policy"] == {
        **KEPT_VALID,
        "auto_refresh_allowed": True,
    }


def test_null_limits_clear_the_kept_limits(
    make_dashboard: Callable[..., Any], client: Any, full_api_access: None
) -> None:
    """Only a limit sent as null clears it."""
    dashboard = make_dashboard({"auto_refresh_policy": KEPT_INVERTED})
    cleared = {**ALLOW_ONLY, "minimum_refresh_interval": None}

    response = put(client, dashboard, {"auto_refresh_policy": cleared})
    assert response.status_code == 200
    assert stored(dashboard)["auto_refresh_policy"] == {
        **cleared,
        "maximum_refresh_interval": 60,
    }


def test_allow_only_policy_replaces_the_kept_limits_with_the_flag_off(
    make_dashboard: Callable[..., Any],
    client: Any,
    full_api_access: None,
    disable_policy: None,
) -> None:
    """With the flag off a written policy replaces the stored one as before."""
    dashboard = make_dashboard({"auto_refresh_policy": KEPT_INVERTED})
    assert (
        put(client, dashboard, {"auto_refresh_policy": ALLOW_ONLY}).status_code == 200
    )
    assert stored(dashboard)["auto_refresh_policy"] == ALLOW_ONLY


STORED_PROHIBITED = {"auto_refresh_policy": PROHIBITED, "refresh_frequency": 60}
PROHIBITED_MESSAGE = (
    "Auto-refresh isn't allowed on this dashboard. Set refresh frequency to \"Don't "
    'refresh".'
)


@pytest.mark.parametrize(
    "body",
    [
        {"dashboard_title": "renamed"},
        {"position_json": json.dumps({"ROOT_ID": {"type": "ROOT"}})},
        {
            "dashboard_title": "renamed",
            "json_metadata": json.dumps({**STORED_PROHIBITED, "color_scheme": "x"}),
        },
    ],
    ids=["title", "layout", "full-resend"],
)
def test_put_rejects_a_stored_prohibited_policy_with_a_positive_frequency(
    body: dict[str, Any],
    make_dashboard: Callable[..., Any],
    client: Any,
    full_api_access: None,
) -> None:
    """A save that keeps prohibited auto-refresh with a positive default fails."""
    dashboard = make_dashboard(STORED_PROHIBITED)
    response = client.put(f"/api/v1/dashboard/{dashboard.id}", json=body)
    assert response.status_code == 422
    assert response.json["errors"] == [
        {
            "field": FREQ,
            "code": "auto_refresh_prohibited",
            "message": PROHIBITED_MESSAGE,
        }
    ]
    db.session.refresh(dashboard)
    assert dashboard.dashboard_title == "my dashboard"
    assert dashboard.position_json is None
    assert stored(dashboard) == STORED_PROHIBITED
    assert history() == []


def test_put_with_zero_frequency_fixes_a_stored_prohibited_policy(
    make_dashboard: Callable[..., Any], client: Any, full_api_access: None
) -> None:
    """Setting the default to Don't refresh is the way out."""
    dashboard = make_dashboard(STORED_PROHIBITED)
    response = put(client, dashboard, {"refresh_frequency": 0}, dashboard_title="ok")
    assert response.status_code == 200
    assert stored(dashboard)["auto_refresh_policy"] == PROHIBITED
    assert stored(dashboard)["refresh_frequency"] == 0
    assert dashboard.dashboard_title == "ok"


INVERTED = {"minimum_refresh_interval": 3600, "maximum_refresh_interval": 60}


@pytest.mark.parametrize("allowed", [False, True])
@pytest.mark.parametrize("resend_policy", [False, True])
def test_put_with_zero_frequency_is_a_way_out_of_stored_inverted_bounds(
    allowed: bool,
    resend_policy: bool,
    make_dashboard: Callable[..., Any],
    client: Any,
    full_api_access: None,
) -> None:
    """Don't refresh saves under any stored policy, even inverted bounds."""
    policy = {"auto_refresh_allowed": allowed, **INVERTED}
    dashboard = make_dashboard({"auto_refresh_policy": policy, "refresh_frequency": 30})

    metadata: dict[str, Any] = {"refresh_frequency": 0}
    if resend_policy:
        metadata["auto_refresh_policy"] = policy
    response = put(client, dashboard, metadata, dashboard_title="renamed")
    assert response.status_code == 200
    assert stored(dashboard)["auto_refresh_policy"] == policy
    assert stored(dashboard)["refresh_frequency"] == 0
    assert dashboard.dashboard_title == "renamed"


REFUSED_ODD_STORED = [
    pytest.param({"auto_refresh_allowed": "false"}, 60, id="switch-as-text"),
    pytest.param(
        {
            "auto_refresh_allowed": True,
            "minimum_refresh_interval": "300",
            "maximum_refresh_interval": 3600,
        },
        1800,
        id="bound-as-text",
    ),
    pytest.param({"auto_refresh_allowed": False, "other": 1}, 30, id="unknown-key"),
    pytest.param({"auto_refresh_allowed": False}, 30.5, id="non-whole-frequency"),
    pytest.param("off", 60, id="not-an-object"),
]


@pytest.mark.parametrize("policy, frequency", REFUSED_ODD_STORED)
def test_unrelated_save_refuses_a_malformed_or_prohibited_stored_policy(
    policy: Any,
    frequency: Any,
    make_dashboard: Callable[..., Any],
    client: Any,
    full_api_access: None,
) -> None:
    """Odd stored shapes can't keep a default that viewers never run."""
    metadata = {"auto_refresh_policy": policy, "refresh_frequency": frequency}
    dashboard = make_dashboard(metadata)

    response = client.put(
        f"/api/v1/dashboard/{dashboard.id}", json={"dashboard_title": "renamed"}
    )
    assert response.status_code == 422
    assert response.json["errors"] == [
        {
            "field": FREQ,
            "code": "auto_refresh_prohibited",
            "message": PROHIBITED_MESSAGE,
        }
    ]
    assert dashboard.dashboard_title == "my dashboard"

    response = put(client, dashboard, {"refresh_frequency": 0}, dashboard_title="ok")
    assert response.status_code == 200
    assert stored(dashboard)["auto_refresh_policy"] == policy
    assert stored(dashboard)["refresh_frequency"] == 0


@pytest.mark.parametrize("policy, frequency", REFUSED_ODD_STORED)
def test_unrelated_save_keeps_a_malformed_stored_policy_with_the_flag_off(
    policy: Any,
    frequency: Any,
    make_dashboard: Callable[..., Any],
    client: Any,
    full_api_access: None,
    disable_policy: None,
) -> None:
    """With the flag off odd stored shapes don't block unrelated saves."""
    dashboard = make_dashboard(
        {"auto_refresh_policy": policy, "refresh_frequency": frequency}
    )
    response = client.put(
        f"/api/v1/dashboard/{dashboard.id}", json={"dashboard_title": "renamed"}
    )
    assert response.status_code == 200


def test_unrelated_save_keeps_a_malformed_stored_policy_without_a_default(
    make_dashboard: Callable[..., Any], client: Any, full_api_access: None
) -> None:
    """A malformed policy with "Don't refresh" doesn't block unrelated saves."""
    dashboard = make_dashboard(
        {"auto_refresh_policy": {"auto_refresh_allowed": "false"}}
    )
    response = client.put(
        f"/api/v1/dashboard/{dashboard.id}", json={"dashboard_title": "renamed"}
    )
    assert response.status_code == 200


def test_put_without_metadata_keeps_a_stored_prohibited_policy_with_the_flag_off(
    make_dashboard: Callable[..., Any],
    client: Any,
    full_api_access: None,
    disable_policy: None,
) -> None:
    """With the flag off unrelated writes keep saving."""
    dashboard = make_dashboard(STORED_PROHIBITED)
    response = client.put(
        f"/api/v1/dashboard/{dashboard.id}", json={"dashboard_title": "renamed"}
    )
    assert response.status_code == 200
    assert stored(dashboard) == STORED_PROHIBITED
    assert history() == []


@pytest.mark.parametrize(
    "path, body",
    [
        ("filters", {"modified": [], "deleted": [], "reordered": []}),
        ("chart_customizations", {"modified": [], "deleted": [], "reordered": []}),
        ("colors", {"color_scheme": "blue"}),
        ("colors?mark_updated=false", {"color_scheme": "blue"}),
    ],
)
def test_partial_saves_reject_a_stored_prohibited_policy_with_a_positive_frequency(
    path: str,
    body: dict[str, Any],
    make_dashboard: Callable[..., Any],
    client: Any,
    full_api_access: None,
) -> None:
    """Filter, chart customization and colors saves fail the same way."""
    dashboard = make_dashboard(STORED_PROHIBITED)
    response = client.put(f"/api/v1/dashboard/{dashboard.id}/{path}", json=body)
    assert response.status_code == 422
    assert error_codes(response) == [(FREQ, "auto_refresh_prohibited")]
    assert stored(dashboard) == STORED_PROHIBITED


def test_colors_endpoint_retains_policy(
    make_dashboard: Callable[..., Any], client: Any, full_api_access: None
) -> None:
    """Check colors endpoint retains policy."""
    dashboard = make_dashboard(
        {"auto_refresh_policy": PROHIBITED, "refresh_frequency": 0}
    )
    response = client.put(
        f"/api/v1/dashboard/{dashboard.id}/colors",
        json={"color_scheme": "blue"},
    )
    assert response.status_code == 200
    assert stored(dashboard)["refresh_frequency"] == 0
    assert stored(dashboard)["auto_refresh_policy"] == PROHIBITED


def test_colors_sync_skips_a_stored_policy_that_no_longer_passes(
    make_dashboard: Callable[..., Any], client: Any, full_api_access: None
) -> None:
    """Background colors sync saves on a dashboard whose stored policy fails."""
    policy = {
        "minimum_refresh_interval": 120,
        "maximum_refresh_interval": 240,
    }
    dashboard = make_dashboard({"auto_refresh_policy": policy})

    response = client.put(
        f"/api/v1/dashboard/{dashboard.id}/colors?mark_updated=false",
        json={"color_scheme": "blue"},
    )
    assert response.status_code == 200
    assert stored(dashboard)["color_scheme"] == "blue"
    assert stored(dashboard)["auto_refresh_policy"] == policy
    assert history() == []

    response = put(client, dashboard, {"color_scheme": "red"})
    assert response.status_code == 200
    assert stored(dashboard)["color_scheme"] == "red"


def test_filters_and_chart_customizations_retain_policy(
    make_dashboard: Callable[..., Any], client: Any, full_api_access: None
) -> None:
    """Check filters and chart customizations retain policy."""
    dashboard = make_dashboard(
        {"auto_refresh_policy": PROHIBITED, "refresh_frequency": 0}
    )
    for path in ("filters", "chart_customizations"):
        response = client.put(
            f"/api/v1/dashboard/{dashboard.id}/{path}",
            json={"modified": [], "deleted": [], "reordered": []},
        )
        assert response.status_code == 200, path
        assert stored(dashboard)["auto_refresh_policy"] == PROHIBITED


LAYOUT_POSITIONS = {
    "DASHBOARD_VERSION_KEY": "v2",
    "ROOT_ID": {"type": "ROOT", "id": "ROOT_ID", "children": ["GRID_ID"]},
    "GRID_ID": {
        "type": "GRID",
        "id": "GRID_ID",
        "children": [],
        "parents": ["ROOT_ID"],
    },
}


def test_layout_and_filter_saves_keep_low_refresh_settings(
    make_dashboard: Callable[..., Any],
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Changing the layout or filters keeps all omitted refresh fields."""
    mocker.patch.dict(
        current_app.config, {"SUPERSET_DASHBOARD_PERIODICAL_REFRESH_LIMIT": 60}
    )
    saved = {
        "auto_refresh_policy": {
            "minimum_refresh_interval": 10,
            "maximum_refresh_interval": 30,
        },
        "refresh_frequency": 30,
    }
    dashboard = make_dashboard(saved)
    response = put(client, dashboard, {"positions": LAYOUT_POSITIONS})
    assert response.status_code == 200
    response = client.put(
        f"/api/v1/dashboard/{dashboard.id}/filters",
        json={"modified": [], "deleted": [], "reordered": []},
    )
    assert response.status_code == 200
    metadata = stored(dashboard)
    assert {key: metadata[key] for key in saved} == saved
    assert history() == []


def test_layout_save_without_refresh_keys_keeps_a_co_owner_prohibit(
    make_dashboard: Callable[..., Any], client: Any, full_api_access: None
) -> None:
    """An edit-mode save that leaves out the refresh keys keeps the stored ones."""
    loaded = {
        "auto_refresh_allowed": True,
        "minimum_refresh_interval": 60,
        "maximum_refresh_interval": 3600,
    }
    dashboard = make_dashboard(
        {"auto_refresh_policy": loaded, "refresh_frequency": 300}
    )
    prohibit = {"auto_refresh_policy": PROHIBITED, "refresh_frequency": 0}
    assert put(client, dashboard, prohibit).status_code == 200

    response = put(
        client, dashboard, {"positions": LAYOUT_POSITIONS, "color_scheme": "blue"}
    )

    assert response.status_code == 200
    metadata = stored(dashboard)
    assert metadata["auto_refresh_policy"] == {**loaded, **PROHIBITED}
    assert metadata["refresh_frequency"] == 0
    assert metadata["color_scheme"] == "blue"
    assert json.loads(dashboard.position_json)["GRID_ID"]["id"] == "GRID_ID"


def test_layout_save_without_refresh_keys_keeps_a_co_owner_frequency(
    make_dashboard: Callable[..., Any], client: Any, full_api_access: None
) -> None:
    """A save that leaves out the refresh keys keeps a stored non-zero frequency."""
    dashboard = make_dashboard(
        {
            "auto_refresh_policy": {
                "auto_refresh_allowed": True,
                "minimum_refresh_interval": 60,
                "maximum_refresh_interval": 3600,
            },
            "refresh_frequency": 300,
        }
    )
    co_owner_policy = {
        "auto_refresh_allowed": True,
        "minimum_refresh_interval": 300,
        "maximum_refresh_interval": 3600,
    }
    co_owner = {"auto_refresh_policy": co_owner_policy, "refresh_frequency": 1800}
    assert put(client, dashboard, co_owner).status_code == 200
    assert stored(dashboard)["refresh_frequency"] == 1800

    response = put(
        client, dashboard, {"positions": LAYOUT_POSITIONS, "color_scheme": "blue"}
    )

    assert response.status_code == 200
    metadata = stored(dashboard)
    assert metadata["auto_refresh_policy"] == co_owner_policy
    assert metadata["refresh_frequency"] == 1800
    assert metadata["color_scheme"] == "blue"


@pytest.mark.parametrize("path", ["filters", "chart_customizations"])
def test_filter_saves_skip_a_stored_policy_that_no_longer_passes(
    path: str, make_dashboard: Callable[..., Any], client: Any, full_api_access: None
) -> None:
    """Filter and chart customization saves work on a stored policy that fails."""
    policy = {
        "minimum_refresh_interval": 120,
        "maximum_refresh_interval": 240,
    }
    dashboard = make_dashboard({"auto_refresh_policy": policy})

    response = client.put(
        f"/api/v1/dashboard/{dashboard.id}/{path}",
        json={"modified": [], "deleted": [], "reordered": []},
    )
    assert response.status_code == 200
    assert stored(dashboard)["auto_refresh_policy"] == policy
    assert history() == []


def test_unchanged_policy_skips_the_list_check(
    make_dashboard: Callable[..., Any],
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """An unchanged policy preserves bounds removed from the interval list."""
    policy = {"minimum_refresh_interval": 60}
    dashboard = make_dashboard({"auto_refresh_policy": policy})
    mocker.patch.dict(
        current_app.config, {"DASHBOARD_AUTO_REFRESH_INTERVALS": without(60)}
    )

    assert (
        put(
            client, dashboard, {"auto_refresh_policy": policy, "refresh_frequency": 0}
        ).status_code
        == 200
    )

    response = put(
        client,
        dashboard,
        {
            "auto_refresh_policy": {
                **policy,
                "maximum_refresh_interval": 3600,
            }
        },
    )
    assert error_codes(response) == [(MIN, "invalid_boundary")]

    response = put(
        client,
        dashboard,
        {
            "auto_refresh_policy": {
                "minimum_refresh_interval": None,
                "maximum_refresh_interval": 3600,
            },
            "refresh_frequency": 60,
        },
    )
    assert error_codes(response) == [(FREQ, "custom_not_allowed")]

    response = put(client, dashboard, {"refresh_frequency": 30})
    assert error_codes(response) == [(FREQ, "below_minimum")]


def test_outdated_bounds_allow_unrelated_saves(
    make_dashboard: Callable[..., Any],
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Outdated bounds allow unrelated saves."""
    policy = {"minimum_refresh_interval": 86400}
    dashboard = make_dashboard({"auto_refresh_policy": policy})
    mocker.patch.dict(
        current_app.config, {"DASHBOARD_AUTO_REFRESH_INTERVALS": without(86400)}
    )

    assert put(client, dashboard, {"color_scheme": "x"}).status_code == 200
    assert stored(dashboard)["auto_refresh_policy"] == policy
    response = put(
        client, dashboard, {"auto_refresh_policy": policy, "refresh_frequency": 0}
    )
    assert error_codes(response) == [(MIN, "no_standard_interval")]

    response = put(client, dashboard, {"auto_refresh_policy": {**policy, **PROHIBITED}})
    assert response.status_code == 200


def test_equal_bounds_left_the_list_on_put_and_copy(
    make_dashboard: Callable[..., Any],
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Unrelated updates preserve outdated equal bounds; copy validates them."""
    policy = {
        "minimum_refresh_interval": 60,
        "maximum_refresh_interval": 60,
    }
    dashboard = make_dashboard({"auto_refresh_policy": policy})
    mocker.patch.dict(
        current_app.config, {"DASHBOARD_AUTO_REFRESH_INTERVALS": without(60)}
    )
    expected = [(MIN, "invalid_boundary"), (MAX, "invalid_boundary")]

    assert put(client, dashboard, {"color_scheme": "x"}).status_code == 200
    assert put(client, dashboard, {"refresh_frequency": 0}).status_code == 200
    response = put(client, dashboard, {"auto_refresh_policy": policy})
    assert error_codes(response) == [
        (MIN, "no_standard_interval"),
        (MAX, "no_standard_interval"),
    ]
    assert history() == []
    response = copy(client, dashboard, {})
    assert response.status_code == 422
    assert error_codes(response) == expected
    assert response.json["adjusted_refresh_settings"] == {
        "auto_refresh_policy": {
            "minimum_refresh_interval": 300,
            "maximum_refresh_interval": 300,
        },
        "refresh_frequency": 0,
    }


def test_copy_checks_the_original_policy(
    make_dashboard: Callable[..., Any], client: Any, full_api_access: None
) -> None:
    """Check copy checks the original policy."""
    from superset.models.dashboard import Dashboard

    dashboard = make_dashboard({"auto_refresh_policy": PROHIBITED})

    response = copy(client, dashboard, {"refresh_frequency": 10})
    assert response.status_code == 422
    assert error_codes(response) == [(FREQ, "auto_refresh_prohibited")]

    before = db.session.query(Dashboard).count()
    response = copy(
        client,
        dashboard,
        {"auto_refresh_policy": {"minimum_refresh_interval": 45}},
    )
    assert response.status_code == 422
    assert error_codes(response) == [(MIN, "invalid_boundary")]
    assert db.session.query(Dashboard).count() == before

    response = copy(
        client,
        dashboard,
        {"auto_refresh_policy": VALID_POLICY, "refresh_frequency": 60},
    )
    assert response.status_code == 200
    new = db.session.get(Dashboard, response.json["result"]["id"])
    assert json.loads(new.json_metadata)["auto_refresh_policy"] == VALID_POLICY

    response = copy(
        client, dashboard, {"auto_refresh_policy": None, "refresh_frequency": 10}
    )
    assert response.status_code == 200
    new = db.session.get(Dashboard, response.json["result"]["id"])
    assert "auto_refresh_policy" not in json.loads(new.json_metadata)
    assert json.loads(new.json_metadata)["refresh_frequency"] == 10


def test_copy_keeps_the_original_policy(
    make_dashboard: Callable[..., Any], client: Any, full_api_access: None
) -> None:
    """Check copy keeps the original policy."""
    from superset.models.dashboard import Dashboard

    dashboard = make_dashboard({"auto_refresh_policy": VALID_POLICY})
    response = copy(client, dashboard, {"refresh_frequency": 60})
    new = db.session.get(Dashboard, response.json["result"]["id"])
    assert json.loads(new.json_metadata)["auto_refresh_policy"] == VALID_POLICY


def test_copy_invalid_parameters_are_422(
    make_dashboard: Callable[..., Any], client: Any, full_api_access: None
) -> None:
    """Check copy invalid parameters are 422."""
    dashboard = make_dashboard({})
    response = client.post(
        f"/api/v1/dashboard/{dashboard.id}/copy/",
        json={"dashboard_title": "", "json_metadata": "{}"},
    )
    assert response.status_code == 422


def test_post_checks_the_policy(
    make_dashboard: Callable[..., Any], client: Any, full_api_access: None
) -> None:
    """Check post checks the policy."""
    from superset.models.dashboard import Dashboard

    existing = make_dashboard({})
    assert existing.id
    before = db.session.query(Dashboard).count()

    response = post(
        client, {"auto_refresh_policy": VALID_POLICY, "refresh_frequency": 10}
    )
    assert response.status_code == 422
    assert error_codes(response) == [(FREQ, "below_minimum")]
    assert db.session.query(Dashboard).count() == before

    response = post(client, {"auto_refresh_policy": {"minimum_refresh_interval": 45}})
    assert response.status_code == 422
    assert error_codes(response) == [(MIN, "invalid_boundary")]
    assert db.session.query(Dashboard).count() == before


def test_post_stores_valid_policy(
    make_dashboard: Callable[..., Any], client: Any, full_api_access: None
) -> None:
    """Create stores an accepted policy unchanged."""
    from superset.models.dashboard import Dashboard

    existing = make_dashboard({})
    assert existing.id
    response = post(
        client, {"auto_refresh_policy": VALID_POLICY, "refresh_frequency": 60}
    )
    assert response.status_code == 201
    new = db.session.get(Dashboard, response.json["id"])
    assert json.loads(new.json_metadata)["auto_refresh_policy"] == VALID_POLICY


def test_history_rows(
    make_dashboard: Callable[..., Any], client: Any, full_api_access: None
) -> None:
    """Check history rows."""
    dashboard = make_dashboard({})

    assert (
        put(client, dashboard, {"auto_refresh_policy": PROHIBITED}).status_code == 200
    )
    assert (
        put(client, dashboard, {"auto_refresh_policy": PROHIBITED}).status_code == 200
    )
    assert put(client, dashboard, {"refresh_frequency": 60}).status_code == 422
    assert put(client, dashboard, {"color_scheme": "x"}).status_code == 200
    assert (
        put(
            client, dashboard, {"auto_refresh_policy": {}, "refresh_frequency": 60}
        ).status_code
        == 200
    )
    assert (
        put(
            client, dashboard, {"auto_refresh_policy": {}, "refresh_frequency": 10}
        ).status_code
        == 200
    )
    copied = copy(client, dashboard, {}).json["result"]["id"]
    created = post(client, {"auto_refresh_policy": PROHIBITED}).json["id"]
    assert post(client, {"auto_refresh_policy": None}).status_code == 201

    common = {"user_id": USER_ID}
    assert history() == [
        {
            **common,
            "dashboard_id": dashboard.id,
            "old": None,
            "new": PROHIBITED,
            "source": "put",
        },
        {
            **common,
            "dashboard_id": dashboard.id,
            "old": PROHIBITED,
            "new": {},
            "source": "put",
        },
        {**common, "dashboard_id": copied, "old": None, "new": {}, "source": "copy"},
        {
            **common,
            "dashboard_id": created,
            "old": None,
            "new": PROHIBITED,
            "source": "post",
        },
    ]


@pytest.mark.parametrize("wipe", ["", None])
def test_empty_metadata_preserves_stored_policy(
    make_dashboard: Callable[..., Any],
    client: Any,
    full_api_access: None,
    wipe: Any,
) -> None:
    """Check empty metadata preserves stored policy."""
    dashboard = make_dashboard({"auto_refresh_policy": PROHIBITED})
    response = client.put(
        f"/api/v1/dashboard/{dashboard.id}", json={"json_metadata": wipe}
    )
    assert response.status_code == 200
    assert stored(dashboard)["auto_refresh_policy"] == PROHIBITED
    assert history() == []


def test_non_owner_put_is_forbidden_and_changes_nothing(
    make_dashboard: Callable[..., Any],
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Check non owner put is forbidden and changes nothing."""
    mocker.patch(
        "superset.commands.dashboard.update.security_manager.raise_for_editorship",
        side_effect=SupersetSecurityException(
            SupersetError(
                error_type=SupersetErrorType.MISSING_OWNERSHIP_ERROR,
                message="You don't have the rights to alter this dashboard",
                level=ErrorLevel.ERROR,
            )
        ),
    )
    before = {"refresh_frequency": 0, "auto_refresh_policy": PROHIBITED}
    dashboard = make_dashboard(before)

    response = put(
        client,
        dashboard,
        {"refresh_frequency": 30, "auto_refresh_policy": VALID_POLICY},
    )

    assert response.status_code == 403
    assert stored(dashboard) == before
    assert history() == []


def test_mixed_errors(
    make_dashboard: Callable[..., Any],
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Check mixed errors."""
    mocker.patch.object(security_manager, "get_user_by_id", return_value=None)
    dashboard = make_dashboard({})
    response = put(
        client,
        dashboard,
        {"auto_refresh_policy": PROHIBITED, "refresh_frequency": 60},
        editors=[{"type": "user", "id": 9999}],
    )
    assert response.status_code == 422
    assert set(response.json["message"]) == {"editors", FREQ}
    assert error_codes(response) == [(FREQ, "auto_refresh_prohibited")]


def test_openapi_documents_the_policy(client: Any, full_api_access: None) -> None:
    """Check openapi documents the policy."""
    from superset.dashboards.schemas import (
        DashboardCopySchema,
        DashboardPostSchema,
        DashboardPutSchema,
    )

    for schema in (DashboardPostSchema(), DashboardPutSchema(), DashboardCopySchema()):
        description = schema.fields["json_metadata"].metadata["description"]
        assert "auto_refresh_policy" in description
        assert "each null or a positive whole number of seconds" in description


@pytest.fixture(autouse=True)
def enable_policy(mocker: MockerFixture) -> None:
    """Enable policy enforcement for the policy contract tests."""
    from superset.extensions import feature_flag_manager

    mocker.patch.dict(
        feature_flag_manager._feature_flags, {"AUTO_REFRESH_POLICY": True}
    )


@pytest.fixture
def disable_policy(mocker: MockerFixture) -> None:
    """Turn the feature flag off."""
    from superset.extensions import feature_flag_manager

    mocker.patch.dict(
        feature_flag_manager._feature_flags, {"AUTO_REFRESH_POLICY": False}
    )


@pytest.mark.parametrize(
    "policy",
    [
        "invalid",
        {"auto_refresh_allowed": 1},
        {"minimum_refresh_interval": True},
        {"minimum_refresh_interval": 1.5},
        {"minimum_refresh_interval": {"value": 1, "unit": "minutes"}},
        {"minimum_refresh_interval": 45},
        {"auto_refresh_allowed": False},
        {
            "minimum_refresh_interval": 7200,
            "maximum_refresh_interval": 3600,
        },
        None,
    ],
)
def test_flag_off_stores_policy_without_validation_or_history(
    make_dashboard: Callable[..., Any],
    client: Any,
    full_api_access: None,
    disable_policy: None,
    policy: Any,
) -> None:
    """With the flag off a policy is stored as sent, unchecked by rules."""
    from superset.models.dashboard import Dashboard

    dashboard = make_dashboard({"auto_refresh_policy": "previous"})
    metadata = {"auto_refresh_policy": policy, "refresh_frequency": 45}
    assert put(client, dashboard, metadata).status_code == 200
    assert stored(dashboard)["auto_refresh_policy"] == policy
    copied = copy(client, dashboard, metadata)
    assert copied.status_code == 200
    assert (
        db.session.get(Dashboard, copied.json["result"]["id"]).params_dict[
            "auto_refresh_policy"
        ]
        == policy
    )
    created = post(client, metadata)
    assert created.status_code == 201
    assert (
        db.session.get(Dashboard, created.json["id"]).params_dict["auto_refresh_policy"]
        == policy
    )
    assert history() == []


@pytest.mark.parametrize(
    "malformed",
    [
        {"custom_refresh_allowed": False},
        {"minimum_refresh_interval": {"value": 1, "unit": "minutes"}},
    ],
)
def test_flag_off_keeps_a_stored_malformed_policy(
    make_dashboard: Callable[..., Any],
    client: Any,
    full_api_access: None,
    disable_policy: None,
    malformed: dict[str, Any],
) -> None:
    """A malformed policy stored earlier loads, exports and allows unrelated saves."""
    from superset.models.dashboard import Dashboard

    dashboard = make_dashboard(
        {"auto_refresh_policy": malformed, "refresh_frequency": 45}
    )
    response = client.get(f"/api/v1/dashboard/{dashboard.id}")
    assert response.status_code == 200
    assert (
        json.loads(response.json["result"]["json_metadata"])["auto_refresh_policy"]
        == malformed
    )
    assert put(client, dashboard, {}, dashboard_title="renamed").status_code == 200
    assert (
        put(
            client,
            dashboard,
            {
                "auto_refresh_policy": malformed,
                "refresh_frequency": 60,
                "positions": {},
            },
        ).status_code
        == 200
    )
    assert put(client, dashboard, {"refresh_frequency": 300}).status_code == 200
    copied = copy(
        client, dashboard, {"auto_refresh_policy": malformed, "refresh_frequency": 300}
    )
    assert copied.status_code == 200
    assert (
        db.session.get(Dashboard, copied.json["result"]["id"]).params_dict[
            "auto_refresh_policy"
        ]
        == malformed
    )
    assert copy(client, dashboard, {}).status_code == 200
    assert stored(dashboard)["auto_refresh_policy"] == malformed
    assert stored(dashboard)["refresh_frequency"] == 300

    response = put(client, dashboard, {"auto_refresh_policy": "invalid"})
    assert response.status_code == 200
    assert stored(dashboard)["auto_refresh_policy"] == "invalid"
    assert history() == []


@pytest.mark.parametrize(
    "malformed",
    [
        {"custom_refresh_allowed": False},
        {"minimum_refresh_interval": {"value": 1, "unit": "minutes"}},
    ],
)
def test_flag_off_exports_a_stored_malformed_policy(
    make_dashboard: Callable[..., Any],
    disable_policy: None,
    malformed: dict[str, Any],
) -> None:
    """A malformed policy stored earlier is exported as stored."""
    import yaml

    from superset.commands.dashboard.export import ExportDashboardsCommand

    dashboard = make_dashboard({"auto_refresh_policy": malformed})
    content = yaml.safe_load(ExportDashboardsCommand._file_content(dashboard))
    assert content["metadata"]["auto_refresh_policy"] == malformed


@pytest.mark.parametrize("value", [2**53 + 1, 10**400], ids=["big", "overflow"])
def test_flag_off_omission_preserves_precision_and_reactivation_blocks_refresh(
    make_dashboard: Callable[..., Any],
    client: Any,
    full_api_access: None,
    disable_policy: None,
    mocker: MockerFixture,
    value: int,
) -> None:
    """Preserve exact values and fail closed on activation."""
    from superset.extensions import feature_flag_manager
    from superset.models.dashboard import Dashboard

    policy = {"legacy": value}
    dashboard = make_dashboard({"auto_refresh_policy": policy, "refresh_frequency": 60})
    assert put(client, dashboard, {"color_scheme": "x"}).status_code == 200
    assert stored(dashboard)["auto_refresh_policy"] == policy
    response = copy(client, dashboard, {})
    assert response.status_code == 200
    copied = db.session.get(Dashboard, response.json["result"]["id"])
    assert copied.params_dict["auto_refresh_policy"] == policy
    assert history() == []

    mocker.patch.dict(
        feature_flag_manager._feature_flags, {"AUTO_REFRESH_POLICY": True}
    )
    assert error_codes(put(client, dashboard, {"color_scheme": "y"})) == [
        (FREQ, "auto_refresh_prohibited")
    ]
    assert put(client, dashboard, {"refresh_frequency": 0}).status_code == 200
    assert stored(dashboard)["auto_refresh_policy"] == policy


def test_merged_frequency_is_checked_before_update_side_effects(
    make_dashboard: Callable[..., Any],
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """A policy-only update validates the frequency kept from the stored metadata."""
    dashboard = make_dashboard({"refresh_frequency": 60})
    process = mocker.spy(
        __import__(
            "superset.commands.dashboard.update", fromlist=["UpdateDashboardCommand"]
        ).UpdateDashboardCommand,
        "process_tab_diff",
    )
    response = put(client, dashboard, {"auto_refresh_policy": PROHIBITED})
    assert response.status_code == 422
    assert error_codes(response) == [(FREQ, "auto_refresh_prohibited")]
    assert stored(dashboard) == {"refresh_frequency": 60}
    assert history() == []
    process.assert_not_called()


@pytest.mark.parametrize(
    "payload",
    [
        {"dashboard_title": "renamed"},
        {"published": True},
        {"json_metadata": json.dumps({"refresh_frequency": 60, "positions": {}})},
    ],
)
@pytest.mark.parametrize("frequency", [45, 60])
def test_unrelated_put_preserves_removed_default(
    make_dashboard: Callable[..., Any],
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    payload: dict[str, Any],
    frequency: int,
) -> None:
    """An interval configuration change does not block ordinary saves."""
    dashboard = make_dashboard(
        {"auto_refresh_policy": {}, "refresh_frequency": frequency}
    )
    mocker.patch.dict(
        current_app.config, {"DASHBOARD_AUTO_REFRESH_INTERVALS": without(60)}
    )
    if "json_metadata" in payload:
        payload = {
            "json_metadata": json.dumps(
                {"refresh_frequency": frequency, "positions": {}}
            )
        }
    response = client.put(f"/api/v1/dashboard/{dashboard.id}", json=payload)
    assert response.status_code == 200
    assert stored(dashboard)["refresh_frequency"] == frequency


def test_layout_without_frequency_preserves_implicit_zero(
    make_dashboard: Callable[..., Any],
    client: Any,
    full_api_access: None,
) -> None:
    """Omitting a previously absent frequency does not change refresh settings."""
    dashboard = make_dashboard({"auto_refresh_policy": {"auto_refresh_allowed": False}})
    response = client.put(
        f"/api/v1/dashboard/{dashboard.id}",
        json={
            "json_metadata": json.dumps({"positions": {}}),
        },
    )
    assert response.status_code == 200


def test_stored_removed_key_is_rejected_on_refresh_change(
    make_dashboard: Callable[..., Any],
    client: Any,
    full_api_access: None,
) -> None:
    """A refresh edit requires removing unsupported stored policy fields."""
    dashboard = make_dashboard(
        {"auto_refresh_policy": {"custom_refresh_allowed": False}}
    )
    response = put(client, dashboard, {"refresh_frequency": 60})
    assert response.status_code == 422
    assert response.json["errors"][0]["message"] == "Unknown field."


@pytest.mark.parametrize(
    "metadata",
    [
        {"refresh_frequency": 45},
        {"auto_refresh_policy": {"minimum_refresh_interval": 45}},
    ],
)
def test_refresh_setting_changes_still_validate(
    make_dashboard: Callable[..., Any],
    client: Any,
    full_api_access: None,
    metadata: dict[str, Any],
) -> None:
    """Changing frequency or policy still enforces the refresh contract."""
    dashboard = make_dashboard({"auto_refresh_policy": {}, "refresh_frequency": 60})
    assert put(client, dashboard, metadata).status_code == 422


def refresh_settings(policy: Any, frequency: Any = 0) -> dict[str, Any]:
    """Metadata with a policy and a refresh frequency."""
    return {"auto_refresh_policy": policy, "refresh_frequency": frequency}


def minimum(value: Any) -> dict[str, Any]:
    """Policy with a shortest interval."""
    return {"minimum_refresh_interval": value}


WITHOUT_ONE_MINUTE = [[0, "Off"], [30, "30 seconds"], [300, "5 minutes"]]
BOOLEAN_NUMBER_SWAPS = [
    pytest.param(
        refresh_settings({"auto_refresh_allowed": False}),
        refresh_settings({"auto_refresh_allowed": 0}),
        None,
        "invalid_policy",
        id="switch-false-to-0",
    ),
    pytest.param(
        refresh_settings({"auto_refresh_allowed": 0}, 60),
        refresh_settings({"auto_refresh_allowed": False}, 60),
        None,
        "auto_refresh_prohibited",
        id="switch-0-to-false-refreshing",
    ),
    pytest.param(
        refresh_settings({"auto_refresh_allowed": 0}),
        refresh_settings({"auto_refresh_allowed": False}),
        None,
        "log",
        id="switch-0-to-false",
    ),
    pytest.param(
        refresh_settings({"auto_refresh_allowed": True}),
        refresh_settings({"auto_refresh_allowed": 1}),
        None,
        "invalid_policy",
        id="switch-true-to-1",
    ),
    pytest.param(
        refresh_settings({"auto_refresh_allowed": 1}),
        refresh_settings({"auto_refresh_allowed": True}),
        None,
        "log",
        id="switch-1-to-true",
    ),
    pytest.param(
        refresh_settings(minimum(1), 60),
        refresh_settings(minimum(True), 60),
        None,
        "invalid_boundary",
        id="bound-1-to-true",
    ),
    pytest.param(
        refresh_settings(minimum(True), 30),
        refresh_settings(minimum(60), 30),
        None,
        "below_minimum",
        id="bound-true-to-60-too-short",
    ),
    pytest.param(
        refresh_settings(minimum(True), 60),
        refresh_settings(minimum(1), 60),
        [[1, "1 second"], [60, "1 minute"]],
        "log",
        id="bound-true-to-1",
    ),
    pytest.param(
        refresh_settings(minimum(True)),
        refresh_settings(minimum(1)),
        WITHOUT_ONE_MINUTE,
        "invalid_boundary",
        id="bound-true-to-1-not-standard",
    ),
    pytest.param(
        refresh_settings({}),
        refresh_settings({}, False),
        None,
        "invalid_refresh_frequency",
        id="frequency-0-to-false",
    ),
    pytest.param(
        refresh_settings(minimum(60), 60),
        refresh_settings(minimum(60.0), 60),
        None,
        "same",
        id="bound-60-to-60.0",
    ),
    pytest.param(
        refresh_settings(minimum(60.0), 60),
        refresh_settings(minimum(60), 60.0),
        None,
        "same",
        id="bound-60.0-to-60",
    ),
]


@pytest.mark.parametrize(
    "current, submitted, intervals, expected",
    [case for case in BOOLEAN_NUMBER_SWAPS if case.id != "frequency-0-to-false"],
)
def test_flag_on_a_boolean_number_swap_is_a_change(
    make_dashboard: Callable[..., Any],
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    current: dict[str, Any],
    submitted: dict[str, Any],
    intervals: list[list[Any]] | None,
    expected: str,
) -> None:
    """A boolean turned into a number, or back, is validated and logged on PUT."""
    if intervals:
        mocker.patch.dict(
            current_app.config, {"DASHBOARD_AUTO_REFRESH_INTERVALS": intervals}
        )
    dashboard = make_dashboard(current)
    response = put(client, dashboard, submitted)
    policy = stored(dashboard)["auto_refresh_policy"]
    if expected in ("log", "same"):
        assert response.status_code == 200
        assert json.dumps(policy) == json.dumps(submitted["auto_refresh_policy"])
        rows = history()
        assert len(rows) == (expected == "log")
        if rows:
            assert json.dumps(rows[0]["old"]) == json.dumps(
                current["auto_refresh_policy"]
            )
            assert json.dumps(rows[0]["new"]) == json.dumps(policy)
    else:
        assert response.status_code == 422
        assert expected in [code for _, code in error_codes(response)]
        assert json.dumps(policy) == json.dumps(current["auto_refresh_policy"])
        assert history() == []


ODD_STORED_METADATA = ["[]", "null", "{broken"]


def make_odd_dashboard(make_dashboard: Callable[..., Any], raw: str) -> Any:
    """Make a dashboard whose stored json_metadata isn't a JSON object."""
    dashboard = make_dashboard()
    dashboard.json_metadata = raw
    db.session.commit()
    return dashboard


@pytest.mark.parametrize("raw", ODD_STORED_METADATA)
@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize(
    "body",
    [
        {"dashboard_title": "renamed"},
        {"published": True},
        {"position_json": json.dumps({"ROOT_ID": {"type": "ROOT"}})},
    ],
    ids=str,
)
def test_put_over_odd_stored_metadata_behaves_as_before(
    make_dashboard: Callable[..., Any],
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    raw: str,
    enabled: bool,
    body: dict[str, Any],
) -> None:
    """A title or publish save keeps working over stored metadata of any shape."""
    from superset.extensions import feature_flag_manager

    mocker.patch.dict(
        feature_flag_manager._feature_flags, {"AUTO_REFRESH_POLICY": enabled}
    )
    dashboard = make_odd_dashboard(make_dashboard, raw)
    response = client.put(f"/api/v1/dashboard/{dashboard.id}", json=body)
    assert response.status_code == 200
    db.session.refresh(dashboard)
    for key, value in body.items():
        assert getattr(dashboard, key) == value
    assert dashboard.json_metadata == raw
    assert history() == []


@pytest.mark.parametrize("raw", ODD_STORED_METADATA)
@pytest.mark.parametrize("enabled", [True, False])
def test_copy_with_replaced_metadata_over_odd_stored_metadata(
    make_dashboard: Callable[..., Any],
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    raw: str,
    enabled: bool,
) -> None:
    """A copy that replaces the metadata doesn't read the source's metadata."""
    from superset.extensions import feature_flag_manager
    from superset.models.dashboard import Dashboard

    mocker.patch.dict(
        feature_flag_manager._feature_flags, {"AUTO_REFRESH_POLICY": enabled}
    )
    dashboard = make_odd_dashboard(make_dashboard, raw)
    response = client.post(
        f"/api/v1/dashboard/{dashboard.id}/copy/",
        json={
            "dashboard_title": "copy",
            "json_metadata": json.dumps({"refresh_frequency": 60}),
            "replace_metadata": True,
        },
    )
    assert response.status_code == 200
    new = db.session.get(Dashboard, response.json["result"]["id"])
    assert new.params_dict["refresh_frequency"] == 60
    assert history() == []


DEEP_LEGACY_METADATA = (
    '{"auto_refresh_policy": {"legacy": ' + "[" * 550 + "0" + "]" * 550 + "}}"
)


@pytest.mark.parametrize("enabled", [True, False])
def test_saves_and_copy_keep_a_deeply_nested_stored_policy(
    make_dashboard: Callable[..., Any],
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    enabled: bool,
) -> None:
    """Unrelated saves and a copy work over a deeply nested stored policy."""
    from superset.extensions import feature_flag_manager
    from superset.models.dashboard import Dashboard

    mocker.patch.dict(
        feature_flag_manager._feature_flags, {"AUTO_REFRESH_POLICY": enabled}
    )
    dashboard = make_odd_dashboard(make_dashboard, DEEP_LEGACY_METADATA)
    response = client.put(
        f"/api/v1/dashboard/{dashboard.id}", json={"dashboard_title": "renamed"}
    )
    assert response.status_code == 200
    assert put(client, dashboard, {"refresh_frequency": 0}).status_code == 200
    expected = json.loads(DEEP_LEGACY_METADATA)["auto_refresh_policy"]
    assert stored(dashboard)["auto_refresh_policy"] == expected

    response = copy(client, dashboard, {})
    if enabled:
        assert response.status_code == 422
        assert error_codes(response) == [(f"{POLICY}.legacy", "invalid_policy")]
    else:
        assert response.status_code == 200
        new = db.session.get(Dashboard, response.json["result"]["id"])
        assert new.params_dict["auto_refresh_policy"] == expected


UP_TO_AN_HOUR = [[v, str(v)] for v in [0, 10, 30, 60, 300, 1800, 3600]]
SIX_HOURS = {
    "auto_refresh_allowed": True,
    "minimum_refresh_interval": 60,
    "maximum_refresh_interval": 21600,
}


def dashboard_count() -> int:
    """Dashboard count."""
    from superset.models.dashboard import Dashboard

    return db.session.query(Dashboard).count()


@pytest.mark.parametrize(
    "sent",
    [
        {"auto_refresh_policy": SIX_HOURS, "refresh_frequency": 300},
        {"refresh_frequency": 300},
        {},
    ],
    ids=["save_as", "frequency_only", "nothing"],
)
def test_copy_refuses_a_bound_the_admin_removed_and_offers_settings_within_limits(
    make_dashboard: Callable[..., Any],
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    sent: dict[str, Any],
) -> None:
    """A copy is a new dashboard: a bound the admin removed is refused, and the
    422 lists the change and the settings that fit the admin's limits."""
    from superset.models.dashboard import Dashboard

    source = {"auto_refresh_policy": SIX_HOURS, "refresh_frequency": 300}
    dashboard = make_dashboard(source)
    mocker.patch.dict(
        current_app.config, {"DASHBOARD_AUTO_REFRESH_INTERVALS": UP_TO_AN_HOUR}
    )
    count = dashboard_count()

    response = copy(client, dashboard, sent)
    assert response.status_code == 422
    assert response.json["errors"] == [
        {
            "field": MAX,
            "code": "invalid_boundary",
            "message": "6 hours isn't a standard interval. Select one from the list.",
        }
    ]
    assert response.json["refresh_policy_adjustments"] == [
        {"field": MAX, "old": 21600, "new": 3600}
    ]
    fitted = response.json["adjusted_refresh_settings"]
    assert fitted == {
        "auto_refresh_policy": {**SIX_HOURS, "maximum_refresh_interval": 3600},
        "refresh_frequency": 300,
    }
    assert dashboard_count() == count
    assert stored(dashboard) == source

    response = copy(client, dashboard, {**sent, **fitted})
    assert response.status_code == 200
    new = db.session.get(Dashboard, response.json["result"]["id"])
    assert {key: new.params_dict[key] for key in fitted} == fitted
    assert stored(dashboard) == source


@pytest.mark.parametrize(
    "source, limit, adjustments, fitted",
    [
        (
            {"auto_refresh_policy": {}, "refresh_frequency": 60},
            300,
            [(FREQ, 60, 300)],
            {"auto_refresh_policy": {}, "refresh_frequency": 300},
        ),
        (
            {
                "auto_refresh_policy": {"minimum_refresh_interval": 60},
                "refresh_frequency": 60,
            },
            300,
            [(MIN, 60, 300), (FREQ, 60, 300)],
            {
                "auto_refresh_policy": {"minimum_refresh_interval": 300},
                "refresh_frequency": 300,
            },
        ),
        (
            {
                "auto_refresh_policy": {"maximum_refresh_interval": 21600},
                "refresh_frequency": 21600,
            },
            0,
            [(MAX, 21600, 3600), (FREQ, 21600, 3600)],
            {
                "auto_refresh_policy": {"maximum_refresh_interval": 3600},
                "refresh_frequency": 3600,
            },
        ),
        (
            {
                "auto_refresh_policy": {
                    "minimum_refresh_interval": 21600,
                    "maximum_refresh_interval": 21600,
                },
                "refresh_frequency": 0,
            },
            0,
            [(MIN, 21600, 3600), (MAX, 21600, 3600)],
            {
                "auto_refresh_policy": {
                    "minimum_refresh_interval": 3600,
                    "maximum_refresh_interval": 3600,
                },
                "refresh_frequency": 0,
            },
        ),
    ],
    ids=["default_under_minimum", "bound_under_minimum", "default_removed", "equal"],
)
def test_copy_fits_kept_settings_to_the_admin_limits(
    make_dashboard: Callable[..., Any],
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    source: dict[str, Any],
    limit: int,
    adjustments: list[tuple[str, int, int]],
    fitted: dict[str, Any],
) -> None:
    """Settings an existing dashboard keeps under changed admin limits are moved
    within them for a copy: bounds narrow, and the default follows."""
    dashboard = make_dashboard(source)
    mocker.patch.dict(
        current_app.config,
        {
            "DASHBOARD_AUTO_REFRESH_INTERVALS": UP_TO_AN_HOUR,
            "SUPERSET_DASHBOARD_PERIODICAL_REFRESH_LIMIT": limit,
        },
    )
    response = copy(client, dashboard, {})
    assert response.status_code == 422
    assert [
        (item["field"], item["old"], item["new"])
        for item in response.json["refresh_policy_adjustments"]
    ] == adjustments
    assert response.json["adjusted_refresh_settings"] == fitted
    assert copy(client, dashboard, fitted).status_code == 200


def test_copy_moves_a_shortest_interval_down_when_nothing_allowed_is_longer(
    make_dashboard: Callable[..., Any],
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """With no allowed interval at or above a removed shortest interval, the
    copy offers the closest one, below it, and lists the change."""
    source = {
        "auto_refresh_policy": {"minimum_refresh_interval": 86400},
        "refresh_frequency": 86400,
    }
    dashboard = make_dashboard(source)
    mocker.patch.dict(
        current_app.config, {"DASHBOARD_AUTO_REFRESH_INTERVALS": without(86400)}
    )

    response = copy(client, dashboard, {})
    assert response.status_code == 422
    assert response.json["refresh_policy_adjustments"] == [
        {"field": MIN, "old": 86400, "new": 43200},
        {"field": FREQ, "old": 86400, "new": 43200},
    ]
    fitted = response.json["adjusted_refresh_settings"]
    assert fitted == {
        "auto_refresh_policy": {"minimum_refresh_interval": 43200},
        "refresh_frequency": 43200,
    }
    assert copy(client, dashboard, fitted).status_code == 200
    assert stored(dashboard) == source


@pytest.mark.parametrize(
    "source, sent",
    [
        ({"auto_refresh_policy": PROHIBITED, "refresh_frequency": 60}, {}),
        ({"auto_refresh_policy": SIX_HOURS}, {"refresh_frequency": 10}),
        (
            {"auto_refresh_policy": {"legacy": True}, "refresh_frequency": 60},
            {},
        ),
    ],
    ids=["prohibited", "own_bounds", "malformed"],
)
def test_copy_offers_no_adjustment_when_its_own_rules_break(
    make_dashboard: Callable[..., Any],
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    source: dict[str, Any],
    sent: dict[str, Any],
) -> None:
    """Only the admin's limits are fitted; other refused copies list no change."""
    dashboard = make_dashboard(source)
    mocker.patch.dict(
        current_app.config, {"DASHBOARD_AUTO_REFRESH_INTERVALS": UP_TO_AN_HOUR}
    )
    count = dashboard_count()

    response = copy(client, dashboard, sent)
    assert response.status_code == 422
    assert response.json["errors"]
    assert "refresh_policy_adjustments" not in response.json
    assert "adjusted_refresh_settings" not in response.json
    assert dashboard_count() == count


def test_copy_that_fits_the_admin_limits_needs_no_adjustment(
    make_dashboard: Callable[..., Any],
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """A copy within the admin's limits saves as sent."""
    from superset.models.dashboard import Dashboard

    source = {"auto_refresh_policy": SIX_HOURS, "refresh_frequency": 300}
    dashboard = make_dashboard(source)

    response = copy(client, dashboard, source)
    assert response.status_code == 200
    new = db.session.get(Dashboard, response.json["result"]["id"])
    assert {key: new.params_dict[key] for key in source} == source


def test_flag_off_copy_keeps_a_bound_the_admin_removed(
    make_dashboard: Callable[..., Any],
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    disable_policy: None,
) -> None:
    """With the flag off a copy keeps the source's policy unchecked, as before."""
    from superset.models.dashboard import Dashboard

    source = {"auto_refresh_policy": SIX_HOURS, "refresh_frequency": 300}
    dashboard = make_dashboard(source)
    mocker.patch.dict(
        current_app.config, {"DASHBOARD_AUTO_REFRESH_INTERVALS": UP_TO_AN_HOUR}
    )

    response = copy(client, dashboard, source)
    assert response.status_code == 200
    new = db.session.get(Dashboard, response.json["result"]["id"])
    assert new.params_dict["auto_refresh_policy"] == SIX_HOURS


def test_version_fork_copies_with_the_adjusted_settings(
    make_dashboard: Callable[..., Any],
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Version history's "open as new" replaces the metadata with an old
    version's. When that version's default is under the administrator's
    current minimum, the copy is refused with the adjusted settings, and
    resending them copies the version within the limits."""
    from superset.extensions import feature_flag_manager
    from superset.models.dashboard import Dashboard

    dashboard = make_dashboard({"refresh_frequency": 0})
    mocker.patch.dict(
        current_app.config, {"SUPERSET_DASHBOARD_PERIODICAL_REFRESH_LIMIT": 300}
    )
    mocker.patch.dict(
        feature_flag_manager._feature_flags, {"AUTO_REFRESH_POLICY": True}
    )
    version = {
        "auto_refresh_policy": {"auto_refresh_allowed": True},
        "refresh_frequency": 60,
        "color_scheme": "supersetColors",
        "positions": {},
    }

    def fork(metadata: dict[str, Any]) -> Any:
        return client.post(
            f"/api/v1/dashboard/{dashboard.id}/copy/",
            json={
                "dashboard_title": "Sales (copy from Dec 5)",
                "json_metadata": json.dumps(metadata),
                "replace_metadata": True,
            },
        )

    response = fork(version)
    assert response.status_code == 422
    assert error_codes(response) == [(FREQ, "below_minimum")]
    assert response.json["refresh_policy_adjustments"] == [
        {"field": FREQ, "old": 60, "new": 300}
    ]
    settings = response.json["adjusted_refresh_settings"]

    response = fork({**version, **settings})
    assert response.status_code == 200
    new = db.session.get(Dashboard, response.json["result"]["id"])
    assert new.params_dict["refresh_frequency"] == 300
    assert new.params_dict["auto_refresh_policy"] == {"auto_refresh_allowed": True}
    assert new.params_dict["color_scheme"] == "supersetColors"
    assert stored(dashboard) == {"refresh_frequency": 0}


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize(
    "update",
    [
        {"chart_configuration": {}},
        {"filter_bar_orientation": "horizontal"},
        {"cross_filters_enabled": False},
    ],
)
def test_settings_put_echo_preserves_unrelated_metadata(
    make_dashboard: Callable[..., Any],
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    enabled: bool,
    update: dict[str, Any],
) -> None:
    """A settings PUT echoes only its input and merges under the row lock."""
    from superset.extensions import feature_flag_manager

    mocker.patch.dict(
        feature_flag_manager._feature_flags, {"AUTO_REFRESH_POLICY": enabled}
    )
    saved = {
        "auto_refresh_policy": PROHIBITED,
        "refresh_frequency": 0,
        "color_namespace": "sales",
        "shared_label_colors": ["A"],
        "map_label_colors": {"A": "#abcdef"},
        "color_scheme_domain": ["#abcdef"],
        "timed_refresh_immune_slices": [1],
    }
    dashboard = make_dashboard(saved)
    response = put(client, dashboard, update)
    assert response.status_code == 200
    assert json.loads(response.json["result"]["json_metadata"]) == update
    assert stored(dashboard) == {**saved, **update}


def test_prohibited_null_default_requires_explicit_zero(
    make_dashboard: Callable[..., Any], client: Any, full_api_access: None
) -> None:
    """An inherited null is invalid until an owner selects numeric zero."""
    saved = {"auto_refresh_policy": PROHIBITED, "refresh_frequency": None}
    dashboard = make_dashboard(saved)
    response = put(client, dashboard, {}, dashboard_title="renamed")
    assert response.status_code == 422
    assert error_codes(response) == [(FREQ, "auto_refresh_prohibited")]
    assert stored(dashboard) == saved
    assert put(client, dashboard, {"refresh_frequency": 0}).status_code == 200
    assert stored(dashboard)["refresh_frequency"] == 0


def test_derived_colors_keep_another_owners_inputs(
    make_dashboard: Callable[..., Any], client: Any, full_api_access: None
) -> None:
    """A delayed map sync must leave authoritative color edits in place."""
    dashboard = make_dashboard({"color_scheme": "first"})
    edits = {"color_scheme": "second", "label_colors": {"A": "#abcdef"}}
    assert put(client, dashboard, edits).status_code == 200
    derived = {
        "color_scheme_domain": ["#abcdef"],
        "shared_label_colors": ["A"],
        "map_label_colors": {"B": "#aaaaaa"},
    }
    response = client.put(
        f"/api/v1/dashboard/{dashboard.id}/colors?mark_updated=false", json=derived
    )
    assert response.status_code == 200
    actual = stored(dashboard)
    for key, value in {**edits, **derived}.items():
        assert actual[key] == value
