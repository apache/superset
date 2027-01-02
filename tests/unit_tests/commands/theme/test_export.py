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
from __future__ import annotations

import uuid
from typing import cast, TYPE_CHECKING
from unittest.mock import patch

import pytest
import yaml
from sqlalchemy.orm.session import Session

from superset import db

if TYPE_CHECKING:
    from superset.models.core import Theme


def _make_theme(
    *,
    theme_id: int,
    theme_name: str | None,
    primary_color: str = "#111111",
) -> Theme:
    from superset.models.core import Theme

    return Theme(
        id=theme_id,
        theme_name=theme_name,
        json_data=f'{{"token": {{"colorPrimary": "{primary_color}"}}}}',
        uuid=uuid.uuid4(),
    )


def test_export_themes_includes_id_in_filename(session: Session) -> None:
    """Exported theme filenames include the theme ID like other asset exports."""
    from superset.commands.theme.export import ExportThemesCommand

    theme = _make_theme(theme_id=42, theme_name="Corporate Dark")
    assert ExportThemesCommand._file_name(theme) == "themes/Corporate_Dark_42.yaml"


def test_export_themes_preserves_duplicate_names(session: Session) -> None:
    """Two themes sharing the same theme_name must both be exported."""
    from superset.commands.theme.export import ExportThemesCommand

    first = _make_theme(
        theme_id=1, theme_name="Corporate Dark", primary_color="#111111"
    )
    second = _make_theme(
        theme_id=2, theme_name="Corporate Dark", primary_color="#222222"
    )

    with patch(
        "superset.commands.theme.export.ThemeDAO.find_by_ids",
        return_value=[first, second],
    ):
        exported = {
            path: content() for path, content in ExportThemesCommand([1, 2]).run()
        }

    theme_paths = sorted(path for path in exported if path.startswith("themes/"))
    assert theme_paths == [
        "themes/Corporate_Dark_1.yaml",
        "themes/Corporate_Dark_2.yaml",
    ]
    exported_uuids = {yaml.safe_load(exported[path])["uuid"] for path in theme_paths}
    assert exported_uuids == {str(first.uuid), str(second.uuid)}


@pytest.mark.parametrize(
    ("name_a", "name_b"),
    [
        ("Dark Mode!", "Dark Mode?"),
        ("Brand: Light", "Brand / Light"),
        ("a" * 200, "a" * 200),
    ],
)
def test_export_themes_preserves_colliding_slugs(
    session: Session,
    name_a: str,
    name_b: str,
) -> None:
    """Themes whose sanitized names collide must produce distinct export paths."""
    from superset.commands.theme.export import ExportThemesCommand

    first = _make_theme(theme_id=10, theme_name=name_a)
    second = _make_theme(theme_id=11, theme_name=name_b)

    with patch(
        "superset.commands.theme.export.ThemeDAO.find_by_ids",
        return_value=[first, second],
    ):
        exported = {
            path: content() for path, content in ExportThemesCommand([10, 11]).run()
        }

    theme_paths = [path for path in exported if path.startswith("themes/")]
    assert len(theme_paths) == 2
    assert {yaml.safe_load(exported[path])["uuid"] for path in theme_paths} == {
        str(first.uuid),
        str(second.uuid),
    }


@pytest.mark.parametrize("theme_name", [None, "", "???"])
def test_export_themes_falls_back_to_id_when_slug_empty(
    session: Session, theme_name: str | None
) -> None:
    """Themes whose names yield an empty slug fall back to their numeric ID."""
    from superset.commands.theme.export import ExportThemesCommand

    theme = _make_theme(theme_id=7, theme_name=theme_name)
    assert ExportThemesCommand._file_name(theme) == "themes/7.yaml"


def test_export_dashboards_keeps_colliding_themes(session: Session) -> None:
    """Exporting multiple dashboards keeps distinct themes even if names collide."""
    from superset.commands.dashboard.export import ExportDashboardsCommand
    from superset.models.core import Theme
    from superset.models.dashboard import Dashboard

    engine = db.session.get_bind()
    Theme.metadata.create_all(engine)  # pylint: disable=no-member

    theme_a = Theme(
        theme_name="Dark Mode!",
        json_data='{"token": {"colorPrimary": "#111111"}}',
        uuid=uuid.uuid4(),
    )
    theme_b = Theme(
        theme_name="Dark Mode?",
        json_data='{"token": {"colorPrimary": "#222222"}}',
        uuid=uuid.uuid4(),
    )
    db.session.add_all([theme_a, theme_b])
    db.session.flush()

    dash_a = Dashboard(
        dashboard_title="Dashboard A",
        theme=theme_a,
        uuid=uuid.uuid4(),
    )
    dash_b = Dashboard(
        dashboard_title="Dashboard B",
        theme=theme_b,
        uuid=uuid.uuid4(),
    )
    db.session.add_all([dash_a, dash_b])
    db.session.flush()

    with (
        patch(
            "superset.commands.dashboard.export.DashboardDAO.find_by_ids",
            return_value=[dash_a, dash_b],
        ),
        patch(
            "superset.commands.theme.export.ThemeDAO.find_by_ids",
            side_effect=lambda ids, **kwargs: (
                [theme_a] if ids == [theme_a.id] else [theme_b]
            ),
        ),
        patch(
            "superset.commands.dashboard.export.feature_flag_manager.is_feature_enabled",
            return_value=False,
        ),
    ):
        exported = {
            path: content()
            for path, content in ExportDashboardsCommand(
                [cast(int, dash_a.id), cast(int, dash_b.id)]
            ).run()
        }

    theme_paths = sorted(path for path in exported if path.startswith("themes/"))
    assert theme_paths == [
        f"themes/Dark_Mode_{theme_a.id}.yaml",
        f"themes/Dark_Mode_{theme_b.id}.yaml",
    ]
    exported_theme_uuids = {
        yaml.safe_load(exported[path])["uuid"] for path in theme_paths
    }
    assert exported_theme_uuids == {str(theme_a.uuid), str(theme_b.uuid)}
