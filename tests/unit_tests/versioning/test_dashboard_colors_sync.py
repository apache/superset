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
"""Opening a dashboard stores no version; real color edits still do.

On load the dashboard page syncs its label colors and PUTs
``/api/v1/dashboard/<id>/colors?mark_updated=false``
(``storeDashboardColorConfig`` in
``superset-frontend/src/dashboard/actions/dashboardState.ts``). That writes
derived keys and save-path defaults into ``json_metadata``, which must not
add an entry to the dashboard's version history.
"""

from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session
from sqlalchemy_continuum import version_class

from superset.commands.dashboard.update import UpdateDashboardColorsConfigCommand
from superset.daos.dashboard import DashboardDAO
from superset.models.dashboard import Dashboard
from superset.utils import json
from superset.versioning.changes.table import version_changes_table

pytestmark: pytest.MarkDecorator = pytest.mark.parametrize(
    "app", [{"SQLALCHEMY_DATABASE_URI": "sqlite://"}], indirect=True
)

SCHEME_DOMAIN: list[str] = ["#1FA8C9", "#454E7C", "#5AC189"]

#: What the page sends on the first view of a dashboard whose metadata has no
#: color keys yet.
FIRST_VIEW_BODY: dict[str, Any] = {
    "color_scheme_domain": [],
    "shared_label_colors": [],
    "map_label_colors": {"East": "#1FA8C9"},
    "label_colors": {},
}


def _saved_dashboard(session: Session, metadata: dict[str, Any]) -> Dashboard:
    """A dashboard with two stored versions: created, then edited once."""
    dashboard: Dashboard = Dashboard(
        dashboard_title="Sales", json_metadata=json.dumps(metadata)
    )
    session.add(dashboard)
    session.commit()
    dashboard.dashboard_title = "Sales overview"
    session.commit()
    return dashboard


def _version_count(session: Session, dashboard: Dashboard) -> int:
    shadow: Any = version_class(Dashboard)
    return session.query(shadow).filter(shadow.id == dashboard.id).count()


def _metadata_paths(session: Session, dashboard: Dashboard) -> list[list[Any]]:
    return [
        row.path
        for row in session.execute(
            sa.select(version_changes_table.c.path).where(
                version_changes_table.c.entity_kind == "dashboard",
                version_changes_table.c.entity_id == dashboard.id,
            )
        )
        if row.path[0] == "json_metadata"
    ]


def _record_transactions_without_version(
    session: Session, dashboard: Dashboard
) -> set[int]:
    shadow: Any = version_class(Dashboard)
    versioned: set[int] = {
        row.transaction_id
        for row in session.query(shadow.transaction_id).filter(
            shadow.id == dashboard.id
        )
    }
    recorded: set[int] = {
        row.transaction_id
        for row in session.execute(
            sa.select(version_changes_table.c.transaction_id).where(
                version_changes_table.c.entity_kind == "dashboard",
                version_changes_table.c.entity_id == dashboard.id,
            )
        )
    }
    return recorded - versioned


def _sync_colors(session: Session, dashboard: Dashboard, body: dict[str, Any]) -> None:
    """Apply a colors PUT body the way the colors endpoint stores it."""
    DashboardDAO.update_colors_config(dashboard, body)
    session.commit()


def test_first_view_colors_sync_stores_no_version(capture_session: Session) -> None:
    """A dashboard whose metadata never had the color keys gets them filled
    with the save-path defaults and a fresh label map on its first view."""
    dashboard: Dashboard = _saved_dashboard(capture_session, {})

    _sync_colors(capture_session, dashboard, dict(FIRST_VIEW_BODY))

    assert _version_count(capture_session, dashboard) == 2


