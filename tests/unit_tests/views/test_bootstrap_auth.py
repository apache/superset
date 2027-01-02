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
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from cachelib import SimpleCache
from flask import current_app, g
from flask_appbuilder.const import (
    AUTH_DB,
    AUTH_LDAP,
    AUTH_OAUTH,
    AUTH_REMOTE_USER,
    AUTH_SAML,
)
from flask_login import AnonymousUserMixin

from superset import config
from superset.extensions import cache_manager
from superset.security.guest_token import GuestToken, GuestUser
from superset.views.base import cached_common_bootstrap_data, common_bootstrap_payload


@pytest.fixture(autouse=True)
def mock_user() -> None:
    g.user = MagicMock()


def _get_bootstrap(user_id: int = 1) -> dict[str, Any]:
    with patch("superset.views.base.menu_data", return_value={}):
        return cached_common_bootstrap_data(
            user_id=user_id, locale=None, signed_in=True
        )


@pytest.mark.parametrize("configured", [False, True])
def test_bootstrap_exposes_excel_export_storage_capability(
    app_context: None,
    configured: bool,
) -> None:
    """The dashboard menu can hide image export when background exports are
    unavailable."""
    with (
        patch("superset.views.base.menu_data", return_value={}),
        patch(
            "superset.views.base.is_background_export_available",
            return_value=configured,
        ) as background_available,
    ):
        payload = cached_common_bootstrap_data.uncached(
            user_id=1, locale=None, signed_in=True
        )

    background_available.assert_called_once_with()
    assert payload["conf"]["EXCEL_EXPORT_STORAGE_CONFIGURED"] is configured


def test_bootstrap_saml_providers(app_context: None) -> None:
    """SAML providers are included in bootstrap data."""
    from flask import current_app

    current_app.config["AUTH_TYPE"] = AUTH_SAML
    current_app.config["AUTH_USER_REGISTRATION"] = False
    current_app.config["SAML_PROVIDERS"] = [
        {"name": "okta", "icon": "fa-okta"},
        {"name": "entra_id", "icon": "fa-microsoft"},
    ]

    payload = _get_bootstrap()

    assert payload["conf"]["AUTH_TYPE"] == AUTH_SAML
    providers = payload["conf"]["AUTH_PROVIDERS"]
    assert len(providers) == 2
    assert providers[0] == {"name": "okta", "icon": "fa-okta"}
    assert providers[1] == {"name": "entra_id", "icon": "fa-microsoft"}


def test_bootstrap_saml_provider_default_icon(app_context: None) -> None:
    """SAML providers without an icon get a default icon."""
    from flask import current_app

    current_app.config["AUTH_TYPE"] = AUTH_SAML
    current_app.config["AUTH_USER_REGISTRATION"] = False
    current_app.config["SAML_PROVIDERS"] = [
        {"name": "onelogin"},
    ]

    payload = _get_bootstrap()

    providers = payload["conf"]["AUTH_PROVIDERS"]
    assert providers[0] == {"name": "onelogin", "icon": "fa-sign-in"}


def test_bootstrap_oauth_providers(app_context: None) -> None:
    """OAuth providers are included in bootstrap data."""
    from flask import current_app

    current_app.config["AUTH_TYPE"] = AUTH_OAUTH
    current_app.config["AUTH_USER_REGISTRATION"] = False
    current_app.config["OAUTH_PROVIDERS"] = [
        {"name": "github", "icon": "fa-github"},
    ]

    payload = _get_bootstrap()

    assert payload["conf"]["AUTH_TYPE"] == AUTH_OAUTH
    providers = payload["conf"]["AUTH_PROVIDERS"]
    assert len(providers) == 1
    assert providers[0] == {"name": "github", "icon": "fa-github"}


@pytest.mark.parametrize(
    "auth_type",
    [AUTH_LDAP, AUTH_OAUTH, AUTH_SAML],
)
def test_recaptcha_not_shown_for_external_auth(
    app_context: None,
    auth_type: int,
) -> None:
    """Recaptcha should not be shown for LDAP, OAuth, or SAML auth types."""
    from flask import current_app

    current_app.config["AUTH_TYPE"] = auth_type
    current_app.config["AUTH_USER_REGISTRATION"] = True
    current_app.config["AUTH_USER_REGISTRATION_ROLE"] = "Public"
    current_app.config["RECAPTCHA_PUBLIC_KEY"] = "test-key"

    payload = _get_bootstrap()

    assert "RECAPTCHA_PUBLIC_KEY" not in payload["conf"]


