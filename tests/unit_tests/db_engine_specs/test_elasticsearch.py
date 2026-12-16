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
from datetime import datetime
from typing import Any, Optional
from unittest.mock import MagicMock

import pytest
from sqlalchemy import column, DateTime

from tests.unit_tests.db_engine_specs.utils import assert_convert_dttm
from tests.unit_tests.fixtures.common import dttm  # noqa: F401


@pytest.mark.parametrize(
    "target_type,db_extra,expected_result",
    [
        ("DateTime", None, "CAST('2019-01-02T03:04:05' AS DATETIME)"),
        (
            "DateTime",
            {"version": "7.7"},
            "CAST('2019-01-02T03:04:05' AS DATETIME)",
        ),
        (
            "DateTime",
            {"version": "7.8"},
            "DATETIME_PARSE('2019-01-02 03:04:05', 'yyyy-MM-dd HH:mm:ss')",
        ),
        (
            "DateTime",
            {"version": "unparseable semver version"},
            "CAST('2019-01-02T03:04:05' AS DATETIME)",
        ),
        ("Unknown", None, None),
    ],
)
def test_elasticsearch_convert_dttm(
    target_type: str,
    db_extra: Optional[dict[str, Any]],
    expected_result: Optional[str],
    dttm: datetime,  # noqa: F811
) -> None:
    from superset.db_engine_specs.elasticsearch import (
        ElasticSearchEngineSpec as spec,  # noqa: N813
    )

    assert_convert_dttm(spec, target_type, expected_result, dttm, db_extra)


@pytest.mark.parametrize(
    "target_type,expected_result",
    [
        ("DateTime", "'2019-01-02T03:04:05'"),
        ("Unknown", None),
    ],
)
def test_opendistro_convert_dttm(
    target_type: str,
    expected_result: Optional[str],
    dttm: datetime,  # noqa: F811
) -> None:
    from superset.db_engine_specs.elasticsearch import (
        OpenDistroEngineSpec as spec,  # noqa: N813
    )

    assert_convert_dttm(spec, target_type, expected_result, dttm)


@pytest.mark.parametrize(
    "original,expected",
    [
        ("Col", "Col"),
        ("Col.keyword", "Col_keyword"),
    ],
)
def test_opendistro_sqla_column_label(original: str, expected: str) -> None:
    """
    DB Eng Specs (opendistro): Test column label
    """
    from superset.db_engine_specs.elasticsearch import OpenDistroEngineSpec

    assert OpenDistroEngineSpec.make_label_compatible(original) == expected


def test_elasticsearch_spec_opts_out_of_offset_fetch() -> None:
    """
    Elasticsearch SQL does not support OFFSET. The spec must opt out so the
    query builder does not emit OFFSET clauses that crash the parser.
    """
    from superset.db_engine_specs.elasticsearch import ElasticSearchEngineSpec

    assert ElasticSearchEngineSpec.supports_offset is False


def test_opendistro_spec_opts_out_of_offset_fetch() -> None:
    """
    OpenDistro/OpenSearch SQL also does not support OFFSET.
    """
    from superset.db_engine_specs.elasticsearch import OpenDistroEngineSpec

    assert OpenDistroEngineSpec.supports_offset is False


def _build_fake_database(transport_responses: list[dict[str, Any]]) -> MagicMock:
    """
    Build a mocked Database whose get_raw_connection() yields a connection
    whose es.transport.perform_request returns transport_responses sequentially.
    """
    database = MagicMock(name="Database")

    responses_iter = iter(transport_responses)

    def perform_request(
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        **_kwargs: Any,
    ) -> dict[str, Any]:
        return next(responses_iter)

    transport = MagicMock()
    transport.perform_request.side_effect = perform_request
    conn = MagicMock()
    conn.es.transport = transport

    ctx = MagicMock()
    ctx.__enter__ = MagicMock(return_value=conn)
    ctx.__exit__ = MagicMock(return_value=False)
    database.get_raw_connection.return_value = ctx
    database._transport = transport  # expose for assertions
    return database


