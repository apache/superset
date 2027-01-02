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
from contextlib import contextmanager
from datetime import datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import call, patch, PropertyMock

import pandas as pd
import pytest
import sqlalchemy as sa
from flask_appbuilder.security.sqla.models import User
from pandas import DataFrame
from pandas.errors import DataError
from pytest_mock import MockerFixture

from superset.common.query_object import QueryObject
from superset.connectors.sqla.models import (
    BaseDatasource,
    SqlaTable,
    SqlMetric,
    TableColumn,
)
from superset.exceptions import InvalidPostProcessingError, QueryObjectValidationError
from superset.models.core import Database
from superset.semantic_layers.models import SemanticView
from superset.superset_typing import Metric
from superset.utils import pandas_postprocessing
from superset.utils.core import FilterOperator, override_user
from superset.utils.pandas_postprocessing.density import estimate_density


@pytest.mark.parametrize("points", [None, 100, 500])
def test_boxplot_density_survives_query_object_dispatch(points: int | None) -> None:
    """Request options survive filtering and reach the real boxplot operation."""
    options: dict[str, object] = {
        "groupby": ["region"],
        "metrics": ["AVG(income)"],
        "whisker_type": "tukey",
    }
    if points is not None:
        options.update(density_points=points, density_bandwidth=1.3)
    query = QueryObject(
        row_limit=100,
        post_processing=[{"operation": "boxplot", "options": options.copy()}],
    )
    assert query.post_processing[0]["options"] == options
    result = query.exec_post_processing(
        pd.DataFrame(
            {
                "region": ["west", "east", "west", "east", "west"],
                "AVG(income)": [1.0, 10.0, 3.0, 10.0, 100.0],
            }
        )
    ).set_index("region")
    if points is None:
        assert "AVG(income)__density" not in result.columns
    else:
        assert (
            result.loc["west", "AVG(income)__density"]
            == estimate_density(
                [1.0, 3.0, 100.0],
                points,
                1.3,
            )["points"]
        )
        assert result.loc["east", "AVG(income)__density"] == [[10.0, 1.0]]
        assert not any(
            column.endswith(("__density_count", "__density_status"))
            for column in result.columns
        )


def test_query_object_validates_density_at_runtime() -> None:
    """The actual dispatch path rejects bad options without relying on a schema."""
    query = QueryObject(
        row_limit=100,
        post_processing=[
            {
                "operation": "boxplot",
                "options": {
                    "groupby": [],
                    "metrics": ["v"],
                    "whisker_type": "tukey",
                    "density_points": 100,
                    "density_bandwidth": 10,
                },
            }
        ],
    )
    with pytest.raises(InvalidPostProcessingError, match="density_bandwidth"):
        query.exec_post_processing(pd.DataFrame({"v": [1.0, 2.0, 3.0]}))


@contextmanager
def _as_builtin_op(name, func):
    """Register ``func`` as a built-in post-processing operation named ``name``.

    ``pandas_postprocessing.__all__`` is the authoritative list of built-in
    operations -- both dispatch and option-dropping key off it -- so a synthetic
    operation has to be listed there as well as set on the module.
    """
    with (
        patch.object(pandas_postprocessing, name, func, create=True),
        patch.object(
            pandas_postprocessing, "__all__", [*pandas_postprocessing.__all__, name]
        ),
    ):
        yield


def cache_impersonation_flag_side_effect(feature=None):
    return feature == "CACHE_IMPERSONATION"


def cache_query_by_user_flag_side_effect(feature=None):
    return feature == "CACHE_QUERY_BY_USER"


def test_default_query_object_to_dict():
    """
    Simple test to check default QueryObject values
    """
    query_object = QueryObject(row_limit=1)
    assert query_object.to_dict() == {
        "apply_fetch_values_predicate": False,
        "cache_timeout": None,
        "columns": [],
        "extras": {},
        "filter": [],
        "force_query": False,
        "from_dttm": None,
        "granularity": None,
        "group_others_when_limit_reached": False,
        "grouping_sets": [],
        "inner_from_dttm": None,
        "inner_to_dttm": None,
        "is_rowcount": False,
        "is_timeseries": False,
        "metrics": None,
        "order_desc": True,
        "orderby": [],
        "post_processing": [],
        "row_limit": 1,
        "row_offset": 0,
        "series_columns": [],
        "series_limit": 0,
        "series_limit_metric": None,
        "time_shift": None,
        "time_compare_full_range": False,
        "to_dttm": None,
    }


def test_validate_rejects_non_string_metric_label() -> None:
    """A metric with a non-string `label` must fail validation as a 4xx,
    not crash with a TypeError when labels are later deduplicated via `set()`.
    """
    query_object = QueryObject(
        metrics=[
            {
                "expressionType": "SQL",
                "label": {"not": "a string"},  # type: ignore[typeddict-item]
            }
        ],
        row_limit=1,
    )
    with pytest.raises(QueryObjectValidationError):
        query_object.validate()


def test_validate_falls_back_when_label_is_non_string() -> None:
    """A non-string `label` is ignored in favour of the string fallback
    (`sqlExpression`), so the request succeeds with a usable label.
    """
    query_object = QueryObject(
        metrics=[
            {
                "expressionType": "SQL",
                "sqlExpression": "COUNT(*)",
                "label": {"not": "a string"},  # type: ignore[typeddict-item]
            }
        ],
        columns=[
            {
                "label": {"not": "a string"},  # type: ignore[typeddict-item]
                "sqlExpression": "source",
            }
        ],
        row_limit=1,
    )
    query_object.validate()
    assert query_object.metric_names == ["COUNT(*)"]
    assert query_object.column_names == ["source"]


@pytest.mark.parametrize("clause", ["where", "having"])
def test_semantic_view_rejects_custom_sql_extras(clause: str) -> None:
    """Unsupported SQL clauses fail before semantic provider access."""
    view: SemanticView = SemanticView(name="Orders")
    provider_access: PropertyMock = PropertyMock(
        side_effect=AssertionError("provider accessed before SQL extras validation")
    )
    query: QueryObject = QueryObject(datasource=view, extras={clause: "amount > 10"})

    with patch.object(SemanticView, "implementation", provider_access):
        with pytest.raises(
            QueryObjectValidationError, match="SQL WHERE/HAVING.*semantic views"
        ):
            query.validate()
    provider_access.assert_not_called()


def test_exec_post_processing_rejects_unsupported_operation():
    """
    An unknown operation reports itself in the error message rather than failing
    to interpolate it.
    """
    query_object = QueryObject(
        row_limit=1,
        post_processing=[{"operation": "no_such_operation"}],
    )

    with pytest.raises(InvalidPostProcessingError) as excinfo:
        query_object.exec_post_processing(pd.DataFrame({"y": [1.0]}))

    assert "no_such_operation" in excinfo.value.message


def test_exec_post_processing_requires_an_operation():
    query_object = QueryObject(row_limit=1, post_processing=[{"options": {}}])

    with pytest.raises(InvalidPostProcessingError):
        query_object.exec_post_processing(pd.DataFrame({"y": [1.0]}))


