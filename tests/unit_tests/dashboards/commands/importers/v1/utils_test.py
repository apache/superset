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
# pylint: disable=import-outside-toplevel, unused-argument

from typing import Any

import pytest

from superset.utils import json


def test_update_id_refs_preserves_per_occurrence_dynamic_titles() -> None:
    from superset.commands.dashboard.importers.v1.utils import update_id_refs

    titles = [
        {
            "template": "Revenue in {{country}}",
            "tokenMappings": {"country": "filter-id"},
        },
        {"template": "{{chart_title}} comparison", "tokenMappings": {}},
    ]
    config = {
        "position": {
            f"CHART{index}": {
                "id": f"CHART{index}",
                "type": "CHART",
                "meta": {
                    "chartId": 101,
                    "uuid": "chart-uuid",
                    "sliceNameOverride": f"Base {index}",
                    "dynamicTitle": title,
                },
            }
            for index, title in enumerate(titles)
        },
        "metadata": {
            "native_filter_configuration": [
                {"id": "filter-id", "scope": {"rootPath": ["ROOT_ID"], "excluded": []}}
            ]
        },
    }

    updated = update_id_refs(config, {"chart-uuid": 202}, {})

    for index, title in enumerate(titles):
        meta = updated["position"][f"CHART{index}"]["meta"]
        assert meta["chartId"] == 202
        assert meta["dynamicTitle"] == title
        assert meta["sliceNameOverride"] == f"Base {index}"
    assert updated["metadata"]["native_filter_configuration"][0]["id"] == "filter-id"


def test_update_id_refs_immune_missing(  # pylint: disable=invalid-name
    app_context: None,
):
    """
    Test that missing immune charts are ignored.

    A chart might be removed from a dashboard but still remain in the list of charts
    immune to filters. The missing chart ID should be simply ignored when the
    dashboard is imported.
    """
    from superset.commands.dashboard.importers.v1.utils import update_id_refs

    config = {
        "position": {
            "CHART1": {
                "id": "CHART1",
                "meta": {
                    "chartId": 101,
                    "uuid": "uuid1",
                },
                "type": "CHART",
            },
            "CHART2": {
                "id": "CHART2",
                "meta": {
                    "chartId": 102,
                    "uuid": "uuid2",
                },
                "type": "CHART",
            },
        },
        "metadata": {
            "filter_scopes": {
                "101": {"filter_name": {"immune": [102, 103]}},
                "104": {"filter_name": {"immune": [102, 103]}},
            },
            "native_filter_configuration": [],
        },
    }
    chart_ids = {"uuid1": 1, "uuid2": 2}
    dataset_info: dict[str, dict[str, Any]] = {}  # not used

    fixed = update_id_refs(config, chart_ids, dataset_info)
    assert fixed == {
        "position": {
            "CHART1": {
                "id": "CHART1",
                "meta": {"chartId": 1, "uuid": "uuid1"},
                "type": "CHART",
            },
            "CHART2": {
                "id": "CHART2",
                "meta": {"chartId": 2, "uuid": "uuid2"},
                "type": "CHART",
            },
        },
        "metadata": {
            "filter_scopes": {"1": {"filter_name": {"immune": [2]}}},
            "native_filter_configuration": [],
        },
    }


def test_update_id_refs_position_node_missing_type(  # pylint: disable=invalid-name
    app_context: None,
):
    """
    Test that position nodes without a ``type`` key are skipped, not fatal.

    Older exports and hand-edited bundles can carry layout nodes (e.g. markdown
    or grid containers) that lack a ``type`` key entirely, or a ``meta`` that
    isn't a dict. ``child["type"]``/``child["meta"]`` indexing raised a
    ``KeyError`` in that case; such nodes should
    just be ignored like any other non-chart node.
    """
    from superset.commands.dashboard.importers.v1.utils import update_id_refs

    config = {
        "position": {
            "CHART1": {
                "id": "CHART1",
                "meta": {"chartId": 101, "uuid": "uuid1"},
                "type": "CHART",
            },
            "UNTYPED1": {
                "id": "UNTYPED1",
                "meta": {"chartId": 102, "uuid": "uuid2"},
            },
            "MALFORMED_META1": {
                "id": "MALFORMED_META1",
                "meta": "not-a-dict",
                "type": "CHART",
            },
        },
        "metadata": {
            "filter_scopes": {},
            "native_filter_configuration": [],
        },
    }
    chart_ids = {"uuid1": 1, "uuid2": 2}
    dataset_info: dict[str, dict[str, Any]] = {}  # not used

    fixed = update_id_refs(config, chart_ids, dataset_info)
    assert fixed["position"]["CHART1"]["meta"]["chartId"] == 1
    assert fixed["position"]["UNTYPED1"]["meta"]["chartId"] == 102
    assert fixed["position"]["MALFORMED_META1"]["meta"] == "not-a-dict"


def test_build_uuid_to_id_map_skips_entries_without_type() -> None:
    """
    Position entries without a "type" key (e.g. the root grid/ROOT_ID entries
    in some exports) should be skipped rather than raising a KeyError.
    """
    from superset.commands.dashboard.importers.v1.utils import build_uuid_to_id_map

    position = {
        "ROOT_ID": {
            "children": ["GRID_ID"],
            "id": "ROOT_ID",
            # no "type" key here
        },
        "CHART-1": {
            "type": "CHART",
            "meta": {"uuid": "uuid-1", "chartId": 1},
        },
    }

    assert build_uuid_to_id_map(position) == {"uuid-1": 1}


def test_update_id_refs_timed_refresh_immune_slices_missing(  # pylint: disable=invalid-name
    app_context: None,
):
    """
    Test that missing timed refresh immune charts are ignored.

    Nothing prunes ``timed_refresh_immune_slices`` when a chart leaves the
    dashboard, and a chart in the layout is skipped at import when its dataset
    is not in the bundle. Either way the list can name a chart that has no new
    ID, and that entry should be dropped rather than failing the import.
    """
    from superset.commands.dashboard.importers.v1.utils import update_id_refs

    config = {
        "position": {
            "CHART1": {
                "id": "CHART1",
                "meta": {"chartId": 101, "uuid": "uuid1"},
                "type": "CHART",
            },
        },
        "metadata": {"timed_refresh_immune_slices": [101, 999]},
    }
    chart_ids = {"uuid1": 1}
    dataset_info: dict[str, dict[str, Any]] = {}  # not used

    fixed = update_id_refs(config, chart_ids, dataset_info)
    assert fixed["metadata"]["timed_refresh_immune_slices"] == [1]


def test_update_id_refs_expanded_slices_missing(  # pylint: disable=invalid-name
    app_context: None,
):
    """
    Test that missing expanded charts are ignored.

    ``expanded_slices`` is keyed by chart ID as a string and is not pruned when
    a chart leaves the dashboard, so it can name a chart that has no new ID.
    That entry should be dropped rather than failing the import, and so should a
    key that is not a chart ID at all.
    """
    from superset.commands.dashboard.importers.v1.utils import update_id_refs

    config = {
        "position": {
            "CHART1": {
                "id": "CHART1",
                "meta": {"chartId": 101, "uuid": "uuid1"},
                "type": "CHART",
            },
        },
        "metadata": {"expanded_slices": {"101": True, "999": False, "abc": True}},
    }
    chart_ids = {"uuid1": 1}
    dataset_info: dict[str, dict[str, Any]] = {}  # not used

    fixed = update_id_refs(config, chart_ids, dataset_info)
    assert fixed["metadata"]["expanded_slices"] == {"1": True}


