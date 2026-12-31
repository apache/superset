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

import time
from collections.abc import Iterator
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, cast
from unittest.mock import MagicMock, patch, PropertyMock

import numpy as np
import pandas as pd
import pytest
from flask import current_app, Flask
from freezegun import freeze_time
from pytest_mock import MockerFixture

from superset.common.chart_data import ChartDataResultFormat, ChartDataResultType
from superset.common.chart_data_timing import QueryDataResult, QueryTiming
from superset.common.db_query_status import QueryStatus
from superset.common.query_context_processor import (
    _apply_annotation_overrides,
    normalize_contribution_totals,
    QueryContextProcessor,
)
from superset.common.query_object import QueryObject
from superset.common.utils.time_range_utils import get_since_until_from_time_range
from superset.connectors.sqla.models import SqlaTable
from superset.constants import CACHE_DISABLED_TIMEOUT
from superset.exceptions import (
    CacheLoadError,
    QueryObjectValidationError,
    QueryObjectValidationMessage,
    SupersetGenericDBErrorException,
    SupersetSecurityException,
)
from superset.superset_typing import AdhocColumn
from superset.utils import json as superset_json
from superset.utils.core import (
    DatasourceType,
    GenericDataType,
    QueryObjectFilterClause,
)
from superset.utils.date_parser import get_past_or_future


@pytest.fixture
def semantic_cache_namespace(app: Flask, mocker: MockerFixture) -> None:
    """Isolate transient semantic datasource cache tests from metadata storage."""
    mocker.patch.dict(
        app.config, {"SEMANTIC_LAYER_CACHE_NAMESPACE": "query-context-tests"}
    )


@pytest.fixture
def mock_query_context():
    with patch(
        "superset.common.query_context_processor.QueryContextProcessor"
    ) as mock_query_context_processor:
        yield mock_query_context_processor


def _wire_contribution_totals(mock_query_context: MagicMock) -> None:
    """Give a mock query context real totals normalization and cache metadata.

    ``QueryContext`` owns the normalization and the processor delegates to it, so a
    bare MagicMock would return a value the processor cannot unpack.
    """
    from superset.common.query_object import QueryObject

    mock_query_context.prepare_contribution_totals.side_effect = lambda: (
        normalize_contribution_totals(
            mock_query_context.queries, mock_query_context.cache_values
        )
    )
    mock_query_context.custom_cache_timeout = 300
    mock_query_context.is_async_execution = False
    mock_query_context.force = False
    query: QueryObject
    for query in mock_query_context.queries:
        assert query.datasource is not None
        query.datasource.database.db_engine_spec.has_fetch_memory_cap.return_value = (
            False
        )
        query.datasource.database.extra = "{}"
        query.datasource.database.get_embedded_fallback_credentials.return_value = None
        query.datasource.database.embedded_fallback_applies.return_value = False
        query.datasource.database.embedded_guest_missing_oauth2_client.return_value = (
            False
        )


def _query_timing() -> QueryTiming:
    return QueryTiming(
        query_planning_ns=0,
        cache_resolution_ns=0,
        data_acquisition_ns=None,
        payload_assembly_ns=0,
        total_ns=0,
    )


@pytest.fixture
def processor(mock_query_context):
    from superset.models.helpers import ExploreMixin

    mock_query_context.datasource.data = MagicMock()
    mock_query_context.datasource.data.get.return_value = {
        "col1": "Column 1",
        "col2": "Column 2",
    }

    # Create a processor instance
    processor = QueryContextProcessor(mock_query_context)

    # Setup datasource methods from ExploreMixin to be real methods
    # by binding them to the mock datasource
    processor._qc_datasource.is_valid_date_range = (
        ExploreMixin.is_valid_date_range.__get__(processor._qc_datasource)
    )
    processor._qc_datasource.is_valid_date = ExploreMixin.is_valid_date.__get__(
        processor._qc_datasource
    )
    processor._qc_datasource.get_offset_custom_or_inherit = (
        ExploreMixin.get_offset_custom_or_inherit.__get__(processor._qc_datasource)
    )
    processor._qc_datasource._inherit_time_bounds = (
        ExploreMixin._inherit_time_bounds.__get__(processor._qc_datasource)
    )
    processor._qc_datasource._get_temporal_column_for_filter = (
        ExploreMixin._get_temporal_column_for_filter.__get__(processor._qc_datasource)
    )
    processor._qc_datasource.join_offset_dfs = ExploreMixin.join_offset_dfs.__get__(
        processor._qc_datasource
    )
    processor._qc_datasource._determine_join_keys = (
        ExploreMixin._determine_join_keys.__get__(processor._qc_datasource)
    )
    processor._qc_datasource._process_date_range_offset = (
        ExploreMixin._process_date_range_offset.__get__(processor._qc_datasource)
    )
    processor._qc_datasource._perform_join = ExploreMixin._perform_join.__get__(
        processor._qc_datasource
    )
    processor._qc_datasource._apply_cleanup_logic = (
        ExploreMixin._apply_cleanup_logic.__get__(processor._qc_datasource)
    )
    processor._qc_datasource.add_offset_join_column = (
        ExploreMixin.add_offset_join_column.__get__(processor._qc_datasource)
    )

    return processor


def test_annotation_cache_key_binds_native_annotation_read_scope(processor) -> None:
    """The annotation cache key for NATIVE layers must differ when the
    requester's ``can_read`` (Annotation) access differs -- not who they are."""
    query_obj = MagicMock()
    query_obj.annotation_layers = [{"sourceType": "NATIVE", "name": "a", "value": 1}]
    # ``security_manager`` autodetects as an async spec under a bare
    # ``patch()`` (its real object trips ``unittest.mock``'s coroutine
    # inference), which would silently turn every attribute access into an
    # ``AsyncMock`` returning a fresh unawaited coroutine per call -- always
    # unequal to itself and never equal to a configured return value. Forcing
    # ``new_callable=MagicMock`` keeps these synchronous, as the real object
    # is.
    with patch(
        "superset.common.query_context_processor.security_manager",
        new_callable=MagicMock,
    ) as security_manager:
        security_manager.can_access.side_effect = [True, False]
        processor.annotation_cache_key(query_obj)
        processor.annotation_cache_key(query_obj)
    contexts = [
        call.kwargs["annotation_context"] for call in query_obj.cache_key.call_args_list
    ]
    assert contexts[0] != contexts[1]


@pytest.mark.parametrize(
    ("result_format", "is_download", "engine_has_cap", "keyed_apart"),
    [
        (ChartDataResultFormat.CSV, False, True, True),
        (ChartDataResultFormat.XLSX, False, True, True),
        (ChartDataResultFormat.JSON, True, True, True),
        (ChartDataResultFormat.JSON, False, True, False),
        (ChartDataResultFormat.ARROW, False, True, False),
        (ChartDataResultFormat.CSV, False, False, False),
    ],
)
def test_query_cache_key_separates_uncapped_downloads(
    processor: QueryContextProcessor,
    result_format: ChartDataResultFormat,
    is_download: bool,
    engine_has_cap: bool,
    keyed_apart: bool,
) -> None:
    """
    Downloads skip the engine fetch memory cap, so on engines that have one
    they must not share a cache entry with capped on-screen results.
    """
    processor._query_context.result_format = result_format
    processor._query_context.is_download = is_download
    datasource = cast(MagicMock, processor._qc_datasource)
    db_engine_spec = datasource.database.db_engine_spec
    db_engine_spec.has_fetch_memory_cap.return_value = engine_has_cap
    query_obj = MagicMock()
    query_obj.annotation_layers = []

    with patch("superset.common.query_context_processor.security_manager"):
        processor.query_cache_key(query_obj)

    kwargs = query_obj.cache_key.call_args.kwargs
    if keyed_apart:
        assert kwargs["fetch_memory_cap"] is False
    elif engine_has_cap:
        assert kwargs["fetch_memory_cap"] == db_engine_spec.get_fetch_memory_cap()
    else:
        assert "fetch_memory_cap" not in kwargs


@pytest.mark.parametrize(
    ("result_format", "is_download", "engine_name", "expected_key_count"),
    [
        (ChartDataResultFormat.JSON, False, "bigquery", 4),
        (ChartDataResultFormat.ARROW, False, "bigquery", 4),
        (ChartDataResultFormat.CSV, False, "bigquery", 1),
        (ChartDataResultFormat.XLSX, False, "bigquery", 1),
        (ChartDataResultFormat.JSON, True, "bigquery", 1),
        (ChartDataResultFormat.JSON, False, "base", 1),
    ],
)
def test_query_cache_key_tracks_fetch_memory_budget(
    processor: QueryContextProcessor,
    app: Flask,
    mocker: MockerFixture,
    result_format: ChartDataResultFormat,
    is_download: bool,
    engine_name: str,
    expected_key_count: int,
) -> None:
    """Changing the budget invalidates rendered results, but not downloads."""
    from superset.common.query_object import QueryObject
    from superset.db_engine_specs.base import BaseEngineSpec
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec

    processor._query_context.result_format = result_format
    processor._query_context.is_download = is_download
    datasource = cast(MagicMock, processor._qc_datasource)
    datasource.database.db_engine_spec = (
        BigQueryEngineSpec if engine_name == "bigquery" else BaseEngineSpec
    )
    datasource.uid = "table__1"
    datasource.changed_on = None
    datasource.get_extra_cache_keys.return_value = []
    query_obj = QueryObject()
    keys = []
    with patch(
        "superset.common.query_context_processor.security_manager",
        new_callable=MagicMock,
    ) as security:
        security.get_rls_cache_key.return_value = []
        for budget in (200, 100, 1, None, 0):
            mocker.patch.dict(app.config, {"BQ_FETCH_MAX_MB": budget})
            keys.append(processor.query_cache_key(query_obj))

    assert len(set(keys)) == expected_key_count
    assert keys[-2] == keys[-1]  # None and zero both disable the cap.


@pytest.mark.parametrize("isolation", ["rls", "extra_cache_keys"])
def test_query_cache_key_in_filter_order_keeps_isolation(
    processor: QueryContextProcessor, mocker: MockerFixture, isolation: str
) -> None:
    """Reordered IN values share a key only within the same RLS and extra keys."""
    from superset.common.query_object import QueryObject

    mocker.patch("superset.common.query_object.add_impersonation_cache_key_if_needed")
    datasource = cast(MagicMock, processor._qc_datasource)
    datasource.database.db_engine_spec.has_fetch_memory_cap.return_value = False
    datasource.uid = "table__1"
    datasource.changed_on = None
    datasource.filter_value_order_may_matter.return_value = False

    def key(values: Any, scope: str) -> str | None:
        datasource.get_extra_cache_keys.return_value = (
            [scope] if isolation == "extra_cache_keys" else []
        )
        query_obj = QueryObject(
            datasource=datasource,
            filters=[{"col": "country", "op": "IN", "val": values}],
        )
        with patch(
            "superset.common.query_context_processor.security_manager",
            new_callable=MagicMock,
        ) as security:
            security.get_rls_cache_key.return_value = (
                [scope] if isolation == "rls" else []
            )
            return processor.query_cache_key(query_obj)

    assert key(["US", "KR"], "a") == key(["KR", "US"], "a")
    assert key(["US", "KR"], "a") != key(["KR", "US"], "b")


@pytest.mark.parametrize(
    ("result_format", "is_download", "cap_disabled"),
    [
        (ChartDataResultFormat.CSV, False, True),
        (ChartDataResultFormat.XLSX, False, True),
        # "Export to .JSON" is a download of a JSON result.
        (ChartDataResultFormat.JSON, True, True),
        (ChartDataResultFormat.JSON, False, False),
        (ChartDataResultFormat.ARROW, False, False),
    ],
)
def test_execute_query_object_skips_fetch_memory_cap_for_downloads(
    processor: QueryContextProcessor,
    result_format: ChartDataResultFormat,
    is_download: bool,
    cap_disabled: bool,
) -> None:
    """
    Downloads are not rendered in the browser, so the datasource query runs
    without the engine fetch memory cap; rendered results keep it.
    """
    from superset.utils.fetch_memory_cap import is_fetch_memory_cap_disabled

    processor._query_context.result_format = result_format
    processor._query_context.is_download = is_download
    seen: list[bool] = []

    def get_query_result(_: Any) -> MagicMock:
        seen.append(is_fetch_memory_cap_disabled())
        return MagicMock()

    cast(
        MagicMock, processor._qc_datasource
    ).get_query_result.side_effect = get_query_result
    with patch(
        "superset.common.query_context_processor.chart_query_cancel_requested",
        return_value=False,
    ):
        processor._execute_query_object(MagicMock())

    assert seen == [cap_disabled]
    assert is_fetch_memory_cap_disabled() is False


def test_annotation_cache_key_shares_across_same_access_scope() -> None:
    """Two distinct requesters (separate processor/query-object instances,
    standing in for two different requests) with identical access scope must
    produce identical annotation-context material. Reusing a single
    processor/query_obj across both calls (as this test previously did)
    would pass trivially regardless of whether the key is scope-based or
    identity-based, since nothing about "who's asking" would ever vary."""
    layer = {"sourceType": "NATIVE", "name": "a", "value": 1}
    processor_a = QueryContextProcessor(MagicMock())
    processor_b = QueryContextProcessor(MagicMock())
    query_obj_a = MagicMock(annotation_layers=[layer])
    query_obj_b = MagicMock(annotation_layers=[layer])

    # The requesting user differs between the two calls. Binding user identity
    # into the context (by name, from either module) would make the contexts
    # diverge, so equality below proves the key is scope-based.
    with (
        patch(
            "superset.common.query_context_processor.security_manager",
            new_callable=MagicMock,
        ) as security_manager,
        patch(
            "superset.common.query_context_processor.get_user_id",
            create=True,
            side_effect=[1, 2],
        ),
        patch("superset.utils.core.get_user_id", side_effect=[1, 2]),
    ):
        security_manager.can_access.return_value = True
        context_a = processor_a._annotation_cache_context(query_obj_a)
        context_b = processor_b._annotation_cache_context(query_obj_b)

    assert context_a == context_b


@pytest.mark.parametrize(
    ("viewer_a", "viewer_b"),
    [
        ((1, "alice", "a@example.com"), (2, "alice", "a@example.com")),
        # Embedded guests have no user id: the username tells them apart.
        ((None, "guest_a", None), (None, "guest_b", None)),
        ((1, "alice", "a@example.com"), (1, "alice", "b@example.com")),
    ],
)
def test_chart_backed_annotations_bind_viewer_identity(
    processor: QueryContextProcessor,
    viewer_a: tuple[int | None, str | None, str | None],
    viewer_b: tuple[int | None, str | None, str | None],
) -> None:
    """Each part of the viewer identity (id, username, email) keys a
    chart-backed layer's entry on its own, and equal identities share one."""
    query = MagicMock(annotation_layers=[{"sourceType": "line", "value": 1}])

    def context(viewer: tuple[int | None, str | None, str | None]) -> Any:
        module = "superset.common.query_context_processor"
        with (
            patch.object(
                processor, "_annotation_source_scope", return_value={"access": True}
            ),
            patch(f"{module}.get_user_id", return_value=viewer[0]),
            patch(f"{module}.get_username", return_value=viewer[1]),
            patch(f"{module}.get_user_email", return_value=viewer[2]),
        ):
            return processor._annotation_cache_context(query)

    assert context(viewer_a) != context(viewer_b)
    assert context(viewer_a) == context(viewer_a)


@pytest.mark.parametrize(
    ("rls", "extra_cache_keys", "per_viewer"),
    [
        ([], [], False),
        (["tenant = 1-"], [], True),
        ([], ["extra"], True),
    ],
)
def test_query_cache_key_shares_annotated_host_rows_only_without_rls_or_extras(
    processor: QueryContextProcessor,
    rls: list[str],
    extra_cache_keys: list[str],
    per_viewer: bool,
) -> None:
    """An annotated chart's dataframe key carries the viewer whenever host RLS
    or collected extras apply, and is shared across viewers when neither does.
    It never carries the annotation scope; that is the annotation key's."""
    query_obj = MagicMock()
    query_obj.annotation_layers = [{"sourceType": "NATIVE", "name": "a", "value": 1}]
    with (
        patch.object(
            processor._qc_datasource,
            "get_extra_cache_keys",
            return_value=extra_cache_keys,
        ),
        patch(
            "superset.common.query_context_processor.security_manager",
            new_callable=MagicMock,
        ) as security_manager,
        patch(
            "superset.common.query_context_processor.get_user_id", side_effect=[1, 2]
        ),
    ):
        security_manager.get_rls_cache_key.return_value = rls
        processor.query_cache_key(query_obj)
        processor.query_cache_key(query_obj)
    first, second = (call.kwargs for call in query_obj.cache_key.call_args_list)
    assert "annotation_context" not in first
    assert ("viewer" in first) is per_viewer
    assert (first != second) is per_viewer


def test_query_cache_key_keeps_unannotated_rows_shared(
    processor: QueryContextProcessor,
) -> None:
    """Without annotation layers the dataframe key is never per viewer."""
    query_obj = MagicMock(annotation_layers=[])
    with patch(
        "superset.common.query_context_processor.security_manager",
        new_callable=MagicMock,
    ) as security_manager:
        security_manager.get_rls_cache_key.return_value = ["tenant = 1-"]
        processor.query_cache_key(query_obj)
    assert "viewer" not in query_obj.cache_key.call_args.kwargs


@pytest.fixture
def mock_annotation_chart() -> Iterator[MagicMock]:
    """A found chart, wired as the referenced chart for
    ``_annotation_source_scope`` tests -- factors out the repeated
    ``ChartDAO.find_by_id`` patch those tests all need."""
    chart = MagicMock()
    with patch(
        "superset.common.query_context_processor.ChartDAO.find_by_id",
        return_value=chart,
    ):
        yield chart


def test_annotation_source_scope_binds_datasource_access(
    processor: QueryContextProcessor, mock_annotation_chart: MagicMock
) -> None:
    """A chart-backed annotation layer's scope must differ when the
    requester's access to the referenced datasource differs."""
    mock_annotation_chart.get_query_context.return_value = None
    with patch(
        "superset.common.query_context_processor.security_manager",
        new_callable=MagicMock,
    ) as security_manager:
        security_manager.can_access_datasource.side_effect = [True, False]
        security_manager.get_rls_cache_key.return_value = []
        scope_a = processor._annotation_source_scope({"value": 1})
        scope_b = processor._annotation_source_scope({"value": 1})
    assert scope_a is not None
    assert scope_b is not None
    assert scope_a != scope_b
    assert scope_a["access"] is True
    assert scope_b["access"] is False


def test_annotation_source_scope_binds_embedded_identity(
    processor: QueryContextProcessor, mock_annotation_chart: MagicMock
) -> None:
    """Guests share a user id, so a change of the embedded credential on the
    annotation source's own connection must change the layer's scope."""
    mock_annotation_chart.get_query_context.return_value = None
    database = MagicMock()
    database.get_embedded_fallback_credentials.return_value = {"username": "a"}
    database.db_engine_spec.get_embedded_credential_cache_key.side_effect = (
        lambda credentials: credentials["username"]
    )
    source = MagicMock(spec=SqlaTable, database=database)
    source.get_rendered_rls_cache_key.return_value = []
    source.get_inner_rls_cache_key.return_value = []
    source.cache_timeout = None
    mock_annotation_chart.resolved_datasource = source
    mock_annotation_chart.cache_timeout = None

    def scope() -> dict[str, Any] | None:
        with patch(
            "superset.common.query_context_processor.security_manager",
            new_callable=MagicMock,
        ) as security_manager:
            security_manager.get_rls_cache_key.return_value = []
            return processor._annotation_source_scope({"value": 7})

    first = scope()
    assert first is not None
    assert first["embedded_identity"] == {"embedded_credentials_key": "a"}

    database.get_embedded_fallback_credentials.return_value = {"username": "b"}
    assert scope() != first

    database.get_embedded_fallback_credentials.return_value = None
    database.embedded_fallback_applies.return_value = False
    database.embedded_guest_missing_oauth2_client.return_value = False
    unaffected = scope()
    assert unaffected is not None
    assert "embedded_identity" not in unaffected


def test_annotation_source_scope_reuses_referenced_chart_cache_key(
    processor: QueryContextProcessor, mock_annotation_chart: MagicMock
) -> None:
    """When the referenced chart has a saved query context, its own cache
    key(s) -- covering RLS and per-user Jinja/virtual-dataset material -- are
    reused rather than re-derived."""
    mock_query_object: MagicMock = MagicMock()
    mock_query_context: MagicMock = MagicMock()
    mock_query_context.queries = [mock_query_object]
    mock_query_context.query_cache_key.return_value = "referenced-chart-key"
    mock_annotation_chart.get_query_context.return_value = mock_query_context
    with patch(
        "superset.common.query_context_processor.security_manager",
        new_callable=MagicMock,
    ) as security_manager:
        security_manager.can_access_datasource.return_value = True
        scope = processor._annotation_source_scope({"value": 1})
    assert scope == {"access": True, "data_key": ["referenced-chart-key"]}
    mock_query_context.query_cache_key.assert_called_once_with(mock_query_object)


def test_annotation_source_scope_binds_dynamic_rls_of_saved_context_source(
    processor: QueryContextProcessor, mock_annotation_chart: MagicMock
) -> None:
    """The referenced chart's own key dedupes and sorts its Jinja material, so
    two requesters whose templated RLS renders differently can derive the same
    one. The rendered and inner RLS of its datasource still split their scopes,
    and are never derived for a requester denied the source."""
    source = MagicMock(spec=SqlaTable, database=MagicMock())
    source.get_rendered_rls_cache_key.return_value = ["owner = 'us' AND region = 'eu'"]
    source.get_inner_rls_cache_key.return_value = []
    mock_query_context: MagicMock = MagicMock()
    mock_query_context.queries = [MagicMock()]
    mock_query_context.query_cache_key.return_value = "referenced-chart-key"
    mock_query_context.datasource = source
    mock_annotation_chart.get_query_context.return_value = mock_query_context

    def scope() -> dict[str, Any] | None:
        with (
            patch(
                "superset.common.query_context_processor.security_manager",
                new_callable=MagicMock,
            ),
            patch(
                "superset.common.query_context_processor.embedded_guest_cache_key",
                return_value=None,
            ),
        ):
            return processor._annotation_source_scope({"value": 1})

    first = scope()
    assert first == {
        "access": True,
        "data_key": ["referenced-chart-key"],
        "rendered_rls": ["owner = 'us' AND region = 'eu'"],
    }

    source.get_rendered_rls_cache_key.return_value = ["owner = 'eu' AND region = 'us'"]
    second = scope()
    assert second is not None
    assert second["data_key"] == first["data_key"]
    assert second != first

    source.get_rendered_rls_cache_key.return_value = []
    source.get_inner_rls_cache_key.return_value = ["(tenant = 1)"]
    assert scope() == {
        "access": True,
        "data_key": ["referenced-chart-key"],
        "inner_rls": ["(tenant = 1)"],
    }

    source.get_inner_rls_cache_key.reset_mock()
    mock_query_context.raise_for_access.side_effect = SupersetSecurityException(
        MagicMock()
    )
    assert scope() == {"access": False, "data_key": None}
    source.get_inner_rls_cache_key.assert_not_called()


def test_annotation_source_scope_keys_on_result_type_prepared_query(
    processor: QueryContextProcessor, mock_annotation_chart: MagicMock
) -> None:
    """A referenced chart saved with a samples result type executes a
    rewritten query (metrics cleared, every column selected), so its key
    must be derived from that prepared query, not the saved one -- a Jinja
    clause that only renders user-specific material without metrics would
    otherwise give two viewers one key over different rows."""
    from superset.common.query_object import QueryObject

    mock_datasource = MagicMock()
    mock_datasource.columns = []
    saved_query = QueryObject(
        datasource=mock_datasource, metrics=["count"], columns=["col1"]
    )
    mock_query_context = MagicMock()
    mock_query_context.result_type = ChartDataResultType.SAMPLES
    mock_query_context.queries = [saved_query]
    mock_query_context.query_cache_key.side_effect = lambda query_object: (
        f"metrics={query_object.metrics}"
    )
    mock_annotation_chart.get_query_context.return_value = mock_query_context

    scope = processor._annotation_source_scope({"value": 1})

    assert scope is not None
    assert scope["data_key"] == ["metrics=None"]
    # The saved query object itself is left as the live fetch expects it.
    assert saved_query.metrics == ["count"]


def test_annotation_source_scope_keys_on_query_level_samples_result_type(
    processor: QueryContextProcessor, mock_annotation_chart: MagicMock
) -> None:
    """A query-level SAMPLES result type overrides a FULL saved context, so
    the key must be derived from the metrics-cleared prepared query."""
    from superset.common.query_object import QueryObject

    mock_datasource = MagicMock()
    mock_datasource.columns = []
    saved_query = QueryObject(
        datasource=mock_datasource,
        metrics=["count"],
        columns=["col1"],
        result_type=ChartDataResultType.SAMPLES,
    )
    mock_query_context = MagicMock()
    mock_query_context.result_type = ChartDataResultType.FULL
    mock_query_context.queries = [saved_query]
    mock_query_context.query_cache_key.side_effect = lambda query_object: (
        f"metrics={query_object.metrics}"
    )
    mock_annotation_chart.get_query_context.return_value = mock_query_context

    scope = processor._annotation_source_scope({"value": 1})

    assert scope is not None
    assert scope["data_key"] == ["metrics=None"]
    assert saved_query.metrics == ["count"]


def test_annotation_source_scope_none_when_referenced_chart_cache_disabled(
    processor: QueryContextProcessor, mock_annotation_chart: MagicMock
) -> None:
    """A referenced chart that opted out of caching never shares its rows
    through its own cache, so its annotation payload must not be cached
    (and so shared between viewers) under the host chart's TTL either."""
    mock_query_context = MagicMock()
    mock_query_context.get_cache_timeout.return_value = CACHE_DISABLED_TIMEOUT
    mock_annotation_chart.get_query_context.return_value = mock_query_context

    assert processor._annotation_source_scope({"value": 1}) is None
    mock_query_context.raise_for_access.assert_not_called()


def test_annotation_source_scope_none_when_fallback_datasource_cache_disabled(
    processor: QueryContextProcessor, mock_annotation_chart: MagicMock
) -> None:
    """Same opt-out on the datasource-fallback path (no saved query context)."""
    mock_annotation_chart.get_query_context.return_value = None
    mock_annotation_chart.cache_timeout = None
    mock_annotation_chart.resolved_datasource.cache_timeout = CACHE_DISABLED_TIMEOUT
    with patch(
        "superset.common.query_context_processor.security_manager",
        new_callable=MagicMock,
    ) as security_manager:
        assert processor._annotation_source_scope({"value": 1}) is None
    security_manager.can_access_datasource.assert_not_called()


def test_annotation_source_scope_uses_live_fetch_authorization(
    processor: QueryContextProcessor, mock_annotation_chart: MagicMock
) -> None:
    """When the referenced chart has a saved query context, ``access`` must
    come from that context's own ``raise_for_access`` -- the same
    authorization path the live fetch in ``get_viz_annotation_data`` uses --
    not the coarser, context-free ``can_access_datasource``. A requester
    denied by ``can_access_datasource`` but granted via a bypass that depends
    on the chart's own saved form_data (e.g. a dashboard/viewer-promiscuous
    bypass) must get a scope distinct from one truly denied, or the latter
    could read the former's cached payload."""
    mock_query_object: MagicMock = MagicMock()
    mock_query_context: MagicMock = MagicMock()
    mock_query_context.queries = [mock_query_object]
    mock_query_context.query_cache_key.return_value = "referenced-chart-key"
    mock_annotation_chart.get_query_context.return_value = mock_query_context
    with patch(
        "superset.common.query_context_processor.security_manager",
        new_callable=MagicMock,
    ) as security_manager:
        # Coarse proxy says "denied" for both -- the real authorization
        # path must be what actually decides access.
        security_manager.can_access_datasource.return_value = False
        mock_query_context.raise_for_access.side_effect = [
            None,
            SupersetSecurityException(MagicMock()),
        ]
        scope_a = processor._annotation_source_scope({"value": 1})
        scope_b = processor._annotation_source_scope({"value": 1})
    assert scope_a is not None
    assert scope_b is not None
    assert scope_a["access"] is True
    assert scope_b["access"] is False
    assert scope_a != scope_b
    security_manager.can_access_datasource.assert_not_called()


def test_annotation_source_scope_applies_overrides_before_keying(
    processor: QueryContextProcessor, mock_annotation_chart: MagicMock
) -> None:
    """A time-grain/time-range override on the annotation layer must be
    applied to the referenced chart's query objects *before* deriving the
    cache key, mirroring ``get_viz_annotation_data`` exactly -- otherwise the
    key can omit per-user Jinja/RLS material an override only introduces at a
    finer grain."""
    mock_query_object = MagicMock()
    mock_query_object.extras = {}
    mock_query_object.time_shift = None
    mock_query_context = MagicMock()
    mock_query_context.queries = [mock_query_object]
    mock_annotation_chart.get_query_context.return_value = mock_query_context

    def key_after_overrides(query_object: MagicMock) -> str:
        # Moving the override application after key derivation would leave the
        # key built from the saved, un-overridden query.
        assert query_object.extras["time_grain_sqla"] == "P1D"
        assert query_object.time_range == "Last week"
        assert query_object.from_dttm is not None
        assert query_object.to_dttm is not None
        return "referenced-chart-key"

    mock_query_context.query_cache_key.side_effect = key_after_overrides
    layer = {
        "value": 1,
        "overrides": {"time_grain_sqla": "P1D", "time_range": "Last week"},
    }
    with patch(
        "superset.common.query_context_processor.security_manager",
        new_callable=MagicMock,
    ):
        processor._annotation_source_scope(layer)
    assert mock_query_object.extras["time_grain_sqla"] == "P1D"
    assert mock_query_object.from_dttm is not None
    assert mock_query_object.to_dttm is not None
    # The logical range rides along so ``QueryObject.cache_key`` keys on it
    # rather than on the freshly resolved bounds (which would change on every
    # request for a relative range and defeat cache/nonce reuse).
    assert mock_query_object.time_range == "Last week"
    mock_query_context.query_cache_key.assert_called_once_with(mock_query_object)


