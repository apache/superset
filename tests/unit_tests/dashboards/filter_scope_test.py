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

import logging
from copy import deepcopy
from types import SimpleNamespace
from typing import Any

import pytest

from superset.dashboards.filter_scope import (
    build_chart_layout_items,
    derive_json_metadata,
    derive_metadata_scopes,
    derive_scopes,
    get_chart_ids_in_scope,
    remap_selected_layers,
)
from superset.utils import json

# Two charts in a tab, one chart outside it.
POSITION_DATA: dict[str, Any] = {
    "ROOT_ID": {"id": "ROOT_ID", "type": "ROOT", "children": ["GRID_ID"]},
    "CHART-outside": {
        "id": "CHART-outside",
        "type": "CHART",
        "meta": {"chartId": 1},
        "parents": ["ROOT_ID", "GRID_ID"],
    },
    "CHART-in-tab": {
        "id": "CHART-in-tab",
        "type": "CHART",
        "meta": {"chartId": 2},
        "parents": ["ROOT_ID", "GRID_ID", "TABS-1", "TAB-1"],
    },
    "CHART-also-in-tab": {
        "id": "CHART-also-in-tab",
        "type": "CHART",
        "meta": {"chartId": 3},
        "parents": ["ROOT_ID", "GRID_ID", "TABS-1", "TAB-1"],
    },
    "MARKDOWN-1": {"id": "MARKDOWN-1", "type": "MARKDOWN", "parents": ["ROOT_ID"]},
}
CHART_IDS = [1, 2, 3]


def test_stale_charts_in_scope_is_replaced() -> None:
    """The reported symptom: a scope cache naming charts that are not present."""
    metadata = {
        "native_filter_configuration": [
            {
                "id": "NATIVE_FILTER-1",
                "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
                "chartsInScope": [7, 17, 23],
                "tabsInScope": ["TAB-gone"],
            }
        ]
    }

    derived = derive_scopes(metadata, POSITION_DATA, CHART_IDS)

    assert derived["native_filter_configuration"][0]["chartsInScope"] == [1, 2, 3]
    assert derived["native_filter_configuration"][0]["tabsInScope"] == ["TAB-1"]


def test_scope_narrowed_to_a_tab() -> None:
    metadata = {
        "native_filter_configuration": [
            {
                "id": "NATIVE_FILTER-1",
                "scope": {"rootPath": ["TAB-1"], "excluded": [3]},
            }
        ]
    }

    derived = derive_scopes(metadata, POSITION_DATA, CHART_IDS)

    assert derived["native_filter_configuration"][0]["chartsInScope"] == [2]
    assert derived["native_filter_configuration"][0]["tabsInScope"] == ["TAB-1"]


def test_dividers_and_unscoped_items() -> None:
    metadata = {
        "native_filter_configuration": [
            {"id": "NATIVE_FILTER_DIVIDER-1", "chartsInScope": [7], "tabsInScope": []},
            {"id": "DIVIDER-1", "type": "DIVIDER", "chartsInScope": [7]},
            # A legacy chart customization targets a chart directly and only
            # gains a scope once the client migrates it.
            {"id": "CHART_CUSTOMIZATION-1", "chartId": 7, "chartsInScope": [7]},
        ]
    }

    config = derive_scopes(metadata, POSITION_DATA, CHART_IDS)[
        "native_filter_configuration"
    ]

    assert config[0]["chartsInScope"] == []
    assert config[1]["chartsInScope"] == []
    assert config[2]["chartsInScope"] == [7]


