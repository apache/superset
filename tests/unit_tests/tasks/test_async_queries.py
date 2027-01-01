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
"""Unit tests for the GTF chart-data fan-out orchestrator."""

from decimal import Decimal
from typing import Any, cast, Literal, TYPE_CHECKING
from unittest import mock
from uuid import uuid4

import pandas as pd
import pytest
from flask import Flask, g, has_request_context
from pytest_mock import MockerFixture
from superset_core.tasks.types import TaskStatus

from superset.common.db_query_status import QueryStatus
from superset.common.query_serialization import SerializedQuery
from superset.exceptions import (
    InvalidPostProcessingError,
    QueryObjectValidationError,
    QueryObjectValidationMessage,
)
from superset.tasks.utils import error_update
from tests.conftest import with_config

if TYPE_CHECKING:
    from superset_core.tasks.types import TaskProperties


@pytest.fixture
def skip_async_query_event(mocker: MockerFixture) -> None:
    """Entrypoint tests use MagicMock timing, which the real event helper rejects."""
    mocker.patch("superset.tasks.async_queries._log_async_query_event")


def _fake_query_context(
    num_queries: int,
    contribution_idx: int | None = None,
    totals_idx: int | None = 0,
):
    """Build a MagicMock QueryContext with ``num_queries`` queries.

    When ``contribution_idx`` is set, ``prepare_contribution_totals`` reports that
    query as using contribution post-processing, optionally coupled to ``totals_idx``.
    """
    ctx = mock.MagicMock()
    ctx.queries = [mock.MagicMock(name=f"q{i}") for i in range(num_queries)]
    ctx.cache_values = {"queries": [{"i": i} for i in range(num_queries)]}
    ctx.query_cache_key.side_effect = lambda q: f"key-{ctx.queries.index(q)}"
    if contribution_idx is not None:
        ctx.prepare_contribution_totals.return_value = ([contribution_idx], totals_idx)
    else:
        ctx.prepare_contribution_totals.return_value = ([], None)
    return ctx


def _serialized_query() -> SerializedQuery:
    return SerializedQuery(
        datasource={"id": 1, "type": "table"},
        query={"metrics": ["count"], "columns": ["name"], "time_range": "No filter"},
        form_data=None,
        result_type="full",
        result_format="json",
        force=False,
        custom_cache_timeout=None,
    )


def _patch_schedule(mocker: MockerFixture):
    """Patch execute_chart_query.schedule to return Tasks with unique uuids."""
    scheduled = []

    def _schedule(*args, **kwargs):
        task = mock.MagicMock()
        task.uuid = uuid4()
        scheduled.append({"args": args, "kwargs": kwargs, "task": task})
        return task

    mocker.patch(
        "superset.tasks.async_queries.execute_chart_query.schedule",
        side_effect=_schedule,
    )
    mocker.patch(
        "superset.tasks.async_queries.serialize_query",
        side_effect=lambda ctx, index, dashboard_id=None: {
            "query": index,
            **({} if dashboard_id is None else {"dashboard_id": dashboard_id}),
        },
    )
    guest = mocker.patch("superset.tasks.async_queries.security_manager")
    # Force a sync return (a bare patched method resolves to an AsyncMock whose
    # call is a truthy coroutine here); see the GAQ→GTF testing notes.
    guest.get_current_guest_user_if_guest = mock.MagicMock(return_value=None)
    return scheduled


def test_fan_out_schedules_one_task_per_query(mocker: MockerFixture) -> None:
    from superset.tasks.async_queries import submit_chart_data_query_tasks

    scheduled = _patch_schedule(mocker)
    ctx = _fake_query_context(3)

    result = submit_chart_data_query_tasks(ctx, user_id=7)

    assert len(scheduled) == 3
    # The 202 body carries the query tasks' uuids, in query order.
    assert result["task_ids"] == [str(s["task"].uuid) for s in scheduled]
    # ...plus a status-poll cursor captured before the tasks were scheduled.
    assert isinstance(result["cursor"], str)
    # Independent queries carry no dependency and do not read dependency payloads.
    for call in scheduled:
        assert call["kwargs"]["options"].depends_on is None
        assert call["args"][3] is False  # requires_totals


@with_config({"QUERY_LOG_COMMENT_FUNC": lambda database, context: "tag"})
def test_fan_out_carries_query_log_context(mocker: MockerFixture) -> None:
    from superset.tasks.async_queries import submit_chart_data_query_tasks

    scheduled = _patch_schedule(mocker)
    mocker.patch(
        "superset.tasks.async_queries.get_query_log_context",
        return_value={"user": "admin", "chart_id": 1, "report_id": 9},
    )

    submit_chart_data_query_tasks(_fake_query_context(2), user_id=7)

    for call in scheduled:
        assert call["kwargs"]["query_log_context"] == {
            "user": "admin",
            "chart_id": 1,
            "report_id": 9,
        }


@with_config({"QUERY_LOG_COMMENT_FUNC": None})
def test_fan_out_carries_dashboard_id_in_the_serialized_query(
    mocker: MockerFixture,
) -> None:
    """The id must not depend on QUERY_LOG_COMMENT_FUNC forwarding the context."""
    from superset.tasks.async_queries import submit_chart_data_query_tasks

    scheduled = _patch_schedule(mocker)
    mocker.patch(
        "superset.tasks.async_queries.get_query_log_context",
        return_value={"dashboard_id": 5},
    )

    submit_chart_data_query_tasks(_fake_query_context(2), user_id=7)

    for call in scheduled:
        assert call["args"][0]["dashboard_id"] == 5
        assert "query_log_context" not in call["kwargs"]


@with_config({"QUERY_LOG_COMMENT_FUNC": None})
def test_fan_out_omits_dashboard_id_when_request_has_none(
    mocker: MockerFixture,
) -> None:
    from superset.tasks.async_queries import submit_chart_data_query_tasks

    scheduled = _patch_schedule(mocker)
    mocker.patch(
        "superset.tasks.async_queries.get_query_log_context",
        return_value={},
    )

    submit_chart_data_query_tasks(_fake_query_context(2), user_id=7)

    for call in scheduled:
        assert "dashboard_id" not in call["args"][0]


