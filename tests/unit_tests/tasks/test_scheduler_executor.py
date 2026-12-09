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
"""Unit tests for the GTF executor body (scheduler._execute_task_body)."""

import logging
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import select, update
from sqlalchemy.orm.session import Session
from superset_core.tasks.types import TaskStatus

from superset.exceptions import (
    QueryObjectValidationError,
    SemanticResultCompletenessError,
    SupersetException,
)
from superset.tasks.heartbeat import SELF_FENCE_ERROR_MESSAGE


def _run_body_with_raising_executor(
    *,
    timeout_triggered: bool = False,
    abort_detected: bool = False,
    fence_triggered: bool = False,
    exception: Exception | None = None,
):
    """Drive _execute_task_body where the task body raises mid-abort/timeout/fence.

    Returns ``(result, transition_mock, task_manager_mock, stats_logger_mock)`` for
    the caller to assert on the terminal handling.
    """
    native = uuid4()
    task = SimpleNamespace(
        uuid=native,
        status=TaskStatus.PENDING.value,
        properties_dict={},  # no "timeout" key -> no timeout timer started
    )
    if fence_triggered:
        final_status = TaskStatus.FAILURE.value
    elif timeout_triggered:
        final_status = TaskStatus.TIMED_OUT.value
    else:
        final_status = TaskStatus.ABORTED.value
    # What the finally block's terminal transition commits, read back at the end.
    refreshed = SimpleNamespace(status=final_status)

    ctx = MagicMock()
    ctx._abort_detected = abort_detected
    ctx.timeout_triggered = timeout_triggered
    ctx.fence_triggered = fence_triggered
    ctx.aborting_in_flight = abort_detected or timeout_triggered or fence_triggered
    ctx.abort_handlers_completed = True
    # Echo the error detail back as a real dict (the real error_properties merges
    # the executor cache with the error message / exception detail).
    ctx.error_properties.side_effect = lambda exception=None, error_message=None: {
        "error_message": error_message if error_message else str(exception)
    }

    transition = MagicMock()
    transition.return_value.run.return_value = True  # PENDING->IN_PROGRESS succeeds

    def _raise(*_args, **_kwargs):
        # Simulates the abort handler cancelling the warehouse query, which makes
        # the blocked get_df raise inside the task body.
        raise exception or RuntimeError("query cancelled")

    stats_logger = MagicMock()
    app = MagicMock()
    app.config = {"STATS_LOGGER": stats_logger}

    with (
        patch(
            "superset.tasks.scheduler.TaskDAO.find_one_or_none", return_value=refreshed
        ),
        patch("superset.tasks.scheduler.TaskContext", return_value=ctx),
        patch(
            "superset.tasks.scheduler.TaskRegistry.get_executor", return_value=_raise
        ),
        patch("superset.tasks.scheduler.TaskManager") as task_manager,
        patch("superset.tasks.scheduler.current_app", app),
        patch(
            "superset.commands.tasks.internal_update.InternalStatusTransitionCommand",
            transition,
        ),
    ):
        from superset.tasks.scheduler import _execute_task_body

        # SimpleNamespace stands in for the Task ORM row the body only reads from.
        result = _execute_task_body(task, native, "some.task", (), {}, MagicMock())  # type: ignore[arg-type]
    return result, transition, task_manager, stats_logger


def _requested_statuses(transition: MagicMock):
    return [call.kwargs.get("new_status") for call in transition.call_args_list]


def _find_call(transition: MagicMock, new_status):
    return next(
        (
            c
            for c in transition.call_args_list
            if c.kwargs.get("new_status") == new_status
        ),
        None,
    )


def test_exception_during_timeout_finalizes_timed_out_not_failure() -> None:
    """A body that raises while timing out must end TIMED_OUT, never FAILURE."""
    result, transition, task_manager, stats_logger = _run_body_with_raising_executor(
        timeout_triggered=True, abort_detected=False
    )

    assert TaskStatus.FAILURE not in _requested_statuses(transition)
    # The finally block must actually issue the ABORTING -> TIMED_OUT transition.
    timed_out = _find_call(transition, TaskStatus.TIMED_OUT)
    assert timed_out is not None
    assert timed_out.kwargs.get("expected_status") == TaskStatus.ABORTING
    assert result["status"] == TaskStatus.TIMED_OUT.value
    task_manager.publish_completion.assert_called_once()
    # The failure metric must not fire for a successful cancellation.
    assert ("gtf.task.failure",) not in [
        c.args for c in stats_logger.incr.call_args_list
    ]


def test_exception_during_abort_finalizes_aborted_not_failure() -> None:
    """A body that raises while aborting must end ABORTED, never FAILURE."""
    result, transition, _task_manager, _stats = _run_body_with_raising_executor(
        timeout_triggered=False, abort_detected=True
    )

    assert TaskStatus.FAILURE not in _requested_statuses(transition)
    aborted = _find_call(transition, TaskStatus.ABORTED)
    assert aborted is not None
    assert aborted.kwargs.get("expected_status") == TaskStatus.ABORTING
    assert result["status"] == TaskStatus.ABORTED.value


