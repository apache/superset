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

import copy
from datetime import datetime
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from freezegun import freeze_time
from sqlalchemy.orm.session import Session

from superset.daos.base import BaseDAO
from superset.daos.dataset import DatasetDAO
from superset.sql.parse import Table
from tests.unit_tests.conftest import with_feature_flags

pytestmark = pytest.mark.usefixtures("sqlite_supports_partition_filter_mapping")


def test_validate_update_uniqueness(session: Session) -> None:
    """
    Test the `validate_update_uniqueness` static method.

    In particular, allow datasets with the same name in the same database as long as they
    are in different schemas
    """  # noqa: E501
    from superset import db
    from superset.connectors.sqla.models import SqlaTable
    from superset.models.core import Database

    SqlaTable.metadata.create_all(session.get_bind())

    database = Database(
        database_name="my_db",
        sqlalchemy_uri="sqlite://",
    )
    dataset1 = SqlaTable(
        table_name="my_dataset",
        schema="main",
        database=database,
    )
    dataset2 = SqlaTable(
        table_name="my_dataset",
        schema="dev",
        database=database,
    )
    db.session.add_all([database, dataset1, dataset2])
    db.session.flush()

    assert (
        DatasetDAO.validate_update_uniqueness(
            database=database,
            table=Table(dataset1.table_name, dataset1.schema),
            dataset_id=dataset1.id,
        )
        is True
    )

    assert (
        DatasetDAO.validate_update_uniqueness(
            database=database,
            table=Table(dataset1.table_name, dataset2.schema),
            dataset_id=dataset1.id,
        )
        is False
    )

    assert (
        DatasetDAO.validate_update_uniqueness(
            database=database,
            table=Table(dataset1.table_name),
            dataset_id=dataset1.id,
        )
        is True
    )


def test_logical_duplicate_catalog_predicate_is_null_aware(session: Session) -> None:
    """A row stored with ``catalog = NULL`` is the default catalog, so a probe
    normalized to the database default must still match it.

    Before the null-aware predicate the stored ``catalog`` was compared as-is,
    so a ``catalog = NULL`` row and a ``catalog = <default>`` probe were treated
    as different physical tables and a default-catalog twin slipped through.
    """
    from superset import db
    from superset.connectors.sqla.models import SqlaTable
    from superset.models.core import Database

    SqlaTable.metadata.create_all(session.get_bind())

    database = Database(database_name="cat_db", sqlalchemy_uri="sqlite://")
    stored_null = SqlaTable(
        table_name="t", schema="main", catalog=None, database=database
    )
    db.session.add_all([database, stored_null])
    db.session.flush()

    # Pretend the database exposes a non-NULL default catalog so the probe
    # normalizes to it; the NULL-stored row must still be recognized as a twin.
    with patch.object(Database, "get_default_catalog", return_value="default_cat"):
        probe = SqlaTable(
            table_name="t", schema="main", catalog="default_cat", database=database
        )
        db.session.add(probe)
        db.session.flush()
        assert DatasetDAO.has_active_logical_duplicate(probe) is True

        # A genuinely different (non-default) catalog is not a twin.
        other = SqlaTable(
            table_name="t", schema="main", catalog="other_cat", database=database
        )
        db.session.add(other)
        db.session.flush()
        assert DatasetDAO.has_active_logical_duplicate(other) is False


def test_find_soft_deleted_logical_duplicate(session: Session) -> None:
    """The importer create-path helper returns a soft-deleted twin (despite the
    visibility filter) and ignores active rows."""
    from superset import db
    from superset.connectors.sqla.models import SqlaTable
    from superset.models.core import Database

    SqlaTable.metadata.create_all(session.get_bind())

    database = Database(database_name="sd_db", sqlalchemy_uri="sqlite://")
    twin = SqlaTable(table_name="t", schema="main", database=database)
    db.session.add_all([database, twin])
    db.session.flush()

    table = Table("t", "main")

    # Active row: not a soft-deleted twin.
    assert DatasetDAO.find_soft_deleted_logical_duplicate(database, table) is None

    # Soft-delete it: now found despite the visibility filter.
    twin.deleted_at = datetime(2026, 1, 1, 12, 0, 0)
    db.session.flush()
    found = DatasetDAO.find_soft_deleted_logical_duplicate(database, table)
    assert found is not None
    assert found.id == twin.id

    # Catalog mismatch: a soft-deleted row in a *different* (non-default)
    # catalog is not the same physical table, so the null-aware predicate must
    # exclude it. (sqlite has no default catalog, so an explicit "other_cat"
    # row must only match an "other_cat" probe.)
    other_catalog_twin = SqlaTable(
        table_name="t2",
        schema="main",
        catalog="other_cat",
        database=database,
        deleted_at=datetime(2026, 1, 1, 12, 0, 0),
    )
    db.session.add(other_catalog_twin)
    db.session.flush()
    assert (
        DatasetDAO.find_soft_deleted_logical_duplicate(
            database, Table("t2", "main", "my_cat")
        )
        is None
    )
    # Same explicit catalog: found.
    same_catalog = DatasetDAO.find_soft_deleted_logical_duplicate(
        database, Table("t2", "main", "other_cat")
    )
    assert same_catalog is not None
    assert same_catalog.id == other_catalog_twin.id


@freeze_time("2025-01-01 00:00:00")
@patch.object(DatasetDAO, "update_columns")
@patch.object(DatasetDAO, "update_metrics")
@patch.object(BaseDAO, "update")
@pytest.mark.parametrize(
    "attributes,expected_attributes",
    [
        (
            {
                "columns": [{"id": 1, "name": "col1"}],
                "metrics": [{"id": 1, "name": "metric1"}],
            },
            {"changed_on": datetime(2025, 1, 1, 0, 0, 0)},
        ),
        (
            {
                "columns": [{"id": 1, "name": "col1"}],
                "metrics": [{"id": 1, "name": "metric1"}],
                "description": "test description",
            },
            {
                "description": "test description",
                "changed_on": datetime(2025, 1, 1, 0, 0, 0),
            },
        ),
        (
            {
                "columns": [{"id": 1, "name": "col1"}],
            },
            {"changed_on": datetime(2025, 1, 1, 0, 0, 0)},
        ),
        (
            {
                "columns": [{"id": 1, "name": "col1"}],
                "description": "test description",
            },
            {
                "description": "test description",
                "changed_on": datetime(2025, 1, 1, 0, 0, 0),
            },
        ),
        (
            {
                "metrics": [{"id": 1, "name": "metric1"}],
            },
            {"changed_on": datetime(2025, 1, 1, 0, 0, 0)},
        ),
        (
            {
                "metrics": [{"id": 1, "name": "metric1"}],
                "description": "test description",
            },
            {
                "description": "test description",
                "changed_on": datetime(2025, 1, 1, 0, 0, 0),
            },
        ),
        (
            {"description": "test description"},
            {"description": "test description"},
        ),
    ],
)
def test_update_dataset_related_metadata_updates_changed_on(
    base_update_mock: MagicMock,
    update_metrics_mock: MagicMock,
    update_columns_mock: MagicMock,
    attributes: dict[str, Any],
    expected_attributes: dict[str, Any],
) -> None:
    """
    Test that the changed_on property is updated when a metric or column is updated.
    """
    item = MagicMock()
    DatasetDAO.update(item, copy.deepcopy(attributes))

    if "columns" in attributes:
        update_columns_mock.assert_called_once_with(
            item, attributes["columns"], override_columns=False, database=None
        )
    else:
        update_columns_mock.assert_not_called()

    if "metrics" in attributes:
        update_metrics_mock.assert_called_once_with(item, attributes["metrics"])
    else:
        update_metrics_mock.assert_not_called()

    base_update_mock.assert_called_once_with(item, expected_attributes)


