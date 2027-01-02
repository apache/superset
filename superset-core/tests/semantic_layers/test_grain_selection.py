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

import base64
import pickle
from dataclasses import FrozenInstanceError, replace
from datetime import date
from unittest.mock import MagicMock

import pyarrow as pa
import pytest
from superset_core.semantic_layers import testing, types
from superset_core.semantic_layers.errors import (
    SemanticQueryErrorCode,
    SemanticQueryRejectedError,
)

pytest_plugins: list[str] = ["superset_core.semantic_layers.testing"]


def test_pre_calendar_selection_pickle() -> None:
    """Load a protocol-4 selection made with the two-field Grain class."""
    # base64 of pickle.dumps(DimensionSelection(d, Grains.WEEK), protocol=4)
    # with d = Dimension("when", "day", pa.date32(), grains=frozenset({Grains.WEEK})).
    saved: bytes = base64.b64decode(
        "gASVngEAAAAAAACMI3N1cGVyc2V0X2NvcmUuc2VtYW50aWNfbGF5ZXJzLnR5cGVzlIwSRGlt"
        "ZW5zaW9uU2VsZWN0aW9ulJOUKYGUfZQojAlkaW1lbnNpb26UaACMCURpbWVuc2lvbpSTlCmB"
        "lH2UKIwCaWSUjAR3aGVulIwEbmFtZZSMA2RheZSMBHR5cGWUjAtweWFycm93LmxpYpSMDnR5"
        "cGVfZm9yX2FsaWFzlJOUjAtkYXRlMzJbZGF5XZSFlFKUjApkZWZpbml0aW9ulE6MC2Rlc2Ny"
        "aXB0aW9ulE6MBmdyYWluc5QoaACMBUdyYWlulJOUKYGUfZQoaAyMBFdlZWuUjA5yZXByZXNl"
        "bnRhdGlvbpSMA1AxV5R1YpGUjBRhbGxvd3NfZGVmYXVsdF9ncmFpbpSIjA1vbWl0dGVkX2dy"
        "YWlulGgAjAxHcmFpbkRlZmF1bHSUk5SMBm5hdGl2ZZSFlFKUjBB1bmdyYWluZWRfZmlsdGVy"
        "lGgmjAx2ZXJib3NlX25hbWWUTowIbWV0YWRhdGGUfZR1YowFZ3JhaW6UaBp1Yi4="
    )
    selection: types.DimensionSelection = pickle.loads(saved)  # noqa: S301
    assert selection.grain == types.Grains.WEEK
    assert selection.grain is not None
    assert selection.grain.definition is None
    assert selection.dimension.grain_options == [
        {"id": "P1W", "kind": "standard", "label": "Week", "duration": "P1W"}
    ]


def test_standard_keys_remain_literal() -> None:
    """No normalization, even where the nominal durations coincide."""
    key: bytes
    for key in (
        b"PT1S",
        b"PT1M",
        b"PT1H",
        b"P1D",
        b"P1W",
        b"P1M",
        b"P3M",
        b"P1Y",
        b"P7D",
    ):
        grain: types.Grain = types.Grains.get(key.decode())
        assert grain.representation.encode() == key
        assert grain.kind == "standard"
        assert grain.calendar_name is None
    assert types.Grains.get("P7D") != types.Grains.WEEK


def test_calendar_codec() -> None:
    """Preserve the exact model name; escape percent signs only once."""
    key: str = "calendar:FY%3A%2F%25%202%2B%C3%A9"
    grain: types.Grain = types.Grain.calendar("FY:/% 2+é", label="Fiscal")
    assert grain.representation == key
    assert grain.kind == "calendar"
    assert types.Grains.get(key).calendar_name == "FY:/% 2+é"
    assert types.Grains.get(key) == grain
    assert types.Grain.calendar("fy:/% 2+é") != grain
    assert types.Grain.calendar("P1W") != types.Grains.WEEK
    assert types.Grain.calendar("%2F") != types.Grain.calendar("/")
    assert types.Grain.calendar("a" * 255).calendar_name == "a" * 255


