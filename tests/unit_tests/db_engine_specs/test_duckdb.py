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

import socket
import subprocess  # noqa: S404
import sys
import time
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Optional, TYPE_CHECKING

import pytest
from flask import Response as FlaskResponse
from flask.testing import FlaskClient
from pytest_mock import MockerFixture
from sqlalchemy.orm.session import Session

from superset.utils import json
from superset.utils.core import GenericDataType
from tests.conftest import with_config
from tests.unit_tests.db_engine_specs.utils import assert_convert_dttm
from tests.unit_tests.fixtures.common import dttm  # noqa: F401

if TYPE_CHECKING:
    from flask_appbuilder.security.sqla.models import User

    from superset.models.core import Database


@pytest.mark.parametrize("minutes", [5, 10, 15, 30])
def test_minute_time_grains(minutes: int) -> None:
    """Minute grains bucket timestamps down to the start of the interval."""
    from sqlalchemy import create_engine, text

    from superset.db_engine_specs.duckdb import DuckDBEngineSpec

    grain = f"PT{minutes}M"
    assert grain in {item.duration for item in DuckDBEngineSpec.get_time_grains()}
    expression = DuckDBEngineSpec.get_time_grain_expressions()[grain]

    engine = create_engine("duckdb:///:memory:")
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT "  # noqa: S608
                f"{expression.format(col='ts')} "
                "FROM (VALUES "
                "(TIMESTAMP '2024-03-15 10:37:42'), "
                "(TIMESTAMP '2024-03-15 10:30:00'), "
                "(NULL)"
                ") AS t(ts)"
            )
        ).fetchall()

    bucket = 37 - (37 % minutes)
    assert rows == [
        (datetime(2024, 3, 15, 10, bucket),),
        (datetime(2024, 3, 15, 10, 30 - (30 % minutes)),),
        (None,),
    ]


@pytest.mark.parametrize(
    "target_type,expected_result",
    [
        ("Text", "'2019-01-02 03:04:05.678900'"),
        ("DateTime", "'2019-01-02 03:04:05.678900'"),
        ("UnknownType", None),
    ],
)
def test_convert_dttm(
    target_type: str,
    expected_result: Optional[str],
    dttm: datetime,  # noqa: F811
) -> None:
    from superset.db_engine_specs.duckdb import DuckDBEngineSpec as spec  # noqa: N813

    assert_convert_dttm(spec, target_type, expected_result, dttm)


@pytest.mark.parametrize(
    "method,value,expected",
    [
        ("epoch_to_dttm", "1700000000", datetime(2023, 11, 14, 22, 13, 20)),
        ("epoch_to_dttm", "1700000000.5", datetime(2023, 11, 14, 22, 13, 20, 500000)),
        ("epoch_to_dttm", "1700003600 - 3600", datetime(2023, 11, 14, 22, 13, 20)),
        # Past INT32, early 2038.
        ("epoch_to_dttm", "2147483648", datetime(2038, 1, 19, 3, 14, 8)),
        (
            "epoch_ms_to_dttm",
            "1700000000123",
            datetime(2023, 11, 14, 22, 13, 20, 123000),
        ),
        (
            "epoch_us_to_dttm",
            "1700000000123456",
            datetime(2023, 11, 14, 22, 13, 20, 123456),
        ),
    ],
)
def test_epoch_to_dttm(method: str, value: str, expected: datetime) -> None:
    """Epoch expressions run on DuckDB and give UTC in any session time zone."""
    from sqlalchemy import create_engine, text

    from superset.db_engine_specs.duckdb import DuckDBEngineSpec

    expression = getattr(DuckDBEngineSpec, method)().format(col=value)
    engine = create_engine("duckdb:///:memory:")
    with engine.connect() as conn:
        conn.execute(text("SET TimeZone = 'Asia/Kolkata'"))
        assert conn.execute(text(f"SELECT {expression}")).scalar() == expected


@pytest.mark.parametrize(
    "col_type,value,expected",
    [
        ("BIGINT", "2013", datetime(2013, 1, 1)),
        ("DOUBLE", "2013.0", datetime(2013, 1, 1)),
        ("VARCHAR", "'2013'", datetime(2013, 1, 1)),
        # A float year stored as text renders ``2013.0``; only the first
        # four characters are read, so it reads the same as the float.
        ("VARCHAR", "'2013.0'", datetime(2013, 1, 1)),
        # Season-style text and an untyped calculated column that already
        # returns a date hit the same first-four-characters read; neither
        # casts straight to INTEGER.
        ("VARCHAR", "'2013-14'", datetime(2013, 1, 1)),
        ("DATE", "'2013-06-01'", datetime(2013, 1, 1)),
        ("BIGINT", "NULL", None),
    ],
)
def test_year_pdf_time_grain(
    col_type: str, value: str, expected: Optional[datetime]
) -> None:
    """A bare four-digit year (e.g. the ``year`` column on the
    ``video_game_sales`` example dataset) is converted to January 1st before
    the grain is applied; ``DATE_TRUNC`` has no overload taking an integer,
    float or text year, so passing the raw column through fails the query."""
    from sqlalchemy import column, create_engine, text

    from superset.db_engine_specs.duckdb import DuckDBEngineSpec

    engine = create_engine("duckdb:///:memory:")
    with engine.begin() as conn:
        conn.execute(text(f"CREATE TABLE t (year {col_type})"))  # noqa: S608
        conn.execute(text(f"INSERT INTO t VALUES ({value})"))  # noqa: S608

    for grain in ("P1Y", "P1M", "PT5M"):
        expression = DuckDBEngineSpec.get_timestamp_expr(
            col=column("year"), pdf="%Y", time_grain=grain
        )
        with engine.connect() as conn:
            result = conn.execute(
                text(f"SELECT {expression} FROM t")  # noqa: S608
            ).scalar()
        assert result == expected


@pytest.mark.parametrize(
    "col_type,sql_type,value",
    [
        ("DATE", "DATE", "'2013-06-01'"),
        ("TIMESTAMP", "TIMESTAMP", "'2013-06-01 12:34:56'"),
    ],
)
def test_year_pdf_native_temporal_column(
    col_type: str, sql_type: str, value: str
) -> None:
    """A native DATE/TIMESTAMP column that happens to have
    ``python_date_format`` set to ``%Y`` is already temporal, so the grain
    runs on the value itself; converting it as a bare year would emit
    ``CAST(<date> AS INTEGER)``, which DuckDB rejects."""
    from sqlalchemy import column, create_engine, text, types

    from superset.db_engine_specs.duckdb import DuckDBEngineSpec

    engine = create_engine("duckdb:///:memory:")
    with engine.begin() as conn:
        conn.execute(text(f"CREATE TABLE t (d {sql_type})"))  # noqa: S608
        conn.execute(text(f"INSERT INTO t VALUES ({value})"))  # noqa: S608

    expression = DuckDBEngineSpec.get_timestamp_expr(
        col=column("d", type_=getattr(types, col_type)()),
        pdf="%Y",
        time_grain="P1Y",
    )
    assert "MAKE_TIMESTAMP" not in str(expression)
    with engine.connect() as conn:
        result = conn.execute(
            text(f"SELECT {expression} FROM t")  # noqa: S608
        ).scalar()
    assert result == datetime(2013, 1, 1)


