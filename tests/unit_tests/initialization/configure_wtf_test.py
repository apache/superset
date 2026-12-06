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
"""Tests for SupersetAppInitializer.configure_wtf reCAPTCHA defaults."""

from typing import Any

import pytest
from flask import Flask
from flask_wtf.recaptcha import Recaptcha
from wtforms import ValidationError

from superset.initialization import SupersetAppInitializer


def _configure(config: dict[str, Any]) -> Flask:
    app = Flask(__name__)
    app.config.update({"WTF_CSRF_ENABLED": False, **config})
    initializer = object.__new__(SupersetAppInitializer)
    initializer.superset_app = app
    initializer.config = app.config
    initializer.configure_wtf()
    return app


class _Field:
    @staticmethod
    def gettext(message: str) -> str:
        return message


def _validate_empty_captcha(app: Flask) -> None:
    """Run Flask-WTF's reCAPTCHA validator on a registration POST that carries
    no ``g-recaptcha-response``, as the React register page sends when no
    widget is shown."""
    with app.test_request_context(
        "/register/form", method="POST", data={"username": "someone"}
    ):
        Recaptcha()(None, _Field())


def test_recaptcha_disabled_without_public_key() -> None:
    app = _configure({})

    assert app.config["RECAPTCHA_ENABLED"] is False
    _validate_empty_captcha(app)  # no ValidationError


def test_recaptcha_disabled_with_empty_public_key() -> None:
    app = _configure({"RECAPTCHA_PUBLIC_KEY": ""})

    assert app.config["RECAPTCHA_ENABLED"] is False


def test_recaptcha_left_on_when_public_key_set() -> None:
    app = _configure({"RECAPTCHA_PUBLIC_KEY": "site-key"})

    assert "RECAPTCHA_ENABLED" not in app.config
    with pytest.raises(ValidationError):
        _validate_empty_captcha(app)


def test_explicit_recaptcha_enabled_is_respected() -> None:
    app = _configure({"RECAPTCHA_ENABLED": True})

    assert app.config["RECAPTCHA_ENABLED"] is True
