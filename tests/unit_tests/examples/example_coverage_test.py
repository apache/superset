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
"""Keep the example charts wired together and covering their viz types.

The example YAML is only checked when ``load_examples`` imports it, so a
dashboard that points at a missing chart, or a chart that points at a missing
dataset, goes unnoticed until someone loads the examples by hand. These tests
catch that in unit tests, and also pin the viz types that have to keep an
example chart on an example dashboard.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pyarrow.parquet as pq
import pytest
import yaml

EXAMPLES_ROOT = Path(__file__).resolve().parents[3] / "superset" / "examples"

# Viz types whose only example chart lives on the Misc Charts dashboard (or the
# deck.gl demo dataset, for GeoJSON). Removing that chart would leave the viz
# type with nothing that shows it still renders, so keep each one covered.
VIZ_TYPES_REQUIRING_EXAMPLES = frozenset(
    {
        "bullet",
        "cal_heatmap",
        "deck_contour",
        "deck_geojson",
        "deck_heatmap",
        "echarts_timeseries",
        "echarts_timeseries_smooth",
        "echarts_timeseries_step",
        "handlebars",
        "paired_ttest",
        "partition",
        "point_cluster_map",
        "rose",
        "time_pivot",
        "time_table",
    }
)


def _load(path: Path) -> dict[str, Any]:
    loaded = yaml.safe_load(path.read_text())
    assert isinstance(loaded, dict), f"{path} is not a YAML mapping"
    return loaded


def _charts() -> dict[str, dict[str, Any]]:
    return {
        str(config["uuid"]): {**config, "_path": path}
        for path in sorted(EXAMPLES_ROOT.glob("*/charts/*.yaml"))
        if (config := _load(path))
    }


def _dataset_uuids() -> set[str]:
    paths = [
        *EXAMPLES_ROOT.glob("*/dataset.yaml"),
        *EXAMPLES_ROOT.glob("*/datasets/*.yaml"),
    ]
    return {str(_load(path)["uuid"]) for path in paths}


def _dashboard_chart_uuids() -> dict[Path, set[str]]:
    result: dict[Path, set[str]] = {}
    for path in sorted(EXAMPLES_ROOT.glob("*/dashboard.yaml")):
        position = _load(path).get("position") or {}
        result[path] = {
            str(node["meta"]["uuid"])
            for node in position.values()
            if isinstance(node, dict) and node.get("type") == "CHART"
        }
    return result


def test_dashboard_charts_exist() -> None:
    charts = _charts()
    missing = [
        f"{path.relative_to(EXAMPLES_ROOT)}: {uuid}"
        for path, uuids in _dashboard_chart_uuids().items()
        for uuid in sorted(uuids - charts.keys())
    ]
    assert not missing, "Dashboards reference charts with no YAML:\n" + "\n".join(
        missing
    )


def test_chart_datasets_exist() -> None:
    datasets = _dataset_uuids()
    missing = [
        f"{config['_path'].relative_to(EXAMPLES_ROOT)}: {config['dataset_uuid']}"
        for config in _charts().values()
        if str(config["dataset_uuid"]) not in datasets
    ]
    assert not missing, "Charts reference datasets with no YAML:\n" + "\n".join(missing)


@pytest.mark.parametrize("viz_type", sorted(VIZ_TYPES_REQUIRING_EXAMPLES))
def test_viz_type_has_example_on_a_dashboard(viz_type: str) -> None:
    on_dashboards = set().union(*_dashboard_chart_uuids().values())
    examples = [
        config["slice_name"]
        for uuid, config in _charts().items()
        if config.get("viz_type") == viz_type and uuid in on_dashboards
    ]
    assert examples, f"No example dashboard has a {viz_type} chart"


def _dataset(table_name: str) -> dict[str, Any]:
    matches = [
        {**config, "_path": path}
        for path in EXAMPLES_ROOT.glob("*/datasets/*.yaml")
        if (config := _load(path))["table_name"] == table_name
    ]
    assert len(matches) == 1, f"Expected one example dataset named {table_name}"
    return matches[0]


def _data_file_columns(dataset: dict[str, Any]) -> set[str]:
    data_file = dataset["_path"].parents[1] / "data" / dataset["data_file"]
    return set(pq.read_schema(data_file).names)


def test_geojson_chart_reads_a_column_its_table_is_loaded_with() -> None:
    chart = next(c for c in _charts().values() if c["viz_type"] == "deck_geojson")
    dataset = _dataset("sf_population_geojson")
    column = chart["params"]["geojson"]

    assert str(chart["dataset_uuid"]) == str(dataset["uuid"])
    assert column in {col["column_name"] for col in dataset["columns"]}
    assert column in _data_file_columns(dataset)


def test_sf_population_polygons_keeps_its_columns() -> None:
    """A table that already exists is not reloaded, so it can't gain columns.

    ``load_examples`` skips the data load for an existing table unless it is
    forced, while the dataset metadata and charts are always updated. A column
    added to this dataset would be missing from the table wherever the examples
    were loaded before, so new columns belong in a dataset of their own.
    """
    dataset = _dataset("sf_population_polygons")
    expected = {"zipcode", "population", "area", "contour"}

    assert {col["column_name"] for col in dataset["columns"]} == expected
    assert _data_file_columns(dataset) == expected
