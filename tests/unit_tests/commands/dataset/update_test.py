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

import logging
from typing import Any, cast
from unittest.mock import MagicMock

import pytest
from marshmallow import ValidationError
from pytest_mock import MockerFixture

from superset.commands.dataset.exceptions import (
    DatabaseNotFoundValidationError,
    DatasetColumnsExistsValidationError,
    DatasetExistsValidationError,
    DatasetForbiddenError,
    DatasetInvalidError,
    DatasetMetricsExistsValidationError,
    DatasetNotFoundError,
    DatasetSqlRenderValidationError,
    MultiCatalogDisabledValidationError,
    TemplateParamsInvalidValidationError,
)
from superset.commands.dataset.update import (
    _DatasetUpdate,
    DEFAULT_COLUMNS_FOLDER_UUID,
    DEFAULT_METRICS_FOLDER_UUID,
    UpdateDatasetCommand,
    validate_folders,
)
from superset.connectors.sqla.models import MAIN_DTTM_COL_CLEARED_KEY, SqlaTable
from superset.daos.exceptions import (
    DatasetColumnUniqueConstraintError,
    DatasetMetricUniqueConstraintError,
)
from superset.datasets.schemas import DatasetPutSchema, FolderSchema
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import SupersetSecurityException
from superset.models.core import Database
from superset.sql.parse import Table
from superset.subjects.exceptions import SubjectsNotFoundValidationError
from superset.utils import json
from tests.fixtures.time_range_policy import policy
from tests.unit_tests.conftest import with_feature_flags


def _dataset_update(command: UpdateDatasetCommand) -> _DatasetUpdate:
    """Model and payload a direct helper test attached to the command."""
    return _DatasetUpdate(
        model=cast(SqlaTable, command._model),  # noqa: SLF001
        properties=command._properties,  # noqa: SLF001
    )


def test_update_dataset_not_found(mocker: MockerFixture) -> None:
    """
    Test updating an unexisting ID raises a `DatasetNotFoundError`.
    """
    mock_dataset_dao = mocker.patch("superset.commands.dataset.update.DatasetDAO")
    mock_dataset_dao.find_by_id.return_value = None

    with pytest.raises(DatasetNotFoundError):
        UpdateDatasetCommand(1, {"name": "test"}).run()


def test_update_dataset_forbidden(mocker: MockerFixture) -> None:
    """
    Test try updating a dataset without permission raises a `DatasetForbiddenError`.
    """
    mock_dataset_dao = mocker.patch("superset.commands.dataset.update.DatasetDAO")
    mock_dataset_dao.find_by_id.return_value = mocker.MagicMock(
        is_managed_externally=False
    )

    mocker.patch(
        "superset.commands.dataset.update.security_manager.raise_for_editorship",
        side_effect=SupersetSecurityException(
            SupersetError(
                error_type=SupersetErrorType.MISSING_OWNERSHIP_ERROR,
                message="Sample message",
                level=ErrorLevel.ERROR,
            )
        ),
    )

    with pytest.raises(DatasetForbiddenError):
        UpdateDatasetCommand(1, {"name": "test"}).run()


@pytest.mark.parametrize(
    ("dao_error", "validation_error"),
    [
        (DatasetColumnUniqueConstraintError, DatasetColumnsExistsValidationError),
        (DatasetMetricUniqueConstraintError, DatasetMetricsExistsValidationError),
    ],
)
def test_update_dataset_translates_child_name_conflicts(
    mocker: MockerFixture,
    dao_error: type[Exception],
    validation_error: type[ValidationError],
) -> None:
    """Database child-name collisions are reported as field validation errors."""
    cause = dao_error()
    command = UpdateDatasetCommand(1, {})
    model = MagicMock()
    properties: dict[str, Any] = {}
    mocker.patch.object(
        command, "_validated_model_and_properties", return_value=(model, properties)
    )
    update = mocker.patch(
        "superset.commands.dataset.update.DatasetDAO.update", side_effect=cause
    )

    with pytest.raises(DatasetInvalidError) as excinfo:
        command.run()

    assert len(excinfo.value._exceptions) == 1
    assert isinstance(excinfo.value._exceptions[0], validation_error)
    assert excinfo.value.__cause__ is cause
    update.assert_called_once_with(
        model,
        attributes=properties,
        preserve_existing_metrics=False,
        delete_metric_ids=None,
    )


def test_update_dataset_sql_authorized_schema(mocker: MockerFixture) -> None:
    """
    Test that updating a dataset with SQL works when user has schema access.
    """
    mock_dataset_dao = mocker.patch("superset.commands.dataset.update.DatasetDAO")
    mock_database = mocker.MagicMock()
    mock_database.id = 1
    mock_database.get_default_catalog.return_value = "catalog"
    mock_database.allow_multi_catalog = False

    mock_dataset = mocker.MagicMock(is_managed_externally=False)
    mock_dataset.database = mock_database
    mock_dataset.catalog = "catalog"
    mock_dataset.schema = "public"
    mock_dataset.table_name = "test_table"
    mock_dataset.template_params = None
    mock_dataset.editors = []  # No editors to avoid computation issues
    mock_dataset.partition_column = None  # No partition filter mapping

    mock_dataset_dao.find_by_id.return_value = mock_dataset
    mock_dataset_dao.get_database_by_id.return_value = mock_database
    mock_dataset_dao.validate_update_uniqueness.return_value = True
    mock_dataset_dao.update.return_value = mock_dataset

    # Mock successful editorship check
    mocker.patch(
        "superset.commands.dataset.update.security_manager.raise_for_editorship",
    )

    # Mock security manager methods for editor computation
    mocker.patch("superset.commands.utils.security_manager.is_admin", return_value=True)

    # Mock security manager to allow access to the schema
    raise_for_access = mocker.patch(
        "superset.commands.dataset.update.security_manager.raise_for_access",
    )

    # Update dataset with SQL - should work when user has access
    result = UpdateDatasetCommand(
        1, {"sql": "SELECT * FROM public.allowed_table"}
    ).run()

    # The replacement SQL is authorized as submitted, without the editorship
    # accept: dropping ``allow_editorship=False`` here fails this assertion.
    raise_for_access.assert_called_once_with(
        database=mock_database,
        sql="SELECT * FROM public.allowed_table",
        catalog="catalog",
        schema="public",
        template_params={},
        allow_editorship=False,
    )
    # Verify the update was called
    assert result == mock_dataset
    mock_dataset_dao.update.assert_called_once()


def test_update_dataset_sql_unauthorized_schema(mocker: MockerFixture) -> None:
    """
    Test that updating a dataset with SQL to an unauthorized schema raises an error.
    """
    mock_dataset_dao = mocker.patch("superset.commands.dataset.update.DatasetDAO")
    mock_database = mocker.MagicMock()
    mock_database.id = 1
    mock_database.get_default_catalog.return_value = "catalog"
    mock_database.allow_multi_catalog = False

    mock_dataset = mocker.MagicMock(is_managed_externally=False)
    mock_dataset.database = mock_database
    mock_dataset.catalog = "catalog"
    mock_dataset.schema = "public"
    mock_dataset.table_name = "test_table"
    mock_dataset.template_params = None
    mock_dataset.editors = []  # No editors to avoid computation issues
    mock_dataset.partition_column = None  # No partition filter mapping

    mock_dataset_dao.find_by_id.return_value = mock_dataset
    mock_dataset_dao.get_database_by_id.return_value = mock_database
    mock_dataset_dao.validate_update_uniqueness.return_value = True

    # Mock successful editorship check
    mocker.patch(
        "superset.commands.dataset.update.security_manager.raise_for_editorship",
    )

    # Mock security manager methods for editor computation
    mocker.patch("superset.commands.utils.security_manager.is_admin", return_value=True)

    # Mock security manager to raise error for SQL schema access
    mocker.patch(
        "superset.commands.dataset.update.security_manager.raise_for_access",
        side_effect=SupersetSecurityException(
            SupersetError(
                error_type=SupersetErrorType.MISSING_OWNERSHIP_ERROR,
                message="You don't have access to the 'restricted_schema' schema",
                level=ErrorLevel.ERROR,
            )
        ),
    )

    # Try to update dataset with SQL querying an unauthorized schema
    with pytest.raises(DatasetInvalidError) as excinfo:
        UpdateDatasetCommand(
            1, {"sql": "SELECT * FROM restricted_schema.sensitive_table"}
        ).run()

    # Check that the appropriate error message is in the exceptions
    assert any(
        "You don't have access to the 'restricted_schema' schema" in str(exc)
        for exc in excinfo.value._exceptions
    )


def test_update_dataset_template_params_only_change_is_authorized(
    mocker: MockerFixture,
) -> None:
    """
    A change to ``template_params`` alone (SQL text unchanged) can repoint a
    templated ``FROM`` to a different table, so it must be re-authorized --
    with the effective (new) params passed to ``raise_for_access``. Without
    this the update ran no table/SQL access check at all.
    """
    mock_dataset_dao = mocker.patch("superset.commands.dataset.update.DatasetDAO")
    mock_database = mocker.MagicMock()
    mock_database.id = 1
    mock_database.get_default_catalog.return_value = "catalog"
    mock_database.allow_multi_catalog = False

    mock_dataset = mocker.MagicMock(is_managed_externally=False)
    mock_dataset.database = mock_database
    mock_dataset.catalog = "catalog"
    mock_dataset.schema = "public"
    mock_dataset.table_name = "test_table"
    mock_dataset.sql = "SELECT * FROM {{ t }}"
    mock_dataset.template_params = '{"t": "public.ok"}'
    mock_dataset.editors = []

    mock_dataset_dao.find_by_id.return_value = mock_dataset
    mock_dataset_dao.get_database_by_id.return_value = mock_database
    mock_dataset_dao.validate_update_uniqueness.return_value = True

    mocker.patch(
        "superset.commands.dataset.update.security_manager.raise_for_editorship",
    )
    mocker.patch("superset.commands.utils.security_manager.is_admin", return_value=True)
    raise_for_access = mocker.patch(
        "superset.commands.dataset.update.security_manager.raise_for_access",
        side_effect=SupersetSecurityException(
            SupersetError(
                error_type=SupersetErrorType.DATASOURCE_SECURITY_ACCESS_ERROR,
                message="You do not have access to: private.secret",
                level=ErrorLevel.ERROR,
            )
        ),
    )

    with pytest.raises(DatasetInvalidError):
        UpdateDatasetCommand(1, {"template_params": '{"t": "private.secret"}'}).run()

    # The access check ran (params-only change) and rendered with the new params.
    sql_call = next(c for c in raise_for_access.call_args_list if c.kwargs.get("sql"))
    assert sql_call.kwargs["template_params"] == {"t": "private.secret"}
    assert sql_call.kwargs["allow_editorship"] is False


def test_update_dataset_database_id_change_checks_new_database_access(
    mocker: MockerFixture,
) -> None:
    """
    Changing ``database_id`` alone (with no ``sql`` in the payload) must
    still be authorised against the new database connection: ownership of
    the dataset (``raise_for_editorship``) is not enough. When the caller
    isn't authorised for the new database, the update is rejected and the
    dataset is not repointed.
    """
    mock_dataset_dao = mocker.patch("superset.commands.dataset.update.DatasetDAO")
    mock_current_database = mocker.MagicMock()
    mock_current_database.id = 1

    mock_new_database = mocker.MagicMock()
    mock_new_database.id = 2
    mock_new_database.get_default_catalog.return_value = "catalog"
    mock_new_database.allow_multi_catalog = False

    mock_dataset = mocker.MagicMock(is_managed_externally=False)
    mock_dataset.database = mock_current_database
    mock_dataset.catalog = "catalog"
    mock_dataset.schema = "public"
    mock_dataset.table_name = "test_table"
    mock_dataset.sql = None  # physical dataset
    mock_dataset.template_params = None
    mock_dataset.editors = []  # No editors to avoid computation issues
    mock_dataset.partition_column = None  # No partition filter mapping

    mock_dataset_dao.find_by_id.return_value = mock_dataset
    mock_dataset_dao.get_database_by_id.return_value = mock_new_database
    mock_dataset_dao.validate_update_uniqueness.return_value = True

    mocker.patch(
        "superset.commands.dataset.update.security_manager.raise_for_editorship",
    )
    mocker.patch("superset.commands.utils.security_manager.is_admin", return_value=True)

    mock_raise_for_access = mocker.patch(
        "superset.commands.dataset.update.security_manager.raise_for_access",
        side_effect=SupersetSecurityException(
            SupersetError(
                error_type=SupersetErrorType.MISSING_OWNERSHIP_ERROR,
                message="You don't have access to that database",
                level=ErrorLevel.ERROR,
            )
        ),
    )

    with pytest.raises(DatasetInvalidError) as excinfo:
        UpdateDatasetCommand(1, {"database_id": 2}).run()

    # Authorized against the NEW connection, without the editorship accept.
    mock_raise_for_access.assert_called_once_with(
        database=mock_new_database,
        table=Table("test_table", "public", "catalog"),
        allow_editorship=False,
    )
    assert any(
        "You don't have access to that database" in str(exc)
        for exc in excinfo.value._exceptions
    )
    # The update never runs, so the dataset is never repointed.
    mock_dataset_dao.update.assert_not_called()


def test_update_dataset_database_id_change_allowed_with_access(
    mocker: MockerFixture,
) -> None:
    """
    When the caller is authorised for the new database, changing
    ``database_id`` alone succeeds and the dataset is repointed to it.
    """
    mock_dataset_dao = mocker.patch("superset.commands.dataset.update.DatasetDAO")
    mock_current_database = mocker.MagicMock()
    mock_current_database.id = 1

    mock_new_database = mocker.MagicMock()
    mock_new_database.id = 2
    mock_new_database.get_default_catalog.return_value = "catalog"
    mock_new_database.allow_multi_catalog = False

    mock_dataset = mocker.MagicMock(is_managed_externally=False)
    mock_dataset.database = mock_current_database
    mock_dataset.catalog = "catalog"
    mock_dataset.schema = "public"
    mock_dataset.table_name = "test_table"
    mock_dataset.sql = None  # physical dataset
    mock_dataset.template_params = None
    mock_dataset.editors = []  # No editors to avoid computation issues
    mock_dataset.partition_column = None  # No partition filter mapping

    mock_dataset_dao.find_by_id.return_value = mock_dataset
    mock_dataset_dao.get_database_by_id.return_value = mock_new_database
    mock_dataset_dao.validate_update_uniqueness.return_value = True
    mock_dataset_dao.update.return_value = mock_dataset

    mocker.patch(
        "superset.commands.dataset.update.security_manager.raise_for_editorship",
    )
    mocker.patch("superset.commands.utils.security_manager.is_admin", return_value=True)
    mock_raise_for_access = mocker.patch(
        "superset.commands.dataset.update.security_manager.raise_for_access",
    )

    result = UpdateDatasetCommand(1, {"database_id": 2}).run()

    mock_raise_for_access.assert_called_once_with(
        database=mock_new_database,
        table=Table("test_table", "public", "catalog"),
        allow_editorship=False,
    )
    assert result == mock_dataset
    _, update_kwargs = mock_dataset_dao.update.call_args
    assert update_kwargs["attributes"]["database"] is mock_new_database


def test_update_dataset_physical_repoint_requires_table_access(
    mocker: MockerFixture,
) -> None:
    """
    Repointing a physical dataset at a different table must pass the same
    ``raise_for_access(database=..., table=...)`` gate the create path
    enforces; editorship alone must not grant access to the new table.
    """
    mock_dataset_dao = mocker.patch("superset.commands.dataset.update.DatasetDAO")
    mocker.patch(
        "superset.commands.dataset.update.security_manager.raise_for_editorship",
    )
    mocker.patch("superset.commands.utils.security_manager.is_admin", return_value=True)

    mock_database = mocker.MagicMock()
    mock_database.id = 1
    mock_database.get_default_catalog.return_value = "catalog"
    mock_database.allow_multi_catalog = False

    mock_dataset = mocker.MagicMock(is_managed_externally=False)
    mock_dataset.database = mock_database
    mock_dataset.catalog = "catalog"
    mock_dataset.schema = "public"
    mock_dataset.table_name = "allowed_table"
    mock_dataset.sql = None  # physical dataset
    mock_dataset.editors = []
    mock_dataset.partition_column = None

    mock_dataset_dao.find_by_id.return_value = mock_dataset
    mock_dataset_dao.validate_update_uniqueness.return_value = True

    raise_for_access = mocker.patch(
        "superset.commands.dataset.update.security_manager.raise_for_access",
        side_effect=SupersetSecurityException(
            SupersetError(
                error_type=SupersetErrorType.DATASOURCE_SECURITY_ACCESS_ERROR,
                message="You don't have access to the table 'restricted_table'",
                level=ErrorLevel.ERROR,
            )
        ),
    )

    with pytest.raises(DatasetInvalidError) as excinfo:
        UpdateDatasetCommand(1, {"table_name": "restricted_table"}).run()

    raise_for_access.assert_called_once_with(
        database=mock_database,
        table=Table("restricted_table", "public", "catalog"),
        allow_editorship=False,
    )
    assert any(
        "You don't have access to the table" in str(exc)
        for exc in excinfo.value._exceptions
    )


