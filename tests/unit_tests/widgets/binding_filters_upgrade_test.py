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
"""``dataBinding.filters`` took any dict at schema version 1 and applied only
Explore's adhoc shape; version 2 types the field. Stored props upgrade on
read and on write, so a widget saved at version 1 stays editable."""

from __future__ import annotations

from typing import Any

import pytest
from pytest_mock import MockerFixture
from superset_core.canvas import StoredWidget

from superset.widgets.registry import registry

QUERYING = ["echarts", "metric-tile", "ag-grid-table"]


def binding(*filters: Any) -> dict[str, Any]:
    return {
        "dataBinding": {"datasetId": 1, "metrics": ["count"], "filters": list(filters)},
        "echartsOptions": {"series": [{"type": "bar"}]},
    }


@pytest.mark.parametrize("widget_type", QUERYING)
def test_querying_widgets_are_at_version_four_with_chained_migrators(
    widget_type: str,
) -> None:
    widget = registry[widget_type]
    assert widget.schema_version == 4
    assert set(widget.migrators) == {1, 2, 3}


def test_adhoc_filters_become_the_filters_they_were_applied_as() -> None:
    widget = registry["echarts"]
    stored = binding(
        {
            "expressionType": "SIMPLE",
            "subject": "country",
            "operator": "==",
            "comparator": "FR",
            "clause": "WHERE",
        },
        {
            "expressionType": "SIMPLE",
            "subject": "size",
            "operator": "IN",
            "comparator": ["S", "M"],
        },
        {"expressionType": "SIMPLE", "subject": "status", "operatorId": "IS_NOT_NULL"},
        {"expressionType": "SQL", "sqlExpression": "a > 1", "clause": "WHERE"},
        {"expressionType": "SQL", "sqlExpression": "SUM(x) > 1", "clause": "HAVING"},
        # Already in the current shape: kept as is.
        {"column": "kept", "op": "=", "value": 1},
    )

    upgraded = widget.upgrade_props(stored, 1)

    assert upgraded["dataBinding"]["filters"] == [
        {"column": "country", "op": "=", "value": "FR"},
        {"column": "size", "op": "IN", "value": ["S", "M"]},
        {"column": "status", "op": "IS NOT NULL"},
        {"sql": "a > 1"},
        {"sql": "SUM(x) > 1", "clause": "HAVING"},
        {"column": "kept", "op": "=", "value": 1},
    ]
    assert upgraded["echartsOptions"] == stored["echartsOptions"]
    assert widget.validate_control_values(upgraded) == []


def test_filters_version_one_never_applied_are_left_out() -> None:
    """Version 1 skipped these at query time, so the rows don't change."""
    widget = registry["echarts"]
    stored = binding(
        {"country": "Atlantis"},
        # A simple HAVING filter had no query-object form.
        {
            "expressionType": "SIMPLE",
            "subject": "x",
            "operator": ">",
            "comparator": 1,
            "clause": "HAVING",
        },
        "junk",
    )

    assert widget.upgrade_props(stored, 1)["dataBinding"]["filters"] == []
    assert widget.upgrade_props(
        {"dataBinding": {"datasetId": 1, "filters": "x"}}, 1
    ) == {"dataBinding": {"datasetId": 1, "filters": []}, "inheritMetricFormats": False}


def test_props_without_filters_are_untouched() -> None:
    props = {"dataBinding": {"datasetId": 1, "metrics": ["count"]}}
    assert registry["metric-tile"].upgrade_props(props, 1) == {
        **props,
        "inheritMetricFormats": False,
    }


def test_a_saved_widget_takes_its_views_current_selection_version(
    mocker: MockerFixture,
) -> None:
    from superset.canvas.definition.ops import entity_props

    mocker.patch(
        "superset.canvas.definition.ops.unreadable_semantic_views", return_value=set()
    )
    mocker.patch(
        "superset.canvas.definition.ops.current_selection_version", return_value="v2"
    )

    props, _ = entity_props(
        "metric-tile",
        {"dataBinding": {"semanticViewId": 4, "metrics": ["revenue"]}},
        None,
    )

    assert props["dataBinding"]["semanticSelectionVersion"] == "v2"