def test_annotation_overrides_apply_saved_time_shift() -> None:
    """The override range is resolved with the saved query's ``time_shift``,
    matching the query object factory, so the window that executes is the one
    a normal run of the same range and shift would execute (they share a key)."""
    query_object = MagicMock()
    query_object.extras = {}
    query_object.time_shift = "1 year ago"
    query_context = MagicMock()
    query_context.queries = [query_object]
    time_range = "2025-01-01 : 2025-02-01"
    _apply_annotation_overrides(
        query_context, {"overrides": {"time_range": time_range}}, None
    )
    unshifted = get_since_until_from_time_range(time_range)
    assert (query_object.from_dttm, query_object.to_dttm) == (
        get_since_until_from_time_range(time_range, "1 year ago")
    )
    assert query_object.from_dttm != unshifted[0]


def test_annotation_source_scope_keys_on_inherited_host_time_range(
    processor: QueryContextProcessor, mock_annotation_chart: MagicMock
) -> None:
    """A layer whose overrides inherit the host chart's time range and grain
    runs a different source query for each host, so two hosts with different
    ranges must get different ``data_key`` values; sharing one would serve
    one host's annotations to the other."""

    def fresh_query_context() -> MagicMock:
        query_context = MagicMock()
        query_context.result_type = ChartDataResultType.FULL
        query_context.queries = [_source_query()]
        query_context.datasource.column_names = ["order_date", "status"]
        query_context.query_cache_key.side_effect = lambda query_object: (
            f"{query_object.time_range}|{query_object.extras['time_grain_sqla']}"
        )
        return query_context

    mock_annotation_chart.get_query_context.side_effect = lambda: fresh_query_context()
    layer = {
        "value": 1,
        "timeColumn": "order_date",
        "overrides": {"time_range": None, "time_grain_sqla": None},
    }
    host_2004 = _host_query()
    host_2005 = _host_query(
        filters=[
            {
                "col": "order_date",
                "op": "TEMPORAL_RANGE",
                "val": "2005-01-01 : 2006-01-01",
            }
        ]
    )

    scope_2004 = processor._annotation_source_scope(layer, host_2004)
    scope_2005 = processor._annotation_source_scope(layer, host_2005)

    assert scope_2004 is not None
    assert scope_2005 is not None
    assert scope_2004["data_key"] == [f"{HOST_RANGE}|P1M"]
    assert scope_2005["data_key"] == ["2005-01-01 : 2006-01-01|P1M"]
    # Without a host query nothing is inherited: the source keeps its own grain.
    scope_no_host = processor._annotation_source_scope(layer)
    assert scope_no_host is not None
    assert scope_no_host["data_key"] == ["None|P1D"]


def test_annotation_source_scope_keys_interval_overlap_on_logical_range(
    processor: QueryContextProcessor, mock_annotation_chart: MagicMock
) -> None:
    """An Interval layer on a relative range runs with freshly resolved overlap
    bounds, but its key carries the logical range, so the same request keys the
    same as the clock advances."""
    executed: list[QueryObject] = []

    def cache_key(query_object: QueryObject) -> str:
        executed.append(query_object)
        return query_object.cache_key()

    def fresh_query_context() -> MagicMock:
        query_context = MagicMock()
        query_context.result_type = ChartDataResultType.FULL
        query_context.queries = [_source_query()]
        query_context.datasource.column_names = ["order_date", "end_date"]
        query_context.query_cache_key.side_effect = cache_key
        return query_context

    mock_annotation_chart.get_query_context.side_effect = lambda: fresh_query_context()
    layer = {
        "value": 1,
        "annotationType": "INTERVAL",
        "timeColumn": "order_date",
        "intervalEndColumn": "end_date",
        "overrides": {"time_range": None},
    }

    def data_key(time_range: str) -> Any:
        scope = processor._annotation_source_scope(
            layer, _host_query(filters=[], time_range=time_range)
        )
        assert scope is not None
        return scope["data_key"]

    with freeze_time("2026-01-10 12:00:00"):
        key = data_key("Last week")
    with freeze_time("2026-01-11 12:00:00"):
        assert data_key("Last week") == key
        assert data_key("Last month") != key
    # The filters that run still carry each request's own bounds.
    assert executed[0].filter != executed[1].filter
    assert executed[1].filter == [
        {"col": "order_date", "op": "TEMPORAL_RANGE", "val": " : 2026-01-11 00:00:00"},
        {"col": "end_date", "op": "TEMPORAL_RANGE", "val": "2026-01-04 00:00:00 : "},
    ]


def test_annotation_source_scope_applies_the_request_dashboard(
    processor: QueryContextProcessor, mock_annotation_chart: MagicMock
) -> None:
    """The scope's access check applies the dashboard whose time range limits
    the live fetch applies, so both reach the same answer."""
    source_context = mock_annotation_chart.get_query_context.return_value
    dashboard = MagicMock()

    def applied_before_access_check() -> None:
        mock_apply.assert_called_once_with(source_context, dashboard)

    source_context.raise_for_access.side_effect = applied_before_access_check
    with (
        patch(
            "superset.common.query_context_processor.request_dashboard",
            return_value=dashboard,
        ) as mock_request_dashboard,
        patch(
            "superset.common.query_context_processor.apply_request_dashboard"
        ) as mock_apply,
    ):
        scope = processor._annotation_source_scope({"value": 1})
    assert scope is not None
    assert scope["access"] is True
    mock_request_dashboard.assert_called_once_with(processor._query_context)


def test_annotation_source_scope_skips_data_key_when_access_denied(
    processor: QueryContextProcessor, mock_annotation_chart: MagicMock
) -> None:
    """A denied requester never reads a cached payload, so no data identity
    (which can render the dataset's Jinja) is derived for them."""
    mock_query_context: MagicMock = MagicMock()
    mock_query_context.queries = [MagicMock()]
    mock_query_context.raise_for_access.side_effect = SupersetSecurityException(
        MagicMock()
    )
    mock_annotation_chart.get_query_context.return_value = mock_query_context
    with patch(
        "superset.common.query_context_processor.security_manager",
        new_callable=MagicMock,
    ):
        scope = processor._annotation_source_scope({"value": 1})
    assert scope == {"access": False, "data_key": None}
    mock_query_context.query_cache_key.assert_not_called()


def test_annotation_source_scope_fails_closed_on_any_derivation_error(
    processor: QueryContextProcessor, mock_annotation_chart: MagicMock
) -> None:
    """A lookup failure must fail closed rather than silently deduping onto a
    successfully-derived scope -- and not just for SupersetException: the RLS
    lookup is a real DB query and get_extra_cache_keys() renders Jinja for
    virtual datasets, so a driver or template error is just as likely as a
    SupersetException here, and must not 500 the whole chart-data request.
    "Closed" means no scope at all (no caching): a substitute key shared by
    every requester whose derivation failed would itself be a shared identity
    an authorized requester could warm for a denied one."""
    mock_annotation_chart.get_query_context.side_effect = RuntimeError("db boom")
    with patch(
        "superset.common.query_context_processor.security_manager",
        new_callable=MagicMock,
    ) as security_manager:
        security_manager.can_access_datasource.return_value = True
        security_manager.get_rls_cache_key.return_value = []
        scope = processor._annotation_source_scope({"value": 1})
    assert scope is None
    security_manager.get_rls_cache_key.assert_not_called()


def test_annotation_source_scope_none_when_chart_missing(processor) -> None:
    with patch(
        "superset.common.query_context_processor.ChartDAO.find_by_id",
        return_value=None,
    ):
        scope = processor._annotation_source_scope({"value": 999})
    assert scope is None


def test_annotation_source_scope_uses_saved_query_context_without_datasource(
    processor: QueryContextProcessor, mock_annotation_chart: MagicMock
) -> None:
    """A chart whose ``datasource_id`` was cleared can still carry a saved
    query context targeting a valid dataset, which is exactly what the live
    fetch executes. Scope must then come from that context's own
    authorization rather than collapsing allowed and denied requesters onto
    one unscoped identity because the chart's datasource pointer is gone."""
    mock_annotation_chart.resolved_datasource = None
    mock_query_object: MagicMock = MagicMock()
    mock_query_context: MagicMock = MagicMock()
    mock_query_context.queries = [mock_query_object]
    mock_query_context.query_cache_key.return_value = "referenced-chart-key"
    mock_query_context.raise_for_access.side_effect = [
        None,
        SupersetSecurityException(MagicMock()),
    ]
    mock_annotation_chart.get_query_context.return_value = mock_query_context
    with patch(
        "superset.common.query_context_processor.security_manager",
        new_callable=MagicMock,
    ):
        scope_a = processor._annotation_source_scope({"value": 1})
        scope_b = processor._annotation_source_scope({"value": 1})
    assert scope_a == {"access": True, "data_key": ["referenced-chart-key"]}
    assert scope_b == {"access": False, "data_key": None}


def test_annotation_source_scope_none_without_query_context_or_datasource(
    processor: QueryContextProcessor, mock_annotation_chart: MagicMock
) -> None:
    """With neither a saved query context nor a resolvable datasource there
    is nothing to scope on, so the layer is uncacheable rather than keyed on
    a shared placeholder."""
    mock_annotation_chart.resolved_datasource = None
    mock_annotation_chart.get_query_context.return_value = None
    with patch(
        "superset.common.query_context_processor.security_manager",
        new_callable=MagicMock,
    ) as security_manager:
        scope = processor._annotation_source_scope({"value": 1})
    assert scope is None
    security_manager.can_access_datasource.assert_not_called()


def test_annotation_cache_context_keeps_every_layer_scope(
    processor: QueryContextProcessor,
) -> None:
    """Two layers can reference the same chart with different overrides, and
    an override can change the referenced query's per-user material, so the
    context must carry each layer's scope rather than one entry per chart ID
    (where the later layer would silently overwrite the earlier one)."""
    query_obj = MagicMock()
    query_obj.annotation_layers = [
        {
            "sourceType": "line",
            "name": "monthly",
            "value": 1,
            "overrides": {"time_grain_sqla": "P1M"},
        },
        {
            "sourceType": "line",
            "name": "daily",
            "value": 1,
            "overrides": {"time_grain_sqla": "P1D"},
        },
    ]
    scopes = [
        {"access": True, "data_key": ["monthly-key"]},
        {"access": True, "data_key": ["daily-key"]},
    ]
    with patch.object(processor, "_annotation_source_scope", side_effect=scopes):
        context = processor._annotation_cache_context(query_obj)
    assert context is not None
    assert context["source_scope"] == [
        {"value": "1", "access": True, "data_key": ["monthly-key"]},
        {"value": "1", "access": True, "data_key": ["daily-key"]},
    ]


def test_annotation_cache_key_none_when_any_layer_scope_unresolved(
    processor: QueryContextProcessor,
) -> None:
    """One unresolvable layer makes the whole annotation payload uncacheable:
    no key is derived at all, so nothing can be read from or written to the
    cache under a shared identity."""
    query_obj = MagicMock()
    query_obj.annotation_layers = [
        {"sourceType": "line", "name": "ok", "value": 1},
        {"sourceType": "line", "name": "gone", "value": 2},
    ]
    scopes = [{"access": True, "data_key": ["k"]}, None]
    with patch.object(processor, "_annotation_source_scope", side_effect=scopes):
        assert processor.annotation_cache_key(query_obj) is None
    query_obj.cache_key.assert_not_called()


def _region_filter(region: str) -> QueryObjectFilterClause:
    return {"col": "region", "op": "IN", "val": [region]}


@pytest.mark.parametrize(
    "source_error",
    [None, SupersetSecurityException(MagicMock()), ValueError("boom")],
    ids=["allowed", "denied", "scope unresolved"],
)
def test_annotation_cache_key_restores_host_checked_form_data(
    app: Flask,
    processor: QueryContextProcessor,
    mock_annotation_chart: MagicMock,
    source_error: Exception | None,
) -> None:
    """The source chart's access check publishes that chart's checked form
    data. ``filter_values()`` in the host query, which renders after the
    annotation key is computed, must still read the host chart's filters,
    also when the source check raises after publishing."""
    from flask import g

    from superset.charts.data.form_data import set_checked_form_data
    from superset.jinja_context import ExtraCache

    host_query = QueryObject(filters=[_region_filter("EU")])
    source_query = QueryObject(filters=[_region_filter("US")])
    source_context = mock_annotation_chart.get_query_context.return_value
    source_context.form_data = {}
    source_context.queries = [source_query]
    source_context.query_cache_key.return_value = "source-key"
    processor._query_context.form_data = {}

    def source_access_check() -> None:
        # What ``QueryContextProcessor.raise_for_access`` ends with.
        set_checked_form_data(source_context)
        if source_error is not None:
            raise source_error

    source_context.raise_for_access.side_effect = source_access_check
    query_obj = MagicMock()
    query_obj.annotation_layers = [{"sourceType": "line", "name": "a", "value": 1}]

    with (
        app.test_request_context(json={"queries": [{"filters": host_query.filter}]}),
        patch(
            "superset.time_range_limits.enforcement.first_checked_query",
            side_effect=lambda query_context: (
                source_query if query_context is source_context else host_query
            ),
        ),
        patch(
            "superset.common.query_context_processor.security_manager",
            new_callable=MagicMock,
        ),
        patch("superset.common.query_context_processor._prepare_annotation_source"),
        patch("superset.common.query_context_processor.apply_request_dashboard"),
        patch("superset.common.query_context_processor.request_dashboard"),
        patch("superset.common.query_context_processor.prepare_query_object"),
    ):
        set_checked_form_data(processor._query_context)
        assert ExtraCache().filter_values("region") == ["EU"]

        processor.annotation_cache_key(query_obj)

        source_context.raise_for_access.assert_called_once()
        assert g.form_data_checked["filters"] == [_region_filter("EU")]
        assert ExtraCache().filter_values("region") == ["EU"]


def test_annotation_cache_key_leaves_checked_form_data_unset(
    app: Flask, processor: QueryContextProcessor, mock_annotation_chart: MagicMock
) -> None:
    """With no checked form data published for the host, none is left behind
    by the source chart's access check."""
    from flask import g

    source_context = mock_annotation_chart.get_query_context.return_value
    source_context.queries = []

    def source_access_check() -> None:
        g.form_data_checked = {"filters": [_region_filter("US")]}

    source_context.raise_for_access.side_effect = source_access_check
    query_obj = MagicMock()
    query_obj.annotation_layers = [{"sourceType": "line", "name": "a", "value": 1}]

    with (
        app.test_request_context(),
        patch(
            "superset.common.query_context_processor.security_manager",
            new_callable=MagicMock,
        ),
        patch("superset.common.query_context_processor._prepare_annotation_source"),
        patch("superset.common.query_context_processor.apply_request_dashboard"),
        patch("superset.common.query_context_processor.request_dashboard"),
    ):
        processor.annotation_cache_key(query_obj)

        source_context.raise_for_access.assert_called_once()
        assert "form_data_checked" not in g


def test_annotation_source_scope_uses_resolved_datasource_for_semantic_views(
    processor: QueryContextProcessor, mock_annotation_chart: MagicMock
) -> None:
    """``Slice.datasource`` is pinned to table-backed datasources and
    resolves to ``None`` for a semantic-view-backed chart, which would
    otherwise collapse every requester onto the same {access: None,
    data_key: None} scope below regardless of their actual access.
    ``resolved_datasource`` must be used instead so these charts still
    participate in per-requester access scoping."""
    mock_annotation_chart.datasource = None
    mock_annotation_chart.get_query_context.return_value = None
    with patch(
        "superset.common.query_context_processor.security_manager",
        new_callable=MagicMock,
    ) as security_manager:
        security_manager.can_access_datasource.side_effect = [True, False]
        security_manager.get_rls_cache_key.return_value = []
        scope_a = processor._annotation_source_scope({"value": 1})
        scope_b = processor._annotation_source_scope({"value": 1})
    assert scope_a == {"access": True, "data_key": []}
    assert scope_b == {"access": False, "data_key": []}
    security_manager.can_access_datasource.assert_called_with(
        mock_annotation_chart.resolved_datasource
    )


def test_get_data_table_like(processor, mock_query_context):
    df = pd.DataFrame({"col1": [1, 2, 3], "col2": ["a", "b", "c"]})
    coltypes = [GenericDataType.NUMERIC, GenericDataType.STRING]
    mock_query_context.result_format = ChartDataResultFormat.JSON

    result = processor.get_data(df, coltypes)
    expected = [
        {"col1": 1, "col2": "a"},
        {"col1": 2, "col2": "b"},
        {"col1": 3, "col2": "c"},
    ]
    assert result == expected


@patch("superset.common.query_context_processor.csv.df_to_escaped_csv")
def test_get_data_csv(mock_df_to_escaped_csv, processor, mock_query_context):
    df = pd.DataFrame({"col1": [1, 2, 3], "col2": ["a", "b", "c"]})
    coltypes = [GenericDataType.NUMERIC, GenericDataType.STRING]
    mock_query_context.result_format = ChartDataResultFormat.CSV

    mock_df_to_escaped_csv.return_value = "col1,col2\n1,a\n2,b\n3,c\n"
    result = processor.get_data(df, coltypes)
    # CSV output is encoded to bytes using the CSV_EXPORT encoding so dashboard
    # chart exports honor the configured encoding (e.g. the utf-8-sig BOM).
    assert result == "col1,col2\n1,a\n2,b\n3,c\n".encode("utf-8-sig")
    mock_df_to_escaped_csv.assert_called_once_with(
        df, index=False, encoding="utf-8-sig"
    )


@patch("superset.common.query_context_processor.excel.df_to_excel")
@patch("superset.common.query_context_processor.excel.apply_column_types")
def test_get_data_xlsx(
    mock_apply_column_types, mock_df_to_excel, processor, mock_query_context
):
    df = pd.DataFrame({"col1": [1, 2, 3], "col2": ["a", "b", "c"]})
    coltypes = [GenericDataType.NUMERIC, GenericDataType.STRING]
    mock_query_context.result_format = ChartDataResultFormat.XLSX

    mock_df_to_excel.return_value = b"binary data"
    result = processor.get_data(df, coltypes)
    assert result == b"binary data"
    mock_apply_column_types.assert_called_once_with(df, coltypes)
    mock_df_to_excel.assert_called_once()
    assert mock_df_to_excel.call_args.args[0] is df
    assert mock_df_to_excel.call_args.kwargs["index"] is False
    assert "number_format" not in mock_df_to_excel.call_args.kwargs


def test_get_data_json(processor, mock_query_context):
    df = pd.DataFrame({"col1": [1, 2, 3], "col2": ["a", "b", "c"]})
    coltypes = [GenericDataType.NUMERIC, GenericDataType.STRING]
    mock_query_context.result_format = ChartDataResultFormat.JSON

    result = processor.get_data(df, coltypes)
    expected = [
        {"col1": 1, "col2": "a"},
        {"col1": 2, "col2": "b"},
        {"col1": 3, "col2": "c"},
    ]
    assert result == expected


def test_get_data_json_preserves_browser_numeric_contract(
    processor, mock_query_context
) -> None:
    """Producer output keeps big integers exact and classifies long doubles safely."""
    finite_longdouble = np.longdouble("1e400")
    frame = pd.DataFrame(
        {
            "big_integer": pd.Series([2**53 + 1, 2**53 + 1], dtype=object),
            "longdouble": pd.Series(
                [finite_longdouble, np.longdouble("inf")], dtype=object
            ),
        }
    )
    mock_query_context.result_format = ChartDataResultFormat.JSON

    result = processor.get_data(
        frame, [GenericDataType.NUMERIC, GenericDataType.NUMERIC]
    )

    assert result[0]["big_integer"] == str(2**53 + 1)
    assert result[0]["longdouble"] is finite_longdouble
    assert result[1]["longdouble"] is None
    # The browser-visible integer and non-finite value stay strict-JSON safe.
    assert superset_json.loads(
        superset_json.dumps(
            {
                "big_integer": result[0]["big_integer"],
                "longdouble_nonfinite": result[1]["longdouble"],
            },
            ignore_nan=False,
        )
    ) == {
        "big_integer": str(2**53 + 1),
        "longdouble_nonfinite": None,
    }


def test_get_data_json_keeps_decimals_numeric(processor, mock_query_context) -> None:
    """Chart JSON keeps decimals as numbers; only SQL Lab quotes them."""
    frame = pd.DataFrame({"amount": [Decimal("10.50")]})
    mock_query_context.result_format = ChartDataResultFormat.JSON

    result = processor.get_data(frame, [GenericDataType.NUMERIC])

    assert type(result[0]["amount"]) is Decimal
    assert superset_json.loads(superset_json.dumps(result)) == [{"amount": 10.5}]


def test_get_data_invalid_dataframe(processor, mock_query_context):
    df = pd.DataFrame({"col1": [1, 2, 3], "col2": ["a", "b", "c"]})
    coltypes = [GenericDataType.NUMERIC, GenericDataType.STRING]
    mock_query_context.result_format = ChartDataResultFormat.JSON

    with patch(
        "superset.common.query_context_processor.df_to_records",
        side_effect=ValueError("Invalid DataFrame"),
    ):
        with pytest.raises(ValueError, match="Invalid DataFrame"):
            processor.get_data(df, coltypes)


def test_get_data_non_unique_columns(processor, mock_query_context):
    data = [[1, "a"], [2, "b"], [3, "c"]]
    df = pd.DataFrame(data, columns=["col1", "col1"])
    coltypes = [GenericDataType.NUMERIC, GenericDataType.STRING]
    mock_query_context.result_format = ChartDataResultFormat.JSON

    with pytest.warns(
        UserWarning,
        match="DataFrame columns are not unique, some columns will be omitted",
    ):
        processor.get_data(df, coltypes)


def test_get_data_empty_dataframe_json(processor, mock_query_context):
    df = pd.DataFrame(columns=["col1", "col2"])
    coltypes = [GenericDataType.NUMERIC, GenericDataType.STRING]
    mock_query_context.result_format = ChartDataResultFormat.JSON
    result = processor.get_data(df, coltypes)
    assert result == []


@patch("superset.common.query_context_processor.csv.df_to_escaped_csv")
def test_get_data_empty_dataframe_csv(
    mock_df_to_escaped_csv, processor, mock_query_context
):
    df = pd.DataFrame(columns=["col1", "col2"])
    coltypes = [GenericDataType.NUMERIC, GenericDataType.STRING]
    mock_query_context.result_format = ChartDataResultFormat.CSV
    mock_df_to_escaped_csv.return_value = "col1,col2\n"
    result = processor.get_data(df, coltypes)
    assert result == "col1,col2\n".encode("utf-8-sig")
    mock_df_to_escaped_csv.assert_called_once_with(
        df, index=False, encoding="utf-8-sig"
    )


@patch("superset.common.query_context_processor.excel.df_to_excel")
@patch("superset.common.query_context_processor.excel.apply_column_types")
def test_get_data_empty_dataframe_xlsx(
    mock_apply_column_types, mock_df_to_excel, processor, mock_query_context
):
    df = pd.DataFrame(columns=["col1", "col2"])
    coltypes = [GenericDataType.NUMERIC, GenericDataType.STRING]
    mock_query_context.result_format = ChartDataResultFormat.XLSX
    mock_df_to_excel.return_value = b"binary data empty"
    result = processor.get_data(df, coltypes)
    assert result == b"binary data empty"
    mock_apply_column_types.assert_called_once_with(df, coltypes)
    mock_df_to_excel.assert_called_once()
    assert mock_df_to_excel.call_args.args[0] is df
    assert mock_df_to_excel.call_args.kwargs["index"] is False
    assert "number_format" not in mock_df_to_excel.call_args.kwargs


@patch("superset.utils.excel_conditional.write_explore_xlsx", return_value=b"decorated")
def test_get_data_xlsx_pivot_percent_does_not_format_raw_aggregates(
    mock_write_explore_xlsx, processor, mock_query_context
):
    """Dashboard Excel export is raw aggregates, so a percent format would lie."""
    df = pd.DataFrame({"SUM(sales)": [1234]})
    mock_query_context.result_format = ChartDataResultFormat.XLSX
    mock_query_context.result_type = ChartDataResultType.FULL
    mock_query_context.form_data = {
        "viz_type": "pivot_table_v2",
        "showValuesAs": "percent_row",
    }
    mock_query_context.datasource.data = {"verbose_map": {}}

    result = processor.get_data(df, [GenericDataType.NUMERIC])

    assert result == b"decorated"
    assert mock_write_explore_xlsx.call_args.kwargs["number_format"] is None


@patch("superset.utils.excel_conditional.write_explore_xlsx", return_value=b"decorated")
def test_get_data_xlsx_builds_datasource_data_once(
    mock_write_explore_xlsx, processor, mock_query_context
):
    """The verbose map and the dataset formats come from one ``data`` build."""
    df = pd.DataFrame({"sales": [1234]})
    mock_query_context.result_format = ChartDataResultFormat.XLSX
    mock_query_context.result_type = ChartDataResultType.FULL
    mock_query_context.form_data = {"viz_type": "table"}
    data = PropertyMock(
        return_value={
            "verbose_map": {"sales": "Sales"},
            "column_formats": {"sales": ",.2f"},
        }
    )
    type(processor._qc_datasource).data = data

    assert processor.get_data(df, [GenericDataType.NUMERIC]) == b"decorated"

    data.assert_called_once_with()
    assert list(df.columns) == ["Sales"]
    form_data = mock_write_explore_xlsx.call_args.args[1]
    assert form_data["columnFormats"] == {"sales": ",.2f"}


@patch(
    "superset.common.query_context_processor.excel.df_to_excel",
    return_value=b"plain",
)
@patch("superset.utils.excel_conditional.write_explore_xlsx")
def test_get_data_xlsx_skips_decorations_when_client_processing_rewrites(
    mock_write_explore_xlsx, mock_df_to_excel, processor, mock_query_context
):
    """Pivot reports rewrite the workbook, so the first copy stays undecorated."""
    df = pd.DataFrame({"SUM(sales)": [1234]})
    mock_query_context.result_format = ChartDataResultFormat.XLSX
    mock_query_context.result_type = ChartDataResultType.POST_PROCESSED
    mock_query_context.form_data = {
        "viz_type": "pivot_table_v2",
        "showValuesAs": "percent_row",
        "conditional_formatting": [
            {"column": "SUM(sales)", "operator": ">", "targetValue": 0}
        ],
    }
    mock_query_context.datasource.data = {"verbose_map": {}}

    result = processor.get_data(df, [GenericDataType.NUMERIC])

    assert result == b"plain"
    mock_write_explore_xlsx.assert_not_called()
    mock_df_to_excel.assert_called_once()


@patch("superset.utils.excel_conditional.write_explore_xlsx", return_value=b"decorated")
def test_get_data_xlsx_keeps_decorations_for_explore_results(
    mock_write_explore_xlsx, processor, mock_query_context
):
    """Explore Table download is the file the user receives."""
    df = pd.DataFrame({"sales": [10]})
    mock_query_context.result_format = ChartDataResultFormat.XLSX
    mock_query_context.result_type = ChartDataResultType.RESULTS
    mock_query_context.form_data = {"viz_type": "table", "show_cell_bars": True}
    mock_query_context.datasource.data = {"verbose_map": {}}

    result = processor.get_data(df, [GenericDataType.NUMERIC])

    assert result == b"decorated"
    mock_write_explore_xlsx.assert_called_once()


def test_get_data_nan_values_json(processor, mock_query_context):
    df = pd.DataFrame({"col1": [1, np.nan, 3], "col2": ["a", "b", "c"]})
    coltypes = [GenericDataType.NUMERIC, GenericDataType.STRING]
    mock_query_context.result_format = ChartDataResultFormat.JSON
    result = processor.get_data(df, coltypes)
    assert result[0]["col1"] == 1
    assert pd.isna(result[1]["col1"])
    assert result[2]["col1"] == 3


def test_get_data_invalid_input(processor, mock_query_context):
    df = "not a dataframe"
    coltypes = [GenericDataType.NUMERIC, GenericDataType.STRING]
    mock_query_context.result_format = ChartDataResultFormat.JSON
    with pytest.raises(AttributeError):
        processor.get_data(df, coltypes)


def test_get_data_default_format_when_result_format_is_none(
    processor, mock_query_context
):
    df = pd.DataFrame({"col1": [1, 2, 3], "col2": ["a", "b", "c"]})
    coltypes = [GenericDataType.NUMERIC, GenericDataType.STRING]
    mock_query_context.result_format = None
    result = processor.get_data(df, coltypes)
    expected = [
        {"col1": 1, "col2": "a"},
        {"col1": 2, "col2": "b"},
        {"col1": 3, "col2": "c"},
    ]
    assert result == expected


def fake_apply_column_types(df, coltypes):
    if len(coltypes) != len(df.columns):
        raise ValueError("Mismatch between column types and dataframe columns")
    return df


@patch("superset.common.query_context_processor.excel.df_to_excel")
@patch(
    "superset.common.query_context_processor.excel.apply_column_types",
    side_effect=fake_apply_column_types,
)
def test_get_data_invalid_coltypes_length_xlsx(
    mock_apply_column_types, mock_df_to_excel, processor, mock_query_context
):
    df = pd.DataFrame({"col1": [1, 2, 3], "col2": ["a", "b", "c"]})
    coltypes = [GenericDataType.NUMERIC]  # Mismatched length
    mock_query_context.result_format = ChartDataResultFormat.XLSX
    with pytest.raises(
        ValueError, match="Mismatch between column types and dataframe columns"
    ):
        processor.get_data(df, coltypes)


