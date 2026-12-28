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

"""Collapse a server-paginated chart's page queries into one full-limit query."""

from __future__ import annotations

from typing import Any

# The options a ``contribution`` rule carries only as one page of a window.
_WINDOW_OPTIONS = frozenset({"window_row_limit", "window_metrics"})


def _without_window_row_limit(post_processing: Any) -> Any:
    """Drop the paged row-limit window a saved ``contribution`` rule declares."""
    if not isinstance(post_processing, list):
        return post_processing
    rules: list[Any] = []
    for rule in post_processing:
        options = rule.get("options") if isinstance(rule, dict) else None
        if (
            isinstance(options, dict)
            and rule.get("operation") == "contribution"
            and not _WINDOW_OPTIONS.isdisjoint(options)
        ):
            rule = {
                **rule,
                "options": {
                    key: value
                    for key, value in options.items()
                    if key not in _WINDOW_OPTIONS
                },
            }
        rules.append(rule)
    return rules


def _unpaged_data_query(query: dict[str, Any], row_limit: int | str) -> dict[str, Any]:
    """Rewrite a paged chart's page query to hold its whole result."""
    unpaged = {**query, "row_limit": row_limit, "row_offset": 0}
    if unpaged.get("post_processing"):
        # A single query holds every row: its percentages divide by its own
        # rows, as they did before paged charts declared a window.
        unpaged["post_processing"] = _without_window_row_limit(
            unpaged["post_processing"]
        )
    return unpaged


def unpage_queries(queries: list[Any], row_limit: int | str) -> list[Any]:
    """
    Replace a paged chart's page queries with one full-limit data query.

    Page-only queries (row count, window totals) are dropped; the first data
    query is rewritten to return up to ``row_limit`` rows from offset zero.
    """
    unpaged: list[Any] = []
    data_query_updated = False
    for query in queries:
        if isinstance(query, dict) and (
            query.get("is_rowcount") or query.get("is_window_totals")
        ):
            continue
        if isinstance(query, dict) and not data_query_updated:
            query = _unpaged_data_query(query, row_limit)
            data_query_updated = True
        unpaged.append(query)
    return unpaged
