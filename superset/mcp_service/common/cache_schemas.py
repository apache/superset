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
Cache control schemas for MCP tools.

These schemas provide cache control parameters that leverage Superset's
existing cache infrastructure including query result cache, metadata cache,
form data cache, and dashboard cache.
"""

from datetime import datetime
from typing import Annotated, Any

from pydantic import BaseModel, Field, model_validator


class CacheControlMixin(BaseModel):
    """
    Mixin for cache control parameters that can be added to any request schema.

    Leverages Superset's existing cache layers:
    - Query Result Cache: Caches actual query results from customer databases
    - Metadata Cache: Caches table schemas, column info, etc.
    - Form Data Cache: Caches chart configurations for explore URLs
    - Dashboard Cache: Caches rendered dashboard components
    """

    use_cache: bool = Field(default=True, description="Use cache if available")

    force_refresh: bool = Field(
        default=False, description="Invalidate cache and fetch fresh data"
    )


class QueryCacheControl(CacheControlMixin):
    """
    Cache control specifically for data queries.

    Used by tools that execute SQL queries against customer databases
    like get_chart_data, chart previews, and chart creation.
    """

    cache_timeout: int | None = Field(
        default=None, description="Cache timeout override in seconds (0 to disable)"
    )


class MetadataCacheControl(CacheControlMixin):
    """
    Cache control for metadata operations.

    Used by tools that fetch database metadata like table schemas,
    column information, metrics, and dataset listings.
    """

    refresh_metadata: bool = Field(
        default=False, description="Refresh metadata cache for schema changes"
    )


class FormDataCacheControl(CacheControlMixin):
    """
    Cache control for form data and chart configurations.

    Used by tools that work with chart configurations and explore URLs
    like generate_explore_link and chart preview updates.
    """

    cache_form_data: bool = Field(
        default=True, description="Cache form data for future use"
    )


class CreatedByMeMixin(BaseModel):
    """Mixin that adds a created_by_me filter flag to list request schemas.

    Provides a clean caller-facing alternative to exposing foreign key IDs.
    The server translates the flag into the appropriate FK filter and injects
    the current user's ID automatically.
    """

    created_by_me: Annotated[
        bool,
        Field(
            default=False,
            description=(
                "When true, return only items created by the current user. "
                "Can be combined with 'filters' but not with 'search'."
            ),
        ),
    ]

    @model_validator(mode="after")
    def _validate_created_by_me_with_search(self) -> Any:
        if getattr(self, "search", None) and self.created_by_me:
            raise ValueError(
                "'created_by_me' cannot be combined with 'search'. "
                "Use 'created_by_me' alone or with 'filters'."
            )
        return self


class EditedByMeMixin(BaseModel):
    """Mixin that adds an edited_by_me filter flag to list request schemas.

    Provides a clean caller-facing alternative to exposing M2M editor IDs.
    The server translates the flag into the appropriate editor filter and injects
    the current user's ID automatically.

    When combined with created_by_me, returns items where the current user is
    either the creator OR an editor (union, not intersection).
    """

    edited_by_me: Annotated[
        bool,
        Field(
            default=False,
            description=(
                "When true, return only items where the current user is listed as "
                "an editor. Can be combined with 'filters' but not with 'search'. "
                "Can be combined with 'created_by_me' to return items where the "
                "current user is either the creator or an editor."
            ),
        ),
    ]

    @model_validator(mode="after")
    def _validate_edited_by_me(self) -> Any:
        if getattr(self, "search", None) and self.edited_by_me:
            raise ValueError(
                "'edited_by_me' cannot be combined with 'search'. "
                "Use 'edited_by_me' alone or with 'filters'."
            )
        return self


class CacheStatus(BaseModel):
    """
    Information about cache usage in tool responses.

    Provides transparency about whether data was served from cache
    or freshly fetched, helping users understand data freshness.
    """

    cache_hit: bool = Field(
        description="Whether the data was served from cache (True) or "
        "freshly fetched (False)"
    )

    cache_type: str | None = Field(
        default=None,
        description=(
            "Type of cache used: 'query', 'metadata', 'form_data', 'dashboard', "
            "or 'none' if no cache was used"
        ),
    )

    cache_age_seconds: int | None = Field(
        default=None,
        description=(
            "Seconds since the cached rows were fetched, if served from cache; "
            "null when unknown"
        ),
    )

    cache_key: str | None = Field(
        default=None,
        description=(
            "Query cache key. It binds the query, the datasource version and "
            "the caller's security context (row level security, user-scoped "
            "templates): compare two results only when their keys match."
        ),
    )
    queried_at: datetime | None = Field(
        default=None,
        description=(
            "When these rows were fetched from the database (UTC). This is "
            "query freshness, not how current the source data is."
        ),
    )

    refreshed: bool = Field(
        default=False, description="Whether cache was refreshed as part of this request"
    )
