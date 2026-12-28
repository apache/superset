# Licensed to the Apache Software Foundation (ASF) under one
# or more contributor license agreements.  See the NOTICE file
# distributed with this work for additional information
# regarding copyright ownership.  The ASF licenses this file to you under
# the Apache License, Version 2.0 (the "License"); you may not
# use this file except in compliance with the License.  You may obtain
# a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing,
# software distributed under the License is distributed on an
# "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied.  See the License for the
# specific language governing permissions and limitations
# under the License.

import os
import time
from collections.abc import Iterator
from datetime import datetime, timedelta, tzinfo
from typing import cast, Self
from unittest.mock import patch
from uuid import UUID

import pytest
from pytest_mock import MockerFixture
from sqlalchemy.orm.session import Session
from superset_core.tasks.types import TaskProperties, TaskScope, TaskStatus

from superset.commands.tasks.exceptions import TaskNotAbortableError
from superset.models.tasks import Task
from superset.tasks.utils import (
    get_active_dedup_key,
    get_finished_dedup_key,
    naive_utcnow,
    STATUS_CURSOR_LAG,
)

# Test constants
TASK_UUID = UUID("e7765491-40c1-4f35-a4f5-06308e79310e")
TASK_ID = 42
TEST_TASK_TYPE = "test_type"
TEST_TASK_KEY = "test-key"
TEST_USER_ID = 1


def create_task(
    session: Session,
    *,
    task_id: int | None = None,
    task_uuid: UUID | None = None,
    task_key: str = TEST_TASK_KEY,
    task_type: str = TEST_TASK_TYPE,
    scope: TaskScope = TaskScope.PRIVATE,
    status: TaskStatus = TaskStatus.PENDING,
    user_id: int | None = TEST_USER_ID,
    properties: TaskProperties | None = None,
    use_finished_dedup_key: bool = False,
) -> Task:
    """Helper to create a task with sensible defaults for testing."""
    if use_finished_dedup_key:
        dedup_key = get_finished_dedup_key(task_uuid or TASK_UUID)
    else:
        dedup_key = get_active_dedup_key(
            scope=scope,
            task_type=task_type,
            task_key=task_key,
            user_id=user_id,
        )

    task = Task(
        task_type=task_type,
        task_key=task_key,
        scope=scope.value,
        status=status.value,
        dedup_key=dedup_key,
        user_id=user_id,
    )
    if task_id is not None:
        task.id = task_id
    if task_uuid:
        task.uuid = task_uuid
    if properties:
        task.update_properties(properties)

    session.add(task)
    session.flush()
    return task


@pytest.fixture
def session_with_task(session: Session) -> Iterator[Session]:
    """Create a session with Task and TaskSubscriber tables."""
    from superset.models.task_subscribers import TaskSubscriber

    engine = session.get_bind()
    Task.metadata.create_all(engine)
    TaskSubscriber.metadata.create_all(engine)

    yield session
    session.rollback()


