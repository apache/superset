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

from typing import Any

import numpy as np
import pandas as pd
import pytest
from pandas import DataFrame, to_datetime

from superset.constants import NULL_STRING
from superset.exceptions import InvalidPostProcessingError
from superset.utils.pandas_postprocessing import flatten, pivot
from tests.unit_tests.fixtures.dataframes import categories_df
from tests.unit_tests.pandas_postprocessing.utils import AGGREGATES_SINGLE


def test_pivot_without_columns():
    """
    Make sure pivot without columns returns correct DataFrame
    """
    df = pivot(
        df=categories_df,
        index=["name"],
        aggregates=AGGREGATES_SINGLE,
    )
    assert df.columns.tolist() == ["idx_nulls"]
    assert len(df) == 101
    assert df["idx_nulls"].sum() == 1050


def test_pivot_with_single_column():
    """
    Make sure pivot with single column returns correct DataFrame
    """
    df = pivot(
        df=categories_df,
        index=["name"],
        columns=["category"],
        aggregates=AGGREGATES_SINGLE,
    )
    assert df.columns.tolist() == [
        ("idx_nulls", "cat0"),
        ("idx_nulls", "cat1"),
        ("idx_nulls", "cat2"),
    ]
    assert len(df) == 101
    assert df["idx_nulls"]["cat0"].sum() == 315

    df = pivot(
        df=categories_df,
        index=["dept"],
        columns=["category"],
        aggregates=AGGREGATES_SINGLE,
    )
    assert df.columns.tolist() == [
        ("idx_nulls", "cat0"),
        ("idx_nulls", "cat1"),
        ("idx_nulls", "cat2"),
    ]
    assert len(df) == 5


def test_pivot_with_multiple_columns():
    """
    Make sure pivot with multiple columns returns correct DataFrame
    """
    df = pivot(
        df=categories_df,
        index=["name"],
        columns=["category", "dept"],
        aggregates=AGGREGATES_SINGLE,
    )
    df = flatten(df)
    assert len(df.columns) == 1 + 3 * 5  # index + possible permutations


def test_pivot_fill_values():
    """
    Make sure pivot with fill values returns correct DataFrame
    """
    df = pivot(
        df=categories_df,
        index=["name"],
        columns=["category"],
        metric_fill_value=1,
        aggregates={"idx_nulls": {"operator": "sum"}},
    )
    assert df["idx_nulls"]["cat0"].sum() == 382


def test_pivot_fill_column_values():
    """
    Make sure pivot with null column names returns correct DataFrame
    """
    df_copy = categories_df.copy()
    df_copy["category"] = None
    df = pivot(
        df=df_copy,
        index=["name"],
        columns=["category"],
        aggregates={"idx_nulls": {"operator": "sum"}},
    )
    assert len(df) == 101
    assert df.columns.tolist() == [("idx_nulls", "<NULL>")]


def test_pivot_exceptions():
    """
    Make sure pivot raises correct Exceptions
    """
    # Missing index
    with pytest.raises(TypeError):
        pivot(df=categories_df, columns=["dept"], aggregates=AGGREGATES_SINGLE)

    # invalid index reference
    with pytest.raises(InvalidPostProcessingError):
        pivot(
            df=categories_df,
            index=["abc"],
            columns=["dept"],
            aggregates=AGGREGATES_SINGLE,
        )

    # invalid column reference
    with pytest.raises(InvalidPostProcessingError):
        pivot(
            df=categories_df,
            index=["dept"],
            columns=["abc"],
            aggregates=AGGREGATES_SINGLE,
        )

    # invalid aggregate options
    with pytest.raises(InvalidPostProcessingError):
        pivot(
            df=categories_df,
            index=["name"],
            columns=["category"],
            aggregates={"idx_nulls": {}},
        )


def test_pivot_eliminate_cartesian_product_columns():
    # single metric
    mock_df = DataFrame(
        {
            "dttm": to_datetime(["2019-01-01", "2019-01-01"]),
            "a": [0, 1],
            "b": [0, 1],
            "metric": [9, np.nan],
        }
    )

    df = pivot(
        df=mock_df,
        index=["dttm"],
        columns=["a", "b"],
        aggregates={"metric": {"operator": "mean"}},
        drop_missing_columns=False,
    )
    df = flatten(df)
    assert list(df.columns) == ["dttm", "metric, 0, 0", "metric, 1, 1"]
    assert np.isnan(df["metric, 1, 1"][0])

    # multiple metrics
    mock_df = DataFrame(
        {
            "dttm": to_datetime(["2019-01-01", "2019-01-01"]),
            "a": [0, 1],
            "b": [0, 1],
            "metric": [9, np.nan],
            "metric2": [10, 11],
        }
    )

    df = pivot(
        df=mock_df,
        index=["dttm"],
        columns=["a", "b"],
        aggregates={
            "metric": {"operator": "mean"},
            "metric2": {"operator": "mean"},
        },
        drop_missing_columns=False,
    )
    df = flatten(df)
    assert list(df.columns) == [
        "dttm",
        "metric, 0, 0",
        "metric, 1, 1",
        "metric2, 0, 0",
        "metric2, 1, 1",
    ]
    assert np.isnan(df["metric, 1, 1"][0])


