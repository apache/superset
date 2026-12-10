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

from uuid import UUID

from flask_appbuilder.security.sqla.models import User
from sqlalchemy import func

from superset.daos.base import BaseDAO
from superset.extensions import db
from superset.models.dashboard_saved_view import DashboardSavedView


class DashboardSavedViewDAO(BaseDAO[DashboardSavedView]):
    """Saved views are personal: every query here is scoped to one user."""

    @staticmethod
    def lock_user(user_id: int) -> None:
        """Serialize writes before checking the limit, names, or default.

        Lock a stable parent row: locking existing views cannot protect the
        first view, or inserts into an empty collection. The transaction's
        commit or rollback releases the lock.
        """
        if db.session.get_bind().dialect.name == "sqlite":
            # SQLite ignores FOR UPDATE; a no-op write takes its writer lock
            # before the collection is read, including an empty collection.
            db.session.query(User).filter(User.id == user_id).update(
                {User.id: User.id}, synchronize_session=False
            )
        db.session.query(User.id).filter(User.id == user_id).with_for_update().one()

    @staticmethod
    def find_for_user(dashboard_id: int, user_id: int) -> list[DashboardSavedView]:
        return (
            db.session.query(DashboardSavedView)
            .filter(
                DashboardSavedView.dashboard_id == dashboard_id,
                DashboardSavedView.user_id == user_id,
            )
            .order_by(func.lower(DashboardSavedView.name), DashboardSavedView.id)
            .all()
        )

    @staticmethod
    def find_one_for_user(
        dashboard_id: int, user_id: int, view_uuid: UUID, *, for_update: bool = False
    ) -> DashboardSavedView | None:
        query = db.session.query(DashboardSavedView).filter(
            DashboardSavedView.dashboard_id == dashboard_id,
            DashboardSavedView.user_id == user_id,
            DashboardSavedView.uuid == view_uuid,
        )
        if for_update:
            query = query.populate_existing().with_for_update()
        return query.one_or_none()

    @staticmethod
    def find_default_for_user(
        dashboard_id: int, user_id: int
    ) -> DashboardSavedView | None:
        return (
            db.session.query(DashboardSavedView)
            .filter(
                DashboardSavedView.dashboard_id == dashboard_id,
                DashboardSavedView.user_id == user_id,
                DashboardSavedView.is_default.is_(True),
            )
            .order_by(DashboardSavedView.changed_on.desc())
            .first()
        )

    @staticmethod
    def count_for_user(dashboard_id: int, user_id: int) -> int:
        # Locking reads see the latest committed rows even at REPEATABLE READ.
        # The collection is bounded, and aggregates cannot use FOR UPDATE on
        # PostgreSQL, so count the selected IDs instead.
        return len(
            db.session.query(DashboardSavedView.id)
            .filter(
                DashboardSavedView.dashboard_id == dashboard_id,
                DashboardSavedView.user_id == user_id,
            )
            .with_for_update()
            .all()
        )

    @staticmethod
    def name_exists(
        dashboard_id: int,
        user_id: int,
        name: str,
        exclude_id: int | None = None,
    ) -> bool:
        """Whether the user has another view with this name, ignoring case.

        Compare in Python: SQL ``lower()`` folds only ASCII on some databases
        (SQLite, or a C collation), so "Été" and "été" would not match there.
        The per-user collection is bounded, so reading its names is cheap.
        """
        query = db.session.query(DashboardSavedView.name).filter(
            DashboardSavedView.dashboard_id == dashboard_id,
            DashboardSavedView.user_id == user_id,
        )
        if exclude_id is not None:
            query = query.filter(DashboardSavedView.id != exclude_id)
        folded = name.casefold()
        return any(
            existing.casefold() == folded for (existing,) in query.with_for_update()
        )

    @staticmethod
    def clear_default(
        dashboard_id: int, user_id: int, exclude_id: int | None = None
    ) -> None:
        """Unset the user's default view, so at most one view is the default."""
        query = db.session.query(DashboardSavedView).filter(
            DashboardSavedView.dashboard_id == dashboard_id,
            DashboardSavedView.user_id == user_id,
            DashboardSavedView.is_default.is_(True),
        )
        if exclude_id is not None:
            query = query.filter(DashboardSavedView.id != exclude_id)
        for view in query.populate_existing().with_for_update().all():
            view.is_default = False