@with_config({"QUERY_LOG_COMMENT_FUNC": None})
def test_fan_out_omits_query_log_context_when_disabled(mocker: MockerFixture) -> None:
    from superset.tasks.async_queries import submit_chart_data_query_tasks

    scheduled = _patch_schedule(mocker)

    submit_chart_data_query_tasks(_fake_query_context(2), user_id=7)

    for call in scheduled:
        assert "query_log_context" not in call["kwargs"]


def test_contribution_query_depends_on_totals(mocker: MockerFixture) -> None:
    from superset.tasks.async_queries import submit_chart_data_query_tasks

    scheduled = _patch_schedule(mocker)
    # query 1 is a contribution query; query 0 is the totals query.
    ctx = _fake_query_context(2, contribution_idx=1)

    submit_chart_data_query_tasks(ctx, user_id=7)

    # Totals query (index 0) is scheduled first with no dependency.
    totals_call = scheduled[0]
    assert totals_call["kwargs"]["options"].depends_on is None
    assert totals_call["args"][3] is False  # requires_totals
    assert totals_call["kwargs"]["is_totals_prerequisite"] is True
    assert totals_call["kwargs"]["options"].task_key != "key-0"

    # The contribution query depends on the totals task and reads its payload.
    dep_call = next(c for c in scheduled if c["args"][0] == {"query": 1})
    assert dep_call["kwargs"]["options"].depends_on == [totals_call["task"]]
    assert dep_call["args"][3] is True  # requires_totals
    assert "is_totals_prerequisite" not in dep_call["kwargs"]
    assert dep_call["kwargs"]["options"].task_key == "key-1"


def test_contribution_query_without_totals_runs_locally(
    mocker: MockerFixture,
) -> None:
    from superset.tasks.async_queries import submit_chart_data_query_tasks

    scheduled = _patch_schedule(mocker)
    ctx = _fake_query_context(1, contribution_idx=0, totals_idx=None)

    submit_chart_data_query_tasks(ctx, user_id=7)

    assert len(scheduled) == 1
    assert scheduled[0]["kwargs"]["options"].depends_on is None
    assert scheduled[0]["args"][3] is False  # requires_totals


@pytest.mark.usefixtures("skip_async_query_event")
def test_failed_non_totals_sql_query_preserves_readback(
    mocker: MockerFixture,
) -> None:
    """Ordinary SQL failures retain the base task's structured-error readback path."""
    from superset.tasks.async_queries import execute_chart_query

    query_context: mock.MagicMock = mocker.MagicMock()
    query_context.datasource.type = "table"
    query_context.queries = [mocker.MagicMock()]
    query_context.get_df_payload_result.return_value.payload = {
        "status": QueryStatus.FAILED,
        "error": "driver failure",
        "errors": [
            {
                "message": "Friendly engine error",
                "error_type": "GENERIC_DB_ENGINE_ERROR",
            }
        ],
        "cache_key": "failed-sql-key",
    }
    task_context: mock.MagicMock = mocker.MagicMock()
    mocker.patch("superset.tasks.async_queries._resolve_user")
    mocker.patch("superset.tasks.async_queries.override_user")
    mocker.patch(
        "superset.tasks.async_queries.load_serialized_query", return_value=query_context
    )
    mocker.patch("superset.tasks.async_queries.get_context", return_value=task_context)

    execute_chart_query.func(_serialized_query(), user_id=7)

    task_context.update_task.assert_called_once_with(
        payload={"cache_key": "failed-sql-key"}, immediate=True
    )
    query_context.raise_for_access.assert_not_called()
    assert (
        query_context.get_df_payload_result.return_value.payload["errors"][0]["message"]
        == "Friendly engine error"
    )


@pytest.mark.parametrize("validation_failure", [False, True])
def test_chart_worker_scheduler_records_validation_failure(
    app_context: None, mocker: MockerFixture, validation_failure: bool
) -> None:
    """The real executor records typed worker failures, not a success transition."""
    # Avoid app-init regression: scheduler imports task models before the app fixture.
    from superset.tasks.async_queries import execute_chart_query
    from superset.tasks.scheduler import _execute_task_body

    query_context: mock.MagicMock = mocker.MagicMock()
    query_context.queries = [mocker.MagicMock()]
    query_context.get_df_payload_result.return_value.payload = {
        "status": QueryStatus.FAILED if validation_failure else QueryStatus.SUCCESS,
        "error": QueryObjectValidationMessage(
            QueryObjectValidationError("Invalid filter")
        )
        if validation_failure
        else None,
        "cache_key": "worker-key",
    }
    task: mock.MagicMock = mocker.MagicMock()
    task.uuid = uuid4()
    task.properties_dict = {}
    task_context: mock.MagicMock = mocker.MagicMock()
    task_context.aborting_in_flight = False
    task_context.fence_triggered = False
    task_context._abort_detected = False
    task_context.timeout_triggered = False
    task_context.error_properties.side_effect = error_update

    def transition_status(**kwargs: Any) -> mock.MagicMock:
        """Keep the fake DAO row in sync with the executor's actual transitions."""
        task.status = kwargs["new_status"].value
        return mock.MagicMock(run=mock.MagicMock(return_value=True))

    transition: mock.MagicMock = mocker.patch(
        "superset.commands.tasks.internal_update.InternalStatusTransitionCommand",
        side_effect=transition_status,
    )
    mocker.patch("superset.tasks.scheduler.TaskContext", return_value=task_context)
    mocker.patch("superset.tasks.scheduler.TaskDAO.find_one_or_none", return_value=task)
    mocker.patch(
        "superset.tasks.scheduler.TaskRegistry.get_executor",
        return_value=execute_chart_query.func,
    )
    mocker.patch("superset.tasks.scheduler.TaskManager")
    mocker.patch("superset.tasks.async_queries.get_context", return_value=task_context)
    mocker.patch("superset.tasks.async_queries._resolve_user")
    mocker.patch("superset.tasks.async_queries.override_user")
    mocker.patch(
        "superset.tasks.async_queries.load_serialized_query", return_value=query_context
    )

    result: dict[str, Any] = _execute_task_body(
        task,
        task.uuid,
        "superset.query_object_v1",
        (_serialized_query(),),
        {},
        mocker.MagicMock(),
    )
    assert result["status"] == (
        TaskStatus.FAILURE.value if validation_failure else TaskStatus.SUCCESS.value
    )
    statuses: list[TaskStatus] = [
        call.kwargs["new_status"] for call in transition.call_args_list
    ]
    assert statuses == [
        TaskStatus.IN_PROGRESS,
        TaskStatus.FAILURE if validation_failure else TaskStatus.SUCCESS,
    ]
    query_context.get_df_payload_result.assert_called_once()
    if validation_failure:
        assert (
            transition.call_args.kwargs["properties"]["error_message"]
            == "Error: Invalid filter"
        )
        assert (
            transition.call_args.kwargs["properties"]["private"]["framework"][
                "exception_type"
            ]
            == "QueryObjectValidationError"
        )
        task_context.update_task.assert_not_called()
    else:
        task_context.update_task.assert_called_once_with(
            payload={"cache_key": "worker-key"}, immediate=True
        )


