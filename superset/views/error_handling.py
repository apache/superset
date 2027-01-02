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
import functools
import logging
import typing
from collections.abc import Callable
from importlib.resources import files
from typing import Any, cast

import sshtunnel
from flask import (
    Flask,
    request,
    Response,
    send_file,
)
from flask_appbuilder.exceptions import ApplyFilterException
from flask_babel import gettext as _
from flask_babel.speaklater import LazyString
from flask_jwt_extended.exceptions import NoAuthorizationError
from flask_wtf.csrf import CSRFError
from sqlalchemy import exc
from werkzeug.exceptions import HTTPException

from superset.commands.database.exceptions import DatabaseTestConnectionFailedError
from superset.commands.exceptions import CommandException, CommandInvalidError
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import (
    OAuth2RedirectError,
    SupersetErrorException,
    SupersetErrorsException,
    SupersetException,
    SupersetSecurityException,
)
from superset.superset_typing import FlaskResponse
from superset.utils import core as utils, json
from superset.utils.error_sanitization import (
    sanitize_error_message,
    sanitize_superset_errors,
)
from superset.utils.log import get_logger_from_status
from superset.views.utils import redirect_to_login

if typing.TYPE_CHECKING:
    from superset.views.base import BaseSupersetView


logger = logging.getLogger(__name__)

JSON_MIMETYPE = "application/json; charset=utf-8"


def get_error_level_from_status(
    status_code: int,
) -> ErrorLevel:
    if status_code < 400:
        return ErrorLevel.INFO
    if status_code < 500:
        return ErrorLevel.WARNING
    return ErrorLevel.ERROR


def json_error_response(
    error_details: str | LazyString | SupersetError | list[SupersetError] | None = None,
    status: int = 500,
    payload: dict[str, Any] | None = None,
) -> FlaskResponse:
    payload = payload or {}

    if isinstance(error_details, SupersetError):
        error_details = [error_details]

    if isinstance(error_details, list):
        payload["errors"] = [
            dataclasses.asdict(error)
            for error in sanitize_superset_errors(error_details)
        ]
    elif isinstance(error_details, str):
        payload["error"] = sanitize_error_message(error_details, status)
    elif isinstance(error_details, LazyString):
        # A flask-babel LazyString fails the isinstance(str) check above,
        # and the body used to silently degrade to ``{}`` — an error
        # response whose status said "denied" but whose payload said
        # nothing. Coerce so the message survives; call sites should still
        # prefer the eager gettext alias for error bodies. Deliberately
        # narrow: any OTHER out-of-contract object keeps degrading to an
        # empty body rather than leaking ``str(obj)`` to the client.
        payload["error"] = sanitize_error_message(str(error_details), status)

    return Response(
        json.dumps(payload, default=json.json_iso_dttm_ser, ignore_nan=True),
        status=status,
        mimetype=JSON_MIMETYPE,
    )


def log_superset_error_exception(
    ex: SupersetErrorException | SupersetErrorsException,
    message: str | SupersetErrorsException = "SupersetErrorException",
) -> None:
    """
    Log a ``SupersetErrorException`` caught by an error handler.

    ``OAuth2RedirectError`` (and its ``OAuth2TokenRefreshError`` subclass) is how
    the backend asks the frontend to open the OAuth2 consent tab. That is normal
    control flow rather than a server-side problem, so it is logged at DEBUG
    without a traceback instead of cluttering the logs with WARNINGs. Every other
    ``SupersetErrorException`` keeps its WARNING with a traceback. SQL Lab
    reconstructs serialized errors as ``SupersetErrorsException``; suppress its
    traceback only when the nonempty error list contains nothing but redirects.

    A failed "test connection" (bad credentials, unreachable host, TLS
    mismatch, etc.) is likewise an expected outcome of the user poking at
    their own connection settings, not a signal of a Superset-side problem,
    so it's downgraded the same way.
    """
    if (
        isinstance(ex, DatabaseTestConnectionFailedError)
        or isinstance(ex, OAuth2RedirectError)
        or (
            isinstance(ex, SupersetErrorsException)
            and ex.errors
            and all(
                error.error_type == SupersetErrorType.OAUTH2_REDIRECT
                for error in ex.errors
            )
        )
    ):
        logger.debug("%s: %s", type(ex).__name__, message)
        return
    logger.warning(message, exc_info=True)


def command_exception_response(ex: CommandException) -> FlaskResponse:
    """
    Build the standard JSON error response for a ``CommandException``.

    This is shared between the global ``CommandException`` error handler and
    API endpoints that catch a ``CommandException`` locally (e.g. an expected
    validation failure) and return the same well-formed error body.
    """
    extra = ex.normalized_messages() if isinstance(ex, CommandInvalidError) else {}
    return json_error_response(
        [
            SupersetError(
                message=ex.message,
                error_type=SupersetErrorType.GENERIC_COMMAND_ERROR,
                level=get_error_level_from_status(ex.status),
                extra=extra,
            ),
        ],
        status=ex.status,
    )


