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
"""Requesting an uncapped export of a chart's data."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from flask import current_app
from pytest_mock import MockerFixture
from sqlalchemy.orm.session import Session

from superset.charts.data.api import ChartDataRestApi
from superset.common.chart_data import ChartDataResultType
from superset.data_export.enqueue import EnqueueAccepted, EnqueueRefusal
from superset.exceptions import SupersetSecurityException
from superset.utils import json

MODULE = "superset.charts.data.api"
URL = "/api/v1/chart/data/full_export/"

QUERY_CONTEXT: dict[str, Any] = {
    "datasource": {"type": "table", "id": 3},
    "queries": [{"columns": ["a"], "row_limit": 50_000}],
    "result_format": "csv",
    "result_type": "full",
}


@pytest.fixture
def queued(mocker: MockerFixture) -> MagicMock:
    """A request that reaches the enqueue step."""
    mocker.patch(f"{MODULE}.is_feature_enabled", return_value=True)
    mocker.patch.object(ChartDataRestApi, "_has_export_permission", return_value=True)
    query_context = MagicMock()
    query_context.result_type = ChartDataResultType.FULL
    query_context.queries = [_only_query()]
    query_context.slice_ = MagicMock(id=12, slice_name="Sales by region")
    mocker.patch.object(
        ChartDataRestApi, "_create_query_context_from_form", return_value=query_context
    )
    mocker.patch(f"{MODULE}.ChartDataCommand")
    mocker.patch(
        f"{MODULE}.serialize_query",
        return_value={
            "datasource": QUERY_CONTEXT["datasource"],
            "query": {"columns": ["a"], "row_limit": 50_000},
            "form_data": None,
            "result_type": "full",
            "result_format": "csv",
            "force": False,
            "custom_cache_timeout": None,
        },
    )
    return mocker.patch(
        f"{MODULE}.enqueue_full_export",
        return_value=EnqueueAccepted("job-1"),
    )


def _post(client: Any, body: dict[str, Any] | None = None) -> Any:
    return client.post(
        URL, json={"query_context": body if body is not None else QUERY_CONTEXT}
    )


def test_a_queued_export_answers_with_a_job_id_to_poll(
    session: Session, client: Any, full_api_access: None, queued: MagicMock
) -> None:
    response = _post(client)

    assert response.status_code == 202
    assert json.loads(response.data)["job_id"] == "job-1"


def _queued_query(queued: MagicMock) -> dict[str, Any]:
    return queued.call_args.kwargs["payload"]["query_context"]


def test_a_chart_with_no_row_limit_of_its_own_is_queued_unbounded(
    session: Session, client: Any, full_api_access: None, queued: MagicMock
) -> None:
    """The one thing that makes the export uncapped: a null limit plus
    ``preserve_null_row_limit``, so the worker's rebuilt query does not fall
    back to ``ROW_LIMIT`` and the SQL gets no ``LIMIT`` clause."""
    _post(client, {**QUERY_CONTEXT, "queries": [{"columns": ["a"]}]})

    payload = _queued_query(queued)
    assert payload["query"]["row_limit"] is None
    assert payload["preserve_null_row_limit"] is True


def test_a_row_limit_the_chart_sets_itself_is_kept(
    session: Session, client: Any, full_api_access: None, queued: MagicMock
) -> None:
    """A "Top 10" chart is ten rows; exporting it should not quietly return
    every group. Only the server's cap comes off."""
    cap = current_app.config["SQL_MAX_ROW"]
    assert 10 < cap

    _post(client, {**QUERY_CONTEXT, "queries": [{"columns": ["a"], "row_limit": 10}]})

    assert _queued_query(queued)["query"]["row_limit"] == 10


def test_a_row_limit_at_the_server_cap_is_removed(
    session: Session, client: Any, full_api_access: None, queued: MagicMock
) -> None:
    """At the cap there is nothing of the chart's own to keep: the cap is what
    bound it, and taking the cap off is the point of the export."""
    cap = current_app.config["SQL_MAX_ROW"]

    _post(client, {**QUERY_CONTEXT, "queries": [{"columns": ["a"], "row_limit": cap}]})

    assert _queued_query(queued)["query"]["row_limit"] is None


