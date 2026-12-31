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
from unittest.mock import Mock, patch

import pytest
from marshmallow import ValidationError
from pytest_mock import MockerFixture

from superset.commands.dataset.create import CreateDatasetCommand
from superset.commands.dataset.exceptions import (
    DatasetInvalidError,
    DatasetSqlRenderValidationError,
    TemplateParamsInvalidValidationError,
)
from superset.db_engine_specs.exceptions import SupersetDBAPIConnectionError
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import (
    OAuth2RedirectError,
    SupersetGenericDBErrorException,
    SupersetParseError,
    SupersetTimeoutException,
)
from superset.models.core import Database
from superset.sql.parse import Table
from tests.unit_tests.conftest import with_feature_flags


def _skip_validation(command: CreateDatasetCommand) -> dict[str, Any]:
    """``run`` tests that stub normalization still receive the submitted payload."""
    return command._properties  # noqa: SLF001


def _validate_virtual_dataset(
    sql: str,
    engine: str = "postgresql",
    template_params: str | None = None,
) -> dict[str, Any]:
    """Validate a virtual dataset while isolating command dependencies."""
    mock_database = Mock(spec=Database)
    mock_database.id = 1
    mock_database.backend = engine
    mock_database.db_engine_spec.engine = engine
    mock_database.get_default_catalog.return_value = None

    with (
        patch(
            "superset.commands.dataset.create.DatasetDAO.get_database_by_id",
            return_value=mock_database,
        ),
        patch(
            "superset.commands.dataset.create.DatasetDAO.validate_uniqueness",
            return_value=True,
        ),
        patch("superset.commands.dataset.create.security_manager.raise_for_access"),
        patch("superset.commands.dataset.create.populate_subjects"),
    ):
        properties = {
            "database": 1,
            "schema": "information_schema",
            "table_name": "test_virtual_dataset",
            "sql": sql,
        }
        if template_params is not None:
            properties["template_params"] = template_params
        command = CreateDatasetCommand(properties)
        normalized = command._validated_properties()  # noqa: SLF001
        assert command._properties == properties  # noqa: SLF001

    return normalized


def test_create_dataset_schema_derived_from_single_schema_query() -> None:
    """A single explicit query schema replaces the SQL Lab dropdown schema."""
    properties = _validate_virtual_dataset(
        'select * from public."Vehicle Sales"',
    )

    assert properties["schema"] == "public"


def test_create_dataset_keeps_dropdown_schema_when_query_has_no_schema() -> None:
    """An unqualified query keeps the SQL Lab dropdown schema."""
    properties = _validate_virtual_dataset("select * from t")

    assert properties["schema"] == "information_schema"


def test_create_dataset_keeps_dropdown_schema_for_multi_schema_query() -> None:
    """A query spanning multiple explicit schemas keeps the dropdown schema."""
    properties = _validate_virtual_dataset(
        "select * from a.t1 union all select * from b.t2",
    )

    assert properties["schema"] == "information_schema"


def test_create_dataset_keeps_dropdown_schema_for_unqualified_reference() -> None:
    """A mixed qualified and bare query keeps the dropdown schema."""
    properties = _validate_virtual_dataset(
        "select * from public.t1 join t2 on public.t1.id = t2.id",
    )

    assert properties["schema"] == "information_schema"


def test_create_dataset_keeps_dropdown_schema_after_schema_change() -> None:
    """A schema-changing statement prevents static schema derivation."""
    properties = _validate_virtual_dataset("use other; select * from public.t1")

    assert properties["schema"] == "information_schema"


def test_create_dataset_keeps_dropdown_schema_when_sql_is_unparseable() -> None:
    """A parse failure falls back to the SQL Lab dropdown schema."""
    properties = _validate_virtual_dataset("select * from {{ my_schema }}.t")

    assert properties["schema"] == "information_schema"


def test_create_dataset_keeps_dropdown_schema_for_unparseable_statement() -> None:
    """An opaque statement prevents derivation from an incomplete table set."""
    properties = _validate_virtual_dataset(
        "explain select * from hidden.t; select * from public.t1",
    )

    assert properties["schema"] == "information_schema"


def test_create_dataset_keeps_dropdown_schema_for_mutating_query() -> None:
    """A mutating statement keeps the dropdown rather than its source schema."""
    properties = _validate_virtual_dataset(
        "insert into secret.t select * from public.s",
    )

    assert properties["schema"] == "information_schema"