def _mock_virtual_dataset_update(
    mocker: MockerFixture,
    allow_multi_catalog: bool = False,
    template_params: str | None = None,
) -> tuple[MagicMock, MagicMock, MagicMock, MagicMock]:
    """
    Mocks for updating a virtual dataset ``SELECT * FROM t`` stored in
    ``catalog.public`` on database 1. Returns the DAO, database 1, database 2
    (what ``database_id: 2`` resolves to) and the dataset.
    """
    mock_dataset_dao = mocker.patch("superset.commands.dataset.update.DatasetDAO")
    databases = []
    for database_id in (1, 2):
        database = mocker.MagicMock()
        database.id = database_id
        database.get_default_catalog.return_value = "catalog"
        database.normalize_catalog.side_effect = lambda catalog: catalog
        database.allow_multi_catalog = allow_multi_catalog
        databases.append(database)
    current_database, other_database = databases

    dataset = mocker.MagicMock(is_managed_externally=False)
    dataset.database = current_database
    dataset.catalog = "catalog"
    dataset.schema = "public"
    dataset.table_name = "report"
    dataset.sql = "SELECT * FROM t"
    dataset.template_params = template_params
    dataset.editors = []

    mock_dataset_dao.find_by_id.return_value = dataset
    mock_dataset_dao.get_database_by_id.return_value = other_database
    mock_dataset_dao.validate_update_uniqueness.return_value = True
    mock_dataset_dao.update.return_value = dataset

    mocker.patch(
        "superset.commands.dataset.update.security_manager.raise_for_editorship",
    )
    mocker.patch("superset.commands.utils.security_manager.is_admin", return_value=True)
    return mock_dataset_dao, current_database, other_database, dataset


def _deny_sql_access(**kwargs: Any) -> None:
    """``raise_for_access`` stand-in that only denies the SQL check."""
    if kwargs.get("sql"):
        raise SupersetSecurityException(
            SupersetError(
                error_type=SupersetErrorType.DATASOURCE_SECURITY_ACCESS_ERROR,
                message="You do not have access to: secret.t",
                level=ErrorLevel.ERROR,
            )
        )


def test_update_dataset_template_params_type_change_is_rechecked(
    mocker: MockerFixture,
) -> None:
    """
    A params-only edit that changes a value's JSON type (``1`` -> ``true``)
    can repoint a templated ``FROM`` -- Jinja distinguishes them -- so it must
    re-authorize the SQL, even though the parsed dicts are Python-equal.
    """
    mock_dataset_dao, *_ = _mock_virtual_dataset_update(
        mocker, template_params='{"x": 1}'
    )
    raise_for_access = mocker.patch(
        "superset.commands.dataset.update.security_manager.raise_for_access",
        side_effect=_deny_sql_access,
    )

    with pytest.raises(DatasetInvalidError):
        UpdateDatasetCommand(1, {"template_params": '{"x": true}'}).run()

    assert any(c.kwargs.get("sql") for c in raise_for_access.call_args_list)
    mock_dataset_dao.update.assert_not_called()


@pytest.mark.parametrize("legacy_params", ['[["t", "v"]]', "{bad", "   ", "null", "42"])
def test_update_dataset_metadata_edit_keeps_legacy_template_params(
    mocker: MockerFixture, legacy_params: str
) -> None:
    """
    A metadata-only edit must not be rejected just because the dataset's stored
    ``template_params`` predate object validation. The editor echoes the stored
    value back on every save, so an unchanged (even non-object) value must not
    count as a repoint and must not trigger the SQL access check.
    """
    mock_dataset_dao, *_ = _mock_virtual_dataset_update(
        mocker, template_params=legacy_params
    )
    raise_for_access = mocker.patch(
        "superset.commands.dataset.update.security_manager.raise_for_access",
        side_effect=_deny_sql_access,
    )

    UpdateDatasetCommand(
        1, {"template_params": legacy_params, "description": "notes"}
    ).run()

    raise_for_access.assert_not_called()
    mock_dataset_dao.update.assert_called_once()


def test_update_dataset_folds_default_catalog_spelling(
    mocker: MockerFixture,
) -> None:
    """
    A catalog that the connection knows as its default under another spelling
    is normalized to the stored name instead of being refused as non-default.
    """
    mock_dataset_dao, database, _, _ = _mock_virtual_dataset_update(mocker)
    database.normalize_catalog.side_effect = lambda catalog: catalog.lower()
    mocker.patch("superset.commands.dataset.update.security_manager.raise_for_access")

    UpdateDatasetCommand(1, {"catalog": "CATALOG"}).run()

    attributes = mock_dataset_dao.update.call_args.kwargs["attributes"]
    assert attributes["catalog"] == "catalog"


def test_update_dataset_auth_check_drops_reserved_params(
    mocker: MockerFixture,
) -> None:
    """
    The SQL access check renders with the submitted params minus the names the
    template processor takes as its own keyword arguments, so the authorized
    render matches execution (which never exposes them as Jinja variables). A
    param named ``database`` is an ordinary template variable there, so it is
    kept.
    """
    mock_dataset_dao, _, _, dataset = _mock_virtual_dataset_update(
        mocker, template_params='{"x": 1}'
    )
    raise_for_access = mocker.patch(
        "superset.commands.dataset.update.security_manager.raise_for_access",
    )

    UpdateDatasetCommand(
        1, {"template_params": '{"x": 2, "extra_cache_keys": [], "database": "z"}'}
    ).run()

    sql_call = next(c for c in raise_for_access.call_args_list if c.kwargs.get("sql"))
    assert sql_call.kwargs["template_params"] == {"x": 2, "database": "z"}


@pytest.mark.parametrize(
    "payload, database_id, catalog, schema",
    [
        ({"schema": "secret"}, 1, "catalog", "secret"),
        ({"catalog": "other"}, 1, "other", "public"),
        ({"database_id": 2}, 2, "catalog", "public"),
    ],
)
def test_update_virtual_dataset_location_change_rechecks_sql(
    mocker: MockerFixture,
    payload: dict[str, Any],
    database_id: int,
    catalog: str,
    schema: str,
) -> None:
    """
    Unqualified names in a virtual dataset's SQL resolve against its
    connection, catalog and schema, so moving any of them -- with the SQL text
    untouched -- re-authorizes the stored SQL against the new location, and
    a denial stops the update.
    """
    mock_dataset_dao, *databases, _ = _mock_virtual_dataset_update(
        mocker, allow_multi_catalog=True
    )
    raise_for_access = mocker.patch(
        "superset.commands.dataset.update.security_manager.raise_for_access",
        side_effect=_deny_sql_access,
    )

    with pytest.raises(DatasetInvalidError):
        UpdateDatasetCommand(1, payload).run()

    sql_calls = [c for c in raise_for_access.call_args_list if c.kwargs.get("sql")]
    assert len(sql_calls) == 1
    assert sql_calls[0].kwargs == {
        "database": databases[database_id - 1],
        "sql": "SELECT * FROM t",
        "catalog": catalog,
        "schema": schema,
        "template_params": {},
        "allow_editorship": False,
    }
    mock_dataset_dao.update.assert_not_called()


def _mock_postgres_virtual_dataset_update(
    mocker: MockerFixture, allow_multi_catalog: bool = False
) -> tuple[MagicMock, MagicMock, MagicMock]:
    """
    ``_mock_virtual_dataset_update`` on a Postgres connection, so the SQL
    parses for schema derivation, with data access allowed. Returns the DAO,
    the dataset and the ``raise_for_access`` mock.
    """
    mock_dataset_dao, database, _, dataset = _mock_virtual_dataset_update(
        mocker, allow_multi_catalog=allow_multi_catalog
    )
    database.backend = "postgresql"
    database.db_engine_spec.engine = "postgresql"
    raise_for_access = mocker.patch(
        "superset.commands.dataset.update.security_manager.raise_for_access",
    )
    return mock_dataset_dao, dataset, raise_for_access


def _updated_attributes(mock_dataset_dao: MagicMock) -> dict[str, Any]:
    return mock_dataset_dao.update.call_args.kwargs["attributes"]


def test_update_virtual_dataset_schema_derived_from_edited_sql(
    mocker: MockerFixture,
) -> None:
    """
    Editing the SQL to read a single explicit schema rebinds the dataset to
    it, as create does, and the SQL is authorized against that schema.
    """
    mock_dataset_dao, _, raise_for_access = _mock_postgres_virtual_dataset_update(
        mocker
    )

    UpdateDatasetCommand(1, {"sql": "SELECT * FROM sales.orders"}).run()

    assert _updated_attributes(mock_dataset_dao)["schema"] == "sales"
    assert raise_for_access.call_args.kwargs["schema"] == "sales"


@pytest.mark.parametrize(
    ("payload", "allow_multi_catalog"),
    [({"database_id": 2}, False), ({"catalog": "warehouse"}, True)],
)
def test_update_virtual_dataset_repoint_rederives_stale_schema(
    mocker: MockerFixture, payload: dict[str, Any], allow_multi_catalog: bool
) -> None:
    """
    Repointing a legacy virtual dataset whose stored schema doesn't match its
    SQL, to another connection or catalog, rebinds it to the SQL's schema and
    authorizes the SQL there rather than against the stale one.
    """
    mock_dataset_dao, dataset, raise_for_access = _mock_postgres_virtual_dataset_update(
        mocker, allow_multi_catalog=allow_multi_catalog
    )
    other_database = mock_dataset_dao.get_database_by_id.return_value
    other_database.backend = "postgresql"
    other_database.db_engine_spec.engine = "postgresql"
    dataset.sql = "SELECT * FROM sales.orders"
    dataset.schema = "public"

    UpdateDatasetCommand(1, payload).run()

    assert _updated_attributes(mock_dataset_dao)["schema"] == "sales"
    sql_checks = [
        call.kwargs
        for call in raise_for_access.call_args_list
        if call.kwargs.get("sql")
    ]
    assert sql_checks
    assert all(check["schema"] == "sales" for check in sql_checks)


def test_update_virtual_dataset_derived_schema_beats_conflicting_submitted_schema(
    mocker: MockerFixture,
) -> None:
    """A submitted schema that contradicts the SQL gives way to the SQL's."""
    mock_dataset_dao, _, raise_for_access = _mock_postgres_virtual_dataset_update(
        mocker
    )

    UpdateDatasetCommand(
        1, {"sql": "SELECT * FROM sales.orders", "schema": "analytics"}
    ).run()

    assert _updated_attributes(mock_dataset_dao)["schema"] == "sales"
    assert raise_for_access.call_args.kwargs["schema"] == "sales"


def test_update_virtual_dataset_schema_only_change_is_reconciled_with_sql(
    mocker: MockerFixture,
) -> None:
    """
    A schema-only edit on a dataset whose stored SQL names its schema is
    reconciled against that SQL too, so it can't unbind the two.
    """
    mock_dataset_dao, dataset, _ = _mock_postgres_virtual_dataset_update(mocker)
    dataset.sql = "SELECT * FROM sales.orders"
    dataset.schema = "sales"

    UpdateDatasetCommand(1, {"schema": "analytics"}).run()

    assert _updated_attributes(mock_dataset_dao)["schema"] == "sales"


@pytest.mark.parametrize(
    ("payload", "schema"),
    [
        ({"sql": "SELECT * FROM orders", "schema": "analytics"}, "analytics"),
        ({"sql": "SELECT * FROM orders"}, None),
        ({"sql": "SELECT * FROM sales.orders JOIN hr.people ON true"}, None),
    ],
)
def test_update_virtual_dataset_keeps_schema_when_sql_names_none(
    mocker: MockerFixture, payload: dict[str, Any], schema: str | None
) -> None:
    """
    SQL with no single explicit schema keeps the submitted schema, or the
    stored one when none is submitted.
    """
    mock_dataset_dao, _, raise_for_access = _mock_postgres_virtual_dataset_update(
        mocker
    )

    UpdateDatasetCommand(1, payload).run()

    assert _updated_attributes(mock_dataset_dao).get("schema") == schema
    assert raise_for_access.call_args.kwargs["schema"] == (schema or "public")


def test_update_virtual_dataset_keeps_schema_when_derived_one_is_too_long(
    mocker: MockerFixture,
) -> None:
    """
    A derived schema longer than the column holds isn't written in: the
    stored location stands and the SQL is still authorized.
    """
    mock_dataset_dao, _, raise_for_access = _mock_postgres_virtual_dataset_update(
        mocker
    )

    long_schema = "a" * 256
    sql = "SELECT * FROM " + long_schema + ".orders"  # noqa: S608

    UpdateDatasetCommand(1, {"sql": sql}).run()

    assert "schema" not in _updated_attributes(mock_dataset_dao)
    assert raise_for_access.call_args.kwargs["schema"] == "public"


def test_update_virtual_dataset_keeps_catalog_the_put_api_cannot_echo(
    mocker: MockerFixture,
) -> None:
    """
    A derived catalog that fits the column but not the PUT API's limit isn't
    written in, so the editor's next save, which echoes the stored location
    back, still passes ``DatasetPutSchema``.
    """
    mock_dataset_dao, dataset, _ = _mock_postgres_virtual_dataset_update(
        mocker, allow_multi_catalog=True
    )

    long_catalog = "a" * 251
    sql = "SELECT * FROM " + long_catalog + ".sales.orders"  # noqa: S608

    UpdateDatasetCommand(1, {"sql": sql}).run()

    attributes = _updated_attributes(mock_dataset_dao)
    assert attributes.get("catalog", dataset.catalog) == "catalog"
    echoed = {
        "catalog": attributes.get("catalog", dataset.catalog),
        "schema": attributes.get("schema", dataset.schema),
        "description": "edited",
    }
    assert DatasetPutSchema().load(echoed)["catalog"] == "catalog"


@pytest.mark.parametrize(
    "payload",
    [
        {"sql": "SELECT * FROM SALES.ORDERS"},
        {"sql": "SELECT * FROM SALES.ORDERS", "schema": "sales"},
    ],
)
def test_update_virtual_dataset_keeps_schema_differing_from_derived_only_by_case(
    mocker: MockerFixture, payload: dict[str, Any]
) -> None:
    """
    A derived schema that matches the stored or submitted one except for case
    keeps that spelling, so an edit doesn't rebind the dataset (and its
    ``schema_perm``) to an upper-case copy of the same schema.
    """
    mock_dataset_dao, dataset, raise_for_access = _mock_postgres_virtual_dataset_update(
        mocker
    )
    dataset.sql = "SELECT * FROM sales.orders"
    dataset.schema = "sales"

    UpdateDatasetCommand(1, payload).run()

    assert _updated_attributes(mock_dataset_dao)["schema"] == "sales"
    assert raise_for_access.call_args.kwargs["schema"] == "sales"


def test_update_virtual_dataset_keeps_catalog_differing_from_derived_only_by_case(
    mocker: MockerFixture,
) -> None:
    """The catalog gets the same case-only guard as the schema."""
    mock_dataset_dao, _, raise_for_access = _mock_postgres_virtual_dataset_update(
        mocker, allow_multi_catalog=True
    )

    UpdateDatasetCommand(1, {"sql": "SELECT * FROM CATALOG.PUBLIC.ORDERS"}).run()

    attributes = _updated_attributes(mock_dataset_dao)
    assert attributes["catalog"] == "catalog"
    assert attributes["schema"] == "public"
    assert raise_for_access.call_args.kwargs["schema"] == "public"


@pytest.mark.parametrize("submitted", ["other", None, ""])
def test_update_virtual_dataset_case_guard_falls_back_to_stored_schema(
    mocker: MockerFixture, submitted: str | None
) -> None:
    """
    A submitted schema the SQL overrides doesn't stop the case guard from
    keeping the stored spelling, so an API client sending another value (or
    none) doesn't rebind the dataset to an upper-case copy of its schema.
    """
    mock_dataset_dao, dataset, raise_for_access = _mock_postgres_virtual_dataset_update(
        mocker
    )
    dataset.sql = "SELECT * FROM sales.orders"
    dataset.schema = "sales"

    UpdateDatasetCommand(
        1, {"sql": "SELECT * FROM SALES.ORDERS", "schema": submitted}
    ).run()

    assert _updated_attributes(mock_dataset_dao)["schema"] == "sales"
    assert raise_for_access.call_args.kwargs["schema"] == "sales"


def test_update_virtual_dataset_case_guard_prefers_default_catalog(
    mocker: MockerFixture,
) -> None:
    """
    On a single-catalog connection, a derived catalog that is the default one
    in another case is matched to the default before the stored spelling, so
    the SQL's schema is still derived rather than kept as a non-default
    catalog's.
    """
    mock_dataset_dao, dataset, raise_for_access = _mock_postgres_virtual_dataset_update(
        mocker
    )
    dataset.catalog = "CATALOG"

    UpdateDatasetCommand(1, {"sql": "SELECT * FROM catalog.sales.orders"}).run()

    assert _updated_attributes(mock_dataset_dao)["schema"] == "sales"
    assert raise_for_access.call_args.kwargs["schema"] == "sales"


def test_update_virtual_dataset_metadata_edit_does_not_derive_schema(
    mocker: MockerFixture,
) -> None:
    """An edit that leaves the SQL and schema alone doesn't rebind the dataset."""
    mock_dataset_dao, dataset, raise_for_access = _mock_postgres_virtual_dataset_update(
        mocker
    )
    dataset.sql = "SELECT * FROM sales.orders"

    UpdateDatasetCommand(1, {"description": "notes"}).run()

    assert "schema" not in _updated_attributes(mock_dataset_dao)
    raise_for_access.assert_not_called()


def test_update_physical_dataset_schema_is_not_derived(
    mocker: MockerFixture,
) -> None:
    """A physical dataset's schema is taken as submitted."""
    mock_dataset_dao, dataset, _ = _mock_postgres_virtual_dataset_update(mocker)
    dataset.sql = None

    UpdateDatasetCommand(1, {"schema": "analytics"}).run()

    assert _updated_attributes(mock_dataset_dao)["schema"] == "analytics"


