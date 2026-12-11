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
"""Clear a user's dashboard default in one serialized transaction."""

from __future__ import annotations

from functools import partial
from uuid import UUID

from superset.commands.base import BaseCommand
from superset.commands.dashboard.saved_view.base import (
    EVENT_DEFAULT_SET,
    get_dashboard,
    get_view_owner_id,
    log_view_event,
    raise_if_disabled,
)
from superset.commands.dashboard.saved_view.exceptions import (
    DashboardSavedViewUpdateFailedError,
)
from superset.daos.dashboard_saved_view import DashboardSavedViewDAO
from superset.models.dashboard import Dashboard
from superset.utils.decorators import on_error, transaction


class ClearDashboardSavedViewDefaultCommand(BaseCommand):
    """Clear every personal default after acquiring the same lock as writers."""

    def __init__(self, dashboard_id_or_slug: int | str) -> None:
        """Target the dashboard whose calling-user preference is cleared."""
        self._dashboard_id_or_slug = dashboard_id_or_slug

    def run(self) -> Dashboard:
        """Commit the default change before emitting its events."""
        dashboard, cleared = self._clear()
        for view_uuid in cleared:
            log_view_event(EVENT_DEFAULT_SET, dashboard.id, view_uuid, is_default=False)
        return dashboard

    @transaction(
        on_error=partial(on_error, reraise=DashboardSavedViewUpdateFailedError)
    )
    def _clear(self) -> tuple[Dashboard, list[UUID | None]]:
        """Authorize and serialize the read and write as one operation."""
        raise_if_disabled()
        user_id = get_view_owner_id()
        dashboard = get_dashboard(self._dashboard_id_or_slug)
        DashboardSavedViewDAO.lock_user(user_id)
        view = DashboardSavedViewDAO.find_default_for_user(
            dashboard.id, user_id, for_update=True
        )
        cleared = [view.uuid] if view else []
        DashboardSavedViewDAO.clear_default(dashboard.id, user_id)
        return dashboard, cleared

    def validate(self) -> None:
        """Validation is performed inside the serialized operation."""