@pytest.mark.usefixtures("skip_async_query_event")
def test_execute_chart_query_publishes_cache_key_payload(
    mocker: MockerFixture,
) -> None:
    from superset.tasks.async_queries import execute_chart_query

    query_obj = mocker.MagicMock()
    query_context = mocker.MagicMock()
    query_context.queries = [query_obj]
    query_context.get_df_payload_result.return_value.payload = {
        "cache_key": "chart-cache-key"
    }
    task_context = mocker.MagicMock()

    mocker.patch(
        "superset.tasks.async_queries._resolve_user",
        return_value=mocker.MagicMock(),
    )
    mocker.patch("superset.tasks.async_queries.override_user")
    mocker.patch(
        "superset.tasks.async_queries.load_serialized_query",
        return_value=query_context,
    )
    mocker.patch(
        "superset.tasks.async_queries.get_context",
        return_value=task_context,
    )

    execute_chart_query.func(_serialized_query(), user_id=7)

    query_context.get_df_payload_result.assert_called_once_with(query_obj)
    task_context.update_task.assert_called_once_with(
        payload={"cache_key": "chart-cache-key"}, immediate=True
    )


@pytest.mark.usefixtures("skip_async_query_event")
def test_execute_chart_query_restores_query_log_context(
    mocker: MockerFixture,
) -> None:
    from flask import g

    from superset.tasks.async_queries import execute_chart_query

    query_context = mocker.MagicMock()
    query_context.queries = [mocker.MagicMock()]
    seen: list[dict[str, Any] | None] = []

    def run_query(query_obj: Any) -> Any:
        seen.append(g.get("query_log_context"))
        return mocker.MagicMock(payload={})

    query_context.get_df_payload_result.side_effect = run_query
    mocker.patch(
        "superset.tasks.async_queries._resolve_user", return_value=mocker.MagicMock()
    )
    mocker.patch("superset.tasks.async_queries.override_user")
    mocker.patch(
        "superset.tasks.async_queries.load_serialized_query",
        return_value=query_context,
    )
    mocker.patch(
        "superset.tasks.async_queries.get_context", return_value=mocker.MagicMock()
    )

    execute_chart_query.func(
        _serialized_query(), user_id=7, query_log_context={"report_id": 9}
    )

    assert seen == [{"report_id": 9}]
    assert g.get("query_log_context") is None


@pytest.mark.usefixtures("skip_async_query_event")
def test_execute_chart_query_reestablishes_form_data(
    mocker: MockerFixture,
) -> None:
    """The worker has no request context, so g.form_data must be re-established
    from the serialized payload as a *body*-shaped dict (datasource + per-query
    fields) — otherwise ``get_form_data()``'s fallback can't recover query-level
    filters/url_params and templated datasets render empty, diverging the cache
    key from the submit-time task_key."""
    from superset.tasks.async_queries import execute_chart_query

    query_context = mocker.MagicMock()
    query_context.datasource.id = 5
    query_context.datasource.type = "table"
    query_context.queries = [mocker.MagicMock()]
    query_context.get_df_payload_result.return_value.payload = {}
    mocker.patch(
        "superset.tasks.async_queries._resolve_user", return_value=mocker.MagicMock()
    )
    mocker.patch("superset.tasks.async_queries.override_user")
    manager = mocker.MagicMock()
    manager.attach_mock(
        mocker.patch(
            "superset.tasks.async_queries.load_serialized_query",
            return_value=query_context,
        ),
        "load",
    )
    manager.attach_mock(
        mocker.patch("superset.charts.data.form_data.set_query_context_form_data"),
        "set_fd",
    )
    mocker.patch(
        "superset.tasks.async_queries.get_context", return_value=mocker.MagicMock()
    )

    execute_chart_query.func(_serialized_query(), user_id=7)

    # The context is rebuilt first, then the body-shaped form data is set from it
    # (using the canonical helper, not the flat top-level ``form_data``).
    assert [call[0] for call in manager.mock_calls[:2]] == ["load", "set_fd"]
    manager.set_fd.assert_called_once_with(query_context, 5, "table")


@pytest.mark.usefixtures("skip_async_query_event")
def test_execute_chart_query_form_data_has_body_shape(
    mocker: MockerFixture,
) -> None:
    """End-to-end of the worker's form-data reconstruction: the resulting
    ``g.form_data`` is body-shaped and carries query-level fields (filters,
    url_params) that the Jinja fallback reads from ``form_data['queries'][0]``."""
    from flask import g

    from superset.tasks.async_queries import execute_chart_query

    query = mocker.MagicMock()
    query.to_dict.return_value = {"metrics": ["count"], "columns": ["name"]}
    query.filter = [{"col": "region", "op": "==", "val": "EMEA"}]
    query.time_range = "No filter"

    query_context = mocker.MagicMock()
    query_context.datasource.id = 5
    query_context.datasource.type = "table"
    query_context.form_data = {"url_params": {"region": "EMEA"}, "slice_id": 9}
    query_context.queries = [query]
    query_context.get_df_payload_result.return_value.payload = {}
    mocker.patch(
        "superset.tasks.async_queries._resolve_user", return_value=mocker.MagicMock()
    )
    mocker.patch("superset.tasks.async_queries.override_user")
    mocker.patch(
        "superset.tasks.async_queries.load_serialized_query",
        return_value=query_context,
    )
    mocker.patch(
        "superset.tasks.async_queries.get_context", return_value=mocker.MagicMock()
    )

    # set_query_context_form_data is NOT mocked here — assert the real body shape.
    execute_chart_query.func(_serialized_query(), user_id=7)

    assert g.form_data["datasource"] == {"id": 5, "type": "table"}
    assert len(g.form_data["queries"]) == 1
    assert g.form_data["queries"][0]["url_params"] == {"region": "EMEA"}
    assert g.form_data["queries"][0]["filters"] == query.filter


