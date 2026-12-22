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

import base64
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import backoff
from flask import current_app
from flask_babel import gettext as _

from superset.distributed_lock import DistributedLock
from superset.exceptions import (
    AcquireDistributedLockFailedException,
    SupersetGenericErrorException,
)
from superset.extensions import cache_manager
from superset.extensions.storage.access import (
    access_for_write,
    allows,
    check_delete,
    DEFAULT_FRONTEND_ACCESS,
    ExtensionStorageEntryHidden,
)
from superset.extensions.storage.codecs import DEFAULT_CODEC, get_codec
from superset.extensions.storage.utils import build_storage_key, get_current_user_id


class ExtensionEphemeralTTLInvalid(SupersetGenericErrorException):
    """Raised when a `set` call's TTL is missing or exceeds MAX_TTL."""

    status = 400


class ExtensionEphemeralValueTooLarge(SupersetGenericErrorException):
    """Raised when a `set` call's value exceeds MAX_VALUE_SIZE."""

    status = 400


def _get_ephemeral_config() -> dict[str, Any]:
    return current_app.config["EXTENSIONS_EPHEMERAL_STORAGE"]


def _validate_ttl(ttl: int | None) -> int | None:
    """Validate a TTL against MAX_TTL. Raises if missing or over the limit."""
    if ttl is None:
        raise ExtensionEphemeralTTLInvalid(_("A TTL is required for ephemeral state."))
    if ttl <= 0:
        raise ExtensionEphemeralTTLInvalid(_("TTL must be a positive integer."))
    max_ttl = _get_ephemeral_config().get("MAX_TTL")
    if max_ttl is not None and ttl > max_ttl:
        raise ExtensionEphemeralTTLInvalid(
            _("TTL must not exceed %(max_ttl)d seconds.", max_ttl=max_ttl)
        )
    return ttl


def _validate_value_size(encoded: bytes) -> None:
    """Validate encoded value bytes against MAX_VALUE_SIZE. Raises if over."""
    max_size = _get_ephemeral_config().get("MAX_VALUE_SIZE")
    if max_size is None:
        return
    if len(encoded) > max_size:
        raise ExtensionEphemeralValueTooLarge(
            _(
                "Value exceeds the maximum allowed size of %(max_size)d bytes.",
                max_size=max_size,
            )
        )


#: TTL for the lock that serializes writes to one shared key (see
#: `_shared_key_lock`); the guarded section is a cache read and a write.
SHARED_LOCK_TTL_SECONDS = 5


@contextmanager
def _shared_key_lock(extension_id: str, key: str, shared: bool) -> Iterator[None]:
    """Serialize writes and deletes to one shared key.

    A REST write checks the entry's `frontend_access` and then writes, and
    the cache offers no compare-and-set. Holding this lock across both, in
    REST and backend writes alike, keeps a backend write that takes a key
    back to `"none"` from landing between a REST request's check and its
    write. User-scoped keys carry no frontend access and are not locked.

    Without a Redis coordination backend the lock is kept in the metadata
    database, so, as with Tier 3's `ExtensionStorageDAO.set`, taking it
    commits the caller's pending session work. The lock is a lease: a writer
    stalled past its TTL between the check and the write is not fenced off.
    """
    if not shared:
        yield
        return
    with DistributedLock(
        namespace="extension_ephemeral_shared",
        ttl_seconds=SHARED_LOCK_TTL_SECONDS,
        extension_id=extension_id,
        key=key,
    ):
        yield


def _envelope_access(envelope: dict[str, Any]) -> str:
    """The stored entry's frontend access; `"none"` for older envelopes."""
    return envelope.get("frontend_access", DEFAULT_FRONTEND_ACCESS)