def test_update_id_refs_remaps_string_typed_chart_ids(  # pylint: disable=invalid-name
    app_context: None,
):
    """
    Test that string-typed chart IDs are remapped rather than dropped.

    Both fields are written by the frontend and by older exports, so a live
    reference can arrive as a string. The exporter coerces these with ``int``,
    and the import side has to do the same or the reference is lost.
    """
    from superset.commands.dashboard.importers.v1.utils import update_id_refs

    config = {
        "position": {
            "CHART1": {
                "id": "CHART1",
                "meta": {"chartId": 101, "uuid": "uuid1"},
                "type": "CHART",
            },
        },
        "metadata": {
            "timed_refresh_immune_slices": ["101"],
            "expanded_slices": {101: True},
        },
    }
    chart_ids = {"uuid1": 1}
    dataset_info: dict[str, dict[str, Any]] = {}  # not used

    fixed = update_id_refs(config, chart_ids, dataset_info)
    assert fixed["metadata"]["timed_refresh_immune_slices"] == [1]
    assert fixed["metadata"]["expanded_slices"] == {"1": True}


def test_update_id_refs_filter_scopes_and_default_filters_unresolvable(  # pylint: disable=invalid-name
    app_context: None,
):
    """
    Test that unresolvable keys in the string-keyed filter fields are dropped.

    ``filter_scopes`` and ``default_filters`` are keyed by chart ID as a string,
    and ``filter_scopes`` carries chart IDs in its ``immune`` lists. A key that
    names no chart in the bundle was already dropped, but one that is not a
    number at all failed the import, and a resolvable ``immune`` entry given as
    a string was dropped instead of remapped.
    """
    from superset.commands.dashboard.importers.v1.utils import update_id_refs

    config = {
        "position": {
            "CHART1": {
                "id": "CHART1",
                "meta": {"chartId": 101, "uuid": "uuid1"},
                "type": "CHART",
            },
            "CHART2": {
                "id": "CHART2",
                "meta": {"chartId": 102, "uuid": "uuid2"},
                "type": "CHART",
            },
        },
        "metadata": {
            "filter_scopes": {
                "101": {"region": {"scope": ["ROOT_ID"], "immune": ["102", 999]}},
                "999": {"region": {"scope": ["ROOT_ID"], "immune": []}},
                "abc": {"region": {"scope": ["ROOT_ID"], "immune": []}},
            },
            "default_filters": json.dumps(
                {
                    "101": {"region": ["East"]},
                    "999": {"region": ["West"]},
                    "abc": {"region": ["North"]},
                }
            ),
        },
    }
    chart_ids = {"uuid1": 1, "uuid2": 2}
    dataset_info: dict[str, dict[str, Any]] = {}  # not used

    fixed = update_id_refs(config, chart_ids, dataset_info)
    assert fixed["metadata"]["filter_scopes"] == {
        "1": {"region": {"scope": ["ROOT_ID"], "immune": [2]}}
    }
    assert json.loads(fixed["metadata"]["default_filters"]) == {
        "1": {"region": ["East"]}
    }


def test_update_native_filter_config_scope_excluded():
    from superset.commands.dashboard.importers.v1.utils import update_id_refs

    config = {
        "position": {
            "CHART1": {
                "id": "CHART1",
                "meta": {"chartId": 101, "uuid": "uuid1"},
                "type": "CHART",
            },
            "CHART2": {
                "id": "CHART2",
                "meta": {"chartId": 102, "uuid": "uuid2"},
                "type": "CHART",
            },
        },
        "metadata": {
            "native_filter_configuration": [{"scope": {"excluded": [101, 102, 103]}}],
        },
    }
    chart_ids = {"uuid1": 1, "uuid2": 2}
    dataset_info: dict[str, dict[str, Any]] = {}  # not used

    fixed = update_id_refs(config, chart_ids, dataset_info)
    assert fixed == {
        "position": {
            "CHART1": {
                "id": "CHART1",
                "meta": {"chartId": 1, "uuid": "uuid1"},
                "type": "CHART",
            },
            "CHART2": {
                "id": "CHART2",
                "meta": {"chartId": 2, "uuid": "uuid2"},
                "type": "CHART",
            },
        },
        "metadata": {"native_filter_configuration": [{"scope": {"excluded": [1, 2]}}]},
    }


def test_update_native_filter_config_preserves_rootpath_and_remaps_excluded():
    """
    Regression guard for #19944: a native filter's ``scope`` has two parts that
    must both survive an export/import roundtrip:

    - ``rootPath`` controls *which* dashboard sections (tabs/rows) the filter
      applies to. It uses position keys (``ROOT_ID``, ``TAB-xxx``), not chart
      IDs, so ``update_id_refs`` must leave it untouched.
    - ``excluded`` is a list of chart IDs the filter does NOT apply to within
      its rootPath. Those IDs must be remapped to destination-env IDs.

    The original bug report — "filters are automatically applied to all charts,
    even if a different scoping was defined before the export" — describes a
    rootPath silently being collapsed back to ``["ROOT_ID"]`` (i.e. "apply
    everywhere"). This test pins the post-refactor contract: the import path
    must not mutate or drop ``rootPath``.
    """
    from superset.commands.dashboard.importers.v1.utils import update_id_refs

    config: dict[str, Any] = {
        "position": {
            "CHART1": {
                "id": "CHART1",
                "meta": {"chartId": 101, "uuid": "uuid1"},
                "type": "CHART",
            },
            "CHART2": {
                "id": "CHART2",
                "meta": {"chartId": 102, "uuid": "uuid2"},
                "type": "CHART",
            },
            "CHART3": {
                "id": "CHART3",
                "meta": {"chartId": 103, "uuid": "uuid3"},
                "type": "CHART",
            },
        },
        "metadata": {
            "native_filter_configuration": [
                {
                    "id": "NATIVE_FILTER-region",
                    "name": "Region",
                    "scope": {
                        # Filter applies only to charts under TAB-revenue,
                        # except chart 102 which is explicitly excluded.
                        "rootPath": ["TAB-revenue"],
                        "excluded": [102],
                    },
                },
                {
                    "id": "NATIVE_FILTER-product",
                    "name": "Product",
                    "scope": {
                        # Different filter, different rootPath; must not be
                        # cross-contaminated with the first filter's scope.
                        "rootPath": ["TAB-inventory", "TAB-revenue"],
                        "excluded": [101, 103],
                    },
                },
            ],
        },
    }
    chart_ids = {"uuid1": 1, "uuid2": 2, "uuid3": 3}
    dataset_info: dict[str, dict[str, Any]] = {}

    fixed = update_id_refs(config, chart_ids, dataset_info)
    filters = fixed["metadata"]["native_filter_configuration"]

    # rootPath uses position keys, not chart IDs — must pass through unchanged.
    assert filters[0]["scope"]["rootPath"] == ["TAB-revenue"]
    assert filters[1]["scope"]["rootPath"] == ["TAB-inventory", "TAB-revenue"]

    # excluded uses chart IDs — must be remapped to destination-env IDs.
    assert filters[0]["scope"]["excluded"] == [2]
    assert filters[1]["scope"]["excluded"] == [1, 3]


