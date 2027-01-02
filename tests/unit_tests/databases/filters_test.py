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

import pytest
from flask_appbuilder.models.sqla.interface import SQLAInterface
from pytest_mock import MockerFixture
from sqlalchemy import create_engine
from sqlalchemy.dialects import mysql, postgresql, sqlite
from sqlalchemy.engine.interfaces import Dialect
from sqlalchemy.orm import Session, sessionmaker

from superset.databases.filters import (
    can_access_databases,
    DatabaseFilter,
    parse_database_perms,
)
from superset.extensions import security_manager


def test_can_access_databases(mocker: MockerFixture) -> None:
    """
    Test the `can_access_databases` function.
    """
    mocker.patch.object(
        security_manager,
        "user_view_menu_names",
        side_effect=[
            {
                "[my_db].[examples].[public].[table1](id:1)",
                "[my_other_db].[examples].[public].[table1](id:2)",
            },
            {"[my_db].(id:42)", "[my_other_db].(id:43)"},
            {"[my_db].[examples]", "[my_db].[other]"},
            {
                "[my_db].[examples].[information_schema]",
                "[my_db].[other].[secret]",
                "[third_db].[schema]",
            },
        ],
    )

    assert can_access_databases("datasource_access") == {"my_db", "my_other_db"}
    assert can_access_databases("database_access") == {"my_db", "my_other_db"}
    assert can_access_databases("catalog_access") == {"my_db"}
    assert can_access_databases("schema_access") == {"my_db", "third_db"}


def test_database_filter_full_db_access(mocker: MockerFixture) -> None:
    """
    Test the `DatabaseFilter` class when the user has full database access.

    In this case the query should be returned unmodified.
    """
    from superset.models.core import Database

    mocker.patch("flask.current_app.config", {"EXTRA_DYNAMIC_QUERY_FILTERS": False})
    mocker.patch.object(security_manager, "can_access_all_databases", return_value=True)

    engine = create_engine("sqlite://")
    Session = sessionmaker(bind=engine)  # noqa: N806
    session = Session()
    query = session.query(Database)

    filter_ = DatabaseFilter("id", SQLAInterface(Database))
    filtered_query = filter_.apply(query, None)

    assert filtered_query == query


def test_database_filter(mocker: MockerFixture) -> None:
    """
    Test the `DatabaseFilter` class with specific permissions.
    """
    from superset.models.core import Database

    mocker.patch("flask.current_app.config", {"EXTRA_DYNAMIC_QUERY_FILTERS": False})
    mocker.patch.object(
        security_manager,
        "can_access_all_databases",
        return_value=False,
    )
    mocker.patch.object(
        security_manager,
        "user_view_menu_names",
        side_effect=[
            # return lists instead of sets to ensure order
            ["[my_db].(id:42)", "[my_other_db].(id:43)"],
            ["[my_db].[examples]", "[my_db].[other]"],
            [
                "[my_db].[examples].[information_schema]",
                "[my_db].[other].[secret]",
                "[third_db].[schema]",
            ],
            [
                "[my_db].[examples].[public].[table1](id:1)",
                "[my_other_db].[examples].[public].[table1](id:2)",
            ],
        ],
    )

    engine = create_engine("sqlite://")
    Session = sessionmaker(bind=engine)  # noqa: N806
    session = Session()
    query = session.query(Database)

    filter_ = DatabaseFilter("id", SQLAInterface(Database))
    filtered_query = filter_.apply(query, None)

    compiled_query = filtered_query.statement.compile(
        engine,
        compile_kwargs={"literal_binds": True},
    )
    assert (
        str(compiled_query)
        == "SELECT dbs.id, dbs.verbose_name, dbs.database_name, dbs.sqlalchemy_uri, dbs.password, dbs.cache_timeout, dbs.select_as_create_table_as, dbs.expose_in_sqllab, dbs.configuration_method, dbs.allow_run_async, dbs.allow_file_upload, dbs.allow_ctas, dbs.allow_cvas, dbs.allow_dml, dbs.force_ctas_schema, dbs.extra, dbs.encrypted_extra, dbs.impersonate_user, dbs.server_cert, dbs.is_managed_externally, dbs.external_url, dbs.created_on, dbs.changed_on, dbs.created_by_fk, dbs.changed_by_fk, dbs.uuid, ssh_tunnels_1.id AS id_1, ssh_tunnels_1.database_id, ssh_tunnels_1.server_address, ssh_tunnels_1.server_port, ssh_tunnels_1.username, ssh_tunnels_1.password AS password_1, ssh_tunnels_1.private_key, ssh_tunnels_1.private_key_password, ssh_tunnels_1.server_host_key, ssh_tunnels_1.created_on AS created_on_1, ssh_tunnels_1.changed_on AS changed_on_1, ssh_tunnels_1.created_by_fk AS created_by_fk_1, ssh_tunnels_1.changed_by_fk AS changed_by_fk_1, ssh_tunnels_1.extra_json, ssh_tunnels_1.uuid AS uuid_1 \nFROM dbs LEFT OUTER JOIN ssh_tunnels AS ssh_tunnels_1 ON dbs.id = ssh_tunnels_1.database_id \nWHERE dbs.id = 42 AND dbs.database_name = 'my_db' OR dbs.id = 43 AND dbs.database_name = 'my_other_db' OR dbs.database_name IN ('my_db', 'my_other_db', 'third_db')"  # noqa: E501
    )


