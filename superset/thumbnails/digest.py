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
from collections import defaultdict
from collections.abc import Iterable, Iterator
from typing import Any, TYPE_CHECKING

from flask import current_app as app, has_request_context, request

from superset import is_feature_enabled, security_manager
from superset.semantic_layers.access import SemanticLayersDisabledError
from superset.tasks.exceptions import ExecutorNotFoundError
from superset.tasks.types import ExecutorType
from superset.tasks.utils import get_current_user, get_executor
from superset.utils import json
from superset.utils.core import (
    ANNOTATION_SOURCE_TYPES_WITH_CHART_REFERENCE,
    override_user,
)
from superset.utils.hashing import hash_from_str
from superset.utils.temporal_semantics import FEATURE_FLAG

if TYPE_CHECKING:
    from flask_appbuilder.security.sqla.models import User

    from superset.connectors.sqla.models import BaseDatasource, SqlaTable
    from superset.models.dashboard import Dashboard
    from superset.models.slice import Slice

logger = logging.getLogger(__name__)

_EXECUTOR_USER_CACHE_KEY = "superset.thumbnail_executor_users"


def _adjust_string_for_executor(
    unique_string: str,
    executor_type: ExecutorType,
    executor: str,
) -> str:
    """
    Add the executor to the unique string if the thumbnail is
    user-specific.
    """
    if executor_type == ExecutorType.CURRENT_USER:
        # add the user id to the string to make it unique
        unique_string = f"{unique_string}\n{executor}"

    return unique_string


def _find_executor_user(executor: str) -> User | None:
    """
    Look up the executor's user, once per request.

    List endpoints compute a digest for every row, and every row usually has
    the same executor, so the lookup result is kept on the request's WSGI
    environ (not ``g``, which can outlive a request when an outer app context
    is pushed) for the rest of the request. Outside a request the lookup is
    not cached.
    """
    if not has_request_context():
        return security_manager.find_user(executor)

    cache: dict[str, User | None] = request.environ.setdefault(
        _EXECUTOR_USER_CACHE_KEY, {}
    )
    if executor not in cache:
        cache[executor] = security_manager.find_user(executor)
    return cache[executor]


def prefetch_chart_digest_rls(charts: Iterable[Slice]) -> None:
    """
    Fetch the RLS filters behind several charts' digests in one statement.

    A chart's digest reads the RLS filters of its dataset, so a list endpoint
    that computes a digest per row would otherwise fetch them one dataset at a
    time. This resolves each chart's executor exactly as ``get_chart_digest``
    does and fills the request-scoped cache ``get_rls_filters()`` reads, one
    statement per executor, so the digests come out the same.
    """
    if app.config["THUMBNAIL_CHART_DIGEST_FUNC"]:
        return

    table_ids_by_executor: dict[str, set[int]] = defaultdict(set)
    for chart in charts:
        if not (chosen := _get_thumbnail_executor(chart)):
            continue
        table = chart.table
        if table and getattr(table, "is_rls_supported", False):
            table_ids_by_executor[chosen[1]].add(table.id)

    for executor, table_ids in table_ids_by_executor.items():
        # A single dataset is fetched by the digest itself
        if len(table_ids) < 2:
            continue
        # Same user resolution as _adjust_string_with_rls
        user = (
            security_manager.get_current_guest_user_if_guest()
            or _find_executor_user(executor)
        )
        if user:
            with override_user(user):
                security_manager.prefetch_rls_filters(sorted(table_ids))


def _adjust_string_with_rls(
    unique_string: str,
    datasources: list[SqlaTable | None] | set[BaseDatasource],
    executor: str,
) -> str:
    """
    Add the RLS filters to the unique string based on current executor.
    """

    # Prefer the ambient guest user (the actual requesting principal) over a
    # DB-user lookup by username: for guest requests `executor` is the
    # token-supplied username, which can collide with a real DB username. If
    # find_user() were tried first, a collision would compute RLS under the
    # unrelated DB user's identity, and the token's own per-token rls claims
    # (surfaced via get_guest_rls_filters(), which reads the ambient guest
    # user installed by override_user() below) would never enter the digest --
    # letting two guest tokens with the same username but different rls
    # collide on one cache entry.
    user = security_manager.get_current_guest_user_if_guest() or _find_executor_user(
        executor
    )

    if user:
        stringified_rls = ""
        with override_user(user):
            # Prefetch RLS filters for all datasources in a single batch query
            table_ids = [
                datasource.id
                for datasource in datasources
                if datasource and getattr(datasource, "is_rls_supported", False)
            ]
            if table_ids:
                security_manager.prefetch_rls_filters(table_ids)

            for datasource in sorted(datasources, key=lambda d: d.id if d else -1):
                if datasource and getattr(datasource, "is_rls_supported", False):
                    rls_filters = datasource.get_sqla_row_level_filters()

                    if len(rls_filters) > 0:
                        stringified_rls += (
                            f"{str(datasource.id)}\t"
                            + "\t".join([str(f) for f in rls_filters])
                            + "\n"
                        )

        if stringified_rls:
            unique_string = f"{unique_string}\n{stringified_rls}"

    return unique_string


