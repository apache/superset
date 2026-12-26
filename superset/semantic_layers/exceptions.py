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

"""Host-owned presentation and classification for semantic provider execution."""

import logging
import traceback
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from typing import Any, ParamSpec, TypeVar
from uuid import UUID

from billiard.exceptions import SoftTimeLimitExceeded
from flask_babel import gettext as _
from superset_core.semantic_layers.errors import (
    SemanticBackendError,
    SemanticQueryErrorCode,
    SemanticQueryRejectedError,
    SemanticViewConfigurationError,
)
from superset_core.semantic_layers.transport import (
    ProviderRequestError,
    ProviderRequestFailure,
)
from superset_core.semantic_layers.types import Dimension, Metric
from superset_core.semantic_layers.view import (
    CompatibilityEvidence,
    SemanticView as ProviderView,
)

from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import (
    OAuth2Error,
    OAuth2RedirectError,
    QueryObjectValidationError,
    SupersetCancelQueryException,
    SupersetErrorException,
    SupersetSecurityException,
)
from superset.semantic_layers.completeness import provider_completeness
from superset.utils.error_sanitization import (
    GENERIC_ERROR_MESSAGE,
    sanitize_error_message,
)

logger: logging.Logger = logging.getLogger(__name__)

ProviderArguments = ParamSpec("ProviderArguments")


def rejection_message(code: SemanticQueryErrorCode) -> str:
    """Select localized host text, with a safe fallback for newer SDK codes."""
    # Compared by value: a host may run with an SDK that predates these codes.
    if code.value == "TIME_RANGE_REQUIRED":
        return _(
            "This metric requires a time range. Choose a time range with "
            "a start and end date, then try again."
        )
    if code.value == "TIME_DIMENSION_REQUIRED":
        return _(
            "This metric needs its date in the chart. Add the date to the "
            "chart, for example by month, then try again."
        )
    if code == SemanticQueryErrorCode.UNSUPPORTED_QUERY:
        return _(
            "This semantic provider does not support this query. "
            "Remove unsupported filters or grouping and try again."
        )
    if code == SemanticQueryErrorCode.UNSUPPORTED_GROUP_OTHERS_METRIC:
        return _(
            'Group remaining as "Others" cannot be calculated for this metric '
            "on a semantic view. Turn it off, or choose a sum, count, minimum, "
            "or maximum metric."
        )
    if code == SemanticQueryErrorCode.UNSUPPORTED_OFFSET:
        return _(
            "This semantic provider cannot apply the requested offset. "
            "Turn off pagination or use a supported limit and offset."
        )
    # Compared by value: a host may run with an SDK that predates this code.
    if code.value == "UNRELATED_FIELDS":
        return _(
            "The selected metrics, dimensions and filters can't be combined in one "
            "query because the semantic view doesn't relate them. Remove a field "
            "or filter, or chart the metrics separately, then try again."
        )
    # Compared by value: a host may run with an SDK that predates this code.
    if code.value == "UNALIGNED_TIME_RANGE":
        return _(
            "This metric can only be filtered on whole time periods, such as "
            "whole days or months. Choose a time range that starts and ends on "
            "those period boundaries, for example a calendar range such as "
            '"previous calendar month" or "previous calendar year", or remove '
            "the time range. A filter with <= or > on a date or time must use "
            ">= and < on period starts instead, for example < 2024-02-01 "
            "rather than <= 2024-01-31."
        )
    # Compared by value: a host may run with an SDK that predates this code.
    if code.value == "RESULT_LIMIT_EXCEEDED":
        return _(
            "This query asks for more rows than this semantic provider can "
            "return. Request fewer rows, add filters, or go back to an earlier "
            "page."
        )
    if code == SemanticQueryErrorCode.INVALID_FILTER:
        return _(
            "A semantic query filter is invalid. "
            "Check its operator and values, then try again."
        )
    return _(
        "The semantic query is invalid. Check its fields and options, then try again."
    )


class SemanticLayerQueryRejectedError(SupersetErrorException):
    """A deliberate provider rejection that must not become a cached payload."""

    def __init__(
        self, code: SemanticQueryErrorCode, *, message: str | None = None
    ) -> None:
        self.code: SemanticQueryErrorCode = code
        super().__init__(
            SupersetError(
                message=sanitize_error_message(message or rejection_message(code)),
                error_type=SupersetErrorType.GENERIC_COMMAND_ERROR,
                level=ErrorLevel.WARNING,
            ),
            status=400,
        )


def configuration_recovery_message() -> str:
    """Return fixed guidance; never display provider-supplied exception text."""
    return _(
        "This semantic view configuration version or its selected fields "
        "are no longer supported. Ask the semantic view's owner to open it, "
        "click Re-select fields and save."
    )


class SemanticLayerConfigurationError(QueryObjectValidationError):
    """A saved view needs an explicit, authorized field selection."""

    def __init__(self) -> None:
        super().__init__(configuration_recovery_message())