@pytest.fixture
def non_utc_host(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Run the test on a host west of UTC, where local time and UTC differ.

    CI runners are on UTC, where a host-local ``changed_on`` or cursor looks the
    same as a UTC one.
    """
    if not hasattr(time, "tzset"):
        pytest.skip("Changing the process timezone requires tzset")
    try:
        with monkeypatch.context() as env:
            env.setenv("TZ", "America/New_York")
            time.tzset()
            # ``tzset`` falls back to UTC silently when the zone is unknown.
            assert time.localtime().tm_gmtoff != 0
            yield
    finally:
        # The context has put ``TZ`` back by here; make the process re-read it.
        time.tzset()


def test_find_by_task_key_active(session_with_task: Session) -> None:
    """Test finding active task by task_key"""
    from superset.daos.tasks import TaskDAO

    create_task(session_with_task)

    result = TaskDAO.find_by_task_key(
        task_type=TEST_TASK_TYPE,
        task_key=TEST_TASK_KEY,
        scope=TaskScope.PRIVATE,
        user_id=TEST_USER_ID,
    )

    assert result is not None
    assert result.task_key == TEST_TASK_KEY
    assert result.task_type == TEST_TASK_TYPE
    assert result.status == TaskStatus.PENDING.value
    # A task with no declared prerequisites has empty dependencies
    assert result.depends_on == []


def test_find_one_or_none_refreshes_stale_task(session_with_task: Session) -> None:
    """TaskDAO fetches refresh identity-map state after external-style updates."""
    from superset.daos.tasks import TaskDAO

    create_task(session_with_task, task_uuid=TASK_UUID, task_key="stale-task")

    loaded = TaskDAO.find_one_or_none(uuid=TASK_UUID, skip_base_filter=True)
    assert loaded is not None
    assert loaded.status == TaskStatus.PENDING.value

    TaskDAO.conditional_status_update(
        task_uuid=TASK_UUID,
        new_status=TaskStatus.IN_PROGRESS,
        expected_status=TaskStatus.PENDING,
        set_started_at=True,
    )

    # The atomic update uses synchronize_session=False, matching worker status
    # transitions. Without force_fetch, the identity-map instance remains stale.
    assert loaded.status == TaskStatus.PENDING.value

    refreshed = TaskDAO.find_one_or_none(uuid=TASK_UUID, skip_base_filter=True)

    assert refreshed is loaded
    assert refreshed.status == TaskStatus.IN_PROGRESS.value


def test_find_by_task_key_not_found(session_with_task: Session) -> None:
    """Test finding task by task_key returns None when not found"""
    from superset.daos.tasks import TaskDAO

    result = TaskDAO.find_by_task_key(
        task_type=TEST_TASK_TYPE,
        task_key="nonexistent-key",
        scope=TaskScope.PRIVATE,
        user_id=TEST_USER_ID,
    )

    assert result is None


def test_find_by_task_key_finished_not_found(session_with_task: Session) -> None:
    """Test that find_by_task_key returns None for finished tasks.

    Finished tasks have a different dedup_key format (UUID-based),
    so they won't be found by the active task lookup.
    """
    from superset.daos.tasks import TaskDAO

    create_task(
        session_with_task,
        task_key="finished-key",
        status=TaskStatus.SUCCESS,
        use_finished_dedup_key=True,
        task_uuid=TASK_UUID,
    )

    # Should not find SUCCESS task via active lookup
    result = TaskDAO.find_by_task_key(
        task_type=TEST_TASK_TYPE,
        task_key="finished-key",
        scope=TaskScope.PRIVATE,
        user_id=TEST_USER_ID,
    )
    assert result is None


def test_create_task_success(session_with_task: Session) -> None:
    """Test successful task creation."""
    from superset.daos.tasks import TaskDAO

    result = TaskDAO.create_task(
        task_type=TEST_TASK_TYPE,
        task_key=TEST_TASK_KEY,
        scope=TaskScope.PRIVATE,
        user_id=TEST_USER_ID,
    )

    assert result is not None
    assert result.task_key == TEST_TASK_KEY
    assert result.task_type == TEST_TASK_TYPE
    assert result.status == TaskStatus.PENDING.value
    assert isinstance(result, Task)


def test_create_task_with_user_id(session_with_task: Session) -> None:
    """Test task creation with explicit user_id."""
    from superset.daos.tasks import TaskDAO

    result = TaskDAO.create_task(
        task_type=TEST_TASK_TYPE,
        task_key="user-task",
        scope=TaskScope.PRIVATE,
        user_id=42,
    )

    assert result is not None
    assert result.user_id == 42
    # Creator should be auto-subscribed
    assert len(result.subscribers) == 1
    assert result.subscribers[0].user_id == 42


def test_create_task_with_properties(session_with_task: Session) -> None:
    """Test task creation with properties."""
    from superset.daos.tasks import TaskDAO

    result = TaskDAO.create_task(
        task_type=TEST_TASK_TYPE,
        task_key="props-task",
        scope=TaskScope.PRIVATE,
        user_id=TEST_USER_ID,
        properties={"timeout": 300},
    )

    assert result is not None
    assert result.properties_dict.get("timeout") == 300


def test_abort_task_pending_success(session_with_task: Session) -> None:
    """Test successful abort of pending task - goes directly to ABORTED"""
    from superset.daos.tasks import TaskDAO

    task = create_task(
        session_with_task,
        task_key="pending-task",
        status=TaskStatus.PENDING,
    )

    result = TaskDAO.abort_task(task.uuid, skip_base_filter=True)

    assert result is not None
    assert result.status == TaskStatus.ABORTED.value


def test_abort_task_in_progress_abortable(session_with_task: Session) -> None:
    """Test abort of in-progress task with abort handler.

    Should transition to ABORTING status.
    """
    from superset.daos.tasks import TaskDAO

    task = create_task(
        session_with_task,
        task_key="abortable-task",
        status=TaskStatus.IN_PROGRESS,
        properties={"is_abortable": True},
    )

    result = TaskDAO.abort_task(task.uuid, skip_base_filter=True)

    assert result is not None
    # Should set status to ABORTING, not ABORTED
    assert result.status == TaskStatus.ABORTING.value


def test_abort_task_in_progress_not_abortable(session_with_task: Session) -> None:
    """Test abort of in-progress task without abort handler - raises error"""
    from superset.daos.tasks import TaskDAO

    task = create_task(
        session_with_task,
        task_key="non-abortable-task",
        status=TaskStatus.IN_PROGRESS,
        properties={"is_abortable": False},
    )

    with pytest.raises(TaskNotAbortableError):
        TaskDAO.abort_task(task.uuid, skip_base_filter=True)


def test_abort_task_in_progress_is_abortable_none(session_with_task: Session) -> None:
    """Test abort of in-progress task with is_abortable not set - raises error"""
    from superset.daos.tasks import TaskDAO

    task = create_task(
        session_with_task,
        task_key="no-abortable-prop-task",
        status=TaskStatus.IN_PROGRESS,
        # Empty properties - no is_abortable key
    )

    with pytest.raises(TaskNotAbortableError):
        TaskDAO.abort_task(task.uuid, skip_base_filter=True)


def test_abort_task_already_aborting(session_with_task: Session) -> None:
    """Test abort of already aborting task - idempotent success"""
    from superset.daos.tasks import TaskDAO

    task = create_task(
        session_with_task,
        task_key="aborting-task",
        status=TaskStatus.ABORTING,
    )

    result = TaskDAO.abort_task(task.uuid, skip_base_filter=True)

    # Idempotent - returns task without error
    assert result is not None
    assert result.status == TaskStatus.ABORTING.value


def test_abort_task_not_found(session_with_task: Session) -> None:
    """Test abort fails when task not found"""
    from superset.daos.tasks import TaskDAO

    result = TaskDAO.abort_task(UUID("00000000-0000-0000-0000-000000000000"))

    assert result is None


def test_abort_task_already_finished(session_with_task: Session) -> None:
    """Test abort fails when task already finished"""
    from superset.daos.tasks import TaskDAO

    task = create_task(
        session_with_task,
        task_key="finished-task",
        status=TaskStatus.SUCCESS,
        use_finished_dedup_key=True,
        task_uuid=TASK_UUID,
    )

    result = TaskDAO.abort_task(task.uuid, skip_base_filter=True)

    assert result is None


def _move_status_after_lookup(
    mocker: MockerFixture,
    new_status: TaskStatus,
    expected_status: TaskStatus,
) -> None:
    """Make the worker's status update land right after abort_task loads the task,
    i.e. between the lookup and the status check."""
    from superset.daos.tasks import TaskDAO

    original_find = TaskDAO.find_one_or_none

    def find_then_worker_update(*args, **kwargs):
        found = original_find(*args, **kwargs)
        assert TaskDAO.conditional_status_update(
            task_uuid=TASK_UUID,
            new_status=new_status,
            expected_status=expected_status,
        )
        return found

    mocker.patch.object(
        TaskDAO, "find_one_or_none", side_effect=find_then_worker_update
    )


def _stored_status(session: Session) -> str:
    from sqlalchemy import select

    return session.execute(
        select(Task.status).where(Task.uuid == TASK_UUID)
    ).scalar_one()


def test_abort_task_does_not_overwrite_concurrent_success(
    session_with_task: Session, mocker: MockerFixture
) -> None:
    """A task that finishes after the cancel loaded it as PENDING is left as
    SUCCESS instead of being rewritten to ABORTED."""
    from superset.daos.tasks import TaskDAO

    create_task(
        session_with_task,
        task_uuid=TASK_UUID,
        task_key="finishes-during-abort",
        status=TaskStatus.PENDING,
    )
    _move_status_after_lookup(
        mocker, new_status=TaskStatus.SUCCESS, expected_status=TaskStatus.PENDING
    )

    result = TaskDAO.abort_task(TASK_UUID, skip_base_filter=True)
    session_with_task.flush()

    assert result is None
    assert _stored_status(session_with_task) == TaskStatus.SUCCESS.value


def test_abort_task_uses_concurrent_in_progress_status(
    session_with_task: Session, mocker: MockerFixture
) -> None:
    """A task that a worker starts after the cancel loaded it as PENDING is moved
    to ABORTING (so its abort handler runs), not straight to ABORTED while the
    body keeps running."""
    from superset.daos.tasks import TaskDAO

    create_task(
        session_with_task,
        task_uuid=TASK_UUID,
        task_key="starts-during-abort",
        status=TaskStatus.PENDING,
        properties={"is_abortable": True},
    )
    _move_status_after_lookup(
        mocker, new_status=TaskStatus.IN_PROGRESS, expected_status=TaskStatus.PENDING
    )

    result = TaskDAO.abort_task(TASK_UUID, skip_base_filter=True)
    session_with_task.flush()

    assert result is not None
    assert result.status == TaskStatus.ABORTING.value
    assert _stored_status(session_with_task) == TaskStatus.ABORTING.value


def test_add_subscriber(session_with_task: Session) -> None:
    """Test adding a subscriber to a task"""
    from superset.daos.tasks import TaskDAO

    task = create_task(
        session_with_task,
        task_key="shared-task",
        scope=TaskScope.SHARED,
        user_id=None,
    )

    # Add subscriber
    result = TaskDAO.add_subscriber(task.id, user_id=TEST_USER_ID)
    assert result is True

    # Verify subscriber was added
    session_with_task.refresh(task)
    assert len(task.subscribers) == 1
    assert task.subscribers[0].user_id == TEST_USER_ID


def test_add_subscriber_idempotent(session_with_task: Session) -> None:
    """Test adding same subscriber twice is idempotent"""
    from superset.daos.tasks import TaskDAO

    task = create_task(
        session_with_task,
        task_key="shared-task-2",
        scope=TaskScope.SHARED,
        user_id=None,
    )

    # Add subscriber twice
    result1 = TaskDAO.add_subscriber(task.id, user_id=TEST_USER_ID)
    result2 = TaskDAO.add_subscriber(task.id, user_id=TEST_USER_ID)

    assert result1 is True
    assert result2 is False  # Already subscribed

    # Verify only one subscriber
    session_with_task.refresh(task)
    assert len(task.subscribers) == 1


def test_get_subscriber_principals(session_with_task: Session) -> None:
    """get_subscriber_principals returns subscriber identities."""
    from superset.daos.tasks import TaskDAO

    task = create_task(
        session_with_task,
        task_key="shared-subscriber-principals",
        scope=TaskScope.SHARED,
        user_id=None,
    )
    TaskDAO.add_subscriber(task.id, user_id=7)
    TaskDAO.add_guest_subscriber(task.id, guest_key="guest:abc")

    subscribers = TaskDAO.get_subscriber_principals(task.id)

    assert subscribers == [
        {"principal_type": "user", "sub": "7"},
        {"principal_type": "guest", "sub": "guest:abc"},
    ]


def test_add_guest_subscriber_full_length_key(session_with_task: Session) -> None:
    """A realistic guest key (``guest:`` + 64-char SHA256 hex = 70 chars) persists.

    Regression guard for the guest_key column width: the real key from
    superset.tasks.guest is 70 chars, so a String(64) column would error/truncate.
    """
    from superset.daos.tasks import TaskDAO

    task = create_task(
        session_with_task,
        task_key="shared-guest-len",
        scope=TaskScope.SHARED,
        user_id=None,
    )
    guest_key = "guest:" + "a" * 64  # mirrors superset.tasks.guest (70 chars)

    assert TaskDAO.add_guest_subscriber(task.id, guest_key=guest_key) is True

    session_with_task.refresh(task)
    assert task.subscribers[0].guest_key == guest_key


def test_get_subscriber_principals_empty(session_with_task: Session) -> None:
    """get_subscriber_principals returns [] for a task with no subscribers."""
    from superset.daos.tasks import TaskDAO

    task = create_task(
        session_with_task,
        task_key="no-subs",
        scope=TaskScope.SHARED,
        user_id=None,
    )

    assert TaskDAO.get_subscriber_principals(task.id) == []


def test_subscribed_at_defaults_per_insert(session_with_task: Session) -> None:
    """``subscribed_at`` is evaluated at insert time, not at class definition."""
    from superset.models.task_subscribers import TaskSubscriber
    from superset.tasks.utils import naive_utcnow

    task = create_task(
        session_with_task,
        task_key="default-subscribed-at",
        scope=TaskScope.SHARED,
        user_id=None,
    )

    before = naive_utcnow()
    subscription = TaskSubscriber(task_id=task.id, user_id=TEST_USER_ID)
    session_with_task.add(subscription)
    session_with_task.flush()

    assert subscription.subscribed_at >= before


def test_remove_subscriber(session_with_task: Session) -> None:
    """Test removing a subscriber from a task"""
    from superset.daos.tasks import TaskDAO

    task = create_task(
        session_with_task,
        task_key="shared-task-3",
        scope=TaskScope.SHARED,
        user_id=None,
    )

    TaskDAO.add_subscriber(task.id, user_id=TEST_USER_ID)
    session_with_task.refresh(task)
    assert len(task.subscribers) == 1

    # Remove subscriber
    result = TaskDAO.remove_subscriber(task.id, user_id=TEST_USER_ID)

    assert result is not None
    assert len(result.subscribers) == 0


def test_remove_subscriber_not_subscribed(session_with_task: Session) -> None:
    """Test removing non-existent subscriber returns None"""
    from superset.daos.tasks import TaskDAO

    task = create_task(
        session_with_task,
        task_key="shared-task-4",
        scope=TaskScope.SHARED,
        user_id=None,
    )

    # Try to remove non-existent subscriber
    result = TaskDAO.remove_subscriber(task.id, user_id=999)

    assert result is None


def test_get_status(session_with_task: Session, mocker: MockerFixture) -> None:
    """Test get_status returns status string when task found by UUID"""
    from superset.daos.tasks import TaskDAO
    from superset.models.task_subscribers import TaskSubscriber

    # get_status enforces the TaskFilter, so the polling user must be
    # authenticated and subscribed to see the task.
    mocker.patch("superset.tasks.filters.get_user_id", return_value=TEST_USER_ID)
    mocker.patch("superset.security_manager.is_admin", return_value=False)

    task = create_task(
        session_with_task,
        task_uuid=TASK_UUID,
        task_key="status-task",
        status=TaskStatus.IN_PROGRESS,
    )
    session_with_task.add(TaskSubscriber(task_id=task.id, user_id=TEST_USER_ID))
    session_with_task.flush()

    result = TaskDAO.get_status(task.uuid)

    assert result == TaskStatus.IN_PROGRESS.value


def test_get_status_not_found(session_with_task: Session) -> None:
    """Test get_status returns None when task not found"""
    from superset.daos.tasks import TaskDAO

    result = TaskDAO.get_status(UUID("00000000-0000-0000-0000-000000000000"))

    assert result is None


def test_conditional_status_update_non_terminal_state_keeps_dedup_key(
    session_with_task: Session,
) -> None:
    """Test that conditional_status_update preserves dedup_key for
    non-terminal transitions"""
    from superset.daos.tasks import TaskDAO

    # Create task in PENDING state
    task = create_task(
        session_with_task,
        task_uuid=TASK_UUID,
        task_key="non-terminal-test-task",
        status=TaskStatus.PENDING,
    )

    # Store original active dedup_key
    original_dedup_key = task.dedup_key

    # Transition to non-terminal state (IN_PROGRESS)
    result = TaskDAO.conditional_status_update(
        task_uuid=TASK_UUID,
        new_status=TaskStatus.IN_PROGRESS,
        expected_status=TaskStatus.PENDING,
        set_started_at=True,
    )

    # Should succeed
    assert result is True

    # Refresh task and verify dedup_key was NOT changed
    session_with_task.refresh(task)
    assert task.status == TaskStatus.IN_PROGRESS.value
    assert task.dedup_key == original_dedup_key  # Should remain the same
    assert task.started_at is not None


@pytest.mark.parametrize(
    "terminal_state",
    [
        TaskStatus.SUCCESS,
        TaskStatus.FAILURE,
        TaskStatus.ABORTED,
        TaskStatus.TIMED_OUT,
    ],
)
def test_conditional_status_update_terminal_state_updates_dedup_key(
    session_with_task: Session, terminal_state: TaskStatus
) -> None:
    """Test that terminal states (SUCCESS, FAILURE, ABORTED, TIMED_OUT)
    update dedup_key"""
    from superset.daos.tasks import TaskDAO

    task = create_task(
        session_with_task,
        task_uuid=TASK_UUID,
        task_key=f"terminal-test-{terminal_state.value}",
        status=TaskStatus.IN_PROGRESS,
    )

    original_dedup_key = task.dedup_key
    expected_finished_key = get_finished_dedup_key(TASK_UUID)

    # Transition to terminal state
    result = TaskDAO.conditional_status_update(
        task_uuid=TASK_UUID,
        new_status=terminal_state,
        expected_status=TaskStatus.IN_PROGRESS,
        set_ended_at=True,
    )

    assert result is True, f"Failed to update to {terminal_state.value}"

    # Verify dedup_key was updated
    session_with_task.refresh(task)
    assert task.status == terminal_state.value
    assert task.dedup_key == expected_finished_key, (
        f"dedup_key not updated for {terminal_state.value}"
    )
    assert task.dedup_key != original_dedup_key, (
        f"dedup_key should have changed for {terminal_state.value}"
    )


def test_conditional_status_update_set_heartbeat_stamps_only_on_success(
    session_with_task: Session,
) -> None:
    """Only a successful claim can write the first heartbeat."""
    from superset.daos.tasks import TaskDAO

    task = create_task(
        session_with_task,
        task_uuid=TASK_UUID,
        task_key="heartbeat-claim-task",
        status=TaskStatus.PENDING,
    )
    assert task.last_heartbeat is None

    assert TaskDAO.conditional_status_update(
        task_uuid=TASK_UUID,
        new_status=TaskStatus.IN_PROGRESS,
        expected_status=TaskStatus.PENDING,
        set_started_at=True,
        set_heartbeat=True,
    )
    session_with_task.refresh(task)
    assert task.status == TaskStatus.IN_PROGRESS.value
    first_heartbeat = task.last_heartbeat
    assert first_heartbeat is not None

    # Give the owner a stale heartbeat so a late refresh is visible even when
    # both claims run in the same second of the database clock.
    stale_heartbeat = first_heartbeat - timedelta(minutes=5)
    task.last_heartbeat = stale_heartbeat
    session_with_task.flush()

    assert not TaskDAO.conditional_status_update(
        task_uuid=TASK_UUID,
        new_status=TaskStatus.IN_PROGRESS,
        expected_status=TaskStatus.PENDING,
        set_started_at=True,
        set_heartbeat=True,
    )
    session_with_task.refresh(task)
    assert task.last_heartbeat == stale_heartbeat


def test_add_dependencies_bulk_inserts_edges(session_with_task: Session) -> None:
    """add_dependencies bulk-inserts edges; Task.depends_on resolves them."""
    from superset.daos.tasks import TaskDAO

    parent1 = create_task(session_with_task, task_key="parent1")
    parent2 = create_task(session_with_task, task_key="parent2")
    child = create_task(session_with_task, task_key="child")

    TaskDAO.add_dependencies(child.id, [parent1.id, parent2.id])

    # Task.depends_on resolves to the prerequisite Task entities
    session_with_task.refresh(child)
    assert {t.id for t in child.depends_on} == {parent1.id, parent2.id}
    # Prerequisites themselves have no dependencies
    assert parent1.depends_on == []


def test_add_dependencies_empty_is_noop(session_with_task: Session) -> None:
    """add_dependencies with no ids does nothing."""
    from superset.daos.tasks import TaskDAO

    task = create_task(session_with_task, task_key="lonely")
    TaskDAO.add_dependencies(task.id, [])
    session_with_task.refresh(task)
    assert task.depends_on == []


@pytest.mark.usefixtures("non_utc_host")
def test_get_statuses_changed_since_baseline_returns_no_statuses(
    session_with_task: Session, mocker: MockerFixture
) -> None:
    """Without a cursor the call establishes a baseline: no statuses, fresh cursor."""
    from superset.daos.tasks import TaskDAO

    mocker.patch("superset.security_manager.is_admin", return_value=True)
    mocker.patch("superset.tasks.filters.get_user_id", return_value=TEST_USER_ID)

    create_task(session_with_task, task_key="baseline-task")
    before = naive_utcnow()

    statuses, cursor = TaskDAO.get_statuses_changed_since(None)

    assert statuses == {}
    # The cursor is floored to whole seconds (metastore datetime precision, e.g.
    # MySQL DATETIME) and lags by one second, so compare against a baseline
    # adjusted the same way.
    assert cursor.microsecond == 0
    assert cursor >= before.replace(microsecond=0) - STATUS_CURSOR_LAG
    assert cursor <= naive_utcnow()


def test_get_statuses_changed_since_redelivers_task_on_the_cursor_boundary(
    session_with_task: Session, mocker: MockerFixture
) -> None:
    """The ``>=`` bound re-delivers a task whose changed_on equals the cursor.

    Re-delivery is idempotent for the client, whereas a strict ``>`` would drop a
    transition landing exactly on the boundary and hang the poller.
    """
    from superset.daos.tasks import TaskDAO

    mocker.patch("superset.security_manager.is_admin", return_value=True)
    mocker.patch("superset.tasks.filters.get_user_id", return_value=TEST_USER_ID)

    boundary = datetime(2026, 8, 26, 12, 0, 0)
    task = create_task(
        session_with_task,
        task_uuid=TASK_UUID,
        task_key="boundary-task",
        status=TaskStatus.IN_PROGRESS,
        properties={"progress_percent": 0.25},
    )
    task.changed_on = boundary
    session_with_task.flush()

    statuses, _ = TaskDAO.get_statuses_changed_since(boundary)

    assert statuses == {
        str(TASK_UUID): {"status": TaskStatus.IN_PROGRESS.value, "progress": 0.25}
    }


def test_get_statuses_changed_since_tolerates_non_dict_properties(
    session_with_task: Session, mocker: MockerFixture
) -> None:
    """A properties column holding a JSON scalar yields ``progress: None``, not an
    exception — one malformed row must not fail the polling endpoint."""
    from superset.daos.tasks import TaskDAO

    mocker.patch("superset.security_manager.is_admin", return_value=True)
    mocker.patch("superset.tasks.filters.get_user_id", return_value=TEST_USER_ID)

    boundary = datetime(2026, 8, 26, 12, 0, 0)
    task = create_task(
        session_with_task,
        task_uuid=TASK_UUID,
        task_key="scalar-properties-task",
        status=TaskStatus.IN_PROGRESS,
    )
    task.properties = "42"
    task.changed_on = boundary
    session_with_task.flush()

    statuses, _ = TaskDAO.get_statuses_changed_since(boundary)

    assert statuses[str(TASK_UUID)] == {
        "status": TaskStatus.IN_PROGRESS.value,
        "progress": None,
    }


def test_get_statuses_changed_since_cursor_advances_when_nothing_changed(
    session_with_task: Session, mocker: MockerFixture
) -> None:
    """The next cursor is the server clock, so it advances even on an empty batch.

    Deriving it from ``max(changed_on)`` would freeze the watermark on an idle
    in-progress task, re-fetching that row on every poll forever.
    """
    from superset.daos.tasks import TaskDAO

    mocker.patch("superset.security_manager.is_admin", return_value=True)
    mocker.patch("superset.tasks.filters.get_user_id", return_value=TEST_USER_ID)

    stale = datetime(2020, 1, 1, 0, 0, 0)
    task = create_task(session_with_task, task_key="idle-task")
    task.changed_on = stale
    session_with_task.flush()

    _, first_cursor = TaskDAO.get_statuses_changed_since(stale)
    statuses, second_cursor = TaskDAO.get_statuses_changed_since(first_cursor)

    assert statuses == {}
    assert second_cursor >= first_cursor > stale


def test_get_statuses_changed_since_narrows_by_task_type(
    session_with_task: Session, mocker: MockerFixture
) -> None:
    """``task_type`` restricts the result to a single kind of task."""
    from superset.daos.tasks import TaskDAO

    mocker.patch("superset.security_manager.is_admin", return_value=True)
    mocker.patch("superset.tasks.filters.get_user_id", return_value=TEST_USER_ID)

    boundary = datetime(2026, 8, 26, 12, 0, 0)
    tracked = create_task(
        session_with_task,
        task_uuid=TASK_UUID,
        task_key="tracked",
        task_type="tracked_type",
    )
    other = create_task(session_with_task, task_key="other", task_type="other_type")
    tracked.changed_on = boundary
    other.changed_on = boundary
    session_with_task.flush()

    statuses, _ = TaskDAO.get_statuses_changed_since(boundary, task_type="tracked_type")

    assert list(statuses) == [str(TASK_UUID)]


def test_set_properties_and_payload_preserves_subscription_state(
    session_with_task: Session,
) -> None:
    """An executor whole-blob write keeps the policy-owned subscription subtree.

    Models a browser tab joining a SHARED task after the worker snapshotted the
    properties at pickup: the executor's next write must not drop the tab.
    """
    from superset.daos.tasks import TaskDAO

    task = create_task(
        session_with_task,
        task_uuid=TASK_UUID,
        task_key="preserve-subscription",
        properties={"is_abortable": False},
    )
    executor_snapshot = task.properties_dict.copy()  # worker pickup: no tabs yet

    TaskDAO.merge_subscription_state(task, {"consumers": ["user:1:tabA"]})
    session_with_task.flush()

    executor_snapshot["is_abortable"] = True
    executor_snapshot["private"] = {"task": {"cancel_query_id": "q1"}}
    assert TaskDAO.set_properties_and_payload(
        TASK_UUID,
        properties=executor_snapshot,
    )

    session_with_task.expire_all()
    fresh = session_with_task.query(Task).filter(Task.uuid == TASK_UUID).one()
    private = fresh.properties_dict["private"]
    assert fresh.properties_dict["is_abortable"] is True
    assert private["task"] == {"cancel_query_id": "q1"}
    assert private["subscription"] == {"consumers": ["user:1:tabA"]}


def test_persist_cancellation_preserves_subscription_state(
    session_with_task: Session,
) -> None:
    """Replacing or clearing a running task's cancel handle keeps its tab consumers.

    The chart-data executor rewrites the handle as its query moves from one
    operation to the next; a tab that joined the SHARED task after the worker
    picked it up must survive those writes.
    """
    from superset.daos.tasks import TaskDAO
    from superset.tasks.context import TaskContext

    task = create_task(
        session_with_task,
        task_uuid=TASK_UUID,
        task_key="persist-cancellation",
        properties={"is_abortable": True},
    )
    ctx = TaskContext(task)  # worker pickup: no tabs yet

    TaskDAO.merge_subscription_state(task, {"consumers": ["user:1:tabA"]})
    session_with_task.flush()

    ctx.persist_cancellation(7, "aaaaaaaaaaaaaaaa:0000000000000001")
    ctx.persist_cancellation(7, None)

    session_with_task.expire_all()
    fresh = session_with_task.query(Task).filter(Task.uuid == TASK_UUID).one()
    private = fresh.properties_dict["private"]
    assert fresh.properties_dict["is_abortable"] is True
    assert private["task"] == {"cancel_database_id": 7, "cancel_query_id": None}
    assert private["subscription"] == {"consumers": ["user:1:tabA"]}


def test_conditional_status_update_preserves_subscription_state(
    session_with_task: Session,
) -> None:
    """A terminal transition carrying properties keeps the subscription subtree."""
    from superset.daos.tasks import TaskDAO

    task = create_task(
        session_with_task,
        task_uuid=TASK_UUID,
        task_key="terminal-preserve-subscription",
        status=TaskStatus.IN_PROGRESS,
    )
    TaskDAO.merge_subscription_state(task, {"consumers": ["user:1:tabA"]})
    session_with_task.flush()

    assert TaskDAO.conditional_status_update(
        task_uuid=TASK_UUID,
        new_status=TaskStatus.FAILURE,
        expected_status=TaskStatus.IN_PROGRESS,
        properties={"error_message": "boom"},
        set_ended_at=True,
    )

    session_with_task.expire_all()
    fresh = session_with_task.query(Task).filter(Task.uuid == TASK_UUID).one()
    assert fresh.status == TaskStatus.FAILURE.value
    assert fresh.properties_dict["error_message"] == "boom"
    assert fresh.properties_dict["private"]["subscription"] == {
        "consumers": ["user:1:tabA"]
    }


def test_merge_subscription_state_keeps_executor_written_keys(
    session_with_task: Session,
) -> None:
    """A policy write lands on top of what the executor committed meanwhile.

    The caller's entity is stale (loaded before the executor's write); the merge
    must refresh first so the executor's keys survive the flush.
    """
    from superset.daos.tasks import TaskDAO

    task = create_task(
        session_with_task,
        task_uuid=TASK_UUID,
        task_key="merge-keeps-executor-keys",
        properties={"is_abortable": False},
    )
    # Executor writes while the caller still holds the pre-write entity.
    assert TaskDAO.set_properties_and_payload(
        TASK_UUID,
        properties={
            "is_abortable": True,
            "private": {"task": {"cancel_query_id": "q1"}},
        },
    )
    assert task.properties_dict["is_abortable"] is False  # stale copy

    TaskDAO.merge_subscription_state(task, {"consumers": ["user:1:tabA"]})
    session_with_task.flush()

    session_with_task.expire_all()
    fresh = session_with_task.query(Task).filter(Task.uuid == TASK_UUID).one()
    assert fresh.properties_dict["is_abortable"] is True
    assert fresh.properties_dict["private"]["task"] == {"cancel_query_id": "q1"}
    assert fresh.properties_dict["private"]["subscription"] == {
        "consumers": ["user:1:tabA"]
    }


def test_merge_subscription_state_on_detached_task_merges_in_memory() -> None:
    """A bare model (no session) is merged in memory, keeping other namespaces."""
    from superset.daos.tasks import TaskDAO

    task = Task()
    task.update_properties({"private": {"task": {"cancel_query_id": "q1"}}})
    TaskDAO.merge_subscription_state(task, {"consumers": ["user:1:tabA"]})
    assert task.properties_dict["private"] == {
        "task": {"cancel_query_id": "q1"},
        "subscription": {"consumers": ["user:1:tabA"]},
    }


def test_chart_policy_join_during_execution_survives_executor_write(
    session_with_task: Session,
) -> None:
    """End-to-end shape of the bug: a second tab joins while the worker runs.

    Tab A submits, the worker snapshots the properties, tab B joins, then the
    worker flags the task abortable. Afterwards both tabs must still be routed
    and tab A's detach must not abort the task tab B is waiting on.
    """
    from superset.daos.tasks import TaskDAO
    from superset.tasks.async_queries import ChartQueryConsumerPolicy

    policy = ChartQueryConsumerPolicy()
    task = create_task(
        session_with_task,
        task_uuid=TASK_UUID,
        task_key="join-during-execution",
        properties={"is_abortable": False},
    )
    policy.on_subscribe(task, principal="user:1", client_ref="tabA")
    session_with_task.flush()
    executor_snapshot = task.properties_dict.copy()  # worker pickup: sees tab A

    policy.on_subscribe(task, principal="user:1", client_ref="tabB")
    session_with_task.flush()

    executor_snapshot["is_abortable"] = True  # ctx._set_abortable() write
    assert TaskDAO.set_properties_and_payload(
        TASK_UUID,
        properties=executor_snapshot,
    )

    session_with_task.expire_all()
    fresh = session_with_task.query(Task).filter(Task.uuid == TASK_UUID).one()
    assert fresh.properties_dict["is_abortable"] is True
    assert policy.routing_channels(fresh) == ["user:1:tabA", "user:1:tabB"]
    assert policy.on_unsubscribe(fresh, principal="user:1", client_ref="tabA") is False


def test_find_by_uuids_share_locks_prerequisites(mocker: MockerFixture) -> None:
    """Prerequisites are share-locked so the prune job cannot delete them mid-submit"""
    from superset.daos.tasks import TaskDAO

    query = mocker.patch.object(TaskDAO, "_query").return_value
    query.filter.return_value.with_for_update.return_value.all.return_value = []

    assert TaskDAO.find_by_uuids([TASK_UUID]) == []

    query.filter.return_value.with_for_update.assert_called_once_with(
        read=True, key_share=True
    )


def test_find_unclaimed_returns_only_old_pending_tasks_no_worker_picked_up(
    session_with_task: Session,
) -> None:
    """A PENDING task with no heartbeat past the queue timeout is returned.

    Recent, heartbeating, Celery-id-carrying, running and DAG-deferred tasks are
    not.
    """
    from superset.daos.tasks import TaskDAO

    long_ago = datetime.now() - timedelta(days=2)
    lost = create_task(session_with_task, task_key="lost")
    recent = create_task(session_with_task, task_key="recent")
    claimed = create_task(session_with_task, task_key="claimed")
    picked_up = create_task(
        session_with_task,
        task_key="picked_up",
        properties=cast(
            TaskProperties, {"private": {"framework": {"celery_task_id": "c-1"}}}
        ),
    )
    running = create_task(
        session_with_task, task_key="running", status=TaskStatus.IN_PROGRESS
    )
    dependent = create_task(session_with_task, task_key="dependent")
    just_done = create_task(
        session_with_task, task_key="just_done", status=TaskStatus.SUCCESS
    )
    backing_off = create_task(session_with_task, task_key="backing_off")
    for task in (lost, claimed, picked_up, running, dependent, just_done, backing_off):
        task.created_on = long_ago
    recent.created_on = datetime.now()
    claimed.last_heartbeat = datetime.now()
    just_done.ended_at = naive_utcnow()
    session_with_task.flush()
    # The dependent waits on a prerequisite that is still running.
    TaskDAO.add_dependencies(dependent.id, [running.id])
    # This one is in its retry backoff right after a long prerequisite finished.
    TaskDAO.add_dependencies(backing_off.id, [just_done.id])

    assert TaskDAO.find_unclaimed(3600) == [lost.uuid]


def test_find_unclaimed_does_not_fail_a_task_early_at_dst_spring_forward(
    session_with_task: Session,
    mocker: MockerFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A task queued at 01:59 EST is not past a 1h timeout at 03:00 EDT."""
    from superset.daos.tasks import TaskDAO

    if not hasattr(time, "tzset"):
        pytest.skip("Changing the process timezone requires tzset")
    try:
        with monkeypatch.context() as env:
            env.setenv("TZ", "America/New_York")
            time.tzset()
            # 03:00 EDT is 07:00 UTC, one real minute after 01:59 EST.
            clock = mocker.patch("superset.daos.tasks.datetime")
            clock.now.return_value = datetime(2026, 3, 8, 3, 0)
            mocker.patch.object(
                TaskDAO, "_db_utcnow", return_value=datetime(2026, 3, 8, 7, 0)
            )
            queued = create_task(session_with_task, task_key="queued")
            queued.created_on = datetime(2026, 3, 8, 1, 59)
            session_with_task.flush()

            assert TaskDAO.find_unclaimed(3600) == []
    finally:
        time.tzset()


