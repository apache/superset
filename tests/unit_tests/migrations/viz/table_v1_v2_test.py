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
from typing import Any

import pytest

from superset.migrations.shared.migrate_viz import MigrateTableChart
from superset.utils import json
from tests.unit_tests.migrations.viz.utils import migrate_and_assert

SOURCE_FORM_DATA: dict[str, Any] = {
    "datasource": "1__table",
    "any_other_key": "untouched",
    "viz_type": "table",
    "query_mode": "aggregate",
    "groupby": ["name"],
    "metrics": ["count"],
    "percent_metrics": [],
    "all_columns": [],
    "row_limit": 1000,
    "order_desc": True,
    "table_timestamp_format": "smart_date",
    "page_length": 20,
    "include_search": False,
    "show_cell_bars": True,
    "align_pn": False,
    "color_pn": True,
    "allow_rearrange_columns": True,
    "allow_render_html": True,
}

TARGET_FORM_DATA: dict[str, Any] = {
    # zebra_striping is intentionally absent from SOURCE_FORM_DATA: v1 has
    # no control for it (always striped), so the migration materializes it
    # unconditionally rather than carrying over a source key.
    "datasource": "1__table",
    "any_other_key": "untouched",
    "viz_type": "ag-grid-table",
    "query_mode": "aggregate",
    "groupby": ["name"],
    "metrics": ["count"],
    "percent_metrics": [],
    "all_columns": [],
    "row_limit": 1000,
    "order_desc": True,
    "table_timestamp_format": "smart_date",
    "page_length": 20,
    "include_search": False,
    "show_cell_bars": True,
    "align_pn": False,
    "color_pn": True,
    "allow_rearrange_columns": True,
    "allow_render_html": True,
    "zebra_striping": True,
    "form_data_bak": SOURCE_FORM_DATA,
}


def test_migration() -> None:
    migrate_and_assert(MigrateTableChart, SOURCE_FORM_DATA, TARGET_FORM_DATA)


def test_migration_without_datasource_key_in_params() -> None:
    """Some slices don't have a "datasource" key inside params, relying
    instead on the datasource_id/datasource_type columns — that key is
    normally injected on the fly by Slice.form_data, which the migration
    framework bypasses by reading params directly. upgrade_slice must
    synthesize the same "id__type" string from those columns, or
    _build_query() raises KeyError('datasource') for charts missing it."""
    from superset.models.slice import Slice
    from superset.utils import json

    source: dict[str, Any] = {
        k: v for k, v in SOURCE_FORM_DATA.items() if k != "datasource"
    }
    dumped_form_data: str = json.dumps(source)

    slc: Slice = Slice(
        viz_type=MigrateTableChart.source_viz_type,
        datasource_id=1,
        datasource_type="table",
        params=dumped_form_data,
        query_context=f'{{"form_data": {dumped_form_data}, "queries": []}}',
    )

    MigrateTableChart.upgrade_slice(slc)

    assert slc.viz_type == MigrateTableChart.target_viz_type
    new_form_data: dict[str, Any] = json.loads(slc.params)
    assert new_form_data["datasource"] == "1__table"


def test_migration_preserves_semantic_view_datasource_type() -> None:
    """DatasourceKey used to only recognize "query" as a non-table type,
    defaulting everything else (e.g. "semantic_view") to "table". Slices
    with no pre-existing query_context get one built from scratch via
    DatasourceKey, which must keep the original type rather than silently
    repointing the chart at a table with the same id."""
    from superset.models.slice import Slice

    source: dict[str, Any] = {**SOURCE_FORM_DATA, "datasource": "7__semantic_view"}
    dumped_form_data: str = json.dumps(source)

    slc: Slice = Slice(
        viz_type=MigrateTableChart.source_viz_type,
        datasource_type="table",
        params=dumped_form_data,
        query_context=None,
    )

    MigrateTableChart.upgrade_slice(slc)

    new_query_context: dict[str, Any] = json.loads(slc.query_context)
    assert new_query_context["datasource"] == {"id": 7, "type": "semantic_view"}


