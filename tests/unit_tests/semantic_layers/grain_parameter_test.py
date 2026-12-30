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

"""Host mapping of catalog capabilities into separate grain operands."""

import re
from dataclasses import replace
from datetime import datetime
from typing import Any
from unittest.mock import MagicMock

import pyarrow as pa
import pytest
from superset_core.semantic_layers.types import (
    Dimension,
    DimensionSelection,
    Filter,
    Grain,
    GrainDefault,
    Grains,
    Metric,
    OrderDirection,
    SemanticQuery,
    SemanticResult,
)
from superset_core.semantic_layers.view import SemanticView, SemanticViewFeature

from superset.exceptions import QueryObjectValidationError
from superset.semantic_layers import dimension_resolution as resolution
from superset.semantic_layers.mapper import (
    _map_query_object,
    _ViewMetadata,
    map_query_object,
    SemanticQueryInputError,
    ValidatedQueryObject,
)
from superset.superset_typing import AdhocColumn
from superset.utils.core import QueryObjectFilterClause


class GrainView(SemanticView):
    """SDK-only fixture whose contextual support can differ from its catalog."""

    features: frozenset[SemanticViewFeature] = frozenset(
        {SemanticViewFeature.GROUP_LIMIT}
    )

    def __init__(self, dimension: Dimension) -> None:
        self.catalog: set[Dimension] = {dimension}
        self.contextual: set[Dimension] = self.catalog
        self.metrics: set[Metric] = set()
        self.calls: int = 0

    def uid(self) -> str:
        return "grain-test"

    def get_dimensions(self) -> set[Dimension]:
        return self.catalog

    def get_metrics(self) -> set[Metric]:
        return self.metrics

    def get_compatible_dimensions(
        self,
        selected_metrics: set[Metric],
        selected_dimensions: set[DimensionSelection],
    ) -> set[Dimension]:
        self.calls += 1
        return self.contextual

    def get_compatible_metrics(
        self,
        selected_metrics: set[Metric],
        selected_dimensions: set[DimensionSelection],
    ) -> set[Metric]:
        return set()

    def get_values(
        self, dimension: DimensionSelection, filters: set[Filter] | None = None
    ) -> SemanticResult:
        raise AssertionError("mapping must not execute")

    def get_table(self, query: SemanticQuery) -> SemanticResult:
        raise AssertionError("mapping must not execute")

    def get_row_count(self, query: SemanticQuery) -> SemanticResult:
        raise AssertionError("mapping must not execute")


def time_dimension() -> Dimension:
    """A single catalog field supports native, day and month operands."""
    return Dimension(
        "time-private",
        "event_time",
        pa.timestamp("us"),
        grains=frozenset({Grains.DAY, Grains.MONTH}),
    )


def datasource(view: GrainView) -> MagicMock:
    """Only the declared SDK interface is available on the implementation."""
    source: MagicMock = MagicMock()
    source.implementation = view
    source.fetch_values_predicate = None
    return source


@pytest.mark.parametrize(
    "axis",
    ["event_time", {"column_name": "event_time"}, {"sqlExpression": "event_time"}],
)
def test_shared_mixed_axis_uses_the_same_effective_grain(
    axis: str | dict[str, str],
) -> None:
    """A B-only calendar can narrow an otherwise implicit shared axis."""
    from superset.semantic_layers.chart_types import validate_query_context_chart_type

    day: Dimension = replace(time_dimension(), omitted_grain=Grains.MONTH)
    fiscal: Grain = Grain.calendar("fiscal", definition="april")
    shipped: Dimension = Dimension(
        "shipping", "shipped", pa.date32(), grains=frozenset({fiscal})
    )

    class MixedView(GrainView):
        """Shipping supports only daily order dates."""

        def get_compatible_dimensions(
            self,
            selected_metrics: set[Metric],
            selected_dimensions: set[DimensionSelection],
        ) -> set[Dimension]:
            """Narrow the omitted grouping grain with the selected fields."""
            if any(item.name == "shipped" for item in selected_dimensions):
                return {
                    shipped,
                    replace(
                        day, grains=frozenset({Grains.DAY}), omitted_grain=Grains.DAY
                    ),
                }
            return self.catalog

    view: MixedView = MixedView(day)
    view.catalog.add(shipped)
    context: MagicMock = MagicMock()
    context.datasource = datasource(view)
    context.datasource.type = "semantic_view"
    context.form_data = {"viz_type": "mixed_timeseries", "x_axis": axis}
    a: ValidatedQueryObject = ValidatedQueryObject(
        datasource=context.datasource, columns=["event_time"], metrics=[], extras={}
    )
    b: ValidatedQueryObject = ValidatedQueryObject(
        datasource=context.datasource,
        columns=["event_time", "shipped"],
        metrics=[],
        extras={"dimension_grains": {"shipped": fiscal.representation}},
    )
    context.queries = [a, b]
    assert map_query_object(a)[0].dimensions[0].grain == Grains.MONTH
    assert map_query_object(b)[0].dimensions[0].grain == Grains.DAY
    with pytest.raises(QueryObjectValidationError, match="shared axis"):
        validate_query_context_chart_type(context)
    context.queries = [b]
    validate_query_context_chart_type(context)
    context.queries = [a, b]
    a.extras["dimension_grains"] = {"event_time": "P1D"}
    validate_query_context_chart_type(context)


