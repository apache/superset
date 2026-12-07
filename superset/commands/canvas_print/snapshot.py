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
"""Temporary, owner-scoped print snapshots for Canvas PDF export."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from flask import current_app as app

from superset.commands.base import BaseCommand
from superset.commands.canvas_print.exceptions import CanvasPdfSnapshotNotFoundError
from superset.daos.key_value import KeyValueDAO
from superset.key_value.exceptions import KeyValueCodecDecodeException
from superset.key_value.types import JsonKeyValueCodec, KeyValueResource
from superset.utils.core import get_user_id
from superset.utils.decorators import transaction

RESOURCE = KeyValueResource.CANVAS_PRINT_SNAPSHOT
CODEC = JsonKeyValueCodec()


class CreateCanvasPrintSnapshotCommand(BaseCommand):
    """Store a validated print request for the current user until it expires.

    Committed before returning, so the rendering browser (which reads it through
    a separate request and database connection) can see it.
    """

    def __init__(self, value: dict[str, Any]) -> None:
        self._value = value

    @transaction()
    def run(self) -> UUID:
        self.validate()
        key = uuid4()
        ttl = timedelta(seconds=app.config["CANVAS_PDF_SNAPSHOT_TTL"])
        KeyValueDAO.delete_expired_entries(RESOURCE)
        KeyValueDAO.create_entry(
            RESOURCE,
            self._value,
            CODEC,
            key=key,
            expires_on=datetime.now() + ttl,
        )
        return key

    def validate(self) -> None:
        pass


class GetCanvasPrintSnapshotCommand(BaseCommand):
    """Return a snapshot to the user who created it, if it has not expired."""

    def __init__(self, key: UUID) -> None:
        self._key = key

    def run(self) -> dict[str, Any]:
        self.validate()
        entry = KeyValueDAO.get_entry(RESOURCE, self._key)
        if (
            entry is None
            or entry.is_expired()
            or entry.created_by_fk is None
            or entry.created_by_fk != get_user_id()
        ):
            raise CanvasPdfSnapshotNotFoundError()
        try:
            return CODEC.decode(entry.value)
        except KeyValueCodecDecodeException as ex:
            raise CanvasPdfSnapshotNotFoundError() from ex

    def validate(self) -> None:
        pass


class DeleteCanvasPrintSnapshotCommand(BaseCommand):
    """Remove a snapshot once its PDF has been generated (or generation failed)."""

    def __init__(self, key: UUID) -> None:
        self._key = key

    @transaction()
    def run(self) -> bool:
        self.validate()
        return KeyValueDAO.delete_entry(RESOURCE, self._key)

    def validate(self) -> None:
        pass