def test_migration_raw_mode() -> None:
    source: dict[str, Any] = {
        **SOURCE_FORM_DATA,
        "query_mode": "raw",
        "groupby": [],
        "metrics": [],
        "all_columns": ["name", "sales"],
    }
    target: dict[str, Any] = {
        **TARGET_FORM_DATA,
        "query_mode": "raw",
        "groupby": [],
        "metrics": [],
        "all_columns": ["name", "sales"],
        "form_data_bak": source,
    }
    migrate_and_assert(MigrateTableChart, source, target)


def test_migration_page_length_all_is_preserved() -> None:
    """page_length: 0 means 'All rows' (no pagination) in both v1 and v2,
    so it should carry over unchanged rather than being rewritten to a
    paginated value."""
    source: dict[str, Any] = {**SOURCE_FORM_DATA, "page_length": 0}
    target: dict[str, Any] = {
        **TARGET_FORM_DATA,
        "page_length": 0,
        "form_data_bak": source,
    }
    migrate_and_assert(MigrateTableChart, source, target)


def test_migration_page_length_all_as_string_is_preserved() -> None:
    source: dict[str, Any] = {**SOURCE_FORM_DATA, "page_length": "0"}
    target: dict[str, Any] = {
        **TARGET_FORM_DATA,
        "page_length": "0",
        "form_data_bak": source,
    }
    migrate_and_assert(MigrateTableChart, source, target)


def test_migration_percent_metric_calculation_all_records_carries_over() -> None:
    """percent_metric_calculation now has a v2 equivalent (control panel +
    buildQuery all_records branch), so it should carry over unchanged."""
    source: dict[str, Any] = {
        **SOURCE_FORM_DATA,
        "percent_metrics": ["sum__sales"],
        "percent_metric_calculation": "all_records",
    }
    target: dict[str, Any] = {
        **TARGET_FORM_DATA,
        "percent_metrics": ["sum__sales"],
        "percent_metric_calculation": "all_records",
        "form_data_bak": source,
    }
    migrate_and_assert(MigrateTableChart, source, target)


def test_migration_entire_row_conditional_formatting_carries_over() -> None:
    """'entire row' conditional formatting now has a v2 equivalent (control
    panel + getCellStyle.ts), so it should carry over unchanged."""
    conditional_formatting: list[dict[str, Any]] = [
        {
            "operator": ">",
            "targetValue": 0,
            "colorScheme": "#ACE1C4",
            "column": "sales",
            "columnFormatting": "ENTIRE_ROW",
        }
    ]
    source: dict[str, Any] = {
        **SOURCE_FORM_DATA,
        "conditional_formatting": conditional_formatting,
    }
    target: dict[str, Any] = {
        **TARGET_FORM_DATA,
        "conditional_formatting": conditional_formatting,
        "form_data_bak": source,
    }
    migrate_and_assert(MigrateTableChart, source, target)


def test_migration_header_groups_carries_over() -> None:
    """Multi-level column header groups use the same HeaderGroupConfig shape
    on v1 and v2 (control panel + nestColDefsInHeaderGroups), including
    nested subgroups and time-comparison auto-groups, so they carry over
    unchanged."""
    header_groups: list[dict[str, Any]] = [
        {
            "id": "sales",
            "label": "Sales",
            "columns": ["sum__sales"],
            "labelAlign": "center",
            "placement": "right",
            "children": [
                {
                    "id": "online",
                    "label": "Online",
                    "columns": ["sum__online"],
                    "placement": "left",
                }
            ],
        },
        {
            "id": "time-compare-count",
            "label": "count",
            "columns": ["Main count", "# count", "△ count", "% count"],
            "labelAlign": "left",
            "placement": "right",
            "source": "time_compare",
        },
    ]
    source: dict[str, Any] = {
        **SOURCE_FORM_DATA,
        "header_groups": header_groups,
    }
    target: dict[str, Any] = {
        **TARGET_FORM_DATA,
        "header_groups": header_groups,
        "form_data_bak": source,
    }
    migrate_and_assert(MigrateTableChart, source, target)


def test_migration_strips_matrixify_keys() -> None:
    """Matrixify has no v2 control panel surface at all. Table charts can't
    reach the Matrixify tab through today's Explore UI, but a chart saved
    during the ~5 months before that exclusion was added (or edited directly
    via the API) can still carry matrixify_* keys. Those keys should be
    dropped and the migration should proceed normally rather than skipping
    the slice."""
    source: dict[str, Any] = {
        **SOURCE_FORM_DATA,
        "matrixify_enable": True,
        "matrixify_mode_rows": "dimensions",
        "matrixify_dimension_rows": "category",
    }
    target: dict[str, Any] = {**TARGET_FORM_DATA, "form_data_bak": source}
    migrate_and_assert(MigrateTableChart, source, target)


