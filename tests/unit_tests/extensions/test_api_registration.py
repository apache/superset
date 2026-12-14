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
"""How the extensions APIs are registered and protected."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from unittest.mock import MagicMock

import pytest
from flask import g
from flask_appbuilder.security.sqla.models import User
from flask_jwt_extended import create_access_token
from pytest_mock import MockerFixture
from werkzeug.test import TestResponse

from superset import security_manager
from superset.extensions.context import use_context

BOOT_ON: dict[str, Any] = {"FEATURE_FLAGS": {"ENABLE_EXTENSIONS": True}}
BOOT_OFF: dict[str, Any] = {"FEATURE_FLAGS": {"ENABLE_EXTENSIONS": False}}

INFO: str = "/api/v1/extensions/_info"
STORAGE: str = "/api/v1/extensions/acme/demo/storage/persistent/key"


def _writer(app: Any, mocker: MockerFixture, auth: str) -> tuple[Any, dict[str, str]]:
    """A test client authenticated as user 1 through ``auth``: a login
    session cookie, a JWT bearer token or an API key."""
    user: User = User(
        id=1, username="writer", first_name="W", last_name="R", active=True
    )
    mocker.patch.object(security_manager, "is_item_public", return_value=False)
    mocker.patch.object(
        security_manager,
        "has_access",
        side_effect=lambda *_: getattr(g.get("user"), "id", None) == 1,
    )
    mocker.patch.object(security_manager, "get_user_by_id", return_value=user)
    client: Any = app.test_client()
    if auth == "session":
        # Flask-Login resolves the cookie through FAB's load_user, which
        # calls the patched get_user_by_id above.
        with client.session_transaction() as session:
            session["_user_id"] = str(user.id)
        return client, {}
    if auth == "jwt":
        with app.app_context():
            return client, {"Authorization": f"Bearer {create_access_token('1')}"}

    def validate(_key: str) -> User:
        # Mirrors the SQLA manager, which records the key's user on ``g``
        # for has_access as well as setting the current user.
        g.user = user
        g._api_key_user = user  # noqa: SLF001
        return user

    mocker.patch.object(security_manager, "validate_api_key", side_effect=validate)
    return client, {"Authorization": "Bearer sst_test_key"}


@pytest.mark.parametrize(
    "app",
    [{**BOOT_ON, "WTF_CSRF_ENABLED": True, "FAB_API_KEY_ENABLED": True}],
    indirect=True,
)
@pytest.mark.parametrize("auth", ["session", "jwt", "api_key"])
@pytest.mark.parametrize(
    ("method", "dao_method"),
    [("put", "set"), ("delete", "delete_by_key")],
)
def test_storage_writes_require_csrf_token_for_every_credential(
    app: Any, mocker: MockerFixture, auth: str, method: str, dao_method: str
) -> None:
    """FAB's BaseApi exempts its blueprint from CSRF; the extensions APIs opt
    back in, so they behave like every other Superset REST API: a write
    without a CSRF token is rejected before it reaches storage, whatever the
    credential, and a token fetched from ``/api/v1/security/csrf_token/`` and
    sent with that call's session cookie is accepted."""
    from superset.extensions import csrf

    exempt: set[str] = {blueprint.name for blueprint in csrf._exempt_blueprints}
    assert {"ExtensionsRestApi", "ExtensionStorageRestApi"}.isdisjoint(exempt)

    mocker.patch(
        "superset.extensions.storage.api.get_extension_or_404",
        return_value=object(),
    )
    dao: MagicMock = mocker.patch(
        f"superset.extensions.storage.api.ExtensionStorageDAO.{dao_method}"
    )
    client: Any
    headers: dict[str, str]
    client, headers = _writer(app, mocker, auth)
    write: Callable[..., TestResponse] = getattr(client, method)
    # A JSON request gets the 400 CSRF_ERROR body; a non-JSON one is
    # redirected to the login page instead.
    body: dict[str, Any] = (
        {"json": {"value": 1}}
        if method == "put"
        else {"content_type": "application/json"}
    )

    rejected: TestResponse = write(STORAGE, headers=headers, **body)
    assert rejected.status_code == 400
    assert "CSRF" in rejected.get_data(as_text=True)
    dao.assert_not_called()

    token: TestResponse = client.get("/api/v1/security/csrf_token/", headers=headers)
    assert token.status_code == 200
    accepted: TestResponse = write(
        STORAGE,
        headers={**headers, "X-CSRFToken": token.json["result"]},
        **body,
    )
    assert accepted.status_code == 200, accepted.get_data(as_text=True)
    dao.assert_called_once()


@pytest.mark.parametrize(
    "app",
    [{**BOOT_ON, "FAB_API_SWAGGER_UI": True}],
    indirect=True,
)
def test_openapi_spec_includes_extension_apis(
    client: Any, full_api_access: None
) -> None:
    """The spec round-trips with both extensions APIs registered, and the list
    endpoint publishes its response schema."""
    response: TestResponse = client.get("/api/v1/_openapi")
    assert response.status_code == 200
    paths: dict[str, Any] = response.json["paths"]
    list_schema: dict[str, Any] = paths["/api/v1/extensions/"]["get"]["responses"][
        "200"
    ]["content"]["application/json"]["schema"]
    assert list_schema["properties"]["result"]["type"] == "array"
    detail_schema: dict[str, Any] = paths["/api/v1/extensions/{publisher}/{name}"][
        "get"
    ]["responses"]["200"]["content"]["application/json"]["schema"]
    assert detail_schema["properties"]["result"]["type"] == "object"
    chunk_content: dict[str, Any] = paths[
        "/api/v1/extensions/{publisher}/{name}/{file}"
    ]["get"]["responses"]["200"]["content"]
    assert "application/json" not in chunk_content
    assert chunk_content["application/octet-stream"]["schema"]["format"] == "binary"
    assert any(path.endswith("/storage/persistent/{key}") for path in paths)


