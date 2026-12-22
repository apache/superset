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

import glob
import os
import tempfile
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager, ExitStack
from typing import Any
from unittest import mock

import pytest
from celery.exceptions import SoftTimeLimitExceeded
from flask import current_app

from superset.common.chart_data import ChartDataResultFormat, ChartDataResultType
from superset.dashboards.excel_export import email as real_email
from superset.exceptions import SupersetException
from superset.security.guest_token import GuestToken, GuestTokenResourceType
from superset.utils import json

MODULE = "superset.tasks.export_dashboard_excel"
# Workbook building is shared by queued and direct exports.
WORKBOOK_MODULE = "superset.dashboards.excel_export.workbook"
STORAGE_MODULE = "superset.dashboards.excel_export.storage"

# export_dashboard_excel always receives a real uuid4 job_id in production (the
# API generates it); use valid UUIDs here too since the task parses job_id via
# uuid.UUID() to key the download-link/status store.
JOB_ID = "00000000-0000-0000-0000-000000000001"
JOB_ID_TIMEOUT = "00000000-0000-0000-0000-000000000002"
JOB_ID_IMG_TIMEOUT = "00000000-0000-0000-0000-000000000003"
JOB_ID_FAIL = "00000000-0000-0000-0000-000000000004"


# A minimal valid 1x1 transparent PNG for image-mode tests.
_PNG_1x1 = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06"
    b"\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc\x00\x01\x00\x00\x05\x00"
    b"\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _chart(
    chart_id: int,
    name: str,
    has_context: bool = True,
    viz_type: str = "line",
) -> mock.MagicMock:
    chart = mock.MagicMock()
    chart.id = chart_id
    chart.slice_name = name
    chart.viz_type = viz_type
    chart.query_context = json.dumps({"queries": [{}]}) if has_context else None
    return chart


def _media(path: str) -> list[str]:
    """Embedded media entries of an xlsx (which is a zip archive)."""
    import zipfile

    with zipfile.ZipFile(path) as archive:
        return [n for n in archive.namelist() if n.startswith("xl/media/")]


@pytest.fixture
def mocks() -> Iterator[dict[str, Any]]:
    """Patch every external dependency of the task; keep the real xlsx writer."""
    with ExitStack() as stack:
        # A bucket and storage backend must be configured for the task to reach
        # the upload at all; production only ever queues the task once the API's
        # own is_export_storage_configured() check has passed, so this simulates
        # that already-passed state rather than values tests care about.
        storage_backend = mock.MagicMock()
        stack.enter_context(
            mock.patch.dict(
                current_app.config,
                {
                    "EXPORT_STORAGE": {
                        "bucket": "test-bucket",
                        "backend": storage_backend,
                    }
                },
            )
        )
        # Use explicit MagicMock instances: patch() auto-creates async-flavored
        # mocks for these targets (their real objects expose async members), which
        # would make calls like security_manager.get_user_by_id() return coroutines.
        patched = {
            name: stack.enter_context(
                mock.patch(f"{module}.{name}", new=mock.MagicMock())
            )
            for module, name in (
                (MODULE, "security_manager"),
                (MODULE, "db"),
                (MODULE, "ReleaseDistributedLock"),
                (MODULE, "create_download_link"),
                (MODULE, "get_export_status"),
                (MODULE, "mark_export_failed"),
                (MODULE, "mark_export_running"),
                (WORKBOOK_MODULE, "get_charts_in_layout_order"),
                (WORKBOOK_MODULE, "get_dashboard_filter_context"),
                (WORKBOOK_MODULE, "ChartDataQueryContextSchema"),
                (WORKBOOK_MODULE, "ChartDataCommand"),
                (WORKBOOK_MODULE, "render_chart_image"),
            )
        }
        # Both modules must use the same mocked error keys.
        shared_email = mock.MagicMock()
        for module in (MODULE, WORKBOOK_MODULE):
            stack.enter_context(mock.patch(f"{module}.email", new=shared_email))
        patched["email"] = shared_email
        patched["get_export_status"].return_value = None
        # The sheet groups skipped charts with the real reason keys and notes.
        patched["email"].ERROR_NO_QUERY_CONTEXT = real_email.ERROR_NO_QUERY_CONTEXT
        patched["email"].ERROR_GENERAL = real_email.ERROR_GENERAL
        patched["email"].errored_groups.side_effect = real_email.errored_groups
        user = mock.MagicMock()
        user.email = "user@example.com"
        patched["security_manager"].get_user_by_id.return_value = user
        # Guest tokens are not revoked unless a test opts in.
        patched["security_manager"]._is_guest_token_revoked.return_value = False

        dashboard = mock.MagicMock()
        dashboard.id = 1
        dashboard.dashboard_title = "Sales"
        patched[
            "db"
        ].session.query.return_value.filter_by.return_value.one_or_none.return_value = (  # noqa: E501
            dashboard
        )

        patched["get_dashboard_filter_context"].return_value.extra_form_data = {}
        patched["create_download_link"].return_value = "https://signed/file.xlsx"

        patched["user"] = user
        patched["dashboard"] = dashboard
        patched["storage_backend"] = storage_backend
        yield patched


def _run(
    job_id: str = JOB_ID,
    mode: str = "data",
) -> None:
    from superset.tasks.export_dashboard_excel import export_dashboard_excel

    export_dashboard_excel(
        dashboard_id=1,
        user_id=2,
        active_data_mask={},
        job_id=job_id,
        mode=mode,
    )


def _no_temp_files_left(job_id: str) -> bool:
    pattern = os.path.join(tempfile.gettempdir(), f"dash-export-{job_id}-*")
    return glob.glob(pattern) == []


def _read_sheets(path: str) -> dict[str, list[list[object]]]:
    openpyxl = pytest.importorskip("openpyxl")
    workbook = openpyxl.load_workbook(path, read_only=True)
    sheets = {
        ws.title: [list(r) for r in ws.iter_rows(values_only=True)]
        for ws in workbook.worksheets
    }
    workbook.close()
    return sheets


def test_happy_path_uploads_and_emails(mocks: dict[str, Any]) -> None:
    mocks["get_charts_in_layout_order"].return_value = [
        _chart(10, "First"),
        _chart(20, "Second"),
    ]
    mocks["ChartDataCommand"].return_value.run.side_effect = [
        {"queries": [{"colnames": ["a", "b"], "data": [{"a": 1, "b": 2}]}]},
        {"queries": [{"colnames": ["c"], "data": [{"c": "x"}]}]},
    ]

    # Capture the workbook before the task deletes it.
    uploaded: dict[str, Any] = {}

    def _capture(path: str, bucket: str, key: str) -> None:
        uploaded["sheets"] = _read_sheets(path)

    mocks["storage_backend"].upload_file.side_effect = _capture

    _run()

    mocks["storage_backend"].upload_file.assert_called_once()
    assert list(uploaded["sheets"].keys()) == ["10 - First", "20 - Second"]
    mocks["email"].send_export_email.assert_called_once()
    mocks["email"].build_success_email.assert_called_once()
    # The email labels its timestamps "UTC", so expires_at is handed over as a
    # UTC-aware value even though it is stored naive-local for is_expired().
    from datetime import timezone

    _, kwargs = mocks["email"].build_success_email.call_args
    assert kwargs["expires_at"].tzinfo == timezone.utc
    assert _no_temp_files_left(JOB_ID)