def test_create_dataset_keeps_dropdown_schema_for_multi_catalog_query() -> None:
    """The same schema in different catalogs is not a single location."""
    properties = _validate_virtual_dataset(
        "select * from c1.s.t1 union all select * from c2.s.t2",
    )

    assert properties["schema"] == "information_schema"


def test_create_dataset_keeps_dropdown_schema_for_quoted_schema() -> None:
    """A quoted schema on a case-folding engine prevents unsafe derivation."""
    properties = _validate_virtual_dataset(
        'select * from "public".t1 union all select * from public.t2',
        engine="snowflake",
    )

    assert properties["schema"] == "information_schema"


def test_create_dataset_keeps_dropdown_schema_for_jinja_macro_table() -> None:
    """Partition-macro tables participate in the single-location check."""
    properties = _validate_virtual_dataset(
        "select * from public.t1 where ds = "
        "'{{ presto.latest_partition(\"secret.audit\") }}'",
        engine="presto",
    )

    assert properties["schema"] == "information_schema"


def test_create_dataset_ignores_empty_table_function_reference() -> None:
    """An empty parser artifact does not make a qualified query ambiguous."""
    properties = _validate_virtual_dataset(
        "select * from public.t1 join generate_series(1, 10) on true",
    )

    assert properties["schema"] == "public"


def test_create_dataset_keeps_dropdown_schema_for_template_error() -> None:
    """A Jinja failure in best-effort derivation keeps the dropdown schema."""
    properties = _validate_virtual_dataset("SELECT '{{' AS x FROM public.t")

    assert properties["schema"] == "information_schema"


def test_create_dataset_schema_uses_template_params() -> None:
    """Submitted template parameters determine the derived query schema."""
    properties = _validate_virtual_dataset(
        "select * from {{ source | default('public.t') }}",
        template_params='{"source": "secret.t"}',
    )

    assert properties["schema"] == "secret"


def test_create_dataset_schema_ignores_reserved_template_params() -> None:
    """Reserved processor names are not variables when deriving the schema."""
    properties = _validate_virtual_dataset(
        "{% if removed_filters is defined %}SELECT * FROM decoy.t"
        "{% else %}SELECT * FROM actual.t{% endif %}",
        template_params='{"removed_filters": []}',
    )

    assert properties["schema"] == "actual"


def test_create_dataset_keeps_dropdown_schema_for_show_statement() -> None:
    """A metadata statement has no meaningful virtual-dataset schema."""
    properties = _validate_virtual_dataset(
        "show columns from foo from bar",
        engine="mysql",
    )

    assert properties["schema"] == "information_schema"


def test_create_dataset_normalizes_catalog() -> None:
    """A caller-supplied catalog is stored under the connection's name for it."""
    mock_database = Mock(spec=Database)
    mock_database.id = 1
    mock_database.backend = "snowflake"
    mock_database.db_engine_spec.engine = "snowflake"
    mock_database.get_default_catalog.return_value = "SALES"
    mock_database.allow_multi_catalog = False
    mock_database.normalize_catalog.side_effect = lambda catalog: catalog.upper()

    with (
        patch(
            "superset.commands.dataset.create.DatasetDAO.get_database_by_id",
            return_value=mock_database,
        ),
        patch(
            "superset.commands.dataset.create.DatasetDAO.validate_uniqueness",
            return_value=True,
        ) as validate_uniqueness,
        patch("superset.commands.dataset.create.security_manager.raise_for_access"),
        patch("superset.commands.dataset.create.populate_subjects"),
    ):
        command = CreateDatasetCommand(
            {
                "database": 1,
                "catalog": "sales",
                "schema": "public",
                "table_name": "orders",
            }
        )
        normalized = command._validated_properties()  # noqa: SLF001

    assert command._properties["catalog"] == "sales"  # noqa: SLF001
    assert normalized["catalog"] == "SALES"
    assert validate_uniqueness.call_args.args[1].catalog == "SALES"


def test_create_dataset_derives_catalog_and_schema() -> None:
    """A single three-part reference updates both catalog and schema."""
    properties = _validate_virtual_dataset("select * from prod.sales.orders")

    assert properties["schema"] == "sales"
    assert properties["catalog"] == "prod"