def test_exception_during_self_fence_finalizes_failure() -> None:
    """A body that raises after the worker self-fenced must end FAILURE."""
    result, transition, task_manager, _stats = _run_body_with_raising_executor(
        fence_triggered=True
    )

    failure = _find_call(transition, TaskStatus.FAILURE)
    assert failure is not None
    # Accepts IN_PROGRESS too: the ABORTING write may have failed under partition.
    assert failure.kwargs.get("expected_status") == [
        TaskStatus.IN_PROGRESS,
        TaskStatus.ABORTING,
    ]
    assert failure.kwargs["properties"]["error_message"] == SELF_FENCE_ERROR_MESSAGE
    assert result["status"] == TaskStatus.FAILURE.value
    task_manager.publish_completion.assert_called_once()


def test_persist_celery_task_id_writes_and_commits() -> None:
    from superset.tasks.scheduler import _persist_celery_task_id

    task = MagicMock()
    # The row is reloaded by id under a lock before the write; a mock's class has
    # no mapped ``id`` column, so give it a plain one to filter on.
    type(task).id = 7
    with patch("superset.tasks.scheduler.db") as db:
        _persist_celery_task_id(task, "celery-9")

    db.session.flush.assert_called_once()
    db.session.query.assert_called_once_with(type(task))
    db.session.query.return_value.filter.return_value.with_for_update.assert_called_once()
    task.update_framework_private.assert_called_once_with(
        {"celery_task_id": "celery-9"}
    )
    db.session.commit.assert_called_once()


def test_persist_celery_task_id_keeps_subscription_added_after_pickup(
    session: Session,
) -> None:
    """A tab that joins after the worker loaded the task survives the id write."""
    from superset.models.tasks import Task
    from superset.tasks.scheduler import _persist_celery_task_id
    from superset.utils import json

    Task.metadata.create_all(session.get_bind())
    task = Task(
        task_type="chart_data",
        task_key="shared-chart",
        scope="shared",
        status=TaskStatus.PENDING.value,
        dedup_key="shared-chart-dedup",
    )
    task.update_properties({"private": {"subscription": {"tabs": ["tab-1"]}}})
    session.add(task)
    session.commit()
    # The worker's copy of the task now holds only tab-1.
    assert task.properties_dict["private"]["subscription"] == {"tabs": ["tab-1"]}

    # A second tab joins by writing the row directly; the worker's copy is stale.
    joined = json.dumps({"private": {"subscription": {"tabs": ["tab-1", "tab-2"]}}})
    session.execute(
        update(Task.__table__)
        .where(Task.__table__.c.id == task.id)
        .values(properties=joined)
    )

    _persist_celery_task_id(task, "celery-9")

    stored = json.loads(
        session.execute(
            select(Task.__table__.c.properties).where(Task.__table__.c.id == task.id)
        ).scalar_one()
    )
    assert stored["private"]["subscription"] == {"tabs": ["tab-1", "tab-2"]}
    assert stored["private"]["framework"] == {"celery_task_id": "celery-9"}


def test_persist_celery_task_id_is_noop_without_an_id() -> None:
    from superset.tasks.scheduler import _persist_celery_task_id

    task = MagicMock()
    with patch("superset.tasks.scheduler.db") as db:
        _persist_celery_task_id(task, None)

    task.update_framework_private.assert_not_called()
    db.session.commit.assert_not_called()


def _run_execute_task(
    *, claim_succeeds: bool, status_after_claim: str = TaskStatus.IN_PROGRESS.value
):
    """Drive execute_task for a PENDING-or-claimed task whose prerequisites are met.

    Returns ``(result, events, transition_mock)`` where ``events`` records, in
    order, the claim, the Celery id write and the heartbeat start.
    """
    from superset.tasks import scheduler

    native = uuid4()
    task = MagicMock(uuid=native, status=TaskStatus.IN_PROGRESS.value)
    # The Celery id write reloads the row by the mapped ``id`` column; a mock's class
    # has none, so give it a plain one to filter on.
    type(task).id = 1
    refreshed = SimpleNamespace(uuid=native, status=status_after_claim)
    events: list[str] = []

    transition = MagicMock()

    def _claim() -> bool:
        events.append("claim")
        return claim_succeeds

    transition.return_value.run.side_effect = _claim
    task.update_framework_private.side_effect = lambda *_: events.append("celery_id")
    heartbeat = MagicMock()
    heartbeat.return_value.__enter__.side_effect = lambda: events.append("heartbeat")

    fake_self = MagicMock()
    fake_self.request.id = "celery-dup"
    fake_self.request.retries = 0

    with (
        patch(
            "superset.tasks.scheduler.TaskDAO.find_one_or_none",
            side_effect=[task, refreshed],
        ),
        patch("superset.tasks.scheduler.unmet_prerequisite", return_value=None),
        patch(
            "superset.commands.tasks.internal_update.InternalStatusTransitionCommand",
            transition,
        ),
        patch("superset.tasks.scheduler.task_heartbeat", heartbeat),
        patch(
            "superset.tasks.scheduler._execute_task_body",
            return_value={"status": TaskStatus.SUCCESS.value},
        ),
        patch("superset.tasks.scheduler.current_app"),
        patch("superset.tasks.scheduler.db"),
    ):
        raw = scheduler.execute_task.run.__func__
        result = raw(fake_self, str(native), "some.task", (), {})
    return result, events, transition