def test_find_unclaimed_does_not_fail_a_task_early_at_dst_fall_back(
    session_with_task: Session,
    mocker: MockerFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A task queued at 01:10 EST is not past a 1h timeout at 01:20 EST."""
    from superset.daos.tasks import TaskDAO

    if not hasattr(time, "tzset"):
        pytest.skip("Changing the process timezone requires tzset")
    try:
        with monkeypatch.context() as env:
            env.setenv("TZ", "America/New_York")
            time.tzset()
            # 01:20 EST is 06:20 UTC. One hour earlier the local clock also read
            # 01:20, in EDT, which is later than the task's 01:10.
            clock = mocker.patch("superset.daos.tasks.datetime")
            clock.now.return_value = datetime(2026, 11, 1, 1, 20)
            mocker.patch.object(
                TaskDAO, "_db_utcnow", return_value=datetime(2026, 11, 1, 6, 20)
            )
            queued = create_task(session_with_task, task_key="queued")
            queued.created_on = datetime(2026, 11, 1, 1, 10)
            session_with_task.flush()

            assert TaskDAO.find_unclaimed(3600) == []
    finally:
        time.tzset()


def test_conditional_status_update_require_unclaimed_skips_claimed_task(
    session_with_task: Session,
) -> None:
    """With require_unclaimed, a task whose Celery id is written is left alone."""
    from superset.daos.tasks import TaskDAO

    unclaimed = create_task(session_with_task, task_key="unclaimed")
    claimed = create_task(
        session_with_task,
        task_key="claimed",
        properties=cast(
            TaskProperties, {"private": {"framework": {"celery_task_id": "c-1"}}}
        ),
    )

    for task, expected in ((unclaimed, True), (claimed, False)):
        assert (
            TaskDAO.conditional_status_update(
                task_uuid=task.uuid,
                new_status=TaskStatus.FAILURE,
                expected_status=TaskStatus.PENDING,
                set_ended_at=True,
                require_unclaimed=True,
            )
            is expected
        )
    session_with_task.expire_all()
    assert unclaimed.status == TaskStatus.FAILURE.value
    assert claimed.status == TaskStatus.PENDING.value


class _WebTierClockAhead(datetime):
    """``datetime`` whose ``now()`` runs ahead of the database/worker clock."""

    skew = timedelta(minutes=5)

    @classmethod
    def now(cls, tz: tzinfo | None = None) -> Self:
        ahead = datetime.now(tz) + cls.skew
        return cls.combine(ahead.date(), ahead.timetz())


@pytest.mark.usefixtures("non_utc_host")
def test_poll_sees_completion_when_web_tier_clock_runs_ahead(
    session_with_task: Session, mocker: MockerFixture
) -> None:
    """A web tier whose clock leads the worker's must not make a poll skip a
    completion: the cursor and ``changed_on`` share the database clock."""
    from superset.daos.tasks import TaskDAO

    mocker.patch("superset.security_manager.is_admin", return_value=True)
    mocker.patch("superset.tasks.filters.get_user_id", return_value=TEST_USER_ID)

    create_task(
        session_with_task,
        task_uuid=TASK_UUID,
        task_key="skewed-clock-task",
        status=TaskStatus.IN_PROGRESS,
    )

    # Web tier: capture the poll cursor with a clock five minutes ahead.
    with patch("superset.tasks.utils.datetime", _WebTierClockAhead):
        _, cursor = TaskDAO.get_statuses_changed_since(None)

    # Worker (clock in step with the database) completes the task.
    assert TaskDAO.conditional_status_update(
        task_uuid=TASK_UUID,
        new_status=TaskStatus.SUCCESS,
        expected_status=TaskStatus.IN_PROGRESS,
        set_ended_at=True,
    )

    with patch("superset.tasks.utils.datetime", _WebTierClockAhead):
        statuses, _ = TaskDAO.get_statuses_changed_since(cursor)

    assert statuses == {
        str(TASK_UUID): {"status": TaskStatus.SUCCESS.value, "progress": None}
    }


DB_CLOCK_UTC = datetime(2026, 8, 26, 12, 0, 0)


@pytest.mark.usefixtures("non_utc_host")
def test_status_cursor_comes_from_database_clock(mocker: MockerFixture) -> None:
    """The poll cursor is the database clock in naive UTC, floored to the second
    and lagged by one."""
    from superset.tasks.utils import floored_status_cursor

    mocker.patch(
        "superset.tasks.utils.db_utcnow",
        return_value=DB_CLOCK_UTC.replace(microsecond=750_000),
    )

    assert floored_status_cursor() == DB_CLOCK_UTC - STATUS_CURSOR_LAG


@pytest.mark.usefixtures("non_utc_host")
def test_poll_sees_change_committed_after_a_later_cursor_was_read(
    session_with_task: Session, mocker: MockerFixture
) -> None:
    """A change stamped just before a poll reads its cursor, but committed after
    that poll's query, is delivered by the next poll. The stamp and the cursor
    read sit on either side of a whole second, so flooring alone misses it."""
    from superset.daos.tasks import TaskDAO

    mocker.patch("superset.security_manager.is_admin", return_value=True)
    mocker.patch("superset.tasks.filters.get_user_id", return_value=TEST_USER_ID)
    clock = mocker.patch(
        "superset.tasks.utils.db_utcnow",
        return_value=DB_CLOCK_UTC - timedelta(minutes=1),
    )
    create_task(
        session_with_task,
        task_uuid=TASK_UUID,
        task_key="late-commit-task",
        status=TaskStatus.IN_PROGRESS,
    )

    # The poll reads its next cursor on the second, and can't see the worker's
    # transition, which isn't committed yet.
    clock.return_value = DB_CLOCK_UTC
    statuses, cursor = TaskDAO.get_statuses_changed_since(
        DB_CLOCK_UTC - timedelta(seconds=30)
    )
    assert statuses == {}

    # The transition becomes visible, stamped half a second before that cursor
    # was read.
    clock.return_value = DB_CLOCK_UTC - timedelta(milliseconds=500)
    assert TaskDAO.conditional_status_update(
        task_uuid=TASK_UUID,
        new_status=TaskStatus.SUCCESS,
        expected_status=TaskStatus.IN_PROGRESS,
        set_ended_at=True,
    )

    clock.return_value = DB_CLOCK_UTC + timedelta(seconds=5)
    statuses, _ = TaskDAO.get_statuses_changed_since(cursor)
    assert statuses == {
        str(TASK_UUID): {"status": TaskStatus.SUCCESS.value, "progress": None}
    }


@pytest.mark.usefixtures("non_utc_host")
def test_conditional_status_update_stamps_changed_on_from_database_clock(
    session_with_task: Session, mocker: MockerFixture
) -> None:
    """A worker's status transition stamps ``changed_on`` from the database
    clock, not the worker's host clock."""
    from superset.daos.tasks import TaskDAO

    task = create_task(
        session_with_task,
        task_uuid=TASK_UUID,
        task_key="db-clock-terminal-task",
        status=TaskStatus.IN_PROGRESS,
    )
    mocker.patch("superset.tasks.utils.db_utcnow", return_value=DB_CLOCK_UTC)

    assert TaskDAO.conditional_status_update(
        task_uuid=TASK_UUID,
        new_status=TaskStatus.SUCCESS,
        expected_status=TaskStatus.IN_PROGRESS,
        set_ended_at=True,
    )

    session_with_task.refresh(task)
    assert task.changed_on == DB_CLOCK_UTC


@pytest.mark.usefixtures("non_utc_host")
def test_abort_pending_task_stamps_changed_on_from_database_clock(
    session_with_task: Session, mocker: MockerFixture
) -> None:
    """``Task.set_status`` (the web-tier abort path) stamps ``changed_on`` from
    the database clock too."""
    from superset.daos.tasks import TaskDAO

    mocker.patch("superset.security_manager.is_admin", return_value=True)
    mocker.patch("superset.tasks.filters.get_user_id", return_value=TEST_USER_ID)

    task = create_task(
        session_with_task,
        task_uuid=TASK_UUID,
        task_key="db-clock-abort-task",
        status=TaskStatus.PENDING,
    )
    mocker.patch("superset.tasks.utils.db_utcnow", return_value=DB_CLOCK_UTC)

    assert TaskDAO.abort_task(TASK_UUID, skip_base_filter=True) is not None
    session_with_task.flush()

    session_with_task.refresh(task)
    assert task.status == TaskStatus.ABORTED.value
    assert task.changed_on == DB_CLOCK_UTC


@pytest.mark.usefixtures("non_utc_host")
def test_set_properties_and_payload_stamps_changed_on_from_database_clock(
    session_with_task: Session, mocker: MockerFixture
) -> None:
    """A progress write is delivered by the poll too, so it shares the database
    clock with the cursor."""
    from superset.daos.tasks import TaskDAO

    task = create_task(
        session_with_task,
        task_uuid=TASK_UUID,
        task_key="db-clock-progress-task",
        status=TaskStatus.IN_PROGRESS,
    )
    mocker.patch("superset.tasks.utils.db_utcnow", return_value=DB_CLOCK_UTC)

    assert TaskDAO.set_properties_and_payload(
        TASK_UUID, properties={"progress_percent": 0.5}
    )

    session_with_task.refresh(task)
    assert task.changed_on == DB_CLOCK_UTC


@pytest.mark.usefixtures("non_utc_host")
def test_set_status_writes_changed_on_equal_to_the_loaded_value(
    session_with_task: Session, mocker: MockerFixture
) -> None:
    """A transition in the same database second as the last one still writes
    ``changed_on`` rather than letting the host-clock ``onupdate`` fire."""
    task = create_task(
        session_with_task,
        task_uuid=TASK_UUID,
        task_key="db-clock-same-second-task",
        status=TaskStatus.PENDING,
    )
    task.changed_on = DB_CLOCK_UTC
    session_with_task.flush()
    session_with_task.refresh(task)
    mocker.patch("superset.tasks.utils.db_utcnow", return_value=DB_CLOCK_UTC)

    task.set_status(TaskStatus.ABORTED)
    session_with_task.flush()

    session_with_task.refresh(task)
    assert task.status == TaskStatus.ABORTED.value
    assert task.changed_on == DB_CLOCK_UTC


@pytest.mark.parametrize("write", ["status", "payload"])
def test_changed_on_is_stamped_after_the_row_lock(
    session_with_task: Session, mocker: MockerFixture, write: str
) -> None:
    """A write without properties locks the row before reading the clock, so a
    lock wait can't leave ``changed_on`` behind a poll cursor."""
    from superset.daos.tasks import TaskDAO

    create_task(
        session_with_task,
        task_uuid=TASK_UUID,
        task_key="lock-before-stamp-task",
        status=TaskStatus.IN_PROGRESS,
    )
    calls: list[str] = []
    mocker.patch.object(TaskDAO, "lock_row", side_effect=lambda _: calls.append("lock"))

    def read_clock() -> datetime:
        calls.append("clock")
        return DB_CLOCK_UTC

    mocker.patch("superset.tasks.utils.db_utcnow", side_effect=read_clock)

    if write == "status":
        TaskDAO.conditional_status_update(
            task_uuid=TASK_UUID,
            new_status=TaskStatus.SUCCESS,
            expected_status=TaskStatus.IN_PROGRESS,
        )
    else:
        TaskDAO.set_properties_and_payload(TASK_UUID, payload={"key": "value"})

    assert calls == ["lock", "clock"]


def _db_clock_ahead_of_host(*_: object) -> datetime:
    """A database clock five minutes ahead of this (web) host's clock."""
    return naive_utcnow() + timedelta(minutes=5)


@pytest.mark.usefixtures("non_utc_host")
def test_subscription_merge_keeps_completion_above_the_cursor(
    session_with_task: Session, mocker: MockerFixture
) -> None:
    """An ORM write from a web host whose clock trails the database (here
    ``merge_subscription_state``, which an unsubscribe on a finished shared task
    reaches) must not move a delivered-later completion back under the cursor."""
    from superset.daos.tasks import TaskDAO
    from superset.tasks.utils import floored_status_cursor

    mocker.patch("superset.security_manager.is_admin", return_value=True)
    mocker.patch("superset.tasks.filters.get_user_id", return_value=TEST_USER_ID)
    mocker.patch("superset.tasks.utils.db_utcnow", side_effect=_db_clock_ahead_of_host)

    task = create_task(
        session_with_task,
        task_uuid=TASK_UUID,
        task_key="merge-after-completion-task",
        status=TaskStatus.IN_PROGRESS,
    )
    cursor = floored_status_cursor()
    assert TaskDAO.conditional_status_update(
        task_uuid=TASK_UUID,
        new_status=TaskStatus.SUCCESS,
        expected_status=TaskStatus.IN_PROGRESS,
        set_ended_at=True,
    )
    session_with_task.refresh(task)

    TaskDAO.merge_subscription_state(task, {"consumers": []})
    session_with_task.flush()

    statuses, _ = TaskDAO.get_statuses_changed_since(cursor)
    assert statuses == {
        str(TASK_UUID): {"status": TaskStatus.SUCCESS.value, "progress": None}
    }


@pytest.mark.usefixtures("non_utc_host")
@pytest.mark.parametrize(
    "write",
    [
        "update_properties",
        "set_payload",
        "merge_subscription_state",
        "command_properties",
        "command_payload",
    ],
)
def test_orm_task_writes_stamp_changed_on_from_database_clock(
    session_with_task: Session, mocker: MockerFixture, write: str
) -> None:
    """Every ORM write to a task (the submit dedupe count, subscription merges,
    UpdateTaskCommand's payload and properties branches) stamps ``changed_on``
    from the database clock rather than the AuditMixin's host-clock
    ``onupdate``."""
    from superset.commands.tasks.update import UpdateTaskCommand
    from superset.daos.tasks import TaskDAO

    task = create_task(
        session_with_task,
        task_uuid=TASK_UUID,
        task_key="orm-write-task",
        status=TaskStatus.IN_PROGRESS,
    )
    mocker.patch("superset.tasks.utils.db_utcnow", return_value=DB_CLOCK_UTC)

    if write == "update_properties":
        task.update_properties({"dedupe_count": 1})
    elif write == "set_payload":
        task.set_payload({"key": "value"})
    elif write == "merge_subscription_state":
        TaskDAO.merge_subscription_state(task, {"consumers": ["user:1:tabA"]})
    elif write == "command_properties":
        UpdateTaskCommand(
            TASK_UUID, properties={"progress_percent": 0.5}, skip_security_check=True
        )._execute_update()
    else:
        UpdateTaskCommand(
            TASK_UUID, payload={"key": "value"}, skip_security_check=True
        )._execute_update()
    session_with_task.flush()

    session_with_task.refresh(task)
    assert task.changed_on == DB_CLOCK_UTC


def test_orm_task_write_locks_the_row_before_reading_the_clock(
    session_with_task: Session, mocker: MockerFixture
) -> None:
    """The flush-time stamp locks the row first, so waiting on a concurrent
    writer can't leave ``changed_on`` behind a poll cursor."""
    task = create_task(
        session_with_task,
        task_uuid=TASK_UUID,
        task_key="orm-lock-task",
        status=TaskStatus.IN_PROGRESS,
    )
    calls: list[str] = []
    mocker.patch(
        "superset.models.tasks._lock_task_row",
        side_effect=lambda *_: calls.append("lock"),
    )

    def read_clock(*_: object) -> datetime:
        calls.append("clock")
        return DB_CLOCK_UTC

    mocker.patch("superset.tasks.utils.db_utcnow", side_effect=read_clock)

    task.update_properties({"dedupe_count": 1})
    session_with_task.flush()

    assert calls == ["lock", "clock"]


def test_update_command_locks_the_row_before_a_status_change(
    session_with_task: Session, mocker: MockerFixture
) -> None:
    """UpdateTaskCommand takes the row lock before ``set_status`` reads the
    clock that stamps ``changed_on``."""
    from superset.commands.tasks.update import UpdateTaskCommand
    from superset.daos.tasks import TaskDAO

    create_task(
        session_with_task,
        task_uuid=TASK_UUID,
        task_key="command-lock-task",
        status=TaskStatus.IN_PROGRESS,
    )
    calls: list[str] = []
    mocker.patch.object(TaskDAO, "lock_row", side_effect=lambda _: calls.append("lock"))

    def read_clock(*_: object) -> datetime:
        calls.append("clock")
        return DB_CLOCK_UTC

    mocker.patch("superset.tasks.utils.db_utcnow", side_effect=read_clock)

    UpdateTaskCommand(
        TASK_UUID, status=TaskStatus.SUCCESS.value, skip_security_check=True
    )._execute_update()

    assert calls[:2] == ["lock", "clock"]


def test_mariadb_reads_the_database_clock(mocker: MockerFixture) -> None:
    """A ``mariadb://`` metastore reports its own dialect name and still gets
    the database clock rather than the app-clock fallback."""
    from superset.extensions import db
    from superset.tasks.utils import db_utcnow_sql

    session = mocker.patch.object(db, "session")
    session.get_bind.return_value.dialect.name = "mariadb"

    assert db_utcnow_sql() == "UTC_TIMESTAMP()"


def test_task_row_lock_does_not_wait_on_key_share_holders() -> None:
    """The listener's row lock is ``FOR NO KEY UPDATE`` on PostgreSQL, so a
    properties or payload write doesn't queue behind the ``FOR KEY SHARE``
    locks that prerequisite lookups and subscriber inserts take."""
    from unittest.mock import MagicMock

    from sqlalchemy.dialects import mysql, postgresql

    from superset.models.tasks import _lock_task_row

    connection = MagicMock()
    _lock_task_row(connection, 1)
    statement = connection.execute.call_args.args[0]

    assert "FOR NO KEY UPDATE" in str(statement.compile(dialect=postgresql.dialect()))
    assert str(statement.compile(dialect=mysql.dialect())).endswith("FOR UPDATE")


@pytest.mark.usefixtures("non_utc_host")
def test_second_orm_write_under_the_same_clock_value_keeps_the_database_stamp(
    session_with_task: Session, mocker: MockerFixture
) -> None:
    """Two ORM writes under one database clock value (the normal case on
    MySQL's whole-second clock) both stamp from the database: the second stamp
    equals the loaded value, and must still go into the UPDATE so the
    host-clock ``onupdate`` doesn't fire instead."""
    task = create_task(
        session_with_task,
        task_uuid=TASK_UUID,
        task_key="same-second-task",
        status=TaskStatus.IN_PROGRESS,
    )
    mocker.patch("superset.tasks.utils.db_utcnow", return_value=DB_CLOCK_UTC)

    task.update_properties({"dedupe_count": 1})
    session_with_task.flush()
    session_with_task.refresh(task)
    assert task.changed_on == DB_CLOCK_UTC

    task.update_properties({"dedupe_count": 2})
    session_with_task.flush()
    session_with_task.refresh(task)
    assert task.changed_on == DB_CLOCK_UTC


def test_collection_only_change_does_not_move_changed_on(
    session_with_task: Session, mocker: MockerFixture
) -> None:
    """Adding a subscriber through the relationship changes no column on the
    task row, so it leaves ``changed_on`` where it was."""
    from superset.models.task_subscribers import TaskSubscriber

    task = create_task(
        session_with_task,
        task_uuid=TASK_UUID,
        task_key="collection-only-task",
        status=TaskStatus.IN_PROGRESS,
    )
    session_with_task.refresh(task)
    before = task.changed_on
    mocker.patch("superset.tasks.utils.db_utcnow", return_value=DB_CLOCK_UTC)

    task.subscribers.append(TaskSubscriber(user_id=TEST_USER_ID))
    session_with_task.flush()
    session_with_task.refresh(task)

    assert task.changed_on == before


@pytest.mark.usefixtures("non_utc_host")
def test_new_task_stamps_changed_on_from_the_database_clock(
    session_with_task: Session, mocker: MockerFixture
) -> None:
    """A new task gets ``changed_on`` from the poll cursor's clock, so one created
    after a cursor was handed out can't land under it."""
    mocker.patch("superset.tasks.utils.db_utcnow", return_value=DB_CLOCK_UTC)

    task = create_task(session_with_task, task_uuid=TASK_UUID, task_key="new-task")
    session_with_task.flush()
    session_with_task.refresh(task)

    assert task.changed_on == DB_CLOCK_UTC


@pytest.mark.usefixtures("non_utc_host")
def test_orm_task_write_stores_a_current_timestamp(
    session_with_task: Session,
) -> None:
    """Unpatched, the listener reads the database clock during the flush and
    stores a current timestamp."""
    task = create_task(
        session_with_task,
        task_uuid=TASK_UUID,
        task_key="unmocked-clock-task",
        status=TaskStatus.IN_PROGRESS,
    )
    before = naive_utcnow().replace(microsecond=0)

    task.update_properties({"dedupe_count": 1})
    session_with_task.flush()
    session_with_task.refresh(task)

    assert before - timedelta(seconds=1) <= task.changed_on
    assert task.changed_on <= naive_utcnow() + timedelta(seconds=1)


@pytest.mark.parametrize(
    ("web_tz", "worker_tz"),
    [
        ("UTC", "UTC"),
        ("UTC", "America/New_York"),
        ("Asia/Tokyo", "UTC"),
    ],
)
def test_poll_sees_completion_across_host_time_zones(
    session_with_task: Session,
    mocker: MockerFixture,
    monkeypatch: pytest.MonkeyPatch,
    web_tz: str,
    worker_tz: str,
) -> None:
    """A web host and a worker in different time zones must agree on the poll:
    the cursor is stamped on the web host, ``changed_on`` on the worker, and a
    completion after the cursor is delivered exactly once."""
    from superset.daos.tasks import TaskDAO

    if not hasattr(time, "tzset"):
        pytest.skip("Changing the process timezone requires tzset")
    mocker.patch("superset.security_manager.is_admin", return_value=True)
    mocker.patch("superset.tasks.filters.get_user_id", return_value=TEST_USER_ID)

    # One database clock, advancing a minute per read.
    ticks = iter(DB_CLOCK_UTC + timedelta(minutes=n) for n in range(100))
    mocker.patch("superset.tasks.utils.db_utcnow", side_effect=lambda *_: next(ticks))

    original_tz = os.environ.get("TZ")

    def on_host(tz_name: str) -> None:
        monkeypatch.setenv("TZ", tz_name)
        time.tzset()

    try:
        on_host(worker_tz)
        create_task(
            session_with_task,
            task_uuid=TASK_UUID,
            task_key="cross-zone-task",
            status=TaskStatus.IN_PROGRESS,
        )
        session_with_task.flush()

        on_host(web_tz)
        _, cursor = TaskDAO.get_statuses_changed_since(None)

        on_host(worker_tz)
        assert TaskDAO.conditional_status_update(
            task_uuid=TASK_UUID,
            new_status=TaskStatus.SUCCESS,
            expected_status=TaskStatus.IN_PROGRESS,
            set_ended_at=True,
        )

        on_host(web_tz)
        statuses, cursor = TaskDAO.get_statuses_changed_since(cursor)
        assert statuses == {
            str(TASK_UUID): {"status": TaskStatus.SUCCESS.value, "progress": None}
        }
        # Delivered once: the next poll has nothing new.
        statuses, _ = TaskDAO.get_statuses_changed_since(cursor)
        assert statuses == {}
    finally:
        # Put the original zone back before re-reading it: monkeypatch restores
        # ``TZ`` at teardown but doesn't call ``tzset``.
        if original_tz is None:
            monkeypatch.delenv("TZ", raising=False)
        else:
            monkeypatch.setenv("TZ", original_tz)
        time.tzset()
