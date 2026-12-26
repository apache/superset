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

import base64
import copy
import functools
import logging
import os
import re
import traceback
import unicodedata
from datetime import datetime
from typing import Any, Callable, cast
from urllib.parse import quote, SplitResult, urlsplit

from flask import (
    abort,
    current_app as app,
    g,
    redirect,
    Response,
    session,
    url_for,
)
from flask_appbuilder import BaseView, Model, ModelView
from flask_appbuilder.actions import action
from flask_appbuilder.const import AUTH_LDAP, AUTH_OAUTH, AUTH_SAML
from flask_appbuilder.forms import DynamicForm
from flask_appbuilder.models.sqla.filters import BaseFilter
from flask_appbuilder.security.sqla.models import User
from flask_babel import get_locale, gettext as __
from flask_jwt_extended.exceptions import NoAuthorizationError
from flask_wtf.form import FlaskForm
from sqlalchemy import or_
from sqlalchemy.orm import Query
from wtforms.fields.core import Field, UnboundField

from superset import (
    appbuilder,
    db,
    get_feature_flags,
    is_feature_enabled,
    security_manager,
)
from superset.commands.deletion_retention.window import resolve_retention_window
from superset.config import _THEME_DARK_BASE, _THEME_DEFAULT_BASE
from superset.connectors.sqla import models
from superset.daos.theme import ThemeDAO
from superset.dashboards.excel_export.storage import is_background_export_available
from superset.data_export.enqueue import is_full_export_enabled
from superset.db_engine_specs import get_available_engine_specs
from superset.db_engine_specs.gsheets import GSheetsEngineSpec
from superset.extensions import cache_manager
from superset.integrations.teams.destinations import configured_teams
from superset.models.core import Theme as ThemeModel
from superset.reports.models import ReportRecipientType
from superset.security import password_recovery
from superset.superset_typing import FlaskResponse
from superset.themes.types import Theme, ThemeMode
from superset.themes.utils import (
    enforce_theme_algorithm,
    is_valid_theme,
)
from superset.translations.utils import get_language_pack_version
from superset.utils import core as utils, json
from superset.utils.file import sanitize_title
from superset.utils.filters import get_dataset_access_filters
from superset.utils.version import get_version_metadata, visible_version_metadata
from superset.views.error_handling import json_error_response
from superset.websocket.permissions import can_access_realtime_notifications

from .utils import bootstrap_user_data, get_config_value

FRONTEND_CONF_KEYS = (
    "SEMANTIC_LAYER_DOCUMENTATION_URL",
    "AUTH_ROLE_ADMIN",
    "SUPERSET_WEBSERVER_TIMEOUT",
    "SUPERSET_DASHBOARD_POSITION_DATA_LIMIT",
    "SUPERSET_DASHBOARD_PERIODICAL_REFRESH_LIMIT",
    "SUPERSET_DASHBOARD_PERIODICAL_REFRESH_WARNING_MESSAGE",
    "SUPERSET_DASHBOARD_MANUAL_REFRESH_STAGGER_MS",
    "DEFAULT_SQLLAB_LIMIT",
    "DEFAULT_VIZ_TYPE",
    "SQL_MAX_ROW",
    "SUPERSET_WEBSERVER_DOMAINS",
    "SQLLAB_SAVE_WARNING_MESSAGE",
    "SQLLAB_DEFAULT_DBID",
    "DISPLAY_MAX_ROW",
    "REQUIRE_DOWNLOAD_REASON",
    "GLOBAL_ASYNC_QUERIES_POLLING_DELAY",
    "CANVAS_DRAFT_POLL_INTERVAL",
    "GLOBAL_ASYNC_QUERIES_POLLING_MAX_DELAY",
    "GLOBAL_ASYNC_QUERIES_POLLING_STALE_TIMEOUT",
    "GLOBAL_ASYNC_QUERIES_DEFAULT",
    "WEBSOCKET_ENABLE",
    "WEBSOCKET_URL",
    "SQL_VALIDATORS_BY_ENGINE",
    "SQLALCHEMY_DOCS_URL",
    "SQLALCHEMY_DISPLAY_TEXT",
    "DASHBOARD_AUTO_REFRESH_MODE",
    "DASHBOARD_AUTO_REFRESH_INTERVALS",
    "DASHBOARD_VIRTUALIZATION",
    "DASHBOARD_VIRTUALIZATION_DEFER_DATA",
    "SCHEDULED_QUERIES",
    "EXCEL_EXTENSIONS",
    "CSV_EXTENSIONS",
    "COLUMNAR_EXTENSIONS",
    "ALLOWED_EXTENSIONS",
    "SAMPLES_ROW_LIMIT",
    "ROW_LIMIT",
    "DEFAULT_TIME_FILTER",
    "HTML_SANITIZATION",
    "HTML_SANITIZATION_SCHEMA_EXTENSIONS",
    "WELCOME_PAGE_LAST_TAB",
    "VIZ_TYPE_DENYLIST",
    "ALERT_REPORTS_DEFAULT_CRON_VALUE",
    "ALERT_REPORTS_DEFAULT_RETENTION",
    "ALERT_REPORTS_DEFAULT_WORKING_TIMEOUT",
    "ALERT_REPORTS_RUN_AS_TOOLTIP",
    "NATIVE_FILTER_DEFAULT_ROW_LIMIT",
    "SUPERSET_CLIENT_RETRY_ATTEMPTS",
    "SUPERSET_CLIENT_RETRY_DELAY",
    "SUPERSET_CLIENT_RETRY_BACKOFF_MULTIPLIER",
    "SUPERSET_CLIENT_RETRY_MAX_DELAY",
    "SUPERSET_CLIENT_RETRY_JITTER_MAX",
    "SUPERSET_CLIENT_RETRY_STATUS_CODES",
    "PREVENT_UNSAFE_DEFAULT_URLS_ON_DATASET",
    "JWT_ACCESS_CSRF_COOKIE_NAME",
    "SQLLAB_QUERY_RESULT_TIMEOUT",
    "SYNC_DB_PERMISSIONS_IN_ASYNC_MODE",
    "TABLE_VIZ_MAX_ROW_SERVER",
    "MAPBOX_API_KEY",
    "DEFAULT_MAP_RENDERER",
    "DECK_MULTI_MAX_SLICES",
    "CSV_STREAMING_ROW_THRESHOLD",
    "EMBEDDED_DISABLE_PERMALINK_ORIGIN_REWRITE",
    "SCARF_ANALYTICS",
    "ENCRYPTED_EXTRA_HINT_CHARS",
)