def mock_user_perms(
    mocker: MockerFixture,
    database_access: list[str],
    catalog_access: list[str] | None = None,
    schema_access: list[str] | None = None,
    datasource_access: list[str] | None = None,
) -> None:
    """
    Give the current user these permission names, and no all-database access.
    """
    perms = {
        "database_access": database_access,
        "catalog_access": catalog_access or [],
        "schema_access": schema_access or [],
        "datasource_access": datasource_access or [],
    }
    mocker.patch.dict("flask.current_app.config", {"EXTRA_DYNAMIC_QUERY_FILTERS": {}})
    mocker.patch.object(
        security_manager,
        "can_access_all_databases",
        return_value=False,
    )
    mocker.patch.object(
        security_manager,
        "user_view_menu_names",
        side_effect=lambda permission_name: perms[permission_name],
    )


def add_databases(session: Session, names: dict[int, str]) -> None:
    """
    Create the ``dbs`` table and one database per ``{id: database_name}`` item.
    """
    from superset.models.core import Database

    Database.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    for database_id, database_name in names.items():
        session.add(
            Database(
                id=database_id,
                database_name=database_name,
                sqlalchemy_uri="sqlite://",
            )
        )
    session.flush()


def filtered_database_names(session: Session) -> list[str]:
    """
    Return the names of the databases ``DatabaseFilter`` lets through, sorted.
    """
    from superset.models.core import Database

    filter_ = DatabaseFilter("id", SQLAInterface(Database))
    query = filter_.apply(session.query(Database), None)
    return sorted(database.database_name for database in query.all())


@pytest.mark.parametrize(
    "database_perms, expected",
    [
        ([], []),
        (["[my_db].(id:42)"], [(42, "my_db")]),
        # sorted and de-duplicated, whatever order the permissions come in
        (
            ["[b].(id:2)", "[a].(id:10)", "[b].(id:2)", "[a].(id:1)"],
            [(1, "a"), (2, "b"), (10, "a")],
        ),
        # the name is everything between the outer brackets
        (["[].(id:0)"], [(0, "")]),
        (["[a].(id:1)].(id:2)"], [(2, "a].(id:1)")]),
        (["[[a]].(id:1)"], [(1, "[a]")]),
        (["[two\nlines].(id:3)"], [(3, "two\nlines")]),
        # names that `Database.perm` can't produce match no database
        (
            [
                "",
                "my_db",
                "[my_db]",
                "[my_db].(id:)",
                "[my_db].(id:abc)",
                "[my_db].(id:-1)",
                "[my_db].(id:01)",
                "[my_db].(id: 1)",
                "[my_db].(id:1.0)",
                "[my_db].(id:\u0661)",
                "[my_db].(id:1) ",
                " [my_db].(id:1)",
                "[my_db].(id:1)\n",
                "[my_db].[schema]",
                "[my_db].[examples].[public].[table1](id:1)",
            ],
            [],
        ),
    ],
)
def test_parse_database_perms(
    database_perms: list[str],
    expected: list[tuple[int, str]],
) -> None:
    """
    Test that `parse_database_perms` reads only well-formed database permissions.
    """
    assert parse_database_perms(database_perms) == expected


