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
"""The limits editors' words, field errors and effective rules, from the server."""

from __future__ import annotations

from datetime import datetime

import pytest
from pytest_mock import MockerFixture

from superset.time_range_limits.policy import (
    _effective_constraints as effective_constraints,
    _review_note as review_note,
    _stricter_than as stricter_than,
    allowed_time_grains,
    Constraint,
    describe_rule_value,
    editor_effective,
    editor_field_errors,
    needs_review,
    notice_with_limits_text,
    Rule,
    stricter_datasets,
    TimeRangeLimits,
)

ZERO_WINDOW = "Earliest start and latest end can't both be 0: no time range would fit."


def rule(quantity: int, time_grain: str) -> Rule:
    return Rule(quantity, time_grain)


def limits(
    span: Rule | None = None,
    back: Rule | None = None,
    forward: Rule | None = None,
) -> TimeRangeLimits:
    return TimeRangeLimits(max_span=span, max_look_back=back, max_look_forward=forward)


@pytest.mark.parametrize(
    "name, value, label",
    [
        ("max_span", rule(1, "P1Y"), "1 year"),
        ("max_span", rule(2, "P3M"), "2 quarters"),
        ("max_look_back", rule(2, "P1Y"), "2 years ago"),
        ("max_look_back", rule(0, "P1D"), "Today"),
        ("max_look_back", rule(0, "PT1H"), "Now"),
        ("max_look_forward", rule(1, "P1W"), "1 week from now"),
        ("max_look_forward", rule(0, "P1W"), "Today"),
        ("max_look_forward", rule(0, "PT30M"), "Now"),
        ("max_span", rule(30, "PT1M"), "30 minutes"),
    ],
)
def test_describe_rule_value(name: str, value: Rule, label: str) -> None:
    assert describe_rule_value(name, value) == label


@pytest.mark.parametrize(
    "name, value, limit, expected",
    [
        ("max_span", rule(13, "P1W"), rule(12, "P1W"), ("quantity", "12 weeks")),
        ("max_span", rule(366, "P1D"), rule(1, "P1Y"), ("quantity", "1 year")),
        ("max_look_back", rule(49, "PT1H"), rule(2, "P1D"), ("quantity", "2 days ago")),
        ("max_look_back", rule(48, "PT1H"), rule(2, "P1D"), None),
        (
            "max_look_back",
            rule(1, "P1D"),
            rule(6, "PT1H"),
            ("time_grain", "6 hours ago"),
        ),
        (
            "max_look_forward",
            rule(7, "PT1H"),
            rule(6, "PT1H"),
            ("quantity", "6 hours from now"),
        ),
        ("max_span", rule(90, "P1D"), rule(1, "P1Y"), None),
        ("max_span", rule(900, "P1Y"), None, None),
        ("max_look_back", rule(3, "P1Y"), rule(2, "P1Y"), ("quantity", "2 years ago")),
        (
            "max_look_forward",
            rule(2, "P1W"),
            rule(1, "P1W"),
            ("quantity", "1 week from now"),
        ),
        ("max_look_forward", rule(1, "P1D"), rule(0, "P1D"), ("quantity", "Today")),
        ("max_span", rule(3, "P3M"), rule(2, "P3M"), ("quantity", "2 quarters")),
    ],
)
def test_editor_field_errors_looser_than_global(
    name: str,
    value: Rule,
    limit: Rule | None,
    expected: tuple[str, str] | None,
) -> None:
    errors = editor_field_errors(limits(**{_KEYS[name]: value}), None, None)
    if limit is not None:
        errors = editor_field_errors(
            limits(**{_KEYS[name]: value}), None, limits(**{_KEYS[name]: limit})
        )
    if expected is None:
        assert errors == {}
    else:
        field, label = expected
        assert errors == {f"{name}.{field}": LOOSER[name].format(label)}


_KEYS = {"max_span": "span", "max_look_back": "back", "max_look_forward": "forward"}
LOOSER = {
    "max_span": "Can't be longer than the admin limit ({})",
    "max_look_back": "Can't be earlier than the admin limit ({})",
    "max_look_forward": "Can't be later than the admin limit ({})",
}