def test_callable_key_prefix_is_resolved_per_export(mocks: dict[str, Any]) -> None:
    # A multi-tenant deployment computes the prefix in task context (e.g. from
    # the tenant in current_app.config), so a callable must be invoked rather
    # than interpolated into the object key as-is.
    mocks["get_charts_in_layout_order"].return_value = [_chart(10, "Good")]
    mocks["ChartDataCommand"].return_value.run.return_value = {
        "queries": [{"colnames": ["a"], "data": [{"a": 1}]}]
    }
    original_storage_config = current_app.config["EXPORT_STORAGE"]
    current_app.config["EXPORT_STORAGE"] = {
        **original_storage_config,
        "key_prefix": lambda: "tenant-a/dashboard-exports/",
    }
    try:
        _run()
    finally:
        current_app.config["EXPORT_STORAGE"] = original_storage_config

    _, _, key = mocks["storage_backend"].upload_file.call_args[0]
    assert key == f"tenant-a/dashboard-exports/1/{JOB_ID}.xlsx"


@pytest.mark.parametrize(
    "storage_config",
    [
        {},  # neither bucket nor backend
        {"backend": mock.MagicMock()},  # bucket missing
        {"bucket": "test-bucket"},  # backend missing
    ],
)
def test_fails_clearly_when_storage_unconfigured(
    mocks: dict[str, Any], storage_config: dict[str, Any]
) -> None:
    # The API already rejects export_xlsx with 501 before enqueueing when
    # EXPORT_STORAGE lacks a bucket or backend, so this path is normally
    # unreachable -- but if the config is cleared after enqueue (or the task
    # is invoked directly), it must fail with a clear message rather than an
    # opaque storage-SDK error.
    mocks["get_charts_in_layout_order"].return_value = [_chart(10, "Good")]
    mocks["ChartDataCommand"].return_value.run.return_value = {
        "queries": [{"colnames": ["a"], "data": [{"a": 1}]}]
    }
    original_storage_config = current_app.config["EXPORT_STORAGE"]
    current_app.config["EXPORT_STORAGE"] = storage_config
    try:
        with pytest.raises(SupersetException, match="not configured"):
            _run()
    finally:
        current_app.config["EXPORT_STORAGE"] = original_storage_config

    mocks["storage_backend"].upload_file.assert_not_called()
    mocks["email"].build_failure_email.assert_called_once()


def test_chart_without_query_context_is_skipped(mocks: dict[str, Any]) -> None:
    mocks["get_charts_in_layout_order"].return_value = [
        _chart(10, "Good"),
        _chart(20, "NoContext", has_context=False),
    ]
    mocks["ChartDataCommand"].return_value.run.return_value = {
        "queries": [{"colnames": ["a"], "data": [{"a": 1}]}]
    }

    _run()

    _, kwargs = mocks["email"].build_success_email.call_args
    assert kwargs["errored"] == {
        mocks["email"].ERROR_NO_QUERY_CONTEXT: ["20 - NoContext"]
    }


@pytest.mark.parametrize(
    "raw_context",
    [
        "",  # blank
        "null",  # parses to None
        "{}",  # object with no queries
        '{"queries": []}',  # object with an empty queries list
        '{"queries": "oops"}',  # queries present but not a list
        '{"queries": {"a": 1}}',  # queries present but not a list
        "not valid json",  # unparseable
    ],
)
def test_chart_with_empty_query_context_is_skipped(
    mocks: dict[str, Any], raw_context: str
) -> None:
    # A present-but-empty/unusable query context is treated the same as a
    # missing one: the chart is listed under "no query context" and the export
    # continues, rather than raising mid-export and landing in the general bucket.
    good = _chart(10, "Good")
    empty = _chart(20, "Empty")
    empty.query_context = raw_context
    mocks["get_charts_in_layout_order"].return_value = [good, empty]
    mocks["ChartDataCommand"].return_value.run.return_value = {
        "queries": [{"colnames": ["a"], "data": [{"a": 1}]}]
    }

    _run()

    _, kwargs = mocks["email"].build_success_email.call_args
    assert kwargs["errored"] == {mocks["email"].ERROR_NO_QUERY_CONTEXT: ["20 - Empty"]}
    # The empty chart is skipped before any query runs; only the good one runs.
    mocks["ChartDataCommand"].return_value.run.assert_called_once()


def test_empty_query_context_rebuilt_from_form_data_for_eligible_viz(
    mocks: dict[str, Any],
) -> None:
    # An eligible viz type (table) with no saved query context is rebuilt from
    # its form data and exported instead of being skipped.
    good = _chart(10, "Good")
    rebuilt = _chart(20, "Rebuilt", viz_type="table")
    rebuilt.query_context = None
    rebuilt.params = json.dumps({"groupby": ["country"], "metrics": ["count"]})
    rebuilt.datasource_id = 5
    rebuilt.datasource_type = "table"
    mocks["get_charts_in_layout_order"].return_value = [good, rebuilt]
    mocks["ChartDataCommand"].return_value.run.return_value = {
        "queries": [{"colnames": ["a"], "data": [{"a": 1}]}]
    }

    _run()

    _, kwargs = mocks["email"].build_success_email.call_args
    assert kwargs["errored"] == {}
    # Both charts ran a query (the saved one and the rebuilt one).
    assert mocks["ChartDataCommand"].return_value.run.call_count == 2


def test_empty_query_context_ineligible_viz_is_skipped(
    mocks: dict[str, Any],
) -> None:
    # A viz type outside the rebuild allowlist (mixed_timeseries — a multi-query
    # chart the generic rebuild can't reproduce) is skipped, not exported wrong.
    good = _chart(10, "Good")
    ineligible = _chart(20, "Ineligible", viz_type="mixed_timeseries")
    ineligible.query_context = None
    ineligible.params = json.dumps({"groupby": ["x"], "metrics": ["count"]})
    ineligible.datasource_id = 5
    mocks["get_charts_in_layout_order"].return_value = [good, ineligible]
    mocks["ChartDataCommand"].return_value.run.return_value = {
        "queries": [{"colnames": ["a"], "data": [{"a": 1}]}]
    }

    _run()

    _, kwargs = mocks["email"].build_success_email.call_args
    assert kwargs["errored"] == {
        mocks["email"].ERROR_NO_QUERY_CONTEXT: ["20 - Ineligible"]
    }
    mocks["ChartDataCommand"].return_value.run.assert_called_once()


def _rebuildable_chart(
    viz_type: str = "table",
    form_data: dict[str, Any] | None = None,
) -> mock.MagicMock:
    """A chart with no saved query context whose form data can be rebuilt."""
    fd = form_data or {"groupby": ["country"], "metrics": ["count"]}
    chart = _chart(20, "Rebuilt", has_context=False, viz_type=viz_type)
    chart.params = json.dumps(fd)
    chart.datasource_id = 5
    chart.datasource_type = "table"
    # Mirror Slice.form_data, which injects viz_type + the "id__type" datasource.
    chart.form_data = {
        **fd,
        "slice_id": 20,
        "viz_type": viz_type,
        "datasource": "5__table",
    }
    return chart


@contextmanager
def _builder_hook(builder: Any) -> Iterator[None]:
    """Patch current_app so EXCEL_EXPORT_QUERY_CONTEXT_BUILDER resolves to builder."""
    fake_app = mock.MagicMock()
    fake_app.config.get.side_effect = lambda key, default=None: (
        builder if key == "EXCEL_EXPORT_QUERY_CONTEXT_BUILDER" else default
    )
    # Real values for the keys the task subscripts directly, so a full export can
    # run under the hook (a MagicMock ttl would blow up building the link expiry).
    fake_app.config.__getitem__.side_effect = {
        "EXPORT_STORAGE": {
            "bucket": "bucket",
            "key_prefix": "dashboard-exports/",
            "backend": mock.MagicMock(),
        },
        "EXCEL_EXPORT_LINK_TTL_SECONDS": 3600,
    }.__getitem__
    # The task, workbook, and storage check all read configuration.
    with ExitStack() as stack:
        for module in (MODULE, WORKBOOK_MODULE, STORAGE_MODULE):
            stack.enter_context(mock.patch(f"{module}.current_app", fake_app))
        yield


