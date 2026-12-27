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

import dataclasses
import logging
import operator
import os
import re
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial
from operator import attrgetter
from typing import Any, TYPE_CHECKING

from dateutil.relativedelta import relativedelta
from flask import current_app
from flask_babel import gettext as _, ngettext
from marshmallow import ValidationError

from superset.constants import NO_TIME_RANGE
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import (
    QueryObjectValidationError,
    SupersetErrorException,
    SupersetSecurityException,
)
from superset.extensions import db, feature_flag_manager, security_manager
from superset.utils import json
from superset.utils.dates import (
    instant_key,
    local_wall_time,
    normalize_time_bound,
    repeated_bound_offsets,
    shift_elapsed,
)

if TYPE_CHECKING:
    from zoneinfo import ZoneInfo

    from superset.connectors.sqla.models import SqlaTable
    from superset.explorables.base import Explorable
    from superset.models.dashboard import Dashboard

logger = logging.getLogger(__name__)

FEATURE_FLAG = "TIME_RANGE_LIMITS"
TIME_RANGE_LIMITS_KEY = "time_range_limits"

RULES = ("max_span", "max_look_back", "max_look_forward")
_KEYS = frozenset({"schema_version", *RULES})
_MAX_QUANTITY = 9999
# Superset's two legacy fractional grains, mapped as its migration 32646df09c64 does.
_ALIASES = {"PT0.5H": "PT30M", "P0.25Y": "P3M"}
_QUARTER = "P3M"
_GRAIN = re.compile(r"P([1-9][0-9]*)([DWMY])|PT([1-9][0-9]*)([HMS])")
_DAY_UNITS = {"D": "day", "W": "week", "M": "month", "Y": "year"}
_SUB_DAY_UNITS = {"H": "hour", "M": "minute", "S": "second"}
_SLACK = timedelta(seconds=1)
# How far a value list window moves at a time when a rule is in units under a
# day, so lists stay cacheable and an async query converges on one cache key.
VALUE_LIST_STEP = timedelta(minutes=5)
_SECONDS_PER_DAY = 86400
_UNIT_MEASURE = {
    "second": ("seconds", 1),
    "minute": ("seconds", 60),
    "hour": ("seconds", 3600),
    "day": ("days", 1),
    "week": ("days", 7),
    "month": ("months", 1),
    "year": ("months", 12),
}
_OFFSETS: dict[str, Callable[[int], relativedelta | timedelta]] = {
    "day": lambda n: relativedelta(days=n),
    "week": lambda n: relativedelta(weeks=n),
    "month": lambda n: relativedelta(months=n),
    "quarter": lambda n: relativedelta(months=3 * n),
    "year": lambda n: relativedelta(years=n),
    "hour": lambda n: timedelta(hours=n),
    "minute": lambda n: timedelta(minutes=n),
    "second": lambda n: timedelta(seconds=n),
}
_UNIT_NAMES: dict[str, Callable[[int], str]] = {
    "day": lambda n: ngettext("%(num)s day", "%(num)s days", n),
    "week": lambda n: ngettext("%(num)s week", "%(num)s weeks", n),
    "month": lambda n: ngettext("%(num)s month", "%(num)s months", n),
    "quarter": lambda n: ngettext("%(num)s quarter", "%(num)s quarters", n),
    "year": lambda n: ngettext("%(num)s year", "%(num)s years", n),
    "hour": lambda n: ngettext("%(num)s hour", "%(num)s hours", n),
    "minute": lambda n: ngettext("%(num)s minute", "%(num)s minutes", n),
    "second": lambda n: ngettext("%(num)s second", "%(num)s seconds", n),
}


class TimeRangeLimitsInvalidError(ValueError):
    """
    A time range limits policy, or the JSON holding it, is not valid.

    ``field`` is the path of the bad field (e.g. ``"max_span.quantity"``), or
    ``None`` when the whole object is wrong.
    """

    def __init__(self, message: str, field: str | None = None) -> None:
        super().__init__(message)
        self.field = field


class UnparsableFilterRangeError(QueryObjectValidationError):
    """A time filter's range can't be parsed (e.g. its start is after its end)."""


class TimeRangeLimitError(SupersetErrorException):
    """A query's time range breaks the time range limits that apply to it."""

    status = 400

    def __init__(self, reason_code: str, message: str, extra: dict[str, Any]) -> None:
        super().__init__(
            SupersetError(
                message=message,
                error_type=SupersetErrorType.TIME_RANGE_LIMIT_ERROR,
                level=ErrorLevel.ERROR,
                extra={"reason_code": reason_code, **extra},
            )
        )
        from superset.time_range_limits.telemetry import record_rejection

        record_rejection(self.error)


class TimeRangeLimitsUnavailableError(SupersetErrorException):
    """
    The time range limits that apply to a request can't be loaded, so it fails.

    ``source``, ``field``, ``value`` and ``dataset_id`` name the bad level and
    field; each one that is set is added to ``extra``.
    """

    status = 503

    def __init__(
        self,
        *,
        source: str | None = None,
        field: str | None = None,
        value: Any = None,
        dataset_id: int | None = None,
    ) -> None:
        super().__init__(
            unavailable_error(
                source=source, field=field, value=value, dataset_id=dataset_id
            )
        )
        from superset.time_range_limits.telemetry import record_rejection

        record_rejection(self.error)


def unavailable_error(
    *,
    source: str | None = None,
    field: str | None = None,
    value: Any = None,
    dataset_id: int | None = None,
) -> SupersetError:
    """The error of ``TimeRangeLimitsUnavailableError``, built without counting
    a rejection."""
    details = {
        "source": source,
        "field": field,
        "value": value,
        "dataset_id": dataset_id,
    }
    return SupersetError(
        message=_("Time range limits could not be verified. Retry the request."),
        error_type=SupersetErrorType.TIME_RANGE_LIMIT_ERROR,
        level=ErrorLevel.ERROR,
        extra={
            "reason_code": "POLICY_UNAVAILABLE",
            **{key: item for key, item in details.items() if item is not None},
        },
    )


def without_stored_value(
    error: SupersetError,
    keep_for_level_editor: bool = False,
    dashboard: Dashboard | None = None,
) -> SupersetError:
    """
    ``error`` without the stored ``value`` a ``POLICY_UNAVAILABLE`` error names.
    With ``keep_for_level_editor``, an editor of the level named in
    ``extra.source`` keeps it: an admin for ``global``, an editor of
    ``dashboard`` for ``dashboard`` and of the dataset ``extra.dataset_id`` for
    ``dataset``.
    """
    if not error.extra or "value" not in error.extra:
        return error
    if keep_for_level_editor and _edits_level(error.extra, dashboard):
        return error
    return dataclasses.replace(
        error, extra={key: item for key, item in error.extra.items() if key != "value"}
    )


def _edits_level(extra: dict[str, Any], dashboard: Dashboard | None) -> bool:
    from superset.connectors.sqla.models import SqlaTable

    source = extra.get("source")
    if source == "global":
        return security_manager.is_admin()
    editable: Any = None
    if source == "dashboard":
        editable = dashboard
    elif source == "dataset" and extra.get("dataset_id") is not None:
        editable = db.session.get(SqlaTable, extra["dataset_id"])
    if editable is None:
        return False
    try:
        security_manager.raise_for_editorship(editable)
    except SupersetSecurityException:
        return False
    return True


def with_unit_repair_details(
    error: SupersetError, dashboard: Dashboard
) -> SupersetError:
    """
    ``error`` with what the dashboard's editor needs to show its rules when the
    dashboard policy fails only on a unit that is no longer available: the
    global policy with its labels, the stored dashboard policy and the time
    grains. Only an editor of the dashboard gets them; ``error`` is returned as
    is otherwise.
    """
    extra = error.extra or {}
    field = extra.get("field")
    if (
        extra.get("source") != "dashboard"
        or not isinstance(field, str)
        or not field.endswith(".time_grain")
        or not _edits_level(extra, dashboard)
    ):
        return error
    try:
        global_limits = load_global()
        dashboard_limits = parse_time_range_limits(
            stored_limits(dashboard.json_metadata), check_units=False
        )
    except TimeRangeLimitsInvalidError:
        return error
    return dataclasses.replace(
        error,
        extra={
            **extra,
            "global": policy_as_dict(global_limits),
            "global_value_labels": value_labels(global_limits),
            "dashboard": policy_as_dict(dashboard_limits),
            "eligible_time_grains": eligible_time_grain_options(),
            "allowed_time_grains": allowed_time_grains(global_limits),
            "time_grain_labels": time_grain_labels(),
        },
    )


@dataclass(frozen=True)
class Rule:
    """One rule of a policy: ``quantity`` times the duration of ``time_grain``."""

    quantity: int
    time_grain: str


@dataclass(frozen=True)
class TimeRangeLimits:
    """The rules one level (global, dataset or dashboard) sets."""

    max_span: Rule | None = None
    max_look_back: Rule | None = None
    max_look_forward: Rule | None = None


@dataclass(frozen=True)
class Constraint:
    """A rule together with the level that set it."""

    source: str
    quantity: int
    time_grain: str

    @property
    def length(self) -> tuple[int, str]:
        if (length := _grain_length(self.time_grain)) is None:
            raise TimeRangeLimitsInvalidError(
                f"Time grain {self.time_grain} has no length"
            )
        return length

    @property
    def sub_day(self) -> bool:
        return _UNIT_MEASURE[self.length[1]][0] == "seconds"

    def shift(
        self, value: datetime, sign: int, zone: ZoneInfo | None = None
    ) -> datetime | None:
        count, unit = self.length
        return _shift(value, sign * count * self.quantity, unit, zone)

    def key(self, value: datetime, zone: ZoneInfo | None) -> timedelta:
        """
        A key to compare bounds by under this rule: instants for a rule under a
        day, the calendar and wall clock for a day or longer.
        """
        return instant_key(value, zone if self.sub_day else None)

    def as_dict(self) -> dict[str, Any]:
        return {
            "quantity": self.quantity,
            "time_grain": self.time_grain,
        }


@dataclass(frozen=True)
class Bound:
    """A look-back or look-forward bound and the constraint that set it."""

    value: datetime
    limit: Constraint

    @property
    def slack(self) -> timedelta:
        return _SLACK if self.limit.sub_day else timedelta(0)


@dataclass(frozen=True)
class ResolvedTimeRangeLimits:
    """
    Limits resolved against one ``now``.

    ``max_span`` holds the span constraint of every level that sets one, in level
    order (global, dataset, dashboard). ``earliest_start`` is the strictest
    look-back bound and ``latest_end`` the strictest (exclusive) look-forward bound.
    ``validate_date_range`` checks a query against these limits.

    ``zone`` is the dataset's timezone, when it has one: the bounds are naive wall
    time in it. A rule in units under a day counts elapsed time in that zone, so
    an hour is an hour when the clocks change. A rule of a day or longer counts
    calendar days, which last 23 or 25 hours then.
    """

    max_span: tuple[Constraint, ...] = ()
    earliest_start: Bound | None = None
    latest_end: Bound | None = None
    zone: ZoneInfo | None = None


def _grain_length(grain: str) -> tuple[int, str] | None:
    """The length of a time grain as a count and a unit, or ``None`` if it has none."""
    match = _GRAIN.fullmatch(_ALIASES.get(grain, grain))
    if match is None:
        return None
    if match[1]:
        return int(match[1]), _DAY_UNITS[match[2]]
    return int(match[3]), _SUB_DAY_UNITS[match[4]]


