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
"""Server-side reading of a chart's Matrixify (subplot grid) configuration."""

from typing import Any

MATRIXIFY_AXES = ("rows", "columns")


def get_matrixify_dimension_columns(params: dict[str, Any]) -> set[str]:
    """
    Return the dataset columns a chart's Matrixify axes are split on.

    Only axes in ``dimensions`` mode name a column; metrics-mode and disabled
    axes contribute nothing, and nothing is returned when Matrixify is off.
    """
    if params.get("matrixify_enable") is not True:
        return set()
    columns: set[str] = set()
    for axis in MATRIXIFY_AXES:
        if params.get(f"matrixify_mode_{axis}") != "dimensions":
            continue
        dimension = params.get(f"matrixify_dimension_{axis}")
        if isinstance(dimension, dict) and isinstance(
            column := dimension.get("dimension"), str
        ):
            columns.add(column)
    return columns
