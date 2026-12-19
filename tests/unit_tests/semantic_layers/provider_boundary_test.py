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

"""Trusted readiness and safe failure handling at real host entry points."""

import logging
from collections.abc import Callable
from functools import partial
from typing import Any, cast
from unittest.mock import MagicMock, patch
from uuid import UUID

import pytest
from flask.testing import FlaskClient
from pydantic import BaseModel
from pytest_mock import MockerFixture
from superset_core.semantic_layers import (
    SemanticBackendError,
    SemanticCredentialReadiness,
)
from superset_core.semantic_layers.errors import SemanticQueryRejectedError
from superset_core.semantic_layers.transport import (
    ProviderRequestError,
    ProviderRequestFailure,
    ProviderTransport,
)
from werkzeug.test import TestResponse

from superset.constants import PASSWORD_MASK
from superset.exceptions import QueryObjectValidationError
from superset.semantic_layers.exceptions import (
    execute_semantic_query,
    log_provider_failure,
    normalize_provider_request_errors,
    SemanticLayerExecutionError,
    SemanticLayerQueryRejectedError,
)
from superset.semantic_layers.masking import credential_readiness, mask_configuration
from superset.utils import json


class PreviewConfiguration(BaseModel):
    """Deliberately discard unknown fields like a real partial provider model."""

    account: str | None = None
    password: str | None = None


@pytest.mark.parametrize(
    "app", [{"FEATURE_FLAGS": {"SEMANTIC_LAYERS": True}}], indirect=True
)
@pytest.mark.parametrize("endpoint", ["structure", "preview", "runtime"])
@pytest.mark.parametrize(
    "failure", ["transport", "backend", "unknown", "unknown_debug"]
)
def test_provider_failure_logs_identify_target_without_credentials(
    client: FlaskClient,
    full_api_access: None,
    mocker: MockerFixture,
    caplog: pytest.LogCaptureFixture,
    endpoint: str,
    failure: str,
) -> None:
    """Use persisted identifiers, never submitted configuration or provider text."""
    layer_uuid: UUID = UUID("ed218dc4-8522-4e1c-a72e-d5b3693e9425")
    sentinel: str = "password=private-credential-sentinel"
    error: Exception = (
        ProviderRequestError(ProviderRequestFailure.TIMEOUT)
        if failure == "transport"
        else SemanticBackendError()
        if failure == "backend"
        else ConnectionError(sentinel)
    )
    error.__cause__ = ValueError(
        "https://private-provider.example/?token=private-token"
    )
    provider: MagicMock = MagicMock()
    provider.get_oauth2_config.return_value = None
    provider.configuration_class = PreviewConfiguration
    layer: MagicMock = MagicMock(
        uuid=layer_uuid, type="test", configuration=json.dumps({"password": sentinel})
    )
    view: MagicMock = MagicMock(id=17, semantic_layer_uuid=layer_uuid)
    view.implementation.get_dimensions.side_effect = error
    provider.get_runtime_schema.side_effect = error
    provider.get_configuration_schema.side_effect = [error, {"type": "object"}]
    mocker.patch.dict("superset.semantic_layers.api.registry", {"test": provider})
    mocker.patch(
        "superset.semantic_layers.api.SemanticLayerDAO.find_by_uuid", return_value=layer
    )
    session: MagicMock = mocker.patch("superset.semantic_layers.api.db.session")
    session.query.return_value.filter_by.return_value.first.return_value = view
    response: TestResponse
    with caplog.at_level(
        logging.ERROR if failure == "unknown" else logging.DEBUG,
        logger="superset.semantic_layers.exceptions",
    ):
        if endpoint == "structure":
            response = client.get("/api/v1/semantic_view/17/structure")
        elif endpoint == "runtime":
            response = client.post(
                f"/api/v1/semantic_layer/{layer_uuid}/schema/runtime"
            )
        else:
            response = client.post(
                "/api/v1/semantic_layer/schema/configuration",
                json={
                    "type": "test",
                    "configuration": {"password": sentinel},
                    "view_id": sentinel,
                    "layer_uuid": sentinel,
                },
            )
    assert (
        response.status_code
        == {"structure": 422, "runtime": 400, "preview": 200}[endpoint]
    )
    records: list[logging.LogRecord] = [
        record
        for record in caplog.records
        if record.name == "superset.semantic_layers.exceptions"
    ]
    assert len(records) == 1
    record: logging.LogRecord
    for record in records:
        assert f"view_id={17 if endpoint == 'structure' else None}" in record.message
        assert (
            f"layer_uuid={layer_uuid if endpoint != 'preview' else None}"
            in record.message
        )
        assert sentinel not in record.message
        assert "private-provider" not in record.message
        assert "private-token" not in record.message
        assert record.levelno == logging.ERROR
        assert record.exc_info is None
        assert "Traceback (exception text and source omitted):" in record.message
        api_operation: str = {
            "structure": "structure",
            "preview": "_enrich_configuration_schema",
            "runtime": "runtime_schema",
        }[endpoint]
        assert f"in {api_operation}" in record.message
        if failure == "transport":
            assert "failure=timeout" in record.message
    assert sentinel not in caplog.text
    assert "private-provider" not in caplog.text
    assert "private-token" not in caplog.text
    assert sentinel not in response.get_data(as_text=True)


