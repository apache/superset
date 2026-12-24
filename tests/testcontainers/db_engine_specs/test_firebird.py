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
Tests db_engine_specs.firebird against a real Firebird instance, spun up
on demand via testcontainers. Run via .github/workflows/testcontainers.yml.

Firebird references a database *file* rather than a server-managed named
database -- the connection URI is `firebird://user:pass@host:port/<path>`,
where <path> is the path to a .fdb file on the server. This uses the
well-known `jacobalberty/firebird` image, which creates that file (per
FIREBIRD_DATABASE) under /firebird/data on first boot.

FirebirdEngineSpec sets `limit_method = LimitMethod.FETCH_MANY` with a
comment claiming Firebird "uses FIRST to limit" -- stale relative to the
modern sqlalchemy-firebird driver, which compiles real ROWS-based
pagination (confirmed via an offline dialect compile: `SELECT ... ROWS
4 + 1 TO 4 + 3`, correctly ordered, not a Trino-style bug). That staleness
affects what Superset's own query layer emits, not what this suite's
direct dialect-compilation check exercises.

Could not be verified against a real running instance in this
environment: `firebird-driver` is a pure-Python ctypes wrapper (its wheel
is `py3-none-any`, confirmed by downloading it directly) that dynamically
loads the native Firebird client library (`libfbclient`) from the host at
import time -- it doesn't bundle that library itself. This machine has no
Homebrew formula or straightforward install path for it. The container
itself was confirmed to start and pass its own healthcheck; CI installs
the `libfbclient2` system package separately (see
.github/workflows/testcontainers.yml) for the actual client-library
dependency this driver needs.
"""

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
    String,
    Table as SATable,
    text,
)
from sqlalchemy.engine import Engine

from superset.db_engine_specs.firebird import FirebirdEngineSpec
from superset.sql.parse import SQLScript, Table
from superset.utils.core import GenericDataType

pytestmark = pytest.mark.testcontainers

from ._driver import require_driver  # noqa: E402

require_driver("testcontainers.core.container")
require_driver("firebird.driver")

from testcontainers.core.container import DockerContainer  # noqa: E402
from testcontainers.core.wait_strategies import HealthcheckWaitStrategy  # noqa: E402

from ._pagination import (  # noqa: E402
    assert_paginated_query_returns_correct_rows_in_order,
)

PORT = 3050
PASSWORD = "masterkey"  # noqa: S105 -- fixed test-fixture password, not a secret
DB_FILE = "test.fdb"


@pytest.fixture(scope="module")
def engine() -> Iterator[Engine]:
    container = DockerContainer("jacobalberty/firebird")
    container.with_exposed_ports(PORT)
    container.with_env("ISC_PASSWORD", PASSWORD)
    container.with_env("FIREBIRD_DATABASE", DB_FILE)
    # The image logs nothing beyond a single startup banner line and never
    # prints a distinct "ready" message -- it ships its own Docker
    # HEALTHCHECK instead, confirmed via `docker ps` reporting (healthy).
    container.waiting_for(HealthcheckWaitStrategy())

    with container:
        host = container.get_container_host_ip()
        port = container.get_exposed_port(PORT)
        eng = create_engine(
            f"firebird://sysdba:{PASSWORD}@{host}:{port}//firebird/data/{DB_FILE}"
        )
        yield eng
        # firebird-driver registers its own atexit handler that talks to
        # the Firebird subsystem to shut it down cleanly. Without disposing
        # here first, that handler fires at interpreter exit against a
        # server the container has *already* torn down -- confirmed on
        # real CI as a segfault (exit code 139) after both tests had
        # already passed. Disposing while the server is still up lets the
        # driver close out normally, so the later atexit call has nothing
        # left to talk to.
        eng.dispose()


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
    FirebirdEngineSpec.get_columns wraps a real SQLAlchemy Inspector; this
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
    columns = FirebirdEngineSpec.get_columns(inspector, Table("pilot_types"))

    by_name = {col["column_name"]: col for col in columns}
    assert set(by_name) == {"id", "amount"}
    for col in by_name.values():
        spec = FirebirdEngineSpec.get_column_spec(str(col["type"]))
        assert spec is not None
        assert spec.generic_type == GenericDataType.NUMERIC
        assert isinstance(spec.sqla_type, Integer)


def test_epoch_to_dttm_converts_epoch_columns(engine: Engine) -> None:
    """
    The expressions Superset wraps around an epoch column (a dataset column
    whose python_date_format is epoch_s or epoch_ms) have to be accepted by
    the server and give the UTC timestamp for that number of seconds or
    milliseconds since 1970-01-01. A unit test can only compare the SQL
    text, so this runs both expressions on a real instance.
    """
    metadata = MetaData()
    t = SATable(
        "pilot_epoch",
        metadata,
        Column("id", Integer, primary_key=True, autoincrement=False),
        Column("epoch_s", BigInteger),
        Column("epoch_ms", BigInteger),
    )
    metadata.create_all(engine)
    with engine.begin() as conn:
        conn.execute(
            insert(t),
            [{"id": 1, "epoch_s": 1700000000, "epoch_ms": 1700000000123}],
        )

    from_seconds = FirebirdEngineSpec.epoch_to_dttm().format(col="epoch_s")
    from_millis = FirebirdEngineSpec.epoch_ms_to_dttm().format(col="epoch_ms")
    with engine.connect() as conn:
        row = conn.execute(
            select(
                literal_column(from_seconds).label("from_seconds"),
                literal_column(from_millis).label("from_millis"),
            ).select_from(t)
        ).one()

    # 1700000000 seconds after the epoch
    assert row[0] == datetime(2023, 11, 14, 22, 13, 20)
    # epoch_ms_to_dttm comes from the base spec, which divides the column by
    # 1000 (an integer division here) and reuses the seconds expression
    assert row[1] == datetime(2023, 11, 14, 22, 13, 20)


def test_reformatted_row_limits_run(engine: Engine) -> None:
    """
    Superset parses and rewrites queries with its Firebird sqlglot dialect, which
    writes a row limit back as `ROWS`, or as `FIRST`/`SKIP` for an offset with
    no row count, a limit on one UNION operand, and `FIRST`/`SKIP` values that
    aren't integers. The rewritten SQL has to run and return the same rows,
    whether the limit came in as `FIRST`/`SKIP`, as `ROWS`, or from SQLAlchemy's
    own `.limit()`/`.offset()` compilation.
    """
    metadata = MetaData()
    t = SATable(
        "pilot_rows",
        metadata,
        Column("id", Integer, primary_key=True, autoincrement=False),
    )
    metadata.create_all(engine)
    with engine.begin() as conn:
        conn.execute(insert(t), [{"id": i} for i in range(1, 11)])

    compiled = str(
        select(t.c.id)
        .order_by(t.c.id)
        .limit(3)
        .offset(2)
        .compile(dialect=engine.dialect, compile_kwargs={"literal_binds": True})
    )
    queries = [
        ("SELECT FIRST 3 SKIP 2 id FROM pilot_rows ORDER BY id", [3, 4, 5]),
        ("SELECT id FROM pilot_rows ORDER BY id ROWS 3 TO 5", [3, 4, 5]),
        (compiled, [3, 4, 5]),
        # stays `SELECT SKIP 8 ...`
        ("SELECT SKIP 8 id FROM pilot_rows ORDER BY id", [9, 10]),
        # stays `SELECT FIRST (1 + 2) SKIP 2 ...`
        ("SELECT FIRST (1 + 2) SKIP 2 id FROM pilot_rows ORDER BY id", [3, 4, 5]),
        # `FIRST`/`SKIP` apply to the second operand only: two of its rows, not
        # two rows of the whole UNION. The operand selects a constant since an
        # operand can't be ordered.
        (
            "SELECT id FROM pilot_rows WHERE id <= 2 "
            "UNION ALL SELECT FIRST 2 SKIP 1 99 FROM pilot_rows",
            [1, 2, 99, 99],
        ),
    ]
    with engine.connect() as conn:
        for sql, expected in queries:
            formatted = SQLScript(sql, engine="firebird").format()
            rows = conn.execute(text(formatted)).fetchall()
            assert sorted(row[0] for row in rows) == expected, formatted


def test_reformatted_functions_and_predicates_run(engine: Engine) -> None:
    """
    The Firebird sqlglot dialect writes `SUBSTRING(... FROM ... FOR ...)`,
    `CHAR_LENGTH`, `MOD`, `CONTAINING` and `STARTING WITH` back in Firebird's
    own spelling. The rewritten SQL has to run and return the same rows as the
    query it came from.
    """
    metadata = MetaData()
    t = SATable(
        "pilot_spellings",
        metadata,
        Column("id", Integer, primary_key=True, autoincrement=False),
        Column("word", String(20)),
    )
    metadata.create_all(engine)
    with engine.begin() as conn:
        conn.execute(
            insert(t),
            [
                {"id": 1, "word": "alpha"},
                {"id": 2, "word": "Albatross"},
                {"id": 3, "word": "gamma"},
                {"id": 4, "word": "medal"},
            ],
        )

    queries = [
        (
            "SELECT SUBSTRING(word FROM 2 FOR 3) FROM pilot_spellings",
            ["amm", "eda", "lba", "lph"],
        ),
        (
            "SELECT SUBSTRING(word FROM 5) FROM pilot_spellings",
            ["a", "a", "l", "tross"],
        ),
        ("SELECT CHAR_LENGTH(word) FROM pilot_spellings", [5, 5, 5, 9]),
        ("SELECT MOD(id, 3) FROM pilot_spellings", [0, 1, 1, 2]),
        # `CONTAINING` ignores case
        ("SELECT id FROM pilot_spellings WHERE word CONTAINING 'AL'", [1, 2, 4]),
        ("SELECT id FROM pilot_spellings WHERE word NOT CONTAINING 'AL'", [3]),
        # `STARTING WITH` doesn't
        ("SELECT id FROM pilot_spellings WHERE word STARTING WITH 'al'", [1]),
        ("SELECT id FROM pilot_spellings WHERE word STARTING 'Al'", [2]),
        ("SELECT id FROM pilot_spellings WHERE word STARTS WITH 'al'", [1]),
        # a sub-query operand of `MOD` keeps its parentheses
        (
            "SELECT MOD((SELECT MAX(id) FROM pilot_spellings), id) "
            "FROM pilot_spellings",
            [0, 0, 0, 1],
        ),
        # with no value after it, either keyword is a column alias
        ("SELECT id containing FROM pilot_spellings", [1, 2, 3, 4]),
        ("SELECT id starting FROM pilot_spellings", [1, 2, 3, 4]),
        (
            "SELECT id FROM pilot_spellings WHERE word NOT STARTING WITH 'al'",
            [2, 3, 4],
        ),
    ]
    with engine.connect() as conn:
        for sql, expected in queries:
            formatted = SQLScript(sql, engine="firebird").format()
            rows = conn.execute(text(formatted)).fetchall()
            assert sorted(row[0] for row in rows) == expected, formatted