def test_calendar_catalog_and_narrowing() -> None:
    """Display names and ordering are independent of ISO-only projections."""
    from unittest.mock import patch
    from uuid import uuid4

    from superset.semantic_layers.models import SemanticView as HostView
    from superset.utils import json

    irregular: Grain = Grain.calendar("retail", label="Month", definition="private")
    dimension: Dimension = replace(
        time_dimension(),
        grains=frozenset(
            {
                Grains.MONTH,
                irregular,
                Grain.calendar("early", label="Month", nominal_duration="P1M"),
            }
        ),
    )
    host: HostView = HostView(uuid=uuid4())
    with patch.object(HostView, "_provider_dimensions", return_value={dimension}):
        assert [grain["duration"] for grain in host.get_time_grains()] == ["P1M"]
        extra: dict[str, Any] = json.loads(host.columns[0].extra or "{}")
        assert extra["grains"] == ["P1M"]
        assert extra["grain_options"] == dimension.grain_options
        assert "private" not in str(extra)
    support: resolution.DimensionSupport = resolution.dimension_support(dimension)
    assert support["grains"] == ["P1M"]
    assert [option["label"] for option in support["grain_options"]] == [
        "Month",
        "Month (early)",
        "Month (retail)",
    ]
    remedy: str = resolution.grain_remedy(dimension, grain_requested=True)
    assert (
        remedy.index("P1M")
        < remedy.index("calendar:early")
        < remedy.index("calendar:retail")
    )
    assert "grain_options" not in resolution.dimension_support(
        Dimension("s", "s", pa.string())
    )
    assert (
        resolution.dimension_support(Dimension("t", "t", pa.time64("us")))[
            "grain_options"
        ]
        == []
    )


@pytest.mark.parametrize("slot", ["axis", "column", "filter", "conflict", "unselected"])
def test_calendar_only_in_selected_map_before_cache(slot: str) -> None:
    """A valid map cannot excuse another invalid operand."""
    calendar: Grain = Grain.calendar("retail", definition="april")
    view: GrainView = GrainView(
        replace(time_dimension(), grains=frozenset({Grains.DAY, calendar}))
    )
    source: MagicMock = datasource(view)
    source.type = "semantic_view"
    query: ValidatedQueryObject = ValidatedQueryObject(
        datasource=source,
        columns=["event_time"],
        metrics=[],
        extras={"dimension_grains": {"event_time": calendar.representation}},
    )
    if slot == "column":
        query.columns = [
            {
                "sqlExpression": "event_time",
                "label": "event_time",
                "columnType": "BASE_AXIS",
                "isColumnReference": True,
                "timeGrain": calendar.representation,
            }
        ]
    elif slot == "filter":
        query.filter = [
            {
                "col": "event_time",
                "op": "==",
                "val": "2025-01-01",
                "grain": calendar.representation,
            }
        ]
    elif slot == "unselected":
        query.columns = []
    else:
        query.extras["time_grain_sqla"] = (
            "P1D" if slot == "conflict" else calendar.representation
        )
    with pytest.raises(QueryObjectValidationError):
        query.validate()
    with pytest.raises(QueryObjectValidationError):
        map_query_object(query)


@pytest.mark.parametrize("duplicate", [True, False])
def test_conflicting_standard_grains_before_cache(duplicate: bool) -> None:
    """Neither a second label nor an absent map excuses competing ISO slots."""
    source: MagicMock = datasource(GrainView(time_dimension()))
    source.type = "semantic_view"
    column: AdhocColumn = {
        "sqlExpression": "event_time",
        "columnType": "BASE_AXIS",
        "label": "event_time",
        "isColumnReference": True,
        "timeGrain": "P1D",
    }
    query: ValidatedQueryObject = ValidatedQueryObject(
        datasource=source,
        columns=[column],
        metrics=[],
        extras={} if duplicate else {"time_grain_sqla": "P1M"},
    )
    if duplicate:
        query.columns.append({**column, "timeGrain": "P1M", "label": "other"})
    with pytest.raises(QueryObjectValidationError, match="Conflicting"):
        query.validate()
    query.columns = [column, {**column, "label": "other"}]
    query.extras = {"time_grain_sqla": "P1M"}
    with pytest.raises(QueryObjectValidationError, match="Conflicting"):
        query.validate()
    query.columns = [column]
    query.extras = {"time_grain_sqla": "P1D"}
    before: int = source.implementation.calls
    query.validate()
    assert source.implementation.calls == before


