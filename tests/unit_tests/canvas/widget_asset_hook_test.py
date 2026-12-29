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
"""A saved widget created on a canvas fires the post-create asset hook."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from unittest.mock import MagicMock
from uuid import UUID

import pytest
from flask import current_app
from pytest_mock import MockerFixture
from sqlalchemy.orm.session import Session

from superset.utils import json
from tests.unit_tests.canvas.fixtures import FakeResolver, ops

pytestmark = pytest.mark.parametrize(
    "app", [{"FEATURE_FLAGS": {"CANVAS": True}}], indirect=True
)


@pytest.fixture
def canvas(
    session: Session, mocker: MockerFixture, widget_types: FakeResolver
) -> Iterator[Any]:
    from superset.canvas.definition import registry
    from superset.canvas.definition.schemas import empty_definition
    from superset.models.canvas import Canvas
    from superset.subjects.models import Subject

    # The test widget types, but widgets from the ``widgets`` table.
    registry.set_widget_resolver(None)
    Canvas.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    canvas = Canvas(
        id=100,
        title="Exec overview",
        definition=json.dumps(empty_definition()),
        definition_version=1,
        revision=1,
        editors=[Subject(id=5, label="alice", type=1)],
    )
    session.add(canvas)
    session.commit()
    mocker.patch("superset.canvas.filters.security_manager.is_admin", return_value=True)
    mocker.patch("superset.security_manager.raise_for_editorship")
    mocker.patch("superset.commands.canvas.apply_ops.publish_realtime")
    yield canvas
    session.rollback()


def apply_ops(base_revision: int, *operations: dict[str, Any]) -> None:
    """Apply operations to the canvas, as a draft commit does."""
    from superset.commands.canvas.apply_ops import ApplyCanvasOperationsCommand

    ApplyCanvasOperationsCommand(100, base_revision, ops(*operations)).run()


def test_a_widget_saved_with_a_canvas_fires_the_post_create_asset_hook(
    client: Any, full_api_access: None, canvas: Any, mocker: MockerFixture
) -> None:
    after_create = MagicMock()
    mocker.patch.dict(current_app.config, {"AFTER_ASSET_CREATE": after_create})

    apply_ops(
        1,
        {"op": "add", "id": "sales", "widgetType": "chart", "name": "Sales"},
        # Text stays part of the canvas: no widget is created for it.
        {"op": "add", "id": "notes", "widgetType": "markdown"},
    )

    widget_id = json.loads(canvas.definition)["nodes"]["sales"]["widgetId"]
    after_create.assert_called_once()
    created, asset_type = after_create.call_args.args
    assert asset_type == "widget"
    assert (created.uuid, created.name) == (UUID(widget_id), "Sales")
    # Flushed before the hook runs, so database-assigned fields are set.
    assert created.id is not None

    # Changing a saved widget creates nothing.
    after_create.reset_mock()
    apply_ops(2, {"op": "set_props", "id": "sales", "props": {"metric": "avg"}})
    after_create.assert_not_called()


def test_a_failing_hook_fails_the_write_instead_of_reading_as_a_conflict(
    client: Any, full_api_access: None, canvas: Any, mocker: MockerFixture
) -> None:
    from sqlalchemy.exc import IntegrityError

    from superset.commands.canvas.exceptions import CanvasUpdateFailedError

    def after_create(model: Any, asset_type: str) -> None:
        # The deployment's own insert, such as a duplicate folder row.
        raise IntegrityError("INSERT INTO folders", {}, Exception("UNIQUE"))

    mocker.patch.dict(current_app.config, {"AFTER_ASSET_CREATE": after_create})

    with pytest.raises(CanvasUpdateFailedError) as exc_info:
        apply_ops(1, {"op": "add", "id": "sales", "widgetType": "chart"})

    assert isinstance(exc_info.value.__cause__, IntegrityError)
    assert canvas.revision == 1
    assert "sales" not in json.loads(canvas.definition)["nodes"]


def test_a_row_the_hook_leaves_pending_fails_the_write_too(
    client: Any, full_api_access: None, canvas: Any, mocker: MockerFixture
) -> None:
    """A bad row the hook adds without flushing it fails the write, as one it
    flushes does, instead of surfacing at commit as a stale revision."""
    from sqlalchemy.exc import IntegrityError

    from superset import db
    from superset.commands.canvas.exceptions import CanvasUpdateFailedError
    from superset.widgets.models import Widget

    def after_create(model: Any, asset_type: str) -> None:
        # The deployment's own insert, here a second row with the new
        # widget's UUID, left for a later flush.
        db.session.add(
            Widget(uuid=model.uuid, widget_type="chart", name="Copy", props={})
        )

    mocker.patch.dict(current_app.config, {"AFTER_ASSET_CREATE": after_create})

    with pytest.raises(CanvasUpdateFailedError) as exc_info:
        apply_ops(1, {"op": "add", "id": "sales", "widgetType": "chart"})

    assert isinstance(exc_info.value.__cause__, IntegrityError)
    assert canvas.revision == 1
    assert "sales" not in json.loads(canvas.definition)["nodes"]
