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
# pylint: disable=invalid-name, unused-argument, import-outside-toplevel, redefined-outer-name
from datetime import datetime
from typing import Optional

import pytest
from sqlalchemy import text
from sqlalchemy.engine import create_engine

from superset.constants import TimeGrain
from tests.unit_tests.db_engine_specs.utils import assert_convert_dttm
from tests.unit_tests.fixtures.common import dttm  # noqa: F401


@pytest.mark.parametrize(
    "target_type,expected_result",
    [
        ("Text", "'2019-01-02 03:04:05'"),
        ("DateTime", "'2019-01-02 03:04:05'"),
        ("TimeStamp", "'2019-01-02 03:04:05'"),
        ("Date", "'2019-01-02 03:04:05'"),
        ("Other", None),
    ],
)
def test_convert_dttm(
    target_type: str,
    expected_result: Optional[str],
    dttm: datetime,  # noqa: F811
) -> None:
    from superset.db_engine_specs.sqlite import SqliteEngineSpec as spec  # noqa: N813

    assert_convert_dttm(spec, target_type, expected_result, dttm)


@pytest.mark.parametrize(
    "target_type,expected_result",
    [
        ("Date", "'2019-01-02'"),
        ("Text", "'2019-01-02 00:00:00'"),
        ("DateTime", "'2019-01-02 00:00:00'"),
        ("TimeStamp", "'2019-01-02 00:00:00'"),
        ("Other", None),
    ],
)
def test_convert_dttm_midnight(
    target_type: str,
    expected_result: Optional[str],
) -> None:
    """
    Test that midnight is written as a bare date for DATE columns only.
    """
    from superset.db_engine_specs.sqlite import SqliteEngineSpec as spec  # noqa: N813

    assert_convert_dttm(spec, target_type, expected_result, datetime(2019, 1, 2))


@pytest.mark.parametrize("sqlalchemy_uri", ["sqlite://", "d1://account:token@db"])
@pytest.mark.parametrize("time_grain", [None, TimeGrain.DAY])
@pytest.mark.parametrize(
    "start,end,expected",
    [
        (
            datetime(2026, 9, 20),
            datetime(2026, 9, 22),
            ["2026-09-20", "2026-09-21"],
        ),
        (
            datetime(2026, 9, 20, 12),
            datetime(2026, 9, 22, 12),
            ["2026-09-20", "2026-09-21", "2026-09-22"],
        ),
    ],
)
def test_time_filter_on_date_column(
    app_context: None,
    sqlalchemy_uri: str,
    time_grain: Optional[str],
    start: datetime,
    end: datetime,
    expected: list[str],
) -> None:
    """
    Test that a time filter on a DATE column stored as text returns the right days.

    The filter comes from ``get_time_filter``, as in a chart query. D1 is SQLite,
    so both run on an in-memory SQLite database. DATE bounds round outward
    to whole days, so a bound with a time of day keeps the day it touches.
    """
    from superset.connectors.sqla.models import SqlaTable, TableColumn
    from superset.models.core import Database

    column = TableColumn(column_name="day", type="DATE", is_dttm=True)
    table = SqlaTable(
        table_name="t",
        columns=[column],
        database=Database(database_name="db", sqlalchemy_uri=sqlalchemy_uri),
    )
    time_filter = table.get_time_filter(column, start, end, time_grain=time_grain)
    assert time_filter is not None

    engine = create_engine("sqlite://")
    where = time_filter.compile(engine, compile_kwargs={"literal_binds": True})
    sql = f"SELECT day FROM t WHERE {where} ORDER BY day"  # noqa: S608
    with engine.connect() as connection:
        connection.execute(text("CREATE TABLE t (day DATE)"))
        connection.execute(
            text(
                "INSERT INTO t VALUES "
                "('2026-09-19'), ('2026-09-20'), ('2026-09-21'), ('2026-09-22')"
            )
        )
        rows = connection.execute(text(sql)).fetchall()

    assert [row[0] for row in rows] == expected


