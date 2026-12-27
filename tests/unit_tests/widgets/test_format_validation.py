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
"""Widget format validation is shared by forms and Canvas operations."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

import pytest
from pydantic import ValidationError
from pytest_mock import MockerFixture

from superset.canvas.definition.ops import (
    apply_operations,
    checked_props,
    WidgetContentError,
)
from superset.canvas.definition.schemas import empty_definition
from superset.canvas.definition.validation import DefinitionValidationError
from superset.widgets.format_validation import (
    format_warnings,
    validate_template_formats,
)
from superset.widgets.registry import registry
from tests.unit_tests.canvas.fixtures import FakeResolver, ops


def chart_props(template: str) -> dict[str, Any]:
    """A literal format nested in a real ECharts widget's options."""
    return {
        "dataBinding": {"datasetId": 1, "metrics": ["amount"]},
        "echartsOptions": {
            "series": [{"label": {"formatter": {"$template": template}}}]
        },
    }


@pytest.mark.parametrize(
    "source",
    [
        '{{formatNumber value ",$,.2s"}}',
        '{{formatNumber value "bad format"}}',
        '{{formatDate value "MMM YYYY"}}',
        "{{formatDate value 'YYYY-MM-DD'}}",
        '{{formatDate value " "}}',
        '{{formatDate value "%Y %K"}}',
        '{{formatDate value "just literal text"}}',
        '{{formatDate value "MMM YYYY" literal=true}}',
        '{{formatNumber (default value 0) ",$,.2s"}}',
        '{{#if value}}{{formatDate value "DD/MM"}}{{/if}}',
        '{{default (formatDate value "DD/MM") "fallback"}}',
    ],
)
def test_invalid_helper_formats_have_a_property_path(source: str) -> None:
    """Nested formatter diagnostics survive both widget and operation boundaries."""
    props = chart_props(source)
    errors = registry["echarts"].validate_control_values(props)
    assert len(errors) == 1
    assert errors[0]["loc"] == [
        "echartsOptions",
        "series",
        "0",
        "label",
        "formatter",
        "$template",
    ]
    with pytest.raises(WidgetContentError) as exc:
        checked_props(registry["echarts"], props, None)
    assert list(exc.value.messages) == [
        "/props/echartsOptions/series/0/label/formatter/$template"
    ]
    assert "format" in errors[0]["message"]


@pytest.mark.parametrize(
    "source",
    [
        '{{formatNumber value "$,.2s"}}',
        '{{formatNumber value "SMART_NUMBER"}}',
        '{{formatNumber value "DURATION"}}',
        '{{formatNumber value ""}}',
        "{{formatNumber value}}",
        "{{formatNumber value numberPattern}}",
        "{{formatDate value datePattern}}",
        "{{formatDate value}}",
        '{{formatDate value ""}}',
        "{{formatDate value ''}}",
        '{{formatDate value "%b %Y"}}',
        '{{formatDate value "Month: %b %Y"}}',
        '{{formatDate value "{{!%Y}}"}}',
        '{{formatDate value "%%"}}',
        '{{formatDate value "local!%Y"}}',
        '{{formatDate value "smart_date"}}',
        '{{formatDate value "smart_date_verbose"}}',
        '{{formatDate value "smart_date_detailed"}}',
        '{{formatDate value " smart_date "}}',
        "MMM YYYY",
        '{{! {{formatDate value "MMM YYYY"}} }}',
        '{{!-- {{formatDate value "MMM YYYY"}} --}}',
        r'\{{formatDate value "MMM YYYY"}}',
        '{{{{raw}}}}{{formatDate value "MMM YYYY"}}{{{{/raw}}}}',
        '{{default value "{{formatDate value bad}}"}}',
        '{{default value "formatDate value MMM YYYY"}}',
        '{{formatNumber (default value 0) "$,.2s"}}',
        '{{default (formatDate value "%b %Y") "fallback"}}',
        '{{~formatDate value "%b %Y"~}}',
    ],
)
def test_supported_and_dynamic_templates_remain_valid(source: str) -> None:
    """Static checks do not claim to evaluate arbitrary Handlebars expressions."""
    validate_template_formats(source)
    assert registry["echarts"].validate_control_values(chart_props(source)) == []


