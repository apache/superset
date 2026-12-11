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
from superset.models.dashboard_saved_view import (
    DashboardSavedView,
    DashboardSavedViewDefault,
)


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
        dashboard_id: int, user_id: int, *, for_update: bool = False
    ) -> DashboardSavedView | None:
        """Read the scoped pointer, using a current read for preference writes."""
        query = (
            db.session.query(DashboardSavedView)
            .join(
                DashboardSavedViewDefault,
                DashboardSavedViewDefault.saved_view_id == DashboardSavedView.id,
            )
            .filter(
                DashboardSavedView.dashboard_id == dashboard_id,
                DashboardSavedView.user_id == user_id,
                DashboardSavedViewDefault.dashboard_id == dashboard_id,
                DashboardSavedViewDefault.user_id == user_id,
            )
        )
        if for_update:
            query = query.populate_existing().with_for_update()
        return query.one_or_none()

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
    def _expire_default_flags(dashboard_id: int, user_id: int) -> None:
        """Refresh computed flags even when callers retain loaded view objects."""
        db.session.flush()
        for view in list(db.session.identity_map.values()):
            if (
                isinstance(view, DashboardSavedView)
                and view.dashboard_id == dashboard_id
                and view.user_id == user_id
            ):
                db.session.expire(view, ["is_default"])

    @staticmethod
    def set_default(view: DashboardSavedView) -> None:
        """Point at this view under the caller's user-row lock."""
        db.session.flush()
        pointer = (
            db.session.query(DashboardSavedViewDefault)
            .filter_by(dashboard_id=view.dashboard_id, user_id=view.user_id)
            .populate_existing()
            .with_for_update()
            .one_or_none()
        )
        if pointer is None:
            db.session.add(
                DashboardSavedViewDefault(
                    dashboard_id=view.dashboard_id,
                    user_id=view.user_id,
                    saved_view_id=view.id,
                )
            )
        else:
            pointer.saved_view_id = view.id
        DashboardSavedViewDAO._expire_default_flags(view.dashboard_id, view.user_id)

    @staticmethod
    def clear_default(
        dashboard_id: int, user_id: int, view_id: int | None = None
    ) -> None:
        """Remove a personal preference, optionally only if it selects this view."""
        query = db.session.query(DashboardSavedViewDefault).filter_by(
            dashboard_id=dashboard_id,
            user_id=user_id,
        )
        if view_id is not None:
            query = query.filter(DashboardSavedViewDefault.saved_view_id == view_id)
        for pointer in query.populate_existing().with_for_update().all():
            db.session.delete(pointer)
        DashboardSavedViewDAO._expire_default_flags(dashboard_id, user_id)
