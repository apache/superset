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
    props: dict[str, Any] = {
        "chartId": 7,
        "dataBinding": {"datasetId": 9, "semanticViewId": 11},
        # An ECharts series ``datasetId`` indexes the chart's own
        # ``dataset`` list; it is not a Superset dataset reference and
        # must travel exactly as authored, numeric or quoted.
        "echartsOptions": {"series": [{"datasetId": 1}, {"datasetId": "1"}]},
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
        "echartsOptions": {"series": [{"datasetId": 1}, {"datasetId": "1"}]},
    }
    warnings = rewrite_uuids_to_ids(
        props,
        {
            "chart": {"chart-uuid": 70},
            "dataset": {"dataset-uuid": 90},
            "semantic_view": {},
        },
    )
    assert props["chartId"] == 70
    assert props["dataBinding"]["datasetId"] == 90
    # The unresolved semantic view stays as a placeholder, UUID kept.
    assert props["dataBinding"]["semanticViewUuid"] == "view-uuid"
    # Import leaves the ECharts series indexes alone too: rewriting
    # one to a placeholder would break the chart it belongs to.
    assert props["echartsOptions"] == {"series": [{"datasetId": 1}, {"datasetId": "1"}]}
    assert len(warnings) == 1
    assert "semantic_view view-uuid" in warnings[0]
    assert "placeholder" in warnings[0]


def test_reference_rewrite_drops_local_ids_as_placeholders() -> None:
    props: dict[str, Any] = {"chartId": 7}
    warnings = rewrite_uuids_to_ids(props, {"chart": {}})
    # The exporting environment's id names some other chart here, so it
    # is dropped and the placement kept as a placeholder, marked with a
    # null UUID reference so a re-export imports as a placeholder again.
    assert props == {"chartUuid": None}
    assert len(warnings) == 1
    assert "chartId=7" in warnings[0]
    assert "placeholder" in warnings[0]


def test_reference_rewrite_omits_null_ids_and_resolves_semantic_view() -> None:
    # A serializer writes the unset source as a null id beside the real
    # one; the imported binding must not keep ``semanticViewId: None``
    # (its presence alone reads as a second source), and a semantic
    # view that exists here resolves to its local id.
    props: dict[str, Any] = {
        "dataBinding": {"datasetId": None, "semanticViewUuid": "view-uuid"},
        "semanticViewId": None,
        "datasetUuid": "dataset-uuid",
    }
    warnings = rewrite_uuids_to_ids(
        props,
        {
            "chart": {},
            "dataset": {"dataset-uuid": 90},
            "semantic_view": {"view-uuid": 110},
        },
    )
    assert props == {
        "dataBinding": {"semanticViewId": 110},
        "datasetId": 90,
    }
    assert warnings == []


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


def test_missing_widget_keeps_placeholder(
    bundle: dict[str, Any], session: Session, importer: MagicMock
) -> None:
    """A deleted saved widget imports as a placeholder, with a warning.

    Like a deleted chart: the placement stays, rendering as a
    placeholder, instead of refusing the whole bundle.
    """
    from superset.commands.canvas.importers.v1.utils import import_canvas

    config = yaml.safe_load(
        next(c for n, c in bundle["contents"].items() if n.startswith("canvases/"))
    )
    config["uuid"] = str(uuid.uuid4())
    config["slug"] = "other"
    deleted_widget_id = str(uuid.uuid4())
    config["definition"]["nodes"]["intro"]["widgetId"] = deleted_widget_id
    warnings: list[str] = []
    canvas = import_canvas(config, overwrite=True, warnings=warnings)
    session.commit()
    definition = json.loads(canvas.definition)
    assert definition["nodes"]["intro"]["widgetId"] == deleted_widget_id
    assert any(
        deleted_widget_id in warning and "placeholder" in warning
        for warning in warnings
    )


def test_unreadable_widget_is_refused(
    bundle: dict[str, Any],
    session: Session,
    importer: MagicMock,
    mocker: MockerFixture,
) -> None:
    """A widget that exists but the importer cannot read still refuses.

    Keeping the placement would let the imported canvas render a
    widget its importer had no access to, unlike a deleted widget,
    which renders as a placeholder.
    """
    from superset.commands.canvas.importers.v1.utils import import_canvas

    mocker.patch(
        "superset.canvas.widgets.DatabaseWidgetResolver.placeable",
        return_value=set(),
    )
    config = yaml.safe_load(
        next(c for n, c in bundle["contents"].items() if n.startswith("canvases/"))
    )
    config["uuid"] = str(uuid.uuid4())
    config["slug"] = "other"
    with pytest.raises(CanvasImportError, match="unknown widget, or no access"):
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


def test_canvas_viewer_who_cannot_read_widgets_can_export(
    session: Session, mocker: MockerFixture
) -> None:
    """A canvas viewer exports the placed widgets too, without a 500.

    The viewer is not an editor or viewer of the saved widget, so the
    widget DAO's base filter hides it; the export must carry the widgets
    the (already access-checked) canvas places instead of re-looking them
    up through that filter.
    """
    from superset.canvas.definition.schemas import empty_definition
    from superset.commands.canvas.export import ExportCanvasesCommand
    from superset.models.canvas import Canvas
    from superset.subjects.models import Subject
    from superset.widgets.models import Widget

    Canvas.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    me = Subject(id=1, label="me", type=1)
    other = Subject(id=2, label="other", type=1)
    widget = Widget(
        widget_type="markdown",
        schema_version=1,
        name="Intro",
        props={"content": "Hello"},
        revision=1,
        editors=[other],
    )
    session.add_all([me, other, widget])
    session.flush()
    definition = empty_definition()
    definition["nodes"] = {"intro": {"widgetId": str(widget.uuid)}}
    definition["root"]["children"] = ["intro"]
    canvas = Canvas(
        title="Shared",
        definition=json.dumps(definition),
        definition_version=1,
        revision=1,
        editors=[other],
        viewers=[me],
    )
    session.add(canvas)
    session.commit()

    for module in ("superset.canvas.filters", "superset.widgets.filters"):
        mocker.patch(f"{module}.security_manager.is_admin", return_value=False)
        mocker.patch(f"{module}.security_manager.is_guest_user", return_value=False)
        mocker.patch(f"{module}.get_user_id", return_value=7)
    mocker.patch("superset.subjects.filters.get_user_id", return_value=7)
    mocker.patch(
        "superset.subjects.utils.get_user_subject_ids_subquery",
        return_value=[1],
    )

    contents = {
        file_name: file_content()
        for file_name, file_content in ExportCanvasesCommand(
            [canvas.id], export_related=False
        ).run()
    }
    assert any(name.startswith("canvases/") for name in contents)
    assert any(name.startswith("widgets/") for name in contents)


