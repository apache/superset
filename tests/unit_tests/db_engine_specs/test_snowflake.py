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

import logging
from contextvars import Context
from datetime import datetime
from types import SimpleNamespace
from typing import Any, Optional, TYPE_CHECKING
from unittest import mock

import pytest
from pytest_mock import MockerFixture
from sqlalchemy.engine.url import make_url, URL

from superset.app import SupersetApp
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.superset_typing import OAuth2ClientConfig
from superset.utils import json
from tests.unit_tests.conftest import with_feature_flags
from tests.unit_tests.db_engine_specs.utils import assert_convert_dttm
from tests.unit_tests.fixtures.common import dttm  # noqa: F401

if TYPE_CHECKING:
    from superset.models.core import Database


@pytest.fixture
def catalog_connection_cache(
    app: SupersetApp, mocker: MockerFixture
) -> tuple["Database", dict[str, set[str]], mock.MagicMock]:
    """Use real catalog memoization and driver decoding, without a warehouse."""
    from flask_caching.backends import SimpleCache

    from superset.extensions import cache_manager
    from superset.models.core import Database

    mocker.patch.dict(app.extensions["cache"], {cache_manager.cache: SimpleCache()})
    database = Database(
        database_name="my_db",
        sqlalchemy_uri="snowflake://service:pass@account/sales",
    )
    # Unsaved databases skip the process engine cache, not catalog memoization.
    visible_catalogs = {"service": {"SALES"}}

    def create_engine(uri: URL, **kwargs: Any) -> mock.MagicMock:
        """Only database execution is simulated; inspect the effective identity."""
        engine = mocker.MagicMock()
        engine.url = uri
        engine.connect.return_value.__enter__.return_value.execute.side_effect = (
            lambda statement: [
                SimpleNamespace(name=name) for name in visible_catalogs[uri.username]
            ]
        )
        return engine

    mocker.patch.object(database.db_engine_spec, "validate_database_uri")
    engine_factory = mocker.patch(
        "superset.models.core.create_engine", side_effect=create_engine
    )
    mocker.patch("superset.models.core.sqla.event.listen")
    mocker.patch(
        "superset.models.core.sqla.inspect",
        side_effect=lambda engine: mocker.Mock(engine=engine),
    )
    return database, visible_catalogs, engine_factory


@pytest.mark.parametrize("catalog_cache_enabled", [False, True])
def test_catalog_connection_ignores_stale_listing(
    catalog_connection_cache: tuple["Database", dict[str, set[str]], mock.MagicMock],
    catalog_cache_enabled: bool,
) -> None:
    """A newly created physical name wins even while the shared listing is stale."""
    dialect = pytest.importorskip("snowflake.sqlalchemy.snowdialect")
    from superset.extensions import cache_manager

    database, visible_catalogs, engine_factory = catalog_connection_cache
    if catalog_cache_enabled:
        database.extra = '{"metadata_cache_timeout": {"catalog_cache_timeout": 86400}}'
    assert database.catalog_cache_enabled is catalog_cache_enabled
    assert database.get_all_catalog_names() == {"SALES"}
    assert cache_manager.cache.get("db:None:catalog_list") == {"SALES"}
    visible_catalogs["service"].add("sales")
    assert database.get_all_catalog_names(cache=False) == {"SALES", "sales"}
    assert database.get_all_catalog_names() == {"SALES"}

    database._get_sqla_engine(catalog="sales")
    uri = engine_factory.call_args.args[0]
    _, driver_args = dialect.SnowflakeDialect().create_connect_args(uri)
    driver_args.update(engine_factory.call_args.kwargs["connect_args"])
    assert driver_args["database"] == '"sales"'
    # Classification neither reads nor overwrites the dropdown's shared cache.
    assert cache_manager.cache.get("db:None:catalog_list") == {"SALES"}


@pytest.mark.parametrize("physical_visible", [False, True])
@with_feature_flags(IMPERSONATE_WITH_EMAIL_PREFIX=True)
def test_catalog_connection_listing_uses_connecting_identity(
    app: SupersetApp,
    mocker: MockerFixture,
    catalog_connection_cache: tuple["Database", dict[str, set[str]], mock.MagicMock],
    physical_visible: bool,
) -> None:
    """One user's cached visibility must not decide another user's catalog."""
    from flask import g

    dialect = pytest.importorskip("snowflake.sqlalchemy.snowdialect")
    database, visible_catalogs, engine_factory = catalog_connection_cache
    database.impersonate_user = True
    visible_catalogs["first"] = {"SALES"} if physical_visible else {"SALES", "sales"}
    visible_catalogs["second"] = {"SALES", "sales"} if physical_visible else {"SALES"}
    mocker.patch.object(database, "get_oauth2_config", return_value={"id": "test"})
    mocker.patch.object(database, "is_oauth2_enabled", return_value=True)
    mocker.patch(
        "superset.models.core.get_oauth2_access_token", return_value="test_token"
    )
    mocker.patch.object(
        database, "get_impersonation_username", side_effect=lambda uri: g.user.username
    )
    with app.test_request_context("/"):
        g.user = mocker.Mock(id=1, username="first")
        assert database.get_all_catalog_names() == visible_catalogs["first"]
        g.user = mocker.Mock(id=2, username="second")
        assert database.get_all_catalog_names() == visible_catalogs["first"]
        database._get_sqla_engine(catalog="sales")

    uri = engine_factory.call_args.args[0]
    _, driver_args = dialect.SnowflakeDialect().create_connect_args(uri)
    driver_args.update(engine_factory.call_args.kwargs["connect_args"])
    assert driver_args["user"] == "second"
    assert driver_args["database"] == ('"sales"' if physical_visible else "sales")
    # Discovery must authenticate as the second user, not the URI service user.
    assert [call.args[0].username for call in engine_factory.call_args_list] == [
        "first",
        "second",
        "second",
    ]


@pytest.mark.parametrize("physical_catalogs", [set(), {"SALES"}, {"SALES", "sales"}])
def test_connection_catalogs_memoized_per_identity(
    mocker: MockerFixture, physical_catalogs: set[str]
) -> None:
    """Repeated legacy selections list once, including an empty listing."""
    from flask import g

    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec
    from superset.models.core import Database

    database = Database(id=1, sqlalchemy_uri="snowflake://user:pass@account/sales")
    g.user = mocker.Mock(username="first")
    listing = mocker.patch.object(
        database, "get_all_catalog_names", return_value=physical_catalogs
    )
    expected = "sales" if "sales" in physical_catalogs else None
    for _ in range(2):
        assert (
            SnowflakeEngineSpec.get_catalog_for_connection(
                database, database.url_object, "sales"
            )
            == expected
        )
    listing.assert_called_once_with(cache=False)


@pytest.mark.parametrize("different_identity", ["user", "database"])
def test_connection_catalogs_separate_identities(
    mocker: MockerFixture, different_identity: str
) -> None:
    """A request cannot reuse another user's or database's physical names."""
    from flask import g

    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec
    from superset.models.core import Database

    first = Database(id=1, sqlalchemy_uri="snowflake://user:pass@account/sales")
    second = Database(
        id=2 if different_identity == "database" else 1,
        sqlalchemy_uri="snowflake://user:pass@account/sales",
    )
    first_listing = mocker.patch.object(
        first, "get_all_catalog_names", return_value={"SALES"}
    )
    second_listing = mocker.patch.object(
        second, "get_all_catalog_names", return_value={"SALES", "sales"}
    )
    g.user = mocker.Mock(username="first")
    assert SnowflakeEngineSpec._get_connection_catalogs(first) == {"SALES"}
    g.user = mocker.Mock(username="second" if different_identity == "user" else "first")
    for _ in range(2):
        assert SnowflakeEngineSpec._get_connection_catalogs(second) == {
            "SALES",
            "sales",
        }
    g.user = mocker.Mock(username="first")
    assert SnowflakeEngineSpec._get_connection_catalogs(first) == {"SALES"}
    first_listing.assert_called_once_with(cache=False)
    second_listing.assert_called_once_with(cache=False)


def test_connection_catalogs_without_app_context(mocker: MockerFixture) -> None:
    """Without Flask g, every lookup uses uncached identity-scoped discovery."""
    from flask import has_app_context

    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec
    from superset.models.core import Database

    database = Database(id=1, sqlalchemy_uri="snowflake://user:pass@account/sales")
    listing = mocker.patch.object(
        database, "get_all_catalog_names", side_effect=[{"SALES"}, {"SALES", "sales"}]
    )

    def lookup() -> None:
        """Run without inheriting the test fixture's application context."""
        assert not has_app_context()
        assert SnowflakeEngineSpec._get_connection_catalogs(database) == {"SALES"}
        assert SnowflakeEngineSpec._get_connection_catalogs(database) == {
            "SALES",
            "sales",
        }

    Context().run(lookup)
    assert listing.call_args_list == [mock.call(cache=False), mock.call(cache=False)]


def test_connection_catalogs_unsaved_database(mocker: MockerFixture) -> None:
    """Unsaved database objects must not collide or store listings on g."""
    from flask import g

    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec
    from superset.models.core import Database

    database = Database(sqlalchemy_uri="snowflake://user:pass@account/sales")
    listing = mocker.patch.object(
        database, "get_all_catalog_names", side_effect=[{"SALES"}, {"SALES", "sales"}]
    )
    assert database.id is None
    assert SnowflakeEngineSpec._get_connection_catalogs(database) == {"SALES"}
    assert SnowflakeEngineSpec._get_connection_catalogs(database) == {"SALES", "sales"}
    assert listing.call_args_list == [mock.call(cache=False), mock.call(cache=False)]
    assert "_snowflake_connection_catalogs" not in g


