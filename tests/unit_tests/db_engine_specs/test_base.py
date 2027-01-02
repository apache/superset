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

# pylint: disable=import-outside-toplevel, protected-access

from __future__ import annotations

import importlib
import json  # noqa: TID251
import re
from datetime import timedelta
from textwrap import dedent
from typing import Any, cast
from urllib.parse import parse_qs, urlparse

import pytest
import sqlalchemy as sqla
from pytest_mock import MockerFixture
from sqlalchemy import Boolean, Column, column, create_engine, Integer, text, types
from sqlalchemy.dialects import sqlite
from sqlalchemy.engine.url import make_url, URL
from sqlalchemy.sql import sqltypes

from superset.db_engine_specs.athena import AthenaEngineSpec
from superset.db_engine_specs.base import (
    BaseEngineSpec,
    BasicParametersType,
    convert_inspector_columns,
    reuse_discovered_default_schema,
)
from superset.db_engine_specs.bigquery import BigQueryEngineSpec
from superset.db_engine_specs.couchbase import CouchbaseEngineSpec
from superset.db_engine_specs.crate import CrateEngineSpec
from superset.db_engine_specs.druid import DruidEngineSpec
from superset.db_engine_specs.kusto import KustoKqlEngineSpec
from superset.db_engine_specs.pinot import PinotEngineSpec
from superset.db_engine_specs.snowflake import SnowflakeEngineSpec
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import (
    OAuth2Error,
    OAuth2RedirectError,
    SupersetGenericDBErrorException,
)
from superset.models.core import Database
from superset.security.guest_token import GuestToken, GuestUser
from superset.sql.parse import Table
from superset.superset_typing import (
    OAuth2ClientConfig,
    OAuth2State,
    ResultSetColumnType,
    SQLAColumnType,
)
from superset.utils.core import FilterOperator, GenericDataType
from superset.utils.oauth2 import decode_oauth2_state
from tests.conftest import with_config
from tests.unit_tests.conftest import with_feature_flags
from tests.unit_tests.db_engine_specs.utils import assert_column_spec


def create_expected_superset_error(
    message: str,
    error_type: SupersetErrorType = SupersetErrorType.GENERIC_DB_ENGINE_ERROR,
    engine_name: str | None = None,
) -> SupersetError:
    """
    Helper function to create expected SupersetError objects for testing.
    """
    extra = {
        "engine_name": engine_name,
        "issue_codes": [
            {
                "code": 1002,
                "message": "Issue 1002 - The database returned an unexpected error.",
            }
        ],
    }

    return SupersetError(
        message=message,
        error_type=error_type,
        level=ErrorLevel.ERROR,
        extra=extra,
    )


def test_get_text_clause_with_colon() -> None:
    """
    Make sure text clauses are correctly escaped
    """
    text_clause = BaseEngineSpec.get_text_clause(
        "SELECT foo FROM tbl WHERE foo = '123:456')"
    )
    assert text_clause.text == "SELECT foo FROM tbl WHERE foo = '123\\:456')"


def test_normalize_custom_sql_metric_is_identity_by_default() -> None:
    """Unconfigured engines preserve custom metric SQL exactly."""
    expression: str = "DATE_TRUNC('QUARTER', created_at) /* keep */"

    assert BaseEngineSpec.normalize_custom_sql_metric(expression) == expression


def test_validate_db_uri(mocker: MockerFixture) -> None:
    """
    Ensures that the `validate_database_uri` method invokes the validator correctly
    """

    def mock_validate(sqlalchemy_uri: URL) -> None:
        raise ValueError("Invalid URI")

    mocker.patch(
        "flask.current_app.config",
        {"DB_SQLA_URI_VALIDATOR": mock_validate},
    )

    with pytest.raises(ValueError):  # noqa: PT011
        BaseEngineSpec.validate_database_uri(URL.create("sqlite"))


@pytest.mark.parametrize("functions", [["url"], ("url",)])
def test_get_disallowed_sql_functions_accepts_sequences(
    mocker: MockerFixture, functions: list[str] | tuple[str, ...]
) -> None:
    """Configured sequences are accepted for inherited engine entries."""
    from superset.db_engine_specs.clickhouse import ClickHouseConnectEngineSpec

    mocker.patch(
        "flask.current_app.config",
        {"DISALLOWED_SQL_FUNCTIONS": {"clickhouse": functions}},
    )
    assert ClickHouseConnectEngineSpec.get_disallowed_sql_functions() == {"url"}


def test_get_disallowed_sql_functions_inherits_through_hierarchy(
    mocker: MockerFixture,
) -> None:
    """
    A dialect engine spec resolves the functions configured for the engine
    strings it inherits, not only those keyed under its own ``engine`` string.
    """
    from superset.db_engine_specs.clickhouse import (
        ClickHouseConnectEngineSpec,
        ClickHouseEngineSpec,
    )
    from superset.db_engine_specs.mariadb import MariaDBEngineSpec
    from superset.db_engine_specs.mysql import MySQLEngineSpec

    mocker.patch(
        "flask.current_app.config",
        {
            "DISALLOWED_SQL_FUNCTIONS": {
                "mysql": {"load_file", "version"},
                "clickhouse": {"url"},
            }
        },
    )

    # ``mariadb`` subclasses ``mysql`` but carries its own ``engine`` string, so
    # a direct keyed lookup would miss ``mysql``'s configured functions.
    assert MariaDBEngineSpec.engine == "mariadb"
    assert MariaDBEngineSpec.get_disallowed_sql_functions() == {"load_file", "version"}

    # ``clickhousedb`` (the modern connect driver) subclasses ``clickhouse``.
    assert ClickHouseConnectEngineSpec.engine == "clickhousedb"
    assert ClickHouseConnectEngineSpec.get_disallowed_sql_functions() == {"url"}

    # A parent engine that owns its entry still resolves exactly that set.
    assert MySQLEngineSpec.get_disallowed_sql_functions() == {"load_file", "version"}
    assert ClickHouseEngineSpec.get_disallowed_sql_functions() == {"url"}

    # An engine with no configured entry anywhere in its hierarchy resolves empty.
    assert BaseEngineSpec.get_disallowed_sql_functions() == set()


@pytest.mark.parametrize(
    "original,expected",
    [
        (
            dedent(
                """
with currency as
(
select 'INR' as cur
)
select * from currency
"""
            ),
            None,
        ),
        (
            "SELECT 1 as cnt",
            None,
        ),
        (
            dedent(
                """
select 'INR' as cur
union
select 'AUD' as cur
union
select 'USD' as cur
"""
            ),
            None,
        ),
    ],
)
def test_cte_query_parsing(original: types.TypeEngine, expected: str) -> None:
    actual = BaseEngineSpec.get_cte_query(original)
    assert actual == expected


@pytest.mark.parametrize(
    "native_type,sqla_type,attrs,generic_type,is_dttm",
    [
        ("SMALLINT", types.SmallInteger, None, GenericDataType.NUMERIC, False),
        ("TINYINT", types.SmallInteger, None, GenericDataType.NUMERIC, False),
        ("INTEGER", types.Integer, None, GenericDataType.NUMERIC, False),
        ("INT", types.Integer, None, GenericDataType.NUMERIC, False),
        ("INT64", types.Integer, None, GenericDataType.NUMERIC, False),
        ("BIGINT", types.BigInteger, None, GenericDataType.NUMERIC, False),
        ("DECIMAL", types.Numeric, None, GenericDataType.NUMERIC, False),
        ("NUMERIC", types.Numeric, None, GenericDataType.NUMERIC, False),
        ("REAL", types.REAL, None, GenericDataType.NUMERIC, False),
        ("DOUBLE PRECISION", types.Float, None, GenericDataType.NUMERIC, False),
        ("MONEY", types.Numeric, None, GenericDataType.NUMERIC, False),
        # String
        ("CHAR", types.String, None, GenericDataType.STRING, False),
        ("VARCHAR", types.String, None, GenericDataType.STRING, False),
        ("TEXT", types.String, None, GenericDataType.STRING, False),
        # Temporal
        ("DATE", types.Date, None, GenericDataType.TEMPORAL, True),
        ("TIMESTAMP", types.TIMESTAMP, None, GenericDataType.TEMPORAL, True),
        ("DATETIME", types.DateTime, None, GenericDataType.TEMPORAL, True),
        # INTERVAL starts with "int", so it must not be claimed by the
        # integer pattern above. Like TIME, it is not temporal: a duration
        # cannot be a dataset's time column.
        ("INTERVAL", types.Interval, None, GenericDataType.STRING, False),
        (
            "INTERVAL DAY TO SECOND",
            types.Interval,
            None,
            GenericDataType.STRING,
            False,
        ),
        # Time of day only: no date part, so not usable as a time column
        ("TIME", types.Time, None, GenericDataType.STRING, False),
        ("TIME WITH TIME ZONE", types.Time, None, GenericDataType.STRING, False),
        # Boolean
        ("BOOLEAN", types.Boolean, None, GenericDataType.BOOLEAN, False),
    ],
)
def test_get_column_spec(
    native_type: str,
    sqla_type: type[types.TypeEngine],
    attrs: dict[str, Any] | None,
    generic_type: GenericDataType,
    is_dttm: bool,
) -> None:
    from superset.db_engine_specs.databricks import (
        DatabricksNativeEngineSpec as spec,  # noqa: N813
    )

    assert_column_spec(spec, native_type, sqla_type, attrs, generic_type, is_dttm)


@pytest.mark.parametrize(
    "cols, expected_result",
    [
        (
            [SQLAColumnType(name="John", type="integer", is_dttm=False)],
            [
                ResultSetColumnType(
                    column_name="John", name="John", type="integer", is_dttm=False
                )
            ],
        ),
        (
            [SQLAColumnType(name="hugh", type="integer", is_dttm=False)],
            [
                ResultSetColumnType(
                    column_name="hugh", name="hugh", type="integer", is_dttm=False
                )
            ],
        ),
    ],
)
def test_convert_inspector_columns(
    cols: list[SQLAColumnType], expected_result: list[ResultSetColumnType]
):
    assert convert_inspector_columns(cols) == expected_result


def test_convert_inspector_columns_stringifies_sql_expressions() -> None:
    float_type = types.Float()
    date_type = types.Date()
    string_type = types.String()
    cols = cast(
        list[SQLAColumnType],
        [
            {
                "name": "total",
                "type": float_type,
                "nullable": False,
                "comment": None,
                "clickhouse_alias": text("price * qty"),
            },
            {
                "name": "day",
                "type": date_type,
                "clickhouse_materialized": text("toDate(ts)"),
                "clickhouse_ttl": text("day + toIntervalDay(30)"),
            },
            {"name": "note", "type": string_type, "server_default": text("'x'")},
        ],
    )

    assert convert_inspector_columns(cols) == [
        {
            "column_name": "total",
            "name": "total",
            "type": float_type,
            "nullable": False,
            "comment": None,
            "clickhouse_alias": "price * qty",
        },
        {
            "column_name": "day",
            "name": "day",
            "type": date_type,
            "clickhouse_materialized": "toDate(ts)",
            "clickhouse_ttl": "day + toIntervalDay(30)",
        },
        {
            "column_name": "note",
            "name": "note",
            "type": string_type,
            "server_default": "'x'",
        },
    ]


def test_select_star(mocker: MockerFixture) -> None:
    """
    Test the ``select_star`` method.
    """
    cols: list[ResultSetColumnType] = [
        {
            "column_name": "a",
            "name": "a",
            "type": sqltypes.String(),
            "nullable": True,
            "comment": None,
            "default": None,
            "precision": None,
            "scale": None,
            "max_length": None,
            "is_dttm": False,
        },
    ]

    # mock the database so we can compile the query
    database = mocker.MagicMock()
    database.compile_sqla_query = lambda query, catalog, schema: str(
        query.compile(dialect=sqlite.dialect())
    )

    dialect = sqlite.dialect()

    sql = BaseEngineSpec.select_star(
        database=database,
        table=Table("my_table", "my_schema", "my_catalog"),
        dialect=dialect,
        limit=100,
        show_cols=True,
        indent=True,
        latest_partition=False,
        cols=cols,
    )
    assert sql == "SELECT\n  a\nFROM my_schema.my_table\nLIMIT ?\nOFFSET ?"


def test_select_star_unparseable(mocker: MockerFixture) -> None:
    """
    ``select_star`` returns the compiled query unformatted when sqlglot can't
    parse it, instead of failing.

    Indenting is cosmetic, but the dataset API builds the preview query after
    the dataset is saved, so an error here used to leave a half-created dataset
    behind a "Fatal error".
    """
    database = mocker.MagicMock()
    database.compile_sqla_query = lambda query, catalog, schema: (
        "SELECT * FROM my_table ROWS 1 TO 100"
    )

    sql = BaseEngineSpec.select_star(
        database=database,
        table=Table("my_table"),
        dialect=sqlite.dialect(),
        limit=100,
        show_cols=False,
        indent=True,
        latest_partition=False,
    )

    assert sql == "SELECT * FROM my_table ROWS 1 TO 100"


