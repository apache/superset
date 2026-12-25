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
import hashlib
import itertools
import logging
import math
import pickle
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, ExitStack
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
from superset.extensions.storage.utils import (
    build_cache_key,
    build_storage_key,
    get_current_user_id,
    KEY_PREFIX,
)
from superset.key_value.exceptions import KeyValueCodecDecodeException

logger = logging.getLogger(__name__)


class ExtensionEphemeralTTLInvalid(SupersetGenericErrorException):
    """Raised when a `set` call's TTL is missing or exceeds MAX_TTL."""

    status = 400


class ExtensionEphemeralValueTooLarge(SupersetGenericErrorException):
    """Raised when a `set` call's value exceeds MAX_VALUE_SIZE."""

    status = 400


class ExtensionEphemeralKeyLimitReached(SupersetGenericErrorException):
    """Raised when a REST request would create a shared key past
    MAX_REST_SHARED_KEYS."""

    status = 413

    def __init__(self, extension_id: str, limit: int) -> None:
        super().__init__(
            message=_(
                "Extension '%(extension_id)s' has reached the limit of "
                "%(limit)d shared keys created over the REST API. Remove a key "
                "or wait for one to expire.",
                extension_id=extension_id,
                limit=limit,
            ),
        )


class ExtensionEphemeralKeyLimitInvalid(SupersetGenericErrorException):
    """Raised when MAX_REST_SHARED_KEYS is set to something other than a
    non-negative integer or None."""

    status = 500

    def __init__(self) -> None:
        super().__init__(
            message="EXTENSIONS_EPHEMERAL_STORAGE['MAX_REST_SHARED_KEYS'] must "
            "be a non-negative integer or None.",
        )


#: Used when `EXTENSIONS_EPHEMERAL_STORAGE` has no `MAX_REST_SHARED_KEYS`
#: entry, e.g. when a deployment replaces the whole dict to pick a cache
#: backend. Set the entry to `None` to turn the limit off.
DEFAULT_MAX_REST_SHARED_KEYS = 1000


def _get_ephemeral_config() -> dict[str, Any]:
    return current_app.config["EXTENSIONS_EPHEMERAL_STORAGE"]


def _validate_ttl(ttl: int | None) -> int:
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

#: How often a write or delete is tried while a storage lock is busy. The waits
#: in between are at most 0.1s, 0.2s, ... 6.4s (full jitter), so a call can wait
#: up to about 12.7s before the lock error reaches the caller (a 503 over REST).
LOCK_MAX_TRIES = 8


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


def _now() -> float:
    return time.time()


#: Each process logs a given limit warning at most once per extension in this
#: many seconds, so a client that keeps retrying doesn't flood the log.
LIMIT_WARNING_INTERVAL_SECONDS = 60

#: When this process last logged each (extension id, message) limit warning.
_limit_warnings: dict[tuple[str, str], float] = {}
_limit_warnings_lock = threading.Lock()


def _warn_limit(extension_id: str, message: str, *args: Any) -> None:
    """Log a warning about an extension's shared key limit, unless this
    process logged the same one for it within the interval.

    :param message: Log format string whose first argument is the extension
        id, followed by `args`.
    """
    now = time.monotonic()
    warning = (extension_id, message)
    with _limit_warnings_lock:
        last = _limit_warnings.get(warning)
        if last is not None and now - last < LIMIT_WARNING_INTERVAL_SECONDS:
            return
        _limit_warnings[warning] = now
    logger.warning(message, extension_id, *args)


#: What a cache's codec raises for bytes another codec wrote. `pickle` can
#: raise nearly any of these on bytes that aren't a pickle. Backend errors
#: (SQLAlchemy, Redis) aren't among them.
_DECODE_ERRORS = (
    KeyValueCodecDecodeException,
    pickle.UnpicklingError,
    AttributeError,
    EOFError,
    ImportError,
    LookupError,
    TypeError,
    ValueError,
)


def _get_decodable(cache_key: str) -> tuple[Any, bool]:
    """Read a cache entry, logging one the cache can't decode instead of
    raising. That happens when an operator changes the cache's `CODEC` while
    older entries are still live.

    :returns: (value, undecodable); the value is None for a missing or
        undecodable entry.
    """
    try:
        return cache_manager.extension_ephemeral_state_cache.get(cache_key), False
    except _DECODE_ERRORS as ex:
        # Not the traceback or message, which can quote the stored value.
        logger.warning(
            "Treating ephemeral cache entry %s as missing: the cache can't "
            "decode it (%s)",
            cache_key,
            type(ex).__name__,
        )
        return None, True