def test_the_export_is_named_and_keyed_by_the_chart(
    session: Session, client: Any, full_api_access: None, queued: MagicMock
) -> None:
    _post(client)

    assert queued.call_args.kwargs["payload"]["label"] == "Sales by region"
    assert queued.call_args.kwargs["payload"]["slice_id"] == 12
    # The in-flight lock is per chart, so the same chart cannot be queued twice.
    assert queued.call_args.kwargs["target"] == "slice:12"


def test_an_unsaved_chart_is_keyed_by_its_query(
    session: Session,
    client: Any,
    full_api_access: None,
    queued: MagicMock,
    mocker: MockerFixture,
) -> None:
    """Explore can export a chart that was never saved, which has no id."""
    context = (
        ChartDataRestApi._create_query_context_from_form.return_value  # noqa: SLF001
    )
    context.slice_ = None

    _post(client)

    assert queued.call_args.kwargs["target"].startswith("query:")
    assert queued.call_args.kwargs["payload"]["slice_id"] is None


def test_two_unsaved_charts_on_one_dataset_do_not_block_each_other(
    session: Session,
    client: Any,
    full_api_access: None,
    queued: MagicMock,
    mocker: MockerFixture,
) -> None:
    """Keyed on the datasource, two Explore tabs over the same dataset shared
    a lock, so exporting one answered 409 for the other."""
    context = (
        ChartDataRestApi._create_query_context_from_form.return_value  # noqa: SLF001
    )
    context.slice_ = None

    _post(client, {**QUERY_CONTEXT, "queries": [{"columns": ["a"]}]})
    first = queued.call_args.kwargs["target"]
    _post(client, {**QUERY_CONTEXT, "queries": [{"columns": ["b"]}]})
    second = queued.call_args.kwargs["target"]

    assert first != second


def test_the_same_unsaved_chart_keeps_one_lock(
    session: Session,
    client: Any,
    full_api_access: None,
    queued: MagicMock,
    mocker: MockerFixture,
) -> None:
    """The lock still has to stop the same unsaved chart being queued twice."""
    context = (
        ChartDataRestApi._create_query_context_from_form.return_value  # noqa: SLF001
    )
    context.slice_ = None

    _post(client)
    first = queued.call_args.kwargs["target"]
    _post(client)

    assert queued.call_args.kwargs["target"] == first


def _only_query(**attrs: Any) -> MagicMock:
    """The chart's single query, with nothing queued behind it by default."""
    query = MagicMock()
    query.post_processing = attrs.get("post_processing", [])
    query.time_offsets = attrs.get("time_offsets", [])
    return query


def test_a_chart_with_several_queries_says_what_the_file_holds(
    session: Session, client: Any, full_api_access: None, queued: MagicMock
) -> None:
    """A table with totals, or a time comparison, runs more than one query and
    there is one file. Dropping the rest silently is the thing to avoid."""
    context = (
        ChartDataRestApi._create_query_context_from_form.return_value  # noqa: SLF001
    )
    context.queries = [_only_query(), _only_query()]

    _post(client)

    assert "secondary queries" in queued.call_args.kwargs["payload"]["partial_note"]


def test_a_forecast_chart_says_the_file_holds_the_raw_rows(
    session: Session, client: Any, full_api_access: None, queued: MagicMock
) -> None:
    """result_type stays FULL for a forecast or a rolling window -- the work is
    queued behind the query, not in place of it -- so that check alone let
    these export raw rows with nothing said about it."""
    context = (
        ChartDataRestApi._create_query_context_from_form.return_value  # noqa: SLF001
    )
    context.queries = [_only_query(post_processing=[{"operation": "prophet"}])]

    _post(client)

    note = queued.call_args.kwargs["payload"]["partial_note"]
    assert "forecast values" in note


def test_a_pivoting_chart_is_not_told_it_is_missing_a_forecast(
    session: Session, client: Any, full_api_access: None, queued: MagicMock
) -> None:
    """Pivoting and flattening rearrange the query's own rows; nothing is
    derived and nothing is missing. Almost every chart does it, so treating
    post-processing as one lump told a plain bar chart it had lost a forecast
    it never had."""
    context = (
        ChartDataRestApi._create_query_context_from_form.return_value  # noqa: SLF001
    )
    context.queries = [
        _only_query(post_processing=[{"operation": "pivot"}, {"operation": "flatten"}])
    ]

    _post(client)

    note = queued.call_args.kwargs["payload"]["partial_note"]
    assert "forecast" not in note
    assert "without" not in note
    assert "one row per group" in note


