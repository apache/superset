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
"""Export saved widgets as YAML, as part of a canvas bundle."""

from __future__ import annotations

import copy
from collections.abc import Callable, Iterator
from typing import Any

import yaml

from superset.commands.canvas.references import (
    referenced_ids,
    rewrite_ids_to_uuids,
)
from superset.commands.export.models import ExportModelsCommand
from superset.commands.widget.exceptions import WidgetNotFoundError
from superset.daos.widget import WidgetDAO
from superset.utils.dict_import_export import EXPORT_VERSION
from superset.utils.file import get_filename
from superset.widgets.models import Widget


def widget_to_dict(
    widget: Widget, uuids_by_kind: dict[str, dict[int, str]]
) -> dict[str, Any]:
    """Serialize a widget for YAML export.

    Sharing (editors/viewers) is local to one environment and is not
    exported; references inside ``props`` travel by UUID (see
    ``superset.commands.canvas.references``).
    """
    props = copy.deepcopy(widget.props or {})
    rewrite_ids_to_uuids(props, uuids_by_kind)
    return {
        "uuid": str(widget.uuid),
        "widget_type": widget.widget_type,
        "schema_version": widget.schema_version,
        "name": widget.name,
        "description": widget.description,
        "props": props,
        "version": EXPORT_VERSION,
    }


class ExportWidgetsCommand(ExportModelsCommand):
    """Export saved widgets referenced by a canvas."""

    dao = WidgetDAO
    not_found = WidgetNotFoundError

    def __init__(
        self,
        model_ids: list[int],
        export_related: bool = True,
        uuids_by_kind: dict[str, dict[int, str]] | None = None,
        widgets: list[Widget] | None = None,
    ):
        super().__init__(model_ids, export_related=export_related)
        self._uuids_by_kind = uuids_by_kind or {}
        # Widgets already loaded by the caller (a canvas export carries
        # the widgets its canvas places). They are exported as given:
        # re-looking them up through WidgetDAO would hide the ones the
        # caller is neither editor nor viewer of -- a canvas viewer, say
        # -- and fail the whole export, even though the canvas itself
        # was already access-checked.
        self._widgets = widgets

    def validate(self) -> list[Widget]:  # type: ignore[override]
        if self._widgets is not None:
            return list(self._widgets)
        return super().validate()  # type: ignore[return-value]

    @staticmethod
    def _file_name(model: Widget) -> str:
        file_name = get_filename(model.name, model.id)
        return f"widgets/{file_name}.yaml"

    def _file_content(self, model: Widget) -> str:  # type: ignore[override]
        return yaml.safe_dump(
            widget_to_dict(model, self._uuids_by_kind),
            sort_keys=False,
            allow_unicode=True,
        )

    def _export(  # type: ignore[override]
        self,
        model: Widget,
        export_related: bool = True,
        seen: set[str] | None = None,
    ) -> Iterator[tuple[str, Callable[[], str]]]:
        yield (self._file_name(model), lambda: self._file_content(model))

    @staticmethod
    def referenced_ids(widgets: list[Widget]) -> dict[str, set[int]]:
        """Chart/dataset/semantic-view ids the widgets' props reference."""
        refs: dict[str, set[int]] = {}
        for widget in widgets:
            for kind, ids in referenced_ids(widget.props or {}).items():
                refs.setdefault(kind, set()).update(ids)
        return refs
