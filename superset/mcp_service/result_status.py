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
"""Shared returned-error semantics for MCP caching and result contracts."""

from typing import Any

# A query that ran and matched no rows is an empty result, not a failure.
NO_ROWS_ERROR_TYPES = frozenset({"NoData", "NoDataError"})


def is_no_rows_error(error_type: Any) -> bool:
    """Recognize no-row error types without requiring custom values to be hashable."""
    return isinstance(error_type, str) and error_type in NO_ROWS_ERROR_TYPES


def is_failed_payload(payload: Any) -> bool:
    """Recognize a returned failure without treating no rows or warnings as errors."""
    if not isinstance(payload, dict) or is_no_rows_error(payload.get("error_type")):
        return False
    return (
        bool(payload.get("error_type"))
        or bool(payload.get("error"))
        or payload.get("success") is False
        or payload.get("permission_denied") is True
    )


def all_results_failed(results: Any) -> bool:
    """Require every child to fail; an empty query is a valid child outcome."""
    return (
        isinstance(results, list)
        and bool(results)
        and all(is_failed_payload(result) for result in results)
    )


def no_usable_results(results: Any) -> bool:
    """True when a child failed and the rest have no rows, so a retry may help."""
    return (
        isinstance(results, list)
        and any(is_failed_payload(result) for result in results)
        and all(
            is_failed_payload(result)
            or (
                isinstance(result, dict)
                and (
                    is_no_rows_error(result.get("error_type"))
                    or result.get("row_count") == 0
                )
            )
            for result in results
        )
    )