def test_pivot_collects_keys_from_distinct_column_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The keys to keep are gathered from each distinct combination once.

    Rows that repeat a combination add nothing to the key set, so the number
    of rows walked must follow the distinct combinations, not the row count.
    """
    walked: list[int] = []
    original_itertuples = DataFrame.itertuples

    def counting_itertuples(self: DataFrame, *args: Any, **kwargs: Any) -> Any:
        if list(self.columns) == ["a", "b"]:
            walked.append(len(self))
        return original_itertuples(self, *args, **kwargs)

    monkeypatch.setattr(DataFrame, "itertuples", counting_itertuples)

    def rows_walked(repeats: int) -> int:
        walked.clear()
        df = pivot(
            df=DataFrame(
                {
                    "dttm": to_datetime(["2019-01-01", "2019-01-02"] * 3 * repeats),
                    "a": ["x", "x", "y", "y", "x", "x"] * repeats,
                    "b": ["p", "p", "q", "q", None, None] * repeats,
                    "metric": [1.0] * 6 * repeats,
                }
            ),
            index=["dttm"],
            columns=["a", "b"],
            aggregates={"metric": {"operator": "sum"}},
            drop_missing_columns=False,
        )
        # Only the three combinations in the data survive, not the 2 x 3 product.
        assert len(df.columns) == 3
        return sum(walked)

    once, repeated = rows_walked(1), rows_walked(40)
    assert once == 3
    assert repeated == once, (
        f"walked {once} rows for 6 rows of data and {repeated} for 240"
    )


def test_pivot_preserves_all_nan_metric_flat():
    """
    Pivot with drop_missing_columns=True must not drop metric columns whose entries
    are all NaN. This prevents downstream post-processing (e.g. rename) from failing
    with "Referenced columns not available in DataFrame" when a Jinja metric
    expression evaluates to NULL for every row.
    """
    mock_df = DataFrame(
        {
            "dttm": to_datetime(["2019-01-01", "2019-01-02", "2019-01-03"]),
            "metric": [np.nan, np.nan, np.nan],
        }
    )

    df = pivot(
        df=mock_df,
        index=["dttm"],
        aggregates={"metric": {"operator": "mean"}},
        drop_missing_columns=True,
    )

    assert "metric" in df.columns
    assert df["metric"].isna().all()


def test_pivot_preserves_all_nan_metric_with_columns():
    """
    Pivot with groupby columns and drop_missing_columns=True must restore the
    exact (metric, category_val) MultiIndex keys when all values for that metric
    are NaN. The restored keys must use the actual category values from the input
    data so that downstream rename/rolling validation and flatten produce the
    correct column names.
    """
    mock_df = DataFrame(
        {
            "dttm": to_datetime(["2019-01-01", "2019-01-01"]),
            "category": ["A", "B"],
            "metric": [np.nan, np.nan],
        }
    )

    df = pivot(
        df=mock_df,
        index=["dttm"],
        columns=["category"],
        aggregates={"metric": {"operator": "mean"}},
        drop_missing_columns=True,
    )

    assert isinstance(df.columns, pd.MultiIndex)
    assert "metric" in df.columns.get_level_values(0)
    # Exact keys must reflect the real category values, not placeholders.
    assert ("metric", "A") in df.columns
    assert ("metric", "B") in df.columns

    df = flatten(df)
    assert "metric, A" in df.columns
    assert "metric, B" in df.columns
    assert df["metric, A"].isna().all()
    assert df["metric, B"].isna().all()


def test_pivot_preserves_all_nan_metric_multi_column():
    """
    Pivot with multiple groupby columns and an all-NaN metric restores the full
    multi-level (metric, col_val_1, col_val_2) key, not a truncated or placeholder
    version. Exercises the case where columns=["country", "category"].
    """
    mock_df = DataFrame(
        {
            "dttm": to_datetime(
                ["2019-01-01", "2019-01-01", "2019-01-01", "2019-01-01"]
            ),
            "country": ["US", "US", "EU", "EU"],
            "category": ["A", "B", "A", "B"],
            "metric": [np.nan, np.nan, np.nan, np.nan],
        }
    )

    df = pivot(
        df=mock_df,
        index=["dttm"],
        columns=["country", "category"],
        aggregates={"metric": {"operator": "mean"}},
        drop_missing_columns=True,
    )

    assert isinstance(df.columns, pd.MultiIndex)
    assert "metric" in df.columns.get_level_values(0)
    # All four combinations must be restored with correct full tuple keys.
    assert ("metric", "US", "A") in df.columns
    assert ("metric", "US", "B") in df.columns
    assert ("metric", "EU", "A") in df.columns
    assert ("metric", "EU", "B") in df.columns

    df = flatten(df)
    assert "metric, US, A" in df.columns
    assert "metric, EU, B" in df.columns
    assert df["metric, US, A"].isna().all()


def test_pivot_restored_nan_metric_column_order_is_deterministic():
    """
    Restored all-NaN metric columns must appear in data-insertion order, not
    in nondeterministic hash-set iteration order. This prevents column ordering
    from varying across Python processes (which randomize hash seeds by default).
    """
    mock_df = DataFrame(
        {
            "dttm": to_datetime(["2019-01-01", "2019-01-01", "2019-01-01"]),
            "category": ["C", "A", "B"],
            "metric": [np.nan, np.nan, np.nan],
        }
    )

    df = pivot(
        df=mock_df,
        index=["dttm"],
        columns=["category"],
        aggregates={"metric": {"operator": "mean"}},
        drop_missing_columns=True,
    )

    # Columns restored in data-insertion order: C, A, B (not alphabetical or random).
    assert list(df.columns.get_level_values(1)) == ["C", "A", "B"]


def test_pivot_preserves_all_nan_metric_combine_value_with_metric():
    """
    When combine_value_with_metric=True, a stack()/unstack() is applied after
    column restoration. stack() drops all-NaN rows by default, which would remove
    the restored metric before downstream post-processing can reference it.
    Using dropna=False on stack() ensures restored all-NaN metrics survive.
    """
    mock_df = DataFrame(
        {
            "dttm": to_datetime(["2019-01-01", "2019-01-01"]),
            "category": ["A", "B"],
            "metric": [np.nan, np.nan],
            "metric2": [1.0, 2.0],
        }
    )

    df = pivot(
        df=mock_df,
        index=["dttm"],
        columns=["category"],
        aggregates={
            "metric": {"operator": "mean"},
            "metric2": {"operator": "mean"},
        },
        drop_missing_columns=True,
        combine_value_with_metric=True,
    )

    # After stack()/unstack(), columns are (category_val, metric_name) tuples.
    # The all-NaN metric must appear in level 1 alongside metric2.
    assert isinstance(df.columns, pd.MultiIndex)
    metric_names = df.columns.get_level_values(1).tolist()
    assert "metric" in metric_names
    assert "metric2" in metric_names


def test_pivot_combine_sparse_metrics_no_spurious_extra_columns():
    """
    With drop_missing_columns=True and combine_value_with_metric=True, using
    stack(dropna=False) to preserve restored all-NaN metrics must not alter output
    shape for sparse-but-not-all-NaN metric/category pairs. stack(dropna=False) only
    changes behaviour for rows that are entirely NaN (a restored metric); sparse rows
    with at least one non-NaN value are unaffected — same result as dropna=True.
    """
    mock_df = DataFrame(
        {
            "dttm": to_datetime(["2019-01-01", "2019-01-01"]),
            "category": ["A", "B"],
            "metric1": [1.0, np.nan],  # data only for category A
            "metric2": [np.nan, 2.0],  # data only for category B
        }
    )

    df = pivot(
        df=mock_df,
        index=["dttm"],
        columns=["category"],
        aggregates={
            "metric1": {"operator": "mean"},
            "metric2": {"operator": "mean"},
        },
        drop_missing_columns=True,
        combine_value_with_metric=True,
    )

    # After combine, columns are (category_val, metric_name) tuples.
    # Neither metric is entirely absent after pivoting, so _restore adds nothing.
    # stack(dropna=False) does not change results for sparse rows with mixed NaN/data.
    assert isinstance(df.columns, pd.MultiIndex)
    assert sorted(df.columns.get_level_values(0).unique()) == ["A", "B"]
    assert sorted(df.columns.get_level_values(1).unique()) == ["metric1", "metric2"]
    # Sparse NaN cells are present but the data cells must retain their values.
    assert df[("A", "metric1")].iloc[0] == 1.0
    assert df[("B", "metric2")].iloc[0] == 2.0


def test_pivot_only_entirely_absent_metrics_are_restored():
    """
    Only metrics with zero surviving columns after pivoting are restored.
    A metric with partial NaN — data for some categories but not all — must not
    be touched: its present columns are unchanged and its absent sparse combinations
    remain dropped. This makes the restoration invariant explicit.
    """
    mock_df = DataFrame(
        {
            "dttm": to_datetime(["2019-01-01", "2019-01-01"]),
            "category": ["A", "B"],
            "metric_all_nan": [np.nan, np.nan],  # entirely absent → restored
            "metric_partial": [1.0, np.nan],  # partially present → not restored
        }
    )

    df = pivot(
        df=mock_df,
        index=["dttm"],
        columns=["category"],
        aggregates={
            "metric_all_nan": {"operator": "mean"},
            "metric_partial": {"operator": "mean"},
        },
        drop_missing_columns=True,
    )

    # metric_all_nan was entirely absent: both category columns are restored as NaN.
    assert ("metric_all_nan", "A") in df.columns
    assert ("metric_all_nan", "B") in df.columns
    assert df[("metric_all_nan", "A")].isna().all()
    assert df[("metric_all_nan", "B")].isna().all()

    # metric_partial has data for A: present column is unchanged, sparse B dropped.
    assert ("metric_partial", "A") in df.columns
    assert ("metric_partial", "B") not in df.columns
    assert df[("metric_partial", "A")].iloc[0] == 1.0


# --- show_values_as regression tests (#42809) --------------------------------
#
# ``show_values_as`` expresses each metric cell as a fraction of the row,
# column, or grand total after pivoting. Mirrors the client-side
# ``fractionOf`` semantic in
# ``plugin-chart-pivot-table/src/react-pivottable/utilities.ts:739`` so
# server-side rendering paths (CSV / XLSX exports, scheduled reports)
# match the browser output. See #42809.
#
# Fixture: a tiny 3-column DataFrame that keeps row/col/grand totals easy
# to eyeball. Two rows (``r1``, ``r2``), two columns (``c1``, ``c2``),
# single metric ``v``. Grand total is 100 so every percent-of-total
# assertion is trivially checkable.


def _show_values_as_fixture() -> DataFrame:
    """Long-format input that pivots to::

              v
        col   c1   c2
        row
        r1    10   20
        r2    30   40

    row totals: r1=30, r2=70; col totals: c1=40, c2=60; grand=100.
    """
    return DataFrame(
        {
            "row": ["r1", "r1", "r2", "r2"],
            "col": ["c1", "c2", "c1", "c2"],
            "v": [10, 20, 30, 40],
        }
    )


def test_pivot_show_values_as_actual_is_noop() -> None:
    """``show_values_as='actual'`` (and ``None``) leaves values unchanged."""
    df = _show_values_as_fixture()
    aggregates = {"v": {"operator": "sum"}}
    baseline = pivot(df=df, index=["row"], columns=["col"], aggregates=aggregates)

    for mode in (None, "actual"):
        result = pivot(
            df=df,
            index=["row"],
            columns=["col"],
            aggregates=aggregates,
            show_values_as=mode,
        )
        pd.testing.assert_frame_equal(result, baseline)


def test_pivot_show_values_as_percent_row() -> None:
    """Each cell = cell / row-total; each row sums to 1.0."""
    result = pivot(
        df=_show_values_as_fixture(),
        index=["row"],
        columns=["col"],
        aggregates={"v": {"operator": "sum"}},
        show_values_as="percent_row",
    )
    # r1: 10/30, 20/30; r2: 30/70, 40/70
    assert result.loc["r1", ("v", "c1")] == pytest.approx(10 / 30)
    assert result.loc["r1", ("v", "c2")] == pytest.approx(20 / 30)
    assert result.loc["r2", ("v", "c1")] == pytest.approx(30 / 70)
    assert result.loc["r2", ("v", "c2")] == pytest.approx(40 / 70)
    assert result.sum(axis=1).tolist() == pytest.approx([1.0, 1.0])


def test_pivot_show_values_as_percent_col() -> None:
    """Each cell = cell / column-total; each column sums to 1.0."""
    result = pivot(
        df=_show_values_as_fixture(),
        index=["row"],
        columns=["col"],
        aggregates={"v": {"operator": "sum"}},
        show_values_as="percent_col",
    )
    # c1 total=40: 10/40, 30/40; c2 total=60: 20/60, 40/60
    assert result.loc["r1", ("v", "c1")] == pytest.approx(10 / 40)
    assert result.loc["r2", ("v", "c1")] == pytest.approx(30 / 40)
    assert result.loc["r1", ("v", "c2")] == pytest.approx(20 / 60)
    assert result.loc["r2", ("v", "c2")] == pytest.approx(40 / 60)
    assert result.sum(axis=0).tolist() == pytest.approx([1.0, 1.0])


def test_pivot_show_values_as_percent_total() -> None:
    """Each cell = cell / grand-total; the whole frame sums to 1.0."""
    result = pivot(
        df=_show_values_as_fixture(),
        index=["row"],
        columns=["col"],
        aggregates={"v": {"operator": "sum"}},
        show_values_as="percent_total",
    )
    # grand=100: each cell divided by 100
    assert result.loc["r1", ("v", "c1")] == pytest.approx(0.10)
    assert result.loc["r1", ("v", "c2")] == pytest.approx(0.20)
    assert result.loc["r2", ("v", "c1")] == pytest.approx(0.30)
    assert result.loc["r2", ("v", "c2")] == pytest.approx(0.40)
    assert result.values.sum() == pytest.approx(1.0)


def test_pivot_show_values_as_preserves_nan_numerator() -> None:
    """A NaN/NULL numerator stays NaN — matches the client-side #42810 guard
    that a genuine SQL NULL should render blank, not "0.0%".

    The fixture uses a **missing** (row, col) combination — ``r1`` has no
    ``c2`` row — so ``pivot_table`` produces a genuine NaN cell for
    (``r1``, ``c2``). Using a ``NaN`` *input value* with ``operator='sum'``
    would not exercise this path because ``pandas`` ``.sum(skipna=True)``
    on a single-value ``[NaN]`` group returns ``0.0``, not ``NaN``.
    """
    df = DataFrame(
        {
            "row": ["r1", "r2", "r2"],  # r1 has no c2 row → post-pivot NaN
            "col": ["c1", "c1", "c2"],
            "v": [10, 30, 40],
        }
    )
    result = pivot(
        df=df,
        index=["row"],
        columns=["col"],
        aggregates={"v": {"operator": "sum"}},
        show_values_as="percent_row",
    )
    # The genuinely-NaN cell stays NaN through the percent transform.
    assert pd.isna(result.loc["r1", ("v", "c2")])
    # The other cell in the same row divides correctly against just its
    # own value (row total is 10 since c2 is NaN and skipna=True).
    assert result.loc["r1", ("v", "c1")] == pytest.approx(1.0)


def test_pivot_show_values_as_percent_total_zero_grand_total_yields_nan() -> None:
    """Grand total of zero yields NaN cells rather than Infinity — matches the
    client's ``if (acc === null) return null`` division-by-zero guard."""
    df = DataFrame(
        {
            "row": ["r1", "r1", "r2", "r2"],
            "col": ["c1", "c2", "c1", "c2"],
            "v": [0, 0, 0, 0],
        }
    )
    result = pivot(
        df=df,
        index=["row"],
        columns=["col"],
        aggregates={"v": {"operator": "sum"}},
        show_values_as="percent_total",
    )
    # No cell should be Infinity or a real number; all should be NaN.
    assert result.isna().values.all()


