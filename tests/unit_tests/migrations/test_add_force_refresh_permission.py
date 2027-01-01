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
"""Migration tests for ``7d2c4e9b1a63`` (add ``can_force_refresh``)."""

from importlib import import_module

import pytest
from sqlalchemy.orm import Session

from superset.migrations.shared.security_converge import (
    _find_pvm,
    add_pvms,
    Base,
    Role,
)

migration = import_module(
    "superset.migrations.versions."
    "2027-01-02_12-00_7d2c4e9b1a63_add_force_refresh_permission"
)


@pytest.fixture(autouse=True)
def setup_tables(session: Session) -> None:
    Base.metadata.create_all(session.get_bind())


def _permissions(session: Session, role_name: str) -> list[str]:
    role = session.query(Role).filter_by(name=role_name).one()
    return sorted(str(pvm) for pvm in role.permissions)


def test_roles_that_read_charts_keep_force_refresh(session: Session) -> None:
    (read_chart, write_chart) = add_pvms(session, {"Chart": ("can_read", "can_write")})
    session.add(Role(name="Viewer", permissions=[read_chart]))
    session.add(Role(name="Writer", permissions=[write_chart]))
    session.add(Role(name="Empty", permissions=[]))
    session.commit()

    for _ in range(2):  # running it again changes nothing
        migration.do_upgrade(session)
        session.commit()
        assert _permissions(session, "Viewer") == [
            "can_force_refresh Superset",
            "can_read Chart",
        ]
        assert _permissions(session, "Writer") == ["can_write Chart"]
        assert _permissions(session, "Empty") == []


def test_new_database_without_roles(session: Session) -> None:
    """``superset init`` creates the roles after the migrations."""
    migration.do_upgrade(session)
    session.commit()
    assert _find_pvm(session, "Superset", "can_force_refresh") is not None


def test_downgrade_removes_only_force_refresh(session: Session) -> None:
    (read_chart, _) = add_pvms(
        session, {"Chart": ("can_read",), "Superset": ("can_csv",)}
    )
    session.add(Role(name="Viewer", permissions=[read_chart]))
    session.commit()
    migration.do_upgrade(session)
    session.commit()

    migration.do_downgrade(session)
    session.commit()

    assert _permissions(session, "Viewer") == ["can_read Chart"]
    assert _find_pvm(session, "Superset", "can_force_refresh") is None
    assert _find_pvm(session, "Superset", "can_csv") is not None