def test_update_native_filter_config_default_rootpath_preserved():
    """
    The "apply everywhere" default — ``rootPath: ["ROOT_ID"]`` — must also
    survive untouched. A regression that special-cased this value (e.g. by
    deleting it) would silently change "apply everywhere" into "apply nowhere"
    on import, since downstream consumers treat a missing rootPath as empty
    rather than as the default.
    """
    from superset.commands.dashboard.importers.v1.utils import update_id_refs

    config: dict[str, Any] = {
        "position": {
            "CHART1": {
                "id": "CHART1",
                "meta": {"chartId": 101, "uuid": "uuid1"},
                "type": "CHART",
            },
        },
        "metadata": {
            "native_filter_configuration": [
                {
                    "id": "NATIVE_FILTER-global",
                    "name": "Global",
                    "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
                }
            ],
        },
    }
    chart_ids = {"uuid1": 1}
    dataset_info: dict[str, dict[str, Any]] = {}

    fixed = update_id_refs(config, chart_ids, dataset_info)
    scope = fixed["metadata"]["native_filter_configuration"][0]["scope"]

    assert scope["rootPath"] == ["ROOT_ID"]
    assert scope["excluded"] == []


def test_update_id_refs_remaps_charts_in_scope():
    """
    Regression for #26338: ``chartsInScope`` on a native filter holds chart
    IDs and must be remapped from source-env IDs to destination-env IDs
    during import.

    The export side already converts ``chartsInScope`` IDs to UUIDs (see
    ``export_example.py:325``). The import side must symmetrically convert
    them back to the destination environment's chart IDs. Without that
    remap, the field carries stale source IDs into the imported dashboard
    and breaks ``filtersInScope`` / ``filtersOutScope`` computation —
    filters end up applied to the wrong charts (or none at all).
    """
    from superset.commands.dashboard.importers.v1.utils import update_id_refs

    config: dict[str, Any] = {
        "position": {
            "CHART1": {
                "id": "CHART1",
                "meta": {"chartId": 101, "uuid": "uuid1"},
                "type": "CHART",
            },
            "CHART2": {
                "id": "CHART2",
                "meta": {"chartId": 102, "uuid": "uuid2"},
                "type": "CHART",
            },
        },
        "metadata": {
            "native_filter_configuration": [
                {
                    "id": "NATIVE_FILTER-region",
                    "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
                    # chartsInScope contains source-env chart IDs.
                    "chartsInScope": [101, 102, 103],
                }
            ],
        },
    }
    chart_ids = {"uuid1": 1, "uuid2": 2}
    dataset_info: dict[str, dict[str, Any]] = {}

    fixed = update_id_refs(config, chart_ids, dataset_info)
    filter_config = fixed["metadata"]["native_filter_configuration"][0]

    # Resolved IDs are remapped; unknown IDs (103) are dropped rather than
    # left to silently bind to whatever chart owns that integer in the
    # destination environment.
    assert filter_config["chartsInScope"] == [1, 2]


def test_update_id_refs_remaps_cross_filter_charts_in_scope():
    """
    Companion to test_update_id_refs_remaps_charts_in_scope. Cross-filter
    config also stores ``chartsInScope`` (under ``crossFilters`` per chart)
    and must be remapped on import for the same reason.
    """
    from superset.commands.dashboard.importers.v1.utils import update_id_refs

    config: dict[str, Any] = {
        "position": {
            "CHART1": {
                "id": "CHART1",
                "meta": {"chartId": 101, "uuid": "uuid1"},
                "type": "CHART",
            },
            "CHART2": {
                "id": "CHART2",
                "meta": {"chartId": 102, "uuid": "uuid2"},
                "type": "CHART",
            },
        },
        "metadata": {
            "chart_configuration": {
                "101": {
                    "id": 101,
                    "crossFilters": {
                        "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
                        "chartsInScope": [101, 102, 103],
                    },
                },
            },
        },
    }
    chart_ids = {"uuid1": 1, "uuid2": 2}
    dataset_info: dict[str, dict[str, Any]] = {}

    fixed = update_id_refs(config, chart_ids, dataset_info)
    cross_filters = fixed["metadata"]["chart_configuration"]["1"]["crossFilters"]

    assert cross_filters["chartsInScope"] == [1, 2]


def test_update_id_refs_remaps_global_chart_configuration_charts_in_scope():
    """
    Per-chart and native-filter ``chartsInScope`` are remapped by their own
    branches; ``global_chart_configuration.chartsInScope`` lives next to
    ``global_chart_configuration.scope.excluded`` and needs the same treatment
    so the global cross-filter scope cache doesn't keep stale source-env IDs.
    """
    from superset.commands.dashboard.importers.v1.utils import update_id_refs

    config: dict[str, Any] = {
        "position": {
            "CHART1": {
                "id": "CHART1",
                "meta": {"chartId": 101, "uuid": "uuid1"},
                "type": "CHART",
            },
            "CHART2": {
                "id": "CHART2",
                "meta": {"chartId": 102, "uuid": "uuid2"},
                "type": "CHART",
            },
        },
        "metadata": {
            "global_chart_configuration": {
                "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
                "chartsInScope": [101, 102, 103],
            },
        },
    }
    chart_ids = {"uuid1": 1, "uuid2": 2}
    dataset_info: dict[str, dict[str, Any]] = {}

    fixed = update_id_refs(config, chart_ids, dataset_info)

    assert fixed["metadata"]["global_chart_configuration"]["chartsInScope"] == [1, 2]


def test_update_id_refs_cross_filter_chart_configuration_key_and_excluded_mapping():
    from superset.commands.dashboard.importers.v1.utils import update_id_refs

    # Build a minimal dashboard position with uuids -> old ids
    config: dict[str, Any] = {
        "position": {
            "CHART1": {
                "id": "CHART1",
                "meta": {"chartId": 101, "uuid": "uuid1"},
                "type": "CHART",
            },
            "CHART2": {
                "id": "CHART2",
                "meta": {"chartId": 102, "uuid": "uuid2"},
                "type": "CHART",
            },
        },
        "metadata": {
            "chart_configuration": {
                "101": {
                    "id": 101,
                    "crossFilters": {"scope": {"excluded": [102, 103]}},
                },
                "104": {"crossFilters": {"scope": {"excluded": [105]}}},
            },
            "global_chart_configuration": {"scope": {"excluded": [102, 999]}},
        },
    }

    chart_ids = {"uuid1": 1, "uuid2": 2}
    dataset_info: dict[str, dict[str, Any]] = {}

    fixed = update_id_refs(config, chart_ids, dataset_info)

    metadata = fixed["metadata"]
    # Expect top-level key remapped from "101" to "1"
    assert "1" in metadata["chart_configuration"]
    assert "101" not in metadata["chart_configuration"]

    chart_config = metadata["chart_configuration"]["1"]
    # Expect inner id updated to new id
    assert chart_config.get("id") == 1
    # Expect excluded list remapped and unknown ids dropped
    assert chart_config["crossFilters"]["scope"]["excluded"] == [2]

    # Expect entries without id_map mapping to be dropped
    assert "104" not in metadata["chart_configuration"]

    # Expect global scope excluded remapped too
    assert metadata["global_chart_configuration"]["scope"]["excluded"] == [2]