def _canvas_config(definition: dict[str, Any], **overrides: Any) -> dict[str, Any]:
    config: dict[str, Any] = {
        "uuid": str(uuid.uuid4()),
        "title": "Imported",
        "description": None,
        "definition": definition,
        "definition_version": definition["version"],
        "slug": None,
        "css": None,
        "theme_uuid": None,
        "version": "1.0.0",
    }
    config.update(overrides)
    return config


def _chart_bundle(widget_props: dict[str, Any]) -> dict[str, str]:
    """A bundle whose canvas places a saved chart widget with ``widget_props``."""
    from superset.canvas.definition.schemas import empty_definition

    widget_uuid = str(uuid.uuid4())
    definition = empty_definition()
    definition["nodes"] = {"chart": {"widgetId": widget_uuid}}
    definition["root"]["children"] = ["chart"]
    return {
        "metadata.yaml": yaml.safe_dump(
            {"version": "1.0.0", "type": "Canvas", "timestamp": "2026-01-01"}
        ),
        "widgets/revenue.yaml": yaml.safe_dump(
            {
                "uuid": widget_uuid,
                "widget_type": "chart",
                "schema_version": 1,
                "name": "Revenue",
                "description": None,
                "props": widget_props,
                "version": "1.0.0",
            }
        ),
        "canvases/imported.yaml": yaml.safe_dump(
            _canvas_config(definition, slug="imported")
        ),
    }


def test_import_canvas_with_deleted_chart_keeps_placeholder(
    bundle: dict[str, Any], session: Session, importer: MagicMock
) -> None:
    """A chart deleted before export imports as a placeholder, with a warning.

    Export keeps the local numeric id of a chart it cannot find; import
    drops that id (it names some other chart here) and keeps the
    placement, as the canvas itself renders a deleted chart.
    """
    from superset.commands.canvas.importers.dispatcher import ImportCanvasesCommand
    from superset.models.canvas import Canvas
    from superset.widgets.models import Widget

    command = ImportCanvasesCommand(_chart_bundle({"chartId": 999999}))
    command.run()
    session.commit()
    assert session.query(Canvas).filter_by(slug="imported").one()
    widget = session.query(Widget).filter_by(name="Revenue").one()
    assert "chartId" not in widget.props
    assert any("999999" in warning for warning in command.warnings)


def test_import_canvas_with_missing_chart_uuid_keeps_placeholder(
    bundle: dict[str, Any], session: Session, importer: MagicMock
) -> None:
    """A chart UUID absent here imports as a placeholder, with a warning.

    The UUID stays in props, so re-exporting carries it and a later
    import resolves it once the chart exists; the renderer shows its
    no-chart placeholder meanwhile.
    """
    from superset.commands.canvas.importers.dispatcher import ImportCanvasesCommand
    from superset.widgets.models import Widget

    chart_uuid = str(uuid.uuid4())
    command = ImportCanvasesCommand(_chart_bundle({"chartUuid": chart_uuid}))
    command.run()
    session.commit()
    widget = session.query(Widget).filter_by(name="Revenue").one()
    assert widget.props == {"chartUuid": chart_uuid}
    assert any(chart_uuid in warning for warning in command.warnings)


def test_import_widget_with_missing_chart_keeps_placeholder(
    bundle: dict[str, Any], session: Session, importer: MagicMock
) -> None:
    from superset.commands.canvas.importers.v1.utils import import_widget
    from superset.widgets.models import Widget

    chart_uuid = str(uuid.uuid4())
    warnings: list[str] = []
    widget = import_widget(
        {
            "uuid": str(uuid.uuid4()),
            "widget_type": "chart",
            "schema_version": 1,
            "name": "Revenue",
            "description": None,
            "props": {"chartUuid": chart_uuid},
            "version": "1.0.0",
        },
        warnings=warnings,
    )
    session.commit()
    stored = session.query(Widget).filter_by(id=widget.id).one()
    assert stored.props == {"chartUuid": chart_uuid}
    assert len(warnings) == 1
    assert chart_uuid in warnings[0]


@pytest.mark.parametrize(
    "invalid_props",
    [
        {"chartType": "not-a-chart"},
        {
            "echartsOptions": {
                "series": [{"label": {"formatter": "function (v) { return v; }"}}]
            }
        },
    ],
)
def test_import_widget_invalid_props_refused_despite_missing_dataset(
    bundle: dict[str, Any],
    session: Session,
    importer: MagicMock,
    invalid_props: dict[str, Any],
) -> None:
    """An unresolved reference excuses only the missing-reference error.

    The rest of the props schema still applies: an invalid chart type
    or a script formatter refuses the import even when the dataset
    reference cannot be resolved and becomes a placeholder.
    """
    from superset.canvas.definition.registry import get_widget_types
    from superset.commands.canvas.importers.v1.utils import import_widget

    props = {
        **invalid_props,
        "dataBinding": {"datasetUuid": str(uuid.uuid4()), "metrics": []},
    }
    with pytest.raises(CanvasImportError, match="Cannot import widget"):
        import_widget(
            {
                "uuid": str(uuid.uuid4()),
                "widget_type": "echarts",
                "schema_version": get_widget_types()["echarts"].schema_version,
                "name": "Broken",
                "description": None,
                "props": props,
                "version": "1.0.0",
            },
            warnings=[],
        )