def _is_quarter(grain: str) -> bool:
    return _ALIASES.get(grain, grain) == _QUARTER


def _shift(
    value: datetime, amount: int, unit: str, zone: ZoneInfo | None = None
) -> datetime | None:
    """
    ``value`` moved by ``amount`` units, or ``None`` outside the calendar. A unit
    under a day is elapsed time in ``zone``, when given.
    """
    try:
        offset = _OFFSETS[unit](amount)
        if zone is not None and isinstance(offset, timedelta):
            return shift_elapsed(value, offset, zone)
        return value + offset
    except (ValueError, OverflowError):
        return None


def _registry_time_grain_labels() -> dict[Any, Any]:
    from superset.db_engine_specs.base import builtin_time_grains

    return {**builtin_time_grains, **current_app.config["TIME_GRAIN_ADDONS"]}


def time_grain_labels() -> dict[str, str]:
    """Every grain the registry knows, as ``{value: label}``, eligible or not."""
    return {
        str(grain): str(label)
        for grain, label in _registry_time_grain_labels().items()
        if grain is not None
    }


def get_eligible_time_grains() -> list[tuple[str, str]]:
    """
    The time grains a rule may use, as ``(value, label)``, in the order of the Time
    Grain dropdown.

    That is every builtin grain plus every addon that some engine has an expression
    for, minus the denylist, keeping only grains with a length (whole positive
    simple durations and Superset's two legacy aliases).
    """
    from superset.db_engine_specs.base import BaseEngineSpec, builtin_time_grains

    config = current_app.config
    enabled = {
        grain
        for expressions in config["TIME_GRAIN_ADDON_EXPRESSIONS"].values()
        for grain in expressions
    }
    denylist = set(config["TIME_GRAIN_DENYLIST"])
    labels = _registry_time_grain_labels()
    grains = [
        (grain, label)
        for grain, label in labels.items()
        if grain is not None
        and (grain in builtin_time_grains or grain in enabled)
        and grain not in denylist
        and _grain_length(grain) is not None
    ]
    grains.sort(
        key=lambda item: tuple(
            BaseEngineSpec._sort_time_grains(item, index)  # pylint: disable=protected-access
            for index in range(4)
        )
    )
    return [(str(grain), str(label)) for grain, label in grains]


def eligible_time_grain_options() -> list[dict[str, str]]:
    """``get_eligible_time_grains()`` as the API returns it."""
    return [
        {"value": value, "label": label} for value, label in get_eligible_time_grains()
    ]


def _invalid(field: str, message: str) -> TimeRangeLimitsInvalidError:
    return TimeRangeLimitsInvalidError(f"{field}: {message}", field=field)


def parse_rule(name: str, value: Any, eligible: set[str] | None) -> Rule | None:
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) != {"quantity", "time_grain"}:
        raise _invalid(
            name, _("must be null or an object with exactly quantity and time_grain")
        )

    quantity = value["quantity"]
    low = 1 if name == "max_span" else 0
    if type(quantity) is not int or not low <= quantity <= _MAX_QUANTITY:
        raise _invalid(
            f"{name}.quantity",
            _(
                "must be a whole number from %(low)s to %(high)s",
                low=low,
                high=_MAX_QUANTITY,
            ),
        )

    grain = value["time_grain"]
    if not isinstance(grain, str) or (eligible is not None and grain not in eligible):
        raise _invalid(
            f"{name}.time_grain",
            _(
                "Time grain %(value)s is not available. Select a supported unit.",
                value=grain,
            ),
        )
    return Rule(quantity, grain)


def parse_time_range_limits(
    raw: Any,
    *,
    check_units: bool = True,
    unchanged: dict[str, Any] | None = None,
) -> TimeRangeLimits | None:
    """
    Validate a policy and return it, or ``None`` when it sets no limit.

    Raises ``TimeRangeLimitsInvalidError`` on anything that is not a valid policy,
    including a time grain that is not in ``get_eligible_time_grains()`` now.
    ``check_units=False`` skips that unit check, and a rule equal to its rule in
    ``unchanged`` (the raw stored policy) skips it too, so a unit removed after
    the save doesn't block unrelated edits.
    """
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise TimeRangeLimitsInvalidError(_("Time range limits must be an object"))
    if missing := [
        f"{name}.{key}"
        for name in RULES
        if isinstance(raw.get(name), dict)
        for key in ("quantity", "time_grain")
        if key not in raw[name]
    ] + sorted(_KEYS - set(raw)):
        raise TimeRangeLimitsInvalidError(
            _("Missing time range limits key(s): %(keys)s", keys=", ".join(missing)),
            field=missing[0],
        )
    if unknown := sorted(map(str, set(raw) - _KEYS)):
        raise TimeRangeLimitsInvalidError(
            _("Unknown time range limits key(s): %(keys)s", keys=", ".join(unknown)),
            field=unknown[0],
        )
    version = raw["schema_version"]
    if type(version) is not int or version != 1:
        raise _invalid("schema_version", _("must be 1"))

    eligible = (
        {value for value, _label in get_eligible_time_grains()} if check_units else None
    )
    limits = TimeRangeLimits(
        *(
            parse_rule(
                name,
                raw[name],
                None
                if unchanged is not None and raw[name] == unchanged.get(name)
                else eligible,
            )
            for name in RULES
        )
    )
    return limits if limits != TimeRangeLimits() else None


def parse_written_policy(
    raw: Any, unchanged: dict[str, Any] | None = None
) -> TimeRangeLimits | None:
    """
    ``parse_time_range_limits`` for a policy a write carries. With the feature flag
    off only the shape is checked, not the units, and ``None`` is returned: a valid
    policy is stored as written. ``unchanged`` is passed on to
    ``parse_time_range_limits``.
    """
    if not feature_flag_manager.is_feature_enabled(FEATURE_FLAG):
        parse_time_range_limits(raw, check_units=False)
        return None
    return parse_time_range_limits(raw, unchanged=unchanged)


def validate_extra_time_range_limits(
    extra: str | dict[str, Any] | None,
) -> TimeRangeLimits | None:
    """
    Read the ``time_range_limits`` policy of a dataset ``extra`` a write carries,
    if it has one. Returns ``None`` with the feature flag off, checking nothing.

    Text that is not a JSON object is left alone, as ``extra`` is not validated
    elsewhere, unless it mentions ``time_range_limits``: the query side fails
    closed on that. Raises ``TimeRangeLimitsInvalidError`` on a bad policy.
    """
    if not feature_flag_manager.is_feature_enabled(FEATURE_FLAG):
        return None
    if isinstance(extra, str):
        return load_level(extra, "Dataset extra")
    if isinstance(extra, dict) and TIME_RANGE_LIMITS_KEY in extra:
        return parse_time_range_limits(extra[TIME_RANGE_LIMITS_KEY])
    return None


def load_level(
    raw: str | None, source: str, unchanged: dict[str, Any] | None = None
) -> TimeRangeLimits | None:
    """
    Read the policy from a JSON text column.

    Text that isn't a JSON object sets no limit, unless it mentions
    ``time_range_limits``: then someone tried to set limits, and it raises.
    ``unchanged`` is passed on to ``parse_time_range_limits``.
    """
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except (TypeError, ValueError, RecursionError) as ex:
        if TIME_RANGE_LIMITS_KEY in raw:
            raise TimeRangeLimitsInvalidError(f"{source} is not valid JSON") from ex
        return None
    if not isinstance(data, dict):
        if TIME_RANGE_LIMITS_KEY in raw:
            raise TimeRangeLimitsInvalidError(f"{source} is not a JSON object")
        return None
    return parse_time_range_limits(data.get(TIME_RANGE_LIMITS_KEY), unchanged=unchanged)


def load_global() -> TimeRangeLimits | None:
    limits = parse_time_range_limits(current_app.config["TIME_RANGE_LIMITS_GLOBAL"])
    if (
        limits is not None
        and limits.max_look_back is not None
        and limits.max_look_forward is not None
        and limits.max_look_back.quantity == 0
        and limits.max_look_forward.quantity == 0
    ):
        raise TimeRangeLimitsInvalidError(
            _(
                "TIME_RANGE_LIMITS_GLOBAL: max_look_back and max_look_forward "
                "can't both be 0"
            )
        )
    return limits


def stored_limits(text: str | None) -> dict[str, Any] | None:
    """
    The raw ``time_range_limits`` object of a stored JSON text column, or
    ``None``. Never validated: a stored unit may have been denylisted since.
    """
    if not text:
        return None
    try:
        data = json.loads(text)
    except (TypeError, ValueError, RecursionError):
        return None
    value = data.get(TIME_RANGE_LIMITS_KEY) if isinstance(data, dict) else None
    return value if isinstance(value, dict) else None


def limits_errors(prefix: str, errors: dict[str, list[str]]) -> dict[str, list[str]]:
    """Errors of ``check_stricter_than_global``, keyed by ``prefix.<path>``."""
    return {f"{prefix}.{path}": messages for path, messages in errors.items()}


def limits_shape_error(
    prefix: str, ex: TimeRangeLimitsInvalidError
) -> dict[str, list[str]]:
    """A ``parse_time_range_limits`` error, keyed by the path of the bad field."""
    return {f"{prefix}.{ex.field}" if ex.field is not None else prefix: [str(ex)]}


def _changed(policy: TimeRangeLimits, stored: dict[str, Any] | None, rule: str) -> bool:
    value = getattr(policy, rule)
    return stored is None or stored.get(rule) != (
        dataclasses.asdict(value) if value is not None else None
    )


# Shortest and longest number of days in 0..11 consecutive months, over any start
# date; a run of years counts 365 days each for the shortest and 366 for the longest.
_MIN_DAYS = (0, 28, 59, 89, 120, 150, 181, 212, 242, 273, 303, 334)
_MAX_DAYS = (0, 31, 62, 92, 123, 153, 184, 215, 245, 276, 306, 337)


def _min_days(months: int) -> int:
    years, rest = divmod(months, 12)
    return 365 * years + _MIN_DAYS[rest]


def _max_days(months: int) -> int:
    years, rest = divmod(months, 12)
    return 366 * years + _MAX_DAYS[rest]


def _measure(rule: Rule) -> tuple[str, int] | None:
    """A rule's length in seconds, days or months, or ``None`` if it has none."""
    if (length := _grain_length(rule.time_grain)) is None:
        return None
    count, unit = length
    kind, size = _UNIT_MEASURE[unit]
    return kind, count * rule.quantity * size


def _grain_sub_day(grain: str) -> bool:
    """Whether a time grain is shorter than a day; ``False`` if it has no length."""
    length = _grain_length(grain)
    return length is not None and _UNIT_MEASURE[length[1]][0] == "seconds"


def never_longer(value: Rule, limit: Rule) -> bool:
    """
    Whether ``value`` is never longer than ``limit``, whatever the calendar.

    A sub-day ``value`` under a day-or-longer ``limit`` compares against the
    limit's shortest length in days. That also holds for look-back and
    look-forward, which anchor the two at ``now`` and at midnight: the
    day-based boundary is always at least the limit's shortest number of
    days away from ``now``. A day-or-longer ``value``
    under a sub-day ``limit`` never compares.
    """
    return _compare_lengths(value, limit, operator.le)


