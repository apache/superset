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
# isort:skip_file


from typing import Any, Optional, Union
from collections.abc import Callable
from collections.abc import Iterator

import yaml
from superset.daos.base import BaseDAO
from superset.daos.chart import ChartDAO
from superset.daos.dashboard import DashboardDAO
from superset.daos.tag import TagDAO
from superset.extensions import feature_flag_manager
from superset.tags.models import ObjectType, TagType
from superset.commands.export.models import ExportModelsCommand
from superset.commands.tag.exceptions import TagNotFoundError
from superset.utils.core import remove_duplicates


class ExportTagsCommand(ExportModelsCommand):
    dao = TagDAO
    not_found = TagNotFoundError

    def __init__(
        self,
        model_ids: Optional[list[int]] = None,
        export_related: bool = True,
        *,
        dashboard_ids: Optional[Union[int, list[Union[int, str]]]] = None,
        chart_ids: Optional[Union[int, list[Union[int, str]]]] = None,
    ):
        super().__init__(model_ids=model_ids or [], export_related=export_related)
        self.dashboard_ids = dashboard_ids
        self.chart_ids = chart_ids

    def run(
        self, seen: set[str] | None = None
    ) -> Iterator[tuple[str, Callable[[], str]]]:
        if not feature_flag_manager.is_feature_enabled("TAGGING_SYSTEM"):
            return

        models = self._models_from_validate()

        dashboard_ids: list[Union[int, str]] = (
            [self.dashboard_ids]
            if isinstance(self.dashboard_ids, int)
            else list(self.dashboard_ids or [])
        )
        chart_ids: list[Union[int, str]] = (
            [self.chart_ids]
            if isinstance(self.chart_ids, int)
            else list(self.chart_ids or [])
        )

        if self.model_ids:
            for tag in models:
                for tagged_object in tag.objects:
                    if tagged_object.object_type == ObjectType.dashboard:
                        dashboard_ids.append(tagged_object.object_id)
                    elif tagged_object.object_type == ObjectType.chart:
                        chart_ids.append(tagged_object.object_id)

        dashboard_ids = remove_duplicates(dashboard_ids)
        chart_ids = remove_duplicates(chart_ids)

        yield (
            ExportTagsCommand._file_name(),
            lambda: ExportTagsCommand._file_content(
                dashboard_ids or None, chart_ids or None
            ),
        )

    @staticmethod
    def _file_name(model: Any = None) -> str:
        return "tags.yaml"

    @staticmethod
    def _merge_tags(
        dashboard_tags: list[dict[str, Any]], chart_tags: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        tags_dict = {tag["tag_name"]: tag for tag in dashboard_tags}

        for tag in chart_tags:
            if tag["tag_name"] not in tags_dict:
                tags_dict[tag["tag_name"]] = tag

        return list(tags_dict.values())

    @staticmethod
    def _collect_custom_tags(
        dao: type[BaseDAO[Any]],
        object_ids: Optional[Union[int, list[Union[int, str]]]],
    ) -> list[dict[str, Any]]:
        """Collect custom tags for the given model IDs using ``TagType.custom``."""
        if not object_ids:
            return []

        ids = [object_ids] if isinstance(object_ids, int) else object_ids
        models = (
            model
            for model in (dao.find_by_id(object_id) for object_id in ids)
            if model is not None
        )
        return [
            {"tag_name": tag.name, "description": tag.description}
            for model in models
            for tag in (getattr(model, "tags", None) or [])
            if tag.type == TagType.custom
        ]

    @staticmethod
    def _file_content(
        dashboard_ids: Optional[Union[int, list[Union[int, str]]]] = None,
        chart_ids: Optional[Union[int, list[Union[int, str]]]] = None,
    ) -> str:
        payload: dict[str, list[dict[str, Any]]] = {"tags": []}

        dashboard_tags = ExportTagsCommand._collect_custom_tags(
            DashboardDAO, dashboard_ids
        )
        chart_tags = ExportTagsCommand._collect_custom_tags(ChartDAO, chart_ids)

        merged_tags = ExportTagsCommand._merge_tags(dashboard_tags, chart_tags)
        payload["tags"].extend(merged_tags)

        file_content = yaml.safe_dump(payload, sort_keys=False)
        return file_content