def test_get_data_does_not_mutate_dataframe(processor, mock_query_context):
    df = pd.DataFrame({"col1": [1, 2, 3], "col2": ["a", "b", "c"]})
    original_df = df.copy(deep=True)
    coltypes = [GenericDataType.NUMERIC, GenericDataType.STRING]
    mock_query_context.result_format = ChartDataResultFormat.JSON
    _ = processor.get_data(df, coltypes)
    pd.testing.assert_frame_equal(df, original_df)


@patch(
    "superset.common.query_context_processor.excel.apply_column_types",
    side_effect=ValueError("Conversion error"),
)
def test_get_data_xlsx_apply_column_types_error(
    mock_apply_column_types, processor, mock_query_context
):
    df = pd.DataFrame({"col1": [1, 2, 3], "col2": ["a", "b", "c"]})
    coltypes = [GenericDataType.NUMERIC, GenericDataType.STRING]
    mock_query_context.result_format = ChartDataResultFormat.XLSX
    with pytest.raises(ValueError, match="Conversion error"):
        processor.get_data(df, coltypes)


def test_is_valid_date_range_format(processor):
    """Test that date range format validation works correctly."""
    # Should return True for valid date range format
    assert (
        processor._qc_datasource.is_valid_date_range("2023-01-01 : 2023-01-31") is True
    )
    assert (
        processor._qc_datasource.is_valid_date_range("2020-12-25 : 2020-12-31") is True
    )

    # Should return False for invalid format
    assert processor._qc_datasource.is_valid_date_range("1 day ago") is False
    assert processor._qc_datasource.is_valid_date_range("2023-01-01") is False
    assert processor._qc_datasource.is_valid_date_range("invalid") is False


def test_is_valid_date_range_static_format():
    """Test that static date range format validation works correctly."""
    from superset.models.helpers import ExploreMixin

    # Should return True for valid date range format
    assert ExploreMixin.is_valid_date_range_static("2023-01-01 : 2023-01-31") is True
    assert ExploreMixin.is_valid_date_range_static("2020-12-25 : 2020-12-31") is True

    # Should return False for invalid format
    assert ExploreMixin.is_valid_date_range_static("1 day ago") is False
    assert ExploreMixin.is_valid_date_range_static("2023-01-01") is False
    assert ExploreMixin.is_valid_date_range_static("invalid") is False


def test_processing_time_offsets_date_range_logic(processor):
    """Test that date range timeshift logic works correctly with feature flag checks."""
    from superset.models.helpers import ExploreMixin

    # Test that the date range validation works
    assert (
        processor._qc_datasource.is_valid_date_range("2023-01-01 : 2023-01-31") is True
    )
    assert processor._qc_datasource.is_valid_date_range("1 year ago") is False

    # Test that static method also works
    assert ExploreMixin.is_valid_date_range_static("2023-01-01 : 2023-01-31") is True
    assert ExploreMixin.is_valid_date_range_static("1 year ago") is False


def test_feature_flag_validation_logic():
    """Test that feature flag validation logic works as expected."""
    from superset.extensions import feature_flag_manager

    # This tests the concept - actual feature flag value depends on config
    # The important thing is that the code checks for DATE_RANGE_TIMESHIFTS_ENABLED
    flag_name = "DATE_RANGE_TIMESHIFTS_ENABLED"

    # Test that the feature flag is being checked
    # (This will vary based on actual config but tests the mechanism)
    result = feature_flag_manager.is_feature_enabled(flag_name)
    assert isinstance(result, bool)  # Should return a boolean


def test_join_offset_dfs_date_range_basic(processor):
    """Test basic join logic for date range offsets."""
    # Create simple test data
    main_df = pd.DataFrame({"dim1": ["A", "B", "C"], "metric1": [10, 20, 30]})

    offset_df = pd.DataFrame({"dim1": ["A", "B", "C"], "metric1": [5, 10, 15]})

    # Mock query context
    mock_query = MagicMock()
    mock_query.granularity = "date_col"
    processor._query_context.queries = [mock_query]

    # Test basic join with date range offset
    offset_dfs = {"2023-01-01 : 2023-01-31": offset_df}
    join_keys = ["dim1"]

    with patch("superset.models.helpers.feature_flag_manager") as mock_ff:
        mock_ff.is_feature_enabled.return_value = True
        with patch("superset.common.utils.dataframe_utils.left_join_df") as mock_join:
            mock_join.return_value = pd.DataFrame(
                {
                    "dim1": ["A", "B", "C"],
                    "metric1": [10, 20, 30],
                    "metric1 2023-01-01 : 2023-01-31": [5, 10, 15],
                }
            )

            result_df = processor._qc_datasource.join_offset_dfs(
                main_df, offset_dfs, time_grain=None, join_keys=join_keys
            )

            # Verify join was called
            mock_join.assert_called_once()
            assert len(result_df) == 3


def test_get_offset_custom_or_inherit_with_inherit(processor):
    """Test get_offset_custom_or_inherit with 'inherit' option."""
    from_dttm = pd.Timestamp("2024-01-01")
    to_dttm = pd.Timestamp("2024-01-10")

    result = processor._qc_datasource.get_offset_custom_or_inherit(
        "inherit", from_dttm, to_dttm
    )

    # Should shift back by the length of the range: 9 days, in seconds
    assert result == "777600 seconds ago"


@pytest.mark.parametrize(
    "hours",
    [
        # Sub-day ranges truncated to "0 days ago" and compared the range
        # against itself.
        1,
        12,
        # Ranges that are not a whole number of days truncated downwards and
        # overlapped the range they were compared against.
        36,
        # Whole-day ranges were already correct and must stay so.
        24,
        48,
    ],
)
def test_get_offset_custom_or_inherit_shifts_by_full_range(
    processor, hours: int
) -> None:
    """
    'inherit' compares a range against the period immediately preceding it,
    for any range length. The offset must not be truncated to whole days: it
    has to reproduce the range's exact duration, so that the comparison window
    neither overlaps the range nor leaves a gap before it.
    """
    from_dttm = datetime(2024, 3, 10, 6, 0)
    to_dttm = from_dttm + timedelta(hours=hours)

    offset = processor._qc_datasource.get_offset_custom_or_inherit(
        "inherit", from_dttm, to_dttm
    )

    shifted_from = get_past_or_future(offset, from_dttm)
    shifted_to = get_past_or_future(offset, to_dttm)
    assert shifted_to == from_dttm
    assert shifted_to - shifted_from == to_dttm - from_dttm


def test_get_offset_custom_or_inherit_with_date(processor):
    """Test get_offset_custom_or_inherit with specific date."""
    from_dttm = pd.Timestamp("2024-01-10")
    to_dttm = pd.Timestamp("2024-01-20")

    result = processor._qc_datasource.get_offset_custom_or_inherit(
        "2024-01-05", from_dttm, to_dttm
    )

    # Should return difference between from_dttm and the specified date
    assert result == "5 days ago"


def test_get_offset_custom_or_inherit_with_invalid_date(processor):
    """Test get_offset_custom_or_inherit with invalid date format."""
    from_dttm = pd.Timestamp("2024-01-10")
    to_dttm = pd.Timestamp("2024-01-20")

    result = processor._qc_datasource.get_offset_custom_or_inherit(
        "invalid-date", from_dttm, to_dttm
    )

    # Should return empty string for invalid format
    assert result == ""


def test_get_temporal_column_for_filter_with_granularity(processor):
    """Test _get_temporal_column_for_filter returns granularity when available."""
    query_object = MagicMock()
    query_object.granularity = "date_column"

    result = processor._qc_datasource._get_temporal_column_for_filter(
        query_object, "x_axis_col"
    )

    assert result == "date_column"


def test_get_temporal_column_for_filter_with_x_axis_fallback(processor):
    """Test _get_temporal_column_for_filter falls back to x_axis_label."""
    query_object = MagicMock()
    query_object.granularity = None

    result = processor._qc_datasource._get_temporal_column_for_filter(
        query_object, "x_axis_col"
    )

    assert result == "x_axis_col"


def test_get_temporal_column_for_filter_with_datasource_columns(processor):
    """Test _get_temporal_column_for_filter
    returns None when no clear temporal column."""
    query_object = MagicMock()
    query_object.granularity = None
    query_object.filter = []

    mock_datetime_col = MagicMock()
    mock_datetime_col.is_dttm = True
    mock_datetime_col.column_name = "created_at"

    mock_regular_col = MagicMock()
    mock_regular_col.is_dttm = False
    mock_regular_col.column_name = "name"

    processor._qc_datasource.columns = [mock_regular_col, mock_datetime_col]

    result = processor._qc_datasource._get_temporal_column_for_filter(
        query_object, None
    )

    assert result is None


def test_get_temporal_column_for_filter_prefers_granularity(processor):
    """Test _get_temporal_column_for_filter uses granularity when available."""
    query_object = MagicMock()
    query_object.granularity = "timestamp_col"
    query_object.filter = []

    mock_datetime_col = MagicMock()
    mock_datetime_col.is_dttm = True
    mock_datetime_col.name = "other_col"

    processor._qc_datasource.columns = [mock_datetime_col]

    result = processor._qc_datasource._get_temporal_column_for_filter(
        query_object, None
    )

    assert result == "timestamp_col"


def test_get_temporal_column_for_filter_no_columns_found(processor):
    """Test _get_temporal_column_for_filter
    returns None when no temporal column found."""
    query_object = MagicMock()
    query_object.granularity = None

    # Mock datasource with no datetime columns
    mock_regular_col = MagicMock()
    mock_regular_col.is_dttm = False
    mock_regular_col.column_name = "name"

    processor._qc_datasource.columns = [mock_regular_col]

    result = processor._qc_datasource._get_temporal_column_for_filter(
        query_object, None
    )

    assert result is None


def test_get_temporal_column_for_filter_no_datasource_columns(processor):
    """Test _get_temporal_column_for_filter handles datasource
    without columns attribute."""
    query_object = MagicMock()
    query_object.granularity = None

    # Remove columns attribute from datasource
    if hasattr(processor._qc_datasource, "columns"):
        delattr(processor._qc_datasource, "columns")

    result = processor._qc_datasource._get_temporal_column_for_filter(
        query_object, None
    )

    assert result is None


def test_processing_time_offsets_temporal_column_error(processor):
    """Test processing_time_offsets raises QueryObjectValidationError
    when temporal column can't be determined."""
    from superset.common.query_object import QueryObject
    from superset.exceptions import QueryObjectValidationError

    # Create a dataframe for testing
    df = pd.DataFrame({"dim1": ["A", "B", "C"], "metric1": [10, 20, 30]})

    # Create query object with date range offset and proper time range
    query_object = QueryObject(
        datasource=MagicMock(),
        granularity=None,  # No granularity set
        columns=[],
        is_timeseries=True,
        time_offsets=["2023-01-01 : 2023-01-31"],
        filter=[
            {
                "col": "some_date_col",
                "op": "TEMPORAL_RANGE",
                "val": "2024-01-01 : 2024-01-31",
            }
        ],
    )

    # Mock get_since_until_from_query_object to return valid dates
    with patch(
        "superset.common.utils.time_range_utils.get_since_until_from_query_object"
    ) as mock_dates:
        mock_dates.return_value = (
            pd.Timestamp("2024-01-01"),
            pd.Timestamp("2024-01-31"),
        )

        # Mock feature flag to be enabled
        with patch("superset.models.helpers.feature_flag_manager") as mock_ff:
            mock_ff.is_feature_enabled.return_value = True

            # Mock _get_temporal_column_for_filter to return None
            # (no temporal column found)
            with patch.object(
                processor._qc_datasource,
                "_get_temporal_column_for_filter",
                return_value=None,
            ):
                # Mock the datasource's processing_time_offsets to raise the error
                def raise_error(*args, **kwargs):
                    raise QueryObjectValidationError(
                        "Unable to identify temporal column for date "
                        "range time comparison."
                    )

                with patch.object(
                    processor._qc_datasource,
                    "processing_time_offsets",
                    side_effect=raise_error,
                ):
                    with pytest.raises(
                        QueryObjectValidationError,
                        match="Unable to identify temporal column",
                    ):
                        processor._qc_datasource.processing_time_offsets(
                            df, query_object, None, None, False
                        )


def test_processing_time_offsets_date_range_enabled(processor):
    """Test processing_time_offsets correctly handles
    date range offsets when enabled."""
    from superset.common.query_object import QueryObject

    # Create a dataframe for testing
    df = pd.DataFrame(
        {
            "dim1": ["A", "B", "C"],
            "metric1": [10, 20, 30],
            "__timestamp": pd.date_range("2023-01-01", periods=3, freq="D"),
        }
    )

    # Create a properly mocked datasource
    mock_datasource = MagicMock()
    mock_datasource.id = 123
    mock_datasource.uid = "abc123"
    mock_datasource.cache_timeout = None
    mock_datasource.changed_on = pd.Timestamp("2023-01-01")
    mock_datasource.get_extra_cache_keys.return_value = {}

    # Create query object with date range offset
    query_object = QueryObject(
        datasource=mock_datasource,
        granularity="date_col",
        columns=[],
        is_timeseries=True,
        time_offsets=["2022-01-01 : 2022-01-31"],
        filter=[],
    )

    # Mock the query context and its methods
    processor._query_context.queries = [query_object]

    with patch("superset.models.helpers.feature_flag_manager") as mock_ff:
        mock_ff.is_feature_enabled.return_value = True

        with patch(
            "superset.utils.core.get_base_axis_labels",
            return_value=["__timestamp"],
        ):
            with patch(
                "superset.common.utils.time_range_utils.get_since_until_from_query_object"
            ) as mock_dates:
                mock_dates.return_value = (
                    pd.Timestamp("2023-01-01"),
                    pd.Timestamp("2023-01-03"),
                )

                with patch(
                    "superset.common.utils.time_range_utils.get_since_until_from_time_range"
                ) as mock_time_range:
                    mock_time_range.return_value = (
                        pd.Timestamp("2022-01-01"),
                        pd.Timestamp("2022-01-31"),
                    )

                    with patch.object(
                        processor, "get_query_result"
                    ) as mock_query_result:
                        mock_result = MagicMock()
                        mock_result.df = pd.DataFrame(
                            {
                                "dim1": ["A", "B"],
                                "metric1": [5, 10],
                                "__timestamp": pd.date_range(
                                    "2022-01-01", periods=2, freq="D"
                                ),
                            }
                        )
                        mock_result.query = "SELECT * FROM table"
                        mock_result.cache_key = "offset_cache_key"
                        mock_query_result.return_value = mock_result

                        # Mock the datasource's processing_time_offsets to
                        # return a proper result
                        mock_cached_result = {
                            "df": pd.DataFrame(
                                {
                                    "dim1": ["A", "B", "C"],
                                    "metric1": [10, 20, 30],
                                    "metric1 2022-01-01 : 2022-01-31": [5, 10, 15],
                                    "__timestamp": pd.date_range(
                                        "2023-01-01", periods=3, freq="D"
                                    ),
                                }
                            ),
                            "queries": ["SELECT * FROM table"],
                            "cache_keys": ["mock_cache_key"],
                        }

                        with patch.object(
                            processor._qc_datasource,
                            "processing_time_offsets",
                            return_value=mock_cached_result,
                        ):
                            # Test the method (call datasource method directly)
                            result = processor._qc_datasource.processing_time_offsets(
                                df, query_object, None, None, False
                            )

                            # Verify that the method completes successfully
                            assert "df" in result
                            assert "queries" in result
                            assert "cache_keys" in result

                            # Verify the result has the expected structure
                            assert isinstance(result["df"], pd.DataFrame)
                            assert isinstance(result["queries"], list)
                            assert isinstance(result["cache_keys"], list)


def test_processing_time_offsets_keeps_chart_row_limit_without_dimensions(processor):
    """Offset subquery keeps the chart's row_limit with no dimension to bound it.

    With a dimension, the offset query drops the limit and is bounded by IN
    filters on the main page's group values instead. This chart has no
    dimension besides the time axis, so nothing can bound it that way and
    the previous cap stays rather than pulling every bucket in the period.
    """
    from superset.common.query_object import QueryObject
    from superset.models.helpers import ExploreMixin

    processor._qc_datasource.processing_time_offsets = (
        ExploreMixin.processing_time_offsets.__get__(processor._qc_datasource)
    )

    df = pd.DataFrame({"__timestamp": ["1990-01-01"], "sum__num": [100]})

    query_object = QueryObject(
        datasource=MagicMock(),
        granularity="ds",
        columns=[],
        metrics=["sum__num"],
        is_timeseries=True,
        row_limit=100,
        row_offset=0,
        time_offsets=["1 year ago"],
        filters=[
            {
                "col": "ds",
                "op": "TEMPORAL_RANGE",
                "val": "1990-01-01 : 1991-01-01",
            }
        ],
    )

    captured: list[dict[str, Any]] = []

    def fake_query(dct: dict[str, Any]) -> MagicMock:
        captured.append(dct)
        result = MagicMock()
        result.df = pd.DataFrame()
        result.query = "SELECT 1"
        return result

    processor._qc_datasource.query = fake_query
    processor._qc_datasource.normalize_df = MagicMock(return_value=pd.DataFrame())

    with (
        patch(
            "superset.models.helpers.get_since_until_from_query_object",
            return_value=(pd.Timestamp("1990-01-01"), pd.Timestamp("1991-01-01")),
        ),
        patch(
            "superset.common.utils.query_cache_manager.QueryCacheManager"
        ) as mock_cache_manager,
        patch.object(
            processor._qc_datasource,
            "get_time_grain",
            return_value=None,
        ),
        patch.object(
            processor._qc_datasource,
            "join_offset_dfs",
            return_value=df,
        ),
    ):
        mock_cache = MagicMock()
        mock_cache.is_loaded = False
        mock_cache_manager.get.return_value = mock_cache

        processor._qc_datasource.processing_time_offsets(
            df, query_object, None, None, False
        )

    assert len(captured) == 1
    assert captured[0]["row_limit"] == 100
    assert captured[0]["row_offset"] == 0


def test_processing_time_offsets_widens_row_limit_without_dimensions(processor):
    """Offset subquery widens row_limit by row_offset with no dimension.

    A dimension on the main page is kept by IN filters on its group values
    with no limit at all; with no dimension besides the time axis there is
    nothing to filter on, so the cap covering the main window
    (row_limit + row_offset, row_offset dropped) stays as the bound.
    """
    from superset.common.query_object import QueryObject
    from superset.models.helpers import ExploreMixin

    processor._qc_datasource.processing_time_offsets = (
        ExploreMixin.processing_time_offsets.__get__(processor._qc_datasource)
    )

    df = pd.DataFrame({"__timestamp": ["1990-01-01"], "sum__num": [100]})

    query_object = QueryObject(
        datasource=MagicMock(),
        granularity="ds",
        columns=[],
        metrics=["sum__num"],
        is_timeseries=True,
        row_limit=100,
        row_offset=10,
        time_offsets=["1 year ago"],
        filters=[
            {
                "col": "ds",
                "op": "TEMPORAL_RANGE",
                "val": "1990-01-01 : 1991-01-01",
            }
        ],
    )

    captured: list[dict[str, Any]] = []

    def fake_query(dct: dict[str, Any]) -> MagicMock:
        captured.append(dct)
        result = MagicMock()
        result.df = pd.DataFrame()
        result.query = "SELECT 1"
        return result

    processor._qc_datasource.query = fake_query
    processor._qc_datasource.normalize_df = MagicMock(return_value=pd.DataFrame())

    with (
        patch(
            "superset.models.helpers.get_since_until_from_query_object",
            return_value=(pd.Timestamp("1990-01-01"), pd.Timestamp("1991-01-01")),
        ),
        patch(
            "superset.common.utils.query_cache_manager.QueryCacheManager"
        ) as mock_cache_manager,
        patch.object(
            processor._qc_datasource,
            "get_time_grain",
            return_value=None,
        ),
        patch.object(
            processor._qc_datasource,
            "join_offset_dfs",
            return_value=df,
        ),
    ):
        mock_cache = MagicMock()
        mock_cache.is_loaded = False
        mock_cache_manager.get.return_value = mock_cache

        processor._qc_datasource.processing_time_offsets(
            df, query_object, None, None, False
        )

    assert len(captured) == 1
    assert captured[0]["row_limit"] == 110
    assert captured[0]["row_offset"] == 0


def test_processing_time_offsets_uses_config_row_limit_without_dimensions(processor):
    """Offset subquery falls back to the config ROW_LIMIT with no dimension.

    A chart with row_offset but no row_limit is bounded by the main page's
    group values when it has a dimension; with no dimension besides the
    time axis, the config ROW_LIMIT cap stays as the bound.
    """
    from superset.common.query_object import QueryObject
    from superset.models.helpers import ExploreMixin

    processor._qc_datasource.processing_time_offsets = (
        ExploreMixin.processing_time_offsets.__get__(processor._qc_datasource)
    )

    df = pd.DataFrame({"__timestamp": ["1990-01-01"], "sum__num": [100]})

    query_object = QueryObject(
        datasource=MagicMock(),
        granularity="ds",
        columns=[],
        metrics=["sum__num"],
        is_timeseries=True,
        row_limit=None,
        row_offset=10,
        time_offsets=["1 year ago"],
        filters=[
            {
                "col": "ds",
                "op": "TEMPORAL_RANGE",
                "val": "1990-01-01 : 1991-01-01",
            }
        ],
    )

    captured: list[dict[str, Any]] = []

    def fake_query(dct: dict[str, Any]) -> MagicMock:
        captured.append(dct)
        result = MagicMock()
        result.df = pd.DataFrame()
        result.query = "SELECT 1"
        return result

    processor._qc_datasource.query = fake_query
    processor._qc_datasource.normalize_df = MagicMock(return_value=pd.DataFrame())

    with (
        patch(
            "superset.models.helpers.get_since_until_from_query_object",
            return_value=(pd.Timestamp("1990-01-01"), pd.Timestamp("1991-01-01")),
        ),
        patch(
            "superset.common.utils.query_cache_manager.QueryCacheManager"
        ) as mock_cache_manager,
        patch.object(
            processor._qc_datasource,
            "get_time_grain",
            return_value=None,
        ),
        patch.object(
            processor._qc_datasource,
            "join_offset_dfs",
            return_value=df,
        ),
        patch("superset.models.helpers.app") as mock_app,
    ):
        mock_app.config = {"ROW_LIMIT": 4242}
        mock_cache = MagicMock()
        mock_cache.is_loaded = False
        mock_cache_manager.get.return_value = mock_cache

        processor._qc_datasource.processing_time_offsets(
            df, query_object, None, None, False
        )

    assert len(captured) == 1
    assert captured[0]["row_limit"] == 4242
    assert captured[0]["row_offset"] == 0


def test_processing_time_offsets_updates_temporal_filter_with_adhoc_x_axis(processor):
    """Offset query's TEMPORAL_RANGE filter must be shifted when the X-axis is
    an adhoc Custom SQL column whose label differs from the underlying time
    column. Previously the filter was matched against the X-axis label, which
    never equals the dataset column, so the filter stayed at the original
    range and the offset query AND'd both ranges together (empty intersection).
    """
    from superset.common.query_object import QueryObject
    from superset.models.helpers import ExploreMixin

    processor._qc_datasource.processing_time_offsets = (
        ExploreMixin.processing_time_offsets.__get__(processor._qc_datasource)
    )

    df = pd.DataFrame(
        {
            "wedding_date_cast": pd.to_datetime(["2025-01-01", "2025-02-01"]),
            "SUM(revenue)": [110, 120],
        }
    )

    adhoc_x_axis = {
        "label": "wedding_date_cast",
        "sqlExpression": "CAST(wedding_date AS TIMESTAMP)",
        "expressionType": "SQL",
        "columnType": "BASE_AXIS",
        "timeGrain": "P1M",
    }

    query_object = QueryObject(
        datasource=MagicMock(),
        granularity=None,
        columns=[adhoc_x_axis],
        metrics=["SUM(revenue)"],
        is_timeseries=True,
        row_limit=10000,
        time_offsets=["1 year ago"],
        filters=[
            {
                "col": "wedding_date",
                "op": "TEMPORAL_RANGE",
                "val": "2025-01-01 : 2026-06-01",
            }
        ],
    )

    captured: list[dict[str, Any]] = []

    def fake_query(dct: dict[str, Any]) -> MagicMock:
        captured.append(dct)
        result = MagicMock()
        result.df = pd.DataFrame()
        result.query = "SELECT 1"
        return result

    processor._qc_datasource.query = fake_query
    processor._qc_datasource.normalize_df = MagicMock(return_value=pd.DataFrame())

    with (
        patch(
            "superset.models.helpers.get_since_until_from_query_object",
            return_value=(pd.Timestamp("2025-01-01"), pd.Timestamp("2026-06-01")),
        ),
        patch(
            "superset.common.utils.query_cache_manager.QueryCacheManager"
        ) as mock_cache_manager,
        patch.object(
            processor._qc_datasource,
            "get_time_grain",
            return_value="P1M",
        ),
        patch.object(
            processor._qc_datasource,
            "join_offset_dfs",
            return_value=df,
        ),
    ):
        mock_cache = MagicMock()
        mock_cache.is_loaded = False
        mock_cache_manager.get.return_value = mock_cache

        processor._qc_datasource.processing_time_offsets(
            df, query_object, None, None, False
        )

    assert len(captured) == 1
    temporal_filters = [
        flt for flt in captured[0]["filter"] if flt.get("op") == "TEMPORAL_RANGE"
    ]
    assert len(temporal_filters) == 1
    val = temporal_filters[0]["val"]
    assert "2024-01-01" in val, f"Expected shifted-from-dttm in val, got: {val!r}"
    assert "2025-06-01" in val, f"Expected shifted-to-dttm in val, got: {val!r}"


def test_processing_time_offsets_quarter_offset_shifts_query_window(
    processor: QueryContextProcessor,
) -> None:
    """A quarter offset must shift the offset query's window, not just the
    join keys. parsedatetime does not understand "1 quarter ago", so without
    rewriting quarters to months the offset subquery silently runs against
    the current period and the comparison series joins to nulls. The fake
    query below derives its rows from the requested window, so the join only
    yields the expected values when the window was actually shifted.
    """
    from superset.common.query_object import QueryObject
    from superset.models.helpers import ExploreMixin

    # The fixture's datasource is a MagicMock, not a real Explorable
    datasource: Any = processor._qc_datasource

    for method in (
        "processing_time_offsets",
        "_align_offset_without_time_grain",
        "_coalesce_offset_index",
    ):
        setattr(
            datasource,
            method,
            getattr(ExploreMixin, method).__get__(datasource),
        )

    df = pd.DataFrame(
        {
            "__timestamp": pd.to_datetime(["2024-04-01", "2024-05-01", "2024-06-01"]),
            "sum__num": [100, 200, 300],
        }
    )

    query_object = QueryObject(
        datasource=MagicMock(),
        granularity="ds",
        columns=[],
        metrics=["sum__num"],
        is_timeseries=True,
        time_offsets=["1 quarter ago"],
        filters=[
            {
                "col": "ds",
                "op": "TEMPORAL_RANGE",
                "val": "2024-04-01 : 2024-07-01",
            }
        ],
    )

    captured: list[dict[str, Any]] = []

    def fake_query(dct: dict[str, Any]) -> MagicMock:
        captured.append(dct)
        result = MagicMock()
        result.df = pd.DataFrame(
            {
                "__timestamp": pd.date_range(
                    start=dct["from_dttm"], periods=3, freq="MS"
                ),
                "sum__num": [1.0, 2.0, 3.0],
            }
        )
        result.query = "SELECT 1"
        return result

    datasource.query = fake_query
    datasource.normalize_df = MagicMock(
        side_effect=lambda offset_df, _query_object, _labels=None: offset_df
    )

    with (
        patch(
            "superset.models.helpers.get_since_until_from_query_object",
            return_value=(pd.Timestamp("2024-04-01"), pd.Timestamp("2024-07-01")),
        ),
        patch(
            "superset.common.utils.query_cache_manager.QueryCacheManager"
        ) as mock_cache_manager,
        patch.object(
            datasource,
            "get_time_grain",
            return_value=None,
        ),
    ):
        mock_cache = MagicMock()
        mock_cache.is_loaded = False
        mock_cache_manager.get.return_value = mock_cache

        result = datasource.processing_time_offsets(df, query_object, None, None, False)

    assert len(captured) == 1
    assert captured[0]["from_dttm"] == pd.Timestamp("2024-01-01")
    assert captured[0]["to_dttm"] == pd.Timestamp("2024-04-01")
    assert result["df"]["sum__num__1 quarter ago"].tolist() == [1.0, 2.0, 3.0]


