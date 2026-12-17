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
"""Validation of explicit d3-time-format controls without evaluating data."""

from __future__ import annotations

import re

# Registered by src/setup/setupFormatters.ts; not ECharts' native time tokens.
NAMED_TIME_FORMATS = frozenset(
    {"smart_date", "smart_date_verbose", "smart_date_detailed"}
)
_D3_TIME_FORMAT = re.compile(r"(?:[^%]|%[-_0]?[aAbBcdefgGHIjLmMpqQsSuUVwWxXyYZ%])+")


def is_valid_d3_time_format(value: str | None) -> bool:
    """Accept omitted formats, registered names or supported percent directives."""
    return (
        not value
        or value in NAMED_TIME_FORMATS
        or ("%" in value and _D3_TIME_FORMAT.fullmatch(value) is not None)
    )
