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
"""
Check saved chart ranges and filter defaults, and fit defaults on dashboard
copies. These checks run no data queries.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from operator import attrgetter
from typing import Any, cast, TYPE_CHECKING

from marshmallow import ValidationError

from superset.common.utils.time_range_utils import (
    get_dataset_now,
    get_dataset_parser_now,
    get_dataset_zone,
    get_since_until_from_time_range,
)
from superset.constants import NO_TIME_RANGE
from superset.extensions import feature_flag_manager
from superset.time_range_limits.adjustments import (
    APPLIED_RANGE,
    DEFAULT,
    FILTER_DEFAULT,
    TimeRangeAdjustment,
)
from superset.time_range_limits.enforcement import (
    chart_date_ranges,
    chart_ids_in_filter_scope,
    chart_range_label,
    dashboard_time_filter,
    DateRange,
    has_temporal_column,
    time_filter_value,
)
from superset.time_range_limits.policy import (
    checked_policy,
    copy_relative_time_range,
    date_range_failure,
    DateRangeFailure,
    editor_effective,
    editor_field_errors,
    FEATURE_FLAG,
    limits_shape_error,
    load_dataset_limits,
    load_global_limits,
    load_level,
    naive_bound,
    parse_time_range_limits,
    resolve_time_range_limits,
    ResolvedTimeRangeLimits,
    stored_limits,
    stricter_datasets,
    TimeRangeLimits,
    TimeRangeLimitsInvalidError,
    TimeRangeLimitsUnavailableError,
)
from superset.utils import json
from superset.utils.core import DatasourceType

if TYPE_CHECKING:
    from zoneinfo import ZoneInfo

    from superset.connectors.sqla.models import SqlaTable
    from superset.explorables.base import Explorable
    from superset.models.dashboard import Dashboard
    from superset.models.slice import Slice

logger = logging.getLogger(__name__)

DATASET_SAVE_CHECK_MAX_CHARTS = 50


@dataclass
class StoredLevels:
    """
    The stored global policy and the stored policy of each dataset by ID, loaded
    once per request with the limits GET's loaders.
    """

    global_limits: TimeRangeLimits | None
    datasets: dict[int, TimeRangeLimits | None] = field(default_factory=dict)

    @property
    def dataset_limits(self) -> list[TimeRangeLimits]:
        return [limits for limits in self.datasets.values() if limits is not None]


class ProposedPolicyError(Exception):
    """A proposed policy that isn't a policy: the limits PUT answers 400."""

    def __init__(self, status: int, messages: dict[str, list[str]]) -> None:
        super().__init__(messages)
        self.status = status
        self.messages = messages


def chart_datasets(charts: list[Slice]) -> list[SqlaTable]:
    """The datasets of ``charts``, each once, by ID."""
    from superset.connectors.sqla.models import SqlaTable

    tables = {
        datasource.id: datasource
        for chart in charts
        if isinstance(datasource := chart.datasource, SqlaTable)
    }
    return sorted(tables.values(), key=attrgetter("id"))


def load_stored_levels(datasets: list[SqlaTable]) -> StoredLevels:
    """
    The stored global policy and the stored policy of each of ``datasets``.
    Raises ``TimeRangeLimitsUnavailableError`` naming the first bad level, as the
    limits GET does.
    """
    global_limits = load_global_limits()
    return StoredLevels(
        global_limits, {table.id: load_dataset_limits(table) for table in datasets}
    )


def stored_dashboard_limits(dashboard: Dashboard) -> TimeRangeLimits | None:
    """The dashboard's stored policy, failing closed as the limits GET does."""
    return checked_policy(
        "dashboard",
        stored_limits(dashboard.json_metadata),
        lambda: load_level(dashboard.json_metadata, "Dashboard json_metadata"),
    )