def test_editor_field_errors_skip_unchanged_rules_and_no_policy() -> None:
    stored = {
        "schema_version": 1,
        "max_span": {"quantity": 60, "time_grain": "P1D"},
        "max_look_back": None,
        "max_look_forward": None,
    }
    global_limits = limits(span=rule(30, "P1D"))

    assert (
        editor_field_errors(limits(span=rule(60, "P1D")), stored, global_limits) == {}
    )
    assert editor_field_errors(None, stored, global_limits) == {}


def test_editor_field_errors_zero_window() -> None:
    zero = rule(0, "P1D")

    assert editor_field_errors(limits(back=zero, forward=zero), None, None) == {
        "max_look_forward.quantity": ZERO_WINDOW
    }
    assert editor_field_errors(
        limits(back=rule(3, "P1M"), forward=rule(0, "PT1H")),
        None,
        limits(back=zero),
    ) == {
        "max_look_back.quantity": "Can't be earlier than the admin limit (Today)",
        "max_look_forward.quantity": ZERO_WINDOW,
    }
    assert (
        editor_field_errors(limits(forward=rule(1, "P1D")), None, limits(back=zero))
        == {}
    )
    assert editor_field_errors(limits(forward=zero), None, None) == {}


@pytest.mark.parametrize(
    "global_rule, dashboard_rule, label, sources",
    [
        (rule(1, "P1Y"), rule(90, "P1D"), "90 days", ["dashboard"]),
        (rule(1, "P1Y"), rule(12, "P1M"), "1 year", ["global"]),
        (rule(2, "P1D"), rule(48, "PT1H"), "48 hours", ["dashboard"]),
        (
            rule(2, "P1D"),
            rule(49, "PT1H"),
            "2 days and 49 hours; both enforced",
            ["global", "dashboard"],
        ),
        (
            rule(3, "P1M"),
            rule(90, "P1D"),
            "3 months and 90 days; both enforced",
            ["global", "dashboard"],
        ),
        (rule(2, "P1M"), rule(9, "P1W"), "2 months", ["global"]),
        (rule(12, "P1W"), rule(9, "P1W"), "9 weeks", ["dashboard"]),
        (rule(12, "P1M"), rule(6, "P1M"), "6 months", ["dashboard"]),
        (rule(3, "P1M"), rule(1, "P1M"), "1 month", ["dashboard"]),
        (None, rule(90, "P1D"), "90 days", ["dashboard"]),
        (rule(12, "P1W"), None, "12 weeks", ["global"]),
        (None, None, "No limit", []),
        (rule(1, "P3M"), rule(3, "P1M"), "1 quarter", ["global"]),
        (rule(6, "PT1H"), rule(24, "PT15M"), "6 hours", ["global"]),
        (
            rule(1, "P1M"),
            rule(30, "P1D"),
            "1 month and 30 days; both enforced",
            ["global", "dashboard"],
        ),
        (rule(1, "P0.25Y"), rule(1, "P3M"), "1 quarter", ["global"]),
        (rule(2, "PT0.5H"), rule(1, "PT1H"), "60 minutes", ["global"]),
    ],
)
def test_editor_effective_span(
    global_rule: Rule | None,
    dashboard_rule: Rule | None,
    label: str,
    sources: list[str],
) -> None:
    effective = editor_effective(
        limits(span=global_rule), limits(span=dashboard_rule), "dashboard"
    )["max_span"]

    assert effective["label"] == label
    assert [item["source"] for item in effective["constraints"]] == sources


def test_editor_effective_words_each_rule() -> None:
    effective = editor_effective(
        limits(back=rule(2, "P1Y"), forward=rule(1, "P1W")),
        limits(forward=rule(0, "P1D")),
        "dataset",
    )

    assert {name: item["label"] for name, item in effective.items()} == {
        "max_span": "No limit",
        "max_look_back": "2 years ago",
        "max_look_forward": "Today",
    }
    assert effective["max_look_forward"]["constraints"] == [
        {"source": "dataset", "quantity": 0, "time_grain": "P1D"}
    ]
    assert (
        editor_effective(
            limits(back=rule(2, "P1D")), limits(back=rule(49, "PT1H")), "dashboard"
        )["max_look_back"]["label"]
        == "2 days ago and 49 hours ago; both enforced"
    )


