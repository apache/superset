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
"""
Partition filter mirroring inside ``ExploreMixin.get_sqla_query``.

The probe that resolves ``T(v)`` against the engine is stubbed throughout; what
these tests pin down is *which* predicates get mirrored and with what values,
which is where the correctness argument lives.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import date, datetime, timezone
from importlib.util import find_spec
from pathlib import Path
from typing import Any, cast, NamedTuple
from unittest.mock import MagicMock, patch

import pandas as pd
import pytest
import sqlalchemy as sa
from flask import Flask
from sqlglot import exp

from superset.common.db_query_status import QueryStatus
from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn
from superset.connectors.sqla.partition_mapping import RawProbeValue
from superset.db_engine_specs.clickhouse import ClickHouseEngineSpec
from superset.db_engine_specs.exceptions import (
    SupersetDBAPIOperationalError,
    SupersetDBAPIProgrammingError,
)
from superset.db_engine_specs.presto import PrestoEngineSpec
from superset.db_engine_specs.sqlite import SqliteEngineSpec
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import (
    QueryObjectValidationError,
    SupersetDisallowedSQLFunctionException,
    SupersetDisallowedSQLTableException,
    SupersetSecurityException,
    SupersetTimeoutException,
)
from superset.models.core import Database
from superset.models.helpers import ExploreMixin, LiteralResolution
from superset.sql.parse import SQLStatement
from superset.superset_typing import QueryObjectDict
from superset.utils import json
from superset.utils.core import FilterOperator

pytestmark = pytest.mark.usefixtures("sqlite_supports_partition_filter_mapping")


PARTITION_MAPPING = "superset.connectors.sqla.partition_mapping"
PROBE = f"{PARTITION_MAPPING}.evaluate_transform"


@pytest.fixture(autouse=True)
def enable_partition_filter_mapping(app: Flask) -> Any:
    app.config["DEFAULT_FEATURE_FLAGS"]["PARTITION_FILTER_MAPPING"] = True
    yield
    del app.config["DEFAULT_FEATURE_FLAGS"]["PARTITION_FILTER_MAPPING"]


def _table(
    *,
    transform: str = "unix_timestamp(:value)",
    monotonic: bool = True,
    partition_column: str | None = "dt_epoch",
    mapped_column: str = "event_time",
    partition_mapped_column: str | None = None,
    main_dttm_col: str | None = "event_time",
) -> SqlaTable:
    database = Database(database_name="test_db", sqlalchemy_uri="sqlite://")
    columns = [
        TableColumn(column_name="event_time", is_dttm=True, type="TIMESTAMP"),
        TableColumn(column_name="other_time", is_dttm=True, type="TIMESTAMP"),
        TableColumn(column_name="dt_epoch", type="BIGINT"),
        TableColumn(column_name="country", type="VARCHAR"),
        TableColumn(column_name="region_key", type="VARCHAR"),
    ]
    table = SqlaTable(
        table_name="web_events",
        database=database,
        schema=None,
        main_dttm_col=main_dttm_col,
        columns=columns,
        metrics=[SqlMetric(metric_name="hits", expression="COUNT(*)")],
    )
    table.partition_column = partition_column
    table.partition_mapped_column = partition_mapped_column
    for column in columns:
        if column.column_name == mapped_column:
            column.partition_value_transform = transform
            column.partition_transform_is_monotonic = monotonic
    return table


def _mapped_date_table() -> SqlaTable:
    """
    A dataset whose mapped column is a ``DATE``.

    That is the type whose literal an engine resolves to a bare day, which is
    what the resolution reasoning is about; `_rendering_dates_like_presto` is
    what makes this table's spec answer that way.
    """
    table = _table(mapped_column="event_date", main_dttm_col="event_date")
    table.columns.append(
        TableColumn(column_name="event_date", is_dttm=True, type="DATE")
    )
    table.columns[-1].partition_value_transform = "unix_timestamp(:value)"
    table.columns[-1].partition_transform_is_monotonic = True
    return table


def _rendering_dates_like_presto(table: SqlaTable) -> Any:
    """
    Make the dataset's engine spec render a bound the way Presto does.

    `Database.db_engine_spec` is a derived property, so the spec cannot be
    swapped wholesale; delegating `convert_dttm` keeps the test tied to the real
    spec rather than to a hand-copied format string. Presto's DATE branch is
    `DATE '{dttm.date().isoformat()}'`, which Trino, BigQuery and some two dozen
    others share.
    """
    return patch.object(
        table.database.db_engine_spec,
        "convert_dttm",
        classmethod(
            lambda cls, target_type, dttm, db_extra=None: PrestoEngineSpec.convert_dttm(
                target_type, dttm, db_extra=db_extra
            )
        ),
    )


def _query_obj(**kwargs: Any) -> dict[str, Any]:
    """A minimal chart query grouping by ``country``, overridden by ``kwargs``."""
    defaults: dict[str, Any] = {
        "columns": ["country"],
        "metrics": [],
        "orderby": [],
        "extras": {},
        "filter": [],
        "granularity": None,
        "is_timeseries": False,
    }
    defaults.update(kwargs)
    return defaults


def _query(table: SqlaTable, **kwargs: Any) -> str:
    result = table.get_sqla_query(**_query_obj(**kwargs))
    return str(
        result.sqla_query.compile(compile_kwargs={"literal_binds": True})
    ).replace("\n", " ")


# ---------------------------------------------------------------------------
# The safe operators
# ---------------------------------------------------------------------------


def test_equality_filter_mirrors_onto_the_partition_column(app: Flask) -> None:
    table = _table(
        transform="lower(:value)",
        monotonic=False,
        mapped_column="country",
        partition_mapped_column="country",
        partition_column="region_key",
    )

    with app.app_context():
        with patch(PROBE, return_value=["us"]):
            sql = _query(
                table,
                filter=[
                    {"col": "country", "op": FilterOperator.EQUALS.value, "val": "US"}
                ],
            )

    assert "region_key = 'us'" in sql
    assert "country = 'US'" in sql


def _with_date_partition_column(table: SqlaTable) -> SqlaTable:
    """Re-point the mapping's partition column at a ``DATE`` column."""
    table.columns.append(
        TableColumn(column_name="part_date", is_dttm=True, type="DATE")
    )
    table.partition_column = "part_date"
    return table


def test_ordinary_text_does_not_mirror_onto_a_temporal_partition_column(
    app: Flask,
) -> None:
    """
    `lower(:value)` on a `VARCHAR` mapped column answers with text, and a
    temporal partition column admits text -- a day key is legitimately text.
    But it admitted *any* text: `country = 'US'` probed to `'us'` and emitted
    `part_date = 'us'`, which PostgreSQL refuses as a date. By then the mirror
    is in the statement, so a chart that worked before the mapping returned an
    error rather than losing its pruning. The preview called it valid.
    """
    table = _with_date_partition_column(
        _table(
            transform="lower(:value)",
            monotonic=False,
            mapped_column="country",
            partition_mapped_column="country",
        )
    )

    with app.app_context():
        with patch(PROBE, return_value=["us"]):
            sql = _query(
                table,
                filter=[
                    {"col": "country", "op": FilterOperator.EQUALS.value, "val": "US"}
                ],
            )

    assert "part_date" not in sql
    assert "country = 'US'" in sql


def test_a_text_column_s_bound_is_not_rounded_as_though_it_were_temporal(
    app: Flask,
) -> None:
    """
    SQLite's `convert_dttm` renders for `types.String` as well as the date
    types, so a VARCHAR mapped column read as second-resolution -- and a filter
    value that merely *looks* like an instant had its bound rounded as though
    the engine had truncated it.

    On a VARCHAR `country` mapped onto VARCHAR `region_key` by `:value`,
    `country < '2026-07-06T10:08:11.500000'` was mirrored as
    `region_key <= '2026-07-06 10:08:12.000000'`. A space sorts before `T`, so a
    row holding `2026-07-06T09:00:00` -- which the filter keeps -- fell outside
    the mirror and was dropped.

    `_column_literal_resolution` already guarded on `is_dttm` and said in its
    docstring that the per-instant callers never met this case. They do: the
    value parses as an instant while the column is still text.
    """
    table = _table(
        transform=":value",
        monotonic=True,
        mapped_column="country",
        partition_mapped_column="country",
        partition_column="region_key",
    )

    with app.app_context():
        with patch(PROBE, return_value=["2026-07-06T10:08:11.500000"]) as probe:
            _query(
                table,
                filter=[
                    {
                        "col": "country",
                        "op": FilterOperator.LESS_THAN.value,
                        "val": "2026-07-06T10:08:11.500000",
                    }
                ],
            )

    # Handed through untouched: no rounding, and no seconds-shaped rewrite.
    assert probe.call_args.args[-1] == ["2026-07-06T10:08:11.500000"]


def test_an_iso_string_on_a_text_column_flagged_temporal_is_probed_verbatim(
    app: Flask,
) -> None:
    """
    `is_dttm` can mark a column stored as text, and there the engine compares
    the text with the text: nothing is cast to an instant, so the probe has to
    see the string exactly as the filter carries it. Read as temporal, the
    equality would reach the probe as a `datetime` and answer in another
    spelling than the rows hold.
    """
    table = _table(
        transform=":value",
        monotonic=True,
        mapped_column="country",
        partition_mapped_column="country",
        partition_column="region_key",
    )
    next(c for c in table.columns if c.column_name == "country").is_dttm = True

    with app.app_context():
        with patch(PROBE, return_value=["2026-07-06T10:08:11"]) as probe:
            _query(
                table,
                filter=[
                    {
                        "col": "country",
                        "op": FilterOperator.EQUALS.value,
                        "val": "2026-07-06T10:08:11",
                    }
                ],
            )

    assert probe.call_args.args[-1] == ["2026-07-06T10:08:11"]


def test_a_day_key_still_mirrors_onto_a_temporal_partition_column(
    app: Flask,
) -> None:
    """
    The narrowing above must not cost the case the text admission exists for:
    `to_char(:value, 'YYYYMMDD')` answers with a day key, which PostgreSQL
    reads as a date and so declares in `temporal_literal_formats`.

    Its sibling `test_a_day_key_still_mirrors_onto_a_text_partition_column`
    covers the same transform onto a *text* key, which is the other axis --
    that one is about `GenericDataType.STRING` and never reached this gate.
    """
    table = _with_date_partition_column(
        _table(
            transform="to_char(:value, 'YYYYMMDD')",
            monotonic=False,
            mapped_column="country",
            partition_mapped_column="country",
        )
    )

    with app.app_context():
        with patch.object(SqliteEngineSpec, "temporal_literal_formats", ("%Y%m%d",)):
            with patch(PROBE, return_value=["20260101"]):
                sql = _query(
                    table,
                    filter=[
                        {
                            "col": "country",
                            "op": FilterOperator.EQUALS.value,
                            "val": "US",
                        }
                    ],
                )

    assert "part_date = '20260101'" in sql


def test_a_day_key_declines_where_the_engine_has_not_claimed_it(
    app: Flask,
) -> None:
    """
    BigQuery coerces a STRING literal to `DATE` only in the canonical
    `YYYY-MM-DD` form and Trino wants an explicit cast, so `part_date =
    '20260101'` fails the whole chart there rather than merely losing its
    pruning. An engine that has not declared the format declines instead.
    """
    table = _with_date_partition_column(
        _table(
            transform="to_char(:value, 'YYYYMMDD')",
            monotonic=False,
            mapped_column="country",
            partition_mapped_column="country",
        )
    )

    assert SqliteEngineSpec.temporal_literal_formats == ()

    with app.app_context():
        with patch(PROBE, return_value=["20260101"]):
            sql = _query(
                table,
                filter=[
                    {"col": "country", "op": FilterOperator.EQUALS.value, "val": "US"}
                ],
            )

    assert "part_date" not in sql


def test_in_filter_mirrors_element_wise(app: Flask) -> None:
    table = _table(
        transform="lower(:value)",
        monotonic=False,
        mapped_column="country",
        partition_mapped_column="country",
        partition_column="region_key",
    )

    with app.app_context():
        with patch(PROBE, return_value=["us", "ca"]):
            sql = _query(
                table,
                filter=[
                    {
                        "col": "country",
                        "op": FilterOperator.IN.value,
                        "val": ["US", "CA"],
                    }
                ],
            )

    assert "region_key IN ('us', 'ca')" in sql


def test_time_range_mirrors_both_bounds(app: Flask) -> None:
    """
    The Explore time range is the most important operator in the feature, and it
    is a range operator -- so it only mirrors on a declared-monotonic transform.
    """
    table = _table()

    with app.app_context():
        with patch(PROBE, return_value=[1767225600, 1769904000]):
            sql = _query(
                table,
                granularity="event_time",
                from_dttm=datetime(2026, 1, 1),
                to_dttm=datetime(2026, 2, 1),
            )

    assert "dt_epoch >= 1767225600" in sql
    assert "dt_epoch <= 1769904000" in sql


def test_temporal_range_filter_mirrors_both_bounds(app: Flask) -> None:
    table = _table()

    with app.app_context():
        with patch(PROBE, return_value=[1767225600, 1769904000]):
            sql = _query(
                table,
                filter=[
                    {
                        "col": "event_time",
                        "op": FilterOperator.TEMPORAL_RANGE.value,
                        "val": "2026-01-01 : 2026-02-01",
                    }
                ],
            )

    assert "dt_epoch >= 1767225600" in sql
    assert "dt_epoch <= 1769904000" in sql


@pytest.mark.parametrize(
    "operator,expected",
    [
        (FilterOperator.GREATER_THAN, "dt_epoch >= 1767225600"),
        (FilterOperator.GREATER_THAN_OR_EQUALS, "dt_epoch >= 1767225600"),
        (FilterOperator.LESS_THAN, "dt_epoch <= 1767225600"),
        (FilterOperator.LESS_THAN_OR_EQUALS, "dt_epoch <= 1767225600"),
    ],
)
def test_strict_range_operators_mirror_non_strictly(
    app: Flask, operator: FilterOperator, expected: str
) -> None:
    """
    The direction is preserved; the strictness is not. "Preserves ordering"
    means non-decreasing, so `col < v` only implies `T(col) <= T(v)` -- a
    strict mirror would drop the rows a bucketing transform puts at the
    boundary. The non-strict mirror reads one extra partition, and the original
    filter is still there to exclude whatever it admits.
    """
    table = _table()

    with app.app_context():
        with patch(PROBE, return_value=[1767225600]):
            sql = _query(
                table,
                filter=[
                    {
                        "col": "event_time",
                        "op": operator.value,
                        "val": "2026-01-01 00:00:00",
                    }
                ],
            )

    assert expected in sql


def test_a_bucketing_transform_keeps_the_boundary_bucket(app: Flask) -> None:
    """
    A day key is monotonic but not *strictly* so: every instant in a day
    maps to one value, so an upper bound at `2026-07-06 12:00` and a row at
    `2026-07-06 06:00` share the bucket `20260706`. Mirroring that bound
    strictly prunes the bucket the row is in and drops it from the chart --
    silently, with the pruning glyph still promising only a speed-up.
    """
    table = _table(
        transform="to_char(:value, 'YYYYMMDD')",
        partition_column="region_key",
    )

    with app.app_context():
        with patch(PROBE, return_value=["20260705", "20260706"]):
            sql = _query(
                table,
                granularity="event_time",
                from_dttm=datetime(2026, 7, 5),
                to_dttm=datetime(2026, 7, 6, 12, 0),
            )

    assert "region_key >= '20260705'" in sql
    assert "region_key <= '20260706'" in sql


def test_an_intraday_strict_pair_does_not_mirror_to_an_empty_range(
    app: Flask,
) -> None:
    """
    The zero-instead-of-nine case. `event_time > '2026-07-05 06:00'` plus
    `event_time < '2026-07-06 00:00'` is an ordinary pair of ad-hoc filters, and
    under a day key the bounds land in adjacent buckets. Mirrored strictly it
    reads `day_key > '20260705' AND day_key < '20260706'`, which is empty by
    construction whatever the table holds -- so the chart returns nothing while
    SQL Lab returns the real rows.
    """
    table = _table(
        transform="to_char(:value, 'YYYYMMDD')",
        partition_column="region_key",
    )

    with app.app_context():
        with patch(PROBE, return_value=["20260705", "20260706"]):
            sql = _query(
                table,
                filter=[
                    {
                        "col": "event_time",
                        "op": FilterOperator.GREATER_THAN.value,
                        "val": "2026-07-05 06:00:00",
                    },
                    {
                        "col": "event_time",
                        "op": FilterOperator.LESS_THAN.value,
                        "val": "2026-07-06 00:00:00",
                    },
                ],
            )

    assert "region_key >= '20260705'" in sql
    assert "region_key <= '20260706'" in sql


def test_an_integer_bucket_key_is_mirrored_non_strictly_too(app: Flask) -> None:
    """
    The same loss was measured on a day *number* as well as a day string, so it
    is a property of any many-to-one transform rather than of text keys or of
    the formatting function used to build them.
    """
    table = _table(transform="cast(unix_timestamp(:value) / 86400 as bigint)")

    with app.app_context():
        with patch(PROBE, return_value=[20638, 20639]):
            sql = _query(
                table,
                granularity="event_time",
                from_dttm=datetime(2026, 7, 5),
                to_dttm=datetime(2026, 7, 6, 12, 0),
            )

    assert "dt_epoch >= 20638" in sql
    assert "dt_epoch <= 20639" in sql


# ---------------------------------------------------------------------------
# The unsafe operators — nothing is emitted
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "flt",
    [
        {"col": "country", "op": FilterOperator.NOT_EQUALS.value, "val": "US"},
        {"col": "country", "op": FilterOperator.NOT_IN.value, "val": ["US"]},
        {"col": "country", "op": FilterOperator.LIKE.value, "val": "U%"},
        {"col": "country", "op": FilterOperator.ILIKE.value, "val": "U%"},
        {"col": "country", "op": FilterOperator.NOT_LIKE.value, "val": "U%"},
        {"col": "country", "op": FilterOperator.IS_NULL.value},
        {"col": "country", "op": FilterOperator.IS_NOT_NULL.value},
    ],
)
def test_unsafe_operators_emit_nothing(app: Flask, flt: dict[str, Any]) -> None:
    """
    ``T`` need not be injective, so ``country != 'US'`` does not imply
    ``region_key != 'us'`` -- mirroring it would drop rows whose ``country`` is
    already lowercase, rows the original filter keeps.
    """
    table = _table(
        transform="lower(:value)",
        monotonic=False,
        mapped_column="country",
        partition_mapped_column="country",
        partition_column="region_key",
    )

    with app.app_context():
        with patch(PROBE, side_effect=AssertionError("probe must not run")):
            sql = _query(table, filter=[flt])

    assert "region_key" not in sql