def test_create_dataset_invalid_sql_parse_error() -> None:
    """Test that invalid SQL returns a 4xx error when caught as SupersetParseError."""
    mock_database = Mock(spec=Database)
    mock_database.id = 1
    mock_database.backend = "postgresql"
    mock_database.db_engine_spec.engine = "postgresql"
    mock_database.get_default_catalog.return_value = None

    with patch(
        "superset.commands.dataset.create.DatasetDAO.get_database_by_id",
        return_value=mock_database,
    ):
        with patch(
            "superset.commands.dataset.create.DatasetDAO.validate_uniqueness",
            return_value=True,
        ):
            with patch(
                "superset.commands.dataset.create.security_manager.raise_for_access",
                side_effect=SupersetParseError(
                    sql="SELECT INVALID SQL SYNTAX",
                    engine="postgresql",
                    message="Invalid SQL syntax: unexpected token 'INVALID'",
                ),
            ):
                with patch(
                    "superset.commands.dataset.create.populate_subjects",
                    return_value=[],
                ):
                    command = CreateDatasetCommand(
                        {
                            "database": 1,
                            "table_name": "test_virtual_dataset",
                            "sql": "SELECT INVALID SQL SYNTAX",
                        }
                    )

                    with pytest.raises(DatasetInvalidError) as exc_info:
                        command.validate()

                    # Verify the exception contains the correct validation error
                    validation_errors = exc_info.value._exceptions
                    assert len(validation_errors) == 1
                    assert isinstance(validation_errors[0], ValidationError)
                    assert validation_errors[0].field_name == "sql"
                    assert "Invalid SQL:" in str(validation_errors[0].messages[0])
                    assert "unexpected token 'INVALID'" in str(
                        validation_errors[0].messages[0]
                    )


def test_create_dataset_passes_allow_editorship_false() -> None:
    """
    CreateDatasetCommand must validate the dataset's table binding with
    allow_editorship=False, so editorship of a same-named dataset cannot stand
    in for data access when defining a dataset over a table.
    """
    mock_database = Mock(spec=Database)
    mock_database.id = 1
    mock_database.backend = "postgresql"
    mock_database.db_engine_spec.engine = "postgresql"
    mock_database.get_default_catalog.return_value = None

    with (
        patch(
            "superset.commands.dataset.create.DatasetDAO.get_database_by_id",
            return_value=mock_database,
        ),
        patch(
            "superset.commands.dataset.create.DatasetDAO.validate_uniqueness",
            return_value=True,
        ),
        patch(
            "superset.commands.dataset.create.DatasetDAO.validate_table_exists",
            return_value=True,
        ),
        patch(
            "superset.commands.dataset.create.security_manager.raise_for_access",
        ) as raise_for_access,
        patch(
            "superset.commands.dataset.create.populate_subjects",
            return_value=[],
        ),
    ):
        CreateDatasetCommand(
            {"database": 1, "table_name": "t", "schema": "public"}
        ).validate()

    assert raise_for_access.call_args.kwargs.get("allow_editorship") is False


def test_create_dataset_passes_template_params() -> None:
    """
    A virtual dataset's SQL access check must render with the submitted
    ``template_params`` so a templated ``FROM`` is authorized as the table it
    resolves to, not its ``default()``.
    """
    mock_database = Mock(spec=Database)
    mock_database.id = 1
    mock_database.backend = "postgresql"
    mock_database.db_engine_spec.engine = "postgresql"
    mock_database.get_default_catalog.return_value = None

    with (
        patch(
            "superset.commands.dataset.create.DatasetDAO.get_database_by_id",
            return_value=mock_database,
        ),
        patch(
            "superset.commands.dataset.create.DatasetDAO.validate_uniqueness",
            return_value=True,
        ),
        patch(
            "superset.commands.dataset.create.security_manager.raise_for_access",
        ) as raise_for_access,
        patch(
            "superset.commands.dataset.create.populate_subjects",
            return_value=[],
        ),
    ):
        CreateDatasetCommand(
            {
                "database": 1,
                "table_name": "t",
                "schema": "public",
                "sql": "SELECT * FROM {{ p }}",
                "template_params": '{"p": "private.secret"}',
            }
        ).validate()

    assert raise_for_access.call_args.kwargs.get("template_params") == {
        "p": "private.secret"
    }
    assert raise_for_access.call_args.kwargs.get("allow_editorship") is False


def test_create_dataset_auth_check_drops_reserved_params() -> None:
    """
    The SQL access check renders with the submitted params minus the names the
    template processor takes as its own keyword arguments, so the authorized
    render matches execution (which never exposes them as Jinja variables).
    """
    mock_database = Mock(spec=Database)
    mock_database.id = 1
    mock_database.get_default_catalog.return_value = None
    dao, uniqueness, table_exists, subjects = _patched_create_validation(mock_database)

    with (
        dao,
        uniqueness,
        table_exists,
        subjects,
        patch(
            "superset.commands.dataset.create.security_manager.raise_for_access",
        ) as raise_for_access,
    ):
        CreateDatasetCommand(
            {
                "database": 1,
                "table_name": "t",
                "schema": "public",
                "sql": "SELECT * FROM {{ p }}",
                "template_params": '{"p": "public.ok", "extra_cache_keys": []}',
            }
        ).validate()

    assert raise_for_access.call_args.kwargs.get("template_params") == {
        "p": "public.ok"
    }