def test_update_id_refs_cross_filter_handles_string_excluded():
    from superset.commands.dashboard.importers.v1.utils import update_id_refs

    config: dict[str, Any] = {
        "position": {
            "CHART1": {
                "id": "CHART1",
                "meta": {"chartId": 101, "uuid": "uuid1"},
                "type": "CHART",
            },
        },
        "metadata": {
            "chart_configuration": {
                "101": {"crossFilters": {"scope": {"excluded": "all"}}}
            }
        },
    }

    chart_ids = {"uuid1": 1}
    dataset_info: dict[str, dict[str, Any]] = {}

    fixed = update_id_refs(config, chart_ids, dataset_info)
    # Should not raise and should remap key
    assert "1" in fixed["metadata"]["chart_configuration"]


def test_update_id_refs_preserves_time_grains_in_native_filters():
    """
    Test that time_grains allowlist is preserved during dashboard import.

    The time_grains field is a top-level filter configuration key that should
    survive the update_id_refs transformation without modification.
    """
    from superset.commands.dashboard.importers.v1.utils import update_id_refs

    config: dict[str, Any] = {
        "position": {
            "CHART1": {
                "id": "CHART1",
                "meta": {"chartId": 101, "uuid": "uuid1"},
                "type": "CHART",
            },
        },
        "metadata": {
            "native_filter_configuration": [
                {
                    "id": "NATIVE_FILTER-abc123",
                    "filterType": "filter_timegrain",
                    "name": "Time Grain",
                    "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
                    "targets": [{"datasetId": 201, "column": {"name": "dttm"}}],
                    "controlValues": {},
                    "time_grains": ["P1D", "P1W", "P1M"],
                }
            ]
        },
    }

    chart_ids = {"uuid1": 1}
    dataset_info: dict[str, dict[str, Any]] = {}

    fixed = update_id_refs(config, chart_ids, dataset_info)

    # Verify time_grains is preserved unchanged
    filter_config = fixed["metadata"]["native_filter_configuration"][0]
    assert filter_config.get("time_grains") == ["P1D", "P1W", "P1M"]
    assert filter_config.get("filterType") == "filter_timegrain"


def test_find_native_filter_datasets_includes_display_controls():
    """
    Test that find_native_filter_datasets also returns dataset UUIDs
    from chart_customization_config (display controls).
    """
    from superset.commands.dashboard.importers.v1.utils import (
        find_native_filter_datasets,
    )

    metadata = {
        "native_filter_configuration": [
            {"targets": [{"datasetUuid": "uuid-native-1"}]},
        ],
        "chart_customization_config": [
            {"targets": [{"datasetUuid": "uuid-display-1"}]},
            {"targets": [{"datasetUuid": "uuid-display-2"}]},
            {"targets": []},
        ],
    }

    uuids = find_native_filter_datasets(metadata)
    assert uuids == {"uuid-native-1", "uuid-display-1", "uuid-display-2"}


def test_update_id_refs_fixes_display_control_dataset_references():
    """
    Test that update_id_refs converts datasetUuid back to datasetId in
    chart_customization_config (display controls) during import.
    """
    from superset.commands.dashboard.importers.v1.utils import update_id_refs

    config: dict[str, Any] = {
        "position": {
            "CHART1": {
                "id": "CHART1",
                "meta": {"chartId": 101, "uuid": "uuid1"},
                "type": "CHART",
            },
        },
        "metadata": {
            "native_filter_configuration": [],
            "chart_customization_config": [
                {
                    "id": "CUSTOMIZATION-abc",
                    "type": "CHART_CUSTOMIZATION",
                    # dual-write format: both fields present in exported bundle
                    "targets": [
                        {
                            "datasetId": 99,
                            "datasetUuid": "ds-uuid-1",
                            "column": {"name": "col"},
                        }
                    ],
                },
                {
                    "id": "CUSTOMIZATION-divider",
                    "type": "CHART_CUSTOMIZATION_DIVIDER",
                    "targets": [],
                },
            ],
        },
    }

    chart_ids = {"uuid1": 1}
    dataset_info: dict[str, dict[str, Any]] = {
        "ds-uuid-1": {"datasource_id": 42},
    }

    fixed = update_id_refs(config, chart_ids, dataset_info)

    customizations = fixed["metadata"]["chart_customization_config"]
    target = customizations[0]["targets"][0]
    assert target["datasetId"] == 42  # updated to destination-env ID
    assert "datasetUuid" not in target  # consumed by import
    assert customizations[1]["targets"] == []


def test_update_id_refs_remaps_display_control_scope() -> None:
    """
    A display control's ``scope.excluded`` and ``chartsInScope`` hold chart IDs
    and must be remapped to the destination environment's IDs, the same way a
    native filter's are.

    The destination reuses source ID 103 for an unrelated chart, so an ID left
    as it was would exclude the wrong chart instead of none.
    """
    from superset.commands.dashboard.importers.v1.utils import update_id_refs

    config: dict[str, Any] = {
        "position": {
            f"CHART{i}": {
                "id": f"CHART{i}",
                "meta": {"chartId": 100 + i, "uuid": f"uuid{i}"},
                "type": "CHART",
            }
            for i in (1, 2, 3)
        },
        "metadata": {
            "chart_customization_config": [
                {
                    "id": "CHART_CUSTOMIZATION-1",
                    "type": "CHART_CUSTOMIZATION",
                    # 999 is not in the bundle and cannot be resolved
                    "scope": {"rootPath": ["ROOT_ID"], "excluded": [103, 999]},
                    "chartsInScope": [101, 102, 999],
                    "targets": [],
                },
            ],
        },
    }

    fixed = update_id_refs(config, {"uuid1": 103, "uuid2": 104, "uuid3": 105}, {})

    display_control = fixed["metadata"]["chart_customization_config"][0]
    assert display_control["scope"] == {"rootPath": ["ROOT_ID"], "excluded": [105]}
    assert display_control["chartsInScope"] == [103, 104]


