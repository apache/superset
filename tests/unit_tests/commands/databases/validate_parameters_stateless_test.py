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

"""
SIP-99C (#47688): ``ValidateDatabaseParametersCommand.validate()`` must not
mutate command state.

``validate()`` used to load the existing database onto ``self._model``, so
``run()`` depended on ``validate()`` having run first. ``validate()`` now
delegates to ``_load_model()``, which returns the model, and ``run()`` calls
that helper directly.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

from pytest_mock import MockerFixture

from superset.commands.database.validate import ValidateDatabaseParametersCommand
from superset.constants import PASSWORD_MASK


def _existing_database(mocker: MockerFixture) -> MagicMock:
    existing = mocker.MagicMock()
    existing.safe_sqlalchemy_uri.return_value = (
        f"postgresql://u:{PASSWORD_MASK}@host1/d"
    )
    existing.sqlalchemy_uri_decrypted = "postgresql://u:realpass@host1/d"
    existing.encrypted_extra = "{}"
    existing.extra = "{}"
    existing.ssh_tunnel = None
    return existing


def _patch_dao(mocker: MockerFixture, existing: MagicMock | None = None) -> MagicMock:
    database_dao = mocker.patch("superset.commands.database.validate.DatabaseDAO")
    database_dao.find_by_id.return_value = existing
    database_dao.validate_update_uniqueness.return_value = True
    database_dao.validate_uniqueness.return_value = True
    return database_dao


def test_validate_is_stateless_when_updating(mocker: MockerFixture) -> None:
    existing = _existing_database(mocker)
    _patch_dao(mocker, existing)

    command = ValidateDatabaseParametersCommand(
        {
            "id": 1,
            "engine": "postgresql",
            "parameters": {"host": "host1"},
        }
    )
    before = dict(command.__dict__)
    command.validate()

    assert command.__dict__ == before
    assert "_model" not in command.__dict__


def test_validate_is_stateless_when_creating(mocker: MockerFixture) -> None:
    database_dao = _patch_dao(mocker)

    command = ValidateDatabaseParametersCommand(
        {
            "engine": "postgresql",
            "parameters": {"host": "host1"},
        }
    )
    before = dict(command.__dict__)
    command.validate()

    assert command.__dict__ == before
    assert "_model" not in command.__dict__
    database_dao.find_by_id.assert_not_called()


def test_validate_twice_leaves_state_unchanged(mocker: MockerFixture) -> None:
    existing = _existing_database(mocker)
    _patch_dao(mocker, existing)

    command = ValidateDatabaseParametersCommand(
        {
            "id": 1,
            "engine": "postgresql",
            "parameters": {"host": "host1"},
        }
    )
    before = dict(command.__dict__)
    command.validate()
    command.validate()

    assert command.__dict__ == before
    assert "_model" not in command.__dict__


def test_run_loads_the_stored_database_without_prior_validate(
    mocker: MockerFixture,
) -> None:
    """``run()`` still reuses the stored password when the destination is unchanged."""
    existing = _existing_database(mocker)
    database_dao = _patch_dao(mocker, existing)
    database = database_dao.build_db_for_connection_test.return_value
    with database.get_sqla_engine() as engine:
        engine.dialect.do_ping.return_value = True

    mocker.patch(
        "superset.commands.database.validate.get_engine_spec",
        return_value=mocker.MagicMock(
            validate_parameters=mocker.MagicMock(return_value=[]),
            get_extra_from_parameters=lambda parameters, extra: extra,
            build_sqlalchemy_uri=mocker.MagicMock(
                return_value=f"postgresql://u:{PASSWORD_MASK}@host1/d"
            ),
            unmask_encrypted_extra=mocker.MagicMock(return_value="{}"),
        ),
    )

    properties: dict[str, Any] = {
        "id": 1,
        "engine": "postgresql",
        "parameters": {
            "host": "host1",
            "port": 5432,
            "username": "u",
            "password": PASSWORD_MASK,
            "database": "d",
        },
    }
    ValidateDatabaseParametersCommand(properties).run()

    database_dao.find_by_id.assert_called_once_with(1)
    database.set_sqlalchemy_uri.assert_called_once_with(
        existing.sqlalchemy_uri_decrypted
    )


def test_run_after_validate_still_loads_the_stored_database(
    mocker: MockerFixture,
) -> None:
    existing = _existing_database(mocker)
    database_dao = _patch_dao(mocker, existing)
    database = database_dao.build_db_for_connection_test.return_value
    with database.get_sqla_engine() as engine:
        engine.dialect.do_ping.return_value = True

    mocker.patch(
        "superset.commands.database.validate.get_engine_spec",
        return_value=mocker.MagicMock(
            validate_parameters=mocker.MagicMock(return_value=[]),
            get_extra_from_parameters=lambda parameters, extra: extra,
            build_sqlalchemy_uri=mocker.MagicMock(
                return_value=f"postgresql://u:{PASSWORD_MASK}@host1/d"
            ),
            unmask_encrypted_extra=mocker.MagicMock(return_value="{}"),
        ),
    )

    command = ValidateDatabaseParametersCommand(
        {
            "id": 1,
            "engine": "postgresql",
            "parameters": {
                "host": "host1",
                "port": 5432,
                "username": "u",
                "password": PASSWORD_MASK,
                "database": "d",
            },
        }
    )
    command.validate()
    command.run()

    assert "_model" not in command.__dict__
    database.set_sqlalchemy_uri.assert_called_once_with(
        existing.sqlalchemy_uri_decrypted
    )
