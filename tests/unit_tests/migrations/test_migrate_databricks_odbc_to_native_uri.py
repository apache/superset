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
"""Tests for migration ``a3f5c9e21b84_migrate_databricks_odbc_to_native_uri``.

Covers the scheme-swap helper, the upgrade() path over a mixture of Databricks
ODBC, native ``databricks://`` and unrelated connections, downgrade() protecting
natively-created ``databricks://`` connections (including ones carrying a copied
marker), skipping rows with malformed ``extra``, and the full round trip.
"""

from __future__ import annotations

from importlib import import_module
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from superset.utils import json

migration = import_module(
    "superset.migrations.versions."
    "2026-09-15_00-00_a3f5c9e21b84_migrate_databricks_odbc_to_native_uri"
)

Database = migration.Database
_swap_scheme = migration._swap_scheme
ODBC_SCHEME = migration.ODBC_SCHEME
NATIVE_SCHEME = migration.NATIVE_SCHEME
MARKER = migration.MIGRATION_MARKER
REVISION = migration.revision

# Superset stores the password as this mask rather than the real credential
MASK = "X" * 10

# ODBC connections keep http_path (and optionally catalog/schema) here, which is
# also where the native databricks:// spec reads them, so it rides along untouched.
EXTRA = json.dumps(
    {"engine_params": {"connect_args": {"http_path": "/sql/1.0/warehouses/abc"}}}
)


@pytest.fixture
def engine():
    engine = create_engine("sqlite:///:memory:")
    migration.Base.metadata.create_all(engine)
    return engine


def _run(migrate, conn) -> None:
    session = Session(bind=conn)
    with (
        patch.object(migration, "op") as mock_op,
        patch.object(migration, "db") as mock_db,
    ):
        mock_op.get_bind.return_value = conn
        mock_db.Session.return_value = session
        migrate()


@pytest.mark.parametrize(
    "uri,expected",
    [
        (
            f"databricks+pyodbc://token:{MASK}@host:443/db",
            f"databricks://token:{MASK}@host:443/db",
        ),
        # unrelated query parameters (e.g. the encryption flag) are preserved
        (
            f"databricks+pyodbc://token:{MASK}@host:443/db?ssl=1",
            f"databricks://token:{MASK}@host:443/db?ssl=1",
        ),
        # http_path in the query string, as in the ODBC spec's documented URI
        (
            f"databricks+pyodbc://token:{MASK}@host:443/db?http_path=/sql/1.0/x",
            f"databricks://token:{MASK}@host:443/db?http_path=/sql/1.0/x",
        ),
    ],
)
def test_swap_scheme_rewrites_only_the_scheme(uri: str, expected: str) -> None:
    assert _swap_scheme(uri, ODBC_SCHEME, NATIVE_SCHEME) == expected


@pytest.mark.parametrize(
    "uri",
    [
        # already migrated / different driver
        f"databricks://token:{MASK}@host:443/db",
        f"databricks://token:{MASK}@host:443?http_path=/x",
        f"databricks+connector://token:{MASK}@host:443/db",
        # the driver string only appears in credentials, not the scheme
        f"postgresql://databricks+pyodbc:{MASK}@host:5432/db",
    ],
)
def test_swap_scheme_leaves_non_matching_uris_alone(uri: str) -> None:
    assert _swap_scheme(uri, ODBC_SCHEME, NATIVE_SCHEME) is None


def test_upgrade_rewrites_only_odbc_connections(engine) -> None:
    with Session(engine) as seed:
        seed.add_all(
            [
                Database(
                    id=1,
                    sqlalchemy_uri=f"databricks+pyodbc://token:{MASK}@host:443/main",
                    extra=EXTRA,
                ),
                # a Databricks connection already on the native scheme
                Database(
                    id=2,
                    sqlalchemy_uri=f"databricks://token:{MASK}@host:443/main",
                    extra=EXTRA,
                ),
                # a different engine, untouched
                Database(
                    id=3,
                    sqlalchemy_uri=f"postgresql://user:{MASK}@host:5432/db",
                    extra=None,
                ),
            ]
        )
        seed.commit()

    with engine.begin() as conn:
        _run(migration.upgrade, conn)

    with Session(engine) as verify:
        migrated = verify.get(Database, 1)
        assert migrated.sqlalchemy_uri == f"databricks://token:{MASK}@host:443/main"
        # credentials-bearing extra is preserved and the marker is added
        extra = json.loads(migrated.extra)
        assert extra["engine_params"]["connect_args"]["http_path"] == (
            "/sql/1.0/warehouses/abc"
        )
        assert extra[MARKER] == {"revision": REVISION, "database_id": 1}

        # native connection is left exactly as it was (no marker)
        native = verify.get(Database, 2)
        assert native.sqlalchemy_uri == f"databricks://token:{MASK}@host:443/main"
        assert MARKER not in json.loads(native.extra)

        assert (
            verify.get(Database, 3).sqlalchemy_uri
            == f"postgresql://user:{MASK}@host:5432/db"
        )