@pytest.mark.usefixtures("skip_async_query_event")
def test_execute_chart_query_reads_totals_key_from_dependency_payload(
    mocker: MockerFixture,
) -> None:
    from superset.tasks.async_queries import execute_chart_query

    query_obj = mocker.MagicMock()
    query_context = mocker.MagicMock()
    query_context.queries = [query_obj]
    query_context.get_df_payload_result.return_value.payload = {
        "cache_key": "main-cache-key"
    }
    task_context = mocker.MagicMock()
    task_context.get_dependency_payloads.return_value = [
        {"cache_key": "totals-cache-key"}
    ]
    inject = mocker.patch("superset.tasks.async_queries._inject_contribution_totals")

    mocker.patch(
        "superset.tasks.async_queries._resolve_user",
        return_value=mocker.MagicMock(),
    )
    mocker.patch("superset.tasks.async_queries.override_user")
    mocker.patch(
        "superset.tasks.async_queries.load_serialized_query",
        return_value=query_context,
    )
    mocker.patch(
        "superset.tasks.async_queries.get_context",
        return_value=task_context,
    )

    execute_chart_query.func(_serialized_query(), user_id=7, requires_totals=True)

    inject.assert_called_once_with(query_obj, "totals-cache-key")
    task_context.update_task.assert_called_once_with(
        payload={"cache_key": "main-cache-key"}, immediate=True
    )


def test_get_dependency_cache_key_requires_payload(mocker: MockerFixture) -> None:
    from superset.exceptions import SupersetException
    from superset.tasks.async_queries import _get_dependency_cache_key

    task_context = mocker.MagicMock()
    task_context.get_dependency_payloads.return_value = [{}]
    mocker.patch(
        "superset.tasks.async_queries.get_context",
        return_value=task_context,
    )

    with pytest.raises(SupersetException):
        _get_dependency_cache_key()


def test_guest_token_forwarded(mocker: MockerFixture) -> None:
    from superset.tasks.async_queries import submit_chart_data_query_tasks

    scheduled = _patch_schedule(mocker)
    guest = mock.MagicMock()
    guest.guest_token = {"user": {"username": "guest"}}
    sm = mocker.patch("superset.tasks.async_queries.security_manager")
    sm.get_current_guest_user_if_guest = mock.MagicMock(return_value=guest)
    ctx = _fake_query_context(1)

    submit_chart_data_query_tasks(ctx, user_id=None)

    # The guest token is passed to the task so the worker can impersonate.
    assert scheduled[0]["args"][2] == guest.guest_token


def test_task_name_prefers_slice_name(mocker: MockerFixture) -> None:
    from superset.tasks.async_queries import submit_chart_data_query_tasks

    scheduled = _patch_schedule(mocker)
    ctx = _fake_query_context(1)
    ctx.slice_.slice_name = "Sales by Region"

    submit_chart_data_query_tasks(ctx, user_id=1)

    assert scheduled[0]["kwargs"]["options"].task_name == "Sales by Region"


def test_task_name_falls_back_to_dataset_name(mocker: MockerFixture) -> None:
    from superset.tasks.async_queries import submit_chart_data_query_tasks

    scheduled = _patch_schedule(mocker)
    ctx = _fake_query_context(1)
    ctx.slice_ = None  # ad-hoc / unsaved chart → no slice name
    ctx.datasource.name = "cleaned_sales_data"

    submit_chart_data_query_tasks(ctx, user_id=1)

    assert scheduled[0]["kwargs"]["options"].task_name == "cleaned_sales_data"


def test_task_name_disambiguates_multiple_queries(mocker: MockerFixture) -> None:
    from superset.tasks.async_queries import submit_chart_data_query_tasks

    scheduled = _patch_schedule(mocker)
    ctx = _fake_query_context(2)
    ctx.slice_ = None
    ctx.datasource.name = "births"

    submit_chart_data_query_tasks(ctx, user_id=1)

    names = [s["kwargs"]["options"].task_name for s in scheduled]
    assert names == ["births (1)", "births (2)"]


def _make_task(properties: "TaskProperties | None" = None):
    """A real ``Task`` seeded with ``properties`` (no DB — property JSON only)."""
    from superset.models.tasks import Task
    from superset.tasks.utils import serialize_properties

    task = Task()
    task.properties = serialize_properties(properties or {})
    return task


def _consumers(task) -> list[str]:
    return (
        task.properties_dict.get("private", {})
        .get("subscription", {})
        .get("consumers", [])
    )


def test_chart_query_task_registers_subscription_policy() -> None:
    """The chart-data task type wires its per-tab consumer policy at import."""
    from superset.tasks.async_queries import (
        CHART_QUERY_TASK,
        ChartQueryConsumerPolicy,
    )
    from superset.tasks.registry import TaskRegistry

    policy = TaskRegistry.get_subscription_policy(CHART_QUERY_TASK)
    assert isinstance(policy, ChartQueryConsumerPolicy)


def test_consumer_policy_on_subscribe_adds_dedups_and_preserves_framework() -> None:
    from superset.tasks.async_queries import ChartQueryConsumerPolicy

    policy = ChartQueryConsumerPolicy()
    # Seed a framework-owned key to prove the task-namespace write leaves it intact.
    task = _make_task({"private": {"framework": {"celery_task_id": "c1"}}})

    policy.on_subscribe(task, principal="user:5", client_ref="A")
    policy.on_subscribe(task, principal="user:5", client_ref="B")
    policy.on_subscribe(task, principal="user:5", client_ref="A")  # idempotent

    assert _consumers(task) == ["user:5:A", "user:5:B"]
    assert task.properties_dict["private"]["framework"]["celery_task_id"] == "c1"


def test_consumer_policy_detach_then_last_tab_aborts() -> None:
    from superset.tasks.async_queries import ChartQueryConsumerPolicy

    policy = ChartQueryConsumerPolicy()
    task = _make_task()
    policy.on_subscribe(task, principal="user:5", client_ref="A")
    policy.on_subscribe(task, principal="user:5", client_ref="B")

    # First tab leaving -> principal still has another tab -> keep task alive.
    assert policy.on_unsubscribe(task, principal="user:5", client_ref="A") is False
    assert _consumers(task) == ["user:5:B"]

    # Last tab leaving -> principal is done -> proceed to unsubscribe/abort.
    assert policy.on_unsubscribe(task, principal="user:5", client_ref="B") is True
    assert _consumers(task) == []


