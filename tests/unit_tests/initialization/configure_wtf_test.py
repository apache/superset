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
"""Tests for the RECAPTCHA_ENABLED default applied during app initialization."""

import logging
from typing import Any

import pytest
from flask import Flask
from flask_wtf.recaptcha import Recaptcha
from wtforms import ValidationError

from superset.extensions import csrf
from superset.initialization import SupersetAppInitializer


def _configure(
    config: dict[str, Any], mutator_config: dict[str, Any] | None = None
) -> Flask:
    """Mirror the init order: configure_wtf, then FLASK_APP_MUTATOR (simulated
    by ``mutator_config``), then the reCAPTCHA default."""
    app = Flask(__name__)
    app.config.update({"WTF_CSRF_ENABLED": False, **config})
    initializer = object.__new__(SupersetAppInitializer)
    initializer.superset_app = app
    initializer.config = app.config
    initializer.configure_wtf()
    app.config.update(mutator_config or {})
    initializer._default_recaptcha_enabled()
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


def test_recaptcha_disabled_without_keys() -> None:
    app = _configure({})

    assert app.config["RECAPTCHA_ENABLED"] is False
    _validate_empty_captcha(app)  # no ValidationError


def test_recaptcha_disabled_with_empty_keys() -> None:
    app = _configure({"RECAPTCHA_PUBLIC_KEY": "", "RECAPTCHA_PRIVATE_KEY": None})

    assert app.config["RECAPTCHA_ENABLED"] is False
    _validate_empty_captcha(app)  # no ValidationError


def test_recaptcha_left_on_when_keys_set() -> None:
    app = _configure(
        {"RECAPTCHA_PUBLIC_KEY": "site-key", "RECAPTCHA_PRIVATE_KEY": "secret"}
    )

    assert "RECAPTCHA_ENABLED" not in app.config
    with pytest.raises(ValidationError):
        _validate_empty_captcha(app)


@pytest.mark.parametrize(
    "keys",
    [
        {"RECAPTCHA_PRIVATE_KEY": "secret"},
        {"RECAPTCHA_PUBLIC_KEY": "", "RECAPTCHA_PRIVATE_KEY": "secret"},
        {"RECAPTCHA_PUBLIC_KEY": "site-key"},
    ],
)
def test_recaptcha_left_on_when_half_configured(
    keys: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="superset.initialization"):
        app = _configure(keys)

    assert "RECAPTCHA_ENABLED" not in app.config
    assert "reCAPTCHA is half-configured" in caplog.text
    if keys.get("RECAPTCHA_PRIVATE_KEY"):
        with pytest.raises(ValidationError):
            _validate_empty_captcha(app)


def test_recaptcha_left_on_when_mutator_sets_keys() -> None:
    app = _configure(
        {},
        mutator_config={
            "RECAPTCHA_PUBLIC_KEY": "site-key",
            "RECAPTCHA_PRIVATE_KEY": "secret",
        },
    )

    assert "RECAPTCHA_ENABLED" not in app.config
    with pytest.raises(ValidationError):
        _validate_empty_captcha(app)


def test_explicit_recaptcha_enabled_is_respected() -> None:
    app = _configure({"RECAPTCHA_ENABLED": True})

    assert app.config["RECAPTCHA_ENABLED"] is True


def test_csrf_exempt_list_warns_on_url_shaped_entries(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A URL path matches no view name, so it is called out at startup; every
    entry is still handed to Flask-WTF unchanged."""
    entries = [
        "/api/v1/security/guest_token",
        "superset.views.core.log",
        _validate_empty_captcha,
    ]
    before = (set(csrf._exempt_views), set(csrf._exempt_blueprints))  # noqa: SLF001
    try:
        with caplog.at_level(logging.WARNING, logger="superset.initialization"):
            _configure({"WTF_CSRF_ENABLED": True, "WTF_CSRF_EXEMPT_LIST": entries})

        warnings = [
            record.getMessage()
            for record in caplog.records
            if "WTF_CSRF_EXEMPT_LIST" in record.getMessage()
        ]
        assert len(warnings) == 1
        assert "'/api/v1/security/guest_token' looks like a URL path" in warnings[0]
        assert {
            "/api/v1/security/guest_token",
            "superset.views.core.log",
            f"{__name__}._validate_empty_captcha",
        } <= csrf._exempt_views  # noqa: SLF001
    finally:
        csrf._exempt_views, csrf._exempt_blueprints = before  # noqa: SLF001


def test_default_csrf_exempt_list_is_quiet(caplog: pytest.LogCaptureFixture) -> None:
    from superset import config as default_config

    before = (set(csrf._exempt_views), set(csrf._exempt_blueprints))  # noqa: SLF001
    try:
        with caplog.at_level(logging.WARNING, logger="superset.initialization"):
            _configure(
                {
                    "WTF_CSRF_ENABLED": True,
                    "WTF_CSRF_EXEMPT_LIST": default_config.WTF_CSRF_EXEMPT_LIST,
                }
            )

        assert "WTF_CSRF_EXEMPT_LIST" not in caplog.text
    finally:
        csrf._exempt_views, csrf._exempt_blueprints = before  # noqa: SLF001
