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
"""Provider signals for query validation and result guarantees."""

from __future__ import annotations

import logging
from enum import Enum
from typing import get_args, Literal, TypeAlias

SemanticResultCompletenessReason: TypeAlias = Literal["incomplete", "unverified"]

logger: logging.Logger = logging.getLogger(__name__)


class SemanticResultCompletenessError(Exception):
    """
    Raise from ``get_table``, ``get_values`` or ``get_row_count`` when a result is
    incomplete (``"incomplete"``) or its completeness cannot be verified
    (``"unverified"``).

    The host converts this error into its own client-facing error with fixed,
    translated guidance, so do not put upstream diagnostic text in it. Never return
    a partial result or retry a failed filtered request without its filter instead
    of raising.
    """

    def __init__(self, reason: SemanticResultCompletenessReason) -> None:
        if reason not in get_args(SemanticResultCompletenessReason):
            raise ValueError("Unknown completeness reason")
        super().__init__(reason)
        self.reason: SemanticResultCompletenessReason = reason


class SemanticQueryErrorCode(str, Enum):
    """Finite validation categories; presentation belongs to the consuming host."""

    UNSUPPORTED_QUERY = "UNSUPPORTED_QUERY"
    UNSUPPORTED_OFFSET = "UNSUPPORTED_OFFSET"
    UNSUPPORTED_GROUP_OTHERS_METRIC = "UNSUPPORTED_GROUP_OTHERS_METRIC"
    INVALID_FILTER = "INVALID_FILTER"
    INVALID_QUERY = "INVALID_QUERY"
    # The selection mixes metrics, dimensions or filters the semantic model does
    # not relate, so the provider cannot combine them in one query.
    UNRELATED_FIELDS = "UNRELATED_FIELDS"
    TIME_RANGE_REQUIRED = "TIME_RANGE_REQUIRED"
    TIME_DIMENSION_REQUIRED = "TIME_DIMENSION_REQUIRED"
    # A time range bound falls inside a period the metrics can only answer
    # whole (for example mid-month on a month-grain metric).
    UNALIGNED_TIME_RANGE = "UNALIGNED_TIME_RANGE"
    # The query needs result rows past the provider's retrieval limit: an offset
    # beyond the last row it can return, or result rows that extend past it (not
    # merely a large requested row limit). A smaller window or narrower query
    # fixes it.
    RESULT_LIMIT_EXCEEDED = "RESULT_LIMIT_EXCEEDED"


class SemanticQueryRejectedError(Exception):
    """Reject query input without exporting provider diagnostics to consumers."""

    def __init__(
        self, code: SemanticQueryErrorCode | str = SemanticQueryErrorCode.INVALID_QUERY
    ) -> None:
        self.code: SemanticQueryErrorCode
        try:
            self.code = SemanticQueryErrorCode(code)
        except ValueError:
            logger.warning(
                "Unknown semantic query error code %.64r; using INVALID_QUERY", code
            )
            self.code = SemanticQueryErrorCode.INVALID_QUERY
        super().__init__(self.code.value)

    def __str__(self) -> str:
        """Return a stable explanation without arbitrary provider text."""
        return "Semantic query rejected."


class SemanticBackendError(Exception):
    """Signal execution or invalid-result failure without provider diagnostics.

    Use query rejection for invalid input, completeness for uncertain coverage,
    and let ProviderRequestError retain its safe transport detail. Translate
    backend failures with ``raise SemanticBackendError() from None``.
    """

    def __init__(self) -> None:
        super().__init__()

    def __str__(self) -> str:
        """Return fixed text independent of provider diagnostics."""
        return "Semantic provider execution failed."


class SemanticViewConfigurationError(ValueError):
    """Signal a saved view format that requires explicit field re-selection.

    This is a finite recovery signal, not a wrapper for provider diagnostics.
    Hosts must supply their own fixed, localized message. Subclasses must keep
    the no-argument constructor and must not set ``args``, so the error still
    survives pickling and copying.
    """

    def __init__(self) -> None:
        # No constructor arguments in ``args``, so pickling and copying rebuild it.
        super().__init__()

    def __str__(self) -> str:
        """Return the fixed recovery text."""
        return (
            "This semantic view configuration version is no longer supported. "
            "Ask the semantic view's owner to open it, click Re-select fields "
            "and save."
        )
