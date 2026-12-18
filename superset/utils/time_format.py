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
"""Validation of d3-time-format strings without evaluating data."""

from __future__ import annotations

import re

# Registered by src/setup/setupFormatters.ts; not ECharts' native time tokens.
NAMED_TIME_FORMATS = frozenset(
    {"smart_date", "smart_date_verbose", "smart_date_detailed"}
)
# Directives d3-time-format supports; %D, %F and %h are not among them.
TIME_DIRECTIVE = r"%[-_0]?[aAbBcdefgGHIjLmMpqQsSuUVwWxXyYZ%]"
_D3_TIME_FORMAT = re.compile(rf"(?:[^%]|{TIME_DIRECTIVE})+")


def is_valid_d3_time_format(value: str | None) -> bool:
    """Accept an omitted format, a registered name or supported % directives.

    The frontend registry resolves only an exact empty format to its default
    (``smart_date``) and trims names, so whitespace alone fails and a padded
    name passes. Every ``%`` must start a supported directive: d3 prints an
    unknown one such as ``%K`` as its letter. Text without a directive is
    constant, not a date format, and fails.
    """
    if value is None or value == "":
        return True
    if value.strip() in NAMED_TIME_FORMATS:
        return True
    return "%" in value and _D3_TIME_FORMAT.fullmatch(value) is not None
