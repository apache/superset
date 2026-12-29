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
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock, patch, PropertyMock

import pandas as pd
import pyarrow as pa
import pytest
from superset_core.semantic_layers.errors import SemanticViewConfigurationError
from superset_core.semantic_layers.transport import (
    ProviderRequestError,
    ProviderRequestFailure,
)
from superset_core.semantic_layers.types import Metric

from superset.common import query_actions
from superset.common.chart_data import (
    ChartDataFilterMetadata,
    ChartDataResultType,
)
from superset.common.chart_data_timing import (
    QueryAcquisitionResult,
    QueryAcquisitionTiming,
)
from superset.common.db_query_status import QueryStatus
from superset.common.query_actions import (
    _prepare_drill_detail_query,
    _prepare_samples_query,
    get_query_results,
    get_query_results_with_timing,
)
from superset.common.query_object import QueryObject
from superset.connectors.sqla.models import BaseDatasource
from superset.exceptions import QueryObjectValidationError
from superset.utils.core import QueryObjectFilterClause
from superset.utils.export_metadata import FilterRow, ParentQueryFilters


@pytest.mark.parametrize("cache_status", ["HIT", "MISS", "MIXED"])
def test_results_payload_preserves_semantic_cache_provenance(cache_status: str) -> None:
    """RESULTS filtering retains the status consumed by the response header."""
    context: MagicMock = MagicMock()
    query: MagicMock = MagicMock(result_type=ChartDataResultType.RESULTS)
    context.get_data.return_value = [{"revenue": 5}]
    payload: dict[str, Any] = {
        "df": pd.DataFrame({"revenue": [5]}),
        "status": QueryStatus.SUCCESS,
        "rowcount": 1,
        "semantic_cache_status": cache_status,
        "applied_filter_columns": [],
        "rejected_filter_columns": [],
    }
    with (
        patch.object(query_actions, "_get_datasource", return_value=MagicMock()),
        patch.object(query_actions, "_detect_currency", return_value=None),
        patch.object(query_actions, "_filter_status", return_value={}),
        patch.object(query_actions, "extract_dataframe_dtypes", return_value=[0]),
    ):
        result: dict[str, Any] = query_actions._materialize_full_payload(
            context, query, payload
        )
    assert result["semantic_cache_status"] == cache_status
    assert result["data"] == [{"revenue": 5}]
    assert "df" not in result


def test_prepare_drill_detail_query_does_not_strip_filters() -> None:
    """Drill preparation keeps filters while rewriting the row query shape."""
    applied_filter: QueryObjectFilterClause = {
        "col": "region",
        "op": "==",
        "val": "USA",
    }
    query_obj = QueryObject(
        columns=["region", "sales"],
        metrics=["count"],
        filters=[applied_filter],
    )

    datasource = MagicMock()
    datasource.columns = [
        MagicMock(column_name="region"),
        MagicMock(column_name="sales"),
    ]
    query_context = MagicMock()
    query_context.datasource = datasource

    prepared = _prepare_drill_detail_query(query_context, query_obj)

    assert applied_filter in prepared.filter


def test_prepare_samples_query_marks_query_as_system_sampling() -> None:
    """Sample preparation is isolated from the caller's query object."""
    query_obj = QueryObject(columns=["region"], metrics=["count"])
    original_extras = query_obj.extras
    datasource = MagicMock()
    datasource.columns = [MagicMock(column_name="region")]
    query_context = MagicMock()
    query_context.datasource = datasource

    prepared = _prepare_samples_query(query_context, query_obj)

    assert prepared.extras.get("system_sampling") is True
    assert "system_sampling" not in query_obj.extras
    assert query_obj.extras is original_extras


