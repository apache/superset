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
import re
from datetime import datetime, tzinfo
from typing import Any, Optional, Union

import pandas as pd
from flask_babel import gettext as _
from pandas.tseries.frequencies import to_offset

from superset.exceptions import InvalidPostProcessingError
from superset.utils.pandas_postprocessing.utils import RESAMPLE_METHOD

# Upper bound on the number of rows a resample may project. ``rule`` arrives
# through the post-processing ``options`` dict, which is not schema-validated;
# without a cap, upsampling a multi-day span to e.g. ``1ns`` projects ~1e14
# rows from a single request.
MAX_RESAMPLE_ROWS = 1_000_000

TimeBound = Union[datetime, str]

# Frequency aliases that pandas deprecated in 2.2 and removed in 3.0, mapped to
# their replacements. Saved charts and the Resample control carry the legacy
# forms (``1T``, ``1H``, ``1M``, ``1AS``, ``1A``), so they are translated before
# reaching pandas. Keys are case-sensitive, so valid aliases such as ``MS``,
# ``ME`` or ``min`` are never mistaken for a legacy one.
LEGACY_FREQ_ALIASES = {
    "T": "min",
    "H": "h",
    "S": "s",
    "L": "ms",
    "U": "us",
    "N": "ns",
    "BH": "bh",
    "CBH": "cbh",
    "M": "ME",
    "BM": "BME",
    "CBM": "CBME",
    "SM": "SME",
    "Q": "QE",
    "BQ": "BQE",
    "A": "YE",
    "Y": "YE",
    "BA": "BYE",
    "BY": "BYE",
    "AS": "YS",
    "BAS": "BYS",
}

# one term of a rule: optional sign and (possibly decimal) multiplier, the unit,
# then an optional ``-ANCHOR`` suffix (``2A-DEC``, ``Q-JAN``, ``SM-15``). A
# compound rule such as ``1H30T`` is a sequence of terms.
_FREQ_TERM_PATTERN = re.compile(
    r"(?P<multiplier>\s*[+-]?(?:(?:\d+(?:\.\d*)?|\.\d+)\s*)?)"
    r"(?P<unit>[A-Za-z]+)"
    r"(?P<anchor>-[A-Za-z0-9]+)?"
)


def _is_valid_rule(rule: str) -> bool:
    try:
        to_offset(rule)
    except (TypeError, ValueError):
        return False
    return True


def _normalize_unit(unit: str) -> str:
    """
    Return the pandas 3 name of a single frequency unit.

    pandas 2 matched units case-insensitively as a fallback (``15t``, ``1m``,
    ``1Ms``), so the candidates mirror its lookup order: the unit itself, its
    legacy replacement, the lowercase form (``Ms`` is milliseconds), then the
    legacy replacement or uppercase form of the uppercased unit (``m`` is month
    end, ``qs`` is quarter start).
    """
    candidates = (
        unit,
        LEGACY_FREQ_ALIASES.get(unit),
        unit.lower(),
        LEGACY_FREQ_ALIASES.get(unit.upper()),
        unit.upper(),
    )
    for candidate in candidates:
        if candidate and _is_valid_rule(candidate):
            return candidate
    return unit


def normalize_resample_rule(rule: str) -> str:
    """
    Translate legacy pandas frequency aliases into their pandas 3 names.

    Each unit of the rule is translated on its own, keeping its multiplier
    (including decimal ones) and any anchor suffix: ``2A-DEC`` becomes
    ``2YE-DEC``, ``1H30T`` becomes ``1h30min``, ``1.5H`` becomes ``1.5h`` and
    ``15t`` becomes ``15min``; anchors are uppercased (``Q-jan`` becomes
    ``QE-JAN``). A rule pandas already accepts is returned unchanged, and so is
    one the translation cannot make valid, so pandas reports the rule as it was
    written.

    :param rule: A pandas offset alias, e.g. ``1T`` or ``1MS``.
    :return: The equivalent rule pandas 3 accepts.
    """
    if not isinstance(rule, str) or _is_valid_rule(rule):
        return rule
    # match the terms back to back and stop at the first gap, so the parse
    # stays linear in the length of the rule
    end = len(rule.rstrip())
    pos = 0
    parts: list[str] = []
    while pos < end:
        term = _FREQ_TERM_PATTERN.match(rule, pos, end)
        if term is None:
            # not a plain sequence of terms
            return rule
        parts.append(
            f"{term.group('multiplier')}"
            f"{_normalize_unit(term.group('unit'))}"
            # pandas 2 also read anchors case-insensitively (``Q-jan``)
            f"{(term.group('anchor') or '').upper()}"
        )
        pos = term.end()
    normalized = "".join(parts) + rule[end:]
    return normalized if _is_valid_rule(normalized) else rule