def test_connection_catalogs_new_app_context(
    app: SupersetApp, mocker: MockerFixture
) -> None:
    """Another request discovers fresh physical names, not an earlier listing."""
    from flask import g

    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec
    from superset.models.core import Database

    database = Database(id=1, sqlalchemy_uri="snowflake://user:pass@account/sales")
    listing = mocker.patch.object(
        database, "get_all_catalog_names", side_effect=[{"SALES"}, {"SALES", "sales"}]
    )
    for physical_catalogs in ({"SALES"}, {"SALES", "sales"}):
        with app.app_context():
            g.user = mocker.Mock(username="first")
            assert "_snowflake_connection_catalogs" not in g
            for _ in range(2):
                assert (
                    SnowflakeEngineSpec._get_connection_catalogs(database)
                    == physical_catalogs
                )
    assert listing.call_args_list == [mock.call(cache=False), mock.call(cache=False)]
    assert "_snowflake_connection_catalogs" not in g


def test_connection_catalogs_celery_task_context(mocker: MockerFixture) -> None:
    """AppContextTask reuses discovery inside a task, but not across tasks."""
    from flask import g, has_app_context

    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec
    from superset.extensions import celery_app
    from superset.models.core import Database
    from superset.utils.core import override_user

    database = Database(id=1, sqlalchemy_uri="snowflake://user:pass@account/sales")
    listing = mocker.patch.object(
        database, "get_all_catalog_names", side_effect=[{"SALES"}, {"SALES", "sales"}]
    )

    class CatalogTask(celery_app.Task):
        """Exercise the application's real task context wrapper without a broker."""

        def run(self) -> set[str]:
            """Discover twice under the identity restored by async query tasks."""
            assert has_app_context()
            assert "_snowflake_connection_catalogs" not in g
            with override_user(mocker.Mock(username="first")):
                catalogs = SnowflakeEngineSpec._get_connection_catalogs(database)
                assert (
                    SnowflakeEngineSpec._get_connection_catalogs(database) == catalogs
                )
                return catalogs

    CatalogTask.bind(celery_app)
    task = CatalogTask()

    def run_tasks() -> None:
        """Enter each task without the fixture's ambient application context."""
        assert not has_app_context()
        assert task() == {"SALES"}
        assert not has_app_context()
        assert task() == {"SALES", "sales"}
        assert not has_app_context()

    Context().run(run_tasks)
    assert listing.call_args_list == [mock.call(cache=False), mock.call(cache=False)]


@pytest.mark.parametrize(
    "target_type,expected_result",
    [
        ("Date", "TO_DATE('2019-01-02')"),
        ("DateTime", "CAST('2019-01-02T03:04:05.678900' AS DATETIME)"),
        ("TimeStamp", "TO_TIMESTAMP('2019-01-02T03:04:05.678900')"),
        ("TIMESTAMP_NTZ", "TO_TIMESTAMP('2019-01-02T03:04:05.678900')"),
        ("TIMESTAMP_LTZ", "TO_TIMESTAMP('2019-01-02T03:04:05.678900')"),
        ("TIMESTAMP_TZ", "TO_TIMESTAMP('2019-01-02T03:04:05.678900')"),
        ("TIMESTAMPLTZ", "TO_TIMESTAMP('2019-01-02T03:04:05.678900')"),
        ("TIMESTAMPNTZ", "TO_TIMESTAMP('2019-01-02T03:04:05.678900')"),
        ("TIMESTAMPTZ", "TO_TIMESTAMP('2019-01-02T03:04:05.678900')"),
        (
            "TIMESTAMP WITH LOCAL TIME ZONE",
            "TO_TIMESTAMP('2019-01-02T03:04:05.678900')",
        ),
        ("TIMESTAMP WITHOUT TIME ZONE", "TO_TIMESTAMP('2019-01-02T03:04:05.678900')"),
        ("UnknownType", None),
    ],
)
def test_convert_dttm(
    target_type: str,
    expected_result: Optional[str],
    dttm: datetime,  # noqa: F811
) -> None:
    from superset.db_engine_specs.snowflake import (
        SnowflakeEngineSpec as spec,  # noqa: N813
    )

    assert_convert_dttm(spec, target_type, expected_result, dttm)


def test_database_connection_test_mutator() -> None:
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec
    from superset.models.core import Database

    database = Database(sqlalchemy_uri="snowflake://abc")
    SnowflakeEngineSpec.mutate_db_for_connection_test(database)
    engine_params = json.loads(database.extra or "{}")

    assert {
        "engine_params": {"connect_args": {"validate_default_parameters": True}}
    } == engine_params


def test_extract_errors() -> None:
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec

    msg = "Object dumbBrick does not exist or not authorized."
    result = SnowflakeEngineSpec.extract_errors(Exception(msg))
    assert result == [
        SupersetError(
            message="dumbBrick does not exist in this database.",
            error_type=SupersetErrorType.OBJECT_DOES_NOT_EXIST_ERROR,
            level=ErrorLevel.ERROR,
            extra={
                "engine_name": "Snowflake",
                "issue_codes": [
                    {
                        "code": 1029,
                        "message": "Issue 1029 - The object does not exist in the given database.",  # noqa: E501
                    }
                ],
            },
        )
    ]

    msg = "syntax error line 1 at position 10 unexpected 'limited'."
    result = SnowflakeEngineSpec.extract_errors(Exception(msg))
    assert result == [
        SupersetError(
            message='Please check your query for syntax errors at or near "limited". Then, try running your query again.',  # noqa: E501
            error_type=SupersetErrorType.SYNTAX_ERROR,
            level=ErrorLevel.ERROR,
            extra={
                "engine_name": "Snowflake",
                "issue_codes": [
                    {
                        "code": 1030,
                        "message": "Issue 1030 - The query has a syntax error.",
                    }
                ],
            },
        )
    ]

    msg = (
        "000666 (57014): 01c8e209-0002-8567-0002-2fc603f6a006: "
        "Your account is suspended due to lack of payment method."
    )
    result = SnowflakeEngineSpec.extract_errors(Exception(msg))
    assert result == [
        SupersetError(
            message=(
                "This Snowflake account is suspended due to a lack of payment "
                "method. Please contact your Snowflake account administrator."
            ),
            error_type=SupersetErrorType.CONNECTION_DATABASE_PERMISSIONS_ERROR,
            level=ErrorLevel.ERROR,
            extra={
                "engine_name": "Snowflake",
                "issue_codes": [
                    {
                        "code": 1017,
                        "message": "Issue 1017 - User doesn't have the proper "
                        "permissions.",
                    }
                ],
            },
        )
    ]

    msg = (
        "390913 (08001): None: Failed to connect to DB: "
        "example-account.snowflakecomputing.com:443. "
        "Your free trial has ended and all of your virtual warehouses "
        "have been suspended. Add billing information in the Snowflake "
        "web UI to continue using the full set of Snowflake features."
    )
    result = SnowflakeEngineSpec.extract_errors(Exception(msg))
    assert result == [
        SupersetError(
            message=(
                "Your Snowflake trial has expired and your warehouses are "
                "suspended. The Snowflake account owner needs to add billing "
                "information in the Snowflake web UI to re-enable access."
            ),
            error_type=SupersetErrorType.CONNECTION_DATABASE_PERMISSIONS_ERROR,
            level=ErrorLevel.ERROR,
            extra={
                "engine_name": "Snowflake",
                "issue_codes": [
                    {
                        "code": 1017,
                        "message": "Issue 1017 - User doesn't have the proper "
                        "permissions.",
                    }
                ],
            },
        )
    ]


@mock.patch("sqlalchemy.engine.Engine.connect")
def test_get_cancel_query_id(engine_mock: mock.Mock) -> None:
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec
    from superset.models.sql_lab import Query

    query = Query()
    cursor_mock = engine_mock.return_value.__enter__.return_value
    cursor_mock.fetchone.return_value = [123]
    assert SnowflakeEngineSpec.get_cancel_query_id(cursor_mock, query) == 123


@mock.patch("sqlalchemy.engine.Engine.connect")
def test_cancel_query(engine_mock: mock.Mock) -> None:
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec
    from superset.models.sql_lab import Query

    query = Query()
    cursor_mock = engine_mock.return_value.__enter__.return_value
    assert SnowflakeEngineSpec.cancel_query(cursor_mock, query, "123") is True


@mock.patch("sqlalchemy.engine.Engine.connect")
def test_cancel_query_failed(engine_mock: mock.Mock) -> None:
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec
    from superset.models.sql_lab import Query

    query = Query()
    cursor_mock = engine_mock.raiseError.side_effect = Exception()
    assert SnowflakeEngineSpec.cancel_query(cursor_mock, query, "123") is False


def test_get_extra_params(mocker: MockerFixture) -> None:
    """
    Test the ``get_extra_params`` method.
    """
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec

    database = mocker.MagicMock()

    database.extra = {}
    assert SnowflakeEngineSpec.get_extra_params(database) == {
        "engine_params": {"connect_args": {"application": "Apache Superset"}}
    }

    database.extra = json.dumps(
        {
            "engine_params": {
                "connect_args": {"application": "Custom user agent", "foo": "bar"}
            }
        }
    )
    assert SnowflakeEngineSpec.get_extra_params(database) == {
        "engine_params": {
            "connect_args": {"application": "Custom user agent", "foo": "bar"}
        }
    }


def test_get_schema_from_engine_params() -> None:
    """
    Test the ``get_schema_from_engine_params`` method.
    """
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec

    assert (
        SnowflakeEngineSpec.get_schema_from_engine_params(
            make_url("snowflake://user:pass@account/database_name/default"),
            {},
        )
        == "default"
    )

    assert (
        SnowflakeEngineSpec.get_schema_from_engine_params(
            make_url("snowflake://user:pass@account/database_name"),
            {},
        )
        is None
    )

    assert (
        SnowflakeEngineSpec.get_schema_from_engine_params(
            make_url("snowflake://user:pass@account/"),
            {},
        )
        is None
    )


