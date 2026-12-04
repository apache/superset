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
"""RLS rule API writes check access on every bound dataset, archived ones too."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import prison
import pytest
from pytest_mock import MockerFixture
from sqlalchemy.orm.session import Session

from tests.unit_tests.conftest import with_feature_flags

ARCHIVED = datetime(2026, 1, 1)


@pytest.fixture
def rule_ids(mocker: MockerFixture, session: Session) -> dict[str, int]:
    """Seed one RLS rule bound to a live dataset and an archived dataset, and
    grant datasource access to every dataset except the archived one."""
    from superset import db
    from superset.connectors.sqla.models import (
        Database,
        RowLevelSecurityFilter,
        SqlaTable,
    )
    from superset.row_level_security.api import RLSRestApi
    from superset.utils.core import RowLevelSecurityFilterType

    mocker.patch.object(RLSRestApi.datamodel, "_session", session)
    session.connection().exec_driver_sql("PRAGMA foreign_keys=ON")
    SqlaTable.metadata.create_all(session.get_bind())
    database = Database(database_name="d", sqlalchemy_uri="sqlite://")
    live = SqlaTable(table_name="live", database=database)
    replacement = SqlaTable(table_name="replacement", database=database)
    archived = SqlaTable(table_name="archived", database=database, deleted_at=ARCHIVED)
    rule = RowLevelSecurityFilter(
        name="rule",
        filter_type=RowLevelSecurityFilterType.BASE.value,
        clause="1 = 1",
        tables=[live, archived],
    )
    db.session.add_all([live, archived, replacement, rule])
    db.session.commit()
    ids = {
        "rule": rule.id,
        "live": live.id,
        "archived": archived.id,
        "replacement": replacement.id,
    }

    mocker.patch(
        "superset.commands.security.utils.security_manager.can_access_datasource",
        side_effect=lambda datasource: datasource.id != ids["archived"],
    )
    return ids


def _rule_exists(rule_id: int) -> bool:
    from superset import db
    from superset.connectors.sqla.models import RowLevelSecurityFilter

    db.session.expire_all()
    return db.session.get(RowLevelSecurityFilter, rule_id) is not None


def _table_ids(rule_id: int) -> set[int]:
    """Read stored bindings directly, without dataset visibility filtering."""
    from superset import db
    from superset.connectors.sqla.models import RLSFilterTables

    return {
        row.table_id
        for row in db.session.query(RLSFilterTables).filter(
            RLSFilterTables.c.rls_filter_id == rule_id
        )
    }


@pytest.mark.parametrize("tables", [["live"], ["replacement"]])
@with_feature_flags(SOFT_DELETE=True)
def test_put_replaces_visible_bindings_preserving_archived(
    tables: list[str],
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
    rule_ids: dict[str, int],
) -> None:
    """A modal-style rename or visible-table change preserves hidden bindings."""
    from superset import db
    from superset.daos.security import RLSDAO

    mocker.patch(
        "superset.commands.security.utils.security_manager.can_access_datasource",
        return_value=True,
    )
    db.session.expire_all()
    shown = client.get(f"/api/v1/rowlevelsecurity/{rule_ids['rule']}")
    assert shown.status_code == 200
    assert {table["id"] for table in shown.json["result"]["tables"]} == {
        rule_ids["live"]
    }
    requested = [rule_ids[table] for table in tables]

    response = client.put(
        f"/api/v1/rowlevelsecurity/{rule_ids['rule']}",
        json={"name": "renamed", "tables": requested},
    )

    assert response.status_code == 200
    assert _table_ids(rule_ids["rule"]) == set(requested) | {rule_ids["archived"]}
    rule = RLSDAO.find_by_id(rule_ids["rule"])
    assert rule is not None
    assert rule.name == "renamed"


@with_feature_flags(SOFT_DELETE=True)
def test_put_preserves_archived_bindings_without_tables(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
    rule_ids: dict[str, int],
) -> None:
    """A partial update keeps both live and archived bindings."""
    mocker.patch(
        "superset.commands.security.utils.security_manager.can_access_datasource",
        return_value=True,
    )

    response = client.put(
        f"/api/v1/rowlevelsecurity/{rule_ids['rule']}",
        json={"name": "renamed"},
    )

    assert response.status_code == 200
    assert _table_ids(rule_ids["rule"]) == {rule_ids["live"], rule_ids["archived"]}


@pytest.mark.parametrize("include_tables", [False, True])
@with_feature_flags(SOFT_DELETE=True)
def test_put_forbidden_without_access_to_archived_dataset(
    include_tables: bool,
    client: Any,
    full_api_access: None,
    rule_ids: dict[str, int],
) -> None:
    payload: dict[str, Any] = {"name": "renamed"}
    if include_tables:
        payload["tables"] = [rule_ids["live"]]
    response = client.put(
        f"/api/v1/rowlevelsecurity/{rule_ids['rule']}",
        json=payload,
    )

    assert response.status_code == 403
    assert _table_ids(rule_ids["rule"]) == {rule_ids["live"], rule_ids["archived"]}


@with_feature_flags(SOFT_DELETE=True)
def test_delete_forbidden_without_access_to_archived_dataset(
    client: Any,
    full_api_access: None,
    rule_ids: dict[str, int],
) -> None:
    response = client.delete(f"/api/v1/rowlevelsecurity/{rule_ids['rule']}")

    assert response.status_code == 403
    assert _rule_exists(rule_ids["rule"])


@with_feature_flags(SOFT_DELETE=True)
def test_bulk_delete_forbidden_without_access_to_archived_dataset(
    client: Any,
    full_api_access: None,
    rule_ids: dict[str, int],
) -> None:
    response = client.delete(
        f"/api/v1/rowlevelsecurity/?q={prison.dumps([rule_ids['rule']])}"
    )

    assert response.status_code == 403
    assert _rule_exists(rule_ids["rule"])


@pytest.mark.parametrize("bulk", [False, True])
@with_feature_flags(SOFT_DELETE=True)
def test_delete_allowed_with_access_to_every_dataset(
    bulk: bool,
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
    rule_ids: dict[str, int],
) -> None:
    mocker.patch(
        "superset.commands.security.utils.security_manager.can_access_datasource",
        return_value=True,
    )

    url = (
        f"/api/v1/rowlevelsecurity/?q={prison.dumps([rule_ids['rule']])}"
        if bulk
        else f"/api/v1/rowlevelsecurity/{rule_ids['rule']}"
    )
    response = client.delete(url)

    assert response.status_code == 200
    assert response.json == {"message": "Deleted 1 rules" if bulk else "OK"}
    assert not _rule_exists(rule_ids["rule"])
    assert _table_ids(rule_ids["rule"]) == set()


@pytest.mark.parametrize("bulk", [False, True])
@with_feature_flags(SOFT_DELETE=True)
def test_delete_failure_rolls_back(
    bulk: bool,
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
    rule_ids: dict[str, int],
) -> None:
    """Both delete routes translate database failures and preserve the rule."""
    from sqlalchemy.exc import SQLAlchemyError

    from superset import db
    from superset.connectors.sqla.models import RowLevelSecurityFilter

    def fail_after_delete(models: list[RowLevelSecurityFilter]) -> None:
        """Fail after flushing a deletion so the assertion requires a rollback."""
        for model in models:
            db.session.delete(model)
        db.session.flush()
        raise SQLAlchemyError("delete failed")

    mocker.patch(
        "superset.commands.security.utils.security_manager.can_access_datasource",
        return_value=True,
    )
    mocker.patch(
        "superset.commands.security.delete.RLSDAO.delete",
        side_effect=fail_after_delete,
    )
    url = (
        f"/api/v1/rowlevelsecurity/?q={prison.dumps([rule_ids['rule']])}"
        if bulk
        else f"/api/v1/rowlevelsecurity/{rule_ids['rule']}"
    )

    response = client.delete(url)

    assert response.status_code == 422
    assert response.json == {"message": "RLS rules could not be deleted."}
    assert _rule_exists(rule_ids["rule"])
    assert _table_ids(rule_ids["rule"]) == {rule_ids["live"], rule_ids["archived"]}