def test_exec_post_processing_resample_fills_time_range():
    """
    `fill_time_range` is resolved into the boundaries of the queried time range
    so the resampled series covers the whole period.
    """
    query_object = QueryObject(
        row_limit=1,
        post_processing=[
            {
                "operation": "resample",
                "options": {
                    "method": "asfreq",
                    "rule": "1D",
                    "fill_value": 0,
                    "fill_time_range": True,
                },
            }
        ],
        from_dttm=datetime(2019, 1, 1),
        to_dttm=datetime(2019, 1, 5),
    )
    # ``fill_time_range`` is not a ``resample()`` kwarg; it must survive
    # ``_drop_unsupported_options`` so ``exec_post_processing`` can resolve it.
    assert query_object.post_processing[0]["options"].get("fill_time_range") is True

    df = pd.DataFrame(
        index=pd.to_datetime(["2019-01-03"]),
        data={"y": [1.0]},
    )

    assert query_object.exec_post_processing(df).index.equals(
        pd.date_range("2019-01-01", "2019-01-04", freq="1D")
    )


def test_exec_post_processing_resample_ignores_client_time_bounds():
    """
    Client-supplied bounds must not override the resolved query window.
    """
    query_object = QueryObject(
        row_limit=1,
        post_processing=[
            {
                "operation": "resample",
                "options": {
                    "method": "asfreq",
                    "rule": "1D",
                    "fill_value": 0,
                    "fill_time_range": True,
                    "time_range_start": datetime(2010, 1, 1),
                    "time_range_end": datetime(2030, 1, 1),
                },
            }
        ],
        from_dttm=datetime(2019, 1, 1),
        to_dttm=datetime(2019, 1, 5),
    )
    df = pd.DataFrame(
        index=pd.to_datetime(["2019-01-03"]),
        data={"y": [1.0]},
    )

    assert query_object.exec_post_processing(df).index.equals(
        pd.date_range("2019-01-01", "2019-01-04", freq="1D")
    )


def test_exec_post_processing_resample_without_fill_time_range():
    """
    Without the flag the result stays bound to the extremes of the data.
    """
    query_object = QueryObject(
        row_limit=1,
        post_processing=[
            {
                "operation": "resample",
                "options": {"method": "asfreq", "rule": "1D", "fill_value": 0},
            }
        ],
        from_dttm=datetime(2019, 1, 1),
        to_dttm=datetime(2019, 1, 5),
    )
    df = pd.DataFrame(
        index=pd.to_datetime(["2019-01-03"]),
        data={"y": [1.0]},
    )

    assert query_object.exec_post_processing(df).index.equals(
        pd.to_datetime(["2019-01-03"])
    )


def test_exec_post_processing_resample_drops_legacy_fill_range_option():
    """
    Regression test: a chart's stored
    `query_context` can carry `fill_range`, an option name that was never a
    `resample()` kwarg (the shipped flag is `fill_time_range`, resolved by
    `QueryObject` into `time_range_start`/`time_range_end` before the pandas
    call). Replaying such a query_context used to raise
    `TypeError: resample() got an unexpected keyword argument 'fill_range'`
    on every read (chart data endpoint, alerts/reports, thumbnails, CSV
    export). `_drop_unsupported_options` must drop it like any other option
    the operation does not accept, instead of letting it reach pandas.
    """
    query_object = QueryObject(
        row_limit=1,
        post_processing=[
            {
                "operation": "resample",
                "options": {
                    "method": "asfreq",
                    "rule": "1D",
                    "fill_value": 0,
                    "fill_range": True,
                },
            }
        ],
        from_dttm=datetime(2019, 1, 1),
        to_dttm=datetime(2019, 1, 5),
    )
    # the unsupported option must not survive into the stored post_processing
    assert "fill_range" not in query_object.post_processing[0]["options"]

    df = pd.DataFrame(
        index=pd.to_datetime(["2019-01-03"]),
        data={"y": [1.0]},
    )

    # must not raise TypeError, and since `fill_range` is not `fill_time_range`,
    # the result stays bound to the extremes of the data (no time-range padding)
    assert query_object.exec_post_processing(df).index.equals(
        pd.to_datetime(["2019-01-03"])
    )


def test_exec_post_processing_tree_rows_date_vs_timestamp_columns() -> None:
    """
    `QueryObject` distinguishes plain DATE columns from TIMESTAMP columns
    using datasource metadata even when values are strings or midnight timestamps.
    """
    datasource = SqlaTable(
        table_name="events",
        database=Database(sqlalchemy_uri="sqlite://"),
        columns=[
            TableColumn(column_name="d", type="DATE", is_dttm=True),
            TableColumn(column_name="ts", type="TIMESTAMP", is_dttm=True),
        ],
    )
    bounds = [["2026-11-08T00:00:00-05:00", "2026-11-09T00:00:00-05:00"]]

    df_date = pd.DataFrame(
        {
            "parent": ["p1", "p1"],
            "step": ["nov8", "nov9"],
            "d": ["2026-11-08", "2026-11-09"],
        }
    )
    date_levels = [
        {"id_column": "parent", "columns": ["parent"]},
        {"id_column": "step", "columns": ["step", "d"], "time_column": "d"},
    ]
    date_query = QueryObject(
        datasource=datasource,
        row_limit=100,
        post_processing=[
            {
                "operation": "tree_rows",
                "options": {"levels": date_levels, "bounds": bounds},
            }
        ],
    )
    assert date_query.exec_post_processing(df_date)["step"].tolist() == ["nov8"]
    # Resolved metadata stays ephemeral so cache keys / stored options stay clean.
    assert "is_date" not in date_query.post_processing[0]["options"]["levels"][1]

    # Midnight timestamp values on a TIMESTAMP column still follow UTC instants.
    df_ts = pd.DataFrame(
        {
            "parent": ["p1", "p1"],
            "step": ["nov8_midnight", "nov9_midnight"],
            "ts": ["2026-11-08 00:00:00", "2026-11-09 00:00:00"],
        }
    )
    ts_levels = [
        {"id_column": "parent", "columns": ["parent"]},
        {"id_column": "step", "columns": ["step", "ts"], "time_column": "ts"},
    ]
    ts_query = QueryObject(
        datasource=datasource,
        row_limit=100,
        post_processing=[
            {
                "operation": "tree_rows",
                "options": {"levels": ts_levels, "bounds": bounds},
            }
        ],
    )
    assert ts_query.exec_post_processing(df_ts)["step"].tolist() == ["nov9_midnight"]


def test_exec_post_processing_tree_rows_rejects_non_string_time_column() -> None:
    """Non-string ``time_column`` fails in ``_exec_operation`` as bad request."""
    datasource = SqlaTable(
        table_name="events",
        database=Database(sqlalchemy_uri="sqlite://"),
        columns=[TableColumn(column_name="d", type="DATE", is_dttm=True)],
    )
    df = pd.DataFrame(
        {
            "parent": ["p1"],
            "step": ["nov8"],
            "d": ["2026-11-08"],
        }
    )
    query = QueryObject(
        datasource=datasource,
        row_limit=100,
        post_processing=[
            {
                "operation": "tree_rows",
                "options": {
                    "levels": [
                        {"id_column": "parent", "columns": ["parent"]},
                        {
                            "id_column": "step",
                            "columns": ["step", "d"],
                            "time_column": ["d"],
                        },
                    ],
                },
            }
        ],
    )

    with pytest.raises(InvalidPostProcessingError):
        query.exec_post_processing(df)