def test_calendar_cache_key_tracks_bound_definition_before_lookup() -> None:
    """A provider edit under the same name matters, but relabeling does not."""
    from unittest.mock import patch
    from uuid import uuid4

    from superset.semantic_layers.mapper import IncompleteCalendarDefinitionError
    from superset.semantic_layers.models import SemanticView as HostView

    april: Grain = Grain.calendar("fiscal", definition="april")
    dimension: Dimension = replace(
        time_dimension(), grains=frozenset({Grains.DAY, april})
    )
    view: GrainView = GrainView(dimension)
    host: HostView = HostView(uuid=uuid4())
    query: ValidatedQueryObject = ValidatedQueryObject(
        datasource=host,
        columns=["event_time"],
        metrics=[],
        extras={"dimension_grains": {"event_time": april.representation}},
    )
    with (
        patch.object(HostView, "implementation", view),
        patch.object(HostView, "metadata_generation", "generation"),
        patch.object(HostView, "result_cache_discriminator", None),
    ):
        original: list[Any] = host.get_extra_cache_keys(query.to_dict())
        query.metrics = ["missing"]
        with pytest.raises(QueryObjectValidationError, match="Metrics not in"):
            host.get_extra_cache_keys(query.to_dict())
        query.metrics = []
        assert (
            "semantic-calendars",
            ("group", "event_time", "calendar:fiscal", "april"),
        ) in original
        query.post_processing = [{"operation": "prophet"}]
        with pytest.raises(QueryObjectValidationError, match="standard time grain"):
            query.validate()
        query.post_processing = []
        view.catalog = view.contextual = {
            replace(dimension, grains=frozenset({replace(april, definition=None)}))
        }
        with pytest.raises(IncompleteCalendarDefinitionError):
            host.get_extra_cache_keys(query.to_dict())
        view.catalog = view.contextual = {
            replace(dimension, grains=frozenset({replace(april, name="New")}))
        }
        assert host.get_extra_cache_keys(query.to_dict()) == original
        view.catalog = view.contextual = {
            replace(dimension, grains=frozenset({replace(april, definition="july")}))
        }
        assert host.get_extra_cache_keys(query.to_dict()) != original
        view.contextual = {replace(dimension, grains=frozenset())}
        with pytest.raises(QueryObjectValidationError):
            host.get_extra_cache_keys(query.to_dict())
        view.catalog = view.contextual
        with pytest.raises(QueryObjectValidationError):
            host.get_extra_cache_keys(query.to_dict())
        query.extras = {}
        assert host.get_extra_cache_keys(query.to_dict()) == original[:-1]
        view.catalog = view.contextual = {replace(dimension, omitted_grain=april)}
        assert host.get_extra_cache_keys(query.to_dict()) == original
        query.columns = []
        query.filter = [{"col": "event_time", "op": "==", "val": "2026-04-01"}]
        view.catalog = view.contextual = {replace(dimension, ungrained_filter=april)}
        filtered: list[Any] = host.get_extra_cache_keys(query.to_dict())
        assert filtered[:-1] == original[:-1]
        query.columns = ["event_time"]
        filter_only: list[Any] = host.get_extra_cache_keys(query.to_dict())
        view.catalog = view.contextual = {replace(dimension, omitted_grain=april)}
        assert host.get_extra_cache_keys(query.to_dict()) != filter_only
        view.catalog = view.contextual = {replace(dimension, ungrained_filter=april)}
        query.extras = {"dimension_grains": {"event_time": april.representation}}
        both: list[Any] = host.get_extra_cache_keys(query.to_dict())
        view.catalog = view.contextual = {dimension}
        assert host.get_extra_cache_keys(query.to_dict()) != both
        # Reduced levels may have a different implicit filter calendar. The
        # full grouping alone cannot certify the aggregate result.
        query.grouping_sets = [["event_time"], []]
        with pytest.raises(IncompleteCalendarDefinitionError):
            host.get_extra_cache_keys(query.to_dict())
        query.extras = {"time_grain_sqla": "P1D"}
        query.filter = []
        assert host.get_extra_cache_keys(query.to_dict()) == original[:-1]
        query.extras = {}
        region: Dimension = Dimension("region", "region", pa.string())
        query.columns = ["event_time", "region"]
        query.grouping_sets = [["event_time", "region"], ["event_time"]]
        view.catalog = {replace(dimension, omitted_grain=april), region}
        view.contextual = {
            replace(
                dimension, grains=frozenset({Grains.DAY}), omitted_grain=Grains.DAY
            ),
            region,
        }
        with pytest.raises(IncompleteCalendarDefinitionError):
            host.get_extra_cache_keys(query.to_dict())
        query.columns = ["event_time"]
        view.contextual = {dimension}
        query.grouping_sets = []
        query.extras = {}
        query.filter = [
            {"col": "event_time", "op": ">=", "val": "2026-01-01"},
            {"col": "event_time", "op": "==", "val": "2026-04-01"},
        ]
        view.catalog = {replace(dimension, ungrained_filter=april)}
        range_only: list[Any] = host.get_extra_cache_keys(query.to_dict())
        view.catalog, view.contextual = view.contextual, view.catalog
        assert host.get_extra_cache_keys(query.to_dict()) != range_only


@pytest.mark.parametrize("ranking", [False, True])
def test_calendar_rollup_loses_the_group_pin_for_order_or_rank(ranking: bool) -> None:
    """An omitted grouping can still rank or order by its default calendar."""
    from unittest.mock import patch
    from uuid import uuid4

    from superset.semantic_layers.mapper import IncompleteCalendarDefinitionError
    from superset.semantic_layers.models import SemanticView as HostView

    fiscal: Grain = Grain.calendar("fiscal")
    view: GrainView = GrainView(
        replace(
            time_dimension(),
            grains=frozenset({Grains.DAY, fiscal}),
            omitted_grain=fiscal,
        )
    )
    view.catalog.add(Dimension("r", "region", pa.string()))
    host: HostView = HostView(uuid=uuid4())
    query: ValidatedQueryObject = ValidatedQueryObject(
        datasource=host,
        columns=["event_time", "region"],
        metrics=[],
        extras={"dimension_grains": {"event_time": "P1D"}},
        grouping_sets=[["event_time", "region"], ["region"]],
        series_columns=["event_time"] if ranking else [],
        series_limit=1 if ranking else 0,
        orderby=[] if ranking else [("event_time", True)],
    )
    with (
        patch.object(HostView, "implementation", view),
        patch.object(HostView, "metadata_generation", "generation"),
        patch.object(HostView, "result_cache_discriminator", None),
        pytest.raises(IncompleteCalendarDefinitionError),
    ):
        host.get_extra_cache_keys(query.to_dict())


