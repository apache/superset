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
"""Lets code deep inside an import add to the command's warnings."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

logger = logging.getLogger(__name__)

_collected: ContextVar[list[str] | None] = ContextVar("import_warnings", default=None)


@contextmanager
def collect_import_warnings(warnings: list[str]) -> Iterator[None]:
    """Append every warning added in this block to ``warnings``."""
    token = _collected.set(warnings)
    try:
        yield
    finally:
        _collected.reset(token)


def add_import_warning(message: str) -> None:
    """Log a warning, and return it with the result of the running import."""
    logger.warning(message)
    if (warnings := _collected.get()) is not None:
        warnings.append(message)
