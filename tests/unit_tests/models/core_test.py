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

# pylint: disable=import-outside-toplevel
import base64
import gc
import logging
import sqlite3
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from itertools import count
from pathlib import Path
from threading import Barrier, Event, Thread
from typing import Any

import pandas as pd
import pytest
import sqlalchemy.exc
from flask import current_app
from flask_caching import Cache
from freezegun import freeze_time
from marshmallow import ValidationError
from pytest_mock import MockerFixture
from sqlalchemy import (
    Column,
    create_engine,
    Integer,
    MetaData,
    select,
    Table as SqlalchemyTable,
)
from sqlalchemy.engine import Engine
from sqlalchemy.engine.reflection import Inspector
from sqlalchemy.engine.url import make_url, URL
from sqlalchemy.orm.session import Session
from sqlalchemy.pool import QueuePool, SingletonThreadPool, StaticPool
from sqlalchemy.sql import Select

from superset.connectors.sqla.models import SqlaTable, TableColumn
from superset.databases.error_provenance import mark_database_engine_error
from superset.db_engine_specs.exceptions import SupersetDBAPIOperationalError
from superset.errors import SupersetErrorType
from superset.exceptions import (
    LockAlreadyHeldException,
    OAuth2Error,
    OAuth2RedirectError,
    SupersetGenericDBErrorException,
)
from superset.models.core import Database
from superset.sql.parse import LimitMethod, Table
from superset.utils import json
from tests.unit_tests.conftest import with_feature_flags

# sample config for OAuth2 tests
oauth2_client_info = {
    "oauth2_client_info": {
        "id": "my_client_id",
        "secret": "my_client_secret",
        "authorization_request_uri": "https://abcd1234.snowflakecomputing.com/oauth/authorize",
        "token_request_uri": "https://abcd1234.snowflakecomputing.com/oauth/token-request",
        "scope": "refresh_token session:role:USERADMIN",
    }
}


@pytest.fixture
def query() -> Select:
    """
    A nested query fixture used to test query optimization.
    """
    metadata = MetaData()
    some_table = SqlalchemyTable(
        "some_table",
        metadata,
        Column("a", Integer),
        Column("b", Integer),
        Column("c", Integer),
    )

    inner_select = select(some_table.c.a, some_table.c.b, some_table.c.c)
    outer_select = select(inner_select.c.a, inner_select.c.b).where(
        inner_select.c.a > 1,
        inner_select.c.b == 2,
    )

    return outer_select


def test_get_metrics(mocker: MockerFixture) -> None:
    """
    Tests for ``get_metrics``.
    """
    from superset.db_engine_specs.base import MetricType
    from superset.db_engine_specs.sqlite import SqliteEngineSpec
    from superset.models.core import Database

    database = Database(database_name="my_database", sqlalchemy_uri="sqlite://")
    assert database.get_metrics(Table("table")) == [
        {
            "expression": "COUNT(*)",
            "metric_name": "count",
            "metric_type": "count",
            "verbose_name": "COUNT(*)",
        }
    ]

    class CustomSqliteEngineSpec(SqliteEngineSpec):
        @classmethod
        def get_metrics(
            cls,
            database: Database,
            inspector: Inspector,
            table: Table,
        ) -> list[MetricType]:
            return [
                {
                    "expression": "COUNT(DISTINCT user_id)",
                    "metric_name": "count_distinct_user_id",
                    "metric_type": "count_distinct",
                    "verbose_name": "COUNT(DISTINCT user_id)",
                },
            ]

    database.get_db_engine_spec = mocker.MagicMock(return_value=CustomSqliteEngineSpec)
    assert database.get_metrics(Table("table")) == [
        {
            "expression": "COUNT(DISTINCT user_id)",
            "metric_name": "count_distinct_user_id",
            "metric_type": "count_distinct",
            "verbose_name": "COUNT(DISTINCT user_id)",
        },
    ]


def test_get_db_engine_spec(mocker: MockerFixture) -> None:
    """
    Tests for ``get_db_engine_spec``.
    """
    from superset.db_engine_specs import BaseEngineSpec
    from superset.models.core import Database

    # pylint: disable=abstract-method
    class PostgresDBEngineSpec(BaseEngineSpec):
        """
        A DB engine spec with drivers and a default driver.
        """

        engine = "postgresql"
        engine_aliases = {"postgres"}
        drivers = {
            "psycopg2": "The default Postgres driver",
            "asyncpg": "An async Postgres driver",
        }
        default_driver = "psycopg2"

    # pylint: disable=abstract-method
    class OldDBEngineSpec(BaseEngineSpec):
        """
        And old DB engine spec without drivers nor a default driver.
        """

        engine = "mysql"

    load_engine_specs = mocker.patch("superset.db_engine_specs.load_engine_specs")
    load_engine_specs.return_value = [
        PostgresDBEngineSpec,
        OldDBEngineSpec,
    ]
    # `get_db_engine_spec` is an `lru_cache` keyed on the URL, and the specs
    # below are only loaded on a miss -- so this test passed only as long as
    # nothing earlier in the session had resolved a Postgres URL. Any new test
    # anywhere that builds a `postgresql://` database made it fail, which is a
    # property of test ordering rather than of the code under test. Cleared
    # here, and again afterwards so the real specs are not left cached under a
    # mock's verdict.
    Database.get_db_engine_spec.cache_clear()

    assert (
        Database(database_name="db", sqlalchemy_uri="postgresql://").db_engine_spec
        == PostgresDBEngineSpec
    )
    assert (
        Database(
            database_name="db", sqlalchemy_uri="postgresql+psycopg2://"
        ).db_engine_spec
        == PostgresDBEngineSpec
    )
    assert (
        Database(
            database_name="db", sqlalchemy_uri="postgresql+asyncpg://"
        ).db_engine_spec
        == PostgresDBEngineSpec
    )
    assert (
        Database(
            database_name="db", sqlalchemy_uri="postgresql+fancynewdriver://"
        ).db_engine_spec
        == PostgresDBEngineSpec
    )
    assert (
        Database(database_name="db", sqlalchemy_uri="mysql://").db_engine_spec
        == OldDBEngineSpec
    )
    assert (
        Database(
            database_name="db", sqlalchemy_uri="mysql+mysqlconnector://"
        ).db_engine_spec
        == OldDBEngineSpec
    )
    assert (
        Database(
            database_name="db", sqlalchemy_uri="mysql+fancynewdriver://"
        ).db_engine_spec
        == OldDBEngineSpec
    )

    # The mocked specs above are cached against these URLs now; leaving them
    # there would answer a later test with a spec defined in this function's
    # body.
    Database.get_db_engine_spec.cache_clear()


@pytest.mark.parametrize(
    "dttm,col,database,result",
    [
        # A fractional bound ceils at the column's resolution, so
        # ``col >= bound`` and ``col < bound`` both stay exact: 45.6s
        # against an epoch_s column is 46, not 45, while the same
        # instant is exact at millisecond/microsecond resolution.
        (
            datetime(2023, 1, 1, 1, 23, 45, 600000),
            TableColumn(python_date_format="epoch_s"),
            Database(),
            "1672536226",
        ),
        (
            datetime(2023, 1, 1, 1, 23, 45, 600000),
            TableColumn(python_date_format="epoch_ms"),
            Database(),
            "1672536225600",
        ),
        (
            datetime(2023, 1, 1, 1, 23, 45, 600000),
            TableColumn(python_date_format="epoch_us"),
            Database(),
            "1672536225600000",
        ),
        # Sub-millisecond fractions ceil the same way for epoch_ms.
        (
            datetime(2023, 1, 1, 1, 23, 45, 600500),
            TableColumn(python_date_format="epoch_ms"),
            Database(),
            "1672536225601",
        ),
        (
            datetime(2023, 1, 1, 1, 23, 45, 600500),
            TableColumn(python_date_format="epoch_us"),
            Database(),
            "1672536225600500",
        ),
        # Bounds landing exactly on the column's resolution are
        # unchanged by the ceiling.
        (
            datetime(2023, 1, 1, 1, 23, 45),
            TableColumn(python_date_format="epoch_s"),
            Database(),
            "1672536225",
        ),
        (
            datetime(2023, 1, 1, 1, 23, 45),
            TableColumn(python_date_format="epoch_ms"),
            Database(),
            "1672536225000",
        ),
        # Pre-1970 bounds keep their sub-second part instead of
        # truncating to whole seconds: 1969-12-31 23:59:59.5 is -500
        # epoch_ms, not 0. At epoch_s resolution the ceiling gives 0,
        # the same answer the old truncating conversion gave.
        (
            datetime(1969, 12, 31, 23, 59, 59, 500000),
            TableColumn(python_date_format="epoch_s"),
            Database(),
            "0",
        ),
        (
            datetime(1969, 12, 31, 23, 59, 59, 500000),
            TableColumn(python_date_format="epoch_ms"),
            Database(),
            "-500",
        ),
        (
            datetime(1969, 12, 31, 23, 59, 59, 500000),
            TableColumn(python_date_format="epoch_us"),
            Database(),
            "-500000",
        ),
        # A pre-1970 bound between two milliseconds ceils toward the
        # epoch: -499.5ms becomes -499, not -500.
        (
            datetime(1969, 12, 31, 23, 59, 59, 500500),
            TableColumn(python_date_format="epoch_ms"),
            Database(),
            "-499",
        ),
        # A timezone-aware bound is converted, not read as wall clock.
        (
            datetime(
                2023, 1, 1, 2, 23, 45, 600000, tzinfo=timezone(timedelta(hours=1))
            ),
            TableColumn(python_date_format="epoch_ms"),
            Database(),
            "1672536225600",
        ),
        (
            datetime(2023, 1, 1, 1, 23, 45, 600000),
            TableColumn(python_date_format="%Y-%m-%d"),
            Database(),
            "'2023-01-01'",
        ),
        (
            datetime(2023, 1, 1, 1, 23, 45, 600000),
            TableColumn(column_name="ds"),
            Database(
                extra=json.dumps(
                    {
                        "python_date_format_by_column_name": {
                            "ds": "%Y-%m-%d",
                        },
                    },
                ),
                sqlalchemy_uri="foo://",
            ),
            "'2023-01-01'",
        ),
        (
            datetime(2023, 1, 1, 1, 23, 45, 600000),
            TableColumn(),
            Database(sqlalchemy_uri="foo://"),
            "'2023-01-01 01:23:45.600000'",
        ),
        (
            datetime(2023, 1, 1, 1, 23, 45, 600000),
            TableColumn(type="TimeStamp"),
            Database(sqlalchemy_uri="trino://"),
            "TIMESTAMP '2023-01-01 01:23:45.600000'",
        ),
    ],
)
def test_dttm_sql_literal(
    dttm: datetime,
    col: TableColumn,
    database: Database,
    result: str,
) -> None:
    assert SqlaTable(database=database).dttm_sql_literal(dttm, col) == result


@pytest.mark.parametrize(
    "uri",
    [
        "postgresql://user:pass@host:notaport/db",
        "not a SQLAlchemy URI",
        "uninstalled_dialect://host/db",
    ],
)
def test_connection_details_allow_uri_repair(app_context: None, uri: str) -> None:
    """Broken saved connections serialize enough information for the URI editor."""
    from superset.databases.schemas import DatabaseConnectionSchema

    database = Database(database_name="db", sqlalchemy_uri=uri, extra="{}")
    result = DatabaseConnectionSchema().dump(database)
    assert result["parameters"] == {}
    assert result["parameters_schema"] == {}
    assert result["sqlalchemy_uri"] == uri


def test_table_column_database() -> None:
    database = Database(database_name="db")
    assert TableColumn(database=database).database is database


def _prefixing_sql_query_mutator(sql: str, **kwargs: Any) -> str:
    """`SQL_QUERY_MUTATOR` stand-in that prepends a marker comment."""
    return f"-- mutated\n{sql}"


@pytest.mark.parametrize(
    "is_split,mutate_after_split,expect_mutated",
    [
        # A split-out statement is mutated only when the mutator is meant to run
        # after the split, and an un-split block only when it runs before.
        (True, True, True),
        (True, False, False),
        (False, False, True),
        (False, True, False),
    ],
)
def test_mutate_sql_based_on_config_respects_is_split(
    app_context: None,
    mocker: MockerFixture,
    is_split: bool,
    mutate_after_split: bool,
    expect_mutated: bool,
) -> None:
    """
    `mutate_sql_based_on_config` fires `SQL_QUERY_MUTATOR` only when the call
    site's `is_split` matches the `MUTATE_AFTER_SPLIT` config. Regression guard
    for issue #30169, where SQL Lab always passed the default `is_split=False`
    and so never mutated when `MUTATE_AFTER_SPLIT=True`.
    """
    database = Database(database_name="db", sqlalchemy_uri="sqlite://")
    mocker.patch.dict(
        current_app.config,
        {
            "SQL_QUERY_MUTATOR": _prefixing_sql_query_mutator,
            "MUTATE_AFTER_SPLIT": mutate_after_split,
        },
    )

    result = database.mutate_sql_based_on_config("SELECT 1", is_split=is_split)

    assert result == ("-- mutated\nSELECT 1" if expect_mutated else "SELECT 1")


def test_catalog_cache() -> None:
    """
    Test the catalog cache.
    """
    database = Database(
        database_name="db",
        sqlalchemy_uri="sqlite://",
        extra=json.dumps({"metadata_cache_timeout": {"catalog_cache_timeout": 10}}),
    )

    assert database.catalog_cache_enabled
    assert database.catalog_cache_timeout == 10
    assert not database.schema_cache_enabled
    assert database.schema_cache_timeout is None


@pytest.mark.parametrize("level", ["catalog", "schema", "table"])
@pytest.mark.parametrize(
    "stored, expected",
    [
        (3600, 3600),
        (0, 0),
        ("3600", 3600),
        ("0", 0),
        (" 60", 60),
        ("", None),
        ("1h", None),
        (None, None),
    ],
)
def test_metadata_cache_timeout_legacy_values(
    level: str, stored: object, expected: int | None
) -> None:
    """
    Legacy string timeouts, stored by older database forms, are read as integers;
    unparseable values fall back to the default timeout.
    """
    key = f"{level}_cache_timeout"
    database = Database(
        database_name="db",
        sqlalchemy_uri="sqlite://",
        extra=json.dumps({"metadata_cache_timeout": {key: stored}}),
    )

    assert getattr(database, f"{level}_cache_enabled")
    assert getattr(database, key) == expected


def test_get_default_catalog() -> None:
    """
    Test the `get_default_catalog` method.
    """
    database = Database(
        database_name="db",
        sqlalchemy_uri="postgresql://user:password@host:5432/examples",
    )

    assert database.get_default_catalog() == "examples"


def test_get_default_schema(mocker: MockerFixture) -> None:
    """
    Test the `get_default_schema` method.
    """
    database = Database(
        database_name="db",
        sqlalchemy_uri="postgresql://user:password@host:5432/examples",
    )

    get_inspector = mocker.patch.object(database, "get_inspector")
    with get_inspector() as inspector:
        inspector.default_schema_name = "public"

    assert database.get_default_schema("examples") == "public"
    get_inspector.assert_called_with(catalog="examples")


def test_get_all_catalog_names(mocker: MockerFixture) -> None:
    """
    Test the `get_all_catalog_names` method.
    """
    database = Database(
        database_name="db",
        sqlalchemy_uri="postgresql://user:password@host:5432/examples",
    )

    get_inspector = mocker.patch.object(database, "get_inspector")
    with get_inspector() as inspector:
        inspector.engine.connect().__enter__().execute.return_value = [
            ("examples",),
            ("other",),
        ]

    assert database.get_all_catalog_names(force=True) == {"examples", "other"}
    get_inspector.assert_called_with()


def test_get_all_schema_names_needs_oauth2(mocker: MockerFixture) -> None:
    """
    Test the `get_all_schema_names` method when OAuth2 is needed.
    """
    database = Database(
        database_name="db",
        sqlalchemy_uri="snowflake://:@abcd1234.snowflakecomputing.com/db",
        encrypted_extra=json.dumps(oauth2_client_info),
    )

    class DriverSpecificError(Exception):
        """
        A custom exception that is raised by the Snowflake driver.
        """

    mocker.patch.object(
        database.db_engine_spec,
        "oauth2_exception",
        DriverSpecificError,
    )
    mocker.patch.object(
        database.db_engine_spec,
        "get_schema_names",
        side_effect=DriverSpecificError("User needs to authenticate"),
    )
    mocker.patch.object(database, "get_inspector")
    user = mocker.MagicMock()
    user.id = 42
    mocker.patch("superset.db_engine_specs.base.g", user=user)

    with pytest.raises(OAuth2RedirectError) as excinfo:
        database.get_all_schema_names()

    assert excinfo.value.message == "You don't have permission to access the data."
    assert excinfo.value.error.error_type == SupersetErrorType.OAUTH2_REDIRECT


def test_get_all_catalog_names_needs_oauth2(mocker: MockerFixture) -> None:
    """
    Test the `get_all_catalog_names` method when OAuth2 is needed.
    """
    database = Database(
        database_name="db",
        sqlalchemy_uri="snowflake://:@abcd1234.snowflakecomputing.com/db",
        encrypted_extra=json.dumps(oauth2_client_info),
    )

    class DriverSpecificError(Exception):
        """
        A custom exception that is raised by the Snowflake driver.
        """

    mocker.patch.object(
        database.db_engine_spec,
        "oauth2_exception",
        DriverSpecificError,
    )
    mocker.patch.object(
        database.db_engine_spec,
        "get_catalog_names",
        side_effect=DriverSpecificError("User needs to authenticate"),
    )
    mocker.patch.object(database, "get_inspector")
    user = mocker.MagicMock()
    user.id = 42
    mocker.patch("superset.db_engine_specs.base.g", user=user)

    with pytest.raises(OAuth2RedirectError) as excinfo:
        database.get_all_catalog_names()

    assert excinfo.value.message == "You don't have permission to access the data."
    assert excinfo.value.error.error_type == SupersetErrorType.OAUTH2_REDIRECT


def test_get_all_table_names_in_schema_needs_oauth2(mocker: MockerFixture) -> None:
    """
    Test the `get_all_table_names_in_schema` method when OAuth2 is needed.
    """
    database = Database(
        database_name="db",
        sqlalchemy_uri="snowflake://:@abcd1234.snowflakecomputing.com/db",
        encrypted_extra=json.dumps(oauth2_client_info),
    )

    class DriverSpecificError(Exception):
        """
        A custom exception that is raised by the Snowflake driver.
        """

    mocker.patch.object(
        database.db_engine_spec,
        "oauth2_exception",
        DriverSpecificError,
    )
    mocker.patch.object(
        database.db_engine_spec,
        "get_table_names",
        side_effect=DriverSpecificError("User needs to authenticate"),
    )
    mocker.patch.object(database, "get_inspector")
    user = mocker.MagicMock()
    user.id = 42
    mocker.patch("superset.db_engine_specs.base.g", user=user)

    with pytest.raises(OAuth2RedirectError) as excinfo:
        database.get_all_table_names_in_schema(catalog=None, schema="public")

    assert excinfo.value.message == "You don't have permission to access the data."
    assert excinfo.value.error.error_type == SupersetErrorType.OAUTH2_REDIRECT


def test_get_all_view_names_in_schema_needs_oauth2(mocker: MockerFixture) -> None:
    """
    Test the `get_all_view_names_in_schema` method when OAuth2 is needed.
    """
    database = Database(
        database_name="db",
        sqlalchemy_uri="snowflake://:@abcd1234.snowflakecomputing.com/db",
        encrypted_extra=json.dumps(oauth2_client_info),
    )

    class DriverSpecificError(Exception):
        """
        A custom exception that is raised by the Snowflake driver.
        """

    mocker.patch.object(
        database.db_engine_spec,
        "oauth2_exception",
        DriverSpecificError,
    )
    mocker.patch.object(
        database.db_engine_spec,
        "get_view_names",
        side_effect=DriverSpecificError("User needs to authenticate"),
    )
    mocker.patch.object(database, "get_inspector")
    user = mocker.MagicMock()
    user.id = 42
    mocker.patch("superset.db_engine_specs.base.g", user=user)

    with pytest.raises(OAuth2RedirectError) as excinfo:
        database.get_all_view_names_in_schema(catalog=None, schema="public")

    assert excinfo.value.message == "You don't have permission to access the data."
    assert excinfo.value.error.error_type == SupersetErrorType.OAUTH2_REDIRECT


def test_get_all_materialized_view_names_in_schema_needs_oauth2(
    mocker: MockerFixture,
) -> None:
    """
    Test the `get_all_materialized_view_names_in_schema` method when OAuth2 is needed.
    """
    database = Database(
        database_name="db",
        sqlalchemy_uri="snowflake://:@abcd1234.snowflakecomputing.com/db",
        encrypted_extra=json.dumps(oauth2_client_info),
    )

    class DriverSpecificError(Exception):
        """
        A custom exception that is raised by the Snowflake driver.
        """

    mocker.patch.object(
        database.db_engine_spec,
        "oauth2_exception",
        DriverSpecificError,
    )
    mocker.patch.object(
        database.db_engine_spec,
        "get_materialized_view_names",
        side_effect=DriverSpecificError("User needs to authenticate"),
    )
    mocker.patch.object(database, "get_inspector")
    user = mocker.MagicMock()
    user.id = 42
    mocker.patch("superset.db_engine_specs.base.g", user=user)

    with pytest.raises(OAuth2RedirectError) as excinfo:
        database.get_all_materialized_view_names_in_schema(
            catalog=None, schema="public"
        )

    assert excinfo.value.message == "You don't have permission to access the data."
    assert excinfo.value.error.error_type == SupersetErrorType.OAUTH2_REDIRECT


def test_get_sqla_engine(mocker: MockerFixture) -> None:
    """
    Test `_get_sqla_engine`.
    """
    from superset.models.core import Database

    user = mocker.MagicMock()
    user.email = "alice.doe@example.org"
    mocker.patch(
        "superset.models.core.security_manager.find_user",
        return_value=user,
    )
    mocker.patch("superset.models.core.get_username", return_value="alice")

    create_engine_mock = mocker.patch(
        "superset.models.core.create_engine",
        return_value=create_engine("sqlite://"),
    )
    listen = mocker.spy(__import__("sqlalchemy").event, "listen")

    database = Database(database_name="my_db", sqlalchemy_uri="trino://")
    database._get_sqla_engine(nullpool=False)

    create_engine_mock.assert_called_with(
        make_url("trino:///"),
        connect_args={"source": "Apache Superset"},
    )
    listen.assert_any_call(
        create_engine_mock.return_value,
        "handle_error",
        mark_database_engine_error,
    )


def test_get_sqla_engine_honors_adjusted_connect_args(mocker: MockerFixture) -> None:
    """
    ``adjust_engine_params`` returns a *new* ``connect_args`` dict (the base
    impl merges ``enforce_uri_query_params`` into a fresh copy). The result must
    be written back into ``engine_kwargs`` so those enforced params actually
    reach ``create_engine``. Exercised via MySQL, which enforces
    ``local_infile=0`` this way; before the write-back the enforcement was
    silently dropped.
    """
    from superset.models.core import Database

    create_engine_mock = mocker.patch(
        "superset.models.core.create_engine",
        return_value=create_engine("sqlite://"),
    )

    database = Database(database_name="my_db", sqlalchemy_uri="mysql://u:p@h/db")
    database._get_sqla_engine(nullpool=False)

    _, kwargs = create_engine_mock.call_args
    assert kwargs["connect_args"].get("local_infile") == 0


def test_get_sqla_engine_enforced_connect_args_outlast_encrypted_extra(
    mocker: MockerFixture,
) -> None:
    """
    ``encrypted_extra`` is merged into ``engine_kwargs`` after
    ``adjust_engine_params`` has applied the engine spec's enforced
    ``connect_args``. The enforced values must stay authoritative, so an
    ``encrypted_extra`` that also provides ``connect_args`` cannot replace them.
    The merge is per-key, so an unrelated ``connect_args`` entry from
    ``encrypted_extra`` is kept. Exercised via MySQL, which enforces
    ``local_infile=0``.
    """
    from superset.models.core import Database

    create_engine_mock = mocker.patch(
        "superset.models.core.create_engine",
        return_value=create_engine("sqlite://"),
    )

    database = Database(
        database_name="my_db",
        sqlalchemy_uri="mysql://u:p@h/db",
        encrypted_extra=json.dumps(
            {"connect_args": {"local_infile": 1, "ssl": {"ca": "/x"}}}
        ),
    )
    database._get_sqla_engine(nullpool=False)

    _, kwargs = create_engine_mock.call_args
    assert kwargs["connect_args"].get("local_infile") == 0
    assert kwargs["connect_args"].get("ssl") == {"ca": "/x"}


def test_get_sqla_engine_enforced_connect_args_with_non_dict_encrypted_extra(
    mocker: MockerFixture,
) -> None:
    """
    A non-dict ``connect_args`` in ``encrypted_extra`` (e.g. ``null``) must be
    coerced to an empty mapping rather than raising a raw ``AttributeError``
    while the enforced arguments are re-applied. Exercised via MySQL, which
    enforces ``local_infile=0``.
    """
    from superset.models.core import Database

    create_engine_mock = mocker.patch(
        "superset.models.core.create_engine",
        return_value=create_engine("sqlite://"),
    )

    database = Database(
        database_name="my_db",
        sqlalchemy_uri="mysql://u:p@h/db",
        encrypted_extra=json.dumps({"connect_args": None}),
    )
    database._get_sqla_engine(nullpool=False)

    _, kwargs = create_engine_mock.call_args
    assert kwargs["connect_args"].get("local_infile") == 0


@pytest.mark.parametrize(
    "extra,encrypted_extra",
    [
        ("{}", None),
        (json.dumps({"engine_params": {"connect_args": {"local_infile": 1}}}), None),
        ("{}", json.dumps({"connect_args": {"local_infile": 1}})),
    ],
)
def test_get_sqla_engine_doris_enforces_local_infile(
    mocker: MockerFixture,
    extra: str,
    encrypted_extra: str | None,
) -> None:
    """
    ``DorisEngineSpec.adjust_engine_params`` does not call ``super()``, so the
    enforced ``connect_args`` it inherits from ``MySQLEngineSpec`` are applied
    only by ``_get_sqla_engine``. pydoris' dialect subclasses
    ``MySQLDialect_mysqldb`` (driver ``mysqldb``), so ``doris://`` connections
    get ``local_infile=0`` whether ``connect_args`` are unset or set through
    ``extra`` or ``encrypted_extra``.
    """
    from sqlalchemy.dialects import registry
    from sqlalchemy.dialects.mysql.mysqldb import MySQLDialect_mysqldb

    from superset.models.core import Database

    class PyDorisDialect(MySQLDialect_mysqldb):
        name = "pydoris"

    mocker.patch.dict(registry.impls, {"doris": lambda: PyDorisDialect})
    create_engine_mock = mocker.patch(
        "superset.models.core.create_engine",
        return_value=create_engine("sqlite://"),
    )

    database = Database(
        database_name="my_db",
        sqlalchemy_uri="doris://u:p@h/db",
        extra=extra,
        encrypted_extra=encrypted_extra,
    )
    database._get_sqla_engine(nullpool=False)

    _, kwargs = create_engine_mock.call_args
    assert kwargs["connect_args"].get("local_infile") == 0


@pytest.mark.parametrize(
    "extra,encrypted_extra",
    [
        ("{}", None),
        (json.dumps({"engine_params": {"connect_args": {"local_infile": 1}}}), None),
        ("{}", json.dumps({"connect_args": {"local_infile": 1}})),
    ],
)
def test_get_sqla_engine_starrocks_enforces_local_infile(
    mocker: MockerFixture,
    extra: str,
    encrypted_extra: str | None,
) -> None:
    """
    ``StarRocksEngineSpec.adjust_engine_params`` does not call ``super()``, so
    the enforced ``connect_args`` it inherits from ``MySQLEngineSpec`` are
    applied only by ``_get_sqla_engine``. The StarRocks dialect subclasses
    ``MySQLDialect_pymysql`` (driver ``pymysql``).
    """
    from sqlalchemy.dialects import registry
    from sqlalchemy.dialects.mysql.pymysql import MySQLDialect_pymysql

    from superset.models.core import Database

    class StarRocksDialect(MySQLDialect_pymysql):
        name = "starrocks"

    mocker.patch.dict(registry.impls, {"starrocks": lambda: StarRocksDialect})
    create_engine_mock = mocker.patch(
        "superset.models.core.create_engine",
        return_value=create_engine("sqlite://"),
    )

    database = Database(
        database_name="my_db",
        sqlalchemy_uri="starrocks://u:p@h/catalog.db",
        extra=extra,
        encrypted_extra=encrypted_extra,
    )
    database._get_sqla_engine(nullpool=False)

    _, kwargs = create_engine_mock.call_args
    assert kwargs["connect_args"].get("local_infile") == 0


def test_get_sqla_engine_caches_engine_per_url(mocker: MockerFixture) -> None:
    """
    Regression for #27897: a single SQLAlchemy ``Engine`` should be created per
    process/URL, not on every ``_get_sqla_engine`` call.

    Per the SQLAlchemy docs (https://docs.sqlalchemy.org/en/20/core/connections.html),
    the engine is meant to be created once and reused so its connection pool
    can do its job. Calling ``create_engine`` repeatedly defeats pooling, so
    user-configured pools (e.g. via ``DB_CONNECTION_MUTATOR``) never persist
    state between requests.

    Exercises the production default path (``nullpool=True``) — every
    in-tree callsite uses it — so the assertion would have caught a fix
    that only engaged under ``nullpool=False``.
    """
    from superset.models.core import _ENGINE_CACHE, Database

    # Clear the process-wide cache so prior tests don't poison this assertion.
    _ENGINE_CACHE.clear()

    mocker.patch(
        "superset.models.core.security_manager.find_user",
        return_value=None,
    )
    create_engine_mock = mocker.patch(
        "superset.models.core.create_engine",
        return_value=create_engine("sqlite://"),
    )
    listen = mocker.spy(__import__("sqlalchemy").event, "listen")

    try:
        database = Database(database_name="my_db", sqlalchemy_uri="trino://")
        database.id = 1  # Cache is keyed on id; skipped for unsaved instances.
        database._get_sqla_engine()
        database._get_sqla_engine()

        assert create_engine_mock.call_count == 1, (
            "Database._get_sqla_engine should reuse the engine for the same URL "
            f"(create_engine called {create_engine_mock.call_count} times)"
        )
        listen.assert_any_call(
            create_engine_mock.return_value,
            "handle_error",
            mark_database_engine_error,
        )
    finally:
        _ENGINE_CACHE.clear()