@with_config({"VERSION_STRING": "1.0.0"})
def test_get_extra_params(mocker: MockerFixture) -> None:
    """
    Test the ``get_extra_params`` method.
    """
    from superset.db_engine_specs.duckdb import DuckDBEngineSpec

    database = mocker.MagicMock()

    database.extra = {}
    assert DuckDBEngineSpec.get_extra_params(database) == {
        "engine_params": {
            "connect_args": {"config": {"custom_user_agent": "apache-superset/1.0.0"}}
        }
    }

    database.extra = json.dumps(
        {"engine_params": {"connect_args": {"config": {"custom_user_agent": "my-app"}}}}
    )
    assert DuckDBEngineSpec.get_extra_params(database) == {
        "engine_params": {
            "connect_args": {
                "config": {"custom_user_agent": "apache-superset/1.0.0 my-app"}
            }
        }
    }


def test_build_sqlalchemy_uri() -> None:
    """Test DuckDBEngineSpec.build_sqlalchemy_uri"""
    from superset.db_engine_specs.duckdb import DuckDBEngineSpec, DuckDBParametersType

    # No database provided, default to :memory:
    parameters = DuckDBParametersType()
    uri = DuckDBEngineSpec.build_sqlalchemy_uri(parameters)
    assert "duckdb:///:memory:" == uri

    # Database provided
    parameters = DuckDBParametersType(database="/path/to/duck.db")
    uri = DuckDBEngineSpec.build_sqlalchemy_uri(parameters)
    assert "duckdb:////path/to/duck.db" == uri


def test_md_build_sqlalchemy_uri() -> None:
    """Test MotherDuckEngineSpec.build_sqlalchemy_uri"""
    from superset.db_engine_specs.duckdb import (
        DuckDBParametersType,
        MotherDuckEngineSpec,
    )

    # No access token provided, throw ValueError
    parameters = DuckDBParametersType(database="my_db")
    with pytest.raises(ValueError):  # noqa: PT011
        MotherDuckEngineSpec.build_sqlalchemy_uri(parameters)

    # No database provided, default to "md:"
    parameters = DuckDBParametersType(access_token="token")  # noqa: S106
    uri = MotherDuckEngineSpec.build_sqlalchemy_uri(parameters)
    assert "duckdb:///md:?motherduck_token=token"

    # Database and access_token provided
    parameters = DuckDBParametersType(database="my_db", access_token="token")  # noqa: S106
    uri = MotherDuckEngineSpec.build_sqlalchemy_uri(parameters)
    assert "duckdb:///md:my_db?motherduck_token=token" == uri


def test_get_parameters_from_uri() -> None:
    from superset.db_engine_specs.duckdb import DuckDBEngineSpec

    uri = "duckdb:////path/to/duck.db"
    parameters = DuckDBEngineSpec.get_parameters_from_uri(uri)

    assert parameters["database"] == "/path/to/duck.db"

    uri = "duckdb:///md:my_db?motherduck_token=token"
    parameters = DuckDBEngineSpec.get_parameters_from_uri(uri)

    assert parameters["database"] == "md:my_db"
    assert parameters["access_token"] == "token"  # noqa: S105


def test_column_type_recognition() -> None:
    """Test that DuckDB column types are properly recognized as numeric."""
    from superset.db_engine_specs.duckdb import DuckDBEngineSpec

    # Test standard float/double types
    numeric_types = [
        "FLOAT",
        "DOUBLE",
        "DOUBLE PRECISION",
        "REAL",
        "DECIMAL(10,2)",
        "NUMERIC(10,2)",
        "INTEGER",
        "BIGINT",
        "SMALLINT",
        "TINYINT",
        # DuckDB-specific unsigned types
        "HUGEINT",
        "UBIGINT",
        "UINTEGER",
        "USMALLINT",
        "UTINYINT",
    ]

    for type_str in numeric_types:
        col_spec = DuckDBEngineSpec.get_column_spec(type_str)
        assert col_spec is not None, f"Type {type_str} should be recognized"
        assert col_spec.generic_type == GenericDataType.NUMERIC, (
            f"Type {type_str} should be recognized as NUMERIC, "
            f"got {col_spec.generic_type}"
        )


def test_motherduck_impersonation(mocker: MockerFixture) -> None:
    """
    Test ``impersonate_user`` embeds the username in the md: path.

    The hook lives on DuckDBEngineSpec because engine spec resolution is by
    backend name, so md: databases resolve to the DuckDB spec.
    """
    from sqlalchemy.engine.url import URL

    from superset.db_engine_specs.duckdb import DuckDBEngineSpec

    database = mocker.MagicMock()

    url = URL.create("duckdb", database="md:my_db", query={"motherduck_token": "abc"})
    url, engine_kwargs = DuckDBEngineSpec.impersonate_user(
        database=database,
        username="alice",
        user_token=None,
        url=url,
        engine_kwargs={},
    )
    assert url.database == "md:my_db?session_name=alice"
    assert url.username is None
    assert url.query["motherduck_token"] == "abc"  # noqa: S105
    assert engine_kwargs == {}


def test_duckdb_local_impersonation_is_a_noop(mocker: MockerFixture) -> None:
    """
    Test ``impersonate_user`` leaves local DuckDB URLs alone.

    The base implementation puts the username in the URL, which the DuckDB
    dialect rejects.
    """
    from sqlalchemy.engine.url import URL

    from superset.db_engine_specs.duckdb import DuckDBEngineSpec

    database = mocker.MagicMock()

    url = URL.create("duckdb", database="/path/to/duck.db")
    url, _ = DuckDBEngineSpec.impersonate_user(
        database=database,
        username="alice",
        user_token=None,
        url=url,
        engine_kwargs={},
    )
    assert url == URL.create("duckdb", database="/path/to/duck.db")


def test_duckdb_impersonation_drops_configured_username(
    mocker: MockerFixture,
) -> None:
    """
    Test ``impersonate_user`` drops a username configured in the URI.

    The DuckDB dialect rejects a username in the URL.
    """
    from sqlalchemy.engine.url import URL

    from superset.db_engine_specs.duckdb import DuckDBEngineSpec

    database = mocker.MagicMock()

    for db in ["md:my_db", "/path/to/duck.db"]:
        url, _ = DuckDBEngineSpec.impersonate_user(
            database=database,
            username="alice",
            user_token=None,
            url=URL.create("duckdb", username="configured", database=db),
            engine_kwargs={},
        )
        assert url.username is None


def test_motherduck_impersonation_escapes_structural_characters(
    mocker: MockerFixture,
) -> None:
    """
    Test ``impersonate_user`` escapes characters that would inject parameters.
    """
    from sqlalchemy.engine.url import URL

    from superset.db_engine_specs.duckdb import MotherDuckEngineSpec

    database = mocker.MagicMock()

    url = URL.create("duckdb", database="md:my_db?attach_mode=single")
    url, _ = MotherDuckEngineSpec.impersonate_user(  # inherited from DuckDBEngineSpec
        database=database,
        username="a&host=evil",
        user_token=None,
        url=url,
        engine_kwargs={},
    )
    assert url.database == "md:my_db?attach_mode=single&session_name=a%26host%3Devil"


def test_motherduck_impersonation_replaces_configured_session_name(
    mocker: MockerFixture,
) -> None:
    """
    Test ``impersonate_user`` replaces a session_name configured in the path.
    """
    from sqlalchemy.engine.url import URL

    from superset.db_engine_specs.duckdb import MotherDuckEngineSpec

    database = mocker.MagicMock()

    url = URL.create(
        "duckdb", database="md:my_db?session_name=fixed&attach_mode=single"
    )
    url, _ = MotherDuckEngineSpec.impersonate_user(
        database=database,
        username="alice",
        user_token=None,
        url=url,
        engine_kwargs={},
    )
    assert url.database == "md:my_db?attach_mode=single&session_name=alice"


