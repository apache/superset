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

import logging
from datetime import datetime, timezone
from typing import Any

from flask import current_app, g, has_request_context
from flask_caching import Cache
from flask_caching.backends import NullCache
from pandas import DataFrame

from superset.common.db_query_status import QueryStatus
from superset.constants import CacheRegion, SemanticCacheStatus
from superset.exceptions import CacheLoadError
from superset.extensions import cache_manager
from superset.models.helpers import QueryResult
from superset.stats_logger import BaseStatsLogger
from superset.superset_typing import Column
from superset.utils.cache import set_and_log_cache
from superset.utils.core import error_msg_from_exception, get_stacktrace

logger = logging.getLogger(__name__)

_cache: dict[CacheRegion, Cache] = {
    CacheRegion.DEFAULT: cache_manager.cache,
    CacheRegion.DATA: cache_manager.data_cache,
}


class QueryCacheManager:
    """
    Class for manage query-cache getting and setting
    """

    @property
    def stats_logger(self) -> BaseStatsLogger:
        return current_app.config["STATS_LOGGER"]

    # pylint: disable=too-many-instance-attributes,too-many-arguments
    def __init__(
        self,
        df: DataFrame = DataFrame(),  # noqa: B008
        query: str = "",
        annotation_data: dict[str, Any] | None = None,
        applied_template_filters: list[str] | None = None,
        applied_filter_columns: list[Column] | None = None,
        rejected_filter_columns: list[Column] | None = None,
        status: str | None = None,
        error_message: str | None = None,
        is_loaded: bool = False,
        stacktrace: str | None = None,
        is_cached: bool | None = None,
        cache_dttm: str | None = None,
        cache_value: dict[str, Any] | None = None,
        sql_rowcount: int | None = None,
        queried_dttm: str | None = None,
        semantic_cache_status: str | None = None,
    ) -> None:
        self.df = df
        self.query = query
        self.annotation_data = {} if annotation_data is None else annotation_data
        self.applied_template_filters = applied_template_filters or []
        self.applied_filter_columns = applied_filter_columns or []
        self.rejected_filter_columns = rejected_filter_columns or []
        self.status = status
        self.error_message = error_message

        self.is_loaded = is_loaded
        self.stacktrace = stacktrace
        self.is_cached = is_cached
        self.cache_dttm = cache_dttm
        self.cache_value = cache_value
        self.sql_rowcount = sql_rowcount
        self.queried_dttm = queried_dttm
        self.semantic_cache_status: str | None = semantic_cache_status
        # TTL the stored value was written with, so a cache hit can report when
        # it expires even if the timeout resolved for this request differs.
        self.cache_timeout: int | None = None
        self.bq_memory_limited: bool = False
        self.bq_memory_limited_row_count: int = 0
        # Whether set_query_result actually persisted the value to the backend
        # (False when caching was skipped/failed — e.g. oversized value). Used to
        # gate the forced-refresh idempotency marker so a follow-up read never
        # serves a stale value under the belief the fresh one was cached.
        self.result_persisted: bool = False

    # pylint: disable=too-many-arguments
    def set_query_result(
        self,
        key: str,
        query_result: QueryResult,
        annotation_data: dict[str, Any] | None = None,
        force_query: bool | None = False,
        timeout: int | None = None,
        datasource_uid: str | None = None,
        region: CacheRegion = CacheRegion.DEFAULT,
    ) -> None:
        """
        Set dataframe of query-result to specific cache region
        """
        try:
            self.status = query_result.status
            self.query = query_result.query
            self.applied_template_filters = query_result.applied_template_filters
            self.applied_filter_columns = query_result.applied_filter_columns
            self.rejected_filter_columns = query_result.rejected_filter_columns
            self.error_message = query_result.error_message
            self.df = query_result.df
            self.sql_rowcount = query_result.sql_rowcount
            self.semantic_cache_status = query_result.semantic_cache_status
            self.annotation_data = {} if annotation_data is None else annotation_data
            self.queried_dttm = (
                datetime.now(tz=timezone.utc).replace(microsecond=0).isoformat()
            )
            self.cache_timeout = timeout

            if self.status != QueryStatus.FAILED:
                current_app.config["STATS_LOGGER"].incr("loaded_from_source")
                if not force_query:
                    current_app.config["STATS_LOGGER"].incr(
                        "loaded_from_source_without_force"
                    )
                self.is_loaded = True

            # Capture BigQuery memory-limit flag so it survives cache hits
            if has_request_context():
                self.bq_memory_limited = getattr(g, "bq_memory_limited", False)
                self.bq_memory_limited_row_count = getattr(
                    g, "bq_memory_limited_row_count", 0
                )
                g.bq_memory_limited = False
                g.bq_memory_limited_row_count = 0

            value = {
                "df": self.df,
                "query": self.query,
                "applied_template_filters": self.applied_template_filters,
                "applied_filter_columns": self.applied_filter_columns,
                "rejected_filter_columns": self.rejected_filter_columns,
                "annotation_data": self.annotation_data,
                "sql_rowcount": self.sql_rowcount,
                "semantic_cache_status": self.semantic_cache_status,
                "queried_dttm": self.queried_dttm,
                "dttm": self.queried_dttm,  # Backwards compatibility
                "cache_timeout": timeout,
                "bq_memory_limited": self.bq_memory_limited,
                "bq_memory_limited_row_count": self.bq_memory_limited_row_count,
            }
        except Exception as ex:  # pylint: disable=broad-except
            logger.exception(ex)
            if not self.error_message:
                self.error_message = str(ex)
            self.status = QueryStatus.FAILED
            self.stacktrace = get_stacktrace()
            return

        if self.is_loaded and key and self.status != QueryStatus.FAILED:
            try:
                self.result_persisted = self.set(
                    key=key,
                    value=value,
                    timeout=timeout,
                    datasource_uid=datasource_uid,
                    region=region,
                    timer_key="chart_data.cache.set",
                )
            except Exception as ex:  # pylint: disable=broad-except
                # A cache backend outage (e.g. Redis connection/timeout errors)
                # on write should not fail an otherwise-successful query result;
                # treat it the same as a skipped cache write. Mirrors the
                # read-side handling in get() above.
                logger.warning(
                    "Error writing to cache: %s", error_msg_from_exception(ex)
                )
                self.result_persisted = False

    @staticmethod
    def reads_backend(region: CacheRegion = CacheRegion.DEFAULT) -> bool:
        """
        Whether a lookup in the region can be served by a real cache backend.

        A region backed by ``NullCache`` (the default ``DATA_CACHE_CONFIG``)
        never stores anything, so lookups against it are cache bypasses rather
        than misses. Used for metrics classification only; :meth:`get` keeps
        its own early-return check so ``force_cached`` semantics are unchanged.
        """
        return bool(_cache[region]) and not isinstance(_cache[region].cache, NullCache)

    @classmethod
    def get(
        cls,
        key: str | None,
        region: CacheRegion = CacheRegion.DEFAULT,
        force_query: bool | None = False,
        force_cached: bool | None = False,
    ) -> QueryCacheManager:
        """
        Initialize QueryCacheManager by query-cache key
        """
        query_cache = cls()
        if not key or not _cache[region] or force_query:
            return query_cache

        try:
            cache_value = _cache[region].get(key)
        except Exception as ex:  # pylint: disable=broad-except
            # A cache backend outage (e.g. Redis connection/timeout errors)
            # should not surface as an error to the caller: treat it the
            # same as a cache miss and fall through to querying live data.
            # A metadata-DB backed cache repairs its own session before
            # raising, so nothing is needed here.
            logger.warning("Error reading cache: %s", error_msg_from_exception(ex))
            cache_value = None

        if cache_value:
            logger.debug("Cache key: %s", key)
            # Log cache hit for debugging
            logger.debug("CACHE GET - Key: %s, Region: %s", key, region)
            current_app.config["STATS_LOGGER"].incr("loading_from_cache")
            try:
                query_cache.df = cache_value["df"]
                query_cache.query = cache_value["query"]
                query_cache.annotation_data = cache_value.get("annotation_data", {})
                query_cache.applied_template_filters = cache_value.get(
                    "applied_template_filters", []
                )
                query_cache.applied_filter_columns = cache_value.get(
                    "applied_filter_columns", []
                )
                query_cache.rejected_filter_columns = cache_value.get(
                    "rejected_filter_columns", []
                )
                query_cache.status = QueryStatus.SUCCESS
                query_cache.is_loaded = True
                query_cache.is_cached = True
                query_cache.sql_rowcount = cache_value.get("sql_rowcount", None)
                # This request was served by the ordinary result cache. Do not
                # replay how the cached value was produced by an earlier request.
                query_cache.semantic_cache_status = SemanticCacheStatus.MISS.value
                query_cache.cache_dttm = cache_value["dttm"]
                query_cache.queried_dttm = cache_value.get(
                    "queried_dttm", cache_value.get("dttm")
                )
                query_cache.cache_value = cache_value
                # Absent for values written before the TTL was stored.
                query_cache.cache_timeout = cache_value.get("cache_timeout")
                query_cache.bq_memory_limited = cache_value.get(
                    "bq_memory_limited", False
                )
                query_cache.bq_memory_limited_row_count = cache_value.get(
                    "bq_memory_limited_row_count", 0
                )
                current_app.config["STATS_LOGGER"].incr("loaded_from_cache")
            except KeyError as ex:
                logger.exception(ex)
                logger.error(
                    "Error reading cache: %s",
                    error_msg_from_exception(ex),
                    exc_info=True,
                )
            logger.debug("Serving from cache")

        if force_cached and not query_cache.is_loaded:
            logger.warning(
                "force_cached (QueryContext): value not found for key %s", key
            )
            raise CacheLoadError("Error loading data from cache")
        return query_cache

    @staticmethod
    def set(
        key: str | None,
        value: dict[str, Any],
        timeout: int | None = None,
        datasource_uid: str | None = None,
        region: CacheRegion = CacheRegion.DEFAULT,
        timer_key: str | None = None,
    ) -> bool:
        """
        set value to specify cache region, proxy for `set_and_log_cache`

        :param timer_key: optional StatsD timer key for the backend write
        :returns: whether the value was actually persisted to the backend
        """
        if key:
            return set_and_log_cache(
                _cache[region],
                key,
                value,
                timeout,
                datasource_uid,
                timer_key=timer_key,
            )
        return False

    @staticmethod
    def delete(
        key: str | None,
        region: CacheRegion = CacheRegion.DEFAULT,
    ) -> None:
        if key:
            _cache[region].delete(key)

    @staticmethod
    def has(
        key: str | None,
        region: CacheRegion = CacheRegion.DEFAULT,
    ) -> bool:
        return bool(_cache[region].get(key)) if key else False
