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

"""Unit tests for querying Explore permalinks through get_chart_data."""

import importlib
from collections.abc import Iterator
from contextlib import nullcontext
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest
from fastmcp import Client
from pydantic import ValidationError

from superset.mcp_service.chart.schemas import GetChartDataRequest
from superset.utils import json
from tests.unit_tests.mcp_service.chart.query_result_fixtures import (
    chart_data_command_result,
)

get_chart_data_module = importlib.import_module(
    "superset.mcp_service.chart.tool.get_chart_data"
)

_COMMAND = "superset.commands.explore.permalink.get.GetExplorePermalinkCommand"


def _permalink(chart_id: Any = None, **form_data: Any) -> dict[str, Any]:
    form_data = {
        "viz_type": "table",
        "datasource": "7__table",
        "all_columns": ["value"],
        **form_data,
    }
    form_data = {k: v for k, v in form_data.items() if v is not None}
    return {
        "chartId": chart_id,
        "datasourceId": 7,
        "datasourceType": "table",
        "datasource": "7__table",
        "state": {"formData": form_data, "urlParams": None},
    }


def _command_returning(value: Any) -> MagicMock:
    command = MagicMock()
    command.return_value.run.return_value = value
    return command


@pytest.fixture
def mcp_server() -> Any:
    from superset.mcp_service.app import mcp

    return mcp


@pytest.fixture
def mock_auth() -> Iterator[None]:
    """Mock MCP auth so Client.call_tool() doesn't need a real admin user."""
    with patch("superset.mcp_service.auth.get_user_from_request") as mock_get_user:
        user = Mock()
        user.id = 1
        user.username = "admin"
        user.is_guest_user = False
        mock_get_user.return_value = user
        yield


class _Spies(SimpleNamespace):
    built_form_data: list[dict[str, Any]]
    cache_reads: list[str]
    chart_lookups: list[Any]


@pytest.fixture
def spies(monkeypatch: pytest.MonkeyPatch) -> _Spies:
    """Stub everything get_chart_data needs once form_data has been resolved."""
    command_module = importlib.import_module(
        "superset.commands.chart.data.get_data_command"
    )

    class _Command:
        def __init__(self, query_context: Any) -> None: ...
        def validate(self) -> None: ...
        def run(self) -> dict[str, Any]:
            return chart_data_command_result([{"value": 1}, {"value": 2}])

    spies = _Spies(built_form_data=[], cache_reads=[], chart_lookups=[])

    def _build(form_data: dict[str, Any], *_args: Any, **_kwargs: Any) -> Any:
        spies.built_form_data.append(dict(form_data))
        return SimpleNamespace(queries=[], form_data={})

    def _find_chart(identifier: Any, **_kwargs: Any) -> Any:
        spies.chart_lookups.append(identifier)
        return SimpleNamespace(
            id=12,
            slice_name="Saved",
            viz_type="table",
            datasource_id=7,
            datasource_type="table",
            datasource=None,
            query_context=None,
            params=json.dumps({"viz_type": "table", "saved": True}),
        )

    def _cache(key: str) -> None:
        spies.cache_reads.append(key)

    monkeypatch.setattr(command_module, "ChartDataCommand", _Command)
    monkeypatch.setattr(get_chart_data_module, "get_cached_form_data", _cache)
    monkeypatch.setattr(
        get_chart_data_module, "build_query_context_from_form_data", _build
    )
    monkeypatch.setattr(
        get_chart_data_module, "set_query_context_form_data", lambda *_a: None
    )
    monkeypatch.setattr(get_chart_data_module, "find_chart_by_identifier", _find_chart)
    monkeypatch.setattr(
        get_chart_data_module,
        "validate_chart_dataset",
        lambda *_a, **_k: SimpleNamespace(is_valid=True, warnings=[], error=None),
    )
    monkeypatch.setattr(
        get_chart_data_module,
        "event_logger",
        SimpleNamespace(log_context=lambda **_kwargs: nullcontext()),
    )
    monkeypatch.setattr(
        get_chart_data_module.guest_scope, "is_guest_read", lambda: False
    )
    monkeypatch.setattr(
        get_chart_data_module.guest_scope, "guest_dashboard_id", lambda _c: None
    )
    monkeypatch.setattr(
        "superset.charts.schemas.ChartDataQueryContextSchema.load",
        lambda self, data: SimpleNamespace(form_data={}, queries=[]),
    )
    monkeypatch.setattr(
        "superset.charts.data.form_data.set_query_context_form_data",
        lambda *_a, **_k: None,
    )
    return spies