def test_motherduck_impersonation_without_username(mocker: MockerFixture) -> None:
    """
    Test ``impersonate_user`` leaves the URL alone when there is no username.
    """
    from sqlalchemy.engine.url import URL

    from superset.db_engine_specs.duckdb import MotherDuckEngineSpec

    database = mocker.MagicMock()

    url = URL.create("duckdb", database="md:my_db")
    url, _ = MotherDuckEngineSpec.impersonate_user(
        database=database,
        username=None,
        user_token=None,
        url=url,
        engine_kwargs={},
    )
    assert url == URL.create("duckdb", database="md:my_db")


def test_fetch_data_preserves_cursor_description(mocker: MockerFixture) -> None:
    """
    DuckDBEngineSpec previously overrode fetch_data to capture and restore
    cursor.description around fetchall(), working around a bug in older
    versions of duckdb-engine, a driver Superset no longer uses. The bug no
    longer reproduced at the last duckdb-engine versions Superset pinned
    (duckdb-engine 0.17.0, duckdb 1.5.5 and 2.0.0). Confirm the inherited
    base fetch_data still works correctly against a real cursor with the
    current driver (duckdb-sqlalchemy 2.0.1.4 or later, duckdb 2.0.1 or
    later) now that the override is gone.
    """
    from sqlalchemy import create_engine

    from superset.db_engine_specs.duckdb import DuckDBEngineSpec

    engine = create_engine("duckdb:///:memory:")
    raw_conn = engine.raw_connection()
    try:
        cursor = raw_conn.cursor()
        database = mocker.MagicMock()
        DuckDBEngineSpec.execute(cursor, "SELECT 1 AS col1, 2 AS col2", database)

        data = DuckDBEngineSpec.fetch_data(cursor)

        assert data == [(1, 2)]
        assert cursor.description is not None
        assert [col[0] for col in cursor.description] == ["col1", "col2"]
    finally:
        raw_conn.close()


def test_extended_aggregation_func_median_stddev_var_compiles() -> None:
    """
    MEDIAN/STDDEV_SAMP/VAR_SAMP compile to the expected DuckDB SQL function
    calls. See `test_extended_aggregation_func_median_stddev_var_executes`
    for verification against a live in-process DuckDB instance.
    """
    from sqlalchemy import column

    from superset.db_engine_specs.duckdb import DuckDBEngineSpec

    col = column("sales")

    for aggregate, expected_sql in [
        ("MEDIAN", "median(sales)"),
        ("STDDEV_SAMP", "stddev_samp(sales)"),
        ("VAR_SAMP", "var_samp(sales)"),
    ]:
        func = DuckDBEngineSpec.get_extended_aggregation_func(aggregate)
        assert func is not None
        compiled = str(func(col).compile(compile_kwargs={"literal_binds": True}))
        assert compiled == expected_sql


def test_extended_aggregation_func_median_stddev_var_executes() -> None:
    """MEDIAN/STDDEV_SAMP/VAR_SAMP execute against a live in-process DuckDB
    instance and return values matching Python's `statistics` module
    (sample standard deviation/variance) for the same input.
    """
    import statistics

    from sqlalchemy import create_engine, literal_column, select, text

    from superset.db_engine_specs.duckdb import DuckDBEngineSpec

    values = [1.0, 2.0, 4.0, 8.0, 16.0]

    engine = create_engine("duckdb:///:memory:")
    with engine.connect() as conn:
        conn.execute(text("CREATE TABLE t (sales DOUBLE)"))
        conn.execute(
            text("INSERT INTO t VALUES (:sales)"),
            [{"sales": v} for v in values],
        )

        expected = {
            "MEDIAN": statistics.median(values),
            "STDDEV_SAMP": statistics.stdev(values),
            "VAR_SAMP": statistics.variance(values),
        }

        for aggregate, expected_value in expected.items():
            func = DuckDBEngineSpec.get_extended_aggregation_func(aggregate)
            assert func is not None
            query = select(func(literal_column("sales"))).select_from(text("t"))
            result = conn.execute(query).scalar()
            assert result == pytest.approx(expected_value)


def test_backslash_filter_value_compiles_verbatim_and_matches() -> None:
    """
    End-to-end: a string filter value containing a backslash compiles to a
    literal that a live in-process DuckDB instance reads back as the original
    value — the exact scenario of #38453.
    """
    from sqlalchemy import column, create_engine, text

    from superset.db_engine_specs.duckdb import DuckDBEngineSpec

    engine = create_engine("duckdb:///:memory:")
    DuckDBEngineSpec.register_engine_events(engine)

    value = "name\\email"
    expr = column("columnA").in_([value])
    compiled = str(expr.compile(engine, compile_kwargs={"literal_binds": True}))

    # verbatim single backslash inside the literal, not an escaped pair
    assert "'name\\email'" in compiled

    with engine.connect() as conn:
        conn.execute(text("CREATE TABLE t (columnA VARCHAR)"))
        conn.execute(
            text("INSERT INTO t VALUES (:v), (:o)"),
            [{"v": value, "o": "other"}],
        )
        # feed the compiled IN-list through the driver as a table function so
        # the literal SQL text itself (not a bound parameter) is exercised
        rows = conn.execute(
            text(
                # IN-list text comes from SQLAlchemy's literal compiler
                f"SELECT * FROM t WHERE columnA IN {compiled[compiled.index('(') :]}"  # noqa: S608
            )
        ).fetchall()
        assert [row[0] for row in rows] == [value]


def test_where_in_jinja_backslash_preserved_on_fresh_dialect() -> None:
    """A DuckDB virtual dataset using the ``where_in`` Jinja filter must not
    double backslashes. The Jinja helpers compile against
    ``Database.get_dialect()`` — a fresh dialect instance where
    ``_backslash_escapes`` is back to ``True`` — so the shared normalizer in
    ``jinja_context`` has to cover DuckDB too, not just PostgreSQL (#38453).
    """
    from duckdb_sqlalchemy import Dialect as DuckDBDialect

    from superset.jinja_context import WhereInMacro

    where_in = WhereInMacro(DuckDBDialect())
    assert where_in([r"C:\Users"]) == r"('C:\Users')"
    assert where_in(["name\\email"]) == r"('name\email')"


def test_extra_cache_escape_value_backslash_preserved_on_fresh_dialect() -> None:
    """The value-escaping path in ``ExtraCache`` uses the same fresh-dialect
    compilation (``current_username`` / ``url_param`` / guest attributes), so
    a backslash in a viewer-controlled macro must also round-trip verbatim.
    """
    from duckdb_sqlalchemy import Dialect as DuckDBDialect

    from superset.jinja_context import ExtraCache

    cache = ExtraCache(dialect=DuckDBDialect())
    assert cache._escape_value(r"C:\Users") == r"C:\Users"