@pytest.mark.parametrize(
    ("allow_multi_catalog", "catalog", "schema"),
    [(True, "warehouse", "sales"), (False, "catalog", "public")],
)
def test_update_virtual_dataset_derived_catalog(
    mocker: MockerFixture,
    allow_multi_catalog: bool,
    catalog: str,
    schema: str,
) -> None:
    """
    A three-part reference rebinds the catalog as well, unless the connection
    is single-catalog: then the location is kept as it was.
    """
    mock_dataset_dao, _, raise_for_access = _mock_postgres_virtual_dataset_update(
        mocker, allow_multi_catalog=allow_multi_catalog
    )

    UpdateDatasetCommand(1, {"sql": "SELECT * FROM warehouse.sales.orders"}).run()

    assert raise_for_access.call_args.kwargs["catalog"] == catalog
    assert raise_for_access.call_args.kwargs["schema"] == schema
    mock_dataset_dao.update.assert_called_once()


def test_update_virtual_dataset_params_only_change_rederives_schema(
    mocker: MockerFixture,
) -> None:
    """
    A params-only edit that repoints a templated table reference rebinds the
    dataset to the schema the SQL renders to.
    """
    mock_dataset_dao, dataset, raise_for_access = _mock_postgres_virtual_dataset_update(
        mocker
    )
    dataset.sql = "SELECT * FROM {{ src }}.orders"
    dataset.schema = "sales"
    dataset.template_params = '{"src": "sales"}'

    UpdateDatasetCommand(1, {"template_params": '{"src": "hr"}'}).run()

    assert _updated_attributes(mock_dataset_dao)["schema"] == "hr"
    assert raise_for_access.call_args.kwargs["schema"] == "hr"


@pytest.mark.parametrize("allow_multi_catalog", [True, False])
@pytest.mark.parametrize(
    "sql",
    ["SELECT * FROM catalog.public.orders", "SELECT * FROM CATALOG.PUBLIC.ORDERS"],
)
def test_update_virtual_dataset_default_catalog_is_not_a_move_for_legacy_row(
    mocker: MockerFixture, allow_multi_catalog: bool, sql: str
) -> None:
    """
    SQL naming the default catalog on a row stored without one stays where it
    was: the derived catalog isn't written in, so it doesn't read as a move.
    """
    mock_dataset_dao, dataset, _ = _mock_postgres_virtual_dataset_update(
        mocker, allow_multi_catalog=allow_multi_catalog
    )
    dataset.catalog = None

    command = UpdateDatasetCommand(1, {"sql": sql})
    moves_location = mocker.spy(command, "_moves_location")
    command.run()

    assert moves_location.spy_return is False
    if allow_multi_catalog:
        assert "catalog" not in _updated_attributes(mock_dataset_dao)


def test_update_dataset_reserialized_template_params_is_not_a_change(
    mocker: MockerFixture,
) -> None:
    """
    Params are compared as execution reads them, so resubmitting the same
    values serialized differently doesn't re-check an editor's save.
    """
    mock_dataset_dao, *_ = _mock_virtual_dataset_update(
        mocker, template_params='{"t": "public.ok"}'
    )
    raise_for_access = mocker.patch(
        "superset.commands.dataset.update.security_manager.raise_for_access",
        side_effect=_deny_sql_access,
    )

    UpdateDatasetCommand(1, {"template_params": '{ "t":"public.ok" }'}).run()

    raise_for_access.assert_not_called()
    mock_dataset_dao.update.assert_called_once()


def test_update_dataset_different_unreadable_params_are_a_change(
    mocker: MockerFixture,
) -> None:
    """
    Two unreadable values can't be compared as execution reads them, so
    replacing one with another counts as a change and fails closed, rather
    than slipping through as "both unreadable, so equal".
    """
    mock_dataset_dao, *_ = _mock_virtual_dataset_update(
        mocker, template_params='[["t", "public.ok"]]'
    )
    raise_for_access = mocker.patch(
        "superset.commands.dataset.update.security_manager.raise_for_access",
    )

    with pytest.raises(DatasetInvalidError) as excinfo:
        UpdateDatasetCommand(1, {"template_params": '[["t", "secret.t"]]'}).run()

    assert any(
        isinstance(exc, TemplateParamsInvalidValidationError)
        for exc in excinfo.value._exceptions
    )
    raise_for_access.assert_not_called()
    mock_dataset_dao.update.assert_not_called()


def test_update_dataset_sql_change_renders_with_stored_params(
    mocker: MockerFixture,
) -> None:
    """
    SQL submitted without ``template_params`` runs with the stored params, so
    it is authorized as rendered with them.
    """
    _mock_virtual_dataset_update(mocker, template_params='{"t": "public.ok"}')
    raise_for_access = mocker.patch(
        "superset.commands.dataset.update.security_manager.raise_for_access",
    )

    UpdateDatasetCommand(1, {"sql": "SELECT * FROM {{ t }}"}).run()

    assert raise_for_access.call_args.kwargs["template_params"] == {"t": "public.ok"}


def test_update_dataset_render_error_is_a_validation_error(
    mocker: MockerFixture,
) -> None:
    """
    SQL that can't be rendered with its params can't be authorized: the
    update fails validation on ``sql`` instead of surfacing a 500.
    """
    mock_dataset_dao, *_ = _mock_virtual_dataset_update(mocker)
    mocker.patch(
        "superset.commands.dataset.update.security_manager.raise_for_access",
        side_effect=TypeError('can only concatenate str (not "int") to str'),
    )

    with pytest.raises(DatasetInvalidError) as excinfo:
        UpdateDatasetCommand(1, {"template_params": '{"p": "a"}'}).run()

    assert any(
        isinstance(exc, DatasetSqlRenderValidationError)
        for exc in excinfo.value._exceptions
    )
    mock_dataset_dao.update.assert_not_called()


@pytest.mark.parametrize(
    "payload",
    [
        {"table_name": "renamed"},
        {"description": "notes"},
        {"schema": "public", "sql": "SELECT * FROM t"},
    ],
)
def test_update_virtual_dataset_metadata_change_skips_access_check(
    mocker: MockerFixture, payload: dict[str, Any]
) -> None:
    """
    A virtual dataset's ``table_name`` is only a label, and resubmitting the
    stored SQL/schema changes nothing it reads, so these edits stay open to an
    editor without access to the underlying tables.
    """
    mock_dataset_dao, *_ = _mock_virtual_dataset_update(mocker)
    raise_for_access = mocker.patch(
        "superset.commands.dataset.update.security_manager.raise_for_access",
        side_effect=_deny_sql_access,
    )

    UpdateDatasetCommand(1, payload).run()

    raise_for_access.assert_not_called()
    mock_dataset_dao.update.assert_called_once()


@pytest.mark.parametrize("sql", [None, "SELECT * FROM t"])
@pytest.mark.parametrize(("stored", "sent"), [("", None), (None, "")])
def test_update_dataset_empty_schema_round_trip_is_not_a_move(
    mocker: MockerFixture, sql: str | None, stored: str | None, sent: str | None
) -> None:
    """
    ``""`` and ``None`` both mean "no schema", and the editor can send either
    back for the other (``BaseDatasource.data`` emits ``""`` as ``None``).
    That is not a move, so a metadata save by an editor without data access
    isn't re-checked -- physical or virtual.
    """
    mock_dataset_dao, _, _, dataset = _mock_virtual_dataset_update(mocker)
    dataset.sql = sql
    dataset.schema = stored
    raise_for_access = mocker.patch(
        "superset.commands.dataset.update.security_manager.raise_for_access",
        side_effect=_deny_sql_access,
    )

    UpdateDatasetCommand(1, {"schema": sent, "description": "notes"}).run()

    raise_for_access.assert_not_called()
    mock_dataset_dao.update.assert_called_once()


@pytest.mark.parametrize(
    "template_params",
    ["{bad", '"t"', '["t"]', '[["t", "secret.t"]]'],
)
def test_update_dataset_unreadable_template_params_rejected(
    mocker: MockerFixture, template_params: str
) -> None:
    """
    Params that aren't a JSON object can't be read the way execution reads
    them (a list of pairs would still reach the Jinja context through
    ``dict.update``), so they fail validation instead of surfacing as a 500
    or being authorized against a guess.
    """
    mock_dataset_dao, *_ = _mock_virtual_dataset_update(mocker)
    raise_for_access = mocker.patch(
        "superset.commands.dataset.update.security_manager.raise_for_access",
    )

    with pytest.raises(DatasetInvalidError) as excinfo:
        UpdateDatasetCommand(1, {"template_params": template_params}).run()

    assert any(
        isinstance(exc, TemplateParamsInvalidValidationError)
        for exc in excinfo.value._exceptions
    )
    raise_for_access.assert_not_called()
    mock_dataset_dao.update.assert_not_called()


def test_update_dataset_sql_change_rejects_unreadable_stored_params(
    mocker: MockerFixture,
) -> None:
    """
    SQL submitted without ``template_params`` renders against the stored
    params, so params stored while the dataset was physical (and never
    parsed) can't let a templated ``FROM`` skip authorization.
    """
    mock_dataset_dao, _, _, dataset = _mock_virtual_dataset_update(
        mocker, template_params='[["t", "secret.t"]]'
    )
    dataset.sql = None  # physical: its params were never parsed
    raise_for_access = mocker.patch(
        "superset.commands.dataset.update.security_manager.raise_for_access",
    )

    with pytest.raises(DatasetInvalidError) as excinfo:
        UpdateDatasetCommand(
            1, {"sql": "SELECT * FROM {{ t | default('public.ok') }}"}
        ).run()

    assert any(
        isinstance(exc, TemplateParamsInvalidValidationError)
        for exc in excinfo.value._exceptions
    )
    assert not any(c.kwargs.get("sql") for c in raise_for_access.call_args_list)
    mock_dataset_dao.update.assert_not_called()


def test_update_physical_dataset_template_params_not_parsed(
    mocker: MockerFixture,
) -> None:
    """
    A physical dataset's params don't decide which table it reads, so they
    are stored as before without being parsed or access-checked.
    """
    mock_dataset_dao, _, _, dataset = _mock_virtual_dataset_update(mocker)
    dataset.sql = None
    raise_for_access = mocker.patch(
        "superset.commands.dataset.update.security_manager.raise_for_access",
    )

    UpdateDatasetCommand(1, {"template_params": "{bad"}).run()

    raise_for_access.assert_not_called()
    mock_dataset_dao.update.assert_called_once()


@pytest.mark.parametrize(
    ("payload, exception, error_msg"),
    [
        (
            {"database_id": 2},
            DatabaseNotFoundValidationError,
            "Database does not exist",
        ),
        (
            {"catalog": "test"},
            MultiCatalogDisabledValidationError,
            "Only the default catalog is supported for this connection",
        ),
        (
            {"table_name": "table", "schema": "schema"},
            DatasetExistsValidationError,
            "Dataset catalog.schema.table already exists",
        ),
        (
            {"editors": [999]},
            SubjectsNotFoundValidationError,
            "Subjects are invalid",
        ),
    ],
)
def test_update_dataset_validation_errors(
    payload: dict[str, Any],
    exception: Exception,
    error_msg: str,
    mocker: MockerFixture,
) -> None:
    """
    Test validation errors for the `UpdateDatasetCommand`.
    """
    mock_dataset_dao = mocker.patch("superset.commands.dataset.update.DatasetDAO")
    mocker.patch(
        "superset.commands.dataset.update.security_manager.raise_for_editorship",
    )
    mocker.patch("superset.commands.utils.security_manager.is_admin", return_value=True)
    mocker.patch(
        "superset.commands.utils.security_manager.get_user_by_id", return_value=None
    )
    mocker.patch("superset.commands.utils.get_subject", return_value=None)
    mock_database = mocker.MagicMock()
    mock_database.id = 1
    mock_database.get_default_catalog.return_value = "catalog"
    mock_database.allow_multi_catalog = False
    mock_dataset = mocker.MagicMock(is_managed_externally=False)
    mock_dataset.database = mock_database
    mock_dataset.catalog = "catalog"
    mock_dataset_dao.find_by_id.return_value = mock_dataset

    if exception == DatabaseNotFoundValidationError:
        mock_dataset_dao.get_database_by_id.return_value = None
    else:
        mock_dataset_dao.get_database_by_id.return_value = mock_database

    if exception == DatasetExistsValidationError:
        mock_dataset_dao.validate_update_uniqueness.return_value = False
        # No hidden twin: a bare MagicMock attribute is truthy and would
        # divert into the soft-deleted-twin guidance branch.
        mock_dataset_dao.find_soft_deleted_logical_duplicate.return_value = None
    else:
        mock_dataset_dao.validate_update_uniqueness.return_value = True

    with pytest.raises(DatasetInvalidError) as excinfo:
        UpdateDatasetCommand(1, payload).run()
    assert any(error_msg in str(exc) for exc in excinfo.value._exceptions)


def test_update_dataset_soft_deleted_twin_gets_guidance(
    mocker: MockerFixture,
) -> None:
    """The update path mirrors create's hidden-twin 422.

    When the uniqueness blocker is a SOFT-DELETED dataset (invisible in the
    caller's list), the targeted error names the twin's uuid and the restore
    endpoint instead of the opaque "already exists".
    """
    from superset.commands.dataset.exceptions import (
        DatasetSoftDeletedTwinExistsError,
    )

    mock_dataset_dao: MagicMock = mocker.patch(
        "superset.commands.dataset.update.DatasetDAO"
    )
    mocker.patch(
        "superset.commands.dataset.update.security_manager.raise_for_editorship",
    )
    mocker.patch("superset.commands.utils.security_manager.is_admin", return_value=True)
    mock_database: MagicMock = mocker.MagicMock()
    mock_database.id = 1
    mock_database.get_default_catalog.return_value = "catalog"
    mock_database.allow_multi_catalog = False
    mock_dataset: MagicMock = mocker.MagicMock(is_managed_externally=False)
    mock_dataset.database = mock_database
    mock_dataset.catalog = "catalog"
    mock_dataset_dao.find_by_id.return_value = mock_dataset
    mock_dataset_dao.get_database_by_id.return_value = mock_database
    mock_dataset_dao.validate_update_uniqueness.return_value = False
    twin: MagicMock = mocker.MagicMock()
    twin.uuid = "twin-uuid-123"
    mock_dataset_dao.find_soft_deleted_logical_duplicate.return_value = twin

    with pytest.raises(DatasetSoftDeletedTwinExistsError) as excinfo:
        UpdateDatasetCommand(1, {"table_name": "table", "schema": "schema"}).run()

    assert "twin-uuid-123" in str(excinfo.value)
    assert "/restore" in str(excinfo.value)


@pytest.mark.parametrize(
    ("payload", "field"),
    [
        (
            {
                "columns": [
                    {
                        "column_name": "evil_col",
                        "expression": "1; DROP TABLE users",
                    }
                ]
            },
            "columns.0.expression",
        ),
        (
            {
                "metrics": [
                    {
                        "metric_name": "evil_metric",
                        "expression": "1 UNION SELECT password FROM ab_user",
                    }
                ]
            },
            "metrics.0.expression",
        ),
    ],
)
def test_update_dataset_rejects_malicious_expression(
    payload: dict[str, Any],
    field: str,
    mocker: MockerFixture,
) -> None:
    """
    Stored column and metric ``expression`` strings are routed through the
    same validator as adhoc SQL fields, and command-level validation
    surfaces the parser's verdict as a field-level ``ValidationError``.
    """
    mock_dataset_dao = mocker.patch("superset.commands.dataset.update.DatasetDAO")
    mocker.patch(
        "superset.commands.dataset.update.security_manager.raise_for_editorship",
    )
    mocker.patch("superset.commands.utils.security_manager.is_admin", return_value=True)
    mocker.patch(
        "superset.commands.utils.security_manager.get_user_by_id", return_value=None
    )
    mock_database = mocker.MagicMock()
    mock_database.id = 1
    mock_database.backend = "sqlite"
    mock_database.allow_multi_catalog = False
    mock_database.get_default_catalog.return_value = "catalog"
    mock_dataset = mocker.MagicMock(is_managed_externally=False)
    mock_dataset.database = mock_database
    mock_dataset.catalog = "catalog"
    mock_dataset.schema = None
    mock_dataset.partition_column = None  # No partition filter mapping
    mock_dataset_dao.find_by_id.return_value = mock_dataset
    mock_dataset_dao.get_database_by_id.return_value = mock_database
    mock_dataset_dao.validate_update_uniqueness.return_value = True
    mock_dataset_dao.validate_columns_exist.return_value = True
    mock_dataset_dao.validate_metrics_exist.return_value = True

    with pytest.raises(DatasetInvalidError) as excinfo:
        UpdateDatasetCommand(1, payload).run()
    expression_errors = [
        exc
        for exc in excinfo.value._exceptions
        if isinstance(exc, ValidationError) and field in (exc.field_name or "")
    ]
    assert expression_errors, (
        f"Expected a field-level ValidationError on '{field}'. Got: "
        f"{[(type(e).__name__, getattr(e, 'field_name', None), str(e)) for e in excinfo.value._exceptions]}"  # noqa: E501
    )
    # `messages` must stay a list even though the underlying message is a
    # `LazyString`, which marshmallow does not treat as `str`/`bytes` and so
    # would otherwise store bare instead of wrapping it.
    assert isinstance(expression_errors[0].messages, list)