def test_pivot_show_values_as_percent_row_multi_metric_keeps_metrics_separate() -> None:
    """On a multi-metric pivot (``MultiIndex`` columns), per-row totals are
    computed *within each metric*. Metric A's percentages must sum to 1.0
    per row independent of metric B's values."""
    df = DataFrame(
        {
            "row": ["r1", "r1", "r2", "r2"],
            "col": ["c1", "c2", "c1", "c2"],
            "a": [10, 20, 30, 40],
            "b": [1, 3, 5, 7],
        }
    )
    result = pivot(
        df=df,
        index=["row"],
        columns=["col"],
        aggregates={"a": {"operator": "sum"}, "b": {"operator": "sum"}},
        show_values_as="percent_row",
    )
    # Metric ``a``: row totals 30 and 70; each row of ``a`` sums to 1.
    assert result["a"].sum(axis=1).tolist() == pytest.approx([1.0, 1.0])
    # Metric ``b``: row totals 4 and 12; each row of ``b`` sums to 1.
    assert result["b"].sum(axis=1).tolist() == pytest.approx([1.0, 1.0])
    # Metric ``a`` percentages must not be contaminated by metric ``b`` values.
    assert result.loc["r1", ("a", "c1")] == pytest.approx(10 / 30)
    assert result.loc["r1", ("b", "c1")] == pytest.approx(1 / 4)


def test_pivot_show_values_as_invalid_mode_raises() -> None:
    """An unknown ``show_values_as`` value raises ``InvalidPostProcessingError``
    rather than silently falling through to a no-op."""
    with pytest.raises(InvalidPostProcessingError):
        pivot(
            df=_show_values_as_fixture(),
            index=["row"],
            columns=["col"],
            aggregates={"v": {"operator": "sum"}},
            show_values_as="percent_of_moon",
        )


