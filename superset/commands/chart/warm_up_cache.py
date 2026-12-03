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

from collections.abc import Mapping
from typing import Any, cast, Optional, Union

from celery.exceptions import SoftTimeLimitExceeded

from superset.commands.base import BaseCommand
from superset.commands.chart.data.get_data_command import ChartDataCommand
from superset.commands.chart.exceptions import (
    ChartAccessDeniedError,
    ChartInvalidError,
    WarmUpCacheChartNotFoundError,
)
from superset.common.db_query_status import QueryStatus
from superset.constants import CACHE_DISABLED_TIMEOUT
from superset.exceptions import SupersetSecurityException
from superset.extensions import cache_manager, db, security_manager
from superset.models.slice import Slice
from superset.semantic_layers.access import (
    is_semantic_layers_enabled,
    SemanticLayersDisabledError,
)
from superset.utils import json
from superset.utils.core import error_msg_from_exception, QueryObjectFilterClause
from superset.views.utils import get_dashboard_extra_filters_and_time_range

# Seconds a per-result warm-up lock is held if the worker dies before releasing it.
WARMUP_LOCK_TTL = 900


class ChartWarmUpCacheCommand(BaseCommand):
    def __init__(
        self,
        chart_or_id: Union[int, Slice],
        dashboard_id: Optional[int],
        extra_filters: Optional[str],
        only_if_stale: bool = False,
    ):
        self._chart_or_id = chart_or_id
        self._dashboard_id = dashboard_id
        self._extra_filters = extra_filters
        # When set, charts whose query results are all cached are left untouched
        # and missing results are computed without bypassing the cache.
        self._only_if_stale = only_if_stale

    def _get_dashboard_filters(
        self, chart_id: int
    ) -> tuple[list[dict[str, Any]], Optional[str]]:
        """
        Retrieve dashboard filters and the dashboard's native Time Range default.

        Explicit ``extra_filters`` leave the chart's saved time range unchanged.
        """
        if not self._dashboard_id:
            return [], None

        if self._extra_filters:
            return json.loads(self._extra_filters), None

        return get_dashboard_extra_filters_and_time_range(chart_id, self._dashboard_id)

    @staticmethod
    def _missing_cache_keys(query_context: Any) -> list[str]:
        """Return cache keys of the context's queries lacking an unexpired entry."""
        if query_context.get_cache_timeout() == CACHE_DISABLED_TIMEOUT:
            # Results are never stored, so there is nothing to warm.
            return []
        missing: list[str] = []
        for query in query_context.queries:
            # Validation normalizes filters, matching the key used when querying.
            query.validate()
            cache_key = query_context.query_cache_key(query)
            if not cache_key or cache_manager.data_cache.get(cache_key) is None:
                missing.append(cache_key or "")
        return missing

    def _acquire_warmup_lock(self, query_context: Any) -> tuple[bool, str | None]:
        """
        Decide whether this worker should compute the chart's missing results.

        Returns ``(should_run, lock_key)``. ``should_run`` is False when everything is
        cached or another worker holds the lock; otherwise the returned lock key must
        be released after the computation.
        """
        missing = self._missing_cache_keys(query_context)
        if not missing:
            return False, None
        # Only one worker warms a given result at a time.
        lock_key = f"cache-warmup-lock:{missing[0]}"
        if not cache_manager.cache.add(lock_key, 1, timeout=WARMUP_LOCK_TTL):
            return False, None
        if not self._missing_cache_keys(query_context):
            # Another worker stored the result while this one waited.
            cache_manager.cache.delete(lock_key)
            return False, None
        return True, lock_key

    def _warm_up_non_legacy_cache(self, chart: Slice) -> tuple[Any, Any]:
        """Warm up cache for non-legacy visualizations."""
        dashboard_filters, time_range_override = self._get_dashboard_filters(chart.id)
        # Apply the Time Range default before the factory derives each query's bounds.
        query_context = chart.get_query_context(time_range_override=time_range_override)

        if not query_context:
            raise ChartInvalidError(
                "Chart's query context does not exist. Open the chart in "
                "Explore once (or re-save it) to generate it."
            )

        # Apply dashboard filters if dashboard_id is provided
        if dashboard_filters:
            # These filters enter after QueryObjectFactory has stripped private
            # discovery flags from the saved chart query.
            if any(
                isinstance(predicate, Mapping) and "is_literal" in predicate
                for predicate in dashboard_filters
            ):
                dashboard_filters = [
                    {
                        key: value
                        for key, value in predicate.items()
                        if key != "is_literal"
                    }
                    if isinstance(predicate, Mapping) and "is_literal" in predicate
                    else predicate
                    for predicate in dashboard_filters
                ]
            # The dashboard marks its filter clauses as ``isExtra``, which is
            # part of the cache key.
            dashboard_filters = [
                {**predicate, "isExtra": True}
                if isinstance(predicate, Mapping)
                else predicate
                for predicate in dashboard_filters
            ]
            for query in query_context.queries:
                query.filter = (
                    cast(list[QueryObjectFilterClause], dashboard_filters)
                    + query.filter
                )

        lock_key: str | None = None
        if self._only_if_stale:
            should_run, lock_key = self._acquire_warmup_lock(query_context)
            if not should_run:
                return None, QueryStatus.SUCCESS
        else:
            query_context.force = True
        try:
            command = ChartDataCommand(query_context)
            command.validate()
            payload = command.run()
        finally:
            if lock_key:
                cache_manager.cache.delete(lock_key)

        # Report the first error.
        for query_result in cast(list[dict[str, Any]], payload["queries"]):
            error = query_result.get("error")
            status = query_result.get("status")
            if error is not None:
                return error, status

        return None, QueryStatus.SUCCESS

    def run(self, *, skip_disabled: bool = False) -> dict[str, Any]:
        """Warm one chart, optionally returning a disabled result for batch callers."""
        try:
            self.validate()
        except SemanticLayersDisabledError:
            if not skip_disabled:
                raise
            disabled_chart: Slice = cast(Slice, self._chart_or_id)
            return {
                "chart_id": disabled_chart.id,
                "viz_error": SemanticLayersDisabledError.message,
                "viz_status": None,
            }
        chart: Slice = cast(Slice, self._chart_or_id)

        try:
            error, status = self._warm_up_non_legacy_cache(chart)
        except SoftTimeLimitExceeded:
            raise
        except Exception as ex:  # pylint: disable=broad-except
            error = error_msg_from_exception(ex)
            status = None

        return {"chart_id": chart.id, "viz_error": error, "viz_status": status}

    def validate(self) -> None:
        if isinstance(self._chart_or_id, Slice):
            chart = self._chart_or_id
        else:
            chart = db.session.query(Slice).filter_by(id=self._chart_or_id).scalar()
            if not chart:
                raise WarmUpCacheChartNotFoundError()
            self._chart_or_id = chart
        if (
            chart.datasource_type == "semantic_view"
            and not is_semantic_layers_enabled()
        ):
            raise SemanticLayersDisabledError()
        try:
            security_manager.raise_for_access(chart=chart)
        except SupersetSecurityException as ex:
            raise ChartAccessDeniedError() from ex
