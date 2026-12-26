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

from typing import Any

import pytest
from pytest_mock import MockerFixture

from superset.commands.chart.importers.v1.utils import (
    get_dependency_chart_uuids,
    migrate_chart,
)
from superset.extensions import feature_flag_manager
from superset.utils import json
from superset.utils.dict_import_export import SELECTED_CHARTS_FILE_NAME


def test_migrate_chart_area() -> None:
    """
    Test the ``migrate_chart`` command when importing an area chart.

    This is currently a no-op since the migration is not complete.
    """
    chart_config = {
        "slice_name": "Birth names by state",
        "description": None,
        "certified_by": None,
        "certification_details": None,
        "viz_type": "echarts_area",
        "query_context": None,
        "params": json.dumps(
            {
                "adhoc_filters": [
                    {
                        "clause": "WHERE",
                        "subject": "ds",
                        "operator": "TEMPORAL_RANGE",
                        "comparator": "No filter",
                        "expressionType": "SIMPLE",
                    }
                ],
                "annotation_layers": [],
                "x_axis_title_margin": "auto",
                "color_scheme": "supersetColors",
                "comparison_type": "values",
                "dashboards": [],
                "datasource": "21__table",
                "extra_form_data": {},
                "granularity_sqla": "ds",
                "groupby": ["state"],
                "line_interpolation": "linear",
                "metrics": ["count"],
                "order_desc": True,
                "rich_tooltip": True,
                "rolling_type": "None",
                "row_limit": 10000,
                "show_brush": "auto",
                "show_legend": True,
                "stacked_style": "stack",
                "time_grain_sqla": "P1D",
                "time_range": "No filter",
                "viz_type": "area",
                "x_axis_format": "smart_date",
                "x_ticks_layout": "auto",
                "y_axis_bounds": [None, None],
                "y_axis_format": "SMART_NUMBER",
            }
        ),
        "cache_timeout": None,
        "uuid": "ffd15af2-2188-425c-b6b4-df28aac45872",
        "version": "1.0.0",
        "dataset_uuid": "a18b9cb0-b8d3-42ed-bd33-0f0fadbf0f6d",
    }

    new_config = migrate_chart(chart_config)
    assert new_config == chart_config


def test_migrate_pivot_table() -> None:
    """
    Test the ``migrate_chart`` command when importing an old pivot table.
    """
    chart_config = {
        "slice_name": "Pivot Table",
        "description": None,
        "certified_by": None,
        "certification_details": None,
        "viz_type": "pivot_table",
        "params": json.dumps(
            {
                "columns": ["state"],
                "compare_lag": "10",
                "compare_suffix": "o10Y",
                "granularity_sqla": "ds",
                "groupby": ["name"],
                "limit": "25",
                "markup_type": "markdown",
                "metrics": [
                    {
                        "aggregate": "SUM",
                        "column": {
                            "column_name": "num",
                            "type": "BIGINT",
                        },
                        "expressionType": "SIMPLE",
                        "label": "Births",
                        "optionName": "metric_11",
                    },
                ],
                "row_limit": 50000,
                "since": "100 years ago",
                "time_range": "No filter",
                "time_range_endpoints": ["inclusive", "exclusive"],
                "until": "now",
                "viz_type": "pivot_table",
            },
        ),
        "cache_timeout": None,
        "uuid": "ffd15af2-2188-425c-b6b4-df28aac45872",
        "version": "1.0.0",
        "dataset_uuid": "a18b9cb0-b8d3-42ed-bd33-0f0fadbf0f6d",
    }

    new_config = migrate_chart(chart_config)
    assert new_config == {
        "slice_name": "Pivot Table",
        "description": None,
        "certified_by": None,
        "certification_details": None,
        "viz_type": "pivot_table_v2",
        "params": json.dumps(
            {
                "groupbyColumns": ["state"],
                "compare_lag": "10",
                "compare_suffix": "o10Y",
                "groupbyRows": ["name"],
                "limit": "25",
                "markup_type": "markdown",
                "metrics": [
                    {
                        "aggregate": "SUM",
                        "column": {"column_name": "num", "type": "BIGINT"},
                        "expressionType": "SIMPLE",
                        "label": "Births",
                        "optionName": "metric_11",
                    }
                ],
                "series_limit": 50000,
                "since": "100 years ago",
                "time_range_endpoints": ["inclusive", "exclusive"],
                "until": "now",
                "viz_type": "pivot_table_v2",
                "rowOrder": "value_z_to_a",
                "adhoc_filters": [
                    {
                        "clause": "WHERE",
                        "subject": "ds",
                        "operator": "TEMPORAL_RANGE",
                        "comparator": "No filter",
                        "expressionType": "SIMPLE",
                    }
                ],
            }
        ),
        "cache_timeout": None,
        "uuid": "ffd15af2-2188-425c-b6b4-df28aac45872",
        "version": "1.0.0",
        "dataset_uuid": "a18b9cb0-b8d3-42ed-bd33-0f0fadbf0f6d",
    }