def test_cache_key_consistent_for_query_object():
    """
    When the same query is object is used, the
    cache key will be the same
    """
    query_object = QueryObject(row_limit=1)
    cache_key = query_object.cache_key()
    assert query_object.cache_key() == cache_key


def test_cache_key_changes_for_new_query_object_different_params():
    """
    When a new query object is created with different params,
    the cache key will be different
    """
    query_object1 = QueryObject(row_limit=1)
    cache_key1 = query_object1.cache_key()
    query_object2 = QueryObject(row_limit=2)
    assert query_object2.cache_key() != cache_key1


def test_cache_key_stable_regardless_of_extra_cache_keys_order():
    """
    Regression for #34543: the cache key must not depend on the order of
    ``extra_cache_keys``.

    ``SqlaTable.get_extra_cache_keys`` (superset/connectors/sqla/models.py)
    returns ``list(set(extra_cache_keys))``. Python's string hashing is
    randomized per-process (``PYTHONHASHSEED``), so the same set of values
    can iterate in a different order in the Celery worker process (which
    writes the query results to cache) than in the web process (which
    re-derives the cache key to read them back). Because ``hash_from_dict``
    only sorts dict keys and not list values, two ``extra_cache_keys`` lists
    with identical Jinja ``url_param()`` values but different order hash to
    different cache keys, causing async chart-data lookups to 422 with
    "Error loading data from cache" whenever more than one url_param is
    referenced (a single-element list has only one possible order, which is
    why the bug is only visible with multiple parameters).
    """
    query_object1 = QueryObject(row_limit=1)
    query_object2 = QueryObject(row_limit=1)
    same_values_different_order = ["CAR_IDS=1,2,3", "CHASSIS_IDS=100,200"]
    cache_key1 = query_object1.cache_key(extra_cache_keys=same_values_different_order)
    cache_key2 = query_object2.cache_key(
        extra_cache_keys=list(reversed(same_values_different_order))
    )
    assert cache_key1 == cache_key2


def test_cache_key_stable_for_mixed_type_extra_cache_keys():
    """
    ``extra_cache_keys`` values are typed as ``Hashable``, so a mix of
    strings and non-strings that stringify identically (e.g. ``1`` and
    ``"1"``) can appear together. Sorting on a bare ``str()`` value treats
    those as equal keys, so Python's stable sort would fall back to
    whatever order they arrived in from ``list(set(...))`` -- which is not
    deterministic across processes. The sort key must also account for
    type so ordering doesn't silently regress to that non-determinism.
    """
    query_object1 = QueryObject(row_limit=1)
    query_object2 = QueryObject(row_limit=1)
    mixed_values = ["CAR_IDS=1,2,3", 1, "1", None]
    cache_key1 = query_object1.cache_key(extra_cache_keys=mixed_values)
    cache_key2 = query_object2.cache_key(extra_cache_keys=list(reversed(mixed_values)))
    assert cache_key1 == cache_key2


def test_cache_key_sensitive_to_orderby_order():
    """
    Negative control for the ``extra_cache_keys`` fix above: unlike that
    field, ``orderby`` is order-significant (it determines sort direction
    of the executed SQL), so the cache key must still change when the
    order of its entries changes. This guards against a fix that
    canonicalizes list values generically instead of targeting
    ``extra_cache_keys`` specifically.
    """
    metric_a: Metric = "count"
    metric_b: Metric = "sum__value"
    query_object1 = QueryObject(
        row_limit=1, orderby=[(metric_a, True), (metric_b, False)]
    )
    query_object2 = QueryObject(
        row_limit=1, orderby=[(metric_b, False), (metric_a, True)]
    )
    assert query_object1.cache_key() != query_object2.cache_key()


def _template_processing_on(mocker: MockerFixture) -> None:
    mocker.patch(
        "superset.connectors.sqla.models.is_feature_enabled",
        side_effect=lambda flag: flag == "ENABLE_TEMPLATE_PROCESSING",
    )
    mocker.patch(
        "superset.connectors.sqla.models.security_manager.get_rls_filters",
        return_value=[],
    )


def _table(
    sql: str | None = None,
    columns: list[TableColumn] | None = None,
    metrics: list[SqlMetric] | None = None,
) -> SqlaTable:
    return SqlaTable(
        table_name="sales",
        sql=sql,
        columns=columns or [],
        metrics=metrics or [],
        database=Database(database_name="db", sqlalchemy_uri="sqlite://"),
    )


def _filtered_query_object(
    datasource: Any, op: str, val: Any, **kwargs: Any
) -> QueryObject:
    return QueryObject(
        datasource=datasource,
        row_limit=1,
        filters=[{"col": "country", "op": op, "val": val}],
        **kwargs,
    )


@pytest.mark.parametrize("op", ["IN", "NOT IN", "in", "not in"])
def test_cache_key_ignores_in_filter_value_order(
    mocker: MockerFixture, op: str
) -> None:
    """
    IN / NOT IN are set membership, so ``IN [a, b]`` and ``IN [b, a]`` return
    the same rows and must share a cache entry.
    """
    _template_processing_on(mocker)
    table = _table()
    picked_first = _filtered_query_object(table, op, ["US", "KR", "3"])
    picked_last = _filtered_query_object(table, op, ["3", "KR", "US"])
    assert picked_first.cache_key() == picked_last.cache_key()


def test_cache_key_keeps_in_filter_value_order_without_datasource() -> None:
    """Without a datasource the templates cannot be checked, so keep the order."""
    picked_first = _filtered_query_object(None, "IN", ["US", "KR"])
    picked_last = _filtered_query_object(None, "IN", ["KR", "US"])
    assert picked_first.cache_key() != picked_last.cache_key()


def test_cache_key_ignores_in_filter_value_order_when_templating_off(
    mocker: MockerFixture,
) -> None:
    """Templates are not rendered, so a Jinja-looking dataset reads nothing."""
    mocker.patch(
        "superset.connectors.sqla.models.is_feature_enabled", return_value=False
    )
    table = _table("SELECT * FROM t WHERE c = '{{ filter_values('country')[0] }}'")
    picked_first = _filtered_query_object(table, "IN", ["US", "KR"])
    picked_last = _filtered_query_object(table, "IN", ["KR", "US"])
    assert picked_first.cache_key() == picked_last.cache_key()


def test_cache_key_differs_for_different_in_filter_values(
    mocker: MockerFixture,
) -> None:
    _template_processing_on(mocker)
    table = _table()
    assert (
        _filtered_query_object(table, "IN", ["US", "KR"]).cache_key()
        != _filtered_query_object(table, "IN", ["US", "JP"]).cache_key()
    )
    assert (
        _filtered_query_object(table, "IN", ["US", "KR"]).cache_key()
        != _filtered_query_object(table, "NOT IN", ["US", "KR"]).cache_key()
    )


def test_cache_key_keeps_value_order_for_other_operators(
    mocker: MockerFixture,
) -> None:
    """Only set membership is normalized; any other operator keeps its order."""
    _template_processing_on(mocker)
    table = _table()
    assert (
        _filtered_query_object(table, "TEMPORAL_RANGE", ["a", "b"]).cache_key()
        != _filtered_query_object(table, "TEMPORAL_RANGE", ["b", "a"]).cache_key()
    )


