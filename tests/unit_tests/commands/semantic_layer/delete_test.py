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

from unittest.mock import MagicMock

import pytest
import sqlalchemy as sa
from pytest_mock import MockerFixture
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session

from superset.commands.semantic_layer.delete import (
    _semantic_target_matches,
    DeleteSemanticLayerCommand,
    DeleteSemanticViewCommand,
)
from superset.commands.semantic_layer.exceptions import (
    SemanticDeleteDependentsError,
    SemanticLayerForbiddenError,
    SemanticLayerNotFoundError,
)
from superset.exceptions import SupersetSecurityException


@pytest.fixture
def permanent_delete_guard(mocker: MockerFixture) -> None:
    """Check every dependent kind, as a permanent (not archiving) delete does."""
    mocker.patch(
        "superset.commands.semantic_layer.delete._blocking_kinds", return_value=None
    )


def test_delete_semantic_layer_success(mocker: MockerFixture) -> None:
    """Test successful deletion of a semantic layer."""
    mock_model = MagicMock()
    mock_model.uuid = "00000000-0000-0000-0000-000000000001"
    mocker.patch(
        "superset.commands.semantic_layer.delete._layer_view_states",
        return_value=(0, 0),
    )

    dao = mocker.patch(
        "superset.commands.semantic_layer.delete.SemanticLayerDAO",
    )
    dao.find_by_uuid.return_value = mock_model

    mocker.patch(
        "superset.commands.semantic_layer.delete.current_user_can_modify_object",
        return_value=True,
    )

    DeleteSemanticLayerCommand("some-uuid").run()

    dao.find_by_uuid.assert_called_once_with("some-uuid")
    dao.delete.assert_called_once_with([mock_model])


def test_delete_semantic_layer_not_found(mocker: MockerFixture) -> None:
    """Test that SemanticLayerNotFoundError is raised when model is missing."""
    dao = mocker.patch(
        "superset.commands.semantic_layer.delete.SemanticLayerDAO",
    )
    dao.find_by_uuid.return_value = None

    with pytest.raises(SemanticLayerNotFoundError):
        DeleteSemanticLayerCommand("missing-uuid").run()


def test_delete_semantic_layer_requires_access(mocker: MockerFixture) -> None:
    """A user without access to the layer cannot delete it."""
    mock_model = MagicMock()
    mock_model.raise_for_access.side_effect = SupersetSecurityException(MagicMock())

    dao = mocker.patch("superset.commands.semantic_layer.delete.SemanticLayerDAO")
    dao.find_by_uuid.return_value = mock_model

    with pytest.raises(SemanticLayerForbiddenError):
        DeleteSemanticLayerCommand("not-mine-uuid").run()

    dao.delete.assert_not_called()


def test_delete_semantic_layer_forbidden(mocker: MockerFixture) -> None:
    """Test that SemanticLayerForbiddenError is raised for non-editors."""
    mock_model = MagicMock()

    dao = mocker.patch(
        "superset.commands.semantic_layer.delete.SemanticLayerDAO",
    )
    dao.find_by_uuid.return_value = mock_model

    mocker.patch(
        "superset.commands.semantic_layer.delete.current_user_can_modify_object",
        return_value=False,
    )

    with pytest.raises(SemanticLayerForbiddenError):
        DeleteSemanticLayerCommand("some-uuid").run()

    dao.delete.assert_not_called()


def test_delete_semantic_layer_creator_allowed(mocker: MockerFixture) -> None:
    """A non-admin who created the layer, but holds no explicit editorship
    on it, can still delete it."""
    mock_model = MagicMock()
    mock_model.uuid = "00000000-0000-0000-0000-000000000001"
    mocker.patch(
        "superset.commands.semantic_layer.delete._layer_view_states",
        return_value=(0, 0),
    )

    dao = mocker.patch(
        "superset.commands.semantic_layer.delete.SemanticLayerDAO",
    )
    dao.find_by_uuid.return_value = mock_model

    sm = mocker.patch("superset.commands.utils.security_manager")
    sm.raise_for_editorship = MagicMock(
        side_effect=SupersetSecurityException(MagicMock()),
    )
    mock_model.created_by = sm.current_user

    DeleteSemanticLayerCommand("some-uuid").run()

    dao.delete.assert_called_once_with([mock_model])


def test_delete_semantic_layer_non_creator_non_editor_forbidden(
    mocker: MockerFixture,
) -> None:
    """A non-admin who neither created the layer nor is an editor of it is
    rejected."""
    mock_model = MagicMock()

    dao = mocker.patch(
        "superset.commands.semantic_layer.delete.SemanticLayerDAO",
    )
    dao.find_by_uuid.return_value = mock_model

    sm = mocker.patch("superset.commands.utils.security_manager")
    sm.raise_for_editorship = MagicMock(
        side_effect=SupersetSecurityException(MagicMock()),
    )
    mock_model.created_by = MagicMock(name="someone_else")

    with pytest.raises(SemanticLayerForbiddenError):
        DeleteSemanticLayerCommand("some-uuid").run()

    dao.delete.assert_not_called()


def test_delete_semantic_view_success(mocker: MockerFixture) -> None:
    """Test successful deletion of a semantic view."""
    mock_model = MagicMock()
    mock_model.id = 42
    mocker.patch(
        "superset.commands.semantic_layer.delete._dependent_assets",
        return_value=(0, [], 0, 0),
    )

    dao = mocker.patch(
        "superset.commands.semantic_layer.delete.SemanticViewDAO",
    )
    dao.find_by_id.return_value = mock_model

    # Admin (or an editor) can modify anything — no exception raised.
    mocker.patch(
        "superset.commands.semantic_layer.delete.current_user_can_modify_object",
        return_value=True,
    )

    from superset.commands.semantic_layer.delete import DeleteSemanticViewCommand

    DeleteSemanticViewCommand(42).run()

    dao.find_by_id.assert_called_once_with(42, id_column="id")
    dao.delete.assert_called_once_with([mock_model])


