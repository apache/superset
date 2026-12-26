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
"""Optional execution-owner hooks around a live warehouse cursor.

Ordinary web and Celery execution are unchanged. An in-process execution owner
can register cancellation while keeping its async runtime out of model code.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from contextvars import ContextVar
from typing import Any, TYPE_CHECKING

from sqlalchemy import event
from sqlalchemy.engine import Engine

if TYPE_CHECKING:
    from superset.models.core import Database

cursor_scope: ContextVar[
    Callable[[Database, Any, str | None, str | None], AbstractContextManager[None]]
    | None
] = ContextVar("warehouse_cursor_scope", default=None)


@contextmanager
def cancellable_cursor(
    database: Database,
    cursor: Any,
    catalog: str | None = None,
    schema: str | None = None,
) -> Iterator[None]:
    """Let the execution owner capture cancellation before blocking DBAPI I/O."""
    scope = cursor_scope.get()
    if scope is None:
        yield
    else:
        with scope(database, cursor, catalog, schema):
            yield


before_warehouse_access: ContextVar[Callable[[], None] | None] = ContextVar(
    "warehouse_before_access", default=None
)
check_deadline: ContextVar[Callable[[], None] | None] = ContextVar(
    "warehouse_check_deadline", default=None
)
after_execute: ContextVar[Callable[[], None] | None] = ContextVar(
    "warehouse_after_execute", default=None
)


query_recorded: ContextVar[Callable[[int], None] | None] = ContextVar(
    "warehouse_query_recorded", default=None
)


def report_query_recorded(query_id: int) -> None:
    """Tell the execution owner which history row records the run.

    The owner can then name the row in a reply it must give before the run ends.
    """
    if report := query_recorded.get():
        report(query_id)


def check_query_deadline() -> None:
    """Stop before metadata access or another statement after warehouse I/O."""
    if check := check_deadline.get():
        check()


def query_executed() -> None:
    """Refresh cancellation handles exposed only after driver execution."""
    if refresh := after_execute.get():
        refresh()


_engine_scope: ContextVar[tuple[Database, Engine, str | None, str | None] | None] = (
    ContextVar("warehouse_engine_scope", default=None)
)


@contextmanager
def without_execution_hooks() -> Iterator[None]:
    """Keep cancellation I/O independent of the query it is cancelling.

    Preserve unrelated context, such as authentication and tenant routing, while
    preventing prequeries from checking the abandoned deadline or registering
    cancellation recursively.
    """
    cursor_token = cursor_scope.set(None)
    access_token = before_warehouse_access.set(None)
    deadline_token = check_deadline.set(None)
    execute_token = after_execute.set(None)
    engine_token = _engine_scope.set(None)
    try:
        yield
    finally:
        _engine_scope.reset(engine_token)
        after_execute.reset(execute_token)
        check_deadline.reset(deadline_token)
        before_warehouse_access.reset(access_token)
        cursor_scope.reset(cursor_token)


@contextmanager
def cancellable_engine(
    database: Database, engine: Engine, catalog: str | None, schema: str | None
) -> Iterator[None]:
    """Cover SQLAlchemy warehouse statements, including metadata discovery.

    Listeners are installed once, at app initialization (see
    ``register_engine_listeners``), never added/removed on shared cached engines.
    Matching the engine excludes Superset metadata queries in the same context.
    """
    if cursor_scope.get() is None:
        yield
        return
    if admit := before_warehouse_access.get():
        # Before any connection is opened, including prequeries on connect.
        admit()
    token = _engine_scope.set((database, engine, catalog, schema))
    try:
        yield
    finally:
        _engine_scope.reset(token)


def _before_cursor_execute(
    conn: Any,
    cursor: Any,
    statement: str,
    parameters: Any,
    context: Any,
    executemany: bool,
) -> None:
    """Register SQLAlchemy's live cursor with the execution owner."""
    if (scope := _engine_scope.get()) is None or conn.engine is not scope[1]:
        return
    database, _, catalog, schema = scope
    manager = cancellable_cursor(database, cursor, catalog, schema)
    manager.__enter__()
    context._superset_cancellation_scope = manager


def _after_cursor_execute(
    conn: Any,
    cursor: Any,
    statement: str,
    parameters: Any,
    context: Any,
    executemany: bool,
) -> None:
    """Release the statement's cancellation registration on success."""
    if manager := getattr(context, "_superset_cancellation_scope", None):
        context._superset_cancellation_scope = None
        manager.__exit__(None, None, None)


def _handle_error(context: Any) -> None:
    """Release the failed statement's cancellation registration."""
    execution = context.execution_context
    if manager := getattr(execution, "_superset_cancellation_scope", None):
        execution._superset_cancellation_scope = None
        error = context.original_exception
        try:
            manager.__exit__(type(error), error, error.__traceback__)
        except BaseException:  # pylint: disable=broad-except
            # SQLAlchemy catches only Exception from handle_error listeners.
            # Let it close the cursor and roll back before the execution owner
            # raises its deadline outside this listener.
            return


_ENGINE_LISTENERS: tuple[tuple[str, Callable[..., None]], ...] = (
    ("before_cursor_execute", _before_cursor_execute),
    ("after_cursor_execute", _after_cursor_execute),
    ("handle_error", _handle_error),
)


def register_engine_listeners() -> None:
    """Attach the cancellation listeners to every SQLAlchemy ``Engine``, once.

    The listeners are class-level, so SQLAlchemy stores them in deques shared
    by every engine in the process, including the metadata database's.
    SQLAlchemy iterates those deques without a lock on every statement and
    treats listener registration as configuration-time only: appending while
    another thread dispatches an event raises ``RuntimeError: deque mutated
    during iteration`` in that thread. App initialization calls this before
    any request or worker thread exists, so later imports of this module on
    a request path find the listeners in place and mutate nothing.

    Idempotent: a listener already attached is left alone.
    """
    for identifier, listener in _ENGINE_LISTENERS:
        if not event.contains(Engine, identifier, listener):
            event.listen(Engine, identifier, listener)


# Importing the module registers the listeners too, so processes that never run
# the app factory (scripts, some tests) still get them. The app factory imports
# this module during initialization, before any thread runs a query.
register_engine_listeners()