def test_cache_key_skips_guard_for_already_sorted_in_filter(
    mocker: MockerFixture,
) -> None:
    """A list already in sorted order has nothing to normalize."""
    _template_processing_on(mocker)
    spy = mocker.spy(SqlaTable, "get_templatable_statements")
    _filtered_query_object(_table("SELECT '{{ 1 }}'"), "IN", ["KR", "US"]).cache_key()
    assert spy.call_count == 0


def test_base_datasource_keeps_in_filter_value_order() -> None:
    """A datasource that does not override the guard keeps the order."""
    assert BaseDatasource().filter_value_order_may_matter({}) is True


def test_cache_key_leaves_scalar_in_filter_value_as_is(
    mocker: MockerFixture,
) -> None:
    """A scalar ``val`` is not a list to sort, so the guard is not even asked."""
    _template_processing_on(mocker)
    spy = mocker.spy(SqlaTable, "get_templatable_statements")
    plain = _filtered_query_object(_table(), "IN", "US").cache_key()
    templated = _filtered_query_object(_table("SELECT '{{ 1 }}'"), "IN", "US")
    assert templated.cache_key() == plain
    assert spy.call_count == 0


@pytest.mark.parametrize(
    "picked_first, picked_last",
    [
        ([True, False], [False, True]),
        ([3, 1, 2], [2, 3, 1]),
        ([1.5, 0.5], [0.5, 1.5]),
        (
            [datetime(2020, 1, 1), datetime(2019, 1, 1)],
            [datetime(2019, 1, 1), datetime(2020, 1, 1)],
        ),
        (["日本", "한국"], ["한국", "日本"]),
    ],
)
def test_cache_key_ignores_in_filter_value_order_for_any_value_type(
    mocker: MockerFixture, picked_first: list[Any], picked_last: list[Any]
) -> None:
    _template_processing_on(mocker)
    table = _table()
    assert (
        _filtered_query_object(table, "IN", picked_first).cache_key()
        == _filtered_query_object(table, "IN", picked_last).cache_key()
    )


@pytest.mark.parametrize(
    "picked_first, picked_last",
    [
        ([1, 1.5], [1.5, 1]),
        ([None, "a"], ["a", None]),
        # 1 == 1.0 == True, so the types must be compared, not the values.
        ([1, True], [True, 1]),
        ([1, 1.0, "1"], ["1", 1.0, 1]),
        # The first string picks String or Unicode, which differ on SQL Server.
        (["a", "日本"], ["日本", "a"]),
    ],
)
def test_cache_key_keeps_in_filter_value_order_for_mixed_value_types(
    mocker: MockerFixture, picked_first: list[Any], picked_last: list[Any]
) -> None:
    """
    SQLAlchemy types an IN bind from its first value, so a list that mixes
    types can render different SQL in each order. Keep such lists as they are.
    """
    _template_processing_on(mocker)
    table = _table()
    assert (
        _filtered_query_object(table, "IN", picked_first).cache_key()
        != _filtered_query_object(table, "IN", picked_last).cache_key()
    )


def test_mixed_int_float_in_list_renders_differently_by_order() -> None:
    """The reason mixed lists keep their order: the literal SQL differs."""

    def render(values: list[Any]) -> str:
        clause = sa.column("country", sa.String).in_(values)
        return str(clause.compile(compile_kwargs={"literal_binds": True}))

    assert render([1, 1.5]) != render([1.5, 1])


def test_ascii_and_non_ascii_in_list_renders_differently_by_order() -> None:
    """On SQL Server only a first non-ASCII string gives every value ``N'...'``."""
    from sqlalchemy.dialects import mssql

    def render(values: list[str]) -> str:
        clause = sa.literal_column("c").in_(values)
        return str(
            clause.compile(
                dialect=mssql.dialect(), compile_kwargs={"literal_binds": True}
            )
        )

    assert render(["a", "日本"]) == "c IN ('a', '日本')"
    assert render(["日本", "a"]) == "c IN (N'日本', N'a')"


def test_cache_key_keeps_in_filter_value_order_with_time_offsets(
    mocker: MockerFixture,
) -> None:
    """Comparison queries can render other expressions and share this entry."""
    _template_processing_on(mocker)
    table = _table()
    picked_first = _filtered_query_object(
        table, "IN", ["US", "KR"], time_offsets=["1 year ago"]
    )
    picked_last = _filtered_query_object(
        table, "IN", ["KR", "US"], time_offsets=["1 year ago"]
    )
    assert picked_first.cache_key() != picked_last.cache_key()


def test_cache_key_ignores_in_filter_value_order_for_enum_operator(
    mocker: MockerFixture,
) -> None:
    _template_processing_on(mocker)
    table = _table()
    assert (
        _filtered_query_object(table, FilterOperator.IN, ["US", "KR"]).cache_key()
        == _filtered_query_object(table, FilterOperator.IN, ["KR", "US"]).cache_key()
    )


def test_cache_key_normalizes_every_in_filter(mocker: MockerFixture) -> None:
    _template_processing_on(mocker)
    table = _table()

    def query_object(first: Any, second: Any) -> QueryObject:
        return QueryObject(
            datasource=table,
            row_limit=1,
            filters=[
                {"col": "country", "op": "IN", "val": first},
                {"col": "city", "op": "IN", "val": second},
            ],
        )

    assert (
        query_object(["KR", "US"], ["Seoul", "Austin"]).cache_key()
        == query_object(["US", "KR"], ["Austin", "Seoul"]).cache_key()
    )


@pytest.mark.parametrize(
    "sql, kwargs",
    [
        # Dataset SQL reading the first picked value.
        ("SELECT '{{ filter_values('country')[0] }}' AS c", {}),
        # The ``filter`` context variable, no macro name at all.
        ("SELECT '{{ filter[0]['val'][0] }}' AS c", {}),
        # Jinja in the query's own custom SQL, not the dataset.
        (None, {"extras": {"where": "c = '{{ get_filters('country')[0].val[0] }}'"}}),
        (
            None,
            {
                "metrics": [
                    {
                        "expressionType": "SQL",
                        "sqlExpression": "MAX('{% for v in filter_values('c') %}"
                        "{{ v }}{% endfor %}')",
                        "label": "m",
                    }
                ]
            },
        ),
    ],
)
def test_cache_key_keeps_in_filter_value_order_when_jinja_may_read_it(
    mocker: MockerFixture, sql: str | None, kwargs: dict[str, Any]
) -> None:
    """
    A template can read the value order (``filter_values('x')[0]``), so two
    orders may render different SQL and must not share a cache entry.
    """
    _template_processing_on(mocker)
    table = _table(sql)
    picked_first = _filtered_query_object(table, "IN", ["US", "KR"], **kwargs)
    picked_last = _filtered_query_object(table, "IN", ["KR", "US"], **kwargs)
    assert picked_first.cache_key() != picked_last.cache_key()


def test_cache_key_keeps_in_filter_value_order_when_calculated_column_reads_it(
    mocker: MockerFixture,
) -> None:
    """The filter column is a calculated column whose expression has Jinja."""
    _template_processing_on(mocker)
    table = _table(
        columns=[
            TableColumn(
                column_name="country",
                expression="CASE WHEN '{{ filter_values('country')[0] }}' = 'US' "
                "THEN 1 END",
            )
        ]
    )
    assert (
        _filtered_query_object(table, "IN", ["US", "KR"]).cache_key()
        != _filtered_query_object(table, "IN", ["KR", "US"]).cache_key()
    )