def test_builder_hook_context_is_used_for_any_viz_type() -> None:
    # A configured builder can supply a context for a viz type outside the
    # built-in allowlist (pivot_table_v2), and is called with the chart's form data.
    from superset.dashboards.excel_export import workbook as module

    ctx = {
        "datasource": {"id": 5, "type": "table"},
        "queries": [{"metrics": ["count"]}],
    }
    builder = mock.MagicMock(return_value=ctx)
    chart = _rebuildable_chart(viz_type="pivot_table_v2")

    with _builder_hook(builder):
        result = module.resolve_query_context(chart)

    assert result == ctx
    builder.assert_called_once_with(chart.form_data)


def test_builder_hook_none_falls_through_to_builtin_rebuild() -> None:
    # When the builder returns None (can't build faithfully) the export falls
    # through to the built-in rebuild, so an allowlisted table is unaffected.
    from superset.dashboards.excel_export import workbook as module

    builder = mock.MagicMock(return_value=None)
    chart = _rebuildable_chart(viz_type="table")

    with _builder_hook(builder):
        result = module.resolve_query_context(chart)

    builder.assert_called_once_with(chart.form_data)
    assert result is not None
    assert result["queries"][0]["metrics"] == ["count"]


@pytest.mark.parametrize(
    "built",
    [
        {},
        {"queries": []},
        "not-a-dict",
        42,
        # ``queries`` present but not a list: truthy, yet unusable downstream.
        {"queries": "oops"},
        {"queries": {"a": 1}},
    ],
)
def test_builder_hook_malformed_result_falls_through(built: Any) -> None:
    # A stub / empty / malformed builder result is treated as "not built" and
    # falls through to the built-in rebuild rather than shipping an empty context.
    from superset.dashboards.excel_export import workbook as module

    builder = mock.MagicMock(return_value=built)
    chart = _rebuildable_chart(viz_type="table")

    with _builder_hook(builder):
        result = module.resolve_query_context(chart)

    builder.assert_called_once_with(chart.form_data)
    assert result is not None
    assert result["queries"][0]["metrics"] == ["count"]


def test_builder_hook_exception_falls_through() -> None:
    # A raising builder (e.g. sidecar down) must not fail the chart; the export
    # falls through to the built-in rebuild and no exception escapes.
    from superset.dashboards.excel_export import workbook as module

    builder = mock.MagicMock(side_effect=RuntimeError("sidecar down"))
    chart = _rebuildable_chart(viz_type="table")

    with _builder_hook(builder):
        result = module.resolve_query_context(chart)

    builder.assert_called_once_with(chart.form_data)
    assert result is not None
    assert result["queries"][0]["metrics"] == ["count"]


def test_builder_hook_soft_time_limit_propagates() -> None:
    # A soft timeout raised while the builder is in flight is a task-level signal,
    # not a builder failure: it must escape resolve_query_context so the export
    # aborts cleanly, rather than being swallowed by the broad fall-through guard.
    from superset.dashboards.excel_export import workbook as module

    builder = mock.MagicMock(side_effect=SoftTimeLimitExceeded())
    chart = _rebuildable_chart(viz_type="table")

    with _builder_hook(builder), pytest.raises(SoftTimeLimitExceeded):
        module.resolve_query_context(chart)

    builder.assert_called_once_with(chart.form_data)


def test_no_builder_hook_leaves_builtin_behavior_unchanged() -> None:
    # With no builder configured, an allowlisted chart is rebuilt and an
    # ineligible one is skipped — identical to the pre-hook behavior.
    from superset.dashboards.excel_export import workbook as module

    with _builder_hook(None):
        table = module.resolve_query_context(_rebuildable_chart(viz_type="table"))
        ineligible = module.resolve_query_context(
            _rebuildable_chart(viz_type="mixed_timeseries")
        )

    assert table is not None
    assert table["queries"][0]["metrics"] == ["count"]
    assert ineligible is None


def test_saved_context_short_circuits_builder_hook() -> None:
    # A saved query context wins over the builder hook, which is never called.
    from superset.dashboards.excel_export import workbook as module

    builder = mock.MagicMock(return_value={"queries": [{"from": "hook"}]})
    chart = _rebuildable_chart(viz_type="table")
    chart.query_context = json.dumps({"queries": [{"from": "saved"}]})

    with _builder_hook(builder):
        result = module.resolve_query_context(chart)

    assert result == {"queries": [{"from": "saved"}]}
    builder.assert_not_called()


def test_builder_hook_result_is_not_mutated_across_charts(
    mocks: dict[str, Any],
) -> None:
    # Dashboard filters are applied by mutating queries[*] in place. A builder
    # that memoizes or caches its return value would otherwise accumulate isExtra
    # filters chart after chart (and export after export), progressively
    # over-filtering, so the hook's payload must be copied before use.
    shared_context: dict[str, Any] = {
        "datasource": {"id": 5, "type": "table"},
        "queries": [{"metrics": ["count"], "filters": []}],
    }
    builder = mock.MagicMock(return_value=shared_context)

    first = _rebuildable_chart(viz_type="pivot_table_v2")
    first.id = 10
    second = _rebuildable_chart(viz_type="pivot_table_v2")
    second.id = 20
    mocks["get_charts_in_layout_order"].return_value = [first, second]

    def _fresh_filter_context(**kwargs: Any) -> mock.MagicMock:
        # Resolved per chart in production, and consumed destructively by
        # apply_dashboard_filter_context, so it must not be shared here.
        context = mock.MagicMock()
        context.extra_form_data = {
            "filters": [{"col": "country", "op": "IN", "val": ["US"]}]
        }
        return context

    mocks["get_dashboard_filter_context"].side_effect = _fresh_filter_context
    mocks["ChartDataCommand"].return_value.run.return_value = {
        "queries": [{"colnames": ["a"], "data": [{"a": 1}]}]
    }

    with _builder_hook(builder):
        _run()

    loads = mocks["ChartDataQueryContextSchema"].return_value.load.call_args_list
    assert len(loads) == 2
    for call in loads:
        assert call.args[0]["queries"][0]["filters"] == [
            {"col": "country", "op": "IN", "val": ["US"], "isExtra": True}
        ]
    # The builder's own object is untouched, so a cached return stays reusable.
    assert shared_context["queries"][0]["filters"] == []


@pytest.mark.parametrize(
    ("params", "datasource_id"),
    [
        ("not valid json", 5),  # params don't parse → cannot rebuild
        ("null", 5),  # params parse to a non-object → cannot rebuild
        ('{"groupby": ["x"]}', None),  # no datasource to point the query at
    ],
)
def test_eligible_viz_skipped_when_form_data_unusable(
    mocks: dict[str, Any], params: str, datasource_id: int | None
) -> None:
    # Even for an allowlisted viz type, a rebuild is only attempted when the form
    # data is a usable object and a datasource is known; otherwise the chart is
    # skipped rather than raising.
    good = _chart(10, "Good")
    bad = _chart(20, "Bad", viz_type="table")
    bad.query_context = None
    bad.params = params
    bad.datasource_id = datasource_id
    bad.datasource_type = "table"
    mocks["get_charts_in_layout_order"].return_value = [good, bad]
    mocks["ChartDataCommand"].return_value.run.return_value = {
        "queries": [{"colnames": ["a"], "data": [{"a": 1}]}]
    }

    _run()

    _, kwargs = mocks["email"].build_success_email.call_args
    assert kwargs["errored"] == {mocks["email"].ERROR_NO_QUERY_CONTEXT: ["20 - Bad"]}
    # Only the good chart ran a query; the unusable one never reached execution.
    mocks["ChartDataCommand"].return_value.run.assert_called_once()