def test_extra_table_metadata(mocker: MockerFixture) -> None:
    """
    Test the deprecated `extra_table_metadata` method.
    """

    class ThirdPartyDBEngineSpec(BaseEngineSpec):
        @classmethod
        def extra_table_metadata(
            cls,
            database: Database,
            table_name: str,
            schema_name: str | None,
        ) -> dict[str, Any]:
            return {"table": table_name, "schema": schema_name}

    database = mocker.MagicMock()
    warnings = mocker.patch("superset.db_engine_specs.base.warnings")

    assert ThirdPartyDBEngineSpec.get_extra_table_metadata(
        database,
        Table("table", "schema"),
    ) == {"table": "table", "schema": "schema"}

    assert (
        ThirdPartyDBEngineSpec.get_extra_table_metadata(
            database,
            Table("table", "schema", "catalog"),
        )
        == {}
    )

    warnings.warn.assert_called()


def test_get_default_catalog(mocker: MockerFixture) -> None:
    """
    Test the `get_default_catalog` method.
    """
    database = mocker.MagicMock()
    assert BaseEngineSpec.get_default_catalog(database) is None


def test_get_catalog_from_engine_params_url_database() -> None:
    """
    Test that `get_catalog_from_engine_params` returns the URL's database by default.
    """
    url = make_url("postgresql://user:pw@host/my_db")
    assert BaseEngineSpec.get_catalog_from_engine_params(url, {}) == "my_db"


def test_get_catalog_from_engine_params_no_database() -> None:
    """
    Test that `get_catalog_from_engine_params` returns `None` when the URL has no
    database, regardless of `connect_args` -- the base implementation ignores them.
    """
    url = make_url("postgresql://user:pw@host/")
    connect_args = {"database": "ignored"}
    assert BaseEngineSpec.get_catalog_from_engine_params(url, connect_args) is None


def test_quote_table() -> None:
    """
    Test the `quote_table` function.
    """

    dialect = sqlite.dialect()

    assert BaseEngineSpec.quote_table(Table("table"), dialect) == '"table"'
    assert (
        BaseEngineSpec.quote_table(Table("table", "schema"), dialect)
        == 'schema."table"'
    )
    assert (
        BaseEngineSpec.quote_table(Table("table", "schema", "catalog"), dialect)
        == 'catalog.schema."table"'
    )
    assert (
        BaseEngineSpec.quote_table(Table("ta ble", "sche.ma", 'cata"log'), dialect)
        == '"cata""log"."sche.ma"."ta ble"'
    )


def test_get_extra_params_malformed_json(mocker: MockerFixture) -> None:
    """
    Test that malformed JSON in `extra` raises a Superset exception instead of
    leaking the raw `JSONDecodeError`.
    """
    database = mocker.MagicMock(extra="{not valid json")

    with pytest.raises(SupersetGenericDBErrorException):
        BaseEngineSpec.get_extra_params(database)


def test_update_params_from_encrypted_extra_malformed_json(
    mocker: MockerFixture,
) -> None:
    """
    Test that malformed JSON in `encrypted_extra` raises a Superset exception
    instead of leaking the raw `JSONDecodeError`.
    """
    database = mocker.MagicMock(encrypted_extra="{not valid json")
    params: dict[str, Any] = {}

    with pytest.raises(SupersetGenericDBErrorException):
        BaseEngineSpec.update_params_from_encrypted_extra(database, params)

    assert params == {}


def test_mask_encrypted_extra() -> None:
    """
    Test that the private key is masked when the database is edited.
    """
    config = json.dumps(
        {
            "foo": "bar",
            "service_account_info": {
                "project_id": "black-sanctum-314419",
                "private_key": "SECRET",
            },
        }
    )

    assert BaseEngineSpec.mask_encrypted_extra(config) == json.dumps(
        {
            "foo": "XXXXXXXXXX",
            "service_account_info": "XXXXXXXXXX",
        }
    )


def test_unmask_encrypted_extra() -> None:
    """
    Test that the private key can be reused from the previous `encrypted_extra`.
    """
    old = json.dumps(
        {
            "foo": "bar",
            "service_account_info": {
                "project_id": "black-sanctum-314419",
                "private_key": "SECRET",
            },
        }
    )
    new = json.dumps(
        {
            "foo": "XXXXXXXXXX",
            "service_account_info": "XXXXXXXXXX",
        }
    )

    assert BaseEngineSpec.unmask_encrypted_extra(old, new) == json.dumps(
        {
            "foo": "bar",
            "service_account_info": {
                "project_id": "black-sanctum-314419",
                "private_key": "SECRET",
            },
        }
    )


def test_mask_encrypted_extra_oauth2_client_info_with_narrow_override() -> None:
    """
    Test that the OAuth2 client secret is masked even when an engine spec
    overrides `encrypted_extra_sensitive_fields` without including it.
    """

    class NarrowFieldsSpec(BaseEngineSpec):
        encrypted_extra_sensitive_fields = {"$.auth_params.password"}

    config = json.dumps(
        {
            "auth_params": {"password": "my_password"},
            "oauth2_client_info": {
                "id": "my_client_id",
                "secret": "my_client_secret",
            },
        }
    )

    assert NarrowFieldsSpec.mask_encrypted_extra(config) == json.dumps(
        {
            "auth_params": {"password": "XXXXXXXXXX"},
            "oauth2_client_info": {
                "id": "my_client_id",
                "secret": "XXXXXXXXXX",
            },
        }
    )


def test_mask_encrypted_extra_oauth2_client_info_without_sensitive_fields() -> None:
    """
    Test that the OAuth2 client secret is masked even when an engine spec
    declares no sensitive fields at all.
    """

    class NoFieldsSpec(BaseEngineSpec):
        encrypted_extra_sensitive_fields: set[str] = set()

    config = json.dumps(
        {
            "auth_params": {"password": "my_password"},
            "oauth2_client_info": {
                "id": "my_client_id",
                "secret": "my_client_secret",
            },
        }
    )

    assert NoFieldsSpec.mask_encrypted_extra(config) == json.dumps(
        {
            "auth_params": {"password": "my_password"},
            "oauth2_client_info": {
                "id": "my_client_id",
                "secret": "XXXXXXXXXX",
            },
        }
    )


@pytest.mark.parametrize(
    "masked_encrypted_extra,expected_result",
    [
        (
            {
                "$.credentials_info.private_key": "Private Key",
                "$.access_token": "Access Token",
            },
            {
                "$.credentials_info.private_key",
                "$.access_token",
                "$.oauth2_client_info.secret",
            },
        ),
        (
            {
                "$.credentials_info.private_key",
                "$.access_token",
            },
            {
                "$.credentials_info.private_key",
                "$.access_token",
                "$.oauth2_client_info.secret",
            },
        ),
        (
            None,
            {"$.*", "$.oauth2_client_info.secret"},
        ),
    ],
)
def test_encrypted_extra_sensitive_field_paths_from_dict(
    masked_encrypted_extra: set[str] | dict[str, str] | None,
    expected_result: set[str],
) -> None:
    """
    Test that `encrypted_extra_sensitive_field_paths` extracts the keys
    when `encrypted_extra_sensitive_fields` is a dict.
    """

    class DictFieldsSpec(BaseEngineSpec):
        if masked_encrypted_extra:
            encrypted_extra_sensitive_fields = masked_encrypted_extra

    assert DictFieldsSpec.encrypted_extra_sensitive_field_paths() == (
        expected_result | ALWAYS_MASKED_PATHS
    )


# Masked for every engine, whatever it declares: `Database` reads both blocks from
# any connection's `encrypted_extra`.
ALWAYS_MASKED_PATHS = {
    "$.oauth2_client_info.secret",
    "$.embedded_credentials.password",
    "$.embedded_credentials.privatekey_body",
    "$.embedded_credentials.privatekey_pass",
}


def test_secrets_are_masked_for_an_engine_that_declares_no_sensitive_fields() -> None:
    """
    The OAuth2 client secret and embedded credential are masked regardless.

    An engine with no sensitive fields of its own, or a deployment override that
    fails to load, must not return either in clear.
    """

    class NoSensitiveFieldsSpec(BaseEngineSpec):
        encrypted_extra_sensitive_fields: set[str] = set()

    masked_text = NoSensitiveFieldsSpec.mask_encrypted_extra(
        json.dumps(
            {
                "oauth2_client_info": {"id": "client", "secret": "s3cret"},
                "embedded_credentials": {"username": "svc", "password": "pw"},
            }
        )
    )
    assert masked_text is not None
    masked = json.loads(masked_text)

    assert masked["oauth2_client_info"] == {"id": "client", "secret": "XXXXXXXXXX"}
    assert masked["embedded_credentials"] == {
        "username": "svc",
        "password": "XXXXXXXXXX",
    }


def test_encrypted_extra_sensitive_field_labels_default() -> None:
    """
    The base spec labels the catch-all path generically, and the secrets every
    engine adds get readable defaults.
    """
    assert BaseEngineSpec.encrypted_extra_sensitive_field_labels() == {
        "$.*": "Encrypted Extra",
        "$.embedded_credentials.password": "Embedded guest password",
        "$.embedded_credentials.privatekey_body": "Embedded guest private key (PEM)",
        "$.embedded_credentials.privatekey_pass": (
            "Embedded guest private key passphrase"
        ),
        "$.oauth2_client_info.secret": "OAuth2 client secret",
    }


def test_encrypted_extra_sensitive_field_labels_from_set() -> None:
    """
    A spec declaring a set of paths gets the last path segment as the label.
    """

    class SetFieldsSpec(BaseEngineSpec):
        encrypted_extra_sensitive_fields = {"$.a.b"}

    labels = SetFieldsSpec.encrypted_extra_sensitive_field_labels()
    assert labels == {
        "$.a.b": "b",
        "$.embedded_credentials.password": "Embedded guest password",
        "$.embedded_credentials.privatekey_body": "Embedded guest private key (PEM)",
        "$.embedded_credentials.privatekey_pass": (
            "Embedded guest private key passphrase"
        ),
        "$.oauth2_client_info.secret": "OAuth2 client secret",
    }
    assert list(labels) == sorted(labels)


def test_encrypted_extra_sensitive_field_labels_from_dict() -> None:
    """
    A spec declaring a dict keeps its labels, and the keys are sorted by path.
    """

    class DictFieldsSpec(BaseEngineSpec):
        encrypted_extra_sensitive_fields = {"$.z": "Zed", "$.a.b": "Bee"}

    labels = DictFieldsSpec.encrypted_extra_sensitive_field_labels()
    assert labels == {
        "$.a.b": "Bee",
        "$.embedded_credentials.password": "Embedded guest password",
        "$.embedded_credentials.privatekey_body": "Embedded guest private key (PEM)",
        "$.embedded_credentials.privatekey_pass": (
            "Embedded guest private key passphrase"
        ),
        "$.oauth2_client_info.secret": "OAuth2 client secret",
        "$.z": "Zed",
    }
    assert list(labels) == sorted(labels)


def test_encrypted_extra_sensitive_field_labels_declared_label_wins() -> None:
    """
    A label the engine declares for a path that every engine adds overrides the
    default one.
    """

    class DeclaredSpec(BaseEngineSpec):
        encrypted_extra_sensitive_fields = {
            "$.oauth2_client_info.secret": "Client Secret",
            "$.embedded_credentials.password": "Guest Password",
        }

    assert DeclaredSpec.encrypted_extra_sensitive_field_labels() == {
        "$.embedded_credentials.password": "Guest Password",
        "$.embedded_credentials.privatekey_body": "Embedded guest private key (PEM)",
        "$.embedded_credentials.privatekey_pass": (
            "Embedded guest private key passphrase"
        ),
        "$.oauth2_client_info.secret": "Client Secret",
    }


def test_get_public_information_includes_sensitive_field_labels() -> None:
    """
    The engine information carries the sensitive fields so a client can render
    one input per stored secret before any value is revealed.
    """
    information = BaseEngineSpec.get_public_information()
    assert (
        information["encrypted_extra_sensitive_fields"]
        == BaseEngineSpec.encrypted_extra_sensitive_field_labels()
    )


def test_impersonate_user_backwards_compatible(mocker: MockerFixture) -> None:
    """
    Test that the `impersonate_user` method calls the original methods it replaced.
    """
    database = mocker.MagicMock()
    url = make_url("sqlite://foo.db")
    new_url = make_url("sqlite://bar.db")
    engine_kwargs = {"connect_args": {"user": "alice"}}

    get_url_for_impersonation = mocker.patch.object(
        BaseEngineSpec,
        "get_url_for_impersonation",
        return_value=new_url,
    )
    update_impersonation_config = mocker.patch.object(
        BaseEngineSpec,
        "update_impersonation_config",
    )
    signature = mocker.patch("superset.db_engine_specs.base.signature")
    signature().parameters = [
        "cls",
        "database",
        "connect_args",
        "uri",
        "username",
        "access_token",
    ]

    BaseEngineSpec.impersonate_user(database, "alice", "SECRET", url, engine_kwargs)

    get_url_for_impersonation.assert_called_once_with(url, True, "alice", "SECRET")
    update_impersonation_config.assert_called_once_with(
        database,
        {"user": "alice"},
        new_url,
        "alice",
        "SECRET",
    )