def test_migrate_chart_query_context_form_data_is_dict() -> None:
    """
    Test that form_data in query_context remains a dict after migration.
    """
    chart_config = {
        "slice_name": "Pivot Table with Query Context",
        "description": None,
        "certified_by": None,
        "certification_details": None,
        "viz_type": "pivot_table",
        "params": json.dumps(
            {
                "columns": ["state"],
                "groupby": ["name"],
                "metrics": ["count"],
                "viz_type": "pivot_table",
            }
        ),
        "query_context": json.dumps(
            {
                "form_data": {
                    "slice_id": 123,
                    "viz_type": "pivot_table",
                    "columns": ["state"],
                },
                "queries": [{"columns": ["state"]}],
            }
        ),
        "cache_timeout": None,
        "uuid": "a18b9cb0-b8d3-42ed-bd33-0f0fadbf0f6d",
        "version": "1.0.0",
        "dataset_uuid": "ffd15af2-2188-425c-b6b4-df28aac45872",
    }

    new_config = migrate_chart(chart_config)
    query_context = json.loads(new_config["query_context"])

    assert query_context["form_data"]["viz_type"] == "pivot_table_v2"
    assert isinstance(query_context["form_data"], dict)


def _table_chart_config() -> dict[str, Any]:
    return {
        "slice_name": "Games",
        "description": None,
        "certified_by": None,
        "certification_details": None,
        "viz_type": "table",
        "query_context": None,
        "params": json.dumps(
            {
                "datasource": "1__table",
                "viz_type": "table",
                "query_mode": "aggregate",
                "groupby": ["name"],
                "metrics": ["count"],
                "row_limit": 1000,
            }
        ),
        "cache_timeout": None,
        "uuid": "2a5e562b-ab37-1b9b-1de3-1be4335c8e83",
        "version": "1.0.0",
        "dataset_uuid": "a18b9cb0-b8d3-42ed-bd33-0f0fadbf0f6d",
    }


@pytest.mark.parametrize("flag_enabled", [True, False])
def test_migrate_chart_table_keeps_viz_type_on_import(
    mocker: MockerFixture, flag_enabled: bool
) -> None:
    """
    Importing a ``table`` chart -- a chart or dashboard bundle, or
    ``load_examples`` -- leaves it a ``table`` chart whether or not
    ``AG_GRID_TABLE_ENABLED`` is on. Moving to Table V2 (``ag-grid-table``)
    is opt-in through the ``migrate-viz`` CLI.
    """
    mocker.patch.object(
        feature_flag_manager,
        "is_feature_enabled",
        side_effect=lambda flag: flag_enabled,
    )
    chart_config = _table_chart_config()

    new_config = migrate_chart(chart_config)

    assert new_config == chart_config


def test_migrate_chart_still_migrates_other_viz_types_on_import() -> None:
    """Migrators that don't opt out of the import path still apply there."""
    chart_config = _table_chart_config()
    chart_config["viz_type"] = "pivot_table"
    chart_config["params"] = json.dumps(
        {
            "datasource": "1__table",
            "viz_type": "pivot_table",
            "groupby": ["name"],
            "columns": ["state"],
            "metrics": ["count"],
        }
    )

    new_config = migrate_chart(chart_config)

    assert new_config["viz_type"] == "pivot_table_v2"


def test_get_dependency_chart_uuids_uses_selection_file() -> None:
    """Charts missing from the selection file are dependencies."""
    configs: list[dict[str, Any]] = [{"uuid": "a"}, {"uuid": "b"}, {"uuid": "c"}]
    contents: dict[str, str] = {SELECTED_CHARTS_FILE_NAME: "chart_uuids:\n- a\n"}
    assert get_dependency_chart_uuids(contents, configs) == {"b", "c"}


def test_get_dependency_chart_uuids_without_selection_file() -> None:
    """Without a selection file every bundled chart counts as selected."""
    configs: list[dict[str, Any]] = [{"uuid": "a"}, {"uuid": "b"}]
    assert get_dependency_chart_uuids({}, configs) == set()


def test_get_dependency_chart_uuids_ignores_malformed_selection_file() -> None:
    """A malformed selection file is ignored rather than failing the import."""
    configs: list[dict[str, Any]] = [{"uuid": "a"}, {"uuid": "b"}]
    raw: str
    for raw in ("chart_uuids: a", "- a", "chart_uuids: [a"):
        contents: dict[str, str] = {SELECTED_CHARTS_FILE_NAME: raw}
        assert get_dependency_chart_uuids(contents, configs) == set()