def test_ranges_do_not_mirror_when_the_transform_is_not_order_preserving(
    app: Flask,
) -> None:
    """
    ``hour(:value)`` is a perfectly reasonable partition transform on a
    ``TIMESTAMP`` column and it is not monotonic, so a time range must not
    mirror through it.
    """
    table = _table(transform="hour(:value)", monotonic=False)

    with app.app_context():
        with patch(PROBE, side_effect=AssertionError("probe must not run")):
            sql = _query(
                table,
                granularity="event_time",
                from_dttm=datetime(2026, 1, 1),
                to_dttm=datetime(2026, 2, 1),
            )

    assert "dt_epoch" not in sql


def test_equality_still_mirrors_when_the_transform_is_not_order_preserving(
    app: Flask,
) -> None:
    table = _table(transform="hour(:value)", monotonic=False)

    with app.app_context():
        with patch(PROBE, return_value=[13]):
            sql = _query(
                table,
                filter=[
                    {
                        "col": "event_time",
                        "op": FilterOperator.EQUALS.value,
                        "val": "2026-01-01 13:00:00",
                    }
                ],
            )

    assert "dt_epoch = 13" in sql


# ---------------------------------------------------------------------------
# Bail-outs and edge cases
# ---------------------------------------------------------------------------


def test_nothing_mirrors_when_the_feature_flag_is_off(app: Flask) -> None:
    table = _table()
    app.config["DEFAULT_FEATURE_FLAGS"]["PARTITION_FILTER_MAPPING"] = False

    with app.app_context():
        with patch(PROBE, side_effect=AssertionError("probe must not run")):
            sql = _query(
                table,
                granularity="event_time",
                from_dttm=datetime(2026, 1, 1),
                to_dttm=datetime(2026, 2, 1),
            )

    assert "dt_epoch" not in sql


def test_an_open_ended_range_mirrors_only_the_bound_it_has(app: Flask) -> None:
    """``from_dttm``/``to_dttm`` are ``None`` for open-ended ranges."""
    table = _table()

    with app.app_context():
        with patch(PROBE, return_value=[1767225600]) as probe:
            sql = _query(
                table,
                granularity="event_time",
                from_dttm=datetime(2026, 1, 1),
                to_dttm=None,
            )

    assert probe.call_args.args[-1] == [datetime(2026, 1, 1)]
    assert "dt_epoch >= 1767225600" in sql
    assert "dt_epoch <" not in sql


def test_no_filter_range_mirrors_nothing(app: Flask) -> None:
    table = _table()

    with app.app_context():
        with patch(PROBE, side_effect=AssertionError("probe must not run")):
            sql = _query(
                table,
                granularity="event_time",
                from_dttm=None,
                to_dttm=None,
            )

    assert "dt_epoch" not in sql


def test_the_same_bound_is_not_mirrored_twice(app: Flask) -> None:
    """
    A ``granularity`` time filter *and* a ``TEMPORAL_RANGE`` ad-hoc filter on the
    same column is a routine Explore configuration. Emitting the predicate twice
    is harmless SQL but makes "View query" surprising.
    """
    table = _table()

    with app.app_context():
        with patch(PROBE, return_value=[1767225600, 1769904000]):
            sql = _query(
                table,
                granularity="event_time",
                from_dttm=datetime(2026, 1, 1),
                to_dttm=datetime(2026, 2, 1),
                filter=[
                    {
                        "col": "event_time",
                        "op": FilterOperator.TEMPORAL_RANGE.value,
                        "val": "2026-01-01 : 2026-02-01",
                    }
                ],
            )

    assert sql.count("dt_epoch >= 1767225600") == 1
    assert sql.count("dt_epoch <= 1769904000") == 1


def test_always_filter_main_dttm_mirrors_the_main_column_too(app: Flask) -> None:
    """
    With ``always_filter_main_dttm`` the query also filters ``main_dttm_col``,
    which is a *different* column from the one the chart grouped by. That filter
    is the one the mapping tracks, so it has to mirror.
    """
    table = _table()
    table.always_filter_main_dttm = True

    with app.app_context():
        with patch(PROBE, return_value=[1767225600, 1769904000]):
            sql = _query(
                table,
                granularity="other_time",
                from_dttm=datetime(2026, 1, 1),
                to_dttm=datetime(2026, 2, 1),
            )

    assert "dt_epoch >= 1767225600" in sql
    assert "dt_epoch <= 1769904000" in sql


def test_a_failing_probe_leaves_the_query_correct_and_unpruned(app: Flask) -> None:
    table = _table()

    with app.app_context():
        with patch(PROBE, return_value=None):
            sql = _query(
                table,
                granularity="event_time",
                from_dttm=datetime(2026, 1, 1),
                to_dttm=datetime(2026, 2, 1),
            )

    assert "dt_epoch" not in sql
    assert "event_time" in sql


def test_a_probe_result_the_partition_column_cannot_hold_emits_nothing(
    app: Flask,
) -> None:
    """
    `cast(:value as text) || 'x'` evaluates perfectly and answers with a string,
    and `dt_epoch` is a BIGINT. The predicate used to go out as
    `dt_epoch >= '2026-01-01 00:00:00x'`, which Postgres refuses -- and by then
    the mirror is in the statement, so the chart returned a 400 rather than
    losing its pruning.
    """
    table = _table(transform="cast(:value as text) || 'x'")

    with app.app_context():
        probed = ["2026-01-01 00:00:00x", "2026-02-01 00:00:00x"]
        with patch(PROBE, return_value=probed):
            sql = _query(
                table,
                granularity="event_time",
                from_dttm=datetime(2026, 1, 1),
                to_dttm=datetime(2026, 2, 1),
            )

    assert "dt_epoch" not in sql
    assert "event_time" in sql


def test_a_numeric_probe_result_still_mirrors_onto_a_numeric_key(
    app: Flask,
) -> None:
    """The other side of the gate: the ordinary case is untouched."""
    table = _table()

    with app.app_context():
        with patch(PROBE, return_value=[1767225600, 1769904000]):
            sql = _query(
                table,
                granularity="event_time",
                from_dttm=datetime(2026, 1, 1),
                to_dttm=datetime(2026, 2, 1),
            )

    assert "dt_epoch >= 1767225600" in sql


def test_a_day_key_still_mirrors_onto_a_text_partition_column(app: Flask) -> None:
    """
    A `to_char(:value, 'YYYYMMDD')`-style transform answers with text, and a
    text partition column holds text. Refusing that would break the commonest
    bucketing mapping there is.
    """
    table = _table(
        transform="to_char(:value, 'YYYYMMDD')", partition_column="region_key"
    )

    with app.app_context():
        with patch(PROBE, return_value=["20260101", "20260201"]):
            sql = _query(
                table,
                granularity="event_time",
                from_dttm=datetime(2026, 1, 1),
                to_dttm=datetime(2026, 2, 1),
            )

    assert "region_key >= '20260101'" in sql


def test_an_inverted_transform_emits_nothing(app: Flask) -> None:
    """
    ``T(lower) <= T(upper)`` is a nearly-free runtime backstop for the
    monotonicity *declaration*: it catches inverted transforms, and catches
    ``hour()`` on any range spanning a day boundary. Necessary, not sufficient.
    """
    table = _table()

    with app.app_context():
        with patch(PROBE, return_value=[1769904000, 1767225600]):
            sql = _query(
                table,
                granularity="event_time",
                from_dttm=datetime(2026, 1, 1),
                to_dttm=datetime(2026, 2, 1),
            )

    assert "dt_epoch" not in sql


def test_incomparable_probe_results_emit_nothing(app: Flask) -> None:
    """Probe results come back as pandas scalars; not every pair compares."""
    table = _table()

    with app.app_context():
        with patch(PROBE, return_value=[object(), object()]):
            sql = _query(
                table,
                granularity="event_time",
                from_dttm=datetime(2026, 1, 1),
                to_dttm=datetime(2026, 2, 1),
            )

    assert "dt_epoch" not in sql


def test_self_mapping_is_skipped_defensively(app: Flask) -> None:
    """Save-time validation rejects this, but older rows can carry it."""
    table = _table(partition_column="event_time")

    with app.app_context():
        with patch(PROBE, side_effect=AssertionError("probe must not run")):
            sql = _query(
                table,
                granularity="event_time",
                from_dttm=datetime(2026, 1, 1),
                to_dttm=datetime(2026, 2, 1),
            )

    assert sql.count("event_time >=") == 1


def test_a_filter_on_an_unmapped_column_mirrors_nothing(app: Flask) -> None:
    table = _table()

    with app.app_context():
        with patch(PROBE, side_effect=AssertionError("probe must not run")):
            sql = _query(
                table,
                filter=[
                    {"col": "country", "op": FilterOperator.EQUALS.value, "val": "US"}
                ],
            )

    assert "dt_epoch" not in sql


def test_the_probe_receives_timezone_adjusted_bounds(app: Flask) -> None:
    """
    ``get_time_filter`` shifts the bounds by the dataset's timezone before
    building the clause. Probing the *raw* bounds would produce epoch bounds
    describing a different instant than the timestamp bounds they mirror --
    wrong by exactly the offset, silently.

    The bounds reach the probe as `datetime` objects here because the mapped
    column declares no ``python_date_format``, so that *is* its stored
    representation. See the sibling tests for a column where it is not.
    """
    table = _table()
    table.extra = '{"timezone": "Europe/Berlin"}'

    with app.app_context():
        with patch(PROBE, return_value=[1, 2]) as probe:
            _query(
                table,
                granularity="event_time",
                from_dttm=datetime(2026, 1, 9),
                to_dttm=datetime(2026, 1, 10),
            )

    # Berlin is UTC+1 in January, so local midnight is 23:00 the day before.
    assert probe.call_args.args[-1] == [
        datetime(2026, 1, 8, 23, 0),
        datetime(2026, 1, 9, 23, 0),
    ]


def test_the_probe_receives_hour_offset_adjusted_bounds(app: Flask) -> None:
    """The legacy ``offset`` field shifts bounds too, and must reach the probe."""
    table = _table()
    table.offset = 5

    with app.app_context():
        with patch(PROBE, return_value=[1, 2]) as probe:
            _query(
                table,
                granularity="event_time",
                from_dttm=datetime(2026, 1, 9, 12),
                to_dttm=datetime(2026, 1, 10, 12),
            )

    assert probe.call_args.args[-1] == [
        datetime(2026, 1, 9, 7),
        datetime(2026, 1, 10, 7),
    ]


def test_the_probe_receives_an_epoch_column_s_own_representation(
    app: Flask,
) -> None:
    """
    The real predicate compares the column against `dttm_sql_literal`, which
    for a column declaring an epoch ``python_date_format`` renders an integer.
    So on such a column the transform is a function of an integer -- probing it
    with a `datetime` evaluates something unrelated to the partition keys, or
    raises, and a raise costs the dataset its pruning silently.
    """
    table = _table(mapped_column="event_epoch", main_dttm_col="event_epoch")
    table.columns.append(
        TableColumn(
            column_name="event_epoch",
            is_dttm=True,
            type="BIGINT",
            python_date_format="epoch_s",
        )
    )
    table.columns[-1].partition_value_transform = "to_date(:value)"
    table.columns[-1].partition_transform_is_monotonic = True

    with app.app_context():
        with patch(PROBE, return_value=[1, 2]) as probe:
            _query(
                table,
                granularity="event_epoch",
                from_dttm=datetime(2026, 1, 1),
                to_dttm=datetime(2026, 2, 1),
            )

    assert probe.call_args.args[-1] == [1767225600, 1769904000]


def test_the_probe_honours_a_per_column_date_format_from_db_extra(
    app: Flask,
) -> None:
    """
    `dttm_sql_literal` falls back to ``python_date_format_by_column_name`` in
    the database's extra, so the probe has to read the same fallback -- on a
    column where that fallback is actually reached. `event_epoch` is a BIGINT,
    so SQLite's `convert_dttm` answers nothing and the format decides the
    literal.

    Its sibling below is the same configuration on a column where the engine
    *does* answer, which is the case this test used to assert by accident.
    """
    table = _table(mapped_column="event_epoch", main_dttm_col="event_epoch")
    table.columns.append(
        TableColumn(column_name="event_epoch", is_dttm=True, type="BIGINT")
    )
    table.columns[-1].partition_value_transform = "to_date(:value)"
    table.columns[-1].partition_transform_is_monotonic = True
    table.database.extra = json.dumps(
        {"python_date_format_by_column_name": {"event_epoch": "%Y%m%d"}}
    )

    with app.app_context():
        with patch(PROBE, return_value=[1, 2]) as probe:
            _query(
                table,
                granularity="event_epoch",
                from_dttm=datetime(2026, 1, 1),
                to_dttm=datetime(2026, 2, 1),
            )

    assert probe.call_args.args[-1] == ["20260101", "20260201"]


def test_a_date_format_the_engine_literal_preempts_is_not_probed(
    app: Flask,
) -> None:
    """
    `dttm_sql_literal` asks `convert_dttm` first and reaches the format only if
    the engine answers nothing. `event_time` is a TIMESTAMP, so SQLite answers
    `'2026-01-01 00:00:00'` and the `%Y%m%d` format never applies to the real
    predicate -- but the probe applied it anyway.

    The mirror therefore described a different bound from the filter it stands
    in for: `event_time >= '2026-01-01 00:00:00'` became
    `dt_epoch >= '20260101'`, and a January 15 row keyed `2026-01-15` sorts
    below that string, so the chart dropped a row the filter keeps.

    The `datetime` goes to the probe unchanged, which is what already happens
    for every temporal column carrying no format -- `_engine_literal_resolution`
    then widens the bound for whatever the engine's own literal throws away.
    """
    table = _table()
    table.database.extra = json.dumps(
        {"python_date_format_by_column_name": {"event_time": "%Y%m%d"}}
    )

    with app.app_context():
        with patch(PROBE, return_value=[1, 2]) as probe:
            _query(
                table,
                granularity="event_time",
                from_dttm=datetime(2026, 1, 1),
                to_dttm=datetime(2026, 2, 1),
            )

    assert probe.call_args.args[-1] == [datetime(2026, 1, 1), datetime(2026, 2, 1)]


def test_the_probe_rounds_outward_when_the_engine_drops_subseconds(
    app: Flask,
) -> None:
    """
    SQLite renders a timestamp with ``timespec="seconds"``, so the real lower
    bound is floored while the probe was handed the full precision. That makes
    the mirror *narrower* than the predicate it stands in for, and narrower
    means it drops rows the filter keeps -- a row at ``.250000`` matches
    ``event_time >= '2026-01-01 00:00:00'`` but not a mirror derived from
    ``.500000``.

    Rounding outward is never narrower. What it moves is the *value* the probe
    is handed, which is what the assertion below pins -- every mirrored upper
    bound is inclusive either way, see `mirror_operator`.
    """
    table = _table()

    with app.app_context():
        with patch(PROBE, return_value=[1, 2]) as probe:
            sql = _query(
                table,
                granularity="event_time",
                from_dttm=datetime(2026, 1, 1, 0, 0, 0, 500000),
                to_dttm=datetime(2026, 2, 1, 0, 0, 0, 500000),
            )

    assert probe.call_args.args[-1] == [
        datetime(2026, 1, 1, 0, 0, 0),
        datetime(2026, 2, 1, 0, 0, 1),
    ]
    assert "dt_epoch <= 2" in sql


def test_the_probe_rounds_outward_on_a_date_column_too(app: Flask) -> None:
    """
    A DATE column's bounds round outward to whole days in the chart
    predicate, on SQLite too, even though SQLite's DATE literal keeps an
    intraday bound's time of day. The mirror probes the same whole days:
    a start half a second into January 1 still starts at January 1, and
    an end half a second into February 1 admits that whole day, so the
    upper probe is February 2. Probing the literal's own resolution
    instead would read this column as second-resolution and drop the
    start bound's day from the mirror.
    """
    table = _table(mapped_column="event_date", main_dttm_col="event_date")
    table.columns.append(
        TableColumn(column_name="event_date", is_dttm=True, type="DATE")
    )
    table.columns[-1].partition_value_transform = "unix_timestamp(:value)"
    table.columns[-1].partition_transform_is_monotonic = True

    with app.app_context():
        with patch(PROBE, return_value=[1, 2]) as probe:
            _query(
                table,
                granularity="event_date",
                from_dttm=datetime(2026, 1, 1, 0, 0, 0, 500000),
                to_dttm=datetime(2026, 2, 1, 0, 0, 0, 500000),
            )

    assert probe.call_args.args[-1] == [
        date(2026, 1, 1),
        date(2026, 2, 2),
    ]


def test_a_failed_calendar_check_falls_through_to_the_literal_probe(
    app: Flask,
) -> None:
    """
    If the calendar-date check itself raises, the literal probe still runs.

    Answering full resolution instead is the one answer that can make a
    mirror narrower than the predicate: on an engine whose DATE literal
    is a bare day, the probe reads day resolution on its own.
    """
    table = _mapped_date_table()
    col = table.columns[-1]
    with app.app_context():
        with _rendering_dates_like_presto(table):
            with patch.object(
                table, "is_calendar_date_column", side_effect=RuntimeError("boom")
            ):
                resolution = table._engine_literal_resolution(  # pylint: disable=protected-access
                    datetime(2026, 1, 1, 10), col
                )
    assert resolution is LiteralResolution.DAY


def test_a_midnight_bound_on_a_date_column_is_probed_as_the_day(
    app: Flask,
) -> None:
    """
    SQLite writes a midnight bound on a DATE column as the bare day, so the
    filter compares ``event_date >= '2026-01-01'``. Probing with the midnight
    `datetime` instead bound ``'2026-01-01 00:00:00.000000'``, and on a text
    key ``p = CAST(event_date AS TEXT)`` mirrored by ``CAST(:value AS TEXT)``
    that asked for ``p >= '2026-01-01 00:00:00.000000'`` -- above the key
    ``'2026-01-01'``, so every January 1 row the filter keeps was dropped.

    A bound that is not at midnight rounds outward to the day before it is
    rendered, so it is probed as the day too, even though SQLite's literal
    for the unrounded bound would keep its time.
    """
    table = _table(
        transform="CAST(:value AS TEXT)",
        partition_column="p",
        mapped_column="event_date",
        main_dttm_col="event_date",
    )
    table.columns.append(TableColumn(column_name="p", type="TEXT"))
    table.columns.append(
        TableColumn(column_name="event_date", is_dttm=True, type="DATE")
    )
    table.columns[-1].partition_value_transform = "CAST(:value AS TEXT)"
    table.columns[-1].partition_transform_is_monotonic = True

    with app.app_context():
        with patch(PROBE, return_value=["2026-01-01", "2026-02-01"]) as probe:
            sql = _query(
                table,
                granularity="event_date",
                from_dttm=datetime(2026, 1, 1),
                to_dttm=datetime(2026, 2, 1),
            )
        with patch(PROBE, return_value=["x", "y"]) as intraday:
            intraday_sql = _query(
                table,
                granularity="event_date",
                from_dttm=datetime(2026, 1, 1, 10, 0),
                to_dttm=datetime(2026, 2, 1),
            )

    assert probe.call_args.args[-1] == [date(2026, 1, 1), date(2026, 2, 1)]
    assert "event_date >= '2026-01-01'" in sql
    assert "p >= '2026-01-01'" in sql
    assert "event_date >= '2026-01-01'" in intraday_sql
    assert intraday.call_args.args[-1] == [
        date(2026, 1, 1),
        date(2026, 2, 1),
    ]