def test_impersonate_user_no_database(mocker: MockerFixture) -> None:
    """
    Test `impersonate_user` when `update_impersonation_config` has an old signature.
    """
    database = mocker.MagicMock()
    url = make_url("sqlite://foo.db")
    new_url = make_url("sqlite://bar.db")
    engine_kwargs = {"connect_args": {"user": "alice"}}

    get_url_for_impersonation = mocker.patch.object(
        BaseEngineSpec,
        "get_url_for_impersonation",
        return_value=new_url,
    )
    update_impersonation_config = mocker.patch.object(
        BaseEngineSpec,
        "update_impersonation_config",
    )
    signature = mocker.patch("superset.db_engine_specs.base.signature")
    signature().parameters = [
        "cls",
        "connect_args",
        "uri",
        "username",
        "access_token",
    ]

    BaseEngineSpec.impersonate_user(database, "alice", "SECRET", url, engine_kwargs)

    get_url_for_impersonation.assert_called_once_with(url, True, "alice", "SECRET")
    update_impersonation_config.assert_called_once_with(
        {"user": "alice"},
        new_url,
        "alice",
        "SECRET",
    )


def test_handle_boolean_filter_default_behavior() -> None:
    """
    Test that BaseEngineSpec uses IS operators for boolean filters by default.
    """
    # Create a mock SQLAlchemy column
    bool_col = Column("test_col", Boolean)

    # Test IS_TRUE filter - should use IS operator by default
    result_true = BaseEngineSpec.handle_boolean_filter(bool_col, "IS TRUE", True)
    assert hasattr(result_true, "left")  # IS comparison has left/right attributes
    assert hasattr(result_true, "right")

    # Test IS_FALSE filter - should use IS operator by default
    result_false = BaseEngineSpec.handle_boolean_filter(bool_col, "IS FALSE", False)
    assert hasattr(result_false, "left")
    assert hasattr(result_false, "right")


def test_handle_boolean_filter_with_equality() -> None:
    """
    Test that BaseEngineSpec can use equality operators when configured.
    """

    # Create a test engine spec that uses equality
    class TestEngineSpec(BaseEngineSpec):
        use_equality_for_boolean_filters = True

    bool_col = Column("test_col", Boolean)

    # Test with equality enabled
    result_true = TestEngineSpec.handle_boolean_filter(bool_col, "IS TRUE", True)
    # Equality comparison should have different structure than IS comparison
    assert str(type(result_true)).endswith("BinaryExpression'>")

    result_false = TestEngineSpec.handle_boolean_filter(bool_col, "IS FALSE", False)
    assert str(type(result_false)).endswith("BinaryExpression'>")


def test_handle_null_filter() -> None:
    """
    Test null/not null filter handling.
    """
    bool_col = Column("test_col", Boolean)

    # Test IS_NULL - use actual FilterOperator values
    result_null = BaseEngineSpec.handle_null_filter(bool_col, FilterOperator.IS_NULL)
    assert hasattr(result_null, "left")
    assert hasattr(result_null, "right")

    # Test IS_NOT_NULL
    result_not_null = BaseEngineSpec.handle_null_filter(
        bool_col, FilterOperator.IS_NOT_NULL
    )
    assert hasattr(result_not_null, "left")
    assert hasattr(result_not_null, "right")

    # Test invalid operator
    with pytest.raises(ValueError, match="Invalid null filter operator"):
        BaseEngineSpec.handle_null_filter(bool_col, "INVALID")  # type: ignore[arg-type]


def test_handle_comparison_filter() -> None:
    """
    Test comparison filter handling for all operators.
    """
    int_col = Column("test_col", Integer)

    # Test all comparison operators - use actual FilterOperator values
    operators_and_values = [
        (FilterOperator.EQUALS, 5),
        (FilterOperator.NOT_EQUALS, 5),
        (FilterOperator.GREATER_THAN, 5),
        (FilterOperator.LESS_THAN, 5),
        (FilterOperator.GREATER_THAN_OR_EQUALS, 5),
        (FilterOperator.LESS_THAN_OR_EQUALS, 5),
    ]

    for op, value in operators_and_values:
        result = BaseEngineSpec.handle_comparison_filter(int_col, op, value)
        # All comparison operators should return binary expressions
        assert str(type(result)).endswith("BinaryExpression'>")

    # Test invalid operator
    with pytest.raises(ValueError, match="Invalid comparison filter operator"):
        BaseEngineSpec.handle_comparison_filter(int_col, "INVALID", 5)  # type: ignore[arg-type]


def test_use_equality_for_boolean_filters_property() -> None:
    """
    Test that BaseEngineSpec has the correct default value for boolean filter property.
    """
    # Default should be False (use IS operators)
    assert BaseEngineSpec.use_equality_for_boolean_filters is False


def test_extract_errors(mocker: MockerFixture) -> None:
    """
    Test that error is extracted correctly when no custom error message is provided.
    """
    mocker.patch(
        "flask.current_app.config",
        {},
    )

    msg = "This connector does not support roles"
    result = BaseEngineSpec.extract_errors(Exception(msg))

    expected = create_expected_superset_error(
        message="This connector does not support roles",
        engine_name=None,
    )
    assert result == [expected]


@pytest.mark.parametrize(
    "context,expected_message",
    [
        pytest.param(
            None,
            "Connection refused on the wire",
            id="no_context",
        ),
        pytest.param(
            {"hostname": "db.example.com"},
            "Connection refused on the wire",
            id="partial_context",
        ),
        pytest.param(
            {"hostname": "db.example.com", "port": 5432},
            'Port 5432 on hostname "db.example.com" refused the connection.',
            id="full_context",
        ),
    ],
)
def test_extract_errors_missing_placeholder_falls_back_to_raw_message(
    mocker: MockerFixture,
    context: dict[str, Any] | None,
    expected_message: str,
) -> None:
    """
    A matched template whose placeholders the context and regex groups don't
    cover keeps its typed error but shows the driver's own message, rather
    than raising ``KeyError``.
    """
    mocker.patch("flask.current_app.config", {})

    class TestEngineSpec(BaseEngineSpec):
        engine_name = "ExampleEngine"
        custom_errors = {
            re.compile("Connection refused"): (
                'Port %(port)s on hostname "%(hostname)s" refused the connection.',
                SupersetErrorType.CONNECTION_PORT_CLOSED_ERROR,
                {},
            )
        }

    result = TestEngineSpec.extract_errors(
        Exception("Connection refused on the wire"), context
    )

    assert len(result) == 1
    assert result[0].error_type == SupersetErrorType.CONNECTION_PORT_CLOSED_ERROR
    assert result[0].message == expected_message
    assert (result[0].extra or {}).get("engine_name") == "ExampleEngine"


def test_extract_errors_regex_groups_fill_placeholders(
    mocker: MockerFixture,
) -> None:
    """
    Named regex groups still satisfy placeholders when the context is empty.
    """
    mocker.patch("flask.current_app.config", {})

    class TestEngineSpec(BaseEngineSpec):
        engine_name = "ExampleEngine"
        custom_errors = {
            re.compile(r"role (?P<role>\w+) is missing"): (
                'Role "%(role)s" does not exist.',
                SupersetErrorType.GENERIC_DB_ENGINE_ERROR,
                {},
            )
        }

    result = TestEngineSpec.extract_errors(Exception("role admin is missing"))

    assert result[0].message == 'Role "admin" does not exist.'


@with_config(
    {
        "CUSTOM_DATABASE_ERRORS": {
            "examples": {
                re.compile("This connector does not support roles"): (
                    "Custom error message",
                    SupersetErrorType.GENERIC_DB_ENGINE_ERROR,
                    {},
                )
            }
        }
    },
)
def test_extract_errors_from_config(mocker: MockerFixture) -> None:
    """
    Test that custom error messages are extracted correctly from app config
    using database_name.
    """

    class TestEngineSpec(BaseEngineSpec):
        engine_name = "ExampleEngine"

    msg = "This connector does not support roles"
    result = TestEngineSpec.extract_errors(Exception(msg), database_name="examples")

    expected = create_expected_superset_error(
        message="Custom error message",
        engine_name="ExampleEngine",
    )
    assert result == [expected]


@with_config(
    {
        "CUSTOM_DATABASE_ERRORS": {
            "examples": {
                re.compile("This connector does not support roles"): (
                    "Custom error message",
                    SupersetErrorType.GENERIC_DB_ENGINE_ERROR,
                    {},
                )
            }
        }
    },
)
def test_extract_errors_only_to_specified_database(mocker: MockerFixture) -> None:
    """
    Test that custom error messages are only applied to the specified database_name.
    """

    class TestEngineSpec(BaseEngineSpec):
        engine_name = "ExampleEngine"

    msg = "This connector does not support roles"
    # database_name doesn't match configured one, so default message is used
    result = TestEngineSpec.extract_errors(Exception(msg), database_name="examples_2")

    expected = create_expected_superset_error(
        message="This connector does not support roles",
        engine_name="ExampleEngine",
    )
    assert result == [expected]


@with_config(
    {
        "CUSTOM_DATABASE_ERRORS": {
            "examples": {
                re.compile(r'message="(?P<message>[^"]*)"'): (
                    'Unexpected error: "%(message)s"',
                    SupersetErrorType.GENERIC_DB_ENGINE_ERROR,
                    {
                        "custom_doc_links": [
                            {
                                "url": "https://example.com/docs",
                                "label": "Check documentation",
                            },
                        ],
                        "show_issue_info": False,
                    },
                )
            }
        }
    },
)
def test_extract_errors_from_config_with_regex(mocker: MockerFixture) -> None:
    """
    Test that custom error messages with regex, custom_doc_links,
    and show_issue_info are extracted correctly from config.
    """

    class TestEngineSpec(BaseEngineSpec):
        engine_name = "ExampleEngine"

    msg = (
        "db error: SomeUserError(type=USER_ERROR, name=TABLE_NOT_FOUND, "
        'message="line 3:6: Table '
        "'example_catalog.example_schema.example_table' does not exist"
        '", '
        "query_id=20250812_074513_00084_kju62)"
    )
    result = TestEngineSpec.extract_errors(Exception(msg), database_name="examples")

    assert result == [
        SupersetError(
            message=(
                'Unexpected error: "line 3:6: Table '
                "'example_catalog.example_schema.example_table' does not exist"
                '"'
            ),
            error_type=SupersetErrorType.GENERIC_DB_ENGINE_ERROR,
            level=ErrorLevel.ERROR,
            extra={
                "engine_name": "ExampleEngine",
                "issue_codes": [
                    {
                        "code": 1002,
                        "message": "Issue 1002 - The database returned an unexpected error.",  # noqa: E501
                    }
                ],
                "custom_doc_links": [
                    {
                        "url": "https://example.com/docs",
                        "label": "Check documentation",
                    },
                ],
                "show_issue_info": False,
            },
        )
    ]


@with_config({"CUSTOM_DATABASE_ERRORS": {"examples": "not a dict"}})
def test_extract_errors_with_non_dict_custom_errors(mocker: MockerFixture):
    """
    Test that extract_errors doesn't fail when custom database errors
    are in wrong format.
    """

    class TestEngineSpec(BaseEngineSpec):
        engine_name = "ExampleEngine"

    msg = "This connector does not support roles"
    result = TestEngineSpec.extract_errors(Exception(msg))

    expected = create_expected_superset_error(
        message="This connector does not support roles",
        engine_name="ExampleEngine",
    )
    assert result == [expected]


@with_config({"CUSTOM_DATABASE_ERRORS": {"examples": "not a dict"}})
def test_extract_errors_with_non_dict_engine_custom_errors(mocker: MockerFixture):
    """
    Test that extract_errors doesn't fail when database-specific custom errors
    are in wrong format.
    """

    class TestEngineSpec(BaseEngineSpec):
        engine_name = "ExampleEngine"

    msg = "This connector does not support roles"
    result = TestEngineSpec.extract_errors(Exception(msg), database_name="examples")

    expected = create_expected_superset_error(
        message="This connector does not support roles",
        engine_name="ExampleEngine",
    )
    assert result == [expected]


@with_config(
    {
        "CUSTOM_DATABASE_ERRORS": {
            "examples": {
                re.compile("This connector does not support roles"): (
                    "",
                    SupersetErrorType.GENERIC_DB_ENGINE_ERROR,
                    {},
                )
            }
        }
    },
)
def test_extract_errors_with_empty_custom_error_message(mocker: MockerFixture):
    """
    Test that when the custom error message is empty,
    the original error message is preserved.
    """

    class TestEngineSpec(BaseEngineSpec):
        engine_name = "ExampleEngine"

    msg = "This connector does not support roles"
    result = TestEngineSpec.extract_errors(Exception(msg), database_name="examples")

    expected = create_expected_superset_error(
        message="This connector does not support roles",
        engine_name="ExampleEngine",
    )
    assert result == [expected]


