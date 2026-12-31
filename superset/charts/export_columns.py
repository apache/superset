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
from collections.abc import Mapping
from typing import Any

from superset.charts.query_mode import is_tree_query_mode
from superset.utils.core import get_metric_names

# The charts that offer "Include in export" for each column.
EXPORT_SETTING_VIZ_TYPES = frozenset({"table", "ag-grid-table"})


def get_columns_excluded_from_export(form_data: Mapping[str, Any] | None) -> set[str]:
    """
    Return the names of the result columns a chart leaves out of its files.

    The Table charts save "Include in export" in ``column_config``, under the
    column's name in the query result. Other chart types share that key, and a
    chart keeps it when it is switched to one of them or to the Tree query mode.
    The setting is not offered there, so it does not apply either. The same goes
    for a metric with a time comparison, which is listed as its comparison columns.
    """
    if (
        not isinstance(form_data, dict)
        or form_data.get("viz_type") not in EXPORT_SETTING_VIZ_TYPES
        or is_tree_query_mode(form_data)
    ):
        return set()
    column_config = form_data.get("column_config")
    if not isinstance(column_config, dict):
        return set()
    excluded = {
        name
        for name, config in column_config.items()
        if isinstance(config, dict) and config.get("includeInExport") is False
    }
    if form_data.get("time_compare"):
        excluded.difference_update(
            get_metric_names(form_data.get("metrics")),
            (f"%{name}" for name in get_metric_names(form_data.get("percent_metrics"))),
        )
    return excluded