def _mock_dataset(catalog: str | None, default_catalog: str) -> MagicMock:
    """A SqlaTable-shaped mock with controllable catalog values."""
    model = MagicMock()
    model.id = 1
    model.database_id = 7
    model.schema = "public"
    model.table_name = "users"
    model.catalog = catalog
    model.database.get_default_catalog.return_value = default_catalog
    return model


def test_has_active_logical_duplicate_normalizes_unset_catalog(
    app_context: None,
) -> None:
    """A row stored with ``catalog = None`` is matched against the database
    default catalog, the same rule ``validate_uniqueness`` applies.

    This is the gap the soft-delete reviews flagged: restore/re-import
    compared the raw stored ``catalog`` while create/update normalized it, so
    a soft-deleted ``catalog = NULL`` row and an active default-catalog twin
    could be treated as different physical tables.
    """
    model = _mock_dataset(catalog=None, default_catalog="default_cat")

    with patch("superset.daos.dataset.db") as mock_db:
        mock_db.session.query.return_value.filter.return_value.first.return_value = None

        assert DatasetDAO.has_active_logical_duplicate(model) is False

    # Normalization must consult the database default when catalog is unset.
    model.database.get_default_catalog.assert_called_once()


def test_has_active_logical_duplicate_keeps_explicit_catalog(
    app_context: None,
) -> None:
    """An explicit catalog is matched exactly, but the database default is still
    consulted: the null-aware predicate needs it to decide whether the explicit
    catalog *is* the default (and should therefore also match ``catalog IS
    NULL`` rows)."""
    model = _mock_dataset(catalog="explicit_cat", default_catalog="default_cat")

    with patch("superset.daos.dataset.db") as mock_db:
        mock_db.session.query.return_value.filter.return_value.first.return_value = None

        assert DatasetDAO.has_active_logical_duplicate(model) is False

    model.database.get_default_catalog.assert_called_once()


def test_has_active_logical_duplicate_true_when_twin_found(
    app_context: None,
) -> None:
    """A matching active row makes the helper report a duplicate."""
    model = _mock_dataset(catalog="explicit_cat", default_catalog="default_cat")

    with patch("superset.daos.dataset.db") as mock_db:
        mock_db.session.query.return_value.filter.return_value.first.return_value = (
            MagicMock()
        )

        assert DatasetDAO.has_active_logical_duplicate(model) is True


def test_has_active_logical_duplicate_never_bypasses_visibility(
    app_context: None,
) -> None:
    """Contract tripwire for the docstring's do-not-add-the-bypass clause.

    The helper's active-rows-only semantics come from the SoftDeleteMixin
    listener; wrapping the query in ``skip_visibility_filter`` — the file's
    dominant pattern, so a plausible future "consistency" edit — would
    broaden the check to soft-deleted rows and silently refuse legitimate
    restores of legacy twin pairs. The suite stays green under that
    mutation without this pin.
    """
    model = _mock_dataset(catalog=None, default_catalog="default_cat")

    with (
        patch("superset.daos.dataset.db") as mock_db,
        patch("superset.models.helpers.skip_visibility_filter") as bypass_spy,
    ):
        mock_db.session.query.return_value.filter.return_value.first.return_value = None
        DatasetDAO.has_active_logical_duplicate(model)

    bypass_spy.assert_not_called()


def test_override_columns_preserves_pks_and_ignores_payload_id(
    session: Session,
) -> None:
    """``_override_columns`` matches by natural key (column_name): a
    name-matched column keeps its live PK even when the payload carries a
    different ``id``, unchanged columns' ids survive a metadata refresh (so
    chart references by id stay valid), removed columns are deleted, and new
    columns are inserted."""
    from superset import db
    from superset.connectors.sqla.models import SqlaTable, TableColumn
    from superset.models.core import Database

    SqlaTable.metadata.create_all(session.get_bind())
    database = Database(database_name="ov_db", sqlalchemy_uri="sqlite://")
    table = SqlaTable(table_name="ov_t", schema="main", database=database)
    table.columns = [TableColumn(column_name="a"), TableColumn(column_name="b")]
    db.session.add_all([database, table])
    db.session.flush()
    a_id = next(c.id for c in table.columns if c.column_name == "a")

    # Keep "a" (payload carries a bogus id + a real change), drop "b", add "c".
    DatasetDAO._override_columns(
        table,
        [
            {"column_name": "a", "id": a_id + 9999, "verbose_name": "A!"},
            {"column_name": "c"},
        ],
    )
    db.session.flush()

    # Query fresh (new columns are added by FK, not via the relationship).
    cols = db.session.query(TableColumn).filter_by(table_id=table.id).all()
    by_name = {c.column_name: c for c in cols}
    # "b" removed, "c" inserted, "a" retained.
    assert set(by_name) == {"a", "c"}
    # "a" kept its original PK (payload id ignored) and took the change — this
    # is the property charts depend on across a metadata refresh.
    assert by_name["a"].id == a_id
    assert by_name["a"].verbose_name == "A!"


def test_override_columns_rename_flushes_delete_before_insert(
    session: Session,
) -> None:
    """A rename (old name removed, new name added) works: the removed column is
    flushed out before the new one is inserted, so it can't collide on
    ``UNIQUE(table_id, column_name)`` mid-flush (the MySQL case-insensitive
    edge; SQLite here just confirms the path is intact)."""
    from superset import db
    from superset.connectors.sqla.models import SqlaTable, TableColumn
    from superset.models.core import Database

    SqlaTable.metadata.create_all(session.get_bind())
    database = Database(database_name="ov_db2", sqlalchemy_uri="sqlite://")
    table = SqlaTable(table_name="ov_t2", schema="main", database=database)
    table.columns = [TableColumn(column_name="old")]
    db.session.add_all([database, table])
    db.session.flush()

    DatasetDAO._override_columns(table, [{"column_name": "new"}])
    db.session.flush()
    cols = db.session.query(TableColumn).filter_by(table_id=table.id).all()
    assert [c.column_name for c in cols] == ["new"]


def test_upsert_columns_allows_name_swap(session: Session) -> None:
    """A final-state-valid column name swap must not depend on UPDATE order."""
    from superset import db
    from superset.connectors.sqla.models import SqlaTable, TableColumn
    from superset.models.core import Database

    SqlaTable.metadata.create_all(session.get_bind())
    database = Database(database_name="swap_col_db", sqlalchemy_uri="sqlite://")
    table = SqlaTable(table_name="swap_col_t", schema="main", database=database)
    table.columns = [TableColumn(column_name="alpha"), TableColumn(column_name="beta")]
    db.session.add_all([database, table])
    db.session.flush()
    ids_by_name = {column.column_name: column.id for column in table.columns}

    DatasetDAO.update(
        table,
        {
            "columns": [
                {"id": ids_by_name["alpha"], "column_name": "beta"},
                {"id": ids_by_name["beta"], "column_name": "alpha"},
            ]
        },
    )

    columns = db.session.query(TableColumn).filter_by(table_id=table.id).all()
    assert {column.id: column.column_name for column in columns} == {
        ids_by_name["alpha"]: "beta",
        ids_by_name["beta"]: "alpha",
    }