def test_group_order_limit_and_raw_bounds_are_independent() -> None:
    dimension: Dimension = time_dimension()
    view: GrainView = GrainView(dimension)
    query: ValidatedQueryObject = ValidatedQueryObject(
        datasource=datasource(view),
        columns=["event_time"],
        metrics=[],
        extras={"time_grain_sqla": "P1M"},
        from_dttm=datetime(2026, 1, 15),
        to_dttm=datetime(2026, 2, 1),
        orderby=[("event_time", True)],
        series_columns=["event_time"],
        series_limit=2,
    )
    mapped: SemanticQuery = map_query_object(query)[0]
    month: DimensionSelection = DimensionSelection(dimension, Grains.MONTH)
    assert mapped.dimensions == [month]
    assert mapped.order == [(month, OrderDirection.ASC)]
    assert mapped.group_limit is not None
    assert mapped.group_limit.dimensions == [month]
    assert {f.column for f in mapped.filters or set() if isinstance(f, Filter)} == {
        DimensionSelection(dimension)
    }
    assert {f.value for f in mapped.filters or set() if isinstance(f, Filter)} == {
        datetime(2026, 1, 15),
        datetime(2026, 2, 1),
    }
    assert view.calls == 1


def test_omitted_grouping_preserves_declared_day_and_implicit_filters() -> None:
    dimension: Dimension = replace(
        time_dimension(),
        allows_default_grain=False,
        omitted_grain=Grains.DAY,
        ungrained_filter=Grains.DAY,
    )
    query: ValidatedQueryObject = ValidatedQueryObject(
        datasource=datasource(GrainView(dimension)),
        columns=["event_time"],
        metrics=[],
        filters=[{"col": "event_time", "op": "==", "val": "2026-01-20"}],
    )
    mapped: SemanticQuery = map_query_object(query)[0]
    assert mapped.dimensions == [DimensionSelection(dimension, Grains.DAY)]
    assert {f.column for f in mapped.filters or set() if isinstance(f, Filter)} == {
        DimensionSelection(dimension, Grains.DAY)
    }


def test_bucket_filter_is_independent_of_grouping() -> None:
    dimension: Dimension = time_dimension()
    query: ValidatedQueryObject = ValidatedQueryObject(
        datasource=datasource(GrainView(dimension)),
        columns=["event_time"],
        metrics=[],
        extras={"time_grain_sqla": "P1D"},
        filters=[
            {"col": "event_time", "op": "==", "val": "2026-01-01", "grain": "P1M"}
        ],
    )
    mapped: SemanticQuery = map_query_object(query)[0]
    assert mapped.dimensions == [DimensionSelection(dimension, Grains.DAY)]
    assert {f.column for f in mapped.filters or set() if isinstance(f, Filter)} == {
        DimensionSelection(dimension, Grains.MONTH)
    }


def test_contextual_support_rejects_catalog_only_grain() -> None:
    dimension: Dimension = time_dimension()
    view: GrainView = GrainView(dimension)
    view.contextual = {replace(dimension, grains=frozenset({Grains.MONTH}))}
    query: ValidatedQueryObject = ValidatedQueryObject(
        datasource=datasource(view),
        columns=["event_time"],
        metrics=[],
        extras={"time_grain_sqla": "P1D"},
    )
    with pytest.raises(QueryObjectValidationError, match="grain"):
        map_query_object(query)


def _month_only_context(view: GrainView) -> None:
    """The query's metrics answer whole months; implicit filters use months."""
    dimension: Dimension
    (dimension,) = view.catalog
    view.contextual = {
        replace(
            dimension, grains=frozenset({Grains.MONTH}), ungrained_filter=Grains.MONTH
        )
    }


@pytest.mark.parametrize(
    "filter_",
    [
        *(
            {"col": "event_time", "op": op, "val": "2026-01-15", "grain": "P1D"}
            for op in (">", ">=", "<", "<=")
        ),
        {
            "col": "event_time",
            "op": "TEMPORAL_RANGE",
            "val": "2026-01-15 : 2026-02-01",
            "grain": "P1D",
        },
    ],
)
def test_range_filters_bind_against_the_full_catalog(
    filter_: QueryObjectFilterClause,
) -> None:
    """Ranges compare raw values, so a catalog grain the metrics narrow stays valid."""
    dimension: Dimension = time_dimension()
    view: GrainView = GrainView(dimension)
    _month_only_context(view)
    mapped: SemanticQuery = map_query_object(
        ValidatedQueryObject(
            datasource=datasource(view),
            columns=["event_time"],
            metrics=[],
            extras={"time_grain_sqla": "P1M"},
            filters=[filter_],
        )
    )[0]
    assert {f.column for f in mapped.filters or set() if isinstance(f, Filter)} == {
        DimensionSelection(dimension, Grains.DAY)
    }


def test_compatibility_member_outside_the_catalog_does_not_break_mapping() -> None:
    """An extra member in the provider's answer stays harmless, as before."""
    dimension: Dimension = time_dimension()
    view: GrainView = GrainView(dimension)
    view.contextual = {dimension, Dimension("extra", "extra", pa.string())}
    mapped: SemanticQuery = map_query_object(
        ValidatedQueryObject(
            datasource=datasource(view),
            columns=["event_time"],
            metrics=[],
            extras={"time_grain_sqla": "P1M"},
            filters=[{"col": "event_time", "op": ">=", "val": "2026-01-15"}],
        )
    )[0]
    assert mapped.dimensions == [DimensionSelection(dimension, Grains.MONTH)]