async def _call(mcp_server: Any, **request: Any) -> dict[str, Any]:
    async with Client(mcp_server) as client:
        response = await client.call_tool("get_chart_data", {"request": request})
    return json.loads(response.content[0].text)


# ---------------------------------------------------------------------------
# Request schema
# ---------------------------------------------------------------------------


def test_request_accepts_permalink_key_alone() -> None:
    request = GetChartDataRequest(permalink_key="abc123")
    assert request.permalink_key == "abc123"
    assert request.identifier is None


def test_request_extracts_key_from_permalink_url() -> None:
    request = GetChartDataRequest(
        permalink_key="https://superset.example.com/explore/p/abc123/"
    )
    assert request.permalink_key == "abc123"


def test_request_rejects_url_that_is_not_an_explore_permalink() -> None:
    with pytest.raises(ValidationError, match="Explore permalink"):
        GetChartDataRequest(
            permalink_key="https://superset.example.com/superset/dashboard/p/x/"
        )


def test_request_rejects_permalink_key_with_form_data_key() -> None:
    with pytest.raises(ValidationError, match="not both"):
        GetChartDataRequest(permalink_key="abc123", form_data_key="def456")


def test_request_requires_identifier_form_data_key_or_permalink_key() -> None:
    with pytest.raises(ValidationError, match="permalink_key"):
        GetChartDataRequest()


# ---------------------------------------------------------------------------
# Tool behavior
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_permalink_without_saved_chart_returns_data(
    app: Any, mcp_server: Any, mock_auth: Any, spies: _Spies
) -> None:
    """A permalink alone is resolved server-side; the form_data cache is unused."""
    permalink = _permalink(url_params={"region": "old"})
    permalink["state"]["urlParams"] = [("region", "west")]
    command = _command_returning(permalink)
    with patch(_COMMAND, command):
        data = await _call(mcp_server, permalink_key="abc123")

    command.assert_called_once_with("abc123")
    assert "error" not in data
    assert [row["value"] for row in data["data"]] == [1, 2]
    assert spies.cache_reads == []
    assert "permalink_key" in data["insights"][0]
    assert not any("cached form_data" in insight for insight in data["insights"])
    assert spies.chart_lookups == []
    assert spies.built_form_data[0]["viz_type"] == "table"
    assert spies.built_form_data[0]["url_params"] == {"region": "west"}


@pytest.mark.asyncio
@pytest.mark.parametrize("chart_id", [None, 12])
async def test_permalink_checks_query_datasource_before_returning_rows(
    app: Any, mcp_server: Any, mock_auth: Any, spies: _Spies, chart_id: int | None
) -> None:
    """Checking stored datasource 7 does not authorize querying datasource 99."""
    from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
    from superset.exceptions import SupersetSecurityException

    permalink = _permalink(chart_id=chart_id, datasource_id=99)
    with (
        patch(_COMMAND, _command_returning(permalink)),
        patch.object(get_chart_data_module, "set_query_context_form_data") as bind,
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand"
        ) as query,
    ):
        query.return_value.validate.side_effect = SupersetSecurityException(
            SupersetError(
                message="Access denied",
                error_type=SupersetErrorType.DATASOURCE_SECURITY_ACCESS_ERROR,
                level=ErrorLevel.ERROR,
            )
        )
        data = await _call(mcp_server, permalink_key="abc123")

    bind.assert_called_once_with(query.call_args.args[0], 99, "table")
    query.return_value.run.assert_not_called()
    assert data["error_type"] == "AccessDenied"
    assert not data.get("data")


