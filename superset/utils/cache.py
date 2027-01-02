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

import inspect
import logging
import pickle
from collections.abc import Callable
from contextlib import nullcontext
from datetime import datetime, timedelta
from functools import wraps
from typing import Any

from flask import current_app as app, request
from flask_caching import Cache
from flask_caching.backends import NullCache
from werkzeug.wrappers import Response

from superset import db
from superset.constants import CACHE_DISABLED_TIMEOUT
from superset.extensions import cache_manager
from superset.models.cache import CacheKey
from superset.utils.cache_manager import configurable_hash_method
from superset.utils.dates import naive_utcnow
from superset.utils.hashing import hash_from_dict
from superset.utils.json import json_int_dttm_ser
from superset.utils.timing_metrics import timed

logger = logging.getLogger(__name__)


def saved_cache_timeout(chart: Any, datasource: Any) -> tuple[int | None, str | None]:
    """The data cache timeout saved on a chart or, failing that, on its
    datasource, and which of the two it comes from.

    ``dataset`` covers the datasource's own fallback chain: a SQL dataset's
    ``cache_timeout`` falls back to its database's.
    """
    if chart is not None and chart.cache_timeout is not None:
        return chart.cache_timeout, "chart"
    if (timeout := getattr(datasource, "cache_timeout", None)) is not None:
        return timeout, "dataset"
    return None, None


def default_data_cache_timeout(config: Any) -> tuple[int, str]:
    """The data cache timeout when neither chart nor datasource sets one, and
    the config key it comes from."""
    timeout = config["DATA_CACHE_CONFIG"].get("CACHE_DEFAULT_TIMEOUT")
    if timeout is not None:
        return timeout, "DATA_CACHE_CONFIG"
    return config["CACHE_DEFAULT_TIMEOUT"], "CACHE_DEFAULT_TIMEOUT"


def effective_cache_timeout(
    chart: Any, datasource: Any, config: Any
) -> tuple[int, str]:
    """The data cache timeout a saved chart's queries get, and where it comes
    from. ``QueryContextProcessor.get_cache_timeout`` resolves the same chain
    with the same two helpers."""
    timeout, source = saved_cache_timeout(chart, datasource)
    if timeout is not None and source is not None:
        return timeout, source
    return default_data_cache_timeout(config)


def generate_cache_key(values_dict: dict[str, Any], key_prefix: str = "") -> str:
    hash_str = hash_from_dict(values_dict, default=json_int_dttm_ser)
    cache_key = f"{key_prefix}{hash_str}"

    if logger.isEnabledFor(logging.DEBUG):
        # Log cache key generation for debugging
        logger.debug(
            "Cache key generated: %s from dict keys: %s",
            cache_key,
            list(values_dict.keys()),
        )

    return cache_key


def is_null_cache(cache_instance: Any) -> bool:
    """Whether ``cache_instance`` is backed by a ``NullCache``.

    Accepts a Flask-Caching ``Cache`` (whose backend is the ``cache`` attribute) as
    well as a bare cachelib backend, which has no such attribute.
    """
    return isinstance(getattr(cache_instance, "cache", cache_instance), NullCache)


def exceeds_max_cache_value_size(cache_key: str, value: Any) -> bool:
    """Check a value against ``DATA_CACHE_MAX_VALUE_SIZE`` before a data-cache write.

    This keeps one oversized value from flooding the cache backend (e.g.
    Redis/Memcached) and evicting many smaller entries. When the serialized
    (pickled) size of ``value`` is larger than the limit, a WARNING naming the key
    and size is logged and the ``skip_cache_value_too_large`` statsd counter is
    incremented; the caller must then skip the write. Cache writers use
    :func:`skip_oversized_cache_value`, which also removes any older value stored
    under the key.

    :returns: ``True`` when the value is too large and must not be cached. Always
        ``False`` when ``DATA_CACHE_MAX_VALUE_SIZE`` is ``None``, in which case the
        value is not serialized and no overhead is incurred.
    """
    max_value_size = app.config.get("DATA_CACHE_MAX_VALUE_SIZE")
    if max_value_size is None:
        return False
    value_size = len(pickle.dumps(value, protocol=pickle.HIGHEST_PROTOCOL))
    if value_size <= max_value_size:
        return False
    logger.warning(
        "Skipping cache set for key %s: serialized value size %d bytes "
        "exceeds DATA_CACHE_MAX_VALUE_SIZE (%d bytes)",
        cache_key,
        value_size,
        max_value_size,
    )
    app.config["STATS_LOGGER"].incr("skip_cache_value_too_large")
    return True


