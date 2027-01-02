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

from collections import defaultdict
from typing import Any, Optional

from flask_babel import gettext as _
from marshmallow import ValidationError
from superset_core.semantic_layers.errors import SemanticResultCompletenessReason

from superset.errors import ErrorLevel, SupersetError, SupersetErrorType


class SupersetException(Exception):  # noqa: N818
    status = 500
    message = ""

    def __init__(
        self,
        message: str = "",
        exception: Optional[Exception] = None,
        error_type: Optional[SupersetErrorType] = None,
    ) -> None:
        if message:
            self.message = message
        self._exception = exception
        self._error_type = error_type
        super().__init__(self.message)

    @property
    def exception(self) -> Optional[Exception]:
        return self._exception

    @property
    def error_type(self) -> Optional[SupersetErrorType]:
        return self._error_type

    def to_dict(self) -> dict[str, Any]:
        rv = {}
        if hasattr(self, "message"):
            rv["message"] = self.message
        if self.error_type:
            rv["error_type"] = self.error_type
        if self.exception is not None and hasattr(self.exception, "to_dict"):
            rv = {**rv, **self.exception.to_dict()}
        return rv


class SupersetErrorException(SupersetException):
    """Exceptions with a single SupersetErrorType associated with them"""

    def __init__(self, error: SupersetError, status: Optional[int] = None) -> None:
        super().__init__(error.message)
        self.error = error
        if status is not None:
            self.status = status

    def to_dict(self) -> dict[str, Any]:
        return self.error.to_dict()


class SupersetGenericErrorException(SupersetErrorException):
    """Exceptions that are too generic to have their own type"""

    def __init__(self, message: str, status: Optional[int] = None) -> None:
        super().__init__(
            SupersetError(
                message=message,
                error_type=SupersetErrorType.GENERIC_BACKEND_ERROR,
                level=ErrorLevel.ERROR,
            )
        )
        if status is not None:
            self.status = status


class SupersetErrorFromParamsException(SupersetErrorException):
    """Exceptions that pass in parameters to construct a SupersetError"""

    def __init__(
        self,
        error_type: SupersetErrorType,
        message: str,
        level: ErrorLevel,
        extra: Optional[dict[str, Any]] = None,
    ) -> None:
        super().__init__(
            SupersetError(
                error_type=error_type, message=message, level=level, extra=extra or {}
            )
        )


class SupersetErrorsException(SupersetException):
    """Exceptions with multiple SupersetErrorType associated with them"""

    def __init__(
        self, errors: list[SupersetError], status: Optional[int] = None
    ) -> None:
        super().__init__(str(errors))
        self.errors = errors
        if status is not None:
            self.status = status


class SupersetSyntaxErrorException(SupersetErrorsException):
    status = 422
    error_type = SupersetErrorType.SYNTAX_ERROR

    def __init__(self, errors: list[SupersetError]) -> None:
        super().__init__(errors)


class SupersetTimeoutException(SupersetErrorFromParamsException):
    status = 408


class SupersetGenericDBErrorException(SupersetErrorFromParamsException):
    status = 400

    def __init__(
        self,
        message: str,
        level: ErrorLevel = ErrorLevel.ERROR,
        extra: Optional[dict[str, Any]] = None,
    ) -> None:
        super().__init__(
            SupersetErrorType.GENERIC_DB_ENGINE_ERROR,
            message,
            level,
            extra,
        )


class TimeOffsetQueryFailedException(SupersetGenericDBErrorException):
    """A failed inner time comparison, eligible for a recorded-stop recheck."""


class SupersetVirtualTableParseException(SupersetGenericDBErrorException):
    """Raised when a virtual dataset's SQL cannot be parsed/templated.

    Distinct from generic DB errors so callers can soften template/parse
    failures (which cannot be validated at save time without runtime
    context) without also swallowing genuine driver, connection, or
    permission errors from the same code path. See #38012.
    """


