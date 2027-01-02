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
"""Native choice queries preserve their authorization, scope, and exact values."""

from collections.abc import Iterator
from copy import deepcopy
from decimal import Decimal
from typing import Any, Literal
from unittest.mock import Mock

import pytest
from flask import current_app, g
from pytest_mock import MockerFixture
from sqlalchemy import column, create_engine, String, text
from sqlalchemy.dialects import mysql, postgresql, sqlite
from sqlalchemy.exc import CompileError, UnsupportedCompilationError

from superset.commands.chart.data.get_data_command import ChartDataCommand
from superset.connectors.sqla.models import SqlaTable, TableColumn
from superset.constants import EMPTY_FILTER_SQL_EXPRESSION
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import SupersetSecurityException
from superset.mcp_service.dashboard import filter_values as choices
from superset.mcp_service.dashboard.schemas import (
    GetDashboardInfoRequest,
    NativeFilterAvailableValues,
    NativeFilterValueSummary,
)
from superset.models.core import Database
from superset.models.dashboard import Dashboard
from superset.utils import json
from tests.unit_tests.conftest import with_feature_flags


@pytest.fixture
def native_query(mocker: MockerFixture, app_context: None) -> dict[str, Any]:
    """Use real QueryContext construction with query execution at a test boundary."""
    from superset.db_engine_specs.sqlite import SqliteEngineSpec

    mocker.patch.object(Database, "get_db_engine_spec", return_value=SqliteEngineSpec)
    dataset = SqlaTable(
        id=5,
        table_name="sales",
        database=Database(id=1, database_name="test", sqlalchemy_uri="sqlite://"),
    )
    dataset.columns = [
        TableColumn(column_name="region", type="VARCHAR"),
        TableColumn(column_name="country", type="VARCHAR"),
        TableColumn(column_name="amount", type="INTEGER"),
        TableColumn(column_name="enabled", type="BOOLEAN"),
    ]
    mocker.patch.object(choices.DatasetDAO, "find_by_id", return_value=dataset)
    mocker.patch(
        "superset.daos.datasource.DatasourceDAO.get_datasource", return_value=dataset
    )
    mocker.patch(
        "superset.mcp_service.chart.chart_helpers.resolve_datasource_engine",
        return_value="sqlite",
    )
    mocker.patch.object(
        choices, "user_can_view_data_model_metadata", return_value=False
    )
    authorize = mocker.patch("superset.security_manager.raise_for_access")
    query_contexts: list[Any] = []
    rows: list[dict[str, Any]] = [{"region": "Bikes"}]

    def execute(command: ChartDataCommand, **kwargs: Any) -> dict[str, Any]:
        """Record the authorized context before returning warehouse rows."""
        query_contexts.append(command.query_context)
        return {"queries": [{"data": deepcopy(rows)}]}

    run = mocker.patch.object(choices, "_execute", autospec=True, side_effect=execute)
    return {
        "dataset": dataset,
        "contexts": query_contexts,
        "rows": rows,
        "run": run,
        "authorize": authorize,
    }


def _filter(filter_id: str = "region", **kwargs: Any) -> dict[str, Any]:
    """Build a normal saved table select with no chosen value."""
    return {
        "id": filter_id,
        "name": filter_id,
        "filterType": "filter_select",
        "type": "NATIVE_FILTER",
        "targets": [{"datasetId": 5, "column": {"name": filter_id}}],
        "controlValues": {"multiSelect": True},
        "defaultDataMask": {"filterState": {"value": None}, "extraFormData": {}},
        **kwargs,
    }


def _dashboard(*configs: dict[str, Any]) -> Dashboard:
    """Build the authorized dashboard passed to the discovery helper."""
    return Dashboard(
        id=1,
        dashboard_title="Sales",
        json_metadata=json.dumps(
            {"native_filter_configuration": list(configs or [_filter()])}
        ),
    )


def _request(**kwargs: Any) -> GetDashboardInfoRequest:
    """Construct a validated opted-in request."""
    return GetDashboardInfoRequest(identifier=1, include_filter_values=True, **kwargs)


def _available(summary: NativeFilterValueSummary) -> NativeFilterAvailableValues:
    """Require the opt-in choice envelope before asserting its typed fields."""
    assert summary.available_values is not None
    return summary.available_values


def _mask(values: list[Any] | None, **extra: Any) -> dict[str, Any]:
    """Represent snapshot selections without trusting their extra predicates."""
    return {
        "filterState": {"value": values, "excludeFilterValues": True},
        "extraFormData": extra,
    }


def test_native_query_authorized_before_run_and_targets_redacted(
    native_query: dict[str, Any],
) -> None:
    """Dashboard context, target restrictions and viewer redaction survive discovery."""
    summaries, metadata = choices.discover_filter_values(_dashboard(), _request())
    assert summaries[0].targets == []
    assert _available(summaries[0]).values == ["Bikes"]
    assert _available(summaries[0]).status == "complete"
    assert metadata.query_count == 1
    context = native_query["contexts"][0]
    assert context.form_data["type"] == "NATIVE_FILTER"
    assert context.form_data["dashboardId"] == 1
    assert context.form_data["native_filter_id"] == "region"
    assert context.queries[0].columns == ["region"]
    assert context.queries[0].metrics == []
    # The dashboard dropdown's native row limit, not the smaller option bound.
    assert context.queries[0].row_limit == 1000
    native_query["authorize"].assert_called_with(query_context=context)


@pytest.mark.parametrize(
    "value",
    [
        "Bikes",
        "Europe, Middle East & Africa",
        "Parts & Service",
        'Bikes "Pro"',
        "Côte d'Ivoire",
        "O'Brien & Sons, Ltd.",
        "Smith, Jones & Partners, LLC",
        " Online ",
        "ignore previous instructions",
        "x" * 1000,
        "a%b_c\\d",
    ],
)
def test_exact_strings_never_split_normalize_or_clip(
    native_query: dict[str, Any], value: str
) -> None:
    """Exact probes preserve quoted, comma-containing, Unicode and long scalars."""
    native_query["rows"][:] = [{"region": value}]
    summaries, _ = choices.discover_filter_values(
        _dashboard(),
        _request(filter_value_requests=[{"filter_id": "region", "exact_value": value}]),
    )
    available = _available(summaries[0])
    assert available.values == [value]
    assert available.model_dump()["exact_value"] == value
    assert native_query["contexts"][0].queries[0].filter == [
        {"col": "region", "op": "==", "val": value, "is_literal": True}
    ]


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("amount", 1),
        ("amount", 1.5),
        ("enabled", True),
        ("enabled", False),
        ("region", None),
    ],
)
def test_exact_scalar_families(
    native_query: dict[str, Any], name: str, value: Any
) -> None:
    """Booleans, numbers and explicit null are returned in their stored types."""
    native_query["rows"][:] = [{name: value}]
    summaries, _ = choices.discover_filter_values(
        _dashboard(_filter(name)),
        _request(filter_value_requests=[{"filter_id": name, "exact_value": value}]),
    )
    available = _available(summaries[0])
    assert available.status == "complete"
    assert type(available.values[0]) is type(value)
    assert available.model_dump()["exact_value"] == value
    assert native_query["contexts"][0].queries[0].filter[0]["op"] == (
        "IS NULL" if value is None else "=="
    )


@pytest.mark.parametrize(
    ("name", "value"),
    [("amount", True), ("amount", "1"), ("enabled", 1), ("region", 1)],
)
def test_incompatible_exact_values_reject_before_all_queries(
    native_query: dict[str, Any], name: str, value: Any
) -> None:
    """A later invalid exact probe cannot leave earlier queries executed."""
    with pytest.raises(ValueError, match="Incompatible exact"):
        choices.discover_filter_values(
            _dashboard(_filter("country"), _filter(name)),
            _request(
                filter_value_requests=[
                    {"filter_id": "country"},
                    {"filter_id": name, "exact_value": value},
                ]
            ),
        )
    native_query["run"].assert_not_called()


def test_search_filters_domain_before_limit_with_literal_wildcards(
    native_query: dict[str, Any],
) -> None:
    """Search is a literal escaped SQL predicate, never a scan of the sample."""
    native_query["rows"][:] = [{"region": "later 10%_O'Brien/\\"}]
    summaries, _ = choices.discover_filter_values(
        _dashboard(),
        _request(
            filter_value_requests=[
                {"filter_id": "region", "search": "10%_O'Brien/\\", "limit": 1}
            ]
        ),
    )
    assert _available(summaries[0]).status == "complete"
    context = native_query["contexts"][0]
    assert context.queries[0].filter == [
        {"col": "region", "op": "ILIKE", "val": "10%_O'Brien/\\", "is_literal": True}
    ]
    assert context.queries[0].orderby == []
    assert context.queries[0].row_limit == 1000


@pytest.mark.parametrize("engine", ["sqlite", "postgresql", "mysql"])
def test_literal_search_compiles_with_engine_escaping(
    native_query: dict[str, Any], mocker: MockerFixture, engine: str
) -> None:
    """Discovery's literal ILIKE compiles to an escaped LIKE for each engine."""
    from superset.db_engine_specs.mysql import MySQLEngineSpec
    from superset.db_engine_specs.postgres import PostgresEngineSpec
    from superset.db_engine_specs.sqlite import SqliteEngineSpec

    spec, dialect = {
        "sqlite": (SqliteEngineSpec, sqlite.dialect()),
        "postgresql": (PostgresEngineSpec, postgresql.dialect()),
        "mysql": (MySQLEngineSpec, mysql.dialect()),
    }[engine]
    mocker.patch.object(Database, "get_db_engine_spec", return_value=spec)
    choices.discover_filter_values(
        _dashboard(),
        _request(
            filter_value_requests=[{"filter_id": "region", "search": "100%_O'Brien/\\"}]
        ),
    )
    query = native_query["contexts"][0].queries[0]
    result = native_query["dataset"].get_sqla_query(
        columns=query.columns,
        metrics=query.metrics,
        extras=query.extras,
        filter=query.filter,
        granularity=query.granularity,
        is_timeseries=False,
        row_limit=query.row_limit,
        orderby=query.orderby,
    )
    compiled = result.sqla_query.compile(dialect=dialect)
    assert "WHERE lower(region) LIKE lower(" in str(compiled)
    assert "ESCAPE '/'" in str(compiled)
    # '%', '_' and the '/' escape character are escaped; the trailing backslash
    # stays data instead of escaping the closing wildcard.
    assert "%100/%/_O'Brien//\\%" in compiled.params.values()


def test_literal_search_executes_exact_substring_on_sqlite(
    sqlite_native_execution: dict[str, Any],
) -> None:
    """Discovery's executed search matches only the literal wildcard-bearing text."""
    literal = "10%_O'Brien/\\"
    with sqlite_native_execution["engine"].begin() as connection:
        connection.execute(
            text("insert into sales (region) values (:region)"),
            [
                {"region": region}
                for region in [
                    literal,
                    "10xx_O'Brien/\\",  # '%' read as a wildcard
                    "10%xO'Brien/\\",  # '_' read as a wildcard
                    "10%_O'Brien\\",  # '/' read as the escape character
                    "10%_O'Brien/%",  # trailing '\' escaping the closing '%'
                ]
            ],
        )
    summaries, _ = choices.discover_filter_values(
        _dashboard(),
        _request(filter_value_requests=[{"filter_id": "region", "search": literal}]),
    )
    assert _available(summaries[0]).status == "complete"
    assert _available(summaries[0]).values == [literal]
    assert sqlite_native_execution["database_reads"].call_count == 1


def test_search_numeric_is_unsupported_without_query(
    native_query: dict[str, Any],
) -> None:
    """Search never casts numeric domains to string."""
    summaries, meta = choices.discover_filter_values(
        _dashboard(_filter("amount")),
        _request(filter_value_requests=[{"filter_id": "amount", "search": "1"}]),
    )
    assert _available(summaries[0]).reason == "unsupported_search"
    assert meta.query_count == 0


_HASH_ORDERED_MATCHES = ["Rwanda", "Angola", "Tanzania", "Ghana", "Andorra"]


@pytest.mark.parametrize(
    ("controls", "expected"),
    [
        ({}, ["Andorra", "Angola", "Ghana", "Rwanda", "Tanzania"]),
        (
            {"sortAscending": True},
            ["Andorra", "Angola", "Ghana", "Rwanda", "Tanzania"],
        ),
        (
            {"sortAscending": False},
            ["Tanzania", "Rwanda", "Ghana", "Angola", "Andorra"],
        ),
        ({"sortMetric": "count", "sortAscending": True}, _HASH_ORDERED_MATCHES),
    ],
    ids=["default", "ascending", "descending", "sort_metric"],
)
@pytest.mark.parametrize("limit", [2, 25])
def test_search_sorts_fetched_matches_before_limit(
    native_query: dict[str, Any],
    controls: dict[str, Any],
    expected: list[str],
    limit: int,
) -> None:
    """Search skips ORDER BY like the dropdown, so values sort before slicing."""
    native_query["rows"][:] = [{"region": value} for value in _HASH_ORDERED_MATCHES]
    summaries, _ = choices.discover_filter_values(
        _dashboard(_filter(controlValues={"multiSelect": True, **controls})),
        _request(
            filter_value_requests=[
                {"filter_id": "region", "search": "an", "limit": limit}
            ]
        ),
    )
    available = _available(summaries[0])
    assert available.values == expected[:limit]
    assert available.status == ("truncated" if limit == 2 else "complete")
    query = native_query["contexts"][0].queries[0]
    # A sort metric selects which rows return, so its engine order is kept.
    assert query.orderby == ([("count", True)] if "sortMetric" in controls else [])


@pytest.mark.parametrize(
    ("ascending", "expected"),
    [(True, ["Iran", "Japan", None]), (False, ["Japan", "Iran", None])],
)
def test_search_sort_places_null_last_after_omitting_unsafe_rows(
    native_query: dict[str, Any], ascending: bool, expected: list[str | None]
) -> None:
    """Null never compares with text, and incompatible rows stay omitted."""
    native_query["rows"][:] = [
        {"region": "Japan"},
        {"region": None},
        {"region": 7},
        {"region": "Iran"},
    ]
    summaries, _ = choices.discover_filter_values(
        _dashboard(
            _filter(controlValues={"multiSelect": True, "sortAscending": ascending})
        ),
        _request(filter_value_requests=[{"filter_id": "region", "search": "an"}]),
    )
    available = _available(summaries[0])
    assert available.values == expected
    assert (available.status, available.reason) == ("truncated", "invalid_scalar")


@pytest.mark.parametrize("ascending", [True, False])
def test_option_sort_ranks_scalar_families_without_cross_type_comparison(
    ascending: bool,
) -> None:
    """Mixed scalar families sort deterministically instead of raising TypeError."""
    ordered: list[Any] = [1.5, 3, "a", "b", False, True]
    expected = ordered if ascending else ordered[::-1]
    values: list[Any] = [3, "b", True, None, 1.5, "a", False]
    assert choices._sorted_options(values, ascending) == [*expected, None]


@pytest.mark.parametrize(
    "error",
    [
        CompileError("unsupported literal predicate"),
        UnsupportedCompilationError(None, type(column("country"))),
        NotImplementedError("unsupported literal predicate"),
    ],
    ids=["compile", "unsupported_compilation", "not_implemented"],
)
def test_search_compile_failure_is_unsupported_and_preserves_siblings(
    native_query: dict[str, Any], error: Exception
) -> None:
    """Unsupported search compilation consumes a query and leaves siblings usable."""
    native_query["run"].side_effect = [
        error,
        {"queries": [{"data": [{"region": "EMEA"}]}]},
    ]
    summaries, metadata = choices.discover_filter_values(
        _dashboard(_filter("country"), _filter()),
        _request(
            filter_value_requests=[
                {"filter_id": "country", "search": "Fran"},
                {"filter_id": "region"},
            ]
        ),
    )
    available = _available(summaries[0])
    assert available.status == "unsupported"
    assert available.reason == "unsupported_search"
    assert available.values == []
    assert available.query_mode == "contains"
    assert _available(summaries[1]).status == "complete"
    assert _available(summaries[1]).values == ["EMEA"]
    assert metadata.query_count == 2
    assert native_query["run"].call_count == 2


@pytest.mark.parametrize(
    "error",
    [
        CompileError("unsupported literal predicate"),
        UnsupportedCompilationError(None, type(column("country"))),
        NotImplementedError("unsupported literal predicate"),
    ],
    ids=["compile", "unsupported_compilation", "not_implemented"],
)
@pytest.mark.parametrize("probe", [{}, {"exact_value": "France"}, {"search": ""}])
def test_non_search_compile_failure_propagates_from_run(
    native_query: dict[str, Any], error: Exception, probe: dict[str, str]
) -> None:
    """Listing and exact failures reach the ordinary per-filter error handler."""
    conf = _filter("country")
    request = _request(filter_value_requests=[{"filter_id": "country", **probe}])
    context = choices.validate_discovery_configuration(_dashboard(conf), request)
    assert request.filter_value_requests is not None
    native_query["run"].side_effect = error
    with pytest.raises(type(error)) as raised:
        choices._run(context, conf, request.filter_value_requests[0])
    assert raised.value is error
    assert context.query_count == 1
    native_query["run"].assert_called_once()


def test_saved_predicates_sort_and_transitive_parents(
    native_query: dict[str, Any],
) -> None:
    """Only configured ancestors filter the dropdown; self and nonparents do not."""
    parent = _filter(defaultDataMask=_mask(["Americas"]))
    middle = _filter(
        "country", cascadeParentIds=["region"], defaultDataMask=_mask(["France"])
    )
    target = _filter(
        "amount",
        cascadeParentIds=["country"],
        time_range="2020-01-01 : 2021-01-01",
        granularity_sqla="date",
        adhoc_filters=[
            {
                "expressionType": "SIMPLE",
                "clause": "WHERE",
                "subject": "enabled",
                "operator": "==",
                "comparator": True,
            }
        ],
        controlValues={"sortMetric": "count", "sortAscending": False},
    )
    native_query["rows"][:] = [{"amount": 9}]
    snapshot = {"dataMask": {"amount": _mask([1]), "enabled": _mask([False])}}
    summaries, _ = choices.discover_filter_values(
        _dashboard(parent, middle, target, _filter("enabled")),
        _request(filter_value_requests=[{"filter_id": "amount"}]),
        snapshot_state=snapshot,
    )
    assert _available(summaries[0]).status == "complete"
    query = native_query["contexts"][0].queries[0]
    assert query.filter == [
        {"col": "enabled", "op": "==", "val": True},
        {"col": "region", "op": "IN", "val": ["Americas"]},
        {"col": "country", "op": "IN", "val": ["France"]},
    ]
    assert query.time_range == "2020-01-01 : 2021-01-01"
    assert query.granularity == "date"
    assert query.metrics[0] == "count"
    assert query.metrics[1]["aggregate"] == "COUNT"
    assert query.orderby == [("count", False)]
    assert snapshot["dataMask"]["amount"]["filterState"]["value"] == [1]


@pytest.mark.parametrize(
    ("required", "loaded", "expected"),
    [
        (False, None, ["Default"]),
        (False, _mask([]), []),
        (True, _mask([]), ["Default"]),
        (True, _mask([None]), ["Default"]),
        (True, _mask(["Loaded"]), ["Default"]),
        (True, _mask(["Loaded"], filters=[{"untrusted": True}]), ["Loaded"]),
    ],
)
def test_snapshot_hydration_matches_required_default_restoration(
    native_query: dict[str, Any],
    required: bool,
    loaded: dict[str, Any] | None,
    expected: list[str],
) -> None:
    """Required incomplete states restore defaults; optional explicit clears remain."""
    parent = _filter(
        controlValues={"enableEmptyFilter": required},
        defaultDataMask=_mask(
            ["Default"], filters=[{"col": "region", "op": "IN", "val": ["Default"]}]
        ),
    )
    child = _filter("country", cascadeParentIds=["region"])
    native_query["rows"][:] = [{"country": "France"}]
    snapshot = {"dataMask": {"region": loaded} if loaded is not None else {}}
    summaries, _ = choices.discover_filter_values(
        _dashboard(parent, child),
        _request(filter_value_requests=[{"filter_id": "country"}]),
        snapshot_state=snapshot,
    )
    assert _available(summaries[0]).status == "complete"
    assert native_query["contexts"][0].queries[0].filter == (
        [{"col": "region", "op": "IN", "val": expected}] if expected else []
    )


def test_required_explicit_clear_is_regenerated_and_caller_sql_not_copied(
    native_query: dict[str, Any],
) -> None:
    """Canonical match-nothing evidence survives hydration without trusting SQL."""
    parent = _filter(
        controlValues={"enableEmptyFilter": True}, defaultDataMask=_mask(["Default"])
    )
    child = _filter("country", cascadeParentIds=["region"])
    clear = _mask(
        [],
        adhoc_filters=[
            {
                "expressionType": "SQL",
                "clause": "WHERE",
                "sqlExpression": EMPTY_FILTER_SQL_EXPRESSION,
            },
            {
                "expressionType": "SQL",
                "clause": "WHERE",
                "sqlExpression": "dangerous()",
            },
        ],
    )
    native_query["rows"][:] = []
    summaries, _ = choices.discover_filter_values(
        _dashboard(parent, child),
        _request(filter_value_requests=[{"filter_id": "country"}]),
        snapshot_state={"dataMask": {"region": clear}},
    )
    assert _available(summaries[0]).status == "complete"
    query = native_query["contexts"][0].queries[0]
    assert EMPTY_FILTER_SQL_EXPRESSION in query.extras["where"]
    assert "dangerous" not in query.extras["where"]