@pytest.mark.parametrize(
    "auth_type",
    [AUTH_DB, AUTH_REMOTE_USER],
)
def test_recaptcha_shown_for_non_external_auth(
    app_context: None,
    auth_type: int,
) -> None:
    """Recaptcha should be shown for DB and remote-user auth when registration is on."""
    from flask import current_app

    current_app.config["AUTH_TYPE"] = auth_type
    current_app.config["AUTH_USER_REGISTRATION"] = True
    current_app.config["AUTH_USER_REGISTRATION_ROLE"] = "Public"
    current_app.config["RECAPTCHA_PUBLIC_KEY"] = "test-key"

    payload = _get_bootstrap()

    assert payload["conf"]["RECAPTCHA_PUBLIC_KEY"] == "test-key"


def test_recaptcha_not_shown_without_user_registration(
    app_context: None,
) -> None:
    """Recaptcha should not be shown when user registration is disabled."""
    from flask import current_app

    current_app.config["AUTH_TYPE"] = AUTH_DB
    current_app.config["AUTH_USER_REGISTRATION"] = False
    current_app.config["RECAPTCHA_PUBLIC_KEY"] = "test-key"

    payload = _get_bootstrap()

    assert payload["conf"]["AUTH_USER_REGISTRATION"] is False
    assert "RECAPTCHA_PUBLIC_KEY" not in payload["conf"]


def test_ldap_auth_with_registration_role_still_set(
    app_context: None,
) -> None:
    """AUTH_USER_REGISTRATION_ROLE is still set for LDAP even without recaptcha."""
    from flask import current_app

    current_app.config["AUTH_TYPE"] = AUTH_LDAP
    current_app.config["AUTH_USER_REGISTRATION"] = True
    current_app.config["AUTH_USER_REGISTRATION_ROLE"] = "Gamma"
    current_app.config["RECAPTCHA_PUBLIC_KEY"] = "test-key"

    payload = _get_bootstrap()

    assert payload["conf"]["AUTH_USER_REGISTRATION"] is True
    assert payload["conf"]["AUTH_USER_REGISTRATION_ROLE"] == "Gamma"
    assert "RECAPTCHA_PUBLIC_KEY" not in payload["conf"]


@pytest.mark.parametrize(
    "auth_type",
    [AUTH_DB, AUTH_LDAP],
)
def test_bootstrap_does_not_crash_without_recaptcha_key(
    app_context: None,
    auth_type: int,
) -> None:
    """Missing RECAPTCHA_PUBLIC_KEY must not crash bootstrap (#37008/#39364)."""
    from flask import current_app

    current_app.config["AUTH_TYPE"] = auth_type
    current_app.config["AUTH_USER_REGISTRATION"] = True
    current_app.config["AUTH_USER_REGISTRATION_ROLE"] = "Public"
    current_app.config.pop("RECAPTCHA_PUBLIC_KEY", None)

    payload = _get_bootstrap()

    assert "RECAPTCHA_PUBLIC_KEY" not in payload["conf"]


# --- language pack delivery ----------------------------------------------
#
# The pack is NOT embedded in the bootstrap payload; spa.html loads it via a
# content-addressed script tag whose URL comes from
# `get_language_pack_template_context`. A pack supplied through
# COMMON_BOOTSTRAP_OVERRIDES_FUNC still rides the payload and suppresses the
# script tag.


def test_common_bootstrap_payload_does_not_embed_language_pack(
    app_context: None,
) -> None:
    """The payload stays small: no full pack even for non-English locales."""
    with (
        patch(
            "superset.views.base.cached_common_bootstrap_data",
            return_value={"locale": "fr"},
        ),
        patch("superset.views.base.utils.get_user_id", return_value=1),
        patch("superset.views.base.get_locale", return_value="fr"),
    ):
        payload: dict[str, Any] = common_bootstrap_payload()

    assert payload["language_pack"] is None