def test_a_midnight_bound_on_a_timestamp_column_stays_an_instant(
    app: Flask,
) -> None:
    """
    Only a column that holds days is probed with the day: a TIMESTAMP column
    compares the instant, and its transform is a function of one.
    """
    table = _table()

    with app.app_context():
        with patch(PROBE, return_value=[1, 2]) as probe:
            _query(
                table,
                granularity="event_time",
                from_dttm=datetime(2026, 1, 1),
                to_dttm=datetime(2026, 2, 1),
            )

    values = probe.call_args.args[-1]
    assert values == [datetime(2026, 1, 1), datetime(2026, 2, 1)]
    assert all(isinstance(value, datetime) for value in values)


def test_the_probe_widens_to_the_day_when_the_engine_drops_the_time(
    app: Flask,
) -> None:
    """
    Presto, Trino, BigQuery and some two dozen other specs render a DATE bound
    as `dttm.date().isoformat()`, so a 10:00 lower bound reaches the engine as
    `DATE '2026-01-01'` while the probe was handed 10:00. A Jan-1 row then has
    `dt_epoch = T(DATE '2026-01-01')`, which satisfies the real predicate and
    *fails* the mirror -- the whole first day is dropped.

    Rounding to the second cannot fix this: there is no sub-second part to
    floor, and flooring one would leave 10:00 exactly where it was.
    """
    table = _table(mapped_column="event_date", main_dttm_col="event_date")
    table.columns.append(
        TableColumn(column_name="event_date", is_dttm=True, type="DATE")
    )
    table.columns[-1].partition_value_transform = "unix_timestamp(:value)"
    table.columns[-1].partition_transform_is_monotonic = True

    with app.app_context():
        with _rendering_dates_like_presto(table):
            with patch(PROBE, return_value=[1, 2]) as probe:
                sql = _query(
                    table,
                    granularity="event_date",
                    from_dttm=datetime(2026, 1, 1, 10, 0),
                    to_dttm=datetime(2026, 1, 2, 10, 0),
                )

    assert probe.call_args.args[-1] == [
        date(2026, 1, 1),
        date(2026, 1, 3),
    ]
    assert "dt_epoch <= 2" in sql


def test_the_probe_widens_to_the_day_on_a_date_column_not_flagged_temporal(
    app: Flask,
) -> None:
    """
    `get_time_filter` renders a bound through `convert_dttm` for a DATE column
    whether or not the owner ticked "Is temporal", so an unflagged DATE column
    still compares `DATE '2026-01-01'` for a 10:00 bound. Keying the resolution
    check on `is_dttm` alone handed the probe 10:00 there, and the mirror
    dropped the first day.
    """
    table = _table(mapped_column="event_date", main_dttm_col="event_date")
    table.columns.append(
        TableColumn(column_name="event_date", is_dttm=False, type="DATE")
    )
    table.columns[-1].partition_value_transform = "unix_timestamp(:value)"
    table.columns[-1].partition_transform_is_monotonic = True

    with app.app_context():
        with _rendering_dates_like_presto(table):
            with patch(PROBE, return_value=[1, 2]) as probe:
                _query(
                    table,
                    granularity="event_date",
                    from_dttm=datetime(2026, 1, 1, 10, 0),
                    to_dttm=datetime(2026, 1, 2, 10, 0),
                )

    assert probe.call_args.args[-1] == [
        date(2026, 1, 1),
        date(2026, 1, 3),
    ]


def test_a_day_resolution_bound_already_at_midnight_is_left_alone(
    app: Flask,
) -> None:
    """
    Widening is outward-only, so a bound that already sits on the day boundary
    needs nothing done to it -- and the upper bound must not be pushed out a
    whole extra day for no reason.
    """
    table = _table(mapped_column="event_date", main_dttm_col="event_date")
    table.columns.append(
        TableColumn(column_name="event_date", is_dttm=True, type="DATE")
    )
    table.columns[-1].partition_value_transform = "unix_timestamp(:value)"
    table.columns[-1].partition_transform_is_monotonic = True

    with app.app_context():
        with _rendering_dates_like_presto(table):
            with patch(PROBE, return_value=[1, 2]) as probe:
                _query(
                    table,
                    granularity="event_date",
                    from_dttm=datetime(2026, 1, 1),
                    to_dttm=datetime(2026, 2, 1),
                )

    assert probe.call_args.args[-1] == [
        date(2026, 1, 1),
        date(2026, 2, 1),
    ]


def test_an_equality_is_not_mirrored_when_the_engine_drops_the_time(
    app: Flask,
) -> None:
    """
    An ungrained temporal equality -- what drill-to-detail builds -- compares
    `event_date = DATE '2026-01-01'` on such an engine, so a mirror probed with
    10:00 asks for a key no row holds. These entries are AND-ed onto the query,
    so unlike a range there is nowhere to widen to: the only safe answer is to
    emit no mirror and lose the pruning.
    """
    table = _table(mapped_column="event_date", main_dttm_col="event_date")
    table.columns.append(
        TableColumn(column_name="event_date", is_dttm=True, type="DATE")
    )
    table.columns[-1].partition_value_transform = "unix_timestamp(:value)"
    table.columns[-1].partition_transform_is_monotonic = True

    with app.app_context():
        with _rendering_dates_like_presto(table):
            with patch(PROBE, return_value=[1]) as probe:
                sql = _query(
                    table,
                    filter=[
                        {
                            "col": "event_date",
                            "op": FilterOperator.EQUALS.value,
                            "val": datetime(2026, 1, 1, 10, 0),
                        }
                    ],
                )

    probe.assert_not_called()
    assert "dt_epoch" not in sql


def test_an_equality_at_midnight_still_mirrors_on_a_date_column(
    app: Flask,
) -> None:
    """
    The guard above is about *lost* precision, not about DATE columns: at
    midnight the engine's literal and the probe's value agree, so the mirror is
    exact and the pruning is kept.
    """
    table = _table(mapped_column="event_date", main_dttm_col="event_date")
    table.columns.append(
        TableColumn(column_name="event_date", is_dttm=True, type="DATE")
    )
    table.columns[-1].partition_value_transform = "unix_timestamp(:value)"
    table.columns[-1].partition_transform_is_monotonic = True

    with app.app_context():
        with _rendering_dates_like_presto(table):
            with patch(PROBE, return_value=[1767225600]):
                sql = _query(
                    table,
                    filter=[
                        {
                            "col": "event_date",
                            "op": FilterOperator.EQUALS.value,
                            "val": datetime(2026, 1, 1),
                        }
                    ],
                )

    assert "dt_epoch = 1767225600" in sql


def test_the_probe_keeps_full_precision_on_an_engine_that_does_not_truncate(
    app: Flask,
) -> None:
    """
    The widening is detected, not enumerated per engine: an engine whose
    literal carries the sub-second part needs no rounding, and rounding anyway
    would scan partitions for no reason.
    """
    table = _table()

    with app.app_context():
        with patch.object(
            table.database.db_engine_spec,
            "convert_dttm",
            classmethod(lambda cls, target_type, dttm, db_extra=None: repr(dttm)),
        ):
            with patch(PROBE, return_value=[1, 2]) as probe:
                _query(
                    table,
                    granularity="event_time",
                    from_dttm=datetime(2026, 1, 1, 0, 0, 0, 500000),
                    to_dttm=datetime(2026, 2, 1, 0, 0, 0, 500000),
                )

    assert probe.call_args.args[-1] == [
        datetime(2026, 1, 1, 0, 0, 0, 500000),
        datetime(2026, 2, 1, 0, 0, 0, 500000),
    ]


# ---------------------------------------------------------------------------
# The value the engine actually compares
# ---------------------------------------------------------------------------


def test_a_string_equality_carrying_a_time_does_not_mirror_on_a_date_column(
    app: Flask,
) -> None:
    """
    A simple filter arrives as the text the chart author typed, not as a
    `datetime`: `filter_values_handler` rewrites only an all-digit value, which
    it reads as epoch milliseconds. On a DATE column the engine compares that
    text on its date part alone, so the filter keeps the whole of 2026-01-01
    while a mirror probed at 10:00 asks for a key no row holds.

    The `datetime` form of this has been covered since the day resolution was
    detected at all -- see
    `test_an_equality_is_not_mirrored_when_the_engine_drops_the_time`. The
    string form is the one a user can actually produce, and it was the one that
    dropped rows.
    """
    table = _mapped_date_table()

    with app.app_context():
        with _rendering_dates_like_presto(table):
            with patch(PROBE, return_value=[1]) as probe:
                sql = _query(
                    table,
                    filter=[
                        {
                            "col": "event_date",
                            "op": FilterOperator.EQUALS.value,
                            "val": "2026-01-01 10:00:00",
                        }
                    ],
                )

    probe.assert_not_called()
    assert "dt_epoch" not in sql
    assert "event_date = '2026-01-01 10:00:00'" in sql


@pytest.mark.parametrize(
    "values",
    [
        ["2026-01-01 10:00:00", "2026-01-02 09:00:00"],
        ["2026-01-01", "2026-01-02 09:00:00"],
    ],
    ids=["every-member-coarse", "one-member-coarse"],
)
def test_a_string_in_list_declines_entire_when_any_member_carries_a_time(
    app: Flask, values: list[str]
) -> None:
    """
    An `IN` list is mirrored as one predicate, so a member the engine compares
    more coarsely than the mirror can be built from is the whole list's
    problem. Mirroring only the members that do work would be *narrower* than
    the filter -- the same narrowing the `None`-member guard refuses -- so the
    list declines entire.
    """
    table = _mapped_date_table()

    with app.app_context():
        with _rendering_dates_like_presto(table):
            with patch(PROBE, return_value=[1, 2]) as probe:
                sql = _query(
                    table,
                    filter=[
                        {
                            "col": "event_date",
                            "op": FilterOperator.IN.value,
                            "val": values,
                        }
                    ],
                )

    probe.assert_not_called()
    assert "dt_epoch" not in sql


def test_a_string_in_list_of_dates_mirrors_element_wise(app: Flask) -> None:
    """
    The guard above is about a *time of day*, not about `IN` on a DATE column:
    every member at the start of its day is compared in full, so the list
    mirrors and the pruning is kept -- probed at the days themselves, which is
    what the engine compares.
    """
    table = _mapped_date_table()

    with app.app_context():
        with _rendering_dates_like_presto(table):
            with patch(PROBE, return_value=[1767225600, 1767312000]) as probe:
                sql = _query(
                    table,
                    filter=[
                        {
                            "col": "event_date",
                            "op": FilterOperator.IN.value,
                            "val": ["2026-01-01", "2026-01-02"],
                        }
                    ],
                )

    assert probe.call_args.args[-1] == [date(2026, 1, 1), date(2026, 1, 2)]
    assert "dt_epoch IN (1767225600, 1767312000)" in sql


def test_a_string_lower_bound_rounds_outward_on_a_date_column(app: Flask) -> None:
    """
    A bound has somewhere to widen to where an equality does not. The engine
    compares `event_date >= DATE '2026-01-05'`, so every row on 2026-01-05
    satisfies the filter and the mirror has to admit that whole day -- which is
    what moving the bound back to midnight does.
    """
    table = _mapped_date_table()

    with app.app_context():
        with _rendering_dates_like_presto(table):
            with patch(PROBE, return_value=[1767571200]) as probe:
                sql = _query(
                    table,
                    filter=[
                        {
                            "col": "event_date",
                            "op": FilterOperator.GREATER_THAN_OR_EQUALS.value,
                            "val": "2026-01-05 10:00:00",
                        }
                    ],
                )

    assert probe.call_args.args[-1] == [date(2026, 1, 5)]
    assert "dt_epoch >= 1767571200" in sql


def test_a_string_upper_bound_rounds_outward_on_a_date_column(app: Flask) -> None:
    """
    The upper bound moves the other way, and by a whole day: the engine compares
    `event_date < DATE '2026-01-20'`, and the mirror must not exclude the
    partition the boundary rows live in.
    """
    table = _mapped_date_table()

    with app.app_context():
        with _rendering_dates_like_presto(table):
            with patch(PROBE, return_value=[1768953600]) as probe:
                sql = _query(
                    table,
                    filter=[
                        {
                            "col": "event_date",
                            "op": FilterOperator.LESS_THAN.value,
                            "val": "2026-01-20 10:00:00",
                        }
                    ],
                )

    assert probe.call_args.args[-1] == [date(2026, 1, 21)]
    assert "dt_epoch <= 1768953600" in sql


@pytest.mark.parametrize(
    "value",
    ["2026-01-01", "2026-01-01T00:00:00", "2026-01-01 00:00:00"],
    ids=["date", "iso-t-midnight", "midnight"],
)
def test_a_midnight_string_equality_on_a_date_column_probes_the_day(
    app: Flask, value: str
) -> None:
    """
    The engine casts the text to the column's type and compares the day, so
    the probe is handed the day whatever the spelling. Handed the text
    verbatim, ``CAST(:value AS TEXT)`` onto a text day key answered
    ``'2026-01-01T00:00:00'`` -- what drill-by sends at the "Original value"
    grain -- and the mirror asked for a key no row holds: 0 rows on Postgres
    where the filter matched 78.
    """
    table = _mapped_date_table()

    with app.app_context():
        with _rendering_dates_like_presto(table):
            with patch(PROBE, return_value=[1767225600]) as probe:
                sql = _query(
                    table,
                    filter=[
                        {
                            "col": "event_date",
                            "op": FilterOperator.EQUALS.value,
                            "val": value,
                        }
                    ],
                )

    assert probe.call_args.args[-1] == [date(2026, 1, 1)]
    assert "dt_epoch = 1767225600" in sql


def test_a_datetime_lower_bound_rounds_outward_instead_of_declining(
    app: Flask,
) -> None:
    """
    A `datetime` bound used to reach the same guard an equality does and
    decline, which left a string and the `datetime` denoting the same instant
    mirroring differently -- the asymmetry that let the string case above go
    unnoticed. A bound widens whichever shape it arrived in.
    """
    table = _mapped_date_table()

    with app.app_context():
        with _rendering_dates_like_presto(table):
            with patch(PROBE, return_value=[1767571200]) as probe:
                sql = _query(
                    table,
                    filter=[
                        {
                            "col": "event_date",
                            "op": FilterOperator.GREATER_THAN_OR_EQUALS.value,
                            "val": datetime(2026, 1, 5, 10, 0),
                        }
                    ],
                )

    assert probe.call_args.args[-1] == [date(2026, 1, 5)]
    assert "dt_epoch >= 1767571200" in sql


@pytest.mark.parametrize(
    "value", ["2026-01-05 10:00:00", "2026-01-05T10:00:00"], ids=["space", "iso-t"]
)
def test_a_string_filter_value_is_probed_as_its_instant_on_a_full_precision_engine(
    app: Flask, value: str
) -> None:
    """
    An engine whose literal carries the whole value needs no widening, but it
    still compares the instant the text denotes, not the text: Postgres reads
    ``'2026-01-05T10:00:00'`` into the same timestamp as the spaced spelling.
    Probed verbatim, ``CAST(:value AS TEXT)`` answered in the author's spelling
    and the mirror asked for a key no row holds.
    """
    table = _table()

    with app.app_context():
        with patch.object(
            table.database.db_engine_spec,
            "convert_dttm",
            classmethod(lambda cls, target_type, dttm, db_extra=None: repr(dttm)),
        ):
            with patch(PROBE, return_value=[1]) as probe:
                _query(
                    table,
                    filter=[
                        {
                            "col": "event_time",
                            "op": FilterOperator.GREATER_THAN_OR_EQUALS.value,
                            "val": value,
                        }
                    ],
                )

    assert probe.call_args.args[-1] == [datetime(2026, 1, 5, 10, 0)]


def test_a_string_in_list_is_probed_as_instants_on_a_full_precision_engine(
    app: Flask,
) -> None:
    """The `IN` counterpart, member by member."""
    table = _table()

    with app.app_context():
        with patch.object(
            table.database.db_engine_spec,
            "convert_dttm",
            classmethod(lambda cls, target_type, dttm, db_extra=None: repr(dttm)),
        ):
            with patch(PROBE, return_value=[1, 2]) as probe:
                sql = _query(
                    table,
                    filter=[
                        {
                            "col": "event_time",
                            "op": FilterOperator.IN.value,
                            "val": ["2026-01-01 10:00:00", "2026-01-02 09:00:00"],
                        }
                    ],
                )

    assert probe.call_args.args[-1] == [
        datetime(2026, 1, 1, 10, 0),
        datetime(2026, 1, 2, 9, 0),
    ]
    assert "dt_epoch IN (1, 2)" in sql


@pytest.mark.parametrize(
    "operator, value",
    [
        (FilterOperator.EQUALS.value, "07/06/2026 10:08:11"),
        (FilterOperator.EQUALS.value, "2026/07/06 10:08:11"),
        (FilterOperator.EQUALS.value, "July 6 2026 10:08:11"),
        (FilterOperator.GREATER_THAN_OR_EQUALS.value, "07/05/2026 10:00:00"),
        (FilterOperator.LESS_THAN.value, "07/20/2026"),
        # The date-only form, which mirrored correctly by luck -- it denotes
        # midnight, so probing the whole instant and probing the date agreed.
        # It declines with the rest, because telling July 6 from June 7 is the
        # guess that started this.
        (FilterOperator.EQUALS.value, "06/07/2026"),
    ],
    ids=[
        "us-equality",
        "ymd-slashes",
        "month-name",
        "lower-bound",
        "upper-bound",
        "date-only",
    ],
)
def test_an_unreadable_string_does_not_mirror_on_a_date_column(
    app: Flask, operator: str, value: str
) -> None:
    """
    Only ISO 8601 is read, because it is the one format whose meaning is not a
    guess: ``'06/07/2026'`` as July 6 or as June 7 is a coin flip, and a mirror
    derived from the wrong one is the silent narrowing all of this is here to
    prevent.

    Passing such a value through to the probe was the same narrowing by another
    door. Postgres casts ``'07/06/2026 10:08:11'`` to a DATE and keeps the whole
    of July 6, while the probe evaluated the transform at 10:08:11 and asked for
    ``day_epoch = 1783332491`` -- a key no row holds. The chart returned 0 rows
    where the filter matched 13, with no error and the pruning glyph still
    showing.

    A bound declines too, where a readable one widens: rounding outward needs an
    instant to round, and there is none.
    """
    table = _mapped_date_table()

    with app.app_context():
        with _rendering_dates_like_presto(table):
            with patch(PROBE, return_value=[1]) as probe:
                sql = _query(
                    table,
                    filter=[{"col": "event_date", "op": operator, "val": value}],
                )

    probe.assert_not_called()
    assert "dt_epoch" not in sql
    # The filter the author wrote is still there, so the query is correct and
    # merely unpruned -- the one failure this feature is allowed.
    assert f"'{value}'" in sql


