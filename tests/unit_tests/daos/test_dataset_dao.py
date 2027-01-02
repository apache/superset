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
from sqlite3 import IntegrityError as SQLiteIntegrityError
from typing import Any
from unittest.mock import MagicMock

import pytest
from pytest_mock import MockerFixture
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from superset.connectors.sqla.models import SqlaTable
from superset.daos.base import ColumnOperator
from superset.daos.dataset import (
    DatasetDAO,
    find_invalid_date_format_column,
)
from superset.daos.exceptions import (
    DatasetColumnUniqueConstraintError,
    DatasetMetricUniqueConstraintError,
)
from superset.models.core import Database
from superset.utils.database import is_unique_constraint_violation


@pytest.mark.parametrize(
    "dt_format,valid",
    [
        ("epoch_s", True),
        ("epoch_ms", True),
        ("epoch_us", True),
        ("%Y-%m-%dT%H:%M:%S.%f", True),
        ("%d%m%Y", True),
        ("%d/%m/%Y", True),
        ("%m/%d/%Y", True),
        ("%d-%m-%Y %H:%M", True),
        ("2024-01-01", True),
        ("epoch_ns", False),
        ("not a format", False),
        ("%Q", False),
        ("%Y-%m-%d'", False),
    ],
)
def test_validate_python_date_format(dt_format: str, valid: bool) -> None:
    assert DatasetDAO.validate_python_date_format(dt_format) is valid


@pytest.fixture
def certification_datasets(session: Session) -> None:
    """Rows spanning certified and uncertified datasets."""
    SqlaTable.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    database = Database(database_name="cert_db", sqlalchemy_uri="sqlite://")
    rows = [
        SqlaTable(table_name="uncert", database=database, extra=None),
        SqlaTable(
            table_name="cert_team",
            database=database,
            extra=(
                '{"certification": {"certified_by": "Data Analytics Team",'
                ' "details": "Source of Truth for quotes."}}'
            ),
        ),
        SqlaTable(
            table_name="cert_compact",
            database=database,
            extra='{"certification":{"certified_by":"Data Analytics Team"}}',
        ),
        SqlaTable(
            table_name="cert_no_name",
            database=database,
            extra='{"certification": {"details": "why certified"}}',
        ),
        SqlaTable(
            table_name="stray_name",
            database=database,
            extra='{"note": {"certified_by": "Data Analytics Team"}}',
        ),
    ]
    session.add_all(rows)
    session.commit()


def filter_names(session: Session, *operators: ColumnOperator) -> set[str]:
    query = DatasetDAO.apply_column_operators(session.query(SqlaTable), list(operators))
    return {row.table_name for row in query.all()}


class TestDatasetCertificationFilters:
    def test_certified_eq_true(
        self, session: Session, certification_datasets: None
    ) -> None:
        assert filter_names(
            session, ColumnOperator(col="certified", opr="eq", value=True)
        ) == {"cert_team", "cert_compact", "cert_no_name"}

    def test_certified_eq_false(
        self, session: Session, certification_datasets: None
    ) -> None:
        assert filter_names(
            session, ColumnOperator(col="certified", opr="eq", value=False)
        ) == {"uncert", "stray_name"}

    def test_certified_requires_boolean(
        self, session: Session, certification_datasets: None
    ) -> None:
        with pytest.raises(ValueError, match="boolean"):
            filter_names(
                session, ColumnOperator(col="certified", opr="eq", value="true")
            )

    def test_certified_rejects_other_operators(
        self, session: Session, certification_datasets: None
    ) -> None:
        with pytest.raises(ValueError, match="certified only supports"):
            filter_names(
                session, ColumnOperator(col="certified", opr="like", value=True)
            )

    def test_certified_combines_with_other_filters(
        self, session: Session, certification_datasets: None
    ) -> None:
        assert filter_names(
            session,
            ColumnOperator(col="certified", opr="eq", value=True),
            ColumnOperator(col="table_name", opr="sw", value="cert_"),
        ) == {"cert_team", "cert_compact", "cert_no_name"}
        assert filter_names(
            session,
            ColumnOperator(col="certified", opr="eq", value=False),
            ColumnOperator(col="table_name", opr="eq", value="stray_name"),
        ) == {"stray_name"}


PG = "postgresql://u:p@host/db"