def test_get_sqla_engine_does_not_cache_unsaved_instances(
    mocker: MockerFixture,
) -> None:
    """
    Two distinct unsaved ``Database`` instances (``id is None``) with the
    same URI must not share a cache entry — they're different in-memory
    objects and may have diverging config that isn't yet persisted.
    """
    from superset.models.core import _ENGINE_CACHE, Database

    _ENGINE_CACHE.clear()
    mocker.patch(
        "superset.models.core.security_manager.find_user",
        return_value=None,
    )
    create_engine_mock = mocker.patch(
        "superset.models.core.create_engine",
        return_value=create_engine("sqlite://"),
    )
    listen = mocker.spy(__import__("sqlalchemy").event, "listen")

    Database(database_name="db_a", sqlalchemy_uri="trino://")._get_sqla_engine()
    Database(database_name="db_b", sqlalchemy_uri="trino://")._get_sqla_engine()

    assert create_engine_mock.call_count == 2
    handle_error_calls = [
        call
        for call in listen.call_args_list
        if len(call.args) > 1 and call.args[1] == "handle_error"
    ]
    assert handle_error_calls == [
        mocker.call(
            create_engine_mock.return_value,
            "handle_error",
            mark_database_engine_error,
        ),
        mocker.call(
            create_engine_mock.return_value,
            "handle_error",
            mark_database_engine_error,
        ),
    ]
    assert _ENGINE_CACHE == {}


def test_engine_cache_evicted_on_update_and_delete(mocker: MockerFixture) -> None:
    """
    Regression for #27897: engines cached for a database must be evicted when
    that database is updated or deleted so that stale connections (old password,
    old host, old SSH tunnel) do not linger in memory across config changes.
    """
    from unittest.mock import MagicMock

    from superset.models.core import (
        _ENGINE_CACHE,
        _ENGINE_CACHE_LOCK,
        _evict_engine_cache,
    )

    # Seed the cache with two entries for database id=1 and one for id=2.
    with _ENGINE_CACHE_LOCK:
        _ENGINE_CACHE.clear()
        _ENGINE_CACHE[(1, "postgresql://old-host/db", "")] = MagicMock()
        _ENGINE_CACHE[(1, "postgresql://new-host/db", "")] = MagicMock()
        _ENGINE_CACHE[(2, "postgresql://other/db", "")] = MagicMock()

    db_instance = MagicMock()
    db_instance.id = 1
    _evict_engine_cache(mapper=None, connection=None, target=db_instance)

    # Both id=1 entries gone; id=2 entry untouched.
    assert not any(k[0] == 1 for k in _ENGINE_CACHE)
    assert any(k[0] == 2 for k in _ENGINE_CACHE)


def test_engine_cache_eviction_survives_dispose_failure() -> None:
    """
    Evicted engines are disposed, and an engine that fails to dispose must not
    interrupt the update or delete, nor keep the others from being disposed.
    """
    from unittest.mock import MagicMock

    from superset.models.core import (
        _ENGINE_CACHE,
        _ENGINE_CACHE_LOCK,
        _evict_engine_cache,
    )

    failing, healthy, other, shared = (
        MagicMock(pool=MagicMock(spec=QueuePool)) for _ in range(4)
    )
    failing.dispose.side_effect = RuntimeError("boom")
    # A single shared connection would be closed under its users by disposal.
    shared.pool = MagicMock(spec=StaticPool)
    with _ENGINE_CACHE_LOCK:
        _ENGINE_CACHE.clear()
        _ENGINE_CACHE[(1, "postgresql://old-host/db", "")] = failing
        _ENGINE_CACHE[(1, "postgresql://new-host/db", "")] = healthy
        _ENGINE_CACHE[(1, "postgresql://shared-host/db", "")] = shared
        _ENGINE_CACHE[(2, "postgresql://other/db", "")] = other

    db_instance = MagicMock()
    db_instance.id = 1
    try:
        _evict_engine_cache(mapper=None, connection=None, target=db_instance)

        failing.dispose.assert_called_once()
        healthy.dispose.assert_called_once()
        shared.dispose.assert_not_called()
        other.dispose.assert_not_called()
    finally:
        _ENGINE_CACHE.clear()


@pytest.mark.parametrize("poolclass", [StaticPool, SingletonThreadPool])
def test_engine_cache_eviction_keeps_checked_out_connection_usable(
    poolclass: type,
) -> None:
    """
    Disposing a ``StaticPool`` or ``SingletonThreadPool`` closes its connections
    even while they are checked out, which would break a query that is running
    when the database is edited. Those engines are evicted without being
    disposed.
    """
    from unittest.mock import MagicMock

    from superset.models.core import _ENGINE_CACHE, _evict_engine_cache

    engine = create_engine("sqlite://", poolclass=poolclass)
    _ENGINE_CACHE.clear()
    _ENGINE_CACHE[(1, "sqlite://", "")] = engine
    try:
        with engine.connect() as connection:
            db_instance = MagicMock()
            db_instance.id = 1
            _evict_engine_cache(mapper=None, connection=None, target=db_instance)

            assert _ENGINE_CACHE == {}
            assert connection.execute(select(1)).scalar() == 1
    finally:
        _ENGINE_CACHE.clear()
        engine.dispose()


@pytest.fixture
def small_engine_cache(mocker: MockerFixture) -> dict[tuple[int, str, str], Engine]:
    """An empty engine cache that keeps at most three engines per database."""
    mocker.patch("superset.models.core._ENGINE_CACHE_MAX_PER_DATABASE", 3)
    return mocker.patch("superset.models.core._ENGINE_CACHE", {})


def test_engine_cache_is_limited_with_ssh_tunnel(
    mocker: MockerFixture,
    small_engine_cache: dict[tuple[int, str, str], Engine],
) -> None:
    """
    Every SSH tunnel listens on a new local port, which is part of the cache key,
    so using the same connection again never finds the engine cached before.
    """
    from superset.databases.ssh_tunnel.models import SSHTunnel

    ports = count(40000)

    def open_tunnel(**_: Any) -> Any:
        tunnel = mocker.MagicMock(
            local_bind_address=("127.0.0.1",), local_bind_port=next(ports)
        )
        tunnel.__enter__.return_value = tunnel
        return tunnel

    mocker.patch("superset.extensions.ssh.sshtunnel.open_tunnel", open_tunnel)
    database = Database(
        id=1,
        database_name="tunneled",
        sqlalchemy_uri="postgresql://user:password@db.internal:5432/shop",
        ssh_tunnel=SSHTunnel(
            server_address="ssh.internal",
            server_port=22,
            username="user",
            password="password",  # noqa: S106
        ),
    )

    for _ in range(10):
        with database.get_sqla_engine():
            pass

    assert [make_url(url).port for _, url, _ in small_engine_cache] == [
        40007,
        40008,
        40009,
    ]


def test_engine_cache_is_limited_with_trino_login(
    small_engine_cache: dict[tuple[int, str, str], Engine],
) -> None:
    """
    The Trino login object is built on each call and its ``repr`` is its memory
    address, so the cache key is new each time although the login is the same.
    """
    database = Database(
        id=1,
        database_name="trino",
        sqlalchemy_uri="trino://trino.internal:443/hive",
        encrypted_extra=json.dumps(
            {"auth_method": "jwt", "auth_params": {"token": "same-token"}}
        ),
    )

    for _ in range(10):
        with database.get_sqla_engine():
            pass

    assert len(small_engine_cache) == 3


def test_engine_cache_limit_keeps_engines_in_use(
    small_engine_cache: dict[tuple[int, str, str], Engine],
) -> None:
    """
    The limit drops the least recently used engines of the database that reached
    it, and never an engine of another database.
    """

    def get_engine(database_id: int, name: str) -> Engine:
        database = Database(
            id=database_id,
            database_name=f"db{database_id}",
            sqlalchemy_uri=f"postgresql://user:password@db.internal/{name}",
        )
        with database.get_sqla_engine() as engine:
            return engine

    other = get_engine(2, "other")
    used_often = get_engine(1, "used_often")
    used_once = get_engine(1, "used_once")
    for i in range(10):
        get_engine(1, f"new_{i}")
        assert get_engine(1, "used_often") is used_often

    assert get_engine(2, "other") is other
    assert get_engine(1, "used_once") is not used_once


def test_engine_cache_limit_closes_idle_pooled_connections(
    mocker: MockerFixture,
    small_engine_cache: dict[tuple[int, str, str], Engine],
    tmp_path: Path,
) -> None:
    """
    An engine dropped by the limit closes the idle connections of its pool, and a
    connection that is running a query at that moment stays usable.
    """
    mocker.patch.dict(
        current_app.config,
        {
            "DB_CONNECTION_MUTATOR": lambda uri, params, *_: (
                uri,
                {**params, "poolclass": QueuePool},
            )
        },
    )

    def get_engine(name: str) -> Engine:
        database = Database(
            id=1, database_name="pooled", sqlalchemy_uri=f"sqlite:///{tmp_path}/{name}"
        )
        with database.get_sqla_engine() as engine:
            return engine

    idle = get_engine("idle.db")
    with idle.connect():
        pass
    assert idle.pool.checkedin() == 1

    with get_engine("busy.db").connect() as connection:
        for i in range(3):
            get_engine(f"new_{i}.db")

        assert len(small_engine_cache) == 3
        assert idle.pool.checkedin() == 0
        assert connection.execute(select(1)).scalar() == 1


@pytest.fixture
def duckdb_engine_cache() -> Iterator[None]:
    """
    Isolate the engine cache for tests that open a real DuckDB file. Garbage
    collection is paused so that an engine or connection that is dropped
    without being closed is not released by an incidental collection, which
    keeps the tests deterministic.
    """
    from superset.models.core import _ENGINE_CACHE

    pytest.importorskip("duckdb_engine")
    _ENGINE_CACHE.clear()
    gc.collect()
    gc.disable()
    try:
        yield
    finally:
        gc.enable()
        for engine in list(_ENGINE_CACHE.values()):
            engine.dispose()
        _ENGINE_CACHE.clear()


@pytest.fixture
def pooled_duckdb(mocker: MockerFixture, duckdb_engine_cache: None) -> None:
    """
    A DuckDB deployment whose ``DB_CONNECTION_MUTATOR`` swaps the default
    ``NullPool`` for a real pool, so cached engines keep their connection open
    between requests.
    """

    def mutator(
        uri: Any, params: dict[str, Any], *_: Any
    ) -> tuple[Any, dict[str, Any]]:
        return uri, {**params, "poolclass": QueuePool, "pool_size": 1}

    mocker.patch.dict(current_app.config, {"DB_CONNECTION_MUTATOR": mutator})


def _duckdb_database(path: Path, threads: int) -> Database:
    """A saved DuckDB database whose connection settings differ by ``threads``."""
    database = Database(
        database_name="duck",
        sqlalchemy_uri=f"duckdb:///{path}",
        extra=json.dumps(
            {"engine_params": {"connect_args": {"config": {"threads": threads}}}}
        ),
    )
    database.id = 1
    return database


def _query_duckdb(database: Database) -> None:
    with database.get_sqla_engine() as engine, engine.connect() as connection:
        connection.execute(select(1))


@pytest.mark.usefixtures("pooled_duckdb")
def test_engine_evicted_on_update_releases_pooled_connection(tmp_path: Path) -> None:
    """
    DuckDB allows one configuration per database file per process. A cached
    engine whose pool holds an idle connection must therefore release it when
    the database is explicitly evicted, or the edited configuration cannot be
    opened until the discarded engine happens to be garbage collected.
    """
    from superset.models.core import _evict_engine_cache

    path = tmp_path / "db.duckdb"
    _query_duckdb(_duckdb_database(path, threads=1))

    edited = _duckdb_database(path, threads=2)
    _evict_engine_cache(mapper=None, connection=None, target=edited)

    _query_duckdb(edited)


def _saved_duckdb_database(session: Session, path: Path) -> Database:
    """Persist a DuckDB ``Database`` and leave a committed row to edit."""
    Database.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    database = _duckdb_database(path, threads=1)
    session.add(database)
    session.commit()
    return database


@pytest.mark.usefixtures("pooled_duckdb")
def test_engine_evicted_again_when_update_rolls_back(
    session: Session, tmp_path: Path
) -> None:
    """
    The update's eviction runs at flush, before the transaction is known to
    commit. If the update then rolls back after an engine built from the edited
    settings was cached, the committed settings must not be blocked by that
    engine's pooled connection.
    """
    path = tmp_path / "db.duckdb"
    database = _saved_duckdb_database(session, path)
    _query_duckdb(database)

    database.extra = _duckdb_database(path, threads=2).extra
    session.flush()  # after_update evicts the engine for the committed settings
    _query_duckdb(database)  # e.g. the permission sync after the edit

    session.rollback()

    _query_duckdb(_duckdb_database(path, threads=1))


@pytest.mark.usefixtures("pooled_duckdb")
def test_engine_not_evicted_by_rollback_after_commit(
    session: Session, tmp_path: Path
) -> None:
    """
    Only a rollback of the transaction that evicted the engines evicts them
    again; an engine cached after the edit committed survives a later,
    unrelated rollback.
    """
    from superset.models.core import _ENGINE_CACHE

    path = tmp_path / "db.duckdb"
    database = _saved_duckdb_database(session, path)

    database.extra = _duckdb_database(path, threads=2).extra
    session.commit()
    _query_duckdb(database)
    cached = dict(_ENGINE_CACHE)
    assert cached

    session.rollback()

    assert _ENGINE_CACHE == cached


@pytest.mark.usefixtures("pooled_duckdb")
def test_engine_evicted_again_when_update_rolls_back_after_savepoint(
    session: Session, tmp_path: Path
) -> None:
    """
    Releasing a savepoint is not a commit of the update: the enclosing
    transaction can still roll back, and must still evict the engine built from
    the uncommitted settings.
    """
    path = tmp_path / "db.duckdb"
    database = _saved_duckdb_database(session, path)
    original_extra = database.extra

    database.extra = _duckdb_database(path, threads=2).extra
    session.flush()
    _query_duckdb(database)

    with session.begin_nested():
        pass

    session.rollback()

    assert database.extra == original_extra
    _query_duckdb(database)


@pytest.mark.usefixtures("pooled_duckdb")
def test_engine_not_evicted_by_rollback_after_savepoint_and_commit(
    session: Session, tmp_path: Path
) -> None:
    """
    A savepoint released before the outermost commit does not keep the
    remembered evictions alive: after the commit, an unrelated rollback leaves
    the cached engines alone.
    """
    from superset.models.core import _ENGINE_CACHE

    path = tmp_path / "db.duckdb"
    database = _saved_duckdb_database(session, path)

    database.extra = _duckdb_database(path, threads=2).extra
    session.flush()
    with session.begin_nested():
        pass
    session.commit()
    _query_duckdb(database)
    cached = dict(_ENGINE_CACHE)
    assert cached

    session.rollback()

    assert _ENGINE_CACHE == cached


def test_engine_rollback_eviction_survives_dispose_failure(
    session: Session, tmp_path: Path
) -> None:
    """A failure to dispose an engine never breaks the rollback."""
    from unittest.mock import MagicMock

    from superset.models.core import _ENGINE_CACHE

    database = _saved_duckdb_database(session, tmp_path / "db.duckdb")
    engine = MagicMock(pool=MagicMock(spec=QueuePool))
    engine.dispose.side_effect = RuntimeError("boom")
    _ENGINE_CACHE.clear()
    try:
        database.database_name = "renamed"
        session.flush()
        _ENGINE_CACHE[(database.id, "duckdb://", "")] = engine

        session.rollback()

        engine.dispose.assert_called_once()
        assert _ENGINE_CACHE == {}
    finally:
        _ENGINE_CACHE.clear()


@pytest.mark.usefixtures("duckdb_engine_cache")
def test_has_view_closes_its_connection(tmp_path: Path) -> None:
    """
    With the default ``NullPool`` a connection is only closed once it is
    released. ``has_view`` must release the connection it opens: otherwise the
    DuckDB database stays open with its old configuration, and opening it again
    with edited settings fails until the leaked connection is garbage collected.
    """
    path = tmp_path / "db.duckdb"
    _duckdb_database(path, threads=1).has_view(Table("missing"))

    _query_duckdb(_duckdb_database(path, threads=2))


def test_get_sqla_engine_user_impersonation(mocker: MockerFixture) -> None:
    """
    Test user impersonation in `_get_sqla_engine`.
    """
    from superset.models.core import Database

    user = mocker.MagicMock()
    user.email = "alice.doe@example.org"
    mocker.patch(
        "superset.models.core.security_manager.find_user",
        return_value=user,
    )
    mocker.patch("superset.models.core.get_username", return_value="alice")

    create_engine_mock = mocker.patch(
        "superset.models.core.create_engine",
        return_value=create_engine("sqlite://"),
    )
    listen = mocker.spy(__import__("sqlalchemy").event, "listen")

    database = Database(
        database_name="my_db",
        sqlalchemy_uri="trino://",
        impersonate_user=True,
    )
    database._get_sqla_engine(nullpool=False)

    create_engine_mock.assert_called_with(
        make_url("trino:///"),
        connect_args={"user": "alice", "source": "Apache Superset"},
    )
    listen.assert_any_call(
        create_engine_mock.return_value,
        "handle_error",
        mark_database_engine_error,
    )


def test_add_database_to_signature():
    args = ["param1", "param2"]

    def func_without_db(param1, param2):
        pass

    def func_with_db_start(database, param1, param2):
        pass

    def func_with_db_end(param1, param2, database):
        pass

    database = Database(
        database_name="my_db",
        sqlalchemy_uri="trino://",
        impersonate_user=True,
    )
    args1 = database.add_database_to_signature(func_without_db, args.copy())
    assert args1 == ["param1", "param2"]
    args2 = database.add_database_to_signature(func_with_db_start, args.copy())
    assert args2 == [database, "param1", "param2"]
    args3 = database.add_database_to_signature(func_with_db_end, args.copy())
    assert args3 == ["param1", "param2", database]


@with_feature_flags(IMPERSONATE_WITH_EMAIL_PREFIX=True)
def test_get_sqla_engine_user_impersonation_email(mocker: MockerFixture) -> None:
    """
    Test user impersonation in `_get_sqla_engine` with `username_from_email`.
    """
    from superset.models.core import Database

    user = mocker.MagicMock()
    user.email = "alice.doe@example.org"
    mocker.patch(
        "superset.models.core.security_manager.find_user",
        return_value=user,
    )
    mocker.patch("superset.models.core.get_username", return_value="alice")

    create_engine_mock = mocker.patch(
        "superset.models.core.create_engine",
        return_value=create_engine("sqlite://"),
    )
    listen = mocker.spy(__import__("sqlalchemy").event, "listen")

    database = Database(
        database_name="my_db",
        sqlalchemy_uri="trino://",
        impersonate_user=True,
    )
    database._get_sqla_engine(nullpool=False)

    create_engine_mock.assert_called_with(
        make_url("trino:///"),
        connect_args={"user": "alice.doe", "source": "Apache Superset"},
    )
    listen.assert_any_call(
        create_engine_mock.return_value,
        "handle_error",
        mark_database_engine_error,
    )


@with_feature_flags(IMPERSONATE_WITH_EMAIL_PREFIX=True)
def test_get_impersonation_username_uses_email_prefix(mocker: MockerFixture) -> None:
    """
    Test that the impersonated username is the local part of the user's email.

    The login and the email prefix commonly differ, so the lookup result is
    used rather than the login it was resolved from.
    """
    user = mocker.MagicMock()
    user.email = "alice.doe@example.org"
    mocker.patch(
        "superset.models.core.find_user_for_impersonation",
        return_value=user,
    )
    mocker.patch("superset.models.core.get_username", return_value="alice")

    database = Database(
        database_name="my_db",
        sqlalchemy_uri="trino://",
        impersonate_user=True,
    )

    assert database.get_impersonation_username() == "alice.doe"
    assert database.get_impersonation_email() == "alice.doe@example.org"


@with_feature_flags(IMPERSONATE_WITH_EMAIL_PREFIX=True)
def test_get_impersonation_username_without_email(mocker: MockerFixture) -> None:
    """
    Test that a user with no email on record falls back to the login.

    This matches how the connection would be made with the flag off, rather
    than impersonating nobody.
    """
    user = mocker.MagicMock()
    user.email = None
    mocker.patch(
        "superset.models.core.find_user_for_impersonation",
        return_value=user,
    )
    mocker.patch("superset.models.core.get_username", return_value="alice")

    database = Database(
        database_name="my_db",
        sqlalchemy_uri="trino://",
        impersonate_user=True,
    )

    assert database.get_impersonation_username() == "alice"
    assert database.get_impersonation_email() is None


def test_get_impersonation_username_without_flag(mocker: MockerFixture) -> None:
    """
    Test that the login is used verbatim when the flag is off.

    No lookup should happen at all: it would be a metadata-DB read on the query
    path whose result is then discarded.
    """
    find_user = mocker.patch("superset.models.core.find_user_for_impersonation")
    mocker.patch("superset.models.core.get_username", return_value="alice")

    database = Database(
        database_name="my_db",
        sqlalchemy_uri="trino://",
        impersonate_user=True,
    )

    assert database.get_impersonation_username() == "alice"
    find_user.assert_not_called()


def test_get_sqla_engine_registers_prequery_event_listener(
    app_context: None,
    mocker: MockerFixture,
) -> None:
    """
    Test that get_sqla_engine registers a connect event listener for prequeries.

    Engines returned by get_sqla_engine must automatically execute prequeries
    (e.g. SET search_path) on every new connection, so that callers don't need
    to remember to call get_prequeries() themselves.
    """

    mock_engine = mocker.MagicMock()
    mocker.patch.object(Database, "_get_sqla_engine", return_value=mock_engine)
    db_engine_spec = mocker.patch.object(Database, "db_engine_spec")
    db_engine_spec.get_prequeries.return_value = ['SET search_path = "my_schema"']
    event_listen = mocker.patch("superset.models.core.sqla.event.listen")
    mocker.patch("superset.models.core.sqla.event.remove")

    database = Database(database_name="my_db", sqlalchemy_uri="postgresql://")
    with database.get_sqla_engine(catalog="my_catalog", schema="my_schema"):
        pass

    db_engine_spec.get_prequeries.assert_called_once_with(
        database=database,
        catalog="my_catalog",
        schema="my_schema",
    )
    event_listen.assert_called_once_with(mock_engine, "connect", mocker.ANY)

    # Call the captured closure directly to verify cursor create → execute → close.
    captured_fn = event_listen.call_args[0][2]
    mock_dbapi_conn = mocker.MagicMock()
    mock_cursor = mocker.MagicMock()
    mock_dbapi_conn.cursor.return_value = mock_cursor
    captured_fn(mock_dbapi_conn, None)
    mock_cursor.execute.assert_called_once_with('SET search_path = "my_schema"')
    mock_cursor.close.assert_called_once()


def test_get_sqla_engine_prequery_cursor_closed_on_exception(
    app_context: None,
    mocker: MockerFixture,
) -> None:
    """
    Test that the cursor is always closed even when a prequery raises.
    """
    mock_engine = mocker.MagicMock()
    mocker.patch.object(Database, "_get_sqla_engine", return_value=mock_engine)
    db_engine_spec = mocker.patch.object(Database, "db_engine_spec")
    db_engine_spec.get_prequeries.return_value = ['SET search_path = "bad_schema"']
    event_listen = mocker.patch("superset.models.core.sqla.event.listen")
    mocker.patch("superset.models.core.sqla.event.remove")

    database = Database(database_name="my_db", sqlalchemy_uri="postgresql://")
    with database.get_sqla_engine(catalog=None, schema="bad_schema"):
        pass

    captured_fn = event_listen.call_args[0][2]
    mock_dbapi_conn = mocker.MagicMock()
    mock_cursor = mocker.MagicMock()
    mock_cursor.execute.side_effect = Exception("invalid schema")
    mock_dbapi_conn.cursor.return_value = mock_cursor

    with pytest.raises(Exception, match="invalid schema"):
        captured_fn(mock_dbapi_conn, None)

    mock_cursor.close.assert_called_once()


def test_get_sqla_engine_no_prequeries_no_event_listener(
    app_context: None,
    mocker: MockerFixture,
) -> None:
    """
    Test that get_sqla_engine does not register an event listener when there
    are no prequeries.
    """
    mock_engine = mocker.MagicMock()
    mocker.patch.object(Database, "_get_sqla_engine", return_value=mock_engine)
    db_engine_spec = mocker.patch.object(Database, "db_engine_spec")
    db_engine_spec.get_prequeries.return_value = []
    event_listen = mocker.patch("superset.models.core.sqla.event.listen")

    database = Database(database_name="my_db", sqlalchemy_uri="postgresql://")
    with database.get_sqla_engine(catalog=None, schema=None):
        pass

    event_listen.assert_not_called()


def test_get_raw_connection_executes_prequeries_exactly_once(
    app_context: None,
    mocker: MockerFixture,
) -> None:
    """
    Test that get_raw_connection() runs prequeries exactly once through the
    connect event listener registered by get_sqla_engine().

    Previously get_raw_connection() had its own manual prequery loop AND
    called get_sqla_engine() (which registers the listener), so prequeries
    ran twice.  After removing the manual loop the listener is the sole
    execution point — this test proves exactly-once semantics.
    """
    mock_engine = mocker.MagicMock()
    mocker.patch.object(Database, "_get_sqla_engine", return_value=mock_engine)
    db_engine_spec = mocker.patch.object(Database, "db_engine_spec")
    prequery = 'SET search_path = "my_schema"'
    db_engine_spec.get_prequeries.return_value = [prequery]

    # Capture the closure registered via sqla.event.listen.
    captured_listeners: list[Callable[..., None]] = []
    original_listen = mocker.patch("superset.models.core.sqla.event.listen")
    original_listen.side_effect = lambda engine, event, fn: captured_listeners.append(
        fn
    )
    mocker.patch("superset.models.core.sqla.event.remove")

    # Simulate SQLAlchemy firing the "connect" event when raw_connection() is called.
    mock_dbapi_conn = mocker.MagicMock()
    mock_cursor = mocker.MagicMock()
    mock_dbapi_conn.cursor.return_value = mock_cursor

    def raw_connection_side_effect() -> Any:
        for listener in captured_listeners:
            listener(mock_dbapi_conn, None)
        return mock_dbapi_conn

    mock_engine.raw_connection.side_effect = raw_connection_side_effect

    database = Database(database_name="my_db", sqlalchemy_uri="postgresql://")
    with database.get_raw_connection(schema="my_schema"):
        pass

    # Exactly one prequery, exactly once — not twice, not zero.
    mock_cursor.execute.assert_called_once_with(prequery)
    mock_cursor.close.assert_called_once()


def test_prequery_engine_bypasses_shared_cache(
    app_context: None,
    mocker: MockerFixture,
) -> None:
    """
    Regression for the ``deque mutated during iteration`` race.

    ``get_sqla_engine`` attaches (and later removes) a per-call ``connect``
    listener when prequeries exist. SQLAlchemy stores listeners in an
    unlocked deque, so mutating a *shared* engine's listeners races with
    concurrent connection checkouts iterating the same deque. The engine
    used for prequery calls must therefore be private: never served from,
    nor stored in, ``_ENGINE_CACHE``.
    """
    from superset.db_engine_specs.sqlite import SqliteEngineSpec
    from superset.models.core import _ENGINE_CACHE

    _ENGINE_CACHE.clear()
    mocker.patch(
        "superset.models.core.security_manager.find_user",
        return_value=None,
    )

    database = Database(database_name="my_db", sqlalchemy_uri="sqlite://")
    database.id = 1  # saved instance: normally eligible for the cache

    # Control: without prequeries the engine is shared via the cache.
    with database.get_sqla_engine() as engine_a:
        with database.get_sqla_engine() as engine_b:
            assert engine_a is engine_b
    assert len(_ENGINE_CACHE) == 1
    cached_engine = next(iter(_ENGINE_CACHE.values()))

    # With prequeries: a private engine per call, and the cache untouched.
    mocker.patch.object(
        SqliteEngineSpec,
        "get_prequeries",
        return_value=["SELECT 1"],
    )
    with database.get_sqla_engine() as engine_c:
        with database.get_sqla_engine() as engine_d:
            assert engine_c is not cached_engine
            assert engine_d is not cached_engine
            assert engine_c is not engine_d
    assert list(_ENGINE_CACHE.values()) == [cached_engine]


def test_prequeries_execute_on_real_connections(
    app_context: None,
    mocker: MockerFixture,
    tmp_path: Any,
) -> None:
    """
    Behavioural guard: prequeries still run on every new DBAPI connection
    even though the prequery path uses a private, uncached engine. Uses a
    file-backed SQLite database and a table-creating prequery so the effect
    is observable from a later query on the same connection.
    """
    from superset.db_engine_specs.sqlite import SqliteEngineSpec
    from superset.models.core import _ENGINE_CACHE

    _ENGINE_CACHE.clear()
    mocker.patch(
        "superset.models.core.security_manager.find_user",
        return_value=None,
    )
    mocker.patch("superset.models.core.get_username", return_value=None)
    mocker.patch.object(
        SqliteEngineSpec,
        "get_prequeries",
        return_value=["CREATE TABLE IF NOT EXISTS prequery_marker (x INTEGER)"],
    )

    database = Database(
        database_name="my_db",
        sqlalchemy_uri=f"sqlite:///{tmp_path / 'prequery.db'}",
    )
    database.id = 1

    with database.get_raw_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT name FROM sqlite_master WHERE name = 'prequery_marker'")
        assert cursor.fetchone() is not None, (
            "prequery did not run on the new connection"
        )
    assert _ENGINE_CACHE == {}


def test_concurrent_prequery_connections_do_not_race(
    app: Any,
    app_context: None,
    mocker: MockerFixture,
    tmp_path: Any,
) -> None:
    """
    Stress regression for the listener race: with a shared cached engine,
    concurrent ``get_raw_connection`` calls with prequeries mutated the
    engine's connect-listener deque (listen on enter, remove on exit) while
    other threads' connection checkouts iterated it, intermittently raising
    ``RuntimeError: deque mutated during iteration``. With a private engine
    per prequery call there is no shared mutation left to race.
    """
    import threading

    from superset.db_engine_specs.sqlite import SqliteEngineSpec
    from superset.models.core import _ENGINE_CACHE

    _ENGINE_CACHE.clear()
    mocker.patch(
        "superset.models.core.security_manager.find_user",
        return_value=None,
    )
    mocker.patch("superset.models.core.get_username", return_value=None)
    mocker.patch.object(
        SqliteEngineSpec,
        "get_prequeries",
        return_value=["SELECT 1"],
    )

    database = Database(
        database_name="my_db",
        sqlalchemy_uri=f"sqlite:///{tmp_path / 'race.db'}",
    )
    database.id = 1

    errors: list[Exception] = []

    def worker() -> None:
        try:
            with app.app_context():
                for _ in range(50):
                    with database.get_raw_connection() as conn:
                        conn.cursor().execute("SELECT 1")
        except Exception as ex:  # pylint: disable=broad-except
            errors.append(ex)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert not errors, f"concurrent prequery connections raised: {errors!r}"


def test_is_oauth2_enabled() -> None:
    """
    Test the `is_oauth2_enabled` method.
    """
    database = Database(
        database_name="db",
        sqlalchemy_uri="postgresql://user:password@host:5432/examples",
    )

    assert not database.is_oauth2_enabled()

    database.encrypted_extra = json.dumps(oauth2_client_info)
    assert database.is_oauth2_enabled()