def test_effective_constraints() -> None:
    def as_dicts(items: list[Constraint]) -> list[dict[str, object]]:
        return [{"source": item.source, **item.as_dict()} for item in items]

    assert as_dicts(
        effective_constraints(rule(1, "P1Y"), rule(90, "P1D"), "dashboard")
    ) == [{"source": "dashboard", "quantity": 90, "time_grain": "P1D"}]
    assert as_dicts(
        effective_constraints(rule(3, "P1M"), rule(90, "P1D"), "dashboard")
    ) == [
        {"source": "global", "quantity": 3, "time_grain": "P1M"},
        {"source": "dashboard", "quantity": 90, "time_grain": "P1D"},
    ]
    assert as_dicts(effective_constraints(None, rule(4, "P1W"), "dataset")) == [
        {"source": "dataset", "quantity": 4, "time_grain": "P1W"}
    ]
    assert effective_constraints(None, None, "dashboard") == []


@pytest.mark.parametrize(
    "value, limit, expected",
    [
        (rule(4, "P1W"), rule(90, "P1D"), True),
        (rule(90, "P1D"), rule(90, "P1D"), False),
        (rule(12, "P1M"), rule(1, "P1Y"), False),
        (rule(120, "P1D"), rule(90, "P1D"), False),
        (rule(48, "PT1H"), rule(90, "P1D"), True),
        (rule(90, "P1D"), rule(48, "PT1H"), False),
        (rule(3, "P1M"), rule(90, "P1D"), None),
        (rule(90, "P1D"), rule(3, "P1M"), None),
    ],
)
def test_stricter_than(value: Rule, limit: Rule, expected: bool | None) -> None:
    assert (
        stricter_than(value, Constraint("dashboard", limit.quantity, limit.time_grain))
        is expected
    )


def test_stricter_datasets() -> None:
    datasets = [
        ("Calls", limits(span=rule(4, "P1W"))),
        ("Equal", limits(span=rule(90, "P1D"))),
        ("Looser", limits(span=rule(120, "P1D"))),
        ("Hours", limits(span=rule(48, "PT1H"), back=rule(1, "P1W"))),
        ("Unset", limits()),
    ]
    global_limits = limits(span=rule(3, "P1M"))

    assert stricter_datasets(datasets, global_limits, limits(span=rule(90, "P1D"))) == [
        "Calls: Longest range 4 weeks",
        "Hours: Longest range 48 hours · Earliest start 1 week ago",
    ]
    assert stricter_datasets(datasets, global_limits, None) == [
        "Calls: Longest range 4 weeks",
        "Equal: Longest range 90 days (both limits apply)",
        "Hours: Longest range 48 hours · Earliest start 1 week ago",
    ]
    assert (
        stricter_datasets(
            [("Wide", limits(span=rule(1, "P1Y")))], limits(span=rule(4, "P1W")), None
        )
        == []
    )


@pytest.mark.parametrize("level", ["dashboard", "dataset"])
def test_review_notes(level: str) -> None:
    assert [
        review_note(value, limit, level)
        for value, limit in (
            (rule(2, "P1M"), rule(30, "P1D")),
            (rule(48, "PT1H"), rule(2, "P1D")),
            (rule(90, "P1D"), rule(3, "P1M")),
        )
    ] == [
        "Your admin's limit (30 days) is stricter than 2 months, so 30 days applies.",
        f"Your admin's limit (2 days) and this {level}'s limit (48 hours) both apply.",
        f"Your admin's limit (3 months) and this {level}'s limit (90 days) both apply.",
    ]


@pytest.mark.parametrize("level", ["dashboard", "dataset"])
def test_needs_review_items_carry_the_note(level: str) -> None:
    global_limits = limits(span=rule(30, "P1D"), forward=rule(3, "P1M"))
    stored = limits(span=rule(2, "P1M"), forward=rule(90, "P1D"))

    assert needs_review(global_limits, stored, level) == [
        {
            "rule": "max_span",
            "reason": "LOOSER_THAN_GLOBAL",
            "note": "Your admin's limit (30 days) is stricter than 2 months, so "
            "30 days applies.",
        },
        {
            "rule": "max_look_forward",
            "reason": "LOOSER_THAN_GLOBAL",
            "note": f"Your admin's limit (3 months) and this {level}'s limit "
            "(90 days) both apply.",
        },
    ]


