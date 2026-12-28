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

from contextlib import nullcontext
from unittest.mock import MagicMock, Mock

import pytest
from pytest_mock import MockerFixture
from sqlalchemy import column, Date, DateTime
from sqlalchemy.exc import NoSuchTableError

from superset.constants import TimeGrain


# Test that the Spanner engine spec exposes the correct time grains
def test_spanner_engine_spec_exposes_time_grains() -> None:
    from superset.db_engine_specs import get_engine_spec
    from superset.db_engine_specs.spanner import SpannerEngineSpec

    engine_spec = get_engine_spec("spanner", "spanner")

    assert engine_spec is SpannerEngineSpec
    assert {grain.duration for grain in engine_spec.get_time_grains()} == {
        TimeGrain.SECOND,
        TimeGrain.MINUTE,
        TimeGrain.HOUR,
        TimeGrain.DAY,
        TimeGrain.WEEK,
        TimeGrain.WEEK_STARTING_SUNDAY,
        TimeGrain.WEEK_STARTING_MONDAY,
        TimeGrain.MONTH,
        TimeGrain.QUARTER,
        TimeGrain.YEAR,
    }


@pytest.mark.parametrize(
    ("grain", "date_part"),
    [
        (TimeGrain.DAY, "DAY"),
        (TimeGrain.MONTH, "MONTH"),
        (TimeGrain.YEAR, "YEAR"),
        (TimeGrain.QUARTER, "QUARTER"),
        (TimeGrain.WEEK, "WEEK"),
        (TimeGrain.WEEK_STARTING_SUNDAY, "WEEK(SUNDAY)"),
        (TimeGrain.WEEK_STARTING_MONDAY, "WEEK(MONDAY)"),
    ],
)
@pytest.mark.parametrize("column_type", [Date(), DateTime()])
def test_spanner_time_grain_sql(
    grain: TimeGrain, date_part: str, column_type: Date | DateTime
) -> None:
    from superset.db_engine_specs.spanner import SpannerEngineSpec

    expr = SpannerEngineSpec.get_timestamp_expr(
        column("event_time", column_type), None, grain
    )

    expected = (
        f"DATE_TRUNC(event_time, {date_part})"
        if isinstance(column_type, Date)
        else f"TIMESTAMP_TRUNC(event_time, {date_part}, 'UTC')"
    )
    assert str(expr.compile()) == expected
    assert expr.type is column_type


@pytest.mark.parametrize(
    ("grain", "date_part"),
    [
        (TimeGrain.SECOND, "SECOND"),
        (TimeGrain.MINUTE, "MINUTE"),
        (TimeGrain.HOUR, "HOUR"),
    ],
)
def test_spanner_sub_day_time_grain_sql(grain: TimeGrain, date_part: str) -> None:
    from superset.db_engine_specs.spanner import SpannerEngineSpec

    expr = SpannerEngineSpec.get_timestamp_expr(
        column("event_time", DateTime()), None, grain
    )

    assert str(expr.compile()) == f"TIMESTAMP_TRUNC(event_time, {date_part}, 'UTC')"


# Test that the Spanner engine spec preserves the column type when no time grain
def test_spanner_without_time_grain_preserves_column() -> None:
    from superset.db_engine_specs.spanner import SpannerEngineSpec

    expr = SpannerEngineSpec.get_timestamp_expr(
        column("event_time", DateTime()), None, None
    )

    assert str(expr.compile()) == "event_time"


@pytest.mark.parametrize(
    ("grain", "date_part"),
    [
        (TimeGrain.DAY, "DAY"),
        (TimeGrain.MONTH, "MONTH"),
        (TimeGrain.YEAR, "YEAR"),
        (TimeGrain.QUARTER, "QUARTER"),
        (TimeGrain.WEEK, "WEEK"),
        (TimeGrain.WEEK_STARTING_SUNDAY, "WEEK(SUNDAY)"),
        (TimeGrain.WEEK_STARTING_MONDAY, "WEEK(MONDAY)"),
        (TimeGrain.SECOND, "SECOND"),
        (TimeGrain.MINUTE, "MINUTE"),
        (TimeGrain.HOUR, "HOUR"),
    ],
)
def test_spanner_time_grain_sql_for_untyped_column(
    grain: TimeGrain, date_part: str
) -> None:
    """SQL Lab columns have no type, so cast them before truncating."""
    from superset.db_engine_specs.spanner import SpannerEngineSpec

    expr = SpannerEngineSpec.get_timestamp_expr(column("event_time"), None, grain)

    assert (
        str(expr.compile())
        == f"TIMESTAMP_TRUNC(CAST(event_time AS TIMESTAMP), {date_part}, 'UTC')"
    )