def proposed_policy(
    args: dict[str, Any],
    stored_text: str | None,
    level: str,
    load_stored: Callable[[], TimeRangeLimits | None],
    global_limits: TimeRangeLimits | None,
) -> tuple[TimeRangeLimits | None, dict[str, str]]:
    """
    The policy of ``level`` to check: the request's ``policy`` (``None`` sets no
    limit), else the stored one from ``load_stored``, with its field errors. A
    given policy that isn't one raises ``ProposedPolicyError`` keyed
    ``policy.<path>``, as the limits PUT answers 400. A rule looser than the
    global one, or a zero window, comes back as a field error in the editors'
    words, by ``<rule>.<field>``: the limits PUT refuses those with 422. Only
    rules that differ from the level's stored policy in ``stored_text`` count.
    """
    if "policy" not in args:
        return load_stored(), {}
    try:
        policy = parse_time_range_limits(args["policy"])
    except TimeRangeLimitsInvalidError as ex:
        raise ProposedPolicyError(400, limits_shape_error("policy", ex)) from ex
    return policy, editor_field_errors(
        policy, stored_limits(stored_text), global_limits
    )


def editor_fields(
    policy: TimeRangeLimits | None,
    field_errors: dict[str, str],
    global_limits: TimeRangeLimits | None,
    level: str,
    datasets: Sequence[tuple[str, TimeRangeLimits]] | None = None,
) -> dict[str, Any]:
    """
    What a limits editor shows for a proposed ``policy``: its field errors, what
    it enforces with the global policy, and, for a dashboard, the dataset rules
    that are stricter or apply with it.
    """
    fields: dict[str, Any] = {
        "field_errors": field_errors,
        "effective": editor_effective(global_limits, policy, level),
    }
    if datasets is not None:
        fields["stricter_datasets"] = stricter_datasets(datasets, global_limits, policy)
    return fields


def unchecked_save_check() -> dict[str, list[dict[str, Any]]]:
    """The answer of a save check that checks no chart: every list empty."""
    return _empty()


def _chart_entry(chart: Slice) -> dict[str, Any]:
    return {"id": chart.id, "slice_name": chart.slice_name, "url": chart.url}


def _failure_fields(failure: DateRangeFailure) -> dict[str, Any]:
    return {
        "reason_code": failure.reason_code,
        "rule": failure.rule,
        "source": failure.source,
        "message": failure.message,
    }


def _resolve(
    value: str,
    now: datetime | None = None,
    zone: ZoneInfo | None = None,
) -> tuple[datetime | None, datetime | None] | None:
    try:
        since, until = get_since_until_from_time_range(time_range=value, now=now)
        return naive_bound(since, zone), naive_bound(until, zone)
    except (ValueError, OverflowError, ValidationError):
        return None


def _single_scoped_dataset(
    dashboard: Dashboard, native_filter: dict[str, Any]
) -> SqlaTable | None:
    """The one table dataset in the filter's scope, or ``None`` when mixed."""
    scoped = _scope_dataset_ids(dashboard, native_filter)
    if len(scoped) != 1:
        return None
    from superset.connectors.sqla.models import SqlaTable as Table

    dataset_id = next(iter(scoped))
    for chart in dashboard.slices:
        datasource = chart.datasource
        if (
            chart.datasource_id == dataset_id
            and chart.datasource_type == DatasourceType.TABLE
            and isinstance(datasource, Table)
        ):
            return datasource
    return None


def _chart_ranges(chart: Slice, dashboard: Dashboard | None) -> list[DateRange] | None:
    """The ranges of ``chart``, ``None`` when its query can't be built."""
    try:
        return chart_date_ranges(chart, dashboard=dashboard)
    except Exception:  # pylint: disable=broad-except
        logger.warning(
            "Time range limits could not be checked for chart %s",
            chart.id,
            exc_info=True,
        )
        return None


def _first_failure(
    ranges: list[DateRange],
    limits: ResolvedTimeRangeLimits,
    dashboard_id: int | None,
    covered: tuple[datetime | None, datetime | None] | None = None,
) -> tuple[DateRange, DateRangeFailure] | None:
    """
    The first range that breaks ``limits`` and its failure. A main range equal to
    ``covered`` is skipped. Raises ``ValueError`` on a range whose start is after
    its end.
    """
    for since, until, offset in ranges:
        if offset is None and covered is not None and (since, until) == covered:
            continue
        failure = date_range_failure(
            since, until, limits, time_offset=offset, dashboard_id=dashboard_id
        )
        if failure is not None:
            return (since, until, offset), failure
    return None