def test_colors_endpoint_command_without_mark_updated_stores_no_version(
    capture_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The command behind ``PUT .../colors?mark_updated=false`` commits, then
    restores ``changed_on`` and commits again; neither stores a version."""
    dashboard: Dashboard = _saved_dashboard(capture_session, {})

    def _validated_model_and_properties(
        command: UpdateDashboardColorsConfigCommand,
    ) -> tuple[Dashboard, dict[str, Any]]:
        loaded = capture_session.get(Dashboard, dashboard.id)
        assert loaded is not None
        return loaded, command._properties  # noqa: SLF001

    monkeypatch.setattr(
        UpdateDashboardColorsConfigCommand,
        "_validated_model_and_properties",
        _validated_model_and_properties,
    )

    UpdateDashboardColorsConfigCommand(
        dashboard.id, dict(FIRST_VIEW_BODY), mark_updated=False
    ).run()

    assert _version_count(capture_session, dashboard) == 2
    assert _metadata_paths(capture_session, dashboard) == []


def test_dropping_a_default_after_a_view_stores_a_version_with_its_record(
    capture_session: Session,
) -> None:
    """After a view stored ``label_colors: {}`` without a version, a raw
    overwrite that drops the key (an import, a restore) is recorded, so it
    must also store the version that record belongs to."""
    dashboard: Dashboard = _saved_dashboard(capture_session, {})
    _sync_colors(capture_session, dashboard, dict(FIRST_VIEW_BODY))

    dashboard.json_metadata = json.dumps({})
    capture_session.commit()

    assert _version_count(capture_session, dashboard) == 3
    assert _metadata_paths(capture_session, dashboard) == [
        ["json_metadata", "label_colors"]
    ]
    assert _record_transactions_without_version(capture_session, dashboard) == set()


def test_view_refreshing_the_scheme_domain_stores_no_version(
    capture_session: Session,
) -> None:
    """The scheme's colors changed in the registry since the last view, so
    the page re-derives ``color_scheme_domain`` for the same scheme."""
    dashboard: Dashboard = _saved_dashboard(
        capture_session,
        {
            "color_scheme": "supersetColors",
            "color_scheme_domain": ["#000000"],
            "label_colors": {},
            "shared_label_colors": [],
            "map_label_colors": {"East": "#1FA8C9"},
        },
    )

    _sync_colors(
        capture_session,
        dashboard,
        {
            "color_scheme": "supersetColors",
            "color_scheme_domain": SCHEME_DOMAIN,
            "shared_label_colors": [],
            "map_label_colors": {"East": "#1FA8C9"},
            "label_colors": {},
        },
    )

    assert _version_count(capture_session, dashboard) == 2


@pytest.mark.parametrize(
    ("change", "recorded"),
    [
        ({"color_scheme": "bnbColors"}, ["json_metadata", "color_scheme"]),
        (
            {"label_colors": {"East": "#FF0000"}},
            ["json_metadata", "label_colors", "East"],
        ),
    ],
)
def test_a_real_color_edit_still_stores_a_version(
    capture_session: Session, change: dict[str, Any], recorded: list[str]
) -> None:
    dashboard: Dashboard = _saved_dashboard(
        capture_session,
        {
            "color_scheme": "supersetColors",
            "color_scheme_domain": SCHEME_DOMAIN,
            "label_colors": {},
            "shared_label_colors": [],
            "map_label_colors": {"East": "#1FA8C9"},
        },
    )

    _sync_colors(
        capture_session,
        dashboard,
        {
            "color_scheme": "supersetColors",
            "color_scheme_domain": ["#FF5A5F", "#7B0051"],
            "shared_label_colors": [],
            "map_label_colors": {"East": "#1FA8C9"},
            "label_colors": {},
            **change,
        },
    )

    assert _version_count(capture_session, dashboard) == 3
    assert _metadata_paths(capture_session, dashboard) == [recorded]


def test_the_next_real_edit_stores_the_view_written_metadata(
    capture_session: Session,
) -> None:
    """A skipped view leaves the live metadata ahead of the last version; the
    next stored version carries it without recording the view's keys."""
    dashboard: Dashboard = _saved_dashboard(capture_session, {})
    _sync_colors(capture_session, dashboard, dict(FIRST_VIEW_BODY))

    dashboard.dashboard_title = "Sales by region"
    capture_session.commit()

    shadow: Any = version_class(Dashboard)
    latest: Any = (
        capture_session.query(shadow)
        .filter(shadow.id == dashboard.id)
        .order_by(shadow.transaction_id.desc())
        .first()
    )
    assert _version_count(capture_session, dashboard) == 3
    assert latest.json_metadata == dashboard.json_metadata
    assert _metadata_paths(capture_session, dashboard) == []