def test_fetch_data_with_cursor_returns_first_page_when_page_index_zero() -> None:
    """
    Page index 0 = return the rows from the initial query, no cursor
    iteration needed. The cursor must still be closed if present.
    """
    from superset.db_engine_specs.elasticsearch import ElasticSearchEngineSpec

    database = _build_fake_database(
        [
            {
                "columns": [{"name": "a"}, {"name": "b"}],
                "rows": [[1, "x"], [2, "y"]],
                "cursor": "CUR-1",
            },
            {},  # close
        ]
    )

    rows, cols = ElasticSearchEngineSpec.fetch_data_with_cursor(
        database=database,
        sql="SELECT a, b FROM idx",
        page_index=0,
        page_size=2,
    )

    assert rows == [[1, "x"], [2, "y"]]
    assert cols == ["a", "b"]

    calls = database._transport.perform_request.call_args_list
    assert len(calls) == 2
    assert calls[0][0][0] == "POST"
    assert calls[0][0][1] == "/_sql"
    assert calls[0].kwargs["body"] == {"query": "SELECT a, b FROM idx", "fetch_size": 2}
    assert calls[1][0][1] == "/_sql/close"
    assert calls[1].kwargs["body"] == {"cursor": "CUR-1"}


def test_fetch_data_with_cursor_iterates_to_target_page() -> None:
    """
    For page_index=2, the code executes the initial query, then sends the
    cursor twice. The rows returned belong to the third page.
    """
    from superset.db_engine_specs.elasticsearch import ElasticSearchEngineSpec

    database = _build_fake_database(
        [
            {"columns": [{"name": "a"}], "rows": [[0]], "cursor": "C1"},
            {"rows": [[1]], "cursor": "C2"},
            {"rows": [[2]], "cursor": "C3"},
            {},  # close
        ]
    )

    rows, cols = ElasticSearchEngineSpec.fetch_data_with_cursor(
        database=database,
        sql="SELECT a FROM idx",
        page_index=2,
        page_size=1,
    )

    assert rows == [[2]]
    assert cols == ["a"]

    calls = database._transport.perform_request.call_args_list
    assert len(calls) == 4
    assert calls[1].kwargs["body"] == {"cursor": "C1"}
    assert calls[2].kwargs["body"] == {"cursor": "C2"}
    assert calls[3][0][1] == "/_sql/close"
    assert calls[3].kwargs["body"] == {"cursor": "C3"}


def test_fetch_data_with_cursor_returns_empty_when_dataset_exhausted() -> None:
    """
    If the dataset has fewer pages than the requested page_index, the
    cursor becomes falsy mid-iteration. Return empty rows, do not call
    close, do not raise.
    """
    from superset.db_engine_specs.elasticsearch import ElasticSearchEngineSpec

    database = _build_fake_database(
        [
            {"columns": [{"name": "a"}], "rows": [[0]], "cursor": "C1"},
            {"rows": [[1]]},  # no cursor → dataset ends here
        ]
    )

    rows, cols = ElasticSearchEngineSpec.fetch_data_with_cursor(
        database=database,
        sql="SELECT a FROM idx",
        page_index=5,
        page_size=1,
    )

    assert rows == []
    assert cols == ["a"]
    assert len(database._transport.perform_request.call_args_list) == 2


def test_fetch_data_with_cursor_does_not_close_when_no_cursor_present() -> None:
    """
    Some responses (tiny result sets) come back without a cursor token.
    The code must not send a close request with a missing cursor.
    """
    from superset.db_engine_specs.elasticsearch import ElasticSearchEngineSpec

    database = _build_fake_database(
        [
            {"columns": [{"name": "a"}], "rows": [[0], [1]]},
        ]
    )

    rows, _ = ElasticSearchEngineSpec.fetch_data_with_cursor(
        database=database,
        sql="SELECT a FROM idx",
        page_index=0,
        page_size=50,
    )

    assert rows == [[0], [1]]
    assert len(database._transport.perform_request.call_args_list) == 1


def test_fetch_data_with_cursor_closes_cursor_even_if_iteration_raises() -> None:
    """
    If an intermediate cursor request raises, the cursor from the most
    recent successful response must still be closed. Prevents server-side
    cursor leaks on transport errors.
    """
    from superset.db_engine_specs.elasticsearch import ElasticSearchEngineSpec

    class BoomError(RuntimeError):
        """Raised when the mocked transport fails during cursor iteration."""

    responses = [
        {"columns": [{"name": "a"}], "rows": [[0]], "cursor": "C1"},
    ]

    call_count = {"n": 0}
    recorded_close = {}

    def perform_request(
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        **_kwargs: Any,
    ) -> dict[str, Any]:
        call_count["n"] += 1
        # calls: 1=initial query, 2=cursor follow-up (raises), 3=close
        if call_count["n"] == 2:
            raise BoomError("transport blew up")
        if path.endswith("/close"):
            recorded_close["body"] = body
            return {}
        return responses[call_count["n"] - 1]

    transport = MagicMock()
    transport.perform_request.side_effect = perform_request
    conn = MagicMock()
    conn.es.transport = transport
    ctx = MagicMock()
    ctx.__enter__ = MagicMock(return_value=conn)
    ctx.__exit__ = MagicMock(return_value=False)
    database = MagicMock()
    database.get_raw_connection.return_value = ctx

    with pytest.raises(BoomError):
        ElasticSearchEngineSpec.fetch_data_with_cursor(
            database=database,
            sql="SELECT a FROM idx",
            page_index=3,
            page_size=1,
        )

    assert recorded_close.get("body") == {"cursor": "C1"}, (
        "The cursor from the last successful response must be closed "
        "even when a later iteration raises."
    )


