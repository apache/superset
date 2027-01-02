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
"""``normalize_dttm_col`` shows UTC values in the dataset time zone."""

from typing import Any

import pandas as pd
import pytest

from superset.utils.core import DateColumn, normalize_dttm_col


@pytest.mark.parametrize(
    ("column", "expected"),
    [
        ({}, ["2024-01-15 23:00", "2024-07-15 23:00"]),
        ({"offset": 2}, ["2024-01-16 01:00", "2024-07-16 01:00"]),
        ({"timezone": "Asia/Kolkata"}, ["2024-01-16 04:30", "2024-07-16 04:30"]),
        # Winter and summer have different offsets.
        ({"timezone": "America/New_York"}, ["2024-01-15 18:00", "2024-07-15 19:00"]),
        (
            {"timezone": "Asia/Kolkata", "date_only": True},
            ["2024-01-15 23:00", "2024-07-15 23:00"],
        ),
    ],
)
def test_values_are_shown_in_the_zone(
    column: dict[str, Any], expected: list[str]
) -> None:
    df = pd.DataFrame({"ts": pd.to_datetime(["2024-01-15 23:00", "2024-07-15 23:00"])})
    normalize_dttm_col(df, (DateColumn(col_label="ts", **column),))
    assert list(df["ts"]) == [pd.Timestamp(value) for value in expected]


@pytest.mark.parametrize("zone", ["Not/AZone", "America", "/x", "../etc/passwd"])
def test_an_unusable_zone_falls_back_to_the_offset(zone: str) -> None:
    """``zoneinfo`` raises a different exception for each of these names."""
    df = pd.DataFrame({"ts": pd.to_datetime(["2024-01-15 23:00"])})
    normalize_dttm_col(df, (DateColumn(col_label="ts", timezone=zone, offset=3),))
    assert list(df["ts"]) == [pd.Timestamp("2024-01-16 02:00")]