@pytest.mark.parametrize(
    "form_data",
    [
        {"groupby": ["c"], "metrics": ["m"], "time_compare": ["1 year ago"]},
        {"groupby": ["c"], "metrics": ["m"], "rolling_type": "mean"},
        {"groupby": ["c"], "metrics": ["m"], "resample_rule": "1D"},
        {"groupby": ["c"], "metrics": ["m"], "percent_metrics": ["pct"]},
        {"groupby": ["c"], "metrics": ["m"], "show_totals": True},
        {"columns": ["a", "b"], "aggregation": "raw"},
    ],
)
def test_eligible_viz_skipped_when_form_data_needs_post_processing(
    mocks: dict[str, Any], form_data: dict[str, Any]
) -> None:
    # An allowlisted viz type whose form data relies on post-processing or extra
    # queries the single-query rebuild can't reproduce (time comparison, rolling,
    # resample, raw aggregation, a totals row) is skipped rather than exported
    # with data that differs from the chart.
    good = _chart(10, "Good")
    fancy = _chart(20, "Fancy", viz_type="table")
    fancy.query_context = None
    fancy.params = json.dumps(form_data)
    fancy.datasource_id = 5
    fancy.datasource_type = "table"
    mocks["get_charts_in_layout_order"].return_value = [good, fancy]
    mocks["ChartDataCommand"].return_value.run.return_value = {
        "queries": [{"colnames": ["a"], "data": [{"a": 1}]}]
    }

    _run()

    _, kwargs = mocks["email"].build_success_email.call_args
    assert kwargs["errored"] == {mocks["email"].ERROR_NO_QUERY_CONTEXT: ["20 - Fancy"]}
    mocks["ChartDataCommand"].return_value.run.assert_called_once()


def test_rebuilt_query_context_payload_carries_query_shape(
    mocks: dict[str, Any],
) -> None:
    # Assert the actual payload handed to ChartDataQueryContextSchema().load for a
    # rebuilt chart: columns, filters, ordering and granularity must survive so the
    # exported data matches the chart (not just that a query ran).
    chart = _chart(10, "Rebuilt", viz_type="table")
    chart.query_context = None
    chart.datasource_id = 5
    chart.datasource_type = "table"
    chart.params = json.dumps(
        {
            "groupby": ["country"],
            "metrics": ["count"],
            "granularity_sqla": "ds",
            "time_range": "Last quarter",
            "row_limit": 25,
            "adhoc_filters": [
                {
                    "expressionType": "SIMPLE",
                    "subject": "year",
                    "operator": ">",
                    "comparator": 2000,
                }
            ],
        }
    )
    mocks["get_charts_in_layout_order"].return_value = [chart]
    mocks["ChartDataCommand"].return_value.run.return_value = {
        "queries": [{"colnames": ["a"], "data": [{"a": 1}]}]
    }

    _run()

    load_args = mocks["ChartDataQueryContextSchema"].return_value.load.call_args
    payload = load_args.args[0]
    query = payload["queries"][0]
    assert query["columns"] == ["country"]
    assert query["metrics"] == ["count"]
    assert query["filters"] == [{"col": "year", "op": ">", "val": 2000}]
    assert query["orderby"] == [["count", False]]
    assert query["granularity"] == "ds"
    assert query["time_range"] == "Last quarter"
    assert query["row_limit"] == 25


def test_raw_mode_table_ignores_stale_show_totals() -> None:
    # show_totals only produces a second query in aggregate mode (the frontend
    # gates the totals query on queryMode === Aggregate), and the control isn't
    # reset when hidden. A raw-mode table carrying a stale value must still
    # rebuild rather than be needlessly skipped.
    from superset.dashboards.excel_export import workbook as module

    chart = _rebuildable_chart(
        viz_type="table",
        form_data={"query_mode": "raw", "all_columns": ["a"], "show_totals": True},
    )

    with _builder_hook(None):
        result = module.resolve_query_context(chart)

    assert result is not None
    assert result["queries"][0]["columns"] == ["a"]


def test_rebuild_viz_types_is_the_conservative_default() -> None:
    # The rebuild allow-list is a fixed fallback (no config override): only viz
    # types whose data maps faithfully to a single plain query.
    from superset.dashboards.excel_export import workbook as module

    assert module.REBUILD_VIZ_TYPES == {
        "table",
        "big_number_total",
        "big_number",
        "pie",
    }


def test_chart_query_error_grouped_as_general_export_continues(
    mocks: dict[str, Any],
) -> None:
    mocks["get_charts_in_layout_order"].return_value = [
        _chart(10, "Boom"),
        _chart(20, "Ok"),
    ]
    mocks["ChartDataCommand"].return_value.run.side_effect = [
        RuntimeError("query failed"),
        {"queries": [{"colnames": ["a"], "data": [{"a": 1}]}]},
    ]

    _run()

    mocks["storage_backend"].upload_file.assert_called_once()
    _, kwargs = mocks["email"].build_success_email.call_args
    assert kwargs["errored"] == {mocks["email"].ERROR_GENERAL: ["10 - Boom"]}


def test_chart_timeout_aborts_export_and_sends_failure_email(
    mocks: dict[str, Any],
) -> None:
    # A soft timeout raised while a chart runs must abort the whole export
    # (propagate to the outer handler) rather than being recorded per-chart and
    # letting the task run on until the hard limit kills the worker — which would
    # skip cleanup, leak temp files, and never send a failure email.
    mocks["get_charts_in_layout_order"].return_value = [
        _chart(10, "Ok"),
        _chart(20, "Slow"),
    ]
    mocks["ChartDataCommand"].return_value.run.side_effect = [
        {"queries": [{"colnames": ["a"], "data": [{"a": 1}]}]},
        SoftTimeLimitExceeded(),
    ]

    with pytest.raises(SoftTimeLimitExceeded):
        _run(JOB_ID_TIMEOUT)

    mocks["storage_backend"].upload_file.assert_not_called()
    mocks["email"].build_success_email.assert_not_called()
    mocks["email"].build_failure_email.assert_called_once()
    assert _no_temp_files_left(JOB_ID_TIMEOUT)


def test_image_render_timeout_aborts_export(mocks: dict[str, Any]) -> None:
    # In image mode a soft timeout during a chart render must also propagate and
    # abort the export rather than being swallowed as a per-chart render failure.
    mocks["get_charts_in_layout_order"].return_value = [
        _chart(10, "Line", viz_type="line"),
    ]
    mocks["render_chart_image"].side_effect = SoftTimeLimitExceeded()

    with pytest.raises(SoftTimeLimitExceeded):
        _run(JOB_ID_IMG_TIMEOUT, mode="images")

    mocks["email"].build_success_email.assert_not_called()
    mocks["email"].build_failure_email.assert_called_once()
    assert _no_temp_files_left(JOB_ID_IMG_TIMEOUT)


def test_all_charts_skipped_writes_summary(mocks: dict[str, Any]) -> None:
    mocks["get_charts_in_layout_order"].return_value = [
        _chart(10, "NoContext", has_context=False),
    ]
    uploaded: dict[str, Any] = {}

    def _capture(path: str, bucket: str, key: str) -> None:
        uploaded["sheets"] = _read_sheets(path)

    mocks["storage_backend"].upload_file.side_effect = _capture

    _run()

    assert "Export Summary" in uploaded["sheets"]
    mocks["email"].build_success_email.assert_called_once()