def test_import_canvas_inline_invalid_props_refused_despite_missing_dataset(
    bundle: dict[str, Any], session: Session, importer: MagicMock
) -> None:
    """The same rule for an inline placement on an imported canvas."""
    from superset.canvas.definition.registry import get_widget_types
    from superset.canvas.definition.schemas import empty_definition
    from superset.commands.canvas.importers.v1.utils import import_canvas

    # A markdown placement, which can sit inline on a canvas: an
    # echarts placement cannot, so it would refuse for that reason
    # alone and never exercise the placeholder props check.
    definition = empty_definition()
    definition["nodes"] = {
        "note": {
            "widgetType": "markdown",
            "schemaVersion": get_widget_types()["markdown"].schema_version,
            "props": {
                "content": 123,
                "dataBinding": {
                    "datasetUuid": str(uuid.uuid4()),
                    "metrics": ["count"],
                },
            },
        }
    }
    definition["root"]["children"] = ["note"]
    with pytest.raises(CanvasImportError, match="Cannot import canvas"):
        import_canvas(_canvas_config(definition), warnings=[])


def test_import_widget_binding_both_sources_unresolved_is_refused(
    bundle: dict[str, Any], session: Session, importer: MagicMock
) -> None:
    """A binding naming a dataset and a semantic view is refused.

    Neither UUID resolving here makes each reference a placeholder on
    its own, but together they are a dual-source binding, which the
    controls schema forbids: the missing-source excuse must not let
    both be stored.
    """
    from superset.canvas.definition.registry import get_widget_types
    from superset.commands.canvas.importers.v1.utils import import_widget

    with pytest.raises(CanvasImportError, match="Cannot import widget"):
        import_widget(
            {
                "uuid": str(uuid.uuid4()),
                "widget_type": "echarts",
                "schema_version": get_widget_types()["echarts"].schema_version,
                "name": "Dual source",
                "description": None,
                "props": {
                    "dataBinding": {
                        "datasetUuid": str(uuid.uuid4()),
                        "semanticViewUuid": str(uuid.uuid4()),
                        "metrics": ["count"],
                    }
                },
                "version": "1.0.0",
            },
            warnings=[],
        )


def test_import_widget_binding_resolved_dataset_and_missing_view_is_refused(
    bundle: dict[str, Any], session: Session, importer: MagicMock
) -> None:
    """One source resolving does not excuse the other naming a second.

    The dataset UUID resolves to a local dataset while the semantic
    view UUID resolves to nothing: storing ``{datasetId,
    semanticViewUuid}`` would still be a dual-source binding.
    """
    from superset.canvas.definition.registry import get_widget_types
    from superset.commands.canvas.importers.v1.utils import import_widget
    from superset.connectors.sqla.models import SqlaTable
    from superset.models.core import Database

    SqlaTable.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    dataset = SqlaTable(
        table_name="dual_source",
        database=Database(database_name="dual_source_db", sqlalchemy_uri="sqlite://"),
    )
    session.add(dataset)
    session.commit()

    with pytest.raises(CanvasImportError, match="Cannot import widget"):
        import_widget(
            {
                "uuid": str(uuid.uuid4()),
                "widget_type": "echarts",
                "schema_version": get_widget_types()["echarts"].schema_version,
                "name": "Dual source",
                "description": None,
                "props": {
                    "dataBinding": {
                        "datasetUuid": str(dataset.uuid),
                        "semanticViewUuid": str(uuid.uuid4()),
                        "metrics": ["count"],
                    }
                },
                "version": "1.0.0",
            },
            warnings=[],
        )


def test_import_canvas_inline_binding_both_sources_is_refused(
    bundle: dict[str, Any], session: Session, importer: MagicMock
) -> None:
    """The same dual-source refusal for an inline canvas placement."""
    from superset.canvas.definition.registry import get_widget_types
    from superset.canvas.definition.schemas import empty_definition
    from superset.commands.canvas.importers.v1.utils import import_canvas

    definition = empty_definition()
    definition["nodes"] = {
        "note": {
            "widgetType": "markdown",
            "schemaVersion": get_widget_types()["markdown"].schema_version,
            "props": {
                "content": "hi",
                "dataBinding": {
                    "datasetUuid": str(uuid.uuid4()),
                    "semanticViewUuid": str(uuid.uuid4()),
                    "metrics": ["count"],
                },
            },
        }
    }
    definition["root"]["children"] = ["note"]
    with pytest.raises(CanvasImportError, match="Cannot import canvas"):
        import_canvas(_canvas_config(definition), warnings=[])


def test_import_canvas_placing_dual_source_widget_is_refused(
    bundle: dict[str, Any], session: Session, importer: MagicMock
) -> None:
    """A saved widget binding both sources is not a placeholder either.

    One source resolved to a local id and the other kept as an
    unresolved UUID: placing that widget must refuse, not excuse
    the second source as a missing reference.
    """
    from superset.canvas.definition.schemas import empty_definition
    from superset.commands.canvas.importers.v1.utils import import_canvas
    from superset.widgets.models import Widget

    widget = Widget(
        widget_type="echarts",
        schema_version=1,
        name="Dual source",
        props={
            "dataBinding": {
                "datasetId": 424242,
                "semanticViewUuid": str(uuid.uuid4()),
                "metrics": ["count"],
            }
        },
        revision=1,
    )
    session.add(widget)
    session.commit()

    definition = empty_definition()
    definition["nodes"] = {"chart": {"widgetId": str(widget.uuid)}}
    definition["root"]["children"] = ["chart"]
    with pytest.raises(CanvasImportError, match="Cannot import canvas"):
        import_canvas(_canvas_config(definition), warnings=[])