def test_live_reflection_and_types_roundtrip() -> None:
    """
    Compatibility check against the installed DuckDB (1.x or 2.x): schema,
    table and column reflection, plus date/time, decimal and null values
    round-tripping through a time grain and a ``convert_dttm`` filter.
    """
    from decimal import Decimal

    from sqlalchemy import create_engine, inspect, text

    from superset.constants import TimeGrain
    from superset.db_engine_specs.duckdb import DuckDBEngineSpec

    engine = create_engine("duckdb:///:memory:")
    with engine.connect() as conn:
        conn.execute(text("CREATE SCHEMA s"))
        conn.execute(
            text(
                "CREATE TABLE s.t (ts TIMESTAMP, d DATE, amt DECIMAL(10, 2), "
                "name VARCHAR)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO s.t VALUES "
                "('2024-03-15 10:30:00', '2024-03-15', 12.34, 'a'), "
                "(NULL, NULL, NULL, NULL)"
            )
        )

        inspector = inspect(conn)
        assert "memory.s" in inspector.get_schema_names()
        assert inspector.get_table_names(schema="s") == ["t"]
        columns = {
            col["name"]: str(col["type"])
            for col in inspector.get_columns("t", schema="s")
        }
        assert columns == {
            "ts": "TIMESTAMP",
            "d": "DATE",
            "amt": "NUMERIC(10, 2)",
            "name": "VARCHAR",
        }

        month = DuckDBEngineSpec._time_grain_expressions[TimeGrain.MONTH]
        rows = conn.execute(
            text(f"SELECT {month.format(col='ts')}, d, amt, name FROM s.t")  # noqa: S608
        ).fetchall()
        assert rows == [
            (datetime(2024, 3, 1), datetime(2024, 3, 15).date(), Decimal("12.34"), "a"),
            (None, None, None, None),
        ]

        literal = DuckDBEngineSpec.convert_dttm("TIMESTAMP", datetime(2024, 3, 1))
        count = conn.execute(
            text(f"SELECT COUNT(*) FROM s.t WHERE ts >= {literal}")  # noqa: S608
        ).scalar()
        assert count == 1


def test_motherduck_properties() -> None:
    from superset.db_engine_specs.duckdb import DuckDBEngineSpec, MotherDuckEngineSpec

    assert MotherDuckEngineSpec.engine == "motherduck"
    assert MotherDuckEngineSpec.engine_name == "MotherDuck"
    assert issubclass(MotherDuckEngineSpec, DuckDBEngineSpec)
    assert MotherDuckEngineSpec.supports_catalog is True
    assert MotherDuckEngineSpec.supports_dynamic_catalog is True
    assert MotherDuckEngineSpec._is_motherduck("my_db") is True


def test_motherduck_metadata() -> None:
    from superset.db_engine_specs.duckdb import MotherDuckEngineSpec

    metadata = MotherDuckEngineSpec.metadata
    assert (
        "MotherDuck is a serverless cloud analytics platform" in metadata["description"]
    )
    assert metadata["logo"] == "motherduck.png"
    assert "duckdb-sqlalchemy" in metadata["pypi_packages"]
    assert metadata["homepage_url"] == "https://motherduck.com/"


def _keyed_duckdb_database(path: Path) -> "Database":
    """
    A DuckDB ``Database`` backed by a file with a ``customers`` table, an
    ``orders`` table that has a primary key and a foreign key to
    ``customers``, and an ``events`` table that has no primary key.
    """
    from sqlalchemy import create_engine, text

    from superset.models.core import Database

    engine = create_engine(f"duckdb:///{path}")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE customers (id INTEGER PRIMARY KEY)"))
        conn.execute(
            text(
                "CREATE TABLE orders ("
                "id INTEGER PRIMARY KEY, "
                "customer_id INTEGER REFERENCES customers(id), "
                "status VARCHAR)"
            )
        )
        # A table with no primary key.
        conn.execute(text("CREATE TABLE events (status VARCHAR)"))
    engine.dispose()

    return Database(database_name="duck", sqlalchemy_uri=f"duckdb:///{path}")


def test_get_table_metadata_primary_key(tmp_path: Path) -> None:
    """
    ``DuckDBEngineSpec.get_table_metadata`` returns the primary key of a
    DuckDB table in ``primaryKey``.
    """
    from superset.db_engine_specs.duckdb import DuckDBEngineSpec
    from superset.sql.parse import Table

    database = _keyed_duckdb_database(tmp_path / "keys.duckdb")

    metadata = DuckDBEngineSpec.get_table_metadata(database, Table("orders"))

    assert metadata["primaryKey"]["column_names"] == ["id"]
    assert metadata["primaryKey"]["type"] == "pk"


def test_get_table_metadata_without_primary_key(tmp_path: Path) -> None:
    """
    ``DuckDBEngineSpec.get_table_metadata`` returns an empty ``primaryKey``,
    with no name, no constrained columns and no ``type``, for a DuckDB table
    without one.
    """
    from superset.db_engine_specs.duckdb import DuckDBEngineSpec
    from superset.sql.parse import Table

    database = _keyed_duckdb_database(tmp_path / "keys.duckdb")

    metadata = DuckDBEngineSpec.get_table_metadata(database, Table("events"))

    assert metadata["primaryKey"] == {"constrained_columns": [], "name": None}


def test_get_table_metadata_foreign_keys(tmp_path: Path) -> None:
    """
    ``DuckDBEngineSpec.get_table_metadata`` returns the foreign keys of a
    DuckDB table in ``foreignKeys``.
    """
    from superset.db_engine_specs.duckdb import DuckDBEngineSpec
    from superset.sql.parse import Table

    database = _keyed_duckdb_database(tmp_path / "keys.duckdb")

    metadata = DuckDBEngineSpec.get_table_metadata(database, Table("orders"))

    assert [
        (fk["column_names"], fk["referred_table"], fk["referred_columns"], fk["type"])
        for fk in metadata["foreignKeys"]
    ] == [(["customer_id"], "customers", ["id"], "fk")]


def _listed_schema(database: "Database", prefix: str) -> str:
    """
    The schema ``get_schema_names()`` lists for the catalog starting with
    ``prefix``. The DuckDB dialect names it ``catalog.schema``, quoting either
    part when it needs it (``"Keys".main``).
    """
    from superset.db_engine_specs.duckdb import DuckDBEngineSpec

    with database.get_inspector() as inspector:
        schemas = DuckDBEngineSpec.get_schema_names(inspector)
    return next(
        s
        for s in schemas
        if s.lower().startswith(prefix) or s.strip('"').lower().startswith(prefix)
    )


@pytest.mark.parametrize("filename", ["keys.duckdb", "Keys.duckdb"])
def test_get_table_metadata_primary_key_with_listed_schema(
    tmp_path: Path, filename: str
) -> None:
    """
    ``get_table_metadata`` returns the primary key when given a schema from
    ``get_schema_names()``, which is named ``catalog.schema`` and quoted when
    it needs it (``"Keys".main``).
    """
    from superset.db_engine_specs.duckdb import DuckDBEngineSpec
    from superset.sql.parse import Table

    database = _keyed_duckdb_database(tmp_path / filename)
    schema = _listed_schema(database, "keys")

    metadata = DuckDBEngineSpec.get_table_metadata(database, Table("orders", schema))

    assert metadata["primaryKey"]["column_names"] == ["id"]


@pytest.mark.parametrize("filename", ["keys.duckdb", "Keys.duckdb"])
def test_get_table_metadata_foreign_keys_with_listed_schema(
    tmp_path: Path, filename: str
) -> None:
    """
    ``get_table_metadata`` returns the foreign keys when given a schema from
    ``get_schema_names()``, which is named ``catalog.schema`` and quoted when
    it needs it (``"Keys".main``).
    """
    from superset.db_engine_specs.duckdb import DuckDBEngineSpec
    from superset.sql.parse import Table

    database = _keyed_duckdb_database(tmp_path / filename)
    schema = _listed_schema(database, "keys")

    metadata = DuckDBEngineSpec.get_table_metadata(database, Table("orders", schema))

    assert [
        (fk["column_names"], fk["referred_table"], fk["referred_columns"], fk["type"])
        for fk in metadata["foreignKeys"]
    ] == [(["customer_id"], "customers", ["id"], "fk")]


