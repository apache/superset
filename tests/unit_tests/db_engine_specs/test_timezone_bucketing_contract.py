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
"""An engine supports time zone buckets only when it says so and implements them."""

from typing import Any

import pytest
from sqlalchemy import column, types

from superset.db_engine_specs.base import BaseEngineSpec


def test_the_flag_without_the_method_is_refused() -> None:
    with pytest.raises(TypeError, match="does not override"):
        type("Broken", (BaseEngineSpec,), {"supports_timezone_bucketing": True})


def test_the_flag_is_not_inherited() -> None:
    """A database that borrows another engine's spec has not been verified."""

    class Verified(BaseEngineSpec):
        supports_timezone_bucketing = True

        @classmethod
        def get_timezone_timestamp_expr(cls, *args: Any, **kwargs: Any) -> Any:
            return None

    class Compatible(Verified):
        pass

    assert Verified.supports_timezone_bucketing is True
    assert Compatible.supports_timezone_bucketing is False


def test_an_engine_without_support_raises() -> None:
    with pytest.raises(NotImplementedError, match="no verified SQL time zone"):
        BaseEngineSpec.get_timezone_timestamp_expr(
            column("ts"), None, "P1D", "Europe/Berlin"
        )


@pytest.mark.parametrize(
    "col_type,pdf,expected",
    [
        (types.Date(), None, True),
        (types.String(), "%Y-%m-%d", True),
        (types.String(), "%d/%m/%Y", True),
        (types.Integer(), "%Y", True),
        (types.String(), "%Y-%m-%d %H:%M:%S", False),
        (types.String(), None, False),
        (types.Integer(), "epoch_s", False),
        (types.DateTime(), None, False),
        # A native timestamp has a time of day whatever its format setting says.
        (types.DateTime(), "%Y-%m-%d", False),
    ],
)
def test_columns_without_a_time_of_day(
    col_type: Any, pdf: str | None, expected: bool
) -> None:
    assert BaseEngineSpec.has_no_time_of_day(column("c", col_type), pdf) is expected
