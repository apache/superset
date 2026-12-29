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
from unittest.mock import Mock, patch
from uuid import uuid4

import pytest
from flask import Flask
from marshmallow import ValidationError

from superset.commands.dataset.bulk_create import BulkCreateDatasetsCommand
from superset.commands.dataset.exceptions import (
    DatasetDataAccessIsNotAllowed,
    DatasetExistsValidationError,
    DatasetInvalidError,
    TableNotFoundValidationError,
)
from superset.datasets.schemas import DatasetBulkCreateSchema
from superset.db_engine_specs.exceptions import (
    SupersetDBAPIConnectionError,
    SupersetDBAPIDatabaseError,
    SupersetDBAPIOperationalError,
)
from superset.errors import ErrorLevel, SupersetErrorType
from superset.exceptions import SupersetTimeoutException
from superset.sql.parse import Table


@pytest.mark.parametrize(
    "tables",
    [
        [],
        [{"table_name": ""}],
        [
            {"schema": "public", "table_name": "a"},
            {"schema": "public", "table_name": "a"},
        ],
        [{"table_name": str(i)} for i in range(101)],
    ],
)
def test_bulk_registration_rejects_invalid_selections(
    tables: list[dict[str, str | None]],
) -> None:
    """Reject empty, duplicated, or oversized batches before starting work."""
    with pytest.raises(ValidationError):
        DatasetBulkCreateSchema().load({"database": 1, "tables": tables})


def test_bulk_registration_validate_does_not_change_command_state() -> None:
    """Leave the submitted payload alone when validating."""
    # The schema turns "1" into 1, so storing its output would show up here.
    command = BulkCreateDatasetsCommand(
        {"database": "1", "tables": [{"table_name": "orders"}]}
    )
    command.validate()

    assert command._properties == {
        "database": "1",
        "tables": [{"table_name": "orders"}],
    }


def test_bulk_registration_run_uses_loaded_properties() -> None:
    """Create datasets from the schema output, not the submitted payload."""
    with patch("superset.commands.dataset.bulk_create.CreateDatasetCommand") as create:
        create.return_value.run.return_value = Mock(uuid=uuid4())
        BulkCreateDatasetsCommand(
            {"database": "1", "tables": [{"table_name": "orders"}]}
        ).run()

    assert create.call_args.args[0]["database"] == 1


def test_bulk_registration_run_rejects_invalid_payload() -> None:
    """Validate in run() even when validate() was not called first."""
    with patch("superset.commands.dataset.bulk_create.CreateDatasetCommand") as create:
        with pytest.raises(ValidationError):
            BulkCreateDatasetsCommand({"database": 1, "tables": []}).run()

    create.assert_not_called()


def test_bulk_registration_handles_mixed_results() -> None:
    """Continue after validation failures and skip only authorized duplicates."""
    created_uuid = uuid4()
    existing = DatasetExistsValidationError(Table("existing", "public"))
    denied = DatasetDataAccessIsNotAllowed("Access denied")
    with patch("superset.commands.dataset.bulk_create.CreateDatasetCommand") as create:
        create.return_value.run.side_effect = [
            Mock(uuid=created_uuid),
            DatasetInvalidError(exceptions=[existing]),
            DatasetInvalidError(exceptions=[existing, denied]),
            DatasetInvalidError(
                exceptions=[TableNotFoundValidationError(Table("missing", "sales"))]
            ),
            Mock(uuid=uuid4()),
        ]
        results = BulkCreateDatasetsCommand(
            {
                "database": 1,
                "catalog": "warehouse",
                "tables": [
                    {"schema": "public", "table_name": "new"},
                    {"schema": "public", "table_name": "existing"},
                    {"schema": "public", "table_name": "denied"},
                    {"schema": "sales", "table_name": "missing"},
                    {"schema": "sales", "table_name": "new"},
                ],
            }
        ).run()

    assert [result["status"] for result in results] == [
        "created",
        "skipped",
        "failed",
        "failed",
        "created",
    ]
    assert results[0]["schema"] == "public"
    assert results[0]["uuid"] == str(created_uuid)
    assert "Access denied" in results[2]["message"]
    assert results[1]["uuid"] is None
    assert results[4]["schema"] == "sales"
    assert create.call_args_list[0].args[0] == {
        "database": 1,
        "catalog": "warehouse",
        "schema": "public",
        "table_name": "new",
    }
    assert create.call_args_list[4].args[0] == {
        "database": 1,
        "catalog": "warehouse",
        "schema": "sales",
        "table_name": "new",
    }