class SemanticLayerExecutionError(SupersetErrorException):
    """An unclassified provider fault with no public diagnostic detail."""

    def __init__(self) -> None:
        super().__init__(
            SupersetError(
                message=str(GENERIC_ERROR_MESSAGE),
                error_type=SupersetErrorType.GENERIC_BACKEND_ERROR,
                level=ErrorLevel.ERROR,
            ),
            status=500,
        )


class SemanticLayerDiscoveryUnavailableError(SupersetErrorException):
    """Metadata discovery failed with a fault the provider itself classified.

    ``SemanticBackendError`` is the provider SDK's deliberate, finite signal
    for a backend-side execution fault (for example an upstream warehouse
    query that was cancelled or timed out) -- the opposite of an unexpected
    provider bug, which surfaces as some other exception type and stays a
    ``SemanticLayerExecutionError`` 500. Report this one as a transient 503
    with a WARNING log instead of paging on-call for an unhandled 500.
    """

    def __init__(self) -> None:
        super().__init__(
            SupersetError(
                message=str(
                    _(
                        "The semantic provider's backend is temporarily "
                        "unavailable. Try again in a moment."
                    )
                ),
                error_type=SupersetErrorType.GENERIC_BACKEND_ERROR,
                level=ErrorLevel.WARNING,
            ),
            status=503,
        )


def provider_request_message(error: ProviderRequestError) -> str:
    """Rebuild transport text without trusting mutable fields or subclass formatters."""
    fields: dict[str, Any] = vars(error)
    failure: Any = fields.get("failure")
    status: Any = fields.get("status")
    provider: Any = fields.get("provider")
    valid_status: bool = (
        type(status) is int and 100 <= status <= 599
        if failure is ProviderRequestFailure.HTTP_STATUS
        else status is None
    )
    if type(failure) is not ProviderRequestFailure or not valid_status:
        logger.error("Semantic provider supplied invalid transport failure fields")
        raise SemanticLayerExecutionError() from None
    return str(
        ProviderRequestError(
            failure,
            status=status,
            provider=provider if type(provider) is str else "Provider",
        )
    )


def log_provider_failure(
    message: str,
    error: Exception,
    *,
    view_id: int | None = None,
    layer_uuid: UUID | None = None,
) -> None:
    """Log validated diagnostics and frame locations without provider-owned text."""
    try:
        message = f"{message} view_id={view_id} layer_uuid={layer_uuid}"
        transport: str = ""
        if isinstance(error, ProviderRequestError):
            fields: dict[str, Any] = vars(error)
            failure: Any = fields.get("failure")
            status: Any = fields.get("status")
            if type(failure) is ProviderRequestFailure:
                transport = f" failure={failure.value}"
                if (
                    failure is ProviderRequestFailure.HTTP_STATUS
                    and type(status) is int
                    and 100 <= status <= 599
                ):
                    transport += f" status={status}"
        frames: traceback.StackSummary = traceback.StackSummary.extract(
            traceback.walk_tb(error.__traceback__), lookup_lines=False
        )
        logger.error(
            "%s error=%s%s\nTraceback (exception text and source omitted):\n%s",
            message,
            type(error).__name__,
            transport,
            _frame_locations(frames),
        )
    except Exception:  # pylint: disable=broad-except
        logger.error("Semantic provider failure diagnostics unavailable")


@contextmanager
def normalize_provider_request_errors() -> Iterator[None]:
    """Give query preparation and dispatch the same safe transport failure."""
    try:
        yield
    except SemanticViewConfigurationError:
        raise SemanticLayerConfigurationError() from None
    except ProviderRequestError as ex:
        raise QueryObjectValidationError(provider_request_message(ex)) from None


# Host signals that keep their own classification when raised by a provider.
_HOST_SIGNALS: tuple[type[BaseException], ...] = (
    QueryObjectValidationError,
    SemanticLayerQueryRejectedError,
    SemanticLayerExecutionError,
    SupersetSecurityException,
    OAuth2RedirectError,
    OAuth2Error,
    SupersetCancelQueryException,
    SoftTimeLimitExceeded,
)

ProviderResult = TypeVar("ProviderResult")

_PROVIDER_FAULT: str = "_superset_semantic_provider_fault"


@contextmanager
def provider_code() -> Iterator[None]:
    """
    Attribute exceptions raised inside the block to the semantic provider.

    Discovery logs a provider fault without its text, which may carry
    credentials or provider URLs, and any other fault as a Superset fault with
    its full traceback. Every provider call reached while binding a view must
    therefore run inside this block. The exception propagates unchanged.
    """
    try:
        yield
    except SemanticViewConfigurationError:
        raise SemanticLayerConfigurationError() from None
    except Exception as ex:
        # An exception that refuses attributes is logged as a Superset fault
        # rather than replaced; its text is still not chained into the log.
        with suppress(Exception):
            setattr(ex, _PROVIDER_FAULT, True)
        raise


def is_provider_fault(ex: BaseException) -> bool:
    """Whether an exception originated inside a semantic provider call."""
    return getattr(ex, _PROVIDER_FAULT, False) is True