def handle_ssh_tunnel_error(ex: sshtunnel.BaseSSHTunnelForwarderError) -> FlaskResponse:
    """
    Build the structured response for an unreachable/misconfigured SSH tunnel
    gateway. This is an expected environmental failure (analogous to a
    database connection failure), so it is logged at WARNING rather than
    ERROR to avoid alarm fatigue on otherwise-actionable alerting.
    """
    logger.warning("BaseSSHTunnelForwarderError", exc_info=True)
    return json_error_response(
        [
            SupersetError(
                message=_(
                    "Failed to establish an SSH tunnel to the database: %(reason)s",
                    reason=str(ex),
                ),
                error_type=SupersetErrorType.CONNECTION_HOST_DOWN_ERROR,
                level=ErrorLevel.WARNING,
            ),
        ],
        status=400,
    )


def handle_metadata_db_error(
    f: Callable[..., FlaskResponse],
) -> Callable[..., FlaskResponse]:
    """
    Answer a Superset metadata-database error with a generic 500.

    A missing table or column in the metadata database, or an operational failure
    such as a statement timeout, is a server-side fault the
    caller cannot fix, so it stays a 500. The driver error embeds the SQL
    statement and its parameters, so only a generic message is returned. The
    session is rolled back so later work in the request (for example event
    logging) does not run inside an aborted transaction.
    """

    def wraps(self: Any, *args: Any, **kwargs: Any) -> FlaskResponse:
        try:
            return f(self, *args, **kwargs)
        except (exc.ProgrammingError, exc.InternalError, exc.OperationalError):
            from superset import db

            logger.warning("Metadata database error", exc_info=True)
            db.session.rollback()  # pylint: disable=consider-using-transaction
            return self.response_500(message="Fatal error")

    return functools.update_wrapper(wraps, f)


def handle_api_exception(  # noqa: C901
    f: Callable[..., FlaskResponse],
) -> Callable[..., FlaskResponse]:
    """
    A decorator to catch superset exceptions. Use it after the @api decorator above
    so superset exception handler is triggered before the handler for generic
    exceptions.
    """

    def wraps(self: BaseSupersetView, *args: Any, **kwargs: Any) -> FlaskResponse:  # noqa: C901
        try:
            return f(self, *args, **kwargs)
        except SupersetSecurityException as ex:
            logger.warning("SupersetSecurityException", exc_info=True)
            return json_error_response([ex.error], status=ex.status, payload=ex.payload)
        except SupersetErrorsException as ex:
            log_superset_error_exception(ex, message=ex)
            return json_error_response(ex.errors, status=ex.status)
        except SupersetErrorException as ex:
            log_superset_error_exception(ex)
            return json_error_response([ex.error], status=ex.status)
        except SupersetException as ex:
            logger_func, _ = get_logger_from_status(ex.status)
            logger_func(ex.message, exc_info=ex.status >= 500)
            return json_error_response(
                utils.error_msg_from_exception(ex), status=ex.status
            )
        except HTTPException as ex:
            logger.exception(ex)
            return json_error_response(
                utils.error_msg_from_exception(ex), status=cast(int, ex.code)
            )
        except exc.OperationalError as ex:
            # A connection-level failure (the server dropping the connection
            # mid-query, or a connection that could never be established) is a
            # server-side fault, not something the caller can correct by
            # changing the request. It must not fall through to the 422 handler
            # below, which OperationalError would otherwise match as a
            # DatabaseError subclass.
            logger.exception(ex)
            return json_error_response(utils.error_msg_from_exception(ex), status=500)
        except (exc.IntegrityError, exc.DatabaseError, exc.DataError) as ex:
            logger.exception(ex)
            return json_error_response(utils.error_msg_from_exception(ex), status=422)
        except sshtunnel.BaseSSHTunnelForwarderError as ex:
            return handle_ssh_tunnel_error(ex)
        except ApplyFilterException as ex:
            # Raised by Flask-AppBuilder when a list-filter value doesn't
            # match the filtered column's type (e.g. a non-numeric id in a
            # relation filter). This is a malformed request, not a server
            # fault, so it must not fall through to the 500 handler below.
            logger.warning("ApplyFilterException", exc_info=True)
            return json_error_response(utils.error_msg_from_exception(ex), status=400)
        except NoAuthorizationError as ex:
            logger.warning("Api failed- no authorization", exc_info=True)
            return json_error_response(str(ex), status=401)
        except Exception as ex:  # pylint: disable=broad-except
            logger.exception(ex)
            return json_error_response(utils.error_msg_from_exception(ex))

    return functools.update_wrapper(wraps, f)


