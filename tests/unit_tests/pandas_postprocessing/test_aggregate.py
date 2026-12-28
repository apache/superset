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
import warnings

import numpy as np
from pandas import DataFrame

from superset.utils.pandas_postprocessing import aggregate
from tests.unit_tests.fixtures.dataframes import categories_df
from tests.unit_tests.pandas_postprocessing.utils import series_to_list


def test_aggregate():
    aggregates = {
        "asc sum": {"column": "asc_idx", "operator": "sum"},
        "asc q2": {
            "column": "asc_idx",
            "operator": "percentile",
            "options": {"q": 75},
        },
        "desc q1": {
            "column": "desc_idx",
            "operator": "percentile",
            "options": {"q": 25},
        },
    }
    df = aggregate(df=categories_df, groupby=["constant"], aggregates=aggregates)
    assert df.columns.tolist() == ["constant", "asc sum", "asc q2", "desc q1"]
    assert series_to_list(df["asc sum"])[0] == 5050
    assert series_to_list(df["asc q2"])[0] == 75
    assert series_to_list(df["desc q1"])[0] == 25


def test_aggregate_string_operators():
    """mean, median, and other operators in _PANDAS_STRING_AGGREGATORS use the
    pandas string path; verify results match expected values on asc_idx [0..100]."""
    aggregates = {
        "asc mean": {"column": "asc_idx", "operator": "mean"},
        "asc median": {"column": "asc_idx", "operator": "median"},
        "asc max": {"column": "asc_idx", "operator": "max"},
        "asc min": {"column": "asc_idx", "operator": "min"},
    }
    df = aggregate(df=categories_df, groupby=["constant"], aggregates=aggregates)
    assert series_to_list(df["asc mean"])[0] == 50.0
    assert series_to_list(df["asc median"])[0] == 50.0
    assert series_to_list(df["asc max"])[0] == 100
    assert series_to_list(df["asc min"])[0] == 0


def test_aggregate_callable_operator_avoids_future_warning():
    """A bare numpy callable operator (e.g. np.median) that pandas maps to its own
    GroupBy method must be swapped for the string form so GroupBy.agg does not raise
    a FutureWarning, while producing the same result as the string operator."""
    aggregates = {
        "asc median": {"column": "asc_idx", "operator": np.median},
        "asc mean": {"column": "asc_idx", "operator": np.mean},
        "asc sum": {"column": "asc_idx", "operator": np.sum},
    }
    with warnings.catch_warnings():
        warnings.simplefilter("error", FutureWarning)
        df = aggregate(df=categories_df, groupby=["constant"], aggregates=aggregates)
    assert series_to_list(df["asc median"])[0] == 50.0
    assert series_to_list(df["asc mean"])[0] == 50.0
    assert series_to_list(df["asc sum"])[0] == 5050


def test_aggregate_count_includes_nulls():
    """'count' operator uses np.ma.count, which counts all rows including NaN.
    It is intentionally excluded from _PANDAS_STRING_AGGREGATORS to preserve this
    behavior (pandas SeriesGroupBy.count excludes NaN)."""
    aggregates = {
        "null_count": {"column": "idx_nulls", "operator": "count"},
    }
    df = aggregate(df=categories_df, groupby=["constant"], aggregates=aggregates)
    # idx_nulls has 101 rows total; np.ma.count returns all 101 (NaN included)
    assert series_to_list(df["null_count"])[0] == 101


def test_aggregate_preserves_null_groupby_values():
    df = DataFrame(
        {
            "category": ["alpha", None, None],
            "value": [1, 2, 3],
        }
    )

    result = aggregate(
        df=df,
        groupby=["category"],
        aggregates={"total": {"column": "value", "operator": "sum"}},
    )

    assert series_to_list(result["category"]) == ["alpha", None]
    assert series_to_list(result["total"]) == [1, 5]


def test_aggregate_std_var_use_numpy_population_statistics():
    """'std'/'var' must keep the np.std/np.var semantics they name (ddof=0),
    not the pandas string aggregators (ddof=1). Group 'a' holds [1, 3, NaN]
    (pandas drops the NaN before applying the callable) and group 'b' a single
    observation, which is 0.0 under ddof=0 but NaN under ddof=1. The bare
    callable form and an explicit ddof=0 option must agree with the plain
    operator, and none of them may raise a FutureWarning."""
    df = DataFrame({"g": ["a", "a", "a", "b"], "v": [1.0, 3.0, np.nan, 5.0]})
    aggregates = {
        "v_std": {"column": "v", "operator": "std"},
        "v_var": {"column": "v", "operator": "var"},
        "v_std_callable": {"column": "v", "operator": np.std},
        "v_var_callable": {"column": "v", "operator": np.var},
        "v_std_ddof0": {
            "column": "v",
            "operator": "std",
            "options": {"ddof": 0},
        },
        "v_var_ddof0": {
            "column": "v",
            "operator": "var",
            "options": {"ddof": 0},
        },
    }
    with warnings.catch_warnings():
        warnings.simplefilter("error", FutureWarning)
        result = aggregate(df=df, groupby=["g"], aggregates=aggregates)
    assert series_to_list(result["g"]) == ["a", "b"]
    for column in ("v_std", "v_var", "v_std_callable", "v_var_callable"):
        assert series_to_list(result[column]) == [1.0, 0.0]
    assert series_to_list(result["v_std_ddof0"]) == series_to_list(result["v_std"])
    assert series_to_list(result["v_var_ddof0"]) == series_to_list(result["v_var"])
    
    
def test_aggregate_sum_prod_all_null_group_stays_null():
    """SUM/PRODUCT over only NULLs is NULL in SQL; pandas defaults to the
    identity element (0.0/1.0), which invents a measured value for a group
    with no values. Mixed groups still skip individual NULLs, and a real
    zero stays zero."""
    df = DataFrame(
        {
            "category": ["empty", "empty", "mixed", "mixed", "zero"],
            "value": [np.nan, np.nan, 2.0, np.nan, 0.0],
        }
    )
    for operator, expected in [
        ("sum", [np.nan, 2.0, 0.0]),
        ("prod", [np.nan, 2.0, 0.0]),
        ("product", [np.nan, 2.0, 0.0]),
        (np.sum, [np.nan, 2.0, 0.0]),
        (np.prod, [np.nan, 2.0, 0.0]),
    ]:
        result = aggregate(
            df=df,
            groupby=["category"],
            aggregates={"total": {"column": "value", "operator": operator}},
        )
        values = series_to_list(result["total"])
        assert values[0] is None or np.isnan(values[0]), operator
        assert values[1:] == expected[1:], operator


def test_aggregate_sum_all_null_group_stays_null_with_options():
    """Passing options sends sum through a numpy partial instead of the
    pandas string aggregator; an all-NULL group must still stay null rather
    than collapsing to 0.0."""
    df = DataFrame(
        {
            "category": ["empty", "empty", "mixed", "mixed"],
            "value": [np.nan, np.nan, 2.0, np.nan],
        }
    )
    result = aggregate(
        df=df,
        groupby=["category"],
        aggregates={
            "total": {
                "column": "value",
                "operator": "sum",
                "options": {"axis": 0},
            }
        },
    )
    assert series_to_list(result["total"]) == [None, 2.0]


def test_aggregate_sum_all_null_no_groupby_stays_null():
    """With no groupby the whole frame is one group; summing only NULLs
    should give null, not 0.0."""
    df = DataFrame({"value": [np.nan, np.nan]})
    result = aggregate(
        df=df,
        groupby=[],
        aggregates={"total": {"column": "value", "operator": "sum"}},
    )
    assert series_to_list(result["total"]) == [None]
