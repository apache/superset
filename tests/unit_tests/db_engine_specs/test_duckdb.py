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

from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any, Optional, TYPE_CHECKING

import pytest
from pytest_mock import MockerFixture

from superset.utils import json
from superset.utils.core import GenericDataType
from tests.conftest import with_config
from tests.unit_tests.db_engine_specs.utils import assert_convert_dttm
from tests.unit_tests.fixtures.common import dttm  # noqa: F401

if TYPE_CHECKING:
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

    The base implementation puts the username in the URL, which duckdb-engine
    forwards as a ``connect()`` kwarg that duckdb rejects.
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

    duckdb-engine forwards it as a ``connect()`` kwarg that duckdb rejects.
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
    cursor.description around fetchall(), working around a duckdb-engine bug
    that no longer reproduces at current pinned versions (duckdb-engine
    0.17.0, duckdb 1.5.5 and 2.0.0). Confirm the inherited base fetch_data still works
    correctly against a real cursor now that the override is gone.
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


def test_register_engine_events_disables_backslash_escaping() -> None:
    """
    The duckdb dialect inherits ``_backslash_escapes = True`` from the
    psycopg2 PostgreSQL dialect and never probes a live connection to correct
    it, so string literals compiled with ``literal_binds`` double every
    backslash. A filter value like ``name\\email`` then matches zero rows
    (#38453). DuckDB has no escape character; the flag must be off.
    """
    from sqlalchemy import create_engine

    from superset.db_engine_specs.duckdb import DuckDBEngineSpec

    engine = create_engine("duckdb:///:memory:")
    DuckDBEngineSpec.register_engine_events(engine)

    assert engine.dialect._backslash_escapes is False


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
    from duckdb_engine import Dialect as DuckDBDialect

    from superset.jinja_context import WhereInMacro

    where_in = WhereInMacro(DuckDBDialect())
    assert where_in([r"C:\Users"]) == r"('C:\Users')"
    assert where_in(["name\\email"]) == r"('name\email')"


