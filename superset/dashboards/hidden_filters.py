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

"""Server-side rules for native filters that are hidden from dashboard viewers.

A hidden filter (``hidden: true`` on its ``native_filter_configuration``
entry) keeps applying its saved value to every chart in scope, but only users
who can edit the dashboard see it or can change its value. Everyone else
always gets the dashboard's saved value: state carried by permalinks, shared
links and filter state for a hidden filter is ignored for them.

The flag is a presentation control, not an access control: the chart data API
can still be queried directly, and row-level security restricts data.

Every helper treats a stored ``hidden`` value as absent unless the
``HIDDEN_NATIVE_FILTERS`` feature flag is enabled.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import Any

from superset.utils import json

logger = logging.getLogger(__name__)

HIDDEN_NATIVE_FILTERS_FLAG = "HIDDEN_NATIVE_FILTERS"


def hidden_native_filters_enabled() -> bool:
    """Whether the HIDDEN_NATIVE_FILTERS feature flag is on."""
    from superset import is_feature_enabled

    return bool(is_feature_enabled(HIDDEN_NATIVE_FILTERS_FLAG))


def is_filter_hidden(conf: Any, *, enabled: bool | None = None) -> bool:
    """Whether a stored filter entry is hidden, honoring the feature flag.

    Dividers are never hidden. Only an explicit boolean ``True`` counts.
    """
    from superset.dashboards.filter_scope import _is_divider

    if not isinstance(conf, dict) or _is_divider(conf):
        return False
    if conf.get("hidden") is not True:
        return False
    return hidden_native_filters_enabled() if enabled is None else enabled


def user_can_edit_dashboard(dashboard: Any) -> bool:
    """Whether the current user can edit the dashboard in the UI.

    This is the rule behind the dashboard page's ``dash_edit_perm``: the user
    is an editor of the dashboard (an owner, or an Admin) AND holds the
    ``can_write`` permission on ``Dashboard``. Embedded guests and anonymous
    users are never editors. Any failure to resolve the rule counts as not an
    editor, so hidden filters stay hidden.
    """
    try:
        from flask import g

        from superset import security_manager

        user = getattr(g, "user", None)
        if user is None or getattr(user, "is_anonymous", False):
            return False
        if getattr(user, "is_guest_user", False) or security_manager.is_guest_user():
            return False
        return bool(
            security_manager.is_editor(dashboard)
            and security_manager.can_access("can_write", "Dashboard")
        )
    except Exception:  # noqa: BLE001
        logger.warning("Could not resolve dashboard editorship", exc_info=True)
        return False


def native_filter_configs(dashboard: Any) -> list[dict[str, Any]]:
    """The dashboard's native filter configuration entries, or ``[]``."""
    try:
        metadata = json.loads(getattr(dashboard, "json_metadata", None) or "{}")
    except (TypeError, ValueError):
        return []
    configs = metadata.get("native_filter_configuration") if metadata else None
    if not isinstance(configs, list):
        return []
    return [conf for conf in configs if isinstance(conf, dict)]


def hidden_filter_ids(configs: Iterable[Any]) -> set[str]:
    """IDs of the filters marked hidden, whoever is asking.

    Empty when the feature flag is off.
    """
    if not hidden_native_filters_enabled():
        return set()
    return {
        conf["id"]
        for conf in configs
        if is_filter_hidden(conf, enabled=True) and isinstance(conf.get("id"), str)
    }


def viewer_hidden_filter_ids(dashboard: Any, configs: Iterable[Any]) -> set[str]:
    """IDs of filters the current user must not see or change.

    Empty when the feature flag is off, when no filter is hidden, or when the
    user can edit the dashboard.
    """
    hidden = hidden_filter_ids(configs)
    if not hidden or user_can_edit_dashboard(dashboard):
        return set()
    return hidden


def viewer_hidden_ids_for_dashboard(dashboard: Any) -> set[str]:
    """``viewer_hidden_filter_ids`` for a dashboard's stored configuration.

    Cheap when the feature flag is off: the dashboard metadata is not parsed.
    """
    if not hidden_native_filters_enabled():
        return set()
    return viewer_hidden_filter_ids(dashboard, native_filter_configs(dashboard))


def _applies_value(conf: dict[str, Any]) -> bool:
    """Whether a filter's saved default data mask narrows charts.

    The filter bar counts a hidden filter the same way: its data mask carries a
    non-empty ``extraFormData``.
    """
    mask = conf.get("defaultDataMask")
    return isinstance(mask, dict) and bool(mask.get("extraFormData"))


def fixed_filter_count(dashboard: Any, configs: Iterable[Any]) -> int:
    """How many hidden filters apply a value the current user cannot change.

    Counts only hidden filters whose saved ``defaultDataMask`` has a non-empty
    ``extraFormData``, which is what the filter bar's "N filters applied by the
    owner" note counts once a dashboard has loaded. Filters that resolve their
    value at load time, such as "default to first item", are not known here and
    are not counted, and the count covers every tab rather than the tabs in
    view. The count is 0
    with the feature flag off and for users who can edit the dashboard, so it
    is the only thing a viewer learns about hidden filters.
    """
    config_list = list(configs)
    hidden = viewer_hidden_filter_ids(dashboard, config_list)
    if not hidden:
        return 0
    return sum(
        1 for conf in config_list if conf.get("id") in hidden and _applies_value(conf)
    )


def strip_hidden_from_data_mask(
    hidden_ids: set[str], data_mask: dict[str, Any]
) -> dict[str, Any]:
    """Copy of a data mask without the entries for ``hidden_ids``."""
    if not hidden_ids:
        return data_mask
    return {key: val for key, val in data_mask.items() if key not in hidden_ids}


def strip_viewer_hidden_from_permalink_value(
    dashboard: Any, value: dict[str, Any]
) -> dict[str, Any]:
    """Permalink value with viewer-hidden filters removed from its ``dataMask``.

    Returns ``value`` itself when nothing needs removing, otherwise a copy, so
    the stored value is never mutated.
    """
    state = value.get("state")
    mask = state.get("dataMask") if isinstance(state, dict) else None
    if not isinstance(mask, dict) or not mask:
        return value
    hidden = viewer_hidden_ids_for_dashboard(dashboard) & mask.keys()
    if not hidden:
        return value
    assert isinstance(state, dict)
    return {
        **value,
        "state": {**state, "dataMask": strip_hidden_from_data_mask(hidden, mask)},
    }


def strip_hidden_from_filter_state(hidden: set[str], value: str | None) -> str | None:
    """Filter state JSON with the ``hidden`` filter ids removed.

    ``value`` is the cached JSON string: a map keyed by native filter id, or a
    single filter's state carrying its ``id``. Anything else is returned as is.
    Pass ``viewer_hidden_ids_for_dashboard(dashboard)`` for the current user.
    """
    if not value or not hidden:
        return value
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return value
    if not isinstance(parsed, dict):
        return value
    if parsed.get("id") in hidden:
        return json.dumps({})
    if not hidden & parsed.keys():
        return value
    return json.dumps(strip_hidden_from_data_mask(hidden, parsed))
