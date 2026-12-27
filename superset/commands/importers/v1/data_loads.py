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
Data loads that run outside the import's metadata transaction.

A dataset in an import bundle can carry a ``data`` URI. When the dataset's
database is not the metadata database, ``load_data`` writes the table on its
own connection, so the command's rollback does not undo it. Inside
``deferred_data_loads`` those loads wait until the whole bundle has been
imported, so a dataset refused later in the bundle leaves no table behind, and
a load that fails drops the tables the earlier loads created. The loads run
before the command commits the metadata, so the tables they created are also
dropped when that commit fails and the session rolls back.

A deferred load runs after the error context of the file that deferred it has
closed. ``data_load_error_context`` records that context, and each deferred
load runs inside the one recorded when it was deferred, so a load that fails
is reported the same way whether it ran during the import or after it.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from contextvars import ContextVar
from typing import Any, NamedTuple

from sqlalchemy import event
from sqlalchemy.orm import scoped_session

logger = logging.getLogger(__name__)


#: Opens a context that reports the errors raised inside it.
ErrorContext = Callable[[], AbstractContextManager[None]]


class _DataLoad(NamedTuple):
    load: Callable[[], None]
    #: Undoes the load, or ``None`` when it cannot be undone.
    undo: Callable[[], None] | None
    #: Reports a failure of the load, or ``None`` to raise it unchanged.
    error_context: ErrorContext | None


_pending: ContextVar[list[_DataLoad] | None] = ContextVar(
    "pending_import_data_loads", default=None
)

_error_context: ContextVar[ErrorContext | None] = ContextVar(
    "import_data_load_error_context", default=None
)


@contextmanager
def data_load_error_context(error_context: ErrorContext) -> Iterator[None]:
    """
    Run the data loads deferred in this block inside ``error_context()``.

    ``error_context`` is called when the load runs, so it must not depend on
    state that the block changes or that is gone once the block has closed.
    """
    token = _error_context.set(error_context)
    try:
        yield
    finally:
        _error_context.reset(token)


def defer_data_load(
    load: Callable[[], None], undo: Callable[[], None] | None = None
) -> None:
    """
    Run ``load`` when the enclosing ``deferred_data_loads`` block finishes, or
    now when there is none. A deferred load runs inside the error context of
    the enclosing ``data_load_error_context`` block, if any.
    """
    pending = _pending.get()
    if pending is None:
        load()
    else:
        pending.append(_DataLoad(load, undo, _error_context.get()))


@contextmanager
def deferred_data_loads() -> Iterator[None]:
    """
    Hold the data loads deferred in this block, and run them once it finishes
    without an error. They are dropped if it raises. When a load fails, the
    loads already run (and the failed one) are undone, newest first. When they
    all succeed, they are undone if the session's transaction then rolls back
    instead of committing.
    """
    if _pending.get() is not None:
        # Nested commands share the outermost block.
        yield
        return

    pending: list[_DataLoad] = []
    token = _pending.set(pending)
    try:
        yield
    finally:
        _pending.reset(token)

    for index, data_load in enumerate(pending):
        try:
            if data_load.error_context is None:
                data_load.load()
            else:
                with data_load.error_context():
                    data_load.load()
        except Exception:
            _undo(pending[: index + 1])
            raise

    _undo_on_rollback(pending)


def _undo(done: list[_DataLoad]) -> None:
    """Undo the loads in ``done``, newest first."""
    for data_load in reversed(done):
        if data_load.undo is None:
            continue
        try:
            data_load.undo()
        except Exception:  # pylint: disable=broad-except
            logger.exception("Could not undo an import data load")


def _undo_on_rollback(done: list[_DataLoad]) -> None:
    """
    Keep the undo list until the metadata transaction ends: undo the loads if
    it rolls back (for example when the commit fails), forget them once it
    commits.
    """
    if all(data_load.undo is None for data_load in done):
        return

    # pylint: disable=import-outside-toplevel
    from superset import db

    session = db.session
    if isinstance(session, scoped_session):
        session = session()

    def on_commit(_: Any) -> None:
        event.remove(session, "after_rollback", on_rollback)

    def on_rollback(_: Any) -> None:
        event.remove(session, "after_commit", on_commit)
        _undo(done)

    event.listen(session, "after_commit", on_commit, once=True)
    event.listen(session, "after_rollback", on_rollback, once=True)
