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
"""Export/import of per-component theme references in ``position_json``."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.orm.session import Session


def _position(metas: dict[str, dict[str, Any]]) -> dict[str, Any]:
    position: dict[str, Any] = {
        "DASHBOARD_VERSION_KEY": "v2",
        "ROOT_ID": {"children": ["GRID_ID"], "id": "ROOT_ID", "type": "ROOT"},
        "GRID_ID": {
            "children": list(metas),
            "id": "GRID_ID",
            "parents": ["ROOT_ID"],
            "type": "GRID",
        },
    }
    for component_id, meta in metas.items():
        position[component_id] = {
            "children": [],
            "id": component_id,
            "parents": ["ROOT_ID", "GRID_ID"],
            "type": "ROW",
            "meta": meta,
        }
    return position


def _create_theme(name: str) -> Any:
    from superset import db
    from superset.models.core import Theme

    theme = Theme(theme_name=name, json_data="{}", uuid=uuid.uuid4())
    db.session.add(theme)
    db.session.flush()
    return theme


def test_find_component_theme_refs() -> None:
    from superset.commands.dashboard.importers.v1.utils import (
        find_component_theme_ids,
        find_component_theme_uuids,
    )

    theme_uuid = str(uuid.uuid4())
    position = _position(
        {
            "ROW-a": {"themeId": 3, "themeUuid": theme_uuid},
            "ROW-b": {"themeId": None},
            "ROW-c": {"background": "BACKGROUND_WHITE"},
            "ROW-d": {"themeId": True},
        }
    )

    assert find_component_theme_ids(position) == {3}
    assert find_component_theme_uuids(position) == {theme_uuid}


def test_export_adds_theme_uuid_and_drops_dangling_ids(session: Session) -> None:
    from superset import db
    from superset.commands.dashboard.export import _add_component_theme_uuids
    from superset.models.core import Theme

    Theme.metadata.create_all(db.session.get_bind())
    theme = _create_theme("Brand")

    position = _position(
        {
            "ROW-themed": {"themeId": theme.id},
            "ROW-deleted": {"themeId": theme.id + 1000},
            "ROW-plain": {"background": "BACKGROUND_WHITE"},
        }
    )
    _add_component_theme_uuids(position)

    assert position["ROW-themed"]["meta"] == {
        "themeId": theme.id,
        "themeUuid": str(theme.uuid),
    }
    # A reference to a theme that no longer exists must not survive the export,
    # otherwise it could resolve to an unrelated theme in the target environment
    assert position["ROW-deleted"]["meta"] == {"themeId": None}
    assert position["ROW-plain"]["meta"] == {"background": "BACKGROUND_WHITE"}


def test_import_remaps_theme_ids_by_uuid(session: Session) -> None:
    from superset import db
    from superset.commands.dashboard.importers.v1.utils import (
        update_component_theme_refs,
    )
    from superset.models.core import Theme

    Theme.metadata.create_all(db.session.get_bind())
    existing = _create_theme("Already here")
    bundled_uuid = str(uuid.uuid4())

    position = _position(
        {
            # imported in the same bundle: mapped through theme_ids
            "ROW-bundled": {"themeId": 1, "themeUuid": bundled_uuid},
            # not in the bundle but present in this environment: looked up
            "ROW-existing": {"themeId": 2, "themeUuid": str(existing.uuid)},
            # unknown everywhere: cleared so the component inherits
            "ROW-missing": {"themeId": 3, "themeUuid": str(uuid.uuid4())},
            # an id with no uuid is environment-local, so it is cleared too
            "ROW-bare": {"themeId": 4},
            "ROW-plain": {"background": "BACKGROUND_WHITE"},
        }
    )
    update_component_theme_refs(position, {bundled_uuid: 42})

    assert position["ROW-bundled"]["meta"] == {"themeId": 42}
    assert position["ROW-existing"]["meta"] == {"themeId": existing.id}
    assert position["ROW-missing"]["meta"] == {"themeId": None}
    assert position["ROW-bare"]["meta"] == {"themeId": None}
    assert position["ROW-plain"]["meta"] == {"background": "BACKGROUND_WHITE"}