@pytest.mark.parametrize(
    "sqlalchemy_uri,dt_format,column_type,valid",
    [
        # PostgreSQL parses non-ISO formats it has a template for...
        (PG, "%d/%m/%Y", "VARCHAR(10)", True),
        (PG, "%m/%d/%Y %H:%M", "TEXT", True),
        (PG, "%d-%b-%Y", "VARCHAR", True),
        # ...on string columns only, which is where the filter parses them.
        (PG, "%d/%m/%Y", "INTEGER", False),
        (PG, "%d%m%Y", "BIGINT", False),
        (PG, "%d/%m/%Y", None, False),
        # ...and not a format it can't translate (no ``TO_TIMESTAMP`` for %z).
        (PG, "%d/%m/%Y %z", "VARCHAR(30)", False),
        (PG, "%Y-%m-%d", "INTEGER", True),
        (PG, "epoch_ms", "BIGINT", True),
        # Other engines keep the ISO-only rule.
        ("sqlite://", "%d/%m/%Y", "VARCHAR(10)", False),
        ("mysql://u:p@host/db", "%d/%m/%Y", "VARCHAR(10)", False),
        ("sqlite://", "%Y-%m-%d", "VARCHAR(10)", True),
        ("sqlite://", "%G-W%V", "VARCHAR(10)", True),
        ("sqlite://", "epoch_s", "BIGINT", True),
        # Formats the earlier rule accepted keep working on every engine and
        # column type.
        ("sqlite://", "%Y-%m-%d %I:%M:%S", "VARCHAR(30)", True),
        ("mysql://u:p@host/db", "%Y-%m-%d %R", "VARCHAR(30)", True),
        (PG, "%Y-%m-%dT%X", "INTEGER", True),
        (PG, "%Y-%m-%d %H:%S:%M", None, True),
    ],
)
def test_validate_python_date_format_for_database(
    sqlalchemy_uri: str, dt_format: str, column_type: str | None, valid: bool
) -> None:
    from superset.models.core import Database

    database = Database(database_name="db", sqlalchemy_uri=sqlalchemy_uri)
    assert (
        DatasetDAO.validate_python_date_format(dt_format, database, column_type)
        is valid
    )


def _passes_earlier_rule(dt_format: str) -> bool:
    """The rule ``python_date_format`` had before non-ISO formats were allowed."""
    from datetime import datetime

    from dateutil.parser import isoparse

    if dt_format in ("epoch_s", "epoch_ms", "epoch_us"):
        return True
    try:
        isoparse(datetime.now().strftime(dt_format))
    except ValueError:
        return False
    return True


@pytest.mark.parametrize("today", ["2024-01-05 09:30:00", "2024-12-31 23:59:58"])
@pytest.mark.parametrize(
    "dt_format",
    [
        "%Y-%m-%d",
        "%Y-%m-%d %H:%M:%S%z",
        "%Y-%m-%dT%H:%M:%S%Z",
        "%Y-%m-%d %I:%M:%S",
        "%Y-%m-%d %R",
        "%Y-%m-%d %X",
        "%Y-%m-%d %H:%S:%M",
        "%Y-%d-%m",
        "%Y%m%d%H",
        "%G-W%V",
        "2024-01-01",
        "epoch_ms",
    ],
)
@pytest.mark.parametrize("sqlalchemy_uri", ["sqlite://", "mysql://u:p@host/db", PG])
@pytest.mark.parametrize("column_type", ["VARCHAR(30)", "INTEGER", None])
def test_validate_python_date_format_keeps_what_the_earlier_rule_accepted(
    today: str,
    dt_format: str,
    sqlalchemy_uri: str,
    column_type: str | None,
) -> None:
    """
    A format the earlier rule accepted is never refused, on any engine or
    column type, so a dataset that saves today keeps saving and re-importing.
    """
    from freezegun import freeze_time

    from superset.models.core import Database

    database = Database(database_name="db", sqlalchemy_uri=sqlalchemy_uri)
    with freeze_time(today):
        if not _passes_earlier_rule(dt_format):
            pytest.skip("not accepted by the earlier rule on this day")
        assert DatasetDAO.validate_python_date_format(dt_format)
        assert DatasetDAO.validate_python_date_format(dt_format, database, column_type)


def _dataset(sqlalchemy_uri: str, python_date_format: str | None = None) -> Any:
    from superset.connectors.sqla.models import SqlaTable, TableColumn
    from superset.models.core import Database

    return SqlaTable(
        table_name="events",
        database=Database(database_name="db", sqlalchemy_uri=sqlalchemy_uri),
        columns=[
            TableColumn(
                id=1,
                column_name="ds",
                type="VARCHAR(10)",
                python_date_format=python_date_format,
            )
        ],
    )


