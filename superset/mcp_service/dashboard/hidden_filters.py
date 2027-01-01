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

"""Helpers for native filters that are hidden from dashboard viewers.

A hidden filter (``hidden: true`` on its ``native_filter_configuration``
entry) keeps applying its value to every chart in scope, but only users who
can edit the dashboard see it in the filter bar. The flag is a presentation
control, not an access control: row-level security restricts data.

Every helper treats a stored ``hidden`` value as absent unless the
``HIDDEN_NATIVE_FILTERS`` feature flag is enabled.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import Any

from superset.dashboards.filter_scope import _is_divider

logger = logging.getLogger(__name__)

HIDDEN_NATIVE_FILTERS_FLAG = "HIDDEN_NATIVE_FILTERS"

HIDDEN_FILTER_DESCRIPTION = (
    "A hidden native filter is not shown to dashboard viewers but still "
    "applies its value to every chart in its scope; only users who can edit "
    "the dashboard see it. Hiding is not a security control (use row-level "
    "security to restrict data)."
)


def hidden_native_filters_enabled() -> bool:
    """Whether the HIDDEN_NATIVE_FILTERS feature flag is on."""
    from superset import is_feature_enabled

    return bool(is_feature_enabled(HIDDEN_NATIVE_FILTERS_FLAG))


def is_filter_hidden(conf: Any, *, enabled: bool | None = None) -> bool:
    """Whether a stored filter entry is hidden, honoring the feature flag.

    Dividers are never hidden. Only an explicit boolean ``True`` counts.
    """
    if not isinstance(conf, dict) or _is_divider(conf):
        return False
    if conf.get("hidden") is not True:
        return False
    return hidden_native_filters_enabled() if enabled is None else enabled


def user_can_edit_dashboard(dashboard: Any) -> bool:
    """Whether the current user is an editor of the dashboard.

    Admins count as editors and embedded guests never do. Any failure to
    resolve editorship counts as not an editor, so hidden filters stay hidden.
    """
    try:
        from superset import security_manager

        return bool(security_manager.is_editor(dashboard))
    except Exception:  # noqa: BLE001
        logger.warning("Could not resolve dashboard editorship", exc_info=True)
        return False


def viewer_hidden_filter_ids(dashboard: Any, configs: Iterable[Any]) -> set[str]:
    """IDs of filters the current user must not see or change.

    Empty when the feature flag is off, when no filter is hidden, or when the
    user can edit the dashboard.
    """
    if not hidden_native_filters_enabled():
        return set()
    hidden = {
        conf["id"]
        for conf in configs
        if is_filter_hidden(conf, enabled=True) and isinstance(conf.get("id"), str)
    }
    if not hidden or user_can_edit_dashboard(dashboard):
        return set()
    return hidden