def test_an_unrecognised_operator_is_still_reported(
    session: Session, client: Any, full_api_access: None, queued: MagicMock
) -> None:
    """Naming operators individually must not mean a new one goes unmentioned."""
    context = (
        ChartDataRestApi._create_query_context_from_form.return_value  # noqa: SLF001
    )
    context.queries = [_only_query(post_processing=[{"operation": "brand_new_thing"}])]

    _post(client)

    note = queued.call_args.kwargs["payload"]["partial_note"]
    assert "other values the chart computes" in note


def test_a_time_comparison_chart_says_so_too(
    session: Session, client: Any, full_api_access: None, queued: MagicMock
) -> None:
    context = (
        ChartDataRestApi._create_query_context_from_form.return_value  # noqa: SLF001
    )
    context.queries = [_only_query(time_offsets=["1 year ago"])]

    _post(client)

    assert "time-comparison" in queued.call_args.kwargs["payload"]["partial_note"]


def test_a_plain_chart_gets_no_note(
    session: Session, client: Any, full_api_access: None, queued: MagicMock
) -> None:
    """Nothing is omitted and nothing bounds it, so saying something would be
    noise."""
    context = (
        ChartDataRestApi._create_query_context_from_form.return_value  # noqa: SLF001
    )
    context.queries = [_only_query()]

    _post(client, {**QUERY_CONTEXT, "queries": [{"columns": ["a"]}]})

    assert "partial_note" not in queued.call_args.kwargs["payload"]


def test_a_chart_with_its_own_row_limit_says_so(
    session: Session, client: Any, full_api_access: None, queued: MagicMock
) -> None:
    """The chart's own limit is kept, so "export all rows" can hand back far
    fewer rows than the query has. The Row limit control carries a default
    most charts never change, so leaving it unsaid makes the export look
    broken rather than the chart look configured."""
    context = (
        ChartDataRestApi._create_query_context_from_form.return_value  # noqa: SLF001
    )
    context.queries = [_only_query()]

    _post(
        client, {**QUERY_CONTEXT, "queries": [{"columns": ["a"], "row_limit": 10_000}]}
    )

    note = queued.call_args.kwargs["payload"]["partial_note"]
    assert "10,000 rows" in note
    assert "Raise or clear" in note


def test_the_row_limit_is_named_alongside_what_is_omitted(
    session: Session, client: Any, full_api_access: None, queued: MagicMock
) -> None:
    """Both facts matter, and one must not displace the other."""
    context = (
        ChartDataRestApi._create_query_context_from_form.return_value  # noqa: SLF001
    )
    context.queries = [_only_query(post_processing=[{"operation": "prophet"}])]

    _post(
        client, {**QUERY_CONTEXT, "queries": [{"columns": ["a"], "row_limit": 10_000}]}
    )

    note = queued.call_args.kwargs["payload"]["partial_note"]
    assert "forecast values" in note
    assert "10,000 rows" in note


def test_a_post_processed_result_is_refused_with_an_explanation(
    session: Session, client: Any, full_api_access: None, queued: MagicMock
) -> None:
    """A pivot or a forecast is computed from the whole frame in memory, which
    is exactly what an uncapped export cannot do."""
    context = (
        ChartDataRestApi._create_query_context_from_form.return_value  # noqa: SLF001
    )
    context.result_type = ChartDataResultType.POST_PROCESSED

    response = _post(client)

    assert response.status_code == 400
    assert "post-processed" in json.loads(response.data)["message"]
    queued.assert_not_called()


def test_the_endpoint_is_invisible_with_the_feature_flag_off(
    session: Session,
    client: Any,
    full_api_access: None,
    queued: MagicMock,
    mocker: MockerFixture,
) -> None:
    mocker.patch(f"{MODULE}.is_feature_enabled", return_value=False)

    response = _post(client)

    assert response.status_code == 404
    queued.assert_not_called()