def test_update_id_refs_removes_stale_dataset_id_when_uuid_unresolvable():
    """
    When a target has both datasetId and datasetUuid but the UUID is absent
    from dataset_info, the stale datasetId must also be removed. A visibly
    broken control is safer than one silently bound to whatever dataset
    happens to own that integer ID in the destination environment.
    """
    from superset.commands.dashboard.importers.v1.utils import update_id_refs

    config: dict[str, Any] = {
        "position": {},
        "metadata": {
            "native_filter_configuration": [],
            "chart_customization_config": [
                {
                    "id": "CUSTOMIZATION-abc",
                    "type": "CHART_CUSTOMIZATION",
                    "targets": [{"datasetId": 99, "datasetUuid": "uuid-missing"}],
                },
            ],
        },
    }

    fixed = update_id_refs(config, {}, {})

    target = fixed["metadata"]["chart_customization_config"][0]["targets"][0]
    assert "datasetUuid" not in target
    assert "datasetId" not in target


def test_update_id_refs_skips_display_control_target_on_missing_uuid():
    """
    When a display control target's datasetUuid is absent from dataset_info
    (e.g. a partially corrupt export bundle), update_id_refs skips the target
    silently rather than raising KeyError — the datasetUuid is popped and no
    datasetId is written, leaving the target without a dataset reference.
    """
    from superset.commands.dashboard.importers.v1.utils import update_id_refs

    config: dict[str, Any] = {
        "position": {},
        "metadata": {
            "native_filter_configuration": [],
            "chart_customization_config": [
                {
                    "id": "CUSTOMIZATION-abc",
                    "type": "CHART_CUSTOMIZATION",
                    "targets": [{"datasetUuid": "uuid-missing-from-bundle"}],
                },
            ],
        },
    }

    fixed = update_id_refs(config, {}, {})

    target = fixed["metadata"]["chart_customization_config"][0]["targets"][0]
    assert "datasetUuid" not in target
    assert "datasetId" not in target


def test_update_id_refs_handles_missing_time_grains():
    """
    Test backward compatibility when time_grains is not present.

    Existing filters without time_grains should not break during import.
    """
    from superset.commands.dashboard.importers.v1.utils import update_id_refs

    config: dict[str, Any] = {
        "position": {
            "CHART1": {
                "id": "CHART1",
                "meta": {"chartId": 101, "uuid": "uuid1"},
                "type": "CHART",
            },
        },
        "metadata": {
            "native_filter_configuration": [
                {
                    "id": "NATIVE_FILTER-legacy",
                    "filterType": "filter_timegrain",
                    "name": "Legacy Time Grain",
                    "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
                    "targets": [{"datasetId": 201, "column": {"name": "dttm"}}],
                    "controlValues": {},
                    # Note: no time_grains key (legacy filter)
                }
            ]
        },
    }

    chart_ids = {"uuid1": 1}
    dataset_info: dict[str, dict[str, Any]] = {}

    fixed = update_id_refs(config, chart_ids, dataset_info)

    # Verify filter is still valid and legacy payload keeps time_grains absent
    filter_config = fixed["metadata"]["native_filter_configuration"][0]
    assert filter_config.get("filterType") == "filter_timegrain"
    assert "time_grains" not in filter_config


def test_update_id_refs_cross_filter_uuid_keyed_config_remapped() -> None:
    """
    Test that UUID-keyed chart_configuration entries (from example exports) are
    properly remapped to new integer IDs during import, including UUID values in
    chartsInScope.

    export_example.remap_chart_configuration produces chart_configuration keyed by
    chart UUIDs with UUID values in crossFilters.chartsInScope.
    """
    from superset.commands.dashboard.importers.v1.utils import update_id_refs

    config: dict[str, Any] = {
        "position": {
            "CHART1": {
                "id": "CHART1",
                "meta": {"chartId": 101, "uuid": "uuid1"},
                "type": "CHART",
            },
            "CHART2": {
                "id": "CHART2",
                "meta": {"chartId": 102, "uuid": "uuid2"},
                "type": "CHART",
            },
        },
        "metadata": {
            "chart_configuration": {
                # UUID-keyed format from export_example
                "uuid1": {
                    "id": "uuid1",
                    "crossFilters": {
                        "chartsInScope": ["uuid2"],  # UUID reference
                        "scope": {"excluded": []},
                    },
                },
                "uuid2": {
                    "id": "uuid2",
                    "crossFilters": {
                        "chartsInScope": ["uuid1"],  # UUID reference
                        "scope": {"excluded": []},
                    },
                },
            }
        },
    }

    chart_ids = {"uuid1": 1, "uuid2": 2}
    dataset_info: dict[str, dict[str, Any]] = {}

    fixed = update_id_refs(config, chart_ids, dataset_info)

    chart_cfg = fixed["metadata"]["chart_configuration"]
    # UUID keys should be remapped to new integer keys
    assert "1" in chart_cfg
    assert "2" in chart_cfg
    assert "uuid1" not in chart_cfg
    assert "uuid2" not in chart_cfg
    # Inner id fields should be new integer IDs
    assert chart_cfg["1"]["id"] == 1
    assert chart_cfg["2"]["id"] == 2
    # chartsInScope UUIDs should be remapped to new integer IDs
    assert chart_cfg["1"]["crossFilters"]["chartsInScope"] == [2]
    assert chart_cfg["2"]["crossFilters"]["chartsInScope"] == [1]


def test_update_id_refs_cross_filter_uuid_keyed_unknown_preserved() -> None:
    """
    Test that UUID-keyed chart_configuration entries with no matching position
    entry are preserved unchanged rather than silently dropped.
    """
    from superset.commands.dashboard.importers.v1.utils import update_id_refs

    unknown_uuid = "ffffffff-0000-0000-0000-000000000000"
    config: dict[str, Any] = {
        "position": {
            "CHART1": {
                "id": "CHART1",
                "meta": {"chartId": 101, "uuid": "uuid1"},
                "type": "CHART",
            },
        },
        "metadata": {
            "chart_configuration": {
                "101": {"id": 101, "crossFilters": {"scope": {"excluded": []}}},
                unknown_uuid: {"id": unknown_uuid, "crossFilters": {}},
            }
        },
    }

    chart_ids = {"uuid1": 1}
    dataset_info: dict[str, dict[str, Any]] = {}

    fixed = update_id_refs(config, chart_ids, dataset_info)

    chart_cfg = fixed["metadata"]["chart_configuration"]
    # Integer-keyed entry should be remapped
    assert "1" in chart_cfg
    assert "101" not in chart_cfg
    # Unknown UUID-keyed entry should be preserved unchanged
    assert unknown_uuid in chart_cfg