def test_get_table_metadata_referred_schema_with_quoted_listed_schema(
    tmp_path: Path,
) -> None:
    """
    ``get_table_metadata`` returns the referred table's schema in the same
    ``catalog.schema`` form as the table's own schema, quotes included
    (``"Keys".main``). DuckDB does not allow a foreign key to reference a table
    in another catalog, so the two are always the same.
    """
    from superset.db_engine_specs.duckdb import DuckDBEngineSpec
    from superset.sql.parse import Table

    database = _keyed_duckdb_database(tmp_path / "Keys.duckdb")
    schema = _listed_schema(database, '"keys".')

    metadata = DuckDBEngineSpec.get_table_metadata(database, Table("orders", schema))

    assert [fk["referred_schema"] for fk in metadata["foreignKeys"]] == [schema]


@pytest.fixture
def quack_user(session: Session) -> Iterator["User"]:
    """
    A logged-in user for requests that record who saved an object (a chart does).
    The user is created through ``security_manager.add_user`` and deleted
    afterwards.
    """
    from flask import g
    from flask_appbuilder.security.sqla.models import User

    from superset import security_manager

    User.metadata.create_all(session.get_bind())
    user = security_manager.add_user(
        "quack_user", "quack", "user", "quack_user@example.com", [], "general"
    )
    g._login_user = user
    g.user = user

    yield user

    g.pop("_login_user", None)
    g.pop("user", None)
    session.delete(user)
    session.commit()


# Statements that make the Quack server refuse UPDATE and DELETE.
QUACK_READ_ONLY_AUTHORIZATION = (
    "CREATE MACRO quack_read_only(conn_id, query) AS "
    "CASE WHEN regexp_matches(query, '\\b(update|delete)\\b', 'i') "
    "THEN error('UPDATE and DELETE statements are not allowed') "
    "ELSE query END",
    "SET quack_authorization_function = 'quack_read_only'",
)


# Statements that make the Quack server refuse UPDATE and DELETE by returning
# false, which gives the client no reason.
QUACK_READ_ONLY_DENIED_AUTHORIZATION = (
    "CREATE MACRO quack_read_only(conn_id, query) AS "
    "NOT regexp_matches(query, '\\b(update|delete)\\b', 'i')",
    "SET quack_authorization_function = 'quack_read_only'",
)


@pytest.fixture
def quack_server(
    request: pytest.FixtureRequest, tmp_path: Path
) -> Iterator[tuple[int, str]]:
    """
    Serve a throwaway DuckDB file over Quack in a subprocess.

    Parametrize the fixture indirectly with a dict to change the server:
    ``disable_ssl`` (default ``True``) and ``extra_statements`` (default empty),
    a sequence of SQL statements to run on the server before it starts serving.
    """
    options = {
        "disable_ssl": True,
        "extra_statements": (),
        **getattr(request, "param", {}),
    }
    # Fixed token the tests put in the connection URL's password slot.
    token = "test-quack-token"  # noqa: S105
    disable_ssl = str(options["disable_ssl"]).lower()
    # Binding to port 0 makes the OS pick a free port. The socket is closed
    # before the server starts so quack_serve can listen on that port.
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]

    # Runs in a separate Python process. It creates table `t` (one row, id=1) and
    # attaches an in-memory database named `other`, installs and loads the quack
    # extension (INSTALL is a no-op once installed, and a fresh runner has none),
    # runs extra_statements, then starts serving over Quack.
    #
    # quack_serve returns immediately instead of blocking, and the server stops
    # when the process that started it exits. The final sleep keeps that process
    # alive so the server keeps serving; the fixture kills the process on teardown.
    script = f"""
import duckdb, time
con = duckdb.connect({str(tmp_path / "t.duckdb")!r})
con.execute("CREATE TABLE t AS SELECT 1 AS id")
con.execute("ATTACH ':memory:' AS other")
con.execute("INSTALL quack")
con.execute("LOAD quack")
for statement in {tuple(options["extra_statements"])!r}:
    con.execute(statement)
con.execute(
    "CALL quack_serve('quack:localhost:{port}', "
    "disable_ssl={disable_ssl}, token='{token}')"
)
time.sleep(3600)
"""
    process = subprocess.Popen([sys.executable, "-c", script])  # noqa: S603
    try:
        # Fixed wait for the server to start; there is no readiness check.
        time.sleep(2)
        yield port, token
    finally:
        # The script sleeps for an hour, so the server is killed on teardown.
        process.kill()
        process.wait()


def test_quack_token_is_masked_and_still_connects(
    quack_server: tuple[int, str],
) -> None:
    """
    The Quack token sits in the URI password slot. Saving the URI stores only
    the mask in ``sqlalchemy_uri`` and the real token in ``password``, and that
    stored token still authenticates against a live Quack server.
    """
    from sqlalchemy import create_engine, text
    from sqlalchemy.engine.url import make_url

    from superset.models.core import Database

    port, token = quack_server
    uri = f"duckdb+quack://:{token}@localhost:{port}/t?disable_ssl=true"

    database = Database(database_name="quack", sqlalchemy_uri=uri)
    database.set_sqlalchemy_uri(database.sqlalchemy_uri)

    assert token not in database.sqlalchemy_uri
    assert make_url(database.sqlalchemy_uri).password == "XXXXXXXXXX"  # noqa: S105
    assert database.password == token

    stored_uri = make_url(database.sqlalchemy_uri).set(password=database.password)
    engine = create_engine(stored_uri)
    with engine.connect() as connection:
        assert connection.execute(text("SELECT id FROM t")).scalar() == 1


def test_create_quack_database(
    session: Session,
    client: FlaskClient,
    full_api_access: None,
    quack_server: tuple[int, str],
) -> None:
    """
    A Quack connection can be created through the API. The connection test that
    runs on create reaches the live Quack server. A connection with no database
    can also be created from the form fields, with `database` sent as `null` as
    the edit form does for a saved URI that has no database path.
    """
    from superset.models.core import Database

    Database.metadata.create_all(session.get_bind())  # pylint: disable=no-member

    port, token = quack_server
    response = client.post(
        "/api/v1/database/",
        json={
            "database_name": "quack",
            "sqlalchemy_uri": (
                f"duckdb+quack://:{token}@localhost:{port}/t?disable_ssl=true"
            ),
        },
    )

    assert response.status_code == 201
    assert session.query(Database).one().database_name == "quack"

    response = client.post(
        "/api/v1/database/",
        json={
            "database_name": "quack_no_database",
            "engine": "duckdb",
            "driver": "quack",
            "configuration_method": "dynamic_form",
            "parameters": {
                "host": "localhost",
                "port": port,
                "password": token,
                "database": None,
                "query": {"disable_ssl": "true"},
            },
        },
    )

    assert response.status_code == 201


