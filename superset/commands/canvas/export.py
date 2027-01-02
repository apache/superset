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
"""Export canvases as YAML bundles.

A canvas bundle carries everything the canvas needs to land on another
environment: the canvas itself (``canvases/``), the saved widgets its
definition places (``widgets/``), its theme (``themes/``) and, for a
standalone export, the charts and datasets its widget props reference
(``charts/``, ``datasets/``, ``databases/``) -- the same related-asset
bundle a dashboard export produces. Semantic views are referenced by UUID
only and must already exist on the target, matching how dashboard bundles
treat them. References inside props travel by UUID; see
``superset.commands.canvas.references``.
"""

from __future__ import annotations

import copy
from collections.abc import Callable, Iterator
from typing import Any
from uuid import UUID

import yaml

from superset import db
from superset.commands.canvas.exceptions import CanvasNotFoundError
from superset.commands.canvas.references import (
    referenced_ids,
    rewrite_ids_to_uuids,
)
from superset.commands.chart.export import ExportChartsCommand
from superset.commands.dataset.export import ExportDatasetsCommand
from superset.commands.export.models import ExportModelsCommand
from superset.commands.widget.export import ExportWidgetsCommand
from superset.daos.base import BaseDAO
from superset.daos.canvas import CanvasDAO
from superset.daos.chart import ChartDAO
from superset.daos.dataset import DatasetDAO
from superset.daos.semantic_layer import SemanticViewDAO
from superset.models.canvas import Canvas
from superset.utils import json
from superset.utils.dict_import_export import EXPORT_VERSION
from superset.utils.file import get_filename
from superset.widgets.models import Widget


def placed_widget_uuids(definition: dict[str, Any]) -> list[str]:
    """UUIDs of the saved widgets a definition places, in placement order."""
    uuids: list[str] = []
    nodes = definition.get("nodes")
    if isinstance(nodes, dict):
        for node in nodes.values():
            if isinstance(node, dict) and isinstance(node.get("widgetId"), str):
                if node["widgetId"] not in uuids:
                    uuids.append(node["widgetId"])
    return uuids


def _placed_widgets(definition: dict[str, Any]) -> list[Widget]:
    """The saved widgets a definition places that the caller can read."""
    uuids: list[UUID] = []
    for widget_id in placed_widget_uuids(definition):
        try:
            uuids.append(UUID(widget_id))
        except ValueError:
            continue
    if not uuids:
        return []
    # No base filter: a canvas export must carry the widgets the canvas
    # places, or the bundle cannot recreate it. The canvas itself was
    # already access-checked by the DAO lookup that selected it.
    return db.session.query(Widget).filter(Widget.__table__.c.uuid.in_(uuids)).all()


def _uuids_by_kind(refs: dict[str, set[int]]) -> dict[str, dict[int, str]]:
    """UUID of each referenced chart/dataset/semantic view the caller reads."""
    daos: dict[str, type[BaseDAO[Any]]] = {
        "chart": ChartDAO,
        "dataset": DatasetDAO,
        "semantic_view": SemanticViewDAO,
    }
    return {
        kind: {
            model.id: str(model.uuid)
            for model in dao.find_by_ids(sorted(refs.get(kind, set())))
        }
        for kind, dao in daos.items()
    }


def canvas_to_dict(
    canvas: Canvas, uuids_by_kind: dict[str, dict[int, str]]
) -> dict[str, Any]:
    """Serialize a canvas for YAML export.

    Sharing (editors/viewers), the operation log and the revision counter
    are local to one environment and are not exported. The theme travels
    by UUID; references inside inline widget props travel by UUID too.
    """
    definition = copy.deepcopy(json.loads(canvas.definition))
    rewrite_ids_to_uuids(definition, uuids_by_kind, definition=True)
    return {
        "uuid": str(canvas.uuid),
        "title": canvas.title,
        "description": canvas.description,
        "definition": definition,
        "definition_version": canvas.definition_version,
        "slug": canvas.slug,
        "css": canvas.css,
        "theme_uuid": str(canvas.theme.uuid) if canvas.theme else None,
        "certified_by": canvas.certified_by,
        "certification_details": canvas.certification_details,
        "is_managed_externally": bool(canvas.is_managed_externally),
        "external_url": canvas.external_url,
        "version": EXPORT_VERSION,
    }


class ExportCanvasesCommand(ExportModelsCommand):
    """Export canvases with the widgets, theme and assets they reference."""

    dao = CanvasDAO
    not_found = CanvasNotFoundError

    @staticmethod
    def _file_name(model: Canvas) -> str:
        file_name = get_filename(model.title, model.id)
        return f"canvases/{file_name}.yaml"

    @staticmethod
    def _file_content(model: Canvas) -> str:
        definition = json.loads(model.definition)
        widgets = _placed_widgets(definition)
        refs = referenced_ids(definition, definition=True)
        for kind, ids in ExportWidgetsCommand.referenced_ids(widgets).items():
            refs.setdefault(kind, set()).update(ids)
        return yaml.safe_dump(
            canvas_to_dict(model, _uuids_by_kind(refs)),
            sort_keys=False,
            allow_unicode=True,
        )

    @staticmethod
    def _export(
        model: Canvas, export_related: bool = True, seen: set[str] | None = None
    ) -> Iterator[tuple[str, Callable[[], str]]]:
        if seen is None:
            seen = set()
        yield (
            ExportCanvasesCommand._file_name(model),
            lambda: ExportCanvasesCommand._file_content(model),
        )

        definition = json.loads(model.definition)
        widgets = _placed_widgets(definition)
        refs = referenced_ids(definition, definition=True)
        for kind, ids in ExportWidgetsCommand.referenced_ids(widgets).items():
            refs.setdefault(kind, set()).update(ids)
        uuids_by_kind = _uuids_by_kind(refs)

        # Widgets and the theme are part of the canvas itself, so they are
        # exported even when related assets are not (the assets bundle
        # already carries charts and datasets, but not widgets or themes).
        if widgets:
            yield from ExportWidgetsCommand(
                [widget.id for widget in widgets],
                export_related=False,
                uuids_by_kind=uuids_by_kind,
                widgets=widgets,
            ).run(seen=seen)
        if model.theme:
            # pylint: disable=import-outside-toplevel
            from superset.commands.theme.export import ExportThemesCommand

            yield from ExportThemesCommand([model.theme.id]).run(seen=seen)

        if export_related:
            # Charts bundle their dataset and database; datasets referenced
            # directly by filter/binding props bundle their database.
            chart_ids = sorted(uuids_by_kind["chart"])
            if chart_ids:
                yield from ExportChartsCommand(chart_ids).run(seen=seen)
            dataset_ids = sorted(uuids_by_kind["dataset"])
            if dataset_ids:
                yield from ExportDatasetsCommand(dataset_ids).run(seen=seen)
