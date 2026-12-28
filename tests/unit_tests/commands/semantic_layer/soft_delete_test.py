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
"""Archive, restore and layer rules for semantic views under SOFT_DELETE."""

import uuid
from datetime import datetime
from typing import Any

import pytest
import sqlalchemy as sa
from pytest_mock import MockerFixture
from sqlalchemy.orm import Session

from superset.commands.semantic_layer.delete import (
    BulkDeleteSemanticViewCommand,
    DeleteSemanticLayerCommand,
    DeleteSemanticViewCommand,
)
from superset.commands.semantic_layer.exceptions import (
    SemanticDeleteDependentsError,
    SemanticLayerDeleteSoftDeletedViewsExistFailedError,
    SemanticLayerDeleteViewsExistFailedError,
    SemanticViewForbiddenError,
    SemanticViewLogicalDuplicateError,
    SemanticViewNotFoundError,
)
from superset.commands.semantic_layer.restore import RestoreSemanticViewCommand
from superset.models.helpers import skip_visibility_filter
from superset.models.slice import Slice
from superset.reports.models import ReportSchedule
from superset.semantic_layers.models import SemanticLayer, SemanticView
from tests.unit_tests.conftest import with_feature_flags

LAYER_UUID: uuid.UUID = uuid.UUID("00000000-0000-0000-0000-0000000000aa")


@pytest.fixture
def seeded(session: Session, mocker: MockerFixture) -> Session:
    """One layer with view 42; charts and reports are added per test."""
    Slice.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    session.execute(
        SemanticLayer.__table__.insert().values(  # pylint: disable=no-member
            uuid=LAYER_UUID, name="Source", type="test"
        )
    )
    session.execute(
        SemanticView.__table__.insert().values(  # pylint: disable=no-member
            id=42,
            uuid=uuid.uuid4(),
            name="View",
            semantic_layer_uuid=LAYER_UUID,
            configuration="{}",
            created_by_fk=7,
        )
    )
    session.commit()
    mocker.patch(
        "superset.commands.semantic_layer.delete.current_user_can_modify_object",
        return_value=True,
    )
    mocker.patch("superset.security_manager.can_access", return_value=True)
    mocker.patch("superset.security_manager.is_admin", return_value=True)
    mocker.patch.object(SemanticView, "raise_for_access", return_value=None)
    mocker.patch.object(SemanticLayer, "raise_for_access", return_value=None)
    return session


def _deleted_at(session: Session, view_id: int = 42) -> datetime | None:
    """Read deleted_at from the table, bypassing the visibility listener."""
    table: sa.Table = SemanticView.__table__  # pylint: disable=no-member
    return session.execute(
        sa.select(table.c.deleted_at).where(table.c.id == view_id)
    ).scalar_one_or_none()


def _add_chart(session: Session, chart_id: int = 901) -> None:
    """Add a live chart on view 42."""
    session.execute(
        Slice.__table__.insert().values(  # pylint: disable=no-member
            id=chart_id,
            slice_name="Revenue",
            datasource_type="semantic_view",
            datasource_id=42,
        )
    )
    session.commit()


def _add_report(session: Session) -> None:
    """Add an active report on the chart on view 42."""
    _add_chart(session)
    session.execute(
        ReportSchedule.__table__.insert().values(  # pylint: disable=no-member
            id=5,
            type="Report",
            name="Weekly",
            crontab="0 0 * * *",
            active=True,
            chart_id=901,
            creation_method="alerts_reports",
        )
    )
    session.commit()


def _archive(session: Session, view_id: int = 42) -> None:
    """Archive a view directly in the table."""
    table: sa.Table = SemanticView.__table__  # pylint: disable=no-member
    session.execute(
        table.update().where(table.c.id == view_id).values(deleted_at=datetime.now())
    )
    session.commit()


@with_feature_flags(SOFT_DELETE=True)
def test_delete_view_with_charts_archives_it(seeded: Session) -> None:
    """With soft delete on, a view used by charts is archived, not refused."""
    _add_chart(seeded)

    DeleteSemanticViewCommand(42).run()

    assert _deleted_at(seeded) is not None
    assert seeded.query(SemanticView).filter_by(id=42).one_or_none() is None


@with_feature_flags(SOFT_DELETE=True)
def test_bulk_delete_views_with_charts_archives_them(seeded: Session) -> None:
    """Bulk delete archives too."""
    _add_chart(seeded)

    BulkDeleteSemanticViewCommand([42]).run()

    assert _deleted_at(seeded) is not None


@with_feature_flags(SOFT_DELETE=True)
def test_archive_is_refused_while_an_active_report_uses_the_view(
    seeded: Session,
) -> None:
    """Only alerts and reports block an archive; they are the only dependents."""
    _add_report(seeded)

    exc_info: pytest.ExceptionInfo[SemanticDeleteDependentsError]
    with pytest.raises(SemanticDeleteDependentsError) as exc_info:
        DeleteSemanticViewCommand(42).run()

    assert exc_info.value.total == 1
    assert [item["type"] for item in exc_info.value.dependents] == ["report"]
    assert _deleted_at(seeded) is None