def test_upsert_columns_can_reuse_a_renamed_column_name(session: Session) -> None:
    """A new column can take the old name of a column renamed in the same PUT."""
    from superset import db
    from superset.connectors.sqla.models import SqlaTable, TableColumn
    from superset.models.core import Database

    SqlaTable.metadata.create_all(session.get_bind())
    database = Database(
        database_name="rename_insert_col_db", sqlalchemy_uri="sqlite://"
    )
    table = SqlaTable(
        table_name="rename_insert_col_t", schema="main", database=database
    )
    table.columns = [TableColumn(column_name="alpha")]
    db.session.add_all([database, table])
    db.session.flush()
    old_id = table.columns[0].id

    DatasetDAO.update(
        table,
        {
            "columns": [
                {"id": old_id, "column_name": "beta"},
                {"column_name": "alpha"},
            ]
        },
    )

    columns = db.session.query(TableColumn).filter_by(table_id=table.id).all()
    assert len(columns) == 2
    assert (
        next(column for column in columns if column.id == old_id).column_name == "beta"
    )
    assert (
        next(column for column in columns if column.id != old_id).column_name == "alpha"
    )


def test_upsert_columns_can_reuse_a_deleted_name(session: Session) -> None:
    """A renamed column can take the name of a column removed in the same PUT."""
    from superset import db
    from superset.connectors.sqla.models import SqlaTable, TableColumn
    from superset.models.core import Database

    SqlaTable.metadata.create_all(session.get_bind())
    database = Database(database_name="replace_col_db", sqlalchemy_uri="sqlite://")
    table = SqlaTable(table_name="replace_col_t", schema="main", database=database)
    table.columns = [
        TableColumn(column_name="kept"),
        TableColumn(column_name="removed"),
    ]
    db.session.add_all([database, table])
    db.session.flush()
    kept_id = next(
        column.id for column in table.columns if column.column_name == "kept"
    )

    DatasetDAO.update(
        table,
        {"columns": [{"id": kept_id, "column_name": "removed"}]},
    )

    columns = db.session.query(TableColumn).filter_by(table_id=table.id).all()
    assert [(column.id, column.column_name) for column in columns] == [
        (kept_id, "removed")
    ]


def test_update_metrics_allows_name_swap(session: Session) -> None:
    """A final-state-valid metric name swap must not depend on UPDATE order."""
    from superset import db
    from superset.connectors.sqla.models import SqlaTable, SqlMetric
    from superset.models.core import Database

    SqlaTable.metadata.create_all(session.get_bind())
    database = Database(database_name="swap_metric_db", sqlalchemy_uri="sqlite://")
    table = SqlaTable(table_name="swap_metric_t", schema="main", database=database)
    table.metrics = [
        SqlMetric(metric_name="alpha", expression="COUNT(*)"),
        SqlMetric(metric_name="beta", expression="SUM(value)"),
    ]
    db.session.add_all([database, table])
    db.session.flush()
    ids_by_name = {metric.metric_name: metric.id for metric in table.metrics}

    DatasetDAO.update(
        table,
        {
            "metrics": [
                {"id": ids_by_name["alpha"], "metric_name": "beta"},
                {"id": ids_by_name["beta"], "metric_name": "alpha"},
            ]
        },
    )

    metrics = db.session.query(SqlMetric).filter_by(table_id=table.id).all()
    assert {metric.id: metric.metric_name for metric in metrics} == {
        ids_by_name["alpha"]: "beta",
        ids_by_name["beta"]: "alpha",
    }


def test_update_metrics_can_reuse_a_renamed_metric_name(session: Session) -> None:
    """A new metric can take the old name of a metric renamed in the same PUT."""
    from superset import db
    from superset.connectors.sqla.models import SqlaTable, SqlMetric
    from superset.models.core import Database

    SqlaTable.metadata.create_all(session.get_bind())
    database = Database(
        database_name="rename_insert_metric_db", sqlalchemy_uri="sqlite://"
    )
    table = SqlaTable(
        table_name="rename_insert_metric_t", schema="main", database=database
    )
    table.metrics = [SqlMetric(metric_name="alpha", expression="COUNT(*)")]
    db.session.add_all([database, table])
    db.session.flush()
    old_id = table.metrics[0].id

    DatasetDAO.update(
        table,
        {
            "metrics": [
                {"id": old_id, "metric_name": "beta"},
                {"metric_name": "alpha", "expression": "SUM(value)"},
            ]
        },
    )

    metrics = db.session.query(SqlMetric).filter_by(table_id=table.id).all()
    assert len(metrics) == 2
    assert (
        next(metric for metric in metrics if metric.id == old_id).metric_name == "beta"
    )
    assert (
        next(metric for metric in metrics if metric.id != old_id).metric_name == "alpha"
    )


def test_update_metrics_can_reuse_a_deleted_name(session: Session) -> None:
    """A new metric can reuse the name of a metric removed in the same PUT."""
    from superset import db
    from superset.connectors.sqla.models import SqlaTable, SqlMetric
    from superset.models.core import Database

    SqlaTable.metadata.create_all(session.get_bind())
    database = Database(database_name="replace_metric_db", sqlalchemy_uri="sqlite://")
    table = SqlaTable(table_name="replace_metric_t", schema="main", database=database)
    table.metrics = [SqlMetric(metric_name="reused", expression="COUNT(*)")]
    db.session.add_all([database, table])
    db.session.flush()
    old_uuid = table.metrics[0].uuid

    DatasetDAO.update(
        table,
        {"metrics": [{"metric_name": "reused", "expression": "SUM(value)"}]},
    )

    metrics = db.session.query(SqlMetric).filter_by(table_id=table.id).all()
    assert len(metrics) == 1
    assert metrics[0].uuid != old_uuid
    assert metrics[0].metric_name == "reused"
    assert metrics[0].expression == "SUM(value)"


def test_explicit_metric_delete_can_be_replaced_by_name(session: Session) -> None:
    """An explicit delete releases its name before same-request insertion."""
    from superset import db
    from superset.connectors.sqla.models import SqlaTable, SqlMetric
    from superset.models.core import Database

    SqlaTable.metadata.create_all(session.get_bind())
    database = Database(database_name="explicit_replace_db", sqlalchemy_uri="sqlite://")
    table = SqlaTable(table_name="explicit_replace_t", schema="main", database=database)
    table.metrics = [SqlMetric(metric_name="reused", expression="COUNT(*)")]
    db.session.add_all([database, table])
    db.session.flush()
    old_id = table.metrics[0].id
    old_uuid = table.metrics[0].uuid

    DatasetDAO.update(
        table,
        {
            "metrics": [
                {
                    "id": old_id,
                    "metric_name": "reused",
                    "expression": "COUNT(*)",
                },
                {"metric_name": "reused", "expression": "SUM(value)"},
            ]
        },
        delete_metric_ids={old_id},
    )

    metrics = db.session.query(SqlMetric).filter_by(table_id=table.id).all()
    assert len(metrics) == 1
    assert metrics[0].uuid != old_uuid
    assert metrics[0].metric_name == "reused"
    assert metrics[0].expression == "SUM(value)"


def test_upsert_columns_clears_a_dangling_partition_mapping(
    session: Session,
) -> None:
    """The upsert path deletes every column the payload omits — including, when
    a metadata sync drops it, the dataset's partition column. The mapping has to
    be cleared with it, exactly as on the ``override_columns=true`` path."""
    from superset import db
    from superset.connectors.sqla.models import SqlaTable, TableColumn
    from superset.models.core import Database

    SqlaTable.metadata.create_all(session.get_bind())
    database = Database(database_name="pm_db", sqlalchemy_uri="sqlite://")
    table = SqlaTable(table_name="pm_t", schema="main", database=database)
    table.columns = [
        TableColumn(column_name="event_time"),
        TableColumn(column_name="dt_epoch"),
    ]
    table.partition_column = "dt_epoch"
    table.partition_mapped_column = "event_time"
    db.session.add_all([database, table])
    db.session.flush()
    event_time_id = next(c.id for c in table.columns if c.column_name == "event_time")

    # The payload keeps only "event_time", so "dt_epoch" is deleted. Driven
    # through `update` rather than `update_columns`, because the repair runs
    # after the dataset-level attributes land: the names it compares against
    # the surviving columns can themselves be part of the same request.
    DatasetDAO.update(
        table,
        {"columns": [{"id": event_time_id, "column_name": "event_time"}]},
    )
    db.session.flush()

    assert table.partition_column is None
    assert table.partition_mapped_column is None