def test_overwrite_import_publishes_canvas_changed(
    bundle: dict[str, Any],
    session: Session,
    importer: MagicMock,
    mocker: MockerFixture,
) -> None:
    """An overwrite import nudges open pages, like a draft commit does."""
    from superset.commands.canvas.importers.dispatcher import ImportCanvasesCommand

    publish = mocker.patch(
        "superset.commands.canvas.importers.v1.publish_canvas_changed"
    )
    ImportCanvasesCommand(bundle["contents"], overwrite=True).run()
    publish.assert_called_once_with(bundle["canvas"].id)


def test_failed_import_publishes_no_canvas_changed(
    bundle: dict[str, Any],
    session: Session,
    importer: MagicMock,
    mocker: MockerFixture,
) -> None:
    """The change notification waits for the import transaction to commit.

    A second canvas failing after the first was overwritten rolls the
    whole import back; open pages must not be told to refetch a canvas
    that never changed, as with a draft commit or a version restore.
    """
    from superset.commands.canvas.importers.dispatcher import ImportCanvasesCommand
    from superset.commands.exceptions import CommandException
    from superset.models.canvas import Canvas

    publish = mocker.patch(
        "superset.commands.canvas.importers.v1.publish_canvas_changed"
    )
    contents = dict(bundle["contents"])
    canvas_file = next(n for n in contents if n.startswith("canvases/"))
    payload = yaml.safe_load(contents[canvas_file])
    payload["title"] = "Exec overview v2"
    contents[canvas_file] = yaml.safe_dump(payload)
    # A second canvas reusing the slug fails after the overwrite above.
    clash = {**payload, "uuid": str(uuid.uuid4()), "title": "Clash"}
    contents["canvases/clash.yaml"] = yaml.safe_dump(clash)

    with pytest.raises(CommandException):
        ImportCanvasesCommand(contents, overwrite=True).run()
    publish.assert_not_called()
    session.expire_all()
    assert session.query(Canvas).one().title == "Exec overview"


def _assets_configs(bundle: dict[str, Any], *, with_canvas: bool) -> dict[str, Any]:
    configs = {
        name: yaml.safe_load(content)
        for name, content in bundle["contents"].items()
        if name.startswith("themes/")
        or (with_canvas and name.startswith(("canvases/", "widgets/")))
    }
    if with_canvas:
        widget_file = next(n for n in configs if n.startswith("widgets/"))
        canvas_file = next(n for n in configs if n.startswith("canvases/"))
        # A chart widget travelling in the bundle, under its own UUID:
        # reusing the stored markdown widget's UUID would be a type
        # change on overwrite, which import refuses.
        widget_uuid = str(uuid.uuid4())
        configs[widget_file].update(
            uuid=widget_uuid, widget_type="chart", props={"chartId": 999999}
        )
        configs[canvas_file]["definition"]["nodes"]["intro"]["widgetId"] = widget_uuid
    configs["dashboards/themed.yaml"] = {
        "dashboard_title": "Themed",
        "description": None,
        "css": "",
        "slug": None,
        "uuid": str(uuid.uuid4()),
        "position": {},
        "metadata": {},
        "theme_uuid": str(bundle["theme"].uuid),
        "version": "1.0.0",
    }
    return configs


def test_assets_import_applies_theme_to_dashboard_without_canvas(
    bundle: dict[str, Any],
    session: Session,
    importer: MagicMock,
    mocker: MockerFixture,
) -> None:
    """A theme in an assets bundle reaches its dashboard, canvas or not."""
    from superset.commands.importers.v1.assets import ImportAssetsCommand
    from superset.models.dashboard import Dashboard

    mocker.patch(
        "superset.commands.importers.v1.assets.security_manager.can_access",
        return_value=True,
    )
    ImportAssetsCommand._import(_assets_configs(bundle, with_canvas=False))  # noqa: SLF001
    session.commit()
    dashboard = session.query(Dashboard).one()
    assert dashboard.theme_id == bundle["theme"].id


def test_assets_import_with_deleted_chart_canvas_still_imports_dashboard(
    bundle: dict[str, Any],
    session: Session,
    importer: MagicMock,
    mocker: MockerFixture,
) -> None:
    """One canvas with a deleted chart does not block the whole bundle."""
    from superset.commands.importers.v1.assets import ImportAssetsCommand
    from superset.models.canvas import Canvas
    from superset.models.dashboard import Dashboard

    mocker.patch(
        "superset.commands.importers.v1.assets.security_manager.can_access",
        return_value=True,
    )
    warnings: list[str] = []
    ImportAssetsCommand._import(  # noqa: SLF001
        _assets_configs(bundle, with_canvas=True), warnings=warnings
    )
    session.commit()
    dashboard = session.query(Dashboard).one()
    assert dashboard.theme_id == bundle["theme"].id
    assert session.query(Canvas).one()
    from superset.widgets.models import Widget

    chart_widget = session.query(Widget).filter_by(widget_type="chart").one()
    assert "chartId" not in chart_widget.props
    assert any("999999" in warning for warning in warnings)


