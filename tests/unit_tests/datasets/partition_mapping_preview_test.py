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
"""
The partition mapping preview endpoint.

This route fires a real warehouse query from a text input in the dataset
editor, so the order of its guards is the point: parse and denylist checks run
*before* anything reaches the engine, which is what keeps a half-typed
expression from costing a query at all.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from flask import Flask
from sqlalchemy.orm.session import Session

from superset import db

PROBE = "superset.connectors.sqla.partition_mapping.evaluate_transform"

# These tests are about the preview, not the engine gate, so every engine they
# point the dataset at opts in to partition filter mapping.
pytestmark = pytest.mark.usefixtures("every_engine_supports_partition_filter_mapping")


@pytest.fixture(autouse=True)
def enable_partition_filter_mapping(app: Flask) -> Any:
    app.config["DEFAULT_FEATURE_FLAGS"]["PARTITION_FILTER_MAPPING"] = True
    yield
    del app.config["DEFAULT_FEATURE_FLAGS"]["PARTITION_FILTER_MAPPING"]


@pytest.fixture(autouse=True)
def real_cache(app: Flask) -> Any:
    """
    The test app runs a null cache, which would make the rate limiter a no-op.
    """
    from flask_caching import Cache

    from superset.extensions import cache_manager

    cache = Cache(config={"CACHE_TYPE": "SimpleCache", "CACHE_DEFAULT_TIMEOUT": 300})
    cache.init_app(app)
    original = cache_manager._cache  # noqa: SLF001
    cache_manager._cache = cache  # noqa: SLF001
    yield
    cache_manager._cache = original  # noqa: SLF001


@pytest.fixture(autouse=True)
def allow_editorship(mocker: Any) -> Any:
    """
    The route gates on per-object editorship on top of ``@protect()``. The unit
    test app has no real roles, so grant it here rather than in every test.
    """
    mocker.patch(
        "superset.datasets.api.security_manager.raise_for_editorship",
    )


@pytest.fixture
def dataset(session: Session) -> Any:
    from superset.connectors.sqla.models import SqlaTable, TableColumn
    from superset.models.core import Database

    SqlaTable.metadata.create_all(db.session.get_bind())
    database = Database(database_name="my_db", sqlalchemy_uri="sqlite://")
    table = SqlaTable(
        table_name="web_events",
        database=database,
        main_dttm_col="event_time",
        columns=[
            TableColumn(column_name="event_time", is_dttm=True, type="TIMESTAMP"),
            TableColumn(column_name="dt_epoch", type="BIGINT"),
            # A second, text-typed partition key. A transform that answers with
            # text cannot be previewed against `dt_epoch` -- the predicate it
            # would emit is `dt_epoch = 'us'`, which the database refuses, and
            # `probed_value_type_error` says so before the preview can call it
            # valid. Tests whose transform answers with text point here.
            TableColumn(column_name="region_key", type="VARCHAR"),
            # And a temporal one, for a transform that answers with a date or a
            # timestamp. `region_key` will not do: the type gate holds a text
            # key to text results, because not every engine accepts anything
            # else in a text comparison and one of them compares it as never
            # equal rather than refusing it.
            TableColumn(column_name="part_ts", type="TIMESTAMP"),
            # A text *mapped* column. A temporal one will not stand in for it:
            # a sample that is not an ISO instant declines on a column the
            # engine compares more coarsely than the value carries, which is
            # the right answer there and noise in a test about anything else.
            TableColumn(column_name="country", type="VARCHAR"),
        ],
    )
    table.partition_column = "dt_epoch"
    db.session.add(table)
    db.session.flush()
    return table


def test_preview_returns_the_emitted_predicate(
    client: Any, full_api_access: None, dataset: Any
) -> None:
    with patch(PROBE, return_value=[1768435200]):
        response = client.post(
            f"/api/v1/dataset/{dataset.id}/partition_mapping/preview/",
            json={
                "mapped_column": "event_time",
                "value_transform": "unix_timestamp(:value)",
                "sample_values": ["2026-01-15 00:00:00"],
            },
        )

    assert response.status_code == 200
    assert response.json["result"] == {
        "data_validation": {"status": "not_checked"},
        "valid": True,
        "sample_input": "event_time = '2026-01-15 00:00:00'",
        "emitted_predicate": "dt_epoch = 1768435200 OR dt_epoch IS NULL",
    }


def test_preview_mirrors_a_range_when_the_transform_is_monotonic(
    client: Any, full_api_access: None, dataset: Any
) -> None:
    """
    The case the whole feature exists for: an Explore time range bound.
    """
    with patch(PROBE, return_value=[1768435200]):
        response = client.post(
            f"/api/v1/dataset/{dataset.id}/partition_mapping/preview/",
            json={
                "mapped_column": "event_time",
                "value_transform": "unix_timestamp(:value)",
                "sample_values": ["2026-01-15 00:00:00"],
                "operator": ">=",
                "is_monotonic": True,
            },
        )

    assert response.json["result"] == {
        "data_validation": {"status": "not_checked"},
        "valid": True,
        "sample_input": "event_time >= '2026-01-15 00:00:00'",
        "emitted_predicate": "dt_epoch >= 1768435200 OR dt_epoch IS NULL",
    }


def test_preview_shows_a_strict_bound_mirroring_non_strictly(
    client: Any, full_api_access: None, dataset: Any
) -> None:
    """
    The preview and the query path agree only because both go through
    `build_mirrored_predicates`. A preview rendering `<` while the chart emitted
    `<=` would be the editor claiming something the SQL does not do.

    `sample_input` describes the owner's filter and `emitted_predicate` the
    mirror, so the two carrying different operators is the behaviour under test
    rather than a defect.
    """
    with patch(PROBE, return_value=[1768435200]):
        response = client.post(
            f"/api/v1/dataset/{dataset.id}/partition_mapping/preview/",
            json={
                "mapped_column": "event_time",
                "value_transform": "unix_timestamp(:value)",
                "sample_values": ["2026-01-15 00:00:00"],
                "operator": "<",
                "is_monotonic": True,
            },
        )

    assert response.json["result"] == {
        "data_validation": {"status": "not_checked"},
        "valid": True,
        "sample_input": "event_time < '2026-01-15 00:00:00'",
        "emitted_predicate": "dt_epoch <= 1768435200 OR dt_epoch IS NULL",
    }


def test_preview_refuses_a_range_when_the_transform_is_not_monotonic(
    client: Any, full_api_access: None, dataset: Any
) -> None:
    """
    Refusing here rather than showing a predicate is the point: the query path
    would not mirror this filter either, and a preview that implied otherwise
    would be the one thing worse than no preview.
    """
    with patch(PROBE, side_effect=AssertionError("probe must not run")):
        response = client.post(
            f"/api/v1/dataset/{dataset.id}/partition_mapping/preview/",
            json={
                "mapped_column": "event_time",
                "value_transform": "unix_timestamp(:value)",
                "sample_values": ["2026-01-15 00:00:00"],
                "operator": ">=",
                "is_monotonic": False,
            },
        )

    result = response.json["result"]
    assert result["valid"] is False
    assert "keeps date order" in result["error"]


def test_preview_names_the_comparison_when_text_equality_cannot_mirror(
    client: Any, full_api_access: None, dataset: Any
) -> None:
    """
    On an engine whose string comparison is not byte-exact, `=` and `IN` on a
    text column are withdrawn whatever the owner declares about ordering. The
    reason has to say so, or it sends them to a checkbox that changes nothing.
    """
    with patch.object(
        dataset.database.db_engine_spec, "binary_string_comparison", False
    ):
        with patch(PROBE, side_effect=AssertionError("probe must not run")):
            response = client.post(
                f"/api/v1/dataset/{dataset.id}/partition_mapping/preview/",
                json={
                    "mapped_column": "country",
                    "partition_column": "region_key",
                    "value_transform": "lower(:value)",
                    "sample_values": ["US"],
                    "operator": "IN",
                    "is_monotonic": True,
                },
            )

    result = response.json["result"]
    assert result["valid"] is False
    assert result["reason"] == "operator"
    assert "keeps date order" not in result["error"]
    assert "text column" in result["error"]


def test_preview_mirrors_in_element_wise(
    client: Any, full_api_access: None, dataset: Any
) -> None:
    """
    Wireframe 1h: a non-temporal mapping previews as an `IN`, not as a `>=`
    against the first value.
    """
    with patch(PROBE, return_value=["us", "ca"]):
        response = client.post(
            f"/api/v1/dataset/{dataset.id}/partition_mapping/preview/",
            json={
                "mapped_column": "country",
                "partition_column": "region_key",
                "value_transform": "lower(:value)",
                "sample_values": ["US", "CA"],
                "operator": "IN",
            },
        )

    assert response.json["result"] == {
        "data_validation": {"status": "not_checked"},
        "valid": True,
        "sample_input": "country IN ('US', 'CA')",
        "emitted_predicate": "region_key IN ('us', 'ca') OR region_key IS NULL",
    }


def test_preview_rejects_an_operator_that_can_never_mirror(
    client: Any, full_api_access: None, dataset: Any
) -> None:
    response = client.post(
        f"/api/v1/dataset/{dataset.id}/partition_mapping/preview/",
        json={
            "mapped_column": "event_time",
            "value_transform": "unix_timestamp(:value)",
            "sample_values": ["2026-01-15 00:00:00"],
            "operator": "NOT IN",
        },
    )

    assert response.status_code == 400


@pytest.mark.parametrize(
    "transform",
    [
        "unix_timestamp(:value",
        "extract(epoch from cast(:value as timestamp)",
        "lower(:value), 'x'",
    ],
)
def test_preview_reports_a_parse_error_without_touching_the_engine(
    transform: str, client: Any, full_api_access: None, dataset: Any
) -> None:
    """
    Validate first, probe second. A half-typed transform is by definition
    unparseable, which is most of the traffic a debounced text input produces.
    """
    with patch(PROBE, side_effect=AssertionError("probe must not run")):
        response = client.post(
            f"/api/v1/dataset/{dataset.id}/partition_mapping/preview/",
            json={
                "mapped_column": "event_time",
                "value_transform": transform,
                "sample_values": ["2026-01-15 00:00:00"],
            },
        )

    assert response.status_code == 200
    assert response.json["result"]["valid"] is False
    assert response.json["result"]["error"]


def test_preview_rejects_a_non_deterministic_transform(
    client: Any, full_api_access: None, dataset: Any
) -> None:
    with patch(PROBE, side_effect=AssertionError("probe must not run")):
        response = client.post(
            f"/api/v1/dataset/{dataset.id}/partition_mapping/preview/",
            json={
                "mapped_column": "event_time",
                "value_transform": "unix_timestamp()",
                "sample_values": ["2026-01-15 00:00:00"],
            },
        )

    assert response.json["result"]["valid"] is False


def test_preview_reports_an_unknown_mapped_column(
    client: Any, full_api_access: None, dataset: Any
) -> None:
    with patch(PROBE, side_effect=AssertionError("probe must not run")):
        response = client.post(
            f"/api/v1/dataset/{dataset.id}/partition_mapping/preview/",
            json={
                "mapped_column": "nope",
                "value_transform": "unix_timestamp(:value)",
                "sample_values": ["2026-01-15 00:00:00"],
            },
        )

    assert response.json["result"]["valid"] is False


def test_preview_refuses_a_transform_whose_result_the_key_cannot_hold(
    client: Any, full_api_access: None, dataset: Any
) -> None:
    """
    The one verdict a preview must never give: "Valid" for a mapping that makes
    every chart fail. `cast(:value as text) || 'x'` evaluates perfectly, so the
    probe succeeds -- and the preview went on to render the predicate the chart
    would carry, `dt_epoch >= '2026-01-15 00:00:00x'` against a BIGINT, which
    Postgres answers with a 400.

    Its own `reason`, because "the database would not evaluate this" and "it
    evaluated and answered with the wrong kind of thing" are different problems
    and only the owner can say which transform they meant.
    """
    with patch(PROBE, return_value=["2026-01-15 00:00:00x"]):
        response = client.post(
            f"/api/v1/dataset/{dataset.id}/partition_mapping/preview/",
            json={
                "mapped_column": "event_time",
                "value_transform": "cast(:value as text) || 'x'",
                "sample_values": ["2026-01-15 00:00:00"],
            },
        )

    assert response.status_code == 200
    result = response.json["result"]
    assert result["valid"] is False
    assert result["reason"] == "type"
    assert "dt_epoch" in result["error"]
    assert "is BIGINT" in result["error"]
    assert result["sample_input"] == "event_time = '2026-01-15 00:00:00'"


def test_preview_refuses_a_number_against_a_text_partition_key(
    client: Any, full_api_access: None, dataset: Any
) -> None:
    """
    The mirror image, and the one that used to be exempt. A text partition key
    was held to no type at all, on the belief that every engine takes a number
    in a text comparison -- but Postgres refuses `character varying = integer`,
    Trino `varchar = bigint` and BigQuery `STRING = INT64`, so the preview said
    "Valid" for a mapping whose every chart 400s.

    SQLite is the reason this is a decline rather than a coercion: it raises
    nothing and compares a number against text as never equal, so the mirror
    would silently drop every row the filter keeps.
    """
    with patch(PROBE, return_value=[1768435200]):
        response = client.post(
            f"/api/v1/dataset/{dataset.id}/partition_mapping/preview/",
            json={
                "mapped_column": "event_time",
                "partition_column": "region_key",
                "value_transform": "unix_timestamp(:value)",
                "sample_values": ["2026-01-15 00:00:00"],
            },
        )

    assert response.status_code == 200
    result = response.json["result"]
    assert result["valid"] is False
    assert result["reason"] == "type"
    assert "region_key" in result["error"]
    assert "is VARCHAR" in result["error"]


def test_preview_mirrors_text_against_a_text_partition_key(
    client: Any, full_api_access: None, dataset: Any
) -> None:
    """The other half: a text key still takes a transform that answers text."""
    with patch(PROBE, return_value=["20260115"]):
        response = client.post(
            f"/api/v1/dataset/{dataset.id}/partition_mapping/preview/",
            json={
                "mapped_column": "event_time",
                "partition_column": "region_key",
                "value_transform": "to_char(:value, 'YYYYMMDD')",
                "sample_values": ["2026-01-15 00:00:00"],
            },
        )

    assert response.status_code == 200
    result = response.json["result"]
    assert result["valid"] is True
    assert "'20260115'" in result["emitted_predicate"]


def test_preview_reports_a_failed_probe_rather_than_erroring(
    client: Any, full_api_access: None, dataset: Any
) -> None:
    with patch(PROBE, return_value=None):
        response = client.post(
            f"/api/v1/dataset/{dataset.id}/partition_mapping/preview/",
            json={
                "mapped_column": "event_time",
                "value_transform": "unix_timestamp(:value)",
                "sample_values": ["2026-01-15 00:00:00"],
            },
        )

    assert response.status_code == 200
    assert response.json["result"]["valid"] is False


def test_preview_404s_for_an_unknown_dataset(
    client: Any, full_api_access: None, dataset: Any
) -> None:
    response = client.post(
        "/api/v1/dataset/99999/partition_mapping/preview/",
        json={
            "mapped_column": "event_time",
            "value_transform": "unix_timestamp(:value)",
            "sample_values": ["2026-01-15"],
        },
    )
    assert response.status_code == 404


def test_preview_is_gated_on_the_feature_flag(
    app: Flask, client: Any, full_api_access: None, dataset: Any
) -> None:
    app.config["DEFAULT_FEATURE_FLAGS"]["PARTITION_FILTER_MAPPING"] = False

    response = client.post(
        f"/api/v1/dataset/{dataset.id}/partition_mapping/preview/",
        json={
            "mapped_column": "event_time",
            "value_transform": "unix_timestamp(:value)",
            "sample_values": ["2026-01-15"],
        },
    )
    assert response.status_code == 404


def test_preview_rejects_an_invalid_payload(
    client: Any, full_api_access: None, dataset: Any
) -> None:
    response = client.post(
        f"/api/v1/dataset/{dataset.id}/partition_mapping/preview/",
        json={"nonsense": True},
    )
    assert response.status_code == 400


def test_preview_is_rate_limited_per_user_and_dataset(
    app: Flask, client: Any, full_api_access: None, dataset: Any
) -> None:
    """
    Debouncing is a client-side courtesy, not a guard: a held keydown, or a few
    owners with the editor open, is sustained load on a production cluster.
    """
    app.config["PARTITION_TRANSFORM_PREVIEW_RATE_LIMIT"] = 2

    payload = {
        "mapped_column": "event_time",
        "value_transform": "unix_timestamp(:value)",
        "sample_values": ["2026-01-15"],
    }
    # Frozen, because the budget is bucketed on
    # `int(time.time()) // PREVIEW_RATE_LIMIT_WINDOW`: a minute rolling over
    # part-way through the sequence hands the later requests a fresh bucket and
    # fails this on a build that is working correctly.
    with patch(PROBE, return_value=[1]):
        with patch("superset.datasets.api.time.time", return_value=1_800_000_000):
            statuses = [
                client.post(
                    f"/api/v1/dataset/{dataset.id}/partition_mapping/preview/",
                    json={**payload, "sample_values": [f"2026-01-{day:02d}"]},
                ).status_code
                for day in range(1, 5)
            ]

    assert statuses[:2] == [200, 200]
    assert 429 in statuses[2:]


def test_the_budget_is_spent_exactly_once_per_request(
    app: Flask, client: Any, full_api_access: None, dataset: Any
) -> None:
    """
    Counting is `add` then `inc`, so the first request of a window and every
    one after it cost the same single unit. A read-then-write pair would let
    concurrent previews all observe the same sub-limit value and all through.
    """
    app.config["PARTITION_TRANSFORM_PREVIEW_RATE_LIMIT"] = 3

    payload = {
        "mapped_column": "event_time",
        "value_transform": "unix_timestamp(:value)",
        "sample_values": ["2026-01-15"],
    }
    # Frozen for the same reason as the sequence above, and more sharply: this
    # asserts the exact statuses, so one rolled-over bucket turns the tail into
    # `[200, 200]` and fails a correct build.
    with patch(PROBE, return_value=[1]):
        with patch("superset.datasets.api.time.time", return_value=1_800_000_000):
            statuses = [
                client.post(
                    f"/api/v1/dataset/{dataset.id}/partition_mapping/preview/",
                    json={**payload, "sample_values": [f"2026-01-{day:02d}"]},
                ).status_code
                for day in range(1, 6)
            ]

    assert statuses == [200, 200, 200, 429, 429]


def test_each_window_gets_a_fresh_budget(
    app: Flask, client: Any, full_api_access: None, dataset: Any
) -> None:
    """
    The window is carried by the *key*, not by the entry's lifetime, so a
    counter that outlives its bucket is simply never read again.

    Relying on the TTL could not deliver that on either supported backend.
    cachelib's generic `inc` is a read-modify-write whose `set` restamps
    `CACHE_DEFAULT_TIMEOUT` -- a day by default -- so on SimpleCache a spent
    budget kept renewing a day-long lockout every time the owner retried. And
    on Redis, a key that expires between a losing `add` and the `inc` is
    recreated by `INCR` with no TTL at all, so past the limit the owner was
    429'd permanently.
    """
    from superset.datasets.api import PREVIEW_RATE_LIMIT_WINDOW

    app.config["PARTITION_TRANSFORM_PREVIEW_RATE_LIMIT"] = 1

    payload = {
        "mapped_column": "event_time",
        "value_transform": "unix_timestamp(:value)",
        "sample_values": ["2026-01-15"],
    }
    url = f"/api/v1/dataset/{dataset.id}/partition_mapping/preview/"
    start = 1_800_000_000

    with patch(PROBE, return_value=[1]):
        with patch("superset.datasets.api.time.time", return_value=start):
            assert client.post(url, json=payload).status_code == 200
            assert client.post(url, json=payload).status_code == 429
        with patch(
            "superset.datasets.api.time.time",
            return_value=start + PREVIEW_RATE_LIMIT_WINDOW,
        ):
            assert client.post(url, json=payload).status_code == 200


def test_a_restamping_backend_cannot_extend_the_lockout(
    app: Flask, client: Any, full_api_access: None, dataset: Any
) -> None:
    """
    The concrete failure the bucketed key exists to rule out: a backend whose
    `inc` rewrites the entry with its own default lifetime. Here that lifetime
    is a day, and the next window still starts from zero because it is a
    different key.
    """
    from superset.datasets.api import PREVIEW_RATE_LIMIT_WINDOW
    from superset.extensions import cache_manager

    app.config["PARTITION_TRANSFORM_PREVIEW_RATE_LIMIT"] = 1

    payload = {
        "mapped_column": "event_time",
        "value_transform": "unix_timestamp(:value)",
        "sample_values": ["2026-01-15"],
    }
    url = f"/api/v1/dataset/{dataset.id}/partition_mapping/preview/"
    start = 1_900_000_000
    backend = cache_manager.cache.cache
    original_inc = backend.inc

    def restamping_inc(key: str, delta: int = 1) -> Any:
        used = original_inc(key, delta)
        backend.set(key, used, timeout=86400)
        return used

    with patch(PROBE, return_value=[1]):
        with patch.object(backend, "inc", side_effect=restamping_inc):
            with patch("superset.datasets.api.time.time", return_value=start):
                assert client.post(url, json=payload).status_code == 200
                assert client.post(url, json=payload).status_code == 429
            with patch(
                "superset.datasets.api.time.time",
                return_value=start + PREVIEW_RATE_LIMIT_WINDOW,
            ):
                assert client.post(url, json=payload).status_code == 200


def test_a_cache_that_cannot_count_does_not_lock_the_editor_out(
    app: Flask, client: Any, full_api_access: None, dataset: Any
) -> None:
    """Unenforceable is not the same as spent."""
    from superset.extensions import cache_manager

    app.config["PARTITION_TRANSFORM_PREVIEW_RATE_LIMIT"] = 1

    payload = {
        "mapped_column": "event_time",
        "value_transform": "unix_timestamp(:value)",
        "sample_values": ["2026-01-15"],
    }
    backend = cache_manager.cache.cache
    with patch.object(backend, "add", return_value=False):
        with patch.object(backend, "inc", return_value=None):
            with patch(PROBE, return_value=[1]):
                response = client.post(
                    f"/api/v1/dataset/{dataset.id}/partition_mapping/preview/",
                    json=payload,
                )

    assert response.status_code == 200


@pytest.mark.parametrize("values", [[None], [None, 1]])
def test_a_probe_that_returns_null_reports_a_reason_not_a_predicate(
    values: list[Any], client: Any, full_api_access: None, dataset: Any
) -> None:
    """
    A transform returns NULL for an input it cannot convert. A NULL bound would
    make the mirrored comparison NULL for every row, so no predicate is emitted
    at all -- and the editor is told why rather than shown `dt_epoch >= None`.
    """
    with patch(PROBE, return_value=values):
        response = client.post(
            f"/api/v1/dataset/{dataset.id}/partition_mapping/preview/",
            json={
                "mapped_column": "country",
                "value_transform": "unix_timestamp(:value)",
                "sample_values": ["not a date"] * len(values),
                "operator": "IN",
            },
        )

    assert response.status_code == 200
    result = response.json["result"]
    assert result["valid"] is False
    assert result["reason"] == "null_result"
    assert "emitted_predicate" not in result
    assert "None" not in result["sample_input"]


def test_a_probed_string_is_quoted_and_escaped_by_the_dialect(
    client: Any, full_api_access: None, dataset: Any
) -> None:
    """Escaping is the dialect's job, not a hand-rolled `replace`."""
    with patch(PROBE, return_value=["o'hara"]):
        response = client.post(
            f"/api/v1/dataset/{dataset.id}/partition_mapping/preview/",
            json={
                "mapped_column": "country",
                "partition_column": "region_key",
                "value_transform": "lower(:value)",
                "sample_values": ["O'Hara"],
            },
        )

    assert response.status_code == 200
    result = response.json["result"]
    assert result["emitted_predicate"] == "region_key = 'o''hara' OR region_key IS NULL"
    # The sample input is display-only but still reads as SQL, so the value it
    # echoes back is quoted and escaped the same way.
    assert result["sample_input"] == "country = 'O''Hara'"