def test_update_id_refs_cross_filter_charts_in_scope() -> None:
    """
    Test that chartsInScope references in cross-filter configurations are updated.

    This is a fix for issue #26338 - chartsInScope references in chart_configuration
    and global_chart_configuration were not being updated during dashboard import.
    """
    from superset.commands.dashboard.importers.v1.utils import update_id_refs

    config: dict[str, Any] = {
        "position": {
            "CHART1": {
                "id": "CHART1",
                "meta": {"chartId": 101, "uuid": "uuid1"},
                "type": "CHART",
            },
            "CHART2": {
                "id": "CHART2",
                "meta": {"chartId": 102, "uuid": "uuid2"},
                "type": "CHART",
            },
            "CHART3": {
                "id": "CHART3",
                "meta": {"chartId": 103, "uuid": "uuid3"},
                "type": "CHART",
            },
        },
        "metadata": {
            "chart_configuration": {
                "101": {
                    "id": 101,
                    "crossFilters": {
                        "chartsInScope": [102, 103],
                        "scope": {"excluded": [101]},
                    },
                },
                "102": {
                    "id": 102,
                    "crossFilters": {
                        "chartsInScope": [101, 103, 999],  # 999 should be dropped
                        "scope": {"excluded": []},
                    },
                },
            },
            "global_chart_configuration": {
                "chartsInScope": [101, 102, 103, 999],  # 999 should be dropped
                "scope": {"excluded": [103]},
            },
        },
    }

    chart_ids = {"uuid1": 1, "uuid2": 2, "uuid3": 3}
    dataset_info: dict[str, dict[str, Any]] = {}

    fixed = update_id_refs(config, chart_ids, dataset_info)

    metadata = fixed["metadata"]

    # Check chart_configuration chartsInScope is updated
    assert metadata["chart_configuration"]["1"]["crossFilters"]["chartsInScope"] == [
        2,
        3,
    ]
    assert metadata["chart_configuration"]["2"]["crossFilters"]["chartsInScope"] == [
        1,
        3,
    ]

    # Check global_chart_configuration chartsInScope is updated
    assert metadata["global_chart_configuration"]["chartsInScope"] == [1, 2, 3]
    assert metadata["global_chart_configuration"]["scope"]["excluded"] == [3]


def test_update_id_refs_native_filter_missing_dataset_uuid(caplog: Any) -> None:
    """
    When a native filter target's datasetUuid is absent from dataset_info,
    update_id_refs removes datasetUuid and any stale datasetId and logs a
    warning instead of raising KeyError.
    """
    from superset.commands.dashboard.importers.v1.utils import update_id_refs

    config: dict[str, Any] = {
        "position": {},
        "metadata": {
            "native_filter_configuration": [
                {
                    "id": "NATIVE_FILTER-1",
                    "targets": [{"datasetId": 99, "datasetUuid": "uuid-missing"}],
                },
                {
                    "id": "NATIVE_FILTER-2",
                    "targets": [{"datasetUuid": "uuid-missing-only"}],
                },
                {
                    "id": "NATIVE_FILTER-3",
                    "targets": [{"datasetUuid": "ds-uuid-1"}],
                },
            ],
        },
    }
    dataset_info: dict[str, dict[str, Any]] = {
        "ds-uuid-1": {"datasource_id": 42},
    }

    with caplog.at_level("WARNING"):
        fixed = update_id_refs(config, {}, dataset_info)

    filters = fixed["metadata"]["native_filter_configuration"]
    assert filters[0]["targets"][0] == {}
    assert filters[1]["targets"][0] == {}
    assert filters[2]["targets"][0] == {"datasetId": 42}
    assert "unknown dataset UUID uuid-missing" in caplog.text
    assert "unknown dataset UUID uuid-missing-only" in caplog.text


def test_update_id_refs_handles_null_native_filter_lists() -> None:
    """
    When native_filter_configuration or a filter's targets is explicitly null,
    update_id_refs skips them without raising TypeError.
    """
    from superset.commands.dashboard.importers.v1.utils import update_id_refs

    fixed_null_list = update_id_refs(
        {"position": {}, "metadata": {"native_filter_configuration": None}},
        {},
        {},
    )
    assert fixed_null_list["metadata"]["native_filter_configuration"] is None

    fixed_null_targets = update_id_refs(
        {
            "position": {},
            "metadata": {
                "native_filter_configuration": [
                    {"id": "NATIVE_FILTER-1", "targets": None}
                ]
            },
        },
        {},
        {},
    )
    assert (
        fixed_null_targets["metadata"]["native_filter_configuration"][0]["targets"]
        is None
    )


MALFORMED_POSITION: dict[str, Any] = {
    "DASHBOARD_VERSION_KEY": "v2",
    "CHART-OK": {"type": "CHART", "meta": {"uuid": "uuid1", "chartId": 101}},
    "CHART-NO-CHART-ID": {"type": "CHART", "meta": {"uuid": "uuid2"}},
    "CHART-NO-META": {"type": "CHART"},
    "CHART-NULL-META": {"type": "CHART", "meta": None},
    "CHART-STRING-META": {"type": "CHART", "meta": "corrupt"},
    "CHART-DICT-UUID": {"type": "CHART", "meta": {"uuid": {"a": 1}, "chartId": 7}},
    "CHART-LIST-UUID": {"type": "CHART", "meta": {"uuid": ["x"], "chartId": 8}},
    "CHART-LIST-CHART-ID": {"type": "CHART", "meta": {"uuid": "uuid3", "chartId": []}},
    "NO-TYPE": {"meta": {"uuid": "uuid4", "chartId": 9}},
    "ROW-1": {"type": "ROW", "meta": {}},
}


def test_build_uuid_to_id_map_skips_malformed_position_entries() -> None:
    """
    Malformed position entries (no ``type``, missing or non-dict ``meta``,
    non-string ``uuid``, missing or unhashable ``chartId``) are skipped instead
    of raising ``KeyError``/``TypeError``.
    """
    from superset.commands.dashboard.importers.v1.utils import build_uuid_to_id_map

    assert build_uuid_to_id_map(MALFORMED_POSITION) == {"uuid1": 101}


def test_build_uuid_to_id_map_keeps_integral_float_chart_ids() -> None:
    """
    An integral float ``chartId`` like ``101.0`` still maps, so legacy integer
    references to it get remapped; non-integral floats and booleans don't.
    """
    from superset.commands.dashboard.importers.v1.utils import (
        build_uuid_to_id_map,
        update_id_refs,
    )

    position = {
        "CHART-FLOAT": {"type": "CHART", "meta": {"uuid": "uuid1", "chartId": 101.0}},
        "CHART-FRACTION": {
            "type": "CHART",
            "meta": {"uuid": "uuid2", "chartId": 102.5},
        },
        "CHART-BOOL": {"type": "CHART", "meta": {"uuid": "uuid3", "chartId": True}},
    }
    assert build_uuid_to_id_map(position) == {"uuid1": 101}

    config = {
        "position": position,
        "metadata": {"timed_refresh_immune_slices": [101]},
    }
    fixed = update_id_refs(config, {"uuid1": 1}, {})
    assert fixed["metadata"]["timed_refresh_immune_slices"] == [1]


def test_find_chart_uuids_skips_malformed_position_entries() -> None:
    """
    Every well-formed chart UUID is found, including one without a ``chartId``,
    and malformed entries are skipped.
    """
    from superset.commands.dashboard.importers.v1.utils import find_chart_uuids

    assert find_chart_uuids(MALFORMED_POSITION) == {"uuid1", "uuid2", "uuid3"}