@pytest.mark.parametrize("helper", ["formatDate", "formatNumber"])
def test_empty_format_means_the_default_like_an_omitted_one(helper: str) -> None:
    """An empty format resolves to the registry default, as an omitted one does."""
    for source in (f'{{{{{helper} value ""}}}}', f"{{{{{helper} value}}}}"):
        props = chart_props(source)
        props["chrome"] = {"tooltipTemplate": source}
        assert registry["echarts"].validate_control_values(props) == []
        assert checked_props(registry["echarts"], props, None) == props


def test_native_echarts_date_templates_are_not_d3_formats() -> None:
    """The native ECharts time dialect remains valid outside formatDate."""
    props = chart_props("{{value}}")
    props["echartsOptions"]["xAxis"] = {
        "type": "time",
        "axisLabel": {"formatter": "{MMM} {yyyy}"},
    }
    assert registry["echarts"].validate_control_values(props) == []


def test_chrome_template_is_validated_at_its_own_field() -> None:
    """The structured tooltip takes the same rules as raw $template options."""
    props = chart_props("{{value}}")
    props["chrome"] = {"tooltipTemplate": '{{formatDate value "MMM YYYY"}}'}
    errors = registry["echarts"].validate_control_values(props)
    assert errors[0]["loc"] == ["chrome", "tooltipTemplate"]
    assert "%b %Y" in errors[0]["message"]


@pytest.mark.parametrize(
    "spec,valid",
    [("$,.2s", True), (",.2f", True), ("SMART_NUMBER", True), (",$,.2s", False)],
)
def test_markdown_pipe_number_formats(spec: str, valid: bool) -> None:
    """Markdown's separate interpolation dialect also validates numeric formats."""
    errors = registry["markdown"].validate_control_values(
        {
            "content": "{{amount|" + spec + "}}",
            "dataBinding": {"datasetId": 1, "metrics": []},
        }
    )
    assert bool(errors) is not valid
    if errors:
        assert errors[0]["loc"] == ["content"]


@pytest.mark.parametrize(
    "source,warns",
    [
        ('${{formatNumber value "$,.2s"}}', True),
        ('${{formatNumber value ",.2s"}}', False),
        ('{{formatNumber value "$,.2s"}}', False),
        ('${{formatNumber value "$>10.2f"}}', False),
        ('Cost $ {{formatNumber value "$,.2s"}}', False),
        ("${{formatNumber value pattern}}", False),
        ('${{! formatNumber value "$,.2s"}}', False),
        (r'$\{{formatNumber value "$,.2s"}}', False),
    ],
)
def test_duplicate_currency_is_advisory_and_never_rewrites(
    source: str, warns: bool
) -> None:
    """A dollar fill character, comments and dynamic formats are not currency specs."""
    props = chart_props(source)
    original = deepcopy(props)
    assert bool(format_warnings("echarts", props)) is warns
    assert registry["echarts"].validate_control_values(props) == []
    assert props == original


def test_multiple_invalid_fields_keep_distinct_paths() -> None:
    """Array and dictionary paths identify every bad format without flattening."""
    with pytest.raises(ValidationError) as exc:
        validate_template_formats(
            {
                "xAxis": [
                    {
                        "axisLabel": {
                            "formatter": {
                                "$template": '{{formatDate value "MMM YYYY"}}'
                            }
                        }
                    }
                ],
                "tooltip": {"formatter": {"$template": '{{formatNumber value "bad"}}'}},
            }
        )
    assert [error["loc"] for error in exc.value.errors()] == [
        ("xAxis", 0, "axisLabel", "formatter", "$template"),
        ("tooltip", "formatter", "$template"),
    ]


@pytest.mark.parametrize("source", ["datasetId", "semanticViewId"])
def test_legacy_invalid_inline_formats_only_validate_changed_content(
    mocker: MockerFixture,
    source: str,
) -> None:
    """Unrelated inline edits preserve legacy formats; new invalid text is refused."""
    from superset.canvas.definition.ops import OperationError

    for check in ("unreadable_datasets", "unreadable_semantic_views"):
        mocker.patch(f"superset.canvas.definition.ops.{check}", return_value=set())
    doc = empty_definition()
    doc["root"]["children"] = ["note"]
    props = {
        "content": "{{amount|,$,.2s}}",
        "dataBinding": {source: 1, "metrics": []},
    }
    doc["nodes"]["note"] = {
        "widgetType": "markdown",
        "schemaVersion": registry["markdown"].schema_version,
        "props": props,
        "layout": {},
    }
    for operation in [
        {"op": "place", "id": "note", "layout": {"colSpan": 6}},
        {
            "op": "set_props",
            "id": "note",
            "props": {**props, "dataBinding": {source: 2, "metrics": []}},
        },
    ]:
        result, _ = apply_operations(
            doc,
            ops(operation),
            widget_types={"markdown": registry["markdown"]},
            resolver=FakeResolver(),
        )
        assert result["nodes"]["note"]["props"]["content"] == props["content"]
    for operation in [
        {
            "op": "set_props",
            "id": "note",
            "props": {**props, "content": "New {{amount|,$,.2s}}"},
        },
        {"op": "add", "widgetType": "markdown", "props": props},
    ]:
        with pytest.raises(
            (OperationError, DefinitionValidationError), match="/props/content"
        ):
            apply_operations(
                doc,
                ops(operation),
                widget_types={"markdown": registry["markdown"]},
                resolver=FakeResolver(),
            )