@pytest.mark.usefixtures("permanent_delete_guard")
def test_delete_semantic_view_refuses_dependents(mocker: MockerFixture) -> None:
    """A view still used by a chart must not be hard-deleted."""
    from superset.commands.semantic_layer.delete import DeleteSemanticViewCommand

    model: MagicMock = MagicMock()
    model.id = 42
    dao: MagicMock = mocker.patch(
        "superset.commands.semantic_layer.delete.SemanticViewDAO"
    )
    dao.find_by_id.return_value = model
    mocker.patch(
        "superset.commands.semantic_layer.delete.current_user_can_modify_object",
        return_value=True,
    )
    mocker.patch(
        "superset.commands.semantic_layer.delete._dependent_assets",
        return_value=(1, [{"type": "chart", "id": 7, "name": "Revenue"}], 0, 0),
    )

    exc_info: pytest.ExceptionInfo[SemanticDeleteDependentsError]
    with pytest.raises(SemanticDeleteDependentsError) as exc_info:
        DeleteSemanticViewCommand(42).run()

    dao.delete.assert_not_called()
    assert exc_info.value.total == 1
    assert exc_info.value.dependents == [{"type": "chart", "id": 7, "name": "Revenue"}]


def test_bulk_delete_semantic_views_refuses_all_on_one_dependency(
    mocker: MockerFixture,
) -> None:
    """A blocked view prevents every member of the bulk hard delete."""
    from superset.commands.semantic_layer.delete import BulkDeleteSemanticViewCommand

    models: list[MagicMock] = [MagicMock(id=42), MagicMock(id=43)]
    dao: MagicMock = mocker.patch(
        "superset.commands.semantic_layer.delete.SemanticViewDAO"
    )
    dao.find_by_ids.return_value = models
    mocker.patch(
        "superset.commands.semantic_layer.delete.current_user_can_modify_object",
        return_value=True,
    )
    mocker.patch(
        "superset.commands.semantic_layer.delete._dependent_assets",
        return_value=(1, [{"type": "chart", "id": 7, "name": "Revenue"}], 0, 0),
    )

    with pytest.raises(SemanticDeleteDependentsError):
        BulkDeleteSemanticViewCommand([42, 43]).run()

    dao.delete.assert_not_called()


@pytest.mark.usefixtures("permanent_delete_guard")
@pytest.mark.usefixtures("permanent_delete_guard")
@pytest.mark.parametrize("orm_execution", [False, True])
def test_semantic_delete_counts_and_names_archived_dependents(
    session: Session, mocker: MockerFixture, orm_execution: bool
) -> None:
    """Charts, dashboard membership and active schedules form the dependency set."""
    from datetime import datetime

    from superset.commands.semantic_layer.delete import _dependent_assets
    from superset.models.dashboard import Dashboard
    from superset.models.slice import Slice
    from superset.reports.models import ReportSchedule

    Slice.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    connection: Connection = (
        session.connection() if orm_execution else session.get_bind().connect()
    )
    connection.execute(
        Slice.__table__.insert().values(  # pylint: disable=no-member
            id=711,
            slice_name="Live chart",
            datasource_type="semantic_view",
            datasource_id=42,
        )
    )
    connection.execute(
        Slice.__table__.insert().values(  # pylint: disable=no-member
            id=712,
            slice_name="Deleted chart",
            datasource_type="semantic_view",
            datasource_id=42,
            deleted_at=datetime(2026, 1, 1),
        )
    )
    connection.execute(
        Slice.__table__.insert().values(  # pylint: disable=no-member
            id=717,
            slice_name=None,
            datasource_type="semantic_view",
            datasource_id=42,
        )
    )
    connection.execute(
        Dashboard.__table__.insert().values(  # pylint: disable=no-member
            id=713, dashboard_title="Live dashboard"
        )
    )
    connection.exec_driver_sql(
        "INSERT INTO dashboard_slices (dashboard_id, slice_id) VALUES (713, 711)"
    )
    connection.execute(
        ReportSchedule.__table__.insert(),  # pylint: disable=no-member
        [
            {
                "id": 714,
                "type": "Alert",
                "name": "Live alert",
                "crontab": "* * * * *",
                "chart_id": 711,
                "dashboard_id": None,
                "active": True,
            },
            {
                "id": 715,
                "type": "Report",
                "name": "Live report",
                "crontab": "* * * * *",
                "dashboard_id": 713,
                "chart_id": None,
                "active": True,
            },
            {
                "id": 716,
                "type": "Report",
                "name": "Inactive report",
                "crontab": "* * * * *",
                "chart_id": 711,
                "dashboard_id": None,
                "active": False,
            },
        ],
    )
    if not orm_execution:
        mocker.patch("superset.db.session.scalar", side_effect=connection.scalar)
        mocker.patch("superset.db.session.execute", side_effect=connection.execute)
    mocker.patch("superset.security_manager.can_access", return_value=True)
    mocker.patch(
        "superset.security_manager.can_access_all_datasources", return_value=True
    )
    mocker.patch("superset.security_manager.is_admin", return_value=True)

    total: int
    dependents: list[dict[str, str | int]]
    inaccessible_count: int
    archived_count: int
    total, dependents, inaccessible_count, archived_count = _dependent_assets(
        sa.select(sa.literal(42))
    )

    assert total == 6
    assert archived_count == 1
    assert inaccessible_count == 0
    assert {item["name"] for item in dependents if item["archived"]} == {
        "Deleted chart"
    }
    assert {item["name"] for item in dependents} == {
        "Live chart",
        "Deleted chart",
        "Live dashboard",
        "Live alert",
        "Live report",
        "Untitled",
    }
    assert {item["type"] for item in dependents} == {
        "chart",
        "dashboard",
        "alert",
        "report",
    }
    mocker.patch("superset.commands.semantic_layer.delete._DEPENDENT_LIMIT", 2)
    capped_total: int
    capped_dependents: list[dict[str, str | int]]
    capped_inaccessible_count: int
    capped_total, capped_dependents, capped_inaccessible_count, archived_count = (
        _dependent_assets(sa.select(sa.literal(42)))
    )
    assert capped_total == 6
    assert len(capped_dependents) == 2
    assert [item["type"] for item in capped_dependents] == ["chart", "chart"]
    assert capped_inaccessible_count == 0
    mocker.patch(
        "superset.commands.semantic_layer.delete.ChartFilter.apply",
        return_value=session.query(Slice.id).filter(sa.false()),
    )
    # A user who cannot see the charts is not an admin or their editor either.
    mocker.patch("superset.security_manager.is_admin", return_value=False)
    for access_filter in ("DashboardAccessFilter", "ReportScheduleFilter"):
        mocker.patch(
            f"superset.commands.semantic_layer.delete.{access_filter}.apply",
            side_effect=lambda query, value: query,
        )
    mocker.patch(
        "superset.commands.semantic_layer.delete.get_user_id", return_value=None
    )
    hidden_total: int
    hidden_dependents: list[dict[str, str | int]]
    hidden_count: int
    hidden_total, hidden_dependents, hidden_count, archived_count = _dependent_assets(
        sa.select(sa.literal(42))
    )
    assert hidden_total == 6
    assert hidden_count == 3
    assert all(dependent["type"] != "chart" for dependent in hidden_dependents)
    if not orm_execution:
        connection.close()


