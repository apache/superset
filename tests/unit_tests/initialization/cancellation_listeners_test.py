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
"""The cancellation ``Engine`` listeners must be in place before any thread runs.

They are class-level SQLAlchemy listeners, stored in deques that every engine
iterates without a lock. Registering them lazily, on the first query of a
worker, mutated those deques under concurrent requests and raised
``RuntimeError: deque mutated during iteration`` in whichever thread was
dispatching an event at the time.
"""

from __future__ import annotations

import importlib
import sys
import threading
from collections.abc import Iterator
from types import ModuleType
from typing import Any

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine

from superset.initialization import SupersetAppInitializer
from tests.unit_tests.conftest import build_app

MODULE = "superset.sql.execution.cancellation"

# Listener functions by event, named as in the module so the fixture below can
# detach and restore them on any version of it.
LISTENERS = (
    ("before_cursor_execute", "_before_cursor_execute"),
    ("after_cursor_execute", "_after_cursor_execute"),
    ("handle_error", "_handle_error"),
)


def _registered(module: ModuleType) -> list[bool]:
    """Report, per event, whether the module's listener is attached to Engine."""
    return [
        event.contains(Engine, identifier, getattr(module, name))
        for identifier, name in LISTENERS
    ]


def _detach(module: ModuleType) -> None:
    for identifier, name in LISTENERS:
        listener = getattr(module, name)
        if event.contains(Engine, identifier, listener):
            event.remove(Engine, identifier, listener)


def _attach(module: ModuleType) -> None:
    for identifier, name in LISTENERS:
        listener = getattr(module, name)
        if not event.contains(Engine, identifier, listener):
            event.listen(Engine, identifier, listener)


@pytest.fixture
def fresh_worker() -> Iterator[None]:
    """Put the process back to a worker that never imported the module.

    Test collection imports it long before any test runs, so without this the
    listeners would already be attached and every assertion below would pass
    vacuously. The original module and its listeners are restored afterwards,
    since other test modules hold references to its context variables.
    """
    package = importlib.import_module("superset.sql.execution")
    original = sys.modules.get(MODULE)
    if original is not None:
        _detach(original)
    sys.modules.pop(MODULE, None)
    if hasattr(package, "cancellation"):
        delattr(package, "cancellation")
    try:
        yield
    finally:
        current = sys.modules.get(MODULE)
        if current is not None and current is not original:
            _detach(current)
        if original is not None:
            sys.modules[MODULE] = original
            package.cancellation = original  # type: ignore[attr-defined]
            _attach(original)


def test_listeners_registered_at_app_init(fresh_worker: None) -> None:
    """Initializing the app attaches the listeners before any query runs."""
    assert MODULE not in sys.modules

    build_app()

    module = sys.modules.get(MODULE)
    assert module is not None, "app initialization never loaded the listeners"
    assert _registered(module) == [True, True, True]


def test_registration_is_idempotent(fresh_worker: None) -> None:
    """Repeated initialization and imports attach each listener only once."""
    engine = create_engine("sqlite://")

    def sizes() -> list[int]:
        """Count what SQLAlchemy iterates when dispatching on the engine."""
        return [
            len(list(engine.dispatch.before_cursor_execute)),
            len(list(engine.dispatch.after_cursor_execute)),
            # SQLAlchemy files Engine-targeted ``handle_error`` under the dialect.
            len(list(engine.dialect.dispatch.handle_error)),
        ]

    before = sizes()
    SupersetAppInitializer.setup_cancellation_listeners()
    registered = sizes()
    assert registered == [size + 1 for size in before]

    module = sys.modules[MODULE]
    SupersetAppInitializer.setup_cancellation_listeners()
    module.register_engine_listeners()
    importlib.import_module(MODULE)

    assert sizes() == registered
    assert _registered(module) == [True, True, True]
    engine.dispose()


def test_lazy_import_does_not_race_concurrent_dispatch(fresh_worker: None) -> None:
    """A request's first use of the module leaves in-flight dispatch alone.

    Deterministic reproduction of the production failure, with no timing
    dependence:

    - Thread A runs a statement and parks inside a class-level
      ``before_cursor_execute`` listener, so SQLAlchemy is part way through
      iterating the shared listener deque.
    - Thread B reaches a request path that imports the module lazily, as
      ``Database.get_sqla_engine`` and the SQL executor do.
    - A resumes and its dispatch loop advances the deque iterator.

    When the listeners are only attached by that lazy import, B appends to the
    deque A is iterating and A raises ``RuntimeError: deque mutated during
    iteration``. With them attached at app initialization, B's import changes
    nothing and both threads finish.
    """
    build_app()

    engine = create_engine("sqlite://")
    parked = threading.Event()
    resume = threading.Event()

    def park(conn: Any, *args: Any) -> None:
        if conn.engine is engine and not parked.is_set():
            parked.set()
            resume.wait(timeout=10)

    errors: list[BaseException] = []

    def thread_a() -> None:
        try:
            with engine.connect() as connection:
                connection.execute(text("SELECT 1"))
        except BaseException as ex:  # pylint: disable=broad-except
            errors.append(ex)
        finally:
            parked.set()

    def thread_b() -> None:
        try:
            assert parked.wait(timeout=10), "thread A never parked"
            # pylint: disable=import-outside-toplevel,unused-import
            from superset.sql.execution.cancellation import (  # noqa: F401
                cancellable_engine,
            )
        except BaseException as ex:  # pylint: disable=broad-except
            errors.append(ex)
        finally:
            resume.set()

    event.listen(Engine, "before_cursor_execute", park)
    try:
        threads = [threading.Thread(target=thread_a), threading.Thread(target=thread_b)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        assert not any(thread.is_alive() for thread in threads), "threads deadlocked"
    finally:
        event.remove(Engine, "before_cursor_execute", park)
        engine.dispose()

    assert not errors, f"concurrent dispatch raised: {errors!r}"