def test_cache_key_keeps_in_filter_value_order_when_saved_metric_reads_it(
    mocker: MockerFixture,
) -> None:
    _template_processing_on(mocker)
    table = _table(
        metrics=[
            SqlMetric(
                metric_name="first_country",
                expression="MAX('{{ filter_values('country')[0] }}')",
            )
        ]
    )
    assert (
        _filtered_query_object(
            table, "IN", ["US", "KR"], metrics=["first_country"]
        ).cache_key()
        != _filtered_query_object(
            table, "IN", ["KR", "US"], metrics=["first_country"]
        ).cache_key()
    )


def test_cache_key_keeps_in_filter_value_order_when_rls_clause_reads_it(
    mocker: MockerFixture,
) -> None:
    _template_processing_on(mocker)
    mocker.patch(
        "superset.connectors.sqla.models.security_manager.get_rls_filters",
        return_value=[
            SimpleNamespace(clause="c = '{{ filter_values('country')[0] }}'")
        ],
    )
    table = _table()
    assert (
        _filtered_query_object(table, "IN", ["US", "KR"]).cache_key()
        != _filtered_query_object(table, "IN", ["KR", "US"]).cache_key()
    )


@pytest.mark.parametrize("source_type", ["line", "table"])
def test_cache_key_keeps_in_filter_value_order_with_chart_annotation_layer(
    mocker: MockerFixture, source_type: str
) -> None:
    """
    A chart-backed annotation layer runs its source chart inside this request,
    where ``filter_values()`` reads this request's form data, and its records
    are cached on this entry, so its template may read the order.
    """
    _template_processing_on(mocker)
    table = _table()
    layers = [
        {
            "annotationType": "EVENT",
            "sourceType": source_type,
            "name": "events",
            "value": 42,
        }
    ]
    assert (
        _filtered_query_object(
            table, "IN", ["US", "KR"], annotation_layers=layers
        ).cache_key()
        != _filtered_query_object(
            table, "IN", ["KR", "US"], annotation_layers=layers
        ).cache_key()
    )


def test_cache_key_keeps_in_filter_value_order_when_guard_fails(
    mocker: MockerFixture,
) -> None:
    _template_processing_on(mocker)
    mocker.patch.object(
        SqlaTable, "get_templatable_statements", side_effect=RuntimeError("boom")
    )
    table = _table()
    assert (
        _filtered_query_object(table, "IN", ["US", "KR"]).cache_key()
        != _filtered_query_object(table, "IN", ["KR", "US"]).cache_key()
    )


def test_cache_key_keeps_in_filter_value_order_for_custom_template_processor(
    mocker: MockerFixture,
) -> None:
    """A custom processor may read the filters through its own syntax."""
    _template_processing_on(mocker)
    mocker.patch(
        "superset.connectors.sqla.models.get_template_processors",
        return_value={"sqlite": object},
    )
    table = _table("SELECT '$FIRST_COUNTRY()' AS c")
    picked_first = _filtered_query_object(table, "IN", ["US", "KR"])
    picked_last = _filtered_query_object(table, "IN", ["KR", "US"])
    assert picked_first.cache_key() != picked_last.cache_key()


def test_cache_key_keeps_in_filter_value_order_for_unknown_datasource() -> None:
    """A datasource that cannot tell whether it templates keeps the order."""
    datasource = SimpleNamespace(uid="1__unknown", database=None)
    picked_first = _filtered_query_object(datasource, "IN", ["US", "KR"])
    picked_last = _filtered_query_object(datasource, "IN", ["KR", "US"])
    assert picked_first.cache_key() != picked_last.cache_key()


def test_cache_key_does_not_reorder_executed_filter(mocker: MockerFixture) -> None:
    _template_processing_on(mocker)
    query_object = _filtered_query_object(_table(), "IN", ["US", "KR"])
    query_object.cache_key()
    assert query_object.filter == [{"col": "country", "op": "IN", "val": ["US", "KR"]}]
    assert query_object.to_dict()["filter"][0]["val"] == ["US", "KR"]


def test_cache_key_changes_for_new_query_object_same_params():
    """
    When a new query object is created with the same params,
    the cache key will be the same
    """
    query_object1 = QueryObject(row_limit=1)
    cache_key1 = query_object1.cache_key()
    query_object2 = QueryObject(row_limit=1)
    assert query_object2.cache_key() == cache_key1


def test_force_query_does_not_change_result_cache_identity() -> None:
    regular: QueryObject = QueryObject(row_limit=1, force_query=False)
    forced: QueryObject = QueryObject(row_limit=1, force_query=True)

    assert regular.force_query is False
    assert forced.force_query is True
    assert forced.cache_key() == regular.cache_key()


def test_force_identity_regression_kills_faulty_identity_policy() -> None:
    class FaultyForceIdentityQueryObject(QueryObject):
        def cache_key(self, **extra: object) -> str:
            return f"{super().cache_key(**extra)}:{self.force_query}"

    regular: FaultyForceIdentityQueryObject = FaultyForceIdentityQueryObject(
        row_limit=1,
        force_query=False,
    )
    forced: FaultyForceIdentityQueryObject = FaultyForceIdentityQueryObject(
        row_limit=1,
        force_query=True,
    )

    with pytest.raises(AssertionError):
        assert forced.cache_key() == regular.cache_key()


@patch("superset.utils.cache_keys.feature_flag_manager")
def test_cache_key_cache_query_by_user_on_no_datasource(feature_flag_mock):
    """
    When CACHE_QUERY_BY_USER flag is on and there is no datasource,
    cache key will be the same
    """

    def feature_flag_side_effect(feature=None):
        if feature == "CACHE_QUERY_BY_USER":
            return True

    feature_flag_mock.is_feature_enabled.side_effect = feature_flag_side_effect
    query_object = QueryObject(row_limit=1)
    cache_key = query_object.cache_key()
    assert query_object.cache_key() == cache_key


@patch("superset.utils.cache_keys.feature_flag_manager")
@patch("superset.common.query_object.logger")
def test_cache_key_cache_query_by_user_on_no_user(logger_mock, feature_flag_mock):
    """
    When CACHE_QUERY_BY_USER flag is on and there is no user,
    cache key will be the same
    """
    # Configure logger to enable DEBUG level for isEnabledFor check
    logger_mock.isEnabledFor.return_value = True

    datasource = SqlaTable(
        table_name="test_table",
        columns=[],
        metrics=[],
        main_dttm_col=None,
        database=Database(database_name="my_database", sqlalchemy_uri="sqlite://"),
    )

    feature_flag_mock.is_feature_enabled.side_effect = (
        cache_query_by_user_flag_side_effect
    )
    query_object = QueryObject(row_limit=1, datasource=datasource)
    cache_key = query_object.cache_key()
    assert query_object.cache_key() == cache_key
    # Should have cache key generation log
    logger_mock.debug.assert_called()