def always_shorter(value: Rule, limit: Rule) -> bool:
    """
    Whether ``value`` is shorter than ``limit``, whatever the calendar: the
    strict form of ``never_longer``, so the two can never tie.
    """
    return _compare_lengths(value, limit, operator.lt)


def _compare_lengths(
    value: Rule, limit: Rule, compare: Callable[[float, float], bool]
) -> bool:
    value_measure, limit_measure = _measure(value), _measure(limit)
    if value_measure is None or limit_measure is None:
        return False
    value_kind, value_amount = value_measure
    limit_kind, limit_amount = limit_measure
    if value_kind == limit_kind:
        return compare(value_amount, limit_amount)
    if limit_kind == "seconds":
        return False
    shortest = _min_days(limit_amount) if limit_kind == "months" else limit_amount
    if value_kind == "seconds":
        return compare(value_amount, shortest * _SECONDS_PER_DAY)
    longest = _max_days(value_amount) if value_kind == "months" else value_amount
    return compare(longest, shortest)


def _override_field(value: Rule, limit: Rule) -> str | None:
    """
    The field of ``value`` that makes it looser than ``limit``: ``"time_grain"``
    for a day-or-longer value under a sub-day limit, else ``"quantity"``;
    ``None`` when it isn't looser.
    """
    if never_longer(value, limit):
        return None
    if _grain_sub_day(limit.time_grain) and not _grain_sub_day(value.time_grain):
        return "time_grain"
    return "quantity"


def _looser_message(rule: str, level: str, limit: str) -> str:
    if level == "dashboard":
        if rule == "max_span":
            return _("Dashboard maximum span must be %(limit)s or less.", limit=limit)
        if rule == "max_look_back":
            return _(
                "Dashboard maximum look-back must be %(limit)s or less.", limit=limit
            )
        return _(
            "Dashboard maximum look-forward must be %(limit)s or less.", limit=limit
        )
    if rule == "max_span":
        return _("Dataset maximum span must be %(limit)s or less.", limit=limit)
    if rule == "max_look_back":
        return _("Dataset maximum look-back must be %(limit)s or less.", limit=limit)
    return _("Dataset maximum look-forward must be %(limit)s or less.", limit=limit)


def _is_zero(*rules: Rule | None) -> bool:
    return any(rule is not None and rule.quantity == 0 for rule in rules)


def _zero_window_message() -> str:
    return _("Look-back and look-forward can't both be 0: no time range would fit.")


def _looser_rules(
    policy: TimeRangeLimits, changed: Sequence[str], limits: TimeRangeLimits
) -> tuple[list[tuple[str, str, Rule]], bool]:
    """
    The ``changed`` rules of ``policy`` looser than ``limits``, as ``(rule,
    field, limit)`` in rule order, and whether a changed look-back or
    look-forward leaves both at zero.
    """
    looser = []
    for rule in changed:
        value, limit = getattr(policy, rule), getattr(limits, rule)
        if value is not None and limit is not None:
            if (field := _override_field(value, limit)) is not None:
                looser.append((rule, field, limit))
    zero_window = (
        any(rule != "max_span" for rule in changed)
        and _is_zero(limits.max_look_back, policy.max_look_back)
        and _is_zero(limits.max_look_forward, policy.max_look_forward)
    )
    return looser, zero_window


def check_stricter_than_global(
    policy: TimeRangeLimits | None, stored: dict[str, Any] | None, level: str
) -> dict[str, list[str]]:
    """
    Check that a dashboard or dataset policy only tightens the global one.

    Returns messages by field path within the policy (e.g. ``"max_span.quantity"``),
    empty when the policy is fine. Only rules that differ from ``stored`` (the raw
    stored policy) are checked, so a value a later global change made looser
    doesn't block unrelated edits. ``level`` is ``"dashboard"`` or ``"dataset"``.
    Returns ``{}`` when the feature flag is off. Raises
    ``TimeRangeLimitsUnavailableError`` when the global policy is invalid and a rule
    changed.
    """
    if not feature_flag_manager.is_feature_enabled(FEATURE_FLAG) or policy is None:
        return {}
    if not (changed := [rule for rule in RULES if _changed(policy, stored, rule)]):
        return {}
    try:
        global_limits = load_global() or TimeRangeLimits()
    except TimeRangeLimitsInvalidError as ex:
        from superset.time_range_limits.telemetry import known_field

        raise TimeRangeLimitsUnavailableError(
            source="global", field=known_field(ex.field)
        ) from ex

    looser, zero_window = _looser_rules(policy, changed, global_limits)
    errors: dict[str, list[str]] = {}
    for rule, field, limit in looser:
        message = _looser_message(
            rule,
            level,
            _describe_limit(Constraint("global", limit.quantity, limit.time_grain)),
        )
        if field == "time_grain":
            hint = _("Use a unit shorter than a day.")
            message = f"{message} {hint}"
        errors[f"{rule}.{field}"] = [message]
    if zero_window:
        errors.setdefault("max_look_forward.quantity", []).append(
            _zero_window_message()
        )
    return errors


def describe_rule_value(rule: str, value: Rule) -> str:
    """
    A rule in the editors' words: "1 year" for a span, "2 years ago" for a
    look-back, "1 week from now" for a look-forward, "Today" or "Now" for a
    zero look-back or look-forward.
    """
    duration = _describe_limit(Constraint("global", value.quantity, value.time_grain))
    if rule == "max_span":
        return duration
    if value.quantity == 0:
        return _("Now") if _grain_sub_day(value.time_grain) else _("Today")
    if rule == "max_look_back":
        return _("%(duration)s ago", duration=duration)
    return _("%(duration)s from now", duration=duration)


def _editor_looser_message(rule: str, limit: Rule) -> str:
    value = describe_rule_value(rule, limit)
    if rule == "max_span":
        return _("Can't be longer than the admin limit (%(limit)s)", limit=value)
    if rule == "max_look_back":
        return _("Can't be earlier than the admin limit (%(limit)s)", limit=value)
    return _("Can't be later than the admin limit (%(limit)s)", limit=value)


def editor_field_errors(
    policy: TimeRangeLimits | None,
    stored: dict[str, Any] | None,
    global_limits: TimeRangeLimits | None,
) -> dict[str, str]:
    """
    ``check_stricter_than_global`` in the editors' words, one message per field
    path (e.g. ``"max_span.quantity"``): a rule looser than the global one, and
    a zero look-back with a zero look-forward. Only rules that differ from
    ``stored`` (the raw stored policy) are checked, as on a save.
    """
    if policy is None:
        return {}
    changed = [rule for rule in RULES if _changed(policy, stored, rule)]
    looser, zero_window = _looser_rules(
        policy, changed, global_limits or TimeRangeLimits()
    )
    errors = {
        f"{rule}.{field}": _editor_looser_message(rule, limit)
        for rule, field, limit in looser
    }
    if zero_window:
        errors.setdefault("max_look_forward.quantity", _zero_window_message())
    return errors


def stricter_errors(
    policy: TimeRangeLimits | None,
    level: str,
    find_stored: Callable[[], dict[str, Any] | None],
) -> dict[str, list[str]]:
    """
    ``check_stricter_than_global`` errors of a policy whose stored value is only
    looked up on errors: a stored value can only remove errors. ``find_stored``
    returns the raw stored policy, or ``None`` when there is no stored row.
    """
    if errors := check_stricter_than_global(policy, None, level):
        if (stored := find_stored()) is not None:
            errors = check_stricter_than_global(policy, stored, level)
    return errors


def _fit_dashboard_rules(
    raw: dict[str, Any] | None,
    stored: dict[str, Any] | None,
    fit_changed: bool,
) -> dict[str, Any] | None:
    """
    Replace the dashboard rules looser than the global one by the global rule:
    only rules equal to ``stored``, or every rule when ``fit_changed``.
    """
    if (policy := parse_written_policy(raw)) is None:
        return raw
    global_limits = load_global_limits() or TimeRangeLimits()
    replacements = {
        rule: dataclasses.asdict(limit)
        for rule in RULES
        if (value := getattr(policy, rule)) is not None
        and (limit := getattr(global_limits, rule)) is not None
        and (fit_changed or not _changed(policy, stored, rule))
        and _override_field(value, limit) is not None
    }
    return {**(raw or {}), **replacements} if replacements else raw


def clamp_inherited_copy_limits(
    raw: dict[str, Any] | None, stored: dict[str, Any] | None
) -> dict[str, Any] | None:
    """Replace unchanged stale dashboard rules, validating any replacements."""
    clamped = _fit_dashboard_rules(raw, stored, fit_changed=False)
    if clamped is raw:
        return raw
    if errors := check_stricter_than_global(
        parse_written_policy(clamped), raw, "dashboard"
    ):
        raise ValidationError(errors)
    return clamped


def imported_dashboard_errors(
    raw: dict[str, Any] | None, stored: dict[str, Any] | None
) -> dict[str, list[str]]:
    """
    ``check_stricter_than_global`` errors of a policy imported over an existing
    dashboard, whose ``stored`` is the raw stored policy or ``None``. The import
    fits every rule looser than the global one, so only the errors fitting can't
    fix are left.
    """
    return check_stricter_than_global(
        parse_written_policy(_fit_dashboard_rules(raw, stored, fit_changed=True)),
        stored,
        "dashboard",
    )


def clamp_imported_dashboard_limits(
    metadata: dict[str, Any], stored: dict[str, Any] | None
) -> bool:
    """Fit the rules looser than the global one in the metadata of an import over
    an existing dashboard, whose ``stored`` is the raw stored policy or ``None``,
    and report changes.

    The file's rule can equal the stored one, or differ from it because an earlier
    import already fitted the stored one. When metadata is omitted, an existing
    policy can predate the import schema or use a disabled time grain.
    """
    if TIME_RANGE_LIMITS_KEY not in metadata:
        return False
    raw = metadata[TIME_RANGE_LIMITS_KEY]
    try:
        clamped = _fit_dashboard_rules(raw, stored, fit_changed=True)
    except TimeRangeLimitsInvalidError:
        return False
    if clamped is not raw and (
        errors := check_stricter_than_global(
            parse_written_policy(clamped), stored, "dashboard"
        )
    ):
        raise ValidationError(errors)
    if raw == clamped:
        return False
    metadata[TIME_RANGE_LIMITS_KEY] = clamped
    return True


def policy_errors(
    read: Callable[[], TimeRangeLimits | None],
    stored: dict[str, Any] | None,
    level: str,
    prefix: str,
) -> tuple[dict[str, list[str]], dict[str, list[str]], TimeRangeLimits | None]:
    """
    Read a proposed policy and check it against the global one. Returns the shape
    errors (``read`` raised), the ``check_stricter_than_global`` errors and the
    policy, keyed by ``prefix.<path>``. The two kinds stay apart, as callers answer
    them with different status codes.
    """
    try:
        policy = read()
    except TimeRangeLimitsInvalidError as ex:
        return limits_shape_error(prefix, ex), {}, None
    errors = check_stricter_than_global(policy, stored, level)
    return {}, limits_errors(prefix, errors), policy