def test_fetch_data_with_cursor_swallows_close_failure(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    If the best-effort cursor-close request itself raises (e.g. the cursor
    already expired server-side), the failure must be logged and swallowed
    rather than masking a successful page fetch.
    """
    from superset.db_engine_specs.elasticsearch import ElasticSearchEngineSpec

    def perform_request(
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        **_kwargs: Any,
    ) -> dict[str, Any]:
        if path.endswith("/close"):
            raise RuntimeError("cursor already expired")
        return {"columns": [{"name": "a"}], "rows": [[1]], "cursor": "CUR-1"}

    transport = MagicMock()
    transport.perform_request.side_effect = perform_request
    conn = MagicMock()
    conn.es.transport = transport
    ctx = MagicMock()
    ctx.__enter__ = MagicMock(return_value=conn)
    ctx.__exit__ = MagicMock(return_value=False)
    database = MagicMock()
    database.get_raw_connection.return_value = ctx

    with caplog.at_level("WARNING"):
        rows, cols = ElasticSearchEngineSpec.fetch_data_with_cursor(
            database=database,
            sql="SELECT a FROM idx",
            page_index=0,
            page_size=1,
        )

    assert rows == [[1]]
    assert cols == ["a"]
    assert "Failed to close Elasticsearch SQL cursor" in caplog.text


@pytest.mark.parametrize(
    "sql_in,expected_query",
    [
        # Superset's SQL builder terminates statements with `;` for DB-API
        # execution; the ES SQL API rejects that.
        ("SELECT a FROM idx;", "SELECT a FROM idx"),
        # A trailing LIMIT from the normal samples pipeline would cap the
        # cursor to a single fetch; it must be stripped so `fetch_size`
        # drives pagination instead.
        ("SELECT a FROM idx LIMIT 50", "SELECT a FROM idx"),
        ("SELECT a FROM idx LIMIT 50;", "SELECT a FROM idx"),
        ("SELECT a FROM idx LIMIT 50 ;  ", "SELECT a FROM idx"),
        # Case-insensitive LIMIT recognition, since the builder's output is
        # not guaranteed to be uppercase across backends.
        ("SELECT a FROM idx limit 100", "SELECT a FROM idx"),
        # LIMIT that is *not* the final clause (e.g. inside a subquery) must
        # not be mangled.
        (
            "SELECT * FROM (SELECT a FROM idx LIMIT 10) sub",
            "SELECT * FROM (SELECT a FROM idx LIMIT 10) sub",
        ),
    ],
)
def test_fetch_data_with_cursor_sanitizes_sql(sql_in: str, expected_query: str) -> None:
    """
    The Elasticsearch SQL API has two ergonomic landmines for Superset SQL:
    a trailing ``;`` is rejected, and a trailing ``LIMIT N`` caps the cursor
    to a single fetch. ``_fetch_page_via_cursor`` must strip both before
    submitting the query.
    """
    from superset.db_engine_specs.elasticsearch import ElasticSearchEngineSpec

    database = _build_fake_database([{"columns": [{"name": "a"}], "rows": []}])

    ElasticSearchEngineSpec.fetch_data_with_cursor(
        database=database,
        sql=sql_in,
        page_index=0,
        page_size=25,
    )

    first_call = database._transport.perform_request.call_args_list[0]
    assert first_call.kwargs["body"]["query"] == expected_query
    # fetch_size is independent of the SQL rewrite — it's what actually
    # controls the page window.
    assert first_call.kwargs["body"]["fetch_size"] == 25


def test_fetch_data_with_cursor_sets_json_content_type_header() -> None:
    """
    The raw ES transport does not auto-set Content-Type the way the DB-API
    driver does; without it the cluster responds with HTTP 406. Every
    perform_request issued by the cursor helper must carry the JSON header.
    """
    from superset.db_engine_specs.elasticsearch import ElasticSearchEngineSpec

    database = _build_fake_database(
        [
            {"columns": [{"name": "a"}], "rows": [[0]], "cursor": "C1"},
            {"rows": [[1]], "cursor": "C2"},
            {},  # close
        ]
    )

    ElasticSearchEngineSpec.fetch_data_with_cursor(
        database=database,
        sql="SELECT a FROM idx",
        page_index=1,
        page_size=1,
    )

    for call in database._transport.perform_request.call_args_list:
        assert call.kwargs.get("headers") == {"Content-Type": "application/json"}


def test_opendistro_fetch_data_with_cursor_uses_opendistro_endpoints() -> None:
    """
    OpenDistro's SQL plugin historically lives at /_opendistro/_sql rather
    than /_sql. Verify the classmethod sends requests to the OpenDistro paths.
    """
    from superset.db_engine_specs.elasticsearch import OpenDistroEngineSpec

    database = _build_fake_database(
        [
            {"schema": [{"name": "a"}], "datarows": [[42]], "cursor": "OD-1"},
            {},  # close
        ]
    )

    rows, cols = OpenDistroEngineSpec.fetch_data_with_cursor(
        database=database,
        sql="SELECT a FROM idx",
        page_index=0,
        page_size=1,
    )

    assert rows == [[42]]
    assert cols == ["a"]

    calls = database._transport.perform_request.call_args_list
    assert calls[0][0][1] == "/_opendistro/_sql"
    assert calls[1][0][1] == "/_opendistro/_sql/close"


@pytest.mark.parametrize(
    "native_type,sqla_type,generic_type",
    [
        ("BYTE", "SmallInteger", "NUMERIC"),
        ("SHORT", "SmallInteger", "NUMERIC"),
        ("HALF_FLOAT", "Float", "NUMERIC"),
        ("SCALED_FLOAT", "Float", "NUMERIC"),
        ("SCALED_FLOAT(100)", "Float", "NUMERIC"),
        ("UNSIGNED_LONG", "BigInteger", "NUMERIC"),
        ("DOUBLE", None, "NUMERIC"),
        ("FLOAT", None, "NUMERIC"),
        ("INTEGER", None, "NUMERIC"),
        ("LONG", None, "NUMERIC"),
        ("BOOLEAN", None, "BOOLEAN"),
        ("DATETIME", None, "TEMPORAL"),
        ("STRING", None, "STRING"),
    ],
)
@pytest.mark.parametrize(
    "spec_name", ["ElasticSearchEngineSpec", "OpenDistroEngineSpec"]
)
def test_field_types_are_classified(
    spec_name: str, native_type: str, sqla_type: Optional[str], generic_type: str
) -> None:
    """
    Every numeric field type a reflected Elasticsearch/OpenSearch column can
    report gets a generic type, so it can be used as a numeric column.
    """
    from sqlalchemy import types

    from superset.db_engine_specs import elasticsearch
    from superset.utils.core import GenericDataType

    spec = getattr(elasticsearch, spec_name)
    column_spec = spec.get_column_spec(native_type)
    assert column_spec is not None, native_type
    assert column_spec.generic_type == GenericDataType[generic_type]
    if sqla_type:  # None: already covered by the default mappings
        assert isinstance(column_spec.sqla_type, getattr(types, sqla_type))


def test_opendistro_fetch_data_with_cursor_reads_jdbc_format_pages() -> None:
    """
    The OpenSearch SQL plugin answers in its JDBC format: ``schema`` and
    ``datarows`` on the first page, ``datarows`` on follow-up pages. Reading
    Elasticsearch's ``columns``/``rows`` keys returned an empty page.
    """
    from superset.db_engine_specs.elasticsearch import OpenDistroEngineSpec

    database = _build_fake_database(
        [
            {
                "schema": [{"name": "a"}, {"name": "COUNT(*)", "alias": "c"}],
                "datarows": [[0, 1]],
                "cursor": "OD-1",
            },
            {"datarows": [[1, 2]], "cursor": "OD-2"},
            {},  # close
        ]
    )

    rows, cols = OpenDistroEngineSpec.fetch_data_with_cursor(
        database=database,
        sql="SELECT a, COUNT(*) AS c FROM idx GROUP BY a",
        page_index=1,
        page_size=1,
    )

    assert cols == ["a", "c"]
    assert rows == [[1, 2]]


def test_opendistro_fetch_data_with_cursor_sends_no_extra_content_type() -> None:
    """
    opensearch-py sets Content-Type itself; a second one makes OpenSearch
    reject the request with "only one Content-Type header should be provided".
    """
    from superset.db_engine_specs.elasticsearch import OpenDistroEngineSpec

    database = _build_fake_database(
        [
            {"schema": [{"name": "a"}], "datarows": [[0]], "cursor": "OD-1"},
            {"datarows": [[1]], "cursor": "OD-2"},
            {},  # close
        ]
    )

    OpenDistroEngineSpec.fetch_data_with_cursor(
        database=database,
        sql="SELECT a FROM idx",
        page_index=1,
        page_size=1,
    )

    calls = database._transport.perform_request.call_args_list
    assert len(calls) == 3
    for call in calls:
        assert "headers" not in call.kwargs


def test_fetch_data_with_cursor_tolerates_column_without_name() -> None:
    """
    Column metadata comes from the remote service: an entry without ``name``
    must not raise KeyError. Alias wins, then name, then a positional label.
    """
    from superset.db_engine_specs.elasticsearch import ElasticSearchEngineSpec

    database = _build_fake_database(
        [
            {
                "columns": [{"name": "a"}, {"alias": "b"}, {"type": "long"}],
                "rows": [[1, 2, 3]],
            }
        ]
    )

    rows, cols = ElasticSearchEngineSpec.fetch_data_with_cursor(
        database=database,
        sql="SELECT a, b, c FROM idx",
        page_index=0,
        page_size=10,
    )

    assert cols == ["a", "b", "column_2"]
    assert rows == [[1, 2, 3]]


def test_fetch_page_via_cursor_forwards_explicit_empty_headers() -> None:
    """
    An explicit empty ``headers`` dict is forwarded as given; only ``None``
    omits the kwarg.
    """
    from superset.db_engine_specs.elasticsearch import _fetch_page_via_cursor

    database = _build_fake_database([{"columns": [{"name": "a"}], "rows": [[0]]}])

    _fetch_page_via_cursor(
        database=database,
        sql="SELECT a FROM idx",
        page_index=0,
        page_size=10,
        sql_path="/_sql",
        close_path="/_sql/close",
        headers={},
    )

    calls = database._transport.perform_request.call_args_list
    assert calls[0].kwargs["headers"] == {}


@pytest.mark.parametrize("page_index, expected_rows", [(2, [[2]]), (3, [])])
def test_opendistro_cursor_later_pages_and_exhaustion(
    page_index: int, expected_rows: list[list[int]]
) -> None:
    """Preserve JDBC column aliases across later pages and cursor exhaustion."""
    from superset.db_engine_specs.elasticsearch import OpenDistroEngineSpec

    database = _build_fake_database(
        [
            {
                "schema": [{"name": "COUNT(*)", "alias": "c"}],
                "datarows": [[0]],
                "cursor": "OD-1",
            },
            {"datarows": [[1]], "cursor": "OD-2"},
            {"datarows": [[2]]},
        ]
    )
    rows, columns = OpenDistroEngineSpec.fetch_data_with_cursor(
        database=database,
        sql="SELECT COUNT(*) AS c FROM idx",
        page_index=page_index,
        page_size=1,
    )
    assert rows == expected_rows
    assert columns == ["c"]
    calls = database._transport.perform_request.call_args_list
    assert len(calls) == 3
    assert calls[1].kwargs["body"] == {"cursor": "OD-1"}
    assert calls[2].kwargs["body"] == {"cursor": "OD-2"}
    assert all("headers" not in call.kwargs for call in calls)


@pytest.mark.parametrize(
    "time_grain,expected_result",
    [
        (None, "col"),
        ("PT1S", "DATE_TRUNC('second', col)"),
        ("PT1M", "DATE_TRUNC('minute', col)"),
        ("PT1H", "DATE_TRUNC('hour', col)"),
        ("P1D", "DATE_TRUNC('day', col)"),
        ("P1W", "DATE_TRUNC('week', col)"),
        ("P1M", "DATE_TRUNC('month', col)"),
        ("P3M", "DATE_TRUNC('quarter', col)"),
        ("P1Y", "DATE_TRUNC('year', col)"),
    ],
)
def test_timegrain_expressions(time_grain: Optional[str], expected_result: str) -> None:
    """
    DB Eng Specs (elasticsearch): Test time grain expressions
    """
    from superset.db_engine_specs.elasticsearch import (
        ElasticSearchEngineSpec as spec,  # noqa: N813
    )

    actual = str(
        spec.get_timestamp_expr(
            col=column("col", DateTime()), pdf=None, time_grain=time_grain
        )
    )
    assert actual == expected_result