def _coerce_bound(
    value: Optional[TimeBound], tz: Optional[tzinfo]
) -> Optional[pd.Timestamp]:
    """
    Normalize a time range boundary into a ``Timestamp`` comparable with the index.

    :param value: Boundary as a datetime or a parseable string.
    :param tz: Timezone of the DataFrame index, if any.
    :return: Timestamp aligned with the index timezone awareness, or None.
    :raises InvalidPostProcessingError: If the boundary cannot be parsed.
    """
    if value is None:
        return None
    try:
        timestamp = pd.Timestamp(value)
    except (TypeError, ValueError) as ex:
        raise InvalidPostProcessingError(
            _("Invalid time range boundary for resample: %(value)s", value=value)
        ) from ex

    if timestamp.tzinfo is None:
        return timestamp if tz is None else timestamp.tz_localize(tz)
    # an index and a boundary in different timezones would append into an
    # object-dtype index that ``resample`` cannot bin
    return timestamp.tz_convert(None) if tz is None else timestamp.tz_convert(tz)


# Pandas's ``TimeGrouper`` defaults to ``closed="right", label="right"`` for
# these rule codes and places bin edges at midnight of the period-ending day.
# Subtracting 1 ns from an exclusive ``time_range_end`` leaves the anchor at
# ``23:59:59.999999999``, which spills past that midnight edge into the next
# period.
_RIGHT_CLOSED_END_RULES = frozenset({"ME", "QE", "YE", "W", "BME", "BQE", "BYE"})
_BUSINESS_END_RULES = frozenset({"BME", "BQE", "BYE"})


def _end_anchor(time_range_end: pd.Timestamp, rule: str) -> pd.Timestamp:
    """
    Compute the last timestamp belonging to an exclusive ``time_range_end``.

    For left-closed rules (``D``, ``h``, ``MS``, …) subtracting 1 ns stays inside
    the final bucket. For right-closed end-anchored rules, normalize to midnight
    so the anchor sits on the final period edge instead of spilling past it, and
    roll business period-end rules back past trailing weekend days.
    """
    last_instant = time_range_end - pd.Timedelta(1, unit="ns")
    try:
        offset = to_offset(rule)
    except (TypeError, ValueError) as ex:
        raise InvalidPostProcessingError(
            _("Invalid resample rule: %(rule)s", rule=rule)
        ) from ex
    if (base_rule := offset.rule_code.partition("-")[0]) in _RIGHT_CLOSED_END_RULES:
        last_instant = last_instant.normalize()
        if base_rule in _BUSINESS_END_RULES:
            # pylint: disable=consider-using-transaction
            business_day = pd.offsets.BusinessDay().rollback(last_instant)
            # A weekend that opens a new month still belongs to that month
            if business_day.month == last_instant.month:
                last_instant = business_day
    return last_instant


