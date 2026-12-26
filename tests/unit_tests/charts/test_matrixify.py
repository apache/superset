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

from superset.charts.matrixify import get_matrixify_dimension_columns


def test_dimension_axes_name_their_columns() -> None:
    params = {
        "matrixify_enable": True,
        "matrixify_mode_rows": "dimensions",
        "matrixify_dimension_rows": {"dimension": "region", "values": ["US"]},
        "matrixify_mode_columns": "dimensions",
        "matrixify_dimension_columns": {"dimension": "year", "values": [2024]},
    }
    assert get_matrixify_dimension_columns(params) == {"region", "year"}


def test_metrics_and_disabled_axes_name_no_column() -> None:
    params = {
        "matrixify_enable": True,
        "matrixify_mode_rows": "metrics",
        "matrixify_dimension_rows": {"dimension": "region", "values": ["US"]},
        "matrixify_mode_columns": "disabled",
        "matrixify_dimension_columns": {"dimension": "year", "values": [2024]},
    }
    assert get_matrixify_dimension_columns(params) == set()


def test_disabled_matrixify_names_no_column() -> None:
    params = {
        "matrixify_enable": False,
        "matrixify_mode_rows": "dimensions",
        "matrixify_dimension_rows": {"dimension": "region", "values": ["US"]},
    }
    assert get_matrixify_dimension_columns(params) == set()


def test_malformed_dimension_is_ignored() -> None:
    params = {
        "matrixify_enable": True,
        "matrixify_mode_rows": "dimensions",
        "matrixify_dimension_rows": "region",
        "matrixify_mode_columns": "dimensions",
        "matrixify_dimension_columns": {"dimension": None},
    }
    assert get_matrixify_dimension_columns(params) == set()