def json_text_limits_problems(
    text: str,
    stored: dict[str, Any] | None,
    level: str,
    prefix: str,
    *,
    check_every_unit: bool = False,
) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """
    The shape errors and the ``check_stricter_than_global`` errors of the policy
    in a JSON text column, keyed by ``prefix.<path>``. Text that isn't a JSON
    object has no policy. Only shape errors with the feature flag off.

    A rule equal to its ``stored`` rule keeps a unit removed since it was saved,
    unless ``check_every_unit`` (a copy is a new dashboard).
    """
    try:
        data = json.loads(text)
    except (TypeError, ValueError, RecursionError):
        return {}, {}
    raw = data.get(TIME_RANGE_LIMITS_KEY) if isinstance(data, dict) else None
    shape, errors, _policy = policy_errors(
        lambda: parse_written_policy(raw, None if check_every_unit else stored),
        stored,
        level,
        prefix,
    )
    return shape, errors


def json_text_limits_errors(
    text: str, stored: dict[str, Any] | None, level: str, prefix: str
) -> dict[str, list[str]]:
    """``json_text_limits_problems``, both kinds in one dict."""
    shape, errors = json_text_limits_problems(text, stored, level, prefix)
    return shape or errors


def midnight(value: datetime) -> datetime:
    # A day starts on the first pass, even when the clocks repeat midnight.
    return value.replace(hour=0, minute=0, second=0, microsecond=0, fold=0)


def _look_back_bound(
    limit: Constraint, now: datetime, zone: ZoneInfo | None = None
) -> Bound | None:
    anchor = now.replace(microsecond=0) if limit.sub_day else midnight(now)
    value = limit.shift(anchor, -1, zone)
    return Bound(value, limit) if value is not None else None


def _look_forward_bound(
    limit: Constraint, now: datetime, zone: ZoneInfo | None = None
) -> Bound | None:
    if limit.sub_day:
        value = limit.shift(now.replace(microsecond=0), 1, zone)
    elif (end := limit.shift(midnight(now), 1)) is not None:
        value = _shift(end, 1, "day")
    else:
        value = None
    return Bound(value, limit) if value is not None else None


def get_effective_time_range_limits(
    datasource: Explorable,
    now: datetime,
    dashboard: Dashboard | None = None,
) -> ResolvedTimeRangeLimits | None:
    """
    Merge the global, dataset and dashboard limits that apply to a request.

    Every level is resolved against the same ``now``. The span of every level is
    kept, in level order, and all of them are checked. For look-back and
    look-forward the strictest bound wins, a tie keeping the lower level. So a
    dataset or dashboard can tighten the limits but never loosen or remove them.
    Returns ``None`` when no level sets a rule. Raises
    ``TimeRangeLimitsInvalidError`` if any level is invalid, so callers can fail
    closed. The feature flag is the caller's concern. The limits carry the
    timezone of ``datasource``, whose clock ``now`` is read on.
    """
    from superset.common.utils.time_range_utils import get_dataset_zone
    from superset.connectors.sqla.models import SqlaTable

    levels: list[tuple[str, TimeRangeLimits | None]] = [("global", load_global())]
    if isinstance(datasource, SqlaTable):
        levels.append(("dataset", load_level(datasource.extra, "Dataset extra")))
    if dashboard is not None:
        levels.append(
            (
                "dashboard",
                load_level(dashboard.json_metadata, "Dashboard json_metadata"),
            )
        )
    return resolve_time_range_limits(levels, now, get_dataset_zone(datasource))


def level_constraints(
    levels: Sequence[tuple[str, TimeRangeLimits | None]], rule: str
) -> list[Constraint]:
    """The ``rule`` of every level that sets it, in level order."""
    return [
        Constraint(source, value.quantity, value.time_grain)
        for source, limits in levels
        if limits is not None and (value := getattr(limits, rule)) is not None
    ]


def resolve_time_range_limits(
    levels: Sequence[tuple[str, TimeRangeLimits | None]],
    now: datetime,
    zone: ZoneInfo | None = None,
) -> ResolvedTimeRangeLimits | None:
    """
    Merge already-loaded levels, each ``(source, policy or None)`` in level order
    (global, dataset, dashboard), as ``get_effective_time_range_limits`` does.
    ``zone`` is the dataset's timezone when ``now`` is read on its clock. Returns
    ``None`` when no level sets a rule.
    """
    if all(limits is None for _, limits in levels):
        return None

    look_back = [
        bound
        for limit in level_constraints(levels, "max_look_back")
        if (bound := _look_back_bound(limit, now, zone)) is not None
    ]
    look_forward = [
        bound
        for limit in level_constraints(levels, "max_look_forward")
        if (bound := _look_forward_bound(limit, now, zone)) is not None
    ]

    def instant(bound: Bound) -> timedelta:
        return instant_key(bound.value, zone)

    # max/min return the first of equal values, so a tie keeps the lower level.
    return ResolvedTimeRangeLimits(
        max_span=tuple(level_constraints(levels, "max_span")),
        earliest_start=max(look_back, key=instant) if look_back else None,
        latest_end=min(look_forward, key=instant) if look_forward else None,
        zone=zone,
    )


def _span_starts(
    until: datetime, max_span: tuple[Constraint, ...], zone: ZoneInfo | None
) -> list[tuple[Constraint, datetime]]:
    """
    Each span constraint with the earliest start it allows, in level order. One
    whose start would fall before year 1 can't bind, so it is left out.
    """
    return [
        (limit, start)
        for limit in max_span
        if (start := limit.shift(until, -1, zone)) is not None
    ]


def _latest_start(
    starts: list[tuple[Constraint, datetime]], zone: ZoneInfo | None
) -> tuple[Constraint, datetime] | None:
    """The one with the latest start; a tie keeps the first, the lower level."""
    if not starts:
        return None
    return max(starts, key=lambda item: instant_key(item[1], zone))


def _binding_span(
    until: datetime, max_span: tuple[Constraint, ...], zone: ZoneInfo | None = None
) -> tuple[Constraint, datetime] | None:
    """
    Return the span constraint that binds and the earliest start it allows: the
    one with the latest ``until - duration``.
    """
    return _latest_start(_span_starts(until, max_span, zone), zone)


def _broken_span(
    since: datetime, until: datetime, limits: ResolvedTimeRangeLimits
) -> tuple[Constraint, datetime] | None:
    """The span constraint ``since`` is too early for that binds, if any."""
    return _latest_start(
        [
            (limit, start)
            for limit, start in _span_starts(until, limits.max_span, limits.zone)
            if limit.key(since, limits.zone) < limit.key(start, limits.zone)
        ],
        limits.zone,
    )


def _step_floor(
    value: datetime, step: timedelta, zone: ZoneInfo | None = None
) -> datetime:
    day = midnight(value)
    steps = (instant_key(value, zone) - instant_key(day, zone)) // step
    if zone is None or not steps:
        return day + steps * step
    return shift_elapsed(day, steps * step, zone)


def _step_ceil(
    value: datetime, step: timedelta, zone: ZoneInfo | None = None
) -> datetime:
    floor = _step_floor(value, step, zone)
    if instant_key(floor, zone) == instant_key(value, zone):
        return floor
    return shift_elapsed(floor, step, zone) if zone else floor + step


def _value_list_step(rules: list[Constraint], now: datetime) -> timedelta | None:
    """
    The step a value list window moves by: ``None`` (whole days) when no rule is
    in units under a day, else ``VALUE_LIST_STEP`` or the shortest non-zero
    sub-day rule, if shorter.
    """
    if not any(rule.sub_day for rule in rules):
        return None
    anchor = midnight(now)
    lengths = [
        length
        for rule in rules
        if rule.sub_day
        and (end := rule.shift(anchor, 1)) is not None
        and (length := end - anchor) > timedelta(0)
    ]
    return min([VALUE_LIST_STEP, *lengths])


def _fit_window(
    limits: ResolvedTimeRangeLimits,
    until: datetime,
    step: timedelta | None,
) -> tuple[datetime, datetime] | None:
    """
    The window ending at ``until``, clipped to the latest end and started at the
    latest start the span and look-back allow, both kept on ``step``. Empty
    (``since == until``) when no positive range fits; ``None`` when no rule
    gives a start.
    """
    zone = limits.zone

    def instant(value: datetime) -> timedelta:
        return instant_key(value, zone)

    # Also when they are the same instant: a day that starts at a midnight the
    # clocks skip is written 00:00, which the check compares on the wall clock.
    if limits.latest_end is not None and instant(until) >= instant(
        limits.latest_end.value
    ):
        latest = limits.latest_end.value
        until = _step_floor(latest, step, zone) if step else latest
    starts = []
    if (binding := _binding_span(until, limits.max_span, zone)) is not None:
        starts.append(binding[1])
    if limits.earliest_start is not None:
        earliest = limits.earliest_start.value
        starts.append(_step_ceil(earliest, step, zone) if step else earliest)
    if not starts:
        return None
    since = max(starts, key=instant)
    return (since, until) if instant(since) < instant(until) else (until, until)


def is_empty_window(window: tuple[datetime, datetime], zone: ZoneInfo | None) -> bool:
    """Whether a value list window has no length. The same wall time on both
    passes of a repeated hour is an hour apart."""
    return instant_key(window[0], zone) == instant_key(window[1], zone)


def value_list_window(
    limits: ResolvedTimeRangeLimits, now: datetime
) -> tuple[datetime, datetime] | None:
    """
    The widest range a value list with no time range of its own reads: the
    longest span the limits allow, ending today and cut to the look-back.

    It ends at midnight tonight. When a rule is in units under a day it moves in
    steps (see ``_value_list_step``): it ends at the next step after ``now`` and
    starts on a step, so requests in the same step share one window and one
    cache key. It never ends after the latest end.

    ``None`` when no rule sets a start (no span and no look-back): the list
    runs as it is. An empty window (``since == until``) when a rule sets a start
    but no range ending now fits, such as a zero look-back in hours with no
    look-forward: callers refuse the list then, as an open query is refused.
    A non-empty window passes ``validate_date_range`` for ``limits``.
    """
    rules = [
        *limits.max_span,
        *(bound.limit for bound in (limits.earliest_start, limits.latest_end) if bound),
    ]
    if (step := _value_list_step(rules, now)) is None:
        if (until := _shift(midnight(now), 1, "day")) is None:
            return None
        return _fit_window(limits, until, None)
    window = _fit_window(
        limits, _step_ceil(now.replace(microsecond=0), step, limits.zone), step
    )
    if window is not None and is_empty_window(window, limits.zone):
        # Steps must never empty a window the exact limits allow.
        window = _fit_window(limits, now.replace(microsecond=0), None)
    return window


def _fits(since: datetime, until: datetime, amount: int, unit: str) -> bool:
    start = _shift(until, -amount, unit)
    return start is not None and start >= since


def _copy_relative_expression(limit: Constraint, anchor: str, sign: int) -> str:
    """Encode a duration in the picker's Custom relative-date syntax."""
    count = limit.quantity * (1 if _is_quarter(limit.time_grain) else limit.length[0])
    return f'DATEADD(DATETIME("{anchor}"), {sign * count}, {_length_unit(limit)})'


def _calendar_months(limit: Constraint) -> int | None:
    count, unit = limit.length
    months = {"month": 1, "year": 12}.get(unit)
    return None if months is None else limit.quantity * count * months


def _shortest_length(limit: Constraint) -> timedelta:
    """The shortest length ``limit`` has on any date."""
    if (months := _calendar_months(limit)) is not None:
        return timedelta(days=_min_days(months))
    count, unit = limit.length
    measure, size = _UNIT_MEASURE[unit]
    return timedelta(**{measure: limit.quantity * count * size})