def test_a_user_who_may_not_export_data_is_refused(
    session: Session,
    client: Any,
    full_api_access: None,
    queued: MagicMock,
    mocker: MockerFixture,
) -> None:
    """The same export permission a normal CSV download needs."""
    mocker.patch.object(ChartDataRestApi, "_has_export_permission", return_value=False)

    response = _post(client)

    assert response.status_code == 403
    queued.assert_not_called()


def test_a_user_without_access_to_the_data_is_refused(
    session: Session,
    client: Any,
    full_api_access: None,
    queued: MagicMock,
    mocker: MockerFixture,
) -> None:
    """Dataset access is checked before anything is queued, not only in the
    worker."""
    command = mocker.patch(f"{MODULE}.ChartDataCommand")
    command.return_value.validate.side_effect = SupersetSecurityException(
        MagicMock(message="nope")
    )

    response = _post(client)

    assert response.status_code == 403
    queued.assert_not_called()


def test_a_refusal_from_the_enqueue_guards_is_passed_through(
    session: Session, client: Any, full_api_access: None, queued: MagicMock
) -> None:
    """Storage missing, no signed-in user, or an export already running."""
    queued.return_value = EnqueueRefusal(409, "Already in progress.")

    response = _post(client)

    assert response.status_code == 409
    assert json.loads(response.data)["message"] == "Already in progress."


def test_a_request_without_a_query_context_is_rejected(
    session: Session, client: Any, full_api_access: None, queued: MagicMock
) -> None:
    response = client.post(URL, json={})

    assert response.status_code == 400
    queued.assert_not_called()


def test_the_format_defaults_to_csv(
    session: Session, client: Any, full_api_access: None, queued: MagicMock
) -> None:
    _post(client)

    assert queued.call_args.kwargs["payload"]["format"] == "csv"


def test_an_excel_export_can_be_requested(
    session: Session, client: Any, full_api_access: None, queued: MagicMock
) -> None:
    client.post(URL, json={"query_context": QUERY_CONTEXT, "format": "xlsx"})

    assert queued.call_args.kwargs["payload"]["format"] == "xlsx"


def test_an_unknown_format_is_rejected(
    session: Session, client: Any, full_api_access: None, queued: MagicMock
) -> None:
    """Rejected at the door rather than in the worker, where it would cost a
    queued job and a failure email."""
    response = client.post(
        URL, json={"query_context": QUERY_CONTEXT, "format": "parquet"}
    )

    assert response.status_code == 400
    queued.assert_not_called()


def test_a_deployment_requiring_a_download_reason_refuses_without_one(
    session: Session, client: Any, full_api_access: None, queued: MagicMock
) -> None:
    """An uncapped export is a data export like any other, so the same
    REQUIRE_DOWNLOAD_REASON gate every sibling export route applies holds
    here too."""
    from flask import current_app

    with patch.dict(current_app.config, {"REQUIRE_DOWNLOAD_REASON": True}):
        refused = _post(client)
        allowed = client.post(
            f"{URL}?download_reason=quarterly+audit",
            json={"query_context": QUERY_CONTEXT},
        )

    assert refused.status_code == 400
    assert allowed.status_code == 202


TREE_CONTEXT: dict[str, Any] = {
    **QUERY_CONTEXT,
    "form_data": {
        "viz_type": "ag-grid-table",
        "query_mode": "tree",
        "row_limit": 100,
        "tree_export": {"query": {"columns": ["a"]}, "child_filters": []},
    },
    # What the grid has on screen: one page of rows, not the export.
    "queries": [{"columns": ["a"], "row_limit": 50}],
}


def test_a_tree_export_is_not_bounded_by_the_grids_page_size(
    session: Session, client: Any, full_api_access: None, queued: MagicMock
) -> None:
    """apply_tree_export replaces the request's queries with the Tree table's
    own flat export query, so the body's queries[0] is the on-screen page
    query. Reading the limit from there capped the export at the page size."""
    context = (
        ChartDataRestApi._create_query_context_from_form.return_value  # noqa: SLF001
    )
    query = _only_query()
    query.row_limit = current_app.config["SQL_MAX_ROW"]
    context.queries = [query]

    _post(client, TREE_CONTEXT)

    assert _queued_query(queued)["query"]["row_limit"] is None