def skip_oversized_cache_value(
    cache_instance: Cache, cache_key: str, value: Any
) -> bool:
    """Decide whether a data-cache write must be skipped for size, and if so remove
    any older value stored under the same key.

    The chart, SQL executor, filter-value and compatible-metric writers call this
    before writing; ``.memoize()`` call sites (e.g. the Presto metadata caches) do
    not. Without the delete,
    an older, smaller value under ``cache_key`` would survive the skipped write and
    be served on the next read, even though a fresher result was just computed.
    With the delete, the next read misses and recomputes. Deleting is best-effort:
    a failure is logged and never raised, and it is a no-op for ``NullCache``.

    :returns: ``True`` when ``value`` exceeds ``DATA_CACHE_MAX_VALUE_SIZE`` and the
        caller must not write it (see :func:`exceeds_max_cache_value_size`).
    """
    if not exceeds_max_cache_value_size(cache_key, value):
        return False
    if not is_null_cache(cache_instance):
        try:
            cache_instance.delete(cache_key)
        except Exception:  # pylint: disable=broad-except
            logger.warning(
                "Could not delete cache key %s after skipping an oversized value",
                cache_key,
                exc_info=True,
            )
    return True


def set_and_log_cache(
    cache_instance: Cache,
    cache_key: str,
    cache_value: dict[str, Any],
    cache_timeout: int | None = None,
    datasource_uid: str | None = None,
    timer_key: str | None = None,
) -> bool:
    """Write a value to the cache, logging outcomes.

    :param timer_key: when given, the backend ``set`` call (including the
        backend's own serialization) is emitted as this StatsD timer. Skipped
        writes (null cache, disabled timeout, value too large) are not timed.

    :returns: ``True`` only when the value was actually persisted to the backend;
        ``False`` when caching was skipped (null cache, disabled timeout, value
        too large) or the backend write failed. Callers that need to know the
        value is really cached (e.g. the forced-refresh idempotency marker) must
        gate on this, since a silent skip would otherwise let a follow-up read
        serve a stale value.
    """
    if is_null_cache(cache_instance):
        return False

    timeout = (
        cache_timeout
        if cache_timeout is not None
        else app.config["CACHE_DEFAULT_TIMEOUT"]
    )

    # Skip caching if timeout is CACHE_DISABLED_TIMEOUT (no caching requested)
    if timeout == CACHE_DISABLED_TIMEOUT:
        return False
    try:
        dttm: str = naive_utcnow().isoformat().split(".")[0]
        value = {**cache_value, "dttm": dttm}

        # Skip caching results that are too large to protect the cache backend
        # (e.g. Redis/Memcached) from being flooded by huge result sets. The chart
        # still renders; the value is not cached and any older value under the
        # key is removed, so the next load re-queries instead of reading a cache
        # entry.
        if skip_oversized_cache_value(cache_instance, cache_key, value):
            return False

        # Flask-Caching's set() returns bool | None: cachelib backends can report
        # a failed write by returning False without raising, while some backends
        # return None (no status). Treat an explicit False as failure so callers
        # that gate on persistence (the forced-refresh marker) don't claim a write
        # that never landed; treat None as success.
        with timed(timer_key) if timer_key else nullcontext():
            persisted = cache_instance.set(cache_key, value, timeout=timeout)
        if persisted is False:
            logger.warning("Cache backend reported a failed set for key %s", cache_key)
            return False
        stats_logger = app.config["STATS_LOGGER"]
        stats_logger.incr("set_cache_key")

        # Log cache key details for debugging
        logger.debug(
            "CACHE SET - Key: %s, Datasource: %s, Timeout: %s",
            cache_key,
            datasource_uid,
            timeout,
        )

        if datasource_uid and app.config["STORE_CACHE_KEYS_IN_METADATA_DB"]:
            ck = CacheKey(
                cache_key=cache_key,
                cache_timeout=cache_timeout,
                datasource_uid=datasource_uid,
            )
            db.session.add(ck)
        return True
    except Exception:  # pylint: disable=broad-except
        # cache.set call can fail if the backend is down or if
        # the key is too large or whatever other reasons. This is a
        # best-effort write: log with the traceback at warning level so it
        # doesn't get reported to Sentry as an unhandled error (the Sentry
        # logging integration only captures ERROR+ as events).
        logger.warning("Could not cache key %s", cache_key, exc_info=True)
        return False


