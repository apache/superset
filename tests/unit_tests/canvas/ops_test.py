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
import copy
import dataclasses
from typing import Any

import pytest
from superset_core.canvas import StoredWidget
from superset_core.widgets import Widget, WidgetUi

from superset.canvas.definition.ops import (
    AppliedOperation,
    apply_operations,
    FieldGroup,
    named_touches,
    OperationError,
    overlapping,
    SETTINGS_ID,
    Touch,
)
from superset.canvas.definition.render import render_context
from superset.canvas.definition.schemas import empty_definition, ROOT_ID
from superset.canvas.definition.validation import (
    DefinitionValidationError,
    normalize_definition,
)
from superset.exceptions import SupersetSecurityException
from tests.unit_tests.canvas.fixtures import (
    canvas,
    canvas_widget_types,
    FakeResolver,
    filter_bar,
    inline,
    node,
    ops,
    sequential_ids,
    sequential_widget_ids,
    stacking_widget_types,
)


def apply(
    canvas: dict[str, Any],
    *raw: dict[str, Any],
    pending: dict[str, StoredWidget] | None = None,
    resolver: FakeResolver | None = None,
) -> tuple[dict[str, Any], list[AppliedOperation]]:
    return apply_operations(
        canvas,
        ops(*raw),
        widget_types=canvas_widget_types(),
        resolver=resolver or FakeResolver(),
        new_id=sequential_ids(),
        pending=pending,
        new_widget_id=sequential_widget_ids(),
    )


def build(*raw: dict[str, Any]) -> dict[str, Any]:
    return apply(empty_definition(), *raw)[0]


def add(widget: str, **extra: Any) -> dict[str, Any]:
    return {"op": "add", "widgetId": widget, **extra}


def test_add_assigns_node_ids_and_reports_them() -> None:
    result, applied = apply(empty_definition(), add("chart-1"), add("group"))

    assert result["root"]["children"] == ["n0", "n1"]
    assert result["nodes"]["n0"] == {"widgetId": "chart-1", "layout": {}}
    assert result["nodes"]["n1"]["children"] == []
    assert applied[0].op["id"] == "n0"
    assert applied[0].touched == [Touch("n0", FieldGroup.TREE)]


def test_add_into_a_container_added_in_the_same_batch() -> None:
    result = build(
        add("group"),
        add("chart-1", parent="n0"),
        add("chart-2", parent="n0", index=0),
    )

    assert result["nodes"]["n0"]["children"] == ["n2", "n1"]


GROUP_ID = "kpi-row"


def test_add_takes_a_caller_id_that_later_ops_can_reference() -> None:
    result, applied = apply(
        empty_definition(),
        add("group", id=GROUP_ID),
        add("chart-1", parent=GROUP_ID),
        {"op": "place", "id": GROUP_ID, "layout": {"colSpan": 12}},
    )

    assert result["root"]["children"] == [GROUP_ID]
    assert result["nodes"][GROUP_ID]["children"] == ["n0"]
    assert result["nodes"][GROUP_ID]["layout"]["colSpan"] == 12
    assert applied[0].op["id"] == GROUP_ID


def test_add_rejects_an_id_already_in_use() -> None:
    doc = build(add("group", id=GROUP_ID))

    with pytest.raises(OperationError, match="already exists"):
        apply(doc, add("chart-1", id=GROUP_ID))


@pytest.mark.parametrize(
    "node_id", ["Kpi-Row", "kpi_row", "kpi row", "-kpi", "kpi-", "kpi--row", "x" * 65]
)
def test_add_rejects_ids_that_are_not_slugs(node_id: str) -> None:
    with pytest.raises(ValueError, match="should match pattern|at most 64"):
        ops(add("chart-1", id=node_id))


@pytest.mark.parametrize("node_id", ["root", "settings"])
def test_add_rejects_reserved_ids(node_id: str) -> None:
    with pytest.raises(ValueError, match="reserved"):
        ops(add("chart-1", id=node_id))


def test_add_derives_readable_ids_from_titles_and_widget_names() -> None:
    result, applied = apply_operations(
        empty_definition(),
        ops(
            {"op": "add", "widgetType": "chart", "props": {"title": "Revenue trend"}},
            {"op": "add", "widgetType": "chart", "props": {"title": "Revenue trend"}},
            {"op": "add", "widgetType": "chart"},
            add("group-1"),
        ),
        widget_types=canvas_widget_types(),
        resolver=FakeResolver(),
    )

    assert [a.op["id"] for a in applied] == [
        "revenue-trend",
        "revenue-trend-2",
        "chart",
        "group",
    ]
    assert result["root"]["children"] == [a.op["id"] for a in applied]


def test_a_widget_its_own_tools_create_is_only_placed_by_its_id() -> None:
    rules = changed_rules("chart", created_elsewhere=True)
    # Refused before its props are checked: the fix is to place one by id.
    with pytest.raises(OperationError, match="its own tools create it"):
        apply_operations(
            empty_definition(),
            ops({"op": "add", "widgetType": "chart", "props": {"bogus": 1}}),
            widget_types=rules,
            resolver=FakeResolver(),
            new_widget_id=sequential_widget_ids(),
        )
    placed, _ = apply_operations(
        empty_definition(),
        ops(add("chart-1")),
        widget_types=rules,
        resolver=FakeResolver(),
    )
    [node] = placed["root"]["children"]
    assert placed["nodes"][node] == {"widgetId": "chart-1", "layout": {}}


def test_add_creates_a_widget_that_the_placement_holds() -> None:
    pending: dict[str, StoredWidget] = {}
    result, applied = apply(
        empty_definition(),
        {"op": "add", "widgetType": "chart", "props": {"metric": "sum"}},
        {"op": "add", "widgetType": "chart", "name": "Orders", "props": {}},
        pending=pending,
    )

    assert result["nodes"]["n0"] == {"widgetId": "w0", "layout": {}}
    assert pending == {
        "w0": StoredWidget("chart", 1, "Chart", {"metric": "sum"}),
        "w1": StoredWidget("chart", 1, "Orders", {}),
    }
    # The op as replayed on save places the widget by UUID.
    assert applied[0].op == {
        "op": "add",
        "id": "n0",
        "widgetId": "w0",
        "layout": {},
        "parent": "root",
    }
    assert set(applied[0].touched) == {
        Touch("n0", FieldGroup.TREE),
        Touch("n0", FieldGroup.PROPS),
    }


def test_add_stores_a_structural_widget_on_its_placement() -> None:
    pending: dict[str, StoredWidget] = {}
    result, _ = apply(
        empty_definition(),
        {"op": "add", "widgetType": "markdown", "props": {"title": "Notes"}},
        pending=pending,
    )

    assert result["nodes"]["n0"] == {
        "widgetType": "markdown",
        "schemaVersion": 1,
        "props": {"title": "Notes"},
        "layout": {},
    }
    assert pending == {}
    with pytest.raises(OperationError, match="only a widget entity has a name"):
        apply(empty_definition(), {"op": "add", "widgetType": "group", "name": "G"})


def test_a_failed_batch_leaves_pending_widgets_alone() -> None:
    pending: dict[str, StoredWidget] = {}
    with pytest.raises(OperationError):
        apply(
            empty_definition(),
            {"op": "add", "widgetType": "chart"},
            {"op": "remove", "id": "nope"},
            pending=pending,
        )

    assert pending == {}


def test_removing_a_new_widget_forgets_it() -> None:
    pending: dict[str, StoredWidget] = {}
    apply(
        empty_definition(),
        {"op": "add", "id": "a", "widgetType": "chart"},
        {"op": "remove", "id": "a"},
        pending=pending,
    )

    assert pending == {}


def test_add_inline_rejects_unknown_widgets_and_invalid_props() -> None:
    with pytest.raises(OperationError, match="unknown widget 'nope'"):
        apply(empty_definition(), {"op": "add", "widgetType": "nope"})
    with pytest.raises(DefinitionValidationError) as excinfo:
        apply(
            empty_definition(), {"op": "add", "widgetType": "chart", "props": {"x": 1}}
        )
    assert excinfo.value.issues[0].path == "/nodes/n0/props/x"


@pytest.mark.parametrize(
    "raw",
    [
        {"op": "add"},
        {"op": "add", "widgetId": "chart-1", "widgetType": "chart"},
        {"op": "add", "widgetId": "chart-1", "props": {}},
        {"op": "add", "widgetId": "chart-1", "name": "Sales"},
    ],
)
def test_add_takes_exactly_one_kind_of_instance(raw: dict[str, Any]) -> None:
    with pytest.raises(
        ValueError, match="either widgetId or widgetType|props and name are only"
    ):
        ops(raw)


def test_add_uses_the_widget_default_size_on_grids() -> None:
    widget_types = changed_rules("chart", default_size=(30, 4))
    widget_types["group"] = changed_rules("group")["group"]

    result, _ = apply_operations(
        empty_definition(),
        ops(
            {"op": "add", "id": "a", "widgetType": "chart"},
            {"op": "add", "id": "b", "widgetType": "chart", "layout": {"rowSpan": 2}},
            {"op": "add", "id": "g", "widgetType": "group"},
            {"op": "add", "id": "c", "widgetType": "chart", "parent": "g"},
        ),
        widget_types=widget_types,
        resolver=FakeResolver(),
    )

    # Clamped to the grid's width; explicit values win.
    assert result["nodes"]["a"]["layout"] == {"colSpan": 24, "rowSpan": 4}
    assert result["nodes"]["b"]["layout"] == {"colSpan": 24, "rowSpan": 2}
    assert result["nodes"]["c"]["layout"] == {"colSpan": 12, "rowSpan": 4}


def test_set_props_replaces_a_structural_widgets_props() -> None:
    doc = build({"op": "add", "widgetType": "markdown", "props": {"title": "A"}})

    result, applied = apply(
        doc, {"op": "set_props", "id": "n0", "props": {"title": "B"}}
    )

    assert result["nodes"]["n0"]["props"] == {"title": "B"}
    assert applied[0].touched == [Touch("n0", FieldGroup.PROPS)]
    assert applied[0].replay


def test_set_props_changes_the_widget_a_placement_holds() -> None:
    doc = build(add("chart-1"))
    pending: dict[str, StoredWidget] = {}

    result, applied = apply(
        doc,
        {"op": "set_props", "id": "n0", "props": {"metric": "avg"}},
        pending=pending,
    )

    assert result == doc
    assert pending == {
        "chart-1": StoredWidget("chart", 1, "chart-1", {"metric": "avg"}, revision=1)
    }
    # Saved with the widget, so not replayed on the canvas.
    assert not applied[0].replay
    assert applied[0].op["widgetId"] == "chart-1"
    assert applied[0].touched == [Touch("n0", FieldGroup.PROPS)]


def test_set_props_on_a_new_widget_keeps_it_new() -> None:
    pending: dict[str, StoredWidget] = {}
    doc, _ = apply(
        empty_definition(), {"op": "add", "widgetType": "chart"}, pending=pending
    )

    apply(
        doc,
        {"op": "set_props", "id": "n0", "props": {"metric": "avg"}},
        pending=pending,
    )

    assert pending == {"w0": StoredWidget("chart", 1, "Chart", {"metric": "avg"})}