def test_an_unreadable_member_declines_an_in_list_on_a_date_column(
    app: Flask,
) -> None:
    """
    One member the server cannot place is the whole list's problem, exactly as
    one carrying a time of day is: dropping just that member mirrors a narrower
    list than the filter and loses the rows it named.
    """
    table = _mapped_date_table()

    with app.app_context():
        with _rendering_dates_like_presto(table):
            with patch(PROBE, return_value=[1, 2]) as probe:
                sql = _query(
                    table,
                    filter=[
                        {
                            "col": "event_date",
                            "op": FilterOperator.IN.value,
                            "val": ["2026-07-06", "07/07/2026 09:00:00"],
                        }
                    ],
                )

    probe.assert_not_called()
    assert "dt_epoch" not in sql


def test_an_unreadable_string_declines_on_a_full_precision_engine(
    app: Flask,
) -> None:
    """
    A TIMESTAMP column declines a non-ISO string too. The engine compares the
    instant it reads the text as -- Postgres reads ``'07/06/2026 10:08:11'``
    under its ``DateStyle`` -- and the server cannot read it the same way
    without guessing, so there is no instant to probe. Handing the probe the
    text instead is what ``CAST(:value AS TEXT)`` answered wrongly.
    """
    table = _table()

    with app.app_context():
        with patch.object(
            table.database.db_engine_spec,
            "convert_dttm",
            classmethod(lambda cls, target_type, dttm, db_extra=None: repr(dttm)),
        ):
            with patch(PROBE, return_value=[1783332491]) as probe:
                sql = _query(
                    table,
                    filter=[
                        {
                            "col": "event_time",
                            "op": FilterOperator.EQUALS.value,
                            "val": "07/06/2026 10:08:11",
                        }
                    ],
                )

    probe.assert_not_called()
    assert "dt_epoch" not in sql


def _on_postgres(table: SqlaTable) -> SqlaTable:
    """
    Re-point the dataset at Postgres, whose driver over-escapes a backslash.

    SQLAlchemy only learns whether the server honours a backslash escape when
    the dialect connects, which the probe's dialect never does, so it renders
    ``a\\b`` as ``'a\\\\b'`` and a server with the standard setting reads four
    characters. A real backend rather than a patched helper, so the test is
    tied to what the installed driver actually emits.
    """
    table.database.sqlalchemy_uri = "postgresql://user@host/db"
    return table


def test_a_value_the_engine_cannot_read_back_declines_rather_than_mirroring(
    app: Flask, every_engine_supports_partition_filter_mapping: None
) -> None:
    """
    The probe evaluates the transform at a literal, so a value the driver and
    the engine spell differently would be probed as something nobody filtered
    on -- and the mirror would ask for a partition key holding none of the rows
    the filter keeps. Declining costs the query its pruning and nothing else.
    """
    table = _on_postgres(
        _table(
            transform="lower(:value)",
            monotonic=False,
            mapped_column="country",
            partition_mapped_column="country",
            partition_column="region_key",
        )
    )

    def query(value: str) -> str:
        return _query(
            table,
            filter=[
                {"col": "country", "op": FilterOperator.EQUALS.value, "val": value}
            ],
        )

    with app.app_context():
        # The same filter without the backslash mirrors, so the decline below
        # is the escaping check's and not the engine gate's.
        with patch(PROBE, return_value=["ab"]):
            assert "region_key" in query("ab")
        with patch(PROBE, return_value=["a\\b"]) as probe:
            sql = query("a\\b")

    probe.assert_not_called()
    assert "region_key" not in sql
    # The filter the author wrote is untouched, so the query is correct and
    # merely unpruned.
    assert "country = 'a" in sql


def test_a_member_the_dialect_cannot_write_faithfully_declines_the_whole_list(
    app: Flask, every_engine_supports_partition_filter_mapping: None
) -> None:
    """
    One member is the whole list's problem, exactly as one carrying a UTC
    offset is: mirroring the rest would be narrower than the filter and would
    lose the rows it named.
    """
    table = _on_postgres(
        _table(
            transform="lower(:value)",
            monotonic=False,
            mapped_column="country",
            partition_mapped_column="country",
            partition_column="region_key",
        )
    )

    def query(values: list[str]) -> str:
        return _query(
            table,
            filter=[{"col": "country", "op": FilterOperator.IN.value, "val": values}],
        )

    with app.app_context():
        # Without the backslash member the list mirrors, so the decline below is
        # the escaping check's and not the engine gate's.
        with patch(PROBE, return_value=["us", "ab"]):
            assert "region_key" in query(["US", "ab"])
        with patch(PROBE, return_value=["us", "a\\b"]) as probe:
            sql = query(["US", "a\\b"])

    probe.assert_not_called()
    assert "region_key" not in sql


def test_a_quote_bearing_value_still_mirrors_where_the_engine_reads_it_back(
    app: Flask,
) -> None:
    """
    And the gate is not a blanket refusal of the character. On SQLite the
    driver's doubling is the engine's own escape, so the probe asks about the
    value the filter compares and the mirror stands.
    """
    table = _table(
        transform="lower(:value)",
        monotonic=False,
        mapped_column="country",
        partition_mapped_column="country",
        partition_column="region_key",
    )

    with app.app_context():
        with patch(PROBE, return_value=["o'brien"]) as probe:
            sql = _query(
                table,
                filter=[
                    {
                        "col": "country",
                        "op": FilterOperator.EQUALS.value,
                        "val": "O'Brien",
                    }
                ],
            )

    probe.assert_called_once()
    assert "region_key = 'o''brien'" in sql


def test_an_offset_bearing_bound_declines_rather_than_narrowing(app: Flask) -> None:
    """
    Rounding an offset-bearing bound outward would first have to place it in the
    frame the partition column was written in, and guessing that frame is how a
    mirror ends up a whole offset narrower than the filter. Declining costs the
    query its pruning and nothing else.
    """
    table = _mapped_date_table()

    with app.app_context():
        with _rendering_dates_like_presto(table):
            with patch(PROBE, return_value=[1]) as probe:
                sql = _query(
                    table,
                    filter=[
                        {
                            "col": "event_date",
                            "op": FilterOperator.GREATER_THAN_OR_EQUALS.value,
                            "val": "2026-01-05T10:00:00+02:00",
                        }
                    ],
                )

    probe.assert_not_called()
    assert "dt_epoch" not in sql


@pytest.mark.parametrize(
    "operator",
    [FilterOperator.EQUALS, FilterOperator.GREATER_THAN_OR_EQUALS],
)
def test_an_offset_bearing_string_declines_on_a_full_resolution_column(
    app: Flask, operator: FilterOperator
) -> None:
    """
    An engine that compares the whole instant still does not help a transform
    that drops the offset. On a TIMESTAMPTZ column with
    `extract(epoch from CAST(:value AS TIMESTAMP))`, a row at
    `2026-01-01 00:00:00Z` matches `event_time = '2026-01-01T01:00:00+01:00'`,
    but the cast discards the `+01:00` and the probe asks for the key an hour
    later -- so the mirror would exclude the row. Declined like any other
    offset-bearing value.
    """
    table = _table()

    with app.app_context():
        with patch(PROBE, return_value=[1767229200]) as probe:
            sql = _query(
                table,
                filter=[
                    {
                        "col": "event_time",
                        "op": operator.value,
                        "val": "2026-01-01T01:00:00+01:00",
                    }
                ],
            )

    probe.assert_not_called()
    assert "dt_epoch" not in sql


@pytest.mark.parametrize(
    "native_type, filter_value, probed",
    [
        # The engine compares `n = '1.0'` numerically and keeps the row holding
        # 1, so the probe has to see the 1 the row holds, not the 1.0 typed.
        ("INTEGER", "1.0", [1]),
        ("INTEGER", 1.0, [1]),
        # A non-integral value matches no integer row; nothing to protect.
        ("INTEGER", 1.5, [1.5]),
        # A REAL column is left alone: PostgreSQL renders the column's own
        # value as `'1'` but the literal `1.0` as `'1.0'`, so coercing would
        # mirror onto a key no matching row holds.
        ("REAL", 1, [1]),
        # A DECIMAL's text depends on a scale the spec does not expose.
        ("DECIMAL", 1, [1]),
    ],
)
def test_a_numeric_equality_is_probed_in_the_column_s_number_type(
    app: Flask, native_type: str, filter_value: Any, probed: list[Any]
) -> None:
    """
    A transform such as `CAST(:value AS TEXT)` answers differently for `1` and
    `1.0`, so probing at the number the filter happened to carry -- rather than
    the one the column stores -- mirrors onto a partition key no matching row
    holds.
    """
    table = _table(partition_column="region_key", mapped_column="n")
    table.columns.append(TableColumn(column_name="n", type=native_type))
    table.partition_mapped_column = "n"
    table.columns[-1].partition_value_transform = "CAST(:value AS TEXT)"
    table.columns[-1].partition_transform_is_monotonic = False

    with app.app_context():
        with patch(PROBE, return_value=["1"]) as probe:
            _query(
                table,
                filter=[
                    {
                        "col": "n",
                        "op": FilterOperator.EQUALS.value,
                        "val": filter_value,
                    }
                ],
            )

    assert probe.call_args.args[-1] == probed
    assert [type(value) for value in probe.call_args.args[-1]] == [
        type(value) for value in probed
    ]


def test_a_non_temporal_string_equality_is_unaffected(app: Flask) -> None:
    """
    Every string value is now offered to an ISO parse, so the text mapping most
    of this file exercises has to come out the other side unchanged: `'US'` does
    not parse, and a VARCHAR column's `convert_dttm` answers nothing either way.
    """
    table = _mapped_country_table()

    with app.app_context():
        with patch(PROBE, return_value=["us"]) as probe:
            sql = _query(
                table,
                filter=[
                    {"col": "country", "op": FilterOperator.EQUALS.value, "val": "US"}
                ],
            )

    assert probe.call_args.args[-1] == ["US"]
    assert "region_key = 'us'" in sql


def test_a_rounded_string_bound_dedupes_against_the_time_filter(app: Flask) -> None:
    """
    Rounding a string bound outward lands it on the same instant the chart's own
    time filter already contributed, so the two collapse into one request --
    which is what the dedupe in `_build_partition_mirror_predicates` promises
    and what a reader of "View query" expects to see.
    """
    table = _mapped_date_table()

    with app.app_context():
        with _rendering_dates_like_presto(table):
            with patch(PROBE, return_value=[1767571200, 1768953600]):
                sql = _query(
                    table,
                    granularity="event_date",
                    from_dttm=datetime(2026, 1, 5),
                    to_dttm=datetime(2026, 1, 20),
                    filter=[
                        {
                            "col": "event_date",
                            "op": FilterOperator.GREATER_THAN_OR_EQUALS.value,
                            "val": "2026-01-05 10:00:00",
                        }
                    ],
                )

    assert sql.count("dt_epoch >=") == 1


def test_one_probe_round_trip_per_query(app: Flask) -> None:
    """Mirror requests are collected and resolved together, not one at a time."""
    table = _table()

    with app.app_context():
        with patch(PROBE, return_value=[1767225600, 1769904000]) as probe:
            _query(
                table,
                granularity="event_time",
                from_dttm=datetime(2026, 1, 1),
                to_dttm=datetime(2026, 2, 1),
                filter=[
                    {
                        "col": "event_time",
                        "op": FilterOperator.TEMPORAL_RANGE.value,
                        "val": "2026-01-01 : 2026-02-01",
                    }
                ],
            )

    probe.assert_called_once()


def test_mirrored_predicates_reach_the_series_limit_subquery(app: Flask) -> None:
    """
    The mirrored predicate is appended to ``where_clause_and``, which the
    series-limit subquery reuses -- so pruning applies there too.
    """
    table = _table()

    with app.app_context():
        with patch(PROBE, return_value=[1767225600, 1769904000]):
            sql = _query(
                table,
                columns=["country"],
                metrics=["hits"],
                granularity="event_time",
                is_timeseries=True,
                from_dttm=datetime(2026, 1, 1),
                to_dttm=datetime(2026, 2, 1),
                timeseries_limit=5,
                timeseries_limit_metric="hits",
            )

    assert sql.count("dt_epoch >= 1767225600") >= 2


def _split_series_limit(sql: str) -> tuple[str, str]:
    """The ranking subqueries and the outer query, as separate text.

    The ranking subquery is joined twice (once on plain equality, once
    restricted to NULL-containing series), so both copies count as
    subquery text and neither as outer query.
    """
    _, marker, rest = sql.partition("JOIN (SELECT")
    assert marker, "expected a series-limit subquery"
    subquery, _, outer = rest.partition(") AS series_limit")
    head, marker, rest = outer.partition("JOIN (SELECT")
    if marker:
        null_subquery, _, tail = rest.partition(") AS series_limit_null")
        subquery += null_subquery
        outer = head + tail
    return subquery, outer


def test_the_series_limit_subquery_mirrors_the_inner_time_window(
    app: Flask,
) -> None:
    """
    The ranking subquery filters the *inner* window, not the outer one. On a
    time comparison `processing_time_offsets` shifts `from_dttm`/`to_dttm` to
    the comparison period and leaves `inner_*` on the original, so an
    outer-window mirror in the subquery demands partition keys from a period
    the subquery's own time filter excludes: the ranking comes back empty and
    the join drops the comparison series entirely.
    """
    table = _table()
    epochs = {
        datetime(2025, 1, 1): 1735689600,
        datetime(2025, 2, 1): 1738368000,
        datetime(2026, 1, 1): 1767225600,
        datetime(2026, 2, 1): 1769904000,
    }

    with app.app_context():
        with patch(
            PROBE, side_effect=lambda *args, **kwargs: [epochs[v] for v in args[-1]]
        ):
            sql = _query(
                table,
                columns=["country"],
                metrics=["hits"],
                granularity="event_time",
                is_timeseries=True,
                from_dttm=datetime(2025, 1, 1),
                to_dttm=datetime(2025, 2, 1),
                inner_from_dttm=datetime(2026, 1, 1),
                inner_to_dttm=datetime(2026, 2, 1),
                timeseries_limit=5,
                timeseries_limit_metric="hits",
            )

    subquery, outer = _split_series_limit(sql)

    # The subquery asks for the window its own time filter describes.
    assert "dt_epoch >= 1767225600" in subquery
    assert "dt_epoch >= 1735689600" not in subquery

    # The outer query still asks for the window it was given.
    assert "dt_epoch >= 1735689600" in outer
    assert "dt_epoch >= 1767225600" not in outer


def test_the_series_limit_prequery_mirrors_the_inner_window(app: Flask) -> None:
    """
    The other series-limit branch is already right, for a different reason: it
    re-enters `query()` with `inner_from_dttm or from_dttm` as its own
    `from_dttm`, so the mirrors are recomputed for the inner window rather than
    inherited. Pinned so a future refactor cannot quietly break the half that
    works.
    """
    table = _table()
    captured: list[dict[str, Any]] = []

    def _capture(query_obj: dict[str, Any]) -> Any:
        captured.append(query_obj)
        return MagicMock(df=pd.DataFrame({"country": []}))

    with app.app_context():
        with patch.object(table.database.db_engine_spec, "allows_joins", False):
            with patch(PROBE, return_value=[1767225600, 1769904000]):
                with patch.object(type(table), "query", side_effect=_capture):
                    _query(
                        table,
                        columns=["country"],
                        metrics=["hits"],
                        granularity="event_time",
                        is_timeseries=True,
                        from_dttm=datetime(2025, 1, 1),
                        to_dttm=datetime(2025, 2, 1),
                        inner_from_dttm=datetime(2026, 1, 1),
                        inner_to_dttm=datetime(2026, 2, 1),
                        timeseries_limit=5,
                        timeseries_limit_metric="hits",
                    )

    assert captured, "expected a prequery"
    assert captured[0]["from_dttm"] == datetime(2026, 1, 1)
    assert captured[0]["to_dttm"] == datetime(2026, 2, 1)


def test_one_probe_round_trip_when_both_windows_match(app: Flask) -> None:
    """
    The inner sink is collected unconditionally, but building its predicates a
    second time would cost a second probe round trip. Every query that is not a
    time comparison asks for the same thing twice, so the result is reused.
    """
    table = _table()

    with app.app_context():
        with patch(PROBE, return_value=[1767225600, 1769904000]) as probe:
            _query(
                table,
                columns=["country"],
                metrics=["hits"],
                granularity="event_time",
                is_timeseries=True,
                from_dttm=datetime(2026, 1, 1),
                to_dttm=datetime(2026, 2, 1),
                timeseries_limit=5,
                timeseries_limit_metric="hits",
            )

    probe.assert_called_once()


def test_the_series_limit_subquery_keeps_row_level_security(app: Flask) -> None:
    """
    The subquery takes a snapshot of `where_clause_and` from before the mirrors
    are appended. That snapshot has to be taken *after* row level security and
    the extras `where` go on, or swapping the mirrors would quietly drop them
    from the ranking subquery -- which for row level security would be a
    security bug, not a pruning one.
    """
    table = _table()

    with app.app_context():
        with patch.object(
            type(table),
            "get_sqla_row_level_filters",
            return_value=[sa.text("country = 'US'")],
        ):
            with patch(PROBE, return_value=[1767225600, 1769904000]):
                sql = _query(
                    table,
                    columns=["country"],
                    metrics=["hits"],
                    granularity="event_time",
                    is_timeseries=True,
                    from_dttm=datetime(2026, 1, 1),
                    to_dttm=datetime(2026, 2, 1),
                    timeseries_limit=5,
                    timeseries_limit_metric="hits",
                    extras={"where": "region_key <> 'x'"},
                )

    subquery, _ = _split_series_limit(sql)
    assert "country = 'US'" in subquery
    assert "region_key <> 'x'" in subquery


def _mapped_country_table() -> SqlaTable:
    """A string-column mapping: ``country`` onto ``region_key``."""
    return _table(
        transform="lower(:value)",
        monotonic=False,
        mapped_column="country",
        partition_mapped_column="country",
        partition_column="region_key",
    )


def test_string_equality_does_not_mirror_on_a_case_insensitive_engine(
    app: Flask,
) -> None:
    """
    `col = v` mirrors onto `partition_col = T(v)` on the strength of `col = v`
    implying `T(col) = T(v)` -- true of value equality, false of SQL equality
    under any comparison that is not byte-exact. With a case-insensitive
    collation a stored `country` of `'us'` satisfies a filter for `'US'` while
    the mirror `region_key = 'us'` is derived from `'US'` and excludes the row,
    so the chart loses it with nothing to indicate why.
    """
    table = _mapped_country_table()

    with app.app_context():
        with patch.object(
            table.database.db_engine_spec, "binary_string_comparison", False
        ):
            with patch(PROBE, return_value=["us"]) as probe:
                sql = _query(
                    table,
                    filter=[
                        {
                            "col": "country",
                            "op": FilterOperator.EQUALS.value,
                            "val": "US",
                        }
                    ],
                )

    assert "region_key" not in sql
    assert "country = 'US'" in sql
    probe.assert_not_called()