@pytest.mark.parametrize("timed", [False, True])
@pytest.mark.parametrize("query_datasource", [False, True])
@pytest.mark.parametrize("force_cached", [False, True])
def test_samples_refuse_unsupported_datasource_before_acquisition(
    timed: bool, query_datasource: bool, force_cached: bool
) -> None:
    """Both result dispatchers refuse samples before cache or provider work."""
    datasource: SimpleNamespace = SimpleNamespace(supports_samples=False, columns=[])
    context: MagicMock = MagicMock()
    context.datasource = (
        SimpleNamespace(supports_samples=True) if query_datasource else datasource
    )
    query: QueryObject = QueryObject(columns=["region"], metrics=["count"])
    if query_datasource:
        query.datasource = cast(BaseDatasource, datasource)
    acquire: MagicMock
    with patch(
        "superset.common.query_actions._get_full_with_timing",
        return_value=({}, QueryAcquisitionTiming(0, 0, 0, 0), 0),
    ) as acquire:
        with pytest.raises(
            QueryObjectValidationError,
            match=r"^Samples are not available for this datasource type\.$",
        ):
            (get_query_results_with_timing if timed else get_query_results)(
                ChartDataResultType.SAMPLES, context, query, force_cached
            )
        acquire.assert_not_called()
    assert query.columns == ["region"]
    assert query.metrics == ["count"]
    assert "system_sampling" not in query.extras


@pytest.mark.parametrize("explicit_support", [False, True])
def test_samples_keep_supported_and_legacy_datasources(explicit_support: bool) -> None:
    """The optional capability preserves samples for existing dataset classes."""
    datasource: SimpleNamespace = SimpleNamespace(columns=[{"column_name": "region"}])
    if explicit_support:
        datasource.supports_samples = True
    context: MagicMock = MagicMock(datasource=datasource)
    query: QueryObject = QueryObject(columns=[], metrics=["count"])

    prepared: QueryObject = _prepare_samples_query(context, query)

    assert prepared.columns == ["region"]
    assert prepared.metrics is None
    assert prepared.extras["system_sampling"] is True
    assert query.columns == []
    assert query.metrics == ["count"]


def test_timed_dataframe_result_uses_sidecar_and_continuous_total() -> None:
    query_context = MagicMock()
    query_obj = MagicMock()
    acquisition_timing = QueryAcquisitionTiming(
        query_planning_ns=1,
        cache_resolution_ns=2,
        data_acquisition_ns=3,
        payload_assembly_ns=4,
    )
    query_context.get_df_payload_result.return_value = QueryAcquisitionResult(
        payload={"df": "frame"},
        timing=acquisition_timing,
    )

    with (
        patch(
            "superset.common.query_actions._materialize_full_payload",
            return_value={"data": [{"col1": 1}]},
        ) as materialize_full_payload,
        patch(
            "superset.common.query_actions.time.perf_counter_ns",
            side_effect=[100, 110, 120, 150],
        ),
    ):
        result = get_query_results_with_timing(
            ChartDataResultType.FULL,
            query_context,
            query_obj,
            force_cached=False,
        )

    query_context.get_df_payload_result.assert_called_once_with(
        query_obj,
        force_cached=False,
    )
    query_context.get_df_payload.assert_not_called()
    materialize_full_payload.assert_called_once_with(
        query_context,
        query_obj,
        {"df": "frame"},
    )
    assert result.payload == {"data": [{"col1": 1}]}
    assert result.timing.query_planning_ns == 1
    assert result.timing.cache_resolution_ns == 2
    assert result.timing.data_acquisition_ns == 3
    assert result.timing.payload_assembly_ns == 14
    assert result.timing.total_ns == 50


def test_metadata_result_has_null_phases_and_numeric_total() -> None:
    query_context = MagicMock()
    query_obj = MagicMock()
    result_func = MagicMock(return_value={"language": "sql", "query": "SELECT 1"})

    with (
        patch.dict(
            "superset.common.query_actions._metadata_result_type_functions",
            {ChartDataResultType.QUERY: result_func},
            clear=True,
        ),
        patch(
            "superset.common.query_actions.time.perf_counter_ns",
            side_effect=[100, 125],
        ),
    ):
        result = get_query_results_with_timing(
            ChartDataResultType.QUERY,
            query_context,
            query_obj,
            force_cached=True,
        )

    result_func.assert_called_once_with(query_context, query_obj, True)
    assert result.payload == {"language": "sql", "query": "SELECT 1"}
    assert result.timing.query_planning_ns is None
    assert result.timing.cache_resolution_ns is None
    assert result.timing.data_acquisition_ns is None
    assert result.timing.payload_assembly_ns is None
    assert result.timing.total_ns == 25


