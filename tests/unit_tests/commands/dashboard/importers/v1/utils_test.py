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

from superset.commands.dashboard.importers.v1.utils import (
    build_uuid_to_id_map,
    find_chart_uuids,
    update_id_refs,
)


def test_build_uuid_to_id_map_skips_chart_missing_chart_id() -> None:
    position = {
        "CHART-1": {
            "type": "CHART",
            "meta": {"uuid": "uuid-1", "chartId": 1},
        },
        "CHART-2": {
            "type": "CHART",
            "meta": {"uuid": "uuid-2"},
        },
        "ROOT": {
            "type": "ROOT",
            "meta": {},
        },
    }

    assert build_uuid_to_id_map(position) == {"uuid-1": 1}


def test_find_chart_uuids_includes_chart_missing_chart_id() -> None:
    """
    A chart node with a uuid but no chartId is still discovered.
    """
    position = {
        "CHART-1": {
            "type": "CHART",
            "meta": {"uuid": "uuid-1", "chartId": 1},
        },
        "CHART-2": {
            "type": "CHART",
            "meta": {"uuid": "uuid-2"},
        },
        "CHART-3": {
            "type": "CHART",
            "meta": {"chartId": 3},
        },
        "ROOT": {
            "type": "ROOT",
            "meta": {},
        },
        "DASHBOARD_VERSION_KEY": "v2",
    }

    assert find_chart_uuids(position) == {"uuid-1", "uuid-2"}


def test_update_id_refs_sets_chart_id_on_chart_missing_chart_id() -> None:
    """
    A chart node with only a uuid gets its chartId from the imported chart.
    """
    config = {
        "position": {
            "CHART-1": {
                "type": "CHART",
                "meta": {"uuid": "uuid-1", "chartId": 1},
            },
            "CHART-2": {
                "type": "CHART",
                "meta": {"uuid": "uuid-2"},
            },
        },
        "metadata": {},
    }
    chart_ids = {"uuid-1": 101, "uuid-2": 102}

    fixed = update_id_refs(config, chart_ids, {})

    assert fixed["position"]["CHART-1"]["meta"]["chartId"] == 101
    assert fixed["position"]["CHART-2"]["meta"]["chartId"] == 102
    assert {chart_ids[uuid] for uuid in find_chart_uuids(fixed["position"])} == {
        101,
        102,
    }


def test_update_id_refs_remaps_native_filter_scope_for_chart_missing_chart_id() -> None:
    """
    A native filter's chartsInScope uuid resolves for a chart node with only a uuid.
    """
    config = {
        "position": {
            "CHART-1": {
                "type": "CHART",
                "meta": {"uuid": "uuid-1"},
            },
        },
        "metadata": {
            "native_filter_configuration": [
                {"targets": [], "chartsInScope": ["uuid-1"]},
            ],
        },
    }

    fixed = update_id_refs(config, {"uuid-1": 101}, {})

    assert fixed["position"]["CHART-1"]["meta"]["chartId"] == 101
    native_filter = fixed["metadata"]["native_filter_configuration"][0]
    assert native_filter["chartsInScope"] == [101]


def test_update_id_refs_remaps_chart_configuration_for_chart_missing_chart_id() -> None:
    """
    A chart_configuration entry keyed by uuid resolves for a chart node with only
    a uuid.
    """
    config = {
        "position": {
            "CHART-1": {
                "type": "CHART",
                "meta": {"uuid": "uuid-1"},
            },
        },
        "metadata": {
            "chart_configuration": {
                "uuid-1": {
                    "id": "uuid-1",
                    "crossFilters": {
                        "scope": "global",
                        "chartsInScope": ["uuid-1"],
                    },
                },
            },
        },
    }

    fixed = update_id_refs(config, {"uuid-1": 101}, {})

    chart_configuration = fixed["metadata"]["chart_configuration"]
    assert list(chart_configuration) == ["101"]
    assert chart_configuration["101"]["id"] == 101
    assert chart_configuration["101"]["crossFilters"]["chartsInScope"] == [101]