def _patched_create_validation(mock_database: Mock) -> tuple[Any, Any, Any, Any]:
    """Patch the DAO/subject lookups around ``CreateDatasetCommand.validate``."""
    return (
        patch(
            "superset.commands.dataset.create.DatasetDAO.get_database_by_id",
            return_value=mock_database,
        ),
        patch(
            "superset.commands.dataset.create.DatasetDAO.validate_uniqueness",
            return_value=True,
        ),
        patch(
            "superset.commands.dataset.create.DatasetDAO.validate_table_exists",
            return_value=True,
        ),
        patch(
            "superset.commands.dataset.create.populate_subjects",
            return_value=[],
        ),
    )


@pytest.mark.parametrize(
    "template_params",
    ["{bad", '"t"', '["t"]', '[["t", "private.secret"]]'],
)
def test_create_dataset_unreadable_template_params_rejected(
    template_params: str,
) -> None:
    """
    A virtual dataset whose params aren't a JSON object fails validation on
    ``template_params`` (a 422) instead of escaping ``validate()`` as a 500,
    and no access decision is made against params execution would read
    differently (a list of pairs still reaches Jinja through ``dict.update``).
    """
    mock_database = Mock(spec=Database)
    mock_database.id = 1
    mock_database.get_default_catalog.return_value = None
    dao, uniqueness, table_exists, subjects = _patched_create_validation(mock_database)

    with (
        dao,
        uniqueness,
        table_exists,
        subjects,
        patch(
            "superset.commands.dataset.create.security_manager.raise_for_access",
        ) as raise_for_access,
        pytest.raises(DatasetInvalidError) as excinfo,
    ):
        CreateDatasetCommand(
            {
                "database": 1,
                "table_name": "t",
                "schema": "public",
                "sql": "SELECT * FROM {{ t | default('public.ok') }}",
                "template_params": template_params,
            }
        ).validate()

    assert any(
        isinstance(exc, TemplateParamsInvalidValidationError)
        for exc in excinfo.value._exceptions
    )
    raise_for_access.assert_not_called()


def test_create_dataset_render_error_is_a_validation_error() -> None:
    """
    SQL that can't be rendered with its params (e.g. ``{{ p + 1 }}`` with
    ``p = "a"``) can't be authorized: the create fails validation on ``sql``
    instead of surfacing a 500.
    """
    mock_database = Mock(spec=Database)
    mock_database.id = 1
    mock_database.get_default_catalog.return_value = None
    dao, uniqueness, table_exists, subjects = _patched_create_validation(mock_database)

    with (
        dao,
        uniqueness,
        table_exists,
        subjects,
        patch(
            "superset.commands.dataset.create.security_manager.raise_for_access",
            side_effect=TypeError('can only concatenate str (not "int") to str'),
        ),
        pytest.raises(DatasetInvalidError) as excinfo,
    ):
        CreateDatasetCommand(
            {
                "database": 1,
                "table_name": "t",
                "schema": "public",
                "sql": "SELECT {{ p + 1 }}",
                "template_params": '{"p": "a"}',
            }
        ).validate()

    assert any(
        isinstance(exc, DatasetSqlRenderValidationError)
        for exc in excinfo.value._exceptions
    )


def test_create_physical_dataset_template_params_not_parsed() -> None:
    """
    A physical dataset's params don't decide which table it reads, so they
    are left unparsed as before and only the table binding is checked.
    """
    mock_database = Mock(spec=Database)
    mock_database.id = 1
    mock_database.get_default_catalog.return_value = None
    dao, uniqueness, table_exists, subjects = _patched_create_validation(mock_database)

    with (
        dao,
        uniqueness,
        table_exists,
        subjects,
        patch(
            "superset.commands.dataset.create.security_manager.raise_for_access",
        ) as raise_for_access,
    ):
        CreateDatasetCommand(
            {
                "database": 1,
                "table_name": "t",
                "schema": "public",
                "template_params": "{bad",
            }
        ).validate()

    raise_for_access.assert_called_once_with(
        database=mock_database,
        table=Table("t", "public", None),
        allow_editorship=False,
    )