def test_assets_import_with_deleted_widget_canvas_still_imports_dashboard(
    bundle: dict[str, Any],
    session: Session,
    importer: MagicMock,
    mocker: MockerFixture,
) -> None:
    """One canvas placing a deleted widget does not block the bundle."""
    from superset.commands.importers.v1.assets import ImportAssetsCommand
    from superset.models.canvas import Canvas
    from superset.models.dashboard import Dashboard

    mocker.patch(
        "superset.commands.importers.v1.assets.security_manager.can_access",
        return_value=True,
    )
    configs = _assets_configs(bundle, with_canvas=True)
    canvas_file = next(n for n in configs if n.startswith("canvases/"))
    deleted_widget_id = str(uuid.uuid4())
    configs[canvas_file]["definition"]["nodes"]["intro"]["widgetId"] = deleted_widget_id
    warnings: list[str] = []
    ImportAssetsCommand._import(configs, warnings=warnings)  # noqa: SLF001
    session.commit()
    dashboard = session.query(Dashboard).one()
    assert dashboard.theme_id == bundle["theme"].id
    canvas = session.query(Canvas).one()
    definition = json.loads(canvas.definition)
    assert definition["nodes"]["intro"]["widgetId"] == deleted_widget_id
    assert any(
        deleted_widget_id in warning and "placeholder" in warning
        for warning in warnings
    )


def test_assets_import_publishes_only_after_commit(
    bundle: dict[str, Any], mocker: MockerFixture
) -> None:
    """Assets import notifies overwritten canvases after committing.

    A failure inside the import transaction publishes nothing, even
    if a canvas was already overwritten before the failure.
    """
    from superset.commands.importers.v1.assets import ImportAssetsCommand

    publish = mocker.patch(
        "superset.commands.importers.v1.assets.publish_canvas_changed"
    )
    command = ImportAssetsCommand({})
    mocker.patch.object(command, "validate", return_value=({}, []))

    def overwrite_then_fail(*args: Any, **kwargs: Any) -> None:
        kwargs["changed_canvas_ids"].append(7)
        raise RuntimeError("later asset failed")

    mocker.patch.object(ImportAssetsCommand, "_import", side_effect=overwrite_then_fail)
    with pytest.raises(Exception, match="later asset failed|Import failed"):
        command.run()
    publish.assert_not_called()

    def overwrite(*args: Any, **kwargs: Any) -> None:
        kwargs["changed_canvas_ids"].append(7)

    mocker.patch.object(ImportAssetsCommand, "_import", side_effect=overwrite)
    command.run()
    publish.assert_called_once_with(7)


@pytest.mark.parametrize(
    "widget_type,props",
    [
        ("echarts", {"dataBinding": {"metrics": ["count"]}}),
        ("metric-tile", {"dataBinding": {"metrics": ["count"]}}),
        ("ag-grid-table", {"dataBinding": {"metrics": ["count"]}}),
        ("filter.select", {"column": "country"}),
        ("filter.time_range", {"column": "ds"}),
        (
            "markdown",
            {"content": "hi", "dataBinding": {"metrics": ["count"]}},
        ),
    ],
)
def test_import_widget_with_missing_dataset_keeps_placeholder(
    bundle: dict[str, Any],
    session: Session,
    importer: MagicMock,
    widget_type: str,
    props: dict[str, Any],
) -> None:
    """A valid widget whose dataset is gone imports as a placeholder.

    Save a widget, delete its dataset, export, import: the dataset
    reference cannot resolve, and the controls schema's complaint
    about the missing source -- which lands on the binding, the props
    or the column, not on the reference key itself -- must not refuse
    the import. Only the missing dataset is excused; the rest of the
    props were valid as saved.
    """
    from superset.canvas.definition.registry import get_widget_types
    from superset.commands.canvas.importers.v1.utils import import_widget

    dataset_uuid = str(uuid.uuid4())
    if "dataBinding" in props:
        props["dataBinding"]["datasetUuid"] = dataset_uuid
    else:
        props["datasetUuid"] = dataset_uuid
    warnings: list[str] = []
    widget = import_widget(
        {
            "uuid": str(uuid.uuid4()),
            "widget_type": widget_type,
            "schema_version": get_widget_types()[widget_type].schema_version,
            "name": "Missing dataset",
            "description": None,
            "props": props,
            "version": "1.0.0",
        },
        warnings=warnings,
    )
    session.commit()
    assert dataset_uuid in json.dumps(widget.props)
    assert any(dataset_uuid in warning for warning in warnings)


def test_import_canvas_inline_missing_dataset_keeps_placeholder(
    bundle: dict[str, Any], session: Session, importer: MagicMock
) -> None:
    """The same missing-dataset placeholder for an inline placement."""
    from superset.canvas.definition.registry import get_widget_types
    from superset.canvas.definition.schemas import empty_definition
    from superset.commands.canvas.importers.v1.utils import import_canvas

    dataset_uuid = str(uuid.uuid4())
    definition = empty_definition()
    definition["nodes"] = {
        "filter": {
            "widgetType": "markdown",
            "schemaVersion": get_widget_types()["markdown"].schema_version,
            "props": {
                "content": "hi",
                "dataBinding": {"datasetUuid": dataset_uuid, "metrics": ["count"]},
            },
        }
    }
    definition["root"]["children"] = ["filter"]
    warnings: list[str] = []
    canvas = import_canvas(_canvas_config(definition), warnings=warnings)
    session.commit()
    stored = json.loads(canvas.definition)
    assert (
        stored["nodes"]["filter"]["props"]["dataBinding"]["datasetUuid"] == dataset_uuid
    )
    assert any(dataset_uuid in warning for warning in warnings)


def test_import_widget_with_malformed_chart_uuid_keeps_placeholder(
    bundle: dict[str, Any], session: Session, importer: MagicMock
) -> None:
    """A malformed chart UUID is a placeholder, not a failed import."""
    from superset.commands.canvas.importers.v1.utils import import_widget

    warnings: list[str] = []
    widget = import_widget(
        {
            "uuid": str(uuid.uuid4()),
            "widget_type": "chart",
            "schema_version": 1,
            "name": "Revenue",
            "description": None,
            "props": {"chartUuid": "not-a-uuid"},
            "version": "1.0.0",
        },
        warnings=warnings,
    )
    session.commit()
    assert widget.props == {"chartUuid": "not-a-uuid"}
    assert any("not-a-uuid" in warning for warning in warnings)


