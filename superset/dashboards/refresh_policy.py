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
"""Server-side checks for a dashboard's ``auto_refresh_policy``."""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from flask import current_app
from flask_babel import gettext as __, ngettext
from flask_babel.speaklater import LazyString

from superset import is_feature_enabled
from superset.utils import json

POLICY_KEY = "auto_refresh_policy"
MIN_KEY = "minimum_refresh_interval"
MAX_KEY = "maximum_refresh_interval"
SWITCH_KEYS = ("auto_refresh_allowed",)
BOUND_KEYS = (MIN_KEY, MAX_KEY)

DEFAULT_REFRESH_INTERVALS: list[float] = [
    0,
    10,
    30,
    60,
    300,
    1800,
    3600,
    21600,
    43200,
    86400,
]


@dataclass(frozen=True)
class RefreshPolicyError:
    """A field-level policy validation failure."""

    field: str
    code: str
    message: str


def stored_metadata(json_metadata: str | None) -> dict[str, Any]:
    """
    Read stored dashboard ``json_metadata`` the way ``Dashboard.params_dict``
    does, but read a value that isn't a JSON object (``null``, ``[]``, broken
    JSON) as an empty object. The refresh checks then treat such a dashboard as
    having no policy, so saves that leave its metadata alone behave as before.
    """
    # pylint: disable=import-outside-toplevel
    from superset.models.helpers import json_to_dict

    try:
        metadata = json_to_dict(json_metadata or "")
    except (TypeError, ValueError):
        return {}
    return metadata if isinstance(metadata, dict) else {}