def _pad_to_time_range(
    df: pd.DataFrame,
    time_range_start: Optional[pd.Timestamp],
    time_range_end: Optional[pd.Timestamp],
    rule: str,
) -> pd.DataFrame:
    """
    Add empty rows at the edges of the target period.

    ``DataFrame.resample`` derives its bins from the first and last index entries,
    so a series that only covers part of the requested time range is only filled
    between its own extremes. Anchoring the index to the boundaries of the period
    makes pandas emit buckets for the whole period instead.

    :param df: DataFrame with a DatetimeIndex.
    :param time_range_start: Inclusive lower boundary of the period.
    :param time_range_end: Exclusive upper boundary of the period.
    :param rule: Normalized pandas resample rule.
    :return: DataFrame whose index spans the target period.
    """
    index = df.index
    anchors = []

    if time_range_start is not None and (index.empty or time_range_start < index.min()):
        anchors.append(time_range_start)

    if time_range_end is not None:
        # the upper boundary of a Superset time range is exclusive, so anchor on
        # the last instant that still belongs to the period
        last_instant = _end_anchor(time_range_end, rule)
        if (index.empty or last_instant > index.max()) and (
            time_range_start is None or last_instant > time_range_start
        ):
            anchors.append(last_instant)

    if not anchors:
        return df

    # `copy` detaches the empty slice from the index engine of `df`, which would
    # otherwise refuse to reindex whenever `df` holds duplicate timestamps
    padding = df.iloc[:0].copy().reindex(pd.DatetimeIndex(anchors, name=index.name))
    return pd.concat([df, padding]).sort_index(kind="stable")


def _period_freq_for_offset(offset: Any) -> str:
    """
    Map a DatetimeIndex/resample offset to a Period frequency string.

    Resample uses anchors like ``MS`` / ``QE`` / ``YE``, but ``Timestamp.to_period``
    only accepts the Period forms ``M`` / ``Q`` / ``Y`` (and similarly for week).
    Leading multipliers (``2MS``, ``3QE``) are stripped here; ``offset.n`` is applied
    when converting the Period delta into a bin count.
    """
    # ``2QE-DEC``, ``2W-SUN``, ``QS-JAN`` → optional digits + unit [+ anchor]
    head, _, tail = offset.freqstr.partition("-")
    unit = head.lstrip("0123456789") or head
    alias = {
        "MS": "M",
        "ME": "M",
        "QS": "Q",
        "QE": "Q",
        "YS": "Y",
        "YE": "Y",
        "AS": "Y",
        "A": "Y",
    }.get(unit)
    if alias is not None:
        return alias
    return f"{unit}-{tail}" if tail else unit


def _estimate_projected_rows(start: pd.Timestamp, end: pd.Timestamp, rule: str) -> int:
    """
    Estimate how many bins ``resample(rule)`` would produce between two bounds.

    Fixed-duration rules use Timedelta arithmetic plus a +2 alignment margin
    (pandas may snap bins outside the observed span). Calendar frequencies
    (month, quarter, year, …) have no fixed Timedelta; those are estimated via
    Period arithmetic (or a day-span upper bound) so the DoS cap still applies
    without materializing a DatetimeIndex.
    """
    if end < start:
        return 0
    offset = to_offset(rule)
    try:
        nanos = offset.nanos
    except ValueError:
        # Non-fixed frequencies: never build a ``date_range`` just to count bins.
        try:
            period_freq = _period_freq_for_offset(offset)
            delta = end.to_period(period_freq) - start.to_period(period_freq)
            # Modern pandas returns an offset (``MonthEnd(n=…)``); older versions
            # returned a plain int. ``.n`` is the shared bin count either way.
            count = int(getattr(delta, "n", delta))
            step = max(int(getattr(offset, "n", 1) or 1), 1)
            return count // step + 1
        except (TypeError, ValueError):
            # Remaining non-fixed freqs (e.g. some business calendars): a day
            # count is a safe upper bound for day-or-coarser bins and stays O(1).
            return max((end - start).days, 0) + 1
    if nanos <= 0:
        return 0
    # pandas snaps the first resample bin to the nearest frequency multiple at
    # or before the observed span (and may extend the last bin similarly), so
    # the actual bin count can exceed a naive span/step projection by one. Add
    # a margin so the check cannot under-count due to that alignment.
    return int((end - start) / pd.Timedelta(nanoseconds=nanos)) + 2