def set_app_error_handlers(app: Flask) -> None:  # noqa: C901
    """
    Set up error handlers for the Flask app
    Refer to SIP-40 and SIP-41 for more details on the error handling strategy
    """

    @app.errorhandler(SupersetErrorException)
    def show_superset_error(ex: SupersetErrorException) -> FlaskResponse:
        log_superset_error_exception(ex)
        return json_error_response([ex.error], status=ex.status)

    @app.errorhandler(SupersetErrorsException)
    def show_superset_errors(ex: SupersetErrorsException) -> FlaskResponse:
        log_superset_error_exception(ex, message="SupersetErrorsException")
        return json_error_response(ex.errors, status=ex.status)

    @app.errorhandler(SupersetException)
    def show_superset_exception(ex: SupersetException) -> FlaskResponse:
        logger_func, _ = get_logger_from_status(ex.status)
        logger_func(ex.message, exc_info=ex.status >= 500)

        if "text/html" in request.accept_mimetypes and not app.config["DEBUG"]:
            path = files("superset") / "static/assets/500.html"
            # Try to serve HTML file; fall back to JSON if not built
            try:
                return send_file(path, max_age=0), ex.status
            except FileNotFoundError:
                pass

        return json_error_response(
            [
                SupersetError(
                    message=ex.message,
                    error_type=SupersetErrorType.GENERIC_BACKEND_ERROR,
                    level=get_error_level_from_status(ex.status),
                ),
            ],
            status=ex.status,
        )

    @app.errorhandler(CSRFError)
    def refresh_csrf_token(ex: CSRFError) -> FlaskResponse:
        """Redirect to login if the CSRF token is expired"""
        logger.warning("Refresh CSRF token error", exc_info=True)

        if request.is_json:
            return json_error_response(
                [
                    SupersetError(
                        message=ex.description
                        or _("The CSRF token could not be validated."),
                        error_type=SupersetErrorType.CSRF_ERROR,
                        level=ErrorLevel.WARNING,
                    ),
                ],
                status=ex.code or 400,
            )

        return redirect_to_login()

    @app.errorhandler(HTTPException)
    def show_http_exception(ex: HTTPException) -> FlaskResponse:
        status = ex.code or 500
        if status == 404 and request.url_rule is None:
            # Only unmatched URLs (routing NotFound) are demoted; scanner
            # traffic makes them frequent and they carry no server-side signal.
            # A 404 raised inside a matched view is kept at WARNING because
            # views also use abort(404) to mask authorization denials.
            logger.debug("HTTPException: 404 %r", request.path)
        elif status < 500:
            logger.warning("HTTPException: %r on %r", str(ex), request.path)
        else:
            logger.warning("HTTPException", exc_info=True)

        if (
            "text/html" in request.accept_mimetypes
            and not app.config["DEBUG"]
            and ex.code in {404, 500}
        ):
            path = files("superset") / f"static/assets/{ex.code}.html"
            # Try to serve HTML file; fall back to JSON if not built
            try:
                return send_file(path, max_age=0), ex.code
            except FileNotFoundError:
                pass

        return json_error_response(
            [
                SupersetError(
                    message=utils.error_msg_from_exception(ex),
                    error_type=SupersetErrorType.GENERIC_BACKEND_ERROR,
                    level=ErrorLevel.ERROR,
                ),
            ],
            status=ex.code or 500,
        )

    @app.errorhandler(CommandException)
    def show_command_errors(ex: CommandException) -> FlaskResponse:
        """
        Temporary handler for CommandException; if an API raises a
        CommandException it should be fixed to map it to SupersetErrorException
        or SupersetErrorsException, with a specific status code and error type

        Only 5xx command errors get the branded HTML error page; 4xx ones
        (expected, client-caused failures such as a malformed import bundle or
        a validation error) keep their status and JSON body whatever the
        ``Accept`` header says.
        """
        logger.warning("CommandException", exc_info=ex.status >= 500)

        if (
            ex.status >= 500
            and "text/html" in request.accept_mimetypes
            and not app.config["DEBUG"]
        ):
            path = files("superset") / "static/assets/500.html"
            # Try to serve HTML file; fall back to JSON if not built
            try:
                return send_file(path, max_age=0), 500
            except FileNotFoundError:
                pass

        return command_exception_response(ex)

    @app.errorhandler(sshtunnel.BaseSSHTunnelForwarderError)
    def show_ssh_tunnel_error(
        ex: sshtunnel.BaseSSHTunnelForwarderError,
    ) -> FlaskResponse:
        return handle_ssh_tunnel_error(ex)

    @app.errorhandler(Exception)
    @app.errorhandler(500)
    def show_unexpected_exception(ex: Exception) -> FlaskResponse:
        """Catch-all, to ensure all errors from the backend conform to SIP-40"""
        logger.warning("Exception", exc_info=True)
        logger.exception(ex)

        if "text/html" in request.accept_mimetypes and not app.config["DEBUG"]:
            path = files("superset") / "static/assets/500.html"
            # Try to serve HTML file; fall back to JSON if it can't be read. This
            # is the last-resort handler, so ``500.html`` being absent (a webpack
            # artifact missing in API-only/unbuilt deployments) or unreadable must
            # not raise its own ``OSError`` and collapse the response to a bare
            # 500 with no SIP-40 body. A sibling handler whose ``send_file`` raises
            # lands here too, so it degrades to a SIP-40 500 rather than a bare one.
            try:
                return send_file(path, max_age=0), 500
            except OSError:
                pass

        return json_error_response(
            [
                SupersetError(
                    message=utils.error_msg_from_exception(ex),
                    error_type=SupersetErrorType.GENERIC_BACKEND_ERROR,
                    level=ErrorLevel.ERROR,
                ),
            ],
        )