def test_upsert_columns_keeps_a_live_partition_mapping(session: Session) -> None:
    """A payload that keeps both columns must leave the mapping alone."""
    from superset import db
    from superset.connectors.sqla.models import SqlaTable, TableColumn
    from superset.models.core import Database

    SqlaTable.metadata.create_all(session.get_bind())
    database = Database(database_name="pm_db2", sqlalchemy_uri="sqlite://")
    table = SqlaTable(table_name="pm_t2", schema="main", database=database)
    table.columns = [
        TableColumn(column_name="event_time"),
        TableColumn(column_name="dt_epoch"),
    ]
    table.partition_column = "dt_epoch"
    table.partition_mapped_column = "event_time"
    db.session.add_all([database, table])
    db.session.flush()
    ids = {c.column_name: c.id for c in table.columns}

    DatasetDAO.update(
        table,
        {
            "columns": [
                {"id": ids["event_time"], "verbose_name": "Event time"},
                {"id": ids["dt_epoch"]},
            ]
        },
    )
    db.session.flush()

    assert table.partition_column == "dt_epoch"
    assert table.partition_mapped_column == "event_time"


def test_a_renamed_partition_column_keeps_the_mapping(session: Session) -> None:
    """
    One PUT renames `old_part` to `new_part` and updates `partition_column` to
    match. The repair used to run before the scalars landed, so it read the
    *persisted* `old_part`, failed to find it among the surviving columns, and
    nulled both ends of the mapping. `BaseDAO.update` then restored only the
    keys the request carried -- `partition_column` -- so the override stayed
    lost, and the unmapped-transform pass resolved the mapping to the default
    datetime column and deleted `country`'s transform. A rename silently
    became a re-point.
    """
    from superset import db
    from superset.connectors.sqla.models import SqlaTable, TableColumn
    from superset.models.core import Database

    SqlaTable.metadata.create_all(session.get_bind())
    database = Database(database_name="pm_rename_db", sqlalchemy_uri="sqlite://")
    table = SqlaTable(
        table_name="pm_rename",
        schema="main",
        database=database,
        main_dttm_col="event_time",
    )
    table.columns = [
        TableColumn(column_name="event_time"),
        TableColumn(column_name="old_part"),
        TableColumn(column_name="country"),
    ]
    table.partition_column = "old_part"
    table.partition_mapped_column = "country"
    for column in table.columns:
        if column.column_name == "country":
            column.partition_value_transform = "lower(:value)"
    db.session.add_all([database, table])
    db.session.flush()
    ids = {c.column_name: c.id for c in table.columns}

    # Note: no `partition_mapped_column`. That is what makes this reachable --
    # the editor always sends both scalars, so only an API caller gets here.
    DatasetDAO.update(
        table,
        {
            "partition_column": "new_part",
            "columns": [
                {"id": ids["event_time"], "column_name": "event_time"},
                {"id": ids["old_part"], "column_name": "new_part"},
                {
                    "id": ids["country"],
                    "column_name": "country",
                    "partition_value_transform": "lower(:value)",
                },
            ],
        },
    )
    db.session.flush()

    assert table.partition_column == "new_part"
    assert table.partition_mapped_column == "country"
    transforms = {c.column_name: c.partition_value_transform for c in table.columns}
    assert transforms["country"] == "lower(:value)"


def test_a_removed_partition_column_still_clears_the_mapping(
    session: Session,
) -> None:
    """
    The counterpart, and the behaviour the repair exists for: a sync that
    genuinely drops the partition column without naming a replacement still
    clears both ends.
    """
    from superset import db
    from superset.connectors.sqla.models import SqlaTable, TableColumn
    from superset.models.core import Database

    SqlaTable.metadata.create_all(session.get_bind())
    database = Database(database_name="pm_drop_db", sqlalchemy_uri="sqlite://")
    table = SqlaTable(table_name="pm_drop", schema="main", database=database)
    table.columns = [
        TableColumn(column_name="event_time"),
        TableColumn(column_name="dt_epoch"),
    ]
    table.partition_column = "dt_epoch"
    table.partition_mapped_column = "event_time"
    db.session.add_all([database, table])
    db.session.flush()
    ids = {c.column_name: c.id for c in table.columns}

    DatasetDAO.update(
        table,
        {"columns": [{"id": ids["event_time"], "column_name": "event_time"}]},
    )
    db.session.flush()

    assert table.partition_column is None
    assert table.partition_mapped_column is None


def test_a_removed_mapped_column_clears_only_the_override(session: Session) -> None:
    """
    Losing the mapped column drops the override and keeps the partition
    column, so the mapping falls back to the default datetime column rather
    than disappearing.
    """
    from superset import db
    from superset.connectors.sqla.models import SqlaTable, TableColumn
    from superset.models.core import Database

    SqlaTable.metadata.create_all(session.get_bind())
    database = Database(database_name="pm_drop2_db", sqlalchemy_uri="sqlite://")
    table = SqlaTable(
        table_name="pm_drop2",
        schema="main",
        database=database,
        main_dttm_col="event_time",
    )
    table.columns = [
        TableColumn(column_name="event_time"),
        TableColumn(column_name="dt_epoch"),
        TableColumn(column_name="country"),
    ]
    table.partition_column = "dt_epoch"
    table.partition_mapped_column = "country"
    db.session.add_all([database, table])
    db.session.flush()
    ids = {c.column_name: c.id for c in table.columns}

    DatasetDAO.update(
        table,
        {
            "columns": [
                {"id": ids["event_time"], "column_name": "event_time"},
                {"id": ids["dt_epoch"], "column_name": "dt_epoch"},
            ]
        },
    )
    db.session.flush()

    assert table.partition_column == "dt_epoch"
    assert table.partition_mapped_column is None


def _mapped_dataset(session: Session, name: str) -> Any:
    """
    A dataset whose mapping sits explicitly on ``event_time2``.

    ``event_time`` is the default datetime column, so it is what the mapping
    falls back to the moment the override is cleared -- which is exactly why it
    must not be allowed to hold a transform of its own while the override is
    somewhere else.
    """
    from superset import db
    from superset.connectors.sqla.models import SqlaTable, TableColumn
    from superset.models.core import Database

    SqlaTable.metadata.create_all(session.get_bind())
    database = Database(database_name=f"{name}_db", sqlalchemy_uri="sqlite://")
    table = SqlaTable(table_name=name, schema="main", database=database)
    table.columns = [
        TableColumn(column_name="event_time"),
        TableColumn(column_name="event_time2"),
        TableColumn(column_name="dt_epoch"),
    ]
    table.main_dttm_col = "event_time"
    table.partition_column = "dt_epoch"
    table.partition_mapped_column = "event_time2"
    db.session.add_all([database, table])
    db.session.flush()
    return table