def test_result_type_dispatchers_are_complete_and_disjoint() -> None:
    """Every result type is owned by exactly one timing execution path."""
    metadata_types = set(query_actions._metadata_result_type_functions)
    data_types = set(query_actions._data_result_type_preparers)

    assert metadata_types.isdisjoint(data_types)
    assert metadata_types | data_types == set(ChartDataResultType)


def test_timed_result_refuses_a_result_type_without_a_dispatch_owner() -> None:
    with pytest.raises(QueryObjectValidationError, match="Invalid result type"):
        get_query_results_with_timing(
            cast("ChartDataResultType", "unowned"),
            MagicMock(),
            MagicMock(),
            force_cached=False,
        )


@pytest.mark.parametrize(
    "result_type",
    [ChartDataResultType.SAMPLES, ChartDataResultType.DRILL_DETAIL],
)
def test_data_preparation_is_inside_the_continuous_total(
    result_type: ChartDataResultType,
) -> None:
    query_context = MagicMock()
    query_obj = MagicMock()
    preparation_started_ns: list[int] = []
    acquisition_timing = QueryAcquisitionTiming(
        query_planning_ns=1,
        cache_resolution_ns=2,
        data_acquisition_ns=3,
        payload_assembly_ns=4,
    )

    def preparer(_query_context: MagicMock, prepared_query: MagicMock) -> MagicMock:
        preparation_started_ns.append(query_actions.time.perf_counter_ns())
        return prepared_query

    with (
        patch.dict(
            "superset.common.query_actions._data_result_type_preparers",
            {result_type: preparer},
        ),
        patch(
            "superset.common.query_actions._get_full_with_timing",
            return_value=(
                {"data": []},
                acquisition_timing,
                5,
            ),
        ),
        patch(
            "superset.common.query_actions.time.perf_counter_ns",
            side_effect=[100, 125, 150],
        ),
    ):
        result = get_query_results_with_timing(
            result_type,
            query_context,
            query_obj,
            force_cached=False,
        )

    assert preparation_started_ns == [125]
    assert result.timing.total_ns == 50


def test_timed_drill_detail_keeps_capability_refusal() -> None:
    query_context = MagicMock()
    query_context.datasource = MagicMock(supports_drill_to_detail=False)
    query_obj = MagicMock()
    query_obj.datasource = None

    with pytest.raises(QueryObjectValidationError):
        get_query_results_with_timing(
            ChartDataResultType.DRILL_DETAIL,
            query_context,
            query_obj,
            force_cached=False,
        )


def test_legacy_result_wrapper_keeps_drill_detail_capability_refusal() -> None:
    query_context = MagicMock()
    query_context.datasource = MagicMock(supports_drill_to_detail=False)
    query_obj = MagicMock()
    query_obj.datasource = None

    with pytest.raises(QueryObjectValidationError):
        get_query_results(
            ChartDataResultType.DRILL_DETAIL,
            query_context,
            query_obj,
            force_cached=False,
        )


def test_legacy_result_wrapper_delegates_to_timed_resolver() -> None:
    query_context = MagicMock()
    query_obj = MagicMock()

    with patch(
        "superset.common.query_actions.get_query_results_with_timing"
    ) as timed_resolver:
        timed_resolver.return_value.payload = {"data": []}

        result = get_query_results(
            ChartDataResultType.FULL,
            query_context,
            query_obj,
            force_cached=False,
        )

    assert result == {"data": []}
    timed_resolver.assert_called_once_with(
        ChartDataResultType.FULL,
        query_context,
        query_obj,
        False,
    )


