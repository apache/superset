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
"""A save checks the refresh policy against the row it locks and writes."""

from collections.abc import Iterator
from typing import Any
from unittest.mock import patch

import pytest
from sqlalchemy.orm.session import Session

from superset.extensions import feature_flag_manager
from superset.utils import json

ALLOWED: dict[str, Any] = {
    "refresh_frequency": 0,
    "auto_refresh_policy": {"auto_refresh_allowed": True},
}
PROHIBITED: dict[str, Any] = {
    "refresh_frequency": 0,
    "auto_refresh_policy": {"auto_refresh_allowed": False},
}


@pytest.fixture
def session_with_data(session: Session) -> Iterator[Session]:
    from superset.models.core import FavStar  # noqa: F401
    from superset.models.dashboard import Dashboard

    Dashboard.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    session.add(
        Dashboard(id=100, dashboard_title="d", slug="s", slices=[], published=True)
    )
    session.commit()
    with patch.dict(feature_flag_manager._feature_flags, {"AUTO_REFRESH_POLICY": True}):
        yield session
    session.rollback()


def _stale_dashboard(session: Session, stored: dict[str, Any]) -> Any:
    """Load the dashboard with ``stored`` metadata, as a request would."""
    from superset.models.dashboard import Dashboard

    stale: Dashboard = session.query(Dashboard).filter_by(id=100).one()
    stale.json_metadata = json.dumps(stored)
    session.commit()
    assert json.loads(stale.json_metadata) == stored
    return stale


def _commit_concurrently(session: Session, metadata: dict[str, Any]) -> None:
    """Commit ``metadata`` from another session after the request's read."""
    from superset.models.dashboard import Dashboard

    writer: Session
    with Session(session.get_bind()) as writer:
        current: Dashboard = writer.query(Dashboard).filter_by(id=100).one()
        current.json_metadata = json.dumps(metadata)
        writer.commit()


def _stored(session: Session) -> dict[str, Any]:
    from superset.models.dashboard import Dashboard

    session.expire_all()
    return json.loads(session.query(Dashboard).filter_by(id=100).one().json_metadata)


def test_mcp_update_refuses_a_frequency_against_a_concurrent_prohibit(
    session_with_data: Session,
) -> None:
    """The check sees the prohibit committed before the lock and refuses."""
    from superset.mcp_service.dashboard.schemas import UpdateDashboardRequest
    from superset.mcp_service.dashboard.tool.update_dashboard import (
        _validate_update_request_on_locked_row,
    )

    stale = _stale_dashboard(session_with_data, ALLOWED)
    _commit_concurrently(session_with_data, PROHIBITED)

    error = _validate_update_request_on_locked_row(
        stale, UpdateDashboardRequest(identifier=100, refresh_frequency=60)
    )

    assert error is not None
    assert error.error_type == "InvalidRefreshPolicy"
    assert "refresh_frequency" in error.error
    assert _stored(session_with_data) == PROHIBITED


def test_mcp_update_logs_the_locked_policy_as_old(
    session_with_data: Session,
) -> None:
    """The audit log credits this save with its own change only."""
    from superset.mcp_service.dashboard.schemas import UpdateDashboardRequest
    from superset.mcp_service.dashboard.tool.update_dashboard import (
        _apply_field_updates,
        _validate_update_request_on_locked_row,
    )
    from superset.models.core import Log

    stale = _stale_dashboard(session_with_data, ALLOWED)
    concurrent = {
        "refresh_frequency": 0,
        "auto_refresh_policy": {
            "auto_refresh_allowed": True,
            "maximum_refresh_interval": 3600,
        },
    }
    _commit_concurrently(session_with_data, concurrent)
    request = UpdateDashboardRequest(
        identifier=100,
        json_metadata_overrides={
            "auto_refresh_policy": {"auto_refresh_allowed": False}
        },
    )

    assert _validate_update_request_on_locked_row(stale, request) is None
    _apply_field_updates(stale, request)
    session_with_data.commit()

    log: Log = (
        session_with_data.query(Log)
        .filter_by(action="dashboard_refresh_policy_changed")
        .one()
    )
    assert json.loads(log.json)["old"] == concurrent["auto_refresh_policy"]


def test_put_refuses_a_frequency_against_a_concurrent_prohibit(
    session_with_data: Session,
) -> None:
    """A PUT of ``refresh_frequency`` alone is checked against the locked row."""
    from superset.commands.dashboard.exceptions import (
        DashboardRefreshPolicyInvalidError,
    )
    from superset.commands.dashboard.update import UpdateDashboardCommand
    from superset.daos.dashboard import DashboardDAO

    stale = _stale_dashboard(session_with_data, ALLOWED)
    _commit_concurrently(session_with_data, PROHIBITED)
    command = UpdateDashboardCommand(
        100, {"json_metadata": json.dumps({"refresh_frequency": 60})}
    )

    with (
        patch("superset.commands.dashboard.update.security_manager"),
        patch("superset.commands.dashboard.update.compute_subjects"),
        patch.object(DashboardDAO, "find_by_id", return_value=stale),
        pytest.raises(DashboardRefreshPolicyInvalidError),
    ):
        command.run()

    assert _stored(session_with_data) == PROHIBITED