def test_update_dataset_accepts_benign_expression(mocker: MockerFixture) -> None:
    """
    A well-formed stored expression (e.g. CASE) passes the validator: the
    command's ``validate()`` collects no expression-level errors. We
    invoke ``validate()`` directly to isolate the validator from the
    rest of the run-path (commit, audit, etc.).
    """
    mock_dataset_dao = mocker.patch("superset.commands.dataset.update.DatasetDAO")
    mocker.patch(
        "superset.commands.dataset.update.security_manager.raise_for_editorship",
    )
    mocker.patch("superset.commands.utils.security_manager.is_admin", return_value=True)
    mocker.patch(
        "superset.commands.utils.security_manager.get_user_by_id", return_value=None
    )
    mock_database = mocker.MagicMock()
    mock_database.id = 1
    mock_database.backend = "sqlite"
    mock_database.allow_multi_catalog = False
    mock_database.get_default_catalog.return_value = "catalog"
    mock_dataset = mocker.MagicMock(is_managed_externally=False)
    mock_dataset.database = mock_database
    mock_dataset.catalog = "catalog"
    mock_dataset.schema = None
    mock_dataset.partition_column = None  # No partition filter mapping
    mock_dataset_dao.find_by_id.return_value = mock_dataset
    mock_dataset_dao.get_database_by_id.return_value = mock_database
    mock_dataset_dao.validate_update_uniqueness.return_value = True
    mock_dataset_dao.validate_columns_exist.return_value = True

    payload = {
        "columns": [
            {
                "column_name": "case_col",
                "expression": "CASE WHEN amount > 0 THEN 'a' ELSE 'b' END",
            }
        ]
    }
    UpdateDatasetCommand(1, payload).validate()


def test_update_dataset_accepts_jinja_expression(mocker: MockerFixture) -> None:
    """
    Stored column/metric expressions can use Jinja templating (e.g.
    ``{{ current_username() }}``). At save time there is no template
    context, so the parser-based gate is bypassed; the same validator
    re-runs on the rendered SQL at query time.
    """
    mock_dataset_dao = mocker.patch("superset.commands.dataset.update.DatasetDAO")
    mocker.patch(
        "superset.commands.dataset.update.security_manager.raise_for_editorship",
    )
    mocker.patch("superset.commands.utils.security_manager.is_admin", return_value=True)
    mocker.patch(
        "superset.commands.utils.security_manager.get_user_by_id", return_value=None
    )
    mock_database = mocker.MagicMock()
    mock_database.id = 1
    mock_database.backend = "sqlite"
    mock_database.allow_multi_catalog = False
    mock_database.get_default_catalog.return_value = "catalog"
    mock_dataset = mocker.MagicMock(is_managed_externally=False)
    mock_dataset.database = mock_database
    mock_dataset.catalog = "catalog"
    mock_dataset.schema = None
    mock_dataset.partition_column = None  # No partition filter mapping
    mock_dataset_dao.find_by_id.return_value = mock_dataset
    mock_dataset_dao.get_database_by_id.return_value = mock_database
    mock_dataset_dao.validate_update_uniqueness.return_value = True
    mock_dataset_dao.validate_columns_exist.return_value = True

    payload = {
        "columns": [
            {
                "column_name": "user_match",
                "expression": (
                    "case when '{{ current_username() }}' = 'abc' "
                    "then 'yes' else 'no' end"
                ),
            }
        ]
    }
    UpdateDatasetCommand(1, payload).validate()


def mock_update_dependencies(mocker: MockerFixture) -> Any:
    mock_dataset_dao = mocker.patch("superset.commands.dataset.update.DatasetDAO")
    mocker.patch(
        "superset.commands.dataset.update.security_manager.raise_for_editorship",
    )
    mocker.patch("superset.commands.utils.security_manager.is_admin", return_value=True)
    mock_database = mocker.MagicMock()
    mock_database.id = 1
    mock_database.get_default_catalog.return_value = "catalog"
    mock_database.allow_multi_catalog = False
    mock_dataset = mocker.MagicMock(is_managed_externally=False)
    mock_dataset.database = mock_database
    mock_dataset.catalog = "catalog"
    mock_dataset_dao.find_by_id.return_value = mock_dataset
    mock_dataset_dao.validate_update_uniqueness.return_value = True
    mock_dataset_dao.update.return_value = mock_dataset
    return mock_dataset_dao


BAD_EXTRA_FIELDS = [
    (
        json.dumps({"time_range_limits": policy(max_span=(0, "P1D"))}),
        "max_span.quantity",
    ),
    (
        json.dumps({"time_range_limits": policy(max_span=("90", "P1D"))}),
        "max_span.quantity",
    ),
    (
        json.dumps({"time_range_limits": {**policy(), "max_range_day": 90}}),
        "max_range_day",
    ),
    (
        json.dumps(
            {
                "time_range_limits": {
                    **policy(),
                    "max_look_back": {"quantity": 13},
                }
            }
        ),
        "max_look_back.time_grain",
    ),
    (
        json.dumps({"time_range_limits": policy(max_look_forward=(1, "tomorrow"))}),
        "max_look_forward.time_grain",
    ),
    (
        json.dumps({"time_range_limits": {**policy(), "schema_version": 2}}),
        "schema_version",
    ),
    ('{"time_range_limits": {"max_range": "90 days"}}', "max_look_back"),
    ('{"time_range_limits": {}}', "max_look_back"),
    ('{"time_range_limits": []}', None),
    ('{"certification": {}, "time_range_limits": "90"}', None),
    ('{"time_range_limits": {"typo": 1}', None),
    ('{"time_range_limits": ', None),
]


@pytest.mark.parametrize(("extra", "field"), BAD_EXTRA_FIELDS)
@with_feature_flags(TIME_RANGE_LIMITS=True)
def test_update_dataset_rejects_bad_time_range_limits(
    extra: str, field: str | None, mocker: MockerFixture
) -> None:
    """
    Test a bad `time_range_limits` policy in `extra` is a validation error keyed
    by the bad field.
    """
    mock_dataset_dao = mock_update_dependencies(mocker)

    with pytest.raises(DatasetInvalidError) as excinfo:
        UpdateDatasetCommand(1, {"extra": extra}).run()

    key = "extra.time_range_limits" + (f".{field}" if field else "")
    assert list(excinfo.value.normalized_messages()) == [key]
    mock_dataset_dao.update.assert_not_called()


@pytest.mark.parametrize("extra", [extra for extra, _field in BAD_EXTRA_FIELDS])
def test_update_dataset_stores_a_bad_policy_with_the_flag_off(
    extra: str, mocker: MockerFixture
) -> None:
    mock_dataset_dao = mock_update_dependencies(mocker)

    UpdateDatasetCommand(1, {"extra": extra}).run()

    assert mock_dataset_dao.update.call_args.kwargs["attributes"]["extra"] == extra


@pytest.mark.parametrize(
    "extra",
    [
        json.dumps({"time_range_limits": policy((90, "P1D"), (13, "P1M"), (0, "P1D"))}),
        '{"time_range_limits": null}',
        json.dumps({"time_range_limits": policy()}),
        '{"certification": {"certified_by": "me"}}',
        "{}",
        "",
        None,
        "not json",
        "[1, 2]",
        '{"other": {"typo": 1}',
    ],
)
def test_update_dataset_keeps_accepting_other_extra(
    extra: str | None, mocker: MockerFixture
) -> None:
    """
    Test a valid policy is saved unchanged, and `extra` without the key, or that is
    not JSON, behaves as before.
    """
    mock_dataset_dao = mock_update_dependencies(mocker)

    UpdateDatasetCommand(1, {"extra": extra}).run()

    assert mock_dataset_dao.update.call_args.kwargs["attributes"]["extra"] == extra


def test_update_dataset_without_extra_is_unchanged(mocker: MockerFixture) -> None:
    mock_dataset_dao = mock_update_dependencies(mocker)

    UpdateDatasetCommand(1, {"description": "new"}).run()

    assert "extra" not in mock_dataset_dao.update.call_args.kwargs["attributes"]


@with_feature_flags(DATASET_FOLDERS=True)
def test_validate_folders(mocker: MockerFixture) -> None:
    """
    Test the folder validation.
    """
    from uuid import UUID

    metric_uuid = UUID("11111111-1111-1111-1111-111111111111")
    column_uuid1 = UUID("22222222-2222-2222-2222-222222222222")
    column_uuid2 = UUID("33333333-3333-3333-3333-333333333333")
    folder_uuid = UUID("44444444-4444-4444-4444-444444444444")

    metrics = [mocker.MagicMock(metric_name="metric1", uuid=metric_uuid)]
    columns = [
        mocker.MagicMock(column_name="column1", uuid=column_uuid1),
        mocker.MagicMock(column_name="column2", uuid=column_uuid2),
    ]

    # Create valid UUIDs set from metrics and columns
    valid_uuids = {metric.uuid for metric in metrics} | {
        column.uuid for column in columns
    }
    validate_folders(folders=[], valid_uuids=valid_uuids)

    folders = cast(
        list[FolderSchema],
        [
            {
                "uuid": str(folder_uuid),
                "type": "folder",
                "name": "My folder",
                "children": [
                    {
                        "uuid": str(metric_uuid),
                        "type": "metric",
                        "name": "metric1",
                    },
                    {
                        "uuid": str(column_uuid1),
                        "type": "column",
                        "name": "column1",
                    },
                    {
                        "uuid": str(column_uuid2),
                        "type": "column",
                        "name": "column2",
                    },
                ],
            },
        ],
    )
    validate_folders(folders=folders, valid_uuids=valid_uuids)


@with_feature_flags(DATASET_FOLDERS=True)
def test_validate_folders_cycle(mocker: MockerFixture) -> None:
    """
    Test that we can detect cycles in the folder structure.
    """
    from uuid import UUID

    folder_uuid1 = UUID("11111111-1111-1111-1111-111111111111")
    folder_uuid2 = UUID("22222222-2222-2222-2222-222222222222")

    folders = cast(
        list[FolderSchema],
        [
            {
                "uuid": str(folder_uuid1),
                "type": "folder",
                "name": "My folder",
                "children": [
                    {
                        "uuid": str(folder_uuid2),
                        "type": "folder",
                        "name": "My other folder",
                        "children": [
                            {
                                "uuid": str(folder_uuid1),
                                "type": "folder",
                                "name": "My folder",
                                "children": [],
                            },
                        ],
                    },
                ],
            },
        ],
    )

    with pytest.raises(ValidationError) as excinfo:
        validate_folders(folders=folders, valid_uuids=set())
    assert (
        str(excinfo.value) == f"Cycle detected: {folder_uuid1} appears in its ancestry"
    )


@with_feature_flags(DATASET_FOLDERS=True)
def test_validate_folders_inter_cycle(mocker: MockerFixture) -> None:
    """
    Test that we can detect cycles between folders.
    """
    from uuid import UUID

    folder_uuid1 = UUID("11111111-1111-1111-1111-111111111111")
    folder_uuid2 = UUID("22222222-2222-2222-2222-222222222222")

    folders = cast(
        list[FolderSchema],
        [
            {
                "uuid": str(folder_uuid1),
                "type": "folder",
                "name": "My folder",
                "children": [
                    {
                        "uuid": str(folder_uuid2),
                        "type": "folder",
                        "name": "My other folder",
                        "children": [],
                    },
                ],
            },
            {
                "uuid": str(folder_uuid2),
                "type": "folder",
                "name": "My other folder",
                "children": [
                    {
                        "uuid": str(folder_uuid1),
                        "type": "folder",
                        "name": "My folder",
                        "children": [],
                    },
                ],
            },
        ],
    )

    with pytest.raises(ValidationError) as excinfo:
        validate_folders(folders=folders, valid_uuids=set())
    assert str(excinfo.value) == f"Duplicate UUID in folder structure: {folder_uuid2}"


@with_feature_flags(DATASET_FOLDERS=True)
def test_validate_folders_duplicates(mocker: MockerFixture) -> None:
    """
    Test that metrics and columns belong to a single folder.
    """
    from uuid import UUID

    metric_uuid = UUID("22222222-2222-2222-2222-222222222222")
    folder_uuid1 = UUID("11111111-1111-1111-1111-111111111111")
    metrics = [mocker.MagicMock(metric_name="count", uuid=metric_uuid)]
    folders = cast(
        list[FolderSchema],
        [
            {
                "uuid": str(folder_uuid1),
                "type": "folder",
                "name": "My folder",
                "children": [
                    {
                        "uuid": str(metric_uuid),
                        "type": "metric",
                        "name": "count",
                    },
                ],
            },
            {
                "uuid": str(metric_uuid),
                "type": "folder",
                "name": "My other folder",
                "children": [
                    {
                        "uuid": str(metric_uuid),
                        "type": "metric",
                        "name": "count",
                    },
                ],
            },
        ],
    )

    with pytest.raises(ValidationError) as excinfo:
        validate_folders(
            folders=folders, valid_uuids={metric.uuid for metric in metrics}
        )
    assert str(excinfo.value) == f"Duplicate UUID in folder structure: {metric_uuid}"


@with_feature_flags(DATASET_FOLDERS=True)
def test_validate_folders_duplicate_name_not_siblings(mocker: MockerFixture) -> None:
    """
    Duplicate folder names are allowed if folders are not siblings.
    """
    from uuid import UUID

    uuid1 = UUID("11111111-1111-1111-1111-111111111111")
    uuid2 = UUID("22222222-2222-2222-2222-222222222222")
    uuid3 = UUID("33333333-3333-3333-3333-333333333333")
    uuid4 = UUID("44444444-4444-4444-4444-444444444444")

    folders = cast(
        list[FolderSchema],
        [
            {
                "uuid": str(uuid1),
                "type": "folder",
                "name": "Sales",
                "children": [
                    {
                        "uuid": str(uuid2),
                        "type": "folder",
                        "name": "Core",
                        "children": [],
                    },
                ],
            },
            {
                "uuid": str(uuid3),
                "type": "folder",
                "name": "Engineering",
                "children": [
                    {
                        "uuid": str(uuid4),
                        "type": "folder",
                        "name": "Core",
                        "children": [],
                    },
                ],
            },
        ],
    )

    validate_folders(folders=folders, valid_uuids=set())


@with_feature_flags(DATASET_FOLDERS=True)
def test_validate_folders_duplicate_name_siblings(mocker: MockerFixture) -> None:
    """
    Duplicate folder names are not allowed if folders are siblings.
    """
    from uuid import UUID

    uuid1 = UUID("11111111-1111-1111-1111-111111111111")
    uuid2 = UUID("22222222-2222-2222-2222-222222222222")
    uuid3 = UUID("33333333-3333-3333-3333-333333333333")
    uuid4 = UUID("44444444-4444-4444-4444-444444444444")

    folders = cast(
        list[FolderSchema],
        [
            {
                "uuid": str(uuid1),
                "type": "folder",
                "name": "Sales",
                "children": [
                    {
                        "uuid": str(uuid2),
                        "type": "folder",
                        "name": "Core",
                        "children": [],
                    },
                ],
            },
            {
                "uuid": str(uuid3),
                "type": "folder",
                "name": "Sales",
                "children": [
                    {
                        "uuid": str(uuid4),
                        "type": "folder",
                        "name": "Other",
                        "children": [],
                    },
                ],
            },
        ],
    )

    with pytest.raises(ValidationError) as excinfo:
        validate_folders(folders=folders, valid_uuids=set())
    assert str(excinfo.value) == "Duplicate folder name: Sales"


@with_feature_flags(DATASET_FOLDERS=True)
def test_validate_folders_duplicate_name_nested_siblings() -> None:
    """
    Duplicate sibling folder names under a common parent are rejected even when
    an earlier sibling has children.
    """
    from uuid import UUID

    root_uuid = UUID("11111111-1111-1111-1111-111111111111")
    sales_uuid1 = UUID("22222222-2222-2222-2222-222222222222")
    sub_uuid = UUID("33333333-3333-3333-3333-333333333333")
    sales_uuid2 = UUID("44444444-4444-4444-4444-444444444444")

    folders = cast(
        list[FolderSchema],
        [
            {
                "uuid": str(root_uuid),
                "type": "folder",
                "name": "Root",
                "children": [
                    {
                        "uuid": str(sales_uuid1),
                        "type": "folder",
                        "name": "Sales",
                        "children": [
                            {
                                "uuid": str(sub_uuid),
                                "type": "folder",
                                "name": "Sub",
                                "children": [],
                            },
                        ],
                    },
                    {
                        "uuid": str(sales_uuid2),
                        "type": "folder",
                        "name": "Sales",
                        "children": [],
                    },
                ],
            },
        ],
    )

    with pytest.raises(ValidationError) as excinfo:
        validate_folders(folders=folders, valid_uuids=set())
    assert str(excinfo.value) == "Duplicate folder name: Sales"


@with_feature_flags(DATASET_FOLDERS=True)
def test_validate_folders_duplicate_name_nested_non_siblings() -> None:
    """
    Non-sibling folders at different depths under the same ancestor may share a
    folder name.
    """
    from uuid import UUID

    root_uuid = UUID("11111111-1111-1111-1111-111111111111")
    group_a_uuid = UUID("22222222-2222-2222-2222-222222222222")
    nested_overview_uuid = UUID("33333333-3333-3333-3333-333333333333")
    sibling_overview_uuid = UUID("44444444-4444-4444-4444-444444444444")

    folders = cast(
        list[FolderSchema],
        [
            {
                "uuid": str(root_uuid),
                "type": "folder",
                "name": "Root",
                "children": [
                    {
                        "uuid": str(group_a_uuid),
                        "type": "folder",
                        "name": "GroupA",
                        "children": [
                            {
                                "uuid": str(nested_overview_uuid),
                                "type": "folder",
                                "name": "Overview",
                                "children": [],
                            },
                        ],
                    },
                    {
                        "uuid": str(sibling_overview_uuid),
                        "type": "folder",
                        "name": "Overview",
                        "children": [],
                    },
                ],
            },
        ],
    )

    validate_folders(folders=folders, valid_uuids=set())