def test_converted_connection_extra_can_be_imported(engine) -> None:
    """Exports of converted connections carry the marker; import must accept it."""
    from superset.databases.schemas import ImportV1DatabaseExtraSchema

    with Session(engine) as seed:
        seed.add(
            Database(
                id=1,
                sqlalchemy_uri=f"databricks+pyodbc://token:{MASK}@host:443/main",
                extra=EXTRA,
            )
        )
        seed.commit()
    with engine.begin() as conn:
        _run(migration.upgrade, conn)

    with Session(engine) as check:
        exported_extra = json.loads(check.get(Database, 1).extra)

    assert MARKER in exported_extra
    loaded = ImportV1DatabaseExtraSchema().load(exported_extra)
    assert loaded[MARKER] == exported_extra[MARKER]
    assert loaded["engine_params"] == exported_extra["engine_params"]


def test_upgrade_skips_rows_with_deeply_nested_extra(engine) -> None:
    """A ``RecursionError`` while parsing ``extra`` skips the row, not the upgrade."""
    with Session(engine) as seed:
        seed.add(
            Database(
                id=1,
                sqlalchemy_uri=f"databricks+pyodbc://token:{MASK}@host:443/main",
                extra="[" * 100000 + "]" * 100000,
            )
        )
        seed.commit()
    with engine.begin() as conn:
        _run(migration.upgrade, conn)

    with Session(engine) as check:
        assert check.get(Database, 1).sqlalchemy_uri.startswith("databricks+pyodbc://")


def test_upgrade_and_downgrade_apply_catalog_perms_for_rows_with_a_catalog(
    engine,
) -> None:
    """Only rows naming a catalog, in the query or ``connect_args``, are handled."""
    with_connect_args = json.dumps(
        {"engine_params": {"connect_args": {"catalog": "from_args"}}}
    )
    with Session(engine) as seed:
        seed.add_all(
            [
                Database(
                    id=1,
                    sqlalchemy_uri=f"databricks+pyodbc://token:{MASK}@h:443/db",
                    extra=with_connect_args,
                ),
                Database(
                    id=2,
                    sqlalchemy_uri=(
                        f"databricks+pyodbc://token:{MASK}@h:443/db?catalog=from_uri"
                    ),
                    extra=EXTRA,
                ),
                Database(
                    id=3,
                    sqlalchemy_uri=f"databricks+pyodbc://token:{MASK}@h:443/db",
                    extra=EXTRA,
                ),
            ]
        )
        seed.commit()

    with patch.object(migration, "_apply_catalog_perms") as apply_perms:
        with engine.begin() as conn:
            _run(migration.upgrade, conn)
        assert apply_perms.call_args.args[1] == {1: "from_args", 2: "from_uri"}
        assert apply_perms.call_args.kwargs == {"upgrade": True}

        with engine.begin() as conn:
            _run(migration.downgrade, conn)
        assert apply_perms.call_args.args[1] == {1: "from_args", 2: "from_uri"}
        assert apply_perms.call_args.kwargs == {"upgrade": False}


@pytest.mark.parametrize(
    "extra",
    [
        {"engine_params": ["legacy"]},
        {"engine_params": {"connect_args": ["legacy"]}},
        {"engine_params": {"connect_args": "catalog=main"}},
    ],
)
def test_upgrade_ignores_non_object_engine_params_and_connect_args(
    engine, extra
) -> None:
    """
    Valid JSON that isn't an object where ``engine_params`` or ``connect_args``
    should be doesn't abort the run: the row has no explicit catalog.
    """
    odbc_uri = f"databricks+pyodbc://token:{MASK}@h:443/db"
    with Session(engine) as seed:
        seed.add_all(
            [
                Database(id=1, sqlalchemy_uri=odbc_uri, extra=json.dumps(extra)),
                Database(
                    id=2,
                    sqlalchemy_uri=f"{odbc_uri}?catalog=from_uri",
                    extra=json.dumps(extra),
                ),
            ]
        )
        seed.commit()

    with patch.object(migration, "_apply_catalog_perms") as apply_perms:
        with engine.begin() as conn:
            _run(migration.upgrade, conn)
        assert apply_perms.call_args.args[1] == {2: "from_uri"}

        with engine.begin() as conn:
            _run(migration.downgrade, conn)
        assert apply_perms.call_args.args[1] == {2: "from_uri"}

    with Session(engine) as verify:
        assert verify.get(Database, 1).sqlalchemy_uri == odbc_uri


