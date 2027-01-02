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
"""One result status for every MCP tool call (opt-in).

A reporting client cannot tell from a tool result alone whether it may use the
numbers. Tools report expected failures by *returning* an error schema
(``DatasetError``, ``ChartError``...), so the MCP result says ``isError: false``
even when the query failed. Row truncation and filter enforcement are reported,
if at all, in tool-specific fields.

With ``MCP_RESULT_CONTRACT_ENABLED = True``, ``ResultContractMiddleware`` adds
one envelope, ``result_status``, to classified JSON tool results and to the result
``_meta`` (key ``org.apache.superset/result_status``)::

    {
      "contract_version": "1",
      "status": "success" | "empty" | "partial" | "failure",
      "error_code": null | "query_failed" | "invalid_request" | ...,
      "completeness": {"status": "complete" | "truncated" | "unknown",
                       "row_count": int | null, "row_limit": int | null,
                       "reasons": [...]},
      "filters": {"status": "verified" | "unverified" | "none_requested",
                  "applied": [...], "rejected": [...], "unresolved": [...]}
    }

``status`` is ``failure`` for a raised or returned error, ``partial`` when rows
are known to be cut or the engine reported a filter rejected or unresolved,
``empty`` for a successful query with no rows, and ``success`` otherwise.
Data tools include ``completeness`` with row counts and limits, and ``filters``.
Truncated non-data results include only ``status`` and ``reasons`` in
``completeness``, without ``filters``. ``unknown`` completeness and ``unverified``
filters do not change ``status``; they are reported as such, never as complete
or verified, and a reporting client should
warn on them. ``error_code`` is a stable code; ``error_type`` values differ per
tool and can change. Version 1 has no transient/unavailable code and does not
indicate retryability.

The envelope is added to ``structuredContent`` only when the tool's output
schema accepts extra properties; a closed schema would fail client validation,
so for those it stays in the text content and ``_meta``. It is added once per
call, on the outermost pass: a ``call_tool`` search-proxy call runs the
middleware chain again for its target. Failures are also flagged
``isError: true``. The envelope is derived only from the result, the request
and the type of a raised exception; it never re-runs a query.

Clients can detect the contract at initialize, before any tool call:
``advertise_result_contract`` adds the experimental capability
``org.apache.superset/result_status`` (version, keys, statuses, error codes and
the client rules as data) and states the rules in the server instructions.
``client_action`` applies the rules deterministically.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from typing import Any

import mcp.types as mt
from fastmcp.exceptions import NotFoundError, ToolError, ValidationError
from fastmcp.server.middleware import Middleware, MiddlewareContext
from fastmcp.server.transforms.search.base import BaseSearchTransform
from fastmcp.tools import ToolResult

from superset.mcp_service.result_status import (
    all_results_failed,
    is_failed_payload,
    is_no_rows_error,
)
from superset.mcp_service.utils.response_size_utils import (
    response_size_payload_transform,
)
from superset.utils import json

logger = logging.getLogger(__name__)

RESULT_CONTRACT_VERSION = "1"
RESULT_STATUS_KEY = "result_status"
RESULT_STATUS_META_KEY = "org.apache.superset/result_status"
RESULT_METRIC = "mcp.result_contract.result"

STATUS_SUCCESS = "success"
STATUS_EMPTY = "empty"
STATUS_PARTIAL = "partial"
STATUS_FAILURE = "failure"

# Tools that return query rows. Completeness and filter status apply to these.
DATA_TOOLS = frozenset(
    {
        "query_dataset",
        "get_chart_data",
        "get_dashboard_data",
        "get_canvas_data",
        "execute_sql",
        "get_table",
    }
)

# Request fields that carry filters, per data tool. A request that sets any of
# them asked for filtering, so the response must show the filters were applied.
_FILTER_ARGUMENTS = (
    "filters",
    "time_range",
    "start_date",
    "end_date",
    "extra_form_data",
    "applied_filters",
)

# Stable, documented error codes. ``error_type`` values differ per tool and
# can change; clients should branch on these codes instead.
_SECURITY_ERROR_TOKENS = (
    "permission",
    "forbidden",
    "denied",
    "restricted",
    "access",
    "scope",
)

_ERROR_CODES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("filter_not_applied", ("filternotapplied",)),
    ("auth_required", ("oauth2",)),
    ("rate_limited", ("ratelimit", "toomany", "serverbusy")),
    ("permission_denied", _SECURITY_ERROR_TOKENS),
    ("not_found", ("notfound", "doesnotexist")),
    ("timeout", ("timeout", "timedout", "timebudget")),
    (
        "query_failed",
        ("queryerror", "databaseerror", "sqlerror", "executionerror"),
    ),
    (
        "invalid_request",
        ("validation", "invalid", "badrequest", "emptyquery", "valueerror"),
    ),
    ("internal_error", ("internal",)),
)

TOOL_ERROR = "tool_error"

# Set while a call is being classified, so the nested pass of a search-proxy
# call leaves the result for the outer pass.
_IN_CALL: ContextVar[bool] = ContextVar("result_contract_in_call", default=False)
# The compatibility boundary converts exceptions into safe text. A shared
# call-local holder carries the original exception (never its text) across it.
_CALL_EXCEPTIONS: ContextVar[list[Exception] | None] = ContextVar(
    "result_contract_exceptions", default=None
)


def _datasource_reasons() -> frozenset[str]:
    from superset.mcp_service.middleware import _DATASOURCE_ERROR_TYPES

    return frozenset(reason.value for reason in _DATASOURCE_ERROR_TYPES)


def error_code_for(error_type: Any) -> str:  # noqa: C901
    """Map a tool's ``error_type`` to a stable error code."""
    if not isinstance(error_type, str) or not error_type:
        return TOOL_ERROR
    if error_type in {code for code, _ in _ERROR_CODES} | {
        TOOL_ERROR,
        "invalid_result",
        "response_size_limit",
    }:
        return error_type
    key = "".join(char for char in error_type.casefold() if char.isalnum())
    if key == "mcpdashboardscopeerror":
        return "filter_not_applied"
    if key == "validationsystemerror":
        return "internal_error"
    if key in {"featuredisabled", "semanticlayersdisablederror"}:
        return "permission_denied"
    # Access decisions take precedence over generic missing/unsupported input.
    if key in {"dmlnotallowederror", "missingownershiperror"} or any(
        token in key for token in _SECURITY_ERROR_TOKENS
    ):
        return "permission_denied"
    if key in {
        "invalidsqlerror",
        "syntaxerror",
        "chartnotondashboard",
        "permalinkchartmismatch",
        "datasetexistserror",
        "notdeleted",
        "logicalduplicate",
        "reportsexist",
        "contradictoryfilters",
        "timerangelimiterror",
        "disabledcharttype",
        "savedmetricnotmarked",
        "emptyresultwarning",
    }:
        return "invalid_request"
    # Plugin input validation uses snake_case. In particular,
    # non_numeric_gauge_metric is not the NonNumericGaugeMetric result defect.
    if error_type.casefold() in {
        "non_numeric_histogram_column",
        "non_numeric_gauge_metric",
        "non_numeric_bullet_metric",
        "non_temporal_waterfall_grain",
        "non_temporal_trendline_column",
        "non_temporal_gantt_time_column",
    }:
        return "invalid_request"
    # Exact chart/SQL outcomes, not e.g. MetadataError or InvalidDataError.
    if key in {"dataerror", "failed", "databaseconnectionerror", "compileerror"}:
        return "query_failed"
    # InvalidQueryResult, InvalidGaugeResult...: the result, not the request.
    # A stored chart without query fields/context also needs repair, not a
    # different request to the data/preview tool.
    if key in {
        "invalidresultdata",
        "malformedqueryresult",
        "nonnumericgaugemetric",
        "nonfinitegaugemetric",
        "missingquerycontext",
        "noqueryfields",
        "invalidchart",
        "parseerror",
    } or (key.startswith("invalid") and key.endswith("result")):
        return "invalid_result"
    if key.startswith(("missing", "ambiguous", "unsupported")):
        return "invalid_request"
    for code, needles in _ERROR_CODES:
        if any(needle in key for needle in needles):
            return code
    # A SupersetErrorType reason the raised path already treats as a datasource
    # failure (connection host down/port closed, generic engine error, results
    # backend...) is the same warehouse fault when returned.
    if error_type in _datasource_reasons():
        return "query_failed"
    return TOOL_ERROR