def test_rename_renames_the_widget_a_placement_holds() -> None:
    doc = build(add("chart-1"), {"op": "add", "id": "text", "widgetType": "markdown"})
    pending: dict[str, StoredWidget] = {}

    result, applied = apply(
        doc, {"op": "rename", "id": "n0", "name": "Revenue"}, pending=pending
    )

    assert result == doc
    assert pending == {"chart-1": StoredWidget("chart", 1, "Revenue", {}, revision=1)}
    assert not applied[0].replay
    assert applied[0].touched == [Touch("n0", FieldGroup.PROPS)]
    with pytest.raises(OperationError, match="holds no widget entity"):
        apply(doc, {"op": "rename", "id": "text", "name": "Notes"})
    with pytest.raises(OperationError, match="may not change widget 'chart-1'"):
        apply(
            doc,
            {"op": "rename", "id": "n0", "name": "Revenue"},
            resolver=FakeResolver(readonly={"chart-1"}),
        )


def test_rename_refuses_a_widget_its_commit_would_refuse() -> None:
    """A rename saves the widget whole, so its type must still accept it."""
    doc = build(add("chart-1"))

    class Newer(FakeResolver):
        def widgets(self, widget_ids: Any) -> dict[str, StoredWidget]:
            return {
                widget_id: dataclasses.replace(stored, schema_version=2)
                for widget_id, stored in super().widgets(widget_ids).items()
            }

    with pytest.raises(OperationError, match="operation 0: .*supports up to 1"):
        apply(doc, {"op": "rename", "id": "n0", "name": "Revenue"}, resolver=Newer())
    doc["nodes"]["n0"]["widgetId"] = "gone-1"
    with pytest.raises(
        OperationError, match="operation 0: 'n0' does not hold a registered widget"
    ):
        apply(doc, {"op": "rename", "id": "n0", "name": "Revenue"})


def test_props_written_at_an_older_version_are_migrated() -> None:
    widget_types = canvas_widget_types()
    chart = widget_types["chart"]
    widget_types["chart"] = type(
        "ChartV2",
        (chart,),
        {"schema_version": 2, "migrators": {1: lambda p: {"metric": p["measure"]}}},
    )

    def run(
        *raw: dict[str, Any], pending: dict[str, StoredWidget] | None = None
    ) -> dict[str, Any]:
        return apply_operations(
            empty_definition(),
            ops(*raw),
            widget_types=widget_types,
            resolver=FakeResolver(),
            pending=pending,
        )[0]

    pending: dict[str, StoredWidget] = {}
    added = run(
        {
            "op": "add",
            "id": "a",
            "widgetType": "chart",
            "props": {"measure": "sum"},
            "schemaVersion": 1,
        },
        {"op": "set_props", "id": "a", "props": {"measure": "avg"}, "schemaVersion": 1},
        pending=pending,
    )
    widget = pending[added["nodes"]["a"]["widgetId"]]
    assert widget.props == {"metric": "avg"}
    assert widget.schema_version == 2
    with pytest.raises(OperationError, match="supports up to 2"):
        run({"op": "add", "widgetType": "chart", "props": {}, "schemaVersion": 3})


def test_set_props_needs_a_widget_the_user_may_change() -> None:
    doc = build(add("chart-1"))

    with pytest.raises(OperationError, match="may not change widget 'chart-1'"):
        apply(
            doc,
            {"op": "set_props", "id": "n0", "props": {}},
            resolver=FakeResolver(readonly={"chart-1"}),
        )
    doc["nodes"]["n0"]["widgetId"] = "missing-1"
    with pytest.raises(OperationError, match="no longer exists"):
        apply(doc, {"op": "set_props", "id": "n0", "props": {}})


def test_props_are_only_validated_where_written() -> None:
    doc = build(
        {"op": "add", "widgetType": "markdown", "props": {"title": "A"}},
        add("chart-1"),
    )
    # Stored props a newer widget no longer accepts don't block other edits.
    doc["nodes"]["n0"]["props"] = {"retired": True}

    result, _ = apply(doc, {"op": "place", "id": "n1", "layout": {"colSpan": 6}})

    assert result["nodes"]["n0"]["props"] == {"retired": True}
    with pytest.raises(DefinitionValidationError, match="retired"):
        apply(doc, {"op": "set_props", "id": "n0", "props": {"retired": True}})


def test_add_into_a_leaf_is_rejected() -> None:
    with pytest.raises(OperationError, match="'n0' cannot hold children"):
        build(add("chart-1"), add("chart-2", parent="n0"))


def changed_rules(widget_type: str, **changes: Any) -> dict[str, type[Widget]]:
    """The test widgets, with ``widget_type``'s behavior or UI changed after saving."""
    widget_types = canvas_widget_types()
    base = widget_types[widget_type]
    ui_fields = {f.name for f in dataclasses.fields(WidgetUi)}
    ui = {k: v for k, v in changes.items() if k in ui_fields}
    behavior = {k: v for k, v in changes.items() if k not in ui_fields}
    widget_types[widget_type] = type(
        f"Changed{base.__name__}",
        (base,),
        {
            "behavior": dataclasses.replace(base.behavior, **behavior),
            "ui": dataclasses.replace(base.ui, **ui),
        },
    )
    return widget_types


def apply_with(
    rules: dict[str, type[Widget]], doc: dict[str, Any], *raw: dict[str, Any]
) -> dict[str, Any]:
    return apply_operations(
        doc,
        ops(*raw),
        widget_types=rules,
        resolver=FakeResolver(),
        new_id=sequential_ids(),
    )[0]


def test_a_tightened_size_rule_only_applies_to_touched_nodes() -> None:
    doc = build(add("chart-1", layout={"colSpan": 24}), add("chart-2"))
    rules = changed_rules("chart", max_col_span=12)

    result = apply_with(
        rules, doc, {"op": "place", "id": "n1", "layout": {"colSpan": 6}}
    )

    assert result["nodes"]["n0"]["layout"]["colSpan"] == 24
    with pytest.raises(DefinitionValidationError, match="above the maximum of 12"):
        apply_with(rules, doc, {"op": "place", "id": "n0", "layout": {"colSpan": 24}})


def test_a_tightened_nesting_rule_only_applies_to_touched_nodes() -> None:
    doc = build(add("group"), add("chart-1", parent="n0"))
    rules = changed_rules("group", accepted_children=frozenset({"filter"}))

    result = apply_with(rules, doc, add("chart-2", id=GROUP_ID))

    assert result["nodes"]["n0"]["children"] == ["n1"]
    with pytest.raises(DefinitionValidationError, match="cannot be placed in group"):
        apply_with(rules, doc, {"op": "move", "id": "n1", "parent": "n0", "index": 0})


def test_a_layout_from_a_replaced_child_model_is_kept_as_stored() -> None:
    doc = build(add("board"), add("chart-1", parent="n0", layout={"lane": "todo"}))
    rules = changed_rules("board", child_layout_model=None, grid_columns=12)

    result = apply_with(rules, doc, add("chart-2", id=GROUP_ID))

    assert result["nodes"]["n1"]["layout"] == {"lane": "todo"}


def test_unresolved_container_keeps_its_children_but_takes_no_new_ones() -> None:
    doc = build(add("group"), add("chart-1", parent="n0"), add("chart-2"))
    # The group's widget type is no longer registered.
    unregistered, _ = apply_operations(
        doc,
        ops({"op": "place", "id": "n2", "layout": {"colSpan": 6}}),
        widget_types={},
        resolver=FakeResolver(),
    )

    assert unregistered["nodes"]["n0"]["children"] == ["n1"]
    with pytest.raises(OperationError, match="cannot hold children"):
        apply_operations(
            unregistered,
            ops({"op": "move", "id": "n2", "parent": "n0"}),
            widget_types={},
            resolver=FakeResolver(),
        )


def test_remove_drops_the_subtree() -> None:
    doc = build(add("group"), add("chart-1", parent="n0"), add("chart-2"))

    result, applied = apply(doc, {"op": "remove", "id": "n0"})

    assert set(result["nodes"]) == {"n2"}
    assert result["root"]["children"] == ["n2"]
    assert set(applied[0].touched) == {
        Touch("n0", FieldGroup.TREE),
        Touch("n1", FieldGroup.TREE),
    }


def test_move_reparents_and_resets_layout() -> None:
    doc = build(add("chart-1", layout={"col": 1, "row": 1, "colSpan": 6}), add("group"))

    result, _ = apply(doc, {"op": "move", "id": "n0", "parent": "n1"})

    assert result["root"]["children"] == ["n1"]
    assert result["nodes"]["n1"]["children"] == ["n0"]
    assert result["nodes"]["n0"]["layout"] == {}


def test_a_move_gives_the_spans_it_leaves_out_the_widgets_default_size() -> None:
    # As ``add`` does. Re-flowed at one row, a widget that needs two is refused.
    rules = changed_rules("filter", default_size=(6, 2), min_row_span=2)
    doc, _ = apply_operations(
        empty_definition(),
        ops(add("filterbar", id="bar"), add("filter-1", id="f")),
        widget_types=rules,
        resolver=FakeResolver(),
    )

    def spans(op: dict[str, Any]) -> tuple[int, int]:
        moved, _ = apply_operations(
            doc, ops(op), widget_types=rules, resolver=FakeResolver()
        )
        layout = moved["nodes"]["f"]["layout"]
        return layout["colSpan"], layout["rowSpan"]

    assert spans({"op": "move", "id": "f", "parent": "bar"}) == (6, 2)
    assert spans(
        {"op": "move", "id": "f", "parent": "bar", "layout": {"col": 7, "row": 1}}
    ) == (6, 2)


def test_a_bar_that_stacks_its_filters_holds_them_one_row_each() -> None:
    # Each of its rows holds a whole filter, so a widget's row minimum, which
    # counts the canvas's rows, doesn't apply there.
    rules = stacking_widget_types()
    rules["filter"] = type(
        "SizedFilter",
        (rules["filter"],),
        {"ui": WidgetUi(default_size=(6, 2), min_row_span=2)},
    )
    doc = normalize_definition(
        canvas(
            {
                "across": filter_bar("horizontal", []),
                "down": {
                    **filter_bar("vertical", []),
                    "layout": {"col": 1, "row": 5, "colSpan": 24, "rowSpan": 4},
                },
                "f": node("filter-1", layout={"col": 1, "row": 9, "rowSpan": 2}),
            },
            children=["across", "down", "f"],
        ),
        rules,
        FakeResolver(),
    )
    one_row = {"col": 1, "row": 1, "colSpan": 24, "rowSpan": 1}

    def applied(*raw: dict[str, Any]) -> dict[str, Any]:
        result, _ = apply_operations(
            doc, ops(*raw), widget_types=rules, resolver=FakeResolver()
        )
        return result["nodes"]["f"]["layout"]

    assert applied({"op": "move", "id": "f", "parent": "down"}) == {}
    assert (
        applied(
            {"op": "move", "id": "f", "parent": "down"},
            {"op": "place", "id": "f", "layout": one_row},
        )
        == one_row
    )
    with pytest.raises(
        DefinitionValidationError, match="rowSpan 1 is below the minimum of 2"
    ):
        applied(
            {"op": "move", "id": "f", "parent": "across"},
            {"op": "place", "id": "f", "layout": one_row},
        )