@with_config(
    {
        "CUSTOM_DATABASE_ERRORS": {
            "examples": {
                re.compile("connection error"): (
                    "Examples DB error message",
                    SupersetErrorType.GENERIC_DB_ENGINE_ERROR,
                    {},
                )
            },
            "examples_2": {
                re.compile("connection error"): (
                    "Examples_2 DB error message",
                    SupersetErrorType.GENERIC_DB_ENGINE_ERROR,
                    {},
                )
            },
        }
    },
)
def test_extract_errors_matches_database_name_selection(mocker: MockerFixture) -> None:
    """
    Test that custom error messages are matched by database_name.
    """

    class TestEngineSpec(BaseEngineSpec):
        engine_name = "ExampleEngine"

    msg = "connection error occurred"
    # When database_name is examples_2 we should get that specific message
    result = TestEngineSpec.extract_errors(Exception(msg), database_name="examples_2")

    expected = create_expected_superset_error(
        message="Examples_2 DB error message",
        engine_name="ExampleEngine",
    )
    assert result == [expected]


@with_config(
    {
        "CUSTOM_DATABASE_ERRORS": {
            "examples": {
                re.compile("connection error"): (
                    "Examples DB error message",
                    SupersetErrorType.GENERIC_DB_ENGINE_ERROR,
                    {},
                )
            },
        }
    },
)
def test_extract_errors_no_match_falls_back(mocker: MockerFixture) -> None:
    """
    Test that when database_name has no match, the original error message is preserved.
    """

    class TestEngineSpec(BaseEngineSpec):
        engine_name = "ExampleEngine"

    msg = "some other error"
    result = TestEngineSpec.extract_errors(Exception(msg), database_name="examples_2")

    expected = create_expected_superset_error(
        message="some other error",
        engine_name="ExampleEngine",
    )
    assert result == [expected]


@pytest.fixture(autouse=True)
def _mock_safe_oauth2_host(mocker: MockerFixture) -> None:
    """
    OAuth2 endpoint URIs are now validated via ``is_safe_host`` (real DNS
    resolution) before use. The test fixtures below use non-resolving
    example hostnames, so mock it the same way test_impala.py mocks it for
    its own SSRF check; SSRF-rejection behavior itself is covered by
    dedicated tests further down that override this per-test.
    """
    mocker.patch("superset.db_engine_specs.base.is_safe_host", return_value=True)


def test_get_oauth2_authorization_uri_standard_params(mocker: MockerFixture) -> None:
    """
    Test that BaseEngineSpec.get_oauth2_authorization_uri uses standard OAuth 2.0
    parameters only and does not include provider-specific params like prompt=consent.
    """
    config: OAuth2ClientConfig = {
        "id": "client-id",
        "secret": "client-secret",
        "scope": "read write",
        "redirect_uri": "http://localhost:8088/api/v1/database/oauth2/",
        "authorization_request_uri": "https://oauth.example.com/authorize",
        "token_request_uri": "https://oauth.example.com/token",
        "request_content_type": "json",
    }

    state: OAuth2State = {
        "database_id": 1,
        "user_id": 1,
        "default_redirect_uri": "http://localhost:8088/api/v1/oauth2/",
        "tab_id": "1234",
    }

    url = BaseEngineSpec.get_oauth2_authorization_uri(config, state)
    parsed = urlparse(url)
    assert parsed.netloc == "oauth.example.com"
    assert parsed.path == "/authorize"

    query = parse_qs(parsed.query)

    # Verify standard OAuth 2.0 parameters are included
    assert query["scope"][0] == "read write"
    assert query["response_type"][0] == "code"
    assert query["client_id"][0] == "client-id"
    assert query["redirect_uri"][0] == "http://localhost:8088/api/v1/database/oauth2/"
    encoded_state = query["state"][0].replace("%2E", ".")
    assert decode_oauth2_state(encoded_state) == state

    # Verify Google-specific parameters are NOT included (standard OAuth 2.0)
    assert "prompt" not in query
    assert "access_type" not in query
    assert "include_granted_scopes" not in query

    # Verify PKCE parameters are NOT included when code_verifier is not provided
    assert "code_challenge" not in query
    assert "code_challenge_method" not in query


def test_get_oauth2_authorization_uri_with_pkce(mocker: MockerFixture) -> None:
    """
    Test that BaseEngineSpec.get_oauth2_authorization_uri includes PKCE parameters
    when code_verifier is passed as a parameter (RFC 7636).
    """
    from urllib.parse import parse_qs, urlparse

    from superset.db_engine_specs.base import BaseEngineSpec
    from superset.utils.oauth2 import generate_code_challenge, generate_code_verifier

    config: OAuth2ClientConfig = {
        "id": "client-id",
        "secret": "client-secret",
        "scope": "read write",
        "redirect_uri": "http://localhost:8088/api/v1/database/oauth2/",
        "authorization_request_uri": "https://oauth.example.com/authorize",
        "token_request_uri": "https://oauth.example.com/token",
        "request_content_type": "json",
    }

    code_verifier = generate_code_verifier()
    state: OAuth2State = {
        "database_id": 1,
        "user_id": 1,
        "default_redirect_uri": "http://localhost:8088/api/v1/oauth2/",
        "tab_id": "1234",
    }

    url = BaseEngineSpec.get_oauth2_authorization_uri(
        config, state, code_verifier=code_verifier
    )
    parsed = urlparse(url)
    query = parse_qs(parsed.query)

    # Verify PKCE parameters are included (RFC 7636)
    assert "code_challenge" in query
    assert query["code_challenge_method"][0] == "S256"
    # Verify the code_challenge matches the expected value
    expected_challenge = generate_code_challenge(code_verifier)
    assert query["code_challenge"][0] == expected_challenge


@with_config({"DATABASE_OAUTH2_TIMEOUT": timedelta(seconds=30)})
def test_get_oauth2_token_without_pkce(mocker: MockerFixture) -> None:
    """
    Test that BaseEngineSpec.get_oauth2_token works without PKCE code_verifier.
    """
    from superset.db_engine_specs.base import BaseEngineSpec

    mock_post = _mock_requester(mocker).return_value.post
    mock_post.return_value.json.return_value = {
        "access_token": "test-access-token",  # noqa: S105
        "expires_in": 3600,
    }

    config: OAuth2ClientConfig = {
        "id": "client-id",
        "secret": "client-secret",
        "scope": "read write",
        "redirect_uri": "http://localhost:8088/api/v1/database/oauth2/",
        "authorization_request_uri": "https://oauth.example.com/authorize",
        "token_request_uri": "https://oauth.example.com/token",
        "request_content_type": "json",
    }

    result = BaseEngineSpec.get_oauth2_token(config, "auth-code")

    assert result["access_token"] == "test-access-token"  # noqa: S105
    # Verify code_verifier is NOT in the request body
    call_kwargs = mock_post.call_args
    request_body = call_kwargs.kwargs.get("json") or call_kwargs.kwargs.get("data")
    assert "code_verifier" not in request_body


@with_config({"DATABASE_OAUTH2_TIMEOUT": timedelta(seconds=30)})
def test_get_oauth2_token_with_pkce(mocker: MockerFixture) -> None:
    """
    Test BaseEngineSpec.get_oauth2_token includes code_verifier when provided.
    """
    from superset.db_engine_specs.base import BaseEngineSpec
    from superset.utils.oauth2 import generate_code_verifier

    mock_post = _mock_requester(mocker).return_value.post
    mock_post.return_value.json.return_value = {
        "access_token": "test-access-token",  # noqa: S105
        "expires_in": 3600,
    }

    config: OAuth2ClientConfig = {
        "id": "client-id",
        "secret": "client-secret",
        "scope": "read write",
        "redirect_uri": "http://localhost:8088/api/v1/database/oauth2/",
        "authorization_request_uri": "https://oauth.example.com/authorize",
        "token_request_uri": "https://oauth.example.com/token",
        "request_content_type": "json",
    }

    code_verifier = generate_code_verifier()
    result = BaseEngineSpec.get_oauth2_token(config, "auth-code", code_verifier)

    assert result["access_token"] == "test-access-token"  # noqa: S105
    # Verify code_verifier IS in the request body (PKCE)
    call_kwargs = mock_post.call_args
    request_body = call_kwargs.kwargs.get("json") or call_kwargs.kwargs.get("data")
    assert request_body["code_verifier"] == code_verifier


def test_get_oauth2_authorization_uri_additional_params(
    mocker: MockerFixture,
) -> None:
    """
    Test that a subclass can inject additional query params into the authorization URI
    via `oauth2_additional_auth_uri_query_params`.
    """
    from superset.db_engine_specs.base import BaseEngineSpec

    class CustomEngineSpec(BaseEngineSpec):
        oauth2_additional_auth_uri_query_params = {
            "prompt": "consent",
            "access_type": "offline",
        }

    config: OAuth2ClientConfig = {
        "id": "client-id",
        "secret": "client-secret",
        "scope": "read write",
        "redirect_uri": "http://localhost:8088/api/v1/database/oauth2/",
        "authorization_request_uri": "https://oauth.example.com/authorize",
        "token_request_uri": "https://oauth.example.com/token",
        "request_content_type": "json",
    }

    state: OAuth2State = {
        "database_id": 1,
        "user_id": 1,
        "default_redirect_uri": "http://localhost:8088/api/v1/oauth2/",
        "tab_id": "1234",
    }

    url = CustomEngineSpec.get_oauth2_authorization_uri(config, state)
    parsed = urlparse(url)
    query = parse_qs(parsed.query)

    # Standard params still present
    assert query["response_type"][0] == "code"
    assert query["client_id"][0] == "client-id"

    # Additional params included
    assert query["prompt"][0] == "consent"
    assert query["access_type"][0] == "offline"


@with_config({"DATABASE_OAUTH2_TIMEOUT": timedelta(seconds=30)})
def test_get_oauth2_token_additional_params(mocker: MockerFixture) -> None:
    """
    Test that a subclass can inject additional params into the token request body
    via `oauth2_additional_token_request_params`.
    """
    from superset.db_engine_specs.base import BaseEngineSpec

    class CustomEngineSpec(BaseEngineSpec):
        oauth2_additional_token_request_params = {
            "audience": "https://api.example.com",
        }

    mock_post = _mock_requester(mocker).return_value.post
    mock_post.return_value.json.return_value = {
        "access_token": "test-access-token",  # noqa: S105
        "expires_in": 3600,
    }

    config: OAuth2ClientConfig = {
        "id": "client-id",
        "secret": "client-secret",
        "scope": "read write",
        "redirect_uri": "http://localhost:8088/api/v1/database/oauth2/",
        "authorization_request_uri": "https://oauth.example.com/authorize",
        "token_request_uri": "https://oauth.example.com/token",
        "request_content_type": "json",
    }

    result = CustomEngineSpec.get_oauth2_token(config, "auth-code")

    assert result["access_token"] == "test-access-token"  # noqa: S105
    call_kwargs = mock_post.call_args
    request_body = call_kwargs.kwargs.get("json") or call_kwargs.kwargs.get("data")

    # Standard params still present
    assert request_body["grant_type"] == "authorization_code"
    assert request_body["client_id"] == "client-id"

    # Additional param included
    assert request_body["audience"] == "https://api.example.com"


@with_config({"DATABASE_OAUTH2_TIMEOUT": timedelta(seconds=30)})
def test_get_oauth2_fresh_token_success(mocker: MockerFixture) -> None:
    """
    Test that get_oauth2_fresh_token returns the token response on success.
    """
    from superset.db_engine_specs.base import BaseEngineSpec

    mock_post = _mock_requester(mocker).return_value.post
    mock_post.return_value.status_code = 200
    mock_post.return_value.json.return_value = {
        "access_token": "new-access-token",
        "expires_in": 3600,
    }

    config: OAuth2ClientConfig = {
        "id": "client-id",
        "secret": "client-secret",
        "scope": "read write",
        "redirect_uri": "http://localhost:8088/api/v1/database/oauth2/",
        "authorization_request_uri": "https://oauth.example.com/authorize",
        "token_request_uri": "https://oauth.example.com/token",
        "request_content_type": "json",
    }

    result = BaseEngineSpec.get_oauth2_fresh_token(config, "refresh-token")
    assert result == {"access_token": "new-access-token", "expires_in": 3600}


@with_config({"DATABASE_OAUTH2_TIMEOUT": timedelta(seconds=30)})
def test_get_oauth2_fresh_token_raises_on_invalid_grant(
    mocker: MockerFixture,
) -> None:
    """
    Test that a definitive refresh-token rejection requests interactive OAuth2.
    """
    from superset.db_engine_specs.base import BaseEngineSpec
    from superset.exceptions import OAuth2TokenRefreshError

    mock_post = _mock_requester(mocker).return_value.post
    mock_post.return_value.status_code = 400
    mock_post.return_value.json.return_value = {"error": "invalid_grant"}

    config: OAuth2ClientConfig = {
        "id": "client-id",
        "secret": "client-secret",
        "scope": "read write",
        "redirect_uri": "http://localhost:8088/api/v1/database/oauth2/",
        "authorization_request_uri": "https://oauth.example.com/authorize",
        "token_request_uri": "https://oauth.example.com/token",
        "request_content_type": "json",
    }

    with pytest.raises(OAuth2TokenRefreshError) as exc_info:
        BaseEngineSpec.get_oauth2_fresh_token(config, "refresh-token")

    assert "invalid_grant" not in str(exc_info.value.to_dict())


