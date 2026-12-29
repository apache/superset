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
from __future__ import annotations

import dataclasses
import io
from collections.abc import Iterator
from typing import Any, TYPE_CHECKING
from unittest.mock import patch

import pytest
from flask import request

from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.utils.error_sanitization import (
    can_view_query_sql,
    GENERIC_ACCESS_MESSAGE,
    GENERIC_ERROR_MESSAGE,
    is_sanitization_required,
    redact_sensitive_query_fields,
    sanitize_error_dicts,
    sanitize_error_message,
    sanitize_superset_error,
    sanitize_superset_errors,
)

if TYPE_CHECKING:
    from superset.app import SupersetApp

DB_ERROR = "syntax error at or near mydb.myschema.mytable"


@pytest.fixture
def guest() -> Iterator[None]:
    with patch(
        "superset.security.SupersetSecurityManager.is_guest_user",
        return_value=True,
    ):
        yield


@pytest.fixture
def not_guest() -> Iterator[None]:
    with patch(
        "superset.security.SupersetSecurityManager.is_guest_user",
        return_value=False,
    ):
        yield


def test_message_is_kept_for_regular_users(app: SupersetApp, not_guest: None) -> None:
    assert sanitize_error_message(DB_ERROR) == DB_ERROR


def test_message_is_replaced_for_guest_users(app: SupersetApp, guest: None) -> None:
    assert sanitize_error_message(DB_ERROR) == str(GENERIC_ERROR_MESSAGE)


def test_db_error_is_replaced_for_guest_users(app: SupersetApp, guest: None) -> None:
    sanitized = sanitize_superset_error(
        SupersetError(
            message=DB_ERROR,
            error_type=SupersetErrorType.GENERIC_DB_ENGINE_ERROR,
            level=ErrorLevel.ERROR,
            extra={"engine_name": "BigQuery"},
        )
    )
    assert sanitized.message == str(GENERIC_ERROR_MESSAGE)
    assert sanitized.error_type == SupersetErrorType.GENERIC_BACKEND_ERROR
    assert sanitized.level == ErrorLevel.ERROR
    assert "engine_name" not in (sanitized.extra or {})


def test_regular_users_need_query_permission_to_view_sql(
    app: SupersetApp, not_guest: None
) -> None:
    with patch(
        "superset.security.SupersetSecurityManager.can_access",
        return_value=False,
    ) as can_access:
        assert can_view_query_sql() is False
    can_access.assert_called_once_with("can_view_query", "Dashboard")


@pytest.mark.parametrize("has_permission", [True, False])
def test_guests_can_view_query_sql_only_with_permission(
    app: SupersetApp, guest: None, has_permission: bool
) -> None:
    with patch(
        "superset.security.SupersetSecurityManager.can_access",
        return_value=has_permission,
    ) as can_access:
        assert can_view_query_sql() is has_permission
    can_access.assert_called_once_with("can_view_query", "Dashboard")


def test_redact_query_fields_strips_sql_for_guest_without_permission(
    app: SupersetApp, guest: None
) -> None:
    results = [{"query": "SELECT 1", "stacktrace": "Traceback", "data": [{"a": 1}]}]
    with patch(
        "superset.security.SupersetSecurityManager.can_access",
        return_value=False,
    ):
        redact_sensitive_query_fields(results)
    assert "query" not in results[0]
    assert "stacktrace" not in results[0]
    # Non-sensitive fields the client needs for rendering are left alone.
    assert results[0]["data"] == [{"a": 1}]


def test_redact_query_fields_keeps_sql_when_guest_may_view_query(
    app: SupersetApp, guest: None
) -> None:
    results = [{"query": "SELECT 1", "stacktrace": "Traceback"}]
    with patch(
        "superset.security.SupersetSecurityManager.can_access",
        return_value=True,
    ) as can_access:
        redact_sensitive_query_fields(results)
    assert results[0]["query"] == "SELECT 1"
    # "can view query" unlocks only the SQL; the stacktrace still leaves.
    assert "stacktrace" not in results[0]
    can_access.assert_called_once_with("can_view_query", "Dashboard")


