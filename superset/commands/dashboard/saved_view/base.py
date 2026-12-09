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
"""Shared helpers for the dashboard saved view commands."""

from __future__ import annotations

import logging
from typing import Any

from flask import current_app, g
from flask_babel import gettext as _

from superset import is_feature_enabled, security_manager
from superset.commands.dashboard.saved_view.exceptions import (
    DashboardSavedViewDataMaskValidationError,
    DashboardSavedViewDisabledError,
    DashboardSavedViewForbiddenError,
)
from superset.daos.dashboard import DashboardDAO
from superset.extensions import event_logger
from superset.models.dashboard import Dashboard
from superset.models.dashboard_saved_view import DashboardSavedViewState
from superset.utils import json
from superset.utils.core import get_user_id

logger = logging.getLogger(__name__)

FEATURE_FLAG = "DASHBOARD_SAVED_VIEWS"
NATIVE_FILTER_TYPE = "NATIVE_FILTER"
# The data mask entry keys a saved view keeps for a native filter.
DATA_MASK_KEYS = ("extraFormData", "filterState", "ownState")
# Upper bound on the serialized selections of one view.
MAX_STATE_BYTES = 512 * 1024

# Event names. Payloads carry IDs only, never filter values.
EVENT_SAVED = "dashboard_view_saved"
EVENT_UPDATED = "dashboard_view_updated"
EVENT_APPLIED = "dashboard_view_applied"
EVENT_DEFAULT_SET = "dashboard_view_default_set"
EVENT_DELETED = "dashboard_view_deleted"
EVENT_PARTIAL_APPLY = "dashboard_view_partial_apply"


def raise_if_disabled() -> None:
    if not is_feature_enabled(FEATURE_FLAG):
        raise DashboardSavedViewDisabledError()


def get_view_owner_id() -> int:
    """Return the current user's ID, or raise when they cannot own a view.

    Views belong to a stored user, so embedded guest-token users and anonymous
    visitors (including the Public role) are refused.
    """
    user = getattr(g, "user", None)
    if (
        user is None
        or getattr(user, "is_anonymous", False)
        or security_manager.is_guest_user(user)
    ):
        raise DashboardSavedViewForbiddenError()
    user_id = get_user_id()
    if user_id is None:
        raise DashboardSavedViewForbiddenError()
    return user_id


def get_dashboard(id_or_slug: int | str) -> Dashboard:
    """Return the dashboard if the current user can view it.

    Raises ``DashboardNotFoundError`` or ``DashboardAccessDeniedError``.
    """
    return DashboardDAO.get_by_id_or_slug(str(id_or_slug))


def max_views_per_user() -> int:
    return int(current_app.config["DASHBOARD_SAVED_VIEWS_MAX_PER_USER"])


def native_filter_configs(dashboard: Dashboard) -> dict[str, dict[str, Any]]:
    """The dashboard's native filters by ID, skipping dividers and customizations."""
    try:
        metadata = json.loads(dashboard.json_metadata or "{}")
    except json.JSONDecodeError:
        return {}
    configs = metadata.get("native_filter_configuration") if metadata else None
    if not isinstance(configs, list):
        return {}
    return {
        conf["id"]: conf
        for conf in configs
        if isinstance(conf, dict)
        and isinstance(conf.get("id"), str)
        and (conf.get("type") or NATIVE_FILTER_TYPE) == NATIVE_FILTER_TYPE
    }


def build_view_state(dashboard: Dashboard, data_mask: Any) -> DashboardSavedViewState:
    """Keep only the dashboard's native filter selections from a data mask.

    Cross filters, chart customizations and unknown filter IDs are dropped, as
    are keys other than the data mask's own. Each kept filter's current name is
    recorded so it can still be named if it is later removed.
    """
    if not isinstance(data_mask, dict):
        raise DashboardSavedViewDataMaskValidationError(
            _("The data mask must be an object keyed by filter ID.")
        )
    configs = native_filter_configs(dashboard)
    kept: dict[str, dict[str, Any]] = {}
    names: dict[str, str] = {}
    for filter_id, mask in data_mask.items():
        if filter_id not in configs or not isinstance(mask, dict):
            continue
        entry: dict[str, Any] = {"id": filter_id}
        for key in DATA_MASK_KEYS:
            if isinstance(mask.get(key), dict):
                entry[key] = mask[key]
        kept[filter_id] = entry
        names[filter_id] = str(configs[filter_id].get("name") or filter_id)
    state: DashboardSavedViewState = {"dataMask": kept, "filterNames": names}
    if len(json.dumps(state).encode("utf-8")) > MAX_STATE_BYTES:
        raise DashboardSavedViewDataMaskValidationError(
            _("The filter selections are too large to save as a view.")
        )
    return state


def log_view_event(
    action: str, dashboard_id: int, view_uuid: Any, **payload: Any
) -> None:
    """Log a saved view event with IDs only; filter values are never logged.

    Call it after the command's transaction: the event logger commits.
    """
    try:
        event_logger.log_with_context(
            action=action,
            dashboard_id=dashboard_id,
            view_id=str(view_uuid),
            log_to_statsd=False,
            include_request_data=False,
            **payload,
        )
    except Exception:  # pylint: disable=broad-except
        logger.warning("Could not log saved view event %s", action, exc_info=True)