@pytest.mark.parametrize(
    "global_rule, expected",
    [
        (rule(1, "P1Y"), "all"),
        (rule(6, "PT1H"), "sub_day"),
        (None, "all"),
    ],
)
def test_allowed_time_grains(global_rule: Rule | None, expected: str) -> None:
    from superset.time_range_limits.policy import eligible_time_grain_options

    options = eligible_time_grain_options()
    allowed = allowed_time_grains(limits(span=global_rule))

    assert allowed["max_look_back"] == options
    assert allowed["max_look_forward"] == options
    if expected == "all":
        assert allowed["max_span"] == options
    else:
        assert allowed["max_span"]
        assert all(option["value"].startswith("PT") for option in allowed["max_span"])
        assert allowed["max_span"] == [
            option for option in options if option["value"].startswith("PT")
        ]


def test_notice_with_limits_text() -> None:
    now = datetime(2026, 5, 13, 10, 30)
    notice = {"kind": "global_changed"}
    global_limits = limits(span=rule(1, "P1Y"), back=rule(2, "P1Y"))

    assert notice_with_limits_text(notice, global_limits, now) == {
        "kind": "global_changed",
        "limits_text": "up to 1 year, within the last 2 years",
    }
    assert notice_with_limits_text(None, global_limits, now) is None
    assert notice_with_limits_text(notice, None, now) == {
        "kind": "global_changed",
        "limits_text": "",
    }


def test_global_payload_value_labels(mocker: MockerFixture) -> None:
    from flask import current_app

    from superset.time_range_limits.policy import global_limits_payload

    mocker.patch.dict(
        current_app.config,
        {
            "TIME_RANGE_LIMITS_GLOBAL": {
                "schema_version": 1,
                "max_span": {"quantity": 1, "time_grain": "P1Y"},
                "max_look_back": {"quantity": 0, "time_grain": "P1D"},
                "max_look_forward": None,
            }
        },
    )

    payload = global_limits_payload()

    assert payload["value_labels"] == {
        "max_span": "1 year",
        "max_look_back": "Today",
        "max_look_forward": None,
    }
    assert payload["display_labels"]["max_span"] == "1 year"


def test_dataset_payload_global_value_labels(mocker: MockerFixture) -> None:
    from superset.time_range_limits import policy

    mocker.patch.object(
        policy,
        "load_global_limits",
        return_value=limits(back=rule(13, "P1M"), forward=rule(0, "P1D")),
    )
    mocker.patch.object(
        policy, "load_dataset_limits", return_value=limits(span=rule(30, "P1D"))
    )
    mocker.patch.object(policy, "eligible_time_grain_options", return_value=[])
    mocker.patch.object(policy, "time_grain_labels", return_value={})

    payload = policy.dataset_limits_payload(mocker.MagicMock())

    assert payload["global_value_labels"] == {
        "max_span": None,
        "max_look_back": "13 months ago",
        "max_look_forward": "Today",
    }


def test_unit_repair_details_carry_global_labels_and_allowed_units(
    mocker: MockerFixture,
) -> None:
    from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
    from superset.time_range_limits import policy

    global_limits = limits(span=rule(90, "P1D"), forward=rule(6, "PT1H"))
    mocker.patch.object(policy, "_edits_level", return_value=True)
    mocker.patch.object(policy, "load_global", return_value=global_limits)
    dashboard = mocker.MagicMock(
        json_metadata=(
            '{"time_range_limits": {"schema_version": 1, '
            '"max_span": {"quantity": 3, "time_grain": "PT1H-old"}, '
            '"max_look_back": null, "max_look_forward": null}}'
        )
    )
    error = SupersetError(
        message="Time range limits could not be verified. Retry the request.",
        error_type=SupersetErrorType.TIME_RANGE_LIMIT_ERROR,
        level=ErrorLevel.ERROR,
        extra={
            "reason_code": "POLICY_UNAVAILABLE",
            "source": "dashboard",
            "field": "max_span.time_grain",
            "value": "PT1H-old",
        },
    )

    extra = policy.with_unit_repair_details(error, dashboard).extra or {}

    assert extra["global_value_labels"] == {
        "max_span": "90 days",
        "max_look_back": None,
        "max_look_forward": "6 hours from now",
    }
    assert extra["allowed_time_grains"] == allowed_time_grains(global_limits)
    allowed_forward = extra["allowed_time_grains"]["max_look_forward"]
    assert allowed_forward != extra["eligible_time_grains"]


