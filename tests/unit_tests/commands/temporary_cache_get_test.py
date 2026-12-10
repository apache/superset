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
from typing import Optional

import pytest
from redis.exceptions import TimeoutError as RedisTimeoutError
from sqlalchemy.exc import SQLAlchemyError

from superset.commands.temporary_cache.exceptions import TemporaryCacheGetFailedError
from superset.commands.temporary_cache.get import GetTemporaryCacheCommand
from superset.commands.temporary_cache.parameters import CommandParameters


class _RaisingCommand(GetTemporaryCacheCommand):
    def __init__(self, cmd_params: CommandParameters, exc: Exception):
        super().__init__(cmd_params)
        self._exc = exc

    def get(self, cmd_params: CommandParameters) -> Optional[str]:
        raise self._exc


@pytest.mark.parametrize(
    "exc",
    [
        SQLAlchemyError("db timeout"),
        RedisTimeoutError("Timeout writing to socket"),
        OSError(110, "Connection timed out"),
    ],
)
def test_run_wraps_backend_errors_as_typed_get_failed_error(exc: Exception):
    """
    A low-level backend error (DB or cache/Redis connection/timeout) must not
    escape ``run()`` -- it should be caught and re-raised as the typed
    ``TemporaryCacheGetFailedError`` so the API layer can return a handled
    response instead of an unhandled 500.
    """
    command = _RaisingCommand(CommandParameters(resource_id=1, key="abc"), exc)

    with pytest.raises(TemporaryCacheGetFailedError) as excinfo:
        command.run()

    assert excinfo.value.__cause__ is exc


def test_run_returns_value_on_success():
    class _Command(GetTemporaryCacheCommand):
        def get(self, cmd_params: CommandParameters) -> Optional[str]:
            return "value"

    command = _Command(CommandParameters(resource_id=1, key="abc"))

    assert command.run() == "value"