def test_create_dataset_valid_sql_with_access_error() -> None:
    """
    Test that security exceptions work correctly
    """
    mock_database = Mock(spec=Database)
    mock_database.id = 1
    mock_database.backend = "postgresql"
    mock_database.db_engine_spec.engine = "postgresql"
    mock_database.get_default_catalog.return_value = None

    from superset.exceptions import SupersetSecurityException

    with patch(
        "superset.commands.dataset.create.DatasetDAO.get_database_by_id",
        return_value=mock_database,
    ):
        with patch(
            "superset.commands.dataset.create.DatasetDAO.validate_uniqueness",
            return_value=True,
        ):
            with patch(
                "superset.commands.dataset.create.security_manager.raise_for_access",
                side_effect=SupersetSecurityException(
                    SupersetError(
                        error_type=SupersetErrorType.DATASOURCE_SECURITY_ACCESS_ERROR,
                        message="User does not have access to table 'secret_table'",
                        level=ErrorLevel.ERROR,
                    )
                ),
            ):
                with patch(
                    "superset.commands.dataset.create.populate_subjects",
                    return_value=[],
                ):
                    command = CreateDatasetCommand(
                        {
                            "database": 1,
                            "table_name": "test_virtual_dataset",
                            "sql": "SELECT * FROM secret_table",
                        }
                    )

                    with pytest.raises(DatasetInvalidError) as exc_info:
                        command.validate()

                    # Verify the security error is handled correctly (existing behavior)
                    validation_errors = exc_info.value._exceptions
                    assert len(validation_errors) == 1
                    # This should be a DatasetDataAccessIsNotAllowed error
                    from superset.commands.dataset.exceptions import (
                        DatasetDataAccessIsNotAllowed,
                    )

                    assert isinstance(
                        validation_errors[0], DatasetDataAccessIsNotAllowed
                    )
                    assert validation_errors[0].field_name == "sql"
                    assert "User does not have access to table 'secret_table'" in str(
                        validation_errors[0].messages[0]
                    )


@patch("superset.commands.dataset.create.security_manager")
def test_create_dataset_physical_table_no_parse_error(
    mock_security_manager: Mock,
) -> None:
    """Test that physical tables (no SQL) don't trigger parsing."""
    mock_database = Mock(spec=Database)
    mock_database.id = 1
    mock_database.get_default_catalog.return_value = None

    with patch(
        "superset.commands.dataset.create.DatasetDAO.get_database_by_id",
        return_value=mock_database,
    ):
        with patch(
            "superset.commands.dataset.create.DatasetDAO.validate_uniqueness",
            return_value=True,
        ):
            with patch(
                "superset.commands.dataset.create.DatasetDAO.validate_table_exists",
                return_value=True,
            ):
                with patch(
                    "superset.commands.dataset.create.populate_subjects",
                    return_value=[],
                ):
                    command = CreateDatasetCommand(
                        {
                            "database": 1,
                            "table_name": "physical_table",
                            # No SQL provided - this is a physical table
                        }
                    )

                    # Should not raise any parsing errors
                    command.validate()


def test_create_dataset_blocked_by_soft_deleted_twin() -> None:
    """An archived duplicate raises a targeted 422 naming the dataset."""
    from superset.commands.dataset.exceptions import (
        DatasetSoftDeletedTwinExistsError,
    )

    mock_database = Mock(spec=Database)
    mock_database.id = 1
    mock_database.get_default_catalog.return_value = None
    twin = Mock()
    twin.uuid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    twin.table_name = "blocked_tbl"

    with patch(
        "superset.commands.dataset.create.DatasetDAO.get_database_by_id",
        return_value=mock_database,
    ):
        with patch(
            "superset.commands.dataset.create.DatasetDAO.validate_uniqueness",
            return_value=False,
        ):
            with patch(
                "superset.commands.dataset.create."
                "DatasetDAO.find_soft_deleted_logical_duplicate",
                return_value=twin,
            ):
                command = CreateDatasetCommand(
                    {"database": 1, "table_name": "blocked_tbl"}
                )
                with pytest.raises(DatasetSoftDeletedTwinExistsError) as exc_info:
                    command.validate()

    message = str(exc_info.value)
    assert "blocked_tbl" in message
    assert "Recently Archived" in message
    assert "restore" in message.lower()
    assert "delete it permanently" in message