@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize("with_metadata", [True, False])
def test_metadata_locks_on_save(
    session_with_data: Session, enabled: bool, with_metadata: bool
) -> None:
    """Only enabled metadata writes add a validation lock before the merge."""
    from superset.commands.dashboard.update import UpdateDashboardCommand
    from superset.daos.dashboard import DashboardDAO
    from superset.mcp_service.dashboard.schemas import UpdateDashboardRequest
    from superset.mcp_service.dashboard.tool.update_dashboard import (
        _apply_field_updates,
        _validate_update_request_on_locked_row,
    )

    dashboard = _stale_dashboard(session_with_data, ALLOWED)
    metadata = {"refresh_frequency": 60} if with_metadata else {}
    properties = {"dashboard_title": "Renamed"}
    if with_metadata:
        properties["json_metadata"] = json.dumps(metadata)

    with (
        patch.dict(
            feature_flag_manager._feature_flags, {"AUTO_REFRESH_POLICY": enabled}
        ),
        patch("superset.commands.dashboard.update.security_manager"),
        patch("superset.commands.dashboard.update.compute_subjects"),
        patch.object(DashboardDAO, "find_by_id", return_value=dashboard),
        patch.object(
            DashboardDAO, "lock_metadata", wraps=DashboardDAO.lock_metadata
        ) as lock,
    ):
        UpdateDashboardCommand(100, properties).run()
        assert lock.call_count == int(with_metadata) + int(enabled and with_metadata)
        lock.reset_mock()
        request = UpdateDashboardRequest(
            identifier=100, dashboard_title="Changed", json_metadata_overrides=metadata
        )
        assert _validate_update_request_on_locked_row(dashboard, request) is None
        assert lock.call_count == int(enabled and with_metadata)
        _apply_field_updates(dashboard, request)
        session_with_data.commit()
        assert lock.call_count == int(with_metadata) + int(enabled and with_metadata)


def test_mcp_repairs_one_bound_on_locked_row(session_with_data: Session) -> None:
    """The submitted bound is checked separately from concurrent low values."""
    from flask import current_app

    from superset.mcp_service.dashboard.schemas import UpdateDashboardRequest
    from superset.mcp_service.dashboard.tool.update_dashboard import (
        _apply_field_updates,
        _validate_update_request_on_locked_row,
    )

    stale = _stale_dashboard(session_with_data, ALLOWED)
    bounds = {"minimum_refresh_interval": 10, "maximum_refresh_interval": 30}
    concurrent = {"auto_refresh_policy": bounds, "refresh_frequency": 30}
    _commit_concurrently(session_with_data, concurrent)
    with patch.dict(
        current_app.config, {"SUPERSET_DASHBOARD_PERIODICAL_REFRESH_LIMIT": 60}
    ):
        request = UpdateDashboardRequest(
            identifier=100,
            json_metadata_overrides={
                "auto_refresh_policy": {"maximum_refresh_interval": 300}
            },
        )
        assert _validate_update_request_on_locked_row(stale, request) is None
        _apply_field_updates(stale, request)
        session_with_data.commit()
        assert _stored(session_with_data) == {
            **concurrent,
            "auto_refresh_policy": {**bounds, "maximum_refresh_interval": 300},
        }
        echo = UpdateDashboardRequest(
            identifier=100,
            refresh_frequency=30,
            json_metadata_overrides={
                "auto_refresh_policy": {"minimum_refresh_interval": 10}
            },
        )
        error = _validate_update_request_on_locked_row(stale, echo)
        assert error is not None
        assert "minimum_refresh_interval" in error.error
        assert "refresh_frequency" in error.error


def test_put_preserves_low_bound_from_locked_row(session_with_data: Session) -> None:
    """A missing bound comes from the lock, not the initial dashboard read."""
    from flask import current_app

    from superset.commands.dashboard.update import UpdateDashboardCommand
    from superset.daos.dashboard import DashboardDAO

    stale = _stale_dashboard(session_with_data, ALLOWED)
    bounds = {"minimum_refresh_interval": 30}
    _commit_concurrently(
        session_with_data, {"auto_refresh_policy": bounds, "refresh_frequency": 0}
    )
    metadata = {"auto_refresh_policy": {"maximum_refresh_interval": 300}}
    with (
        patch.dict(
            current_app.config, {"SUPERSET_DASHBOARD_PERIODICAL_REFRESH_LIMIT": 60}
        ),
        patch("superset.commands.dashboard.update.security_manager"),
        patch("superset.commands.dashboard.update.compute_subjects"),
        patch.object(DashboardDAO, "find_by_id", return_value=stale),
    ):
        UpdateDashboardCommand(100, {"json_metadata": json.dumps(metadata)}).run()
    assert _stored(session_with_data)["auto_refresh_policy"] == {
        **bounds,
        "maximum_refresh_interval": 300,
    }