def _configured_rest_shared_keys() -> Any:
    """MAX_REST_SHARED_KEYS as configured, unchecked."""
    return _get_ephemeral_config().get(
        "MAX_REST_SHARED_KEYS", DEFAULT_MAX_REST_SHARED_KEYS
    )


def _max_rest_shared_keys() -> int | None:
    """The checked limit. REST shared requests call this before they read or
    write anything, so an invalid value fails them with nothing changed; the
    value itself goes to the log, not the response.

    :raises ExtensionEphemeralKeyLimitInvalid: if the value isn't a
        non-negative integer or None.
    """
    limit = _configured_rest_shared_keys()
    if limit is not None and (
        isinstance(limit, bool) or not isinstance(limit, int) or limit < 0
    ):
        logger.error(
            "EXTENSIONS_EPHEMERAL_STORAGE['MAX_REST_SHARED_KEYS'] must be a "
            "non-negative integer or None, not %r",
            limit,
        )
        raise ExtensionEphemeralKeyLimitInvalid()
    return limit


def _rest_index_key(extension_id: str) -> str:
    """Cache key of an extension's index of REST-created shared keys. Its
    third part can't collide with a `shared` or `user` storage key."""
    return build_cache_key(KEY_PREFIX, extension_id, "rest-shared-index")


def _index_entry(key: str) -> str:
    """Fixed-length name for a key in the index, so the index's size depends
    only on how many keys it holds."""
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


@contextmanager
def _rest_shared_index(extension_id: str) -> Iterator[dict[str, float]]:
    """Lock and load an extension's index of REST-created shared keys.

    The index maps each key to the time its entry expires, so keys drop out
    as their TTL runs out. Entries the cache evicts early stay counted until
    that time, so the count is normally an upper bound. If the cache evicts
    the index itself, counting starts over while the stored values live on:
    each is counted again only when the frontend next updates it, so until
    then the count can be too low. An index the cache can't decode counts as
    evicted and is replaced or deleted. The index is written back when the
    block changes it and exits without raising.
    """
    with DistributedLock(
        namespace="extension_ephemeral_shared_index",
        ttl_seconds=SHARED_LOCK_TTL_SECONDS,
        extension_id=extension_id,
    ):
        cache = cache_manager.extension_ephemeral_state_cache
        index_key = _rest_index_key(extension_id)
        now = _now()
        stored, undecodable = _get_decodable(index_key)
        index = {name: exp for name, exp in (stored or {}).items() if exp > now}
        loaded = dict(index)
        yield index
        if index == loaded and not undecodable:
            return
        if index:
            timeout = max(1, math.ceil(max(index.values()) - now))
            # Some backends report a failed write by returning False.
            if cache.set(index_key, index, timeout=timeout) is False:
                _warn_limit(
                    extension_id,
                    "The cache refused the shared key index of extension %s, so "
                    "its MAX_REST_SHARED_KEYS count can be too low",
                )
        else:
            cache.delete(index_key)


def _clear_rest_index(extension_id: str) -> None:
    """Drop the index while the limit is off, so turning it back on starts a
    fresh count."""
    index_key = _rest_index_key(extension_id)
    index, undecodable = _get_decodable(index_key)
    if index is not None or undecodable:
        cache_manager.extension_ephemeral_state_cache.delete(index_key)