def test_adjust_engine_params_fully_qualified() -> None:
    """
    Test the ``adjust_engine_params`` method when the URL has catalog and schema.
    """
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec

    url = make_url("snowflake://user:pass@account/database_name/default")

    uri = SnowflakeEngineSpec.adjust_engine_params(url, {})[0]
    assert (
        uri.render_as_string(hide_password=False)
        == "snowflake://user:pass@account/database_name/default"
    )

    uri = SnowflakeEngineSpec.adjust_engine_params(
        url,
        {},
        schema="new_schema",
    )[0]
    assert (
        uri.render_as_string(hide_password=False)
        == "snowflake://user:pass@account/database_name/new_schema"
    )

    uri = SnowflakeEngineSpec.adjust_engine_params(
        url,
        {},
        catalog="new_catalog",
    )[0]
    assert (
        uri.render_as_string(hide_password=False)
        == 'snowflake://user:pass@account/"new_catalog"/default'
    )

    uri = SnowflakeEngineSpec.adjust_engine_params(
        url,
        {},
        catalog="new_catalog",
        schema="new_schema",
    )[0]
    assert (
        uri.render_as_string(hide_password=False)
        == 'snowflake://user:pass@account/"new_catalog"/new_schema'
    )


def test_adjust_engine_params_catalog_only() -> None:
    """
    Test the ``adjust_engine_params`` method when the URL has only the catalog.
    """
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec

    url = make_url("snowflake://user:pass@account/database_name")

    uri = SnowflakeEngineSpec.adjust_engine_params(url, {})[0]
    assert (
        uri.render_as_string(hide_password=False)
        == "snowflake://user:pass@account/database_name"
    )

    uri = SnowflakeEngineSpec.adjust_engine_params(
        url,
        {},
        schema="new_schema",
    )[0]
    assert (
        uri.render_as_string(hide_password=False)
        == "snowflake://user:pass@account/database_name/new_schema"
    )

    uri = SnowflakeEngineSpec.adjust_engine_params(
        url,
        {},
        catalog="new_catalog",
    )[0]
    assert (
        uri.render_as_string(hide_password=False)
        == 'snowflake://user:pass@account/"new_catalog"'
    )

    uri = SnowflakeEngineSpec.adjust_engine_params(
        url,
        {},
        catalog="new_catalog",
        schema="new_schema",
    )[0]
    assert (
        uri.render_as_string(hide_password=False)
        == 'snowflake://user:pass@account/"new_catalog"/new_schema'
    )


def test_get_catalog_reference_schema() -> None:
    """
    A two-dot name (``db..table``) reads the ``PUBLIC`` schema of the database,
    whatever the schema of the session.
    """
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec

    assert SnowflakeEngineSpec.get_catalog_reference_schema("OTHERDB") == "PUBLIC"


def test_get_default_catalog() -> None:
    """
    Test the ``get_default_catalog`` method.
    """
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec
    from superset.models.core import Database

    database = Database(
        database_name="my_db",
        sqlalchemy_uri="snowflake://user:pass@account/database_name",
    )
    assert SnowflakeEngineSpec.get_default_catalog(database) == "DATABASE_NAME"

    database = Database(
        database_name="my_db",
        sqlalchemy_uri="snowflake://user:pass@account/database_name/default",
    )
    assert SnowflakeEngineSpec.get_default_catalog(database) == "DATABASE_NAME"


@pytest.mark.parametrize(
    "identifier,expected",
    [
        ("sales", "SALES"),
        ("Sales", "SALES"),
        ("SALES", "SALES"),
        ('"sales"', "sales"),
        ('"Sales"', "Sales"),
        ("%22Sales%22", "Sales"),
        ('"a""b"', 'a"b'),
    ],
)
@pytest.mark.parametrize("schema", ["", "/public"])
def test_default_catalog_resolves_only_unquoted_identifiers(
    identifier: str, expected: str, schema: str
) -> None:
    """Resolve URI catalog identifiers without folding quoted database names."""
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec
    from superset.models.core import Database

    database = Database(
        database_name="my_db",
        sqlalchemy_uri=f"snowflake://user:pass@account/{identifier}{schema}",
    )
    assert SnowflakeEngineSpec.get_default_catalog(database) == expected


@pytest.mark.parametrize(
    "uri_catalog,catalog,expected",
    [
        # every spelling of an unquoted default folds onto its physical name
        ("sales", "SALES", "SALES"),
        ("sales", "sales", "SALES"),
        ("sales", "Sales", "SALES"),
        ("SALES", "sales", "SALES"),
        ("Sales", "sales", "SALES"),
        # a quoted default keeps its case; only that exact spelling matches
        ('"sales"', "sales", "sales"),
        ('"sales"', "SALES", "SALES"),
        ("%22Sales%22", '"Sales"', "Sales"),
        ("%22Sales%22", "%22Sales%22", "Sales"),
        # other catalogs are left as given
        ("sales", "marketing", "marketing"),
        ("sales", "Marketing", "Marketing"),
    ],
)
def test_normalize_catalog(uri_catalog: str, catalog: str, expected: str) -> None:
    """Fold the default catalog's spellings onto its stored name, nothing else."""
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec
    from superset.models.core import Database

    database = Database(
        database_name="my_db",
        sqlalchemy_uri=f"snowflake://user:pass@account/{uri_catalog}/public",
    )
    assert SnowflakeEngineSpec.normalize_catalog(database, catalog) == expected
    assert database.normalize_catalog(catalog) == expected


@pytest.mark.parametrize(
    "uri_catalog,selected_catalog,expected",
    [
        ('"Sales_Db"', None, "Sales_Db"),
        ("%22Sales_Db%22", None, "Sales_Db"),
        ('"sales_db"', None, "sales_db"),
        ("Sales_Db", None, "SALES_DB"),
        ("sales_db", None, "SALES_DB"),
        ("SALES_DB", "Sales_Db", "Sales_Db"),
        ("SALES_DB", "sales_db", "sales_db"),
        ("SALES_DB", "SALES_DB", "SALES_DB"),
        ("SALES_DB", 'a"b', 'a"b'),
        ("SALES_DB", '"Sales_Db"', '"Sales_Db"'),
    ],
)
@pytest.mark.parametrize("schema", [None, "public"])
def test_connection_catalog_preserves_physical_identity(
    uri_catalog: str,
    selected_catalog: str | None,
    expected: str,
    schema: str | None,
    mocker: MockerFixture,
) -> None:
    """SQL Lab reconnects using the exact default or listed physical catalog."""
    from urllib.parse import unquote

    from superset.models.core import Database

    database = Database(
        database_name="my_db",
        sqlalchemy_uri=f"snowflake://user:pass@account/{uri_catalog}",
    )
    # SQL Lab fills an omitted catalog from the default before opening an engine.
    catalog = selected_catalog or database.get_default_catalog()
    assert catalog == expected
    # Driver installation validation is independent of catalog selection.
    mocker.patch.object(database.db_engine_spec, "validate_database_uri")
    create_engine = mocker.patch("superset.models.core.create_engine")
    mocker.patch("superset.models.core.sqla.event.listen")
    database._get_sqla_engine(catalog=catalog, schema=schema)
    uri = create_engine.call_args.args[0]
    quoted_catalog = '"' + expected.replace('"', '""') + '"'
    assert unquote(uri.database.split("/", 1)[0]) == quoted_catalog
    assert (
        database.db_engine_spec.get_default_catalog(
            Database(sqlalchemy_uri=uri.render_as_string(hide_password=False))
        )
        == expected
    )
    assert database.db_engine_spec.get_schema_from_engine_params(uri, {}) == schema


@pytest.mark.parametrize(
    "uri_database,catalog,schema,expected",
    [
        # rows saved by earlier versions hold the URI identifier verbatim: keep it
        # unquoted, instead of connecting to a "sales" database that doesn't exist
        ("sales", "sales", None, "sales"),
        ("sales/marts", "sales", None, "sales/marts"),
        ("sales/marts", "sales", "other", "sales/other"),
        ("Sales_Db", "Sales_Db", None, "Sales_Db"),
        ("%22sales%22/marts", "sales", None, '"sales"/marts'),
        # resolved defaults and listed catalogs are physical names: quote them
        ("sales", "SALES", None, '"SALES"'),
        ("sales/marts", "SALES", None, '"SALES"/marts'),
        ("SALES", "SALES", None, '"SALES"'),
        ('"Sales_Db"', "Sales_Db", None, '"Sales_Db"'),
        ("%22Sales_Db%22", "Sales_Db", None, '"Sales_Db"'),
        ("%22Sales_Db%22/marts", "Sales_Db", None, '"Sales_Db"/marts'),
        ("sales", "other_db", None, '"other_db"'),
        ("sales", "a%b", None, '"a%25b"'),
        ("sales", 'a"b', None, '"a""b"'),
        ("sales", "my db/x", None, '"my%20db%2Fx"'),
    ],
)
def test_adjust_engine_params_legacy_default_catalog(
    uri_database: str,
    catalog: str,
    schema: str | None,
    expected: str,
    mocker: MockerFixture,
) -> None:
    """
    Keep the URI identifier of a legacy default catalog, and percent-encode the
    quoted name otherwise. Driver arguments are tested separately.
    """
    from sqlalchemy.engine.url import make_url

    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec

    url = make_url(f"snowflake://user:pass@account/{uri_database}")
    database = mocker.Mock()
    database.get_all_catalog_names.return_value = set()
    selected = SnowflakeEngineSpec.get_catalog_for_connection(database, url, catalog)
    uri = SnowflakeEngineSpec.adjust_engine_params(url, {}, selected, schema)[0]
    assert uri.database == expected


