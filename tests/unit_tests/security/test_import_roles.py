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

import unicodedata
from unittest.mock import patch

import pytest
from marshmallow import ValidationError
from sqlalchemy.exc import IntegrityError

from superset.commands.security.import_roles import ImportRolesCommand
from superset.extensions import db, security_manager
from tests.conftest import with_config


class _RTrimRole(db.Model):
    """Test row whose name comparison ignores trailing spaces, like MySQL."""

    __tablename__ = "test_import_roles_rtrim"
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(64, collation="RTRIM"), nullable=False, unique=True)


class _NoCaseRole(db.Model):
    """Test row whose name comparison ignores case, like MySQL."""

    __tablename__ = "test_import_roles_nocase"
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(64, collation="NOCASE"), nullable=False, unique=True)


class _AccentNoCaseRole(db.Model):
    """Test row with the comparison shape of MySQL 8's accent-insensitive CI."""

    __tablename__ = "test_import_roles_accent_nocase"
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(
        db.String(64, collation="ACCENT_NOCASE"), nullable=False, unique=True
    )


def _fold_accents(value: str) -> str:
    return "".join(
        character
        for character in unicodedata.normalize("NFKD", value).casefold()
        if not unicodedata.combining(character)
    )


def _register_collations() -> None:
    connection = db.session.connection().connection.driver_connection
    connection.create_collation(
        "RTRIM",
        lambda left, right: (
            (left.rstrip(" ") > right.rstrip(" "))
            - (left.rstrip(" ") < right.rstrip(" "))
        ),
    )
    connection.create_collation(
        "ACCENT_NOCASE",
        lambda left, right: (
            (_fold_accents(left) > _fold_accents(right))
            - (_fold_accents(left) < _fold_accents(right))
        ),
    )


def test_import_conflict_is_reported_as_an_input_error(app_context: None) -> None:
    """A uniqueness violation during any lookup maps to a 400, not a 500."""
    command = ImportRolesCommand([{"name": "analyst", "permissions": []}])
    with (
        patch.object(ImportRolesCommand, "_get_managed_role_names", return_value=set()),
        patch.object(
            ImportRolesCommand,
            "_get_or_create_named",
            side_effect=IntegrityError("INSERT", {}, Exception("duplicate")),
        ),
        pytest.raises(ValidationError) as exc_info,
    ):
        command.run()

    assert "conflicts with an existing one" in str(exc_info.value.messages)


def test_unresolved_permission_view_is_reported_as_an_input_error(
    app_context: None,
) -> None:
    """A pair whose names resolve to no rows is a 400, not a KeyError or a 500."""
    command = ImportRolesCommand(
        [
            {
                "name": "analyst",
                "permissions": [
                    {
                        "permission": {"name": "can_read"},
                        "view_menu": {"name": "Dashboard"},
                    }
                ],
            }
        ]
    )
    with (
        patch.object(ImportRolesCommand, "_get_managed_role_names", return_value=set()),
        patch.object(ImportRolesCommand, "_get_or_create_named", return_value={}),
        pytest.raises(ValidationError) as exc_info,
    ):
        command.run()

    assert "conflicts with an existing one" in str(exc_info.value.messages)


@with_config({"AUTH_ROLE_ADMIN": "CustomAdmin", "AUTH_ROLE_PUBLIC": "CustomPublic"})
def test_managed_role_names_include_builtin_literals(app_context: None) -> None:
    """Overriding the role names must not drop the roles init still rebuilds."""
    managed = ImportRolesCommand._get_managed_role_names()

    assert {"admin", "public", "alpha", "gamma", "sql_lab"} <= managed
    assert {"customadmin", "custompublic"} <= managed


@pytest.mark.parametrize(
    ("model", "stored_name", "file_names", "created_name", "resolved_name"),
    [
        (_RTrimRole, "Foo", ["Foo ", "foo"], "foo", "Foo "),
        (_NoCaseRole, "foo", ["FOO", "foo "], "foo ", "FOO"),
    ],
)
def test_lookup_creates_a_name_the_database_treats_as_distinct(
    app_context: None,
    model: type[db.Model],
    stored_name: str,
    file_names: list[str],
    created_name: str,
    resolved_name: str,
) -> None:
    """A fold-key match is only used when the database confirms that spelling.

    SQLite column collations stand in for MySQL: a name that the batch query
    returns for a different spelling must not be merged into the stored row.
    """
    _register_collations()
    model.__table__.create(db.engine, checkfirst=True)
    try:
        stored_role = model(name=stored_name)
        db.session.add(stored_role)
        db.session.flush()

        resolved, created = ImportRolesCommand._lookup_or_create_named(
            model, set(file_names)
        )

        assert [role.name for role in created] == [created_name]
        assert resolved[resolved_name] is stored_role
        assert resolved[created_name] is created[0]
    finally:
        db.session.rollback()  # pylint: disable=consider-using-transaction
        model.__table__.drop(db.engine, checkfirst=True)


def test_lookup_resolves_to_an_earlier_row_created_by_the_import(
    app_context: None,
) -> None:
    """A spelling that matches any row created here is not a stored conflict."""
    _register_collations()
    _NoCaseRole.__table__.create(db.engine, checkfirst=True)
    try:
        resolved, created = ImportRolesCommand._lookup_or_create_named(
            _NoCaseRole, {"FOO", "FOO ", "foo"}
        )

        assert [role.name for role in created] == ["FOO", "FOO "]
        assert resolved["foo"] is resolved["FOO"]
        assert resolved["FOO "] is created[1]
    finally:
        db.session.rollback()  # pylint: disable=consider-using-transaction
        _NoCaseRole.__table__.drop(db.engine, checkfirst=True)


def test_lookup_fails_closed_when_a_row_was_not_created_by_the_import(
    app_context: None,
) -> None:
    """A second spelling must not be handed a row the import did not create."""
    _register_collations()
    _AccentNoCaseRole.__table__.create(db.engine, checkfirst=True)
    try:
        db.session.add(_AccentNoCaseRole(name="Public"))
        db.session.flush()

        with pytest.raises(ValidationError) as exc_info:
            ImportRolesCommand._create_missing_named(
                _AccentNoCaseRole, ["Públic ", "públic"]
            )

        assert "conflicts with an existing one" in str(exc_info.value.messages)
    finally:
        db.session.rollback()  # pylint: disable=consider-using-transaction
        _AccentNoCaseRole.__table__.drop(db.engine, checkfirst=True)


def test_import_rejects_a_managed_role_reached_through_another_spelling(
    app_context: None,
) -> None:
    """A resolved managed row is a conflict, whatever spelling reached it."""
    public_role = security_manager.find_role("Public")
    assert public_role
    command = ImportRolesCommand([{"name": "Públic", "permissions": []}])
    with (
        patch.object(
            ImportRolesCommand,
            "_lookup_or_create_named",
            return_value=({"Públic": public_role}, []),
        ),
        pytest.raises(ValidationError) as exc_info,
    ):
        command.run()

    assert "conflicts with an existing one" in str(exc_info.value.messages)