@pytest.mark.parametrize(
    "dttm,grain,expected",
    [
        ("2022-05-04T05:06:07.89Z", TimeGrain.SECOND, "2022-05-04 05:06:07"),
        ("2022-05-04T05:06:07.89Z", TimeGrain.FIVE_SECONDS, "2022-05-04 05:06:05"),
        ("2022-05-04T05:06:37.89Z", TimeGrain.THIRTY_SECONDS, "2022-05-04 05:06:30"),
        ("2022-05-04T05:06:07.89Z", TimeGrain.MINUTE, "2022-05-04 05:06:00"),
        ("2022-05-04T05:06:07.89Z", TimeGrain.FIVE_MINUTES, "2022-05-04 05:05:00"),
        ("2022-05-04T05:36:07.89Z", TimeGrain.TEN_MINUTES, "2022-05-04 05:30:00"),
        ("2022-05-04T05:46:07.89Z", TimeGrain.FIFTEEN_MINUTES, "2022-05-04 05:45:00"),
        ("2022-05-04T05:36:07.89Z", TimeGrain.THIRTY_MINUTES, "2022-05-04 05:30:00"),
        ("2022-05-04T05:36:07.89Z", TimeGrain.HALF_HOUR, "2022-05-04 05:30:00"),
        ("2022-05-04T05:06:07.89Z", TimeGrain.HOUR, "2022-05-04 05:00:00"),
        ("2022-05-04T07:06:07.89Z", TimeGrain.SIX_HOURS, "2022-05-04 06:00:00"),
        ("2022-05-04T05:06:07.89Z", TimeGrain.DAY, "2022-05-04 00:00:00"),
        ("2022-05-04T05:06:07.89Z", TimeGrain.WEEK, "2022-05-01 00:00:00"),
        ("2022-05-04T05:06:07.89Z", TimeGrain.MONTH, "2022-05-01 00:00:00"),
        ("2022-05-04T05:06:07.89Z", TimeGrain.YEAR, "2022-01-01 00:00:00"),
        #  ___________________________
        # |         May 2022          |
        # |---------------------------|
        # | S | M | T | W | T | F | S |
        # |---+---+---+---+---+---+---|
        # | 1 | 2 | 3 | 4 | 5 | 6 | 7 |
        #  ---------------------------
        (
            "2022-05-04T05:06:07.89Z",
            TimeGrain.WEEK_ENDING_SATURDAY,
            "2022-05-07 00:00:00",
        ),
        (
            "2022-05-04T05:06:07.89Z",
            TimeGrain.WEEK_ENDING_SUNDAY,
            "2022-05-08 00:00:00",
        ),
        (
            "2022-05-04T05:06:07.89Z",
            TimeGrain.WEEK_STARTING_SUNDAY,
            "2022-05-01 00:00:00",
        ),
        (
            "2022-05-04T05:06:07.89Z",
            TimeGrain.WEEK_STARTING_MONDAY,
            "2022-05-02 00:00:00",
        ),
        ("2022-01-04T05:06:07.89Z", TimeGrain.QUARTER_YEAR, "2022-01-01 00:00:00"),
        ("2022-02-04T05:06:07.89Z", TimeGrain.QUARTER_YEAR, "2022-01-01 00:00:00"),
        ("2022-03-04T05:06:07.89Z", TimeGrain.QUARTER_YEAR, "2022-01-01 00:00:00"),
        ("2022-04-04T05:06:07.89Z", TimeGrain.QUARTER_YEAR, "2022-04-01 00:00:00"),
        ("2022-05-04T05:06:07.89Z", TimeGrain.QUARTER_YEAR, "2022-04-01 00:00:00"),
        ("2022-06-04T05:06:07.89Z", TimeGrain.QUARTER_YEAR, "2022-04-01 00:00:00"),
        ("2022-07-04T05:06:07.89Z", TimeGrain.QUARTER_YEAR, "2022-07-01 00:00:00"),
        ("2022-08-04T05:06:07.89Z", TimeGrain.QUARTER_YEAR, "2022-07-01 00:00:00"),
        ("2022-09-04T05:06:07.89Z", TimeGrain.QUARTER_YEAR, "2022-07-01 00:00:00"),
        ("2022-10-04T05:06:07.89Z", TimeGrain.QUARTER_YEAR, "2022-10-01 00:00:00"),
        ("2022-11-04T05:06:07.89Z", TimeGrain.QUARTER_YEAR, "2022-10-01 00:00:00"),
        ("2022-12-04T05:06:07.89Z", TimeGrain.QUARTER_YEAR, "2022-10-01 00:00:00"),
        ("2022-01-04T05:06:07.89Z", TimeGrain.QUARTER, "2022-01-01 00:00:00"),
        ("2022-02-04T05:06:07.89Z", TimeGrain.QUARTER, "2022-01-01 00:00:00"),
        ("2022-03-04T05:06:07.89Z", TimeGrain.QUARTER, "2022-01-01 00:00:00"),
        ("2022-04-04T05:06:07.89Z", TimeGrain.QUARTER, "2022-04-01 00:00:00"),
        ("2022-05-04T05:06:07.89Z", TimeGrain.QUARTER, "2022-04-01 00:00:00"),
        ("2022-06-04T05:06:07.89Z", TimeGrain.QUARTER, "2022-04-01 00:00:00"),
        ("2022-07-04T05:06:07.89Z", TimeGrain.QUARTER, "2022-07-01 00:00:00"),
        ("2022-08-04T05:06:07.89Z", TimeGrain.QUARTER, "2022-07-01 00:00:00"),
        ("2022-09-04T05:06:07.89Z", TimeGrain.QUARTER, "2022-07-01 00:00:00"),
        ("2022-10-04T05:06:07.89Z", TimeGrain.QUARTER, "2022-10-01 00:00:00"),
        ("2022-11-04T05:06:07.89Z", TimeGrain.QUARTER, "2022-10-01 00:00:00"),
        ("2022-12-04T05:06:07.89Z", TimeGrain.QUARTER, "2022-10-01 00:00:00"),
    ],
)
def test_time_grain_expressions(dttm: str, grain: str, expected: str) -> None:  # noqa: F811
    from superset.db_engine_specs.sqlite import SqliteEngineSpec

    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE t (dttm DATETIME)"))
        connection.execute(text("INSERT INTO t VALUES (:dttm)"), {"dttm": dttm})

    # pylint: disable=protected-access
    expression = SqliteEngineSpec._time_grain_expressions[grain].format(col="dttm")
    sql = f"SELECT {expression} FROM t"  # noqa: S608
    with engine.connect() as connection:
        result = connection.execute(text(sql)).scalar()
    assert result == expected


