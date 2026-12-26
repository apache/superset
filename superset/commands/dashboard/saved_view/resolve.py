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
"""Apply a saved view to the dashboard as it is now.

A view keeps filter selections by filter ID. Before they are applied, each
one is checked against the dashboard's current native filters: selections of
removed filters are skipped, and select filter values that no longer exist in
the filter's column are dropped. Everything else is applied unchanged; a
value is never replaced by another one.
"""

from __future__ import annotations

import copy
import logging
from dataclasses import dataclass, field
from typing import Any, Literal, TYPE_CHECKING, TypedDict
from uuid import UUID

from flask import current_app

from superset.commands.base import BaseCommand
from superset.commands.dashboard.saved_view.base import (
    get_dashboard,
    get_view_owner_id,
    native_filter_configs,
    raise_if_disabled,
)
from superset.commands.dashboard.saved_view.exceptions import (
    DashboardSavedViewNotFoundError,
)
from superset.daos.dashboard_saved_view import DashboardSavedViewDAO
from superset.models.dashboard import Dashboard
from superset.models.dashboard_saved_view import DashboardSavedView
from superset.utils.core import apply_max_row_limit

if TYPE_CHECKING:
    from superset.connectors.sqla.models import SqlaTable

logger = logging.getLogger(__name__)

SELECT_FILTER_TYPE = "filter_select"
NO_TIME_RANGE = "No filter"
# Bound on the narrowed value searches one resolution may run when a column
# has more distinct values than a single page holds.
MAX_VALUE_SEARCHES = 10


class SkippedFilter(TypedDict):
    filter_id: str
    filter_name: str
    reason: Literal["filter_removed", "values_missing"]
    values: list[Any]


@dataclass
class ResolvedDashboardSavedView:
    view: DashboardSavedView
    data_mask: dict[str, dict[str, Any]]
    skipped: list[SkippedFilter] = field(default_factory=list)


class _ColumnValueChecker:  # pylint: disable=too-few-public-methods
    """Finds select filter values that are no longer in the filter's column.

    Uses the same cached, RLS-aware query
    that lists a select filter's options. Whenever the values cannot be read
    (no access to the dataset, an unknown column, a failed query) the
    selection is kept as saved: absence that cannot be proven is not
    reported.

    With ``refresh_missing`` a value missing from a cached list is looked up
    once more with a fresh query. Only an explicit apply asks for that: a
    value gone from the data never reaches the cache, so the background check
    of a default view would otherwise query the datasource on every load.
    """

    def __init__(self, refresh_missing: bool = False) -> None:
        self._searches = 0
        self._refresh_missing = refresh_missing

    def missing_values(self, conf: dict[str, Any], values: list[Any]) -> list[Any]:
        try:
            return self._missing_values(conf, values)
        except Exception:  # pylint: disable=broad-except
            logger.warning(
                "Could not check saved values of filter %s",
                conf.get("id"),
                exc_info=True,
            )
            return []

    @staticmethod
    def _column(conf: dict[str, Any]) -> tuple[SqlaTable, str] | None:
        """The dataset and column a select filter reads, if accessible."""
        # pylint: disable=import-outside-toplevel
        from superset.daos.dataset import DatasetDAO
        from superset.exceptions import SupersetSecurityException

        targets = [target for target in conf.get("targets") or [] if target]
        target = targets[0] if targets else {}
        column_name = (target.get("column") or {}).get("name")
        dataset_id = target.get("datasetId")
        if (
            not column_name
            or (target.get("datasourceType") or "table") != "table"
            or type(dataset_id) is not int
        ):
            return None
        dataset = DatasetDAO.find_by_id(dataset_id)
        if dataset is None:
            return None
        try:
            dataset.raise_for_access()
        except SupersetSecurityException:
            return None
        column = dataset.get_column(column_name)
        if column is None or not (
            column.is_string or column.is_numeric or column.is_boolean
        ):
            return None
        return dataset, column_name

    def _read_values(
        self,
        dataset: SqlaTable,
        column_name: str,
        limit: int,
        search: str | None,
        expected: list[Any],
    ) -> tuple[list[Any], bool]:
        """Read the options, refreshing cached absence once when allowed."""
        # pylint: disable=import-outside-toplevel
        from superset.datasource.api import as_json_values, get_cached_column_values
        from superset.time_range_limits.enforcement import column_values_window

        time_window = column_values_window(dataset)
        for force in (False, True):
            values, cache_hit = get_cached_column_values(
                dataset,
                column_name=column_name,
                limit=limit,
                denormalize_column=not dataset.normalize_columns,
                search=search,
                force=force,
                time_window=time_window,
            )
            found = as_json_values(values)
            complete = time_window is None and len(found) < limit
            if not (
                self._refresh_missing
                and cache_hit
                and complete
                and any(value not in found for value in expected)
            ):
                break
        return found, complete

    def _missing_values(self, conf: dict[str, Any], values: list[Any]) -> list[Any]:
        candidates = [
            value
            for value in values
            if value is None or isinstance(value, (str, int, float))
        ]
        if not candidates or (target := self._column(conf)) is None:
            return []
        dataset, column_name = target
        limit = apply_max_row_limit(current_app.config["FILTER_SELECT_ROW_LIMIT"])
        if limit <= 0:
            return []

        existing, complete = self._read_values(
            dataset, column_name, limit, None, candidates
        )
        missing: list[Any] = []
        for value in dict.fromkeys(candidates):
            if value in existing:
                continue
            if complete:
                missing.append(value)
                continue
            # The first page is truncated: search for the value itself.
            if not isinstance(value, str):
                continue
            term = value.strip()
            if not term or self._searches >= MAX_VALUE_SEARCHES:
                continue
            self._searches += 1
            found, found_complete = self._read_values(
                dataset, column_name, limit, term, [value]
            )
            if value not in found and found_complete:
                missing.append(value)
        return missing