def test_chart_time_bounds_use_the_catalog_filter_default() -> None:
    dimension: Dimension = time_dimension()
    view: GrainView = GrainView(dimension)
    _month_only_context(view)
    mapped: SemanticQuery = map_query_object(
        ValidatedQueryObject(
            datasource=datasource(view),
            columns=["event_time"],
            metrics=[],
            extras={"time_grain_sqla": "P1M"},
            from_dttm=datetime(2026, 1, 15),
            to_dttm=datetime(2026, 2, 1),
        )
    )[0]
    assert {f.column for f in mapped.filters or set() if isinstance(f, Filter)} == {
        DimensionSelection(dimension)
    }


def test_bucket_filters_still_bind_against_the_narrowed_context() -> None:
    view: GrainView = GrainView(time_dimension())
    _month_only_context(view)
    with pytest.raises(QueryObjectValidationError, match="grain"):
        map_query_object(
            ValidatedQueryObject(
                datasource=datasource(view),
                columns=["event_time"],
                metrics=[],
                extras={"time_grain_sqla": "P1M"},
                filters=[
                    {
                        "col": "event_time",
                        "op": "==",
                        "val": "2026-01-15",
                        "grain": "P1D",
                    }
                ],
            )
        )


def test_unused_rejected_default_does_not_block_categorical_query() -> None:
    categorical: Dimension = Dimension("category", "category", pa.string())
    rejected: Dimension = replace(
        time_dimension(),
        omitted_grain=GrainDefault.REJECT,
        ungrained_filter=GrainDefault.REJECT,
    )
    view: GrainView = GrainView(categorical)
    view.catalog = view.contextual = {categorical, rejected}
    mapped: SemanticQuery = map_query_object(
        ValidatedQueryObject(
            datasource=datasource(view),
            columns=["category"],
            metrics=[],
        )
    )[0]
    assert mapped.dimensions == [DimensionSelection(categorical)]


def test_metadata_does_not_resolve_omission_and_conflicts_always_reject() -> None:
    dimension: Dimension = replace(time_dimension(), omitted_grain=GrainDefault.REJECT)
    assert resolution.dimensions_by_name([dimension]) == {"event_time": dimension}
    conflict: Dimension = replace(dimension, id="other")
    with pytest.raises(QueryObjectValidationError, match="ambiguous"):
        resolution.dimensions_by_name([dimension, conflict])


def test_cache_identity_keeps_filter_grain_separate() -> None:
    from superset_core.semantic_layers.types import Operator, PredicateType

    from superset.semantic_layers.cache_identity import _canonical_filter

    dimension: Dimension = time_dimension()
    raw: Filter = Filter(
        PredicateType.WHERE,
        DimensionSelection(dimension),
        Operator.GREATER_THAN_OR_EQUAL,
        datetime(2026, 1, 15),
    )
    bucket: Filter = replace(raw, column=DimensionSelection(dimension, Grains.MONTH))
    assert _canonical_filter(raw) != _canonical_filter(bucket)


def test_dormant_table_grain_does_not_change_categorical_grouping() -> None:
    dimension: Dimension = Dimension("category-private", "category", pa.string())
    view: GrainView = GrainView(dimension)
    view.catalog = view.contextual = {dimension, time_dimension()}
    mapped: SemanticQuery = map_query_object(
        ValidatedQueryObject(
            datasource=datasource(view),
            columns=["category"],
            metrics=[],
            granularity="event_time",
            extras={"time_grain_sqla": "P1M"},
            from_dttm=datetime(2026, 1, 15),
            to_dttm=datetime(2026, 2, 1),
        )
    )[0]
    assert mapped.dimensions == [DimensionSelection(dimension)]
    assert all(
        isinstance(item, Filter)
        and isinstance(item.column, DimensionSelection)
        and item.column.grain is None
        for item in mapped.filters or set()
    )


def test_models_publish_one_catalog_field_and_use_implicit_value_default() -> None:
    from unittest.mock import patch
    from uuid import uuid4

    from superset.semantic_layers.models import SemanticView as HostView

    dimension: Dimension = replace(
        time_dimension(), omitted_grain=Grains.MONTH, ungrained_filter=Grains.DAY
    )
    view: GrainView = GrainView(dimension)
    host: HostView = HostView(uuid=uuid4())
    with patch.object(HostView, "_provider_dimensions", return_value={dimension}):
        assert host.column_names == ["event_time"]
        assert {grain["duration"] for grain in host.get_time_grains()} == {"P1D", "P1M"}
        assert host.columns[0].column_name == "event_time"
        values: MagicMock
        with (
            patch.object(HostView, "implementation", view),
            patch.object(
                view,
                "get_values",
                return_value=SemanticResult(
                    requests=[],
                    results=pa.table({"event_time": [datetime(2026, 1, 1)]}),
                ),
            ) as values,
        ):
            host.values_for_column("event_time", 10)
        assert values.call_args.args[0] == DimensionSelection(dimension, Grains.DAY)


