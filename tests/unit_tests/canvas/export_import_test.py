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
"""Canvas export/import: round-trip, overwrite and refusal cases."""

from __future__ import annotations

import uuid
from typing import Any
from unittest.mock import MagicMock

import pytest
import yaml
from pytest_mock import MockerFixture
from sqlalchemy.orm.session import Session

from superset.commands.canvas.exceptions import CanvasImportError
from superset.commands.canvas.references import (
    referenced_ids,
    rewrite_ids_to_uuids,
    rewrite_uuids_to_ids,
)
from superset.utils import json

pytestmark = pytest.mark.parametrize(
    "app", [{"FEATURE_FLAGS": {"CANVAS": True}}], indirect=True
)


def test_reference_rewrite_round_trip() -> None:
    props = {
        "chartId": 7,
        "dataBinding": {"datasetId": 9, "semanticViewId": 11},
        "nested": [{"chartId": 7}],
    }
    assert referenced_ids(props) == {
        "chart": {7},
        "dataset": {9},
        "semantic_view": {11},
    }
    rewrite_ids_to_uuids(
        props,
        {
            "chart": {7: "chart-uuid"},
            "dataset": {9: "dataset-uuid"},
            "semantic_view": {11: "view-uuid"},
        },
    )
    assert props == {
        "chartUuid": "chart-uuid",
        "dataBinding": {"datasetUuid": "dataset-uuid", "semanticViewUuid": "view-uuid"},
        "nested": [{"chartUuid": "chart-uuid"}],
    }
    errors = rewrite_uuids_to_ids(
        props,
        {
            "chart": {"chart-uuid": 70},
            "dataset": {"dataset-uuid": 90},
            "semantic_view": {},
        },
    )
    assert props["chartId"] == 70
    assert props["dataBinding"]["datasetId"] == 90
    assert len(errors) == 1
    assert "semantic_view view-uuid" in errors[0]


def test_reference_rewrite_refuses_local_ids() -> None:
    errors = rewrite_uuids_to_ids({"chartId": 7}, {"chart": {}})
    assert len(errors) == 1
    assert "local id" in errors[0]


@pytest.fixture
def bundle(session: Session, mocker: MockerFixture) -> dict[str, Any]:
    """A canvas placing a saved widget, with a theme, exported to a bundle."""
    from superset.canvas.definition.schemas import empty_definition
    from superset.commands.canvas.export import ExportCanvasesCommand
    from superset.models.canvas import Canvas
    from superset.models.core import Theme
    from superset.widgets.models import Widget

    Canvas.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    theme = Theme(theme_name="Brand", json_data="{}")
    widget = Widget(
        widget_type="markdown",
        schema_version=1,
        name="Intro",
        description="Opening text",
        props={"content": "Hello"},
        revision=1,
    )
    session.add_all([theme, widget])
    session.flush()

    definition = empty_definition()
    definition["nodes"] = {
        "intro": {"widgetId": str(widget.uuid)},
        "note": {
            "widgetType": "markdown",
            "schemaVersion": 1,
            "props": {"content": "Inline"},
        },
    }
    definition["root"]["children"] = ["intro", "note"]
    canvas = Canvas(
        title="Exec overview",
        description="Weekly numbers",
        definition=json.dumps(definition),
        definition_version=1,
        revision=3,
        slug="exec-overview",
        theme_id=theme.id,
    )
    session.add(canvas)
    session.commit()

    mocker.patch("superset.canvas.filters.security_manager.is_admin", return_value=True)
    contents = {
        file_name: file_content()
        for file_name, file_content in ExportCanvasesCommand(
            [canvas.id], export_related=False
        ).run()
    }
    return {
        "canvas": canvas,
        "widget": widget,
        "theme": theme,
        "definition": definition,
        "contents": contents,
    }


@pytest.fixture
def importer(mocker: MockerFixture) -> MagicMock:
    """An importer who may write canvases, widgets and themes."""
    can_access = mocker.patch(
        "superset.commands.canvas.importers.v1.utils.security_manager.can_access",
        return_value=True,
    )
    mocker.patch(
        "superset.commands.canvas.importers.v1.utils.security_manager.is_admin",
        return_value=True,
    )
    mocker.patch(
        "superset.commands.canvas.importers.v1.utils.populate_subjects",
        side_effect=lambda properties, exceptions: properties.update(editors=[]),
    )
    return can_access


