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
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import numpy as np
import pandas as pd
import pytest

from superset.exceptions import InvalidPostProcessingError
from superset.utils.core import DTTM_ALIAS
from superset.utils.pandas_postprocessing import linear_trend, prophet

DAYS = pd.to_datetime(["2024-01-01", "2024-01-02", "2024-01-03", "2024-01-04"])


def test_linear_trend_matches_least_squares_fit() -> None:
    """The line is the one numpy fits, and the input is left unchanged."""
    values = [3.0, 1.0, 4.0, 8.0]
    df = pd.DataFrame({DTTM_ALIAS: DAYS, "sales": values})

    result = linear_trend(df)

    slope, intercept = np.polyfit(range(4), values, 1)
    assert list(result.columns) == [DTTM_ALIAS, "sales", "sales__linear_trend"]
    assert result["sales__linear_trend"].tolist() == pytest.approx(
        [intercept + slope * position for position in range(4)]
    )
    assert list(df.columns) == [DTTM_ALIAS, "sales"]


def test_linear_trend_uses_the_distance_between_dates() -> None:
    """Uneven gaps between dates count, not the position of the rows."""
    df = pd.DataFrame(
        {
            "ds": pd.to_datetime(["2024-01-11", "2024-01-01", "2024-01-02"]),
            "sales": [20, 0, 2],
        }
    )
    result = linear_trend(df, index="ds")
    assert result["sales__linear_trend"].tolist() == pytest.approx([20, 0, 2])


@pytest.mark.parametrize(
    "x_values",
    [
        [1, 2, 4],
        [1.0, 2.0, 4.0],
        [Decimal(1), Decimal(2), Decimal(4)],
        [date(2024, 1, 1), date(2024, 1, 2), date(2024, 1, 4)],
        [datetime(2024, 1, 1), datetime(2024, 1, 2), datetime(2024, 1, 4)],
        pd.to_datetime(["2024-01-01", "2024-01-02", "2024-01-04"], utc=True),
    ],
)
def test_linear_trend_x_axis_types(x_values: Any) -> None:
    """Numbers and dates of every type the databases return can be fitted."""
    df = pd.DataFrame({"x": x_values, "y": [10, 20, 40]})
    result = linear_trend(df, index="x")
    assert result["y__linear_trend"].tolist() == pytest.approx([10, 20, 40])


def test_linear_trend_fits_each_series_within_its_own_values() -> None:
    """Gaps are bridged, and a line does not go past the values of its series."""
    df = pd.DataFrame(
        {
            DTTM_ALIAS: DAYS,
            "with gap": [1, None, 3, 4],
            "starts late": [None, 5, 4, None],
            "decimals": [Decimal(4), Decimal(3), None, Decimal(1)],
        }
    )
    result = linear_trend(df)
    assert result["with gap__linear_trend"].tolist() == pytest.approx([1, 2, 3, 4])
    assert result["starts late__linear_trend"].tolist() == pytest.approx(
        [np.nan, 5, 4, np.nan], nan_ok=True
    )
    assert result["decimals__linear_trend"].tolist() == pytest.approx([4, 3, 2, 1])


def test_linear_trend_ignores_infinite_values() -> None:
    """A ratio with a zero baseline does not break the line of its series."""
    df = pd.DataFrame({DTTM_ALIAS: DAYS, "ratio": [1, 2, np.inf, 4]})
    result = linear_trend(df)
    assert result["ratio__linear_trend"].tolist() == pytest.approx([1, 2, 3, 4])


def test_linear_trend_skips_what_has_no_trend() -> None:
    """Text, forecasts and series without two values get no trend line."""
    df = pd.DataFrame(
        {
            DTTM_ALIAS: DAYS,
            "text": ["a", "b", "c", "d"],
            "one value": [None, 1, None, None],
            "empty": [None] * 4,
            "sales__yhat": [1, 2, 3, 4],
            "sales__yhat_lower": [0, 1, 2, 3],
            "sales__yhat_upper": [2, 3, 4, 5],
        }
    )
    pd.testing.assert_frame_equal(linear_trend(df), df)


@pytest.mark.parametrize(
    "x_values",
    [
        pd.Series([], dtype="datetime64[ns]"),
        pd.Series([None, None], dtype="object"),
        pd.to_datetime(["2024-01-01", "2024-01-01"]),
    ],
)
def test_linear_trend_without_two_positions(x_values: Any) -> None:
    """Nothing can be fitted to an empty, null or single x-axis value."""
    df = pd.DataFrame({"x": x_values, "y": range(len(x_values))})
    pd.testing.assert_frame_equal(linear_trend(df, index="x"), df)


def test_linear_trend_after_forecast() -> None:
    """The line follows the observed values and not the forecast periods."""
    pytest.importorskip("prophet")
    df = prophet(
        df=pd.DataFrame({DTTM_ALIAS: DAYS, "sales": [1, 2, 3, 4]}),
        time_grain="P1D",
        periods=2,
        confidence_interval=0.9,
    )
    result = linear_trend(df)
    assert [column for column in result if column.endswith("__linear_trend")] == [
        "sales__linear_trend"
    ]
    assert result["sales__linear_trend"].tolist() == pytest.approx(
        [1, 2, 3, 4, np.nan, np.nan], nan_ok=True
    )


@pytest.mark.parametrize("x_values", [["a", "b"], [True, False]])
def test_linear_trend_rejects_categories(x_values: list[Any]) -> None:
    """Categories have no distance between them to fit a line to."""
    with pytest.raises(InvalidPostProcessingError, match="date, time or numeric"):
        linear_trend(pd.DataFrame({"x": x_values, "y": [1, 2]}), index="x")


def test_linear_trend_requires_the_x_axis_column() -> None:
    """A wrong index name is reported instead of failing on a missing key."""
    with pytest.raises(InvalidPostProcessingError, match="x-axis column"):
        linear_trend(pd.DataFrame({"y": [1, 2]}), index="x")
