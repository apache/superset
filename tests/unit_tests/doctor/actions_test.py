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
from __future__ import annotations

from collections.abc import Iterator
from dataclasses import asdict, replace
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

import pytest
from flask import current_app
from flask_appbuilder import Model
from pytest_mock import MockerFixture
from sqlalchemy.orm import Session

from superset import security_manager
from superset.app import SupersetApp
from superset.connectors.sqla.models import SqlaTable
from superset.doctor import actions
from superset.doctor.actions import (
    ActionError,
    AppliedChange,
    apply_suggestion,
    recent,
    StaleError,
    Suggestion,
    undo,
)
from superset.doctor.events import scan_range
from superset.extensions import db
from superset.models.core import Database, Log
from superset.models.slice import Slice
from superset.utils import json
from superset.utils.core import override_user

OBJ_UUID = uuid4()
BASELINE, APPLIED = uuid4(), uuid4()


@pytest.fixture
def target(mocker: MockerFixture) -> SimpleNamespace:
    """A fake chart type whose DAO returns one chart with cache_timeout=None."""
    obj = SimpleNamespace(id=1, uuid=OBJ_UUID, cache_timeout=None)
    fake = SimpleNamespace(
        obj=obj,
        model=MagicMock(),
        dao=MagicMock(**{"find_by_id.return_value": obj}),
        update=MagicMock(),
        restore=MagicMock(),
        lock=mocker.patch.object(actions, "_lock"),
    )
    mocker.patch.dict(
        actions.OBJECTS,
        {"chart": (fake.model, fake.dao, fake.update, fake.restore)},
    )
    mocker.patch.object(actions, "capture_enabled", return_value=True)
    mocker.patch.object(actions, "is_feature_enabled", return_value=True)
    # Log ids, of which apply records the newest.
    mocker.patch.object(actions, "scan_range", return_value=range(5, 43))
    # Live version before and after the update.
    mocker.patch.object(
        actions, "current_live_version_uuid", side_effect=[BASELINE, APPLIED]
    )
    mocker.patch.object(
        actions,
        "list_versions",
        return_value=[{"version_uuid": BASELINE}, {"version_uuid": APPLIED}],
    )
    return fake


def suggestion(current: Any = None, proposed: Any = 3600) -> Suggestion:
    return Suggestion("chart", 1, "cache_timeout", current, proposed, "hot", "f1")


def test_apply_goes_through_update_command_and_records_versions(
    target: SimpleNamespace,
) -> None:
    record = apply_suggestion(suggestion())

    target.update.assert_called_once_with(1, {"cache_timeout": 3600})
    target.update.return_value.run.assert_called_once()
    assert record.object_uuid == str(OBJ_UUID)
    assert record.restore_version_uuid == str(BASELINE)
    assert record.applied_version_uuid == str(APPLIED)
    assert not record.concurrent_edit


@pytest.mark.parametrize(
    ("before", "versions", "concurrent"),
    [
        # An edit saved between the read before the update and the update.
        (BASELINE, [BASELINE, "other", APPLIED], True),
        # First edit under version history: the update wrote the baseline.
        (None, [BASELINE, APPLIED], False),
        (None, [BASELINE, "other", APPLIED], True),
    ],
)
def test_apply_reports_a_concurrent_edit(
    target: SimpleNamespace,
    mocker: MockerFixture,
    before: UUID | None,
    versions: list[Any],
    concurrent: bool,
) -> None:
    mocker.patch.object(
        actions, "current_live_version_uuid", side_effect=[before, APPLIED]
    )
    mocker.patch.object(
        actions, "list_versions", return_value=[{"version_uuid": v} for v in versions]
    )

    record = apply_suggestion(suggestion())

    assert record.concurrent_edit is concurrent
    assert bool(record.warning) is concurrent
    # Undo restores the version directly before the change, keeping that edit.
    assert record.restore_version_uuid == str(versions[-2])


def test_apply_refuses_stale_value(target: SimpleNamespace) -> None:
    target.obj.cache_timeout = 60
    with pytest.raises(StaleError, match="is now 60; it was not set"):
        apply_suggestion(suggestion(current=None))
    target.update.assert_not_called()


def test_apply_refuses_a_value_changed_since_the_check(
    target: SimpleNamespace,
) -> None:
    # The confirmation read 60 at click time, but the check saw None.
    target.obj.cache_timeout = 60
    with pytest.raises(StaleError, match="own value is now 60, the check saw not"):
        apply_suggestion(suggestion(current=60), expected=None)
    target.update.assert_not_called()


def test_apply_to_a_chart_that_inherits_its_timeout(target: SimpleNamespace) -> None:
    # The chart's own column is NULL and the check saw no own value (null),
    # though the timeout in effect, from the dataset, may be 900.
    apply_suggestion(suggestion(current=None), expected=None)
    target.update.assert_called_once()