def test_find_invalid_date_format_column_uses_stored_type_and_format() -> None:
    """A partial column update keeps the stored type and format it omits."""
    dataset = _dataset(PG, "%d/%m/%Y")
    pg = dataset.database

    assert find_invalid_date_format_column(dataset, [{"id": 1}], pg) is None
    assert (
        find_invalid_date_format_column(dataset, [{"id": 1, "type": "INTEGER"}], pg)
        == "ds"
    )


@pytest.mark.parametrize(
    "columns,match_by_id",
    [
        ([{"id": 1, "description": "x"}], True),
        ([{"column_name": "ds", "description": "x"}], False),
    ],
)
def test_find_invalid_date_format_column_skips_columns_that_omit_format_and_type(
    columns: list[dict[str, Any]], match_by_id: bool
) -> None:
    """
    A stored format the database can't filter on (an old ``%d/%m/%Y`` on
    MySQL) doesn't block a write that leaves the column's format and type
    alone, as before: an update of another field, or an overwrite import
    that omits them.
    """
    dataset = _dataset("mysql://u:p@host/db", "%d/%m/%Y")

    assert (
        find_invalid_date_format_column(
            dataset, columns, dataset.database, match_by_id=match_by_id
        )
        is None
    )
    assert (
        find_invalid_date_format_column(
            dataset,
            [{**columns[0], "type": "VARCHAR(20)"}],
            dataset.database,
            match_by_id=match_by_id,
        )
        == "ds"
    )


def test_find_invalid_date_format_column_checks_omitted_format_on_repoint() -> None:
    """
    A column that keeps its stored format still moves to the new database,
    so it is checked against that one.
    """
    from superset.models.core import Database

    dataset = _dataset(PG, "%d/%m/%Y")
    sqlite = Database(database_name="other", sqlalchemy_uri="sqlite://")

    assert (
        find_invalid_date_format_column(
            dataset, [{"id": 1, "description": "x"}], sqlite
        )
        == "ds"
    )


def test_find_invalid_date_format_column_checks_untouched_columns_on_repoint() -> None:
    """Columns a repoint leaves alone move with it, so they are checked too."""
    from superset.models.core import Database

    dataset = _dataset(PG, "%d/%m/%Y")
    sqlite = Database(database_name="other", sqlalchemy_uri="sqlite://")

    assert find_invalid_date_format_column(dataset, [], sqlite) is None
    assert (
        find_invalid_date_format_column(dataset, [], sqlite, include_stored=True)
        == "ds"
    )


@pytest.mark.parametrize(
    "sqlalchemy_uri,accepted",
    [("postgresql://u:p@host/db", True), ("sqlite://", False)],
)
def test_update_columns_checks_date_format_against_database(
    sqlalchemy_uri: str, accepted: bool
) -> None:
    """
    ``DatasetDAO.update_columns`` accepts a non-ISO format only when the
    dataset's database can parse it.
    """
    from unittest.mock import patch

    from superset.connectors.sqla.models import SqlaTable
    from superset.models.core import Database

    dataset = SqlaTable(
        table_name="events",
        database=Database(database_name="db", sqlalchemy_uri=sqlalchemy_uri),
    )
    columns = [
        {"column_name": "ds", "type": "VARCHAR(10)", "python_date_format": "%d/%m/%Y"}
    ]

    with patch.object(DatasetDAO, "_upsert_columns", return_value={"ds"}) as upsert:
        if accepted:
            assert DatasetDAO.update_columns(dataset, columns) == {"ds"}
            upsert.assert_called_once()
        else:
            with pytest.raises(ValueError, match="python_date_format"):
                DatasetDAO.update_columns(dataset, columns)
            upsert.assert_not_called()


def test_find_invalid_date_format_column_treats_null_type_as_a_clear() -> None:
    """An explicit ``type: null`` is what gets written, so it's what's checked."""
    dataset = _dataset(PG, "%d/%m/%Y")

    assert (
        find_invalid_date_format_column(
            dataset, [{"id": 1, "type": None}], dataset.database
        )
        == "ds"
    )


