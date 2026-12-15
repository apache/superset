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
Tests db_engine_specs.trino against a real Trino instance, spun up on
demand via testcontainers. Run via .github/workflows/testcontainers.yml.
Only Presto is covered by existing docker-compose-based integration CI;
Trino, despite sharing lineage with Presto, is not.
"""

from collections.abc import Iterator
from datetime import datetime
from threading import Event, Thread
from time import monotonic, sleep
from typing import Any
from unittest.mock import patch

import pytest
from cachelib import SimpleCache
from sqlalchemy import (
    Column,
    create_engine,
    inspect,
    Integer,
    MetaData,
    Table as SATable,
    text,
)
from sqlalchemy.engine import Engine

from superset.db_engine_specs.trino import TrinoEngineSpec
from superset.models.core import Database
from superset.sql.parse import Table
from superset.utils import json
from superset.utils.core import GenericDataType

pytestmark = pytest.mark.testcontainers

from ._driver import require_driver  # noqa: E402

require_driver("testcontainers.community.trino")

from testcontainers.community.trino import TrinoContainer  # noqa: E402

from ._pagination import (  # noqa: E402
    assert_paginated_query_returns_correct_rows_in_order,
)


@pytest.fixture(scope="module")
def engine() -> Iterator[Engine]:
    with TrinoContainer() as container:
        # TrinoContainer.get_connection_url() (testcontainers 4.15.0) returns
        # the container-internal port (e.g. 8080) instead of the Docker-
        # mapped host port, so the URL it builds cannot actually connect.
        # Build it manually with get_exposed_port() instead. Filed upstream:
        # https://github.com/testcontainers/testcontainers-python/issues
        url = (
            f"trino://{container.user}@{container.get_container_host_ip()}"
            f":{container.get_exposed_port(container.port)}/memory/default"
        )
        yield create_engine(url)


def test_paginated_query_returns_correct_rows_in_order(engine: Engine) -> None:
    """
    A plain SQLAlchemy Core LIMIT/OFFSET query, compiled and executed against
    a real instance. This is the exact bug class in apache/superset#42899,
    where Trino emitted OFFSET before LIMIT for paginated queries -- a
    dialect-compiler bug invisible to mocked tests, only catchable by
    actually executing the compiled SQL.
    """
    assert_paginated_query_returns_correct_rows_in_order(engine)


def test_get_columns_maps_native_types(engine: Engine) -> None:
    """
    TrinoEngineSpec.get_columns wraps a real SQLAlchemy Inspector; this
    exercises that against actual server-reported column metadata rather
    than a mocked Inspector.
    """
    metadata = MetaData()
    SATable(
        "pilot_types",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("amount", Integer),
    )
    metadata.create_all(engine)

    inspector = inspect(engine)
    columns = TrinoEngineSpec.get_columns(inspector, Table("pilot_types"))

    by_name = {col["column_name"]: col for col in columns}
    assert set(by_name) == {"id", "amount"}
    for col in by_name.values():
        spec = TrinoEngineSpec.get_column_spec(str(col["type"]))
        assert spec is not None
        assert spec.generic_type == GenericDataType.NUMERIC
        assert isinstance(spec.sqla_type, Integer)


@pytest.mark.parametrize(
    "pdf,value,expected",
    [
        ("epoch_ms", -1, datetime(1969, 12, 31, 23, 59, 59, 999000)),
        ("epoch_ms", -1500, datetime(1969, 12, 31, 23, 59, 58, 500000)),
        ("epoch_ms", 1500, datetime(1970, 1, 1, 0, 0, 1, 500000)),
        ("epoch_ms", 253402300799999, datetime(9999, 12, 31, 23, 59, 59, 999000)),
        ("epoch_us", -1500999, datetime(1969, 12, 31, 23, 59, 58, 499000)),
        ("epoch_us", 1500999, datetime(1970, 1, 1, 0, 0, 1, 500000)),
        (
            "epoch_us",
            253402300799999999,
            datetime(9999, 12, 31, 23, 59, 59, 999000),
        ),
    ],
)
def test_epoch_templates_keep_subsecond_and_pre_epoch_values(
    engine: Engine, pdf: str, value: int, expected: datetime
) -> None:
    """
    The epoch_ms/epoch_us templates keep milliseconds and floor pre-1970 values
    on a real BIGINT column. The generic ``from_unixtime(({col}/1000))`` does
    integer division, which drops the milliseconds and truncates -1 ms up to
    1970-01-01 00:00:00.
    """
    template = getattr(TrinoEngineSpec, f"{pdf}_to_dttm")()
    sql = (
        # ``from_unixtime`` returns a TIMESTAMP WITH TIME ZONE in the session
        # time zone, which follows the client's; read it as UTC.
        f"SELECT CAST({template.format(col='v')} AT TIME ZONE 'UTC' "  # noqa: S608
        "AS TIMESTAMP(3)) "
        f"FROM (VALUES BIGINT '{value}') AS t(v)"
    )
    with engine.connect() as conn:
        assert conn.execute(text(sql)).scalar() == expected


def test_stop_cancels_a_trino_chart_while_execute_is_blocked(engine: Engine) -> None:
    """Observe the real Trino query reach ADMINISTRATIVELY_KILLED after Stop."""
    from superset.db_engine_specs.exceptions import SupersetDBAPIProgrammingError
    from superset.tasks.query_cancel import (
        _registry_key,
        _StopSink,
        cancel_chart_query_for_user,
        cancellable_chart_query,
        ChartQueryStoppedError,
    )
    from tests.integration_tests.test_app import app

    database = Database(
        id=35347,
        database_name="trino-cancel",
        sqlalchemy_uri=engine.url.render_as_string(hide_password=False),
        extra='{"engine_params": {"connect_args": {"request_timeout": 5, '
        '"max_attempts": 1, "session_properties": '
        '{"query_max_execution_time": "20s"}}}}',
    )
    cache = SimpleCache()
    published = Event()
    query_ids: list[str] = []
    stopped: list[bool] = []
    finished = Event()
    watchdog_fired = Event()
    cleanup_errors: list[Exception] = []
    tag = "superset_chart_stop_watchdog"
    monitor = create_engine(
        engine.url, connect_args={"request_timeout": 5, "max_attempts": 1}
    )

    def watchdog() -> None:
        if finished.wait(15):
            return
        watchdog_fired.set()
        try:
            # Independent of the callback/registry: even a broken implementation
            # must not leave the expensive test query executing indefinitely.
            with monitor.connect() as connection:
                ids = (
                    connection.execute(
                        text(
                            "SELECT query_id FROM system.runtime.queries "
                            "WHERE state = 'RUNNING' AND query LIKE :tag "
                            "AND query NOT LIKE '%system.runtime.queries%'"
                        ),
                        {"tag": f"%{tag}%"},
                    )
                    .scalars()
                    .all()
                )
                for query_id in ids:
                    assert TrinoEngineSpec.validate_cancel_query_id(
                        query_id, r"^[a-zA-Z0-9_]+$"
                    )
                    connection.exec_driver_sql(
                        f"CALL system.runtime.kill_query(query_id => '{query_id}', "
                        "message => 'Independent test watchdog')"
                    ).all()
        except Exception as error:  # noqa: BLE001
            cleanup_errors.append(error)

    def stop() -> None:
        if published.wait(12):
            with app.app_context():
                stopped.append(cancel_chart_query_for_user("trino-run"))

    publish = _StopSink._publish

    def notify(sink: Any, cursor: Any) -> None:
        publish(sink, cursor)
        if cursor.query_id not in query_ids:
            query_ids.append(cursor.query_id)
            published.set()

    with (
        app.test_request_context(),
        patch("superset.utils.core.get_user_id", return_value=42),
        patch("superset.extensions.cache_manager._chart_query_cancel_cache", cache),
        patch("superset.daos.database.DatabaseDAO.find_by_id", return_value=database),
        patch.object(_StopSink, "_publish", notify),
        cancellable_chart_query("trino-run", database),
    ):
        stopper = Thread(target=stop)
        guard = Thread(target=watchdog)
        stopper.start()
        guard.start()
        try:
            with pytest.raises(
                (SupersetDBAPIProgrammingError, ChartQueryStoppedError),
                match="ADMINISTRATIVELY_KILLED|Query was stopped",
            ):
                database.get_df(
                    "/* superset_chart_stop_watchdog */ "
                    "SELECT sum(a.extendedprice * b.extendedprice) AS total "
                    "FROM tpch.tiny.lineitem a CROSS JOIN tpch.tiny.lineitem b"
                )
        finally:
            finished.set()
            stopper.join(15)
            guard.join(15)
            monitor.dispose()

    assert not stopper.is_alive()
    assert not guard.is_alive()
    assert not watchdog_fired.is_set()
    assert cleanup_errors == []
    assert stopped == [True]
    assert len(query_ids) == 1
    assert cache.get(_registry_key(42, "trino-run")) is None
    with engine.connect() as connection:
        state, error_code = connection.execute(
            text(
                "SELECT state, error_code FROM system.runtime.queries "
                "WHERE query_id = :query_id"
            ),
            {"query_id": query_ids[0]},
        ).one()
    assert state == "FAILED"
    assert error_code == "ADMINISTRATIVELY_KILLED"


@pytest.fixture(scope="module")
def restricted_engines(
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[tuple[Engine, Engine]]:
    """Allow SELECT while denying the chart user's SQL kill procedure."""
    folder = tmp_path_factory.mktemp("trino-stop-permissions")
    control = folder / "access-control.properties"
    rules = folder / "rules.json"
    control.write_text(
        "access-control.name=file\nsecurity.config-file=/etc/trino/stop-rules.json\n"
    )
    rules.write_text(
        json.dumps(
            {
                "catalogs": [{"catalog": ".*", "allow": "all"}],
                "queries": [{"allow": ["execute", "view", "kill"]}],
                "procedures": [
                    {"user": "chart_no_kill", "privileges": []},
                    {"privileges": ["EXECUTE"]},
                ],
            }
        )
    )
    with (
        TrinoContainer()
        .with_volume_mapping(
            str(control), "/etc/trino/access-control.properties", mode="ro"
        )
        .with_volume_mapping(str(rules), "/etc/trino/stop-rules.json", mode="ro")
    ) as container:
        url = (
            f"trino://{container.user}@{container.get_container_host_ip()}"
            f":{container.get_exposed_port(container.port)}/tpch/tiny"
        )
        options = {
            "request_timeout": 5,
            "max_attempts": 1,
            "session_properties": {"query_max_execution_time": "20s"},
        }
        monitor = create_engine(url, connect_args=options)
        restricted = create_engine(
            monitor.url.set(username="chart_no_kill"), connect_args=options
        )
        try:
            yield monitor, restricted
        finally:
            restricted.dispose()
            monitor.dispose()