def test_apply_refuses_an_effective_value_sent_as_expected(
    target: SimpleNamespace,
) -> None:
    # The chart's own column is NULL, but the check reported 900: the value in
    # effect, not the chart's own, so it is refused with a clear message.
    with pytest.raises(StaleError, match="own value is now not set, the check saw 900"):
        apply_suggestion(suggestion(current=None), expected=900)
    target.update.assert_not_called()


def test_apply_records_the_newest_log_id(target: SimpleNamespace) -> None:
    assert apply_suggestion(suggestion()).log_id == 42


def test_apply_records_the_effective_value(target: SimpleNamespace) -> None:
    assert apply_suggestion(suggestion(), effective=10).effective == 10


def test_apply_refuses_no_op_change(target: SimpleNamespace) -> None:
    with pytest.raises(ActionError, match="nothing to do"):
        apply_suggestion(suggestion(current=None, proposed=None))
    target.update.assert_not_called()


def test_apply_reads_live_version_before_and_after_update(
    target: SimpleNamespace, mocker: MockerFixture
) -> None:
    calls: list[str] = []
    target.update.return_value.run.side_effect = lambda: calls.append("update")

    def live_version(*args: Any) -> UUID:
        calls.append("version")
        return APPLIED

    mocker.patch.object(actions, "current_live_version_uuid", side_effect=live_version)
    # The change is saved, so it is a success with a warning, not an error.
    record = apply_suggestion(suggestion())
    assert "no new version was recorded" in record.warning
    assert record.applied_version_uuid == record.restore_version_uuid == ""
    assert calls == ["version", "update", "version"]


def test_apply_refuses_without_version_history_flag(
    target: SimpleNamespace, mocker: MockerFixture
) -> None:
    mocker.patch.object(actions, "is_feature_enabled", return_value=False)
    with pytest.raises(ActionError, match="VERSION_HISTORY"):
        apply_suggestion(suggestion())
    target.update.assert_not_called()


def test_undo_refuses_without_version_history_flag(
    target: SimpleNamespace, mocker: MockerFixture
) -> None:
    mocker.patch.object(actions, "is_feature_enabled", return_value=False)
    with pytest.raises(ActionError, match="VERSION_HISTORY"):
        undo(record())
    target.restore.assert_not_called()


def test_apply_refuses_without_version_capture(
    target: SimpleNamespace, mocker: MockerFixture
) -> None:
    mocker.patch.object(actions, "capture_enabled", return_value=False)
    with pytest.raises(ActionError, match="capture is off"):
        apply_suggestion(suggestion())
    target.update.assert_not_called()


@pytest.mark.parametrize(
    "kwargs",
    [
        {"proposed": -2},
        {"proposed": True},
        {"proposed": "60"},
    ],
)
def test_apply_rejects_invalid_values(
    target: SimpleNamespace, kwargs: dict[str, Any]
) -> None:
    with pytest.raises(ActionError):
        apply_suggestion(suggestion(**kwargs))
    target.update.assert_not_called()


def test_apply_rejects_other_fields_and_types(target: SimpleNamespace) -> None:
    with pytest.raises(ActionError, match="field"):
        apply_suggestion(Suggestion("chart", 1, "params", None, 1))
    with pytest.raises(ActionError, match="object type"):
        apply_suggestion(Suggestion("dashboard", 1, "cache_timeout", None, 1))


def record(stale: bool = False) -> AppliedChange:
    return AppliedChange(
        suggestion(),
        str(OBJ_UUID),
        str(APPLIED),
        str(BASELINE),
        "2026-12-09",
        stale=stale,
    )


OLDER, RESTORED = uuid4(), uuid4()
FIELD_CHANGE = [{"path": ["cache_timeout"]}]


