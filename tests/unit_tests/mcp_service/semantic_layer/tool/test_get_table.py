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

"""Unit tests for the get_table MCP tool."""

from __future__ import annotations

import asyncio
import importlib
from collections.abc import Generator
from contextlib import nullcontext
from datetime import datetime, timezone
from decimal import Decimal
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import numpy as np
import pandas as pd
import pyarrow as pa
import pytest
import pytz
from dateutil import tz as dateutil_tz
from fastmcp import Client, FastMCP
from fastmcp.client.client import CallToolResult
from flask import current_app
from sqlalchemy.exc import SQLAlchemyError
from superset_core.semantic_layers.errors import (
    SemanticBackendError,
    SemanticQueryErrorCode,
    SemanticResultCompletenessError as ProviderResultCompletenessError,
)
from superset_core.semantic_layers.transport import (
    ProviderRequestError,
    ProviderRequestFailure,
)
from superset_core.semantic_layers.types import Dimension, Grains

from superset.commands.chart.exceptions import (
    ChartDataQueryFailedError,
    ChartDataQueryValidationError,
)
from superset.commands.exceptions import CommandException
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import (
    OAuth2Error,
    QueryObjectValidationError,
    SemanticResultCompletenessError,
    SupersetErrorException,
    SupersetSecurityException,
)
from superset.extensions import security_manager
from superset.mcp_service.app import mcp
from superset.mcp_service.semantic_layer.schemas import (
    GetTableRequest,
    GetTableResponse,
    SemanticLayerError,
)
from superset.security.guest_token import GuestToken, GuestTokenRlsRule, GuestUser
from superset.semantic_layers.dimension_resolution import UnrelatedFieldsError
from superset.semantic_layers.exceptions import (
    execute_semantic_query,
    provider_code,
    rejection_message,
    SemanticLayerQueryRejectedError,
)
from superset.semantic_layers.models import SemanticView
from superset.utils import json
from superset.utils.core import GenericDataType
from tests.unit_tests.mcp_service.chart.query_result_fixtures import (
    chart_data_command_result,
    HostileTimezone,
)


class HostileRuntimeError(RuntimeError):
    calls = 0

    def __str__(self) -> str:
        type(self).calls += 1
        return "round21-hostile-runtime-secret"

    def __repr__(self) -> str:
        type(self).calls += 1
        return "round21-hostile-runtime-secret"


get_table_module: ModuleType = importlib.import_module(
    "superset.mcp_service.semantic_layer.tool.get_table"
)


def _caused_by(error: Exception, cause: Exception) -> Exception:
    """Chain two exceptions as ``raise error from cause`` does."""
    error.__cause__ = cause
    return error


@pytest.fixture
def mcp_server() -> FastMCP:
    return mcp


@pytest.fixture(autouse=True)
def mock_auth() -> Generator[MagicMock, None, None]:
    with (
        patch("superset.mcp_service.auth.get_user_from_request") as mock_get_user,
        patch.object(
            get_table_module,
            "user_can_view_data_model_metadata",
            return_value=True,
        ),
    ):
        mock_user = Mock()
        mock_user.id = 1
        mock_user.username = "admin"
        mock_get_user.return_value = mock_user
        yield mock_get_user


def _semantic_error_at_test_limit(limit: int) -> SemanticLayerError:
    timestamp = datetime(2026, 9, 3, tzinfo=timezone.utc)
    empty = SemanticLayerError(message="", error_type="", timestamp=timestamp)
    remaining = limit - len(empty.model_dump_json().encode())
    response = SemanticLayerError(
        message="x" * (remaining // 2),
        error_type="e" * (remaining % 2),
        timestamp=timestamp,
    )
    assert len(response.model_dump_json().encode()) == limit
    return response


@pytest.mark.asyncio
@pytest.mark.parametrize("extra_byte", [False, True], ids=["exact", "plus-one"])
async def test_get_table_mcp_entry_preflights_every_error_return(
    mcp_server: FastMCP,
    monkeypatch: pytest.MonkeyPatch,
    extra_byte: bool,
) -> None:
    """The public union preserves an exact error and bounds the next byte."""
    query_result_module = importlib.import_module(
        "superset.mcp_service.chart.query_result"
    )
    limit = 4 * 1024
    monkeypatch.setattr(query_result_module, "MAX_QUERY_RESULT_VALUE_BYTES", limit)
    response = _semantic_error_at_test_limit(limit)
    if extra_byte:
        response.error_type += "e"

    async def error_result(*_args: Any, **_kwargs: Any) -> SemanticLayerError:
        return response

    monkeypatch.setattr(get_table_module, "_get_table", error_result)
    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_table", {"request": {"dataset_id": 42, "metrics": ["revenue"]}}
        )

    returned = SemanticLayerError.model_validate(json.loads(result.content[0].text))
    if extra_byte:
        assert returned.error_type == "InvalidQueryResult"
        assert len(returned.model_dump_json().encode()) < 1_000
    else:
        assert returned.error_type == response.error_type
        assert returned.message == response.message


@pytest.mark.asyncio
async def test_get_table_mcp_entry_bounds_dynamic_command_error(
    mcp_server: FastMCP,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A dynamically amplified command error cannot bypass the finalizer."""
    query_result_module = importlib.import_module(
        "superset.mcp_service.chart.query_result"
    )
    limit = 4 * 1024
    monkeypatch.setattr(query_result_module, "MAX_QUERY_RESULT_VALUE_BYTES", limit)
    monkeypatch.setattr(
        get_table_module,
        "_run_get_table_query",
        AsyncMock(side_effect=CommandException("dynamic:" + "x" * limit)),
    )

    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_table", {"request": {"dataset_id": 42, "metrics": ["revenue"]}}
        )

    returned = SemanticLayerError.model_validate(json.loads(result.content[0].text))
    assert returned.error_type == "QueryError"
    assert len(returned.model_dump_json().encode()) < 4_096


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure",
    [
        ChartDataQueryFailedError(
            'Error: relation "secret_schema.payroll" does not exist; password=hunter2'
        ),
        SQLAlchemyError("SELECT ssn FROM users WHERE password=hunter2"),
    ],
)
@pytest.mark.parametrize("guest", [True, False])
async def test_get_table_dataset_error_uses_http_guest_rule_without_context_leak(
    app_context: None,
    monkeypatch: pytest.MonkeyPatch,
    failure: Exception,
    guest: bool,
) -> None:
    """Dataset errors follow HTTP's principal rule; context stays diagnostic-only."""
    ctx: MagicMock = MagicMock()
    ctx.info = AsyncMock()
    ctx.error = AsyncMock()
    monkeypatch.setattr(
        "superset.utils.error_sanitization.is_sanitization_required",
        lambda: guest,
    )
    monkeypatch.setattr(
        get_table_module, "_run_get_table_query", AsyncMock(side_effect=failure)
    )

    response: SemanticLayerError = await get_table_module._get_table(
        GetTableRequest(dataset_id=42, metrics=["revenue"]), ctx
    )
    wire: str = response.model_dump_json()
    context: str = str(ctx.info.await_args_list) + str(ctx.error.await_args_list)

    assert response.error_code == "GENERIC_DB_ENGINE_ERROR"
    if guest:
        assert "secret_schema" not in wire
        assert "hunter2" not in wire
        assert "SELECT ssn" not in wire
    else:
        assert "hunter2" in wire
    assert "secret_schema" not in context
    assert "hunter2" not in context
    assert "SELECT ssn" not in context


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure,expected_code,expected_type,expected_message",
    [
        (
            ChartDataQueryFailedError("snowflake://user:token@acct"),
            "GENERIC_BACKEND_ERROR",
            "QueryError",
            "An error occurred while fetching the data.",
        ),
        (
            SemanticLayerQueryRejectedError(SemanticQueryErrorCode.INVALID_FILTER),
            "INVALID_FILTER",
            "QueryValidationError",
            rejection_message(SemanticQueryErrorCode.INVALID_FILTER),
        ),
        (
            # A provider's UNRELATED_FIELDS rejection, as execute_semantic_query
            # converts it, reaches MCP with the host's guidance.
            SemanticLayerQueryRejectedError(SemanticQueryErrorCode.UNRELATED_FIELDS),
            "UNRELATED_FIELDS",
            "QueryValidationError",
            "The selected metrics, dimensions and filters can't be combined in one "
            "query because the semantic view doesn't relate them. Remove a field "
            "or filter, or chart the metrics separately, then try again.",
        ),
        (
            # A range off the metric's period boundaries: the caller learns to
            # pick whole periods instead of dropping the range.
            SemanticLayerQueryRejectedError(
                SemanticQueryErrorCode.UNALIGNED_TIME_RANGE
            ),
            "UNALIGNED_TIME_RANGE",
            "QueryValidationError",
            "This metric can only be filtered on whole time periods, such as whole "
            "days or months. Choose a time range that starts and ends on those "
            "period boundaries, for example a calendar range such as "
            '"previous calendar month" or "previous calendar year", or remove the '
            "time range. A filter with <= or > on a date or time must use >= and "
            "< on period starts instead, for example < 2024-02-01 rather than "
            "<= 2024-01-31.",
        ),
        (
            # A provider's result-limit refusal is expected and keeps host text,
            # rather than the masked GENERIC_BACKEND_ERROR of a provider fault.
            SemanticLayerQueryRejectedError(
                SemanticQueryErrorCode.RESULT_LIMIT_EXCEEDED
            ),
            "RESULT_LIMIT_EXCEEDED",
            "QueryValidationError",
            "This query asks for more rows than this semantic provider can "
            "return. Request fewer rows, add filters, or go back to an earlier "
            "page.",
        ),
        (
            QueryObjectValidationError("The selected column is invalid."),
            "INVALID_QUERY",
            "ValidationError",
            "The selected column is invalid.",
        ),
        (
            # The host's own refusal of an unreachable field keeps the code of
            # that refusal, and its text names the field to change.
            UnrelatedFieldsError(
                "'region' can't be reached from the selected metrics. "
                "Remove it, or choose a dimension these metrics share."
            ),
            "UNRELATED_FIELDS",
            "ValidationError",
            "'region' can't be reached from the selected metrics. "
            "Remove it, or choose a dimension these metrics share.",
        ),
        (
            # The same refusal as the chart-data command re-raises it.
            _caused_by(
                ChartDataQueryValidationError("Error: 'region' can't be reached."),
                UnrelatedFieldsError("'region' can't be reached."),
            ),
            "UNRELATED_FIELDS",
            "ValidationError",
            "'region' can't be reached.",
        ),
    ],
)
async def test_get_table_semantic_error_classifies_without_provider_text(
    app_context: None,
    monkeypatch: pytest.MonkeyPatch,
    failure: Exception,
    expected_code: str,
    expected_type: str,
    expected_message: str,
) -> None:
    """Semantic rejections and faults have distinct, host-owned envelopes."""
    ctx: MagicMock = MagicMock()
    ctx.info = AsyncMock()
    ctx.error = AsyncMock()
    monkeypatch.setattr(get_table_module, "is_semantic_layers_enabled", lambda: True)
    monkeypatch.setattr(
        get_table_module, "_run_get_table_query", AsyncMock(side_effect=failure)
    )

    response: SemanticLayerError = await get_table_module._get_table(
        GetTableRequest(view_id=5, metrics=["bookings"]), ctx
    )
    context: str = str(ctx.info.await_args_list) + str(ctx.error.await_args_list)

    assert response.error_code == expected_code
    assert response.error_type == expected_type
    assert response.error == expected_message
    assert "token=abc" not in context
    assert "snowflake://" not in context
    assert "token=abc" not in response.model_dump_json()
    assert "snowflake://" not in response.model_dump_json()


