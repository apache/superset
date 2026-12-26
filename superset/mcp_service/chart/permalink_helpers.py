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

"""Shared helpers for reading Explore permalinks in MCP chart tools."""

import logging
from typing import Any

from marshmallow import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from superset.commands.chart.exceptions import ChartNotFoundError
from superset.commands.exceptions import CommandException, ForbiddenError
from superset.exceptions import (
    SupersetParseError,
    SupersetSecurityException,
    SupersetTemplateException,
)
from superset.explore.permalink.types import ExplorePermalinkValue
from superset.mcp_service.chart.schemas import ChartError
from superset.semantic_layers.access import SemanticLayersDisabledError

logger = logging.getLogger(__name__)


def get_explore_permalink(
    permalink_key: str,
) -> ExplorePermalinkValue | ChartError:
    """Read an Explore permalink, enforcing the same access checks as Explore.

    ``GetExplorePermalinkCommand`` checks access to the permalink's datasource
    and, when it references a saved chart, to that chart.
    """
    from superset.commands.explore.permalink.get import GetExplorePermalinkCommand

    try:
        value = GetExplorePermalinkCommand(permalink_key).run()
    except SemanticLayersDisabledError:
        return ChartError(
            error=SemanticLayersDisabledError.message,
            error_type="SemanticLayersDisabledError",
        )
    except ChartNotFoundError:
        return ChartError(
            error="The chart referenced by this permalink was not found.",
            error_type="NotFound",
        )
    except (ForbiddenError, SupersetSecurityException):
        # Tables raise ForbiddenError subclasses; SQL Lab queries go through
        # security_manager.raise_for_access, which raises
        # SupersetSecurityException.
        return ChartError(
            error="You do not have access to the chart or dataset in this permalink.",
            error_type="PermalinkAccessDenied",
        )
    except (SupersetTemplateException, SupersetParseError) as ex:
        # The access check renders a SQL Lab query's Jinja and parses the
        # result to find its tables; if either fails, access cannot be checked
        # at all. The message stays generic: parser errors quote the SQL.
        logger.warning("Failed to render or parse explore permalink query: %s", ex)
        return ChartError(
            error=(
                "The SQL of the SQL Lab query behind this permalink could not be "
                "rendered or parsed, so access to it could not be checked."
            ),
            error_type="InvalidPermalink",
        )
    except (CommandException, SQLAlchemyError, ValidationError, ValueError) as ex:
        # ValidationError: the permalink's datasource no longer exists or has an
        # invalid type (raised by the access check).
        logger.warning("Failed to read explore permalink: %s", ex)
        return ChartError(
            error="The explore permalink could not be read. Check the key.",
            error_type="InvalidPermalink",
        )
    if not value:
        return ChartError(
            error="No explore permalink found for permalink_key.",
            error_type="NotFound",
        )
    return value


def permalink_chart_id(permalink: ExplorePermalinkValue) -> int | None:
    """Return the saved chart a permalink was created from, if any.

    ``chartId`` is copied from the client-supplied ``formData.slice_id``, so
    it is not guaranteed to be an int.
    """
    try:
        return int(permalink.get("chartId") or 0) or None
    except (TypeError, ValueError):
        return None


def permalink_form_data(permalink: ExplorePermalinkValue) -> dict[str, Any]:
    """Copy the captured form data so query overrides leave the permalink intact."""
    state = permalink.get("state")
    form_data = state.get("formData") if isinstance(state, dict) else None
    return dict(form_data) if isinstance(form_data, dict) else {}


def permalink_query_form_data(permalink: ExplorePermalinkValue) -> dict[str, Any]:
    """Return a permalink's form_data, ready to be queried.

    The datasource is taken from the ids the permalink stores alongside the
    form_data when the form_data does not name one itself.
    """
    form_data = permalink_form_data(permalink)
    state = permalink.get("state")
    if state and (url_params := state.get("urlParams")):
        form_data["url_params"] = dict(url_params)
    if not form_data.get("datasource") and not form_data.get("datasource_id"):
        datasource_id = permalink.get("datasourceId") or permalink.get("datasetId")
        if datasource_id:
            datasource_type = permalink.get("datasourceType") or "table"
            form_data["datasource"] = f"{datasource_id}__{datasource_type}"
    return form_data