def test_spanner_without_time_grain_does_not_cast_untyped_column() -> None:
    from superset.db_engine_specs.spanner import SpannerEngineSpec

    expr = SpannerEngineSpec.get_timestamp_expr(column("event_time"), None, None)

    assert str(expr.compile()) == "event_time"


@pytest.mark.parametrize(
    ("schema", "view_name"),
    [
        ("INFORMATION_SCHEMA", "TABLES"),
        ("SPANNER_SYS", "SUPPORTED_OPTIMIZER_VERSIONS"),
    ],
)
def test_spanner_get_system_view_names(schema: str, view_name: str) -> None:
    """Discover built-in views via a query scoped to the selected system schema."""
    from superset.db_engine_specs.spanner import SpannerEngineSpec

    inspector = MagicMock()
    connection = inspector.engine.connect.return_value.__enter__.return_value
    connection.execute.return_value.scalars.return_value = [view_name]

    assert SpannerEngineSpec.get_view_names(MagicMock(), inspector, schema) == {
        view_name,
    }

    connection.execute.assert_called_once()
    statement, params = connection.execute.call_args.args
    assert "FROM INFORMATION_SCHEMA.TABLES" in str(statement)
    assert "table_type = 'VIEW'" in str(statement)
    assert ":schema" in str(statement)
    assert params == {"schema": schema}
    inspector.get_view_names.assert_not_called()


@pytest.mark.parametrize("schema", ["", "analytics"])
def test_spanner_get_user_view_names(schema: str) -> None:
    """Use driver reflection for the default schema and named user schemas."""
    from superset.db_engine_specs.spanner import SpannerEngineSpec

    inspector = MagicMock()
    inspector.get_view_names.return_value = ["user_view"]

    assert SpannerEngineSpec.get_view_names(MagicMock(), inspector, schema) == {
        "user_view",
    }

    inspector.get_view_names.assert_called_once_with(schema)
    inspector.engine.connect.assert_not_called()


def test_spanner_get_system_view_columns_from_empty_result() -> None:
    """Empty reflection for SPANNER_SYS falls back to the cursor's columns."""
    from superset.db_engine_specs.spanner import SpannerEngineSpec
    from superset.sql.parse import Table

    type_code = pytest.importorskip("google.cloud.spanner_v1.types").TypeCode
    inspector = MagicMock()
    inspector.get_columns.return_value = []
    quote = inspector.engine.dialect.identifier_preparer.quote_identifier
    quote.side_effect = lambda name: f"`{name}`"
    connection = inspector.engine.connect.return_value.__enter__.return_value
    result = connection.exec_driver_sql.return_value.__enter__.return_value
    result.cursor.description = [
        ("IS_DEFAULT", type_code.BOOL),
        ("RELEASE_DATE", type_code.DATE),
        ("VERSION", type_code.INT64),
    ]

    columns = SpannerEngineSpec.get_columns(
        inspector, Table("SUPPORTED_OPTIMIZER_VERSIONS", "SPANNER_SYS")
    )
    assert columns[0]["name"] == "IS_DEFAULT"
    assert columns[0]["type"] == "BOOL"
    assert columns[0]["is_dttm"] is False
    assert columns[1]["name"] == "RELEASE_DATE"
    assert columns[1]["type"] == "DATE"
    assert columns[1]["is_dttm"] is True
    assert columns[2]["name"] == "VERSION"
    assert columns[2]["type"] == "INT64"
    assert columns[2]["is_dttm"] is False
    connection.exec_driver_sql.assert_called_once_with(
        "SELECT * FROM `SPANNER_SYS`.`SUPPORTED_OPTIMIZER_VERSIONS` LIMIT 0"
    )