@pytest.mark.asyncio
async def test_get_table_rewraps_host_signal_raised_inside_provider(
    app_context: None,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A chart command wrapper cannot relay a provider host-signal cause."""
    caplog.set_level("DEBUG")
    with pytest.raises(QueryObjectValidationError) as captured:
        execute_semantic_query(
            MagicMock(side_effect=QueryObjectValidationError("token=abc"))
        )
    provider_error: QueryObjectValidationError = captured.value
    failure: ChartDataQueryValidationError = ChartDataQueryValidationError(
        "Error: token=abc"
    )
    failure.__cause__ = provider_error
    ctx: MagicMock = MagicMock()
    ctx.info = AsyncMock()
    ctx.error = AsyncMock()
    monkeypatch.setattr(get_table_module, "is_semantic_layers_enabled", lambda: True)
    monkeypatch.setattr(
        get_table_module, "_run_get_table_query", AsyncMock(side_effect=failure)
    )

    response: SemanticLayerError = await get_table_module._get_table(
        GetTableRequest(view_id=5, metrics=["bookings"]), ctx
    )

    assert response.error_code == "GENERIC_BACKEND_ERROR"
    assert response.error_type == "QueryError"
    assert "token=abc" not in response.model_dump_json()
    assert "token=abc" not in str(ctx.info.await_args_list)
    assert "token=abc" not in str(ctx.error.await_args_list)
    assert "token=abc" not in caplog.text


@pytest.mark.usefixtures("semantic_layers_enabled")
@pytest.mark.asyncio
async def test_get_table_preserves_host_completeness_guidance(
    app_context: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The translated completeness error keeps its fixed recovery guidance."""
    provider_error: ProviderResultCompletenessError = ProviderResultCompletenessError(
        "incomplete"
    )
    provider_error.__cause__ = RuntimeError("password=hunter2")
    with pytest.raises(SemanticResultCompletenessError) as captured:
        execute_semantic_query(MagicMock(side_effect=provider_error))
    monkeypatch.setattr(
        "superset.utils.error_sanitization.is_sanitization_required",
        lambda: True,
    )
    monkeypatch.setattr(
        get_table_module,
        "_run_get_table_query",
        AsyncMock(side_effect=captured.value),
    )
    ctx: MagicMock = MagicMock()
    ctx.info = AsyncMock()
    ctx.error = AsyncMock()

    response: SemanticLayerError = await get_table_module._get_table(
        GetTableRequest(view_id=5, metrics=["bookings"]), ctx
    )

    assert response.error_code == "INVALID_QUERY"
    assert response.error_type == "ValidationError"
    assert "Narrow the time range" in response.error
    assert "hunter2" not in response.model_dump_json()
    assert "hunter2" not in str(ctx.error.await_args_list)


@pytest.mark.usefixtures("semantic_layers_enabled")
@pytest.mark.asyncio
@pytest.mark.parametrize("shape", ["direct_host", "subclass"])
async def test_get_table_does_not_trust_provider_host_completeness_shapes(
    app_context: None,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    shape: str,
) -> None:
    """Only the exact host-translated error may keep completeness guidance."""
    caplog.set_level("DEBUG")
    core_error: ProviderResultCompletenessError = ProviderResultCompletenessError(
        "incomplete"
    )
    if shape == "direct_host":
        host_error: SemanticResultCompletenessError = SemanticResultCompletenessError(
            "incomplete"
        )
        host_error.args = ("password=hunter2",)
        with pytest.raises(SemanticResultCompletenessError) as captured:
            with provider_code():
                raise host_error from core_error
        failure: SemanticResultCompletenessError = captured.value
    else:

        class ProviderCompletenessSubclassError(SemanticResultCompletenessError):
            """A provider-controlled host-class subtype."""

        failure = ProviderCompletenessSubclassError("incomplete")
        failure.args = ("password=hunter2",)
        with pytest.raises(ProviderResultCompletenessError) as captured_core:
            with provider_code():
                raise core_error
        failure.__cause__ = captured_core.value

    monkeypatch.setattr(
        "superset.utils.error_sanitization.is_sanitization_required",
        lambda: True,
    )
    monkeypatch.setattr(
        get_table_module,
        "_run_get_table_query",
        AsyncMock(side_effect=failure),
    )
    ctx: MagicMock = MagicMock()
    ctx.info = AsyncMock()
    ctx.error = AsyncMock()

    response: SemanticLayerError = await get_table_module._get_table(
        GetTableRequest(view_id=5, metrics=["bookings"]), ctx
    )

    assert response.error_code == "GENERIC_BACKEND_ERROR"
    assert "hunter2" not in response.model_dump_json()
    assert "hunter2" not in str(ctx.error.await_args_list)
    assert "hunter2" not in caplog.text


@pytest.mark.usefixtures("semantic_layers_enabled")
@pytest.mark.asyncio
async def test_get_table_rewraps_provider_compatibility_host_signal(
    app_context: None,
    temporal_view: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Compatibility discovery cannot pass a provider's host-class text through."""
    temporal_view._compat_selection.return_value = (set(), set())
    temporal_view.implementation.get_compatible_dimensions.side_effect = (
        QueryObjectValidationError("password=hunter2")
    )
    temporal_view.get_compatible_dimensions.side_effect = (
        lambda metrics, dimensions, grains=None: sorted(
            dimension.name
            for dimension in SemanticView.get_compatible_dimension_metadata(
                temporal_view, metrics, dimensions, grains
            )
        )
    )
    ctx: MagicMock = MagicMock()
    ctx.info = AsyncMock()
    ctx.error = AsyncMock()
    ctx.report_progress = AsyncMock()
    monkeypatch.setattr(get_table_module, "execute_tabular_query", MagicMock())

    response: SemanticLayerError = await get_table_module._get_table(
        GetTableRequest(
            view_id=5,
            metrics=["bookings"],
            dimensions=["country_name"],
        ),
        ctx,
    )

    assert response.error_code == "GENERIC_BACKEND_ERROR"
    assert "hunter2" not in response.model_dump_json()
    assert "hunter2" not in str(ctx.error.await_args_list)
    temporal_view.implementation.get_compatible_dimensions.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("guest", [True, False])
async def test_get_table_dataset_validation_uses_http_guest_rule(
    app_context: None,
    monkeypatch: pytest.MonkeyPatch,
    guest: bool,
) -> None:
    """Dataset validation details follow the same principal rule as HTTP."""
    failure: ChartDataQueryValidationError = ChartDataQueryValidationError(
        "Error: secret_schema.payroll"
    )
    failure.__cause__ = QueryObjectValidationError("secret_schema.payroll")
    monkeypatch.setattr(
        "superset.utils.error_sanitization.is_sanitization_required",
        lambda: guest,
    )
    monkeypatch.setattr(
        get_table_module, "_run_get_table_query", AsyncMock(side_effect=failure)
    )
    ctx: MagicMock = MagicMock()
    ctx.info = AsyncMock()
    ctx.error = AsyncMock()

    response: SemanticLayerError = await get_table_module._get_table(
        GetTableRequest(dataset_id=42, metrics=["revenue"]), ctx
    )

    assert response.error_code == "INVALID_QUERY"
    assert ("secret_schema.payroll" in response.error) is not guest
    assert "secret_schema.payroll" not in str(ctx.error.await_args_list)


@pytest.mark.asyncio
@pytest.mark.parametrize("guest", [True, False])
async def test_get_table_dataset_error_exception_uses_http_guest_rule(
    app_context: None,
    monkeypatch: pytest.MonkeyPatch,
    guest: bool,
) -> None:
    """Unsafe Superset error types retain diagnostics for signed-in users."""
    failure: SupersetErrorException = SupersetErrorException(
        SupersetError(
            message="secret_schema.payroll",
            error_type=SupersetErrorType.CONNECTION_INVALID_PASSWORD_ERROR,
            level=ErrorLevel.ERROR,
        )
    )
    monkeypatch.setattr(
        "superset.utils.error_sanitization.is_sanitization_required",
        lambda: guest,
    )
    monkeypatch.setattr(
        get_table_module, "_run_get_table_query", AsyncMock(side_effect=failure)
    )
    ctx: MagicMock = MagicMock()
    ctx.info = AsyncMock()
    ctx.error = AsyncMock()

    response: SemanticLayerError = await get_table_module._get_table(
        GetTableRequest(dataset_id=42, metrics=["revenue"]), ctx
    )

    assert response.error_code == (
        "GENERIC_BACKEND_ERROR" if guest else "CONNECTION_INVALID_PASSWORD_ERROR"
    )
    assert ("secret_schema.payroll" in response.error) is not guest
    assert "secret_schema.payroll" not in str(ctx.error.await_args_list)


@pytest.mark.usefixtures("semantic_layers_enabled")
@pytest.mark.asyncio
@pytest.mark.parametrize("failure_point", ["selection_version", "dimensions"])
async def test_get_table_rewraps_provider_resolution_host_signals(
    temporal_view: MagicMock,
    failure_point: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Provider calls during view resolution cannot emit host-class secrets."""
    caplog.set_level("DEBUG")
    provider_error: QueryObjectValidationError = QueryObjectValidationError(
        "password=hunter2"
    )
    if failure_point == "selection_version":
        temporal_view.implementation.validate_selection_version.side_effect = (
            provider_error
        )
    else:
        temporal_view.implementation.get_dimensions.side_effect = provider_error
    ctx: MagicMock = MagicMock()
    ctx.info = AsyncMock()
    ctx.error = AsyncMock()
    ctx.report_progress = AsyncMock()

    response: SemanticLayerError = await get_table_module._get_table(
        GetTableRequest(view_id=5, metrics=["bookings"]), ctx
    )

    assert response.error_code == "GENERIC_BACKEND_ERROR"
    assert "hunter2" not in response.model_dump_json()
    assert "hunter2" not in str(ctx.error.await_args_list)
    assert "hunter2" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("guest", [True, False])
async def test_get_table_protocol_dataset_error_respects_guest_rule(
    mcp_server: FastMCP,
    monkeypatch: pytest.MonkeyPatch,
    guest: bool,
) -> None:
    """The serialized MCP response keeps the same guest diagnostic boundary."""
    monkeypatch.setattr(
        "superset.utils.error_sanitization.is_sanitization_required",
        lambda: guest,
    )
    monkeypatch.setattr(
        get_table_module,
        "_run_get_table_query",
        AsyncMock(side_effect=SQLAlchemyError("password=hunter2")),
    )

    async with Client(mcp_server) as client:
        result: CallToolResult = await client.call_tool(
            "get_table", {"request": {"dataset_id": 42, "metrics": ["revenue"]}}
        )
    response: SemanticLayerError = SemanticLayerError.model_validate(
        json.loads(result.content[0].text)
    )

    assert response.error_code == "GENERIC_DB_ENGINE_ERROR"
    assert response.error_type == "QueryError"
    assert ("hunter2" in response.error) is not guest


@pytest.mark.usefixtures("semantic_layers_enabled")
@pytest.mark.asyncio
async def test_get_table_semantic_error_envelope_is_generic(
    temporal_view: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A semantic failed-payload string cannot take the dataset text rule."""
    caplog.set_level("DEBUG")
    monkeypatch.setattr(
        get_table_module,
        "execute_tabular_query",
        lambda *_args, **_kwargs: {"queries": [{"error": "token=abc"}]},
    )
    ctx: MagicMock = MagicMock()
    ctx.info = AsyncMock()
    ctx.error = AsyncMock()
    ctx.report_progress = AsyncMock()
    ctx.debug = AsyncMock()

    response: SemanticLayerError = await get_table_module._get_table(
        GetTableRequest(view_id=5, metrics=["bookings"]), ctx
    )

    assert response.error_code == "GENERIC_BACKEND_ERROR"
    assert response.error_type == "QueryError"
    assert "token=abc" not in response.model_dump_json()
    assert "token=abc" not in caplog.text


@pytest.mark.usefixtures("semantic_layers_enabled")
@pytest.mark.asyncio
async def test_get_table_provider_oauth_error_uses_semantic_fault_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A provider-raised OAuth host class keeps a generic semantic fault code."""
    with pytest.raises(OAuth2Error) as captured:
        with provider_code():
            raise OAuth2Error("token=abc")
    monkeypatch.setattr(
        get_table_module,
        "_run_get_table_query",
        AsyncMock(side_effect=captured.value),
    )
    ctx: MagicMock = MagicMock()
    ctx.info = AsyncMock()
    ctx.error = AsyncMock()

    response: SemanticLayerError = await get_table_module._get_table(
        GetTableRequest(view_id=5, metrics=["bookings"]), ctx
    )

    assert response.error_code == "GENERIC_BACKEND_ERROR"
    assert "token=abc" not in response.model_dump_json()


def test_get_table_selection_validation_does_not_echo_provider_override() -> None:
    """Selection-version refusal is a host message even for overridden methods."""
    view: MagicMock = _make_view()
    view.implementation.validate_selection_version.side_effect = ValueError(
        "password=hunter2"
    )
    with patch(
        "superset.daos.semantic_layer.SemanticViewDAO.find_by_id", return_value=view
    ):
        response: SemanticLayerError = get_table_module._resolve_external_view(
            GetTableRequest(view_id=5, metrics=["bookings"])
        )

    assert response.error_code == "INVALID_QUERY"
    assert response.error_type == "ValidationError"
    assert "hunter2" not in response.model_dump_json()


@pytest.mark.asyncio
async def test_get_table_failure_envelope_uses_public_error_contract(
    app_context: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed payload cannot bypass the same guest-facing error contract."""
    ctx: MagicMock = MagicMock()
    ctx.info = AsyncMock()
    ctx.error = AsyncMock()
    ctx.report_progress = AsyncMock()
    ctx.debug = AsyncMock()
    monkeypatch.setattr(
        "superset.utils.error_sanitization.is_sanitization_required",
        lambda: True,
    )
    monkeypatch.setattr(
        get_table_module,
        "_resolve_builtin_dataset",
        lambda _request: get_table_module._ResolvedDatasource(
            display_name="orders",
            time_col=None,
            valid_columns=set(),
            valid_metrics={"revenue"},
        ),
    )
    monkeypatch.setattr(
        get_table_module,
        "execute_tabular_query",
        lambda *_args, **_kwargs: {"queries": [{"error": "password=hunter2"}]},
    )

    response: SemanticLayerError = await get_table_module._get_table(
        GetTableRequest(dataset_id=42, metrics=["revenue"]), ctx
    )

    assert response.error_code == "GENERIC_DB_ENGINE_ERROR"
    assert "hunter2" not in response.model_dump_json()
    assert "hunter2" not in str(ctx.info.await_args_list)
    assert "hunter2" not in str(ctx.error.await_args_list)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure_point", ["before_await", "metadata_permission", "selection_helper"]
)
async def test_get_table_mcp_entry_bounds_uncaught_dynamic_exception(
    mcp_server: FastMCP,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    failure_point: str,
) -> None:
    """Uncaught producer failures become one finalized, fixed-schema error."""
    secret = "round20-semantic-secret-" + "x" * (20 * 1024)

    if failure_point == "before_await":

        def fail_before_await(*_args: Any, **_kwargs: Any) -> None:
            raise RuntimeError(secret)

        monkeypatch.setattr(get_table_module, "_get_table", fail_before_await)
    elif failure_point == "metadata_permission":
        monkeypatch.setattr(
            get_table_module,
            "user_can_view_data_model_metadata",
            MagicMock(side_effect=RuntimeError(secret)),
        )
    else:
        monkeypatch.setattr(
            get_table_module,
            "_validate_datasource_selection",
            MagicMock(side_effect=RuntimeError(secret)),
        )

    original_finalizer = get_table_module.finalize_get_table_response
    finalizer = MagicMock(wraps=original_finalizer)
    log_exception = MagicMock(wraps=get_table_module.logger.exception)
    caplog.set_level("ERROR", logger=get_table_module.__name__)
    monkeypatch.setattr(get_table_module, "finalize_get_table_response", finalizer)
    monkeypatch.setattr(get_table_module.logger, "exception", log_exception)

    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_table", {"request": {"dataset_id": 42, "metrics": ["revenue"]}}
        )

    assert isinstance(result.structured_content, dict)
    payload = result.structured_content.get("result", result.structured_content)
    returned = SemanticLayerError.model_validate(payload)
    wire = returned.model_dump_json().encode()
    assert returned.error_type == "InternalError"
    assert returned.message == (
        "An internal error occurred while querying the semantic table."
    )
    assert payload["message"] == returned.message
    assert payload["error"] == returned.message
    assert len(wire) < 1_000
    assert secret.encode() not in wire
    assert secret not in repr(result.structured_content)
    assert secret not in "".join(
        block.text for block in result.content if hasattr(block, "text")
    )
    finalizer.assert_called_once()
    log_exception.assert_called_once_with(
        "Unhandled exception while querying a semantic table", exc_info=False
    )
    assert secret not in repr(log_exception.call_args)
    assert "Unhandled exception while querying a semantic table" in caplog.text
    assert secret not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure_stage", ["runtime-error", "context-enter", "context-exit"]
)
async def test_get_table_contains_hostile_unexpected_failures_without_hooks(
    mcp_server: FastMCP,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    failure_stage: str,
) -> None:
    """Unexpected inner-stage failures reach the fixed public containment layer."""
    failure = HostileRuntimeError("stored-secret")
    if failure_stage == "runtime-error":
        monkeypatch.setattr(
            get_table_module,
            "_resolve_builtin_dataset",
            MagicMock(side_effect=failure),
        )
    else:

        class FailingContextManager:
            def __enter__(self) -> None:
                if failure_stage == "context-enter":
                    raise failure

            def __exit__(self, *_args: Any) -> None:
                if failure_stage == "context-exit":
                    raise failure

        monkeypatch.setattr(
            get_table_module,
            "event_logger",
            SimpleNamespace(log_context=lambda **_kwargs: FailingContextManager()),
        )

    original_finalizer = get_table_module.finalize_get_table_response
    finalizer = MagicMock(wraps=original_finalizer)
    log_exception = MagicMock(wraps=get_table_module.logger.exception)
    monkeypatch.setattr(get_table_module, "finalize_get_table_response", finalizer)
    monkeypatch.setattr(get_table_module.logger, "exception", log_exception)
    caplog.set_level("ERROR", logger=get_table_module.__name__)
    HostileRuntimeError.calls = 0

    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_table", {"request": {"dataset_id": 42, "metrics": ["revenue"]}}
        )

    assert isinstance(result.structured_content, dict)
    payload = result.structured_content.get("result", result.structured_content)
    returned = SemanticLayerError.model_validate(payload)
    wire = returned.model_dump_json().encode()
    assert returned.error_type == "InternalError"
    assert len(wire) < 1_000
    assert "stored-secret" not in repr(result.structured_content)
    assert "round21-hostile" not in caplog.text
    assert HostileRuntimeError.calls == 0
    finalizer.assert_called_once()
    log_exception.assert_called_once_with(
        "Unhandled exception while querying a semantic table", exc_info=False
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("failure_stage", ["finalizer", "logger"])
async def test_get_table_contains_finalizer_and_logger_failures(
    mcp_server: FastMCP,
    monkeypatch: pytest.MonkeyPatch,
    failure_stage: str,
) -> None:
    """Containment remains structured when its finalizer or logger fails."""
    hostile = HostileRuntimeError("stored-secret")
    if failure_stage == "finalizer":

        async def known_result(*_args: Any, **_kwargs: Any) -> SemanticLayerError:
            return SemanticLayerError.create(error="known", error_type="KnownError")

        monkeypatch.setattr(get_table_module, "_get_table", known_result)
        finalizer = MagicMock(side_effect=hostile)
        monkeypatch.setattr(get_table_module, "finalize_get_table_response", finalizer)
    else:

        def producer_failure(*_args: Any, **_kwargs: Any) -> None:
            raise hostile

        monkeypatch.setattr(get_table_module, "_get_table", producer_failure)
        original_finalizer = get_table_module.finalize_get_table_response
        finalizer = MagicMock(wraps=original_finalizer)
        monkeypatch.setattr(get_table_module, "finalize_get_table_response", finalizer)
        monkeypatch.setattr(
            get_table_module.logger,
            "exception",
            MagicMock(side_effect=RuntimeError("logger-secret")),
        )
    HostileRuntimeError.calls = 0

    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_table", {"request": {"dataset_id": 42, "metrics": ["revenue"]}}
        )

    assert isinstance(result.structured_content, dict)
    payload = result.structured_content.get("result", result.structured_content)
    returned = SemanticLayerError.model_validate(payload)
    wire = returned.model_dump_json().encode()
    assert returned.error_type == "InternalError"
    assert len(wire) < 1_000
    assert b"stored-secret" not in wire
    assert b"logger-secret" not in wire
    assert HostileRuntimeError.calls == 0
    finalizer.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "system_failure",
    [asyncio.CancelledError(), KeyboardInterrupt(), SystemExit(), GeneratorExit()],
)
async def test_get_table_preserves_base_exception_propagation(
    monkeypatch: pytest.MonkeyPatch,
    system_failure: BaseException,
) -> None:
    """The public containment boundary catches Exception, not BaseException."""
    from superset.mcp_service.semantic_layer.schemas import GetTableRequest

    def fail(*_args: Any, **_kwargs: Any) -> None:
        raise system_failure

    monkeypatch.setattr(get_table_module, "_get_table", fail)
    with pytest.raises(type(system_failure)):
        await get_table_module._finalized_get_table(
            GetTableRequest(dataset_id=42, metrics=["revenue"]), MagicMock()
        )


def _make_metric(name: str, expression: str = "COUNT(*)") -> MagicMock:
    m = MagicMock()
    m.metric_name = name
    m.verbose_name = None
    m.expression = expression
    m.description = None
    m.d3format = None
    m.warning_text = None
    return m


def _make_column(name: str, is_dttm: bool = False) -> MagicMock:
    col = MagicMock()
    col.column_name = name
    col.verbose_name = None
    col.description = None
    col.type = "VARCHAR"
    col.is_dttm = is_dttm
    col.groupby = True
    col.filterable = True
    return col


def _make_dataset(dataset_id: int = 42) -> MagicMock:
    ds = MagicMock()
    ds.id = dataset_id
    ds.table_name = f"table_{dataset_id}"
    ds.main_dttm_col = "created_at"
    ds.metrics = [_make_metric("revenue", "SUM(revenue)")]
    ds.columns = [
        _make_column("region"),
        _make_column("created_at", is_dttm=True),
    ]
    return ds


def _make_view(view_id: int = 5) -> MagicMock:
    view: MagicMock = MagicMock()

    def compatible_dimension_metadata(
        metrics: list[str],
        dimensions: list[str],
        grains: dict[str, str | None] | None = None,
    ) -> Any:
        # The model attributes this provider call with provider_code.
        with provider_code():
            return view.implementation.get_dimensions()

    view.get_compatible_dimension_metadata.side_effect = compatible_dimension_metadata
    view.id = view_id
    view.name = f"view_{view_id}"
    view.raise_for_access = MagicMock(return_value=None)
    view.metrics = [_make_metric("bookings")]
    view.columns = [_make_column("country_name")]
    view.main_dttm_col = None
    return view


@pytest.fixture
def temporal_view() -> Generator[MagicMock, None, None]:
    """Resolve a view with a temporal dimension and three queryable grains."""
    view: MagicMock = _make_view()
    view.get_compatible_dimensions.return_value = ["country_name"]
    view.columns = [
        _make_column("metric_time", True),
        _make_column("country_name"),
    ]
    view.implementation.get_dimensions.return_value = [
        Dimension(
            id="metric_time",
            name="metric_time",
            type=pa.timestamp("us"),
            grains=frozenset({Grains.DAY, Grains.WEEK, Grains.MONTH}),
        ),
        Dimension(id="country_name", name="country_name", type=pa.string()),
    ]
    with patch(
        "superset.daos.semantic_layer.SemanticViewDAO.find_by_id", return_value=view
    ):
        yield view


@pytest.mark.usefixtures("semantic_layers_enabled")
@pytest.mark.asyncio
async def test_get_table_temporal_result_type(
    mcp_server: FastMCP,
    temporal_view: MagicMock,
) -> None:
    """Grain-suffixed temporal results use the shared MCP temporal vocabulary."""
    with patch.object(
        get_table_module,
        "execute_tabular_query",
        return_value={
            "queries": [
                {
                    "data": [
                        {
                            "metric_time__day": "2024-09-01T00:00:00Z",
                            "country_name": "Canada",
                        }
                    ],
                    "colnames": ["metric_time__day", "country_name"],
                    # Grain variants come back non-temporal; the override fixes
                    # only the column the view declares as a grain variant.
                    "coltypes": [
                        int(GenericDataType.STRING),
                        int(GenericDataType.STRING),
                    ],
                }
            ]
        },
    ):
        async with Client(mcp_server) as client:
            data: dict[str, Any] = json.loads(
                (
                    await client.call_tool(
                        "get_table",
                        {
                            "request": {
                                "view_id": 5,
                                "metrics": ["bookings"],
                                "dimensions": ["metric_time", "country_name"],
                            }
                        },
                    )
                )
                .content[0]
                .text
            )
    assert data["success"] is True
    assert data["columns"][0]["data_type"] == "temporal"
    assert data["columns"][1]["data_type"] == "string"


