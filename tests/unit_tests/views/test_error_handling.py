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

import logging
from typing import Any, cast
from unittest.mock import patch

import pytest
import sshtunnel
from flask import abort, Flask, Response, session
from flask_appbuilder.exceptions import ApplyFilterException
from flask_babel import Babel
from flask_jwt_extended.exceptions import NoAuthorizationError
from flask_wtf.csrf import CSRFProtect, generate_csrf
from freezegun import freeze_time
from sqlalchemy.exc import IntegrityError, OperationalError, ProgrammingError
from werkzeug.exceptions import (
    BadGateway,
    BadRequest,
    Forbidden,
    GatewayTimeout,
    HTTPException,
    InternalServerError,
    NotFound,
    ServiceUnavailable,
    Unauthorized,
)

from superset.commands.database.exceptions import (
    DatabaseTestConnectionFailedError,
    DatabaseTestConnectionUnexpectedError,
)
from superset.commands.exceptions import CommandInvalidError, UpdateFailedError
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import (
    OAuth2Error,
    OAuth2RedirectError,
    OAuth2TokenRefreshError,
    QueryObjectValidationError,
    SupersetDMLNotAllowedException,
    SupersetErrorException,
    SupersetErrorsException,
    SupersetException,
    SupersetParseError,
)
from superset.superset_typing import FlaskResponse
from superset.utils import json
from superset.utils.error_sanitization import (
    GENERIC_ACCESS_MESSAGE,
    GENERIC_ERROR_MESSAGE,
)
from superset.views.error_handling import (
    handle_api_exception,
    json_error_response,
    set_app_error_handlers,
)


class TestHandleApiExceptionSSHTunnelError:
    def test_returns_400_with_connection_host_down_error_and_no_error_log(
        self, app, caplog: pytest.LogCaptureFixture
    ):
        @handle_api_exception
        def view(self: object) -> FlaskResponse:
            raise sshtunnel.BaseSSHTunnelForwarderError(
                "Could not establish session to SSH gateway"
            )

        with app.test_request_context():
            with caplog.at_level(logging.WARNING):
                response = cast(Response, view(self=object()))

        assert response.status_code == 400
        payload = json.loads(response.data)
        assert (
            payload["errors"][0]["error_type"]
            == SupersetErrorType.CONNECTION_HOST_DOWN_ERROR.value
        )
        assert not any(record.levelno >= logging.ERROR for record in caplog.records)
        assert any(
            record.levelno == logging.WARNING
            and "BaseSSHTunnelForwarderError" in record.message
            for record in caplog.records
        )


class TestHandleApiExceptionApplyFilterException:
    def test_returns_400_with_no_error_log(self, app, caplog: pytest.LogCaptureFixture):
        """
        A malformed list-filter value (e.g. a non-numeric id filtering a
        relation) surfaces as `ApplyFilterException` wrapping a SQLAlchemy
        `DataError`. This is a bad request, not a server fault, so it must not
        fall through to the generic 500 handler.
        """

        @handle_api_exception
        def view(self: object) -> FlaskResponse:
            raise ApplyFilterException(exception=Exception("invalid input syntax"))

        with app.test_request_context():
            with caplog.at_level(logging.WARNING):
                response = cast(Response, view(self=object()))

        assert response.status_code == 400
        assert not any(record.levelno >= logging.ERROR for record in caplog.records)
        assert any(
            record.levelno == logging.WARNING
            and "ApplyFilterException" in record.message
            for record in caplog.records
        )


class TestHandleApiExceptionNoAuthorizationError:
    def test_returns_401_and_logs_at_warning_not_error(
        self, app, caplog: pytest.LogCaptureFixture
    ):
        @handle_api_exception
        def view(self: object) -> FlaskResponse:
            raise NoAuthorizationError("Missing JWT in cookies or headers")

        with app.test_request_context():
            with caplog.at_level(logging.WARNING):
                response = cast(Response, view(self=object()))

        assert response.status_code == 401
        assert not any(record.levelno >= logging.ERROR for record in caplog.records)
        assert any(
            record.levelno == logging.WARNING
            and "Api failed- no authorization" in record.message
            for record in caplog.records
        )