def test_create_dataset_generic_exists_error_when_no_twin() -> None:
    """Control: uniqueness failure with no hidden twin keeps the existing
    generic validation-error path."""
    mock_database = Mock(spec=Database)
    mock_database.id = 1
    mock_database.get_default_catalog.return_value = None

    with patch(
        "superset.commands.dataset.create.DatasetDAO.get_database_by_id",
        return_value=mock_database,
    ):
        with patch(
            "superset.commands.dataset.create.DatasetDAO.validate_uniqueness",
            return_value=False,
        ):
            with patch(
                "superset.commands.dataset.create."
                "DatasetDAO.find_soft_deleted_logical_duplicate",
                return_value=None,
            ):
                with patch(
                    "superset.commands.dataset.create.DatasetDAO.validate_table_exists",
                    return_value=True,
                ):
                    with patch(
                        "superset.commands.dataset.create."
                        "security_manager.raise_for_access",
                    ):
                        with patch(
                            "superset.commands.dataset.create.populate_subjects",
                        ):
                            command = CreateDatasetCommand(
                                {"database": 1, "table_name": "existing_tbl"}
                            )
                            with pytest.raises(DatasetInvalidError):
                                command.validate()


def test_create_dataset_metadata_fetch_error_is_structured(
    mocker: MockerFixture,
) -> None:
    """A metadata-fetch failure must surface the engine's own message.

    ``run()`` executes the SQL to introspect columns; the resulting
    ``SupersetGenericDBErrorException`` used to escape as a 500 "Fatal error".
    """
    mocker.patch.object(
        CreateDatasetCommand,
        "_validated_properties",
        autospec=True,
        side_effect=_skip_validation,
    )
    dataset = Mock()
    dataset.fetch_metadata.side_effect = SupersetGenericDBErrorException(
        message="Invalid SQL: Unable to parse: SELECT ...",
    )
    mocker.patch(
        "superset.commands.dataset.create.DatasetDAO.create",
        return_value=dataset,
    )

    command = CreateDatasetCommand(
        {
            "database": 1,
            "table_name": "dataset wrong",
            "sql": "SELECT ...",
        }
    )

    with pytest.raises(DatasetInvalidError) as exc_info:
        command.run()

    validation_errors = exc_info.value._exceptions
    assert len(validation_errors) == 1
    assert validation_errors[0].field_name == "sql"
    assert "Invalid SQL: Unable to parse: SELECT ..." in str(
        validation_errors[0].messages[0]
    )


def test_create_dataset_metadata_fetch_error_physical_table(
    mocker: MockerFixture,
) -> None:
    """The same conversion applies to physical datasets, keyed on ``table``."""
    mocker.patch.object(
        CreateDatasetCommand,
        "_validated_properties",
        autospec=True,
        side_effect=_skip_validation,
    )
    dataset = Mock()
    dataset.fetch_metadata.side_effect = SupersetGenericDBErrorException(
        message="(psycopg2.OperationalError) could not connect to server",
    )
    mocker.patch(
        "superset.commands.dataset.create.DatasetDAO.create",
        return_value=dataset,
    )

    command = CreateDatasetCommand({"database": 1, "table_name": "physical_table"})

    with pytest.raises(DatasetInvalidError) as exc_info:
        command.run()

    validation_errors = exc_info.value._exceptions
    assert validation_errors[0].field_name == "table"
    assert "could not connect to server" in str(validation_errors[0].messages[0])


def test_create_dataset_oauth2_redirect_propagates_unchanged(
    mocker: MockerFixture,
) -> None:
    """OAuth2 redirects must not be flattened into a DatasetInvalidError."""
    mocker.patch.object(
        CreateDatasetCommand,
        "_validated_properties",
        autospec=True,
        side_effect=_skip_validation,
    )
    dataset = Mock()
    oauth2_error = OAuth2RedirectError(
        url="https://example.org/oauth2/authorize",
        tab_id="tab-123",
        redirect_uri="https://superset.example.org/oauth2/redirect",
    )
    dataset.fetch_metadata.side_effect = oauth2_error
    mocker.patch(
        "superset.commands.dataset.create.DatasetDAO.create",
        return_value=dataset,
    )

    command = CreateDatasetCommand(
        {"database": 1, "table_name": "good_dataset", "sql": "SELECT 1 AS a"}
    )

    with pytest.raises(OAuth2RedirectError) as exc_info:
        command.run()

    assert exc_info.value is oauth2_error
    assert exc_info.value.error.extra["url"] == "https://example.org/oauth2/authorize"
    assert exc_info.value.error.extra["tab_id"] == "tab-123"