def _create_quack_database(
    session: Session,
    port: int,
    token: str,
    query: str = "disable_ssl=true",
    allow_dml: bool = False,
) -> "Database":
    """Create and persist a ``Database`` pointing at the Quack test server."""
    from superset.connectors.sqla.models import SqlaTable
    from superset.models.core import Database

    SqlaTable.metadata.create_all(session.get_bind())

    database = Database(
        database_name="quack",
        sqlalchemy_uri=f"duckdb+quack://:{token}@localhost:{port}/t?{query}",
        allow_dml=allow_dml,
    )
    database.set_sqlalchemy_uri(database.sqlalchemy_uri)
    session.add(database)
    session.flush()
    return database


def test_widget_creation(
    mocker: MockerFixture,
    session: Session,
    client: FlaskClient,
    full_api_access: None,
    quack_user: "User",
    quack_server: tuple[int, str],
) -> None:
    """
    A dataset can be created on a table served over Quack, and a chart on that
    dataset can be added to a dashboard. Creating the dataset makes Superset
    read the table's columns through the Quack connection.
    """
    from superset import security_manager
    from superset.connectors.sqla.models import SqlaTable
    from superset.models.dashboard import Dashboard
    from superset.models.slice import Slice

    # Treat the logged-in user as an admin.
    mocker.patch.object(security_manager, "is_admin", return_value=True)

    # Create a database that points at the Quack test server.
    port, token = quack_server
    database = _create_quack_database(session, port, token)

    # The schemas listed for catalog `t`, which is what the schema picker offers.
    schemas = list(database.get_all_schema_names(catalog="t"))

    # Create a dataset on table `t` in catalog `t`, with the listed schema;
    # Superset reads its columns over Quack.
    dataset_response = client.post(
        "/api/v1/dataset/",
        json={
            "database": database.id,
            "schema": schemas[0],
            "table_name": "t",
        },
    )

    assert dataset_response.status_code == 201
    dataset = session.query(SqlaTable).filter_by(table_name="t").one()
    # The columns match the server's table.
    assert [column.column_name for column in dataset.columns] == ["id"]

    # Create a dashboard.
    dashboard_response = client.post(
        "/api/v1/dashboard/",
        json={"dashboard_title": "quack dashboard"},
    )

    assert dashboard_response.status_code == 201
    dashboard = session.query(Dashboard).one()

    # Create a chart on the dataset and add it to the dashboard.
    chart_response = client.post(
        "/api/v1/chart/",
        json={
            "slice_name": "quack chart",
            "viz_type": "table",
            "datasource_id": dataset.id,
            "datasource_type": "table",
            "dashboards": [dashboard.id],
        },
    )

    assert chart_response.status_code == 201
    chart = session.query(Slice).one()
    # The chart is linked to the dataset and the dashboard.
    assert chart.slice_name == "quack chart"
    assert chart.datasource_id == dataset.id
    assert chart.dashboards == [dashboard]

    # The chart's query runs on the server, which accepts the generated SQL.
    data_response = client.post(
        "/api/v1/chart/data",
        json={
            "datasource": {"id": dataset.id, "type": "table"},
            "queries": [{"columns": ["id"]}],
            "result_format": "json",
            "result_type": "full",
        },
    )

    assert data_response.status_code == 200, data_response.data
    assert data_response.json["result"][0]["data"] == [{"id": 1}]


@pytest.mark.parametrize(
    "sql, expected",
    [
        pytest.param("SELECT * FROM t", [{"id": 1}], id="single_select"),
        pytest.param(
            "SELECT * FROM t; SELECT id + 1 AS id FROM t",
            [{"id": 2}],
            id="two_selects",
        ),
    ],
)
def test_sqllab_select_quack(
    mocker: MockerFixture,
    session: Session,
    client: FlaskClient,
    full_api_access: None,
    quack_server: tuple[int, str],
    sql: str,
    expected: list[dict[str, int]],
) -> None:
    """SELECTs run from SQL Lab reach the Quack server and return its rows."""
    # The test session is a plain ``Session``, not the ``scoped_session`` the
    # real ``db.session`` is, so the ``db.session()`` call inside this helper
    # would fail.
    mocker.patch("superset.sql_lab.warm_and_release_connection")
    port, token = quack_server
    database = _create_quack_database(session, port, token)

    response = client.post(
        "/api/v1/sqllab/execute/",
        json={"database_id": database.id, "sql": sql},
    )

    assert response.status_code == 200
    assert response.json["data"] == expected


def test_disconnect(
    mocker: MockerFixture,
    session: Session,
    client: FlaskClient,
    full_api_access: None,
    quack_server: tuple[int, str],
) -> None:
    """
    DISCONNECT cannot be run from SQL Lab: the Quack dialect owns the
    connection to the server and rejects the statement.
    """
    mocker.patch("superset.sql_lab.warm_and_release_connection")
    port, token = quack_server
    database = _create_quack_database(session, port, token)

    response = client.post(
        "/api/v1/sqllab/execute/",
        json={"database_id": database.id, "sql": "DISCONNECT"},
    )

    from superset.errors import SupersetErrorType

    assert response.status_code != 200
    error = response.json["errors"][0]
    assert error["error_type"] == SupersetErrorType.GENERIC_DB_ENGINE_ERROR
    assert (
        error["message"]
        == "CONNECT and DISCONNECT can not be used in a proxied Quack session."
    )


def test_dml(
    mocker: MockerFixture,
    session: Session,
    client: FlaskClient,
    full_api_access: None,
    quack_server: tuple[int, str],
) -> None:
    """DETACH is rejected as DML when the database has allow_dml off."""
    from superset.errors import SupersetErrorType

    mocker.patch("superset.sql_lab.warm_and_release_connection")
    port, token = quack_server
    database = _create_quack_database(session, port, token)
    assert not database.allow_dml

    response = client.post(
        "/api/v1/sqllab/execute/",
        json={"database_id": database.id, "sql": "DETACH t"},
    )

    assert response.status_code != 200
    assert (
        response.json["errors"][0]["error_type"]
        == SupersetErrorType.DML_NOT_ALLOWED_ERROR
    )


def test_allow_dml(
    mocker: MockerFixture,
    session: Session,
    client: FlaskClient,
    full_api_access: None,
    quack_server: tuple[int, str],
) -> None:
    """
    With allow_dml on, DETACH, UPDATE and DELETE run on the Quack server, but
    DISCONNECT is still rejected because the Quack dialect owns the connection.
    """
    from superset.errors import SupersetErrorType

    mocker.patch("superset.sql_lab.warm_and_release_connection")
    port, token = quack_server
    database = _create_quack_database(session, port, token, allow_dml=True)

    def run(sql: str) -> FlaskResponse:
        return client.post(
            "/api/v1/sqllab/execute/",
            json={"database_id": database.id, "sql": sql},
        )

    assert run("DETACH other").status_code == 200
    assert run("UPDATE t SET id = 2").status_code == 200
    assert run("DELETE FROM t").status_code == 200

    response = run("DISCONNECT")

    assert response.status_code != 200
    error = response.json["errors"][0]
    assert error["error_type"] == SupersetErrorType.GENERIC_DB_ENGINE_ERROR
    assert (
        error["message"]
        == "CONNECT and DISCONNECT can not be used in a proxied Quack session."
    )