def _transforms(table: Any) -> dict[str, Any]:
    return {
        column.column_name: (
            column.partition_value_transform,
            bool(column.partition_transform_is_monotonic),
        )
        for column in table.columns
    }


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_update_drops_a_transform_the_mapping_does_not_mirror(
    session: Session,
) -> None:
    """
    Only the mapped column may hold a transform, whoever is writing.

    The editor enforces this client-side, but a PUT or an import bypasses the
    editor entirely, and a transform parked on any other column is invisible --
    no row but the mapped one renders it -- while still being saved.
    """
    from superset import db

    table = _mapped_dataset(session, "pfm_api1")
    ids = {c.column_name: c.id for c in table.columns}

    DatasetDAO.update(
        table,
        {
            "columns": [
                {
                    "id": ids["event_time"],
                    "partition_value_transform": "unix_timestamp(:value)",
                    "partition_transform_is_monotonic": True,
                },
                {
                    "id": ids["event_time2"],
                    "partition_value_transform": "to_unixtime(:value)",
                    "partition_transform_is_monotonic": True,
                },
                {"id": ids["dt_epoch"]},
            ]
        },
    )
    db.session.flush()

    assert _transforms(table) == {
        "event_time": (None, False),
        "event_time2": ("to_unixtime(:value)", True),
        "dt_epoch": (None, False),
    }


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_clearing_the_override_cannot_resurrect_a_transform(
    session: Session,
) -> None:
    """
    The API half of BUG-1.

    A null override means "follow the default datetime column", so clearing it
    moves the mapping to ``event_time``. That is fine on its own -- what must
    never happen is the move landing on a transform nobody chose, turning a
    request to drop a mapping into a request to activate a different one.
    """
    from superset import db

    table = _mapped_dataset(session, "pfm_api2")
    ids = {c.column_name: c.id for c in table.columns}

    # A caller tries to park a transform on the fallback column.
    DatasetDAO.update(
        table,
        {
            "columns": [
                {
                    "id": ids["event_time"],
                    "partition_value_transform": "unix_timestamp(:value)",
                    "partition_transform_is_monotonic": True,
                },
                {
                    "id": ids["event_time2"],
                    "partition_value_transform": "to_unixtime(:value)",
                },
                {"id": ids["dt_epoch"]},
            ]
        },
    )
    db.session.flush()

    DatasetDAO.update(table, {"partition_mapped_column": None})
    db.session.flush()

    assert table.partition_mapped_column is None
    # The mapping now follows `event_time`, and finds nothing there to mirror.
    assert _transforms(table)["event_time"] == (None, False)
    assert table.partition_filter_mapping_summary["active"] is False


def _park_transform(table: Any, column_name: str, transform: str) -> None:
    """
    Write a transform straight onto a column, around `DatasetDAO.update`.

    The shape of data this feature has to cope with but cannot have produced:
    rows stored before the cleanup existed. The flag-off window used to be a
    second source, until `drop_unmapped_value_transforms` closed it -- a
    partial payload that says nothing about a column's transform still leaves
    the stored one alone, which is the state this stands in for. Going through
    the DAO instead would let the cleanup run and there would be nothing
    parked.
    """
    from superset import db

    for column in table.columns:
        if column.column_name == column_name:
            column.partition_value_transform = transform
            column.partition_transform_is_monotonic = True
    db.session.flush()


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
@pytest.mark.parametrize(
    ("name", "mapping_change"),
    [
        ("pfm_parked1", {"partition_mapped_column": None}),
        ("pfm_parked2", {"partition_mapped_column": "event_time"}),
    ],
    ids=["remove", "re-point"],
)
def test_a_mapping_change_disarms_a_transform_parked_in_storage(
    session: Session,
    name: str,
    mapping_change: dict[str, Any],
) -> None:
    """
    Removing or re-pointing a mapping never activates a transform nobody saw.

    The cleanup skips the mapped column, so running it only after the update
    skipped the column the update had just mapped -- and whatever was parked
    there became the mapping, which is the one thing dropping a mapping must
    not do. Both doors onto `event_time` are the same bug: clearing the
    override falls back to it, and naming it explicitly moves to it.
    """
    from superset import db

    table = _mapped_dataset(session, name)
    # `event_time2` holds the mapping's own transform; `event_time` holds one
    # no current code path would have left there.
    _park_transform(table, "event_time2", "to_unixtime(:value)")
    _park_transform(table, "event_time", "unix_timestamp(:value)")

    DatasetDAO.update(table, dict(mapping_change))
    db.session.flush()

    assert _transforms(table) == {
        "event_time": (None, False),
        "event_time2": (None, False),
        "dt_epoch": (None, False),
    }
    assert table.partition_filter_mapping_summary["active"] is False


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_a_transform_supplied_with_the_mapping_it_arms_survives(
    session: Session,
) -> None:
    """
    The limit of the rule above: clearing is for transforms the owner did not
    choose, and one sent in the same request is one they did.

    The pre-update pass clears what is parked, `update_columns` then writes
    what the request carries, and the post-update pass keeps it because it is
    now the mapped column's.
    """
    from superset import db

    table = _mapped_dataset(session, "pfm_parked3")
    ids = {c.column_name: c.id for c in table.columns}
    _park_transform(table, "event_time", "unix_timestamp(:value)")

    DatasetDAO.update(
        table,
        {
            "partition_mapped_column": "event_time",
            "columns": [
                {
                    "id": ids["event_time"],
                    "partition_value_transform": "to_unixtime(:value)",
                    "partition_transform_is_monotonic": True,
                },
                {"id": ids["event_time2"]},
                {"id": ids["dt_epoch"]},
            ],
        },
    )
    db.session.flush()

    assert _transforms(table)["event_time"] == ("to_unixtime(:value)", True)
    assert table.partition_filter_mapping_summary["active"] is True


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_a_save_that_cannot_move_the_mapping_keeps_a_parked_transform(
    session: Session,
) -> None:
    """
    A description-only save still discards nothing.

    Clearing costs stored configuration, so it is owed only to requests that
    can change which column is mirrored. This one cannot, and the transform it
    leaves parked is inert until something does -- at which point the pair of
    cleanups above disarms it.
    """
    from superset import db

    table = _mapped_dataset(session, "pfm_parked4")
    _park_transform(table, "event_time", "unix_timestamp(:value)")

    DatasetDAO.update(table, {"description": "unrelated edit"})
    db.session.flush()

    assert _transforms(table)["event_time"] == ("unix_timestamp(:value)", True)


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_repointing_the_default_datetime_column_leaves_nothing_behind(
    session: Session,
) -> None:
    """
    The API half of BUG-2.

    While the mapping follows the default datetime column, re-pointing that
    column moves the mapping. The transform must not stay behind on the old
    column, where it is invisible and still saved.
    """
    from superset import db

    table = _mapped_dataset(session, "pfm_api3")
    ids = {c.column_name: c.id for c in table.columns}
    DatasetDAO.update(
        table,
        {
            "partition_mapped_column": None,
            "columns": [
                {
                    "id": ids["event_time"],
                    "partition_value_transform": "unix_timestamp(:value)",
                    "partition_transform_is_monotonic": True,
                },
                {"id": ids["event_time2"]},
                {"id": ids["dt_epoch"]},
            ],
        },
    )
    db.session.flush()
    assert _transforms(table)["event_time"] == ("unix_timestamp(:value)", True)

    DatasetDAO.update(table, {"main_dttm_col": "event_time2"})
    db.session.flush()

    assert _transforms(table)["event_time"] == (None, False)


@with_feature_flags(PARTITION_FILTER_MAPPING=False)
def test_an_incoming_transform_is_refused_its_parking_space_with_the_flag_off(
    session: Session,
) -> None:
    """
    NEW-R11-01's second writer.

    The two model-level passes stand down with the flag off, and rightly: they
    discard *stored* configuration, and with nothing mirroring that is pure
    loss. What that left behind was a way to park a transform on a column the
    mapping does not mirror -- unreadable while the flag was off, and then the
    flag went on, the mapping resolved onto that column, and filters started
    mirroring an expression nobody authored. QA reached it from the editor
    afterwards with two clicks and no typing: a range filter returned 181 rows
    instead of 183, with the pruning indicator still green.

    A value this request is asking to write is a different question from one
    already in storage, and only the second is the flag's business -- see the
    test below for that half. `event_time2` holds the mapping here, so
    `event_time` may not hold a transform whatever the flag says.
    """
    from superset import db

    table = _mapped_dataset(session, "pfm_api4")
    ids = {c.column_name: c.id for c in table.columns}

    DatasetDAO.update(
        table,
        {
            "columns": [
                {
                    "id": ids["event_time"],
                    "partition_value_transform": "unix_timestamp(:value)",
                },
                {"id": ids["event_time2"]},
                {"id": ids["dt_epoch"]},
            ]
        },
    )
    db.session.flush()

    assert _transforms(table)["event_time"] == (None, False)