def test_bulk_registration_does_not_expose_internal_errors() -> None:
    """Keep internal errors private and continue processing subsequent tables."""
    with patch("superset.commands.dataset.bulk_create.CreateDatasetCommand") as create:
        create.return_value.run.side_effect = [
            RuntimeError("private connection details"),
            Mock(uuid=uuid4()),
        ]
        results = BulkCreateDatasetsCommand(
            {
                "database": 1,
                "tables": [{"table_name": "bad"}, {"table_name": "good"}],
            }
        ).run()
    assert [result["status"] for result in results] == ["failed", "created"]
    assert "private" not in results[0]["message"]


def test_bulk_registration_commits_each_table_independently() -> None:
    """A failed command rolls back its own work while later tables still commit."""
    from superset.exceptions import SupersetException

    datasets = [Mock(uuid=uuid4()) for _ in range(3)]
    datasets[1].fetch_metadata.side_effect = SupersetException("metadata failed")
    with (
        Flask(__name__).app_context(),
        patch(
            "superset.commands.dataset.create."
            "CreateDatasetCommand._validated_properties",
            return_value={},
        ),
        patch(
            "superset.commands.dataset.create.DatasetDAO.create", side_effect=datasets
        ),
        patch("superset.db.session") as session,
    ):
        results = BulkCreateDatasetsCommand(
            {
                "database": 1,
                "tables": [
                    {"table_name": "first"},
                    {"table_name": "bad"},
                    {"table_name": "last"},
                ],
            }
        ).run()
        assert session.commit.call_count == 2
        assert session.rollback.call_count == 1
    assert [result["status"] for result in results] == ["created", "failed", "created"]


def test_bulk_registration_propagates_oauth2_redirect_error() -> None:
    """Propagate OAuth2RedirectError so the client can start authentication."""
    from superset.exceptions import OAuth2RedirectError

    oauth_error = OAuth2RedirectError(
        url="https://accounts.example.com/auth",
        tab_id="tab-123",
        redirect_uri="https://superset.example.com/oauth2",
    )
    with patch("superset.commands.dataset.bulk_create.CreateDatasetCommand") as create:
        create.return_value.run.side_effect = oauth_error
        with pytest.raises(OAuth2RedirectError) as exc_info:
            BulkCreateDatasetsCommand(
                {"database": 1, "tables": [{"table_name": "orders"}]}
            ).run()

    assert exc_info.value is oauth_error


def test_bulk_registration_surfaces_soft_deleted_twin_message() -> None:
    """Surface restore-or-delete guidance when a soft-deleted twin dataset exists."""
    from superset.commands.dataset.exceptions import DatasetSoftDeletedTwinExistsError

    twin_error = DatasetSoftDeletedTwinExistsError(
        dataset_uuid="00000000-0000-0000-0000-000000000001",
        dataset_name="archived_orders",
    )
    with patch("superset.commands.dataset.bulk_create.CreateDatasetCommand") as create:
        create.return_value.run.side_effect = twin_error
        results = BulkCreateDatasetsCommand(
            {"database": 1, "tables": [{"table_name": "archived_orders"}]}
        ).run()

    assert results == [
        {
            "schema": None,
            "table_name": "archived_orders",
            "status": "failed",
            "uuid": None,
            "message": str(twin_error.message),
        }
    ]


@pytest.mark.parametrize(
    "error",
    [
        SupersetTimeoutException(
            error_type=SupersetErrorType.BACKEND_TIMEOUT_ERROR,
            message="timed out",
            level=ErrorLevel.ERROR,
        ),
        SupersetDBAPIConnectionError("unreachable"),
        SupersetDBAPIOperationalError("operational"),
        SupersetDBAPIDatabaseError("database"),
    ],
)
def test_bulk_registration_stops_on_database_errors(error: Exception) -> None:
    """Stop the batch on timeouts and connection errors instead of retrying."""
    with patch("superset.commands.dataset.bulk_create.CreateDatasetCommand") as create:
        create.return_value.run.side_effect = [error, Mock(uuid=uuid4())]
        with pytest.raises(type(error)) as exc_info:
            BulkCreateDatasetsCommand(
                {
                    "database": 1,
                    "tables": [{"table_name": "first"}, {"table_name": "second"}],
                }
            ).run()

    assert exc_info.value is error
    assert create.return_value.run.call_count == 1