def test_common_bootstrap_payload_preserves_override_pack(
    app_context: None,
) -> None:
    """A pack from COMMON_BOOTSTRAP_OVERRIDES_FUNC is passed through."""
    fake_pack: dict[str, Any] = {"domain": "superset", "locale_data": {"superset": {}}}
    with (
        patch(
            "superset.views.base.cached_common_bootstrap_data",
            return_value={"locale": "fr", "language_pack": fake_pack},
        ),
        patch("superset.views.base.utils.get_user_id", return_value=1),
        patch("superset.views.base.get_locale", return_value="fr"),
    ):
        payload: dict[str, Any] = common_bootstrap_payload()

    assert payload["language_pack"] == fake_pack


def test_common_bootstrap_payload_does_not_mutate_memoized_dict(
    app_context: None,
) -> None:
    """Defaulting language_pack must not write back into the memoize cache."""
    cached: dict[str, Any] = {"locale": "fr"}
    with (
        patch(
            "superset.views.base.cached_common_bootstrap_data",
            return_value=cached,
        ),
        patch("superset.views.base.utils.get_user_id", return_value=1),
        patch("superset.views.base.get_locale", return_value="fr"),
    ):
        common_bootstrap_payload()

    assert "language_pack" not in cached


def _language_pack_context(
    locale: str, payload_extra: dict[str, Any]
) -> dict[str, Any]:
    from superset.views.base import get_language_pack_template_context

    with (
        patch(
            "superset.views.base.get_language_pack_version",
            return_value="abc123def456",
        ),
        patch(
            "superset.views.base.url_for",
            return_value="/language_pack/fr/abc123def456/script.js",
        ),
    ):
        return get_language_pack_template_context({"locale": locale, **payload_extra})


def test_language_pack_template_context_versioned_src_for_non_english(
    app_context: None,
) -> None:
    context: dict[str, Any] = _language_pack_context("fr", {})
    assert context == {
        "language_pack_src": "/language_pack/fr/abc123def456/script.js",
        "language_pack_inline": False,
    }


def test_language_pack_template_context_none_for_english(
    app_context: None,
) -> None:
    context: dict[str, Any] = _language_pack_context("en", {})
    assert context == {"language_pack_src": None, "language_pack_inline": False}


def test_language_pack_template_context_inline_for_override_pack(
    app_context: None,
) -> None:
    """An operator-supplied pack suppresses the script tag; spa.html inlines."""
    context: dict[str, Any] = _language_pack_context(
        "fr", {"language_pack": {"domain": "superset"}}
    )
    assert context == {"language_pack_src": None, "language_pack_inline": True}


@pytest.mark.parametrize(
    "url",
    [
        None,
        "http://docs.example.org/semantic-setup",
        "https://docs.example.org:8443/semantic-setup",
    ],
)
def test_semantic_setup_documentation_config_in_bootstrap(
    app_context: None,
    url: str | None,
) -> None:
    with (
        patch.dict(
            current_app.config,
            {
                "SEMANTIC_LAYER_DOCUMENTATION_URL": url,
                "DOCUMENTATION_URL": "https://docs.example.org/main",
            },
        ),
        patch("superset.views.base.menu_data", return_value={}),
    ):
        payload: dict[str, Any] = cached_common_bootstrap_data.uncached(
            user_id=1, locale=None, signed_in=True
        )
    assert payload["conf"]["SEMANTIC_LAYER_DOCUMENTATION_URL"] == url


def test_semantic_setup_documentation_is_opt_in() -> None:
    assert config.SEMANTIC_LAYER_DOCUMENTATION_URL is None


@pytest.mark.parametrize(
    "url",
    [
        "https://user:secret@docs.example.org/semantic-setup",
        "https://@docs.example.org/semantic-setup",
        "ftp://docs.example.org/semantic-setup",
        "/semantic-setup",
        "https://[invalid",
        "https://docs.example.org:invalid/semantic-setup",
        "https://docs.example.org/has space",
    ],
)
def test_semantic_setup_documentation_drops_unsafe_url(
    app_context: None,
    caplog: pytest.LogCaptureFixture,
    url: str,
) -> None:
    with (
        patch.dict(current_app.config, {"SEMANTIC_LAYER_DOCUMENTATION_URL": url}),
        patch("superset.views.base.menu_data", return_value={}),
        caplog.at_level("WARNING", logger="superset.views.base"),
    ):
        payload: dict[str, Any] = cached_common_bootstrap_data.uncached(
            user_id=1, locale=None, signed_in=True
        )
    assert payload["conf"]["SEMANTIC_LAYER_DOCUMENTATION_URL"] is None
    assert [
        record.getMessage()
        for record in caplog.records
        if record.name == "superset.views.base"
        and "SEMANTIC_LAYER_DOCUMENTATION_URL" in record.getMessage()
    ] == ["Dropped invalid SEMANTIC_LAYER_DOCUMENTATION_URL"]
    assert "secret" not in caplog.text