class TestHandleApiExceptionDatabaseErrors:
    """
    `OperationalError` is a `DatabaseError` subclass, so it must be matched by
    its own clause ahead of the 422 handler for other `DatabaseError`s.
    """

    def _run(self, app, ex: Exception, *, guest: bool = False) -> Response:
        @handle_api_exception
        def view(self: object) -> FlaskResponse:
            raise ex

        with (
            app.test_request_context(),
            patch(
                "superset.security.SupersetSecurityManager.is_guest_user",
                return_value=guest,
            ),
        ):
            return cast(Response, view(self=object()))

    def test_operational_error_returns_500(self, app):
        response = self._run(
            app, OperationalError("SELECT 1", {}, Exception("connection closed"))
        )

        assert response.status_code == 500

    def test_non_connection_database_error_still_returns_422(self, app):
        response = self._run(
            app,
            ProgrammingError("SELECT 1", {}, Exception("relation does not exist")),
        )

        assert response.status_code == 422

    def test_integrity_error_still_returns_422(self, app):
        response = self._run(
            app, IntegrityError("INSERT", {}, Exception("duplicate key"))
        )

        assert response.status_code == 422

    def test_operational_error_message_is_redacted_for_guest_users(self, app):
        """
        The 500 clause hands the raw driver message to `json_error_response`,
        which routes a bare string through `sanitize_error_message`. A driver
        message quotes the host, port and user of the connection it failed on,
        so an embedded viewer must receive the generic text instead.
        """
        leaky = (
            "could not connect to server: Connection refused\n\tIs the server "
            'running on host "analytics-prod.internal" (10.0.4.17) and accepting '
            "TCP/IP connections on port 5432?"
        )

        response = self._run(
            app, OperationalError("SELECT 1", {}, Exception(leaky)), guest=True
        )

        assert response.status_code == 500
        payload = json.loads(response.data)
        assert payload["error"] == str(GENERIC_ERROR_MESSAGE)
        for secret in ("analytics-prod.internal", "10.0.4.17", "5432"):
            assert secret not in response.get_data(as_text=True)

    def test_operational_error_message_is_kept_for_regular_users(self, app):
        """The redaction above is guest-only; an operator still needs the detail."""
        response = self._run(
            app, OperationalError("SELECT 1", {}, Exception("Connection refused"))
        )

        assert response.status_code == 500
        assert "Connection refused" in json.loads(response.data)["error"]


class TestShowUnexpectedException:
    def _build_app_with_handlers(self) -> Flask:
        # A fresh, minimal Flask app per test: `set_app_error_handlers` can
        # only register handlers before the app has served its first
        # request, so it can't share the module-scoped `app` fixture across
        # tests in this class.
        test_app = Flask(__name__)
        test_app.config["DEBUG"] = False
        Babel(test_app)
        set_app_error_handlers(test_app)

        @test_app.route("/ssh-tunnel-error")
        def ssh_tunnel_error_view() -> FlaskResponse:
            raise sshtunnel.BaseSSHTunnelForwarderError(
                "Could not establish session to SSH gateway"
            )

        @test_app.route("/generic-error")
        def generic_error_view() -> FlaskResponse:
            raise ValueError("boom")

        return test_app

    def test_ssh_tunnel_error_returns_structured_400(
        self, caplog: pytest.LogCaptureFixture
    ):
        client = self._build_app_with_handlers().test_client()

        with caplog.at_level(logging.WARNING):
            response = client.get("/ssh-tunnel-error")

        assert response.status_code == 400
        payload = json.loads(response.data)
        assert (
            payload["errors"][0]["error_type"]
            == SupersetErrorType.CONNECTION_HOST_DOWN_ERROR.value
        )
        assert not any(record.levelno >= logging.ERROR for record in caplog.records)

    def test_generic_exception_still_returns_original_500_shape(
        self, caplog: pytest.LogCaptureFixture
    ):
        client = self._build_app_with_handlers().test_client()

        with caplog.at_level(logging.WARNING):
            response = client.get("/generic-error")

        assert response.status_code == 500
        payload = json.loads(response.data)
        assert (
            payload["errors"][0]["error_type"]
            == SupersetErrorType.GENERIC_BACKEND_ERROR.value
        )
        assert any(record.levelno >= logging.ERROR for record in caplog.records)


class TestShowSupersetException:
    def _build_app_with_handlers(self) -> Flask:
        # A fresh, minimal Flask app per test: `set_app_error_handlers` can
        # only register handlers before the app has served its first
        # request, so it can't share the module-scoped `app` fixture across
        # tests in this class.
        test_app = Flask(__name__)
        test_app.config["DEBUG"] = False
        Babel(test_app)
        set_app_error_handlers(test_app)

        @test_app.route("/query-validation-error")
        def query_validation_error_view() -> FlaskResponse:
            raise QueryObjectValidationError("list object has no element 0")

        @test_app.route("/generic-superset-exception")
        def generic_superset_exception_view() -> FlaskResponse:
            raise SupersetException("boom")

        return test_app

    def test_4xx_superset_exception_returns_its_status_and_logs_at_warning(
        self, caplog: pytest.LogCaptureFixture
    ):
        client = self._build_app_with_handlers().test_client()

        with caplog.at_level(logging.WARNING):
            response = client.get("/query-validation-error")

        assert response.status_code == 400
        payload = json.loads(response.data)
        assert payload["errors"][0]["message"] == "list object has no element 0"
        assert not any(record.levelno >= logging.ERROR for record in caplog.records)
        assert any(
            record.levelno == logging.WARNING
            and record.message == "list object has no element 0"
            for record in caplog.records
        )

    def test_5xx_superset_exception_still_returns_500_and_logs_at_error(
        self, caplog: pytest.LogCaptureFixture
    ):
        client = self._build_app_with_handlers().test_client()

        with caplog.at_level(logging.WARNING):
            response = client.get("/generic-superset-exception")

        assert response.status_code == 500
        payload = json.loads(response.data)
        assert payload["errors"][0]["message"] == "boom"
        assert any(record.levelno >= logging.ERROR for record in caplog.records)

    def test_html_accept_serves_branded_error_page_not_raw_json(self):
        client = self._build_app_with_handlers().test_client()

        with patch(
            "superset.views.error_handling.send_file",
            return_value=Response("<html>500</html>", mimetype="text/html"),
        ) as mock_send_file:
            response = client.get(
                "/generic-superset-exception", headers={"Accept": "text/html"}
            )

        assert response.status_code == 500
        assert response.content_type.startswith("text/html")
        mock_send_file.assert_called_once()