@with_feature_flags(PARTITION_FILTER_MAPPING=False)
def test_a_stored_transform_the_request_omits_survives_the_flag_being_off(
    session: Session,
) -> None:
    """
    The boundary of the correction above, and why the model-level passes keep
    their feature-flag gate rather than losing it.

    "Incoming" is the whole scope. A column this request names without saying
    anything about its transform keeps the one it has: dropping that would mean
    a client which GETs the dataset and PUTs back a partial payload silently
    discarding an operator's configuration on a deployment that never turned
    the feature on. It stays inert until a request that can move the mapping
    arrives with the feature on, which is what the pair of passes is for.
    """
    from superset import db

    table = _mapped_dataset(session, "pfm_api4b")
    ids = {c.column_name: c.id for c in table.columns}
    _park_transform(table, "event_time", "unix_timestamp(:value)")

    DatasetDAO.update(
        table,
        {
            "columns": [
                {"id": ids["event_time"]},
                {"id": ids["event_time2"]},
                {"id": ids["dt_epoch"]},
            ]
        },
    )
    db.session.flush()

    assert _transforms(table)["event_time"] == ("unix_timestamp(:value)", True)


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_clearing_the_partition_column_disarms_the_transforms_too(
    session: Session,
) -> None:
    """
    With no partition column there is no mapped column, so no column may hold a
    transform.

    The same argument `nextMappedColumnOverride` makes about the override in the
    editor: a value left behind here does nothing now and silently re-arms the
    next partition column the owner picks.
    """
    from superset import db

    table = _mapped_dataset(session, "pfm_api5")
    ids = {c.column_name: c.id for c in table.columns}
    DatasetDAO.update(
        table,
        {
            "columns": [
                {
                    "id": ids["event_time2"],
                    "partition_value_transform": "to_unixtime(:value)",
                    "partition_transform_is_monotonic": True,
                },
                {"id": ids["event_time"]},
                {"id": ids["dt_epoch"]},
            ]
        },
    )
    db.session.flush()
    assert _transforms(table)["event_time2"] == ("to_unixtime(:value)", True)

    DatasetDAO.update(table, {"partition_column": None})
    db.session.flush()

    assert _transforms(table)["event_time2"] == (None, False)


def _partition_mapped_table(session: Session) -> Any:
    """A dataset mirroring `event_time` onto `dt_epoch` through a transform."""
    from superset import db
    from superset.connectors.sqla.models import SqlaTable, TableColumn
    from superset.models.core import Database

    SqlaTable.metadata.create_all(session.get_bind())
    database = Database(database_name="pfm_dao_db", sqlalchemy_uri="sqlite://")
    table = SqlaTable(table_name="pfm_dao_t", schema="main", database=database)
    table.main_dttm_col = "event_time"
    table.columns = [
        TableColumn(
            column_name="event_time",
            is_dttm=True,
            partition_value_transform="unix_timestamp(:value)",
            partition_transform_is_monotonic=True,
        ),
        TableColumn(column_name="dt_epoch"),
        TableColumn(column_name="country"),
    ]
    table.partition_column = "dt_epoch"
    db.session.add_all([database, table])
    db.session.flush()
    return table


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_an_unrelated_save_leaves_a_stray_transform_alone(session: Session) -> None:
    """
    Clearing discards stored configuration, so it only runs when the request can
    change which column is mirrored. Running it on every write meant a
    description-only PUT -- or a client that GETs the dataset and PUTs it back
    unchanged -- silently dropped a transform parked on a non-mapped column.
    """
    from superset import db
    from superset.connectors.sqla.models import TableColumn

    table = _partition_mapped_table(session)
    stray = next(c for c in table.columns if c.column_name == "country")
    stray.partition_value_transform = "lower(:value)"
    db.session.flush()

    DatasetDAO.update(table, {"description": "unrelated edit"})
    db.session.flush()

    by_name = {
        column.column_name: column
        for column in db.session.query(TableColumn).filter_by(table_id=table.id)
    }
    assert by_name["country"].partition_value_transform == "lower(:value)"


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_repointing_the_mapping_still_clears_a_stray_transform(
    session: Session,
) -> None:
    """The guard narrows when clearing runs, not whether it works."""
    from superset import db
    from superset.connectors.sqla.models import TableColumn

    table = _partition_mapped_table(session)
    stray = next(c for c in table.columns if c.column_name == "country")
    stray.partition_value_transform = "lower(:value)"
    db.session.flush()

    DatasetDAO.update(table, {"partition_mapped_column": "event_time"})
    db.session.flush()

    by_name = {
        column.column_name: column
        for column in db.session.query(TableColumn).filter_by(table_id=table.id)
    }
    assert by_name["country"].partition_value_transform is None
    assert by_name["event_time"].partition_value_transform == "unix_timestamp(:value)"


@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_a_transform_on_a_column_added_in_the_same_request_is_cleared(
    session: Session,
) -> None:
    """
    `_upsert_columns` inserts a new column by FK rather than through the
    `columns` relationship, and `BaseDAO.update` does not flush -- so a column
    created *and* given a transform in one request was invisible to the clearing
    loop and kept it, waiting for the mapping to resolve back to it.
    """
    from superset import db
    from superset.connectors.sqla.models import TableColumn

    table = _partition_mapped_table(session)
    existing = {
        column.column_name: column.id
        for column in db.session.query(TableColumn).filter_by(table_id=table.id)
    }

    DatasetDAO.update(
        table,
        {
            "columns": [
                {"column_name": "event_time", "id": existing["event_time"]},
                {"column_name": "dt_epoch", "id": existing["dt_epoch"]},
                {
                    "column_name": "region_key",
                    "partition_value_transform": "lower(:value)",
                    "partition_transform_is_monotonic": True,
                },
            ],
        },
    )
    db.session.flush()

    by_name = {
        column.column_name: column
        for column in db.session.query(TableColumn).filter_by(table_id=table.id)
    }
    assert by_name["region_key"].partition_value_transform is None
    assert by_name["region_key"].partition_transform_is_monotonic is False


def _renamable_mapping(session: Session, name: str) -> Any:
    from superset import db
    from superset.connectors.sqla.models import SqlaTable, TableColumn
    from superset.models.core import Database

    SqlaTable.metadata.create_all(session.get_bind())
    database = Database(database_name=f"{name}_db", sqlalchemy_uri="sqlite://")
    table = SqlaTable(
        table_name=name, schema="main", database=database, main_dttm_col="event_time"
    )
    table.columns = [
        TableColumn(column_name="event_time"),
        TableColumn(column_name="dt_part"),
        TableColumn(column_name="country", partition_value_transform="lower(:value)"),
    ]
    table.partition_column = "dt_part"
    table.partition_mapped_column = "country"
    db.session.add_all([database, table])
    db.session.flush()
    return table