def test_consumer_policy_scopes_by_principal() -> None:
    from superset.tasks.async_queries import ChartQueryConsumerPolicy

    policy = ChartQueryConsumerPolicy()
    task = _make_task()
    policy.on_subscribe(task, principal="user:5", client_ref="A")
    policy.on_subscribe(task, principal="user:7", client_ref="B")

    # user 5's only tab leaving proceeds (its last tab), but user 7's entry stays.
    assert policy.on_unsubscribe(task, principal="user:5", client_ref="A") is True
    assert _consumers(task) == ["user:7:B"]


def test_consumer_policy_without_client_ref_is_principal_grain() -> None:
    from superset.tasks.async_queries import ChartQueryConsumerPolicy

    policy = ChartQueryConsumerPolicy()
    task = _make_task()
    # No tab id: record nothing and proceed like a plain principal-grain cancel.
    policy.on_subscribe(task, principal="user:5", client_ref=None)
    assert _consumers(task) == []
    assert policy.on_unsubscribe(task, principal="user:5", client_ref=None) is True


def test_consumer_policy_no_client_ref_clears_that_principals_tab_entries() -> None:
    """A principal-grain unsubscribe drops all of that principal's tab entries so
    later status events aren't routed to a principal that has left, while other
    principals' entries are preserved."""
    from superset.tasks.async_queries import ChartQueryConsumerPolicy

    policy = ChartQueryConsumerPolicy()
    task = _make_task()
    policy.on_subscribe(task, principal="user:5", client_ref="A")
    policy.on_subscribe(task, principal="user:5", client_ref="B")
    policy.on_subscribe(task, principal="user:7", client_ref="C")

    assert policy.on_unsubscribe(task, principal="user:5", client_ref=None) is True
    assert _consumers(task) == ["user:7:C"]


def test_consumer_policy_routing_channels_are_the_consumers() -> None:
    """Per-tab realtime routing keys are exactly the recorded consumer entries;
    empty -> None so fanout falls back to principal-grain."""
    from superset.tasks.async_queries import ChartQueryConsumerPolicy

    policy = ChartQueryConsumerPolicy()
    task = _make_task()
    assert policy.routing_channels(task) is None  # no consumers yet

    policy.on_subscribe(task, principal="user:5", client_ref="A")
    policy.on_subscribe(task, principal="user:7", client_ref="B")
    assert policy.routing_channels(task) == ["user:5:A", "user:7:B"]


def test_inject_contribution_totals_includes_decimal_metrics(
    mocker: MockerFixture,
) -> None:
    """The cached totals must sum Decimal metrics, as the synchronous path does.

    ``_inject_contribution_totals`` exists to reproduce what
    ``ensure_totals_available`` computes, reading the prerequisite task's cached
    dataframe instead of re-running the totals query. A driver that returns
    NUMERIC as ``decimal.Decimal`` gives that dataframe an object-dtype column,
    so a dtype-kind test would drop the metric here and leave ``contribution()``
    writing a zero for every row -- the two paths would disagree on the same
    data.
    """
    from superset.tasks.async_queries import _inject_contribution_totals

    cache = mocker.MagicMock()
    cache.is_loaded = True
    cache.df = pd.DataFrame(
        {
            "decimal_metric": [Decimal("40.0")],
            "float_metric": [10.0],
            "label": ["total"],
        }
    )
    mocker.patch(
        "superset.common.utils.query_cache_manager.QueryCacheManager.get",
        return_value=cache,
    )

    query_obj = mocker.MagicMock()
    query_obj.post_processing = [
        {"operation": "contribution", "options": {"columns": ["decimal_metric"]}}
    ]

    _inject_contribution_totals(query_obj, "totals-cache-key")

    totals = query_obj.post_processing[0]["options"]["contribution_totals"]
    assert totals == {"decimal_metric": Decimal("40.0"), "float_metric": 10.0}
    assert "label" not in totals


@pytest.mark.usefixtures("skip_async_query_event")
@pytest.mark.parametrize("enabled", [False, True])
def test_execute_semantic_query_refuses_disabled_worker(
    mocker: MockerFixture, enabled: bool
) -> None:
    """The worker reconstructs through the real datasource gate before cache/query."""
    from superset.semantic_layers.access import SemanticLayersDisabledError
    from superset.tasks.async_queries import execute_chart_query

    payload: SerializedQuery = _serialized_query()
    payload["datasource"] = {"id": 17, "type": "semantic_view"}
    mocker.patch(
        "superset.feature_flag_manager.is_feature_enabled", return_value=enabled
    )
    mocker.patch("superset.tasks.async_queries._resolve_user")
    mocker.patch("superset.tasks.async_queries.override_user")
    mocker.patch("superset.tasks.async_queries.get_context")
    mocker.patch("superset.common.query_context.QueryContext.get_df_payload_result")
    lookup: mock.MagicMock = mocker.patch("superset.daos.datasource.db.session.query")
    execute: mock.MagicMock = mocker.patch(
        "superset.semantic_layers.models.SemanticView.get_query_result"
    )
    if enabled:
        execute_chart_query.func(payload, user_id=7)
        lookup.assert_called_once()
    else:
        with pytest.raises(SemanticLayersDisabledError):
            execute_chart_query.func(payload, user_id=7)
        lookup.assert_not_called()
    execute.assert_not_called()


@pytest.mark.usefixtures("skip_async_query_event")
@pytest.mark.parametrize("reason", ["incomplete", "unverified", None])
def test_completeness_failure_does_not_publish_task_success(
    mocker: MockerFixture,
    reason: Literal["incomplete", "unverified"] | None,
) -> None:
    from superset.exceptions import SemanticResultCompletenessError
    from superset.tasks.async_queries import execute_chart_query

    query_context: mock.MagicMock = mocker.MagicMock()
    query_context.queries = [mocker.MagicMock()]
    error: Exception = (
        SemanticResultCompletenessError(reason)
        if reason is not None
        else RuntimeError("PRIVATE provider error")
    )
    query_context.get_df_payload_result.side_effect = error
    task_context: mock.MagicMock = mocker.MagicMock()
    mocker.patch(
        "superset.tasks.async_queries._resolve_user", return_value=mocker.MagicMock()
    )
    mocker.patch("superset.tasks.async_queries.override_user")
    mocker.patch(
        "superset.tasks.async_queries.load_serialized_query", return_value=query_context
    )
    mocker.patch("superset.tasks.async_queries.get_context", return_value=task_context)
    with pytest.raises(type(error)):
        execute_chart_query.func(_serialized_query(), user_id=7)
    if reason is None:
        task_context.update_task.assert_not_called()
    else:
        task_context.update_task.assert_called_once_with(
            payload={"semantic_result_error": reason}, immediate=True
        )


