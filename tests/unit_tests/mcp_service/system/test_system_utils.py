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

"""Tests for system-level utility functions."""

from typing import Any
from unittest.mock import MagicMock, patch

from flask_appbuilder import Model
from sqlalchemy.orm import Query, Session

from superset.mcp_service.system.system_utils import (
    calculate_dashboard_breakdown,
    calculate_feature_availability,
)
from superset.views.base import BaseFilter
from tests.unit_tests.conftest import with_feature_flags


@with_feature_flags(SOFT_DELETE=True)
def test_calculate_dashboard_breakdown_counts_only_accessible_dashboards(
    session: Session,
) -> None:
    """Dashboards hidden by the DAO's access filter are left out of every count."""
    from superset.daos.dashboard import DashboardDAO
    from superset.models.dashboard import Dashboard
    from superset.models.slice import Slice

    class PublishedOnlyFilter(BaseFilter):
        def apply(self, query: Query, value: Any) -> Query:
            return query.filter(Dashboard.published.is_(True))

    Model.metadata.create_all(session.get_bind())
    charts = [
        Slice(slice_name=name, datasource_id=1, datasource_type="table")
        for name in ("first", "second", "trashed")
    ]
    charts[2].soft_delete()
    session.add_all(
        [
            Dashboard(dashboard_title="Two charts", published=True, slices=charts[:2]),
            Dashboard(
                dashboard_title="Trashed chart", published=True, slices=charts[2:]
            ),
            Dashboard(dashboard_title="Empty", published=True),
            Dashboard(dashboard_title="Hidden", published=False, slices=charts[:1]),
        ]
    )
    session.flush()

    with patch.object(DashboardDAO, "base_filter", PublishedOnlyFilter):
        result = calculate_dashboard_breakdown(
            {"total_dashboards": DashboardDAO.count()},
            {},
            {"dashboards": DashboardDAO},
        )

    assert result.published == 3
    assert result.unpublished == 0
    assert result.with_charts == 1
    assert result.without_charts == 2


def test_calculate_feature_availability_returns_menus():
    """Test that accessible menus are returned."""
    mock_sm = MagicMock()
    mock_sm.user_view_menu_names.return_value = {
        "SQL Lab",
        "Dashboards",
        "Charts",
    }

    with patch("superset.security_manager", mock_sm):
        result = calculate_feature_availability({}, {}, {})

    assert result.accessible_menus == ["Charts", "Dashboards", "SQL Lab"]
    mock_sm.user_view_menu_names.assert_called_once_with("menu_access")


def test_calculate_feature_availability_empty_when_no_context():
    """Test graceful fallback when security manager is unavailable."""
    broken_sm = MagicMock()
    broken_sm.user_view_menu_names.side_effect = RuntimeError("no ctx")

    with patch("superset.security_manager", broken_sm):
        result = calculate_feature_availability({}, {}, {})

    assert result.accessible_menus == []


def test_calculate_feature_availability_menus_sorted():
    """Test that accessible menus are returned in sorted order."""
    mock_sm = MagicMock()
    mock_sm.user_view_menu_names.return_value = {"Zzz", "Aaa", "Mmm"}

    with patch("superset.security_manager", mock_sm):
        result = calculate_feature_availability({}, {}, {})

    assert result.accessible_menus == ["Aaa", "Mmm", "Zzz"]