@pytest.mark.parametrize("echo", [False, True], ids=["omitted", "echoed"])
@pytest.mark.parametrize("renamed", ["dt_part", "country"])
@with_feature_flags(PARTITION_FILTER_MAPPING=True)
def test_a_rename_in_place_carries_the_mapping_with_it(
    session: Session, renamed: str, echo: bool
) -> None:
    """
    The mapping stores column names; the upsert path identifies a column by id
    and lets the same request rename it. Unfollowed, renaming the partition
    column dropped the whole mapping, and renaming the mapped column dropped the
    override -- re-pointing the mapping at `main_dttm_col` and deleting the
    renamed column's transform.

    Followed whether the request omits the reference or echoes the stored name
    back, which is what the dataset editor sends on every save.
    """
    from superset import db

    table = _renamable_mapping(session, f"rn_{renamed}_{echo}")
    ids = {c.column_name: c.id for c in table.columns}
    attributes: dict[str, Any] = {
        "columns": [
            {
                "id": ids[name],
                "column_name": f"{name}_v2" if name == renamed else name,
                **(
                    {"partition_value_transform": "lower(:value)"}
                    if name == "country"
                    else {}
                ),
            }
            for name in ("event_time", "dt_part", "country")
        ]
    }
    if echo:
        attributes["partition_column"] = "dt_part"
        attributes["partition_mapped_column"] = "country"

    DatasetDAO.update(table, attributes)
    db.session.flush()

    assert table.partition_column == (
        "dt_part_v2" if renamed == "dt_part" else "dt_part"
    )
    assert table.partition_mapped_column == (
        "country_v2" if renamed == "country" else "country"
    )
    mapped = table.partition_mapped_column
    assert {c.column_name: c.partition_value_transform for c in table.columns}[
        mapped
    ] == "lower(:value)"


def test_a_rename_does_not_override_a_reference_the_request_sets(
    session: Session,
) -> None:
    """A request that names a different column has said what it wants."""
    from superset import db

    table = _renamable_mapping(session, "rn_explicit")
    ids = {c.column_name: c.id for c in table.columns}

    DatasetDAO.update(
        table,
        {
            "partition_mapped_column": "event_time",
            "columns": [
                {"id": ids["event_time"], "column_name": "event_time"},
                {"id": ids["dt_part"], "column_name": "dt_part"},
                {"id": ids["country"], "column_name": "country_v2"},
            ],
        },
    )
    db.session.flush()

    assert table.partition_mapped_column == "event_time"


def test_follow_partition_column_renames_skips_override_columns(
    session: Session,
) -> None:
    """`override_columns=true` matches by name, so a rename is another column."""
    from superset.connectors.sqla.partition_mapping import (
        follow_partition_column_renames,
    )

    table = _renamable_mapping(session, "rn_override")
    ids = {c.column_name: c.id for c in table.columns}
    attributes = {
        "override_columns": True,
        "columns": [{"id": ids["dt_part"], "column_name": "dt_part_v2"}],
    }

    assert follow_partition_column_renames(table, attributes) is attributes


def test_related_objects_include_dashboards_filtering_on_the_dataset(
    session: Session,
) -> None:
    """
    A dashboard whose native filter targets a dataset depends on it even when no
    chart on the dashboard (or anywhere) is built on that dataset, so both the
    single and bulk related-objects lookups must list it.
    """
    from superset import db
    from superset.connectors.sqla.models import SqlaTable
    from superset.models.core import Database
    from superset.models.dashboard import Dashboard
    from superset.utils import json

    Dashboard.metadata.create_all(session.get_bind())

    database = Database(database_name="my_db", sqlalchemy_uri="sqlite://")
    filter_only_dataset = SqlaTable(
        table_name="filter_only", schema="main", database=database
    )
    unused_dataset = SqlaTable(table_name="unused", schema="main", database=database)
    db.session.add_all([database, filter_only_dataset, unused_dataset])
    db.session.flush()

    dashboard = Dashboard(
        dashboard_title="filtered_dashboard",
        slug="filtered-dashboard",
        json_metadata=json.dumps(
            {
                "native_filter_configuration": [
                    {
                        "id": "NATIVE_FILTER-1",
                        "filterType": "filter_select",
                        "targets": [
                            {
                                "datasetId": filter_only_dataset.id,
                                "column": {"name": "category"},
                            }
                        ],
                    }
                ]
            }
        ),
    )
    db.session.add(dashboard)
    db.session.flush()

    single = DatasetDAO.get_related_objects(filter_only_dataset.id)
    bulk = DatasetDAO.get_related_objects_for_datasets(
        [filter_only_dataset.id, unused_dataset.id]
    )

    assert single["charts"] == []
    assert [d.id for d in single["dashboards"]] == [dashboard.id]
    assert [d.id for d in bulk["dashboards"]] == [dashboard.id]
    assert DatasetDAO.get_related_objects(unused_dataset.id)["dashboards"] == []


def _make_dashboard(
    title: str,
    json_metadata: str | None,
    charts: list[Any] | None = None,
) -> Any:
    from superset.models.dashboard import Dashboard

    return Dashboard(
        dashboard_title=title,
        slug=title,
        json_metadata=json_metadata,
        slices=charts or [],
    )


def _native_filter_metadata(dataset_id: Any) -> str:
    from superset.utils import json

    return json.dumps(
        {
            "native_filter_configuration": [
                {"id": "NATIVE_FILTER-1", "targets": [{"datasetId": dataset_id}]}
            ]
        }
    )


def _related_dataset(session: Session) -> Any:
    from superset import db
    from superset.connectors.sqla.models import SqlaTable
    from superset.models.core import Database
    from superset.models.dashboard import Dashboard

    Dashboard.metadata.create_all(session.get_bind())
    database = Database(database_name="my_db", sqlalchemy_uri="sqlite://")
    dataset = SqlaTable(table_name="related", schema="main", database=database)
    db.session.add_all([database, dataset])
    db.session.flush()
    return dataset


def test_related_objects_list_a_dashboard_once_when_charts_and_filters_match(
    session: Session,
) -> None:
    from superset import db
    from superset.models.slice import Slice

    dataset = _related_dataset(session)
    chart = Slice(
        slice_name="chart",
        datasource_id=dataset.id,
        datasource_type="table",
        viz_type="table",
    )
    db.session.add(chart)
    db.session.flush()
    both = _make_dashboard("both", _native_filter_metadata(dataset.id), [chart])
    chart_only = _make_dashboard("chart_only", None, [chart])
    db.session.add_all([both, chart_only])
    db.session.flush()

    related = DatasetDAO.get_related_objects(dataset.id)

    assert [c.id for c in related["charts"]] == [chart.id]
    assert sorted(d.id for d in related["dashboards"]) == sorted(
        [both.id, chart_only.id]
    )
    assert len(related["dashboards"]) == 2


def test_related_objects_ignore_missing_and_malformed_dashboard_metadata(
    session: Session,
) -> None:
    from superset import db

    dataset = _related_dataset(session)
    # The ``"datasetId"`` token makes several of these pass the SQL prefilter.
    db.session.add_all(
        [
            _make_dashboard("null_metadata", None),
            _make_dashboard("empty_metadata", ""),
            _make_dashboard("invalid_json", '{"datasetId": '),
            _make_dashboard("list_metadata", '[{"datasetId": 1}]'),
            _make_dashboard(
                "bad_config",
                '{"native_filter_configuration": "datasetId",'
                ' "chart_customization_config": [{"targets": "datasetId"}]}',
            ),
            _make_dashboard("bool_target", _native_filter_metadata(True)),
            _make_dashboard("other_dataset", _native_filter_metadata(dataset.id + 1)),
        ]
    )
    db.session.flush()

    related = DatasetDAO.get_related_objects(dataset.id)

    assert related == {"charts": [], "dashboards": []}