def _record_rest_write(
    extension_id: str,
    key: str,
    ttl: int,
    limit: int | None,
    record: bool = True,
    update: bool = False,
) -> None:
    """Count a REST write to a REST-created shared key against
    MAX_REST_SHARED_KEYS.

    A new key not in the index takes a slot, refused once the extension
    holds the limit. An update of a stored REST-created key is never
    refused: if its entry lapsed or was evicted before the key, it takes a
    slot again even past the limit, so the index can run over by at most the
    keys that already exist. The entry's expiry never moves earlier, so a
    value write that fails after a shorter TTL leaves the older value
    counted.

    :param limit: The checked MAX_REST_SHARED_KEYS (see
        `_max_rest_shared_keys`).
    :param record: False to check the limit without taking a slot, so a PUT
        to a hidden key answers as one to a missing key.
    :param update: True when the key's stored value was created over REST.
    :raises ExtensionEphemeralKeyLimitReached: if a new key needs a slot and
        the limit is reached.
    """
    if limit is None:
        _clear_rest_index(extension_id)
        return
    entry = _index_entry(key)
    with _rest_shared_index(extension_id) as index:
        if entry not in index and len(index) >= limit:
            if not update:
                _warn_limit(
                    extension_id,
                    "Extension %s reached MAX_REST_SHARED_KEYS (%d)",
                    limit,
                )
                raise ExtensionEphemeralKeyLimitReached(extension_id, limit)
            _warn_limit(
                extension_id,
                "Extension %s went past MAX_REST_SHARED_KEYS (%d): an update of "
                "an existing key took its slot again",
                limit,
            )
        if record:
            index[entry] = max(index.get(entry, 0.0), _now() + ttl)


@contextmanager
def _freeing_rest_key(
    extension_id: str, key: str, lock_required: bool = True
) -> Iterator[Callable[[], Any]]:
    """Hold the index lock around a write that frees a key's slot, and yield
    the function that frees it.

    The lock comes before the write, so when it is held, the retry (see
    `ExtensionEphemeralDAO.set`) still finds the key REST-created. The block
    calls the function once its write has succeeded; a slot it doesn't free
    stays counted.

    Reads the limit unchecked: backend writes aren't limited, so an invalid
    value doesn't stop them, and REST requests have checked it by now.

    :param lock_required: False to run the block even if the index lock is
        busy. The function then frees nothing: the slot stays counted until
        its TTL runs out, which is logged.
    """
    if _configured_rest_shared_keys() is None:
        yield lambda: _clear_rest_index(extension_id)
        return
    with ExitStack() as stack:
        index: dict[str, float] = {}
        try:
            index = stack.enter_context(_rest_shared_index(extension_id))
        except AcquireDistributedLockFailedException:
            if lock_required:
                raise
            _warn_limit(
                extension_id,
                "The shared key index lock of extension %s stayed busy, so a key "
                "the backend overwrote counts against MAX_REST_SHARED_KEYS until "
                "its TTL runs out",
            )
        yield lambda: index.pop(_index_entry(key), None)


def _forget_rest_key(extension_id: str, key: str) -> None:
    """Free a key's slot, if it has one, after a REST delete or a backend
    delete of a REST-created or missing key."""
    with _freeing_rest_key(extension_id, key) as free_slot:
        free_slot()


def _envelope_access(envelope: dict[str, Any]) -> str:
    """The stored entry's frontend access; `"none"` for older envelopes."""
    return envelope.get("frontend_access", DEFAULT_FRONTEND_ACCESS)