@pytest.mark.parametrize(
    "frame, accepted",
    [
        ({"revenue": [130]}, True),
        # An ordinary grouped read truncated to one row, grouped by an ad hoc
        # or temporal column, still carries that column.
        ({"region (adhoc)": ["A"], "revenue": [40]}, False),
        ({"__timestamp": ["2024-01-01"], "revenue": [40]}, False),
        ({"revenue": [40, 30]}, False),
    ],
    ids=["window-totals", "adhoc-group", "temporal-group", "rows"],
)
def test_window_pages_accept_only_window_totals(
    mocker: MockerFixture, frame: dict[str, list[Any]], accepted: bool
) -> None:
    from superset.exceptions import SupersetException
    from superset.tasks.async_queries import _inject_contribution_totals

    cache = mocker.MagicMock()
    cache.is_loaded = True
    cache.df = pd.DataFrame(frame)
    mocker.patch(
        "superset.common.utils.query_cache_manager.QueryCacheManager.get",
        return_value=cache,
    )
    page = mocker.MagicMock()
    page.metric_names = ["revenue", "other"]
    page.post_processing = [
        {
            "operation": "contribution",
            "options": {"columns": ["revenue"], "window_row_limit": 6},
        }
    ]

    if accepted:
        _inject_contribution_totals(page, "window-key")
        assert page.post_processing[0]["options"]["contribution_totals"] == {
            "revenue": 130
        }
    else:
        with pytest.raises(SupersetException, match="Window totals"):
            _inject_contribution_totals(page, "window-key")


def test_window_page_refuses_a_percentage_the_window_left_out(
    mocker: MockerFixture,
) -> None:
    """A semantic view's window sums only its numeric metrics. When it leaves
    out the page's percentage metric, the page is refused as on the
    synchronous path, naming the metric, rather than divided by nothing."""
    from superset.tasks.async_queries import _inject_contribution_totals
    from superset.utils.pandas_postprocessing import contribution

    cache = mocker.MagicMock()
    cache.is_loaded = True
    cache.df = pd.DataFrame({"other": [1]})
    mocker.patch(
        "superset.common.utils.query_cache_manager.QueryCacheManager.get",
        return_value=cache,
    )
    page = mocker.MagicMock()
    page.metric_names = ["revenue", "other"]
    page.post_processing = [
        {
            "operation": "contribution",
            "options": {"columns": ["revenue"], "window_row_limit": 6},
        }
    ]

    _inject_contribution_totals(page, "window-key")

    with pytest.raises(InvalidPostProcessingError, match="revenue is not numeric"):
        contribution(
            pd.DataFrame({"revenue": [1, 2], "other": [1, 1]}),
            **page.post_processing[0]["options"],
        )


def _miss_result(**payload: Any) -> Any:
    from superset.common.chart_data_timing import (
        QueryAcquisitionResult,
        QueryAcquisitionTiming,
    )

    return QueryAcquisitionResult(
        payload={"cache_key": "abc", **payload},
        timing=QueryAcquisitionTiming(
            query_planning_ns=0,
            cache_resolution_ns=0,
            data_acquisition_ns=2_500_000,
            payload_assembly_ns=0,
        ),
    )


def _hit_result() -> Any:
    from superset.common.chart_data_timing import (
        QueryAcquisitionResult,
        QueryAcquisitionTiming,
    )

    return QueryAcquisitionResult(
        payload={"cache_key": "abc"},
        timing=QueryAcquisitionTiming(
            query_planning_ns=0,
            cache_resolution_ns=0,
            data_acquisition_ns=None,
            payload_assembly_ns=0,
        ),
    )


def test_log_async_query_event_records_miss_latency(mocker: MockerFixture) -> None:
    from superset.tasks.async_queries import _log_async_query_event

    event_logger = mocker.patch(
        "superset.tasks.async_queries.event_logger", new=mocker.MagicMock()
    )
    task_uuid = uuid4()
    mocker.patch(
        "superset.tasks.async_queries.get_context",
        return_value=mocker.MagicMock(task_uuid=task_uuid),
    )
    mocker.patch(
        "superset.tasks.async_queries.get_query_log_context",
        return_value={"dashboard_id": 5},
    )
    query_context = mocker.MagicMock()
    query_context.slice_.id = 12

    _log_async_query_event(
        query_context, _miss_result(status=QueryStatus.SUCCESS), 2, True
    )

    kwargs = event_logger.log_with_context.call_args.kwargs
    assert kwargs["action"] == "async_chart_query"
    assert kwargs["duration"].total_seconds() == 0.0025
    assert kwargs["log_to_statsd"] is False
    assert kwargs["include_request_data"] is False
    assert kwargs["job_id"] == str(task_uuid)
    assert kwargs["slice_id"] == 12
    assert kwargs["dashboard_id"] == 5
    assert kwargs["query_index"] == 2
    assert kwargs["is_totals_prerequisite"] is True
    assert kwargs["query_ms"] == 2.5
    assert kwargs["cache_key"] == "abc"
    assert kwargs["status"] == "success"
    assert "is_cached" not in kwargs


def test_log_async_query_event_logs_failed_query_with_status(
    mocker: MockerFixture,
) -> None:
    from superset.tasks.async_queries import _log_async_query_event

    event_logger = mocker.patch(
        "superset.tasks.async_queries.event_logger", new=mocker.MagicMock()
    )
    mocker.patch("superset.tasks.async_queries.get_context")
    mocker.patch("superset.tasks.async_queries.get_query_log_context", return_value={})

    _log_async_query_event(mocker.MagicMock(), _miss_result(status=QueryStatus.FAILED))

    kwargs = event_logger.log_with_context.call_args.kwargs
    assert kwargs["status"] == "failed"
    assert kwargs["query_ms"] == 2.5