def test_related_objects_match_a_string_dataset_id(session: Session) -> None:
    from superset import db

    dataset = _related_dataset(session)
    dashboard = _make_dashboard("string_id", _native_filter_metadata(str(dataset.id)))
    db.session.add(dashboard)
    db.session.flush()

    related = DatasetDAO.get_related_objects(dataset.id)

    assert [d.id for d in related["dashboards"]] == [dashboard.id]


def test_related_objects_include_dashboards_with_display_controls_on_the_dataset(
    session: Session,
) -> None:
    from superset import db
    from superset.utils import json

    dataset = _related_dataset(session)
    dashboard = _make_dashboard(
        "display_controls",
        json.dumps(
            {"chart_customization_config": [{"targets": [{"datasetId": dataset.id}]}]}
        ),
    )
    db.session.add(dashboard)
    db.session.flush()

    related = DatasetDAO.get_related_objects(dataset.id)

    assert [d.id for d in related["dashboards"]] == [dashboard.id]


def test_related_objects_exclude_soft_deleted_dashboards(session: Session) -> None:
    from superset import db

    dataset = _related_dataset(session)
    dashboard = _make_dashboard("trashed", _native_filter_metadata(dataset.id))
    dashboard.deleted_at = datetime(2026, 1, 1)
    db.session.add(dashboard)
    db.session.flush()

    related = DatasetDAO.get_related_objects(dataset.id)

    assert related["dashboards"] == []


def test_get_charts_for_datasets_returns_only_charts_on_the_datasets(
    session: Session,
) -> None:
    from superset import db
    from superset.models.slice import Slice

    dataset = _related_dataset(session)
    chart = Slice(
        slice_name="on_dataset",
        datasource_id=dataset.id,
        datasource_type="table",
        viz_type="table",
    )
    other_chart = Slice(
        slice_name="elsewhere",
        datasource_id=dataset.id + 1,
        datasource_type="table",
        viz_type="table",
    )
    db.session.add_all([chart, other_chart])
    db.session.add(
        _make_dashboard("filter_only", _native_filter_metadata(dataset.id)),
    )
    db.session.flush()

    assert [c.id for c in DatasetDAO.get_charts_for_datasets([dataset.id])] == [
        chart.id
    ]
    assert DatasetDAO.get_charts_for_datasets([]) == []


def test_dashboard_ids_targeting_datasets_excludes_soft_deleted_dashboards(
    session: Session,
) -> None:
    """The scan is a Core select the ORM soft-delete listener does not touch, so
    it has to exclude trashed dashboards itself."""
    from superset import db

    dataset = _related_dataset(session)
    live = _make_dashboard("live", _native_filter_metadata(dataset.id))
    trashed = _make_dashboard("trashed", _native_filter_metadata(dataset.id))
    trashed.deleted_at = datetime(2026, 1, 1)
    db.session.add_all([live, trashed])
    db.session.flush()

    assert DatasetDAO._dashboard_ids_targeting_datasets([dataset.id]) == [live.id]


def _snowflake_with_legacy_row(
    catalog: str | None, allow_multi_catalog: bool = False
) -> tuple[Any, Any]:
    """A Snowflake connection whose default is ``MY_DB`` and a dataset on it."""
    from superset import db
    from superset.connectors.sqla.models import SqlaTable
    from superset.models.core import Database
    from superset.utils import json

    SqlaTable.metadata.create_all(db.session.get_bind())
    database = Database(
        database_name="snowflake",
        sqlalchemy_uri="snowflake://user:pass@account/my_db/public",
        extra=json.dumps({"allow_multi_catalog": allow_multi_catalog}),
    )
    db.session.add(database)
    db.session.flush()
    dataset = SqlaTable(
        table_name="orders", schema="PUBLIC", catalog=catalog, database=database
    )
    db.session.add(dataset)
    db.session.flush()
    return database, dataset


@pytest.mark.parametrize("probe", ["MY_DB", "my_db", "My_Db", None])
def test_validate_uniqueness_matches_legacy_default_catalog_spelling(
    session: Session, probe: str | None
) -> None:
    """
    A dataset stored under an earlier spelling of the default catalog is the
    same physical table as one probed under any spelling of it.
    """
    database, _ = _snowflake_with_legacy_row("my_db")

    assert DatasetDAO.default_catalog_aliases(database, "MY_DB") == {"MY_DB", "my_db"}
    assert not DatasetDAO.validate_uniqueness(
        database, Table("orders", "PUBLIC", probe)
    )


def test_validate_uniqueness_keeps_spellings_distinct_with_multi_catalog(
    session: Session,
) -> None:
    """With multi-catalog enabled another spelling may be a distinct catalog."""
    database, _ = _snowflake_with_legacy_row("my_db", allow_multi_catalog=True)

    assert DatasetDAO.default_catalog_aliases(database, "MY_DB") == {"MY_DB"}
    assert DatasetDAO.validate_uniqueness(database, Table("orders", "PUBLIC", "MY_DB"))


def test_find_soft_deleted_logical_duplicate_matches_legacy_spelling(
    session: Session,
) -> None:
    """A soft-deleted dataset under an earlier spelling is still a twin."""
    from superset import db

    database, dataset = _snowflake_with_legacy_row("my_db")
    dataset.deleted_at = datetime.now()
    db.session.flush()

    twin = DatasetDAO.find_soft_deleted_logical_duplicate(
        database, Table("orders", "PUBLIC", "MY_DB")
    )
    assert twin is not None
    assert twin.id == dataset.id


def test_validate_update_uniqueness_ignores_legacy_twin_on_unchanged_save(
    session: Session,
) -> None:
    """
    A legacy twin pair (``my_db`` and ``MY_DB`` rows for one table) predates
    spelling-aware matching: saving the ``MY_DB`` row without changing its
    catalog is not blocked by the legacy one. Saving the legacy row stores
    ``MY_DB`` and is blocked by its twin, as before.
    """
    from superset import db
    from superset.connectors.sqla.models import SqlaTable

    database, legacy = _snowflake_with_legacy_row("my_db")
    current = SqlaTable(
        table_name="orders", schema="PUBLIC", catalog="MY_DB", database=database
    )
    db.session.add(current)
    db.session.flush()

    assert DatasetDAO.validate_update_uniqueness(
        database, Table("orders", "PUBLIC", "MY_DB"), current.id
    )
    assert not DatasetDAO.validate_update_uniqueness(
        database, Table("orders", "PUBLIC", "MY_DB"), legacy.id
    )


def test_validate_update_uniqueness_ignores_soft_deleted_legacy_twin(
    session: Session,
) -> None:
    """An unchanged save is not sent to restore a soft-deleted legacy twin."""
    from superset import db
    from superset.connectors.sqla.models import SqlaTable

    database, legacy = _snowflake_with_legacy_row("my_db")
    legacy.deleted_at = datetime.now()
    current = SqlaTable(
        table_name="orders", schema="PUBLIC", catalog="MY_DB", database=database
    )
    db.session.add(current)
    db.session.flush()

    assert DatasetDAO.validate_update_uniqueness(
        database, Table("orders", "PUBLIC", "MY_DB"), current.id
    )


def test_default_catalog_aliases_skips_engines_that_do_not_fold(
    session: Session,
) -> None:
    """
    Engines without spelling folding return the default as is, without
    listing stored catalogs or resolving the default again (which opens a
    connection on some engines).
    """
    from superset import db
    from superset.connectors.sqla.models import SqlaTable
    from superset.models.core import Database

    SqlaTable.metadata.create_all(db.session.get_bind())
    database = Database(
        database_name="pg", sqlalchemy_uri="postgresql://user:pass@host/db"
    )
    db.session.add(database)
    db.session.flush()

    with patch.object(Database, "get_default_catalog") as get_default_catalog:
        assert DatasetDAO.default_catalog_aliases(database, "db") == {"db"}
    get_default_catalog.assert_not_called()