def test_a_bar_that_stacks_its_filters_grows_none_on_a_drop_or_a_tidy() -> None:
    # Dropped beside a one-row filter, or evened out by a tidy, a filter grows
    # to its row's height, clamped to its row limits. In a vertical bar none
    # apply, so it stays one row rather than taking the two a canvas row needs.
    rules = stacking_widget_types()
    half = {"col": 1, "row": 1, "colSpan": 12, "rowSpan": 1}
    doc = normalize_definition(
        canvas(
            {
                "down": filter_bar("vertical", ["g", "f"]),
                "g": node("filter-1", layout=half),
                "f": node("filter-2", layout={**half, "row": 2}),
            },
            children=["down"],
        ),
        rules,
        FakeResolver(),
    )

    def applied(op: dict[str, Any]) -> dict[str, Any]:
        result, _ = apply_operations(
            doc, ops(op), widget_types=rules, resolver=FakeResolver()
        )
        return result["nodes"]

    dropped = applied({"op": "place", "id": "f", "layout": {**half, "col": 13}})
    tidied = applied({"op": "tidy", "parent": "down"})

    assert dropped["f"]["layout"] == {**half, "col": 13}
    assert [tidied[child]["layout"]["rowSpan"] for child in ("g", "f")] == [1, 1]


def test_a_touched_widget_under_its_row_minimum_grows_to_it() -> None:
    # Saved before the minimum, a one-row filter grows to two rows when an
    # operation touches it without asking for a height, as a tidy grows it,
    # rather than refusing the operation. What it now overlaps is pushed
    # straight down; nothing else moves, the gap above "far" included.
    rules = stacking_widget_types()
    doc = canvas(
        {
            "f": node(
                "filter-1", layout={"col": 1, "row": 1, "colSpan": 6, "rowSpan": 1}
            ),
            "c": node(
                "chart-1", layout={"col": 1, "row": 2, "colSpan": 12, "rowSpan": 4}
            ),
            "side": node(
                "chart-2", layout={"col": 13, "row": 1, "colSpan": 12, "rowSpan": 2}
            ),
            "far": node(
                "chart-3", layout={"col": 1, "row": 20, "colSpan": 24, "rowSpan": 2}
            ),
        }
    )

    def applied(*raw: dict[str, Any]) -> dict[str, Any]:
        result, _ = apply_operations(
            doc, ops(*raw), widget_types=rules, resolver=FakeResolver()
        )
        return {node_id: n["layout"] for node_id, n in result["nodes"].items()}

    reordered = applied({"op": "move", "id": "f", "parent": ROOT_ID, "index": 0})
    moved = applied(
        {"op": "place", "id": "f", "layout": {"col": 1, "row": 1, "colSpan": 6}}
    )

    for layouts in (reordered, moved):
        assert layouts["f"]["rowSpan"] == 2
        assert (layouts["c"]["col"], layouts["c"]["row"]) == (1, 3)
        assert layouts["side"] == doc["nodes"]["side"]["layout"]
        assert layouts["far"] == doc["nodes"]["far"]["layout"]
    # Asked for by name, a height under the minimum is still refused.
    one_row = {"col": 1, "row": 1, "colSpan": 6, "rowSpan": 1}
    for asked in (
        {"op": "place", "id": "f", "layout": {"rowSpan": 1}},
        {"op": "move", "id": "f", "parent": ROOT_ID, "layout": one_row},
        add("filter-2", layout={**one_row, "row": 10}),
    ):
        with pytest.raises(
            DefinitionValidationError, match="rowSpan 1 is below the minimum of 2"
        ):
            applied(asked)


def test_a_touched_widget_grows_to_its_minimum_before_a_tidy_evens_it_out() -> None:
    # A tidy leaves a widget with another stacked under it at its own height,
    # so it grows that one first, pushing the one under it down.
    rules = stacking_widget_types()
    doc = canvas(
        {
            "f": node(
                "filter-1", layout={"col": 1, "row": 1, "colSpan": 6, "rowSpan": 1}
            ),
            "g": node(
                "chart-1", layout={"col": 1, "row": 2, "colSpan": 6, "rowSpan": 1}
            ),
            "tall": node(
                "chart-2", layout={"col": 7, "row": 1, "colSpan": 6, "rowSpan": 4}
            ),
        }
    )

    result, _ = apply_operations(
        doc,
        ops({"op": "move", "id": "f", "parent": ROOT_ID, "index": 0}, {"op": "tidy"}),
        widget_types=rules,
        resolver=FakeResolver(),
    )

    assert result["nodes"]["f"]["layout"]["rowSpan"] == 2
    assert result["nodes"]["g"]["layout"]["row"] == 3


def test_a_bar_that_stops_stacking_grows_its_filters_to_their_minimum() -> None:
    # Set horizontal, a converted vertical bar's one-row filters fall under the
    # canvas's two-row minimum, so they grow to it, each pushing the next down.
    rules = stacking_widget_types()
    one_row = {"col": 1, "row": 1, "colSpan": 24, "rowSpan": 1}
    doc = canvas(
        {
            "bar": filter_bar("vertical", ["f", "g"]),
            "f": node("filter-1", layout=one_row),
            "g": node("filter-2", layout={**one_row, "row": 2}),
        },
        children=["bar"],
    )

    def layouts(orientation: str) -> list[dict[str, Any]]:
        result, _ = apply_operations(
            doc,
            ops(
                {"op": "set_props", "id": "bar", "props": {"orientation": orientation}}
            ),
            widget_types=rules,
            resolver=FakeResolver(),
        )
        return [result["nodes"][child]["layout"] for child in ("f", "g")]

    assert layouts("horizontal") == [
        {**one_row, "rowSpan": 2},
        {**one_row, "row": 3, "rowSpan": 2},
    ]
    assert layouts("vertical") == [one_row, {**one_row, "row": 2}]


def test_a_bar_that_starts_stacking_gives_its_filters_one_row_each() -> None:
    # Set back to vertical, a bar holds each filter in one row, as a move into
    # it does, and closes the gaps the rows they gave up leave. A height the
    # same batch names is kept, and one already vertical is left as it is.
    rules = stacking_widget_types()
    two_rows = {"col": 1, "row": 1, "colSpan": 24, "rowSpan": 2}
    doc = canvas(
        {
            "bar": filter_bar("horizontal", ["f", "g", "auto"]),
            "f": node("filter-1", layout=two_rows),
            "g": node("filter-2", layout={**two_rows, "row": 3}),
            "auto": node("filter-3", layout={"rowSpan": 2}),
        },
        children=["bar"],
    )
    vertical = {"op": "set_props", "id": "bar", "props": {"orientation": "vertical"}}
    named = {"op": "place", "id": "f", "layout": {**two_rows, "rowSpan": 3}}

    def applied(before: dict[str, Any], *raw: dict[str, Any]) -> dict[str, Any]:
        result, _ = apply_operations(
            before, ops(*raw), widget_types=rules, resolver=FakeResolver()
        )
        return result

    def placed(result: dict[str, Any]) -> list[tuple[int, int]]:
        rects = render_context(result, rules, FakeResolver())["placements"]
        return [(rects[c]["row"], rects[c]["rowSpan"]) for c in ("f", "g", "auto")]

    stacked = applied(doc, vertical)

    assert placed(stacked) == [(1, 1), (2, 1), (3, 1)]
    assert placed(applied(doc, named, vertical)) == [(1, 3), (4, 1), (5, 1)]
    resized = applied(stacked, named)
    assert placed(applied(resized, vertical)) == placed(resized)


def test_a_bar_created_horizontal_stacks_its_filters_at_full_width() -> None:
    # Filters added to a horizontal bar sit side by side at their default size.
    # Set vertical, the bar holds them one under another, across its width and
    # in reading order, whichever order it lists them in. A height the same
    # batch names is kept.
    def applied(before: dict[str, Any], *raw: dict[str, Any]) -> dict[str, Any]:
        result, _ = apply_operations(before, ops(*raw), resolver=FakeResolver())
        return result

    def placed(result: dict[str, Any]) -> dict[str, tuple[int, int, int, int]]:
        rects = render_context(result, resolver=FakeResolver())["placements"]
        return {
            child: tuple(
                rects[child][key] for key in ("col", "row", "colSpan", "rowSpan")
            )
            for child in ("f", "g", "h")
        }

    doc = applied(
        empty_definition(),
        {"op": "add", "id": "bar", "widgetType": "filter.bar"},
        add("filter.select-1", id="f", parent="bar"),
        add("filter.select-2", id="g", parent="bar"),
        add("filter.select-3", id="h", parent="bar"),
    )
    vertical = {"op": "set_props", "id": "bar", "props": {"orientation": "vertical"}}
    named = {
        "op": "place",
        "id": "g",
        "layout": {"col": 7, "row": 1, "colSpan": 6, "rowSpan": 3},
    }

    assert placed(doc) == {"f": (1, 1, 6, 2), "g": (7, 1, 6, 2), "h": (13, 1, 6, 2)}
    assert placed(applied(doc, vertical)) == {
        "f": (1, 1, 24, 1),
        "g": (1, 2, 24, 1),
        "h": (1, 3, 24, 1),
    }
    assert placed(applied(doc, named, vertical)) == {
        "f": (1, 1, 24, 1),
        "g": (1, 2, 24, 3),
        "h": (1, 5, 24, 1),
    }

    listed_backwards = copy.deepcopy(doc)
    for child, col in (("f", 1), ("g", 7), ("h", 13)):
        layout = {"col": col, "row": 1, "colSpan": 6, "rowSpan": 2}
        listed_backwards["nodes"][child]["layout"] = layout
    listed_backwards["nodes"]["bar"]["children"] = ["h", "g", "f"]

    assert placed(listed_backwards) == placed(doc)
    assert placed(applied(listed_backwards, vertical)) == placed(applied(doc, vertical))


def test_a_bar_with_no_grid_starts_stacking_without_placing_its_filters() -> None:
    rules = stacking_widget_types()
    bar = rules["filterbar"]
    rules["filterbar"] = type(
        "GridlessBar",
        (bar,),
        {"behavior": dataclasses.replace(bar.behavior, grid_columns=None)},
    )
    doc = canvas(
        {"bar": filter_bar("horizontal", ["f"]), "f": node("filter-1", layout={})},
        children=["bar"],
    )

    result = apply_with(
        rules,
        doc,
        {"op": "set_props", "id": "bar", "props": {"orientation": "vertical"}},
    )

    assert result["nodes"]["f"]["layout"] == {}


def test_props_need_a_registered_widget_to_check_them() -> None:
    doc = canvas({"old": inline("retired", {"a": 1})}, children=["old"])

    with pytest.raises(OperationError, match="does not hold a registered widget"):
        apply(doc, {"op": "set_props", "id": "old", "props": {"a": 2}})