class SupersetTemplateParamsErrorException(SupersetErrorFromParamsException):
    status = 400

    def __init__(
        self,
        message: str,
        error: SupersetErrorType,
        level: ErrorLevel = ErrorLevel.ERROR,
        extra: Optional[dict[str, Any]] = None,
    ) -> None:
        super().__init__(
            error,
            message,
            level,
            extra,
        )


class SupersetSecurityException(SupersetErrorException):
    status = 403

    def __init__(
        self, error: SupersetError, payload: Optional[dict[str, Any]] = None
    ) -> None:
        super().__init__(error)
        self.payload = payload


class SemanticViewGuestRLSUnsupportedError(SupersetSecurityException):
    """Fixed refusal when a semantic view cannot apply guest row restrictions."""

    def __init__(self) -> None:
        super().__init__(
            SupersetError(
                error_type=SupersetErrorType.DATASOURCE_SECURITY_ACCESS_ERROR,
                message=_(
                    "Semantic views cannot enforce guest row-level security rules."
                ),
                level=ErrorLevel.WARNING,
            )
        )


class SupersetVizException(SupersetErrorsException):
    status = 400


class NoDataException(SupersetException):
    status = 400


class NullValueException(SupersetException):
    status = 400


class SupersetTemplateException(SupersetException):
    status = 422


class SupersetTemplateEngineException(SupersetTemplateException):
    """A failure inside the template engine itself rather than in the
    template's own expressions. The subclass lets callers tell an engine
    failure apart from a template error; it keeps the parent's status."""


class SpatialException(SupersetException):
    pass


class CertificateException(SupersetException):
    def __init__(
        self,
        message: str = "",
        exception: Optional[Exception] = None,
        error_type: Optional[SupersetErrorType] = None,
    ) -> None:
        """Translate the default certificate error when constructing the exception.

        Replaces this subclass's class-level ``message`` default with
        construction-time translation, which resolves to a
        plain ``str`` inside the request that raises, so no LazyString
        can leak into ``to_dict()`` / JSON error bodies (the degradation
        class fixed for ``json_error_response``). The class-level
        ``message`` falls back to the base's empty default.
        """
        super().__init__(
            message=message or _("Invalid certificate"),
            exception=exception,
            error_type=error_type,
        )


class DatabaseNotFound(SupersetException):
    status = 400


class MissingUserContextException(SupersetException):
    status = 422


class QueryObjectValidationError(SupersetException):
    status = 400


class SemanticResultCompletenessError(QueryObjectValidationError):
    """Reject incomplete or unverifiable semantic results with safe guidance."""

    def __init__(self, reason: SemanticResultCompletenessReason) -> None:
        self.reason: SemanticResultCompletenessReason = reason
        # Keep fixed guidance aligned with frontend middleware/asyncQueryError.ts.
        message: str
        if reason == "incomplete":
            message = _(
                "The semantic layer returned only part of this query result. "
                "Narrow the time range or selected dimensions, or request a "
                "smaller explicit row limit, then retry. "
                "Result pagination is not supported yet."
            )
        elif reason == "unverified":
            message = _(
                "The semantic layer could not verify that this query result "
                "is complete. Retry the query; if it continues, ask an "
                "administrator to check the semantic-layer connection."
            )
        else:
            raise ValueError("Unknown completeness reason")
        super().__init__(message)


class QueryObjectValidationMessage(str):
    """
    A failed query's error text that keeps its validation cause.

    Chart-data payloads carry a failed query's error as text. This subclass
    serializes as that text, so payload consumers are unaffected, while the
    chart-data command can still report the failure as a validation error.

    ``QueryContextProcessor.get_df_payload_result`` records it and
    ``ChartDataCommand`` reads it. Rebuilding the text between them (copying,
    formatting, sanitizing) yields a plain ``str``, and the failure is then
    reported as an ordinary query failure. It lives beside its cause so the
    processor and the command share it without importing each other.
    """

    cause: QueryObjectValidationError

    def __new__(cls, cause: QueryObjectValidationError) -> QueryObjectValidationMessage:
        message = super().__new__(cls, str(cause))
        message.cause = cause
        return message

    def __reduce__(self) -> tuple[type[str], tuple[str]]:
        # Copies and pickles degrade to the plain error text.
        return str, (str(self),)


