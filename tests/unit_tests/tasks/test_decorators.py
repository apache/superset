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
"""Unit tests for task decorators"""

from unittest.mock import MagicMock, patch
from uuid import UUID

import pytest
from superset_core.tasks.types import TaskOptions, TaskScope

from superset.commands.tasks.exceptions import GlobalTaskFrameworkDisabledError
from superset.tasks.decorators import task, TaskWrapper
from superset.tasks.registry import TaskRegistry

TEST_UUID = UUID("b8b61b7b-1cd3-4a31-a74a-0a95341afc06")


class TestTaskDecoratorFeatureFlag:
    """Tests for @task decorator feature flag behavior"""

    def setup_method(self):
        """Clear task registry before each test"""
        TaskRegistry._tasks.clear()

    @patch("superset.tasks.decorators.is_feature_enabled", return_value=False)
    def test_decorator_succeeds_when_gtf_disabled(self, mock_feature_flag):
        """Test that @task decorator can be applied even when GTF is disabled.

        This enables safe module imports during app startup or Celery autodiscovery.
        """

        # Decoration should succeed - no error raised
        @task(name="test_gtf_disabled_decorator")
        def my_task() -> None:
            pass

        assert isinstance(my_task, TaskWrapper)
        assert my_task.name == "test_gtf_disabled_decorator"

    @patch("superset.tasks.decorators.is_feature_enabled", return_value=False)
    def test_call_raises_error_when_gtf_disabled(self, mock_feature_flag):
        """Test that calling a task raises GlobalTaskFrameworkDisabledError
        when GTF is disabled."""

        @task(name="test_gtf_disabled_call")
        def my_task() -> None:
            pass

        with pytest.raises(GlobalTaskFrameworkDisabledError):
            my_task()

    @patch("superset.tasks.decorators.is_feature_enabled", return_value=False)
    def test_schedule_raises_error_when_gtf_disabled(self, mock_feature_flag):
        """Test that scheduling a task raises GlobalTaskFrameworkDisabledError
        when GTF is disabled."""

        @task(name="test_gtf_disabled_schedule")
        def my_task() -> None:
            pass

        with pytest.raises(GlobalTaskFrameworkDisabledError):
            my_task.schedule()


class TestTaskDecorator:
    """Tests for @task decorator"""

    def test_decorator_basic(self):
        """Test basic decorator usage without options"""

        @task(name="test_task")
        def my_task(arg1: int, arg2: str) -> None:
            pass

        assert isinstance(my_task, TaskWrapper)
        assert my_task.name == "test_task"
        assert my_task.scope == TaskScope.PRIVATE

    def test_decorator_without_parentheses(self):
        """Test decorator usage without parentheses"""

        @task
        def my_no_parens_task(arg1: int, arg2: str) -> None:
            pass

        assert isinstance(my_no_parens_task, TaskWrapper)
        assert my_no_parens_task.name == "my_no_parens_task"  # Uses function name
        assert my_no_parens_task.scope == TaskScope.PRIVATE

    def test_decorator_with_default_scope_private(self):
        """Test decorator with explicit PRIVATE scope"""

        @task(name="private_task", scope=TaskScope.PRIVATE)
        def my_private_task(arg1: int) -> None:
            pass

        assert my_private_task.scope == TaskScope.PRIVATE

    def test_decorator_with_default_scope_shared(self):
        """Test decorator with SHARED scope"""

        @task(name="shared_task", scope=TaskScope.SHARED)
        def my_shared_task(arg1: int) -> None:
            pass

        assert my_shared_task.scope == TaskScope.SHARED

    def test_decorator_with_default_scope_system(self):
        """Test decorator with SYSTEM scope"""

        @task(name="system_task", scope=TaskScope.SYSTEM)
        def my_system_task() -> None:
            pass

        assert my_system_task.scope == TaskScope.SYSTEM

    def test_decorator_forbids_ctx_parameter(self):
        """Test decorator rejects functions with ctx parameter"""

        with pytest.raises(TypeError, match="must not define 'ctx'"):

            @task(name="bad_task")
            def bad_task(ctx, arg1: int) -> None:  # noqa: ARG001
                pass

    def test_decorator_forbids_options_parameter(self):
        """Test decorator rejects functions with options parameter"""

        with pytest.raises(TypeError, match="must not define.*'options'"):

            @task(name="bad_task")
            def bad_task(options, arg1: int) -> None:  # noqa: ARG001
                pass

    def test_decorator_registers_subscription_policy(self):
        """A subscription policy passed to @task is carried on the wrapper and
        resolvable from the registry by task type."""
        from superset.tasks.subscription import TaskSubscriptionPolicy

        class _Policy(TaskSubscriptionPolicy):
            def on_subscribe(self, task, *, principal, client_ref):  # noqa: ARG002
                pass

            def on_unsubscribe(self, task, *, principal, client_ref):  # noqa: ARG002
                return True

        policy = _Policy()

        @task(name="policy_task", scope=TaskScope.SHARED, subscription_policy=policy)
        def my_task() -> None:
            pass

        assert my_task.subscription_policy is policy
        assert TaskRegistry.get_subscription_policy("policy_task") is policy

    def test_decorator_without_policy_defaults_to_none(self):
        """A task without a subscription policy keeps principal-grain behavior."""

        @task(name="no_policy_task")
        def my_task() -> None:
            pass

        assert my_task.subscription_policy is None
        assert TaskRegistry.get_subscription_policy("no_policy_task") is None


