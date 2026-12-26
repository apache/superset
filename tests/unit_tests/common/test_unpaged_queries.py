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

from superset.common.unpaged_queries import unpage_queries


def test_unpage_queries_keeps_one_full_limit_data_query() -> None:
    queries = [
        {"row_limit": 10, "row_offset": 20, "post_processing": []},
        {"is_rowcount": True},
        {"is_window_totals": True},
        {"row_limit": 5, "row_offset": 5},
    ]

    result = unpage_queries(queries, 500)

    assert result[0]["row_limit"] == 500
    assert result[0]["row_offset"] == 0
    assert result[1] == {"row_limit": 5, "row_offset": 5}
    assert len(result) == 2


def test_unpage_queries_drops_window_row_limit_and_passes_non_dicts() -> None:
    queries = [
        "opaque",
        {
            "post_processing": [
                {"operation": "contribution", "options": {"window_row_limit": 10}}
            ]
        },
    ]

    result = unpage_queries(queries, 0)

    assert result[0] == "opaque"
    assert result[1]["post_processing"] == [
        {"operation": "contribution", "options": {}}
    ]


def test_unpage_queries_drops_the_window_metrics() -> None:
    """A single query holds every row, so the window a page's rule was given
    (its row limit and its metrics) no longer applies."""
    rule = {
        "operation": "contribution",
        "options": {
            "columns": ["m"],
            "window_row_limit": 10,
            "window_metrics": ["m"],
        },
    }

    result = unpage_queries([{"post_processing": [rule]}], 0)

    assert result[0]["post_processing"] == [
        {"operation": "contribution", "options": {"columns": ["m"]}}
    ]
