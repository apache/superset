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
"""The list of older time zone names."""

from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from superset.utils.temporal_semantics import parse_zone, resolve_temporal_semantics
from superset.utils.timezone_names import CURRENT_NAMES, current_zone_name


@pytest.mark.parametrize(("older", "current"), CURRENT_NAMES.items())
def test_both_names_have_the_same_clock(older: str, current: str) -> None:
    before, after = parse_zone(older), parse_zone(current)
    assert after is not None
    assert current not in CURRENT_NAMES
    if before is None:
        pytest.skip("The tz database of this system does not have the older name")
    # Only the past: a system can read the two names from copies of the tz database of
    # different ages, which disagree about recent changes to the rules.
    start = datetime(1990, 1, 1, tzinfo=timezone.utc)
    for week in range(34 * 52):
        instant = start + timedelta(weeks=week)
        assert instant.astimezone(before).utcoffset() == (
            instant.astimezone(after).utcoffset()
        )


@pytest.mark.parametrize(
    "name", [None, "", "UTC", "EST", "Europe/Kiev", "America/New_York", "Not/AZone"]
)
def test_other_names_are_kept(name: str | None) -> None:
    assert current_zone_name(name) == name


@pytest.mark.parametrize("source", ["dataset_zone_name", "deployment_default"])
def test_queries_use_the_current_name(source: str) -> None:
    """Also for a name in the configuration, or one saved in ``extra`` before."""
    names: dict[str, Any] = {"dataset_zone_name": None, "deployment_default": None}
    semantics = resolve_temporal_semantics(
        **{**names, source: "US/Eastern"},
        engine_supports_bucketing=True,
        feature_enabled=True,
    )
    assert semantics.zone_name == "America/New_York"