logger = logging.getLogger(__name__)


def get_error_msg() -> str:
    if app.config.get("SHOW_STACKTRACE"):
        error_msg = traceback.format_exc()
    else:
        error_msg = "FATAL ERROR \n"
        error_msg += (
            "Stacktrace is hidden. Change the SHOW_STACKTRACE "
            "configuration setting to enable it"
        )
    return error_msg


def json_success(json_msg: str, status: int = 200) -> FlaskResponse:
    return Response(
        json_msg, status=status, content_type="application/json; charset=utf-8"
    )


def data_payload_response(payload_json: str, has_error: bool = False) -> FlaskResponse:
    status = 400 if has_error else 200
    return json_success(payload_json, status=status)


def generate_download_headers(
    extension: str, filename: str | None = None
) -> dict[str, Any]:
    raw_name = filename if filename else datetime.now().strftime("%Y%m%d_%H%M%S")
    # Strip C0/C1 control characters (including CR/LF) to prevent header injection.
    clean_name = sanitize_title(raw_name) or "export"
    full_name = f"{clean_name}.{extension}"

    if full_name.isascii():
        quoted_name = full_name.replace("\\", "\\\\").replace('"', '\\"')
        content_disp = f'attachment; filename="{quoted_name}"'
    else:
        normalized = unicodedata.normalize("NFKD", clean_name)
        ascii_fallback = (
            normalized.encode("ascii", "ignore").decode("ascii").strip() or "export"
        )
        quoted_fallback = f"{ascii_fallback}.{extension}".replace("\\", "\\\\").replace(
            '"', '\\"'
        )
        utf8_name = quote(full_name, safe="")
        content_disp = (
            f"attachment; filename=\"{quoted_fallback}\"; filename*=UTF-8''{utf8_name}"
        )

    return {"Content-Disposition": content_disp}


def deprecated(
    eol_version: str = "5.0.0",
    new_target: str | None = None,
) -> Callable[[Callable[..., FlaskResponse]], Callable[..., FlaskResponse]]:
    """
    A decorator to set an API endpoint from SupersetView has deprecated.
    Issues a log warning
    """

    def _deprecated(f: Callable[..., FlaskResponse]) -> Callable[..., FlaskResponse]:
        _warned = False

        def wraps(self: BaseSupersetView, *args: Any, **kwargs: Any) -> FlaskResponse:
            nonlocal _warned
            if not _warned:
                _warned = True
                message = (
                    "%s.%s "
                    "This API endpoint is deprecated and will be removed in version %s"
                )
                logger_args = [
                    self.__class__.__name__,
                    f.__name__,
                    eol_version,
                ]
                if new_target:
                    message += ". Use the following API endpoint instead: %s"
                    logger_args.append(new_target)
                logger.warning(message, *logger_args)
            return f(self, *args, **kwargs)

        return functools.update_wrapper(wraps, f)

    return _deprecated


def api(f: Callable[..., FlaskResponse]) -> Callable[..., FlaskResponse]:
    """
    A decorator to label an endpoint as an API. Catches uncaught exceptions and
    return the response in the JSON format
    """

    def wraps(self: BaseSupersetView, *args: Any, **kwargs: Any) -> FlaskResponse:
        try:
            return f(self, *args, **kwargs)
        except NoAuthorizationError:
            logger.warning("Api failed- no authorization", exc_info=True)
            return json_error_response(get_error_msg(), status=401)
        except Exception as ex:  # pylint: disable=broad-except
            logger.exception(ex)
            return json_error_response(get_error_msg())

    return functools.update_wrapper(wraps, f)