def history(*entries: tuple[UUID, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    return [{"version_uuid": u, "changes": c} for u, c in entries]


def undo_with(
    mocker: MockerFixture,
    before: list[dict[str, Any]],
    live: list[UUID],
    after: list[dict[str, Any]] | None = None,
) -> None:
    mocker.patch.object(actions, "list_versions", side_effect=[before, after])
    mocker.patch.object(actions, "current_live_version_uuid", side_effect=live)


def test_undo_restores_previous_version(
    target: SimpleNamespace, mocker: MockerFixture
) -> None:
    pair = history((BASELINE, []), (APPLIED, FIELD_CHANGE))
    undo_with(mocker, pair, [APPLIED, APPLIED])
    assert undo(record()) == {"value": None, "warning": ""}
    target.restore.assert_called_once_with(OBJ_UUID, BASELINE)
    target.restore.return_value.run.assert_called_once()


def test_undo_refuses_an_older_version(
    target: SimpleNamespace, mocker: MockerFixture
) -> None:
    undo_with(
        mocker,
        history((OLDER, []), (BASELINE, FIELD_CHANGE), (APPLIED, FIELD_CHANGE)),
        [APPLIED],
    )
    forged = replace(record(), restore_version_uuid=str(OLDER))
    with pytest.raises(ActionError, match="not the version before"):
        undo(forged)
    target.restore.assert_not_called()


@pytest.mark.parametrize(
    "changes",
    [[{"path": ["slice_name"]}], [*FIELD_CHANGE, {"path": ["params", "x"]}], []],
)
def test_undo_refuses_a_version_that_changed_other_fields(
    target: SimpleNamespace, mocker: MockerFixture, changes: list[dict[str, Any]]
) -> None:
    undo_with(mocker, history((BASELINE, []), (APPLIED, changes)), [APPLIED])
    with pytest.raises(ActionError, match="alone"):
        undo(record())
    target.restore.assert_not_called()


def test_undo_refuses_an_unknown_applied_version(
    target: SimpleNamespace, mocker: MockerFixture
) -> None:
    undo_with(mocker, history((BASELINE, [])), [APPLIED])
    with pytest.raises(ActionError, match="does not match"):
        undo(record())
    target.restore.assert_not_called()


def test_undo_refuses_after_a_later_edit(
    target: SimpleNamespace, mocker: MockerFixture
) -> None:
    pair = history((BASELINE, []), (APPLIED, FIELD_CHANGE))
    undo_with(mocker, pair, [uuid4()])
    with pytest.raises(StaleError, match="changed after"):
        undo(record())
    target.restore.assert_not_called()


def test_undo_refuses_an_edit_that_lands_after_the_checks(
    target: SimpleNamespace, mocker: MockerFixture
) -> None:
    pair = history((BASELINE, []), (APPLIED, FIELD_CHANGE))
    # Still the applied version at the checks, edited by the time the row is
    # locked: nothing is restored.
    undo_with(mocker, pair, [APPLIED, uuid4()])
    with pytest.raises(StaleError, match="edited while the undo ran"):
        undo(record())
    target.lock.assert_called_once()
    target.restore.assert_not_called()


def test_undo_refuses_a_different_object_with_the_same_id(
    target: SimpleNamespace,
) -> None:
    target.obj.uuid = uuid4()
    with pytest.raises(actions.ActionNotFoundError):
        undo(record())
    target.restore.assert_not_called()


# ---- event log fixtures ---------------------------------------------------

NOW = datetime(2026, 12, 9, 12, 0)


@pytest.fixture
def logs(session: Session, target: SimpleNamespace, mocker: MockerFixture) -> Session:
    Log.__table__.create(session.get_bind())
    mocker.patch.object(actions, "scan_range", scan_range)
    return session


def add_events(
    session: Session, at: datetime, count: int, slice_id: int = 1, **fields: Any
) -> None:
    for _ in range(count):
        session.add(
            Log(
                action="ChartDataRestApi.data",
                slice_id=slice_id,
                dttm=at,
                json=json.dumps(fields),
            )
        )
    session.flush()


# ---- recent ----------------------------------------------------------------

# The request body a refused apply logs, with no applied record.
SUGGESTION_FIELDS: dict[str, Any] = {
    "object_type": "chart",
    "object_id": 1,
    "proposed": 3600,
}


def add_action(
    session: Session, action: str, at: datetime = NOW, **fields: Any
) -> None:
    session.add(Log(action=action, dttm=at, json=json.dumps(fields)))
    session.flush()


@pytest.fixture
def applied(logs: Session, mocker: MockerFixture) -> Session:
    mocker.patch.object(
        actions,
        "list_versions",
        return_value=history((BASELINE, []), (APPLIED, FIELD_CHANGE)),
    )
    mocker.patch.object(actions, "current_live_version_uuid", return_value=APPLIED)
    return logs


def test_recent_lists_an_applied_change(applied: Session) -> None:
    add_action(applied, actions.APPLY_ACTION, applied=asdict(record()))
    assert recent(now=NOW)["changes"] == [asdict(record())]


def test_recent_leaves_out_undone_refused_and_old_changes(applied: Session) -> None:
    add_action(applied, actions.APPLY_ACTION, **SUGGESTION_FIELDS)  # refused
    add_action(
        applied,
        actions.APPLY_ACTION,
        NOW - timedelta(days=31),
        applied=asdict(record()),
    )
    assert recent(now=NOW)["changes"] == []

    add_action(applied, actions.APPLY_ACTION, applied=asdict(record()))
    add_action(applied, actions.UNDO_ACTION, undone=str(APPLIED))
    assert recent(now=NOW)["changes"] == []


def test_recent_keeps_only_the_newest_change_per_object(applied: Session) -> None:
    older = replace(record(), applied_version_uuid=str(uuid4()))
    add_action(applied, actions.APPLY_ACTION, applied=asdict(older))
    add_action(applied, actions.APPLY_ACTION, applied=asdict(record()))
    assert recent(now=NOW)["changes"] == [asdict(record())]


def test_recent_leaves_out_a_change_not_in_the_version_history(
    applied: Session, mocker: MockerFixture
) -> None:
    mocker.patch.object(actions, "list_versions", return_value=history((OLDER, [])))
    add_action(applied, actions.APPLY_ACTION, applied=asdict(record()))
    assert recent(now=NOW)["changes"] == []


def test_recent_lists_a_change_edited_since_as_stale(
    applied: Session, mocker: MockerFixture
) -> None:
    # Edited or restored after the change, so undo would be refused.
    mocker.patch.object(actions, "current_live_version_uuid", return_value=uuid4())
    add_action(applied, actions.APPLY_ACTION, applied=asdict(record()))
    assert recent(now=NOW)["changes"] == [asdict(record(stale=True))]


def test_recent_reports_a_capped_read(applied: Session, mocker: MockerFixture) -> None:
    mocker.patch.object(actions, "RECENT_LIMIT", 1)
    add_action(applied, actions.APPLY_ACTION, applied=asdict(record()))
    assert "newest 1 apply" in recent(now=NOW)["notes"][0]


def test_recent_reads_only_the_newest_scan_cap_ids(
    applied: Session, mocker: MockerFixture
) -> None:
    mocker.patch.dict(current_app.config, {"DOCTOR_THRESHOLDS": {"scan_cap": 5}})
    add_action(applied, actions.APPLY_ACTION, applied=asdict(record()))
    add_events(applied, NOW, 20, is_cached=[True])
    # The apply is older than the newest 5 ids: left out, and reported.
    result = recent(now=NOW)
    assert result["changes"] == []
    assert result["capped"] is True


def test_recent_is_not_capped_when_all_ids_are_read(applied: Session) -> None:
    add_action(applied, actions.APPLY_ACTION, applied=asdict(record()))
    assert recent(now=NOW)["capped"] is False


# ---- round trip on real version history -------------------------------------


@pytest.fixture
def capture_session(app: SupersetApp) -> Iterator[Session]:
    Model.metadata.create_all(db.engine)
    yield db.session()
    db.session.remove()
    Model.metadata.drop_all(db.engine)


@pytest.mark.parametrize(
    "app", [{"SQLALCHEMY_DATABASE_URI": "sqlite://"}], indirect=True
)
def test_apply_and_undo_round_trip(
    capture_session: Session, mocker: MockerFixture
) -> None:
    # The change-record listeners are not registered in unit tests, so the
    # versions carry no changed paths; add the one the update command writes.
    real = actions.list_versions

    def with_changes(*args: Any, **kwargs: Any) -> Any:
        versions = real(*args, **kwargs)
        for v in versions or []:
            if v["operation_type"] == "update":
                v["changes"] = [{"path": ["cache_timeout"]}]
        return versions

    mocker.patch.object(actions, "list_versions", side_effect=with_changes)
    dataset = SqlaTable(
        table_name="events",
        database=Database(database_name="db", sqlalchemy_uri="sqlite://"),
    )
    user = security_manager.user_model(
        username="admin", first_name="a", last_name="b", email="a@b.c"
    )
    capture_session.add_all([dataset, user])
    capture_session.flush()
    chart = Slice(
        slice_name="c",
        viz_type="table",
        datasource_type="table",
        datasource_id=dataset.id,
        params="{}",
    )
    capture_session.add(chart)
    capture_session.commit()
    chart_id = chart.id

    with (
        override_user(user),
        patch.object(security_manager, "raise_for_editorship"),
        patch.object(security_manager, "can_access_all_datasources", return_value=True),
        patch.object(security_manager, "can_access_all_databases", return_value=True),
    ):
        applied = apply_suggestion(
            Suggestion("chart", chart_id, "cache_timeout", None, 3600)
        )
        capture_session.expire_all()
        assert capture_session.get(Slice, chart_id).cache_timeout == 3600
        assert UUID(applied.restore_version_uuid) != UUID(applied.applied_version_uuid)

        assert undo(applied) == {"value": None, "warning": ""}
        capture_session.expire_all()
        assert capture_session.get(Slice, chart_id).cache_timeout is None

        # The restore is a new version, so undoing twice is refused.
        with pytest.raises(StaleError):
            undo(applied)