def test_redact_query_fields_sanitizes_error_for_guest(
    app: SupersetApp, guest: None
) -> None:
    results = [{"query": "SELECT 1", "error": DB_ERROR}]
    with patch(
        "superset.security.SupersetSecurityManager.can_access",
        return_value=False,
    ):
        redact_sensitive_query_fields(results)
    assert results[0]["error"] == str(GENERIC_ERROR_MESSAGE)


def test_redact_query_fields_is_noop_for_regular_users_who_may_view_query(
    app: SupersetApp, not_guest: None
) -> None:
    original = {"query": "SELECT 1", "stacktrace": "Traceback", "error": DB_ERROR}
    results = [dict(original)]
    with patch(
        "superset.security.SupersetSecurityManager.can_access",
        return_value=True,
    ) as can_access:
        redact_sensitive_query_fields(results)
    assert results[0] == original
    can_access.assert_called_once_with("can_view_query", "Dashboard")


def test_redact_query_fields_strips_sql_for_regular_user_without_permission(
    app: SupersetApp, not_guest: None
) -> None:
    """A logged-in or Public role without "can view query on Dashboard" gets the
    chart data without the generated SQL; stacktrace and error are left as-is
    since those are only redacted for embedded guests."""
    results = [
        {
            "query": "SELECT 1",
            "stacktrace": "Traceback",
            "error": DB_ERROR,
            "data": [{"a": 1}],
        }
    ]
    with patch(
        "superset.security.SupersetSecurityManager.can_access",
        return_value=False,
    ) as can_access:
        redact_sensitive_query_fields(results)
    assert "query" not in results[0]
    assert results[0]["stacktrace"] == "Traceback"
    assert results[0]["error"] == DB_ERROR
    assert results[0]["data"] == [{"a": 1}]
    can_access.assert_called_once_with("can_view_query", "Dashboard")


def test_redact_query_fields_empties_query_result_type_without_permission(
    app: SupersetApp, not_guest: None
) -> None:
    """``result_type=query`` returns only the SQL and its language; without the
    permission the SQL is removed and only the language remains."""
    results = [{"query": "SELECT 1", "language": "sql"}]
    with patch(
        "superset.security.SupersetSecurityManager.can_access",
        return_value=False,
    ):
        redact_sensitive_query_fields(results)
    assert results == [{"language": "sql"}]


def test_redact_query_fields_on_samples_payload_keeps_rendering_fields(
    app: SupersetApp, guest: None
) -> None:
    """Shaped like a real ``/datasource/samples`` (Drill to detail) result: the
    generated SQL, stacktrace and raw error are removed for a guest without
    "can view query on Dashboard", while every field the client needs to render
    the samples grid (data, column names/types, label map, counts, cache key)
    is preserved untouched."""
    sample_result = {
        "query": "SELECT * FROM (SELECT * FROM secret_table) AS virtual_table",
        "stacktrace": "Traceback (most recent call last): ...",
        "error": DB_ERROR,
        "data": [{"id": 1, "amount": 100.0}],
        "colnames": ["id", "amount"],
        "coltypes": [0, 0],
        "label_map": {"id": ["id"], "amount": ["amount"]},
        "cache_key": "abc123",
        "rowcount": 1,
        "page": 1,
        "per_page": 50,
        "total_count": 1,
    }
    results = [sample_result]
    with patch(
        "superset.security.SupersetSecurityManager.can_access",
        return_value=False,
    ):
        redact_sensitive_query_fields(results)

    redacted = results[0]
    assert "query" not in redacted
    assert "stacktrace" not in redacted
    assert redacted["error"] == str(GENERIC_ERROR_MESSAGE)
    # Everything the samples grid renders from is left intact.
    assert redacted["data"] == [{"id": 1, "amount": 100.0}]
    assert redacted["colnames"] == ["id", "amount"]
    assert redacted["coltypes"] == [0, 0]
    assert redacted["label_map"] == {"id": ["id"], "amount": ["amount"]}
    assert redacted["cache_key"] == "abc123"
    assert redacted["total_count"] == 1