def _check_chart(
    chart: Slice,
    limits: ResolvedTimeRangeLimits,
    result: dict[str, list[dict[str, Any]]],
    dashboard: Dashboard | None = None,
) -> None:
    if (ranges := _chart_ranges(chart, dashboard)) is None:
        result["unchecked"].append(_chart_entry(chart))
        return
    time_filter = (
        dashboard_time_filter(dashboard, chart) if dashboard is not None else None
    )
    covered = (
        _resolve(
            time_filter.value,
            get_dataset_parser_now(chart.resolved_datasource),
            get_dataset_zone(chart.resolved_datasource),
        )
        if time_filter is not None
        else None
    )
    try:
        found = _first_failure(
            ranges,
            limits,
            dashboard.id if dashboard is not None else None,
            covered,
        )
    except ValueError:
        result["unchecked"].append(_chart_entry(chart))
        return
    if found is None:
        return
    (since, until, offset), failure = found
    result["charts"].append(
        {
            **_chart_entry(chart),
            "range": chart_range_label(
                chart,
                (since, until),
                get_dataset_now(chart.resolved_datasource),
            ),
            "time_offset": offset,
            **_failure_fields(failure),
        }
    )


def _sorted(result: dict[str, list[dict[str, Any]]]) -> dict[str, list[dict[str, Any]]]:
    def key(item: dict[str, Any]) -> tuple[str, Any]:
        name = item.get("slice_name", item.get("name"))
        return str(name or ""), item["id"]

    return {name: sorted(items, key=key) for name, items in result.items()}


def _time_range_filters(dashboard: Dashboard) -> list[dict[str, Any]]:
    try:
        metadata = json.loads(dashboard.json_metadata or "{}")
    except (TypeError, ValueError, RecursionError):
        return []
    filters = (
        metadata.get("native_filter_configuration")
        if isinstance(metadata, dict)
        else None
    )
    return [
        native_filter
        for native_filter in (filters if isinstance(filters, list) else [])
        if isinstance(native_filter, dict)
        and native_filter.get("filterType") == "filter_time"
    ]


def _scope_dataset_ids(dashboard: Dashboard, native_filter: dict[str, Any]) -> set[int]:
    """
    The datasets of the table charts in scope of ``native_filter``: the datasets
    whose limits judge its default, as in the dashboard's filter bar.
    """
    in_scope = chart_ids_in_filter_scope(dashboard, native_filter)
    return {
        chart.datasource_id
        for chart in dashboard.slices
        if chart.id in in_scope and chart.datasource_type == DatasourceType.TABLE
    }


def _filter_limits(
    dashboard: Dashboard,
    native_filter: dict[str, Any],
    levels: StoredLevels,
    dashboard_limits: TimeRangeLimits | None,
    now: datetime,
    zone: ZoneInfo | None = None,
) -> ResolvedTimeRangeLimits | None:
    """
    The limits a Time Range filter's default is judged against, in ``zone`` when
    ``now`` is read on the clock of the one dataset in its scope.
    """
    scoped = _scope_dataset_ids(dashboard, native_filter)
    return resolve_time_range_limits(
        [
            ("global", levels.global_limits),
            *(
                ("dataset", limits)
                for dataset_id, limits in sorted(levels.datasets.items())
                if dataset_id in scoped and limits is not None
            ),
            ("dashboard", dashboard_limits),
        ],
        now,
        zone,
    )


def _check_filters(
    dashboard: Dashboard,
    levels: StoredLevels,
    dashboard_limits: TimeRangeLimits | None,
    now: datetime,
    result: dict[str, list[dict[str, Any]]],
) -> None:
    for native_filter in _time_range_filters(dashboard):
        dataset = _single_scoped_dataset(dashboard, native_filter)
        clock = get_dataset_now(dataset) or now
        zone = get_dataset_zone(dataset)
        limits = _filter_limits(
            dashboard, native_filter, levels, dashboard_limits, clock, zone
        )
        if limits is None:
            continue
        entry = {"id": native_filter.get("id"), "name": native_filter.get("name")}
        value = time_filter_value("filter_time", native_filter.get("defaultDataMask"))
        if value is None:
            result["filters"].append(
                {
                    **entry,
                    "range": None,
                    "no_default": True,
                    "reason_code": None,
                    "rule": None,
                    "source": None,
                    "message": None,
                }
            )
            continue
        parser_now = get_dataset_parser_now(dataset)
        if (resolved := _resolve(value, parser_now, zone)) is None:
            continue
        try:
            failure = date_range_failure(*resolved, limits, dashboard_id=dashboard.id)
        except ValueError:
            continue
        if failure is not None:
            result["filters"].append(
                {
                    **entry,
                    "range": value,
                    "no_default": False,
                    **_failure_fields(failure),
                }
            )