class AdvancedDataTypeResponseError(SupersetException):
    status = 400


class InvalidPostProcessingError(SupersetException):
    status = 400


class CacheLoadError(SupersetException):
    status = 404


class QueryClauseValidationException(SupersetException):
    status = 400


class DashboardImportException(SupersetException):
    pass


class DatasetInvalidPermissionEvaluationException(SupersetException):
    """
    When a dataset can't compute its permission name
    """


class SerializationError(SupersetException):
    pass


class InvalidPayloadFormatError(SupersetErrorException):
    status = 400

    def __init__(self, message: str = "Request payload has incorrect format"):
        error = SupersetError(
            message=message,
            error_type=SupersetErrorType.INVALID_PAYLOAD_FORMAT_ERROR,
            level=ErrorLevel.ERROR,
        )
        super().__init__(error)


class InvalidPayloadSchemaError(SupersetErrorException):
    status = 422

    def __init__(self, error: ValidationError):
        # dataclasses.asdict does not work with defaultdict, convert to dict
        # https://bugs.python.org/issue35540
        for k, v in error.messages.items():
            if isinstance(v, defaultdict):
                error.messages[k] = dict(v)
        error = SupersetError(
            message="An error happened when validating the request",
            error_type=SupersetErrorType.INVALID_PAYLOAD_SCHEMA_ERROR,
            level=ErrorLevel.ERROR,
            extra={"messages": error.messages},
        )
        super().__init__(error)


class SupersetCancelQueryException(SupersetException):
    status = 422


class QueryStoppedException(SupersetException):
    """An engine ended a query's execution because a stop was committed for it."""


class QueryNotFoundException(SupersetException):
    status = 404


class ColumnNotFoundException(SupersetException):
    status = 404


class SupersetMarshmallowValidationError(SupersetErrorException):
    """
    Exception to be raised for Marshmallow validation errors.
    """

    status = 422

    def __init__(self, exc: ValidationError, payload: dict[str, Any]):
        error = SupersetError(
            message=_("The schema of the submitted payload is invalid."),
            error_type=SupersetErrorType.MARSHMALLOW_ERROR,
            level=ErrorLevel.ERROR,
            extra={"messages": exc.messages, "payload": payload},
        )
        super().__init__(error)


class SupersetParseError(SupersetErrorException):
    """
    Exception to be raised when we fail to parse SQL.
    """

    status = 422

    def __init__(  # pylint: disable=too-many-arguments
        self,
        sql: str,
        engine: Optional[str] = None,
        message: Optional[str] = None,
        highlight: Optional[str] = None,
        line: Optional[int] = None,
        column: Optional[int] = None,
    ):
        if message is None:
            parts = [_("Error parsing")]
            if highlight:
                parts.append(_(" near '%(highlight)s'", highlight=highlight))
            if line:
                parts.append(_(" at line %(line)d", line=line))
                if column:
                    parts.append(f":{column}")
            message = "".join(parts)

        error = SupersetError(
            message=message,
            error_type=SupersetErrorType.INVALID_SQL_ERROR,
            level=ErrorLevel.ERROR,
            extra={"sql": sql, "engine": engine, "line": line, "column": column},
        )
        super().__init__(error)

    def __str__(self) -> str:
        return self.error.message


