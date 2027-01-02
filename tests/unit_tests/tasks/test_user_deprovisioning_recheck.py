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
"""Database tests for the per-user recheck of ``users.deprovision``."""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import pytest
from sqlalchemy import update
from sqlalchemy.orm.session import Session

from superset.tasks import user_deprovisioning as module

STATUS = {"u1@example.com": True, "u2@example.com": True}
OPTIONS: dict[str, Any] = {
    "max_per_run": 10,
    "min_match_ratio": 0.8,
    "excluded_roles": ["Admin"],
}


@pytest.mark.parametrize("during", [1, 2], ids=["first_user", "second_user"])
@pytest.mark.parametrize("change", [None, "email", "role", "group_role"])
def test_second_user_changes_while_the_run_applies(
    session: Session, change: str | None, during: int
) -> None:
    """A user is judged on their current email and roles, not on the plan's."""
    from superset import security_manager
    from superset.reports.models import ReportSchedule

    user_model = security_manager.user_model
    ReportSchedule.metadata.create_all(session.get_bind())
    admin = security_manager.role_model(name="Admin")
    group = security_manager.group_model(name="staff")
    users = [
        user_model(
            id=uid,
            username=f"user{uid}",
            first_name="First",
            last_name="Last",
            email=f"u{uid}@example.com",
            active=True,
        )
        for uid in (1, 2)
    ]
    users[1].groups = [group]
    session.add_all([admin, group, *users])
    session.commit()
    admin_id, group_id = admin.id, group.id

    def guard(user: Any) -> None:
        """Runs in each user's transaction, before the locked read."""
        # Loads the roles, as the real guard does, so stale ones would be reused.
        security_manager.get_user_roles(user)
        if user.id != during:
            return
        # Core statements leave the objects already loaded unchanged.
        if change == "email":
            table = user_model.__table__
            session.execute(
                update(table).where(table.c.id == 2).values(email="new@example.com")
            )
        elif change == "role":
            table = user_model.roles.property.secondary
            session.execute(table.insert().values(user_id=2, role_id=admin_id))
        elif change == "group_role":
            table = security_manager.group_model.roles.property.secondary
            session.execute(table.insert().values(group_id=group_id, role_id=admin_id))

    with (
        patch("superset.daos.user.UserDAO.check_can_remove", side_effect=guard),
        patch.object(module, "event_logger"),
    ):
        assert module._apply([1, 2], STATUS, OPTIONS) == (1 if change else 2)

    session.expire_all()
    assert session.get(user_model, 1).active is False
    assert session.get(user_model, 2).active is bool(change)


def test_last_administrator_is_left_to_the_guard(session: Session) -> None:
    """One user's recheck cannot tell whether other administrators exist."""
    from superset import security_manager
    from superset.reports.models import ReportSchedule

    user_model = security_manager.user_model
    ReportSchedule.metadata.create_all(session.get_bind())
    admin = security_manager.role_model(name="Admin")
    session.add_all(
        [
            user_model(
                id=uid,
                username=f"user{uid}",
                first_name="First",
                last_name="Last",
                email=f"u{uid}@example.com",
                active=True,
                roles=[admin],
            )
            for uid in (1, 2)
        ]
    )
    session.commit()

    with patch.object(module, "event_logger"):
        assert module._apply([1, 2], STATUS, OPTIONS | {"excluded_roles": []}) == 1

    session.expire_all()
    assert session.get(user_model, 1).active is False
    assert session.get(user_model, 2).active is True