def test_get_query_surfaces_rejected_filter_columns() -> None:
    """The QUERY result type must report filters dropped while building the SQL.

    A filter naming a column the dataset does not have is silently discarded
    during query construction. Without this, a caller asking only for the SQL
    (e.g. the MCP get_chart_sql tool, or "View query") receives the unfiltered
    statement with no indication that a filter was dropped.
    """
    from superset.common.query_actions import _get_query
    from superset.models.helpers import QueryStringExtended

    extended = QueryStringExtended(
        applied_template_filters=[],
        applied_filter_columns=["country"],
        rejected_filter_columns=["does_not_exist"],
        labels_expected=[],
        prequeries=[],
        sql="SELECT country FROM sales",
        sql_shifted_temporal_labels=set(),
    )

    mock_query_obj = MagicMock()
    mock_query_obj.to_dict.return_value = {}
    mock_query_obj.applied_time_extras = {}

    with (
        patch.object(query_actions, "_get_datasource") as mock_get_ds,
        patch.object(query_actions, "get_time_filter_status", return_value=([], [])),
    ):
        datasource = MagicMock()
        datasource.query_language = "sql"
        datasource.get_query_str_extended.return_value = extended
        mock_get_ds.return_value = datasource

        result = _get_query(MagicMock(), mock_query_obj, False)

    assert result["query"] == "SELECT country FROM sales;"
    assert result["applied_filters"] == [{"column": "country"}]
    assert [entry["column"] for entry in result["rejected_filters"]] == [
        "does_not_exist"
    ]
    assert result["rejected_filter_columns"] == ["does_not_exist"]


def test_materialized_payload_preserves_datasource_rejection_origin() -> None:
    """Data results retain provenance alongside combined temporal status."""
    query_context = MagicMock()
    query_context.result_type = ChartDataResultType.FULL
    query_obj = MagicMock()
    query_obj.result_type = ChartDataResultType.FULL
    query_obj.applied_time_extras = {}
    payload = {
        "df": None,
        "status": QueryStatus.FAILED,
        "applied_filter_columns": [],
        "rejected_filter_columns": ["__time_col"],
    }

    with (
        patch.object(query_actions, "_get_datasource", return_value=MagicMock()),
        patch.object(
            query_actions,
            "get_time_filter_status",
            return_value=(
                [],
                [{"reason": "not_in_datasource", "column": "__time_col"}],
            ),
        ),
    ):
        result = query_actions._materialize_full_payload(
            query_context, query_obj, payload
        )

    assert result["rejected_filter_columns"] == ["__time_col"]
    assert len(result["rejected_filters"]) == 2


def test_get_query_falls_back_when_datasource_has_no_extended_form() -> None:
    """Datasources without get_query_str_extended keep the plain string path."""
    from superset.common.query_actions import _get_query

    mock_query_obj = MagicMock()
    mock_query_obj.to_dict.return_value = {}

    with patch.object(query_actions, "_get_datasource") as mock_get_ds:
        datasource = MagicMock(spec=["query_language", "get_query_str"])
        datasource.query_language = "sql"
        datasource.get_query_str.return_value = "SELECT 1;"
        mock_get_ds.return_value = datasource

        result = _get_query(MagicMock(), mock_query_obj, False)

    assert result["query"] == "SELECT 1;"
    assert "rejected_filters" not in result