@pytest.mark.parametrize("app", [BOOT_OFF], indirect=True)
def test_apis_absent_when_flag_off_at_startup(
    client: Any, full_api_access: None
) -> None:
    """With the flag off at startup the APIs are not registered, so a browser
    that has the flag on gets a 404 here; the Extensions page explains it."""
    response: TestResponse = client.get(INFO)
    assert response.status_code == 404


@pytest.mark.parametrize("app", [BOOT_ON], indirect=True)
@pytest.mark.parametrize(
    ("api_name", "permissions"),
    [
        ("ExtensionsRestApi", {"can_info", "can_get_list", "can_get", "can_content"}),
        (
            "ExtensionStorageRestApi",
            {
                "can_get_ephemeral",
                "can_set_ephemeral",
                "can_delete_ephemeral",
                "can_get_persistent",
                "can_set_persistent",
                "can_delete_persistent",
                "can_list_persistent",
            },
        ),
    ],
)
def test_superset_base_preserves_extension_permissions(
    app: Any, api_name: str, permissions: set[str]
) -> None:
    """Using the Superset base must preserve existing FAB role grants."""
    from superset.extensions import appbuilder
    from superset.views.base_api import BaseSupersetApi

    registered: list[Any] = [
        view
        for view in appbuilder.baseviews
        if type(view).__name__ == api_name
        and view.blueprint is app.blueprints[api_name]
    ]
    assert len(registered) == 1, f"Expected one registered {api_name}"
    api: Any = registered[0]
    assert api.class_permission_name == api_name
    assert set(api.base_permissions) == permissions
    assert api.method_permission_name == {}
    assert api.previous_class_permission_name is None
    assert api.previous_method_permission_name is None
    assert api.allow_browser_login is True
    assert api.csrf_exempt is False
    assert isinstance(api, BaseSupersetApi)


@pytest.mark.parametrize("app", [BOOT_ON], indirect=True)
def test_registering_an_extension_api_records_its_resource(app: Any) -> None:
    """The wiring, driven through a real `@api` registration.

    Asserted end to end rather than by calling the registrar directly,
    because two earlier attempts at this guard were wired to something
    nothing calls -- the recording existed and never ran, and unit tests
    that invoked it by hand passed the whole time. Deleting the call in
    `api_impl` has to turn this red.
    """
    import superset_core.rest_api.decorators as core_rest_api

    from superset.extensions import permissions
    from superset.views.base_api import BaseSupersetApi
    from tests.unit_tests.extensions.storage.conftest import create_context

    before = set(permissions._extension_resources)  # noqa: SLF001
    try:
        permissions.clear_extension_resources()
        ctx = create_context()

        with app.app_context(), use_context(ctx):

            @core_rest_api.api(id="thing", name="Thing")
            class AcmeThingApi(BaseSupersetApi):  # pylint: disable=unused-variable
                resource_name = "thing"
                class_permission_name = "AcmeThing"

        assert permissions.is_extension_resource("AcmeThing") is True
    finally:
        permissions.clear_extension_resources()
        permissions._extension_resources.update(before)  # noqa: SLF001


@pytest.mark.parametrize("app", [BOOT_ON], indirect=True)
def test_every_storage_route_goes_through_the_scope_check(app: Any) -> None:
    """Each route that reaches extension storage is wrapped by
    `storage_route`, which applies the manifest's `frontendSharedStorage`
    and hands each entry's access check to the DAOs.

    Walks the app's URL map rather than a list kept by hand, so a route added
    to `ExtensionStorageRestApi` without the wrapper, or another API exposing
    `/storage/` under the extensions prefix, turns this red.
    """
    from superset.extensions.storage.api import STORAGE_ROUTE_ACCESS_ATTR

    routes: dict[str, set[str]] = {}
    for rule in app.url_map.iter_rules():
        api_name = rule.endpoint.split(".")[0]
        if api_name != "ExtensionStorageRestApi" and not (
            rule.rule.startswith("/api/v1/extensions/") and "/storage" in rule.rule
        ):
            continue
        assert api_name == "ExtensionStorageRestApi", (
            f"{rule.endpoint} ({rule.rule}) exposes extension storage outside "
            "ExtensionStorageRestApi"
        )
        view = app.view_functions[rule.endpoint]
        access = getattr(view, STORAGE_ROUTE_ACCESS_ATTR, None)
        methods = (rule.methods or set()) - {"HEAD", "OPTIONS"}
        expected = "read" if methods == {"GET"} else "write"
        assert access == expected, (
            f"{rule.endpoint} ({sorted(methods)} {rule.rule}) is not wrapped by "
            f"storage_route(write={expected == 'write'})"
        )
        routes.setdefault(rule.endpoint.split(".", 1)[1], set()).update(methods)

    assert routes == {
        "get_ephemeral": {"GET"},
        "set_ephemeral": {"PUT"},
        "delete_ephemeral": {"DELETE"},
        "list_persistent": {"GET"},
        "get_persistent": {"GET"},
        "set_persistent": {"PUT"},
        "delete_persistent": {"DELETE"},
    }