def _exception_error_code(error: Exception) -> str:  # noqa: C901
    """Classify FastMCP's cause without unwrapping deliberate tool errors."""
    from superset.mcp_service.middleware import _unwrap_fastmcp_wrapped_error

    error = _unwrap_fastmcp_wrapped_error(error)
    if type(error) is ToolError and str(error).startswith(
        ("Response too large:", "PNG preview is ")
    ):
        return "response_size_limit"
    if type(error) is ToolError:
        from superset.mcp_service.worker import BUSY_MESSAGE

        # The worker uses a bare ToolError for both admission and
        # metadata-to-warehouse escalation. Match only its known refusal,
        # not arbitrary tool/warehouse messages containing "busy".
        if str(error) == BUSY_MESSAGE:
            return "rate_limited"
        # Worker deadline (superset/mcp_service/worker.py): a bare
        # ToolError, like the busy refusal, so match its fixed prefix.
        if str(error).startswith("MCP tool timed out after "):
            return "timeout"
    if isinstance(error, (ToolError, NotFoundError)):
        return error_code_for(type(error).__name__)

    from httpx import NetworkError, TimeoutException
    from marshmallow import ValidationError as MarshmallowValidationError
    from pydantic import ValidationError as PydanticValidationError
    from requests.exceptions import (
        ConnectionError as RequestsConnectionError,
        Timeout as RequestsTimeout,
    )
    from sqlalchemy.exc import OperationalError, TimeoutError as SQLTimeoutError
    from starlette.exceptions import HTTPException
    from werkzeug.exceptions import HTTPException as WerkzeugHTTPException

    from superset.commands.annotation_layer.annotation.exceptions import (
        AnnotationNotFoundError,
    )
    from superset.commands.annotation_layer.exceptions import (
        AnnotationLayerNotFoundError,
    )
    from superset.commands.chart.exceptions import (
        ChartDataCacheLoadError,
        ChartDataQueryFailedError,
        ChartDataQueryValidationError,
        ChartNotFoundError,
    )
    from superset.commands.css.exceptions import CssTemplateNotFoundError
    from superset.commands.dataset.columns.exceptions import DatasetColumnNotFoundError
    from superset.commands.dataset.exceptions import DatasetNotFoundError
    from superset.commands.dataset.metrics.exceptions import DatasetMetricNotFoundError
    from superset.commands.exceptions import (
        CommandInvalidError,
        ForbiddenError,
        ObjectNotFoundError,
    )
    from superset.commands.query.exceptions import SavedQueryNotFoundError
    from superset.commands.tag.exceptions import TaggedObjectNotFoundError
    from superset.commands.theme.exceptions import ThemeNotFoundError
    from superset.exceptions import (
        SupersetException,
        SupersetSecurityException,
        SupersetTimeoutException,
    )
    from superset.mcp_service.middleware import (
        _datasource_error_reason,
        _is_datasource_error,
    )
    from superset.tags.exceptions import TagNotFoundError

    # Follow the handler's typed classifications, but retain the contract's
    # more specific not-found and timeout codes where its safe text is generic.
    # Returned error_type strings still use error_code_for.
    if isinstance(
        error, (PydanticValidationError, MarshmallowValidationError, ValidationError)
    ):
        return "invalid_request"
    if isinstance(error, ChartDataQueryValidationError):
        return "invalid_request"
    if isinstance(
        error,
        (
            ChartDataQueryFailedError,
            ChartDataCacheLoadError,
            OperationalError,
            SQLTimeoutError,
        ),
    ):
        return "query_failed"
    if isinstance(error, (HTTPException, WerkzeugHTTPException)):
        status = (
            error.status_code if isinstance(error, HTTPException) else error.code or 500
        )
        if status in (401, 403):
            return "permission_denied"
        if status == 404:
            return "not_found"
        if status == 429:
            return "rate_limited"
        if status == 408:
            return "timeout"
        return "invalid_request" if status < 500 else "internal_error"
    if isinstance(error, PermissionError):
        return "permission_denied"
    if isinstance(error, (ForbiddenError, SupersetSecurityException)):
        return "permission_denied"
    # Enumerate semantic resource errors, including CommandException subclasses
    # that retain its default 500 status, rather than arbitrary name suffixes:
    # OS/import failures and missing task/report executors are internal faults.
    # Other resource errors (database/schema, dashboard, report schedule, folder)
    # already inherit ObjectNotFoundError or declare status 404.
    if (
        isinstance(
            error,
            (
                ObjectNotFoundError,
                AnnotationNotFoundError,
                AnnotationLayerNotFoundError,
                ChartNotFoundError,
                CssTemplateNotFoundError,
                ThemeNotFoundError,
                DatasetNotFoundError,
                DatasetColumnNotFoundError,
                DatasetMetricNotFoundError,
                SavedQueryNotFoundError,
                TaggedObjectNotFoundError,
                TagNotFoundError,
            ),
        )
        or (isinstance(error, SupersetException) and error.status == 404)
        or (
            isinstance(error, (ValueError, LookupError))
            and not isinstance(error, (OSError, ImportError))
            and type(error).__name__.endswith("NotFoundError")
        )
    ):
        return "not_found"
    if isinstance(error, (ValueError, CommandInvalidError)):
        return "invalid_request"
    if isinstance(
        error,
        (SupersetTimeoutException, TimeoutError, TimeoutException, RequestsTimeout),
    ):
        return "timeout"
    # Share the handler's datasource predicate, including its enumerated
    # SupersetErrorType reasons. Security exceptions must be checked first.
    reason = _datasource_error_reason(error)
    if reason in {"INVALID_SQL_ERROR", "SYNTAX_ERROR", "SQLLAB_TIMEOUT_ERROR"}:
        return error_code_for(reason)
    if _is_datasource_error(error):
        return "query_failed"
    if isinstance(error, SupersetException):
        return "invalid_request" if error.status < 500 else "internal_error"
    if isinstance(error, (ConnectionError, NetworkError, RequestsConnectionError)):
        # Transient dependency failure, like an OperationalError, not an
        # unexpected internal bug. Reuse the existing execution-failure code.
        return "query_failed"
    return "internal_error"