def _materialize_with_filter_metadata(
    filter_metadata: ChartDataFilterMetadata,
    result_type: ChartDataResultType,
) -> dict[str, Any]:
    context = MagicMock()
    context.filter_metadata = filter_metadata
    context.form_data = {"slice_name": "chart"}
    context.get_data.return_value = "a\n1\n"
    query = MagicMock(result_type=result_type)
    payload: dict[str, Any] = {
        "df": pd.DataFrame({"a": [1]}),
        "status": QueryStatus.SUCCESS,
        "applied_filter_columns": ["a"],
        "rejected_filter_columns": [],
    }
    datasource = MagicMock()
    with (
        patch.object(query_actions, "_get_datasource", return_value=datasource),
        patch.object(query_actions, "_detect_currency", return_value=None),
        patch.object(
            query_actions,
            "_filter_status",
            return_value={"applied_filters": [{"column": "a"}]},
        ),
        patch.object(query_actions, "extract_dataframe_dtypes", return_value=[0]),
        patch.object(
            query_actions, "build_filter_rows", return_value=[{"filter": "a"}]
        ) as build_filter_rows,
    ):
        result = query_actions._materialize_full_payload(context, query, payload)
    if filter_metadata == ChartDataFilterMetadata.SEPARATE:
        build_filter_rows.assert_called_once_with(
            query, datasource, [{"column": "a"}], {"slice_name": "chart"}
        )
    else:
        build_filter_rows.assert_not_called()
    return result


@pytest.mark.parametrize(
    "result_type",
    [
        ChartDataResultType.FULL,
        ChartDataResultType.RESULTS,
        ChartDataResultType.POST_PROCESSED,
        ChartDataResultType.DRILL_DETAIL,
    ],
)
def test_materialized_payload_carries_filter_rows_for_exports(
    result_type: ChartDataResultType,
) -> None:
    """Rows are built for every result type and survive the RESULTS trim."""
    result = _materialize_with_filter_metadata(
        ChartDataFilterMetadata.SEPARATE, result_type
    )

    assert result["filter_rows"] == [{"filter": "a"}]


def test_materialized_payload_skips_filter_rows_without_export_option() -> None:
    result = _materialize_with_filter_metadata(
        ChartDataFilterMetadata.NONE, ChartDataResultType.FULL
    )

    assert "filter_rows" not in result


def _filter_query(
    filters: list[dict[str, Any]], raw_clauses: dict[str, str] | None = None
) -> SimpleNamespace:
    return SimpleNamespace(
        filter=filters,
        columns=[],
        time_range=None,
        time_shift=None,
        granularity=None,
        extras={},
        raw_clauses=raw_clauses or {},
        applied_time_extras={},
        from_dttm=None,
        to_dttm=None,
    )


def test_tree_export_lists_the_parent_filters_instead_of_the_parent_ids(
    app_context: None,
) -> None:
    """The filter file lists the chosen filters a Tree export ran in its parents."""
    day = {
        "col": "started_at",
        "op": "TEMPORAL_RANGE",
        "val": "2026-10-13 : 2026-10-20",
    }
    parents = _filter_query(
        [{"col": "channel", "op": "IN", "val": ["Voice"]}, dict(day)],
        raw_clauses={"where": "(duration_ms > 0)"},
    )
    rows = _filter_query([dict(day), {"col": "session_id", "op": "IN", "val": [7, 9]}])
    rows.parent_query_filters = ParentQueryFilters(
        query=cast(QueryObject, parents),
        applied_filter_columns=["channel", "started_at"],
    )
    context = MagicMock(form_data={})
    datasource = MagicMock(verbose_map={"channel": "Channel"})
    datasource.get_dataset_timezone.return_value = None

    with patch("superset.security_manager", new_callable=MagicMock) as manager:
        manager.can_access.return_value = True
        filter_rows = query_actions._build_export_filter_rows(
            context,
            cast(QueryObject, rows),
            datasource,
            [{"column": "started_at"}, {"column": "session_id"}],
        )

    assert filter_rows == [
        FilterRow(
            filter="Channel",
            condition="is one of",
            value="Voice",
            source="Chart filter",
        ),
        FilterRow(
            filter="started_at",
            condition="is within",
            value="2026-10-13 : 2026-10-20 (2026-10-13 to 2026-10-20)",
            source="Chart filter",
        ),
        FilterRow(
            filter="Custom SQL",
            condition="WHERE",
            value="(duration_ms > 0)",
            source="Custom SQL",
        ),
    ]
    # The rows query itself is left as it ran.
    assert rows.filter[1] == {"col": "session_id", "op": "IN", "val": [7, 9]}