def test_pivot_show_values_as_empty_string_is_noop() -> None:
    """Empty-string ``show_values_as`` is treated as a no-op alongside
    ``None`` and ``"actual"`` — it must NOT reach the percent-mode
    validator (which would raise on it) or silently divide.
    """
    df = _show_values_as_fixture()
    aggregates = {"v": {"operator": "sum"}}
    baseline = pivot(df=df, index=["row"], columns=["col"], aggregates=aggregates)

    result = pivot(
        df=df,
        index=["row"],
        columns=["col"],
        aggregates=aggregates,
        show_values_as="",
    )
    pd.testing.assert_frame_equal(result, baseline)


def test_pivot_show_values_as_percent_total_flat_multi_metric() -> None:
    """A multi-metric pivot with **no** ``columns`` groupby produces a
    **flat** column index — each column IS its own metric. ``percent_total``
    must divide each metric column by its OWN grand total (never mixing
    metrics), otherwise one metric's magnitude changes another metric's
    percentages.
    """
    df = DataFrame({"row": ["r1", "r2"], "a": [10, 30], "b": [1, 3]})
    result = pivot(
        df=df,
        index=["row"],
        aggregates={"a": {"operator": "sum"}, "b": {"operator": "sum"}},
        show_values_as="percent_total",
    )
    # Each metric column sums to 1.0 independently.
    assert result["a"].sum() == pytest.approx(1.0)
    assert result["b"].sum() == pytest.approx(1.0)
    # And metric a's magnitude (10, 30 → grand 40) doesn't leak into
    # metric b's percentages (which use grand 4).
    assert result.loc["r1", "a"] == pytest.approx(10 / 40)
    assert result.loc["r1", "b"] == pytest.approx(1 / 4)


def test_pivot_show_values_as_percent_row_zero_row_total_yields_nan() -> None:
    """A row whose values sum to zero yields NaN cells in that row rather
    than ``Infinity``/``NaN`` from division-by-zero. Other rows still
    divide correctly.
    """
    df = DataFrame(
        {
            "row": ["r1", "r1", "r2", "r2"],
            "col": ["c1", "c2", "c1", "c2"],
            "v": [0, 0, 30, 40],  # r1's row-total is 0
        }
    )
    result = pivot(
        df=df,
        index=["row"],
        columns=["col"],
        aggregates={"v": {"operator": "sum"}},
        show_values_as="percent_row",
    )
    assert pd.isna(result.loc["r1", ("v", "c1")])
    assert pd.isna(result.loc["r1", ("v", "c2")])
    # r2 still divides correctly against its own row-total (70).
    assert result.loc["r2", ("v", "c1")] == pytest.approx(30 / 70)


def test_pivot_show_values_as_percent_col_zero_col_total_yields_nan() -> None:
    """A column whose values sum to zero yields NaN cells in that column
    rather than ``Infinity``/``NaN`` from division-by-zero. Other columns
    still divide correctly.
    """
    df = DataFrame(
        {
            "row": ["r1", "r1", "r2", "r2"],
            "col": ["c1", "c2", "c1", "c2"],
            "v": [0, 20, 0, 40],  # c1's column-total is 0
        }
    )
    result = pivot(
        df=df,
        index=["row"],
        columns=["col"],
        aggregates={"v": {"operator": "sum"}},
        show_values_as="percent_col",
    )
    assert pd.isna(result.loc["r1", ("v", "c1")])
    assert pd.isna(result.loc["r2", ("v", "c1")])
    # c2 still divides correctly against its own column-total (60).
    assert result.loc["r1", ("v", "c2")] == pytest.approx(20 / 60)


def test_pivot_show_values_as_with_marginal_distributions_raises() -> None:
    """``show_values_as`` combined with ``marginal_distributions`` would
    include the ``All`` margin row/column in the row/column/grand-total
    denominators, producing wrong percentages. Combining the two needs a
    first-class design; for now the combination raises loudly rather than
    silently returning wrong numbers.
    """
    with pytest.raises(InvalidPostProcessingError, match="marginal_distributions"):
        pivot(
            df=_show_values_as_fixture(),
            index=["row"],
            columns=["col"],
            aggregates={"v": {"operator": "sum"}},
            marginal_distributions=True,
            show_values_as="percent_row",
        )


def test_pivot_show_values_as_with_combine_value_with_metric_preserves_per_metric() -> (
    None
):
    """Regression test for sadpandajoe's finding on #42976.

    ``combine_value_with_metric`` reshapes the column ``MultiIndex`` from
    ``(metric, category)`` to ``(category, metric)``. Historically the
    ``show_values_as`` transform ran *after* this reshape, so its per-metric
    iteration walked categories thinking they were metrics — mixing metric
    magnitudes and producing wrong percentages (e.g. metric ``a``'s row
    would sum to ~1.78 instead of 1.0 because metric ``b``'s values leaked
    into ``a``'s denominators).

    The transform now runs *before* the reshape so per-metric isolation
    stays intact regardless of the final column layout.
    """
    df = DataFrame(
        {
            "row": ["r1", "r1", "r2", "r2"],
            "col": ["c1", "c2", "c1", "c2"],
            "a": [10, 20, 30, 40],
            "b": [1, 3, 5, 7],
        }
    )
    result = pivot(
        df=df,
        index=["row"],
        columns=["col"],
        aggregates={"a": {"operator": "sum"}, "b": {"operator": "sum"}},
        combine_value_with_metric=True,
        show_values_as="percent_row",
    )

    # After combine_value_with_metric, the column MultiIndex is
    # ``(category, metric)``. Per-metric row sums are pulled via cross-section
    # on level 1 (the metric axis).
    for metric, expected in (("a", [1.0, 1.0]), ("b", [1.0, 1.0])):
        per_metric = result.xs(metric, axis=1, level=1)
        assert per_metric.sum(axis=1).tolist() == pytest.approx(expected), (
            f"metric {metric!r} rows must each sum to 1.0 after "
            "percent_row on a combined pivot; got contamination from "
            "other metrics"
        )

    # And the actual values match the natural per-metric percentages,
    # not the mixed-metric ones that the bug produced.
    assert result.loc["r1", ("c1", "a")] == pytest.approx(10 / 30)
    assert result.loc["r1", ("c1", "b")] == pytest.approx(1 / 4)


def test_pivot_show_values_as_rejects_non_additive_aggregate() -> None:
    """``show_values_as`` requires additive aggregates.

    For a ``mean`` aggregate, the summed per-cell values are not the
    row/column/grand rollup the DB would compute over the underlying
    rows, so ``cell / sum(cells)`` disagrees with the "share of the
    real row total" the chart shows. Reject up front rather than emit
    numbers that mix with the DB rollup incorrectly.
    """
    with pytest.raises(InvalidPostProcessingError, match="additive"):
        pivot(
            df=_show_values_as_fixture(),
            index=["row"],
            columns=["col"],
            aggregates={"v": {"operator": "mean"}},
            show_values_as="percent_row",
        )


def test_pivot_show_values_as_on_empty_pivot_returns_empty_frame() -> None:
    """Empty inputs must not crash the percent transform.

    An empty pivot with a column grouping has a ``MultiIndex`` with zero
    level-0 groups; the metric-iteration loop then feeds ``pd.concat``
    an empty list and raises ``ValueError: No objects to concatenate``.
    The empty frame should pass through unchanged.
    """
    empty = DataFrame({"row": [], "col": [], "v": []}).astype(
        {"row": str, "col": str, "v": float}
    )
    result = pivot(
        df=empty,
        index=["row"],
        columns=["col"],
        aggregates={"v": {"operator": "sum"}},
        show_values_as="percent_row",
    )
    assert result.empty