@pytest.mark.parametrize(
    "status_code,error", [(400, "temporarily_unavailable"), (401, "invalid_client")]
)
@with_config({"DATABASE_OAUTH2_TIMEOUT": timedelta(seconds=30)})
def test_get_oauth2_fresh_token_preserves_token_on_ambiguous_error(
    mocker: MockerFixture,
    status_code: int,
    error: str,
) -> None:
    """Non-invalid_grant responses remain ordinary provider failures."""
    from requests.exceptions import HTTPError

    from superset.db_engine_specs.base import BaseEngineSpec

    mock_post = _mock_requester(mocker).return_value.post
    mock_post.return_value.status_code = status_code
    mock_post.return_value.json.return_value = {"error": error}
    mock_post.return_value.raise_for_status.side_effect = HTTPError()

    config: OAuth2ClientConfig = {
        "id": "client-id",
        "secret": "client-secret",
        "scope": "read write",
        "redirect_uri": "http://localhost:8088/api/v1/database/oauth2/",
        "authorization_request_uri": "https://oauth.example.com/authorize",
        "token_request_uri": "https://oauth.example.com/token",
        "request_content_type": "json",
    }

    with pytest.raises(HTTPError):
        BaseEngineSpec.get_oauth2_fresh_token(config, "refresh-token")


@with_config({"DATABASE_OAUTH2_TIMEOUT": timedelta(seconds=30)})
def test_get_oauth2_fresh_token_raises_on_server_error(mocker: MockerFixture) -> None:
    """
    Test that get_oauth2_fresh_token raises HTTPError (not OAuth2TokenRefreshError)
    on 5xx.
    """
    from requests.exceptions import HTTPError

    from superset.db_engine_specs.base import BaseEngineSpec

    mock_post = _mock_requester(mocker).return_value.post
    mock_post.return_value.status_code = 500
    mock_post.return_value.raise_for_status.side_effect = HTTPError("500 Server Error")

    config: OAuth2ClientConfig = {
        "id": "client-id",
        "secret": "client-secret",
        "scope": "read write",
        "redirect_uri": "http://localhost:8088/api/v1/database/oauth2/",
        "authorization_request_uri": "https://oauth.example.com/authorize",
        "token_request_uri": "https://oauth.example.com/token",
        "request_content_type": "json",
    }

    with pytest.raises(HTTPError):
        BaseEngineSpec.get_oauth2_fresh_token(config, "refresh-token")


def _mock_requester(mocker: MockerFixture) -> Any:
    """
    Patch ``get_ssrf_safe_requester`` where ``base.py`` looks it up and
    return the mock, so callers can configure ``.return_value.post`` and/or
    assert whether (and how) a requester was obtained at all.
    """
    return mocker.patch("superset.db_engine_specs.base.get_ssrf_safe_requester")


def _oauth2_config_targeting(uri: str) -> OAuth2ClientConfig:
    return {
        "id": "client-id",
        "secret": "client-secret",
        "scope": "read write",
        "redirect_uri": "http://localhost:8088/api/v1/database/oauth2/",
        "authorization_request_uri": uri,
        "token_request_uri": uri,
        "request_content_type": "json",
    }


def test_get_oauth2_token_rejects_unsafe_host(mocker: MockerFixture) -> None:
    """
    ``token_request_uri`` can come from a database's own
    ``encrypted_extra.oauth2_client_info`` (editable by anyone with
    ``can_write`` on Database), and is POSTed to directly by this server
    carrying the connection's client_secret. An internal/private target
    must be refused rather than silently reaching it.
    """
    mocker.patch("superset.db_engine_specs.base.is_safe_host", return_value=False)
    mock_get_requester = _mock_requester(mocker)

    config = _oauth2_config_targeting("http://169.254.169.254/latest/meta-data/")

    with pytest.raises(OAuth2Error):
        BaseEngineSpec.get_oauth2_token(config, "code")

    mock_get_requester.assert_not_called()


def test_get_oauth2_fresh_token_rejects_unsafe_host(mocker: MockerFixture) -> None:
    """
    Same protection as ``get_oauth2_token``, for the refresh-token exchange.
    """
    mocker.patch("superset.db_engine_specs.base.is_safe_host", return_value=False)
    mock_get_requester = _mock_requester(mocker)

    config = _oauth2_config_targeting("http://10.0.0.5/token")

    with pytest.raises(OAuth2Error):
        BaseEngineSpec.get_oauth2_fresh_token(config, "refresh-token")

    mock_get_requester.assert_not_called()


def test_get_oauth2_authorization_uri_rejects_unsafe_host(
    mocker: MockerFixture,
) -> None:
    """
    ``authorization_request_uri`` is handed to the user's browser as a
    redirect target; an internal host would turn Superset into an open
    redirect into the internal network.
    """
    mocker.patch("superset.db_engine_specs.base.is_safe_host", return_value=False)

    config = _oauth2_config_targeting("http://192.168.1.1/authorize")
    state: OAuth2State = {
        "database_id": 1,
        "user_id": 1,
        "default_redirect_uri": "http://localhost:8088/api/v1/oauth2/",
        "tab_id": "1234",
    }

    with pytest.raises(OAuth2Error):
        BaseEngineSpec.get_oauth2_authorization_uri(config, state)


def test_oauth2_endpoint_rejects_non_http_scheme(mocker: MockerFixture) -> None:
    """
    A non-http(s) scheme is refused outright, before any host resolution.
    """
    is_safe_host = mocker.patch("superset.db_engine_specs.base.is_safe_host")
    mock_get_requester = _mock_requester(mocker)

    config = _oauth2_config_targeting("file:///etc/passwd")

    with pytest.raises(OAuth2Error):
        BaseEngineSpec.get_oauth2_token(config, "code")

    is_safe_host.assert_not_called()
    mock_get_requester.assert_not_called()


def test_oauth2_endpoint_allows_internal_host_when_configured(
    mocker: MockerFixture,
) -> None:
    """
    Operators with a legitimately internal IdP can opt out via
    DATABASE_OAUTH2_ALLOW_INTERNAL_HOSTS -- the host is not even checked
    once that's set.
    """
    mocker.patch.dict(
        "superset.db_engine_specs.base.app.config",
        {"DATABASE_OAUTH2_ALLOW_INTERNAL_HOSTS": True},
    )
    is_safe_host = mocker.patch("superset.db_engine_specs.base.is_safe_host")
    mock_get_requester = _mock_requester(mocker)
    mock_post = mock_get_requester.return_value.post
    mock_post.return_value.json.return_value = {
        "access_token": "access-token",
        "expires_in": 3600,
    }

    config = _oauth2_config_targeting("http://10.0.0.5/token")

    BaseEngineSpec.get_oauth2_token(config, "code")

    is_safe_host.assert_not_called()
    mock_get_requester.assert_called_once_with(allow_unsafe_hosts=True)
    mock_post.assert_called_once()


def test_oauth2_endpoint_scheme_check_applies_even_with_internal_hosts_allowed(
    mocker: MockerFixture,
) -> None:
    """
    DATABASE_OAUTH2_ALLOW_INTERNAL_HOSTS widens which *hosts* are acceptable,
    not which URI *schemes* are -- a non-http(s) scheme (e.g. ``file://``)
    must still be refused even when that flag is set.
    """
    mocker.patch.dict(
        "superset.db_engine_specs.base.app.config",
        {"DATABASE_OAUTH2_ALLOW_INTERNAL_HOSTS": True},
    )
    is_safe_host = mocker.patch("superset.db_engine_specs.base.is_safe_host")
    mock_get_requester = _mock_requester(mocker)

    config = _oauth2_config_targeting("file:///etc/passwd")

    with pytest.raises(OAuth2Error):
        BaseEngineSpec.get_oauth2_token(config, "code")

    is_safe_host.assert_not_called()
    mock_get_requester.assert_not_called()


def test_oauth2_endpoint_malformed_uri_raises_oauth2_error(
    mocker: MockerFixture,
) -> None:
    """
    ``urlparse`` raises a bare ``ValueError`` (not caught anywhere upstream
    of ``get_oauth2_authorization_uri``) for malformed IPv6 bracket syntax.
    That must surface as ``OAuth2Error`` rather than an uncaught ValueError.
    """
    is_safe_host = mocker.patch("superset.db_engine_specs.base.is_safe_host")

    config = _oauth2_config_targeting("http://[::1/authorize")
    state: OAuth2State = {
        "database_id": 1,
        "user_id": 1,
        "default_redirect_uri": "http://localhost:8088/api/v1/oauth2/",
        "tab_id": "1234",
    }

    with pytest.raises(OAuth2Error):
        BaseEngineSpec.get_oauth2_authorization_uri(config, state)

    is_safe_host.assert_not_called()


def test_get_oauth2_token_does_not_follow_redirects(mocker: MockerFixture) -> None:
    """
    A hostname check alone doesn't stop a server at that (safe) host from
    responding with a 30x that redirects the actual request -- carrying
    ``client_secret`` -- to an internal target. The request must be made
    with ``allow_redirects=False``.
    """
    mocker.patch("superset.db_engine_specs.base.is_safe_host", return_value=True)
    mock_get_requester = _mock_requester(mocker)
    mock_post = mock_get_requester.return_value.post
    mock_post.return_value.json.return_value = {
        "access_token": "access-token",
        "expires_in": 3600,
    }

    config = _oauth2_config_targeting("https://oauth.example.com/token")

    BaseEngineSpec.get_oauth2_token(config, "code")

    mock_get_requester.assert_called_once_with(allow_unsafe_hosts=False)
    assert mock_post.call_args.kwargs["allow_redirects"] is False


def test_get_oauth2_fresh_token_does_not_follow_redirects(
    mocker: MockerFixture,
) -> None:
    """Same protection as ``get_oauth2_token``, for the refresh-token exchange."""
    mocker.patch("superset.db_engine_specs.base.is_safe_host", return_value=True)
    mock_get_requester = _mock_requester(mocker)
    mock_post = mock_get_requester.return_value.post
    mock_post.return_value.status_code = 200
    mock_post.return_value.json.return_value = {
        "access_token": "access-token",
        "expires_in": 3600,
    }

    config = _oauth2_config_targeting("https://oauth.example.com/token")

    BaseEngineSpec.get_oauth2_fresh_token(config, "refresh-token")

    mock_get_requester.assert_called_once_with(allow_unsafe_hosts=False)
    assert mock_post.call_args.kwargs["allow_redirects"] is False


def test_start_oauth2_dance_deferred_raises_without_committing(
    mocker: MockerFixture,
) -> None:
    """
    While the dance is deferred, it must fail without committing the caller's
    session or storing anything.
    """
    from superset.exceptions import OAuth2Error
    from superset.utils.oauth2 import defer_oauth2_dance

    key_value_dao = mocker.patch("superset.daos.key_value.KeyValueDAO")
    db = mocker.patch("superset.db_engine_specs.base.db")
    g = mocker.patch("superset.db_engine_specs.base.g")
    g.user.id = 1

    with defer_oauth2_dance(), pytest.raises(OAuth2Error):
        BaseEngineSpec.start_oauth2_dance(mocker.MagicMock())

    db.session.commit.assert_not_called()
    key_value_dao.create_entry.assert_not_called()


def test_start_oauth2_dance_uses_config_redirect_uri(mocker: MockerFixture) -> None:
    """
    Test that start_oauth2_dance uses DATABASE_OAUTH2_REDIRECT_URI config if set.
    """
    custom_redirect_uri = "https://proxy.example.com/oauth2/"

    mocker.patch(
        "flask.current_app.config",
        {
            "DATABASE_OAUTH2_REDIRECT_URI": custom_redirect_uri,
            "SECRET_KEY": "test-secret-key",
            "DATABASE_OAUTH2_JWT_ALGORITHM": "HS256",
            "DATABASE_OAUTH2_ALLOW_INTERNAL_HOSTS": True,
        },
    )
    mocker.patch("superset.daos.key_value.KeyValueDAO")
    mocker.patch("superset.db_engine_specs.base.db")

    g = mocker.patch("superset.db_engine_specs.base.g")
    g.user.id = 1

    database = mocker.MagicMock()
    database.id = 1
    database.get_oauth2_config.return_value = {
        "id": "client-id",
        "secret": "client-secret",
        "scope": "read write",
        "redirect_uri": "https://another-link.com",
        "authorization_request_uri": "https://oauth.example.com/authorize",
        "token_request_uri": "https://oauth.example.com/token",
    }

    with pytest.raises(OAuth2RedirectError) as exc_info:
        BaseEngineSpec.start_oauth2_dance(database)

    error = exc_info.value.error

    assert error.extra["redirect_uri"] == custom_redirect_uri