def test_a_widget_saved_at_version_one_can_be_saved_again(
    mocker: MockerFixture,
) -> None:
    """What a widget update and a canvas ``set_props`` run on stored props."""
    from superset.canvas.definition.ops import entity_props

    mocker.patch(
        "superset.canvas.definition.ops.unreadable_datasets", return_value=set()
    )
    stored = binding(
        {
            "expressionType": "SIMPLE",
            "subject": "country",
            "operator": "==",
            "comparator": "FR",
        }
    )
    edited = {**stored, "echartsOptions": {"series": [{"type": "line"}]}}

    props, version = entity_props("echarts", edited, 1, previous=stored)

    assert version == 4
    assert props["inheritMetricFormats"] is False
    assert props["echartsOptions"] == {"series": [{"type": "line"}]}
    assert props["dataBinding"]["filters"] == [
        {"column": "country", "op": "=", "value": "FR"}
    ]


@pytest.mark.parametrize("widget_type", QUERYING)
@pytest.mark.parametrize("version", [1, 2])
def test_legacy_display_state_survives_read_and_resave(
    widget_type: str, version: int, mocker: MockerFixture
) -> None:
    """Read upgrades, unrelated writes and normalization keep legacy formatting."""
    from superset.canvas.definition.ops import entity_props
    from superset.canvas.definition.placements import (
        upgrade_entities,
        upgrade_inline_props,
    )

    mocker.patch(
        "superset.canvas.definition.ops.unreadable_datasets", return_value=set()
    )
    widget = registry[widget_type]
    stored = {"dataBinding": {"datasetId": 1, "metrics": ["count"]}}
    definition = {
        "nodes": {
            "a": {"widgetType": widget_type, "schemaVersion": version, "props": stored}
        }
    }
    upgraded = upgrade_inline_props(definition, {widget_type: widget})["nodes"]["a"]
    assert upgraded["schemaVersion"] == 4
    assert upgraded["props"]["inheritMetricFormats"] is False
    entity = StoredWidget(widget_type, version, "Sales", stored)
    read_entity = upgrade_entities({"w": entity}, {widget_type: widget})["w"]
    assert read_entity.schema_version == 4
    assert read_entity.props == upgraded["props"]
    normalized = widget.normalize_control_values(upgraded["props"])
    saved, saved_version = entity_props(
        widget_type, normalized, widget.schema_version, previous=normalized
    )
    assert saved_version == 4
    assert saved["inheritMetricFormats"] is False
    assert widget.upgrade_props(saved, widget.schema_version) == saved
    assert "inheritMetricFormats" not in stored


@pytest.mark.parametrize("widget_type", QUERYING)
def test_new_widgets_inherit_saved_formats(widget_type: str) -> None:
    """Only new instances receive the new default; no visible format control."""
    widget = registry[widget_type]
    assert widget.controls_class is not None
    parsed = widget.controls_class.model_validate(
        {"dataBinding": {"datasetId": 1, "metrics": ["count"]}}
    )
    assert parsed.inherit_metric_formats is True
    schema = widget.controls_class.model_json_schema(by_alias=True)
    assert schema["properties"]["inheritMetricFormats"]["x-hidden"] is True


@pytest.mark.parametrize("widget_type", QUERYING)
def test_mcp_omits_only_sticky_hidden_compatibility_state(widget_type: str) -> None:
    """Agents can safely omit the pin without hiding ordinary filter controls."""
    widget = registry[widget_type]
    assert (
        "inheritMetricFormats"
        not in widget.get_control_schema(for_mcp=True)["properties"]
    )
    assert "inheritMetricFormats" in widget.get_control_schema()["properties"]
    assert (
        "options"
        in registry["filter.select"].get_control_schema(for_mcp=True)["properties"]
    )