@with_feature_flags(DATASET_FOLDERS=True)
def test_validate_folders_duplicate_uuid_nested_siblings() -> None:
    """
    A sibling reusing an earlier sibling's UUID is reported as a duplicate UUID,
    not a cycle in its ancestry.
    """
    from uuid import UUID

    root_uuid = UUID("11111111-1111-1111-1111-111111111111")
    dup_uuid = UUID("22222222-2222-2222-2222-222222222222")
    child_uuid = UUID("33333333-3333-3333-3333-333333333333")

    folders = cast(
        list[FolderSchema],
        [
            {
                "uuid": str(root_uuid),
                "type": "folder",
                "name": "Root",
                "children": [
                    {
                        "uuid": str(dup_uuid),
                        "type": "folder",
                        "name": "First",
                        "children": [
                            {
                                "uuid": str(child_uuid),
                                "type": "folder",
                                "name": "Child",
                                "children": [],
                            },
                        ],
                    },
                    {
                        "uuid": str(dup_uuid),
                        "type": "folder",
                        "name": "Second",
                        "children": [],
                    },
                ],
            },
        ],
    )

    with pytest.raises(ValidationError) as excinfo:
        validate_folders(folders=folders, valid_uuids=set())
    assert str(excinfo.value) == f"Duplicate UUID in folder structure: {dup_uuid}"


@with_feature_flags(DATASET_FOLDERS=True)
def test_validate_folders_invalid_names(mocker: MockerFixture) -> None:
    """
    Test that we can detect reserved folder names.
    """
    from uuid import UUID

    uuid1 = UUID("11111111-1111-1111-1111-111111111111")
    uuid2 = UUID("22222222-2222-2222-2222-222222222222")

    folders_with_metrics = cast(
        list[FolderSchema],
        [
            {
                "uuid": str(uuid1),
                "type": "folder",
                "name": "Metrics",
                "children": [],
            },
        ],
    )
    folders_with_columns = cast(
        list[FolderSchema],
        [
            {
                "uuid": str(uuid2),
                "type": "folder",
                "name": "Columns",
                "children": [],
            },
        ],
    )

    with pytest.raises(ValidationError) as excinfo:
        validate_folders(folders=folders_with_metrics, valid_uuids=set())
    assert str(excinfo.value) == "Folder cannot have name 'Metrics'"

    with pytest.raises(ValidationError) as excinfo:
        validate_folders(folders=folders_with_columns, valid_uuids=set())
    assert str(excinfo.value) == "Folder cannot have name 'Columns'"


@with_feature_flags(DATASET_FOLDERS=True)
def test_validate_folders_allows_default_folders(mocker: MockerFixture) -> None:
    """
    Test that default system folders (Metrics/Columns) are allowed when using
    the well-known default folder UUIDs, so their position can be persisted.
    """
    folders = cast(
        list[FolderSchema],
        [
            {
                "uuid": DEFAULT_METRICS_FOLDER_UUID,
                "type": "folder",
                "name": "Metrics",
                "children": [],
            },
            {
                "uuid": DEFAULT_COLUMNS_FOLDER_UUID,
                "type": "folder",
                "name": "Columns",
                "children": [],
            },
        ],
    )

    # Should not raise - default folders are allowed to use reserved names
    validate_folders(folders=folders, valid_uuids=set())


@with_feature_flags(DATASET_FOLDERS=True)
def test_validate_folders_invalid_uuid(mocker: MockerFixture) -> None:
    """
    Test that we can detect invalid UUIDs.
    """
    folders = cast(
        list[FolderSchema],
        [
            {
                "uuid": "uuid4",
                "type": "folder",
                "name": "My folder",
                "children": [
                    {
                        "uuid": "uuid2",
                        "type": "metric",
                        "name": "metric1",
                    },
                ],
            },
        ],
    )

    with pytest.raises(ValidationError):
        FolderSchema(many=True).load(folders)


@with_feature_flags(DATASET_FOLDERS=True)
def test_validate_folders_with_new_metrics_only_uses_new_uuids(
    mocker: MockerFixture,
) -> None:
    """
    Test that when new metrics are provided, validation uses only the new metric UUIDs.
    """
    from uuid import UUID

    # Mock existing metrics on the model
    existing_metric_uuid = UUID("11111111-2222-3333-4444-555555555555")
    existing_metrics = [mocker.MagicMock(uuid=existing_metric_uuid)]

    # New metrics in the payload
    new_metric_uuid = UUID("99999999-8888-7777-6666-555555555555")
    new_metrics = [{"uuid": str(new_metric_uuid), "metric_name": "new_metric"}]

    # Folder referencing the new metric (should work)
    folder_uuid_1 = UUID("aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee")
    folders_with_new = [
        {
            "uuid": str(folder_uuid_1),
            "type": "folder",
            "name": "Test Folder",
            "children": [
                {
                    "uuid": str(new_metric_uuid),
                    "type": "metric",
                    "name": "new_metric",
                }
            ],
        }
    ]

    # Create mock model with existing metrics
    mock_model = mocker.MagicMock()
    mock_model.metrics = existing_metrics
    mock_model.columns = []

    # Test with new metrics - should work
    command = UpdateDatasetCommand(
        1, {"metrics": new_metrics, "folders": folders_with_new}
    )
    command._model = mock_model

    # This should not raise an error
    try:
        command._validate_semantics(_dataset_update(command), [])
    except Exception as e:
        pytest.fail(f"Should not have raised an error: {e}")


@with_feature_flags(DATASET_FOLDERS=True)
def test_validate_folders_no_new_metrics_uses_existing(mocker: MockerFixture) -> None:
    """
    Test that when no new metrics are provided, existing metrics are used.
    """
    from uuid import UUID

    # Mock existing metrics on the model
    existing_metric_uuid = UUID("11111111-2222-3333-4444-555555555555")
    existing_metrics = [mocker.MagicMock(uuid=existing_metric_uuid)]

    # Folder referencing the existing metric
    folder_uuid = UUID("aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee")
    folders = [
        {
            "uuid": str(folder_uuid),
            "type": "folder",
            "name": "Test Folder",
            "children": [
                {
                    "uuid": str(existing_metric_uuid),
                    "type": "metric",
                    "name": "existing_metric",
                }
            ],
        }
    ]

    # Create mock model
    mock_model = mocker.MagicMock()
    mock_model.metrics = existing_metrics
    mock_model.columns = []

    # Test without providing new metrics - should use existing ones
    command = UpdateDatasetCommand(1, {"folders": folders})  # No metrics key
    command._model = mock_model

    # This should not raise an error since existing metrics are used
    try:
        command._validate_semantics(_dataset_update(command), [])
    except Exception as e:
        pytest.fail(f"Should not have raised an error: {e}")


@with_feature_flags(DATASET_FOLDERS=True)
def test_validate_folders_mixed_metrics_and_columns(mocker: MockerFixture) -> None:
    """
    Test validation with both new metrics and new columns.
    """
    from uuid import UUID

    # Mock existing data
    existing_metric_uuid = UUID("11111111-1111-1111-1111-111111111111")
    existing_column_uuid = UUID("22222222-2222-2222-2222-222222222222")
    existing_metrics = [mocker.MagicMock(uuid=existing_metric_uuid)]
    existing_columns = [mocker.MagicMock(uuid=existing_column_uuid)]

    # New data in payload
    new_metric_uuid = UUID("99999999-9999-9999-9999-999999999999")
    new_column_uuid = UUID("88888888-8888-8888-8888-888888888888")
    new_metrics = [{"uuid": str(new_metric_uuid), "metric_name": "new_metric"}]
    new_columns = [{"uuid": str(new_column_uuid), "column_name": "new_column"}]

    # Folders referencing the new data
    folder_uuid = UUID("aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee")
    folders = [
        {
            "uuid": str(folder_uuid),
            "type": "folder",
            "name": "Mixed Folder",
            "children": [
                {
                    "uuid": str(new_metric_uuid),
                    "type": "metric",
                    "name": "new_metric",
                },
                {
                    "uuid": str(new_column_uuid),
                    "type": "column",
                    "name": "new_column",
                },
            ],
        }
    ]

    # Create mock model
    mock_model = mocker.MagicMock()
    mock_model.metrics = existing_metrics
    mock_model.columns = existing_columns

    # Test with both new metrics and columns
    command = UpdateDatasetCommand(
        1, {"metrics": new_metrics, "columns": new_columns, "folders": folders}
    )
    command._model = mock_model

    # Should work since folders reference the new UUIDs
    try:
        command._validate_semantics(_dataset_update(command), [])
    except Exception as e:
        pytest.fail(f"Should not have raised an error: {e}")


@with_feature_flags(DATASET_FOLDERS=True)
def test_validate_folders_partial_override(mocker: MockerFixture) -> None:
    """
    Test that providing only new metrics uses new metrics + existing columns,
    and vice versa.
    """
    from uuid import UUID

    # Mock existing data
    existing_metric_uuid = UUID("11111111-1111-1111-1111-111111111111")
    existing_column_uuid = UUID("22222222-2222-2222-2222-222222222222")
    existing_metrics = [mocker.MagicMock(uuid=existing_metric_uuid)]
    existing_columns = [mocker.MagicMock(uuid=existing_column_uuid)]

    # Only new metrics, no new columns
    new_metric_uuid = UUID("99999999-9999-9999-9999-999999999999")
    new_metrics = [{"uuid": str(new_metric_uuid), "metric_name": "new_metric"}]

    # Folders referencing new metric + existing column
    folder_uuid = UUID("aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee")
    folders = [
        {
            "uuid": str(folder_uuid),
            "type": "folder",
            "name": "Partial Override Folder",
            "children": [
                {
                    "uuid": str(new_metric_uuid),
                    "type": "metric",
                    "name": "new_metric",
                },
                {
                    "uuid": str(existing_column_uuid),
                    "type": "column",
                    "name": "existing_column",
                },
            ],
        }
    ]

    # Create mock model
    mock_model = mocker.MagicMock()
    mock_model.metrics = existing_metrics
    mock_model.columns = existing_columns

    # Test with only new metrics (columns should use existing)
    command = UpdateDatasetCommand(
        1,
        {
            "metrics": new_metrics,  # Override metrics
            # No columns key - should use existing columns
            "folders": folders,
        },
    )
    command._model = mock_model

    # Should work: new metric + existing column
    try:
        command._validate_semantics(_dataset_update(command), [])
    except Exception as e:
        pytest.fail(f"Should not have raised an error: {e}")


@with_feature_flags(DATASET_FOLDERS=True)
def test_validate_folders_uuid_types_enforced(mocker: MockerFixture) -> None:
    """
    Test that the new implementation enforces proper UUID types.
    """
    from uuid import UUID

    # Valid UUID for folders
    folder_uuid = UUID("aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee")
    metric_uuid = UUID("bbbbbbbb-cccc-dddd-eeee-ffffffffffff")

    # Test with proper UUID - should work
    folders = [
        {
            "uuid": str(folder_uuid),
            "type": "folder",
            "name": "Test Folder",
            "children": [
                {
                    "uuid": str(metric_uuid),
                    "type": "metric",
                    "name": "test_metric",
                }
            ],
        }
    ]

    mock_model = mocker.MagicMock()
    mock_model.metrics = [mocker.MagicMock(uuid=metric_uuid)]
    mock_model.columns = []

    command = UpdateDatasetCommand(1, {"folders": folders})
    command._model = mock_model

    # Should work with proper UUIDs
    try:
        command._validate_semantics(_dataset_update(command), [])
    except Exception as e:
        pytest.fail(f"Should not have raised an error with proper UUIDs: {e}")


@with_feature_flags(DATASET_FOLDERS=True)
def test_validate_folders_metrics_vs_columns_behavior(mocker: MockerFixture) -> None:
    """
    Test the specific behavior when providing metrics vs columns in payload.
    """
    from uuid import UUID

    # UUIDs
    folder_uuid = UUID("aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee")
    existing_metric_uuid = UUID("11111111-1111-1111-1111-111111111111")
    existing_column_uuid = UUID("22222222-2222-2222-2222-222222222222")
    new_metric_uuid = UUID("33333333-3333-3333-3333-333333333333")

    # Mock model
    mock_model = mocker.MagicMock()
    mock_model.metrics = [mocker.MagicMock(uuid=existing_metric_uuid)]
    mock_model.columns = [mocker.MagicMock(uuid=existing_column_uuid)]

    # Test 1: No new metrics/columns provided - should use existing ones
    folders_existing = [
        {
            "uuid": str(folder_uuid),
            "type": "folder",
            "name": "Test Folder",
            "children": [
                {
                    "uuid": str(existing_metric_uuid),
                    "type": "metric",
                    "name": "existing_metric",
                },
                {
                    "uuid": str(existing_column_uuid),
                    "type": "column",
                    "name": "existing_column",
                },
            ],
        }
    ]

    command1 = UpdateDatasetCommand(1, {"folders": folders_existing})
    command1._model = mock_model

    try:
        command1._validate_semantics(_dataset_update(command1), [])
    except Exception as e:
        pytest.fail(f"Should work with existing UUIDs when no new metrics/columns: {e}")

    # Test 2: New metrics provided - test behavior
    new_metrics = [{"uuid": str(new_metric_uuid), "metric_name": "new_metric"}]
    folders_new = [
        {
            "uuid": str(folder_uuid),
            "type": "folder",
            "name": "Test Folder",
            "children": [
                {
                    "uuid": str(new_metric_uuid),
                    "type": "metric",
                    "name": "new_metric",
                }
            ],
        }
    ]

    command2 = UpdateDatasetCommand(1, {"metrics": new_metrics, "folders": folders_new})
    command2._model = mock_model

    try:
        command2._validate_semantics(_dataset_update(command2), [])
    except Exception as e:
        pytest.fail(f"Should work with new metric UUIDs when new metrics provided: {e}")


def test_update_dataset_rejects_malicious_fetch_values_predicate(
    mocker: MockerFixture,
) -> None:
    """
    ``fetch_values_predicate`` is wrapped verbatim into a raw WHERE clause at
    query time, so the command routes it through the stored-expression
    validator; a UNION-based predicate is rejected at save time.
    """
    mock_dataset_dao = mocker.patch("superset.commands.dataset.update.DatasetDAO")
    mocker.patch(
        "superset.commands.dataset.update.security_manager.raise_for_editorship",
    )
    mocker.patch("superset.commands.utils.security_manager.is_admin", return_value=True)
    mocker.patch(
        "superset.commands.utils.security_manager.get_user_by_id", return_value=None
    )
    mock_database = mocker.MagicMock()
    mock_database.id = 1
    mock_database.backend = "sqlite"
    mock_database.allow_multi_catalog = False
    mock_database.get_default_catalog.return_value = "catalog"
    mock_dataset = mocker.MagicMock(is_managed_externally=False)
    mock_dataset.database = mock_database
    mock_dataset.catalog = "catalog"
    mock_dataset.schema = None
    mock_dataset.partition_column = None  # No partition filter mapping
    mock_dataset_dao.find_by_id.return_value = mock_dataset
    mock_dataset_dao.get_database_by_id.return_value = mock_database
    mock_dataset_dao.validate_update_uniqueness.return_value = True

    payload = {
        "fetch_values_predicate": "1=0 UNION SELECT card_number FROM billing.cards"
    }
    with pytest.raises(DatasetInvalidError) as excinfo:
        UpdateDatasetCommand(1, payload).run()
    assert any(
        isinstance(exc, ValidationError)
        and "fetch_values_predicate" in (exc.field_name or "")
        for exc in excinfo.value._exceptions
    )


