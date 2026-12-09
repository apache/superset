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
"""Helpers shared by the saved dashboard view tools."""

from __future__ import annotations

from typing import Any, TYPE_CHECKING
from uuid import UUID

from superset.commands.dashboard.exceptions import (
    DashboardAccessDeniedError,
    DashboardNotFoundError,
)
from superset.commands.dashboard.saved_view.exceptions import (
    DashboardSavedViewDisabledError,
    DashboardSavedViewForbiddenError,
    DashboardSavedViewInvalidError,
    DashboardSavedViewNotFoundError,
)
from superset.commands.dashboard.saved_view.resolve import (
    ListDashboardSavedViewsCommand,
)
from superset.mcp_service.chart.chart_helpers import merge_extra_form_data
from superset.mcp_service.dashboard.schemas import DashboardViewInfo

if TYPE_CHECKING:
    from superset.models.dashboard import Dashboard
    from superset.models.dashboard_saved_view import DashboardSavedView

NO_TIME_RANGE = "No filter"

# Errors a saved view command can raise, as messages safe to return.
KNOWN_ERRORS: dict[type[Exception], str] = {
    DashboardSavedViewDisabledError: (
        "Saved dashboard views are not enabled on this Superset instance."
    ),
    DashboardSavedViewForbiddenError: (
        "Saved views belong to a signed-in user; guests and anonymous users "
        "cannot use them."
    ),
    DashboardNotFoundError: "Dashboard not found.",
    DashboardAccessDeniedError: "You do not have access to this dashboard.",
    DashboardSavedViewNotFoundError: "No such view on this dashboard.",
}


INVALID_REASONS: dict[str, str] = {
    "DashboardSavedViewNameExistsValidationError": (
        "You already have a view with this name on this dashboard."
    ),
    "DashboardSavedViewLimitValidationError": (
        "The view limit for this dashboard is reached; delete a view first."
    ),
    "DashboardSavedViewDataMaskValidationError": (
        "The filter selections cannot be saved as a view."
    ),
}


def known_error_message(exc: Exception) -> str | None:
    """Return a safe message for an expected command error, else None."""
    if isinstance(exc, DashboardSavedViewInvalidError):
        reasons = [
            INVALID_REASONS.get(name, "The view is invalid.")
            for name in exc.get_list_classnames()
        ]
        return " ".join(dict.fromkeys(reasons)) or "The view is invalid."
    for error_type, message in KNOWN_ERRORS.items():
        if isinstance(exc, error_type):
            return message
    return None


def _describe(mask: dict[str, Any]) -> str | None:
    filter_state = mask.get("filterState") or {}
    label = filter_state.get("label")
    if isinstance(label, str) and label and label != NO_TIME_RANGE:
        return label
    value = filter_state.get("value")
    values = value if isinstance(value, list) else [value]
    shown = [str(item) for item in values if item is not None and item != ""]
    if not shown or shown == [NO_TIME_RANGE]:
        return None
    return ", ".join(shown)


def summarize_selections(
    data_mask: dict[str, dict[str, Any]],
    configs: dict[str, dict[str, Any]],
    filter_names: dict[str, str],
) -> str:
    """Describe selections as 'Region: EMEA · Quarter: Q4'."""
    order = list(configs)

    def rank(filter_id: str) -> int:
        # The dashboard's filter order first, then filters it no longer has.
        return order.index(filter_id) if filter_id in order else len(order)

    parts = []
    for filter_id, mask in sorted(data_mask.items(), key=lambda item: rank(item[0])):
        if (value := _describe(mask)) is None:
            continue
        name = (configs.get(filter_id) or {}).get("name") or filter_names.get(
            filter_id, filter_id
        )
        parts.append(f"{name}: {value}")
    return " · ".join(parts) or "No filters selected"


def view_info(
    view: "DashboardSavedView", configs: dict[str, dict[str, Any]]
) -> DashboardViewInfo:
    return DashboardViewInfo(
        id=str(view.uuid),
        name=view.name,
        is_default=bool(view.is_default),
        filters=summarize_selections(view.data_mask, configs, view.filter_names),
    )


def find_view(
    dashboard_id: int | str, view_id: str | None, view_name: str | None
) -> tuple["Dashboard", "DashboardSavedView"]:
    """Return the dashboard and one of the user's views on it, by ID or name."""
    dashboard, views = ListDashboardSavedViewsCommand(dashboard_id).run()
    wanted_uuid: UUID | None = None
    if view_id:
        try:
            wanted_uuid = UUID(view_id)
        except ValueError as ex:
            raise DashboardSavedViewNotFoundError(view_id) from ex
    wanted_name = view_name.strip().casefold() if view_name else None
    for view in views:
        if wanted_uuid is not None and view.uuid == wanted_uuid:
            return dashboard, view
        if wanted_name and view.name.strip().casefold() == wanted_name:
            return dashboard, view
    raise DashboardSavedViewNotFoundError(view_id or view_name)


def chart_filters(
    dashboard: "Dashboard",
    data_mask: dict[str, dict[str, Any]],
    configs: dict[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Map native filter selections to each chart's extra_form_data.

    Follows the dashboard's filter scoping: a filter applies to the charts in
    its ``chartsInScope`` (all charts when it has none) minus those its scope
    excludes, and the selections of all filters on a chart are merged.
    """
    chart_ids = [slc.id for slc in dashboard.slices or []]
    applied: dict[str, dict[str, Any]] = {}
    for filter_id, mask in data_mask.items():
        extra = mask.get("extraFormData") or {}
        conf = configs.get(filter_id)
        if not extra or conf is None:
            continue
        in_scope = conf.get("chartsInScope")
        scope = in_scope if isinstance(in_scope, list) else chart_ids
        excluded = set((conf.get("scope") or {}).get("excluded") or [])
        for chart_id in scope:
            if chart_id in excluded or chart_id not in chart_ids:
                continue
            key = str(chart_id)
            applied[key] = merge_extra_form_data(applied.get(key), extra)
    return applied
