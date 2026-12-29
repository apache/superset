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
"""Charts must not hold a metadata database connection while their query runs."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from flask import g
from pytest_mock import MockerFixture
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import scoped_session, sessionmaker
from sqlalchemy.pool import QueuePool

from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn
from superset.db_engine_specs.athena import AthenaEngineSpec
from superset.db_engine_specs.base import BaseEngineSpec
from superset.db_engine_specs.sqlite import SqliteEngineSpec
from superset.db_engine_specs.trino import TrinoEngineSpec
from superset.extensions.metastore_cache import SupersetMetastoreCache
from superset.key_value.types import JsonKeyValueCodec
from superset.models.core import CssTemplate, Database
from superset.tasks.query_cancel import cancellable_chart_query


@pytest.fixture
def metadata(tmp_path: Path, mocker: MockerFixture) -> Iterator[Engine]:
    """A metadata database with a real pool and the scoped session the app uses."""
    engine = create_engine(f"sqlite:///{tmp_path / 'metadata.db'}", poolclass=QueuePool)
    Database.metadata.create_all(engine)
    session = scoped_session(sessionmaker(bind=engine))
    mocker.patch("superset.db.session", session)
    mocker.patch("superset.security.SupersetSecurityManager.session", session)
    yield engine
    session.remove()
    engine.dispose()


@pytest.fixture
def database(metadata: Engine) -> Database:
    """A saved connection, whose row was just read from the metadata database."""
    from superset import db

    db.session.add(Database(database_name="warehouse", sqlalchemy_uri="sqlite://"))
    db.session.commit()
    database = db.session.query(Database).one()
    assert metadata.pool.checkedout() == 1
    return database


@pytest.fixture
def held(metadata: Engine, mocker: MockerFixture) -> list[int]:
    """Metadata connections in use at the start of each execute and fetch."""
    counts: list[int] = []

    def recorded(method: Any) -> Any:
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            counts.append(metadata.pool.checkedout())
            return method(*args, **kwargs)

        return wrapper

    for name in ("execute", "fetch_data"):
        method = getattr(SqliteEngineSpec, name)
        mocker.patch.object(SqliteEngineSpec, name, side_effect=recorded(method))
    return counts


@pytest.fixture
def stop_registry(mocker: MockerFixture) -> None:
    """Explore's Stop button with its default registry, the metadata database."""
    mocker.patch(
        "superset.extensions.cache_manager._chart_query_cancel_cache",
        SupersetMetastoreCache(namespace=uuid4(), codec=JsonKeyValueCodec()),
    )
    mocker.patch("superset.utils.core.get_user_id", return_value=1)
    mocker.patch.object(SqliteEngineSpec, "get_cancel_query_id", return_value="1")


def test_chart_query_releases_metadata_connection(
    database: Database, held: list[int]
) -> None:
    from superset import db

    table = SqlaTable(
        table_name="t",
        sql="SELECT 1 AS v",
        database=database,
        columns=[TableColumn(column_name="v", type="INTEGER")],
        metrics=[SqlMetric(metric_name="m", expression="MAX(v)")],
    )
    db.session.add(table)
    db.session.commit()

    result = table.query(
        {
            "metrics": ["m"],
            "groupby": [],
            "columns": [],
            "filter": [],
            "granularity": None,
            "from_dttm": None,
            "to_dttm": None,
            "is_timeseries": False,
            "extras": {},
        }
    )

    assert result.error_message is None
    assert result.df.to_dict("records") == [{"m": 1}]
    assert held == [0, 0]
    # The dataset stays attached and usable after the release.
    assert table in db.session
    assert table.database.database_name == "warehouse"


def test_get_df_keeps_metadata_connection_by_default(
    database: Database, held: list[int]
) -> None:
    database.get_df("SELECT 1 AS v")

    assert held == [1, 1]


def test_every_statement_releases_metadata_connection(
    database: Database, held: list[int]
) -> None:
    database.get_df("SELECT 1 AS v; SELECT 2 AS v", release_metadata_connection=True)

    assert held == [0, 0, 0]


@pytest.mark.parametrize("honor_stop_intent", [True, False])
def test_release_happens_after_the_stop_button_checks(
    database: Database,
    held: list[int],
    stop_registry: None,
    mocker: MockerFixture,
    honor_stop_intent: bool,
) -> None:
    mocker.patch.object(SqliteEngineSpec, "has_query_id_before_execute", True)

    with cancellable_chart_query(
        "client", database, honor_stop_intent=honor_stop_intent
    ):
        database.get_df("SELECT 1 AS v", release_metadata_connection=True)

    assert held == [0, 0]


@pytest.mark.parametrize("spec", [TrinoEngineSpec, AthenaEngineSpec])
def test_query_id_callback_releases_metadata_connection(
    database: Database,
    metadata: Engine,
    stop_registry: None,
    mocker: MockerFixture,
    spec: type[BaseEngineSpec],
) -> None:
    """These drivers report the query ID while the query is still running."""
    mocker.patch.object(SqliteEngineSpec, "has_query_id_before_execute", False)
    mocker.patch.object(Database, "driver", "rest")
    connection = MagicMock()

    with cancellable_chart_query("client", database):
        spec.get_chart_cursor(connection, database)
        (callback,) = connection.cursor.call_args.kwargs.values()
        callback({"queryId": "1"} if spec is TrinoEngineSpec else "1")

        assert metadata.pool.checkedout() == 0


def test_query_runs_when_the_release_fails(
    database: Database, mocker: MockerFixture
) -> None:
    from superset import db

    error = OperationalError("COMMIT", {}, Exception("connection lost"))
    mocker.patch.object(db.session(), "commit", side_effect=error)

    df = database.get_df("SELECT 1 AS v", release_metadata_connection=True)

    assert df.to_dict("records") == [{"v": 1}]


def test_release_happens_after_connecting(
    database: Database, held: list[int], mocker: MockerFixture
) -> None:
    """Connecting can read the metadata database, e.g. for an OAuth2 token."""
    from superset import db

    prepare_connection = SqliteEngineSpec.prepare_connection

    def read_metadata(connection: Any) -> None:
        db.session.query(Database.id).all()
        prepare_connection(connection)

    mocker.patch.object(
        SqliteEngineSpec, "prepare_connection", side_effect=read_metadata
    )

    database.get_df("SELECT 1 AS v", release_metadata_connection=True)

    assert held == [0, 0]


@pytest.mark.parametrize("unit_of_work", ["transaction", "savepoint"])
def test_failed_query_does_not_commit_the_callers_work(
    database: Database, held: list[int], mocker: MockerFixture, unit_of_work: str
) -> None:
    from superset import db

    db.session.add(CssTemplate(template_name="saved"))
    db.session.commit()
    template = db.session.query(CssTemplate).one()

    if unit_of_work == "transaction":
        mocker.patch.object(g, "in_transaction", True, create=True)
    else:
        db.session.begin_nested()
    template.template_name = "draft"
    db.session.flush()

    with pytest.raises(Exception, match="no such table"):
        database.get_df("SELECT * FROM missing", release_metadata_connection=True)
    assert held == [1]

    db.session.rollback()
    assert db.session.query(CssTemplate.template_name).all() == [("saved",)]
