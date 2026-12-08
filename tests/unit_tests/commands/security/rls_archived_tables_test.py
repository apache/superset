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
"""RLS rule update/delete access checks with archived datasets, on a real ORM."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from unittest.mock import patch

import pytest
from sqlalchemy.orm.session import Session

from tests.unit_tests.conftest import with_feature_flags

ARCHIVED = datetime(2026, 1, 1)


@pytest.fixture
def rule_ids(session: Session) -> dict[str, int]:
    """Seed one RLS rule bound to a live dataset and an archived dataset."""
    from superset import db
    from superset.connectors.sqla.models import (
        Database,
        RowLevelSecurityFilter,
        SqlaTable,
    )
    from superset.utils.core import RowLevelSecurityFilterType

    session.connection().exec_driver_sql("PRAGMA foreign_keys=ON")
    SqlaTable.metadata.create_all(session.get_bind())
    database = Database(database_name="d", sqlalchemy_uri="sqlite://")
    live = SqlaTable(table_name="live", database=database)
    archived = SqlaTable(table_name="archived", database=database, deleted_at=ARCHIVED)
    rule = RowLevelSecurityFilter(
        name="rule",
        filter_type=RowLevelSecurityFilterType.BASE.value,
        clause="1 = 1",
        tables=[live, archived],
    )
    db.session.add_all([live, archived, rule])
    db.session.flush()
    ids = {"rule": rule.id, "live": live.id, "archived": archived.id}
    db.session.expunge_all()
    return ids


def _deny_archived(archived_id: int) -> Any:
    """Grant datasource access to every table except the archived one."""
    return patch(
        "superset.commands.security.utils.security_manager.can_access_datasource",
        side_effect=lambda datasource: datasource.id != archived_id,
    )


@with_feature_flags(SOFT_DELETE=True)
def test_get_tables_includes_archived_datasets(rule_ids: dict[str, int]) -> None:
    from superset.daos.security import RLSDAO

    rule = RLSDAO.find_by_id(rule_ids["rule"])
    assert rule is not None
    # The relationship hides archived datasets, the DAO helper does not.
    assert {table.id for table in rule.tables} == {rule_ids["live"]}
    assert {table.id for table in RLSDAO.get_tables(rule)} == {
        rule_ids["live"],
        rule_ids["archived"],
    }


@with_feature_flags(SOFT_DELETE=True)
def test_update_rls_rule_checks_access_on_archived_datasets(
    rule_ids: dict[str, int],
) -> None:
    from superset.commands.security.exceptions import RLSDatasourceForbiddenError
    from superset.commands.security.update import UpdateRLSRuleCommand

    with _deny_archived(rule_ids["archived"]) as can_access:
        command = UpdateRLSRuleCommand(rule_ids["rule"], {"name": "renamed"})
        with pytest.raises(RLSDatasourceForbiddenError):
            command.validate()

    checked = {call.kwargs["datasource"].id for call in can_access.call_args_list}
    assert rule_ids["archived"] in checked


@with_feature_flags(SOFT_DELETE=True)
def test_update_rls_rule_allowed_with_access_to_archived_datasets(
    rule_ids: dict[str, int],
) -> None:
    from superset.commands.security.update import UpdateRLSRuleCommand

    with patch(
        "superset.commands.security.utils.security_manager.can_access_datasource",
        return_value=True,
    ) as can_access:
        UpdateRLSRuleCommand(rule_ids["rule"], {"name": "renamed"}).validate()

    checked = {call.kwargs["datasource"].id for call in can_access.call_args_list}
    assert checked == {rule_ids["live"], rule_ids["archived"]}


@with_feature_flags(SOFT_DELETE=True)
def test_delete_rls_rule_checks_access_on_archived_datasets(
    rule_ids: dict[str, int],
) -> None:
    from superset.commands.security.delete import DeleteRLSRuleCommand
    from superset.commands.security.exceptions import RLSDatasourceForbiddenError

    with _deny_archived(rule_ids["archived"]):
        command = DeleteRLSRuleCommand([rule_ids["rule"]])
        with pytest.raises(RLSDatasourceForbiddenError):
            command.validate()


@pytest.mark.parametrize("clear", [False, True])
@with_feature_flags(SOFT_DELETE=True)
def test_update_rls_rule_preserves_hidden_bindings(
    clear: bool,
    rule_ids: dict[str, int],
) -> None:
    """Replacing visible bindings preserves a preloaded, hidden binding."""
    from superset import db
    from superset.commands.security.update import UpdateRLSRuleCommand
    from superset.connectors.sqla.models import RLSFilterTables
    from superset.daos.security import RLSDAO

    rule = RLSDAO.find_by_id(rule_ids["rule"])
    assert rule is not None
    assert {table.id for table in rule.tables} == {rule_ids["live"]}
    requested = [] if clear else [rule_ids["live"]]
    with patch(
        "superset.commands.security.utils.security_manager.can_access_datasource",
        return_value=True,
    ):
        UpdateRLSRuleCommand(
            rule_ids["rule"], {"name": "renamed", "tables": requested}
        ).run()

    stored = {
        row.table_id
        for row in db.session.query(RLSFilterTables).filter(
            RLSFilterTables.c.rls_filter_id == rule_ids["rule"]
        )
    }
    assert stored == set(requested) | {rule_ids["archived"]}
    assert rule.name == "renamed"