def test_pivot_show_values_as_preserves_structural_nan() -> None:
    """Structurally-missing cells (no input rows for that (row, col)) stay NaN.

    NULL preservation is scoped to the structural case: cells that
    ``pivot_table`` left as ``NaN`` because no input row exists for that
    (row, column) group must render as blank (``NaN``), not as ``0%``.
    Value-is-NULL cells are a separate case documented on
    ``_apply_show_values_as``.
    """
    df = DataFrame(
        {
            "row": ["r1", "r2", "r2"],
            "col": ["c1", "c1", "c2"],
            "v": [10.0, 30.0, 40.0],
        }
    )
    result = pivot(
        df=df,
        index=["row"],
        columns=["col"],
        aggregates={"v": {"operator": "sum"}},
        show_values_as="percent_row",
    )
    # r1 has no c2 row → cell is structurally missing → stays NaN.
    assert pd.isna(result.loc["r1", ("v", "c2")])
    # r1's row-total is just c1 (10.0), so c1 is 100%.
    assert result.loc["r1", ("v", "c1")] == pytest.approx(1.0)


# --- NULL index preservation tests (#43547) ----------------------------------
#
# pandas pivot_table() silently drops rows whose index columns contain NaN,
# regardless of the dropna= setting (which only governs the column axis).
# The fix fills index columns with NULL_STRING before calling pivot_table(),
# mirroring the existing treatment of the columns= parameter.


def test_pivot_preserves_null_index_value() -> None:
    """A NULL value in a flat (no columns groupby) index column must appear
    as a '<NULL>' row in the result rather than being silently dropped.

    Regression for #43547: pivot_table() drops NaN index rows regardless of
    dropna=; filling the index with NULL_STRING before the call preserves them.
    """
    df = DataFrame(
        {
            "row": ["r1", None, "r2"],  # middle row has a NULL index value
            "v": [10, 99, 30],
        }
    )
    result = pivot(
        df=df,
        index=["row"],
        aggregates={"v": {"operator": "sum"}},
    )
    # The NULL group must survive as a real index label, not be dropped.
    assert NULL_STRING in result.index, (
        f"Expected '{NULL_STRING}' in pivot index; got {result.index.tolist()}"
    )
    # The metric value for the NULL group must be correct.
    assert result.loc[NULL_STRING, "v"] == 99


def test_pivot_preserves_null_index_value_with_columns() -> None:
    """A NULL value in an index column must survive as '<NULL>' even when a
    columns= groupby is also active (MultiIndex column case).

    Regression for #43547: the fix must work for both the flat pivot and the
    MultiIndex pivot so that NULL row groups are never silently dropped.
    """
    df = DataFrame(
        {
            "row": ["r1", None, "r2"],  # middle row has a NULL index value
            "col": ["c1", "c1", "c1"],
            "v": [10, 99, 30],
        }
    )
    result = pivot(
        df=df,
        index=["row"],
        columns=["col"],
        aggregates={"v": {"operator": "sum"}},
    )
    # The NULL group must survive as a real index label in the MultiIndex pivot.
    assert NULL_STRING in result.index, (
        f"Expected '{NULL_STRING}' in pivot index; got {result.index.tolist()}"
    )
    # The metric value for the NULL-indexed group must be correct.
    assert result.loc[NULL_STRING, ("v", "c1")] == 99


def test_pivot_preserves_null_index_value_categorical() -> None:
    """A categorical index column with a NULL value must have NULL_STRING added
    as a valid category first and be preserved as '<NULL>' in the pivot output.

    Regression for #43547: ensures fillna() on CategoricalDtype does not raise
    and preserves the NULL index group.
    """
    df = DataFrame(
        {
            "row": pd.Categorical(["r1", None, "r2"]),
            "v": [10, 99, 30],
        }
    )
    result = pivot(
        df=df,
        index=["row"],
        aggregates={"v": {"operator": "sum"}},
    )
    assert NULL_STRING in result.index, (
        f"Expected '{NULL_STRING}' in pivot index; got {result.index.tolist()}"
    )
    assert result.loc[NULL_STRING, "v"] == 99


def test_pivot_preserves_null_index_value_categorical_with_columns() -> None:
    """Both index and column dimensions as categorical dtypes with NULL values
    must properly add NULL_STRING to categories and preserve '<NULL>' rows and
    columns in the MultiIndex output.
    """
    df = DataFrame(
        {
            "row": pd.Categorical(["r1", None, "r2"]),
            "col": pd.Categorical(["c1", None, "c2"]),
            "v": [10, 99, 30],
        }
    )
    result = pivot(
        df=df,
        index=["row"],
        columns=["col"],
        aggregates={"v": {"operator": "sum"}},
    )
    assert NULL_STRING in result.index, (
        f"Expected '{NULL_STRING}' in pivot index; got {result.index.tolist()}"
    )
    assert result.loc[NULL_STRING, ("v", NULL_STRING)] == 99


def test_pivot_preserves_null_index_value_datetime() -> None:
    """A datetime index column containing NaT/NULL must not raise a TypeError
    when filled and must be preserved as '<NULL>' in the pivot output.

    Regression for #43547: datetime64 columns cannot store strings directly;
    casting to object dtype and filling only the NaT positions lets NaT keys
    survive pivot_table() without dtype/sort errors, while non-null entries
    stay real Timestamp objects instead of being stringified.
    """
    df = DataFrame(
        {
            "dttm": to_datetime(["2019-01-01", None, "2019-01-03"]),
            "v": [10, 99, 30],
        }
    )
    result = pivot(
        df=df,
        index=["dttm"],
        aggregates={"v": {"operator": "sum"}},
    )
    assert NULL_STRING in result.index, (
        f"Expected '{NULL_STRING}' in pivot index; got {result.index.tolist()}"
    )
    assert result.loc[NULL_STRING, "v"] == 99


def test_pivot_null_index_value_datetime_keeps_non_null_timestamps() -> None:
    """Filling NaT positions in a datetime index must not degrade the other,
    non-null entries to strings -- they should remain real Timestamp values.
    """
    df = DataFrame(
        {
            "dttm": to_datetime(["2019-01-01", None, "2019-01-03"]),
            "v": [10, 99, 30],
        }
    )
    result = pivot(
        df=df,
        index=["dttm"],
        aggregates={"v": {"operator": "sum"}},
    )
    non_null_index_values = [v for v in result.index if v != NULL_STRING]
    assert non_null_index_values, "expected at least one non-null index value"
    assert all(isinstance(v, pd.Timestamp) for v in non_null_index_values), (
        f"Expected non-null index values to remain Timestamps; "
        f"got {[type(v) for v in non_null_index_values]}"
    )


def test_pivot_preserves_null_index_value_datetime_with_columns() -> None:
    """A datetime index column containing NaT/NULL with a columns groupby
    must preserve '<NULL>' in the MultiIndex output without type errors.
    """
    df = DataFrame(
        {
            "dttm": to_datetime(["2019-01-01", None, "2019-01-03"]),
            "col": ["c1", "c1", "c2"],
            "v": [10, 99, 30],
        }
    )
    result = pivot(
        df=df,
        index=["dttm"],
        columns=["col"],
        aggregates={"v": {"operator": "sum"}},
    )
    assert NULL_STRING in result.index, (
        f"Expected '{NULL_STRING}' in pivot index; got {result.index.tolist()}"
    )
    assert result.loc[NULL_STRING, ("v", "c1")] == 99