def test_migration_defaults_omitted_allow_rearrange_columns_to_false() -> None:
    """v1's control (and TableChart) default allow_rearrange_columns to
    False, and charts saved before that control existed may omit the key
    entirely. v2's transformProps.ts instead defaults a missing key to
    True (its own pre-existing behavior for v2-native charts), so the
    migration must materialize v1's False default explicitly rather than
    letting a migrated chart pick up v2's unrelated default."""
    source: dict[str, Any] = {
        k: v for k, v in SOURCE_FORM_DATA.items() if k != "allow_rearrange_columns"
    }
    target: dict[str, Any] = {
        **{k: v for k, v in TARGET_FORM_DATA.items() if k != "form_data_bak"},
        "allow_rearrange_columns": False,
        "form_data_bak": source,
    }
    migrate_and_assert(MigrateTableChart, source, target)


@pytest.mark.parametrize(
    "auto_currency_form_data",
    [
        {
            **SOURCE_FORM_DATA,
            "column_config": {
                "sales": {
                    "currencyFormat": {"symbol": "AUTO", "symbolPosition": "prefix"}
                }
            },
        },
    ],
)
def test_migration_auto_currency_carries_over(
    auto_currency_form_data: dict[str, Any],
) -> None:
    """AUTO currency resolution now has a v2 equivalent (transformProps.ts +
    formatValue.ts), so column_config carries over unchanged."""
    target: dict[str, Any] = {
        **TARGET_FORM_DATA,
        "column_config": auto_currency_form_data["column_config"],
        "form_data_bak": auto_currency_form_data,
    }
    migrate_and_assert(MigrateTableChart, auto_currency_form_data, target)


def test_build_query_extra_form_data_time_compare_overrides_chart_level() -> None:
    """A dashboard-level time_compare override (extra_form_data.time_compare)
    must replace the chart-level time_compare shifts in the migrated
    query_context, mirroring buildQuery.ts's override precedence."""
    form_data: dict[str, Any] = {
        "datasource": "1__table",
        "viz_type": "table",
        "query_mode": "aggregate",
        "groupby": ["name"],
        "metrics": ["count"],
        "time_compare": ["1 year ago"],
        "extra_form_data": {"time_compare": "4 weeks ago"},
    }
    main_query = MigrateTableChart(json.dumps(form_data))._build_query()["queries"][0]
    assert main_query["time_offsets"] == ["4 weeks ago"]


def test_build_query_extra_form_data_time_grain_sqla_overrides_chart_level() -> None:
    """A dashboard-level time_grain_sqla override (extra_form_data) must be
    used to decide temporal-column promotion, mirroring buildQuery.ts's
    `extra_form_data?.time_grain_sqla || formData.time_grain_sqla`
    precedence, even when the chart has no top-level time_grain_sqla set."""
    form_data: dict[str, Any] = {
        "datasource": "1__table",
        "viz_type": "table",
        "query_mode": "aggregate",
        "groupby": ["ds", "name"],
        "metrics": ["count"],
        "temporal_columns_lookup": {"ds": True},
        "extra_form_data": {"time_grain_sqla": "P1D"},
    }
    main_query = MigrateTableChart(json.dumps(form_data))._build_query()["queries"][0]
    assert main_query["columns"][0] == {
        "timeGrain": "P1D",
        "columnType": "BASE_AXIS",
        "sqlExpression": "ds",
        "label": "ds",
        "expressionType": "SQL",
    }


def test_build_query_extra_form_data_time_compare_override_not_double_nested() -> None:
    """extra_form_data.time_compare is typed as a single string on the
    frontend, but self.data comes from deserialized JSON with no runtime
    type guarantee. If a malformed/legacy record already carries it as a
    list, the override must not double-nest it into [[...]]."""
    form_data: dict[str, Any] = {
        "datasource": "1__table",
        "viz_type": "table",
        "query_mode": "aggregate",
        "groupby": ["name"],
        "metrics": ["count"],
        "extra_form_data": {"time_compare": ["4 weeks ago"]},
    }
    main_query = MigrateTableChart(json.dumps(form_data))._build_query()["queries"][0]
    assert main_query["time_offsets"] == ["4 weeks ago"]