@patch("superset.utils.cache_keys.feature_flag_manager")
@patch("superset.utils.cache_keys.logger")
def test_cache_key_cache_query_by_user_on_with_user(logger_mock, feature_flag_mock):
    """
    When the same user is requesting a cache key with CACHE_QUERY_BY_USER
    flag on, the key will be the same
    """
    datasource = SqlaTable(
        table_name="test_table",
        columns=[],
        metrics=[],
        main_dttm_col=None,
        database=Database(database_name="my_database", sqlalchemy_uri="sqlite://"),
    )

    feature_flag_mock.is_feature_enabled.side_effect = (
        cache_query_by_user_flag_side_effect
    )
    query_object = QueryObject(row_limit=1, datasource=datasource)

    with override_user(User(username="test_user")):
        cache_key1 = query_object.cache_key()
        assert query_object.cache_key() == cache_key1

    # Should have impersonation log emitted by the cache_keys helper
    logger_mock.debug.assert_has_calls(
        [
            call("Adding impersonation key to cache dict: %s", "test_user"),
        ],
        any_order=True,
    )


@patch("superset.utils.cache_keys.feature_flag_manager")
@patch("superset.utils.cache_keys.logger")
def test_cache_key_cache_query_by_user_on_with_different_user(
    logger_mock, feature_flag_mock
):
    """
    When two different users are requesting a cache key with CACHE_QUERY_BY_USER
    flag on, the key will be different
    """
    datasource = SqlaTable(
        table_name="test_table",
        columns=[],
        metrics=[],
        main_dttm_col=None,
        database=Database(database_name="my_database", sqlalchemy_uri="sqlite://"),
    )

    feature_flag_mock.is_feature_enabled.side_effect = (
        cache_query_by_user_flag_side_effect
    )
    query_object = QueryObject(row_limit=1, datasource=datasource)

    with override_user(User(username="test_user1")):
        cache_key1 = query_object.cache_key()

    with override_user(User(username="test_user2")):
        cache_key2 = query_object.cache_key()

    assert cache_key1 != cache_key2

    # Should have impersonation logs emitted by the cache_keys helper
    logger_mock.debug.assert_has_calls(
        [
            call("Adding impersonation key to cache dict: %s", "test_user1"),
            call("Adding impersonation key to cache dict: %s", "test_user2"),
        ],
        any_order=True,
    )


@patch("superset.utils.cache_keys.feature_flag_manager")
@patch("superset.common.query_object.logger")
def test_cache_key_cache_impersonation_on_no_user(logger_mock, feature_flag_mock):
    """
    When CACHE_IMPERSONATION flag is on and there is no user,
    cache key will be the same
    """
    # Configure logger to enable DEBUG level for isEnabledFor check
    logger_mock.isEnabledFor.return_value = True

    datasource = SqlaTable(
        table_name="test_table",
        columns=[],
        metrics=[],
        main_dttm_col=None,
        database=Database(database_name="my_database", sqlalchemy_uri="sqlite://"),
    )

    feature_flag_mock.is_feature_enabled.side_effect = (
        cache_impersonation_flag_side_effect
    )
    query_object = QueryObject(row_limit=1, datasource=datasource)
    cache_key = query_object.cache_key()
    assert query_object.cache_key() == cache_key
    # Should have cache key generation log
    logger_mock.debug.assert_called()


@patch("superset.utils.cache_keys.feature_flag_manager")
@patch("superset.common.query_object.logger")
def test_cache_key_cache_impersonation_on_with_user(logger_mock, feature_flag_mock):
    """
    When the same user is requesting a cache key with CACHE_IMPERSONATION
    flag on, but the cache_impersonation is not enabled on the database,
    the key will be the same and no impersonation logging should occur
    """
    # Configure logger to enable DEBUG level for isEnabledFor check
    logger_mock.isEnabledFor.return_value = True

    datasource = SqlaTable(
        table_name="test_table",
        columns=[],
        metrics=[],
        main_dttm_col=None,
        database=Database(database_name="my_database", sqlalchemy_uri="sqlite://"),
    )

    feature_flag_mock.is_feature_enabled.side_effect = (
        cache_impersonation_flag_side_effect
    )
    query_object = QueryObject(row_limit=1, datasource=datasource)

    with override_user(User(username="test_user")):
        cache_key1 = query_object.cache_key()
        assert query_object.cache_key() == cache_key1

    # Should have cache key generation log
    logger_mock.debug.assert_called()
    # But no impersonation key should be added without database impersonation enabled
    impersonation_calls = [
        call
        for call in logger_mock.debug.call_args_list
        if "Adding impersonation key" in str(call)
    ]
    assert len(impersonation_calls) == 0


@patch("superset.utils.cache_keys.feature_flag_manager")
@patch("superset.common.query_object.logger")
def test_cache_key_cache_impersonation_on_with_different_user(
    logger_mock, feature_flag_mock
):
    """
    When two different users are requesting a cache key with CACHE_IMPERSONATION
    flag on, but the cache_impersonation is not enabled on the database,
    the keys will be the same
    """
    # Configure logger to enable DEBUG level for isEnabledFor check
    logger_mock.isEnabledFor.return_value = True

    datasource = SqlaTable(
        table_name="test_table",
        columns=[],
        metrics=[],
        main_dttm_col=None,
        database=Database(database_name="my_database", sqlalchemy_uri="sqlite://"),
    )

    feature_flag_mock.is_feature_enabled.side_effect = (
        cache_impersonation_flag_side_effect
    )
    query_object = QueryObject(row_limit=1, datasource=datasource)

    with override_user(User(username="test_user1")):
        cache_key1 = query_object.cache_key()

    with override_user(User(username="test_user2")):
        cache_key2 = query_object.cache_key()

    assert cache_key1 == cache_key2

    # Should have cache key generation log
    logger_mock.debug.assert_called()
    # But no impersonation key should be added without database impersonation enabled
    impersonation_calls = [
        call
        for call in logger_mock.debug.call_args_list
        if "Adding impersonation key" in str(call)
    ]
    assert len(impersonation_calls) == 0


@patch("superset.utils.cache_keys.feature_flag_manager")
@patch("superset.utils.cache_keys.logger")
def test_cache_key_cache_impersonation_on_with_different_user_and_db_impersonation(
    logger_mock,
    feature_flag_mock,
):
    """
    When two different users are requesting a cache key with CACHE_IMPERSONATION
    flag on, and cache_impersonation is enabled on the database,
    the keys will be different
    """
    datasource = SqlaTable(
        table_name="test_table",
        columns=[],
        metrics=[],
        main_dttm_col=None,
        database=Database(
            database_name="my_database",
            sqlalchemy_uri="sqlite://",
            impersonate_user=True,
        ),
    )

    feature_flag_mock.is_feature_enabled.side_effect = (
        cache_impersonation_flag_side_effect
    )
    query_object = QueryObject(row_limit=1, datasource=datasource)

    with override_user(User(username="test_user1")):
        cache_key1 = query_object.cache_key()

    with override_user(User(username="test_user2")):
        cache_key2 = query_object.cache_key()

    assert cache_key1 != cache_key2

    # Should have impersonation logs emitted by the cache_keys helper
    logger_mock.debug.assert_has_calls(
        [
            call("Adding impersonation key to cache dict: %s", "test_user1"),
            call("Adding impersonation key to cache dict: %s", "test_user2"),
        ],
        any_order=True,
    )


def _double_value(df: pd.DataFrame, column: str) -> pd.DataFrame:
    """Custom op that doubles a numeric column — used in tests only."""
    df = df.copy()
    df[column] = df[column] * 2
    return df


