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

from functools import partial
from typing import Any

from marshmallow import ValidationError

from superset.commands.base import BaseCommand
from superset.commands.dashboard.saved_view.base import (
    build_view_state,
    EVENT_DEFAULT_SET,
    EVENT_SAVED,
    get_dashboard,
    get_view_owner_id,
    log_view_event,
    max_views_per_user,
    raise_if_disabled,
)
from superset.commands.dashboard.saved_view.exceptions import (
    DashboardSavedViewCreateFailedError,
    DashboardSavedViewInvalidError,
    DashboardSavedViewLimitValidationError,
    DashboardSavedViewNameExistsValidationError,
)
from superset.daos.dashboard_saved_view import DashboardSavedViewDAO
from superset.models.dashboard import Dashboard
from superset.models.dashboard_saved_view import (
    DashboardSavedView,
    DashboardSavedViewState,
)
from superset.utils.decorators import on_error, transaction


class CreateDashboardSavedViewCommand(BaseCommand):
    """Save the current user's native filter selections as a named view.

    ``properties`` holds ``name``, ``data_mask`` and optionally
    ``is_default``. Making the view the default unsets the user's previous
    default on the dashboard.
    """

    def __init__(self, dashboard_id_or_slug: int | str, properties: dict[str, Any]):
        self._dashboard_id_or_slug = dashboard_id_or_slug
        self._properties = properties
        self._dashboard: Dashboard | None = None
        self._user_id: int | None = None
        self._state: DashboardSavedViewState | None = None

    def run(self) -> DashboardSavedView:
        view = self._create()
        log_view_event(EVENT_SAVED, view.dashboard_id, view.uuid)
        if view.is_default:
            log_view_event(
                EVENT_DEFAULT_SET, view.dashboard_id, view.uuid, is_default=True
            )
        return view

    @transaction(
        on_error=partial(on_error, reraise=DashboardSavedViewCreateFailedError)
    )
    def _create(self) -> DashboardSavedView:
        self.validate()
        assert self._dashboard
        assert self._user_id is not None
        assert self._state is not None
        is_default = bool(self._properties.get("is_default", False))
        if is_default:
            DashboardSavedViewDAO.clear_default(self._dashboard.id, self._user_id)
        view = DashboardSavedViewDAO.create(
            attributes={
                "dashboard_id": self._dashboard.id,
                "user_id": self._user_id,
                "name": str(self._properties["name"]).strip(),
                "is_default": is_default,
            }
        )
        view.state = self._state
        return view

    def validate(self) -> None:
        raise_if_disabled()
        self._user_id = get_view_owner_id()
        self._dashboard = get_dashboard(self._dashboard_id_or_slug)
        DashboardSavedViewDAO.lock_user(self._user_id)
        dashboard_id = self._dashboard.id
        exceptions: list[ValidationError] = []
        name = str(self._properties.get("name") or "").strip()
        if DashboardSavedViewDAO.name_exists(dashboard_id, self._user_id, name):
            exceptions.append(DashboardSavedViewNameExistsValidationError())
        limit = max_views_per_user()
        if DashboardSavedViewDAO.count_for_user(dashboard_id, self._user_id) >= limit:
            exceptions.append(DashboardSavedViewLimitValidationError(limit))
        try:
            self._state = build_view_state(
                self._dashboard, self._properties.get("data_mask")
            )
        except ValidationError as ex:
            exceptions.append(ex)
        if exceptions:
            raise DashboardSavedViewInvalidError(exceptions=exceptions)