def test_pivot_preserves_null_index_value_datetime_timezone_aware() -> None:
    """A timezone-aware datetime index containing NaT must preserve '<NULL>'
    without dtype or timezone conversion errors.
    """
    df = DataFrame(
        {
            "dttm": to_datetime(["2019-01-01", None, "2019-01-03"], utc=True),
            "v": [10, 99, 30],
        }
    )
    result = pivot(
        df=df,
        index=["dttm"],
        aggregates={"v": {"operator": "sum"}},
    )
    assert NULL_STRING in result.index, (
        f"Expected '{NULL_STRING}' in pivot index; got {result.index.tolist()}"
    )
    assert result.loc[NULL_STRING, "v"] == 99


def test_pivot_preserves_null_index_value_categorical_already_in_categories() -> None:
    """A categorical index that already has NULL_STRING in its categories
    must not fail or attempt duplicate category insertion and must fill NULLs.
    """
    df = DataFrame(
        {
            "row": pd.Categorical(
                ["r1", None, "r2"], categories=["r1", "r2", NULL_STRING]
            ),
            "v": [10, 99, 30],
        }
    )
    result = pivot(
        df=df,
        index=["row"],
        aggregates={"v": {"operator": "sum"}},
    )
    assert NULL_STRING in result.index, (
        f"Expected '{NULL_STRING}' in pivot index; got {result.index.tolist()}"
    )
    assert result.loc[NULL_STRING, "v"] == 99


def test_pivot_categorical_column_with_null() -> None:
    """A categorical groupby column containing NULL values must add the
    column_fill_value to categories and preserve '<NULL>' in MultiIndex columns.
    """
    df = DataFrame(
        {
            "row": ["r1", "r2", "r3"],
            "col": pd.Categorical(["c1", None, "c2"]),
            "v": [10, 99, 30],
        }
    )
    result = pivot(
        df=df,
        index=["row"],
        columns=["col"],
        aggregates={"v": {"operator": "sum"}},
    )
    assert ("v", NULL_STRING) in result.columns
    assert result.loc["r2", ("v", NULL_STRING)] == 99


def test_pivot_categorical_column_already_in_categories() -> None:
    """A categorical groupby column that already includes the fill value in its
    categories must properly fill NULLs without error.
    """
    df = DataFrame(
        {
            "row": ["r1", "r2", "r3"],
            "col": pd.Categorical(
                ["c1", None, "c2"], categories=["c1", "c2", "CUSTOM_NULL"]
            ),
            "v": [10, 99, 30],
        }
    )
    result = pivot(
        df=df,
        index=["row"],
        columns=["col"],
        column_fill_value="CUSTOM_NULL",
        aggregates={"v": {"operator": "sum"}},
    )
    assert ("v", "CUSTOM_NULL") in result.columns
    assert result.loc["r2", ("v", "CUSTOM_NULL")] == 99


def test_pivot_preserves_null_numeric_index_value() -> None:
    """A numeric index containing NaN must be converted/filled with NULL_STRING
    so that the NaN row is preserved through pivot_table().
    """
    df = DataFrame(
        {
            "num_idx": [1.0, np.nan, 2.0],
            "v": [10, 99, 30],
        }
    )
    result = pivot(
        df=df,
        index=["num_idx"],
        aggregates={"v": {"operator": "sum"}},
    )
    assert NULL_STRING in result.index, (
        f"Expected '{NULL_STRING}' in pivot index; got {result.index.tolist()}"
    )
    assert result.loc[NULL_STRING, "v"] == 99


def test_pivot_categorical_index_without_null_omits_unobserved_bucket() -> None:
    """A categorical index column with no missing values must not gain a
    spurious NULL_STRING category: adding the category unconditionally makes
    pivot_table()'s default observed=False materialize an unobserved
    '<NULL>' group that was never in the input.
    """
    df = DataFrame(
        {
            "row": pd.Categorical(["r1", "r2", "r1"]),
            "v": [10, 20, 30],
        }
    )
    result = pivot(
        df=df,
        index=["row"],
        aggregates={"v": {"operator": "sum"}},
    )
    assert NULL_STRING not in result.index, (
        f"Did not expect '{NULL_STRING}' in pivot index; got {result.index.tolist()}"
    )
    assert sorted(result.index.tolist()) == ["r1", "r2"]


def test_pivot_preserves_null_index_value_nullable_extension_dtype() -> None:
    """A pandas nullable extension dimension (Int64, Float64, boolean, ...)
    containing pd.NA must be preserved as '<NULL>' rather than raising a
    TypeError: filling those masked arrays with a string sentinel is only
    valid after casting to object dtype.
    """
    df = DataFrame(
        {
            "num_idx": pd.array([1, None, 2], dtype="Int64"),
            "v": [10, 99, 30],
        }
    )
    result = pivot(
        df=df,
        index=["num_idx"],
        aggregates={"v": {"operator": "sum"}},
    )
    assert NULL_STRING in result.index, (
        f"Expected '{NULL_STRING}' in pivot index; got {result.index.tolist()}"
    )
    assert result.loc[NULL_STRING, "v"] == 99


# --- NULL vs literal '<NULL>' collision tests -------------------------------
#
# Filling missing dimension values with NULL_STRING must not merge a genuine
# NULL group with a group whose actual stored value is the string '<NULL>'.
# The NULL group keeps the '<NULL>' label (the sentinel the rest of Superset
# uses for a real NULL); the literal string group is escaped with quotes so
# the two groups stay distinct and separately aggregated.


def test_pivot_null_index_does_not_merge_with_literal_null_string() -> None:
    """A NULL index value and a literal '<NULL>' index value are distinct
    groups and must not be summed into a single '<NULL>' row.
    """
    df = DataFrame(
        {
            "region": [None, NULL_STRING],
            "channel": ["x", "x"],
            "sales": [1.0, 100.0],
        }
    )
    result = pivot(
        df=df,
        index=["region"],
        columns=["channel"],
        aggregates={"sales": {"column": "sales", "operator": "sum"}},
    )
    assert sorted(result.index.tolist()) == [f"'{NULL_STRING}'", NULL_STRING]
    assert result.loc[NULL_STRING, ("sales", "x")] == 1.0
    assert result.loc[f"'{NULL_STRING}'", ("sales", "x")] == 100.0


def test_pivot_null_column_does_not_merge_with_literal_null_string() -> None:
    """A NULL series value and a literal '<NULL>' series value at the same
    timestamp are distinct series and must not be averaged into one column.
    """
    df = DataFrame(
        {
            "__timestamp": to_datetime(["2026-01-01", "2026-01-01"]),
            "series": [None, NULL_STRING],
            "sales": [1.0, 100.0],
        }
    )
    result = pivot(
        df=df,
        index=["__timestamp"],
        columns=["series"],
        aggregates={"sales": {"column": "sales", "operator": "mean"}},
    )
    assert sorted(label for _, label in result.columns) == [
        f"'{NULL_STRING}'",
        NULL_STRING,
    ]
    assert result.iloc[0][("sales", NULL_STRING)] == 1.0
    assert result.iloc[0][("sales", f"'{NULL_STRING}'")] == 100.0


def test_pivot_null_escape_avoids_existing_quoted_literal() -> None:
    """Escaping the literal '<NULL>' must not collide with a group that is
    already named "'<NULL>'": the escape is applied again until the label
    is unique among the dimension's values.
    """
    df = DataFrame(
        {
            "region": [None, NULL_STRING, f"'{NULL_STRING}'"],
            "sales": [1.0, 100.0, 1000.0],
        }
    )
    result = pivot(
        df=df,
        index=["region"],
        aggregates={"sales": {"column": "sales", "operator": "sum"}},
    )
    assert sorted(result.index.tolist()) == [
        f"''{NULL_STRING}''",
        f"'{NULL_STRING}'",
        NULL_STRING,
    ]
    assert result.loc[NULL_STRING, "sales"] == 1.0
    assert result.loc[f"''{NULL_STRING}''", "sales"] == 100.0
    assert result.loc[f"'{NULL_STRING}'", "sales"] == 1000.0


