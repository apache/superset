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
from collections import UserDict
from datetime import datetime, timezone
from typing import Any
from unittest.mock import Mock

import pytest
from freezegun import freeze_time
from pytest import fixture  # noqa: PT013

from superset.common.query_object_factory import QueryObjectFactory
from tests.common.query_context_generator import QueryContextGenerator


def create_app_config() -> dict[str, Any]:
    return {
        "ROW_LIMIT": 5000,
        "DEFAULT_RELATIVE_START_TIME": "today",
        "DEFAULT_RELATIVE_END_TIME": "today",
        "SAMPLES_ROW_LIMIT": 1000,
        "SQL_MAX_ROW": 100000,
    }


@fixture
def app_config() -> dict[str, Any]:
    return create_app_config().copy()


@fixture
def connector_registry() -> Mock:
    mock = Mock(spec=["get_datasource"])
    mock.get_datasource().verbose_map = {"sum__num": "SUM", "unused": "UNUSED"}
    return mock


def apply_max_row_limit(
    limit: int,
    server_pagination: bool | None = None,
) -> int:
    max_limit = (
        create_app_config()["TABLE_VIZ_MAX_ROW_SERVER"]
        if server_pagination
        else create_app_config()["SQL_MAX_ROW"]
    )
    if limit != 0:
        return min(max_limit, limit)
    return max_limit