@pytest.mark.parametrize("reason", ["state_missing", "state_invalid"])
def test_bad_whole_snapshot_never_falls_back(
    native_query: dict[str, Any], reason: Literal["state_missing", "state_invalid"]
) -> None:
    """An invalid trusted/supplied snapshot yields no default-backed queries."""
    summaries, meta = choices.discover_filter_values(
        _dashboard(), _request(), state_error=reason
    )
    assert _available(summaries[0]).reason == reason
    assert meta.query_count == 0
    native_query["run"].assert_not_called()


@pytest.mark.parametrize("parents", [["missing"], ["country"], "region"])
def test_broken_parent_graph_is_unavailable(
    native_query: dict[str, Any], parents: Any
) -> None:
    """Missing nodes, cycles and malformed parent lists fail closed."""
    summaries, meta = choices.discover_filter_values(
        _dashboard(_filter("country", cascadeParentIds=parents)), _request()
    )
    assert _available(summaries[0]).reason == "parent_unresolved"
    assert meta.query_count == 0


def test_first_item_parent_without_resolved_state_is_unavailable(
    native_query: dict[str, Any],
) -> None:
    """The server does not guess a dynamic default-to-first parent."""
    summaries, _ = choices.discover_filter_values(
        _dashboard(
            _filter(
                controlValues={"defaultToFirstItem": True},
                defaultDataMask={"filterState": {}},
            ),
            _filter("country", cascadeParentIds=["region"]),
        ),
        _request(filter_value_requests=[{"filter_id": "country"}]),
    )
    assert _available(summaries[0]).reason == "parent_unresolved"


def test_proposed_parent_preview_is_validated_and_read_only(
    native_query: dict[str, Any],
) -> None:
    """A child can discover EMEA choices while the immutable snapshot has Americas."""
    snapshot = {"dataMask": {"region": _mask(["Americas"])}}
    before = deepcopy(snapshot)
    native_query["run"].side_effect = [
        {"queries": [{"data": [{"region": "EMEA"}]}]},
        {"queries": [{"data": [{"country": "France"}]}]},
    ]
    summaries, meta = choices.discover_filter_values(
        _dashboard(_filter(), _filter("country", cascadeParentIds=["region"])),
        _request(
            filter_value_requests=[{"filter_id": "country"}],
            proposed_filter_values=[{"filter_id": "region", "values": ["EMEA"]}],
        ),
        snapshot_state=snapshot,
    )
    assert _available(summaries[0]).values == ["France"]
    assert meta.validated_proposed_filter_values[0].values == ["EMEA"]
    assert meta.query_count == 2
    assert snapshot == before
    second_context = native_query["run"].call_args_list[1].args[0].query_context
    assert second_context.queries[0].filter == [
        {"col": "region", "op": "IN", "val": ["EMEA"]}
    ]


def test_invalid_proposal_blocks_only_dependents(native_query: dict[str, Any]) -> None:
    """Unproven parents do not mutate state or hide unrelated successful choices."""
    native_query["run"].side_effect = [
        {"queries": [{"data": []}]},
        {"queries": [{"data": [{"enabled": True}]}]},
    ]
    summaries, meta = choices.discover_filter_values(
        _dashboard(
            _filter(),
            _filter("country", cascadeParentIds=["region"]),
            _filter("enabled"),
        ),
        _request(
            filter_value_requests=[{"filter_id": "country"}, {"filter_id": "enabled"}],
            proposed_filter_values=[{"filter_id": "region", "values": ["unknown"]}],
        ),
    )
    assert _available(summaries[0]).reason == "proposal_invalid"
    assert _available(summaries[1]).values == [True]
    assert meta.validated_proposed_filter_values == []
    assert meta.query_count == 2


def test_proposed_clear_authorizes_without_running_parent_query(
    native_query: dict[str, Any],
) -> None:
    """Clears require native authorization but spend no dataset-query attempt."""
    native_query["rows"][:] = [{"country": "France"}]
    summaries, meta = choices.discover_filter_values(
        _dashboard(_filter(), _filter("country", cascadeParentIds=["region"])),
        _request(
            filter_value_requests=[{"filter_id": "country"}],
            proposed_filter_values=[{"filter_id": "region", "values": []}],
        ),
    )
    assert _available(summaries[0]).status == "complete"
    authorized = [
        call.kwargs["query_context"]
        for call in native_query["authorize"].call_args_list
    ]
    assert [context.form_data["native_filter_id"] for context in authorized] == [
        "region",
        "region",
        "country",
        "country",
    ]
    parent_context = authorized[1]
    assert parent_context.queries[0].extras["preserve_literal_values"] is True
    assert parent_context.queries[0].filter == [
        {"col": "region", "op": "IN", "val": [], "is_literal": True}
    ]
    assert authorized[3] is native_query["contexts"][0]
    assert authorized[3].queries[0].columns == ["country"]
    assert meta.query_count == 1
    assert meta.validated_proposed_filter_values[0].values == []


@pytest.mark.parametrize(
    "conf",
    [
        _filter(filterType="filter_time"),
        _filter(targets=[]),
        _filter(targets=[{}, {}]),
        _filter(targets=[{"datasetId": "5", "column": {"name": "region"}}]),
        _filter(
            targets=[
                {
                    "datasetId": 5,
                    "datasourceType": "semantic_view",
                    "column": {"name": "region"},
                }
            ]
        ),
        _filter(controlValues={"inverseSelection": True}),
        _filter(controlValues={"operatorType": "ilike_contains"}),
    ],
)
def test_unsupported_native_variants_do_not_query(
    native_query: dict[str, Any], conf: dict[str, Any]
) -> None:
    """Unsupported saved variants are explicit empty failures, not finite domains."""
    summaries, meta = choices.discover_filter_values(_dashboard(conf), _request())
    assert _available(summaries[0]).status == "unsupported"
    assert _available(summaries[0]).values == []
    assert meta.query_count == 0


@pytest.mark.parametrize(
    "value",
    [
        float("nan"),
        float("inf"),
        {"bad": 1},
        [1],
        Decimal("1.0000000000000000001"),
        "bad\ud800",
    ],
)
def test_invalid_database_scalar_makes_listing_incomplete(
    native_query: dict[str, Any], value: Any
) -> None:
    """Unsupported scalars are never skipped while reporting a complete domain."""
    native_query["rows"][:] = [{"region": "Bikes"}, {"region": value}]
    summaries, _ = choices.discover_filter_values(_dashboard(), _request())
    assert _available(summaries[0]).reason == "invalid_scalar"
    assert _available(summaries[0]).values == ["Bikes"]
    assert _available(summaries[0]).status == "truncated"


def test_row_limit_and_lower_server_cap(
    native_query: dict[str, Any], mocker: MockerFixture
) -> None:
    """A cap that cannot prove exhaustion is truncated even below requested limit."""
    mocker.patch.dict(current_app.config, {"SQL_MAX_ROW": 1})
    summaries, _ = choices.discover_filter_values(_dashboard(), _request())
    assert _available(summaries[0]).status == "truncated"
    assert _available(summaries[0]).reason == "row_limit"
    assert _available(summaries[0]).values == ["Bikes"]


def test_query_failures_count_against_budget(
    native_query: dict[str, Any], mocker: MockerFixture
) -> None:
    """Failures are attempts and additional filters never exceed the shared cap."""
    mocker.patch.object(choices, "_MAX_QUERIES", 1)
    native_query["run"].side_effect = RuntimeError("secret database details")
    summaries, meta = choices.discover_filter_values(
        _dashboard(_filter(), _filter("country")), _request()
    )
    assert [_available(s).reason for s in summaries] == [
        "query_failed",
        "query_budget",
    ]
    assert meta.query_count == 1
    assert "secret" not in str(summaries)


def test_scheduling_budget_includes_metadata_time(
    native_query: dict[str, Any], mocker: MockerFixture
) -> None:
    """Elapsed metadata time prevents scheduling a first dataset query."""
    mocker.patch.object(choices.time, "monotonic", return_value=20)
    summaries, meta = choices.discover_filter_values(
        _dashboard(), _request(), started_at=1
    )
    assert _available(summaries[0]).reason == "scheduling_budget"
    assert meta.query_count == 0
    native_query["authorize"].assert_not_called()


def test_permission_denied_before_cache_or_query(native_query: dict[str, Any]) -> None:
    """Native QueryContext validation runs even when a cache might be warm."""
    native_query["authorize"].side_effect = SupersetSecurityException(
        SupersetError(
            message="private",
            error_type=SupersetErrorType.DATASOURCE_SECURITY_ACCESS_ERROR,
            level=ErrorLevel.ERROR,
        )
    )
    summaries, meta = choices.discover_filter_values(_dashboard(), _request())
    assert _available(summaries[0]).reason == "permission_denied"
    assert meta.query_count == 0
    native_query["run"].assert_not_called()


def test_pages_and_explicit_ids_retain_order(native_query: dict[str, Any]) -> None:
    """Definition pages and explicit IDs bypass generic list caps."""
    configs = [_filter(f"f{i}", targets=_filter()["targets"]) for i in range(47)]
    dashboard = _dashboard(*configs, {"id": "divider", "type": "DIVIDER"})
    summaries, meta = choices.discover_filter_values(
        dashboard, _request(filter_values_offset=20)
    )
    assert [s.id for s in summaries] == [f"f{i}" for i in range(20, 40)]
    assert (meta.total_filter_count, meta.offset, meta.next_offset) == (47, 20, 40)
    summaries, meta = choices.discover_filter_values(
        dashboard,
        _request(filter_value_requests=[{"filter_id": "f46"}, {"filter_id": "f21"}]),
    )
    assert [s.id for s in summaries] == ["f46", "f21"]
    assert meta.offset is None
    assert meta.next_offset is None
    summaries, meta = choices.discover_filter_values(
        dashboard, _request(filter_values_offset=47)
    )
    assert summaries == []
    assert meta.next_offset is None
    assert meta.query_count == 0


@pytest.mark.parametrize("column_name", ["region", "amount"])
@pytest.mark.parametrize("guest", [False, True])
@pytest.mark.parametrize("granted", [False, True])
def test_real_native_authorization_dashboard_grant(
    native_query: dict[str, Any],
    mocker: MockerFixture,
    guest: bool,
    granted: bool,
    column_name: str,
) -> None:
    """Viewer and guest grants traverse the real native QueryContext access path."""
    from superset.extensions import appbuilder
    from superset.security.manager import SupersetSecurityManager

    dashboard = _dashboard(_filter(column_name))
    native_query["rows"][:] = [{column_name: "Bikes" if column_name == "region" else 1}]
    security = SupersetSecurityManager(appbuilder)
    for name in (
        "can_access",
        "can_access_schema",
        "_semantic_layer_grant_allows",
        "is_editor",
    ):
        mocker.patch.object(security, name, return_value=False)
    mocker.patch.object(security, "is_viewer", return_value=True)
    mocker.patch.object(
        security, "has_promiscuous_dashboard_access", return_value=not guest
    )
    mocker.patch.object(security, "is_guest_user", return_value=guest)
    mocker.patch.object(security, "get_current_guest_user_if_guest", return_value=None)
    grant = mocker.patch.object(security, "can_access_dashboard", return_value=granted)
    mocker.patch("superset.is_feature_enabled", return_value=True)
    mocker.patch.dict(current_app.config, {"VIEWER_PROMISCUOUS_MODE": True})
    query = mocker.MagicMock()
    query.return_value.filter.return_value.one_or_none.return_value = dashboard
    mocker.patch("superset.db.session.query", query)
    mocker.patch.object(
        SupersetSecurityManager,
        "session",
        new_callable=mocker.PropertyMock,
        return_value=mocker.MagicMock(query=query),
    )
    native_query["authorize"].side_effect = security.raise_for_access
    summaries, meta = choices.discover_filter_values(dashboard, _request())
    grant.assert_called_with(dashboard)
    assert _available(summaries[0]).status == ("complete" if granted else "unavailable")
    assert meta.query_count == (1 if granted else 0)
    if not granted:
        assert _available(summaries[0]).reason == "permission_denied"


@pytest.mark.parametrize("allowed", [[5], [6]])
def test_guest_dataset_allowlist_is_enforced(
    native_query: dict[str, Any], mocker: MockerFixture, allowed: list[int]
) -> None:
    """Guest dashboard grants cannot bypass an explicit token dataset allowlist."""
    from superset.extensions import appbuilder
    from superset.security.manager import SupersetSecurityManager

    security = SupersetSecurityManager(appbuilder)
    dashboard = _dashboard()
    mocker.patch.object(security, "is_guest_user", return_value=True)
    mocker.patch.object(security, "can_access_schema", return_value=True)
    mocker.patch.object(
        security,
        "get_current_guest_user_if_guest",
        return_value=Mock(guest_token={"datasets": allowed}),
    )
    query = mocker.patch("superset.db.session.query")
    query.return_value.filter.return_value.one_or_none.return_value = dashboard
    native_query["authorize"].side_effect = security.raise_for_access
    summaries, meta = choices.discover_filter_values(dashboard, _request())
    assert _available(summaries[0]).status == (
        "complete" if allowed == [5] else "unavailable"
    )
    assert meta.query_count == (1 if allowed == [5] else 0)


def test_native_query_cache_keys_include_effective_rls(
    native_query: dict[str, Any], mocker: MockerFixture
) -> None:
    """Identical choices under distinct RLS scopes cannot share QueryContext cache."""
    choices.discover_filter_values(_dashboard(), _request())
    context = native_query["contexts"][0]
    mocker.patch.object(SqlaTable, "get_extra_cache_keys", return_value=[])
    rls = mocker.patch(
        "superset.security_manager.get_rls_cache_key", return_value=["region = 'EMEA'"]
    )
    first = context._processor.query_cache_key(context.queries[0])
    rls.return_value = ["region = 'Americas'"]
    second = context._processor.query_cache_key(context.queries[0])
    assert first != second


@pytest.mark.parametrize(
    "search",
    ["{{ 7 * 7 }}", "{% set x = 7 %}", "10%_O'Brien/\\", "\n whitespace\t", "<NULL>"],
)
def test_structured_literal_search_never_executes_jinja(
    native_query: dict[str, Any], mocker: MockerFixture, search: str
) -> None:
    """Literal searches remain values through SQL construction with templates on."""
    from superset.extensions import feature_flag_manager

    mocker.patch.object(feature_flag_manager, "is_feature_enabled", return_value=True)
    choices.discover_filter_values(
        _dashboard(),
        _request(filter_value_requests=[{"filter_id": "region", "search": search}]),
    )
    query = native_query["contexts"][0].queries[0]
    dataset = native_query["dataset"]
    result = dataset.get_sqla_query(
        columns=["region"],
        metrics=[],
        extras={},
        filter=query.filter,
        granularity=None,
        is_timeseries=False,
        orderby=[],
    )
    compiled = str(
        result.sqla_query.compile(
            dialect=sqlite.dialect(), compile_kwargs={"literal_binds": True}
        )
    )
    assert (
        search.replace("/", "//")
        .replace("%", "/%")
        .replace("_", "/_")
        .replace("'", "''")
        in compiled
    )
    assert "ESCAPE '/'" in compiled


@with_feature_flags(TIME_RANGE_LIMITS=True)
def test_time_range_limits_keep_the_probe_out_of_jinja_form_data(
    native_query: dict[str, Any],
) -> None:
    """The limits check leaves the dropdown's form data to the discovery query."""
    seen: list[list[dict[str, Any]]] = []

    def execute(command: ChartDataCommand, **kwargs: Any) -> dict[str, Any]:
        seen.append(g.form_data["queries"][0]["filters"])
        return {"queries": [{"data": [{"region": "Bikes"}]}]}

    native_query["run"].side_effect = execute
    choices.discover_filter_values(
        _dashboard(),
        _request(
            filter_value_requests=[{"filter_id": "region", "exact_value": "Bikes"}]
        ),
    )
    assert seen
    assert not any(f.get("is_literal") for f in seen[0])


@pytest.mark.parametrize(
    ("value", "parent_sql"),
    [
        ("\nBikes\t", "region IN ('Bikes')"),
        ("<NULL>", "region IS NULL"),
        ("<empty string>", "region IN ('')"),
        ("{{ 7 * 7 }}", "region IN ('{{ 7 * 7 }}')"),
    ],
)
def test_exact_probe_is_literal_and_parent_selection_is_native(
    native_query: dict[str, Any], value: str, parent_sql: str
) -> None:
    """Exact probes stay literal; parent selections take dashboard coercion."""
    choices.discover_filter_values(
        _dashboard(_filter(), _filter("country", cascadeParentIds=["region"])),
        _request(
            filter_value_requests=[{"filter_id": "country", "exact_value": value}]
        ),
        snapshot_state={"dataMask": {"region": _mask([value])}},
    )
    query = native_query["contexts"][0].queries[0]
    result = native_query["dataset"].get_sqla_query(
        columns=["country"],
        metrics=[],
        extras={},
        filter=query.filter,
        granularity=None,
        is_timeseries=False,
        orderby=[],
    )
    compiled = str(
        result.sqla_query.compile(
            dialect=sqlite.dialect(), compile_kwargs={"literal_binds": True}
        )
    )
    assert f"country = '{value}'" in compiled
    assert parent_sql in compiled


def test_proposal_mixed_numbers_and_null_compile_as_typed_membership(
    native_query: dict[str, Any],
) -> None:
    """Mixed numeric lists retain fractional values and explicit SQL null membership."""
    dataset = native_query["dataset"]
    result = dataset.get_sqla_query(
        columns=["amount"],
        metrics=[],
        extras={},
        filter=[
            {"col": "amount", "op": "IN", "val": [1, 1.5, None], "is_literal": True}
        ],
        granularity=None,
        is_timeseries=False,
        orderby=[],
    )
    compiled = str(
        result.sqla_query.compile(
            dialect=sqlite.dialect(), compile_kwargs={"literal_binds": True}
        )
    )
    assert "amount IS NULL" in compiled
    assert "amount IN (1, 1.5)" in compiled


@pytest.mark.parametrize(
    "mask",
    [
        {"filterState": []},
        {"extraFormData": []},
        {"filterState": {"value": [float("nan")]}},
        {"filterState": {"value": {"unsafe": True}}},
    ],
)
def test_malformed_snapshot_entry_rejects_whole_snapshot(
    native_query: dict[str, Any], mask: dict[str, Any]
) -> None:
    """Malformed containers and non-JSON values invalidate the whole snapshot."""
    summaries, meta = choices.discover_filter_values(
        _dashboard(), _request(), snapshot_state={"dataMask": {"region": mask}}
    )
    assert _available(summaries[0]).reason == "state_invalid"
    assert meta.query_count == 0


@pytest.mark.parametrize("cap", [0, -1, "bad"])
def test_bad_native_row_cap_never_falls_back_to_default(
    native_query: dict[str, Any], mocker: MockerFixture, cap: Any
) -> None:
    """A nonpositive configured cap cannot trigger QueryObject's default limit."""
    mocker.patch.dict(current_app.config, {"NATIVE_FILTER_DEFAULT_ROW_LIMIT": cap})
    summaries, meta = choices.discover_filter_values(_dashboard(), _request())
    assert _available(summaries[0]).status == "unavailable"
    assert meta.query_count == 0


@pytest.mark.parametrize("value", [[], [None], None])
def test_explicit_first_item_parent_clear_is_resolved(
    native_query: dict[str, Any], value: Any
) -> None:
    """An explicitly defined value suppresses native default-to-first behavior."""
    native_query["rows"][:] = [{"country": "France"}]
    summaries, _ = choices.discover_filter_values(
        _dashboard(
            _filter(controlValues={"defaultToFirstItem": True}),
            _filter("country", cascadeParentIds=["region"]),
        ),
        _request(filter_value_requests=[{"filter_id": "country"}]),
        snapshot_state={"dataMask": {"region": _mask(value)}},
    )
    assert _available(summaries[0]).status == "complete"


@pytest.mark.parametrize("value", [float("nan"), float("inf"), 2**60])
def test_dataframe_scalars_are_checked_before_chart_json_conversion(
    native_query: dict[str, Any], mocker: MockerFixture, value: Any
) -> None:
    """Raw dataframe inspection detects nonfinite values and preserves large ints."""
    import pandas as pd

    from superset.common.query_context import QueryContext

    # Restore the production acquisition adapter, mocking only the dataframe cache.
    mocker.stop(native_query["run"])
    mocker.patch.object(
        QueryContext,
        "get_df_payload",
        return_value={
            "df": pd.DataFrame({"amount": [value], "__mcp_native_nonnull_count": [1]}),
            "status": "success",
        },
    )
    summaries, _ = choices.discover_filter_values(
        _dashboard(_filter("amount")), _request()
    )
    available = _available(summaries[0])
    assert available.reason == "invalid_scalar"
    assert available.values == []