@pytest.mark.parametrize(
    "database_id, database_name",
    [
        (1, "my_db"),
        (2, "name with spaces"),
        (3, "[brackets].(id:9)"),
        (4, "two\nlines"),
        (5, ""),
        (1234567890, "ünïcödé ✓"),
    ],
)
def test_parse_database_perms_round_trip(database_id: int, database_name: str) -> None:
    """
    Test that parsing the permission name of a database gives back its id and name.
    """
    from superset.models.core import Database

    database = Database(id=database_id, database_name=database_name)
    assert parse_database_perms([database.perm]) == [(database_id, database_name)]


@pytest.mark.parametrize(
    "dialect",
    [mysql.dialect(), postgresql.dialect(), sqlite.dialect()],
    ids=["mysql", "postgresql", "sqlite"],
)
def test_database_filter_compares_columns(
    mocker: MockerFixture,
    dialect: Dialect,
) -> None:
    """
    Test that `DatabaseFilter` doesn't build the permission name in SQL.

    On MySQL the concatenation of `database_name` and the cast `id` can't be
    compared when the table and the connection have different collations.
    """
    from superset.models.core import Database

    mock_user_perms(
        mocker,
        database_access=["[my_db].(id:42)"],
        schema_access=["[third_db].[schema]"],
    )

    engine = create_engine("sqlite://")
    session = sessionmaker(bind=engine)()
    filter_ = DatabaseFilter("id", SQLAInterface(Database))
    filtered_query = filter_.apply(session.query(Database), None)

    where = str(
        filtered_query.statement.whereclause.compile(
            dialect=dialect,
            compile_kwargs={"literal_binds": True},
        )
    )
    assert where == (
        "dbs.id = 42 AND dbs.database_name = 'my_db' "
        "OR dbs.database_name IN ('third_db')"
    )
    assert "concat" not in where.lower()
    assert "||" not in where
    assert "cast" not in where.lower()


def test_database_filter_no_perms(mocker: MockerFixture, session: Session) -> None:
    """
    Test that `DatabaseFilter` returns nothing to a user with no permissions.
    """
    from superset.models.core import Database

    mock_user_perms(mocker, database_access=[])
    add_databases(session, {1: "db_a", 2: "db_b"})

    filter_ = DatabaseFilter("id", SQLAInterface(Database))
    filtered_query = filter_.apply(session.query(Database), None)

    assert str(filtered_query.statement.whereclause) == "false"
    assert filtered_query.all() == []