@pytest.mark.parametrize("operation", ["add", "set_props"])
def test_echarts_operations_refuse_formats_without_mutating_the_canvas(
    operation: str,
    mocker: MockerFixture,
) -> None:
    """Both content-widget write paths retain the nested formatter error path."""
    from superset.canvas.definition.ops import OperationError

    mocker.patch(
        "superset.canvas.definition.ops.unreadable_datasets", return_value=set()
    )
    doc = empty_definition()
    doc["root"]["children"] = ["chart"]
    doc["nodes"]["chart"] = {"widgetId": "echarts-1", "layout": {}}
    original = deepcopy(doc)
    resolver = FakeResolver()
    resolver.props["echarts-1"] = chart_props("{{value}}")
    change = {"op": operation, "props": chart_props('{{formatNumber value ",$,.2s"}}')}
    change.update(
        {"id": "chart"} if operation == "set_props" else {"widgetType": "echarts"}
    )
    with pytest.raises((OperationError, DefinitionValidationError)) as exc:
        apply_operations(
            doc,
            ops(change),
            widget_types={"echarts": registry["echarts"]},
            resolver=resolver,
        )
    assert "/props/echartsOptions/series/0/label/formatter/$template" in str(exc.value)
    assert doc == original


def test_chrome_and_markdown_duplicate_currency_warnings() -> None:
    """The structured tooltip and Markdown dialect reach the same preview lint."""
    assert format_warnings(
        "echarts", {"chrome": {"tooltipTemplate": '${{formatNumber value "$,.2s"}}'}}
    )[0].startswith("/props/chrome/tooltipTemplate:")
    assert format_warnings(
        "markdown",
        {
            "content": "${{amount|$,.2s}}",
            "dataBinding": {"datasetId": 1, "metrics": []},
        },
    )[0].startswith("/props/content:")
    assert format_warnings("markdown", {"content": "{{amount|$,.2s}}"}) == []


@pytest.mark.parametrize(
    "binding",
    [
        None,
        {},
        {"datasetId": 1, "metrics": []},
        {"semanticViewId": 4, "metrics": []},
    ],
)
def test_markdown_only_validates_active_numeric_pipes(
    binding: dict[str, Any] | None,
) -> None:
    """Unbound Markdown and string/date helper pipes are not number formats."""
    props = {"content": "Example {{amount|,$,.2s}}", "dataBinding": binding}
    # An empty binding is not valid controls, so use absent for its literal case.
    if binding == {}:
        props.pop("dataBinding")
    errors = registry["markdown"].validate_control_values(props)
    assert bool(errors) == bool(binding)
    assert bool(
        format_warnings("markdown", {**props, "content": "${{amount|$,.2s}}"})
    ) == bool(binding)
    for template in ("{{name|upper}}", "{{date|%Y}}", "{{value|unknown-helper}}"):
        assert (
            registry["markdown"].validate_control_values({**props, "content": template})
            == []
        )


@pytest.mark.parametrize("opening", ["{{!", "{{~!", "{{!--", "{{~!--"])
@pytest.mark.parametrize("strip_end", [False, True])
def test_whitespace_controlled_comments_are_not_formats(
    opening: str, strip_end: bool
) -> None:
    ending = (
        ("--" if opening.endswith("--") else "") + ("~" if strip_end else "") + "}}"
    )
    body = '(formatDate value "MMM YYYY")'
    if opening.endswith("--"):
        body += '${{formatNumber value "$,.2s"}}'
    source = opening + body + ending
    validate_template_formats(source)
    assert format_warnings("echarts", chart_props(source)) == []