def test_a_widget_a_batch_adds_and_removes_is_kept_only_when_asked() -> None:
    # A draft keeps it, since replaying its history needs it.
    batch = ops(
        {"op": "add", "id": "c", "widgetType": "chart", "name": "Sales"},
        {"op": "remove", "id": "c"},
    )

    def pending(keep_unplaced: bool) -> list[str]:
        widgets: dict[str, StoredWidget] = {}
        apply_operations(
            empty_definition(),
            batch,
            widget_types=canvas_widget_types(),
            resolver=FakeResolver(),
            pending=widgets,
            keep_unplaced=keep_unplaced,
        )
        return [widget.name for widget in widgets.values()]

    assert pending(keep_unplaced=True) == ["Sales"]
    assert pending(keep_unplaced=False) == []


def test_a_vertical_filter_bar_is_as_tall_after_a_round_trip_to_horizontal() -> None:
    # The same, with the registered filter bar and filters: five canvas rows
    # hold two filters, where two rows each would need seven.
    one_row = {"col": 1, "row": 1, "colSpan": 24, "rowSpan": 1}
    doc = canvas(
        {
            "bar": inline(
                "filter.bar",
                {"orientation": "vertical"},
                layout={"col": 1, "row": 1, "colSpan": 24, "rowSpan": 5},
                children=["f", "g"],
            ),
            "f": node("filter.select-1", layout=one_row),
            "g": node("filter.time_range-1", layout={**one_row, "row": 2}),
        },
        children=["bar"],
    )

    result = doc
    for orientation in ("horizontal", "vertical"):
        result, _ = apply_operations(
            result,
            ops(
                {"op": "set_props", "id": "bar", "props": {"orientation": orientation}}
            ),
            resolver=FakeResolver(),
        )

    rects = render_context(result, resolver=FakeResolver())["placements"]
    assert [(rects[child]["row"], rects[child]["rowSpan"]) for child in ("f", "g")] == [
        (1, 1),
        (2, 1),
    ]
    assert result["nodes"]["bar"]["layout"]["rowSpan"] == 5


def test_a_height_named_as_its_bar_stops_stacking_is_still_refused() -> None:
    # Growing the filters of a bar set horizontal doesn't cover one the same
    # batch gives a height by name, whichever operation comes first.
    one_row = {"col": 1, "row": 1, "colSpan": 24, "rowSpan": 1}
    doc = canvas(
        {
            "bar": filter_bar("vertical", ["f", "g"]),
            "f": node("filter-1", layout=one_row),
            "g": node("filter-2", layout={**one_row, "row": 2}),
        },
        children=["bar"],
    )
    batch = [
        {"op": "set_props", "id": "bar", "props": {"orientation": "horizontal"}},
        {"op": "place", "id": "f", "layout": {"rowSpan": 1}},
    ]

    for raw in (batch, batch[::-1]):
        with pytest.raises(
            DefinitionValidationError, match="rowSpan 1 is below the minimum of 2"
        ) as refused:
            apply_operations(
                doc,
                ops(*raw),
                widget_types=stacking_widget_types(),
                resolver=FakeResolver(),
            )
        # Only the filter whose height was named: the other one grows.
        assert [issue.path for issue in refused.value.issues] == ["/nodes/f/layout"]


def test_a_widget_grown_beside_one_that_no_longer_fits_is_saved_as_it_renders() -> None:
    # "wide" overflows the group's 12 columns, so it stays as stored and is
    # placed anew on every read. Where "f" is saved has to hold with "wide"
    # placed that way: on row 1, it would render on row 3 and the next edit
    # would move it there.
    rules = stacking_widget_types()
    wide = {"col": 10, "row": 1, "colSpan": 12, "rowSpan": 1}
    doc = canvas(
        {
            "group": inline(
                "group",
                layout={"col": 1, "row": 1, "colSpan": 24, "rowSpan": 6},
                children=["side", "wide", "f"],
            ),
            "side": node(
                "chart-1", layout={"col": 7, "row": 1, "colSpan": 3, "rowSpan": 1}
            ),
            "wide": node("chart-2", layout=wide),
            "f": node(
                "filter-1", layout={"col": 1, "row": 1, "colSpan": 6, "rowSpan": 1}
            ),
        },
        children=["group"],
    )

    def touched(before: dict[str, Any]) -> dict[str, Any]:
        result, _ = apply_operations(
            before,
            ops({"op": "move", "id": "f", "parent": "group", "index": 2}),
            widget_types=rules,
            resolver=FakeResolver(),
        )
        return result

    first = touched(doc)
    layouts = {node_id: n["layout"] for node_id, n in first["nodes"].items()}
    rendered = render_context(first, rules, FakeResolver())["placements"]

    assert layouts["f"]["rowSpan"] == 2
    assert layouts["wide"] == wide
    assert {child: layouts[child] for child in ("side", "f")} == {
        child: rendered[child] for child in ("side", "f")
    }
    second = touched(first)
    assert {node_id: n["layout"] for node_id, n in second["nodes"].items()} == layouts


def test_a_converted_vertical_filter_bar_set_horizontal_grows_its_filters() -> None:
    # The same, with the registered filter bar and filters.
    one_row = {"col": 1, "row": 1, "colSpan": 24, "rowSpan": 1}
    doc = canvas(
        {
            "bar": inline(
                "filter.bar",
                {"orientation": "vertical"},
                layout={"col": 1, "row": 1, "colSpan": 24, "rowSpan": 4},
                children=["f", "g"],
            ),
            "f": node("filter.select-1", layout=one_row),
            "g": node("filter.time_range-1", layout={**one_row, "row": 2}),
        },
        children=["bar"],
    )

    result, _ = apply_operations(
        doc,
        ops({"op": "set_props", "id": "bar", "props": {"orientation": "horizontal"}}),
        resolver=FakeResolver(),
    )

    assert [result["nodes"][child]["layout"] for child in ("f", "g")] == [
        {**one_row, "rowSpan": 2},
        {**one_row, "row": 3, "rowSpan": 2},
    ]


def test_move_puts_a_node_at_the_index_it_was_given_and_leaves_it_there() -> None:
    """
    The half of a drag between grids the client cannot see.

    A ``move`` takes the index the client chose and does not reorder by where
    the node landed, the way ``place`` does. The client's preview of the
    destination runs a ``place``, which does reorder -- so the two agree only
    because it reorders the node back to the index it was already at. If this
    ever started reordering, the destination would settle one way on screen
    and another on the write, with nothing to say so.
    """
    doc = build(
        add("group", id="g"),
        add("chart-1", parent="g", layout=_layout(1, 1, 12, 2)),
        add("chart-2", parent="g", layout=_layout(1, 3, 12, 2)),
        add("chart-3", layout=_layout(1, 1, 24, 2)),
    )

    # Dropped at the top of the group, which is where index 0 puts it.
    result, _ = apply(
        doc,
        {
            "op": "move",
            "id": "n2",
            "parent": "g",
            "index": 0,
            "layout": _layout(1, 1, 12, 2),
        },
    )

    assert result["nodes"]["g"]["children"] == ["n2", "n0", "n1"]


def test_move_into_own_descendant_fails() -> None:
    doc = build(add("group-1"), add("group-2", parent="n0"))

    with pytest.raises(OperationError, match="into itself or its descendants"):
        apply(doc, {"op": "move", "id": "n0", "parent": "n1"})


def test_a_placed_node_wins_the_spot_it_lands_on() -> None:
    doc = build(
        add("chart-1", layout={"col": 1, "row": 1, "colSpan": 12, "rowSpan": 2}),
        add("chart-2", layout={"col": 13, "row": 1, "colSpan": 12}),
    )

    result, applied = apply(
        doc, {"op": "place", "id": "n1", "layout": {"col": 1, "row": 1, "colSpan": 24}}
    )

    assert result["root"]["children"] == ["n1", "n0"]
    assert result["nodes"]["n1"]["layout"] == {"col": 1, "row": 1, "colSpan": 24}
    assert result["nodes"]["n0"]["layout"]["row"] == 2
    assert applied[0].touched == [Touch("n1", FieldGroup.LAYOUT)]


def test_a_node_dropped_between_two_others_pushes_only_the_lower_one() -> None:
    doc = build(
        add(
            "chart-1",
            id="top",
            layout={"col": 1, "row": 1, "colSpan": 24, "rowSpan": 2},
        ),
        add(
            "chart-2",
            id="bottom",
            layout={"col": 1, "row": 3, "colSpan": 24, "rowSpan": 2},
        ),
        add(
            "chart-3",
            id="last",
            layout={"col": 1, "row": 5, "colSpan": 24, "rowSpan": 2},
        ),
    )

    result, _ = apply(
        doc,
        {
            "op": "place",
            "id": "last",
            "layout": {"col": 1, "row": 3, "colSpan": 24, "rowSpan": 2},
        },
    )

    assert result["root"]["children"] == ["top", "last", "bottom"]
    assert result["nodes"]["top"]["layout"]["row"] == 1
    assert result["nodes"]["last"]["layout"]["row"] == 3
    assert result["nodes"]["bottom"]["layout"]["row"] == 5


def test_a_placed_node_keeps_its_order_when_it_lands_on_nothing() -> None:
    doc = build(
        add("chart-1", id="a", layout={"col": 1, "row": 1, "colSpan": 12}),
        add("chart-2", id="b", layout={"col": 13, "row": 1, "colSpan": 12}),
    )

    result, _ = apply(
        doc,
        {"op": "place", "id": "a", "layout": {"col": 1, "row": 4, "colSpan": 12}},
    )

    assert result["root"]["children"] == ["b", "a"]
    assert result["nodes"]["a"]["layout"]["row"] == 4
    assert result["nodes"]["b"]["layout"]["row"] == 1


def test_a_container_grows_to_fit_a_child_pushed_down() -> None:
    doc = build(
        add(
            "group", id="kpis", layout={"col": 1, "row": 1, "colSpan": 24, "rowSpan": 4}
        ),
        # The group is 12 columns wide, and each child fills it: there is no
        # room beside them, so a collision can only be resolved downwards --
        # which is what makes this a test of the container growing.
        add(
            "chart-1",
            id="a",
            parent="kpis",
            layout={"col": 1, "row": 1, "colSpan": 12, "rowSpan": 4},
        ),
        add(
            "chart-2",
            id="b",
            parent="kpis",
            layout={"col": 1, "row": 5, "colSpan": 12, "rowSpan": 4},
        ),
        add(
            "chart-3",
            id="below",
            layout={"col": 1, "row": 5, "colSpan": 24, "rowSpan": 4},
        ),
    )

    result, _ = apply(
        doc,
        {
            "op": "place",
            "id": "b",
            "layout": {"col": 1, "row": 1, "colSpan": 12, "rowSpan": 4},
        },
    )

    # b takes a's spot and pushes it down, the group grows to hold a, and what
    # was below the group is pushed down in turn instead of being drawn over.
    assert result["nodes"]["b"]["layout"]["row"] == 1
    assert result["nodes"]["a"]["layout"]["row"] == 5
    assert result["nodes"]["kpis"]["layout"]["rowSpan"] == 8
    assert result["nodes"]["below"]["layout"]["row"] == 9