@pytest.mark.usefixtures("semantic_layers_enabled")
@pytest.mark.asyncio
async def test_get_table_empty_result_keeps_temporal_grain_column_type(
    mcp_server: FastMCP,
    temporal_view: MagicMock,
) -> None:
    """An empty result reports the same grain-column type as a non-empty one."""
    with patch.object(
        get_table_module,
        "execute_tabular_query",
        return_value={
            "queries": [
                {
                    "data": [],
                    "colnames": ["metric_time__month", "country_name"],
                    "coltypes": [
                        int(GenericDataType.STRING),
                        int(GenericDataType.STRING),
                    ],
                }
            ]
        },
    ):
        async with Client(mcp_server) as client:
            data: dict[str, Any] = json.loads(
                (
                    await client.call_tool(
                        "get_table",
                        {
                            "request": {
                                "view_id": 5,
                                "metrics": ["bookings"],
                                "dimensions": ["metric_time", "country_name"],
                                "time_grain": "P1M",
                            }
                        },
                    )
                )
                .content[0]
                .text
            )
    assert data["success"] is True
    assert data["row_count"] == 0
    assert [column["data_type"] for column in data["columns"]] == [
        "temporal",
        "string",
    ]


@pytest.mark.usefixtures("semantic_layers_enabled")
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("result_column", "value", "coltype", "expected_type"),
    [
        ("date__label", "September", GenericDataType.STRING, "string"),
        ("date_count", 12, GenericDataType.NUMERIC, "numeric"),
        ("date", "2024-09-01", GenericDataType.STRING, "temporal"),
        ("date__Month", "2024-09-01", GenericDataType.STRING, "temporal"),
        ("date__P1M", "2024-09-01", GenericDataType.STRING, "temporal"),
        ("date__", "September", GenericDataType.STRING, "string"),
        ("date__Year", "2024", GenericDataType.STRING, "string"),
    ],
)
async def test_get_table_temporal_result_requires_known_variant(
    mcp_server: FastMCP,
    temporal_view: MagicMock,
    result_column: str,
    value: str | int,
    coltype: GenericDataType,
    expected_type: str,
) -> None:
    """Only exact temporal names and their declared grains override result typing."""
    temporal_view.columns = [
        _make_column("date", True),
        _make_column("date__label"),
        _make_column("date__"),
        _make_column("date__Year"),
        _make_column("other_date", True),
    ]
    temporal_view.metrics = [_make_metric("date_count")]
    temporal_view.get_compatible_dimensions.return_value = [
        "date__label",
        "date__",
        "date__Year",
    ]
    temporal_view.implementation.get_dimensions.return_value = [
        Dimension(
            id="date_month",
            name="date",
            type=pa.timestamp("us"),
            grains=frozenset({Grains.MONTH}),
        ),
        Dimension(
            id="other_year",
            name="other_date",
            type=pa.timestamp("us"),
            grains=frozenset({Grains.YEAR}),
        ),
    ]
    with patch.object(
        get_table_module,
        "execute_tabular_query",
        return_value={
            "queries": [
                {
                    "data": [{result_column: value}],
                    "colnames": [result_column],
                    "coltypes": [int(coltype)],
                }
            ]
        },
    ):
        async with Client(mcp_server) as client:
            response: GetTableResponse = GetTableResponse.model_validate_json(
                (
                    await client.call_tool(
                        "get_table",
                        {
                            "request": {
                                "view_id": 5,
                                "metrics": ["date_count"],
                                "dimensions": [
                                    "date",
                                    "date__label",
                                    "date__",
                                    "date__Year",
                                ],
                                "time_column": "date",
                                "time_grain": "P1M",
                            }
                        },
                    )
                )
                .content[0]
                .text
            )
    assert response.success is True
    assert response.columns[0].data_type == expected_type


def _access_denied_exc(message: str = "Access denied") -> SupersetSecurityException:
    return SupersetSecurityException(
        SupersetError(
            message=message,
            error_type=SupersetErrorType.DATASOURCE_SECURITY_ACCESS_ERROR,
            level=ErrorLevel.ERROR,
        )
    )


@pytest.mark.parametrize("grain", ["P1M", "month", " Month "])
def test_get_table_time_grain_query(grain: str, temporal_view: MagicMock) -> None:
    """Duration and name forms reach the existing BASE_AXIS query builder."""
    request: GetTableRequest = GetTableRequest(
        view_id=5, metrics=["bookings"], dimensions=["metric_time"], time_grain=grain
    )
    resolved: Any = get_table_module._resolve_external_view(request)
    assert not isinstance(resolved, SemanticLayerError)
    query: dict[str, Any] = get_table_module._build_query_dict(
        request, resolved.time_col, resolved.grain_column
    )
    assert query["extras"]["time_grain_sqla"] == "P1M"
    assert query["columns"][0] == {
        "label": "metric_time",
        "sqlExpression": "metric_time",
        "isColumnReference": True,
        "columnType": "BASE_AXIS",
        "timeGrain": "P1M",
    }


def test_get_table_calendar_dates_reach_the_temporal_filter(
    temporal_view: MagicMock,
) -> None:
    """Inclusive start_date/end_date arrive as the half-open TEMPORAL_RANGE."""
    request: GetTableRequest = GetTableRequest(
        view_id=5,
        metrics=["bookings"],
        dimensions=["metric_time"],
        time_grain="P1M",
        start_date="2025-01-01",
        end_date="2025-08-31",
    )
    resolved: Any = get_table_module._resolve_external_view(request)
    assert not isinstance(resolved, SemanticLayerError)
    query: dict[str, Any] = get_table_module._build_query_dict(
        request, resolved.time_col, resolved.grain_column
    )
    assert {
        "col": "metric_time",
        "op": "TEMPORAL_RANGE",
        "val": "2025-01-01 : 2025-09-01",
    } in query["filters"]


def test_get_table_unsupported_time_grain(temporal_view: MagicMock) -> None:
    """Unsupported grains list this view's queryable durations and names."""
    result: Any = get_table_module._resolve_external_view(
        GetTableRequest(view_id=5, dimensions=["metric_time"], time_grain="PT1H")
    )
    assert isinstance(result, SemanticLayerError)
    assert result.error_type == "ValidationError"
    assert all(
        choice in result.error for choice in ("P1D (Day)", "P1W (Week)", "P1M (Month)")
    )


@pytest.mark.usefixtures("semantic_layers_enabled")
@pytest.mark.asyncio
async def test_get_table_grain_alias_hint_for_other_temporal_column(
    mcp_server: FastMCP, temporal_view: MagicMock
) -> None:
    """A selected column's grains do not erase another column's alias hint."""
    temporal_view.columns.append(_make_column("signup_date", True))
    temporal_view.implementation.get_dimensions.return_value.append(
        Dimension(
            id="signup_date__Year",
            name="signup_date",
            type=pa.timestamp("us"),
            grains=frozenset({Grains.YEAR}),
        )
    )
    with patch.object(get_table_module, "execute_tabular_query") as execute:
        async with Client(mcp_server) as client:
            result: Any = await client.call_tool(
                "get_table",
                {
                    "request": {
                        "view_id": 5,
                        "metrics": ["bookings"],
                        "dimensions": ["metric_time", "signup_date__Year"],
                        "time_grain": "P1D",
                        "time_column": "metric_time",
                    }
                },
            )
        data: dict[str, Any] = json.loads(result.content[0].text)
    assert data["success"] is False
    assert data["error_type"] == "ValidationError"
    assert "dimension 'signup_date'" in data["error"]
    assert "time_grain='P1Y'" in data["error"]
    execute.assert_not_called()


def test_get_table_grain_hints_match_each_columns_validation(
    temporal_view: MagicMock,
) -> None:
    """A grain advertised for metric_time must not be suggested for signup_date."""
    from superset.mcp_service.semantic_layer.tool.get_table import _ResolvedDatasource

    temporal_view.columns.append(_make_column("signup_date", True))
    temporal_view.implementation.get_dimensions.return_value = [
        Dimension(
            "metric_time",
            "metric_time",
            pa.timestamp("us"),
            grains=frozenset({Grains.DAY, Grains.MONTH}),
        ),
        Dimension(
            "signup_date_day",
            "signup_date",
            pa.timestamp("us"),
            grains=frozenset({Grains.DAY}),
        ),
    ]
    request: GetTableRequest = GetTableRequest(
        view_id=5, dimensions=["signup_date__Month"]
    )
    resolved: _ResolvedDatasource | SemanticLayerError = (
        get_table_module._resolve_external_view(request)
    )
    assert not isinstance(resolved, SemanticLayerError)
    errors: list[str] = get_table_module._validate_request_names(
        request, resolved.valid_columns, resolved.valid_metrics, resolved.valid_grains
    )
    assert any("Unknown dimension" in error for error in errors)
    assert not any("time_grain='P1M'" in error for error in errors)
    errors = get_table_module._validate_request_names(
        GetTableRequest(
            view_id=5, dimensions=["signup_date__Day", "metric_time__Month"]
        ),
        resolved.valid_columns,
        resolved.valid_metrics,
        resolved.valid_grains,
    )
    assert any(
        "dimension 'signup_date'" in error and "time_grain='P1D'" in error
        for error in errors
    )
    assert any(
        "dimension 'metric_time'" in error and "time_grain='P1M'" in error
        for error in errors
    )
    accepted: _ResolvedDatasource | SemanticLayerError = (
        get_table_module._resolve_external_view(
            GetTableRequest(view_id=5, dimensions=["signup_date"], time_grain="P1D")
        )
    )
    assert not isinstance(accepted, SemanticLayerError)
    rejected: _ResolvedDatasource | SemanticLayerError = (
        get_table_module._resolve_external_view(
            GetTableRequest(view_id=5, dimensions=["signup_date"], time_grain="P1M")
        )
    )
    assert isinstance(rejected, SemanticLayerError)
    assert "Queryable grains: P1D (Day)" in rejected.error
    assert rejected.error_code == "INVALID_QUERY"


def test_get_table_grain_alias_hint(temporal_view: MagicMock) -> None:
    """A grain-suffixed unknown dimension suggests the base and time_grain."""
    request: GetTableRequest = GetTableRequest(
        view_id=5, dimensions=["metric_time__month"]
    )
    resolved: Any = get_table_module._resolve_external_view(request)
    errors: list[str] = get_table_module._validate_request_names(
        request, resolved.valid_columns, resolved.valid_metrics, resolved.valid_grains
    )
    assert any("Unknown dimension" in error for error in errors)
    assert any(
        "time_grain='P1M'" in error and "'metric_time'" in error for error in errors
    )


@pytest.mark.parametrize("dimensions", [[], ["metric_time", "other_time"]])
def test_get_table_grain_requires_time_column(
    temporal_view: MagicMock,
    dimensions: list[str],
) -> None:
    """Absent or ambiguous temporal selections require an explicit column."""
    temporal_view.columns.append(_make_column("other_time", True))
    result: Any = get_table_module._resolve_external_view(
        GetTableRequest(view_id=5, dimensions=dimensions, time_grain="P1M")
    )
    assert isinstance(result, SemanticLayerError)
    assert result.error_type == "ValidationError"
    assert "Set time_column" in result.error
    assert all(name in result.error for name in dimensions)


def test_get_table_grain_explicit_time_column(temporal_view: MagicMock) -> None:
    """An explicit temporal column disambiguates the requested grain."""
    temporal_view.columns.append(_make_column("other_time", True))
    temporal_view.implementation.get_dimensions.return_value.append(
        Dimension(
            id="other_time__month",
            name="other_time",
            type=pa.timestamp("us"),
            grains=frozenset({Grains.MONTH}),
        )
    )
    result: Any = get_table_module._resolve_external_view(
        GetTableRequest(
            view_id=5,
            dimensions=["metric_time", "other_time"],
            time_column="other_time",
            time_grain="P1M",
        )
    )
    assert not isinstance(result, SemanticLayerError)
    assert result.grain_column == "other_time"


def test_get_table_builtin_grain_rejected() -> None:
    """Built-in datasets reject the unsupported grain parameter explicitly."""
    result: Any = get_table_module._resolve_builtin_dataset(
        GetTableRequest(dataset_id=42, time_grain="month")
    )
    assert isinstance(result, SemanticLayerError)
    assert result.error_type == "ValidationError"
    assert "semantic views only" in result.error