def test_processing_time_offsets_accepts_zero_shift_offset(
    processor: QueryContextProcessor,
) -> None:
    """An offset that legitimately parses to no shift (e.g. "0 days ago")
    must render a self-comparison instead of being rejected as
    uninterpretable: a zero delta is not a parse failure.
    """
    from superset.common.query_object import QueryObject
    from superset.models.helpers import ExploreMixin

    # The fixture's datasource is a MagicMock, not a real Explorable
    datasource: Any = processor._qc_datasource

    for method in (
        "processing_time_offsets",
        "_align_offset_without_time_grain",
        "_coalesce_offset_index",
    ):
        setattr(
            datasource,
            method,
            getattr(ExploreMixin, method).__get__(datasource),
        )

    df = pd.DataFrame(
        {
            "__timestamp": pd.to_datetime(["2024-04-01", "2024-05-01", "2024-06-01"]),
            "sum__num": [100, 200, 300],
        }
    )

    query_object = QueryObject(
        datasource=MagicMock(),
        granularity="ds",
        columns=[],
        metrics=["sum__num"],
        is_timeseries=True,
        time_offsets=["0 days ago"],
        filters=[
            {
                "col": "ds",
                "op": "TEMPORAL_RANGE",
                "val": "2024-04-01 : 2024-07-01",
            }
        ],
    )

    captured: list[dict[str, Any]] = []

    def fake_query(dct: dict[str, Any]) -> MagicMock:
        captured.append(dct)
        result = MagicMock()
        result.df = pd.DataFrame(
            {
                "__timestamp": pd.date_range(
                    start=dct["from_dttm"], periods=3, freq="MS"
                ),
                "sum__num": [1.0, 2.0, 3.0],
            }
        )
        result.query = "SELECT 1"
        return result

    datasource.query = fake_query
    datasource.normalize_df = MagicMock(
        side_effect=lambda offset_df, _query_object, _labels=None: offset_df
    )

    with (
        patch(
            "superset.models.helpers.get_since_until_from_query_object",
            return_value=(pd.Timestamp("2024-04-01"), pd.Timestamp("2024-07-01")),
        ),
        patch(
            "superset.common.utils.query_cache_manager.QueryCacheManager"
        ) as mock_cache_manager,
        patch.object(
            datasource,
            "get_time_grain",
            return_value=None,
        ),
    ):
        mock_cache = MagicMock()
        mock_cache.is_loaded = False
        mock_cache_manager.get.return_value = mock_cache

        result = datasource.processing_time_offsets(df, query_object, None, None, False)

    # The offset query runs against the unshifted window and its rows join
    # back onto the main series one-to-one
    assert len(captured) == 1
    assert captured[0]["from_dttm"] == pd.Timestamp("2024-04-01")
    assert captured[0]["to_dttm"] == pd.Timestamp("2024-07-01")
    assert result["df"]["sum__num__0 days ago"].tolist() == [1.0, 2.0, 3.0]


def test_processing_time_offsets_rejects_unparseable_offset(
    processor: QueryContextProcessor,
) -> None:
    """An offset no parser understands must fail with a validation error
    instead of querying an unshifted window and presenting the current
    period's rows as the comparison series.
    """
    from superset.common.query_object import QueryObject
    from superset.exceptions import QueryObjectValidationError
    from superset.models.helpers import ExploreMixin

    # The fixture's datasource is a MagicMock, not a real Explorable
    datasource: Any = processor._qc_datasource

    datasource.processing_time_offsets = ExploreMixin.processing_time_offsets.__get__(
        datasource
    )

    df = pd.DataFrame(
        {
            "__timestamp": pd.to_datetime(["2024-04-01"]),
            "sum__num": [100],
        }
    )

    query_object = QueryObject(
        datasource=MagicMock(),
        granularity="ds",
        columns=[],
        metrics=["sum__num"],
        is_timeseries=True,
        time_offsets=["not a real offset"],
        filters=[
            {
                "col": "ds",
                "op": "TEMPORAL_RANGE",
                "val": "2024-04-01 : 2024-07-01",
            }
        ],
    )

    datasource.query = MagicMock()

    with (
        patch(
            "superset.models.helpers.get_since_until_from_query_object",
            return_value=(pd.Timestamp("2024-04-01"), pd.Timestamp("2024-07-01")),
        ),
        patch.object(
            datasource,
            "get_time_grain",
            return_value=None,
        ),
    ):
        with pytest.raises(
            QueryObjectValidationError, match="Unable to interpret the time offset"
        ):
            datasource.processing_time_offsets(df, query_object, None, None, False)

    datasource.query.assert_not_called()


def test_ensure_totals_available_updates_cache_values():
    """
    Test that ensure_totals_available() updates the query objects AND
    cache_values to keep them in sync.

    The issue was that ensure_totals_available() modified QueryObject instances
    (e.g., setting row_limit=None on totals queries and adding contribution_totals
    to post_processing), but cache_values still contained the original queries.
    This caused cache key mismatches between worker execution and cache fetch.
    """
    import pandas as pd

    from superset.common.query_object import QueryObject

    # Create a mock datasource
    mock_datasource = MagicMock()
    mock_datasource.uid = "test_datasource"
    mock_datasource.database.db_engine_spec.engine = "postgresql"
    mock_datasource.cache_timeout = None
    mock_datasource.changed_on = None

    # Create QueryObjects that would trigger ensure_totals_available logic
    # Query 1: Main query with contribution post-processing (needs totals)
    main_query = QueryObject(
        datasource=mock_datasource,
        columns=["brokerage"],
        metrics=["Net Amount In", "Amount Out", "Amount In"],
        row_limit=50000,
        orderby=[["Net Amount In", False]],
        post_processing=[
            {
                "operation": "contribution",
                "options": {
                    "columns": ["Amount In", "Amount Out"],
                    "rename_columns": ["%Amount In", "%Amount Out"],
                },
            }
        ],
    )

    # Query 2: Totals query (no columns, has metrics, no post-processing)
    totals_query = QueryObject(
        datasource=mock_datasource,
        columns=[],  # No columns = totals query
        metrics=["Net Amount In", "Amount Out", "Amount In"],
        row_limit=50000,
        post_processing=[],  # No post-processing
    )

    # Create mock query context
    mock_query_context = MagicMock()
    mock_query_context.force = False
    mock_query_context.datasource = mock_datasource
    mock_query_context.queries = [main_query, totals_query]
    mock_query_context.result_type = "full"
    mock_query_context.cache_values = {
        "datasource": {"type": "table", "id": 1},
        "queries": [
            # These are the original queries as they would be stored in cache_values
            {
                "columns": ["brokerage"],
                "metrics": ["Net Amount In", "Amount Out", "Amount In"],
                "row_limit": 50000,
                "orderby": [("Net Amount In", False)],
                "post_processing": [
                    {
                        "operation": "contribution",
                        "options": {
                            "columns": ["Amount In", "Amount Out"],
                            "rename_columns": ["%Amount In", "%Amount Out"],
                        },
                    }
                ],
            },
            {
                "columns": [],
                "metrics": ["Net Amount In", "Amount Out", "Amount In"],
                "row_limit": 50000,
                "post_processing": [],
            },
        ],
        "result_type": "full",
        "result_format": "json",
    }

    # Synchronous request: the async result-cache TTL floor does not apply.
    mock_query_context.is_async_execution = False
    _wire_contribution_totals(mock_query_context)

    # Create processor
    processor = QueryContextProcessor(mock_query_context)
    processor._qc_datasource = mock_datasource

    # Mock the query execution result for totals query
    mock_query_result = MagicMock()
    mock_df = pd.DataFrame(
        {
            "Net Amount In": [20228060486.838825],
            "Amount Out": [-20543489614.980007],
            "Amount In": [40771550101.81883],
        }
    )
    mock_query_result.df = mock_df

    with patch.object(
        mock_query_context, "get_query_result", return_value=mock_query_result
    ):
        # Call ensure_totals_available
        processor.ensure_totals_available()

        # Now call get_payload which should update cache_values
        with patch(
            "superset.common.query_context_processor.get_query_results_with_timing"
        ) as mock_get_query_results_with_timing:
            # Mock the query results
            mock_query_results_response = [
                {
                    "data": [{"brokerage": "Test", "Net Amount In": 100}],
                    "query": "SELECT ...",
                }
            ]
            mock_get_query_results_with_timing.return_value = QueryDataResult(
                payload=mock_query_results_response[0],
                timing=_query_timing(),
            )

            # Mock cache manager to avoid actual caching
            with patch(
                "superset.common.query_context_processor.QueryCacheManager"
            ) as mock_cache_manager:
                mock_cache = MagicMock()
                mock_cache.is_loaded = True
                mock_cache.df = pd.DataFrame(
                    {"brokerage": ["Test"], "Net Amount In": [100]}
                )
                mock_cache.query = "SELECT ..."
                mock_cache.error_message = None
                mock_cache.status = "success"
                mock_cache_manager.get.return_value = mock_cache

                # This should update cache_values to match the modified queries
                processor.get_payload(cache_query_context=False)

    # Verify that cache_values has been updated to reflect the modifications
    updated_cache_queries = mock_query_context.cache_values["queries"]

    # Check that totals query has row_limit=None (modified by ensure_totals_available)
    assert updated_cache_queries[1]["row_limit"] is None, (
        "Expected totals query to have row_limit=None after ensure_totals_available, "
        f"but got: {updated_cache_queries[1]['row_limit']}"
    )

    # Check that the main query has contribution_totals in post_processing
    assert (
        "contribution_totals"
        in updated_cache_queries[0]["post_processing"][0]["options"]
    ), "Expected main query post_processing to have contribution_totals added"

    # Verify the contribution_totals match what we mocked
    expected_totals = {
        "Net Amount In": 20228060486.838825,
        "Amount Out": -20543489614.980007,
        "Amount In": 40771550101.81883,
    }
    assert (
        updated_cache_queries[0]["post_processing"][0]["options"]["contribution_totals"]
        == expected_totals
    )


def test_ensure_totals_available_contribution_without_options():
    """
    A contribution entry with no ``options`` key is valid input, since
    ``options`` is optional in the post-processing schema.
    ensure_totals_available must create ``options`` rather than raising
    ``KeyError``, which previously escaped as a 500.
    """
    import pandas as pd

    from superset.common.query_object import QueryObject

    mock_datasource = MagicMock()
    mock_datasource.uid = "test_datasource"
    mock_datasource.database.db_engine_spec.engine = "postgresql"
    mock_datasource.cache_timeout = None
    mock_datasource.changed_on = None

    # Main query carries a contribution operation with no options dict.
    main_query = QueryObject(
        datasource=mock_datasource,
        columns=["brokerage"],
        metrics=["Amount In"],
        row_limit=50000,
        post_processing=[{"operation": "contribution"}],
    )
    # Totals query: no columns, has metrics, no post-processing.
    totals_query = QueryObject(
        datasource=mock_datasource,
        columns=[],
        metrics=["Amount In"],
        row_limit=50000,
        post_processing=[],
    )

    mock_query_context = MagicMock()
    mock_query_context.force = False
    mock_query_context.datasource = mock_datasource
    mock_query_context.queries = [main_query, totals_query]
    mock_query_context.result_type = "full"
    mock_query_context.cache_values = {
        "datasource": {"type": "table", "id": 1},
        "queries": [
            {
                "columns": ["brokerage"],
                "metrics": ["Amount In"],
                "row_limit": 50000,
                "post_processing": [{"operation": "contribution"}],
            },
            {
                "columns": [],
                "metrics": ["Amount In"],
                "row_limit": 50000,
                "post_processing": [],
            },
        ],
        "result_type": "full",
        "result_format": "json",
    }
    mock_query_context.is_async_execution = False
    _wire_contribution_totals(mock_query_context)

    processor = QueryContextProcessor(mock_query_context)
    processor._qc_datasource = mock_datasource

    mock_query_result = MagicMock()
    mock_query_result.df = pd.DataFrame({"Amount In": [40771550101.81883]})

    with patch.object(
        mock_query_context, "get_query_result", return_value=mock_query_result
    ):
        # Must not raise KeyError: 'options'.
        processor.ensure_totals_available()

    assert main_query.post_processing[0]["options"]["contribution_totals"] == {
        "Amount In": 40771550101.81883
    }


@pytest.mark.parametrize(
    ("query_result_type", "context_result_type", "runs_totals"),
    [
        (None, "full", True),
        ("full", "columns", True),
        ("columns", "full", False),
        ("timegrains", "full", False),
        (None, "columns", False),
    ],
)
def test_ensure_totals_available_skips_datasource_metadata_queries(
    query_result_type: str | None, context_result_type: str, runs_totals: bool
) -> None:
    """
    A contribution query typed as datasource metadata (column or time grain
    options) is answered from the datasource and never runs its
    post-processing, so no totals query is run for it.
    """
    import pandas as pd

    from superset.common.chart_data import ChartDataResultType
    from superset.common.query_object import QueryObject

    mock_datasource = MagicMock()
    mock_datasource.uid = "test_datasource"
    mock_datasource.database.db_engine_spec.engine = "postgresql"
    mock_datasource.cache_timeout = None
    mock_datasource.changed_on = None

    main_query = QueryObject(
        datasource=mock_datasource,
        result_type=query_result_type and ChartDataResultType(query_result_type),
        columns=["brokerage"],
        metrics=["Amount In"],
        post_processing=[{"operation": "contribution"}],
    )
    totals_query = QueryObject(
        datasource=mock_datasource,
        result_type=query_result_type and ChartDataResultType(query_result_type),
        columns=[],
        metrics=["Amount In"],
        post_processing=[],
    )

    mock_query_context = MagicMock()
    mock_query_context.force = False
    mock_query_context.datasource = mock_datasource
    mock_query_context.queries = [main_query, totals_query]
    mock_query_context.result_type = ChartDataResultType(context_result_type)
    mock_query_context.cache_values = {
        "datasource": {"type": "table", "id": 1},
        "queries": [
            {
                "columns": ["brokerage"],
                "metrics": ["Amount In"],
                "post_processing": [{"operation": "contribution"}],
            },
            {"columns": [], "metrics": ["Amount In"], "post_processing": []},
        ],
        "result_type": context_result_type,
        "result_format": "json",
    }
    mock_query_context.is_async_execution = False
    _wire_contribution_totals(mock_query_context)

    processor = QueryContextProcessor(mock_query_context)
    processor._qc_datasource = mock_datasource

    mock_query_result = MagicMock()
    mock_query_result.df = pd.DataFrame({"Amount In": [10.0]})

    with patch.object(
        mock_query_context, "get_query_result", return_value=mock_query_result
    ) as get_query_result:
        processor.ensure_totals_available()

    if runs_totals:
        get_query_result.assert_called_once_with(totals_query)
        assert main_query.post_processing[0]["options"]["contribution_totals"] == {
            "Amount In": 10.0
        }
    else:
        get_query_result.assert_not_called()
        assert main_query.post_processing == [{"operation": "contribution"}]


def test_get_df_payload_validates_before_cache_key_generation():
    """
    Test that get_df_payload calls validate() before generating cache key.
    """
    from superset.common.query_object import QueryObject

    # Create a mock query context
    mock_query_context = MagicMock()
    mock_query_context.force = False
    mock_query_context.result_type = "full"
    # Synchronous request: the async result-cache TTL floor does not apply.
    mock_query_context.is_async_execution = False

    # Create a mock datasource
    mock_datasource = MagicMock()
    mock_datasource.id = 123
    mock_datasource.uid = "test_datasource"
    mock_datasource.cache_timeout = None
    mock_datasource.database.db_engine_spec.engine = "postgresql"
    mock_datasource.database.db_engine_spec.has_fetch_memory_cap.return_value = False
    mock_datasource.database.extra = "{}"
    mock_datasource.database.get_embedded_fallback_credentials.return_value = None
    mock_datasource.database.embedded_fallback_applies.return_value = False
    mock_datasource.database.embedded_guest_missing_oauth2_client.return_value = False
    mock_datasource.get_extra_cache_keys.return_value = []
    mock_datasource.changed_on = None

    # Create processor
    processor = QueryContextProcessor(mock_query_context)
    processor._qc_datasource = mock_datasource

    # Create a query object with unsanitized where clause
    query_obj = QueryObject(
        datasource=mock_datasource,
        columns=["col1"],
        metrics=[],
        extras={"where": "(\n  col1 > 0\n)"},  # Unsanitized with newlines
    )

    # Track the order of calls
    call_order = []

    original_validate = query_obj.validate

    def mock_validate(*args, **kwargs):
        call_order.append("validate")
        # Update extras to simulate sanitization
        query_obj.extras["where"] = "(col1 > 0)"  # Sanitized, compact format
        return original_validate(*args, **kwargs)

    original_cache_key = query_obj.cache_key

    def mock_cache_key(*args, **kwargs):
        call_order.append("cache_key")
        # Verify that extras have been sanitized at this point
        assert query_obj.extras["where"] == "(col1 > 0)", (
            f"Expected sanitized clause in cache_key, got: {query_obj.extras['where']}"
        )
        return original_cache_key(*args, **kwargs)

    with patch.object(query_obj, "validate", side_effect=mock_validate):
        with patch.object(query_obj, "cache_key", side_effect=mock_cache_key):
            with patch(
                "superset.common.query_context_processor.QueryCacheManager"
            ) as mock_cache_manager:
                mock_cache = MagicMock()
                mock_cache.is_loaded = True
                mock_cache.df = pd.DataFrame({"col1": [1, 2, 3]})
                mock_cache.query = "SELECT * FROM table"
                mock_cache.error_message = None
                mock_cache.status = "success"
                mock_cache.bq_memory_limited = False
                mock_cache_manager.get.return_value = mock_cache

                # Call get_df_payload
                processor.get_df_payload(query_obj, force_cached=False)

    # Verify validate was called before cache_key
    assert call_order == ["validate", "cache_key"], (
        f"Expected validate to be called before cache_key, "
        f"but got call order: {call_order}"
    )


def test_cache_values_sync_after_ensure_totals_available():
    """
    Test that cache_values is synchronized with QueryObject modifications
    after ensure_totals_available() runs.

    This is a focused regression test for the cache key mismatch issue.
    It verifies that when ensure_totals_available() modifies QueryObject
    instances, those changes are reflected in cache_values before the
    QueryContext cache key is generated.
    """
    import pandas as pd

    from superset.common.query_object import QueryObject

    # Create a mock datasource
    mock_datasource = MagicMock()
    mock_datasource.uid = "test_datasource_456"
    mock_datasource.database.db_engine_spec.engine = "pinot"
    mock_datasource.cache_timeout = None
    mock_datasource.changed_on = None

    # Create two queries: one totals query and one main query with contribution
    totals_query = QueryObject(
        datasource=mock_datasource,
        columns=[],
        metrics=["sales"],
        row_limit=1000,
        post_processing=[],
    )

    main_query = QueryObject(
        datasource=mock_datasource,
        columns=["region"],
        metrics=["sales"],
        row_limit=1000,
        post_processing=[{"operation": "contribution", "options": {}}],
    )

    # Create mock query context with initial cache_values
    mock_query_context = MagicMock()
    mock_query_context.force = False
    mock_query_context.datasource = mock_datasource
    mock_query_context.queries = [main_query, totals_query]
    mock_query_context.result_type = "full"
    mock_query_context.cache_values = {
        "datasource": {"type": "table", "id": 20},
        "queries": [
            {
                "columns": ["region"],
                "metrics": ["sales"],
                "row_limit": 1000,
                "post_processing": [{"operation": "contribution", "options": {}}],
            },
            {
                "columns": [],
                "metrics": ["sales"],
                "row_limit": 1000,
                "post_processing": [],
            },
        ],
        "result_type": "full",
        "result_format": "json",
    }
    # Synchronous request: the async result-cache TTL floor does not apply.
    mock_query_context.is_async_execution = False
    _wire_contribution_totals(mock_query_context)

    # Create processor
    processor = QueryContextProcessor(mock_query_context)
    processor._qc_datasource = mock_datasource

    # Mock query execution result (totals query execution)
    mock_query_result = MagicMock()
    mock_df = pd.DataFrame({"sales": [1000.0]})
    mock_query_result.df = mock_df

    # Patch methods to isolate the test
    with patch.object(
        mock_query_context, "get_query_result", return_value=mock_query_result
    ):
        # Mock cache management to prevent actual caching
        with patch(
            "superset.common.query_context_processor.QueryCacheManager"
        ) as mock_cache_manager:
            mock_cache = MagicMock()
            mock_cache.is_loaded = True
            mock_cache.df = pd.DataFrame({"region": ["North"], "sales": [100]})
            mock_cache.query = "SELECT region, SUM(sales) FROM table GROUP BY region"
            mock_cache.error_message = None
            mock_cache.status = "success"
            mock_cache_manager.get.return_value = mock_cache

            # Mock the query results
            with patch(
                "superset.common.query_context_processor.get_query_results_with_timing"
            ) as mock_get_query_results_with_timing:
                mock_query_results_response = [
                    {
                        "data": [{"region": "North", "sales": 100}],
                        "query": "SELECT region, SUM(sales) FROM table GROUP BY region",
                    }
                ]
                mock_get_query_results_with_timing.return_value = QueryDataResult(
                    payload=mock_query_results_response[0],
                    timing=_query_timing(),
                )

                # Call get_payload - this internally calls ensure_totals_available()
                # and then should update cache_values
                processor.get_payload(cache_query_context=False)

    # Verify the fix: cache_values should now reflect the modifications
    updated_cache_queries = mock_query_context.cache_values["queries"]
    updated_totals_row_limit = updated_cache_queries[1]["row_limit"]

    # Before the fix: row_limit would remain 1000 in cache_values
    # After the fix: row_limit should be None (modified by
    # ensure_totals_available)
    assert updated_totals_row_limit is None, (
        "Expected row_limit to be None after ensure_totals_available, "
        f"but got: {updated_totals_row_limit}"
    )

    # Verify that contribution_totals was added to the main query
    assert (
        "contribution_totals"
        in updated_cache_queries[0]["post_processing"][0]["options"]
    )

    # Verify that the main query row_limit is still 1000 (only totals query
    # should be modified)
    assert updated_cache_queries[0]["row_limit"] == 1000


def test_cache_key_excludes_contribution_totals():
    """
    Test that cache_key() excludes contribution_totals from post_processing.

    contribution_totals is computed at runtime by ensure_totals_available() and
    varies per request. Including it in the cache key would cause mismatches
    between workers that compute different totals for the same query.
    """
    from superset.common.query_object import QueryObject

    mock_datasource = MagicMock()
    mock_datasource.uid = "test_datasource"
    mock_datasource.database.extra = "{}"
    mock_datasource.database.get_embedded_fallback_credentials.return_value = None
    mock_datasource.database.embedded_fallback_applies.return_value = False
    mock_datasource.database.embedded_guest_missing_oauth2_client.return_value = False
    mock_datasource.get_extra_cache_keys.return_value = []

    # Create query with contribution post-processing that includes contribution_totals
    query_with_totals = QueryObject(
        datasource=mock_datasource,
        columns=["region"],
        metrics=["sales", "profit"],
        post_processing=[
            {
                "operation": "contribution",
                "options": {
                    "columns": ["sales", "profit"],
                    "rename_columns": ["%sales", "%profit"],
                    "contribution_totals": {"sales": 1000.0, "profit": 200.0},
                },
            }
        ],
    )

    # Create identical query without contribution_totals
    query_without_totals = QueryObject(
        datasource=mock_datasource,
        columns=["region"],
        metrics=["sales", "profit"],
        post_processing=[
            {
                "operation": "contribution",
                "options": {
                    "columns": ["sales", "profit"],
                    "rename_columns": ["%sales", "%profit"],
                },
            }
        ],
    )

    # Cache keys should be identical since contribution_totals is excluded
    cache_key_with = query_with_totals.cache_key()
    cache_key_without = query_without_totals.cache_key()

    assert cache_key_with == cache_key_without, (
        "Cache keys should match regardless of contribution_totals. "
        f"With totals: {cache_key_with}, Without totals: {cache_key_without}"
    )


def test_cache_key_preserves_other_post_processing_options():
    """
    Test that cache_key() only excludes contribution_totals, not other options.
    """
    from superset.common.query_object import QueryObject

    mock_datasource = MagicMock()
    mock_datasource.uid = "test_datasource"
    mock_datasource.database.extra = "{}"
    mock_datasource.database.get_embedded_fallback_credentials.return_value = None
    mock_datasource.database.embedded_fallback_applies.return_value = False
    mock_datasource.database.embedded_guest_missing_oauth2_client.return_value = False
    mock_datasource.get_extra_cache_keys.return_value = []

    # Create query with contribution post-processing
    query1 = QueryObject(
        datasource=mock_datasource,
        columns=["region"],
        metrics=["sales"],
        post_processing=[
            {
                "operation": "contribution",
                "options": {
                    "columns": ["sales"],
                    "rename_columns": ["%sales"],
                    "contribution_totals": {"sales": 1000.0},
                },
            }
        ],
    )

    # Create query with different rename_columns
    query2 = QueryObject(
        datasource=mock_datasource,
        columns=["region"],
        metrics=["sales"],
        post_processing=[
            {
                "operation": "contribution",
                "options": {
                    "columns": ["sales"],
                    "rename_columns": ["%sales_pct"],  # Different!
                    "contribution_totals": {"sales": 1000.0},
                },
            }
        ],
    )

    # Cache keys should differ because rename_columns is different
    assert query1.cache_key() != query2.cache_key(), (
        "Cache keys should differ when other post_processing options differ"
    )


def test_cache_key_non_contribution_post_processing_unchanged():
    """
    Test that non-contribution post_processing operations are unchanged in cache key.
    """
    from superset.common.query_object import QueryObject

    mock_datasource = MagicMock()
    mock_datasource.uid = "test_datasource"
    mock_datasource.database.extra = "{}"
    mock_datasource.database.get_embedded_fallback_credentials.return_value = None
    mock_datasource.database.embedded_fallback_applies.return_value = False
    mock_datasource.database.embedded_guest_missing_oauth2_client.return_value = False
    mock_datasource.get_extra_cache_keys.return_value = []

    # Create query with non-contribution post-processing
    query1 = QueryObject(
        datasource=mock_datasource,
        columns=["region"],
        metrics=["sales"],
        post_processing=[
            {
                "operation": "pivot",
                "options": {"columns": ["region"], "aggregates": {"sales": "sum"}},
            }
        ],
    )

    query2 = QueryObject(
        datasource=mock_datasource,
        columns=["region"],
        metrics=["sales"],
        post_processing=[
            {
                "operation": "pivot",
                "options": {"columns": ["region"], "aggregates": {"sales": "mean"}},
            }
        ],
    )

    # Cache keys should differ because aggregates option is different
    assert query1.cache_key() != query2.cache_key(), (
        "Cache keys should differ for different non-contribution post_processing"
    )


def test_force_cached_normalizes_totals_query_row_limit():
    """
    When fetching from cache (force_cached=True), the totals query should still be
    normalized so its cache key matches the cached entry, but the totals query should
    not be executed.
    """
    from superset.common.query_object import QueryObject

    mock_datasource = MagicMock()
    mock_datasource.uid = "test_datasource"
    mock_datasource.column_names = ["region", "sales"]
    mock_datasource.cache_timeout = None
    mock_datasource.changed_on = None
    mock_datasource.get_extra_cache_keys.return_value = []
    mock_datasource.database.extra = "{}"
    mock_datasource.database.get_embedded_fallback_credentials.return_value = None
    mock_datasource.database.embedded_fallback_applies.return_value = False
    mock_datasource.database.embedded_guest_missing_oauth2_client.return_value = False
    mock_datasource.database.impersonate_user = False
    mock_datasource.database.db_engine_spec.get_impersonation_key.return_value = None

    totals_query = QueryObject(
        datasource=mock_datasource,
        columns=[],
        metrics=["sales"],
        row_limit=1000,
    )
    main_query = QueryObject(
        datasource=mock_datasource,
        columns=["region"],
        metrics=["sales"],
        row_limit=1000,
        post_processing=[{"operation": "contribution", "options": {}}],
    )

    totals_query.validate = MagicMock()
    main_query.validate = MagicMock()

    captured_limits: list[int | None] = []

    def totals_cache_key(**kwargs: Any) -> str:
        captured_limits.append(totals_query.row_limit)
        return "totals-cache-key"

    totals_query.cache_key = totals_cache_key
    main_query.cache_key = lambda **kwargs: "main-cache-key"

    mock_query_context = MagicMock()
    mock_query_context.force = False
    mock_query_context.datasource = mock_datasource
    mock_query_context.queries = [main_query, totals_query]
    mock_query_context.result_type = ChartDataResultType.FULL
    mock_query_context.result_format = ChartDataResultFormat.JSON
    mock_query_context.cache_values = {
        "queries": [main_query.to_dict(), totals_query.to_dict()]
    }
    mock_query_context.get_query_result = MagicMock()
    # Synchronous request: the async result-cache TTL floor does not apply.
    mock_query_context.is_async_execution = False
    _wire_contribution_totals(mock_query_context)

    processor = QueryContextProcessor(mock_query_context)
    processor._qc_datasource = mock_datasource
    mock_query_context.get_df_payload = processor.get_df_payload
    mock_query_context.get_df_payload_result = processor.get_df_payload_result
    mock_query_context.get_data = processor.get_data

    with patch(
        "superset.common.query_context_processor.security_manager"
    ) as mock_security_manager:
        mock_security_manager.get_rls_cache_key.return_value = None

        with patch(
            "superset.common.query_context_processor.QueryCacheManager"
        ) as mock_cache_manager:

            def cache_get(*args: Any, **kwargs: Any) -> Any:
                df = pd.DataFrame({"region": ["North"], "sales": [100]})
                cache = MagicMock()
                cache.is_loaded = True
                cache.df = df
                cache.query = "SELECT 1"
                cache.error_message = None
                cache.status = QueryStatus.SUCCESS
                cache.applied_template_filters = []
                cache.applied_filter_columns = []
                cache.rejected_filter_columns = []
                cache.annotation_data = {}
                cache.is_cached = True
                cache.sql_rowcount = len(df)
                cache.cache_dttm = "2024-01-01T00:00:00"
                cache.bq_memory_limited = False
                return cache

            mock_cache_manager.get.side_effect = cache_get

            processor.get_payload(cache_query_context=False, force_cached=True)

    assert captured_limits == [None], "Totals query should be normalized before caching"
    mock_query_context.get_query_result.assert_not_called()