def test_upload_failure_sends_failure_email_and_cleans_up(
    mocks: dict[str, Any],
) -> None:
    mocks["get_charts_in_layout_order"].return_value = [_chart(10, "Good")]
    mocks["ChartDataCommand"].return_value.run.return_value = {
        "queries": [{"colnames": ["a"], "data": [{"a": 1}]}]
    }
    mocks["storage_backend"].upload_file.side_effect = RuntimeError("storage down")

    with pytest.raises(RuntimeError):
        _run(JOB_ID_FAIL)

    mocks["email"].build_failure_email.assert_called_once()
    mocks["email"].send_export_email.assert_called_once()
    assert _no_temp_files_left(JOB_ID_FAIL)


def test_soft_time_limit_sends_failure_email(mocks: dict[str, Any]) -> None:
    mocks["get_charts_in_layout_order"].side_effect = SoftTimeLimitExceeded()

    with pytest.raises(SoftTimeLimitExceeded):
        _run(JOB_ID_TIMEOUT)

    mocks["email"].build_failure_email.assert_called_once()
    assert _no_temp_files_left(JOB_ID_TIMEOUT)


# --- image mode ---


def test_images_mode_embeds_non_table_and_keeps_tables_tabular(
    mocks: dict[str, Any],
) -> None:
    mocks["get_charts_in_layout_order"].return_value = [
        _chart(10, "Line", viz_type="line"),
        _chart(20, "Tbl", viz_type="table"),
    ]
    mocks["render_chart_image"].return_value = _PNG_1x1
    mocks["ChartDataCommand"].return_value.run.return_value = {
        "queries": [{"colnames": ["a"], "data": [{"a": 1}]}]
    }

    uploaded: dict[str, Any] = {}

    def _capture(path: str, bucket: str, key: str) -> None:
        uploaded["sheets"] = _read_sheets(path)
        uploaded["media"] = _media(path)

    mocks["storage_backend"].upload_file.side_effect = _capture

    _run(mode="images")

    # The non-table chart is rendered as an image (with the requesting user)...
    mocks["render_chart_image"].assert_called_once()
    render_args = mocks["render_chart_image"].call_args[0]
    assert render_args[0].id == 10
    assert render_args[3] is mocks["user"]
    # ...and the table chart still goes through the data path.
    mocks["ChartDataCommand"].return_value.run.assert_called_once()

    assert set(uploaded["sheets"].keys()) == {"10 - Line", "20 - Tbl"}
    # Exactly one embedded image (the non-table chart).
    assert len(uploaded["media"]) == 1


def test_images_mode_renders_chart_without_query_context(
    mocks: dict[str, Any],
) -> None:
    # An image chart with no saved query context can still render.
    mocks["get_charts_in_layout_order"].return_value = [
        _chart(10, "Line", viz_type="line", has_context=False),
    ]
    mocks["render_chart_image"].return_value = _PNG_1x1

    uploaded: dict[str, Any] = {}

    def _capture(path: str, bucket: str, key: str) -> None:
        uploaded["media"] = _media(path)

    mocks["storage_backend"].upload_file.side_effect = _capture

    _run(mode="images")

    mocks["render_chart_image"].assert_called_once()
    assert len(uploaded["media"]) == 1


def test_images_mode_none_render_is_skipped(mocks: dict[str, Any]) -> None:
    mocks["get_charts_in_layout_order"].return_value = [
        _chart(10, "Line", viz_type="line"),
    ]
    mocks["render_chart_image"].return_value = None

    uploaded: dict[str, Any] = {}

    def _capture(path: str, bucket: str, key: str) -> None:
        uploaded["sheets"] = _read_sheets(path)

    mocks["storage_backend"].upload_file.side_effect = _capture

    _run(mode="images")

    # A chart that cannot render is grouped under the general-error reason.
    _, kwargs = mocks["email"].build_success_email.call_args
    assert kwargs["errored"] == {mocks["email"].ERROR_GENERAL: ["10 - Line"]}
    # Nothing rendered → the summary sheet stands in for an empty workbook.
    assert "Export Summary" in uploaded["sheets"]


def test_query_context_is_stamped_with_the_dashboard_id(
    mocks: dict[str, Any],
) -> None:
    """Guest datasource authorization links a chart to its dashboard through
    form_data.dashboardId (raise_for_access); the browser stamps it on every
    interactive request and the task must do the same when replaying a saved
    context, or every chart in a guest export fails the access check."""
    mocks["get_charts_in_layout_order"].return_value = [_chart(10, "Good")]
    mocks["ChartDataCommand"].return_value.run.return_value = {
        "queries": [{"colnames": ["a"], "data": [{"a": 1}]}]
    }

    _run()

    (payload,), _ = mocks["ChartDataQueryContextSchema"].return_value.load.call_args
    assert payload["form_data"]["dashboardId"] == 1


def test_query_context_is_stamped_with_the_current_slice_id(
    mocks: dict[str, Any],
) -> None:
    """A chart copied with "Save as" can keep the source chart's id in its saved
    context. Interactive requests resolve form data through Slice.form_data,
    which restamps slice_id, but the task replays the stored context verbatim,
    and the guest payload check compares slice_id against the chart being run,
    so a copy would be skipped even though it renders."""
    copy = _chart(10, "Copy")
    copy.query_context = json.dumps({"queries": [{}], "form_data": {"slice_id": 7}})
    mocks["get_charts_in_layout_order"].return_value = [copy]
    mocks["ChartDataCommand"].return_value.run.return_value = {
        "queries": [{"colnames": ["a"], "data": [{"a": 1}]}]
    }

    _run()

    (payload,), _ = mocks["ChartDataQueryContextSchema"].return_value.load.call_args
    assert payload["form_data"]["slice_id"] == 10


def test_lock_released_with_acquisition_token(mocks: dict[str, Any]) -> None:
    """The release must carry the acquisition token so a TTL-expired,
    reacquired lock owned by another export is left untouched (compare-and-
    delete), not blindly deleted."""
    mocks["get_charts_in_layout_order"].return_value = [_chart(10, "Good")]
    mocks["ChartDataCommand"].return_value.run.return_value = {
        "queries": [{"colnames": ["a"], "data": [{"a": 1}]}]
    }

    from superset.tasks.export_dashboard_excel import export_dashboard_excel

    export_dashboard_excel(
        dashboard_id=1,
        user_id=2,
        active_data_mask={},
        job_id=JOB_ID,
        lock_token="tok-123",  # noqa: S106
    )

    _, kwargs = mocks["ReleaseDistributedLock"].call_args
    assert kwargs["token"] == "tok-123"  # noqa: S105


def test_inflight_lock_released_on_success(mocks: dict[str, Any]) -> None:
    mocks["get_charts_in_layout_order"].return_value = [_chart(10, "Good")]
    mocks["ChartDataCommand"].return_value.run.return_value = {
        "queries": [{"colnames": ["a"], "data": [{"a": 1}]}]
    }

    _run()

    # The distributed lock is released for this user+dashboard when the task
    # settles (namespace + params match what the API acquired).
    mocks["ReleaseDistributedLock"].assert_called_once_with(
        "excel_export", {"user_id": 2, "dashboard_id": 1}, token=None
    )
    mocks["ReleaseDistributedLock"].return_value.run.assert_called_once_with()