def test_chart_configuration_drops_charts_not_on_the_dashboard() -> None:
    metadata = {
        "global_chart_configuration": {
            "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
            "chartsInScope": [7, 17],
        },
        "chart_configuration": {
            "1": {"id": 1, "crossFilters": {"scope": "global", "chartsInScope": [17]}},
            "2": {
                "id": 2,
                "crossFilters": {
                    "scope": {"rootPath": ["TAB-1"], "excluded": []},
                    "chartsInScope": [23],
                },
            },
            "84": {"id": 84, "crossFilters": {"scope": "global", "chartsInScope": [7]}},
        },
    }

    derived = derive_scopes(metadata, POSITION_DATA, CHART_IDS)

    assert derived["global_chart_configuration"]["chartsInScope"] == [1, 2, 3]
    assert list(derived["chart_configuration"]) == ["1", "2"]
    # A globally scoped chart emits to every other chart, never to itself.
    assert derived["chart_configuration"]["1"]["crossFilters"]["chartsInScope"] == [
        2,
        3,
    ]
    assert derived["chart_configuration"]["2"]["crossFilters"]["chartsInScope"] == [
        2,
        3,
    ]


def test_selected_layers_target_their_chart_directly() -> None:
    metadata = {
        "native_filter_configuration": [
            {
                "id": "NATIVE_FILTER-1",
                "scope": {
                    "rootPath": ["TAB-1"],
                    "excluded": [1],
                    "selectedLayers": ["chart-1-layer-0"],
                },
            }
        ]
    }

    derived = derive_scopes(metadata, POSITION_DATA, CHART_IDS)

    # Chart 1 is excluded and outside the rootPath, but a layer selection wins.
    assert derived["native_filter_configuration"][0]["chartsInScope"] == [1, 2, 3]


def test_key_order_and_untouched_keys_are_kept() -> None:
    metadata = {
        "color_scheme": "supersetColors",
        "native_filter_configuration": [
            {
                "id": "NATIVE_FILTER-1",
                "chartsInScope": [7],
                "name": "Region",
                "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
            }
        ],
        "refresh_frequency": 0,
    }

    derived = derive_scopes(metadata, POSITION_DATA, CHART_IDS)

    assert list(derived) == list(metadata)
    assert list(derived["native_filter_configuration"][0]) == [
        "id",
        "chartsInScope",
        "name",
        "scope",
        "tabsInScope",
    ]
    assert derived["color_scheme"] == "supersetColors"
    assert derived["refresh_frequency"] == 0


def test_derive_metadata_scopes_orders_by_dashboard_charts() -> None:
    dashboard = SimpleNamespace(
        position=POSITION_DATA,
        slices=[SimpleNamespace(id=3), SimpleNamespace(id=1), SimpleNamespace(id=2)],
    )
    metadata = {
        "native_filter_configuration": [
            {
                "id": "NATIVE_FILTER-1",
                "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
            }
        ]
    }

    derived = derive_metadata_scopes(dashboard, metadata)  # type: ignore[arg-type]

    assert derived["native_filter_configuration"][0]["chartsInScope"] == [3, 1, 2]


def test_derive_json_metadata_round_trip() -> None:
    dashboard = SimpleNamespace(position=POSITION_DATA, slices=[SimpleNamespace(id=1)])
    stored = json.dumps(
        {
            "native_filter_configuration": [
                {
                    "id": "NATIVE_FILTER-1",
                    "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
                    "chartsInScope": [61, 62],
                }
            ]
        }
    )

    derived = json.loads(derive_json_metadata(dashboard, stored))  # type: ignore[arg-type]

    assert derived["native_filter_configuration"][0]["chartsInScope"] == [1]


def test_derive_json_metadata_passes_through_unparsable_metadata() -> None:
    dashboard = SimpleNamespace(position={}, slices=[])

    assert derive_json_metadata(dashboard, "not json") == "not json"  # type: ignore[arg-type]
    assert derive_json_metadata(dashboard, "[]") == "[]"  # type: ignore[arg-type]


