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
from uuid import UUID

from marshmallow import ValidationError

from superset.commands.base import BaseCommand
from superset.commands.dashboard.saved_view.base import (
    build_view_state,
    EVENT_DEFAULT_SET,
    EVENT_UPDATED,
    get_dashboard,
    get_view_owner_id,
    log_view_event,
    raise_if_disabled,
)
from superset.commands.dashboard.saved_view.exceptions import (
    DashboardSavedViewInvalidError,
    DashboardSavedViewNameExistsValidationError,
    DashboardSavedViewNotFoundError,
    DashboardSavedViewUpdateFailedError,
)
from superset.daos.dashboard_saved_view import DashboardSavedViewDAO
from superset.models.dashboard_saved_view import (
    DashboardSavedView,
    DashboardSavedViewState,
)
from superset.utils.decorators import on_error, transaction


class UpdateDashboardSavedViewCommand(BaseCommand):
    """Rename a view, replace its selections, or make it (or stop it being) the
    default. ``properties`` may hold any of ``name``, ``data_mask`` and
    ``is_default``; omitted ones are left as they are.
    """

    def __init__(
        self,
        dashboard_id_or_slug: int | str,
        view_uuid: UUID,
        properties: dict[str, Any],
    ):
        self._dashboard_id_or_slug = dashboard_id_or_slug
        self._view_uuid = view_uuid
        self._properties = properties
        self._view: DashboardSavedView | None = None
        self._state: DashboardSavedViewState | None = None

    def run(self) -> DashboardSavedView:
        view, default_changed = self._update()
        if "name" in self._properties or "data_mask" in self._properties:
            log_view_event(EVENT_UPDATED, view.dashboard_id, view.uuid)
        if default_changed:
            log_view_event(
                EVENT_DEFAULT_SET,
                view.dashboard_id,
                view.uuid,
                is_default=view.is_default,
            )
        return view

    @transaction(
        on_error=partial(on_error, reraise=DashboardSavedViewUpdateFailedError)
    )
    def _update(self) -> tuple[DashboardSavedView, bool]:
        self.validate()
        assert self._view
        view = self._view
        default_changed = False
        if "is_default" in self._properties:
            previous = DashboardSavedViewDAO.find_default_for_user(
                view.dashboard_id, view.user_id, for_update=True
            )
            was_default = previous is not None and previous.id == view.id
            default_changed = bool(self._properties["is_default"]) != was_default
        if "name" in self._properties:
            view.name = str(self._properties["name"]).strip()
        if self._state is not None:
            view.state = self._state
        if "is_default" in self._properties:
            is_default = bool(self._properties["is_default"])
            if is_default:
                DashboardSavedViewDAO.set_default(view)
            else:
                DashboardSavedViewDAO.clear_default(
                    view.dashboard_id, view.user_id, view_id=view.id
                )
        return DashboardSavedViewDAO.update(view), default_changed

    def validate(self) -> None:
        raise_if_disabled()
        user_id = get_view_owner_id()
        dashboard = get_dashboard(self._dashboard_id_or_slug)
        DashboardSavedViewDAO.lock_user(user_id)
        self._view = DashboardSavedViewDAO.find_one_for_user(
            dashboard.id, user_id, self._view_uuid, for_update=True
        )
        if not self._view:
            raise DashboardSavedViewNotFoundError(str(self._view_uuid))
        exceptions: list[ValidationError] = []
        if "name" in self._properties:
            name = str(self._properties["name"] or "").strip()
            if DashboardSavedViewDAO.name_exists(
                dashboard.id, user_id, name, exclude_id=self._view.id
            ):
                exceptions.append(DashboardSavedViewNameExistsValidationError())
        if "data_mask" in self._properties:
            try:
                self._state = build_view_state(dashboard, self._properties["data_mask"])
            except ValidationError as ex:
                exceptions.append(ex)
        if exceptions:
            raise DashboardSavedViewInvalidError(exceptions=exceptions)