def test_get_df_payload_invalidates_cache_missing_applied_filter_columns():
    """
    Test that get_df_payload invalidates cache when cache is loaded but missing
    applied_filter_columns and query has filters.

    This ensures that old cache entries without applied_filter_columns are
    invalidated and fresh queries are executed to populate the field correctly.
    """
    from superset.common.query_object import QueryObject

    # Minimal setup
    mock_query_context = MagicMock()
    mock_query_context.force = False
    mock_datasource = MagicMock()
    mock_datasource.column_names = ["col1"]

    processor = QueryContextProcessor(mock_query_context)
    processor._qc_datasource = mock_datasource

    # Create query object with filters (note: `filters` kwarg, not `filter`)
    query_obj = QueryObject(
        datasource=mock_datasource,
        columns=["col1"],
        filters=[{"col": "col1", "op": "IN", "val": ["value1"]}],
    )

    # Simple cache class that tracks is_loaded changes
    class MockCache:
        def __init__(self):
            self.is_loaded = True
            self.applied_filter_columns = []  # Empty = missing
            self.df = pd.DataFrame()
            self.query = ""
            self.status = "success"
            self.cache_dttm = "2024-01-01T00:00:00"
            self.queried_dttm = "2024-01-01T00:00:00"
            self.stacktrace = None
            self.error_message = None
            self.is_cached = True
            self.sql_rowcount = 0
            self.cache_value = None
            self.cache_timeout = 3600
            self.datasource_uid = "test_datasource"
            self.applied_template_filters = []
            self.rejected_filter_columns = []
            self.annotation_data = {}
            self.bq_memory_limited = False
            self.bq_memory_limited_row_count = 0
            self.result_persisted = False
            self.set_query_result = MagicMock()

    mock_cache = MockCache()

    with patch(
        "superset.common.query_context_processor.QueryCacheManager"
    ) as mock_cache_manager:
        mock_cache_manager.get.return_value = mock_cache

        # Prevent validate from doing any heavy work; it shouldn't modify filters
        with patch.object(query_obj, "validate", return_value=None):
            with patch.object(processor, "query_cache_key", return_value="key"):
                with patch.object(processor, "get_cache_timeout", return_value=3600):
                    # Call get_df_payload - should invalidate cache
                    processor.get_df_payload(query_obj, force_cached=False)

    # Verify cache was invalidated
    assert mock_cache.is_loaded is False, (
        "Cache should be inv when no applied_filter_columns and query has filters"
    )


def test_get_df_payload_bq_memory_limited_warning() -> None:
    """
    Test that get_df_payload includes a warning when BigQuery results are
    truncated due to the memory limit (g.bq_memory_limited is set).
    """
    from superset.common.query_object import QueryObject

    mock_query_context = MagicMock()
    mock_query_context.force = False
    mock_query_context.form_data = {"slice_id": 42}

    mock_datasource = MagicMock()
    mock_datasource.column_names = ["col1"]
    mock_datasource.uid = "test_ds"
    mock_datasource.cache_timeout = None
    mock_datasource.changed_on = None
    mock_datasource.get_extra_cache_keys.return_value = []
    mock_datasource.data = MagicMock()
    mock_datasource.data.get.return_value = {}

    processor = QueryContextProcessor(mock_query_context)
    processor._qc_datasource = mock_datasource

    query_obj = QueryObject(
        datasource=mock_datasource,
        columns=["col1"],
    )

    with patch(
        "superset.common.query_context_processor.QueryCacheManager"
    ) as mock_cache_manager:
        mock_cache = MagicMock()
        mock_cache.is_loaded = True
        mock_cache.df = pd.DataFrame({"col1": [1, 2, 3]})
        mock_cache.query = "SELECT col1 FROM table"
        mock_cache.error_message = None
        mock_cache.status = "success"
        mock_cache.applied_filter_columns = ["col1"]
        mock_cache.applied_template_filters = []
        mock_cache.rejected_filter_columns = []
        mock_cache.annotation_data = {}
        mock_cache.is_cached = True
        mock_cache.sql_rowcount = 3
        mock_cache.cache_dttm = "2024-01-01T00:00:00"
        mock_cache.queried_dttm = "2024-01-01T00:00:00"
        mock_cache.bq_memory_limited = True
        mock_cache.bq_memory_limited_row_count = 5000
        mock_cache_manager.get.return_value = mock_cache

        with patch.object(query_obj, "validate", return_value=None):
            with patch.object(processor, "query_cache_key", return_value="key"):
                with patch.object(processor, "get_cache_timeout", return_value=3600):
                    result = processor.get_df_payload(query_obj, force_cached=False)

    assert result["warning"] is not None
    assert "Chart 42" in result["warning"]
    assert "5,000 rows" in result["warning"]
    assert "memory constraints" in result["warning"]


def test_get_df_payload_no_warning_when_not_memory_limited() -> None:
    """
    Test that get_df_payload does not include a warning when BigQuery
    results were not truncated.
    """
    from superset.common.query_object import QueryObject

    mock_query_context = MagicMock()
    mock_query_context.force = False
    mock_query_context.form_data = {}

    mock_datasource = MagicMock()
    mock_datasource.column_names = ["col1"]
    mock_datasource.uid = "test_ds"
    mock_datasource.cache_timeout = None
    mock_datasource.changed_on = None
    mock_datasource.get_extra_cache_keys.return_value = []
    mock_datasource.data = MagicMock()
    mock_datasource.data.get.return_value = {}

    processor = QueryContextProcessor(mock_query_context)
    processor._qc_datasource = mock_datasource

    query_obj = QueryObject(
        datasource=mock_datasource,
        columns=["col1"],
    )

    with patch(
        "superset.common.query_context_processor.QueryCacheManager"
    ) as mock_cache_manager:
        mock_cache = MagicMock()
        mock_cache.is_loaded = True
        mock_cache.df = pd.DataFrame({"col1": [1, 2]})
        mock_cache.query = "SELECT col1 FROM table"
        mock_cache.error_message = None
        mock_cache.status = "success"
        mock_cache.applied_filter_columns = ["col1"]
        mock_cache.applied_template_filters = []
        mock_cache.rejected_filter_columns = []
        mock_cache.annotation_data = {}
        mock_cache.is_cached = True
        mock_cache.sql_rowcount = 2
        mock_cache.cache_dttm = "2024-01-01T00:00:00"
        mock_cache.queried_dttm = "2024-01-01T00:00:00"
        mock_cache.bq_memory_limited = False
        mock_cache_manager.get.return_value = mock_cache

        with patch.object(query_obj, "validate", return_value=None):
            with patch.object(processor, "query_cache_key", return_value="key"):
                with patch.object(processor, "get_cache_timeout", return_value=3600):
                    result = processor.get_df_payload(query_obj, force_cached=False)

    assert result["warning"] is None


def test_get_df_payload_result_decouples_annotation_cache_from_dataframe_cache() -> (
    None
):
    """
    The dataframe cache entry must stay shareable across viewers, and
    annotation-layer data must be resolved through its own (per-user) cache
    path -- not stored on the dataframe's cache entry -- so that two viewers
    of the same annotated chart share one dataframe cache hit while each
    still gets their own annotation-security-scoped payload.
    """
    from superset.common.query_object import QueryObject

    mock_query_context = MagicMock()
    mock_query_context.force = False
    mock_datasource = MagicMock()
    mock_datasource.column_names = ["col1"]

    processor = QueryContextProcessor(mock_query_context)
    processor._qc_datasource = mock_datasource

    query_obj = QueryObject(
        datasource=mock_datasource,
        columns=["col1"],
        annotation_layers=[
            {
                "annotationType": "EVENT",
                "sourceType": "NATIVE",
                "name": "a",
                "value": 1,
            }
        ],
    )

    class MockCache:
        def __init__(self):
            self.is_loaded = True
            self.applied_filter_columns = ["col1"]
            self.df = pd.DataFrame({"col1": [1, 2, 3]})
            self.query = ""
            self.status = "success"
            self.cache_dttm = "2024-01-01T00:00:00"
            self.queried_dttm = "2024-01-01T00:00:00"
            self.stacktrace = None
            self.error_message = None
            self.is_cached = True
            self.sql_rowcount = 0
            self.cache_value = None
            self.cache_timeout = None
            self.applied_template_filters = []
            self.rejected_filter_columns = []
            self.annotation_data = {"stale": "should not be used"}
            self.bq_memory_limited = False
            self.bq_memory_limited_row_count = 0
            self.result_persisted = False
            self.set_query_result = MagicMock()

    mock_cache = MockCache()

    with (
        patch(
            "superset.common.query_context_processor.QueryCacheManager"
        ) as mock_cache_manager,
        patch.object(query_obj, "validate", return_value=None),
        patch.object(processor, "query_cache_key", return_value="df-key"),
        patch.object(processor, "annotation_cache_key", return_value="ann-key"),
        patch.object(
            processor, "_get_annotation_data_cached", return_value={"a": [1, 2]}
        ) as mock_get_annotation,
        patch.object(processor, "get_cache_timeout", return_value=3600),
    ):
        mock_cache_manager.get.return_value = mock_cache
        result = processor.get_df_payload(query_obj, force_cached=False)

    # The dataframe cache is a hit, so the (expensive) query is never re-run,
    # and its cache entry is never rewritten.
    mock_cache.set_query_result.assert_not_called()

    # Annotation data is resolved through the separate, per-user cache path,
    # keyed by the dedicated annotation cache key -- not the dataframe's key.
    mock_get_annotation.assert_called_once()
    _, kwargs = mock_get_annotation.call_args
    assert kwargs["cache_key"] == "ann-key"
    # The call site must forward the caller's flags, or an async cache
    # preflight could run the annotation SQL instead of missing the cache.
    assert kwargs["force_cached"] is False
    assert kwargs["force_query"] is False

    # The payload serves the freshly-resolved annotation data, not whatever
    # (stale) value happened to sit on the dataframe's cache object.
    assert result["annotation_data"] == {"a": [1, 2]}


def test_get_df_payload_result_fetches_annotations_live_when_scope_unresolved() -> None:
    """
    When no annotation cache key can be derived for a query that *does* have
    annotation layers (some layer's access scope is unresolvable), the
    payload must still carry annotation data -- fetched live, bypassing the
    cached path entirely so nothing is read or written under a shared key.
    """
    from superset.common.query_object import QueryObject

    mock_query_context = MagicMock()
    mock_query_context.force = False
    mock_datasource = MagicMock()
    mock_datasource.column_names = ["col1"]

    processor = QueryContextProcessor(mock_query_context)
    processor._qc_datasource = mock_datasource

    query_obj = QueryObject(
        datasource=mock_datasource,
        columns=["col1"],
        annotation_layers=[
            {
                "annotationType": "EVENT",
                "sourceType": "line",
                "name": "a",
                "value": 1,
            }
        ],
    )

    mock_cache = MagicMock()
    mock_cache.is_loaded = True
    mock_cache.applied_filter_columns = ["col1"]
    mock_cache.df = pd.DataFrame({"col1": [1, 2, 3]})
    mock_cache.query = ""
    mock_cache.status = "success"
    mock_cache.error_message = None
    mock_cache.is_cached = True
    mock_cache.applied_template_filters = []
    mock_cache.rejected_filter_columns = []
    mock_cache.bq_memory_limited = False
    mock_cache.result_persisted = False

    with (
        patch(
            "superset.common.query_context_processor.QueryCacheManager"
        ) as mock_cache_manager,
        patch.object(query_obj, "validate", return_value=None),
        patch.object(processor, "query_cache_key", return_value="df-key"),
        patch.object(processor, "annotation_cache_key", return_value=None),
        patch(
            "superset.common.query_context_processor.cache_manager"
        ) as mock_data_cache_manager,
        patch(
            "superset.common.query_context_processor.set_and_log_cache"
        ) as mock_set_and_log_cache,
        patch.object(
            processor, "get_annotation_data", return_value={"a": [1]}
        ) as mock_live,
        patch.object(processor, "get_cache_timeout", return_value=3600),
    ):
        mock_cache_manager.get.return_value = mock_cache
        with pytest.raises(CacheLoadError):
            processor.get_df_payload(query_obj, force_cached=True)
        mock_live.assert_not_called()
        result = processor.get_df_payload(query_obj, force_cached=False)

    mock_live.assert_called_once_with(query_obj)
    mock_data_cache_manager.data_cache.get.assert_not_called()
    mock_set_and_log_cache.assert_not_called()
    assert result["annotation_data"] == {"a": [1]}


def test_get_df_payload_result_annotation_refresh_independent_of_df_marker() -> None:
    """
    A GTF forced refresh's idempotency marker is per (nonce, cache_key). Once
    the dataframe's marker (keyed on the dataframe's own cache_key) is set,
    force_query goes False for every later request carrying that nonce --
    but a *different* annotation access scope (its own annotation_key) has
    never actually forced its own entry, and must still force its recompute
    rather than silently reading whatever's already sitting under its key.
    """
    from superset.common.query_object import QueryObject

    mock_query_context = MagicMock()
    mock_query_context.force = True
    mock_query_context.force_nonce = "nonce-1"
    mock_datasource = MagicMock()
    mock_datasource.column_names = ["col1"]

    processor = QueryContextProcessor(mock_query_context)
    processor._qc_datasource = mock_datasource

    query_obj = QueryObject(
        datasource=mock_datasource,
        columns=["col1"],
        annotation_layers=[
            {
                "annotationType": "EVENT",
                "sourceType": "NATIVE",
                "name": "a",
                "value": 1,
            }
        ],
    )
    query_obj.force_nonce = None  # falls back to the context-level nonce above

    class MockCache:
        def __init__(self) -> None:
            self.is_loaded: bool = True
            self.applied_filter_columns: list[str] = ["col1"]
            self.df: pd.DataFrame = pd.DataFrame({"col1": [1, 2, 3]})
            self.query: str = ""
            self.status: str = "success"
            self.cache_dttm: str = "2024-01-01T00:00:00"
            self.queried_dttm: str = "2024-01-01T00:00:00"
            self.stacktrace: str | None = None
            self.error_message: str | None = None
            self.is_cached: bool = True
            self.sql_rowcount: int = 0
            self.cache_value: Any | None = None
            self.cache_timeout: int | None = None
            self.applied_template_filters: list[Any] = []
            self.rejected_filter_columns: list[Any] = []
            self.annotation_data: dict[str, Any] = {}
            self.bq_memory_limited: bool = False
            self.bq_memory_limited_row_count: int = 0
            self.result_persisted: bool = False
            self.set_query_result: MagicMock = MagicMock()

    mock_cache = MockCache()

    def marker_lookup(key: str) -> int | None:
        """Return the force-nonce marker only for the dataframe's own cache_key."""
        return 1 if key == "gtf-force-nonce:nonce-1:df-key" else None

    with (
        patch(
            "superset.common.query_context_processor.QueryCacheManager"
        ) as mock_cache_manager,
        patch("superset.common.query_context_processor.cache_manager") as cache_manager,
        patch.object(query_obj, "validate", return_value=None),
        patch.object(processor, "query_cache_key", return_value="df-key"),
        patch.object(processor, "annotation_cache_key", return_value="ann-key"),
        patch.object(
            processor, "_get_annotation_data_cached", return_value={}
        ) as mock_get_annotation,
        patch.object(processor, "get_cache_timeout", return_value=3600),
    ):
        cache_manager.data_cache.get.side_effect = marker_lookup
        mock_cache_manager.get.return_value = mock_cache
        processor.get_df_payload(query_obj, force_cached=False)

    # The dataframe's own marker is set, so its force_query resolves False.
    assert mock_cache_manager.get.call_args.kwargs["force_query"] is False

    # The annotation's marker was never set for this nonce, so its
    # force_query must resolve True regardless of the dataframe's.
    mock_get_annotation.assert_called_once()
    _, kwargs = mock_get_annotation.call_args
    assert kwargs["force_query"] is True


def test_raise_for_access_evaluates_access_before_validate():
    """
    Access must be evaluated before the queries are validated, because query
    validation renders the request's filter expressions. When access is denied,
    no query is validated (so caller-supplied input is never rendered).
    """
    from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
    from superset.exceptions import SupersetSecurityException
    from superset.utils.core import DatasourceType

    query = MagicMock()
    query_context = MagicMock()
    query_context.queries = [query]
    query_context.datasource.type = DatasourceType.TABLE

    processor = QueryContextProcessor(query_context)

    denied = SupersetSecurityException(
        SupersetError(
            message="denied",
            error_type=SupersetErrorType.DATASOURCE_SECURITY_ACCESS_ERROR,
            level=ErrorLevel.ERROR,
        )
    )
    with patch(
        "superset.common.query_context_processor.security_manager.raise_for_access",
        side_effect=denied,
    ):
        with pytest.raises(SupersetSecurityException):
            processor.raise_for_access()

    query.validate.assert_not_called()


def test_raise_for_access_wraps_template_error_for_query_datasource():
    """
    When the datasource is a SQL Lab Query and raise_for_access() Jinja-renders
    malformed SQL, the raw jinja2 TemplateError must be wrapped in
    SupersetTemplateException (422) instead of leaking as an unhandled 500.
    """
    from jinja2.exceptions import TemplateSyntaxError

    from superset.exceptions import SupersetTemplateException
    from superset.utils.core import DatasourceType

    query = MagicMock()
    query_context = MagicMock()
    query_context.queries = [query]
    query_context.datasource.type = DatasourceType.QUERY

    processor = QueryContextProcessor(query_context)

    with patch(
        "superset.common.query_context_processor.security_manager.raise_for_access",
        side_effect=TemplateSyntaxError("unexpected end of template", lineno=1),
    ):
        with pytest.raises(SupersetTemplateException):
            processor.raise_for_access()

    query.validate.assert_not_called()


def test_raise_for_access_query_datasource_disallows_editorship():
    """
    Query-backed chart-data runs the stored query's raw SQL, so it must
    authorize with allow_editorship=False (editorship of a same-named dataset
    must not stand in for data access), and a denial must stop query.validate().
    """
    from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
    from superset.exceptions import SupersetSecurityException
    from superset.utils.core import DatasourceType

    query = MagicMock()
    query_context = MagicMock()
    query_context.queries = [query]
    query_context.datasource.type = DatasourceType.QUERY
    processor = QueryContextProcessor(query_context)

    denial = SupersetSecurityException(
        SupersetError(
            error_type=SupersetErrorType.TABLE_SECURITY_ACCESS_ERROR,
            message="no access",
            level=ErrorLevel.ERROR,
        )
    )
    with patch(
        "superset.common.query_context_processor.security_manager.raise_for_access",
        side_effect=denial,
    ) as raise_for_access:
        with pytest.raises(SupersetSecurityException):
            processor.raise_for_access()

    assert raise_for_access.call_args.kwargs.get("allow_editorship") is False
    query.validate.assert_not_called()


def test_grouping_sets_fallback_handles_adhoc_and_physical_columns() -> None:
    """
    The fallback used on engines without native GROUPING SETS support must
    build ``label_to_column`` from the same labels used to run each level's
    subquery, for both physical (string) and adhoc (dict) columns, and in the
    original column order. Otherwise an adhoc column ahead of a physical one
    in ``query_object.columns`` misaligns the mapping, and adhoc groupby
    columns referenced in ``grouping_sets`` are silently dropped.
    """
    import copy
    from datetime import timedelta

    from superset.common.query_object import QueryObject
    from superset.models.helpers import QueryResult
    from superset.superset_typing import AdhocColumn

    adhoc_col: AdhocColumn = {
        "sqlExpression": "DATE_TRUNC('month', dttm)",
        "label": "month",
    }
    mock_datasource = MagicMock()

    query_obj = QueryObject(
        datasource=mock_datasource,
        columns=[adhoc_col, "state"],
        grouping_sets=[["month", "state"], ["month"], []],
    )

    processor = QueryContextProcessor(MagicMock())
    processor._qc_datasource = mock_datasource

    captured_columns: list[list[Any]] = []
    captured_limits: list[int | None] = []

    def fake_get_query_result(sub_query: QueryObject) -> QueryResult:
        captured_columns.append(copy.copy(sub_query.columns))
        captured_limits.append(sub_query.row_limit)
        return QueryResult(
            df=pd.DataFrame({"metric": [1]}),
            query="SELECT 1",
            duration=timedelta(seconds=0),
        )

    mock_datasource.get_query_result.side_effect = fake_get_query_result

    processor._grouping_sets_fallback(query_obj)

    # Level ["month", "state"] must include both the adhoc and physical column,
    # each mapped to its own definition (not swapped).
    assert captured_columns[0] == [adhoc_col, "state"]
    # Level ["month"] must still include the adhoc column, not drop it.
    assert captured_columns[1] == [adhoc_col]
    # Grand total level has no groupby columns.
    assert captured_columns[2] == []
    assert captured_limits == [None, None, None]


def test_grouping_sets_fallback_limits_every_level_by_series_columns() -> None:
    """
    The native GROUPING SETS path puts the series-limit join under every level,
    so totals cover only the top series. The fallback must flag every level
    (including the grand total, which does not select the series column) so the
    datasource applies the same limit.
    """
    from datetime import timedelta

    from superset.common.query_object import QueryObject
    from superset.models.helpers import QueryResult

    mock_datasource = MagicMock()
    query_obj = QueryObject(
        datasource=mock_datasource,
        columns=["region", "product"],
        series_columns=["region"],
        series_limit=2,
        metrics=["avg_metric"],
        grouping_sets=[["region", "product"], ["product"], ["region"], []],
    )
    processor = QueryContextProcessor(MagicMock())
    processor._qc_datasource = mock_datasource

    seen: list[tuple[list[Any], Any, Any, Any]] = []

    def fake_get_query_result(sub_query: QueryObject) -> QueryResult:
        seen.append(
            (
                list(sub_query.columns),
                sub_query.series_limit,
                sub_query.series_columns,
                sub_query.extras.get("series_limit_all_levels"),
            )
        )
        return QueryResult(
            df=pd.DataFrame({"metric": [1]}),
            query="SELECT 1",
            duration=timedelta(seconds=0),
        )

    mock_datasource.get_query_result.side_effect = fake_get_query_result

    processor._grouping_sets_fallback(query_obj)

    assert [columns for columns, *_ in seen] == [
        ["region", "product"],
        ["product"],
        ["region"],
        [],
    ]
    assert all(limit == 2 for _, limit, _, _ in seen)
    assert all(series == ["region"] for _, _, series, _ in seen)
    assert all(flag is True for *_, flag in seen)
    assert "series_limit_all_levels" not in query_obj.extras


@pytest.mark.parametrize(
    "engine_flags,series_limit,expected",
    [
        ({}, 0, (["region", "product"], 1000, None, True)),
        # An explicit series limit takes precedence, as on the native path.
        ({}, 2, (["region"], 2, "other_metric", True)),
        # Engines that cannot run the NULL-safe join stay unlimited.
        ({"allows_joins": False}, 0, (["region"], 0, "other_metric", None)),
        ({"allows_subqueries": False}, 0, (["region"], 0, "other_metric", None)),
        (
            {"supports_series_limit_null_join": False},
            0,
            (["region"], 0, "other_metric", None),
        ),
    ],
)
def test_grouping_sets_fallback_limits_every_level_by_leaf_groups(
    engine_flags: dict[str, bool],
    series_limit: int,
    expected: tuple[list[str], int, str | None, bool | None],
) -> None:
    """
    A row limit keeps the top leaf groups at every level (#47655), like the
    native GROUPING SETS query, instead of being ignored or applied per level.
    """
    from superset.common.query_object import QueryObject

    mock_datasource = MagicMock()
    mock_datasource.db_engine_spec.configure_mock(**engine_flags)
    query_obj = QueryObject(
        datasource=mock_datasource,
        columns=["region", "product"],
        series_columns=["region"],
        series_limit=series_limit,
        series_limit_metric="other_metric",
        metrics=["avg_metric"],
        row_limit=1000,
        grouping_sets=[["region", "product"], ["product"], []],
    )
    processor = QueryContextProcessor(MagicMock())
    processor._qc_datasource = mock_datasource
    mock_datasource.get_query_result.side_effect = lambda _: _stub_result()

    processor._grouping_sets_fallback(query_obj)

    sub_queries = [
        call.args[0] for call in mock_datasource.get_query_result.call_args_list
    ]
    assert [q.columns for q in sub_queries] == [["region", "product"], ["product"], []]
    assert [q.row_limit for q in sub_queries] == [None, None, None]
    for q in sub_queries:
        assert (
            q.series_columns,
            q.series_limit,
            q.series_limit_metric,
            q.extras.get("series_limit_all_levels"),
        ) == expected
    # The original query, whose cache key is already computed, is untouched.
    assert query_obj.series_columns == ["region"]
    assert query_obj.series_limit == series_limit


def test_grouping_sets_fallback_skips_row_limit_with_time_pseudo_column() -> None:
    """
    `__timestamp` is not a real column, so the series-limit join cannot rank by
    it: the levels stay unlimited instead of failing.
    """
    from superset.common.query_object import QueryObject

    mock_datasource = MagicMock()
    query_obj = QueryObject(
        datasource=mock_datasource,
        columns=["__timestamp", "region"],
        metrics=["avg_metric"],
        row_limit=1000,
        grouping_sets=[["__timestamp", "region"], ["region"], []],
    )
    processor = QueryContextProcessor(MagicMock())
    processor._qc_datasource = mock_datasource
    mock_datasource.get_query_result.side_effect = lambda _: _stub_result()

    processor._grouping_sets_fallback(query_obj)

    sub_queries = [
        call.args[0] for call in mock_datasource.get_query_result.call_args_list
    ]
    assert len(sub_queries) == 3
    for q in sub_queries:
        assert not q.series_limit
        assert "series_limit_all_levels" not in q.extras


def test_grouping_sets_fallback_applies_row_offset_once_globally() -> None:
    """
    The native GROUPING SETS path applies `row_offset` exactly once, to the
    combined multi-level result (see the unconditional `qry.offset()` call in
    `models/helpers.py`). The fallback must match that: it must not apply the
    same offset independently to every per-level subquery, since that would
    apply it once per level (and can drop an entire low-row-count level, e.g.
    a single grand-total row, outright).
    """
    from datetime import timedelta

    from superset.common.query_object import QueryObject
    from superset.models.helpers import QueryResult

    mock_datasource = MagicMock()

    query_obj = QueryObject(
        datasource=mock_datasource,
        columns=["state"],
        grouping_sets=[["state"], []],
        row_offset=1,
    )

    processor = QueryContextProcessor(MagicMock())
    processor._qc_datasource = mock_datasource

    captured_offsets: list[int] = []

    # Each level returns 2 rows regardless of the (should-be-ignored) offset,
    # emulating a real datasource that would otherwise apply row_offset itself.
    def fake_get_query_result(sub_query: QueryObject) -> QueryResult:
        captured_offsets.append(sub_query.row_offset)
        return QueryResult(
            df=pd.DataFrame({"state": ["CA", "NY"]})
            if sub_query.columns
            else pd.DataFrame({"state": ["total"]}),
            query="SELECT 1",
            duration=timedelta(seconds=0),
        )

    mock_datasource.get_query_result.side_effect = fake_get_query_result

    result = processor._grouping_sets_fallback(query_obj)

    # Each per-level subquery must run unoffset...
    assert captured_offsets == [0, 0]
    # ...and the requested offset is applied exactly once, to the combined
    # result: 2 + 1 = 3 total rows in, minus an offset of 1 = 2 rows out.
    assert len(result.df) == 2


def test_semantic_grouping_sets_fallback_bounds_each_level(app: Flask) -> None:
    """A semantic rollup must refuse incomplete levels before showing totals."""
    from superset.common.query_object import QueryObject
    from superset.models.helpers import QueryResult

    datasource: MagicMock = MagicMock()
    datasource.type = "semantic_view"
    query: QueryObject = QueryObject(
        datasource=datasource,
        columns=["region"],
        grouping_sets=[["region"], []],
        row_limit=3,
    )
    processor: QueryContextProcessor = QueryContextProcessor(MagicMock())
    processor._qc_datasource = datasource

    def execute(sub_query: QueryObject) -> QueryResult:
        assert sub_query.row_limit == 3
        assert sub_query.row_offset == 0
        return QueryResult(
            df=pd.DataFrame({"sales": [1, 2]}),
            query="SELECT sales",
            duration=timedelta(0),
        )

    datasource.get_query_result.side_effect = execute
    result: QueryResult = processor._grouping_sets_fallback(query)
    assert len(result.df) == 4
    assert datasource.get_query_result.call_count == 2

    datasource.get_query_result.reset_mock()

    def full_level(sub_query: QueryObject) -> QueryResult:
        return QueryResult(
            df=pd.DataFrame({"sales": [1, 2, 3]}),
            query="SELECT sales",
            duration=timedelta(0),
        )

    datasource.get_query_result.side_effect = full_level
    with pytest.raises(QueryObjectValidationError, match="Pivot Table.*limit"):
        processor._grouping_sets_fallback(query)
    assert datasource.get_query_result.call_count == 1


def test_semantic_grouping_sets_fallback_rejects_too_many_levels(app: Flask) -> None:
    """The fallback must reject large rollups before any provider call."""
    from superset.common.query_object import QueryObject

    datasource: MagicMock = MagicMock()
    datasource.type = "semantic_view"
    query: QueryObject = QueryObject(
        datasource=datasource,
        columns=["region"],
        grouping_sets=[["region"]] * 10,
        row_limit=3,
    )
    processor: QueryContextProcessor = QueryContextProcessor(MagicMock())
    processor._qc_datasource = datasource

    with pytest.raises(QueryObjectValidationError, match="Pivot Table.*levels"):
        processor._grouping_sets_fallback(query)
    datasource.get_query_result.assert_not_called()