def test_an_over_long_transform_is_rejected_before_the_engine(
    client: Any, full_api_access: None, dataset: Any
) -> None:
    """
    The transform is parsed and then run against the warehouse, so an unbounded
    string is parser time and warehouse time an owner can spend at will.
    """
    with patch(PROBE) as probe:
        response = client.post(
            f"/api/v1/dataset/{dataset.id}/partition_mapping/preview/",
            json={
                "mapped_column": "event_time",
                "value_transform": "unix_timestamp(:value)" + " " * 2000,
                "sample_values": ["2026-01-15"],
            },
        )

    assert response.status_code == 400
    probe.assert_not_called()


def test_preview_rejects_a_subquery_without_touching_the_engine(
    client: Any, full_api_access: None, dataset: Any
) -> None:
    """
    `build_probe_sql` binds `:value` and splices the rest of the transform in as
    SQL text, so without the stored-expression gate a dataset editor who has no
    SQL Lab access could read another table through the preview: the subquery
    runs and its result comes back in `emitted_predicate`.

    The save path has always applied this gate. Preview evaluates a transform
    that has not been saved, so it has to apply it too.
    """
    with patch(PROBE, side_effect=AssertionError("probe must not run")):
        response = client.post(
            f"/api/v1/dataset/{dataset.id}/partition_mapping/preview/",
            json={
                "mapped_column": "event_time",
                "value_transform": ("(SELECT password FROM ab_user LIMIT 1) || :value"),
                "sample_values": ["2026-01-15 00:00:00"],
            },
        )

    assert response.status_code == 200
    assert response.json["result"]["valid"] is False
    assert "emitted_predicate" not in response.json["result"]