@pytest.mark.usefixtures("semantic_layers_enabled")
@pytest.mark.asyncio
async def test_get_table_seeds_virtual_dataset_jinja_before_command_construction(
    app_context: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The final semantic query exposes URL and filter macros to virtual SQL."""
    from flask import current_app

    from superset.common.query_object import QueryObject
    from superset.jinja_context import ExtraCache
    from superset.mcp_service.semantic_layer.schemas import GetTableRequest

    command_module = importlib.import_module(
        "superset.commands.chart.data.get_data_command"
    )
    observed: dict[str, Any] = {}

    class _Factory:
        def create(self, **kwargs: Any) -> Any:
            return SimpleNamespace(
                form_data=kwargs["form_data"],
                queries=[QueryObject(**query) for query in kwargs["queries"]],
            )

    class _Command:
        def __init__(self, _query_context: Any) -> None:
            macros = ExtraCache()
            observed["url_param"] = macros.url_param("tenant")
            observed["filter_values"] = macros.filter_values("region")
            observed["get_filters"] = macros.get_filters("region")

        def validate(self) -> None: ...

        def run(self) -> dict[str, Any]:
            return {
                "queries": [
                    {
                        "data": [{"region": "North", "revenue": 10}],
                        "colnames": ["region", "revenue"],
                        "coltypes": [1, 0],
                        "rowcount": 1,
                    }
                ]
            }

    monkeypatch.setattr(
        get_table_module,
        "_resolve_builtin_dataset",
        lambda _request: get_table_module._ResolvedDatasource(
            "virtual_sales", None, {"region"}, {"revenue"}
        ),
    )
    monkeypatch.setattr(
        get_table_module,
        "event_logger",
        SimpleNamespace(log_context=lambda **_kwargs: nullcontext()),
    )
    monkeypatch.setattr(
        importlib.import_module("superset.common.query_context_factory"),
        "QueryContextFactory",
        _Factory,
    )
    monkeypatch.setattr(command_module, "ChartDataCommand", _Command)

    request = GetTableRequest(
        dataset_id=42,
        metrics=["revenue"],
        dimensions=["region"],
        filters=[{"col": "region", "op": "IN", "val": ["North"]}],
    )
    with current_app.test_request_context("/?tenant=acme"):
        response = await get_table_module._run_get_table_query(
            request,
            AsyncMock(),
            is_builtin=True,
            datasource_id=42,
            datasource_type="table",
        )

    assert response.success is True
    assert observed == {
        "url_param": "acme",
        "filter_values": ["North"],
        "get_filters": [{"col": "region", "op": "IN", "val": ["North"]}],
    }


@pytest.mark.usefixtures("semantic_layers_enabled")
@pytest.mark.asyncio
async def test_get_table_incompatible_view_dimensions(mcp_server: FastMCP) -> None:
    """Reject known-incompatible pairs before querying, with deterministic guidance."""
    view: MagicMock = _make_view()
    view.metrics = [_make_metric("orders"), _make_metric("bookings")]
    view.columns = [_make_column("product__product_name"), _make_column("category")]
    view.get_compatible_dimensions.return_value = ["country_name"]
    with (
        patch(
            "superset.daos.semantic_layer.SemanticViewDAO.find_by_id", return_value=view
        ),
        patch.object(get_table_module, "execute_tabular_query") as execute,
        patch.object(get_table_module, "_build_query_dict") as build,
    ):
        async with Client(mcp_server) as client:
            result: Any = await client.call_tool(
                "get_table",
                {
                    "request": {
                        "view_id": 5,
                        "metrics": ["orders", "bookings"],
                        "dimensions": ["product__product_name", "category"],
                    }
                },
            )
        data: dict[str, Any] = json.loads(result.content[0].text)
    assert data["success"] is False
    assert data["error_type"] == "ValidationError"
    # The same code the query path reports, so an agent can branch on it.
    assert data["error_code"] == "UNRELATED_FIELDS"
    assert data["error"] == (
        "Dimension(s) ['category', 'product__product_name'] are not compatible "
        "with the selected metric(s) ['bookings', 'orders'] for view 'view_5'. "
        "Call get_compatible_dimensions for the valid combinations."
    )
    view.get_compatible_dimensions.assert_called_once_with(["orders", "bookings"], [])
    build.assert_not_called()
    execute.assert_not_called()


@pytest.mark.usefixtures("semantic_layers_enabled")
@pytest.mark.parametrize("backend_fails", [False, True])
@pytest.mark.asyncio
async def test_get_table_compatible_view_executes(
    mcp_server: FastMCP,
    backend_fails: bool,
) -> None:
    """Compatible selections execute; genuine backend failures remain InternalError."""
    view: MagicMock = _make_view()
    view.get_compatible_dimensions.return_value = ["country_name"]
    query_result: dict[str, Any] = chart_data_command_result(
        [{"country_name": "GB", "bookings": 3}],
        coltypes=[GenericDataType.STRING, GenericDataType.NUMERIC],
    )
    with (
        patch(
            "superset.daos.semantic_layer.SemanticViewDAO.find_by_id", return_value=view
        ),
        patch.object(
            get_table_module, "execute_tabular_query", return_value=query_result
        ) as execute,
    ):
        if backend_fails:
            execute.side_effect = RuntimeError("provider execution failed")
        async with Client(mcp_server) as client:
            result: Any = await client.call_tool(
                "get_table",
                {
                    "request": {
                        "view_id": 5,
                        "metrics": ["bookings"],
                        "dimensions": ["country_name"],
                    }
                },
            )
        data: dict[str, Any] = json.loads(result.content[0].text)
    view.get_compatible_dimensions.assert_called_once_with(["bookings"], [])
    execute.assert_called_once()
    assert execute.call_args.args[:2] == (5, "semantic_view")
    if backend_fails:
        assert data["success"] is False
        assert data["error_type"] == "InternalError"
        assert data["error"] == (
            "An internal error occurred while querying the semantic table."
        )
    else:
        assert data["success"] is True
        assert data["data"] == [{"country_name": "GB", "bookings": 3}]


@pytest.mark.parametrize(
    "builtin,metrics,dimensions",
    [
        (True, ["revenue"], ["region"]),
        (False, [], ["country_name"]),
        (False, ["bookings"], []),
    ],
)
@pytest.mark.asyncio
async def test_get_table_skips_compatibility_without_join_risk(
    mcp_server: FastMCP,
    request: pytest.FixtureRequest,
    builtin: bool,
    metrics: list[str],
    dimensions: list[str],
) -> None:
    """Builtin datasets and empty selections never consult view compatibility."""
    if not builtin:
        request.getfixturevalue("semantic_layers_enabled")
    dataset: MagicMock = _make_dataset()
    view: MagicMock = _make_view()
    query_result: dict[str, Any] = chart_data_command_result([], columns=[])
    with (
        patch("superset.daos.dataset.DatasetDAO.find_by_id", return_value=dataset),
        patch(
            "superset.daos.semantic_layer.SemanticViewDAO.find_by_id", return_value=view
        ),
        patch.object(
            get_table_module, "execute_tabular_query", return_value=query_result
        ) as execute,
    ):
        async with Client(mcp_server) as client:
            result: Any = await client.call_tool(
                "get_table",
                {
                    "request": {
                        "dataset_id" if builtin else "view_id": 42 if builtin else 5,
                        "metrics": metrics,
                        "dimensions": dimensions,
                    }
                },
            )
        data: dict[str, Any] = json.loads(result.content[0].text)
    assert data["success"] is True
    execute.assert_called_once()
    dataset.get_compatible_dimensions.assert_not_called()
    view.get_compatible_dimensions.assert_not_called()


@pytest.mark.asyncio
async def test_get_table_builtin_happy_path(mcp_server: FastMCP) -> None:
    """get_table returns tabular data for a built-in dataset."""
    mock_ds = _make_dataset(42)
    query_result = chart_data_command_result(
        [
            {
                "created_at": pd.Timestamp("2026-09-02T10:11:12Z"),
                "revenue": np.int64(100),
            }
        ],
        columns=["created_at", "revenue"],
        coltypes=[GenericDataType.TEMPORAL, GenericDataType.NUMERIC],
    )

    with (
        patch("superset.daos.dataset.DatasetDAO.find_by_id", return_value=mock_ds),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand"
        ) as mock_command_cls,
        patch(
            "superset.common.query_context_factory.QueryContextFactory"
        ) as mock_factory_cls,
    ):
        mock_command_cls.return_value.run.return_value = query_result
        mock_factory_cls.return_value.create.return_value = MagicMock()

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "get_table",
                {
                    "request": {
                        "dataset_id": 42,
                        "metrics": ["revenue"],
                        "dimensions": ["created_at"],
                    }
                },
            )
        data = json.loads(result.content[0].text)

    assert data["success"] is True
    assert data["row_count"] == 1
    assert data["source"] == "builtin"
    assert data["dataset_id"] == 42
    assert data["dataset_name"] == mock_ds.table_name
    assert data["data"] == [{"created_at": "2026-09-02T10:11:12+00:00", "revenue": 100}]


@pytest.mark.asyncio
async def test_get_table_normalizes_supported_producer_timezones(
    mcp_server: FastMCP,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mock_ds = _make_dataset(42)
    dublin_fold: datetime = datetime(
        2024,
        10,
        27,
        1,
        30,
        0,
        123456,
        tzinfo=dateutil_tz.gettz("Europe/Dublin"),
        fold=1,
    )
    # Capture the producer offset before normalization or hostile hooks.
    dublin_iso: str = dublin_fold.isoformat()
    query_result = chart_data_command_result(
        [
            {
                "created_at": pd.Timestamp(
                    2024, 1, 2, 3, 4, 5, tz=dateutil_tz.tzoffset("IST", 19_800)
                ),
                "revenue": 1,
            },
            {
                "created_at": pd.Timestamp(
                    2024, 1, 2, 3, 4, 5, tz=pytz.FixedOffset(-240)
                ),
                "revenue": 2,
            },
            {
                "created_at": pd.Timestamp(
                    2024, 1, 2, 3, 4, 5, tz=dateutil_tz.gettz("US/Pacific")
                ),
                "revenue": 3,
            },
            {
                "created_at": dublin_fold,
                "revenue": 4,
            },
            {
                "created_at": datetime(
                    2024,
                    3,
                    10,
                    2,
                    30,
                    tzinfo=dateutil_tz.gettz("America/New_York"),
                ),
                "revenue": 5,
            },
            {
                "created_at": datetime(
                    2040,
                    7,
                    1,
                    12,
                    tzinfo=dateutil_tz.gettz("America/New_York"),
                ),
                "revenue": 6,
            },
            {
                "created_at": datetime(
                    2024,
                    1,
                    1,
                    12,
                    tzinfo=dateutil_tz.gettz("Etc/GMT+3"),
                ),
                "revenue": 7,
            },
        ],
        columns=["created_at", "revenue"],
        coltypes=[GenericDataType.TEMPORAL, GenericDataType.NUMERIC],
    )

    def hostile_timezone_hook(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("dateutil timezone hook executed")

    for zone_name in ("Europe/Dublin", "America/New_York", "Etc/GMT+3"):
        timezone_value = dateutil_tz.gettz(zone_name)
        assert timezone_value is not None
        for method_name in ("utcoffset", "dst", "tzname", "fromutc"):
            monkeypatch.setattr(
                type(timezone_value), method_name, hostile_timezone_hook
            )

    with (
        patch("superset.daos.dataset.DatasetDAO.find_by_id", return_value=mock_ds),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand"
        ) as mock_command_cls,
        patch(
            "superset.common.query_context_factory.QueryContextFactory"
        ) as mock_factory_cls,
    ):
        mock_command_cls.return_value.run.return_value = query_result
        mock_factory_cls.return_value.create.return_value = MagicMock()

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "get_table",
                {
                    "request": {
                        "dataset_id": 42,
                        "metrics": ["revenue"],
                        "dimensions": ["created_at"],
                    }
                },
            )
        data = json.loads(result.content[0].text)

    assert data["success"] is True
    assert data["data"] == [
        {"created_at": "2024-01-02T03:04:05+05:30", "revenue": 1},
        {"created_at": "2024-01-02T03:04:05-04:00", "revenue": 2},
        {"created_at": "2024-01-02T03:04:05-08:00", "revenue": 3},
        {
            "created_at": dublin_iso,
            "revenue": 4,
        },
        {"created_at": "2024-03-10T02:30:00-04:00", "revenue": 5},
        {"created_at": "2040-07-01T12:00:00-05:00", "revenue": 6},
        {"created_at": "2024-01-01T12:00:00-03:00", "revenue": 7},
    ]
    assert data["performance"]["cache_status"] == "fresh"
    assert data["cache_status"]["cache_hit"] is False


@pytest.mark.asyncio
async def test_get_table_rejects_hostile_timezone_without_hooks(
    mcp_server: FastMCP,
) -> None:
    """The semantic entry point rejects an untrusted timezone without hooks."""
    hostile = HostileTimezone()
    mock_ds = _make_dataset(42)
    frame = pd.DataFrame(index=range(1))
    frame["created_at"] = pd.Series(
        [datetime(2024, 1, 1, tzinfo=hostile)], dtype=object
    )
    frame["revenue"] = pd.Series([1], dtype=object)
    query_result = chart_data_command_result(
        columns=["created_at", "revenue"],
        coltypes=[GenericDataType.TEMPORAL, GenericDataType.NUMERIC],
        frame=frame,
    )

    with (
        patch("superset.daos.dataset.DatasetDAO.find_by_id", return_value=mock_ds),
        patch.object(
            get_table_module,
            "execute_tabular_query",
            return_value=query_result,
        ),
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "get_table",
                {
                    "request": {
                        "dataset_id": 42,
                        "metrics": ["revenue"],
                        "dimensions": ["created_at"],
                    }
                },
            )

    data = json.loads(result.content[0].text)
    assert data["error_type"] == "InvalidQueryResult"
    assert hostile.calls == 0


@pytest.mark.asyncio
async def test_get_table_uses_authoritative_coltypes_and_late_samples(
    mcp_server: FastMCP,
) -> None:
    mock_ds = _make_dataset(42)
    mock_ds.columns = [
        _make_column("event_time", is_dttm=True),
        _make_column("enabled"),
        _make_column("amount"),
        _make_column("identity"),
    ]
    rows: list[dict[str, Any]] = [
        {"event_time": None, "enabled": None, "amount": None, "identity": None}
        for _ in range(5)
    ]
    rows.extend(
        [
            {
                "event_time": pd.Timestamp("2024-01-02T03:04:05Z"),
                "enabled": True,
                "amount": Decimal("1.00"),
                "identity": True,
            },
            {
                "event_time": None,
                "enabled": False,
                "amount": Decimal("1.0"),
                "identity": 1,
            },
            {
                "event_time": None,
                "enabled": True,
                "amount": Decimal("2.00"),
                "identity": False,
            },
            {
                "event_time": None,
                "enabled": False,
                "amount": None,
                "identity": 0,
            },
        ]
    )
    query_result = chart_data_command_result(
        rows,
        columns=["event_time", "enabled", "amount", "identity"],
        coltypes=[
            GenericDataType.TEMPORAL,
            GenericDataType.BOOLEAN,
            GenericDataType.NUMERIC,
            GenericDataType.STRING,
        ],
    )

    with (
        patch("superset.daos.dataset.DatasetDAO.find_by_id", return_value=mock_ds),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand"
        ) as mock_command_cls,
        patch(
            "superset.common.query_context_factory.QueryContextFactory"
        ) as mock_factory_cls,
    ):
        mock_command_cls.return_value.run.return_value = query_result
        mock_factory_cls.return_value.create.return_value = MagicMock()

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "get_table",
                {
                    "request": {
                        "dataset_id": 42,
                        "dimensions": [
                            "event_time",
                            "enabled",
                            "amount",
                            "identity",
                        ],
                    }
                },
            )
        data = json.loads(result.content[0].text)

    assert [column["data_type"] for column in data["columns"]] == [
        "temporal",
        "boolean",
        "numeric",
        "string",
    ]
    assert data["columns"][0]["sample_values"] == ["2024-01-02T03:04:05+00:00"]
    assert data["columns"][1]["sample_values"] == [True, False, True]
    assert data["columns"][2]["unique_count"] == 2
    assert data["columns"][3]["unique_count"] == 4


def test_get_table_preserves_authoritative_coltypes_for_empty_data() -> None:
    from superset.mcp_service.semantic_layer.schemas import GetTableRequest

    request = GetTableRequest(dataset_id=42, dimensions=["event_time", "enabled"])
    response = get_table_module._build_response(
        request,
        True,
        "events",
        {
            "data": [],
            "colnames": ["event_time", "enabled"],
            "coltypes": [GenericDataType.TEMPORAL, GenericDataType.BOOLEAN],
            "is_cached": False,
        },
        1,
        [],
    )

    assert response.data == []
    assert [column.data_type for column in response.columns] == [
        "temporal",
        "boolean",
    ]


@pytest.mark.asyncio
async def test_get_table_normalizes_nan_producer_data(mcp_server: FastMCP) -> None:
    mock_ds = _make_dataset(42)
    query_result = chart_data_command_result(
        [{"region": "west", "revenue": float("nan")}],
        columns=["region", "revenue"],
        coltypes=[GenericDataType.STRING, GenericDataType.NUMERIC],
    )

    with (
        patch("superset.daos.dataset.DatasetDAO.find_by_id", return_value=mock_ds),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand"
        ) as mock_command_cls,
        patch(
            "superset.common.query_context_factory.QueryContextFactory"
        ) as mock_factory_cls,
    ):
        mock_command_cls.return_value.run.return_value = query_result
        mock_factory_cls.return_value.create.return_value = MagicMock()

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "get_table",
                {
                    "request": {
                        "dataset_id": 42,
                        "metrics": ["revenue"],
                        "dimensions": ["region"],
                    }
                },
            )

    data = json.loads(result.content[0].text)
    assert data["success"] is True
    assert data["data"] == [{"region": "west", "revenue": None}]
    assert data["columns"][1]["null_count"] == 1


@pytest.mark.asyncio
async def test_get_table_rejects_oversized_projected_response(
    mcp_server: FastMCP,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The actual MCP entry point bounds duplicated sample metadata."""
    mock_ds = _make_dataset(42)
    mock_ds.columns = [_make_column("value")]
    cell = "x" * 100
    query_result = chart_data_command_result(
        [{"value": cell} for _ in range(10)],
        columns=["value"],
        coltypes=[GenericDataType.STRING],
    )
    monkeypatch.setattr(
        "superset.mcp_service.chart.query_result.MAX_QUERY_RESULT_VALUE_BYTES",
        1_500,
    )
    assert get_table_module.validate_query_result_envelope(query_result) is None

    with (
        patch("superset.daos.dataset.DatasetDAO.find_by_id", return_value=mock_ds),
        patch.object(
            get_table_module,
            "execute_tabular_query",
            return_value=query_result,
        ),
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "get_table",
                {"request": {"dataset_id": 42, "dimensions": ["value"]}},
            )

    data = json.loads(result.content[0].text)
    assert data["success"] is False
    assert data["error_type"] == "InvalidQueryResult"
    assert (
        len(SemanticLayerError.model_validate(data).model_dump_json().encode()) < 1_000
    )


@pytest.mark.asyncio
async def test_get_table_normalizes_real_period_and_interval(
    mcp_server: FastMCP,
) -> None:
    mock_ds = _make_dataset(42)
    mock_ds.columns = [_make_column("period"), _make_column("interval")]
    query_result = chart_data_command_result(
        [
            {
                "period": pd.Period("2026-Q3", freq="Q"),
                "interval": pd.Interval(1, 3, closed="both"),
            }
        ],
        columns=["period", "interval"],
        coltypes=[GenericDataType.STRING, GenericDataType.STRING],
    )

    with (
        patch("superset.daos.dataset.DatasetDAO.find_by_id", return_value=mock_ds),
        patch.object(
            get_table_module,
            "execute_tabular_query",
            return_value=query_result,
        ),
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "get_table",
                {
                    "request": {
                        "dataset_id": 42,
                        "dimensions": ["period", "interval"],
                    }
                },
            )

    data = json.loads(result.content[0].text)
    assert data["success"] is True
    assert data["data"] == [{"period": "2026Q3", "interval": "[1, 3]"}]


@pytest.mark.asyncio
async def test_get_table_rejects_hostile_data_before_generic_consumers(
    mcp_server: FastMCP,
) -> None:
    class HostileValue:
        def __str__(self) -> str:
            raise AssertionError("hostile formatter hook executed")

    mock_ds = _make_dataset(42)
    query_result = {
        "query_context": object(),
        "queries": [
            {
                "data": [{"region": "west", "revenue": 1}],
                "colnames": ["region", "revenue"],
                "coltypes": [GenericDataType.STRING, GenericDataType.NUMERIC],
                "is_cached": False,
            },
            {
                "data": [{"danger": HostileValue()}],
                "colnames": ["danger"],
                "coltypes": [GenericDataType.STRING],
                "is_cached": False,
            },
        ],
    }

    with (
        patch("superset.daos.dataset.DatasetDAO.find_by_id", return_value=mock_ds),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand"
        ) as mock_command_cls,
        patch(
            "superset.common.query_context_factory.QueryContextFactory"
        ) as mock_factory_cls,
        patch.object(
            get_table_module,
            "format_data_columns",
            side_effect=AssertionError("generic formatter was called"),
        ) as mock_formatter,
        patch.object(
            get_table_module,
            "get_cache_status_from_result",
            side_effect=AssertionError("cache formatter was called"),
        ) as mock_cache_formatter,
    ):
        mock_command_cls.return_value.run.return_value = query_result
        mock_factory_cls.return_value.create.return_value = MagicMock()

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "get_table",
                {
                    "request": {
                        "dataset_id": 42,
                        "metrics": ["revenue"],
                        "dimensions": ["region"],
                    }
                },
            )

    data = json.loads(result.content[0].text)
    assert data["success"] is False
    assert data["error_type"] == "InvalidQueryResult"
    mock_formatter.assert_not_called()
    mock_cache_formatter.assert_not_called()


@pytest.mark.asyncio
async def test_get_table_requires_one_source(mcp_server: FastMCP) -> None:
    """get_table errors when neither dataset_id nor view_id is provided."""
    async with Client(mcp_server) as client:
        result = await client.call_tool("get_table", {"request": {}})
    data = json.loads(result.content[0].text)

    assert data["success"] is False
    assert data["error_type"] == "ValidationError"


@pytest.mark.usefixtures("semantic_layers_enabled")
@pytest.mark.asyncio
async def test_get_table_mutual_exclusion_validation(mcp_server: FastMCP) -> None:
    """get_table errors when both dataset_id and view_id are provided."""
    async with Client(mcp_server) as client:
        result = await client.call_tool(
            "get_table", {"request": {"dataset_id": 1, "view_id": 2}}
        )
    data = json.loads(result.content[0].text)

    assert data["success"] is False
    assert data["error_type"] == "ValidationError"