def test_semantic_delete_finds_native_filter_dashboards(
    session: Session, mocker: MockerFixture
) -> None:
    """Live and archived typed targets block deletion; membership is deduped."""
    import uuid
    from datetime import datetime

    from superset.commands.semantic_layer.delete import (
        _dependent_assets,
        DeleteSemanticViewCommand,
    )
    from superset.models.dashboard import Dashboard
    from superset.models.slice import Slice
    from superset.reports.models import ReportSchedule
    from superset.semantic_layers.models import SemanticLayer, SemanticView
    from superset.utils import json

    Slice.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    connection: Connection = session.get_bind().connect()
    layer_uuid: uuid.UUID = uuid.uuid4()

    def metadata(source_type: str | None, dataset_id: int | str) -> str:
        target: dict[str, str | int] = {"datasetId": dataset_id}
        if source_type is not None:
            target["datasourceType"] = source_type
        return json.dumps({"native_filter_configuration": [{"targets": [target]}]})

    try:
        connection.execute(
            SemanticLayer.__table__.insert().values(  # pylint: disable=no-member
                uuid=layer_uuid, name="Source", type="test"
            )
        )
        connection.execute(
            SemanticView.__table__.insert().values(  # pylint: disable=no-member
                id=42, name="View", semantic_layer_uuid=layer_uuid
            )
        )
        connection.execute(
            Dashboard.__table__.insert(),  # pylint: disable=no-member
            [
                {
                    "id": 731,
                    "dashboard_title": "Typed integer",
                    "json_metadata": metadata("semantic_view", 42),
                },
                {
                    "id": 732,
                    "dashboard_title": "Typed string",
                    "json_metadata": metadata("semantic_view", "42"),
                },
                {
                    "id": 733,
                    "dashboard_title": "Table",
                    "json_metadata": json.dumps(
                        {
                            "note": "semantic_view",
                            "native_filter_configuration": [
                                {
                                    "targets": [
                                        {"datasetId": 42, "datasourceType": "table"}
                                    ]
                                }
                            ],
                        }
                    ),
                },
                {
                    "id": 734,
                    "dashboard_title": "Legacy table",
                    "json_metadata": json.dumps(
                        {
                            "note": "semantic_view",
                            "native_filter_configuration": [
                                {"targets": [{"datasetId": 42}]}
                            ],
                        }
                    ),
                },
                {
                    "id": 735,
                    "dashboard_title": "Malformed",
                    "json_metadata": '{"native_filter_configuration": "semantic_view"',
                },
                {
                    "id": 737,
                    "dashboard_title": "Non-dict",
                    "json_metadata": '"semantic_view"',
                },
                {
                    "id": 739,
                    "dashboard_title": "Filter and chart",
                    "json_metadata": metadata("semantic_view", 42),
                },
            ],
        )
        connection.execute(
            Dashboard.__table__.insert().values(  # pylint: disable=no-member
                id=736,
                dashboard_title="Deleted",
                json_metadata=metadata("semantic_view", 42),
                deleted_at=datetime(2026, 1, 1),
            )
        )
        connection.execute(
            Slice.__table__.insert().values(  # pylint: disable=no-member
                id=738,
                slice_name="Member chart",
                datasource_type="semantic_view",
                datasource_id=42,
            )
        )
        connection.exec_driver_sql(
            "INSERT INTO dashboard_slices (dashboard_id, slice_id) VALUES (739, 738)"
        )
        connection.execute(
            ReportSchedule.__table__.insert().values(  # pylint: disable=no-member
                id=740,
                type="Report",
                name="Native report",
                crontab="* * * * *",
                dashboard_id=731,
                active=True,
            )
        )
        mocker.patch("superset.db.session.scalar", side_effect=connection.scalar)
        mocker.patch("superset.db.session.execute", side_effect=connection.execute)
        mocker.patch("superset.security_manager.can_access", return_value=True)
        mocker.patch(
            "superset.security_manager.can_access_all_datasources", return_value=True
        )
        mocker.patch("superset.security_manager.is_admin", return_value=True)

        total: int
        dependents: list[dict[str, str | int]]
        inaccessible_count: int
        archived_count: int
        total, dependents, inaccessible_count, archived_count = _dependent_assets(
            sa.select(SemanticView.id).where(SemanticView.id == 42)
        )
        assert total == 6
        assert archived_count == 1
        assert inaccessible_count == 0
        assert {item["name"] for item in dependents} == {
            "Typed integer",
            "Typed string",
            "Filter and chart",
            "Member chart",
            "Native report",
            "Deleted",
        }
        dao: MagicMock = mocker.patch(
            "superset.commands.semantic_layer.delete.SemanticViewDAO"
        )
        dao.find_by_id.return_value = MagicMock(id=42)
        mocker.patch(
            "superset.commands.semantic_layer.delete.current_user_can_modify_object",
            return_value=True,
        )
        with pytest.raises(SemanticDeleteDependentsError):
            DeleteSemanticViewCommand(42).run()
        dao.delete.assert_not_called()

        mocker.patch(
            "superset.commands.semantic_layer.delete.DashboardAccessFilter.apply",
            return_value=session.query(Dashboard.id).filter(sa.false()),
        )
        mocker.patch("superset.security_manager.is_admin", return_value=False)
        mocker.patch(
            "superset.commands.semantic_layer.delete.get_user_id", return_value=None
        )
        hidden_total: int
        hidden_dependents: list[dict[str, str | int]]
        hidden_count: int
        hidden_total, hidden_dependents, hidden_count, archived_count = (
            _dependent_assets(sa.select(SemanticView.id).where(SemanticView.id == 42))
        )
        assert hidden_total == 6
        assert hidden_count == 4
        assert {item["name"] for item in hidden_dependents} == {
            "Member chart",
            "Native report",
        }
    finally:
        connection.close()


