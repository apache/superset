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

"""Independent metadata transactions without borrowing request-pool capacity."""

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy.engine import Connection, Engine
from sqlalchemy.pool import SingletonThreadPool, StaticPool


def has_sqlite_transaction(connection: Connection) -> bool:
    """Detect a caller transaction that prevents an independent SQLite writer."""
    return connection.dialect.name == "sqlite" and bool(
        getattr(connection.connection.driver_connection, "in_transaction", False)
    )


@contextmanager
def independent_metadata_engine(bind: Connection | Engine) -> Iterator[Engine]:
    """Preserve connection hooks and in-memory stores without consuming pool slots.

    Callers that write must check ``has_sqlite_transaction`` before using this
    engine: an independent commit must never commit or roll back caller work.
    """
    engine = bind.engine if isinstance(bind, Connection) else bind
    if engine.dialect.name == "sqlite" and isinstance(
        engine.pool, (SingletonThreadPool, StaticPool)
    ):
        yield engine
        return
    isolated = Engine(
        engine.pool.recreate(),
        engine.dialect,
        engine.url,
        execution_options=engine.get_execution_options(),
    )
    try:
        yield isolated
    finally:
        isolated.dispose()