@pytest.mark.asyncio
async def test_get_table_privacy_check(mcp_server: FastMCP) -> None:
    """get_table errors when the user lacks data-model metadata access."""
    with patch.object(
        get_table_module,
        "user_can_view_data_model_metadata",
        return_value=False,
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool("get_table", {"request": {"dataset_id": 1}})
        data = json.loads(result.content[0].text)

    assert data["success"] is False
    assert data["error_type"] == "DataModelMetadataRestricted"


@pytest.mark.asyncio
async def test_get_table_unknown_metric_validation_error(mcp_server: FastMCP) -> None:
    """get_table errors when a requested metric doesn't exist on the dataset."""
    mock_ds = _make_dataset(42)

    with patch("superset.daos.dataset.DatasetDAO.find_by_id", return_value=mock_ds):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "get_table",
                {"request": {"dataset_id": 42, "metrics": ["does_not_exist"]}},
            )
        data = json.loads(result.content[0].text)

    assert data["success"] is False
    assert data["error_type"] == "ValidationError"
    assert "Valid metrics: revenue" in data["error"]


@pytest.mark.asyncio
async def test_get_table_time_column_not_dttm_validation_error(
    mcp_server: FastMCP,
) -> None:
    """get_table rejects a time_column that isn't marked as a temporal column."""
    mock_ds = _make_dataset(42)

    with patch("superset.daos.dataset.DatasetDAO.find_by_id", return_value=mock_ds):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "get_table",
                {
                    "request": {
                        "dataset_id": 42,
                        "metrics": ["revenue"],
                        "time_column": "region",
                    }
                },
            )
        data = json.loads(result.content[0].text)

    assert data["success"] is False
    assert data["error_type"] == "ValidationError"
    assert "not marked as a temporal column" in data["message"]


@pytest.mark.usefixtures("semantic_layers_enabled")
@pytest.mark.asyncio
async def test_get_table_external_view_access_denied(mcp_server: FastMCP) -> None:
    """get_table returns AccessDenied when raise_for_access rejects the view."""
    mock_view = _make_view(5)
    mock_view.raise_for_access.side_effect = _access_denied_exc()

    with patch(
        "superset.daos.semantic_layer.SemanticViewDAO.find_by_id",
        return_value=mock_view,
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "get_table",
                {"request": {"view_id": 5, "metrics": ["bookings"]}},
            )
        data = json.loads(result.content[0].text)

    assert data["success"] is False
    assert data["error_type"] == "AccessDenied"


@pytest.mark.usefixtures("semantic_layers_enabled")
@pytest.mark.asyncio
async def test_get_table_external_time_range_without_dttm_validation_error(
    mcp_server: FastMCP,
) -> None:
    """get_table rejects time_range on a view with no temporal dimension.

    Regression test: previously this silently dropped the time filter and
    ran an unfiltered query instead of erroring, which could return
    incorrect data for a time-bounded request.
    """
    mock_view = _make_view(5)  # columns have no is_dttm=True column

    with patch(
        "superset.daos.semantic_layer.SemanticViewDAO.find_by_id",
        return_value=mock_view,
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "get_table",
                {
                    "request": {
                        "view_id": 5,
                        "metrics": ["bookings"],
                        "time_range": "Last 30 days",
                    }
                },
            )
        data = json.loads(result.content[0].text)

    assert data["success"] is False
    assert data["error_type"] == "ValidationError"
    assert "no temporal dimension" in data["message"]


@pytest.mark.asyncio
async def test_get_table_dataset_not_found(mcp_server: FastMCP) -> None:
    """get_table returns NotFound when dataset_id doesn't resolve to a dataset."""
    with patch("superset.daos.dataset.DatasetDAO.find_by_id", return_value=None):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "get_table",
                {"request": {"dataset_id": 999999, "metrics": ["revenue"]}},
            )
        data = json.loads(result.content[0].text)

    assert data["success"] is False
    assert data["error_type"] == "NotFound"
    assert "999999" in data["message"]


@pytest.mark.usefixtures("semantic_layers_enabled")
@pytest.mark.asyncio
async def test_get_table_view_not_found(mcp_server: FastMCP) -> None:
    """get_table returns NotFound when view_id doesn't resolve to a view."""
    with patch(
        "superset.daos.semantic_layer.SemanticViewDAO.find_by_id",
        return_value=None,
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "get_table",
                {"request": {"view_id": 999999, "metrics": ["bookings"]}},
            )
        data = json.loads(result.content[0].text)

    assert data["success"] is False
    assert data["error_type"] == "NotFound"
    assert "999999" in data["message"]


@pytest.mark.asyncio
async def test_get_table_invalid_filter_column_validation_error(
    mcp_server: FastMCP,
) -> None:
    """get_table errors when a filter references an unknown column."""
    mock_ds = _make_dataset(42)

    with patch("superset.daos.dataset.DatasetDAO.find_by_id", return_value=mock_ds):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "get_table",
                {
                    "request": {
                        "dataset_id": 42,
                        "metrics": ["revenue"],
                        "filters": [{"col": "bogus_col", "op": "==", "val": "x"}],
                    }
                },
            )
        data = json.loads(result.content[0].text)

    assert data["success"] is False
    assert data["error_type"] == "ValidationError"
    assert "Unknown filter column: 'bogus_col'" in data["error"]


@pytest.mark.asyncio
async def test_get_table_invalid_order_by_validation_error(
    mcp_server: FastMCP,
) -> None:
    """get_table errors when order_by references an unknown column/metric."""
    mock_ds = _make_dataset(42)

    with patch("superset.daos.dataset.DatasetDAO.find_by_id", return_value=mock_ds):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "get_table",
                {
                    "request": {
                        "dataset_id": 42,
                        "metrics": ["revenue"],
                        "order_by": ["bogus_order_col"],
                    }
                },
            )
        data = json.loads(result.content[0].text)

    assert data["success"] is False
    assert data["error_type"] == "ValidationError"
    assert "Unknown order_by: 'bogus_order_col'" in data["error"]


@pytest.mark.asyncio
async def test_get_table_unknown_filter_operator_passes_through(
    mcp_server: FastMCP,
) -> None:
    """An operator string outside the documented set is not schema-validated.

    ``GetTableFilter.op`` is a plain ``str`` field (not a Literal/Enum), so
    the tool does not reject unrecognized operator values itself -- it
    forwards them verbatim to the query layer, which is responsible for
    interpreting/rejecting them.
    """
    mock_ds = _make_dataset(42)
    query_result: dict[str, Any] = {
        "queries": [
            {
                "data": [{"region": "west", "revenue": 100}],
                "colnames": ["region", "revenue"],
                "coltypes": [1, 0],
                "rowcount": 1,
            }
        ]
    }

    with (
        patch("superset.daos.dataset.DatasetDAO.find_by_id", return_value=mock_ds),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand"
        ) as mock_command_cls,
        patch(
            "superset.common.query_context_factory.QueryContextFactory"
        ) as mock_factory_cls,
    ):
        mock_command_cls.return_value.run.return_value = query_result
        mock_factory_cls.return_value.create.return_value = MagicMock()

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "get_table",
                {
                    "request": {
                        "dataset_id": 42,
                        "metrics": ["revenue"],
                        "filters": [
                            {"col": "region", "op": "TOTALLY_BOGUS_OP", "val": "x"}
                        ],
                    }
                },
            )
        data = json.loads(result.content[0].text)

        create_kwargs: dict[str, Any] = (
            mock_factory_cls.return_value.create.call_args.kwargs
        )
        forwarded_filters: list[dict[str, Any]] = create_kwargs["queries"][0]["filters"]

    assert data["success"] is True
    assert {"col": "region", "op": "TOTALLY_BOGUS_OP", "val": "x"} in forwarded_filters


@pytest.mark.asyncio
async def test_get_table_unicode_filter_value_passes_through(
    mcp_server: FastMCP,
) -> None:
    """Unicode filter values are forwarded to the query layer unmodified."""
    mock_ds = _make_dataset(42)
    query_result: dict[str, Any] = {
        "queries": [
            {
                "data": [{"region": "west", "revenue": 100}],
                "colnames": ["region", "revenue"],
                "coltypes": [1, 0],
                "rowcount": 1,
            }
        ]
    }
    unicode_val: str = "日本語 café €"

    with (
        patch("superset.daos.dataset.DatasetDAO.find_by_id", return_value=mock_ds),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand"
        ) as mock_command_cls,
        patch(
            "superset.common.query_context_factory.QueryContextFactory"
        ) as mock_factory_cls,
    ):
        mock_command_cls.return_value.run.return_value = query_result
        mock_factory_cls.return_value.create.return_value = MagicMock()

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "get_table",
                {
                    "request": {
                        "dataset_id": 42,
                        "metrics": ["revenue"],
                        "filters": [{"col": "region", "op": "==", "val": unicode_val}],
                    }
                },
            )
        data = json.loads(result.content[0].text)

        create_kwargs: dict[str, Any] = (
            mock_factory_cls.return_value.create.call_args.kwargs
        )
        forwarded_filters: list[dict[str, Any]] = create_kwargs["queries"][0]["filters"]

    assert data["success"] is True
    assert {"col": "region", "op": "==", "val": unicode_val} in forwarded_filters


@pytest.mark.asyncio
async def test_get_table_builtin_time_range_without_configured_dttm_validation_error(
    mcp_server: FastMCP,
) -> None:
    """get_table rejects time_range on a builtin dataset with no main_dttm_col.

    Mirrors the external-view "no temporal dimension" case, but for the
    builtin path where the temporal column is inferred from
    ``dataset.main_dttm_col`` instead of scanning columns.
    """
    mock_ds = _make_dataset(42)
    mock_ds.main_dttm_col = None

    with patch("superset.daos.dataset.DatasetDAO.find_by_id", return_value=mock_ds):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "get_table",
                {
                    "request": {
                        "dataset_id": 42,
                        "metrics": ["revenue"],
                        "time_range": "Last 7 days",
                    }
                },
            )
        data = json.loads(result.content[0].text)

    assert data["success"] is False
    assert data["error_type"] == "ValidationError"
    assert "no temporal column is configured" in data["message"]


@pytest.mark.usefixtures("semantic_layers_enabled")
@pytest.mark.parametrize("dimensions", [[], ["country_name"]])
@pytest.mark.asyncio
async def test_get_table_rejects_incompatible_ordering_dimension(
    mcp_server: FastMCP, dimensions: list[str]
) -> None:
    """Ordering by an unselected dimension still requires a compatible join."""
    view: MagicMock = _make_view()
    view.columns.append(_make_column("product_name"))
    view.get_compatible_dimensions.return_value = ["country_name"]
    with (
        patch(
            "superset.daos.semantic_layer.SemanticViewDAO.find_by_id", return_value=view
        ),
        patch.object(get_table_module, "execute_tabular_query") as execute,
        patch.object(get_table_module, "_build_query_dict") as build,
    ):
        async with Client(mcp_server) as client:
            result: Any = await client.call_tool(
                "get_table",
                {
                    "request": {
                        "view_id": 5,
                        "metrics": ["bookings"],
                        "dimensions": dimensions,
                        "order_by": ["product_name"],
                    }
                },
            )
        data: dict[str, Any] = json.loads(result.content[0].text)
    assert data["success"] is False
    assert data["error_type"] == "ValidationError"
    assert "product_name" in data["error"]
    view.get_compatible_dimensions.assert_called_once_with(["bookings"], [])
    build.assert_not_called()
    execute.assert_not_called()


@pytest.mark.usefixtures("semantic_layers_enabled")
@pytest.mark.parametrize(
    "order_by", [["country_name"], ["bookings"], ["country_name", "bookings"]]
)
@pytest.mark.asyncio
async def test_get_table_preserves_compatible_and_metric_ordering(
    mcp_server: FastMCP, order_by: list[str]
) -> None:
    """Metric ordering is not mistaken for a required join dimension."""
    view: MagicMock = _make_view()
    view.get_compatible_dimensions.return_value = ["country_name"]
    with (
        patch(
            "superset.daos.semantic_layer.SemanticViewDAO.find_by_id", return_value=view
        ),
        patch.object(
            get_table_module,
            "execute_tabular_query",
            return_value=chart_data_command_result([], columns=[]),
        ) as execute,
    ):
        async with Client(mcp_server) as client:
            result: Any = await client.call_tool(
                "get_table",
                {
                    "request": {
                        "view_id": 5,
                        "metrics": ["bookings"],
                        "order_by": order_by,
                    }
                },
            )
        data: dict[str, Any] = json.loads(result.content[0].text)
    assert data["success"] is True
    execute.assert_called_once()
    assert [name for name, _ in execute.call_args.args[2]["orderby"]] == order_by
    if "country_name" in order_by:
        view.get_compatible_dimensions.assert_called_once_with(["bookings"], [])
    else:
        view.get_compatible_dimensions.assert_not_called()


@pytest.mark.usefixtures("semantic_layers_enabled")
@pytest.mark.parametrize("longhand", [False, True])
@pytest.mark.asyncio
async def test_temporal_filter_spellings_delegate_to_execution(
    mcp_server: FastMCP, longhand: bool
) -> None:
    """Both temporal spellings execute even when discovery excludes the axis."""
    view: MagicMock = _make_view()
    view.columns.append(_make_column("order_ts", True))
    view.get_compatible_dimensions.return_value = ["country_name"]
    request: dict[str, Any] = {"view_id": 5, "metrics": ["bookings"]}
    temporal_filter: dict[str, str] = {
        "col": "order_ts",
        "op": "TEMPORAL_RANGE",
        "val": "2024-01-01 : 2024-03-01",
    }
    if longhand:
        request["filters"] = [temporal_filter]
    else:
        request.update(time_column="order_ts", time_range=temporal_filter["val"])
    with (
        patch(
            "superset.daos.semantic_layer.SemanticViewDAO.find_by_id", return_value=view
        ),
        patch.object(
            get_table_module,
            "execute_tabular_query",
            return_value=chart_data_command_result([], columns=[]),
        ) as execute,
    ):
        async with Client(mcp_server) as client:
            result: Any = await client.call_tool("get_table", {"request": request})
        data: dict[str, Any] = json.loads(result.content[0].text)
    assert data["success"] is True
    execute.assert_called_once()
    assert execute.call_args.args[2]["filters"] == [temporal_filter]
    view.get_compatible_dimensions.assert_not_called()


@pytest.mark.usefixtures("semantic_layers_enabled")
@pytest.mark.parametrize(
    "usage", ["ordinary_filter", "groupby", "ordering", "temporal_range"]
)
@pytest.mark.parametrize("temporal", [False, True])
@pytest.mark.asyncio
async def test_temporal_column_identity_controls_compatibility_exemption(
    mcp_server: FastMCP, usage: str, temporal: bool
) -> None:
    """An undiscovered time axis remains usable; ordinary columns are rejected."""
    view: MagicMock = _make_view()
    view.columns.append(_make_column("order_ts", True))
    view.get_compatible_dimensions.return_value = []
    column: str = "order_ts" if temporal else "country_name"
    request: dict[str, Any] = {
        "view_id": 5,
        "metrics": ["bookings"],
    }
    if usage == "ordinary_filter":
        request["filters"] = [{"col": column, "op": "==", "val": "2024-02-01"}]
    elif usage == "groupby":
        request["dimensions"] = [column]
    elif usage == "ordering":
        request["order_by"] = [column]
    else:
        request["filters"] = [
            {"col": column, "op": "TEMPORAL_RANGE", "val": "2024-01-01 : 2024-03-01"}
        ]
    with (
        patch(
            "superset.daos.semantic_layer.SemanticViewDAO.find_by_id", return_value=view
        ),
        patch.object(
            get_table_module,
            "execute_tabular_query",
            return_value=chart_data_command_result([], columns=[]),
        ) as execute,
    ):
        async with Client(mcp_server) as client:
            result: Any = await client.call_tool("get_table", {"request": request})
        data: dict[str, Any] = json.loads(result.content[0].text)
    assert data["success"] is temporal
    if temporal:
        execute.assert_called_once()
        view.get_compatible_dimensions.assert_not_called()
    else:
        assert data["error_type"] == "ValidationError"
        assert column in data["error"]
        execute.assert_not_called()


class TestGetTableTimeRangeValidation:
    """GetTableRequest.time_range rejects values get_since_until() would
    otherwise silently resolve to an unbounded, full-table range.

    See the shared validator in
    superset.mcp_service.common.time_range_validation.
    """

    def test_valid_relative_range_passes(self) -> None:
        from superset.mcp_service.semantic_layer.schemas import GetTableRequest

        req = GetTableRequest.model_validate(
            {"dataset_id": 1, "metrics": ["count"], "time_range": "Last 30 days"}
        )
        assert req.time_range == "Last 30 days"

    def test_iso_range_passes(self) -> None:
        from superset.mcp_service.semantic_layer.schemas import GetTableRequest

        req = GetTableRequest.model_validate(
            {
                "dataset_id": 1,
                "metrics": ["count"],
                "time_range": "2003-01-01 : 2004-01-01",
            }
        )
        assert req.time_range == "2003-01-01 : 2004-01-01"

    def test_bracket_shorthand_normalizes(self) -> None:
        from superset.mcp_service.semantic_layer.schemas import GetTableRequest

        req = GetTableRequest.model_validate(
            {"dataset_id": 1, "metrics": ["count"], "time_range": "[quarter]"}
        )
        assert req.time_range == "Last quarter"

    @pytest.mark.parametrize(
        "bad_value",
        ["banana", "this week", "this month", "last week", "yesterday", "[decade]"],
    )
    def test_previously_silent_values_now_raise(self, bad_value: str) -> None:
        """Live testing against dataset 28 (cleaned_sales_data, 2823 rows)
        showed these values returned the entire table with success: true
        and empty warnings. They must now raise a ValidationError."""
        from pydantic import ValidationError

        from superset.mcp_service.semantic_layer.schemas import GetTableRequest

        with pytest.raises(ValidationError, match="Unrecognized time_range"):
            GetTableRequest.model_validate(
                {"dataset_id": 1, "metrics": ["count"], "time_range": bad_value}
            )

    def test_none_passes(self) -> None:
        from superset.mcp_service.semantic_layer.schemas import GetTableRequest

        req = GetTableRequest.model_validate(
            {"dataset_id": 1, "metrics": ["count"], "time_range": None}
        )
        assert req.time_range is None