@pytest.mark.parametrize("schema", [None, "other"])
def test_legacy_lowercase_catalog_connects_with_uri_identifier(
    schema: str | None, mocker: MockerFixture
) -> None:
    """
    A dataset or query saved before catalog quoting stores the lowercase URI
    identifier (``sales``) as its catalog. It must still connect with the
    unquoted ``database='sales'``, not the non-existent ``"sales"`` database.
    """
    from superset.models.core import Database

    database = Database(
        database_name="my_db",
        sqlalchemy_uri="snowflake://u:p@acct/sales/marts",
    )
    mocker.patch.object(database.db_engine_spec, "validate_database_uri")
    create_engine = mocker.patch("superset.models.core.create_engine")
    mocker.patch("superset.models.core.sqla.event.listen")

    mocker.patch.object(database, "get_all_catalog_names", return_value={"SALES"})
    database._get_sqla_engine(catalog="sales", schema=schema)

    uri = create_engine.call_args.args[0]
    assert uri.database == f"sales/{schema or 'marts'}"
    assert uri.database.split("/")[0] == "sales"


@pytest.mark.parametrize(
    "catalog,uri_catalog,expected",
    [
        ("sales", "sales", True),
        ("Sales", "Sales", True),
        ("sales", "%22sales%22", False),
        ("sales", "SALES", False),
        ("SALES", "sales", False),
        ("SALES", "SALES", False),
        ("Sales_Db", '"Sales_Db"', False),
        ("Sales_Db", "%22Sales_Db%22", False),
        ("other", "sales", False),
    ],
)
def test_is_legacy_default_catalog(
    catalog: str, uri_catalog: str, expected: bool
) -> None:
    """Only the verbatim URI identifier that differs from the physical name."""
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec

    assert SnowflakeEngineSpec._is_legacy_default_catalog(
        catalog, uri_catalog, set()
    ) is (expected)


def test_mask_encrypted_extra() -> None:
    """
    Test that the private keys are masked when the database is edited.
    """
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec

    config = json.dumps(
        {
            "auth_method": "keypair",
            "auth_params": {
                "privatekey_body": (
                    "-----BEGIN ENCRYPTED PRIVATE KEY-----"
                    "..."
                    "-----END ENCRYPTED PRIVATE KEY-----"
                ),
                "privatekey_pass": "my_password",
            },
        }
    )

    assert SnowflakeEngineSpec.mask_encrypted_extra(config) == json.dumps(
        {
            "auth_method": "keypair",
            "auth_params": {
                "privatekey_body": "XXXXXXXXXX",
                "privatekey_pass": "XXXXXXXXXX",
            },
        }
    )


def test_mask_encrypted_extra_oauth2_client_secret() -> None:
    """
    The database-level OAuth2 client secret must be masked in
    ``masked_encrypted_extra``, matching the other engine specs supporting
    the same ``oauth2_client_info`` path (gsheets, trino) -- otherwise a
    database editor can read it back unmasked.
    """
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec

    config = json.dumps(
        {
            "auth_method": "oauth2",
            "oauth2_client_info": {"id": "client-id", "secret": "my-secret"},
        }
    )

    assert SnowflakeEngineSpec.mask_encrypted_extra(config) == json.dumps(
        {
            "auth_method": "oauth2",
            "oauth2_client_info": {"id": "client-id", "secret": "XXXXXXXXXX"},
        }
    )


def test_mask_encrypted_extra_no_fields() -> None:
    """
    Test that the private key is masked when the database is edited.
    """
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec

    config = json.dumps(
        {
            # this is a fake example and the fields are made up
            "auth_method": "token",
            "auth_params": {
                "jwt": "SECRET",
            },
        }
    )

    assert SnowflakeEngineSpec.mask_encrypted_extra(config) == json.dumps(
        {
            "auth_method": "token",
            "auth_params": {
                "jwt": "SECRET",
            },
        }
    )


def test_handle_boolean_filter() -> None:
    """
    Test that Snowflake uses equality operators for boolean filters instead of IS.
    """
    from sqlalchemy import Boolean, Column

    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec

    # Create a mock SQLAlchemy column
    bool_col = Column("test_col", Boolean)

    # Test IS_TRUE filter - use actual FilterOperator values
    from superset.utils.core import FilterOperator

    result_true = SnowflakeEngineSpec.handle_boolean_filter(
        bool_col, FilterOperator.IS_TRUE, True
    )
    # The result should be a equality comparison, not an IS comparison
    assert (
        str(result_true.compile(compile_kwargs={"literal_binds": True}))
        == "test_col = true"
    )

    # Test IS_FALSE filter
    result_false = SnowflakeEngineSpec.handle_boolean_filter(
        bool_col, FilterOperator.IS_FALSE, False
    )
    assert (
        str(result_false.compile(compile_kwargs={"literal_binds": True}))
        == "test_col = false"
    )


def test_use_equality_for_boolean_filters_property() -> None:
    """
    Test that Snowflake has the use_equality_for_boolean_filters property set to True.
    """
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec

    assert SnowflakeEngineSpec.use_equality_for_boolean_filters is True


def test_unmask_encrypted_extra() -> None:
    """
    Test that the private keys can be reused from the previous `encrypted_extra`.
    """
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec

    old = json.dumps(
        {
            "auth_method": "keypair",
            "auth_params": {
                "privatekey_body": (
                    "-----BEGIN ENCRYPTED PRIVATE KEY-----"
                    "..."
                    "-----END ENCRYPTED PRIVATE KEY-----"
                ),
                "privatekey_pass": "my_password",
            },
        }
    )
    new = json.dumps(
        {
            "foo": "bar",
            "auth_method": "keypair",
            "auth_params": {
                "privatekey_body": "XXXXXXXXXX",
                "privatekey_pass": "XXXXXXXXXX",
            },
        }
    )

    assert SnowflakeEngineSpec.unmask_encrypted_extra(old, new) == json.dumps(
        {
            "foo": "bar",
            "auth_method": "keypair",
            "auth_params": {
                "privatekey_body": (
                    "-----BEGIN ENCRYPTED PRIVATE KEY-----"
                    "..."
                    "-----END ENCRYPTED PRIVATE KEY-----"
                ),
                "privatekey_pass": "my_password",
            },
        }
    )


@pytest.fixture
def oauth2_config() -> OAuth2ClientConfig:
    """
    Config for Snowflake OAuth2.
    """
    return {
        "id": "snowflake-oauth2-client-id",
        "secret": "snowflake-oauth2-client-secret",
        "scope": "refresh_token",
        "redirect_uri": "http://localhost:8088/api/v1/database/oauth2/",
        "authorization_request_uri": "https://snowflake.oauth2.example/oauth/authorize",
        "token_request_uri": "https://snowflake.oauth2.example/oauth/token-request",
        "request_content_type": "data",
    }


def test_get_oauth2_token(
    mocker: MockerFixture,
    oauth2_config: OAuth2ClientConfig,
) -> None:
    """
    Test `get_oauth2_token`.
    """
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec

    mocker.patch("superset.db_engine_specs.base.is_safe_host", return_value=True)
    mock_get_requester: mock.MagicMock = mocker.patch(
        "superset.db_engine_specs.base.get_ssrf_safe_requester"
    )
    requests = mock_get_requester.return_value
    requests.post().json.return_value = {
        "access_token": "access-token",
        "expires_in": 3600,
        "scope": "scope",
        "token_type": "Bearer",
        "refresh_token": "refresh-token",
    }

    assert SnowflakeEngineSpec.get_oauth2_token(oauth2_config, "code") == {
        "access_token": "access-token",
        "expires_in": 3600,
        "scope": "scope",
        "token_type": "Bearer",
        "refresh_token": "refresh-token",
    }
    requests.post.assert_called_with(
        "https://snowflake.oauth2.example/oauth/token-request",
        data={
            "code": "code",
            "client_id": "snowflake-oauth2-client-id",
            "client_secret": "snowflake-oauth2-client-secret",
            "redirect_uri": "http://localhost:8088/api/v1/database/oauth2/",
            "grant_type": "authorization_code",
        },
        timeout=30.0,
        allow_redirects=False,
    )


def test_impersonate_user(app: SupersetApp, mocker: MockerFixture) -> None:
    """
    Test that Snowflake supports user impersonation.

    Impersonation only applies within a request context (see
    ``test_impersonate_user_outside_request_context`` below for the
    background-execution case), so these assertions run inside one.
    """
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec
    from superset.models.core import Database

    database: Database = Database(sqlalchemy_uri="snowflake://abc")

    mocker.patch(
        "superset.db_engine_specs.snowflake.SnowflakeEngineSpec.is_oauth2_enabled",
        return_value=True,
    )

    with app.test_request_context("/some/place/"):
        assert SnowflakeEngineSpec.impersonate_user(
            database=database,
            username=None,
            user_token=None,
            url=make_url("snowflake://user:pass@account/database_name/default"),
            engine_kwargs={
                "connect_args": {
                    "validate_default_parameters": True,
                },
            },
        ) == (
            make_url("snowflake://user:pass@account/database_name/default"),
            {"connect_args": {"validate_default_parameters": True}},
        )

        assert SnowflakeEngineSpec.impersonate_user(
            database=database,
            username=None,
            user_token=None,
            url=make_url("snowflake://user:pass@account/database_name/default"),
            engine_kwargs={},
        ) == (
            make_url(
                "snowflake://user:pass@account/database_name/default?authenticator=oauth"
            ),
            {"connect_args": {"authenticator": "oauth"}},
        )

        mocker.patch(
            "superset.db_engine_specs.snowflake.is_feature_enabled",
            return_value=True,
        )

        mocker.patch(
            "superset.security_manager.find_user",
            return_value=mocker.MagicMock(email="impersonated_user@example.com"),
        )
        assert SnowflakeEngineSpec.impersonate_user(
            database=database,
            username="impersonated_user",
            user_token="test_token",  # noqa: S106
            url=make_url("snowflake://user:pass@account/database_name/default"),
            engine_kwargs={},
        ) == (
            make_url(
                "snowflake://impersonated_user:pass@account/database_name/default?authenticator=oauth&token=test_token"
            ),
            {"connect_args": {"authenticator": "oauth"}},
        )