@pytest.mark.parametrize(
    ("status", "expected"),
    [(401, "status=401"), (403, "status=403"), (True, ""), ("token=secret", "")],
)
def test_transport_failure_log_validates_status_before_logging(
    caplog: pytest.LogCaptureFixture, status: object, expected: str
) -> None:
    """Only an exact, valid HTTP status may become a diagnostic log field."""
    error: ProviderRequestError = ProviderRequestError(
        ProviderRequestFailure.HTTP_STATUS, status=403
    )
    vars(error)["status"] = status
    with caplog.at_level(logging.ERROR, logger="superset.semantic_layers.exceptions"):
        try:
            raise error
        except ProviderRequestError as caught:
            log_provider_failure("Provider request failed", caught)
    assert "failure=http_status" in caplog.text
    if expected:
        assert expected in caplog.text
    else:
        assert "status=" not in caplog.text
    assert "token=secret" not in caplog.text


@pytest.mark.parametrize("failure", ["linecache", "dict"])
def test_provider_failure_log_falls_back_when_diagnostics_raise(
    caplog: pytest.LogCaptureFixture, failure: str
) -> None:
    """A failed diagnostic cannot escape and expose its provider exception chain."""

    class RaisingDictProviderError(ProviderRequestError):
        """Model a provider exception with an unsafe attribute accessor."""

        def __getattribute__(self, name: str) -> Any:
            if name == "__dict__":
                raise RuntimeError("password=provider-secret")
            return super().__getattribute__(name)

    error: ProviderRequestError = (
        ProviderRequestError(ProviderRequestFailure.TIMEOUT)
        if failure == "linecache"
        else RaisingDictProviderError(ProviderRequestFailure.TIMEOUT)
    )
    error.__cause__ = ValueError("token=upstream-secret")
    with caplog.at_level(logging.ERROR, logger="superset.semantic_layers.exceptions"):
        try:
            raise error
        except ProviderRequestError as caught:
            if failure == "linecache":
                with patch(
                    "linecache.getline",
                    side_effect=RuntimeError("password=loader-secret"),
                ):
                    log_provider_failure("Provider request failed", caught)
            else:
                log_provider_failure("Provider request failed", caught)
    if failure == "dict":
        assert "Semantic provider failure diagnostics unavailable" in caplog.text
    else:
        assert "Provider request failed" in caplog.text
    assert "password=" not in caplog.text
    assert "token=upstream-secret" not in caplog.text