def filter_default_errors(
    dashboard: Dashboard, native_filters: list[Any], now: datetime
) -> dict[str, list[str]]:
    """
    Errors of the Time Range filters in ``native_filters`` whose default the
    limits of ``dashboard`` refuse, keyed ``<filter id>.defaultDataMask``, as the
    filter settings refuse them: with a limit on, a Time Range filter needs a
    default within the limits. Each filter's limits are the stored global
    policy, the policies of the datasets of the charts in its scope and the
    dashboard's own. Empty when no limit applies. Raises
    ``TimeRangeLimitsUnavailableError`` when a level can't be read.
    """
    time_filters = [
        native_filter
        for native_filter in native_filters
        if isinstance(native_filter, dict)
        and native_filter.get("filterType") == "filter_time"
    ]
    if not time_filters:
        return {}
    levels = load_stored_levels(chart_datasets(list(dashboard.slices)))
    dashboard_limits = stored_dashboard_limits(dashboard)
    errors: dict[str, list[str]] = {}
    for native_filter in time_filters:
        dataset = _single_scoped_dataset(dashboard, native_filter)
        clock = get_dataset_now(dataset) or now
        zone = get_dataset_zone(dataset)
        limits = _filter_limits(
            dashboard, native_filter, levels, dashboard_limits, clock, zone
        )
        if limits is None:
            continue
        value = time_filter_value("filter_time", native_filter.get("defaultDataMask"))
        parser_now = get_dataset_parser_now(dataset)
        if (
            resolved := (
                (None, None) if value is None else _resolve(value, parser_now, zone)
            )
        ) is None:
            continue
        try:
            failure = date_range_failure(*resolved, limits, filter_preview=True)
        except ValueError:
            continue
        if failure is not None:
            errors[f"{native_filter.get('id')}.defaultDataMask"] = [failure.message]
    return errors


def _empty() -> dict[str, list[dict[str, Any]]]:
    return {"charts": [], "filters": [], "unlimited": [], "unchecked": []}


def _copy_time_filter_mask(mask: Any, value: str) -> dict[str, Any]:
    """Synchronize a copied Time Range filter's query and visible state."""
    mask = mask if isinstance(mask, dict) else {}
    state = mask.get("filterState")
    extra = mask.get("extraFormData")
    state = dict(state) if isinstance(state, dict) else {}
    for key in ("validateStatus", "validateMessage", "limitInvalid"):
        state.pop(key, None)
    if "label" in state:
        state["label"] = value
    return {
        **mask,
        "filterState": {**state, "value": value},
        "extraFormData": {
            **(extra if isinstance(extra, dict) else {}),
            "time_range": value,
        },
    }


def _valid_copy_default(
    resolved: tuple[datetime | None, datetime | None] | None,
    limits: ResolvedTimeRangeLimits,
) -> bool:
    """Check a resolved default is positive and passes the copy's limits."""
    return (
        resolved is not None
        and resolved[0] is not None
        and resolved[1] is not None
        and resolved[0] < resolved[1]
        and date_range_failure(*resolved, limits) is None
    )


def _fit_copy_default(
    value: str | None,
    limits: ResolvedTimeRangeLimits,
    levels: Sequence[tuple[str, TimeRangeLimits | None]],
    now: datetime,
) -> str | None:
    """
    Keep a default that fits, fixed or relative; replace one that doesn't with
    a checked rolling range, which reads the same whenever it is fitted. A
    fixed period is never clipped into another fixed window: that window would
    move with the clock between the question and the answer. ``None`` when no
    rolling range fits.
    """
    resolved = _resolve(value) if value is not None else None
    if _valid_copy_default(resolved, limits):
        return value
    candidate = copy_relative_time_range(limits, levels, now)
    if candidate is not None and _valid_copy_default(_resolve(candidate), limits):
        return candidate
    return None