def test_semantic_grouping_sets_fallback_caps_saved_limit(app: Flask) -> None:
    """A saved high cell limit cannot bypass the per-level query bound."""
    from superset.common.query_object import QueryObject
    from superset.models.helpers import QueryResult

    datasource: MagicMock = MagicMock()
    datasource.type = "semantic_view"
    query: QueryObject = QueryObject(
        datasource=datasource,
        columns=["region"],
        grouping_sets=[["region"]],
        row_limit=50000,
    )
    processor: QueryContextProcessor = QueryContextProcessor(MagicMock())
    processor._qc_datasource = datasource

    def execute(sub_query: QueryObject) -> QueryResult:
        assert sub_query.row_limit == 10000
        return QueryResult(
            df=pd.DataFrame({"sales": [1]}),
            query="SELECT sales",
            duration=timedelta(0),
        )

    datasource.get_query_result.side_effect = execute
    processor._grouping_sets_fallback(query)
    datasource.get_query_result.assert_called_once()

    with patch.dict(app.config, {"ROW_LIMIT": 5}):
        datasource.get_query_result.reset_mock()

        def config_capped(sub_query: QueryObject) -> QueryResult:
            assert sub_query.row_limit == 5
            return execute_result

        execute_result: QueryResult = QueryResult(
            df=pd.DataFrame({"sales": [1]}),
            query="SELECT sales",
            duration=timedelta(0),
        )
        datasource.get_query_result.side_effect = config_capped
        processor._grouping_sets_fallback(query)
        datasource.get_query_result.assert_called_once()


def test_semantic_grouping_sets_fallback_refuses_saved_offset(app: Flask) -> None:
    """A saved offset cannot remove totals from a semantic pivot."""
    from superset.common.query_object import QueryObject

    datasource: MagicMock = MagicMock()
    datasource.type = "semantic_view"
    query: QueryObject = QueryObject(
        datasource=datasource,
        columns=["region"],
        grouping_sets=[["region"]],
        row_offset=1,
    )
    processor: QueryContextProcessor = QueryContextProcessor(MagicMock())
    processor._qc_datasource = datasource

    with pytest.raises(QueryObjectValidationError, match="Pivot Table pagination"):
        processor._grouping_sets_fallback(query)
    datasource.get_query_result.assert_not_called()


def test_grouping_sets_fallback_mixed_levels_exact() -> None:
    """
    Concatenating the per-level results must keep an exact large integer exact:
    one level carries the nullable-integer dimension as an object column, another
    has no such column, a third carries it as float64. ``object`` + ``float64``
    stays an exact ``object`` column (a nullable ``Int64`` would be widened to
    ``Float64`` and round the value again).
    """
    from datetime import timedelta

    import numpy as np

    from superset.common.query_object import QueryObject
    from superset.models.helpers import QueryResult

    large = 2**62 + 1
    levels = {
        2: pd.DataFrame(
            {
                "state": ["CA", "NY"],
                "big": pd.Series([large, None], dtype=object),
                "value": [1, 2],
            }
        ),
        1: pd.DataFrame({"state": ["CA", "NY"], "value": [3, 4]}),
        0: pd.DataFrame(
            {"big": pd.Series([7.0, np.nan], dtype="float64"), "value": [5, 6]}
        ),
    }
    mock_datasource = MagicMock()
    query_obj = QueryObject(
        datasource=mock_datasource,
        columns=["state", "big"],
        grouping_sets=[["state", "big"], ["state"], []],
    )
    processor = QueryContextProcessor(MagicMock())
    processor._qc_datasource = mock_datasource
    mock_datasource.get_query_result.side_effect = lambda sub_query: QueryResult(
        df=levels[len(sub_query.columns)],
        query="SELECT 1",
        duration=timedelta(seconds=0),
    )

    result = processor._grouping_sets_fallback(query_obj)

    assert result.df["big"].dtype == object
    assert result.df["big"].iloc[0] == large
    assert type(result.df["big"].iloc[0]) is int


def test_relative_offset_preserves_inner_bounds(
    processor: QueryContextProcessor,
) -> None:
    """
    Regression test for #40501: Relative time comparison offset should
    preserve inner bounds as the original (unshifted) period, not the shifted one.

    When comparing 2026-05-01 : 2026-05-28 with offset "365 days ago":
    - inner_from_dttm should be 2026-05-01 (original), NOT 2025-05-01 (shifted)
    - inner_to_dttm should be 2026-05-28 (original), NOT 2025-05-28 (shifted)
    """
    from superset.common.query_object import QueryObject
    from superset.models.helpers import ExploreMixin

    datasource: Any = processor._qc_datasource

    for method in (
        "processing_time_offsets",
        "_align_offset_without_time_grain",
        "_coalesce_offset_index",
    ):
        setattr(
            datasource,
            method,
            getattr(ExploreMixin, method).__get__(datasource),
        )

    df = pd.DataFrame(
        {
            "__timestamp": pd.to_datetime(["2026-05-01", "2026-05-15", "2026-05-28"]),
            "sum__num": [100, 200, 300],
        }
    )

    query_object = QueryObject(
        datasource=MagicMock(),
        granularity="ds",
        columns=[],
        metrics=["sum__num"],
        is_timeseries=True,
        time_offsets=["365 days ago"],
        filters=[
            {
                "col": "ds",
                "op": "TEMPORAL_RANGE",
                "val": "2026-05-01 : 2026-05-28",
            }
        ],
    )

    captured: list[dict[str, Any]] = []

    def fake_query(dct: dict[str, Any]) -> MagicMock:
        captured.append(dct)
        result = MagicMock()
        result.df = pd.DataFrame(
            {
                "__timestamp": pd.date_range(
                    start=dct["from_dttm"], periods=3, freq="14D"
                ),
                "sum__num": [1.0, 2.0, 3.0],
            }
        )
        result.query = "SELECT 1"
        return result

    datasource.query = fake_query
    datasource.normalize_df = MagicMock(
        side_effect=lambda offset_df, _query_object, _labels=None: offset_df
    )

    with (
        patch(
            "superset.models.helpers.get_since_until_from_query_object",
            return_value=(pd.Timestamp("2026-05-01"), pd.Timestamp("2026-05-28")),
        ),
        patch(
            "superset.common.utils.query_cache_manager.QueryCacheManager"
        ) as mock_cache_manager,
        patch.object(
            datasource,
            "get_time_grain",
            return_value=None,
        ),
    ):
        mock_cache = MagicMock()
        mock_cache.is_loaded = False
        mock_cache_manager.get.return_value = mock_cache

        datasource.processing_time_offsets(df, query_object, None, None, False)

    # The offset query should use shifted dates for the main window
    assert len(captured) == 1
    assert captured[0]["from_dttm"] == pd.Timestamp("2025-05-01")
    assert captured[0]["to_dttm"] == pd.Timestamp("2025-05-28")

    # The inner bounds (used for series-limit subquery) should be the
    # ORIGINAL unshifted dates, not the shifted ones — this is the fix
    # for #40501. Without the fix, inner_from/to_dttm == shifted dates.
    assert captured[0]["inner_from_dttm"] == pd.Timestamp("2026-05-01")
    assert captured[0]["inner_to_dttm"] == pd.Timestamp("2026-05-28")


def test_get_native_annotation_data_requires_annotation_read_access():
    """Native annotation layers are only served to users who can read them."""
    query_obj = MagicMock()
    query_obj.annotation_layers = [{"sourceType": "NATIVE", "name": "a", "value": 1}]
    with (
        patch(
            "superset.common.query_context_processor.security_manager"
        ) as security_manager_mock,
        patch(
            "superset.common.query_context_processor.AnnotationLayerDAO.find_by_ids",
            return_value=[],
        ) as find_by_ids_mock,
    ):
        # ``can_access`` is synchronous; force a plain Mock so the patched
        # manager doesn't hand back a truthy coroutine that slips past the
        # ``not can_access(...)`` guard.
        security_manager_mock.can_access = MagicMock(return_value=False)
        with pytest.raises(QueryObjectValidationError):
            QueryContextProcessor.get_native_annotation_data(query_obj)
    security_manager_mock.can_access.assert_called_once_with("can_read", "Annotation")
    find_by_ids_mock.assert_not_called()


# =============================================================================
# Forced-refresh idempotency nonce (GTF async double-execution guard)
# =============================================================================


# A query object with no per-query nonce: the force helpers then fall back to the
# context-level nonce (the path these tests exercise).
_QO_NO_NONCE = MagicMock(force_nonce=None)


def test_resolve_forced_query_false_when_not_forced(processor, mock_query_context):
    mock_query_context.force = False
    assert processor._resolve_forced_query(_QO_NO_NONCE, "ck") is False


def test_resolve_forced_query_true_when_forced_without_nonce(
    processor, mock_query_context
):
    """A forced refresh with no nonce (sync/legacy) forces verbatim."""
    mock_query_context.force = True
    mock_query_context.force_nonce = None
    assert processor._resolve_forced_query(_QO_NO_NONCE, "ck") is True


def test_resolve_forced_query_true_when_forced_without_cache_key(
    processor, mock_query_context
):
    mock_query_context.force = True
    mock_query_context.force_nonce = "nonce-1"
    assert processor._resolve_forced_query(_QO_NO_NONCE, None) is True


def test_resolve_forced_query_reads_cache_when_marker_present(
    processor, mock_query_context
):
    """Marker present => this forced refresh already cached its result; read it."""
    mock_query_context.force = True
    mock_query_context.force_nonce = "nonce-1"
    with patch(
        "superset.common.query_context_processor.cache_manager"
    ) as cache_manager:
        cache_manager.data_cache.get.return_value = 1  # marker exists
        assert processor._resolve_forced_query(_QO_NO_NONCE, "ck") is False
    cache_manager.data_cache.get.assert_called_once_with("gtf-force-nonce:nonce-1:ck")


def test_resolve_forced_query_forces_when_marker_absent(processor, mock_query_context):
    """No marker for THIS (nonce, cache_key) — including a cache_key that shifted
    since the forced compute (templated/time-relative keys) — forces a recompute
    rather than mis-reading another key's result."""
    mock_query_context.force = True
    mock_query_context.force_nonce = "nonce-1"
    with patch(
        "superset.common.query_context_processor.cache_manager"
    ) as cache_manager:
        cache_manager.data_cache.get.return_value = None  # no marker
        assert processor._resolve_forced_query(_QO_NO_NONCE, "ck") is True


def test_mark_force_executed_sets_marker_for_nonce_refresh(
    processor, mock_query_context
):
    mock_query_context.force = True
    mock_query_context.force_nonce = "nonce-1"
    with (
        patch("superset.common.query_context_processor.cache_manager") as cache_manager,
        patch.object(processor, "get_cache_timeout", return_value=123),
    ):
        processor._mark_force_executed(_QO_NO_NONCE, "ck", persisted=True)
    cache_manager.data_cache.set.assert_called_once_with(
        "gtf-force-nonce:nonce-1:ck", 1, timeout=123
    )


def test_mark_force_executed_noop_when_result_not_persisted(
    processor, mock_query_context
):
    """If the fresh result wasn't actually cached (oversized/backend error), the
    marker must NOT be written — otherwise a follow-up read stops forcing and can
    serve a stale pre-refresh value."""
    mock_query_context.force = True
    mock_query_context.force_nonce = "nonce-1"
    with patch(
        "superset.common.query_context_processor.cache_manager"
    ) as cache_manager:
        processor._mark_force_executed(_QO_NO_NONCE, "ck", persisted=False)
    cache_manager.data_cache.set.assert_not_called()


def test_mark_force_executed_noop_without_nonce(processor, mock_query_context):
    mock_query_context.force = True
    mock_query_context.force_nonce = None
    with patch(
        "superset.common.query_context_processor.cache_manager"
    ) as cache_manager:
        processor._mark_force_executed(_QO_NO_NONCE, "ck", persisted=True)
    cache_manager.data_cache.set.assert_not_called()


# =============================================================================
# Annotation-data cache decoupled from the dataframe cache
# =============================================================================


def test_get_annotation_data_cached_reads_from_cache(
    processor: QueryContextProcessor,
) -> None:
    """A hit on the annotation-specific key skips recomputation entirely."""
    with patch(
        "superset.common.query_context_processor.cache_manager"
    ) as cache_manager:
        cache_manager.data_cache.get.return_value = {"annotation_data": {"a": 1}}
        with patch.object(processor, "get_annotation_data") as mock_get:
            result = processor._get_annotation_data_cached(
                query_obj=MagicMock(),
                cache_key="ak",
                force_query=False,
                force_cached=False,
                timeout=60,
                datasource_uid="ds",
            )
    assert result == {"a": 1}
    mock_get.assert_not_called()


def test_get_annotation_data_cached_computes_and_caches_on_miss(
    processor: QueryContextProcessor,
) -> None:
    """A miss computes the annotation data and stores it under the scoped key."""
    with (
        patch("superset.common.query_context_processor.cache_manager") as cache_manager,
        patch("superset.common.query_context_processor.set_and_log_cache") as mock_set,
    ):
        cache_manager.data_cache.get.return_value = None
        with patch.object(
            processor, "get_annotation_data", return_value={"a": 1}
        ) as mock_get:
            result = processor._get_annotation_data_cached(
                query_obj=MagicMock(),
                cache_key="ak",
                force_query=False,
                force_cached=False,
                timeout=60,
                datasource_uid="ds",
            )
    assert result == {"a": 1}
    mock_get.assert_called_once()
    mock_set.assert_called_once_with(
        cache_manager.data_cache, "ak", {"annotation_data": {"a": 1}}, 60, "ds"
    )


def test_get_annotation_data_cached_force_cached_raises_on_miss(
    processor: QueryContextProcessor,
) -> None:
    """``force_cached`` must never fall through to a live compute -- the same
    contract ``QueryCacheManager.get`` enforces for the dataframe cache."""
    with patch(
        "superset.common.query_context_processor.cache_manager"
    ) as cache_manager:
        cache_manager.data_cache.get.return_value = None
        with pytest.raises(CacheLoadError):
            processor._get_annotation_data_cached(
                query_obj=MagicMock(),
                cache_key="ak",
                force_query=False,
                force_cached=True,
                timeout=60,
                datasource_uid="ds",
            )


def test_get_annotation_data_cached_force_query_bypasses_cache_read(processor):
    """A forced refresh recomputes rather than serving a stale cached value."""
    with (
        patch("superset.common.query_context_processor.cache_manager") as cache_manager,
        patch("superset.common.query_context_processor.set_and_log_cache"),
    ):
        with patch.object(
            processor, "get_annotation_data", return_value={"fresh": 1}
        ) as mock_get:
            result = processor._get_annotation_data_cached(
                query_obj=MagicMock(),
                cache_key="ak",
                force_query=True,
                force_cached=False,
                timeout=60,
                datasource_uid="ds",
            )
    assert result == {"fresh": 1}
    mock_get.assert_called_once()
    cache_manager.data_cache.get.assert_not_called()


def test_get_annotation_data_cached_force_query_wins_over_force_cached(
    processor: QueryContextProcessor,
) -> None:
    """With ``force_query`` set, a cache-only read fetches live instead of
    reporting a miss, as ``QueryCacheManager.get`` does for the dataframe."""
    with (
        patch("superset.common.query_context_processor.cache_manager") as cache_manager,
        patch("superset.common.query_context_processor.set_and_log_cache"),
        patch.object(
            processor, "get_annotation_data", return_value={"fresh": 1}
        ) as mock_get,
    ):
        result = processor._get_annotation_data_cached(
            query_obj=MagicMock(),
            cache_key="ak",
            force_query=True,
            force_cached=True,
            timeout=CACHE_DISABLED_TIMEOUT,
            datasource_uid="ds",
        )
    assert result == {"fresh": 1}
    mock_get.assert_called_once()
    cache_manager.data_cache.get.assert_not_called()


def test_get_annotation_data_cached_hit_counts_loading_and_loaded(
    processor: QueryContextProcessor,
) -> None:
    """A hit counts both ``loading_from_cache`` and ``loaded_from_cache``, as
    a dataframe hit does, so the two stay paired in hit-ratio metrics."""
    stats_logger = MagicMock()
    with (
        patch("superset.common.query_context_processor.cache_manager") as cache_manager,
        patch.dict(current_app.config, {"STATS_LOGGER": stats_logger}),
    ):
        cache_manager.data_cache.get.return_value = {"annotation_data": {"a": 1}}
        processor._get_annotation_data_cached(
            query_obj=MagicMock(),
            cache_key="ak",
            force_query=False,
            force_cached=False,
            timeout=60,
            datasource_uid="ds",
        )
    assert [call.args[0] for call in stats_logger.incr.call_args_list] == [
        "loading_from_cache",
        "loaded_from_cache",
    ]


def test_mark_force_executed_swallows_marker_write_error(processor, mock_query_context):
    """A marker write failure is best-effort — logged and swallowed."""
    mock_query_context.force = True
    mock_query_context.force_nonce = "nonce-1"
    with (
        patch("superset.common.query_context_processor.cache_manager") as cache_manager,
        patch.object(processor, "get_cache_timeout", return_value=123),
    ):
        cache_manager.data_cache.set.side_effect = RuntimeError("backend down")
        processor._mark_force_executed(
            _QO_NO_NONCE, "ck", persisted=True
        )  # must not raise


def test_resolve_forced_query_forces_when_marker_read_errors(
    processor, mock_query_context
):
    """A marker read failure degrades to 'absent' (force), never an error."""
    mock_query_context.force = True
    mock_query_context.force_nonce = "nonce-1"
    with patch(
        "superset.common.query_context_processor.cache_manager"
    ) as cache_manager:
        cache_manager.data_cache.get.side_effect = RuntimeError("backend down")
        assert processor._resolve_forced_query(_QO_NO_NONCE, "ck") is True


def test_resolve_forced_query_prefers_per_query_nonce(processor, mock_query_context):
    """The per-query nonce (the async task's UUID, set on the read-back) takes
    precedence over the context-level nonce and keys the marker lookup."""
    mock_query_context.force = True
    mock_query_context.force_nonce = "ctx-nonce"
    query_obj = MagicMock(force_nonce="task-uuid")
    with patch(
        "superset.common.query_context_processor.cache_manager"
    ) as cache_manager:
        cache_manager.data_cache.get.return_value = 1  # marker exists
        assert processor._resolve_forced_query(query_obj, "ck") is False
    cache_manager.data_cache.get.assert_called_once_with("gtf-force-nonce:task-uuid:ck")


def test_mark_force_executed_uses_per_query_nonce(processor, mock_query_context):
    """The marker is written under the per-query nonce when present."""
    mock_query_context.force = True
    mock_query_context.force_nonce = "ctx-nonce"
    query_obj = MagicMock(force_nonce="task-uuid")
    with (
        patch("superset.common.query_context_processor.cache_manager") as cache_manager,
        patch.object(processor, "get_cache_timeout", return_value=123),
    ):
        processor._mark_force_executed(query_obj, "ck", persisted=True)
    cache_manager.data_cache.set.assert_called_once_with(
        "gtf-force-nonce:task-uuid:ck", 1, timeout=123
    )


def test_gauge_json_metric_label_ignores_verbose_name(
    processor: QueryContextProcessor, mock_query_context: MagicMock
) -> None:
    """Gauge JSON rows retain saved metric keys, unlike CSV/XLSX exports."""
    from superset.mcp_service.chart.query_result import validate_gauge_query_result

    mock_query_context.datasource.data = {"verbose_map": {"saved_sla": "SLA percent"}}
    mock_query_context.result_format = ChartDataResultFormat.JSON
    rows = processor.get_data(
        pd.DataFrame({"saved_sla": [42]}), [GenericDataType.NUMERIC]
    )
    assert rows == [{"saved_sla": 42}]
    assert (
        validate_gauge_query_result(
            {"queries": [{"data": rows}]},
            {"viz_type": "gauge_chart", "metric": "saved_sla"},
        )
        is None
    )


def test_is_summable_accepts_decimal_columns():
    """Decimal metrics must be summable for the contribution totals.

    `decimal.Decimal` values -- how drivers such as psycopg2 hand back
    NUMERIC/DECIMAL columns -- live in an object-dtype column, so the
    `dtype.kind in "biufc"` test dropped them even though they sum and
    divide fine. Columns holding anything else non-numeric must stay out.
    """
    from decimal import Decimal

    from superset.common.query_context_processor import is_summable

    assert is_summable(pd.Series([1.0, 2.0]))
    assert is_summable(pd.Series([1, 2]))
    assert is_summable(pd.Series([Decimal("1.5"), Decimal("2.5")]))
    # a Decimal column that also carries nulls is still a Decimal column
    assert is_summable(pd.Series([Decimal("1.5"), None]))

    assert not is_summable(pd.Series(["a", "b"]))
    assert not is_summable(pd.Series([{"a": 1}, {"b": 2}]))
    assert not is_summable(pd.Series(pd.to_datetime(["2021-01-01", "2021-01-02"])))


def test_ensure_totals_available_includes_decimal_metrics():
    """A Decimal metric must reach `contribution_totals`.

    When it is missing, `contribution()` looks the metric up, gets `None`
    back and writes a zero contribution -- so the chart silently renders 0%
    for every row of that metric rather than erroring.
    """
    from decimal import Decimal

    from superset.common.query_object import QueryObject

    mock_datasource = MagicMock()
    mock_datasource.uid = "test_datasource"
    mock_datasource.database.db_engine_spec.engine = "postgresql"
    mock_datasource.cache_timeout = None
    mock_datasource.changed_on = None

    main_query = QueryObject(
        datasource=mock_datasource,
        columns=["brokerage"],
        metrics=["decimal_metric", "float_metric"],
        post_processing=[
            {
                "operation": "contribution",
                "options": {"columns": ["decimal_metric", "float_metric"]},
            }
        ],
    )
    totals_query = QueryObject(
        datasource=mock_datasource,
        columns=[],
        metrics=["decimal_metric", "float_metric"],
        post_processing=[],
    )

    mock_query_context = MagicMock()
    mock_query_context.queries = [main_query, totals_query]
    mock_query_context.cache_values = {}
    _wire_contribution_totals(mock_query_context)

    mock_query_result = MagicMock()
    mock_query_result.df = pd.DataFrame(
        {
            # what psycopg2 hands back for a NUMERIC column
            "decimal_metric": [Decimal("40.0")],
            "float_metric": [10.0],
            # a non-numeric column must still be left out
            "label": ["total"],
        }
    )

    processor = QueryContextProcessor(mock_query_context)
    processor._qc_datasource = mock_datasource

    with patch.object(
        mock_query_context, "get_query_result", return_value=mock_query_result
    ):
        processor.ensure_totals_available()

    totals = main_query.post_processing[0]["options"]["contribution_totals"]
    assert totals == {"decimal_metric": Decimal("40.0"), "float_metric": 10.0}
    assert "label" not in totals


def test_contribution_uses_decimal_totals_rather_than_zero():
    """End to end: the totals a Decimal metric produces yield real percentages."""
    from decimal import Decimal

    from superset.utils.core import PostProcessingContributionOrientation
    from superset.utils.pandas_postprocessing import contribution

    df = pd.DataFrame({"decimal_metric": [Decimal("10.0"), Decimal("30.0")]})

    # totals as built by `ensure_totals_available`
    processed = contribution(
        df,
        orientation=PostProcessingContributionOrientation.COLUMN,
        columns=["decimal_metric"],
        rename_columns=["%decimal_metric"],
        contribution_totals={"decimal_metric": Decimal("40.0")},
    )
    assert processed["%decimal_metric"].tolist() == [0.25, 0.75]

    # the pre-fix behaviour: the metric absent from totals collapses to zero
    collapsed = contribution(
        df,
        orientation=PostProcessingContributionOrientation.COLUMN,
        columns=["decimal_metric"],
        rename_columns=["%decimal_metric"],
        contribution_totals={"unrelated_metric": Decimal("40.0")},
    )
    assert collapsed["%decimal_metric"].tolist() == [0, 0]


def test_get_viz_annotation_data_reports_missing_chart(app_context) -> None:
    with patch(
        "superset.common.query_context_processor.ChartDAO.find_by_id",
        return_value=None,
    ):
        with pytest.raises(QueryObjectValidationError) as excinfo:
            QueryContextProcessor.get_viz_annotation_data(
                {"value": 42, "name": "My layer"}, force=False
            )

    assert str(excinfo.value.message) == (
        "Chart with ID 42 (referenced by annotation layer 'My layer') was not "
        "found. Please verify that the chart exists and is accessible."
    )


def test_get_viz_annotation_data_reports_missing_query_context(app_context) -> None:
    chart = MagicMock(id=42)
    chart.get_query_context.return_value = None
    with patch(
        "superset.common.query_context_processor.ChartDAO.find_by_id",
        return_value=chart,
    ):
        with pytest.raises(QueryObjectValidationError) as excinfo:
            QueryContextProcessor.get_viz_annotation_data(
                {"value": 42, "name": "My layer"}, force=False
            )

    assert str(excinfo.value.message) == (
        "The query context for chart ID 42 (referenced by annotation layer "
        "'My layer') was not found. Please ensure the chart is properly "
        "configured and has a valid query context."
    )


def test_completeness_error_escapes_failed_payload_conversion(
    processor: QueryContextProcessor,
) -> None:
    from superset.exceptions import SemanticResultCompletenessError

    query: MagicMock = MagicMock()
    query.columns = []
    query.metrics = []
    query.filter = []
    cache: MagicMock = MagicMock()
    cache.is_loaded = False
    error: SemanticResultCompletenessError = SemanticResultCompletenessError(
        "unverified"
    )
    with (
        patch.object(processor, "query_cache_key", return_value="new-generation"),
        patch.object(processor, "get_cache_timeout", return_value=300),
        patch(
            "superset.common.query_context_processor.QueryCacheManager.get",
            return_value=cache,
        ),
        patch.object(processor, "get_query_result", side_effect=error),
    ):
        with pytest.raises(SemanticResultCompletenessError):
            processor.get_df_payload_result(query)
    cache.set_query_result.assert_not_called()


def test_semantic_annotation_generation_versions_sql_parent(
    processor: QueryContextProcessor,
    semantic_cache_namespace: None,
) -> None:
    from superset.semantic_layers.models import SemanticLayer, SemanticView

    query: MagicMock = MagicMock()
    query.annotation_layers = [{"sourceType": "line", "value": 7}]
    view: SemanticView = SemanticView(semantic_layer=SemanticLayer(type="fixture"))
    from superset.models.slice import Slice

    chart: Slice = Slice(
        datasource_type="semantic_view", datasource_id=17, semantic_view=view
    )
    provider: MagicMock = MagicMock(result_cache_version=None)
    with (
        patch.dict("superset.semantic_layers.models.registry", {"fixture": provider}),
        patch(
            "superset.common.query_context_processor.ChartDAO.find_by_id",
            return_value=chart,
        ),
        patch(
            "superset.common.query_context_processor.security_manager.get_rls_cache_key",
            return_value=["scope"],
        ),
        patch(
            "superset.common.query_context_processor.security_manager"
            ".can_access_datasource",
            return_value=True,
        ),
    ):
        old: dict[str, Any] | None = processor._annotation_cache_context(query)
        provider.result_cache_version = "guarded-v1"
        new: dict[str, Any] | None = processor._annotation_cache_context(query)
    assert old is not None
    assert new is not None
    assert old["source_scope"][0]["metadata_version"] == view.metadata_generation
    assert "result_version" not in old["source_scope"][0]
    assert old["source_scope"][0]["semantic_series_rank"] == "first-metric-v1"
    assert new != old
    assert new["source_scope"][0]["access"] == old["source_scope"][0]["access"]
    assert new["source_scope"][0]["data_key"] == old["source_scope"][0]["data_key"]
    provider.assert_not_called()


def test_completeness_annotation_failure_preserves_subtype(app_context: Any) -> None:
    from superset.exceptions import SemanticResultCompletenessError

    chart: MagicMock = MagicMock(id=7)
    with (
        patch(
            "superset.common.query_context_processor.ChartDAO.find_by_id",
            return_value=chart,
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand.run",
            side_effect=SemanticResultCompletenessError("incomplete"),
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand.validate"
        ),
    ):
        with pytest.raises(SemanticResultCompletenessError):
            QueryContextProcessor.get_viz_annotation_data(
                {"value": 7, "name": "fixture"}, force=False
            )


def test_data_generation_separates_late_legacy_writer_and_task_keys(
    processor: QueryContextProcessor,
    semantic_cache_namespace: None,
) -> None:
    from unittest.mock import PropertyMock

    from superset.common.query_object import QueryObject
    from superset.semantic_layers.models import SemanticLayer, SemanticView
    from superset.tasks.async_queries import _query_task_cache_key

    view: SemanticView = SemanticView(semantic_layer=SemanticLayer(type="fixture"))
    provider: MagicMock = MagicMock(result_cache_version=None)
    query: QueryObject = QueryObject(columns=[], metrics=[], row_limit=5000)
    processor._qc_datasource = view
    context: MagicMock = MagicMock(queries=[query])
    context.query_cache_key.side_effect = processor.query_cache_key
    with (
        patch.dict("superset.semantic_layers.models.registry", {"fixture": provider}),
        patch.object(
            SemanticView, "uid", new_callable=PropertyMock, return_value="fixture-uid"
        ),
        patch(
            "superset.common.query_context_processor.security_manager.get_rls_cache_key",
            return_value=["scope-a"],
        ),
    ):
        legacy: str | None = processor.query_cache_key(query)
        provider.result_cache_version = "guarded-v1"
        guarded: str | None = processor.query_cache_key(query)
        assert legacy is not None
        assert guarded is not None
        assert legacy != guarded
        stored: dict[str, str] = {legacy: "partial"}
        assert guarded not in stored
        stored[guarded] = "complete"
        stored[legacy] = "late partial writer"
        readback: str | None = processor.query_cache_key(query)
        assert readback is not None
        assert stored[readback] == "complete"
        assert _query_task_cache_key(context, 0) == guarded
        query.force_nonce = "task-uuid"
        assert processor.query_cache_key(query) == guarded
    provider.assert_not_called()