def test_duplicate_execute_job_leaves_heartbeat_and_celery_id_alone() -> None:
    """A redelivered job for a task another worker already claimed loses the
    claim and returns before it records its Celery id or touches the heartbeat,
    so it can't keep a task alive after the owning worker dies."""
    result, events, _ = _run_execute_task(claim_succeeds=False)

    assert events == ["claim"]
    assert result["status"] == TaskStatus.IN_PROGRESS.value


def test_execute_task_claims_with_heartbeat_before_recording_celery_id() -> None:
    """The winning job claims the task (stamping the first heartbeat in the same
    update) before it records its Celery id and starts the heartbeat thread."""
    result, events, transition = _run_execute_task(claim_succeeds=True)

    assert events == ["claim", "celery_id", "heartbeat"]
    assert transition.call_args.kwargs["expected_status"] == TaskStatus.PENDING
    assert transition.call_args.kwargs["set_heartbeat"] is True
    assert result["status"] == TaskStatus.SUCCESS.value


def test_execute_task_skips_body_when_finalized_before_heartbeat_starts() -> None:
    """If the task was finalized (e.g. reaped as orphaned) between the claim and
    the start of the heartbeat thread, the task body is not run."""
    result, events, _ = _run_execute_task(
        claim_succeeds=True, status_after_claim=TaskStatus.FAILURE.value
    )

    assert events == ["claim", "celery_id", "heartbeat"]
    # The patched body would have returned SUCCESS.
    assert result["status"] == TaskStatus.FAILURE.value


def test_persist_celery_task_id_does_not_overwrite_a_finished_task(
    session: Session,
) -> None:
    """A late pickup leaves a task the reaper already failed untouched."""
    from superset.daos.tasks import TaskDAO
    from superset.models.tasks import Task
    from superset.tasks.scheduler import _persist_celery_task_id

    Task.metadata.create_all(session.get_bind())
    task = Task(
        task_type="t", task_key="late", scope="private", status="pending", dedup_key="k"
    )
    session.add(task)
    session.flush()

    # The reaper fails the row while the worker holds its stale PENDING copy.
    assert TaskDAO.conditional_status_update(
        task.uuid,
        TaskStatus.FAILURE,
        expected_status=TaskStatus.PENDING,
        properties={"error_message": "never picked up"},
        set_ended_at=True,
    )
    _persist_celery_task_id(task, "celery-late")

    session.expire_all()
    assert task.status == TaskStatus.FAILURE.value
    assert task.properties_dict.get("error_message") == "never picked up"
    assert "celery_task_id" not in task.properties


class _ServerSupersetException(SupersetException):
    status = 500


class _NonSupersetClientStatusError(Exception):
    status = 400


@pytest.mark.parametrize(
    "exception",
    [
        QueryObjectValidationError("Empty query?"),
        SemanticResultCompletenessError("incomplete"),
        SemanticResultCompletenessError("unverified"),
    ],
)
def test_client_class_failure_logs_warning_not_error(
    exception: Exception, caplog: pytest.LogCaptureFixture
) -> None:
    """Client-class failures still end FAILURE but log at WARNING, not ERROR."""
    with caplog.at_level(logging.WARNING, logger="superset.tasks.scheduler"):
        _result, transition, _tm, stats_logger = _run_body_with_raising_executor(
            exception=exception
        )

    failure = _find_call(transition, TaskStatus.FAILURE)
    assert failure is not None
    assert failure.kwargs["properties"]["error_message"] == str(exception)
    assert ("gtf.task.failure",) in [c.args for c in stats_logger.incr.call_args_list]

    records = [r for r in caplog.records if "failed with" in r.getMessage()]
    assert [r.levelno for r in records] == [logging.WARNING]
    assert records[0].exc_info is None


@pytest.mark.parametrize(
    "exception",
    [
        RuntimeError("boom"),
        _ServerSupersetException("server fault"),
        _NonSupersetClientStatusError("not a Superset exception"),
    ],
)
def test_server_class_failure_still_logs_error(
    exception: Exception, caplog: pytest.LogCaptureFixture
) -> None:
    """Non-client failures keep ERROR severity with a traceback."""
    with caplog.at_level(logging.WARNING, logger="superset.tasks.scheduler"):
        _result, transition, _tm, stats_logger = _run_body_with_raising_executor(
            exception=exception
        )

    assert _find_call(transition, TaskStatus.FAILURE) is not None
    assert ("gtf.task.failure",) in [c.args for c in stats_logger.incr.call_args_list]

    records = [r for r in caplog.records if "failed with" in r.getMessage()]
    assert [r.levelno for r in records] == [logging.ERROR]
    assert records[0].exc_info is not None