def test_dropped_chart_placeholder_reimports(
    bundle: dict[str, Any], session: Session, importer: MagicMock
) -> None:
    """A placeholder whose chartId was dropped re-exports and re-imports.

    The dropped id leaves a null ``chartUuid`` marker, so the exported
    props still say the chart is unresolved instead of failing the
    controls schema's required ``chartId`` on the next import.
    """
    from superset.canvas.definition.schemas import empty_definition
    from superset.commands.canvas.importers.v1.utils import (
        import_canvas,
        import_widget,
    )

    def chart_config(props: dict[str, Any]) -> dict[str, Any]:
        return {
            "uuid": str(uuid.uuid4()),
            "widget_type": "chart",
            "schema_version": 1,
            "name": "Revenue",
            "description": None,
            "props": props,
            "version": "1.0.0",
        }

    widget = import_widget(chart_config({"chartId": 999999}), warnings=[])
    session.commit()
    assert widget.props == {"chartUuid": None}
    # Re-export carries the marker; re-import keeps the placeholder.
    warnings: list[str] = []
    again = import_widget(chart_config(dict(widget.props)), warnings=warnings)
    session.commit()
    assert again.props == {"chartUuid": None}
    assert any("placeholder" in warning for warning in warnings)

    definition = empty_definition()
    definition["nodes"] = {
        "filter": {
            "widgetType": "markdown",
            "schemaVersion": 1,
            "props": {
                "content": "hi",
                "dataBinding": {"datasetId": 999999, "metrics": ["count"]},
            },
        }
    }
    definition["root"]["children"] = ["filter"]
    canvas = import_canvas(_canvas_config(definition), warnings=[])
    session.commit()
    exported = json.loads(canvas.definition)
    assert exported["nodes"]["filter"]["props"]["dataBinding"] == {
        "metrics": ["count"],
        "datasetUuid": None,
    }
    reimported = import_canvas(_canvas_config(exported), warnings=[])
    session.commit()
    assert json.loads(reimported.definition)["nodes"]["filter"]["props"][
        "dataBinding"
    ] == {"metrics": ["count"], "datasetUuid": None}


def test_unreadable_chart_not_excused_by_missing_dataset(
    bundle: dict[str, Any],
    session: Session,
    importer: MagicMock,
    mocker: MockerFixture,
) -> None:
    """A resolved but unreadable chart still refuses the import.

    The placeholder excuse covers only the reference that could not
    be resolved: a chart node whose ``chartUuid`` resolves to a chart
    the importer cannot read must not slip through because its
    ``datasetUuid`` is missing.
    """
    from superset.canvas.definition.schemas import empty_definition
    from superset.commands.canvas.importers.v1.utils import (
        import_canvas,
        import_widget,
    )
    from superset.models.slice import Slice

    chart = Slice(
        datasource_id=1,
        datasource_type="table",
        datasource_name="t",
        slice_name="Secret",
        viz_type="table",
    )
    session.add(chart)
    session.commit()
    mocker.patch(
        "superset.widgets.builtin.security_manager.can_access_chart",
        return_value=False,
    )
    props = {"chartUuid": str(chart.uuid), "datasetUuid": str(uuid.uuid4())}
    with pytest.raises(CanvasImportError, match="unknown chart"):
        import_widget(
            {
                "uuid": str(uuid.uuid4()),
                "widget_type": "chart",
                "schema_version": 1,
                "name": "Secret",
                "description": None,
                "props": dict(props),
                "version": "1.0.0",
            },
            warnings=[],
        )

    definition = empty_definition()
    definition["nodes"] = {
        "chart": {"widgetType": "chart", "schemaVersion": 1, "props": dict(props)}
    }
    definition["root"]["children"] = ["chart"]
    with pytest.raises(CanvasImportError, match="unknown chart"):
        import_canvas(_canvas_config(definition), warnings=[])


def test_overwrite_reuses_widget_importer_cannot_edit(
    bundle: dict[str, Any],
    session: Session,
    importer: MagicMock,
    mocker: MockerFixture,
) -> None:
    """A view-only placed widget does not block a canvas overwrite.

    The widget travels as the canvas's dependency, like its charts:
    an importer who can view but not edit it reuses the stored widget
    unchanged instead of failing the whole overwrite.
    """
    from superset.commands.canvas.importers.v1.utils import import_widget

    mocker.patch(
        "superset.commands.canvas.importers.v1.utils.security_manager.is_admin",
        return_value=False,
    )
    mocker.patch(
        "superset.commands.canvas.importers.v1.utils.security_manager.is_editor",
        return_value=False,
    )
    mocker.patch(
        "superset.commands.canvas.importers.v1.utils.get_user",
        return_value=object(),
    )
    warnings: list[str] = []
    widget = import_widget(
        {
            "uuid": str(bundle["widget"].uuid),
            "widget_type": "markdown",
            "schema_version": 1,
            "name": "Renamed elsewhere",
            "description": None,
            "props": {"content": "Changed"},
            "version": "1.0.0",
        },
        overwrite=True,
        warnings=warnings,
    )
    assert widget.id == bundle["widget"].id
    assert widget.name == "Intro"
    assert widget.props == {"content": "Hello"}
    assert any("kept as stored" in warning for warning in warnings)


def test_overwrite_import_locks_canvas_row(
    bundle: dict[str, Any],
    session: Session,
    importer: MagicMock,
    mocker: MockerFixture,
) -> None:
    """An overwrite holds the canvas row lock, like a draft commit."""
    from superset.commands.canvas.importers.dispatcher import ImportCanvasesCommand
    from superset.daos.canvas import CanvasDAO

    lock = mocker.patch.object(CanvasDAO, "lock", wraps=CanvasDAO.lock)
    ImportCanvasesCommand(bundle["contents"], overwrite=True).run()
    lock.assert_called_once_with(bundle["canvas"].id)