@pytest.mark.parametrize(
    "result_type", [ChartDataResultType.FULL, ChartDataResultType.RESULTS]
)
@pytest.mark.parametrize("reported_cache_status", ["HIT", "MISS"])
@pytest.mark.parametrize(
    "values,metric_type,grouped,expected",
    [
        ([None], pa.int64(), False, True),
        ([None], pa.float64(), False, True),
        ([None], pa.decimal128(10, 2), False, True),
        ([None], pa.duration("us"), False, True),
        ([0], pa.int64(), False, False),
        ([None, None], pa.int64(), False, False),
        ([], pa.int64(), False, False),
        ([None], pa.int64(), True, False),
        ([None], pa.string(), False, False),
        ([None], pa.bool_(), False, False),
    ],
)
def test_semantic_null_result_guidance(
    result_type: ChartDataResultType,
    reported_cache_status: str,
    values: list[int | None],
    metric_type: pa.DataType,
    grouped: bool,
    expected: bool,
) -> None:
    """Guidance preserves native values and does not infer source-row absence."""
    from superset.semantic_layers.models import SemanticView

    datasource: SemanticView = SemanticView()
    query: QueryObject = QueryObject(
        metrics=["revenue"],
        columns=["region"] if grouped else [],
        result_type=result_type,
    )
    frame: pd.DataFrame = pd.DataFrame({"revenue": pd.Series(values, dtype=object)})
    context: MagicMock = MagicMock()
    context.get_data.return_value = frame.to_dict(orient="records")
    payload: dict[str, Any] = {
        "df": frame.copy(),
        "status": QueryStatus.SUCCESS,
        "rowcount": len(frame),
        "semantic_cache_status": reported_cache_status,
        "applied_filter_columns": [],
        "rejected_filter_columns": [],
    }
    with (
        patch.object(
            SemanticView,
            "_provider_metrics",
            return_value={
                Metric(id="revenue", name="revenue", type=metric_type, definition="sum")
            },
        ),
        patch.object(query_actions, "_get_datasource", return_value=datasource),
        patch.object(query_actions, "_detect_currency", return_value=None),
        patch.object(query_actions, "_filter_status", return_value={}),
        patch.object(query_actions, "extract_dataframe_dtypes", return_value=[0]),
        patch.object(query_actions, "extract_display_labels", return_value={}),
    ):
        result: dict[str, Any] = query_actions._materialize_full_payload(
            context, query, payload
        )
    assert bool(result.get("warning")) is expected
    if expected:
        assert result["warning"] == "No numeric metric values returned for this range."
    assert result["data"] == frame.to_dict(orient="records")
    assert result["rowcount"] == len(frame)
    assert result["semantic_cache_status"] == reported_cache_status