def _applied_range(mask: Any) -> str | None:
    """The range a saved Time Range filter mask sends to charts, if any."""
    extra = mask.get("extraFormData") if isinstance(mask, dict) else None
    value = extra.get("time_range") if isinstance(extra, dict) else None
    if not isinstance(value, str) or not value or value == NO_TIME_RANGE:
        return None
    return value


@dataclass(frozen=True)
class _FilterChangeContext:
    """What identifies a dashboard's filter changes across attempts."""

    dashboard: Dashboard
    dashboard_key: str
    filter_keys: dict[str, str]


def _filter_changes(
    context: _FilterChangeContext,
    native_filter: dict[str, Any],
    original: str | None,
    applied: str | None,
    value: str,
) -> list[TimeRangeAdjustment]:
    """
    The changes fitting a filter to ``value`` makes: its default, when that
    changes, and the range its saved state applies, when that changes and
    differed from the default.
    """
    dashboard = context.dashboard
    filter_id = str(native_filter.get("id"))
    migrated = context.filter_keys.get(filter_id)
    return [
        TimeRangeAdjustment(
            FILTER_DEFAULT,
            dashboard.dashboard_title or "",
            native_filter.get("name") or filter_id,
            field,
            old,
            value,
            dashboard_key=context.dashboard_key,
            filter_id=filter_id,
            filter_key=f"migrated:{migrated}" if migrated else f"native:{filter_id}",
        )
        for field, old in ((DEFAULT, original), (APPLIED_RANGE, applied))
        if old != value and (field == DEFAULT or old != original)
    ]


def _dashboard_key(dashboard: Dashboard, dashboard_key: str | None) -> str:
    if dashboard_key is not None:
        return dashboard_key
    return str(dashboard.uuid) if dashboard.uuid else ""


def fit_copy_filter_defaults(  # pylint: disable=too-many-arguments
    dashboard: Dashboard,
    now: datetime,
    changes: list[TimeRangeAdjustment] | None = None,
    dashboard_key: str | None = None,
    filter_keys: dict[str, str] | None = None,
) -> dict[str, list[str]]:
    """
    Fit a copy's native Time Range defaults without changing its source. Each
    default whose value changes, and each saved applied range the fitted mask
    replaces, is added to ``changes``, identified by ``dashboard_key`` (the
    dashboard's UUID unless given) and the filter's id, or its entry in
    ``filter_keys`` when the import generated that id.
    """
    if not feature_flag_manager.is_feature_enabled(FEATURE_FLAG):
        return {}
    metadata = dashboard.params_dict
    configuration = metadata.get("native_filter_configuration")
    if not isinstance(configuration, list):
        return {}
    filters = [
        item
        for item in configuration
        if isinstance(item, dict) and item.get("filterType") == "filter_time"
    ]
    if not filters:
        return {}
    stored = load_stored_levels(chart_datasets(list(dashboard.slices)))
    levels = [
        ("global", stored.global_limits),
        *(("dataset", policy) for policy in stored.dataset_limits),
        ("dashboard", stored_dashboard_limits(dashboard)),
    ]
    limits = resolve_time_range_limits(levels, now)
    if limits is None:
        return {}
    context = _FilterChangeContext(
        dashboard, _dashboard_key(dashboard, dashboard_key), filter_keys or {}
    )
    errors: dict[str, list[str]] = {}
    for native_filter in filters:
        mask = native_filter.get("defaultDataMask")
        original = time_filter_value("filter_time", mask)
        applied = _applied_range(mask)
        value = _fit_copy_default(original, limits, levels, now)
        if value is None:
            field = (
                f"native_filter_configuration.{native_filter.get('id')}.defaultDataMask"
            )
            failure = date_range_failure(None, None, limits, filter_preview=True)
            if failure is None:
                raise TimeRangeLimitsUnavailableError(source="dashboard", field=field)
            errors[f"json_metadata.{field}"] = [failure.message]
            continue
        if changes is not None:
            changes.extend(
                _filter_changes(context, native_filter, original, applied, value)
            )
        native_filter["defaultDataMask"] = _copy_time_filter_mask(mask, value)
    if not errors:
        dashboard.json_metadata = json.dumps(metadata)
    return errors