def test_string_equality_still_mirrors_on_a_byte_exact_engine(app: Flask) -> None:
    """
    The gate must not cost the feature its second canonical mapping on the
    engines it exists for, all of which compare text byte-exactly.
    """
    table = _mapped_country_table()

    with app.app_context():
        with patch(PROBE, return_value=["us"]):
            sql = _query(
                table,
                filter=[
                    {"col": "country", "op": FilterOperator.EQUALS.value, "val": "US"}
                ],
            )

    assert "region_key = 'us'" in sql


def test_a_numeric_mapped_column_is_unaffected_by_the_collation_gate(
    app: Flask,
) -> None:
    """Numeric comparison is exact on every engine."""
    table = _table(
        transform="CAST(:value AS STRING)",
        monotonic=False,
        mapped_column="dt_epoch",
        partition_mapped_column="dt_epoch",
        partition_column="region_key",
    )

    with app.app_context():
        with patch.object(
            table.database.db_engine_spec, "binary_string_comparison", False
        ):
            with patch(PROBE, return_value=["17"]):
                sql = _query(
                    table,
                    filter=[
                        {
                            "col": "dt_epoch",
                            "op": FilterOperator.EQUALS.value,
                            "val": 17,
                        }
                    ],
                )

    assert "region_key = '17'" in sql


def test_the_summary_withdraws_the_operators_the_query_path_withdraws(
    app: Flask,
) -> None:
    """
    The glyph reads `mirrorable_operators` off this summary, so the gate has to
    reach it or Explore would mark a filter chip as pruned while the generated
    SQL carries no partition predicate -- which is the whole class of bug the
    indicator work has been closing.
    """
    table = _mapped_country_table()

    with (
        app.app_context(),
        patch(
            "superset.connectors.sqla.models.known_mirror_verdict", return_value=True
        ),
    ):
        with patch.object(
            table.database.db_engine_spec, "binary_string_comparison", False
        ):
            summary = table.partition_filter_mapping_summary

        assert summary is not None
        assert summary["mirrorable_operators"] == []

        unguarded = table.partition_filter_mapping_summary

    assert unguarded is not None
    assert unguarded["mirrorable_operators"] == ["==", "IN"]


def test_extra_cache_keys_include_the_mapping(app: Flask) -> None:
    """
    The mapping changes the SQL a cached chart result came from, so it has to
    participate in the chart-data cache key or a mapping fix leaves stale pruned
    results behind.
    """
    table = _table()

    with app.app_context():
        keys = table.get_extra_cache_keys({})

    assert any("dt_epoch" in str(key) for key in keys)


def _cache_key_query_obj() -> QueryObjectDict:
    """A query object `get_extra_cache_keys` will actually build SQL from."""
    return {
        "columns": ["country"],
        "metrics": [],
        "granularity": "event_time",
        "is_timeseries": False,
        "from_dttm": datetime(2026, 1, 1),
        "to_dttm": datetime(2026, 2, 1),
    }


def test_extra_cache_key_extraction_does_not_probe(app: Flask) -> None:
    """
    `get_extra_cache_keys` builds the whole query when the dataset uses a macro
    like `current_username()`, and it runs unconditionally *before* the chart
    cache is consulted -- so probing there meant a synchronous warehouse round
    trip even on a cache hit. On a relative range the chart key is deliberately
    stable as time passes while the probe key moves every second, so the probe
    missed every single time.
    """
    table = _table()
    table.sql = "SELECT * FROM t WHERE user = '{{ current_username() }}'"

    with app.app_context():
        with patch(PROBE) as probe:
            table.get_extra_cache_keys(_cache_key_query_obj())

    probe.assert_not_called()


def test_suppressing_the_mirror_does_not_change_the_cache_key(app: Flask) -> None:
    """
    Skipping the probe during key extraction is only safe because the mirrors
    contribute nothing to `extra_cache_keys` -- those come from the Jinja
    template processor, and the mapping's own identity is appended separately.
    """
    table = _table()
    table.sql = "SELECT * FROM t WHERE user = '{{ current_username() }}'"
    # Spelled out rather than splatting `_cache_key_query_obj()`: that is a
    # `QueryObjectDict`, which carries keys `get_sqla_query` does not accept.
    bounds: dict[str, Any] = {
        "columns": ["country"],
        "metrics": [],
        "granularity": "event_time",
        "is_timeseries": False,
        "from_dttm": datetime(2026, 1, 1),
        "to_dttm": datetime(2026, 2, 1),
    }

    with app.app_context():
        with patch(PROBE, return_value=[1, 2]):
            mirrored = table.get_sqla_query(**bounds, mirror_partition_filters=True)
            plain = table.get_sqla_query(**bounds, mirror_partition_filters=False)

    assert mirrored.extra_cache_keys == plain.extra_cache_keys
    # And the suppression really did change the SQL, so the comparison above is
    # not vacuous.
    assert "dt_epoch" in str(
        mirrored.sqla_query.compile(compile_kwargs={"literal_binds": True})
    )
    assert "dt_epoch" not in str(
        plain.sqla_query.compile(compile_kwargs={"literal_binds": True})
    )


def test_extra_cache_keys_are_unchanged_without_a_mapping(app: Flask) -> None:
    """Cache keys must not churn for the entire installed base."""
    table = _table(partition_column=None)

    with app.app_context():
        assert table.get_extra_cache_keys({}) == []


# ---------------------------------------------------------------------------
# Time grains
# ---------------------------------------------------------------------------


def test_a_grain_bearing_equality_filter_does_not_mirror(app: Flask) -> None:
    """
    Drill-to-detail sends the clicked bucket as `==` plus the chart's grain, and
    the real predicate compares the *truncated* column. Mirroring the raw bucket
    start would keep only the rows at the bucket's first instant and silently
    drop the rest of the bucket.

    Deferred rather than unsafe: `==` on a bucket could become a two-sided
    range, but that needs a monotonic transform -- `EQUALS` mirrors without one
    today -- and a parse back into a datetime.
    """
    table = _table()

    with app.app_context():
        with patch(PROBE, return_value=[1767225600]):
            sql = _query(
                table,
                filter=[
                    {
                        "col": "event_time",
                        "op": FilterOperator.EQUALS.value,
                        "val": "2026-01-05",
                        "grain": "P1W",
                    }
                ],
            )

    assert "dt_epoch" not in sql


def test_a_grain_bearing_temporal_range_widens_both_bounds(app: Flask) -> None:
    """
    A grained range compares the truncated column, so the raw bounds it carries
    do not describe the rows it keeps. Widening both ends by one bucket is the
    smallest range guaranteed to contain all of them -- both ends, because which
    way a grain rounds is not knowable from its duration.
    """
    table = _table()

    with app.app_context():
        with patch(PROBE, return_value=[1, 2]) as probe:
            sql = _query(
                table,
                filter=[
                    {
                        "col": "event_time",
                        "op": FilterOperator.TEMPORAL_RANGE.value,
                        "val": "2026-01-08 : 2026-02-01",
                        "grain": "P1D",
                    }
                ],
            )

    assert probe.call_args.args[-1] == [
        datetime(2026, 1, 7),
        datetime(2026, 2, 2),
    ]
    assert "dt_epoch" in sql
    # Every mirrored upper bound is inclusive, widened or not -- see
    # `mirror_operator`. What this test pins is the widening of the *value*.
    assert "dt_epoch <= 2" in sql
    assert "dt_epoch >= 1" in sql


def test_a_grain_bearing_range_widens_a_month_across_the_boundary(
    app: Flask,
) -> None:
    """A month is not thirty days: the widening has to be calendar arithmetic."""
    table = _table()

    with app.app_context():
        with patch(PROBE, return_value=[1, 2]) as probe:
            _query(
                table,
                filter=[
                    {
                        "col": "event_time",
                        "op": FilterOperator.TEMPORAL_RANGE.value,
                        "val": "2026-01-31 : 2026-03-31",
                        "grain": "P1M",
                    }
                ],
            )

    assert probe.call_args.args[-1] == [
        datetime(2025, 12, 31),
        datetime(2026, 4, 30),
    ]


def test_a_forward_rounding_grain_still_mirrors(app: Flask) -> None:
    """
    ``WEEK_ENDING_SATURDAY`` rounds *forward* on Hive and Presto, which is
    exactly why the widening is symmetric: a floor-only version would drop up to
    a week of rows off the bottom of the range.
    """
    table = _table()

    with app.app_context():
        with patch(PROBE, return_value=[1, 2]) as probe:
            sql = _query(
                table,
                filter=[
                    {
                        "col": "event_time",
                        "op": FilterOperator.TEMPORAL_RANGE.value,
                        "val": "2026-01-08 : 2026-02-01",
                        "grain": "P1W/1970-01-03T00:00:00Z",
                    }
                ],
            )

    assert probe.call_args.args[-1] == [
        datetime(2026, 1, 1),
        datetime(2026, 2, 8),
    ]
    assert "dt_epoch" in sql


def test_an_addon_grain_still_does_not_mirror(app: Flask) -> None:
    """An operator-supplied grain has no width Superset can claim to know."""
    table = _table()

    with app.app_context():
        # An operator declares both halves: the label and the SQL that builds it.
        app.config["TIME_GRAIN_ADDONS"] = {"PT2S": "2 second"}
        app.config["TIME_GRAIN_ADDON_EXPRESSIONS"] = {
            "sqlite": {"PT2S": "DATETIME({col}, 'start of day')"}
        }
        try:
            with patch(PROBE, return_value=[1, 2]):
                sql = _query(
                    table,
                    filter=[
                        {
                            "col": "event_time",
                            "op": FilterOperator.TEMPORAL_RANGE.value,
                            "val": "2026-01-01 : 2026-02-01",
                            "grain": "PT2S",
                        }
                    ],
                )
        finally:
            app.config["TIME_GRAIN_ADDONS"] = {}
            app.config["TIME_GRAIN_ADDON_EXPRESSIONS"] = {}

    assert "dt_epoch" not in sql


def test_a_builtin_grain_an_operator_redefined_does_not_mirror(
    app: Flask,
) -> None:
    """
    ``TIME_GRAIN_ADDON_EXPRESSIONS`` can replace a built-in grain's SQL for one
    engine, so ``P1D`` there may have nothing to do with a day. The duration
    alone no longer bounds the displacement.
    """
    table = _table()

    with app.app_context():
        app.config["TIME_GRAIN_ADDON_EXPRESSIONS"] = {
            "sqlite": {"P1D": "DATETIME({col}, 'start of year')"}
        }
        try:
            with patch(PROBE, return_value=[1, 2]):
                sql = _query(
                    table,
                    filter=[
                        {
                            "col": "event_time",
                            "op": FilterOperator.TEMPORAL_RANGE.value,
                            "val": "2026-01-01 : 2026-02-01",
                            "grain": "P1D",
                        }
                    ],
                )
        finally:
            app.config["TIME_GRAIN_ADDON_EXPRESSIONS"] = {}

    assert "dt_epoch" not in sql


def test_widening_is_applied_after_the_timezone_adjustment(app: Flask) -> None:
    """
    The grain truncation happens in the frame the column is *stored* in, so the
    bucket width has to be added there too. Widening first and converting after
    lands an hour out across a DST boundary.
    """
    table = _table()
    table.extra = '{"timezone": "Europe/Berlin"}'

    with app.app_context():
        with patch(PROBE, return_value=[1, 2]) as probe:
            _query(
                table,
                filter=[
                    {
                        "col": "event_time",
                        "op": FilterOperator.TEMPORAL_RANGE.value,
                        "val": "2026-01-09 : 2026-01-10",
                        "grain": "P1D",
                    }
                ],
            )

    # Berlin is UTC+1 in January: adjust to 23:00 the day before, then widen.
    assert probe.call_args.args[-1] == [
        datetime(2026, 1, 7, 23, 0),
        datetime(2026, 1, 10, 23, 0),
    ]


def test_an_ungrained_filter_still_mirrors(app: Flask) -> None:
    """The grain guard must not cost pruning for the ordinary case."""
    table = _table()

    with app.app_context():
        with patch(PROBE, return_value=[1767225600, 1769904000]):
            sql = _query(
                table,
                filter=[
                    {
                        "col": "event_time",
                        "op": FilterOperator.TEMPORAL_RANGE.value,
                        "val": "2026-01-01 : 2026-02-01",
                    }
                ],
            )

    assert "dt_epoch" in sql
    assert "dt_epoch >= 1767225600" in sql
    assert "dt_epoch <= 1769904000" in sql


# ---------------------------------------------------------------------------
# NULL partition values
# ---------------------------------------------------------------------------


def test_rows_in_a_null_partition_survive_mirroring(app: Flask) -> None:
    """
    A mirrored comparison against NULL is NULL, so a row whose partition value
    is NULL is dropped by the mirror even when the real filter matches it. Hive
    and Impala park such rows in the default partition, and a transform that
    returns NULL for an input it cannot convert produces them on any engine.
    The mirror only has to be *no narrower* than the real filter, so widening it
    to admit NULL partitions keeps those rows while still pruning.
    """
    table = _table(
        transform="lower(:value)",
        monotonic=False,
        mapped_column="country",
        partition_mapped_column="country",
        partition_column="region_key",
    )

    with app.app_context():
        with patch(PROBE, return_value=["us"]):
            sql = _query(
                table,
                filter=[
                    {"col": "country", "op": FilterOperator.EQUALS.value, "val": "US"}
                ],
            )

    assert "region_key = 'us'" in sql
    assert "region_key IS NULL" in sql
    assert "OR" in sql


def test_the_null_escape_covers_the_in_path(app: Flask) -> None:
    """A row in a NULL partition is dropped by `IN` just as surely as by `=`."""
    table = _table(
        transform="lower(:value)",
        monotonic=False,
        mapped_column="country",
        partition_mapped_column="country",
        partition_column="region_key",
    )

    with app.app_context():
        with patch(PROBE, return_value=["us", "ca"]):
            sql = _query(
                table,
                filter=[
                    {
                        "col": "country",
                        "op": FilterOperator.IN.value,
                        "val": ["US", "CA"],
                    }
                ],
            )

    assert "region_key IN ('us', 'ca')" in sql
    assert "region_key IS NULL" in sql


def test_the_null_escape_wraps_the_whole_conjunction(app: Flask) -> None:
    """
    With two bounds the escape has to sit outside both. `a AND (b OR p IS NULL)`
    would still drop every NULL-partition row on the `a` comparison -- the bug
    the escape exists to prevent, one bound later.
    """
    table = _table()

    with app.app_context():
        with patch(PROBE, return_value=[1767225600, 1769904000]):
            sql = _query(
                table,
                filter=[
                    {
                        "col": "event_time",
                        "op": FilterOperator.TEMPORAL_RANGE.value,
                        "val": "2026-01-01 : 2026-02-01",
                    }
                ],
            )

    # SQLAlchemy drops the redundant inner parentheses; AND binds tighter than
    # OR, so this still parses as `(a AND b) OR p IS NULL`. What matters is that
    # the escape sits outside *both* comparisons, not between them.
    assert (
        "(dt_epoch >= 1767225600 AND dt_epoch <= 1769904000 OR dt_epoch IS NULL)"
    ) in sql


def test_a_mapping_that_emits_nothing_emits_no_bare_null_check(app: Flask) -> None:
    """
    The escape widens a predicate; with no predicate to widen it would be a
    bare `p IS NULL`, which keeps only the rows the mirror was meant to spare.
    """
    table = _table(monotonic=False)

    with app.app_context():
        with patch(PROBE, return_value=[1767225600]):
            sql = _query(
                table,
                filter=[
                    {
                        "col": "event_time",
                        "op": FilterOperator.GREATER_THAN.value,
                        "val": "2026-01-01",
                    }
                ],
            )

    assert "dt_epoch" not in sql


# ---------------------------------------------------------------------------
# The mirror has to use the value the real predicate binds
# ---------------------------------------------------------------------------


def test_a_mixed_number_in_list_is_probed_as_the_predicate_binds_it(
    app: Flask,
) -> None:
    """
    SQLAlchemy infers an `IN` bind's type from the first element, so a mixed
    int/float list has to be widened to float before binding or every later
    float truncates (#33206). That widening used to happen inside the `IN`
    branch, a hundred lines after the mirror had already copied the unwidened
    values -- so the probe was asked about `9007199254740993` while the query
    compared `9007199254740992.0`, and the mirror then pruned away the very
    partition the filter matched.
    """
    table = _table(
        transform="lower(:value)",
        monotonic=False,
        mapped_column="metric_value",
        partition_mapped_column="metric_value",
        partition_column="region_key",
    )
    table.columns.append(TableColumn(column_name="metric_value", type="DOUBLE"))
    for column in table.columns:
        if column.column_name == "metric_value":
            column.partition_value_transform = "lower(:value)"
            column.partition_transform_is_monotonic = False

    probed: list[list[Any]] = []

    def record(*args: Any, **kwargs: Any) -> list[Any]:
        probed.append(list(args[-1]))
        return ["a", "b"]

    with app.app_context():
        with patch(PROBE, side_effect=record):
            _query(
                table,
                filter=[
                    {
                        "col": "metric_value",
                        "op": FilterOperator.IN.value,
                        "val": ["9007199254740993", "1.5"],
                    }
                ],
            )

    # Both widened, so the probe sees what the predicate binds.
    assert probed == [[9007199254740992.0, 1.5]]


def test_a_literal_mixed_number_in_list_is_probed_unwidened(app: Flask) -> None:
    """
    A literal `IN` binds each member as its own typed literal, so it skips the
    widening above and keeps an integer beyond 2^53 exact. The mirror has to
    probe those same unwidened members, or it prunes away the partition holding
    the exact key the predicate compares.
    """
    table = _table(
        transform="lower(:value)",
        monotonic=False,
        mapped_column="metric_value",
        partition_mapped_column="metric_value",
        partition_column="region_key",
    )
    table.columns.append(TableColumn(column_name="metric_value", type="DOUBLE"))
    for column in table.columns:
        if column.column_name == "metric_value":
            column.partition_value_transform = "lower(:value)"
            column.partition_transform_is_monotonic = False

    probed: list[list[Any]] = []

    def record(*args: Any, **kwargs: Any) -> list[Any]:
        probed.append(list(args[-1]))
        return ["a", "b"]

    with app.app_context():
        with patch(PROBE, side_effect=record):
            sql = _query(
                table,
                filter=[
                    {
                        "col": "metric_value",
                        "op": FilterOperator.IN.value,
                        "val": [9007199254740993, 1.5],
                        "is_literal": True,
                    }
                ],
            )

    assert probed == [[9007199254740993, 1.5]]
    assert "metric_value IN (9007199254740993, 1.5)" in sql
    assert "region_key IN ('a', 'b')" in sql