def test_reject_conflicting_calendar_definitions() -> None:
    """The catalog must not choose the first of two equal IDs with different rules."""
    april: types.Grain = types.Grain.calendar("fy", definition="April")
    july: types.Grain = types.Grain.calendar("fy", definition="July")
    first: types.Dimension = types.Dimension(
        "d", "d", pa.date32(), grains=frozenset({april})
    )
    second: types.Dimension = replace(first, grains=frozenset({july}))
    request: types.DimensionSelection = types.DimensionSelection(first, april)
    with pytest.raises(SemanticQueryRejectedError):
        types.catalog_selection(request, [first, second])
    with pytest.raises(SemanticQueryRejectedError):
        types.catalog_selection(request, [second, first])


def test_repeated_standard_catalog_entry() -> None:
    """Repeated identical ISO declarations still bind as one member."""
    field: types.Dimension = types.Dimension(
        "d", "d", pa.date32(), grains=frozenset({types.Grains.DAY})
    )
    selection: types.DimensionSelection = types.DimensionSelection(
        field, types.Grains.DAY
    )
    assert types.catalog_selection(selection, [field, field]) == selection


def test_calendar_labels_preserve_unambiguous_titles() -> None:
    """Disambiguation must not collide with an existing model title."""
    field: types.Dimension = types.Dimension(
        "d",
        "d",
        pa.date32(),
        grains=types.Grains.declare(
            [
                types.Grains.WEEK,
                types.Grain.calendar("sunday", label="Week", nominal_duration="P1W"),
                types.Grain.calendar("other", label="Week (sunday)"),
            ]
        ),
    )
    labels: list[str] = [option["label"] for option in field.grain_options]
    assert len(set(labels)) == 3
    assert labels[0] == "Week"
    assert labels[-1] == "Week (sunday)"


def test_grain_wire_contract() -> None:
    """Malformed values stay a type error and the display hint stays optional."""
    with pytest.raises(TypeError, match="string"):
        types.Grains.get(1)  # type: ignore[arg-type]  # exercise malformed wire input
    assert "nominal_duration" in types.CalendarGrainOption.__optional_keys__


def test_custom_duration_order() -> None:
    """Provider-defined durations retain their place among the standard grains."""
    field: types.Dimension = types.Dimension(
        "d",
        "d",
        pa.date32(),
        grains=types.Grains.declare(
            [
                types.Grains.MONTH,
                types.Grains.WEEK,
                types.Grains.get("P2W"),
                types.Grain.calendar("even", nominal_duration="P2W"),
                types.Grains.YEAR,
                types.Grain.calendar("retail"),
            ]
        ),
    )
    assert [option["id"] for option in field.grain_options] == [
        "P1W",
        "P2W",
        "calendar:even",
        "P1M",
        "P1Y",
        "calendar:retail",
    ]


@pytest.mark.parametrize(
    "key",
    [
        "calendar:",
        "other:month",
        "calendar:%61",
        "calendar:a/b",
        "calendar:%2f",
        "calendar:%FF",
        "calendar:%",
        "calendar:a:b",
        "calendar:" + "a" * 256,
        "native",
        "reject",
    ],
)
def test_invalid_grain_id(key: str) -> None:
    """Reject ambiguous or unknown spellings on input."""
    with pytest.raises(ValueError, match="(?i)calendar|duration|decode"):
        types.Grains.get(key)


