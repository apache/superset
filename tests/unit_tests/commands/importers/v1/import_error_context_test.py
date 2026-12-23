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
"""Saved-query and annotation-layer imports report failures per file."""

import copy
from types import SimpleNamespace

import pytest
from marshmallow import ValidationError
from pytest_mock import MockerFixture
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm.session import Session

from superset.commands.annotation_layer.importers.v1 import (
    ImportAnnotationLayersCommand,
)
from superset.commands.dataset.exceptions import DatasetRLSWriteRequiredError
from superset.commands.dataset.importers.v1.utils import _rls_write_required
from superset.commands.exceptions import ForbiddenError
from superset.commands.importers.v1.errors import (
    import_error_context,
    ImportAssetError,
)
from superset.commands.query.importers.v1 import ImportSavedQueriesCommand
from superset.databases.error_provenance import mark_database_engine_error
from superset.models.core import Database
from tests.unit_tests.fixtures.assets_configs import databases_config

DATABASE_UUID = databases_config["databases/examples.yaml"]["uuid"]
QUERY_FILE = "queries/examples/my_query.yaml"


def _saved_query_configs() -> dict[str, dict[str, object]]:
    configs = copy.deepcopy(databases_config)
    configs[QUERY_FILE] = {
        "label": "my query",
        "sql": "SELECT 1",
        "uuid": "05b679b5-8eaf-452c-b874-a7a774cfa4e9",
        "database_uuid": DATABASE_UUID,
    }
    return configs


def test_saved_query_import_names_failing_database(
    mocker: MockerFixture, session: Session
) -> None:
    """A recognized database failure is a 400, not a 500 SavedQueryImportError."""
    Database.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    configs = _saved_query_configs()
    configs["databases/examples.yaml"]["sqlalchemy_uri"] = "postgresql://user@host/db"
    error = OperationalError(
        None,
        None,
        Exception('password authentication failed for user "hidden-user"'),
    )
    # Raised by the imported connection's engine, which marks its errors.
    mark_database_engine_error(SimpleNamespace(sqlalchemy_exception=error))
    mocker.patch(
        "superset.commands.query.importers.v1.import_database",
        side_effect=error,
    )

    with pytest.raises(ImportAssetError) as caught:
        ImportSavedQueriesCommand._import(configs)

    assert caught.value.status == 400
    assert "databases/examples.yaml" in caught.value.message
    assert "credentials" in caught.value.message
    assert "hidden-user" not in caught.value.message


def test_saved_query_import_forbidden_names_query(
    mocker: MockerFixture, session: Session
) -> None:
    """A refused saved-query overwrite stays a 403 and names the file."""
    Database.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    mocker.patch(
        "superset.commands.query.importers.v1.import_database",
        return_value=mocker.MagicMock(uuid=DATABASE_UUID, id=1),
    )
    mocker.patch(
        "superset.commands.query.importers.v1.import_saved_query",
        side_effect=ForbiddenError("You can't overwrite this saved query."),
    )

    with pytest.raises(ImportAssetError) as caught:
        ImportSavedQueriesCommand._import(_saved_query_configs(), overwrite=True)

    assert caught.value.status == 403
    assert QUERY_FILE in caught.value.message
    assert "Reference:" in caught.value.message


def test_annotation_layer_import_invalid_layer_is_400(
    mocker: MockerFixture,
) -> None:
    """An invalid layer is a 400 naming the file, not a 500."""
    mocker.patch(
        "superset.commands.annotation_layer.importers.v1.import_annotation_layer",
        side_effect=ValidationError("internal-detail"),
    )

    with pytest.raises(ImportAssetError) as caught:
        ImportAnnotationLayersCommand._import({"annotation_layers/layer.yaml": {}})

    assert caught.value.status == 400
    assert "annotation_layers/layer.yaml" in caught.value.message
    assert "internal-detail" not in caught.value.message