def test_a_tree_export_resolves_its_parent_ids(
    session: Session,
    client: Any,
    full_api_access: None,
    queued: MagicMock,
    mocker: MockerFixture,
) -> None:
    """The rows query is constrained to the resolved parent IDs. The normal
    export does this in _get_data_response; without it the file holds rows the
    chart would not show."""
    resolve = mocker.patch(f"{MODULE}.resolve_tree_export_parents")

    _post(client, TREE_CONTEXT)

    resolve.assert_called_once()


def test_a_semantic_view_chart_is_refused_rather_than_queued(
    session: Session, client: Any, full_api_access: None, queued: MagicMock
) -> None:
    """A semantic view's provider query is produced when the chart runs, so
    get_query_str always raises. Queuing it would answer 202 and then send a
    failure email, every time."""
    context = (
        ChartDataRestApi._create_query_context_from_form.return_value  # noqa: SLF001
    )
    context.datasource.type = "semantic_view"

    response = _post(client)

    assert response.status_code == 400
    assert "semantic view" in json.loads(response.data)["message"]
    queued.assert_not_called()


def test_a_tree_export_queues_the_parent_filter_it_resolved(
    session: Session,
    client: Any,
    full_api_access: None,
    queued: MagicMock,
    mocker: MockerFixture,
) -> None:
    """``serialize_query`` sends the raw ``cache_values`` query, and
    ``QueryObject`` aliases that dict's filter list only when it was already
    non-empty, so a Tree export with no filters of its own would queue the
    rows query without the parent-ID constraint."""
    parent_filter = {"col": "id", "op": "IN", "val": [1, 2]}
    context = (
        ChartDataRestApi._create_query_context_from_form.return_value  # noqa: SLF001
    )
    rows = _only_query()
    rows.row_limit = current_app.config["SQL_MAX_ROW"]
    # The case that breaks: a fresh list, not the raw dict's.
    rows.filter = []
    context.queries = [rows]
    context.cache_values = {"queries": [{"columns": ["a"]}]}

    mocker.patch(
        f"{MODULE}.resolve_tree_export_parents",
        side_effect=lambda ctx: ctx.queries[0].filter.append(parent_filter),
    )
    mocker.patch(
        f"{MODULE}.serialize_query",
        side_effect=lambda ctx, index: {
            "datasource": QUERY_CONTEXT["datasource"],
            "query": ctx.cache_values["queries"][index],
            "form_data": None,
            "result_type": "full",
            "result_format": "csv",
            "force": False,
            "custom_cache_timeout": None,
        },
    )

    _post(client, TREE_CONTEXT)

    assert _queued_query(queued)["query"]["filters"] == [parent_filter]


def test_a_full_export_asks_for_the_streaming_tree_query(
    session: Session, client: Any, full_api_access: None, queued: MagicMock
) -> None:
    """A Tree query moves its child-level date filters into the SQL only for a
    streaming export. Left in the ``tree_rows`` fold they are never applied:
    the worker runs the query and no post-processing."""
    _post(client, TREE_CONTEXT)

    _, kwargs = ChartDataRestApi._create_query_context_from_form.call_args  # noqa: SLF001
    assert kwargs["expected_rows"] == current_app.config["CSV_STREAMING_ROW_THRESHOLD"]


def _tree_context_with_parents(
    queued: MagicMock, mocker: MockerFixture, parents_limit: int, ids: list[int]
) -> None:
    """A Tree export whose parent query resolved ``ids`` under ``parents_limit``."""
    context = (
        ChartDataRestApi._create_query_context_from_form.return_value  # noqa: SLF001
    )
    rows = _only_query()
    rows.row_limit = current_app.config["SQL_MAX_ROW"]
    rows.filter = []
    parents = _only_query()
    parents.row_limit = parents_limit
    context.queries = [rows, parents]
    context.cache_values = {"queries": [{"columns": ["a"]}]}
    mocker.patch(
        f"{MODULE}.resolve_tree_export_parents",
        side_effect=lambda ctx: ctx.queries[0].filter.append(
            {"col": "id", "op": "IN", "val": ids}
        ),
    )