def test_a_container_shrinks_when_its_bottom_child_is_removed() -> None:
    doc = build(
        add(
            "group", id="kpis", layout={"col": 1, "row": 1, "colSpan": 24, "rowSpan": 8}
        ),
        add(
            "chart-1",
            id="a",
            parent="kpis",
            layout={"col": 1, "row": 1, "colSpan": 12, "rowSpan": 4},
        ),
        add(
            "chart-2",
            id="b",
            parent="kpis",
            layout={"col": 1, "row": 5, "colSpan": 12, "rowSpan": 4},
        ),
        add(
            "chart-3",
            id="below",
            layout={"col": 1, "row": 9, "colSpan": 24, "rowSpan": 4},
        ),
    )

    result, _ = apply(doc, {"op": "remove", "id": "b"})

    # No empty band where b was: the group closes around a. What sat below
    # the group stays put; only a tidy pulls it up.
    assert result["nodes"]["kpis"]["layout"]["rowSpan"] == 4
    assert result["nodes"]["below"]["layout"]["row"] == 9


def test_a_container_shrinks_when_a_child_is_moved_out_of_it() -> None:
    doc = build(
        add(
            "group", id="kpis", layout={"col": 1, "row": 1, "colSpan": 24, "rowSpan": 8}
        ),
        add(
            "chart-1",
            id="a",
            parent="kpis",
            layout={"col": 1, "row": 1, "colSpan": 12, "rowSpan": 4},
        ),
        add(
            "chart-2",
            id="b",
            parent="kpis",
            layout={"col": 1, "row": 5, "colSpan": 12, "rowSpan": 4},
        ),
    )

    result, _ = apply(doc, {"op": "move", "id": "b", "parent": ROOT_ID})

    assert result["nodes"]["kpis"]["layout"]["rowSpan"] == 4


def test_a_container_shrinks_when_a_container_inside_it_does() -> None:
    doc = build(
        add(
            "group",
            id="outer",
            layout={"col": 1, "row": 1, "colSpan": 24, "rowSpan": 9},
        ),
        add(
            "group",
            id="inner",
            parent="outer",
            layout={"col": 1, "row": 1, "colSpan": 12, "rowSpan": 8},
        ),
        add(
            "chart-1",
            id="a",
            parent="inner",
            layout={"col": 1, "row": 1, "colSpan": 6, "rowSpan": 4},
        ),
        add(
            "chart-2",
            id="b",
            parent="inner",
            layout={"col": 1, "row": 5, "colSpan": 6, "rowSpan": 4},
        ),
    )

    result, _ = apply(doc, {"op": "remove", "id": "b"})

    # No empty band in the outer group where the inner one gave rows back.
    assert result["nodes"]["inner"]["layout"]["rowSpan"] == 4
    assert result["nodes"]["outer"]["layout"]["rowSpan"] == 4


def test_a_tabs_container_shrinks_when_a_tab_loses_content() -> None:
    doc = build(
        add("tabs", id="t", layout=_layout(1, 1, 24, 10)),
        add("tab", id="tab", parent="t"),
        add("chart-1", parent="tab", layout=_layout(1, 1, 12, 4)),
        add("chart-2", id="b", parent="tab", layout=_layout(1, 5, 12, 4)),
        add("chart-3", id="below", layout=_layout(1, 11, 24, 2)),
    )

    result, _ = apply(doc, {"op": "remove", "id": "b"})

    assert result["nodes"]["t"]["layout"]["rowSpan"] == 4
    assert result["nodes"]["below"]["layout"]["row"] == 11


def test_a_container_does_not_shrink_below_its_minimum() -> None:
    rules = changed_rules("group", min_row_span=6)
    doc = apply_with(
        rules,
        empty_definition(),
        add("group", id="g", layout=_layout(1, 1, 24, 8)),
        add("chart-1", parent="g", layout=_layout(1, 1, 6, 2)),
        add("chart-2", id="b", parent="g", layout=_layout(1, 3, 6, 6)),
    )

    result, _ = apply_operations(
        doc,
        ops({"op": "remove", "id": "b"}),
        widget_types=rules,
        resolver=FakeResolver(),
    )

    assert result["nodes"]["g"]["layout"]["rowSpan"] == 6


def test_a_container_keeps_a_height_its_children_fit_in() -> None:
    doc = build(
        add(
            "group", id="kpis", layout={"col": 1, "row": 1, "colSpan": 24, "rowSpan": 6}
        ),
        add(
            "chart-1",
            parent="kpis",
            layout={"col": 1, "row": 1, "colSpan": 6, "rowSpan": 2},
        ),
    )

    assert doc["nodes"]["kpis"]["layout"]["rowSpan"] == 6


def test_an_invalid_result_names_the_operation_that_caused_it() -> None:
    with pytest.raises(DefinitionValidationError) as excinfo:
        apply(
            empty_definition(),
            add("chart-1"),
            {"op": "add", "widgetType": "chart", "props": {"x": 1}},
            add("chart-2"),
        )

    assert excinfo.value.operation == 1


def test_all_operations_apply_or_none_do() -> None:
    doc = build(add("chart-1", id=GROUP_ID))

    with pytest.raises(DefinitionValidationError):
        apply(doc, add("chart-2"), add("tab"))
    assert list(doc["nodes"]) == [GROUP_ID]


def test_unknown_node() -> None:
    with pytest.raises(OperationError, match="unknown node 'nope'"):
        build({"op": "place", "id": "nope", "layout": {}})


@pytest.mark.parametrize(
    "earlier,later,expected",
    [
        # Drags of different nodes never collide.
        ([Touch("a", FieldGroup.LAYOUT)], [Touch("b", FieldGroup.LAYOUT)], set()),
        # Two drags of the same node do.
        ([Touch("a", FieldGroup.LAYOUT)], [Touch("a", FieldGroup.LAYOUT)], {"a"}),
        # Removing or moving a node collides with any edit to it.
        ([Touch("a", FieldGroup.TREE)], [Touch("a", FieldGroup.LAYOUT)], {"a"}),
        ([Touch("a", FieldGroup.LAYOUT)], [Touch("a", FieldGroup.TREE)], {"a"}),
    ],
)
def test_overlapping(
    earlier: list[Touch], later: list[Touch], expected: set[str]
) -> None:
    assert overlapping(earlier, later) == expected


def test_set_settings_replaces_one_section_and_null_resets_it() -> None:
    doc = build(
        add("chart-1"),
        {"op": "set_settings", "key": "refresh", "value": {"interval": 300}},
        {"op": "set_settings", "key": "colors", "value": {"scheme": "supersetColors"}},
    )

    assert doc["settings"]["refresh"] == {"interval": 300, "stagger": 0, "exempt": []}
    assert doc["settings"]["colors"]["scheme"] == "supersetColors"

    reset, applied = apply(doc, {"op": "set_settings", "key": "refresh", "value": None})

    assert reset["settings"]["refresh"]["interval"] == 0
    assert reset["settings"]["colors"]["scheme"] == "supersetColors"
    assert applied[0].touched == [Touch(SETTINGS_ID, FieldGroup.REFRESH)]


def test_settings_sections_do_not_overlap_each_other() -> None:
    refresh = named_touches(
        ops({"op": "set_settings", "key": "refresh", "value": {"interval": 60}})
    )
    colors = named_touches(ops({"op": "set_settings", "key": "colors", "value": {}}))

    assert overlapping(refresh, colors) == set()
    assert overlapping(refresh, refresh) == {SETTINGS_ID}


def test_removing_a_node_drops_its_refresh_exemption() -> None:
    doc = build(
        add("chart-1"),
        add("chart-2"),
        {"op": "set_settings", "key": "refresh", "value": {"exempt": ["n0", "n1"]}},
    )

    result, applied = apply(doc, {"op": "remove", "id": "n0"})

    assert result["settings"]["refresh"]["exempt"] == ["n1"]
    assert Touch(SETTINGS_ID, FieldGroup.REFRESH) in applied[0].touched


def test_replaying_a_draft_resolves_where_the_draft_resolved() -> None:
    """
    Where layout is resolved decides the result, so the replay has to resolve
    at the same boundaries the draft did: once per request.

    Two cases pull in opposite directions, which is why neither "one resolve
    for the log" nor "one resolve per operation" is right.
    """
    from superset.commands.canvas.apply_ops import apply_batches

    rules, resolver = canvas_widget_types(), FakeResolver()

    def row(node: str, at: int) -> dict[str, Any]:
        return {
            "op": "place",
            "id": node,
            "layout": {"col": 1, "row": at, "colSpan": 24, "rowSpan": 1},
        }

    def stack(count: int, span: int = 1) -> dict[str, Any]:
        return build(
            *(
                add(
                    f"chart-{i + 1}",
                    layout={
                        "col": 1,
                        "row": i * span + 1,
                        "colSpan": 24,
                        "rowSpan": span,
                    },
                )
                for i in range(count)
            )
        )

    def rows(definition: dict[str, Any]) -> dict[str, int]:
        placements = render_context(definition, rules, resolver)["placements"]
        return {node: rect["row"] for node, rect in sorted(placements.items())}

    def draft_of(base: dict[str, Any], requests: list[list[dict[str, Any]]]):
        """The draft: each request applied as one batch, resolved once."""
        definition = base
        for request in requests:
            definition = apply(definition, *request)[0]
        return definition

    # One widget dragged over another and back, in two requests. Two rows tall
    # each, so the drop really collides. Resolving the whole log at once lets
    # the pushed widget return to where it started.
    base = stack(2, span=2)
    requests = [
        [{**row("n0", 3), "layout": {**row("n0", 3)["layout"], "rowSpan": 2}}],
        [{**row("n0", 1), "layout": {**row("n0", 1)["layout"], "rowSpan": 2}}],
    ]
    draft = draft_of(base, requests)
    assert rows(draft) == {"n0": 1, "n1": 5}
    assert rows(apply(base, *[op for r in requests for op in r])[0]) == {
        "n0": 1,
        "n1": 3,
    }

    replayed, applied = apply_batches(base, [ops(*r) for r in requests])
    assert rows(replayed) == rows(draft)
    assert [entry.op["id"] for entry in applied] == ["n0", "n0"]

    # Two widgets swapped inside a single request. Resolving per operation
    # pushes a third widget the request never touched.
    base, requests = stack(3), [[row("n0", 2), row("n1", 1)]]
    draft = draft_of(base, requests)
    assert rows(draft) == {"n0": 2, "n1": 1, "n2": 3}
    stepwise = base
    for op in (op for request in requests for op in request):
        stepwise = apply(stepwise, op)[0]
    assert rows(stepwise) == {"n0": 2, "n1": 1, "n2": 4}

    replayed, _ = apply_batches(base, [ops(*r) for r in requests])
    assert rows(replayed) == rows(draft)


def _layout(col: int, row: int, col_span: int, row_span: int) -> dict[str, int]:
    return {"col": col, "row": row, "colSpan": col_span, "rowSpan": row_span}


def _placed(*spans: tuple[int, int, int, int]) -> list[dict[str, Any]]:
    return [
        {"op": "add", "widgetType": "chart", "layout": _layout(*span)} for span in spans
    ]


def test_swap_exchanges_two_places_keeping_each_size() -> None:
    """
    An exchange moves them, it does not reshape them: a wide widget put where
    a narrow one sat stays wide.
    """
    result, _ = apply(
        empty_definition(),
        *_placed((1, 1, 24, 4), (1, 5, 24, 2)),
        {"op": "swap", "id": "n0", "partner": "n1"},
    )

    assert result["nodes"]["n0"]["layout"] == _layout(1, 5, 24, 4)
    assert result["nodes"]["n1"]["layout"] == _layout(1, 1, 24, 2)