def test_get_oauth2_config(app_context: None) -> None:
    """
    Test the `get_oauth2_config` method.
    """
    database = Database(
        database_name="db",
        sqlalchemy_uri="postgresql://user:password@host:5432/examples",
    )

    assert database.get_oauth2_config() is None

    database.encrypted_extra = json.dumps(oauth2_client_info)
    assert database.get_oauth2_config() == {
        "id": "my_client_id",
        "secret": "my_client_secret",
        "authorization_request_uri": "https://abcd1234.snowflakecomputing.com/oauth/authorize",
        "token_request_uri": "https://abcd1234.snowflakecomputing.com/oauth/token-request",
        "scope": "refresh_token session:role:USERADMIN",
        "redirect_uri": "http://example.com/api/v1/database/oauth2/",
        "request_content_type": "data",  # Default value from BaseEngineSpec
    }


@pytest.mark.parametrize(
    "explicit",
    [
        {},
        {"authorization_request_uri": "", "token_request_uri": ""},
        {"authorization_request_uri": "https://idp.example/authorize"},
        {"token_request_uri": "https://idp.example/token"},
    ],
)
def test_get_oauth2_config_databricks_derives_missing_endpoints(
    app_context: None, explicit: dict[str, str]
) -> None:
    """
    Databricks OAuth2 endpoints omitted from ``oauth2_client_info`` are derived
    from the workspace host instead of failing validation (which disabled
    OAuth2 for the database); explicit values win.
    """
    database = Database(
        database_name="db",
        sqlalchemy_uri=(
            "databricks://token:@dbc-1234.cloud.databricks.com:443"
            "?http_path=/sql/1.0/warehouses/abc"
        ),
        encrypted_extra=json.dumps(
            {
                "oauth2_client_info": {
                    "id": "my_client_id",
                    "secret": "my_client_secret",
                    "scope": "sql offline_access",
                    **explicit,
                }
            }
        ),
    )

    config = database.get_oauth2_config()

    assert database.is_oauth2_enabled()
    assert config is not None
    assert config["authorization_request_uri"] == (
        explicit.get("authorization_request_uri")
        or "https://dbc-1234.cloud.databricks.com/oidc/v1/authorize"
    )
    assert config["token_request_uri"] == (
        explicit.get("token_request_uri")
        or "https://dbc-1234.cloud.databricks.com/oidc/v1/token"
    )


def test_get_oauth2_config_databricks_without_host_raises(app_context: None) -> None:
    """
    Without a host there is nothing to derive from: a clear error, not a
    silently disabled OAuth2.
    """
    database = Database(
        database_name="db",
        sqlalchemy_uri="databricks://token:@/?http_path=/sql/1.0/warehouses/abc",
        encrypted_extra=json.dumps(
            {"oauth2_client_info": {"id": "a", "secret": "b", "scope": "sql"}}
        ),
    )

    with pytest.raises(OAuth2Error):
        database.get_oauth2_config()


def test_get_oauth2_config_databricks_malformed_client_info(
    app_context: None,
) -> None:
    """
    A malformed ``oauth2_client_info`` is rejected by the schema, not by the
    endpoint resolver failing on it.
    """
    database = Database(
        database_name="db",
        sqlalchemy_uri=(
            "databricks://token:@dbc-1234.cloud.databricks.com:443"
            "?http_path=/sql/1.0/warehouses/abc"
        ),
        encrypted_extra=json.dumps({"oauth2_client_info": "not-a-dict"}),
    )

    with pytest.raises(ValidationError):
        database.get_oauth2_config()


def test_get_oauth2_config_token_request_type_from_db_engine_specs(
    mocker: MockerFixture, app_context: None
) -> None:
    """
    Test that DB Engine Spec overrides for ``oauth2_token_request_type`` are respected.
    """
    database = Database(
        database_name="db",
        sqlalchemy_uri="postgresql://user:password@host:5432/examples",
    )
    mocker.patch.object(
        database.db_engine_spec,
        "oauth2_token_request_type",
        "json",
    )

    database.encrypted_extra = json.dumps(oauth2_client_info)
    assert database.get_oauth2_config() == {
        "id": "my_client_id",
        "secret": "my_client_secret",
        "authorization_request_uri": "https://abcd1234.snowflakecomputing.com/oauth/authorize",
        "token_request_uri": "https://abcd1234.snowflakecomputing.com/oauth/token-request",
        "scope": "refresh_token session:role:USERADMIN",
        "redirect_uri": "http://example.com/api/v1/database/oauth2/",
        "request_content_type": "json",
    }


def test_get_oauth2_config_custom_token_request_type_extra(app_context: None) -> None:
    """
    Test passing a custom ``token_request_type`` via ``encrypted_extra``
    takes precedence.
    """
    database = Database(
        database_name="db",
        sqlalchemy_uri="postgresql://user:password@host:5432/examples",
    )
    custom_oauth2_client_info = {
        "oauth2_client_info": {
            **oauth2_client_info["oauth2_client_info"],
            "request_content_type": "json",
        }
    }

    database.encrypted_extra = json.dumps(custom_oauth2_client_info)
    assert database.get_oauth2_config() == {
        "id": "my_client_id",
        "secret": "my_client_secret",
        "authorization_request_uri": "https://abcd1234.snowflakecomputing.com/oauth/authorize",
        "token_request_uri": "https://abcd1234.snowflakecomputing.com/oauth/token-request",
        "scope": "refresh_token session:role:USERADMIN",
        "redirect_uri": "http://example.com/api/v1/database/oauth2/",
        "request_content_type": "json",
    }


def test_get_oauth2_config_redirect_uri_from_config(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """
    Test that ``DATABASE_OAUTH2_REDIRECT_URI`` config takes precedence over
    url_for default.
    """
    custom_redirect_uri = "https://custom.example.com/oauth/callback"
    mocker.patch.dict(
        "superset.utils.oauth2.app.config",
        {"DATABASE_OAUTH2_REDIRECT_URI": custom_redirect_uri},
    )
    database = Database(
        database_name="db",
        sqlalchemy_uri="postgresql://user:password@host:5432/examples",
    )
    database.encrypted_extra = json.dumps(oauth2_client_info)

    config = database.get_oauth2_config()

    assert config is not None
    assert config["redirect_uri"] == custom_redirect_uri


def test_get_oauth2_config_malformed_encrypted_extra(app_context: None) -> None:
    """
    Test that malformed JSON in ``encrypted_extra`` raises a Superset exception
    instead of leaking the raw ``JSONDecodeError``.
    """
    database = Database(
        database_name="db",
        sqlalchemy_uri="postgresql://user:password@host:5432/examples",
    )
    database.encrypted_extra = "{not valid json"

    with pytest.raises(SupersetGenericDBErrorException):
        database.get_oauth2_config()


def test_raw_connection_oauth_engine(mocker: MockerFixture) -> None:
    """
    Test that we can start OAuth2 from `raw_connection()` errors.

    With OAuth2, some databases will raise an exception when the engine is first created
    (eg, BigQuery). Others, like, Snowflake, when the connection is created. And
    finally, GSheets will raise an exception when the query is executed.

    This tests verifies that when calling `raw_connection()` the OAuth2 flow is
    triggered when the engine is created.
    """
    g = mocker.patch("superset.db_engine_specs.base.g")
    g.user = mocker.MagicMock()
    g.user.id = 42

    database = Database(
        id=1,
        database_name="my_db",
        sqlalchemy_uri="sqlite://",
        encrypted_extra=json.dumps(oauth2_client_info),
    )
    database.db_engine_spec.oauth2_exception = OAuth2Error
    _get_sqla_engine = mocker.patch.object(database, "_get_sqla_engine")
    _get_sqla_engine.side_effect = OAuth2Error("OAuth2 required")

    with pytest.raises(OAuth2RedirectError) as excinfo:
        with database.get_raw_connection() as conn:
            conn.cursor()
    assert str(excinfo.value) == "You don't have permission to access the data."


def test_raw_connection_oauth_connection(mocker: MockerFixture) -> None:
    """
    Test that we can start OAuth2 from `raw_connection()` errors.

    With OAuth2, some databases will raise an exception when the engine is first created
    (eg, BigQuery). Others, like, Snowflake, when the connection is created. And
    finally, GSheets will raise an exception when the query is executed.

    This tests verifies that when calling `raw_connection()` the OAuth2 flow is
    triggered when the connection is created.
    """
    g = mocker.patch("superset.db_engine_specs.base.g")
    g.user = mocker.MagicMock()
    g.user.id = 42

    database = Database(
        id=1,
        database_name="my_db",
        sqlalchemy_uri="sqlite://",
        encrypted_extra=json.dumps(oauth2_client_info),
    )
    database.db_engine_spec.oauth2_exception = OAuth2Error
    get_sqla_engine = mocker.patch.object(database, "get_sqla_engine")
    get_sqla_engine().__enter__().raw_connection.side_effect = OAuth2Error(
        "OAuth2 required"
    )

    with pytest.raises(OAuth2RedirectError) as excinfo:
        with database.get_raw_connection() as conn:
            conn.cursor()
    assert str(excinfo.value) == "You don't have permission to access the data."


def test_raw_connection_oauth_execute(mocker: MockerFixture) -> None:
    """
    Test that we can start OAuth2 from `raw_connection()` errors.

    With OAuth2, some databases will raise an exception when the engine is first created
    (eg, BigQuery). Others, like, Snowflake, when the connection is created. And
    finally, GSheets will raise an exception when the query is executed.

    This tests verifies that when calling `raw_connection()` the OAuth2 flow is
    triggered when the connection is created.
    """
    g = mocker.patch("superset.db_engine_specs.base.g")
    g.user = mocker.MagicMock()
    g.user.id = 42

    database = Database(
        id=1,
        database_name="my_db",
        sqlalchemy_uri="sqlite://",
        encrypted_extra=json.dumps(oauth2_client_info),
    )
    database.db_engine_spec.oauth2_exception = OAuth2Error
    get_sqla_engine = mocker.patch.object(database, "get_sqla_engine")
    get_sqla_engine().__enter__().raw_connection().cursor().execute.side_effect = (
        OAuth2Error("OAuth2 required")
    )

    with pytest.raises(OAuth2RedirectError) as excinfo:  # noqa: PT012
        with database.get_raw_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT 1")
    assert str(excinfo.value) == "You don't have permission to access the data."


def test_get_schema_access_for_file_upload() -> None:
    """
    Test the `get_schema_access_for_file_upload` method.
    """
    # Skip if gsheets dialect is not available (Shillelagh not installed in Docker)
    try:
        from sqlalchemy import create_engine

        create_engine("gsheets://")
    except Exception:
        pytest.skip("gsheets:// dialect not available (Shillelagh not installed)")

    database = Database(
        database_name="first-database",
        sqlalchemy_uri="gsheets://",
        extra=json.dumps(
            {
                "metadata_params": {},
                "engine_params": {},
                "metadata_cache_timeout": {},
                "schemas_allowed_for_file_upload": '["public"]',
            }
        ),
    )

    assert database.get_schema_access_for_file_upload() == {"public"}


def test_engine_context_manager(mocker: MockerFixture, app_context: None) -> None:
    """
    Test the engine context manager.
    """
    from unittest.mock import MagicMock

    engine_context_manager = MagicMock()
    mocker.patch.dict(
        current_app.config,
        {"ENGINE_CONTEXT_MANAGER": engine_context_manager},
    )
    _get_sqla_engine = mocker.patch.object(Database, "_get_sqla_engine")

    database = Database(database_name="my_db", sqlalchemy_uri="trino://")
    with database.get_sqla_engine("catalog", "schema"):
        pass

    engine_context_manager.assert_called_once_with(database, "catalog", "schema")
    engine_context_manager().__enter__.assert_called_once()
    engine_context_manager().__exit__.assert_called_once_with(None, None, None)
    _get_sqla_engine.assert_called_once_with(
        catalog="catalog",
        schema="schema",
        nullpool=True,
        source=None,
        sqlalchemy_uri="trino://",
        cacheable=True,
    )


def test_engine_oauth2(mocker: MockerFixture) -> None:
    """
    Test that we handle OAuth2 when `create_engine` fails.
    """
    database = Database(database_name="my_db", sqlalchemy_uri="trino://")
    mocker.patch.object(database, "_get_sqla_engine", side_effect=Exception)
    mocker.patch.object(database, "is_oauth2_enabled", return_value=True)
    mocker.patch.object(database.db_engine_spec, "needs_oauth2", return_value=True)
    start_oauth2_dance = mocker.patch.object(
        database.db_engine_spec,
        "start_oauth2_dance",
        side_effect=OAuth2Error("OAuth2 required"),
    )

    with pytest.raises(OAuth2Error):
        with database.get_sqla_engine("catalog", "schema"):
            pass

    start_oauth2_dance.assert_called_with(database)


def test_purge_oauth2_tokens(session: Session) -> None:
    """
    Test the `purge_oauth2_tokens` method.
    """
    from flask_appbuilder.security.sqla.models import Role, User  # noqa: F401

    from superset.models.core import Database, DatabaseUserOAuth2Tokens

    Database.metadata.create_all(session.get_bind())  # pylint: disable=no-member

    user = User(
        first_name="Alice",
        last_name="Doe",
        email="adoe@example.org",
        username="adoe",
    )
    session.add(user)
    session.flush()

    database1 = Database(database_name="my_oauth2_db", sqlalchemy_uri="sqlite://")
    database2 = Database(database_name="my_other_oauth2_db", sqlalchemy_uri="sqlite://")
    session.add_all([database1, database2])
    session.flush()

    tokens = [
        DatabaseUserOAuth2Tokens(
            user_id=user.id,
            database_id=database1.id,
            access_token="my_access_token",  # noqa: S106
            access_token_expiration=datetime(2023, 1, 1),
            refresh_token="my_refresh_token",  # noqa: S106
        ),
        DatabaseUserOAuth2Tokens(
            user_id=user.id,
            database_id=database2.id,
            access_token="my_other_access_token",  # noqa: S106
            access_token_expiration=datetime(2024, 1, 1),
            refresh_token="my_other_refresh_token",  # noqa: S106
        ),
    ]
    session.add_all(tokens)
    session.flush()

    assert len(session.query(DatabaseUserOAuth2Tokens).all()) == 2

    token = (
        session.query(DatabaseUserOAuth2Tokens)
        .filter_by(database_id=database1.id)
        .one()
    )
    assert token.user_id == user.id
    assert token.database_id == database1.id
    assert token.access_token == "my_access_token"  # noqa: S105
    assert token.access_token_expiration == datetime(2023, 1, 1)
    assert token.refresh_token == "my_refresh_token"  # noqa: S105

    database1.purge_oauth2_tokens()

    # confirm token was deleted
    token = (
        session.query(DatabaseUserOAuth2Tokens)
        .filter_by(database_id=database1.id)
        .one_or_none()
    )
    assert token is None

    # make sure other DB tokens weren't deleted
    token = (
        session.query(DatabaseUserOAuth2Tokens)
        .filter_by(database_id=database2.id)
        .one()
    )
    assert token is not None

    # make sure database was not deleted... just in case
    database = session.query(Database).filter_by(id=database1.id).one()
    assert database.name == "my_oauth2_db"


def test_purge_oauth2_tokens_scoped_by_database_id(session: Session) -> None:
    """
    Ensure `purge_oauth2_tokens` filters by ``database_id``, not by the
    token-table primary key.

    The existing ``test_purge_oauth2_tokens`` case inserts a single token per
    database in an empty schema, so token PKs and database PKs align 1:1 by
    coincidence. This regression test inserts several tokens on ``database1``
    first so token PKs advance past 1, then creates ``database2`` and purges
    it. All of ``database1``'s tokens must remain untouched.
    """
    from flask_appbuilder.security.sqla.models import Role, User  # noqa: F401

    from superset.models.core import Database, DatabaseUserOAuth2Tokens

    Database.metadata.create_all(session.get_bind())  # pylint: disable=no-member

    user = User(
        first_name="Alice",
        last_name="Doe",
        email="adoe2@example.org",
        username="adoe2",
    )
    session.add(user)
    session.flush()

    database1 = Database(database_name="db1_pk_drift", sqlalchemy_uri="sqlite://")
    session.add(database1)
    session.flush()

    # Insert several tokens on database1, one per distinct user, so token PKs
    # advance past 1 and drift away from any single database PK. Each token
    # is for a different user to respect the unique (user_id, database_id)
    # constraint -- PK drift is what this test needs, not repeat users.
    for i in range(5):
        drift_user = User(
            first_name="Drift",
            last_name=str(i),
            email=f"drift{i}@example.org",
            username=f"drift{i}",
        )
        session.add(drift_user)
        session.flush()
        session.add(
            DatabaseUserOAuth2Tokens(
                user_id=drift_user.id,
                database_id=database1.id,
                access_token=f"db1_access_{i}",  # noqa: S106
                access_token_expiration=datetime(2023, 1, 1),
                refresh_token=f"db1_refresh_{i}",  # noqa: S106
            )
        )
    session.flush()

    database2 = Database(database_name="db2_pk_drift", sqlalchemy_uri="sqlite://")
    session.add(database2)
    session.flush()

    assert (
        session.query(DatabaseUserOAuth2Tokens)
        .filter_by(database_id=database1.id)
        .count()
        == 5
    )
    assert (
        session.query(DatabaseUserOAuth2Tokens)
        .filter_by(database_id=database2.id)
        .count()
        == 0
    )

    # Purging database2 must not touch database1's tokens, even though one
    # of database1's token PKs will collide with database2's PK.
    database2.purge_oauth2_tokens()

    assert (
        session.query(DatabaseUserOAuth2Tokens)
        .filter_by(database_id=database1.id)
        .count()
        == 5
    )
    assert (
        session.query(DatabaseUserOAuth2Tokens)
        .filter_by(database_id=database2.id)
        .count()
        == 0
    )

    # Purging database1 must delete all of its tokens. Filtering by the
    # token PK instead of `database_id` would delete at most one row here.
    database1.purge_oauth2_tokens()

    assert (
        session.query(DatabaseUserOAuth2Tokens)
        .filter_by(database_id=database1.id)
        .count()
        == 0
    )


def test_oauth2_tokens_unique_per_user_and_database(session: Session) -> None:
    """
    ``database_user_oauth2_tokens`` allows at most one row per
    (user_id, database_id) pair. `OAuth2StoreTokenCommand` always
    deletes any existing token before storing a new one, so a second row for
    the same pair can only appear via a lost race between two concurrent
    callbacks -- the DB-level constraint is what makes that impossible rather
    than merely unlikely.
    """
    from flask_appbuilder.security.sqla.models import Role, User  # noqa: F401
    from sqlalchemy.exc import IntegrityError

    from superset.models.core import Database, DatabaseUserOAuth2Tokens

    Database.metadata.create_all(session.get_bind())  # pylint: disable=no-member

    user = User(
        first_name="Alice",
        last_name="Doe",
        email="adoe3@example.org",
        username="adoe3",
    )
    session.add(user)
    session.flush()

    database = Database(database_name="my_unique_oauth2_db", sqlalchemy_uri="sqlite://")
    session.add(database)
    session.flush()

    session.add(
        DatabaseUserOAuth2Tokens(
            user_id=user.id,
            database_id=database.id,
            access_token="first_access_token",  # noqa: S106
            access_token_expiration=datetime(2023, 1, 1),
            refresh_token="first_refresh_token",  # noqa: S106
        )
    )
    session.flush()

    session.add(
        DatabaseUserOAuth2Tokens(
            user_id=user.id,
            database_id=database.id,
            access_token="second_access_token",  # noqa: S106
            access_token_expiration=datetime(2023, 1, 1),
            refresh_token="second_refresh_token",  # noqa: S106
        )
    )
    with pytest.raises(IntegrityError):
        session.flush()


def test_compile_sqla_query_no_optimization(query: Select) -> None:
    """
    Test the `compile_sqla_query` method.
    """
    from superset.models.core import Database

    database = Database(
        database_name="db",
        sqlalchemy_uri="sqlite://",
    )

    space = " "
    #
    assert (
        database.compile_sqla_query(query, is_virtual=True)
        == f"""SELECT anon_1.a, anon_1.b{space}
FROM (SELECT some_table.a AS a, some_table.b AS b, some_table.c AS c{space}
FROM some_table) AS anon_1{space}
WHERE anon_1.a > 1 AND anon_1.b = 2"""  # noqa: S608
    )


@with_feature_flags(OPTIMIZE_SQL=True)
def test_compile_sqla_query(query: Select) -> None:
    """
    Test the `compile_sqla_query` method.
    """
    from superset.models.core import Database

    database = Database(
        database_name="db",
        sqlalchemy_uri="sqlite://",
    )

    assert (
        database.compile_sqla_query(query, is_virtual=True)
        == """SELECT
  anon_1.a,
  anon_1.b
FROM (
  SELECT
    some_table.a AS a,
    some_table.b AS b,
    some_table.c AS c
  FROM some_table
  WHERE
    some_table.a > 1 AND some_table.b = 2
) AS anon_1
WHERE
  TRUE AND TRUE"""
    )


def test_get_all_table_names_in_schema(mocker: MockerFixture) -> None:
    """
    Test the `get_all_table_names_in_schema` method.
    """
    database = Database(
        database_name="db",
        sqlalchemy_uri="postgresql://user:password@host:5432/examples",
    )

    mocker.patch.object(database, "get_inspector")
    get_table_names = mocker.patch(
        "superset.db_engine_specs.postgres.PostgresEngineSpec.get_table_names"
    )
    get_table_names.return_value = {"first_table", "second_table", "third_table"}

    tables_list = database.get_all_table_names_in_schema(
        catalog="examples",
        schema="public",
    )
    assert sorted(tables_list) == sorted(
        {
            ("first_table", "public", "examples"),
            ("second_table", "public", "examples"),
            ("third_table", "public", "examples"),
        }
    )


def test_get_all_view_names_in_schema(mocker: MockerFixture) -> None:
    """
    Test the `get_all_view_names_in_schema` method.
    """
    database = Database(
        database_name="db",
        sqlalchemy_uri="postgresql://user:password@host:5432/examples",
    )

    mocker.patch.object(database, "get_inspector")
    get_view_names = mocker.patch(
        "superset.db_engine_specs.base.BaseEngineSpec.get_view_names"
    )
    get_view_names.return_value = {"first_view", "second_view", "third_view"}

    views_list = database.get_all_view_names_in_schema(
        catalog="examples",
        schema="public",
    )
    assert sorted(views_list) == sorted(
        {
            ("first_view", "public", "examples"),
            ("second_view", "public", "examples"),
            ("third_view", "public", "examples"),
        }
    )


@pytest.mark.parametrize(
    "sql, limit, force, method, expected",
    [
        (
            "SELECT * FROM table",
            100,
            False,
            LimitMethod.FORCE_LIMIT,
            "SELECT\n  *\nFROM table\nLIMIT 100",
        ),
        (
            "SELECT * FROM table LIMIT 100",
            10,
            False,
            LimitMethod.FORCE_LIMIT,
            "SELECT\n  *\nFROM table\nLIMIT 10",
        ),
        (
            "SELECT * FROM table LIMIT 10",
            100,
            False,
            LimitMethod.FORCE_LIMIT,
            "SELECT\n  *\nFROM table\nLIMIT 10",
        ),
        (
            "SELECT * FROM table LIMIT 10",
            100,
            True,
            LimitMethod.FORCE_LIMIT,
            "SELECT\n  *\nFROM table\nLIMIT 100",
        ),
        (
            "SELECT * FROM a  \t \n   ; \t  \n  ",
            1000,
            False,
            LimitMethod.FORCE_LIMIT,
            "SELECT\n  *\nFROM a\nLIMIT 1000",
        ),
        (
            "SELECT 'LIMIT 777'",
            1000,
            False,
            LimitMethod.FORCE_LIMIT,
            "SELECT\n  'LIMIT 777'\nLIMIT 1000",
        ),
        (
            "SELECT * FROM table",
            1000,
            False,
            LimitMethod.FETCH_MANY,
            "SELECT\n  *\nFROM table",
        ),
        (
            "SELECT * FROM (SELECT * FROM a LIMIT 10) LIMIT 9999",
            1000,
            False,
            LimitMethod.FORCE_LIMIT,
            """SELECT
  *
FROM (
  SELECT
    *
  FROM a
  LIMIT 10
)
LIMIT 1000""",
        ),
        (
            """
SELECT
    'LIMIT 777' AS a
  , b
FROM
    table
LIMIT 99990""",
            1000,
            None,
            LimitMethod.FORCE_LIMIT,
            "SELECT\n  'LIMIT 777' AS a,\n  b\nFROM table\nLIMIT 1000",
        ),
        (
            """
SELECT
    'LIMIT 777' AS a
  , b
FROM
table
LIMIT         99990            ;""",
            1000,
            None,
            LimitMethod.FORCE_LIMIT,
            "SELECT\n  'LIMIT 777' AS a,\n  b\nFROM table\nLIMIT 1000",
        ),
        (
            """
SELECT
    'LIMIT 777' AS a
  , b
FROM
table
LIMIT 99990, 999999""",
            1000,
            None,
            LimitMethod.FORCE_LIMIT,
            "SELECT\n  'LIMIT 777' AS a,\n  b\nFROM table\nLIMIT 1000\nOFFSET 99990",
        ),
        (
            """
SELECT
    'LIMIT 777' AS a
  , b
FROM
table
LIMIT 99990
OFFSET 999999""",
            1000,
            None,
            LimitMethod.FORCE_LIMIT,
            "SELECT\n  'LIMIT 777' AS a,\n  b\nFROM table\nLIMIT 1000\nOFFSET 999999",
        ),
    ],
)
def test_apply_limit_to_sql(
    sql: str,
    limit: int,
    force: bool,
    method: LimitMethod,
    expected: str,
    mocker: MockerFixture,
) -> None:
    """
    Test the `apply_limit_to_sql` method.
    """
    db = Database(database_name="test_database", sqlalchemy_uri="sqlite://")
    db_engine_spec = mocker.MagicMock(limit_method=method)
    db_engine_spec.get_limit_method.return_value = method
    db.get_db_engine_spec = mocker.MagicMock(return_value=db_engine_spec)

    limited = db.apply_limit_to_sql(sql, limit, force)
    assert limited == expected


@pytest.mark.parametrize("method", [LimitMethod.FORCE_LIMIT, LimitMethod.WRAP_SQL])
@pytest.mark.parametrize("force", [False, True])
@pytest.mark.parametrize("limit", [1, 3])
@pytest.mark.parametrize("sql_limit", ["(1 + 1)", "0"])
def test_apply_limit_to_sql_preserves_restrictions(
    method: LimitMethod,
    force: bool,
    limit: int,
    sql_limit: str,
    mocker: MockerFixture,
) -> None:
    """Preserve smaller SQL limits unless explicitly forced to replace them."""
    db = Database(database_name="test_database", sqlalchemy_uri="sqlite://")
    mocker.patch.object(
        db,
        "get_db_engine_spec",
        return_value=mocker.Mock(
            engine="sqlite",
            limit_method=method,
            get_limit_method=mocker.Mock(return_value=method),
        ),
    )
    # The LIMIT expression comes only from the fixed test parameters above.
    sql = (
        "SELECT n FROM (SELECT 1 AS n UNION ALL SELECT 2 UNION ALL SELECT 3) "  # noqa: S608
        f"ORDER BY n LIMIT {sql_limit}"
    )
    limited = db.apply_limit_to_sql(sql, limit, force)

    with sqlite3.connect(":memory:") as connection:
        original_rows = connection.execute(sql).fetchall()
        expected = (
            [(1,), (2,), (3,)][:limit]
            if force and method == LimitMethod.FORCE_LIMIT
            else original_rows[:limit]
        )
        assert connection.execute(limited).fetchall() == expected


@pytest.mark.parametrize("top", ["50 PERCENT", "5 WITH TIES", "(1 + 4)", "0", "1", "5"])
@pytest.mark.parametrize(
    "projection", ["COUNT(*)", "1, 2", "1 AS n, 2 AS n", "a.*, b.*"]
)
def test_apply_limit_to_sql_bounds_tsql_without_derived_tables(
    top: str, projection: str, mocker: MockerFixture
) -> None:
    """Legacy SQL-only caps must work without relying on the executor cursor."""
    from superset.db_engine_specs.mssql import MssqlEngineSpec
    from superset.sql.parse import SQLScript

    database = Database(database_name="test_database", sqlalchemy_uri="sqlite://")
    mocker.patch.object(database, "get_db_engine_spec", return_value=MssqlEngineSpec)
    sql = (
        f"SELECT TOP {top} {projection} "  # noqa: S608
        "FROM a JOIN b ON a.id = b.id ORDER BY 1"
    )
    expected_limit = min(int(top), 2) if top.isdigit() else 2
    expected = (
        f"SELECT TOP {expected_limit} {projection} "  # noqa: S608
        "FROM a JOIN b ON a.id = b.id ORDER BY 1"
    )

    assert database.apply_limit_to_sql(sql, 2) == SQLScript(expected, "mssql").format()


@pytest.mark.parametrize("force", [False, True])
def test_apply_limit_to_sql_wrap_sql_hoists_cte(
    force: bool, mocker: MockerFixture
) -> None:
    """Hoist CTEs out of WRAP_SQL derived tables so the wrapped SQL executes."""
    db = Database(database_name="test_database", sqlalchemy_uri="sqlite://")
    mocker.patch.object(
        db,
        "get_db_engine_spec",
        return_value=mocker.Mock(
            engine="sqlite",
            limit_method=LimitMethod.WRAP_SQL,
            get_limit_method=mocker.Mock(return_value=LimitMethod.WRAP_SQL),
        ),
    )
    sql = (
        "WITH numbers AS (SELECT 1 AS n UNION ALL SELECT 2 UNION ALL SELECT 3) "
        "SELECT n FROM numbers"
    )
    limited = db.apply_limit_to_sql(sql, 2, force=force)

    assert limited.startswith("WITH numbers AS (")
    with sqlite3.connect(":memory:") as connection:
        assert connection.execute(limited).fetchall() == [(1,), (2,)]


@pytest.mark.parametrize(
    "fetch", ["FETCH FIRST 50 PERCENT ROWS ONLY", "FETCH FIRST 5 ROWS WITH TIES"]
)
@pytest.mark.parametrize("projection", ["a.*, b.*", "1 + 1, 1 + 1"])
def test_apply_limit_to_sql_bounds_oracle_without_derived_tables(
    fetch: str, projection: str, mocker: MockerFixture
) -> None:
    """Legacy SQL-only caps must work without relying on the executor cursor."""
    from superset.db_engine_specs.oracle import OracleEngineSpec
    from superset.sql.parse import SQLScript

    database = Database(database_name="test_database", sqlalchemy_uri="sqlite://")
    mocker.patch.object(database, "get_db_engine_spec", return_value=OracleEngineSpec)
    # FETCH FIRST requires Oracle 12c+; older releases use the ROWNUM wrapper.
    mocker.patch.object(OracleEngineSpec, "get_server_major_version", return_value=19)
    sql = (
        f"SELECT {projection} "  # noqa: S608
        f"FROM a JOIN b ON a.id = b.id ORDER BY 1 {fetch}"
    )
    expected = (
        f"SELECT {projection} "  # noqa: S608
        "FROM a JOIN b ON a.id = b.id ORDER BY 1 FETCH FIRST 2 ROWS ONLY"
    )

    assert database.apply_limit_to_sql(sql, 2) == SQLScript(expected, "oracle").format()


def test_database_execute_delegates_to_sql_executor(mocker: MockerFixture) -> None:
    """Test that Database.execute() delegates to SQLExecutor.execute()."""
    from unittest.mock import MagicMock

    mock_executor_class = mocker.patch("superset.sql.execution.SQLExecutor")
    mock_executor = MagicMock()
    mock_executor_class.return_value = mock_executor

    mock_result = MagicMock()
    mock_executor.execute.return_value = mock_result

    database = Database(database_name="test_db", sqlalchemy_uri="sqlite://")
    mock_options = MagicMock()

    result = database.execute("SELECT 1", mock_options)

    mock_executor_class.assert_called_once_with(database)
    mock_executor.execute.assert_called_once_with("SELECT 1", mock_options)
    assert result == mock_result


def test_database_execute_without_options(mocker: MockerFixture) -> None:
    """Test that Database.execute() works without options."""
    from unittest.mock import MagicMock

    mock_executor_class = mocker.patch("superset.sql.execution.SQLExecutor")
    mock_executor = MagicMock()
    mock_executor_class.return_value = mock_executor

    mock_result = MagicMock()
    mock_executor.execute.return_value = mock_result

    database = Database(database_name="test_db", sqlalchemy_uri="sqlite://")

    result = database.execute("SELECT 1")

    mock_executor_class.assert_called_once_with(database)
    mock_executor.execute.assert_called_once_with("SELECT 1", None)
    assert result == mock_result


def test_database_execute_async_delegates_to_sql_executor(
    mocker: MockerFixture,
) -> None:
    """Test that Database.execute_async() delegates to SQLExecutor.execute_async()."""
    from unittest.mock import MagicMock

    mock_executor_class = mocker.patch("superset.sql.execution.SQLExecutor")
    mock_executor = MagicMock()
    mock_executor_class.return_value = mock_executor

    mock_handle = MagicMock()
    mock_executor.execute_async.return_value = mock_handle

    database = Database(database_name="test_db", sqlalchemy_uri="sqlite://")
    mock_options = MagicMock()

    result = database.execute_async("SELECT 1", mock_options)

    mock_executor_class.assert_called_once_with(database)
    mock_executor.execute_async.assert_called_once_with("SELECT 1", mock_options)
    assert result == mock_handle


def test_database_execute_async_without_options(mocker: MockerFixture) -> None:
    """Test that Database.execute_async() works without options."""
    from unittest.mock import MagicMock

    mock_executor_class = mocker.patch("superset.sql.execution.SQLExecutor")
    mock_executor = MagicMock()
    mock_executor_class.return_value = mock_executor

    mock_handle = MagicMock()
    mock_executor.execute_async.return_value = mock_handle

    database = Database(database_name="test_db", sqlalchemy_uri="sqlite://")

    result = database.execute_async("SELECT 1")

    mock_executor_class.assert_called_once_with(database)
    mock_executor.execute_async.assert_called_once_with("SELECT 1", None)
    assert result == mock_handle


def test_resolve_query_default_schema_builds_probe(mocker: MockerFixture) -> None:
    """``resolve_query_default_schema`` builds a transient probe Query carrying
    the request's SQL/schema/catalog and resolves through the query-aware
    ``get_default_schema_for_query`` (which runs per-query engine security
    gates), forwarding template params."""
    database = Database(database_name="test_db", sqlalchemy_uri="sqlite://")
    resolve_mock = mocker.patch.object(
        database, "get_default_schema_for_query", return_value="resolved_schema"
    )

    result = database.resolve_query_default_schema(
        "SELECT 1", "explicit", "cat", {"p": 1}
    )

    assert result == "resolved_schema"
    probe, template_params = resolve_mock.call_args.args
    assert probe.sql == "SELECT 1"
    assert probe.schema == "explicit"
    assert probe.catalog == "cat"
    assert template_params == {"p": 1}


def test_resolve_query_default_schema_normalizes_blank_schema(
    mocker: MockerFixture,
) -> None:
    """A blank request schema reaches the probe as ``None`` so the engine spec
    resolves it, rather than matching on an empty string."""
    database = Database(database_name="test_db", sqlalchemy_uri="sqlite://")
    resolve_mock = mocker.patch.object(
        database, "get_default_schema_for_query", return_value="public"
    )

    database.resolve_query_default_schema("SELECT 1", "", None)

    probe = resolve_mock.call_args.args[0]
    assert probe.schema is None
    assert probe.catalog is None


def test_execute_sql_preserves_line_comments_single_statement(
    mocker: MockerFixture,
) -> None:
    """
    A single statement is executed verbatim, so the ``--`` line comments added by
    ``SQL_QUERY_MUTATOR`` are not round-tripped through sqlglot (which would rewrite
    them into ``/* */`` blocks). Regression test for the comment-mangling bug.
    """
    database = Database(database_name="db", sqlalchemy_uri="sqlite://")
    mocker.patch.object(database, "get_sqla_engine")
    mocker.patch.object(database, "get_raw_connection")
    mocker.patch.object(database.db_engine_spec, "fetch_data", return_value=[])
    # Identity mutator so the test isolates whether the SQL got reformatted.
    mocker.patch.object(
        database, "mutate_sql_based_on_config", side_effect=lambda sql, **kwargs: sql
    )
    execute = mocker.patch.object(database.db_engine_spec, "execute")

    sql = "SELECT 1 AS one\n-- user: alice\n-- company: dunder mifflin"
    database._execute_sql_with_mutation_and_logging(sql, fetch_last_result=True)

    executed_sql = execute.call_args.args[1]
    assert executed_sql == sql
    assert "/*" not in executed_sql


def test_get_df_captures_description_after_fetch(mocker: MockerFixture) -> None:
    """Fetch asynchronous results before capturing their final column metadata.

    Some asynchronous DB-API drivers (e.g. Spark Thrift) expose placeholder
    ``cursor.description`` until a fetch call waits for the operation to finish.
    Capturing ``description`` after ``fetch_data`` ensures the real column
    metadata is used.
    """
    database = Database(database_name="my_db", sqlalchemy_uri="sqlite://")

    cursor = mocker.MagicMock()
    placeholder_description: list[tuple[str, str, None, None, None, None, None]] = [
        ("Result", "STRING", None, None, None, None, None),
    ]
    result_description: list[tuple[str, str, None, None, None, None, None]] = [
        ("value", "BIGINT", None, None, None, None, None),
    ]
    cursor.description = placeholder_description

    conn = mocker.MagicMock()
    conn.cursor.return_value = cursor
    get_raw_connection = mocker.patch.object(database, "get_raw_connection")
    get_raw_connection.return_value.__enter__.return_value = conn
    mocker.patch.object(database.db_engine_spec, "execute")

    def fetch_data(_: object) -> list[tuple[int]]:
        cursor.description = result_description
        return [(1,)]

    mocker.patch.object(
        database.db_engine_spec,
        "fetch_data",
        side_effect=fetch_data,
    )

    _, rows, description = database._execute_sql_with_mutation_and_logging(
        "SELECT 1",
        fetch_last_result=True,
    )

    assert rows == [(1,)]
    assert description == result_description


def test_get_df_skips_fetch_for_statements_without_a_result_set(
    mocker: MockerFixture,
) -> None:
    """A SET before the final SELECT is not drained on drivers that raise."""
    database = Database(database_name="my_db", sqlalchemy_uri="sqlite://")

    cursor = mocker.MagicMock()
    cursor.description = None

    def fetchall() -> list[tuple[int]]:
        if cursor.description is None:
            raise RuntimeError("no result set")
        return [(1,)]

    cursor.fetchall.side_effect = fetchall

    def execute(cur: object, sql: str, _: object) -> None:
        cursor.description = (
            [("v", "BIGINT", None, None, None, None, None)]
            if sql.startswith("SELECT")
            else None
        )

    conn = mocker.MagicMock()
    conn.cursor.return_value = cursor
    get_raw_connection = mocker.patch.object(database, "get_raw_connection")
    get_raw_connection.return_value.__enter__.return_value = conn
    mocker.patch.object(database.db_engine_spec, "execute", side_effect=execute)

    df = database.get_df("SET @v = 1; SELECT 1")

    assert df["v"].tolist() == [1]


def test_get_df_waits_for_each_statement_before_submitting_the_next(
    mocker: MockerFixture,
) -> None:
    """A failed setup statement stops the script before the SELECT is submitted."""
    database = Database(database_name="my_db", sqlalchemy_uri="sqlite://")
    cursor = mocker.MagicMock()
    # Async engines report no description while setup is still pending.
    cursor.description = None
    conn = mocker.MagicMock()
    conn.cursor.return_value = cursor
    get_raw_connection = mocker.patch.object(database, "get_raw_connection")
    get_raw_connection.return_value.__enter__.return_value = conn
    execute = mocker.patch.object(database.db_engine_spec, "execute")
    mocker.patch.object(
        database.db_engine_spec,
        "fetch_data",
        side_effect=RuntimeError("setup failed"),
    )

    with pytest.raises(RuntimeError, match="setup failed"):
        database.get_df("SET @v = 1; SELECT 1")

    assert execute.call_count == 1


def test_get_df_emits_warehouse_phase_timers(mocker: MockerFixture) -> None:
    """Connect, execute, fetch and dataframe build are timed per engine."""
    database = Database(database_name="my_db", sqlalchemy_uri="sqlite://")

    cursor = mocker.MagicMock()
    cursor.description = [("value", "BIGINT", None, None, None, None, None)]
    conn = mocker.MagicMock()
    conn.cursor.return_value = cursor
    get_raw_connection = mocker.patch.object(database, "get_raw_connection")
    get_raw_connection.return_value.__enter__.return_value = conn
    mocker.patch.object(database.db_engine_spec, "execute")
    mocker.patch.object(database.db_engine_spec, "fetch_data", return_value=[(1,)])
    stats_logger_manager = mocker.patch(
        "superset.utils.timing_metrics.stats_logger_manager"
    )

    database.get_df("SELECT 1")

    timers = [
        call.args[0] for call in stats_logger_manager.instance.timing.call_args_list
    ]
    assert timers == [
        "database.connect.sqlite",
        "database.execute.sqlite",
        "database.fetch.sqlite",
        "database.dataframe.sqlite",
    ]


def test_get_df_emits_connect_timer_when_connection_fails(
    mocker: MockerFixture,
) -> None:
    """A failed connection attempt is still timed."""
    database = Database(database_name="my_db", sqlalchemy_uri="sqlite://")
    mocker.patch.object(database, "get_raw_connection", side_effect=OSError("down"))
    stats_logger_manager = mocker.patch(
        "superset.utils.timing_metrics.stats_logger_manager"
    )

    with pytest.raises(OSError, match="down"):
        database.get_df("SELECT 1")

    timers = [
        call.args[0] for call in stats_logger_manager.instance.timing.call_args_list
    ]
    assert timers == ["database.connect.sqlite"]


def test_get_df_dataframe_timer_excludes_mutator(mocker: MockerFixture) -> None:
    """The dataframe timer covers DataFrame construction only."""
    database = Database(database_name="my_db", sqlalchemy_uri="sqlite://")
    mocker.patch.object(
        database,
        "_execute_sql_with_mutation_and_logging",
        return_value=(mocker.MagicMock(), [(1,)], [("value",)]),
    )
    mocker.patch.object(database, "load_into_dataframe", return_value=pd.DataFrame())
    timed = mocker.patch("superset.models.core.timed")
    seen_during_mutator: list[bool] = []

    def mutator(df: pd.DataFrame) -> pd.DataFrame:
        seen_during_mutator.append(timed.return_value.__exit__.called)
        return df

    database.get_df("SELECT 1", mutator=mutator)

    assert seen_during_mutator == [True]


def test_post_process_df_non_zero_based_index() -> None:
    """
    post_process_df must not raise when the DataFrame index doesn't contain 0
    as a label (e.g. after filtering).  Regression test for the FutureWarning
    caused by df_series[0] positional-but-label-based access on such Series.
    """
    df = pd.DataFrame({"col": [None, [1, 2], [3, 4]]}, dtype=object)
    df = df[df["col"].notna()]  # index is now [1, 2], not [0, 1, 2]
    result = Database.post_process_df(df)
    assert result["col"].dtype == "str"
    assert result["col"].iloc[0] == "[1, 2]"
    assert result["col"].iloc[1] == "[3, 4]"


class _DispatchParkHarness:
    """Coordination for parking one thread mid connect-event dispatch.

    ``maybe_park`` parks the first caller after ``arm()`` — used from a DBAPI
    connection wrapper's ``cursor()`` so the park lands inside the prequery
    listener while SQLAlchemy iterates the engine's connect-listener deque.
    """

    def __init__(self) -> None:
        import threading

        self.parked = threading.Event()
        self.resume = threading.Event()
        self._lock = threading.Lock()
        self._armed = False
        self._consumed = False

    def arm(self) -> None:
        self._armed = True

    def maybe_park(self) -> None:
        with self._lock:
            should_park = self._armed and not self._consumed
            if should_park:
                self._consumed = True
        if should_park:
            self.parked.set()
            assert self.resume.wait(timeout=10), "parked thread never released"


class _ParkingSqliteConnection:
    """sqlite3 connection wrapper whose ``cursor()`` may park via a harness."""

    def __init__(self, real: Any, harness: _DispatchParkHarness) -> None:
        self._real = real
        self._harness = harness

    def cursor(self) -> Any:
        self._harness.maybe_park()
        return self._real.cursor()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)


