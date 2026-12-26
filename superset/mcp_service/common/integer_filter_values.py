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

"""Validate filter values for integer ID columns on MCP list tools.

``ColumnOperator.value`` accepts strings, numbers and booleans for every
column, and the DAO passes the value to SQLAlchemy unchanged. On PostgreSQL a
non-numeric string compared with an integer column raises ``DataError``
(``invalid input syntax for type integer``) and a boolean raises
``ProgrammingError``, which reach MCP clients as a generic server error.
Reject those values up front with a typed error the validation middleware can
name, and coerce integer strings so the database compares integers.
"""

from __future__ import annotations

import re
from typing import Any, Collection

from pydantic_core import PydanticCustomError

from superset.daos.base import ColumnOperator, ColumnOperatorEnum

# The error type has a server-owned reason in mcp_service.utils.validation.
FILTER_VALUE_NOT_INTEGER_ID = "filter_value_not_integer_id"

# Null checks ignore the value; LIKE-style operators take a text pattern and
# keep their existing behavior.
_VALUE_FREE_OR_PATTERN_OPERATORS = frozenset(
    {
        ColumnOperatorEnum.is_null,
        ColumnOperatorEnum.is_not_null,
        ColumnOperatorEnum.sw,
        ColumnOperatorEnum.ew,
        ColumnOperatorEnum.ct,
        ColumnOperatorEnum.like,
        ColumnOperatorEnum.ilike,
    }
)

# int() alone would also accept "1_000" and non-ASCII digits.
_INTEGER_STRING = re.compile(r"[+-]?[0-9]+")


def _to_integer_id(item: Any) -> int:
    if isinstance(item, bool):
        pass
    elif isinstance(item, int):
        return item
    elif isinstance(item, float) and item.is_integer():
        return int(item)
    elif isinstance(item, str) and _INTEGER_STRING.fullmatch(item.strip()):
        return int(item.strip())
    raise PydanticCustomError(
        FILTER_VALUE_NOT_INTEGER_ID,
        "Filter value must be an integer ID for this column",
    )


def coerce_integer_id_filter_value(
    column_filter: ColumnOperator, integer_columns: Collection[str]
) -> None:
    """Coerce ``column_filter.value`` to int (or a list of ints) in place when
    the filter targets one of ``integer_columns`` with a comparison operator.

    Raises ``PydanticCustomError`` for any value that is not an integer.
    """
    if (
        column_filter.col not in integer_columns
        or column_filter.opr in _VALUE_FREE_OR_PATTERN_OPERATORS
    ):
        return
    value = column_filter.value
    if isinstance(value, list):
        column_filter.value = [_to_integer_id(item) for item in value]
    else:
        column_filter.value = _to_integer_id(value)