def test_calendar_declaration() -> None:
    """Validate provider declarations before collapsing them to a set."""
    with pytest.raises(ValueError, match="255"):
        types.Grain.calendar("é" * 128)
    with pytest.raises(ValueError, match="definition"):
        types.Grain.calendar("retail", definition="")
    with pytest.raises(ValueError, match="duration"):
        types.Grain.calendar("retail", nominal_duration="month")
    with pytest.raises(ValueError, match="Only calendar"):
        types.Grain("Year", "P1Y", definition="start=April")
    with pytest.raises(ValueError, match="Duplicate"):
        types.Grains.declare(
            [
                types.Grain.calendar("retail"),
                types.Grain.calendar("retail", label="Period"),
            ]
        )
    with pytest.raises(ValueError, match="date or timestamp"):
        types.Dimension(
            "d", "d", pa.string(), grains=frozenset({types.Grain.calendar("retail")})
        )


def test_calendar_options_and_current_definition() -> None:
    """Labels and provider revisions are neither identifiers nor client inputs."""
    sunday: types.Grain = types.Grain.calendar(
        "sunday", label="Week", nominal_duration="P1W", definition="v2"
    )
    old: types.Grain = types.Grain.calendar("sunday", definition="v1")
    retail: types.Grain = types.Grain.calendar("retail")
    assert sunday == old
    assert hash(sunday) == hash(old)
    field: types.Dimension = types.Dimension(
        "t",
        "t",
        pa.date32(),
        grains=types.Grains.declare(
            [retail, types.Grains.MONTH, sunday, types.Grains.WEEK]
        ),
    )
    assert field.grain_options == [
        {"id": "P1W", "kind": "standard", "label": "Week", "duration": "P1W"},
        {
            "id": "calendar:sunday",
            "kind": "calendar",
            "label": "Week (sunday)",
            "nominal_duration": "P1W",
        },
        {"id": "P1M", "kind": "standard", "label": "Month", "duration": "P1M"},
        {"id": "calendar:retail", "kind": "calendar", "label": "retail"},
    ]
    bound: types.DimensionSelection = types.catalog_selection(
        types.DimensionSelection(field, old), [field]
    )
    assert bound.grain is sunday
    with pytest.raises(SemanticQueryRejectedError):
        types.catalog_selection(
            bound, [replace(field, grains=frozenset({types.Grains.WEEK}))]
        )


def test_calendar_bucket_contract() -> None:
    """Irregular periods return native starts, never labels, ordinals or ends."""
    period: types.Grain = types.Grain.calendar("retail", nominal_duration="P1M")
    member: types.Dimension = types.Dimension(
        "d", "d", pa.date32(), grains=frozenset({period})
    )
    selected: types.DimensionSelection = types.DimensionSelection(member, period)
    query: types.SemanticQuery = types.SemanticQuery(
        [], [selected], order=[(selected, types.OrderDirection.ASC)]
    )
    view: MagicMock = MagicMock()
    view.get_dimensions.return_value = {member}
    view.get_metrics.return_value = set()
    starts: pa.Table = pa.table(
        {"d": [date(2026, 1, 4), date(2026, 2, 1), date(2026, 3, 8)]}
    )
    suite: testing.SemanticProviderConformance = testing.SemanticProviderConformance()
    view.get_table.return_value = types.SemanticResult([], starts)
    suite.test_query_outputs("grain", view, {"grain": (query, starts)})
    view.get_compatible_dimensions.return_value = {member}
    suite.test_declared_grains_decode(view, {"grain": (query, starts)})
    view.get_table.return_value = types.SemanticResult(
        [], pa.table({"d": [date(2026, 1, 31), date(2026, 3, 7), date(2026, 4, 4)]})
    )
    with pytest.raises(AssertionError, match="d: expected"):
        suite.test_query_outputs("grain", view, {"grain": (query, starts)})
    invalid: pa.Table
    for invalid in (pa.table({"d": ["A", "B", "C"]}), pa.table({"d": [1, 2, 3]})):
        view.get_table.return_value = types.SemanticResult([], invalid)
        with pytest.raises(AssertionError, match="bucket type"):
            suite.test_query_outputs("grain", view, {"grain": (query, invalid)})
        with pytest.raises(AssertionError, match="bucket type"):
            suite.test_declared_grains_decode(view, {"grain": (query, invalid)})