@pytest.mark.parametrize(
    "filters",
    [
        [],
        # A skipped dashboard value filter on the time column does not make the
        # chart's own bounds dashboard-owned.
        [{"col": "event_time", "op": "IN", "val": [1], "isExtra": True}],
        # A "No filter" dashboard range is not skipped, so it cannot own bounds.
        [
            {
                "col": "event_time",
                "op": "TEMPORAL_RANGE",
                "val": "No filter",
                "isExtra": True,
            }
        ],
    ],
)
def test_context_cannot_silently_drop_chart_time_bounds(
    filters: list[QueryObjectFilterClause],
) -> None:
    category: Dimension = Dimension("category", "category", pa.string())
    view: GrainView = GrainView(time_dimension())
    view.catalog = {category, time_dimension()}
    view.contextual = {category}
    with pytest.raises(
        resolution.UnrelatedFieldsError,
        match="The time range on 'event_time' can't be combined .* "
        "Remove the time range",
    ):
        map_query_object(
            ValidatedQueryObject(
                datasource=datasource(view),
                columns=["category"],
                metrics=[],
                granularity="event_time",
                time_range="2026-01-15 : 2026-02-01",
                from_dttm=datetime(2026, 1, 15),
                to_dttm=datetime(2026, 2, 1),
                filters=filters,
            )
        )


def test_context_refuses_dashboard_time_range() -> None:
    """A dashboard range on an excluded time column refuses the chart.

    A native time-range indicator has no column, so it could not show the
    skipped range as incompatible.
    """
    category: Dimension = Dimension("category", "category", pa.string())
    view: GrainView = GrainView(time_dimension())
    view.catalog = {category, time_dimension()}
    view.contextual = {category}
    with pytest.raises(
        SemanticQueryInputError,
        match="The filter on 'event_time' can't be combined .* Remove the filter",
    ):
        map_query_object(
            ValidatedQueryObject(
                datasource=datasource(view),
                columns=["category"],
                metrics=[],
                granularity="event_time",
                time_range="2026-01-15 : 2026-02-01",
                from_dttm=datetime(2026, 1, 15),
                to_dttm=datetime(2026, 2, 1),
                filters=[
                    {
                        "col": "event_time",
                        "op": "TEMPORAL_RANGE",
                        "val": "2026-01-15 : 2026-02-01",
                        "isExtra": True,
                    }
                ],
            )
        )


def test_explicit_raw_filter_bypasses_legacy_implicit_bucket() -> None:
    dimension: Dimension = replace(time_dimension(), ungrained_filter=Grains.DAY)
    view: GrainView = GrainView(dimension)
    query: ValidatedQueryObject = ValidatedQueryObject(
        datasource=datasource(view),
        columns=["event_time"],
        metrics=[],
        filters=[{"col": "event_time", "op": ">=", "val": "2026-01-15", "grain": None}],
    )
    mapped: SemanticQuery = map_query_object(query)[0]
    assert {
        leaf.column for leaf in mapped.filters or set() if isinstance(leaf, Filter)
    } == {DimensionSelection(dimension)}


@pytest.mark.parametrize("dashboard", [True, False])
def test_context_narrowing_skips_only_dashboard_filters(dashboard: bool) -> None:
    """Dashboard filters are skipped and reported; chart filters fail closed."""
    category: Dimension = Dimension("category", "category", pa.string())
    region: Dimension = Dimension("region", "region", pa.string())
    view: GrainView = GrainView(category)
    view.catalog = {category, region}
    view.contextual = {category}
    query: ValidatedQueryObject = ValidatedQueryObject(
        datasource=datasource(view),
        columns=["category"],
        metrics=[],
        filters=[{"col": "region", "op": "IN", "val": ["EMEA"], "isExtra": dashboard}],
    )
    if not dashboard:
        with pytest.raises(SemanticQueryInputError) as excinfo:
            map_query_object(query)
        assert str(excinfo.value) == (
            "The filter on 'region' can't be combined with the selected metrics "
            "and dimensions. Remove the filter, or filter on a dimension they share."
        )
        return
    queries: list[SemanticQuery]
    skipped: frozenset[str]
    queries, skipped = _map_query_object(query, _ViewMetadata((), tuple(view.catalog)))
    assert skipped == {"region"}
    assert not queries[0].filters


def _unrelated_view() -> GrainView:
    """A catalog whose metric context keeps ``category`` and drops ``region``."""
    category: Dimension = Dimension("category", "category", pa.string())
    region: Dimension = Dimension("region", "region", pa.string())
    view: GrainView = GrainView(category)
    view.catalog = {category, region}
    view.contextual = {category}
    view.metrics = {Metric("revenue-private", "revenue", pa.float64(), "SUM(x)")}
    return view


@pytest.mark.parametrize(
    "selection",
    [
        {"columns": ["category", "region"]},
        {"columns": ["category"], "orderby": [("region", True)]},
        {
            "columns": ["category"],
            "series_columns": ["region"],
            "series_limit": 2,
        },
        # An ad hoc sort entry is not a field name; it must not break the check.
        {
            "columns": ["category", "region"],
            "orderby": [({"expressionType": "SQL", "sqlExpression": "1"}, True)],
        },
    ],
)
def test_context_excluded_dimension_says_what_to_change(
    selection: dict[str, Any],
) -> None:
    """A dimension the metrics can't reach is named, with the remedy and a code.

    The provider narrows the catalog for the query's metrics instead of
    refusing, so the host owns the wording a user or an agent acts on.
    """
    with pytest.raises(resolution.UnrelatedFieldsError) as excinfo:
        map_query_object(
            ValidatedQueryObject(
                datasource=datasource(_unrelated_view()),
                metrics=["revenue"],
                **selection,
            )
        )
    assert excinfo.value.code == "UNRELATED_FIELDS"
    assert str(excinfo.value) == (
        "'region' can't be reached from the selected metrics. "
        "Remove it, or choose a dimension these metrics share."
    )