def test_prequery_listener_mutation_race_deterministic(
    app: Any,
    app_context: None,
    mocker: MockerFixture,
    tmp_path: Any,
) -> None:
    """
    Deterministic regression for the ``deque mutated during iteration`` race
    (no timing dependence, unlike the stress test above).

    The overlap that crashes pre-fix code is: thread A parked *inside* the
    connect-event dispatch of an engine (mid-iteration over the listener
    deque) while thread B mutates that same deque via ``event.listen``. This
    test constructs exactly that interleaving:

    - ``create_engine`` is patched to inject a ``creator`` whose DBAPI
      connections park on the FIRST ``cursor()`` call process-wide. The
      prequery listener's first act is ``dbapi_connection.cursor()``, so
      thread A parks provably mid-dispatch.
    - Thread B waits for A to park, then enters the prequery path itself,
      which calls ``event.listen`` — on the SAME cached engine pre-fix
      (mutating the deque A's iterator is walking), on its own private
      engine post-fix.
    - A is released; its dispatch loop advances the deque iterator.

    Pre-fix this raises ``RuntimeError: deque mutated during iteration`` in
    thread A on every run. With the private-engine fix, B's mutation touches
    a different engine's deque and both threads complete.
    """
    import sqlite3
    import threading

    from sqlalchemy import create_engine as real_create_engine

    from superset.db_engine_specs.sqlite import SqliteEngineSpec
    from superset.models.core import _ENGINE_CACHE

    _ENGINE_CACHE.clear()
    mocker.patch(
        "superset.models.core.security_manager.find_user",
        return_value=None,
    )
    mocker.patch("superset.models.core.get_username", return_value=None)
    mocker.patch.object(
        SqliteEngineSpec,
        "get_prequeries",
        return_value=["SELECT 1"],
    )

    # Armed only after the warm-up connection below: the FIRST cursor() call
    # on a fresh engine is SQLAlchemy's dialect isolation-level probe, which
    # runs inside the ``first_connect`` once-mutex — parking there deadlocks
    # the sibling thread on that mutex instead of exercising the deque race.
    harness = _DispatchParkHarness()

    db_path = tmp_path / "deterministic_race.db"

    def parking_creator() -> _ParkingSqliteConnection:
        return _ParkingSqliteConnection(sqlite3.connect(str(db_path)), harness)

    def patched_create_engine(url: Any, **kwargs: Any) -> Any:
        kwargs["creator"] = parking_creator
        return real_create_engine(url, **kwargs)

    mocker.patch(
        "superset.models.core.create_engine",
        side_effect=patched_create_engine,
    )

    database = Database(
        database_name="my_db",
        sqlalchemy_uri=f"sqlite:///{db_path}",
    )
    database.id = 1

    # Warm-up: consume the dialect's one-time first_connect probe on the
    # cached engine (pre-fix code shares it with the threads below), so the
    # park later lands inside the prequery listener's connect dispatch —
    # where no SQLAlchemy mutex is held — not inside the probe.
    with database.get_sqla_engine() as warm_engine:
        with warm_engine.connect():
            pass
    harness.arm()

    errors: list[Exception] = []

    def thread_a() -> None:
        try:
            with app.app_context():
                with database.get_raw_connection() as conn:
                    conn.cursor().execute("SELECT 1")
        except Exception as ex:  # pylint: disable=broad-except
            errors.append(ex)
        finally:
            # Never leave B waiting if A failed before parking.
            harness.parked.set()

    def thread_b() -> None:
        try:
            assert harness.parked.wait(timeout=10), "A never parked"
            with app.app_context():
                # Entering the prequery path calls event.listen — on the
                # shared cached engine pre-fix, on a private engine post-fix.
                with database.get_raw_connection() as conn:
                    conn.cursor().execute("SELECT 1")
        except Exception as ex:  # pylint: disable=broad-except
            errors.append(ex)
        finally:
            harness.resume.set()

    t_a = threading.Thread(target=thread_a)
    t_b = threading.Thread(target=thread_b)
    t_a.start()
    t_b.start()
    t_a.join(timeout=30)
    t_b.join(timeout=30)
    assert not t_a.is_alive(), "thread A deadlocked"
    assert not t_b.is_alive(), "thread B deadlocked"

    assert not errors, f"deterministic interleaving raised: {errors!r}"


def test_function_names_returns_engine_spec_functions(mocker: MockerFixture) -> None:
    database = Database(database_name="db", sqlalchemy_uri="sqlite://")
    spec = mocker.MagicMock()
    spec.get_function_names.return_value = ["abs", "avg", "cardinality"]
    database.get_db_engine_spec = mocker.MagicMock(return_value=spec)

    assert database.function_names == ["abs", "avg", "cardinality"]
    spec.get_function_names.assert_called_once_with(database)


def test_function_names_returns_empty_list_when_engine_spec_raises(
    mocker: MockerFixture,
) -> None:
    database = Database(database_name="db", sqlalchemy_uri="sqlite://")
    spec = mocker.MagicMock()
    spec.get_function_names.side_effect = Exception("Connection refused")
    database.get_db_engine_spec = mocker.MagicMock(return_value=spec)
    logger = mocker.patch("superset.models.core.logger")

    assert database.function_names == []
    assert logger.error.called


def test_function_names_warns_when_database_unreachable(
    mocker: MockerFixture,
) -> None:
    database = Database(database_name="db", sqlalchemy_uri="sqlite://")
    spec = mocker.MagicMock()
    spec.get_function_names.side_effect = sqlalchemy.exc.OperationalError(
        "SELECT 1", {}, Exception("HTTP status 503")
    )
    database.get_db_engine_spec = mocker.MagicMock(return_value=spec)
    logger = mocker.patch("superset.models.core.logger")

    assert database.function_names == []
    assert logger.warning.called
    assert not logger.error.called


def test_function_names_warns_on_superset_dbapi_operational_error(
    mocker: MockerFixture,
) -> None:
    database = Database(database_name="db", sqlalchemy_uri="sqlite://")
    spec = mocker.MagicMock()
    spec.get_function_names.side_effect = SupersetDBAPIOperationalError(
        "failed to execute: Read timed out"
    )
    database.get_db_engine_spec = mocker.MagicMock(return_value=spec)
    logger = mocker.patch("superset.models.core.logger")

    assert database.function_names == []
    assert logger.warning.called
    assert not logger.error.called


def _login_rejecting_database(mocker: MockerFixture, engine: Any) -> Database:
    """A database with a user token that its engine rejects at login."""
    database = Database(database_name="login_db", sqlalchemy_uri="snowflake://")
    database.id = 1
    mocker.patch.object(Database, "_get_sqla_engine", return_value=engine)
    mocker.patch.object(Database, "is_oauth2_enabled", return_value=True)
    mocker.patch.object(Database, "get_oauth2_config", return_value={"id": "client-id"})
    db_engine_spec = mocker.patch.object(Database, "db_engine_spec")
    db_engine_spec.get_prequeries.return_value = []
    db_engine_spec.needs_oauth2.side_effect = lambda ex: "rejected" in str(ex)
    g = mocker.MagicMock()
    g.user.id = 2
    mocker.patch("superset.models.core.g", g)
    mocker.patch("superset.utils.oauth2.g", g)
    metadata_db = mocker.patch("superset.utils.oauth2.db")
    metadata_db.session.query().filter_by().one_or_none.return_value = (
        mocker.MagicMock(access_token="stale-token")  # noqa: S106
    )
    return database


def test_get_raw_connection_refreshes_a_token_rejected_at_login(
    app_context: None,
    mocker: MockerFixture,
) -> None:
    """
    A token the database rejects when the connection logs in is refreshed once
    and the connection is opened again, instead of asking the user to sign in.
    """
    engine = mocker.MagicMock()
    connection = mocker.MagicMock()
    engine.raw_connection.side_effect = [RuntimeError("token rejected"), connection]
    database = _login_rejecting_database(mocker, engine)
    refresh = mocker.patch(
        "superset.utils.oauth2.refresh_oauth2_token", return_value="new-token"
    )
    start_dance = mocker.patch.object(database.db_engine_spec, "start_oauth2_dance")

    with database.get_raw_connection() as conn:
        assert conn is connection

    assert engine.raw_connection.call_count == 2
    refresh.assert_called_once()
    assert refresh.call_args.kwargs == {
        "force": True,
        "rejected_access_token": "stale-token",  # noqa: S106
    }
    start_dance.assert_not_called()
    connection.close.assert_called_once()


@pytest.mark.parametrize("lookup", ["inspector", "schema"])
@pytest.mark.parametrize("failure_phase", ["engine", "inspector"])
def test_get_inspector_refreshes_a_token_rejected_at_login(
    app_context: None,
    mocker: MockerFixture,
    lookup: str,
    failure_phase: str,
) -> None:
    """Metadata (and the default schema chart data reads) log in the same way."""
    engine = mocker.MagicMock()
    engine.dialect.default_schema_name = None
    database = _login_rejecting_database(mocker, engine)
    inspector = mocker.MagicMock()
    inspector.default_schema_name = "public"
    error = RuntimeError("token rejected")
    inspect = mocker.patch(
        "superset.models.core.sqla.inspect",
        side_effect=[error, inspector] if failure_phase == "inspector" else [inspector],
    )
    if failure_phase == "engine":
        mocker.patch.object(database, "_get_sqla_engine", side_effect=[error, engine])
    refresh = mocker.patch(
        "superset.utils.oauth2.refresh_oauth2_token", return_value="new-token"
    )

    if lookup == "inspector":
        with database.get_inspector() as result:
            assert result is inspector
    else:
        from superset.db_engine_specs.base import (
            BaseEngineSpec,
            reuse_discovered_default_schema,
        )

        with reuse_discovered_default_schema():
            assert BaseEngineSpec.get_default_schema(database, None) == "public"

    assert inspect.call_count == (2 if failure_phase == "inspector" else 1)
    refresh.assert_called_once()


def test_get_raw_connection_asks_to_sign_in_when_the_new_token_is_rejected(
    app_context: None,
    mocker: MockerFixture,
) -> None:
    engine = mocker.MagicMock()
    engine.raw_connection.side_effect = RuntimeError("token rejected")
    database = _login_rejecting_database(mocker, engine)
    refresh = mocker.patch(
        "superset.utils.oauth2.refresh_oauth2_token", return_value="new-token"
    )
    start_dance = mocker.patch.object(
        database.db_engine_spec,
        "start_oauth2_dance",
        side_effect=OAuth2RedirectError("url", "tab", "redirect"),
    )

    with pytest.raises(OAuth2RedirectError):
        with database.get_raw_connection():
            pass

    assert engine.raw_connection.call_count == 2
    refresh.assert_called_once()
    start_dance.assert_called_once_with(database)


def test_outer_oauth2_retry_does_not_refresh_again_when_login_is_rejected(
    app_context: None,
    mocker: MockerFixture,
) -> None:
    """Re-entering connection creation cannot exchange twice for one query."""
    from superset.utils.oauth2 import execute_with_oauth2_retry, is_oauth2_retry_active

    engine = mocker.MagicMock()
    engine.raw_connection.side_effect = RuntimeError("token rejected")
    database = _login_rejecting_database(mocker, engine)
    refresh = mocker.patch(
        "superset.utils.oauth2.refresh_oauth2_token", return_value="new-token"
    )
    start_dance = mocker.patch.object(
        database.db_engine_spec,
        "start_oauth2_dance",
        side_effect=OAuth2RedirectError("url", "tab", "redirect"),
    )

    def operation() -> None:
        """Open the connection inside the logical query's retry boundary."""
        with database.get_raw_connection():
            pytest.fail("A rejected token must not open a connection")

    with pytest.raises(OAuth2RedirectError):
        execute_with_oauth2_retry(database, operation)

    refresh.assert_called_once()
    assert engine.raw_connection.call_count == 2
    start_dance.assert_called_once_with(database)
    assert not is_oauth2_retry_active()


def test_get_inspector_asks_to_sign_in_when_the_new_token_is_rejected(
    app_context: None,
    mocker: MockerFixture,
) -> None:
    """A second inspector login rejection redirects instead of leaking the error."""
    engine = mocker.MagicMock()
    database = _login_rejecting_database(mocker, engine)
    # Isolate inspector creation from get_sqla_engine's broader error handling.
    mocker.patch.object(database, "get_sqla_engine", return_value=nullcontext(engine))
    inspect = mocker.patch(
        "superset.models.core.sqla.inspect",
        side_effect=RuntimeError("token rejected"),
    )
    refresh = mocker.patch(
        "superset.utils.oauth2.refresh_oauth2_token", return_value="new-token"
    )
    start_dance = mocker.patch.object(
        database.db_engine_spec,
        "start_oauth2_dance",
        side_effect=OAuth2RedirectError("url", "tab", "redirect"),
    )

    with pytest.raises(OAuth2RedirectError):
        with database.get_inspector():
            pytest.fail("A rejected token must not create an inspector")

    assert inspect.call_count == 2
    refresh.assert_called_once()
    start_dance.assert_called_once_with(database)


def test_get_inspector_does_not_replay_the_callers_block(
    app_context: None,
    mocker: MockerFixture,
) -> None:
    """Inspector errors after login trigger sign-in without replaying metadata work.

    Stubbing get_sqla_engine pins the defensive guard, not the real path.
    """
    engine = mocker.MagicMock()
    database = _login_rejecting_database(mocker, engine)
    mocker.patch.object(database, "get_sqla_engine", return_value=nullcontext(engine))
    inspector = mocker.MagicMock()
    inspect = mocker.patch("superset.models.core.sqla.inspect", return_value=inspector)
    refresh = mocker.patch("superset.utils.oauth2.refresh_oauth2_token")
    start_dance = mocker.patch.object(
        database.db_engine_spec,
        "start_oauth2_dance",
        side_effect=OAuth2RedirectError("url", "tab", "redirect"),
    )

    with pytest.raises(OAuth2RedirectError):
        with database.get_inspector():
            raise RuntimeError("token rejected")

    inspect.assert_called_once_with(engine)
    refresh.assert_not_called()
    start_dance.assert_called_once_with(database)


def test_get_raw_connection_does_not_replay_the_callers_block(
    app_context: None,
    mocker: MockerFixture,
) -> None:
    """Only opening the connection is retried, never work done with it."""
    engine = mocker.MagicMock()
    database = _login_rejecting_database(mocker, engine)
    refresh = mocker.patch("superset.utils.oauth2.refresh_oauth2_token")
    mocker.patch.object(
        database.db_engine_spec,
        "start_oauth2_dance",
        side_effect=OAuth2RedirectError("url", "tab", "redirect"),
    )

    with pytest.raises(OAuth2RedirectError):
        with database.get_raw_connection():
            raise RuntimeError("token rejected")

    engine.raw_connection.assert_called_once()
    refresh.assert_not_called()


def test_get_raw_connection_leaves_recovery_to_an_outer_retry(
    app_context: None,
    mocker: MockerFixture,
) -> None:
    """Inside an operation that owns the recovery, the login is not retried."""
    from superset.utils import oauth2

    engine = mocker.MagicMock()
    engine.raw_connection.side_effect = RuntimeError("token rejected")
    database = _login_rejecting_database(mocker, engine)
    refresh = mocker.patch("superset.utils.oauth2.refresh_oauth2_token")

    token = oauth2._oauth2_retry_active.set(True)
    try:
        with pytest.raises(RuntimeError, match="token rejected"):
            with database.get_raw_connection():
                pass
    finally:
        oauth2._oauth2_retry_active.reset(token)

    engine.raw_connection.assert_called_once()
    refresh.assert_not_called()


def test_get_raw_connection_rolls_back_a_session_deactivated_by_a_failed_flush(
    session: Session,
    app_context: None,
    mocker: MockerFixture,
) -> None:
    """
    A failed flush while opening the connection (for example persisting a
    refreshed OAuth2 token) must not leave the request's session unusable, or
    the next ORM read raises ``PendingRollbackError`` in place of the real error.
    """
    Database.metadata.create_all(session.get_bind())

    def failing_flush() -> None:
        session.add(Database(database_name="dup", sqlalchemy_uri="sqlite://"))
        session.add(Database(database_name="dup", sqlalchemy_uri="sqlite://"))
        session.flush()

    engine = mocker.MagicMock()
    engine.raw_connection.side_effect = failing_flush
    database = Database(database_name="login_db", sqlalchemy_uri="snowflake://")
    database.id = 1
    mocker.patch.object(Database, "_get_sqla_engine", return_value=engine)
    mocker.patch.object(Database, "is_oauth2_enabled", return_value=True)
    mocker.patch.object(Database, "get_oauth2_config", return_value={"id": "client-id"})
    mocker.patch.object(Database, "db_engine_spec").get_prequeries.return_value = []
    g = mocker.MagicMock()
    g.user.id = 2
    mocker.patch("superset.models.core.g", g)
    mocker.patch("superset.utils.oauth2.g", g)

    with pytest.raises(sqlalchemy.exc.IntegrityError):
        with database.get_raw_connection():
            pass

    assert session.is_active
    assert session.query(Database).count() == 0


