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
from uuid import UUID

from superset.commands.base import BaseCommand
from superset.commands.dashboard.saved_view.base import (
    EVENT_DELETED,
    get_dashboard,
    get_view_owner_id,
    log_view_event,
    raise_if_disabled,
)
from superset.commands.dashboard.saved_view.exceptions import (
    DashboardSavedViewDeleteFailedError,
    DashboardSavedViewNotFoundError,
)
from superset.daos.dashboard_saved_view import DashboardSavedViewDAO
from superset.models.dashboard_saved_view import DashboardSavedView
from superset.utils.decorators import on_error, transaction


class DeleteDashboardSavedViewCommand(BaseCommand):
    def __init__(self, dashboard_id_or_slug: int | str, view_uuid: UUID):
        self._dashboard_id_or_slug = dashboard_id_or_slug
        self._view_uuid = view_uuid
        self._view: DashboardSavedView | None = None

    def run(self) -> None:
        dashboard_id, view_uuid = self._delete()
        log_view_event(EVENT_DELETED, dashboard_id, view_uuid)

    @transaction(
        on_error=partial(on_error, reraise=DashboardSavedViewDeleteFailedError)
    )
    def _delete(self) -> tuple[int, UUID | None]:
        self.validate()
        assert self._view
        # Read the IDs before the row is gone, for the event logged afterwards.
        ids = (self._view.dashboard_id, self._view.uuid)
        DashboardSavedViewDAO.delete([self._view])
        return ids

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