def test_create_dataset_timeout_propagates_unchanged(
    mocker: MockerFixture,
) -> None:
    """A query timeout is an infra failure, not bad user input: it must not
    be flattened into a 422 DatasetInvalidError on ``table``/``sql``."""
    mocker.patch.object(
        CreateDatasetCommand,
        "_validated_properties",
        autospec=True,
        side_effect=_skip_validation,
    )
    dataset = Mock()
    timeout_error = SupersetTimeoutException(
        error_type=SupersetErrorType.CONNECTION_DATABASE_TIMEOUT,
        message="Connection timed out",
        level=ErrorLevel.ERROR,
    )
    dataset.fetch_metadata.side_effect = timeout_error
    mocker.patch(
        "superset.commands.dataset.create.DatasetDAO.create",
        return_value=dataset,
    )

    command = CreateDatasetCommand({"database": 1, "table_name": "physical_table"})

    with pytest.raises(SupersetTimeoutException) as exc_info:
        command.run()

    assert exc_info.value is timeout_error


def test_create_dataset_connection_error_propagates_unchanged(
    mocker: MockerFixture,
) -> None:
    """An unreachable database must not be reported as an invalid table name."""
    mocker.patch.object(
        CreateDatasetCommand,
        "_validated_properties",
        autospec=True,
        side_effect=_skip_validation,
    )
    dataset = Mock()
    connection_error = SupersetDBAPIConnectionError(
        "could not connect to server: Connection refused"
    )
    dataset.fetch_metadata.side_effect = connection_error
    mocker.patch(
        "superset.commands.dataset.create.DatasetDAO.create",
        return_value=dataset,
    )

    command = CreateDatasetCommand({"database": 1, "table_name": "physical_table"})

    with pytest.raises(SupersetDBAPIConnectionError) as exc_info:
        command.run()

    assert exc_info.value is connection_error


def test_create_dataset_run_succeeds_when_metadata_fetch_works(
    mocker: MockerFixture,
) -> None:
    """Control: the happy path still returns the created dataset."""
    mocker.patch.object(
        CreateDatasetCommand,
        "_validated_properties",
        autospec=True,
        side_effect=_skip_validation,
    )
    dataset = Mock()
    mocker.patch(
        "superset.commands.dataset.create.DatasetDAO.create",
        return_value=dataset,
    )

    command = CreateDatasetCommand(
        {"database": 1, "table_name": "good_dataset", "sql": "SELECT 1 AS a"}
    )

    assert command.run() is dataset
    dataset.fetch_metadata.assert_called_once()


def _create_command_with_mapping(
    partition_column: str | None,
    partition_mapped_column: str | None = None,
) -> dict[str, Any]:
    """Validate a physical dataset carrying a partition mapping."""
    mock_database = Mock(spec=Database)
    mock_database.id = 1
    mock_database.backend = "hive"
    mock_database.db_engine_spec.engine = "hive"
    mock_database.get_default_catalog.return_value = None

    with (
        patch(
            "superset.commands.dataset.create.DatasetDAO.get_database_by_id",
            return_value=mock_database,
        ),
        patch(
            "superset.commands.dataset.create.DatasetDAO.validate_uniqueness",
            return_value=True,
        ),
        patch(
            "superset.commands.dataset.create.DatasetDAO.validate_table_exists",
            return_value=True,
        ),
        patch("superset.commands.dataset.create.security_manager.raise_for_access"),
        patch("superset.commands.dataset.create.populate_subjects"),
    ):
        command = CreateDatasetCommand(
            {
                "database": 1,
                "schema": "default",
                "table_name": "web_events",
                "partition_column": partition_column,
                "partition_mapped_column": partition_mapped_column,
            }
        )
        normalized = command._validated_properties()  # noqa: SLF001
        assert (  # noqa: SLF001
            command._properties["partition_column"] == partition_column
        )

    return normalized


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_create_rejects_a_self_mapping() -> None:
    """
    Update has validated this since the mapping landed and create did not, so
    the same mapping was accepted on POST and rejected on PUT -- and once
    stored, only the editor reported it, which an API-only caller never opens.
    """
    with pytest.raises(DatasetInvalidError) as excinfo:
        _create_command_with_mapping("dt_epoch", "dt_epoch")

    assert [exc.field_name for exc in excinfo.value._exceptions] == ["partition_column"]


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_create_accepts_a_well_formed_mapping() -> None:
    """
    The dataset's columns are synced by `fetch_metadata` after validation, so
    "is that a real column?" has no answer here and must not be guessed at.
    `test_create_rejects_a_partition_column_the_metadata_sync_does_not_find`
    covers it once the sync has answered.
    """
    normalized = _create_command_with_mapping("dt_epoch", "event_time")

    assert normalized["partition_column"] == "dt_epoch"