@pytest.mark.parametrize("spec", ["%D", "%F", "%h", "%Y %D", "%_h"])
def test_unsupported_date_directives_are_rejected(spec: str) -> None:
    assert registry["echarts"].validate_control_values(
        chart_props('{{formatDate value "' + spec + '"}}')
    )


@pytest.mark.parametrize(
    "source",
    [
        "{{a|" + " " * 1_000_000,
        "{{a|b" * 200_000,
        "{{{{a}}}}" * 120_000,
        "{{~!--" + "{{" * 500_000,
        "{{value}}" * 120_000,
        "{{!-- comment --}}" * 60_000,
        # A quoted string that runs past every later `{{` to the end.
        '{{"\\"' * 200_000,
        "{{" + "[a" * 300_000,
        # Smaller, since coverage tracing slows this Python-level scan most;
        # rescanning the rest for each nested call still exceeds the budget here.
        "{{" + "formatNumber (" * 15_000 + "}}",
    ],
)
def test_megabyte_template_scans_have_bounded_runtime(source: str) -> None:
    """Unclosed delimiters must not pin a worker through regex backtracking."""
    from time import perf_counter

    from superset.widgets.format_validation import validate_markdown_formats

    start = perf_counter()
    validate_markdown_formats(source)
    validate_template_formats(source)
    format_warnings(
        "markdown", {"content": source, "dataBinding": {"datasetId": 1, "metrics": []}}
    )
    format_warnings("echarts", chart_props(source))
    # CI runs this in parallel workers under branch coverage, where even a linear
    # scan can take seconds; a quadratic or backtracking scan of these inputs
    # takes longer than the budget.
    assert perf_counter() - start < 10.0


def test_many_distinct_unknown_helpers_are_found_in_bounded_time() -> None:
    from time import perf_counter

    from superset.widgets.format_validation import template_errors

    source = "".join(f"{{{{helper{index} value}}}}" for index in range(40_000))
    start = perf_counter()
    errors = template_errors(source)
    # A generous limit, since the time varies a lot between CI runs. The next
    # test checks the name lookup without a clock.
    assert perf_counter() - start < 10.0
    assert len(errors) == 40_000


def test_unknown_helpers_does_not_compare_every_pair_of_names() -> None:
    from superset.widgets.format_validation import HelperCall, unknown_helpers

    comparisons = 0

    class CountedName(str):
        __hash__ = str.__hash__

        def __eq__(self, other: object) -> bool:
            nonlocal comparisons
            comparisons += 1
            return str.__eq__(self, other)

    names = [CountedName(f"helper{index}") for index in range(1_000)]
    calls = [HelperCall(name, 1, (), 0) for name in names]
    assert len(unknown_helpers(calls)) == 1_000
    # A lookup by hash compares almost nothing; a search of a list compares
    # each name with all the ones before it, about 500,000 times.
    assert comparisons < 10_000


def test_a_template_that_does_not_parse_is_not_checked_past_the_break() -> None:
    """Handlebars refuses a `{{` that opens nothing, so the widget reports the
    template instead of drawing it. The checks stop there rather than rescan
    the rest from every later `{{`."""
    source = '{{"unclosed {{formatDate value "MMM YYYY"}}'
    assert registry["echarts"].validate_control_values(chart_props(source)) == []
    assert registry["echarts"].validate_control_values(
        chart_props('{{formatDate value "MMM YYYY"}} {{"unclosed')
    )


def test_unchanged_format_exemption_does_not_skip_other_controls() -> None:
    previous = chart_props('{{formatDate value "MMM YYYY"}}')
    assert (
        registry["echarts"].validate_control_values(
            {**previous, "chrome": {"titleText": "Changed"}}, previous_values=previous
        )
        == []
    )
    assert registry["echarts"].validate_control_values(
        {**previous, "unknown": 1}, previous_values=previous
    )
    changed = chart_props('{{formatDate value "%D"}}')
    assert registry["echarts"].validate_control_values(
        changed, previous_values=previous
    )
    assert registry["echarts"].validate_control_values(previous)


def test_each_template_property_is_compared_independently() -> None:
    previous = chart_props('{{formatDate value "MMM YYYY"}}')
    previous["chrome"] = {"tooltipTemplate": '{{formatNumber value ",$,.2s"}}'}
    next_props = deepcopy(previous)
    next_props["chrome"]["tooltipTemplate"] = '{{formatNumber value ",.2f"}}'
    assert (
        registry["echarts"].validate_control_values(
            next_props, previous_values=previous
        )
        == []
    )
    next_props["echartsOptions"]["new"] = {"$template": '{{formatDate value "%F"}}'}
    errors = registry["echarts"].validate_control_values(
        next_props, previous_values=previous
    )
    assert [error["loc"] for error in errors] == [
        ["echartsOptions", "new", "$template"]
    ]