def test_calendar_range_uses_native_reference() -> None:
    """A January 31 cutoff keeps only one of two rows in the irregular period."""
    period: types.Grain = types.Grain.calendar("retail", nominal_duration="P1M")
    member: types.Dimension = types.Dimension(
        "d", "d", pa.date32(), grains=frozenset({period})
    )
    selected: types.DimensionSelection = types.DimensionSelection(member, period)
    count: types.Metric = types.Metric("n", "n", pa.int64(), "COUNT(*)")
    query: types.SemanticQuery = types.SemanticQuery([count], [selected])
    starts: list[date] = [date(2026, 1, 4), date(2026, 2, 1), date(2026, 3, 8)]
    full: pa.Table = pa.table({"d": starts, "n": [2, 2, 1]})
    trimmed: pa.Table = pa.table({"d": starts, "n": [1, 2, 1]})
    raw: pa.Table = pa.table({"d": [date(2026, 1, 5), date(2026, 1, 31)]})
    view: MagicMock = MagicMock()
    view.get_dimensions.return_value = {member}
    view.get_compatible_dimensions.return_value = {member}
    cases: dict[str, tuple[types.SemanticQuery, pa.Table]] = {"grain": (query, full)}
    suite: testing.SemanticProviderConformance = testing.SemanticProviderConformance()
    view.get_table.side_effect = [
        types.SemanticResult([], table) for table in (raw, trimmed, trimmed)
    ]
    suite.test_grained_filter_semantics("range_raw", view, cases)
    index: int
    operand: types.DimensionSelection
    for index, operand in enumerate((types.DimensionSelection(member), selected), 1):
        assert view.get_table.call_args_list[index].args[0].filters == {
            types.Filter(
                types.PredicateType.WHERE,
                operand,
                types.Operator.GREATER_THAN_OR_EQUAL,
                date(2026, 1, 31),
            )
        }
    view.get_table.side_effect = [
        types.SemanticResult([], table) for table in (raw, trimmed, full)
    ]
    with pytest.raises(AssertionError, match="n: expected"):
        suite.test_grained_filter_semantics("range_raw", view, cases)
    view.get_compatible_dimensions.return_value = set()
    view.get_table.side_effect = None
    view.get_table.return_value = types.SemanticResult([], full)
    with pytest.raises(pytest.skip.Exception, match="native reference"):
        suite.test_grained_filter_semantics("range_raw", view, cases)


def test_catalog_support_is_separate_from_selected_grain() -> None:
    """Selections share one catalog member without mutating its capabilities."""
    dimension: types.Dimension = types.Dimension(
        "private-time",
        "occurred",
        pa.timestamp("us"),
        grains=frozenset({types.Grains.DAY, types.Grains.MONTH}),
    )
    day: types.DimensionSelection = types.DimensionSelection(
        dimension, types.Grains.DAY
    )
    month: types.DimensionSelection = types.DimensionSelection(
        dimension, types.Grains.MONTH
    )
    native: types.DimensionSelection = types.DimensionSelection(dimension)
    assert day.dimension is month.dimension is native.dimension is dimension
    assert day != month != native
    assert len({day, month, native}) == 3
    assert not isinstance(day, types.Dimension)
    assert not hasattr(dimension, "grain")
    assert dimension.grains == frozenset({types.Grains.DAY, types.Grains.MONTH})
    with pytest.raises(FrozenInstanceError):
        day.grain = types.Grains.MONTH  # type: ignore[misc]  # exercise frozen runtime guard