def test_safe_error_types_survive_for_guest_users(
    app: SupersetApp, guest: None
) -> None:
    error = SupersetError(
        message="You don't have access to this datasource",
        error_type=SupersetErrorType.DATASOURCE_SECURITY_ACCESS_ERROR,
        level=ErrorLevel.ERROR,
    )
    assert sanitize_superset_error(error) == error


def test_errors_are_untouched_for_regular_users(
    app: SupersetApp, not_guest: None
) -> None:
    errors = [
        SupersetError(
            message=DB_ERROR,
            error_type=SupersetErrorType.GENERIC_DB_ENGINE_ERROR,
            level=ErrorLevel.ERROR,
        )
    ]
    assert sanitize_superset_errors(errors) == errors


def test_serialized_errors_are_replaced_for_guest_users(
    app: SupersetApp, guest: None
) -> None:
    sanitized = sanitize_error_dicts(
        [
            {
                "message": DB_ERROR,
                "error_type": SupersetErrorType.TABLE_DOES_NOT_EXIST_ERROR,
                "level": ErrorLevel.ERROR,
                "extra": {"engine_name": "BigQuery"},
            }
        ]
    )
    assert sanitized[0]["message"] == str(GENERIC_ERROR_MESSAGE)
    assert sanitized[0]["error_type"] == SupersetErrorType.GENERIC_BACKEND_ERROR
    assert "engine_name" not in sanitized[0]["extra"]


def test_untyped_serialized_errors_are_replaced_for_guest_users(
    app: SupersetApp, guest: None
) -> None:
    """Async jobs report plain strings and bare ``{"message": ...}`` dicts."""
    sanitized = sanitize_error_dicts([DB_ERROR, {"message": DB_ERROR}])
    assert [error["message"] for error in sanitized] == [str(GENERIC_ERROR_MESSAGE)] * 2


def test_allowlisted_error_keeps_only_safe_extra_keys(
    app: SupersetApp, guest: None
) -> None:
    """
    ``OAuth2TokenRefreshError`` carries the upstream provider's response body in
    ``extra["error"]`` under an allowlisted type, so an allowlisted type alone
    can't vouch for everything hanging off it.
    """
    sanitized = sanitize_superset_error(
        SupersetError(
            message="OAuth2 token refresh failed, re-authentication required.",
            error_type=SupersetErrorType.OAUTH2_REDIRECT,
            level=ErrorLevel.WARNING,
            extra={"error": "invalid_grant: token revoked by admin@example.com"},
        )
    )
    assert (
        sanitized.message == "OAuth2 token refresh failed, re-authentication required."
    )
    assert sanitized.error_type == SupersetErrorType.OAUTH2_REDIRECT
    assert "error" not in (sanitized.extra or {})


def test_allowlisted_error_keeps_the_oauth2_redirect_payload(
    app: SupersetApp, guest: None
) -> None:
    """The redirect dance in OAuth2RedirectMessage.tsx needs these three."""
    extra = {
        "url": "https://accounts.example.com/o/oauth2/v2/auth?...",
        "tab_id": "tab-123",
        "redirect_uri": "https://superset.example.com/oauth2/redirect",
    }
    sanitized = sanitize_superset_error(
        SupersetError(
            message="You don't have permission to access the data.",
            error_type=SupersetErrorType.OAUTH2_REDIRECT,
            level=ErrorLevel.WARNING,
            extra=dict(extra),
        )
    )
    assert sanitized.extra == extra


LIMIT_EXTRA = {
    "reason_code": "MAX_SPAN_EXCEEDED",
    "rule": "max_span",
    "source": "dashboard",
    "limit": {"quantity": 30, "time_grain": "P1D"},
    "actual": {"start": "2026-09-02T00:00:00", "end": "2026-11-01T00:00:00"},
    "timezone": "UTC",
    "dashboard_id": 1,
    "filter_id": "NATIVE_FILTER-1",
    "time_offset": "1 year ago",
}


