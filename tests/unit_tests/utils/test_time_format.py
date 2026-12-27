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
"""One d3-time-format rule for template helpers and column date formats."""

from __future__ import annotations

import pytest

from superset.utils.time_format import is_valid_d3_time_format


@pytest.mark.parametrize(
    "value",
    [
        None,
        "",
        "%b %Y",
        "%Y-%m-%d",
        "Month: %b %Y",
        "%-d %B",
        "%%",
        "local!%Y",
        "smart_date",
        " smart_date_verbose ",
        "smart_date_detailed",
    ],
)
def test_supported_time_formats(value: str | None) -> None:
    assert is_valid_d3_time_format(value)


@pytest.mark.parametrize(
    "value",
    [
        " ",
        "%Y %K",
        "%D",
        "%F",
        "%b %h",
        "%Y %",
        "MMM YYYY",
        "YYYY-MM-DD",
        "just literal text",
    ],
)
def test_unsupported_time_formats(value: str) -> None:
    assert not is_valid_d3_time_format(value)