class BaseSupersetView(BaseView):
    @staticmethod
    def json_response(obj: Any, status: int = 200) -> FlaskResponse:
        return Response(
            json.dumps(obj, default=json.json_int_dttm_ser, ignore_nan=True),
            status=status,
            content_type="application/json; charset=utf-8",
        )

    def render_app_template(
        self,
        extra_bootstrap_data: dict[str, Any] | None = None,
        entry: str | None = "spa",
        **template_kwargs: Any,
    ) -> FlaskResponse:
        """
        Render spa.html template with standardized context including spinner logic.

        This centralizes all spa.html rendering to ensure consistent spinner behavior
        and reduce code duplication across view methods.

        Args:
            extra_bootstrap_data: Additional data for frontend bootstrap payload
            entry: Entry point name (spa, explore, embedded)
            **template_kwargs: Additional template variables

        Returns:
            Flask response from render_template
        """
        context = get_spa_template_context(
            entry, extra_bootstrap_data, **template_kwargs
        )
        return self.render_template("superset/spa.html", **context)


def get_environment_tag() -> dict[str, Any]:
    # Whether flask is in debug mode (--debug)
    debug = app.config["DEBUG"]

    # Getting the configuration option for ENVIRONMENT_TAG_CONFIG
    env_tag_config = app.config["ENVIRONMENT_TAG_CONFIG"]

    # These are the predefined templates define in the config
    env_tag_templates = env_tag_config.get("values")

    # This is the environment variable name from which to select the template
    # default is SUPERSET_ENV (from FLASK_ENV in previous versions)
    env_envvar = env_tag_config.get("variable")

    # this is the actual name we want to use
    env_name = os.environ.get(env_envvar)

    if not env_name or env_name not in env_tag_templates.keys():
        env_name = "debug" if debug else None

    env_tag = env_tag_templates.get(env_name)
    return env_tag or {}


def menu_data(user: User) -> dict[str, Any]:
    # The archived view inherits BaseSupersetView from this module.
    from superset.views.archived_assets import can_access_recently_archived

    languages = {
        lang: {**appbuilder.languages[lang], "url": appbuilder.get_url_for_locale(lang)}
        for lang in appbuilder.languages
    }

    if callable(brand_text := app.config["LOGO_RIGHT_TEXT"]):
        brand_text = brand_text()

    # Get centralized version metadata. Precise build details (git SHA and
    # build number) let a viewer map the deployment to a specific commit/build,
    # so expose them only to admins unless the deployment opts in via
    # EXPOSE_BUILD_DETAILS_TO_USERS. The release version string is always shown.
    expose_build_details = (
        app.config["EXPOSE_BUILD_DETAILS_TO_USERS"] or security_manager.is_admin()
    )
    version_metadata = visible_version_metadata(
        get_version_metadata(), expose_build_details
    )

    return {
        "menu": appbuilder.menu.get_data(),
        "brand": {
            "path": app.config["LOGO_TARGET_PATH"] or url_for("Superset.welcome"),
            "icon": appbuilder.app_icon,
            "alt": appbuilder.app_name,
            "tooltip": app.config["LOGO_TOOLTIP"],
            "text": brand_text,
            "hide_logo": app.config.get("HIDE_NAVBAR_LOGO", False),
        },
        "environment_tag": get_environment_tag(),
        "navbar_right": {
            "can_access_recently_archived": can_access_recently_archived(),
            # show the watermark if the default app icon has been overridden
            "show_watermark": ("superset-logo-horiz" not in appbuilder.app_icon),
            "bug_report_url": app.config["BUG_REPORT_URL"],
            "bug_report_icon": app.config["BUG_REPORT_ICON"],
            "bug_report_text": app.config["BUG_REPORT_TEXT"],
            "documentation_url": app.config["DOCUMENTATION_URL"],
            "documentation_icon": app.config["DOCUMENTATION_ICON"],
            "documentation_text": app.config["DOCUMENTATION_TEXT"],
            "version_string": version_metadata.get("version_string"),
            "version_sha": version_metadata.get("version_sha"),
            "build_number": version_metadata.get("build_number"),
            "languages": languages,
            "show_language_picker": len(languages) > 1,
            "user_is_anonymous": user.is_anonymous,
            "user_info_url": (
                None if is_feature_enabled("MENU_HIDE_USER_INFO") else "/user_info/"
            ),
            "user_logout_url": appbuilder.get_url_for_logout,
            "user_login_url": appbuilder.get_url_for_login,
            "locale": session.get("locale", "en"),
        },
    }


def _merge_theme_dicts(base: dict[str, Any], overlay: dict[str, Any]) -> dict[str, Any]:
    """
    Recursively merge overlay theme dict into base theme dict.
    Arrays and non-dict values are replaced, not merged.
    """
    result = base.copy()
    for key, value in overlay.items():
        if isinstance(result.get(key), dict) and isinstance(value, dict):
            result[key] = _merge_theme_dicts(result[key], value)
        else:
            result[key] = value
    return result