@pytest.mark.usefixtures("permanent_delete_guard")
@pytest.mark.parametrize(
    "config_key", ["native_filter_configuration", "chart_customization_config"]
)
def test_semantic_view_delete_finds_dashboard_target(
    session: Session, mocker: MockerFixture, config_key: str
) -> None:
    """A filter-only or display-control-only dashboard blocks view deletion."""
    import uuid

    from superset.models.dashboard import Dashboard
    from superset.models.slice import Slice
    from superset.semantic_layers.models import SemanticLayer, SemanticView
    from superset.utils import json

    Slice.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    connection: Connection = session.get_bind().connect()
    layer_uuid: uuid.UUID = uuid.uuid4()
    try:
        connection.execute(
            SemanticLayer.__table__.insert().values(  # pylint: disable=no-member
                uuid=layer_uuid, name="Source", type="test"
            )
        )
        connection.execute(
            SemanticView.__table__.insert().values(  # pylint: disable=no-member
                id=42, name="View", semantic_layer_uuid=layer_uuid
            )
        )
        connection.execute(
            Dashboard.__table__.insert().values(  # pylint: disable=no-member
                id=741,
                dashboard_title="Filter-only",
                json_metadata=json.dumps(
                    {
                        config_key: [
                            {
                                "targets": [
                                    {"datasetId": 42, "datasourceType": "semantic_view"}
                                ]
                            }
                        ]
                    }
                ),
            )
        )
        mocker.patch("superset.db.session.scalar", side_effect=connection.scalar)
        mocker.patch("superset.db.session.execute", side_effect=connection.execute)
        mocker.patch("superset.security_manager.can_access", return_value=True)
        mocker.patch(
            "superset.security_manager.can_access_all_datasources", return_value=True
        )
        mocker.patch("superset.security_manager.is_admin", return_value=True)
        dao: MagicMock = mocker.patch(
            "superset.commands.semantic_layer.delete.SemanticViewDAO"
        )
        model: MagicMock = MagicMock(id=42)
        dao.find_by_id.return_value = model
        mocker.patch(
            "superset.commands.semantic_layer.delete.current_user_can_modify_object",
            return_value=True,
        )

        exc_info: pytest.ExceptionInfo[SemanticDeleteDependentsError]
        with pytest.raises(SemanticDeleteDependentsError) as exc_info:
            DeleteSemanticViewCommand(42).run()
        assert exc_info.value.total == 1
        assert exc_info.value.dependents == [
            {"type": "dashboard", "id": 741, "name": "Filter-only", "archived": False}
        ]
        dao.delete.assert_not_called()
    finally:
        connection.close()


def test_semantic_delete_skips_json_recursion_error(mocker: MockerFixture) -> None:
    """Invalid stored metadata must not turn a protected delete into a 500."""
    from superset.commands.semantic_layer.delete import _dashboard_targets_view

    mocker.patch(
        "superset.commands.semantic_layer.delete.json.loads",
        side_effect=RecursionError,
    )
    assert not _dashboard_targets_view('"semantic_view"', {42}, 741)


@pytest.mark.parametrize(
    "raw_id", [True, pytest.param("1" * 4301, id="oversized"), "x", "٤٢"]
)
def test_semantic_target_rejects_non_ids(raw_id: object) -> None:
    """Reject boolean, malformed, oversized and non-ASCII string identifiers."""
    target: dict[str, object] = {"datasourceType": "semantic_view", "datasetId": raw_id}
    assert not _semantic_target_matches(target, {1, 42})


@pytest.mark.usefixtures("permanent_delete_guard")
def test_semantic_delete_hides_unreadable_dependent(
    session: Session, mocker: MockerFixture
) -> None:
    """A 409 counts unreadable charts, dashboards and reports without naming them."""
    import uuid

    from superset.commands.semantic_layer.delete import DeleteSemanticViewCommand
    from superset.models.dashboard import Dashboard
    from superset.models.slice import Slice
    from superset.reports.models import ReportSchedule
    from superset.semantic_layers.models import SemanticLayer, SemanticView

    Slice.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    connection: Connection = session.get_bind().connect()
    try:
        layer_uuid: uuid.UUID = uuid.uuid4()
        connection.execute(
            SemanticLayer.__table__.insert().values(  # pylint: disable=no-member
                uuid=layer_uuid, name="Source", type="test"
            )
        )
        connection.execute(
            SemanticView.__table__.insert().values(  # pylint: disable=no-member
                id=42, name="View", semantic_layer_uuid=layer_uuid
            )
        )
        connection.execute(
            Slice.__table__.insert().values(  # pylint: disable=no-member
                id=721,
                slice_name="Private chart",
                datasource_type="semantic_view",
                datasource_id=42,
            )
        )
        connection.execute(
            Dashboard.__table__.insert().values(  # pylint: disable=no-member
                id=722, dashboard_title="Private dashboard"
            )
        )
        connection.exec_driver_sql(
            "INSERT INTO dashboard_slices (dashboard_id, slice_id) VALUES (722, 721)"
        )
        connection.execute(
            ReportSchedule.__table__.insert().values(  # pylint: disable=no-member
                id=723,
                type="Report",
                name="Private report",
                crontab="* * * * *",
                chart_id=721,
                active=True,
            )
        )
        mocker.patch("superset.db.session.scalar", side_effect=connection.scalar)
        mocker.patch("superset.db.session.execute", side_effect=connection.execute)
        mocker.patch(
            "superset.security_manager.can_access",
            return_value=False,
        )
        dao: MagicMock = mocker.patch(
            "superset.commands.semantic_layer.delete.SemanticViewDAO"
        )
        model: MagicMock = MagicMock()
        model.id = 42
        dao.find_by_id.return_value = model
        mocker.patch(
            "superset.commands.semantic_layer.delete.current_user_can_modify_object",
            return_value=True,
        )

        exc_info: pytest.ExceptionInfo[SemanticDeleteDependentsError]
        with pytest.raises(SemanticDeleteDependentsError) as exc_info:
            DeleteSemanticViewCommand(42).run()

        dao.delete.assert_not_called()
        assert exc_info.value.status == 409
        assert exc_info.value.total == 3
        assert exc_info.value.dependents == []
        assert exc_info.value.inaccessible_count == 3
    finally:
        connection.close()