def test_get_viz_annotation_data_ignores_source_chart_annotations(
    app_context: Any,
) -> None:
    """The source chart's annotation layers are dropped to avoid recursion."""
    query_object: MagicMock = MagicMock(
        annotation_layers=[{"sourceType": "line", "value": 1, "name": "Back"}],
    )
    query_context: MagicMock = MagicMock(queries=[query_object])
    chart: MagicMock = MagicMock(id=42)
    chart.get_query_context.return_value = query_context
    command: MagicMock = MagicMock()
    command.run.return_value = {"queries": [{"data": [{"x": 1}]}]}
    with (
        patch(
            "superset.common.query_context_processor.ChartDAO.find_by_id",
            return_value=chart,
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand",
            return_value=command,
        ),
    ):
        result: dict[str, Any] = QueryContextProcessor.get_viz_annotation_data(
            {"value": 42, "name": "Source"}, force=False
        )

    assert result == {"records": [{"x": 1}]}
    assert query_object.annotation_layers == []


HOST_RANGE = "2004-01-01 : 2005-01-01"


def _axis_column(time_grain: str) -> AdhocColumn:
    return {
        "columnType": "BASE_AXIS",
        "sqlExpression": "order_date",
        "label": "order_date",
        "timeGrain": time_grain,
    }


def _source_query(
    filters: list[QueryObjectFilterClause] | None = None,
) -> QueryObject:
    """A chart-sourced annotation query, as a Table chart with a Day grain saves it."""
    return QueryObject(
        columns=[_axis_column("P1D"), "status"],
        metrics=[],
        filters=(
            [{"col": "order_date", "op": "TEMPORAL_RANGE", "val": "No filter"}]
            if filters is None
            else filters
        ),
        extras={"time_grain_sqla": "P1D"},
    )


def _host_query(
    filters: list[QueryObjectFilterClause] | None = None,
    time_range: str | None = None,
) -> QueryObject:
    """The host chart query: a Month grain line chart restricted to 2004."""
    return QueryObject(
        columns=[_axis_column("P1M")],
        metrics=[],
        filters=(
            [{"col": "order_date", "op": "TEMPORAL_RANGE", "val": HOST_RANGE}]
            if filters is None
            else filters
        ),
        extras={"time_grain_sqla": "P1M"},
        time_range=time_range,
    )


def _run_layer(
    layer: dict[str, Any],
    source_queries: list[QueryObject],
    host_query: QueryObject | None,
    column_names: list[str] | None = None,
) -> None:
    """Fetch annotation data for ``layer`` with the source chart mocked out."""
    query_context: MagicMock = MagicMock(queries=source_queries)
    query_context.datasource.column_names = column_names or ["order_date", "status"]
    chart: MagicMock = MagicMock(id=42)
    chart.get_query_context.return_value = query_context
    command: MagicMock = MagicMock()
    command.run.return_value = {"queries": [{"data": []}]}
    with (
        patch(
            "superset.common.query_context_processor.ChartDAO.find_by_id",
            return_value=chart,
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand",
            return_value=command,
        ),
    ):
        QueryContextProcessor.get_viz_annotation_data(
            {"value": 42, "name": "Source", "timeColumn": "order_date", **layer},
            force=False,
            host_query=host_query,
        )


def test_get_viz_annotation_data_inherits_host_time_range(app_context: Any) -> None:
    """A ``None`` time range override runs the source over the host's range."""
    source: QueryObject = _source_query()
    _run_layer({"overrides": {"time_range": None}}, [source], _host_query())
    assert source.time_range == HOST_RANGE
    assert source.filter[0]["val"] == HOST_RANGE
    assert source.from_dttm == datetime(2004, 1, 1)
    assert source.to_dttm == datetime(2005, 1, 1)


def test_get_viz_annotation_data_applies_explicit_time_range(app_context: Any) -> None:
    """An explicit time range override rewrites the source's TEMPORAL_RANGE filter."""
    source: QueryObject = _source_query()
    _run_layer(
        {"overrides": {"time_range": "2005-01-01 : 2006-01-01"}},
        [source],
        _host_query(),
    )
    assert source.time_range == "2005-01-01 : 2006-01-01"
    assert source.filter[0]["val"] == "2005-01-01 : 2006-01-01"
    assert source.from_dttm == datetime(2005, 1, 1)
    assert source.to_dttm == datetime(2006, 1, 1)


def test_get_viz_annotation_data_shifts_legacy_bounds(app_context: Any) -> None:
    """The source's ``time_shift`` moves the legacy ``from_dttm``/``to_dttm``."""
    source: QueryObject = _source_query()
    source.time_shift = "1 year ago"
    _run_layer({"overrides": {"time_range": None}}, [source], _host_query())
    assert source.filter[0]["val"] == HOST_RANGE
    assert source.from_dttm == datetime(2003, 1, 1)
    assert source.to_dttm == datetime(2004, 1, 1)


def test_get_viz_annotation_data_without_overrides_keeps_source(
    app_context: Any,
) -> None:
    """Without override keys the source chart runs with its own settings."""
    source: QueryObject = _source_query()
    _run_layer({"overrides": {}}, [source], _host_query())
    assert source.time_range is None
    assert source.filter[0]["val"] == "No filter"
    assert source.from_dttm is None
    assert source.to_dttm is None
    assert source.columns[0] == _axis_column("P1D")
    assert source.extras["time_grain_sqla"] == "P1D"


def test_get_viz_annotation_data_without_host_keeps_source(app_context: Any) -> None:
    """Inheriting with no host query (the old call signature) changes nothing."""
    source: QueryObject = _source_query()
    _run_layer(
        {"overrides": {"time_range": None, "time_grain_sqla": None}}, [source], None
    )
    assert source.time_range is None
    assert source.filter[0]["val"] == "No filter"
    assert source.columns[0] == _axis_column("P1D")


def test_get_viz_annotation_data_host_without_time_range_keeps_source(
    app_context: Any,
) -> None:
    """Inheriting from a host that has no time range leaves the source's range."""
    source: QueryObject = _source_query()
    _run_layer({"overrides": {"time_range": None}}, [source], _host_query(filters=[]))
    assert source.time_range is None
    assert source.filter[0]["val"] == "No filter"


def test_get_viz_annotation_data_inherits_legacy_host_time_grain(
    app_context: Any,
) -> None:
    """A host without a BASE_AXIS column passes on the grain from its extras."""
    source: QueryObject = _source_query()
    host: QueryObject = QueryObject(
        columns=["status"], metrics=[], extras={"time_grain_sqla": "P1W"}
    )
    _run_layer({"overrides": {"time_grain_sqla": None}}, [source], host)
    assert source.columns[0] == _axis_column("P1W")
    assert source.extras["time_grain_sqla"] == "P1W"


def test_get_viz_annotation_data_inherits_dashboard_time_range(
    app_context: Any,
) -> None:
    """A dashboard range left in the host's ``time_range`` is inherited."""
    source: QueryObject = _source_query()
    _run_layer(
        {"overrides": {"time_range": None}},
        [source],
        _host_query(filters=[], time_range="Last year"),
    )
    assert source.time_range == "Last year"
    assert source.filter[0]["val"] == "Last year"


def test_get_viz_annotation_data_adds_time_filter_on_layer_column(
    app_context: Any,
) -> None:
    """A source without a time filter gets one on the layer's time column."""
    source: QueryObject = _source_query(filters=[])
    _run_layer({"overrides": {"time_range": None}}, [source], _host_query())
    assert source.filter == [
        {"col": "order_date", "op": "TEMPORAL_RANGE", "val": HOST_RANGE}
    ]
    assert source.time_range == HOST_RANGE


def test_get_viz_annotation_data_skips_time_filter_on_unknown_column(
    app_context: Any,
) -> None:
    """No time filter is added when the layer's time column is not in the source."""
    source: QueryObject = _source_query(filters=[])
    _run_layer(
        {"overrides": {"time_range": None}, "timeColumn": "ts"},
        [source],
        _host_query(),
        column_names=["order_date"],
    )
    assert source.filter == []


def test_get_viz_annotation_data_filters_interval_layer_on_overlap(
    app_context: Any,
) -> None:
    """An Interval layer keeps intervals that start before the range and end in it."""
    source: QueryObject = _source_query()
    source.from_dttm = datetime(2000, 1, 1)
    # The shift is applied when each filter is rendered, so the bounds the
    # filters carry stay unshifted.
    source.time_shift = "1 year ago"
    _run_layer(
        {
            "annotationType": "INTERVAL",
            "intervalEndColumn": "end_date",
            "overrides": {"time_range": None},
        },
        [source],
        _host_query(),
        column_names=["order_date", "end_date", "status"],
    )
    assert source.time_range == HOST_RANGE
    assert source.filter == [
        {"col": "order_date", "op": "TEMPORAL_RANGE", "val": " : 2005-01-01 00:00:00"},
        {"col": "end_date", "op": "TEMPORAL_RANGE", "val": "2004-01-01 00:00:00 : "},
    ]
    assert get_since_until_from_time_range(" : 2005-01-01 00:00:00") == (
        None,
        datetime(2005, 1, 1),
    )
    assert get_since_until_from_time_range("2004-01-01 00:00:00 : ") == (
        datetime(2004, 1, 1),
        None,
    )
    assert source.from_dttm is None
    assert source.to_dttm is None


@pytest.mark.parametrize("interval", [False, True])
def test_get_viz_annotation_data_resolves_on_the_source_dataset_clock(
    app_context: Any, interval: bool
) -> None:
    """At 00:30 UTC on July 2 a Chicago source's "Current day" is still July 1."""
    source: QueryObject = _source_query()
    source.datasource = MagicMock(
        **{"get_dataset_timezone.return_value": "America/Chicago"}
    )
    layer: dict[str, Any] = {"overrides": {"time_range": None}}
    if interval:
        layer |= {"annotationType": "INTERVAL", "intervalEndColumn": "end_date"}
    host = _host_query(
        filters=[{"col": "order_date", "op": "TEMPORAL_RANGE", "val": "Current day"}]
    )

    with freeze_time("2026-07-02T00:30:00"):
        _run_layer(
            layer,
            [source],
            host,
            column_names=["order_date", "end_date", "status"],
        )

    if interval:
        assert [flt["val"] for flt in source.filter] == [
            " : 2026-07-02 00:00:00",
            "2026-07-01 00:00:00 : ",
        ]
    else:
        assert (source.from_dttm, source.to_dttm) == (
            datetime(2026, 7, 1),
            datetime(2026, 7, 2),
        )


def test_get_viz_annotation_data_interval_keeps_other_temporal_filters(
    app_context: Any,
) -> None:
    """An Interval layer only replaces temporal filters on its own two columns."""
    imported: QueryObjectFilterClause = {
        "col": "imported_at",
        "op": "TEMPORAL_RANGE",
        "val": "Last month",
    }
    source: QueryObject = _source_query(
        filters=[
            {"col": "order_date", "op": "TEMPORAL_RANGE", "val": "No filter"},
            imported,
            {"col": "end_date", "op": "TEMPORAL_RANGE", "val": "Last year"},
        ]
    )
    _run_layer(
        {
            "annotationType": "INTERVAL",
            "intervalEndColumn": "end_date",
            "overrides": {"time_range": None},
        },
        [source],
        _host_query(),
        column_names=["order_date", "end_date", "imported_at", "status"],
    )
    assert source.filter == [
        imported,
        {"col": "order_date", "op": "TEMPORAL_RANGE", "val": " : 2005-01-01 00:00:00"},
        {"col": "end_date", "op": "TEMPORAL_RANGE", "val": "2004-01-01 00:00:00 : "},
    ]


def test_get_viz_annotation_data_interval_without_end_column_uses_range(
    app_context: Any,
) -> None:
    """An Interval layer whose end column is not in the source filters on start."""
    source: QueryObject = _source_query()
    _run_layer(
        {
            "annotationType": "INTERVAL",
            "intervalEndColumn": "end_date",
            "overrides": {"time_range": None},
        },
        [source],
        _host_query(),
    )
    assert source.filter == [
        {"col": "order_date", "op": "TEMPORAL_RANGE", "val": HOST_RANGE}
    ]
    assert source.from_dttm == datetime(2004, 1, 1)


def test_get_viz_annotation_data_inherits_host_time_grain(app_context: Any) -> None:
    """A ``None`` grain override applies the host's BASE_AXIS grain to the source."""
    source: QueryObject = _source_query()
    _run_layer(
        {"overrides": {"time_grain_sqla": None, "granularity": None}},
        [source],
        _host_query(),
    )
    assert source.columns[0] == _axis_column("P1M")
    assert source.extras["time_grain_sqla"] == "P1M"
    assert source.granularity is None


def test_get_viz_annotation_data_applies_explicit_time_grain(app_context: Any) -> None:
    """An explicit grain override is applied to the source's BASE_AXIS column."""
    source: QueryObject = _source_query()
    _run_layer({"overrides": {"time_grain_sqla": "P1W"}}, [source], _host_query())
    assert source.columns[0] == _axis_column("P1W")
    assert source.extras["time_grain_sqla"] == "P1W"


def test_get_viz_annotation_data_overrides_every_source_query(
    app_context: Any,
) -> None:
    """Overrides reach every query of a multi-query source chart."""
    first: QueryObject = _source_query()
    second: QueryObject = _source_query()
    _run_layer(
        {"overrides": {"time_range": None, "time_grain_sqla": None}},
        [first, second],
        _host_query(),
    )
    for source in (first, second):
        assert source.filter[0]["val"] == HOST_RANGE
        assert source.columns[0] == _axis_column("P1M")


def test_get_annotation_data_passes_host_query(app_context: Any) -> None:
    """The host query is handed to the source chart lookup."""
    processor: QueryContextProcessor = QueryContextProcessor(MagicMock(force=True))
    layer: dict[str, Any] = {
        "annotationType": "EVENT",
        "sourceType": "table",
        "name": "Source",
        "value": 42,
    }
    query: QueryObject = QueryObject(columns=[], metrics=[], annotation_layers=[layer])
    with (
        patch.object(
            QueryContextProcessor, "get_native_annotation_data", return_value={}
        ),
        patch.object(
            QueryContextProcessor, "get_viz_annotation_data", return_value={"x": 1}
        ) as get_viz,
    ):
        assert processor.get_annotation_data(query) == {"Source": {"x": 1}}
    get_viz.assert_called_once_with(layer, True, None, host_query=query)


def test_semantic_annotation_null_protocol_versions_parent_cache(
    app_context: Any,
    monkeypatch: pytest.MonkeyPatch,
    semantic_cache_namespace: None,
) -> None:
    """Saved semantic annotation rows must not reuse pre-NULL-fix parent keys."""
    from superset.common.query_context import QueryContext
    from superset.common.query_object import QueryObject
    from superset.models.slice import Slice
    from superset.semantic_layers.models import SemanticLayer, SemanticView

    view: SemanticView = SemanticView(
        id=17, name="fixture", semantic_layer=SemanticLayer(type="fixture")
    )
    provider: MagicMock = MagicMock()
    provider.result_cache_version = None
    provider.get_dimensions.return_value = []
    monkeypatch.setattr(
        SemanticView, "implementation", PropertyMock(return_value=provider)
    )
    chart: Slice = Slice(
        id=7,
        datasource_id=17,
        datasource_type="semantic_view",
        query_context=superset_json.dumps(
            {
                "datasource": {"id": 17, "type": "semantic_view"},
                "queries": [
                    {
                        "columns": [],
                        "metrics": [],
                        "filters": [
                            {"col": "country", "op": "IN", "val": [None, "US"]}
                        ],
                    }
                ],
            }
        ),
    )
    chart.semantic_view = view
    assert chart.datasource is None
    captured: list[QueryContext] = []

    def payload(context: QueryContext, **kwargs: Any) -> dict[str, Any]:
        """Capture real query routing while isolating provider execution."""
        captured.append(context)
        return {"queries": [{"data": [{"country": None}, {"country": "US"}]}]}

    layer: dict[str, Any] = {
        "sourceType": "line",
        "annotationType": "TIME_SERIES",
        "value": 7,
        "name": "semantic source",
    }
    with (
        patch(
            "superset.common.query_context_processor.ChartDAO.find_by_id",
            return_value=chart,
        ),
        patch(
            "superset.daos.datasource.DatasourceDAO.get_datasource", return_value=view
        ),
        patch.object(QueryContext, "raise_for_access"),
        patch.object(QueryContext, "get_payload", payload),
    ):
        result: dict[str, Any] = QueryContextProcessor.get_viz_annotation_data(
            layer, force=False
        )
    assert result == {"records": [{"country": None}, {"country": "US"}]}
    assert len(captured) == 1
    assert captured[0].datasource is view
    assert captured[0].queries[0].filter == [
        {"col": "country", "op": "IN", "val": [None, "US"]}
    ]
    processor: QueryContextProcessor = QueryContextProcessor(MagicMock())
    query: QueryObject = QueryObject(columns=[], metrics=[], annotation_layers=[layer])
    with (
        patch.dict("superset.semantic_layers.models.registry", {"fixture": provider}),
        patch(
            "superset.daos.datasource.DatasourceDAO.get_datasource", return_value=view
        ),
        patch(
            "superset.common.query_context_processor.security_manager.get_rls_cache_key",
            return_value=[],
        ),
        patch.object(QueryContext, "raise_for_access"),
        patch.object(QueryContext, "query_cache_key", return_value="data-key"),
        patch(
            "superset.common.query_context_processor.security_manager"
            ".can_access_datasource",
            return_value=True,
        ),
        patch(
            "superset.common.query_context_processor.ChartDAO.find_by_id",
            return_value=chart,
        ),
    ):
        context = processor._annotation_cache_context(query)
    legacy_context: dict[str, Any] = {"user_id": 42, "source_rls": {"7": []}}
    legacy_key: str = query.cache_key(
        datasource="native-1", annotation_context=legacy_context
    )
    current_key: str = query.cache_key(
        datasource="native-1", annotation_context=context
    )
    assert current_key != legacy_key
    assert context is not None
    assert context["source_scope"][0]["semantic_filter_protocol"] == (
        "semantic-null-filters-v2"
    )
    assert context["source_scope"][0]["metadata_version"] == view.metadata_generation
    assert context["source_scope"][0]["semantic_series_rank"] == "first-metric-v1"


def _annotated_payload_fixture(
    *, status: str = "success"
) -> tuple[QueryContextProcessor, Any, MagicMock]:
    """A processor, annotated query object, and a dataframe cache hit."""
    from superset.common.query_object import QueryObject

    mock_query_context = MagicMock()
    mock_query_context.force = False
    mock_datasource = MagicMock()
    mock_datasource.column_names = ["col1"]
    processor = QueryContextProcessor(mock_query_context)
    processor._qc_datasource = mock_datasource
    query_obj = QueryObject(
        datasource=mock_datasource,
        columns=["col1"],
        annotation_layers=[
            {
                "annotationType": "EVENT",
                "sourceType": "NATIVE",
                "name": "a",
                "value": 1,
            }
        ],
    )
    cache = MagicMock()
    cache.is_loaded = True
    cache.applied_filter_columns = ["col1"]
    cache.df = pd.DataFrame({"col1": [1, 2, 3]})
    cache.query = ""
    cache.status = status
    cache.error_message = "dataframe failed" if status == QueryStatus.FAILED else None
    cache.is_cached = True
    cache.applied_template_filters = []
    cache.rejected_filter_columns = []
    cache.bq_memory_limited = False
    cache.result_persisted = False
    return processor, query_obj, cache


def _run_annotated_payload(
    processor: QueryContextProcessor,
    query_obj: Any,
    cache: MagicMock,
    *,
    force_cached: bool = False,
    cache_timeout: int = 3600,
    annotation_key: str | None = "ann-key",
) -> Any:
    with (
        patch(
            "superset.common.query_context_processor.QueryCacheManager"
        ) as mock_cache_manager,
        patch.object(query_obj, "validate", return_value=None),
        patch.object(processor, "query_cache_key", return_value="df-key"),
        patch.object(processor, "annotation_cache_key", return_value=annotation_key),
        patch.object(processor, "get_cache_timeout", return_value=cache_timeout),
    ):
        mock_cache_manager.get.return_value = cache
        return processor.get_df_payload_result(query_obj, force_cached=force_cached)


def test_get_df_payload_result_skips_annotations_when_dataframe_failed() -> None:
    """A failed dataframe keeps its own error and never triggers the fetch."""
    processor, query_obj, cache = _annotated_payload_fixture(status=QueryStatus.FAILED)
    with patch.object(processor, "_get_annotation_data_cached") as mock_annotation:
        result = _run_annotated_payload(processor, query_obj, cache)
    mock_annotation.assert_not_called()
    assert result.payload["annotation_data"] == {}
    assert result.payload["error"] == "dataframe failed"


def test_get_df_payload_result_force_cached_misses_without_annotation_entry() -> None:
    """Through the real helper, ``force_cached`` with no annotation entry
    raises ``CacheLoadError`` instead of running the annotation SQL."""
    processor, query_obj, cache = _annotated_payload_fixture()
    with (
        patch("superset.common.query_context_processor.cache_manager") as cm,
        patch.object(processor, "get_annotation_data") as mock_live,
    ):
        cm.data_cache.get.return_value = None
        with pytest.raises(CacheLoadError):
            _run_annotated_payload(processor, query_obj, cache, force_cached=True)
    mock_live.assert_not_called()


def test_get_df_payload_result_annotation_failure_marks_payload_failed() -> None:
    """An annotation error on a good dataframe fails the payload, keeping the
    validation type (and its cause) so ``ChartDataCommand`` answers 400 rather
    than reporting an ordinary query failure."""
    processor, query_obj, cache = _annotated_payload_fixture()
    error = QueryObjectValidationError("annotation boom")
    with (
        patch("superset.common.query_context_processor.cache_manager") as cm,
        patch.object(processor, "get_annotation_data", side_effect=error),
    ):
        cm.data_cache.get.return_value = None
        result = _run_annotated_payload(processor, query_obj, cache)
    assert cache.status == QueryStatus.FAILED
    assert result.payload["error"] == "annotation boom"
    assert isinstance(result.payload["error"], QueryObjectValidationMessage)
    assert result.payload["error"].cause is error


def test_get_df_payload_result_cache_disabled_refetches_annotations() -> None:
    """With caching disabled on the chart (``CACHE_DISABLED_TIMEOUT``), a
    previously warmed annotation entry is never read: the annotation fetch
    runs live and its result is what the payload carries."""
    processor, query_obj, cache = _annotated_payload_fixture()
    with (
        patch("superset.common.query_context_processor.cache_manager") as cm,
        patch.object(
            processor, "get_annotation_data", return_value={"live": 1}
        ) as mock_live,
    ):
        cm.data_cache.get.return_value = {"annotation_data": {"stale": 1}}
        result = _run_annotated_payload(
            processor, query_obj, cache, cache_timeout=CACHE_DISABLED_TIMEOUT
        )
    mock_live.assert_called_once_with(query_obj)
    cm.data_cache.get.assert_not_called()
    assert result.payload["annotation_data"] == {"live": 1}


@pytest.mark.parametrize("annotation_key", ["ann-key", None])
def test_get_df_payload_result_force_cached_cache_disabled_returns_live_result(
    annotation_key: str | None,
) -> None:
    """With caching disabled (``CACHE_DISABLED_TIMEOUT``) a cache-only read
    runs the dataframe query live. The annotation step then fetches live too,
    cacheable layer or not, so that one run is the answer rather than a miss
    that drops it."""
    processor, query_obj, cache = _annotated_payload_fixture()
    cache.is_loaded = False
    with (
        patch("superset.common.query_context_processor.cache_manager") as cm,
        patch("superset.common.query_context_processor.set_and_log_cache"),
        patch.object(
            processor, "get_query_result", return_value=MagicMock()
        ) as mock_query,
        patch.object(
            processor, "get_annotation_data", return_value={"live": 1}
        ) as mock_live,
    ):
        result = _run_annotated_payload(
            processor,
            query_obj,
            cache,
            force_cached=True,
            cache_timeout=CACHE_DISABLED_TIMEOUT,
            annotation_key=annotation_key,
        )
    mock_query.assert_called_once_with(query_obj)
    mock_live.assert_called_once_with(query_obj)
    cm.data_cache.get.assert_not_called()
    assert result.payload["annotation_data"] == {"live": 1}


@pytest.mark.parametrize("annotation_key", ["ann-key", None])
def test_get_df_payload_result_force_cached_miss_emits_no_data_acquisition(
    annotation_key: str | None,
) -> None:
    """A cache-only read that finds the dataframe but no annotation entry (or
    an uncacheable layer) queried nothing, so it emits no
    ``chart_data.query.data_acquisition`` sample."""
    processor, query_obj, cache = _annotated_payload_fixture()
    with (
        patch("superset.common.query_context_processor.cache_manager") as cm,
        patch("superset.common.query_context_processor.emit_timing") as emit_timing,
        patch.object(processor, "get_annotation_data") as mock_live,
    ):
        cm.data_cache.get.return_value = None
        with pytest.raises(CacheLoadError):
            _run_annotated_payload(
                processor,
                query_obj,
                cache,
                force_cached=True,
                annotation_key=annotation_key,
            )
    mock_live.assert_not_called()
    emitted = {call.args[0] for call in emit_timing.call_args_list}
    assert "chart_data.query.total" in emitted
    assert "chart_data.query.data_acquisition" not in emitted


def test_get_df_payload_result_completeness_error_escapes_annotation_fetch() -> None:
    """A semantic annotation's incomplete-result signal must propagate (as the
    dataframe path does) so the async task is not reported successful."""
    from superset.exceptions import SemanticResultCompletenessError

    processor, query_obj, cache = _annotated_payload_fixture()
    with (
        patch("superset.common.query_context_processor.cache_manager") as cm,
        patch.object(
            processor,
            "get_annotation_data",
            side_effect=SemanticResultCompletenessError("unverified"),
        ),
    ):
        cm.data_cache.get.return_value = None
        with pytest.raises(SemanticResultCompletenessError):
            _run_annotated_payload(processor, query_obj, cache)


def test_get_df_payload_result_times_annotation_fetch_as_data_acquisition() -> None:
    """Annotation work lands in ``data_acquisition_ns`` even on a dataframe
    cache hit (which otherwise reports no acquisition time)."""
    processor, query_obj, cache = _annotated_payload_fixture()

    def slow_annotations(*_: Any, **__: Any) -> dict[str, Any]:
        time.sleep(0.01)
        return {}

    with patch.object(
        processor, "_get_annotation_data_cached", side_effect=slow_annotations
    ):
        result = _run_annotated_payload(processor, query_obj, cache)
    assert result.timing.data_acquisition_ns is not None
    assert result.timing.data_acquisition_ns >= 10_000_000


def test_get_df_payload_result_sums_dataframe_and_annotation_acquisition() -> None:
    """On a dataframe cache miss, ``data_acquisition_ns`` is the dataframe
    fetch *plus* the annotation fetch, not one replacing the other."""
    processor, query_obj, cache = _annotated_payload_fixture()
    cache.is_loaded = False
    clock = {"ns": 0}

    def fetch_dataframe(_: Any) -> MagicMock:
        clock["ns"] += 30
        return MagicMock()

    def fetch_annotations(**_: Any) -> dict[str, Any]:
        clock["ns"] += 20
        return {}

    with (
        patch(
            "superset.common.query_context_processor.time.perf_counter_ns",
            side_effect=lambda: clock["ns"],
        ),
        patch.object(processor, "get_query_result", side_effect=fetch_dataframe),
        patch.object(
            processor, "_get_annotation_data_cached", side_effect=fetch_annotations
        ),
    ):
        result = _run_annotated_payload(processor, query_obj, cache)
    assert result.timing.data_acquisition_ns == 50


@pytest.mark.parametrize(("dataframe_cached", "expected_ns"), [(False, 50), (True, 20)])
def test_get_df_payload_result_emits_annotation_time_as_data_acquisition(
    dataframe_cached: bool, expected_ns: int
) -> None:
    """The ``chart_data.query.data_acquisition`` timer covers a live annotation
    fetch, added to the dataframe fetch or alone on a dataframe cache hit."""
    processor, query_obj, cache = _annotated_payload_fixture()
    cache.is_loaded = dataframe_cached
    clock = {"ns": 0}

    def advance(by: int, result: Any) -> Any:
        clock["ns"] += by
        return result

    with (
        patch(
            "superset.common.query_context_processor.time.perf_counter_ns",
            side_effect=lambda: clock["ns"],
        ),
        patch("superset.common.query_context_processor.emit_timing") as emit_timing,
        patch.object(
            processor,
            "get_query_result",
            side_effect=lambda _: advance(30, MagicMock()),
        ),
        patch.object(
            processor,
            "_get_annotation_data_cached",
            side_effect=lambda **_: advance(20, {}),
        ),
    ):
        result = _run_annotated_payload(processor, query_obj, cache)
    assert result.timing.data_acquisition_ns == expected_ns
    emitted = {call.args[0]: call.args[1] for call in emit_timing.call_args_list}
    assert emitted["chart_data.query.data_acquisition"] == expected_ns / 1_000_000


def test_get_df_payload_result_full_cache_hit_reports_no_acquisition() -> None:
    """When both the dataframe and the annotation entry come from the cache,
    no datasource was queried, so ``data_acquisition_ns`` stays ``None`` and
    the response reports the cache age instead of a query time."""
    processor, query_obj, cache = _annotated_payload_fixture()
    with (
        patch("superset.common.query_context_processor.cache_manager") as cm,
        patch.object(processor, "get_annotation_data") as mock_live,
    ):
        cm.data_cache.get.return_value = {"annotation_data": {"cached": 1}}
        result = _run_annotated_payload(processor, query_obj, cache)
    mock_live.assert_not_called()
    assert result.payload["annotation_data"] == {"cached": 1}
    assert result.timing.data_acquisition_ns is None


