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
from __future__ import annotations

import pickle
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, TYPE_CHECKING, TypedDict, Union
from uuid import UUID

from marshmallow import Schema, ValidationError

from superset.key_value.exceptions import (
    KeyValueCodecDecodeException,
    KeyValueCodecEncodeException,
)
from superset.utils import json
from superset.utils.backports import StrEnum

if TYPE_CHECKING:
    from sqlalchemy.orm import Query

Key = Union[int, UUID]


class KeyValueFilter(TypedDict, total=False):
    resource: str
    id: int | None
    uuid: UUID | None


@dataclass(frozen=True)
class RowLock:
    """
    Row lock to take when reading a key-value entry, held for the rest of the
    transaction. The fields map to the arguments of ``Query.with_for_update``;
    the defaults take an exclusive ``FOR UPDATE`` lock.
    """

    # Shared lock (``FOR SHARE`` / ``LOCK IN SHARE MODE``) instead of exclusive
    read: bool = False
    nowait: bool = False
    skip_locked: bool = False
    # Postgres only (``FOR KEY SHARE`` / ``FOR NO KEY UPDATE``)
    key_share: bool = False

    def apply(self, query: Query) -> Query:
        return query.with_for_update(
            read=self.read,
            nowait=self.nowait,
            skip_locked=self.skip_locked,
            key_share=self.key_share,
        )


class KeyValueResource(StrEnum):
    APP = "app"
    ALERT_REPORT_CONFIG = "alert_report_config"
    DASHBOARD_PERMALINK = "dashboard_permalink"
    EXCEL_EXPORT_DOWNLOAD = "excel_export_download"
    EXPLORE_PERMALINK = "explore_permalink"
    METASTORE_CACHE = "superset_metastore_cache"
    LOCK = "lock"
    # Self-service AUTH_DB password recovery: outstanding single-use tokens
    # (stored as verifiers only) and the per-address resend cooldown.
    PASSWORD_RECOVERY_THROTTLE = "password_recovery_throttle"  # noqa: S105
    PASSWORD_RECOVERY_TOKEN = "password_recovery_token"  # noqa: S105
    PKCE_CODE_VERIFIER = "pkce_code_verifier"
    # Verify attempts against a pending second-factor sign-in, one row per
    # attempt, so the limit holds without a configured cache.
    SECOND_FACTOR_ATTEMPT = "second_factor_attempt"
    # Per-user failure and send counts, resends and the verified marker of
    # pending second-factor sign-ins.
    SECOND_FACTOR_THROTTLE = "second_factor_throttle"
    SEMANTIC_EXECUTION = "semantic_execution"
    SQLLAB_PERMALINK = "sqllab_permalink"


SEMANTIC_INSTALL_ID_KEY: UUID = UUID("b75b1c70-5553-4c5b-868b-bf8d99612626")

# Stable UUIDs for resources that keep one named row in the key-value store.
FIXED_RESOURCE_KEYS: dict[KeyValueResource, UUID] = {
    KeyValueResource.ALERT_REPORT_CONFIG: UUID("d4f7d2f0-bbd7-4d03-b1da-09c70f5705ec"),
}


class SharedKey(StrEnum):
    DASHBOARD_PERMALINK_SALT = "dashboard_permalink_salt"
    EXPLORE_PERMALINK_SALT = "explore_permalink_salt"
    SQLLAB_PERMALINK_SALT = "sqllab_permalink_salt"
    # Monotonically increasing version used to revoke outstanding guest tokens.
    # Bumping it invalidates every guest token minted with a lower version.
    GUEST_TOKEN_REVOCATION_VERSION = "guest_token_revocation_version"  # noqa: S105
    # Per-deployment retention window (days) for purging soft-deleted entities.
    # Read live each run by deletion_retention.purge_soft_deleted; falls back to
    # SOFT_DELETE_RETENTION_DAYS when unset. 0 disables the purge.
    SOFT_DELETE_RETENTION_DAYS = "soft_delete_retention_days"
    # FAB view menus an extension's API registered. Recorded so role sync
    # classifies their permissions admin-only even in a process where no
    # extension loaded. See `superset.extensions.permissions`.
    EXTENSION_RESOURCES = "extension_resources"


class KeyValueCodec(ABC):
    @abstractmethod
    def encode(self, value: Any) -> bytes: ...

    @abstractmethod
    def decode(self, value: bytes) -> Any: ...


def _contains_bytes(value: Any) -> bool:
    """Whether ``value`` is, or nests, a raw bytes-like object."""
    if isinstance(value, (bytes, bytearray, memoryview)):
        return True
    if isinstance(value, dict):
        return any(_contains_bytes(k) or _contains_bytes(v) for k, v in value.items())
    if isinstance(value, (list, tuple, set, frozenset)):
        return any(_contains_bytes(v) for v in value)
    return False


class JsonKeyValueCodec(KeyValueCodec):
    def encode(self, value: dict[Any, Any]) -> bytes:
        # JSON has no binary type; bytes, top-level or nested, must not be
        # silently stringified
        if _contains_bytes(value):
            raise KeyValueCodecEncodeException("Cannot JSON-encode a bytes value")
        try:
            # keep NaN/Infinity round-trippable, as stdlib json did, rather than
            # coercing them to null
            return bytes(
                json.dumps(value, allow_nan=True, ignore_nan=False),
                encoding="utf-8",
            )
        except TypeError as ex:
            raise KeyValueCodecEncodeException(str(ex)) from ex

    def decode(self, value: bytes) -> dict[Any, Any]:
        try:
            # allow_nan keeps entries written before the switch to
            # superset.utils.json (stdlib json emitted NaN/Infinity) readable
            return json.loads(value, allow_nan=True)
        except TypeError as ex:
            raise KeyValueCodecDecodeException(str(ex)) from ex


class PickleKeyValueCodec(KeyValueCodec):
    def encode(self, value: dict[Any, Any]) -> bytes:
        return pickle.dumps(value)

    def decode(self, value: bytes) -> dict[Any, Any]:
        return pickle.loads(value)  # noqa: S301


class BinaryKeyValueCodec(KeyValueCodec):
    """Identity codec for raw bytes; stored as-is, no transformation applied.

    JSON has no binary type, so a caller transporting this codec's value
    over a JSON transport (e.g. a REST API) must carry it as a base64
    string on the wire. That base64 encoding/decoding is a transport
    concern handled by the REST layer around this codec, not something
    this codec's `encode`/`decode` does itself.
    """

    def encode(self, value: bytes) -> bytes:
        return value

    def decode(self, value: bytes) -> bytes:
        return value


class MarshmallowKeyValueCodec(JsonKeyValueCodec):
    def __init__(self, schema: Schema):
        self.schema = schema

    def encode(self, value: dict[Any, Any]) -> bytes:
        try:
            obj = self.schema.dump(value)
            return super().encode(obj)
        except ValidationError as ex:
            raise KeyValueCodecEncodeException(message=str(ex)) from ex

    def decode(self, value: bytes) -> dict[Any, Any]:
        try:
            obj = super().decode(value)
            return self.schema.load(obj)
        except ValidationError as ex:
            raise KeyValueCodecEncodeException(message=str(ex)) from ex