def test_semantic_delete_counts_use_one_snapshot(
    session: Session, mocker: MockerFixture
) -> None:
    """A concurrent insertion cannot make the hidden count negative."""
    from superset.commands.semantic_layer.delete import _dependent_assets

    stale_scalar: MagicMock = mocker.patch(
        "superset.db.session.scalar", side_effect=[1, 2]
    )
    rows: MagicMock = mocker.patch("superset.db.session.execute")
    rows.return_value.one.return_value = (1, 0, 0)
    rows.return_value.all.return_value = []
    mocker.patch("superset.security_manager.can_access", return_value=False)

    total: int
    dependents: list[dict[str, str | int]]
    inaccessible_count: int
    archived_count: int
    total, dependents, inaccessible_count, archived_count = _dependent_assets(
        sa.select(sa.literal(42))
    )

    assert (total, dependents, inaccessible_count) == (1, [], 1)
    stale_scalar.assert_not_called()


def test_delete_semantic_view_forbidden(mocker: MockerFixture) -> None:
    """Test that SemanticViewForbiddenError is raised for non-owners."""
    from superset.commands.semantic_layer.delete import DeleteSemanticViewCommand
    from superset.commands.semantic_layer.exceptions import SemanticViewForbiddenError

    dao = mocker.patch(
        "superset.commands.semantic_layer.delete.SemanticViewDAO",
    )
    model = MagicMock()
    model.created_by = None
    dao.find_by_id.return_value = model

    mocker.patch(
        "superset.security_manager.raise_for_editorship",
        side_effect=SupersetSecurityException(MagicMock()),
    )

    with pytest.raises(SemanticViewForbiddenError):
        DeleteSemanticViewCommand(42).run()


def test_delete_semantic_view_creator_allowed(mocker: MockerFixture) -> None:
    """A non-admin who created the view, but holds no explicit editorship on
    it, can still delete it."""
    from superset.commands.semantic_layer.delete import DeleteSemanticViewCommand

    mock_model = MagicMock()
    mock_model.id = 42
    mocker.patch(
        "superset.commands.semantic_layer.delete._dependent_assets",
        return_value=(0, [], 0, 0),
    )

    dao = mocker.patch(
        "superset.commands.semantic_layer.delete.SemanticViewDAO",
    )
    dao.find_by_id.return_value = mock_model

    sm = mocker.patch("superset.commands.utils.security_manager")
    sm.raise_for_editorship = MagicMock(
        side_effect=SupersetSecurityException(MagicMock()),
    )
    mock_model.created_by = sm.current_user

    DeleteSemanticViewCommand(42).run()

    dao.delete.assert_called_once_with([mock_model])


def test_delete_semantic_view_non_creator_non_editor_forbidden(
    mocker: MockerFixture,
) -> None:
    """A non-admin who neither created the view nor is an editor of it is
    rejected."""
    from superset.commands.semantic_layer.delete import DeleteSemanticViewCommand
    from superset.commands.semantic_layer.exceptions import SemanticViewForbiddenError

    mock_model = MagicMock()

    dao = mocker.patch(
        "superset.commands.semantic_layer.delete.SemanticViewDAO",
    )
    dao.find_by_id.return_value = mock_model

    sm = mocker.patch("superset.commands.utils.security_manager")
    sm.raise_for_editorship = MagicMock(
        side_effect=SupersetSecurityException(MagicMock()),
    )
    mock_model.created_by = MagicMock(name="someone_else")

    with pytest.raises(SemanticViewForbiddenError):
        DeleteSemanticViewCommand(42).run()

    dao.delete.assert_not_called()


def test_delete_semantic_view_not_found(mocker: MockerFixture) -> None:
    """Test that SemanticViewNotFoundError is raised when view is missing."""
    dao = mocker.patch(
        "superset.commands.semantic_layer.delete.SemanticViewDAO",
    )
    dao.find_by_id.return_value = None

    from superset.commands.semantic_layer.delete import DeleteSemanticViewCommand
    from superset.commands.semantic_layer.exceptions import (
        SemanticViewNotFoundError,
    )

    with pytest.raises(SemanticViewNotFoundError):
        DeleteSemanticViewCommand(999).run()


def test_bulk_delete_semantic_view_success(mocker: MockerFixture) -> None:
    """Test successful bulk deletion of semantic views."""
    mock_models = [MagicMock(), MagicMock()]
    mocker.patch(
        "superset.commands.semantic_layer.delete._dependent_assets",
        return_value=(0, [], 0, 0),
    )

    dao = mocker.patch(
        "superset.commands.semantic_layer.delete.SemanticViewDAO",
    )
    dao.find_by_ids.return_value = mock_models

    mocker.patch(
        "superset.commands.semantic_layer.delete.current_user_can_modify_object",
        return_value=True,
    )

    from superset.commands.semantic_layer.delete import BulkDeleteSemanticViewCommand

    BulkDeleteSemanticViewCommand([1, 2]).run()

    dao.find_by_ids.assert_called_once_with([1, 2], id_column="id")
    dao.delete.assert_called_once_with(mock_models)


def test_bulk_delete_semantic_view_forbidden(mocker: MockerFixture) -> None:
    """Test that SemanticViewForbiddenError is raised for non-owners."""
    from superset.commands.semantic_layer.delete import BulkDeleteSemanticViewCommand
    from superset.commands.semantic_layer.exceptions import SemanticViewForbiddenError

    dao = mocker.patch(
        "superset.commands.semantic_layer.delete.SemanticViewDAO",
    )
    dao.find_by_ids.return_value = [MagicMock(), MagicMock()]

    mocker.patch(
        "superset.commands.semantic_layer.delete.current_user_can_modify_object",
        return_value=False,
    )

    with pytest.raises(SemanticViewForbiddenError):
        BulkDeleteSemanticViewCommand([1, 2]).run()


def test_bulk_delete_semantic_view_creator_allowed(mocker: MockerFixture) -> None:
    """A non-admin who created every view in the batch, but holds no
    explicit editorship on them, can still bulk-delete them."""
    from superset.commands.semantic_layer.delete import BulkDeleteSemanticViewCommand

    mock_models = [MagicMock(), MagicMock()]
    mocker.patch(
        "superset.commands.semantic_layer.delete._dependent_assets",
        return_value=(0, [], 0, 0),
    )

    dao = mocker.patch(
        "superset.commands.semantic_layer.delete.SemanticViewDAO",
    )
    dao.find_by_ids.return_value = mock_models

    sm = mocker.patch("superset.commands.utils.security_manager")
    sm.raise_for_editorship = MagicMock(
        side_effect=SupersetSecurityException(MagicMock()),
    )
    for model in mock_models:
        model.created_by = sm.current_user

    BulkDeleteSemanticViewCommand([1, 2]).run()

    dao.delete.assert_called_once_with(mock_models)