def test_impersonate_user_email_prefix_uses_username_directly(
    app: SupersetApp, mocker: MockerFixture
) -> None:
    """
    With IMPERSONATE_WITH_EMAIL_PREFIX enabled, ``Database._get_sqla_engine()``
    has already substituted the email prefix for the login username before
    calling ``impersonate_user`` -- the value it passes in is no longer a
    lookupable login. Re-looking it up as a username (the pre-fix behavior)
    fails whenever the login differs from the prefix, silently leaving the
    default/service-account username paired with the impersonated user's
    OAuth token instead of failing loudly. The fixed code must use the given
    value directly and must not call ``find_user`` at all in this branch.
    """
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec
    from superset.models.core import Database

    database: Database = Database(sqlalchemy_uri="snowflake://abc")

    mocker.patch(
        "superset.db_engine_specs.snowflake.SnowflakeEngineSpec.is_oauth2_enabled",
        return_value=True,
    )
    mocker.patch(
        "superset.db_engine_specs.snowflake.is_feature_enabled",
        return_value=True,
    )
    find_user = mocker.patch("superset.security_manager.find_user")

    with app.test_request_context("/some/place/"):
        # "jdoe" is the email prefix Database._get_sqla_engine() already
        # derived; the login it derived it from ("jdoe123", say) is gone by
        # this point and must not be re-derived here.
        result = SnowflakeEngineSpec.impersonate_user(
            database=database,
            username="jdoe",
            user_token="test_token",  # noqa: S106
            url=make_url("snowflake://user:pass@account/database_name/default"),
            engine_kwargs={},
        )

    assert result == (
        make_url(
            "snowflake://jdoe:pass@account/database_name/default?authenticator=oauth&token=test_token"
        ),
        {"connect_args": {"authenticator": "oauth"}},
    )
    find_user.assert_not_called()


def test_impersonate_user_without_email_prefix_uses_full_email(
    app: SupersetApp, mocker: MockerFixture
) -> None:
    """
    With IMPERSONATE_WITH_EMAIL_PREFIX disabled, connect as the full email.

    ``Database._get_sqla_engine()`` performs no substitution when the flag is
    off, so the username passed in is still the login and the address has to be
    resolved here. It comes from the database rather than a lookup of that
    login, so the one guarded metadata-DB read serves both branches.
    """
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec
    from superset.models.core import Database

    database: Database = Database(sqlalchemy_uri="snowflake://abc")

    mocker.patch(
        "superset.db_engine_specs.snowflake.SnowflakeEngineSpec.is_oauth2_enabled",
        return_value=True,
    )
    mocker.patch(
        "superset.db_engine_specs.snowflake.is_feature_enabled",
        return_value=False,
    )
    mocker.patch.object(
        Database,
        "get_impersonation_email",
        return_value="jdoe@example.org",
    )

    with app.test_request_context("/some/place/"):
        result = SnowflakeEngineSpec.impersonate_user(
            database=database,
            username="jdoe123",
            user_token="test_token",  # noqa: S106
            url=make_url("snowflake://user:pass@account/database_name/default"),
            engine_kwargs={},
        )

    assert result == (
        make_url(
            "snowflake://jdoe%40example.org:pass@account/database_name/default?authenticator=oauth&token=test_token"
        ),
        {"connect_args": {"authenticator": "oauth"}},
    )


def test_impersonate_user_outside_request_context(mocker: MockerFixture) -> None:
    """
    Background executions (alerts/reports) have no per-user token, so OAuth
    impersonation must not engage outside a request context — even when
    ``database.is_oauth2_enabled()`` returns True because of a
    database-level OAuth2 client config, which (unlike the app-config-based
    check) isn't itself request-context-aware.
    """
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec
    from superset.models.core import Database

    database: Database = Database(sqlalchemy_uri="snowflake://abc")
    mocker.patch.object(Database, "is_oauth2_enabled", return_value=True)

    url: URL = make_url("snowflake://user:pass@account/database_name/default")
    assert SnowflakeEngineSpec.impersonate_user(
        database=database,
        username=None,
        user_token="test_token",  # noqa: S106
        url=url,
        engine_kwargs={},
    ) == (url, {"connect_args": {}})


def test_custom_snowflake_auth_error_matches_raw_dbapi_exception() -> None:
    """
    `BaseEngineSpec.execute()` runs against a bare DBAPI cursor, so the
    exception it sees is the raw Snowflake error, never wrapped by
    SQLAlchemy. `CustomSnowflakeAuthError` must still recognize it so the
    OAuth2 re-auth dance triggers for SQL Lab queries.
    """
    from superset.db_engine_specs.snowflake import (
        CustomSnowflakeAuthError,
        DatabaseError,
    )

    raw_error: Exception = DatabaseError("250001: Invalid OAuth access token.")
    assert isinstance(raw_error, CustomSnowflakeAuthError)


def test_custom_snowflake_auth_error_matches_snowflake_error_code() -> None:
    """Snowflake's documented OAuth access-token error code is authoritative."""
    from superset.db_engine_specs.snowflake import (
        CustomSnowflakeAuthError,
        DatabaseError,
    )

    raw_error = DatabaseError("authentication failed")
    raw_error.errno = 390303
    assert isinstance(raw_error, CustomSnowflakeAuthError)


def test_custom_snowflake_auth_error_matches_sqlalchemy_wrapped_exception() -> None:
    """
    Some call sites execute through SQLAlchemy's `Engine`, which wraps the
    original DBAPI exception in `sqlalchemy.exc.DatabaseError.orig`.
    `CustomSnowflakeAuthError` must keep matching this shape too.
    """
    from sqlalchemy.exc import DatabaseError as SqlalchemyDatabaseError

    from superset.db_engine_specs.snowflake import (
        CustomSnowflakeAuthError,
        DatabaseError,
    )

    wrapped_error: SqlalchemyDatabaseError = SqlalchemyDatabaseError(
        statement="SELECT 1",
        params=None,
        orig=DatabaseError("250001: Invalid OAuth access token."),
    )
    assert isinstance(wrapped_error, CustomSnowflakeAuthError)


def test_custom_snowflake_auth_error_does_not_match_unrelated_errors() -> None:
    """
    Other Snowflake DB errors, and non-Snowflake exceptions, must not be
    mistaken for an expired OAuth token.
    """
    from superset.db_engine_specs.snowflake import (
        CustomSnowflakeAuthError,
        DatabaseError,
    )

    assert not isinstance(
        DatabaseError("Object FOO does not exist."), CustomSnowflakeAuthError
    )
    assert not isinstance(
        ValueError("Invalid OAuth access token."), CustomSnowflakeAuthError
    )


def test_snowflake_oauth2_exception_catches_refresh_token_error() -> None:
    """
    `refresh_oauth2_token()` catches failures from the (unoverridden) base
    `get_oauth2_fresh_token()` with `except db_engine_spec.oauth2_exception`.
    That base method raises `OAuth2TokenRefreshError`, which isn't related to
    `CustomSnowflakeAuthError` by real subclassing, so `oauth2_exception` must
    include it directly -- an `except` clause never triggers the metaclass's
    `__instancecheck__`, unlike `isinstance()`.
    """
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec
    from superset.exceptions import OAuth2TokenRefreshError

    try:
        raise OAuth2TokenRefreshError("refresh token revoked")
    except SnowflakeEngineSpec.oauth2_exception:
        pass
    else:
        pytest.fail(
            "OAuth2TokenRefreshError must be caught by "
            "SnowflakeEngineSpec.oauth2_exception"
        )


def test_parameters_json_schema_has_encrypted_extra() -> None:
    """
    Test that ``parameters_json_schema`` marks ``oauth2_client_info`` with
    ``x-encrypted-extra``.

    That annotation is what makes the connection dialog render the OAuth2 client
    fields and move their values into ``masked_encrypted_extra`` instead of posting
    them as plain parameters. Without it the whole form half of Snowflake's OAuth2
    support is unreachable, and an admin has to hand-edit the Secure extra JSON.
    """
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec

    schema = SnowflakeEngineSpec.parameters_json_schema()

    assert schema is not None
    oauth2_client_info = schema["properties"]["oauth2_client_info"]
    assert oauth2_client_info["x-encrypted-extra"] is True
    assert "default" not in oauth2_client_info


def test_parameters_json_schema_keeps_oauth2_client_info_optional() -> None:
    """
    Test that adding ``oauth2_client_info`` does not make it a required parameter.

    Every other Snowflake parameter is required; a connection that does not use
    OAuth2 must still validate.
    """
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec

    schema = SnowflakeEngineSpec.parameters_json_schema()

    assert schema is not None
    assert "oauth2_client_info" in schema["properties"]
    assert "oauth2_client_info" not in schema.get("required", [])
    assert sorted(schema["required"]) == [
        "account",
        "database",
        "password",
        "role",
        "username",
        "warehouse",
    ]


def test_validate_parameters_unaffected_by_oauth2_client_info() -> None:
    """
    Test that supplying ``oauth2_client_info`` neither satisfies nor breaks
    ``validate_parameters``.

    Snowflake still needs a base credential for the connection test it runs on save,
    so the required set must not shift just because OAuth2 is being configured.
    """
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec

    properties: dict[str, Any] = {
        "parameters": {
            "oauth2_client_info": {"id": "client-id", "secret": "client-secret"},
        }
    }

    errors = SnowflakeEngineSpec.validate_parameters(properties)  # type: ignore[arg-type]

    assert len(errors) == 1
    assert errors[0].extra is not None
    assert errors[0].extra["missing"] == [
        "account",
        "database",
        "password",
        "role",
        "username",
        "warehouse",
    ]