def test_time_range_limit_error_keeps_its_own_extra_keys_for_guests(
    app: SupersetApp, guest: None
) -> None:
    error = SupersetError(
        message="Range can't be longer than 30 days. This one is 60 days.",
        error_type=SupersetErrorType.TIME_RANGE_LIMIT_ERROR,
        level=ErrorLevel.ERROR,
        extra={**LIMIT_EXTRA, "sql": "SELECT 1", "value": {"raw": 1}},
    )

    sanitized = sanitize_superset_error(error)

    assert sanitized.message == error.message
    assert sanitized.error_type == SupersetErrorType.TIME_RANGE_LIMIT_ERROR
    assert sanitized.extra is not None
    assert sanitized.extra.pop("issue_codes")[0]["code"] == 1042
    assert sanitized.extra == LIMIT_EXTRA


def test_unverifiable_time_range_limits_keep_only_reason_and_source_for_guests(
    app: SupersetApp, guest: None
) -> None:
    from superset.time_range_limits.policy import unavailable_error

    error = unavailable_error(source="dataset", field="max_span.quantity", dataset_id=7)
    assert {"field", "dataset_id"} <= set(error.extra or {})

    sanitized = sanitize_superset_error(error)

    assert sanitized.error_type == SupersetErrorType.TIME_RANGE_LIMIT_ERROR
    assert sanitized.message == error.message
    assert set(sanitized.extra or {}) == {"reason_code", "source", "issue_codes"}
    assert (sanitized.extra or {})["reason_code"] == "POLICY_UNAVAILABLE"


def test_the_rules_of_a_removed_unit_are_never_kept_for_guests(
    app: SupersetApp, guest: None
) -> None:
    from superset.time_range_limits.policy import unavailable_error

    error = unavailable_error(
        source="dashboard", field="max_span.time_grain", value="P1W-old"
    )
    error = dataclasses.replace(
        error,
        extra={
            **(error.extra or {}),
            "global": {"max_span": None},
            "dashboard": {"max_span": {"quantity": 2, "time_grain": "P1W-old"}},
            "eligible_time_grains": [{"value": "P1D", "label": "Day"}],
            "time_grain_labels": {"P1D": "Day"},
        },
    )

    sanitized = sanitize_superset_error(error)

    assert set(sanitized.extra or {}) == {"reason_code", "source", "issue_codes"}


def test_limit_extra_keys_are_not_kept_for_other_types(
    app: SupersetApp, guest: None
) -> None:
    sanitized = sanitize_superset_error(
        SupersetError(
            message="You don't have access to this datasource",
            error_type=SupersetErrorType.DATASOURCE_SECURITY_ACCESS_ERROR,
            level=ErrorLevel.ERROR,
            extra=dict(LIMIT_EXTRA),
        )
    )

    assert not set(LIMIT_EXTRA) & set(sanitized.extra or {})


def test_access_status_selects_the_denial_message(
    app: SupersetApp, guest: None
) -> None:
    assert sanitize_error_message("Forbidden", 403) == str(GENERIC_ACCESS_MESSAGE)
    assert sanitize_error_message(DB_ERROR, 404) == str(GENERIC_ERROR_MESSAGE)


def test_unresolvable_anonymous_principal_is_not_redacted(app: SupersetApp) -> None:
    """
    ``is_sanitization_required`` runs inside the HTTP error handler, which has no
    handler of its own: a raising user loader (e.g. a JWT request loader that
    raises when no credential is present) would otherwise turn every error
    response into a bare 500. The lookup must swallow the failure -- but instead
    of guessing "not a guest" it falls back to whether the request carries a
    guest token. A genuinely anonymous request (no token) is left untouched, so
    ordinary failures are not over-sanitized. This is a deliberate
    availability-over-confidentiality trade-off, not a definitional truth: an
    unresolvable principal is not "by definition" a non-guest.
    """
    is_guest_user = patch(
        "superset.security.SupersetSecurityManager.is_guest_user",
        side_effect=RuntimeError("no valid credential on request"),
    )
    with app.test_request_context("/"), is_guest_user as mock_is_guest_user:
        assert is_sanitization_required() is False
        assert sanitize_error_message(DB_ERROR) == DB_ERROR
        assert mock_is_guest_user.called