def test_import_sets_default_viewers(
    bundle: dict[str, Any],
    session: Session,
    importer: MagicMock,
    mocker: MockerFixture,
) -> None:
    """Default viewers land on a new canvas and widget, not just editors."""
    from superset.commands.canvas.importers.v1.utils import (
        import_canvas,
        import_widget,
    )
    from superset.subjects.models import Subject

    editor = Subject(id=101, label="editor", type=1)
    viewer = Subject(id=102, label="viewer", type=1)
    session.add_all([editor, viewer])
    session.commit()
    mocker.patch(
        "superset.commands.canvas.importers.v1.utils.populate_subjects",
        side_effect=lambda properties, exceptions: properties.update(
            editors=[editor], viewers=[viewer]
        ),
    )

    widget = import_widget(
        {
            "uuid": str(uuid.uuid4()),
            "widget_type": "markdown",
            "schema_version": 1,
            "name": "Intro",
            "description": None,
            "props": {"content": "Hello"},
            "version": "1.0.0",
        },
        warnings=[],
    )
    assert [s.id for s in widget.editors] == [101]
    assert [s.id for s in widget.viewers] == [102]

    from superset.canvas.definition.schemas import empty_definition

    definition = empty_definition()
    canvas = import_canvas(_canvas_config(definition), warnings=[])
    session.commit()
    assert [s.id for s in canvas.editors] == [101]
    assert [s.id for s in canvas.viewers] == [102]


def test_assets_import_with_missing_dataset_canvas_still_imports_dashboard(
    bundle: dict[str, Any],
    session: Session,
    importer: MagicMock,
    mocker: MockerFixture,
) -> None:
    """A canvas widget whose dataset is gone does not block the bundle."""
    from superset.canvas.definition.registry import get_widget_types
    from superset.commands.importers.v1.assets import ImportAssetsCommand
    from superset.models.canvas import Canvas
    from superset.models.dashboard import Dashboard
    from superset.widgets.models import Widget

    mocker.patch(
        "superset.commands.importers.v1.assets.security_manager.can_access",
        return_value=True,
    )
    configs = _assets_configs(bundle, with_canvas=True)
    widget_file = next(n for n in configs if n.startswith("widgets/"))
    dataset_uuid = str(uuid.uuid4())
    configs[widget_file].update(
        widget_type="echarts",
        schema_version=get_widget_types()["echarts"].schema_version,
        props={"dataBinding": {"datasetUuid": dataset_uuid, "metrics": ["count"]}},
    )
    warnings: list[str] = []
    ImportAssetsCommand._import(configs, warnings=warnings)  # noqa: SLF001
    session.commit()
    dashboard = session.query(Dashboard).one()
    assert dashboard.theme_id == bundle["theme"].id
    assert session.query(Canvas).one()
    echarts_widget = session.query(Widget).filter_by(widget_type="echarts").one()
    assert dataset_uuid in json.dumps(echarts_widget.props)
    assert any(dataset_uuid in warning for warning in warnings)


def test_reference_rewrite_normalises_float_ids() -> None:
    """YAML ``42.0`` is chart 42: export and import treat it as the id.

    A float id left as written would slip past every access check on
    import (they look for ints) and name a local chart the importer
    may not read, instead of becoming a placeholder like ``42`` does.
    """
    props: dict[str, Any] = {
        "chartId": 42.0,
        "dataBinding": {"datasetId": 12.0},
        "echartsOptions": {"series": [{"datasetId": 42.0}]},
    }
    assert referenced_ids(props) == {
        "chart": {42},
        "dataset": {12},
        "semantic_view": set(),
    }
    rewrite_ids_to_uuids(
        props, {"chart": {42: "chart-uuid"}, "dataset": {12: "dataset-uuid"}}
    )
    assert props == {
        "chartUuid": "chart-uuid",
        "dataBinding": {"datasetUuid": "dataset-uuid"},
        "echartsOptions": {"series": [{"datasetId": 42.0}]},
    }
    # On import a float local id is dropped as a placeholder, like an
    # int one, and warned about -- never kept naming a local asset.
    imported: dict[str, Any] = {"chartId": 42.0, "dataBinding": {"datasetId": 12.5}}
    warnings = rewrite_uuids_to_ids(imported, {"chart": {}, "dataset": {}})
    assert imported == {
        "chartUuid": None,
        "dataBinding": {"datasetUuid": None},
    }
    assert len(warnings) == 2
    assert all("placeholder" in warning for warning in warnings)


def test_import_canvas_missing_theme_warns_and_imports_without_it(
    bundle: dict[str, Any],
    session: Session,
    importer: MagicMock,
) -> None:
    """A theme neither in the bundle nor here does not refuse the canvas.

    Dashboard import falls back to no theme in this case; a sparse
    canvas bundle (theme file omitted) lands the same way, warned.
    """
    from superset.canvas.definition.schemas import empty_definition
    from superset.commands.canvas.importers.v1.utils import import_canvas

    theme_uuid = str(uuid.uuid4())
    warnings: list[str] = []
    canvas = import_canvas(
        _canvas_config(empty_definition(), theme_uuid=theme_uuid),
        warnings=warnings,
    )
    session.commit()
    assert canvas.theme_id is None
    assert any(theme_uuid in warning for warning in warnings)


