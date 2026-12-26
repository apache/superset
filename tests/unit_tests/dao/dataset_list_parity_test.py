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
"""The dataset list (``DatasourceFilter``) and the combined datasource list
(``DatasourceDAO.build_dataset_query``) return the same live datasets for
the same user."""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import pytest
from flask_appbuilder.models.sqla.interface import SQLAInterface
from flask_appbuilder.security.sqla.models import (
    assoc_group_role,
    assoc_user_group,
    assoc_user_role,
)
from sqlalchemy.orm import Session

from superset import security_manager
from superset.connectors.sqla.models import Database, SqlaTable
from superset.daos.datasource import DatasourceDAO
from superset.subjects.models import Subject
from superset.subjects.types import SubjectType
from superset.views.base import DatasourceFilter

USER_EDITOR_ID = 2
ROLE_EDITOR_ID = 3
GROUP_EDITOR_ID = 4
NON_EDITOR_ID = 5
ROLE_ID = 77
GROUP_ID = 88
GROUP_ROLE_ID = 99

ALL_DATASETS = [
    "by_all",
    "by_group",
    "by_group_role",
    "by_role",
    "by_user",
    "granted",
    "nobody",
]


@pytest.fixture
def datasets(session: Session) -> dict[str, Any]:
    """One granted dataset, datasets edited through a user, a role, a group
    and a group-derived role, one edited through all four, and one nobody
    edits. User 2 is the user editor, user 3 holds the role, and user 4 is in
    the group, which holds the group role."""
    SqlaTable.metadata.create_all(session.get_bind())
    database = Database(database_name="list-parity", sqlalchemy_uri="sqlite://")
    user_subj = Subject(label="u", type=SubjectType.USER, user_id=USER_EDITOR_ID)
    role_subj = Subject(label="r", type=SubjectType.ROLE, role_id=ROLE_ID)
    group_subj = Subject(label="g", type=SubjectType.GROUP, group_id=GROUP_ID)
    group_role_subj = Subject(label="gr", type=SubjectType.ROLE, role_id=GROUP_ROLE_ID)
    session.add_all([database, user_subj, role_subj, group_subj, group_role_subj])
    session.flush()
    session.execute(
        assoc_user_role.insert().values(user_id=ROLE_EDITOR_ID, role_id=ROLE_ID)
    )
    session.execute(
        assoc_user_group.insert().values(user_id=GROUP_EDITOR_ID, group_id=GROUP_ID)
    )
    session.execute(
        assoc_group_role.insert().values(group_id=GROUP_ID, role_id=GROUP_ROLE_ID)
    )
    editors_by_name: dict[str, list[Subject]] = {
        "granted": [],
        "by_user": [user_subj],
        "by_role": [role_subj],
        "by_group": [group_subj],
        "by_group_role": [group_role_subj],
        "by_all": [user_subj, role_subj, group_subj, group_role_subj],
        "nobody": [],
    }
    rows = {
        name: SqlaTable(table_name=name, database_id=database.id, editors=editors)
        for name, editors in editors_by_name.items()
    }
    session.add_all(rows.values())
    session.flush()
    result: dict[str, Any] = {
        "names": {row.id: name for name, row in rows.items()},
        "granted_perm": rows["granted"].perm,
    }
    session.expunge_all()
    return result


def _both_lists(
    session: Session,
    datasets: dict[str, Any],
    user_id: int | None,
    *,
    guest: bool = False,
    all_datasources: bool = False,
) -> tuple[list[str], list[str]]:
    """Dataset names from ``DatasourceFilter`` and from
    ``build_dataset_query``, each sorted and with repeats kept."""

    def view_menu_names(permission_name: str) -> set[str]:
        if permission_name == "datasource_access":
            return {datasets["granted_perm"]}
        return set()

    with (
        patch.object(
            security_manager,
            "can_access_all_datasources",
            return_value=all_datasources,
        ),
        patch.object(security_manager, "is_guest_user", return_value=guest),
        patch.object(security_manager, "get_accessible_databases", return_value=[]),
        patch.object(
            security_manager, "user_view_menu_names", side_effect=view_menu_names
        ),
        patch("superset.utils.core.get_user_id", return_value=user_id),
    ):
        filtered = DatasourceFilter("id", SQLAInterface(SqlaTable)).apply(
            session.query(SqlaTable.id), None
        )
        filter_ids = [row_id for (row_id,) in filtered.all()]
        dao_query = DatasourceDAO.build_dataset_query(name_filter=None, sql_filter=None)
        dao_ids = [row.item_id for row in session.execute(dao_query)]
    names = datasets["names"]
    return (
        sorted(names[row_id] for row_id in filter_ids),
        sorted(names[row_id] for row_id in dao_ids),
    )


@pytest.mark.parametrize(
    "user_id, options, expected",
    [
        pytest.param(
            USER_EDITOR_ID, {}, ["by_all", "by_user", "granted"], id="user-editor"
        ),
        pytest.param(
            ROLE_EDITOR_ID, {}, ["by_all", "by_role", "granted"], id="role-editor"
        ),
        pytest.param(
            GROUP_EDITOR_ID,
            {},
            ["by_all", "by_group", "by_group_role", "granted"],
            id="group-editor",
        ),
        pytest.param(NON_EDITOR_ID, {}, ["granted"], id="non-editor"),
        pytest.param(None, {}, ["granted"], id="no-user"),
        pytest.param(USER_EDITOR_ID, {"guest": True}, ["granted"], id="guest-token"),
        pytest.param(
            NON_EDITOR_ID, {"all_datasources": True}, ALL_DATASETS, id="admin"
        ),
    ],
)
def test_both_lists_return_the_same_datasets(
    session: Session,
    datasets: dict[str, Any],
    user_id: int | None,
    options: dict[str, bool],
    expected: list[str],
) -> None:
    """Both lists return the expected datasets, each listed once."""
    filter_names, dao_names = _both_lists(session, datasets, user_id, **options)
    assert filter_names == dao_names
    assert filter_names == expected