class TestGetTableTemporalRangeFilterValidation:
    """A TEMPORAL_RANGE spelled out longhand in `filters` gets the same
    validation as the dedicated `time_range` field -- otherwise the
    identical silent full-table match stays reachable through that field.
    """

    @staticmethod
    def _request(val: Any) -> dict[str, Any]:
        return {
            "dataset_id": 1,
            "metrics": ["count"],
            "filters": [{"col": "ts", "op": "TEMPORAL_RANGE", "val": val}],
        }

    @pytest.mark.parametrize("bad_value", ["banana", "this month", "Last nonsense"])
    def test_malformed_temporal_range_filter_rejected(self, bad_value: str) -> None:
        from pydantic import ValidationError

        from superset.mcp_service.semantic_layer.schemas import GetTableRequest

        with pytest.raises(ValidationError, match="Unrecognized time_range"):
            GetTableRequest.model_validate(self._request(bad_value))

    def test_temporal_range_filter_normalizes_like_time_range(self) -> None:
        from superset.mcp_service.semantic_layer.schemas import GetTableRequest

        req = GetTableRequest.model_validate(self._request("Last hour"))
        assert req.filters[0].val == (
            "DATEADD(DATETIME('now'), -1, HOUR) : DATETIME('now')"
        )

    def test_valid_temporal_range_filter_unchanged(self) -> None:
        from superset.mcp_service.semantic_layer.schemas import GetTableRequest

        req = GetTableRequest.model_validate(self._request("Last 7 days"))
        assert req.filters[0].val == "Last 7 days"

    def test_non_temporal_operator_value_untouched(self) -> None:
        from superset.mcp_service.semantic_layer.schemas import GetTableRequest

        req = GetTableRequest.model_validate(
            {
                "dataset_id": 1,
                "metrics": ["count"],
                "filters": [{"col": "fruit", "op": "==", "val": "banana"}],
            }
        )
        assert req.filters[0].val == "banana"


@pytest.mark.parametrize("is_builtin", [False, True])
@pytest.mark.parametrize("empty", [False, True])
def test_response_preserves_execution_time_bounds(
    is_builtin: bool, empty: bool
) -> None:
    """Use execution metadata, including for empty results, rather than reparse."""
    from datetime import datetime

    from superset.mcp_service.semantic_layer.schemas import GetTableRequest

    request = GetTableRequest(
        dataset_id=42 if is_builtin else None,
        view_id=None if is_builtin else 1,
        metrics=["count"],
        time_range="Last month",
    )
    response = get_table_module._build_response(
        request,
        is_builtin,
        "orders",
        {
            "data": [] if empty else [{"count": 3}],
            "colnames": ["count"],
            "from_dttm": datetime(2026, 6, 1),
            "to_dttm": datetime(2026, 7, 1),
            "is_cached": True,
        },
        10,
        [],
    )
    data = response.model_dump(mode="json")
    assert data["from_dttm"] == "2026-06-01T00:00:00"
    assert data["to_dttm"] == "2026-07-01T00:00:00"


@pytest.mark.parametrize("source_field", ["dataset_id", "view_id"])
@pytest.mark.parametrize("expression", ["2025-01-01 : ", " : 2025-02-01"])
@pytest.mark.asyncio
async def test_get_table_rejects_open_ended_range_before_execution(
    mcp_server: FastMCP, source_field: str, expression: str
) -> None:
    """Open-ended MCP input cannot reach the shared comparison-filter rewrite."""
    from fastmcp.exceptions import ToolError

    with patch.object(get_table_module, "execute_tabular_query") as execute:
        async with Client(mcp_server) as client:
            with pytest.raises(ToolError, match="Unrecognized time_range"):
                await client.call_tool(
                    "get_table",
                    {
                        "request": {
                            source_field: 1,
                            "metrics": ["count"],
                            "time_range": expression,
                        }
                    },
                )
    execute.assert_not_called()


@pytest.mark.usefixtures("semantic_layers_enabled")
@pytest.mark.parametrize("dimensions", [[], ["country_name"]])
@pytest.mark.asyncio
async def test_get_table_rejects_unselected_incompatible_filter(
    mcp_server: FastMCP,
    dimensions: list[str],
) -> None:
    """Filtering still requires a join when the dimension is absent from groupby."""
    view: MagicMock = _make_view()
    view.columns.append(_make_column("product_name"))
    view.get_compatible_dimensions.return_value = ["country_name"]
    with (
        patch(
            "superset.daos.semantic_layer.SemanticViewDAO.find_by_id", return_value=view
        ),
        patch.object(get_table_module, "execute_tabular_query") as execute,
        patch.object(get_table_module, "_build_query_dict") as build,
    ):
        async with Client(mcp_server) as client:
            result: Any = await client.call_tool(
                "get_table",
                {
                    "request": {
                        "view_id": 5,
                        "metrics": ["bookings"],
                        "dimensions": dimensions,
                        "filters": [
                            {"col": "product_name", "op": "==", "val": "Widget"}
                        ],
                    }
                },
            )
        data: dict[str, Any] = json.loads(result.content[0].text)
    assert data["success"] is False
    assert data["error_type"] == "ValidationError"
    assert "product_name" in data["error"]
    view.get_compatible_dimensions.assert_called_once_with(["bookings"], [])
    build.assert_not_called()
    execute.assert_not_called()


@pytest.mark.usefixtures("semantic_layers_enabled")
@pytest.mark.asyncio
async def test_get_table_compatible_filter_without_groupby(mcp_server: FastMCP) -> None:
    """A filter-only compatible dimension is validated and retained in the query."""
    view: MagicMock = _make_view()
    view.get_compatible_dimensions.return_value = ["country_name"]
    with (
        patch(
            "superset.daos.semantic_layer.SemanticViewDAO.find_by_id", return_value=view
        ),
        patch.object(
            get_table_module,
            "execute_tabular_query",
            return_value=chart_data_command_result([], columns=[]),
        ) as execute,
    ):
        async with Client(mcp_server) as client:
            result: Any = await client.call_tool(
                "get_table",
                {
                    "request": {
                        "view_id": 5,
                        "metrics": ["bookings"],
                        "dimensions": [],
                        "filters": [{"col": "country_name", "op": "==", "val": "GB"}],
                    }
                },
            )
        data: dict[str, Any] = json.loads(result.content[0].text)
    assert data["success"] is True
    view.get_compatible_dimensions.assert_called_once_with(["bookings"], [])
    execute.assert_called_once()
    assert execute.call_args.args[2]["filters"] == [
        {"col": "country_name", "op": "==", "val": "GB"}
    ]


@pytest.mark.parametrize("explicit_column", [False, True])
def test_grain_is_validated_for_selected_column(
    temporal_view: MagicMock,
    explicit_column: bool,
) -> None:
    """A grain supported by another temporal column is not silently substituted."""
    temporal_view.columns.append(_make_column("signup_date", True))
    temporal_view.implementation.get_dimensions.return_value.extend(
        [
            Dimension(
                id="signup_date",
                name="signup_date",
                type=pa.timestamp("us"),
                grains=frozenset({Grains.DAY, Grains.YEAR}),
            ),
        ]
    )
    result: Any = get_table_module._resolve_external_view(
        GetTableRequest(
            view_id=5,
            dimensions=["signup_date"],
            time_grain="P1M",
            time_column="signup_date" if explicit_column else None,
        )
    )
    assert isinstance(result, SemanticLayerError)
    assert result.error_type == "ValidationError"
    assert "signup_date" in result.error
    assert "P1D (Day)" in result.error
    assert "P1Y (Year)" in result.error
    assert "P1M (Month)" not in result.error


def test_time_range_uses_the_selected_grain_axis(temporal_view: MagicMock) -> None:
    """The filter granularity and BASE_AXIS refer to the same selected dimension."""
    temporal_view.columns.append(_make_column("signup_date", True))
    temporal_view.implementation.get_dimensions.return_value.append(
        Dimension(
            id="signup_date__month",
            name="signup_date",
            type=pa.timestamp("us"),
            grains=frozenset({Grains.MONTH}),
        )
    )
    request: GetTableRequest = GetTableRequest(
        view_id=5,
        dimensions=["signup_date"],
        time_grain="P1M",
        time_range="2024-01-01 : 2024-03-01",
    )
    resolved: Any = get_table_module._resolve_external_view(request)
    assert not isinstance(resolved, SemanticLayerError)
    query: dict[str, Any] = get_table_module._build_query_dict(
        request,
        resolved.time_col,
        resolved.grain_column,
    )
    assert query["granularity"] == "signup_date"
    assert query["columns"][0]["sqlExpression"] == query["granularity"]
    assert query["columns"][0]["timeGrain"] == "P1M"
    assert query["filters"] == [
        {"col": "signup_date", "op": "TEMPORAL_RANGE", "val": request.time_range}
    ]


@pytest.mark.usefixtures("semantic_layers_enabled")
@pytest.mark.asyncio
@pytest.mark.parametrize("scope", [None, "7"])
async def test_get_table_guest_rls_denies_before_semantic_provider(
    mcp_server: FastMCP,
    mock_auth: MagicMock,
    scope: str | None,
) -> None:
    """get_table refuses a guest with applicable RLS before calling the provider."""
    token: GuestToken = {
        "user": {},
        "resources": [],
        "iat": 0,
        "exp": 1,
        "rls_rules": [GuestTokenRlsRule(dataset=scope, clause="category = 'a'")],
    }
    mock_auth.return_value = GuestUser(token=token, roles=[])
    view: SemanticView = SemanticView(id=7, name="rows")
    provider: MagicMock = MagicMock()
    with (
        patch(
            "superset.daos.semantic_layer.SemanticViewDAO.find_by_id", return_value=view
        ),
        patch.object(security_manager, "can_access_all_datasources", return_value=True),
        patch.object(SemanticView, "implementation", property(lambda self: provider)),
        patch.dict(current_app.config, {"MCP_GUEST_ALLOWED_TOOLS": {"get_table"}}),
    ):
        async with Client(mcp_server) as client:
            data: dict[str, Any] = json.loads(
                (
                    await client.call_tool(
                        "get_table",
                        {"request": {"view_id": 7, "metrics": ["total"]}},
                    )
                )
                .content[0]
                .text
            )
    assert data["success"] is False
    assert data["error_type"] == "AccessDenied"
    assert "cannot enforce guest row-level" in data["message"]
    provider.get_dimensions.assert_not_called()
    provider.get_table.assert_not_called()


@pytest.mark.parametrize("version", [None, "stale-version"])
def test_external_view_selection_version_is_validation_error(
    temporal_view: MagicMock,
    version: str | None,
) -> None:
    temporal_view.implementation.validate_selection_version.side_effect = ValueError(
        "Please explicitly reselect current member IDs"
    )
    result: object = get_table_module._resolve_external_view(
        GetTableRequest(
            view_id=5, metrics=["bookings"], semantic_selection_version=version
        )
    )
    assert isinstance(result, SemanticLayerError)
    assert result.error_type == "ValidationError"
    assert "explicitly reselect" in result.error
    temporal_view.implementation.validate_selection_version.assert_called_once_with(
        version
    )


def test_external_view_malformed_configuration_is_sanitized(
    temporal_view: MagicMock,
) -> None:
    from unittest.mock import PropertyMock

    from superset.utils import json

    type(temporal_view).implementation = PropertyMock(
        side_effect=json.JSONDecodeError("PRIVATE_CONFIG", "{", 1)
    )
    result: object = get_table_module._resolve_external_view(
        GetTableRequest(view_id=5, metrics=["bookings"])
    )
    assert isinstance(result, SemanticLayerError)
    assert result.error_type == "ConfigurationError"
    assert result.error == "The semantic view configuration is invalid."


@pytest.mark.asyncio
async def test_get_table_exposes_filters_to_jinja_macros(
    mcp_server: FastMCP,
) -> None:
    """get_table publishes the same Jinja inputs as other ChartDataCommand paths.

    Uses the real QueryContextFactory so ``_apply_granularity`` strips the
    TEMPORAL_RANGE filter; execute_tabular_query overlays the original range.
    """
    from flask import g

    from tests.unit_tests.charts.data.form_data_test import (
        assert_request_dependent_jinja_macros,
    )

    mock_ds = _make_dataset(7)
    observed: dict[str, bool] = {}

    def run_query(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        processed_filters = g.form_data["queries"][0]["filters"] or []
        assert all(
            (flt.get("op") if isinstance(flt, dict) else None) != "TEMPORAL_RANGE"
            for flt in processed_filters
        )
        # get_table has no url_params; skip that chart-only assertion.
        assert_request_dependent_jinja_macros(expected_url_param=None)
        observed["ran"] = True
        return {
            "queries": [
                {
                    "data": [{"region": "North"}],
                    "colnames": ["region"],
                    "rowcount": 1,
                }
            ]
        }

    with (
        patch("superset.daos.dataset.DatasetDAO.find_by_id", return_value=mock_ds),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand.validate",
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand.run",
            side_effect=run_query,
        ),
        patch(
            "superset.common.query_context_factory.QueryContextFactory._convert_to_model",
            return_value=mock_ds,
        ),
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "get_table",
                {
                    "request": {
                        "dataset_id": 7,
                        "metrics": ["revenue"],
                        "dimensions": ["region"],
                        "filters": [
                            {"col": "region", "op": "IN", "val": ["North"]},
                        ],
                        "time_range": "Last week",
                    }
                },
            )

    assert not result.is_error
    assert observed["ran"] is True


@pytest.mark.asyncio
async def test_get_table_time_column_without_time_range_is_not_a_jinja_range(
    mcp_server: FastMCP,
) -> None:
    """time_column plus a comparison filter is not get_time_filter()'s range."""
    from superset.constants import NO_TIME_RANGE
    from superset.jinja_context import ExtraCache

    mock_ds = _make_dataset(7)
    observed: dict[str, bool] = {}

    def run_query(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        assert ExtraCache().get_time_filter().time_range == NO_TIME_RANGE
        observed["ran"] = True
        return {
            "queries": [
                {
                    "data": [{"region": "North"}],
                    "colnames": ["region"],
                    "rowcount": 1,
                }
            ]
        }

    with (
        patch("superset.daos.dataset.DatasetDAO.find_by_id", return_value=mock_ds),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand.validate",
        ),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand.run",
            side_effect=run_query,
        ),
        patch(
            "superset.common.query_context_factory.QueryContextFactory._convert_to_model",
            return_value=mock_ds,
        ),
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "get_table",
                {
                    "request": {
                        "dataset_id": 7,
                        "metrics": ["revenue"],
                        "time_column": "created_at",
                        "filters": [
                            {"col": "created_at", "op": ">=", "val": "Q1"},
                        ],
                    }
                },
            )

    assert not result.is_error
    assert observed["ran"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "value,expected", [({1: "a"}, {"1": "a"}), ([1.0, float("inf")], [1.0, None])]
)
async def test_get_table_normalizes_nested_builtin_cells(
    mcp_server: FastMCP, value: Any, expected: Any
) -> None:
    """get_table returns tabular data for a built-in dataset."""
    mock_ds = _make_dataset(42)
    query_result = chart_data_command_result(
        [
            {
                "created_at": pd.Timestamp("2026-09-02T10:11:12Z"),
                "revenue": value,
            }
        ],
        columns=["created_at", "revenue"],
        coltypes=[GenericDataType.TEMPORAL, GenericDataType.NUMERIC],
    )

    with (
        patch("superset.daos.dataset.DatasetDAO.find_by_id", return_value=mock_ds),
        patch(
            "superset.commands.chart.data.get_data_command.ChartDataCommand"
        ) as mock_command_cls,
        patch(
            "superset.common.query_context_factory.QueryContextFactory"
        ) as mock_factory_cls,
    ):
        mock_command_cls.return_value.run.return_value = query_result
        mock_factory_cls.return_value.create.return_value = MagicMock()

        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "get_table",
                {
                    "request": {
                        "dataset_id": 42,
                        "metrics": ["revenue"],
                        "dimensions": ["created_at"],
                    }
                },
            )
        data = json.loads(result.content[0].text)

    assert data["data"][0]["revenue"] == expected
    assert data["success"] is True
    assert data["row_count"] == 1
    assert data["source"] == "builtin"
    assert data["dataset_id"] == 42
    assert data["dataset_name"] == mock_ds.table_name


@pytest.mark.usefixtures("semantic_layers_enabled")
@pytest.mark.asyncio
async def test_get_table_returns_time_range_limit_error(
    mcp_server: FastMCP,
    temporal_view: MagicMock,
) -> None:
    """A query outside the time range limits keeps its own error type."""
    from superset.time_range_limits.policy import TimeRangeLimitError

    message = "Range can't be longer than 7 days. This one is 30 days."
    with patch.object(
        get_table_module,
        "execute_tabular_query",
        side_effect=TimeRangeLimitError(
            "MAX_SPAN_EXCEEDED", message, {"rule": "max_span"}
        ),
    ):
        async with Client(mcp_server) as client:
            result = await client.call_tool(
                "get_table",
                {
                    "request": {
                        "view_id": 5,
                        "metrics": ["bookings"],
                        "dimensions": ["metric_time", "country_name"],
                    }
                },
            )

    returned = SemanticLayerError.model_validate(json.loads(result.content[0].text))
    assert returned.error_type == "TIME_RANGE_LIMIT_ERROR"
    assert returned.message == message


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", [False, True])
async def test_sdk_fault_retains_mcp_query_error_without_cause(
    mcp_server: FastMCP,
    monkeypatch: pytest.MonkeyPatch,
    app_context: None,
    transport: bool,
) -> None:
    """The MCP entry point preserves safe host errors in its QueryError envelope."""
    error: Exception = (
        ProviderRequestError(
            ProviderRequestFailure.HTTP_STATUS, status=403, provider="MetricFlow"
        )
        if transport
        else SemanticBackendError()
    )
    error.__cause__ = ValueError("private-provider-cause")
    dispatcher: Mock = Mock(side_effect=error)

    async def fail_query(*args: Any, **kwargs: Any) -> None:
        execute_semantic_query(dispatcher)

    monkeypatch.setattr(get_table_module, "_run_get_table_query", fail_query)
    client: Client
    async with Client(mcp_server) as client:
        result: CallToolResult = await client.call_tool(
            "get_table", {"request": {"dataset_id": 42, "metrics": ["revenue"]}}
        )
    returned: SemanticLayerError = SemanticLayerError.model_validate(
        json.loads(result.content[0].text)
    )
    assert returned.error_type == "QueryError"
    assert "private-provider" not in returned.message
    if transport:
        assert str(error) in returned.message
    dispatcher.assert_called_once()