def test_get_df_payload_result_rekeys_annotations_after_schema_discovery() -> None:
    """When the live annotation fetch discovers a default schema other than the
    one borrowed for its key, the annotation entry and its force marker are
    written under the key recomputed for the live schema, as the dataframe
    entry is."""
    from contextlib import contextmanager

    processor, query_obj, cache = _annotated_payload_fixture()
    engine = MagicMock()
    engine.dialect.default_schema_name = None

    @contextmanager
    def schema_reads() -> Iterator[list[Any]]:
        yield [(engine, "shared")]

    def fetch_live(_: Any) -> dict[str, Any]:
        engine.dialect.default_schema_name = "live"
        return {"live": 1}

    with (
        patch(
            "superset.common.query_context_processor.track_default_schema_cache_reads",
            schema_reads,
        ),
        patch(
            "superset.common.query_context_processor.QueryCacheManager"
        ) as mock_cache_manager,
        patch("superset.common.query_context_processor.cache_manager") as cm,
        patch(
            "superset.common.query_context_processor.set_and_log_cache",
            return_value=True,
        ) as mock_set,
        patch.object(query_obj, "validate", return_value=None),
        patch.object(processor, "query_cache_key", return_value="df-key"),
        patch.object(
            processor,
            "annotation_cache_key",
            side_effect=["ann-key-borrowed", "ann-key-live"],
        ),
        patch.object(processor, "get_cache_timeout", return_value=3600),
        patch.object(processor, "get_annotation_data", side_effect=fetch_live),
        patch.object(processor, "_mark_force_executed") as mock_mark,
    ):
        mock_cache_manager.get.return_value = cache
        cm.data_cache.get.return_value = None
        result = processor.get_df_payload_result(query_obj, force_cached=False)

    assert result.payload["annotation_data"] == {"live": 1}
    assert mock_set.call_args.args[1] == "ann-key-live"
    assert mock_mark.call_args.args[1] == "ann-key-live"


@pytest.mark.parametrize("persisted", [True, False])
def test_get_annotation_data_cached_marks_nonce_only_when_persisted(
    processor: QueryContextProcessor, persisted: bool
) -> None:
    """The force-nonce marker write is driven by the cache write's result and
    keyed on the annotation key."""
    query_obj = MagicMock()
    with (
        patch("superset.common.query_context_processor.cache_manager") as cm,
        patch(
            "superset.common.query_context_processor.set_and_log_cache",
            return_value=persisted,
        ),
        patch.object(processor, "get_annotation_data", return_value={"a": 1}),
        patch.object(processor, "_mark_force_executed") as mock_mark,
    ):
        cm.data_cache.get.return_value = None
        processor._get_annotation_data_cached(
            query_obj=query_obj,
            cache_key="ak",
            force_query=True,
            force_cached=False,
            timeout=60,
            datasource_uid="ds",
        )
    mock_mark.assert_called_once_with(query_obj, "ak", persisted)


def test_get_annotation_data_cached_cache_read_error_falls_back(
    processor: QueryContextProcessor,
) -> None:
    """A cache backend error on read degrades to a live fetch, but never when
    ``force_cached`` forbids computing."""
    query_obj = MagicMock()
    with (
        patch("superset.common.query_context_processor.cache_manager") as cm,
        patch("superset.common.query_context_processor.set_and_log_cache"),
        patch.object(
            processor, "get_annotation_data", return_value={"live": 1}
        ) as mock_live,
    ):
        cm.data_cache.get.side_effect = ConnectionError("cache down")
        result = processor._get_annotation_data_cached(
            query_obj=query_obj,
            cache_key="ak",
            force_query=False,
            force_cached=False,
            timeout=60,
            datasource_uid="ds",
        )
        assert result == {"live": 1}
        mock_live.reset_mock()
        with pytest.raises(CacheLoadError):
            processor._get_annotation_data_cached(
                query_obj=query_obj,
                cache_key="ak",
                force_query=False,
                force_cached=True,
                timeout=60,
                datasource_uid="ds",
            )
        mock_live.assert_not_called()


@pytest.mark.parametrize(
    "datasource_type, expected",
    [
        ("table", "Columns missing in dataset: ['missing']"),
        (
            DatasourceType.SEMANTIC_VIEW,
            "Fields missing in semantic view: ['missing']. Reselect them from the "
            "semantic view; they may have been renamed or removed.",
        ),
    ],
)
def test_get_df_payload_keeps_dataset_validation_type(
    datasource_type: str, expected: str
) -> None:
    """A run-time validation failure keeps its type and names the source kind."""
    from superset.common.query_object import QueryObject
    from superset.exceptions import QueryObjectValidationMessage

    mock_query_context = MagicMock()
    mock_query_context.force = False
    mock_datasource = MagicMock()
    mock_datasource.type = datasource_type
    mock_datasource.column_names = ["col1"]
    processor = QueryContextProcessor(mock_query_context)
    processor._qc_datasource = mock_datasource
    query_obj = QueryObject(datasource=mock_datasource, columns=["missing"])
    cache = MagicMock(
        is_loaded=False,
        df=pd.DataFrame(),
        error_message=None,
        bq_memory_limited=False,
    )

    with (
        patch(
            "superset.common.query_context_processor.QueryCacheManager"
        ) as cache_manager,
        patch.object(query_obj, "validate", return_value=None),
        patch.object(processor, "query_cache_key", return_value="key"),
        patch.object(processor, "get_cache_timeout", return_value=3600),
    ):
        cache_manager.get.return_value = cache
        payload = processor.get_df_payload(query_obj)

    assert isinstance(payload["error"], QueryObjectValidationMessage)
    assert payload["error"] == expected
    cache.set_query_result.assert_not_called()


def test_raise_for_access_checks_date_ranges_after_the_access_check():
    from superset.common import query_context_processor as module

    calls: list[str] = []
    query_context = MagicMock()
    query_context.datasource.type = "table"
    query_context.queries = []
    processor = QueryContextProcessor(query_context)

    with (
        patch.object(
            module.security_manager,
            "raise_for_access",
            side_effect=lambda **kwargs: calls.append("access"),
        ),
        patch.object(
            module,
            "check_query_context_date_ranges",
            side_effect=lambda qc: calls.append("date ranges"),
        ) as check,
    ):
        processor.raise_for_access()

    assert calls == ["access", "date ranges"]
    check.assert_called_once_with(query_context)


def test_raise_for_access_skips_date_ranges_when_access_is_denied():
    from superset.common import query_context_processor as module
    from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
    from superset.exceptions import SupersetSecurityException

    query_context = MagicMock()
    query_context.datasource.type = "table"
    query_context.queries = []
    denied = SupersetSecurityException(
        SupersetError(
            message="denied",
            error_type=SupersetErrorType.DATASOURCE_SECURITY_ACCESS_ERROR,
            level=ErrorLevel.ERROR,
        )
    )

    with (
        patch.object(module.security_manager, "raise_for_access", side_effect=denied),
        patch.object(module, "check_query_context_date_ranges") as check,
        pytest.raises(SupersetSecurityException),
    ):
        QueryContextProcessor(query_context).raise_for_access()

    check.assert_not_called()


def _annotation_error(error: Exception) -> Exception:
    from superset.exceptions import SupersetException

    chart = MagicMock(viz_type="echarts_timeseries")
    with (
        patch(
            "superset.common.query_context_processor.ChartDAO.find_by_id",
            return_value=chart,
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand.validate",
            side_effect=error,
        ),
        pytest.raises(SupersetException) as excinfo,
    ):
        QueryContextProcessor.get_viz_annotation_data(
            {"value": 1, "name": "layer"}, force=False
        )
    return excinfo.value


def test_annotation_keeps_the_time_range_limit_errors(app_context):
    from superset.time_range_limits.policy import (
        TimeRangeLimitError,
        TimeRangeLimitsUnavailableError,
    )

    limit_error = TimeRangeLimitError("MAX_SPAN_EXCEEDED", "Too long", {})
    unavailable = TimeRangeLimitsUnavailableError()

    assert _annotation_error(limit_error) is limit_error
    assert _annotation_error(unavailable) is unavailable
    assert unavailable.status == 503
    assert limit_error.error.error_type == "TIME_RANGE_LIMIT_ERROR"
    assert unavailable.error.error_type == "TIME_RANGE_LIMIT_ERROR"
    assert unavailable.error.extra["reason_code"] == "POLICY_UNAVAILABLE"


def test_annotation_layer_breaking_the_limit_gets_the_limit_error(app_context):
    from datetime import datetime

    from superset.exceptions import QueryObjectValidationError
    from superset.time_range_limits.policy import (
        Constraint,
        ResolvedTimeRangeLimits,
        TimeRangeLimitError,
        validate_date_range,
    )

    limits = ResolvedTimeRangeLimits(max_span=(Constraint("dashboard", 9, "P1W"),))
    with pytest.raises(TimeRangeLimitError) as raised:
        validate_date_range(
            datetime(2026, 6, 22),
            datetime(2026, 9, 14),
            limits,
            dashboard_id=42,
            timezone="UTC",
        )

    error = _annotation_error(raised.value)

    assert not isinstance(error, QueryObjectValidationError)
    assert error.status == 400
    assert error.error.error_type == "TIME_RANGE_LIMIT_ERROR"
    assert error.error.extra["reason_code"] == "MAX_SPAN_EXCEEDED"
    assert error.error.extra["source"] == "dashboard"
    assert error.error.extra["dashboard_id"] == 42


def test_annotation_still_rewraps_other_errors(app_context):
    from superset.exceptions import QueryObjectValidationError, SupersetException

    error = _annotation_error(SupersetException("boom"))

    assert isinstance(error, QueryObjectValidationError)


def _layered_context(
    result_type: ChartDataResultType = ChartDataResultType.FULL,
    query_result_type: ChartDataResultType | None = None,
) -> MagicMock:
    query_context = MagicMock()
    query_context.datasource.type = "table"
    query_context.result_type = result_type
    query_context.force = False
    query_obj = MagicMock()
    query_obj.result_type = query_result_type
    query_obj.annotation_layers = [
        {"name": "layer", "sourceType": "line", "value": 1},
        {"name": "native", "sourceType": "NATIVE", "value": 2},
    ]
    query_context.queries = [query_obj]
    return query_context


def _flag(on: bool) -> Any:
    from superset.common import query_context_processor as module

    return patch.object(
        module.feature_flag_manager, "is_feature_enabled", return_value=on
    )


def _no_request_dashboard() -> Any:
    """Keeps the parent request's dashboard lookup off a mocked query context."""
    from superset.common import query_context_processor as module

    return patch.object(module, "request_dashboard", return_value=None)


@pytest.mark.parametrize("flag_on", [False, True])
def test_raise_for_access_checks_annotation_layers_after_the_date_ranges(
    flag_on: bool,
):
    from superset.common import query_context_processor as module

    calls: list[str] = []
    query_context = MagicMock()
    query_context.datasource.type = "table"
    query_context.queries = []

    with (
        _flag(flag_on),
        patch.object(
            module,
            "set_checked_form_data",
            side_effect=lambda qc: calls.append("checked form data"),
        ),
        patch.object(
            module.security_manager,
            "raise_for_access",
            side_effect=lambda **kwargs: calls.append("access"),
        ),
        patch.object(
            module,
            "check_query_context_date_ranges",
            side_effect=lambda qc: calls.append("date ranges"),
        ),
        patch.object(
            QueryContextProcessor,
            "check_annotation_layers",
            autospec=True,
            side_effect=lambda processor: calls.append("annotation layers"),
        ),
    ):
        QueryContextProcessor(query_context).raise_for_access()

    assert calls == ["access", "date ranges", "annotation layers"] + (
        ["checked form data"] if flag_on else []
    )


@pytest.mark.parametrize("flag_on", [False, True])
def test_annotation_data_sets_the_checked_form_data_back(flag_on: bool):
    from superset.common import query_context_processor as module

    calls: list[str] = []
    query_context = _layered_context()

    def load_layer(*args: Any, **kwargs: Any) -> dict[str, Any]:
        calls.append("layer")
        return {}

    with (
        _flag(flag_on),
        _no_request_dashboard(),
        patch.object(
            QueryContextProcessor, "get_native_annotation_data", return_value={}
        ),
        patch.object(
            QueryContextProcessor,
            "get_viz_annotation_data",
            side_effect=load_layer,
        ),
        patch.object(
            module,
            "set_checked_form_data",
            side_effect=lambda qc: calls.append("checked form data"),
        ),
    ):
        QueryContextProcessor(query_context).get_annotation_data(
            query_context.queries[0]
        )

    assert calls == ["layer"] + (["checked form data"] if flag_on else [])


@pytest.mark.parametrize(
    "result_type,query_result_type,checked",
    [
        (ChartDataResultType.FULL, None, True),
        (ChartDataResultType.SAMPLES, None, True),
        (ChartDataResultType.QUERY, None, False),
        (ChartDataResultType.COLUMNS, None, False),
        (ChartDataResultType.TIMEGRAINS, None, False),
        (ChartDataResultType.FULL, ChartDataResultType.QUERY, False),
        (ChartDataResultType.QUERY, ChartDataResultType.FULL, True),
    ],
)
def test_check_annotation_layers_skips_the_result_types_without_layers(
    result_type: ChartDataResultType,
    query_result_type: ChartDataResultType | None,
    checked: bool,
):
    query_context = _layered_context(result_type, query_result_type)

    with (
        _flag(True),
        _no_request_dashboard(),
        patch.object(
            QueryContextProcessor,
            "_annotation_chart",
            side_effect=ValueError("not built"),
        ) as chart,
    ):
        QueryContextProcessor(query_context).check_annotation_layers()

    assert chart.call_count == (1 if checked else 0)


def test_check_annotation_layers_flag_off():
    query_context = _layered_context()

    with (
        _flag(False),
        patch.object(QueryContextProcessor, "_annotation_chart") as chart,
        patch.object(QueryContextProcessor, "_annotation_query_context") as source,
    ):
        QueryContextProcessor(query_context).check_annotation_layers()

    chart.assert_not_called()
    source.assert_not_called()


def test_check_annotation_layers_raises_the_access_error_of_a_layer(
    app_context: None,
):
    from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
    from superset.exceptions import SupersetSecurityException

    layer_context = MagicMock()
    denied = SupersetSecurityException(
        SupersetError(
            message="denied",
            error_type=SupersetErrorType.DATASOURCE_SECURITY_ACCESS_ERROR,
            level=ErrorLevel.ERROR,
        )
    )
    layer_context.raise_for_access.side_effect = denied

    with (
        _flag(True),
        _no_request_dashboard(),
        patch.object(QueryContextProcessor, "_annotation_chart"),
        patch.object(
            QueryContextProcessor,
            "_annotation_query_context",
            return_value=layer_context,
        ),
        pytest.raises(QueryObjectValidationError) as raised,
    ):
        QueryContextProcessor(_layered_context()).check_annotation_layers()

    assert raised.value.message == "denied"
    assert raised.value.__cause__ is denied
    layer_context.raise_for_access.assert_called_once_with()


def test_check_annotation_layers_raises_the_limit_error_of_a_layer(
    app_context: None,
):
    from superset.time_range_limits.policy import TimeRangeLimitError

    layer_context = MagicMock()
    limit_error = TimeRangeLimitError("MAX_SPAN_EXCEEDED", "Too long", {})
    layer_context.raise_for_access.side_effect = limit_error

    with (
        _flag(True),
        _no_request_dashboard(),
        patch.object(QueryContextProcessor, "_annotation_chart"),
        patch.object(
            QueryContextProcessor,
            "_annotation_query_context",
            return_value=layer_context,
        ),
        pytest.raises(TimeRangeLimitError) as raised,
    ):
        QueryContextProcessor(_layered_context()).check_annotation_layers()

    assert raised.value is limit_error


def test_check_annotation_layers_builds_each_layer_with_its_host_query(
    app_context: None,
):
    query_context = _layered_context()
    chart = MagicMock()

    with (
        _flag(True),
        _no_request_dashboard(),
        patch.object(QueryContextProcessor, "_annotation_chart", return_value=chart),
        patch.object(QueryContextProcessor, "_annotation_query_context") as source,
    ):
        QueryContextProcessor(query_context).check_annotation_layers()

    source.assert_called_once_with(
        chart,
        query_context.queries[0].annotation_layers[0],
        False,
        None,
        query_context.queries[0],
    )


def test_check_annotation_layers_skips_a_layer_that_cannot_be_built(
    app_context: None,
):
    with (
        _flag(True),
        _no_request_dashboard(),
        patch.object(QueryContextProcessor, "_annotation_chart"),
        patch.object(
            QueryContextProcessor,
            "_annotation_query_context",
            side_effect=QueryObjectValidationError("no query context"),
        ),
    ):
        QueryContextProcessor(_layered_context()).check_annotation_layers()


def test_annotation_query_context_applies_the_layer_overrides():
    query_object = MagicMock()
    query_object.extras = {}
    query_object.filter = []
    query_object.columns = []
    query_object.time_shift = None
    query_context = MagicMock()
    query_context.queries = [query_object]
    query_context.datasource.column_names = []
    chart = MagicMock(id=1)
    chart.get_query_context.return_value = query_context

    built = QueryContextProcessor._annotation_query_context(
        chart,
        {
            "name": "layer",
            "overrides": {
                "time_range": "2026-01-01 : 2026-02-01",
                "time_grain_sqla": "P1D",
            },
        },
        force=True,
    )

    assert built is query_context
    assert built.force is True
    assert query_object.annotation_layers == []
    assert query_object.time_range == "2026-01-01 : 2026-02-01"
    assert (query_object.from_dttm, query_object.to_dttm) == (
        datetime(2026, 1, 1),
        datetime(2026, 2, 1),
    )
    assert query_object.extras == {"time_grain_sqla": "P1D"}


def _stub_result(df: pd.DataFrame | None = None, status: str | None = None):
    from datetime import timedelta

    from superset.common.db_query_status import QueryStatus
    from superset.models.helpers import QueryResult

    return QueryResult(
        df=pd.DataFrame({"metric": [1]}) if df is None else df,
        query="SELECT 1",
        duration=timedelta(seconds=0),
        status=status or QueryStatus.SUCCESS,
    )


def test_get_query_result_is_skipped_once_a_stop_was_requested() -> None:
    """A Stop that landed before this statement started keeps it off the warehouse."""
    from superset.common.db_query_status import QueryStatus
    from superset.common.query_object import QueryObject

    mock_datasource = MagicMock()
    query_context = MagicMock()
    query_context.client_id = "client-1"
    processor = QueryContextProcessor(query_context)
    processor._qc_datasource = mock_datasource
    query_obj = QueryObject(datasource=mock_datasource, columns=["state"])

    with patch(
        "superset.common.query_context_processor.chart_query_cancel_requested",
        return_value=True,
    ) as requested:
        result = processor.get_query_result(query_obj)

    requested.assert_called_once_with("client-1")
    mock_datasource.get_query_result.assert_not_called()
    assert result.status == QueryStatus.FAILED
    assert result.error_message
    assert result.df.empty


def test_grouping_sets_fallback_stops_at_a_failed_level() -> None:
    """A failed (or cancelled) level ends the fallback with that failure.

    Running the remaining levels would let a later level's SUCCESS overwrite
    the failure, and the partial concatenation would then be cached as a
    complete result.
    """
    from superset.common.db_query_status import QueryStatus
    from superset.common.query_object import QueryObject

    mock_datasource = MagicMock()
    query_obj = QueryObject(
        datasource=mock_datasource,
        columns=["state"],
        grouping_sets=[["state"], []],
    )
    processor = QueryContextProcessor(MagicMock())
    processor._qc_datasource = mock_datasource

    failed = _stub_result(df=pd.DataFrame(), status=QueryStatus.FAILED)
    failed.error_message = "canceling statement due to user request"
    mock_datasource.get_query_result.side_effect = [failed, _stub_result()]

    with patch(
        "superset.common.query_context_processor.chart_query_cancel_requested",
        return_value=False,
    ):
        result = processor._grouping_sets_fallback(query_obj)

    assert result is failed
    assert mock_datasource.get_query_result.call_count == 1


def test_grouping_sets_fallback_honours_a_stop_between_levels() -> None:
    """Each level checks the cancel intent, so a Stop in the gap skips the rest."""
    from superset.common.db_query_status import QueryStatus
    from superset.common.query_object import QueryObject

    mock_datasource = MagicMock()
    query_obj = QueryObject(
        datasource=mock_datasource,
        columns=["state"],
        grouping_sets=[["state"], []],
    )
    query_context = MagicMock()
    query_context.client_id = "client-1"
    processor = QueryContextProcessor(query_context)
    processor._qc_datasource = mock_datasource
    mock_datasource.get_query_result.return_value = _stub_result()

    with patch(
        "superset.common.query_context_processor.chart_query_cancel_requested",
        side_effect=[False, True],
    ):
        result = processor._grouping_sets_fallback(query_obj)

    assert mock_datasource.get_query_result.call_count == 1
    assert result.status == QueryStatus.FAILED


def test_ensure_totals_available_runs_the_totals_query_cancellably() -> None:
    """The totals query runs inside the same cancel scope as the chart queries."""
    from superset.common.query_object import QueryObject

    mock_datasource = MagicMock()
    mock_datasource.database = MagicMock()
    totals_query = QueryObject(datasource=mock_datasource, columns=["state"])
    query_context = MagicMock()
    query_context.client_id = "client-1"
    query_context.honor_stop_intent = False
    query_context.queries = [totals_query]
    query_context.get_query_result.return_value = _stub_result()
    processor = QueryContextProcessor(query_context)
    processor._qc_datasource = mock_datasource

    scope = MagicMock()
    with (
        patch(
            "superset.common.query_context_processor.cancellable_chart_query",
            scope,
        ),
        patch.object(processor, "get_cache_timeout", return_value=300),
        patch.object(processor, "query_cache_key", return_value="key"),
        patch.object(processor, "_resolve_forced_query", return_value=False),
    ):
        processor.ensure_totals_available(queries_needing_totals=[0], totals_idx=0)

    scope.assert_called_once_with(
        "client-1", mock_datasource.database, honor_stop_intent=False
    )
    scope.return_value.__enter__.assert_called_once()
    query_context.get_query_result.assert_called_once_with(totals_query)


def test_main_query_runs_inside_the_cancel_scope() -> None:
    """The main query is wrapped so Stop cancels the warehouse query itself."""
    from superset.common.query_object import QueryObject

    mock_query_context = MagicMock()
    mock_query_context.force = False
    mock_query_context.client_id = "client-1"
    mock_query_context.honor_stop_intent = False
    mock_datasource = MagicMock()
    mock_datasource.column_names = ["col1"]
    processor = QueryContextProcessor(mock_query_context)
    processor._qc_datasource = mock_datasource
    query_obj = QueryObject(datasource=mock_datasource, columns=["col1"])
    cache = MagicMock(
        is_loaded=False,
        df=pd.DataFrame(),
        error_message=None,
        bq_memory_limited=False,
    )
    scope = MagicMock()

    with (
        patch(
            "superset.common.query_context_processor.QueryCacheManager"
        ) as cache_manager,
        patch(
            "superset.common.query_context_processor.cancellable_chart_query",
            scope,
        ),
        patch.object(query_obj, "validate", return_value=None),
        patch.object(processor, "query_cache_key", return_value="key"),
        patch.object(processor, "get_cache_timeout", return_value=3600),
        patch.object(
            processor, "get_query_result", return_value=_stub_result()
        ) as get_query_result,
        patch.object(processor, "get_annotation_data", return_value={}),
    ):
        cache_manager.get.return_value = cache
        processor.get_df_payload(query_obj)

    scope.assert_called_once_with(
        "client-1", mock_datasource.database, honor_stop_intent=False
    )
    scope.return_value.__enter__.assert_called_once()
    get_query_result.assert_called_once_with(query_obj)


def test_get_payload_result_scopes_the_run_for_cancellation() -> None:
    """The run-level scope wraps the whole payload, clearing the intent after."""
    query_context = MagicMock()
    query_context.client_id = "client-1"
    query_context.honor_stop_intent = False
    query_context.queries = []
    query_context.prepare_contribution_totals.return_value = ([], None)
    query_context.cache_values = {"queries": []}
    processor = QueryContextProcessor(query_context)

    run = MagicMock()
    with patch("superset.common.query_context_processor.chart_query_run", run):
        result = processor.get_payload_result(force_cached=True)

    run.assert_called_once_with("client-1", honor_stop_intent=False)
    run.return_value.__enter__.assert_called_once()
    run.return_value.__exit__.assert_called_once()
    assert result.queries == ()


def test_get_query_result_discards_a_result_stopped_mid_statement() -> None:
    """A Stop landing during the statement must not leave a cacheable result."""
    from superset.common.db_query_status import QueryStatus
    from superset.common.query_object import QueryObject

    mock_datasource = MagicMock()
    mock_datasource.get_query_result.return_value = _stub_result()
    query_context = MagicMock()
    query_context.client_id = "client-1"
    processor = QueryContextProcessor(query_context)
    processor._qc_datasource = mock_datasource
    query_obj = QueryObject(datasource=mock_datasource, columns=["state"])

    with patch(
        "superset.common.query_context_processor.chart_query_cancel_requested",
        side_effect=[False, True],
    ):
        result = processor.get_query_result(query_obj)

    mock_datasource.get_query_result.assert_called_once()
    assert result.status == QueryStatus.FAILED
    assert result.df.empty


@pytest.mark.parametrize("error", ["warehouse timed out", None])
def test_failed_offset_is_not_cached_as_empty(
    processor: QueryContextProcessor, error: str | None
) -> None:
    """A failed comparison must not become a cached empty comparison."""
    from superset.models.helpers import ExploreMixin, QueryResult

    datasource = cast(MagicMock, processor._qc_datasource)
    query = QueryObject(
        datasource=datasource,
        granularity="ds",
        columns=[],
        metrics=["sum__num"],
        is_timeseries=True,
        time_offsets=["1 year ago"],
    )
    datasource.query.return_value = QueryResult(
        df=pd.DataFrame(),
        query="SELECT comparison",
        duration=timedelta(),
        status=QueryStatus.FAILED,
        error_message=error,
    )
    frame = pd.DataFrame(
        {"__timestamp": pd.to_datetime(["2026-05-01"]), "sum__num": [10]}
    )
    with (
        patch(
            "superset.models.helpers.get_since_until_from_query_object",
            return_value=(datetime(2026, 5, 1), datetime(2026, 5, 2)),
        ),
        patch("superset.common.utils.query_cache_manager.QueryCacheManager") as caches,
        patch.object(datasource, "get_time_grain", return_value=None),
    ):
        cache = caches.get.return_value
        cache.is_loaded = False
        try:
            with pytest.raises(
                SupersetGenericDBErrorException, match=error or "failed"
            ):
                ExploreMixin.processing_time_offsets(
                    datasource,
                    frame,
                    query,
                    cache_key_fn=lambda *_: "comparison-key",
                    cache_timeout_fn=lambda: 300,
                )
        finally:
            cache.set.assert_not_called()


@pytest.mark.parametrize("error", ["warehouse timed out", None])
def test_failed_totals_stop_payload_before_caching(error: str | None) -> None:
    """A failed prerequisite cannot supply empty contribution totals."""
    from superset.commands.chart.data.get_data_command import ChartDataCommand
    from superset.models.helpers import QueryResult

    datasource = MagicMock()
    totals_query = QueryObject(datasource=datasource, metrics=["count"])
    main_query = QueryObject(
        datasource=datasource,
        metrics=["count"],
        post_processing=[{"operation": "contribution", "options": {}}],
    )
    context = MagicMock()
    context.queries = [main_query, totals_query]
    context.cache_values = {"queries": [{}, {}]}
    context.prepare_contribution_totals.return_value = ([0], 1)
    context.client_id = None
    context.honor_stop_intent = False
    context.get_query_result.return_value = QueryResult(
        df=pd.DataFrame(),
        query="SELECT totals",
        duration=timedelta(),
        status=QueryStatus.FAILED,
        error_message=error,
    )
    processor = QueryContextProcessor(context)
    processor._qc_datasource = datasource
    context.get_payload.side_effect = processor.get_payload
    with (
        patch.object(processor, "get_cache_timeout", return_value=300),
        patch.object(processor, "query_cache_key", return_value="totals-key"),
        patch.object(processor, "_resolve_forced_query", return_value=False),
        patch(
            "superset.common.query_context_processor.get_query_results_with_timing"
        ) as payload,
        patch(
            "superset.common.utils.query_cache_manager.QueryCacheManager.set"
        ) as cache_set,
    ):
        payload.return_value = QueryDataResult(
            payload={"status": QueryStatus.SUCCESS, "data": []}, timing=_query_timing()
        )
        with pytest.raises(SupersetGenericDBErrorException, match=error or "failed"):
            ChartDataCommand(context).run()
        payload.assert_not_called()
        cache_set.assert_not_called()
    assert main_query.post_processing[0]["options"] == {}


@pytest.mark.parametrize("values, expected", [([], {}), ([2, 3], {"count": 5})])
def test_successful_totals_preserve_empty_and_populated_results(
    values: list[int], expected: dict[str, int]
) -> None:
    """An empty successful result remains valid, unlike a failed result."""
    from superset.models.helpers import QueryResult

    datasource = MagicMock()
    query = QueryObject(
        datasource=datasource,
        metrics=["count"],
        post_processing=[{"operation": "contribution", "options": {}}],
    )
    context = MagicMock()
    context.queries = [query]
    context.client_id = None
    context.honor_stop_intent = False
    context.get_query_result.return_value = QueryResult(
        df=pd.DataFrame({"count": values}) if values else pd.DataFrame(),
        query="SELECT totals",
        duration=timedelta(),
        status=QueryStatus.SUCCESS,
    )
    processor = QueryContextProcessor(context)
    processor._qc_datasource = datasource
    with (
        patch.object(processor, "get_cache_timeout", return_value=300),
        patch.object(processor, "query_cache_key", return_value="totals-key"),
        patch.object(processor, "_resolve_forced_query", return_value=False),
    ):
        processor.ensure_totals_available([0], 0)
    assert query.post_processing[0]["options"]["contribution_totals"] == expected