def _load_theme_from_model(
    theme_model: ThemeModel | None,
    fallback_theme: Theme | None,
    theme_type: ThemeMode,
) -> Theme | None:
    """Load and parse theme from database model, merging with config theme as base."""
    if theme_model:
        try:
            db_theme = json.loads(theme_model.json_data)
            if fallback_theme:
                merged = _merge_theme_dicts(dict(fallback_theme), db_theme)
                return cast(Theme, merged)
            return db_theme
        except json.JSONDecodeError:
            logger.error(
                "Invalid JSON in system %s theme %s", theme_type.value, theme_model.id
            )
            return fallback_theme
    return fallback_theme


def _process_theme(theme: Theme | None, theme_type: ThemeMode) -> Theme:
    """Process and validate a theme, returning an empty dict if invalid."""
    if theme is None or theme == {}:
        # When config theme is None or empty, don't provide a custom theme
        # The frontend will use base theme only
        return {}
    elif not is_valid_theme(cast(dict[str, Any], theme)):
        logger.warning(
            "Invalid %s theme configuration: %s, clearing it",
            theme_type.value,
            theme,
        )
        return {}
    return theme or {}


def get_theme_bootstrap_data() -> dict[str, Any]:
    """
    Returns the theme data to be sent to the client.
    """
    # Check if UI theme administration is enabled
    enable_ui_admin = app.config.get("ENABLE_UI_THEME_ADMINISTRATION", False)

    # Get config themes, deep-merging partial user overrides with built-in defaults
    # so that unspecified token fields fall back gracefully.
    config_theme_default = get_config_value("THEME_DEFAULT")
    if config_theme_default:
        config_theme_default = _merge_theme_dicts(
            dict(_THEME_DEFAULT_BASE), dict(config_theme_default)
        )
    config_theme_dark = get_config_value("THEME_DARK")
    if config_theme_dark:
        config_theme_dark = _merge_theme_dicts(
            dict(_THEME_DARK_BASE), dict(config_theme_dark)
        )

    if enable_ui_admin:
        # Try to load themes from database
        default_theme_model = ThemeDAO.find_system_default()

        # Parse theme JSON from database models
        default_theme = _load_theme_from_model(
            default_theme_model, config_theme_default, ThemeMode.DEFAULT
        )
        # Leaving ``THEME_DARK`` unset (``None``, or empty like every other
        # theme slot in this module) is the documented way to force a single
        # theme on all users, so it also has to win over a system dark theme set
        # through the UI: the frontend derives "dark mode is unavailable" from an
        # empty dark slot, and a leftover system dark theme would otherwise keep
        # the theme mode selector and OS preference detection alive.
        dark_theme = (
            _load_theme_from_model(
                ThemeDAO.find_system_dark(), config_theme_dark, ThemeMode.DARK
            )
            if config_theme_dark
            else None
        )
    else:
        # UI theme administration disabled - use config-based themes
        default_theme = config_theme_default
        dark_theme = config_theme_dark

    # Process and validate themes
    default_theme = _process_theme(default_theme, ThemeMode.DEFAULT)
    dark_theme = _process_theme(dark_theme, ThemeMode.DARK)

    # Force each theme to carry the algorithm of the slot it fills, so a light
    # theme assigned to the dark slot (or vice versa) still renders consistently
    default_theme = enforce_theme_algorithm(default_theme, ThemeMode.DEFAULT)
    dark_theme = enforce_theme_algorithm(dark_theme, ThemeMode.DARK)

    return {
        "theme": {
            "default": default_theme,
            "dark": dark_theme,
            "defaultMode": app.config["THEME_DEFAULT_MODE"],
            "enableUiThemeAdministration": enable_ui_admin,
        }
    }


def get_default_spinner_svg() -> str | None:
    """
    Load and cache the default spinner SVG content from backend templates.

    Returns:
        str | None: SVG content as string, or None if file not found
    """
    # Path to backend templates SVG file
    svg_path = os.path.join(
        os.path.dirname(__file__),
        "..",
        "templates",
        "superset",
        "loading.svg",
    )

    try:
        with open(svg_path, "r", encoding="utf-8") as f:
            return f.read().strip()
    except (OSError, UnicodeDecodeError) as e:
        logger.warning("Could not load default spinner SVG: %s", e)
        return None


def _get_user_subjects(user_id: int | None) -> list[int]:
    """Return subject IDs for the current user, or empty list."""
    if user_id is None:
        return []
    try:
        from superset.subjects.utils import get_user_subject_ids

        return get_user_subject_ids(user_id)
    except Exception:
        logger.warning("Could not load current user subject IDs", exc_info=True)
        return []


def _get_user_subject_id(user_id: int | None) -> int | None:
    """Return the USER-type subject ID for the current user."""
    if user_id is None:
        return None
    try:
        from superset.subjects.utils import get_user_subject

        subject = get_user_subject(user_id)
        return subject.id if subject else None
    except Exception:
        logger.warning("Could not load current user subject ID", exc_info=True)
        return None


def _get_frontend_config_value(key: str) -> Any:
    """Get frontend config value, converting sets to lists for JSON compatibility."""
    val = app.config.get(key)
    if key == "SEMANTIC_LAYER_DOCUMENTATION_URL":
        return _semantic_layer_documentation_url(val)
    if isinstance(val, set):
        return list(val)
    return val