def test_build_query_percent_metric_expands_with_time_comparison() -> None:
    """When time comparison is enabled, percent-metric contribution columns
    must include the time-offset-suffixed labels (e.g. "metric__1 year
    ago"), mirroring buildQuery.ts's addComparisonPercentMetrics, so shifted
    percent columns are computed/renamed rather than only the base metric."""
    form_data: dict[str, Any] = {
        "datasource": "1__table",
        "viz_type": "table",
        "query_mode": "aggregate",
        "groupby": ["name"],
        "metrics": ["sum__sales"],
        "percent_metrics": ["sum__sales"],
        "time_compare": ["1 year ago"],
        "comparison_type": "values",
    }
    main_query = MigrateTableChart(json.dumps(form_data))._build_query()["queries"][0]
    contribution = next(
        pp for pp in main_query["post_processing"] if pp["operation"] == "contribution"
    )
    assert contribution["options"]["columns"] == [
        "sum__sales",
        "sum__sales__1 year ago",
    ]
    assert contribution["options"]["rename_columns"] == [
        "%sum__sales",
        "%sum__sales__1 year ago",
    ]


def test_build_query_stale_time_compare_without_comparison_type_is_ignored() -> None:
    """time_compare shifts require a valid comparison_type, mirroring
    isTimeComparison() in both Table buildQuery implementations. A chart
    with a stale time_compare left over from a prior configuration but no
    (or an invalid) comparison_type should not request offset queries the
    runtime chart itself would never send."""
    form_data: dict[str, Any] = {
        "datasource": "1__table",
        "viz_type": "table",
        "query_mode": "aggregate",
        "groupby": ["name"],
        "metrics": ["count"],
        "time_compare": ["1 year ago"],
    }
    main_query = MigrateTableChart(json.dumps(form_data))._build_query()["queries"][0]
    assert main_query["time_offsets"] == []


def test_build_query_totals_query_applies_totals_aggregate() -> None:
    """Both runtime buildQuery.ts implementations call
    getTotalsMetrics(metrics, toTotalsAggregate(formData.totals_aggregate))
    when building the totals query. A chart saved with show_totals=True,
    totals_aggregate='AVG', and a SIMPLE SUM(...) metric must therefore get
    a persisted totals query that computes AVG, not the main query's SUM."""
    form_data: dict[str, Any] = {
        "datasource": "1__table",
        "viz_type": "table",
        "query_mode": "aggregate",
        "groupby": ["name"],
        "metrics": [
            {
                "expressionType": "SIMPLE",
                "column": {"column_name": "sales"},
                "aggregate": "SUM",
                "label": "sum__sales",
            }
        ],
        "show_totals": True,
        "totals_aggregate": "AVG",
    }
    queries = MigrateTableChart(json.dumps(form_data))._build_query()["queries"]
    totals_query = next(q for q in queries if q["columns"] == [])
    assert totals_query["metrics"] == [
        {
            "expressionType": "SIMPLE",
            "column": {"column_name": "sales"},
            "aggregate": "AVG",
            "label": "sum__sales",
        }
    ]


def test_build_query_raw_mode_stale_time_compare_is_ignored() -> None:
    """A chart switched to raw mode retains its old time_compare/
    comparison_type controls (hidden rather than cleared) while metrics is
    cleared to []. With no metrics to offset, isTimeComparison()'s
    get_metric_offsets_map() is empty, so time_offsets should stay empty
    rather than requesting shifts a raw-mode chart never sends."""
    form_data: dict[str, Any] = {
        "datasource": "1__table",
        "viz_type": "table",
        "query_mode": "raw",
        "groupby": [],
        "metrics": [],
        "all_columns": ["name", "sales"],
        "time_compare": ["1 year ago"],
        "comparison_type": "values",
    }
    main_query = MigrateTableChart(json.dumps(form_data))._build_query()["queries"][0]
    assert main_query["time_offsets"] == []


