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
"""Tests for the saved widget commands, using real database rows."""

from collections.abc import Iterator
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel
from pytest_mock import MockerFixture
from sqlalchemy import create_engine, event, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm.session import Session
from superset_core.widgets import Widget as WidgetType, widget, WidgetBehavior

from superset.commands.widget.create import CreateWidgetCommand
from superset.commands.widget.delete import DeleteWidgetCommand
from superset.commands.widget.exceptions import (
    WidgetForbiddenError,
    WidgetInvalidError,
    WidgetNotFoundError,
    WidgetRevisionConflictError,
)
from superset.commands.widget.update import UpdateWidgetCommand
from superset.utils.core import override_user
from superset.widgets.models import Widget
from superset.widgets.registry import registry
from tests.unit_tests.widgets.fixtures import MakeUser, MakeWidget

# A metric tile: saved widgets can't be of a structural type, such as markdown.
TILE = {"dataBinding": {"datasetId": 1, "metrics": ["count"]}}
STRUCTURAL_TYPES = ["markdown", "group", "tabs", "tab", "filter.bar"]


def structural_error(widget_type: str) -> dict[str, Any]:
    return {
        "widget_type": {
            "/widgetType": [
                f"{widget_type!r} is a structural widget type, which a canvas "
                "stores on its placement, not as a saved widget"
            ]
        }
    }


@pytest.fixture
def session_engine(tmp_path: Path) -> Engine:
    """
    Back this module's ``session`` with a file database, so a second connection
    can commit independently and simulate a concurrent writer.
    """
    return create_engine(f"sqlite:///{tmp_path / 'widgets.db'}")


@pytest.fixture
def readable_datasets(mocker: MockerFixture) -> None:
    """The user may read every dataset a widget binds."""
    mocker.patch("superset.widgets.validation.unreadable_datasets", return_value=set())


def test_create_defaults_editors_to_the_creator(
    tables: Session, make_user: MakeUser, readable_datasets: None
) -> None:
    alice_user, alice = make_user("alice", "Gamma")
    tables.commit()

    with override_user(alice_user):
        widget = CreateWidgetCommand(
            {"widget_type": "metric-tile", "name": "Revenue", "props": TILE}
        ).run()

    assert widget.uuid is not None
    assert widget.revision == 1
    assert widget.schema_version == registry["metric-tile"].schema_version
    assert widget.props == TILE
    assert widget.editors == [alice]


@pytest.mark.parametrize("widget_type", STRUCTURAL_TYPES)
def test_create_refuses_a_structural_widget_type(
    tables: Session, make_user: MakeUser, widget_type: str
) -> None:
    alice_user, _ = make_user("alice", "Gamma")
    tables.commit()

    with override_user(alice_user):
        with pytest.raises(WidgetInvalidError) as excinfo:
            CreateWidgetCommand(
                {"widget_type": widget_type, "name": "Notes", "props": {}}
            ).run()

    assert excinfo.value.normalized_messages() == structural_error(widget_type)
    assert tables.query(Widget).count() == 0


class PanelControls(BaseModel):
    title: str = ""


@pytest.fixture
def structural_extension_type() -> Iterator[str]:
    """An extension's container type, registered through the real decorator."""
    widget_type = "extensions.acme.layout.panel"

    class Panel(WidgetType):
        controls_class = PanelControls
        behavior = WidgetBehavior(container=True, structural=True)

    widget(widget_type=widget_type, name="Panel", description="A panel")(Panel)
    yield widget_type
    registry.pop(widget_type, None)


def test_create_refuses_an_extension_type_that_is_structural(
    tables: Session, make_user: MakeUser, structural_extension_type: str
) -> None:
    alice_user, _ = make_user("alice", "Gamma")
    tables.commit()

    with override_user(alice_user):
        with pytest.raises(WidgetInvalidError) as excinfo:
            CreateWidgetCommand(
                {
                    "widget_type": structural_extension_type,
                    "name": "Totals",
                    "props": {"title": "Totals"},
                }
            ).run()

    assert excinfo.value.normalized_messages() == structural_error(
        structural_extension_type
    )
    assert tables.query(Widget).count() == 0


def test_update_renames_a_widget_whose_type_is_no_longer_registered(
    tables: Session, make_user: MakeUser, make_widget: MakeWidget
) -> None:
    alice_user, alice = make_user("alice", "Gamma")
    # Its extension is gone, so its type is no longer registered.
    orphan = make_widget(
        "Orphan", editors=[alice], widget_type="extensions.gone.kpi.kpi", props={}
    )
    tables.commit()

    with override_user(alice_user):
        renamed = UpdateWidgetCommand(str(orphan.uuid), {"name": "Renamed"}).run()

    assert renamed.name == "Renamed"