def test_build_sqlalchemy_uri_does_not_leak_the_oauth2_client() -> None:
    """
    Test that the OAuth2 client id and secret never reach the stored URI.

    ``build_sqlalchemy_uri`` reads only named parameters, so this holds by
    construction -- but a client secret leaked into a connection string would be the
    worst possible outcome of exposing this field, so it is pinned rather than
    reasoned about.
    """
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec

    parameters: dict[str, Any] = {
        "username": "username",
        "password": "password",
        "account": "account",
        "database": "database",
        "role": "role",
        "warehouse": "warehouse",
        "oauth2_client_info": {
            "id": "super-secret-client-id",
            "secret": "super-secret-client-secret",
        },
    }

    uri = SnowflakeEngineSpec.build_sqlalchemy_uri(
        parameters,  # type: ignore[arg-type]
        encrypted_extra={
            "oauth2_client_info": {
                "id": "super-secret-client-id",
                "secret": "super-secret-client-secret",
            }
        },
    )

    assert "super-secret-client-id" not in uri
    assert "super-secret-client-secret" not in uri
    assert "oauth2_client_info" not in uri


def test_update_params_from_encrypted_extra_does_not_leak_the_oauth2_client(
    mocker: MockerFixture,
) -> None:
    """
    Test that the OAuth2 client does not end up in the engine kwargs.

    An unrecognised key reaching ``create_engine(**engine_kwargs)`` would raise, and
    a recognised one would be sent to the driver; neither is wanted for the client
    config, which is consumed by Superset itself.
    """
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec

    database = mocker.MagicMock()
    # Not the guest path, which returns before it reads `encrypted_extra`.
    database.embedded_fallback_applies.return_value = False
    database.encrypted_extra = json.dumps(
        {"oauth2_client_info": {"id": "client-id", "secret": "client-secret"}}
    )

    params: dict[str, object] = {}
    SnowflakeEngineSpec.update_params_from_encrypted_extra(database, params)

    assert "oauth2_client_info" not in params
    assert "client-secret" not in json.dumps(params, default=str)


@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=True, EMBEDDED_SUPERSET=True)
def test_parameters_json_schema_offers_embedded_credentials_when_enabled() -> None:
    """
    Test that the guest-credential sub-form is offered when both flags are on.
    """
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec

    schema = SnowflakeEngineSpec.parameters_json_schema()

    assert schema is not None
    assert schema["properties"]["embedded_credentials"]["x-encrypted-extra"] is True
    assert "embedded_credentials" not in schema.get("required", [])


def _assert_embedded_credentials_hidden() -> None:
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec

    schema = SnowflakeEngineSpec.parameters_json_schema()

    assert schema is not None
    assert "embedded_credentials" not in schema["properties"]
    # The OAuth2 client config is unrelated and must still be offered.
    assert "oauth2_client_info" in schema["properties"]


@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=False, EMBEDDED_SUPERSET=True)
def test_parameters_json_schema_hides_embedded_credentials_when_disabled() -> None:
    """
    Test that the sub-form disappears when the feature flag is off.

    This payload is the only source of the fields the connection dialog renders, so
    dropping the property is all that is needed to hide the UI -- no feature-flag
    plumbing on the frontend.
    """
    _assert_embedded_credentials_hidden()


@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=True, EMBEDDED_SUPERSET=False)
def test_parameters_json_schema_hides_embedded_credentials_without_embedding() -> None:
    """
    Test that the sub-form also disappears when embedding itself is off.

    `Database.get_embedded_fallback_credentials` requires both flags, so offering
    the field with only this one on would save a setting the gate then ignores --
    the "saves and silently does nothing" shape the dialog must not produce.
    """
    _assert_embedded_credentials_hidden()


@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=True, EMBEDDED_SUPERSET=True)
def test_parameters_json_schema_reports_the_engine_level_oauth2_client(
    mocker: MockerFixture,
) -> None:
    """
    Test that the schema tells the dialog whether a deployment-wide client exists.

    The sub-form is only useful on a connection that uses OAuth2, and half of
    `Database.is_oauth2_enabled` -- a client in `DATABASE_OAUTH2_CLIENTS` -- is not
    visible to the frontend. A property's `default` is the one channel the dialog
    plumbs through to a field component, so the answer rides along there.
    """
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec

    mocker.patch.object(SnowflakeEngineSpec, "is_oauth2_enabled", return_value=False)
    schema = SnowflakeEngineSpec.parameters_json_schema()
    assert schema["properties"]["embedded_credentials"]["default"] == {
        "engine_oauth2_client_configured": False,
    }

    mocker.patch.object(SnowflakeEngineSpec, "is_oauth2_enabled", return_value=True)
    schema = SnowflakeEngineSpec.parameters_json_schema()
    assert schema["properties"]["embedded_credentials"]["default"] == {
        "engine_oauth2_client_configured": True,
    }


def test_mask_encrypted_extra_embedded_credentials() -> None:
    """
    Test that the fallback password is masked but the username is not.

    An admin needs to see which Snowflake user embedded queries run as; the password
    must never be readable back out of the API.
    """
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec

    config = json.dumps(
        {
            "embedded_credentials": {
                "username": "embedded_svc",
                "password": "embedded_pw",
            },
        }
    )

    masked = json.loads(SnowflakeEngineSpec.mask_encrypted_extra(config) or "{}")

    assert masked["embedded_credentials"]["username"] == "embedded_svc"
    assert masked["embedded_credentials"]["password"] == "XXXXXXXXXX"  # noqa: S105


def test_unmask_encrypted_extra_embedded_credentials() -> None:
    """
    Test that re-saving the mask preserves the stored fallback password.
    """
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec

    old = json.dumps(
        {
            "embedded_credentials": {
                "username": "embedded_svc",
                "password": "embedded_pw",
            },
        }
    )
    new = json.dumps(
        {
            "embedded_credentials": {
                "username": "embedded_svc",
                "password": "XXXXXXXXXX",
            },
        }
    )

    unmasked = json.loads(SnowflakeEngineSpec.unmask_encrypted_extra(old, new) or "{}")

    assert unmasked["embedded_credentials"]["password"] == "embedded_pw"  # noqa: S105


def test_embedded_keypair_secrets_are_masked_and_restored() -> None:
    """A saved PEM key and passphrase stay encrypted across connection edits."""
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec

    original = json.dumps(
        {
            "embedded_credentials": {
                "username": "embedded_svc",
                "auth_method": "keypair",
                "privatekey_body": "private PEM key",
                "privatekey_pass": "key passphrase",
            }
        }
    )
    masked = SnowflakeEngineSpec.mask_encrypted_extra(original)
    assert masked is not None
    masked_credentials = json.loads(masked)["embedded_credentials"]
    assert masked_credentials["username"] == "embedded_svc"
    assert masked_credentials["privatekey_body"] == "XXXXXXXXXX"
    assert masked_credentials["privatekey_pass"] == "XXXXXXXXXX"  # noqa: S105
    assert SnowflakeEngineSpec.unmask_encrypted_extra(original, masked) == original