@pytest.mark.parametrize(
    "quack_server, reason",
    [
        # The authorization function raises an error, and its text is the reason.
        (
            {"extra_statements": QUACK_READ_ONLY_AUTHORIZATION},
            "UPDATE and DELETE statements are not allowed",
        ),
        # The authorization function returns false, so the server gives no reason
        # and only says "Authorization failed".
        (
            {"extra_statements": QUACK_READ_ONLY_DENIED_AUTHORIZATION},
            "Authorization failed",
        ),
    ],
    indirect=["quack_server"],
)
@pytest.mark.parametrize("sql", ["UPDATE t SET id = 2", "DELETE FROM t"])
def test_dml_blocked_by_authorization(
    mocker: MockerFixture,
    session: Session,
    client: FlaskClient,
    full_api_access: None,
    quack_server: tuple[int, str],
    reason: str,
    sql: str,
) -> None:
    """
    With allow_dml on, Superset lets UPDATE and DELETE through, and the Quack
    server's authorization function refuses them.
    """
    from superset.errors import SupersetErrorType

    mocker.patch("superset.sql_lab.warm_and_release_connection")
    port, token = quack_server
    database = _create_quack_database(session, port, token, allow_dml=True)

    response = client.post(
        "/api/v1/sqllab/execute/",
        json={"database_id": database.id, "sql": sql},
    )

    assert response.status_code != 200
    error = response.json["errors"][0]
    assert (
        error["error_type"] == SupersetErrorType.CONNECTION_DATABASE_PERMISSIONS_ERROR
    )
    assert error["message"] == f"Not authorized by the Quack server: {reason}"


@pytest.mark.parametrize(
    "backend, driver, expected",
    [
        ("duckdb", None, "DuckDBEngineSpec"),
        ("duckdb", "duckdb_sqlalchemy", "DuckDBEngineSpec"),
        ("duckdb", "duckdb_engine", "DuckDBEngineSpec"),
        ("duckdb", "quack", "QuackEngineSpec"),
        ("duckdb", "unlisted_driver", "DuckDBEngineSpec"),
        ("motherduck", None, "MotherDuckEngineSpec"),
        ("motherduck", "unlisted_driver", "MotherDuckEngineSpec"),
    ],
)
def test_get_engine_spec_selects_by_driver(
    backend: str, driver: str | None, expected: str
) -> None:
    """The Quack driver selects QuackEngineSpec; other lookups are unchanged."""
    from superset.db_engine_specs import get_engine_spec

    assert get_engine_spec(backend, driver).__name__ == expected


@pytest.mark.parametrize(
    "quack_server, query, message",
    [
        pytest.param(
            {"disable_ssl": False},
            "disable_ssl=false",
            (
                "The Quack server's SSL certificate could not be verified. If it is "
                "self-signed, add its fingerprint to the connection URL as "
                "ssl_fingerprint."
            ),
            id="certificate_not_trusted",
        ),
        pytest.param(
            {"disable_ssl": False},
            "disable_ssl=true",
            (
                "The Quack server did not accept an unencrypted connection. If it has "
                "SSL "
                "enabled, remove disable_ssl=true from the connection URL."
            ),
            id="plain_http_to_ssl_server",
        ),
        pytest.param(
            {"disable_ssl": True},
            "disable_ssl=false",
            (
                "Could not establish an SSL connection to the Quack server. If it does "
                "not "
                "have SSL enabled, add disable_ssl=true to the connection URL."
            ),
            id="ssl_to_plain_server",
        ),
    ],
    indirect=["quack_server"],
)
def test_ssl_errors_on_test_connection(
    mocker: MockerFixture,
    session: Session,
    client: FlaskClient,
    full_api_access: None,
    quack_server: tuple[int, str],
    query: str,
    message: str,
) -> None:
    """The connection test surfaces SSL mismatches with a Quack server."""
    from superset.databases.api import DatabaseRestApi
    from superset.models.core import Database

    mocker.patch.object(DatabaseRestApi.datamodel, "_session", session)
    Database.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    mocker.patch("superset.utils.log.DBEventLogger.log")

    port, token = quack_server
    response = client.post(
        "/api/v1/database/test_connection/",
        json={
            "database_name": "quack",
            "sqlalchemy_uri": f"duckdb+quack://:{token}@localhost:{port}/t?{query}",
        },
    )

    from superset.errors import SupersetErrorType

    error = response.json["errors"][0]
    assert error["error_type"] == SupersetErrorType.GENERIC_DB_ENGINE_ERROR
    assert error["message"] == message


def test_invalid_token_on_test_connection(
    mocker: MockerFixture,
    session: Session,
    client: FlaskClient,
    full_api_access: None,
    quack_server: tuple[int, str],
) -> None:
    """A wrong Quack token is reported as an invalid password."""
    from superset.databases.api import DatabaseRestApi
    from superset.errors import SupersetErrorType
    from superset.models.core import Database

    mocker.patch.object(DatabaseRestApi.datamodel, "_session", session)
    Database.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    mocker.patch("superset.utils.log.DBEventLogger.log")

    port, token = quack_server
    response = client.post(
        "/api/v1/database/test_connection/",
        json={
            "database_name": "quack",
            "sqlalchemy_uri": (
                f"duckdb+quack://:wrong-{token}@localhost:{port}/t?disable_ssl=true"
            ),
        },
    )

    error = response.json["errors"][0]
    assert error["error_type"] == SupersetErrorType.CONNECTION_INVALID_PASSWORD_ERROR
    assert error["message"] == (
        "The Quack token is not valid. Check the password in the connection URL."
    )


def test_unreachable_server_on_test_connection(
    mocker: MockerFixture,
    session: Session,
    client: FlaskClient,
    full_api_access: None,
    quack_server: tuple[int, str],
) -> None:
    """
    Connecting to a port where no Quack server listens is reported as a host-down
    error that leaves out the host and port.
    """
    from superset.databases.api import DatabaseRestApi
    from superset.errors import SupersetErrorType
    from superset.models.core import Database

    mocker.patch.object(DatabaseRestApi.datamodel, "_session", session)
    Database.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    mocker.patch("superset.utils.log.DBEventLogger.log")

    # Binding to port 0 makes the OS pick a free port, and closing the socket
    # leaves nothing listening on it.
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        unused_port = sock.getsockname()[1]

    _, token = quack_server
    response = client.post(
        "/api/v1/database/test_connection/",
        json={
            "database_name": "quack",
            "sqlalchemy_uri": (
                f"duckdb+quack://:{token}@localhost:{unused_port}/t?disable_ssl=true"
            ),
        },
    )

    error = response.json["errors"][0]
    assert error["error_type"] == SupersetErrorType.CONNECTION_HOST_DOWN_ERROR
    assert error["message"] == (
        "Could not connect to the Quack server. Check that it is running and that "
        "the host and port in the connection URL are correct."
    )
    assert "localhost" not in error["message"]
    assert str(unused_port) not in error["message"]


def test_quack_get_schema_names_limits_to_selected_catalog(tmp_path: Path) -> None:
    """
    The dialect lists the schemas of every attached catalog, including DuckDB's
    internal `system` and `temp` ones. `get_schema_names` keeps only those of the
    catalog the inspector is connected to, without the catalog in the name.
    """
    from sqlalchemy import create_engine, inspect, text

    from superset.db_engine_specs.duckdb import QuackEngineSpec

    engine = create_engine(f"duckdb:///{tmp_path / 'sales.duckdb'}")
    with engine.begin() as conn:
        conn.execute(text("CREATE SCHEMA s"))
    with engine.begin() as conn:
        conn.execute(text(f"ATTACH '{tmp_path / 'other.duckdb'}' AS other"))
    with engine.begin() as conn:
        conn.execute(text("CREATE SCHEMA other.o"))

    inspector = inspect(engine)
    assert set(inspector.get_schema_names()) == {
        "other.main",
        "other.o",
        "sales.main",
        "sales.s",
        "system.information_schema",
        "system.main",
        "temp.main",
    }
    assert QuackEngineSpec.get_schema_names(inspector) == {"main", "s"}


