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

import logging
from datetime import datetime
from typing import Dict, List

from flask_appbuilder.models.sqla.interface import SQLAInterface
from sqlalchemy import or_, select
from sqlalchemy.engine import Row
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Query

from superset.charts.filters import ChartFilter
from superset.commands.chart.exceptions import ChartNotFoundError
from superset.daos.base import BaseDAO, ColumnOperator, ColumnOperatorEnum
from superset.extensions import db
from superset.models.core import FavStar, FavStarClassName
from superset.models.slice import id_or_uuid_filter, Slice
from superset.utils.core import DatasourceType, get_user_id

logger = logging.getLogger(__name__)

# Custom filterable fields for charts
CHART_CUSTOM_FIELDS = {
    "datasource_id": ["eq", "ne", "in", "nin"],
    "viz_type": ["eq", "in", "like"],
    "datasource_name": ["eq", "in", "like"],
    "editor": ["eq", "in"],
}


class ChartDAO(BaseDAO[Slice]):
    base_filter = ChartFilter
    filterable_relationships = frozenset({"dashboards"})

    @classmethod
    def apply_column_operators(
        cls,
        query: Query,
        column_operators: list[ColumnOperator] | None = None,
    ) -> Query:
        """Scope dataset IDs to tables and handle editor relationship filters."""
        if not column_operators:
            return query

        remaining_operators: list[ColumnOperator] = []
        for c in column_operators:
            if not isinstance(c, ColumnOperator):
                c = ColumnOperator.model_validate(c)
            if c.col == "editor":
                from superset.subjects.models import chart_editors, Subject

                operator_enum = ColumnOperatorEnum(c.opr)
                subq = (
                    select(chart_editors.c.chart_id)
                    .join(
                        Subject.__table__,
                        Subject.__table__.c.id == chart_editors.c.subject_id,
                    )
                    .where(
                        Subject.__table__.c.type == 1,
                        operator_enum.apply(Subject.__table__.c.user_id, c.value),
                    )
                )
                query = query.filter(
                    Slice.id.in_(subq)  # type: ignore[attr-defined,unused-ignore]
                )
            elif c.col == "created_by_fk_or_editor":
                if c.opr != "eq":
                    raise ValueError(
                        f"created_by_fk_or_editor only supports 'eq'; got '{c.opr}'"
                    )
                from superset.subjects.models import chart_editors, Subject

                editor_subq = (
                    select(chart_editors.c.chart_id)
                    .join(
                        Subject.__table__,
                        Subject.__table__.c.id == chart_editors.c.subject_id,
                    )
                    .where(
                        Subject.__table__.c.type == 1,
                        Subject.__table__.c.user_id == c.value,
                    )
                )
                query = query.filter(
                    or_(
                        Slice.created_by_fk == c.value,  # type: ignore[attr-defined,unused-ignore]
                        Slice.id.in_(editor_subq),  # type: ignore[attr-defined,unused-ignore]
                    )
                )
            else:
                if c.col == "datasource_id":
                    query = query.filter(Slice.datasource_type == DatasourceType.TABLE)
                remaining_operators.append(c)

        if remaining_operators:
            query = super().apply_column_operators(query, remaining_operators)
        return query

    @classmethod
    def get_filterable_columns_and_operators(cls) -> Dict[str, List[str]]:
        filterable = super().get_filterable_columns_and_operators()
        # Add custom fields for charts
        filterable.update(CHART_CUSTOM_FIELDS)
        return filterable

    @staticmethod
    def get_by_id_or_uuid(id_or_uuid: str) -> Slice:
        query = db.session.query(Slice).filter(id_or_uuid_filter(id_or_uuid))
        # Apply chart base filters
        query = ChartFilter("id", SQLAInterface(Slice, db.session)).apply(query, None)
        chart = query.one_or_none()
        if not chart:
            raise ChartNotFoundError()
        return chart

    @staticmethod
    def get_accessible_dashboards(chart_ids: list[int]) -> dict[int, list[Row]]:
        """
        Return the dashboards that contain each chart and that the current user
        can access, ordered by dashboard id.

        One query covers all charts, and only the columns needed to link to a
        dashboard are read. Charts without an accessible dashboard have no entry.
        """
        from superset.dashboards.filters import DashboardAccessFilter
        from superset.models.dashboard import Dashboard, dashboard_slices

        if not chart_ids:
            return {}
        query = (
            db.session.query(
                dashboard_slices.c.slice_id,
                Dashboard.id,
                Dashboard.dashboard_title,
                Dashboard.slug,
            )
            .join(Dashboard, Dashboard.id == dashboard_slices.c.dashboard_id)
            .filter(dashboard_slices.c.slice_id.in_(chart_ids))
        )
        query = DashboardAccessFilter("id", SQLAInterface(Dashboard, db.session)).apply(
            query, None
        )
        dashboards: dict[int, list[Row]] = {}
        for row in query.order_by(Dashboard.id):
            dashboards.setdefault(row.slice_id, []).append(row)
        return dashboards

    @staticmethod
    def favorited_ids(charts: list[Slice]) -> list[FavStar]:
        ids = [chart.id for chart in charts]
        return [
            star.obj_id
            for star in db.session.query(FavStar.obj_id)
            .filter(
                FavStar.class_name == FavStarClassName.CHART,
                FavStar.obj_id.in_(ids),
                FavStar.user_id == get_user_id(),
            )
            .all()
        ]

    @staticmethod
    def add_favorite(chart: Slice) -> None:
        """
        Mark the chart as a favorite of the current user.

        The unique constraint on ``(user_id, class_name, obj_id)`` decides
        whether the chart is already a favorite, so concurrent requests cannot
        add a duplicate. The insert runs in a SAVEPOINT, so a duplicate only
        rolls back the savepoint and leaves the session usable.

        Without a user id there is nothing to attach the favorite to, and the
        constraint cannot catch duplicates (NULLs never collide), so nothing
        is stored.
        """
        if (user_id := get_user_id()) is None:
            return
        # Flush unrelated pending changes outside the SAVEPOINT so the
        # ``except IntegrityError`` below only sees this favorite's own insert.
        db.session.flush()
        try:
            with db.session.begin_nested():
                db.session.add(
                    FavStar(
                        class_name=FavStarClassName.CHART,
                        obj_id=chart.id,
                        user_id=user_id,
                        dttm=datetime.now(),
                    )
                )
        except IntegrityError:
            # Already a favorite.
            pass

    @staticmethod
    def remove_favorite(chart: Slice) -> None:
        # Delete every matching row instead of expecting exactly one, so
        # duplicate rows left from before the unique constraint cannot make
        # this raise.
        db.session.query(FavStar).filter(
            FavStar.class_name == FavStarClassName.CHART,
            FavStar.obj_id == chart.id,
            FavStar.user_id == get_user_id(),
        ).delete(synchronize_session="fetch")