def test_post_execute_stop_native_cancels_without_kill_permission(
    restricted_engines: tuple[Engine, Engine],
) -> None:
    """The exact running query reaches USER_CANCELED after a denied SQL kill."""
    from superset.tasks.query_cancel import (
        _registry_key,
        cancel_chart_query_for_user,
        cancellable_chart_query,
        chart_query_run,
        ChartQueryStoppedError,
    )
    from tests.integration_tests.test_app import app

    monitor, restricted = restricted_engines
    database = Database(
        id=35347,
        database_name="trino-native-stop",
        sqlalchemy_uri=restricted.url.render_as_string(hide_password=False),
        extra=json.dumps(
            {
                "engine_params": {
                    "connect_args": {
                        "request_timeout": 5,
                        "max_attempts": 1,
                        "session_properties": {"query_max_execution_time": "20s"},
                    }
                }
            }
        ),
    )
    cache = SimpleCache()
    query_ids: list[str] = []
    execute = TrinoEngineSpec.execute

    def stop_after_execute(cursor: Any, sql: str, db: Database) -> None:
        execute(cursor, sql, db)
        query_ids.append(cursor.query_id)
        with monitor.connect() as connection:
            assert (
                connection.execute(
                    text(
                        "SELECT state FROM system.runtime.queries WHERE query_id = :id"
                    ),
                    {"id": cursor.query_id},
                ).scalar()
                == "RUNNING"
            )
        # Verify the permission denial independently of the best-effort Stop API.
        with restricted.connect() as connection:
            with pytest.raises(
                Exception, match="Cannot execute procedure system.runtime.kill_query"
            ):
                connection.exec_driver_sql(
                    f"CALL system.runtime.kill_query(query_id => '{cursor.query_id}')"
                ).all()
        assert cancel_chart_query_for_user("native-stop") is False

    with (
        app.test_request_context(),
        patch("superset.utils.core.get_user_id", return_value=42),
        patch("superset.extensions.cache_manager._chart_query_cancel_cache", cache),
        patch("superset.daos.database.DatabaseDAO.find_by_id", return_value=database),
        patch.object(TrinoEngineSpec, "execute", side_effect=stop_after_execute),
        chart_query_run("native-stop"),
        cancellable_chart_query("native-stop", database),
    ):
        try:
            with pytest.raises(ChartQueryStoppedError, match="Query was stopped"):
                database.get_df("SELECT orderkey FROM tpch.sf100.lineitem")
            assert cache.get(_registry_key(42, "native-stop")) is None
            assert len(query_ids) == 1
            deadline = monotonic() + 10
            terminal = None
            with monitor.connect() as connection:
                while monotonic() < deadline:
                    terminal = connection.execute(
                        text(
                            "SELECT state, error_code FROM system.runtime.queries "
                            "WHERE query_id = :id"
                        ),
                        {"id": query_ids[0]},
                    ).one_or_none()
                    if terminal is not None and terminal[0] in {"FAILED", "FINISHED"}:
                        break
                    sleep(0.1)
            assert terminal == ("FAILED", "USER_CANCELED"), terminal
        finally:
            # Independent cleanup if the native fallback regresses.
            for query_id in query_ids:
                with monitor.connect() as connection:
                    state = connection.execute(
                        text(
                            "SELECT state FROM system.runtime.queries "
                            "WHERE query_id = :id"
                        ),
                        {"id": query_id},
                    ).scalar()
                    if state == "RUNNING":
                        connection.exec_driver_sql(
                            f"CALL system.runtime.kill_query(query_id => '{query_id}')"
                        ).all()