def test_schema_only_role_keeps_access_after_upgrade(mocker, session) -> None:
    """
    A role holding only a ``[db].[schema]`` grant is moved onto the catalog-aware
    permission when the connection is converted, and back on downgrade.
    """
    from superset.migrations.shared.security_converge import (
        Permission,
        PermissionView,
        ViewMenu,
    )
    from superset.models.core import Database as CoreDatabase

    engine = session.get_bind()
    CoreDatabase.metadata.create_all(engine)
    mocker.patch.object(migration, "op")
    mocker.patch.object(migration, "db").Session.return_value = session
    mocker.patch("superset.migrations.shared.catalogs.op")
    mocker.patch(
        "superset.migrations.shared.catalogs.db"
    ).Session.return_value = session
    mocker.patch.object(CoreDatabase, "get_all_schema_names", return_value=["public"])
    mocker.patch.object(CoreDatabase, "get_all_catalog_names", return_value=["main"])

    database = CoreDatabase(
        database_name="my_db",
        sqlalchemy_uri=f"databricks+pyodbc://token:{MASK}@host:443/db",
        extra=json.dumps({"engine_params": {"connect_args": {"catalog": "main"}}}),
    )
    session.add(database)
    session.commit()

    def role_views() -> set[tuple[str, str]]:
        return {
            (view_menu, permission)
            for view_menu, permission in session.query(ViewMenu.name, Permission.name)
            .join(PermissionView, ViewMenu.id == PermissionView.view_menu_id)
            .join(Permission, PermissionView.permission_id == Permission.id)
            .all()
        }

    schema_perm = ViewMenu(name="[my_db].[public]")
    session.add(schema_perm)
    session.flush()
    permission = Permission(name="schema_access")
    session.add(permission)
    session.flush()
    session.add(
        PermissionView(permission_id=permission.id, view_menu_id=schema_perm.id)
    )
    session.commit()

    migration.upgrade()
    assert ("[my_db].[main].[public]", "schema_access") in role_views()
    assert ("[my_db].[public]", "schema_access") not in role_views()

    migration.downgrade()
    assert ("[my_db].[public]", "schema_access") in role_views()
    assert ("[my_db].[main].[public]", "schema_access") not in role_views()


def test_downgrade_uses_the_catalog_the_connection_names_now(mocker, session) -> None:
    """
    ``downgrade`` rolls catalogs back against the catalog the connection names at
    downgrade time, not the one it named when it was upgraded.

    Changing a connection's default catalog moves its datasets onto the new
    catalog, and the reverted connection keeps pointing at that catalog, so those
    are the datasets to keep.
    """
    from superset.connectors.sqla.models import SqlaTable
    from superset.models.core import Database as CoreDatabase

    engine = session.get_bind()
    CoreDatabase.metadata.create_all(engine)
    mocker.patch.object(migration, "op")
    mocker.patch.object(migration, "db").Session.return_value = session
    mocker.patch("superset.migrations.shared.catalogs.op")
    mocker.patch(
        "superset.migrations.shared.catalogs.db"
    ).Session.return_value = session

    database = CoreDatabase(
        database_name="my_db",
        sqlalchemy_uri=f"databricks+pyodbc://token:{MASK}@host:443/db",
        extra=json.dumps({"engine_params": {"connect_args": {"catalog": "main"}}}),
    )
    session.add(database)
    session.flush()
    dataset = SqlaTable(table_name="t", schema="public", database_id=database.id)
    session.add(dataset)
    session.commit()
    dataset_id = dataset.id

    migration.upgrade()
    session.expire_all()
    assert session.get(SqlaTable, dataset_id).catalog == "main"

    # Point the connection at another catalog, as an edit through the API would:
    # the update command moves the connection's datasets onto the new catalog.
    database = session.get(CoreDatabase, database.id)
    extra = json.loads(database.extra)
    extra["engine_params"]["connect_args"]["catalog"] = "other"
    database.extra = json.dumps(extra)
    session.query(SqlaTable).filter_by(database_id=database.id).update(
        {"catalog": "other"}
    )
    session.commit()

    migration.downgrade()
    session.expire_all()

    # Rolling back against the upgrade-time catalog would have dropped the dataset
    # as one outside the default catalog.
    dataset = session.get(SqlaTable, dataset_id)
    assert dataset is not None
    assert dataset.catalog is None
    assert json.loads(session.get(CoreDatabase, database.id).extra) == {
        "engine_params": {"connect_args": {"catalog": "other"}}
    }