def test_log_async_query_event_without_slice(mocker: MockerFixture) -> None:
    from superset.tasks.async_queries import _log_async_query_event

    event_logger = mocker.patch(
        "superset.tasks.async_queries.event_logger", new=mocker.MagicMock()
    )
    mocker.patch("superset.tasks.async_queries.get_context")
    mocker.patch("superset.tasks.async_queries.get_query_log_context", return_value={})
    query_context = mocker.MagicMock()
    query_context.slice_ = None

    _log_async_query_event(query_context, _miss_result())

    assert event_logger.log_with_context.call_args.kwargs["slice_id"] is None


def test_log_async_query_event_skips_cache_hit(mocker: MockerFixture) -> None:
    from superset.tasks.async_queries import _log_async_query_event

    event_logger = mocker.patch(
        "superset.tasks.async_queries.event_logger", new=mocker.MagicMock()
    )
    warning = mocker.patch("superset.tasks.async_queries.logger.warning")
    mocker.patch("superset.tasks.async_queries.get_context")
    mocker.patch("superset.tasks.async_queries.get_query_log_context", return_value={})

    _log_async_query_event(mocker.MagicMock(), _hit_result())

    event_logger.log_with_context.assert_not_called()
    warning.assert_not_called()


def test_log_async_query_event_swallows_errors(mocker: MockerFixture) -> None:
    from superset.tasks.async_queries import _log_async_query_event

    event_logger = mocker.patch(
        "superset.tasks.async_queries.event_logger", new=mocker.MagicMock()
    )
    warning = mocker.patch("superset.tasks.async_queries.logger.warning")
    mocker.patch("superset.tasks.async_queries.get_context")
    mocker.patch("superset.tasks.async_queries.get_query_log_context", return_value={})
    event_logger.log_with_context.side_effect = RuntimeError("db down")

    _log_async_query_event(mocker.MagicMock(), _miss_result())  # must not raise

    warning.assert_called_once()


def test_log_async_query_event_without_request_context(
    app_context: None, mocker: MockerFixture
) -> None:
    """The real logger must work in a worker: no request, no statsd counter."""
    from superset.tasks.async_queries import _log_async_query_event
    from superset.utils.log import AbstractEventLogger

    logged: list[dict[str, Any]] = []

    class StubLogger(AbstractEventLogger):
        def log(
            self, user_id: int | None, action: str, *args: Any, **kwargs: Any
        ) -> None:
            logged.append({"action": action, **kwargs})

    stub = StubLogger()
    stats = mocker.patch("superset.utils.log.stats_logger_manager")
    mocker.patch("superset.tasks.async_queries.event_logger", stub)
    task_uuid = uuid4()
    mocker.patch(
        "superset.tasks.async_queries.get_context",
        return_value=mocker.MagicMock(task_uuid=task_uuid),
    )
    mocker.patch("superset.tasks.async_queries.get_query_log_context", return_value={})
    query_context = mocker.MagicMock()
    query_context.slice_.id = 12

    _log_async_query_event(query_context, _miss_result(status=QueryStatus.SUCCESS), 1)

    assert len(logged) == 1
    row = logged[0]
    assert row["action"] == "async_chart_query"
    assert row["records"] == [
        {
            "job_id": str(task_uuid),
            "slice_id": 12,
            "dashboard_id": None,
            "query_index": 1,
            "is_totals_prerequisite": False,
            "query_ms": 2.5,
            "status": "success",
            "cache_key": "abc",
        }
    ]
    assert row["duration_ms"] == 2
    assert row["slice_id"] == 12
    assert row["referrer"] is None
    stats.instance.incr.assert_not_called()


def _run_execute_chart_query(
    mocker: MockerFixture,
    query_context: Any,
    serialized: dict[str, Any] | None = None,
    task_context: Any = None,
    **kwargs: Any,
) -> None:
    from superset.tasks.async_queries import execute_chart_query

    mocker.patch(
        "superset.tasks.async_queries._resolve_user", return_value=mocker.MagicMock()
    )
    mocker.patch("superset.tasks.async_queries.override_user")
    mocker.patch(
        "superset.tasks.async_queries.load_serialized_query",
        return_value=query_context,
    )
    mocker.patch(
        "superset.tasks.async_queries.get_context",
        return_value=task_context or mocker.MagicMock(task_uuid=uuid4()),
    )
    payload = cast(SerializedQuery, {**_serialized_query(), **(serialized or {})})
    execute_chart_query.func(payload, user_id=7, **kwargs)


def _query_context_returning(mocker: MockerFixture, result: Any) -> Any:
    query_context = mocker.MagicMock()
    query_context.queries = [mocker.MagicMock()]
    query_context.get_df_payload_result.return_value = result
    return query_context


def test_execute_chart_query_logs_event_after_cache_key_publish(
    mocker: MockerFixture,
) -> None:
    query_context = mocker.MagicMock()
    query_context.queries = [mocker.MagicMock()]
    result = query_context.get_df_payload_result.return_value
    result.payload = {"cache_key": "k"}
    order = mocker.MagicMock()
    log_event = mocker.patch(
        "superset.tasks.async_queries._log_async_query_event",
        side_effect=lambda *a: order.log(),
    )
    task_context = mocker.MagicMock(
        update_task=mocker.MagicMock(side_effect=lambda **kw: order.update())
    )

    _run_execute_chart_query(
        mocker, query_context, {"query_index": 3}, task_context=task_context
    )

    log_event.assert_called_once_with(query_context, result, 3, False, None)
    assert [c[0] for c in order.method_calls] == ["update", "log"]


def test_execute_chart_query_logs_none_index_for_old_payload(
    mocker: MockerFixture,
) -> None:
    query_context = mocker.MagicMock()
    query_context.queries = [mocker.MagicMock()]
    result = query_context.get_df_payload_result.return_value
    result.payload = {"cache_key": "k"}
    log_event = mocker.patch("superset.tasks.async_queries._log_async_query_event")

    _run_execute_chart_query(mocker, query_context)  # no query_index key

    log_event.assert_called_once_with(query_context, result, None, False, None)