def test_context_excluded_dimensions_are_all_named() -> None:
    """Every unreachable dimension is listed, so one edit fixes the query."""
    view: GrainView = _unrelated_view()
    view.catalog = view.catalog | {Dimension("city", "city", pa.string())}
    with pytest.raises(resolution.UnrelatedFieldsError) as excinfo:
        map_query_object(
            ValidatedQueryObject(
                datasource=datasource(view),
                columns=["region", "category", "city"],
                metrics=["revenue"],
            )
        )
    assert excinfo.value.code == "UNRELATED_FIELDS"
    assert str(excinfo.value) == (
        "'region', 'city' can't be reached from the selected metrics. "
        "Remove them, or choose dimensions these metrics share."
    )


def test_context_excluded_dimension_without_metrics() -> None:
    """With no metric selected, the remedy does not mention metrics."""
    view: GrainView = _unrelated_view()
    with pytest.raises(resolution.UnrelatedFieldsError) as excinfo:
        map_query_object(
            ValidatedQueryObject(
                datasource=datasource(view),
                columns=["category", "region"],
                metrics=[],
            )
        )
    assert excinfo.value.code == "UNRELATED_FIELDS"
    assert str(excinfo.value) == (
        "'region' can't be combined with the other selected fields. "
        "Remove it, or choose fields the semantic view relates."
    )


def test_context_excluded_dimensions_without_metrics_are_all_named() -> None:
    view: GrainView = _unrelated_view()
    view.catalog = view.catalog | {Dimension("city", "city", pa.string())}
    with pytest.raises(resolution.UnrelatedFieldsError) as excinfo:
        map_query_object(
            ValidatedQueryObject(
                datasource=datasource(view),
                columns=["category", "region", "city"],
                metrics=[],
            )
        )
    assert str(excinfo.value) == (
        "'region', 'city' can't be combined with the other selected fields. "
        "Remove them, or choose fields the semantic view relates."
    )


def test_unrelated_refusal_is_a_validation_error_with_a_stable_code() -> None:
    """Callers that report validation errors keep working, and can read a code.

    The code is the SDK's value, held as text: a host may run with an SDK
    that predates the enum member.
    """
    assert issubclass(resolution.UnrelatedFieldsError, QueryObjectValidationError)
    assert resolution.UnrelatedFieldsError.code == "UNRELATED_FIELDS"


def test_series_columns_without_a_series_limit_are_not_refused() -> None:
    """Series columns only reach the provider under a series limit."""
    mapped: SemanticQuery = map_query_object(
        ValidatedQueryObject(
            datasource=datasource(_unrelated_view()),
            columns=["category"],
            metrics=["revenue"],
            series_columns=["region"],
            series_limit=0,
        )
    )[0]
    assert [selection.name for selection in mapped.dimensions] == ["category"]


def test_grouped_time_column_the_metrics_cannot_reach_is_named() -> None:
    """Time bounds don't hide which grouped field has to change."""
    category: Dimension = Dimension("category", "category", pa.string())
    view: GrainView = GrainView(time_dimension())
    view.catalog = {category, time_dimension()}
    view.contextual = {category}
    with pytest.raises(resolution.UnrelatedFieldsError) as excinfo:
        map_query_object(
            ValidatedQueryObject(
                datasource=datasource(view),
                columns=["category", "event_time"],
                metrics=[],
                granularity="event_time",
                from_dttm=datetime(2026, 1, 15),
                to_dttm=datetime(2026, 2, 1),
            )
        )
    assert str(excinfo.value) == (
        "'event_time' can't be combined with the other selected fields. "
        "Remove it, or choose fields the semantic view relates."
    )


def test_time_range_on_a_column_the_metrics_cannot_reach_says_what_to_change() -> None:
    category: Dimension = Dimension("category", "category", pa.string())
    view: GrainView = GrainView(time_dimension())
    view.catalog = {category, time_dimension()}
    view.contextual = {category}
    with pytest.raises(resolution.UnrelatedFieldsError) as excinfo:
        map_query_object(
            ValidatedQueryObject(
                datasource=datasource(view),
                columns=["category"],
                metrics=[],
                granularity="event_time",
                from_dttm=datetime(2026, 1, 15),
                to_dttm=datetime(2026, 2, 1),
            )
        )
    assert excinfo.value.code == "UNRELATED_FIELDS"
    assert str(excinfo.value) == (
        "The time range on 'event_time' can't be combined with the selected "
        "metrics and dimensions. Remove the time range, use a different time "
        "column, or choose fields that share 'event_time'."
    )


def test_time_range_on_a_column_the_view_lacks_is_not_reported_as_unrelated() -> None:
    """Only a field the view has can be "unrelated" to the others."""
    category: Dimension = Dimension("category", "category", pa.string())
    view: GrainView = GrainView(time_dimension())
    view.catalog = {category, time_dimension()}
    view.contextual = {category}
    with pytest.raises(QueryObjectValidationError) as excinfo:
        map_query_object(
            ValidatedQueryObject(
                datasource=datasource(view),
                columns=["category"],
                metrics=[],
                granularity="missing",
                from_dttm=datetime(2026, 1, 15),
                to_dttm=datetime(2026, 2, 1),
            )
        )
    assert not isinstance(excinfo.value, resolution.UnrelatedFieldsError)
    assert str(excinfo.value) == "The time column is not supported in this query."