@pytest.mark.parametrize(
    "pdf,ts,grain,expected",
    [
        # Pre-1970 epoch_ms values: integer division truncates toward
        # zero, so -1/1000 == 0 bucketed 1969-12-31 23:59:59.999 into
        # 1970-01-01. The conversion must floor instead.
        ("epoch_ms", -1, TimeGrain.SECOND, "1969-12-31 23:59:59"),
        ("epoch_ms", -1500, TimeGrain.SECOND, "1969-12-31 23:59:58"),
        # REAL values: SQLite's ``%`` truncates its operands to INTEGER,
        # so a remainder-based floor would land these one second early.
        ("epoch_ms", -999.9, TimeGrain.SECOND, "1969-12-31 23:59:59"),
        ("epoch_ms", -1500.9, TimeGrain.SECOND, "1969-12-31 23:59:58"),
        ("epoch_ms", -0.5, TimeGrain.SECOND, "1969-12-31 23:59:59"),
        ("epoch_ms", -1, TimeGrain.DAY, "1969-12-31 00:00:00"),
        ("epoch_ms", 1704067207900, TimeGrain.SECOND, "2024-01-01 00:00:07"),
        ("epoch_us", -1, TimeGrain.SECOND, "1969-12-31 23:59:59"),
        ("epoch_us", -1500000, TimeGrain.SECOND, "1969-12-31 23:59:58"),
        ("epoch_us", -1, TimeGrain.DAY, "1969-12-31 00:00:00"),
        ("epoch_ms", None, TimeGrain.SECOND, None),
        # Exact-second and zero values are unchanged by flooring.
        ("epoch_ms", -1000, TimeGrain.SECOND, "1969-12-31 23:59:59"),
        ("epoch_ms", 0, TimeGrain.SECOND, "1970-01-01 00:00:00"),
        ("epoch_ms", 1500, TimeGrain.SECOND, "1970-01-01 00:00:01"),
        # The last second of a minute/hour/day must stay in that
        # minute/hour/day at coarser grains, not roll into the next.
        ("epoch_ms", -1, TimeGrain.MINUTE, "1969-12-31 23:59:00"),
        ("epoch_ms", -1, TimeGrain.HOUR, "1969-12-31 23:00:00"),
        ("epoch_ms", -59999, TimeGrain.MINUTE, "1969-12-31 23:59:00"),
        ("epoch_ms", -86399999, TimeGrain.DAY, "1969-12-31 00:00:00"),
        ("epoch_ms", -1, TimeGrain.WEEK, "1969-12-28 00:00:00"),
        ("epoch_ms", -1, TimeGrain.MONTH, "1969-12-01 00:00:00"),
        # Far pre-1970 values floor the same way.
        ("epoch_ms", -2208988800001, TimeGrain.SECOND, "1899-12-31 23:59:59"),
        ("epoch_ms", -2208988800001, TimeGrain.DAY, "1899-12-31 00:00:00"),
        # Microsecond values inside the last ~40 microseconds before
        # the epoch, where a fractional unixepoch value loses the
        # instant to Julian-day double precision.
        ("epoch_us", -40, TimeGrain.SECOND, "1969-12-31 23:59:59"),
        ("epoch_us", -999999, TimeGrain.SECOND, "1969-12-31 23:59:59"),
        ("epoch_us", -1000000, TimeGrain.SECOND, "1969-12-31 23:59:59"),
        ("epoch_us", -86399999999, TimeGrain.DAY, "1969-12-31 00:00:00"),
        ("epoch_us", None, TimeGrain.DAY, None),
    ],
)
def test_epoch_subsecond_pdf_time_grain(
    pdf: str, ts: Optional[int], grain: str, expected: Optional[str]
) -> None:
    """epoch_ms/epoch_us conversion floors negative (pre-1970) values."""
    from sqlalchemy import column

    from superset.db_engine_specs.sqlite import SqliteEngineSpec

    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE t (ts INTEGER)"))
        connection.execute(text("INSERT INTO t VALUES (:ts)"), {"ts": ts})

    expression = SqliteEngineSpec.get_timestamp_expr(
        col=column("ts"), pdf=pdf, time_grain=grain
    )
    sql = f"SELECT {expression} FROM t"  # noqa: S608
    with engine.connect() as connection:
        result = connection.execute(text(sql)).scalar()
    assert result == expected