# If a user sets `max_age` to 0, for long the browser should cache the
# resource? Flask-Caching will cache forever, but for the HTTP header we need
# to specify a "far future" date.
ONE_YEAR = 365 * 24 * 60 * 60  # 1 year in seconds


def memoized_func(key: str, cache: Cache = cache_manager.cache) -> Callable[..., Any]:
    """
    Decorator with configurable key and cache backend.

        @memoized_func(key="{a}+{b}", cache=cache_manager.data_cache)
        def sum(a: int, b: int) -> int:
            return a + b

    In the example above the result for `1+2` will be stored under the key of name "1+2",
    in the `cache_manager.data_cache` cache.

    Note: this decorator should be used only with functions that return primitives,
    otherwise the deserialization might not work correctly.

    enable_cache is treated as True by default,
    except enable_cache = False is passed to the decorated function.

    force means whether to force refresh the cache and is treated as False by default,
    except force = True is passed to the decorated function.

    timeout of cache is set to CACHE_DEFAULT_TIMEOUT seconds by default,
    except cache_timeout = {timeout in seconds} is passed to the decorated function.

    :param key: a callable function that takes function arguments and returns
                the caching key.
    :param cache: a FlaskCache instance that will store the cache.
    """  # noqa: E501

    def wrap(f: Callable[..., Any]) -> Callable[..., Any]:
        def wrapped_f(*args: Any, **kwargs: Any) -> Any:
            should_cache = kwargs.pop("cache", True)
            force = kwargs.pop("force", False)
            # always popped, even when caching is skipped, so it is never forwarded
            # to the decorated function as an unexpected keyword argument.
            cache_timeout = kwargs.pop("cache_timeout", None)

            if not should_cache:
                return f(*args, **kwargs)

            # callers may explicitly pass ``cache_timeout=None`` (eg, when a database
            # has no custom metadata cache timeout configured), which should fall back
            # to the default timeout rather than be forwarded to the cache backend.
            # the config lookup happens here so the uncached path stays independent
            # of the Flask app config.
            if cache_timeout is None:
                cache_timeout = app.config["CACHE_DEFAULT_TIMEOUT"]

            # format the key using args/kwargs passed to the decorated function
            signature = inspect.signature(f)
            bound_args = signature.bind(*args, **kwargs)
            bound_args.apply_defaults()
            cache_key = key.format(**bound_args.arguments)

            try:
                obj = cache.get(cache_key)
            except Exception:  # pylint: disable=broad-except
                logger.warning("Could not get cache key %s", cache_key, exc_info=True)
                obj = None
            if not force and obj is not None:
                return obj
            obj = f(*args, **kwargs)

            # Skip caching if timeout is CACHE_DISABLED_TIMEOUT (no caching requested)
            if cache_timeout != CACHE_DISABLED_TIMEOUT:
                try:
                    cache.set(cache_key, obj, timeout=cache_timeout)
                except Exception:  # pylint: disable=broad-except
                    # cache.set can fail if the backend is unreachable or times out;
                    # the decorated function's result is still returned uncached
                    # rather than failing the request, mirroring set_and_log_cache.
                    logger.warning("Could not cache key %s", cache_key, exc_info=True)
            return obj

        return wrapped_f

    return wrap