def _safe_exception_error_code(error: Exception) -> str:
    """Classify ``error``; a classifier fault must never mask the safe message."""
    try:
        return _exception_error_code(error)
    except Exception:  # noqa: BLE001 - never replace the client-safe text
        logger.exception("MCP result classification failed")
        return TOOL_ERROR


def _as_dict(value: Any) -> dict[str, Any]:
    """Decode an argument container that may arrive as a JSON string."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (TypeError, ValueError):
            return {}
    return value if isinstance(value, dict) else {}


def _authorization_tool_name(message: mt.CallToolRequestParams, server: Any) -> str:
    """Unwrap only a registered search proxy, never arbitrary tool arguments."""
    if server is not None and any(
        isinstance(transform, BaseSearchTransform)
        and message.name == transform._call_tool_name
        for transform in getattr(server, "transforms", ())
    ):
        target = (message.arguments or {}).get("name")
        if isinstance(target, str):
            return target
    return message.name


def _target_tool(context: MiddlewareContext[Any]) -> tuple[str, dict[str, Any]]:
    """Resolve the tool name and arguments, unwrapping a search proxy call."""
    message = context.message
    fastmcp_context = getattr(context, "fastmcp_context", None)
    server = getattr(fastmcp_context, "fastmcp", None)
    name = _authorization_tool_name(message, server)
    arguments = _as_dict(message.arguments)
    if name != message.name:
        arguments = _as_dict(arguments.get("arguments"))
    return name, arguments


def _json_payload(result: ToolResult) -> dict[str, Any] | None:
    content = result.content or []
    if len(content) != 1 or not isinstance(content[0], mt.TextContent):
        return None
    try:
        payload = json.loads(content[0].text)
    except (TypeError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def _request(arguments: dict[str, Any]) -> dict[str, Any]:
    return _as_dict(arguments.get("request", arguments))


def _requested_filters(arguments: dict[str, Any]) -> bool:
    request = _request(arguments)
    return any(request.get(key) for key in _FILTER_ARGUMENTS)


def _row_limit(arguments: dict[str, Any], payload: dict[str, Any]) -> int | None:
    if isinstance(payload.get("row_limit"), int):
        return payload["row_limit"]
    request = _request(arguments)
    for key in ("row_limit", "limit", "max_rows"):
        if isinstance(request.get(key), int):
            return request[key]
    return None


def _completeness(  # noqa: C901
    arguments: dict[str, Any], payload: dict[str, Any]
) -> dict[str, Any]:
    row_count = payload.get("row_count")
    row_count = row_count if isinstance(row_count, int) else None
    reasons: list[str] = []
    if payload.get("_response_truncated"):
        reasons.append("response_size_limit")
    if payload.get("truncated") is True:
        reasons.append("row_limit")
    if any(
        isinstance(statement, dict) and statement.get("truncated") is True
        for statement in payload.get("statements") or []
    ):
        reasons.append("row_limit")
    # Canvas marks both per-widget row caps and response-size cuts here.
    for widget in payload.get("widgets") or []:
        if not isinstance(widget, dict):
            continue
        if widget.get("truncated") is True:
            reasons.append("rows_not_returned")
        if is_failed_payload(widget):
            reasons.append("widget_failed")
    for key in ("skipped", "unread"):
        count = payload.get(f"{key}_count")
        if isinstance(count, int) and count > 0:
            reasons.append(f"widgets_{key}")
    if payload.get("charts_truncated") is True:
        reasons.append("chart_limit")
    # Chart data keeps non-primary query results outside the top-level alias.
    for query in payload.get("query_results") or []:
        if not isinstance(query, dict):
            continue
        count, total = query.get("row_count"), query.get("total_rows")
        if isinstance(count, int) and isinstance(total, int) and total > count:
            reasons.append("row_limit")
    # Dashboard truncated=true means capped OR coverage unverified (e.g.
    # post-processing collapsed rows). Only authoritative count evidence proves
    # a cut, including non-primary query layers. sample_data is just a sample.
    chart_coverage_unknown = False
    for chart in payload.get("charts") or []:
        if not isinstance(chart, dict):
            chart_coverage_unknown = True
            continue
        for coverage in [chart, *(chart.get("queries") or [])]:
            if not isinstance(coverage, dict):
                chart_coverage_unknown = True
                continue
            count, total = coverage.get("row_count"), coverage.get("total_rows")
            if isinstance(count, int) and isinstance(total, int) and total > count:
                reasons.append("row_limit")
            elif coverage.get("truncated") is not False:
                chart_coverage_unknown = True
    total_rows = payload.get("total_rows")
    if (
        isinstance(total_rows, int)
        and row_count is not None
        and total_rows > row_count
        and "row_limit" not in reasons
    ):
        reasons.append("rows_not_returned")
    if reasons:
        status = "truncated"
    # Canvas row-cap flags do not establish source-query coverage.
    elif (
        "widgets" not in payload
        and not chart_coverage_unknown
        and (
            payload.get("truncated") is False
            or (payload.get("charts") and payload.get("charts_truncated") is False)
        )
    ):
        status = "complete"
    else:
        # Superset's row counts are counts of returned rows, so a result at
        # exactly the limit is indistinguishable from a cut one.
        status = "unknown"
    return {
        "status": status,
        "row_count": row_count,
        "row_limit": _row_limit(arguments, payload),
        "reasons": sorted(set(reasons)),
    }


def _filters(arguments: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    grouped: dict[str, list[str]] = {
        "applied": [],
        "rejected": [],
        "unresolved": [],
    }
    ignored = {
        key
        for source in [payload, *(payload.get("charts") or [])]
        if isinstance(source, dict)
        for key in source.get("ignored_extra_form_data_keys") or []
        if isinstance(key, str)
    }
    malformed = False
    statuses = payload.get("filter_status")
    if isinstance(statuses, list):
        for entry in statuses:
            if not isinstance(entry, dict):
                malformed = True
                continue
            state = entry.get("status")
            column = entry.get("col")
            if isinstance(state, str) and state in grouped and isinstance(column, str):
                grouped[state].append(column)
            else:
                malformed = True
    if ignored or (isinstance(statuses, list) and statuses):
        grouped["rejected"] = sorted(set(grouped["rejected"]) | ignored)
        verified = (
            not malformed and not grouped["rejected"] and not grouped["unresolved"]
        )
        return {"status": "verified" if verified else "unverified", **grouped}
    # Dashboard scope can supply filters absent from the caller's arguments.
    if not _requested_filters(arguments) and not any(
        isinstance(chart, dict) and chart.get("filtered")
        for chart in payload.get("charts") or []
    ):
        return {"status": "none_requested"}
    # The response lists requested filters at most; that is not proof the
    # engine applied them.
    return {
        "status": "unverified",
        "reason": "the tool did not report which filters the engine applied",
    }


def schema_forbids_extra_properties(schema: Any) -> bool:
    """True when an output schema rejects properties it does not declare.

    Follows local ``$ref`` and ``anyOf``/``oneOf``/``allOf`` branches: a result
    may match any closed branch, so one closed branch is enough to skip.
    """
    if not isinstance(schema, dict):
        return False
    definitions = schema.get("$defs") or {}

    def closed(node: Any, seen: frozenset[str]) -> bool:
        if not isinstance(node, dict):
            return False
        if node.get("additionalProperties") is False:
            return True
        ref = node.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/$defs/") and ref not in seen:
            return closed(definitions.get(ref[len("#/$defs/") :]), seen | {ref})
        return any(
            closed(branch, seen)
            for key in ("anyOf", "oneOf", "allOf")
            for branch in node.get(key) or []
        )

    return closed(schema, frozenset())


async def _forbids_extra_structured_properties(
    context: MiddlewareContext[Any], *tool_names: str
) -> bool:
    """True when any named tool's output schema is closed.

    The client validates ``structuredContent`` against the schema of the tool
    it called, which for a search-proxy call is the proxy, not the target.
    """
    server = getattr(getattr(context, "fastmcp_context", None), "fastmcp", None)
    if server is None:
        return False
    for name in dict.fromkeys(tool_names):
        try:
            tool = await server.get_tool(name)
        except Exception:  # noqa: BLE001 - unknown tool: nothing to protect
            logger.debug("Output schema lookup failed for %s", name, exc_info=True)
            continue
        if schema_forbids_extra_properties(getattr(tool, "output_schema", None)):
            return True
    return False


def _is_empty(tool_name: str, payload: dict[str, Any]) -> bool:
    if tool_name == "execute_sql":
        # The last row-returning result is promoted to the top level; earlier
        # ones retain statements[].data. SET/DDL/DML without RETURNING have no
        # data, and their affected-row counts (including -1 or 0) do not decide
        # emptiness. A DML-only call succeeds without returning a row result.
        return (
            payload.get("rows") == []
            and payload.get("row_count") == 0
            and all(
                isinstance(statement, dict)
                and (
                    statement.get("data") is None or statement["data"].get("rows") == []
                )
                for statement in payload.get("statements") or []
            )
        )
    if tool_name == "get_chart_data" and any(
        isinstance(query, dict) and query.get("data")
        for query in payload.get("query_results") or []
    ):
        return False
    data = payload.get("data")
    row_count = payload.get("row_count")
    return row_count == 0 and (data is None or data == [])


def build_result_status(  # noqa: C901
    tool_name: str,
    arguments: dict[str, Any],
    result: ToolResult,
    payload: dict[str, Any] | None,
) -> dict[str, Any]:
    """Classify one tool result. Pure: reads the result, changes nothing."""
    envelope: dict[str, Any] = {"contract_version": RESULT_CONTRACT_VERSION}
    if (
        result.is_error
        or is_failed_payload(payload)
        or (tool_name == "health_check" and (payload or {}).get("status") == "error")
    ):
        envelope["status"] = STATUS_FAILURE
        error_type = (payload or {}).get("error_type")
        error = (payload or {}).get("error")
        if not error_type and isinstance(error, dict):
            error_type = error.get("error_type")
        if not error_type and (payload or {}).get("permission_denied") is True:
            error_type = "permission_denied"
        envelope["error_code"] = error_code_for(error_type)
        return envelope

    envelope["error_code"] = None
    if payload is None:
        envelope["status"] = STATUS_SUCCESS
        return envelope
    if is_no_rows_error(payload.get("error_type")):
        envelope["status"] = STATUS_EMPTY
        if tool_name in DATA_TOOLS:
            envelope["completeness"] = _completeness(arguments, payload)
            envelope["filters"] = _filters(arguments, payload)
        return envelope

    # A dashboard chart reports its tool's error schema as ``error`` and
    # ``error_type``. NoData means the chart's query ran and matched no rows:
    # empty, as ``get_chart_data`` reports the same chart, not failed.
    chart_failures: list[bool] = []
    all_charts_empty = False
    if tool_name == "get_dashboard_data" and isinstance(payload.get("charts"), list):
        charts = [
            chart if isinstance(chart, dict) else {} for chart in payload["charts"]
        ]
        errored = [bool(chart.get("error")) for chart in charts]
        no_rows = [
            error and is_no_rows_error(chart.get("error_type"))
            for chart, error in zip(charts, errored, strict=False)
        ]
        chart_failures = [is_failed_payload(chart) for chart in charts]
        all_charts_empty = bool(charts) and all(no_rows)
        # NoData charts are valid outcomes: one empty chart beside a failed one
        # is partial, not a failed call.
        if all_results_failed(charts):
            envelope["status"] = STATUS_FAILURE
            codes = {
                error_code_for(chart.get("error_type"))
                for chart, failed in zip(charts, chart_failures, strict=False)
                if failed
            }
            envelope["error_code"] = codes.pop() if len(codes) == 1 else TOOL_ERROR
            return envelope

    if tool_name == "get_canvas_data" and all_results_failed(payload.get("widgets")):
        envelope["status"] = STATUS_FAILURE
        codes = {
            error_code_for(widget.get("error_type")) for widget in payload["widgets"]
        }
        envelope["error_code"] = codes.pop() if len(codes) == 1 else TOOL_ERROR
        return envelope

    partial = bool(payload.get("_response_truncated")) or any(chart_failures)
    if tool_name in DATA_TOOLS:
        completeness = _completeness(arguments, payload)
        filters = _filters(arguments, payload)
        if any(chart_failures):
            # Bounded overhead after the size guard: names can be long, and
            # large dashboards must not duplicate every failure in the envelope.
            failed_charts = [
                chart
                for chart, failed in zip(charts, chart_failures, strict=False)
                if failed
            ]
            completeness["reasons"].extend(
                f"chart_failed:{str(chart.get('chart_id'))[:40]}"
                for chart in failed_charts[:10]
            )
            if len(failed_charts) > 10:
                completeness["reasons"].append("additional_chart_failures")
            # Unavailable charts are missing data: keep the status consistent
            # with the reasons it carries.
            completeness["status"] = "truncated"
        envelope["completeness"] = completeness
        envelope["filters"] = filters
        partial = partial or completeness["status"] == "truncated"
        partial = partial or bool(filters.get("rejected") or filters.get("unresolved"))
        if not partial and (all_charts_empty or _is_empty(tool_name, payload)):
            envelope["status"] = STATUS_EMPTY
            return envelope
    elif partial:
        envelope["completeness"] = {
            "status": "truncated",
            "reasons": ["response_size_limit"],
        }
    envelope["status"] = STATUS_PARTIAL if partial else STATUS_SUCCESS
    return envelope


def apply_result_contract(
    tool_name: str,
    arguments: dict[str, Any],
    result: Any,
    *,
    structured_status: bool = True,
    failure_error_code: str | None = None,
) -> Any:
    """Return ``result`` with the status envelope added and failures flagged.

    ``structured_status=False`` removes any existing envelope from
    ``structuredContent`` for a closed output schema that rejects the key.
    ``failure_error_code`` preserves the classification of a caught exception
    whose client-safe text does not contain a JSON error schema.
    """
    if not isinstance(result, ToolResult):
        return result
    payload = _json_payload(result)
    envelope = build_result_status(tool_name, arguments, result, payload)
    if failure_error_code is not None and envelope["status"] == STATUS_FAILURE:
        envelope["error_code"] = failure_error_code
    content = result.content
    if payload is not None:
        payload[RESULT_STATUS_KEY] = envelope
        text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        try:
            text.encode("utf-8")
        except UnicodeEncodeError:
            # An escaped lone surrogate decodes to text the transport cannot
            # encode. Keep non-ASCII compact otherwise; re-escape only then.
            text = json.dumps(payload, separators=(",", ":"))
        content = [mt.TextContent(type="text", text=text)]
    structured_content = result.structured_content
    if isinstance(structured_content, dict):
        structured_content = {
            key: value
            for key, value in structured_content.items()
            if key != RESULT_STATUS_KEY
        }
        if structured_status:
            structured_content[RESULT_STATUS_KEY] = envelope
    return ToolResult(
        content=content,
        structured_content=structured_content,
        meta={**(result.meta or {}), RESULT_STATUS_META_KEY: envelope},
        is_error=result.is_error or envelope["status"] == STATUS_FAILURE,
    )


def _emit_result_counter(status: str, error_code: str | None) -> None:
    """Best-effort counter of classified outcomes; never raises into a call."""
    try:
        from superset.extensions import stats_logger_manager

        if stats_logger_manager and stats_logger_manager.instance:
            stats_logger_manager.instance.incr(
                f"{RESULT_METRIC}.{status}.{error_code or 'none'}"
            )
    except Exception:  # noqa: BLE001 - telemetry must never break tool calls
        logger.debug("Failed to emit MCP result contract metric")


class ResultContractExceptionMiddleware(Middleware):
    """Carry original exceptions across the text-only compatibility boundary.

    Register it innermost: the compatibility middleware turns exceptions into
    safe text, so the outer ``ResultContractMiddleware`` sees only the text.
    """

    async def on_call_tool(
        self,
        context: MiddlewareContext[mt.CallToolRequestParams],
        call_next: Callable[[MiddlewareContext[Any]], Awaitable[Any]],
    ) -> Any:
        try:
            return await call_next(context)
        except Exception as error:
            errors = _CALL_EXCEPTIONS.get()
            if errors is not None and not errors:
                errors.append(error)
            # Preserve the existing sanitization, error hooks and transport text.
            raise


class ResultContractMiddleware(Middleware):
    """Add ``result_status`` to classified tool results; flag failures as errors.

    Register it outermost so every output transform and error conversion
    reaches the same result boundary (see ``build_middleware_list``).
    """

    async def on_call_tool(
        self,
        context: MiddlewareContext[mt.CallToolRequestParams],
        call_next: Callable[[MiddlewareContext[Any]], Awaitable[Any]],
    ) -> Any:
        if _IN_CALL.get():
            return await call_next(context)
        tool_name, arguments = _target_tool(context)
        token = _IN_CALL.set(True)

        def size_payload(payload: dict[str, Any]) -> dict[str, Any]:
            """Budget the envelope before any inner guard or truncation accepts it."""
            return {
                **payload,
                RESULT_STATUS_KEY: build_result_status(
                    tool_name, arguments, ToolResult(content=[]), payload
                ),
            }

        size_token = response_size_payload_transform.set(size_payload)
        call_exceptions: list[Exception] = []
        exception_token = _CALL_EXCEPTIONS.set(call_exceptions)
        failure_error_code = None
        try:
            try:
                result = await call_next(context)
            except (ToolError, ValidationError, NotFoundError) as exc:
                # Errors raised outside the compatibility boundary carry
                # client-facing text, including argument and unknown-tool
                # diagnostics. Classify wrapped causes without rendering them.
                failure_error_code = _safe_exception_error_code(exc)
                result = ToolResult(
                    content=[mt.TextContent(type="text", text=str(exc))],
                    is_error=True,
                )
            except Exception:  # noqa: BLE001 - include unexpected middleware failures
                # Never expose internal exception details.
                logger.exception("Unexpected error in MCP tool middleware")
                failure_error_code = "internal_error"
                result = ToolResult(
                    content=[
                        mt.TextContent(
                            type="text",
                            text=f"Error calling tool {context.message.name!r}",
                        )
                    ],
                    is_error=True,
                )
        finally:
            response_size_payload_transform.reset(size_token)
            _CALL_EXCEPTIONS.reset(exception_token)
            _IN_CALL.reset(token)
        try:
            if call_exceptions and failure_error_code is None:
                failure_error_code = _safe_exception_error_code(call_exceptions[0])
            structured_status = not await _forbids_extra_structured_properties(
                context, context.message.name, tool_name
            )
            classified = apply_result_contract(
                tool_name,
                arguments,
                result,
                structured_status=structured_status,
                failure_error_code=failure_error_code,
            )
            envelope = (getattr(classified, "meta", None) or {}).get(
                RESULT_STATUS_META_KEY
            )
            if isinstance(envelope, dict):
                _emit_result_counter(envelope["status"], envelope["error_code"])
            return classified
        except Exception:  # noqa: BLE001 - the envelope must never lose a result
            logger.exception("Could not add result_status to an MCP tool result")
            _emit_result_counter("unclassified", "classification_error")
            return result


# --- Client contract -------------------------------------------------------------
# Advertised at initialize, so a client can detect the contract and its rules
# before any tool call. The rules are data here and code in
# ``client_action``; a client should apply them deterministically, not by
# prompting a model with them.

RESULT_CONTRACT_CAPABILITY = RESULT_STATUS_META_KEY
STATUSES = (STATUS_SUCCESS, STATUS_EMPTY, STATUS_PARTIAL, STATUS_FAILURE)
ERROR_CODES: tuple[str, ...] = tuple(
    sorted(
        {code for code, _ in _ERROR_CODES}
        | {TOOL_ERROR, "invalid_result", "response_size_limit"}
    )
)

ACTION_CONTINUE = "continue"
ACTION_WARN = "warn"
ACTION_BLOCK = "block"
_ACTION_RANK = {ACTION_CONTINUE: 0, ACTION_WARN: 1, ACTION_BLOCK: 2}

# ``reporting`` is the default client mode; ``strict`` is strict reporting.
CLIENT_RULES: dict[str, Any] = {
    "status": {
        STATUS_FAILURE: ACTION_BLOCK,
        STATUS_PARTIAL: ACTION_WARN,
        STATUS_EMPTY: ACTION_CONTINUE,
        STATUS_SUCCESS: ACTION_CONTINUE,
    },
    "completeness": {
        "truncated": {"reporting": ACTION_WARN, "strict": ACTION_BLOCK},
        "unknown": {"reporting": ACTION_WARN, "strict": ACTION_BLOCK},
    },
    "filters": {
        "unverified": {"reporting": ACTION_WARN, "strict": ACTION_BLOCK},
    },
    "missing_or_unknown_version": {
        "reporting": ACTION_WARN,
        "strict": ACTION_BLOCK,
    },
    # An empty result is a successful query with no rows: report "no rows",
    # never zero. A partial result names its reasons.
    "empty_reason": "no_rows",
}

RESULT_CONTRACT_INSTRUCTIONS = (
    "Successfully classified JSON tool results carry result_status (contract version "
    f"{RESULT_CONTRACT_VERSION}; also in the result _meta key "
    f"{RESULT_STATUS_META_KEY}, and advertised as the experimental capability "
    f"{RESULT_CONTRACT_CAPABILITY}). Before using numbers from a result: status "
    "failure means do not use the result; partial means warn and name the "
    "reasons; completeness truncated or unknown, or filters unverified, means "
    "warn (do not use "
    "the numbers in strict reporting); empty means the query matched no rows, "
    "so report no rows, never zero. If classification fails, the original result "
    "is preserved without an envelope. For a missing or unknown-version envelope, "
    "warn in reporting mode and block use of the numbers in strict reporting mode."
)


def result_contract_capability() -> dict[str, Any]:
    """The experimental capability advertising the result contract."""
    return {
        "contract_version": RESULT_CONTRACT_VERSION,
        "result_key": RESULT_STATUS_KEY,
        "meta_key": RESULT_STATUS_META_KEY,
        "statuses": list(STATUSES),
        "error_codes": list(ERROR_CODES),
        "client_rules": CLIENT_RULES,
    }


def advertise_result_contract(server: Any) -> None:
    """Advertise the contract on ``server`` at initialize, before any tool call.

    Adds the experimental capability and appends the client rules to the server
    instructions. Idempotent.
    """
    server.experimental_capabilities[RESULT_CONTRACT_CAPABILITY] = (
        result_contract_capability()
    )
    instructions = server._mcp_server.instructions or ""
    if RESULT_CONTRACT_INSTRUCTIONS not in instructions:
        server._mcp_server.instructions = (
            f"{instructions.rstrip()}\n\n{RESULT_CONTRACT_INSTRUCTIONS}\n"
            if instructions
            else f"{RESULT_CONTRACT_INSTRUCTIONS}\n"
        )


def client_action(  # noqa: C901
    envelope: Any, *, strict: bool = False
) -> tuple[str, list[str]]:
    """Apply ``CLIENT_RULES`` to one ``result_status`` envelope.

    Returns ``(action, reasons)``: ``action`` is ``block``, ``warn`` or
    ``continue``; ``reasons`` names why, for the client to show. Deterministic
    and pure, for a reporting client or SDK; ``strict`` is strict reporting.
    """
    mode = "strict" if strict else "reporting"
    if (
        not isinstance(envelope, dict)
        or envelope.get("contract_version") != RESULT_CONTRACT_VERSION
        or envelope.get("status") not in STATUSES
    ):
        return CLIENT_RULES["missing_or_unknown_version"][mode], ["no_result_status"]
    status = envelope["status"]
    if status == STATUS_FAILURE:
        return ACTION_BLOCK, [str(envelope.get("error_code") or TOOL_ERROR)]
    action = CLIENT_RULES["status"][status]
    reasons: list[str] = []

    def raise_to(level: str, reason: str) -> None:
        nonlocal action
        if _ACTION_RANK[level] > _ACTION_RANK[action]:
            action = level
        if level != ACTION_CONTINUE and reason not in reasons:
            reasons.append(reason)

    completeness = envelope.get("completeness")
    if isinstance(completeness, dict):
        if completeness.get("status") == "truncated":
            for reason in completeness.get("reasons") or ["truncated"]:
                raise_to(CLIENT_RULES["completeness"]["truncated"][mode], str(reason))
        elif completeness.get("status") == "unknown":
            raise_to(
                CLIENT_RULES["completeness"]["unknown"][mode], "completeness_unknown"
            )
    filters = envelope.get("filters")
    if isinstance(filters, dict):
        for state in ("rejected", "unresolved"):
            if filters.get(state):
                raise_to(ACTION_WARN, f"filters_{state}")
        if filters.get("status") == "unverified":
            raise_to(CLIENT_RULES["filters"]["unverified"][mode], "filters_unverified")
    if status == STATUS_PARTIAL and not reasons:
        raise_to(ACTION_WARN, "partial")
    if status == STATUS_EMPTY:
        reasons.append(CLIENT_RULES["empty_reason"])
    return action, reasons
