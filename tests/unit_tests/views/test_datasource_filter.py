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
"""``DatasourceFilter`` lists the datasets a user edits, like ``raise_for_access``."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from unittest.mock import patch

import pytest
from flask_appbuilder.models.sqla.interface import SQLAInterface
from sqlalchemy.orm import Session

from superset.connectors.sqla.models import Database, SqlaTable
from superset.constants import SKIP_VISIBILITY_FILTER_CLASSES
from superset.subjects.models import Subject
from superset.subjects.types import SubjectType
from superset.views.base import DatasourceFilter

EDITOR_ID = 2
NON_EDITOR_ID = 3


@pytest.fixture
def datasets(session: Session) -> dict[str, Any]:
    """One granted dataset, one live and one soft-deleted dataset edited by
    user 2, and one live dataset nobody edits."""
    SqlaTable.metadata.create_all(session.get_bind())
    editor = Subject(label="editor", type=SubjectType.USER, user_id=EDITOR_ID)
    database = Database(database_name="ds-filter", sqlalchemy_uri="sqlite://")
    session.add_all([editor, database])
    session.flush()
    rows = {
        "granted": SqlaTable(table_name="granted", database_id=database.id),
        "edited": SqlaTable(
            table_name="edited", database_id=database.id, editors=[editor]
        ),
        "edited_deleted": SqlaTable(
            table_name="edited_deleted",
            database_id=database.id,
            editors=[editor],
            deleted_at=datetime(2026, 1, 1),
        ),
        "other": SqlaTable(table_name="other", database_id=database.id),
        "other_deleted": SqlaTable(
            table_name="other_deleted",
            database_id=database.id,
            deleted_at=datetime(2026, 1, 1),
        ),
    }
    session.add_all(rows.values())
    session.flush()
    result: dict[str, Any] = {name: row.id for name, row in rows.items()}
    result["granted_perm"] = rows["granted"].perm
    session.expunge_all()
    return result


def _visible(
    session: Session,
    datasets: dict[str, Any],
    user_id: int | None,
    *,
    include_deleted: bool = False,
    guest: bool = False,
) -> set[str]:
    query = session.query(SqlaTable.id)
    if include_deleted:
        # What a deleted-state rison filter does before the base filter runs.
        query = query.execution_options(**{SKIP_VISIBILITY_FILTER_CLASSES: {SqlaTable}})

    def view_menu_names(permission_name: str) -> set[str]:
        if permission_name == "datasource_access":
            return {datasets["granted_perm"]}
        return set()

    with (
        patch(
            "superset.views.base.security_manager.can_access_all_datasources",
            return_value=False,
        ),
        patch(
            "superset.views.base.security_manager.is_guest_user",
            return_value=guest,
        ),
        patch(
            "superset.security_manager.get_accessible_databases",
            return_value=[],
        ),
        patch(
            "superset.security_manager.user_view_menu_names",
            side_effect=view_menu_names,
        ),
        patch("superset.views.base.utils.get_user_id", return_value=user_id),
    ):
        query = DatasourceFilter("id", SQLAInterface(SqlaTable)).apply(query, None)
        ids = {row_id for (row_id,) in query.all()}
    session.info.get(SKIP_VISIBILITY_FILTER_CLASSES, set()).discard(SqlaTable)
    names = {
        name: row_id for name, row_id in datasets.items() if name != "granted_perm"
    }
    return {name for name, row_id in names.items() if row_id in ids}


def test_editor_sees_edited_dataset_without_grant(
    session: Session, datasets: dict[str, Any]
) -> None:
    assert _visible(session, datasets, EDITOR_ID) == {"granted", "edited"}


def test_non_editor_without_grant_does_not_see_dataset(
    session: Session, datasets: dict[str, Any]
) -> None:
    assert _visible(session, datasets, NON_EDITOR_ID) == {"granted"}


def test_no_user_gets_no_editor_leg(session: Session, datasets: dict[str, Any]) -> None:
    assert _visible(session, datasets, None) == {"granted"}


def test_guest_gets_no_editor_leg(session: Session, datasets: dict[str, Any]) -> None:
    """Guest-token principals are never editors (``is_editor``)."""
    assert _visible(session, datasets, EDITOR_ID, guest=True) == {"granted"}


def test_soft_deleted_rows_unchanged(
    session: Session, datasets: dict[str, Any]
) -> None:
    """With soft-deleted rows opted in, an editor still reaches only their
    own trash, and a non-editor without a grant reaches none of it."""
    assert _visible(session, datasets, EDITOR_ID, include_deleted=True) == {
        "granted",
        "edited",
        "edited_deleted",
    }
    assert _visible(session, datasets, NON_EDITOR_ID, include_deleted=True) == {
        "granted"
    }