def test_guest_export_reconstructs_guest_user_and_releases_its_lock_slot(
    mocks: dict[str, Any],
) -> None:
    """A guest export (user_id=None) rebuilds the user from the token payload —
    so the token's RLS rules apply in the worker — and releases the same
    token-derived lock slot the API acquired."""
    from superset.tasks.export_dashboard_excel import (
        export_dashboard_excel,
        guest_lock_slot,
    )

    # Like a real GuestUser: no ``email`` (and no ``id``) attribute at all.
    guest = mock.MagicMock(spec=["username"])
    mocks["security_manager"].get_guest_user_from_token.return_value = guest
    mocks["get_charts_in_layout_order"].return_value = [_chart(10, "Good")]
    mocks["ChartDataCommand"].return_value.run.return_value = {
        "queries": [{"colnames": ["a"], "data": [{"a": 1}]}]
    }
    token: GuestToken = {
        "iat": 0.0,
        "exp": time.time() + 3600,
        "user": {},
        "resources": [],
        "rls_rules": [],
    }

    export_dashboard_excel(
        dashboard_id=1,
        user_id=None,
        active_data_mask={},
        job_id=JOB_ID,
        guest_token=token,
    )

    mocks["security_manager"].get_guest_user_from_token.assert_called_once_with(token)
    mocks["security_manager"].get_user_by_id.assert_not_called()
    # Guests have no email address, so no notification is attempted.
    mocks["email"].send_export_email.assert_not_called()
    # The file still lands in storage for the status-poll download path.
    mocks["storage_backend"].upload_file.assert_called_once()
    mocks["ReleaseDistributedLock"].assert_called_once_with(
        "excel_export",
        {"user_id": guest_lock_slot(token), "dashboard_id": 1},
        token=None,
    )
    assert guest_lock_slot(token) != 0


def test_expired_guest_token_aborts_before_running_queries(
    mocks: dict[str, Any],
) -> None:
    """A guest export whose token expired while queued must not run chart
    queries under stale claims: it aborts, records a failure, and releases the
    lock."""
    from superset.tasks.export_dashboard_excel import export_dashboard_excel

    token: GuestToken = {
        "iat": 0.0,
        "exp": time.time() - 1,  # already expired
        "user": {},
        "resources": [],
        "rls_rules": [],
    }

    with pytest.raises(SupersetException, match="expired"):
        export_dashboard_excel(
            dashboard_id=1,
            user_id=None,
            active_data_mask={},
            job_id=JOB_ID_FAIL,
            guest_token=token,
        )

    mocks["security_manager"].get_guest_user_from_token.assert_not_called()
    mocks["ChartDataCommand"].return_value.run.assert_not_called()
    mocks["mark_export_failed"].assert_called_once()
    mocks["ReleaseDistributedLock"].return_value.run.assert_called_once_with()


def test_revoked_guest_token_aborts_before_running_queries(
    mocks: dict[str, Any],
) -> None:
    """A guest token revoked while the export was queued must not run chart
    queries: the worker re-applies the request-path revocation check and, when it
    trips, aborts, records a failure, and releases the lock. Both revocation
    mechanisms (global version bump and per-embedded-dashboard cutoff) are
    exercised against the real helper in
    ``tests/unit_tests/security``; here we assert the worker delegates to it."""
    from superset.tasks.export_dashboard_excel import export_dashboard_excel

    # Unexpired but revoked, so the abort is attributable to the revocation check.
    mocks["security_manager"]._is_guest_token_revoked.return_value = True
    token: GuestToken = {
        "iat": 0.0,
        "exp": time.time() + 3600,
        "user": {},
        "resources": [],
        "rls_rules": [],
    }

    with pytest.raises(SupersetException, match="revoked"):
        export_dashboard_excel(
            dashboard_id=1,
            user_id=None,
            active_data_mask={},
            job_id=JOB_ID_FAIL,
            guest_token=token,
        )

    mocks["security_manager"]._is_guest_token_revoked.assert_called_once_with(token)
    mocks["security_manager"].get_guest_user_from_token.assert_not_called()
    mocks["ChartDataCommand"].return_value.run.assert_not_called()
    mocks["mark_export_failed"].assert_called_once()
    mocks["ReleaseDistributedLock"].return_value.run.assert_called_once_with()


def test_anonymous_export_runs_under_the_anonymous_principal(
    mocks: dict[str, Any],
) -> None:
    """No user id and no guest token means a Public/anonymous requester; the
    task loads the anonymous user so the Public role applies to each chart's
    access check instead of running with no principal at all."""
    from superset.tasks.export_dashboard_excel import export_dashboard_excel

    anonymous = mock.MagicMock(spec=["username"])
    mocks["security_manager"].get_anonymous_user.return_value = anonymous
    mocks["get_charts_in_layout_order"].return_value = [_chart(10, "Good")]
    mocks["ChartDataCommand"].return_value.run.return_value = {
        "queries": [{"colnames": ["a"], "data": [{"a": 1}]}]
    }

    export_dashboard_excel(
        dashboard_id=1,
        user_id=None,
        active_data_mask={},
        job_id=JOB_ID,
    )

    mocks["security_manager"].get_anonymous_user.assert_called_once_with()
    mocks["security_manager"].get_user_by_id.assert_not_called()
    mocks["security_manager"].get_guest_user_from_token.assert_not_called()
    mocks["email"].send_export_email.assert_not_called()
    mocks["storage_backend"].upload_file.assert_called_once()


def test_running_status_recorded_when_execution_starts(
    mocks: dict[str, Any],
) -> None:
    mocks["get_charts_in_layout_order"].return_value = [_chart(10, "Good")]
    mocks["ChartDataCommand"].return_value.run.return_value = {
        "queries": [{"colnames": ["a"], "data": [{"a": 1}]}]
    }

    _run()

    (job_id_arg, _), _ = mocks["mark_export_running"].call_args
    assert job_id_arg == uuid.UUID(JOB_ID)


def test_running_status_write_failure_does_not_fail_the_export(
    mocks: dict[str, Any],
) -> None:
    mocks["mark_export_running"].side_effect = RuntimeError("kv down")
    mocks["get_charts_in_layout_order"].return_value = [_chart(10, "Good")]
    mocks["ChartDataCommand"].return_value.run.return_value = {
        "queries": [{"colnames": ["a"], "data": [{"a": 1}]}]
    }

    _run()

    mocks["storage_backend"].upload_file.assert_called_once()
    mocks["create_download_link"].assert_called_once()


def test_download_link_records_the_upload_backend(mocks: dict[str, Any]) -> None:
    """The link stores which backend uploaded the file, so the download
    redirect never signs with a different backend after a storage migration."""
    mocks["get_charts_in_layout_order"].return_value = [_chart(10, "Good")]
    mocks["ChartDataCommand"].return_value.run.return_value = {
        "queries": [{"colnames": ["a"], "data": [{"a": 1}]}]
    }

    _run()

    _, kwargs = mocks["create_download_link"].call_args
    backend_cls = type(mocks["storage_backend"])
    assert kwargs["backend"] == (f"{backend_cls.__module__}.{backend_cls.__qualname__}")


def test_guest_lock_slot_is_stable_and_identity_scoped() -> None:
    from superset.tasks.export_dashboard_excel import guest_lock_slot

    token_a = GuestToken(
        iat=0.0,
        exp=0.0,
        user={"username": "alice"},
        resources=[{"type": GuestTokenResourceType.DASHBOARD, "id": "d1"}],
        rls_rules=[],
    )
    token_b = GuestToken(
        iat=0.0,
        exp=0.0,
        user={"username": "bob"},
        resources=[{"type": GuestTokenResourceType.DASHBOARD, "id": "d1"}],
        rls_rules=[],
    )
    token_a_copy = GuestToken(
        iat=0.0,
        exp=0.0,
        user={"username": "alice"},
        resources=[{"type": GuestTokenResourceType.DASHBOARD, "id": "d1"}],
        rls_rules=[],
    )
    # Same username and resources, different RLS -- embedded guests sharing a
    # dashboard are distinguished by their RLS rules when the username is shared
    # or absent, so they must not collide on one lock slot.
    token_a_rls = GuestToken(
        iat=0.0,
        exp=0.0,
        user={"username": "alice"},
        resources=[{"type": GuestTokenResourceType.DASHBOARD, "id": "d1"}],
        rls_rules=[{"dataset": None, "clause": "team_id = 1"}],
    )

    # Same username, resources, and RLS, but different dataset allowlists --
    # guests whose only difference is which datasets they may access must also
    # get distinct slots.
    token_a_datasets = GuestToken(
        iat=0.0,
        exp=0.0,
        user={"username": "alice"},
        resources=[{"type": GuestTokenResourceType.DASHBOARD, "id": "d1"}],
        rls_rules=[],
        datasets=[7, 8],
    )

    assert guest_lock_slot(token_a) == guest_lock_slot(token_a_copy)
    assert guest_lock_slot(token_a) != guest_lock_slot(token_b)
    assert guest_lock_slot(token_a) != guest_lock_slot(token_a_rls)
    assert guest_lock_slot(token_a) != guest_lock_slot(token_a_datasets)
    assert guest_lock_slot(None) == 0