@with_config(
    {
        "SECRET_KEY": "test-secret-key",
        "DATABASE_OAUTH2_JWT_ALGORITHM": "HS256",
    }
)
def test_start_oauth2_dance_falls_back_to_url_for(mocker: MockerFixture) -> None:
    """
    Test that start_oauth2_dance falls back to url_for when no config is set.
    """
    fallback_uri = "http://localhost:8088/api/v1/database/oauth2/"

    mocker.patch(
        "superset.utils.oauth2.url_for",
        return_value=fallback_uri,
    )
    mocker.patch("superset.daos.key_value.KeyValueDAO")
    mocker.patch("superset.db_engine_specs.base.db")

    g = mocker.patch("superset.db_engine_specs.base.g")
    g.user.id = 1

    database = mocker.MagicMock()
    database.id = 1
    database.get_oauth2_config.return_value = {
        "id": "client-id",
        "secret": "client-secret",
        "scope": "read write",
        "redirect_uri": "https://another-link.com",
        "authorization_request_uri": "https://oauth.example.com/authorize",
        "token_request_uri": "https://oauth.example.com/token",
        "request_content_type": "json",
    }

    with pytest.raises(OAuth2RedirectError) as exc_info:
        BaseEngineSpec.start_oauth2_dance(database)

    error = exc_info.value.error

    assert error.extra["redirect_uri"] == fallback_uri


def test_get_table_names_strips_schema_with_regex_metacharacters(
    mocker: MockerFixture,
) -> None:
    """
    Test that get_table_names strips a schema prefix containing regex
    metacharacters without raising and without mangling unrelated names.
    """
    schema = "a.b(c)"

    inspector = mocker.MagicMock()
    inspector.get_table_names.return_value = [
        f"{schema}.orders",
        "axbc.other",
    ]

    database = mocker.MagicMock()

    spec = BaseEngineSpec
    mocker.patch.object(spec, "try_remove_schema_from_table_name", True)

    tables = spec.get_table_names(database, inspector, schema)

    # The real schema prefix is stripped; the look-alike name is left intact
    # because the metacharacters are escaped before being used as a regex.
    # "axbc.other" would match the old unescaped pattern ^a.b(c)\. and be
    # incorrectly stripped — the escaped version correctly preserves it.
    assert tables == {"orders", "axbc.other"}


def test_get_view_names_strips_schema_with_regex_metacharacters(
    mocker: MockerFixture,
) -> None:
    """
    Test that get_view_names strips a schema prefix containing regex
    metacharacters without raising and without mangling unrelated names.
    """
    schema = "a.b(c)"

    inspector = mocker.MagicMock()
    inspector.get_view_names.return_value = [
        f"{schema}.report",
        "axbc.other",
    ]

    database = mocker.MagicMock()

    spec = BaseEngineSpec
    mocker.patch.object(spec, "try_remove_schema_from_table_name", True)

    views = spec.get_view_names(database, inspector, schema)

    # "axbc.other" would match the old unescaped pattern ^a.b(c)\. and be
    # incorrectly stripped — the escaped version correctly preserves it.
    assert views == {"report", "axbc.other"}


def test_normalize_column_values_is_identity() -> None:
    """BaseEngineSpec.normalize_column_values must return the input unchanged."""
    values = [1, None, "text", 3.14]
    assert BaseEngineSpec.normalize_column_values(values) is values


def test_resolve_column_type_prefers_cursor_type() -> None:
    """cursor_type wins over pa_mapped when both are present."""
    assert BaseEngineSpec.resolve_column_type("INTEGER", "FLOAT") == "INTEGER"


def test_resolve_column_type_falls_back_to_pa_mapped() -> None:
    """pa_mapped is used when cursor_type is absent."""
    assert BaseEngineSpec.resolve_column_type(None, "FLOAT") == "FLOAT"


def test_resolve_column_type_returns_none_when_both_absent() -> None:
    """None is returned when neither source provides a type."""
    assert BaseEngineSpec.resolve_column_type(None, None) is None


def test_base_spec_supports_offset_default_true() -> None:
    """
    New engines opt-in to OFFSET support by default. Engines that do not
    support OFFSET (like Elasticsearch SQL) opt out explicitly.
    """
    from superset.db_engine_specs.base import BaseEngineSpec

    assert BaseEngineSpec.supports_offset is True


def test_base_spec_public_information_includes_supports_offset() -> None:
    """
    The supports_offset capability is exposed via get_public_information
    so the frontend can reason about it (e.g. future UI disablement).
    """
    from superset.db_engine_specs.base import BaseEngineSpec

    info = BaseEngineSpec.get_public_information()

    assert "supports_offset" in info
    assert info["supports_offset"] is True


def test_public_information_exposes_the_partition_mapping_capability() -> None:
    """
    The dataset editor re-derives partition mapping support from this when the
    owner switches a dataset to another database.
    """
    from superset.db_engine_specs.base import BaseEngineSpec
    from superset.db_engine_specs.hive import HiveEngineSpec

    base = BaseEngineSpec.get_public_information()
    assert base["supports_partition_filter_mapping"] is False
    assert base["partition_value_transform_default"] is None

    hive = HiveEngineSpec.get_public_information()
    assert hive["supports_partition_filter_mapping"] is True
    assert hive["partition_value_transform_default"] is None

    class EngineWithDefault(BaseEngineSpec):
        partition_value_transform_default = "bucket(:value)"

    assert (
        EngineWithDefault.get_public_information()["partition_value_transform_default"]
        == "bucket(:value)"
    )


def _parameters(encryption: bool) -> BasicParametersType:
    parameters: dict[str, Any] = {
        "username": "user",
        "password": "pwd",
        "host": "localhost",
        "port": 5432,
        "database": "db",
        "query": {},
        "encryption": encryption,
    }
    return cast(BasicParametersType, parameters)


def test_build_sqlalchemy_uri_omits_disable_parameters_by_default() -> None:
    """
    Specs that do not define ``encryption_disable_parameters`` must keep
    emitting nothing at all when encryption is off.
    """
    from superset.db_engine_specs.base import BasicParametersMixin

    class TestEngineSpec(BasicParametersMixin):
        engine = "testdb"
        encryption_parameters = {"sslmode": "require"}

    uri = TestEngineSpec.build_sqlalchemy_uri(_parameters(encryption=False))

    assert make_url(uri).query == {}


@pytest.mark.parametrize(
    "encryption,expected_query",
    [
        (True, {"sslmode": "require"}),
        (False, {"sslmode": "disable"}),
    ],
)
def test_build_sqlalchemy_uri_applies_disable_parameters(
    encryption: bool, expected_query: dict[str, str]
) -> None:
    from superset.db_engine_specs.base import BasicParametersMixin

    class TestEngineSpec(BasicParametersMixin):
        engine = "testdb"
        encryption_parameters = {"sslmode": "require"}
        encryption_disable_parameters = {"sslmode": "disable"}

    uri = TestEngineSpec.build_sqlalchemy_uri(_parameters(encryption=encryption))

    assert dict(make_url(uri).query) == expected_query


@pytest.mark.parametrize(
    "uri,expected_encryption",
    [
        ("testdb://user:pwd@localhost:5432/db?sslmode=require", True),
        ("testdb://user:pwd@localhost:5432/db?sslmode=disable", False),
    ],
)
def test_get_parameters_from_uri_strips_both_parameter_sets(
    uri: str, expected_encryption: bool
) -> None:
    """
    Both sets share a key with differing values, so neither may leak into
    ``query`` and reappear as a user-supplied extra parameter.
    """
    from superset.db_engine_specs.base import BasicParametersMixin

    class TestEngineSpec(BasicParametersMixin):
        engine = "testdb"
        encryption_parameters = {"sslmode": "require"}
        encryption_disable_parameters = {"sslmode": "disable"}

    parameters = TestEngineSpec.get_parameters_from_uri(uri)

    assert parameters["encryption"] is expected_encryption
    assert parameters["query"] == {}


def test_get_parameters_from_uri_keeps_unrelated_query_parameters() -> None:
    from superset.db_engine_specs.base import BasicParametersMixin

    class TestEngineSpec(BasicParametersMixin):
        engine = "testdb"
        encryption_parameters = {"sslmode": "require"}
        encryption_disable_parameters = {"sslmode": "disable"}

    parameters = TestEngineSpec.get_parameters_from_uri(
        "testdb://user:pwd@localhost:5432/db?sslmode=disable&application_name=superset"
    )

    assert parameters["query"] == {"application_name": "superset"}


def test_get_public_information_exposes_ansi_identifier_quote() -> None:
    """The base spec advertises ANSI double quotes for identifier quoting,
    escaped by doubling the closing character."""
    assert BaseEngineSpec.get_public_information()["identifier_quote"] == {
        "start": '"',
        "end": '"',
        "escape_by_doubling": True,
    }


def test_multivalue_columns_disabled_by_default() -> None:
    """Engines must opt in to multi-value support; base defaults to off."""
    assert BaseEngineSpec.supports_multivalue_columns is False


@pytest.mark.parametrize(
    "method", ["array_contains_any", "array_contains_all", "array_length"]
)
def test_array_capabilities_raise_when_unsupported(method: str) -> None:
    """Array capability methods raise NotImplementedError unless overridden."""
    from sqlalchemy import column

    fn = getattr(BaseEngineSpec, method)
    args = (column("c"), ["v"]) if "contains" in method else (column("c"),)
    with pytest.raises(NotImplementedError):
        fn(*args)


@pytest.mark.parametrize("aggregate", ["MEDIAN", "STDDEV_SAMP", "VAR_SAMP"])
def test_base_spec_extended_aggregation_func_defaults_to_unsupported(
    aggregate: str,
) -> None:
    """
    By default, an engine spec has no verified expression for the "extended"
    aggregates (MEDIAN/STDDEV_SAMP/VAR_SAMP) -- they must be explicitly opted
    into per engine spec, the same way `supports_grouping_sets` and
    `_time_grain_expressions` work. Silence here means "unsupported", not
    "untested" -- callers must not fall back to guessing SQL.
    """
    assert BaseEngineSpec.get_extended_aggregation_func(aggregate) is None


def test_base_spec_extended_aggregation_func_unknown_name_is_unsupported() -> None:
    """An aggregate name outside the known extended set is also just None."""
    assert BaseEngineSpec.get_extended_aggregation_func("NOT_A_REAL_AGGREGATE") is None


class _NoResultSetCursor:
    """
    A DB-API cursor after a statement that returns no rows (DDL/DML): the
    description is empty and, like mysql-connector, ibm_db, pyexasol and
    impyla, fetching raises instead of returning an empty list.
    """

    def __init__(self, description: list[Any] | None) -> None:
        self.description = description
        self.arraysize = 1

    def fetchall(self) -> list[tuple[Any, ...]]:
        raise RuntimeError("No result set to fetch from")

    def fetchmany(self, size: int | None = None) -> list[tuple[Any, ...]]:
        raise RuntimeError("No result set to fetch from")


@pytest.mark.parametrize(
    "spec_path",
    [
        "superset.db_engine_specs.base.BaseEngineSpec",
        "superset.db_engine_specs.mysql.MySQLEngineSpec",
        "superset.db_engine_specs.db2.Db2EngineSpec",
        "superset.db_engine_specs.exasol.ExasolEngineSpec",
        "superset.db_engine_specs.impala.ImpalaEngineSpec",
        "superset.db_engine_specs.postgres.PostgresEngineSpec",
        "superset.db_engine_specs.oracle.OracleEngineSpec",
        "superset.db_engine_specs.mssql.MssqlEngineSpec",
    ],
)
@pytest.mark.parametrize("description", [None, []])
@pytest.mark.parametrize("limit", [None, 100])
def test_fetch_data_no_result_set(
    spec_path: str, description: list[Any] | None, limit: int | None
) -> None:
    """
    Statements without a result set return no rows instead of failing after
    they have already executed.
    """
    module_name, class_name = spec_path.rsplit(".", 1)
    spec = getattr(importlib.import_module(module_name), class_name)

    assert spec.fetch_data(_NoResultSetCursor(description), limit) == []


def test_fetch_data_with_result_set(mocker: MockerFixture) -> None:
    """
    Rows are still fetched when the cursor describes a result set.
    """
    cursor = mocker.MagicMock()
    cursor.description = [("a", "INTEGER", None, None, None, None, True)]
    cursor.fetchall.return_value = [(1,), (2,)]

    assert BaseEngineSpec.fetch_data(cursor) == [(1,), (2,)]


class _EpochSpec(BaseEngineSpec):
    """Minimal spec implementing only ``epoch_to_dttm``, like most engines."""

    engine = "epoch"
    engine_name = "epoch"
    _time_grain_expressions = {
        None: "{col}",
        "P1D": "DATE_TRUNC('day', {col})",
    }

    @classmethod
    def epoch_to_dttm(cls) -> str:
        return "from_unixtime({col})"


@pytest.mark.parametrize(
    "pdf,time_grain,expected",
    [
        ("epoch_s", None, "from_unixtime(ts)"),
        ("epoch_ms", None, "from_unixtime(((ts)/1000))"),
        ("epoch_us", None, "from_unixtime(((((ts)/1000))/1000))"),
        (
            "epoch_us",
            "P1D",
            "DATE_TRUNC('day', from_unixtime(((((ts)/1000))/1000)))",
        ),
        (None, None, "ts"),
    ],
)
def test_get_timestamp_expr_epoch_formats(
    pdf: str | None, time_grain: str | None, expected: str
) -> None:
    """
    Every ``epoch_*`` python_date_format routes the raw column through the
    matching ``epoch*_to_dttm`` template before the time grain is applied; the
    default ``epoch_us_to_dttm`` reuses the millisecond template.
    """
    expr = _EpochSpec.get_timestamp_expr(column("ts"), pdf, time_grain)
    assert str(expr.compile(compile_kwargs={"literal_binds": True})) == expected