def _semantic_layer_documentation_url(value: object) -> str | None:
    """Expose only absolute HTTP(S) setup links without URL credentials."""
    if value is None:
        return None
    if isinstance(value, str) and value and not re.search(r"[\s\x00-\x1f\x7f]", value):
        try:
            parsed: SplitResult = urlsplit(value)
            port: int | None = parsed.port
            if (
                parsed.scheme.lower() in ("http", "https")
                and parsed.hostname
                and parsed.username is None
                and parsed.password is None
                and (port is None or port > 0)
            ):
                return value
        except ValueError:
            pass
    logger.warning("Dropped invalid SEMANTIC_LAYER_DOCUMENTATION_URL")
    return None


def _soft_delete_conf() -> dict[str, Any]:
    """Return the retention window to advertise to the client, if any.

    Resolved rather than read from config: an operator can change the window at
    runtime with ``superset deletion-retention set_window``, which persists to
    a shared key taking precedence over the config seed unless an authoritative
    host policy is installed. Passing the config
    value through would tell users they have longer to recover an object than
    the purge task will actually allow.

    An empty mapping means "say nothing about a window" — either the feature is
    off, so no deployment pays for a lookup it cannot use, or the lookup failed.
    A display detail must never be the reason a page fails to bootstrap.
    """
    if not is_feature_enabled("SOFT_DELETE"):
        return {}
    try:
        return {"SOFT_DELETE_RETENTION_DAYS": resolve_retention_window()}
    except Exception:  # pylint: disable=broad-except
        # resolve_retention_window() issues a real key_value SELECT, so a
        # failure can leave the request's session in a failed-transaction
        # state. Swallowing the error without rolling back would make the
        # *next* unrelated query in this request fail with
        # PendingRollbackError, attributing the fault to whatever ran after
        # rather than to this lookup.
        db.session.rollback()  # pylint: disable=consider-using-transaction
        logger.warning(
            "Could not resolve the soft-delete retention window for the client "
            "bootstrap; the delete modal will omit the recovery window.",
            exc_info=True,
        )
        return {}


def _notification_methods() -> list[ReportRecipientType]:
    """Expose configured delivery methods without deployment credentials."""
    methods = [ReportRecipientType.EMAIL, ReportRecipientType.WEBHOOK]
    if app.config.get("SLACK_API_TOKEN"):
        methods = [
            ReportRecipientType.EMAIL,
            ReportRecipientType.SLACK,
            ReportRecipientType.SLACKV2,
            ReportRecipientType.WEBHOOK,
        ]
    if configured_teams() is not None:
        methods.append(ReportRecipientType.TEAMS)
    return methods


