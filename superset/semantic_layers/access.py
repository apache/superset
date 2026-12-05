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

"""Runtime availability of semantic layers, independent of user permissions."""

from typing import TYPE_CHECKING

from werkzeug.exceptions import BadRequest

from superset.exceptions import QueryObjectValidationError, SupersetException
from superset.semantic_layers.chart_types import (
    saved_chart_form_data,
    validate_semantic_chart_type,
)

if TYPE_CHECKING:
    from superset.models.dashboard import Dashboard
    from superset.models.slice import Slice


class SemanticLayersDisabledError(SupersetException):
    """Semantic data is unavailable under the active feature decision."""

    status: int = 404
    message: str = "Semantic layers are not enabled."


class SemanticChartImageError(BadRequest):
    """Expose the chart refusal unchanged through FAB's safe error handler."""

    status: int = 400

    def __str__(self) -> str:
        """Return the user message without Werkzeug's HTTP status prefix."""
        return str(self.description)


def is_semantic_layers_enabled() -> bool:
    """Evaluate the host's semantic-layer feature decision on every call."""
    from superset import feature_flag_manager

    return feature_flag_manager.is_feature_enabled("SEMANTIC_LAYERS")


CHART_VIEW_UNAVAILABLE_MESSAGE: str = (
    "This chart's semantic view was archived or deleted. Restore the view or "
    "repoint the chart."
)
DASHBOARD_VIEW_UNAVAILABLE_MESSAGE: str = (
    "A chart on this dashboard uses a semantic view that was archived or "
    "deleted. Restore the view, or repoint or remove the chart."
)


def _image_charts(resource: "Slice | Dashboard") -> list["Slice"]:
    """The charts an image of ``resource`` shows."""
    from superset.models.slice import Slice

    return [resource] if isinstance(resource, Slice) else resource.slices


def _has_unavailable_view(charts: list["Slice"]) -> bool:
    """Whether a semantic chart's view is archived (hidden) or purged."""
    return any(
        chart.datasource_type == "semantic_view" and chart.semantic_view is None
        for chart in charts
    )


def is_semantic_image_unavailable(resource: "Slice | Dashboard") -> bool:
    """Refuse disabled semantic data or raise for unsupported chart images."""
    from superset.models.slice import Slice

    charts: list[Slice] = _image_charts(resource)
    if not is_semantic_layers_enabled():
        return any(chart.datasource_type == "semantic_view" for chart in charts)
    # A cached image must not outlive its source: an archived (or purged) view
    # hides the chart's data, so its images are unavailable too.
    if _has_unavailable_view(charts):
        return True
    if not isinstance(resource, Slice):
        return False
    for chart in charts:
        try:
            validate_semantic_chart_type(
                chart.datasource_type,
                chart.viz_type,
                form_data=saved_chart_form_data(chart),
            )
        except QueryObjectValidationError as error:
            # Image APIs use FAB's safe decorator, which translates BadRequest.
            raise SemanticChartImageError(error.message) from error
    return False


def semantic_image_refusal_message(resource: "Slice | Dashboard") -> str:
    """Explain an ``is_semantic_image_unavailable`` refusal of ``resource``."""
    from superset.models.slice import Slice

    if is_semantic_layers_enabled() and _has_unavailable_view(_image_charts(resource)):
        return (
            CHART_VIEW_UNAVAILABLE_MESSAGE
            if isinstance(resource, Slice)
            else DASHBOARD_VIEW_UNAVAILABLE_MESSAGE
        )
    return SemanticLayersDisabledError.message