@pytest.mark.asyncio
async def test_permalink_datasource_falls_back_to_stored_ids(
    app: Any, mcp_server: Any, mock_auth: Any, spies: _Spies
) -> None:
    """form_data without a datasource still queries the permalink's datasource."""
    permalink = _permalink(chart_id=None, datasource=None)
    with patch(_COMMAND, _command_returning(permalink)):
        data = await _call(mcp_server, permalink_key="abc123")

    assert "error" not in data
    assert spies.built_form_data[0]["datasource"] == "7__table"


@pytest.mark.asyncio
@pytest.mark.parametrize("identifier", [None, 0, ""])
async def test_permalink_of_saved_chart_queries_permalink_state(
    app: Any,
    mcp_server: Any,
    mock_auth: Any,
    spies: _Spies,
    identifier: int | str | None,
) -> None:
    """A missing or empty identifier must not skip the permalink's saved chart."""
    permalink = _permalink(chart_id=12, all_columns=["from_permalink"])
    with patch(_COMMAND, _command_returning(permalink)):
        data = await _call(mcp_server, permalink_key="abc123", identifier=identifier)

    assert "error" not in data
    assert spies.chart_lookups == [12]
    assert spies.cache_reads == []
    assert "permalink_key" in data["insights"][0]
    assert not any("cached form_data" in insight for insight in data["insights"])
    assert spies.built_form_data[0]["all_columns"] == ["from_permalink"]
    assert "saved" not in spies.built_form_data[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("identifier", [None, 12])
async def test_cache_miss_points_to_permalink_key(
    app: Any, spies: _Spies, identifier: int | None
) -> None:
    """A cache miss explains Explore links even when the saved chart is used."""
    ctx = AsyncMock()
    request = GetChartDataRequest(identifier=identifier, form_data_key="abc123")
    result = await get_chart_data_module.execute_chart_data(request, ctx)

    assert spies.cache_reads == ["abc123"]
    if identifier is None:
        assert result.error_type == "NotFound"
        assert "permalink_key" in result.error
    else:
        assert any(
            "permalink_key" in call.args[0] for call in ctx.warning.await_args_list
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["permalink_key", "form_data_key"])
@pytest.mark.parametrize("output_format", ["json", "csv", "excel"])
async def test_saved_chart_reports_explore_visualization_type(
    app: Any,
    mcp_server: Any,
    mock_auth: Any,
    spies: _Spies,
    source: str,
    output_format: str,
) -> None:
    """Switching a saved table to a pie in Explore also changes export metadata."""
    permalink = _permalink(chart_id=12, viz_type="pie")
    with (
        patch(_COMMAND, _command_returning(permalink)),
        patch.object(
            get_chart_data_module,
            "get_cached_form_data",
            return_value=json.dumps(permalink["state"]["formData"]),
        ),
    ):
        data = await _call(
            mcp_server, identifier=12, format=output_format, **{source: "abc123"}
        )

    assert data["chart_type"] == "pie"
    if output_format == "json":
        assert "Chart 'Saved' (pie)" in data["summary"]
    else:
        assert data["format"] == output_format


@pytest.mark.asyncio
async def test_permalink_string_chart_id_is_normalized(
    app: Any, mcp_server: Any, mock_auth: Any, spies: _Spies
) -> None:
    """chartId comes from client-supplied formData.slice_id and may be a string."""
    permalink = _permalink(chart_id="12", all_columns=["from_permalink"])
    with patch(_COMMAND, _command_returning(permalink)) as command:
        data = await _call(mcp_server, permalink_key="abc123", identifier=12)

    command.assert_called_once_with("abc123")
    assert "error" not in data
    assert spies.chart_lookups == [12]
    assert spies.built_form_data[0]["all_columns"] == ["from_permalink"]
    assert "saved" not in spies.built_form_data[0]


@pytest.mark.asyncio
async def test_permalink_of_another_chart_is_rejected(
    app: Any, mcp_server: Any, mock_auth: Any, spies: _Spies
) -> None:
    with patch(_COMMAND, _command_returning(_permalink(chart_id=99))):
        data = await _call(mcp_server, permalink_key="abc123", identifier=12)

    assert data["error_type"] == "PermalinkChartMismatch"
    assert "99" in data["error"]
    assert spies.built_form_data == []


@pytest.mark.asyncio
async def test_unsaved_permalink_is_not_merged_into_a_chart(
    app: Any, mcp_server: Any, mock_auth: Any, spies: _Spies
) -> None:
    with patch(_COMMAND, _command_returning(_permalink(chart_id=None))):
        data = await _call(mcp_server, permalink_key="abc123", identifier=12)

    assert data["error_type"] == "PermalinkChartMismatch"
    assert "unsaved" in data["error"]
    assert spies.built_form_data == []


@pytest.mark.asyncio
async def test_unknown_permalink_returns_a_clear_error(
    app: Any, mcp_server: Any, mock_auth: Any, spies: _Spies
) -> None:
    """An unknown key is not reported as an expired form_data cache."""
    with patch(_COMMAND, _command_returning(None)):
        data = await _call(mcp_server, permalink_key="nope")

    assert data["error_type"] == "NotFound"
    assert "permalink" in data["error"]
    assert "cache" not in data["error"]
    assert spies.built_form_data == []


@pytest.mark.asyncio
async def test_permalink_access_denied(
    app: Any, mcp_server: Any, mock_auth: Any, spies: _Spies
) -> None:
    from superset.commands.chart.exceptions import ChartAccessDeniedError

    command = MagicMock()
    command.return_value.run.side_effect = ChartAccessDeniedError()
    with patch(_COMMAND, command):
        data = await _call(mcp_server, permalink_key="abc123")

    assert data["error_type"] == "PermalinkAccessDenied"
    assert spies.built_form_data == []


@pytest.mark.asyncio
async def test_permalink_is_not_available_to_embedded_guests(
    app: Any,
    mcp_server: Any,
    mock_auth: Any,
    spies: _Spies,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        get_chart_data_module.guest_scope, "is_guest_read", lambda: True
    )
    command = _command_returning(_permalink(chart_id=None))
    with patch(_COMMAND, command):
        data = await _call(mcp_server, permalink_key="abc123")

    assert data["error_type"] == "PermalinkAccessDenied"
    command.assert_not_called()


@pytest.mark.asyncio
async def test_permalink_chart_no_longer_exists(
    app: Any, mcp_server: Any, mock_auth: Any, spies: _Spies
) -> None:
    """A deleted chart does not mean the permalink key is malformed."""
    from superset.commands.chart.exceptions import ChartNotFoundError

    with patch(_COMMAND) as command:
        command.return_value.run.side_effect = ChartNotFoundError()
        data = await _call(mcp_server, permalink_key="abc123")

    assert data["error_type"] == "NotFound"
    assert not spies.built_form_data


@pytest.mark.asyncio
async def test_permalink_semantic_layers_disabled(
    app: Any, mcp_server: Any, mock_auth: Any, spies: _Spies
) -> None:
    """Keep the typed semantic-layer refusal during permalink lookup."""
    from superset.semantic_layers.access import SemanticLayersDisabledError

    with patch(_COMMAND) as command:
        command.return_value.run.side_effect = SemanticLayersDisabledError()
        data = await _call(mcp_server, permalink_key="abc123")

    assert data["error_type"] == "SemanticLayersDisabledError"
    assert not spies.built_form_data