def test_get_inspector_leaves_a_failed_flush_to_the_caller(
    session: Session,
    app_context: None,
    mocker: MockerFixture,
) -> None:
    """
    ``get_inspector`` must not roll back: the executor's prepare path reads
    the deactivated session to keep the original error text.
    """
    Database.metadata.create_all(session.get_bind())

    def failing_flush(*args: Any, **kwargs: Any) -> None:
        session.add(Database(database_name="dup", sqlalchemy_uri="sqlite://"))
        session.add(Database(database_name="dup", sqlalchemy_uri="sqlite://"))
        session.flush()

    database = Database(database_name="login_db", sqlalchemy_uri="snowflake://")
    database.id = 1
    mocker.patch.object(Database, "_get_sqla_engine", side_effect=failing_flush)
    mocker.patch.object(Database, "is_oauth2_enabled", return_value=True)
    mocker.patch.object(Database, "get_oauth2_config", return_value={"id": "client-id"})
    g = mocker.MagicMock()
    g.user.id = 2
    mocker.patch("superset.models.core.g", g)
    mocker.patch("superset.utils.oauth2.g", g)

    with pytest.raises(sqlalchemy.exc.IntegrityError):
        with database.get_inspector():
            pass

    assert not session.is_active
    session.rollback()


def test_rollback_deactivated_session_does_not_mask_the_original_error(
    mocker: MockerFixture,
) -> None:
    """A failing rollback is logged, not raised over the flush failure."""
    db_mock = mocker.patch("superset.models.core.db")
    db_mock.session.is_active = False
    db_mock.session.rollback.side_effect = RuntimeError("connection lost")

    Database._rollback_deactivated_session()

    db_mock.session.rollback.assert_called_once_with()


def _stage_failing_flush(session: Session) -> None:
    """Stage two rows that violate a unique constraint on the next flush."""
    session.add(Database(database_name="dup", sqlalchemy_uri="sqlite://"))
    session.add(Database(database_name="dup", sqlalchemy_uri="sqlite://"))


@pytest.fixture
def persisted_database(session: Session) -> Database:
    Database.metadata.create_all(session.get_bind())
    database = Database(database_name="login_db", sqlalchemy_uri="sqlite://")
    session.add(database)
    session.commit()
    return database


def test_compile_sqla_query_rolls_back_a_session_deactivated_by_a_failed_flush(
    persisted_database: Database,
    session: Session,
    app_context: None,
) -> None:
    """
    Chart data compiles its query right after building it, and a refreshed
    OAuth2 token staged by the earlier engine lookup is flushed here. The failed
    flush must leave the session usable, or the caller's next ORM read raises
    ``PendingRollbackError`` in place of the real error.
    """
    _stage_failing_flush(session)

    with pytest.raises(sqlalchemy.exc.IntegrityError):
        persisted_database.compile_sqla_query(select(1))

    assert session.is_active
    assert session.query(Database).count() == 1


def test_get_df_rolls_back_a_session_deactivated_by_a_failed_engine_flush(
    persisted_database: Database,
    session: Session,
    app_context: None,
) -> None:
    """A staged refresh flushed by get_df's own engine lookup is rolled back."""
    _stage_failing_flush(session)

    with pytest.raises(sqlalchemy.exc.IntegrityError):
        persisted_database.get_df("SELECT 1")

    assert session.is_active
    assert session.query(Database).count() == 1


def test_get_df_keeps_the_flush_error_when_oauth2_is_checked_on_a_dead_session(
    persisted_database: Database,
    session: Session,
    app_context: None,
    mocker: MockerFixture,
) -> None:
    """
    A flush that fails inside the engine's OAuth2 check must surface as itself:
    the check reads the database, which a deactivated session cannot load.
    """

    def failing_engine(*args: Any, **kwargs: Any) -> None:
        _stage_failing_flush(session)
        session.flush()

    mocker.patch.object(Database, "_get_sqla_engine", side_effect=failing_engine)
    mocker.patch.object(Database, "is_oauth2_enabled", return_value=True)

    with pytest.raises(sqlalchemy.exc.IntegrityError):
        persisted_database.get_df("SELECT 1")

    assert session.is_active


def test_get_raw_connection_without_oauth2_is_unchanged(
    app_context: None,
    mocker: MockerFixture,
) -> None:
    engine = mocker.MagicMock()
    engine.raw_connection.side_effect = RuntimeError("token rejected")
    database = _login_rejecting_database(mocker, engine)
    mocker.patch.object(Database, "is_oauth2_enabled", return_value=False)
    refresh = mocker.patch("superset.utils.oauth2.refresh_oauth2_token")

    with pytest.raises(RuntimeError, match="token rejected"):
        with database.get_raw_connection():
            pass

    engine.raw_connection.assert_called_once()
    refresh.assert_not_called()


def test_get_raw_connection_survives_a_lost_refresh_race(
    app_context: None,
    mocker: MockerFixture,
) -> None:
    """
    A chart that loses the refresh race opens with the token the winner stored.

    Every chart on a dashboard whose token is rejected at login competes for the
    non-blocking refresh lock. The losers must pick up the committed token rather
    than failing with an opaque lock error.
    """
    mocker.patch("superset.utils.oauth2._synchronize_oauth2_token")
    mocker.patch("time.sleep")  # avoid backoff delays in tests
    engine = mocker.MagicMock()
    connection = mocker.MagicMock()
    engine.raw_connection.side_effect = [RuntimeError("token rejected"), connection]
    database = _login_rejecting_database(mocker, engine)
    metadata_db = mocker.patch("superset.utils.oauth2.db")
    mocker.patch("superset.utils.oauth2.Session", return_value=metadata_db.session)
    # The rejected token is read first, then the winner's committed replacement.
    metadata_db.session.query().filter_by().one_or_none.side_effect = [
        mocker.MagicMock(access_token="stale-token"),  # noqa: S106
        mocker.MagicMock(access_token="winning-token"),  # noqa: S106
    ]
    mocker.patch(
        "superset.utils.oauth2.DistributedLock",
        side_effect=LockAlreadyHeldException("Lock already taken"),
    )
    start_dance = mocker.patch.object(database.db_engine_spec, "start_oauth2_dance")

    with database.get_raw_connection() as conn:
        assert conn is connection

    assert engine.raw_connection.call_count == 2
    start_dance.assert_not_called()


@pytest.mark.parametrize("connection_method", ["get_raw_connection", "get_inspector"])
def test_connection_does_not_re_exchange_a_refused_refresh_token(
    mocker: MockerFixture,
    connection_method: str,
) -> None:
    """A refused expired-token refresh starts sign-in without another exchange."""
    from datetime import datetime, timedelta

    from superset.exceptions import OAuth2TokenRefreshError
    from superset.utils.oauth2 import get_oauth2_access_token

    engine = mocker.MagicMock()
    database = _login_rejecting_database(mocker, engine)
    spec = database.db_engine_spec
    mocker.patch.object(
        spec,
        "needs_oauth2",
        side_effect=lambda ex: isinstance(ex, OAuth2TokenRefreshError),
    )
    spec.oauth2_exception = ValueError
    exchange = mocker.patch.object(
        spec, "get_oauth2_fresh_token", side_effect=ValueError("refresh refused")
    )
    metadata_db = mocker.patch("superset.utils.oauth2.db")
    token = mocker.MagicMock(
        access_token="expired-token",  # noqa: S106
        access_token_expiration=datetime.now() - timedelta(seconds=1),
        refresh_token="refused-token",  # noqa: S106
    )
    metadata_db.session.query().filter_by().one_or_none.return_value = token
    mocker.patch("superset.utils.oauth2.DistributedLock")
    # The refusal is persisted by an isolated session before the lock is released,
    # so a lock waiter finds no token instead of exchanging the refused one again.
    isolated_session = mocker.MagicMock()
    lock_session = mocker.MagicMock()
    mocker.patch(
        "superset.utils.oauth2.Session", side_effect=[isolated_session, lock_session]
    )
    isolated_session.query().filter_by().one_or_none.return_value = token
    mocker.patch.object(
        Database,
        "_get_sqla_engine",
        side_effect=lambda *args, **kwargs: get_oauth2_access_token({}, 1, 2, spec),
    )
    start_dance = mocker.patch.object(
        spec,
        "start_oauth2_dance",
        side_effect=OAuth2RedirectError("url", "tab", "redirect"),
    )

    with pytest.raises(OAuth2RedirectError) as exc:
        with getattr(database, connection_method)():
            pytest.fail("A refused refresh must not open a connection")

    assert not isinstance(exc.value, OAuth2TokenRefreshError)
    exchange.assert_called_once_with({}, "refused-token")
    isolated_session.delete.assert_called_once_with(token)
    isolated_session.flush.assert_called_once()
    isolated_session.commit.assert_called_once_with()
    isolated_session.close.assert_called_once_with()
    lock_session.close.assert_called_once_with()
    # The caller's session carries no pending work from the refresh.
    metadata_db.session.delete.assert_not_called()
    metadata_db.session.commit.assert_not_called()
    start_dance.assert_called_once_with(database)
    engine.raw_connection.assert_not_called()


def _catch_all_database() -> Database:
    """A database on an engine with the catch-all rule and a mixed payload."""
    return Database(
        database_name="db",
        sqlalchemy_uri="sqlite://",
        encrypted_extra=json.dumps(
            {
                "api_key": "x",
                "connect_args": {"timeout": 5},
                "oauth2_client_info": {"secret": "s"},
            }
        ),
    )


def test_stored_sensitive_fields_catch_all_rule() -> None:
    """
    On an engine with the catch-all rule, only the stored string fields are listed,
    labeled by key name unless the path has a declared label.
    """
    assert _catch_all_database().stored_sensitive_fields() == {
        "$.api_key": "api_key",
        "$.oauth2_client_info.secret": "OAuth2 client secret",
    }


def test_stored_sensitive_fields_only_stored_declared_fields() -> None:
    """
    A declared field is listed with its label only when it is stored.
    """
    database = Database(
        database_name="druid",
        sqlalchemy_uri="druid://localhost:8082/druid/v2/sql/",
        encrypted_extra=json.dumps({"connect_args": {"scheme": "https"}}),
    )
    assert database.stored_sensitive_fields() == {}

    database.encrypted_extra = json.dumps(
        {"connect_args": {"scheme": "https", "jwt": "token"}}
    )
    assert database.stored_sensitive_fields() == {"$.connect_args.jwt": "JWT Token"}


@pytest.mark.parametrize("encrypted_extra", [None, "", "{oops", "[1, 2]", '"x"', "{}"])
def test_stored_sensitive_fields_missing_or_malformed(
    encrypted_extra: str | None,
) -> None:
    """
    A missing, empty or malformed `encrypted_extra` lists no sensitive fields.
    """
    database = Database(
        database_name="db",
        sqlalchemy_uri="sqlite://",
        encrypted_extra=encrypted_extra,
    )

    assert database.stored_sensitive_fields() == {}


def test_engine_information_keeps_declared_patterns() -> None:
    """
    The engine information of a database lists the engine's declared patterns,
    whatever is stored.
    """
    assert _catch_all_database().engine_information[
        "encrypted_extra_sensitive_fields"
    ] == {
        "$.*": "Encrypted Extra",
        "$.embedded_credentials.password": "Embedded guest password",
        "$.embedded_credentials.privatekey_body": "Embedded guest private key (PEM)",
        "$.embedded_credentials.privatekey_pass": (
            "Embedded guest private key passphrase"
        ),
        "$.oauth2_client_info.secret": "OAuth2 client secret",
    }


def _jwt(exp: int) -> str:
    """An HS256-shaped token with the given ``exp`` and a fake, decodable signature."""
    claims = json.dumps({"sub": "service-account", "exp": exp}).encode()
    payload = base64.urlsafe_b64encode(claims).rstrip(b"=").decode()
    return f"eyJhbGciOiJIUzI1NiJ9.{payload}.c2lnbmF0dXJlXYZabcde"


@freeze_time("2026-11-05T12:00:00Z")
def test_stored_secret_expirations() -> None:
    """
    Each stored sensitive JWT with an exp claim is listed with its expiry and
    whether it has passed; other secrets, such as a PEM key, are not.
    """
    pem = (
        "-----BEGIN PRIVATE KEY-----\n"
        + "MIIEvQIBADANBgkqhkiG9w0BAQEFAASC" * 20
        + "\n-----END PRIVATE KEY-----\n"
    )
    database = Database(
        database_name="db",
        sqlalchemy_uri="sqlite://",
        encrypted_extra=json.dumps(
            {
                "expiring": f"  {_jwt(1_794_312_000)}  ",
                "expired": _jwt(1_762_257_600),
                "private_key": pem,
                "password": "hunter2",
            }
        ),
    )

    assert database.stored_secret_expirations() == {
        "$.expired": {"expires_at": "2025-11-04T12:00:00+00:00", "expired": True},
        "$.expiring": {"expires_at": "2026-11-10T12:00:00+00:00", "expired": False},
    }


@pytest.mark.parametrize(
    "encrypted_extra",
    [None, "", "{oops", "[1, 2]", "{}", json.dumps({"password": "hunter2"})],
)
def test_stored_secret_expirations_none(encrypted_extra: str | None) -> None:
    """
    No stored JWT, or a missing or malformed `encrypted_extra`, gives no entries.
    """
    database = Database(
        database_name="db",
        sqlalchemy_uri="sqlite://",
        encrypted_extra=encrypted_extra,
    )

    assert database.stored_secret_expirations() == {}


def test_stored_secret_expirations_only_declared_fields() -> None:
    """
    A JWT outside the engine's declared sensitive paths is not listed.
    """
    database = Database(
        database_name="druid",
        sqlalchemy_uri="druid://localhost:8082/druid/v2/sql/",
        encrypted_extra=json.dumps(
            {"connect_args": {"scheme": _jwt(1_794_312_000), "jwt": "token"}}
        ),
    )

    assert database.stored_secret_expirations() == {}


def _embedded_snowflake_database(
    *,
    username: str = "embedded_svc",
    password: str = "embedded_pw",  # noqa: S107
) -> "Database":
    """
    A Snowflake connection carrying both an OAuth2 client and a guest credential.
    """
    from superset.models.core import Database

    encrypted_extra: dict[str, Any] = {
        "oauth2_client_info": {
            "id": "client-id",
            "secret": "client-secret",
            "scope": "refresh_token",
            "authorization_request_uri": "https://xy12345.snowflakecomputing.com/oauth/authorize",
            "token_request_uri": "https://xy12345.snowflakecomputing.com/oauth/token-request",
        },
    }
    if username or password:
        encrypted_extra["embedded_credentials"] = {
            "username": username,
            "password": password,
        }

    return Database(
        database_name="snowflake_db",
        sqlalchemy_uri=(
            "snowflake://svc_user:svc_pass@xy12345.us-east-2.aws/ANALYTICS_DB"
            "?role=ANALYST&warehouse=COMPUTE_WH"
        ),
        impersonate_user=True,
        encrypted_extra=json.dumps(encrypted_extra),
    )


def _become_guest(mocker: MockerFixture, username: str = "guest_user") -> None:
    """
    Install an embedded guest as the current principal.
    """
    from superset.security.guest_token import GuestToken, GuestUser

    token: GuestToken = {
        "user": {"username": username},
        "resources": [],
        "rls_rules": [],
        "iat": 0,
        "exp": 1,
    }
    guest = GuestUser(token=token, roles=[])
    mocker.patch(
        "superset.models.core.security_manager.get_current_guest_user_if_guest",
        return_value=guest,
    )
    mocker.patch("superset.models.core.get_username", return_value=guest.username)


def _stub_driver_dependent_uri_validation(mocker: MockerFixture) -> None:
    """
    Make URI validation driver-agnostic for these tests.

    ``validate_database_uri`` resolves the dialect to look up disallowed query
    params, which needs ``snowflake-sqlalchemy`` installed. That is an optional
    extra and is absent from the unit-test environment, and it has nothing to do
    with which credential is selected, so it is stubbed rather than depended on.
    """
    mocker.patch("superset.db_engine_specs.base.BaseEngineSpec.validate_database_uri")


@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=True, EMBEDDED_SUPERSET=True)
def test_embedded_fallback_credential_is_used_for_a_guest(
    mocker: MockerFixture,
) -> None:
    """
    Test that an embedded guest connects with the stored fallback credential.

    The guest URL must carry the fallback username and password and must *not* carry
    `authenticator=oauth`: skipping impersonation is the whole mechanism, because
    Snowflake's `impersonate_user` sets that authenticator whether or not a per-user
    token exists -- and a guest never has one.
    """
    create_engine_mock = mocker.patch(
        "superset.models.core.create_engine",
        return_value=create_engine("sqlite://"),
    )
    _become_guest(mocker)
    _stub_driver_dependent_uri_validation(mocker)

    _embedded_snowflake_database()._get_sqla_engine(nullpool=False)

    url = create_engine_mock.call_args[0][0]
    assert url.username == "embedded_svc"
    assert url.password == "embedded_pw"  # noqa: S105
    assert "authenticator" not in url.query


@pytest.mark.parametrize("passphrase", ["", "key-passphrase"])
@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=True, EMBEDDED_SUPERSET=True)
def test_embedded_keypair_is_used_only_for_a_guest(
    mocker: MockerFixture, passphrase: str
) -> None:
    """A guest uses the PEM key while a logged-in user stays on OAuth2."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    from superset.models.core import _ENGINE_CACHE

    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    encryption = (
        serialization.BestAvailableEncryption(passphrase.encode())
        if passphrase
        else serialization.NoEncryption()
    )
    pem = private_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        encryption,
    ).decode()
    expected_der = private_key.private_bytes(
        serialization.Encoding.DER,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    database = _embedded_snowflake_database()
    extra = database.get_encrypted_extra()
    extra["embedded_credentials"] = {
        "username": "embedded_svc",
        "auth_method": "keypair",
        "privatekey_body": pem,
        "privatekey_pass": passphrase,
    }
    extra["auth_method"] = "keypair"
    extra["auth_params"] = {"privatekey_body": "not-the-embedded-key"}
    database.encrypted_extra = json.dumps(extra)
    database.id = 1

    create_engine_mock = mocker.patch(
        "superset.models.core.create_engine",
        side_effect=lambda *a, **kw: create_engine("sqlite://"),
    )
    _stub_driver_dependent_uri_validation(mocker)
    _ENGINE_CACHE.clear()

    _become_guest(mocker, username="ACCOUNTADMIN")
    database._get_sqla_engine(nullpool=False)
    guest_url = create_engine_mock.call_args[0][0]
    guest_kwargs = create_engine_mock.call_args[1]
    assert guest_url.username == "embedded_svc"
    assert guest_url.password is None
    assert "authenticator" not in guest_url.query
    assert guest_kwargs["connect_args"]["private_key"] == expected_der

    mocker.patch(
        "superset.models.core.security_manager.get_current_guest_user_if_guest",
        return_value=None,
    )
    with current_app.test_request_context("/dashboard/"):
        database._get_sqla_engine(nullpool=False)
    user_url = create_engine_mock.call_args[0][0]
    user_kwargs = create_engine_mock.call_args[1]
    assert user_url.query["authenticator"] == "oauth"
    assert "private_key" not in user_kwargs["connect_args"]
    assert len(_ENGINE_CACHE) == 2
    _ENGINE_CACHE.clear()


@pytest.mark.parametrize(
    "credentials",
    [
        {"username": "   ", "password": "pw"},
        {"username": " \t ", "auth_method": "keypair", "privatekey_body": "PEM"},
        {"username": "embedded_svc", "auth_method": "keypair"},
        {"auth_method": "keypair", "privatekey_body": "PEM"},
        {"username": "embedded_svc", "auth_method": "keypair", "password": "pw"},
        {"username": "embedded_svc", "auth_method": "unknown", "password": "pw"},
    ],
)
@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=True, EMBEDDED_SUPERSET=True)
def test_incomplete_embedded_keypair_is_ignored(
    mocker: MockerFixture, credentials: dict[str, str]
) -> None:
    """An incomplete or unknown fallback method cannot authenticate a guest."""
    _become_guest(mocker)
    database = _embedded_snowflake_database()
    extra = database.get_encrypted_extra()
    extra["embedded_credentials"] = credentials
    database.encrypted_extra = json.dumps(extra)

    assert database.get_embedded_fallback_credentials() is None


@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=True, EMBEDDED_SUPERSET=True)
def test_guest_username_from_the_token_never_reaches_the_connection(
    mocker: MockerFixture,
) -> None:
    """
    Test that the guest token's own username claim cannot become the connection
    identity.

    Whoever mints the guest token controls its `username`. If the fallback path went
    through impersonation, that claim would be used to connect -- so a token minted
    with `ACCOUNTADMIN` would try to connect as `ACCOUNTADMIN`.
    """
    create_engine_mock = mocker.patch(
        "superset.models.core.create_engine",
        return_value=create_engine("sqlite://"),
    )
    _become_guest(mocker, username="ACCOUNTADMIN")
    _stub_driver_dependent_uri_validation(mocker)

    _embedded_snowflake_database()._get_sqla_engine(nullpool=False)

    url = create_engine_mock.call_args[0][0]
    assert url.username == "embedded_svc"
    assert "ACCOUNTADMIN" not in url.render_as_string(hide_password=False)


@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=True, EMBEDDED_SUPERSET=True)
def test_connection_mutator_receives_the_embedded_connection_identity(
    mocker: MockerFixture,
) -> None:
    """A username-forwarding hook must retain the configured guest identity."""
    from flask import current_app

    create_engine_mock = mocker.patch(
        "superset.models.core.create_engine",
        return_value=create_engine("sqlite://"),
    )
    _become_guest(mocker, username="ACCOUNTADMIN")
    _stub_driver_dependent_uri_validation(mocker)
    mutator = mocker.Mock(
        side_effect=lambda url, kwargs, username, security_manager, source: (
            url.set(username=username),
            kwargs,
        )
    )
    mocker.patch.dict(current_app.config, {"DB_CONNECTION_MUTATOR": mutator})

    _embedded_snowflake_database()._get_sqla_engine(nullpool=False)

    assert mutator.call_args.args[2] == "embedded_svc"
    assert create_engine_mock.call_args.args[0].username == "embedded_svc"


@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=True, EMBEDDED_SUPERSET=True)
def test_embedded_fallback_credential_is_not_used_for_a_logged_in_user(
    mocker: MockerFixture,
) -> None:
    """
    Test that a logged-in user on the same connection never sees the credential.
    """
    create_engine_mock = mocker.patch(
        "superset.models.core.create_engine",
        return_value=create_engine("sqlite://"),
    )
    mocker.patch(
        "superset.models.core.security_manager.get_current_guest_user_if_guest",
        return_value=None,
    )
    mocker.patch("superset.models.core.get_username", return_value="alice")
    _stub_driver_dependent_uri_validation(mocker)

    _embedded_snowflake_database()._get_sqla_engine(nullpool=False)

    rendered = create_engine_mock.call_args[0][0].render_as_string(hide_password=False)
    assert "embedded_svc" not in rendered
    assert "embedded_pw" not in rendered


@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=True, EMBEDDED_SUPERSET=True)
def test_guest_and_admin_do_not_share_an_engine_cache_entry(
    mocker: MockerFixture,
) -> None:
    """
    Test that a guest and a logged-in user get distinct engines for one connection.

    The engine cache is keyed on (database id, rendered URL, engine kwargs) with no
    user component. Putting the fallback credential on the URL -- rather than into
    `connect_args` -- is what keeps the two principals apart; routing it through
    `connect_args` would reach the key only via `repr()` of a nested dict.
    """
    from superset.models.core import _ENGINE_CACHE

    mocker.patch(
        "superset.models.core.create_engine",
        side_effect=lambda *a, **kw: create_engine("sqlite://"),
    )
    _ENGINE_CACHE.clear()
    _stub_driver_dependent_uri_validation(mocker)

    database = _embedded_snowflake_database()
    database.id = 1

    guest_patch = mocker.patch(
        "superset.models.core.security_manager.get_current_guest_user_if_guest"
    )
    mocker.patch("superset.models.core.get_username", return_value="alice")

    _become_guest(mocker)
    database._get_sqla_engine(nullpool=False)

    guest_patch.return_value = None
    mocker.patch(
        "superset.models.core.security_manager.get_current_guest_user_if_guest",
        return_value=None,
    )
    database._get_sqla_engine(nullpool=False)

    urls = {key[1] for key in _ENGINE_CACHE}
    assert len(_ENGINE_CACHE) == 2, _ENGINE_CACHE
    assert any("embedded_svc" in url for url in urls)
    assert any("svc_user" in url for url in urls)
    _ENGINE_CACHE.clear()


@pytest.mark.parametrize(
    "username,password",
    [("embedded_svc", ""), ("", "embedded_pw"), ("", "")],
)
@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=True, EMBEDDED_SUPERSET=True)
def test_a_half_filled_embedded_credential_is_ignored(
    mocker: MockerFixture,
    username: str,
    password: str,
) -> None:
    """
    Test that an incomplete credential is ignored rather than half-applied.
    """
    _become_guest(mocker)

    database = _embedded_snowflake_database(username=username, password=password)

    assert database.get_embedded_fallback_credentials() is None


@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=False, EMBEDDED_SUPERSET=True)
def test_embedded_fallback_credential_requires_its_feature_flag(
    mocker: MockerFixture,
) -> None:
    """
    Test that the kill switch works on an otherwise fully configured connection.
    """
    _become_guest(mocker)

    assert _embedded_snowflake_database().get_embedded_fallback_credentials() is None


@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=True, EMBEDDED_SUPERSET=False)
def test_embedded_fallback_credential_requires_embedded_superset(
    mocker: MockerFixture,
) -> None:
    """
    Test that the credential is unreachable when embedding itself is disabled.

    `get_current_guest_user_if_guest` is a bare isinstance check with no flag behind
    it, so this is checked explicitly rather than inherited.
    """
    _become_guest(mocker)

    assert _embedded_snowflake_database().get_embedded_fallback_credentials() is None


@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=True, EMBEDDED_SUPERSET=True)
def test_embedded_fallback_credential_requires_an_oauth2_connection(
    mocker: MockerFixture,
) -> None:
    """
    Test that an ordinary connection does not grow a second identity.

    Without this condition a plain username/password Snowflake connection with the
    field filled in would silently route guests elsewhere, which is wider than the
    feature's purpose: a fallback for the per-user OAuth2 flow.
    """
    from superset.models.core import Database

    _become_guest(mocker)
    mocker.patch.dict(current_app.config, {"DATABASE_OAUTH2_CLIENTS": {}})

    database = Database(
        database_name="snowflake_db",
        sqlalchemy_uri="snowflake://svc_user:svc_pass@xy12345/ANALYTICS_DB",
        impersonate_user=True,
        encrypted_extra=json.dumps(
            {
                "embedded_credentials": {
                    "username": "embedded_svc",
                    "password": "embedded_pw",
                }
            }
        ),
    )

    assert database.get_embedded_fallback_credentials() is None

    # Supplying only the missing OAuth2 client makes this connection eligible.
    database.encrypted_extra = _embedded_snowflake_database().encrypted_extra
    assert database.get_embedded_fallback_credentials() == {
        "username": "embedded_svc",
        "password": "embedded_pw",
    }


@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=True, EMBEDDED_SUPERSET=True)
def test_embedded_fallback_credential_requires_engine_opt_in(
    mocker: MockerFixture,
) -> None:
    """
    Test that an engine which has not opted in ignores the credential.
    """
    from superset.models.core import Database

    _become_guest(mocker)

    database = Database(
        database_name="pg_db",
        sqlalchemy_uri="postgresql://svc_user:svc_pass@localhost/db",
        impersonate_user=True,
        encrypted_extra=json.dumps(
            {
                "oauth2_client_info": {
                    "id": "client-id",
                    "secret": "client-secret",
                    "scope": "refresh_token",
                    "authorization_request_uri": "https://oauth.example/authorize",
                    "token_request_uri": "https://oauth.example/token",
                },
                "embedded_credentials": {
                    "username": "embedded_svc",
                    "password": "embedded_pw",
                },
            }
        ),
    )

    assert not database.db_engine_spec.supports_embedded_credential_fallback
    assert database.get_embedded_fallback_credentials() is None

    # The engine opt-in is the only condition preventing fallback here.
    mocker.patch.object(
        database.db_engine_spec, "supports_embedded_credential_fallback", True
    )
    assert database.get_embedded_fallback_credentials() == {
        "username": "embedded_svc",
        "password": "embedded_pw",
    }


@pytest.mark.parametrize(
    "username,password",
    [("embedded_svc", ""), ("", "embedded_pw"), ("", "")],
)
@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=True, EMBEDDED_SUPERSET=True)
def test_a_guest_is_refused_rather_than_run_on_the_base_credential(
    mocker: MockerFixture,
    username: str,
    password: str,
) -> None:
    """
    Test that a guest with no applicable credential cannot reach the base one.

    Falling through to the connection URL's own username and password is the
    failure this feature exists to prevent: the embedded viewer would silently
    query as whatever service account the connection was built with. Neither the
    viewer nor the dashboard author can see that, so it is refused instead.
    """
    from superset.exceptions import SupersetErrorException

    create_engine_mock = mocker.patch("superset.models.core.create_engine")
    _become_guest(mocker)
    _stub_driver_dependent_uri_validation(mocker)

    database = _embedded_snowflake_database(username=username, password=password)

    log_warning = mocker.patch("superset.models.core.logger.warning")
    with pytest.raises(SupersetErrorException) as excinfo:
        database._get_sqla_engine(nullpool=False)

    assert excinfo.value.error.error_type == (
        SupersetErrorType.DATABASE_SECURITY_ACCESS_ERROR
    )
    # A configuration problem, so monitoring must not count it as a server fault.
    assert excinfo.value.status == 400
    create_engine_mock.assert_not_called()
    # The fix is for the administrator, so it goes to the server log.
    reason = log_warning.call_args[0][-1]
    assert "Embedded guest credentials" in reason


@pytest.mark.parametrize("global_client", [False, True])
@pytest.mark.parametrize("has_credentials", [False, True])
@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=True, EMBEDDED_SUPERSET=True)
def test_embedded_fallback_does_not_change_service_account_connections(
    mocker: MockerFixture, global_client: bool, has_credentials: bool
) -> None:
    """OAuth2 client configuration alone must not change a service-account query."""
    create_engine_mock = mocker.patch(
        "superset.models.core.create_engine", return_value=create_engine("sqlite://")
    )
    _become_guest(mocker)
    _stub_driver_dependent_uri_validation(mocker)

    database = (
        _embedded_snowflake_database()
        if has_credentials
        else _embedded_snowflake_database(username="", password="")
    )
    database.impersonate_user = False
    extra = database.get_encrypted_extra()
    client = extra.pop("oauth2_client_info")
    mocker.patch.dict(
        current_app.config,
        {"DATABASE_OAUTH2_CLIENTS": {"Snowflake": client} if global_client else {}},
    )
    if global_client:
        database.encrypted_extra = json.dumps(extra)

    assert not database.embedded_fallback_applies()
    assert database.get_embedded_fallback_credentials() is None
    database._get_sqla_engine(nullpool=False)
    url = create_engine_mock.call_args[0][0]
    assert url.username == "svc_user"
    assert url.password == "svc_pass"  # noqa: S105


@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=False, EMBEDDED_SUPERSET=True)
def test_a_guest_is_not_refused_when_the_feature_flag_is_off(
    mocker: MockerFixture,
) -> None:
    """
    Test that the refusal is scoped to deployments that opted in.

    The flag is the whole opt-in: a deployment that has not turned it on keeps its
    existing behaviour, including on connections this feature would otherwise have
    an opinion about.
    """
    create_engine_mock = mocker.patch(
        "superset.models.core.create_engine",
        return_value=create_engine("sqlite://"),
    )
    _become_guest(mocker)
    _stub_driver_dependent_uri_validation(mocker)

    _embedded_snowflake_database(username="", password="")._get_sqla_engine(
        nullpool=False
    )

    create_engine_mock.assert_called_once()


@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=True, EMBEDDED_SUPERSET=True)
def test_a_logged_in_user_is_not_refused_when_no_credential_is_configured(
    mocker: MockerFixture,
) -> None:
    """
    Test that the refusal applies to embedded guests only.

    A logged-in user on an OAuth2 connection has their own per-user token path and
    must keep it, whether or not a guest credential happens to be configured.
    """
    create_engine_mock = mocker.patch(
        "superset.models.core.create_engine",
        return_value=create_engine("sqlite://"),
    )
    mocker.patch(
        "superset.models.core.security_manager.get_current_guest_user_if_guest",
        return_value=None,
    )
    _stub_driver_dependent_uri_validation(mocker)

    _embedded_snowflake_database(username="", password="")._get_sqla_engine(
        nullpool=False
    )

    create_engine_mock.assert_called_once()


@pytest.mark.parametrize(
    "credentials",
    [
        {"username": "embedded_svc", "auth_method": "keypair"},
        {"auth_method": "keypair", "privatekey_body": "PEM"},
        {"username": "embedded_svc", "auth_method": "unknown", "password": "pw"},
    ],
)
@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=True, EMBEDDED_SUPERSET=True)
def test_a_guest_is_refused_for_an_incomplete_keypair_too(
    mocker: MockerFixture,
    credentials: dict[str, str],
) -> None:
    """
    Test that the refusal covers every auth method, not just passwords.

    An incomplete key pair -- or an auth method this version does not know -- is
    ignored by the gate exactly as a half-filled password is, so it must reach the
    same refusal rather than quietly connecting as the URL's own user.
    """
    from superset.exceptions import SupersetErrorException

    create_engine_mock = mocker.patch("superset.models.core.create_engine")
    _become_guest(mocker)
    _stub_driver_dependent_uri_validation(mocker)

    database = _embedded_snowflake_database()
    extra = database.get_encrypted_extra()
    extra["embedded_credentials"] = credentials
    database.encrypted_extra = json.dumps(extra)

    with pytest.raises(SupersetErrorException):
        database._get_sqla_engine(nullpool=False)

    create_engine_mock.assert_not_called()


@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=True, EMBEDDED_SUPERSET=True)
def test_an_engine_spec_can_change_how_the_credential_is_applied(
    mocker: MockerFixture,
) -> None:
    """
    Test that applying the credential is the engine spec's decision, not the model's.

    `Database._get_sqla_engine` owns *when* a fallback credential may be used and
    delegates *how* it reaches the driver. That split is what lets an engine whose
    driver does not take a username and password on the SQLAlchemy URL support the
    fallback without the model learning anything about it -- and what keeps a
    downstream fork's delta inside its own engine spec.
    """
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec

    class CustomSnowflakeEngineSpec(SnowflakeEngineSpec):
        @classmethod
        def apply_embedded_credentials(
            cls,
            database: Database,
            credentials: dict[str, str],
            url: URL,
            engine_kwargs: dict[str, Any],
        ) -> tuple[URL, dict[str, Any]]:
            engine_kwargs.setdefault("connect_args", {})["token"] = credentials[
                "password"
            ]
            return (
                URL.create(
                    drivername=url.drivername,
                    username="custom_svc",
                    host=url.host,
                    database=url.database,
                    query=url.query,
                ),
                engine_kwargs,
            )

    create_engine_mock = mocker.patch(
        "superset.models.core.create_engine",
        return_value=create_engine("sqlite://"),
    )
    _become_guest(mocker)
    _stub_driver_dependent_uri_validation(mocker)

    database = _embedded_snowflake_database()
    database.get_db_engine_spec = mocker.MagicMock(
        return_value=CustomSnowflakeEngineSpec
    )

    database._get_sqla_engine(nullpool=False)

    url = create_engine_mock.call_args[0][0]
    engine_kwargs = create_engine_mock.call_args[1]
    assert url.username == "custom_svc"
    assert url.password is None
    assert engine_kwargs["connect_args"]["token"] == "embedded_pw"  # noqa: S105
    # Still the fallback arm, not impersonation: the override replaces how the
    # credential is applied, not the decision to skip the OAuth2 authenticator.
    assert "authenticator" not in url.query


@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=True, EMBEDDED_SUPERSET=True)
def test_an_engine_spec_can_change_what_counts_as_a_credential(
    mocker: MockerFixture,
) -> None:
    """
    Test that the credential's shape belongs to the engine spec too.

    The canonical rule accepts a password or a PEM key pair, which covers the engines
    in this repository. An engine whose driver authenticates some other way overrides
    `validate_embedded_credentials` instead of widening the rule for everyone.
    """
    from superset.databases.utils import validated_embedded_credentials
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec

    class TokenCredentialEngineSpec(SnowflakeEngineSpec):
        @classmethod
        def validate_embedded_credentials(
            cls, credentials: Any
        ) -> dict[str, str] | None:
            if isinstance(credentials, dict) and credentials.get("token"):
                return {
                    "username": credentials["username"],
                    "token": credentials["token"],
                }
            return None

    _become_guest(mocker)

    credentials = {"username": "embedded_svc", "token": "t0ken"}
    database = _embedded_snowflake_database()
    extra = database.get_encrypted_extra()
    extra["embedded_credentials"] = credentials
    database.encrypted_extra = json.dumps(extra)

    # The canonical rule rejects this shape, so the gate alone cannot be what
    # accepts it.
    assert validated_embedded_credentials(credentials) is None

    database.get_db_engine_spec = mocker.MagicMock(
        return_value=TokenCredentialEngineSpec
    )

    assert database.get_embedded_fallback_credentials() == credentials


@pytest.mark.parametrize("global_client", [False, True])
@pytest.mark.parametrize("request_context", [False, True])
@pytest.mark.parametrize("auth_method", ["password", "keypair"])
@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=True, EMBEDDED_SUPERSET=True)
def test_restored_embedded_guest_uses_fallback_with_or_without_request_context(
    mocker: MockerFixture, global_client: bool, request_context: bool, auth_method: str
) -> None:
    """A restored async guest must use the same identity as a synchronous guest."""
    from flask import has_request_context

    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec
    from superset.security.guest_token import GuestToken, GuestUser
    from superset.utils.core import override_user

    token: GuestToken = {
        "user": {"username": "ACCOUNTADMIN"},
        "resources": [],
        "rls_rules": [],
        "iat": 0,
        "exp": 1,
    }
    guest = GuestUser(token=token, roles=[])
    database = _embedded_snowflake_database()
    extra = database.get_encrypted_extra()
    client = extra.pop("oauth2_client_info")
    if not global_client:
        extra["oauth2_client_info"] = client
    if auth_method == "keypair":
        extra["embedded_credentials"] = {
            "username": "embedded_svc",
            "auth_method": "keypair",
            "privatekey_body": "PEM",
        }
        mocker.patch.object(
            SnowflakeEngineSpec, "_load_private_key", return_value=b"guest-key"
        )
    database.encrypted_extra = json.dumps(extra)
    mocker.patch.dict(
        current_app.config,
        {
            "DATABASE_OAUTH2_CLIENTS": {"Snowflake": client} if global_client else {},
            "DATABASE_OAUTH2_REDIRECT_URI": None,
            "SERVER_NAME": None,
        },
    )
    _stub_driver_dependent_uri_validation(mocker)
    create_engine_mock = mocker.patch(
        "superset.models.core.create_engine", return_value=create_engine("sqlite://")
    )
    context = (
        current_app.test_request_context("/dashboard/")
        if request_context
        else nullcontext()
    )
    with current_app.app_context(), context, override_user(guest):
        assert has_request_context() == request_context
        assert SnowflakeEngineSpec.is_oauth2_enabled() == (
            global_client and request_context
        )
        database._get_sqla_engine(nullpool=False)

    url = create_engine_mock.call_args[0][0]
    connect_args = create_engine_mock.call_args[1]["connect_args"]
    assert url.username == "embedded_svc"
    assert "authenticator" not in url.query
    assert "authenticator" not in connect_args
    if auth_method == "keypair":
        assert url.password is None
        assert connect_args["private_key"] == b"guest-key"
    else:
        assert url.password == "embedded_pw"  # noqa: S105


@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=True, EMBEDDED_SUPERSET=True)
def test_async_embedded_guest_without_credentials_is_refused(
    mocker: MockerFixture,
) -> None:
    """A globally configured async connection cannot fall back to its base user."""
    from superset.exceptions import SupersetErrorException

    database = _embedded_snowflake_database(username="", password="")
    extra = database.get_encrypted_extra()
    client = extra.pop("oauth2_client_info")
    database.encrypted_extra = json.dumps(extra)
    mocker.patch.dict(
        current_app.config, {"DATABASE_OAUTH2_CLIENTS": {"Snowflake": client}}
    )
    _become_guest(mocker)
    _stub_driver_dependent_uri_validation(mocker)
    create_engine_mock = mocker.patch("superset.models.core.create_engine")
    with pytest.raises(SupersetErrorException) as excinfo:
        database._get_sqla_engine(nullpool=False)
    assert (
        excinfo.value.error.error_type
        == SupersetErrorType.DATABASE_SECURITY_ACCESS_ERROR
    )
    create_engine_mock.assert_not_called()


def _promoted_snowflake_database(credential_survived: bool) -> "Database":
    """
    A connection as dashboard/chart import leaves it.

    Bundles do not carry ``encrypted_extra``, so the copy keeps "Impersonate logged
    in user" but loses its OAuth2 client and, usually, the embedded credential.
    """
    database = _embedded_snowflake_database()
    extra = database.get_encrypted_extra()
    extra.pop("oauth2_client_info")
    if not credential_survived:
        extra.pop("embedded_credentials")
    database.encrypted_extra = json.dumps(extra)
    return database


@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=True, EMBEDDED_SUPERSET=True)
def test_a_guest_on_an_incomplete_oauth2_client_is_refused(
    mocker: MockerFixture,
) -> None:
    """An incomplete client gets the refusal, not `get_oauth2_config()`'s raise."""
    from superset.exceptions import SupersetErrorException

    mocker.patch("superset.models.core.create_engine")
    mocker.patch.dict(current_app.config, {"DATABASE_OAUTH2_CLIENTS": {}})
    _become_guest(mocker)
    _stub_driver_dependent_uri_validation(mocker)
    database = _promoted_snowflake_database(credential_survived=False)
    database.encrypted_extra = json.dumps({"oauth2_client_info": {"id": "client"}})

    with pytest.raises(SupersetErrorException) as excinfo:
        database._get_sqla_engine(nullpool=False)

    assert excinfo.value.status == 400