def test_swap_pulls_a_wider_widget_back_far_enough_to_fit() -> None:
    """
    The clamp that makes the exchange legal at all. Dropped straight into the
    narrow widget's column, a wider one would run off the grid and
    ``span_errors`` would reject the whole operation.
    """
    result, _ = apply(
        empty_definition(),
        *_placed((1, 1, 12, 2), (19, 1, 6, 2)),
        {"op": "swap", "id": "n0", "partner": "n1"},
    )

    # Column 19 would need 30 columns of room for a twelve-wide widget;
    # 24 - 12 + 1 is as far right as one can start.
    assert result["nodes"]["n0"]["layout"] == _layout(13, 1, 12, 2)
    assert result["nodes"]["n1"]["layout"] == _layout(1, 1, 6, 2)


def test_swap_exchanges_where_an_auto_placed_widget_actually_sits() -> None:
    """
    An auto-placed widget has no column of its own, so the exchange is against
    where it resolved. Both come out explicitly placed: an exchange is a
    decision about where they go, and left automatic the partner would drift
    back to the cursor on the next write.
    """
    result, _ = apply(
        empty_definition(),
        {"op": "add", "widgetType": "chart", "layout": {"colSpan": 12}},
        {"op": "add", "widgetType": "chart", "layout": {"colSpan": 12}},
        {"op": "swap", "id": "n0", "partner": "n1"},
    )

    assert result["nodes"]["n0"]["layout"] == {"colSpan": 12, "col": 13, "row": 1}
    assert result["nodes"]["n1"]["layout"] == {"colSpan": 12, "col": 1, "row": 1}


def test_swap_reports_both_widgets_as_touched() -> None:
    """Two widgets move, so a concurrent write to either one conflicts."""
    _, applied = apply(
        empty_definition(),
        *_placed((1, 1, 12, 2), (13, 1, 12, 2)),
        {"op": "swap", "id": "n0", "partner": "n1"},
    )

    assert {touch.node_id for touch in applied[-1].touched} == {"n0", "n1"}


@pytest.mark.parametrize(
    ("op", "message"),
    [
        ({"id": "n0", "partner": "n0"}, "cannot change places with itself"),
        ({"id": "n0", "partner": "missing"}, "unknown node"),
    ],
)
def test_swap_refuses_what_is_not_an_exchange(op: dict[str, Any], message: str) -> None:
    with pytest.raises(OperationError, match=message):
        apply(
            empty_definition(),
            *_placed((1, 1, 12, 2), (13, 1, 12, 2)),
            {"op": "swap", **op},
        )


def test_swap_refuses_two_widgets_on_different_grids() -> None:
    """Places on different grids are not places either one can take."""
    with pytest.raises(OperationError, match="not on the same grid"):
        apply(
            empty_definition(),
            {"op": "add", "widgetType": "chart", "layout": _layout(1, 1, 12, 4)},
            {"op": "add", "widgetType": "group", "layout": _layout(13, 1, 12, 4)},
            {"op": "add", "widgetType": "chart", "parent": "n1"},
            {"op": "swap", "id": "n0", "partner": "n2"},
        )


def test_removing_a_node_drops_its_hidden_title() -> None:
    doc = build(
        add("chart-1"),
        add("chart-2"),
        {"op": "set_settings", "key": "display", "value": {"hiddenTitles": ["n0"]}},
    )

    result, applied = apply(doc, {"op": "remove", "id": "n0"})

    assert result["settings"]["display"]["hiddenTitles"] == []
    assert Touch(SETTINGS_ID, FieldGroup.DISPLAY) in applied[0].touched


@pytest.mark.parametrize(
    "layout",
    [
        {"col": 3},
        {"row": 2},
        {"col": "three", "row": 1},
        {"col": 1, "row": 1, "colSpan": "wide"},
        {"col": 0, "row": 1},
    ],
)
def test_place_refuses_a_layout_that_is_not_a_grid_placement(
    layout: dict[str, Any],
) -> None:
    doc = build(add("chart-1", id="b"))

    with pytest.raises(OperationError, match="invalid layout for 'b'"):
        apply(doc, {"op": "place", "id": "b", "layout": layout})


def test_a_container_stored_at_an_older_version_takes_children() -> None:
    """Applied as validated: both upgrade inline props before resolving."""
    widget_types = canvas_widget_types()
    group = widget_types["group"]
    widget_types["group"] = type(
        "GroupV2", (group,), {"schema_version": 2, "migrators": {1: dict}}
    )
    doc: dict[str, Any] = {
        "version": 1,
        "root": {"layout": {"columns": 24}, "children": ["box"]},
        "nodes": {
            "box": {
                "widgetType": "group",
                "schemaVersion": 1,
                "props": {},
                "layout": {},
                "children": [],
            }
        },
    }

    result, _ = apply_operations(
        doc,
        ops(add("chart-1", id="inner", parent="box")),
        widget_types=widget_types,
        resolver=FakeResolver(),
    )

    assert result["nodes"]["box"]["children"] == ["inner"]
    assert result["nodes"]["box"]["schemaVersion"] == 2
    # The caller's copy is left as it was.
    assert doc["nodes"]["box"]["schemaVersion"] == 1


def _bound_widget_types() -> dict[str, type[Widget]]:
    from pydantic import BaseModel, ConfigDict
    from superset_core.widgets import WidgetBehavior

    from tests.unit_tests.canvas.fixtures import _widget

    class BoundProps(BaseModel):
        model_config = ConfigDict(extra="forbid")

        title: str = ""
        count: int = 0
        dataBinding: dict[str, Any] | None = None  # noqa: N815

    return {
        **canvas_widget_types(),
        "bound": _widget("bound", controls=BoundProps),
        "note": _widget("note", WidgetBehavior(structural=True), BoundProps),
    }


def _apply_bound(
    canvas: dict[str, Any], *raw: dict[str, Any]
) -> tuple[dict[str, Any], list[AppliedOperation]]:
    return apply_operations(
        canvas,
        ops(*raw),
        widget_types=_bound_widget_types(),
        resolver=FakeResolver(),
        new_id=sequential_ids(),
        new_widget_id=sequential_widget_ids(),
    )


def test_binding_a_dataset_the_user_cannot_read_is_refused(mocker: Any) -> None:
    mocker.patch(
        "superset.canvas.definition.ops.unreadable_datasets",
        side_effect=lambda ids: set(ids),
    )
    binding = {"dataBinding": {"datasetId": 9}}

    for op in (
        {"op": "add", "widgetType": "bound", "props": binding},
        {"op": "add", "widgetType": "note", "props": binding},
    ):
        with pytest.raises(OperationError, match="dataset 9"):
            _apply_bound(empty_definition(), op)


def test_binding_a_semantic_view_the_user_cannot_read_is_refused(
    mocker: Any,
) -> None:
    datasets = mocker.patch(
        "superset.canvas.definition.ops.unreadable_datasets", return_value=set()
    )
    mocker.patch(
        "superset.canvas.definition.ops.unreadable_semantic_views",
        side_effect=lambda ids: set(ids),
    )
    binding = {"dataBinding": {"semanticViewId": 9}}

    with pytest.raises(OperationError, match="semantic view 9"):
        _apply_bound(
            empty_definition(), {"op": "add", "widgetType": "bound", "props": binding}
        )
    datasets.assert_called_once_with(set())


def test_a_versioned_semantic_view_binding_takes_the_views_current_version(
    mocker: Any,
) -> None:
    mocker.patch(
        "superset.canvas.definition.ops.unreadable_semantic_views", return_value=set()
    )
    mocker.patch(
        "superset.canvas.definition.ops.unsupported_semantic_views", return_value={}
    )
    version = mocker.patch(
        "superset.canvas.definition.ops.current_selection_version",
        return_value="v2",
    )

    definition, _ = _apply_bound(
        empty_definition(),
        {
            "op": "add",
            "id": "tile",
            "widgetType": "note",
            "props": {"dataBinding": {"semanticViewId": 9, "metrics": ["revenue"]}},
        },
    )

    assert definition["nodes"]["tile"]["props"]["dataBinding"] == {
        "semanticViewId": 9,
        "metrics": ["revenue"],
        "semanticSelectionVersion": "v2",
    }
    version.assert_called_once_with(9)


def test_a_selection_version_that_is_set_is_kept(mocker: Any) -> None:
    mocker.patch(
        "superset.canvas.definition.ops.unreadable_semantic_views", return_value=set()
    )
    mocker.patch(
        "superset.canvas.definition.ops.unsupported_semantic_views", return_value={}
    )
    version = mocker.patch(
        "superset.canvas.definition.ops.current_selection_version",
        return_value="v3",
    )
    binding = {"semanticViewId": 9, "semanticSelectionVersion": "v2"}

    definition, _ = _apply_bound(
        empty_definition(),
        {
            "op": "add",
            "id": "tile",
            "widgetType": "note",
            "props": {"dataBinding": binding},
        },
    )

    assert definition["nodes"]["tile"]["props"]["dataBinding"] == binding
    version.assert_not_called()


def test_a_props_write_without_a_version_keeps_the_previous_one(
    mocker: Any,
) -> None:
    mocker.patch(
        "superset.canvas.definition.ops.unreadable_semantic_views", return_value=set()
    )
    mocker.patch(
        "superset.canvas.definition.ops.unsupported_semantic_views", return_value={}
    )
    mocker.patch(
        "superset.canvas.definition.ops.current_selection_version",
        return_value="v3",
    )
    canvas = empty_definition()
    canvas["root"]["children"] = ["n"]
    canvas["nodes"]["n"] = {
        "widgetType": "note",
        "schemaVersion": 1,
        "props": {
            "dataBinding": {"semanticViewId": 9, "semanticSelectionVersion": "v2"}
        },
        "layout": {},
    }

    result, _ = _apply_bound(
        canvas,
        {"op": "set_props", "id": "n", "props": {"dataBinding": {"semanticViewId": 9}}},
    )
    assert result["nodes"]["n"]["props"]["dataBinding"] == {
        "semanticViewId": 9,
        "semanticSelectionVersion": "v2",
    }

    # Another view has no version to carry over, so it takes the current one.
    result, _ = _apply_bound(
        canvas,
        {"op": "set_props", "id": "n", "props": {"dataBinding": {"semanticViewId": 8}}},
    )
    assert result["nodes"]["n"]["props"]["dataBinding"] == {
        "semanticViewId": 8,
        "semanticSelectionVersion": "v3",
    }