@pytest.mark.usefixtures("semantic_layers_enabled")
@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["factory", "dimensions", "metrics"])
async def test_transport_failure_during_mcp_preparation_is_query_error(
    mcp_server: FastMCP,
    caplog: pytest.LogCaptureFixture,
    stage: str,
) -> None:
    """Transport failures before query dispatch use the safe QueryError envelope."""
    caplog.set_level("DEBUG")
    error: ProviderRequestError = ProviderRequestError(
        ProviderRequestFailure.HTTP_STATUS, status=403, provider="MetricFlow"
    )
    error.__cause__ = ValueError("private-preparation-cause")
    provider: MagicMock = MagicMock()
    provider.get_dimensions.return_value = []
    provider.get_metrics.return_value = []
    factory: MagicMock = MagicMock(return_value=provider)
    if stage == "factory":
        factory.side_effect = error
    else:
        getattr(provider, f"get_{stage}").side_effect = error
    view: SemanticView = SemanticView(id=7, name="Orders", configuration="{}")
    execute: MagicMock = MagicMock()
    with (
        patch(
            "superset.daos.semantic_layer.SemanticViewDAO.find_by_id", return_value=view
        ),
        patch.object(SemanticView, "raise_for_access"),
        patch.object(SemanticView, "implementation", property(lambda self: factory())),
        patch.object(get_table_module, "execute_tabular_query", execute),
    ):
        client: Client
        async with Client(mcp_server) as client:
            result: CallToolResult = await client.call_tool(
                "get_table", {"request": {"view_id": 7, "metrics": ["revenue"]}}
            )
    returned: SemanticLayerError = SemanticLayerError.model_validate(
        json.loads(result.content[0].text)
    )
    assert returned.error_type == "QueryError"
    assert returned.error_code == "GENERIC_BACKEND_ERROR"
    assert str(error) in returned.message
    assert "private-preparation" not in returned.message
    assert "private-preparation" not in caplog.text
    execute.assert_not_called()
    provider.get_table.assert_not_called()


@pytest.mark.usefixtures("semantic_layers_enabled")
@pytest.mark.asyncio
async def test_transport_failure_during_mcp_compatibility_is_query_error(
    mcp_server: FastMCP,
    temporal_view: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A later discovery request gets the same envelope after resolution succeeds."""
    caplog.set_level("DEBUG")
    error: ProviderRequestError = ProviderRequestError(ProviderRequestFailure.TIMEOUT)
    error.__cause__ = ValueError("private-compatibility-cause")
    temporal_view.get_compatible_dimensions.side_effect = error
    client: Client
    async with Client(mcp_server) as client:
        result: CallToolResult = await client.call_tool(
            "get_table",
            {
                "request": {
                    "view_id": 5,
                    "metrics": ["bookings"],
                    "dimensions": ["country_name"],
                }
            },
        )
    returned: SemanticLayerError = SemanticLayerError.model_validate(
        json.loads(result.content[0].text)
    )
    assert returned.error_type == "QueryError"
    assert returned.error_code == "GENERIC_BACKEND_ERROR"
    assert str(error) in returned.message
    assert "private-compatibility" not in returned.message
    assert "private-compatibility" not in caplog.text
    temporal_view.get_compatible_dimensions.assert_called_once()


@pytest.mark.usefixtures("semantic_layers_enabled")
@pytest.mark.asyncio
async def test_selected_metric_grain_intersection_rejects_before_execution(
    temporal_view: MagicMock,
    mcp_server: FastMCP,
) -> None:
    """Catalog DAY support must not leak into a MONTH-only metric context."""
    temporal_view.get_compatible_dimension_metadata.side_effect = None
    temporal_view.get_compatible_dimension_metadata.return_value = {
        Dimension(
            "metric_time",
            "metric_time",
            pa.timestamp("us"),
            grains=frozenset({Grains.MONTH}),
        )
    }
    execute: MagicMock
    client: Client
    with patch.object(get_table_module, "execute_tabular_query") as execute:
        async with Client(mcp_server) as client:
            response: Any = await client.call_tool(
                "get_table",
                {
                    "request": {
                        "view_id": 5,
                        "metrics": ["bookings"],
                        "dimensions": ["metric_time"],
                        "time_grain": "P1D",
                    }
                },
            )
        result: dict[str, Any] = json.loads(response.content[0].text)
    assert result["success"] is False
    assert result["error_type"] == "ValidationError"
    assert "P1M" in result["error"]
    execute.assert_not_called()


@pytest.mark.usefixtures("semantic_layers_enabled")
@pytest.mark.parametrize(
    ("dimension", "grain", "code", "error"),
    [
        (
            "metric_time",
            "P1D",
            "INVALID_QUERY",
            "Unsupported grain 'P1D' for 'metric_time'. "
            "Choose one of: PT1H (Hour), P1M (Month), P1Y (Year).",
        ),
        (
            "metric_time",
            None,
            "INVALID_QUERY",
            "'metric_time' needs a grain with the selected metrics. "
            "Choose one of: PT1H (Hour), P1M (Month), P1Y (Year).",
        ),
        # Nothing to choose from: the remedy is to drop the grain.
        (
            "country_name",
            "P1M",
            "INVALID_QUERY",
            "Unsupported grain 'P1M' for 'country_name'. Remove the time grain.",
        ),
        # The caller's own grain is echoed, so an oversized one is cut.
        (
            "country_name",
            "P" + "0" * 100 + "1D",
            "INVALID_QUERY",
            f"Unsupported grain 'P{'0' * 31}' for 'country_name'. "
            "Remove the time grain.",
        ),
        # The view has the field but the metrics can't reach it: the grain is
        # not the problem, so the refusal is the unrelated-fields one.
        (
            "signup_date",
            "P1D",
            "UNRELATED_FIELDS",
            "Dimension(s) ['signup_date'] are not compatible with the selected "
            "metric(s) ['bookings'] for view 'view_5'. "
            "Call get_compatible_dimensions for the valid combinations.",
        ),
        (
            "no_such_field",
            "P1D",
            "INVALID_QUERY",
            "Unsupported grain selection for 'no_such_field'.",
        ),
    ],
)
@pytest.mark.asyncio
async def test_explicit_grain_refusal_says_what_to_change(
    temporal_view: MagicMock,
    mcp_server: FastMCP,
    dimension: str,
    grain: str | None,
    code: str,
    error: str,
) -> None:
    """A per-dimension grain refusal names the values to send instead."""
    temporal_view.columns = [
        *temporal_view.columns,
        _make_column("signup_date", True),
    ]
    temporal_view.get_compatible_dimension_metadata.side_effect = None
    temporal_view.get_compatible_dimension_metadata.return_value = {
        Dimension(
            "metric_time",
            "metric_time",
            pa.timestamp("us"),
            grains=frozenset({Grains.YEAR, Grains.HOUR, Grains.MONTH}),
            allows_default_grain=False,
            omitted_grain=Grains.MONTH,
            ungrained_filter=Grains.MONTH,
        ),
        Dimension("country_name", "country_name", pa.string()),
    }
    execute: MagicMock
    client: Client
    with patch.object(get_table_module, "execute_tabular_query") as execute:
        async with Client(mcp_server) as client:
            response: Any = await client.call_tool(
                "get_table",
                {
                    "request": {
                        "view_id": 5,
                        "metrics": ["bookings"],
                        "dimensions": [dimension],
                        "dimension_grains": {dimension: grain},
                    }
                },
            )
        result: dict[str, Any] = json.loads(response.content[0].text)
    assert result["success"] is False
    assert result["error_type"] == "ValidationError"
    assert result["error_code"] == code
    assert result["error"] == error
    execute.assert_not_called()


@pytest.mark.usefixtures("semantic_layers_enabled")
@pytest.mark.parametrize(
    ("supported", "time_grain", "code", "error"),
    [
        # The metrics exclude the column: say so, as for dimension_grains.
        (
            False,
            "P1D",
            "UNRELATED_FIELDS",
            "Dimension(s) ['metric_time'] are not compatible with the selected "
            "metric(s) ['bookings'] for view 'view_5'. "
            "Call get_compatible_dimensions for the valid combinations.",
        ),
        # The caller's own grain is echoed, so an oversized one is cut.
        (
            True,
            "P" + "0" * 100 + "1D",
            "INVALID_QUERY",
            f"Unsupported time_grain 'P{'0' * 31}' on view 'view_5', column "
            "'metric_time'. Queryable grains: P1M (Month).",
        ),
    ],
)
@pytest.mark.asyncio
async def test_time_grain_refusal_says_what_to_change(
    temporal_view: MagicMock,
    mcp_server: FastMCP,
    supported: bool,
    time_grain: str,
    code: str,
    error: str,
) -> None:
    """The top-level grain parameter refuses like the per-dimension one."""
    temporal_view.get_compatible_dimension_metadata.side_effect = None
    temporal_view.get_compatible_dimension_metadata.return_value = {
        Dimension("country_name", "country_name", pa.string()),
        *(
            [
                Dimension(
                    "metric_time",
                    "metric_time",
                    pa.timestamp("us"),
                    grains=frozenset({Grains.MONTH}),
                )
            ]
            if supported
            else []
        ),
    }
    execute: MagicMock
    client: Client
    with patch.object(get_table_module, "execute_tabular_query") as execute:
        async with Client(mcp_server) as client:
            response: Any = await client.call_tool(
                "get_table",
                {
                    "request": {
                        "view_id": 5,
                        "metrics": ["bookings"],
                        "dimensions": ["metric_time"],
                        "time_grain": time_grain,
                    }
                },
            )
        result: dict[str, Any] = json.loads(response.content[0].text)
    assert result["success"] is False
    assert result["error_code"] == code
    assert result["error"] == error
    execute.assert_not_called()


@pytest.mark.usefixtures("semantic_layers_enabled")
@pytest.mark.asyncio
async def test_old_configuration_mcp_request_returns_recovery_without_execution(
    temporal_view: MagicMock, mcp_server: FastMCP
) -> None:
    from superset.semantic_layers.exceptions import SemanticLayerConfigurationError

    temporal_view.get_compatible_dimension_metadata.side_effect = (
        SemanticLayerConfigurationError()
    )
    execute: MagicMock
    client: Client
    with patch.object(get_table_module, "execute_tabular_query") as execute:
        async with Client(mcp_server) as client:
            response: Any = await client.call_tool(
                "get_table",
                {
                    "request": {
                        "view_id": 5,
                        "metrics": ["bookings"],
                        "dimensions": ["metric_time"],
                    }
                },
            )
        result: dict[str, Any] = json.loads(response.content[0].text)
    assert result["success"] is False
    assert result["error_type"] == "SemanticViewConfigurationError"
    assert result["error_code"] == "INVALID_QUERY"
    assert "Re-select fields" in result["error"]
    execute.assert_not_called()


@pytest.mark.usefixtures("semantic_layers_enabled")
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "grains",
    [{}, {"metric_time": None}, {"metric_time": "P1M"}, {"metric_time": "P1Y"}],
)
async def test_assembled_table_preserves_omitted_native_and_bucket_intent(
    temporal_view: MagicMock,
    mcp_server: FastMCP,
    grains: dict[str, str | None],
) -> None:
    query_result: dict[str, Any] = chart_data_command_result(
        [{"metric_time": "2026-01-01", "bookings": 3}],
        coltypes=[GenericDataType.TEMPORAL, GenericDataType.NUMERIC],
    )
    execute: MagicMock
    client: Client
    with patch.object(
        get_table_module, "execute_tabular_query", return_value=query_result
    ) as execute:
        async with Client(mcp_server) as client:
            response: Any = await client.call_tool(
                "get_table",
                {
                    "request": {
                        "view_id": 5,
                        "metrics": ["bookings"],
                        "dimensions": ["metric_time"],
                        "dimension_grains": grains,
                        "filters": [
                            {
                                "col": "metric_time",
                                "op": ">=",
                                "val": "2026-01-01",
                                "grain": None,
                            }
                        ],
                    }
                },
            )
        result: dict[str, Any] = json.loads(response.content[0].text)
    if grains.get("metric_time") == "P1Y":
        assert result["error_type"] == "ValidationError"
        execute.assert_not_called()
    else:
        assert result["success"] is True
        query: dict[str, Any] = execute.call_args.args[2]
        assert "grain" in query["filters"][0]
        assert query["filters"][0]["grain"] is None
        if grains:
            assert query["extras"]["dimension_grains"] == grains
        else:
            assert query["columns"] == ["metric_time"]


@pytest.mark.usefixtures("semantic_layers_enabled")
@pytest.mark.asyncio
async def test_assembled_table_keeps_independent_dimension_and_filter_grains(
    temporal_view: MagicMock,
    mcp_server: FastMCP,
) -> None:
    temporal_view.columns.append(_make_column("shipped_at", True))
    temporal_view.implementation.get_dimensions.return_value.append(
        Dimension(
            "shipped_at",
            "shipped_at",
            pa.timestamp("us"),
            grains=frozenset({Grains.DAY, Grains.MONTH}),
        )
    )
    execute: MagicMock
    client: Client
    with patch.object(
        get_table_module,
        "execute_tabular_query",
        return_value=chart_data_command_result(
            [{"metric_time": "2026-01-01", "shipped_at": "2026-01-02", "bookings": 3}],
            coltypes=[
                GenericDataType.TEMPORAL,
                GenericDataType.TEMPORAL,
                GenericDataType.NUMERIC,
            ],
        ),
    ) as execute:
        async with Client(mcp_server) as client:
            response: Any = await client.call_tool(
                "get_table",
                {
                    "request": {
                        "view_id": 5,
                        "metrics": ["bookings"],
                        "dimensions": ["metric_time", "shipped_at"],
                        "dimension_grains": {"metric_time": "P1M", "shipped_at": "P1D"},
                        "filters": [
                            {
                                "col": "metric_time",
                                "op": "==",
                                "val": "2026-01-01",
                                "grain": "P1D",
                            }
                        ],
                    }
                },
            )
        result: dict[str, Any] = json.loads(response.content[0].text)
    assert result["success"] is True, result
    query: dict[str, Any] = execute.call_args.args[2]
    assert query["extras"]["dimension_grains"] == {
        "metric_time": "P1M",
        "shipped_at": "P1D",
    }
    assert query["filters"][0]["grain"] == "P1D"


@pytest.mark.usefixtures("semantic_layers_enabled")
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "extra",
    [
        {
            "filters": [
                {"col": "metric_time", "op": "==", "val": "2026-01-01", "grain": "P1Y"}
            ]
        },
        {"time_grain": "P1D", "dimension_grains": {"metric_time": "P1M"}},
        {"dimension_grains": {"country_name": "P1M"}},
    ],
)
async def test_assembled_table_rejects_conflicting_or_unsupported_grains(
    temporal_view: MagicMock,
    mcp_server: FastMCP,
    extra: dict[str, Any],
) -> None:
    execute: MagicMock
    client: Client
    with patch.object(get_table_module, "execute_tabular_query") as execute:
        async with Client(mcp_server) as client:
            response: Any = await client.call_tool(
                "get_table",
                {
                    "request": {
                        "view_id": 5,
                        "metrics": ["bookings"],
                        "dimensions": ["metric_time"],
                        **extra,
                    }
                },
            )
        result: dict[str, Any] = json.loads(response.content[0].text)
    assert result["error_type"] == "ValidationError"
    execute.assert_not_called()


@pytest.mark.usefixtures("semantic_layers_enabled")
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("op", "val"),
    [
        (">", "2026-03-01"),
        (">=", "2026-03-01"),
        ("<", "2026-03-01"),
        ("<=", "2026-03-01"),
        ("TEMPORAL_RANGE", "2026-03-01 : 2026-04-01"),
    ],
)
async def test_assembled_table_refuses_grain_on_range_operator(
    temporal_view: MagicMock,
    mcp_server: FastMCP,
    op: str,
    val: str,
) -> None:
    """A grain on a range filter is ambiguous (bucket or instant) and is refused."""
    execute: MagicMock
    client: Client
    with patch.object(get_table_module, "execute_tabular_query") as execute:
        async with Client(mcp_server) as client:
            response: Any = await client.call_tool(
                "get_table",
                {
                    "request": {
                        "view_id": 5,
                        "metrics": ["bookings"],
                        "dimensions": ["metric_time"],
                        "filters": [
                            {
                                "col": "metric_time",
                                "op": op,
                                "val": val,
                                "grain": "P1M",
                            }
                        ],
                    }
                },
            )
        result: dict[str, Any] = json.loads(response.content[0].text)
    assert result["error_type"] == "QueryValidationError"
    assert result["error_code"] == "INVALID_QUERY"
    assert f"'{op}'" in result["error"]
    assert "raw values" in result["error"]
    execute.assert_not_called()


@pytest.mark.parametrize("op", [">=", "<"])
def test_range_filter_without_a_grain_is_not_refused(
    temporal_view: MagicMock, op: str
) -> None:
    """Range filters stay valid when the grain is omitted or explicitly native."""
    item: dict[str, Any]
    for item in (
        {"col": "metric_time", "op": op, "val": "2026-03-01"},
        {"col": "metric_time", "op": op, "val": "2026-03-01", "grain": None},
    ):
        result: Any = get_table_module._resolve_external_view(
            GetTableRequest(
                view_id=5,
                metrics=["bookings"],
                dimensions=["metric_time"],
                filters=[item],
            )
        )
        assert isinstance(result, get_table_module._ResolvedDatasource), result


@pytest.mark.parametrize(
    "argument", ["time_grain", "dimension_grains", "filters.grain"]
)
def test_builtin_grain_error_names_the_supplied_argument(argument: str) -> None:
    extra: dict[str, Any] = (
        {
            "filters": [
                {"col": "event_time", "op": "==", "val": "2026-01-01", "grain": None}
            ]
        }
        if argument == "filters.grain"
        else {
            argument: {"event_time": None} if argument == "dimension_grains" else "P1D"
        }
    )
    result: Any = get_table_module._resolve_builtin_dataset(
        GetTableRequest(dataset_id=42, **extra)
    )
    assert isinstance(result, SemanticLayerError)
    assert argument in result.error


def test_view_bounds_leave_timezone_to_provider() -> None:
    """Bounds alone do not establish how a provider interprets them."""
    from superset.mcp_service.semantic_layer.tool.get_table import _build_response

    result = _build_response(
        GetTableRequest(view_id=5, metrics=["bookings"]),
        False,
        "view",
        {"from_dttm": "2024-01-01T00:00:00"},
        1,
        [],
    )
    assert result.from_dttm is not None
    assert result.timezone is None
    assert result.naive_time_bounds is None


def test_view_metric_expression_schema_allows_non_sql() -> None:
    """The tool schema must not describe provider expressions as SQL."""
    from superset.mcp_service.common.evidence_schemas import MetricDefinition

    description = MetricDefinition.model_json_schema()["properties"]["expression"][
        "description"
    ]
    assert "provider" in description
    assert "may not be SQL" in description


@pytest.mark.parametrize("already_present", [False, True])
def test_get_table_forwards_query_warning_without_changing_nulls(
    already_present: bool,
) -> None:
    """MCP shares chart guidance without mutating request-resolution warnings."""
    from superset.mcp_service.semantic_layer.schemas import GetTableRequest

    guidance: str = "No numeric metric values returned for this range."
    warnings: list[str] = ["Existing warning"] + ([guidance] if already_present else [])
    original: list[str] = warnings.copy()
    response: GetTableResponse = get_table_module._build_response(
        GetTableRequest(dataset_id=42, metrics=["revenue"]),
        True,
        "metrics",
        {
            "data": [{"revenue": None}],
            "colnames": ["revenue"],
            "coltypes": [GenericDataType.NUMERIC],
            "rowcount": 1,
            "warning": guidance,
        },
        1,
        warnings,
    )
    assert response.warnings == ["Existing warning", guidance]
    assert response.data == [{"revenue": None}]
    assert response.row_count == 1
    assert warnings == original


def _add_temporal_dimension(view: MagicMock, name: str) -> None:
    """Expose another temporal dimension, listed before the existing ones."""
    view.columns.insert(0, _make_column(name, True))
    view.implementation.get_dimensions.return_value.append(
        Dimension(
            id=name,
            name=name,
            type=pa.timestamp("us"),
            grains=frozenset({Grains.DAY, Grains.MONTH}),
        )
    )


def test_time_range_without_time_column_uses_the_declared_default(
    temporal_view: MagicMock,
) -> None:
    """The view's declared default time dimension takes the range, not the
    first temporal column in catalog order."""
    _add_temporal_dimension(temporal_view, "first_order_date")
    temporal_view.main_dttm_col = "metric_time"
    request: GetTableRequest = GetTableRequest(
        view_id=5,
        metrics=["bookings"],
        time_range="2025-04-01 : 2025-07-01",
    )
    resolved: Any = get_table_module._resolve_external_view(request)
    assert not isinstance(resolved, SemanticLayerError)
    assert resolved.time_col == "metric_time"
    query: dict[str, Any] = get_table_module._build_query_dict(
        request, resolved.time_col, resolved.grain_column
    )
    assert query["granularity"] == "metric_time"
    assert query["filters"] == [
        {"col": "metric_time", "op": "TEMPORAL_RANGE", "val": request.time_range}
    ]


def test_time_range_without_time_column_uses_the_only_reachable_dimension(
    temporal_view: MagicMock,
) -> None:
    """With no declared default, a temporal dimension the metrics cannot reach
    is never chosen, even when it is listed first."""
    _add_temporal_dimension(temporal_view, "first_order_date")
    temporal_view.get_compatible_dimension_metadata.side_effect = None
    temporal_view.get_compatible_dimension_metadata.return_value = {
        Dimension("metric_time", "metric_time", pa.timestamp("us")),
        Dimension("country_name", "country_name", pa.string()),
    }
    resolved: Any = get_table_module._resolve_external_view(
        GetTableRequest(view_id=5, metrics=["bookings"], time_range="Last year")
    )
    assert not isinstance(resolved, SemanticLayerError)
    assert resolved.time_col == "metric_time"


def test_time_range_without_time_column_refuses_an_ambiguous_choice(
    temporal_view: MagicMock,
) -> None:
    """With no declared default and several reachable temporal dimensions,
    the caller is asked to choose one."""
    _add_temporal_dimension(temporal_view, "first_order_date")
    resolved: Any = get_table_module._resolve_external_view(
        GetTableRequest(view_id=5, metrics=["bookings"], time_range="Last year")
    )
    assert isinstance(resolved, SemanticLayerError)
    assert resolved.error_type == "ValidationError"
    assert resolved.error_code == "INVALID_QUERY"
    assert "'first_order_date', 'metric_time'" in resolved.error
    assert "time_column" in resolved.error


@pytest.mark.parametrize("view_shape", ["ambiguous", "unreachable", "default"])
def test_no_filter_time_range_without_time_column_is_not_inferred(
    temporal_view: MagicMock, view_shape: str
) -> None:
    """``time_range="No filter"`` filters nothing, so no time dimension is
    chosen for it: it is neither refused nor reported as applied."""
    _add_temporal_dimension(temporal_view, "first_order_date")
    if view_shape == "unreachable":
        temporal_view.get_compatible_dimension_metadata.side_effect = None
        temporal_view.get_compatible_dimension_metadata.return_value = {
            Dimension("country_name", "country_name", pa.string()),
        }
    if view_shape == "default":
        temporal_view.main_dttm_col = "metric_time"
    request: GetTableRequest = GetTableRequest(
        view_id=5, metrics=["bookings"], time_range="No filter"
    )
    resolved: Any = get_table_module._resolve_external_view(request)
    assert not isinstance(resolved, SemanticLayerError)
    assert resolved.time_col is None
    assert resolved.warnings == []
    query: dict[str, Any] = get_table_module._build_query_dict(
        request, resolved.time_col, resolved.grain_column
    )
    assert "granularity" not in query
    assert all(f["op"] != "TEMPORAL_RANGE" for f in query["filters"])


def test_localized_no_filter_time_range_is_not_inferred(
    temporal_view: MagicMock,
) -> None:
    """The request locale's spelling of "No filter" is treated the same way."""
    _add_temporal_dimension(temporal_view, "first_order_date")

    def translate(text: str) -> str:
        return "Aucun filtre" if text == "No filter" else text

    with patch("superset.utils.date_parser._", side_effect=translate):
        request: GetTableRequest = GetTableRequest(
            view_id=5, metrics=["bookings"], time_range="Aucun filtre"
        )
        resolved: Any = get_table_module._resolve_external_view(request)
    assert not isinstance(resolved, SemanticLayerError)
    assert resolved.time_col is None
    assert resolved.warnings == []


@pytest.mark.parametrize("time_grain", [None, "P1M"])
def test_time_range_without_time_column_follows_the_selected_dimension(
    temporal_view: MagicMock, time_grain: str | None
) -> None:
    """A single selected temporal dimension takes the range over the default,
    with or without time_grain, so adding a grain never moves the filter."""
    _add_temporal_dimension(temporal_view, "first_order_date")
    temporal_view.main_dttm_col = "metric_time"
    resolved: Any = get_table_module._resolve_external_view(
        GetTableRequest(
            view_id=5,
            metrics=["bookings"],
            dimensions=["first_order_date"],
            time_grain=time_grain,
            time_range="Last year",
        )
    )
    assert not isinstance(resolved, SemanticLayerError)
    assert resolved.time_col == "first_order_date"
    assert resolved.warnings == [
        "time_range was applied to 'first_order_date'. Set time_column to "
        "filter on a different temporal dimension."
    ]


def test_time_range_without_time_column_refuses_an_unreachable_selection(
    temporal_view: MagicMock,
) -> None:
    """A selected temporal dimension the metrics can't reach is refused rather
    than swapped for the default."""
    _add_temporal_dimension(temporal_view, "first_order_date")
    temporal_view.main_dttm_col = "metric_time"
    temporal_view.get_compatible_dimension_metadata.side_effect = None
    temporal_view.get_compatible_dimension_metadata.return_value = {
        Dimension("metric_time", "metric_time", pa.timestamp("us")),
    }
    resolved: Any = get_table_module._resolve_external_view(
        GetTableRequest(
            view_id=5,
            metrics=["bookings"],
            dimensions=["first_order_date"],
            time_range="Last year",
        )
    )
    assert isinstance(resolved, SemanticLayerError)
    assert resolved.error_code == "UNRELATED_FIELDS"
    assert "'first_order_date'" in resolved.error


def test_inferred_time_column_is_reported(temporal_view: MagicMock) -> None:
    """The response says which dimension an inferred range was applied to."""
    resolved: Any = get_table_module._resolve_external_view(
        GetTableRequest(view_id=5, metrics=["bookings"], time_range="Last year")
    )
    assert not isinstance(resolved, SemanticLayerError)
    assert resolved.warnings == [
        "time_range was applied to 'metric_time'. Set time_column to filter "
        "on a different temporal dimension."
    ]


def test_time_range_without_time_column_refuses_an_unreachable_default(
    temporal_view: MagicMock,
) -> None:
    """A declared default the metrics cannot reach is refused, not applied."""
    temporal_view.main_dttm_col = "metric_time"
    temporal_view.get_compatible_dimension_metadata.side_effect = None
    temporal_view.get_compatible_dimension_metadata.return_value = {
        Dimension("country_name", "country_name", pa.string()),
    }
    resolved: Any = get_table_module._resolve_external_view(
        GetTableRequest(view_id=5, metrics=["bookings"], time_range="Last year")
    )
    assert isinstance(resolved, SemanticLayerError)
    assert resolved.error_type == "ValidationError"
    assert resolved.error_code == "UNRELATED_FIELDS"
    assert "time range" in resolved.error
    assert "get_compatible_dimensions" in resolved.error


def test_time_range_without_time_column_skips_an_unreachable_default(
    temporal_view: MagicMock,
) -> None:
    """When the declared default can't be reached but exactly one other
    temporal dimension can, the range goes on that one."""
    _add_temporal_dimension(temporal_view, "first_order_date")
    temporal_view.main_dttm_col = "metric_time"
    temporal_view.get_compatible_dimension_metadata.side_effect = None
    temporal_view.get_compatible_dimension_metadata.return_value = {
        Dimension("first_order_date", "first_order_date", pa.timestamp("us")),
    }
    resolved: Any = get_table_module._resolve_external_view(
        GetTableRequest(view_id=5, metrics=["bookings"], time_range="Last year")
    )
    assert not isinstance(resolved, SemanticLayerError)
    assert resolved.time_col == "first_order_date"


def test_explicit_time_column_still_wins_over_the_default(
    temporal_view: MagicMock,
) -> None:
    """An explicit time_column is used as given."""
    _add_temporal_dimension(temporal_view, "first_order_date")
    temporal_view.main_dttm_col = "metric_time"
    resolved: Any = get_table_module._resolve_external_view(
        GetTableRequest(
            view_id=5,
            metrics=["bookings"],
            time_range="Last year",
            time_column="first_order_date",
        )
    )
    assert not isinstance(resolved, SemanticLayerError)
    assert resolved.time_col == "first_order_date"
    assert resolved.warnings == []


@pytest.mark.usefixtures("semantic_layers_enabled")
@pytest.mark.asyncio
async def test_get_table_ambiguous_time_range_is_refused_before_execution(
    temporal_view: MagicMock,
    mcp_server: FastMCP,
) -> None:
    """A time range that can't be placed on one dimension is never run, so it
    can't come back as an empty or null success."""
    _add_temporal_dimension(temporal_view, "first_order_date")
    execute: MagicMock
    with patch.object(get_table_module, "execute_tabular_query") as execute:
        async with Client(mcp_server) as client:
            response: Any = await client.call_tool(
                "get_table",
                {
                    "request": {
                        "view_id": 5,
                        "metrics": ["bookings"],
                        "time_range": "2025-04-01 : 2025-07-01",
                    }
                },
            )
        result: dict[str, Any] = json.loads(response.content[0].text)
    assert result["success"] is False
    assert result["error_type"] == "ValidationError"
    execute.assert_not_called()


@pytest.mark.usefixtures("semantic_layers_enabled")
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "field,name,kind,suggestion",
    [
        ("metrics", "bokkings", "metric", "bookings"),
        ("dimensions", "country_nam", "dimension", "country_name"),
        ("filters", "country_nam", "filter column", "country_name"),
        ("order_by", "bokings", "order_by", "bookings"),
    ],
)
async def test_get_table_unknown_name_precedes_time_column_inference(
    temporal_view: MagicMock,
    mcp_server: FastMCP,
    field: str,
    name: str,
    kind: str,
    suggestion: str,
) -> None:
    """Unknown names retain their correction hint despite ambiguous dates."""
    _add_temporal_dimension(temporal_view, "first_order_date")
    request: dict[str, Any] = {
        "view_id": 5,
        "metrics": ["bookings"],
        "time_range": "2025-04-01 : 2025-07-01",
        field: [
            {"col": name, "op": "==", "val": "Canada"} if field == "filters" else name
        ],
    }
    execute: MagicMock
    with patch.object(get_table_module, "execute_tabular_query") as execute:
        async with Client(mcp_server) as client:
            response: CallToolResult = await client.call_tool(
                "get_table", {"request": request}
            )
        result: dict[str, Any] = json.loads(response.content[0].text)
    assert result["success"] is False
    assert result["error_type"] == "ValidationError"
    assert f"Unknown {kind}" in result["error"]
    assert name in result["error"]
    assert "Did you mean" in result["error"]
    assert suggestion in result["error"]
    assert "time_column" not in result["error"]
    execute.assert_not_called()