def _mixed_unit_limit(limits: Sequence[Constraint]) -> Constraint | None:
    """
    A length no longer than any of ``limits`` on any date, when both calendar
    and fixed units constrain it, since those swap which one is shorter from one
    date to another: the shortest fixed limit if it is never longer than the
    shortest calendar one, otherwise the fewest days the calendar one spans.
    ``None`` when the units don't mix.
    """
    positive = [limit for limit in limits if limit.quantity > 0]
    calendar = [limit for limit in positive if _calendar_months(limit) is not None]
    fixed = [limit for limit in positive if _calendar_months(limit) is None]
    if not calendar or not fixed:
        return None
    shortest_calendar = min(calendar, key=_shortest_length)
    shortest_fixed = min(fixed, key=_shortest_length)
    if _shortest_length(shortest_fixed) <= _shortest_length(shortest_calendar):
        return shortest_fixed
    return Constraint(
        shortest_calendar.source, _shortest_length(shortest_calendar).days, "P1D"
    )


def _copy_zero_look_back_range(
    spans: tuple[Constraint, ...],
    look_back: Sequence[Constraint],
    look_forward: Sequence[Constraint],
    now: datetime,
) -> str:
    """
    Use the tightest allowed endpoint for a rolling zero-look-back default. It
    starts at ``now`` when any level's look-back is under a day, since that one
    can become the strictest later the same day, and a zero look-forward at any
    level ends it. A range from ``now`` under both a zero look-forward of a day
    or longer (the end of today) and a limit shorter than a day (``now`` plus
    that limit) can't follow either one at every hour, so it ends at the next
    whole hour, which fits both, or one second after ``now`` when that limit is
    under an hour.
    """
    sub_day = any(limit.sub_day for limit in look_back)
    anchor = "now" if sub_day else "today"
    clock = now if sub_day else midnight(now)
    limits = [*spans, *look_forward]
    short = [
        _shortest_length(limit)
        for limit in limits
        if limit.quantity > 0 and _shortest_length(limit) < timedelta(days=1)
    ]
    if (
        sub_day
        and short
        and any(limit.quantity == 0 and not limit.sub_day for limit in look_forward)
    ):
        if min(short) < timedelta(hours=1):
            return 'now : DATEADD(DATETIME("now"), 1, second)'
        return 'now : DATETRUNC(DATEADD(DATETIME("now"), 1, hour), hour)'
    mixed = _mixed_unit_limit(limits)
    forward = [
        (until, _copy_relative_expression(limit, anchor, 1))
        for limit in ((mixed,) if mixed else limits)
        if limit.quantity > 0 and (until := limit.shift(clock, 1)) is not None
    ]
    for limit in look_forward:
        if limit.quantity > 0:
            continue
        if limit.sub_day:
            forward.append((now, "now"))
        elif (tomorrow := _shift(midnight(now), 1, "day")) is not None:
            forward.append((tomorrow, 'DATEADD(DATETIME("today"), 1, day)'))
    until_expression = (
        min(forward, key=lambda item: item[0])[1]
        if forward
        else f'DATEADD(DATETIME("{anchor}"), 1, day)'
    )
    return f"{anchor} : {until_expression}"


def copy_relative_time_range(
    limits: ResolvedTimeRangeLimits,
    levels: Sequence[tuple[str, TimeRangeLimits | None]],
    now: datetime,
) -> str | None:
    """
    Suggest a rolling copy default that still fits the same ``levels`` on any
    later date: the shortest span or look-back of any level in its own unit, or
    in days when calendar and fixed units both constrain it, ending ``now``
    when any level has a rule under a day and ``today`` otherwise.
    """
    look_back = level_constraints(levels, "max_look_back")
    look_forward = level_constraints(levels, "max_look_forward")
    if any(limit.quantity == 0 for limit in look_back):
        return _copy_zero_look_back_range(limits.max_span, look_back, look_forward, now)
    rules = [*limits.max_span, *look_back, *look_forward]
    anchor = "now" if any(rule.sub_day for rule in rules) else "today"
    lengths = [limit for limit in (*limits.max_span, *look_back) if limit.quantity > 0]
    if not lengths:
        return None
    limit = _mixed_unit_limit(lengths) or min(lengths, key=_shortest_length)
    return f"{_copy_relative_expression(limit, anchor, -1)} : {anchor}"


def _length_unit(limit: Constraint) -> str:
    return "quarter" if _is_quarter(limit.time_grain) else limit.length[1]


def _describe_limit(limit: Constraint) -> str:
    if _is_quarter(limit.time_grain):
        return _UNIT_NAMES["quarter"](limit.quantity)
    count, unit = limit.length
    return _UNIT_NAMES[unit](count * limit.quantity)


def describe_rule(raw: dict[str, Any]) -> str:
    """A stored rule in words, e.g. ``"12 weeks"``."""
    return _describe_limit(Constraint("dashboard", raw["quantity"], raw["time_grain"]))


_RELATIVE_LAST = re.compile(
    r'DATEADD\(DATETIME\("(today|now)"\),\s*-(\d+),\s*(\w+)\)\s*:\s*\1', re.I
)
_RELATIVE_NEXT = re.compile(
    r'(today|now)\s*:\s*DATEADD\(DATETIME\("\1"\),\s*(\d+),\s*(\w+)\)', re.I
)
_TO_END_OF_HOUR = re.compile(
    r'now\s*:\s*DATETRUNC\(DATEADD\(DATETIME\("now"\),\s*1,\s*hour\),\s*hour\)', re.I
)
_DATEADD = re.compile(r"DATEADD\((.+),\s*(-?\d+),\s*(\w+)\)", re.I)
_DATETIME = re.compile(r'DATETIME\("([^"]+)"\)', re.I)
_ISO_DATE = re.compile(r"(\d{4}-\d{2}-\d{2})(?:[T ](\d{2}:\d{2}(?::\d{2})?))?")


def _unit_name(name: str) -> str | None:
    name = name.lower()
    if name not in _UNIT_NAMES and name.endswith("s"):
        name = name[:-1]
    return name if name in _UNIT_NAMES else None


def _describe_endpoint(text: str) -> str | None:
    """One end of a Custom or Advanced range in words, ``None`` if unknown."""
    text = text.strip()
    if text.lower() == "today":
        return _("today")
    if text.lower() == "now":
        return _("now")
    if match := _DATETIME.fullmatch(text):
        return _describe_endpoint(match[1])
    if match := _ISO_DATE.fullmatch(text):
        time = match[2]
        return match[1] if time in (None, "00:00", "00:00:00") else f"{match[1]} {time}"
    if (match := _DATEADD.fullmatch(text)) and (unit := _unit_name(match[3])):
        if (anchor := _describe_endpoint(match[1])) is None:
            return None
        count = int(match[2])
        duration = _UNIT_NAMES[unit](abs(count))
        if count < 0:
            return _("%(duration)s before %(time)s", duration=duration, time=anchor)
        return _("%(duration)s after %(time)s", duration=duration, time=anchor)
    return None


def describe_time_range(value: str | None) -> str:
    """
    A filter default in words: "No filter" when it has none, "Last 14 days" or
    "Next 2 hours" for a rolling range a copy suggests, "2026-01-01 to
    2026-01-15" or "7 days before today to today" for Custom and Advanced
    ranges of dates, ``today``, ``now`` and ``DATEADD``. Other values, such as
    the named ranges ("Last week"), which are already words, come back as is.
    """
    if not value or value == NO_TIME_RANGE:
        return _("No filter")
    if (match := _RELATIVE_LAST.fullmatch(value)) and (unit := _unit_name(match[3])):
        return _("Last %(duration)s", duration=_UNIT_NAMES[unit](int(match[2])))
    if (match := _RELATIVE_NEXT.fullmatch(value)) and (unit := _unit_name(match[3])):
        return _("Next %(duration)s", duration=_UNIT_NAMES[unit](int(match[2])))
    if _TO_END_OF_HOUR.fullmatch(value):
        return _("From now to the end of the current hour")
    parts = re.split(r"\s+:\s+", value)
    if len(parts) == 2:
        start, end = (_describe_endpoint(part) for part in parts)
        if start is not None and end is not None:
            return _("%(start)s to %(end)s", start=start, end=end)
    return value