@pytest.mark.parametrize("widget_type", STRUCTURAL_TYPES)
def test_update_still_renames_describes_and_shares_a_structural_widget(
    tables: Session, make_user: MakeUser, make_widget: MakeWidget, widget_type: str
) -> None:
    """One saved before the widget API refused structural types can still be
    managed there: nothing on a canvas changes its sharing after creation.
    Sending back the content it holds is no change to it."""
    alice_user, alice = make_user("alice", "Gamma")
    _, bob = make_user("bob", "Gamma")
    # The database can hold one that the API wouldn't create.
    widget = make_widget(
        "Notes", editors=[alice], viewers=[bob], widget_type=widget_type
    )
    tables.commit()
    props, version = deepcopy(widget.props), widget.schema_version

    with override_user(alice_user):
        updated = UpdateWidgetCommand(
            str(widget.uuid),
            {
                "name": "Renamed",
                "description": "Kept for the canvases that place it",
                "editors": [alice.id, bob.id],
                "viewers": [],
                "props": props,
                "schema_version": version,
            },
        ).run()

    assert (updated.name, updated.description, updated.revision) == (
        "Renamed",
        "Kept for the canvases that place it",
        2,
    )
    assert {subject.id for subject in updated.editors} == {alice.id, bob.id}
    assert updated.viewers == []
    assert (updated.props, updated.schema_version) == (props, version)


@pytest.mark.parametrize(
    ("change", "pointer"),
    [
        ({"props": {"content": "Changed"}}, "/props"),
        ({"schema_version": 2}, "/schemaVersion"),
    ],
    ids=["props", "schema_version"],
)
def test_update_refuses_new_content_for_a_structural_widget(
    tables: Session,
    make_user: MakeUser,
    make_widget: MakeWidget,
    change: dict[str, Any],
    pointer: str,
) -> None:
    alice_user, alice = make_user("alice", "Gamma")
    widget = make_widget(
        "Notes",
        editors=[alice],
        widget_type="markdown",
        props={"content": "Hi"},
        schema_version=1,
    )
    tables.commit()

    with override_user(alice_user):
        with pytest.raises(WidgetInvalidError) as excinfo:
            UpdateWidgetCommand(str(widget.uuid), {"name": "Renamed", **change}).run()

    assert excinfo.value.normalized_messages() == {
        "props": {
            pointer: [
                "'markdown' is a structural widget type, which a canvas stores on "
                "its placement: the widget API changes only its name, description "
                "and sharing"
            ]
        }
    }
    tables.refresh(widget)
    assert (widget.name, widget.props, widget.revision) == (
        "Notes",
        {"content": "Hi"},
        1,
    )


@pytest.mark.parametrize(
    "data,field",
    [
        ({"widget_type": "no-such-widget", "props": {}}, "widget_type"),
        # The metric tile controls require ``dataBinding``.
        ({"widget_type": "metric-tile", "props": {}}, "props"),
        # Newer than the widget supports.
        ({"widget_type": "metric-tile", "props": TILE, "schema_version": 9}, "props"),
    ],
)
def test_create_refuses_what_a_canvas_would_refuse(
    tables: Session, make_user: MakeUser, data: dict[str, Any], field: str
) -> None:
    alice_user, _ = make_user("alice", "Gamma")
    tables.commit()

    with override_user(alice_user):
        with pytest.raises(WidgetInvalidError) as excinfo:
            CreateWidgetCommand({"name": "Notes", "schema_version": 1, **data}).run()

    assert field in excinfo.value.normalized_messages()
    assert tables.query(Widget).count() == 0


def test_update_refuses_props_a_canvas_would_refuse(
    tables: Session,
    make_user: MakeUser,
    make_widget: MakeWidget,
    readable_datasets: None,
) -> None:
    alice_user, alice = make_user("alice", "Gamma")
    widget = make_widget(
        "Revenue", editors=[alice], widget_type="metric-tile", props=TILE
    )
    tables.commit()

    with override_user(alice_user):
        with pytest.raises(WidgetInvalidError) as excinfo:
            UpdateWidgetCommand(
                str(widget.uuid), {"props": {**TILE, "decimals": 99}}
            ).run()

    assert list(excinfo.value.normalized_messages()["props"]) == ["/props/decimals"]
    tables.refresh(widget)
    assert (widget.props, widget.revision) == (TILE, 1)


def test_update_bumps_the_revision(
    tables: Session, make_user: MakeUser, make_widget: MakeWidget
) -> None:
    alice_user, alice = make_user("alice", "Gamma")
    widget = make_widget("Notes", editors=[alice])
    tables.commit()

    with override_user(alice_user):
        updated = UpdateWidgetCommand(
            str(widget.uuid), {"name": "Renamed"}, expected_revision=1
        ).run()

    assert updated.name == "Renamed"
    assert updated.revision == 2