def _to_seconds(value: Any) -> float | None:
    """Read finite, nonnegative numeric seconds from deployment configuration."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        seconds = float(value)
    except OverflowError:
        return None
    return seconds if math.isfinite(seconds) and seconds >= 0 else None


def _normalize_refresh_limit_seconds(value: Any) -> float:
    """Read the administrator minimum using the refresh frequency limit rules."""
    seconds = _to_seconds(value) or 0
    return seconds / 1000 if seconds >= 1000 and seconds % 1000 == 0 else seconds


def get_standard_refresh_intervals() -> list[float]:
    """
    Positive whole seconds from ``DASHBOARD_AUTO_REFRESH_INTERVALS``.

    Only numeric config entries are accepted. The server is authoritative;
    the frontend standard interval reader is more lenient.
    """
    configured = current_app.config.get("DASHBOARD_AUTO_REFRESH_INTERVALS")
    values: list[float] = []
    for entry in configured if isinstance(configured, (list, tuple)) else []:
        if not isinstance(entry, (list, tuple)) or len(entry) < 2:
            continue
        seconds = _to_seconds(entry[0])
        label = entry[1]
        if seconds is None or not isinstance(label, (str, LazyString)):
            continue
        if not str(label).strip() or seconds in values:
            continue
        values.append(seconds)
    return [
        value
        for value in values or DEFAULT_REFRESH_INTERVALS
        if value > 0 and float(value).is_integer()
    ]


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_finite_double(value: Any) -> bool:
    try:
        return math.isfinite(float(value))
    except OverflowError:
        return False


def _nested_pairs(left: Any, right: Any) -> list[tuple[Any, Any]] | None:
    """
    Pair the object values or array elements of two JSON values; ``None`` when
    they aren't containers of the same kind with the same keys or length.
    """
    if isinstance(left, dict) and isinstance(right, dict):
        if left.keys() != right.keys():
            return None
        return [(value, right[key]) for key, value in left.items()]
    if isinstance(left, list) and isinstance(right, list):
        if len(left) != len(right):
            return None
        return list(zip(left, right, strict=True))
    return None


def _walk_json(
    left: Any,
    right: Any,
    children: Callable[[Any, Any], list[tuple[Any, Any]] | None],
) -> bool:
    """
    Compare two JSON values one level at a time with ``children``, which returns
    ``None`` when a level differs, else the nested pairs still to compare. Nested
    values are walked with a stack, so deep nesting can't exhaust the recursion
    limit.
    """
    pending = [(left, right)]
    while pending:
        nested = children(*pending.pop())
        if nested is None:
            return False
        pending.extend(nested)
    return True


def _round_trip_children(incoming: Any, stored: Any) -> list[tuple[Any, Any]] | None:
    """Compare one level for ``same_json_value``."""
    if incoming is None and _is_number(stored):
        return None if _is_finite_double(stored) else []
    if isinstance(incoming, bool) or isinstance(stored, bool):
        return [] if type(incoming) is type(stored) and incoming == stored else None
    if _is_number(incoming) and _is_number(stored):
        try:
            equal = float(incoming) == float(stored)
        except OverflowError:
            equal = incoming == stored
        return [] if equal else None
    if isinstance(incoming, (dict, list)) or isinstance(stored, (dict, list)):
        return _nested_pairs(incoming, stored)
    return [] if type(incoming) is type(stored) and incoming == stored else None


def same_json_value(incoming: Any, stored: Any) -> bool:
    """
    Compare an incoming JSON value with a stored one the way a browser round trip
    leaves the stored one: booleans never equal numbers, numbers are equal when
    they are equal as doubles, and a stored number that isn't a finite double
    equals an incoming ``null``. Nested values are walked with a stack.
    """
    return _walk_json(incoming, stored, _round_trip_children)


def _json_children(left: Any, right: Any) -> list[tuple[Any, Any]] | None:
    """Compare one level for ``same_json_type_and_value``."""
    if isinstance(left, bool) or isinstance(right, bool):
        return [] if type(left) is type(right) and left == right else None
    if _is_number(left) and _is_number(right):
        return [] if left == right else None
    if isinstance(left, (dict, list)) or isinstance(right, (dict, list)):
        return _nested_pairs(left, right)
    return [] if type(left) is type(right) and left == right else None


def same_json_type_and_value(left: Any, right: Any) -> bool:
    """
    Compare two JSON values: booleans never equal numbers and numbers are equal
    when Python compares them equal, so ``1`` equals ``1.0``. Nested values are
    walked with a stack.
    """
    return _walk_json(left, right, _json_children)


def same_stored_policy(policy: Any, stored_policy: Any) -> bool:
    """
    Whether a write leaves the stored policy unchanged. A boolean turned into a
    number counts as a change. With the feature flag off a browser round trip
    doesn't.
    """
    if is_feature_enabled("AUTO_REFRESH_POLICY"):
        return same_json_type_and_value(policy, stored_policy)
    return same_json_value(policy, stored_policy)


def keep_stored_policy(metadata: dict[str, Any], stored_policy: Any) -> bool:
    """
    With the feature flag off, put the stored policy back into ``metadata`` when a
    write resends it in an equal JSON form, so a browser round trip doesn't change it.
    Returns whether the stored policy was put back.
    """
    if (
        not is_feature_enabled("AUTO_REFRESH_POLICY")
        and POLICY_KEY in metadata
        and same_json_value(metadata[POLICY_KEY], stored_policy)
    ):
        metadata[POLICY_KEY] = stored_policy
        return True
    return False


def merge_stored_policy(metadata: dict[str, Any], stored_policy: Any) -> bool:
    """
    With the feature flag on, fill the bounds a written policy leaves out from
    the stored policy, so a write that omits the limits keeps them and they are
    checked again. Only a bound sent as ``null`` clears it. The switch keeps
    its documented default, so ``{}`` still means allowed. Returns whether
    bounds were filled in.
    """
    policy = metadata.get(POLICY_KEY)
    if (
        not is_feature_enabled("AUTO_REFRESH_POLICY")
        or not isinstance(policy, dict)
        or not isinstance(stored_policy, dict)
    ):
        return False
    missing = {
        key: stored_policy[key]
        for key in BOUND_KEYS
        if key in stored_policy and key not in policy
    }
    if not missing:
        return False
    metadata[POLICY_KEY] = {**policy, **missing}
    return True


def refresh_settings_changed(
    metadata: dict[str, Any], stored_metadata: dict[str, Any]
) -> bool:
    """Compare effective policy and frequency with the stored refresh settings."""
    return not same_stored_policy(
        metadata.get(POLICY_KEY), stored_metadata.get(POLICY_KEY)
    ) or not same_json_type_and_value(
        metadata.get("refresh_frequency", 0),
        stored_metadata.get("refresh_frequency", 0),
    )


def log_refresh_policy_change(
    dashboard_id: int, old: Any, new: Any, source: str
) -> None:
    """Record a changed policy in the caller's transaction."""
    # pylint: disable=import-outside-toplevel
    from superset.extensions import db
    from superset.models.core import Log
    from superset.utils.core import get_user_id

    if not is_feature_enabled("AUTO_REFRESH_POLICY") or same_json_type_and_value(
        old, new
    ):
        return
    db.session.add(
        Log(
            action="dashboard_refresh_policy_changed",
            user_id=get_user_id(),
            dashboard_id=dashboard_id,
            json=json.dumps({"old": old, "new": new, "source": source}),
        )
    )