@cache_manager.cache.memoize(timeout=60)
def cached_common_bootstrap_data(  # pylint: disable=unused-argument
    user_id: int | None, locale: str | None
) -> dict[str, Any]:
    """Common data always sent to the client

    The function is memoized as the return value only changes when user permissions
    or configuration values change.
    """

    # should not expose API TOKEN to frontend
    frontend_config = {k: _get_frontend_config_value(k) for k in FRONTEND_CONF_KEYS}
    frontend_config["EXCEL_EXPORT_STORAGE_CONFIGURED"] = (
        is_background_export_available()
    )
    # The uncapped-export actions are hidden unless the deployment can
    # actually deliver one, so the flag alone never offers a dead menu item.
    # A guest or anonymous session has no address to email the link to, and
    # enqueueing refuses it, so the items would be dead for them too.
    frontend_config["FULL_DATA_EXPORT_AVAILABLE"] = (
        is_full_export_enabled() and user_id is not None
    )

    frontend_config.update(_soft_delete_conf())

    frontend_config["ALERT_REPORTS_NOTIFICATION_METHODS"] = _notification_methods()

    # verify client has google sheets installed
    available_specs = get_available_engine_specs()
    frontend_config["HAS_GSHEETS_INSTALLED"] = (
        GSheetsEngineSpec in available_specs
        and bool(available_specs[GSheetsEngineSpec])
    )

    if isinstance(locale, str):
        normalized = locale.replace("-", "_")
        languages = app.config.get("LANGUAGES") or {}
        # Preserve region-specific locales (e.g. zh_TW, pt_BR) when they are
        # configured as distinct language packs; otherwise fall back to the
        # base language code.
        if normalized in languages:
            language = normalized
        else:
            language = normalized.split("_")[0]
    else:
        language = app.config.get("BABEL_DEFAULT_LOCALE", "en")
    auth_type = app.config["AUTH_TYPE"]
    auth_user_registration = app.config["AUTH_USER_REGISTRATION"]
    frontend_config["AUTH_USER_REGISTRATION"] = auth_user_registration
    should_show_recaptcha = auth_user_registration and (
        auth_type not in (AUTH_LDAP, AUTH_OAUTH, AUTH_SAML)
    )

    if auth_user_registration:
        frontend_config["AUTH_USER_REGISTRATION_ROLE"] = app.config[
            "AUTH_USER_REGISTRATION_ROLE"
        ]
    recaptcha_public_key = app.config.get("RECAPTCHA_PUBLIC_KEY")
    if should_show_recaptcha and recaptcha_public_key:
        frontend_config["RECAPTCHA_PUBLIC_KEY"] = recaptcha_public_key

    frontend_config["AUTH_TYPE"] = auth_type
    frontend_config["PASSWORD_RECOVERY_ENABLED"] = password_recovery.is_enabled()
    if auth_type == AUTH_OAUTH:
        oauth_providers = []
        for provider in appbuilder.sm.oauth_providers:
            oauth_providers.append(
                {
                    "name": provider["name"],
                    "icon": provider["icon"],
                }
            )
        frontend_config["AUTH_PROVIDERS"] = oauth_providers
    elif auth_type == AUTH_SAML:
        saml_providers = []
        for provider in appbuilder.sm.saml_providers:
            saml_providers.append(
                {
                    "name": provider["name"],
                    "icon": provider.get("icon", "fa-sign-in"),
                }
            )
        frontend_config["AUTH_PROVIDERS"] = saml_providers

    bootstrap_data = {
        "application_root": app.config["APPLICATION_ROOT"],
        "static_assets_prefix": app.config["STATIC_ASSETS_PREFIX"],
        "conf": frontend_config,
        "locale": language,
        "d3_format": app.config.get("D3_FORMAT"),
        "d3_time_format": app.config.get("D3_TIME_FORMAT"),
        "currencies": app.config.get("CURRENCIES"),
        "deckgl_tiles": app.config.get("DECKGL_BASE_MAP"),
        "feature_flags": get_feature_flags(),
        "extra_sequential_color_schemes": app.config["EXTRA_SEQUENTIAL_COLOR_SCHEMES"],
        "extra_categorical_color_schemes": app.config[
            "EXTRA_CATEGORICAL_COLOR_SCHEMES"
        ],
        "extra_theme_tokens": app.config["EXTRA_THEME_TOKENS"],
        "menu_data": menu_data(g.user),
        "pdf_compression_level": app.config["PDF_COMPRESSION_LEVEL"],
        "user_subject_id": _get_user_subject_id(user_id),
        "user_subjects": _get_user_subjects(user_id),
    }

    bootstrap_data.update(app.config["COMMON_BOOTSTRAP_OVERRIDES_FUNC"](bootstrap_data))

    return bootstrap_data


def common_bootstrap_payload(gate_realtime: bool = True) -> dict[str, Any]:
    """
    Common bootstrap data for the current user and locale.

    :param gate_realtime: report ``WEBSOCKET_ENABLE`` only when the current user
        holds the realtime permission. Pages rendered before their principal is
        known (the embedded shell, whose guest authenticates afterwards) pass
        ``False`` to carry the configured value; the ticket endpoint then decides
        whether that principal gets a socket.
    """
    locale = get_locale()
    # Convert locale to string for proper cache key hashing
    locale_str = str(locale) if locale else None
    payload = dict(cached_common_bootstrap_data(utils.get_user_id(), locale_str))
    # Resolved outside the memoized payload: the themes come from config values
    # that a deployment may compute per request (``get_config_value`` calls a
    # callable), and the cache key is only the user and the locale, so a cached
    # slice can be the one built for a different request.
    payload.update(get_theme_bootstrap_data())
    frontend_config = payload.get("conf")
    if (
        gate_realtime
        and isinstance(frontend_config, dict)
        and frontend_config.get("WEBSOCKET_ENABLE")
    ):
        payload["conf"] = {
            **frontend_config,
            "WEBSOCKET_ENABLE": can_access_realtime_notifications(),
        }
    # The language pack itself is NOT embedded in the payload: spa.html loads
    # it through the content-addressed /language_pack/<lang>/<version>/script.js
    # tag before the entry bundle, keeping HTML small while still configuring
    # the translator synchronously (upstream issue #35330). A pack provided via
    # COMMON_BOOTSTRAP_OVERRIDES_FUNC (the historical workaround) is respected
    # and takes precedence over the script tag.
    payload.setdefault("language_pack", None)
    return payload


def get_language_pack_template_context(common: dict[str, Any]) -> dict[str, Any]:
    """Template vars controlling how spa.html delivers the language pack.

    ``common`` is the already-built common bootstrap payload for the request
    (passed in rather than re-derived, so callers that assembled or mocked
    their own payload stay consistent with what the template sees).

    Three mutually exclusive outcomes:
    - English (or no locale): no script tag, nothing to stash.
    - Operator supplied a pack via COMMON_BOOTSTRAP_OVERRIDES_FUNC: no script
      tag; spa.html stashes the bootstrap pack on window instead.
    - Otherwise: emit the content-addressed script URL so the browser can
      cache the pack as immutable and cache-bust on translation changes.
    """
    language = common.get("locale")
    if not language or language == "en":
        return {"language_pack_src": None, "language_pack_inline": False}
    # Truthiness (not `is not None`) is intentional: an empty `{}` override
    # is not a usable pack (the JS-side stash treats `{}` as truthy and would
    # crash the translator), so it falls through to the versioned script tag
    # like "no override" would.
    if common.get("language_pack"):
        return {"language_pack_src": None, "language_pack_inline": True}
    version = get_language_pack_version(language)
    return {
        "language_pack_src": (
            url_for(
                "Superset.language_pack_script",
                lang=language,
                version=version,
            )
            if version
            else None
        ),
        "language_pack_inline": False,
    }