def test_native_default_is_not_an_implicit_day_selection() -> None:
    """A grain-only catalog preserves omission without admitting native default."""
    dimension: types.Dimension = types.Dimension(
        "private-time",
        "occurred",
        pa.date32(),
        grains=frozenset({types.Grains.DAY}),
        allows_default_grain=False,
        omitted_grain=types.Grains.DAY,
        ungrained_filter=types.Grains.DAY,
    )
    assert dimension.omitted_grain == types.Grains.DAY
    assert dimension.ungrained_filter == types.Grains.DAY
    assert (
        types.DimensionSelection(dimension, types.Grains.DAY).grain == types.Grains.DAY
    )
    with pytest.raises(SemanticQueryRejectedError):
        types.DimensionSelection(dimension)
    with pytest.raises(SemanticQueryRejectedError):
        types.DimensionSelection(dimension, types.Grains.MONTH)


def test_filter_default_is_independent_of_grouping_default() -> None:
    """Grouping at month need not turn raw bounds into month predicates."""
    dimension: types.Dimension = types.Dimension(
        "time",
        "occurred",
        pa.date32(),
        grains=frozenset({types.Grains.MONTH}),
        omitted_grain=types.Grains.MONTH,
    )
    assert dimension.ungrained_filter is types.GrainDefault.NATIVE
    assert types.DimensionSelection(dimension).grain is None
    assert (
        types.DimensionSelection(dimension, types.Grains.MONTH).grain
        == types.Grains.MONTH
    )


def test_catalog_binding_refuses_with_one_code() -> None:
    """Unknown, widened, forged and ambiguous operands share one rejection code."""
    catalog: types.Dimension = types.Dimension(
        "id",
        "time",
        pa.timestamp("us"),
        grains=frozenset({types.Grains.MONTH}),
        allows_default_grain=False,
        omitted_grain=types.Grains.MONTH,
        ungrained_filter=types.Grains.MONTH,
    )
    widened: types.Dimension = replace(
        catalog,
        grains=frozenset({types.Grains.DAY, types.Grains.MONTH}),
        allows_default_grain=True,
    )
    selection: types.DimensionSelection
    candidates: list[types.Dimension]
    for selection, candidates in [
        (types.DimensionSelection(replace(widened, id="other")), [catalog]),
        (types.DimensionSelection(widened, types.Grains.DAY), [catalog]),
        (types.DimensionSelection(widened), [catalog]),
        (
            types.DimensionSelection(catalog, types.Grains.MONTH),
            [catalog, replace(catalog, definition="twin")],
        ),
        # Two provider ids under one name are ambiguous, whichever is selected.
        (
            types.DimensionSelection(catalog, types.Grains.MONTH),
            [catalog, replace(catalog, id="twin-id")],
        ),
    ]:
        with pytest.raises(SemanticQueryRejectedError) as refused:
            types.catalog_selection(selection, candidates)
        assert refused.value.code is SemanticQueryErrorCode.INVALID_QUERY


def test_unknown_explicit_support_is_not_unlimited() -> None:
    """An ordinary dimension permits native selection, not invented bucketing."""
    dimension: types.Dimension = types.Dimension("category", "category", pa.string())
    assert types.DimensionSelection(dimension).grain is None
    with pytest.raises(SemanticQueryRejectedError):
        types.DimensionSelection(dimension, types.Grains.MONTH)


def test_omission_may_reject_without_removing_explicit_support() -> None:
    """Reject is distinct from native and from an explicit supported grain."""
    dimension: types.Dimension = types.Dimension(
        "time",
        "occurred",
        pa.date32(),
        grains=frozenset({types.Grains.DAY}),
        allows_default_grain=False,
        omitted_grain=types.GrainDefault.REJECT,
        ungrained_filter=types.GrainDefault.REJECT,
    )
    assert dimension.omitted_grain is types.GrainDefault.REJECT
    assert (
        types.DimensionSelection(dimension, types.Grains.DAY).grain == types.Grains.DAY
    )


def test_invalid_declared_defaults_are_not_silently_substituted() -> None:
    """Catalog construction refuses a fallback outside its declared envelope."""
    with pytest.raises(ValueError, match="default"):
        types.Dimension("time", "occurred", pa.date32(), omitted_grain=types.Grains.DAY)
    with pytest.raises(ValueError, match="default"):
        types.Dimension("time", "occurred", pa.date32(), allows_default_grain=False)