def test_find_invalid_date_format_column_matches_by_name_for_overrides() -> None:
    """
    An override write (and an import) matches stored columns by name, so the
    stored type comes from the column with that name, not the payload's id.
    """
    from superset.connectors.sqla.models import TableColumn

    dataset = _dataset(PG)
    dataset.columns.append(TableColumn(id=2, column_name="n", type="INTEGER"))
    columns = [{"id": 1, "column_name": "n", "python_date_format": "%d/%m/%Y"}]

    assert find_invalid_date_format_column(dataset, columns, dataset.database) is None
    assert (
        find_invalid_date_format_column(
            dataset, columns, dataset.database, match_by_id=False
        )
        == "n"
    )


@pytest.mark.parametrize(
    "dt_format,iso",
    [
        ("%Y-%m-%d", True),
        ("%Y-%m-%dT%H:%M:%S.%f", True),
        ("%G-W%V-%u", True),
        ("2024-01-01", True),
        # Valid ISO text on some days, or in the wrong order, never sorts.
        ("%Y-%d-%m", False),
        ("%Y-%m-%d %H:%S:%M", False),
        ("%d/%m/%Y", False),
    ],
)
def test_is_iso_python_date_format(dt_format: str, iso: bool) -> None:
    from superset.utils.dates import is_iso_python_date_format

    assert is_iso_python_date_format(dt_format) is iso


def test_is_iso_python_date_format_accepts_glibc_shorthands() -> None:
    """``%F`` and ``%T`` render ISO text in order, as the earlier rule allowed."""
    import sys

    from superset.utils.dates import is_iso_python_date_format

    if sys.platform.startswith("win"):
        pytest.skip("glibc/BSD strftime shorthands")
    assert is_iso_python_date_format("%F")
    assert is_iso_python_date_format("%FT%T")


def _sqlite_error(columns: str) -> IntegrityError:
    """Build an IntegrityError with a SQLite uniqueness diagnostic."""
    return IntegrityError(
        None, None, SQLiteIntegrityError(f"UNIQUE constraint failed: {columns}")
    )


def _postgres_error(
    constraint_name: str | None, sqlstate: str = "23505", *, psycopg3: bool = False
) -> IntegrityError:
    """Build a PostgreSQL diagnostic without importing either driver."""
    original: MagicMock = MagicMock(spec=Exception)
    original.pgcode = None if psycopg3 else sqlstate
    original.sqlstate = sqlstate if psycopg3 else None
    original.diag = MagicMock()
    original.diag.constraint_name = constraint_name
    return IntegrityError(None, None, original)


def _mysql_error(key: str, errno: int = 1062) -> IntegrityError:
    """Build a MySQL duplicate-key diagnostic without importing its driver."""
    original: MagicMock = MagicMock(spec=Exception)
    original.args = (errno, f"Duplicate entry 'value' for key '{key}'")
    return IntegrityError(None, None, original)


@pytest.mark.parametrize(
    ("error", "constraint_name", "sqlite_columns", "expected"),
    [
        (
            _sqlite_error("table_columns.table_id, table_columns.column_name"),
            "uq_table_columns_column_name",
            {"table_columns.table_id", "table_columns.column_name"},
            True,
        ),
        (
            _sqlite_error("table_columns.uuid"),
            "uq_table_columns_column_name",
            {"table_columns.table_id", "table_columns.column_name"},
            False,
        ),
        (
            _postgres_error("uq_table_columns_column_name"),
            "uq_table_columns_column_name",
            {"table_columns.table_id", "table_columns.column_name"},
            True,
        ),
        (
            _postgres_error("uq_table_columns_column_name", psycopg3=True),
            "uq_table_columns_column_name",
            {"table_columns.table_id", "table_columns.column_name"},
            True,
        ),
        (
            _postgres_error("uq_table_columns_uuid"),
            "uq_table_columns_column_name",
            {"table_columns.table_id", "table_columns.column_name"},
            False,
        ),
        (
            _postgres_error("uq_table_columns_column_name", sqlstate="23503"),
            "uq_table_columns_column_name",
            {"table_columns.table_id", "table_columns.column_name"},
            False,
        ),
        (
            _mysql_error("uq_table_columns_column_name"),
            "uq_table_columns_column_name",
            {"table_columns.table_id", "table_columns.column_name"},
            True,
        ),
        (
            _mysql_error("superset.uq_table_columns_column_name"),
            "uq_table_columns_column_name",
            {"table_columns.table_id", "table_columns.column_name"},
            True,
        ),
        (
            _mysql_error("uq_table_columns_uuid"),
            "uq_table_columns_column_name",
            {"table_columns.table_id", "table_columns.column_name"},
            False,
        ),
        (
            _mysql_error("uq_table_columns_column_name", errno=1048),
            "uq_table_columns_column_name",
            {"table_columns.table_id", "table_columns.column_name"},
            False,
        ),
    ],
)
def test_is_unique_constraint_violation(
    error: IntegrityError,
    constraint_name: str,
    sqlite_columns: set[str],
    expected: bool,
) -> None:
    """Only diagnostics naming the requested constraint match."""
    assert (
        is_unique_constraint_violation(
            error,
            constraint_names={constraint_name},
            sqlite_columns=sqlite_columns,
        )
        is expected
    )