def test_annotation_layer_import_unexpected_failure_has_reference(
    mocker: MockerFixture,
) -> None:
    """An unexpected failure stays a 500 but names the file and a log reference."""
    mocker.patch(
        "superset.commands.annotation_layer.importers.v1.import_annotation_layer",
        side_effect=RuntimeError("internal-secret"),
    )

    with pytest.raises(ImportAssetError) as caught:
        ImportAnnotationLayersCommand._import({"annotation_layers/layer.yaml": {}})

    assert caught.value.status == 500
    assert "annotation_layers/layer.yaml" in caught.value.message
    assert "Reference:" in caught.value.message
    assert "internal-secret" not in caught.value.message


def test_saved_query_import_metadata_failure_is_not_a_connection_error(
    mocker: MockerFixture, session: Session
) -> None:
    """Writing a saved query only touches the metadata database, so a failure
    there is a 500 with a reference, not a prompt to test the destination
    connection."""
    Database.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    mocker.patch(
        "superset.commands.query.importers.v1.import_database",
        return_value=mocker.MagicMock(uuid=DATABASE_UUID, id=1),
    )
    mocker.patch(
        "superset.commands.query.importers.v1.import_saved_query",
        side_effect=OperationalError(None, None, Exception("internal-detail")),
    )

    with pytest.raises(ImportAssetError) as caught:
        ImportSavedQueriesCommand._import(_saved_query_configs())

    assert caught.value.status == 500
    assert caught.value.message.startswith(f"Could not import {QUERY_FILE}.")
    assert "Reference:" in caught.value.message
    assert "destination database" not in caught.value.message
    assert "internal-detail" not in caught.value.message


def test_row_level_security_refusal_has_one_recovery_sentence() -> None:
    """A refusal that states its own recovery step does not get a second one."""
    refusal = _rls_write_required("my_table", {"rule_a", "rule_b"})

    with pytest.raises(ImportAssetError) as caught:
        with import_error_context("datasets/examples/my_table.yaml"):
            raise refusal

    message = caught.value.message
    assert caught.value.status == 403
    assert "datasets/examples/my_table.yaml" in message
    assert "requires can_write on Row Level Security." in message
    assert (
        "Ask a user who can manage row level security rules to run this import."
        in message
    )
    assert message.count("Ask ") == 1
    assert "Reference:" in message


def test_row_level_security_refusal_declares_its_recovery_step() -> None:
    """The refusal's own type says its message ends with a recovery step."""
    refusal = _rls_write_required("my_table", {"rule_a"})

    assert type(refusal) is DatasetRLSWriteRequiredError
    assert isinstance(refusal, ForbiddenError)
    assert DatasetRLSWriteRequiredError.includes_recovery is True
    assert "includes_recovery" not in vars(refusal)
    assert ForbiddenError.includes_recovery is False


def test_row_level_security_refusal_is_translatable(mocker: MockerFixture) -> None:
    """The refusal is one translatable message with named parameters."""
    translate = mocker.patch(
        "superset.commands.dataset.importers.v1.utils.__",
        side_effect=lambda message, **params: "translated: " + message % params,
    )

    refusal = _rls_write_required("my_table", {"rule_b", "rule_a"})

    translate.assert_called_once()
    assert translate.call_args.kwargs == {
        "table_name": "'my_table'",
        "rule_names": "rule_a, rule_b",
    }
    assert refusal.message == (
        "translated: Linking dataset 'my_table' to row level security rules "
        "rule_a, rule_b requires can_write on Row Level Security. Ask a user "
        "who can manage row level security rules to run this import."
    )


def test_forbidden_error_without_recovery_step_gets_one() -> None:
    """A reason-only refusal still gets the shared recovery sentence."""
    with pytest.raises(ImportAssetError) as caught:
        with import_error_context("queries/examples/my_query.yaml"):
            raise ForbiddenError("You can't overwrite this saved query.")

    message = caught.value.message
    assert caught.value.status == 403
    assert "You can't overwrite this saved query." in message
    assert message.count("Ask ") == 1
    assert "Reference:" in message