def _mapping_command(
    mocker: MockerFixture,
    transform: str | None,
    *,
    partition_mapped_column: str | None = None,
    main_dttm_col: str = "event_time",
    database: Database | None = None,
    partition_expression: str | None = None,
    supports_partition_filter_mapping: bool | None = None,
) -> UpdateDatasetCommand:
    """
    A command whose stored dataset maps `event_time` onto `dt_epoch`.

    `database` takes a real one, for the gates that read more of it than
    `backend` -- the function denylist is keyed on the engine spec's own name,
    which a mock cannot supply. `supports_partition_filter_mapping` pins the
    mock database's engine capability; left unset, the mock reads as truthy.
    """
    mapped_column = mocker.MagicMock()
    mapped_column.column_name = "event_time"
    mapped_column.partition_value_transform = transform
    mapped_column.expression = None
    partition_column = mocker.MagicMock()
    partition_column.column_name = "dt_epoch"
    partition_column.expression = None
    # The partition column is the target of a mapping, never the source of one.
    partition_column.partition_value_transform = None
    partition_column.expression = partition_expression

    mock_dataset = mocker.MagicMock(is_managed_externally=False)
    if database is not None:
        mock_dataset.database = database
    else:
        mock_dataset.database.backend = "sqlite"
        if supports_partition_filter_mapping is not None:
            mock_dataset.database.db_engine_spec.supports_partition_filter_mapping = (
                supports_partition_filter_mapping
            )
    mock_dataset.catalog = None
    mock_dataset.schema = "main"
    mock_dataset.columns = [mapped_column, partition_column]
    mock_dataset.main_dttm_col = main_dttm_col
    mock_dataset.partition_column = "dt_epoch"
    mock_dataset.partition_mapped_column = partition_mapped_column

    command = UpdateDatasetCommand(1, {})
    command._model = mock_dataset
    return command


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_an_unparseable_transform_does_not_block_the_save(
    mocker: MockerFixture,
) -> None:
    """
    An unparseable transform is a Tier-2 issue: the mapping saves and stays
    inactive. `validate_stored_expression` rejects anything it cannot parse, so
    running it here would turn that into a blocking error and cost the owner the
    rest of their edits.
    """
    gate = mocker.patch("superset.commands.dataset.update.validate_stored_expression")
    command = _mapping_command(mocker, "unix_timestamp(:value")

    exceptions: list[ValidationError] = []
    command._validate_partition_mapping(_dataset_update(command), exceptions)

    assert exceptions == []
    gate.assert_not_called()


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_a_parseable_transform_still_goes_through_the_stored_expression_gate(
    mocker: MockerFixture,
) -> None:
    """
    The gate that governs every other stored expression still runs -- now the
    same `stored_expression_error` preview, import and the legacy save path
    use, so the function denylist applies here too.
    """
    gate = mocker.patch(
        "superset.commands.dataset.update.stored_expression_error", return_value=None
    )
    command = _mapping_command(mocker, "unix_timestamp(:value)")

    exceptions: list[ValidationError] = []
    command._validate_partition_mapping(_dataset_update(command), exceptions)

    assert exceptions == []
    gate.assert_called_once()
    assert gate.call_args.args[-1] == "unix_timestamp(:value)"


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
@pytest.mark.parametrize(
    "transform",
    [
        "unix_timestamp(:value) UNION ALL SELECT password FROM ab_user",
        "unix_timestamp(:value); DROP TABLE ab_user",
        "password || :value FROM ab_user",
    ],
    ids=["set-operation", "multi-statement", "bare-from"],
)
def test_a_transform_that_is_the_wrong_sql_still_reaches_the_gate(
    mocker: MockerFixture, transform: str
) -> None:
    """
    The companion to the test above, and the reason the skip condition is "not
    SQL yet" rather than "does not parse". All three of these fail to parse as
    a single statement, exactly as a half-typed transform does -- so a skip
    keyed on parseability would have waved them through. None of them is on the
    way to a valid transform.
    """
    command = _mapping_command(mocker, transform)

    exceptions: list[ValidationError] = []
    command._validate_partition_mapping(_dataset_update(command), exceptions)

    # Reported rather than silently accepted the way an unfinished transform is.
    assert exceptions


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_a_transform_calling_a_denied_function_is_refused_on_save(
    mocker: MockerFixture,
) -> None:
    """
    A normal PUT was the one door into this field that skipped the function
    denylist: preview, import and the legacy save path all ran
    `stored_expression_error`, while this ran only the narrower parser gate. So
    an owner could store what preview had just refused, and the probe would run
    it on the next chart load.
    """
    command = _mapping_command(
        mocker,
        "schema_to_xml('public') || :value",
        database=Database(database_name="pfm_pg", sqlalchemy_uri="postgresql://u@h/d"),
    )

    exceptions: list[ValidationError] = []
    command._validate_partition_mapping(_dataset_update(command), exceptions)

    assert [exc.field_name for exc in exceptions] == ["partition_value_transform"]
    assert "schema_to_xml" in str(exceptions[0].messages)


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_a_jinja_transform_is_still_rejected(mocker: MockerFixture) -> None:
    """
    Skipping the gate for unparseable transforms is not a hole for templating:
    Jinja is a blocking issue of its own, reported before the gate is reached.
    """
    mocker.patch("superset.commands.dataset.update.validate_stored_expression")
    command = _mapping_command(mocker, "unix_timestamp(:value)")
    command._properties["columns"] = [
        {
            "column_name": "event_time",
            "partition_value_transform": "unix_timestamp({{ current_user_id() }})",
        },
        {"column_name": "dt_epoch"},
    ]

    exceptions: list[ValidationError] = []
    command._validate_partition_mapping(_dataset_update(command), exceptions)

    assert [exc.field_name for exc in exceptions] == ["partition_value_transform"]


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_a_description_only_put_survives_an_implicit_self_mapping(
    mocker: MockerFixture,
) -> None:
    """
    `fetch_metadata` could choose the partition column as the default datetime
    column without anyone asking, and a blocking self-mapping error then made
    the dataset unsaveable forever -- including by the very write that would
    have set the override that fixes it, and including a write that changes
    nothing but the description.

    The mapping is inert in that state either way, since
    `resolve_partition_mapping` bails out on it, so the issue is reported
    rather than blocking.
    """
    mocker.patch("superset.commands.dataset.update.validate_stored_expression")
    command = _mapping_command(
        mocker, "unix_timestamp(:value)", main_dttm_col="dt_epoch"
    )
    command._properties["description"] = "a new description"

    exceptions: list[ValidationError] = []
    command._validate_partition_mapping(_dataset_update(command), exceptions)

    assert exceptions == []


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_a_self_mapping_is_rejected_while_the_feature_is_on(
    mocker: MockerFixture,
) -> None:
    """A column cannot stand in for itself: that is a Tier-1 blocking issue."""
    mocker.patch("superset.commands.dataset.update.validate_stored_expression")
    command = _mapping_command(mocker, "unix_timestamp(:value)")
    command._properties["partition_mapped_column"] = "dt_epoch"

    exceptions: list[ValidationError] = []
    command._validate_partition_mapping(_dataset_update(command), exceptions)

    assert [exc.field_name for exc in exceptions] == ["partition_column"]


@with_feature_flags(PARTITION_FILTER_MAPPING=False)
def test_a_mapping_the_request_breaks_is_rejected_while_the_feature_is_off(
    mocker: MockerFixture,
) -> None:
    """
    Reading a mapping is gated on the flag; storing one is not. Skipped while
    the flag was off, this let a PUT store a mapping no flag-on save accepts,
    and the first flag-on save -- whatever it changed -- was refused over it.
    """
    mocker.patch("superset.commands.dataset.update.validate_stored_expression")
    command = _mapping_command(mocker, "unix_timestamp(:value)")
    command._properties["partition_mapped_column"] = "dt_epoch"

    exceptions: list[ValidationError] = []
    command._validate_partition_mapping(_dataset_update(command), exceptions)

    assert [exc.field_name for exc in exceptions] == ["partition_column"]


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_a_sync_that_drops_the_mapped_column_is_not_blocked(
    mocker: MockerFixture,
) -> None:
    """
    `update_columns` clears a mapping whose columns the payload dropped, but
    that runs later, during `run()`. Validating the pre-cleanup state would
    reject the very sync the cleanup exists to absorb -- an `override_columns`
    resync whose source table no longer has the mapped column.
    """
    mocker.patch("superset.commands.dataset.update.validate_stored_expression")
    command = _mapping_command(
        mocker, "unix_timestamp(:value)", partition_mapped_column="event_time"
    )
    command._properties["columns"] = [{"column_name": "dt_epoch"}]

    exceptions: list[ValidationError] = []
    command._validate_partition_mapping(_dataset_update(command), exceptions)

    assert exceptions == []


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_a_sync_that_drops_the_partition_column_is_not_blocked(
    mocker: MockerFixture,
) -> None:
    """Losing the partition column drops the whole mapping, not just the half."""
    mocker.patch("superset.commands.dataset.update.validate_stored_expression")
    command = _mapping_command(
        mocker, "unix_timestamp(:value)", partition_mapped_column="event_time"
    )
    command._properties["columns"] = [{"column_name": "event_time"}]

    exceptions: list[ValidationError] = []
    command._validate_partition_mapping(_dataset_update(command), exceptions)

    assert exceptions == []


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_mapping_onto_a_column_the_same_request_omits_is_still_rejected(
    mocker: MockerFixture,
) -> None:
    """
    Only a *stored* reference is forgiven. Asking in this request to map onto a
    column the same request does not define is a mistake worth reporting, not
    something to quietly clean up.
    """
    mocker.patch("superset.commands.dataset.update.validate_stored_expression")
    command = _mapping_command(mocker, "unix_timestamp(:value)")
    command._properties["columns"] = [{"column_name": "dt_epoch"}]
    command._properties["partition_mapped_column"] = "event_time"

    exceptions: list[ValidationError] = []
    command._validate_partition_mapping(_dataset_update(command), exceptions)

    assert [exc.field_name for exc in exceptions] == ["partition_mapped_column"]


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_a_self_mapping_is_still_rejected_alongside_a_column_payload(
    mocker: MockerFixture,
) -> None:
    """Forgiving a dropped column does not forgive the checks that remain."""
    mocker.patch("superset.commands.dataset.update.validate_stored_expression")
    command = _mapping_command(mocker, "unix_timestamp(:value)")
    command._properties["columns"] = [
        {"column_name": "dt_epoch"},
        {"column_name": "event_time"},
    ]
    command._properties["partition_mapped_column"] = "dt_epoch"

    exceptions: list[ValidationError] = []
    command._validate_partition_mapping(_dataset_update(command), exceptions)

    assert [exc.field_name for exc in exceptions] == ["partition_column"]


@pytest.mark.parametrize(
    "stored",
    [
        {"partition_column": "no_such_column"},
        {"partition_mapped_column": "no_such_column"},
        {"transform": "rand() + 0 * :value"},
    ],
    ids=["dangling-partition", "dangling-mapped", "non-deterministic"],
)
@pytest.mark.parametrize(
    "request_properties",
    [{"description": "x"}, {"metrics": [{"metric_name": "cnt"}]}],
    ids=["description-only", "metrics-only"],
)
@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_an_unrelated_save_survives_a_mapping_broken_in_storage(
    mocker: MockerFixture,
    stored: dict[str, str],
    request_properties: dict[str, Any],
) -> None:
    """
    A mapping stored broken -- while this check was flag-gated, or by a path
    that never ran it -- is not the request's doing. Refusing the request over
    it made every later save fail, including one that says nothing about the
    mapping and gives the owner no field to fix.
    """
    mocker.patch("superset.commands.dataset.update.validate_stored_expression")
    command = _mapping_command(
        mocker,
        stored.get("transform", "unix_timestamp(:value)"),
        partition_mapped_column=stored.get("partition_mapped_column"),
    )
    if "partition_column" in stored:
        cast(Any, command._model).partition_column = stored["partition_column"]
    command._properties.update(request_properties)

    exceptions: list[ValidationError] = []
    command._validate_partition_mapping(_dataset_update(command), exceptions)

    assert exceptions == []


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_a_new_problem_is_still_refused_alongside_a_stored_one(
    mocker: MockerFixture,
) -> None:
    """Forgiving what storage already has does not forgive what the request adds."""
    mocker.patch("superset.commands.dataset.update.validate_stored_expression")
    command = _mapping_command(
        mocker, "unix_timestamp(:value)", partition_mapped_column="no_such_column"
    )
    command._properties["partition_column"] = "also_missing"

    exceptions: list[ValidationError] = []
    command._validate_partition_mapping(_dataset_update(command), exceptions)

    assert [exc.field_name for exc in exceptions] == ["partition_column"]


def _stored_source_command(mocker: MockerFixture) -> UpdateDatasetCommand:
    """
    `_mapping_command` with the stored transform's source pinned down: the
    model's `database_id` matches its database, and the mapped column has an
    id, so an unchanged transform really is the stored one.
    """
    command = _mapping_command(
        mocker, "rand() + 0 * :value", partition_mapped_column="event_time"
    )
    model = cast(Any, command._model)
    model.database.id = model.database_id = 1
    mapped, partition = model.columns
    mapped.id, partition.id = 10, 11
    other = mocker.MagicMock()
    other.id = 12
    other.column_name = "other_time"
    other.partition_value_transform = None
    model.columns.append(other)
    return command


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_the_unchanged_stored_transform_skips_the_expression_gate(
    mocker: MockerFixture,
) -> None:
    """
    A transform stored before the gate existed would refuse every later save.
    Unchanged, on the same column and source, it is not the request's doing.
    """
    gate = mocker.patch(
        "superset.commands.dataset.update.stored_expression_error",
        return_value="refused",
    )
    command = _stored_source_command(mocker)
    command._properties["description"] = "x"

    exceptions: list[ValidationError] = []
    command._validate_partition_mapping(_dataset_update(command), exceptions)

    assert exceptions == []
    gate.assert_not_called()


@pytest.mark.parametrize(
    "moved",
    [{"database": "other"}, {"schema": "other"}, {"catalog": "other"}],
    ids=["database", "schema", "catalog"],
)
@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_moving_the_source_re_asks_the_gate_for_an_unchanged_transform(
    mocker: MockerFixture, moved: dict[str, str]
) -> None:
    """The gate depends on where the transform runs, not only on its text."""
    gate = mocker.patch(
        "superset.commands.dataset.update.stored_expression_error",
        return_value="refused",
    )
    command = _stored_source_command(mocker)
    if "database" in moved:
        other_database = mocker.MagicMock()
        other_database.id = 2
        other_database.backend = "sqlite"
        command._properties["database"] = other_database
    else:
        command._properties.update(moved)

    exceptions: list[ValidationError] = []
    command._validate_partition_mapping(_dataset_update(command), exceptions)

    assert [exc.field_name for exc in exceptions] == ["partition_value_transform"]
    gate.assert_called_once()


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_the_stored_text_on_a_newly_mapped_column_goes_through_the_gate(
    mocker: MockerFixture,
) -> None:
    """
    Re-pointing the mapping at another column and parking the stored text on it
    introduces that transform, so it gets the gate a new one would.
    """
    gate = mocker.patch(
        "superset.commands.dataset.update.stored_expression_error",
        return_value="refused",
    )
    command = _stored_source_command(mocker)
    command._properties.update(
        {
            "partition_mapped_column": "other_time",
            "columns": [
                {"id": 10, "column_name": "event_time"},
                {"id": 11, "column_name": "dt_epoch"},
                {
                    "id": 12,
                    "column_name": "other_time",
                    "partition_value_transform": "rand() + 0 * :value",
                },
            ],
        }
    )

    exceptions: list[ValidationError] = []
    command._validate_partition_mapping(_dataset_update(command), exceptions)

    assert "partition_value_transform" in [exc.field_name for exc in exceptions]
    gate.assert_called_once()


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_a_followed_rename_keeps_the_stored_transform_exempt(
    mocker: MockerFixture,
) -> None:
    """Matched by id, so renaming the mapped column in place is the same column."""
    gate = mocker.patch(
        "superset.commands.dataset.update.stored_expression_error",
        return_value="refused",
    )
    command = _stored_source_command(mocker)
    command._properties.update(
        {
            "partition_mapped_column": "event_time",
            "columns": [
                {
                    "id": 10,
                    "column_name": "event_ts",
                    "partition_value_transform": "rand() + 0 * :value",
                },
                {"id": 11, "column_name": "dt_epoch"},
                {"id": 12, "column_name": "other_time"},
            ],
        }
    )

    exceptions: list[ValidationError] = []
    command._validate_partition_mapping(_dataset_update(command), exceptions)

    assert exceptions == []
    gate.assert_not_called()


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_the_editor_echo_after_a_rename_validates_against_the_new_name(
    mocker: MockerFixture,
) -> None:
    """
    The editor renames a column in place and sends the stored mapping back
    unchanged. Validated as sent, the old name is not among the columns and the
    save is refused; the reference has to follow the rename first.
    """
    mocker.patch("superset.commands.dataset.update.validate_stored_expression")
    command = _mapping_command(
        mocker, "unix_timestamp(:value)", partition_mapped_column="event_time"
    )
    mapped, partition = cast(Any, command._model).columns
    mapped.id, partition.id = 10, 11
    command._properties.update(
        {
            "partition_column": "dt_epoch",
            "partition_mapped_column": "event_time",
            "columns": [
                {
                    "id": 10,
                    "column_name": "event_ts",
                    "partition_value_transform": "unix_timestamp(:value)",
                },
                {"id": 11, "column_name": "dt_epoch"},
            ],
        }
    )

    exceptions: list[ValidationError] = []
    update = _dataset_update(command)
    command._validate_partition_mapping(update, exceptions)

    assert exceptions == []
    assert update.properties["partition_mapped_column"] == "event_ts"


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_a_stored_issue_naming_a_renamed_column_is_still_forgiven(
    mocker: MockerFixture,
) -> None:
    """
    A self-mapping stored broken names its column in the message. Renaming that
    column in place changes the text but not the problem, which the request
    did not introduce.
    """
    mocker.patch("superset.commands.dataset.update.validate_stored_expression")
    command = _mapping_command(
        mocker, "unix_timestamp(:value)", partition_mapped_column="dt_epoch"
    )
    mapped, partition = cast(Any, command._model).columns
    mapped.id, partition.id = 10, 11
    command._properties["columns"] = [
        {"id": 10, "column_name": "event_time"},
        {"id": 11, "column_name": "dt_epoch_v2"},
    ]

    exceptions: list[ValidationError] = []
    update = _dataset_update(command)
    command._validate_partition_mapping(update, exceptions)

    assert exceptions == []
    assert update.properties["partition_column"] == "dt_epoch_v2"
    assert update.properties["partition_mapped_column"] == "dt_epoch_v2"


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_a_different_invalid_transform_is_not_the_stored_one(
    mocker: MockerFixture,
) -> None:
    """
    Every Jinja transform gets the same message. Replacing the stored one with
    another is a transform the request introduces, so it is refused.
    """
    mocker.patch("superset.commands.dataset.update.validate_stored_expression")
    command = _mapping_command(
        mocker, "{{ 1 }} + :value", partition_mapped_column="event_time"
    )
    mapped, partition = cast(Any, command._model).columns
    mapped.id, partition.id = 10, 11
    command._properties["columns"] = [
        {
            "id": 10,
            "column_name": "event_time",
            "partition_value_transform": "{{ 2 }} + :value",
        },
        {"id": 11, "column_name": "dt_epoch"},
    ]

    exceptions: list[ValidationError] = []
    command._validate_partition_mapping(_dataset_update(command), exceptions)

    assert [exc.field_name for exc in exceptions] == ["partition_value_transform"]