@pytest.mark.parametrize(
    ("attribute", "domain_error", "name_columns"),
    [
        (
            "columns",
            DatasetColumnUniqueConstraintError,
            "table_columns.table_id, table_columns.column_name",
        ),
        (
            "metrics",
            DatasetMetricUniqueConstraintError,
            "sql_metrics.table_id, sql_metrics.metric_name",
        ),
    ],
)
def test_update_children_translates_name_conflicts(
    mocker: MockerFixture,
    attribute: str,
    domain_error: type[Exception],
    name_columns: str,
) -> None:
    """The relevant child-name constraint maps to its existing domain error."""
    cause = _sqlite_error(name_columns)
    db_mock: MagicMock = mocker.patch("superset.daos.dataset.db")
    db_mock.session.flush.side_effect = cause
    mocker.patch.object(DatasetDAO, "update_columns", return_value=set())
    mocker.patch.object(DatasetDAO, "update_metrics")

    with pytest.raises(domain_error) as excinfo:
        DatasetDAO._update_children(MagicMock(), {attribute: []}, False)

    assert excinfo.value.__cause__ is cause


@pytest.mark.parametrize(
    ("attribute", "domain_error", "cause"),
    [
        (
            "columns",
            DatasetColumnUniqueConstraintError,
            _postgres_error("uq_table_columns_column_name"),
        ),
        (
            "columns",
            DatasetColumnUniqueConstraintError,
            _mysql_error("uq_table_columns_column_name"),
        ),
        (
            "metrics",
            DatasetMetricUniqueConstraintError,
            _postgres_error("uq_sql_metrics_metric_name"),
        ),
        (
            "metrics",
            DatasetMetricUniqueConstraintError,
            _mysql_error("uq_sql_metrics_metric_name"),
        ),
    ],
)
def test_update_translates_driver_name_conflicts(
    mocker: MockerFixture,
    attribute: str,
    domain_error: type[Exception],
    cause: IntegrityError,
) -> None:
    """DatasetDAO.update maps PostgreSQL and MySQL child-name violations."""
    db_mock: MagicMock = mocker.patch("superset.daos.dataset.db")
    db_mock.session.flush.side_effect = cause
    mocker.patch(
        "superset.daos.dataset.follow_partition_column_renames",
        side_effect=lambda _item, attributes: attributes,
    )
    mocker.patch.object(DatasetDAO, "clear_unmapped_partition_transforms")
    mocker.patch(
        "superset.daos.dataset.drop_unmapped_value_transforms", return_value=[]
    )
    mocker.patch.object(DatasetDAO, "update_columns", return_value=set())
    mocker.patch.object(DatasetDAO, "update_metrics")

    with pytest.raises(domain_error) as excinfo:
        DatasetDAO.update(MagicMock(), {attribute: []})

    assert excinfo.value.__cause__ is cause


@pytest.mark.parametrize(
    ("attribute", "uuid_column"),
    [
        ("columns", "table_columns.uuid"),
        ("metrics", "sql_metrics.uuid"),
    ],
)
def test_update_children_reraises_unrelated_unique_conflicts(
    mocker: MockerFixture,
    attribute: str,
    uuid_column: str,
) -> None:
    """A UUID uniqueness failure is not reported as a name conflict."""
    cause = _sqlite_error(uuid_column)
    db_mock: MagicMock = mocker.patch("superset.daos.dataset.db")
    db_mock.session.flush.side_effect = cause
    mocker.patch.object(DatasetDAO, "update_columns", return_value=set())
    mocker.patch.object(DatasetDAO, "update_metrics")

    with pytest.raises(IntegrityError) as excinfo:
        DatasetDAO._update_children(MagicMock(), {attribute: []}, False)

    assert excinfo.value is cause