@pytest.mark.parametrize("widget_type", ["echarts", "markdown"])
def test_reads_normalize_saved_legacy_formats(widget_type: str) -> None:
    """Only the write boundary applies format rules; reads still parse props."""
    legacy: dict[str, Any] = (
        chart_props('{{formatDate value "MMM YYYY"}}')
        if widget_type == "echarts"
        else {"content": "{{amount|,$,.2s}}", "dataBinding": {"metrics": []}}
    )
    legacy["dataBinding"]["datasetId"] = "17"
    widget = registry[widget_type]

    assert widget.normalize_control_values(legacy)["dataBinding"]["datasetId"] == 17
    schema = widget.get_control_schema(legacy, None)
    assert schema["properties"]["dataBinding"]
    # The commit-time gate still rejects the format when nothing is grandfathered.
    assert widget.validate_control_values(legacy)


def test_extension_overrides_with_the_older_signature_keep_working() -> None:
    """The host passes saved props only to overrides that accept them."""
    from superset.widgets.format_validation import control_value_errors

    base = registry["echarts"]
    calls: list[dict[str, Any]] = []

    class Legacy(base):  # type: ignore[valid-type,misc]
        @classmethod
        def validate_control_values(
            cls, control_values: dict[str, Any] | None
        ) -> list[dict[str, Any]]:
            calls.append({"values": control_values})
            return []

    class Forwarding(base):  # type: ignore[valid-type,misc]
        @classmethod
        def validate_control_values(
            cls, control_values: dict[str, Any] | None, **kwargs: Any
        ) -> list[dict[str, Any]]:
            calls.append(kwargs)
            return super().validate_control_values(control_values, **kwargs)

    previous = chart_props('{{formatDate value "MMM YYYY"}}')
    props = {**previous, "chrome": {"titleText": "Changed"}}
    assert checked_props(Legacy, props, None, previous) == props
    assert control_value_errors(Forwarding, props, previous) == []
    assert calls == [{"values": props}, {"previous_values": previous}]


@pytest.mark.parametrize("widget_type", ["chart", "filter.time_range"])
def test_builtin_overrides_forward_previous_values(
    mocker: MockerFixture, widget_type: str
) -> None:
    """Built-in overrides keep the base signature, so saved props reach it."""
    from superset_core.widgets.base import Widget

    from superset.widgets.format_validation import control_value_errors

    calls: list[dict[str, Any]] = []
    error = {"loc": [], "message": "from the base"}

    def base(
        cls: type[Widget], control_values: dict[str, Any] | None, **kwargs: Any
    ) -> list[dict[str, Any]]:
        calls.append(kwargs)
        return [error]

    mocker.patch.object(Widget, "validate_control_values", classmethod(base))
    previous = {"title": "Saved"}

    errors = control_value_errors(registry[widget_type], {"title": "New"}, previous)

    assert errors == [error]
    assert calls == [{"previous_values": previous}]


def test_an_unchanged_template_that_moved_is_still_grandfathered() -> None:
    """Inserting a series shifts saved templates without changing them."""
    legacy = '{{formatDate value "MMM YYYY"}}'
    previous = chart_props(legacy)
    next_props = deepcopy(previous)
    series = next_props["echartsOptions"]["series"]
    series.insert(0, {"label": {"formatter": {"$template": "{{value}}"}}})
    assert (
        registry["echarts"].validate_control_values(
            next_props, previous_values=previous
        )
        == []
    )
    series[0]["label"]["formatter"]["$template"] = '{{formatDate value "%F"}}'
    errors = registry["echarts"].validate_control_values(
        next_props, previous_values=previous
    )
    assert [error["loc"] for error in errors] == [
        ["echartsOptions", "series", "0", "label", "formatter", "$template"]
    ]