def test_exec_post_processing_extra_ops(app_context: None) -> None:
    """EXTRA_PANDAS_POSTPROCESSING_OPS are applied and mutate the dataframe."""
    df = pd.DataFrame({"value": [1, 2, 3]})
    query_object = QueryObject(
        row_limit=10,
        post_processing=[
            {"operation": "_double_value", "options": {"column": "value"}}
        ],
    )

    with patch.dict(
        "superset.common.query_object.current_app.config",
        {"EXTRA_PANDAS_POSTPROCESSING_OPS": [_double_value]},
    ):
        result = query_object.exec_post_processing(df)

    assert list(result["value"]) == [2, 4, 6]


def test_exec_post_processing_unknown_op_raises(app_context: None) -> None:
    """An operation not in builtins or EXTRA_PANDAS_POSTPROCESSING_OPS raises."""
    df = pd.DataFrame({"value": [1, 2, 3]})
    query_object = QueryObject(
        row_limit=10,
        post_processing=[{"operation": "nonexistent_op"}],
    )

    with patch.dict(
        "superset.common.query_object.current_app.config",
        {"EXTRA_PANDAS_POSTPROCESSING_OPS": []},
    ):
        with pytest.raises(InvalidPostProcessingError) as excinfo:
            query_object.exec_post_processing(df)

    # The message names the offending operation. Guards the `%(operation)s`
    # placeholder against regressing to a keyword the format string ignores.
    assert "nonexistent_op" in str(excinfo.value)


def _raise_value_error(df: DataFrame) -> DataFrame:
    """A custom operation that fails from its own internals."""
    raise ValueError("a fault inside the operator's own code")


@pytest.mark.parametrize(
    "operation,options,expected",
    [
        pytest.param(
            "diff",
            {"columns": {"y": "y"}, "periods": "not-an-int"},
            "periods must be an integer",
            id="diff-periods",
        ),
        pytest.param(
            "rolling",
            {"rolling_type": "sum", "columns": {"y": "y"}, "window": "not-an-int"},
            "window must be an integer",
            id="rolling-window",
        ),
    ],
)
def test_exec_post_processing_reports_a_malformed_option_as_a_bad_request(
    operation: str, options: dict[str, Any], expected: str
) -> None:
    """
    A malformed option is a bad request, whatever pandas raises for it.

    ``ChartDataPostProcessingOperationSchema.options`` is an untyped
    ``fields.Dict``, so no option is validated before it reaches pandas. Left
    unwrapped these reach ``app.errorhandler(Exception)``, which answers 500.
    """
    query_object = QueryObject(
        row_limit=10,
        post_processing=[{"operation": operation, "options": options}],
    )

    with pytest.raises(InvalidPostProcessingError) as excinfo:
        query_object.exec_post_processing(DataFrame({"y": [1.0, 2.0, 3.0]}))

    assert expected in str(excinfo.value)
    assert f"`{operation}`" in str(excinfo.value)


def test_exec_post_processing_names_a_column_the_result_does_not_have() -> None:
    """
    A KeyError from a built-in operation names a column the options asked for.

    ``str(KeyError)`` is only the repr'd key, which on its own reads as a bare
    quoted string, so the message says what the key was.
    """
    query_object = QueryObject(
        row_limit=10,
        post_processing=[
            {"operation": "rank", "options": {"metric": "does_not_exist"}}
        ],
    )

    with pytest.raises(InvalidPostProcessingError) as excinfo:
        query_object.exec_post_processing(DataFrame({"y": [1.0, 2.0, 3.0]}))

    assert "does_not_exist" in str(excinfo.value)
    assert "not in the query result" in str(excinfo.value)
    assert "`rank`" in str(excinfo.value)


@pytest.mark.parametrize(
    "raised",
    [
        pytest.param(
            AttributeError("'str' object has no attribute 'items'"), id="attr"
        ),
        pytest.param(DataError("No numeric types to aggregate"), id="data"),
        pytest.param(TypeError("unsupported operand type(s)"), id="type"),
    ],
)
def test_exec_post_processing_wraps_the_remaining_pandas_errors(
    raised: Exception,
) -> None:
    """The other types pandas raises for a bad option are bad requests too."""
    query_object = QueryObject(
        row_limit=10,
        post_processing=[{"operation": "rank", "options": {"metric": "y"}}],
    )

    with (
        patch.object(pandas_postprocessing, "rank", side_effect=raised),
        pytest.raises(InvalidPostProcessingError) as excinfo,
    ):
        query_object.exec_post_processing(DataFrame({"y": [1.0]}))

    assert str(raised) in str(excinfo.value)


def test_exec_post_processing_leaves_a_custom_operation_fault_unwrapped(
    app_context: None,
) -> None:
    """
    A failure inside a custom operation is a server fault, not a bad request.

    An operation registered through ``EXTRA_PANDAS_POSTPROCESSING_OPS`` is the
    operator's own code, which this module cannot reason about, so its
    exceptions are left for the error handler rather than reported as the
    caller's mistake.
    """
    query_object = QueryObject(
        row_limit=10,
        post_processing=[{"operation": "_raise_value_error"}],
    )

    with (
        patch.dict(
            "superset.common.query_object.current_app.config",
            {"EXTRA_PANDAS_POSTPROCESSING_OPS": [_raise_value_error]},
        ),
        pytest.raises(ValueError, match="operator's own code") as excinfo,
    ):
        query_object.exec_post_processing(DataFrame({"y": [1.0]}))

    assert not isinstance(excinfo.value, InvalidPostProcessingError)


def test_exec_post_processing_leaves_a_missing_dependency_unwrapped() -> None:
    """
    A missing optional dependency is a deployment matter, not a bad request.

    ``rolling`` with a ``win_type`` needs scipy, which is optional, so the
    ImportError pandas raises for it is deliberately not reported as 400.
    """
    query_object = QueryObject(
        row_limit=10,
        post_processing=[{"operation": "rank", "options": {"metric": "y"}}],
    )

    with (
        patch.object(
            pandas_postprocessing, "rank", side_effect=ImportError("no scipy")
        ),
        pytest.raises(ImportError, match="no scipy"),
    ):
        query_object.exec_post_processing(DataFrame({"y": [1.0]}))


@pytest.mark.parametrize(
    "shadow_name",
    ["build_extra_ops_map", "utils", "geography", "Any", "Callable", "annotations"],
)
def test_exec_post_processing_extra_op_not_shadowed_by_module_internal(
    app_context: None, shadow_name: str
) -> None:
    """A custom op named after a module internal still dispatches to the custom op.

    Only the names in ``pandas_postprocessing.__all__`` are built-in operations.
    The module additionally exposes helpers, imported submodules and typing
    aliases, none of which are callable as post-processing operations, so
    dispatch must not treat them as built-ins.
    """

    def custom_op(df: pd.DataFrame, column: str) -> pd.DataFrame:
        df = df.copy()
        df[column] = df[column] * 2
        return df

    custom_op.__name__ = shadow_name

    # Pin the premise: reachable on the module, but not a real operation.
    assert hasattr(pandas_postprocessing, shadow_name)
    assert shadow_name not in pandas_postprocessing.__all__

    df = pd.DataFrame({"value": [1, 2, 3]})
    query_object = QueryObject(
        row_limit=10,
        post_processing=[{"operation": shadow_name, "options": {"column": "value"}}],
    )

    with patch.dict(
        "superset.common.query_object.current_app.config",
        {"EXTRA_PANDAS_POSTPROCESSING_OPS": [custom_op]},
    ):
        result = query_object.exec_post_processing(df)

    assert list(result["value"]) == [2, 4, 6]