class TestTaskWrapperMergeOptions:
    """Tests for TaskWrapper._merge_options()"""

    def setup_method(self):
        """Clear task registry before each test"""
        TaskRegistry._tasks.clear()

    def test_merge_options_no_override(self):
        """Test merging with no override returns defaults"""

        @task(name="test_merge_no_override_unique")
        def merge_task_1() -> None:
            pass

        # Set default options for testing
        merge_task_1.default_options = TaskOptions(
            task_key="default_key",
            task_name="Default Name",
        )

        merged = merge_task_1._merge_options(None)
        assert merged.task_key == "default_key"
        assert merged.task_name == "Default Name"
        assert merged.depends_on is None

    def test_merge_options_override_task_key(self):
        """Test overriding task_key at call time"""

        @task(name="test_merge_override_key_unique")
        def merge_task_2() -> None:
            pass

        # Set default options for testing
        merge_task_2.default_options = TaskOptions(task_key="default_key")

        override = TaskOptions(task_key="override_key")
        merged = merge_task_2._merge_options(override)
        assert merged.task_key == "override_key"

    def test_merge_options_override_task_name(self):
        """Test overriding task_name at call time"""

        @task(name="test_merge_override_name_unique")
        def merge_task_3() -> None:
            pass

        # Set default options for testing
        merge_task_3.default_options = TaskOptions(task_name="Default Name")

        override = TaskOptions(task_name="Override Name")
        merged = merge_task_3._merge_options(override)
        assert merged.task_name == "Override Name"

    def test_merge_options_override_all(self):
        """Test overriding all options at call time"""

        @task(name="test_merge_override_all_unique")
        def merge_task_4() -> None:
            pass

        # Set default options for testing
        merge_task_4.default_options = TaskOptions(
            task_key="default_key",
            task_name="Default Name",
        )

        override = TaskOptions(
            task_key="override_key",
            task_name="Override Name",
            depends_on=[TEST_UUID],
        )
        merged = merge_task_4._merge_options(override)
        assert merged.task_key == "override_key"
        assert merged.task_name == "Override Name"
        assert merged.depends_on == [TEST_UUID]

    def test_merge_options_depends_on_from_override(self):
        """Test depends_on is carried through from call-time options"""

        @task(name="test_merge_depends_on_unique")
        def merge_task_deps() -> None:
            pass

        override = TaskOptions(depends_on=[TEST_UUID])
        merged = merge_task_deps._merge_options(override)
        assert merged.depends_on == [TEST_UUID]

    def test_merge_options_depends_on_default_none(self):
        """Test depends_on defaults to None when not provided"""

        @task(name="test_merge_depends_on_default_unique")
        def merge_task_no_deps() -> None:
            pass

        assert merge_task_no_deps._merge_options(None).depends_on is None


