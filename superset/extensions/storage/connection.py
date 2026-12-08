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

"""Independent credential transactions without competing for request pool slots."""

from __future__ import annotations

import os
from threading import RLock
from typing import Any

from flask import current_app
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import SingletonThreadPool, StaticPool

_lock = RLock()


def credential_bind(session: Session, mapper: type[Any]) -> Engine:
    """Reserve the caller connection first, then use a separate bounded pool.

    Recreating the configured pool preserves its connection creator, connection
    listeners, credentials, TLS options, limits and timeout. Caller work is never
    committed or rolled back by an independent credential transaction.
    """
    source = session.connection(bind_arguments={"mapper": mapper}).engine
    if isinstance(source.pool, (StaticPool, SingletonThreadPool)):
        # In-memory SQLite connections carry the database itself.
        return source
    with _lock:
        state = current_app.extensions.setdefault(
            "extension_credential_engines", {"pid": os.getpid(), "engines": {}}
        )
        engines: dict[Engine, Engine] = state["engines"]
        if state["pid"] != os.getpid():
            for engine in engines.values():
                engine.dispose(close=False)
            engines.clear()
            state["pid"] = os.getpid()
        if source not in engines:
            from superset.utils.core import pessimistic_connection_handling

            engines[source] = Engine(
                pool=source.pool.recreate(),
                dialect=source.dialect,
                url=source.url,
                execution_options=source.get_execution_options(),
                hide_parameters=source.hide_parameters,
            )
            pessimistic_connection_handling(engines[source])
        return engines[source]