def test_a_literal_boolean_is_probed_as_the_engine_literal_it_binds(
    app: Flask,
) -> None:
    """
    Strict-boolean engines bind `true()`/`false()` rather than Python booleans
    (see `coerce_boolean_for_sql`). A literal filter skips
    `filter_values_handler` but applies that same coercion before the mirror
    collects `eq`, so it probes exactly what an ordinary filter probes.
    """
    table = _table(
        transform="lower(:value)",
        monotonic=False,
        mapped_column="flag",
        partition_mapped_column="flag",
        partition_column="region_key",
    )
    table.columns.append(TableColumn(column_name="flag", type="BOOLEAN"))
    for column in table.columns:
        if column.column_name == "flag":
            column.partition_value_transform = "lower(:value)"
            column.partition_transform_is_monotonic = False

    def run(predicate: dict[str, Any]) -> tuple[list[list[Any]], str]:
        probed: list[list[Any]] = []

        def record(*args: Any, **kwargs: Any) -> list[Any]:
            probed.append(list(args[-1]))
            return ["a", "b"]

        with app.app_context():
            with patch.object(
                table.database.db_engine_spec,
                "coerce_boolean_for_sql",
                classmethod(lambda cls, value: sa.true() if value else sa.false()),
            ):
                with patch(PROBE, side_effect=record):
                    sql = _query(table, filter=[predicate])
        return probed, sql

    ordinary = {"col": "flag", "op": FilterOperator.IN.value, "val": [True, False]}
    literal_probed, literal_sql = run({**ordinary, "is_literal": True})

    assert literal_probed == [[RawProbeValue(sql="1"), RawProbeValue(sql="0")]]
    assert (literal_probed, literal_sql) == run(ordinary)
    assert "flag IN (true, false)" in literal_sql


def test_a_mixed_number_probe_result_is_bound_as_one_type(app: Flask) -> None:
    """
    The same inference, one step later and on the other side of the probe. The
    probe answers per value, so a transform over a mixed-number filter can
    answer with a mixed-number *partition key*: results of `[33, 29.02]` bound
    through `in_` emitted `dt_epoch IN (33, 29)` and pruned away the
    partition holding `29.02`.

    Mapped onto the numeric partition key rather than the text one, because
    that is the only kind of key a mixed-number result belongs on -- the type
    gate holds a text key to text results.
    """
    table = _table(
        transform="lower(:value)",
        monotonic=False,
        mapped_column="country",
        partition_mapped_column="country",
    )

    with app.app_context():
        with patch(PROBE, return_value=[33, 29.02]):
            sql = _query(
                table,
                filter=[
                    {
                        "col": "country",
                        "op": FilterOperator.IN.value,
                        "val": ["US", "CA"],
                    }
                ],
            )

    assert "dt_epoch IN (33.0, 29.02)" in sql
    assert "29)" not in sql


def test_an_epoch_millisecond_equality_is_probed_as_the_predicate_renders_it(
    app: Flask,
) -> None:
    """
    `filter_values_handler` turns an epoch-millisecond value on a temporal
    column into engine SQL rather than a value -- what drill-to-detail and
    cross-filters send. That cannot be the value of a bind parameter, so the
    probe's compilation raised and the query silently lost its pruning.

    Carried as text it substitutes instead, which is also what the preview path
    already does with the same input.
    """
    table = _table()

    probed: list[list[Any]] = []

    def record(*args: Any, **kwargs: Any) -> list[Any]:
        probed.append(list(args[-1]))
        return [1767261600]

    with app.app_context():
        with patch(PROBE, side_effect=record):
            sql = _query(
                table,
                filter=[
                    {
                        "col": "event_time",
                        "op": FilterOperator.EQUALS.value,
                        "val": 1767261600000,
                    }
                ],
            )

    assert probed == [[RawProbeValue("'2026-01-01 10:00:00'")]]
    assert "dt_epoch = 1767261600" in sql


def test_an_epoch_millisecond_equality_still_mirrors_on_a_date_column(
    app: Flask,
) -> None:
    """
    The counterpart of the unreadable-string decline, and the reason that gate
    asks whether the value is a `str`.

    `_as_probe_input` has already run by then, so an epoch-millisecond bound --
    what drill-to-detail and cross-filters send -- arrives as a `RawProbeValue`
    rather than as text. Reading it as an instant is hopeless and declining it
    would be wrong: the engine rendered that literal itself, at its own
    resolution, so it is the one value on this path with nothing left to
    resolve. Catching it in the string branch would cost drill-to-detail its
    pruning on every DATE column.
    """
    table = _mapped_date_table()

    probed: list[list[Any]] = []

    def record(*args: Any, **kwargs: Any) -> list[Any]:
        probed.append(list(args[-1]))
        return [1767225600]

    with app.app_context():
        with _rendering_dates_like_presto(table):
            with patch(PROBE, side_effect=record):
                sql = _query(
                    table,
                    filter=[
                        {
                            "col": "event_date",
                            "op": FilterOperator.EQUALS.value,
                            "val": 1767261600000,
                        }
                    ],
                )

    assert probed == [[RawProbeValue("DATE '2026-01-01'")]]
    assert "dt_epoch = 1767225600" in sql


def test_an_epoch_millisecond_in_filter_is_probed_element_wise(app: Flask) -> None:
    """Same for the list form, which is the one a cross-filter builds."""
    table = _table()

    probed: list[list[Any]] = []

    def record(*args: Any, **kwargs: Any) -> list[Any]:
        probed.append(list(args[-1]))
        return [1767261600, 1767348000]

    with app.app_context():
        with patch(PROBE, side_effect=record):
            sql = _query(
                table,
                filter=[
                    {
                        "col": "event_time",
                        "op": FilterOperator.IN.value,
                        "val": [1767261600000, 1767348000000],
                    }
                ],
            )

    assert probed == [
        [
            RawProbeValue("'2026-01-01 10:00:00'"),
            RawProbeValue("'2026-01-02 10:00:00'"),
        ]
    ]
    assert "dt_epoch IN (1767261600, 1767348000)" in sql


def test_an_array_column_is_probed_with_the_literal_the_predicate_compares(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    An array column's predicate is not built from the handled filter values at
    all: it parses the pasted literal into elements, coerces them to the
    array's element type and asks the engine spec for its own array syntax. So
    mirroring the handled value probed the transform at something the query
    never compares.

    ClickHouse is the only spec implementing `array_literal`, so it is the only
    engine this branch is reachable on.
    """
    # ClickHouse stands in for its SQL dialect; it does not advertise partition
    # mapping support, which the query path otherwise requires.
    monkeypatch.setattr(ClickHouseEngineSpec, "supports_partition_filter_mapping", True)
    table = _table(
        transform="lower(:value)",
        monotonic=False,
        mapped_column="tags",
        partition_mapped_column="tags",
        partition_column="region_key",
    )
    table.columns.append(TableColumn(column_name="tags", type="Array(Int32)"))
    for column in table.columns:
        if column.column_name == "tags":
            column.partition_value_transform = "lower(:value)"
            column.partition_transform_is_monotonic = False

    probed: list[list[Any]] = []

    def record(*args: Any, **kwargs: Any) -> list[Any]:
        probed.append(list(args[-1]))
        return ["us"]

    with app.app_context():
        with patch(PROBE, side_effect=record):
            with patch.object(
                type(table.database),
                "db_engine_spec",
                new_callable=lambda: property(lambda self: ClickHouseEngineSpec),
            ):
                _query(
                    table,
                    filter=[
                        {
                            "col": "tags",
                            "op": FilterOperator.EQUALS.value,
                            "val": "[1, 2]",
                        }
                    ],
                )

    # Rendered SQL rather than a bound value, because an array literal is an
    # expression -- and the elements coerced to the column's element type,
    # which is what keeps `array(1, 2)` from becoming `array('1', '2')`.
    assert probed == [[RawProbeValue("array(1, 2)")]]


def test_an_array_element_the_driver_cannot_write_declines_the_mirror(
    app: Flask, every_engine_supports_partition_filter_mapping: None
) -> None:
    """
    The element has to be checked before the engine spec renders it: once the
    elements are inside ``array(...)`` there is no single value left for a
    parse of the finished literal to be compared against.
    """
    table = _on_postgres(
        _table(
            transform="lower(:value)",
            monotonic=False,
            mapped_column="tags",
            partition_mapped_column="tags",
            partition_column="region_key",
        )
    )
    table.columns.append(TableColumn(column_name="tags", type="Array(String)"))
    for column in table.columns:
        if column.column_name == "tags":
            column.partition_value_transform = "lower(:value)"
            column.partition_transform_is_monotonic = False

    def query(value: str) -> str:
        with patch.object(
            type(table.database),
            "db_engine_spec",
            new_callable=lambda: property(lambda self: ClickHouseEngineSpec),
        ):
            return _query(
                table,
                filter=[
                    {"col": "tags", "op": FilterOperator.EQUALS.value, "val": value}
                ],
            )

    with app.app_context():
        # A plain element mirrors, so the decline below is the escaping check's
        # and not the engine gate's.
        with patch(PROBE, return_value=["us"]):
            assert "region_key" in query("['ab']")
        with patch(PROBE, return_value=["us"]) as probe:
            sql = query("['a\\\\b']")

    probe.assert_not_called()
    assert "region_key" not in sql


# ---------------------------------------------------------------------------
# `time_groupby_inline`
# ---------------------------------------------------------------------------


def test_no_inner_time_mirror_when_the_subquery_gets_no_time_filter(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    The ranking subquery's time predicate is skipped on a
    `time_groupby_inline` engine -- the time grouping is inlined instead -- but
    the inner time *mirror* was added regardless. That left the mirror as the
    only predicate narrowing the subquery to a window nothing else in the query
    mentions, so the ranking was computed over a different span from the one
    asked for and which series came back "top" could change just because
    mapping was enabled.

    The window-independent filter mirrors are a different matter and stay: they
    correspond to `where_clause_and`, which the subquery does receive.
    """
    # ClickHouse stands in for its SQL dialect; it does not advertise partition
    # mapping support, which the query path otherwise requires.
    monkeypatch.setattr(ClickHouseEngineSpec, "supports_partition_filter_mapping", True)
    table = _table()
    epochs = {
        datetime(2025, 1, 1): 1735689600,
        datetime(2025, 2, 1): 1738368000,
    }

    with app.app_context():
        with patch(
            PROBE, side_effect=lambda *args, **kwargs: [epochs[v] for v in args[-1]]
        ):
            with patch.object(
                type(table.database),
                "db_engine_spec",
                new_callable=lambda: property(lambda self: ClickHouseEngineSpec),
            ):
                sql = _query(
                    table,
                    columns=["country"],
                    metrics=["hits"],
                    granularity="event_time",
                    is_timeseries=True,
                    from_dttm=datetime(2025, 1, 1),
                    to_dttm=datetime(2025, 2, 1),
                    timeseries_limit=5,
                    timeseries_limit_metric="hits",
                )

    subquery, outer = _split_series_limit(sql)

    # No time predicate in the subquery, so no time mirror either.
    assert "event_time >=" not in subquery
    assert "dt_epoch >=" not in subquery

    # The outer query, which does carry the time filter, still prunes.
    assert "dt_epoch >= 1735689600" in outer


def test_no_inner_mirror_for_main_dttm_which_the_subquery_never_filters(
    app: Flask,
) -> None:
    """
    `always_filter_main_dttm` adds a second time predicate on `main_dttm_col`,
    and this branch only runs when that is a *different* column from the one
    the chart grouped by. The ranking subquery's own time predicate is built on
    the grouped column, so it never carries a `main_dttm_col` predicate at all
    -- there is nothing there for an inner mirror to stand in for.

    Guarding the inner mirror on `time_groupby_inline` asked the wrong
    question: "does the subquery get *a* time filter", not "does it get one on
    this column". Since the mapping tracks `main_dttm_col` here, the grouped
    column's own mirror sites record nothing, so the mirror was the sole
    predicate narrowing the ranking to a window nothing else in the subquery
    mentioned, and which series ranked top moved just because mapping was on.
    """
    table = _table()
    table.always_filter_main_dttm = True

    with app.app_context():
        with patch(PROBE, return_value=[1767225600, 1769904000]):
            sql = _query(
                table,
                columns=["country"],
                metrics=["hits"],
                granularity="other_time",
                is_timeseries=True,
                from_dttm=datetime(2026, 1, 1),
                to_dttm=datetime(2026, 2, 1),
                timeseries_limit=5,
                timeseries_limit_metric="hits",
            )

    subquery, outer = _split_series_limit(sql)

    # The subquery filters `other_time`, the grouped column, and nothing else.
    assert "other_time >=" in subquery
    assert "dt_epoch" not in subquery

    # The outer query does filter `main_dttm_col`, so it still prunes.
    assert "dt_epoch >= 1767225600" in outer
    assert "dt_epoch <= 1769904000" in outer


def test_a_null_member_of_an_in_list_declines_the_whole_mirror(app: Flask) -> None:
    """
    The NULL tests elsewhere cover a NULL *probe result*; this covers a NULL
    member of the filter's own list, which is a different guard.

    A `None` in an `IN` list widens the real predicate to
    `country IS NULL OR country IN ('US')`. Mirroring only the non-null members
    would be *narrower* than that, so the list has to decline entire. With
    `coalesce(lower(:value), 'unknown')`, mirroring the rest would emit
    `region_key IN ('us')` and drop a row with `country IS NULL,
    region_key = 'unknown'` -- a row the original filter keeps.

    The probe is booby-trapped rather than stubbed: the decline happens before
    any transform is evaluated, so reaching the warehouse at all is the defect.
    """
    table = _table(
        transform="coalesce(lower(:value), 'unknown')",
        monotonic=False,
        mapped_column="country",
        partition_mapped_column="country",
        partition_column="region_key",
    )

    with app.app_context():
        with patch(PROBE, side_effect=AssertionError("the probe must not run")):
            sql = _query(
                table,
                filter=[
                    {
                        "col": "country",
                        "op": FilterOperator.IN.value,
                        "val": ["US", None],
                    }
                ],
            )

    assert "region_key" not in sql


def test_an_array_partition_column_gets_no_mirror(app: Flask) -> None:
    """
    Nothing in this module looked at whether the partition key is an array.

    `handle_comparison_filter` emits a bare ``col = value``, so an
    ``Array(Int32)`` partition key took the scalar the transform returned and
    mirrored as ``region_keys = 5``; a PostgreSQL ``text[]`` key takes
    ``region_keys = 'us'`` the same way. Neither is an operator the engine has,
    and by then the predicate is in the statement -- so the chart errored
    instead of losing its pruning, which is the one outcome this feature may
    not have.

    It is refused for the *mapping*, since an array holds no scalar at all and
    there is no result that could compare: `resolve_partition_mapping` declines
    it before any probe, so the warehouse is not asked either. The mapped
    column is numeric here because `equality_mirrors_safely` withdraws ``=`` on
    a text column under ClickHouse anyway, which would mask the gate under test.
    """
    table = _table(
        transform=":value + 0",
        monotonic=False,
        mapped_column="dt_epoch",
        partition_mapped_column="dt_epoch",
        partition_column="region_keys",
    )
    table.columns.append(TableColumn(column_name="region_keys", type="Array(Int32)"))

    with app.app_context():
        with patch(PROBE, return_value=[5]) as probe:
            with patch.object(
                type(table.database),
                "db_engine_spec",
                new_callable=lambda: property(lambda self: ClickHouseEngineSpec),
            ):
                sql = _query(
                    table,
                    filter=[
                        {
                            "col": "dt_epoch",
                            "op": FilterOperator.EQUALS.value,
                            "val": 5,
                        }
                    ],
                )

    # Declined before the probe -- no round trip for a mapping that can never
    # mirror -- and nothing is mirrored onto the array.
    assert not probe.called
    assert "region_keys" not in sql
    # The filter itself is untouched: the query is still correct, it just reads
    # every partition.
    assert "dt_epoch = 5" in sql


# ---------------------------------------------------------------------------
# A partition column the source no longer has
# ---------------------------------------------------------------------------


def _warehouse_table(
    tmp_path: Path,
    *,
    source_partition_column: str | None,
    partition_expression: str | None = None,
    partition_column_name: str = "dt_key",
) -> SqlaTable:
    """
    A dataset over a real SQLite table, mapped ``event_time`` -> ``dt_key``.

    The dataset's cached columns always include ``dt_key``; ``source_partition_column``
    is what the physical table actually has. ``None`` is a column dropped at the
    source, a different name is one renamed there -- in both cases Superset's
    metadata is stale until someone runs "Sync columns from source".

    ``partition_expression`` makes ``dt_key`` a calculated column, in which case
    ``source_partition_column`` is the physical column the expression reads.
    """
    path = tmp_path / "warehouse.db"
    source_columns = [
        sa.Column("event_time", sa.String),
        sa.Column("country", sa.String),
    ]
    rows: list[dict[str, Any]] = [
        {"event_time": "2026-01-05 00:00:00", "country": "US"},
        {"event_time": "2026-03-05 00:00:00", "country": "FR"},
    ]
    if source_partition_column:
        source_columns.append(sa.Column(source_partition_column, sa.Integer))
        for row in rows:
            row[source_partition_column] = int(row["event_time"][:10].replace("-", ""))
    source = sa.Table("web_events", sa.MetaData(), *source_columns)
    engine = sa.create_engine(f"sqlite:///{path}")
    with engine.begin() as connection:
        source.create(connection)
        connection.execute(sa.insert(source), rows)
    engine.dispose()
    database = Database(database_name="warehouse", sqlalchemy_uri=f"sqlite:///{path}")
    table = SqlaTable(
        table_name="web_events",
        database=database,
        main_dttm_col="event_time",
        columns=[
            TableColumn(
                column_name="event_time",
                is_dttm=True,
                type="TIMESTAMP",
                partition_value_transform="CAST(strftime('%Y%m%d', :value) AS INTEGER)",
                partition_transform_is_monotonic=True,
            ),
            TableColumn(column_name="country", type="TEXT"),
            TableColumn(
                column_name=partition_column_name,
                type="INTEGER",
                expression=partition_expression,
            ),
        ],
    )
    table.partition_column = partition_column_name
    return table


def _run_january_chart(table: SqlaTable) -> Any:
    """A time-ranged chart that never references the partition column."""
    return table.query(
        {
            "columns": ["country"],
            "metrics": [],
            "orderby": [],
            "extras": {},
            "filter": [],
            "granularity": "event_time",
            "is_timeseries": False,
            "from_dttm": datetime(2026, 1, 1),
            "to_dttm": datetime(2026, 2, 1),
        }
    )


def test_a_time_ranged_chart_prunes_when_the_source_has_the_partition_column(
    app: Flask, tmp_path: Path
) -> None:
    """Control for the tests below: the mirror is really in the executed SQL."""
    table = _warehouse_table(tmp_path, source_partition_column="dt_key")

    with app.app_context():
        result = _run_january_chart(table)

    assert result.status == QueryStatus.SUCCESS, result.error_message
    assert "dt_key >= 20260101" in result.query
    assert result.df["country"].tolist() == ["US"]


@pytest.mark.parametrize("source_partition_column", [None, "dt_key_renamed"])
def test_a_partition_column_missing_at_the_source_leaves_charts_unpruned(
    app: Flask, tmp_path: Path, source_partition_column: str | None
) -> None:
    """
    The mirror is only an optimisation, so a partition column the warehouse no
    longer has may cost the query its pruning but never the chart.

    ``resolve_partition_mapping`` reads the dataset's cached columns, which
    still list the column until a sync, so the predicate is emitted into the
    statement and the warehouse rejects it -- for a chart that does not even
    select the column.
    """
    table = _warehouse_table(tmp_path, source_partition_column=source_partition_column)

    with app.app_context():
        result = _run_january_chart(table)

    assert result.status == QueryStatus.SUCCESS, result.error_message
    assert "dt_key" not in result.query
    assert result.df["country"].tolist() == ["US"]


def test_a_calculated_partition_column_prunes_while_its_source_column_exists(
    app: Flask, tmp_path: Path
) -> None:
    """Control: a calculated partition key is inlined into the mirror."""
    table = _warehouse_table(
        tmp_path,
        source_partition_column="source_key",
        partition_expression="source_key + 0",
    )

    with app.app_context():
        result = _run_january_chart(table)

    assert result.status == QueryStatus.SUCCESS, result.error_message
    assert "(source_key + 0) >= 20260101" in result.query
    assert result.df["country"].tolist() == ["US"]


def test_a_calculated_partition_column_whose_source_column_is_gone_stays_unpruned(
    app: Flask, tmp_path: Path
) -> None:
    """
    The mirror inlines a calculated column's expression, so the warehouse's
    complaint is about a column the expression reads and never names the
    partition column itself. Recovery therefore cannot hinge on the error
    mentioning ``dt_key``.
    """
    table = _warehouse_table(
        tmp_path,
        source_partition_column=None,
        partition_expression="source_key + 0",
    )

    with app.app_context():
        result = _run_january_chart(table)

    assert result.status == QueryStatus.SUCCESS, result.error_message
    assert "source_key" not in result.query
    assert result.df["country"].tolist() == ["US"]


# ---------------------------------------------------------------------------
# Which warehouse failures are attributed to the mirror
# ---------------------------------------------------------------------------


@contextmanager
def _rejecting_statements_that_mention(
    trigger: str, error: BaseException
) -> Iterator[list[str]]:
    """
    Make the warehouse reject any statement whose SQL contains ``trigger``.

    Stands in for an engine whose wording and exception class the test wants to
    choose; everything else runs against the real table. Yields the SQL of every
    chart statement that reached the warehouse.
    """
    executed: list[str] = []
    real_get_df = Database.get_df

    def get_df(self: Database, sql: str, *args: Any, **kwargs: Any) -> Any:
        if "FROM web_events" in sql:
            executed.append(sql)
            if trigger in sql:
                raise error
        return real_get_df(self, sql, *args, **kwargs)

    with patch.object(Database, "get_df", get_df):
        yield executed


def test_a_mapped_warehouse_error_for_a_missing_partition_column_is_recovered(
    app: Flask, tmp_path: Path
) -> None:
    """
    Engines convert driver errors into ``SupersetDBAPIError`` subclasses
    (``get_dbapi_mapped_exception``), which derive from ``SupersetException``.
    A missing-column rejection arriving that way is still a warehouse
    rejection of the statement and has to be recovered like a raw driver error.
    """
    table = _warehouse_table(tmp_path, source_partition_column=None)
    mapped: list[Exception] = []

    def map_exception(cls: Any, exception: Exception) -> Exception:
        mapped.append(exception)
        return SupersetDBAPIProgrammingError(str(exception))

    with (
        app.app_context(),
        patch.object(
            SqliteEngineSpec,
            "get_dbapi_mapped_exception",
            classmethod(map_exception),
        ),
    ):
        result = _run_january_chart(table)

    assert mapped, "the rejection did not go through the engine exception mapping"
    assert result.status == QueryStatus.SUCCESS, result.error_message
    assert "dt_key" not in result.query
    assert result.df["country"].tolist() == ["US"]


@pytest.mark.parametrize(
    ("partition_column", "error"),
    [
        pytest.param(
            "dt_key",
            sqlite3.OperationalError("no such column: dt_key"),
            id="raw-driver-error",
        ),
        pytest.param(
            "dt_key",
            SupersetDBAPIProgrammingError(
                "Invalid table alias or column reference 'dt_key'"
            ),
            id="mapped-programming-error",
        ),
        pytest.param(
            "dt_key",
            SupersetDBAPIOperationalError("Unknown column DT_KEY"),
            id="mapped-operational-error-any-case",
        ),
        pytest.param(
            "$dt_key",
            sqlite3.OperationalError("Column '$dt_key' cannot be resolved"),
            id="name-starting-with-punctuation",
        ),
        pytest.param(
            "dt_key$",
            sqlite3.OperationalError("column `dt_key$` does not exist"),
            id="name-ending-with-punctuation",
        ),
        pytest.param(
            "Dt_Key",
            sqlite3.OperationalError('column "Dt_Key" does not exist'),
            id="quoted-mixed-case-name",
        ),
    ],
)
def test_a_rejection_naming_the_partition_column_is_retried_without_the_mirror(
    app: Flask, tmp_path: Path, partition_column: str, error: Exception
) -> None:
    """
    The rejection is injected rather than produced by SQLite, so the identifier
    spellings do not depend on how SQLite treats an unknown quoted name.
    """
    table = _warehouse_table(
        tmp_path,
        source_partition_column=None,
        partition_column_name=partition_column,
    )

    with (
        app.app_context(),
        _rejecting_statements_that_mention(partition_column, error) as executed,
    ):
        result = _run_january_chart(table)

    assert result.status == QueryStatus.SUCCESS, result.error_message
    assert len(executed) == 2
    assert partition_column in executed[0]
    assert partition_column not in executed[1]
    assert result.df["country"].tolist() == ["US"]


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(
            SupersetDBAPIOperationalError("Query exceeded the maximum time limit"),
            id="mapped-error-not-naming-the-column",
        ),
        pytest.param(
            sqlite3.OperationalError("no such column: x$dt_key"),
            id="another-identifier-ending-in-the-name",
        ),
        pytest.param(
            sqlite3.OperationalError("no such column: my_dt_key"),
            id="another-identifier-containing-the-name",
        ),
        pytest.param(
            QueryObjectValidationError("Db engine did not return dt_key"),
            id="validation-error",
        ),
    ],
)
def test_a_failure_that_does_not_implicate_the_mirror_is_not_retried(
    app: Flask, tmp_path: Path, error: Exception
) -> None:
    table = _warehouse_table(tmp_path, source_partition_column=None)

    with (
        app.app_context(),
        _rejecting_statements_that_mention("dt_key", error) as executed,
    ):
        result = _run_january_chart(table)

    assert result.status == QueryStatus.FAILED
    assert len(executed) == 1
    assert str(error) in (result.error_message or "")


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(
            SupersetTimeoutException(
                error_type=SupersetErrorType.BACKEND_TIMEOUT_ERROR,
                message="Timed out running a statement over dt_key",
                level=ErrorLevel.ERROR,
            ),
            id="timeout",
        ),
        pytest.param(
            SupersetSecurityException(
                SupersetError(
                    message="Access to dt_key is denied",
                    error_type=SupersetErrorType.DATASOURCE_SECURITY_ACCESS_ERROR,
                    level=ErrorLevel.ERROR,
                )
            ),
            id="security",
        ),
    ],
)
def test_superset_control_flow_errors_naming_the_column_are_not_retried(
    app: Flask, tmp_path: Path, error: Exception
) -> None:
    table = _warehouse_table(tmp_path, source_partition_column=None)

    with (
        app.app_context(),
        _rejecting_statements_that_mention("dt_key", error) as executed,
    ):
        with pytest.raises(type(error)):
            _run_january_chart(table)

    assert len(executed) == 1


