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
import re
from contextlib import suppress
from datetime import datetime
from typing import Any

from flask import g
from marshmallow import ValidationError

from superset import security_manager
from superset.commands.chart.exceptions import (
    ChartForbiddenError,
    ChartQueryContextDatasourceMismatchValidationError,
    SecondaryDatasourceInvalidValidationError,
)
from superset.commands.exceptions import DatasourceTypeInvalidError
from superset.semantic_layers.access import (
    is_semantic_layers_enabled,
    SemanticLayersDisabledError,
)
from superset.utils import json
from superset.utils.core import DatasourceType


def validate_chart_datasource_type(datasource_type: str) -> None:
    """Accept persistent chart sources with names and type-aware access policies.

    A raw SQL Lab ``query`` is a registered datasource type but not a
    persistent chart source, so it's excluded here; accepting all
    DatasourceDAO registrations would include it. A ``saved_query`` is
    explicitly persisted and named by the user, so it's accepted alongside
    ``table``/``semantic_view``.
    """
    if (
        datasource_type == DatasourceType.SEMANTIC_VIEW
        and not is_semantic_layers_enabled()
    ):
        raise ValidationError(SemanticLayersDisabledError.message)
    if datasource_type not in (
        DatasourceType.TABLE,
        DatasourceType.SEMANTIC_VIEW,
        DatasourceType.SAVEDQUERY,
    ):
        raise DatasourceTypeInvalidError()


SECONDARY_DATASOURCE_PATTERN = re.compile(r"^(\d+)__([a-z]+(?:_[a-z]+)*)$")


def resolve_secondary_datasource(
    params: dict[str, Any] | None, viz_type: str | None
) -> tuple[int, str] | None:
    """
    Return the trusted secondary datasource ``(id, type)`` a chart declares.

    Only Mixed Timeseries charts with the secondary switch enabled declare one.
    The value is parsed from ``params.datasource_b``, which is client-authored,
    so callers must check access to the result before persisting it. Returns
    ``None`` when the switch is off or the chart is not a multi-dataset chart.

    :raises SecondaryDatasourceInvalidValidationError: the switch is on but
        ``datasource_b`` is not a ``"<id>__<type>"`` string.
    """
    if viz_type != "mixed_timeseries" or not params:
        return None
    if params.get("use_secondary_dataset") is not True:
        return None
    raw = params.get("datasource_b")
    match = SECONDARY_DATASOURCE_PATTERN.match(raw) if isinstance(raw, str) else None
    if match is None:
        raise SecondaryDatasourceInvalidValidationError()
    return int(match.group(1)), match.group(2)


def resolve_trusted_secondary_for_save(
    params: dict[str, Any] | None, viz_type: str | None
) -> tuple[int, str] | None:
    """
    Resolve and authorize the secondary datasource a chart is about to be saved with.

    Returns the ``(id, type)`` to persist in the trusted secondary columns, or
    ``None`` to clear them. The secondary is only persisted after the saver can
    read it with the same check used for the primary datasource, so a chart can
    never declare a dataset its saver could not query.

    :raises SecondaryDatasourceInvalidValidationError: malformed ``datasource_b``.
    :raises SupersetSecurityException: the saver cannot read the secondary.
    """
    declared = resolve_secondary_datasource(params, viz_type)
    if declared is None:
        return None
    # Local import avoids a circular dependency with the commands package.
    from superset.commands.utils import get_datasource_by_id

    validate_chart_datasource_type(declared[1])
    datasource = get_datasource_by_id(declared[0], declared[1])
    raise_for_saved_query_ownership(datasource)
    raise_for_chart_datasource_access(datasource)
    return declared


def raise_for_saved_query_ownership(datasource: Any) -> None:
    """
    Refuse a saved query the caller could not read through the saved-query API.

    ``raise_for_access`` accepts a schema grant without looking at the creator,
    so without this check a user could bind a chart to another user's private
    saved query. Mirrors ``SavedQueryFilter``: only the creator, or a user with
    ``all_query_access``, may reference a saved query.
    """
    if getattr(datasource, "type", None) != DatasourceType.SAVEDQUERY:
        return
    if security_manager.can_access_all_queries():
        return
    if getattr(datasource, "created_by", None) != g.user:
        raise ChartForbiddenError()


def raise_for_chart_datasource_access(datasource: Any) -> None:
    """
    Authorize binding a chart to ``datasource``.

    A saved query is authored through an API that does not validate its
    database, so editorship of one (being its creator) must not stand in for a
    database, catalog, or schema grant: require the real grant.
    """
    if getattr(datasource, "type", None) == DatasourceType.SAVEDQUERY:
        security_manager.raise_for_access(datasource=datasource, allow_editorship=False)
        return
    security_manager.raise_for_access(datasource=datasource)


def validate_query_context_datasource(
    raw_query_context: Any,
    expected_datasource_id: Any,
    expected_datasource_type: Any,
    exceptions: list[ValidationError],
) -> None:
    """
    Ensure a submitted query context targets the expected datasource.

    Shared by the chart create and update commands so both apply the same
    binding. The query context is only checked when it carries a parseable
    ``datasource`` object; a payload that references a different datasource than
    the expected one is rejected. A payload without a datasource falls back to
    the chart's datasource at execution time and needs no check.
    """
    if not raw_query_context:
        return

    try:
        query_context = json.loads(raw_query_context)
    except (TypeError, ValueError):
        # A query context that isn't a parseable JSON string (e.g. an
        # already-parsed dict, or an unparseable string) is left for downstream
        # handling rather than guessed at.
        return

    datasource = (
        query_context.get("datasource") if isinstance(query_context, dict) else None
    )
    if not isinstance(datasource, dict):
        return

    try:
        ids_match = int(datasource["id"]) == int(expected_datasource_id)
    except (KeyError, TypeError, ValueError):
        ids_match = False

    # A datasource object must carry a type that matches the expected one.
    # Treating a missing type as valid would let an id-only payload through,
    # and query-context loading reads datasource["type"] directly, so that
    # payload raises KeyError when the saved context is later replayed.
    types_match = str(datasource.get("type")) == str(expected_datasource_type)

    if not ids_match or not types_match:
        exceptions.append(ChartQueryContextDatasourceMismatchValidationError())


def touch_dashboards(dashboards: list[Any] | None) -> None:
    """
    Touch the audit metadata (changed_on and changed_by) for the given dashboards.

    When a chart's links to dashboards change during chart creation or update
    (dashboards added to or removed from the chart), this ensures the dashboards'
    last modified timestamps reflect the change (issue #44305).

    In no-user contexts (such as Celery tasks, CLI commands, or programmatic
    updates), the pre-existing changed_by / changed_by_fk attribution is explicitly
    preserved so that SQLAlchemy's column onupdate generator (onupdate=get_user_id)
    does not overwrite it with None.

    :param dashboards: list of Dashboard models to touch.
    """
    if not dashboards:
        return
    now = datetime.now()
    user = getattr(g, "user", None)
    for dashboard in dashboards:
        prior_changed_by_fk = getattr(dashboard, "changed_by_fk", None)
        prior_changed_by = getattr(dashboard, "changed_by", None)
        dashboard.changed_on = now
        if user is not None:
            dashboard.changed_by = user
        else:
            if prior_changed_by_fk is not None:
                dashboard.changed_by_fk = prior_changed_by_fk
                with suppress(Exception):
                    from sqlalchemy.orm.attributes import flag_modified

                    flag_modified(dashboard, "changed_by_fk")
            elif prior_changed_by is not None:
                dashboard.changed_by = prior_changed_by