def test_pivot_null_categorical_index_does_not_merge_with_literal() -> None:
    """The collision handling must also work for categorical dimensions,
    where '<NULL>' is an existing category with observed rows.
    """
    df = DataFrame(
        {
            "region": pd.Categorical(
                [None, NULL_STRING, "r2"],
                categories=["r2", NULL_STRING],
            ),
            "sales": [1.0, 100.0, 10.0],
        }
    )
    result = pivot(
        df=df,
        index=["region"],
        aggregates={"sales": {"column": "sales", "operator": "sum"}},
    )
    assert result.loc[NULL_STRING, "sales"] == 1.0
    assert result.loc[f"'{NULL_STRING}'", "sales"] == 100.0
    assert result.loc["r2", "sales"] == 10.0


@pytest.mark.parametrize("categorical", [False, True])
@pytest.mark.parametrize("fill_value", ["", None])
def test_pivot_empty_column_fill_value(
    categorical: bool, fill_value: str | None
) -> None:
    values = ["a", None]
    df = DataFrame(
        {
            "row": ["r1", "r1"],
            "col": pd.Categorical(values) if categorical else values,
            "v": [10, 99],
        }
    )
    result = pivot(
        df=df,
        index=["row"],
        columns=["col"],
        aggregates={"v": {"operator": "sum"}},
        column_fill_value=fill_value,
    )
    assert result.loc["r1", ("v", "a")] == 10
    if fill_value is None:
        assert result.columns.tolist() == [("v", "a")]
    else:
        assert result.loc["r1", ("v", "")] == 99


def test_pivot_custom_column_fill_does_not_merge_with_literal() -> None:
    """A custom column_fill_value has the same collision risk as the default
    '<NULL>': a literal value equal to the fill value must stay distinct
    from the NULL group.
    """
    df = DataFrame(
        {
            "row": ["r1", "r1"],
            "col": [None, "CUSTOM_NULL"],
            "sales": [1.0, 100.0],
        }
    )
    result = pivot(
        df=df,
        index=["row"],
        columns=["col"],
        column_fill_value="CUSTOM_NULL",
        aggregates={"sales": {"column": "sales", "operator": "sum"}},
    )
    assert result.loc["r1", ("sales", "CUSTOM_NULL")] == 1.0
    assert result.loc["r1", ("sales", "'CUSTOM_NULL'")] == 100.0


def test_pivot_literal_null_string_without_null_is_unchanged() -> None:
    """Without any NULL in the dimension there is no collision, so a literal
    '<NULL>' value keeps its exact label (no escaping).
    """
    df = DataFrame(
        {
            "region": [NULL_STRING, "r2"],
            "sales": [100.0, 10.0],
        }
    )
    result = pivot(
        df=df,
        index=["region"],
        aggregates={"sales": {"column": "sales", "operator": "sum"}},
    )
    assert sorted(result.index.tolist()) == [NULL_STRING, "r2"]
    assert result.loc[NULL_STRING, "sales"] == 100.0


def test_pivot_two_aggregates_over_same_source_column() -> None:
    """Two aggregates over one source column must both survive the pivot.

    ``aggregates`` maps the output name to its config, so ``total_sales``
    and ``avg_sales`` can both read ``sales`` (the chart-data schema's own
    example does this with ``age_q1``/``age_mean`` over ``age``). Keying
    the pivot's aggfunc by source column collapsed them into a single
    ``sales`` column carrying only the last operator.
    """
    df = DataFrame(
        {
            "cat": ["a", "a", "b", "b"],
            "sales": [10.0, 20.0, 30.0, 40.0],
        }
    )
    result = pivot(
        df=df,
        index=["cat"],
        aggregates={
            "total_sales": {"column": "sales", "operator": "sum"},
            "avg_sales": {"column": "sales", "operator": "mean"},
        },
    )
    assert result.columns.tolist() == ["avg_sales", "total_sales"]
    assert result.loc["a", "total_sales"] == 30.0
    assert result.loc["a", "avg_sales"] == 15.0
    assert result.loc["b", "total_sales"] == 70.0
    assert result.loc["b", "avg_sales"] == 35.0


def test_pivot_two_aggregates_over_same_source_column_with_columns() -> None:
    """Same-source aggregates keep separate metric blocks with ``columns``."""
    df = DataFrame(
        {
            "cat": ["a", "a", "b", "b"],
            "region": ["x", "y", "x", "y"],
            "sales": [10.0, 20.0, 30.0, 40.0],
        }
    )
    result = pivot(
        df=df,
        index=["cat"],
        columns=["region"],
        aggregates={
            "total_sales": {"column": "sales", "operator": "sum"},
            "avg_sales": {"column": "sales", "operator": "mean"},
        },
    )
    assert result.columns.tolist() == [
        ("avg_sales", "x"),
        ("avg_sales", "y"),
        ("total_sales", "x"),
        ("total_sales", "y"),
    ]
    assert result.loc["a", ("total_sales", "x")] == 10.0
    assert result.loc["b", ("avg_sales", "y")] == 40.0


def test_pivot_renamed_aggregate_keeps_output_name() -> None:
    """A single aggregate whose name differs from its source column is
    reported under the aggregate name, not the source column name."""
    df = DataFrame({"cat": ["a", "a", "b"], "sales": [10.0, 20.0, 30.0]})
    result = pivot(
        df=df,
        index=["cat"],
        aggregates={"total_sales": {"column": "sales", "operator": "sum"}},
    )
    assert result.columns.tolist() == ["total_sales"]
    assert result.loc["a", "total_sales"] == 30.0


def test_pivot_same_source_aggregates_with_margins_and_combine() -> None:
    """Margins and ``combine_value_with_metric`` see both same-source
    aggregates under their own names."""
    df = DataFrame(
        {
            "cat": ["a", "a", "b", "b"],
            "region": ["x", "y", "x", "y"],
            "sales": [10.0, 20.0, 30.0, 40.0],
        }
    )
    aggregates = {
        "total_sales": {"column": "sales", "operator": "sum"},
        "avg_sales": {"column": "sales", "operator": "mean"},
    }
    margins = pivot(
        df=df.copy(),
        index=["cat"],
        columns=["region"],
        aggregates=aggregates,
        marginal_distributions=True,
        marginal_distribution_name="All",
    )
    assert set(margins.columns.get_level_values(0)) == {"total_sales", "avg_sales"}
    assert margins.loc["All", ("total_sales", "All")] == 100.0

    combined = pivot(
        df=df.copy(),
        index=["cat"],
        columns=["region"],
        aggregates=aggregates,
        combine_value_with_metric=True,
    )
    assert set(combined.columns.get_level_values(1)) == {"total_sales", "avg_sales"}
    assert combined.loc["a", ("x", "total_sales")] == 10.0


def test_pivot_same_source_aggregates_drop_missing_columns_false() -> None:
    """``drop_missing_columns=False`` keeps both same-source metrics and
    does not resurrect Cartesian-product columns for either."""
    df = DataFrame(
        {
            "cat": ["a", "b"],
            "region": ["x", "y"],
            "sales": [10.0, 30.0],
        }
    )
    result = pivot(
        df=df,
        index=["cat"],
        columns=["region"],
        aggregates={
            "total_sales": {"column": "sales", "operator": "sum"},
            "avg_sales": {"column": "sales", "operator": "mean"},
        },
        drop_missing_columns=False,
    )
    assert result.columns.tolist() == [
        ("avg_sales", "x"),
        ("avg_sales", "y"),
        ("total_sales", "x"),
        ("total_sales", "y"),
    ]