def test_a_chart_selecting_the_missing_column_surfaces_the_genuine_error(
    app: Flask, tmp_path: Path
) -> None:
    """
    Dropping the mirror cannot help a statement that projects the column itself.
    Whatever recovery is attempted, the error the user sees must be the
    warehouse's rejection of the statement that actually ran, and the reported
    query is that statement, not the mirrored one that was abandoned.
    """
    table = _warehouse_table(tmp_path, source_partition_column=None)

    with app.app_context():
        result = table.query(
            {
                "columns": ["country", "dt_key"],
                "metrics": [],
                "orderby": [],
                "extras": {},
                "filter": [],
                "granularity": "event_time",
                "is_timeseries": False,
                "from_dttm": datetime(2026, 1, 1),
                "to_dttm": datetime(2026, 2, 1),
            }
        )

    assert result.status == QueryStatus.FAILED
    assert result.error_message == "no such column: dt_key"
    assert "dt_key >= " not in result.query


def test_a_rejection_naming_a_column_the_expression_reads_is_retried(
    app: Flask, tmp_path: Path
) -> None:
    table = _warehouse_table(
        tmp_path, source_partition_column=None, partition_expression="source_key + 0"
    )
    error = SupersetDBAPIProgrammingError("Column 'SOURCE_KEY' cannot be resolved")

    with (
        app.app_context(),
        _rejecting_statements_that_mention("source_key", error) as executed,
    ):
        result = _run_january_chart(table)

    assert result.status == QueryStatus.SUCCESS, result.error_message
    assert len(executed) == 2
    assert "source_key" not in executed[1]


def test_a_retry_that_also_fails_surfaces_its_own_error(
    app: Flask, tmp_path: Path
) -> None:
    """
    The unmirrored statement is the one the user would have run without the
    feature, so when it fails too, its error is the one that explains why.
    """
    table = _warehouse_table(tmp_path, source_partition_column=None)
    executed: list[str] = []

    real_get_df = Database.get_df

    def get_df(self: Database, sql: str, *args: Any, **kwargs: Any) -> Any:
        if "FROM web_events" not in sql:
            return real_get_df(self, sql, *args, **kwargs)
        executed.append(sql)
        if "dt_key" in sql:
            raise sqlite3.OperationalError("no such column: dt_key")
        raise sqlite3.OperationalError("disk I/O error")

    with app.app_context(), patch.object(Database, "get_df", get_df):
        result = _run_january_chart(table)

    assert result.status == QueryStatus.FAILED
    assert len(executed) == 2
    assert result.error_message == "disk I/O error"
    assert "dt_key" not in result.query


def test_a_chart_selecting_the_missing_column_is_attempted_twice_and_fails_once(
    app: Flask, tmp_path: Path
) -> None:
    table = _warehouse_table(tmp_path, source_partition_column=None)

    with (
        app.app_context(),
        _rejecting_statements_that_mention(
            "dt_key", sqlite3.OperationalError("no such column: dt_key")
        ) as executed,
    ):
        result = table.query(
            {
                "columns": ["country", "dt_key"],
                "metrics": [],
                "orderby": [],
                "extras": {},
                "filter": [],
                "granularity": "event_time",
                "is_timeseries": False,
                "from_dttm": datetime(2026, 1, 1),
                "to_dttm": datetime(2026, 2, 1),
            }
        )

    assert result.status == QueryStatus.FAILED
    assert result.error_message == "no such column: dt_key"
    assert len(executed) == 2
    assert "dt_key >= " in executed[0]
    assert "dt_key >= " not in executed[1]


def test_a_series_limited_chart_recovers_with_one_retry(
    app: Flask, tmp_path: Path
) -> None:
    """
    The ranking subquery carries its own copy of the mirror, and both go with
    the single retry.
    """
    table = _warehouse_table(tmp_path, source_partition_column=None)
    error = sqlite3.OperationalError("no such column: dt_key")

    with (
        app.app_context(),
        _rejecting_statements_that_mention("dt_key", error) as executed,
    ):
        result = table.query(
            {
                "columns": ["country"],
                "metrics": [
                    {
                        "expressionType": "SQL",
                        "sqlExpression": "COUNT(*)",
                        "label": "hits",
                    }
                ],
                "orderby": [],
                "extras": {},
                "filter": [],
                "granularity": "event_time",
                "is_timeseries": True,
                "series_columns": ["country"],
                "series_limit": 1,
                "from_dttm": datetime(2026, 1, 1),
                "to_dttm": datetime(2026, 2, 1),
            }
        )

    assert result.status == QueryStatus.SUCCESS, result.error_message
    assert len(executed) == 2
    assert "dt_key" in executed[0]
    assert "dt_key" not in executed[1]
    assert result.df["country"].tolist() == ["US"]
    assert list(result.df.columns) == ["__timestamp", "country", "hits"]


# ---------------------------------------------------------------------------
# The retried statement goes through the disallowed SQL gate
# ---------------------------------------------------------------------------


@contextmanager
def _rendering_the_unmirrored_query_as(sql: str) -> Iterator[None]:
    """
    Make the render without the partition mirror come out as ``sql``.

    Stands in for a template whose output differs from one render to the next:
    the statement checked first and the statement retried are separate renders,
    and nothing guarantees the second says what the first did.
    """
    real = ExploreMixin.get_query_str_extended

    def get_query_str_extended(
        self: ExploreMixin, query_obj: QueryObjectDict, *args: Any, **kwargs: Any
    ) -> Any:
        rendered = real(self, query_obj, *args, **kwargs)
        if kwargs.get("mirror_partition_filters", True) is False:
            return rendered._replace(sql=sql)
        return rendered

    with patch.object(ExploreMixin, "get_query_str_extended", get_query_str_extended):
        yield


def test_a_retried_statement_naming_a_disallowed_table_is_refused(
    app: Flask, tmp_path: Path
) -> None:
    table = _warehouse_table(tmp_path, source_partition_column=None)
    error = sqlite3.OperationalError("no such column: dt_key")

    with (
        app.app_context(),
        patch.dict(app.config, {"DISALLOWED_SQL_TABLES": {"sqlite": {"secret_table"}}}),
        _rendering_the_unmirrored_query_as("SELECT country FROM secret_table"),
        _rejecting_statements_that_mention("dt_key", error) as executed,
    ):
        with pytest.raises(SupersetDisallowedSQLTableException):
            _run_january_chart(table)

    assert len(executed) == 1


def test_a_retried_statement_calling_a_disallowed_function_is_refused(
    app: Flask, tmp_path: Path
) -> None:
    table = _warehouse_table(tmp_path, source_partition_column=None)
    error = sqlite3.OperationalError("no such column: dt_key")

    with (
        app.app_context(),
        patch.dict(
            app.config, {"DISALLOWED_SQL_FUNCTIONS": {"sqlite": {"load_extension"}}}
        ),
        _rendering_the_unmirrored_query_as(
            "SELECT load_extension('x') FROM web_events"
        ),
        _rejecting_statements_that_mention("dt_key", error) as executed,
    ):
        with pytest.raises(SupersetDisallowedSQLFunctionException):
            _run_january_chart(table)

    assert len(executed) == 1


def test_a_retried_statement_the_denylist_allows_still_recovers(
    app: Flask, tmp_path: Path
) -> None:
    """
    Control: with a denylist configured, a retried statement that does not match
    it runs as before. (With no denylist configured the recovery is covered by
    the guards above.)
    """
    table = _warehouse_table(tmp_path, source_partition_column=None)
    error = sqlite3.OperationalError("no such column: dt_key")

    with (
        app.app_context(),
        patch.dict(
            app.config,
            {
                "DISALLOWED_SQL_TABLES": {"sqlite": {"secret_table"}},
                "DISALLOWED_SQL_FUNCTIONS": {"sqlite": {"load_extension"}},
            },
        ),
        _rejecting_statements_that_mention("dt_key", error) as executed,
    ):
        result = _run_january_chart(table)

    assert result.status == QueryStatus.SUCCESS, result.error_message
    assert len(executed) == 2
    assert "dt_key" not in executed[1]


def _epoch_bucket_transform(bucket: int) -> str:
    """The hourly (3600) or daily (86400) epoch-key recipe for Hive and Impala."""
    return f"CAST(floor(unix_timestamp(:value) / {bucket}.0) * {bucket} AS BIGINT)"


def _epoch_bucket_filter(operator: str) -> dict[str, Any]:
    """
    A chart filter on ``event_time`` for ``operator``.

    ``range`` is the time range control; the rest are ad-hoc filters at
    2026-10-01 10:30:00, with ``IN`` adding 2026-10-02 11:59:59.
    """
    if operator == "range":
        return {
            "granularity": "event_time",
            "from_dttm": datetime(2026, 10, 1, 10, 30),
            "to_dttm": datetime(2026, 10, 2, 10, 30),
        }
    return {
        "filter": [
            {
                "col": "event_time",
                "op": operator,
                "val": ["2026-10-01 10:30:00", "2026-10-02 11:59:59"]
                if operator == "IN"
                else "2026-10-01 10:30:00",
            }
        ]
    }


