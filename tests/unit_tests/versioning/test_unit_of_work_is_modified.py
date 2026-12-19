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
"""The capture unit's pending-work check scales with pending work only."""

from collections.abc import Callable
from typing import Any

import pytest
from sqlalchemy.orm import Session
from sqlalchemy.orm.state import AttributeState
from sqlalchemy_continuum import versioning_manager
from sqlalchemy_continuum.utils import is_session_modified

from superset.connectors.sqla.models import SqlaTable, TableColumn
from superset.models.core import Database

pytestmark: pytest.MarkDecorator = pytest.mark.parametrize(
    "app", [{"SQLALCHEMY_DATABASE_URI": "sqlite://"}], indirect=True
)


@pytest.fixture
def history_reads(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Count reads of attribute history, the per-object cost of the check."""
    reads: list[int] = [0]
    original: Any = AttributeState.history

    def counting(self: AttributeState) -> Any:
        reads[0] += 1
        return original.fget(self)

    monkeypatch.setattr(AttributeState, "history", property(counting))
    return reads


def _dataset(database: Database, name: str, columns: int) -> SqlaTable:
    return SqlaTable(
        table_name=name,
        database=database,
        columns=[TableColumn(column_name=f"c{i}") for i in range(columns)],
    )


def _clean_session_with_columns(session: Session, columns: int) -> SqlaTable:
    database: Database = Database(database_name="db", sqlalchemy_uri="sqlite://")
    dataset: SqlaTable = _dataset(database, "wide", columns)
    session.add(dataset)
    session.commit()
    # Load the collection back so the session holds clean, loaded objects
    # (the identity map only references them weakly; the dataset keeps them).
    assert len(dataset.columns) == columns
    return dataset


def test_clean_objects_are_not_inspected(
    capture_session: Session, history_reads: list[int]
) -> None:
    """A session full of clean objects is answered without reading history."""
    dataset: SqlaTable = _clean_session_with_columns(capture_session, 300)
    unit: Any = versioning_manager.unit_of_work(capture_session)

    history_reads[0] = 0
    assert unit.is_modified(capture_session) is False
    assert history_reads[0] == 0

    dataset.columns[-1].column_name = "renamed"
    history_reads[0] = 0
    assert unit.is_modified(capture_session) is True
    # Only the one changed column is inspected, not the 299 clean ones.
    assert history_reads[0] < 50


@pytest.mark.parametrize(
    "change",
    [
        pytest.param(lambda session, dataset: None, id="clean"),
        pytest.param(
            lambda session, dataset: setattr(dataset, "description", "new"),
            id="parent-field",
        ),
        pytest.param(
            lambda session, dataset: setattr(
                dataset.columns[0], "column_name", "renamed"
            ),
            id="child-field",
        ),
        pytest.param(
            lambda session, dataset: session.add(TableColumn(column_name="added")),
            id="new-object",
        ),
        pytest.param(
            lambda session, dataset: session.delete(dataset.columns[0]),
            id="deleted-object",
        ),
        pytest.param(
            lambda session, dataset: setattr(
                dataset, "description", dataset.description
            ),
            id="set-to-same-value",
        ),
    ],
)
def test_matches_continuum_full_scan(
    capture_session: Session, change: Callable[[Session, SqlaTable], None]
) -> None:
    """The narrowed check gives the answer Continuum's full scan gives."""
    dataset: SqlaTable = _clean_session_with_columns(capture_session, 5)
    unit: Any = versioning_manager.unit_of_work(capture_session)
    change(capture_session, dataset)
    assert unit.is_modified(capture_session) == is_session_modified(capture_session)


def _dataset_config(database_id: int, name: str, description: str) -> dict[str, Any]:
    return {
        "table_name": name,
        "database_id": database_id,
        "columns": [
            {"column_name": f"c{j}", "description": description} for j in range(20)
        ],
        "metrics": [
            {"metric_name": f"m{j}", "expression": "COUNT(*)"} for j in range(5)
        ],
    }


def _history_reads_for_overwrite(
    session: Session, reads: list[int], datasets: int
) -> int:
    """History reads to overwrite ``datasets`` datasets in one transaction."""
    session.expunge_all()
    database: Database = Database(
        database_name=f"db{datasets}", sqlalchemy_uri="sqlite://"
    )
    session.add(database)
    session.commit()
    database_id: int = database.id
    names: list[str] = [f"t{datasets}_{i}" for i in range(datasets)]
    for name in names:
        SqlaTable.import_from_dict(_dataset_config(database_id, name, "old"))
    session.commit()
    session.expunge_all()

    reads[0] = 0
    # Kept referenced, as an importer keeps what it imported, so the weak
    # identity map does not drop them between flushes.
    imported: list[SqlaTable] = [
        SqlaTable.import_from_dict(
            _dataset_config(database_id, name, "new"),
            sync=["columns", "metrics"],
        )
        for name in names
    ]
    session.commit()
    assert all(
        column.description == "new"
        for dataset in imported
        for column in dataset.columns
    )
    return reads[0]


def test_overwrite_import_cost_grows_linearly_with_datasets(
    capture_session: Session, history_reads: list[int]
) -> None:
    """Each child lookup autoflushes; a flush must not rescan earlier datasets.

    An overwrite import updates existing rows, so the session holds the clean
    rows of every dataset imported so far. Scanning all of them on every flush
    makes doubling the datasets roughly quadruple the work, which is what made
    an overwrite import of 63 datasets run past the gateway timeout.
    """
    small: int = _history_reads_for_overwrite(capture_session, history_reads, 4)
    large: int = _history_reads_for_overwrite(capture_session, history_reads, 8)
    assert large < small * 2.5, (small, large)