@pytest.mark.parametrize(
    "app", [{"FEATURE_FLAGS": {"SEMANTIC_LAYERS": True}}], indirect=True
)
@pytest.mark.parametrize("writer", [False, True])
@pytest.mark.parametrize("masked", [False, True])
def test_preview_readiness_uses_raw_input_not_client_assertion(
    client: FlaskClient,
    full_api_access: None,
    mocker: MockerFixture,
    writer: bool,
    masked: bool,
) -> None:
    """Normalize before dropped fields, without looking up saved credentials."""
    provider: MagicMock = MagicMock()
    provider.get_oauth2_config.return_value = None
    provider.configuration_class = PreviewConfiguration
    provider.get_configuration_schema.return_value = {"type": "object"}
    mocker.patch.dict("superset.semantic_layers.api.registry", {"test": provider})
    mocker.patch(
        "superset.semantic_layers.api.security_manager.can_access",
        side_effect=lambda permission, view: permission != "can_write" or writer,
    )
    lookup: MagicMock = mocker.patch(
        "superset.semantic_layers.api.SemanticLayerDAO.find_by_uuid"
    )
    response: TestResponse = client.post(
        "/api/v1/semantic_layer/schema/configuration",
        json={
            "type": "test",
            "readiness": "resolved",
            "configuration": {
                "account": "fixture",
                "password": "fixture-password",
                # Pydantic drops this unknown subtree; readiness must be computed first.
                "nested": [{"password": PASSWORD_MASK if masked else "fixture"}],
                "readiness": "resolved",
            },
        },
    )
    assert response.status_code == 200
    assert provider.get_configuration_schema.call_args.kwargs["readiness"] is (
        SemanticCredentialReadiness.RESOLVED
        if writer and not masked
        else SemanticCredentialReadiness.UNRESOLVED
    )
    lookup.assert_not_called()
    if not writer:
        assert provider.get_configuration_schema.call_args.args == (None,)


@pytest.mark.parametrize(
    "app", [{"FEATURE_FLAGS": {"SEMANTIC_LAYERS": True}}], indirect=True
)
@pytest.mark.parametrize("writer", [False, True])
@pytest.mark.parametrize("configuration", [{}, {"ignored": "fixture"}, None, [], False])
def test_preview_defaults_preserve_readiness_and_write_permission(
    client: FlaskClient,
    full_api_access: None,
    mocker: MockerFixture,
    writer: bool,
    configuration: object,
) -> None:
    """Only writers with an explicit object may discover default-only choices."""
    provider: MagicMock = MagicMock()
    provider.get_oauth2_config.return_value = None
    provider.configuration_class = PreviewConfiguration

    def configuration_schema(
        config: PreviewConfiguration | None,
        *,
        transport: ProviderTransport,
        readiness: SemanticCredentialReadiness,
    ) -> dict[str, Any]:
        """Expose choices only when the host supplies resolved parsed settings."""
        if readiness is SemanticCredentialReadiness.RESOLVED:
            assert config == PreviewConfiguration()
            return {"enum": ["orders"]}
        assert config is None
        return {"enum": []}

    provider.get_configuration_schema.side_effect = configuration_schema
    mocker.patch.dict("superset.semantic_layers.api.registry", {"test": provider})
    mocker.patch(
        "superset.semantic_layers.api.security_manager.can_access",
        side_effect=lambda permission, view: permission != "can_write" or writer,
    )
    lookup: MagicMock = mocker.patch(
        "superset.semantic_layers.api.SemanticLayerDAO.find_by_uuid"
    )
    response: TestResponse = client.post(
        "/api/v1/semantic_layer/schema/configuration",
        json={"type": "test", "configuration": configuration},
    )
    assert response.status_code == 200
    assert response.get_json()["result"]["enum"] == (
        ["orders"] if writer and isinstance(configuration, dict) else []
    )
    provider.get_configuration_schema.assert_called_once()
    assert provider.get_configuration_schema.call_args.kwargs["readiness"] is (
        SemanticCredentialReadiness.RESOLVED
        if writer and isinstance(configuration, dict)
        else SemanticCredentialReadiness.UNRESOLVED
    )
    lookup.assert_not_called()


