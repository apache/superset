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
Tests db_engine_specs.yugabytedb against a real YugabyteDB instance, spun
up on demand via testcontainers. Run via .github/workflows/testcontainers.yml.

YugabyteDB's YSQL layer is fully Postgres-wire compatible (postgresql+
psycopg2, port 5433), but the image doesn't ship a plain `psql` binary
(only its own `ysqlsh`), so testcontainers' PostgresContainer can't be
reused directly -- its built-in readiness check execs `psql`, which would
fail here. This uses a generic DockerContainer, starting the node via
`yugabyted start --background=false` and waiting for yugabyted's own final
startup message instead.
"""

import re
from collections.abc import Iterator
from datetime import datetime

import pytest
from sqlalchemy import (
    BigInteger,
    Column,
    create_engine,
    insert,
    inspect,
    Integer,
    literal_column,
    MetaData,
    select,
    Table as SATable,
)
from sqlalchemy.engine import Engine

from superset.db_engine_specs.yugabytedb import YugabyteDBEngineSpec
from superset.sql.parse import Table
from superset.utils.core import GenericDataType

pytestmark = pytest.mark.testcontainers

from ._driver import require_driver  # noqa: E402

require_driver("testcontainers.core.container")

from testcontainers.core.container import DockerContainer  # noqa: E402
from testcontainers.core.wait_strategies import LogMessageWaitStrategy  # noqa: E402

from ._pagination import (  # noqa: E402
    assert_paginated_query_returns_correct_rows_in_order,
)

YSQL_PORT = 5433


@pytest.fixture(scope="module")
def engine() -> Iterator[Engine]:
    container = DockerContainer("yugabytedb/yugabyte:latest")
    container.with_exposed_ports(YSQL_PORT)
    container.with_command("bin/yugabyted start --background=false")
    container.waiting_for(
        LogMessageWaitStrategy(
            re.compile("Data placement constraint successfully verified")
        )
    )

    with container:
        host = container.get_container_host_ip()
        port = container.get_exposed_port(YSQL_PORT)
        # Default single-node credentials/database, per yugabyted's own
        # documented quickstart defaults -- no env vars needed to set them.
        yield create_engine(
            f"postgresql+psycopg2://yugabyte:yugabyte@{host}:{port}/yugabyte"
        )


def test_paginated_query_returns_correct_rows_in_order(engine: Engine) -> None:
    """
    A plain SQLAlchemy Core LIMIT/OFFSET query, compiled and executed against
    a real instance. Mocked tests cannot catch a dialect compiling this
    incorrectly (see apache/superset#42899, where Trino emitted OFFSET
    before LIMIT) -- only real execution can.
    """
    assert_paginated_query_returns_correct_rows_in_order(engine)


def test_get_columns_maps_native_types(engine: Engine) -> None:
    """
    YugabyteDBEngineSpec.get_columns wraps a real SQLAlchemy Inspector; this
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
    columns = YugabyteDBEngineSpec.get_columns(inspector, Table("pilot_types"))

    by_name = {col["column_name"]: col for col in columns}
    assert set(by_name) == {"id", "amount"}
    for col in by_name.values():
        spec = YugabyteDBEngineSpec.get_column_spec(str(col["type"]))
        assert spec is not None
        assert spec.generic_type == GenericDataType.NUMERIC
        assert isinstance(spec.sqla_type, Integer)


def test_epoch_ms_and_us_keep_subseconds_and_floor_pre_1970(engine: Engine) -> None:
    """
    The expressions Superset wraps around an epoch_ms or epoch_us column have
    to give the UTC timestamp for that many milliseconds or microseconds since
    1970-01-01, keeping the sub-second part. Dividing a bigint column by 1000
    is integer division in YSQL, which truncates toward zero, so the old
    template dropped the sub-second part and moved -1 ms to 1970-01-01.
    """
    metadata = MetaData()
    t = SATable(
        "pilot_epoch",
        metadata,
        Column("id", Integer, primary_key=True, autoincrement=False),
        Column("epoch_ms", BigInteger),
        Column("epoch_us", BigInteger),
    )
    metadata.create_all(engine)
    with engine.begin() as conn:
        conn.execute(
            insert(t),
            [
                {"id": 1, "epoch_ms": 1700000000123, "epoch_us": 1700000000123456},
                {"id": 2, "epoch_ms": -1, "epoch_us": -1},
                {"id": 3, "epoch_ms": -1500, "epoch_us": -1500000},
            ],
        )

    from_millis = YugabyteDBEngineSpec.epoch_ms_to_dttm().format(col="epoch_ms")
    from_micros = YugabyteDBEngineSpec.epoch_us_to_dttm().format(col="epoch_us")
    with engine.connect() as conn:
        rows = conn.execute(
            select(
                literal_column(from_millis),
                literal_column(from_micros),
                literal_column(f"DATE_TRUNC('day', {from_millis})"),
            )
            .select_from(t)
            .order_by(t.c.id)
        ).all()

    assert [tuple(row) for row in rows] == [
        (
            datetime(2023, 11, 14, 22, 13, 20, 123000),
            datetime(2023, 11, 14, 22, 13, 20, 123456),
            datetime(2023, 11, 14),
        ),
        (
            datetime(1969, 12, 31, 23, 59, 59, 999000),
            datetime(1969, 12, 31, 23, 59, 59, 999999),
            datetime(1969, 12, 31),
        ),
        (
            datetime(1969, 12, 31, 23, 59, 58, 500000),
            datetime(1969, 12, 31, 23, 59, 58, 500000),
            datetime(1969, 12, 31),
        ),
    ]