@with_feature_flags(SOFT_DELETE=False)
def test_flag_off_keeps_the_full_dependents_guard(seeded: Session) -> None:
    """With soft delete off, charts still refuse the permanent delete."""
    _add_chart(seeded)

    with pytest.raises(SemanticDeleteDependentsError):
        DeleteSemanticViewCommand(42).run()

    with skip_visibility_filter(seeded, SemanticView):
        assert seeded.query(SemanticView).filter_by(id=42).one_or_none() is not None


@with_feature_flags(SOFT_DELETE=True)
def test_layer_with_only_archived_views_is_refused_with_its_own_message(
    seeded: Session,
) -> None:
    """Archived views also block a layer delete, with Recently Archived guidance."""
    _archive(seeded)

    exc_info: pytest.ExceptionInfo[SemanticLayerDeleteSoftDeletedViewsExistFailedError]
    with pytest.raises(SemanticLayerDeleteSoftDeletedViewsExistFailedError) as exc_info:
        DeleteSemanticLayerCommand(str(LAYER_UUID)).run()

    assert exc_info.value.status == 422
    assert "Recently Archived" in str(exc_info.value)


@with_feature_flags(SOFT_DELETE=False)
def test_layer_with_archived_views_says_to_turn_soft_delete_on(
    seeded: Session,
) -> None:
    """With soft delete off, the guidance points at the flag instead."""
    _archive(seeded)

    exc_info: pytest.ExceptionInfo[SemanticLayerDeleteViewsExistFailedError]
    with pytest.raises(SemanticLayerDeleteViewsExistFailedError) as exc_info:
        DeleteSemanticLayerCommand(str(LAYER_UUID)).run()

    assert exc_info.value.status == 422
    assert "Turn soft delete back on" in str(exc_info.value)
    assert "Open Recently Archived" not in str(exc_info.value)


@with_feature_flags(SOFT_DELETE=True)
def test_restore_brings_the_view_back(seeded: Session, mocker: MockerFixture) -> None:
    """The creator (or an admin) restores an archived view with its identity."""
    _archive(seeded)
    mocker.patch(
        "superset.commands.semantic_layer.restore.current_user_can_modify_object",
        return_value=True,
    )
    view_uuid: Any = seeded.execute(
        sa.select(SemanticView.__table__.c.uuid)  # pylint: disable=no-member
    ).scalar_one()

    RestoreSemanticViewCommand(str(view_uuid)).run()

    assert _deleted_at(seeded) is None


@with_feature_flags(SOFT_DELETE=True)
def test_restore_is_forbidden_outside_the_audience(
    seeded: Session, mocker: MockerFixture
) -> None:
    """Someone who could not delete the view cannot restore it."""
    _archive(seeded)
    mocker.patch(
        "superset.commands.semantic_layer.restore.current_user_can_modify_object",
        return_value=False,
    )
    view_uuid: Any = seeded.execute(
        sa.select(SemanticView.__table__.c.uuid)  # pylint: disable=no-member
    ).scalar_one()

    with pytest.raises(SemanticViewForbiddenError):
        RestoreSemanticViewCommand(str(view_uuid)).run()
    assert _deleted_at(seeded) is not None


@with_feature_flags(SOFT_DELETE=True)
def test_restore_refuses_a_live_twin(seeded: Session, mocker: MockerFixture) -> None:
    """A live view with the same name, layer and configuration blocks restore."""
    _archive(seeded)
    seeded.execute(
        SemanticView.__table__.insert().values(  # pylint: disable=no-member
            id=43,
            uuid=uuid.uuid4(),
            name="View",
            semantic_layer_uuid=LAYER_UUID,
            configuration="{}",
        )
    )
    seeded.commit()
    mocker.patch(
        "superset.commands.semantic_layer.restore.current_user_can_modify_object",
        return_value=True,
    )
    view_uuid: Any = seeded.execute(
        sa.select(SemanticView.__table__.c.uuid).where(  # pylint: disable=no-member
            SemanticView.__table__.c.id == 42  # pylint: disable=no-member
        )
    ).scalar_one()

    with pytest.raises(SemanticViewLogicalDuplicateError):
        RestoreSemanticViewCommand(str(view_uuid)).run()
    assert _deleted_at(seeded) is not None


@with_feature_flags(SOFT_DELETE=True)
def test_restore_of_a_live_view_is_not_found(
    seeded: Session, mocker: MockerFixture
) -> None:
    """Only archived views can be restored."""
    view_uuid: Any = seeded.execute(
        sa.select(SemanticView.__table__.c.uuid)  # pylint: disable=no-member
    ).scalar_one()

    with pytest.raises(SemanticViewNotFoundError):
        RestoreSemanticViewCommand(str(view_uuid)).run()


