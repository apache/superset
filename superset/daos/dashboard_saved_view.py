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

from sqlalchemy import func

from superset.daos.base import BaseDAO
from superset.extensions import db
from superset.models.dashboard_saved_view import DashboardSavedView


class DashboardSavedViewDAO(BaseDAO[DashboardSavedView]):
    """Saved views are personal: every query here is scoped to one user."""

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
        dashboard_id: int, user_id: int, view_uuid: UUID
    ) -> DashboardSavedView | None:
        return (
            db.session.query(DashboardSavedView)
            .filter(
                DashboardSavedView.dashboard_id == dashboard_id,
                DashboardSavedView.user_id == user_id,
                DashboardSavedView.uuid == view_uuid,
            )
            .one_or_none()
        )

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
        return (
            db.session.query(func.count(DashboardSavedView.id))
            .filter(
                DashboardSavedView.dashboard_id == dashboard_id,
                DashboardSavedView.user_id == user_id,
            )
            .scalar()
        )

    @staticmethod
    def name_exists(
        dashboard_id: int,
        user_id: int,
        name: str,
        exclude_id: int | None = None,
    ) -> bool:
        """Whether the user has another view with this name, ignoring case."""
        query = db.session.query(DashboardSavedView.id).filter(
            DashboardSavedView.dashboard_id == dashboard_id,
            DashboardSavedView.user_id == user_id,
            func.lower(DashboardSavedView.name) == name.lower(),
        )
        if exclude_id is not None:
            query = query.filter(DashboardSavedView.id != exclude_id)
        return db.session.query(query.exists()).scalar()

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
        for view in query.all():
            view.is_default = False