def test_export_bundle_contents(bundle: dict[str, Any]) -> None:
    contents = bundle["contents"]
    prefixes = {name.split("/")[0] for name in contents if "/" in name}
    assert prefixes == {"canvases", "widgets", "themes"}
    canvas_file = next(n for n in contents if n.startswith("canvases/"))
    payload = yaml.safe_load(contents[canvas_file])
    assert payload["slug"] == "exec-overview"
    assert payload["theme_uuid"] == str(bundle["theme"].uuid)
    assert payload["definition"]["nodes"]["intro"]["widgetId"] == str(
        bundle["widget"].uuid
    )
    assert "editors" not in payload
    assert "revision" not in payload


def test_round_trip_after_delete(
    bundle: dict[str, Any], session: Session, importer: MagicMock
) -> None:
    from superset.commands.canvas.importers.dispatcher import ImportCanvasesCommand
    from superset.models.canvas import Canvas
    from superset.widgets.models import Widget

    session.delete(bundle["canvas"])
    session.delete(bundle["widget"])
    session.commit()
    assert session.query(Canvas).count() == 0

    ImportCanvasesCommand(bundle["contents"]).run()

    canvas = session.query(Canvas).one()
    assert canvas.title == "Exec overview"
    assert canvas.slug == "exec-overview"
    assert canvas.theme_id == bundle["theme"].id
    assert canvas.revision == 1
    definition = json.loads(canvas.definition)
    assert definition["nodes"]["intro"]["widgetId"] == str(bundle["widget"].uuid)
    assert definition["nodes"]["note"]["props"] == {"content": "Inline"}
    widget = session.query(Widget).one()
    assert widget.name == "Intro"
    assert widget.props == {"content": "Hello"}


def test_reimport_overwrites_instead_of_duplicating(
    bundle: dict[str, Any], session: Session, importer: MagicMock
) -> None:
    from superset.commands.canvas.importers.dispatcher import ImportCanvasesCommand
    from superset.models.canvas import Canvas
    from superset.widgets.models import Widget

    contents = dict(bundle["contents"])
    canvas_file = next(n for n in contents if n.startswith("canvases/"))
    payload = yaml.safe_load(contents[canvas_file])
    payload["title"] = "Exec overview v2"
    contents[canvas_file] = yaml.safe_dump(payload)

    ImportCanvasesCommand(contents, overwrite=True).run()

    canvas = session.query(Canvas).one()
    assert canvas.title == "Exec overview v2"
    assert canvas.revision == 4
    assert session.query(Widget).count() == 1


def test_reimport_without_overwrite_keeps_existing(
    bundle: dict[str, Any], session: Session, importer: MagicMock
) -> None:
    from superset.commands.canvas.importers.dispatcher import ImportCanvasesCommand
    from superset.commands.exceptions import CommandInvalidError
    from superset.models.canvas import Canvas

    with pytest.raises(CommandInvalidError, match="already exists"):
        ImportCanvasesCommand(bundle["contents"]).run()
    assert session.query(Canvas).one().revision == 3


def test_slug_collision_with_another_canvas_is_refused(
    bundle: dict[str, Any], session: Session, importer: MagicMock
) -> None:
    from superset.commands.canvas.importers.v1.utils import import_canvas

    config = yaml.safe_load(
        next(c for n, c in bundle["contents"].items() if n.startswith("canvases/"))
    )
    config["uuid"] = str(uuid.uuid4())
    with pytest.raises(CanvasImportError, match="slug 'exec-overview'"):
        import_canvas(config, overwrite=True)


def test_bad_definition_version_is_refused(
    bundle: dict[str, Any], session: Session, importer: MagicMock
) -> None:
    from superset.commands.canvas.importers.v1.utils import import_canvas

    config = yaml.safe_load(
        next(c for n, c in bundle["contents"].items() if n.startswith("canvases/"))
    )
    config["uuid"] = str(uuid.uuid4())
    config["slug"] = "other"
    config["definition"]["version"] = 99
    config["definition_version"] = 99
    with pytest.raises(CanvasImportError, match="definition version 99"):
        import_canvas(config, overwrite=True)