def get_spa_payload(extra_data: dict[str, Any] | None = None) -> dict[str, Any]:
    """Generate standardized payload for spa.html template rendering.

    Centralizes the common payload structure used across all spa.html renders.

    Args:
        extra_data: Additional data to include in payload

    Returns:
        dict[str, Any]: Complete payload for spa.html template
    """
    payload = {
        "user": bootstrap_user_data(g.user, include_perms=True),
        "common": common_bootstrap_payload(),
        **(extra_data or {}),
    }
    return payload


def _ensure_static_assets_prefix(url_or_path: str) -> str:
    """Add the configured static asset prefix to root-relative asset paths."""
    static_assets_prefix = app.config.get("STATIC_ASSETS_PREFIX", "")

    if (
        url_or_path.startswith("//")
        or not url_or_path.startswith("/")
        or not static_assets_prefix
    ):
        return url_or_path

    normalized_prefix = static_assets_prefix.rstrip("/")
    if normalized_prefix and (
        url_or_path == normalized_prefix
        or url_or_path.startswith(f"{normalized_prefix}/")
    ):
        return url_or_path

    return f"{normalized_prefix}{url_or_path}"


def _svg_to_data_uri(svg: str | None) -> str | None:
    """Encode SVG markup as a base64 data URI, or ``None`` if no SVG is given.

    A malformed theme (hand-edited config or a stale database row) could
    supply a truthy non-string value here; treat that as absent rather than
    raising, since raising would 500 every SPA render.
    """
    if not isinstance(svg, str) or not svg:
        return None
    return "data:image/svg+xml;base64," + base64.b64encode(svg.encode("utf-8")).decode(
        "ascii"
    )


def get_spa_template_context(
    entry: str | None = "spa",
    extra_bootstrap_data: dict[str, Any] | None = None,
    **template_kwargs: Any,
) -> dict[str, Any]:
    """Generate standardized template context for spa.html rendering.

    Centralizes spa.html template context to eliminate duplication while
    preserving Flask-AppBuilder context requirements.

    Args:
        entry: Entry point name (spa, explore, embedded)
        extra_bootstrap_data: Additional data for frontend bootstrap payload
        **template_kwargs: Additional template variables

    Returns:
        dict[str, Any]: Template context for spa.html
    """
    payload = get_spa_payload(extra_bootstrap_data)

    # Deep copy theme data to avoid mutating cached bootstrap payload
    theme_data = copy.deepcopy(payload.get("common", {}).get("theme", {}))
    default_theme = theme_data.get("default", {})
    dark_theme = theme_data.get("dark", {})

    # Apply brandAppName fallback to both default and dark themes
    # Priority: theme brandAppName > APP_NAME config > "Superset" default
    app_name_from_config = app.config.get("APP_NAME", "Superset")
    for theme_config in [default_theme, dark_theme]:
        if not theme_config:
            continue
        # Get or create token dict
        if "token" not in theme_config:
            theme_config["token"] = {}
        theme_tokens = theme_config["token"]

        if (
            not theme_tokens.get("brandAppName")
            or theme_tokens.get("brandAppName") == "Superset"
        ):
            # If brandAppName not set or is default, check if APP_NAME customized
            if app_name_from_config != "Superset":
                # User has customized APP_NAME, use it as brandAppName
                theme_tokens["brandAppName"] = app_name_from_config

        brand_spinner_url = theme_tokens.get("brandSpinnerUrl")
        if isinstance(brand_spinner_url, str) and brand_spinner_url:
            theme_tokens["brandSpinnerUrl"] = _ensure_static_assets_prefix(
                brand_spinner_url
            )

    # Write the modified theme data back to payload
    if "common" not in payload:
        payload["common"] = {}
    payload["common"]["theme"] = theme_data

    # Extract theme tokens for template access (after fallback applied)
    # Use the direct reference to ensure we get the modified token dict
    theme_tokens = default_theme.get("token", {}) if default_theme else {}

    # Determine spinner content with precedence: theme SVG > theme URL > default SVG
    spinner_svg = None
    if theme_tokens.get("brandSpinnerSvg"):
        # Use custom SVG from theme
        spinner_svg = theme_tokens["brandSpinnerSvg"]
    elif not theme_tokens.get("brandSpinnerUrl"):
        # No custom URL either, use default SVG
        spinner_svg = get_default_spinner_svg()

    # Serve the spinner as an <img> data URI (see spa.html). SVG loaded via <img>
    # can't execute scripts, so rendering doesn't depend on sanitize_svg_content.
    spinner_svg_data_uri = _svg_to_data_uri(spinner_svg)

    # Determine default title using the (potentially updated) brandAppName
    default_title = theme_tokens.get("brandAppName", "Superset")

    # Extract dark theme background for the initial page load CSS.
    dark_theme_tokens = dark_theme.get("token", {}) if dark_theme else {}
    dark_theme_bg = dark_theme_tokens.get("colorBgBase", "#000") if dark_theme else None

    return {
        "entry": entry,
        "bootstrap_data": json.dumps(
            payload, default=json.pessimistic_json_iso_dttm_ser
        ),
        "theme_tokens": theme_tokens,
        "dark_theme_bg": dark_theme_bg,
        "spinner_svg_data_uri": spinner_svg_data_uri,
        "default_title": default_title,
        **get_language_pack_template_context(payload.get("common") or {}),
        **template_kwargs,
    }