@with_feature_flags(PARTITION_FILTER_MAPPING=False)
def test_create_skips_mapping_validation_while_the_feature_is_off() -> None:
    """Same bargain as the save path: nothing reads a mapping with the flag off."""
    normalized = _create_command_with_mapping("dt_epoch", "dt_epoch")

    assert normalized["partition_mapped_column"] == "dt_epoch"


def _run_command_with_mapping(
    mocker: MockerFixture,
    partition_column: str,
    partition_mapped_column: str | None = None,
    *,
    synced_columns: tuple[str, ...] = ("dt_epoch", "event_time"),
) -> CreateDatasetCommand:
    """
    Drive `run()` with the metadata sync stubbed.

    `validate()` is stubbed because the state under test is the one the sync
    produces, which does not exist until validation has already passed.
    """
    database = Mock(spec=Database)
    database.id = 1
    database.backend = "hive"

    dataset = Mock()
    dataset.database = database
    dataset.main_dttm_col = "event_time"
    dataset.columns = [Mock(column_name=name) for name in synced_columns]

    mocker.patch.object(
        CreateDatasetCommand,
        "_validated_properties",
        autospec=True,
        side_effect=_skip_validation,
    )
    mocker.patch(
        "superset.commands.dataset.create.DatasetDAO.create", return_value=dataset
    )

    return CreateDatasetCommand(
        {
            "database": 1,
            "schema": "default",
            "table_name": "web_events",
            "partition_column": partition_column,
            "partition_mapped_column": partition_mapped_column,
        }
    )


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_create_rejects_a_partition_column_the_metadata_sync_does_not_find(
    mocker: MockerFixture,
) -> None:
    """
    `validate()` cannot answer this, so a POST naming a column that does not
    exist was stored and then failed every later save -- including a
    description-only PUT -- leaving a dataset that could only be saved by
    clearing its partition column.
    """
    command = _run_command_with_mapping(mocker, "no_such_column")

    with pytest.raises(DatasetInvalidError) as excinfo:
        command.run()

    (exception,) = excinfo.value._exceptions
    assert exception.field_name == "partition_column"
    # Asserted verbatim: the editor and its frontend copy of this string key off
    # the wording, and the save path has to report it identically.
    assert exception.messages == [
        "Partition column no_such_column is not a column on this dataset."
    ]


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_create_rejects_a_mapped_column_the_metadata_sync_does_not_find(
    mocker: MockerFixture,
) -> None:
    command = _run_command_with_mapping(mocker, "dt_epoch", "no_such_column")

    with pytest.raises(DatasetInvalidError) as excinfo:
        command.run()

    (exception,) = excinfo.value._exceptions
    assert exception.field_name == "partition_mapped_column"
    assert exception.messages == [
        "Mapped column no_such_column is not a column on this dataset."
    ]


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_create_accepts_a_mapping_the_metadata_sync_confirms(
    mocker: MockerFixture,
) -> None:
    """Control: the pruning this feature exists for still gets created."""
    command = _run_command_with_mapping(mocker, "dt_epoch", "event_time")

    assert command.run() is not None


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_a_rejected_mapping_rolls_the_partial_create_back(
    mocker: MockerFixture,
) -> None:
    """
    The row is already inserted by the time the columns can be inspected, so
    rejecting has to undo it -- otherwise the check would leave behind exactly
    the unsaveable dataset it exists to prevent.

    `@transaction` imports `db` inside its wrapper, so the session is patched
    where it lives rather than on the decorator's module.
    """
    rollback = mocker.patch("superset.db.session.rollback")
    command = _run_command_with_mapping(mocker, "no_such_column")

    with pytest.raises(DatasetInvalidError):
        command.run()

    rollback.assert_called_once()


@with_feature_flags(PARTITION_FILTER_MAPPING=False)
def test_create_skips_the_post_sync_mapping_check_while_the_feature_is_off(
    mocker: MockerFixture,
) -> None:
    """Same bargain as the save path: nothing reads a mapping with the flag off."""
    command = _run_command_with_mapping(mocker, "no_such_column")

    assert command.run() is not None


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_a_mapping_is_rejected_once_the_sync_lower_cases_its_column(
    mocker: MockerFixture,
) -> None:
    """
    `normalize_columns` makes the synced names differ in case from the submitted
    ones. Rejecting is the right answer rather than a regression: a PUT would
    reject it too, so accepting would create a dataset that cannot be saved.
    """
    command = _run_command_with_mapping(
        mocker, "DT_EPOCH", synced_columns=("dt_epoch",)
    )

    with pytest.raises(DatasetInvalidError) as excinfo:
        command.run()

    assert [exc.field_name for exc in excinfo.value._exceptions] == ["partition_column"]