def test_bulk_delete_semantic_view_non_creator_non_editor_forbidden(
    mocker: MockerFixture,
) -> None:
    """A non-admin who is neither the creator of, nor an editor for, one of
    the views in the batch is rejected."""
    from superset.commands.semantic_layer.delete import BulkDeleteSemanticViewCommand
    from superset.commands.semantic_layer.exceptions import SemanticViewForbiddenError

    mock_models = [MagicMock(), MagicMock()]

    dao = mocker.patch(
        "superset.commands.semantic_layer.delete.SemanticViewDAO",
    )
    dao.find_by_ids.return_value = mock_models

    sm = mocker.patch("superset.commands.utils.security_manager")
    sm.raise_for_editorship = MagicMock(
        side_effect=SupersetSecurityException(MagicMock()),
    )
    # The first view belongs to the current user, the second doesn't.
    mock_models[0].created_by = sm.current_user
    mock_models[1].created_by = MagicMock(name="someone_else")

    with pytest.raises(SemanticViewForbiddenError):
        BulkDeleteSemanticViewCommand([1, 2]).run()

    dao.delete.assert_not_called()


def test_bulk_delete_semantic_view_not_found(mocker: MockerFixture) -> None:
    """Test that SemanticViewNotFoundError is raised when any id is missing."""
    dao = mocker.patch(
        "superset.commands.semantic_layer.delete.SemanticViewDAO",
    )
    # Only one model returned for two requested ids
    dao.find_by_ids.return_value = [MagicMock()]

    from superset.commands.semantic_layer.delete import BulkDeleteSemanticViewCommand
    from superset.commands.semantic_layer.exceptions import SemanticViewNotFoundError

    with pytest.raises(SemanticViewNotFoundError):
        BulkDeleteSemanticViewCommand([1, 2]).run()


@pytest.mark.usefixtures("permanent_delete_guard")
@pytest.mark.parametrize("kind", ["view", "bulk"])
def test_archived_chart_blocks_semantic_delete(
    session: Session, mocker: MockerFixture, kind: str
) -> None:
    """A recoverable chart must retain its semantic source on every delete path."""
    import uuid
    from datetime import datetime

    from superset.commands.semantic_layer.delete import (
        BulkDeleteSemanticViewCommand,
        DeleteSemanticViewCommand,
    )
    from superset.models.slice import Slice
    from superset.semantic_layers.models import SemanticLayer, SemanticView

    Slice.metadata.create_all(session.get_bind())
    layer_uuid: uuid.UUID = uuid.uuid4()
    session.execute(
        SemanticLayer.__table__.insert().values(
            uuid=layer_uuid, name="source", type="test"
        )
    )
    session.execute(
        SemanticView.__table__.insert().values(
            id=42, name="view", semantic_layer_uuid=layer_uuid
        )
    )
    session.execute(
        Slice.__table__.insert().values(
            id=901,
            slice_name="archived",
            datasource_type="semantic_view",
            datasource_id=42,
            deleted_at=datetime(2026, 1, 1),
        )
    )
    mocker.patch("superset.security_manager.can_access", return_value=False)
    mocker.patch(
        "superset.commands.semantic_layer.delete.current_user_can_modify_object",
        return_value=True,
    )
    layer_dao: MagicMock = mocker.patch(
        "superset.commands.semantic_layer.delete.SemanticLayerDAO"
    )
    view_dao: MagicMock = mocker.patch(
        "superset.commands.semantic_layer.delete.SemanticViewDAO"
    )
    layer_dao.find_by_uuid.return_value = MagicMock(uuid=layer_uuid)
    view_dao.find_by_id.return_value = MagicMock(id=42)
    view_dao.find_by_ids.return_value = [MagicMock(id=42)]
    command: DeleteSemanticViewCommand | BulkDeleteSemanticViewCommand = (
        DeleteSemanticViewCommand(42)
        if kind == "view"
        else BulkDeleteSemanticViewCommand([42])
    )
    exc_info: pytest.ExceptionInfo[SemanticDeleteDependentsError]
    with pytest.raises(SemanticDeleteDependentsError) as exc_info:
        command.run()
    assert exc_info.value.total == 1
    assert exc_info.value.archived_count == 1
    assert exc_info.value.dependents == []
    assert "Recently Archived" in str(exc_info.value)
    layer_dao.delete.assert_not_called()
    view_dao.delete.assert_not_called()


@pytest.mark.usefixtures("permanent_delete_guard")
@pytest.mark.usefixtures("permanent_delete_guard")
@pytest.mark.parametrize(
    "path", ["membership", "native_filter_configuration", "chart_customization_config"]
)
def test_archived_dashboard_blocks_delete_with_orm_listener(
    session: Session, mocker: MockerFixture, path: str
) -> None:
    """Core dependency queries must retain dashboards hidden by the ORM listener."""
    from datetime import datetime

    from superset.commands.semantic_layer.delete import _raise_for_dependents
    from superset.models.dashboard import Dashboard
    from superset.models.slice import Slice
    from superset.utils import json

    Dashboard.metadata.create_all(session.get_bind())
    session.execute(
        Dashboard.__table__.insert().values(
            id=950,
            dashboard_title="Archived dashboard",
            deleted_at=datetime(2026, 1, 1),
            json_metadata=json.dumps(
                {
                    path: [
                        {
                            "targets": [
                                {"datasourceType": "semantic_view", "datasetId": 42}
                            ]
                        }
                    ]
                }
            )
            if path != "membership"
            else "{}",
        )
    )
    if path == "membership":
        session.execute(
            Slice.__table__.insert().values(
                id=951,
                slice_name="Member",
                datasource_type="semantic_view",
                datasource_id=42,
            )
        )
        session.execute(
            sa.text(
                "INSERT INTO dashboard_slices (dashboard_id, slice_id) "
                "VALUES (950, 951)"
            )
        )
    # Prove the session listener is active; do not substitute Connection.execute.
    assert session.scalar(sa.select(Dashboard.id).where(Dashboard.id == 950)) is None
    mocker.patch("superset.security_manager.can_access", return_value=False)
    exc_info: pytest.ExceptionInfo[SemanticDeleteDependentsError]
    with pytest.raises(SemanticDeleteDependentsError) as exc_info:
        _raise_for_dependents(sa.select(sa.literal(42)))
    assert exc_info.value.total == (2 if path == "membership" else 1)
    assert exc_info.value.archived_count == 1
    assert exc_info.value.dependents == []