def test_extra_cache_escape_value_backslash_preserved_on_fresh_dialect() -> None:
    """The value-escaping path in ``ExtraCache`` uses the same fresh-dialect
    compilation (``current_username`` / ``url_param`` / guest attributes), so
    a backslash in a viewer-controlled macro must also round-trip verbatim.
    """
    from duckdb_engine import Dialect as DuckDBDialect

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
    assert "duckdb-engine" in metadata["pypi_packages"]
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
    with no name, no columns and no ``type``, for a DuckDB table without one.
    """
    from superset.db_engine_specs.duckdb import DuckDBEngineSpec
    from superset.sql.parse import Table

    database = _keyed_duckdb_database(tmp_path / "keys.duckdb")

    metadata = DuckDBEngineSpec.get_table_metadata(database, Table("events"))

    assert metadata["primaryKey"] == {"name": None, "column_names": []}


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


@pytest.mark.parametrize("filename", ["keys.duckdb", "Keys.duckdb"])
def test_pk_with_listed_schema(tmp_path: Path, filename: str) -> None:
    """
    ``get_pk_constraint`` returns the primary key when given a schema from
    ``get_schema_names()``, which duckdb-engine names ``catalog.schema``,
    quoting either part when it needs it (``"Keys".main``).
    """
    from superset.db_engine_specs.duckdb import DuckDBEngineSpec, get_pk_constraint
    from superset.sql.parse import Table

    database = _keyed_duckdb_database(tmp_path / filename)
    with database.get_inspector() as inspector:
        schemas = DuckDBEngineSpec.get_schema_names(inspector)
    schema = next(s for s in schemas if s.strip('"').lower().startswith("keys"))

    primary_key = get_pk_constraint(database, Table("orders", schema))

    assert primary_key["column_names"] == ["id"]


@pytest.mark.parametrize("filename", ["keys.duckdb", "Keys.duckdb"])
def test_fk_with_listed_schema(tmp_path: Path, filename: str) -> None:
    """
    ``get_fk_constraint`` returns the foreign keys when given a schema from
    ``get_schema_names()``, which duckdb-engine names ``catalog.schema``,
    quoting either part when it needs it (``"Keys".main``).
    """
    from superset.db_engine_specs.duckdb import DuckDBEngineSpec, get_fk_constraint
    from superset.sql.parse import Table

    database = _keyed_duckdb_database(tmp_path / filename)
    with database.get_inspector() as inspector:
        schemas = DuckDBEngineSpec.get_schema_names(inspector)
    schema = next(s for s in schemas if s.strip('"').lower().startswith("keys"))

    foreign_keys = get_fk_constraint(database, Table("orders", schema))

    assert [
        (fk["column_names"], fk["referred_table"], fk["referred_columns"], fk["type"])
        for fk in foreign_keys
    ] == [(["customer_id"], "customers", ["id"], "fk")]


def test_fk_referred_schema_with_quoted_listed_schema(tmp_path: Path) -> None:
    """
    ``get_fk_constraint`` returns just the schema, unquoted, as
    ``referred_schema`` when given a schema that ``get_schema_names()`` lists
    as ``catalog.schema`` with quotes (``"Keys".main``).
    """
    from superset.db_engine_specs.duckdb import DuckDBEngineSpec, get_fk_constraint
    from superset.sql.parse import Table

    database = _keyed_duckdb_database(tmp_path / "Keys.duckdb")
    with database.get_inspector() as inspector:
        schemas = DuckDBEngineSpec.get_schema_names(inspector)
    schema = next(s for s in schemas if s.startswith('"Keys".'))

    foreign_keys = get_fk_constraint(database, Table("orders", schema))

    assert [fk["referred_schema"] for fk in foreign_keys] == ["main"]


def test_fetch_arrow_from_a_duckdb_engine_cursor() -> None:
    import pyarrow as pa
    from sqlalchemy import create_engine

    from superset.db_engine_specs.duckdb import DuckDBEngineSpec

    assert DuckDBEngineSpec.supports_arrow_result is True
    connection = create_engine("duckdb:///:memory:").raw_connection()
    try:
        cursor = connection.cursor()
        cursor.execute("SELECT range AS id, range * 1.5 AS x FROM range(5)")
        table = DuckDBEngineSpec.fetch_arrow(cursor, limit=3)
        assert isinstance(table, pa.Table)
        assert table.column_names == ["id", "x"]
        assert table.column("id").to_pylist() == [0, 1, 2]
    finally:
        connection.close()


DUCKDB_ARROW_VALUES = [
    "170141183460469231731687303715884105727::HUGEINT",
    "(-170141183460469231731687303715884105728)::HUGEINT",
    "12::HUGEINT",
    "18446744073709551615::UBIGINT",
    "1.50::DECIMAL(10, 2)",
    "0.1::FLOAT",
    "'nan'::DOUBLE",
    "'a'::ENUM('a', 'b')",
    "'00000000-0000-0000-0000-000000000001'::UUID",
    "'{\"a\": 1}'::JSON",
    "DATE '2024-02-29'",
    "'infinity'::DATE",
    "'-infinity'::DATE",
    "'20000-01-01'::DATE",
    "'0044-03-15 (BC)'::DATE",
    "TIMESTAMP '2024-01-01 01:02:03.5'",
    "'infinity'::TIMESTAMP",
    "'-infinity'::TIMESTAMP",
    "'10000-01-01 01:02:03.5'::TIMESTAMP",
    "'0044-03-15 (BC) 01:02:03'::TIMESTAMP",
    "TIMESTAMPTZ '2024-01-01 00:00:00+00'",
    "'infinity'::TIMESTAMPTZ",
    "'10000-01-02 00:00:00+00'::TIMESTAMPTZ",
]

DUCKDB_ROW_PATH_VALUES = [
    "5::UHUGEINT",
    "170141183460469231731687303715884105728::UHUGEINT",
    "340282366920938463463374607431768211455::UHUGEINT",
    "12::DECIMAL(38, 0)",
    "MAP(['a'], [1])",
    "{'m': MAP(['a'], [1])}",
    "[1::UHUGEINT]",
    "[1, NULL, 3]",
    "{'k': 1}",
    "'10101'::BIT",
    "'123456789012345678901234567890123456789012345'::BIGNUM",
    "union_value(n := 1)",
    "INTERVAL 1 MONTH",
    "TIME '24:00:00'",
    "'2024-01-01 00:00:00.123456789'::TIMESTAMP_NS",
]


@pytest.fixture
def duckdb_cursor() -> Iterator[Any]:
    from sqlalchemy import create_engine

    connection = create_engine("duckdb:///:memory:").raw_connection()
    try:
        cursor = connection.cursor()
        cursor.execute("SET TimeZone = 'UTC'")
        yield cursor
    finally:
        connection.close()


@pytest.mark.parametrize("value", DUCKDB_ARROW_VALUES)
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT {value} AS v UNION ALL SELECT NULL",
        "SELECT * FROM (VALUES ({value}), ({ordinary})) AS t(v)",
        "SELECT * FROM (VALUES ({ordinary}), ({value})) AS t(v)",
    ],
)
def test_duckdb_arrow_result_matches_the_row_path(
    duckdb_cursor: Any, value: str, sql: str
) -> None:
    from superset.dataframe import df_to_records
    from superset.db_engine_specs.duckdb import DuckDBEngineSpec
    from superset.result_set import SupersetResultSet

    ordinary = next(
        (
            f"{name} '2024-05-06'"
            for name in ("DATE", "TIMESTAMPTZ", "TIMESTAMP")
            if value.startswith(f"{name} ") or value.endswith(f"::{name}")
        ),
        value,
    )
    sql = sql.format(value=value, ordinary=ordinary)
    duckdb_cursor.execute(sql)
    rows = SupersetResultSet(
        DuckDBEngineSpec.fetch_data(duckdb_cursor),
        duckdb_cursor.description,
        DuckDBEngineSpec,
    )
    duckdb_cursor.execute(sql)
    table = DuckDBEngineSpec.fetch_arrow(duckdb_cursor)
    assert table is not None
    arrow = SupersetResultSet.from_arrow(table, DuckDBEngineSpec)

    assert arrow.pa_table.column("v").to_pylist() == pytest.approx(
        rows.pa_table.column("v").to_pylist(), rel=0, abs=0, nan_ok=True
    )

    def comparable(result: SupersetResultSet) -> str:
        return json.dumps(
            df_to_records(result.to_pandas_df()),
            default=json.json_iso_dttm_ser,
            ignore_nan=True,
        )

    assert comparable(arrow) == comparable(rows)
    for key in ("type", "type_generic", "is_dttm"):
        assert arrow.columns[0][key] == rows.columns[0][key], key


def test_duckdb_decimals_are_reported_as_numeric(duckdb_cursor: Any) -> None:
    from superset.db_engine_specs.duckdb import DuckDBEngineSpec
    from superset.result_set import SupersetResultSet

    sql = "SELECT 1.50::DECIMAL(10, 2) AS v"
    duckdb_cursor.execute(sql)
    rows = SupersetResultSet(
        DuckDBEngineSpec.fetch_data(duckdb_cursor),
        duckdb_cursor.description,
        DuckDBEngineSpec,
    )
    duckdb_cursor.execute(sql)
    arrow = SupersetResultSet.from_arrow(
        DuckDBEngineSpec.fetch_arrow(duckdb_cursor), DuckDBEngineSpec
    )

    for result in (rows, arrow):
        assert result.columns[0]["type"] == "DECIMAL"
        assert result.columns[0]["type_generic"] == GenericDataType.NUMERIC


@pytest.mark.parametrize("value", DUCKDB_ROW_PATH_VALUES)
def test_duckdb_types_that_differ_in_arrow_use_the_row_path(
    duckdb_cursor: Any, value: str
) -> None:
    """The fallback is decided before the reader opens, so no rows are lost."""
    from superset.db_engine_specs.duckdb import DuckDBEngineSpec

    sql = f"SELECT 1 AS a, {value} AS v"  # noqa: S608
    duckdb_cursor.execute(sql)
    expected = duckdb_cursor.fetchall()

    duckdb_cursor.execute(sql)
    assert DuckDBEngineSpec.fetch_arrow(duckdb_cursor) is None
    assert DuckDBEngineSpec.fetch_data(duckdb_cursor) == expected


@pytest.mark.parametrize("unit", ["s", "ms", "us", "ns"])
def test_duckdb_from_arrow_keeps_timestamps_in_any_unit(unit: str) -> None:
    import pyarrow as pa

    from superset.db_engine_specs.duckdb import DuckDBEngineSpec
    from superset.result_set import SupersetResultSet

    column = pa.array([datetime(2024, 1, 2, 3, 4, 5), None], pa.timestamp(unit))
    result = SupersetResultSet.from_arrow(pa.table({"t": column}), DuckDBEngineSpec)

    assert result.pa_table.column("t").combine_chunks() == column


def test_duckdb_reader_batches_are_capped_by_the_limit() -> None:
    import duckdb
    import pyarrow as pa

    from superset.db_engine_specs.duckdb import DuckDBEngineSpec

    class _Cursor:
        description = [("a", duckdb.sqltypes.INTEGER)]
        batch_size: int | None = None

        def to_arrow_reader(self, batch_size: int = 1_000_000) -> pa.RecordBatchReader:
            self.batch_size = batch_size
            table = pa.table({"a": pa.array(range(10))})
            return pa.RecordBatchReader.from_batches(
                table.schema, table.to_batches(max_chunksize=batch_size)
            )

    cursor = _Cursor()
    table = DuckDBEngineSpec.fetch_arrow(cursor, limit=3)
    assert table is not None
    assert table.num_rows == 3
    assert cursor.batch_size == 3