class OAuth2RedirectError(SupersetErrorException):
    """
    Exception used to start OAuth2 dance for personal tokens.

    The exception requires 3 parameters:

    - The URL that starts the OAuth2 dance.
    - The UUID of the browser tab where OAuth2 started, so that the newly opened tab
      where OAuth2 happens can communicate with the original tab to inform that OAuth2
      was successful (or not).
    - The redirect URL, so that the original tab can validate that the message from the
      second tab is coming from a valid origin.

    See the `OAuth2RedirectMessage.tsx` component for more details of how this
    information is handled.
    """

    status = 403
    query_id: int | None = None

    def __init__(self, url: str, tab_id: str, redirect_uri: str):
        super().__init__(
            SupersetError(
                message="You don't have permission to access the data.",
                error_type=SupersetErrorType.OAUTH2_REDIRECT,
                level=ErrorLevel.WARNING,
                extra={"url": url, "tab_id": tab_id, "redirect_uri": redirect_uri},
            )
        )


class OAuth2TokenRefreshError(OAuth2RedirectError):
    """
    Raised when an OAuth2 refresh token request fails with a 400/401/403 error.
    The stored token is no longer valid and the user must re-authenticate.

    Subclasses OAuth2RedirectError as a sanitized re-authentication marker.
    ``check_for_oauth2`` recognizes it independently of vendor-specific exception
    classifiers and calls ``start_oauth2_dance`` to attach the authorization metadata.
    The optional provider response is accepted for compatibility but discarded so
    provider payloads cannot reach logs or API responses through the exception.
    """

    def __init__(  # pylint: disable=unused-argument
        self,
        response_text: str | None = None,
    ) -> None:
        SupersetErrorException.__init__(
            self,
            SupersetError(
                message="OAuth2 token refresh failed, re-authentication required.",
                error_type=SupersetErrorType.OAUTH2_REDIRECT,
                level=ErrorLevel.WARNING,
            ),
        )


class OAuth2Error(SupersetErrorException):
    """
    Exception for when OAuth2 goes wrong.
    """

    query_id: int | None = None

    def __init__(self, error: str):
        super().__init__(
            SupersetError(
                message="Something went wrong while doing OAuth2",
                error_type=SupersetErrorType.OAUTH2_REDIRECT_ERROR,
                level=ErrorLevel.ERROR,
                extra={"error": error},
            )
        )


class OAuth2DanceDeferredError(OAuth2Error):
    """
    Raised instead of starting the OAuth2 dance when the caller deferred it.

    It is not transient: retrying the operation would only hit the same
    deferral again.
    """


class OAuth2ProviderUnreachableError(OAuth2Error):
    """
    Exception for when the OAuth2 provider can't be reached during a token refresh.

    Network failures (connection resets, timeouts, provider 5xx responses) are an
    upstream dependency problem rather than a Superset bug, and the stored refresh
    token is still valid, so this maps to a 424 instead of a 500. Subclasses
    ``OAuth2Error`` so existing handlers keep treating it as an OAuth2 failure.
    """

    status = 424

    def __init__(self) -> None:
        SupersetErrorException.__init__(
            self,
            SupersetError(
                message=(
                    "Unable to reach the OAuth2 provider to refresh the access "
                    "token. Please try again later."
                ),
                error_type=SupersetErrorType.OAUTH2_REDIRECT_ERROR,
                level=ErrorLevel.WARNING,
                extra={"error": "OAuth2 provider unreachable"},
            ),
        )


class OAuth2RejectedError(SupersetErrorException):
    """
    Exception for when the OAuth2 callback itself can't be completed.

    Raised when the provider denies authorization or the callback request
    can't be trusted (missing/invalid state, no authenticated session).
    These are conditions the caller could correct by retrying the OAuth2
    flow, so unlike ``OAuth2Error`` this maps to a 4xx response instead of
    a 500.
    """

    status = 400

    def __init__(self, error: str):
        super().__init__(
            SupersetError(
                message=error,
                error_type=SupersetErrorType.OAUTH2_REDIRECT_ERROR,
                level=ErrorLevel.WARNING,
            )
        )


class SupersetDisallowedSQLFunctionException(SupersetErrorException):
    """
    Disallowed function found on SQL statement
    """

    def __init__(self, functions: set[str]):
        super().__init__(
            SupersetError(
                message=f"SQL statement contains disallowed function(s): {functions}",
                error_type=SupersetErrorType.SYNTAX_ERROR,
                level=ErrorLevel.ERROR,
            )
        )