class TestTaskWrapperSchedule:
    """Tests for TaskWrapper.schedule() with scope"""

    def setup_method(self):
        """Clear task registry before each test"""
        TaskRegistry._tasks.clear()

    @patch("superset.tasks.decorators.TaskManager.submit_task")
    def test_schedule_uses_default_scope(self, mock_submit):
        """Test schedule() uses decorator's default scope"""
        mock_submit.return_value = MagicMock()

        @task(name="test_schedule_default_unique", scope=TaskScope.SHARED)
        def schedule_task_1(arg1: int) -> None:
            pass

        # Shared tasks require explicit task_key
        schedule_task_1.schedule(123, options=TaskOptions(task_key="test_key"))

        # Verify TaskManager.submit_task was called with correct scope
        mock_submit.assert_called_once()
        call_args = mock_submit.call_args
        assert call_args[1]["scope"] == TaskScope.SHARED

    @patch("superset.tasks.decorators.TaskManager.submit_task")
    def test_schedule_uses_private_scope_by_default(self, mock_submit):
        """Test schedule() uses PRIVATE scope when no scope specified"""
        mock_submit.return_value = MagicMock()

        @task(name="test_schedule_override_unique")
        def schedule_task_2(arg1: int) -> None:
            pass

        schedule_task_2.schedule(123)

        # Verify PRIVATE scope was used (default) and no dependencies forwarded
        mock_submit.assert_called_once()
        call_args = mock_submit.call_args
        assert call_args[1]["scope"] == TaskScope.PRIVATE
        assert call_args[1]["depends_on"] is None

    @patch("superset.tasks.decorators.TaskManager.submit_task")
    def test_schedule_with_custom_options(self, mock_submit):
        """Test schedule() with custom task options"""
        mock_submit.return_value = MagicMock()

        @task(name="test_schedule_custom_unique", scope=TaskScope.SYSTEM)
        def schedule_task_3(arg1: int) -> None:
            pass

        # Use custom task key, name, and a prerequisite dependency
        schedule_task_3.schedule(
            123,
            options=TaskOptions(
                task_key="custom_key",
                task_name="Custom Task Name",
                depends_on=[TEST_UUID],
            ),
        )

        # Verify scope from decorator and options from call time are forwarded
        mock_submit.assert_called_once()
        call_args = mock_submit.call_args
        assert call_args[1]["scope"] == TaskScope.SYSTEM
        assert call_args[1]["task_key"] == "custom_key"
        assert call_args[1]["task_name"] == "Custom Task Name"
        assert call_args[1]["depends_on"] == [TEST_UUID]

    @patch("superset.tasks.decorators.TaskManager.submit_task")
    def test_schedule_with_no_decorator_options(self, mock_submit):
        """Test schedule() uses default PRIVATE scope when no options provided"""
        mock_submit.return_value = MagicMock()

        @task(name="test_schedule_no_options_unique")
        def schedule_task_4(arg1: int) -> None:
            pass

        schedule_task_4.schedule(123)

        # Verify default PRIVATE scope
        mock_submit.assert_called_once()
        call_args = mock_submit.call_args
        assert call_args[1]["scope"] == TaskScope.PRIVATE

    @patch("superset.tasks.decorators.TaskManager.submit_task")
    def test_schedule_shared_task_requires_task_key(self, mock_submit):
        """Test shared task schedule() requires explicit task_key"""

        @task(name="test_shared_requires_key", scope=TaskScope.SHARED)
        def shared_task(arg1: int) -> None:
            pass

        # Should raise ValueError when no task_key provided
        with pytest.raises(
            ValueError,
            match="Shared task.*requires an explicit task_key.*for deduplication",
        ):
            shared_task.schedule(123)

        # Should work with task_key provided
        mock_submit.return_value = MagicMock()
        shared_task.schedule(123, options=TaskOptions(task_key="valid_key"))
        mock_submit.assert_called_once()

    @patch("superset.tasks.decorators.TaskManager.submit_task")
    def test_schedule_private_task_allows_no_task_key(self, mock_submit):
        """Test private task schedule() works without task_key"""
        mock_submit.return_value = MagicMock()

        @task(name="test_private_no_key", scope=TaskScope.PRIVATE)
        def private_task(arg1: int) -> None:
            pass

        # Should work without task_key (generates random UUID)
        private_task.schedule(123)
        mock_submit.assert_called_once()