@pytest.mark.parametrize("credential_survived", [False, True])
@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=True, EMBEDDED_SUPERSET=True)
def test_a_guest_on_a_promoted_connection_is_refused_with_an_actionable_message(
    mocker: MockerFixture, credential_survived: bool
) -> None:
    """
    A guest on an impersonating connection with no OAuth2 client is refused.

    Serving them through impersonation would run on whatever identity the engine
    derives from the URL -- for Snowflake, the base account -- with no error or
    warning.
    """
    from superset.exceptions import SupersetErrorException

    create_engine_mock = mocker.patch("superset.models.core.create_engine")
    mocker.patch.dict(current_app.config, {"DATABASE_OAUTH2_CLIENTS": {}})
    _become_guest(mocker)
    _stub_driver_dependent_uri_validation(mocker)
    database = _promoted_snowflake_database(credential_survived)

    assert database.embedded_guest_missing_oauth2_client()
    assert not database.embedded_fallback_applies()
    log_warning = mocker.patch("superset.models.core.logger.warning")
    with pytest.raises(SupersetErrorException) as excinfo:
        database._get_sqla_engine(nullpool=False)

    assert excinfo.value.error.error_type == (
        SupersetErrorType.DATABASE_SECURITY_ACCESS_ERROR
    )
    assert excinfo.value.status == 400
    create_engine_mock.assert_not_called()

    # The administrator is told both ways to fix the connection.
    log_warning.assert_called_once()
    args = log_warning.call_args[0]
    assert args[1:3] == (database.database_name, database.id)
    reason = args[-1]
    assert 'turn off "Impersonate logged in user"' in reason
    assert "OAuth2 client information" in reason
    assert "DATABASE_OAUTH2_CLIENTS" in reason
    assert "add embedded guest credentials" in reason


@pytest.mark.parametrize("missing", ["oauth2_client", "embedded_credentials"])
@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=True, EMBEDDED_SUPERSET=True)
def test_a_refused_guest_sees_a_message_that_names_nothing_about_the_connection(
    mocker: MockerFixture, missing: str
) -> None:
    """
    The refusal reaches the embedded viewer intact, and says nothing sensitive.

    Guest error responses are redacted to a generic "An error occurred while
    fetching the data." unless the error type is one Superset authors itself, so
    the refusal uses an allowlisted type with a fixed message. That message must
    not name the connection, its engine, its authentication or its accounts.
    """
    from superset.exceptions import SupersetErrorException
    from superset.utils.error_sanitization import sanitize_superset_error

    mocker.patch("superset.models.core.create_engine")
    mocker.patch.dict(current_app.config, {"DATABASE_OAUTH2_CLIENTS": {}})
    _become_guest(mocker)
    _stub_driver_dependent_uri_validation(mocker)
    if missing == "oauth2_client":
        database = _promoted_snowflake_database(credential_survived=False)
    else:
        database = _embedded_snowflake_database(username="", password="")

    with pytest.raises(SupersetErrorException) as excinfo:
        database._get_sqla_engine(nullpool=False)

    error = excinfo.value.error
    assert sanitize_superset_error(error, required=True) is error
    assert "isn't set up for embedded dashboards" in error.message
    for detail in (
        database.database_name,
        "Snowflake",
        "OAuth2",
        "Impersonate",
        "svc_user",
        "xy12345",
        "ANALYST",
        "COMPUTE_WH",
        "credential",
    ):
        assert detail.lower() not in error.message.lower()


@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=True, EMBEDDED_SUPERSET=True)
def test_a_logged_in_user_on_a_promoted_connection_is_not_refused(
    mocker: MockerFixture,
) -> None:
    """The refusal is for embedded guests; logged-in users keep impersonation."""
    create_engine_mock = mocker.patch(
        "superset.models.core.create_engine", return_value=create_engine("sqlite://")
    )
    mocker.patch.dict(current_app.config, {"DATABASE_OAUTH2_CLIENTS": {}})
    mocker.patch(
        "superset.models.core.security_manager.get_current_guest_user_if_guest",
        return_value=None,
    )
    _stub_driver_dependent_uri_validation(mocker)
    database = _promoted_snowflake_database(credential_survived=False)

    assert not database.embedded_guest_missing_oauth2_client()
    database._get_sqla_engine(nullpool=False)

    create_engine_mock.assert_called_once()


@pytest.mark.parametrize(
    "condition", ["impersonation_off", "flag_off", "engine_not_opted_in"]
)
def test_the_promoted_connection_refusal_needs_every_condition(
    mocker: MockerFixture, condition: str
) -> None:
    """
    Without any one condition the guest is not refused on this ground.

    Impersonation off is an ordinary service-account connection; with the flag or
    the engine opt-in off, the deployment never asked for this behaviour.
    """
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec

    flags = {"EMBEDDED_CREDENTIAL_FALLBACK": condition != "flag_off"}
    mocker.patch(
        "superset.models.core.is_feature_enabled",
        side_effect=lambda name: flags.get(name, True),
    )
    mocker.patch.object(
        SnowflakeEngineSpec,
        "supports_embedded_credential_fallback",
        condition != "engine_not_opted_in",
    )
    mocker.patch.dict(current_app.config, {"DATABASE_OAUTH2_CLIENTS": {}})
    _become_guest(mocker)
    database = _promoted_snowflake_database(credential_survived=False)
    database.impersonate_user = condition != "impersonation_off"

    assert not database.embedded_guest_missing_oauth2_client()


@pytest.mark.parametrize(
    "sqlalchemy_uri",
    ["postgresql://user:pass@host/db", "mysql://user:pass@host/db"],
)
def test_superset_owned_secure_extra_never_reaches_the_driver(
    sqlalchemy_uri: str,
) -> None:
    """
    Test that `oauth2_client_info` and `embedded_credentials` are never passed to
    `create_engine`, whatever the engine's own handler copies across.

    Engines like Postgres copy all of `encrypted_extra` into the engine kwargs, so
    a connection switched to them from Snowflake used to fail every connect with
    a `TypeError` -- a 500 on the very save that switched it.
    """
    database = Database(
        database_name="switched",
        sqlalchemy_uri=sqlalchemy_uri,
        encrypted_extra=json.dumps(
            {
                "oauth2_client_info": {"id": "client", "secret": "s3cret"},
                "embedded_credentials": {"username": "u", "password": "p"},
                "sslmode": "require",
            }
        ),
    )
    params: dict[str, Any] = {}

    database.update_params_from_encrypted_extra(params)

    assert "oauth2_client_info" not in params
    assert "embedded_credentials" not in params
    assert params.get("sslmode") == "require"


@pytest.mark.parametrize("guest", [True, False])
@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=True, EMBEDDED_SUPERSET=True)
def test_a_rejected_fallback_credential_is_logged_for_admins(
    mocker: MockerFixture, guest: bool
) -> None:
    """
    Test that only a guest's fallback engine logs a rejected sign-in.

    Viewers only see a generic error, so the log is how an administrator finds a
    wrong password or key. It names the connection and the exception class, never
    the driver's message, which can carry the username.
    """
    mocker.patch("superset.models.core._ENGINE_CACHE", {})
    mocker.patch(
        "superset.models.core.create_engine",
        return_value=create_engine("sqlite:////nonexistent/dir/embedded.db"),
    )
    if guest:
        _become_guest(mocker)
    _stub_driver_dependent_uri_validation(mocker)
    warning = mocker.patch("superset.models.core.logger.warning")

    engine = _embedded_snowflake_database()._get_sqla_engine(nullpool=True)
    with pytest.raises(sqlalchemy.exc.OperationalError):
        engine.connect()

    rejections = [call for call in warning.call_args_list if "rejected" in call.args[0]]
    if guest:
        assert len(rejections) == 1
        assert rejections[0].args[3] == "OperationalError"
        rendered = rejections[0].args[0] % rejections[0].args[1:]
        assert "embedded_pw" not in rendered
        assert "embedded_svc" not in rendered
    else:
        assert rejections == []


@pytest.mark.parametrize("guest", [True, False])
@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=True, EMBEDDED_SUPERSET=True)
def test_a_rejected_fallback_credential_is_logged_on_the_raw_connection_path(
    mocker: MockerFixture, guest: bool
) -> None:
    """
    Chart data on a physical table connects through ``get_raw_connection``.
    SQLAlchemy 2 doesn't dispatch ``handle_error`` for a failed
    ``raw_connection()``, so that path must log the rejection itself, once.
    """
    mocker.patch("superset.models.core._ENGINE_CACHE", {})
    mocker.patch(
        "superset.models.core.create_engine",
        return_value=create_engine("sqlite:////nonexistent/dir/embedded.db"),
    )
    if guest:
        _become_guest(mocker)
    _stub_driver_dependent_uri_validation(mocker)
    warning = mocker.patch("superset.models.core.logger.warning")

    with pytest.raises(Exception, match="unable to open database file"):
        with _embedded_snowflake_database().get_raw_connection():
            pass

    rejections = [call for call in warning.call_args_list if "rejected" in call.args[0]]
    if guest:
        assert len(rejections) == 1
        assert rejections[0].args[1] == "snowflake_db"
        assert rejections[0].args[3] == "OperationalError"
    else:
        assert rejections == []