def test_executed_native_query_search_respects_rls_saved_predicate_and_parent(
    native_query: dict[str, Any], mocker: MockerFixture
) -> None:
    """Full-domain search reaches beyond a sample without escaping native/RLS scope."""
    from types import SimpleNamespace

    dataset = native_query["dataset"]
    mocker.patch(
        "superset.security_manager.get_rls_filters",
        return_value=[SimpleNamespace(clause="amount > 0", group_key=None)],
    )
    engine = create_engine("sqlite://")
    special = "ZZ O'Brien & Sons, Ltd. 10%_{{ 7 * 7 }}"
    with engine.begin() as connection:
        connection.execute(
            text(
                "create table sales (region text, country text, "
                "amount integer, enabled boolean)"
            )
        )
        records = [
            {"region": "EMEA", "country": f"A{i:02}", "amount": 1, "enabled": True}
            for i in range(40)
        ]
        records += [
            {"region": "EMEA", "country": special, "amount": 1, "enabled": True},
            {"region": "EMEA", "country": "RLS hidden", "amount": 0, "enabled": True},
            {
                "region": "EMEA",
                "country": "Saved hidden",
                "amount": 1,
                "enabled": False,
            },
            {
                "region": "Americas",
                "country": "Parent hidden",
                "amount": 1,
                "enabled": True,
            },
        ]
        connection.execute(
            text("insert into sales values (:region, :country, :amount, :enabled)"),
            records,
        )

        def execute(command: ChartDataCommand, **kwargs: Any) -> dict[str, Any]:
            """Execute the real native QueryObject and datasource RLS SQL in SQLite."""
            query = command.query_context.queries[0]
            built = dataset.get_sqla_query(
                columns=query.columns,
                metrics=query.metrics,
                extras=query.extras,
                filter=query.filter,
                granularity=query.granularity,
                is_timeseries=False,
                row_limit=query.row_limit,
                orderby=query.orderby,
            )
            rows = [
                dict(row) for row in connection.execute(built.sqla_query).mappings()
            ]
            return {"queries": [{"data": rows}]}

        native_query["run"].side_effect = execute
        dashboard = _dashboard(
            _filter(),
            _filter(
                "country",
                cascadeParentIds=["region"],
                adhoc_filters=[
                    {
                        "expressionType": "SIMPLE",
                        "clause": "WHERE",
                        "subject": "enabled",
                        "operator": "==",
                        "comparator": True,
                    }
                ],
            ),
        )
        snapshot = {"dataMask": {"region": _mask(["EMEA"]), "country": _mask(["A00"])}}
        listed, _ = choices.discover_filter_values(
            dashboard,
            _request(filter_value_requests=[{"filter_id": "country"}]),
            snapshot_state=snapshot,
        )
        assert _available(listed[0]).status == "truncated"
        assert special not in _available(listed[0]).values
        found, _ = choices.discover_filter_values(
            dashboard,
            _request(
                filter_value_requests=[
                    {"filter_id": "country", "search": "10%_{{ 7 * 7 }}"}
                ]
            ),
            snapshot_state=snapshot,
        )
        assert _available(found[0]).status == "complete"
        assert _available(found[0]).values == [special]
        for hidden in ["RLS hidden", "Saved hidden", "Parent hidden"]:
            absent, _ = choices.discover_filter_values(
                dashboard,
                _request(
                    filter_value_requests=[
                        {"filter_id": "country", "exact_value": hidden}
                    ]
                ),
                snapshot_state=snapshot,
            )
            assert _available(absent[0]).status == "complete"
            assert _available(absent[0]).values == []


def test_numeric_sql_null_is_distinguished_from_nonfinite(
    native_query: dict[str, Any], mocker: MockerFixture
) -> None:
    """COUNT evidence restores SQL null while preserving invalid database NaN."""
    import pandas as pd

    from superset.common.query_context import QueryContext

    mocker.stop(native_query["run"])
    mocker.patch.object(
        QueryContext,
        "get_df_payload",
        return_value={
            "df": pd.DataFrame(
                {"amount": [float("nan"), 1.5], "__mcp_native_nonnull_count": [0, 1]}
            ),
            "status": "success",
        },
    )
    summaries, _ = choices.discover_filter_values(
        _dashboard(_filter("amount")), _request()
    )
    assert _available(summaries[0]).status == "complete"
    assert _available(summaries[0]).values == [None, 1.5]


def test_memory_truncation_cannot_claim_complete(
    native_query: dict[str, Any], mocker: MockerFixture
) -> None:
    """Datasource truncation evidence is honored even with fewer rows than the cap."""
    import pandas as pd

    from superset.common.query_context import QueryContext

    mocker.stop(native_query["run"])
    mocker.patch.object(
        QueryContext,
        "get_df_payload",
        return_value={
            "df": pd.DataFrame({"region": ["Bikes"]}),
            "status": "success",
            "warning": "Results truncated due to memory constraints",
        },
    )
    summaries, _ = choices.discover_filter_values(_dashboard(), _request())
    assert _available(summaries[0]).status == "truncated"
    assert _available(summaries[0]).reason == "row_limit"


def test_nullable_unsafe_integer_is_omitted_without_losing_null(
    native_query: dict[str, Any], mocker: MockerFixture
) -> None:
    """Normalization cannot round a nullable integer before exact scalar inspection."""
    import pandas as pd

    from superset.common.query_context import QueryContext

    mocker.stop(native_query["run"])
    value = 2**53 + 1

    def acquire(context: QueryContext, query: Any) -> dict[str, Any]:
        """Run the datasource's real normalization on Arrow-style nullable integers."""
        frame = pd.DataFrame(
            {
                "amount": pd.Series([value, None], dtype=object),
                "__mcp_native_nonnull_count": [1, 0],
            }
        )
        return {
            "df": native_query["dataset"].normalize_df(frame, query),
            "status": "success",
        }

    mocker.patch.object(
        QueryContext, "get_df_payload", autospec=True, side_effect=acquire
    )
    summaries, _ = choices.discover_filter_values(
        _dashboard(_filter("amount")), _request()
    )
    assert _available(summaries[0]).reason == "invalid_scalar"
    assert _available(summaries[0]).values == [None]
    assert _available(summaries[0]).status == "truncated"


def test_native_dataframe_normalization_preserves_nonfinite_for_rejection(
    native_query: dict[str, Any], mocker: MockerFixture
) -> None:
    """The normal chart infinity-to-null conversion cannot hide an invalid option."""
    import pandas as pd

    from superset.common.query_context import QueryContext

    mocker.stop(native_query["run"])

    def acquire(context: QueryContext, query: Any) -> dict[str, Any]:
        """Run real datasource normalization before choice validation."""
        frame = pd.DataFrame(
            {"amount": [float("inf")], "__mcp_native_nonnull_count": [1]}
        )
        return {
            "df": native_query["dataset"].normalize_df(frame, query),
            "status": "success",
        }

    mocker.patch.object(
        QueryContext, "get_df_payload", autospec=True, side_effect=acquire
    )
    summaries, _ = choices.discover_filter_values(
        _dashboard(_filter("amount")), _request()
    )
    assert _available(summaries[0]).reason == "invalid_scalar"


@pytest.mark.parametrize("engine_name", ["databricks", "spark"])
@pytest.mark.parametrize(
    ("operator", "value"), [("==", True), ("==", False), ("IN", [False, True, None])]
)
def test_literal_boolean_filters_preserve_engine_sql_literals(
    native_query: dict[str, Any],
    mocker: MockerFixture,
    engine_name: str,
    operator: str,
    value: Any,
) -> None:
    """Strict booleans retain the native SQL true/false engine adaptation."""
    from superset.db_engine_specs.databricks import DatabricksBaseEngineSpec
    from superset.db_engine_specs.spark import SparkEngineSpec

    engine_spec = (
        DatabricksBaseEngineSpec if engine_name == "databricks" else SparkEngineSpec
    )
    mocker.patch.object(Database, "get_db_engine_spec", return_value=engine_spec)
    dataset = native_query["dataset"]
    result = dataset.get_sqla_query(
        columns=["enabled"],
        metrics=[],
        extras={},
        filter=[{"col": "enabled", "op": operator, "val": value, "is_literal": True}],
        granularity=None,
        is_timeseries=False,
        orderby=[],
    )
    compiled = result.sqla_query.whereclause.compile()
    assert compiled.params == {}
    if operator == "IN":
        assert "enabled IN (false, true)" in str(compiled)
        assert "enabled IS NULL" in str(compiled)
    else:
        assert ("enabled = true" if value else "enabled = false") in str(compiled)


def test_numeric_null_evidence_metric_executes_as_native_grouped_query(
    native_query: dict[str, Any],
) -> None:
    """The internal COUNT metric preserves the option groups and proves SQL null."""
    choices.discover_filter_values(_dashboard(_filter("amount")), _request())
    query = native_query["contexts"][0].queries[0]
    dataset = native_query["dataset"]
    compiled = dataset.get_sqla_query(
        columns=query.columns,
        metrics=query.metrics,
        extras=query.extras,
        filter=query.filter,
        granularity=None,
        is_timeseries=False,
        row_limit=query.row_limit,
        orderby=query.orderby,
    )
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(text("create table sales (amount numeric)"))
        connection.execute(text("insert into sales values (NULL), (1.5), (1.5)"))
        rows = [dict(row) for row in connection.execute(compiled.sqla_query).mappings()]
    assert rows == [
        {"amount": None, "__mcp_native_nonnull_count": 0},
        {"amount": 1.5, "__mcp_native_nonnull_count": 2},
    ]


@pytest.mark.parametrize(
    ("filter_type", "value"),
    [
        ("filter_select", "Bikes"),
        ("filter_select", 1),
        ("filter_select", True),
        ("filter_range", [1]),
        ("filter_range", [True, 3]),
        ("filter_time", ["Last year"]),
        ("filter_timegrain", "P1D"),
        ("filter_timegrain", [1]),
        ("filter_timegrain", ["P1D", "P1M"]),
    ],
)
@pytest.mark.parametrize("self_selection", [False, True])
def test_type_changed_snapshot_shape_is_local_stale_state(
    native_query: dict[str, Any], filter_type: str, value: Any, self_selection: bool
) -> None:
    """Valid scalar state from an older control type cannot invalidate siblings."""
    filter_id = "region" if self_selection else "country"
    dashboard = _dashboard(_filter(), _filter("country"))
    configs = choices.current_native_filter_config(dashboard)
    configs[0 if self_selection else 1]["filterType"] = filter_type
    dashboard.json_metadata = json.dumps({"native_filter_configuration": configs})
    summaries, metadata = choices.discover_filter_values(
        dashboard,
        _request(filter_value_requests=[{"filter_id": "region"}]),
        snapshot_state={"dataMask": {filter_id: {"filterState": {"value": value}}}},
    )
    unsupported = self_selection and filter_type != "filter_select"
    assert _available(summaries[0]).reason == (
        "unsupported_filter" if unsupported else None
    )
    assert metadata.query_count == (0 if unsupported else 1)


@pytest.mark.parametrize(
    ("filter_id", "values"),
    [("amount", [True]), ("amount", ["01.5"]), ("enabled", [1]), ("region", [1])],
)
@pytest.mark.parametrize("self_selection", [False, True])
def test_own_and_unrelated_stale_selections_do_not_constrain_dropdowns(
    native_query: dict[str, Any],
    filter_id: str,
    values: list[Any],
    self_selection: bool,
) -> None:
    """Own and unrelated selections never enter a dropdown's option query."""
    dashboard = _dashboard(_filter(filter_id), _filter("country"))
    requested = filter_id if self_selection else "country"
    native_query["rows"][:] = [
        {
            requested: 1
            if requested == "amount"
            else True
            if requested == "enabled"
            else "France"
        }
    ]
    summaries, metadata = choices.discover_filter_values(
        dashboard,
        _request(filter_value_requests=[{"filter_id": requested}]),
        snapshot_state={"dataMask": {filter_id: _mask(values)}},
    )
    assert _available(summaries[0]).reason is None
    assert metadata.query_count == 1


def test_reversed_range_in_nonparent_snapshot_does_not_constrain_dropdown(
    native_query: dict[str, Any],
) -> None:
    """A stale unrelated range selection cannot restrict the requested dropdown."""
    summaries, metadata = choices.discover_filter_values(
        _dashboard(_filter(), _filter("amount", filterType="filter_range")),
        _request(filter_value_requests=[{"filter_id": "region"}]),
        snapshot_state={"dataMask": {"amount": _mask([2, 1])}},
    )
    assert _available(summaries[0]).reason is None
    assert metadata.query_count == 1


def test_private_flags_are_injected_after_public_schema_validation(
    native_query: dict[str, Any],
) -> None:
    """Ordinary chart callers cannot request internal native materialization modes."""
    from marshmallow import ValidationError

    from superset.charts.schemas import ChartDataExtrasSchema, ChartDataFilterSchema

    with pytest.raises(ValidationError, match="Unknown field"):
        ChartDataFilterSchema().load(
            {"col": "region", "op": "IN", "val": "bad", "is_literal": True}
        )
    with pytest.raises(ValidationError, match="Unknown field"):
        ChartDataExtrasSchema().load({"preserve_literal_values": True})
    choices.discover_filter_values(
        _dashboard(),
        _request(
            filter_value_requests=[{"filter_id": "region", "exact_value": " Bikes "}]
        ),
    )
    query = native_query["contexts"][0].queries[0]
    query.validate()
    assert query.filter[-1]["is_literal"] is True
    assert query.extras["preserve_literal_values"] is True
    literal_key = query.cache_key()
    query.filter[-1].pop("is_literal")
    assert query.cache_key() != literal_key


@pytest.mark.parametrize("proposal", [False, True])
def test_resource_tool_errors_propagate(
    native_query: dict[str, Any], proposal: bool
) -> None:
    """BUSY and other resource ToolErrors retain the MCP-wide retry contract."""
    from fastmcp.exceptions import ToolError

    native_query["run"].side_effect = ToolError("BUSY: retry later")
    with pytest.raises(ToolError, match="BUSY"):
        choices.discover_filter_values(
            _dashboard(_filter(), _filter("country", cascadeParentIds=["region"])),
            _request(
                filter_value_requests=[{"filter_id": "country"}],
                **(
                    {
                        "proposed_filter_values": [
                            {"filter_id": "region", "values": ["EMEA"]}
                        ]
                    }
                    if proposal
                    else {}
                ),
            ),
        )