def _validate_projected_rows(start: pd.Timestamp, end: pd.Timestamp, rule: str) -> None:
    try:
        projected_rows = _estimate_projected_rows(start, end, rule)
    except (TypeError, ValueError) as ex:
        raise InvalidPostProcessingError(
            _("Invalid resample rule: %(rule)s", rule=rule)
        ) from ex
    if projected_rows > MAX_RESAMPLE_ROWS:
        raise InvalidPostProcessingError(
            _(
                "Resample rule would project %(rows)s rows, "
                "exceeding the limit of %(max)s rows",
                rows=projected_rows,
                max=MAX_RESAMPLE_ROWS,
            )
        )


def _nullable_integers_to_float(df: pd.DataFrame) -> pd.DataFrame:
    """
    Return ``df`` with nullable (masked or Arrow) integer columns as ``Float64``.

    These columns cannot hold the fractions that interpolation writes. NumPy integer
    columns are left alone: they upcast on their own, and stay exact when there is
    nothing to fill.
    """
    df = df.copy(deep=False)
    # by position: column labels can be None or repeated
    for position, dtype in enumerate(df.dtypes):
        if pd.api.types.is_extension_array_dtype(dtype) and dtype.kind in "iu":
            df.isetitem(position, df.iloc[:, position].astype("Float64"))
    return df


def _blank_all_null_sum_bins(
    summed: pd.DataFrame, raw_df: pd.DataFrame, rule: str
) -> pd.DataFrame:
    """
    Blank sum bins whose rows are all NULL back out to null.

    Pandas ``Resampler.sum`` defaults to ``min_count=0``, so a bin holding
    rows whose metric is entirely NULL reports ``0.0`` -- indistinguishable
    from a measured zero, and not what SQL ``SUM`` over only NULLs returns.
    The aggregate operator already blanks all-null groups for this reason;
    resample keeps its zero-fill only for bins with no rows at all (gaps and
    the synthetic time-range padding anchors), which is the convention the
    empty-frame expansion documents.

    :param summed: Result of ``df.resample(rule).sum()`` on the padded frame.
    :param raw_df: Frame before time-range padding, so padding anchors are
        not mistaken for real all-NULL rows.
    :param rule: Normalized pandas resample rule.
    :return: ``summed`` with all-NULL bins blanked per column.
    """
    if raw_df.empty or summed.empty:
        return summed
    resampler = raw_df.resample(rule)
    # ``count`` is the non-null tally per column; ``size`` is the row tally.
    # Bins the padding added are absent here and reindex to zero rows, so
    # they keep their zero-fill.
    counts = resampler.count().reindex(summed.index, fill_value=0)
    rows = resampler.size().reindex(summed.index, fill_value=0)
    if counts.shape != summed.shape:
        return summed
    all_null = (rows.to_numpy() > 0)[:, None] & (counts.to_numpy() == 0)
    if not all_null.any():
        return summed
    # Positional mask: column labels may repeat after a pivot, and ``where``
    # with an ndarray keeps each column's dtype (``Int64`` blanks to ``<NA>``).
    return summed.where(~all_null)