def test_update_id_refs_skips_malformed_position_entries() -> None:
    """
    ``update_id_refs`` remaps the well-formed chart nodes and leaves malformed
    ones untouched instead of failing the import.
    """
    import copy

    from superset.commands.dashboard.importers.v1.utils import update_id_refs

    config = {
        "position": copy.deepcopy(MALFORMED_POSITION),
        "metadata": {"timed_refresh_immune_slices": [101, 7]},
    }
    fixed = update_id_refs(config, {"uuid1": 1, "uuid2": 2, "uuid3": 3}, {})

    position = fixed["position"]
    assert position["CHART-OK"]["meta"]["chartId"] == 1
    assert position["CHART-NO-CHART-ID"]["meta"]["chartId"] == 2
    assert position["CHART-LIST-CHART-ID"]["meta"]["chartId"] == 3
    assert position["CHART-NO-META"] == {"type": "CHART"}
    assert position["CHART-NULL-META"]["meta"] is None
    assert position["CHART-DICT-UUID"]["meta"] == {"uuid": {"a": 1}, "chartId": 7}
    assert position["NO-TYPE"]["meta"]["chartId"] == 9
    assert fixed["metadata"]["timed_refresh_immune_slices"] == [1]


@pytest.mark.parametrize(
    "node",
    [
        pytest.param({"type": "CHART", "meta": {"uuid": "u"}}, id="missing-chart-id"),
        pytest.param(
            {"type": "CHART", "meta": {"uuid": {"a": 1}, "chartId": 7}},
            id="dict-uuid",
        ),
        pytest.param(
            {"type": "CHART", "meta": {"uuid": ["x"], "chartId": 8}},
            id="list-uuid",
        ),
        pytest.param(
            {"type": "CHART", "meta": {"uuid": "u", "chartId": []}},
            id="unhashable-chart-id",
        ),
    ],
)
def test_update_id_refs_skips_single_malformed_position_node(
    node: dict[str, Any],
) -> None:
    """
    Each malformed-node guard on its own: a position holding only that node
    imports instead of raising ``KeyError``/``TypeError``.
    """
    import copy

    from superset.commands.dashboard.importers.v1.utils import update_id_refs

    config = {
        "position": {"CHART-BAD": copy.deepcopy(node)},
        "metadata": {"timed_refresh_immune_slices": [7, 8]},
    }
    fixed = update_id_refs(config, {"u": 99}, {})

    assert fixed["metadata"]["timed_refresh_immune_slices"] == []
    if node["meta"]["uuid"] == "u":
        # the node itself still resolves by UUID
        assert fixed["position"]["CHART-BAD"]["meta"]["chartId"] == 99


@pytest.mark.parametrize(
    "chart_id",
    [
        pytest.param(None, id="none"),
        pytest.param(True, id="bool"),
        pytest.param(1.5, id="non-integral-float"),
        pytest.param([], id="unhashable"),
    ],
)
def test_update_id_refs_keeps_uuid_scope_refs_for_unusable_chart_id(
    chart_id: Any,
) -> None:
    """
    A chart whose ``chartId`` can't key the old => new ID map still resolves
    through UUID-keyed references (``chartsInScope``, ``scope.excluded`` and
    UUID-keyed ``chart_configuration``).
    """
    from superset.commands.dashboard.importers.v1.utils import update_id_refs

    config = {
        "position": {
            "CHART-1": {"type": "CHART", "meta": {"uuid": "u", "chartId": chart_id}},
        },
        "metadata": {
            "native_filter_configuration": [{"chartsInScope": ["u"], "targets": []}],
            "global_chart_configuration": {
                "scope": {"rootPath": ["ROOT_ID"], "excluded": ["u"]},
            },
            "chart_configuration": {"u": {"id": "u", "crossFilters": {}}},
        },
    }
    fixed = update_id_refs(config, {"u": 99}, {})

    metadata = fixed["metadata"]
    assert metadata["native_filter_configuration"][0]["chartsInScope"] == [99]
    assert metadata["global_chart_configuration"]["scope"]["excluded"] == [99]
    assert metadata["chart_configuration"] == {"99": {"id": 99, "crossFilters": {}}}
    assert fixed["position"]["CHART-1"]["meta"]["chartId"] == 99


def test_update_id_refs_keeps_uuid_scope_refs_for_missing_chart_id() -> None:
    """
    A chart node with no ``chartId`` at all still resolves through UUID-keyed
    scope references.
    """
    from superset.commands.dashboard.importers.v1.utils import update_id_refs

    config = {
        "position": {"CHART-1": {"type": "CHART", "meta": {"uuid": "u"}}},
        "metadata": {
            "native_filter_configuration": [{"chartsInScope": ["u"], "targets": []}],
        },
    }
    fixed = update_id_refs(config, {"u": 99}, {})

    native_filter = fixed["metadata"]["native_filter_configuration"][0]
    assert native_filter["chartsInScope"] == [99]


def test_update_id_refs_native_filter_scope_excluded_resolves_uuid() -> None:
    """
    ``scope.excluded`` on a native filter resolves UUID references (and a chart
    node with no ``chartId``) like ``chartsInScope`` does.
    """
    from superset.commands.dashboard.importers.v1.utils import update_id_refs

    config = {
        "position": {"CHART-1": {"type": "CHART", "meta": {"uuid": "u"}}},
        "metadata": {
            "native_filter_configuration": [
                {"scope": {"rootPath": ["ROOT_ID"], "excluded": ["u"]}, "targets": []}
            ],
        },
    }
    fixed = update_id_refs(config, {"u": 99}, {})

    native_filter = fixed["metadata"]["native_filter_configuration"][0]
    assert native_filter["scope"]["excluded"] == [99]


@pytest.mark.parametrize(
    "chart_id, excluded",
    [
        (101, [101.0]),
        (101.0, [101]),
        (101.0, [101.0]),
        ("101", ["101"]),
    ],
)
def test_update_id_refs_native_filter_scope_excluded_keeps_non_int_ids(
    chart_id: Any, excluded: list[Any]
) -> None:
    """
    ``scope.excluded`` on a native filter keeps an ID stored as an integral
    float or as a string when it matches the position ``chartId``, since both
    are valid keys of the old => new ID map.
    """
    from superset.commands.dashboard.importers.v1.utils import update_id_refs

    config = {
        "position": {
            "CHART-1": {"type": "CHART", "meta": {"uuid": "u", "chartId": chart_id}}
        },
        "metadata": {
            "native_filter_configuration": [
                {
                    "scope": {"rootPath": ["ROOT_ID"], "excluded": excluded},
                    "targets": [],
                }
            ],
        },
    }
    fixed = update_id_refs(config, {"u": 99}, {})

    native_filter = fixed["metadata"]["native_filter_configuration"][0]
    assert native_filter["scope"]["excluded"] == [99]


def test_update_id_refs_native_filter_scope_excluded_drops_malformed_ids() -> None:
    """
    Unhashable, unknown and otherwise malformed ``scope.excluded`` entries are
    dropped rather than failing the import, and the valid ones are kept.
    """
    from superset.commands.dashboard.importers.v1.utils import update_id_refs

    config = {
        "position": {
            "CHART-1": {"type": "CHART", "meta": {"uuid": "u", "chartId": 101}}
        },
        "metadata": {
            "native_filter_configuration": [
                {
                    "scope": {
                        "rootPath": ["ROOT_ID"],
                        "excluded": [
                            [101],
                            {"id": 101},
                            None,
                            "101",
                            "not-a-chart",
                            101.5,
                            float("nan"),
                            999,
                            101,
                        ],
                    },
                    "targets": [],
                }
            ],
        },
    }
    fixed = update_id_refs(config, {"u": 99}, {})

    native_filter = fixed["metadata"]["native_filter_configuration"][0]
    assert native_filter["scope"]["excluded"] == [99]