def test_a_saved_widget_placed_and_edited_together_keeps_its_saved_formats(
    mocker: MockerFixture,
) -> None:
    """Saved props follow the widget, not the placement: a new placement of a
    saved widget renamed in the same operations keeps its legacy formats."""
    from superset.canvas.definition.ops import OperationError

    mocker.patch(
        "superset.canvas.definition.ops.unreadable_datasets", return_value=set()
    )
    resolver = FakeResolver()
    resolver.props["echarts-1"] = chart_props('{{formatDate value "MMM YYYY"}}')
    place = {"op": "add", "id": "chart", "widgetId": "echarts-1"}
    result, _ = apply_operations(
        empty_definition(),
        ops(place, {"op": "rename", "id": "chart", "name": "Renamed"}),
        widget_types={"echarts": registry["echarts"]},
        resolver=resolver,
    )
    assert result["nodes"]["chart"]["widgetId"] == "echarts-1"
    changed = chart_props('{{formatDate value "DD/MM"}}')
    with pytest.raises(
        (OperationError, DefinitionValidationError), match="/props/echartsOptions"
    ):
        apply_operations(
            empty_definition(),
            ops(place, {"op": "set_props", "id": "chart", "props": changed}),
            widget_types={"echarts": registry["echarts"]},
            resolver=resolver,
        )


def test_an_edit_through_a_removed_placement_is_still_checked(
    mocker: MockerFixture,
) -> None:
    """The widget an edit changed is saved even when the same operations remove
    the placement it was edited through, so its formats are checked anyway."""
    mocker.patch(
        "superset.canvas.definition.ops.unreadable_datasets", return_value=set()
    )
    doc = empty_definition()
    doc["root"]["children"] = ["chart"]
    doc["nodes"]["chart"] = {"widgetId": "echarts-1", "layout": {}}
    resolver = FakeResolver()
    resolver.props["echarts-1"] = chart_props("{{value}}")
    broken = chart_props('{{formatDate value "MMM YYYY"}}')
    remove = {"op": "remove", "id": "chart"}
    with pytest.raises(DefinitionValidationError, match="/nodes/chart/props") as exc:
        apply_operations(
            doc,
            ops({"op": "set_props", "id": "chart", "props": broken}, remove),
            widget_types={"echarts": registry["echarts"]},
            resolver=resolver,
        )
    assert exc.value.operation == 0
    resolver.props["echarts-1"] = broken
    unrelated = {**broken, "chrome": {"titleText": "Renamed"}}
    result, _ = apply_operations(
        doc,
        ops({"op": "set_props", "id": "chart", "props": unrelated}, remove),
        widget_types={"echarts": registry["echarts"]},
        resolver=resolver,
    )
    assert "chart" not in result["nodes"]
    # Placing a saved widget writes none of its props, so nothing is checked.
    apply_operations(
        doc,
        ops(
            {"op": "add", "id": "again", "widgetId": "echarts-1"},
            {"op": "remove", "id": "again"},
        ),
        widget_types={"echarts": registry["echarts"]},
        resolver=resolver,
    )
    # A draft keeps a new widget it no longer places, and can place it later.
    with pytest.raises(DefinitionValidationError, match="/nodes/fresh/props") as exc:
        apply_operations(
            doc,
            ops(
                {"op": "add", "id": "fresh", "widgetType": "echarts", "props": broken},
                {"op": "remove", "id": "fresh"},
            ),
            widget_types={"echarts": registry["echarts"]},
            resolver=resolver,
            keep_unplaced=True,
        )
    assert exc.value.operation == 0


def axis_props(template: str) -> dict[str, Any]:
    """A bar chart whose value axis formats its labels with ``template``."""
    props = chart_props("{{value}}")
    props["echartsOptions"]["yAxis"] = {
        "type": "value",
        "axisLabel": {"formatter": {"$template": template}},
    }
    return props


AXIS_TEMPLATE = ["echartsOptions", "yAxis", "axisLabel", "formatter", "$template"]


@pytest.mark.parametrize(
    "source,helper",
    [
        # Drew 'Missing helper: "divide"' on the axis instead of $K values.
        ("${{formatNumber (divide value 1000) ',.0f'}}K", "divide"),
        ("{{formatNumber (multiply value 100) '.1f'}}%", "multiply"),
        ("{{upper name}}", "upper"),
        ("{{#ifEquals value 1}}one{{/ifEquals}}", "ifEquals"),
        ("{{shout name=true}}", "shout"),
    ],
)
def test_an_unknown_template_helper_is_refused(source: str, helper: str) -> None:
    """A helper the renderer does not have would draw its error, not the value."""
    errors = registry["echarts"].validate_control_values(axis_props(source))
    assert [error["loc"] for error in errors] == [AXIS_TEMPLATE]
    assert f"'{helper}'" in errors[0]["message"]
    assert "formatNumber" in errors[0]["message"]