def test_contextual_support_can_narrow_without_mutating_catalog() -> None:
    """A query-specific month-only result cannot grant catalog-wide daily support."""
    catalog: types.Dimension = types.Dimension(
        "time",
        "occurred",
        pa.date32(),
        grains=frozenset({types.Grains.DAY, types.Grains.MONTH}),
    )
    contextual: types.Dimension = replace(
        catalog, grains=frozenset({types.Grains.MONTH})
    )
    assert catalog.grains == frozenset({types.Grains.DAY, types.Grains.MONTH})
    assert (
        types.DimensionSelection(contextual, types.Grains.MONTH).dimension.name
        == "occurred"
    )
    with pytest.raises(SemanticQueryRejectedError):
        types.DimensionSelection(contextual, types.Grains.DAY)


def test_selection_presentation_does_not_change_identity() -> None:
    """Display labels do not partition identical grain selections."""
    first: types.Dimension = types.Dimension("id", "field", pa.date32())
    second: types.Dimension = replace(first, verbose_name="Translated label")
    assert types.DimensionSelection(first) == types.DimensionSelection(second)
    assert hash(types.DimensionSelection(first)) == hash(
        types.DimensionSelection(second)
    )


def test_catalog_rejects_duplicate_names_with_distinct_support(
    semantic_layer_registration: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A split capability set must not reintroduce catalog variants."""
    from example_provider import ExampleView
    from superset_core.semantic_layers.testing import SemanticProviderConformance

    view: ExampleView = ExampleView()
    day: types.Dimension = types.Dimension(
        "day-id",
        "occurred",
        pa.date32(),
        grains=frozenset({types.Grains.DAY}),
    )
    month: types.Dimension = types.Dimension(
        "month-id",
        "occurred",
        pa.date32(),
        grains=frozenset({types.Grains.MONTH}),
    )
    monkeypatch.setattr(view, "get_dimensions", lambda: {day, month})
    with pytest.raises(AssertionError, match="duplicate dimension selection names"):
        SemanticProviderConformance().test_catalog_identity(view, view)


@pytest.mark.parametrize("change", ["grains", "native", "grouping", "filter"])
def test_catalog_reload_detects_changed_grain_contract(
    semantic_layer_registration: None,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    """Stable names alone must not hide lost support or changed omission meaning."""
    from example_provider import ExampleView
    from superset_core.semantic_layers.testing import SemanticProviderConformance

    before: ExampleView = ExampleView()
    after: ExampleView = ExampleView()
    dimension: types.Dimension = types.Dimension(
        "id",
        "occurred",
        pa.date32(),
        grains=frozenset({types.Grains.DAY, types.Grains.MONTH}),
    )
    changed: types.Dimension
    if change == "grains":
        changed = replace(dimension, grains=frozenset({types.Grains.DAY}))
    elif change == "native":
        changed = replace(
            dimension,
            allows_default_grain=False,
            omitted_grain=types.GrainDefault.REJECT,
            ungrained_filter=types.GrainDefault.REJECT,
        )
    elif change == "grouping":
        changed = replace(dimension, omitted_grain=types.Grains.DAY)
    else:
        changed = replace(dimension, ungrained_filter=types.Grains.DAY)
    monkeypatch.setattr(before, "get_dimensions", lambda: {dimension})
    monkeypatch.setattr(after, "get_dimensions", lambda: {changed})
    with pytest.raises(AssertionError):
        SemanticProviderConformance().test_catalog_identity(before, after)


def test_selected_month_reaches_aggregation_with_independent_raw_bound(
    semantic_layer_registration: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unequal month sizes distinguish native aggregation from averaging buckets."""
    from conformance_provider import Backend, QueryView

    view: QueryView = QueryView(Backend())
    average: types.Metric = types.Metric(
        "avg",
        "average",
        pa.float64(),
        "AVG(amount)",
        aggregation=types.AggregationType.AVG,
    )
    monkeypatch.setattr(view, "get_metrics", lambda: {average})
    occurred: types.Dimension = next(
        d for d in view.get_dimensions() if d.name == "occurred"
    )
    month: types.DimensionSelection = types.DimensionSelection(
        occurred, types.Grains.MONTH
    )
    grouped: types.SemanticResult = view.get_table(
        types.SemanticQuery(
            [average],
            [month],
            order=[(month, types.OrderDirection.ASC)],
        )
    )
    assert grouped.results.to_pydict() == {
        "occurred": [date(2026, 1, 1), date(2026, 2, 1)],
        "average": [3.0, 5.0],
    }
    ungrouped: types.SemanticResult = view.get_table(types.SemanticQuery([average], []))
    assert ungrouped.results.column("average").to_pylist() == [29 / 7]
    assert 29 / 7 != (3 + 5) / 2
    bound: types.Filter = types.Filter(
        types.PredicateType.WHERE,
        types.DimensionSelection(occurred),
        types.Operator.GREATER_THAN_OR_EQUAL,
        date(2026, 2, 5),
    )
    filtered: types.SemanticResult = view.get_table(
        types.SemanticQuery([average], [month], filters={bound})
    )
    assert filtered.results.to_pydict() == {
        "occurred": [date(2026, 2, 1)],
        "average": [4.0],
    }


def test_example_grained_range_compares_raw_and_refuses_what_it_cannot_render(
    semantic_layer_registration: None,
) -> None:
    """A month-grained >= Feb 5 keeps Feb 5-7 rows, not the whole of February."""
    from conformance_provider import Backend, QueryView

    view: QueryView = QueryView(Backend())
    occurred: types.Dimension = next(
        d for d in view.get_dimensions() if d.name == "occurred"
    )
    month: types.DimensionSelection = types.DimensionSelection(
        occurred, types.Grains.MONTH
    )
    total: types.Metric = next(m for m in view.get_metrics() if m.name == "total")
    bound: types.Filter = types.Filter(
        types.PredicateType.WHERE,
        month,
        types.Operator.GREATER_THAN_OR_EQUAL,
        date(2026, 2, 5),
    )
    result: types.SemanticResult = view.get_table(
        types.SemanticQuery([total], [month], filters={bound})
    )
    # Source rows on or after Feb 5: 5 + 1 + 6; the whole month would be 20.
    assert result.results.to_pydict() == {
        "occurred": [date(2026, 2, 1)],
        "total": [12],
    }
    pattern: types.Filter = types.Filter(
        types.PredicateType.WHERE, month, types.Operator.LIKE, "2026-02%"
    )
    with pytest.raises(SemanticQueryRejectedError):
        view.get_table(types.SemanticQuery([total], [month], filters={pattern}))


def test_catalog_membership_uses_identity_and_checks_provider_support() -> None:
    catalog: types.Dimension = types.Dimension(
        "id",
        "time",
        pa.timestamp("us"),
        grains=frozenset({types.Grains.DAY, types.Grains.MONTH}),
    )
    narrowed: types.Dimension = replace(catalog, grains=frozenset({types.Grains.MONTH}))
    selected: types.DimensionSelection = types.DimensionSelection(
        narrowed, types.Grains.MONTH
    )
    assert selected.dimension != catalog
    assert types.catalog_selection(selected, [catalog]) == types.DimensionSelection(
        catalog, types.Grains.MONTH
    )
    with pytest.raises(SemanticQueryRejectedError):
        types.catalog_selection(
            types.DimensionSelection(replace(catalog, id="forged")), [catalog]
        )
    with pytest.raises(SemanticQueryRejectedError):
        types.catalog_selection(
            types.DimensionSelection(catalog, types.Grains.DAY), [narrowed]
        )