def _get_thumbnail_executor(
    model: Dashboard | Slice,
) -> tuple[ExecutorType, str] | None:
    """
    Resolve the thumbnail executor, keying an embedded guest on itself when
    ``CURRENT_USER`` cannot resolve from its username (guest tokens may carry
    an empty one), so the guest's row level rules still enter the digest.
    """
    executors = app.config["THUMBNAIL_EXECUTORS"]
    try:
        return get_executor(
            executors=executors,
            model=model,
            current_user=get_current_user(),
        )
    except ExecutorNotFoundError:
        if ExecutorType.CURRENT_USER in executors and (
            guest := security_manager.get_current_guest_user_if_guest()
        ):
            return ExecutorType.CURRENT_USER, guest.username
        return None


def _annotation_datasources(charts: Iterable[Slice]) -> Iterator[Any]:
    """The datasources of the charts that annotate ``charts``."""
    # Imported lazily: query_context_processor pulls in the whole query stack.
    from superset.common.query_context_processor import QueryContextProcessor

    chart_ids = set()
    for chart in charts:
        try:
            layers = json.loads(chart.params or "{}").get("annotation_layers") or []
            chart_ids |= {
                layer.get("value")
                for layer in layers
                if layer.get("sourceType")
                in ANNOTATION_SOURCE_TYPES_WITH_CHART_REFERENCE
            }
        except (AttributeError, TypeError, ValueError):
            logger.debug("Unreadable annotation layers in chart %s", chart.id)
    for chart_id in chart_ids:
        # Every user must get the same digest, whether or not they can access the
        # annotating chart.
        try:
            datasource = QueryContextProcessor._annotation_source_datasource(
                chart_id, skip_base_filter=True
            )
        except SemanticLayersDisabledError:
            # Queries refuse this source. A list of charts must still load.
            continue
        yield datasource


def _temporal_suffix(datasources: Iterable[Any], charts: Iterable[Slice]) -> str:
    """
    Digest fragment for the time zones of the datasets, or an empty string.

    The deployment default and the feature flag live in config, so changing them
    does not otherwise change the digest of a cached screenshot. With the flag off
    the annotating charts, which take queries to find, are left out.
    """
    # Imported lazily: query_context_processor pulls in the whole query stack.
    from superset.common.query_context_processor import temporal_cache_parts

    annotating = (
        _annotation_datasources(charts) if is_feature_enabled(FEATURE_FLAG) else ()
    )
    found = {d for d in (*datasources, *annotating) if d}
    parts = []
    for datasource in sorted(found, key=lambda d: str(getattr(d, "id", ""))):
        if (zone_parts := temporal_cache_parts(datasource)) is not None:
            parts.append(f"{getattr(datasource, 'id', None)}\t{zone_parts}")
    return "\n".join(parts)


def get_dashboard_digest(dashboard: Dashboard) -> str | None:
    if not (chosen := _get_thumbnail_executor(dashboard)):
        return None
    executor_type, executor = chosen

    if func := app.config["THUMBNAIL_DASHBOARD_DIGEST_FUNC"]:
        return func(dashboard, executor_type, executor)

    unique_string = (
        f"{dashboard.id}\n{sorted(dashboard.charts)}\n{dashboard.position_json}\n"
        f"{dashboard.css}\n{dashboard.json_metadata}"
    )

    unique_string = _adjust_string_for_executor(unique_string, executor_type, executor)
    unique_string = _adjust_string_with_rls(
        unique_string, dashboard.datasources, executor
    )
    if temporal := _temporal_suffix(dashboard.datasources, dashboard.slices):
        unique_string = f"{unique_string}\n{temporal}"

    return hash_from_str(unique_string)


def get_chart_digest(chart: Slice) -> str | None:
    if not (chosen := _get_thumbnail_executor(chart)):
        return None
    executor_type, executor = chosen

    if func := app.config["THUMBNAIL_CHART_DIGEST_FUNC"]:
        return func(chart, executor_type, executor)

    unique_string = f"{chart.params or ''}.{executor}"
    unique_string = _adjust_string_for_executor(unique_string, executor_type, executor)
    unique_string = _adjust_string_with_rls(unique_string, [chart.table], executor)
    if temporal := _temporal_suffix([chart.table], [chart]):
        unique_string = f"{unique_string}\n{temporal}"

    return hash_from_str(unique_string)