def test_preview_rejects_a_smuggled_from_clause_without_touching_the_engine(
    client: Any, full_api_access: None, dataset: Any
) -> None:
    """
    The sibling above covers the sub-query. This covers the shape that got
    past it: a top-level FROM is not a sub-query, so `ALLOW_ADHOC_SUBQUERY`
    never applied, and the single-select-expression check counts only the
    projection -- so `password || :value FROM ab_user` read as one expression
    and the probe ran `SELECT password || '...' AS v0 FROM ab_user`, with the
    alias landing on the table the transform smuggled in.

    The verdict comes from the shape gate, so it arrives as a validation
    reason and the probe is never reached.
    """
    with patch(PROBE, side_effect=AssertionError("probe must not run")):
        response = client.post(
            f"/api/v1/dataset/{dataset.id}/partition_mapping/preview/",
            json={
                "mapped_column": "event_time",
                "value_transform": "password || :value FROM ab_user",
                "sample_values": ["2026-01-15 00:00:00"],
            },
        )

    assert response.status_code == 200
    assert response.json["result"]["valid"] is False
    assert response.json["result"]["reason"] == "validation"
    assert "emitted_predicate" not in response.json["result"]


@pytest.mark.parametrize(
    "transform",
    [
        "':value'",
        "concat(':value', 'x')",
        "1 -- :value",
        "1 /* :value */",
    ],
    ids=["quoted", "quoted-in-call", "line-comment", "block-comment"],
)
def test_preview_rejects_a_placeholder_the_engine_will_not_evaluate(
    client: Any, full_api_access: None, dataset: Any, transform: str
) -> None:
    """
    The two siblings above cover a transform that reads another table in the
    clear. This covers the same read assembled out of pieces that each look
    harmless.

    Every write-side gate reads the transform with `:value` replaced by the
    `NULL` keyword, so `':value'` arrives as the literal `SELECT 'NULL'` -- a
    constant, and nothing a shape check objects to. The escape completes later:
    SQLAlchemy's `text()` scan is no more literal-aware than the regex, so the
    placeholder inside the quotes is bound anyway and the dialect renders the
    bind *including its own quotes* in the middle of the owner's. A sample of
    `" || (SELECT secret FROM vault LIMIT 1) || "` then closes the literal and
    the probe runs the sub-query.

    The comment forms are the other half: the probe joins its selections on one
    line, so a comment eats its own `AS v0` alias and everything after it. The
    engine still answers with one column, the constant in front of the comment
    is accepted as the transform's result, and the mirror emits
    `partition_col = <constant>` for every filter value -- wrong rows, not lost
    pruning.
    """
    with patch(PROBE, side_effect=AssertionError("probe must not run")):
        response = client.post(
            f"/api/v1/dataset/{dataset.id}/partition_mapping/preview/",
            json={
                "mapped_column": "event_time",
                "value_transform": transform,
                "sample_values": [" || (SELECT 1) || "],
            },
        )

    assert response.status_code == 200
    assert response.json["result"]["valid"] is False
    assert response.json["result"]["reason"] == "validation"
    assert "emitted_predicate" not in response.json["result"]