def test_configuration_method_follows_the_uri_scheme(engine) -> None:
    """Converted rows open the dynamic form; downgrade restores the URI form."""
    with Session(engine) as seed:
        seed.add_all(
            [
                Database(
                    id=1,
                    sqlalchemy_uri=f"databricks+pyodbc://token:{MASK}@host:443/main",
                    extra=EXTRA,
                    configuration_method="sqlalchemy_form",
                ),
                Database(
                    id=2,
                    sqlalchemy_uri="postgresql://u:p@host/db",
                    extra=None,
                    configuration_method="sqlalchemy_form",
                ),
            ]
        )
        seed.commit()

    with engine.begin() as conn:
        _run(migration.upgrade, conn)
    with Session(engine) as check:
        assert check.get(Database, 1).configuration_method == "dynamic_form"
        assert check.get(Database, 2).configuration_method == "sqlalchemy_form"

    with engine.begin() as conn:
        _run(migration.downgrade, conn)
    with Session(engine) as check:
        assert check.get(Database, 1).configuration_method == "sqlalchemy_form"
        assert check.get(Database, 2).configuration_method == "sqlalchemy_form"


def test_upgrade_is_idempotent(engine) -> None:
    with Session(engine) as seed:
        seed.add(
            Database(
                id=1,
                sqlalchemy_uri=f"databricks+pyodbc://token:{MASK}@host:443/main",
                extra=EXTRA,
            )
        )
        seed.commit()

    for _ in range(2):
        with engine.begin() as conn:
            _run(migration.upgrade, conn)

    with Session(engine) as verify:
        assert (
            verify.get(Database, 1).sqlalchemy_uri
            == f"databricks://token:{MASK}@host:443/main"
        )


def test_downgrade_only_reverts_migrated_connections(engine) -> None:
    """
    downgrade must revert the rows upgrade migrated (marker present) and leave
    natively-created databricks:// connections on that scheme.
    """
    marked_extra = json.dumps(
        {
            "engine_params": {"connect_args": {"http_path": "/sql/1.0/warehouses/abc"}},
            MARKER: {"revision": REVISION, "database_id": 1},
        }
    )
    with Session(engine) as seed:
        seed.add_all(
            [
                Database(
                    id=1,
                    sqlalchemy_uri=f"databricks://token:{MASK}@host:443/main",
                    extra=marked_extra,
                ),
                Database(
                    id=2,
                    sqlalchemy_uri=f"databricks://token:{MASK}@host:443/main",
                    extra=EXTRA,
                ),
            ]
        )
        seed.commit()

    with engine.begin() as conn:
        _run(migration.downgrade, conn)

    with Session(engine) as verify:
        reverted = verify.get(Database, 1)
        assert (
            reverted.sqlalchemy_uri == f"databricks+pyodbc://token:{MASK}@host:443/main"
        )
        # the marker is stripped so the row is indistinguishable from the original
        assert MARKER not in json.loads(reverted.extra)

        native = verify.get(Database, 2)
        assert native.sqlalchemy_uri == f"databricks://token:{MASK}@host:443/main"


def test_round_trip_through_upgrade_and_downgrade(engine) -> None:
    original_uri = f"databricks+pyodbc://token:{MASK}@host:443/main"
    with Session(engine) as seed:
        seed.add(Database(id=1, sqlalchemy_uri=original_uri, extra=EXTRA))
        seed.commit()

    with engine.begin() as conn:
        _run(migration.upgrade, conn)
    with engine.begin() as conn:
        _run(migration.downgrade, conn)

    with Session(engine) as verify:
        database = verify.get(Database, 1)
        assert database.sqlalchemy_uri == original_uri
        assert json.loads(database.extra) == json.loads(EXTRA)