class TestShowCommandErrors:
    def _build_app_with_handlers(self) -> Flask:
        test_app = Flask(__name__)
        test_app.config["DEBUG"] = False
        Babel(test_app)
        set_app_error_handlers(test_app)

        @test_app.route("/invalid")
        def invalid_view() -> FlaskResponse:
            raise CommandInvalidError("bad bundle")

        @test_app.route("/failed")
        def failed_view() -> FlaskResponse:
            raise UpdateFailedError()

        return test_app

    @pytest.mark.parametrize("accept", ["text/html", "*/*"])
    def test_4xx_command_error_keeps_status_and_json_for_html_accept(self, accept: str):
        client = self._build_app_with_handlers().test_client()

        with patch("superset.views.error_handling.send_file") as mock_send_file:
            response = client.get("/invalid", headers={"Accept": accept})

        assert response.status_code == 422
        assert response.content_type.startswith("application/json")
        mock_send_file.assert_not_called()

    def test_5xx_command_error_serves_branded_page_for_html_accept(self):
        client = self._build_app_with_handlers().test_client()

        with patch(
            "superset.views.error_handling.send_file",
            return_value=Response("<html>500</html>", mimetype="text/html"),
        ) as mock_send_file:
            response = client.get("/failed", headers={"Accept": "text/html"})

        assert response.status_code == 500
        assert response.content_type.startswith("text/html")
        mock_send_file.assert_called_once()

    def test_5xx_command_error_returns_json_for_json_accept(self):
        client = self._build_app_with_handlers().test_client()

        response = client.get("/failed", headers={"Accept": "application/json"})

        assert response.status_code == 500
        assert response.content_type.startswith("application/json")