def test_unknown_dimension_is_not_reported_as_unrelated() -> None:
    """A name the catalog lacks is a different problem from an unreachable one."""
    with pytest.raises(QueryObjectValidationError, match="'missing' is not supported"):
        map_query_object(
            ValidatedQueryObject(
                datasource=datasource(_unrelated_view()),
                columns=["category", "missing"],
                metrics=["revenue"],
            )
        )


def test_context_narrowed_grain_names_the_remaining_grains() -> None:
    """A grain the metrics can't answer lists the grains they can."""
    dimension: Dimension = time_dimension()
    view: GrainView = GrainView(dimension)
    view.contextual = {replace(dimension, grains=frozenset({Grains.MONTH}))}
    with pytest.raises(resolution.GrainSelectionError) as excinfo:
        map_query_object(
            ValidatedQueryObject(
                datasource=datasource(view),
                columns=["event_time"],
                metrics=[],
                extras={"time_grain_sqla": "P1D"},
            )
        )
    assert str(excinfo.value) == (
        "The time grain P1D (Day) isn't available for 'event_time'. "
        "Choose one of: P1M (Month)."
    )


@pytest.mark.parametrize("grain", ["1969-12-28T00:00:00Z/P1W", "", "nonsense"])
def test_unparseable_filter_grain_never_falls_back_to_native(grain: str) -> None:
    view: GrainView = GrainView(time_dimension())
    query: ValidatedQueryObject = ValidatedQueryObject(
        datasource=datasource(view),
        columns=["event_time"],
        metrics=[],
        filters=[
            {"col": "event_time", "op": "==", "val": "2026-01-01", "grain": grain}
        ],
    )
    with pytest.raises(QueryObjectValidationError, match="grain"):
        map_query_object(query)


def test_aggregate_only_query_does_not_call_remote_compatibility() -> None:
    view: GrainView = GrainView(time_dimension())
    query: ValidatedQueryObject = ValidatedQueryObject(
        datasource=datasource(view),
        columns=[],
        metrics=[],
    )
    map_query_object(query)
    assert view.calls == 0


def test_query_selection_uses_provider_catalog_grain_instance() -> None:
    catalog_grain: Grain = Grain("Provider calendar month", "P1M")
    dimension: Dimension = replace(time_dimension(), grains=frozenset({catalog_grain}))
    selected: DimensionSelection = resolution.select_dimension(dimension, Grains.MONTH)
    assert selected.grain is catalog_grain


@pytest.mark.parametrize("omitted", [Grains.DAY, GrainDefault.REJECT])
def test_mcp_explicit_native_survives_query_mapping(
    omitted: Grain | GrainDefault,
) -> None:
    from superset.charts.schemas import ChartDataExtrasSchema
    from superset.mcp_service.semantic_layer.schemas import GetTableRequest
    from superset.mcp_service.semantic_layer.tool.get_table import _build_query_dict

    dimension: Dimension = replace(time_dimension(), omitted_grain=omitted)
    request: GetTableRequest = GetTableRequest(
        view_id=1, dimensions=["event_time"], dimension_grains={"event_time": None}
    )
    query: dict[str, Any] = _build_query_dict(request, None)
    query["extras"] = ChartDataExtrasSchema().load(query.get("extras", {}))
    mapped: SemanticQuery = map_query_object(
        ValidatedQueryObject(datasource=datasource(GrainView(dimension)), **query)
    )[0]
    assert mapped.dimensions == [DimensionSelection(dimension, None)]


def test_explore_cleared_grain_keeps_omitted_default() -> None:
    dimension: Dimension = replace(time_dimension(), omitted_grain=Grains.DAY)
    mapped: SemanticQuery = map_query_object(
        ValidatedQueryObject(
            datasource=datasource(GrainView(dimension)),
            columns=[
                {
                    "label": "event_time",
                    "sqlExpression": "event_time",
                    "isColumnReference": True,
                    "columnType": "BASE_AXIS",
                    "timeGrain": None,
                }
            ],
            metrics=[],
        )
    )[0]
    assert mapped.dimensions == [DimensionSelection(dimension, Grains.DAY)]


@pytest.mark.parametrize(
    "explicit",
    [
        None,
        [],
        {"missing": None},
        {"event_time": 3},
        {"event_time": ""},
        {"event_time": "nonsense"},
    ],
)
def test_invalid_explicit_dimension_grains_never_fall_back(explicit: object) -> None:
    with pytest.raises(QueryObjectValidationError, match="grain"):
        map_query_object(
            ValidatedQueryObject(
                datasource=datasource(GrainView(time_dimension())),
                columns=["event_time"],
                metrics=[],
                extras={"dimension_grains": explicit},
            )
        )


def test_explicit_dimension_grains_validate_contextual_native_support() -> None:
    dimension: Dimension = time_dimension()
    view: GrainView = GrainView(dimension)
    view.contextual = {
        replace(
            dimension,
            allows_default_grain=False,
            omitted_grain=Grains.DAY,
            ungrained_filter=Grains.DAY,
        )
    }
    with pytest.raises(
        QueryObjectValidationError,
        match=re.escape(
            "'event_time' needs a time grain in this query. "
            "Choose one of: P1D (Day), P1M (Month)."
        ),
    ):
        map_query_object(
            ValidatedQueryObject(
                datasource=datasource(view),
                columns=["event_time"],
                metrics=[],
                extras={"dimension_grains": {"event_time": None}},
            )
        )