@pytest.mark.parametrize(
    "source",
    [
        "{{#each items}}{{seriesName}}: {{value}}\n{{/each}}",
        "{{#if value}}yes{{else}}no{{/if}}",
        "{{#if value}}a{{else if name}}b{{/if}}",
        "{{#unless value}}-{{/unless}}",
        "{{#with data}}{{name}}{{/with}}",
        "{{lookup items 0}}",
        "{{missingField}}",
        "{{default (lookup data 'label') name}}",
        "{{this}} {{@index}} {{../name}}",
    ],
)
def test_handlebars_builtins_and_field_reads_are_not_unknown_helpers(
    source: str,
) -> None:
    assert registry["echarts"].validate_control_values(axis_props(source)) == []


def test_a_saved_unknown_helper_is_kept_until_its_template_changes() -> None:
    saved = axis_props("${{formatNumber (divide value 1000) ',.0f'}}K")
    renamed = {**saved, "chrome": {"titleText": "Revenue"}}
    assert (
        registry["echarts"].validate_control_values(renamed, previous_values=saved)
        == []
    )


@pytest.mark.parametrize(
    "source,ignored",
    [
        # Drew $1,000,000K: formatNumber takes no scale, so nothing was divided.
        ("{{formatNumber value '$,.0f' scale=0.001}}K", "scale="),
        ("{{formatNumber value '$,.0f' 0.001}}K", "a third argument"),
        ("{{formatDate value '%b %Y' utc=true}}", "utc="),
        ('{{formatDate value "%b %Y" locale="fr"}}', "locale="),
        ("{{default value 0 'none'}}", "a third argument"),
        ("{{formatNumber (default value 0 fallback=1) ',.2f'}}", "fallback="),
    ],
)
def test_an_argument_a_helper_ignores_is_refused(source: str, ignored: str) -> None:
    """The value would be drawn as if the argument were not there."""
    errors = registry["echarts"].validate_control_values(axis_props(source))
    assert [error["loc"] for error in errors] == [AXIS_TEMPLATE]
    assert ignored in errors[0]["message"]


def test_a_refused_format_is_the_one_error_for_its_expression() -> None:
    errors = registry["echarts"].validate_control_values(
        axis_props('{{formatDate value "MMM YYYY" literal=true}}')
    )
    assert len(errors) == 1
    assert "%b %Y" in errors[0]["message"]


def test_a_doubled_dollar_before_the_axis_value_is_refused() -> None:
    """The structured axis format drew $$10M over a '$,.0s' axis template."""
    props = axis_props("{{formatNumber value '$,.0s'}}")
    props["chrome"] = {"yAxisFormat": "$${value}"}
    errors = registry["echarts"].validate_control_values(props)
    assert [error["loc"] for error in errors] == [["chrome", "yAxisFormat"]]
    assert "'${value}'" in errors[0]["message"]


@pytest.mark.parametrize(
    "formatter",
    [
        {"yAxis": {"type": "value", "axisLabel": {"formatter": "$${value}"}}},
        {"series": [{"type": "bar", "label": {"formatter": "$${c}"}}]},
        {"tooltip": {"formatter": "{b}: $${c0}"}},
    ],
)
def test_a_doubled_dollar_in_a_native_formatter_is_refused(
    formatter: dict[str, Any],
) -> None:
    props = chart_props("{{value}}")
    props["echartsOptions"].update(formatter)
    errors = registry["echarts"].validate_control_values(props)
    assert len(errors) == 1
    assert errors[0]["loc"][0] == "echartsOptions"
    assert errors[0]["loc"][-1] == "formatter"
    assert "two dollar signs" in errors[0]["message"]


def test_a_doubled_dollar_before_a_template_value_is_refused() -> None:
    errors = registry["echarts"].validate_control_values(
        axis_props("$${{formatNumber value ',.3s'}}")
    )
    assert [error["loc"] for error in errors] == [AXIS_TEMPLATE]
    assert "two dollar signs" in errors[0]["message"]


@pytest.mark.parametrize(
    "chrome,formatter",
    [
        ({"yAxisFormat": "${value}"}, "${value}"),
        ({"xAxisFormat": "{value} US$"}, "US$ {c}"),
        ({"yAxisFormat": "$$$ tier: {value}"}, "{b}: ${c}"),
    ],
)
def test_one_dollar_before_a_value_is_left_alone(
    chrome: dict[str, str], formatter: str
) -> None:
    props = chart_props("${{formatNumber value ',.3s'}}")
    props["chrome"] = chrome
    props["echartsOptions"]["tooltip"] = {"formatter": formatter}
    assert registry["echarts"].validate_control_values(props) == []