def test_import_canvas_placeholder_unsupported_schema_version_refused(
    bundle: dict[str, Any],
    session: Session,
    importer: MagicMock,
) -> None:
    """A placeholder placement still has its schemaVersion checked.

    The unresolved chart excuses the missing-reference error, not a
    widget schema version this environment does not support.
    """
    from superset.canvas.definition.schemas import empty_definition
    from superset.commands.canvas.importers.v1.utils import import_canvas

    definition = empty_definition()
    definition["nodes"] = {
        "chart": {
            "widgetType": "chart",
            "schemaVersion": 999,
            "props": {"chartUuid": str(uuid.uuid4())},
        }
    }
    definition["root"]["children"] = ["chart"]
    with pytest.raises(CanvasImportError, match="schemaVersion"):
        import_canvas(_canvas_config(definition), warnings=[])


def test_overwrite_import_locks_widget_row(
    bundle: dict[str, Any],
    session: Session,
    importer: MagicMock,
    mocker: MockerFixture,
) -> None:
    """An overwrite holds the widget row lock, like the canvas row's."""
    from superset.commands.canvas.importers.v1.utils import import_widget
    from superset.daos.widget import WidgetDAO

    lock = mocker.patch.object(WidgetDAO, "lock", wraps=WidgetDAO.lock)
    import_widget(
        {
            "uuid": str(bundle["widget"].uuid),
            "widget_type": "markdown",
            "schema_version": 1,
            "name": "Intro",
            "description": None,
            "props": {"content": "Hello"},
            "version": "1.0.0",
        },
        overwrite=True,
        warnings=[],
    )
    lock.assert_called_once_with(bundle["widget"].id)


def test_import_refuses_when_subjects_cannot_be_populated(
    bundle: dict[str, Any],
    session: Session,
    importer: MagicMock,
    mocker: MockerFixture,
) -> None:
    """Editors/viewers that cannot be populated refuse the import.

    populate_subjects reports through its exceptions list (viewers
    disabled, say); importing anyway would land a widget whose
    sharing silently differs from what the importer asked for.
    """
    from marshmallow import ValidationError

    from superset.commands.canvas.importers.v1.utils import import_widget

    mocker.patch(
        "superset.commands.canvas.importers.v1.utils.populate_subjects",
        side_effect=lambda properties, exceptions: exceptions.append(
            ValidationError("viewers are disabled")
        ),
    )
    with pytest.raises(CanvasImportError, match="viewers are disabled"):
        import_widget(
            {
                "uuid": str(uuid.uuid4()),
                "widget_type": "markdown",
                "schema_version": 1,
                "name": "Intro",
                "description": None,
                "props": {"content": "Hello"},
                "version": "1.0.0",
            },
            warnings=[],
        )


def test_import_canvas_inline_null_source_ids_refused(
    bundle: dict[str, Any], session: Session, importer: MagicMock
) -> None:
    """Null source ids name no source, so they are not a placeholder.

    A binding stored with both ids null is the same invalid binding
    as one with no ids at all: the null keys must not mark the node
    as an unresolved-reference placeholder and excuse the props
    check, or it imports with no warning where the keyless form is
    refused.
    """
    from superset.canvas.definition.registry import get_widget_types
    from superset.canvas.definition.schemas import empty_definition
    from superset.commands.canvas.importers.v1.utils import import_canvas

    definition = empty_definition()
    definition["nodes"] = {
        "filter": {
            "widgetType": "markdown",
            "schemaVersion": get_widget_types()["markdown"].schema_version,
            "props": {
                "content": "hi",
                "dataBinding": {
                    "datasetId": None,
                    "semanticViewId": None,
                    "metrics": ["count"],
                },
            },
        }
    }
    definition["root"]["children"] = ["filter"]
    with pytest.raises(CanvasImportError, match="exactly one"):
        import_canvas(_canvas_config(definition), warnings=[])


def test_overwrite_import_refuses_widget_type_change(
    bundle: dict[str, Any], session: Session, importer: MagicMock
) -> None:
    """Overwrite import must not change a saved widget's type.

    The widget API never changes a saved widget's type; an overwrite
    that did would leave every canvas placing it by id holding the
    new type (an echarts node inside a filter bar, say) with no
    check on those canvases. Refuse, leaving the stored widget as
    it was.
    """
    from superset.commands.canvas.importers.v1.utils import import_widget

    with pytest.raises(CanvasImportError, match="type"):
        import_widget(
            {
                "uuid": str(bundle["widget"].uuid),
                "widget_type": "chart",
                "schema_version": 1,
                "name": "Intro",
                "description": None,
                "props": {"chartId": 1},
                "version": "1.0.0",
            },
            overwrite=True,
            warnings=[],
        )
    session.refresh(bundle["widget"])
    assert bundle["widget"].widget_type == "markdown"
    assert bundle["widget"].props == {"content": "Hello"}


def test_import_endpoint_reads_ssh_private_key_passwords_field(
    bundle: dict[str, Any],
    session: Session,
    client: Any,
    full_api_access: None,
    importer: MagicMock,
    mocker: MockerFixture,
) -> None:
    """The import endpoint reads the modal's SSH password field name.

    The import modal and every other import endpoint send
    ``ssh_tunnel_private_key_passwords``; reading any other name
    silently drops the passphrase of a bundle database whose SSH
    key needs one.
    """
    import io
    import zipfile

    command = mocker.patch("superset.canvas.api.ImportCanvasesCommand")
    command.return_value.warnings = []
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        for name, content in bundle["contents"].items():
            archive.writestr(f"canvas_export/{name}", content)
    buf.seek(0)
    response = client.post(
        "/api/v1/canvas/import/",
        data={
            "formData": (buf, "canvas_export.zip"),
            "ssh_tunnel_private_key_passwords": '{"databases/db.yaml": "secret"}',
        },
        content_type="multipart/form-data",
    )
    assert response.status_code == 200
    assert command.call_args.kwargs["ssh_tunnel_priv_key_passwords"] == {
        "databases/db.yaml": "secret"
    }