def test_unresolvable_principal_with_guest_token_is_redacted(app: SupersetApp) -> None:
    """
    Locks the fail-closed direction: a request that *carries* a guest token whose
    resolution raises (e.g. ``find_role`` hitting a broken DB session while
    resolving a valid token, or the ``EMBEDDED_SUPERSET`` feature hook raising)
    must still be redacted. Reading the token header cannot raise, so the guard
    fails closed for the one principal whose errors it exists to protect rather
    than disclosing the raw engine error to a genuine embedded guest.
    """
    header = app.config["GUEST_TOKEN_HEADER_NAME"]
    is_guest_user = patch(
        "superset.security.SupersetSecurityManager.is_guest_user",
        side_effect=RuntimeError("find_role on a broken session"),
    )
    with (
        app.test_request_context("/", headers={header: "a.guest.token"}),
        is_guest_user as mock_is_guest_user,
    ):
        assert is_sanitization_required() is True
        assert sanitize_error_message(DB_ERROR) == str(GENERIC_ERROR_MESSAGE)
        assert mock_is_guest_user.called


def test_unresolvable_principal_with_form_guest_token_is_redacted(
    app: SupersetApp,
) -> None:
    """The token can also arrive in the ``guest_token`` form field, not a header."""
    is_guest_user = patch(
        "superset.security.SupersetSecurityManager.is_guest_user",
        side_effect=RuntimeError("find_role on a broken session"),
    )
    with (
        app.test_request_context(
            "/", method="POST", data={"guest_token": "a.guest.token"}
        ),
        is_guest_user as mock_is_guest_user,
    ):
        assert is_sanitization_required() is True
        assert sanitize_error_message(DB_ERROR) == str(GENERIC_ERROR_MESSAGE)
        assert mock_is_guest_user.called


class _ServerParseError(Exception):
    """Mirrors gunicorn's ``ParseException``, which subclasses ``Exception``."""


class _MalformedTrailerStream(io.BytesIO):
    """A WSGI input stream that fails mid-read, as gunicorn's does on a bad trailer."""

    def read(self, size: int | None = -1) -> bytes:
        raise _ServerParseError("invalid chunked trailer")


@pytest.mark.parametrize(
    ("body", "max_content_length"),
    [
        pytest.param({"data": {"other_field": "x"}}, 1, id="request-entity-too-large"),
        pytest.param(
            {
                # A chunked body: the server terminates the stream, so werkzeug
                # reads the server's stream directly.
                "input_stream": _MalformedTrailerStream(),
                "content_type": "application/x-www-form-urlencoded",
                "environ_overrides": {"wsgi.input_terminated": True},
            },
            None,
            id="server-stream-parse-error",
        ),
    ],
)
def test_unresolvable_principal_with_unreadable_body_fails_closed(
    app: SupersetApp, body: dict[str, Any], max_content_length: int | None
) -> None:
    """
    ``request.form`` parses the body lazily, so the fallback's form read can raise
    -- werkzeug's ``RequestEntityTooLarge`` for an oversized body, or whatever the
    WSGI server's input stream raises. Neither may escape the error handler. The
    body carries no token, so only failing closed redacts.
    """
    is_guest_user = patch(
        "superset.security.SupersetSecurityManager.is_guest_user",
        side_effect=RuntimeError("find_role on a broken session"),
    )
    with (
        app.test_request_context("/", method="POST", **body),
        is_guest_user as mock_is_guest_user,
    ):
        request.max_content_length = max_content_length
        assert is_sanitization_required() is True
        assert sanitize_error_message(DB_ERROR) == str(GENERIC_ERROR_MESSAGE)
        assert mock_is_guest_user.called


def test_unresolvable_principal_without_request_context_fails_closed(
    app: SupersetApp,
) -> None:
    """
    In a Celery worker there is no request context: ``sanitize_error_dicts`` runs
    inside ``override_user`` while writing the async job payload delivered to the
    embedded viewer. There is no token to read and no handler-of-a-handler
    concern, so an unresolvable principal fails closed and redacts.
    """
    is_guest_user = patch(
        "superset.security.SupersetSecurityManager.is_guest_user",
        side_effect=RuntimeError("no request context in a worker"),
    )
    with app.app_context(), is_guest_user as mock_is_guest_user:
        assert is_sanitization_required() is True
        assert sanitize_error_message(DB_ERROR) == str(GENERIC_ERROR_MESSAGE)
        assert mock_is_guest_user.called
