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
"""Parsing of the trusted secondary datasource declared by a chart."""

from typing import Any

import pytest

from superset.commands.chart.exceptions import (
    SecondaryDatasourceInvalidValidationError,
)
from superset.commands.chart.utils import resolve_secondary_datasource


def _params(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "use_secondary_dataset": True,
        "datasource_b": "12__table",
    }
    base.update(overrides)
    return base


def test_resolves_secondary_for_mixed_timeseries_with_switch_on() -> None:
    """A Mixed Timeseries chart with the switch on declares its Dataset B."""
    assert resolve_secondary_datasource(_params(), "mixed_timeseries") == (
        12,
        "table",
    )


def test_returns_none_when_switch_is_off() -> None:
    """Turning the switch off declares no secondary, even with a valid value."""
    params = _params(use_secondary_dataset=False)
    assert resolve_secondary_datasource(params, "mixed_timeseries") is None


def test_returns_none_when_switch_is_not_a_true_boolean() -> None:
    """Only an explicit boolean True enables the secondary, not a truthy value."""
    params = _params(use_secondary_dataset="true")
    assert resolve_secondary_datasource(params, "mixed_timeseries") is None


def test_returns_none_for_other_viz_types() -> None:
    """Only Mixed Timeseries charts may declare a secondary datasource."""
    assert resolve_secondary_datasource(_params(), "table") is None


def test_returns_none_without_params() -> None:
    """A chart with no params declares no secondary datasource."""
    assert resolve_secondary_datasource(None, "mixed_timeseries") is None


@pytest.mark.parametrize(
    "datasource_b",
    [
        "",
        "12",
        "12__",
        "__table",
        "abc__table",
        "12__Table",
        "12__table; drop",
        "-1__table",
        "12__table__extra",
        None,
        12,
    ],
)
def test_rejects_malformed_secondary_when_switch_is_on(datasource_b: Any) -> None:
    """A malformed value with the switch on fails closed instead of returning None."""
    with pytest.raises(SecondaryDatasourceInvalidValidationError):
        resolve_secondary_datasource(
            _params(datasource_b=datasource_b), "mixed_timeseries"
        )