def test_a_binding_stored_without_a_version_takes_one_only_once_repicked(
    mocker: Any,
) -> None:
    """Stored for the same view without a version, the binding was made under
    an older one, or before the view had one, and the query refuses it. A
    retitle must not mark it current; picking its members again does."""
    mocker.patch(
        "superset.canvas.definition.ops.unreadable_semantic_views", return_value=set()
    )
    mocker.patch(
        "superset.canvas.definition.ops.unsupported_semantic_views", return_value={}
    )
    mocker.patch(
        "superset.canvas.definition.ops.current_selection_version",
        return_value="v3",
    )
    binding = {"semanticViewId": 9, "metrics": ["revenue"]}
    canvas = empty_definition()
    canvas["root"]["children"] = ["n"]
    canvas["nodes"]["n"] = {
        "widgetType": "note",
        "schemaVersion": 1,
        "props": {"title": "a", "dataBinding": binding},
        "layout": {},
    }

    result, _ = _apply_bound(
        canvas,
        {
            "op": "set_props",
            "id": "n",
            "props": {"title": "b", "dataBinding": binding},
        },
    )
    assert result["nodes"]["n"]["props"]["dataBinding"] == binding

    repicked = {"semanticViewId": 9, "metrics": ["profit"]}
    result, _ = _apply_bound(
        canvas,
        {
            "op": "set_props",
            "id": "n",
            "props": {"title": "a", "dataBinding": repicked},
        },
    )
    assert result["nodes"]["n"]["props"]["dataBinding"] == {
        **repicked,
        "semanticSelectionVersion": "v3",
    }


def test_a_filter_stored_without_a_version_takes_one_only_for_a_new_column(
    mocker: Any,
) -> None:
    from superset.canvas.definition.ops import with_selection_versions

    mocker.patch(
        "superset.canvas.definition.ops.current_selection_version", return_value="v3"
    )
    stored = {"title": "Region", "semanticViewId": 9, "column": "region"}

    assert with_selection_versions({**stored, "title": "Area"}, stored) == {
        **stored,
        "title": "Area",
    }
    assert with_selection_versions({**stored, "column": "country"}, stored) == {
        **stored,
        "column": "country",
        "semanticSelectionVersion": "v3",
    }


def test_retitling_a_widget_bound_to_an_uninstalled_provider_is_allowed(
    mocker: Any,
) -> None:
    mocker.patch(
        "superset.canvas.definition.ops.unreadable_semantic_views", return_value=set()
    )
    unsupported = mocker.patch(
        "superset.canvas.definition.ops.unsupported_semantic_views",
        return_value={9: "gone"},
    )
    mocker.patch(
        "superset.canvas.definition.ops.current_selection_version", return_value=None
    )
    bound = {"title": "a", "dataBinding": {"semanticViewId": 9}}
    canvas = empty_definition()
    canvas["root"]["children"] = ["n"]
    canvas["nodes"]["n"] = {
        "widgetType": "note",
        "schemaVersion": 1,
        "props": bound,
        "layout": {},
    }

    result, _ = _apply_bound(
        canvas, {"op": "set_props", "id": "n", "props": {**bound, "title": "b"}}
    )
    assert result["nodes"]["n"]["props"]["title"] == "b"
    unsupported.assert_not_called()

    with pytest.raises(OperationError, match="'gone'"):
        _apply_bound(
            canvas,
            {
                "op": "set_props",
                "id": "n",
                "props": {**bound, "dataBinding": {"semanticViewId": 9, "x": 1}},
            },
        )


def test_retitling_a_widget_entity_skips_the_provider_check(mocker: Any) -> None:
    from superset.canvas.definition.ops import entity_props

    mocker.patch(
        "superset.canvas.definition.ops.unreadable_semantic_views", return_value=set()
    )
    unsupported = mocker.patch(
        "superset.canvas.definition.ops.unsupported_semantic_views",
        return_value={9: "gone"},
    )
    mocker.patch(
        "superset.canvas.definition.ops.current_selection_version", return_value=None
    )
    bound = {"title": "a", "dataBinding": {"semanticViewId": 9}}

    props, _ = entity_props(
        "bound",
        {**bound, "title": "b"},
        1,
        widget_types=_bound_widget_types(),
        previous=bound,
    )
    assert props["title"] == "b"
    unsupported.assert_not_called()


def test_an_unversioned_view_and_a_dataset_get_no_selection_version(
    mocker: Any,
) -> None:
    from superset.canvas.definition.ops import with_selection_versions

    mocker.patch(
        "superset.canvas.definition.ops.current_selection_version", return_value=None
    )

    assert with_selection_versions({"semanticViewId": 9, "column": "c"}) == {
        "semanticViewId": 9,
        "column": "c",
    }
    assert with_selection_versions({"dataBinding": {"datasetId": 9}}) == {
        "dataBinding": {"datasetId": 9}
    }


def test_the_current_selection_version_is_read_from_a_readable_view(
    mocker: Any,
) -> None:
    from superset.canvas.definition.ops import current_selection_version

    enabled = mocker.patch(
        "superset.semantic_layers.access.is_semantic_layers_enabled",
        return_value=True,
    )
    view = mocker.MagicMock()
    view.implementation.selection_identity_version = "v2"
    get = mocker.patch("superset.db.session.get", return_value=view)

    assert current_selection_version(9) == "v2"
    view.raise_for_access.assert_called_once()

    view.raise_for_access.side_effect = SupersetSecurityException(mocker.MagicMock())
    assert current_selection_version(9) is None

    get.return_value = None
    assert current_selection_version(9) is None

    enabled.return_value = False
    assert current_selection_version(9) is None


def test_binding_a_view_whose_provider_is_not_installed_is_refused(
    mocker: Any,
) -> None:
    mocker.patch(
        "superset.canvas.definition.ops.unreadable_semantic_views", return_value=set()
    )
    mocker.patch(
        "superset.canvas.definition.ops.unsupported_semantic_views",
        return_value={9: "gone"},
    )
    mocker.patch(
        "superset.canvas.definition.ops.installed_semantic_providers",
        return_value=["pg"],
    )
    binding = {"dataBinding": {"semanticViewId": 9}}

    with pytest.raises(OperationError, match="'gone'.*not installed.*pg"):
        _apply_bound(
            empty_definition(), {"op": "add", "widgetType": "bound", "props": binding}
        )


def test_the_installed_providers_decide_which_views_are_supported(
    mocker: Any,
) -> None:
    from superset.canvas.definition.ops import (
        installed_semantic_providers,
        unsupported_semantic_views,
    )

    mocker.patch.dict("superset.semantic_layers.registry.registry", {"pg": object()})
    views = [
        mocker.MagicMock(id=3, semantic_layer=mocker.MagicMock(type="pg")),
        mocker.MagicMock(id=4, semantic_layer=mocker.MagicMock(type="gone")),
    ]
    mocker.patch("superset.db.session.query").return_value.filter.return_value = views

    assert unsupported_semantic_views([3, 4]) == {4: "gone"}
    assert unsupported_semantic_views([]) == {}
    assert installed_semantic_providers() == ["pg"]


def test_every_semantic_view_is_unreadable_while_semantic_layers_are_off(
    mocker: Any,
) -> None:
    from superset.canvas.definition.ops import unreadable_semantic_views

    mocker.patch(
        "superset.semantic_layers.access.is_semantic_layers_enabled",
        return_value=False,
    )

    assert unreadable_semantic_views([3, 4]) == {3, 4}


def test_editing_a_widget_bound_by_someone_else_needs_no_dataset_access(
    mocker: Any,
) -> None:
    unreadable = mocker.patch(
        "superset.canvas.definition.ops.unreadable_datasets",
        side_effect=lambda ids: set(ids),
    )
    bound = {"title": "a", "dataBinding": {"datasetId": 9}}
    canvas = empty_definition()
    canvas["root"]["children"] = ["n"]
    canvas["nodes"]["n"] = {
        "widgetType": "note",
        "schemaVersion": 1,
        "props": bound,
        "layout": {},
    }

    result, _ = _apply_bound(
        canvas, {"op": "set_props", "id": "n", "props": {**bound, "title": "b"}}
    )

    assert result["nodes"]["n"]["props"]["title"] == "b"
    unreadable.assert_not_called()


def test_changing_the_query_of_a_binding_needs_dataset_access(mocker: Any) -> None:
    mocker.patch(
        "superset.canvas.definition.ops.unreadable_datasets",
        side_effect=lambda ids: set(ids),
    )
    bound = {"dataBinding": {"datasetId": 9, "metrics": ["count"]}}
    canvas = empty_definition()
    canvas["root"]["children"] = ["n"]
    canvas["nodes"]["n"] = {
        "widgetType": "note",
        "schemaVersion": 1,
        "props": bound,
        "layout": {},
    }
    changed = {"dataBinding": {"datasetId": 9, "metrics": ["SUM(secret)"]}}

    with pytest.raises(OperationError, match="dataset 9"):
        _apply_bound(canvas, {"op": "set_props", "id": "n", "props": changed})


def test_rewriting_the_template_of_a_bound_widget_needs_dataset_access(
    mocker: Any,
) -> None:
    mocker.patch(
        "superset.canvas.definition.ops.unreadable_datasets",
        side_effect=lambda ids: set(ids),
    )
    bound = {"count": 1, "dataBinding": {"datasetId": 9}}
    canvas = empty_definition()
    canvas["root"]["children"] = ["n"]
    canvas["nodes"]["n"] = {
        "widgetType": "note",
        "schemaVersion": 1,
        "props": bound,
        "layout": {},
    }

    with pytest.raises(OperationError, match="dataset 9"):
        _apply_bound(
            canvas, {"op": "set_props", "id": "n", "props": {**bound, "count": 2}}
        )


@pytest.mark.parametrize("dataset_id", [17.0, "17", True])
def test_a_dataset_id_that_is_not_an_integer_is_refused(dataset_id: Any) -> None:
    with pytest.raises(OperationError, match="datasetId must be an integer"):
        _apply_bound(
            empty_definition(),
            {
                "op": "add",
                "widgetType": "note",
                "props": {"dataBinding": {"datasetId": dataset_id}},
            },
        )


def test_props_are_stored_as_parsed() -> None:
    result, _ = _apply_bound(
        empty_definition(),
        {"op": "add", "id": "n", "widgetType": "note", "props": {"count": "17"}},
    )

    assert result["nodes"]["n"]["props"] == {"count": 17}


@pytest.mark.parametrize("col", ["7", 7.0])
def test_a_grid_layout_is_parsed_before_any_grid_arithmetic(col: Any) -> None:
    canvas = build(add("chart-1", id="a"), add("chart-2", id="b"))

    with pytest.raises(OperationError, match="invalid layout"):
        apply(canvas, {"op": "place", "id": "a", "layout": {"col": col, "row": 1}})
    with pytest.raises(OperationError, match="invalid layout"):
        apply(
            canvas,
            {
                "op": "move",
                "id": "a",
                "parent": "root",
                "layout": {"col": col, "row": 1},
            },
            {"op": "place", "id": "b", "layout": {"col": 1, "row": 1}},
        )


def test_a_placed_layout_is_stored_and_logged_as_parsed() -> None:
    canvas = build(add("chart-1", id="a"))

    result, applied = apply(
        canvas, {"op": "place", "id": "a", "layout": {"col": 2, "row": 1, "colSpan": 4}}
    )

    assert result["nodes"]["a"]["layout"] == {"col": 2, "row": 1, "colSpan": 4}
    assert applied[0].op["layout"] == {"col": 2, "row": 1, "colSpan": 4}


def _rows(definition: dict[str, Any]) -> dict[str, tuple[int, int, int]]:
    """Each node's stored (col, row, rowSpan)."""
    return {
        node_id: (
            node["layout"].get("col"),
            node["layout"].get("row"),
            node["layout"].get("rowSpan"),
        )
        for node_id, node in definition["nodes"].items()
    }