def test_pivot_aggregate_name_taken_by_input_column() -> None:
    """An aggregate named after an unrelated input column still pivots on
    its source column (via a temporary name renamed back afterwards), and
    the caller's frame does not gain the materialised columns."""
    df = DataFrame(
        {
            "cat": ["a", "a", "b"],
            "sales": [10.0, 20.0, 30.0],
            "total_sales": [1.0, 2.0, 3.0],
        }
    )
    result = pivot(
        df=df,
        index=["cat"],
        aggregates={
            "total_sales": {"column": "sales", "operator": "sum"},
            "avg_sales": {"column": "sales", "operator": "mean"},
        },
    )
    assert result.loc["a", "total_sales"] == 30.0
    assert result.loc["a", "avg_sales"] == 15.0
    assert df.columns.tolist() == ["cat", "sales", "total_sales"]
    assert df["total_sales"].tolist() == [1.0, 2.0, 3.0]


def test_pivot_std_var_use_numpy_population_statistics() -> None:
    """Pivot shares the aggregate operator handling, so 'std'/'var' there must
    also give the np.std/np.var (ddof=0) result for [1, 3], not the pandas
    sample statistic (ddof=1).

    The single observation at ("b", "y") matters just as much: under
    ddof=1 it is NaN, which leaves row "b" and column "y" entirely NaN
    and pivot drops both, so a whole group silently disappears from
    the chart. Under ddof=0 it is 0.0 and the row and column stay.
    """
    df = DataFrame({"g": ["a", "a", "b"], "c": ["x", "x", "y"], "v": [1.0, 3.0, 5.0]})
    result = pivot(
        df=df,
        index=["g"],
        columns=["c"],
        aggregates={
            "v_std": {"column": "v", "operator": "std"},
            "v_var": {"column": "v", "operator": "var"},
        },
    )
    assert result.index.tolist() == ["a", "b"]
    assert result.columns.tolist() == [
        ("v_std", "x"),
        ("v_std", "y"),
        ("v_var", "x"),
        ("v_var", "y"),
    ]
    assert result.loc["a", ("v_std", "x")] == 1.0
    assert result.loc["a", ("v_var", "x")] == 1.0
    assert result.loc["b", ("v_std", "y")] == 0.0
    assert result.loc["b", ("v_var", "y")] == 0.0


def _margins_df() -> DataFrame:
    return DataFrame(
        {
            "row": ["A", "A", "B", "B"],
            "col": ["X", "Y", "X", "Y"],
            "m1": [1.0, 2.0, 3.0, 4.0],
            "m2": [10.0, np.nan, 30.0, 40.0],
        }
    )


_MARGINS_AGGREGATES = {
    "m1": {"column": "m1", "operator": "sum"},
    "m2": {"column": "m2", "operator": "sum"},
}


@pytest.mark.parametrize("drop_missing_columns", [True, False])
def test_pivot_margins_ignore_other_metrics_nulls(
    drop_missing_columns: bool,
) -> None:
    """A NULL in one metric must not shrink another metric's totals.

    ``m2`` is NaN at (A, Y). The ``m1`` row total for A is 1 + 2 = 3, the
    ``m1`` column total for Y is 2 + 4 = 6 and the grand total is 10,
    regardless of ``drop_missing_columns``. The margin column must also
    survive ``drop_missing_columns=False``, whose Cartesian-product filter
    previously removed it while keeping the margin row.
    """
    result = pivot(
        df=_margins_df(),
        index=["row"],
        columns=["col"],
        aggregates=_MARGINS_AGGREGATES,
        marginal_distributions=True,
        marginal_distribution_name="All",
        drop_missing_columns=drop_missing_columns,
    )
    assert result.loc["A", ("m1", "All")] == 3.0
    assert result.loc["All", ("m1", "Y")] == 6.0
    assert result.loc["All", ("m1", "All")] == 10.0
    assert result.loc["A", ("m2", "All")] == 10.0
    assert result.loc["All", ("m2", "All")] == 80.0


def test_pivot_margins_default_name() -> None:
    """Omitting the margin name uses the documented ``All`` default instead
    of passing ``None`` through to pandas, which rejects it."""
    result = pivot(
        df=_margins_df(),
        index=["row"],
        columns=["col"],
        aggregates=_MARGINS_AGGREGATES,
        marginal_distributions=True,
    )
    assert result.loc["All", ("m1", "All")] == 10.0


def test_pivot_margins_without_columns_grand_total() -> None:
    """Without column groupings the margin row is the grand total, and a
    NULL in ``m2`` must not shrink the ``m1`` total from 10 to 8."""
    result = pivot(
        df=_margins_df(),
        index=["row"],
        aggregates=_MARGINS_AGGREGATES,
        marginal_distributions=True,
        marginal_distribution_name="All",
    )
    assert result.loc["All", "m1"] == 10.0
    assert result.loc["All", "m2"] == 80.0


def test_pivot_margins_drop_missing_still_drops_all_nan_category() -> None:
    """``drop_missing_columns=True`` with margins still drops a category
    whose entries are all missing, while keeping the margin column."""
    df = DataFrame(
        {
            "row": ["A", "A", "B", "B"],
            "col": ["X", "Y", "X", "Y"],
            "m": [np.nan, 2.0, np.nan, 4.0],
        }
    )
    result = pivot(
        df=df,
        index=["row"],
        columns=["col"],
        aggregates={"m": {"column": "m", "operator": "mean"}},
        marginal_distributions=True,
        marginal_distribution_name="All",
        drop_missing_columns=True,
    )
    assert result.columns.tolist() == [("m", "Y"), ("m", "All")]
    assert result.loc["All", ("m", "All")] == 3.0


@pytest.mark.parametrize("drop_missing_columns", [True, False])
@pytest.mark.parametrize("metric_fill_value", [None, 0])
def test_pivot_margins_sparse_multi_level_groupings(
    drop_missing_columns: bool,
    metric_fill_value: int | None,
) -> None:
    """Margins must not expand sparse multi-level groupings.

    Only (North, A) / (2025, Q1) and (South, B) / (2026, Q2) occur in
    the input, so the result holds exactly those detail rows and
    columns plus the margin row and column — no invented (North, B) or
    (2025, Q2) combinations, with or without zero filling.
    """
    df = DataFrame(
        {
            "region": ["North", "South"],
            "shop": ["A", "B"],
            "year": ["2025", "2026"],
            "quarter": ["Q1", "Q2"],
            "sales": [100.0, 200.0],
        }
    )
    result = pivot(
        df=df,
        index=["region", "shop"],
        columns=["year", "quarter"],
        aggregates={"sales": {"operator": "sum"}},
        marginal_distributions=True,
        marginal_distribution_name="All",
        metric_fill_value=metric_fill_value,
        drop_missing_columns=drop_missing_columns,
    )
    assert result.index.tolist() == [("North", "A"), ("South", "B"), ("All", "")]
    assert result.columns.tolist() == [
        ("sales", "2025", "Q1"),
        ("sales", "2026", "Q2"),
        ("sales", "All", ""),
    ]
    assert result.loc[("North", "A"), ("sales", "All", "")] == 100.0
    assert result.loc[("All", ""), ("sales", "2026", "Q2")] == 200.0
    assert result.loc[("All", ""), ("sales", "All", "")] == 300.0
