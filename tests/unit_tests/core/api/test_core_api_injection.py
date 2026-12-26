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

from collections.abc import Iterator
from typing import Any

import pytest
from flask import g
from pytest_mock import MockerFixture
from superset_core.canvas import export as canvas_api

from superset.core.api.core_api_injection import inject_canvas_export_implementations

_CANVAS_STUB_NAMES = (
    "run_canvas_widget",
    "iter_canvas_widget_results",
    "describe_canvas_export",
    "can_export_canvas",
    "can_export_data",
    "as_user",
)


@pytest.fixture(autouse=True)
def restore_canvas_export_stubs() -> Iterator[None]:
    originals = {name: getattr(canvas_api, name) for name in _CANVAS_STUB_NAMES}
    yield
    for name, original in originals.items():
        setattr(canvas_api, name, original)


def test_inject_canvas_export_implementations(app_context: None) -> None:
    from superset.canvas import export as host

    inject_canvas_export_implementations()

    for name in _CANVAS_STUB_NAMES:
        if name == "as_user":
            assert canvas_api.as_user.__module__ != canvas_api.__name__
        else:
            assert getattr(canvas_api, name) is getattr(host, name)


def test_as_user_sets_and_restores_g_user(
    app_context: None, mocker: MockerFixture
) -> None:
    user = mocker.MagicMock()
    mocker.patch("superset.daos.user.UserDAO.find_by_id", return_value=user)
    inject_canvas_export_implementations()

    with canvas_api.as_user(3):
        assert g.user is user
    assert getattr(g, "user", None) is not user


def test_as_user_overrides_existing_user_and_restores_it(
    app_context: None, mocker: MockerFixture
) -> None:
    original: Any = mocker.MagicMock()
    other: Any = mocker.MagicMock()
    mocker.patch("superset.daos.user.UserDAO.find_by_id", return_value=other)
    inject_canvas_export_implementations()

    g.user = original
    try:
        with canvas_api.as_user(3):
            assert g.user is other
        assert g.user is original
    finally:
        del g.user


def test_as_user_unknown_user_raises(app_context: None, mocker: MockerFixture) -> None:
    mocker.patch("superset.daos.user.UserDAO.find_by_id", return_value=None)
    inject_canvas_export_implementations()

    with pytest.raises(ValueError, match="does not exist"):
        with canvas_api.as_user(404):
            pass


def test_as_user_inactive_user_raises(app_context: None, mocker: MockerFixture) -> None:
    user = mocker.MagicMock(active=False)
    mocker.patch("superset.daos.user.UserDAO.find_by_id", return_value=user)
    inject_canvas_export_implementations()

    with pytest.raises(ValueError, match="is inactive"):
        with canvas_api.as_user(3):
            pass
    assert getattr(g, "user", None) is not user