def test_removing_a_widget_leaves_its_gap_for_a_tidy() -> None:
    doc = build(*_placed((1, 1, 24, 2), (1, 3, 24, 4), (1, 7, 12, 2)))

    result, _ = apply(doc, {"op": "remove", "id": "n1"})
    assert _rows(result) == {"n0": (1, 1, 2), "n2": (1, 7, 2)}

    result, _ = apply(result, {"op": "tidy"})
    assert _rows(result) == {"n0": (1, 1, 2), "n2": (1, 3, 2)}


def test_a_grid_nobody_writes_to_keeps_its_gaps() -> None:
    from superset.canvas.definition.validation import normalize_definition

    gappy = empty_definition()
    gappy["root"]["children"] = ["a"]
    gappy["nodes"]["a"] = {
        "widgetId": "chart-1",
        "layout": {"col": 1, "row": 9, "colSpan": 12, "rowSpan": 2},
    }

    result = normalize_definition(gappy, canvas_widget_types(), FakeResolver())

    assert result["nodes"]["a"]["layout"]["row"] == 9


def test_a_place_keeps_the_gap_above_it() -> None:
    doc = apply_operations(
        {
            **empty_definition(),
            "root": {
                "layout": {"columns": 24},
                "children": ["g", "loose"],
            },
            "nodes": {
                "g": {
                    "widgetType": "group",
                    "schemaVersion": 1,
                    "props": {},
                    "layout": {"col": 1, "row": 1, "colSpan": 12, "rowSpan": 10},
                    "children": ["inner"],
                },
                "inner": {
                    "widgetId": "chart-1",
                    "layout": {"col": 1, "row": 5, "colSpan": 6, "rowSpan": 2},
                },
                "loose": {
                    "widgetId": "chart-2",
                    "layout": {"col": 13, "row": 20, "colSpan": 12, "rowSpan": 2},
                },
            },
        },
        [],
        widget_types=canvas_widget_types(),
        resolver=FakeResolver(),
    )[0]

    result, _ = apply(doc, {"op": "rename", "id": "inner", "name": "Renamed"})
    assert result["nodes"]["inner"]["layout"]["row"] == 5
    assert result["nodes"]["loose"]["layout"]["row"] == 20

    result, _ = apply(
        doc,
        {
            "op": "place",
            "id": "inner",
            "layout": {"col": 7, "row": 5, "colSpan": 6, "rowSpan": 2},
        },
    )
    # Nothing above it in its group, and it stays at the row it was put on.
    assert result["nodes"]["inner"]["layout"]["row"] == 5
    assert result["nodes"]["loose"]["layout"]["row"] == 20


def test_a_drop_onto_a_row_takes_its_height_and_logs_what_was_asked() -> None:
    doc = build(*_placed((1, 1, 12, 6), (1, 7, 8, 2)))
    asked = _layout(13, 1, 8, 2)

    result, applied = apply(doc, {"op": "place", "id": "n1", "layout": asked})

    assert result["nodes"]["n1"]["layout"] == _layout(13, 1, 8, 6)
    # Replaying the logged operation drops it into the row again.
    assert applied[0].op["layout"] == asked


def test_a_resize_keeps_the_height_it_asked_for() -> None:
    doc = build(*_placed((1, 1, 12, 6), (13, 1, 8, 2)))

    result, _ = apply(doc, {"op": "place", "id": "n1", "layout": _layout(13, 1, 8, 3)})

    assert result["nodes"]["n1"]["layout"] == _layout(13, 1, 8, 3)


def test_a_dropped_row_height_is_clamped_to_the_widget() -> None:
    doc = build(
        add("chart-1", layout=_layout(1, 1, 12, 6)),
        add("xchart-1", layout=_layout(1, 7, 8, 2)),
    )

    result = apply_with(
        changed_rules("xchart", max_row_span=4),
        doc,
        {"op": "place", "id": "n1", "layout": _layout(13, 1, 8, 2)},
    )

    assert result["nodes"]["n1"]["layout"] == _layout(13, 1, 8, 4)


def test_a_move_into_another_grid_drops_into_its_row() -> None:
    doc = build(
        add("group", id="g", layout=_layout(1, 1, 24, 8)),
        add("chart-1", parent="g", layout=_layout(1, 1, 6, 5)),
        add("chart-2", layout=_layout(1, 9, 6, 2)),
    )

    result, _ = apply(
        doc,
        {
            "op": "move",
            "id": "n1",
            "parent": "g",
            "layout": _layout(7, 1, 6, 2),
        },
    )

    assert result["nodes"]["n1"]["layout"] == _layout(7, 1, 6, 5)


def test_tidy_evens_out_rows_and_closes_gaps_in_one_step() -> None:
    rules = changed_rules("xchart", max_row_span=3)
    doc = apply_with(
        rules,
        empty_definition(),
        add("chart-1", layout=_layout(1, 1, 8, 2)),
        add("chart-2", layout=_layout(9, 1, 8, 5)),
        add("xchart-1", layout=_layout(17, 1, 8, 2)),
        add("chart-3", layout=_layout(1, 12, 24, 2)),
    )

    result, applied = apply_operations(
        doc, ops({"op": "tidy"}), widget_types=rules, resolver=FakeResolver()
    )

    assert _rows(result) == {
        "n0": (1, 1, 5),
        "n1": (9, 1, 5),
        "n2": (17, 1, 3),
        "n3": (1, 6, 2),
    }
    assert [entry.op for entry in applied] == [{"op": "tidy"}]
    # Layout help, like compaction: nothing is touched, so nothing is strict.
    assert applied[0].touched == []


def test_tidy_leaves_a_stack_beside_a_tall_widget_and_a_second_does_nothing() -> None:
    doc = build(
        add("chart-1", layout=_layout(1, 1, 8, 2)),
        add("chart-2", layout=_layout(9, 1, 8, 5)),
        add("chart-3", layout=_layout(1, 3, 8, 2)),
        add("chart-4", layout=_layout(17, 1, 8, 1)),
    )

    once, _ = apply(doc, {"op": "tidy"})
    twice, _ = apply(once, {"op": "tidy"})

    # chart-1 has chart-3 under it, so neither moves; chart-4 stands alone.
    assert _rows(once) == {
        "n0": (1, 1, 2),
        "n1": (9, 1, 5),
        "n2": (1, 3, 2),
        "n3": (17, 1, 5),
    }
    assert _rows(twice) == _rows(once)


def test_tidy_keeps_a_child_whose_width_predates_a_raised_minimum() -> None:
    doc = build(
        add("chart-1", layout=_layout(1, 1, 6, 2)),
        add("chart-2", layout=_layout(7, 1, 6, 4)),
    )
    rules = changed_rules("chart", min_col_span=8)

    result, _ = apply_operations(
        doc, ops({"op": "tidy"}), widget_types=rules, resolver=FakeResolver()
    )

    assert _rows(result) == {"n0": (1, 1, 4), "n1": (7, 1, 4)}
    assert result["nodes"]["n0"]["layout"]["colSpan"] == 6


def test_tidy_reaches_every_grid_or_only_the_one_named() -> None:
    doc = build(
        add("group", id="g", layout=_layout(1, 1, 24, 10)),
        add("chart-1", parent="g", layout=_layout(1, 1, 6, 2)),
        add("chart-2", parent="g", layout=_layout(7, 1, 6, 4)),
        add("chart-3", layout=_layout(1, 11, 12, 2)),
        add("chart-4", layout=_layout(13, 11, 12, 1)),
    )

    everywhere, _ = apply(doc, {"op": "tidy"})
    assert everywhere["nodes"]["n0"]["layout"]["rowSpan"] == 4
    assert everywhere["nodes"]["n3"]["layout"]["rowSpan"] == 2

    group_only, _ = apply(doc, {"op": "tidy", "parent": "g"})
    assert group_only["nodes"]["n0"]["layout"]["rowSpan"] == 4
    assert group_only["nodes"]["n3"]["layout"]["rowSpan"] == 1


def test_tidy_refuses_what_is_not_a_grid() -> None:
    doc = build(add("chart-1", id="leaf"))

    with pytest.raises(OperationError, match="not lay its children out on a grid"):
        apply(doc, {"op": "tidy", "parent": "leaf"})
    with pytest.raises(OperationError, match="unknown node"):
        apply(doc, {"op": "tidy", "parent": "gone"})


def test_tidy_is_accepted_by_both_write_requests() -> None:
    from superset.canvas.definition.schemas import (
        ApplyOperationsRequest,
        DraftOperationsRequest,
    )

    ApplyOperationsRequest.model_validate({"base_revision": 0, "ops": [{"op": "tidy"}]})
    DraftOperationsRequest.model_validate(
        {"revision": 0, "ops": [{"op": "tidy", "parent": "g"}]}
    )


def _failing_migrator(props: dict[str, Any]) -> dict[str, Any]:
    raise RuntimeError("cannot migrate")


class _StoredAt(FakeResolver):
    """Widget entities whose props were saved at ``version``."""

    def __init__(self, version: int) -> None:
        super().__init__()
        self.version = version

    def widgets(self, widget_ids: Any) -> dict[str, StoredWidget]:
        return {
            widget_id: dataclasses.replace(stored, schema_version=self.version)
            for widget_id, stored in super().widgets(widget_ids).items()
        }


@pytest.mark.parametrize("cause", ["newer-version", "failing-migrator"])
def test_a_full_replacement_repairs_props_that_cannot_be_upgraded(
    cause: str,
) -> None:
    """Stored props that can't migrate are compared as stored, not refused."""
    widget_types = canvas_widget_types()
    if cause == "failing-migrator":
        widget_types["chart"] = type(
            "BrokenChart",
            (widget_types["chart"],),
            {"schema_version": 2, "migrators": {1: _failing_migrator}},
        )
        stored_version = 1
    else:
        stored_version = widget_types["chart"].schema_version + 1
    current = widget_types["chart"].schema_version
    doc = build(add("chart-1"))
    pending: dict[str, StoredWidget] = {}

    apply_operations(
        doc,
        ops({"op": "set_props", "id": "n0", "props": {"metric": "avg"}}),
        widget_types=widget_types,
        resolver=_StoredAt(stored_version),
        new_id=sequential_ids(),
        pending=pending,
        new_widget_id=sequential_widget_ids(),
    )

    assert pending["chart-1"].props == {"metric": "avg"}
    assert pending["chart-1"].schema_version == current


def test_a_full_replacement_repairs_inline_props_at_a_newer_version() -> None:
    doc = build({"op": "add", "widgetType": "markdown", "props": {"title": "A"}})
    doc["nodes"]["n0"]["schemaVersion"] = 99

    result, _ = apply(doc, {"op": "set_props", "id": "n0", "props": {"title": "B"}})

    assert result["nodes"]["n0"]["props"] == {"title": "B"}
    assert result["nodes"]["n0"]["schemaVersion"] == 1


def test_entity_props_repairs_previous_props_that_cannot_be_upgraded() -> None:
    from superset.canvas.definition.ops import entity_props

    props, version = entity_props(
        "chart",
        {"metric": "avg"},
        None,
        widget_types=canvas_widget_types(),
        previous={"metric": "sum"},
        previous_version=99,
    )

    assert (props, version) == ({"metric": "avg"}, 1)