@pytest.mark.parametrize(
    ("schema", "reflected"),
    [
        ("", []),
        ("analytics", []),
        ("INFORMATION_SCHEMA", [{"name": "TABLE_NAME"}]),
    ],
)
def test_spanner_get_columns_prefers_driver_reflection(
    schema: str, reflected: list[dict[str, str]]
) -> None:
    """Prefer driver reflection for the default schema and named user schemas."""
    from superset.db_engine_specs.spanner import SpannerEngineSpec
    from superset.sql.parse import Table

    inspector = MagicMock()
    inspector.get_columns.return_value = reflected
    columns = SpannerEngineSpec.get_columns(inspector, Table("TABLES", schema))

    names = [col["column_name"] for col in columns]
    assert names == [col["name"] for col in reflected]
    inspector.get_columns.assert_called_once_with("TABLES", schema)
    inspector.engine.connect.assert_not_called()


def test_spanner_preview_preserves_googlesql_identifiers() -> None:
    """Preserve GoogleSQL identifiers in the preview query."""
    from superset.db_engine_specs.spanner import SpannerEngineSpec
    from superset.sql.parse import Table

    database = MagicMock()
    dialect = MagicMock()
    dialect.identifier_preparer.quote_schema.return_value = "`INFORMATION_SCHEMA`"
    dialect.identifier_preparer.quote.return_value = "`TABLES`"
    sql = "SELECT * FROM `INFORMATION_SCHEMA`.`TABLES` LIMIT 1"
    database.compile_sqla_query.return_value = sql

    preview = SpannerEngineSpec.select_star(
        database,
        Table("TABLES", "INFORMATION_SCHEMA"),
        dialect,
        latest_partition=False,
    )
    assert preview == sql


# get_table() misses SPANNER_SYS views, so create asks the engine spec
@pytest.mark.parametrize(
    ("table_name", "exists"),
    [
        ("SUPPORTED_OPTIMIZER_VERSIONS", True),
        ("MISSING_VIEW", False),
    ],
)
def test_create_physical_spanner_dataset_checks_system_views(
    mocker: MockerFixture, table_name: str, exists: bool
) -> None:
    """get_table() misses SPANNER_SYS views, so create asks the engine spec."""
    from superset.commands.dataset.create import CreateDatasetCommand
    from superset.commands.dataset.exceptions import (
        DatasetInvalidError,
        TableNotFoundValidationError,
    )
    from superset.daos.dataset import DatasetDAO
    from superset.db_engine_specs.spanner import SpannerEngineSpec
    from superset.models.core import Database
    from superset.sql.parse import Table

    table = Table(table_name, "SPANNER_SYS")
    database = Mock(spec=Database)
    database.db_engine_spec = SpannerEngineSpec
    database.get_default_catalog.return_value = None
    database.get_table.side_effect = NoSuchTableError(table_name)

    inspector = MagicMock()
    database.get_inspector.return_value = nullcontext(inspector)
    connection = inspector.engine.connect.return_value.__enter__.return_value
    connection.execute.return_value.scalars.return_value = [
        "SUPPORTED_OPTIMIZER_VERSIONS"
    ]

    mocker.patch.object(DatasetDAO, "get_database_by_id", return_value=database)
    mocker.patch.object(DatasetDAO, "validate_uniqueness", return_value=True)
    mocker.patch("superset.commands.dataset.create.populate_subjects")
    access = mocker.patch(
        "superset.commands.dataset.create.security_manager.raise_for_access"
    )
    command = CreateDatasetCommand(
        {"database": 1, "schema": table.schema, "table_name": table_name}
    )

    if exists:
        command.validate()
    else:
        with pytest.raises(DatasetInvalidError) as raised:
            command.validate()
        assert isinstance(raised.value._exceptions[0], TableNotFoundValidationError)

    database.get_table.assert_called_once_with(table)
    database.get_inspector.assert_called_once_with(catalog=None, schema=table.schema)
    connection.execute.assert_called_once()
    assert connection.execute.call_args.args[1] == {"schema": table.schema}
    access.assert_called_once_with(
        database=database, table=table, allow_editorship=False
    )


def test_spanner_get_system_view_names_maps_query_errors() -> None:
    """A failed system-schema query surfaces as the mapped DBAPI exception."""
    from superset.db_engine_specs.spanner import SpannerEngineSpec

    inspector = MagicMock()
    connection = inspector.engine.connect.return_value.__enter__.return_value
    connection.execute.side_effect = RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        SpannerEngineSpec.get_view_names(MagicMock(), inspector, "INFORMATION_SCHEMA")


