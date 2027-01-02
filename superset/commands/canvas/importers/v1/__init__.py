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
"""Import canvases from a version 1 export bundle."""

from __future__ import annotations

from typing import Any

from marshmallow import Schema

from superset.annotation_layers.schemas import ImportV1AnnotationLayerSchema
from superset.canvas.schemas import ImportV1CanvasSchema
from superset.charts.schemas import ImportV1ChartSchema
from superset.commands.annotation_layer.importers.v1.utils import (
    import_annotation_layer,
)
from superset.commands.canvas.apply_ops import publish_canvas_changed
from superset.commands.canvas.exceptions import CanvasImportError
from superset.commands.canvas.importers.v1.utils import import_canvas, import_widget
from superset.commands.chart.importers.v1.utils import import_charts
from superset.commands.dataset.importers.v1.utils import import_dataset
from superset.commands.importers.v1 import ImportModelsCommand
from superset.commands.importers.v1.errors import import_databases, import_error_context
from superset.commands.theme.import_themes import import_theme
from superset.commands.utils import update_chart_config_dataset
from superset.daos.canvas import CanvasDAO
from superset.databases.schemas import ImportV1DatabaseSchema
from superset.datasets.schemas import ImportV1DatasetSchema
from superset.semantic_layers.import_export import (
    consume_chart_semantic_reference,
    resolve_bundle_references,
)
from superset.subjects.utils import get_default_viewers_for_current_user
from superset.themes.schemas import ImportV1ThemeSchema
from superset.widgets.schemas import ImportV1WidgetSchema


class ImportCanvasesCommand(ImportModelsCommand):
    """Import canvases with the widgets and assets they reference.

    Related databases, datasets, charts and themes are reused rather than
    overwritten unless ``overwrite_all`` is set, matching dashboard import:
    importing a canvas must not silently replace a shared dataset.
    """

    dao = CanvasDAO
    model_name = "canvas"
    prefix = "canvases/"
    schemas: dict[str, Schema] = {
        "annotation_layers/": ImportV1AnnotationLayerSchema(),
        "canvases/": ImportV1CanvasSchema(),
        "charts/": ImportV1ChartSchema(),
        "databases/": ImportV1DatabaseSchema(overwrites_existing=False),
        "datasets/": ImportV1DatasetSchema(),
        "themes/": ImportV1ThemeSchema(),
        "widgets/": ImportV1WidgetSchema(),
    }
    import_error = CanvasImportError

    def __init__(self, contents: dict[str, str], *args: Any, **kwargs: Any) -> None:
        self.overwrite_all = kwargs.pop("overwrite_all", False)
        # Overwritten canvases, notified once the import has committed.
        self.changed_canvas_ids: list[int] = []
        super().__init__(contents, *args, **kwargs)
        self.schemas = {
            **self.schemas,
            "databases/": ImportV1DatabaseSchema(
                overwrites_existing=self.overwrite and self.overwrite_all
            ),
        }

    def _dataset_overwrite(self) -> bool:
        return self.overwrite and self.overwrite_all

    def _import_kwargs(self) -> dict[str, Any]:
        return {
            "overwrite_all": self.overwrite_all,
            "warnings": self.warnings,
            "changed_canvas_ids": self.changed_canvas_ids,
        }

    def run(self) -> None:
        self.changed_canvas_ids.clear()
        # The inherited run is the import transaction; only once it has
        # committed may open pages be told to refetch, as after a draft
        # commit or a version restore. A failure rolls the import back
        # and publishes nothing.
        super().run()
        for canvas_id in self.changed_canvas_ids:
            publish_canvas_changed(canvas_id)

    @staticmethod
    # ruff: noqa: C901
    def _import(
        configs: dict[str, Any],
        overwrite: bool = False,
        contents: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        overwrite_related = overwrite and kwargs.get("overwrite_all", False)
        warnings: list[str] | None = kwargs.get("warnings")
        changed_canvas_ids: list[int] | None = kwargs.get("changed_canvas_ids")

        database_ids, database_configs = import_databases(
            configs,
            overwrite=overwrite_related,
            partial_secure_extra=True,
        )

        dataset_info: dict[str, dict[str, Any]] = {}
        for file_name, config in configs.items():
            if file_name.startswith("datasets/"):
                config["database_id"] = database_ids[config["database_uuid"]]
                with import_error_context(
                    file_name, database_configs[config["database_uuid"]]
                ):
                    dataset = import_dataset(config, overwrite=overwrite_related)
                dataset_info[str(config["uuid"])] = {
                    "datasource_id": dataset.id,
                    "datasource_type": dataset.datasource_type,
                    "datasource_name": dataset.table_name,
                }

        annotation_layer_ids: dict[str, int] = {}
        for file_name, config in configs.items():
            if file_name.startswith("annotation_layers/"):
                layer = import_annotation_layer(config, overwrite=overwrite_related)
                annotation_layer_ids[str(layer.uuid)] = layer.id

        semantic_info = resolve_bundle_references(configs)
        chart_configs = []
        for file_name, config in configs.items():
            if file_name.startswith("charts/"):
                dataset_dict = consume_chart_semantic_reference(config, semantic_info)
                if dataset_dict is None:
                    dataset_dict = dataset_info[config["dataset_uuid"]]
                chart_configs.append(update_chart_config_dataset(config, dataset_dict))
        if chart_configs:
            import_charts(
                chart_configs,
                overwrite=overwrite_related,
                default_viewers=get_default_viewers_for_current_user(),
                annotation_layer_ids=annotation_layer_ids,
            )

        for file_name, config in configs.items():
            if file_name.startswith("themes/"):
                import_theme(config, overwrite=overwrite_related)

        # Widgets before canvases: a definition may only place widgets
        # that exist and are readable by the importer.
        for file_name, config in configs.items():
            if file_name.startswith("widgets/"):
                import_widget(config, overwrite=overwrite, warnings=warnings)

        for file_name, config in configs.items():
            if file_name.startswith("canvases/"):
                import_canvas(
                    config,
                    overwrite=overwrite,
                    warnings=warnings,
                    changed_canvas_ids=changed_canvas_ids,
                )
