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
"""Copy a dashboard into a new canvas."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from functools import partial
from typing import Any

from pydantic import TypeAdapter, ValidationError

from superset import db, security_manager
from superset.canvas.conversion import (
    ChartInfo,
    convert_dashboard,
    filter_dataset_ids,
    Issue,
)
from superset.canvas.definition.ops import unreadable_datasets
from superset.canvas.definition.schemas import Operation
from superset.commands.base import BaseCommand
from superset.commands.canvas.apply_ops import ApplyCanvasOperationsCommand
from superset.commands.canvas.create import CreateCanvasCommand
from superset.commands.canvas.exceptions import (
    CanvasCreateFailedError,
    DefinitionInvalidError,
)
from superset.daos.canvas import CanvasDAO
from superset.daos.dashboard import DashboardDAO
from superset.models.canvas import Canvas
from superset.models.dashboard import Dashboard
from superset.utils import json
from superset.utils.decorators import on_error, transaction

logger = logging.getLogger(__name__)

_operations = TypeAdapter(list[Operation])


@dataclass(frozen=True)
class ConvertedDashboard:
    canvas: Canvas
    # What the dashboard had that the canvas does not.
    report: list[Issue]
    # Worth knowing about the new canvas, but nothing was left out for it.
    notices: list[Issue] = field(default_factory=list)


class ConvertDashboardToCanvasCommand(BaseCommand):
    """
    Create a canvas showing what a dashboard shows, and leave the dashboard
    as it is. Charts stay the same saved charts, placed as ``chart`` widgets;
    layout, native filters and settings are mapped by
    ``superset.canvas.conversion``, which also reports what was left out.

    The caller needs to read the dashboard; a chart, or a filter's dataset,
    they cannot read is left out and reported rather than placed, so the
    canvas never shows them more than the dashboard did. The canvas and its
    widgets are created in one transaction: a conversion either lands whole
    or not at all.
    """

    def __init__(
        self,
        dashboard_id_or_slug: int | str,
        title: str | None = None,
        slug: str | None = None,
    ) -> None:
        self._dashboard_ref = dashboard_id_or_slug
        self._title = title
        self._slug = slug

    @transaction(on_error=partial(on_error, reraise=CanvasCreateFailedError))
    def run(self) -> ConvertedDashboard:
        dashboard = self._validated_dashboard()
        metadata = (
            json.loads(dashboard.json_metadata) if dashboard.json_metadata else {}
        )
        dataset_ids = filter_dataset_ids(metadata)
        conversion = convert_dashboard(
            dashboard.position,
            metadata,
            {
                chart.id: ChartInfo(
                    id=chart.id,
                    name=chart.slice_name or f"Chart {chart.id}",
                    readable=security_manager.can_access_chart(chart),
                )
                for chart in dashboard.slices
            },
            readable_datasets=dataset_ids - unreadable_datasets(dataset_ids),
        )
        title = self._title or dashboard.dashboard_title or "Untitled"
        # Converting again makes another canvas; say so rather than leave two
        # with one name to tell apart. Not in the report, which lists what was
        # left out.
        notices: list[Issue] = []
        if CanvasDAO.filter_by(title=title):
            notices.append(
                Issue(
                    "duplicate_title",
                    f"You can already see a canvas named {title!r}; this one "
                    "has the same name.",
                )
            )
        canvas = CreateCanvasCommand(
            {
                "title": title,
                **({"slug": self._slug} if self._slug else {}),
                **(
                    {"description": dashboard.description}
                    if dashboard.description
                    else {}
                ),
                **({"css": dashboard.css} if dashboard.css else {}),
                **({"theme_id": dashboard.theme_id} if dashboard.theme_id else {}),
                **(
                    {"certified_by": dashboard.certified_by}
                    if dashboard.certified_by
                    else {}
                ),
                **(
                    {"certification_details": dashboard.certification_details}
                    if dashboard.certification_details
                    else {}
                ),
            }
        ).run()
        # Created inside this command's transaction, so nothing has flushed it
        # yet and it has no id to apply the operations to.
        db.session.flush()
        if conversion.ops:
            try:
                ops = _operations.validate_python(conversion.ops)
            except ValidationError as ex:
                # The converter wrote an operation the schema refuses: a bug
                # here, not in the dashboard, so it is reported as such.
                raise DefinitionInvalidError(
                    "The dashboard could not be expressed as canvas operations: "
                    + "; ".join(error["msg"] for error in ex.errors())
                ) from ex
            ApplyCanvasOperationsCommand(canvas.id, canvas.revision, ops).run()
        return ConvertedDashboard(canvas, conversion.report, notices)

    def validate(self) -> None:
        self._validated_dashboard()

    def _validated_dashboard(self) -> Dashboard:
        """Load the dashboard the canvas is copied from."""
        # Raises DashboardNotFoundError or DashboardAccessDeniedError, which
        # read the same as they do for the dashboard's own API.
        return DashboardDAO.get_by_id_or_slug(self._dashboard_ref)


def report_payload(report: list[Issue]) -> list[dict[str, Any]]:
    return [issue.as_dict() for issue in report]