@pytest.mark.parametrize(
    "pdf,expected",
    [
        ("epoch_ms", "from_unixtime(((start_ms + offset_ms)/1000))"),
        ("epoch_us", "from_unixtime(((((start_ms + offset_ms)/1000))/1000))"),
    ],
)
def test_default_epoch_templates_scale_the_whole_expression(
    pdf: str, expected: str
) -> None:
    """
    The default templates parenthesize ``{col}`` before dividing, so a
    calculated column such as ``start_ms + offset_ms`` is scaled as a whole
    rather than only its last term.
    """
    template = getattr(_EpochSpec, f"{pdf}_to_dttm")()
    assert template.format(col="start_ms + offset_ms") == expected


@pytest.mark.parametrize(
    "spec,expected",
    [
        # engines relying on the default: their millisecond template is reused
        (AthenaEngineSpec, "from_unixtime((((({col})/1000))/1000))"),
        (CrateEngineSpec, "(({col})/1000)"),
        (DruidEngineSpec, "MILLIS_TO_TIMESTAMP((({col})/1000))"),
        (CouchbaseEngineSpec, "MILLIS_TO_STR((({col})/1000))"),
        # engines with a native microsecond conversion
        (BigQueryEngineSpec, "TIMESTAMP_MICROS({col})"),
        (SnowflakeEngineSpec, "DATEADD(US, {col}, '1970-01-01')"),
        (KustoKqlEngineSpec, "unixtime_microseconds_todatetime({col})"),
        (
            PinotEngineSpec,
            "DATETIMECONVERT({col}, '1:MICROSECONDS:EPOCH', "
            "'1:MICROSECONDS:EPOCH', '1:MICROSECONDS')",
        ),
    ],
)
def test_epoch_us_to_dttm(spec: type[BaseEngineSpec], expected: str) -> None:
    """
    ``epoch_us_to_dttm`` yields valid SQL for engines that override
    ``epoch_ms_to_dttm`` (via the default) and for engines with a native
    microsecond function (via their own override).
    """
    assert spec.epoch_us_to_dttm() == expected


def _guest_user(username: str = "guest_user") -> GuestUser:
    """
    Build an embedded guest principal, the way the guest-token loader would.
    """
    token: GuestToken = {
        "user": {"username": username},
        "resources": [],
        "rls_rules": [],
        "iat": 0,
        "exp": 1,
    }
    return GuestUser(token=token, roles=[])


@with_feature_flags(EMBEDDED_SUPERSET=True)
def test_needs_oauth2_for_a_logged_in_user(mocker: MockerFixture) -> None:
    """
    Test that a logged-in user hitting an OAuth2 error still starts the dance.
    """
    g = mocker.patch("superset.db_engine_specs.base.g")
    g.user = mocker.MagicMock(spec=["id", "username"])

    assert BaseEngineSpec.needs_oauth2(OAuth2RedirectError("url", "tab", "redirect"))


@with_feature_flags(EMBEDDED_SUPERSET=True)
def test_needs_oauth2_is_false_for_an_embedded_guest(mocker: MockerFixture) -> None:
    """
    Test that an embedded guest never triggers the OAuth2 dance.

    A guest authenticates with a guest token rather than a Superset account, so there
    is no per-user token to resolve and no way for them to authorize one. Before this
    guard, `start_oauth2_dance` read `g.user.id` -- which `GuestUser` does not define
    -- and the viewer got an `AttributeError` and a 500 instead of the driver's error.
    """
    g = mocker.patch("superset.db_engine_specs.base.g")
    g.user = _guest_user()

    assert not BaseEngineSpec.needs_oauth2(
        OAuth2RedirectError("url", "tab", "redirect")
    )


@with_feature_flags(EMBEDDED_SUPERSET=True)
def test_needs_oauth2_is_false_for_an_unrelated_exception(
    mocker: MockerFixture,
) -> None:
    """
    Test that a non-OAuth2 error is not treated as one, for either principal.
    """
    g = mocker.patch("superset.db_engine_specs.base.g")

    g.user = mocker.MagicMock(spec=["id", "username"])
    assert not BaseEngineSpec.needs_oauth2(ValueError("not an OAuth2 problem"))

    g.user = _guest_user()
    assert not BaseEngineSpec.needs_oauth2(ValueError("not an OAuth2 problem"))


def test_needs_oauth2_without_a_user(mocker: MockerFixture) -> None:
    """
    Test that a request with no user on `g` does not start the dance.
    """
    mocker.patch("superset.db_engine_specs.base.g", spec=[])

    assert not BaseEngineSpec.needs_oauth2(
        OAuth2RedirectError("url", "tab", "redirect")
    )


@with_config(
    {
        "SECRET_KEY": "test-secret-key",
        "DATABASE_OAUTH2_JWT_ALGORITHM": "HS256",
    }
)
def test_start_oauth2_dance_rejects_a_principal_without_an_id(
    mocker: MockerFixture,
) -> None:
    """
    Test that the dance fails legibly when the principal has no id.

    This is the backstop behind `needs_oauth2`: a caller that skips the guest check
    should get an `OAuth2Error` naming the problem, not an `AttributeError` raised
    while building the state dict.
    """
    mocker.patch("superset.daos.key_value.KeyValueDAO")
    mocker.patch("superset.db_engine_specs.base.db")

    g = mocker.patch("superset.db_engine_specs.base.g")
    g.user = _guest_user()

    database = mocker.MagicMock()
    database.id = 1

    with pytest.raises(OAuth2Error) as excinfo:
        BaseEngineSpec.start_oauth2_dance(database)

    assert "authenticated user with an id" in excinfo.value.error.extra["error"]


def test_apply_embedded_credentials_replaces_the_connection_identity(
    mocker: MockerFixture,
) -> None:
    """
    Test that the default implementation replaces, rather than merges, the identity.

    ``URL.set`` ignores ``password=None``, so merging would leave a credential that
    carries no password -- a key pair, say -- paired with the connection's own
    password. Everything else about the URL has to survive: a dropped query
    parameter here is a connection that silently loses its warehouse or role.
    """
    url = make_url(
        "snowflake://svc_user:svc_pass@xy12345.us-east-2.aws:443/ANALYTICS_DB"
        "?role=ANALYST&warehouse=COMPUTE_WH"
    )
    engine_kwargs: dict[str, Any] = {"connect_args": {}}

    applied_url, applied_kwargs = BaseEngineSpec.apply_embedded_credentials(
        mocker.MagicMock(),
        {"username": "embedded_svc", "auth_method": "keypair"},
        url,
        engine_kwargs,
    )

    assert applied_url.username == "embedded_svc"
    assert applied_url.password is None
    assert applied_url.host == "xy12345.us-east-2.aws"
    assert applied_url.port == 443
    assert applied_url.database == "ANALYTICS_DB"
    assert dict(applied_url.query) == {"role": "ANALYST", "warehouse": "COMPUTE_WH"}
    # The base implementation has no opinion about engine kwargs.
    assert applied_kwargs is engine_kwargs


def test_apply_embedded_credentials_sets_a_password_on_the_url(
    mocker: MockerFixture,
) -> None:
    """
    Test that a password credential lands on the URL, not in ``connect_args``.

    The per-process engine cache is keyed on the rendered URL and the engine kwargs.
    Putting the credential on the URL is what keeps a guest's engine and a logged-in
    user's engine on separate entries; moving it into ``connect_args`` would still be
    in the key today, but the URL is where the rest of the stack expects a
    connection's identity to be visible.
    """
    url = make_url("snowflake://svc_user:svc_pass@xy12345/DB")

    applied_url, _ = BaseEngineSpec.apply_embedded_credentials(
        mocker.MagicMock(),
        {"username": "embedded_svc", "password": "embedded_pw"},
        url,
        {},
    )

    assert applied_url.username == "embedded_svc"
    assert applied_url.password == "embedded_pw"  # noqa: S105


@pytest.mark.parametrize(
    "credentials,expected",
    [
        (
            {"username": "u", "password": "p"},
            {"username": "u", "password": "p"},
        ),
        (
            {"username": "u", "auth_method": "keypair", "privatekey_body": "PEM"},
            {
                "username": "u",
                "auth_method": "keypair",
                "privatekey_body": "PEM",
                "privatekey_pass": "",
            },
        ),
        ({"username": "   ", "password": "p"}, None),
        (
            {"username": " \t ", "auth_method": "keypair", "privatekey_body": "PEM"},
            None,
        ),
        (
            {"username": " u ", "password": " p "},
            {"username": " u ", "password": " p "},
        ),
        ({"username": "u"}, None),
        ({"password": "p"}, None),
        ({"username": "u", "auth_method": "keypair"}, None),
        ({"username": "u", "auth_method": "unknown", "password": "p"}, None),
        ("not a dict", None),
        (None, None),
    ],
)
def test_validate_embedded_credentials_default_rule(
    credentials: Any,
    expected: dict[str, str] | None,
) -> None:
    """
    Test the canonical credential shape every engine inherits.

    A half-filled credential resolves to ``None`` rather than being half-applied, so
    that a connection cannot end up authenticating with a username and no secret.
    """
    assert BaseEngineSpec.validate_embedded_credentials(credentials) == expected


def test_get_embedded_credential_cache_key_default() -> None:
    """
    Test that the default cache key is the configured identity.

    Not the requesting principal's: a ``GuestUser`` carries whatever username the
    guest token claims, so keying on that would let whoever mints the token choose
    which cache entry they read.
    """
    assert (
        BaseEngineSpec.get_embedded_credential_cache_key(
            {"username": "embedded_svc", "password": "embedded_pw"}
        )
        == "embedded:embedded_svc"
    )


@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=True, EMBEDDED_SUPERSET=True)
def test_an_opting_in_engine_gets_the_credential_field_without_an_override() -> None:
    """
    Test that opting a second engine in is a schema field, not a copied override.

    The ``x-encrypted-extra`` tagging and the feature-flag gating both live in the
    shared ``parameters_json_schema``, so an engine opts in by declaring the field
    and flipping ``supports_embedded_credential_fallback``. When each engine carried
    its own copy of that method, opting in meant duplicating all of it -- and the
    copies drifted.
    """
    from marshmallow import fields as ma_fields, Schema as MarshmallowSchema

    from superset.databases.types import EncryptedString
    from superset.db_engine_specs.postgres import PostgresEngineSpec

    class OptedInParametersSchema(MarshmallowSchema):
        host = ma_fields.Str()
        embedded_credentials = EncryptedString(required=False, allow_none=True)

    # Subclassing a spec that already mixes in `BasicParametersMixin`, which is how
    # a dynamic-parameters engine reaches `parameters_json_schema`. The opt-in is
    # the schema field plus the class attribute and nothing else.
    class OptedInEngineSpec(PostgresEngineSpec):
        engine = "optedin"
        engine_name = "Opted In"
        parameters_schema = OptedInParametersSchema()
        supports_embedded_credential_fallback = True

    field = OptedInEngineSpec.parameters_json_schema()["properties"][
        "embedded_credentials"
    ]

    assert field["x-encrypted-extra"] is True
    assert field["default"] == {"engine_oauth2_client_configured": False}


def test_expand_nested_columns_default_returns_input() -> None:
    """
    By default the columns inferred from ``cursor.description`` are kept as is.
    """
    columns = [
        ResultSetColumnType(name="a", column_name="a", type="INT", is_dttm=False)
    ]

    assert BaseEngineSpec.expand_nested_columns(object(), columns) is columns


def test_make_label_compatible_with_database(mocker: MockerFixture) -> None:
    """
    The database's maximum column name length decides when a label is hashed.
    """

    class ShortLabelsEngineSpec(BaseEngineSpec):
        max_column_name_length = 10

    database = mocker.MagicMock()
    assert BaseEngineSpec.get_max_column_name_length(database) is None
    assert ShortLabelsEngineSpec.get_max_column_name_length(database) == 10

    assert ShortLabelsEngineSpec.make_label_compatible("short", database) == "short"
    assert (
        ShortLabelsEngineSpec.make_label_compatible("a longer label", database)
        == "63a949e13b"
    )

    mocker.patch.object(
        ShortLabelsEngineSpec, "get_max_column_name_length", return_value=None
    )
    assert (
        ShortLabelsEngineSpec.make_label_compatible("a longer label", database)
        == "a longer label"
    )


def test_encrypted_extra_hints_disabled_or_unusable_input() -> None:
    """
    No hints are produced for a missing or malformed value, or a length of zero.
    """
    secret = json.dumps({"connect_args": {"jwt": "j" * 40}})

    assert DruidEngineSpec.encrypted_extra_hints(None, 4) == []
    assert DruidEngineSpec.encrypted_extra_hints("{not json", 4) == []
    assert DruidEngineSpec.encrypted_extra_hints(secret, 0) == []
    assert DruidEngineSpec.encrypted_extra_hints(secret, -1) == []