def etag_cache(  # noqa: C901
    cache: Cache = cache_manager.cache,
    get_last_modified: Callable[..., datetime] | None = None,
    max_age: int | float | None = None,
    raise_for_access: Callable[..., Any] | None = None,
    skip: Callable[..., bool] | None = None,
) -> Callable[..., Any]:
    """
    A decorator for caching views and handling etag conditional requests.

    The decorator adds headers to GET requests that help with caching: Last-
    Modified, Expires and ETag. It also handles conditional requests, when the
    client send an If-Matches header.

    If a cache is set, the decorator will cache GET responses, bypassing the
    dataframe serialization. POST requests will still benefit from the
    dataframe cache for requests that produce the same SQL.

    """

    def decorator(f: Callable[..., Any]) -> Callable[..., Any]:  # noqa: C901
        # Compute the actual timeout to use
        timeout = max_age or app.config["CACHE_DEFAULT_TIMEOUT"]

        @wraps(f)
        def wrapper(*args: Any, **kwargs: Any) -> Response:  # noqa: C901
            # Check if the user can access the resource
            if raise_for_access:
                try:
                    raise_for_access(*args, **kwargs)
                except Exception:  # pylint: disable=broad-except
                    # If there's no access, bypass the cache and let the function
                    # handle the response.
                    return f(*args, **kwargs)

            # for POST requests we can't set cache headers, use the response
            # cache nor use conditional requests; this will still use the
            # dataframe cache in `superset/viz.py`, though.
            if request.method == "POST" or (skip and skip(*args, **kwargs)):
                return f(*args, **kwargs)

            response = None
            try:
                # build the cache key from the function arguments and any
                # other additional GET arguments (like `form_data`, eg).
                key_args = list(args)
                key_kwargs = kwargs.copy()
                key_kwargs.update(request.args)
                cache_key = wrapper.make_cache_key(  # type: ignore
                    f, *key_args, **key_kwargs
                )
                response = cache.get(cache_key)
            except Exception:  # pylint: disable=broad-except
                if app.debug:
                    raise
                logger.exception("Exception possibly due to cache backend.")

            # Check if the cache is stale. Default the content_changed_time to now
            # if we don't know when it was last modified.
            content_changed_time: datetime = naive_utcnow()
            if get_last_modified:
                content_changed_time = get_last_modified(*args, **kwargs)
                if (
                    response
                    and response.last_modified
                    and response.last_modified.timestamp()
                    < content_changed_time.timestamp()
                ):
                    # Bypass the cache if the response is stale
                    response = None

            # if no response was cached, compute it using the wrapped function
            if response is None:
                response = f(*args, **kwargs)

                # add headers for caching: Last Modified, Expires and ETag
                # always revalidate the cache if we're checking permissions or
                # if the response was modified
                if get_last_modified or raise_for_access:
                    # `Cache-Control: no-cache` asks the browser to always store
                    # the cache, but also must validate it with the server.
                    response.cache_control.no_cache = True
                else:
                    # `Cache-Control: Public` asks the browser to always store
                    # the cache.
                    response.cache_control.public = True

                response.last_modified = content_changed_time
                expiration = timeout or ONE_YEAR  # max_age=0 also means far future
                response.expires = response.last_modified + timedelta(
                    seconds=expiration
                )
                response.add_etag()

                # if we have a cache, store the response from the request
                try:
                    cache.set(cache_key, response, timeout=timeout)
                except Exception:  # pylint: disable=broad-except
                    if app.debug:
                        raise
                    logger.exception("Exception possibly due to cache backend.")

            return response.make_conditional(request)

        wrapper.uncached = f  # type: ignore
        wrapper.cache_timeout = timeout  # type: ignore
        wrapper.make_cache_key = cache._memoize_make_cache_key(  # type: ignore # pylint: disable=protected-access
            make_name=None, hash_method=configurable_hash_method
        )

        return wrapper

    return decorator