def test_missing_widget_is_refused(
    bundle: dict[str, Any], session: Session, importer: MagicMock
) -> None:
    from superset.commands.canvas.importers.v1.utils import import_canvas

    config = yaml.safe_load(
        next(c for n, c in bundle["contents"].items() if n.startswith("canvases/"))
    )
    config["uuid"] = str(uuid.uuid4())
    config["slug"] = "other"
    config["definition"]["nodes"]["intro"]["widgetId"] = str(uuid.uuid4())
    with pytest.raises(CanvasImportError):
        import_canvas(config, overwrite=True)


def test_import_without_write_permission_is_refused(
    bundle: dict[str, Any], session: Session, importer: MagicMock
) -> None:
    from superset.commands.canvas.importers.v1.utils import import_canvas

    importer.return_value = False
    config = yaml.safe_load(
        next(c for n, c in bundle["contents"].items() if n.startswith("canvases/"))
    )
    config["uuid"] = str(uuid.uuid4())
    config["slug"] = "other"
    with pytest.raises(CanvasImportError, match="can_write"):
        import_canvas(config, overwrite=True)


def test_assets_export_includes_canvas_when_flag_on(
    bundle: dict[str, Any], session: Session, mocker: MockerFixture
) -> None:
    from superset.commands.export.assets import ExportAssetsCommand

    mocker.patch(
        "superset.commands.export.assets.security_manager.can_access",
        return_value=True,
    )
    names = [name for name, _ in ExportAssetsCommand().run()]
    assert any(name.startswith("canvases/") for name in names)
    assert any(name.startswith("widgets/") for name in names)


def test_assets_export_excludes_canvas_when_flag_off(
    bundle: dict[str, Any], session: Session, mocker: MockerFixture
) -> None:
    from superset.commands.export.assets import ExportAssetsCommand

    mocker.patch(
        "superset.commands.export.assets.security_manager.can_access",
        return_value=True,
    )
    mocker.patch(
        "superset.commands.export.assets.feature_flag_manager.is_feature_enabled",
        return_value=False,
    )
    names = [name for name, _ in ExportAssetsCommand().run()]
    assert not any(name.startswith(("canvases/", "widgets/")) for name in names)


def test_assets_import_refuses_canvas_when_flag_off(
    bundle: dict[str, Any], session: Session, mocker: MockerFixture
) -> None:
    from superset.commands.exceptions import ImportFailedError
    from superset.commands.importers.v1.assets import ImportAssetsCommand

    mocker.patch(
        "superset.commands.importers.v1.assets.feature_flag_manager.is_feature_enabled",
        return_value=False,
    )
    configs = {
        name: yaml.safe_load(content)
        for name, content in bundle["contents"].items()
        if name.startswith(("canvases/", "widgets/"))
    }
    with pytest.raises(ImportFailedError, match="CANVAS feature flag"):
        ImportAssetsCommand._import(configs)  # noqa: SLF001


def test_export_and_import_endpoints(
    bundle: dict[str, Any],
    session: Session,
    client: Any,
    full_api_access: None,
    importer: MagicMock,
    mocker: MockerFixture,
) -> None:
    import io
    import zipfile

    mocker.patch("superset.canvas.api.get_user_id", return_value=1)
    canvas_id = bundle["canvas"].id
    response = client.get(f"/api/v1/canvas/export/?q=[{canvas_id}]")
    assert response.status_code == 200
    with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
        names = archive.namelist()
    assert any("/canvases/" in name for name in names)
    assert any("/widgets/" in name for name in names)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        for name, content in bundle["contents"].items():
            archive.writestr(f"canvas_export/{name}", content)
    buf.seek(0)
    response = client.post(
        "/api/v1/canvas/import/",
        data={"formData": (buf, "canvas_export.zip"), "overwrite": "true"},
        content_type="multipart/form-data",
    )
    assert response.status_code == 200
    assert response.json["message"] == "OK"