def _describe_length(
    since: datetime, until: datetime, limit: Constraint, zone: ZoneInfo | None
) -> str:
    """
    Describe the range in whole units of ``limit``, rounded up. Units under a day
    count elapsed time, and calendar months, quarters and years count back from
    ``until``, as the span check does.
    """
    unit = _length_unit(limit)
    if unit not in {"month", "quarter", "year"}:
        length = limit.key(until, zone) - limit.key(since, zone)
        return _UNIT_NAMES[unit](-(-length // timedelta(**{f"{unit}s": 1})))
    months = (until.year - since.year) * 12 + until.month - since.month
    count = months // {"month": 1, "quarter": 3, "year": 12}[unit]
    while count > 0 and not _fits(since, until, count, unit):
        count -= 1
    start = _shift(until, -count, unit)
    return _UNIT_NAMES[unit](count + int(start is not None and start > since))


def _format_date(value: datetime) -> str:
    return f"{value:%b} {value.day}, {value.year}"


def _format_bound(value: datetime, limit: Constraint) -> str:
    if not limit.sub_day:
        return _format_date(value)
    time_format = "%H:%M:%S" if limit.length[1] == "second" or value.second else "%H:%M"
    return f"{_format_date(value)} {value.strftime(time_format)}"


def _describe_start(bound: Bound) -> str:
    limit = bound.limit
    if limit.quantity == 0:
        return _("now") if limit.sub_day else _("today")
    ago = _("%(duration)s ago", duration=_describe_limit(limit))
    return f"{_format_bound(bound.value, limit)} ({ago})"


def _describe_end(bound: Bound) -> str:
    limit = bound.limit
    if limit.quantity == 0:
        return _("now") if limit.sub_day else _("today")
    # A day-or-longer bound is the exclusive midnight, so show the last allowed day.
    value = bound.value if limit.sub_day else bound.value - timedelta(days=1)
    from_now = _("%(duration)s from now", duration=_describe_limit(limit))
    return f"{_format_bound(value, limit)} ({from_now})"


def _iso(value: datetime | None, zone: ZoneInfo | None = None) -> str | None:
    """
    A naive local datetime as ISO 8601 with its UTC offset: in ``zone`` when
    given, else in the server's.
    """
    if value is None:
        return None
    if zone is not None:
        try:
            return value.replace(tzinfo=zone).isoformat()
        except (ValueError, OverflowError):
            return value.isoformat()
    try:
        aware = value.astimezone()
        if aware.replace(tzinfo=None) != value:
            # A wall time in the spring-forward gap. Python 3.11 swaps the two
            # candidate instants; pick them as Python 3.12 does (gh-83861):
            # fold=0 -> the later instant, fold=1 -> the earlier.
            other = value.replace(fold=1 - value.fold).astimezone()
            aware = (min if value.fold else max)(aware, other)
        return aware.isoformat()
    except (ValueError, OverflowError):
        # Near year 1 or 9999 the local offset can't be computed.
        return value.isoformat()


def server_timezone(now: datetime) -> str:
    """
    The server's time zone, as a label to show: ``TZ`` when it is set (an IANA
    name), else the abbreviation of ``now``'s local offset (``CET``, ``CEST``).
    """
    return os.environ.get("TZ") or now.astimezone().tzname() or ""


def _unbounded_message(
    since: datetime | None, dashboard_id: int | None, filter_preview: bool = False
) -> str:
    if dashboard_id is not None and not filter_preview:
        return _(
            "This chart requires a bounded time range. Ask a dashboard editor to "
            "add or scope a time range filter."
        )
    if since is not None:
        return _("An end date is required.")
    return _("Choose a start and an end date. Time range limits are on.")


@dataclass(frozen=True)
class DateRangeFailure:
    """
    Why a time range breaks the limits: what ``validate_date_range`` raises, as
    data. ``message`` is the error's translated message. ``field`` is the part
    of the range at fault (``range``, ``start`` or ``end``), ``bound`` the
    earliest start the span or look-back allows or the exclusive latest end the
    look-forward allows, and ``length_text`` the range's length in the span
    limit's unit.
    """

    reason_code: str
    rule: str | None
    source: str | None
    message: str
    limit: Constraint | None
    field: str = "range"
    bound: datetime | None = None
    length_text: str | None = None


def naive_bound(
    value: datetime | None, zone: ZoneInfo | None = None
) -> datetime | None:
    """
    A range bound on the naive clock the limits use. A bound with a UTC offset
    is its naive UTC time, as the chart query reads it, or its naive local time
    in ``zone`` when the dataset has a timezone; a naive bound is kept.
    """
    if value is None:
        return None
    if value.utcoffset() is None:
        # Kept as it is: any arithmetic would drop its ``fold``.
        return value
    return local_wall_time(value, zone) if zone else normalize_time_bound(value)


def date_range_failures(
    since: datetime | None,
    until: datetime | None,
    limits: ResolvedTimeRangeLimits,
    *,
    time_offset: str | None = None,
    dashboard_id: int | None = None,
    filter_preview: bool = False,
) -> list[DateRangeFailure]:
    """
    Every way one time range breaks resolved limits, in the order
    ``validate_date_range`` checks them; empty when it fits. An impossible
    policy or an open range is the only failure; otherwise the range too long,
    starting too early and ending too late are all collected. Raises
    ``ValueError`` when ``since > until``, before any other check.
    ``filter_preview`` marks a new native filter's preview in the filter
    settings, which gets the editor's open-range message even with a dashboard.
    A bound with a UTC offset is judged as its naive UTC time, or as naive
    local time in ``limits.zone`` when the dataset has a timezone, see
    ``naive_bound``. In that zone, rules under a day compare instants.
    """
    zone = limits.zone
    since, until = naive_bound(since, zone), naive_bound(until, zone)
    if (
        since is not None
        and until is not None
        and instant_key(since, zone) > instant_key(until, zone)
    ):
        raise ValueError("since must not be later than until")

    failures: list[DateRangeFailure] = []
    start, end = limits.earliest_start, limits.latest_end
    if (
        start is not None
        and end is not None
        and instant_key(start.value, zone) >= instant_key(end.value, zone)
    ):
        failures.append(
            DateRangeFailure(
                reason_code="NO_VALID_RANGE",
                rule=None,
                source=None,
                message=_(
                    "No time range fits the limits: the earliest start "
                    "(%(earliest)s) is not before the latest end (%(latest)s). "
                    "Ask an editor or admin to fix the limits.",
                    earliest=_describe_start(start),
                    latest=_describe_end(end),
                ),
                limit=None,
            )
        )
    elif since is None or until is None:
        failures.append(
            DateRangeFailure(
                reason_code="UNBOUNDED_RANGE",
                rule=None,
                source=None,
                message=_unbounded_message(since, dashboard_id, filter_preview),
                limit=None,
                field="end" if since is not None else "range",
            )
        )
    else:
        if (broken := _broken_span(since, until, limits)) is not None:
            limit, bound = broken
            length = _describe_length(since, until, limit, zone)
            failures.append(
                DateRangeFailure(
                    reason_code="MAX_SPAN_EXCEEDED",
                    rule="max_span",
                    source=limit.source,
                    message=_(
                        "Range can't be longer than %(limit)s. This one is %(length)s.",
                        limit=_describe_limit(limit),
                        length=length,
                    ),
                    limit=limit,
                    bound=bound,
                    length_text=length,
                )
            )
        if start is not None and start.limit.key(since, zone) < (
            start.limit.key(start.value, zone) - start.slack
        ):
            failures.append(
                DateRangeFailure(
                    reason_code="MAX_LOOK_BACK_EXCEEDED",
                    rule="max_look_back",
                    source=start.limit.source,
                    message=_(
                        "Start can't be earlier than %(date)s.",
                        date=_describe_start(start),
                    ),
                    limit=start.limit,
                    field="start",
                    bound=start.value,
                )
            )
        if end is not None and end.limit.key(until, zone) > (
            end.limit.key(end.value, zone) + end.slack
        ):
            failures.append(
                DateRangeFailure(
                    reason_code="MAX_LOOK_FORWARD_EXCEEDED",
                    rule="max_look_forward",
                    source=end.limit.source,
                    message=_(
                        "End can't be later than %(date)s.",
                        date=_describe_end(end),
                    ),
                    limit=end.limit,
                    field="end",
                    bound=end.value,
                )
            )

    if time_offset is None:
        return failures
    return [
        dataclasses.replace(
            failure,
            message=_(
                'Time comparison "%(offset)s": %(message)s',
                offset=time_offset,
                message=failure.message,
            ),
        )
        for failure in failures
    ]


def date_range_failure(
    since: datetime | None,
    until: datetime | None,
    limits: ResolvedTimeRangeLimits,
    *,
    time_offset: str | None = None,
    dashboard_id: int | None = None,
    filter_preview: bool = False,
) -> DateRangeFailure | None:
    """
    The first way one time range breaks resolved limits, or ``None`` when it
    fits: the first of ``date_range_failures``. Same checks, order and message
    as ``validate_date_range``, but builds no error.
    """
    failures = date_range_failures(
        since,
        until,
        limits,
        time_offset=time_offset,
        dashboard_id=dashboard_id,
        filter_preview=filter_preview,
    )
    return failures[0] if failures else None


def validate_date_range(
    since: datetime | None,
    until: datetime | None,
    limits: ResolvedTimeRangeLimits,
    *,
    time_offset: str | None = None,
    dashboard_id: int | None = None,
    filter_preview: bool = False,
    timezone: str | None,
) -> None:
    """
    Check one time range against resolved limits. Never reads the clock.

    Raises ``ValueError`` when ``since > until``, before any other check. Then
    raises ``TimeRangeLimitError`` on the first failure, in this order: impossible
    policy, open range, range too long, starts too early, ends too late. A range is
    too long when ``since < until - duration`` for the binding span, the one with
    the latest ``until - duration``. An open range fails even when ``limits``
    sets no limit. ``until`` may equal ``latest_end``, as that bound is exclusive.
    Sub-day bounds allow one more second either way.
    ``time_offset`` names a time comparison range, for the message and ``extra``
    only. ``dashboard_id`` is the request's verified dashboard, for the message
    and ``extra``; ``timezone`` is the time zone the range is in, for ``extra``
    only. The bounds in ``extra`` have the offsets of ``limits.zone``, or the
    server's without one.
    ``filter_preview`` is as in ``date_range_failure``, for the message only.
    """
    failure = date_range_failure(
        since,
        until,
        limits,
        time_offset=time_offset,
        dashboard_id=dashboard_id,
        filter_preview=filter_preview,
    )
    if failure is None:
        return
    zone = limits.zone
    local_since, local_until = naive_bound(since, zone), naive_bound(until, zone)
    raise TimeRangeLimitError(
        failure.reason_code,
        failure.message,
        {
            "rule": failure.rule,
            "source": failure.source,
            "limit": failure.limit.as_dict() if failure.limit is not None else None,
            "actual": {
                "start": _iso(local_since, zone),
                "end": _iso(local_until, zone),
            },
            "timezone": timezone,
            "dashboard_id": dashboard_id,
            "filter_id": None,
            "time_offset": time_offset,
        },
    )


def _start_day_reason(bound: Bound) -> str:
    return _(
        "Before the earliest start allowed (%(date)s)",
        date=_format_bound(bound.value, bound.limit),
    )


def _end_day_reason(bound: Bound) -> str:
    limit = bound.limit
    if limit.quantity == 0:
        return _("After today")
    value = bound.value if limit.sub_day else bound.value - timedelta(days=1)
    return _(
        "After the latest end allowed (%(date)s)", date=_format_bound(value, limit)
    )


def limit_payload(limit: Constraint) -> dict[str, Any]:
    """A constraint as the check answers it, with its length in words."""
    return {
        "source": limit.source,
        **limit.as_dict(),
        "sub_day": limit.sub_day,
        "text": _describe_limit(limit),
    }


def bound_payload(bound: Bound | None, *, end: bool) -> dict[str, Any] | None:
    """A look-back (or, with ``end``, look-forward) bound with its words."""
    if bound is None:
        return None
    return {
        "value": bound.value.isoformat(),
        "sub_day": bound.limit.sub_day,
        "zero": bound.limit.quantity == 0,
        "text": _describe_end(bound) if end else _describe_start(bound),
        "day_reason": _end_day_reason(bound) if end else _start_day_reason(bound),
    }


def failure_payload(failure: DateRangeFailure) -> dict[str, Any]:
    """A failure as the check answers it."""
    return {
        "reason": failure.reason_code,
        "rule": failure.rule,
        "field": failure.field,
        "limit": limit_payload(failure.limit) if failure.limit is not None else None,
        "bound": failure.bound.isoformat() if failure.bound is not None else None,
        "length_text": failure.length_text,
        "message": failure.message,
    }


def use_last(limits: ResolvedTimeRangeLimits, today: datetime) -> dict[str, str] | None:
    """
    The picker's "Last" form of the span limit that binds a range ending
    ``today`` (sub-day limits end now), e.g.
    ``DATEADD(DATETIME("today"), -90, day) : today``, with its length in words.
    """
    if (binding := _binding_span(today, limits.max_span, limits.zone)) is None:
        return None
    limit = binding[0]
    count, unit = limit.length
    anchor = "now" if limit.sub_day else "today"
    return {
        "value": f'DATEADD(DATETIME("{anchor}"), -{count * limit.quantity}, '
        f"{unit}) : {anchor}",
        "label": _describe_limit(limit),
    }


def _look_back_part(bound: Bound) -> str:
    limit = bound.limit
    if limit.quantity == 0:
        return _("from now") if limit.sub_day else _("from today")
    return _("within the last %(limit)s", limit=_describe_limit(limit))


def _look_forward_part(bound: Bound) -> str:
    limit = bound.limit
    if limit.quantity == 0:
        return _("up to now") if limit.sub_day else _("no future dates")
    return _("up to %(limit)s ahead", limit=_describe_limit(limit))


def _limit_parts(
    limits: ResolvedTimeRangeLimits, until: datetime | None, today: datetime
) -> list[tuple[str, str]]:
    parts: list[tuple[str, str]] = []
    if (
        span := _binding_span(until or today, limits.max_span, limits.zone)
    ) is not None:
        parts.append(
            (span[0].source, _("up to %(limit)s", limit=_describe_limit(span[0])))
        )
    if (start := limits.earliest_start) is not None:
        parts.append((start.limit.source, _look_back_part(start)))
    if (end := limits.latest_end) is not None:
        parts.append((end.limit.source, _look_forward_part(end)))
    return parts


def describe_limit_parts(
    limits: ResolvedTimeRangeLimits, until: datetime | None, today: datetime
) -> str:
    """
    The limits' words without a prefix, e.g. "up to 90 days, within the last
    13 months, no future dates"; empty when no rule is set. The span is the one
    that binds a range to ``until``, or to ``today`` when the range has no end.
    """
    return ", ".join(text for _source, text in _limit_parts(limits, until, today))


def describe_limits(
    limits: ResolvedTimeRangeLimits,
    until: datetime | None,
    today: datetime,
    on_dashboard: bool = False,
) -> str:
    """
    The limits in one line, e.g. "Limit on this dashboard: up to 90 days,
    within the last 13 months, no future dates."; empty when no rule is set.
    The span is as in ``describe_limit_parts``. On a dashboard the prefix is
    always the dashboard's and the line has no full stop.
    """
    parts = _limit_parts(limits, until, today)
    if not parts:
        return ""
    text = ", ".join(part for _source, part in parts)
    if on_dashboard:
        return _("Limit on this dashboard: %(limits)s", limits=text)
    sources = {source for source, _part in parts}
    if len(sources) > 1:
        return _("Time range limit: %(limits)s.", limits=text)
    source = parts[0][0]
    if source == "dashboard":
        return _("Limit on this dashboard: %(limits)s.", limits=text)
    if source == "dataset":
        return _("Limit on this dataset: %(limits)s.", limits=text)
    return _("Admin limit: %(limits)s.", limits=text)


def parse_check_levels(
    levels: Sequence[dict[str, Any]],
) -> list[tuple[str, TimeRangeLimits | None]]:
    """
    The levels a caller sends with a check, each ``{"source", "policy"}``,
    parsed in their order. A policy may leave out ``schema_version``, as the
    limits payloads do. Units are not checked, so a unit removed later still
    checks as it did. Raises ``TimeRangeLimitsInvalidError`` on a bad policy or
    a time grain with no length.
    """
    parsed: list[tuple[str, TimeRangeLimits | None]] = []
    for level in levels:
        raw = level.get("policy")
        if isinstance(raw, dict):
            raw = {"schema_version": 1, **raw}
        policy = parse_time_range_limits(raw, check_units=False)
        for rule in RULES:
            value = getattr(policy or TimeRangeLimits(), rule)
            if value is not None and _grain_length(value.time_grain) is None:
                raise TimeRangeLimitsInvalidError(
                    f"Time grain {value.time_grain} has no length",
                    field=f"{rule}.time_grain",
                )
        parsed.append((level["source"], policy))
    return parsed


@dataclass(frozen=True)
class CheckedRange:
    """A range to check: its caller's key and its resolved ends, or why not."""

    key: str
    since: datetime | None = None
    until: datetime | None = None
    error: str | None = None


def check_time_ranges(
    levels: Sequence[dict[str, Any]],
    ranges: Sequence[CheckedRange],
    now: datetime,
    *,
    on_dashboard: bool = False,
    timezone: str | None = None,
    zone: ZoneInfo | None = None,
) -> dict[str, Any]:
    """
    Check resolved time ranges against the levels a caller sends, at ``now``.
    Never reads the clock. ``limits`` gives the resolved limits with their
    words and the limit line for a range with no end yet; each range gets every
    failure, with its message, and the limit line for its own end.
    ``limits.status`` is ``none`` when no level sets a rule (an open range
    still fails) and ``unavailable`` when a level can't be used, which checks
    no range. A range's ends are answered and judged as ``naive_bound`` gives
    them.
    """
    today = midnight(now)
    try:
        resolved = resolve_time_range_limits(parse_check_levels(levels), now, zone)
        status = "ok" if resolved is not None else "none"
    except TimeRangeLimitsInvalidError:
        resolved, status = None, "unavailable"
    limits = resolved or ResolvedTimeRangeLimits(zone=zone)
    answer_limits: dict[str, Any] = {
        "status": status,
        "earliest_start": bound_payload(limits.earliest_start, end=False),
        "latest_end": bound_payload(limits.latest_end, end=True),
        "today_span": None,
        "use_last": use_last(limits, today),
        "line_parts": describe_limit_parts(limits, None, today),
        "line": describe_limits(limits, None, today, on_dashboard),
    }
    if (span := _binding_span(today, limits.max_span, limits.zone)) is not None:
        answer_limits["today_span"] = limit_payload(span[0])

    answers: list[dict[str, Any]] = []
    for checked in ranges:
        if checked.error is not None:
            answers.append(
                {
                    "key": checked.key,
                    "status": "error",
                    "reason": "UNEXPECTED_TIME_RANGE",
                    "message": checked.error,
                }
            )
            continue
        since, until = (
            naive_bound(checked.since, zone),
            naive_bound(checked.until, zone),
        )
        answer: dict[str, Any] = {
            "key": checked.key,
            "status": "ok",
            "since": since.isoformat() if since else None,
            "until": until.isoformat() if until else None,
            **repeated_bound_offsets(since, until, zone),
            "line": describe_limits(limits, until, today, on_dashboard),
            "failures": [],
        }
        if status != "unavailable":
            try:
                failures = date_range_failures(since, until, limits)
            except ValueError:
                answers.append(
                    {
                        "key": checked.key,
                        "status": "error",
                        "reason": "START_AFTER_END",
                        "message": _("From date cannot be larger than to date"),
                    }
                )
                continue
            answer["failures"] = [failure_payload(failure) for failure in failures]
        answers.append(answer)
    return {
        "now": now.isoformat(),
        "today": today.isoformat(),
        "timezone": timezone or server_timezone(now),
        "limits": answer_limits,
        "ranges": answers,
    }


def _value_at(raw: Any, field: str | None) -> Any:
    """The string or number at the dotted ``field`` of ``raw``, else ``None``."""
    if field is None:
        return None
    value = raw
    for key in field.split("."):
        if not isinstance(value, dict) or key not in value:
            return None
        value = value[key]
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    return value


def checked_policy(
    source: str,
    raw: Any,
    load: Callable[[], TimeRangeLimits | None],
    dataset_id: int | None = None,
) -> TimeRangeLimits | None:
    """``load()``, failing closed with the bad level and field named in the error."""
    try:
        return load()
    except TimeRangeLimitsInvalidError as ex:
        raise TimeRangeLimitsUnavailableError(
            source=source,
            field=ex.field,
            value=_value_at(raw, ex.field),
            dataset_id=dataset_id,
        ) from ex


def load_global_limits() -> TimeRangeLimits | None:
    return checked_policy(
        "global", current_app.config["TIME_RANGE_LIMITS_GLOBAL"], load_global
    )


def load_dataset_limits(dataset: Any) -> TimeRangeLimits | None:
    return checked_policy(
        "dataset",
        stored_limits(dataset.extra),
        lambda: load_level(dataset.extra, "Dataset extra"),
        dataset.id,
    )


def policy_as_dict(limits: TimeRangeLimits | None) -> dict[str, Any]:
    """A policy's rules as the API returns them, all ``None`` when unset."""
    return dataclasses.asdict(limits or TimeRangeLimits())


def _effective_constraints(
    global_rule: Rule | None, level_rule: Rule | None, source: str
) -> list[Constraint]:
    rules = [
        Constraint(level, rule.quantity, rule.time_grain)
        for level, rule in (("global", global_rule), (source, level_rule))
        if rule is not None
    ]
    if global_rule is not None and level_rule is not None:
        if never_longer(global_rule, level_rule):
            rules = rules[:1]
        elif never_longer(level_rule, global_rule):
            rules = rules[1:]
    return rules


def _effective(
    global_rule: Rule | None,
    level_rule: Rule | None,
    source: str,
    describe: Callable[[Constraint], str],
    label_key: str,
) -> dict[str, Any]:
    constraints = _effective_constraints(global_rule, level_rule, source)
    values = [describe(item) for item in constraints]
    if not values:
        label = _("No limit")
    elif len(values) == 1:
        label = values[0]
    else:
        label = _(
            "%(global)s and %(dashboard)s; both enforced",
            **{"global": values[0], "dashboard": values[1]},
        )
    return {
        label_key: label,
        "constraints": [
            {"source": item.source, **item.as_dict()} for item in constraints
        ],
    }


def _describe_editor_limit(rule: str, limit: Constraint) -> str:
    return describe_rule_value(rule, Rule(limit.quantity, limit.time_grain))


def editor_effective(
    global_limits: TimeRangeLimits | None,
    level_limits: TimeRangeLimits | None,
    source: str,
) -> dict[str, dict[str, Any]]:
    """
    What a global and a dashboard or dataset policy enforce together, rule by
    rule, as ``effective_rule`` keeps them, labelled in the editors' words
    (``describe_rule_value``).
    """
    return {
        rule: _effective(
            getattr(global_limits or TimeRangeLimits(), rule),
            getattr(level_limits or TimeRangeLimits(), rule),
            source,
            partial(_describe_editor_limit, rule),
            "label",
        )
        for rule in RULES
    }


def _rule_label(rule: str) -> str:
    if rule == "max_span":
        return _("Longest range")
    if rule == "max_look_back":
        return _("Earliest start")
    return _("Latest end")


def _stricter_than(value: Rule, limit: Constraint) -> bool | None:
    other = Rule(limit.quantity, limit.time_grain)
    if never_longer(other, value):
        return False
    if never_longer(value, other):
        return True
    return None


def stricter_datasets(
    datasets: Sequence[tuple[str, TimeRangeLimits]],
    global_limits: TimeRangeLimits | None,
    dashboard_limits: TimeRangeLimits | None,
) -> list[str]:
    """
    For each ``(name, policy)`` of a dashboard's datasets, its rules that are
    stricter than what the global and dashboard policies enforce together, or
    that apply with them, e.g. "Orders: Longest range 30 days · Earliest start
    1 year ago (both limits apply)". A dataset rule always outranked is left
    out, and so is a dataset with nothing left.
    """
    lines: list[str] = []
    for name, limits in datasets:
        parts: list[str] = []
        for rule in RULES:
            if (value := getattr(limits, rule)) is None:
                continue
            constraints = _effective_constraints(
                getattr(global_limits or TimeRangeLimits(), rule),
                getattr(dashboard_limits or TimeRangeLimits(), rule),
                "dashboard",
            )
            args = {
                "rule": _rule_label(rule),
                "limit": describe_rule_value(rule, value),
            }
            if all(_stricter_than(value, item) is True for item in constraints):
                parts.append(_("%(rule)s %(limit)s", **args))
            elif not any(
                never_longer(Rule(item.quantity, item.time_grain), value)
                for item in constraints
            ):
                parts.append(_("%(rule)s %(limit)s (both limits apply)", **args))
        if parts:
            lines.append(
                _("%(dataset)s: %(rules)s", dataset=name, rules=" · ".join(parts))
            )
    return lines


def allowed_time_grains(
    global_limits: TimeRangeLimits | None,
) -> dict[str, list[dict[str, str]]]:
    """
    The units each rule may use in an editor: only units under a day when the
    global policy sets the rule in one, else every eligible unit.
    """
    options = eligible_time_grain_options()
    allowed: dict[str, list[dict[str, str]]] = {}
    for rule in RULES:
        limit = getattr(global_limits or TimeRangeLimits(), rule)
        allowed[rule] = (
            [option for option in options if _grain_sub_day(option["value"])]
            if limit is not None and _grain_sub_day(limit.time_grain)
            else options
        )
    return allowed


def effective_rule(
    global_rule: Rule | None, dashboard_rule: Rule | None
) -> dict[str, Any]:
    """
    The constraints a global and a dashboard rule enforce together, with a label.
    When one rule is never longer than the other only that one is kept, a tie
    keeping the global one; otherwise both are kept.
    """
    return _effective(
        global_rule, dashboard_rule, "dashboard", _describe_limit, "display_label"
    )


def _review_note(value: Rule, limit: Rule, level: str) -> str:
    args = {
        "global": _describe_limit(
            Constraint("global", limit.quantity, limit.time_grain)
        ),
        "level": _describe_limit(Constraint(level, value.quantity, value.time_grain)),
    }
    if never_longer(limit, value):
        return _(
            "Your admin's limit (%(global)s) is stricter than %(level)s, so "
            "%(global)s applies.",
            **args,
        )
    if level == "dataset":
        return _(
            "Your admin's limit (%(global)s) and this dataset's limit (%(level)s) "
            "both apply.",
            **args,
        )
    return _(
        "Your admin's limit (%(global)s) and this dashboard's limit (%(level)s) "
        "both apply.",
        **args,
    )


def needs_review(
    global_limits: TimeRangeLimits | None,
    dashboard_limits: TimeRangeLimits | None,
    level: str = "dashboard",
) -> list[dict[str, str]]:
    """
    The dashboard (or dataset) rules the global one overrides, with the reason
    and a note in the editors' words on which limit applies.
    """
    review: list[dict[str, str]] = []
    for rule in RULES:
        value = getattr(dashboard_limits or TimeRangeLimits(), rule)
        limit = getattr(global_limits or TimeRangeLimits(), rule)
        if value is None or limit is None:
            continue
        if (field := _override_field(value, limit)) is None:
            continue
        reason = "LOOSER_THAN_GLOBAL" if field == "quantity" else "UNIT_MISMATCH"
        review.append(
            {"rule": rule, "reason": reason, "note": _review_note(value, limit, level)}
        )
    return review


def value_labels(limits: TimeRangeLimits | None) -> dict[str, str | None]:
    """Each rule of ``limits`` in the editors' words, ``None`` when unset."""
    labels: dict[str, str | None] = {}
    for name in RULES:
        rule = getattr(limits or TimeRangeLimits(), name)
        labels[name] = None if rule is None else describe_rule_value(name, rule)
    return labels


def global_limits_payload() -> dict[str, Any]:
    """
    The global policy, a display label per rule (``None`` when unset), the same
    in the editors' words (``value_labels``) and the time grains a rule may use.
    """
    global_limits = load_global_limits()
    display_labels: dict[str, str | None] = {}
    for name in RULES:
        rule = getattr(global_limits or TimeRangeLimits(), name)
        display_labels[name] = (
            None
            if rule is None
            else _describe_limit(Constraint("global", rule.quantity, rule.time_grain))
        )
    return {
        "schema_version": 1,
        "revision": 0,
        "policy": policy_as_dict(global_limits),
        "display_labels": display_labels,
        "value_labels": value_labels(global_limits),
        "eligible_time_grains": eligible_time_grain_options(),
    }


def _can_read_dashboard_dataset(dataset: SqlaTable, dashboard: Dashboard) -> bool:
    """Use member-chart guest grants while preserving standalone user access."""
    if not security_manager.is_guest_user():
        return security_manager.can_access_datasource(dataset)
    return any(
        chart.datasource_id == dataset.id
        and chart.datasource_type == dataset.type
        and security_manager.can_access_dashboard_chart_labels(dashboard, chart)
        for chart in dashboard.slices
    )


def _readable_dataset_limits(
    dashboard: Dashboard,
) -> Iterator[
    tuple[SqlaTable, TimeRangeLimits | None, TimeRangeLimitsUnavailableError | None]
]:
    """
    The dashboard's datasets the user can read, by ID, each with its policy or
    the error its policy failed to load with.
    """
    from superset.connectors.sqla.models import SqlaTable

    tables = sorted(
        (ds for ds in dashboard.datasources if isinstance(ds, SqlaTable)),
        key=attrgetter("id"),
    )
    for table in tables:
        if not _can_read_dashboard_dataset(table, dashboard):
            continue
        try:
            limits = load_dataset_limits(table)
        except TimeRangeLimitsUnavailableError as ex:
            yield table, None, ex
            continue
        yield table, limits, None


def readable_dataset_policies(
    dashboard: Dashboard,
) -> list[tuple[str, TimeRangeLimits]]:
    """
    The dashboard's datasets the user can read that set a policy, by ID, with
    their names, as the dashboard limits GET lists them. A dataset whose policy
    can't be loaded is left out.
    """
    return [
        (table.table_name, limits)
        for table, limits, _error in _readable_dataset_limits(dashboard)
        if limits is not None
    ]


def _outranked_rules_removed(
    limits: TimeRangeLimits | None,
    *,
    earlier: TimeRangeLimits | None,
    later: TimeRangeLimits | None,
) -> TimeRangeLimits | None:
    """
    ``limits`` without the rules that can never be the one that binds, given an
    ``earlier`` and a ``later`` level that apply to every chart ``limits`` does.
    A tie keeps the earlier level, so a rule goes when an earlier rule is never
    longer or a later rule is always shorter. ``None`` when no rule is left.
    """
    if limits is None:
        return None

    def outranked(rule: str, value: Rule) -> bool:
        before = getattr(earlier or TimeRangeLimits(), rule)
        after = getattr(later or TimeRangeLimits(), rule)
        return (before is not None and never_longer(before, value)) or (
            after is not None and always_shorter(after, value)
        )

    kept = dataclasses.replace(
        limits,
        **{
            rule: None
            for rule in RULES
            if (value := getattr(limits, rule)) is not None and outranked(rule, value)
        },
    )
    return None if kept == TimeRangeLimits() else kept


def notice_with_limits_text(
    notice: dict[str, str] | None,
    global_limits: TimeRangeLimits | None,
    now: datetime,
) -> dict[str, str] | None:
    """An editor notice with the global limits in words, e.g. "up to 90 days"."""
    if notice is None:
        return None
    try:
        limits = resolve_time_range_limits([("global", global_limits)], now)
    except TimeRangeLimitsInvalidError:
        limits = None
    text = describe_limit_parts(limits, None, midnight(now)) if limits else ""
    return {**notice, "limits_text": text}


def dashboard_limits_payload(
    dashboard: Dashboard, now: datetime, *, keep_for_level_editor: bool = True
) -> dict[str, Any]:
    """
    The global and dashboard policies, what they enforce together, the policies
    of the dashboard's chart datasets that set one, the server's time zone and
    the time grains a rule may use.

    An embedded guest gets only what its dashboard's checks use: the global,
    dashboard and dataset rules that can bind, and the time zone.
    """
    from superset.time_range_limits.notice import editor_notice

    global_limits = load_global_limits()
    dashboard_limits = checked_policy(
        "dashboard",
        stored_limits(dashboard.json_metadata),
        lambda: load_level(dashboard.json_metadata, "Dashboard json_metadata"),
    )
    guest = security_manager.is_guest_user()
    datasets = []
    for table, limits, error in _readable_dataset_limits(dashboard):
        if error is not None:
            datasets.append(
                {
                    "id": table.id,
                    "name": table.table_name,
                    "policy": None,
                    "error": without_stored_value(
                        error.error, keep_for_level_editor=keep_for_level_editor
                    ).to_dict(),
                }
            )
            continue
        if guest:
            limits = _outranked_rules_removed(
                limits, earlier=global_limits, later=dashboard_limits
            )
        if limits is not None:
            datasets.append(
                {
                    "id": table.id,
                    "name": table.table_name,
                    "policy": policy_as_dict(limits),
                }
            )
    if guest:
        return {
            "schema_version": 1,
            "global": policy_as_dict(
                _outranked_rules_removed(
                    global_limits, earlier=None, later=dashboard_limits
                )
            ),
            "dashboard": policy_as_dict(
                _outranked_rules_removed(
                    dashboard_limits, earlier=global_limits, later=None
                )
            ),
            "datasets": datasets,
            "timezone": server_timezone(now),
        }
    effective = {
        rule: effective_rule(
            getattr(global_limits or TimeRangeLimits(), rule),
            getattr(dashboard_limits or TimeRangeLimits(), rule),
        )
        for rule in RULES
    }
    return {
        "schema_version": 1,
        "global_revision": 0,
        "global": policy_as_dict(global_limits),
        "global_value_labels": value_labels(global_limits),
        "dashboard": policy_as_dict(dashboard_limits),
        "effective": {
            "active": any(item["constraints"] for item in effective.values()),
            **effective,
        },
        "needs_review": needs_review(global_limits, dashboard_limits),
        "datasets": datasets,
        "timezone": server_timezone(now),
        "eligible_time_grains": eligible_time_grain_options(),
        "allowed_time_grains": allowed_time_grains(global_limits),
        "time_grain_labels": time_grain_labels(),
        "editor_notice": notice_with_limits_text(
            editor_notice(dashboard, global_limits), global_limits, now
        ),
    }


def dataset_limits_payload(table: SqlaTable) -> dict[str, Any]:
    """
    The global and dataset policies, the dataset rules the global one overrides
    and the time grains a rule may use.
    """
    global_limits = load_global_limits()
    dataset_limits = load_dataset_limits(table)
    return {
        "schema_version": 1,
        "global_revision": 0,
        "global": policy_as_dict(global_limits),
        "global_value_labels": value_labels(global_limits),
        "dataset": policy_as_dict(dataset_limits),
        "needs_review": needs_review(global_limits, dataset_limits, "dataset"),
        "eligible_time_grains": eligible_time_grain_options(),
        "allowed_time_grains": allowed_time_grains(global_limits),
        "time_grain_labels": time_grain_labels(),
    }


def explore_limits_payload(datasource: Explorable, now: datetime) -> dict[str, Any]:
    """
    The global policy, the policy of the dataset Explore opened, and the server's
    time zone.
    """
    from superset.connectors.sqla.models import SqlaTable

    return {
        "schema_version": 1,
        "global": policy_as_dict(load_global_limits()),
        "dataset": (
            policy_as_dict(load_dataset_limits(datasource))
            if isinstance(datasource, SqlaTable)
            else None
        ),
        "timezone": server_timezone(now),
    }


def check_restored_limits(
    restored: str | None,
    live: str | None,
    level: str,
    prefix: str,
    *,
    keep_unchanged_units: bool = False,
) -> None:
    """
    Raise ``TimeRangeLimitsRestoreError`` when the ``restored`` JSON text
    (dashboard ``json_metadata`` or dataset ``extra``) has a bad policy, or one
    looser than the global policy unless unchanged from the ``live`` text read
    under the row lock. With ``keep_unchanged_units``, a rule equal to the live
    one keeps a unit removed since, as a dashboard update does. Raises
    ``TimeRangeLimitsUnavailableError`` as ``check_stricter_than_global`` does.
    Checks nothing while the feature flag is off: the user sends no value, so
    there is no shape check to keep.
    """
    if not feature_flag_manager.is_feature_enabled(FEATURE_FLAG):
        return
    from superset.commands.exceptions import TimeRangeLimitsRestoreError

    stored = stored_limits(live)
    shape, errors, _policy = policy_errors(
        lambda: load_level(restored, prefix, stored if keep_unchanged_units else None),
        stored,
        level,
        prefix,
    )
    if shape or errors:
        raise TimeRangeLimitsRestoreError(exceptions=[ValidationError(shape or errors)])