def _pem(passphrase: str) -> str:
    """A freshly generated RSA private key, PEM-encoded under ``passphrase``."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    encryption = (
        serialization.BestAvailableEncryption(passphrase.encode())
        if passphrase
        else serialization.NoEncryption()
    )
    return (
        rsa.generate_private_key(public_exponent=65537, key_size=2048)
        .private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            encryption,
        )
        .decode()
    )


@pytest.mark.parametrize(
    "key_passphrase, privatekey_pass",
    [("key passphrase", "key passphrase"), ("", "")],
)
def test_a_readable_embedded_key_has_no_error(
    key_passphrase: str, privatekey_pass: str
) -> None:
    """An encrypted key with its passphrase, or an unencrypted one without, saves."""
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec

    credentials = {
        "username": "embedded_svc",
        "auth_method": "keypair",
        "privatekey_body": _pem(key_passphrase),
        "privatekey_pass": privatekey_pass,
    }

    assert SnowflakeEngineSpec.get_embedded_credentials_error(credentials) is None


@pytest.mark.parametrize(
    "key_passphrase, privatekey_body, privatekey_pass",
    [
        ("key passphrase", None, "wrong passphrase"),
        ("key passphrase", None, ""),
        ("", None, "unexpected passphrase"),
        ("", "not a PEM key", ""),
        ("", "-----BEGIN PRIVATE KEY-----\nAAAA\n-----END PRIVATE KEY-----", ""),
    ],
)
def test_an_unreadable_embedded_key_is_refused_without_echoing_it(
    key_passphrase: str, privatekey_body: str | None, privatekey_pass: str
) -> None:
    """
    A wrong passphrase or a body that is not a PEM key is refused when saved
    -- otherwise it saves and fails only once a guest opens a chart --
    and the message quotes neither the key nor its passphrase.
    """
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec

    body = privatekey_body or _pem(key_passphrase)
    credentials = {
        "username": "embedded_svc",
        "auth_method": "keypair",
        "privatekey_body": body,
        "privatekey_pass": privatekey_pass,
    }

    message = SnowflakeEngineSpec.get_embedded_credentials_error(credentials)

    assert message is not None
    assert "private key could not be read" in message
    for secret in (body, privatekey_pass, *body.splitlines()):
        if secret.strip("-") and "PRIVATE KEY" not in secret:
            assert secret not in message


def test_a_password_embedded_credential_is_not_checked_for_a_key() -> None:
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec

    credentials = {"username": "embedded_svc", "password": "embedded_pw"}

    assert SnowflakeEngineSpec.get_embedded_credentials_error(credentials) is None


def test_update_params_from_encrypted_extra_prefers_the_fallback_over_keypair(
    mocker: MockerFixture,
) -> None:
    """
    Test that key-pair auth is not layered on top of the fallback credential.

    The fallback path skips impersonation, so `authenticator` is unset and this method
    still runs. Without the guard a connection carrying both would hand the driver a
    private key *and* a username/password, making which one wins a driver detail.

    The guard asks `embedded_fallback_applies`, not for the credential itself: the
    credential is applied by `apply_embedded_credentials`, and this method only has
    to stay out of its way.
    """
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec

    database = mocker.MagicMock()
    database.encrypted_extra = json.dumps(
        {
            "auth_method": "keypair",
            "auth_params": {"privatekey_body": "not-a-real-key"},
        }
    )
    database.embedded_fallback_applies.return_value = True

    params: dict[str, Any] = {}
    SnowflakeEngineSpec.update_params_from_encrypted_extra(database, params)

    assert params == {}
    # The credential itself is none of this method's business any more.
    database.get_embedded_fallback_credentials.assert_not_called()


def test_update_params_from_encrypted_extra_still_applies_keypair_for_a_user(
    mocker: MockerFixture,
) -> None:
    """
    Test that key-pair auth is untouched when no fallback credential applies.
    """
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec

    database = mocker.MagicMock()
    database.encrypted_extra = json.dumps(
        {
            "auth_method": "keypair",
            "auth_params": {"privatekey_body": "not-a-real-key"},
        }
    )
    database.embedded_fallback_applies.return_value = False

    params: dict[str, Any] = {}
    # Reaching the PEM loader at all is the assertion: the method did not
    # short-circuit. The key is deliberately invalid, so the loader rejects it.
    with pytest.raises(ValueError, match="Unable to load PEM file"):
        SnowflakeEngineSpec.update_params_from_encrypted_extra(database, params)


def test_build_sqlalchemy_uri_does_not_leak_the_embedded_credential() -> None:
    """
    Test that the embedded guest credential never reaches the stored URI.

    The connection dialog's ``x-encrypted-extra`` promotion leaves a stringified
    copy of the field in ``parameters`` as well as moving it into
    ``masked_encrypted_extra`` -- confirmed by driving the real modal -- so this
    is a value ``build_sqlalchemy_uri`` genuinely receives, not a hypothetical.
    """
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec

    parameters: dict[str, Any] = {
        "username": "svc_user",
        "password": "svc_pass",
        "account": "account",
        "database": "database",
        "role": "role",
        "warehouse": "warehouse",
        "embedded_credentials": json.dumps(
            {"username": "embedded_svc", "password": "embedded_pw"}
        ),
    }

    uri = SnowflakeEngineSpec.build_sqlalchemy_uri(parameters)  # type: ignore[arg-type]

    assert "embedded_svc" not in uri
    assert "embedded_pw" not in uri
    assert "embedded_credentials" not in uri


def test_snowflake_opts_into_embedded_credential_fallback() -> None:
    """
    Test that Snowflake is opted in and the base spec is not.
    """
    from superset.db_engine_specs.base import BaseEngineSpec
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec

    assert SnowflakeEngineSpec.supports_embedded_credential_fallback is True
    assert BaseEngineSpec.supports_embedded_credential_fallback is False


def test_extended_aggregation_func_median_uses_native_snowflake_syntax() -> None:
    """
    Snowflake documents a native `MEDIAN(x)` function, so MEDIAN is
    overridden rather than inherited from `PostgresBaseEngineSpec` (which
    compiles to `percentile_cont(0.5) WITHIN GROUP (ORDER BY col)`, since
    Postgres has no native MEDIAN). STDDEV_SAMP/VAR_SAMP are plain function
    calls with the same spelling on both engines, so those are inherited.
    """
    from sqlalchemy import column

    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec

    col = column("sales")

    median_func = SnowflakeEngineSpec.get_extended_aggregation_func("MEDIAN")
    assert median_func is not None
    assert (
        str(median_func(col).compile(compile_kwargs={"literal_binds": True}))
        == "median(sales)"
    )

    for aggregate in ("STDDEV_SAMP", "VAR_SAMP"):
        assert SnowflakeEngineSpec.get_extended_aggregation_func(aggregate) is not None


def test_embedded_guest_runs_with_the_fallback_users_default_role(
    mocker: MockerFixture,
) -> None:
    """
    Test that the connection's role is dropped on the embedded login.

    The connection form always writes a role into the URI. A least-privilege
    fallback user, or a token restricted to its own role, is not granted it, so
    Snowflake would refuse the session; without a role it uses the fallback
    user's default role. The warehouse and database are kept.
    """
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec

    url = make_url(
        "snowflake://svc_user:svc_pass@xy12345/ANALYTICS_DB"
        "?role=ANALYST&warehouse=COMPUTE_WH"
    )
    engine_kwargs: dict[str, Any] = {"connect_args": {"role": "ANALYST"}}

    url, engine_kwargs = SnowflakeEngineSpec.apply_embedded_credentials(
        mocker.MagicMock(),
        {"username": "embedded_svc", "password": "embedded_pw"},
        url,
        engine_kwargs,
    )

    assert url.username == "embedded_svc"
    assert "role" not in url.query
    assert "role" not in engine_kwargs["connect_args"]
    assert url.query["warehouse"] == "COMPUTE_WH"
    assert url.database == "ANALYTICS_DB"


def test_embedded_guest_ignores_the_connections_key_pair_authenticator(
    mocker: MockerFixture,
) -> None:
    """
    Test that the connection's authenticator is dropped on the embedded login.

    A URI naming ``authenticator=SNOWFLAKE_JWT`` would otherwise make the driver
    expect a key pair from a password guest and fail before reaching Snowflake.
    """
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec

    url = make_url(
        "snowflake://svc_user@xy12345/ANALYTICS_DB"
        "?warehouse=COMPUTE_WH&authenticator=SNOWFLAKE_JWT"
    )
    engine_kwargs: dict[str, Any] = {"connect_args": {"authenticator": "SNOWFLAKE_JWT"}}

    url, engine_kwargs = SnowflakeEngineSpec.apply_embedded_credentials(
        mocker.MagicMock(),
        {"username": "embedded_svc", "password": "embedded_pw"},
        url,
        engine_kwargs,
    )

    assert url.username == "embedded_svc"
    assert url.password == "embedded_pw"  # noqa: S105
    assert "authenticator" not in url.query
    assert "authenticator" not in engine_kwargs["connect_args"]
    assert url.query["warehouse"] == "COMPUTE_WH"


@pytest.mark.parametrize("key_pair", [False, True])
def test_embedded_guest_never_signs_in_with_the_connections_own_credentials(
    mocker: MockerFixture, key_pair: bool
) -> None:
    """
    Test that the connection's own sign-in arguments are dropped on a guest login.

    The driver merges the URI query and ``connect_args`` into its arguments, so a
    user/password, key or token left in either would win over the embedded
    account.
    """
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec

    mocker.patch.object(SnowflakeEngineSpec, "_load_private_key", return_value=b"der")
    url = make_url(
        "snowflake://svc_user:svc_pass@xy12345/ANALYTICS_DB"
        "?warehouse=COMPUTE_WH&user=base_user&password=base_pw"
        "&private_key_file=/keys/base.p8&token=base-token"
    )
    engine_kwargs: dict[str, Any] = {
        "connect_args": {
            "user": "base_user",
            "password": "base_pw",
            "private_key_file": "/keys/base.p8",
            "private_key_file_pwd": "base-passphrase",
            "token": "base-token",
            "client_session_keep_alive": True,
        }
    }
    credentials = (
        {"username": "embedded_svc", "auth_method": "keypair", "privatekey_body": "x"}
        if key_pair
        else {"username": "embedded_svc", "password": "embedded_pw"}
    )

    url, engine_kwargs = SnowflakeEngineSpec.apply_embedded_credentials(
        mocker.MagicMock(), credentials, url, engine_kwargs
    )

    connect_args = engine_kwargs["connect_args"]
    assert url.username == "embedded_svc"
    assert dict(url.query) == {"warehouse": "COMPUTE_WH"}
    rendered = url.render_as_string(hide_password=False) + repr(connect_args)
    for base_value in ("base_user", "base_pw", "base.p8", "base-token"):
        assert base_value not in rendered
    assert connect_args["client_session_keep_alive"] is True
    assert (connect_args.get("private_key") == b"der") is key_pair


@pytest.mark.parametrize("privatekey_pass", ["", "wrong-passphrase"])
def test_embedded_keypair_that_cannot_load_refuses_the_guest(
    mocker: MockerFixture,
    caplog: pytest.LogCaptureFixture,
    privatekey_pass: str,
) -> None:
    """
    A bad key fails while the engine URL is built, ahead of `create_engine`'s error
    mapping and the rejected-credential listener, so it is refused right here: the
    viewer gets the fixed message and the administrator a warning naming the fix.
    """
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec
    from superset.errors import SupersetErrorType
    from superset.exceptions import SupersetErrorException
    from superset.models.core import Database

    database = Database(
        database_name="snowflake_db", sqlalchemy_uri="snowflake://account/db"
    )
    caplog.set_level(logging.WARNING, logger="superset.models.core")

    with pytest.raises(SupersetErrorException) as excinfo:
        SnowflakeEngineSpec.apply_embedded_credentials(
            database,
            {
                "username": "embedded_svc",
                "auth_method": "keypair",
                "privatekey_body": "not-a-real-key",
                "privatekey_pass": privatekey_pass,
            },
            make_url("snowflake://svc_user:svc_pass@account/db"),
            {},
        )

    assert excinfo.value.error.error_type == (
        SupersetErrorType.DATABASE_SECURITY_ACCESS_ERROR
    )
    assert excinfo.value.status == 400
    assert "key pair could not be loaded" in caplog.text
    assert "not-a-real-key" not in caplog.text


@pytest.mark.parametrize("schema", [None, "marts"])
@pytest.mark.parametrize("catalog", ["sales", "Sales_Db"])
@pytest.mark.parametrize("physical_exists", [False, True])
def test_uri_alias_or_selected_physical_catalog(
    catalog: str, schema: str | None, physical_exists: bool, mocker: MockerFixture
) -> None:
    """Only a missing physical catalog can be a legacy URI alias."""
    from superset.models.core import Database

    database = Database(
        database_name="my_db",
        sqlalchemy_uri=f"snowflake://user:pass@account/{catalog}",
    )
    mocker.patch.object(
        database,
        "get_all_catalog_names",
        return_value={catalog.upper(), catalog}
        if physical_exists
        else {catalog.upper()},
    )
    mocker.patch.object(database.db_engine_spec, "validate_database_uri")
    create_engine = mocker.patch("superset.models.core.create_engine")
    mocker.patch("superset.models.core.sqla.event.listen")
    database._get_sqla_engine(catalog=catalog, schema=schema, cacheable=False)
    uri = create_engine.call_args.args[0]
    expected = f'"{catalog}"' if physical_exists else catalog
    assert uri.database == expected + (f"/{schema}" if schema else "")


@pytest.mark.parametrize("schema", [None, "marts"])
@pytest.mark.parametrize("catalog", ["a%b", "a%25b", "a+b", "my db/x", 'a"b'])
@pytest.mark.parametrize("embedded", [False, True])
def test_physical_catalog_driver_arguments(
    catalog: str, schema: str | None, embedded: bool, mocker: MockerFixture
) -> None:
    """Exercise real dialect decoding and SQLAlchemy connect_args precedence."""
    dialect = pytest.importorskip("snowflake.sqlalchemy.snowdialect")
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec

    uri, connect_args = SnowflakeEngineSpec.adjust_engine_params(
        make_url("snowflake://user:pass@account/SALES"), {}, catalog, schema
    )
    if embedded:
        uri, kwargs = SnowflakeEngineSpec.apply_embedded_credentials(
            mocker.Mock(),
            {"username": "embedded_svc", "password": "embedded_pw"},
            uri,
            {"connect_args": connect_args},
        )
        connect_args = kwargs["connect_args"]
        assert uri.username == "embedded_svc"
    _, driver_args = dialect.SnowflakeDialect().create_connect_args(uri)
    driver_args.update(connect_args)
    assert driver_args["database"] == '"' + catalog.replace('"', '""') + '"'
    assert driver_args.get("schema") == schema


@pytest.mark.parametrize("schema", [None, "marts"])
@pytest.mark.parametrize(
    "uri_catalog,stored_catalog,expected",
    [
        ("sales", "sales", "sales"),
        ("Sales_Db", "Sales_Db", "Sales_Db"),
        ("%22a%25b%22", "a%b", '"a%b"'),
        ("%22Sales_Db%22", "Sales_Db", '"Sales_Db"'),
    ],
)
def test_saved_catalog_driver_arguments(
    uri_catalog: str,
    stored_catalog: str,
    expected: str,
    schema: str | None,
    mocker: MockerFixture,
) -> None:
    """Saved aliases and quoted URI defaults reach the real driver unchanged."""
    dialect = pytest.importorskip("snowflake.sqlalchemy.snowdialect")
    from superset.models.core import Database

    database = Database(
        database_name="my_db",
        sqlalchemy_uri=f"snowflake://user:pass@account/{uri_catalog}",
    )
    mocker.patch.object(
        database, "get_all_catalog_names", return_value={"SALES", "SALES_DB", "a%b"}
    )
    mocker.patch.object(database.db_engine_spec, "validate_database_uri")
    create_engine = mocker.patch("superset.models.core.create_engine")
    mocker.patch("superset.models.core.sqla.event.listen")
    database._get_sqla_engine(catalog=stored_catalog, schema=schema, cacheable=False)
    _, driver_args = dialect.SnowflakeDialect().create_connect_args(
        create_engine.call_args.args[0]
    )
    driver_args.update(create_engine.call_args.kwargs["connect_args"])
    assert driver_args["database"] == expected
    assert driver_args.get("schema") == schema


def test_ambiguous_catalog_listing_error_does_not_select_default(
    mocker: MockerFixture,
) -> None:
    """A failed lookup must not silently route a physical selection elsewhere."""
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec
    from superset.models.core import Database

    database = Database(sqlalchemy_uri="snowflake://user:pass@account/sales")
    mocker.patch.object(
        database,
        "get_all_catalog_names",
        side_effect=RuntimeError("listing unavailable"),
    )
    with pytest.raises(RuntimeError, match="listing unavailable"):
        SnowflakeEngineSpec.get_catalog_for_connection(
            database, database.url_object, "sales"
        )


@pytest.mark.parametrize("catalog", [None, "SALES", "other"])
def test_unambiguous_catalog_does_not_need_listing(
    catalog: str | None, mocker: MockerFixture
) -> None:
    """Default/listing connections do not recursively enumerate catalogs."""
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec
    from superset.models.core import Database

    database = Database(sqlalchemy_uri="snowflake://user:pass@account/sales")
    listing = mocker.patch.object(database, "get_all_catalog_names")
    assert (
        SnowflakeEngineSpec.get_catalog_for_connection(
            database, database.url_object, catalog
        )
        == catalog
    )
    listing.assert_not_called()


# Plan shaped like the USING JSON example in
# https://docs.snowflake.com/en/sql-reference/sql/explain
SNOWFLAKE_EXPLAIN_JSON = """{
  "GlobalStats": {
    "partitionsTotal": 20,
    "partitionsAssigned": 2,
    "bytesAssigned": 1048576
  },
  "Operations": [[
    {"id": 0, "operation": "Result", "expressions": ["Z1.ID"]},
    {
      "id": 1,
      "parentOperators": [0],
      "operation": "TableScan",
      "objects": ["TESTDB.TEMPORARY_DOC_TEST.Z1"],
      "expressions": ["ID"],
      "partitionsAssigned": 2,
      "partitionsTotal": 20,
      "bytesAssigned": 1048576
    }
  ]]
}"""


def test_estimate_statement_cost() -> None:
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec

    cursor = mock.MagicMock()
    cursor.fetchone.return_value = (SNOWFLAKE_EXPLAIN_JSON,)

    result = SnowflakeEngineSpec.estimate_statement_cost(
        mock.MagicMock(), "SELECT id FROM z1", cursor
    )

    cursor.execute.assert_called_once_with("EXPLAIN USING JSON SELECT id FROM z1")
    assert result == {
        "bytes_scanned": 1048576,
        "partitions_scanned": 2,
        "partitions_total": 20,
    }


@pytest.mark.parametrize(
    "row", [('{"Operations": []}',), ('{"GlobalStats": null}',), ("[]",), None]
)
def test_estimate_statement_cost_without_global_stats(
    row: tuple[str] | None,
) -> None:
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec

    cursor = mock.MagicMock()
    cursor.fetchone.return_value = row

    assert SnowflakeEngineSpec.estimate_statement_cost(
        mock.MagicMock(), "SELECT 1", cursor
    ) == {
        "bytes_scanned": None,
        "partitions_scanned": None,
        "partitions_total": None,
    }


def test_estimate_statement_cost_rejects_non_json() -> None:
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec

    cursor = mock.MagicMock()
    cursor.fetchone.return_value = ("not json",)

    with pytest.raises(json.JSONDecodeError):
        SnowflakeEngineSpec.estimate_statement_cost(
            mock.MagicMock(), "SELECT 1", cursor
        )


def test_query_cost_formatter() -> None:
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec

    assert SnowflakeEngineSpec.query_cost_formatter(
        [
            {
                "bytes_scanned": 1048576,
                "partitions_scanned": 2,
                "partitions_total": 20,
            },
            {
                "bytes_scanned": None,
                "partitions_scanned": None,
                "partitions_total": None,
            },
        ]
    ) == [
        {
            "Bytes scanned": "1.0 MB",
            "Partitions scanned": "2 of 20",
        },
        {
            "Bytes scanned": "",
            "Partitions scanned": "",
        },
    ]


def test_get_allow_cost_estimate() -> None:
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec

    assert SnowflakeEngineSpec.get_allow_cost_estimate({}) is True


def test_get_catalog_names_uses_show_databases() -> None:
    """``SHOW DATABASES`` works without a current database on the session,
    unlike ``information_schema.databases``."""
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec

    inspector = mock.MagicMock()
    conn = inspector.engine.connect.return_value.__enter__.return_value
    conn.execute.return_value = [
        SimpleNamespace(name="ANALYTICS"),
        SimpleNamespace(name="SALES"),
    ]

    result = SnowflakeEngineSpec.get_catalog_names(mock.MagicMock(), inspector)

    assert result == {"ANALYTICS", "SALES"}
    assert str(conn.execute.call_args[0][0]) == "SHOW DATABASES"


def test_importing_the_module_eagerly_loads_the_snowflake_driver() -> None:
    """Importing ``superset.db_engine_specs.snowflake`` should eagerly pull in
    ``snowflake.sqlalchemy`` (and transitively ``snowflake.connector``), so
    that the cold, first-import side effects in those packages (notably
    ``snowflake.connector``'s logging-filter setup, which races under
    concurrent gunicorn/gevent worker threads and can raise ``RuntimeError:
    dictionary changed size during iteration``) happen
    once at single-threaded app-startup time rather than on the first
    request that creates a Snowflake engine.
    """
    import sys

    import superset.db_engine_specs.snowflake  # noqa: F401

    assert "snowflake.sqlalchemy" in sys.modules
    assert "snowflake.connector" in sys.modules