def test_exec_post_processing_builtin_wins_over_extra_op(app_context: None) -> None:
    """A custom op sharing a built-in name never fires; the built-in is used."""

    def sort(df: pd.DataFrame, **options: object) -> pd.DataFrame:
        raise AssertionError("custom op must not shadow a built-in operation")

    df = pd.DataFrame({"value": [3, 1, 2]})
    query_object = QueryObject(
        row_limit=10,
        post_processing=[{"operation": "sort", "options": {"by": ["value"]}}],
    )

    with patch.dict(
        "superset.common.query_object.current_app.config",
        {"EXTRA_PANDAS_POSTPROCESSING_OPS": [sort]},
    ):
        result = query_object.exec_post_processing(df)

    # The built-in sort ran, not the raising custom op.
    assert list(result["value"]) == [1, 2, 3]


def test_exec_post_processing_missing_operation():
    """
    A post processing entry without an `operation` key is a validation error.
    """
    query_object = QueryObject(row_limit=1, post_processing=[{"options": {}}])

    with pytest.raises(InvalidPostProcessingError):
        query_object.exec_post_processing(DataFrame({"y": [1, 2, 3]}))


def test_post_processing_drops_unsupported_options():
    """
    An option that the operation no longer accepts is dropped, not passed on.

    A chart saved by an older version of Superset stores `flatten_columns` in
    the options of its `pivot` operation. `pivot` lost that parameter when
    flattening became its own operation, so replaying the stored query_context
    raised `TypeError: pivot() got an unexpected keyword argument
    'flatten_columns'`.
    """
    query_object = QueryObject(
        row_limit=1,
        post_processing=[
            {
                "operation": "pivot",
                "options": {
                    "index": ["__timestamp"],
                    "columns": ["genre"],
                    "aggregates": {"count": {"operator": "mean"}},
                    "drop_missing_columns": False,
                    "flatten_columns": True,
                    "reset_index": True,
                },
            }
        ],
    )

    options = query_object.post_processing[0]["options"]
    assert "flatten_columns" not in options
    assert "reset_index" not in options
    assert options["drop_missing_columns"] is False
    assert options["index"] == ["__timestamp"]


def test_post_processing_keeps_supported_options():
    """Options the operation accepts are left alone."""
    post_processing = [
        {
            "operation": "pivot",
            "options": {"index": ["__timestamp"], "aggregates": {}},
        }
    ]
    query_object = QueryObject(row_limit=1, post_processing=post_processing)

    assert query_object.post_processing == post_processing


def test_post_processing_keeps_unknown_operation():
    """
    An unknown operation is kept, so that `exec_post_processing` can report it
    as an `InvalidPostProcessingError` rather than being silently dropped here.
    """
    query_object = QueryObject(
        row_limit=1,
        post_processing=[{"operation": "does_not_exist", "options": {"a": 1}}, None],
    )

    assert query_object.post_processing == [
        {"operation": "does_not_exist", "options": {"a": 1}}
    ]


def test_post_processing_drops_the_dataframe_parameter():
    """
    The DataFrame parameter is not an option.

    `exec_post_processing` calls `operation(df, **options)`, so an option named
    after the first parameter would raise `TypeError: pivot() got multiple
    values for argument 'df'`.
    """
    query_object = QueryObject(
        row_limit=1,
        post_processing=[
            {
                "operation": "pivot",
                "options": {"df": "malformed", "index": ["a"], "aggregates": {}},
            }
        ],
    )

    options = query_object.post_processing[0]["options"]
    assert "df" not in options
    assert options["index"] == ["a"]


def test_post_processing_keeps_options_of_a_variadic_operation():
    """An operation that accepts `**kwargs` accepts every option."""

    def variadic(df, **kwargs):
        return df

    post_processing = [{"operation": "variadic", "options": {"anything": 1}}]
    with _as_builtin_op("variadic", variadic):
        query_object = QueryObject(row_limit=1, post_processing=post_processing)

    assert query_object.post_processing == post_processing


def test_post_processing_drops_a_variadic_positional_option():
    """
    A `*args` parameter cannot be filled by a keyword argument.

    `exec_post_processing` calls the operation as `operation(df, **options)`,
    so an option named after a `*args` parameter would raise `TypeError:
    variadic_positional() got an unexpected keyword argument 'args'` even
    though the name appears in the signature.
    """

    def variadic_positional(df, *args, index=None):  # pylint: disable=unused-argument
        return df

    with _as_builtin_op("variadic_positional", variadic_positional):
        query_object = QueryObject(
            row_limit=1,
            post_processing=[
                {
                    "operation": "variadic_positional",
                    "options": {"args": [1], "index": ["a"]},
                }
            ],
        )

    options = query_object.post_processing[0]["options"]
    assert "args" not in options
    assert options["index"] == ["a"]


def test_post_processing_keeps_an_entry_without_an_operation():
    """
    An entry that names no operation is kept, so that `exec_post_processing`
    reports it as an `InvalidPostProcessingError`.
    """
    post_processing = [{"options": {"a": 1}}]
    query_object = QueryObject(row_limit=1, post_processing=post_processing)

    assert query_object.post_processing == post_processing


@pytest.mark.parametrize("operation", ["escape_separator", "unescape_separator"])
def test_exec_post_processing_rejects_string_helpers(
    app_context: None, operation: str
) -> None:
    """`escape_separator`/`unescape_separator` are str -> str helpers used by
    `flatten`, not DataFrame post-processing operations, and must not be
    reachable as a `post_processing` operation name."""
    df = pd.DataFrame({"value": [1, 2, 3]})
    query_object = QueryObject(
        row_limit=10,
        post_processing=[{"operation": operation, "options": {}}],
    )

    with pytest.raises(InvalidPostProcessingError):
        query_object.exec_post_processing(df)


def test_cache_key_distinguishes_bounds_without_time_range():
    """
    Regression for the datasource query endpoint: a caller that passes a range
    only as a ``TEMPORAL_RANGE`` filter has no ``time_range``, and
    ``QueryContextFactory._apply_granularity`` removes that filter once
    ``granularity`` names its column. The resolved bounds are then the only
    thing telling one range from another, so they have to reach the key --
    otherwise every range collides and the second request is served the first
    range's rows.
    """
    query_object1 = QueryObject(
        from_dttm=datetime(1965, 1, 1), to_dttm=datetime(1968, 1, 1)
    )
    query_object2 = QueryObject(
        from_dttm=datetime(1966, 1, 1), to_dttm=datetime(1967, 1, 1)
    )

    assert query_object1.cache_key() != query_object2.cache_key()


def test_cache_key_ignores_bounds_when_time_range_is_set():
    """
    ``time_range`` stands in for the bounds, so they stay out of the key: a
    relative range such as "Last week" keeps one key as its bounds advance.
    """
    query_object1 = QueryObject(time_range="Last week", from_dttm=datetime(1965, 1, 1))
    query_object2 = QueryObject(time_range="Last week", from_dttm=datetime(1970, 1, 1))

    assert query_object1.cache_key() == query_object2.cache_key()