def test_restore_audience_clause_never_matches_anonymous_callers() -> None:
    """A missing user id must not match views whose creator was deleted."""
    clause: Any = SemanticView.restore_audience_clause(None)
    assert str(clause.compile(compile_kwargs={"literal_binds": True})) in {
        "false",
        "0 = 1",
    }


def test_restore_audience_clause_matches_the_creator() -> None:
    """The archive audience of a view is its creator."""
    clause: Any = SemanticView.restore_audience_clause(7)
    assert "created_by_fk" in str(clause)


def test_dependents_for_unused_view_is_empty(seeded: Session) -> None:
    """A view nobody uses reports no dependents and no blocking reports."""
    from superset.commands.semantic_layer.delete import semantic_view_dependents

    result: dict[str, Any] = semantic_view_dependents(42)
    assert result["total"] == 0
    assert result["blocking_reports"]["total"] == 0


def test_dependents_report_blocking_reports(seeded: Session) -> None:
    """The dependents read lists charts and flags the reports that block."""
    from superset.commands.semantic_layer.delete import semantic_view_dependents

    _add_report(seeded)
    result: dict[str, Any] = semantic_view_dependents(42)
    assert result["total"] == 2
    assert result["blocking_reports"]["total"] == 1
    assert [item["type"] for item in result["blocking_reports"]["dependents"]] == [
        "report"
    ]


@with_feature_flags(SOFT_DELETE=True)
def test_an_archived_view_holds_its_slot(seeded: Session) -> None:
    """The twin lookup finds archived views, so they still block a duplicate."""
    from superset.daos.semantic_layer import SemanticViewDAO

    _archive(seeded)

    twin: SemanticView | None = SemanticViewDAO.find_twin("View", str(LAYER_UUID), {})

    assert twin is not None
    assert twin.id == 42
    assert not SemanticViewDAO.validate_uniqueness("View", str(LAYER_UUID), {})


@pytest.mark.parametrize(
    ("audience", "soft_delete", "archived_answer"),
    [(True, True, True), (False, True, False), (True, False, False)],
)
def test_archived_twin_is_disclosed_only_to_its_audience(
    mocker: MockerFixture, audience: bool, soft_delete: bool, archived_answer: bool
) -> None:
    """Others get the live-twin answer, so the response reveals no archive."""
    from superset.commands.semantic_layer.exceptions import (
        SemanticViewSoftDeletedTwinExistsError,
    )
    from superset.commands.semantic_layer.utils import twin_error

    mocker.patch(
        "superset.commands.semantic_layer.utils.current_user_can_modify_object",
        return_value=audience,
    )
    mocker.patch(
        "superset.commands.semantic_layer.utils.is_feature_enabled",
        return_value=soft_delete,
    )
    twin: SemanticView = SemanticView(
        uuid=uuid.UUID(int=5), deleted_at=datetime(2026, 1, 1)
    )

    error: Exception = twin_error(twin, "live twin")

    if archived_answer:
        assert isinstance(error, SemanticViewSoftDeletedTwinExistsError)
        assert error.status == 422
        assert "Recently Archived" in str(error)
    else:
        assert isinstance(error, ValueError)
        assert str(error) == "live twin"


def test_live_twin_keeps_the_existing_error() -> None:
    """A live duplicate is refused as before."""
    from superset.commands.semantic_layer.utils import twin_error

    error: Exception = twin_error(SemanticView(deleted_at=None), "live twin")

    assert isinstance(error, ValueError)
    assert str(error) == "live twin"


@with_feature_flags(SOFT_DELETE=True)
def test_purge_is_forbidden_outside_the_audience(
    seeded: Session, mocker: MockerFixture
) -> None:
    """Someone who may not delete the view cannot purge it either."""
    from superset.commands.purge import PurgeArchivedCommand
    from superset.exceptions import SupersetSecurityException
    from superset.semantic_layers.api import _SEMANTIC_VIEW_PURGE_BINDING

    _archive(seeded)
    security: Any = mocker.patch(
        "superset.commands.utils.security_manager", new=mocker.MagicMock()
    )
    security.raise_for_editorship.side_effect = SupersetSecurityException(
        mocker.MagicMock()
    )
    security.current_user = object()
    force_purge: Any = mocker.patch("superset.commands.purge.ForcePurgeCommand")
    view_uuid: Any = seeded.execute(
        sa.select(SemanticView.__table__.c.uuid)  # pylint: disable=no-member
    ).scalar_one()

    with pytest.raises(SemanticViewForbiddenError):
        PurgeArchivedCommand(str(view_uuid), _SEMANTIC_VIEW_PURGE_BINDING).run()

    force_purge.assert_not_called()
    assert _deleted_at(seeded) is not None