def test_derive_scopes_when_layout_is_not_a_mapping(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Valid JSON that is not an object yields empty scopes instead of raising.

    ``Dashboard.position`` hands back whatever ``position_json`` parses to, so a
    layout stored as a JSON string or array reaches the derivation as-is.
    """
    caplog.set_level(logging.WARNING, logger="superset.dashboards.filter_scope")
    metadata = {
        "native_filter_configuration": [
            {
                "id": "NATIVE_FILTER-1",
                "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
                "chartsInScope": [1, 2],
                "tabsInScope": ["TAB-1"],
            }
        ],
    }

    position_data: Any
    for position_data in ("not a layout", [], None):
        assert build_chart_layout_items(position_data) == {}
        derived = derive_scopes(metadata, position_data, CHART_IDS)
        native_filter = derived["native_filter_configuration"][0]
        assert native_filter["chartsInScope"] == []
        assert native_filter["tabsInScope"] == []

    assert caplog.text.count("layout is not a mapping") == 6


def test_derive_json_metadata_when_layout_is_not_a_mapping() -> None:
    """The ``GET /api/v1/dashboard/{id}`` path for a string ``position_json``."""
    dashboard = SimpleNamespace(
        position=json.loads(json.dumps("not a layout")),
        slices=[SimpleNamespace(id=1)],
    )
    stored = json.dumps(
        {
            "native_filter_configuration": [
                {
                    "id": "NATIVE_FILTER-1",
                    "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
                    "chartsInScope": [1],
                }
            ]
        }
    )

    derived = json.loads(derive_json_metadata(dashboard, stored))  # type: ignore[arg-type]

    assert derived["native_filter_configuration"][0]["chartsInScope"] == []


def test_chart_configuration_is_kept_when_layout_is_not_a_mapping() -> None:
    """With no readable layout, chart configuration is left exactly as stored."""
    chart_configuration = {
        "1": {"id": 1, "crossFilters": {"scope": "global", "chartsInScope": [17]}},
        "84": {"id": 84, "crossFilters": {"scope": "global", "chartsInScope": [7]}},
    }
    metadata = {"chart_configuration": chart_configuration}

    position_data: Any
    for position_data in ("not a layout", [], None):
        derived = derive_scopes(metadata, position_data, CHART_IDS)
        assert derived["chart_configuration"] == chart_configuration


def test_chart_configuration_still_drops_missing_charts_when_layout_parses() -> None:
    """A readable layout that omits a chart still discards that chart's config."""
    metadata = {
        "chart_configuration": {
            "1": {"id": 1, "crossFilters": {"scope": "global", "chartsInScope": [17]}},
            "84": {"id": 84, "crossFilters": {"scope": "global", "chartsInScope": [7]}},
        }
    }

    derived = derive_scopes(metadata, POSITION_DATA, CHART_IDS)

    assert list(derived["chart_configuration"]) == ["1"]


def test_selected_layers_ignore_charts_missing_from_the_layout() -> None:
    scope = {
        "rootPath": ["ROOT_ID"],
        "excluded": [],
        "selectedLayers": ["chart-1-layer-0"],
    }

    assert get_chart_ids_in_scope(scope, CHART_IDS, {}) == []
    assert get_chart_ids_in_scope(
        scope, CHART_IDS, build_chart_layout_items(POSITION_DATA)
    ) == [1, 2, 3]
    # Chart 9 has a layer selection but is not in the layout.
    scope["selectedLayers"] = ["chart-9-layer-0"]
    assert (
        get_chart_ids_in_scope(scope, [9], build_chart_layout_items(POSITION_DATA))
        == []
    )


def test_remap_selected_layers_rewrites_only_the_chart_id() -> None:
    """The layer index is positional and must survive the chart id rewrite."""
    container = {
        "scope": {
            "rootPath": ["ROOT_ID"],
            "selectedLayers": [
                "chart-101-layer-0",
                "chart-101-layer-2",
                "chart-102-layer-1",
            ],
        }
    }

    remap_selected_layers(container, {101: 1, 102: 2})

    assert container["scope"] == {
        "rootPath": ["ROOT_ID"],
        "selectedLayers": ["chart-1-layer-0", "chart-1-layer-2", "chart-2-layer-1"],
    }


def test_remap_selected_layers_drops_layers_of_unknown_charts() -> None:
    """A stale id could otherwise bind to an unrelated chart that reuses it."""
    container = {"scope": {"selectedLayers": ["chart-101-layer-0", "chart-9-layer-0"]}}

    remap_selected_layers(container, {101: 1})

    assert container["scope"]["selectedLayers"] == ["chart-1-layer-0"]


def test_remap_selected_layers_keeps_values_that_are_not_layer_keys() -> None:
    container = {"scope": {"selectedLayers": ["custom", None, 7]}}

    remap_selected_layers(container, {7: 1})

    assert container["scope"]["selectedLayers"] == ["custom", None, 7]


def test_remap_selected_layers_rewrites_the_keys_of_a_mapping() -> None:
    """The UI stores a list, but the scope readers also accept a mapping."""
    container = {
        "scope": {
            "selectedLayers": {
                "chart-101-layer-0": {"enabled": True},
                "chart-9-layer-0": {"enabled": True},
                "custom-selector": {"enabled": False},
            }
        }
    }

    remap_selected_layers(container, {101: 1})

    assert container["scope"]["selectedLayers"] == {
        "chart-1-layer-0": {"enabled": True},
        "custom-selector": {"enabled": False},
    }


def test_remap_selected_layers_keeps_layers_of_unknown_charts_on_request() -> None:
    container = {"scope": {"selectedLayers": ["chart-101-layer-0", "chart-9-layer-0"]}}

    remap_selected_layers(container, {101: 1}, keep_unknown=True)

    assert container["scope"]["selectedLayers"] == [
        "chart-1-layer-0",
        "chart-9-layer-0",
    ]


def test_remap_selected_layers_rewrites_any_suffix_on_request() -> None:
    """By default only the keys that the scope readers understand are rewritten."""
    layers = ["chart-101-layer-custom", "chart-9-layer-custom", "custom-selector"]
    default = {"scope": {"selectedLayers": list(layers)}}
    any_suffix = {"scope": {"selectedLayers": list(layers)}}

    remap_selected_layers(default, {101: 1})
    remap_selected_layers(any_suffix, {101: 1}, any_suffix=True)

    assert default["scope"]["selectedLayers"] == layers
    assert any_suffix["scope"]["selectedLayers"] == [
        "chart-1-layer-custom",
        "custom-selector",
    ]


@pytest.mark.parametrize("as_mapping", [False, True])
def test_remap_selected_layers_with_the_options_of_a_dashboard_copy(
    as_mapping: bool,
) -> None:
    layers = {
        "chart-10-layer-0": True,
        "chart-20-layer-sub1": False,
        "chart-30-layer-0": "unmapped",
        "custom-key": 123,
    }
    expected = {
        "chart-100-layer-0": True,
        "chart-200-layer-sub1": False,
        "chart-30-layer-0": "unmapped",
        "custom-key": 123,
    }
    container = {"scope": {"selectedLayers": layers if as_mapping else list(layers)}}

    remap_selected_layers(
        container, {10: 100, 20: 200}, keep_unknown=True, any_suffix=True
    )

    assert container["scope"]["selectedLayers"] == (
        expected if as_mapping else list(expected)
    )


@pytest.mark.parametrize(
    "container",
    [
        None,
        {},
        {"scope": None},
        {"scope": "global"},
        {"scope": {"rootPath": []}},
        {"scope": {"selectedLayers": None}},
    ],
)
def test_remap_selected_layers_leaves_scopes_without_layers_alone(
    container: Any,
) -> None:
    """Cross-filter scopes can be the string ``global``, and dividers have none."""
    expected = deepcopy(container)

    remap_selected_layers(container, {1: 2})

    assert container == expected