@fixture
def query_object_factory(
    app_config: dict[str, Any],
    connector_registry: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> QueryObjectFactory:
    import superset.common.query_object_factory as mod

    monkeypatch.setattr(mod, "apply_max_row_limit", apply_max_row_limit)
    return QueryObjectFactory(app_config, connector_registry)


@fixture
def raw_query_context() -> dict[str, Any]:
    return QueryContextGenerator().generate("birth_names")


@fixture
def metric_label_raw_query_context() -> dict[str, Any]:
    return QueryContextGenerator().generate("birth_names:metric_labels")


@pytest.mark.parametrize(("operator", "value"), [("IN", "Alice"), ("==", ["Alice"])])
@pytest.mark.parametrize("flag", [False, True])
def test_direct_factory_strips_private_discovery_flags_without_mutating_inputs(
    query_object_factory: QueryObjectFactory,
    raw_query_context: dict[str, Any],
    operator: str,
    value: Any,
    flag: bool,
) -> None:
    """Schema-bypassing saved queries retain ordinary coercion and cache semantics."""
    raw_query = raw_query_context["queries"][0]
    predicate = {"col": "name", "op": operator, "val": value, "is_literal": flag}
    extras = {"where": "name IS NOT NULL", "preserve_literal_values": flag}
    raw_query.update(filters=[predicate], extras=extras)
    query = query_object_factory.create(raw_query_context["result_type"], **raw_query)
    assert query.filter == [{"col": "name", "op": operator, "val": value}]
    assert query.extras == {"where": "name IS NOT NULL"}
    assert predicate["is_literal"] is flag
    assert extras["preserve_literal_values"] is flag
    raw_query.update(filters=query.filter, extras=query.extras)
    ordinary = query_object_factory.create(
        raw_query_context["result_type"], **raw_query
    )
    assert query.cache_key() == ordinary.cache_key()


@pytest.mark.parametrize("extras", [None, [], "", False, 0, {}])
def test_direct_factory_retains_empty_extras_compatibility(
    query_object_factory: QueryObjectFactory,
    raw_query_context: dict[str, Any],
    extras: Any,
) -> None:
    """Schema-bypassing saved contexts preserve existing falsy extras behavior."""
    raw_query = raw_query_context["queries"][0]
    raw_query["extras"] = extras
    query = query_object_factory.create(raw_query_context["result_type"], **raw_query)
    assert query.extras == {}
    raw_query["extras"] = {}
    ordinary = query_object_factory.create(
        raw_query_context["result_type"], **raw_query
    )
    assert query.cache_key() == ordinary.cache_key()


def test_direct_factory_preserves_unflagged_payload_identity(
    query_object_factory: QueryObjectFactory,
    raw_query_context: dict[str, Any],
) -> None:
    """Ordinary contexts share mutable predicates and extras with async cache_values."""
    raw_query = raw_query_context["queries"][0]
    query = query_object_factory.create(raw_query_context["result_type"], **raw_query)
    assert query.filter is raw_query["filters"]
    assert query.extras is raw_query["extras"]


def test_direct_factory_strips_only_flagged_mappings(
    query_object_factory: QueryObjectFactory,
    raw_query_context: dict[str, Any],
) -> None:
    """Private mappings are copied without severing ordinary predicate identity."""
    raw_query = raw_query_context["queries"][0]
    ordinary = {"col": "gender", "op": "==", "val": "boy"}
    flagged = UserDict(
        {"col": "name", "op": "IN", "val": ["Alice"], "is_literal": True}
    )
    extras = UserDict({"where": "name IS NOT NULL", "preserve_literal_values": True})
    raw_query.update(filters=[ordinary, flagged], extras=extras)
    query = query_object_factory.create(raw_query_context["result_type"], **raw_query)
    assert query.filter[0] is ordinary
    assert query.filter[1] == {"col": "name", "op": "IN", "val": ["Alice"]}
    assert query.extras == {"where": "name IS NOT NULL"}
    assert flagged["is_literal"] is True
    assert extras["preserve_literal_values"] is True


# 2026-07-02 00:30 UTC is still July 1, 19:30 in Chicago.
@freeze_time("2026-07-02T00:30:00Z")
def test_relative_range_resolves_on_the_dataset_clock(
    query_object_factory: QueryObjectFactory,
    raw_query_context: dict[str, Any],
) -> None:
    """A dataset timezone sets which day "Current day" is, not the server clock."""
    raw_query_object = raw_query_context["queries"][0]
    raw_query_object["time_range"] = "Current day"
    datasource = Mock()
    datasource.get_dataset_timezone.return_value = "America/Chicago"
    query_object = query_object_factory.create(
        raw_query_context["result_type"],
        datasource_model_instance=datasource,
        **raw_query_object,
    )
    assert (query_object.from_dttm, query_object.to_dttm) == (
        datetime(2026, 7, 1),
        datetime(2026, 7, 2),
    )


class TestQueryObjectFactory:
    def test_query_context_limit_and_offset_defaults(
        self,
        query_object_factory: QueryObjectFactory,
        raw_query_context: dict[str, Any],
    ):
        raw_query_object = raw_query_context["queries"][0]
        raw_query_object.pop("row_limit", None)
        raw_query_object.pop("row_offset", None)
        query_object = query_object_factory.create(
            raw_query_context["result_type"], **raw_query_object
        )
        assert query_object.row_limit == 5000
        assert query_object.row_offset == 0

        # An explicit null or zero row_limit also falls back to the default.
        for empty_limit in (None, 0):
            raw_query_object["row_limit"] = empty_limit
            query_object = query_object_factory.create(
                raw_query_context["result_type"], **raw_query_object
            )
            assert query_object.row_limit == 5000

    def test_query_context_limit(
        self,
        query_object_factory: QueryObjectFactory,
        raw_query_context: dict[str, Any],
    ):
        raw_query_object = raw_query_context["queries"][0]
        raw_query_object["row_limit"] = 100
        raw_query_object["row_offset"] = 200
        query_object = query_object_factory.create(
            raw_query_context["result_type"], **raw_query_object
        )

        assert query_object.row_limit == 100
        assert query_object.row_offset == 200

    def test_query_context_can_preserve_explicit_null_limit(
        self,
        query_object_factory: QueryObjectFactory,
        raw_query_context: dict[str, Any],
    ):
        raw_query_object = raw_query_context["queries"][0]
        raw_query_object["row_limit"] = None
        query_object = query_object_factory.create(
            raw_query_context["result_type"],
            preserve_null_row_limit=True,
            **raw_query_object,
        )

        assert query_object.row_limit is None

    def test_query_context_null_post_processing_op(
        self,
        query_object_factory: QueryObjectFactory,
        raw_query_context: dict[str, Any],
    ):
        raw_query_object = raw_query_context["queries"][0]
        raw_query_object["post_processing"] = [None]
        query_object = query_object_factory.create(
            raw_query_context["result_type"], **raw_query_object
        )
        assert query_object.post_processing == []

    def test_query_context_metric_names(
        self,
        query_object_factory: QueryObjectFactory,
        raw_query_context: dict[str, Any],
    ):
        raw_query_context["queries"][0]["metrics"] = [
            {"label": "sum__num"},
            {"label": "num_girls"},
            {"label": "num_boys"},
        ]
        raw_query_object = raw_query_context["queries"][0]
        query_object = query_object_factory.create(
            raw_query_context["result_type"],
            datasource=raw_query_context["datasource"],
            **raw_query_object,
        )
        assert query_object.metric_names == ["SUM", "num_girls", "num_boys"]

    def test_deprecated_groupby_renamed_to_columns(
        self,
        query_object_factory: QueryObjectFactory,
        raw_query_context: dict[str, Any],
    ):
        """groupby in stored query_context should be silently renamed to columns."""
        raw_query_object = raw_query_context["queries"][0]
        raw_query_object.pop("columns", None)
        raw_query_object["groupby"] = ["name", "gender"]
        query_object = query_object_factory.create(
            raw_query_context["result_type"], **raw_query_object
        )
        assert query_object.columns == ["name", "gender"]
        assert not hasattr(query_object, "groupby")

    def test_deprecated_groupby_does_not_overwrite_columns(
        self,
        query_object_factory: QueryObjectFactory,
        raw_query_context: dict[str, Any],
    ):
        """When both groupby and columns are present, columns takes precedence."""
        raw_query_object = raw_query_context["queries"][0]
        raw_query_object["columns"] = ["state"]
        raw_query_object["groupby"] = ["name", "gender"]
        query_object = query_object_factory.create(
            raw_query_context["result_type"], **raw_query_object
        )
        assert query_object.columns == ["state"]

    def test_deprecated_groupby_empty_list_is_ignored(
        self,
        query_object_factory: QueryObjectFactory,
        raw_query_context: dict[str, Any],
    ):
        """groupby=[] is falsy — popped but columns should default to []."""
        raw_query_object = raw_query_context["queries"][0]
        raw_query_object.pop("columns", None)
        raw_query_object["groupby"] = []
        query_object = query_object_factory.create(
            raw_query_context["result_type"], **raw_query_object
        )
        assert query_object.columns == []
        assert not hasattr(query_object, "groupby")

    def test_deprecated_granularity_sqla_renamed_to_granularity(
        self,
        query_object_factory: QueryObjectFactory,
        raw_query_context: dict[str, Any],
    ):
        """granularity_sqla in stored query_context should be renamed to granularity."""
        raw_query_object = raw_query_context["queries"][0]
        raw_query_object.pop("granularity", None)
        raw_query_object["granularity_sqla"] = "ds"
        query_object = query_object_factory.create(
            raw_query_context["result_type"], **raw_query_object
        )
        assert query_object.granularity == "ds"

    def test_deprecated_timeseries_limit_renamed_to_series_limit(
        self,
        query_object_factory: QueryObjectFactory,
        raw_query_context: dict[str, Any],
    ):
        """timeseries_limit should be renamed to series_limit."""
        raw_query_object = raw_query_context["queries"][0]
        raw_query_object.pop("series_limit", None)
        raw_query_object["timeseries_limit"] = 5
        query_object = query_object_factory.create(
            raw_query_context["result_type"], **raw_query_object
        )
        assert query_object.series_limit == 5

    def test_deprecated_timeseries_limit_zero_is_not_renamed(
        self,
        query_object_factory: QueryObjectFactory,
        raw_query_context: dict[str, Any],
    ):
        """timeseries_limit=0 is falsy — popped; series_limit defaults to 0."""
        raw_query_object = raw_query_context["queries"][0]
        raw_query_object.pop("series_limit", None)
        raw_query_object["timeseries_limit"] = 0
        query_object = query_object_factory.create(
            raw_query_context["result_type"], **raw_query_object
        )
        # 0 is falsy so it does not propagate — QueryObject default is also 0
        assert query_object.series_limit == 0

    def test_mixed_timezone_time_range_keeps_both_bounds(
        self,
        query_object_factory: QueryObjectFactory,
        raw_query_context: dict[str, Any],
    ) -> None:
        """
        A range mixing an offset-aware bound with an offset-naive one builds a
        query object, with each bound keeping the offset it was written with.
        """
        raw_query_object = raw_query_context["queries"][0]
        raw_query_object["time_range"] = "2024-01-01T00:00:00Z : 2024-01-02"
        query_object = query_object_factory.create(
            raw_query_context["result_type"], **raw_query_object
        )
        assert query_object.from_dttm == datetime(2024, 1, 1, tzinfo=timezone.utc)
        assert query_object.to_dttm == datetime(2024, 1, 2)


def test_time_range_targets_change_the_cache_key_of_a_time_comparison() -> None:
    """Which filters a range replaced decides the joined comparison columns."""
    from superset.common.query_object import QueryObject

    def keyed(targets: frozenset[str] | None, offsets: list[str]) -> str:
        query = QueryObject(time_offsets=offsets, metrics=["count"])
        query.time_range_targets = targets
        return query.cache_key()

    assert keyed(frozenset({"a"}), ["1 year ago"]) != keyed(
        frozenset({"b"}), ["1 year ago"]
    )
    # Without a comparison the targets leave the key as it was.
    assert keyed(frozenset({"a"}), []) == keyed(frozenset({"b"}), [])
