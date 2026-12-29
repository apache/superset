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
"""Every chart type must explain when to use it, or say why it does not.

These tests read the live plugin registry and the frontend's chart keys, so a
new chart type fails here until it is documented for MCP clients. If a type does
not need guidance, add its key and the reason to one of the two dicts below.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, get_args
from unittest.mock import Mock, patch

import pytest

from superset.extensions import feature_flag_manager
from superset.mcp_service.app import get_default_instructions, mcp
from superset.mcp_service.chart import registry as registry_module
from superset.mcp_service.chart.guidance import (
    ChartGoal,
    ChartGuidance,
    SELECTION_STEPS,
)
from superset.mcp_service.chart.registry import get_registry
from superset.mcp_service.chart.resources.chart_configs import (
    get_chart_configs_resource,
)
from superset.mcp_service.chart.tool.get_chart_type_schema import (
    _CHART_TYPE_ADAPTERS,
    _get_chart_type_schema_impl,
)
from superset.mcp_service.chart.tool.list_chart_types import _list_chart_types_impl
from superset.utils import json

# SKIP list 1: registered MCP chart types without guidance, as
# ``chart_type: reason``. Prefer writing the guidance.
CHART_TYPES_WITHOUT_GUIDANCE: dict[str, str] = {}

# SKIP list 2: frontend charts that MCP clients cannot create, as
# ``viz_type: reason``. Remove the entry when an MCP plugin is added.
_NO_PLUGIN = "No MCP plugin yet"
VIZ_TYPES_WITHOUT_MCP_PLUGIN: dict[str, str] = {
    "bubble": "Legacy chart, replaced by bubble_v2",
    "butterfly": _NO_PLUGIN,
    "cal_heatmap": _NO_PLUGIN,
    "candlestick": _NO_PLUGIN,
    "cartodiagram": "Needs a saved chart and map layers as input; no MCP plugin",
    "chord": f"{_NO_PLUGIN}; sankey_v2 covers source-target flows",
    "compare": "Legacy key without a registered chart",
    "deck_arc": _NO_PLUGIN,
    "deck_contour": _NO_PLUGIN,
    "deck_geojson": _NO_PLUGIN,
    "deck_grid": _NO_PLUGIN,
    "deck_h3_hexagon": _NO_PLUGIN,
    "deck_heatmap": _NO_PLUGIN,
    "deck_hex": _NO_PLUGIN,
    "deck_multi": "Combines saved deck.gl charts; no MCP plugin",
    "deck_path": _NO_PLUGIN,
    "deck_polygon": _NO_PLUGIN,
    "deck_screengrid": _NO_PLUGIN,
    "deck_vector_tile": _NO_PLUGIN,
    "echarts_timeseries": "Generic form of the xy line, bar, area and scatter kinds",
    "echarts_timeseries_smooth": "Style variant of the xy line kind",
    "echarts_timeseries_step": "Style variant of the xy line kind",
    "graph_chart": _NO_PLUGIN,
    "horizon": _NO_PLUGIN,
    "mapbox": "Legacy key, replaced by point_cluster_map",
    "paired_ttest": _NO_PLUGIN,
    "para": _NO_PLUGIN,
    "partition": _NO_PLUGIN,
    "point_cluster_map": f"{_NO_PLUGIN}; deck_scatter covers points on a map",
    "pop_kpi": "Read through the big_number plugin, which cannot create it",
    "rose": _NO_PLUGIN,
    "time_pivot": _NO_PLUGIN,
    "time_table": _NO_PLUGIN,
    "tree_chart": _NO_PLUGIN,
    "word_cloud": _NO_PLUGIN,
}

FRONTEND = Path(__file__).parents[4] / "superset-frontend"
VIZ_TYPE_ENUM = FRONTEND / "packages/superset-ui-core/src/chart/types/VizType.ts"
# Every file that registers charts. change_detector.py runs these tests when one
# of them changes, so keep both lists in step.
REGISTRATION_FILES = (
    *sorted((FRONTEND / "src/visualizations/presets").rglob("*.ts*")),
    FRONTEND / "src/setup/setupPlugins.ts",
    FRONTEND / "src/setup/setupPluginsExtra.ts",
    FRONTEND / "plugins/preset-chart-deckgl/src/preset.ts",
)

# Plugins that draw more than one visualization. Their guidance must describe
# each one, so review it before changing an entry.
MULTIPLE_VIZ_TYPES = {
    "big_number": {"big_number", "big_number_total"},
    "table": {"table", "ag-grid-table"},
    "xy": {
        "echarts_area",
        "echarts_timeseries_bar",
        "echarts_timeseries_line",
        "echarts_timeseries_scatter",
    },
}

PLUGINS = {plugin.chart_type: plugin for plugin in get_registry().all_plugins()}
TEXT_FIELDS = ("question", "data", "method", "avoid")


@pytest.fixture(autouse=True)
def enable_host_gated_types(monkeypatch: pytest.MonkeyPatch) -> None:
    """Include chart types that need a host feature, such as interactive_pivot."""
    monkeypatch.setattr(feature_flag_manager, "is_feature_enabled", lambda _: True)


def _guidance(chart_type: str) -> ChartGuidance:
    if reason := CHART_TYPES_WITHOUT_GUIDANCE.get(chart_type):
        pytest.skip(f"{chart_type}: {reason}")
    guidance = PLUGINS[chart_type].guidance
    assert guidance is not None, (
        f"{type(PLUGINS[chart_type]).__name__} has no guidance. Declare "
        "guidance = ChartGuidance(...) on the plugin, or add "
        f"{chart_type!r} with a reason to CHART_TYPES_WITHOUT_GUIDANCE."
    )
    return guidance


def _frontend_viz_types() -> set[str]:
    """Return every chart key the frontend declares or registers."""
    keys = set(re.findall(r"= '([^']+)'", VIZ_TYPE_ENUM.read_text(encoding="utf-8")))
    for path in REGISTRATION_FILES:
        source = path.read_text(encoding="utf-8")
        registered = re.findall(r"\bconfigure\(\{\s*key:\s*([^\s,}]+)", source)
        assert len(registered) == source.count(".configure("), (
            f"Write every registration in {path.name} as configure({{ key: ... }})"
        )
        for key in registered:
            if literal := re.fullmatch(r"""['"]([^'"]+)['"]""", key):
                keys.add(literal.group(1))
            else:
                # VizType members are read above; the others are not charts.
                assert re.fullmatch(
                    r"(VizType|FilterPlugins|ChartCustomizationPlugins)\.\w+", key
                ), f"Register {key} in {path.name} with a VizType member or a literal"
    return keys


@pytest.mark.parametrize("chart_type", PLUGINS)
def test_chart_type_has_complete_guidance(chart_type: str) -> None:
    guidance = _guidance(chart_type)
    assert guidance.goals
    assert set(guidance.goals) <= set(get_args(ChartGoal))
    for field in TEXT_FIELDS:
        text = getattr(guidance, field)
        assert len(text) >= 40, f"{chart_type}.{field} is missing or too short"
        assert not re.search(r"\b(TODO|TBD|FIXME)\b|  ", text), (chart_type, field)
    assert guidance.question.endswith("?")


@pytest.mark.parametrize("chart_type", PLUGINS)
def test_alternatives_are_other_registered_types(chart_type: str) -> None:
    alternatives = _guidance(chart_type).alternatives
    assert alternatives
    assert set(alternatives) <= set(PLUGINS) - {chart_type}
    assert all(alternatives.values())


@pytest.mark.parametrize("chart_type", PLUGINS)
def test_fields_named_in_guidance_exist(chart_type: str) -> None:
    """A renamed or removed config field must not survive in the guidance."""
    guidance = _guidance(chart_type)
    texts = [(chart_type, getattr(guidance, field)) for field in TEXT_FIELDS]
    texts += guidance.alternatives.items()
    for owner, text in texts:
        properties = _CHART_TYPE_ADAPTERS[owner].json_schema()["properties"]
        assert set(re.findall(r"`([^`]+)`", text)) <= set(properties), (owner, text)


def test_guidance_covers_plugins_that_draw_several_visualizations() -> None:
    several = {
        chart_type: set(plugin.native_viz_types)
        for chart_type, plugin in PLUGINS.items()
        if len(plugin.native_viz_types) > 1
    }
    assert several == MULTIPLE_VIZ_TYPES


def test_limits_quoted_in_guidance_match_the_schema() -> None:
    """Numbers that guidance quotes from the config schemas stay true."""

    def field(chart_type: str, name: str) -> dict[str, Any]:
        return _CHART_TYPE_ADAPTERS[chart_type].json_schema()["properties"][name]

    assert field("histogram", "bins")["default"] == 5
    assert "default of 5" in _guidance("histogram").method
    assert field("gauge", "row_limit")["maximum"] == 10
    assert "10 at most" in _guidance("gauge").data
    assert field("funnel", "sort_by_metric")["default"] is True
    assert field("box_plot", "whisker_type")["default"] == "tukey"


def test_every_frontend_chart_is_creatable_or_skipped_with_a_reason() -> None:
    frontend = _frontend_viz_types()
    # Guards the parsing: these come from three different source files or forms.
    assert {"pie", "deck_arc", "deck_scatter"} <= frontend
    creatable = {viz for plugin in PLUGINS.values() for viz in plugin.native_viz_types}
    skipped = set(VIZ_TYPES_WITHOUT_MCP_PLUGIN)

    missing = frontend - creatable - skipped
    assert not missing, (
        f"Charts unknown to MCP clients: {sorted(missing)}. Add an MCP plugin with "
        "guidance, or add each key with a reason to VIZ_TYPES_WITHOUT_MCP_PLUGIN."
    )
    assert not skipped & creatable, "Remove entries that now have an MCP plugin"
    assert skipped <= frontend, "Remove entries for charts that no longer exist"


def test_skip_lists_are_current_and_give_reasons() -> None:
    assert set(CHART_TYPES_WITHOUT_GUIDANCE) <= set(PLUGINS)
    for chart_type in CHART_TYPES_WITHOUT_GUIDANCE:
        assert PLUGINS[chart_type].guidance is None, f"{chart_type} has guidance now"
    for skip_list in (CHART_TYPES_WITHOUT_GUIDANCE, VIZ_TYPES_WITHOUT_MCP_PLUGIN):
        for key, reason in skip_list.items():
            assert len(reason.strip()) >= 10, f"{key} needs a reason"


@pytest.mark.asyncio
async def test_server_texts_name_every_chart_type() -> None:
    """Static lists that a client reads first must not lag behind the registry."""
    tool = await mcp.get_tool("generate_chart")
    assert tool is not None
    instructions = get_default_instructions()
    for chart_type in PLUGINS:
        assert f'chart_type="{chart_type}"' in instructions, chart_type
        assert f"'{chart_type}'" in (tool.description or ""), chart_type
    assert "list_chart_types" in instructions


def test_list_chart_types_returns_summary_for_every_type() -> None:
    response = _list_chart_types_impl()
    entries = {entry["chart_type"]: entry for entry in response["chart_types"]}
    assert set(entries) == set(PLUGINS)
    assert response["selection_steps"] == list(SELECTION_STEPS)
    assert entries["pie"]["avoid"] == _guidance("pie").avoid
    # Clients read the whole response before choosing, so keep it small.
    assert len(json.dumps(response).encode("utf-8")) < 20_000


def test_list_chart_types_hides_disabled_types(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        registry_module,
        "_filter_config",
        registry_module._PluginFilterConfig(disabled_plugins=frozenset({"pie"})),
    )
    listed = {entry["chart_type"] for entry in _list_chart_types_impl()["chart_types"]}
    assert listed == set(PLUGINS) - {"pie"}


@pytest.mark.asyncio
async def test_guidance_never_recommends_a_disabled_type(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Following a disabled alternative returns DISABLED_CHART_TYPE."""
    assert "xy" in _get_chart_type_schema_impl("table")["guidance"]["alternatives"]
    monkeypatch.setattr(
        registry_module,
        "_filter_config",
        registry_module._PluginFilterConfig(disabled_plugins=frozenset({"xy"})),
    )
    enabled = set(PLUGINS) - {"xy"}
    with patch(
        "superset.mcp_service.auth.get_user_from_request",
        return_value=Mock(id=1, username="admin"),
    ):
        resource = json.loads(await get_chart_configs_resource())["chart_type_guidance"]
    assert set(resource) == enabled
    for chart_type in enabled:
        expected = {
            other: reason
            for other, reason in _guidance(chart_type).alternatives.items()
            if other != "xy"
        }
        tool = _get_chart_type_schema_impl(chart_type)["guidance"]
        assert tool["alternatives"] == expected
        assert resource[chart_type]["alternatives"] == expected