def dashboard_save_check(
    dashboard: Dashboard,
    levels: StoredLevels,
    proposed: TimeRangeLimits | None,
    now: datetime,
    charts: list[Slice] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """
    The charts of ``dashboard`` (or only ``charts``, when given) and its Time
    Range filter defaults that the ``proposed`` dashboard policy would refuse,
    with the stored global and dataset ``levels``, judged as the query check
    judges them at ``now``, or on the clock of a chart's dataset when it has a
    timezone.

    A chart in scope of a time range filter with a default isn't listed for the
    range that default gives it: the filter's own line covers it. A chart whose
    dataset has no temporal column, or whose semantic view has no temporal
    dimension, is in ``unlimited`` when a limit applies, and one whose query
    can't be built is in ``unchecked``.
    """
    result = _empty()
    if charts is None:
        charts = list(dashboard.slices)
    limited = (
        levels.global_limits is not None
        or proposed is not None
        or bool(levels.dataset_limits)
    )
    for chart in charts:
        if (datasource := chart.resolved_datasource) is None:
            result["unchecked"].append(_chart_entry(chart))
            continue
        try:
            temporal = has_temporal_column(cast("Explorable", datasource))
        except Exception:  # pylint: disable=broad-except
            logger.warning(
                "Time range limits could not be checked for chart %s",
                chart.id,
                exc_info=True,
            )
            result["unchecked"].append(_chart_entry(chart))
            continue
        if not temporal:
            if limited:
                result["unlimited"].append(_chart_entry(chart))
            continue
        dataset_limits = (
            levels.datasets.get(datasource.id)
            if chart.datasource_type == DatasourceType.TABLE
            else None
        )
        limits = resolve_time_range_limits(
            [
                ("global", levels.global_limits),
                ("dataset", dataset_limits),
                ("dashboard", proposed),
            ],
            get_dataset_now(datasource) or now,
            get_dataset_zone(datasource),
        )
        if limits is not None:
            _check_chart(chart, limits, result, dashboard)

    _check_filters(dashboard, levels, proposed, now, result)
    return _sorted(result)


def dataset_charts(dataset: SqlaTable, limit: int) -> list[Slice]:
    """
    The first ``limit`` charts on ``dataset`` the user may list, as the chart list
    shows them, by ID.
    """
    from flask_appbuilder.models.sqla.interface import SQLAInterface

    from superset import db
    from superset.daos.chart import ChartDAO
    from superset.models.slice import Slice

    query = db.session.query(Slice).filter_by(
        datasource_id=dataset.id, datasource_type="table"
    )
    query = ChartDAO.base_filter(  # pylint: disable=not-callable
        ChartDAO.id_column_name, SQLAInterface(Slice, db.session)
    ).apply(query, None)
    return query.order_by(Slice.id).limit(limit).all()


def dataset_save_check(
    dataset: SqlaTable,
    levels: StoredLevels,
    proposed: TimeRangeLimits | None,
    now: datetime,
) -> dict[str, Any]:
    """
    The charts on ``dataset`` the user may list that the ``proposed`` dataset
    policy would refuse, with the stored global level, judged as the query check
    judges them at ``now``, or on the dataset's clock when it has a timezone,
    outside any dashboard. Only the first
    ``DATASET_SAVE_CHECK_MAX_CHARTS`` charts are checked; ``truncated`` says the dataset
    has more. A dataset with no temporal column has nothing to check.
    """
    result = _empty()
    if not has_temporal_column(dataset):
        return {**result, "truncated": False}
    limits = resolve_time_range_limits(
        [("global", levels.global_limits), ("dataset", proposed)],
        get_dataset_now(dataset) or now,
        get_dataset_zone(dataset),
    )
    if limits is None:
        return {**result, "truncated": False}
    charts = dataset_charts(dataset, DATASET_SAVE_CHECK_MAX_CHARTS + 1)
    for chart in charts[:DATASET_SAVE_CHECK_MAX_CHARTS]:
        _check_chart(chart, limits, result)
    return {**_sorted(result), "truncated": len(charts) > DATASET_SAVE_CHECK_MAX_CHARTS}