@pytest.mark.parametrize(
    "mode_keys",
    [
        {"query_mode": "raw"},
        # No explicit query_mode: both plugins infer raw from all_columns.
        {},
    ],
)
def test_migration_raw_mode_drops_stale_show_totals(mode_keys: dict[str, Any]) -> None:
    """The legacy table hides show_totals outside aggregate mode with
    resetOnHide: false and only queries totals in aggregate mode, so a chart
    switched from aggregate to raw keeps a stale show_totals=True that does
    nothing. The AG Grid table does draw a summary row in raw mode, so
    carrying the flag over would add a row the chart never showed. Drop it."""
    source: dict[str, Any] = {
        k: v for k, v in SOURCE_FORM_DATA.items() if k != "query_mode"
    }
    source = {
        **source,
        **mode_keys,
        "groupby": [],
        "metrics": [],
        "all_columns": ["name", "sales"],
        "show_totals": True,
    }
    target: dict[str, Any] = {
        **{
            k: v
            for k, v in TARGET_FORM_DATA.items()
            if k not in ("query_mode", "form_data_bak")
        },
        **mode_keys,
        "groupby": [],
        "metrics": [],
        "all_columns": ["name", "sales"],
        "form_data_bak": source,
    }
    migrate_and_assert(MigrateTableChart, source, target)


def test_migration_aggregate_mode_keeps_show_totals() -> None:
    source: dict[str, Any] = {**SOURCE_FORM_DATA, "show_totals": True}
    target: dict[str, Any] = {
        **TARGET_FORM_DATA,
        "show_totals": True,
        "form_data_bak": source,
    }
    migrate_and_assert(MigrateTableChart, source, target)


@pytest.mark.parametrize("raw_keys", [{}, {"all_columns": []}])
def test_migration_inferred_aggregate_mode_keeps_show_totals(
    raw_keys: dict[str, Any],
) -> None:
    """With no query_mode and no raw columns, both plugins infer aggregate
    mode, where show_totals is live and has to survive the migration."""
    omitted: tuple[str, ...] = ("query_mode", "all_columns", "form_data_bak")
    source: dict[str, Any] = {
        **{k: v for k, v in SOURCE_FORM_DATA.items() if k not in omitted},
        **raw_keys,
        "show_totals": True,
    }
    target: dict[str, Any] = {
        **{k: v for k, v in TARGET_FORM_DATA.items() if k not in omitted},
        **raw_keys,
        "show_totals": True,
        "form_data_bak": source,
    }
    migrate_and_assert(MigrateTableChart, source, target)


def test_migration_round_trip_restores_query_context() -> None:
    """Upgrading then downgrading a slice restores its viz_type, params and
    stored query_context exactly, including keys the upgrade drops
    (matrixify_*, raw-mode show_totals)."""
    from superset.models.slice import Slice

    source: dict[str, Any] = {
        **SOURCE_FORM_DATA,
        "query_mode": "raw",
        "groupby": [],
        "metrics": [],
        "all_columns": ["name", "sales"],
        "show_totals": True,
        "matrixify_enable": True,
    }
    original_queries: list[dict[str, Any]] = [
        {"columns": ["name", "sales"], "metrics": [], "row_limit": 1000}
    ]
    original_query_context: dict[str, Any] = {
        "datasource": {"id": 1, "type": "table"},
        "form_data": source,
        "queries": original_queries,
        "result_format": "json",
    }
    slc: Slice = Slice(
        viz_type=MigrateTableChart.source_viz_type,
        datasource_type="table",
        params=json.dumps(source),
        query_context=json.dumps(original_query_context),
    )

    MigrateTableChart.upgrade_slice(slc)

    assert slc.viz_type == MigrateTableChart.target_viz_type
    upgraded_params: dict[str, Any] = json.loads(slc.params)
    assert "show_totals" not in upgraded_params
    assert "matrixify_enable" not in upgraded_params
    upgraded_query_context: dict[str, Any] = json.loads(slc.query_context)
    assert upgraded_query_context["form_data"]["viz_type"] == "ag-grid-table"
    assert "show_totals" not in upgraded_query_context["form_data"]
    # Raw mode with no stale totals flag: only the main query.
    assert len(upgraded_query_context["queries"]) == 1

    MigrateTableChart.downgrade_slice(slc)

    assert slc.viz_type == MigrateTableChart.source_viz_type
    assert json.loads(slc.params) == source
    assert json.loads(slc.query_context) == original_query_context