def test_a_saved_doubled_dollar_is_kept_until_it_changes() -> None:
    saved = chart_props("{{value}}")
    saved["chrome"] = {"yAxisFormat": "$${value}"}
    saved["echartsOptions"]["yAxis"] = {"axisLabel": {"formatter": "$${value}"}}
    renamed = {**saved, "chrome": {**saved["chrome"], "titleText": "Revenue"}}
    assert (
        registry["echarts"].validate_control_values(renamed, previous_values=saved)
        == []
    )


def tooltip_props(template: str) -> dict[str, Any]:
    """An axis tooltip formatted by ``template``."""
    props = chart_props("{{value}}")
    props["echartsOptions"]["tooltip"] = {
        "trigger": "axis",
        "formatter": {"$template": template},
    }
    return props


TOOLTIP_TEMPLATE = ["echartsOptions", "tooltip", "formatter", "$template"]


def test_html_and_echarts_placeholders_in_a_template_are_refused() -> None:
    """The tooltip read 'Avg Order Value<br/>{b}: $19,696.56' as written."""
    errors = registry["echarts"].validate_control_values(
        tooltip_props("{{seriesName}}<br/>{b}: {{formatNumber value '$,.2f'}}")
    )
    assert [error["loc"] for error in errors] == [TOOLTIP_TEMPLATE] * 2
    line_break, placeholder = (error["message"] for error in errors)
    assert "<br/>" in line_break
    assert "\\n" in line_break
    assert "{b}" in placeholder
    assert "{{name}}" in placeholder


@pytest.mark.parametrize(
    "source,found",
    [
        ("{{name}}<br>{{value}}", "<br>"),
        ("{{name}}<BR />{{value}}", "<BR />"),
        ("{a}: {{value}}", "{a}"),
        ("{{name}}: {c1}", "{c1}"),
        ("{value} kg", "{value}"),
        ("{@product}: {{value}}", "{@product}"),
    ],
)
def test_text_a_template_draws_as_written_is_refused(source: str, found: str) -> None:
    errors = registry["echarts"].validate_control_values(tooltip_props(source))
    assert [error["loc"] for error in errors] == [TOOLTIP_TEMPLATE]
    assert found in errors[0]["message"]


@pytest.mark.parametrize(
    "source",
    [
        "{{seriesName}}\n{{name}}: {{formatNumber value '$,.2f'}}",
        "{bold|{{name}}}",
        "{{default name '<NULL>'}} a < b > c",
        "{{! {b} <br/> }}{{name}}",
        "{{{{raw}}}}literal{{{{/raw}}}}",
        r"\{{name}}",
    ],
)
def test_plain_text_rich_styles_and_comments_are_left_alone(source: str) -> None:
    assert registry["echarts"].validate_control_values(tooltip_props(source)) == []


def test_native_echarts_templates_keep_their_placeholders_and_markup() -> None:
    """ECharts fills {b} in its own template strings; only $template is checked."""
    props = chart_props("{{value}}")
    props["echartsOptions"]["tooltip"] = {"formatter": "{a}<br/>{b}: {c}"}
    assert registry["echarts"].validate_control_values(props) == []


def test_a_bracketed_path_with_a_space_is_one_argument() -> None:
    props = chart_props("{{formatNumber data.[Total Sales] ',.2f'}}")
    assert registry["echarts"].validate_control_values(props) == []
    props = chart_props("{{formatNumber data.[Total Sales] ',$,.2s'}}")
    (error,) = registry["echarts"].validate_control_values(props)
    assert "Invalid d3 number format" in error["message"]


@pytest.mark.parametrize(
    "opening",
    [
        "{{~{name}~}}",
        "{{{name}~}}",
        "{{data.[Men's Sales]}}",
        "{{data.[a}b]}}",
        "{{data.[a[b]}}",
    ],
)
def test_valid_handlebars_before_a_format_does_not_end_the_checks(
    opening: str,
) -> None:
    """A whitespace-controlled triple stash and a bracketed segment holding a
    quote or a brace are expressions, so the checks go on past them."""
    errors = registry["echarts"].validate_control_values(
        chart_props(opening + ' {{formatDate value "MMM YYYY"}}')
    )
    assert len(errors) == 1