@dataclass(frozen=True)
class DiscoveryTarget:
    """The semantic view whose metadata is discovered, for server logs only."""

    view_id: int | None
    layer_uuid: UUID | None

    @classmethod
    def of(cls, datasource: object) -> "DiscoveryTarget":
        # Query objects type their datasource as BaseDatasource.
        return cls(
            view_id=getattr(datasource, "id", None),
            layer_uuid=getattr(datasource, "semantic_layer_uuid", None),
        )


def read_compatibility_evidence(
    view: ProviderView, target: DiscoveryTarget
) -> CompatibilityEvidence | None:
    """Degrade failed advisory evidence without swallowing host control signals."""
    try:
        with provider_code():
            return view.get_compatibility_evidence()
    except _HOST_SIGNALS:
        raise
    except Exception as ex:  # pylint: disable=broad-except
        log_provider_failure(
            "Semantic provider compatibility evidence unavailable",
            ex,
            view_id=target.view_id,
            layer_uuid=target.layer_uuid,
        )
        return CompatibilityEvidence("unknown", 0)


def discover_metrics(
    bind: Callable[[], ProviderView], target: DiscoveryTarget
) -> set[Metric]:
    """Read a view's metrics, classifying any fault as a backend error."""
    return _discover(bind, lambda view: view.get_metrics(), "get_metrics", target)


def discover_dimensions(
    bind: Callable[[], ProviderView], target: DiscoveryTarget
) -> set[Dimension]:
    """Read a view's dimensions, classifying any fault as a backend error."""
    return _discover(bind, lambda view: view.get_dimensions(), "get_dimensions", target)


def _discover(
    bind: Callable[[], ProviderView],
    read: Callable[[ProviderView], ProviderResult],
    operation: str,
    target: DiscoveryTarget,
) -> ProviderResult:
    """
    Run one metadata read, classifying any fault as a backend error.

    Apart from an explicitly obsolete saved configuration, discovery faults
    are not correctable requests; they must not reach generic ``ValueError``
    handlers that answer 400,
    and its text must not reach the response. ``bind`` returns the provider
    view; binding marks its provider calls with ``provider_code``, and the
    rest of it is Superset's own code.
    """
    try:
        with normalize_provider_request_errors():
            view: ProviderView = bind()
            with provider_code():
                return read(view)
    except _HOST_SIGNALS:
        raise
    except SemanticBackendError as ex:
        # The provider's own finite signal for a backend-side execution fault
        # (e.g. an upstream warehouse query cancelled or timed out), not an
        # unexpected provider bug: log it as a warning and report it as a
        # transient 503 instead of paging on-call for an unhandled 500.
        _log_discovery_fault(ex, operation, target, level=logging.WARNING)
        raise SemanticLayerDiscoveryUnavailableError() from None
    except Exception as ex:  # pylint: disable=broad-except
        _log_discovery_fault(ex, operation, target)
        # No chained cause: error handlers log with exc_info, which would print it.
        raise SemanticLayerExecutionError() from None


def _log_discovery_fault(
    ex: Exception,
    operation: str,
    target: DiscoveryTarget,
    level: int = logging.ERROR,
) -> None:
    """Log enough to locate a discovery fault without logging provider text."""
    fields: str = (
        f"requested_operation={operation} view_id={target.view_id} "
        f"layer_uuid={target.layer_uuid} error={type(ex).__name__}"
    )
    # The read's nearest callers, which the fault's own traceback does not include.
    caller: str = _frame_locations(traceback.extract_stack(limit=12)[:-2])
    if is_provider_fault(ex):
        # The message may carry credentials or provider URLs, and source lines
        # may carry literals, so only each frame's location is logged.
        logger.log(
            level,
            "Semantic provider metadata discovery failed: %s\n"
            "Called from:\n%s"
            "Traceback (exception text and source omitted):\n%s",
            fields,
            caller,
            _frame_locations(traceback.extract_tb(ex.__traceback__)),
        )
        return
    # chain=False: an implicit __context__ may be a provider exception that was
    # being handled when this fault was raised, and its text must not be logged.
    logger.error(
        "Semantic view metadata discovery failed in Superset, not the provider: "
        "%s\nCalled from:\n%s%s",
        fields,
        caller,
        "".join(traceback.format_exception(ex, chain=False)),
    )


def _frame_locations(frames: Iterable[traceback.FrameSummary]) -> str:
    return "".join(
        f'  File "{frame.filename}", line {frame.lineno}, in {frame.name}\n'
        for frame in frames
    )


def execute_semantic_query(
    dispatcher: Callable[ProviderArguments, ProviderResult],
    *args: ProviderArguments.args,
    **kwargs: ProviderArguments.kwargs,
) -> ProviderResult:
    """Translate provider signals without changing host validation or retries."""
    try:
        with provider_completeness(), normalize_provider_request_errors():
            with provider_code():
                return dispatcher(*args, **kwargs)
    except SemanticQueryRejectedError as ex:
        raise SemanticLayerQueryRejectedError(ex.code) from None
    except SemanticBackendError:
        logger.error("Semantic provider reported an execution failure")
        raise SemanticLayerExecutionError() from None
    except _HOST_SIGNALS:
        raise
    except Exception as ex:  # pylint: disable=broad-except
        log_provider_failure("Semantic provider query execution failed", ex)
        raise SemanticLayerExecutionError() from None