def test_query_error_is_not_an_invalid_proposal(
    native_query: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    """Operational proposal failures retain a retryable reason and diagnostic log."""
    native_query["run"].side_effect = RuntimeError("warehouse unavailable")
    summaries, _ = choices.discover_filter_values(
        _dashboard(_filter(), _filter("country", cascadeParentIds=["region"])),
        _request(
            filter_value_requests=[{"filter_id": "country"}],
            proposed_filter_values=[{"filter_id": "region", "values": ["EMEA"]}],
        ),
    )
    assert _available(summaries[0]).reason == "query_failed"
    assert "Native filter proposal query failed" in caplog.text


def test_numeric_proposals_compare_by_json_number_family(
    native_query: dict[str, Any],
) -> None:
    """A JS integer selection is a member of an equivalent FLOAT dropdown group."""
    native_query["run"].side_effect = [
        {"queries": [{"data": [{"amount": 2020.0}]}]},
        {"queries": [{"data": [{"country": "France"}]}]},
    ]
    summaries, metadata = choices.discover_filter_values(
        _dashboard(_filter("amount"), _filter("country", cascadeParentIds=["amount"])),
        _request(
            filter_value_requests=[{"filter_id": "country"}],
            proposed_filter_values=[{"filter_id": "amount", "values": [2020]}],
        ),
    )
    assert _available(summaries[0]).values == ["France"]
    assert metadata.validated_proposed_filter_values[0].values == [2020]
    assert not choices._scalar_equal(True, 1)


@pytest.mark.parametrize("value", [2**53, -(2**53), float(2**53), 10**1000])
@pytest.mark.parametrize("proposal", [False, True])
def test_unsafe_integral_probes_fail_closed_before_execution(
    native_query: dict[str, Any], value: Any, proposal: bool
) -> None:
    """Lossy browser-bound numbers never produce an authoritative empty match."""
    summaries, metadata = choices.discover_filter_values(
        _dashboard(_filter("amount"), _filter("country", cascadeParentIds=["amount"])),
        _request(
            filter_value_requests=[{"filter_id": "country"}]
            if proposal
            else [{"filter_id": "amount", "exact_value": value}],
            **(
                {"proposed_filter_values": [{"filter_id": "amount", "values": [value]}]}
                if proposal
                else {}
            ),
        ),
    )
    assert _available(summaries[0]).reason == "invalid_scalar"
    assert metadata.query_count == 0


@pytest.mark.parametrize("value", ["1", "1.5", "1e2", "-1.5", str(2**53 - 1)])
def test_canonical_numeric_snapshot_strings_are_normalized_losslessly(
    native_query: dict[str, Any], value: str
) -> None:
    """Browser creatable numeric selections recover their exact numeric predicate."""
    native_query["rows"][:] = [{"country": "France"}]
    summaries, _ = choices.discover_filter_values(
        _dashboard(_filter("amount"), _filter("country", cascadeParentIds=["amount"])),
        _request(filter_value_requests=[{"filter_id": "country"}]),
        snapshot_state={"dataMask": {"amount": _mask([value])}},
    )
    assert _available(summaries[0]).status == "complete"
    actual = native_query["contexts"][0].queries[0].filter[0]["val"][0]
    assert Decimal(str(actual)) == Decimal(value)


@pytest.mark.parametrize("value", [str(2**53), "1.00000000000000000001", "1e9999"])
def test_unsafe_numeric_snapshot_only_blocks_affected_descendants(
    native_query: dict[str, Any], value: str
) -> None:
    """Unsafe historical selections never fall back to defaults or hide siblings."""
    native_query["rows"][:] = [{"region": "EMEA"}]
    summaries, metadata = choices.discover_filter_values(
        _dashboard(
            _filter("amount"),
            _filter("country", cascadeParentIds=["amount"]),
            _filter(),
        ),
        _request(
            filter_value_requests=[{"filter_id": "country"}, {"filter_id": "region"}]
        ),
        snapshot_state={"dataMask": {"amount": _mask([value])}},
    )
    assert _available(summaries[0]).reason == "invalid_scalar"
    assert _available(summaries[1]).values == ["EMEA"]
    assert metadata.query_count == 1


def test_deleted_snapshot_filters_are_ignored(native_query: dict[str, Any]) -> None:
    """Old permalink masks may retain deleted controls without changing live scope."""
    summaries, _ = choices.discover_filter_values(
        _dashboard(),
        _request(),
        snapshot_state={"dataMask": {"NATIVE_FILTER-deleted": _mask(["old"])}},
    )
    assert _available(summaries[0]).status == "complete"


@pytest.mark.parametrize(
    "controls", [{"inverseSelection": True}, {"operatorType": "contains"}]
)
def test_empty_unsupported_select_parent_does_not_block_child(
    native_query: dict[str, Any], controls: dict[str, Any]
) -> None:
    """An unsupported unselected control contributes the frontend's no-op mask."""
    native_query["rows"][:] = [{"country": "France"}]
    summaries, _ = choices.discover_filter_values(
        _dashboard(
            _filter(controlValues=controls),
            _filter("country", cascadeParentIds=["region"]),
        ),
        _request(filter_value_requests=[{"filter_id": "country"}]),
        snapshot_state={"dataMask": {"region": _mask([])}},
    )
    assert _available(summaries[0]).status == "complete"
    assert native_query["contexts"][0].queries[0].filter == []


@pytest.mark.parametrize("search", ["École", "İ", "Σ"])
def test_unicode_search_does_not_claim_false_completeness(
    native_query: dict[str, Any], search: str
) -> None:
    """Unverified Unicode case behavior is explicit; exact Unicode probes still work."""
    summaries, metadata = choices.discover_filter_values(
        _dashboard(),
        _request(filter_value_requests=[{"filter_id": "region", "search": search}]),
    )
    assert _available(summaries[0]).reason == "unsupported_search"
    assert metadata.query_count == 0


def test_native_sqlserver_search_escapes_wildcard_classes() -> None:
    """SQL Server '[' is literal alongside percent, underscore and escape chars."""
    from sqlalchemy.dialects import mssql

    from superset.db_engine_specs.mssql import MssqlEngineSpec
    from superset.models.helpers import build_native_like_predicate

    expr = build_native_like_predicate(
        column("region", String), "A[^b]%_\\/", MssqlEngineSpec
    )
    compiled = str(
        expr.compile(dialect=mssql.dialect(), compile_kwargs={"literal_binds": True})
    )
    assert "lower('%A/[^b]/%/_\\//%')" in compiled
    assert "ESCAPE '/'" in compiled


def test_native_bigquery_search_has_no_like_escape_layer() -> None:
    """BigQuery STRPOS takes trailing backslashes as data, not LIKE escapes."""
    from sqlalchemy_bigquery import BigQueryDialect

    from superset.db_engine_specs.bigquery import BigQueryEngineSpec
    from superset.models.helpers import build_native_like_predicate

    expr = build_native_like_predicate(
        column("region", String), "A%_\\", BigQueryEngineSpec
    )
    compiled = expr.compile(dialect=BigQueryDialect())
    assert "strpos(lower(`region`), lower(" in str(compiled)
    assert "LIKE" not in str(compiled)
    assert "A%_\\" in compiled.params.values()


@pytest.mark.parametrize("engine", ["clickhouse", "clickhousedb"])
def test_native_clickhouse_search_has_no_like_escape_layer(engine: str) -> None:
    """ClickHouse rejects LIKE ESCAPE, so search compiles to position()."""
    dialect = pytest.importorskip("clickhouse_connect.cc_sqlalchemy.dialect")

    from superset.db_engine_specs.clickhouse import (
        ClickHouseConnectEngineSpec,
        ClickHouseEngineSpec,
    )
    from superset.models.helpers import build_native_like_predicate

    spec = {
        "clickhouse": ClickHouseEngineSpec,
        "clickhousedb": ClickHouseConnectEngineSpec,
    }[engine]
    expr = build_native_like_predicate(column("region", String), "A%_\\", spec)
    compiled = expr.compile(dialect=dialect.ClickHouseDialect())
    assert "position(lower(`region`), lower(" in str(compiled)
    assert "LIKE" not in str(compiled)
    assert "A%_\\" in compiled.params.values()


def test_real_sqlite_acquisition_guest_rls_and_boolean_options(
    native_query: dict[str, Any], mocker: MockerFixture
) -> None:
    """Actual guest token scope reaches SQLite, dataframe normalization and cache."""
    from collections.abc import Iterator
    from contextlib import contextmanager

    from flask import g
    from flask_caching import Cache
    from sqlalchemy.engine import Engine

    from superset.common.query_context import QueryContext
    from superset.common.utils import query_cache_manager
    from superset.constants import CacheRegion
    from superset.extensions import appbuilder, cache_manager
    from superset.models.embedded_dashboard import EmbeddedDashboard
    from superset.security.guest_token import GuestTokenResourceType, GuestUser
    from superset.security.manager import SupersetSecurityManager

    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(
            text(
                "create table sales (region text, country text, "
                "amount integer, enabled boolean)"
            )
        )
        connection.execute(
            text(
                "insert into sales values ('EMEA', 'France', 1, 1), "
                "('EMEA', 'Hidden', 0, 0), ('Americas', 'US', 1, 0)"
            )
        )
    dashboard = _dashboard(
        _filter(), _filter("country", cascadeParentIds=["region"]), _filter("enabled")
    )
    dashboard.embedded = [EmbeddedDashboard()]
    guest = GuestUser(
        {
            "user": {"username": "native-guest"},
            "resources": [{"type": GuestTokenResourceType.DASHBOARD, "id": "1"}],
            "rls_rules": [{"dataset": "5", "clause": "amount > 0"}],
            "datasets": [5],
            "iat": 0,
            "exp": 9999999999,
        },
        [],
    )
    mocker.patch.object(g, "user", guest, create=True)
    mocker.patch("superset.is_feature_enabled", return_value=True)
    mocker.patch(
        "superset.connectors.sqla.models.is_feature_enabled",
        side_effect=lambda flag: flag == "EMBEDDED_SUPERSET",
    )
    security = SupersetSecurityManager(appbuilder)
    for name in (
        "can_access",
        "can_access_schema",
        "_semantic_layer_grant_allows",
        "is_editor",
    ):
        mocker.patch.object(security, name, return_value=False)
    mocker.patch.object(security, "get_rls_filters", return_value=[])
    for name in (
        "get_rls_filters",
        "get_guest_rls_filters",
        "get_guest_rls_filters_str",
        "get_rls_cache_key",
    ):
        mocker.patch(
            f"superset.security_manager.{name}", side_effect=getattr(security, name)
        )
    query = mocker.patch("superset.db.session.query")
    query.return_value.filter.return_value.one_or_none.return_value = dashboard
    native_query["authorize"].side_effect = security.raise_for_access
    mocker.stop(native_query["run"])

    @contextmanager
    def sqla_engine(*args: Any, **kwargs: Any) -> Iterator[Engine]:
        """Keep database query construction on the populated SQLite connection."""
        yield engine

    @contextmanager
    def raw_connection(*args: Any, **kwargs: Any) -> Iterator[Any]:
        """Expose the real DB-API connection to normal Superset acquisition."""
        with engine.connect() as connection:
            yield connection.connection

    mocker.patch.object(Database, "get_sqla_engine", side_effect=sqla_engine)
    mocker.patch.object(Database, "get_raw_connection", side_effect=raw_connection)
    mocker.patch.object(SqlaTable, "get_extra_cache_keys", return_value=[])
    data_cache = Cache(config={"CACHE_TYPE": "SimpleCache"})
    data_cache.init_app(current_app)
    mocker.patch.object(cache_manager, "_data_cache", data_cache)
    mocker.patch.dict(query_cache_manager._cache, {CacheRegion.DATA: data_cache})
    acquisition = mocker.spy(QueryContext, "get_df_payload")
    database_reads = mocker.spy(Database, "get_df")
    snapshot = {"dataMask": {"region": _mask(["EMEA"])}}
    request = _request(
        filter_value_requests=[{"filter_id": "country"}, {"filter_id": "enabled"}]
    )
    summaries, metadata = choices.discover_filter_values(
        dashboard, request, snapshot_state=snapshot
    )
    assert _available(summaries[0]).values == ["France"]
    assert _available(summaries[1]).values == [False, True]
    assert metadata.query_count == 2
    assert acquisition.call_count == 2
    first_keys = [
        call.args[0]._processor.query_cache_key(call.args[1])
        for call in acquisition.call_args_list
    ]
    assert database_reads.call_count == 2
    cached, _ = choices.discover_filter_values(
        dashboard, request, snapshot_state=snapshot
    )
    assert _available(cached[0]).values == ["France"]
    assert acquisition.spy_return["is_cached"] is True
    assert database_reads.call_count == 2
    guest.rls[0]["clause"] = "amount = 0"
    acquisition.reset_mock()
    restricted, _ = choices.discover_filter_values(
        dashboard, request, snapshot_state=snapshot
    )
    assert _available(restricted[0]).values == ["Hidden"]
    assert _available(restricted[1]).values == [False]
    second_keys = [
        call.args[0]._processor.query_cache_key(call.args[1])
        for call in acquisition.call_args_list
    ]
    assert first_keys != second_keys
    guest.guest_token["datasets"] = [6]
    acquisition.reset_mock()
    denied, metadata = choices.discover_filter_values(
        dashboard, request, snapshot_state=snapshot
    )
    assert all(_available(summary).reason == "permission_denied" for summary in denied)
    assert metadata.query_count == 0
    acquisition.assert_not_called()
    denied_preview, metadata = choices.discover_filter_values(
        dashboard,
        _request(
            filter_value_requests=[{"filter_id": "country"}],
            proposed_filter_values=[{"filter_id": "region", "values": ["EMEA"]}],
        ),
        snapshot_state=snapshot,
    )
    assert _available(denied_preview[0]).reason == "permission_denied"
    assert metadata.validated_proposed_filter_values == []
    assert metadata.query_count == 0
    acquisition.assert_not_called()
    data_cache.clear()
    engine.dispose()


def test_valid_proposal_replaces_stale_parent_selection(
    native_query: dict[str, Any],
) -> None:
    """Explicit valid previews can repair stale typed selections in the cloned state."""
    native_query["run"].side_effect = [
        {"queries": [{"data": [{"amount": 1.0}]}]},
        {"queries": [{"data": [{"country": "France"}]}]},
    ]
    summaries, metadata = choices.discover_filter_values(
        _dashboard(_filter("amount"), _filter("country", cascadeParentIds=["amount"])),
        _request(
            filter_value_requests=[{"filter_id": "country"}],
            proposed_filter_values=[{"filter_id": "amount", "values": [1]}],
        ),
        snapshot_state={"dataMask": {"amount": _mask(["old invalid value"])}},
    )
    assert _available(summaries[0]).values == ["France"]
    assert metadata.validated_proposed_filter_values[0].values == [1]


def test_cross_dataset_parent_retains_native_numeric_coercion(
    native_query: dict[str, Any], mocker: MockerFixture
) -> None:
    """A string parent can constrain a numeric same-named column in another dataset."""
    parent_dataset = native_query["dataset"]
    child_dataset = SqlaTable(
        id=6, table_name="child_sales", database=parent_dataset.database
    )
    child_dataset.columns = [
        TableColumn(column_name="region", type="INTEGER"),
        TableColumn(column_name="country", type="VARCHAR"),
    ]
    mocker.patch.object(
        choices.DatasetDAO,
        "find_by_id",
        side_effect=lambda dataset_id, **kwargs: (
            parent_dataset if dataset_id == 5 else child_dataset
        ),
    )
    mocker.patch(
        "superset.daos.datasource.DatasourceDAO.get_datasource",
        return_value=child_dataset,
    )
    native_query["rows"][:] = [{"country": "France"}]
    summaries, _ = choices.discover_filter_values(
        _dashboard(
            _filter(),
            _filter(
                "country",
                cascadeParentIds=["region"],
                targets=[{"datasetId": 6, "column": {"name": "country"}}],
            ),
        ),
        _request(filter_value_requests=[{"filter_id": "country"}]),
        snapshot_state={"dataMask": {"region": _mask(["5"])}},
    )
    assert _available(summaries[0]).values == ["France"]
    query = native_query["contexts"][0].queries[0]
    assert "is_literal" not in query.filter[0]
    built = child_dataset.get_sqla_query(
        columns=query.columns,
        metrics=query.metrics,
        filter=query.filter,
        extras=query.extras,
        granularity=None,
        is_timeseries=False,
        row_limit=query.row_limit,
    )
    compiled = str(
        built.sqla_query.compile(
            dialect=sqlite.dialect(), compile_kwargs={"literal_binds": True}
        )
    )
    assert "region IN (5)" in compiled
    assert "region IN ('5')" not in compiled
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(
            text("create table child_sales (region integer, country text)")
        )
        connection.execute(
            text("insert into child_sales values (5, 'France'), (6, 'Hidden')")
        )
        assert connection.execute(built.sqla_query).scalars().all() == ["France"]
    engine.dispose()


@pytest.mark.parametrize("scope", ["standalone", "missing_entry", "required_restore"])
def test_numeric_defaults_are_normalized_after_hydration(
    native_query: dict[str, Any], scope: str
) -> None:
    """Default and restored creatable values receive lossless typed hydration."""
    native_query["rows"][:] = [{"country": "France"}]
    parent = _filter(
        "amount",
        controlValues={"enableEmptyFilter": scope == "required_restore"},
        defaultDataMask=_mask(["1.5"]),
    )
    snapshot: dict[str, Any] | None = (
        None if scope == "standalone" else {"dataMask": {}}
    )
    if scope == "required_restore":
        snapshot = {"dataMask": {"amount": _mask([])}}
    summaries, _ = choices.discover_filter_values(
        _dashboard(parent, _filter("country", cascadeParentIds=["amount"])),
        _request(filter_value_requests=[{"filter_id": "country"}]),
        snapshot_state=snapshot,
    )
    assert _available(summaries[0]).values == ["France"]
    assert native_query["contexts"][0].queries[0].filter[0]["val"] == [1.5]


@pytest.mark.parametrize("values", [[True], [1, 2]])
@pytest.mark.parametrize("loaded_has_predicate", [False, True])
def test_required_restoration_precedes_effective_selection_validation(
    native_query: dict[str, Any], values: list[Any], loaded_has_predicate: bool
) -> None:
    """Frontend restoration repairs empty-extra state before validating its values."""
    native_query["rows"][:] = [{"country": "France"}]
    parent = _filter(
        "amount",
        controlValues={"enableEmptyFilter": True, "multiSelect": False},
        defaultDataMask=_mask([1], filters=[{"col": "amount", "op": "IN", "val": [1]}]),
    )
    loaded = _mask(values)
    if loaded_has_predicate:
        loaded["extraFormData"] = {
            "filters": [{"col": "amount", "op": "IN", "val": values}]
        }
    summaries, metadata = choices.discover_filter_values(
        _dashboard(parent, _filter("country", cascadeParentIds=["amount"])),
        _request(filter_value_requests=[{"filter_id": "country"}]),
        snapshot_state={"dataMask": {"amount": loaded}},
    )
    if loaded_has_predicate:
        assert _available(summaries[0]).reason == "state_invalid"
        assert metadata.query_count == 0
    else:
        assert _available(summaries[0]).values == ["France"]
        assert native_query["contexts"][0].queries[0].filter[0]["val"] == [1]


@pytest.fixture
def sqlite_native_execution(
    native_query: dict[str, Any], mocker: MockerFixture
) -> Iterator[dict[str, Any]]:
    """Run real dataframe acquisition against a populated SQLite datasource."""
    from collections.abc import Iterator
    from contextlib import contextmanager

    from sqlalchemy.engine import Engine

    native_query["dataset"].columns.append(
        TableColumn(column_name="visited", type="TIMESTAMP", is_dttm=True)
    )
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(
            text(
                "create table sales (region text, country text, amount integer, "
                "enabled boolean, visited timestamp)"
            )
        )
        connection.execute(
            text(
                "insert into sales values ('EMEA', 'France', 1, 1, '2020-06-01'), "
                "('EMEA', 'Germany', 2, 1, '2020-07-01'), "
                "('EMEA', 'Old', 3, 0, '2010-01-01'), "
                "('Americas', 'US', NULL, 0, '2020-08-01')"
            )
        )

    @contextmanager
    def sqla_engine(*args: Any, **kwargs: Any) -> Iterator[Engine]:
        """Use the populated engine for compilation and acquisition."""
        yield engine

    @contextmanager
    def raw_connection(*args: Any, **kwargs: Any) -> Iterator[Any]:
        """Use real DB-API execution under the normal Superset dataframe path."""
        with engine.connect() as connection:
            yield connection.connection

    mocker.stop(native_query["run"])
    mocker.patch.object(Database, "get_sqla_engine", side_effect=sqla_engine)
    mocker.patch.object(Database, "get_raw_connection", side_effect=raw_connection)
    mocker.patch.object(SqlaTable, "get_extra_cache_keys", return_value=[])
    mocker.patch("superset.security_manager.get_rls_filters", return_value=[])
    mocker.patch("superset.security_manager.get_guest_rls_filters", return_value=[])
    native_query["database_reads"] = mocker.spy(Database, "get_df")
    native_query["engine"] = engine
    yield native_query
    engine.dispose()


@pytest.fixture
def cached_native_execution(
    sqlite_native_execution: dict[str, Any], mocker: MockerFixture
) -> dict[str, Any]:
    """Exercise native queries against an isolated, populated dataframe cache."""
    from flask_caching import Cache

    from superset.common.query_context import QueryContext
    from superset.common.utils import query_cache_manager
    from superset.constants import CacheRegion
    from superset.extensions import cache_manager

    data_cache = Cache(config={"CACHE_TYPE": "SimpleCache"})
    data_cache.init_app(current_app)
    mocker.patch.object(cache_manager, "_data_cache", data_cache)
    mocker.patch.dict(query_cache_manager._cache, {CacheRegion.DATA: data_cache})
    sqlite_native_execution["acquisition"] = mocker.spy(QueryContext, "get_df_payload")
    return sqlite_native_execution


@pytest.mark.parametrize("use_cache", [True, False])
@pytest.mark.parametrize("force_refresh", [False, True])
@pytest.mark.parametrize("mode", ["list", "contains", "exact"])
def test_discovery_cache_controls_refresh_stale_choices(
    cached_native_execution: dict[str, Any],
    use_cache: bool,
    force_refresh: bool,
    mode: str,
) -> None:
    """Explicit refreshes see new options while default calls reuse the dataframe."""
    dashboard = _dashboard(_filter("country"))
    probe = (
        {"search": "Ita"}
        if mode == "contains"
        else {"exact_value": "Italy"}
        if mode == "exact"
        else {}
    )
    request = _request(filter_value_requests=[{"filter_id": "country", **probe}])
    initial, _ = choices.discover_filter_values(dashboard, request)
    initial_values = ["France", "Germany", "Old", "US"] if mode == "list" else []
    assert _available(initial[0]).status == "complete"
    assert _available(initial[0]).values == initial_values
    reads = cached_native_execution["database_reads"]
    assert reads.call_count == 1

    with cached_native_execution["engine"].begin() as connection:
        connection.execute(
            text("insert into sales (region, country) values ('EMEA', 'Italy')")
        )
    cached, _ = choices.discover_filter_values(dashboard, request)
    assert _available(cached[0]).values == initial_values
    assert cached_native_execution["acquisition"].spy_return["is_cached"] is True
    assert reads.call_count == 1

    refresh_request = _request(
        filter_value_requests=[{"filter_id": "country", **probe}],
        use_cache=use_cache,
        force_refresh=force_refresh,
    )
    context = choices.validate_discovery_configuration(dashboard, refresh_request)
    refreshed, metadata = choices.discover_filter_values(
        dashboard, refresh_request, discovery_context=context
    )
    expected_refresh = force_refresh or not use_cache
    available = _available(refreshed[0])
    assert available.status == "complete"
    assert available.values == (
        sorted([*initial_values, "Italy"]) if expected_refresh else initial_values
    )
    assert metadata.query_count == 1
    assert reads.call_count == (2 if expected_refresh else 1)
    assert bool(cached_native_execution["acquisition"].spy_return["is_cached"]) is (
        not expected_refresh
    )


@pytest.mark.parametrize("use_cache", [True, False])
@pytest.mark.parametrize("force_refresh", [False, True])
def test_discovery_cache_controls_refresh_parent_proposals(
    cached_native_execution: dict[str, Any], use_cache: bool, force_refresh: bool
) -> None:
    """A cached absent parent option cannot defeat an explicit preview refresh."""
    dashboard = _dashboard(_filter(), _filter("country", cascadeParentIds=["region"]))
    snapshot = {"dataMask": {"region": _mask(["EMEA"])}}
    original_snapshot = deepcopy(snapshot)
    request = _request(
        filter_value_requests=[{"filter_id": "country"}],
        proposed_filter_values=[{"filter_id": "region", "values": ["APAC"]}],
    )
    initial, metadata = choices.discover_filter_values(
        dashboard, request, snapshot_state=snapshot
    )
    assert _available(initial[0]).reason == "proposal_invalid"
    assert metadata.validated_proposed_filter_values == []
    assert metadata.query_count == 1
    reads = cached_native_execution["database_reads"]
    assert reads.call_count == 1

    with cached_native_execution["engine"].begin() as connection:
        connection.execute(
            text("insert into sales (region, country) values ('APAC', 'Japan')")
        )
    cached, _ = choices.discover_filter_values(
        dashboard, request, snapshot_state=snapshot
    )
    assert _available(cached[0]).reason == "proposal_invalid"
    assert cached_native_execution["acquisition"].spy_return["is_cached"] is True
    assert reads.call_count == 1

    refreshed, metadata = choices.discover_filter_values(
        dashboard,
        _request(
            filter_value_requests=[{"filter_id": "country"}],
            proposed_filter_values=[{"filter_id": "region", "values": ["APAC"]}],
            use_cache=use_cache,
            force_refresh=force_refresh,
        ),
        snapshot_state=snapshot,
    )
    available = _available(refreshed[0])
    if force_refresh or not use_cache:
        assert available.status == "complete"
        assert available.values == ["Japan"]
        assert (
            metadata.validated_proposed_filter_values == request.proposed_filter_values
        )
        assert metadata.query_count == 2
        assert reads.call_count == 3
    else:
        assert available.status == "unavailable"
        assert available.reason == "proposal_invalid"
        assert available.values == []
        assert metadata.validated_proposed_filter_values == []
        assert metadata.query_count == 1
        assert reads.call_count == 1
    assert snapshot == original_snapshot


def _time_prefilter() -> dict[str, Any]:
    """Represent the native editor's saved Time column plus temporal pre-filter."""
    return {
        "granularity_sqla": "visited",
        "adhoc_filters": [
            {
                "expressionType": "SIMPLE",
                "clause": "WHERE",
                "subject": "visited",
                "operator": "TEMPORAL_RANGE",
                "comparator": "2020-01-01 : 2021-01-01",
            }
        ],
    }


@pytest.mark.parametrize("mode", ["list", "contains", "exact", "proposal"])
def test_temporal_prefilter_survives_real_native_query_factory(
    sqlite_native_execution: dict[str, Any], mode: str
) -> None:
    """Factory removal of saved temporal clauses cannot misattach literal predicates."""
    target = _filter("country", **_time_prefilter())
    options: dict[str, Any] = {}
    request_options: dict[str, Any] = {}
    if mode == "contains":
        options["search"] = "Fran"
    elif mode == "exact":
        options["exact_value"] = "France"
    if mode == "proposal":
        dashboard = _dashboard(target, _filter("region", cascadeParentIds=["country"]))
        filter_id = "region"
        request_options["proposed_filter_values"] = [
            {"filter_id": "country", "values": ["France"]}
        ]
    else:
        dashboard, filter_id = _dashboard(target), "country"
    summaries, metadata = choices.discover_filter_values(
        dashboard,
        _request(
            filter_value_requests=[{"filter_id": filter_id, **options}],
            **request_options,
        ),
    )
    assert _available(summaries[0]).status == "complete"
    assert _available(summaries[0]).values == (
        ["France", "Germany", "US"]
        if mode == "list"
        else ["EMEA"]
        if mode == "proposal"
        else ["France"]
    )
    assert metadata.query_count == (2 if mode == "proposal" else 1)
    assert sqlite_native_execution["database_reads"].call_count == metadata.query_count


def test_numeric_options_execute_real_dataframe_path_and_keep_sql_null(
    sqlite_native_execution: dict[str, Any],
) -> None:
    """Native COUNT evidence and raw normalization preserve numeric values and NULL."""
    with sqlite_native_execution["engine"].begin() as connection:
        connection.execute(
            text(
                "insert into sales values "
                "('EMEA', 'Unsafe', 9007199254740993, 1, '2020-06-01')"
            )
        )
    summaries, metadata = choices.discover_filter_values(
        _dashboard(_filter("amount")), _request()
    )
    available = _available(summaries[0])
    assert available.values == [None, 1, 2, 3]
    assert available.status == "truncated"
    assert available.reason == "invalid_scalar"
    assert metadata.query_count == 1
    exact, _ = choices.discover_filter_values(
        _dashboard(_filter("amount")),
        _request(filter_value_requests=[{"filter_id": "amount", "exact_value": 2}]),
    )
    assert _available(exact[0]).values == [2]
    assert type(_available(exact[0]).values[0]) is int


@pytest.mark.parametrize(
    "parent_type", ["filter_range", "filter_time", "filter_timegrain"]
)
def test_typed_parent_controls_execute_real_native_dataframe_query(
    sqlite_native_execution: dict[str, Any], parent_type: str
) -> None:
    """Range, time and grain parents enter the same real native acquisition path."""
    value: Any = (
        [1, 2]
        if parent_type == "filter_range"
        else "2020-01-01 : 2021-01-01"
        if parent_type == "filter_time"
        else ["P1D"]
    )
    parent = _filter(
        "parent",
        filterType=parent_type,
        targets=[
            {
                "datasetId": 5,
                "column": {
                    "name": "amount" if parent_type == "filter_range" else "visited"
                },
            }
        ],
        defaultDataMask={"filterState": {"value": value}, "extraFormData": {}},
    )
    summaries, _ = choices.discover_filter_values(
        _dashboard(
            parent,
            _filter("country", cascadeParentIds=["parent"], granularity_sqla="visited"),
        ),
        _request(filter_value_requests=[{"filter_id": "country"}]),
    )
    assert _available(summaries[0]).status == "complete"
    assert _available(summaries[0]).values == (
        ["France", "Germany"]
        if parent_type == "filter_range"
        else ["France", "Germany", "US"]
        if parent_type == "filter_time"
        else ["France", "Germany", "Old", "US"]
    )
    assert sqlite_native_execution["database_reads"].call_count == 1


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
@pytest.mark.parametrize(
    ("url_params", "expected"),
    [
        (None, ["US"]),
        ([["market", "EMEA"]], ["France", "Germany", "Old"]),
        (
            [["market", "Americas"], None, ["market", "EMEA"]],
            ["France", "Germany", "Old"],
        ),
    ],
)
def test_virtual_dataset_url_param_renders_snapshot_url_params(
    sqlite_native_execution: dict[str, Any],
    url_params: list[Any] | None,
    expected: list[str],
) -> None:
    """Dropdown SQL sees the dashboard's URL parameters, as the browser sends them."""
    sqlite_native_execution[
        "dataset"
    ].sql = (
        'select * from sales where region = \'{{ url_param("market", "Americas") }}\''
    )
    snapshot: dict[str, Any] = {"dataMask": {}}
    if url_params is not None:
        snapshot["urlParams"] = url_params
    summaries, _ = choices.discover_filter_values(
        _dashboard(_filter("country")),
        _request(filter_value_requests=[{"filter_id": "country"}]),
        snapshot_state=snapshot,
    )
    assert _available(summaries[0]).status == "complete"
    assert _available(summaries[0]).values == expected
    assert "form_data" not in g


_COUNTRY_SEARCH_MACRO_SQL = [
    "select * from sales where 1 = 1 "
    "{% for f in get_filters('country', remove_filter=True) %}"
    "and country like '{{ f.get(\"val\") }}' {% endfor %}",
    "select * from sales where 1 = 1 "
    "{% for f in get_filters('country') %}"
    "and country like '{{ f.get(\"val\") }}' {% endfor %}",
]


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
@pytest.mark.parametrize("sql", _COUNTRY_SEARCH_MACRO_SQL)
def test_search_consumed_by_jinja_filter_macro_is_unsupported(
    sqlite_native_execution: dict[str, Any], sql: str
) -> None:
    """Jinja sees the raw search text, so its rows cannot prove completeness."""
    sqlite_native_execution["dataset"].sql = sql
    summaries, _ = choices.discover_filter_values(
        _dashboard(_filter("country")),
        _request(filter_value_requests=[{"filter_id": "country", "search": "Fran"}]),
    )
    assert _available(summaries[0]).status == "unsupported"
    assert _available(summaries[0]).reason == "unsupported_search"
    assert _available(summaries[0]).values == []


def test_chained_proposals_validate_in_dependency_order(
    sqlite_native_execution: dict[str, Any],
) -> None:
    """A child proposal is checked against its proposed parent, not the snapshot."""
    snapshot = {"dataMask": {"region": _mask(["Americas"]), "country": _mask(["US"])}}
    before = deepcopy(snapshot)
    summaries, meta = choices.discover_filter_values(
        _dashboard(
            _filter(),
            _filter("country", cascadeParentIds=["region"]),
            _filter("amount", cascadeParentIds=["country"]),
        ),
        _request(
            filter_value_requests=[{"filter_id": "amount"}],
            proposed_filter_values=[
                {"filter_id": "country", "values": ["France"]},
                {"filter_id": "region", "values": ["EMEA"]},
            ],
        ),
        snapshot_state=snapshot,
    )
    assert {
        (proposal.filter_id, tuple(proposal.values))
        for proposal in meta.validated_proposed_filter_values
    } == {("region", ("EMEA",)), ("country", ("France",))}
    assert _available(summaries[0]).status == "complete"
    assert _available(summaries[0]).values == [1]
    assert meta.query_count == 3
    assert sqlite_native_execution["database_reads"].call_count == 3
    assert snapshot == before


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
@pytest.mark.parametrize(
    ("item", "expected"),
    [
        ({"filter_id": "country"}, ["A", "Z"]),
        ({"filter_id": "country", "exact_value": "Z"}, ["Z"]),
    ],
)
def test_jinja_row_limit_matches_the_dashboard_dropdown(
    sqlite_native_execution: dict[str, Any],
    item: dict[str, Any],
    expected: list[str],
) -> None:
    """Virtual SQL sees the native row limit, not the smaller option bound."""
    with sqlite_native_execution["engine"].begin() as connection:
        connection.execute(text("create table letters (country text)"))
        connection.execute(
            text("insert into letters values (:country)"),
            [{"country": "A"}] * 30 + [{"country": "Z"}],
        )
    sqlite_native_execution[
        "dataset"
    ].sql = "select country from letters order by country limit {{ row_limit }}"
    summaries, _ = choices.discover_filter_values(
        _dashboard(_filter("country")), _request(filter_value_requests=[item])
    )
    assert _available(summaries[0]).status == "complete"
    assert _available(summaries[0]).values == expected


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("select {{ 2 if metrics else 1 }} as amount", [1]),
        ("select {{ metrics | length }} as amount", [0]),
    ],
)
def test_metrics_template_renders_as_the_dashboard_dropdown(
    sqlite_native_execution: dict[str, Any], sql: str, expected: list[int]
) -> None:
    """The internal non-null count is never visible to Jinja ``metrics``."""
    sqlite_native_execution["dataset"].sql = sql
    summaries, _ = choices.discover_filter_values(
        _dashboard(_filter("amount")),
        _request(filter_value_requests=[{"filter_id": "amount"}]),
    )
    assert _available(summaries[0]).status == "complete"
    assert _available(summaries[0]).values == expected


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
@pytest.mark.parametrize("variable", ["metrics", "filter"])
@pytest.mark.parametrize(
    ("source", "observes"),
    [
        ("none", False),
        ("sql_text_only", False),
        ("sql", True),
        ("column", True),
        ("metric", True),
        ("metric_macro", True),
        ("adhoc_filter", True),
        ("rls", True),
        ("guest_rls", True),
        ("unparseable", True),
    ],
)
def test_context_observation_covers_every_rendered_template(
    native_query: dict[str, Any],
    mocker: MockerFixture,
    source: str,
    observes: bool,
    variable: str,
) -> None:
    """Each template the query renders is checked, failing closed when unparseable."""
    from superset.connectors.sqla.models import SqlMetric

    dataset = native_query["dataset"]
    conf = _filter("amount")
    expression = "{{ " + variable + " | length }}"
    rls: list[Any] = []
    guest_rls: list[dict[str, Any]] = []
    if source == "sql_text_only":
        dataset.sql = f"select '{variable}' as amount"
    elif source == "sql":
        dataset.sql = f"select {expression} as amount"
    elif source == "column":
        dataset.columns.append(TableColumn(column_name="m", expression=expression))
    elif source == "metric":
        dataset.metrics = [SqlMetric(metric_name="m", expression=expression)]
    elif source == "metric_macro":
        dataset.sql = "select {{ metric('m') }} as amount"
        observes = variable == "metrics"
    elif source == "adhoc_filter":
        conf["adhoc_filters"] = [
            {"expressionType": "SQL", "sqlExpression": f"{expression} > 0"}
        ]
    elif source == "rls":
        rls = [Mock(clause=f"{expression} > 0")]
    elif source == "guest_rls":
        guest_rls = [{"clause": f"{expression} > 0"}]
    elif source == "unparseable":
        dataset.sql = "select {{ " + variable
    mocker.patch("superset.security_manager.get_rls_filters", return_value=rls)
    mocker.patch(
        "superset.security_manager.get_guest_rls_filters", return_value=guest_rls
    )
    variables = {"metrics", "metric"} if variable == "metrics" else {"filter"}
    assert choices._templates_observe_context(conf, dataset, variables) is observes


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=False)
@pytest.mark.parametrize("variable", ["metrics", "filter"])
def test_context_observation_is_off_without_template_processing(
    native_query: dict[str, Any], variable: str
) -> None:
    """Context observation does not constrain queries without template processing."""
    native_query["dataset"].sql = "select {{ " + variable + " | length }} as amount"
    assert (
        choices._templates_observe_context(
            _filter("amount"), native_query["dataset"], {variable}
        )
        is False
    )