@pytest.mark.parametrize(
    "case", ["mixed", "timeseries", "unknown", "dataset", "warning"]
)
def test_semantic_null_guidance_boundaries(case: str) -> None:
    """A NULL observation is scoped to declared metrics, not general no-data."""
    from superset.semantic_layers.models import SemanticView

    datasource: SemanticView | MagicMock = (
        SemanticView() if case != "dataset" else MagicMock()
    )
    query: QueryObject = QueryObject(
        metrics=["revenue", "orders"], is_timeseries=case == "timeseries"
    )
    frame: pd.DataFrame = pd.DataFrame(
        {"revenue": [None], "orders": [0 if case == "mixed" else None]}
    )
    context: MagicMock = MagicMock()
    context.get_data.return_value = frame.to_dict(orient="records")
    declared: set[Metric] = {
        Metric(id="revenue", name="revenue", type=pa.float64(), definition="sum"),
        *(
            []
            if case == "unknown"
            else [Metric(id="orders", name="orders", type=pa.int64(), definition="sum")]
        ),
    }
    payload: dict[str, Any] = {
        "df": frame.copy(),
        "status": QueryStatus.SUCCESS,
        "warning": "Existing warning",
        "applied_filter_columns": [],
        "rejected_filter_columns": [],
    }
    discovery: MagicMock
    with (
        patch.object(
            SemanticView, "_provider_metrics", return_value=declared
        ) as discovery,
        patch.object(query_actions, "_get_datasource", return_value=datasource),
        patch.object(query_actions, "_detect_currency", return_value=None),
        patch.object(query_actions, "_filter_status", return_value={}),
        patch.object(query_actions, "extract_dataframe_dtypes", return_value=[0, 0]),
        patch.object(query_actions, "extract_display_labels", return_value={}),
    ):
        result: dict[str, Any] = query_actions._materialize_full_payload(
            context, query, payload
        )
    assert result["warning"] == (
        "Existing warning\nNo numeric metric values returned for this range."
        if case == "warning"
        else "Existing warning"
    )
    assert result["data"] == frame.to_dict(orient="records")
    if case in {"mixed", "timeseries", "dataset"}:
        discovery.assert_not_called()


def test_null_guidance_metadata_fault_does_not_discard_successful_result() -> None:
    """Advisory discovery cannot turn acquired data into a backend failure."""
    from superset.semantic_layers.exceptions import SemanticLayerExecutionError
    from superset.semantic_layers.models import SemanticView

    datasource: SemanticView = SemanticView()
    query: QueryObject = QueryObject(metrics=["revenue"])
    frame: pd.DataFrame = pd.DataFrame({"revenue": [None]})
    with patch.object(
        SemanticView, "_provider_metrics", side_effect=SemanticLayerExecutionError()
    ):
        assert (
            query_actions._semantic_null_metric_warning(datasource, query, frame)
            is None
        )


@pytest.mark.parametrize("reported_cache_status", ["HIT", "MISS"])
@pytest.mark.parametrize("configuration_error", [False, True])
def test_null_guidance_provider_refusal_preserves_successful_payload(
    reported_cache_status: str, configuration_error: bool
) -> None:
    """Advisory metadata refusals retain already-acquired NULL rows."""
    from superset.semantic_layers.models import SemanticView

    datasource: SemanticView = SemanticView()
    provider: MagicMock = MagicMock()
    provider.get_metrics.side_effect = (
        SemanticViewConfigurationError()
        if configuration_error
        else ProviderRequestError(ProviderRequestFailure.UNREACHABLE)
    )
    query: QueryObject = QueryObject(metrics=["revenue"])
    frame: pd.DataFrame = pd.DataFrame({"revenue": [None]})
    context: MagicMock = MagicMock()
    context.get_data.return_value = [{"revenue": None}]
    payload: dict[str, Any] = {
        "df": frame,
        "status": QueryStatus.SUCCESS,
        "rowcount": 1,
        "semantic_cache_status": reported_cache_status,
        "warning": "Existing warning",
        "applied_filter_columns": [],
        "rejected_filter_columns": [],
    }
    with (
        patch.object(
            SemanticView,
            "implementation",
            new_callable=PropertyMock,
            return_value=provider,
        ),
        patch.object(query_actions, "_get_datasource", return_value=datasource),
        patch.object(query_actions, "_detect_currency", return_value=None),
        patch.object(query_actions, "_filter_status", return_value={}),
        patch.object(query_actions, "extract_dataframe_dtypes", return_value=[0]),
        patch.object(query_actions, "extract_display_labels", return_value={}),
    ):
        result: dict[str, Any] = query_actions._materialize_full_payload(
            context, query, payload
        )
    provider.get_metrics.assert_called_once_with()
    assert result["data"] == [{"revenue": None}]
    assert result["rowcount"] == 1
    assert result["status"] == QueryStatus.SUCCESS
    assert result["semantic_cache_status"] == reported_cache_status
    assert result["warning"] == "Existing warning"