def test_agents_are_spared_only_controls_the_host_keeps() -> None:
    """A hidden control leaves the agent schema only when the host reads the
    preserve marker too: both look at the field's `json_schema_extra` dict."""
    from pydantic import BaseModel, Field
    from superset_core.widgets import Widget

    from superset.canvas.definition.ops import current_props

    def marked(schema: dict[str, Any]) -> None:
        schema.update({"x-hidden": True, "x-preserve-on-omit": True})

    class Controls(BaseModel):
        kept: bool = Field(
            default=False,
            json_schema_extra={"x-hidden": True, "x-preserve-on-omit": True},
        )
        computed: bool = Field(default=False, json_schema_extra=marked)

    class Probe(Widget):
        widget_type = "probe"
        name = "Probe"
        controls_class = Controls

    assert set(Probe.get_control_schema(for_mcp=True)["properties"]) == {"computed"}
    saved = {"kept": True, "computed": True}
    # Only the dict-marked control survives a write that leaves both out.
    assert current_props(Probe, {}, 1, saved) == {"kept": True}


@pytest.mark.parametrize("widget_type", QUERYING)
@pytest.mark.parametrize("version, pin", [(1, None), (2, None), (3, False), (3, True)])
def test_set_props_preserves_the_omitted_compatibility_pin(
    widget_type: str, version: int, pin: bool | None, mocker: MockerFixture
) -> None:
    """Replacement props omit internal compatibility state without resetting it."""
    from superset.canvas.definition.ops import apply_operations
    from superset.canvas.definition.schemas import empty_definition
    from tests.unit_tests.canvas.fixtures import FakeResolver, ops

    mocker.patch(
        "superset.canvas.definition.ops.unreadable_datasets", return_value=set()
    )
    props = {"dataBinding": {"datasetId": 1, "metrics": ["count"]}}
    stored: dict[str, Any] = dict(props)
    if pin is not None:
        stored["inheritMetricFormats"] = pin
    resolver = FakeResolver()
    mocker.patch.object(
        resolver,
        "widgets",
        return_value={"saved": StoredWidget(widget_type, version, "Sales", stored)},
    )
    doc = empty_definition()
    doc["root"]["children"] = ["sales"]
    doc["nodes"]["sales"] = {"widgetId": "saved", "layout": {}}
    pending: dict[str, StoredWidget] = {}
    apply_operations(
        doc,
        ops({"op": "set_props", "id": "sales", "props": props}),
        widget_types={widget_type: registry[widget_type]},
        resolver=resolver,
        pending=pending,
    )
    assert pending["saved"].props["inheritMetricFormats"] is (
        pin if pin is not None else False
    )
    assert pending["saved"].schema_version == registry[widget_type].schema_version
    assert "inheritMetricFormats" not in props


@pytest.mark.parametrize("widget_type", QUERYING)
def test_add_without_schema_version_leaves_inheritance_unset(
    widget_type: str, mocker: MockerFixture
) -> None:
    """Canvas add takes the new default instead of applying a legacy migrator."""
    from superset.canvas.definition.ops import apply_operations
    from superset.canvas.definition.schemas import empty_definition
    from tests.unit_tests.canvas.fixtures import FakeResolver, ops

    mocker.patch(
        "superset.canvas.definition.ops.unreadable_datasets", return_value=set()
    )
    pending: dict[str, StoredWidget] = {}
    apply_operations(
        empty_definition(),
        ops(
            {
                "op": "add",
                "widgetType": widget_type,
                "props": {"dataBinding": {"datasetId": 1, "metrics": ["count"]}},
            }
        ),
        widget_types={widget_type: registry[widget_type]},
        resolver=FakeResolver(),
        pending=pending,
    )
    added = next(iter(pending.values()))
    assert added.schema_version == registry[widget_type].schema_version
    assert "inheritMetricFormats" not in added.props