@pytest.mark.parametrize("level", ["dashboard", "dataset"])
@pytest.mark.parametrize(
    "field, quantity, grain, expected",
    [
        ("max_span", 2, "P1W", "longest range must be 2 weeks or less."),
        (
            "max_look_back",
            2,
            "P1W",
            "earliest start can't be earlier than the admin limit (2 weeks ago).",
        ),
        (
            "max_look_forward",
            2,
            "P1W",
            "latest end can't be later than the admin limit (2 weeks from now).",
        ),
        (
            "max_look_back",
            0,
            "P1D",
            "earliest start can't be earlier than the admin limit (Today).",
        ),
        (
            "max_look_forward",
            0,
            "P1D",
            "latest end can't be later than the admin limit (Today).",
        ),
        (
            "max_look_back",
            0,
            "PT1H",
            "earliest start can't be earlier than the admin limit (Now).",
        ),
        (
            "max_look_forward",
            0,
            "PT1H",
            "latest end can't be later than the admin limit (Now).",
        ),
    ],
)
def test_validation_messages_use_relative_admin_bounds(
    mocker: MockerFixture,
    level: str,
    field: str,
    quantity: int,
    grain: str,
    expected: str,
) -> None:
    """Save validation describes endpoint bounds relative to the admin limit."""
    from superset.time_range_limits.policy import check_stricter_than_global

    mocker.patch(
        "superset.time_range_limits.policy.feature_flag_manager.is_feature_enabled",
        return_value=True,
    )
    mocker.patch(
        "superset.time_range_limits.policy.load_global",
        return_value=TimeRangeLimits(**{field: Rule(quantity, grain)}),
    )
    errors = check_stricter_than_global(
        TimeRangeLimits(**{field: Rule(quantity + 1, grain)}), stored=None, level=level
    )
    assert errors == {f"{field}.quantity": [f"{level.capitalize()} {expected}"]}


def test_duration_only_rule_formatter_is_removed() -> None:
    """The policy exposes the rule-aware formatter, not its unused predecessor."""
    from superset.time_range_limits import policy

    assert not hasattr(policy, "describe_rule")


def test_adjustment_docs_heading_matches_dashboard_sections() -> None:
    """Adjustment review is a subsection of the dashboard guide."""
    from pathlib import Path

    guide = (
        Path(__file__).resolve().parents[3]
        / "docs/docs/using-superset/creating-your-first-dashboard.mdx"
    ).read_text()
    assert "### Reviewing time range adjustments" in guide.splitlines()
    assert "## Reviewing time range adjustments" not in guide.splitlines()


@pytest.mark.parametrize(
    "field, label, grain, old_quantity, new_quantity, old_label, new_label",
    [
        ("max_span", "longest range", "P1W", 20, 10, "20 weeks", "10 weeks"),
        (
            "max_look_back",
            "earliest start",
            "P1Y",
            20,
            10,
            "20 years ago",
            "10 years ago",
        ),
        (
            "max_look_forward",
            "latest end",
            "P1W",
            40,
            8,
            "40 weeks from now",
            "8 weeks from now",
        ),
        ("max_look_back", "earliest start", "P1D", 1, 0, "1 day ago", "Today"),
        ("max_look_forward", "latest end", "PT1H", 1, 0, "1 hour from now", "Now"),
    ],
)
def test_adjustment_payload_and_summary_use_editor_values(
    field: str,
    label: str,
    grain: str,
    old_quantity: int,
    new_quantity: int,
    old_label: str,
    new_label: str,
) -> None:
    """Import/copy payloads and CLI/MCP summaries share editor value wording."""
    from superset.time_range_limits.adjustments import LIMIT, TimeRangeAdjustment
    from superset.time_range_limits.policy import value_labels

    adjustment = TimeRangeAdjustment(
        LIMIT,
        "Example",
        "Example",
        field,
        {"quantity": old_quantity, "time_grain": grain},
        {"quantity": new_quantity, "time_grain": grain},
    )
    payload = adjustment.as_dict()
    assert payload["old_label"] == old_label
    assert payload["new_label"] == new_label
    assert (
        payload["new_label"]
        == value_labels(TimeRangeLimits(**{field: Rule(new_quantity, grain)}))[field]
    )
    assert adjustment.describe() == (
        f'Dashboard "Example": {label} {old_label} → {new_label}'
    )