class TestShowUnexpectedExceptionTestConnectionLogging:
    """
    Expected test-connection failures log at DEBUG; the unexpected catch-all
    keeps its WARNING and traceback.
    """

    @staticmethod
    def _errors() -> list[SupersetError]:
        return [
            SupersetError(
                message="boom",
                error_type=SupersetErrorType.GENERIC_DB_ENGINE_ERROR,
                level=ErrorLevel.ERROR,
            )
        ]

    @staticmethod
    def _run(error: Exception, caplog: pytest.LogCaptureFixture) -> list[Any]:
        test_app = Flask(__name__)
        test_app.config["DEBUG"] = False
        Babel(test_app)
        set_app_error_handlers(test_app)

        @test_app.route("/err")
        def err_view() -> FlaskResponse:
            raise error

        with caplog.at_level(logging.DEBUG, logger="superset.views.error_handling"):
            test_app.test_client().get("/err")
        return [r for r in caplog.records if r.name == "superset.views.error_handling"]

    def test_failed_error_logs_at_debug(self, caplog: pytest.LogCaptureFixture) -> None:
        records = self._run(DatabaseTestConnectionFailedError(self._errors()), caplog)
        assert records
        assert all(r.levelno == logging.DEBUG for r in records)

    def test_unexpected_error_keeps_warning_with_traceback(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        try:
            raise DatabaseTestConnectionUnexpectedError(self._errors())
        except DatabaseTestConnectionUnexpectedError as ex:
            records = self._run(ex, caplog)
        assert any(
            r.levelno == logging.WARNING and r.exc_info is not None for r in records
        )


class TestShowHttpException:
    """
    Client-side HTTP errors are not server faults and must not log tracebacks.
    """

    def _build_app_with_handlers(self, error: HTTPException) -> Flask:
        test_app = Flask(__name__)
        test_app.config["DEBUG"] = False
        Babel(test_app)
        set_app_error_handlers(test_app)

        @test_app.route("/http-error")
        def http_error_view() -> FlaskResponse:
            raise error

        return test_app

    @staticmethod
    def _handler_records(
        caplog: pytest.LogCaptureFixture,
    ) -> list[logging.LogRecord]:
        return [
            record
            for record in caplog.records
            if record.name == "superset.views.error_handling"
        ]

    @pytest.mark.parametrize("path", ["/no-matching-route", "/missing%0D%0Aforged"])
    def test_routing_404_logs_no_warning_and_no_traceback(
        self, path: str, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Routing 404 logs one DEBUG line without a traceback."""
        client = self._build_app_with_handlers(NotFound()).test_client()

        with caplog.at_level(logging.DEBUG, logger="superset.views.error_handling"):
            response = client.get(path)

        assert response.status_code == 404
        records = self._handler_records(caplog)
        assert len(records) == 1
        assert records[0].levelno == logging.DEBUG
        assert records[0].exc_info is None
        assert repr(response.request.path) in records[0].getMessage()
        assert "\n" not in records[0].getMessage()
        assert "\r" not in records[0].getMessage()

    def test_in_view_404_logs_a_warning_with_path_and_no_traceback(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        """A 404 raised inside a matched view stays at WARNING with the path."""
        test_app = self._build_app_with_handlers(NotFound())

        @test_app.route("/view-not-found")
        def not_found_view() -> FlaskResponse:
            """Abort with a 404 from inside a matched route."""
            return abort(404)

        client = test_app.test_client()
        with caplog.at_level(logging.DEBUG, logger="superset.views.error_handling"):
            response = client.get("/view-not-found")

        assert response.status_code == 404
        records = self._handler_records(caplog)
        assert len(records) == 1
        assert records[0].levelno == logging.WARNING
        assert records[0].exc_info is None
        assert repr("/view-not-found") in records[0].getMessage()

    @pytest.mark.parametrize(
        "error",
        [BadRequest(), Unauthorized(), Forbidden(), BadRequest("invalid\r\nforged")],
    )
    def test_other_4xx_log_a_warning_without_traceback(
        self, error: HTTPException, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Other client errors log one escaped WARNING line without a traceback."""
        client = self._build_app_with_handlers(error).test_client()

        with caplog.at_level(logging.DEBUG, logger="superset.views.error_handling"):
            response = client.get("/http-error")

        assert response.status_code == error.code
        records = self._handler_records(caplog)
        assert len(records) == 1
        assert records[0].levelno == logging.WARNING
        assert records[0].exc_info is None
        assert repr(str(error)) in records[0].getMessage()
        assert repr("/http-error") in records[0].getMessage()
        assert "\n" not in records[0].getMessage()
        assert "\r" not in records[0].getMessage()

    @pytest.mark.parametrize(
        "error", [BadGateway(), ServiceUnavailable(), GatewayTimeout()]
    )
    def test_5xx_still_logs_a_warning_with_traceback(
        self, error: HTTPException, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Server HTTP errors retain WARNING logging with a traceback."""
        client = self._build_app_with_handlers(error).test_client()

        with caplog.at_level(logging.WARNING, logger="superset.views.error_handling"):
            response = client.get("/http-error")

        assert response.status_code == error.code
        records = self._handler_records(caplog)
        assert len(records) == 1
        assert records[0].levelno >= logging.WARNING
        assert records[0].exc_info is not None
        assert records[0].exc_info[1] is error

    def test_internal_server_error_still_logs_with_traceback(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        """The dedicated 500 handler retains traceback logging."""
        # InternalServerError is routed to the 500 handler, which must keep
        # logging the traceback.
        client = self._build_app_with_handlers(InternalServerError()).test_client()

        with caplog.at_level(logging.WARNING, logger="superset.views.error_handling"):
            response = client.get("/http-error")

        assert response.status_code == 500
        assert any(
            record.levelno >= logging.WARNING and record.exc_info is not None
            for record in self._handler_records(caplog)
        )

    def test_404_html_request_still_serves_the_branded_page(self) -> None:
        """HTML requests for missing routes receive the branded 404 page."""
        client = self._build_app_with_handlers(NotFound()).test_client()

        with patch(
            "superset.views.error_handling.send_file",
            return_value=Response("<html>404</html>", mimetype="text/html"),
        ) as mock_send_file:
            response = client.get("/no-matching-route", headers={"Accept": "text/html"})

        assert response.status_code == 404
        assert response.get_data(as_text=True) == "<html>404</html>"
        mock_send_file.assert_called_once()
        assert str(mock_send_file.call_args.args[0]).endswith("static/assets/404.html")

    def test_404_html_request_falls_back_to_json_when_page_is_missing(
        self,
    ) -> None:
        """Missing branded pages fall back to a JSON 404 response."""
        client = self._build_app_with_handlers(NotFound()).test_client()

        with patch(
            "superset.views.error_handling.send_file",
            side_effect=FileNotFoundError,
        ):
            response = client.get("/no-matching-route", headers={"Accept": "text/html"})

        assert response.status_code == 404
        assert response.get_json()["errors"][0]["error_type"] == (
            SupersetErrorType.GENERIC_BACKEND_ERROR.value
        )

    @pytest.mark.parametrize(
        "error, path",
        [
            (NotFound(), "/no-matching-route"),
            (Forbidden(), "/http-error"),
            (GatewayTimeout(), "/http-error"),
        ],
    )
    def test_json_response_body_is_unchanged(
        self, error: HTTPException, path: str
    ) -> None:
        """HTTP errors preserve their JSON response body and status."""
        client = self._build_app_with_handlers(error).test_client()

        with patch(
            "superset.security.SupersetSecurityManager.is_guest_user",
            return_value=False,
        ):
            response = client.get(path, headers={"Accept": "application/json"})

        assert response.status_code == error.code
        errors = response.get_json()["errors"]
        assert len(errors) == 1
        assert errors[0]["message"] == str(error)
        assert errors[0]["error_type"] == SupersetErrorType.GENERIC_BACKEND_ERROR.value
        assert errors[0]["level"] == ErrorLevel.ERROR.value
        # The request path is logged for 404s but must never reach the body.
        assert path not in response.get_data(as_text=True)


class TestGuestErrorSanitization:
    def _response_payload(
        self,
        error_details: str | list[SupersetError],
        status: int,
        app: Flask,
    ) -> dict[str, Any]:
        with (
            app.test_request_context(),
            patch(
                "superset.security.SupersetSecurityManager.is_guest_user",
                return_value=True,
            ),
        ):
            response = cast(Response, json_error_response(error_details, status=status))
        return json.loads(response.data)

    def test_db_error_is_replaced_for_guest_users(self, app):
        payload = self._response_payload(
            [
                SupersetError(
                    message="Table mydb.myschema.mytable was not found",
                    error_type=SupersetErrorType.TABLE_DOES_NOT_EXIST_ERROR,
                    level=ErrorLevel.ERROR,
                    extra={"engine_name": "BigQuery"},
                )
            ],
            500,
            app,
        )

        assert payload["errors"][0]["message"] == str(GENERIC_ERROR_MESSAGE)
        assert (
            payload["errors"][0]["error_type"]
            == SupersetErrorType.GENERIC_BACKEND_ERROR.value
        )
        assert "engine_name" not in payload["errors"][0]["extra"]

    def test_bare_string_error_is_replaced_for_guest_users(self, app):
        payload = self._response_payload(
            "relation mydb.mytable does not exist", 422, app
        )

        assert payload["error"] == str(GENERIC_ERROR_MESSAGE)

    def test_access_denial_reads_as_a_denial_for_guest_users(self, app: Flask) -> None:
        payload = self._response_payload("Forbidden", 403, app)

        assert payload["error"] == str(GENERIC_ACCESS_MESSAGE)

    def test_not_found_is_replaced_for_guest_users(self, app: Flask) -> None:
        """
        A 404 message is no safer than any other: `warm_up_cache` reports a
        missing table as "Table %(table)s wasn't found in the database %(db)s".
        """
        payload = self._response_payload(
            "Table my_table wasn't found in the database my_db", 404, app
        )

        assert payload["error"] == str(GENERIC_ERROR_MESSAGE)


class TestErrorHandlerNeverTurnsErrorsInto500s:
    """
    The guest-user check runs *inside* the HTTP error handler, which has no
    handler of its own. If resolving the principal raises -- as some Flask-Login
    user loaders do (e.g. a JWT request loader that raises when a request carries
    no valid credential) -- Flask discards the intended status and returns a bare
    500. The check must therefore swallow that failure and keep the real status.
    Swallowing it is a deliberate availability-over-confidentiality trade-off: an
    anonymous request (no guest token) keeps its status and message here, while a
    request that carries a token is still redacted (covered in
    ``test_error_sanitization``).
    """

    def _build_app_with_handlers(self) -> Flask:
        # A fresh, minimal Flask app per test: `set_app_error_handlers` can only
        # register handlers before the app has served its first request.
        test_app = Flask(__name__)
        test_app.config["DEBUG"] = False
        Babel(test_app)
        set_app_error_handlers(test_app)

        @test_app.route("/gateway-timeout")
        def gateway_timeout_view() -> FlaskResponse:
            raise GatewayTimeout("upstream took too long")

        return test_app

    def test_gateway_timeout_keeps_its_status_when_principal_cannot_be_resolved(
        self,
    ) -> None:
        client = self._build_app_with_handlers().test_client()

        with patch(
            "superset.security.SupersetSecurityManager.is_guest_user",
            side_effect=RuntimeError("no valid credential on request"),
        ):
            response = client.get("/gateway-timeout")

        # Without the guard the raising loader propagates out of the handler and
        # Flask rewrites this to a bare 500.
        assert response.status_code == 504

    def test_direct_json_error_response_keeps_its_status(self, app: Flask) -> None:
        with (
            app.test_request_context(),
            patch(
                "superset.security.SupersetSecurityManager.is_guest_user",
                side_effect=RuntimeError("no valid credential on request"),
            ),
        ):
            response = cast(
                Response,
                json_error_response("upstream took too long", status=504),
            )

        assert response.status_code == 504
        assert json.loads(response.data)["error"] == "upstream took too long"

    @pytest.mark.parametrize(
        "send_file_error",
        [FileNotFoundError, PermissionError, NotADirectoryError, IsADirectoryError],
    )
    def test_unexpected_exception_returns_json_body_when_500_html_is_unreadable(
        self, send_file_error: type[OSError]
    ) -> None:
        """
        The last-resort ``show_unexpected_exception`` handler serves ``500.html``
        for HTML clients, but that webpack artifact is absent in API-only/unbuilt
        deployments and may be unreadable. It must fall back to a SIP-40 JSON body
        rather than let ``send_file`` raise and collapse the response to a bare
        500 with no body.
        """
        test_app = self._build_app_with_handlers()

        @test_app.route("/boom")
        def boom() -> FlaskResponse:
            raise RuntimeError("something unexpected")

        client = test_app.test_client()
        with patch(
            "superset.views.error_handling.send_file",
            side_effect=send_file_error,
        ):
            response = client.get("/boom", headers={"Accept": "text/html"})

        assert response.status_code == 500
        payload = json.loads(response.data)
        assert (
            payload["errors"][0]["error_type"]
            == SupersetErrorType.GENERIC_BACKEND_ERROR.value
        )


def _oauth2_redirect_error() -> OAuth2RedirectError:
    return OAuth2RedirectError(
        "https://example.com/oauth2/authorize",
        "tab-id",
        "https://superset.example.com/api/v1/database/oauth2/",
    )


def _generic_superset_error() -> SupersetErrorException:
    return SupersetErrorException(
        SupersetError(
            message="datasource denied",
            error_type=SupersetErrorType.GENERIC_BACKEND_ERROR,
            level=ErrorLevel.ERROR,
        )
    )


def _logged_by_error_handling(
    caplog: pytest.LogCaptureFixture,
) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == "superset.views.error_handling"]


class TestSupersetErrorExceptionLogging:
    """
    An ``OAuth2RedirectError`` is normal control flow (it makes the frontend open
    the consent tab), so it must not log a WARNING with a traceback. Every other
    ``SupersetErrorException`` keeps its WARNING with a traceback.
    """

    def _build_app_with_handlers(self) -> Flask:
        test_app = Flask(__name__)
        test_app.config["DEBUG"] = False
        Babel(test_app)
        set_app_error_handlers(test_app)

        @test_app.route("/oauth2-redirect")
        def oauth2_redirect_view() -> FlaskResponse:
            raise _oauth2_redirect_error()

        @test_app.route("/oauth2-token-refresh")
        def oauth2_token_refresh_view() -> FlaskResponse:
            raise OAuth2TokenRefreshError()

        @test_app.route("/superset-error")
        def superset_error_view() -> FlaskResponse:
            raise _generic_superset_error()

        return test_app

    def test_app_handler_does_not_warn_for_oauth2_redirect(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        client = self._build_app_with_handlers().test_client()

        with caplog.at_level(logging.DEBUG):
            response = client.get("/oauth2-redirect")

        assert response.status_code == 403
        error = json.loads(response.data)["errors"][0]
        assert error["error_type"] == SupersetErrorType.OAUTH2_REDIRECT.value
        assert error["extra"] == {
            "url": "https://example.com/oauth2/authorize",
            "tab_id": "tab-id",
            "redirect_uri": "https://superset.example.com/api/v1/database/oauth2/",
        }
        records = _logged_by_error_handling(caplog)
        assert not any(r.levelno >= logging.INFO for r in records)
        assert not any(r.exc_info for r in records)

    def test_app_handler_does_not_warn_for_oauth2_token_refresh(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        client = self._build_app_with_handlers().test_client()

        with caplog.at_level(logging.DEBUG):
            response = client.get("/oauth2-token-refresh")

        assert response.status_code == 403
        assert (
            json.loads(response.data)["errors"][0]["error_type"]
            == SupersetErrorType.OAUTH2_REDIRECT.value
        )
        records = _logged_by_error_handling(caplog)
        assert not any(r.levelno >= logging.INFO for r in records)
        assert not any(r.exc_info for r in records)

    def test_app_handler_still_warns_with_traceback_for_other_errors(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        client = self._build_app_with_handlers().test_client()

        with caplog.at_level(logging.WARNING):
            response = client.get("/superset-error")

        assert response.status_code == 500
        assert any(
            r.levelno == logging.WARNING and r.exc_info
            for r in _logged_by_error_handling(caplog)
        )

    def test_handle_api_exception_does_not_warn_for_oauth2_redirect(
        self, app, caplog: pytest.LogCaptureFixture
    ) -> None:
        @handle_api_exception
        def view(self: object) -> FlaskResponse:
            raise _oauth2_redirect_error()

        with app.test_request_context():
            with caplog.at_level(logging.DEBUG):
                response = cast(Response, view(self=object()))

        assert response.status_code == 403
        error = json.loads(response.data)["errors"][0]
        assert error["error_type"] == SupersetErrorType.OAUTH2_REDIRECT.value
        assert error["extra"]["url"] == "https://example.com/oauth2/authorize"
        records = _logged_by_error_handling(caplog)
        assert not any(r.levelno >= logging.INFO for r in records)
        assert not any(r.exc_info for r in records)

    def test_handle_api_exception_does_not_warn_for_oauth2_token_refresh(
        self, app: Flask, caplog: pytest.LogCaptureFixture
    ) -> None:
        """A refresh re-authentication marker is also a redirect, not a failure."""

        @handle_api_exception
        def view(self: object) -> FlaskResponse:
            raise OAuth2TokenRefreshError()

        with app.test_request_context(), caplog.at_level(logging.DEBUG):
            response = cast(Response, view(self=object()))

        assert response.status_code == 403
        assert json.loads(response.data)["errors"][0]["error_type"] == (
            SupersetErrorType.OAUTH2_REDIRECT.value
        )
        records = _logged_by_error_handling(caplog)
        assert any(r.levelno == logging.DEBUG for r in records)
        assert not any(r.levelno >= logging.INFO or r.exc_info for r in records)

    @pytest.mark.parametrize("api_handler", [False, True])
    @pytest.mark.parametrize(
        "error",
        [
            SupersetDMLNotAllowedException(),
            SupersetParseError("SELECT FROM"),
            OAuth2Error("Token refresh failed"),
        ],
        ids=["dml-not-allowed", "sql-parse", "failed-token-refresh"],
    )
    def test_real_errors_keep_warning_traceback(
        self,
        caplog: pytest.LogCaptureFixture,
        api_handler: bool,
        error: SupersetErrorException,
    ) -> None:
        """Real failures retain diagnostic tracebacks through either HTTP handler."""
        test_app = Flask(__name__)
        Babel(test_app)
        set_app_error_handlers(test_app)

        def view(self: object = None) -> FlaskResponse:
            raise error

        handler = handle_api_exception(view) if api_handler else view
        test_app.add_url_rule("/failure", view_func=lambda: handler(self=None))
        with caplog.at_level(logging.DEBUG):
            response = test_app.test_client().get("/failure")

        assert response.status_code == error.status
        assert json.loads(response.data)["errors"][0]["error_type"] == (
            error.error.error_type.value
        )
        assert any(
            r.levelno == logging.WARNING and r.exc_info
            for r in _logged_by_error_handling(caplog)
        )

    @pytest.mark.parametrize("api_handler", [False, True])
    def test_serialized_oauth2_redirect_does_not_warn(
        self, caplog: pytest.LogCaptureFixture, api_handler: bool
    ) -> None:
        """SQL Lab reconstructs its OAuth2 redirect as an aggregate exception."""
        test_app = Flask(__name__)
        Babel(test_app)
        set_app_error_handlers(test_app)

        def view(self: object = None) -> FlaskResponse:
            raise SupersetErrorsException([_oauth2_redirect_error().error], status=400)

        handler = handle_api_exception(view) if api_handler else view
        test_app.add_url_rule(
            "/serialized-oauth2", view_func=lambda: handler(self=None)
        )
        with caplog.at_level(logging.DEBUG):
            response = test_app.test_client().get("/serialized-oauth2")

        assert response.status_code == 400
        assert json.loads(response.data)["errors"][0]["extra"] == (
            _oauth2_redirect_error().error.extra
        )
        records = _logged_by_error_handling(caplog)
        assert any(r.levelno == logging.DEBUG for r in records)
        assert not any(r.levelno >= logging.INFO or r.exc_info for r in records)

    @pytest.mark.parametrize("api_handler", [False, True])
    @pytest.mark.parametrize(
        "errors",
        [
            [],
            [_generic_superset_error().error],
            [_oauth2_redirect_error().error, _generic_superset_error().error],
        ],
    )
    def test_other_aggregates_still_warn(
        self,
        caplog: pytest.LogCaptureFixture,
        api_handler: bool,
        errors: list[SupersetError],
    ) -> None:
        """Empty, generic, and mixed aggregates must not hide real failures."""
        test_app = Flask(__name__)
        Babel(test_app)
        set_app_error_handlers(test_app)

        def view(self: object = None) -> FlaskResponse:
            raise SupersetErrorsException(errors)

        handler = handle_api_exception(view) if api_handler else view
        test_app.add_url_rule("/aggregate", view_func=lambda: handler(self=None))
        with caplog.at_level(logging.DEBUG):
            response = test_app.test_client().get("/aggregate")

        assert response.status_code == 500
        assert any(
            r.levelno == logging.WARNING and r.exc_info
            for r in _logged_by_error_handling(caplog)
        )

    def test_handle_api_exception_still_warns_with_traceback_for_other_errors(
        self, app, caplog: pytest.LogCaptureFixture
    ) -> None:
        @handle_api_exception
        def view(self: object) -> FlaskResponse:
            raise _generic_superset_error()

        with app.test_request_context():
            with caplog.at_level(logging.WARNING):
                response = cast(Response, view(self=object()))

        assert response.status_code == 500
        assert any(
            r.levelno == logging.WARNING and r.exc_info
            for r in _logged_by_error_handling(caplog)
        )


class TestRefreshCsrfToken:
    """
    An expired CSRF token has to be recoverable by the client.
    """

    RAW_TOKEN = "a" * 40

    def _build_app_with_handlers(self) -> Flask:
        test_app = Flask(__name__)
        test_app.config["DEBUG"] = False
        test_app.config["SECRET_KEY"] = "not-a-secret"  # noqa: S105
        test_app.config["WTF_CSRF_TIME_LIMIT"] = 5
        Babel(test_app)
        CSRFProtect(test_app)
        set_app_error_handlers(test_app)

        @test_app.route("/api/v1/dataset/1", methods=["PUT"])
        def save_dataset() -> FlaskResponse:
            return {"result": "saved"}

        return test_app

    def _put_with_expired_token(self, test_app: Flask, **kwargs: Any) -> Response:
        client = test_app.test_client()
        with freeze_time("2026-01-01 00:00:00"):
            with test_app.test_request_context():
                session["csrf_token"] = self.RAW_TOKEN
                token = generate_csrf()
            with client.session_transaction() as sess:
                sess["csrf_token"] = self.RAW_TOKEN

        with freeze_time("2026-01-01 00:01:00"):
            return cast(
                Response,
                client.put(
                    "/api/v1/dataset/1", headers={"X-CSRFToken": token}, **kwargs
                ),
            )

    def test_expired_token_on_json_request_reports_a_csrf_error_type(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        test_app = self._build_app_with_handlers()

        with caplog.at_level(logging.WARNING):
            response = self._put_with_expired_token(
                test_app, json={"description": "edited"}
            )

        assert response.status_code == 400
        payload = json.loads(response.data)
        error = payload["errors"][0]
        assert error["error_type"] == SupersetErrorType.CSRF_ERROR.value
        assert "expired" in error["message"]
        # Issue 1011 ("unexpected error") would be actively misleading here.
        assert not (error.get("extra") or {}).get("issue_codes")

    def test_expired_token_on_html_request_still_redirects_to_login(self) -> None:
        """
        The redirect added in #14675 is what a browser navigation needs; only
        the JSON branch changed.

        `redirect_to_login` is patched rather than followed: it resolves the
        Flask-AppBuilder login endpoint, which the minimal app in
        `_build_app_with_handlers` does not register.
        """
        test_app = self._build_app_with_handlers()

        with patch(
            "superset.views.error_handling.redirect_to_login",
            return_value=("redirected", 302),
        ) as redirect_mock:
            response = self._put_with_expired_token(
                test_app, data={"description": "edited"}
            )

        redirect_mock.assert_called_once()
        assert response.status_code == 302

    def test_csrf_error_type_survives_guest_sanitization(self, app: Flask) -> None:
        """
        Embedded dashboards are the likeliest pages to outlive their token, so
        redacting the type would leave the guest client unable to recover.
        """
        with (
            app.test_request_context(),
            patch(
                "superset.security.SupersetSecurityManager.is_guest_user",
                return_value=True,
            ),
        ):
            response = cast(
                Response,
                json_error_response(
                    [
                        SupersetError(
                            message="400 Bad Request: The CSRF token has expired.",
                            error_type=SupersetErrorType.CSRF_ERROR,
                            level=ErrorLevel.WARNING,
                        )
                    ],
                    status=400,
                ),
            )

        payload = json.loads(response.data)
        assert payload["errors"][0]["error_type"] == SupersetErrorType.CSRF_ERROR.value
        assert "expired" in payload["errors"][0]["message"]


def test_handle_metadata_db_error_hides_sql_and_rolls_back() -> None:
    """
    A metadata-database schema error is a generic 500 that never echoes the SQL,
    and the session is rolled back.
    """
    from unittest.mock import MagicMock

    from superset.views.error_handling import handle_metadata_db_error

    class Api:
        response_500 = staticmethod(lambda message: {"status": 500, "message": message})

        @handle_metadata_db_error
        def get(self) -> Any:
            raise ProgrammingError(
                "SELECT tables.new_col FROM tables", {"p": 1}, Exception("no column")
            )

        @handle_metadata_db_error
        def boom(self) -> Any:
            raise KeyError("unrelated")

    with patch("superset.db") as mock_db:
        mock_db.session = MagicMock()
        result = Api().get()
        mock_db.session.rollback.assert_called_once()

    assert result == {"status": 500, "message": "Fatal error"}
    assert "SELECT" not in str(result)
    with pytest.raises(KeyError):
        Api().boom()