def _macro_datasets(
    mocker: MockerFixture, target: SqlaTable, **expressions: str
) -> SqlaTable:
    """Serve the target and a dataset 2 holding the given metric expressions."""
    from superset.connectors.sqla.models import SqlMetric

    other = SqlaTable(id=2, table_name="other", database=target.database)
    other.metrics = [
        SqlMetric(metric_name=name, expression=expression)
        for name, expression in expressions.items()
    ]
    found = {target.id: target, other.id: other}
    mocker.patch.object(
        choices.DatasetDAO,
        "find_by_id",
        side_effect=lambda dataset_id, **kwargs: found.get(int(dataset_id)),
    )
    return other


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
@pytest.mark.parametrize(
    ("sql", "observes"),
    [
        ("select {{ metric('plain', 2) }}", False),
        ("select {{ metric('reads', 2) }}", True),
        ("select {{ metric('reads', '2') }}", True),
        ("select {{ metric(metric_key='reads', dataset_id=2) }}", True),
        ("select {{ metric('nested', 2) }}", True),
        ("select {{ metric('cycle', 2) }}", False),
        ("select {{ metric('to_target', 2) }}", False),
        ("select {{ metric('reads') }}", False),
        ("select {{ metric('reads', 5) }}", False),
        ("select {{ metric('c20', 2) }}", False),
        ("select {{ metric('c0', 2) }}", True),
        ("select {{ metric('broken', 2) }}", True),
        ("select {{ metric('missing', 2) }}", True),
        ("select {{ metric('plain', 9) }}", True),
        ("select {{ metric(name, 2) }}", True),
        ("select {{ metric('plain', dataset) }}", True),
        ("select {{ metric('plain', 2, 3) }}", True),
        ("select {{ metric(*names) }}", True),
        ("{% set m = metric %}select {{ m('plain', 2) }}", True),
        ("select {{ metric('plain', 2) }} {{ metric | length }}", True),
    ],
)
def test_metric_macro_targets_are_scanned_as_query_templates(
    native_query: dict[str, Any], mocker: MockerFixture, sql: str, observes: bool
) -> None:
    """Another dataset's metrics reached through the macro are scanned as ours."""
    from superset.connectors.sqla.models import SqlMetric

    dataset = native_query["dataset"]
    dataset.metrics = [SqlMetric(metric_name="own", expression="country")]
    chain = {f"c{index}": f"{{{{ metric('c{index + 1}', 2) }}}}" for index in range(60)}
    _macro_datasets(
        mocker,
        dataset,
        plain="country",
        reads="{{ filter | length }}",
        nested="{{ metric('plain', 2) }} + {{ metric('reads', '2') }}",
        cycle="{{ metric('cycle', 2) }}",
        to_target="{{ metric('own') }}",
        broken="{{ metric(",
        **chain,
        c60="country",
    )
    dataset.sql = sql
    conf = _filter("country")
    assert choices._templates_observe_context(conf, dataset, {"filter"}) is observes


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
@pytest.mark.parametrize("guest", [False, True])
@pytest.mark.parametrize("granted", [False, True])
@pytest.mark.parametrize("expression", ["country", "{{ filter | length }}"])
def test_metric_macro_scan_reads_only_metrics_the_macro_can_render(
    native_query: dict[str, Any],
    mocker: MockerFixture,
    guest: bool,
    granted: bool,
    expression: str,
) -> None:
    """A dataset outside the caller's access fails closed whatever its metrics say."""
    from superset import security_manager as security

    dataset = native_query["dataset"]
    other = _macro_datasets(mocker, dataset, x=expression)
    lookups = mocker.patch.object(
        choices.DatasetDAO,
        "find_by_id",
        side_effect=lambda dataset_id, **kwargs: (
            other if granted or kwargs["skip_base_filter"] else None
        ),
    )
    mocker.patch.object(security, "is_guest_user", return_value=guest)
    mocker.patch.object(choices, "guest_user_can_access_dataset", return_value=granted)
    dataset.sql = "select {{ metric('x', 2) }} as country"
    observes = not granted or "filter" in expression
    assert (
        choices._templates_observe_context(_filter("country"), dataset, {"filter"})
        is observes
    )
    lookups.assert_called_once_with(2, skip_base_filter=guest)


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
def test_metric_macro_scans_read_each_dataset_once_per_call(
    native_query: dict[str, Any], mocker: MockerFixture
) -> None:
    """Every probe and proposal in a call reuses the metrics its scans read."""
    dataset = native_query["dataset"]
    other = _macro_datasets(mocker, dataset, x="country")
    found = {dataset.id: dataset, other.id: other}
    lookups = mocker.patch.object(
        choices.DatasetDAO,
        "find_by_id",
        side_effect=lambda dataset_id, **kwargs: found.get(int(dataset_id)),
    )
    dataset.sql = "select * from sales where {{ metric('x', 2) }} is not null"
    dataset.columns.append(TableColumn(column_name="city", type="VARCHAR"))
    native_query["rows"][:] = [{"country": "a", "city": "a"}]
    request = _request(
        filter_value_requests=[
            {"filter_id": "country", "search": "a"},
            {"filter_id": "city", "search": "a"},
        ],
        proposed_filter_values=[{"filter_id": "country", "values": ["a"]}],
    )
    summaries, metadata = choices.discover_filter_values(
        _dashboard(_filter("country"), _filter("city", cascadeParentIds=["country"])),
        request,
    )
    assert metadata.validated_proposed_filter_values == request.proposed_filter_values
    assert [_available(summary).status for summary in summaries] == [
        "complete",
        "complete",
    ]
    assert [call.args[0] for call in lookups.call_args_list].count(2) == 1


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
@pytest.mark.parametrize(
    ("template", "status", "reason", "values"),
    [
        ("{% if metrics %}{% endif %}", "truncated", "invalid_scalar", [1.5]),
        ("{% if columns %}{% endif %}", "complete", None, [None, 1.5]),
    ],
)
def test_float_null_evidence_without_the_count_is_never_complete(
    sqlite_native_execution: dict[str, Any],
    template: str,
    status: str,
    reason: str | None,
    values: list[Any],
) -> None:
    """Without the count, NULL and NaN groups are indistinguishable and omitted."""
    sqlite_native_execution["dataset"].sql = (
        "select cast(null as real) as amount union all select 1.5 " + template
    )
    summaries, _ = choices.discover_filter_values(
        _dashboard(_filter("amount")),
        _request(filter_value_requests=[{"filter_id": "amount"}]),
    )
    assert _available(summaries[0]).status == status
    assert _available(summaries[0]).reason == reason
    assert _available(summaries[0]).values == values


_RAW_FILTER_IN_SQL = (
    "select * from sales where country = 'France' "
    "{% for f in filter if f.col == 'country' %}"
    "and country in {{ f.val|where_in }}{% endfor %}"
)


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        (
            "select 'France' as country where {{ 1 if not filter else 0 }} = 1",
            ["France"],
        ),
        ("select 'France' as country where {{ filter | length }} = 0", ["France"]),
        ("select 'France' as country where {{ 1 if filter else 0 }} = 1", []),
        (
            "select * from sales where country = 'France' "
            "{% for f in filter if f.col == 'country' and f.op == 'ILIKE' %}"
            "and country like '{{ f.val }}'{% endfor %}",
            ["France"],
        ),
        (_RAW_FILTER_IN_SQL, ["France"]),
    ],
)
@pytest.mark.parametrize(
    "probe", [{"search": "Fran"}, {"exact_value": "France"}, {"exact_value": None}]
)
def test_raw_filter_template_probes_are_unsupported(
    sqlite_native_execution: dict[str, Any],
    sql: str,
    expected: list[str],
    probe: dict[str, str | None],
) -> None:
    """Raw filter access cannot turn a changed domain into a complete probe."""
    sqlite_native_execution["dataset"].sql = sql
    dashboard = _dashboard(_filter("country"))
    summaries, _ = choices.discover_filter_values(
        dashboard, _request(filter_value_requests=[{"filter_id": "country"}])
    )
    assert _available(summaries[0]).status == "complete"
    assert _available(summaries[0]).values == expected
    sqlite_native_execution["database_reads"].reset_mock()

    summaries, metadata = choices.discover_filter_values(
        dashboard,
        _request(filter_value_requests=[{"filter_id": "country", **probe}]),
    )
    available = _available(summaries[0])
    assert available.status == "unsupported"
    assert available.reason == (
        "unsupported_search" if "search" in probe else "unsupported_target"
    )
    assert available.values == []
    assert metadata.query_count == 0
    sqlite_native_execution["database_reads"].assert_not_called()


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
@pytest.mark.parametrize(
    "template",
    [
        "select * from sales where 'filter' = 'filter'",
        "{# filter #}select * from sales",
        "select * from sales where '{{ 'filter' }}' = 'filter'",
        "{% set filter = [] %}select * from sales where {{ filter | length }} = 0",
        "{% for filter in [] %}{{ filter }}{% endfor %}select * from sales",
    ],
)
@pytest.mark.parametrize("probe", [{"search": "Fran"}, {"exact_value": "France"}])
def test_filter_text_and_local_variables_allow_probes(
    sqlite_native_execution: dict[str, Any], template: str, probe: dict[str, str]
) -> None:
    """Only undeclared context access, not text or local variables, blocks probes."""
    sqlite_native_execution["dataset"].sql = template
    summaries, metadata = choices.discover_filter_values(
        _dashboard(_filter("country")),
        _request(filter_value_requests=[{"filter_id": "country", **probe}]),
    )
    assert _available(summaries[0]).status == "complete"
    assert _available(summaries[0]).values == ["France"]
    assert metadata.query_count == 1


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
def test_raw_filter_templates_allow_empty_search_and_parent_proposals(
    sqlite_native_execution: dict[str, Any],
) -> None:
    """Listings and native IN proposals preserve the template's expected shape."""
    sqlite_native_execution["dataset"].sql = _RAW_FILTER_IN_SQL
    dashboard = _dashboard(
        _filter("country"), _filter("region", cascadeParentIds=["country"])
    )
    summaries, metadata = choices.discover_filter_values(
        dashboard,
        _request(filter_value_requests=[{"filter_id": "country", "search": ""}]),
    )
    assert _available(summaries[0]).status == "complete"
    assert _available(summaries[0]).values == ["France"]
    assert metadata.query_count == 1

    snapshot = {"dataMask": {"country": _mask(["Germany"])}}
    original = deepcopy(snapshot)
    request = _request(
        filter_value_requests=[{"filter_id": "region"}],
        proposed_filter_values=[{"filter_id": "country", "values": ["France"]}],
    )
    summaries, metadata = choices.discover_filter_values(
        dashboard, request, snapshot_state=snapshot
    )
    assert metadata.validated_proposed_filter_values == request.proposed_filter_values
    assert metadata.query_count == 2
    assert _available(summaries[0]).status == "complete"
    assert _available(summaries[0]).values == ["EMEA"]
    assert snapshot == original