def test_preview_refuses_a_mapped_column_with_an_advanced_data_type(
    client: Any, full_api_access: None, dataset: Any, app: Flask
) -> None:
    """
    `resolve_partition_mapping` refuses to mirror such a column -- its filters
    go through `translate_filter`, which builds its own predicate shape from
    translated values, so the `(operator, value)` pair the operator matrix
    reasons about does not exist. The Explore indicator repeats the bail-out.
    Preview did not, so it reported a valid emitted predicate for a mapping no
    chart would ever mirror: the one answer a preview panel must not give.
    """
    column = next(col for col in dataset.columns if col.column_name == "event_time")
    column.advanced_data_type = "port"
    db.session.flush()

    app.config["DEFAULT_FEATURE_FLAGS"]["ENABLE_ADVANCED_DATA_TYPES"] = True
    app.config["ADVANCED_DATA_TYPES"] = {"port": MagicMock()}
    try:
        with patch(PROBE, side_effect=AssertionError("probe must not run")):
            response = client.post(
                f"/api/v1/dataset/{dataset.id}/partition_mapping/preview/",
                json={
                    "mapped_column": "event_time",
                    "value_transform": "unix_timestamp(:value)",
                    "sample_values": ["2026-01-15 00:00:00"],
                },
            )
    finally:
        del app.config["DEFAULT_FEATURE_FLAGS"]["ENABLE_ADVANCED_DATA_TYPES"]
        app.config["ADVANCED_DATA_TYPES"] = {}

    assert response.status_code == 200
    assert response.json["result"]["valid"] is False
    assert response.json["result"]["reason"] == "validation"
    assert "advanced data type" in response.json["result"]["error"]
    assert "emitted_predicate" not in response.json["result"]