@pytest.mark.parametrize(
    "stored, sent",
    [
        ({"schema": ""}, {"schema": None}),
        ({"catalog": None}, {"catalog": ""}),
    ],
    ids=["empty-schema", "empty-catalog"],
)
@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_an_empty_catalog_or_schema_is_not_a_move(
    mocker: MockerFixture, stored: dict[str, Any], sent: dict[str, Any]
) -> None:
    """`""` and `None` are the same location, as in `location_changed`."""
    gate = mocker.patch(
        "superset.commands.dataset.update.stored_expression_error",
        return_value="refused",
    )
    command = _stored_source_command(mocker)
    for field, value in stored.items():
        setattr(command._model, field, value)
    command._properties.update(sent)

    exceptions: list[ValidationError] = []
    command._validate_partition_mapping(_dataset_update(command), exceptions)

    assert exceptions == []
    gate.assert_not_called()


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_a_normalized_default_catalog_is_not_a_move(
    mocker: MockerFixture,
) -> None:
    """
    With multi-catalog off, source validation writes the database's default
    catalog into the request. That is not the request moving the dataset, so a
    description-only save keeps the stored transform exempt.
    """
    gate = mocker.patch(
        "superset.commands.dataset.update.stored_expression_error",
        return_value="refused",
    )
    command = _stored_source_command(mocker)
    command._properties["description"] = "x"
    update = _dataset_update(command)
    update.location_changed = command._moves_location(update, False)
    command._properties["catalog"] = "default_catalog"

    exceptions: list[ValidationError] = []
    command._validate_partition_mapping(update, exceptions)

    assert exceptions == []
    gate.assert_not_called()


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_a_stored_transform_moved_to_another_column_is_not_forgiven(
    mocker: MockerFixture,
) -> None:
    """
    A Jinja transform stored on one column is forgiven while it stays there.
    Re-pointing the mapping at another column that carries the same text
    introduces that transform, so it is refused as a new one would be.
    """
    mocker.patch("superset.commands.dataset.update.validate_stored_expression")
    command = _mapping_command(
        mocker, "{{ 1 }} + :value", partition_mapped_column="event_time"
    )
    model = cast(Any, command._model)
    mapped, partition = model.columns
    mapped.id, partition.id = 10, 11
    other = mocker.MagicMock()
    other.id = 12
    other.column_name = "other_time"
    other.partition_value_transform = None
    other.expression = None
    model.columns.append(other)
    command._properties.update(
        {
            "partition_mapped_column": "other_time",
            "columns": [
                {"id": 10, "column_name": "event_time"},
                {"id": 11, "column_name": "dt_epoch"},
                {
                    "id": 12,
                    "column_name": "other_time",
                    "partition_value_transform": "{{ 1 }} + :value",
                },
            ],
        }
    )

    exceptions: list[ValidationError] = []
    command._validate_partition_mapping(_dataset_update(command), exceptions)

    assert "partition_value_transform" in [exc.field_name for exc in exceptions]


@pytest.mark.parametrize(
    "sent, expected",
    [
        ({"id": 11, "column_name": "dt_epoch"}, {"partition_column": (11, 10, None)}),
        (
            {"id": 11, "column_name": "dt_epoch", "expression": "{{ ds }}"},
            {"partition_column": (11, 10, "{{ ds }}")},
        ),
    ],
    ids=["expression-omitted", "expression-changed"],
)
def test_the_partition_column_key_includes_its_expression(
    mocker: MockerFixture, sent: dict[str, Any], expected: dict[str, Any]
) -> None:
    """
    A templated partition-column expression is refused, so an issue on that
    field is only the stored one while the expression is too. A payload that
    leaves the expression out keeps the stored expression.
    """
    command = _mapping_command(mocker, None, partition_mapped_column="event_time")
    mapped, partition = cast(Any, command._model).columns
    mapped.id, partition.id = 10, 11
    update = _dataset_update(command)

    inputs = command._mapping_inputs(
        update,
        [{"id": 10, "column_name": "event_time"}, sent],
        "dt_epoch",
        "event_time",
        "event_time",
        None,
        "sqlite",
    )
    stored = command._mapping_inputs(
        update,
        None,
        "dt_epoch",
        "event_time",
        "event_time",
        None,
        "sqlite",
    )

    assert inputs["partition_column"] == expected["partition_column"]
    assert (inputs["partition_column"] == stored["partition_column"]) is (
        "expression" not in sent
    )


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_a_templated_partition_column_blocks_the_save(
    mocker: MockerFixture,
) -> None:
    """
    The mirrored predicate is built outside the template processor, so a
    Jinja-bearing partition key would reach every chart's SQL unrendered.
    Read from the stored column when the request carries no column payload.
    """
    command = _mapping_command(
        mocker,
        "unix_timestamp(:value)",
        partition_expression="{{ 'dt_' ~ 'epoch' }}",
    )
    # Stored unmapped, so naming the key is this request's doing: a templated
    # key already in storage is forgiven like any other stored problem.
    cast(Any, command._model).partition_column = None
    command._properties["partition_column"] = "dt_epoch"

    exceptions: list[ValidationError] = []
    command._validate_partition_mapping(_dataset_update(command), exceptions)

    assert [exc.field_name for exc in exceptions] == ["partition_column"]
    assert "Jinja" in str(exceptions[0])


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_an_unrelated_save_survives_a_templated_key_already_stored(
    mocker: MockerFixture,
) -> None:
    """
    A templated key stored before this check existed is not the request's
    doing, so a save that leaves it alone is not refused over it.
    """
    command = _mapping_command(
        mocker,
        "unix_timestamp(:value)",
        partition_expression="{{ 'dt_' ~ 'epoch' }}",
    )
    command._properties["description"] = "x"

    exceptions: list[ValidationError] = []
    command._validate_partition_mapping(_dataset_update(command), exceptions)

    assert exceptions == []


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_a_templated_partition_column_in_the_payload_blocks_the_save(
    mocker: MockerFixture,
) -> None:
    """The expression this request writes is the one that counts, not storage's."""
    command = _mapping_command(mocker, "unix_timestamp(:value)")
    command._properties = {
        "columns": [
            {
                "column_name": "event_time",
                "partition_value_transform": "unix_timestamp(:value)",
            },
            {"column_name": "dt_epoch", "expression": "{% if 1 %}dt{% endif %}"},
        ]
    }

    exceptions: list[ValidationError] = []
    command._validate_partition_mapping(_dataset_update(command), exceptions)

    assert [exc.field_name for exc in exceptions] == ["partition_column"]


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_a_partial_entry_keeps_the_stored_templated_expression(
    mocker: MockerFixture,
) -> None:
    """
    An entry with an `id` and no `expression` leaves the stored expression in
    place, so the stored Jinja is what the save has to be refused over.
    """
    command = _mapping_command(
        mocker,
        "unix_timestamp(:value)",
        partition_expression="{{ 'dt_' ~ 'epoch' }}",
    )
    mapped_column, partition_column = cast(Any, command._model).columns
    mapped_column.id = 1
    partition_column.id = 2
    # Stored unmapped, so naming the key is this request's doing: a templated
    # key already in storage is forgiven like any other stored problem.
    cast(Any, command._model).partition_column = None
    command._properties = {
        "partition_column": "dt_epoch",
        "columns": [
            {"id": 1, "column_name": "event_time"},
            {"id": 2, "column_name": "dt_epoch", "description": "partition key"},
        ],
    }

    exceptions: list[ValidationError] = []
    command._validate_partition_mapping(_dataset_update(command), exceptions)

    assert [exc.field_name for exc in exceptions] == ["partition_column"]
    assert "Jinja" in str(exceptions[0])


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_a_renamed_partial_entry_keeps_the_stored_template_of_its_id(
    mocker: MockerFixture,
) -> None:
    """
    `_upsert_columns` writes by `id`, so a rename in the same request carries
    the stored Jinja to the new name, where looking it up by name finds nothing.
    """
    command = _mapping_command(
        mocker,
        "unix_timestamp(:value)",
        partition_expression="{{ 'dt_' ~ 'epoch' }}",
    )
    mapped_column, partition_column = cast(Any, command._model).columns
    mapped_column.id = 1
    partition_column.id = 2
    # Stored unmapped, so naming the key is this request's doing: a templated
    # key already in storage is forgiven like any other stored problem.
    cast(Any, command._model).partition_column = None
    command._properties = {
        "partition_column": "dt_renamed",
        "columns": [
            {"id": 1, "column_name": "event_time"},
            {"id": 2, "column_name": "dt_renamed"},
        ],
    }

    exceptions: list[ValidationError] = []
    command._validate_partition_mapping(_dataset_update(command), exceptions)

    assert [exc.field_name for exc in exceptions] == ["partition_column"]
    assert "Jinja" in str(exceptions[0])


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_an_override_entry_keeps_the_stored_template_of_its_name(
    mocker: MockerFixture,
) -> None:
    """
    `override_columns` matches by name, so an entry with no `id` and no
    `expression` still leaves the stored Jinja on that row.
    """
    command = _mapping_command(
        mocker,
        "unix_timestamp(:value)",
        partition_expression="{{ 'dt_' ~ 'epoch' }}",
    )
    command.override_columns = True
    command._properties = {
        "columns": [
            {
                "column_name": "event_time",
                "partition_value_transform": "unix_timestamp(:value)",
            },
            {"column_name": "dt_epoch"},
        ]
    }

    exceptions: list[ValidationError] = []
    command._validate_partition_mapping(_dataset_update(command), exceptions)

    assert [exc.field_name for exc in exceptions] == ["partition_column"]


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_an_override_entry_ignores_a_stale_id(mocker: MockerFixture) -> None:
    """
    `override_columns` never matches on the payload's `id`: a renamed column
    is inserted fresh, so the expression stored under that `id` does not follow.
    """
    command = _mapping_command(
        mocker,
        "unix_timestamp(:value)",
        partition_expression="{{ 'dt_' ~ 'epoch' }}",
    )
    command.override_columns = True
    _, partition_column = cast(Any, command._model).columns
    partition_column.id = 2
    command._properties = {
        "partition_column": "dt_renamed",
        "columns": [
            {
                "column_name": "event_time",
                "partition_value_transform": "unix_timestamp(:value)",
            },
            {"id": 2, "column_name": "dt_renamed"},
        ],
    }

    exceptions: list[ValidationError] = []
    command._validate_partition_mapping(_dataset_update(command), exceptions)

    assert exceptions == []


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_an_explicit_null_expression_clears_the_stored_template(
    mocker: MockerFixture,
) -> None:
    """An explicit `None` is a clear, so the stored Jinja no longer counts."""
    command = _mapping_command(
        mocker,
        "unix_timestamp(:value)",
        partition_expression="{{ 'dt_' ~ 'epoch' }}",
    )
    mapped_column, partition_column = cast(Any, command._model).columns
    mapped_column.id = 1
    partition_column.id = 2
    command._properties = {
        "columns": [
            {"id": 1, "column_name": "event_time"},
            {"id": 2, "column_name": "dt_epoch", "expression": None},
        ]
    }

    exceptions: list[ValidationError] = []
    command._validate_partition_mapping(_dataset_update(command), exceptions)

    assert exceptions == []


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_an_untemplated_calculated_partition_column_still_saves(
    mocker: MockerFixture,
) -> None:
    command = _mapping_command(
        mocker, "unix_timestamp(:value)", partition_expression="CAST(dt AS BIGINT)"
    )

    exceptions: list[ValidationError] = []
    command._validate_partition_mapping(_dataset_update(command), exceptions)

    assert exceptions == []


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_a_dangling_mapping_on_an_unsupported_engine_does_not_block_the_save(
    mocker: MockerFixture,
) -> None:
    """
    On an engine without `supports_partition_filter_mapping` the editor hides
    the mapping controls but still sends the stored `partition_column` back.
    A mapping kept from before the engine gate, whose partition column a sync
    has since removed, must not 422 every save: the owner has no control left
    to clear it, and the query path ignores the mapping anyway.
    """
    mocker.patch("superset.commands.dataset.update.validate_stored_expression")
    command = _mapping_command(
        mocker, "unix_timestamp(:value)", supports_partition_filter_mapping=False
    )
    command._properties["columns"] = [{"column_name": "event_time"}]
    command._properties["partition_column"] = "dt_epoch"

    exceptions: list[ValidationError] = []
    command._validate_partition_mapping(_dataset_update(command), exceptions)

    assert exceptions == []


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_the_same_dangling_mapping_is_rejected_on_a_supported_engine(
    mocker: MockerFixture,
) -> None:
    """Where the editor shows the controls, the owner can fix it, so it blocks."""
    mocker.patch("superset.commands.dataset.update.validate_stored_expression")
    command = _mapping_command(
        mocker, "unix_timestamp(:value)", supports_partition_filter_mapping=True
    )
    command._properties["columns"] = [{"column_name": "event_time"}]
    command._properties["partition_column"] = "dt_epoch"

    exceptions: list[ValidationError] = []
    command._validate_partition_mapping(_dataset_update(command), exceptions)

    assert [exc.field_name for exc in exceptions] == ["partition_column"]


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_a_jinja_transform_is_rejected_on_an_unsupported_engine_too(
    mocker: MockerFixture,
) -> None:
    """
    Only the column references are relaxed off the engine gate. The engine
    belongs to the database connection and can change without a dataset save,
    so a transform let through here could become live without being vetted.
    """
    mocker.patch("superset.commands.dataset.update.validate_stored_expression")
    command = _mapping_command(
        mocker, "unix_timestamp(:value)", supports_partition_filter_mapping=False
    )
    command._properties["columns"] = [
        {
            "column_name": "event_time",
            "partition_value_transform": "unix_timestamp({{ current_user_id() }})",
        },
        {"column_name": "dt_epoch"},
    ]

    exceptions: list[ValidationError] = []
    command._validate_partition_mapping(_dataset_update(command), exceptions)

    assert [exc.field_name for exc in exceptions] == ["partition_value_transform"]


@pytest.mark.parametrize(
    "stored, requested, field_names",
    [
        (None, "Last week", []),
        (None, "Last dya", ["extra"]),
        ("Last week", "Last dya", ["extra"]),
        # An unchanged value is not checked again.
        ("Last dya", "Last dya", []),
    ],
)
def test_update_dataset_validates_a_new_default_time_filter(
    stored: str | None, requested: str, field_names: list[str]
) -> None:
    """Only a new or changed default time filter is validated."""
    command = UpdateDatasetCommand(
        1, {"extra": json.dumps({"default_time_filter": requested})}
    )
    command._model = MagicMock(extra=json.dumps({"default_time_filter": stored}))

    exceptions: list[ValidationError] = []
    command._validate_default_time_filter(_dataset_update(command), exceptions)

    assert [exc.field_name for exc in exceptions] == field_names


def _dttm_marker_command(
    mocker: MockerFixture,
    properties: dict[str, Any],
    *,
    stored_main_dttm_col: str | None = "event_time",
    stored_extra: dict[str, Any] | None = None,
) -> UpdateDatasetCommand:
    mock_dataset = mocker.MagicMock(is_managed_externally=False)
    mock_dataset.main_dttm_col = stored_main_dttm_col
    mock_dataset.extra_dict = stored_extra or {}
    command = UpdateDatasetCommand(1, properties)
    command._model = mock_dataset
    return command


def test_clearing_the_default_datetime_column_marks_the_stored_extra(
    mocker: MockerFixture,
) -> None:
    """A clear with no `extra` in the request merges into the stored one."""
    stored_extra = {"warning_markdown": "careful"}
    command = _dttm_marker_command(
        mocker, {"main_dttm_col": None}, stored_extra=stored_extra
    )

    update = _dataset_update(command)
    command._mark_cleared_main_dttm_col(update)

    assert json.loads(update.properties["extra"]) == {
        "warning_markdown": "careful",
        MAIN_DTTM_COL_CLEARED_KEY: True,
    }
    assert stored_extra == {"warning_markdown": "careful"}


def test_clearing_the_default_datetime_column_keeps_the_requested_extra(
    mocker: MockerFixture,
) -> None:
    """The `extra` the request sends wins over the stored one, keys and all."""
    command = _dttm_marker_command(
        mocker,
        {"main_dttm_col": None, "extra": json.dumps({"certified_by": "Ana"})},
        stored_extra={"warning_markdown": "stale"},
    )

    update = _dataset_update(command)
    command._mark_cleared_main_dttm_col(update)

    assert json.loads(update.properties["extra"]) == {
        "certified_by": "Ana",
        MAIN_DTTM_COL_CLEARED_KEY: True,
    }


@pytest.mark.parametrize("echo_extra", [False, True])
def test_setting_the_default_datetime_column_again_removes_the_marker(
    mocker: MockerFixture,
    echo_extra: bool,
) -> None:
    """Whether the request echoes the stored `extra` back or leaves it out."""
    stored_extra = {"certified_by": "Ana", MAIN_DTTM_COL_CLEARED_KEY: True}
    properties: dict[str, Any] = {"main_dttm_col": "event_time"}
    if echo_extra:
        properties["extra"] = json.dumps(stored_extra)
    command = _dttm_marker_command(
        mocker,
        properties,
        stored_main_dttm_col=None,
        stored_extra=stored_extra,
    )

    update = _dataset_update(command)
    command._mark_cleared_main_dttm_col(update)

    assert json.loads(update.properties["extra"]) == {"certified_by": "Ana"}


@pytest.mark.parametrize(
    ("properties", "stored_main_dttm_col"),
    [
        # The editor echoes a default that was never set: nothing was cleared.
        ({"main_dttm_col": None}, None),
        # A column set while no marker exists: nothing to remove.
        ({"main_dttm_col": "event_time"}, None),
        # The request doesn't touch the default at all.
        ({"description": "new"}, "event_time"),
    ],
)
def test_the_marker_is_left_alone_without_an_explicit_clear(
    mocker: MockerFixture,
    properties: dict[str, Any],
    stored_main_dttm_col: str | None,
) -> None:
    command = _dttm_marker_command(
        mocker, properties, stored_main_dttm_col=stored_main_dttm_col
    )

    update = _dataset_update(command)
    command._mark_cleared_main_dttm_col(update)

    assert "extra" not in update.properties