def test_theme_is_resolved_per_request_not_from_the_cached_payload(
    app_context: None,
) -> None:
    """The theme slice is built from config values a deployment may compute per
    request, so it must not be served from a payload memoized on user and
    locale alone."""
    themes = [
        {
            "theme": {
                "default": {},
                "dark": {"algorithm": "dark"},
                "defaultMode": "dark",
            }
        },
        {"theme": {"default": {}, "dark": {}, "defaultMode": "default"}},
    ]

    with (
        patch("superset.views.base.menu_data", return_value={}),
        patch(
            "superset.views.base.cached_common_bootstrap_data",
            return_value={"conf": {}},
        ) as cached,
        patch(
            "superset.views.base.get_theme_bootstrap_data",
            side_effect=themes,
        ) as theme_data,
    ):
        first = common_bootstrap_payload()
        second = common_bootstrap_payload()

    assert cached.call_count == 2
    assert theme_data.call_count == 2
    assert first["theme"]["dark"] == {"algorithm": "dark"}
    assert second["theme"]["dark"] == {}


def test_cached_payload_carries_no_theme(app_context: None) -> None:
    """The structural half of the rule above: whatever the memoized payload
    holds is reused for 60 seconds, so the theme must not be in it."""
    with patch("superset.views.base.menu_data", return_value={}):
        payload = cached_common_bootstrap_data.uncached(
            user_id=1, locale=None, signed_in=True
        )

    assert "theme" not in payload


_VERSION_METADATA: dict[str, Any] = {
    "version_string": "4.0.0",
    "version_sha": "abcdef12",
    "build_number": "build-42",
    "full_sha": "abcdef1234567890",
}


def _guest_user() -> GuestUser:
    token: GuestToken = {
        "user": {},
        "resources": [],
        "rls_rules": [],
        "iat": 0.0,
        "exp": 0.0,
    }
    return GuestUser(token=token, roles=[])


def _version_string_for(user: Any) -> str:
    """Load the common payload through the memoize cache as ``user``."""
    g.user = user
    payload: dict[str, Any] = common_bootstrap_payload()
    return payload["menu_data"]["navbar_right"]["version_string"]


@pytest.mark.parametrize("guest_first", [True, False])
def test_common_bootstrap_payload_caches_guest_and_signed_out_apart(
    app_context: None,
    monkeypatch: pytest.MonkeyPatch,
    guest_first: bool,
) -> None:
    """Neither has a user id, but only the guest is signed in, so each must get
    its own cached payload: the version string for the guest and a blank one
    for the signed-out visitor, whichever loads first."""
    # The unit-test app has a cache that stores nothing; give memoize one that
    # keeps entries, so the second load can find the first one's.
    monkeypatch.setitem(
        current_app.extensions["cache"], cache_manager.cache, SimpleCache()
    )
    monkeypatch.setitem(current_app.config, "EXPOSE_BUILD_DETAILS_TO_USERS", False)

    with (
        patch(
            "superset.views.base.get_version_metadata",
            return_value=dict(_VERSION_METADATA),
        ),
        patch("superset.views.base.security_manager.is_admin", return_value=False),
        # The menu itself is not under test, and building it needs a logged-in
        # request.
        patch("superset.views.base.appbuilder.menu.get_data", return_value={}),
        patch(
            "superset.views.base.can_access_realtime_notifications",
            return_value=False,
        ),
        current_app.test_request_context(),
    ):
        if guest_first:
            guest = _version_string_for(_guest_user())
            signed_out = _version_string_for(AnonymousUserMixin())
        else:
            signed_out = _version_string_for(AnonymousUserMixin())
            guest = _version_string_for(_guest_user())

    assert guest == "4.0.0"
    assert signed_out == ""