def test_update_rejects_a_stale_expected_revision(
    tables: Session, make_user: MakeUser, make_widget: MakeWidget
) -> None:
    alice_user, alice = make_user("alice", "Gamma")
    widget = make_widget("Notes", editors=[alice])
    tables.commit()

    with override_user(alice_user):
        UpdateWidgetCommand(str(widget.uuid), {"name": "First"}).run()
        with pytest.raises(WidgetRevisionConflictError) as excinfo:
            UpdateWidgetCommand(
                str(widget.uuid), {"name": "Second"}, expected_revision=1
            ).run()

    assert excinfo.value.current_revision == 2
    assert tables.get(Widget, widget.id).name == "First"


def test_update_detects_a_concurrent_write(
    tables: Session,
    session_engine: Engine,
    make_user: MakeUser,
    make_widget: MakeWidget,
) -> None:
    alice_user, alice = make_user("alice", "Gamma")
    widget = make_widget("Notes", editors=[alice])
    tables.commit()

    # Another writer commits after the command has read the widget at revision
    # 1, but before the command writes it back.
    @event.listens_for(tables, "before_flush", once=True)
    def _concurrent_write(*args: Any) -> None:
        with session_engine.begin() as other_writer:
            other_writer.execute(
                update(Widget.__table__)
                .where(Widget.__table__.c.id == widget.id)
                .values(name="Concurrent", revision=2)
            )

    with override_user(alice_user):
        with pytest.raises(WidgetRevisionConflictError) as excinfo:
            UpdateWidgetCommand(str(widget.uuid), {"name": "Mine"}).run()

    assert excinfo.value.current_revision == 2
    tables.expire_all()
    assert tables.get(Widget, widget.id).name == "Concurrent"


def test_non_editors_cannot_update_or_delete(
    tables: Session, make_user: MakeUser, make_widget: MakeWidget
) -> None:
    _, alice = make_user("alice", "Gamma")
    bob_user, bob = make_user("bob", "Gamma")
    widget = make_widget("Notes", editors=[alice], viewers=[bob])
    tables.commit()

    with override_user(bob_user):
        with pytest.raises(WidgetForbiddenError):
            UpdateWidgetCommand(str(widget.uuid), {"name": "Mine"}).run()
        with pytest.raises(WidgetForbiddenError):
            DeleteWidgetCommand(str(widget.uuid)).run()


def test_unreadable_widgets_are_not_found(
    tables: Session, make_user: MakeUser, make_widget: MakeWidget
) -> None:
    _, alice = make_user("alice", "Gamma")
    carol_user, _ = make_user("carol", "Gamma")
    widget = make_widget("Notes", editors=[alice])
    tables.commit()

    with override_user(carol_user):
        with pytest.raises(WidgetNotFoundError):
            UpdateWidgetCommand(str(widget.uuid), {"name": "Mine"}).run()


def test_delete_removes_the_widget(
    tables: Session, make_user: MakeUser, make_widget: MakeWidget
) -> None:
    alice_user, alice = make_user("alice", "Gamma")
    widget = make_widget("Notes", editors=[alice])
    tables.commit()

    with override_user(alice_user):
        DeleteWidgetCommand(str(widget.uuid)).run()

    assert tables.query(Widget).count() == 0


BOUND = {"datasetId": 999, "metrics": ["count"]}


def test_create_refuses_a_binding_to_a_dataset_the_user_cannot_read(
    tables: Session, make_user: MakeUser
) -> None:
    alice_user, _ = make_user("alice", "Gamma")
    tables.commit()

    with override_user(alice_user):
        with pytest.raises(WidgetInvalidError) as excinfo:
            CreateWidgetCommand(
                {
                    "widget_type": "metric-tile",
                    "name": "Revenue",
                    "props": {"dataBinding": BOUND},
                }
            ).run()

    assert excinfo.value.normalized_messages()["props"] == {
        "/props/dataBinding/datasetId": ["unknown dataset, or no access to it"]
    }


def test_update_without_dataset_access_can_only_rename_a_bound_widget(
    tables: Session, make_user: MakeUser, make_widget: MakeWidget
) -> None:
    alice_user, alice = make_user("alice", "Gamma")
    bound = {"dataBinding": BOUND}
    widget = make_widget(
        "Revenue", editors=[alice], widget_type="metric-tile", props=bound
    )
    tables.commit()

    with override_user(alice_user):
        updated = UpdateWidgetCommand(
            str(widget.uuid), {"name": "Renamed", "props": bound}
        ).run()
        # Any prop but the title decides what the bound rows show.
        with pytest.raises(WidgetInvalidError):
            UpdateWidgetCommand(
                str(widget.uuid), {"props": {**bound, "prefix": "$"}}
            ).run()

    assert updated.name == "Renamed"


def test_create_without_a_version_reads_props_at_the_current_one() -> None:
    from superset.widgets.schemas import WidgetPostSchema

    loaded = WidgetPostSchema().load(
        {"widget_type": "markdown", "name": "Notes", "props": {"content": "Hi"}}
    )

    assert loaded["schema_version"] is None