@pytest.mark.parametrize(
    "year,expected",
    [
        (2013, "2013-01-01 00:00:00"),
        (2013.0, "2013-01-01 00:00:00"),
        (None, None),
    ],
)
def test_year_pdf_time_grain(year: Optional[float], expected: Optional[str]) -> None:
    """A bare four-digit year (e.g. the `year` column on the `video_game_sales`
    example dataset) has no native date type; without `year_to_dttm` the raw
    value is passed straight into the grain function, which SQLite reads as a
    Julian day number rather than a calendar year, silently producing NULL."""
    from sqlalchemy import column

    from superset.db_engine_specs.sqlite import SqliteEngineSpec

    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE t (year REAL)"))
        connection.execute(text("INSERT INTO t VALUES (:year)"), {"year": year})

    expression = SqliteEngineSpec.get_timestamp_expr(
        col=column("year"), pdf="%Y", time_grain=TimeGrain.YEAR
    )
    sql = f"SELECT {expression} FROM t"  # noqa: S608
    with engine.connect() as connection:
        result = connection.execute(text(sql)).scalar()
    assert result == expected


@pytest.mark.parametrize("col_type_name", ["Date", "DateTime"])
def test_year_pdf_native_temporal_column(col_type_name: str) -> None:
    """A column typed as DATE/DATETIME that happens to have
    ``python_date_format`` set to ``%Y`` is already temporal, so the grain
    runs on the value itself rather than converting it as a bare year
    (which would read '2013-06-01' as the year 2013 only by accident of
    CAST, and would drop the rest of the value for finer grains)."""
    from sqlalchemy import column, types

    from superset.db_engine_specs.sqlite import SqliteEngineSpec

    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE t (d TEXT)"))
        connection.execute(text("INSERT INTO t VALUES ('2013-06-01 12:34:56')"))

    expression = SqliteEngineSpec.get_timestamp_expr(
        col=column("d", type_=getattr(types, col_type_name)()),
        pdf="%Y",
        time_grain=TimeGrain.MONTH,
    )
    assert "printf('%04d-01-01'" not in str(expression)
    sql = f"SELECT {expression} FROM t"  # noqa: S608
    with engine.connect() as connection:
        result = connection.execute(text(sql)).scalar()
    assert result == "2013-06-01 00:00:00"