class TestTaskWrapperCall:
    """Tests for TaskWrapper.__call__() with scope"""

    def setup_method(self):
        """Clear task registry before each test"""
        TaskRegistry._tasks.clear()

    @patch("superset.tasks.context.TaskContext.mark_execution_completed")
    @patch("superset.commands.tasks.internal_update.InternalStatusTransitionCommand")
    @patch("superset.daos.tasks.TaskDAO.find_one_or_none")
    @patch("superset.commands.tasks.submit.SubmitTaskCommand.run_with_info")
    def test_call_marks_execution_completed_after_func(
        self, mock_submit, mock_find, mock_transition, mock_mark
    ):
        """Sync inline execution marks completion after the body runs, so a late
        cancel signal can't flip a finished task to ABORTED (mirrors async)."""
        task_obj = MagicMock()
        task_obj.uuid = TEST_UUID
        task_obj.status = "pending"
        mock_submit.return_value = (task_obj, True)  # new task → executes inline
        mock_find.return_value = task_obj
        mock_transition.return_value.run.return_value = True  # transitions succeed

        ran = []

        @task(name="test_mark_completed_unique")
        def call_task(value: int) -> None:
            ran.append(value)

        call_task(7)

        assert ran == [7]  # the body executed
        mock_mark.assert_called_once()  # and completion was marked afterwards

    @patch("superset.tasks.context.TaskContext.mark_execution_completed")
    @patch("superset.commands.tasks.internal_update.InternalStatusTransitionCommand")
    @patch("superset.daos.tasks.TaskDAO.find_one_or_none")
    @patch("superset.commands.tasks.submit.SubmitTaskCommand.run_with_info")
    def test_call_reaches_terminal_status_when_cancelled_after_body(
        self, mock_submit, mock_find, mock_transition, mock_mark
    ):
        """A cancel that moves the task to ABORTING after the inline body returned
        (but before completion is written) still leaves the task terminal."""
        stored = {"status": "pending"}

        def transition(*, new_status, expected_status, **kwargs):
            expected = (
                expected_status
                if isinstance(expected_status, list)
                else [expected_status]
            )
            command = MagicMock()
            if stored["status"] in {status.value for status in expected}:
                stored["status"] = new_status.value
                command.run.return_value = True
            else:
                command.run.return_value = False
            return command

        def cancel_lands():
            stored["status"] = "aborting"

        task_obj = MagicMock()
        task_obj.uuid = TEST_UUID
        task_obj.status = "pending"
        mock_submit.return_value = (task_obj, True)  # new task → executes inline
        mock_find.return_value = task_obj
        mock_transition.side_effect = transition
        mock_mark.side_effect = cancel_lands

        @task(name="test_cancel_after_body_unique")
        def call_task() -> None:
            pass

        call_task()

        assert stored["status"] == "success"

    @patch("superset.commands.tasks.update.UpdateTaskCommand.run")
    @patch("superset.daos.tasks.TaskDAO.find_one_or_none")
    @patch("superset.commands.tasks.submit.SubmitTaskCommand.run_with_info")
    def test_call_uses_default_scope(
        self, mock_submit_run_with_info, mock_find, mock_update_run
    ):
        """Test direct call uses decorator's default scope"""
        mock_task = MagicMock()
        mock_task.uuid = TEST_UUID
        mock_task.status = "in_progress"
        mock_submit_run_with_info.return_value = (mock_task, True)  # (task, is_new)
        mock_update_run.return_value = mock_task
        mock_find.return_value = mock_task  # Mock the subsequent find call

        @task(name="test_call_default_unique", scope=TaskScope.SHARED)
        def call_task_1(arg1: int) -> None:
            pass

        # Shared tasks require explicit task_key
        call_task_1(123, options=TaskOptions(task_key="test_key"))

        # Verify SubmitTaskCommand.run_with_info was called
        mock_submit_run_with_info.assert_called_once()

    @patch("superset.utils.core.get_user_id")
    @patch("superset.commands.tasks.update.UpdateTaskCommand.run")
    @patch("superset.daos.tasks.TaskDAO.find_one_or_none")
    @patch("superset.commands.tasks.submit.SubmitTaskCommand.run_with_info")
    def test_call_uses_private_scope_by_default(
        self, mock_submit_run_with_info, mock_find, mock_update_run, mock_get_user_id
    ):
        """Test direct call uses PRIVATE scope when no scope specified"""
        mock_get_user_id.return_value = 1
        mock_task = MagicMock()
        mock_task.uuid = TEST_UUID
        mock_task.status = "in_progress"
        mock_submit_run_with_info.return_value = (mock_task, True)  # (task, is_new)
        mock_update_run.return_value = mock_task
        mock_find.return_value = mock_task  # Mock the subsequent find call

        @task(name="test_call_private_default_unique")
        def call_task_2(arg1: int) -> None:
            pass

        call_task_2(123)

        # Verify SubmitTaskCommand.run_with_info was called
        mock_submit_run_with_info.assert_called_once()

    @patch("superset.commands.tasks.update.UpdateTaskCommand.run")
    @patch("superset.daos.tasks.TaskDAO.find_one_or_none")
    @patch("superset.commands.tasks.submit.SubmitTaskCommand")
    def test_call_with_custom_options(
        self, mock_submit_command, mock_find, mock_update_run
    ):
        """Test direct call forwards custom task options to SubmitTaskCommand"""
        mock_task = MagicMock()
        mock_task.uuid = TEST_UUID
        mock_task.status = "in_progress"
        mock_submit_command.return_value.run_with_info.return_value = (mock_task, True)
        mock_update_run.return_value = mock_task
        mock_find.return_value = mock_task  # Mock the subsequent find call

        @task(name="test_call_custom_unique", scope=TaskScope.SYSTEM)
        def call_task_3(arg1: int) -> None:
            pass

        # Use custom task key and name, plus a prerequisite dependency
        call_task_3(
            123,
            options=TaskOptions(
                task_key="custom_key",
                task_name="Custom Task Name",
                depends_on=[TEST_UUID],
            ),
        )

        # The synchronous path must submit the same options the async path does,
        # including depends_on (silently dropping it would run the task before its
        # prerequisites).
        mock_submit_command.assert_called_once_with(
            {
                "task_type": "test_call_custom_unique",
                "task_key": "custom_key",
                "task_name": "Custom Task Name",
                "scope": TaskScope.SYSTEM.value,
                "properties": {"execution_mode": "sync"},
                "depends_on": [TEST_UUID],
            }
        )

    def test_call_shared_task_requires_task_key(self):
        """Test shared task direct call requires explicit task_key"""

        @task(name="test_shared_call_requires_key", scope=TaskScope.SHARED)
        def shared_task(arg1: int) -> None:
            pass

        # Should raise ValueError when no task_key provided
        with pytest.raises(
            ValueError,
            match="Shared task.*requires an explicit task_key.*for deduplication",
        ):
            shared_task(123)

    @patch("superset.commands.tasks.update.UpdateTaskCommand.run")
    @patch("superset.daos.tasks.TaskDAO.find_one_or_none")
    @patch("superset.commands.tasks.submit.SubmitTaskCommand.run_with_info")
    def test_call_shared_task_works_with_task_key(
        self, mock_submit_run_with_info, mock_find, mock_update_run
    ):
        """Test shared task direct call works with task_key"""
        mock_task = MagicMock()
        mock_task.uuid = TEST_UUID
        mock_task.status = "in_progress"
        mock_submit_run_with_info.return_value = (mock_task, True)  # (task, is_new)
        mock_update_run.return_value = mock_task
        mock_find.return_value = mock_task

        @task(name="test_shared_call_with_key", scope=TaskScope.SHARED)
        def shared_task(arg1: int) -> None:
            pass

        # Should work with task_key provided
        shared_task(123, options=TaskOptions(task_key="valid_key"))
        mock_submit_run_with_info.assert_called_once()

    @patch("superset.utils.core.get_user_id")
    @patch("superset.commands.tasks.update.UpdateTaskCommand.run")
    @patch("superset.daos.tasks.TaskDAO.find_one_or_none")
    @patch("superset.commands.tasks.submit.SubmitTaskCommand.run_with_info")
    def test_call_private_task_allows_no_task_key(
        self, mock_submit_run_with_info, mock_find, mock_update_run, mock_get_user_id
    ):
        """Test private task direct call works without task_key"""
        mock_get_user_id.return_value = 1
        mock_task = MagicMock()
        mock_task.uuid = TEST_UUID
        mock_task.status = "in_progress"
        mock_submit_run_with_info.return_value = (mock_task, True)  # (task, is_new)
        mock_update_run.return_value = mock_task
        mock_find.return_value = mock_task

        @task(name="test_private_call_no_key", scope=TaskScope.PRIVATE)
        def private_task(arg1: int) -> None:
            pass

        # Should work without task_key (generates random UUID)
        private_task(123)
        mock_submit_run_with_info.assert_called_once()


def test_an_extension_task_runs_in_its_extension_context() -> None:
    """A worker runs an extension's task long after the extension loaded."""
    from superset.extensions.context import extension_context, get_context
    from tests.unit_tests.extensions.storage.conftest import create_manifest

    seen: list[str] = []

    def probe() -> None:
        seen.append(get_context().extension.id)

    with patch.dict(TaskRegistry._tasks, clear=True):
        with extension_context(create_manifest("acme", "jobs")):
            task(probe)
            # Registering the same function again stays allowed, though each
            # registration binds it in a wrapper of its own.
            task(probe)
        name = "extensions.acme.jobs.probe"
        TaskRegistry.get_executor(name)()

    assert seen == ["acme.jobs"]
