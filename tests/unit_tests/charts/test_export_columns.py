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

from superset.charts.export_columns import get_columns_excluded_from_export

COLUMN_CONFIG = {
    "status": {"includeInExport": False, "columnWidth": 80},
    "raw_status": {"includeInExport": True, "visible": False},
    "sales": {"visible": False},
}


@pytest.mark.parametrize("viz_type", ["table", "ag-grid-table"])
def test_table_charts_leave_out_columns_with_the_setting_off(viz_type: str) -> None:
    form_data = {"viz_type": viz_type, "column_config": COLUMN_CONFIG}

    assert get_columns_excluded_from_export(form_data) == {"status"}


@pytest.mark.parametrize(
    "form_data",
    [
        {"viz_type": "radar", "column_config": COLUMN_CONFIG},
        {
            "viz_type": "ag-grid-table",
            "query_mode": "tree",
            "column_config": COLUMN_CONFIG,
        },
    ],
    ids=["other chart type", "tree mode"],
)
def test_setting_is_ignored_where_it_is_not_offered(form_data: dict[str, Any]) -> None:
    assert get_columns_excluded_from_export(form_data) == set()


def test_setting_is_ignored_for_metrics_with_a_time_comparison() -> None:
    form_data = {
        "viz_type": "table",
        "metrics": ["sales"],
        "percent_metrics": ["sales"],
        "column_config": {
            name: {"includeInExport": False} for name in ("badge", "sales", "%sales")
        },
    }

    assert get_columns_excluded_from_export(form_data) == {"badge", "sales", "%sales"}
    form_data["time_compare"] = ["1 week ago"]
    assert get_columns_excluded_from_export(form_data) == {"badge"}


@pytest.mark.parametrize(
    "form_data",
    [
        None,
        {},
        {"viz_type": "table"},
        {"viz_type": "table", "column_config": None},
        {"viz_type": "table", "column_config": ["status"]},
        {"viz_type": "table", "column_config": {"status": None}},
        {"viz_type": "table", "column_config": {"status": {"includeInExport": None}}},
    ],
)
def test_missing_or_malformed_settings_keep_every_column(
    form_data: dict[str, Any] | None,
) -> None:
    assert get_columns_excluded_from_export(form_data) == set()