# A comment the owner wrote is inert: it is removed before the probe compiles,
# so it costs neither rows nor pruning.
@pytest.mark.parametrize("comment", ["", " -- floor to the bucket"])
@pytest.mark.parametrize("bucket", [3600, 86400])
@pytest.mark.parametrize("operator", ["==", "IN", ">", ">=", "<", "<=", "range"])
def test_epoch_bucket_queries_preserve_actual_rows(
    app: Flask, bucket: int, operator: str, comment: str
) -> None:
    """Execute generated SQL and compare rows against independently built keys."""
    import math
    import sqlite3
    from datetime import timezone

    connection = sqlite3.connect(":memory:")
    connection.create_function("floor", 1, math.floor)
    connection.create_function(
        "unix_timestamp",
        1,
        lambda value: int(
            datetime.fromisoformat(value).replace(tzinfo=timezone.utc).timestamp()
        ),
    )
    connection.execute(
        "CREATE TABLE web_events (country TEXT, event_time TEXT, dt_epoch BIGINT)"
    )
    origin = 1790812800  # 2026-10-01 UTC
    seconds = [-1, 0, 1] + [
        origin + hour * 3600 + offset
        for hour in range(48)
        for offset in (0, 1, 1800, 3599)
    ]
    rows: list[tuple[str, str, int | None]] = [
        (
            str(index),
            datetime.fromtimestamp(value, timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
            value // bucket * bucket,
        )
        for index, value in enumerate(seconds)
    ]
    rows.append(("null_partition", "2026-10-01 10:30:00", None))
    connection.executemany("INSERT INTO web_events VALUES (?, ?, ?)", rows)
    table = _table(transform=f"{_epoch_bucket_transform(bucket)}{comment}")
    arguments = _epoch_bucket_filter(operator)
    with (
        app.app_context(),
        patch.object(
            Database,
            "get_df",
            side_effect=lambda sql, **kwargs: pd.read_sql_query(sql, connection),
        ),
    ):
        mirrored_sql = _query(table, **arguments)
        table.partition_column = None
        unmirrored_sql = _query(table, **arguments)
    assert "dt_epoch" in mirrored_sql
    assert sorted(connection.execute(mirrored_sql).fetchall()) == sorted(
        connection.execute(unmirrored_sql).fetchall()
    )
    connection.close()


HIVE_FAMILY = [
    "hive",
    pytest.param(
        "impala",
        marks=pytest.mark.skipif(
            find_spec("impala") is None, reason="the impyla dialect is not installed"
        ),
    ),
]

# The hour and day epoch keys of the bounds `_epoch_bucket_filter` uses:
# `first` is 2026-10-01 10:30:00, `second` the `IN` list's 2026-10-02 11:59:59
# and `last` the time range's end, 2026-10-02 10:30:00 (all UTC).
EPOCH_BUCKET_KEYS = {
    3600: {"first": 1790848800, "second": 1790938800, "last": 1790935200},
    86400: {"first": 1790812800, "second": 1790899200, "last": 1790899200},
}

# The key the recipes partition on, and what each operator mirrors onto it as
# `(operator, bounds)`: strict bounds widen to non-strict ones, and an `IN`
# list maps element-wise. Bounds name entries of `EPOCH_BUCKET_KEYS`.
KEY = "dt_epoch"
MIRRORED_BOUNDS = {
    "==": [("=", ["first"])],
    ">": [(">=", ["first"])],
    ">=": [(">=", ["first"])],
    "<": [("<=", ["first"])],
    "<=": [("<=", ["first"])],
    "IN": [("IN", ["first", "second"])],
    "range": [(">=", ["first"]), ("<=", ["last"])],
}
COMPARISONS = {exp.EQ: "=", exp.GT: ">", exp.GTE: ">=", exp.LT: "<", exp.LTE: "<="}


class PartitionMirror(NamedTuple):
    """The mirrored predicate on `KEY`, as the engine's own parser reads it."""

    #: ``(column, operator, values)`` per comparison inside the NULL escape;
    #: a numeric literal reads as an ``int``, anything else as its SQL text.
    bounds: list[tuple[str, str, list[int | str]]]
    #: The columns the conjunction holding the mirror filters on, besides `KEY`.
    anded_with: set[str]


def _literal(node: exp.Expression) -> int | str:
    if isinstance(node, exp.Literal) and not node.is_string:
        return int(node.this)
    return node.sql()


def _partition_mirror(sql: str, engine: str) -> PartitionMirror | None:
    """
    Find ``<bounds on KEY> OR KEY IS NULL`` in the WHERE clause, or ``None``.

    Read from the sqlglot tree for the engine, so identifier quoting and
    redundant parentheses -- both rendering choices of the driver -- do not
    matter; precedence and literal types do.
    """
    where = SQLStatement(sql, engine)._parsed.find(exp.Where)  # noqa: SLF001
    escapes = (
        node
        for node in (where.find_all(exp.Or) if where else [])
        if isinstance(null_check := node.right.unnest(), exp.Is)
        and null_check.this.name == KEY
        and isinstance(null_check.expression, exp.Null)
    )
    if (escape := next(escapes, None)) is None:
        return None

    bounds = escape.left.unnest()
    conjuncts = list(bounds.flatten()) if isinstance(bounds, exp.And) else [bounds]
    outer: exp.Expression = escape
    while isinstance(outer.parent, exp.Paren):
        outer = outer.parent
    conjunction = outer.parent if isinstance(outer.parent, exp.And) else None
    return PartitionMirror(
        bounds=[
            (
                conjunct.this.name,
                "IN" if isinstance(conjunct, exp.In) else COMPARISONS[type(conjunct)],
                [_literal(value) for value in conjunct.expressions]
                if isinstance(conjunct, exp.In)
                else [_literal(conjunct.expression)],
            )
            for conjunct in conjuncts
        ],
        anded_with={column.name for column in conjunction.find_all(exp.Column)} - {KEY}
        if conjunction
        else set(),
    )


def _epoch_key(value: datetime | str, bucket: int) -> int:
    """The key ``floor(unix_timestamp(value) / bucket) * bucket`` reads, in UTC."""
    instant = datetime.fromisoformat(value) if isinstance(value, str) else value
    return int(instant.replace(tzinfo=timezone.utc).timestamp()) // bucket * bucket


def _hive_family_chart_sql(engine: str, bucket: int, operator: str) -> str:
    """
    The SQL a chart on a Hive or Impala dataset sends, with the engine faked.

    Only `_probe`, the one call that sends the transform to the warehouse, is
    replaced; it answers each value -- a datetime, or the text a simple filter
    binds -- with the epoch key the recipe computes. Everything between the
    filter and the compiled statement runs for real, in the engine's dialect.
    """
    table = _table(transform=_epoch_bucket_transform(bucket))
    table.database = Database(
        database_name="test_db",
        sqlalchemy_uri=f"{engine}://warehouse.example.com:10000/default",
    )

    def warehouse(
        database: Database,
        catalog: str | None,
        schema: str | None,
        transform: str,
        values: list[datetime | str],
        **kwargs: Any,
    ) -> list[int]:
        return [_epoch_key(value, bucket) for value in values]

    with patch(f"{PARTITION_MAPPING}._probe", side_effect=warehouse):
        return table.get_query_str(
            cast(QueryObjectDict, _query_obj(**_epoch_bucket_filter(operator)))
        )


@pytest.mark.parametrize("operator", list(MIRRORED_BOUNDS))
@pytest.mark.parametrize("bucket", [3600, 86400])
@pytest.mark.parametrize("engine", HIVE_FAMILY)
def test_hive_family_mirrors_epoch_buckets_as_numeric_keys_or_null(
    app: Flask, engine: str, bucket: int, operator: str
) -> None:
    """
    On Hive and Impala the mirror compares the key with numeric literals (a
    quoted key is a string comparison the engine coerces per row, which prunes
    nothing), widens strict bounds, is escaped for the NULL partition the engines
    park unconvertible rows in, and is ANDed onto the chart's own filter.
    """
    keys = EPOCH_BUCKET_KEYS[bucket]

    with app.app_context():
        sql = _hive_family_chart_sql(engine, bucket, operator)

    mirror = _partition_mirror(sql, engine)
    assert mirror is not None, "no `... OR dt_epoch IS NULL` in the WHERE clause"
    assert mirror.bounds == [
        (KEY, mirrored, [keys[name] for name in names])
        for mirrored, names in MIRRORED_BOUNDS[operator]
    ]
    assert mirror.anded_with == {"event_time"}
    assert ":value" not in sql


@pytest.mark.parametrize("source_type", ["TIMESTAMP", "VARCHAR"])
@pytest.mark.parametrize(
    "transform",
    [
        "unix_timestamp(:value)",
        "CAST(unix_timestamp(:value) AS BIGINT)",
        "unix_timestamp(:value) + 0",
        "unix_timestamp(:value) * 1",
        "floor(unix_timestamp(:value))",
    ],
)
def test_a_raw_instant_transform_is_declined_onto_hourly_keys(
    app: Flask, source_type: str, transform: str
) -> None:
    """
    Any spelling of a raw-instant transform, on a timestamp or a text timestamp
    column, would drop rows from hour-bucketed Hive keys; the canaries decline it.
    """
    import math
    import sqlite3
    from datetime import timezone
    from unittest.mock import PropertyMock

    from superset.connectors.sqla.partition_mapping import (
        preview_partition_mapping,
    )
    from superset.db_engine_specs.hive import HiveEngineSpec

    connection = sqlite3.connect(":memory:")
    connection.create_function("floor", 1, math.floor)
    connection.create_function(
        "unix_timestamp",
        1,
        lambda value: int(
            datetime.fromisoformat(value).replace(tzinfo=timezone.utc).timestamp()
        ),
    )
    connection.execute(
        "CREATE TABLE web_events (country TEXT, event_time TEXT, dt_epoch BIGINT)"
    )
    origin = 1790812800  # 2026-10-01 UTC
    connection.executemany(
        "INSERT INTO web_events VALUES (?, ?, ?)",
        [
            (
                str(offset),
                datetime.fromtimestamp(origin + offset, timezone.utc).strftime(
                    "%Y-%m-%d %H:%M:%S"
                ),
                (origin + offset) // 3600 * 3600,
            )
            for offset in (37800, 38000, 39599)
        ],
    )
    table = _table(transform=transform)
    next(c for c in table.columns if c.column_name == "event_time").type = source_type
    arguments = {
        "filter": [{"col": "event_time", "op": "==", "val": "2026-10-01 10:33:20"}]
    }
    with (
        app.app_context(),
        patch.object(
            Database,
            "get_df",
            side_effect=lambda sql, **kwargs: pd.read_sql_query(sql, connection),
        ),
    ):
        # Elsewhere a raw epoch column is an ordinary index, so it still mirrors.
        assert "dt_epoch" in _query(table, **arguments)
        with patch.object(
            Database,
            "db_engine_spec",
            new_callable=PropertyMock,
            return_value=HiveEngineSpec,
        ):
            mirrored_sql = _query(table, **arguments)
            preview = preview_partition_mapping(
                table,
                mapped_column="event_time",
                value_transform=transform,
                sample_values=["2026-10-01 10:33:20"],
            )
        table.partition_column = None
        unmirrored_sql = _query(table, **arguments)
    assert "dt_epoch" not in mirrored_sql
    assert connection.execute(mirrored_sql).fetchall() == [("38000",)]
    assert connection.execute(unmirrored_sql).fetchall() == [("38000",)]
    assert preview["reason"] == "unbucketed_epoch"
    connection.close()


@pytest.mark.parametrize(
    "source_type, is_dttm, layout, transform, key_scale",
    [
        # A text timestamp column left at the default, not flagged temporal.
        ("VARCHAR", False, "%Y-%m-%d %H:%M:%S", "unix_timestamp(:value)", 1),
        # Microsecond instants onto a microsecond hour key.
        (
            "TIMESTAMP",
            True,
            "%Y-%m-%d %H:%M:%S",
            "unix_timestamp(:value) * 1000000",
            1000000,
        ),
        # ISO text with a `T`, parsed by a transform that reads no other layout.
        ("VARCHAR", True, "%Y-%m-%dT%H:%M:%S", "iso_seconds(:value)", 1),
        ("VARCHAR", False, "%Y-%m-%dT%H:%M:%S", "iso_seconds(:value)", 1),
    ],
)
def test_raw_instants_are_declined_in_every_unit_and_text_layout(
    app: Flask,
    source_type: str,
    is_dttm: bool,
    layout: str,
    transform: str,
    key_scale: int,
) -> None:
    """
    Raw instants are declined whatever their unit, and on text columns whatever
    their layout or temporal flag; each of these dropped rows from hourly keys.
    """
    import sqlite3
    from datetime import timezone
    from unittest.mock import PropertyMock

    from superset.connectors.sqla.partition_mapping import (
        preview_partition_mapping,
    )
    from superset.db_engine_specs.hive import HiveEngineSpec

    def seconds_if(separator: str) -> Callable[[str], int | None]:
        """Epoch seconds of text in one layout only, as Hive's parsers read it."""

        def parse(value: str) -> int | None:
            if not isinstance(value, str) or value[10:11] != separator:
                return None
            try:
                parsed = datetime.fromisoformat(value)
            except ValueError:
                return None
            return int(parsed.replace(tzinfo=timezone.utc).timestamp())

        return parse

    connection = sqlite3.connect(":memory:")
    connection.create_function("unix_timestamp", 1, seconds_if(" "))
    connection.create_function("iso_seconds", 1, seconds_if("T"))
    connection.execute(
        "CREATE TABLE web_events (country TEXT, event_time TEXT, dt_epoch BIGINT)"
    )
    origin = 1790812800  # 2026-10-01 UTC
    connection.executemany(
        "INSERT INTO web_events VALUES (?, ?, ?)",
        [
            (
                str(offset),
                datetime.fromtimestamp(origin + offset, timezone.utc).strftime(layout),
                (origin + offset) // 3600 * 3600 * key_scale,
            )
            for offset in (37800, 38000, 39599)
        ],
    )
    table = _table(transform=transform)
    event_time = next(c for c in table.columns if c.column_name == "event_time")
    event_time.type = source_type
    event_time.is_dttm = is_dttm
    value = datetime(2026, 10, 1, 10, 33, 20).strftime(layout)
    arguments = {"filter": [{"col": "event_time", "op": "==", "val": value}]}
    probes: dict[str, Any] = {}
    with (
        app.app_context(),
        patch.object(
            Database,
            "get_df",
            side_effect=lambda sql, **kwargs: pd.read_sql_query(sql, connection),
        ),
        patch(f"{PARTITION_MAPPING}._cache_get", side_effect=probes.get),
        patch(f"{PARTITION_MAPPING}._cache_set", side_effect=probes.__setitem__),
    ):
        # Nothing probed yet, so the API has no refusal to report.
        cold_summary = table.partition_filter_mapping_summary
        assert cold_summary is not None
        assert cold_summary["safety_refusal"] is None
        # Elsewhere a raw epoch column is an ordinary index, so it still mirrors.
        assert "dt_epoch" in _query(table, **arguments)
        with patch.object(
            Database,
            "db_engine_spec",
            new_callable=PropertyMock,
            return_value=HiveEngineSpec,
        ):
            mirrored_sql = _query(table, **arguments)
            preview = preview_partition_mapping(
                table,
                mapped_column="event_time",
                value_transform=transform,
                sample_values=[value],
            )
            summary = table.partition_filter_mapping_summary
        table.partition_column = None
        unmirrored_sql = _query(table, **arguments)
    assert "dt_epoch" not in mirrored_sql
    assert connection.execute(mirrored_sql).fetchall() == [("38000",)]
    assert connection.execute(unmirrored_sql).fetchall() == [("38000",)]
    assert preview["reason"] == "unbucketed_epoch"
    # The API reports the refusal the probe found, not only the editor.
    assert summary is not None
    assert summary["safety_refusal"]["reason"] == "unbucketed_epoch"
    connection.close()


def test_a_text_layout_the_engine_rejects_does_not_hide_the_others() -> None:
    """
    An engine raising on one text layout fails the batched canary probe; each
    layout is then asked alone, so the one the transform parses still counts.
    """
    from superset.connectors.sqla import partition_mapping

    canaries = ["a", "b", "c", "d"]

    def probe(database: Any, catalog: Any, schema: Any, transform: str, values: Any):
        if values == canaries or values == ["a", "b"]:
            return None
        return [100, 100 + 2843]

    with patch.object(partition_mapping, "_probe", side_effect=probe):
        answers = partition_mapping._probe_canaries(MagicMock(), "t(:value)", canaries)
    assert answers == [None, None, 100, 2943]
    assert partition_mapping._answers_raw_instants(answers)

    with patch.object(partition_mapping, "_probe", return_value=None):
        assert (
            partition_mapping._probe_canaries(MagicMock(), "t(:value)", canaries)
            is None
        )


@pytest.mark.parametrize(
    "date_format, asked",
    [
        ("%d/%m/%Y %H:%M:%S", True),
        # Hive reads a backslash escape and ignores a doubled apostrophe, so
        # the rendered literal would close early and the rest would run.
        ("%Y\\' || reflect('java.lang.Thread', 'sleep', 1) || '", False),
    ],
)
def test_a_date_format_reaches_the_probe_only_as_a_literal(
    date_format: str, asked: bool
) -> None:
    """
    The column's `python_date_format` is the dataset owner's text. Its canary
    pair is asked only when it round-trips as a literal, as a filter value must.
    """
    from superset.connectors.sqla import partition_mapping

    database = MagicMock()
    database.backend = "hive"
    source = MagicMock()
    source.python_date_format = date_format

    canaries = partition_mapping._text_epoch_canaries(source, database)

    assert len(canaries) == (8 if asked else 6)
    assert all(partition_mapping.value_round_trips(database, text) for text in canaries)


def test_a_string_column_the_engine_parses_for_the_filter_is_not_mirrored(
    app: Flask,
) -> None:
    """
    A ``%d/%m/%Y`` string column on an engine that parses it is filtered as a
    timestamp, so the bound in the column's own text no longer describes the
    predicate. Mirroring it would prune on text order; it declines instead.
    """
    table = _table(mapped_column="event_day", main_dttm_col="event_day")
    table.columns.append(
        TableColumn(
            column_name="event_day",
            is_dttm=True,
            type="VARCHAR(10)",
            python_date_format="%d/%m/%Y",
        )
    )
    table.columns[-1].partition_value_transform = "to_date(:value)"
    table.columns[-1].partition_transform_is_monotonic = True

    with app.app_context():
        with (
            patch.object(
                table.database.db_engine_spec,
                "get_string_to_timestamp_template",
                classmethod(lambda cls, pdf: "PARSE({col})"),
            ),
            patch(PROBE, return_value=[1, 2]) as probe,
        ):
            sql = _query(
                table,
                granularity="event_day",
                from_dttm=datetime(2026, 1, 1),
                to_dttm=datetime(2026, 2, 1),
            )

    probe.assert_not_called()
    assert "dt_epoch" not in sql
    assert "PARSE(event_day) >= CAST('2026-01-01 00:00:00.000000' AS TIMESTAMP)" in sql


@pytest.mark.parametrize(
    "dttm,python_date_format,expected",
    [
        # 123.456ms ceils to 124 at millisecond resolution and is
        # exact at microsecond resolution.
        (datetime(2023, 11, 14, 22, 13, 20, 123456), "epoch_ms", 1700000000124),
        (datetime(2023, 11, 14, 22, 13, 20, 123456), "epoch_us", 1700000000123456),
        (datetime(2023, 11, 14, 22, 13, 20, 123456), "epoch_s", 1700000001),
        # Exact bounds are unchanged by the ceiling.
        (datetime(2023, 11, 14, 22, 13, 20), "epoch_ms", 1700000000000),
        (datetime(1969, 12, 31, 23, 59, 59, 500000), "epoch_ms", -500),
        (datetime(1969, 12, 31, 23, 59, 59, 500000), "epoch_s", 0),
    ],
)
def test_mirror_probe_value_keeps_subsecond_epoch_bounds(
    dttm: datetime, python_date_format: str, expected: int
) -> None:
    """
    The probe has to be handed the same value the real predicate compares,
    so a fractional epoch bound keeps its sub-second part here too --
    ceiled at the column's resolution, exactly as the predicate bound
    is -- rather than truncating to whole seconds.
    """
    table = SqlaTable(database=Database(sqlalchemy_uri="sqlite://"))
    col = TableColumn(
        column_name="event_time", type="BIGINT", python_date_format=python_date_format
    )

    assert table._mirror_probe_value(dttm, col) == expected
    assert table.dttm_sql_literal(dttm, col) == str(expected)