def test_selection_steps_do_not_name_chart_types() -> None:
    """The steps are the same everywhere, but any type can be disabled."""
    words = set(re.findall(r"\w+", " ".join(SELECTION_STEPS)))
    # "pie" and "table" are also ordinary words.
    assert not words & (set(PLUGINS) - {"pie", "table"})


def test_plugin_without_guidance_is_still_listed_and_described(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Extension plugins may omit guidance."""
    monkeypatch.setattr(type(PLUGINS["pie"]), "guidance", None)
    listed = {e["chart_type"]: e for e in _list_chart_types_impl()["chart_types"]}
    assert listed["pie"] == {"chart_type": "pie", "name": "Pie / Donut Chart"}
    assert "guidance" not in _get_chart_type_schema_impl("pie")


@pytest.mark.parametrize("chart_type", PLUGINS)
def test_schema_tool_returns_full_guidance(chart_type: str) -> None:
    guidance = _guidance(chart_type)
    returned = _get_chart_type_schema_impl(chart_type)["guidance"]
    assert returned == json.loads(json.dumps(guidance.details()))
    assert returned["method"] == guidance.method


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("argument", "owner"), [("sankey_v2", "sankey_v2"), ("bar", "xy"), ("auto", None)]
)
async def test_guided_prompt_uses_guidance(argument: str, owner: str | None) -> None:
    from superset.mcp_service.chart.prompts.create_chart_guided import (
        create_chart_guided_prompt,
    )

    with patch(
        "superset.mcp_service.auth.get_user_from_request",
        return_value=Mock(id=1, username="admin"),
    ):
        text = await create_chart_guided_prompt(chart_type=argument)
    assert "list_chart_types" in text
    assert all(step in text for step in SELECTION_STEPS)
    if owner:
        assert _guidance(owner).question in text