def test_quack_get_schema_names_unquotes_schema_and_catalog(tmp_path: Path) -> None:
    """
    A schema or catalog name that needs quoting is quoted in the dialect's
    `<catalog>.<schema>` listing. The schema is returned without the catalog and
    without the quotes.
    """
    from sqlalchemy import create_engine, inspect, text

    from superset.db_engine_specs.duckdb import QuackEngineSpec

    engine = create_engine(f"duckdb:///{tmp_path / 'my sales.duckdb'}")
    with engine.begin() as conn:
        conn.execute(text('CREATE SCHEMA "my schema"'))

    inspector = inspect(engine)
    assert '"my sales"."my schema"' in inspector.get_schema_names()
    assert QuackEngineSpec.get_schema_names(inspector) == {"main", "my schema"}


def test_quack_connection_form_has_quack_fields() -> None:
    """
    Quack offers its own connection form (host, port, token as the password,
    database), not the DuckDB/MotherDuck one, whose `access_token` field builds
    `duckdb:///...` URIs.
    """
    from superset.db_engine_specs.duckdb import DuckDBEngineSpec, QuackEngineSpec

    quack_schema = QuackEngineSpec.parameters_json_schema()
    duckdb_schema = DuckDBEngineSpec.parameters_json_schema()

    assert set(quack_schema["properties"]) == {
        "host",
        "port",
        "password",
        "database",
        "query",
    }
    assert "access_token" in duckdb_schema["properties"]


def test_quack_build_sqlalchemy_uri() -> None:
    """
    The form's fields become a `duckdb+quack://` URI with the token in the password
    slot, shown in full rather than masked, and the extra query options appended.
    """
    from superset.db_engine_specs.duckdb import QuackEngineSpec

    uri = QuackEngineSpec.build_sqlalchemy_uri(
        {
            "host": "localhost",
            "port": 9494,
            "password": "secret",
            "database": "tpch",
            "query": {"disable_ssl": "true"},
        }
    )

    assert uri == "duckdb+quack://:secret@localhost:9494/tpch?disable_ssl=true"


def test_quack_get_parameters_from_uri() -> None:
    """
    A saved `duckdb+quack://` URI is split back into the form's fields, with the
    token as the password and the remaining query options kept.
    """
    from superset.db_engine_specs.duckdb import QuackEngineSpec

    parameters = QuackEngineSpec.get_parameters_from_uri(
        "duckdb+quack://:secret@localhost:9494/tpch?disable_ssl=true"
    )

    assert parameters == {
        "host": "localhost",
        "port": 9494,
        "password": "secret",
        "database": "tpch",
        "query": {"disable_ssl": "true"},
    }


def test_quack_validate_parameters(mocker: MockerFixture) -> None:
    """
    `host`, `port` and `password` are required; the others are optional. A
    non-numeric port is reported as an error instead of failing the request.
    """
    from superset.db_engine_specs.duckdb import QuackEngineSpec
    from superset.errors import SupersetErrorType

    mocker.patch("superset.db_engine_specs.base.is_hostname_valid", return_value=True)
    mocker.patch("superset.db_engine_specs.base.is_port_open", return_value=True)

    errors = QuackEngineSpec.validate_parameters(
        {"parameters": {"host": "localhost", "database": "tpch"}}
    )

    assert len(errors) == 1
    assert errors[0].extra is not None
    assert errors[0].extra["missing"] == ["password", "port"]

    assert (
        QuackEngineSpec.validate_parameters(
            {"parameters": {"host": "localhost", "port": 9494, "password": "secret"}}
        )
        == []
    )

    errors = QuackEngineSpec.validate_parameters(
        {"parameters": {"host": "localhost", "port": "abc", "password": "secret"}}  # type: ignore[typeddict-item]
    )

    assert [error.error_type for error in errors] == [
        SupersetErrorType.CONNECTION_INVALID_PORT_ERROR,
        SupersetErrorType.CONNECTION_INVALID_PORT_ERROR,
    ]


def test_quack_get_default_catalog_asks_server_without_url_path(
    tmp_path: Path, mocker: MockerFixture
) -> None:
    """
    With no database in the URL path, `get_default_catalog` asks the server for
    the catalog it is currently on.
    """
    from sqlalchemy import create_engine

    from superset.db_engine_specs.duckdb import QuackEngineSpec

    engine = create_engine(f"duckdb:///{tmp_path / 'sales.duckdb'}")
    database = mocker.MagicMock()
    database.url_object.database = None
    database.get_sqla_engine.return_value.__enter__.return_value = engine

    assert QuackEngineSpec.get_default_catalog(database) == "sales"


def test_quack_get_catalog_names_skips_internal_catalogs(tmp_path: Path) -> None:
    """
    `get_catalog_names` lists the attached catalogs and leaves out DuckDB's
    internal `system` and `temp` ones.
    """
    from sqlalchemy import create_engine, inspect, text

    from superset.db_engine_specs.duckdb import QuackEngineSpec

    engine = create_engine(f"duckdb:///{tmp_path / 'sales.duckdb'}")
    with engine.begin() as conn:
        conn.execute(text(f"ATTACH '{tmp_path / 'other.duckdb'}' AS other"))

    assert QuackEngineSpec.get_catalog_names(None, inspect(engine)) == {  # type: ignore[arg-type]
        "sales",
        "other",
    }


def test_quack_select_star_keeps_the_catalog(mocker: MockerFixture) -> None:
    """
    Quack supports cross-catalog queries, so `select_star` writes the table as
    `catalog.schema.table` and the query reaches a catalog other than the one
    the connection is on.
    """
    from sqlalchemy import create_engine

    from superset.db_engine_specs.duckdb import QuackEngineSpec
    from superset.sql.parse import Table

    database = mocker.MagicMock()
    database.compile_sqla_query = lambda query, catalog, schema: str(
        query.compile(compile_kwargs={"literal_binds": True})
    )

    sql = QuackEngineSpec.select_star(
        database=database,
        table=Table("orders", "main", "sales"),
        dialect=create_engine("duckdb:///:memory:").dialect,
        limit=10,
        show_cols=False,
        indent=False,
        latest_partition=False,
        cols=[],
    )

    assert QuackEngineSpec.supports_cross_catalog_queries
    assert "sales.main.orders" in sql


def test_duckdb_select_star_drops_the_catalog(mocker: MockerFixture) -> None:
    """
    The file-based DuckDB spec does not support cross-catalog queries, so
    `select_star` leaves the catalog out of the table name.
    """
    from sqlalchemy import create_engine

    from superset.db_engine_specs.duckdb import DuckDBEngineSpec
    from superset.sql.parse import Table

    database = mocker.MagicMock()
    database.compile_sqla_query = lambda query, catalog, schema: str(
        query.compile(compile_kwargs={"literal_binds": True})
    )

    sql = DuckDBEngineSpec.select_star(
        database=database,
        table=Table("orders", "main", "sales"),
        dialect=create_engine("duckdb:///:memory:").dialect,
        limit=10,
        show_cols=False,
        indent=False,
        latest_partition=False,
        cols=[],
    )

    assert not DuckDBEngineSpec.supports_cross_catalog_queries
    assert "sales" not in sql
    assert "main.orders" in sql
