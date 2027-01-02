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
"""Default-on audit events for extension routes and storage."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest
from flask import Flask, g, jsonify, request, Response
from flask_appbuilder.api import expose
from pytest_mock import MockerFixture

from superset.extensions.context import use_context
from superset.extensions.storage.ephemeral import EphemeralSetOptions, EphemeralState
from superset.extensions.storage.persistent import SharedPersistentStateAccessor
from superset.utils.log import AbstractEventLogger
from tests.unit_tests.extensions.storage.conftest import create_context

STORED_VALUE = "stored-value-marker"


class CapturingLogger(AbstractEventLogger):
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def log(self, user_id: Any, action: str, *args: Any, **kwargs: Any) -> None:
        self.events.append({"user_id": user_id, "action": action, **kwargs})


@pytest.fixture
def app() -> Flask:
    flask_app = Flask(__name__)
    flask_app.config["TESTING"] = True
    flask_app.config["EXTENSIONS_EPHEMERAL_STORAGE"] = {}
    flask_app.config["EXTENSIONS_PERSISTENT_STORAGE"] = {}
    flask_app.config["EXTENSIONS_AUDIT_LOG"] = {"enabled": True, "exclude": []}
    return flask_app


@pytest.fixture
def events(mocker: MockerFixture) -> list[dict[str, Any]]:
    capture = CapturingLogger()
    mocker.patch.dict("superset.extensions._event_logger", {"event_logger": capture})
    return capture.events


def _register_extension_api(mocker: MockerFixture) -> type[Any]:
    """Register a demo API through the `@api` decorator, as an extension."""
    import superset_core.rest_api.decorators as core_rest_api_module
    from superset_core.rest_api.api import RestApi

    from superset.core.api.core_api_injection import inject_rest_api_implementations

    mocker.patch("superset.extensions.appbuilder")
    mocker.patch("superset.core.api.core_api_injection.register_extension_resource")
    inject_rest_api_implementations()

    class DemoApi(RestApi):
        @expose("/echo", methods=("PUT",))
        def echo(self) -> Response:
            return jsonify(received=bool(request.json))

    with use_context(create_context("acme", "demo")):
        core_rest_api_module.api(id="demo", name="Demo")(DemoApi)
    return DemoApi


def test_extension_route_logs_one_event_without_the_body(
    app: Flask, mocker: MockerFixture, events: list[dict[str, Any]]
) -> None:
    api_class = _register_extension_api(mocker)
    # FAB still finds the route on the wrapped method.
    assert api_class.echo._urls == [("/echo", ("PUT",))]

    with app.test_request_context(
        "/extensions/acme/demo/echo", method="PUT", json={"value": STORED_VALUE}
    ):
        g.user = MagicMock(id=7)
        response = api_class().echo()

    assert response.status_code == 200
    assert len(events) == 1
    event = events[0]
    assert event["action"] == "extension.api.DemoApi.echo"
    assert event["user_id"] == 7
    [record] = event["records"]
    assert record["extension_id"] == "acme.demo"
    assert record["outcome"] == 200
    assert record["path"] == "/extensions/acme/demo/echo"
    assert STORED_VALUE not in repr(event)


def test_registering_twice_does_not_double_log(
    app: Flask, mocker: MockerFixture, events: list[dict[str, Any]]
) -> None:
    from superset.extensions.audit import audit_extension_routes

    api_class = _register_extension_api(mocker)
    audit_extension_routes(api_class, "acme.demo")

    with app.test_request_context("/x", method="PUT", json={"value": 1}):
        api_class().echo()

    assert len(events) == 1


def test_storage_set_get_delete_log_key_and_scope_never_value(
    app: Flask, mocker: MockerFixture, events: list[dict[str, Any]]
) -> None:
    mocker.patch("superset.extensions.storage.ephemeral.ExtensionEphemeralDAO")
    dao = mocker.patch("superset.extensions.storage.persistent.ExtensionStorageDAO")
    dao.get_decoded_value.return_value = STORED_VALUE

    with app.app_context(), use_context(create_context("acme", "demo")):
        g.user = MagicMock(id=7)
        EphemeralState.set("prefs", STORED_VALUE, EphemeralSetOptions(ttl=60))
        EphemeralState.get("prefs")
        EphemeralState.remove("prefs")
        assert SharedPersistentStateAccessor().get("shared-key") == STORED_VALUE

    assert [e["action"] for e in events] == [
        "extension.storage.ephemeral.set",
        "extension.storage.ephemeral.get",
        "extension.storage.ephemeral.delete",
        "extension.storage.persistent.get",
    ]
    records = [e["records"][0] for e in events]
    assert {r["extension_id"] for r in records} == {"acme.demo"}
    assert [(r["key"], r["scope"]) for r in records] == [
        ("prefs", "user"),
        ("prefs", "user"),
        ("prefs", "user"),
        ("shared-key", "shared"),
    ]
    assert all(r["outcome"] == "success" for r in records)
    assert STORED_VALUE not in repr(events)


def test_storage_failure_is_logged_and_reraised(
    app: Flask, mocker: MockerFixture, events: list[dict[str, Any]]
) -> None:
    dao = mocker.patch("superset.extensions.storage.ephemeral.ExtensionEphemeralDAO")
    dao.set.side_effect = ValueError("too big")

    with app.app_context(), use_context(create_context("acme", "demo")):
        g.user = MagicMock(id=7)
        with pytest.raises(ValueError, match="too big"):
            EphemeralState.set("prefs", STORED_VALUE, EphemeralSetOptions(ttl=60))

    [record] = events[0]["records"]
    assert record["outcome"] == "error"
    assert record["error_type"] == "ValueError"


@pytest.mark.parametrize(
    "config",
    [
        {"enabled": False},
        {"enabled": True, "exclude": ["acme.*"]},
        {"enabled": True, "exclude": ["extension.storage.ephemeral.*"]},
    ],
)
def test_disabled_or_excluded_logs_nothing(
    app: Flask,
    mocker: MockerFixture,
    events: list[dict[str, Any]],
    config: dict[str, Any],
) -> None:
    app.config["EXTENSIONS_AUDIT_LOG"] = config
    mocker.patch("superset.extensions.storage.ephemeral.ExtensionEphemeralDAO")

    with app.app_context(), use_context(create_context("acme", "demo")):
        g.user = MagicMock(id=7)
        EphemeralState.set("prefs", STORED_VALUE, EphemeralSetOptions(ttl=60))

    assert events == []


def test_exclude_only_matches_what_it_names(
    app: Flask, mocker: MockerFixture, events: list[dict[str, Any]]
) -> None:
    app.config["EXTENSIONS_AUDIT_LOG"] = {"exclude": ["other.*"]}
    mocker.patch("superset.extensions.storage.ephemeral.ExtensionEphemeralDAO")

    with app.app_context(), use_context(create_context("acme", "demo")):
        g.user = MagicMock(id=7)
        EphemeralState.remove("prefs")

    assert [e["action"] for e in events] == ["extension.storage.ephemeral.delete"]