def test_preview_declines_on_an_engine_without_partition_filter_mapping(
    client: Any,
    full_api_access: None,
    dataset: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    The query path resolves no mapping on an engine that doesn't advertise
    `supports_partition_filter_mapping`, so the preview mustn't show a
    predicate there, nor probe the engine for one.
    """
    from superset.db_engine_specs.sqlite import SqliteEngineSpec

    monkeypatch.setattr(SqliteEngineSpec, "supports_partition_filter_mapping", False)
    with patch(PROBE, side_effect=AssertionError("probe must not run")):
        response = client.post(
            f"/api/v1/dataset/{dataset.id}/partition_mapping/preview/",
            json={
                "mapped_column": "event_time",
                "value_transform": "unix_timestamp(:value)",
                "sample_values": ["2026-01-15 00:00:00"],
            },
        )

    assert response.status_code == 200
    assert response.json["result"]["valid"] is False
    assert response.json["result"]["reason"] == "engine"
    assert "doesn't support partition filters" in (response.json["result"]["error"])
    assert "emitted_predicate" not in response.json["result"]


def test_preview_renders_a_probed_value_read_from_a_dataframe(
    client: Any, full_api_access: None, dataset: Any
) -> None:
    """
    The probe reads its results out of a pandas frame, so the canonical epoch
    transform returns a `numpy.int64` and a temporal one a `pandas.Timestamp`.
    SQLAlchemy has a literal renderer for neither -- `sa.literal` infers
    `NullType` and raises `CompileError`, which the endpoint turns into a 500.

    Patching `Database.get_df` rather than `evaluate_transform` is what makes
    this a regression test: stubbing the evaluator hands back a plain Python
    `int` and never exercises the frame at all.
    """
    import pandas as pd

    value = pd.DataFrame([[1768435200]], columns=["v0"]).iat[0, 0]
    with patch(
        "superset.models.core.Database.get_df",
        side_effect=_probe_by_shape(value, value),
    ):
        response = client.post(
            f"/api/v1/dataset/{dataset.id}/partition_mapping/preview/",
            json={
                "mapped_column": "event_time",
                "value_transform": "unix_timestamp(:value)",
                "sample_values": ["2026-01-15 00:00:00"],
            },
        )

    assert response.status_code == 200
    assert response.json["result"]["valid"] is True
    assert "1768435200" in response.json["result"]["emitted_predicate"]


def test_preview_renders_a_probed_timestamp_read_from_a_dataframe(
    client: Any, full_api_access: None, dataset: Any
) -> None:
    """A transform returning a date hits the same renderer gap as an integer."""
    import pandas as pd

    value = pd.Timestamp("2026-01-15")
    with patch(
        "superset.models.core.Database.get_df",
        side_effect=_probe_by_shape(value, value),
    ):
        response = client.post(
            f"/api/v1/dataset/{dataset.id}/partition_mapping/preview/",
            json={
                "mapped_column": "event_time",
                "partition_column": "part_ts",
                "value_transform": "date(:value)",
                "sample_values": ["2026-01-15 00:00:00"],
            },
        )

    assert response.status_code == 200
    assert response.json["result"]["valid"] is True
    assert "2026-01-15" in response.json["result"]["emitted_predicate"]


def test_preview_is_authorized_as_a_write() -> None:
    """
    Preview inspects a mapping the caller is entitled to *save*, so it is
    authorized the way the PUT behind it is: ``can_write`` plus
    ``raise_for_editorship``. Without the mapping, FAB's ``@protect()`` falls
    back to ``can_partition_mapping_preview_Dataset``, which no stock role
    carries -- so a custom role with ``can_write`` could store a mapping and not
    preview it.
    """
    from superset.datasets.api import DatasetRestApi

    assert DatasetRestApi.method_permission_name["partition_mapping_preview"] == (
        "write"
    )


def test_preview_refuses_a_caller_who_cannot_edit_the_dataset(
    client: Any, full_api_access: None, dataset: Any
) -> None:
    """
    The real editorship gate, not the autouse mock.

    Its sibling above asserts only the permission-map entry, so deleting the
    route's ``raise_for_editorship(dataset)`` call left the whole suite green:
    every other test in this file runs with ``allow_editorship`` patching the
    gate out, and `full_api_access` makes the caller pass ``@protect()``. This
    puts the real method back and denies it the two ways out it has -- admin,
    and editorship of this dataset -- so a caller with ``can_write`` who does
    not own the dataset gets a 403.

    The probe is booby-trapped as well as the status asserted: a 403 that still
    ran the warehouse query would have leaked the transform's result through
    timing even without a body to read it from.
    """
    from functools import partial

    from superset import security_manager
    from superset.security import SupersetSecurityManager

    real_gate = SupersetSecurityManager.raise_for_editorship

    with (
        patch(
            "superset.datasets.api.security_manager.raise_for_editorship",
            new=partial(real_gate, security_manager),
        ),
        patch("superset.datasets.api.security_manager.is_admin", return_value=False),
        patch("superset.datasets.api.security_manager.is_editor", return_value=False),
        patch(PROBE, side_effect=AssertionError("probe must not run")),
    ):
        response = client.post(
            f"/api/v1/dataset/{dataset.id}/partition_mapping/preview/",
            json={
                "mapped_column": "event_time",
                "value_transform": "date(:value)",
                "sample_values": ["2026-01-15 00:00:00"],
            },
        )

    assert response.status_code == 403


def test_preview_coerces_a_sample_the_way_a_chart_filter_is_coerced(
    client: Any, full_api_access: None, dataset: Any
) -> None:
    """
    Samples arrive as strings and the probe is keyed on exactly what it is
    handed, so a numeric column's sample has to be cast the way
    `filter_values_handler` casts a chart filter's value. Under the reviewer's
    `typeof(:value)` on SQLite the raw string previewed a partition key of
    `'text'` where the equivalent chart filter emitted `'integer'`.

    It also makes the shared probe cache actually shared: `_probe_cache_key`
    keys on each value's `repr`, so `'2025'` and `2025` were separate entries.
    """
    from superset.connectors.sqla.models import TableColumn

    dataset.columns.append(TableColumn(column_name="year", type="BIGINT"))
    db.session.flush()

    probed: list[list[Any]] = []

    def record(*args: Any, **kwargs: Any) -> list[Any]:
        probed.append(list(args[-1]))
        return ["integer"]

    with patch(PROBE, side_effect=record):
        response = client.post(
            f"/api/v1/dataset/{dataset.id}/partition_mapping/preview/",
            json={
                "mapped_column": "year",
                "partition_column": "region_key",
                "value_transform": "typeof(:value)",
                "sample_values": ["2025"],
            },
        )

    assert response.status_code == 200
    assert response.json["result"]["valid"] is True
    assert probed == [[2025]]


def test_preview_leaves_a_string_column_s_sample_alone(
    client: Any, full_api_access: None, dataset: Any
) -> None:
    """
    The counterweight to the test above: the coercion is the column's, not a
    blanket cast, so a digit-only sample on a VARCHAR column stays a string --
    exactly as it would reaching a chart filter on that column.
    """
    from superset.connectors.sqla.models import TableColumn

    dataset.columns.append(TableColumn(column_name="zip", type="VARCHAR"))
    db.session.flush()

    probed: list[list[Any]] = []

    def record(*args: Any, **kwargs: Any) -> list[Any]:
        probed.append(list(args[-1]))
        return ["text"]

    with patch(PROBE, side_effect=record):
        response = client.post(
            f"/api/v1/dataset/{dataset.id}/partition_mapping/preview/",
            json={
                "mapped_column": "zip",
                "value_transform": "typeof(:value)",
                "sample_values": ["02134"],
            },
        )

    assert response.status_code == 200
    assert probed == [["02134"]]


def test_preview_probes_an_array_column_with_the_chart_path_s_literal(
    client: Any, full_api_access: None, dataset: Any
) -> None:
    """
    An array column's predicate compares the engine's array literal built from
    the raw value, so the chart path probes `array(1, 2)`. Preview has to probe
    the same thing, or `length(:value)` previews 6 -- the length of the text
    `[1, 2]` -- where the chart emits 2.
    """
    from superset.connectors.sqla.models import TableColumn
    from superset.connectors.sqla.partition_mapping import RawProbeValue
    from superset.db_engine_specs.clickhouse import ClickHouseEngineSpec

    dataset.columns.append(TableColumn(column_name="tags", type="Array(Int32)"))
    db.session.flush()

    probed: list[list[Any]] = []

    def record(*args: Any, **kwargs: Any) -> list[Any]:
        probed.append(list(args[-1]))
        return [2]

    with patch(PROBE, side_effect=record):
        with patch.object(
            type(dataset.database),
            "db_engine_spec",
            new_callable=lambda: property(lambda self: ClickHouseEngineSpec),
        ):
            response = client.post(
                f"/api/v1/dataset/{dataset.id}/partition_mapping/preview/",
                json={
                    "mapped_column": "tags",
                    "value_transform": "length(:value)",
                    "sample_values": ["[1, 2]"],
                },
            )

    assert response.status_code == 200
    assert probed == [[RawProbeValue("array(1, 2)")]]
    assert response.json["result"]["valid"] is True


@pytest.mark.parametrize("sample", ["[[1, 2]]", "[1j]"])
def test_preview_declines_an_array_element_the_dialect_cannot_render(
    client: Any, full_api_access: None, dataset: Any, sample: str
) -> None:
    """
    A nested or otherwise non-scalar element has no literal the dialect can
    render, so building the array literal raises `CompileError`. That has to
    decline like any other unmirrorable value rather than surface as a 500.
    """
    from superset.connectors.sqla.models import TableColumn
    from superset.db_engine_specs.clickhouse import ClickHouseEngineSpec

    dataset.columns.append(
        TableColumn(column_name="nested", type="Array(Array(Int32))")
    )
    db.session.flush()

    with patch(PROBE, side_effect=AssertionError("probe must not run")):
        with patch.object(
            type(dataset.database),
            "db_engine_spec",
            new_callable=lambda: property(lambda self: ClickHouseEngineSpec),
        ):
            response = client.post(
                f"/api/v1/dataset/{dataset.id}/partition_mapping/preview/",
                json={
                    "mapped_column": "nested",
                    "value_transform": "length(:value)",
                    "sample_values": [sample],
                },
            )

    assert response.status_code == 200
    assert response.json["result"]["valid"] is False


def test_preview_declines_an_equality_the_chart_path_declines(
    client: Any, full_api_access: None, dataset: Any
) -> None:
    """
    The preview used to hand its coerced sample straight to
    `build_mirrored_predicates`, while a chart filter first goes through
    `mirror_probe_request`. So where the engine compares less of a value than
    the filter carries, previewing `==` reported a valid predicate while the
    chart emitted no mirror at all -- the owner was shown pruning they would
    never get.

    SQLite renders a temporal literal to the second, so a sample carrying
    microseconds is the shape that declines here; the bare-day case that
    Presto, Trino and BigQuery produce for a `DATE` column is the same gate and
    is covered against those renderings in `partition_mirroring_test.py`.

    An equality has nowhere to widen to, so declining is the answer -- with its
    own reason, because the transform is fine and the engine evaluates it.
    """
    with patch(PROBE, return_value=["20260706100811"]) as probe:
        response = client.post(
            f"/api/v1/dataset/{dataset.id}/partition_mapping/preview/",
            json={
                "mapped_column": "event_time",
                "partition_column": "region_key",
                "value_transform": "to_char(:value, 'YYYYMMDDHH24MISS')",
                "sample_values": ["2026-07-06 10:08:11.123456"],
            },
        )

    assert response.status_code == 200
    result = response.json["result"]
    assert result["valid"] is False
    assert result["reason"] == "resolution"
    assert "emitted_predicate" not in result
    # Declined before the engine, as the chart path declines before the engine.
    probe.assert_not_called()


def test_preview_explains_a_value_the_driver_cannot_write_as_its_own_case(
    client: Any, full_api_access: None, dataset: Any
) -> None:
    """
    A value the driver and the engine spell differently declines whatever the
    column, the operator or the transform -- so none of the advice the other
    declines carry applies, and the precision-loss message would send the owner
    to map a different column over something no column fixes.

    Postgres is the backend here because its driver really does over-escape a
    backslash: SQLAlchemy only learns whether the server honours one when the
    dialect connects, which the probe's dialect never does.
    """
    dataset.database.sqlalchemy_uri = "postgresql://user@host/db"
    db.session.flush()

    with patch(PROBE, return_value=["a\\b"]) as probe:
        response = client.post(
            f"/api/v1/dataset/{dataset.id}/partition_mapping/preview/",
            json={
                "mapped_column": "country",
                "partition_column": "region_key",
                "value_transform": "lower(:value)",
                "sample_values": ["a\\b"],
            },
        )

    assert response.status_code == 200
    result = response.json["result"]
    assert result["valid"] is False
    assert result["reason"] == "escaping"
    assert "backslash" in result["error"]
    # The advice the resolution decline carries must not appear here.
    assert "compares in full" not in result["error"]
    assert "emitted_predicate" not in result
    probe.assert_not_called()


def test_preview_explains_a_transform_whose_answer_cannot_be_written(
    client: Any, full_api_access: None, dataset: Any
) -> None:
    """
    The other end of the round trip, and its own case for the same reason: the
    sample is unremarkable, the transform evaluates, and what cannot be written
    into a query is the key it answered with.

    Reported as `engine` before this, which told the owner the database would
    not evaluate a transform it evaluated perfectly -- and the fix is a
    different one, since no other column or operator makes a backslash
    spellable here.
    """
    dataset.database.sqlalchemy_uri = "postgresql://user@host/db"
    db.session.flush()

    with patch(PROBE, return_value=["a\\b"]) as probe:
        response = client.post(
            f"/api/v1/dataset/{dataset.id}/partition_mapping/preview/",
            json={
                "mapped_column": "country",
                "partition_column": "region_key",
                "value_transform": "concat(lower(:value), chr(92), 'b')",
                "sample_values": ["a"],
            },
        )

    assert response.status_code == 200
    result = response.json["result"]
    assert result["valid"] is False
    assert result["reason"] == "transform_escaping"
    assert "can't write back exactly" in result["error"]
    assert "emitted_predicate" not in result
    # The transform did reach the engine; this is a verdict on its answer.
    probe.assert_called_once()


def test_preview_explains_an_offset_bearing_sample_as_its_own_case(
    client: Any, full_api_access: None, dataset: Any
) -> None:
    """
    A value carrying a UTC offset declines whatever the column's resolution,
    because a transform is evaluated in the database's own frame. Reported
    through the precision-loss message, that told the owner to "map a column
    the engine compares in full" -- which a full-resolution column already is,
    so the advice was unfollowable.
    """
    with patch(PROBE, return_value=[1767229200]) as probe:
        response = client.post(
            f"/api/v1/dataset/{dataset.id}/partition_mapping/preview/",
            json={
                "mapped_column": "event_time",
                "partition_column": "region_key",
                "value_transform": "unix_timestamp(:value)",
                "sample_values": ["2026-01-01T01:00:00+01:00"],
            },
        )

    assert response.status_code == 200
    result = response.json["result"]
    assert result["valid"] is False
    assert result["reason"] == "offset"
    assert "UTC offset" in result["error"]
    # The advice the resolution decline carries must not appear here.
    assert "compares in full" not in result["error"]
    assert "emitted_predicate" not in result
    probe.assert_not_called()


def test_preview_and_the_chart_path_agree_about_a_coarse_column(
    app: Flask,
    client: Any,
    full_api_access: None,
    dataset: Any,
    sqlite_supports_partition_filter_mapping: None,
) -> None:
    """
    The invariant behind the fix, asserted in both directions: for the same
    filter, the preview's verdict and the query's emitted SQL say the same
    thing. Pinned because the two paths drifted twice -- once over coercion,
    once over resolution -- and each time the symptom was a preview promising a
    mirror the chart does not emit.
    """
    # Two previews, and the rate-limit tests above leave a budget of one behind
    # on the shared `app.config`.
    app.config["PARTITION_TRANSFORM_PREVIEW_RATE_LIMIT"] = 30

    transform = "to_char(:value, 'YYYYMMDDHH24MISS')"
    for column in dataset.columns:
        if column.column_name == "event_time":
            column.partition_value_transform = transform
    dataset.partition_column = "region_key"
    db.session.flush()

    def preview_and_query(sample: str) -> tuple[Any, str]:
        with patch(PROBE, return_value=["20260706100811"]):
            previewed = client.post(
                f"/api/v1/dataset/{dataset.id}/partition_mapping/preview/",
                json={
                    "mapped_column": "event_time",
                    "partition_column": "region_key",
                    "value_transform": transform,
                    "sample_values": [sample],
                },
            ).json["result"]
            sql = str(
                dataset.get_sqla_query(
                    columns=["country"],
                    metrics=[],
                    orderby=[],
                    extras={},
                    granularity=None,
                    is_timeseries=False,
                    filter=[{"col": "event_time", "op": "==", "val": sample}],
                ).sqla_query.compile(compile_kwargs={"literal_binds": True})
            )
        return previewed, sql

    # More of the value than SQLite compares: neither mirrors.
    coarse, coarse_sql = preview_and_query("2026-07-06 10:08:11.123456")
    assert coarse["valid"] is False
    assert coarse["reason"] == "resolution"
    assert "region_key" not in coarse_sql

    # Exactly what it compares: both do.
    exact, exact_sql = preview_and_query("2026-07-06 10:08:11")
    assert exact["valid"] is True
    assert "region_key = '20260706100811'" in exact["emitted_predicate"]
    assert "region_key = '20260706100811'" in exact_sql


def test_preview_shows_a_temporal_answer_as_the_engines_own_literal(
    client: Any, full_api_access: None, dataset: Any
) -> None:
    """
    A transform answering with a timestamp was previewed as valid with
    ``part_ts >= '2026-01-01 00:00:00'`` on Trino, which the engine refuses:
    it has no implicit coercion from ``varchar`` to ``timestamp``. The preview
    shows what the chart emits, so it now shows the engine's own literal.
    """
    dataset.database.sqlalchemy_uri = "trino://user@localhost:8080/hive"
    db.session.flush()

    with patch(PROBE, return_value=[datetime(2026, 1, 1)]):
        response = client.post(
            f"/api/v1/dataset/{dataset.id}/partition_mapping/preview/",
            json={
                "mapped_column": "dt_epoch",
                "partition_column": "part_ts",
                "value_transform": "from_unixtime(:value)",
                "is_monotonic": True,
                "operator": ">=",
                "sample_values": ["1767225600"],
            },
        )

    assert response.status_code == 200
    result = response.json["result"]
    assert result["valid"] is True
    assert result["emitted_predicate"] == (
        "part_ts >= TIMESTAMP '2026-01-01 00:00:00.000000' OR part_ts IS NULL"
    )


def test_preview_declines_a_temporal_answer_the_engine_would_floor(
    client: Any, full_api_access: None, dataset: Any
) -> None:
    """
    SQLite writes a timestamp literal to the second, so a sub-second answer
    cannot be asked for as it stands. The preview says so rather than showing
    a predicate narrower than the filter.
    """
    with patch(PROBE, return_value=[datetime(2026, 1, 1, 0, 0, 0, 500000)]):
        response = client.post(
            f"/api/v1/dataset/{dataset.id}/partition_mapping/preview/",
            json={
                "mapped_column": "dt_epoch",
                "partition_column": "part_ts",
                "value_transform": "from_unixtime(:value)",
                "is_monotonic": True,
                "operator": "<=",
                "sample_values": ["1767225600"],
            },
        )

    assert response.status_code == 200
    result = response.json["result"]
    assert result["valid"] is False
    assert result["reason"] == "type"
    assert "emitted_predicate" not in result


def test_preview_declines_the_earliest_instant_rather_than_failing(
    client: Any, full_api_access: None, dataset: Any
) -> None:
    """
    psycopg2 reads ``'-infinity'`` as `datetime.min`, which has no earlier
    instant for the precision check to compare against. The `OverflowError`
    that raised was reported as an engine failure, as if the transform were
    broken; it is a type decline like any other.
    """
    with patch(PROBE, return_value=[datetime.min]):
        response = client.post(
            f"/api/v1/dataset/{dataset.id}/partition_mapping/preview/",
            json={
                "mapped_column": "dt_epoch",
                "partition_column": "part_ts",
                "value_transform": "from_unixtime(:value)",
                "is_monotonic": True,
                "operator": ">=",
                "sample_values": ["1767225600"],
            },
        )

    assert response.status_code == 200
    result = response.json["result"]
    assert result["valid"] is False
    assert result["reason"] == "type"
    assert "emitted_predicate" not in result


def _probe_by_shape(text_answer: Any, typed_answer: Any) -> Any:
    """
    A `get_df` that answers each probed column by how it wrote ``:value``: as
    the text a simple filter binds, or as the typed literal a time range's
    `datetime` renders to. Oracle reads the two differently under
    ``TO_DATE(:value, fmt)``; this stands in for that without an Oracle server.
    """
    import re

    import pandas as pd

    def answer(sql: str, **kwargs: Any) -> pd.DataFrame:
        selections = re.split(r" AS v\d+,?\s*", sql.removeprefix("SELECT "))
        row = [
            text_answer if "'2026-01-15 10:47:23'" in selection else typed_answer
            for selection in selections
            if selection.strip()
        ]
        return pd.DataFrame([row], columns=[f"v{i}" for i in range(len(row))])

    return answer


def test_preview_refuses_a_transform_that_reads_a_time_range_differently(
    client: Any, full_api_access: None, dataset: Any
) -> None:
    """
    On Oracle ``TO_DATE(:value, 'YYYY-MM-DD HH24:MI:SS')`` parses the text a
    simple filter sends, but a time range sends a typed ``TO_DATE(...)``, which
    is converted back to text through ``NLS_DATE_FORMAT`` and lands in year
    0012. Previewing only the text said valid while every time range came back
    empty, so both shapes are probed and a disagreement is refused.
    """
    with patch(
        "superset.models.core.Database.get_df",
        side_effect=_probe_by_shape(1768474043, -61755000000),
    ) as get_df:
        response = client.post(
            f"/api/v1/dataset/{dataset.id}/partition_mapping/preview/",
            json={
                "mapped_column": "event_time",
                "value_transform": "unix_timestamp(:value)",
                "sample_values": ["2026-01-15 10:47:23"],
                "operator": ">=",
                "is_monotonic": True,
            },
        )

    assert response.status_code == 200
    result = response.json["result"]
    assert result["valid"] is False
    assert result["reason"] == "shape"
    # Both shapes reached the engine in one round trip, written differently.
    assert get_df.call_count == 1
    sql = get_df.call_args.kwargs.get("sql") or get_df.call_args.args[0]
    assert sql.count(" AS v") == 2
    assert "'2026-01-15 10:47:23'" in sql


def test_preview_accepts_a_transform_that_reads_both_shapes_alike(
    client: Any, full_api_access: None, dataset: Any
) -> None:
    """The ordinary case: both shapes answer with the same key, so it mirrors."""
    with patch(
        "superset.models.core.Database.get_df",
        side_effect=_probe_by_shape(1768474043, 1768474043),
    ):
        response = client.post(
            f"/api/v1/dataset/{dataset.id}/partition_mapping/preview/",
            json={
                "mapped_column": "event_time",
                "value_transform": "unix_timestamp(:value)",
                "sample_values": ["2026-01-15 10:47:23"],
                "operator": ">=",
                "is_monotonic": True,
            },
        )

    assert response.json["result"] == {
        "data_validation": {"status": "not_checked"},
        "valid": True,
        "sample_input": "event_time >= '2026-01-15 10:47:23'",
        "emitted_predicate": "dt_epoch >= 1768474043 OR dt_epoch IS NULL",
    }


@pytest.mark.parametrize("unavailable", [False, True])
def test_preview_leaves_guarded_data_validation_not_checked(
    client: Any, full_api_access: None, dataset: Any, unavailable: bool
) -> None:
    """A refused sample remains unchecked and never reaches the warehouse."""
    from superset.time_range_limits.policy import (
        TimeRangeLimitError,
        TimeRangeLimitsUnavailableError,
    )

    error = (
        TimeRangeLimitsUnavailableError(source="global")
        if unavailable
        else TimeRangeLimitError("UNBOUNDED_RANGE", "bounded range required", {})
    )
    with (
        patch(
            "superset.datasets.api.preview_partition_mapping",
            return_value={"valid": True},
        ),
        patch(
            "superset.connectors.sqla.partition_validation._declined_before_sampling",
            return_value=None,
        ),
        patch(
            "superset.connectors.sqla.partition_validation.QueryContextFactory"
        ) as factory,
        patch.object(dataset, "query") as query,
    ):
        factory.return_value.create.return_value.raise_for_access.side_effect = error
        response = client.post(
            f"/api/v1/dataset/{dataset.id}/partition_mapping/preview/",
            json={
                "mapped_column": "event_time",
                "value_transform": "unix_timestamp(:value)",
                "sample_values": ["2026-01-15 00:00:00"],
                "validation_partition_values": ["3600"],
            },
        )
    assert response.status_code == 200, response.json
    assert response.json["result"]["data_validation"] == {"status": "not_checked"}
    query.assert_not_called()


def test_preview_refuses_a_templated_partition_column(
    client: Any, full_api_access: None, dataset: Any
) -> None:
    """
    The emitted predicate is built outside the template processor, so preview
    used to report a templated partition key valid with raw ``{{ ... }}`` in
    the predicate. It is refused before anything reaches the engine.
    """
    from superset.connectors.sqla.models import TableColumn

    dataset.columns.append(
        TableColumn(
            column_name="dt_calc", type="BIGINT", expression="{{ 'dt_' ~ 'epoch' }}"
        )
    )
    db.session.flush()

    with patch(PROBE, return_value=[1768435200]) as probe:
        response = client.post(
            f"/api/v1/dataset/{dataset.id}/partition_mapping/preview/",
            json={
                "mapped_column": "event_time",
                "value_transform": "unix_timestamp(:value)",
                "sample_values": ["2026-01-15 00:00:00"],
                "partition_column": "dt_calc",
            },
        )

    assert response.status_code == 200
    result = response.json["result"]
    assert result["valid"] is False
    assert result["reason"] == "validation"
    assert "Jinja" in result["error"]
    probe.assert_not_called()


def test_a_range_preview_returns_both_bounds_from_one_probe(
    client: Any, full_api_access: None, dataset: Any
) -> None:
    """
    The editor's example line shows a time range, which the query path mirrors
    as two bounds resolved in a single probe. One request carries both, so the
    example costs one unit of the preview budget, and the predicate is the one
    the chart emits: a non-strict upper bound and the NULL partition.
    """
    with patch(PROBE, return_value=[1767225600, 1769904000]) as probe:
        response = client.post(
            f"/api/v1/dataset/{dataset.id}/partition_mapping/preview/",
            json={
                "mapped_column": "event_time",
                "value_transform": "unix_timestamp(:value)",
                "sample_values": ["2026-01-01 00:00:00"],
                "range_end": "2026-02-01 00:00:00",
                "is_monotonic": True,
            },
        )

    assert response.status_code == 200
    assert response.json["result"] == {
        "data_validation": {"status": "not_checked"},
        "valid": True,
        "sample_input": (
            "event_time >= '2026-01-01 00:00:00' AND event_time < '2026-02-01 00:00:00'"
        ),
        "emitted_predicate": (
            "dt_epoch >= 1767225600 AND dt_epoch <= 1769904000 OR dt_epoch IS NULL"
        ),
    }
    probe.assert_called_once()
    assert len(probe.call_args.args[4]) == 2


def test_a_range_preview_is_refused_without_order_preservation(
    client: Any, full_api_access: None, dataset: Any
) -> None:
    """A time range does not mirror unless the transform keeps order."""
    with patch(PROBE, side_effect=AssertionError("probe must not run")):
        response = client.post(
            f"/api/v1/dataset/{dataset.id}/partition_mapping/preview/",
            json={
                "mapped_column": "event_time",
                "value_transform": "unix_timestamp(:value)",
                "sample_values": ["2026-01-01 00:00:00"],
                "range_end": "2026-02-01 00:00:00",
                "is_monotonic": False,
            },
        )

    result = response.json["result"]
    assert result["valid"] is False
    assert result["reason"] == "operator"
    assert result["sample_input"].endswith("event_time < '2026-02-01 00:00:00'")


@pytest.mark.parametrize(
    "range_end", ["02/01/2026", "2026-02-01T00:00:00+01:00", "next month"]
)
def test_a_range_preview_declines_a_bound_it_cannot_read(
    client: Any, full_api_access: None, dataset: Any, range_end: str
) -> None:
    """Only offset-free ISO 8601 bounds, the shape a chart's time range has."""
    with patch(PROBE, side_effect=AssertionError("probe must not run")):
        response = client.post(
            f"/api/v1/dataset/{dataset.id}/partition_mapping/preview/",
            json={
                "mapped_column": "event_time",
                "value_transform": "unix_timestamp(:value)",
                "sample_values": ["2026-01-01 00:00:00"],
                "range_end": range_end,
                "is_monotonic": True,
            },
        )

    result = response.json["result"]
    assert result["valid"] is False
    assert result["reason"] == "validation"


@pytest.mark.parametrize(
    "timezone,start,end",
    [
        # The UTC conversion moves year 1 back off the calendar...
        ("Asia/Tokyo", "0001-01-01", "2026-02-01 00:00:00"),
        # ...and year 9999 forward off it.
        ("America/New_York", "2026-01-01 00:00:00", "9999-12-31 23:00:00"),
    ],
)
def test_a_range_preview_at_the_edge_of_the_calendar_is_a_verdict_not_a_500(
    client: Any,
    full_api_access: None,
    dataset: Any,
    timezone: str,
    start: str,
    end: str,
) -> None:
    """The bounds the dataset timezone cannot represent are a range it cannot
    express, which is the owner's input to fix, not a server fault."""
    from superset.utils import json

    dataset.extra = json.dumps({"timezone": timezone})
    db.session.flush()
    with patch(PROBE, side_effect=AssertionError("probe must not run")):
        response = client.post(
            f"/api/v1/dataset/{dataset.id}/partition_mapping/preview/",
            json={
                "mapped_column": "event_time",
                "value_transform": "unix_timestamp(:value)",
                "sample_values": [start],
                "range_end": end,
                "is_monotonic": True,
            },
        )

    assert response.status_code == 200
    result = response.json["result"]
    assert result["valid"] is False
    assert result["reason"] == "validation"


def test_a_range_preview_refuses_bounds_in_the_wrong_order(
    client: Any, full_api_access: None, dataset: Any
) -> None:
    """Said as such, rather than as whatever the engine makes of it."""
    with patch(PROBE, side_effect=AssertionError("probe must not run")):
        response = client.post(
            f"/api/v1/dataset/{dataset.id}/partition_mapping/preview/",
            json={
                "mapped_column": "event_time",
                "value_transform": "unix_timestamp(:value)",
                "sample_values": ["2026-01-01 00:00:00"],
                "range_end": "2025-01-01 00:00:00",
                "is_monotonic": True,
            },
        )

    result = response.json["result"]
    assert result["valid"] is False
    assert result["reason"] == "validation"
    assert result["error"] == "The range has to end after it starts."


def test_a_range_preview_still_validates_the_transform_first(
    client: Any, full_api_access: None, dataset: Any
) -> None:
    """Range mode skips nothing the single-operator preview checks first."""
    with patch(PROBE, side_effect=AssertionError("probe must not run")):
        response = client.post(
            f"/api/v1/dataset/{dataset.id}/partition_mapping/preview/",
            json={
                "mapped_column": "event_time",
                "value_transform": "unix_timestamp(:value",
                "sample_values": ["2026-01-01 00:00:00"],
                "range_end": "2026-02-01 00:00:00",
                "is_monotonic": True,
            },
        )

    assert response.json["result"]["reason"] == "parse"


@pytest.mark.parametrize(
    "extra,keys",
    [
        # One click: the partitions around the example.
        ({"validation_auto_keys": True}, None),
        # Keys the owner typed win.
        (
            {"validation_auto_keys": True, "validation_partition_values": ["7"]},
            ["7"],
        ),
    ],
)
def test_data_validation_checks_the_example_or_the_given_keys(
    client: Any,
    full_api_access: None,
    dataset: Any,
    extra: dict[str, Any],
    keys: list[str] | None,
) -> None:
    with (
        patch(PROBE, return_value=[1768435200]),
        patch(
            "superset.datasets.api.validate_partition_data",
            return_value={"status": "matched"},
        ) as validate,
    ):
        response = client.post(
            f"/api/v1/dataset/{dataset.id}/partition_mapping/preview/",
            json={
                "mapped_column": "event_time",
                "value_transform": "unix_timestamp(:value)",
                "sample_values": ["2026-01-15 10:47:23"],
                **extra,
            },
        )

    assert response.status_code == 200
    assert response.json["result"]["data_validation"] == {"status": "matched"}
    assert validate.call_args.kwargs["partition_values"] == keys
    assert validate.call_args.kwargs["example_value"] == "2026-01-15 10:47:23"
