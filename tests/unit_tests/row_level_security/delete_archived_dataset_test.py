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
"""Deleting an RLS rule that references an archived (soft-deleted) dataset.

The soft-delete visibility filter hides archived datasets from
``RowLevelSecurityFilter.tables``, so the ORM alone would leave their
``rls_filter_tables`` rows behind and the foreign key would refuse the delete.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from unittest.mock import patch

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from superset.commands.security.delete import DeleteRLSRuleCommand
from superset.commands.security.exceptions import RLSDatasourceForbiddenError
from superset.connectors.sqla.models import (
    RLSFilterTables,
    RowLevelSecurityFilter,
    SqlaTable,
)
from superset.daos.security import RLSDAO
from superset.models.core import Database
from superset.models.helpers import skip_visibility_filter


@pytest.fixture(autouse=True)
def _soft_delete_on() -> Iterator[None]:
    with (
        patch("superset.models.helpers.is_feature_enabled", return_value=True),
        patch("superset.daos.base.is_feature_enabled", return_value=True),
    ):
        yield


@pytest.fixture
def rule_with_archived_dataset(session: Session) -> dict[str, Any]:
    """A rule naming one live and one archived dataset, with FKs enforced."""
    engine = session.get_bind()
    with engine.connect() as connection:
        connection.exec_driver_sql("PRAGMA foreign_keys=ON")
    SqlaTable.metadata.create_all(engine)

    database = Database(database_name="db", sqlalchemy_uri="sqlite://")
    live = SqlaTable(table_name="live", schema="main", database=database)
    archived = SqlaTable(table_name="archived", schema="main", database=database)
    rule = RowLevelSecurityFilter(
        name="rule",
        filter_type="Regular",
        clause="1 = 1",
        tables=[live, archived],
    )
    session.add_all([database, live, archived, rule])
    session.commit()
    assert session.connection().exec_driver_sql("PRAGMA foreign_keys").scalar() == 1

    archived.soft_delete()
    session.commit()
    session.expire_all()
    return {"rule_id": rule.id, "archived_id": archived.id, "live_id": live.id}


def _association_count(session: Session, rule_id: int) -> int:
    return session.execute(
        select(func.count())
        .select_from(RLSFilterTables)
        .where(RLSFilterTables.c.rls_filter_id == rule_id)
    ).scalar_one()


def test_delete_rule_referencing_archived_dataset(
    session: Session, rule_with_archived_dataset: dict[str, Any]
) -> None:
    rule_id = rule_with_archived_dataset["rule_id"]
    assert _association_count(session, rule_id) == 2

    with patch(
        "superset.commands.security.utils.security_manager.can_access_datasource",
        return_value=True,
    ):
        DeleteRLSRuleCommand([rule_id]).run()

    assert session.get(RowLevelSecurityFilter, rule_id) is None
    assert _association_count(session, rule_id) == 0
    # The datasets themselves are untouched; the archived one stays archived.
    with skip_visibility_filter(session, SqlaTable):
        archived = session.get(SqlaTable, rule_with_archived_dataset["archived_id"])
    assert archived is not None
    assert archived.deleted_at is not None
    assert session.get(SqlaTable, rule_with_archived_dataset["live_id"]) is not None


def test_hard_delete_with_loaded_tables_collection(
    session: Session, rule_with_archived_dataset: dict[str, Any]
) -> None:
    """A loaded ``tables`` collection does not make the ORM delete rows twice."""
    rule_id = rule_with_archived_dataset["rule_id"]
    rule = session.get(RowLevelSecurityFilter, rule_id)
    assert [table.id for table in rule.tables] == [
        rule_with_archived_dataset["live_id"]
    ]

    RLSDAO.hard_delete([rule])
    session.flush()

    assert session.get(RowLevelSecurityFilter, rule_id) is None
    assert _association_count(session, rule_id) == 0


def test_delete_checks_access_to_archived_dataset(
    session: Session, rule_with_archived_dataset: dict[str, Any]
) -> None:
    """The datasource access check covers archived datasets too."""
    archived_id = rule_with_archived_dataset["archived_id"]

    with patch(
        "superset.commands.security.utils.security_manager.can_access_datasource",
        side_effect=lambda datasource: datasource.id != archived_id,
    ):
        with pytest.raises(RLSDatasourceForbiddenError):
            DeleteRLSRuleCommand([rule_with_archived_dataset["rule_id"]]).validate()


def test_delete_endpoint_removes_rule_with_archived_dataset(
    session: Session,
    client: Any,
    full_api_access: None,
    rule_with_archived_dataset: dict[str, Any],
) -> None:
    rule_id = rule_with_archived_dataset["rule_id"]

    with patch(
        "superset.commands.security.utils.security_manager.can_access_datasource",
        return_value=True,
    ):
        response = client.delete(f"/api/v1/rowlevelsecurity/{rule_id}")

    assert response.status_code == 200, response.json
    assert session.get(RowLevelSecurityFilter, rule_id) is None
    assert _association_count(session, rule_id) == 0


def test_delete_endpoint_failure_does_not_leak_database_error(
    session: Session,
    client: Any,
    full_api_access: None,
    rule_with_archived_dataset: dict[str, Any],
) -> None:
    """A database failure while deleting returns a generic message."""
    rule_id = rule_with_archived_dataset["rule_id"]
    db_error = IntegrityError(
        "DELETE FROM row_level_security_filters WHERE id = ?",
        (rule_id,),
        Exception("FOREIGN KEY constraint failed"),
    )

    with (
        patch(
            "superset.commands.security.utils.security_manager.can_access_datasource",
            return_value=True,
        ),
        patch(
            "superset.commands.security.delete.RLSDAO.delete",
            side_effect=db_error,
        ),
    ):
        response = client.delete(f"/api/v1/rowlevelsecurity/{rule_id}")

    body = response.get_data(as_text=True)
    assert response.status_code == 422
    assert response.json == {"message": "RLS rules could not be deleted."}
    assert "FOREIGN KEY" not in body
    assert "row_level_security_filters" not in body
    assert "IntegrityError" not in body


def test_delete_endpoint_forbidden_without_datasource_access(
    session: Session,
    client: Any,
    full_api_access: None,
    rule_with_archived_dataset: dict[str, Any],
) -> None:
    """The single-rule endpoint applies the same datasource check as bulk delete."""
    rule_id = rule_with_archived_dataset["rule_id"]
    archived_id = rule_with_archived_dataset["archived_id"]

    with patch(
        "superset.commands.security.utils.security_manager.can_access_datasource",
        side_effect=lambda datasource: datasource.id != archived_id,
    ):
        response = client.delete(f"/api/v1/rowlevelsecurity/{rule_id}")

    assert response.status_code == 403
    assert session.get(RowLevelSecurityFilter, rule_id) is not None
    assert _association_count(session, rule_id) == 2


def test_delete_endpoint_unknown_rule(
    session: Session,
    client: Any,
    full_api_access: None,
    rule_with_archived_dataset: dict[str, Any],
) -> None:
    response = client.delete("/api/v1/rowlevelsecurity/999999")

    assert response.status_code == 404


def test_bulk_delete_endpoint_forbidden_without_datasource_access(
    session: Session,
    client: Any,
    full_api_access: None,
    rule_with_archived_dataset: dict[str, Any],
) -> None:
    """Bulk delete refuses a rule naming an archived dataset the caller cannot
    access, and leaves the rule in place."""
    rule_id = rule_with_archived_dataset["rule_id"]
    archived_id = rule_with_archived_dataset["archived_id"]

    with patch(
        "superset.commands.security.utils.security_manager.can_access_datasource",
        side_effect=lambda datasource: datasource.id != archived_id,
    ):
        response = client.delete(f"/api/v1/rowlevelsecurity/?q=!({rule_id})")

    assert response.status_code == 403
    assert session.get(RowLevelSecurityFilter, rule_id) is not None
    assert _association_count(session, rule_id) == 2


def test_bulk_delete_endpoint_failure_does_not_leak_database_error(
    session: Session,
    client: Any,
    full_api_access: None,
    rule_with_archived_dataset: dict[str, Any],
) -> None:
    """A database failure during bulk delete returns a generic message."""
    rule_id = rule_with_archived_dataset["rule_id"]
    db_error = IntegrityError(
        "DELETE FROM row_level_security_filters WHERE id = ?",
        (rule_id,),
        Exception("FOREIGN KEY constraint failed"),
    )

    with (
        patch(
            "superset.commands.security.utils.security_manager.can_access_datasource",
            return_value=True,
        ),
        patch(
            "superset.commands.security.delete.RLSDAO.delete",
            side_effect=db_error,
        ),
    ):
        response = client.delete(f"/api/v1/rowlevelsecurity/?q=!({rule_id})")

    body = response.get_data(as_text=True)
    assert response.status_code == 422
    assert response.json == {"message": "RLS rules could not be deleted."}
    assert "FOREIGN KEY" not in body
    assert "row_level_security_filters" not in body
    assert "IntegrityError" not in body
