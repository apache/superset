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
a load that fails drops the tables the earlier loads created.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import NamedTuple

logger = logging.getLogger(__name__)


class _DataLoad(NamedTuple):
    load: Callable[[], None]
    #: Undoes the load, or ``None`` when it cannot be undone.
    undo: Callable[[], None] | None


_pending: ContextVar[list[_DataLoad] | None] = ContextVar(
    "pending_import_data_loads", default=None
)


def defer_data_load(
    load: Callable[[], None], undo: Callable[[], None] | None = None
) -> None:
    """
    Run ``load`` when the enclosing ``deferred_data_loads`` block finishes, or
    now when there is none.
    """
    pending = _pending.get()
    if pending is None:
        load()
    else:
        pending.append(_DataLoad(load, undo))


@contextmanager
def deferred_data_loads() -> Iterator[None]:
    """
    Hold the data loads deferred in this block, and run them once it finishes
    without an error. They are dropped if it raises. When a load fails, the
    loads already run (and the failed one) are undone, newest first.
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
            data_load.load()
        except Exception:
            for done in reversed(pending[: index + 1]):
                if done.undo is None:
                    continue
                try:
                    done.undo()
                except Exception:  # pylint: disable=broad-except
                    logger.exception("Could not undo an import data load")
            raise