def test_dataset_time_range_without_time_column_still_uses_main_dttm_col() -> None:
    """The built-in dataset path keeps using the dataset's main_dttm_col."""
    dataset: MagicMock = _make_dataset()
    dataset.columns.insert(0, _make_column("updated_at", is_dttm=True))
    with patch("superset.daos.dataset.DatasetDAO.find_by_id", return_value=dataset):
        resolved: Any = get_table_module._resolve_builtin_dataset(
            GetTableRequest(dataset_id=42, metrics=["revenue"], time_range="Last year")
        )
    assert not isinstance(resolved, SemanticLayerError)
    assert resolved.time_col == "created_at"


def _narrowed_by_country(view: MagicMock) -> None:
    """Make ``first_order_date`` unreachable once ``country_name`` is grouped.

    With the metrics alone both dates are reachable; adding the grouped
    dimension leaves only ``metric_time``, as the query mapper sees it.
    """
    _add_temporal_dimension(view, "first_order_date")
    catalog: list[Dimension] = view.implementation.get_dimensions.return_value

    def compatible_dimension_metadata(
        metrics: list[str],
        dimensions: list[str],
        grains: dict[str, str | None] | None = None,
    ) -> set[Dimension]:
        if "country_name" in dimensions:
            return {d for d in catalog if d.name != "first_order_date"}
        return set(catalog)

    view.get_compatible_dimension_metadata.side_effect = compatible_dimension_metadata
    view.get_compatible_dimensions.return_value = ["country_name", "metric_time"]


def test_time_range_without_time_column_narrows_by_the_grouped_dimensions(
    temporal_view: MagicMock,
) -> None:
    """A date the grouped dimensions rule out is not a candidate, so the one
    date left takes the range instead of the request being refused."""
    _narrowed_by_country(temporal_view)
    resolved: Any = get_table_module._resolve_external_view(
        GetTableRequest(
            view_id=5,
            metrics=["bookings"],
            dimensions=["country_name"],
            time_range="Last year",
        )
    )
    assert not isinstance(resolved, SemanticLayerError), resolved
    assert resolved.time_col == "metric_time"
    temporal_view.get_compatible_dimension_metadata.assert_any_call(
        ["bookings"], ["country_name"], {}
    )


@pytest.mark.usefixtures("semantic_layers_enabled")
@pytest.mark.asyncio
async def test_get_table_time_range_narrows_by_the_grouped_dimensions(
    temporal_view: MagicMock,
    mcp_server: FastMCP,
) -> None:
    """Through the tool: the grouped dimension narrows the candidate dates, and
    the query filters on the date that is left."""
    _narrowed_by_country(temporal_view)
    query_result: dict[str, Any] = chart_data_command_result(
        [{"country_name": "GB", "bookings": 3}],
        coltypes=[GenericDataType.STRING, GenericDataType.NUMERIC],
    )
    execute: MagicMock
    with patch.object(
        get_table_module, "execute_tabular_query", return_value=query_result
    ) as execute:
        async with Client(mcp_server) as client:
            response: Any = await client.call_tool(
                "get_table",
                {
                    "request": {
                        "view_id": 5,
                        "metrics": ["bookings"],
                        "dimensions": ["country_name"],
                        "time_range": "Last year",
                    }
                },
            )
        result: dict[str, Any] = json.loads(response.content[0].text)
    assert result.get("success", True) is not False, result
    execute.assert_called_once()
    query: dict[str, Any] = execute.call_args.args[2]
    assert query["granularity"] == "metric_time"


def test_time_range_refusal_names_the_grouped_dimensions(
    temporal_view: MagicMock,
) -> None:
    """When the grouped dimensions are what rule every date out, the refusal
    names them alongside the metrics."""
    temporal_view.get_compatible_dimension_metadata.side_effect = (
        lambda metrics, dimensions, grains=None: (
            {Dimension("country_name", "country_name", pa.string())}
            if dimensions
            else set(temporal_view.implementation.get_dimensions())
        )
    )
    resolved: Any = get_table_module._resolve_external_view(
        GetTableRequest(
            view_id=5,
            metrics=["bookings"],
            dimensions=["country_name"],
            time_range="Last year",
        )
    )
    assert isinstance(resolved, SemanticLayerError)
    assert resolved.error_code == "UNRELATED_FIELDS"
    assert "metric(s) ['bookings'] and dimension(s) ['country_name']" in (
        resolved.error
    )