def test_remap_chart_ids_drops_booleans() -> None:
    """
    ``True`` and ``False`` hash and compare equal to ``1`` and ``0``, so a
    boolean in a list of chart IDs must be dropped rather than read as chart 1
    or chart 0.
    """
    from superset.commands.dashboard.importers.v1.utils import (
        _remap_chart_ids,
        update_id_refs,
    )

    assert _remap_chart_ids([True, False], {0: 10, 1: 11}) == []
    assert _remap_chart_ids([True, 1, False, 0], {0: 10, 1: 11}) == [11, 10]

    config = {
        "position": {"CHART-1": {"type": "CHART", "meta": {"uuid": "u", "chartId": 1}}},
        "metadata": {
            "native_filter_configuration": [
                {
                    "scope": {"rootPath": ["ROOT_ID"], "excluded": [True, False]},
                    "chartsInScope": [True, 1],
                    "targets": [],
                }
            ],
        },
    }
    fixed = update_id_refs(config, {"u": 99}, {})

    native_filter = fixed["metadata"]["native_filter_configuration"][0]
    assert native_filter["scope"]["excluded"] == []
    assert native_filter["chartsInScope"] == [99]


def test_update_id_refs_logs_malformed_chart_nodes_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    A ``CHART`` node skipped for a malformed ``meta`` or ``uuid`` is logged once
    per import with its position key. A node with no ``uuid`` or a ``None``
    one is a shape Superset writes itself, so it is skipped without a log line.
    """
    from superset.commands.dashboard.importers.v1.utils import update_id_refs

    config = {
        "position": {
            "CHART-OK": {"type": "CHART", "meta": {"uuid": "u", "chartId": 1}},
            "CHART-NULL-META": {"type": "CHART", "meta": None},
            "CHART-DICT-UUID": {"type": "CHART", "meta": {"uuid": {"a": 1}}},
            "CHART-NO-UUID": {"type": "CHART", "meta": {"chartId": 2}},
            "CHART-NULL-UUID": {"type": "CHART", "meta": {"uuid": None}},
            "ROW-1": {"type": "ROW", "meta": {}},
        },
        "metadata": {},
    }
    with caplog.at_level("WARNING"):
        update_id_refs(config, {"u": 99}, {})

    assert caplog.text.count("CHART-NULL-META") == 1
    assert caplog.text.count("CHART-DICT-UUID") == 1
    assert "CHART-OK" not in caplog.text
    assert "CHART-NO-UUID" not in caplog.text
    assert "CHART-NULL-UUID" not in caplog.text
    assert "ROW-1" not in caplog.text


def test_find_chart_uuids_does_not_log(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    ``find_chart_uuids`` also backs the dashboard export, where nothing is
    skipped, so it stays quiet about the nodes it passes over.
    """
    from superset.commands.dashboard.importers.v1.utils import find_chart_uuids

    position = {
        "CHART-OK": {"type": "CHART", "meta": {"uuid": "u", "chartId": 1}},
        "CHART-NULL-META": {"type": "CHART", "meta": None},
        "CHART-DICT-UUID": {"type": "CHART", "meta": {"uuid": {"a": 1}}},
        "CHART-NULL-UUID": {"type": "CHART", "meta": {"uuid": None}},
    }
    with caplog.at_level("WARNING"):
        assert find_chart_uuids(position) == {"u"}

    assert caplog.text == ""


def _two_chart_position() -> dict[str, Any]:
    return {
        f"CHART{index}": {
            "id": f"CHART{index}",
            "meta": {"chartId": 100 + index, "uuid": f"uuid{index}"},
            "type": "CHART",
        }
        for index in (1, 2)
    }


@pytest.mark.parametrize(
    "config_key", ["native_filter_configuration", "chart_customization_config"]
)
def test_update_id_refs_remaps_selected_layers(config_key: str) -> None:
    """
    ``scope.selectedLayers`` embeds chart IDs in ``chart-<id>-layer-<index>``
    keys. Left unmapped they match no chart in the destination environment, and
    the filter silently widens from one deck.gl layer to the whole chart.
    """
    from superset.commands.dashboard.importers.v1.utils import update_id_refs

    config: dict[str, Any] = {
        "position": _two_chart_position(),
        "metadata": {
            config_key: [
                {
                    "id": "ITEM-1",
                    "scope": {
                        "rootPath": ["ROOT_ID"],
                        "excluded": [102],
                        "selectedLayers": [
                            "chart-101-layer-0",
                            "chart-101-layer-2",
                            # not in the bundle
                            "chart-103-layer-0",
                        ],
                    },
                }
            ],
        },
    }

    fixed = update_id_refs(config, {"uuid1": 1, "uuid2": 2}, {})

    scope = fixed["metadata"][config_key][0]["scope"]
    assert scope["selectedLayers"] == ["chart-1-layer-0", "chart-1-layer-2"]


def test_update_id_refs_remaps_cross_filter_selected_layers() -> None:
    """Cross-filter scopes are edited in the same tree, so they hold layers too."""
    from superset.commands.dashboard.importers.v1.utils import update_id_refs

    def scope() -> dict[str, Any]:
        return {"rootPath": ["ROOT_ID"], "selectedLayers": ["chart-101-layer-1"]}

    config: dict[str, Any] = {
        "position": _two_chart_position(),
        "metadata": {
            "global_chart_configuration": {"scope": scope()},
            "chart_configuration": {
                "102": {"id": 102, "crossFilters": {"scope": scope()}}
            },
        },
    }

    metadata = update_id_refs(config, {"uuid1": 1, "uuid2": 2}, {})["metadata"]

    expected = {"rootPath": ["ROOT_ID"], "selectedLayers": ["chart-1-layer-1"]}
    assert metadata["global_chart_configuration"]["scope"] == expected
    assert metadata["chart_configuration"]["2"]["crossFilters"]["scope"] == expected


@pytest.mark.parametrize(
    "native_filters",
    [
        pytest.param(None, id="null-filter-list"),
        pytest.param([{"id": "NATIVE_FILTER-1", "targets": None}], id="null-targets"),
    ],
)
def test_find_native_filter_datasets_accepts_null_native_filters(
    native_filters: list[dict[str, Any]] | None,
) -> None:
    """
    A bundle can carry a null filter list or null filter targets, and the
    datasets of its display controls must still be found.
    """
    from superset.commands.dashboard.importers.v1.utils import (
        find_native_filter_datasets,
    )

    metadata: dict[str, Any] = {
        "native_filter_configuration": native_filters,
        "chart_customization_config": [
            {"targets": [{"datasetUuid": "uuid-display-1"}]},
        ],
    }

    assert find_native_filter_datasets(metadata) == {"uuid-display-1"}