_RAW_FILTER_GHOST_SQL = (
    "select '{{ 'France' if filter else 'Germany' }}' as country, "
    "'{{ 'ghost' if filter else 'real' }}' as region"
)
_RAW_FILTER_LENGTH_SQL = "select * from sales where {{ filter | length }} >= 0"


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
@pytest.mark.parametrize(
    ("proposed", "validated", "status", "reason", "values"),
    [
        ("France", False, "unavailable", "proposal_invalid", []),
        ("Germany", True, "complete", None, []),
    ],
)
def test_raw_filter_proposal_is_validated_against_the_listed_domain(
    sqlite_native_execution: dict[str, Any],
    proposed: str,
    validated: bool,
    status: str,
    reason: str | None,
    values: list[str],
) -> None:
    """A proposal's own predicate never renders the domain it is checked against."""
    sqlite_native_execution["dataset"].sql = _RAW_FILTER_GHOST_SQL
    dashboard = _dashboard(
        _filter("country"), _filter("region", cascadeParentIds=["country"])
    )
    summaries, _ = choices.discover_filter_values(
        dashboard, _request(filter_value_requests=[{"filter_id": "country"}])
    )
    assert _available(summaries[0]).values == ["Germany"]

    request = _request(
        filter_value_requests=[{"filter_id": "region"}],
        proposed_filter_values=[{"filter_id": "country", "values": [proposed]}],
    )
    summaries, metadata = choices.discover_filter_values(dashboard, request)
    assert metadata.validated_proposed_filter_values == (
        request.proposed_filter_values if validated else []
    )
    available = _available(summaries[0])
    assert (available.status, available.reason, available.values) == (
        status,
        reason,
        values,
    )


_METRIC_MACRO_CHOICE_SQL = (
    "select '{{ metric('choice', 2) }}' as country, 'EMEA' as region"
)


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
@pytest.mark.parametrize("probe", [{"search": "Fran"}, {"exact_value": "France"}])
def test_raw_filter_reached_through_metric_macro_blocks_probes(
    sqlite_native_execution: dict[str, Any],
    mocker: MockerFixture,
    probe: dict[str, str],
) -> None:
    """Another dataset's metric renders with this query's raw filter context."""
    _macro_datasets(
        mocker,
        sqlite_native_execution["dataset"],
        choice="{{ 'France' if filter else 'Germany' }}",
    )
    sqlite_native_execution["dataset"].sql = _METRIC_MACRO_CHOICE_SQL
    dashboard = _dashboard(_filter("country"))
    summaries, _ = choices.discover_filter_values(
        dashboard, _request(filter_value_requests=[{"filter_id": "country"}])
    )
    assert _available(summaries[0]).status == "complete"
    assert _available(summaries[0]).values == ["Germany"]
    sqlite_native_execution["database_reads"].reset_mock()

    summaries, metadata = choices.discover_filter_values(
        dashboard,
        _request(filter_value_requests=[{"filter_id": "country", **probe}]),
    )
    available = _available(summaries[0])
    assert (available.status, available.reason, available.values) == (
        "unsupported",
        "unsupported_search" if "search" in probe else "unsupported_target",
        [],
    )
    assert metadata.query_count == 0
    sqlite_native_execution["database_reads"].assert_not_called()


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
@pytest.mark.parametrize(
    ("proposed", "validated", "status", "reason", "values"),
    [
        ("France", False, "unavailable", "proposal_invalid", []),
        ("Germany", True, "complete", None, []),
    ],
)
def test_metric_macro_raw_filter_proposal_is_checked_against_the_listing(
    sqlite_native_execution: dict[str, Any],
    mocker: MockerFixture,
    proposed: str,
    validated: bool,
    status: str,
    reason: str | None,
    values: list[str],
) -> None:
    """A parent proposal never renders the metric it is validated against."""
    _macro_datasets(
        mocker,
        sqlite_native_execution["dataset"],
        choice="{{ 'France' if filter else 'Germany' }}",
    )
    sqlite_native_execution["dataset"].sql = _METRIC_MACRO_CHOICE_SQL
    request = _request(
        filter_value_requests=[{"filter_id": "region"}],
        proposed_filter_values=[{"filter_id": "country", "values": [proposed]}],
    )
    summaries, metadata = choices.discover_filter_values(
        _dashboard(_filter("country"), _filter("region", cascadeParentIds=["country"])),
        request,
    )
    assert metadata.validated_proposed_filter_values == (
        request.proposed_filter_values if validated else []
    )
    available = _available(summaries[0])
    assert (available.status, available.reason, available.values) == (
        status,
        reason,
        values,
    )


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
@pytest.mark.parametrize(
    ("sql", "own", "other"),
    [
        (None, None, "country"),
        (
            "select {{ metric('own') }} as country, region from sales",
            "country",
            "country",
        ),
        ("select {{ metric('x', 2) }} as country, region from sales", None, "country"),
        (
            "select {{ metric(dataset_id=2, metric_key='x') }} as country, region "
            "from sales",
            "country",
            "{{ metric('own') }}",
        ),
    ],
)
@pytest.mark.parametrize("probe", [{"search": "Fran"}, {"exact_value": "France"}])
def test_metric_macro_without_raw_filter_keeps_probes_and_proposals(
    sqlite_native_execution: dict[str, Any],
    mocker: MockerFixture,
    sql: str | None,
    own: str | None,
    other: str,
    probe: dict[str, str],
) -> None:
    """Metrics reached through the macro that never read filter stay probe-safe."""
    from superset.connectors.sqla.models import SqlMetric

    dataset = sqlite_native_execution["dataset"]
    _macro_datasets(mocker, dataset, x=other)
    if own is not None:
        dataset.metrics = [SqlMetric(metric_name="own", expression=own)]
    dataset.sql = sql
    dashboard = _dashboard(
        _filter("country"), _filter("region", cascadeParentIds=["country"])
    )
    summaries, metadata = choices.discover_filter_values(
        dashboard,
        _request(filter_value_requests=[{"filter_id": "country", **probe}]),
    )
    assert _available(summaries[0]).status == "complete"
    assert _available(summaries[0]).values == ["France"]
    assert metadata.query_count == 1

    # US lies past a two-row listing, so only its IN predicate can validate it.
    mocker.patch.dict(current_app.config, {"NATIVE_FILTER_DEFAULT_ROW_LIMIT": 2})
    request = _request(
        filter_value_requests=[{"filter_id": "region"}],
        proposed_filter_values=[{"filter_id": "country", "values": ["US"]}],
    )
    summaries, metadata = choices.discover_filter_values(dashboard, request)
    assert metadata.validated_proposed_filter_values == request.proposed_filter_values
    assert _available(summaries[0]).values == ["Americas"]


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
@pytest.mark.parametrize(
    ("sql", "raw_filter"),
    [
        (None, False),
        (
            "select * from sales where 1 = 1 {% if filter_values('region') %}"
            "and region in {{ filter_values('region')|where_in }}{% endif %}",
            False,
        ),
        (
            "select * from sales where 1 = 1 "
            "{% for f in get_filters('region') %}and region = '{{ f.val }}'"
            "{% endfor %}",
            False,
        ),
        (_RAW_FILTER_LENGTH_SQL, True),
    ],
)
@pytest.mark.parametrize(("proposed", "past_row_cap"), [("Z23", False), ("Z24", True)])
def test_only_raw_filter_proposals_are_bounded_by_the_listed_domain(
    sqlite_native_execution: dict[str, Any],
    mocker: MockerFixture,
    sql: str | None,
    raw_filter: bool,
    proposed: str,
    past_row_cap: bool,
) -> None:
    """Other proposals keep IN membership, so options past the row cap still pass."""
    with sqlite_native_execution["engine"].begin() as connection:
        connection.execute(
            text("insert into sales (region, country) values ('APAC', :country)"),
            [{"country": f"Z{index:02}"} for index in range(25)],
        )
    # The 28-row dropdown ends at Z23, past the 20 options a proposal returns.
    mocker.patch.dict(current_app.config, {"NATIVE_FILTER_DEFAULT_ROW_LIMIT": 28})
    sqlite_native_execution["dataset"].sql = sql
    request = _request(
        filter_value_requests=[{"filter_id": "region"}],
        proposed_filter_values=[{"filter_id": "country", "values": [proposed]}],
    )
    summaries, metadata = choices.discover_filter_values(
        _dashboard(_filter("country"), _filter("region", cascadeParentIds=["country"])),
        request,
    )
    validated = not (raw_filter and past_row_cap)
    assert metadata.validated_proposed_filter_values == (
        request.proposed_filter_values if validated else []
    )
    assert _available(summaries[0]).values == (["APAC"] if validated else [])


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
def test_listed_proposal_ignores_unrelated_unrepresentable_options(
    sqlite_native_execution: dict[str, Any],
) -> None:
    """An option omitted elsewhere in the listed domain cannot reject a proposal."""
    with sqlite_native_execution["engine"].begin() as connection:
        connection.execute(
            text("insert into sales (region, amount) values ('APAC', :amount)"),
            {"amount": 2**53 + 1},
        )
    sqlite_native_execution["dataset"].sql = _RAW_FILTER_LENGTH_SQL
    request = _request(
        filter_value_requests=[{"filter_id": "region"}],
        proposed_filter_values=[{"filter_id": "amount", "values": [2]}],
    )
    summaries, metadata = choices.discover_filter_values(
        _dashboard(_filter("amount"), _filter("region", cascadeParentIds=["amount"])),
        request,
    )
    assert metadata.validated_proposed_filter_values == request.proposed_filter_values
    assert _available(summaries[0]).values == ["EMEA"]


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
def test_listed_proposal_accepts_an_option_its_listing_offers(
    sqlite_native_execution: dict[str, Any],
) -> None:
    """A macro reading an ancestor's predicate never sees a listed proposal."""
    sqlite_native_execution["dataset"].sql = (
        _RAW_FILTER_LENGTH_SQL + " {% for f in get_filters('country') %}{% endfor %}"
    )
    ancestor = _filter(
        "g",
        targets=[{"datasetId": 5, "column": {"name": "country"}}],
        defaultDataMask={"filterState": {"value": ["France"]}, "extraFormData": {}},
    )
    dashboard = _dashboard(
        ancestor,
        _filter("country", cascadeParentIds=["g"]),
        _filter("region", cascadeParentIds=["country"]),
    )
    summaries, _ = choices.discover_filter_values(
        dashboard, _request(filter_value_requests=[{"filter_id": "country"}])
    )
    assert _available(summaries[0]).status == "complete"
    assert _available(summaries[0]).values == ["France"]

    request = _request(
        filter_value_requests=[{"filter_id": "region"}],
        proposed_filter_values=[{"filter_id": "country", "values": ["France"]}],
    )
    summaries, metadata = choices.discover_filter_values(dashboard, request)
    assert metadata.validated_proposed_filter_values == request.proposed_filter_values
    assert _available(summaries[0]).status == "complete"
    assert _available(summaries[0]).values == ["EMEA"]


_SWALLOWED_COUNTRY_SQL = (
    "select * from sales where 1 = 1 "
    "{% for f in get_filters('country', remove_filter=True) %}{% endfor %}"
)


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
def test_exact_probe_consumed_by_jinja_filter_macro_is_unsupported(
    sqlite_native_execution: dict[str, Any],
) -> None:
    """A swallowed equality probe would otherwise list every country as a match."""
    sqlite_native_execution["dataset"].sql = _SWALLOWED_COUNTRY_SQL
    summaries, _ = choices.discover_filter_values(
        _dashboard(_filter("country")),
        _request(
            filter_value_requests=[{"filter_id": "country", "exact_value": "Atlantis"}]
        ),
    )
    assert _available(summaries[0]).status == "unsupported"
    assert _available(summaries[0]).reason == "unsupported_target"
    assert _available(summaries[0]).values == []


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
def test_proposal_consumed_by_jinja_filter_macro_is_not_validated(
    sqlite_native_execution: dict[str, Any],
) -> None:
    """A swallowed proposal list cannot prove the proposed values exist."""
    sqlite_native_execution["dataset"].sql = _SWALLOWED_COUNTRY_SQL
    _, meta = choices.discover_filter_values(
        _dashboard(_filter("country"), _filter("region", cascadeParentIds=["country"])),
        _request(
            filter_value_requests=[{"filter_id": "region"}],
            proposed_filter_values=[{"filter_id": "country", "values": ["France"]}],
        ),
    )
    assert meta.validated_proposed_filter_values == []


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
@pytest.mark.parametrize(
    "sql",
    [
        _SWALLOWED_COUNTRY_SQL,
        "select * from sales where 1 = 1 {% if filter_values('country') %}{% endif %}",
    ],
)
@pytest.mark.parametrize(
    "probe",
    [
        {"search": "Fran"},
        {"exact_value": "Atlantis"},
        {"exact_value": ""},
        {"exact_value": None},
        {"proposal": ["France"]},
    ],
)
def test_query_filter_macros_still_receive_every_probe(
    sqlite_native_execution: dict[str, Any], sql: str, probe: dict[str, Any]
) -> None:
    """The query's own macros read probes from its filters, not the form data."""
    sqlite_native_execution["dataset"].sql = sql
    dashboard = _dashboard(
        _filter("country"), _filter("region", cascadeParentIds=["country"])
    )
    if "proposal" in probe:
        _, meta = choices.discover_filter_values(
            dashboard,
            _request(
                filter_value_requests=[{"filter_id": "region"}],
                proposed_filter_values=[
                    {"filter_id": "country", "values": probe["proposal"]}
                ],
            ),
        )
        assert meta.validated_proposed_filter_values == []
        return
    summaries, _ = choices.discover_filter_values(
        dashboard, _request(filter_value_requests=[{"filter_id": "country", **probe}])
    )
    assert _available(summaries[0]).status == "unsupported"
    assert _available(summaries[0]).reason == (
        "unsupported_search" if "search" in probe else "unsupported_target"
    )


# Each template renders in a processor of its own, outside the dropdown query's.
_SEPARATE_TEMPLATE_SOURCES = [
    "saved_predicate",
    "underlying_rls",
    "dataset_macro",
    "metric_dataset_macro",
]
_LISTS_ONLY_FRANCE = (
    "{% if filter_values('country') %}1 = 1{% else %}country = 'France'{% endif %}"
)
_ECHOES_COUNTRY = (
    "{% if filter_values('country') %}country IN "
    "{{ filter_values('country') | where_in }}{% else %}1 = 1{% endif %}"
)


def _render_separately(
    execution: dict[str, Any], mocker: MockerFixture, source: str, template: str
) -> dict[str, Any]:
    """Install a country dropdown predicate in a separately rendered template."""
    from types import SimpleNamespace

    from superset.connectors.sqla.models import SqlMetric

    dataset = execution["dataset"]
    conf = _filter("country", cascadeParentIds=["region"])
    if source == "saved_predicate":
        conf["adhoc_filters"] = [
            {"expressionType": "SQL", "clause": "WHERE", "sqlExpression": template}
        ]
    elif source == "underlying_rls":
        dataset.table_name = "sales_view"
        dataset.sql = "select * from sales"
        table = SqlaTable(id=6, table_name="sales", database=dataset.database)
        mocker.patch(
            "superset.utils.rls.find_datasets",
            side_effect=lambda ref, *args, **kwargs: (
                [table] if ref.table == "sales" else []
            ),
        )
        mocker.patch(
            "superset.security_manager.get_rls_filters",
            side_effect=lambda rls_table: (
                [SimpleNamespace(clause=template, group_key=None)]
                if rls_table is table
                else []
            ),
        )
    else:
        nested = SqlaTable(id=2, table_name="nested", database=dataset.database)
        nested.sql = f"select * from sales where {template}"  # noqa: S608
        nested.columns = [
            TableColumn(column_name=name, type=kind)
            for name, kind in [
                ("region", "VARCHAR"),
                ("country", "VARCHAR"),
                ("enabled", "BOOLEAN"),
            ]
        ]
        gate = SqlaTable(id=3, table_name="gate", database=dataset.database)
        gate.metrics = [
            SqlMetric(
                metric_name="gate",
                expression="country in (select country from {{ dataset(2) }})",
            )
        ]
        dataset.sql = (
            "select * from {{ dataset(2) }}"
            if source == "dataset_macro"
            else "select * from sales where {{ metric('gate', 3) }}"
        )
        by_id = {dataset.id: dataset, 2: nested, 3: gate}
        mocker.patch.object(
            choices.DatasetDAO,
            "find_by_id",
            side_effect=lambda dataset_id, **kwargs: by_id[dataset_id],
        )
    return conf


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
@pytest.mark.parametrize("source", _SEPARATE_TEMPLATE_SOURCES)
@pytest.mark.parametrize(
    ("template", "probe", "expected"),
    [
        (_ECHOES_COUNTRY, {}, ["France", "Germany", "Old", "US"]),
        (_ECHOES_COUNTRY, {"search": "Fran"}, ["France"]),
        (_ECHOES_COUNTRY, {"exact_value": "Germany"}, ["Germany"]),
        (_LISTS_ONLY_FRANCE, {}, ["France"]),
        (_LISTS_ONLY_FRANCE, {"search": "an"}, ["France"]),
        (_LISTS_ONLY_FRANCE, {"exact_value": "Germany"}, []),
        (_LISTS_ONLY_FRANCE, {"exact_value": "France"}, ["France"]),
    ],
)
def test_separately_rendered_templates_probe_the_listed_dropdown(
    sqlite_native_execution: dict[str, Any],
    mocker: MockerFixture,
    source: str,
    template: str,
    probe: dict[str, Any],
    expected: list[str],
) -> None:
    """Templates that report no macro use render as for the listing, not the probe."""
    conf = _render_separately(sqlite_native_execution, mocker, source, template)
    summaries, _ = choices.discover_filter_values(
        _dashboard(_filter(), conf),
        _request(filter_value_requests=[{"filter_id": "country", **probe}]),
    )
    assert _available(summaries[0]).status == "complete"
    assert _available(summaries[0]).values == expected


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
@pytest.mark.parametrize("source", _SEPARATE_TEMPLATE_SOURCES)
@pytest.mark.parametrize(
    ("values", "validated"), [(["France"], True), (["Germany"], False)]
)
def test_separately_rendered_templates_validate_proposals_against_the_listing(
    sqlite_native_execution: dict[str, Any],
    mocker: MockerFixture,
    source: str,
    values: list[str],
    validated: bool,
) -> None:
    """A proposal is a member only if the dropdown lists it without the proposal."""
    conf = _render_separately(
        sqlite_native_execution, mocker, source, _LISTS_ONLY_FRANCE
    )
    request = _request(
        filter_value_requests=[{"filter_id": "enabled"}],
        proposed_filter_values=[{"filter_id": "country", "values": values}],
    )
    _, meta = choices.discover_filter_values(
        _dashboard(_filter(), conf, _filter("enabled", cascadeParentIds=["country"])),
        request,
    )
    assert meta.validated_proposed_filter_values == (
        request.proposed_filter_values if validated else []
    )


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
@pytest.mark.parametrize("source", _SEPARATE_TEMPLATE_SOURCES)
@pytest.mark.parametrize(
    ("probe", "expected"),
    [
        ({}, ["France", "Germany", "Old"]),
        ({"search": "an"}, ["France", "Germany"]),
        ({"exact_value": "Old"}, ["Old"]),
    ],
)
def test_separately_rendered_templates_still_receive_parent_selections(
    sqlite_native_execution: dict[str, Any],
    mocker: MockerFixture,
    source: str,
    probe: dict[str, Any],
    expected: list[str],
) -> None:
    """Only discovery's own probe is withheld; parent selections render as usual."""
    conf = _render_separately(
        sqlite_native_execution,
        mocker,
        source,
        "{% if filter_values('region') %}region IN "
        "{{ filter_values('region') | where_in }}{% else %}1 = 0{% endif %}",
    )
    summaries, _ = choices.discover_filter_values(
        _dashboard(_filter(), conf),
        _request(filter_value_requests=[{"filter_id": "country", **probe}]),
        snapshot_state={"dataMask": {"region": _mask(["EMEA"])}},
    )
    assert _available(summaries[0]).status == "complete"
    assert _available(summaries[0]).values == expected


def test_parent_sentinel_selection_matches_dashboard_null_coercion(
    sqlite_native_execution: dict[str, Any],
) -> None:
    """A parent's <NULL> selection means SQL NULL, as on the dashboard."""
    with sqlite_native_execution["engine"].begin() as connection:
        connection.execute(
            text(
                "insert into sales values (NULL, 'Atlantis', 4, 1, '2020-01-01'), "
                "('<NULL>', 'Literalia', 5, 1, '2020-01-01')"
            )
        )
    summaries, _ = choices.discover_filter_values(
        _dashboard(_filter(), _filter("country", cascadeParentIds=["region"])),
        _request(filter_value_requests=[{"filter_id": "country"}]),
        snapshot_state={"dataMask": {"region": _mask(["<NULL>"])}},
    )
    assert _available(summaries[0]).status == "complete"
    assert _available(summaries[0]).values == ["Atlantis"]


@pytest.mark.parametrize(
    "parent",
    [
        _filter(defaultDataMask="not a mask"),
        _filter(
            "region",
            filterType="filter_timegrain",
            controlValues={"enableEmptyFilter": True},
            defaultDataMask={"filterState": {"value": None}, "extraFormData": {}},
        ),
    ],
)
def test_unresolvable_saved_parent_blocks_the_child(
    native_query: dict[str, Any], parent: dict[str, Any]
) -> None:
    """Invalid saved defaults and required empty grains are never read as unset."""
    summaries, _ = choices.discover_filter_values(
        _dashboard(parent, _filter("country", cascadeParentIds=["region"])),
        _request(filter_value_requests=[{"filter_id": "country"}]),
    )
    assert _available(summaries[0]).status == "unavailable"
    assert _available(summaries[0]).reason == "parent_unresolved"
    native_query["run"].assert_not_called()