@pytest.mark.usefixtures("permanent_delete_guard")
def test_bulk_delete_names_only_the_blocked_views(
    session: Session, mocker: MockerFixture
) -> None:
    """A bulk refusal stays all-or-nothing but says which views are blocked."""
    import uuid

    from superset.commands.semantic_layer.delete import BulkDeleteSemanticViewCommand
    from superset.models.slice import Slice
    from superset.semantic_layers.models import SemanticLayer, SemanticView

    Slice.metadata.create_all(session.get_bind())
    layer_uuid: uuid.UUID = uuid.uuid4()
    session.execute(
        SemanticLayer.__table__.insert().values(
            uuid=layer_uuid, name="source", type="test"
        )
    )
    session.execute(
        SemanticView.__table__.insert(),
        [
            {"id": 42, "name": "blocked", "semantic_layer_uuid": layer_uuid},
            {"id": 43, "name": "free", "semantic_layer_uuid": layer_uuid},
        ],
    )
    session.execute(
        Slice.__table__.insert().values(
            id=971,
            slice_name="uses blocked",
            datasource_type="semantic_view",
            datasource_id=42,
        )
    )
    mocker.patch("superset.security_manager.can_access", return_value=False)
    mocker.patch(
        "superset.commands.semantic_layer.delete.current_user_can_modify_object",
        return_value=True,
    )
    view_dao: MagicMock = mocker.patch(
        "superset.commands.semantic_layer.delete.SemanticViewDAO"
    )
    view_dao.find_by_ids.return_value = [MagicMock(id=42), MagicMock(id=43)]

    exc_info: pytest.ExceptionInfo[SemanticDeleteDependentsError]
    with pytest.raises(SemanticDeleteDependentsError) as exc_info:
        BulkDeleteSemanticViewCommand([42, 43]).run()

    assert exc_info.value.total == 1
    assert exc_info.value.blocked_view_ids == [42]
    assert exc_info.value.blocked_views == [
        {
            "id": 42,
            "total": 1,
            "dependents": [],
            "inaccessible_count": 1,
            "archived_count": 0,
        }
    ]
    view_dao.delete.assert_not_called()


@pytest.mark.usefixtures("permanent_delete_guard")
@pytest.mark.parametrize(
    ("viewer", "named"),
    [
        ("admin", {"Live chart": False, "Archived chart": True}),
        ("editor", {"Live chart": False, "Archived chart": True}),
        ("reader", {"Live chart": False}),
        ("read-only-editor", {"Live chart": False}),
        ("guest", {"Live chart": False}),
        ("hidden-editor", {"Archived chart": True}),
    ],
)
def test_semantic_delete_names_archived_dependents_to_restore_audience(
    session: Session, mocker: MockerFixture, viewer: str, named: dict[str, bool]
) -> None:
    """Archived blockers are named only to callers with restore capability."""
    from datetime import datetime

    from superset.commands.semantic_layer.delete import _dependent_assets
    from superset.models.slice import Slice
    from superset.subjects.models import chart_editors, Subject

    Slice.metadata.create_all(session.get_bind())
    session.execute(Subject.__table__.insert().values(id=1, label="editor", type=1))
    session.execute(
        Slice.__table__.insert(),
        [
            {
                "id": 961,
                "slice_name": "Live chart",
                "datasource_type": "semantic_view",
                "datasource_id": 42,
                "deleted_at": None,
            },
            {
                "id": 962,
                "slice_name": "Archived chart",
                "datasource_type": "semantic_view",
                "datasource_id": 42,
                "deleted_at": datetime(2026, 1, 1),
            },
        ],
    )
    session.execute(chart_editors.insert().values(chart_id=962, subject_id=1))
    # Prove the session listener is active; do not substitute Connection.execute.
    assert session.scalar(sa.select(Slice.id).where(Slice.id == 962)) is None
    mocker.patch(
        "superset.security_manager.can_access",
        side_effect=lambda permission, resource: (
            viewer != "read-only-editor" or permission != "can_write"
        ),
    )
    for access_filter in (
        "ChartFilter",
        "DashboardAccessFilter",
        "ReportScheduleFilter",
    ):
        mocker.patch(
            f"superset.commands.semantic_layer.delete.{access_filter}.apply",
            side_effect=lambda query, value: query,
        )
    if viewer == "hidden-editor":
        # Editorship names archived rows only: a live row the base filter hides
        # stays hidden even from its editor.
        session.execute(chart_editors.insert().values(chart_id=961, subject_id=1))
        mocker.patch(
            "superset.commands.semantic_layer.delete.ChartFilter.apply",
            side_effect=lambda query, value: query.filter(sa.false()),
        )
    mocker.patch(
        "superset.security_manager.is_admin",
        return_value=viewer in ("admin", "guest"),
    )
    mocker.patch(
        "superset.security_manager.is_guest_user", return_value=viewer == "guest"
    )
    mocker.patch("superset.commands.semantic_layer.delete.get_user_id", return_value=7)
    mocker.patch(
        "superset.commands.semantic_layer.delete.get_user_subject_ids_subquery",
        return_value=sa.select(
            sa.literal(
                1 if viewer in ("editor", "hidden-editor", "read-only-editor") else 2
            )
        ),
    )

    total: int
    dependents: list[dict[str, str | int | bool]]
    inaccessible_count: int
    archived_count: int
    total, dependents, inaccessible_count, archived_count = _dependent_assets(
        sa.select(sa.literal(42))
    )

    assert (total, archived_count) == (2, 1)
    assert {str(item["name"]): item["archived"] for item in dependents} == named
    assert inaccessible_count == 2 - len(named)