def resample(  # pylint: disable=too-many-arguments
    df: pd.DataFrame,
    rule: str,
    method: str,
    fill_value: Optional[Union[float, int]] = None,
    time_range_start: Optional[TimeBound] = None,
    time_range_end: Optional[TimeBound] = None,
) -> pd.DataFrame:
    """
    support upsampling in resample

    Note: If a query returns 0 rows, Superset's primary execution path in
    ``helpers.py`` skips ``exec_post_processing`` entirely. While ``resample``
    is fully equipped to expand empty DataFrames when given explicit bounds,
    zero-row query results will be returned as empty frames by upstream engine
    behavior.

    Projected row count is capped by ``MAX_RESAMPLE_ROWS`` (including calendar
    frequencies such as month/quarter/year).

    Linear interpolation uses dated observations only. Undated rows never anchor
    the line. Numeric series with off-grid observations are weighted by elapsed
    time; other series keep evenly spaced periods.

    :param df: DataFrame to resample.
    :param rule: The offset string representing target conversion.
    :param method: How to fill the NaN value after resample.
    :param fill_value: What values do fill missing.
    :param time_range_start: Inclusive start of the period to cover. When set, the
                             result is padded so it starts at the beginning of the
                             period even if the data starts later. An empty
                             DataFrame with a DatetimeIndex is expanded into
                             zero-filled buckets across the period.
    :param time_range_end: Exclusive end of the period to cover. When set, the
                           result is padded so it ends at the end of the period
                           even if the data ends earlier.
    :return: DataFrame after resample
    :raises InvalidPostProcessingError: If the request in incorrect
    """
    if not isinstance(df.index, pd.DatetimeIndex):
        raise InvalidPostProcessingError(_("Resample operation requires DatetimeIndex"))
    if method not in RESAMPLE_METHOD:
        raise InvalidPostProcessingError(
            _("Resample method should be in ") + ", ".join(RESAMPLE_METHOD) + "."
        )

    rule = normalize_resample_rule(rule)
    tz = df.index.tz
    raw_df = df
    df = _pad_to_time_range(
        df,
        _coerce_bound(time_range_start, tz),
        _coerce_bound(time_range_end, tz),
        rule,
    )
    # An empty frame with no time-range anchors has nothing to bin. Returning
    # early keeps the DatetimeIndex intact; ``resample`` on a zero-length index
    # would otherwise degrade it to an object Index.
    if df.empty:
        return df

    _validate_projected_rows(df.index.min(), df.index.max(), rule)

    if method == "asfreq" and fill_value is not None:
        # fill_value only makes sense for numeric (metric) columns; a non-numeric
        # (dimension/label) column has no meaningful "zero" and, since pandas 3.0
        # enforces per-column dtype purity, writing a number into a string column
        # now raises instead of silently coercing.
        _df = df.resample(rule).asfreq()
        numeric_cols = _df.select_dtypes(include="number").columns
        _df[numeric_cols] = _df[numeric_cols].fillna(fill_value)
    elif method == "linear":
        # interpolate() only supports numeric dtypes; leave non-numeric columns
        # as the NaN that resample's upsampling introduced for them.
        df = _nullable_integers_to_float(df)
        resampled = df.resample(rule).asfreq()
        _df = resampled.copy()
        numeric_cols = resampled.select_dtypes(include="number").columns
        # limit_area="inside" keeps interpolation between known points only;
        # the pandas default also flat-fills after the last valid value,
        # which is the separate "ffill" method's job.
        # An undated row stays in the output, but never anchors the line.
        is_dated = resampled.index.notna()
        _df.loc[is_dated, numeric_cols] = resampled.loc[
            is_dated, numeric_cols
        ].interpolate(limit_area="inside")
        # asfreq drops off-grid observations, which must still anchor interpolation.
        # Only the columns that have one are weighted by time: the others keep
        # evenly spaced periods (months differ in length), and a series doesn't
        # change when another one is added. pandas can't time-weight durations.
        off_grid = raw_df.loc[
            raw_df.index.notna() & ~raw_df.index.isin(resampled.index), numeric_cols
        ].select_dtypes(exclude="timedelta")
        anchored = off_grid.columns[off_grid.notna().any()]
        if len(anchored):
            # method="time" cannot handle NaT, which a NULL timestamp leaves
            # in the index, so only the dated rows are interpolated
            dated = df.loc[df.index.notna(), anchored]
            grid = resampled.index[resampled.index.notna()]
            _df.loc[_df.index.notna(), anchored] = (
                dated.reindex(dated.index.union(grid))
                .interpolate(method="time", limit_area="inside")
                .reindex(grid)
            )
    elif method == "ffill" and not raw_df.empty:
        # Forward-fill real observations onto the padded bin edges so a
        # synthetic NaN end anchor sitting on a period edge (e.g. ``2024-01-31``
        # for ``1ME``) cannot shadow the last real value in that period.
        target_index = df.resample(rule).asfreq().index
        _df = (
            raw_df.sort_index(kind="stable")
            .reindex(target_index, method="ffill")
            .ffill()
        )
    else:
        _df = getattr(df.resample(rule), method)()
        if method == "sum":
            _df = _blank_all_null_sum_bins(_df, raw_df, rule)
        if method in ("ffill", "bfill"):
            _df = getattr(_df, method)()
    return _df