def test_guest_download_link_ttl_is_clamped(mocks: dict[str, Any]) -> None:
    """Guests retrieve the file via the polling window; their link must not
    outlive the short credential that authorized it by a day."""
    from datetime import datetime, timedelta

    from superset.tasks.export_dashboard_excel import (
        export_dashboard_excel,
        GUEST_LINK_TTL_SECONDS,
    )

    guest = mock.MagicMock(spec=["username"])
    mocks["security_manager"].get_guest_user_from_token.return_value = guest
    mocks["get_charts_in_layout_order"].return_value = [_chart(10, "Good")]
    mocks["ChartDataCommand"].return_value.run.return_value = {
        "queries": [{"colnames": ["a"], "data": [{"a": 1}]}]
    }

    export_dashboard_excel(
        dashboard_id=1,
        user_id=None,
        active_data_mask={},
        job_id=JOB_ID,
        guest_token={"user": {}, "resources": [], "rls_rules": []},
    )

    (_, _, _, expires_at), kwargs = mocks["create_download_link"].call_args
    assert expires_at.tzinfo is None
    limit = datetime.now() + timedelta(seconds=GUEST_LINK_TTL_SECONDS + 60)
    assert expires_at <= limit


def test_anonymous_download_link_ttl_is_clamped(mocks: dict[str, Any]) -> None:
    """A Public-role requester carries no guest token but has no email either;
    the same polling-window reasoning applies, so the same clamp does."""
    from datetime import datetime, timedelta

    from superset.tasks.export_dashboard_excel import (
        export_dashboard_excel,
        GUEST_LINK_TTL_SECONDS,
    )

    mocks["get_charts_in_layout_order"].return_value = [_chart(10, "Good")]
    mocks["ChartDataCommand"].return_value.run.return_value = {
        "queries": [{"colnames": ["a"], "data": [{"a": 1}]}]
    }

    export_dashboard_excel(
        dashboard_id=1, user_id=None, active_data_mask={}, job_id=JOB_ID
    )

    (_, _, _, expires_at), _ = mocks["create_download_link"].call_args
    limit = datetime.now() + timedelta(seconds=GUEST_LINK_TTL_SECONDS + 60)
    assert expires_at <= limit


def test_failure_after_a_ready_record_keeps_the_link(
    mocks: dict[str, Any],
) -> None:
    """A soft time limit landing once the ready record is committed must not
    replace it (and its bucket/key) with a failure the poller then trusts."""
    from superset.dashboards.excel_export.download_link import STATUS_READY
    from superset.tasks.export_dashboard_excel import export_dashboard_excel

    mocks["get_charts_in_layout_order"].return_value = [_chart(10, "Good")]
    mocks["ChartDataCommand"].return_value.run.return_value = {
        "queries": [{"colnames": ["a"], "data": [{"a": 1}]}]
    }

    def _committed_then_interrupted(*_args: Any, **_kwargs: Any) -> None:
        mocks["get_export_status"].return_value = {"status": STATUS_READY}
        raise SoftTimeLimitExceeded()

    mocks["create_download_link"].side_effect = _committed_then_interrupted

    with pytest.raises(SoftTimeLimitExceeded):
        export_dashboard_excel(
            dashboard_id=1, user_id=1, active_data_mask={}, job_id=JOB_ID
        )

    mocks["mark_export_failed"].assert_not_called()
    mocks["email"].send_export_email.assert_not_called()


def test_status_expiries_are_naive_local(mocks: dict[str, Any]) -> None:
    """KeyValueEntry.is_expired() compares naive local datetime.now(); a
    naive-UTC expiry breaks the store on any non-UTC server. The process
    timezone is pinned off UTC so a regression to naive UTC actually fails
    here instead of passing on UTC-only CI."""
    import time
    from datetime import datetime, timedelta

    mocks["get_charts_in_layout_order"].return_value = [_chart(10, "Good")]
    mocks["ChartDataCommand"].return_value.run.return_value = {
        "queries": [{"colnames": ["a"], "data": [{"a": 1}]}]
    }

    original_tz = os.environ.get("TZ")
    os.environ["TZ"] = "Europe/Berlin"
    time.tzset()
    try:
        _run()

        (_, running_expiry), _ = mocks["mark_export_running"].call_args
        assert running_expiry.tzinfo is None
        assert (
            abs(
                (
                    running_expiry - (datetime.now() + timedelta(seconds=960))
                ).total_seconds()
            )
            < 30
        )
    finally:
        if original_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = original_tz
        time.tzset()


def test_partial_failure_appends_summary_sheet(mocks: dict[str, Any]) -> None:
    """When some charts export and others are skipped, the workbook itself
    lists the skipped charts: sessions with no email have no other channel."""
    mocks["get_charts_in_layout_order"].return_value = [
        _chart(10, "Good"),
        _chart(20, "Bad", has_context=False, viz_type="sunburst"),
    ]
    mocks["ChartDataCommand"].return_value.run.return_value = {
        "queries": [{"colnames": ["a"], "data": [{"a": 1}]}]
    }

    uploaded: dict[str, Any] = {}

    def _capture(path: str, bucket: str, key: str) -> None:
        uploaded["sheets"] = _read_sheets(path)

    mocks["storage_backend"].upload_file.side_effect = _capture

    _run()

    assert "Export Summary" in uploaded["sheets"]
    lines = [str(cell) for row in uploaded["sheets"]["Export Summary"] for cell in row]
    # Grouped under the email's per-reason note, not a bare list of names.
    note = next(i for i, cell in enumerate(lines) if "no saved query context" in cell)
    assert "20 - Bad" in lines[note + 1]


def test_missing_dashboard_records_failure(mocks: dict[str, Any]) -> None:
    """A dashboard deleted between enqueue and execution fails cleanly:
    failure recorded for pollers, lock released."""
    mocks[
        "db"
    ].session.query.return_value.filter_by.return_value.one_or_none.return_value = None

    with pytest.raises(ValueError, match="not found"):
        _run(JOB_ID_FAIL)

    mocks["mark_export_failed"].assert_called_once()
    mocks["ReleaseDistributedLock"].return_value.run.assert_called_once_with()


def test_multi_query_chart_gets_indexed_sheet_names(mocks: dict[str, Any]) -> None:
    """A chart whose result carries several queries yields one sheet per
    query, disambiguated by the query index suffix."""
    mocks["get_charts_in_layout_order"].return_value = [_chart(10, "Multi")]
    mocks["ChartDataCommand"].return_value.run.return_value = {
        "queries": [
            {"colnames": ["a"], "data": [{"a": 1}]},
            {"colnames": ["b"], "data": [{"b": 2}]},
        ]
    }

    uploaded: dict[str, Any] = {}

    def _capture(path: str, bucket: str, key: str) -> None:
        uploaded["sheets"] = _read_sheets(path)

    mocks["storage_backend"].upload_file.side_effect = _capture

    _run()

    assert list(uploaded["sheets"].keys()) == ["10 - Multi", "10.1 - Multi"]