def test_delete_semantic_layer_refuses_while_views_exist(
    session: Session, mocker: MockerFixture
) -> None:
    """A layer delete is refused, and deletes nothing, while views belong to it."""
    import uuid

    from superset.commands.semantic_layer.exceptions import (
        SemanticLayerDeleteViewsExistFailedError,
    )
    from superset.semantic_layers.models import SemanticLayer, SemanticView

    SemanticLayer.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    layer_uuid: uuid.UUID = uuid.uuid4()
    session.execute(
        SemanticLayer.__table__.insert().values(  # pylint: disable=no-member
            uuid=layer_uuid, name="Source", type="test"
        )
    )
    for view_id in (42, 43):
        session.execute(
            SemanticView.__table__.insert().values(  # pylint: disable=no-member
                id=view_id, name=f"View {view_id}", semantic_layer_uuid=layer_uuid
            )
        )
    session.commit()
    dao: MagicMock = mocker.patch(
        "superset.commands.semantic_layer.delete.SemanticLayerDAO"
    )
    dao.find_by_uuid.return_value = MagicMock(uuid=layer_uuid)
    mocker.patch(
        "superset.commands.semantic_layer.delete.current_user_can_modify_object",
        return_value=True,
    )

    exc_info: pytest.ExceptionInfo[SemanticLayerDeleteViewsExistFailedError]
    with pytest.raises(SemanticLayerDeleteViewsExistFailedError) as exc_info:
        DeleteSemanticLayerCommand(str(layer_uuid)).run()

    assert exc_info.value.status == 422
    assert str(exc_info.value) == (
        "This semantic layer still contains 2 semantic views. "
        "Delete them before deleting the semantic layer."
    )
    dao.delete.assert_not_called()
    sv: sa.Table = SemanticView.__table__  # pylint: disable=no-member
    assert session.scalar(sa.select(sa.func.count()).select_from(sv)) == 2


def _semantic_tables_with_foreign_keys() -> sa.engine.Engine:
    """Create the metadata tables in SQLite with foreign keys enforced."""
    from superset.semantic_layers.models import SemanticLayer

    engine: sa.engine.Engine = sa.create_engine("sqlite://")
    sa.event.listen(
        engine,
        "connect",
        lambda dbapi_connection, _: dbapi_connection.execute("PRAGMA foreign_keys=ON"),
    )
    SemanticLayer.metadata.create_all(engine)  # pylint: disable=no-member
    return engine


def test_semantic_view_layer_foreign_key_refuses_layer_delete() -> None:
    """The database refuses to delete a layer that still owns a view."""
    import uuid

    from sqlalchemy.exc import IntegrityError

    from superset.semantic_layers.models import SemanticLayer, SemanticView

    engine: sa.engine.Engine = _semantic_tables_with_foreign_keys()
    sl: sa.Table = SemanticLayer.__table__  # pylint: disable=no-member
    sv: sa.Table = SemanticView.__table__  # pylint: disable=no-member
    layer_uuid: uuid.UUID = uuid.uuid4()
    with engine.begin() as connection:
        connection.execute(
            sl.insert().values(uuid=layer_uuid, name="Source", type="test")
        )
        connection.execute(
            sv.insert().values(id=1, name="View", semantic_layer_uuid=layer_uuid)
        )
    with pytest.raises(IntegrityError), engine.begin() as connection:
        connection.execute(sl.delete().where(sl.c.uuid == layer_uuid))
    with engine.connect() as connection:
        assert connection.scalar(sa.select(sa.func.count()).select_from(sv)) == 1
    engine.dispose()


def test_semantic_layer_orm_delete_leaves_loaded_views_alone() -> None:
    """The ORM neither deletes nor orphans loaded views when a layer is deleted."""
    import uuid

    from sqlalchemy.exc import IntegrityError

    from superset.semantic_layers.models import SemanticLayer, SemanticView

    engine: sa.engine.Engine = _semantic_tables_with_foreign_keys()
    layer_uuid: uuid.UUID = uuid.uuid4()
    with engine.begin() as connection:
        connection.execute(
            SemanticLayer.__table__.insert().values(  # pylint: disable=no-member
                uuid=layer_uuid, name="Source", type="test"
            )
        )
        connection.execute(
            SemanticView.__table__.insert().values(  # pylint: disable=no-member
                id=1, name="View", semantic_layer_uuid=layer_uuid
            )
        )
    with Session(engine) as orm_session:
        layer: SemanticLayer | None = orm_session.get(SemanticLayer, layer_uuid)
        assert layer is not None
        assert [view.id for view in layer.semantic_views] == [1]
        deleted_views: list[int] = []

        def record_view_delete(
            _mapper: object, _connection: object, target: SemanticView
        ) -> None:
            deleted_views.append(target.id)

        sa.event.listen(SemanticView, "before_delete", record_view_delete)
        try:
            orm_session.delete(layer)
            with pytest.raises(IntegrityError):
                orm_session.flush()
        finally:
            sa.event.remove(SemanticView, "before_delete", record_view_delete)
        assert deleted_views == []
    with engine.connect() as connection:
        assert (
            connection.scalar(
                sa.select(SemanticView.__table__.c.semantic_layer_uuid)  # pylint: disable=no-member
            )
            == layer_uuid
        )
    engine.dispose()


def test_delete_semantic_layer_view_added_after_check_is_kept(
    mocker: MockerFixture,
) -> None:
    """A view the count missed makes the layer delete fail; the view survives."""
    import uuid

    from superset.commands.semantic_layer.exceptions import (
        SemanticLayerDeleteViewsExistFailedError,
    )
    from superset.semantic_layers.models import SemanticLayer, SemanticView

    engine: sa.engine.Engine = _semantic_tables_with_foreign_keys()
    layer_uuid: uuid.UUID = uuid.uuid4()
    with engine.begin() as connection:
        connection.execute(
            SemanticLayer.__table__.insert().values(  # pylint: disable=no-member
                uuid=layer_uuid, name="Source", type="test"
            )
        )
        connection.execute(
            SemanticView.__table__.insert().values(  # pylint: disable=no-member
                id=1, name="View", semantic_layer_uuid=layer_uuid
            )
        )
    orm_session: Session = Session(engine)
    mocker.patch("superset.db.session", orm_session)
    # Stand in for a view created between the count and the delete.
    mocker.patch(
        "superset.commands.semantic_layer.delete._layer_view_states",
        return_value=(0, 0),
    )
    mocker.patch(
        "superset.commands.semantic_layer.delete.current_user_can_modify_object",
        return_value=True,
    )
    layer: SemanticLayer | None = orm_session.get(SemanticLayer, layer_uuid)
    assert layer is not None
    mocker.patch.object(layer, "raise_for_access")
    dao: MagicMock = mocker.patch(
        "superset.commands.semantic_layer.delete.SemanticLayerDAO"
    )
    dao.find_by_uuid.return_value = layer
    dao.delete.side_effect = lambda items: [orm_session.delete(i) for i in items]

    with pytest.raises(SemanticLayerDeleteViewsExistFailedError):
        DeleteSemanticLayerCommand(str(layer_uuid)).run()

    orm_session.close()
    with engine.connect() as connection:
        sv: sa.Table = SemanticView.__table__  # pylint: disable=no-member
        assert connection.scalar(sa.select(sa.func.count()).select_from(sv)) == 1
    engine.dispose()
