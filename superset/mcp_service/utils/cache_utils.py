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
Cache utilities for MCP tools.

This module provides utilities for working with Superset's cache layers
and implementing cache control in MCP tools.
"""

import logging
from datetime import datetime, timezone
from typing import Any, Dict

from superset.mcp_service.common.cache_schemas import CacheStatus

logger = logging.getLogger(__name__)


def _as_utc(value: Any) -> datetime | None:
    """Parse a cache timestamp; Superset writes naive timestamps in UTC."""
    if type(value) is str:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    elif type(value) is datetime:
        parsed = value
    else:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)


def get_cache_status_from_result(
    result: Dict[str, Any], force_refresh: bool = False
) -> CacheStatus:
    """
    Extract cache status information from a Superset query result.

    Args:
        result: Query result dictionary from Superset, or one query payload
        force_refresh: Whether cache was force refreshed

    Returns:
        CacheStatus object with cache usage information for the first query
    """
    # Handle different result structures
    if "queries" in result and len(result["queries"]) > 0:
        query_result = result["queries"][0]
    else:
        query_result = result

    cache_hit = bool(query_result.get("is_cached", False))

    # Prefer the canonical producer/schema key. A bounded legacy alias remains
    # readable only when the canonical field is absent; it must never override
    # an explicit canonical null. Older cache entries stored naive UTC times.
    cache_age_seconds = None
    cached_at: datetime | None = None
    try:
        cached_at = _as_utc(
            query_result["cached_dttm"]
            if "cached_dttm" in query_result
            else query_result.get("cache_dttm")
        )
        if cached_at is not None:
            cache_age_seconds = max(
                0,
                int((datetime.now(timezone.utc) - cached_at).total_seconds()),
            )
    except (OverflowError, TypeError, ValueError) as e:
        logger.debug("Could not parse cache age: %s", e)
    queried_at = _as_utc(query_result.get("queried_dttm")) or cached_at
    cache_key = query_result.get("cache_key")

    return CacheStatus(
        cache_hit=cache_hit,
        cache_type="query" if cache_hit else "none",
        cache_age_seconds=cache_age_seconds,
        # A shortened debug label can match more than one query.
        cache_key=cache_key if isinstance(cache_key, str) and cache_key else None,
        queried_at=queried_at,
        refreshed=force_refresh,
    )


def get_query_cache_statuses(
    result: Dict[str, Any], force_refresh: bool = False
) -> list[CacheStatus]:
    """Cache status of every query in a multi-query command result."""
    queries = result.get("queries") if isinstance(result, dict) else None
    if not isinstance(queries, list):
        return []
    return [
        get_cache_status_from_result(query, force_refresh=force_refresh)
        for query in queries
        if isinstance(query, dict)
    ]


def apply_cache_control_to_query_context(
    query_context: Dict[str, Any],
    use_cache: bool = True,
    force_refresh: bool = False,
    cache_timeout: int | None = None,
) -> Dict[str, Any]:
    """
    Apply cache control parameters to a query context.

    Args:
        query_context: Query context dictionary
        use_cache: Whether to use cache
        force_refresh: Whether to force refresh
        cache_timeout: Cache timeout override

    Returns:
        Modified query context with cache control applied
    """
    if not use_cache or force_refresh:
        query_context["force"] = True

    if cache_timeout is not None:
        # Apply to all queries in the context
        for query in query_context.get("queries", []):
            query["cache_timeout"] = cache_timeout

    return query_context


def should_use_metadata_cache(
    use_cache: bool = True,
    refresh_metadata: bool = False,
) -> bool:
    """
    Determine whether to use metadata cache based on cache control parameters.

    Args:
        use_cache: Whether to use cache
        refresh_metadata: Whether to refresh metadata

    Returns:
        True if metadata cache should be used
    """
    return use_cache and not refresh_metadata


def get_cache_key_info(cache_key: str | None) -> str | None:
    """
    Get truncated cache key for debugging purposes.

    Args:
        cache_key: Full cache key

    Returns:
        Truncated cache key or None
    """
    if not cache_key:
        return None

    # Truncate long cache keys for readability
    if len(cache_key) > 50:
        return cache_key[:47] + "..."

    return cache_key