class ExtensionEphemeralDAO:
    """Cache-backed key-value store for extensions (Tier 2).

    Thin wrapper around `cache_manager.extension_ephemeral_state_cache`
    (a pluggable Flask-Caching backend) that centralizes key-building and
    the MAX_TTL/MAX_VALUE_SIZE validation shared by the REST API
    (`api.py`) and the ambient `ephemeral_state` accessor (`ephemeral.py`),
    so both enforce the same limits rather than each parsing/validating
    independently.

    Values are encoded with a codec (see `superset.extensions.storage.codecs`)
    before being handed to the cache, and stored alongside the codec name in
    a small JSON-safe envelope (`{"codec": ..., "value": <base64 bytes>}`).
    This keeps behavior independent of which Flask-Caching backend the
    operator has configured: the default `SupersetMetastoreCache` backend
    serializes cached values with its own `JsonKeyValueCodec`, which would
    reject a non-JSON-serializable Python value (e.g. raw bytes) before it
    ever reached this DAO's own codec.

    The envelope also carries the entry's `frontend_access` (see
    `superset.extensions.storage.access`); an envelope without one counts as
    `"none"`. Methods take `from_rest=True` for REST requests on the shared
    scope, and leave it False for the extension's backend.

    Unlike Tier 3, there is no per-extension total quota here: the pluggable
    cache backend has no generic way to sum bytes across an extension's
    keys, so only a per-value size cap is enforced.
    """

    @staticmethod
    def _cache_key(extension_id: str, key: str, shared: bool) -> str:
        user_id = None if shared else get_current_user_id("ephemeral_state")
        return build_storage_key(extension_id, key, user_id, shared)

    @staticmethod
    def get_raw(
        extension_id: str,
        key: str,
        shared: bool = False,
        from_rest: bool = False,
    ) -> tuple[bytes, str] | None:
        """Return the raw encoded bytes and the codec they were encoded with.

        :param from_rest: True for a REST request on the shared scope; an
            entry the frontend may not read is then reported as missing.
        :returns: (raw_bytes, codec), or None if not found or expired.
        """
        cache_key = ExtensionEphemeralDAO._cache_key(extension_id, key, shared)
        envelope = cache_manager.extension_ephemeral_state_cache.get(cache_key)
        if envelope is None:
            return None
        if from_rest and not allows(_envelope_access(envelope), write=False):
            return None
        return base64.b64decode(envelope["value"]), envelope["codec"]

    @staticmethod
    def get(extension_id: str, key: str, shared: bool = False) -> Any:
        """Get a value from ephemeral state, decoded with the codec it was
        written with.

        :returns: The decoded value, or None if not found or expired.
        """
        raw = ExtensionEphemeralDAO.get_raw(extension_id, key, shared=shared)
        if raw is None:
            return None
        value, codec = raw
        return get_codec(codec).decode(value)

    @staticmethod
    # Under lock contention this retries up to seven times, waiting at most
    # 0.1s, 0.2s, ... 6.4s (full jitter), so a request can wait up to about
    # 12.7s before the lock error reaches the caller as a 500.
    @backoff.on_exception(
        backoff.expo,
        AcquireDistributedLockFailedException,
        factor=0.1,
        base=2,
        max_tries=8,
    )
    def set(
        extension_id: str,
        key: str,
        value: Any,
        ttl: int | None,
        codec: str = DEFAULT_CODEC,
        shared: bool = False,
        frontend_access: str | None = None,
        from_rest: bool = False,
    ) -> None:
        """Set a value in ephemeral state.

        `frontend_access` and `from_rest` work as in
        `ExtensionStorageDAO.set`: the backend sets the entry's access
        outright (default `"none"`), and a REST write is refused unless the
        existing entry allows it and can only keep or narrow its access.

        :param value: The value to store, encoded with `codec` before being
            handed to the cache backend.
        :raises ExtensionEphemeralTTLInvalid: if `ttl` is missing or exceeds
            MAX_TTL.
        :raises ExtensionEphemeralValueTooLarge: if the encoded value exceeds
            MAX_VALUE_SIZE.
        :raises ExtensionStorageAccessDenied: if a REST write targets an
            entry the frontend may read but not change. One it may not read
            is left as it is, and the call returns as it would for a
            missing key.
        """
        ttl = _validate_ttl(ttl)
        encoded = get_codec(codec).encode(value)
        _validate_value_size(encoded)
        cache_key = ExtensionEphemeralDAO._cache_key(extension_id, key, shared)
        cache = cache_manager.extension_ephemeral_state_cache
        with _shared_key_lock(extension_id, key, shared):
            current = None
            if from_rest:
                existing = cache.get(cache_key)
                current = _envelope_access(existing) if existing is not None else None
            try:
                access = access_for_write(frontend_access, current, from_rest)
            except ExtensionStorageEntryHidden:
                # Answered as for a missing key, leaving the entry as it is.
                return
            envelope = {
                "codec": codec,
                "value": base64.b64encode(encoded).decode("ascii"),
                "frontend_access": access,
            }
            cache.set(cache_key, envelope, timeout=ttl)

    @staticmethod
    @backoff.on_exception(
        backoff.expo,
        AcquireDistributedLockFailedException,
        factor=0.1,
        base=2,
        max_tries=8,
    )
    def delete(
        extension_id: str,
        key: str,
        shared: bool = False,
        from_rest: bool = False,
    ) -> None:
        """Delete a value from ephemeral state.

        With `from_rest` set (a REST request on the shared scope), an
        entry the frontend may not read is left alone as if missing, and one
        it may read but not change raises `ExtensionStorageAccessDenied`.
        """
        cache_key = ExtensionEphemeralDAO._cache_key(extension_id, key, shared)
        cache = cache_manager.extension_ephemeral_state_cache
        with _shared_key_lock(extension_id, key, shared):
            if from_rest:
                existing = cache.get(cache_key)
                if existing is None or not check_delete(
                    _envelope_access(existing), from_rest
                ):
                    return
            cache.delete(cache_key)