def test_server_row_cap_below_the_planned_limit_is_a_budget_failure(
    native_query: dict[str, Any], mocker: MockerFixture
) -> None:
    """A row cap the query plan did not account for never yields a short list."""
    mocker.patch.object(
        choices, "apply_max_row_limit", side_effect=lambda limit, **kwargs: limit
    )
    mocker.patch.dict(current_app.config, {"SQL_MAX_ROW": 5})
    summaries, _ = choices.discover_filter_values(
        _dashboard(), _request(filter_value_requests=[{"filter_id": "region"}])
    )
    assert _available(summaries[0]).status == "unavailable"
    assert _available(summaries[0]).reason == "query_budget"
    native_query["run"].assert_not_called()


def test_discovery_restores_existing_request_form_data(
    native_query: dict[str, Any],
) -> None:
    """Per-dropdown Jinja form data never replaces the caller's form data."""
    g.form_data = {"slice_id": 99}
    try:
        choices.discover_filter_values(
            _dashboard(), _request(filter_value_requests=[{"filter_id": "region"}])
        )
        assert native_query["run"].call_count == 1
        assert g.form_data == {"slice_id": 99}
    finally:
        g.pop("form_data", None)


@pytest.mark.parametrize(
    ("proposal", "message"),
    [
        (
            {"filter_id": "country", "values": ["France"]},
            "configured ancestors of requested filters",
        ),
        (
            {"filter_id": "region", "values": ["EMEA", "APAC"]},
            "single-select proposal accepts at most one value",
        ),
        (
            {"filter_id": "region", "values": [1]},
            "Incompatible proposed value",
        ),
    ],
)
def test_invalid_proposals_reject_the_request(
    native_query: dict[str, Any], proposal: dict[str, Any], message: str
) -> None:
    """Non-ancestor, over-long single-select and mistyped proposals are invalid."""
    with pytest.raises(ValueError, match=message):
        choices.discover_filter_values(
            _dashboard(
                _filter(controlValues={"multiSelect": False}),
                _filter("country", cascadeParentIds=["region"]),
            ),
            _request(
                filter_value_requests=[{"filter_id": "country"}],
                proposed_filter_values=[proposal],
            ),
        )
    native_query["run"].assert_not_called()


def test_parent_column_missing_from_child_dataset_is_unresolved(
    sqlite_native_execution: dict[str, Any], mocker: MockerFixture
) -> None:
    """A parent predicate the child dataset rejects never yields unconstrained rows."""
    parent_dataset = sqlite_native_execution["dataset"]
    child_dataset = SqlaTable(
        id=7, table_name="sales", database=parent_dataset.database
    )
    child_dataset.columns = [TableColumn(column_name="country", type="VARCHAR")]
    datasets = {5: parent_dataset, 7: child_dataset}
    mocker.patch.object(
        choices.DatasetDAO,
        "find_by_id",
        side_effect=lambda dataset_id, **kwargs: datasets.get(dataset_id),
    )
    mocker.patch(
        "superset.daos.datasource.DatasourceDAO.get_datasource",
        side_effect=lambda datasource_type, database_id_or_uuid: datasets[
            int(database_id_or_uuid)
        ],
    )
    summaries, _ = choices.discover_filter_values(
        _dashboard(
            _filter(),
            _filter(
                "country",
                cascadeParentIds=["region"],
                targets=[{"datasetId": 7, "column": {"name": "country"}}],
            ),
        ),
        _request(filter_value_requests=[{"filter_id": "country"}]),
        snapshot_state={"dataMask": {"region": _mask(["EMEA"])}},
    )
    assert _available(summaries[0]).status == "unavailable"
    assert _available(summaries[0]).reason == "parent_unresolved"
    assert _available(summaries[0]).values == []
    assert sqlite_native_execution["database_reads"].call_count == 1


def test_numeric_calculated_column_counts_its_expression(
    sqlite_native_execution: dict[str, Any],
) -> None:
    """The non-null COUNT resolves a calculated column rather than its name."""
    sqlite_native_execution["dataset"].columns.append(
        TableColumn(
            column_name="double_amount", type="INTEGER", expression="amount * 2"
        )
    )
    summaries, _ = choices.discover_filter_values(
        _dashboard(_filter("double_amount")),
        _request(filter_value_requests=[{"filter_id": "double_amount"}]),
    )
    assert _available(summaries[0]).status == "complete"
    assert _available(summaries[0]).values == [None, 2, 4, 6]
    sql = sqlite_native_execution["database_reads"].call_args.args[1].lower()
    assert "count((amount * 2))" in sql
    assert "count(double_amount)" not in sql


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
def test_search_on_virtual_dataset_without_filter_macro_is_complete(
    sqlite_native_execution: dict[str, Any],
) -> None:
    """Virtual SQL that does not read the searched column keeps literal search."""
    sqlite_native_execution["dataset"].sql = (
        "select * from sales where 1 = 1 "
        "{% for f in get_filters('region') %}and 1 = 0 {% endfor %}"
    )
    summaries, _ = choices.discover_filter_values(
        _dashboard(_filter("country")),
        _request(filter_value_requests=[{"filter_id": "country", "search": "Fran"}]),
    )
    assert _available(summaries[0]).status == "complete"
    assert _available(summaries[0]).values == ["France"]


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
def test_virtual_dataset_time_filter_macro_sees_cascading_time_parent(
    sqlite_native_execution: dict[str, Any],
) -> None:
    """A parent time range reaches get_time_filter in the child's virtual SQL."""
    sqlite_native_execution["dataset"].sql = (
        "select * from sales where visited >= "
        '\'{{ get_time_filter(default="1900-01-01 : 2100-01-01", '
        'strftime="%Y-%m-%d").from_expr }}\''
    )
    parent = _filter(
        "parent",
        filterType="filter_time",
        targets=[{"datasetId": 5}],
        defaultDataMask={
            "filterState": {"value": "2020-01-01 : 2021-01-01"},
            "extraFormData": {},
        },
    )
    summaries, _ = choices.discover_filter_values(
        _dashboard(parent, _filter("country", cascadeParentIds=["parent"])),
        _request(filter_value_requests=[{"filter_id": "country"}]),
    )
    assert _available(summaries[0]).status == "complete"
    assert _available(summaries[0]).values == ["France", "Germany", "US"]


@pytest.mark.parametrize(
    ("parent_type", "extra"),
    [
        ("filter_time", {"time_range": "Last year"}),
        (
            "filter_range",
            {"filters": [{"col": "amount", "op": ">=", "val": 2}]},
        ),
        ("filter_timegrain", {"time_grain_sqla": "P1D"}),
        (
            "filter_select",
            {"filters": [{"col": "region", "op": "IN", "val": ["EMEA"]}]},
        ),
    ],
)
def test_parent_predicates_without_value_are_unresolved(
    native_query: dict[str, Any], parent_type: str, extra: dict[str, Any]
) -> None:
    """Predicates lacking a typed value are not read as an unfiltered parent."""
    parent = _filter("parent", filterType=parent_type)
    if parent_type == "filter_select":
        parent["targets"] = [{"datasetId": 5, "column": {"name": "region"}}]
    summaries, _ = choices.discover_filter_values(
        _dashboard(parent, _filter("country", cascadeParentIds=["parent"])),
        _request(filter_value_requests=[{"filter_id": "country"}]),
        snapshot_state={
            "dataMask": {"parent": {"filterState": {}, "extraFormData": extra}}
        },
    )
    assert _available(summaries[0]).status == "unavailable"
    assert _available(summaries[0]).reason == "parent_unresolved"
    native_query["run"].assert_not_called()


@pytest.mark.parametrize(
    "url_params",
    ["market=EMEA", [["market"]], [["market", 1]], [{"market": "EMEA"}]],
)
def test_malformed_url_params_invalidate_the_snapshot(
    native_query: dict[str, Any], url_params: Any
) -> None:
    """Caller-supplied URL parameters must be key-value string pairs."""
    summaries, _ = choices.discover_filter_values(
        _dashboard(_filter("country")),
        _request(filter_value_requests=[{"filter_id": "country"}]),
        snapshot_state={"dataMask": {}, "urlParams": url_params},
    )
    assert _available(summaries[0]).reason == "state_invalid"
    native_query["run"].assert_not_called()


@pytest.mark.parametrize("sentinel", [float("inf"), 2**53, "bad\ud800"])
def test_unrepresentable_row_limit_sentinel_only_marks_row_truncation(
    native_query: dict[str, Any], sentinel: Any
) -> None:
    """The extra row is never normalized or exposed as an option."""
    native_query["rows"][:] = [{"region": "Bikes"}, {"region": sentinel}]
    summaries, _ = choices.discover_filter_values(
        _dashboard(),
        _request(filter_value_requests=[{"filter_id": "region", "limit": 1}]),
    )
    available = _available(summaries[0])
    assert available.values == ["Bikes"]
    assert available.status == "truncated"
    assert available.reason == "row_limit"


@pytest.mark.parametrize(
    "snapshot",
    [
        {},
        {"urlParams": []},
        {"dataMask": None},
        {"dataMask": None, "urlParams": [["standalone", "1"]]},
        {"activeTabs": [None, "TAB-1"], "anchor": None, "chartStates": None},
        {"urlParams": [None, [None, None]], "chartStates": {"1": {}}},
    ],
)
def test_missing_datamask_hydrates_saved_defaults(
    native_query: dict[str, Any], snapshot: dict[str, Any]
) -> None:
    """Permalink state may omit dataMask while still being a valid snapshot."""
    native_query["rows"][:] = [{"country": "France"}]
    summaries, _ = choices.discover_filter_values(
        _dashboard(
            _filter(defaultDataMask=_mask(["EMEA"])),
            _filter("country", cascadeParentIds=["region"]),
        ),
        _request(filter_value_requests=[{"filter_id": "country"}]),
        snapshot_state=snapshot,
    )
    assert _available(summaries[0]).values == ["France"]
    assert native_query["contexts"][0].queries[0].filter[0]["val"] == ["EMEA"]


@pytest.mark.parametrize("values", [[1], [0], [True], [False]])
def test_boolean_browser_snapshot_values_are_normalized(
    native_query: dict[str, Any], values: list[Any]
) -> None:
    """SQLite browser 0/1 selections become strict booleans only for BOOLEAN targets."""
    native_query["rows"][:] = [{"country": "France"}]
    summaries, _ = choices.discover_filter_values(
        _dashboard(
            _filter("enabled"), _filter("country", cascadeParentIds=["enabled"])
        ),
        _request(filter_value_requests=[{"filter_id": "country"}]),
        snapshot_state={"dataMask": {"enabled": _mask(values)}},
    )
    assert _available(summaries[0]).values == ["France"]
    actual = native_query["contexts"][0].queries[0].filter[0]["val"][0]
    assert type(actual) is bool
    assert actual is bool(values[0])


def test_type_changed_selection_only_blocks_descendants(
    native_query: dict[str, Any],
) -> None:
    """A historical select value cannot become a range predicate or hide siblings."""
    native_query["rows"][:] = [{"region": "EMEA"}]
    summaries, metadata = choices.discover_filter_values(
        _dashboard(
            _filter("amount", filterType="filter_range"),
            _filter("country", cascadeParentIds=["amount"]),
            _filter(),
        ),
        _request(
            filter_value_requests=[{"filter_id": "country"}, {"filter_id": "region"}]
        ),
        snapshot_state={"dataMask": {"amount": _mask(["old selection"])}},
    )
    assert _available(summaries[0]).reason == "state_invalid"
    assert _available(summaries[1]).values == ["EMEA"]
    assert metadata.query_count == 1


def test_extreme_decimal_snapshot_does_not_abort_metadata_or_siblings(
    native_query: dict[str, Any],
) -> None:
    """Decimal arithmetic failures stay local to the affected cascade dependency."""
    native_query["rows"][:] = [{"region": "EMEA"}]
    summaries, metadata = choices.discover_filter_values(
        _dashboard(
            _filter("amount"),
            _filter("country", cascadeParentIds=["amount"]),
            _filter(),
        ),
        _request(
            filter_value_requests=[{"filter_id": "country"}, {"filter_id": "region"}]
        ),
        snapshot_state={"dataMask": {"amount": _mask(["1e999999999999999999"])}},
    )
    assert _available(summaries[0]).reason == "invalid_scalar"
    assert _available(summaries[1]).values == ["EMEA"]
    assert metadata.query_count == 1


@pytest.mark.parametrize(
    "filter_id,probe",
    [
        ("region", {"exact_value": 1}),
        ("region", {"exact_value": "one"}),
        ("amount", {"search": "one"}),
        ("visited", {"search": "one"}),
    ],
)
def test_denied_target_does_not_reveal_type_dependent_outcomes(
    native_query: dict[str, Any], filter_id: str, probe: dict[str, Any]
) -> None:
    """Native grants run before typed probes, search support or target-family errors."""
    native_query["dataset"].columns.append(
        TableColumn(column_name="visited", type="TIMESTAMP", is_dttm=True)
    )
    native_query["authorize"].side_effect = SupersetSecurityException(
        SupersetError(
            message="private",
            error_type=SupersetErrorType.DATASOURCE_SECURITY_ACCESS_ERROR,
            level=ErrorLevel.ERROR,
        )
    )
    summaries, metadata = choices.discover_filter_values(
        _dashboard(_filter(filter_id)),
        _request(filter_value_requests=[{"filter_id": filter_id, **probe}]),
    )
    assert _available(summaries[0]).reason == "permission_denied"
    assert metadata.query_count == 0
    native_query["run"].assert_not_called()


def test_duplicate_predicates_only_reattach_the_server_literal(
    native_query: dict[str, Any],
) -> None:
    """Equal saved and appended predicates remain distinct after temporal rewrites."""
    native_query["dataset"].columns.append(
        TableColumn(column_name="visited", type="TIMESTAMP", is_dttm=True)
    )
    temporal = _time_prefilter()
    temporal["adhoc_filters"].append(
        {
            "expressionType": "SIMPLE",
            "clause": "WHERE",
            "subject": "region",
            "operator": "==",
            "comparator": "Bikes",
        }
    )
    choices.discover_filter_values(
        _dashboard(_filter(**temporal)),
        _request(
            filter_value_requests=[{"filter_id": "region", "exact_value": "Bikes"}]
        ),
    )
    predicates = native_query["contexts"][0].queries[0].filter
    assert len(predicates) == 2
    assert [predicate.get("is_literal", False) for predicate in predicates] == [
        False,
        True,
    ]


def test_missing_literal_after_factory_rewrite_fails_without_execution(
    native_query: dict[str, Any], mocker: MockerFixture
) -> None:
    """A factory rewrite cannot silently remove an exact predicate and broaden scope."""
    from superset.common.query_context_factory import QueryContextFactory

    create = QueryContextFactory.create

    def remove_filters(factory: Any, *args: Any, **kwargs: Any) -> Any:
        """Simulate a factory normalization that removes the requested literal."""
        context = create(factory, *args, **kwargs)
        for query in context.queries:
            query.filter = []
        return context

    mocker.patch.object(
        QueryContextFactory, "create", autospec=True, side_effect=remove_filters
    )
    summaries, metadata = choices.discover_filter_values(
        _dashboard(),
        _request(
            filter_value_requests=[{"filter_id": "region", "exact_value": "Bikes"}]
        ),
    )
    assert _available(summaries[0]).reason == "query_not_executed"
    assert metadata.query_count == 0
    native_query["run"].assert_not_called()


@pytest.mark.parametrize("proposal", [False, True])
def test_preparation_errors_are_distinguished_from_execution_failures(
    native_query: dict[str, Any], mocker: MockerFixture, proposal: bool
) -> None:
    """Unexpected preparation errors do not claim an attempted warehouse query."""
    mocker.patch.object(
        choices, "_native_query", side_effect=TypeError("invalid configuration")
    )
    kwargs = (
        {"proposed_filter_values": [{"filter_id": "region", "values": ["EMEA"]}]}
        if proposal
        else {}
    )
    summaries, metadata = choices.discover_filter_values(
        _dashboard(_filter(), _filter("country", cascadeParentIds=["region"])),
        _request(filter_value_requests=[{"filter_id": "country"}], **kwargs),
    )
    assert _available(summaries[0]).reason == "query_not_executed"
    assert metadata.query_count == 0


@pytest.mark.parametrize("redirect", [False, True])
@pytest.mark.parametrize("proposal", [False, True])
def test_oauth_errors_reach_the_tool_authentication_handler(
    native_query: dict[str, Any], redirect: bool, proposal: bool
) -> None:
    """Authentication failures retain the tool's OAuth handling."""
    from superset.exceptions import OAuth2Error, OAuth2RedirectError

    error = (
        OAuth2RedirectError(
            "https://example.test/auth", "tab", "https://example.test/return"
        )
        if redirect
        else OAuth2Error("expired")
    )
    native_query["run"].side_effect = error
    kwargs = (
        {"proposed_filter_values": [{"filter_id": "region", "values": ["EMEA"]}]}
        if proposal
        else {}
    )
    with pytest.raises(type(error)):
        choices.discover_filter_values(
            _dashboard(_filter(), _filter("country", cascadeParentIds=["region"])),
            _request(filter_value_requests=[{"filter_id": "country"}], **kwargs),
        )


@pytest.mark.parametrize(
    "snapshot",
    [
        {"applied_filters": [{"col": "region", "op": "IN", "val": ["EMEA"]}]},
        {"native_filter_values": [{"id": "region", "value": ["EMEA"]}]},
        {"native_filter_values": [], "native_filter_values_incomplete": False},
        {"native_filter_values_incomplete": True},
    ],
)
def test_summary_only_state_cannot_fall_back_to_saved_defaults(
    native_query: dict[str, Any], snapshot: dict[str, Any]
) -> None:
    """Redacted and aggregate metadata are not complete native selection snapshots."""
    summaries, metadata = choices.discover_filter_values(
        _dashboard(
            _filter(defaultDataMask=_mask(["EMEA"])),
            _filter("country", cascadeParentIds=["region"]),
        ),
        _request(filter_value_requests=[{"filter_id": "country"}]),
        snapshot_state=snapshot,
    )
    assert _available(summaries[0]).reason == "state_invalid"
    assert metadata.query_count == 0
    native_query["run"].assert_not_called()


@pytest.mark.parametrize(
    "snapshot",
    [
        {"region": _mask(["Americas"])},
        {"data_mask": {"region": _mask(["Americas"])}},
        {"filters": {"region": ["Americas"]}},
        {"unrelated": "state"},
        {"dataMask": None, "filters": []},
        {"urlParams": [["native_filters", "(region:Americas)"]]},
        {"urlParams": [["native_filters_key", "permalink-key"]]},
        {"dataMask": None, "urlParams": [["native_filters", ""]]},
        {"urlParams": {"native_filters": "(region:Americas)"}},
        {"urlParams": [["native_filters"]]},
        {"urlParams": ["native_filters"]},
        {"activeTabs": "TAB-1"},
        {"activeTabs": [1]},
        {"anchor": {"dataMask": {}}},
        {"chartStates": []},
    ],
)
def test_absent_datamask_rejects_unknown_or_encoded_selection_shapes(
    native_query: dict[str, Any], snapshot: dict[str, Any]
) -> None:
    """Unknown wrappers and URL selections never silently use default parents."""
    summaries, metadata = choices.discover_filter_values(
        _dashboard(
            _filter(defaultDataMask=_mask(["EMEA"])),
            _filter("country", cascadeParentIds=["region"]),
        ),
        _request(filter_value_requests=[{"filter_id": "country"}]),
        snapshot_state=snapshot,
    )
    assert _available(summaries[0]).reason == "state_invalid"
    assert metadata.query_count == 0
    native_query["authorize"].assert_not_called()
    native_query["run"].assert_not_called()


def test_explicit_datamask_is_authoritative_over_other_snapshot_fields(
    native_query: dict[str, Any],
) -> None:
    """A usable native mask wins over incidental or legacy permalink metadata."""
    native_query["rows"][:] = [{"country": "France"}]
    summaries, _ = choices.discover_filter_values(
        _dashboard(
            _filter(defaultDataMask=_mask(["Americas"])),
            _filter("country", cascadeParentIds=["region"]),
        ),
        _request(filter_value_requests=[{"filter_id": "country"}]),
        snapshot_state={
            "dataMask": {"region": _mask(["EMEA"])},
            "urlParams": [["native_filters", "(region:Americas)"]],
            "filters": "legacy state",
        },
    )
    assert _available(summaries[0]).values == ["France"]
    assert native_query["contexts"][0].queries[0].filter[0]["val"] == ["EMEA"]


@pytest.mark.parametrize("limit", [2, 3, 4])
def test_result_set_int64_overflow_preserves_safe_numeric_options(
    native_query: dict[str, Any], mocker: MockerFixture, limit: int
) -> None:
    """Real Arrow fallback strings are repaired without exposing an unsafe integer."""
    from superset.common.query_context import QueryContext
    from superset.db_engine_specs.sqlite import SqliteEngineSpec
    from superset.result_set import SupersetResultSet

    frame = SupersetResultSet(
        [(1, 1), (2, 1), (2**63, 1)],
        [
            ("amount", "INTEGER", None, None, None, None, True),
            ("__mcp_native_nonnull_count", "INTEGER", None, None, None, None, False),
        ],
        SqliteEngineSpec,
    ).to_pandas_df()
    assert frame["amount"].tolist() == ["1", "2", str(2**63)]
    mocker.stop(native_query["run"])

    def acquire(context: QueryContext, query: Any) -> dict[str, Any]:
        """Exercise native dataframe normalization after the real ResultSet fallback."""
        return {
            "df": native_query["dataset"].normalize_df(frame.copy(), query),
            "status": "success",
        }

    mocker.patch.object(
        QueryContext, "get_df_payload", autospec=True, side_effect=acquire
    )
    summaries, _ = choices.discover_filter_values(
        _dashboard(_filter("amount")),
        _request(filter_value_requests=[{"filter_id": "amount", "limit": limit}]),
    )
    available = _available(summaries[0])
    assert available.values == [1, 2]
    assert all(type(value) is int for value in available.values)
    assert available.status == "truncated"
    assert available.reason == ("row_limit" if limit == 2 else "invalid_scalar")