def test_spanner_has_unreflected_view_ignores_user_schemas() -> None:
    """Only the built-in system schemas are checked, so no query is run."""
    from superset.db_engine_specs.spanner import SpannerEngineSpec
    from superset.sql.parse import Table

    database = MagicMock()

    assert SpannerEngineSpec.has_unreflected_view(database, Table("t", "")) is False
    database.get_inspector.assert_not_called()


def test_spanner_has_unreflected_view_returns_false_on_error() -> None:
    """A failed system view lookup is logged and treated as not found."""
    from superset.db_engine_specs.spanner import SpannerEngineSpec
    from superset.sql.parse import Table

    database = MagicMock()
    database.get_inspector.side_effect = RuntimeError("boom")

    assert (
        SpannerEngineSpec.has_unreflected_view(
            database, Table("SOME_VIEW", "SPANNER_SYS")
        )
        is False
    )


def test_spanner_has_unreflected_view_reraises_oauth2_redirect() -> None:
    """An OAuth2 redirect must reach the caller instead of being swallowed."""
    from superset.db_engine_specs.spanner import SpannerEngineSpec
    from superset.exceptions import OAuth2RedirectError
    from superset.sql.parse import Table

    database = MagicMock()
    database.get_inspector.side_effect = OAuth2RedirectError("url", "tab", "redirect")

    with pytest.raises(OAuth2RedirectError):
        SpannerEngineSpec.has_unreflected_view(
            database, Table("SOME_VIEW", "SPANNER_SYS")
        )


def test_other_engines_do_not_check_views_when_table_is_missing() -> None:
    """Engines that don't override the hook keep the old answer: not found."""
    from superset.daos.dataset import DatasetDAO
    from superset.db_engine_specs.base import BaseEngineSpec
    from superset.models.core import Database
    from superset.sql.parse import Table

    database = Mock(spec=Database)
    database.db_engine_spec = BaseEngineSpec
    database.get_table.side_effect = NoSuchTableError("t")

    assert DatasetDAO.validate_table_exists(database, Table("t", "main")) is False
    database.has_view.assert_not_called()


def test_get_physical_table_metadata_accepts_spanner_system_view() -> None:
    """Metadata lookup asks the engine spec when has_table and has_view miss."""
    from superset.connectors.sqla.utils import get_physical_table_metadata
    from superset.db_engine_specs.spanner import SpannerEngineSpec
    from superset.models.core import Database
    from superset.sql.parse import Table

    table = Table("TABLES", "INFORMATION_SCHEMA")
    database = Mock(spec=Database)
    database.db_engine_spec = SpannerEngineSpec
    database.has_table.return_value = False
    database.has_view.return_value = False

    inspector = MagicMock()
    database.get_inspector.return_value = nullcontext(inspector)
    connection = inspector.engine.connect.return_value.__enter__.return_value
    connection.execute.return_value.scalars.return_value = ["TABLES"]

    expected_cols = [
        {
            "name": "TABLE_NAME",
            "column_name": "TABLE_NAME",
            "type": "STRING",
            "is_dttm": False,
            "type_generic": None,
        }
    ]
    database.get_columns.return_value = expected_cols

    cols = get_physical_table_metadata(database, table, normalize_columns=False)

    assert cols == expected_cols
    database.has_table.assert_called_once_with(table)
    database.has_view.assert_called_once_with(table)
    database.get_inspector.assert_called_once_with(catalog=None, schema=table.schema)
    database.get_columns.assert_called_once_with(table)


def test_get_physical_table_metadata_raises_for_missing_spanner_view() -> None:
    """Missing views still raise NoSuchTableError when has_unreflected_view is False."""
    from superset.connectors.sqla.utils import get_physical_table_metadata
    from superset.db_engine_specs.spanner import SpannerEngineSpec
    from superset.models.core import Database
    from superset.sql.parse import Table

    table = Table("MISSING_VIEW", "INFORMATION_SCHEMA")
    database = Mock(spec=Database)
    database.db_engine_spec = SpannerEngineSpec
    database.has_table.return_value = False
    database.has_view.return_value = False

    inspector = MagicMock()
    database.get_inspector.return_value = nullcontext(inspector)
    connection = inspector.engine.connect.return_value.__enter__.return_value
    connection.execute.return_value.scalars.return_value = ["TABLES"]

    with pytest.raises(NoSuchTableError):
        get_physical_table_metadata(database, table, normalize_columns=False)

    database.get_columns.assert_not_called()