def test_execute_chart_query_logs_failed_query_with_status(
    mocker: MockerFixture,
) -> None:
    event_logger = mocker.patch(
        "superset.tasks.async_queries.event_logger", new=mocker.MagicMock()
    )
    warning = mocker.patch("superset.tasks.async_queries.logger.warning")
    mocker.patch("superset.tasks.async_queries.get_query_log_context", return_value={})
    query_context = _query_context_returning(
        mocker, _miss_result(status=QueryStatus.FAILED)
    )

    _run_execute_chart_query(mocker, query_context)

    kwargs = event_logger.log_with_context.call_args.kwargs
    assert kwargs["status"] == "failed"
    warning.assert_not_called()


def test_execute_chart_query_logs_dashboard_id_without_query_log_context(
    mocker: MockerFixture,
) -> None:
    """The id travels in the serialized query, not the log-comment context."""
    event_logger = mocker.patch(
        "superset.tasks.async_queries.event_logger", new=mocker.MagicMock()
    )
    mocker.patch("superset.tasks.async_queries.get_query_log_context", return_value={})
    query_context = _query_context_returning(mocker, _miss_result())

    _run_execute_chart_query(mocker, query_context, {"dashboard_id": 9})

    assert event_logger.log_with_context.call_args.kwargs["dashboard_id"] == 9


def test_execute_chart_query_falls_back_to_query_log_context_dashboard_id(
    mocker: MockerFixture,
) -> None:
    """A task queued by an older web process has no dashboard_id key."""
    event_logger = mocker.patch(
        "superset.tasks.async_queries.event_logger", new=mocker.MagicMock()
    )
    mocker.patch(
        "superset.tasks.async_queries.get_query_log_context",
        return_value={"dashboard_id": 4},
    )
    query_context = _query_context_returning(mocker, _miss_result())

    _run_execute_chart_query(mocker, query_context)

    assert event_logger.log_with_context.call_args.kwargs["dashboard_id"] == 4


def test_execute_chart_query_does_not_log_when_it_raises(
    mocker: MockerFixture,
) -> None:
    from superset.exceptions import SupersetException

    query_context = mocker.MagicMock()
    query_context.queries = [mocker.MagicMock()]
    query_context.get_df_payload_result.return_value.payload = {
        "status": QueryStatus.FAILED,
        "error": "boom",
    }
    log_event = mocker.patch("superset.tasks.async_queries._log_async_query_event")

    with pytest.raises(SupersetException, match="boom"):
        _run_execute_chart_query(mocker, query_context, is_totals_prerequisite=True)

    log_event.assert_not_called()


@pytest.mark.parametrize("user_id", [42, 43])
def test_semantic_query_worker_installs_requesting_principal(
    app: Flask, mocker: MockerFixture, user_id: int
) -> None:
    """Celery execution scopes provider secrets and result cache keys to its user."""
    from superset.extensions import feature_flag_manager
    from superset.extensions.context import get_context as get_extension_context
    from superset.extensions.storage.secrets import SecretScope, SecretsState
    from superset.semantic_layers.models import SemanticView
    from superset.semantic_layers.registry import (
        contextualize_semantic_layer,
        register_semantic_layer,
        unregister_semantic_layer,
    )
    from superset.tasks.async_queries import execute_chart_query
    from tests.unit_tests.extensions.storage.conftest import create_manifest

    manifest = create_manifest("acme", "semantic")
    provider_id = "extensions.acme.semantic.worker"
    layer_uuid = str(uuid4())
    generation = str(uuid4())
    user = mocker.MagicMock(id=user_id, is_anonymous=False, is_guest_user=False)
    feature_enabled = feature_flag_manager.is_feature_enabled
    mocker.patch.object(
        feature_flag_manager,
        "is_feature_enabled",
        side_effect=lambda flag: (
            True if flag == "CACHE_QUERY_BY_USER" else feature_enabled(flag)
        ),
    )
    mocker.patch(
        "superset.tasks.async_queries.security_manager.get_user_by_id",
        return_value=user,
    )
    mocker.patch("superset.extensions.storage.secrets.db")
    secret_session = mocker.patch("superset.extensions.storage.secrets.Session")
    secret_session.return_value.__enter__.return_value.scalar.side_effect = [
        mocker.MagicMock(type=provider_id, credential_generation=generation),
        mocker.MagicMock(),
    ]
    get_secret = mocker.patch(
        "superset.extensions.storage.secrets.decode_secret",
        return_value="personal-token",
    )
    provider = mocker.MagicMock()

    def provider_operation() -> str:
        assert get_extension_context().user_id == user_id
        assert SecretsState.get("token") == "personal-token"
        return "orders"

    provider.get_semantic_view.return_value.uid.side_effect = provider_operation
    register_semantic_layer(provider_id, mocker.MagicMock(), manifest)
    proxy = contextualize_semantic_layer(provider_id, provider, layer_uuid)
    query_context = _fake_query_context(num_queries=1)
    query_context.datasource = SemanticView(id=1)
    query_context.form_data = {"viz_type": "table"}
    mocker.patch.object(
        SemanticView,
        "implementation",
        new_callable=mock.PropertyMock,
        return_value=proxy.get_semantic_view("orders", {}),
    )
    mocker.patch.object(
        SemanticView,
        "result_cache_discriminator",
        new_callable=mock.PropertyMock,
        return_value=None,
    )
    mocker.patch.object(
        SemanticView,
        "metadata_generation",
        new_callable=mock.PropertyMock,
        return_value="generation",
    )

    def execute_query(query: object) -> mock.MagicMock:
        assert not has_request_context()
        assert query_context.datasource.implementation.uid() == "orders"
        assert ("semantic-user", str(user_id)) in (
            query_context.datasource.get_extra_cache_keys({})
        )
        return mocker.MagicMock(payload={})

    query_context.get_df_payload_result.side_effect = execute_query
    mocker.patch(
        "superset.tasks.async_queries.load_serialized_query", return_value=query_context
    )
    mocker.patch(
        "superset.tasks.async_queries.get_context", return_value=mocker.MagicMock()
    )
    try:
        with app.app_context():
            g.user = None
            execute_chart_query.func(_serialized_query(), user_id=user_id)
            assert g.user is None
        query_context.get_df_payload_result.assert_called_once()
        get_secret.assert_called_once()
        assert get_secret.call_args.args[1] == SecretScope(
            manifest.id, user_id, layer_uuid, generation
        )
    finally:
        unregister_semantic_layer(provider_id)