def _encrypted_pem(passphrase: str) -> str:
    """A freshly generated RSA private key, PEM-encoded under ``passphrase``."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    return (
        rsa.generate_private_key(public_exponent=65537, key_size=2048)
        .private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.BestAvailableEncryption(passphrase.encode()),
        )
        .decode()
    )


@pytest.mark.parametrize(
    "body, passphrase, exception",
    [
        ("right", "wrong-passphrase", "ValueError"),
        ("right", "", "TypeError"),
        ("not a PEM key", "right-passphrase", "ValueError"),
    ],
)
@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=True, EMBEDDED_SUPERSET=True)
def test_an_unreadable_embedded_key_is_refused_like_a_rejected_sign_in(
    mocker: MockerFixture, body: str, passphrase: str, exception: str
) -> None:
    """
    A key pair is decoded before any engine exists, so its failure never reaches
    the engine's ``handle_error`` listener. The engine spec refuses the
    guest itself: logged once for administrators, naming only the error's class,
    and a handled 400 with the fixed embedded refusal message -- not a 500.
    """
    from superset.exceptions import SupersetErrorException
    from superset.utils.error_sanitization import (
        GENERIC_ERROR_MESSAGE,
        sanitize_superset_error,
    )

    pem = _encrypted_pem("right-passphrase") if body == "right" else body
    database = _embedded_snowflake_database()
    extra = database.get_encrypted_extra()
    extra["embedded_credentials"] = {
        "username": "embedded_svc",
        "auth_method": "keypair",
        "privatekey_body": pem,
        "privatekey_pass": passphrase,
    }
    database.encrypted_extra = json.dumps(extra)
    database.id = 12

    mocker.patch("superset.models.core._ENGINE_CACHE", {})
    create_engine_mock = mocker.patch("superset.models.core.create_engine")
    _become_guest(mocker)
    _stub_driver_dependent_uri_validation(mocker)
    warning = mocker.patch("superset.models.core.logger.warning")

    with pytest.raises(SupersetErrorException) as excinfo:
        database._get_sqla_engine(nullpool=True)

    assert excinfo.value.status == 400
    assert excinfo.value.error.error_type == (
        SupersetErrorType.DATABASE_SECURITY_ACCESS_ERROR
    )
    # An error type Superset authors survives redaction with its fixed message.
    sanitized = sanitize_superset_error(excinfo.value.error, required=True).message
    assert sanitized == excinfo.value.error.message
    assert sanitized != str(GENERIC_ERROR_MESSAGE)
    create_engine_mock.assert_not_called()

    # Logged once, by the engine spec's refusal, naming only the error's class.
    refusals = [call for call in warning.call_args_list if "Refused" in call.args[0]]
    assert len(refusals) == 1
    assert refusals[0].args[1:3] == ("snowflake_db", 12)
    assert f"({exception})" in refusals[0].args[3]
    assert not [call for call in warning.call_args_list if "rejected" in call.args[0]]
    rendered = refusals[0].args[0] % refusals[0].args[1:]
    for secret in (pem, passphrase, "embedded_svc"):
        if secret:
            assert secret not in rendered
            assert secret not in str(excinfo.value.error.message)


def test_a_rejection_reported_by_two_paths_is_logged_once(
    mocker: MockerFixture,
) -> None:
    """The engine event and the raw path can both see one failure; log it once."""
    import sqlite3

    from superset.models.core import _log_embedded_rejection

    warning = mocker.patch("superset.models.core.logger.warning")
    original = sqlite3.OperationalError("unable to open database file")
    wrapped = sqlalchemy.exc.OperationalError("connect", {}, original)

    _log_embedded_rejection(12, "snowflake_db", original, wrapped)
    _log_embedded_rejection(12, "snowflake_db", original)
    _log_embedded_rejection(12, "snowflake_db", wrapped)

    warning.assert_called_once()
    assert warning.call_args.args[3] == "OperationalError"


def test_a_credential_kept_while_the_fallback_was_off_applies_when_it_returns(
    mocker: MockerFixture,
) -> None:
    """
    Turning the fallback off leaves a stored credential
    inert, not deleted, so turning it back on restores it unchanged.
    """
    flags = {"EMBEDDED_CREDENTIAL_FALLBACK": False, "EMBEDDED_SUPERSET": True}
    mocker.patch(
        "superset.models.core.is_feature_enabled",
        side_effect=lambda name: flags.get(name, False),
    )
    _become_guest(mocker)
    database = _embedded_snowflake_database()

    assert database.get_embedded_fallback_credentials() is None

    flags["EMBEDDED_CREDENTIAL_FALLBACK"] = True

    assert database.get_embedded_fallback_credentials() == {
        "username": "embedded_svc",
        "password": "embedded_pw",
    }


@pytest.mark.parametrize(
    "blank",
    [
        pytest.param({"id": "", "secret": ""}, id="blank-id-and-secret"),
        pytest.param({"secret": "   "}, id="whitespace-secret"),
        pytest.param({"id": ""}, id="blank-id"),
    ],
)
@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=True, EMBEDDED_SUPERSET=True)
def test_a_blank_oauth2_client_does_not_open_the_embedded_gate(
    mocker: MockerFixture, blank: dict[str, str]
) -> None:
    """
    An OAuth2 client block with a blank id or secret is no client. The
    fallback credential must not apply, and the guest gets the "no OAuth2 client
    information" refusal rather than the one that points the administrator at a
    missing embedded credential.
    """
    from superset.exceptions import SupersetErrorException

    create_engine_mock = mocker.patch("superset.models.core.create_engine")
    mocker.patch.dict(current_app.config, {"DATABASE_OAUTH2_CLIENTS": {}})
    _become_guest(mocker)
    _stub_driver_dependent_uri_validation(mocker)
    database = _embedded_snowflake_database()
    extra = database.get_encrypted_extra()
    extra["oauth2_client_info"].update(blank)
    database.encrypted_extra = json.dumps(extra)

    assert not database.embedded_fallback_applies()
    assert database.get_embedded_fallback_credentials() is None
    assert database.embedded_guest_missing_oauth2_client()
    log_warning = mocker.patch("superset.models.core.logger.warning")
    with pytest.raises(SupersetErrorException) as excinfo:
        database._get_sqla_engine(nullpool=False)

    assert excinfo.value.error.error_type == (
        SupersetErrorType.DATABASE_SECURITY_ACCESS_ERROR
    )
    # The viewer's message is fixed; the reason goes to the server log.
    reason = log_warning.call_args[0][-1]
    assert "no usable OAuth2 client information" in reason
    assert "no complete embedded guest credential" not in reason
    create_engine_mock.assert_not_called()


@pytest.mark.parametrize(
    "client_info, configured",
    [
        ({"id": "client", "secret": "secret"}, True),
        ({"id": "client", "secret": "XXXXXXXXXX"}, True),
        ({"id": "client", "secret": ""}, False),
        ({"id": " ", "secret": "secret"}, False),
        ({"id": "client"}, False),
        ({"id": "client", "secret": None}, False),
        ({}, False),
        (None, False),
        ("client", False),
    ],
)
def test_oauth2_client_info_configured(client_info: Any, configured: bool) -> None:
    from superset.utils.oauth2 import oauth2_client_info_configured

    assert oauth2_client_info_configured(client_info) is configured


def test_compile_sqla_query_offset_before_limit_for_trino(
    mocker: MockerFixture,
) -> None:
    """
    ``compile_sqla_query`` must emit OFFSET before LIMIT for Trino/Presto even
    when the underlying SQLAlchemy driver compiles paginated queries in the
    ANSI ``LIMIT ... OFFSET`` order (as PyHive's Presto/Trino dialects do).

    We drive a Trino ``Database`` but back it with a SQLite engine, whose
    dialect emits ANSI ordering — standing in for a driver that lacks the
    OFFSET-before-LIMIT override. The fix must reorder the compiled SQL so it
    is valid Trino.
    """
    from contextlib import contextmanager

    from sqlalchemy import create_engine

    from superset.models.core import Database

    database = Database(
        database_name="trino_db",
        sqlalchemy_uri="trino://user@localhost:8080/catalog",
    )
    # SQLite compiles `LIMIT x OFFSET y` (ANSI order), mimicking PyHive.
    ansi_engine = create_engine("sqlite://")

    @contextmanager
    def _get_engine(catalog=None, schema=None, **kwargs):
        yield ansi_engine

    mocker.patch.object(database, "get_sqla_engine", new=_get_engine)

    # Sanity: the engine spec resolves to Trino, which requires the reorder.
    assert database.db_engine_spec.offset_before_limit is True

    tbl = SqlalchemyTable("t", MetaData(), Column("a", Integer))
    qry = select(tbl.c.a).limit(50).offset(50)

    sql = database.compile_sqla_query(qry)

    upper = sql.upper()
    assert "OFFSET" in upper
    assert "LIMIT" in upper
    assert upper.rfind("OFFSET") < upper.rfind("LIMIT"), (
        f"OFFSET must precede LIMIT for Trino, got: {sql!r}"
    )


@pytest.fixture
def persisted_table(persisted_database: Database, session: Session) -> SqlaTable:
    table = SqlaTable(
        table_name="t",
        database=persisted_database,
        columns=[TableColumn(column_name="a", type="INTEGER")],
    )
    session.add(table)
    session.commit()
    # Drop loaded state so columns and metrics lazy-load, as in a fresh request.
    session.expire_all()
    return table


def test_get_sqla_query_rolls_back_a_failed_flush_at_the_engine_lookup(
    persisted_table: SqlaTable,
    session: Session,
    app_context: None,
) -> None:
    """
    Building a chart query looks up the engine first, and a refreshed OAuth2
    token staged earlier is flushed by that lookup's ORM reads, before any
    guard in ``compile_sqla_query`` or ``get_df``.
    """
    # Load columns and metrics first, so the staged flush cannot land at their
    # lazy load and instead lands at the engine lookup.
    _ = persisted_table.columns, persisted_table.metrics
    _stage_failing_flush(session)

    with pytest.raises(sqlalchemy.exc.IntegrityError):
        persisted_table.get_sqla_query(columns=["a"])

    assert session.is_active
    assert session.query(Database).count() == 1


def test_get_sqla_query_rolls_back_a_failed_flush_at_a_lazy_load(
    persisted_table: SqlaTable,
    session: Session,
    app_context: None,
    mocker: MockerFixture,
) -> None:
    """The flush can also land at the lazy load of unloaded columns/metrics."""
    mocker.patch.object(Database, "get_sqla_engine", return_value=nullcontext())
    mocker.patch(
        "superset.models.helpers.ExploreMixin.get_template_processor",
        return_value=mocker.MagicMock(),
    )
    _stage_failing_flush(session)

    with pytest.raises(sqlalchemy.exc.IntegrityError):
        persisted_table.get_sqla_query(columns=["a"])

    assert session.is_active
    assert session.query(Database).count() == 1


def test_datasource_query_rolls_back_a_failed_flush(
    persisted_table: SqlaTable,
    session: Session,
    app_context: None,
) -> None:
    """The chart-data entry point, ``SqlaTable.query``, leaves a usable session."""
    _stage_failing_flush(session)

    with pytest.raises(sqlalchemy.exc.IntegrityError):
        persisted_table.query({"columns": ["a"], "metrics": [], "is_timeseries": False})

    assert session.is_active
    assert session.query(Database).count() == 1


class _DriverError(Exception):
    """Stand-in for a DB-API driver's base ``Error``."""


class OperationalError(_DriverError):
    """Stand-in for a driver ``OperationalError``, such as pymssql's."""


def _database_whose_connection_close_fails(mocker: MockerFixture) -> Database:
    mock_engine = mocker.MagicMock()
    mock_engine.dialect.dbapi.Error = _DriverError
    mock_engine.raw_connection.return_value.close.side_effect = OperationalError(
        "(10928, b'Resource ID : 1. The request limit for the database is 400 "
        "and has been reached.')"
    )
    mocker.patch.object(Database, "_get_sqla_engine", return_value=mock_engine)
    mocker.patch.object(Database, "db_engine_spec")
    mocker.patch("superset.models.core.sqla.event.listen")
    mocker.patch("superset.models.core.sqla.event.remove")
    return Database(database_name="my_db", sqlalchemy_uri="mssql+pymssql://")


def test_get_raw_connection_wraps_driver_error_on_release(
    app_context: None,
    mocker: MockerFixture,
) -> None:
    """
    A driver error raised while releasing the connection (the pool's rollback on
    a database that has hit its request limit) is a ``SQLAlchemyError``, so
    callers that handle database errors see it.
    """
    database = _database_whose_connection_close_fails(mocker)

    with pytest.raises(sqlalchemy.exc.OperationalError, match="10928"):
        with database.get_raw_connection():
            pass


def test_get_raw_connection_keeps_caller_error_when_release_fails(
    app_context: None,
    mocker: MockerFixture,
) -> None:
    """
    A failure to release the connection must not replace the error that made the
    caller's block fail.
    """
    database = _database_whose_connection_close_fails(mocker)

    with pytest.raises(ValueError, match="query failed"):
        with database.get_raw_connection():
            raise ValueError("query failed")


@pytest.mark.parametrize("entry_point", ["schema", "access"])
@pytest.mark.parametrize("database_state", ["transient", "persistent", "detached"])
def test_transient_query_read_does_not_dirty_database(
    session: Session,
    app_context: None,
    mocker: MockerFixture,
    entry_point: str,
    database_state: str,
) -> None:
    """Read-only schema and access probes must not mutate the query backref."""
    from sqlalchemy import inspect

    from superset import security_manager
    from superset.models.sql_lab import Query

    Database.metadata.create_all(session.get_bind())
    database = Database(database_name="analytic", sqlalchemy_uri="sqlite://")
    if database_state != "transient":
        session.add(database)
        session.flush()
    if database_state == "detached":
        session.expunge(database)
    assert getattr(inspect(database), database_state)
    resolve = mocker.patch.object(
        database, "get_default_schema_for_query", return_value="main"
    )
    mocker.patch.object(security_manager, "can_access_database", return_value=True)
    mocker.patch.object(security_manager, "is_guest_user", return_value=False)

    if entry_point == "schema":
        assert database.resolve_query_default_schema("SELECT 1", None, None) == "main"
        probe = resolve.call_args.args[0]
        assert probe.database is database
        assert inspect(probe).transient
    else:
        security_manager.raise_for_access(database=database, sql="SELECT 1")

    assert database not in session.dirty
    assert not inspect(database).attrs.queries.history.has_changes()
    session.flush()
    assert session.query(Query).count() == 0


@pytest.fixture
def shared_default_schema_cache(
    app_context: None, mocker: MockerFixture
) -> Iterator[Cache]:
    """Isolate the shared schema store from the process-local engine cache."""
    from superset.extensions import cache_manager
    from superset.models.core import _retire_cached_engines

    cache = Cache(config={"CACHE_TYPE": "SimpleCache"})
    cache.init_app(current_app._get_current_object())
    mocker.patch.object(cache_manager, "_cache", cache)
    mocker.patch("superset.models.core.security_manager.find_user", return_value=None)
    mocker.patch("superset.models.core._DEFAULT_SCHEMA_CACHE_FLIGHTS", {}, create=True)
    _retire_cached_engines(987654)
    _retire_cached_engines(987655)
    yield cache
    _retire_cached_engines(987654)
    _retire_cached_engines(987655)
    cache.clear()


@pytest.fixture
def wait_for_default_schema_cache_workers(mocker: MockerFixture) -> Callable[[], None]:
    """Join cache workers before inspecting their best-effort publications."""
    start = mocker.spy(Thread, "start")

    def wait() -> None:
        """Wait for completion, not the request's bounded cache I/O budget."""
        for call in start.call_args_list:
            worker = call.args[0]
            if worker.name == "default-schema-cache":
                worker.join(timeout=10)
                assert not worker.is_alive()

    return wait


@pytest.mark.parametrize("entry_point", ["schema", "query_schema", "search_path"])
def test_default_schema_shared_cache_survives_worker_restart(
    shared_default_schema_cache: Cache, mocker: MockerFixture, entry_point: str
) -> None:
    """A cold dialect reads discovery made by another worker without connecting."""
    from superset.db_engine_specs.base import reuse_discovered_default_schema
    from superset.models.core import _retire_cached_engines

    @reuse_discovered_default_schema()
    def lookup(database: Database) -> str | None:
        """Exercise each base-spec schema entry point used by key collectors."""
        if entry_point == "query_schema":
            return database.resolve_query_default_schema(
                "SELECT * FROM physical", None, None
            )
        if entry_point == "search_path":
            schemas, _ = database.get_search_path(None, ["physical"])
            return schemas[0] if schemas else None
        return database.get_default_schema(None)

    database = Database(id=987654, database_name="analytic", sqlalchemy_uri="sqlite://")
    assert lookup(database) == "main"
    _retire_cached_engines(database.id)
    fresh_database = Database(
        id=database.id, database_name="analytic", sqlalchemy_uri="sqlite://"
    )
    with fresh_database.get_sqla_engine() as engine:
        assert engine.dialect.default_schema_name is None
        connect = mocker.patch.object(
            engine,
            "raw_connection",
            side_effect=ConnectionError("database unreachable"),
        )
    assert lookup(fresh_database) == "main"
    connect.assert_not_called()
    # Reading shared discovery must not pretend SQLAlchemy initialized the dialect.
    assert engine.dialect.default_schema_name is None


@pytest.mark.parametrize(
    "identity", ["uri", "engine_params", "mutator", "database_id", "catalog"]
)
def test_default_schema_shared_cache_separates_engine_identity(
    shared_default_schema_cache: Cache,
    wait_for_default_schema_cache_workers: Callable[[], None],
    mocker: MockerFixture,
    tmp_path: Path,
    identity: str,
) -> None:
    """Never reuse discovery across catalogs, connections, or effective kwargs."""
    from superset.models.core import _retire_cached_engines

    cache = shared_default_schema_cache
    write = mocker.spy(cache, "add")
    database = Database(id=987654, database_name="analytic", sqlalchemy_uri="sqlite://")
    assert database.get_default_schema_from_engine(None) == "main"
    wait_for_default_schema_cache_workers()
    write.assert_called_once()
    key = write.call_args.args[0]
    assert cache.get(key)["schema"] == "main"
    assert write.call_args.kwargs["timeout"] > 0
    _retire_cached_engines(database.id)
    catalog = None
    if identity == "uri":
        database.sqlalchemy_uri = f"sqlite:///{tmp_path / 'other.db'}"
    elif identity == "engine_params":
        database.extra = json.dumps(
            {"engine_params": {"connect_args": {"timeout": 42}}}
        )
    elif identity == "mutator":

        def mutate(
            url: URL, kwargs: dict[str, Any], *args: Any
        ) -> tuple[URL, dict[str, Any]]:
            """Change the effective connection without changing the stored URI."""
            kwargs["connect_args"]["timeout"] = 42
            return url, kwargs

        mocker.patch.dict(current_app.config, {"DB_CONNECTION_MUTATOR": mutate})
    elif identity == "database_id":
        database.id = 987655
    else:
        catalog = "other"
    with database.get_sqla_engine(catalog=catalog) as engine:
        assert engine.dialect.default_schema_name is None
        error = ConnectionError("new database unreachable")
        mocker.patch.object(engine, "raw_connection", side_effect=error)
    with pytest.raises(ConnectionError) as raised:
        database.get_default_schema_from_engine(catalog)
    assert raised.value is error
    assert cache.get(key)["schema"] == "main"
    assert write.call_count == 1


@pytest.mark.parametrize("operation", ["get", "add"])
def test_default_schema_shared_cache_failure_falls_back(
    shared_default_schema_cache: Cache, mocker: MockerFixture, operation: str
) -> None:
    """A cache outage cannot replace discovery or the local dialect fallback."""
    cache = shared_default_schema_cache
    failed = mocker.patch.object(
        cache, operation, side_effect=ConnectionError("cache unreachable")
    )
    database = Database(id=987654, database_name="analytic", sqlalchemy_uri="sqlite://")
    assert database.get_default_schema_from_engine(None) == "main"
    failed.assert_called_once()
    with database.get_sqla_engine() as engine:
        connect = mocker.patch.object(
            engine,
            "raw_connection",
            side_effect=ConnectionError("database unreachable"),
        )
    assert database.get_default_schema_from_engine(None) == "main"
    connect.assert_not_called()


def test_default_schema_private_engine_is_not_shared(
    shared_default_schema_cache: Cache, mocker: MockerFixture
) -> None:
    """Per-call session SQL is not represented by a reusable engine identity."""
    cache = shared_default_schema_cache
    write = mocker.spy(cache, "add")
    database = Database(id=987654, database_name="analytic", sqlalchemy_uri="sqlite://")
    mocker.patch.object(
        database.db_engine_spec, "get_prequeries", return_value=["SELECT 1"]
    )
    assert database.get_default_schema_from_engine(None) == "main"
    write.assert_not_called()
    error = ConnectionError("private database unreachable")
    mocker.patch("sqlalchemy.engine.Engine.raw_connection", side_effect=error)
    with pytest.raises(ConnectionError) as raised:
        database.get_default_schema_from_engine(None)
    assert raised.value is error


@pytest.mark.parametrize("already_discovered", [False, True])
def test_default_schema_warm_engine_rate_limits_publication(
    shared_default_schema_cache: Cache,
    mocker: MockerFixture,
    already_discovered: bool,
) -> None:
    """Warm lookups publish at most once per engine per renewal interval."""
    clock = mocker.patch("superset.models.core.monotonic", return_value=0)
    cache = shared_default_schema_cache
    write = mocker.spy(cache, "add")
    database = Database(id=987654, database_name="analytic", sqlalchemy_uri="sqlite://")
    with database.get_sqla_engine() as engine:
        if already_discovered:
            assert sqlalchemy.inspect(engine).default_schema_name == "main"
    for _ in range(5):
        assert database.get_default_schema_from_engine(None) == "main"
    write.assert_called_once()
    key = write.call_args.args[0]
    # A missing entry must not bypass the per-engine rate limit.
    cache.delete(key)
    assert database.get_default_schema_from_engine(None) == "main"
    assert cache.get(key) is None
    write.assert_called_once()
    clock.return_value = 1800
    assert database.get_default_schema_from_engine(None) == "main"
    assert cache.get(key)["schema"] == "main"
    assert write.call_count == 2


def test_default_schema_tunnel_does_not_publish_ephemeral_identity(
    shared_default_schema_cache: Cache, mocker: MockerFixture
) -> None:
    """Random local tunnel ports must not leave one shared key per lookup."""
    from superset.databases.ssh_tunnel.models import SSHTunnel
    from superset.extensions.ssh import SSHManager

    database = Database(id=987654, database_name="analytic", sqlalchemy_uri="sqlite://")
    database.ssh_tunnel = SSHTunnel(server_address="gateway", server_port=22)
    manager = mocker.patch("superset.models.core.ssh_manager_factory").instance
    # Use the real URL rewriter, but SQLite engines to avoid a live SSH/DB service.
    manager.build_sqla_url.side_effect = SSHManager.build_sqla_url.__get__(manager)
    engines = [create_engine("sqlite://"), create_engine("sqlite://")]
    build = mocker.patch("superset.models.core.create_engine", side_effect=engines)
    write = mocker.spy(shared_default_schema_cache, "add")
    read = mocker.spy(shared_default_schema_cache, "get")
    for port in (40001, 40002):
        server = mocker.Mock(
            local_bind_address=("127.0.0.1", port), local_bind_port=port
        )
        manager.create_tunnel.return_value = nullcontext(server)
        assert database.get_default_schema_from_engine(None) == "main"
    assert [call.args[0].port for call in build.call_args_list] == [40001, 40002]
    read.assert_not_called()
    write.assert_not_called()


@pytest.mark.parametrize("recycle_pool", [False, True])
@pytest.mark.parametrize("elapsed", [1800, 3600, 3 * 24 * 3600])
def test_default_schema_each_worker_preserves_newer_discovery(
    shared_default_schema_cache: Cache,
    wait_for_default_schema_cache_workers: Callable[[], None],
    mocker: MockerFixture,
    elapsed: int,
    recycle_pool: bool,
) -> None:
    """Old engines, including recycled pools, cannot replace newer discovery."""
    from superset.models.core import _retire_cached_engines

    wall_clock = mocker.patch("superset.models.core.time.time", return_value=1000)
    database = Database(id=987654, database_name="analytic", sqlalchemy_uri="sqlite://")
    with database.get_sqla_engine() as old_engine:
        mocker.patch.object(
            old_engine.dialect, "_get_default_schema_name", return_value="old"
        )
        sqlalchemy.inspect(old_engine)
    _retire_cached_engines(database.id)
    wall_clock.return_value = 1000 + elapsed
    with database.get_sqla_engine() as new_engine:
        mocker.patch.object(
            new_engine.dialect, "_get_default_schema_name", return_value="new"
        )
        sqlalchemy.inspect(new_engine)
    if recycle_pool:
        old_engine.dispose()
        sqlalchemy.inspect(old_engine)
    write = mocker.spy(shared_default_schema_cache, "add")
    fallback_write = mocker.spy(shared_default_schema_cache, "set")
    assert database.get_default_schema_from_engine(None) == "new"
    wait_for_default_schema_cache_workers()
    key = (write.call_args or fallback_write.call_args).args[0]
    mocker.patch.object(
        database, "get_sqla_engine", return_value=nullcontext(old_engine)
    )
    assert database.get_default_schema_from_engine(None) == "old"
    wait_for_default_schema_cache_workers()
    assert shared_default_schema_cache.get(key) == {
        "schema": "new",
        "discovered_at": 1000 + elapsed,
    }
    assert write.call_count == 2
    fallback_write.assert_not_called()


@pytest.mark.parametrize("supports_add", [False, True])
@pytest.mark.parametrize("cached_schema", ["other", ""])
def test_default_schema_existing_publication_is_not_retried(
    shared_default_schema_cache: Cache,
    mocker: MockerFixture,
    cached_schema: str,
    supports_add: bool,
) -> None:
    """Replace another worker's differing value, then rate-limit publication."""
    clock = mocker.patch("superset.models.core.monotonic", return_value=0)
    cache = shared_default_schema_cache
    database = Database(id=987654, database_name="analytic", sqlalchemy_uri="sqlite://")
    with database.get_sqla_engine() as engine:
        sqlalchemy.inspect(engine)
    real_add = cache.add

    def publish_from_other_worker(key: str, schema: str, timeout: int) -> bool:
        """Populate the shared key before this worker's first add attempt."""
        if cache.get(key) is None:
            assert real_add(key, cached_schema, timeout=timeout)
        if not supports_add:
            raise NotImplementedError
        return real_add(key, schema, timeout=timeout)

    write = mocker.patch.object(cache, "add", side_effect=publish_from_other_worker)
    for _ in range(50):
        assert database.get_default_schema_from_engine(None) == "main"
    write.assert_called_once()
    key = write.call_args.args[0]
    assert cache.get(key)["schema"] == "main"
    clock.return_value = 60
    assert database.get_default_schema_from_engine(None) == "main"
    assert write.call_count == 1
    assert cache.get(key)["schema"] == "main"
    clock.return_value = 1800
    assert database.get_default_schema_from_engine(None) == "main"
    assert cache.get(key)["schema"] == "main"
    assert write.call_count == 2
    cache.delete(key)
    assert database.get_default_schema_from_engine(None) == "main"
    assert cache.get(key) is None
    assert write.call_count == 2


def test_default_schema_concurrent_lookups_share_inflight_publication(
    shared_default_schema_cache: Cache, mocker: MockerFixture
) -> None:
    """Concurrent warm lookups skip cache I/O while publication is in flight."""
    mocker.patch("superset.models.core.monotonic", return_value=0)
    database = Database(id=987654, database_name="analytic", sqlalchemy_uri="sqlite://")
    engine: Engine
    with database.get_sqla_engine() as engine:
        sqlalchemy.inspect(engine)
    app_context = current_app.app_context
    entered = Event()
    release = Event()
    real_add = shared_default_schema_cache.add

    def slow_add(key: str, schema: str, timeout: int) -> bool:
        """Hold the first cache call until the concurrent lookup has returned."""
        if write.call_count == 1:
            entered.set()
            assert release.wait(timeout=10)
        return real_add(key, schema, timeout=timeout)

    def lookup() -> str | None:
        """Use a thread-local app context for the shared cache proxy."""
        with app_context():
            return database.get_default_schema_from_engine(None)

    write = mocker.patch.object(
        shared_default_schema_cache, "add", side_effect=slow_add
    )
    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(lookup)
        try:
            assert entered.wait(timeout=5)
            second = executor.submit(lookup)
            assert second.result(timeout=5) == "main"
            assert write.call_count == 1
        finally:
            release.set()
        assert first.result(timeout=5) == "main"
    assert write.call_count == 1


@pytest.mark.parametrize("request_count", [1, 2, 8])
def test_default_schema_concurrent_cold_engines_use_shared_cache(
    shared_default_schema_cache: Cache,
    mocker: MockerFixture,
    request_count: int,
) -> None:
    """All cold requests reuse shared discovery when the database is unreachable."""
    from superset.models.core import (
        _DefaultSchemaCacheFlight,
        _reserve_default_schema_cache_flight,
        _retire_cached_engines,
    )

    # Test overlap rather than scheduler speed; timeouts only guard against deadlocks.
    mocker.patch("superset.models.core._DEFAULT_SCHEMA_CACHE_WAIT", 30)
    joined = Event()
    reservations = 0

    def reserve(
        cache_key: str | None, deadline: float, publication_key: str | None
    ) -> tuple[_DefaultSchemaCacheFlight | None, bool]:
        """Keep the read pending until every request has selected its flight."""
        nonlocal reservations
        flight = _reserve_default_schema_cache_flight(
            cache_key, deadline, publication_key
        )
        # The caller holds the cache I/O condition, serializing this counter.
        reservations += 1
        if reservations == request_count:
            joined.set()
        return flight

    database = Database(id=987654, database_name="analytic", sqlalchemy_uri="sqlite://")
    assert database.get_default_schema_from_engine(None) == "main"
    _retire_cached_engines(database.id)
    with database.get_sqla_engine() as engine:
        assert engine.dialect.default_schema_name is None
        connect = mocker.patch.object(
            engine,
            "raw_connection",
            side_effect=ConnectionError("database unreachable"),
        )
    real_get = shared_default_schema_cache.get

    def slow_get(key: str) -> str | None:
        """Require all requests to overlap the same unfinished cache read."""
        assert joined.wait(timeout=10)
        return real_get(key)

    mocker.patch(
        "superset.models.core._reserve_default_schema_cache_flight", side_effect=reserve
    )
    read = mocker.patch.object(shared_default_schema_cache, "get", side_effect=slow_get)
    barrier = Barrier(request_count)
    app_context = current_app.app_context

    def lookup() -> str | None:
        """Start independent request contexts on the same cold engine."""
        with app_context():
            barrier.wait(timeout=10)
            return database.get_default_schema_from_engine(None)

    with ThreadPoolExecutor(max_workers=request_count) as executor:
        requests = [executor.submit(lookup) for _ in range(request_count)]
        assert [request.result(timeout=15) for request in requests] == [
            "main"
        ] * request_count
    read.assert_called_once()
    connect.assert_not_called()
    assert engine.dialect.default_schema_name is None


@pytest.mark.parametrize("pending_operation", ["read", "publish", "same_key_publish"])
def test_default_schema_read_is_independent_of_unrelated_cache_io(
    shared_default_schema_cache: Cache,
    mocker: MockerFixture,
    pending_operation: str,
) -> None:
    """Neither unrelated reads nor publications consume a cold read's budget."""
    from superset.models.core import (
        _publish_default_schema_if_due,
        _read_default_schema,
    )

    # Ordering, not the 200 ms production budget, proves I/O independence.
    mocker.patch("superset.models.core._DEFAULT_SCHEMA_CACHE_WAIT", 30)
    cache = shared_default_schema_cache
    cache.set("first", "first_schema")
    cache.set("second", "second_schema")
    entered = Event()
    release = Event()
    app_context = current_app.app_context
    real_get = cache.get
    real_add = cache.add
    database = Database(id=987654, database_name="analytic", sqlalchemy_uri="sqlite://")
    with database.get_sqla_engine() as engine:
        pass

    def slow_get(key: str) -> str | None:
        """Hold the first read while allowing the second entry to return."""
        if key == "first":
            entered.set()
            assert release.wait(timeout=15)
        return real_get(key)

    def slow_add(key: str, value: str, timeout: int) -> bool:
        """Hold publication while a cold request needs shared discovery."""
        entered.set()
        assert release.wait(timeout=15)
        return real_add(key, value, timeout=timeout)

    read = mocker.patch.object(cache, "get", side_effect=slow_get)
    if pending_operation != "read":
        cache.delete("first")
        mocker.patch.object(cache, "add", side_effect=slow_add)

    def first_lookup() -> str | None:
        """Simulate another cache read or a best-effort publication."""
        with app_context():
            if pending_operation == "read":
                return _read_default_schema("first")
            _publish_default_schema_if_due(engine, "first", "first_schema")
            return None

    def second_lookup() -> str | None:
        """Read from a separate request without waiting on publication."""
        with app_context():
            return _read_default_schema(
                "first" if pending_operation == "same_key_publish" else "second"
            )

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(first_lookup)
        try:
            assert entered.wait(timeout=10)
            second = executor.submit(second_lookup)
            expected = (
                None if pending_operation == "same_key_publish" else "second_schema"
            )
            assert second.result(timeout=10) == expected
        finally:
            release.set()
        assert first.result(timeout=10) == (
            "first_schema" if pending_operation == "read" else None
        )
        assert second.result(timeout=10) == expected
    if pending_operation == "same_key_publish":
        read.assert_not_called()
    else:
        read.assert_any_call("second")
        assert read.call_count == (2 if pending_operation == "read" else 1)


@pytest.mark.parametrize("operation", ["get", "add", "set", "fallback_set"])
def test_default_schema_hung_cache_is_bounded_and_single_flight(
    shared_default_schema_cache: Cache,
    mocker: MockerFixture,
    operation: str,
) -> None:
    """A hung cache costs one bounded wait and at most one background thread."""
    from time import monotonic as real_monotonic

    from superset.models.core import _retire_cached_engines

    cache = shared_default_schema_cache
    clock = mocker.patch("superset.models.core.monotonic", return_value=0)
    database = Database(id=987654, database_name="analytic", sqlalchemy_uri="sqlite://")
    with database.get_sqla_engine() as engine:
        # A get hang must exercise a dialect that has never connected.
        assert engine.dialect.default_schema_name is None
        if operation != "get":
            sqlalchemy.inspect(engine)
    if operation == "set":
        mocker.patch.object(cache, "add", return_value=False)
        mocker.patch.object(cache, "get", return_value="main")
    elif operation == "fallback_set":
        mocker.patch.object(cache, "add", side_effect=NotImplementedError)
    entered = Event()
    release = Event()
    finished = Event()
    actual_operation = "set" if operation == "fallback_set" else operation

    def hang(*args: Any, **kwargs: Any) -> None:
        """Hold cache I/O until cleanup, without holding a request thread."""
        entered.set()
        release.wait()
        finished.set()

    blocked = mocker.patch.object(cache, actual_operation, side_effect=hang)
    app_context = current_app.app_context

    def lookup() -> str | None:
        """Simulate a request with its own app context."""
        with app_context():
            started = real_monotonic()
            schema = database.get_default_schema_from_engine(None)
            assert real_monotonic() - started < 1
            return schema

    def health() -> int:
        """Serve health on the same request worker while cache I/O is hung."""
        with app_context(), current_app.test_client() as client:
            return client.get("/health").status_code

    # Future timeouts allow scheduling slack; lookup measures its own elapsed time.
    # Start the simulated request pool before spying on cache worker creation.
    with ThreadPoolExecutor(max_workers=1) as executor:
        executor.submit(lambda: None).result(timeout=10)
        start = mocker.spy(Thread, "start")
        try:
            first = executor.submit(lookup)
            assert entered.wait(timeout=10)
            assert first.result(timeout=10) == "main"
            assert executor.submit(health).result(timeout=10) == 200
            for elapsed in (60, 120, 3600):
                clock.return_value = elapsed
                assert executor.submit(lookup).result(timeout=10) == "main"
                # Recreated engines must not duplicate the occupied identity's I/O.
                _retire_cached_engines(database.id)
                assert executor.submit(lookup).result(timeout=10) == "main"
            assert blocked.call_count == 1
            assert start.call_count == 1
            assert start.call_args.args[0].daemon
        finally:
            release.set()
            assert finished.wait(timeout=10)
            # Let the cache operation finish before fixtures restore the backend.
            for call in start.call_args_list:
                call.args[0].join(timeout=10)
                assert not call.args[0].is_alive()


def test_default_schema_exhausted_cache_budget_does_not_start_io(
    shared_default_schema_cache: Cache, mocker: MockerFixture
) -> None:
    """Scheduling delay cannot start another operation after the wait budget."""
    from superset.models.core import _read_default_schema

    read = mocker.spy(shared_default_schema_cache, "get")
    start = mocker.spy(Thread, "start")
    clock = mocker.patch("superset.models.core.time.monotonic", side_effect=[0, 1])
    assert _read_default_schema("uncached") is None
    mocker.stop(clock)
    read.assert_not_called()
    start.assert_not_called()


def test_default_schema_cache_worker_start_failure_releases_slot(
    shared_default_schema_cache: Cache, mocker: MockerFixture
) -> None:
    """A failed background start neither breaks discovery nor poisons the slot."""
    from superset.models.core import _read_default_schema

    database = Database(id=987654, database_name="analytic", sqlalchemy_uri="sqlite://")
    start = mocker.patch.object(Thread, "start", side_effect=RuntimeError)
    assert database.get_default_schema_from_engine(None) == "main"
    assert start.call_count == 2  # Cold read, then publication after local discovery.
    mocker.stop(start)
    shared_default_schema_cache.set("recovered", "main")
    assert _read_default_schema("recovered") == "main"


def test_default_schema_unsuccessful_publication_retries(
    shared_default_schema_cache: Cache, mocker: MockerFixture
) -> None:
    """A false cache write result is retried after the backoff, not every lookup."""
    clock = mocker.patch("superset.models.core.monotonic", return_value=0)
    cache = shared_default_schema_cache
    real_add = cache.add
    write = mocker.patch.object(cache, "add", return_value=False)
    database = Database(id=987654, database_name="analytic", sqlalchemy_uri="sqlite://")
    assert database.get_default_schema_from_engine(None) == "main"
    key = write.call_args.args[0]
    assert cache.get(key) is None
    write.side_effect = real_add
    assert database.get_default_schema_from_engine(None) == "main"
    write.assert_called_once()
    clock.return_value = 60
    assert database.get_default_schema_from_engine(None) == "main"
    assert cache.get(key)["schema"] == "main"
    assert write.call_count == 2
    assert database.get_default_schema_from_engine(None) == "main"
    assert write.call_count == 2


@pytest.mark.parametrize("supports_add", [False, True])
@pytest.mark.parametrize("new_schema", ["main", "s_new"])
def test_default_schema_publication_cannot_overwrite_interleaved_discovery(
    shared_default_schema_cache: Cache,
    mocker: MockerFixture,
    supports_add: bool,
    new_schema: str,
) -> None:
    """A newer publication between the old worker's read and write must win."""
    from superset.models.core import _publish_default_schema

    cache = shared_default_schema_cache
    cache.set("interleaved", {"schema": "main", "discovered_at": 900})
    read = cache.get
    interleaved = False
    if not supports_add:
        mocker.patch.object(cache, "add", side_effect=NotImplementedError)

    def publish_after_read(key: str) -> Any:
        """Let another worker publish after the stale snapshot is captured."""
        nonlocal interleaved
        snapshot = read(key)
        if not interleaved:
            interleaved = True
            assert _publish_default_schema(key, new_schema, 1010, 3600) == new_schema
        return snapshot

    mocker.patch.object(cache, "get", side_effect=publish_after_read)
    result = _publish_default_schema("interleaved", "main", 1000, 3600)

    assert read("interleaved") == {"schema": new_schema, "discovered_at": 1010}
    assert result is None  # Failed CAS must not correct a retained read to old data.


def test_default_schema_redis_creation_sets_expiry_atomically(
    app_context: None, mocker: MockerFixture
) -> None:
    """Creating an entry must not expire a newer value in a separate command."""
    from flask_caching.backends.rediscache import RedisCache

    from superset.extensions import cache_manager
    from superset.models.core import _publish_default_schema

    backend = RedisCache(key_prefix="prefix:")
    mocker.patch.object(
        type(cache_manager.cache),
        "cache",
        new_callable=mocker.PropertyMock,
        return_value=backend,
    )
    client = mocker.patch.object(backend, "_write_client")
    client.set.return_value = True

    assert _publish_default_schema("key", "main", 1000, 3600) == "main"
    client.set.assert_called_once_with(
        "prefix:key",
        backend.serializer.dumps({"schema": "main", "discovered_at": 1000}),
        nx=True,
        ex=3600,
    )
    client.setnx.assert_not_called()
    client.expire.assert_not_called()


@pytest.mark.parametrize("outcome", ["success", "changed", "conflict"])
def test_default_schema_redis_replacement_is_conditional(
    app_context: None, mocker: MockerFixture, outcome: str
) -> None:
    """Redis replacement uses the primary and detects changes before EXEC."""
    from flask_caching.backends.rediscache import RedisCache
    from redis.exceptions import WatchError

    from superset.extensions import cache_manager
    from superset.models.core import _replace_default_schema

    backend = RedisCache(key_prefix="prefix:")
    mocker.patch.object(
        type(cache_manager.cache),
        "cache",
        new_callable=mocker.PropertyMock,
        return_value=backend,
    )
    client = mocker.patch.object(backend, "_write_client")
    pipe = client.pipeline.return_value.__enter__.return_value
    expected = {"schema": "main", "discovered_at": 1000}
    value = {"schema": "s_new", "discovered_at": 1010}
    pipe.get.return_value = backend.serializer.dumps(
        value if outcome == "changed" else expected
    )
    if outcome == "conflict":
        pipe.execute.side_effect = WatchError

    assert _replace_default_schema("key", value, expected, 3600) is (
        outcome == "success"
    )
    pipe.watch.assert_called_once_with("prefix:key")
    pipe.get.assert_called_once_with("prefix:key")
    if outcome == "changed":
        pipe.multi.assert_not_called()
        pipe.set.assert_not_called()
    else:
        pipe.multi.assert_called_once_with()
        pipe.set.assert_called_once_with(
            "prefix:key", backend.serializer.dumps(value), ex=3600
        )
        pipe.execute.assert_called_once_with()


@pytest.mark.parametrize("expected", [None, {"schema": "main", "discovered_at": 1000}])
@pytest.mark.parametrize("replaced", [False, True])
def test_default_schema_backend_native_compare_and_set(
    app_context: None, mocker: MockerFixture, expected: Any, replaced: bool
) -> None:
    """Backends exposing atomic replacement receive the exact observed value."""
    from superset.extensions import cache_manager
    from superset.models.core import _replace_default_schema

    backend = mocker.Mock()
    mocker.patch.object(
        type(cache_manager.cache),
        "cache",
        new_callable=mocker.PropertyMock,
        return_value=backend,
    )
    value = {"schema": "s_new", "discovered_at": 1010}
    backend.compare_and_set.return_value = replaced
    assert _replace_default_schema("key", value, expected, 3600) is replaced
    backend.compare_and_set.assert_called_once_with(
        "key", value, expected, timeout=3600
    )


@pytest.mark.parametrize("supports_add", [False, True])
@pytest.mark.parametrize(
    "shared_value", [None, {"schema": "main", "discovered_at": 1000}]
)
def test_default_schema_backend_without_atomic_replacement_skips_renewal(
    app_context: None, mocker: MockerFixture, supports_add: bool, shared_value: Any
) -> None:
    """A backend lacking CAS must not silently fall back to an unconditional set."""
    from superset.extensions import cache_manager
    from superset.models.core import _publish_default_schema

    backend = mocker.Mock(spec=["add", "get", "set"])
    backend.add.return_value = False
    backend.get.return_value = shared_value
    if not supports_add:
        backend.add.side_effect = NotImplementedError
    mocker.patch.object(
        type(cache_manager.cache),
        "cache",
        new_callable=mocker.PropertyMock,
        return_value=backend,
    )

    assert _publish_default_schema("key", "s_new", 1010, 3600) is None
    backend.set.assert_not_called()


def test_default_schema_filesystem_cache_does_not_publish(
    app_context: None, mocker: MockerFixture, tmp_path: Path
) -> None:
    """FileSystemCache's non-atomic add cannot publish a shared discovery."""
    from flask_caching.backends.filesystemcache import FileSystemCache

    from superset.extensions import cache_manager
    from superset.models.core import _publish_default_schema

    backend = FileSystemCache(str(tmp_path))
    mocker.patch.object(
        type(cache_manager.cache),
        "cache",
        new_callable=mocker.PropertyMock,
        return_value=backend,
    )
    add = mocker.spy(backend, "add")
    assert _publish_default_schema("key", "main", 1000, 3600) is None
    add.assert_not_called()
    assert backend.get("key") is None


@pytest.mark.parametrize("supports_add", [False, True])
@pytest.mark.parametrize("publish_old_first", [False, True])
def test_default_schema_older_worker_cannot_replace_newer_discovery(
    shared_default_schema_cache: Cache,
    wait_for_default_schema_cache_workers: Callable[[], None],
    mocker: MockerFixture,
    supports_add: bool,
    publish_old_first: bool,
) -> None:
    """Renewal must not resurrect discovery superseded by a restarted worker."""
    from superset.models.core import _retire_cached_engines

    cache = shared_default_schema_cache
    wall_clock = mocker.patch("superset.models.core.time.time", return_value=1000)
    clock = mocker.patch("superset.models.core.monotonic", return_value=0)
    if not supports_add:
        mocker.patch.object(cache, "add", side_effect=NotImplementedError)
    database = Database(id=987654, database_name="analytic", sqlalchemy_uri="sqlite://")
    with database.get_sqla_engine() as old_engine:
        mocker.patch.object(
            old_engine.dialect, "_get_default_schema_name", return_value="s_old"
        )
        assert sqlalchemy.inspect(old_engine).default_schema_name == "s_old"
    if publish_old_first:
        assert database.get_default_schema_from_engine(None) == "s_old"
        wait_for_default_schema_cache_workers()

    _retire_cached_engines(database.id)
    wall_clock.return_value = 1010
    with database.get_sqla_engine() as new_engine:
        mocker.patch.object(
            new_engine.dialect, "_get_default_schema_name", return_value="s_new"
        )
        assert sqlalchemy.inspect(new_engine).default_schema_name == "s_new"
    assert database.get_default_schema_from_engine(None) == "s_new"
    wait_for_default_schema_cache_workers()

    # An old worker can first collect a cache key after the newer publication.
    get_engine = mocker.patch.object(
        database, "get_sqla_engine", return_value=nullcontext(old_engine)
    )
    for elapsed in (1800, 3600, 5400):
        clock.return_value = elapsed
        wall_clock.return_value = 1000 + elapsed
        assert database.get_default_schema_from_engine(None) == "s_old"
        wait_for_default_schema_cache_workers()
    mocker.stop(get_engine)

    _retire_cached_engines(database.id)
    connect = mocker.patch(
        "sqlalchemy.engine.Engine.raw_connection",
        side_effect=ConnectionError("database unreachable"),
    )
    assert database.get_default_schema_from_engine(None) == "s_new"
    connect.assert_not_called()


@pytest.mark.parametrize("supports_add", [False, True])
@pytest.mark.parametrize("shared_schema", ["main", "s_new"])
def test_default_schema_renewal_preserves_newer_timestamp_and_retained_result(
    shared_default_schema_cache: Cache,
    wait_for_default_schema_cache_workers: Callable[[], None],
    mocker: MockerFixture,
    supports_add: bool,
    shared_schema: str,
) -> None:
    """Old discovery cannot roll back timestamps or contradict newer retained reads."""
    from superset.models.core import (
        _DEFAULT_SCHEMA_CACHE_FLIGHTS,
        _DefaultSchemaCacheFlight,
        _read_default_schema,
    )
    from superset.utils import cache as cache_util

    mocker.patch("superset.models.core.time.time", return_value=1000)
    database = Database(id=987654, database_name="analytic", sqlalchemy_uri="sqlite://")
    with database.get_sqla_engine() as engine:
        sqlalchemy.inspect(engine)
    key = cache_util.generate_cache_key(
        {
            "database_id": database.id,
            "catalog": None,
            "engine": engine.get_execution_options()["superset_engine_identity"],
        },
        key_prefix="database_default_schema:",
    )
    cache = shared_default_schema_cache
    discovery = {"schema": shared_schema, "discovered_at": 1010}
    cache.set(key, discovery)
    write = mocker.spy(cache, "set")
    if not supports_add:
        mocker.patch.object(cache, "add", side_effect=NotImplementedError)
    mocker.patch("superset.models.core.time.monotonic", return_value=1)
    pending = _DefaultSchemaCacheFlight(key, 0.2, result="main", expires_at=60.25)
    pending.completed.set()
    _DEFAULT_SCHEMA_CACHE_FLIGHTS[key] = pending

    assert _read_default_schema(key) == "main"
    assert database.get_default_schema_from_engine(None) == "main"
    wait_for_default_schema_cache_workers()
    assert cache.get(key) == discovery
    for _ in range(8):
        assert _read_default_schema(key) == shared_schema
    assert pending.expires_at == 60.25
    if shared_schema != "main":
        # Rejecting a contradictory renewal must not prolong the newer entry's TTL.
        write.assert_not_called()


@pytest.mark.parametrize("supports_add", [False, True])
@pytest.mark.parametrize("elapsed", [1800, 3599.5])
def test_default_schema_delayed_publication_uses_full_lifetime(
    shared_default_schema_cache: Cache,
    mocker: MockerFixture,
    supports_add: bool,
    elapsed: float,
) -> None:
    """Discovery is useful even when an engine predates the shared entry's TTL."""
    clock = mocker.patch("superset.models.core.monotonic", return_value=0)
    database = Database(id=987654, database_name="analytic", sqlalchemy_uri="sqlite://")
    with database.get_sqla_engine() as engine:
        sqlalchemy.inspect(engine)
    if not supports_add:
        mocker.patch.object(
            shared_default_schema_cache, "add", side_effect=NotImplementedError
        )
    normalize = mocker.spy(shared_default_schema_cache.cache, "_normalize_timeout")
    clock.return_value = elapsed
    assert database.get_default_schema_from_engine(None) == "main"
    normalize.assert_called_once_with(3600)


@pytest.mark.parametrize("supports_add", [False, True])
def test_default_schema_long_lived_engine_renews_shared_discovery(
    shared_default_schema_cache: Cache,
    mocker: MockerFixture,
    supports_add: bool,
) -> None:
    """Active engines keep discovery available to workers restarted in an outage."""
    from superset.models.core import _retire_cached_engines

    cache = shared_default_schema_cache
    mocker.patch("superset.models.core._DEFAULT_SCHEMA_CACHE_TIMEOUT", 60)
    clock = mocker.patch("superset.models.core.monotonic", return_value=1000)
    cache_clock = mocker.patch("cachelib.simple.time", return_value=1000)
    if not supports_add:
        mocker.patch.object(cache, "add", side_effect=NotImplementedError)
    database = Database(id=987654, database_name="analytic", sqlalchemy_uri="sqlite://")
    # Discovery can precede the first cache-key request by more than the TTL.
    with database.get_sqla_engine() as engine:
        sqlalchemy.inspect(engine)
    for elapsed in (61, 91, 121):
        clock.return_value = cache_clock.return_value = 1000 + elapsed
        assert database.get_default_schema_from_engine(None) == "main"
    # No healthy lookup in the restarted worker may mask an expired shared entry.
    _retire_cached_engines(database.id)
    clock.return_value = cache_clock.return_value = 1152
    connect = mocker.patch(
        "sqlalchemy.engine.Engine.raw_connection",
        side_effect=ConnectionError("database unreachable"),
    )
    assert database.get_default_schema_from_engine(None) == "main"
    connect.assert_not_called()
    # Without further publication, discovery must still expire and fail closed.
    clock.return_value = cache_clock.return_value = 1182
    with pytest.raises(ConnectionError, match="database unreachable"):
        database.get_default_schema_from_engine(None)


@pytest.mark.parametrize("supports_add", [False, True])
def test_default_schema_renewal_replaces_a_differing_shared_value(
    shared_default_schema_cache: Cache,
    mocker: MockerFixture,
    supports_add: bool,
) -> None:
    """The live engine replaces contradictory shared discovery on publication."""
    from superset.utils import cache as cache_util

    cache = shared_default_schema_cache
    clock = mocker.patch("superset.models.core.monotonic", return_value=1000)
    cache_clock = mocker.patch("cachelib.simple.time", return_value=1000)
    if not supports_add:
        mocker.patch.object(cache, "add", side_effect=NotImplementedError)
    database = Database(id=987654, database_name="analytic", sqlalchemy_uri="sqlite://")
    with database.get_sqla_engine() as engine:
        sqlalchemy.inspect(engine)
    key = cache_util.generate_cache_key(
        {
            "database_id": database.id,
            "catalog": None,
            "engine": engine.get_execution_options()["superset_engine_identity"],
        },
        key_prefix="database_default_schema:",
    )
    cache.set(key, "stale", timeout=3600)
    for elapsed in (0, 1800):
        clock.return_value = cache_clock.return_value = 1000 + elapsed
        assert database.get_default_schema_from_engine(None) == "main"
        assert cache.get(key)["schema"] == "main"
    # Subsequent renewals must continue publishing the live schema.
    clock.return_value = cache_clock.return_value = 1000 + 3600
    assert database.get_default_schema_from_engine(None) == "main"
    assert cache.get(key)["schema"] == "main"


@pytest.mark.parametrize("operation", ["get", "add"])
def test_default_schema_cache_outage_does_not_flood_warning_log(
    shared_default_schema_cache: Cache,
    mocker: MockerFixture,
    caplog: pytest.LogCaptureFixture,
    operation: str,
) -> None:
    """Repeated cache-key collection during a cache outage stays below warning."""
    failed = mocker.patch.object(
        shared_default_schema_cache,
        operation,
        side_effect=ConnectionError("cache unreachable"),
    )
    database = Database(id=987654, database_name="analytic", sqlalchemy_uri="sqlite://")
    with database.get_sqla_engine() as engine:
        sqlalchemy.inspect(engine)
        engine.dialect.default_schema_name = None
    mocker.patch(
        "superset.models.core.sqla.inspect",
        return_value=mocker.Mock(default_schema_name="main"),
    )
    with caplog.at_level("DEBUG", logger="superset.models.core"):
        for _ in range(40):
            assert database.get_default_schema_from_engine(None) == "main"
    # A failed read is retried per lookup; a failed write backs off.
    assert failed.call_count == (40 if operation == "get" else 1)
    messages = [
        record
        for record in caplog.records
        if record.levelno == logging.DEBUG
        and "the default schema cache" in record.message
    ]
    assert len(messages) == failed.call_count
    assert not [
        record
        for record in caplog.records
        if record.name == "superset.models.core" and record.levelno > logging.DEBUG
    ]


@pytest.mark.parametrize("key_count", [2, 3])
def test_default_schema_concurrent_keys_have_independent_budgets(
    shared_default_schema_cache: Cache, mocker: MockerFixture, key_count: int
) -> None:
    """Every database can read its cached schema within one network round trip."""
    from superset.models.core import (
        _DefaultSchemaCacheFlight,
        _reserve_default_schema_cache_flight,
        _retire_cached_engines,
    )

    mocker.patch("superset.models.core._DEFAULT_SCHEMA_CACHE_WAIT", 10)
    joined = Event()
    reads_started = Barrier(key_count)
    reservations = 0

    def reserve(
        cache_key: str | None, deadline: float, publication_key: str | None
    ) -> tuple[_DefaultSchemaCacheFlight | None, bool]:
        """Keep reads in flight until all eight requests have reserved their slots."""
        nonlocal reservations
        flight = _reserve_default_schema_cache_flight(
            cache_key, deadline, publication_key
        )
        # The caller holds the cache I/O condition while reserving each slot.
        reservations += 1
        if reservations == 8:
            joined.set()
        return flight

    databases = [
        Database(
            id=987654 + index, database_name="analytic", sqlalchemy_uri="sqlite://"
        )
        for index in range(key_count)
    ]
    connections = []
    for index, database in enumerate(databases):
        with database.get_sqla_engine() as engine:
            sqlalchemy.inspect(engine)
            engine.dialect.default_schema_name = f"schema_{index}"
        assert database.get_default_schema_from_engine(None) == f"schema_{index}"
        _retire_cached_engines(database.id)
        with database.get_sqla_engine() as engine:
            connections.append(
                mocker.patch.object(
                    engine,
                    "raw_connection",
                    side_effect=ConnectionError("database unreachable"),
                )
            )
    real_get = shared_default_schema_cache.get

    def slow_get(key: str) -> str | None:
        """Require overlapping reads, without racing a 200 ms wall-clock budget."""
        assert joined.wait(timeout=5)
        reads_started.wait(timeout=5)
        return real_get(key)

    mocker.patch(
        "superset.models.core._reserve_default_schema_cache_flight", side_effect=reserve
    )

    read = mocker.patch.object(shared_default_schema_cache, "get", side_effect=slow_get)
    barrier = Barrier(8)
    app_context = current_app.app_context

    def lookup(index: int) -> str | None:
        """Simulate eight simultaneous cold requests spread across databases."""
        with app_context():
            barrier.wait(timeout=5)
            return databases[index % key_count].get_default_schema_from_engine(None)

    try:
        with ThreadPoolExecutor(max_workers=8) as executor:
            requests = [executor.submit(lookup, index) for index in range(8)]
            assert [request.result(timeout=15) for request in requests] == [
                f"schema_{index % key_count}" for index in range(8)
            ]
        assert read.call_count == key_count
        for connect in connections:
            connect.assert_not_called()
    finally:
        for database in databases:
            _retire_cached_engines(database.id)


def test_default_schema_late_read_is_available_to_next_lookup(
    shared_default_schema_cache: Cache, mocker: MockerFixture
) -> None:
    """A bounded-out request must not discard its eventual successful cache read."""
    from superset.models.core import _read_default_schema

    shared_default_schema_cache.set("slow", "public")
    real_get = shared_default_schema_cache.get

    def slow_get(key: str) -> str | None:
        """Finish after the request has exhausted its 200 ms budget."""
        Event().wait(0.25)
        return real_get(key)

    read = mocker.patch.object(shared_default_schema_cache, "get", side_effect=slow_get)
    start = mocker.spy(Thread, "start")
    assert _read_default_schema("slow") is None
    start.call_args.args[0].join(timeout=1)
    assert not start.call_args.args[0].is_alive()
    assert _read_default_schema("slow") == "public"
    read.assert_called_once()


def test_default_schema_busy_publication_does_not_wait_or_start_io(
    shared_default_schema_cache: Cache, mocker: MockerFixture
) -> None:
    """A warm engine must skip publication immediately while cache I/O is busy."""
    from superset.models.core import (
        _DEFAULT_SCHEMA_CACHE_IO_CONDITION,
        _read_default_schema,
        _run_default_schema_cache_operation,
    )

    entered = Event()
    release = Event()
    app_context = current_app.app_context

    def blocked_read(key: str) -> str | None:
        """Keep an unrelated cache flight occupied until cleanup."""
        entered.set()
        assert release.wait(timeout=5)
        return None

    def lookup() -> str | None:
        """Start the occupied cache flight in a separate request."""
        with app_context():
            return _read_default_schema("busy")

    mocker.patch.object(shared_default_schema_cache, "get", side_effect=blocked_read)
    with ThreadPoolExecutor(max_workers=1) as executor:
        pending = executor.submit(lookup)
        try:
            assert entered.wait(timeout=1)
            wait = mocker.spy(_DEFAULT_SCHEMA_CACHE_IO_CONDITION, "wait_for")
            publish = mocker.Mock(return_value=None)
            start = mocker.spy(Thread, "start")
            assert _run_default_schema_cache_operation(publish) is None
            wait.assert_not_called()
            start.assert_not_called()
            publish.assert_not_called()
        finally:
            release.set()
        assert pending.result(timeout=1) is None


def test_default_schema_worker_failure_is_logged_and_falls_back(
    shared_default_schema_cache: Cache,
    caplog: pytest.LogCaptureFixture,
    wait_for_default_schema_cache_workers: Callable[[], None],
) -> None:
    """An unexpected worker failure is logged, and the caller falls back to None."""
    from superset.models.core import (
        _DEFAULT_SCHEMA_CACHE_FLIGHTS,
        _run_default_schema_cache_operation,
    )

    def broken() -> str | None:
        """Raise from the operation itself, which the backstop also catches."""
        raise RuntimeError("worker exploded")

    with caplog.at_level(logging.WARNING, logger="superset.models.core"):
        assert _run_default_schema_cache_operation(broken, cache_key="boom") is None
        wait_for_default_schema_cache_workers()

    records = [
        record
        for record in caplog.records
        if record.name == "superset.models.core"
        and "default schema cache worker" in record.getMessage()
    ]
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    assert records[0].exc_info is not None
    assert "worker exploded" in str(records[0].exc_info[1])
    assert "boom" not in _DEFAULT_SCHEMA_CACHE_FLIGHTS


def test_default_schema_joiner_uses_original_flight_deadline(
    shared_default_schema_cache: Cache, mocker: MockerFixture
) -> None:
    """Joining near expiry cannot prolong a hung flight by a fresh full budget."""
    from superset.models.core import (
        _DEFAULT_SCHEMA_CACHE_IO_CONDITION,
        _read_default_schema,
    )

    entered = Event()
    release = Event()
    app_context = current_app.app_context
    clock = mocker.patch("superset.models.core.time.monotonic", return_value=0)

    def blocked_read(key: str) -> str | None:
        """Leave the first flight incomplete while another request joins it."""
        entered.set()
        assert release.wait(timeout=5)
        return None

    def lookup() -> str | None:
        """Start a cache read with a known original deadline of 200 ms."""
        with app_context():
            return _read_default_schema("deadline")

    mocker.patch.object(shared_default_schema_cache, "get", side_effect=blocked_read)
    with ThreadPoolExecutor(max_workers=1) as executor:
        pending = executor.submit(lookup)
        try:
            assert entered.wait(timeout=1)
            clock.return_value = 0.15
            wait = mocker.patch.object(
                _DEFAULT_SCHEMA_CACHE_IO_CONDITION, "wait_for", return_value=False
            )
            assert _read_default_schema("deadline") is None
            assert wait.call_count == 1
            assert wait.call_args.kwargs["timeout"] == pytest.approx(0.05)
        finally:
            release.set()
        assert pending.result(timeout=1) is None


@pytest.mark.parametrize("elapsed", [0.25, 61])
def test_default_schema_late_result_is_retained_until_expiry(
    shared_default_schema_cache: Cache, mocker: MockerFixture, elapsed: float
) -> None:
    """A retained late result is reusable but cannot outlive the retry interval."""
    from superset.models.core import (
        _DEFAULT_SCHEMA_CACHE_FLIGHTS,
        _DefaultSchemaCacheFlight,
        _read_default_schema,
    )

    pending = _DefaultSchemaCacheFlight("retained", 0.2, result="old", expires_at=60.25)
    pending.completed.set()
    _DEFAULT_SCHEMA_CACHE_FLIGHTS["retained"] = pending
    shared_default_schema_cache.set("retained", "fresh")
    mocker.patch("superset.models.core.time.monotonic", return_value=elapsed)
    read = mocker.spy(shared_default_schema_cache, "get")
    assert _read_default_schema("retained") == ("old" if elapsed < 60 else "fresh")
    assert read.call_count == (0 if elapsed < 60 else 1)
    assert _read_default_schema("retained") == ("old" if elapsed < 60 else "fresh")
    assert read.call_count == (0 if elapsed < 60 else 2)


def test_default_schema_flight_limit_bounds_hung_distinct_keys(
    shared_default_schema_cache: Cache, mocker: MockerFixture
) -> None:
    """Independent deadlines must not allow unbounded hung workers across keys."""
    from time import monotonic as real_monotonic

    from superset.models.core import _read_default_schema

    mocker.patch("superset.models.core._DEFAULT_SCHEMA_CACHE_MAX_FLIGHTS", 2)
    entered = {key: Event() for key in ("first", "second")}
    release = Event()
    app_context = current_app.app_context

    def blocked_read(key: str) -> str | None:
        """Leave both admitted cache operations hung through multiple retries."""
        if key in entered:
            entered[key].set()
            assert release.wait(timeout=10)
        return None

    def lookup(key: str) -> str | None:
        """Use a separate application context for each cold request."""
        with app_context():
            started = real_monotonic()
            schema = _read_default_schema(key)
            assert real_monotonic() - started < 1
            return schema

    read = mocker.patch.object(
        shared_default_schema_cache, "get", side_effect=blocked_read
    )
    with ThreadPoolExecutor(max_workers=2) as executor:
        # Future timeouts allow scheduling slack; lookup measures elapsed time.
        # Exclude request-pool startup from the cache-worker count.
        ready = Barrier(3)
        workers = [executor.submit(ready.wait, timeout=5) for _ in range(2)]
        ready.wait(timeout=5)
        for worker in workers:
            worker.result(timeout=10)
        start = mocker.spy(Thread, "start")
        requests = [executor.submit(lookup, key) for key in entered]
        try:
            for event in entered.values():
                assert event.wait(timeout=10)
            for request in requests:
                assert request.result(timeout=10) is None
            for index in range(5):
                assert _read_default_schema(f"additional-{index}") is None
            assert read.call_count == 2
            assert start.call_count == 2
            with current_app.test_client() as client:
                assert client.get("/health").status_code == 200
        finally:
            release.set()
            for call in start.call_args_list:
                call.args[0].join(timeout=10)
                assert not call.args[0].is_alive()


def test_default_schema_completed_results_do_not_starve_other_keys(
    shared_default_schema_cache: Cache, mocker: MockerFixture
) -> None:
    """Evict completed late results before refusing a flight for a new identity."""
    from superset.models.core import (
        _DEFAULT_SCHEMA_CACHE_FLIGHTS,
        _DefaultSchemaCacheFlight,
        _read_default_schema,
    )

    mocker.patch("superset.models.core._DEFAULT_SCHEMA_CACHE_MAX_FLIGHTS", 1)
    pending = _DefaultSchemaCacheFlight("old", 0.2, result="old_schema")
    pending.completed.set()
    _DEFAULT_SCHEMA_CACHE_FLIGHTS["old"] = pending
    shared_default_schema_cache.set("new", "new_schema")
    assert _read_default_schema("new") == "new_schema"
    assert not _DEFAULT_SCHEMA_CACHE_FLIGHTS


@pytest.mark.parametrize("delay", [0.25, 0.4])
@pytest.mark.parametrize("concurrent", [False, True])
def test_default_schema_late_read_serves_every_retry_until_expiry(
    shared_default_schema_cache: Cache,
    mocker: MockerFixture,
    delay: float,
    concurrent: bool,
) -> None:
    """A stopped database must not make retries consume a slow cache read once."""
    from superset.models.core import _DEFAULT_SCHEMA_CACHE_FLIGHTS

    database = Database(id=987654, database_name="analytic", sqlalchemy_uri="sqlite://")
    with database.get_sqla_engine() as engine:
        assert engine.dialect.default_schema_name is None

    def slow_get(key: str) -> str:
        """Return shared discovery after the request's cache budget is exhausted."""
        Event().wait(delay)
        return "public"

    read = mocker.patch.object(shared_default_schema_cache, "get", side_effect=slow_get)
    connect = mocker.patch.object(
        engine, "raw_connection", side_effect=ConnectionError("database unreachable")
    )
    start = mocker.spy(Thread, "start")
    with pytest.raises(ConnectionError, match="database unreachable"):
        database.get_default_schema_from_engine(None)
    start.call_args.args[0].join(timeout=2)
    assert not start.call_args.args[0].is_alive()
    pending = next(iter(_DEFAULT_SCHEMA_CACHE_FLIGHTS.values()))
    assert pending.completed.is_set()
    app_context = current_app.app_context

    def lookup() -> str | None:
        """Give every retry its own request context."""
        with app_context():
            return database.get_default_schema_from_engine(None)

    connect.reset_mock()
    if concurrent:
        with ThreadPoolExecutor(max_workers=8) as executor:
            requests = [executor.submit(lookup) for _ in range(8)]
            assert [request.result(timeout=2) for request in requests] == ["public"] * 8
    else:
        assert [lookup() for _ in range(4)] == ["public"] * 4
    read.assert_called_once()
    connect.assert_not_called()
    # The retained result is bounded by its original expiry, not a sliding TTL.
    mocker.patch("superset.models.core.time.monotonic", return_value=pending.expires_at)
    with pytest.raises(ConnectionError, match="database unreachable"):
        lookup()
    start.call_args.args[0].join(timeout=2)
    assert not start.call_args.args[0].is_alive()
    assert read.call_count == 2


@pytest.mark.parametrize("supports_add", [False, True])
def test_default_schema_live_publication_replaces_retained_late_read(
    shared_default_schema_cache: Cache,
    mocker: MockerFixture,
    supports_add: bool,
) -> None:
    """A retained read cannot hide a live schema correction until its expiry."""
    from superset.models.core import (
        _DEFAULT_SCHEMA_CACHE_FLIGHTS,
        _DefaultSchemaCacheFlight,
        _read_default_schema,
    )
    from superset.utils import cache as cache_util

    database = Database(id=987654, database_name="analytic", sqlalchemy_uri="sqlite://")
    with database.get_sqla_engine() as engine:
        sqlalchemy.inspect(engine)
    key = cache_util.generate_cache_key(
        {
            "database_id": database.id,
            "catalog": None,
            "engine": engine.get_execution_options()["superset_engine_identity"],
        },
        key_prefix="database_default_schema:",
    )
    mocker.patch("superset.models.core.time.monotonic", return_value=1)
    pending = _DefaultSchemaCacheFlight(key, 0.2, result="s_old", expires_at=60.25)
    pending.completed.set()
    _DEFAULT_SCHEMA_CACHE_FLIGHTS[key] = pending
    shared_default_schema_cache.set(key, "s_old")
    if not supports_add:
        mocker.patch.object(
            shared_default_schema_cache, "add", side_effect=NotImplementedError
        )
    assert _read_default_schema(key) == "s_old"
    assert database.get_default_schema_from_engine(None) == "main"
    assert shared_default_schema_cache.get(key)["schema"] == "main"
    for _ in range(8):
        assert _read_default_schema(key) == "main"
    assert pending.expires_at == 60.25


def test_get_pk_constraint_keeps_json_native_values(mocker: MockerFixture) -> None:
    """
    Reflected primary keys keep their column names, name and dialect options.
    """
    database = Database(
        database_name="db",
        sqlalchemy_uri="postgresql://user:password@host:5432/examples",
    )
    get_inspector = mocker.patch.object(database, "get_inspector")
    with get_inspector() as inspector:
        inspector.get_pk_constraint.return_value = {
            "constrained_columns": ["id"],
            "name": "users_pkey",
            "comment": None,
            "dialect_options": {"postgresql_include": []},
            "odd": Decimal("1.5"),
            "unserializable": object(),
        }

    assert database.get_pk_constraint(Table("users", "public")) == {
        "constrained_columns": ["id"],
        "name": "users_pkey",
        "comment": None,
        "dialect_options": {"postgresql_include": []},
        "odd": 1.5,
        "unserializable": None,
    }


def test_get_table_metadata_reports_reflected_primary_key(
    mocker: MockerFixture,
) -> None:
    """
    ``get_table_metadata`` reports a reflected primary key under
    ``column_names`` with ``type`` ``"pk"``, and lists it among the keys.
    """
    from superset.databases.utils import get_table_metadata

    database = Database(
        database_name="db",
        sqlalchemy_uri="postgresql://user:password@host:5432/examples",
    )
    get_inspector = mocker.patch.object(database, "get_inspector")
    with get_inspector() as inspector:
        inspector.get_pk_constraint.return_value = {
            "constrained_columns": ["id"],
            "name": "users_pkey",
        }
    # The primary key is read for real, through the mocked inspector. The other
    # lookups are mocked: they are not under test, and ``select_star`` would
    # need a real engine to build its query.
    mocker.patch.object(
        database,
        "get_columns",
        return_value=[{"column_name": "id", "type": "INTEGER"}],
    )
    mocker.patch.object(database, "get_foreign_keys", return_value=[])
    mocker.patch.object(database, "get_indexes", return_value=[])
    mocker.patch.object(database, "get_table_comment", return_value=None)
    mocker.patch.object(database, "select_star", return_value="SELECT 1")

    metadata = get_table_metadata(database, Table("users", "public"))

    # ``constrained_columns`` becomes ``column_names``, and the same key is
    # listed in ``indexes`` and on the ``id`` column's ``keys``.
    primary_key = {"column_names": ["id"], "name": "users_pkey", "type": "pk"}
    assert metadata["primaryKey"] == primary_key
    assert metadata["indexes"] == [primary_key]
    assert metadata["columns"][0]["keys"] == [primary_key]