def _rest_created(envelope: dict[str, Any]) -> bool:
    """Whether a REST write created the entry and the backend hasn't written
    it since."""
    return bool(envelope.get("rest_created", False))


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
    keys, so only a per-value size cap is enforced. REST requests can create
    at most MAX_REST_SHARED_KEYS shared keys per extension (see
    `_record_rest_write`). Their envelopes carry `"rest_created": True` until
    the backend writes or removes the key, which frees its slot. A backend
    `set` frees it only while the entry is still stored: once the cache has
    evicted the entry, nothing tells that the key was REST-created.

    Freeing a slot takes the extension-wide index lock, so a backend `set`
    of a REST-created key, or a backend `delete` of a REST-created or missing
    one, can, like a REST write, wait out the backoff (about 12.7s) under
    contention. The count is best-effort, so it never stops a backend `set`:
    if the index lock is still busy on the last try, the value is written
    anyway and the slot stays counted until its TTL runs out. A `set` that
    can't get the key's own lock (see `_shared_key_lock`) raises
    `AcquireDistributedLockFailedException` with nothing written. A `delete`
    raises it for either lock; it takes the index lock after deleting, so if
    that one is busy the value is gone, and deleting again frees the slot. If
    the cache reports that the write or delete failed, the slot stays counted.

    A backend `set` or `delete` of a shared entry the cache can't decode logs
    it and treats the entry as missing, so the backend can always replace or
    remove it. REST requests raise instead, since the entry's
    `frontend_access` can't be read.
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
        :raises ExtensionEphemeralKeyLimitReached: if a REST write would
            create a shared key past MAX_REST_SHARED_KEYS. Updates of
            existing keys are never refused.
        :raises ExtensionEphemeralKeyLimitInvalid: if a REST shared write
            finds MAX_REST_SHARED_KEYS misconfigured; nothing is written.
        :raises AcquireDistributedLockFailedException: if a storage lock the
            write needs is still busy on the last try; nothing is written.
        """
        tries = itertools.count(1)

        @backoff.on_exception(
            backoff.expo,
            AcquireDistributedLockFailedException,
            factor=0.1,
            base=2,
            max_tries=LOCK_MAX_TRIES,
        )
        def try_set() -> None:
            ExtensionEphemeralDAO._try_set(
                extension_id,
                key,
                value,
                ttl,
                codec=codec,
                shared=shared,
                frontend_access=frontend_access,
                from_rest=from_rest,
                last_try=next(tries) >= LOCK_MAX_TRIES,
            )

        try_set()

    @staticmethod
    def _try_set(
        extension_id: str,
        key: str,
        value: Any,
        ttl: int | None,
        codec: str,
        shared: bool,
        frontend_access: str | None,
        from_rest: bool,
        last_try: bool,
    ) -> None:
        """One try of `set`, raising if a lock it needs is busy.

        :param last_try: True to write a backend value even if the index lock
            is busy, leaving the key's slot counted.
        """
        ttl = _validate_ttl(ttl)
        encoded = get_codec(codec).encode(value)
        _validate_value_size(encoded)
        limit = _max_rest_shared_keys() if from_rest and shared else None
        cache_key = ExtensionEphemeralDAO._cache_key(extension_id, key, shared)
        cache = cache_manager.extension_ephemeral_state_cache
        with _shared_key_lock(extension_id, key, shared):
            existing = None
            if shared:
                existing = (
                    cache.get(cache_key) if from_rest else _get_decodable(cache_key)[0]
                )
            current = None
            if from_rest and existing is not None:
                current = _envelope_access(existing)
            try:
                access = access_for_write(frontend_access, current, from_rest)
            except ExtensionStorageEntryHidden:
                # Answered as for a missing key, leaving the entry as it is.
                _record_rest_write(extension_id, key, ttl, limit, record=False)
                return
            envelope: dict[str, Any] = {
                "codec": codec,
                "value": base64.b64encode(encoded).decode("ascii"),
                "frontend_access": access,
            }
            rest_created = existing is not None and _rest_created(existing)
            if from_rest and shared and (existing is None or rest_created):
                _record_rest_write(extension_id, key, ttl, limit, update=rest_created)
                envelope["rest_created"] = True
            if from_rest or not rest_created:
                cache.set(cache_key, envelope, timeout=ttl)
                return
            with _freeing_rest_key(
                extension_id, key, lock_required=not last_try
            ) as free_slot:
                # False means the REST-created value may still be stored.
                if cache.set(cache_key, envelope, timeout=ttl) is not False:
                    free_slot()

    @staticmethod
    @backoff.on_exception(
        backoff.expo,
        AcquireDistributedLockFailedException,
        factor=0.1,
        base=2,
        max_tries=LOCK_MAX_TRIES,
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

        :raises ExtensionEphemeralKeyLimitInvalid: if a REST shared delete
            finds MAX_REST_SHARED_KEYS misconfigured; nothing is deleted.
        """
        if from_rest and shared:
            _max_rest_shared_keys()
        cache_key = ExtensionEphemeralDAO._cache_key(extension_id, key, shared)
        cache = cache_manager.extension_ephemeral_state_cache
        with _shared_key_lock(extension_id, key, shared):
            if not shared:
                cache.delete(cache_key)
                return
            undecodable = False
            if from_rest:
                existing = cache.get(cache_key)
            else:
                existing, undecodable = _get_decodable(cache_key)
            if (
                from_rest
                and existing is not None
                and not check_delete(_envelope_access(existing), from_rest)
            ):
                return
            if existing is not None or undecodable:
                # False means the value may still be stored, so it stays counted.
                if cache.delete(cache_key) is False:
                    return
            # A missing entry may be one the cache evicted while its slot was
            # still counted, so its slot is freed too.
            if from_rest or existing is None or _rest_created(existing):
                _forget_rest_key(extension_id, key)