def test_lock_released_and_failure_recorded_when_user_resolution_fails(
    mocks: dict[str, Any],
) -> None:
    """If reconstructing the requester fails (e.g. the guest role lookup
    raises), the lock the API acquired is still released and the failure is
    still recorded for pollers."""
    from superset.tasks.export_dashboard_excel import export_dashboard_excel

    mocks["security_manager"].get_guest_user_from_token.side_effect = RuntimeError(
        "role lookup failed"
    )

    from superset.tasks.export_dashboard_excel import guest_lock_slot

    token = GuestToken(
        iat=0.0, exp=time.time() + 3600, user={}, resources=[], rls_rules=[]
    )
    with pytest.raises(RuntimeError):
        export_dashboard_excel(
            dashboard_id=1,
            user_id=None,
            active_data_mask={},
            job_id=JOB_ID_FAIL,
            guest_token=token,
        )

    mocks["ReleaseDistributedLock"].assert_called_once_with(
        "excel_export",
        {"user_id": guest_lock_slot(token), "dashboard_id": 1},
        token=None,
    )
    mocks["mark_export_failed"].assert_called_once()


def test_inflight_lock_released_on_failure(mocks: dict[str, Any]) -> None:
    mocks["get_charts_in_layout_order"].return_value = [_chart(10, "Good")]
    mocks["ChartDataCommand"].return_value.run.return_value = {
        "queries": [{"colnames": ["a"], "data": [{"a": 1}]}]
    }
    mocks["storage_backend"].upload_file.side_effect = RuntimeError("storage down")

    with pytest.raises(RuntimeError):
        _run(JOB_ID_FAIL)

    # The lock is freed in ``finally`` even when the export fails.
    mocks["ReleaseDistributedLock"].assert_called_once_with(
        "excel_export", {"user_id": 2, "dashboard_id": 1}, token=None
    )
    mocks["ReleaseDistributedLock"].return_value.run.assert_called_once_with()


@pytest.mark.parametrize("query_mode", ["aggregate", "raw"])
def test_rebuilt_paginated_table_executes_full_limit(
    mocks: dict[str, Any], query_mode: str
) -> None:
    """The real export path sends one full-limit query to ChartDataCommand."""
    form_data = {
        "groupby": ["country"],
        "all_columns": ["country"],
        "metrics": ["count"],
        "query_mode": query_mode,
        "server_pagination": True,
        "server_page_length": 10,
        "row_limit": 1000,
        "row_offset": 20,
        "result_format": "json",
        "result_type": "full",
    }
    chart = _rebuildable_chart(form_data=form_data)
    mocks["get_charts_in_layout_order"].return_value = [chart]
    mocks["ChartDataCommand"].return_value.run.return_value = {
        "queries": [{"colnames": ["country"], "data": [{"country": "US"}]}]
    }

    with _builder_hook(None):
        _run()

    payload = mocks["ChartDataQueryContextSchema"].return_value.load.call_args.args[0]
    assert payload["result_format"] == ChartDataResultFormat.JSON
    assert payload["result_type"] == ChartDataResultType.FULL
    assert len(payload["queries"]) == 1
    query = payload["queries"][0]
    assert query["row_limit"] == 1000
    assert query.get("row_offset", 0) == 0
    assert not query.get("is_rowcount")
    mocks["ChartDataCommand"].assert_called_once_with(
        mocks["ChartDataQueryContextSchema"].return_value.load.return_value
    )
    mocks["ChartDataCommand"].return_value.run.assert_called_once_with()
    assert json.loads(chart.params) == form_data


def test_saved_context_without_form_data_reads_the_chart_form_data(
    mocks: dict[str, Any],
) -> None:
    """A saved context without form data gets the chart's own, so the factory
    scopes the dashboard time range to the chart's x-axis, as the tile does."""
    chart = _chart(10, "Good")
    chart.form_data = {"x_axis": "ds", "viz_type": "line", "slice_id": 10}
    mocks["get_charts_in_layout_order"].return_value = [chart]
    mocks["get_dashboard_filter_context"].return_value.extra_form_data = {
        "time_range": "Last week"
    }
    mocks["ChartDataCommand"].return_value.run.return_value = {
        "queries": [{"colnames": ["a"], "data": [{"a": 1}]}]
    }

    _run()

    (payload,), _ = mocks["ChartDataQueryContextSchema"].return_value.load.call_args
    assert payload["form_data"] == {
        "x_axis": "ds",
        "viz_type": "line",
        "slice_id": 10,
        "dashboardId": 1,
        "extra_form_data": {"time_range": "Last week"},
    }
    assert "dashboardId" not in chart.form_data


def _saved_paged_context(window_totals: bool) -> dict[str, Any]:
    """A saved query context of a server-paginated table on its third page."""
    data_query: dict[str, Any] = {
        "columns": ["country"],
        "metrics": ["count"],
        "row_limit": 10,
        "row_offset": 20,
        "post_processing": [],
    }
    queries = [
        data_query,
        {
            "columns": ["country"],
            "metrics": ["count"],
            "row_limit": 1000,
            "row_offset": 0,
            "is_rowcount": True,
        },
    ]
    if window_totals:
        data_query["post_processing"] = [
            {
                "operation": "contribution",
                "options": {
                    "columns": ["count"],
                    "rename_columns": ["%count"],
                    "window_row_limit": 1000,
                },
            }
        ]
        queries.append(
            {
                "columns": [],
                "metrics": ["count"],
                "row_limit": 1000,
                "row_offset": 0,
                "is_window_totals": True,
            }
        )
    return {
        "form_data": {
            "viz_type": "table",
            "server_pagination": True,
            "server_page_length": 10,
            "row_limit": 1000,
        },
        "queries": queries,
    }


@pytest.mark.parametrize("window_totals", [False, True])
def test_saved_paginated_table_executes_full_limit(
    mocks: dict[str, Any], window_totals: bool
) -> None:
    """A saved paged table runs one full-limit query and writes one sheet."""
    saved = _saved_paged_context(window_totals)
    chart = _chart(20, "Saved", viz_type="table")
    chart.query_context = json.dumps(saved)
    mocks["get_charts_in_layout_order"].return_value = [chart]
    mocks["ChartDataCommand"].return_value.run.return_value = {
        "queries": [{"colnames": ["country"], "data": [{"country": "US"}]}]
    }

    _run()

    payload = mocks["ChartDataQueryContextSchema"].return_value.load.call_args.args[0]
    assert payload["queries"] == [
        {
            "columns": ["country"],
            "metrics": ["count"],
            "row_limit": 1000,
            "row_offset": 0,
            "post_processing": [
                {
                    "operation": "contribution",
                    "options": {"columns": ["count"], "rename_columns": ["%count"]},
                }
            ]
            if window_totals
            else [],
        }
    ]
    assert json.loads(chart.query_context) == saved


def test_saved_unpaginated_context_executes_as_saved(mocks: dict[str, Any]) -> None:
    """A saved context without server pagination runs its queries unchanged."""
    saved = _saved_paged_context(window_totals=True)
    saved["form_data"]["server_pagination"] = False
    chart = _chart(20, "Saved", viz_type="table")
    chart.query_context = json.dumps(saved)
    mocks["get_charts_in_layout_order"].return_value = [chart]
    mocks["ChartDataCommand"].return_value.run.return_value = {
        "queries": [{"colnames": ["country"], "data": [{"country": "US"}]}]
    }

    _run()

    payload = mocks["ChartDataQueryContextSchema"].return_value.load.call_args.args[0]
    assert payload["queries"] == saved["queries"]
