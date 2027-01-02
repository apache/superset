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

import dataclasses
from typing import Any, cast, Optional, Union

from celery.exceptions import SoftTimeLimitExceeded

from superset.charts.data.form_data import scoped_query_context_form_data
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
from superset.extensions import (
    cache_manager,
    db,
    feature_flag_manager,
    security_manager,
)
from superset.models.slice import Slice
from superset.semantic_layers.access import (
    is_semantic_layers_enabled,
    SemanticLayersDisabledError,
)
from superset.time_range_limits.enforcement import (
    dashboard_time_extras,
    load_dashboard_by_id,
)
from superset.time_range_limits.policy import (
    FEATURE_FLAG,
    TimeRangeLimitError,
    TimeRangeLimitsUnavailableError,
)
from superset.utils import json
from superset.utils.core import error_msg_from_exception
from superset.utils.error_sanitization import sanitize_superset_errors
from superset.views.utils import get_dashboard_extra_filters_and_overrides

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
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """
        Retrieve dashboard filters and the dashboard's native overrides.

        Explicit ``extra_filters`` leave the chart's saved time settings unchanged.
        """
        if not self._dashboard_id:
            return [], {}

        if self._extra_filters:
            extra_filters = json.loads(self._extra_filters)
            if not isinstance(extra_filters, list):
                raise ChartInvalidError(
                    "extra_filters must be a JSON list of filter clauses"
                )
            return extra_filters, {}

        return get_dashboard_extra_filters_and_overrides(chart_id, self._dashboard_id)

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

    def _dashboard_time_extras(self, chart_id: int) -> dict[str, Any]:
        """The time parts the dashboard's native filters send for the chart, only
        while the time range limits are on."""
        if not self._dashboard_id or not feature_flag_manager.is_feature_enabled(
            FEATURE_FLAG
        ):
            return {}
        if (dashboard := load_dashboard_by_id(self._dashboard_id)) is None:
            return {}
        try:
            security_manager.raise_for_access(dashboard=dashboard)
        except SupersetSecurityException:
            return {}
        return dashboard_time_extras(dashboard, chart_id)

    def _warm_up_non_legacy_cache(self, chart: Slice) -> tuple[Any, Any]:
        """Warm up cache for non-legacy visualizations."""
        dashboard_filters, dashboard_overrides = self._get_dashboard_filters(chart.id)
        time_extras = (
            self._dashboard_time_extras(chart.id) if not self._extra_filters else {}
        )
        # Apply the dashboard's filter clauses and its Time Range, Time Grain and
        # Time Column defaults before the factory derives each query's bounds
        # and time column, as the dashboard sends them.
        query_context = chart.get_query_context(
            dashboard_overrides={**dashboard_overrides, **time_extras},
            dashboard_filters=dashboard_filters,
        )

        if not query_context:
            raise ChartInvalidError(
                "Chart's query context does not exist. Open the chart in "
                "Explore once (or re-save it) to generate it."
            )

        lock_key: str | None = None
        if self._only_if_stale:
            should_run, lock_key = self._acquire_warmup_lock(query_context)
            if not should_run:
                return None, QueryStatus.SUCCESS
        else:
            query_context.force = True
        query_context.limit_slice_id = chart.id
        if self._dashboard_id:
            query_context.limit_dashboard_id = self._dashboard_id
        try:
            command = ChartDataCommand(query_context)
            # The warm-up request carries no ``queries`` body, so Jinja macros that
            # read only the request's form data (``get_time_filter()``,
            # ``url_param()``) would render without the time range and URL params
            # of the queries built above. Expose the built queries the way the
            # async query path does, only while this chart runs.
            with scoped_query_context_form_data(
                query_context,
                query_context.datasource.id,
                query_context.datasource.type,
            ):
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
        chart = self._load_chart()
        try:
            self._check_chart_access(chart)
        except SemanticLayersDisabledError:
            if not skip_disabled:
                raise
            return {
                "chart_id": chart.id,
                "viz_error": SemanticLayersDisabledError.message,
                "viz_status": None,
            }

        errors: list[dict[str, Any]] = []
        try:
            error, status = self._warm_up_non_legacy_cache(chart)
        except SoftTimeLimitExceeded:
            raise
        except (TimeRangeLimitError, TimeRangeLimitsUnavailableError) as ex:
            (sanitized,) = sanitize_superset_errors([ex.error])
            error = sanitized.message
            status = None
            errors = [dataclasses.asdict(sanitized)]
        except Exception as ex:  # pylint: disable=broad-except
            error = error_msg_from_exception(ex)
            status = None

        result: dict[str, Any] = {
            "chart_id": chart.id,
            "viz_error": error,
            "viz_status": status,
        }
        if errors:
            result["errors"] = errors
        return result

    def validate(self) -> None:
        self._check_chart_access(self._load_chart())

    def _load_chart(self) -> Slice:
        """Return the chart passed to the command, or load it by ID."""
        if isinstance(self._chart_or_id, Slice):
            return self._chart_or_id
        chart = db.session.query(Slice).filter_by(id=self._chart_or_id).scalar()
        if not chart:
            raise WarmUpCacheChartNotFoundError()
        return chart

    def _check_chart_access(self, chart: Slice) -> None:
        """Check that the chart's datasource is enabled and the caller has access."""
        if (
            chart.datasource_type == "semantic_view"
            and not is_semantic_layers_enabled()
        ):
            raise SemanticLayersDisabledError()
        try:
            security_manager.raise_for_access(chart=chart)
        except SupersetSecurityException as ex:
            raise ChartAccessDeniedError() from ex