def _has_value(mask: dict[str, Any]) -> bool:
    """Whether a saved selection holds a value, rather than an empty filter."""
    value = (mask.get("filterState") or {}).get("value")
    if isinstance(value, list):
        return bool(value)
    return value not in (None, "", NO_TIME_RANGE)


def _without_values(mask: dict[str, Any], missing: list[Any]) -> dict[str, Any]:
    """Return a copy of a select filter's mask without the missing values."""
    result = copy.deepcopy(mask)
    filter_state = result.get("filterState") or {}
    filter_state["value"] = [
        value for value in filter_state.get("value") or [] if value not in missing
    ]
    # The label lists the removed values too; the filter derives a new one.
    filter_state.pop("label", None)
    for extra_filter in (result.get("extraFormData") or {}).get("filters") or []:
        if isinstance(extra_filter, dict) and isinstance(extra_filter.get("val"), list):
            extra_filter["val"] = [
                value for value in extra_filter["val"] if value not in missing
            ]
    return result


def resolve_view(
    dashboard: Dashboard, view: DashboardSavedView, *, refresh_missing: bool = False
) -> ResolvedDashboardSavedView:
    """Return a view's selections as they apply to ``dashboard`` now.

    ``refresh_missing`` re-reads a column once when a saved value is missing
    from its cached values; pass it only for an explicit apply.
    """
    configs = native_filter_configs(dashboard)
    names = view.filter_names
    checker = _ColumnValueChecker(refresh_missing)
    data_mask: dict[str, dict[str, Any]] = {}
    skipped: list[SkippedFilter] = []
    for filter_id, mask in view.data_mask.items():
        conf = configs.get(filter_id)
        if conf is None:
            if not _has_value(mask):
                # The view only kept this filter empty; nothing is lost.
                continue
            skipped.append(
                {
                    "filter_id": filter_id,
                    "filter_name": names.get(filter_id) or filter_id,
                    "reason": "filter_removed",
                    "values": [],
                }
            )
            continue
        entry = {**mask, "id": filter_id}
        values = (mask.get("filterState") or {}).get("value")
        if (
            conf.get("filterType") == SELECT_FILTER_TYPE
            and (conf.get("controlValues") or {}).get("operatorType", "exact")
            == "exact"
            and isinstance(values, list)
            and values
        ):
            if missing := checker.missing_values(conf, values):
                skipped.append(
                    {
                        "filter_id": filter_id,
                        "filter_name": str(conf.get("name") or filter_id),
                        "reason": "values_missing",
                        "values": missing,
                    }
                )
                entry = _without_values(entry, missing)
                if not entry["filterState"]["value"]:
                    # Keep an explicit empty mask so neither the UI nor MCP
                    # substitutes the dashboard's default for the lost values.
                    entry = {
                        "id": filter_id,
                        "extraFormData": {},
                        "filterState": {"value": []},
                        "ownState": {},
                    }
        data_mask[filter_id] = entry
    return ResolvedDashboardSavedView(view=view, data_mask=data_mask, skipped=skipped)


class ResolveDashboardSavedViewCommand(BaseCommand):
    """Return a view's selections as they apply to the dashboard now.

    Pass ``view_uuid`` for a given view, or ``default=True`` for the user's
    default view; the latter returns None when the user has none. Set
    ``refresh_missing`` for an explicit apply (see ``resolve_view``).
    """

    def __init__(
        self,
        dashboard_id_or_slug: int | str,
        view_uuid: UUID | None = None,
        default: bool = False,
        refresh_missing: bool = False,
    ):
        self._dashboard_id_or_slug = dashboard_id_or_slug
        self._view_uuid = view_uuid
        self._default = default
        self._refresh_missing = refresh_missing
        self._dashboard: Dashboard | None = None
        self._view: DashboardSavedView | None = None

    def run(self) -> ResolvedDashboardSavedView | None:
        self.validate()
        if self._view is None or self._dashboard is None:
            return None
        return resolve_view(
            self._dashboard, self._view, refresh_missing=self._refresh_missing
        )

    def validate(self) -> None:
        raise_if_disabled()
        user_id = get_view_owner_id()
        self._dashboard = get_dashboard(self._dashboard_id_or_slug)
        if self._default:
            self._view = DashboardSavedViewDAO.find_default_for_user(
                self._dashboard.id, user_id
            )
            return
        if self._view_uuid is not None:
            self._view = DashboardSavedViewDAO.find_one_for_user(
                self._dashboard.id, user_id, self._view_uuid
            )
        if self._view is None:
            raise DashboardSavedViewNotFoundError(str(self._view_uuid))


class ListDashboardSavedViewsCommand(BaseCommand):
    """Return the dashboard and the current user's views on it."""

    def __init__(self, dashboard_id_or_slug: int | str):
        self._dashboard_id_or_slug = dashboard_id_or_slug
        self._dashboard: Dashboard | None = None
        self._user_id: int | None = None

    def run(self) -> tuple[Dashboard, list[DashboardSavedView]]:
        self.validate()
        assert self._dashboard
        assert self._user_id is not None
        return self._dashboard, DashboardSavedViewDAO.find_for_user(
            self._dashboard.id, self._user_id
        )

    def validate(self) -> None:
        raise_if_disabled()
        self._user_id = get_view_owner_id()
        self._dashboard = get_dashboard(self._dashboard_id_or_slug)