def test_a_tree_export_is_refused_when_its_parent_list_hit_the_cap(
    session: Session,
    client: Any,
    full_api_access: None,
    queued: MagicMock,
    mocker: MockerFixture,
) -> None:
    """The parent query runs under its own cap, so a list that came back full
    may be missing parents — and their whole subtrees would be absent from a
    file that says it holds every row."""
    cap = current_app.config["SQL_MAX_ROW"]
    _tree_context_with_parents(queued, mocker, parents_limit=cap, ids=list(range(cap)))

    response = _post(client, TREE_CONTEXT)

    assert response.status_code == 400
    assert "more parent rows" in json.loads(response.data)["message"]
    queued.assert_not_called()


def test_a_tree_export_runs_when_its_parent_list_fits(
    session: Session,
    client: Any,
    full_api_access: None,
    queued: MagicMock,
    mocker: MockerFixture,
) -> None:
    """Short of the cap the list is known complete, so the export proceeds."""
    cap = current_app.config["SQL_MAX_ROW"]
    _tree_context_with_parents(queued, mocker, parents_limit=cap, ids=[1, 2])

    assert _post(client, TREE_CONTEXT).status_code == 202
    queued.assert_called_once()


def test_a_server_paginated_tree_export_is_still_uncapped(
    session: Session,
    client: Any,
    full_api_access: None,
    queued: MagicMock,
    mocker: MockerFixture,
) -> None:
    """Tree mode hides the server-pagination control but keeps its value
    (``resetOnHide: false``), so a table switched into Tree can still carry
    it. The Tree export query is written with SQL_MAX_ROW either way, so
    measuring it against the larger paginated cap would read the injected
    limit as the chart's own and stop the export at 100k."""
    context = (
        ChartDataRestApi._create_query_context_from_form.return_value  # noqa: SLF001
    )
    rows = _only_query()
    rows.row_limit = current_app.config["SQL_MAX_ROW"]
    rows.filter = []
    context.queries = [rows]
    context.cache_values = {"queries": [{"columns": ["a"]}]}
    mocker.patch(f"{MODULE}.resolve_tree_export_parents")

    body = {
        **TREE_CONTEXT,
        "form_data": {**TREE_CONTEXT["form_data"], "server_pagination": True},
    }
    _post(client, body)

    assert _queued_query(queued)["query"]["row_limit"] is None


def test_a_parent_limit_the_chart_set_itself_does_not_refuse(
    session: Session,
    client: Any,
    full_api_access: None,
    queued: MagicMock,
    mocker: MockerFixture,
) -> None:
    """A parent limit the chart configured is kept, on screen and in the file
    alike, so reaching it is the chart working as set rather than a list the
    server cut short."""
    _tree_context_with_parents(queued, mocker, parents_limit=3, ids=[1, 2, 3])

    assert _post(client, TREE_CONTEXT).status_code == 202
    queued.assert_called_once()


def test_the_parent_filter_is_carried_over_when_the_lists_are_shared(
    session: Session,
    client: Any,
    full_api_access: None,
    queued: MagicMock,
    mocker: MockerFixture,
) -> None:
    """``QueryObject`` aliases the raw dict's filter list when it was already
    non-empty, so the resolved parent filter is in both and the difference
    between them is empty."""
    cap = current_app.config["SQL_MAX_ROW"]
    existing = {"col": "ds", "op": "TEMPORAL_RANGE", "val": "Last week"}
    parent_filter = {"col": "id", "op": "IN", "val": list(range(cap))}
    context = (
        ChartDataRestApi._create_query_context_from_form.return_value  # noqa: SLF001
    )
    rows = _only_query()
    rows.row_limit = cap
    shared = [existing]
    rows.filter = shared
    parents = _only_query()
    parents.row_limit = cap
    context.queries = [rows, parents]
    # The raw dict holds the very same list, as QueryObject leaves it.
    context.cache_values = {"queries": [{"columns": ["a"], "filters": shared}]}
    mocker.patch(
        f"{MODULE}.resolve_tree_export_parents",
        side_effect=lambda ctx: ctx.queries[0].filter.append(parent_filter),
    )

    response = _post(client, TREE_CONTEXT)

    assert response.status_code == 400
    assert "more parent rows" in json.loads(response.data)["message"]