def test_encrypted_extra_hints_bigquery_private_key() -> None:
    """
    A service account key in PEM format is hinted by the end of its base64 body.
    """
    body = "MIIEvQIBADANBgkqhkiG9w0BAQEFAASC" * 50 + "Ab3dE"
    lines = [body[i : i + 64] for i in range(0, len(body), 64)]
    private_key = "\n".join(
        ["-----BEGIN PRIVATE KEY-----", *lines, "-----END PRIVATE KEY-----", ""]
    )
    config = json.dumps(
        {"credentials_info": {"type": "service_account", "private_key": private_key}}
    )

    assert BigQueryEngineSpec.encrypted_extra_hints(config, 5) == [
        {
            "path": "$.credentials_info.private_key",
            "label": "Service Account Private Key",
            "suffix": "Ab3dE",
            "expires_at": None,
            "expired": None,
        }
    ]


def test_encrypted_extra_hints_non_object_json() -> None:
    """
    Valid JSON that is not an object yields no hints.
    """
    assert DruidEngineSpec.encrypted_extra_hints("[1, 2]", 4) == []
    assert DruidEngineSpec.encrypted_extra_hints('"text"', 4) == []


def test_encrypted_extra_hints_label_falls_back_to_last_path_segment(
    mocker: MockerFixture,
) -> None:
    """
    Specs that declare their sensitive fields as a set get the field name as label.
    """
    mocker.patch.object(
        BaseEngineSpec,
        "encrypted_extra_sensitive_fields",
        {"$.credentials.token"},
    )
    config = json.dumps({"credentials": {"token": "t" * 20 + "ab3d"}})

    assert BaseEngineSpec.encrypted_extra_hints(config, 4) == [
        {
            "path": "$.credentials.token",
            "label": "token",
            "suffix": "ab3d",
            "expires_at": None,
            "expired": None,
        }
    ]


@pytest.mark.parametrize(
    "encrypted_extra", ["null", "[]", "42", '"str"', "{}", "{oops"]
)
def test_encrypted_extra_hints_unexpected_json(encrypted_extra: str) -> None:
    """
    JSON that is not an object with sensitive fields yields no hints and no error.
    """
    assert DruidEngineSpec.encrypted_extra_hints(encrypted_extra, 5) == []


def test_get_catalog_reference_schema() -> None:
    """
    An engine that doesn't say which schema a catalog gives a table named without
    one (``catalog..table``) leaves it unknown.
    """
    assert BaseEngineSpec.get_catalog_reference_schema("cat") is None


@pytest.mark.parametrize("entry_point", ["schema", "query_schema", "search_path"])
def test_default_schema_outside_cache_keys_uses_inspector(
    mocker: MockerFixture, app_context: None, entry_point: str
) -> None:
    """Non-cache callers retain the inspector boundary without creating engines."""
    database = Database(database_name="analytic", sqlalchemy_uri="sqlite://")
    get_inspector = mocker.patch.object(database, "get_inspector")
    get_inspector.return_value.__enter__.return_value.default_schema_name = "selected"
    get_engine = mocker.patch.object(
        database, "get_sqla_engine", side_effect=AssertionError("unexpected engine")
    )

    if entry_point == "query_schema":
        assert (
            database.resolve_query_default_schema("SELECT 1", None, "cat") == "selected"
        )
    elif entry_point == "search_path":
        assert database.get_search_path("cat") == (["selected"], {})
    else:
        assert database.get_default_schema("cat") == "selected"

    get_inspector.assert_called_once_with(catalog="cat")
    get_engine.assert_not_called()


@pytest.mark.parametrize("fail", [False, True])
def test_default_schema_cache_scope_restores_inspector_policy(
    mocker: MockerFixture, app_context: None, fail: bool
) -> None:
    """Nested cache collectors restore the caller's policy even after errors."""
    database = Database(database_name="analytic", sqlalchemy_uri="sqlite://")
    get_inspector = mocker.patch.object(database, "get_inspector")
    get_inspector.return_value.__enter__.return_value.default_schema_name = "selected"
    engine = create_engine("sqlite://")
    mocker.patch.object(database, "_get_sqla_engine", return_value=engine)
    try:
        with engine.connect():
            pass
        assert database.get_default_schema(None) == "selected"
        try:
            with reuse_discovered_default_schema():
                assert database.get_default_schema(None) == "main"
                with reuse_discovered_default_schema():
                    assert database.get_default_schema(None) == "main"
                assert database.get_default_schema(None) == "main"
                if fail:
                    raise ValueError("cache collection failed")
        except ValueError:
            assert fail
        assert database.get_default_schema(None) == "selected"
        assert get_inspector.call_count == 2
    finally:
        engine.dispose()


@pytest.mark.parametrize("initialized", [False, True])
@pytest.mark.parametrize("entry_point", ["schema", "query_schema", "search_path"])
@reuse_discovered_default_schema()
def test_default_schema_reuses_dialect_discovery(
    mocker: MockerFixture, app_context: None, initialized: bool, entry_point: str
) -> None:
    """Only the initial discovery needs an inspector connection."""
    database = Database(database_name="analytic", sqlalchemy_uri="sqlite://")
    engine = create_engine("sqlite://")
    mocker.patch.object(database, "_get_sqla_engine", return_value=engine)
    try:
        if initialized:
            with engine.connect():
                pass
        inspect = mocker.spy(sqla, "inspect")
        connect = mocker.spy(engine, "raw_connection")
        for _ in range(2):
            if entry_point == "query_schema":
                assert (
                    database.resolve_query_default_schema(
                        "SELECT * FROM physical", None, "catalog"
                    )
                    == "main"
                )
            elif entry_point == "search_path":
                assert database.get_search_path("catalog", ["physical"]) == (
                    ["main"],
                    {},
                )
            else:
                assert database.get_default_schema("catalog") == "main"
        assert connect.call_count == (0 if initialized else 1)
        if initialized:
            inspect.assert_not_called()
        else:
            inspect.assert_called_once_with(engine)
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    "error",
    [
        ConnectionError("database unreachable"),
        OAuth2Error("sign-in failed"),
        OAuth2RedirectError("https://example.com", "tab", "https://example.com"),
    ],
)
@reuse_discovered_default_schema()
def test_default_schema_cold_engine_preserves_error(
    mocker: MockerFixture, app_context: None, error: Exception
) -> None:
    """An unknown default must not be guessed, including on sign-in failures."""
    database = Database(database_name="analytic", sqlalchemy_uri="sqlite://")
    engine = create_engine("sqlite://")
    mocker.patch.object(database, "_get_sqla_engine", return_value=engine)
    mocker.patch.object(engine, "raw_connection", side_effect=error)
    try:
        assert engine.dialect.default_schema_name is None
        with pytest.raises(type(error)) as raised:
            BaseEngineSpec.get_default_schema(database, "catalog")
        assert raised.value is error
    finally:
        engine.dispose()


@pytest.mark.parametrize("default_schema, expected", [("main", ["main"]), (None, [])])
def test_get_search_path(
    mocker: MockerFixture, default_schema: str | None, expected: list[str]
) -> None:
    """
    An engine without a search path looks an unqualified table up in its default
    schema only, so it needn't look up which schema holds a table.
    """
    database = mocker.MagicMock()
    get_default_schema = mocker.patch.object(
        BaseEngineSpec, "get_default_schema", return_value=default_schema
    )

    assert BaseEngineSpec.get_search_path(database, "cat", ["sales"]) == (
        expected,
        {},
    )
    get_default_schema.assert_called_once_with(database, "cat")


def test_update_params_from_encrypted_extra_drops_the_embedded_credential(
    mocker: MockerFixture,
) -> None:
    """
    The fallback credential never becomes an engine kwarg.

    It is read by `Database._get_sqla_engine`, not by any driver; splatting it into
    `create_engine` kwargs would raise on every engine and leak it to the driver.
    """
    database = mocker.MagicMock()
    database.encrypted_extra = json.dumps(
        {
            "embedded_credentials": {"username": "svc", "password": "pw"},
            "connect_args": {"sslmode": "require"},
        }
    )
    params: dict[str, Any] = {}

    BaseEngineSpec.update_params_from_encrypted_extra(database, params)

    assert params == {"connect_args": {"sslmode": "require"}}


@pytest.mark.parametrize("catalog", [None, "sales", "Sales_Db", "a%b"])
def test_catalog_for_connection_preserves_other_engine_catalogs(
    catalog: str | None, mocker: MockerFixture
) -> None:
    """The database-aware hook changes no catalog outside Snowflake."""
    from sqlalchemy.engine.url import make_url

    from superset.db_engine_specs.base import BaseEngineSpec

    database = mocker.Mock()
    assert (
        BaseEngineSpec.get_catalog_for_connection(
            database, make_url("postgresql://user@host/sales"), catalog
        )
        == catalog
    )
    database.get_all_catalog_names.assert_not_called()


@pytest.mark.parametrize(
    "sql",
    ["", "   ", "-- a comment", "/* a comment */", ";"],
)
def test_get_limit_from_sql_no_statements(sql: str) -> None:
    """
    SQL with no executable statement (empty editor, whitespace only,
    comments only, or a bare semicolon) has no limit to extract.
    Indexing the last parsed statement used to raise ``IndexError``.
    """
    from superset.db_engine_specs.postgres import PostgresEngineSpec

    assert PostgresEngineSpec.get_limit_from_sql(sql) is None


def test_get_limit_from_sql_with_limit() -> None:
    from superset.db_engine_specs.postgres import PostgresEngineSpec

    assert PostgresEngineSpec.get_limit_from_sql("SELECT * FROM foo LIMIT 10") == 10


class _ArrowSpec(BaseEngineSpec):
    supports_arrow_result = True


def test_fetch_arrow_requires_engine_opt_in() -> None:
    import pyarrow as pa

    class _Cursor:
        description = [("a", "int")]

        def fetch_record_batch(self) -> pa.Table:
            return pa.table({"a": [1, 2, 3]})

    assert BaseEngineSpec.supports_arrow_result is False
    assert BaseEngineSpec.fetch_arrow(_Cursor()) is None
    table = _ArrowSpec.fetch_arrow(_Cursor())
    assert table is not None
    assert table.num_rows == 3


def test_fetch_arrow_none_for_a_row_only_cursor() -> None:
    class _RowCursor:
        description = [("a", 23)]

    assert _ArrowSpec.fetch_arrow(_RowCursor()) is None


def test_fetch_arrow_none_before_the_description_is_set() -> None:
    import pyarrow as pa

    class _Cursor:
        description = None

        def to_arrow_table(self) -> pa.Table:
            raise AssertionError("must not be read")

    assert _ArrowSpec.fetch_arrow(_Cursor()) is None


def test_fetch_arrow_skips_a_limited_table_only_fetch() -> None:
    """A table-only fetch would materialize every row, so ``limit`` skips it."""
    import pyarrow as pa

    class _Cursor:
        description = [("a", "int")]
        called = False

        def to_arrow_table(self) -> pa.Table:
            self.called = True
            return pa.table({"a": pa.array([1, 2, 3, 4, 5])})

    cursor = _Cursor()
    assert _ArrowSpec.fetch_arrow(cursor, limit=2) is None
    assert cursor.called is False

    table = _ArrowSpec.fetch_arrow(_Cursor())
    assert table is not None
    assert table.column("a").to_pylist() == [1, 2, 3, 4, 5]


def test_fetch_arrow_stops_reading_batches_at_the_limit() -> None:
    import pyarrow as pa

    batches = [
        pa.record_batch({"a": pa.array(range(i * 10, i * 10 + 10))}) for i in range(5)
    ]
    read = []

    class _Reader:
        schema = batches[0].schema

        def __iter__(self) -> Any:
            for batch in batches:
                read.append(batch)
                yield batch

        def read_all(self) -> pa.Table:
            return pa.Table.from_batches(batches)

    class _Cursor:
        description = [("a", "int")]

        def to_arrow_reader(self) -> _Reader:
            return _Reader()

    limited = _ArrowSpec.fetch_arrow(_Cursor(), limit=25)
    assert limited is not None
    assert limited.num_rows == 25
    assert len(read) == 3
    entire = _ArrowSpec.fetch_arrow(_Cursor())
    assert entire is not None
    assert entire.num_rows == 50
    empty = _ArrowSpec.fetch_arrow(_Cursor(), limit=0)
    assert empty is not None
    assert empty.num_rows == 0
    assert empty.schema == batches[0].schema


def test_fetch_arrow_maps_driver_errors(mocker: MockerFixture) -> None:
    class _Cursor:
        description = [("a", "int")]

        def to_arrow_table(self) -> Any:
            raise ValueError("boom")

    mapped = mocker.patch.object(
        _ArrowSpec, "get_dbapi_mapped_exception", return_value=RuntimeError("mapped")
    )
    with pytest.raises(RuntimeError, match="mapped"):
        _ArrowSpec.fetch_arrow(_Cursor())
    mapped.assert_called_once()


def test_get_datatype_from_arrow_field_reads_vendor_metadata() -> None:
    import pyarrow as pa

    tagged = pa.field("x", pa.int64(), metadata={b"VENDOR:type": b"bigint"})
    assert BaseEngineSpec.get_datatype_from_arrow_field(tagged) == "BIGINT"
    assert (
        BaseEngineSpec.get_datatype_from_arrow_field(pa.field("x", pa.int64())) is None
    )