def test_upgrade_skips_rows_with_malformed_extra(engine) -> None:
    """
    A row whose extra is not a JSON object is left untouched, and the rest of
    the run still migrates every other ODBC connection.
    """
    odbc_uri = f"databricks+pyodbc://token:{MASK}@host:443/main"
    with Session(engine) as seed:
        seed.add_all(
            [
                Database(id=1, sqlalchemy_uri=odbc_uri, extra="not json"),
                Database(id=2, sqlalchemy_uri=odbc_uri, extra="[1, 2]"),
                Database(id=3, sqlalchemy_uri=odbc_uri, extra=EXTRA),
            ]
        )
        seed.commit()

    with engine.begin() as conn:
        _run(migration.upgrade, conn)

    with Session(engine) as verify:
        for database_id, extra in ((1, "not json"), (2, "[1, 2]")):
            skipped = verify.get(Database, database_id)
            assert skipped.sqlalchemy_uri == odbc_uri
            assert skipped.extra == extra

        migrated = verify.get(Database, 3)
        assert migrated.sqlalchemy_uri == f"databricks://token:{MASK}@host:443/main"
        assert json.loads(migrated.extra)[MARKER] == {
            "revision": REVISION,
            "database_id": 3,
        }


@pytest.mark.parametrize(
    "marker",
    [
        # extra copied from migrated connection id=1 onto a different row
        {"revision": REVISION, "database_id": 1},
        # a marker from a different revision
        {"revision": "000000000000", "database_id": 2},
        # a bare truthy value that does not identify this revision and row
        True,
    ],
)
def test_downgrade_ignores_markers_not_written_for_the_row(engine, marker) -> None:
    native_uri = f"databricks://token:{MASK}@host:443/main"
    extra = json.dumps({MARKER: marker})
    with Session(engine) as seed:
        seed.add(Database(id=2, sqlalchemy_uri=native_uri, extra=extra))
        seed.commit()

    with engine.begin() as conn:
        _run(migration.downgrade, conn)

    with Session(engine) as verify:
        native = verify.get(Database, 2)
        assert native.sqlalchemy_uri == native_uri
        assert native.extra == extra


def test_downgrade_skips_rows_with_malformed_extra(engine) -> None:
    native_uri = f"databricks://token:{MASK}@host:443/main"
    with Session(engine) as seed:
        seed.add(Database(id=1, sqlalchemy_uri=native_uri, extra="not json"))
        seed.commit()

    with engine.begin() as conn:
        _run(migration.downgrade, conn)

    with Session(engine) as verify:
        assert verify.get(Database, 1).sqlalchemy_uri == native_uri


def test_upgrade_preserves_odbc_connect_args_and_skips_legacy_connector(
    engine,
) -> None:
    """
    ODBC-only connect args (``driver_path``) ride along unchanged, and a legacy
    ``databricks+connector`` row is left for ``b8f3a2c91d64``'s own conversion
    rather than being touched by either direction of this migration.
    """
    odbc_extra = {
        "engine_params": {
            "connect_args": {
                "http_path": "/sql/1.0/endpoints/abc",
                "driver_path": "/opt/simba/spark/lib/64/libsparkodbc_sb64.so",
            }
        },
        "metadata_params": {},
    }
    legacy_uri = f"databricks+connector://token:{MASK}@host:443/main"
    with Session(engine) as seed:
        seed.add_all(
            [
                Database(
                    id=1,
                    sqlalchemy_uri=f"databricks+pyodbc://token:{MASK}@host:443/main",
                    extra=json.dumps(odbc_extra),
                ),
                Database(id=2, sqlalchemy_uri=legacy_uri, extra=EXTRA),
            ]
        )
        seed.commit()

    with engine.begin() as conn:
        _run(migration.upgrade, conn)

    with Session(engine) as verify:
        migrated = verify.get(Database, 1)
        assert migrated.sqlalchemy_uri == f"databricks://token:{MASK}@host:443/main"
        extra = json.loads(migrated.extra)
        assert extra.pop(MARKER) == {"revision": REVISION, "database_id": 1}
        assert extra == odbc_extra
        assert verify.get(Database, 2).sqlalchemy_uri == legacy_uri

    with engine.begin() as conn:
        _run(migration.downgrade, conn)

    with Session(engine) as verify:
        reverted = verify.get(Database, 1)
        assert (
            reverted.sqlalchemy_uri == f"databricks+pyodbc://token:{MASK}@host:443/main"
        )
        assert json.loads(reverted.extra) == odbc_extra
        legacy = verify.get(Database, 2)
        assert legacy.sqlalchemy_uri == legacy_uri
        assert legacy.extra == EXTRA
