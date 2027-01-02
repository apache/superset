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

from typing import SupportsIndex

import pytest
from flask_appbuilder.models.sqla.interface import SQLAInterface
from pytest_mock import MockerFixture
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from superset.databases.filters import can_access_databases, DatabaseFilter
from superset.extensions import security_manager


def test_can_access_databases(mocker: MockerFixture) -> None:
    """
    Test the `can_access_databases` function.
    """
    lookup = mocker.patch("superset.databases.filters.db.session.query")
    lookup.return_value.all.return_value = [
        (name,) for name in ["my_db", "my_other_db", "third_db"]
    ]
    datasets = lookup.return_value.join.return_value.filter.return_value
    datasets.distinct.return_value.all.return_value = [
        ("my_db",),
        ("my_other_db",),
    ]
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


@pytest.mark.parametrize(
    ("permission", "suffix"),
    [
        ("database_access", "(id:42)"),
        ("catalog_access", "[catalog]"),
        ("schema_access", "[catalog].[schema]"),
    ],
)
@pytest.mark.parametrize(
    "database_name",
    [
        "warehouse",
        "warehouse [prod].eu",
        "warehouse [prod].[eu]",
        "q]",
        "a[b",
        "warehouse [prod].[eu",
        "warehouse [prod].eu]",
    ],
)
def test_can_access_databases_preserves_bracket_dot(
    mocker: MockerFixture, permission: str, suffix: str, database_name: str
) -> None:
    """Preserve literal brackets rather than interpreting them as nesting."""
    mocker.patch(
        "superset.databases.filters.db.session.query"
    ).return_value.all.return_value = [("warehouse [prod",), (database_name,)]
    mocker.patch.object(
        security_manager,
        "user_view_menu_names",
        return_value={f"[{database_name}].{suffix}"},
    )
    assert can_access_databases(permission) == {database_name}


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
    lookup = mocker.patch("superset.databases.filters.db.session.query")
    lookup.return_value.all.return_value = [
        (name,) for name in ["my_db", "my_other_db", "third_db"]
    ]
    datasets = lookup.return_value.join.return_value.filter.return_value
    datasets.distinct.return_value.all.return_value = [
        ("my_db",),
        ("my_other_db",),
    ]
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
        == "SELECT dbs.id, dbs.verbose_name, dbs.database_name, dbs.sqlalchemy_uri, dbs.password, dbs.cache_timeout, dbs.select_as_create_table_as, dbs.expose_in_sqllab, dbs.configuration_method, dbs.allow_run_async, dbs.allow_file_upload, dbs.allow_ctas, dbs.allow_cvas, dbs.allow_dml, dbs.force_ctas_schema, dbs.extra, dbs.encrypted_extra, dbs.impersonate_user, dbs.server_cert, dbs.is_managed_externally, dbs.external_url, dbs.created_on, dbs.changed_on, dbs.created_by_fk, dbs.changed_by_fk, dbs.uuid, ssh_tunnels_1.id AS id_1, ssh_tunnels_1.database_id, ssh_tunnels_1.server_address, ssh_tunnels_1.server_port, ssh_tunnels_1.username, ssh_tunnels_1.password AS password_1, ssh_tunnels_1.private_key, ssh_tunnels_1.private_key_password, ssh_tunnels_1.server_host_key, ssh_tunnels_1.created_on AS created_on_1, ssh_tunnels_1.changed_on AS changed_on_1, ssh_tunnels_1.created_by_fk AS created_by_fk_1, ssh_tunnels_1.changed_by_fk AS changed_by_fk_1, ssh_tunnels_1.extra_json, ssh_tunnels_1.uuid AS uuid_1 \nFROM dbs LEFT OUTER JOIN ssh_tunnels AS ssh_tunnels_1 ON dbs.id = ssh_tunnels_1.database_id \nWHERE ('[' || dbs.database_name || '].(id:' || CAST(dbs.id AS VARCHAR) || ')') IN ('[my_db].(id:42)', '[my_other_db].(id:43)') OR dbs.database_name IN ('my_db', 'my_other_db', 'third_db')"  # noqa: E501
    )


def test_can_access_databases_ignores_unregistered_names(mocker: MockerFixture) -> None:
    """Stale permissions must not invent database names from bracket delimiters."""
    query = mocker.patch("superset.databases.filters.db.session.query")
    query.return_value.all.return_value = [("unrelated",)]
    mocker.patch.object(
        security_manager,
        "user_view_menu_names",
        return_value={"[missing].[schema]"},
    )
    assert can_access_databases("schema_access") == set()


def test_can_access_databases_without_grants_skips_lookup(
    mocker: MockerFixture,
) -> None:
    """Avoid querying registered names when there are no grants to match."""
    query = mocker.patch("superset.databases.filters.db.session.query")
    mocker.patch.object(security_manager, "user_view_menu_names", return_value=set())
    assert can_access_databases("schema_access") == set()
    query.assert_not_called()


@pytest.mark.parametrize(
    "permission",
    ["database_access", "catalog_access", "schema_access", "datasource_access"],
)
def test_can_access_databases_scans_each_permission_once(
    mocker: MockerFixture, permission: str
) -> None:
    """Prefix checks scale with grants, not grants times registered databases."""
    prefixes: list[str | tuple[str, ...]] = []

    class Permission(str):
        """Count prefix comparisons without depending on wall-clock timing."""

        def startswith(
            self,
            prefix: str | tuple[str, ...],
            start: SupportsIndex | None = 0,
            end: SupportsIndex | None = None,
        ) -> bool:
            """Record every comparison made by the permission matcher."""
            prefixes.append(prefix)
            return super().startswith(prefix, start, end)

    names = [f"database_{i:04}" for i in range(1000)]
    lookup = mocker.patch("superset.databases.filters.db.session.query")
    lookup.return_value.all.return_value = [(name,) for name in names]
    datasets = lookup.return_value.join.return_value.filter.return_value
    datasets.distinct.return_value.all.return_value = [(names[-1],)]
    suffix = (
        ".(id:{i})" if permission == "database_access" else ".[catalog].[schema_{i}]"
    )
    if permission == "datasource_access":
        suffix = ".[table_{i}](id:{i})"
    grants = {Permission(f"[{names[-1]}]{suffix.format(i=i)}") for i in range(50)}
    mocker.patch.object(security_manager, "user_view_menu_names", return_value=grants)

    assert can_access_databases(permission) == {names[-1]}
    assert len(prefixes) <= len(grants)


def test_database_filter_loads_registered_names_once(mocker: MockerFixture) -> None:
    """Catalog and schema grants share one registered-name lookup."""
    from superset.models.core import Database

    mocker.patch("flask.current_app.config", {"EXTRA_DYNAMIC_QUERY_FILTERS": False})
    mocker.patch.object(
        security_manager, "can_access_all_databases", return_value=False
    )
    lookup = mocker.patch("superset.databases.filters.db.session.query")
    lookup.return_value.all.return_value = [("warehouse",)]
    mocker.patch.object(
        security_manager,
        "user_view_menu_names",
        side_effect=lambda permission: (
            {"[warehouse].[schema]"}
            if permission in {"catalog_access", "schema_access"}
            else set()
        ),
    )
    engine = create_engine("sqlite://")
    with sessionmaker(bind=engine)() as session:
        DatabaseFilter("id", SQLAInterface(Database)).apply(
            session.query(Database), None
        )
    lookup.assert_called_once_with(Database.database_name)
