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
"""A user's saved view of a dashboard: named native filter selections."""

from __future__ import annotations

from typing import Any, TypedDict
from uuid import uuid4

from flask_appbuilder import Model
from sqlalchemy import (
    Column,
    ForeignKey,
    Integer,
    select,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import column_property
from sqlalchemy_utils import UUIDType

from superset.models.helpers import AuditMixinNullable, UUIDMixin
from superset.utils import json
from superset.utils.core import MediumText


class DashboardSavedViewState(TypedDict, total=False):
    """What a saved view stores.

    ``dataMask`` holds the native filter selections keyed by filter ID, in the
    shape the dashboard keeps in its data mask. ``filterNames`` records each
    filter's name when the view was saved, so a filter later removed from the
    dashboard can still be named when the view is applied.
    """

    dataMask: dict[str, dict[str, Any]]
    filterNames: dict[str, str]


class DashboardSavedViewDefault(Model):
    """One personal default pointer per user and dashboard.

    Deleting the selected saved view removes the preference, not another view.
    No ORM backrefs interfere with database cascades for user/dashboard deletion.
    """

    __tablename__ = "dashboard_saved_view_defaults"
    __table_args__ = (
        UniqueConstraint(
            "user_id", "dashboard_id", name="uq_saved_view_defaults_user_dashboard"
        ),
    )

    uuid = Column(UUIDType(binary=True), primary_key=True, default=uuid4)
    user_id = Column(
        Integer, ForeignKey("ab_user.id", ondelete="CASCADE"), nullable=False
    )
    dashboard_id = Column(
        Integer, ForeignKey("dashboards.id", ondelete="CASCADE"), nullable=False
    )
    saved_view_id = Column(
        Integer,
        ForeignKey("dashboard_saved_views.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )


class DashboardSavedView(  # pylint: disable=too-few-public-methods
    Model, AuditMixinNullable, UUIDMixin
):
    """Named native filter selections one user saved on one dashboard.

    A view only stores selections: charts still run with the viewer's own
    permissions and row level security when a view is applied. Views are
    removed with their dashboard or user (``ON DELETE CASCADE``) and are not
    part of dashboard export or import.
    """

    __tablename__ = "dashboard_saved_views"
    __table_args__ = (
        UniqueConstraint(
            "dashboard_id",
            "user_id",
            "name",
            name="uq_dashboard_saved_views_dashboard_user_name",
        ),
    )

    id = Column(Integer, primary_key=True)
    dashboard_id = Column(
        Integer,
        ForeignKey("dashboards.id", ondelete="CASCADE"),
        nullable=False,
    )
    # No relationship to the user on purpose: an ORM backref would try to null
    # this column when a user is deleted instead of letting the cascade run.
    user_id = Column(
        Integer,
        ForeignKey("ab_user.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    name = Column(String(250), nullable=False)
    # Preserve the public response contract without storing a flag on each view.
    is_default = column_property(
        select(DashboardSavedViewDefault.uuid)
        .where(
            DashboardSavedViewDefault.saved_view_id == id,
            DashboardSavedViewDefault.user_id == user_id,
            DashboardSavedViewDefault.dashboard_id == dashboard_id,
        )
        .correlate_except(DashboardSavedViewDefault)
        .exists()
    )
    json_state = Column(MediumText(), nullable=False)

    @property
    def state(self) -> DashboardSavedViewState:
        try:
            value = json.loads(self.json_state) if self.json_state else {}
        except json.JSONDecodeError:
            value = {}
        if not isinstance(value, dict):
            value = {}
        data_mask = value.get("dataMask")
        filter_names = value.get("filterNames")
        return {
            "dataMask": data_mask if isinstance(data_mask, dict) else {},
            "filterNames": filter_names if isinstance(filter_names, dict) else {},
        }

    @state.setter
    def state(self, value: DashboardSavedViewState) -> None:
        self.json_state = json.dumps(value)

    @property
    def data_mask(self) -> dict[str, dict[str, Any]]:
        return self.state["dataMask"]

    @property
    def filter_names(self) -> dict[str, str]:
        return self.state["filterNames"]