class SupersetModelView(ModelView):
    page_size = 100

    def render_app_template(self) -> FlaskResponse:
        context = get_spa_template_context()
        return self.render_template("superset/spa.html", **context)


class DeleteMixin:  # pylint: disable=too-few-public-methods
    def _delete(self: BaseView, primary_key: int) -> None:
        """
        Delete function logic, override to implement different logic
        deletes the record with primary_key = primary_key

        :param primary_key:
            record primary key to delete
        """
        item = self.datamodel.get(primary_key, self._base_filters)
        if not item:
            abort(404)
        try:
            self.pre_delete(item)
        except Exception as ex:  # pylint: disable=broad-except
            logger.error("Pre-delete error: %s", str(ex))
        else:
            view_menu = security_manager.find_view_menu(item.get_perm())
            pvs = (
                db.session.query(security_manager.permissionview_model)
                .filter_by(view_menu=view_menu)
                .all()
            )

            if self.datamodel.delete(item):
                self.post_delete(item)

                for pv in pvs:
                    db.session.delete(pv)

                if view_menu:
                    db.session.delete(view_menu)

                db.session.commit()  # pylint: disable=consider-using-transaction

            self.update_redirect()

    @action(
        "muldelete", __("Delete"), __("Delete all Really?"), "fa-trash", single=False
    )
    def muldelete(self: BaseView, items: list[Model]) -> FlaskResponse:
        if not items:
            abort(404)
        for item in items:
            try:
                self.pre_delete(item)
            except Exception as ex:  # pylint: disable=broad-except
                logger.error("Pre-delete error: %s", str(ex))
            else:
                self._delete(item.id)
        self.update_redirect()
        return redirect(self.get_redirect())


class DatasourceFilter(BaseFilter):  # pylint: disable=too-few-public-methods
    def apply(self, query: Query, value: Any) -> Query:
        if security_manager.can_access_all_datasources():
            return query
        query = query.join(
            models.Database,
            models.Database.id == self.model.database_id,
        )
        access_filter = get_dataset_access_filters(self.model)
        # Editors see their own datasets regardless of datasource grants:
        # ``raise_for_access`` counts editorship as datasource access (the
        # dataset-owner grant from #20382), so the list matches what the
        # editor can already open. This covers live rows and, when a
        # deleted-state rison filter has opted the request in to seeing
        # soft-deleted rows, the editor's own trash (the restore audience
        # is editors/admins). Guest-token principals are never editors
        # (``is_editor``), so they get no leg here.
        editors = getattr(self.model, "editors", None)
        user_id = utils.get_user_id()
        if editors is not None and user_id and not security_manager.is_guest_user():
            from superset.subjects.models import Subject  # noqa: PLC0415
            from superset.subjects.utils import (  # noqa: PLC0415
                get_user_subject_ids_subquery,
            )

            edited = editors.any(Subject.id.in_(get_user_subject_ids_subquery(user_id)))
            return query.filter(or_(access_filter, edited))
        return query.filter(access_filter)


class CsvResponse(Response):
    """
    Response that encodes its body with the configured CSV_EXPORT encoding.

    Werkzeug 3.0 removed ``Response.charset``, which this class relied on,
    so the configured encoding (e.g. the default "utf-8-sig") was silently
    ignored and bodies were always plain utf-8.
    """

    default_mimetype = "text/csv"

    def __init__(self, response: Any = None, *args: Any, **kwargs: Any) -> None:
        if isinstance(response, str):
            encoding = app.config["CSV_EXPORT"].get("encoding", "utf-8")
            response = response.encode(encoding)
        super().__init__(response, *args, **kwargs)


class XlsxResponse(Response):
    """
    Override Response to use xlsx mimetype
    """

    charset = "utf-8"
    default_mimetype = (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )


def bind_field(
    _: Any, form: DynamicForm, unbound_field: UnboundField, options: dict[Any, Any]
) -> Field:
    """
    Customize how fields are bound by stripping all whitespace.

    :param form: The form
    :param unbound_field: The unbound field
    :param options: The field options
    :returns: The bound field
    """

    filters = unbound_field.kwargs.get("filters", [])
    filters.append(lambda x: x.strip() if isinstance(x, str) else x)
    return unbound_field.bind(form=form, filters=filters, **options)


FlaskForm.Meta.bind_field = bind_field
