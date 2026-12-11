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
"""Unit tests for TaskPruneCommand and prerequisite dependencies."""

from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy.orm.session import Session
from superset_core.tasks.types import TaskStatus

from superset.commands.tasks.prune import TaskPruneCommand
from superset.models.task_dependencies import TaskDependency
from superset.models.tasks import Task

OLD = datetime.now() - timedelta(days=60)


@pytest.fixture
def task_session(session: Session) -> Iterator[Session]:
    engine = session.get_bind()
    Task.metadata.create_all(engine)
    TaskDependency.metadata.create_all(engine)
    yield session
    session.rollback()


def _task(session: Session, status: TaskStatus, ended_at: datetime | None) -> Task:
    task = Task(
        task_type="test_type",
        task_key=str(uuid4()),
        scope="private",
        status=status.value,
        dedup_key=str(uuid4()),
        ended_at=ended_at,
    )
    session.add(task)
    session.flush()
    return task


def _depend(session: Session, dependent: Task, prerequisite: Task) -> None:
    session.add(
        TaskDependency(task_id=dependent.id, depends_on_task_id=prerequisite.id)
    )
    session.flush()


def _exists(session: Session, task_id: int) -> bool:
    return session.query(Task.id).filter(Task.id == task_id).scalar() is not None


def test_prune_keeps_failed_prerequisite_with_pending_dependent(
    task_session: Session,
) -> None:
    prerequisite = _task(task_session, TaskStatus.FAILURE, OLD)
    dependent = _task(task_session, TaskStatus.PENDING, None)
    _depend(task_session, dependent, prerequisite)
    prerequisite_id = prerequisite.id
    task_session.commit()

    TaskPruneCommand(retention_period_days=30).run()

    assert _exists(task_session, prerequisite_id)


def test_prune_deletes_prerequisite_once_dependent_is_terminal(
    task_session: Session,
) -> None:
    prerequisite = _task(task_session, TaskStatus.FAILURE, OLD)
    dependent = _task(task_session, TaskStatus.FAILURE, datetime.now())
    _depend(task_session, dependent, prerequisite)
    prerequisite_id, dependent_id = prerequisite.id, dependent.id
    task_session.commit()

    TaskPruneCommand(retention_period_days=30).run()

    assert not _exists(task_session, prerequisite_id)
    assert _exists(task_session, dependent_id)


def test_prune_rechecks_dependents_added_after_selection(
    task_session: Session,
) -> None:
    """A dependent submitted between selection and delete keeps the prerequisite."""
    prerequisite = _task(task_session, TaskStatus.FAILURE, OLD)
    unrelated = _task(task_session, TaskStatus.SUCCESS, OLD)
    prerequisite_id, unrelated_id = prerequisite.id, unrelated.id
    task_session.commit()

    real_execute = task_session.execute
    calls = {"n": 0}

    def execute(*args: Any, **kwargs: Any) -> Any:
        result = real_execute(*args, **kwargs)
        calls["n"] += 1
        if calls["n"] == 1:
            # The selection has run; a dependent is submitted right after it.
            rows = result.scalars().all()
            dependent = _task(task_session, TaskStatus.PENDING, None)
            _depend(task_session, dependent, task_session.get(Task, prerequisite_id))
            task_session.commit()
            return real_execute(
                Task.__table__.select()
                .with_only_columns(Task.id)
                .where(Task.id.in_(rows))
                .order_by(Task.id)
            )
        return result

    with patch.object(task_session, "execute", side_effect=execute):
        TaskPruneCommand(retention_period_days=30).run()

    assert _exists(task_session, prerequisite_id)
    assert not _exists(task_session, unrelated_id)


@pytest.mark.parametrize(
    "retention_period_days",
    [
        # A beat schedule missing the kwarg passes None.
        None,
        # A negative retention moves the cutoff into the future and would
        # delete every row, including ones just written.
        -5,
        # An oversized retention overflows datetime arithmetic and crashed
        # the prune task on every run.
        999_999_999,
        36_501,
        # bool is an int subclass, not a day count.
        True,
        # A string is a config mistake, not a day count.
        "30",
    ],
)
def test_prune_skips_invalid_retention(retention_period_days: Any) -> None:
    """An invalid retention skips the run and deletes nothing."""
    with patch("superset.commands.tasks.prune.db") as mock_db:
        TaskPruneCommand(retention_period_days=retention_period_days).run()

    mock_db.session.execute.assert_not_called()
    mock_db.session.commit.assert_not_called()