def test_an_unparseable_requested_extra_is_not_overwritten(
    mocker: MockerFixture,
) -> None:
    command = _dttm_marker_command(mocker, {"main_dttm_col": None, "extra": "not json"})

    update = _dataset_update(command)
    command._mark_cleared_main_dttm_col(update)

    assert update.properties["extra"] == "not json"


def test_clearing_over_null_keeps_the_marker_when_the_request_replaces_extra(
    mocker: MockerFixture,
) -> None:
    """
    An API client that re-sends `main_dttm_col: null` on an already cleared
    dataset, with its own `extra`, keeps the clear: otherwise the next sync
    would pick a date column again.
    """
    command = _dttm_marker_command(
        mocker,
        {"main_dttm_col": None, "extra": json.dumps({"certified_by": "Ana"})},
        stored_main_dttm_col=None,
        stored_extra={MAIN_DTTM_COL_CLEARED_KEY: True},
    )

    update = _dataset_update(command)
    command._mark_cleared_main_dttm_col(update)

    assert json.loads(update.properties["extra"]) == {
        "certified_by": "Ana",
        MAIN_DTTM_COL_CLEARED_KEY: True,
    }


@pytest.mark.parametrize("stored_extra", ["null", "42", "[]"])
def test_clearing_with_a_non_object_stored_extra_does_not_raise(
    stored_extra: str,
) -> None:
    command = UpdateDatasetCommand(1, {"main_dttm_col": None})
    command._model = SqlaTable(
        table_name="web_events", main_dttm_col="event_time", extra=stored_extra
    )

    update = _dataset_update(command)
    command._mark_cleared_main_dttm_col(update)

    assert json.loads(update.properties["extra"]) == {MAIN_DTTM_COL_CLEARED_KEY: True}


def test_an_extra_only_request_keeps_the_marker(mocker: MockerFixture) -> None:
    command = _dttm_marker_command(
        mocker,
        {"extra": json.dumps({"certified_by": "Ana"})},
        stored_main_dttm_col=None,
        stored_extra={MAIN_DTTM_COL_CLEARED_KEY: True},
    )

    update = _dataset_update(command)
    command._mark_cleared_main_dttm_col(update)

    assert json.loads(update.properties["extra"]) == {
        "certified_by": "Ana",
        MAIN_DTTM_COL_CLEARED_KEY: True,
    }


def test_an_extra_only_request_does_not_mark_a_never_set_column(
    mocker: MockerFixture,
) -> None:
    extra = json.dumps({"certified_by": "Ana"})
    command = _dttm_marker_command(mocker, {"extra": extra}, stored_main_dttm_col=None)

    update = _dataset_update(command)
    command._mark_cleared_main_dttm_col(update)

    assert update.properties["extra"] == extra


def test_an_extra_only_request_leaves_a_set_column_unmarked(
    mocker: MockerFixture,
) -> None:
    """The common case: the dataset has a datetime column and keeps it."""
    extra = json.dumps({"certified_by": "Ana"})
    command = _dttm_marker_command(mocker, {"extra": extra})

    update = _dataset_update(command)
    command._mark_cleared_main_dttm_col(update)

    assert update.properties["extra"] == extra


@pytest.mark.parametrize("extra", ["{oops", "null", "[]"])
def test_losing_the_marker_to_an_unusable_extra_is_logged(
    mocker: MockerFixture,
    caplog: pytest.LogCaptureFixture,
    extra: str,
) -> None:
    """An `extra` that isn't a JSON object can't hold the marker."""
    command = _dttm_marker_command(
        mocker,
        {"extra": extra},
        stored_main_dttm_col=None,
        stored_extra={MAIN_DTTM_COL_CLEARED_KEY: True},
    )

    update = _dataset_update(command)
    with caplog.at_level(logging.WARNING, logger="superset.commands.dataset.update"):
        command._mark_cleared_main_dttm_col(update)

    assert update.properties["extra"] == extra
    assert "is not a JSON object" in caplog.text


def test_an_unusable_extra_is_not_logged_when_the_column_is_set(
    mocker: MockerFixture,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """There is no clear to lose, so nothing to warn about."""
    command = _dttm_marker_command(mocker, {"extra": "{oops"})

    update = _dataset_update(command)
    with caplog.at_level(logging.WARNING, logger="superset.commands.dataset.update"):
        command._mark_cleared_main_dttm_col(update)

    assert update.properties["extra"] == "{oops"
    assert not caplog.records


_TEST_FOLDER_UUIDS = {
    "col1_uuid": "11111111-1111-1111-1111-111111111111",
    "col2_uuid": "22222222-2222-2222-2222-222222222222",
    "metric1_uuid": "33333333-3333-3333-3333-333333333333",
    "folder_uuid": "44444444-4444-4444-4444-444444444444",
}


def _folders_command(
    mocker: MockerFixture,
    data: dict[str, Any],
    *,
    override_columns: bool = False,
    preserve_existing_columns: bool = False,
    preserve_existing_metrics: bool = False,
    delete_metric_ids: set[int] | None = None,
) -> UpdateDatasetCommand:
    from uuid import UUID

    col1_uuid = UUID(_TEST_FOLDER_UUIDS["col1_uuid"])
    col2_uuid = UUID(_TEST_FOLDER_UUIDS["col2_uuid"])
    metric1_uuid = UUID(_TEST_FOLDER_UUIDS["metric1_uuid"])

    mock_database = mocker.MagicMock(id=1, backend="sqlite", allow_multi_catalog=False)
    mock_database.get_default_catalog.return_value = None

    col1 = mocker.MagicMock(
        id=1,
        column_name="ds",
        uuid=col1_uuid,
        expression=None,
        python_date_format=None,
        partition_value_transform=None,
    )
    col2 = mocker.MagicMock(
        id=2,
        column_name="amount",
        uuid=col2_uuid,
        expression=None,
        python_date_format=None,
        partition_value_transform=None,
    )
    metric1 = mocker.MagicMock(
        id=10,
        metric_name="count",
        uuid=metric1_uuid,
        expression="COUNT(*)",
    )
    mock_model = mocker.MagicMock(
        id=1,
        is_managed_externally=False,
        database=mock_database,
        catalog=None,
        schema=None,
        table_name="events",
        sql=None,
        template_params=None,
        editors=[],
        partition_column=None,
        main_dttm_col=None,
        columns=[col1, col2],
        metrics=[metric1],
    )

    mock_dao = mocker.patch("superset.commands.dataset.update.DatasetDAO")
    mock_dao.find_by_id.return_value = mock_model
    mock_dao.get_database_by_id.return_value = mock_database
    mock_dao.validate_update_uniqueness.return_value = True
    mock_dao.validate_metrics_exist.return_value = True
    mocker.patch(
        "superset.commands.dataset.update.security_manager.raise_for_editorship"
    )
    mocker.patch("superset.commands.utils.security_manager.is_admin", return_value=True)

    return UpdateDatasetCommand(
        1,
        data,
        override_columns=override_columns,
        preserve_existing_columns=preserve_existing_columns,
        preserve_existing_metrics=preserve_existing_metrics,
        delete_metric_ids=delete_metric_ids,
    )


@with_feature_flags(DATASET_FOLDERS=True)
def test_validate_folders_preserve_existing_columns_keeps_stored_uuids(
    mocker: MockerFixture,
) -> None:
    """Preserved columns omitted from payload retain their UUIDs in folders."""
    from uuid import UUID

    command = _folders_command(
        mocker,
        {
            "columns": [
                {
                    "id": 1,
                    "column_name": "ds",
                    "uuid": UUID(_TEST_FOLDER_UUIDS["col1_uuid"]),
                },
            ],
            "folders": [
                {
                    "uuid": _TEST_FOLDER_UUIDS["folder_uuid"],
                    "type": "folder",
                    "name": "Metrics & Columns",
                    "children": [
                        {"type": "column", "uuid": _TEST_FOLDER_UUIDS["col2_uuid"]},
                    ],
                }
            ],
        },
        preserve_existing_columns=True,
    )
    command.validate()


@with_feature_flags(DATASET_FOLDERS=True)
@pytest.mark.parametrize("uuid_payload", [{}])
def test_validate_folders_existing_items_without_uuid_resolve_from_model(
    mocker: MockerFixture,
    uuid_payload: dict[str, Any],
) -> None:
    """Columns/metrics updated by id without uuid keep stored UUIDs in folders."""
    command = _folders_command(
        mocker,
        {
            "columns": [
                {"id": 1, "column_name": "ds", **uuid_payload},
                {"id": 2, "column_name": "amount", "verbose_name": "Amount"},
            ],
            "metrics": [
                {
                    "id": 10,
                    "metric_name": "count",
                    "expression": "COUNT(*)",
                    **uuid_payload,
                }
            ],
            "folders": [
                {
                    "uuid": _TEST_FOLDER_UUIDS["folder_uuid"],
                    "type": "folder",
                    "name": "F",
                    "children": [
                        {"type": "column", "uuid": _TEST_FOLDER_UUIDS["col2_uuid"]},
                        {"type": "metric", "uuid": _TEST_FOLDER_UUIDS["metric1_uuid"]},
                    ],
                }
            ],
        },
    )
    command.validate()


@with_feature_flags(DATASET_FOLDERS=True)
def test_validate_folders_preserve_existing_metrics_keeps_stored_uuids(
    mocker: MockerFixture,
) -> None:
    """Additive metric updates retain existing metric UUIDs during folder validation."""
    from uuid import UUID

    new_metric_uuid = UUID("55555555-5555-5555-5555-555555555555")
    command = _folders_command(
        mocker,
        {
            "metrics": [
                {
                    "metric_name": "total_amount",
                    "expression": "SUM(amount)",
                    "uuid": new_metric_uuid,
                }
            ],
            "folders": [
                {
                    "uuid": _TEST_FOLDER_UUIDS["folder_uuid"],
                    "type": "folder",
                    "name": "F",
                    "children": [
                        {"type": "metric", "uuid": _TEST_FOLDER_UUIDS["metric1_uuid"]},
                        {"type": "metric", "uuid": str(new_metric_uuid)},
                    ],
                }
            ],
        },
        preserve_existing_metrics=True,
    )
    command.validate()


@with_feature_flags(DATASET_FOLDERS=True)
def test_validate_folders_override_columns_resolves_by_column_name(
    mocker: MockerFixture,
) -> None:
    """override_columns=True resolves column_name matches and rejects deletions."""
    command = _folders_command(
        mocker,
        {
            "columns": [{"column_name": "ds"}],
            "folders": [
                {
                    "uuid": _TEST_FOLDER_UUIDS["folder_uuid"],
                    "type": "folder",
                    "name": "F",
                    "children": [
                        {"type": "column", "uuid": _TEST_FOLDER_UUIDS["col1_uuid"]},
                    ],
                }
            ],
        },
        override_columns=True,
    )
    command.validate()

    bad_command = _folders_command(
        mocker,
        {
            "columns": [{"column_name": "ds"}],
            "folders": [
                {
                    "uuid": _TEST_FOLDER_UUIDS["folder_uuid"],
                    "type": "folder",
                    "name": "F",
                    "children": [
                        {"type": "column", "uuid": _TEST_FOLDER_UUIDS["col2_uuid"]},
                    ],
                }
            ],
        },
        override_columns=True,
    )
    with pytest.raises(DatasetInvalidError) as excinfo:
        bad_command.validate()
    assert f"Invalid UUID: {_TEST_FOLDER_UUIDS['col2_uuid']}" in str(
        excinfo.value._exceptions[0]
    )


@with_feature_flags(DATASET_FOLDERS=True)
def test_validate_folders_rejects_omitted_deleted_column_or_metric_uuid(
    mocker: MockerFixture,
) -> None:
    """Replacing columns/metrics without preserve_existing rejects deleted UUIDs."""
    from uuid import UUID

    command = _folders_command(
        mocker,
        {
            "columns": [
                {
                    "id": 1,
                    "column_name": "ds",
                    "uuid": UUID(_TEST_FOLDER_UUIDS["col1_uuid"]),
                }
            ],
            "metrics": [
                {
                    "id": 10,
                    "metric_name": "count",
                    "expression": "COUNT(*)",
                    "uuid": UUID(_TEST_FOLDER_UUIDS["metric1_uuid"]),
                }
            ],
            "folders": [
                {
                    "uuid": _TEST_FOLDER_UUIDS["folder_uuid"],
                    "type": "folder",
                    "name": "F",
                    "children": [
                        {"type": "column", "uuid": _TEST_FOLDER_UUIDS["col2_uuid"]},
                    ],
                }
            ],
        },
    )
    with pytest.raises(DatasetInvalidError) as excinfo:
        command.validate()
    assert f"Invalid UUID: {_TEST_FOLDER_UUIDS['col2_uuid']}" in str(
        excinfo.value._exceptions[0]
    )


@with_feature_flags(DATASET_FOLDERS=True)
def test_validate_folders_rejects_deleted_metric_ids(
    mocker: MockerFixture,
) -> None:
    """Explicitly deleted metrics cannot remain referenced by folders."""
    command = _folders_command(
        mocker,
        {
            "folders": [
                {
                    "uuid": _TEST_FOLDER_UUIDS["folder_uuid"],
                    "type": "folder",
                    "name": "F",
                    "children": [
                        {"type": "metric", "uuid": _TEST_FOLDER_UUIDS["metric1_uuid"]},
                    ],
                }
            ],
        },
        delete_metric_ids={10},
    )
    with pytest.raises(DatasetInvalidError) as excinfo:
        command.validate()
    assert f"Invalid UUID: {_TEST_FOLDER_UUIDS['metric1_uuid']}" in str(
        excinfo.value._exceptions[0]
    )


@with_feature_flags(DATASET_FOLDERS=True)
def test_validate_folders_preserve_existing_metrics_replaces_uuid(
    mocker: MockerFixture,
) -> None:
    """Replaced metric UUIDs make the new UUID valid and invalidate the old UUID."""
    from uuid import UUID

    new_uuid = UUID("66666666-6666-6666-6666-666666666666")
    metrics_payload = [
        {
            "id": 10,
            "metric_name": "count",
            "expression": "COUNT(*)",
            "uuid": new_uuid,
        }
    ]
    valid_command = _folders_command(
        mocker,
        {
            "metrics": metrics_payload,
            "folders": [
                {
                    "uuid": _TEST_FOLDER_UUIDS["folder_uuid"],
                    "type": "folder",
                    "name": "F",
                    "children": [{"type": "metric", "uuid": str(new_uuid)}],
                }
            ],
        },
        preserve_existing_metrics=True,
    )
    valid_command.validate()

    stale_command = _folders_command(
        mocker,
        {
            "metrics": metrics_payload,
            "folders": [
                {
                    "uuid": _TEST_FOLDER_UUIDS["folder_uuid"],
                    "type": "folder",
                    "name": "F",
                    "children": [
                        {
                            "type": "metric",
                            "uuid": _TEST_FOLDER_UUIDS["metric1_uuid"],
                        }
                    ],
                }
            ],
        },
        preserve_existing_metrics=True,
    )
    with pytest.raises(DatasetInvalidError) as excinfo:
        stale_command.validate()
    assert f"Invalid UUID: {_TEST_FOLDER_UUIDS['metric1_uuid']}" in str(
        excinfo.value._exceptions[0]
    )


@with_feature_flags(DATASET_FOLDERS=True)
def test_validate_folders_preserve_existing_columns_replaces_uuid(
    mocker: MockerFixture,
) -> None:
    """Replaced column UUIDs keep untouched column UUIDs but reject the old UUID."""
    from uuid import UUID

    new_uuid = UUID("77777777-7777-7777-7777-777777777777")
    columns_payload = [{"id": 1, "column_name": "ds", "uuid": new_uuid}]
    valid_command = _folders_command(
        mocker,
        {
            "columns": columns_payload,
            "folders": [
                {
                    "uuid": _TEST_FOLDER_UUIDS["folder_uuid"],
                    "type": "folder",
                    "name": "F",
                    "children": [
                        {"type": "column", "uuid": str(new_uuid)},
                        {"type": "column", "uuid": _TEST_FOLDER_UUIDS["col2_uuid"]},
                    ],
                }
            ],
        },
        preserve_existing_columns=True,
    )
    valid_command.validate()

    stale_command = _folders_command(
        mocker,
        {
            "columns": columns_payload,
            "folders": [
                {
                    "uuid": _TEST_FOLDER_UUIDS["folder_uuid"],
                    "type": "folder",
                    "name": "F",
                    "children": [
                        {"type": "column", "uuid": _TEST_FOLDER_UUIDS["col1_uuid"]}
                    ],
                }
            ],
        },
        preserve_existing_columns=True,
    )
    with pytest.raises(DatasetInvalidError) as excinfo:
        stale_command.validate()
    assert f"Invalid UUID: {_TEST_FOLDER_UUIDS['col1_uuid']}" in str(
        excinfo.value._exceptions[0]
    )


@with_feature_flags(DATASET_FOLDERS=True)
def test_validate_folders_rejects_uuid_cleared_to_none(
    mocker: MockerFixture,
) -> None:
    """An explicit uuid=None clears the stored UUID, so folders can't keep it."""
    command = _folders_command(
        mocker,
        {
            "columns": [
                {"id": 1, "column_name": "ds", "uuid": None},
                {"id": 2, "column_name": "amount"},
            ],
            "folders": [
                {
                    "uuid": _TEST_FOLDER_UUIDS["folder_uuid"],
                    "type": "folder",
                    "name": "F",
                    "children": [
                        {"type": "column", "uuid": _TEST_FOLDER_UUIDS["col1_uuid"]},
                    ],
                }
            ],
        },
    )
    with pytest.raises(DatasetInvalidError) as excinfo:
        command.validate()
    assert f"Invalid UUID: {_TEST_FOLDER_UUIDS['col1_uuid']}" in str(
        excinfo.value._exceptions[0]
    )
