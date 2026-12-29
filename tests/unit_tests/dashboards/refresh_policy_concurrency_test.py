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
"""Refresh policy validation and audit after another session commits."""

from collections.abc import Iterator
from typing import Any, TYPE_CHECKING
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy.orm.session import Session

from superset.extensions import feature_flag_manager
from superset.utils import json

if TYPE_CHECKING:
    from superset.models.dashboard import Dashboard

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


def _stale_dashboard(session: Session, stored: dict[str, Any]) -> "Dashboard":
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


def _put(stale: "Dashboard", metadata: dict[str, Any]) -> None:
    """Run the update command against a dashboard loaded before the other save."""
    from superset.commands.dashboard.update import UpdateDashboardCommand
    from superset.daos.dashboard import DashboardDAO

    with (
        patch("superset.commands.dashboard.update.security_manager", MagicMock()),
        patch("superset.commands.dashboard.update.compute_subjects"),
        patch.object(DashboardDAO, "find_by_id", return_value=stale),
    ):
        UpdateDashboardCommand(100, {"json_metadata": json.dumps(metadata)}).run()


def _stored(session: Session) -> dict[str, Any]:
    from superset.models.dashboard import Dashboard

    session.expire_all()
    return json.loads(session.query(Dashboard).filter_by(id=100).one().json_metadata)


def test_mcp_update_refuses_a_frequency_against_a_concurrent_prohibit(
    session_with_data: Session,
) -> None:
    """Validation sees a prohibition committed after the initial lookup."""
    from superset.mcp_service.dashboard.schemas import UpdateDashboardRequest
    from superset.mcp_service.dashboard.tool.update_dashboard import (
        _validate_update_request,
    )

    stale = _stale_dashboard(session_with_data, ALLOWED)
    _commit_concurrently(session_with_data, PROHIBITED)

    error = _validate_update_request(
        stale, UpdateDashboardRequest(identifier=100, refresh_frequency=60)
    )

    assert error is not None
    assert error.error_type == "InvalidRefreshPolicy"
    assert "refresh_frequency" in error.error
    assert _stored(session_with_data) == PROHIBITED


def test_mcp_update_logs_the_stored_policy_as_old(
    session_with_data: Session,
) -> None:
    """The audit log credits this save with its own change only."""
    from superset.mcp_service.dashboard.schemas import UpdateDashboardRequest
    from superset.mcp_service.dashboard.tool.update_dashboard import (
        _apply_field_updates,
        _validate_update_request,
    )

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

    assert _validate_update_request(stale, request) is None
    _apply_field_updates(stale, request)
    session_with_data.commit()

    assert _logged_old_policy(session_with_data) == concurrent["auto_refresh_policy"]


def _logged_old_policy(session: Session) -> dict[str, Any]:
    """Return the previous policy in the sole change record."""
    from superset.models.core import Log

    log: Log = (
        session.query(Log).filter_by(action="dashboard_refresh_policy_changed").one()
    )
    return json.loads(log.json)["old"]


def test_put_refuses_a_frequency_against_a_concurrent_prohibit(
    session_with_data: Session,
) -> None:
    """A PUT of ``refresh_frequency`` alone is checked against the stored policy."""
    from superset.commands.dashboard.exceptions import (
        DashboardRefreshPolicyInvalidError,
    )

    stale = _stale_dashboard(session_with_data, ALLOWED)
    _commit_concurrently(session_with_data, PROHIBITED)
    with pytest.raises(DashboardRefreshPolicyInvalidError):
        _put(stale, {"refresh_frequency": 60})

    assert _stored(session_with_data) == PROHIBITED


def test_mcp_repairs_one_bound_after_another_save(session_with_data: Session) -> None:
    """The submitted bound is checked separately from concurrent low values."""
    from flask import current_app

    from superset.mcp_service.dashboard.schemas import UpdateDashboardRequest
    from superset.mcp_service.dashboard.tool.update_dashboard import (
        _apply_field_updates,
        _validate_update_request,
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
        assert _validate_update_request(stale, request) is None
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
        error = _validate_update_request(stale, echo)
        assert error is not None
        assert "minimum_refresh_interval" in error.error
        assert "refresh_frequency" in error.error


def test_put_preserves_low_bound_from_another_save(session_with_data: Session) -> None:
    """A partial edit inherits the bound committed after the initial lookup."""
    from flask import current_app

    stale = _stale_dashboard(session_with_data, ALLOWED)
    bounds = {"minimum_refresh_interval": 30}
    _commit_concurrently(
        session_with_data, {"auto_refresh_policy": bounds, "refresh_frequency": 0}
    )
    metadata = {"auto_refresh_policy": {"maximum_refresh_interval": 300}}
    with patch.dict(
        current_app.config, {"SUPERSET_DASHBOARD_PERIODICAL_REFRESH_LIMIT": 60}
    ):
        _put(stale, metadata)
    assert _stored(session_with_data)["auto_refresh_policy"] == {
        **bounds,
        "maximum_refresh_interval": 300,
    }
    assert _logged_old_policy(session_with_data) == bounds


@pytest.mark.parametrize("via_mcp", [False, True], ids=["put", "mcp"])
def test_unrelated_edit_preserves_a_concurrent_prohibition(
    session_with_data: Session, via_mcp: bool
) -> None:
    """Omitting both refresh fields keeps the newer pair and its attribution."""
    from superset.mcp_service.dashboard.schemas import UpdateDashboardRequest
    from superset.mcp_service.dashboard.tool.update_dashboard import (
        _apply_field_updates,
        _validate_update_request,
    )
    from superset.models.core import Log

    stale = _stale_dashboard(session_with_data, {**ALLOWED, "refresh_frequency": 60})
    _commit_concurrently(session_with_data, PROHIBITED)
    edit = {"cross_filters_enabled": True}
    if via_mcp:
        request = UpdateDashboardRequest(identifier=100, json_metadata_overrides=edit)
        assert _validate_update_request(stale, request) is None
        _apply_field_updates(stale, request)
        session_with_data.commit()
    else:
        _put(stale, edit)

    assert _stored(session_with_data) == {**PROHIBITED, **edit}
    assert (
        session_with_data.query(Log)
        .filter_by(action="dashboard_refresh_policy_changed")
        .first()
        is None
    )