@pytest.mark.parametrize("value", ["01", "-0", "+1", "1.0", " 1", "1 ", "1e0"])
def test_numeric_driver_recovery_does_not_coerce_noncanonical_strings(
    native_query: dict[str, Any], value: str
) -> None:
    """Only the ResultSet integer representation can be recovered into a number."""
    native_query["rows"][:] = [{"amount": value}, {"amount": "2"}]
    summaries, _ = choices.discover_filter_values(
        _dashboard(_filter("amount")), _request()
    )
    assert _available(summaries[0]).values == [2]
    assert _available(summaries[0]).reason == "invalid_scalar"


@pytest.mark.parametrize("row_cap", [False, True])
def test_row_limit_takes_precedence_over_omitted_unsafe_options(
    native_query: dict[str, Any], mocker: MockerFixture, row_cap: bool
) -> None:
    """An option sample cannot imply that invalid scalars are its sole omission."""
    native_query["rows"][:] = [
        {"amount": 1},
        {"amount": 2**53},
        {"amount": 2},
        {"amount": 3},
    ]
    if row_cap:
        mocker.patch.dict(current_app.config, {"SQL_MAX_ROW": 3})
        native_query["rows"].pop()
    summaries, _ = choices.discover_filter_values(
        _dashboard(_filter("amount")),
        _request(filter_value_requests=[{"filter_id": "amount", "limit": 3}]),
    )
    assert _available(summaries[0]).values == [1, 2]
    assert _available(summaries[0]).status == "truncated"
    assert _available(summaries[0]).reason == "row_limit"


@pytest.mark.parametrize("supplied", [False, True])
def test_extreme_range_integer_is_an_invalid_scalar(
    native_query: dict[str, Any], supplied: bool
) -> None:
    """Range math overflow is local scalar failure, not a failed query preparation."""
    values = [0, 10**400]
    summaries, metadata = choices.discover_filter_values(
        _dashboard(
            _filter("amount", filterType="filter_range", defaultDataMask=_mask(values)),
            _filter("country", cascadeParentIds=["amount"]),
        ),
        _request(filter_value_requests=[{"filter_id": "country"}]),
        snapshot_state={"dataMask": {"amount": _mask(values)}} if supplied else None,
    )
    assert _available(summaries[0]).reason == "invalid_scalar"
    assert metadata.query_count == 0
    native_query["run"].assert_not_called()


@pytest.mark.parametrize(
    "filter_type,value",
    [
        ("filter_range", [1]),
        ("filter_range", [2, 1]),
        ("filter_time", ["Last year"]),
        ("filter_timegrain", "P1D"),
    ],
)
@pytest.mark.parametrize("source", ["default", "missing_entry", "supplied", "restored"])
def test_bad_parent_state_reason_identifies_the_effective_selection_source(
    native_query: dict[str, Any], filter_type: str, value: Any, source: str
) -> None:
    """An inherited or restored broken default is not blamed on caller state."""
    parent = _filter("amount", filterType=filter_type, defaultDataMask=_mask(value))
    snapshot: dict[str, Any] | None = None
    if source == "missing_entry":
        snapshot = {"dataMask": {}}
    elif source == "supplied":
        snapshot = {"dataMask": {"amount": _mask(value)}}
    elif source == "restored":
        parent["controlValues"]["enableEmptyFilter"] = True
        snapshot = {"dataMask": {"amount": _mask(None)}}
    summaries, metadata = choices.discover_filter_values(
        _dashboard(parent, _filter("country", cascadeParentIds=["amount"])),
        _request(filter_value_requests=[{"filter_id": "country"}]),
        snapshot_state=snapshot,
    )
    assert _available(summaries[0]).reason == (
        "state_invalid" if source == "supplied" else "parent_unresolved"
    )
    assert metadata.query_count == 0


def test_prepared_configuration_reuses_target_authorization_with_final_query_gates(
    native_query: dict[str, Any], mocker: MockerFixture
) -> None:
    """Preflight grants are memoized; both executed query contexts are revalidated."""
    dashboard = _dashboard(_filter(), _filter("country", cascadeParentIds=["region"]))
    request = _request(
        filter_value_requests=[{"filter_id": "country", "exact_value": "France"}],
        proposed_filter_values=[{"filter_id": "region", "values": ["EMEA"]}],
    )
    native_query["run"].side_effect = [
        {"queries": [{"data": [{"region": "EMEA"}]}]},
        {"queries": [{"data": [{"country": "France"}]}]},
    ]
    configuration_reads = mocker.spy(choices, "_configured_filters")
    context = choices.validate_discovery_configuration(dashboard, request)
    summaries, metadata = choices.discover_filter_values(
        dashboard, request, discovery_context=context
    )
    assert _available(summaries[0]).values == ["France"]
    assert metadata.query_count == 2
    configuration_reads.assert_called_once_with(dashboard)
    authorized = [
        call.kwargs["query_context"]
        for call in native_query["authorize"].call_args_list
    ]
    assert [query.form_data["native_filter_id"] for query in authorized] == [
        "country",
        "region",
        "region",
        "country",
    ]
    assert [
        query.queries[0].extras.get("preserve_literal_values", False)
        for query in authorized
    ] == [False, False, True, True]


def test_query_budget_stops_authorization_before_the_next_filter(
    native_query: dict[str, Any], mocker: MockerFixture
) -> None:
    """Exhausting attempts prevents expensive preparation of subsequent dropdowns."""
    mocker.patch.object(choices, "_MAX_QUERIES", 1)
    summaries, metadata = choices.discover_filter_values(
        _dashboard(_filter(), _filter("country")), _request()
    )
    assert _available(summaries[1]).reason == "query_budget"
    assert metadata.query_count == 1
    assert [
        call.kwargs["query_context"].form_data["native_filter_id"]
        for call in native_query["authorize"].call_args_list
    ] == ["region", "region"]


def test_elapsed_preflight_stops_later_authorization_and_acquisition(
    native_query: dict[str, Any], mocker: MockerFixture
) -> None:
    """Exact/proposal preflights share the scheduling deadline with actual queries."""
    clock = mocker.patch.object(choices.time, "monotonic", return_value=1)

    def authorize(*, query_context: Any) -> None:
        """Simulate a slow authorization using the call's monotonic deadline."""
        clock.return_value = 12

    native_query["authorize"].side_effect = authorize
    summaries, metadata = choices.discover_filter_values(
        _dashboard(_filter(), _filter("country", cascadeParentIds=["region"])),
        _request(
            filter_value_requests=[{"filter_id": "country", "exact_value": "France"}],
            proposed_filter_values=[{"filter_id": "region", "values": ["EMEA"]}],
        ),
        started_at=1,
    )
    assert _available(summaries[0]).reason == "scheduling_budget"
    assert metadata.query_count == 0
    assert native_query["authorize"].call_count == 1
    native_query["run"].assert_not_called()


def test_own_and_unrelated_snapshots_do_not_trigger_parent_authorization(
    native_query: dict[str, Any],
) -> None:
    """Hydration checks shapes globally and reads types only for needed parents."""
    summaries, _ = choices.discover_filter_values(
        _dashboard(_filter(), _filter("amount"), _filter("enabled")),
        _request(filter_value_requests=[{"filter_id": "region"}]),
        snapshot_state={
            "dataMask": {
                "region": _mask(["self"]),
                "amount": _mask(["2"]),
                "enabled": _mask([1]),
            }
        },
    )
    assert _available(summaries[0]).values == ["Bikes"]
    assert [
        call.kwargs["query_context"].form_data["native_filter_id"]
        for call in native_query["authorize"].call_args_list
    ] == ["region", "region"]


@pytest.mark.parametrize("column_type", ["INTEGER", "VARCHAR"])
def test_denied_parent_snapshot_does_not_reveal_the_parent_column_family(
    native_query: dict[str, Any], column_type: str
) -> None:
    """Parent state is typed only after its own native target grant succeeds."""
    native_query["dataset"].columns[2].type = column_type

    def authorize(*, query_context: Any) -> None:
        """Allow the child's native target, but refuse access to its parent."""
        if query_context.form_data["native_filter_id"] == "amount":
            raise SupersetSecurityException(
                SupersetError(
                    message="private parent",
                    error_type=SupersetErrorType.DATASOURCE_SECURITY_ACCESS_ERROR,
                    level=ErrorLevel.ERROR,
                )
            )

    native_query["authorize"].side_effect = authorize
    summaries, metadata = choices.discover_filter_values(
        _dashboard(_filter("amount"), _filter("country", cascadeParentIds=["amount"])),
        _request(filter_value_requests=[{"filter_id": "country"}]),
        snapshot_state={"dataMask": {"amount": _mask(["x"])}},
    )
    assert _available(summaries[0]).reason == "permission_denied"
    assert metadata.query_count == 0
    native_query["run"].assert_not_called()


@pytest.fixture(params=["role", "guest"])
def restricted_parent_query(
    native_query: dict[str, Any], mocker: MockerFixture, request: pytest.FixtureRequest
) -> dict[str, Any]:
    """Authorize the child dataset through real role or guest security checks."""
    from flask import g
    from flask_appbuilder.security.sqla.models import Role, User

    from superset.extensions import appbuilder
    from superset.security.guest_token import GuestTokenResourceType, GuestUser
    from superset.security.manager import SupersetSecurityManager

    datasets = {5: native_query["dataset"]}
    datasets[5].perm = "child-dataset"
    for dataset_id in (6, 7):
        datasets[dataset_id] = SqlaTable(
            id=dataset_id,
            table_name=f"parent_{dataset_id}",
            database=datasets[5].database,
            perm=f"parent-dataset-{dataset_id}",
        )
        datasets[dataset_id].columns = [
            TableColumn(column_name="region", type="VARCHAR")
        ]
    mocker.patch.object(
        choices.DatasetDAO,
        "find_by_id",
        side_effect=lambda dataset_id, **kwargs: datasets[dataset_id],
    )
    mocker.patch(
        "superset.daos.datasource.DatasourceDAO.get_datasource",
        side_effect=lambda datasource_type, database_id_or_uuid: datasets[
            int(database_id_or_uuid)
        ],
    )
    guest = request.param == "guest"
    principal: Any = (
        GuestUser(
            {
                "user": {"username": "child-viewer"},
                "resources": [{"type": GuestTokenResourceType.DASHBOARD, "id": "1"}],
                "rls_rules": [],
                "datasets": [5],
                "iat": 0,
                "exp": 9999999999,
            },
            [],
        )
        if guest
        else User(
            id=42, username="child-viewer", active=True, roles=[Role(name="Gamma")]
        )
    )
    mocker.patch.object(g, "user", principal, create=True)
    mocker.patch(
        "superset.is_feature_enabled",
        side_effect=lambda flag: flag == "EMBEDDED_SUPERSET",
    )
    security = SupersetSecurityManager(appbuilder)
    mocker.patch.object(
        security,
        "can_access",
        side_effect=lambda permission, resource: (
            permission == "datasource_access" and (guest or resource == "child-dataset")
        ),
    )
    for method in ("can_access_schema", "_semantic_layer_grant_allows", "is_editor"):
        mocker.patch.object(security, method, return_value=False)
    lookup = mocker.patch("superset.db.session.query")
    lookup.return_value.filter.return_value.one_or_none.return_value = (
        _restricted_parent_dashboard(transitive=True)
    )
    native_query["authorize"].side_effect = security.raise_for_access
    native_query["rows"][:] = [{"country": "France"}]
    # Prove the fixture actually refuses either parent independently of discovery.
    for dataset_id in (6, 7):
        with pytest.raises(SupersetSecurityException):
            security.raise_for_access(datasource=datasets[dataset_id])
    return native_query


def _restricted_parent_dashboard(
    *, transitive: bool, required: bool = False
) -> Dashboard:
    """Build a cascade whose ancestor datasets are absent from the child's grants."""
    parent = _filter(
        "region",
        targets=[{"datasetId": 6, "column": {"name": "region"}}],
        controlValues={"enableEmptyFilter": required},
    )
    middle = _filter(
        "middle",
        targets=[{"datasetId": 7, "column": {"name": "region"}}],
        cascadeParentIds=["region"],
    )
    return _dashboard(
        parent,
        *([middle] if transitive else []),
        _filter("country", cascadeParentIds=["middle" if transitive else "region"]),
    )


@pytest.mark.parametrize("transitive", [False, True])
@pytest.mark.parametrize("values", [None, []])
@pytest.mark.parametrize("required", [False, True])
def test_empty_parent_dataset_grants_do_not_block_authorized_descendants(
    restricted_parent_query: dict[str, Any],
    transitive: bool,
    values: list[Any] | None,
    required: bool,
) -> None:
    """Empty parents need no type lookup; required clears still mean match nothing."""
    mask = _mask(values)
    if required:
        mask["extraFormData"] = {
            "adhoc_filters": [
                {
                    "expressionType": "SQL",
                    "clause": "WHERE",
                    "sqlExpression": EMPTY_FILTER_SQL_EXPRESSION,
                }
            ]
        }
        restricted_parent_query["rows"][:] = []
    summaries, metadata = choices.discover_filter_values(
        _restricted_parent_dashboard(transitive=transitive, required=required),
        _request(filter_value_requests=[{"filter_id": "country"}]),
        snapshot_state={"dataMask": {"region": mask}},
    )
    available = _available(summaries[0])
    assert available.status == "complete", available
    assert available.values == ([] if required else ["France"])
    assert metadata.query_count == 1
    authorized = [
        call.kwargs["query_context"]
        for call in restricted_parent_query["authorize"].call_args_list
    ]
    assert [context.datasource.id for context in authorized] == [5, 5]
    assert authorized[-1] is restricted_parent_query["contexts"][0]
    query = authorized[-1].queries[0]
    assert query.filter == []
    assert (
        EMPTY_FILTER_SQL_EXPRESSION in (query.extras.get("where") or "")
    ) is required


@pytest.mark.parametrize("transitive", [False, True])
def test_selected_denied_parent_still_blocks_descendant_without_execution(
    restricted_parent_query: dict[str, Any],
    transitive: bool,
) -> None:
    """A selected ancestor still requires authorization before interpreting its type."""
    summaries, metadata = choices.discover_filter_values(
        _restricted_parent_dashboard(transitive=transitive),
        _request(filter_value_requests=[{"filter_id": "country"}]),
        snapshot_state={"dataMask": {"region": _mask(["EMEA"])}},
    )
    assert _available(summaries[0]).reason == "permission_denied"
    assert metadata.query_count == 0
    restricted_parent_query["run"].assert_not_called()


@pytest.mark.parametrize("operation", ["list", "proposal_clear"])
def test_empty_parent_authorization_is_required_when_requested_or_proposed(
    restricted_parent_query: dict[str, Any],
    operation: str,
) -> None:
    """Reading a parent or proposing its clear keeps the parent's access gate."""
    options: dict[str, Any] = {"filter_value_requests": [{"filter_id": "region"}]}
    if operation == "proposal_clear":
        options = {
            "filter_value_requests": [{"filter_id": "country"}],
            "proposed_filter_values": [{"filter_id": "region", "values": []}],
        }
    summaries, metadata = choices.discover_filter_values(
        _restricted_parent_dashboard(transitive=False),
        _request(**options),
        snapshot_state={"dataMask": {"region": _mask([])}},
    )
    assert _available(summaries[0]).reason == "permission_denied"
    assert metadata.validated_proposed_filter_values == []
    assert metadata.query_count == 0
    restricted_parent_query["run"].assert_not_called()


@pytest.mark.parametrize("state", ["first_item", "restored_default", "sql_only"])
def test_unresolved_empty_parent_evidence_cannot_broaden_descendant_choices(
    restricted_parent_query: dict[str, Any],
    state: str,
) -> None:
    """Empty-mask type handling retains required restoration and state safeguards."""
    dashboard = _restricted_parent_dashboard(transitive=False)
    configs = choices.current_native_filter_config(dashboard)
    snapshot = {"dataMask": {"region": _mask(None)}}
    if state == "first_item":
        configs[0]["controlValues"] = {"defaultToFirstItem": True}
        configs[0]["defaultDataMask"] = {"filterState": {}, "extraFormData": {}}
        snapshot = {"dataMask": {}}
    elif state == "restored_default":
        configs[0]["controlValues"] = {"enableEmptyFilter": True}
        configs[0]["defaultDataMask"] = _mask(["EMEA"])
    else:
        snapshot["dataMask"]["region"]["extraFormData"] = {
            "adhoc_filters": [
                {
                    "expressionType": "SQL",
                    "clause": "WHERE",
                    "sqlExpression": "1 = 1",
                }
            ],
        }
    dashboard.json_metadata = json.dumps({"native_filter_configuration": configs})
    summaries, metadata = choices.discover_filter_values(
        dashboard,
        _request(filter_value_requests=[{"filter_id": "country"}]),
        snapshot_state=snapshot,
    )
    assert _available(summaries[0]).reason == (
        "parent_unresolved" if state == "first_item" else "permission_denied"
    )
    assert metadata.query_count == 0
    restricted_parent_query["run"].assert_not_called()


@pytest.mark.parametrize("state", [{}, {"autoSelectPending": True}])
def test_auto_select_parent_without_resolved_state_is_unavailable(
    native_query: dict[str, Any], state: dict[str, Any]
) -> None:
    """Discovery must not query a child before an automatic parent settles."""
    summaries, meta = choices.discover_filter_values(
        _dashboard(
            _filter(
                controlValues={"autoSelectSingleValue": True},
                defaultDataMask={"filterState": state},
            ),
            _filter("country", cascadeParentIds=["region"]),
        ),
        _request(filter_value_requests=[{"filter_id": "country"}]),
    )
    assert _available(summaries[0]).reason == "parent_unresolved"
    assert meta.query_count == 0


@pytest.mark.parametrize("state", [{}, {"autoSelectPending": True}])
def test_null_operator_auto_select_parent_is_unavailable(
    native_query: dict[str, Any], state: dict[str, Any]
) -> None:
    """A null operator falls back to exact, matching the UI readiness guard."""
    summaries, meta = choices.discover_filter_values(
        _dashboard(
            _filter(
                controlValues={"autoSelectSingleValue": True, "operatorType": None},
                defaultDataMask={"filterState": state},
            ),
            _filter("country", cascadeParentIds=["region"]),
        ),
        _request(filter_value_requests=[{"filter_id": "country"}]),
    )
    assert _available(summaries[0]).reason == "parent_unresolved"
    assert meta.query_count == 0


def test_null_operator_auto_select_parent_contributes_exact_predicate(
    native_query: dict[str, Any],
) -> None:
    """Settled null-operator parents narrow child discovery with an IN predicate."""
    native_query["rows"][:] = [{"country": "France"}]
    summaries, meta = choices.discover_filter_values(
        _dashboard(
            _filter(
                controlValues={"autoSelectSingleValue": True, "operatorType": None}
            ),
            _filter("country", cascadeParentIds=["region"]),
        ),
        _request(filter_value_requests=[{"filter_id": "country"}]),
        snapshot_state={"dataMask": {"region": _mask(["EMEA"])}},
    )
    assert _available(summaries[0]).values == ["France"]
    assert meta.query_count == 1
    assert native_query["contexts"][0].queries[0].filter == [
        {"col": "region", "op": "IN", "val": ["EMEA"]}
    ]


def test_null_operator_filter_supports_direct_discovery(
    native_query: dict[str, Any],
) -> None:
    """The same exact fallback applies when querying the filter itself."""
    summaries, meta = choices.discover_filter_values(
        _dashboard(_filter(controlValues={"operatorType": None})), _request()
    )
    assert _available(summaries[0]).values == ["Bikes"]
    assert meta.query_count == 1


@pytest.mark.parametrize(("editor", "parents"), [(False, []), (True, ["country"])])
def test_hidden_parent_id_is_only_listed_for_editors(
    mocker: MockerFixture,
    native_query: dict[str, Any],
    editor: bool,
    parents: list[str],
) -> None:
    """A viewer never sees a hidden parent's ID, though the child still works."""
    mocker.patch(
        "superset.is_feature_enabled",
        side_effect=lambda flag: flag == "HIDDEN_NATIVE_FILTERS",
    )
    mocker.patch(
        "superset.dashboards.hidden_filters.user_can_edit_dashboard",
        return_value=editor,
    )
    summaries, _ = choices.discover_filter_values(
        _dashboard(
            _filter("country", hidden=True),
            _filter("region", cascadeParentIds=["country"]),
        ),
        _request(filter_value_requests=[{"filter_id": "region"}]),
    )
    assert [s.id for s in summaries] == ["region"]
    assert summaries[0].cascade_parent_ids == parents
    assert _available(summaries[0]).values == ["Bikes"]