@pytest.mark.parametrize(
    "app", [{"FEATURE_FLAGS": {"SEMANTIC_LAYERS": True}}], indirect=True
)
def test_configuration_fallback_is_explicitly_unresolved(
    client: FlaskClient,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """A failed enrichment retries only a static unresolved schema."""
    provider: MagicMock = MagicMock()
    provider.get_oauth2_config.return_value = None
    provider.configuration_class = PreviewConfiguration
    provider.get_configuration_schema.side_effect = [
        ValueError("fixture error"),
        {"type": "object"},
    ]
    mocker.patch.dict("superset.semantic_layers.api.registry", {"test": provider})
    response: TestResponse = client.post(
        "/api/v1/semantic_layer/schema/configuration",
        json={
            "type": "test",
            "configuration": {"account": "fixture"},
        },
    )
    assert response.status_code == 200
    assert provider.get_configuration_schema.call_args.args == (None,)
    assert (
        provider.get_configuration_schema.call_args.kwargs["readiness"]
        is SemanticCredentialReadiness.UNRESOLVED
    )


@pytest.mark.parametrize(
    "app", [{"FEATURE_FLAGS": {"SEMANTIC_LAYERS": True}}], indirect=True
)
@pytest.mark.parametrize("masked", [False, True])
def test_runtime_readiness_uses_saved_raw_configuration(
    client: FlaskClient,
    full_api_access: None,
    mocker: MockerFixture,
    masked: bool,
) -> None:
    """Client runtime data cannot override readiness of the saved connection."""
    layer: MagicMock = MagicMock(type="test")
    layer.configuration = json.dumps(
        {"password": PASSWORD_MASK if masked else "fixture"}
    )
    layer.implementation.configuration = PreviewConfiguration(account="fixture")
    provider: MagicMock = MagicMock()
    provider.get_oauth2_config.return_value = None
    provider.get_runtime_schema.return_value = {"type": "object"}
    mocker.patch(
        "superset.semantic_layers.api.SemanticLayerDAO.find_by_uuid", return_value=layer
    )
    mocker.patch.dict("superset.semantic_layers.api.registry", {"test": provider})
    response: TestResponse = client.post(
        "/api/v1/semantic_layer/00000000-0000-0000-0000-000000000001/schema/runtime",
        json={"readiness": "resolved", "runtime_data": {"readiness": "resolved"}},
    )
    assert response.status_code == 200
    layer.raise_for_access.assert_called_once()
    assert provider.get_runtime_schema.call_args.kwargs["readiness"] is (
        SemanticCredentialReadiness.UNRESOLVED
        if masked
        else SemanticCredentialReadiness.RESOLVED
    )


def test_masking_schema_is_explicitly_unresolved(mocker: MockerFixture) -> None:
    """Masking asks for a static schema with unresolved readiness."""
    provider: MagicMock = MagicMock()
    provider.get_oauth2_config.return_value = None
    provider.get_configuration_schema.return_value = {
        "properties": {"password": {"writeOnly": True}}
    }
    mocker.patch.dict("superset.semantic_layers.masking.registry", {"test": provider})
    assert mask_configuration("test", {"password": "fixture"}) == {
        "password": PASSWORD_MASK
    }
    assert (
        provider.get_configuration_schema.call_args.kwargs["readiness"]
        is SemanticCredentialReadiness.UNRESOLVED
    )


@pytest.mark.parametrize(
    "app", [{"FEATURE_FLAGS": {"SEMANTIC_LAYERS": True}}], indirect=True
)
@pytest.mark.parametrize("configuration", [{}, {"ignored": "fixture"}])
def test_default_configuration_can_load_runtime_choices(
    client: FlaskClient,
    full_api_access: None,
    mocker: MockerFixture,
    configuration: dict[str, str],
) -> None:
    """Equivalent default-only settings both permit runtime discovery."""
    layer: MagicMock = MagicMock(type="test", configuration=json.dumps(configuration))
    layer.implementation.configuration = PreviewConfiguration(**configuration)
    provider: MagicMock = MagicMock()
    provider.get_oauth2_config.return_value = None

    def runtime_schema(
        config: PreviewConfiguration,
        runtime_data: dict[str, Any] | None,
        *,
        transport: ProviderTransport,
        readiness: SemanticCredentialReadiness,
    ) -> dict[str, Any]:
        """Model a provider whose default configuration needs no credentials."""
        assert config == PreviewConfiguration()
        return {
            "type": "object",
            "properties": {
                "view": {
                    "enum": ["orders"]
                    if readiness is SemanticCredentialReadiness.RESOLVED
                    else []
                }
            },
        }

    provider.get_runtime_schema.side_effect = runtime_schema
    mocker.patch.dict("superset.semantic_layers.api.registry", {"test": provider})
    mocker.patch(
        "superset.semantic_layers.api.SemanticLayerDAO.find_by_uuid", return_value=layer
    )
    response: TestResponse = client.post(
        "/api/v1/semantic_layer/00000000-0000-0000-0000-000000000001/schema/runtime"
    )
    assert response.status_code == 200
    assert response.get_json()["result"]["properties"]["view"]["enum"] == ["orders"]
    layer.raise_for_access.assert_called_once()


@pytest.mark.parametrize("status", [401, 403, 502])
def test_transport_keeps_safe_text_and_suppresses_chain(
    app_context: None, status: int
) -> None:
    """Typed transport diagnostics survive without exporting an exception chain."""
    error: ProviderRequestError = ProviderRequestError(
        ProviderRequestFailure.HTTP_STATUS, status=status, provider="MetricFlow"
    )
    error.__cause__ = ValueError("private-cause")
    dispatcher: MagicMock = MagicMock(side_effect=error)
    captured: pytest.ExceptionInfo[QueryObjectValidationError]
    with pytest.raises(QueryObjectValidationError) as captured:
        execute_semantic_query(dispatcher)
    assert str(captured.value) == str(error)
    assert captured.value.__cause__ is None
    assert captured.value.__suppress_context__


@pytest.mark.parametrize("kind", ["backend", "refusal"])
def test_execution_does_not_log_sensitive_cause_or_context(
    app_context: None,
    caplog: pytest.LogCaptureFixture,
    kind: str,
) -> None:
    """Typed provider failures never log diagnostic chains, even at DEBUG."""
    error: Exception = {
        "backend": SemanticBackendError(),
        "refusal": SemanticQueryRejectedError("INVALID_QUERY"),
    }[kind]
    error.__cause__ = ValueError("private-cause")
    error.__context__ = ValueError("private-context")
    dispatcher: MagicMock = MagicMock(side_effect=error)
    captured: pytest.ExceptionInfo[
        SemanticLayerExecutionError | SemanticLayerQueryRejectedError
    ]
    with (
        caplog.at_level(logging.DEBUG, logger="superset.semantic_layers"),
        pytest.raises(
            (SemanticLayerExecutionError, SemanticLayerQueryRejectedError)
        ) as captured,
    ):
        execute_semantic_query(dispatcher)
    assert captured.value.status == (400 if kind == "refusal" else 500)
    assert captured.value.__cause__ is None
    assert captured.value.__suppress_context__
    assert "private-cause" not in caplog.text
    assert "private-context" not in caplog.text
    assert "private" not in str(captured.value.to_dict())
    assert all(record.exc_info is None for record in caplog.records)


@pytest.mark.parametrize("configuration", [None, [], "resolved", True])
def test_absent_or_non_object_configuration_is_unresolved(
    configuration: object,
) -> None:
    """Invalid raw configuration never attests resolved secrets."""
    assert credential_readiness(configuration) is SemanticCredentialReadiness.UNRESOLVED


@pytest.mark.parametrize("configuration", [{}, {"ignored": "fixture"}])
def test_default_configuration_has_no_unresolved_secrets(
    configuration: dict[str, str],
) -> None:
    """Required-field validation belongs to the provider, not secret readiness."""
    assert credential_readiness(configuration) is SemanticCredentialReadiness.RESOLVED


class OverriddenTransportError(ProviderRequestError):
    """Represent an extension overriding the exception's public formatter."""

    def __str__(self) -> str:
        return "private-subclass-text"


def _untrusted_transport_error(case: str) -> ProviderRequestError:
    """Construct malformed or modified SDK errors without bypassing the host."""
    error: ProviderRequestError = ProviderRequestError(
        ProviderRequestFailure.HTTP_STATUS, status=403, provider="MetricFlow"
    )
    if case == "status_text":
        error.status = cast(int, "private-response-body")
    elif case == "status_bool":
        error.status = True
    elif case == "status_range":
        error.status = 600
    elif case == "status_missing":
        error.status = None
    elif case == "failure":
        error.failure = cast(ProviderRequestFailure, "private-failure")
    elif case == "failure_string":
        error.failure = cast(ProviderRequestFailure, "http_status")
    elif case == "status_on_timeout":
        error.failure = ProviderRequestFailure.TIMEOUT
    elif case == "provider":
        error.provider = "https://private-endpoint/token"
    elif case == "subclass":
        error = OverriddenTransportError(
            ProviderRequestFailure.HTTP_STATUS, status=403, provider="MetricFlow"
        )
    error.__cause__ = ValueError("private-cause")
    return error


@pytest.mark.parametrize(
    "app", [{"FEATURE_FLAGS": {"SEMANTIC_LAYERS": True}}], indirect=True
)
@pytest.mark.parametrize("endpoint", ["query", "preparation", "structure", "runtime"])
@pytest.mark.parametrize(
    "case",
    [
        "status_text",
        "status_bool",
        "status_range",
        "status_missing",
        "failure",
        "failure_string",
        "status_on_timeout",
        "provider",
        "subclass",
    ],
)
def test_transport_errors_rebuilt_at_every_public_boundary(
    client: FlaskClient,
    full_api_access: None,
    mocker: MockerFixture,
    caplog: pytest.LogCaptureFixture,
    endpoint: str,
    case: str,
) -> None:
    """Neither mutable SDK fields nor a subclass formatter confer safe text."""
    error: ProviderRequestError = _untrusted_transport_error(case)
    valid: bool = case in {"provider", "subclass"}
    message: str
    with caplog.at_level(logging.DEBUG, logger="superset.semantic_layers"):
        if endpoint in {"query", "preparation"}:
            captured: pytest.ExceptionInfo[
                QueryObjectValidationError | SemanticLayerExecutionError
            ]
            invoke: Callable[[], object] = (
                normalize_provider_request_errors()(MagicMock(side_effect=error))
                if endpoint == "preparation"
                else partial(execute_semantic_query, MagicMock(side_effect=error))
            )
            with pytest.raises(
                (QueryObjectValidationError, SemanticLayerExecutionError)
            ) as captured:
                invoke()
            assert isinstance(captured.value, QueryObjectValidationError) == valid
            assert captured.value.__cause__ is None
            assert captured.value.__suppress_context__
            message = str(captured.value)
        else:
            provider: MagicMock = MagicMock()
            provider.get_oauth2_config.return_value = None
            layer: MagicMock = MagicMock(
                type="test", configuration='{"account":"fixture"}'
            )
            if endpoint == "structure":
                layer.implementation.get_dimensions.side_effect = error
                session: MagicMock = mocker.patch(
                    "superset.semantic_layers.api.db.session"
                )
                session.query.return_value.filter_by.return_value.first.return_value = (
                    layer
                )
                response: TestResponse = client.get("/api/v1/semantic_view/1/structure")
            else:
                provider.get_runtime_schema.side_effect = error
                mocker.patch.dict(
                    "superset.semantic_layers.api.registry", {"test": provider}
                )
                mocker.patch(
                    "superset.semantic_layers.api.SemanticLayerDAO.find_by_uuid",
                    return_value=layer,
                )
                response = client.post(
                    "/api/v1/semantic_layer/00000000-0000-0000-0000-000000000001/schema/runtime"
                )
            assert response.status_code == (
                (422 if endpoint == "structure" else 400) if valid else 500
            )
            message = response.get_data(as_text=True)
    sentinel: str
    for sentinel in (
        "private-response-body",
        "private-failure",
        "https://private-endpoint/token",
        "private-subclass-text",
        "private-cause",
    ):
        assert sentinel not in message
        assert sentinel not in caplog.text
    if valid:
        assert (
            "Provider" if case == "provider" else "MetricFlow"
        ) + " request failed with HTTP 403." in message


def test_unknown_fault_logs_safe_traceback_without_exception_text(
    app_context: None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Unknown faults remain diagnosable without changing their public response."""
    error: AttributeError = AttributeError("private-unknown-message")
    error.__cause__ = ValueError("private-original-cause")
    captured: pytest.ExceptionInfo[SemanticLayerExecutionError]
    with caplog.at_level(logging.DEBUG, logger="superset.semantic_layers.exceptions"):
        with pytest.raises(SemanticLayerExecutionError) as captured:
            execute_semantic_query(MagicMock(side_effect=error))
    records: list[logging.LogRecord] = [
        r for r in caplog.records if r.name == "superset.semantic_layers.exceptions"
    ]
    assert len(records) == 1
    assert records[0].levelno == logging.ERROR
    assert "error=AttributeError" in records[0].getMessage()
    assert "Traceback (exception text and source omitted):" in records[0].getMessage()
    assert "in _execute_mock_call" in records[0].getMessage()
    assert records[0].exc_info is None
    assert "private-original-cause" not in caplog.text
    assert "private-unknown-message" not in caplog.text
    assert "private" not in str(captured.value.to_dict())
    assert captured.value.status == 500


@pytest.mark.parametrize(
    "app", [{"FEATURE_FLAGS": {"SEMANTIC_LAYERS": True}}], indirect=True
)
@pytest.mark.parametrize("configuration", [{"account": 123}, ["fixture"], "fixture"])
def test_failed_partial_preview_downgrades_readiness(
    client: FlaskClient,
    full_api_access: None,
    mocker: MockerFixture,
    configuration: object,
) -> None:
    """Non-masked input that cannot form a partial config remains unresolved."""
    provider: MagicMock = MagicMock()
    provider.get_oauth2_config.return_value = None
    provider.configuration_class = PreviewConfiguration
    provider.get_configuration_schema.return_value = {"type": "object"}
    mocker.patch.dict("superset.semantic_layers.api.registry", {"test": provider})
    response: TestResponse = client.post(
        "/api/v1/semantic_layer/schema/configuration",
        json={"type": "test", "configuration": configuration},
    )
    assert response.status_code == 200
    assert provider.get_configuration_schema.call_args.args == (None,)
    assert (
        provider.get_configuration_schema.call_args.kwargs["readiness"]
        is SemanticCredentialReadiness.UNRESOLVED
    )


@pytest.mark.parametrize(
    "app", [{"FEATURE_FLAGS": {"SEMANTIC_LAYERS": True}}], indirect=True
)
@pytest.mark.parametrize("transport", [False, True])
def test_preview_typed_failure_does_not_log_chain(
    client: FlaskClient,
    full_api_access: None,
    mocker: MockerFixture,
    caplog: pytest.LogCaptureFixture,
    transport: bool,
) -> None:
    """Metadata fallback never logs typed diagnostics, even with DEBUG enabled."""
    error: Exception = (
        ProviderRequestError(ProviderRequestFailure.TIMEOUT)
        if transport
        else SemanticBackendError()
    )
    error.__cause__ = ValueError("private-provider-cause")
    provider: MagicMock = MagicMock()
    provider.get_oauth2_config.return_value = None
    provider.configuration_class = PreviewConfiguration
    provider.get_configuration_schema.side_effect = [error, {"type": "object"}]
    mocker.patch.dict("superset.semantic_layers.api.registry", {"test": provider})
    with caplog.at_level(logging.DEBUG, logger="superset.semantic_layers"):
        response: TestResponse = client.post(
            "/api/v1/semantic_layer/schema/configuration",
            json={"type": "test", "configuration": {"account": "fixture"}},
        )
    assert response.status_code == 200
    assert "private" not in response.get_data(as_text=True)
    assert "private-provider-cause" not in caplog.text
    assert provider.get_configuration_schema.call_count == 2