class SupersetDisallowedSQLTableException(SupersetErrorException):
    """
    Disallowed table/view found in SQL statement
    """

    def __init__(self, tables: set[str]):
        super().__init__(
            SupersetError(
                message=f"SQL statement references disallowed table(s): {tables}",
                error_type=SupersetErrorType.SYNTAX_ERROR,
                level=ErrorLevel.ERROR,
            )
        )


class SupersetDisallowedClientFileTransferException(SupersetErrorException):
    """
    Client-side file-transfer command found in SQL statement
    """

    def __init__(self, commands: list[str]):
        super().__init__(
            SupersetError(
                message=(
                    "SQL statement contains disallowed client-side "
                    f"file-transfer command(s): {', '.join(commands)}"
                ),
                error_type=SupersetErrorType.SYNTAX_ERROR,
                level=ErrorLevel.ERROR,
            )
        )


class AcquireDistributedLockFailedException(Exception):  # noqa: N818
    """
    Exception to signalize failure to acquire lock.
    """


class LockAlreadyHeldException(AcquireDistributedLockFailedException):  # noqa: N818
    """
    Raised when a distributed lock is already held by another process (lock contention).
    Subclass of AcquireDistributedLockFailedException so existing callers that catch
    the base exception continue to work unchanged.
    """


class ReleaseDistributedLockFailedException(Exception):  # noqa: N818
    """
    Exception to signalize failure to release lock.
    """


class DatabaseNotFoundException(SupersetErrorException):
    status = 404

    def __init__(self, message: str):
        super().__init__(
            SupersetError(
                message=message,
                error_type=SupersetErrorType.DATABASE_NOT_FOUND_ERROR,
                level=ErrorLevel.ERROR,
            )
        )


class TableNotFoundException(SupersetErrorException):
    status = 404

    def __init__(self, message: str):
        super().__init__(
            SupersetError(
                message=message,
                error_type=SupersetErrorType.TABLE_NOT_FOUND_ERROR,
                level=ErrorLevel.ERROR,
            )
        )


class SupersetDMLNotAllowedException(SupersetErrorException):
    def __init__(self) -> None:
        error = SupersetError(
            message=_(
                "This database does not allow for DDL/DML, but the query mutates "
                "data. Please contact your administrator for more assistance."
            ),
            error_type=SupersetErrorType.DML_NOT_ALLOWED_ERROR,
            level=ErrorLevel.ERROR,
        )
        super().__init__(error)


class SupersetInvalidCTASException(SupersetErrorException):
    def __init__(self) -> None:
        error = SupersetError(
            message=_(
                "CTAS (create table as select) can only be run with a query where "
                "the last statement is a SELECT. Please make sure your query has "
                "a SELECT as its last statement. Then, try running your query again."
            ),
            error_type=SupersetErrorType.INVALID_CTAS_QUERY_ERROR,
            level=ErrorLevel.ERROR,
        )
        super().__init__(error)


class SupersetInvalidCVASException(SupersetErrorException):
    def __init__(self) -> None:
        error = SupersetError(
            message=_(
                "CVAS (create view as select) can only be run with a query with "
                "a single SELECT statement. Please make sure your query has only "
                "a SELECT statement. Then, try running your query again."
            ),
            error_type=SupersetErrorType.INVALID_CVAS_QUERY_ERROR,
            level=ErrorLevel.ERROR,
        )
        super().__init__(error)


class SupersetResultsBackendNotConfigureException(SupersetErrorException):
    def __init__(self) -> None:
        error = SupersetError(
            message=_("Results backend is not configured."),
            error_type=SupersetErrorType.RESULTS_BACKEND_NOT_CONFIGURED_ERROR,
            level=ErrorLevel.ERROR,
        )
        super().__init__(error)


class ScreenshotImageNotAvailableException(SupersetException):
    status = 404