def _format_bound(seconds: int) -> str:
    """Format seconds in the largest exact translated unit."""
    if seconds % 3600 == 0:
        return ngettext("%(num)d hour", "%(num)d hours", seconds // 3600)
    if seconds % 60 == 0:
        return ngettext("%(num)d minute", "%(num)d minutes", seconds // 60)
    return ngettext("%(num)d second", "%(num)d seconds", seconds)


def _bound_seconds(bound: Any) -> int | None:
    """Read positive whole seconds from a policy bound."""
    if (
        not _is_number(bound)
        or bound < 1
        or (isinstance(bound, float) and not bound.is_integer())
    ):
        return None
    return int(bound)


def is_malformed_policy(policy: Any) -> bool:
    """
    Whether a policy has a shape ``check_refresh_policy`` always refuses: not an
    object, an unknown field, a switch that isn't a boolean, or a bound that
    isn't ``null`` or positive whole seconds. Values are never coerced, so
    ``"300"`` and ``"false"`` are malformed. ``None`` means no policy.
    """
    if policy is None:
        return False
    if not isinstance(policy, dict):
        return True
    for key, value in policy.items():
        if key in SWITCH_KEYS:
            if not isinstance(value, bool):
                return True
        elif key in BOUND_KEYS:
            if value is not None and _bound_seconds(value) is None:
                return True
        else:
            return True
    return False


def _prohibited_error() -> RefreshPolicyError:
    return RefreshPolicyError(
        "refresh_frequency",
        "auto_refresh_prohibited",
        __(
            "Auto-refresh isn't allowed on this dashboard. Set refresh "
            'frequency to "Don\'t refresh".'
        ),
    )


def _admin_minimum() -> tuple[float, str]:
    """The administrator's minimum refresh interval and the message refusing it."""
    refresh_limit = _normalize_refresh_limit_seconds(
        current_app.config.get("SUPERSET_DASHBOARD_PERIODICAL_REFRESH_LIMIT")
    )
    return refresh_limit, __(
        "The interval must be at least the administrator's minimum of %(interval)s.",
        interval=_format_bound(math.ceil(refresh_limit)),
    )


def _bounds_below_admin_minimum(policy: Any) -> list[RefreshPolicyError]:
    """
    One error per bound of a well-formed policy that allows auto-refresh and
    keeps a bound under the administrator's minimum, with the feature flag on.
    """
    if (
        not is_feature_enabled("AUTO_REFRESH_POLICY")
        or not isinstance(policy, dict)
        or is_malformed_policy(policy)
        or policy.get("auto_refresh_allowed") is False
    ):
        return []
    refresh_limit, limit_message = _admin_minimum()
    return [
        RefreshPolicyError(f"{POLICY_KEY}.{key}", "invalid_boundary", limit_message)
        for key in BOUND_KEYS
        if (seconds := _bound_seconds(policy.get(key))) is not None
        and seconds < refresh_limit
    ]


def check_refresh_policy(  # noqa: C901
    metadata: dict[str, Any],
    stored_policy: Any = None,
    stored_frequency: Any = None,
) -> list[RefreshPolicyError]:
    """
    Check the final dashboard metadata against its ``auto_refresh_policy``.

    Returns one error per field (the first failing rule wins); an empty list
    means valid. Without a policy nothing is checked. With the feature flag off
    only the shape of a policy that differs from ``stored_policy`` is checked.
    With the flag on, changed policies that allow auto-refresh are checked
    against the standard interval list and the administrator minimum. A default
    refresh frequency is checked against the administrator minimum when the
    policy or the frequency differs from ``stored_policy`` and
    ``stored_frequency``. A bound under the administrator minimum fails
    whenever the policy allows auto-refresh, changed or not.
    """
    shape_only = not is_feature_enabled("AUTO_REFRESH_POLICY")
    policy = metadata.get(POLICY_KEY)
    if policy is None or (shape_only and same_json_value(policy, stored_policy)):
        return []
    if not isinstance(policy, dict):
        return [
            RefreshPolicyError(
                POLICY_KEY,
                "invalid_policy",
                __(
                    "Auto-refresh policy must be an object with auto_refresh_allowed, "
                    "minimum_refresh_interval and "
                    "maximum_refresh_interval."
                ),
            )
        ]

    errors: dict[str, RefreshPolicyError] = {}

    def add(field: str, code: str, message: str) -> None:
        """Keep the first validation error for each field."""
        errors.setdefault(field, RefreshPolicyError(field, code, message))

    for key in policy:
        if key not in SWITCH_KEYS + BOUND_KEYS:
            add(f"{POLICY_KEY}.{key}", "invalid_policy", __("Unknown field."))
    for key in SWITCH_KEYS:
        if key in policy and not isinstance(policy[key], bool):
            add(f"{POLICY_KEY}.{key}", "invalid_policy", __("Must be true or false."))
    policy_shape_ok = not errors
    # an invalid switch counts as the default (allowed)
    allowed = policy.get("auto_refresh_allowed") is not False
    standard = get_standard_refresh_intervals()
    changed_policy = not shape_only and not same_json_type_and_value(
        policy, stored_policy
    )
    check_list = changed_policy and allowed
    refresh_limit, limit_message = _admin_minimum()

    valid: dict[str, int] = {}
    set_bounds = [key for key in BOUND_KEYS if policy.get(key) is not None]
    for key in set_bounds:
        field = f"{POLICY_KEY}.{key}"
        seconds = _bound_seconds(policy[key])
        if seconds is None:
            add(
                field,
                "invalid_boundary",
                __("Use a whole number of seconds."),
            )
        elif allowed and not shape_only and seconds < refresh_limit:
            add(field, "invalid_boundary", limit_message)
        elif check_list and seconds not in standard:
            add(
                field,
                "invalid_boundary",
                __(
                    "%(interval)s isn't a standard interval. Select one from the list.",
                    interval=_format_bound(seconds),
                ),
            )
        else:
            valid[key] = seconds
    if shape_only:
        return list(errors.values())

    minimum, maximum = valid.get(MIN_KEY), valid.get(MAX_KEY)
    if minimum is not None and maximum is not None and minimum > maximum:
        for key in BOUND_KEYS:
            add(
                f"{POLICY_KEY}.{key}",
                "minimum_greater_than_maximum",
                __(
                    "Shortest interval must be shorter than or equal to the "
                    "longest interval."
                ),
            )
    elif (
        allowed
        and len(valid) == len(set_bounds)
        and not any(
            (minimum is None or value >= minimum)
            and (maximum is None or value <= maximum)
            for value in standard
        )
    ):
        for field in [f"{POLICY_KEY}.{key}" for key in set_bounds] or [POLICY_KEY]:
            add(
                field,
                "no_standard_interval",
                __(
                    "No standard interval fits between the shortest and longest "
                    "interval. Widen the range."
                ),
            )

    if not policy_shape_ok:
        return list(errors.values())

    frequency = metadata.get("refresh_frequency", 0)
    field = "refresh_frequency"
    if (
        isinstance(frequency, bool)
        or not isinstance(frequency, (int, float))
        or frequency < 0
        or (isinstance(frequency, float) and not frequency.is_integer())
    ):
        add(
            field,
            "invalid_refresh_frequency",
            __("Refresh frequency must be 0 or a whole number of seconds."),
        )
    elif not allowed:
        if frequency != 0:
            prohibited = _prohibited_error()
            add(field, prohibited.code, prohibited.message)
    elif frequency > 0:
        if frequency not in standard:
            add(
                field,
                "custom_not_allowed",
                __("Refresh frequency must be one of the standard intervals."),
            )
        elif frequency < refresh_limit and (
            changed_policy or not same_json_type_and_value(frequency, stored_frequency)
        ):
            add(field, "below_minimum", limit_message)
        elif minimum is not None and frequency < minimum:
            add(
                field,
                "below_minimum",
                __(
                    "Refresh frequency must be %(minimum)s or greater.",
                    minimum=_format_bound(minimum),
                ),
            )
        elif maximum is not None and frequency > maximum:
            add(
                field,
                "above_maximum",
                __(
                    "Refresh frequency must be %(maximum)s or less.",
                    maximum=_format_bound(maximum),
                ),
            )
    return list(errors.values())


def check_refresh_policy_on_save(
    metadata: dict[str, Any], stored: dict[str, Any], submitted: dict[str, Any]
) -> list[RefreshPolicyError]:
    """Validate the effective pair, distinguishing submitted keys from inherited ones.

    An unrelated update may keep stale settings except for a prohibited or
    malformed policy with a nonzero default, or an active administrator minimum
    violation. Explicitly sending an empty range is invalid even on an echo.
    """
    policy = metadata.get(POLICY_KEY)
    if not is_feature_enabled("AUTO_REFRESH_POLICY"):
        return check_refresh_policy(metadata, stored.get(POLICY_KEY))
    if policy is None:
        return []
    frequency = metadata.get("refresh_frequency", 0)
    no_refresh = _is_number(frequency) and frequency == 0
    stored_policy = stored.get(POLICY_KEY)
    if not (
        no_refresh and same_json_type_and_value(policy, stored_policy)
    ) and refresh_settings_changed(metadata, stored):
        return check_refresh_policy(metadata, stored_policy)
    if is_malformed_policy(policy) or policy.get("auto_refresh_allowed") is False:
        return [] if no_refresh else [_prohibited_error()]

    errors = _bounds_below_admin_minimum(policy)
    refresh_limit, limit_message = _admin_minimum()
    if _is_number(frequency) and 0 < frequency < refresh_limit:
        errors.append(
            RefreshPolicyError("refresh_frequency", "below_minimum", limit_message)
        )
    if not errors and (
        POLICY_KEY in submitted
        or (
            "refresh_frequency" in submitted and _is_number(frequency) and frequency > 0
        )
    ):
        errors.extend(
            error
            for error in check_refresh_policy(metadata, stored_policy)
            if error.code == "no_standard_interval"
        )
    return errors


@dataclass(frozen=True)
class RefreshPolicyAdjustment:
    """A refresh setting a new dashboard must change to fit the admin's limits."""

    field: str
    old: int
    new: int

    def payload(self) -> dict[str, Any]:
        """The change as the API lists it."""
        return {
            "field": f"json_metadata.{self.field}",
            "old": self.old,
            "new": self.new,
        }

    def describe(self) -> str:
        """The change as text, e.g. "Longest interval: 6 hours → 1 hour"."""
        labels = {
            f"{POLICY_KEY}.{MIN_KEY}": __("Shortest interval"),
            f"{POLICY_KEY}.{MAX_KEY}": __("Longest interval"),
            "refresh_frequency": __("Default refresh frequency"),
        }
        old, new = _format_bound(self.old), _format_bound(self.new)
        return f"{labels[self.field]}: {old} → {new}"


@dataclass(frozen=True)
class FittedRefreshSettings:
    """Refresh settings moved within the admin's limits, and what changed."""

    settings: dict[str, Any]
    adjustments: list[RefreshPolicyAdjustment]


def _within(seconds: int, bounds: dict[str, int | None]) -> bool:
    minimum, maximum = bounds[MIN_KEY], bounds[MAX_KEY]
    return (minimum is None or seconds >= minimum) and (
        maximum is None or seconds <= maximum
    )


def fit_new_dashboard_refresh_settings(
    metadata: dict[str, Any],
) -> FittedRefreshSettings | None:
    """
    For a new dashboard whose refresh settings break only the administrator's
    limits (a bound or default refresh frequency that is no longer in the
    interval list or is under the administrator's minimum), the closest settings
    within those limits. A bound moves to the nearest allowed interval: up for a
    shortest interval and down for a longest one when such an interval exists,
    otherwise to the closest one. A default inside the dashboard's own bounds
    moves to the nearest allowed interval within the new bounds, longer first.
    ``None`` when nothing needs to change, the feature flag is off, or the
    settings also break the dashboard's own rules.
    """
    policy = metadata.get(POLICY_KEY)
    if (
        not is_feature_enabled("AUTO_REFRESH_POLICY")
        or not isinstance(policy, dict)
        or is_malformed_policy(policy)
        or policy.get("auto_refresh_allowed") is False
    ):
        return None
    refresh_limit = _normalize_refresh_limit_seconds(
        current_app.config.get("SUPERSET_DASHBOARD_PERIODICAL_REFRESH_LIMIT")
    )
    choices = sorted(
        int(seconds)
        for seconds in get_standard_refresh_intervals()
        if seconds >= refresh_limit
    )
    if not choices:
        return None

    bounds = {key: _bound_seconds(policy.get(key)) for key in BOUND_KEYS}
    fitted = dict(bounds)
    if (minimum := bounds[MIN_KEY]) is not None and minimum not in choices:
        fitted[MIN_KEY] = next((s for s in choices if s >= minimum), choices[-1])
    if (maximum := bounds[MAX_KEY]) is not None and maximum not in choices:
        floor = fitted[MIN_KEY] or 0
        fitted[MAX_KEY] = next(
            (s for s in reversed(choices) if floor <= s <= maximum),
            next((s for s in choices if s >= floor), choices[-1]),
        )
    adjustments = [
        RefreshPolicyAdjustment(f"{POLICY_KEY}.{key}", bound, fitted_bound)
        for key in BOUND_KEYS
        if (bound := bounds[key]) is not None
        and (fitted_bound := fitted[key]) is not None
        and fitted_bound != bound
    ]

    frequency = metadata.get("refresh_frequency", 0)
    fitted_frequency = frequency
    seconds = _bound_seconds(frequency)
    if seconds is not None and _within(seconds, bounds):
        allowed = [s for s in choices if _within(s, fitted)]
        if allowed and seconds not in allowed:
            fitted_frequency = next((s for s in allowed if s >= seconds), allowed[-1])
            adjustments.append(
                RefreshPolicyAdjustment("refresh_frequency", seconds, fitted_frequency)
            )
    if not adjustments:
        return None

    settings = {
        POLICY_KEY: {
            **policy,
            **{
                key: fitted[key]
                for key in BOUND_KEYS
                if bounds[key] is not None and fitted[key] != bounds[key]
            },
        },
        "refresh_frequency": fitted_frequency,
    }
    if check_refresh_policy({**metadata, **settings}):
        return None
    return FittedRefreshSettings(settings, adjustments)
