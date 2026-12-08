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
"""Filter values an export receives, checked and scoped per widget.

The shape rule here is the server half of `runtimeFilters` in the canvas page,
pinned to it by a shared case file.
"""

from typing import Any


def shape_runtime_filter(value: Any) -> dict[str, Any] | None:
    """Return the filter in its sent form, or None when it narrows nothing.

    A `values` list decides the select form, even when empty; otherwise a
    non-empty `timeRange` string decides the time range form.
    """
    if not isinstance(value, dict):
        return None
    dataset_id = value.get("datasetId")
    column = value.get("column")
    # `type(...) is int` rejects bool, as the page's Number.isInteger does.
    if type(dataset_id) is not int or dataset_id <= 0:
        return None
    if not isinstance(column, str) or not column:
        return None
    values = value.get("values")
    if isinstance(values, list):
        if not values:
            return None
        return {"datasetId": dataset_id, "column": column, "values": values}
    time_range = value.get("timeRange")
    if isinstance(time_range, str) and time_range:
        return {"datasetId": dataset_id, "column": column, "timeRange": time_range}
    return None
