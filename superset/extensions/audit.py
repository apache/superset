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
Default-on audit events for what extensions do.

Every event goes through the configured ``EVENT_LOGGER`` with
``include_request_data=False``: records carry the extension id, the action,
the key or route, the scope and the outcome, never request bodies or stored
values. ``EXTENSIONS_AUDIT_LOG`` turns it off or excludes extensions/actions.
"""

from __future__ import annotations

import functools
import inspect
from fnmatch import fnmatch
from typing import Any, Callable, TypeVar

from flask import current_app, has_app_context

F = TypeVar("F", bound=Callable[..., Any])


def is_audited(extension_id: str | None, action: str) -> bool:
    """Whether ``EXTENSIONS_AUDIT_LOG`` wants this event recorded."""
    if not has_app_context():
        return False
    config = current_app.config.get("EXTENSIONS_AUDIT_LOG") or {}
    if not config.get("enabled", True):
        return False
    return not any(
        fnmatch(action, pattern) or fnmatch(extension_id or "", pattern)
        for pattern in config.get("exclude", ())
    )


def _outcome(result: Any) -> str | int:
    """A response's status code, or ``"success"`` for anything else."""
    status = getattr(result, "status_code", None)
    return status if isinstance(status, int) else "success"


def _audited_call(
    f: Callable[..., Any],
    action: str,
    extension_id: str | None,
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
    **fields: Any,
) -> Any:
    """Run ``f`` and record one event for it, whether it returns or raises."""
    # pylint: disable=import-outside-toplevel
    from superset.extensions import event_logger

    if not is_audited(extension_id, action):
        return f(*args, **kwargs)

    error: Exception | None = None
    result: Any = None
    with event_logger.log_context(
        action,
        log_to_statsd=False,
        include_request_data=False,
        best_effort=True,
        extension_id=extension_id,
        **fields,
    ) as log:
        try:
            result = f(*args, **kwargs)
            log(outcome=_outcome(result))
        except Exception as ex:  # pylint: disable=broad-except
            error = ex
            log(outcome="error", error_type=type(ex).__name__)
    if error is not None:
        raise error
    return result


def audit_storage(store: str, operation: str, scope: str) -> Callable[[F], F]:
    """
    Record one ``extension.storage.<store>.<operation>`` event per call to a
    storage accessor method, with its key (when it takes one) and scope.
    """
    action = f"extension.storage.{store}.{operation}"

    def decorator(f: F) -> F:
        signature = inspect.signature(f)

        @functools.wraps(f)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            # pylint: disable=import-outside-toplevel
            from superset.extensions.context import get_current_extension_context

            context = get_current_extension_context()
            key = signature.bind_partial(*args, **kwargs).arguments.get("key")
            return _audited_call(
                f,
                action,
                context.extension.id if context else None,
                args,
                kwargs,
                key=key,
                scope=scope,
            )

        return wrapper  # type: ignore[return-value]

    return decorator


def audit_extension_routes(api_class: type[Any], extension_id: str) -> None:
    """
    Wrap every route ``api_class`` exposes so each call records one
    ``extension.api.<Class>.<method>`` event for ``extension_id``.
    """
    for name in dir(api_class):
        method = getattr(api_class, name, None)
        if not callable(method) or not hasattr(method, "_urls"):
            continue
        if getattr(method, "_extension_audited", False):
            continue

        def make_wrapper(f: Callable[..., Any], action: str) -> Callable[..., Any]:
            @functools.wraps(f)
            def wrapper(*args: Any, **kwargs: Any) -> Any:
                return _audited_call(f, action, extension_id, args, kwargs)

            wrapper._extension_audited = True  # type: ignore[attr-defined]
            return wrapper

        setattr(
            api_class,
            name,
            make_wrapper(method, f"extension.api.{api_class.__name__}.{name}"),
        )