@pytest.mark.parametrize(
    "perms, expected",
    [
        # a database permission gives its own database only
        ({"database_access": ["[db_a].(id:1)"]}, ["db_a"]),
        ({"database_access": ["[db_a].(id:1)", "[db_c].(id:3)"]}, ["db_a", "db_c"]),
        # a permission whose name no longer matches the database with that id
        # gives nothing
        ({"database_access": ["[stale_name].(id:2)"]}, []),
        ({"database_access": ["[db_a].(id:1)", "[stale_name].(id:2)"]}, ["db_a"]),
        # ...and neither does one whose id belongs to another database
        ({"database_access": ["[db_b].(id:1)"]}, []),
        ({"database_access": ["[db_a].(id:2)", "[db_b].(id:1)"]}, []),
        ({"database_access": ["[db_a].(id:99)"]}, []),
        # malformed permission names give nothing
        ({"database_access": ["db_a", "[db_a]", "[db_a].(id:01)", ""]}, []),
        # catalog, schema and dataset permissions give their database by name
        ({"catalog_access": ["[db_b].[catalog]"]}, ["db_b"]),
        ({"schema_access": ["[db_b].[catalog].[schema]"]}, ["db_b"]),
        ({"datasource_access": ["[db_c].[catalog].[schema].[t](id:7)"]}, ["db_c"]),
        (
            {
                "database_access": ["[db_a].(id:1)"],
                "schema_access": ["[db_b].[catalog].[schema]"],
            },
            ["db_a", "db_b"],
        ),
        # a database whose name looks like a permission name
        ({"database_access": ["[[db_d].(id:1)].(id:4)"]}, ["[db_d].(id:1)"]),
        ({"database_access": ["[db_d].(id:1)"]}, []),
    ],
)
def test_database_filter_results(
    mocker: MockerFixture,
    session: Session,
    perms: dict[str, list[str]],
    expected: list[str],
) -> None:
    """
    Test which databases `DatabaseFilter` returns for a set of permissions.
    """
    mock_user_perms(mocker, **{"database_access": [], **perms})
    add_databases(session, {1: "db_a", 2: "db_b", 3: "db_c", 4: "[db_d].(id:1)"})

    assert filtered_database_names(session) == expected


def test_database_list_filtered_by_database_perm(
    mocker: MockerFixture,
    session: Session,
    client: Any,
    full_api_access: None,
) -> None:
    """
    Test that the database list API returns only the databases whose permission
    the user has, matching both the id and the name in the permission.
    """
    from superset.databases.api import DatabaseRestApi

    DatabaseRestApi.datamodel._session = session
    add_databases(session, {1: "db_a", 2: "db_b"})
    session.commit()
    mock_user_perms(
        mocker,
        database_access=["[db_a].(id:1)", "[stale_name].(id:2)"],
    )
    response = client.get("/api/v1/database/")
    assert response.status_code == 200
    assert response.json["count"] == 1
    assert [row["database_name"] for row in response.json["result"]] == ["db_a"]

    response = client.get("/api/v1/database/2")
    assert response.status_code == 404


@pytest.mark.parametrize(
    "all_databases, expected",
    [
        (True, ["db_a", "db_c"]),
        (False, ["db_a"]),
    ],
)
def test_database_filter_dynamic_filter(
    mocker: MockerFixture,
    session: Session,
    all_databases: bool,
    expected: list[str],
) -> None:
    """
    Test that the `databases` dynamic filter applies on top of the permissions,
    including for a user with access to all databases.
    """
    from superset.models.core import Database

    mock_user_perms(mocker, database_access=["[db_a].(id:1)", "[db_b].(id:2)"])
    mocker.patch.object(
        security_manager,
        "can_access_all_databases",
        return_value=all_databases,
    )
    mocker.patch.dict(
        "flask.current_app.config",
        {
            "EXTRA_DYNAMIC_QUERY_FILTERS": {
                "databases": lambda query: query.filter(
                    Database.database_name != "db_b"
                )
            }
        },
    )
    add_databases(session, {1: "db_a", 2: "db_b", 3: "db_c"})

    assert filtered_database_names(session) == expected


def test_database_filter_other_dynamic_filters(
    mocker: MockerFixture,
    session: Session,
) -> None:
    """
    Test that dynamic filters for other models leave the database filter alone.
    """
    mock_user_perms(mocker, database_access=["[db_a].(id:1)"])
    mocker.patch.dict(
        "flask.current_app.config",
        {"EXTRA_DYNAMIC_QUERY_FILTERS": {"other": lambda query: query.filter(False)}},
    )
    add_databases(session, {1: "db_a", 2: "db_b"})

    assert filtered_database_names(session) == ["db_a"]
