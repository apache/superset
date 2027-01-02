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
"""The main config file for Superset

All configuration in this file can be overridden by providing a superset_config
in your PYTHONPATH as there is a ``from superset_config import *``
at the end of this file.
"""

# mypy: ignore-errors
# pylint: disable=too-many-lines
from __future__ import annotations

import hashlib
import importlib.util
import json
import logging
import os
import re
import sys
from collections import OrderedDict
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from datetime import timedelta
from email.mime.multipart import MIMEMultipart
from importlib.resources import files
from typing import Any, Literal, Optional, TYPE_CHECKING, TypedDict

import click
from celery.schedules import crontab
from flask import Blueprint
from flask_appbuilder.security.manager import AUTH_DB
from flask_caching.backends.base import BaseCache
from pandas import Series
from pandas._libs.parsers import STR_NA_VALUES
from sqlalchemy.engine.url import URL
from sqlalchemy.orm import Session
from sqlalchemy.orm.query import Query
from sqlalchemy.sql.expression import Select, Subquery

from superset.advanced_data_type.plugins.internet_address import internet_address
from superset.advanced_data_type.plugins.internet_port import internet_port
from superset.advanced_data_type.types import AdvancedDataType
from superset.constants import (
    CHANGE_ME_GUEST_TOKEN_JWT_SECRET,
    CHANGE_ME_SECRET_KEY,
    CHANGE_ME_WEBSOCKET_JWT_SECRET,
)
from superset.jinja_context import BaseTemplateProcessor
from superset.key_value.types import JsonKeyValueCodec
from superset.stats_logger import DummyStatsLogger
from superset.subjects.types import SubjectType
from superset.superset_typing import CacheConfig
from superset.tasks.types import ExecutorType
from superset.themes.types import Theme
from superset.utils import core as utils
from superset.utils.encrypt import SQLAlchemyUtilsAdapter
from superset.utils.export_storage import ExportStorage
from superset.utils.log import DBEventLogger
from superset.utils.logging_configurator import DefaultLoggingConfigurator
from superset.utils.version import get_dev_env_label

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from flask_appbuilder.security.sqla import models
    from sqlglot import Dialect, Dialects  # pylint: disable=disallowed-sql-import

    from superset.connectors.sqla.models import SqlaTable
    from superset.models.core import Database
    from superset.models.dashboard import Dashboard
    from superset.models.slice import Slice

    DialectExtensions = dict[str, Dialects | type[Dialect]]

# Realtime stats logger, a StatsD implementation exists
STATS_LOGGER = DummyStatsLogger()

# When True, the existing chart_data.cache.* / chart_data.query.* metrics carry a
# ``chart_id`` tag, only if the logger sets ``supports_tags``. No new metric names.
STATS_LOGGER_CACHE_DETAIL = False

# By default will log events to the metadata database with `DBEventLogger`
# Note that you can use `StdOutEventLogger` for debugging
# Note that you can write your own event logger by extending `AbstractEventLogger`
# https://github.com/apache/superset/blob/master/superset/utils/log.py
EVENT_LOGGER = DBEventLogger()

SUPERSET_LOG_VIEW = True

# This config is used to enable/disable the following security menu items:
# List Users, List Roles, List Groups
SUPERSET_SECURITY_VIEW_MENU = True

BASE_DIR = str(files("superset"))
if "SUPERSET_HOME" in os.environ:
    DATA_DIR = os.environ["SUPERSET_HOME"]
else:
    DATA_DIR = os.path.expanduser("~/.superset")

# Optional globally unique workspace identity, overriding database address scope.
# Web, Celery and MCP must resolve the same value for the same workspace.
# A callable may return the active tenant's stable namespace per session.
SEMANTIC_LAYER_CACHE_NAMESPACE: str | Callable[[], str] = ""

# ---------------------------------------------------------
# Superset specific config
# ---------------------------------------------------------
VERSION_INFO_FILE = str(files("superset") / "static/version_info.json")
PACKAGE_JSON_FILE = str(files("superset") / "static/assets/package.json")


# Multiple favicons can be specified here. The "href" property
# is mandatory, but "sizes," "type," and "rel" are optional.
# For example:
# {
#     "href":path/to/image.png",
#     "sizes": "16x16",
#     "type": "image/png"
#     "rel": "icon"
# },
FAVICONS = [{"href": "/static/assets/images/favicon.png"}]
PDF_COMPRESSION_LEVEL: Literal["NONE", "FAST", "MEDIUM", "SLOW"] = "MEDIUM"


def _try_json_readversion(filepath: str) -> str | None:
    try:
        with open(filepath) as f:
            return json.load(f).get("version")
    except Exception:  # pylint: disable=broad-except
        return None


def _try_json_readsha(filepath: str, length: int) -> str | None:
    try:
        with open(filepath) as f:
            return json.load(f).get("GIT_SHA")[:length]
    except Exception:  # pylint: disable=broad-except
        return None


#
# If True, we will skip the call to load the logger config found in alembic.init
#
ALEMBIC_SKIP_LOG_CONFIG = False

# Depending on the context in which this config is loaded, the
# version_info.json file may or may not be available, as it is
# generated on install via setup.py. In the event that we're
# actually running Superset, we will have already installed,
# therefore it WILL exist. When unit tests are running, however,
# it WILL NOT exist, so we fall back on reading package.json
VERSION_STRING = _try_json_readversion(VERSION_INFO_FILE) or _try_json_readversion(
    PACKAGE_JSON_FILE
)

VERSION_SHA_LENGTH = 8
VERSION_SHA = _try_json_readsha(VERSION_INFO_FILE, VERSION_SHA_LENGTH)

# Build number is shown in the About section if available. This
# can be replaced at build time to expose build information.
BUILD_NUMBER = None

# Whether to expose precise build details (the git SHA and build number) to
# all users via the "About" section and the bootstrap payload. When False
# (default), these are only included for admins, so non-admin/anonymous viewers
# cannot read the exact commit/build of the deployment. The release version
# string is always included. Enable with SUPERSET_EXPOSE_BUILD_DETAILS.
EXPOSE_BUILD_DETAILS_TO_USERS = utils.cast_to_boolean(
    os.environ.get("SUPERSET_EXPOSE_BUILD_DETAILS", False)
)

# default viz used in chart explorer & SQL Lab explore
DEFAULT_VIZ_TYPE = "table"

# default row limit when requesting chart data
ROW_LIMIT = 50000
# default row limit when requesting samples from datasource in explore view
SAMPLES_ROW_LIMIT = 1000
# default row limit for native filters
NATIVE_FILTER_DEFAULT_ROW_LIMIT = 1000
# max rows retrieved by filter select auto complete
FILTER_SELECT_ROW_LIMIT = 10000

# Upper bound on the number of time-shift comparisons a single chart may request.
# Each comparison spawns an additional query, so this caps the work amplification
# from a single chart request while still allowing generous normal use.
VIZ_TIME_COMPARE_MAX = 50

# Upper bound on the number of sub-slices a deck.gl multi-layer chart may
# aggregate. Each sub-slice issues its own query, so this caps the work
# amplification from a single multi-layer request.
DECK_MULTI_MAX_SLICES = 50

# Upper bound on the page size accepted by the generic DAO list/pagination layer.
# Caps how many rows a single paginated query can request, regardless of the
# requested page size, to keep query result sets bounded.
SQLALCHEMY_DAO_MAX_PAGE_SIZE = 1000

# SupersetClient HTTP retry configuration
# Controls retry behavior for all HTTP requests made through SupersetClient
# This helps handle transient server errors (like 502 Bad Gateway) automatically
SUPERSET_CLIENT_RETRY_ATTEMPTS = 3  # Maximum number of retry attempts
SUPERSET_CLIENT_RETRY_DELAY = 1000  # Initial retry delay in milliseconds
SUPERSET_CLIENT_RETRY_BACKOFF_MULTIPLIER = 2  # Exponential backoff multiplier
SUPERSET_CLIENT_RETRY_MAX_DELAY = 10000  # Maximum retry delay cap in milliseconds
SUPERSET_CLIENT_RETRY_JITTER_MAX = 1000  # Maximum random jitter in milliseconds
# HTTP status codes that should trigger retries (502, 503, 504 gateway errors)
SUPERSET_CLIENT_RETRY_STATUS_CODES = [502, 503, 504]
# default time filter in explore
# values may be "Last day", "Last week", "<ISO date> : now", etc.
DEFAULT_TIME_FILTER = utils.NO_TIME_RANGE

# This is an important setting, and should be lower than your
# [load balancer / proxy / envoy / kong / ...] timeout settings.
# You should also make sure to configure your WSGI server
# (gunicorn, nginx, apache, ...) timeout setting to be <= to this setting
SUPERSET_WEBSERVER_TIMEOUT = int(timedelta(minutes=1).total_seconds())

# this 2 settings are used by dashboard period force refresh feature
# When user choose auto force refresh frequency
# < SUPERSET_DASHBOARD_PERIODICAL_REFRESH_LIMIT
# they will see warning message in the Refresh Interval Modal.
# please check PR #9886
SUPERSET_DASHBOARD_PERIODICAL_REFRESH_LIMIT = 0
SUPERSET_DASHBOARD_PERIODICAL_REFRESH_WARNING_MESSAGE = None

# Manual dashboard refresh can stagger chart data requests across this many
# milliseconds so they do not all hit the backend at the same instant. This
# defaults to 0, which preserves the original behavior where every chart
# request fires at the same time when the user clicks the Refresh dashboard
# button. Set a positive value to opt in to staggering; the frontend then
# uses the larger of this value and the dashboard's stagger_time metadata,
# which itself defaults to 5000 ms when it is not set explicitly. A dashboard
# with stagger_refresh set to false in its metadata skips staggering on the
# manual refresh path entirely, even when this value is positive.
# If the backend does not provide this value at all (an older backend that
# predates the key, or it is set to None), the frontend falls back to a
# built-in default of 5000 ms.
SUPERSET_DASHBOARD_MANUAL_REFRESH_STAGGER_MS: int = 0

SUPERSET_DASHBOARD_POSITION_DATA_LIMIT = 65535
# A manager that overrides raise_for_access receives the complete query context,
# so it turns off the semantic-view chart-data check that otherwise denies before
# provider metadata is loaded.
CUSTOM_SECURITY_MANAGER = None
SQLALCHEMY_TRACK_MODIFICATIONS = False

# ---------------------------------------------------------
# FedRAMP Cryptographic Compliance
# ---------------------------------------------------------

# Hash algorithm used for non-cryptographic purposes (cache keys, thumbnails, etc.)
# Options: 'md5' (legacy), 'sha256'
#
# IMPORTANT: Changing this value will invalidate all existing cached content.
# Cache will re-warm naturally within 24-48 hours.
#
# For FedRAMP compliance, set to 'sha256'
# For backward compatibility with existing deployments, keep as 'md5'
HASH_ALGORITHM: Literal["md5", "sha256"] = "sha256"

# Fallback hash algorithms for UUID lookup (backward compatibility)
# When looking up entries by UUID, try these algorithms after the primary one fails.
# This enables gradual migration from MD5 to SHA-256 without breaking existing entries.
#
# Example: When HASH_ALGORITHM='sha256', lookups will try:
#   1. SHA-256 UUID (primary)
#   2. MD5 UUID (fallback for legacy entries)
#
# Set to empty list to disable fallback (strict mode - only use HASH_ALGORITHM)
HASH_ALGORITHM_FALLBACKS: list[Literal["md5", "sha256"]] = ["md5"]

# ---------------------------------------------------------

# Your App secret key. Make sure you override it on superset_config.py
# or use `SUPERSET_SECRET_KEY` environment variable.
# Use a strong complex alphanumeric string and use a tool to help you generate
# a sufficiently random sequence, ex: openssl rand -base64 42"
SECRET_KEY = os.environ.get("SUPERSET_SECRET_KEY") or CHANGE_ME_SECRET_KEY

# The SQLAlchemy connection string.
SQLALCHEMY_DATABASE_URI = (
    f"""sqlite:///{os.path.join(DATA_DIR, "superset.db")}?check_same_thread=false"""
)

# SQLALCHEMY_DATABASE_URI = 'mysql://myapp@localhost/myapp'
# SQLALCHEMY_DATABASE_URI = 'postgresql://root:password@localhost/myapp'

# This config is exposed through flask-sqlalchemy, and can be used to set your metadata
# database connection settings. You can use this to set arbitrary connection settings
# that may be specific to the database engine you are using.
# Note that you can use this to set the isolation level of your database, as in
# `SQLALCHEMY_ENGINE_OPTIONS = {"isolation_level": "READ COMMITTED"}`
# Also note that we recommend READ COMMITTED for regular operation.
# Find out more here https://flask-sqlalchemy.palletsprojects.com/en/3.1.x/config/
SQLALCHEMY_ENGINE_OPTIONS = {}

# In order to hook up a custom password store for all SQLALCHEMY connections
# implement a function that takes a single argument of type 'sqla.engine.url',
# returns a password and set SQLALCHEMY_CUSTOM_PASSWORD_STORE.
#
# example:
# def lookup_password(url):
#     return 'secret'
# SQLALCHEMY_CUSTOM_PASSWORD_STORE = lookup_password
SQLALCHEMY_CUSTOM_PASSWORD_STORE = None

#
# The EncryptedFieldTypeAdapter is used whenever we're building SqlAlchemy models
# which include sensitive fields that should be app-encrypted BEFORE sending
# to the DB.
#
# Note: the default impl leverages SqlAlchemyUtils' EncryptedType, which defaults
#  to AesEngine that uses AES-128 under the covers using the app's SECRET_KEY
#  as key material. Do note that AesEngine allows for queryability over the
#  encrypted fields.
#
#  To switch the engine used by the default adapter, prefer the
#  ``SQLALCHEMY_ENCRYPTED_FIELD_ENGINE`` knob below (e.g. "aes-gcm"). Defining a
#  custom adapter, as shown next, is only needed for behaviour the built-in
#  engines do not cover:
#
# e.g.:
#
# class AesGcmEncryptedAdapter(
#     AbstractEncryptedFieldAdapter
# ):
#     def create(
#         self,
#         app_config: Optional[Dict[str, Any]],
#         *args: List[Any],
#         **kwargs: Optional[Dict[str, Any]],
#     ) -> TypeDecorator:
#         if app_config:
#             return EncryptedType(
#                 *args, app_config["SECRET_KEY"], engine=AesGcmEngine, **kwargs
#             )
#         raise Exception("Missing app_config kwarg")
#
#
#  SQLALCHEMY_ENCRYPTED_FIELD_TYPE_ADAPTER = AesGcmEncryptedAdapter
SQLALCHEMY_ENCRYPTED_FIELD_TYPE_ADAPTER = (  # pylint: disable=invalid-name
    SQLAlchemyUtilsAdapter
)

# Encryption engine used by the default SQLAlchemyUtilsAdapter for app-encrypted
# fields. Options:
#   "aes"     - AES-CBC (historical default; unauthenticated, queryable)
#   "aes-gcm" - AES-GCM (authenticated encryption; recommended for NEW installs)
# WARNING: changing this on a database that already holds encrypted secrets
# (database passwords, SSH tunnel credentials, OAuth tokens, ...) will make
# those values undecryptable unless they are re-encrypted first. See the
# authenticated-encryption SIP/migration before switching an existing install.
# Leaving this at "aes" logs a startup warning
# (SupersetAppInitializer.check_encryption_engine) pointing at the
# `superset re-encrypt-secrets --engine aes-gcm` migration path.
SQLALCHEMY_ENCRYPTED_FIELD_ENGINE: Literal["aes", "aes-gcm"] = "aes"

# Extends the default SQLGlot dialects with additional dialects
SQLGLOT_DIALECTS_EXTENSIONS: DialectExtensions | Callable[[], DialectExtensions] = {}

# Extra pandas post-processing operations to register alongside the built-in ones.
# Each entry must be a named callable (i.e. have a __name__ attribute) with the
# signature:
#   def my_op(df: pandas.DataFrame, **options: Any) -> pandas.DataFrame
# The function is registered under its __name__ as the operation name. Callables
# without __name__ (e.g. functools.partial, lambda) are silently ignored.
# Example:
#   from mypackage.ops import my_custom_op
#   EXTRA_PANDAS_POSTPROCESSING_OPS = [my_custom_op]
EXTRA_PANDAS_POSTPROCESSING_OPS: list[Callable[..., Any]] = []

# The limit of queries fetched for query search
QUERY_SEARCH_LIMIT = 1000

# Flask-WTF flag for CSRF
WTF_CSRF_ENABLED = True

# Add endpoints that need to be exempt from CSRF protection
WTF_CSRF_EXEMPT_LIST = [
    "superset.charts.data.api.data",
    # Headless query endpoint for token-authenticated API clients, exempted for
    # the same reason as the chart data endpoint above.
    "superset.datasource.api.query",
    "superset.dashboards.api.cache_dashboard_screenshot",
    # Guest-token (embedded) sessions authenticate via the guest token
    # header and carry no CSRF token cookie; without the exemption their
    # export POST is rejected outright. Worst case for a logged-in user is a
    # cross-site forced enqueue of an export they never see (the response is
    # unreadable cross-origin and the link is never exposed).
    "superset.dashboards.api.export_xlsx",
    "superset.views.core.log",
    "superset.views.datasource.views.samples",
    "flask_appbuilder.security.views.acs",
]

# Whether to run the web server in debug mode or not
DEBUG = utils.parse_boolean_string(os.environ.get("FLASK_DEBUG"))
FLASK_USE_RELOAD = True

# Enable profiling of Python calls. Turn this on and append ``?_instrument=1``
# to the page to see the call stack.
PROFILING = False

# Superset allows server-side python stacktraces to be surfaced to the
# user when this feature is on. This may have security implications
# and it's more secure to turn it off in production settings.
SHOW_STACKTRACE = False

# Use all X-Forwarded headers when ENABLE_PROXY_FIX is True.
# When proxying to a different port, set "x_port" to 0 to avoid downstream issues.
ENABLE_PROXY_FIX = False
PROXY_FIX_CONFIG = {"x_for": 1, "x_proto": 1, "x_host": 1, "x_port": 1, "x_prefix": 1}

# Configuration for scheduling queries from SQL Lab.
SCHEDULED_QUERIES: dict[str, Any] = {}

# FAB Rate limiting: this is a security feature for preventing DDOS attacks. The
# feature is on by default to make Superset secure by default, but you should
# fine tune the limits to your needs. You can read more about the different
# parameters here: https://flask-limiter.readthedocs.io/en/stable/configuration.html
RATELIMIT_ENABLED = os.environ.get("SUPERSET_ENV") == "production"
RATELIMIT_APPLICATION = "50 per second"
# How long an evaluated partition value transform stays cached. The probe is a
# synchronous round trip on the chart-query path, so the hit rate is what keeps
# it off the hot path: day-aligned ranges ("Last month") hit constantly,
# second-granularity relative ranges ("Last 24 hours") essentially never.
PARTITION_TRANSFORM_PROBE_CACHE_TIMEOUT = int(timedelta(days=1).total_seconds())

# How long a failed probe is remembered before the warehouse is asked again.
# Short on purpose: long enough that a transform the engine always rejects is not
# re-run on every chart load, short enough that a transient failure costs
# minutes of pruning rather than a day. Set to 0 to retry on every query.
PARTITION_TRANSFORM_PROBE_FAILURE_CACHE_TIMEOUT = int(
    timedelta(minutes=5).total_seconds()
)

# Most distinct inputs one probe evaluates. A chart query has one probe, holding
# the values of all its mirrored filters, and each timestamp counts twice because
# it is also asked as text. Each input is one column of a single SELECT, and engines
# cap the select list (PostgreSQL at 1,664); a wider probe is not run and the query
# does not prune. Set to 0 for no cap.
PARTITION_TRANSFORM_PROBE_MAX_VALUES = 1000

# Seconds a probe may run before it is abandoned and the query does not prune.
# Best effort: enforced with SIGALRM, so only in a main-thread worker. Set to 0
# to disable.
PARTITION_TRANSFORM_PROBE_TIMEOUT = int(timedelta(seconds=10).total_seconds())

# Per-user, per-dataset budget for the partition mapping preview endpoint, which
# fires a real warehouse query from a text input in the dataset editor. Counted
# in a fixed 60-second window; set to 0 to disable.
PARTITION_TRANSFORM_PREVIEW_RATE_LIMIT = 30

AUTH_RATE_LIMITED = True
AUTH_RATE_LIMIT = "5 per second"

# When enabled, users whose account is flagged with ``password_must_change``
# are redirected to their profile page (/user_info/, "Reset my password") until
# they set a new password. Under AUTH_DB the flag is raised whenever an
# administrator creates a user or sets another user's password from the Users
# list.
# Off by default.
ENABLE_FORCE_PASSWORD_CHANGE = False

# Password complexity policy, enforced (via Flask-AppBuilder) across
# self-registration, the user edit/reset forms, and the User REST API.
# The Superset validator requires a minimum length and rejects common
# passwords; tune via AUTH_PASSWORD_MIN_LENGTH / AUTH_PASSWORD_COMMON_BLOCKLIST,
# or replace FAB_PASSWORD_COMPLEXITY_VALIDATOR with your own callable.
from superset.security.password_complexity import (  # noqa: E402
    validate_password_complexity as _validate_password_complexity,
)

FAB_PASSWORD_COMPLEXITY_ENABLED = True
FAB_PASSWORD_COMPLEXITY_VALIDATOR = _validate_password_complexity
AUTH_PASSWORD_MIN_LENGTH = 8
AUTH_PASSWORD_COMMON_BLOCKLIST: list[str] = []

# Self-service "Forgot password?" recovery for AUTH_TYPE = AUTH_DB. Users request
# a reset link by email from the login page; the link carries a single-use token
# that expires after ``token_ttl_minutes``. Off by default: it needs working SMTP
# settings, and links are built from ``base_url`` (falling back to
# WEBDRIVER_BASEURL_USER_FRIENDLY), never from the request, so set it to the
# public HTTPS address users reach Superset at before enabling.
# - token_ttl_minutes: capped at 24 hours (1440); a value that is not a
#   positive whole number falls back to the default.
# - rate_limit: Flask-Limiter limit for both endpoints, per client address
#   (enforced only when RATELIMIT_ENABLED is on).
# - resend_cooldown_seconds: minimum time between two emails to one address.
# Keys left out of an override fall back to these defaults; a value that is not
# a dict at all is logged and treated as unset.
AUTH_PASSWORD_RECOVERY: dict[str, Any] = {
    "enabled": False,
    "token_ttl_minutes": 30,
    "rate_limit": "5 per 15 minutes",
    "resend_cooldown_seconds": 120,
    "base_url": None,
}

# A storage location conforming to the scheme in storage-scheme. See the limits
# library for allowed values: https://limits.readthedocs.io/en/stable/storage.html
# RATELIMIT_STORAGE_URI = "redis://host:port"
# A callable that returns the unique identity of the current request.
# RATELIMIT_REQUEST_IDENTIFIER = flask.Request.endpoint

# ------------------------------
# GLOBALS FOR APP Builder
# ------------------------------
# Uncomment to setup Your App name
APP_NAME = "Superset"

# Specify the App icon
# NOTE: This variable is used to populate THEME_DEFAULT. If you override this in
# superset_config.py, you must also override THEME_DEFAULT to see the change,
# or set THEME_DEFAULT["token"]["brandLogoUrl"] directly.
APP_ICON = "/static/assets/images/superset-logo-horiz.png"

# Specify where clicking the logo would take the user
# Default value of None will take you to '/superset/welcome'
# You can also specify a relative URL e.g. '/superset/welcome' or '/dashboards/list'
# or you can specify a full URL e.g. 'https://foo.bar'
# NOTE: Overriding this in superset_config.py automatically updates the logo link
# (THEME_DEFAULT["token"]["brandLogoHref"]); see sync_theme_logo_href below.
LOGO_TARGET_PATH = None

# When True, hide the navbar logo.
HIDE_NAVBAR_LOGO: bool = False

# Specify tooltip that should appear when hovering over the App Icon/Logo
# NOTE: This variable is deprecated and not used in the new theme system.
LOGO_TOOLTIP = ""

# Specify any text that should appear to the right of the logo
# NOTE: This variable is deprecated and not used in the new theme system.
LOGO_RIGHT_TEXT: Callable[[], str] | str = ""

# APP_ICON_WIDTH is deprecated.
# Use THEME_DEFAULT["token"]["brandLogoHeight"] instead (default: "24px").

# Enables SWAGGER UI for superset openapi spec
# ex: http://localhost:8080/swagger/v1
# Disabled by default so the interactive API documentation surface is opt-in.
# Enable it by setting the SUPERSET_ENABLE_SWAGGER_UI environment variable
# (e.g. for local development) or by overriding FAB_API_SWAGGER_UI in
# superset_config.py.
FAB_API_SWAGGER_UI = utils.cast_to_boolean(
    os.environ.get("SUPERSET_ENABLE_SWAGGER_UI", False)
)

# Enables an APPLICATION_ROOT-aware Swagger UI and OpenAPI spec, for Superset
# deployments served behind a URL prefix (reverse proxy). When True, the spec
# is exposed at ``/api/<version>/_openapi`` and the Swagger UI resolves it
# through APPLICATION_ROOT. Defaults to False (standard FAB Swagger UI).
# ex: http://localhost:8080/<prefix>/swagger/v1
FAB_API_SWAGGER_UI_SUPERSET_APP_ROOT = False

# ----------------------------------------------------
# AUTHENTICATION CONFIG
# ----------------------------------------------------
# The authentication type
# AUTH_DB : Is for database (username/password)
# AUTH_LDAP : Is for LDAP
# AUTH_REMOTE_USER : Is for using REMOTE_USER from web server
AUTH_TYPE = AUTH_DB

# AUTH_ROLE_ADMIN = "Admin"

# Uncomment to setup Public role name, no authentication needed
# AUTH_ROLE_PUBLIC = 'Public'

# Will allow user self registration
# AUTH_USER_REGISTRATION = True

# The default user self registration role
# AUTH_USER_REGISTRATION_ROLE = "Public"

# When using LDAP Auth, setup the LDAP server
# AUTH_LDAP_SERVER = "ldap://ldapserver.new"

# Uncomment to setup OpenID providers example for OpenID authentication
# OPENID_PROVIDERS = [
#    { 'name': 'Yahoo', 'url': 'https://open.login.yahoo.com/' },
#    { 'name': 'Flickr', 'url': 'https://www.flickr.com/<username>' },
# ]
# ---------------------------------------------------
# Roles config
# ---------------------------------------------------
# Grant public role the same set of permissions as for a selected builtin role.
# This is useful if one wants to enable anonymous users to view
# dashboards. Explicit grant on specific datasets is still required.
PUBLIC_ROLE_LIKE: str | None = None

# ---------------------------------------------------
# Babel config for translations
# ---------------------------------------------------
# Setup default language
BABEL_DEFAULT_LOCALE = "en"
# Your application default translation path
BABEL_DEFAULT_FOLDER = "superset/translations"
# The allowed translation for your app
LANGUAGES = {
    "en": {"flag": "us", "name": "English"},
    "es": {"flag": "es", "name": "Spanish"},
    "it": {"flag": "it", "name": "Italian"},
    "fr": {"flag": "fr", "name": "French"},
    "zh": {"flag": "cn", "name": "Chinese"},
    "zh_TW": {"flag": "tw", "name": "Traditional Chinese"},
    "ja": {"flag": "jp", "name": "Japanese"},
    "de": {"flag": "de", "name": "German"},
    "pl": {"flag": "pl", "name": "Polish"},
    "pt": {"flag": "pt", "name": "Portuguese"},
    "pt_BR": {"flag": "br", "name": "Brazilian Portuguese"},
    "ru": {"flag": "ru", "name": "Russian"},
    "ko": {"flag": "kr", "name": "Korean"},
    "cs": {"flag": "cz", "name": "Czech"},
    "sk": {"flag": "sk", "name": "Slovak"},
    "sl": {"flag": "si", "name": "Slovenian"},
    "sr": {"flag": "rs", "name": "Serbian (Cyrillic)"},
    "sr_Latn": {"flag": "rs", "name": "Serbian (Latin)"},
    "lv": {"flag": "lv", "name": "Latvian"},
    "nl": {"flag": "nl", "name": "Dutch"},
    "uk": {"flag": "ua", "name": "Ukrainian"},
    "mi": {"flag": "nz", "name": "Māori"},
    "ro": {"flag": "ro", "name": "Romanian"},
    "ar": {"flag": "sa", "name": "Arabic"},
    "ca": {"flag": "es", "name": "Catalan"},
    "fa": {"flag": "ir", "name": "Persian"},
    "fi": {"flag": "fi", "name": "Finnish"},
    "th": {"flag": "th", "name": "Thai"},
    "tr": {"flag": "tr", "name": "Turkish"},
    "ta": {"flag": "in", "name": "Tamil"},
}
# Turning off i18n by default as translation in most languages are
# incomplete and not well maintained.
LANGUAGES = {}


# Override the default d3 locale format
# Default values are equivalent to
# D3_FORMAT = {
#     "decimal": ".",           # - decimal place string (e.g., ".").
#     "thousands": ",",         # - group separator string (e.g., ",").
#     "grouping": [3],          # - array of group sizes (e.g., [3]), cycled as needed.
#     "currency": ["$", ""]     # - currency prefix/suffix strings (e.g., ["$", ""])
# }
# https://github.com/d3/d3-format/blob/main/README.md#formatLocale
class D3Format(TypedDict, total=False):
    decimal: str
    thousands: str
    grouping: list[int]
    currency: list[str]


D3_FORMAT: D3Format = {}

# Override the default mapbox tiles
# Default values are equivalent to
# DECKGL_BASE_MAP = [
#   ['https://tile.openstreetmap.org/{z}/{x}/{y}.png', 'Streets (OSM)'],
#   ['https://tile.osm.ch/osm-swiss-style/{z}/{x}/{y}.png', 'Topography (OSM)'],
#   ['mapbox://styles/mapbox/streets-v9', 'Streets'],
#   ['mapbox://styles/mapbox/dark-v9', 'Dark'],
#   ['mapbox://styles/mapbox/light-v9', 'Light'],
#   ['mapbox://styles/mapbox/satellite-streets-v9', 'Satellite Streets'],
#   ['mapbox://styles/mapbox/satellite-v9', 'Satellite'],
#   ['mapbox://styles/mapbox/outdoors-v9', 'Outdoors'],
# ]
# for adding your own map tiles, you can use the following format:
# - tile:// + your_personal_url or openstreetmap_url
#   example:
#   DECKGL_BASE_MAP = [
#       ['tile://https://c.tile.openstreetmap.org/{z}/{x}/{y}.png', 'OpenStreetMap']
#    ]
# Enable CORS and set map url in origins option.
# Add also map url in connect-src of TALISMAN_CONFIG variable
DECKGL_BASE_MAP: list[list[str, str]] = None

# Default map renderer for map visualizations that support multiple providers.
# Set to "mapbox" only in deployments that also configure MAPBOX_API_KEY.
DEFAULT_MAP_RENDERER = os.environ.get("DEFAULT_MAP_RENDERER", "maplibre")


# Override the default d3 locale for time format
# Default values are equivalent to
# D3_TIME_FORMAT = {
#     "dateTime": "%x, %X",
#     "date": "%-m/%-d/%Y",
#     "time": "%-I:%M:%S %p",
#     "periods": ["AM", "PM"],
#     "days": ["Sunday", "Monday", "Tuesday", "Wednesday",
#              "Thursday", "Friday", "Saturday"],
#     "shortDays": ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"],
#     "months": ["January", "February", "March", "April",
#                "May", "June", "July", "August",
#                "September", "October", "November", "December"],
#     "shortMonths": ["Jan", "Feb", "Mar", "Apr",
#                     "May", "Jun", "Jul", "Aug",
#                     "Sep", "Oct", "Nov", "Dec"]
# }
# https://github.com/d3/d3-time-format/tree/main#locales
class D3TimeFormat(TypedDict, total=False):
    date: str
    dateTime: str
    time: str
    periods: list[str]
    days: list[str]
    shortDays: list[str]
    months: list[str]
    shortMonths: list[str]


D3_TIME_FORMAT: D3TimeFormat = {}

CURRENCIES = ["USD", "EUR", "GBP", "INR", "MXN", "JPY", "CNY"]

# ---------------------------------------------------
# Feature flags
# ---------------------------------------------------
# Feature flags control optional functionality in Superset. They can be set in
# superset_config.py to override the defaults below.
#
# Example: FEATURE_FLAGS = { 'ALERT_REPORTS': True }
#
# Each flag is annotated with:
#   @lifecycle: development | testing | stable | deprecated
#   @docs: URL to documentation (optional)
#   @category: runtime_config | path_to_deprecation (for stable flags)
#
# Lifecycle meanings:
#   - development: Unfinished, for dev environments only
#   - testing: Complete but being validated, may have bugs
#   - stable: Production-ready, tested and supported
#   - deprecated: Will be removed in a future major release

# Whether this process registers the MCP *host tools* at startup. Registering
# them imports the MCP service app, which has a real per-process memory cost, and
# only processes that serve MCP (the web app and the standalone MCP service) need
# them. Deployments can set this to False for processes that never serve MCP (e.g.
# Celery workers) to avoid that cost.
#
# This gates only host-tool registration. The MCP decorators (@tool/@prompt) are
# always registered regardless of this flag, so extensions that apply them at
# import time keep working in every process.
CORE_MCP_HOST_TOOLS_ENABLED = True

DEFAULT_FEATURE_FLAGS: dict[str, bool] = {
    # =================================================================
    # IN DEVELOPMENT
    # =================================================================
    # These features are considered unfinished and should only be used
    # on development environments.
    # -----------------------------------------------------------------
    # Enables Table V2 (AG Grid) viz plugin
    # @lifecycle: development
    "AG_GRID_TABLE_ENABLED": False,
    # Enables the per-schedule "Run As" fields in Alerts & Reports (SIP-209).
    # When enabled, each alert/report records which user's credentials (RBAC,
    # database OAuth2 tokens) are used at execution time, and alerts can specify
    # a distinct user for the alert condition query. Admins can pick any user;
    # non-admins are restricted to their own account. Schedules without a value
    # keep using the ALERT_REPORTS_EXECUTORS resolution.
    # @lifecycle: development
    "ALERT_REPORT_DYNAMIC_EXECUTOR": False,
    # Enables translation of user-authored asset metadata (chart names and
    # dashboard titles, plus SQL-templated strings wrapped in ``{{ i18n() }}``)
    # via the configurable ``TRANSLATION_HOOK``. Only takes effect when more
    # than one language is configured in ``LANGUAGES``. See SIP-161.
    # @lifecycle: development
    "ENABLE_I18N_ASSET_TRANSLATIONS": False,
    # Enables experimental tabs UI for Alerts and Reports
    # @lifecycle: development
    "ALERT_REPORT_TABS": False,
    # Enables Canvas, the next generation of dashboards, and the Widget Framework
    # it places: schema-driven, extension-delivered widgets and saved widget
    # instances (SIPs: apache/superset#44989 and apache/superset#44875)
    # @lifecycle: development
    "CANVAS": False,
    # Enables experimental chart plugins
    # @lifecycle: development
    "CHART_PLUGINS_EXPERIMENTAL": False,
    # Experimental PyArrow engine for CSV parsing (may have issues with dates/nulls)
    # @lifecycle: development
    "CSV_UPLOAD_PYARROW_ENGINE": False,
    # Allow metrics and columns to be grouped into folders in the chart builder
    # @lifecycle: development
    "DATASET_FOLDERS": False,
    # Enable support for date range timeshifts (e.g., "2015-01-03 : 2015-01-04")
    # in addition to relative timeshifts (e.g., "1 day ago")
    # @lifecycle: development
    "DATE_RANGE_TIMESHIFTS_ENABLED": False,
    # Enable API key authentication via FAB SecurityManager
    # When enabled, users can create/manage API keys in the User Info page
    # @lifecycle: development
    "FAB_API_KEY_ENABLED": False,
    # Enable granular export controls (can_export_data, can_export_image,
    # can_copy_clipboard) instead of the single can_csv permission
    # @lifecycle: development
    "GRANULAR_EXPORT_CONTROLS": False,
    # Temporary rollout / kill-switch gate for soft delete (off = legacy hard
    # delete). An emergency stop, not a clean rollback: flipping ON->OFF
    # resurrects already-soft-deleted rows. Retained through this release as
    # the move-back lever; removed (along with its two gate points —
    # BaseDAO.delete routing and the do_orm_execute visibility listener) once
    # post-flip confidence is established.
    # @lifecycle: testing
    "SOFT_DELETE": True,
    # Enable semantic layers and show semantic views alongside datasets
    # @lifecycle: development
    "SEMANTIC_LAYERS": False,
    # Enable Superset-owned containment caching for opted-in semantic providers.
    # Requires shared DATA_CACHE_CONFIG and Redis-backed
    # DISTRIBUTED_COORDINATION_CONFIG.
    # @docs: https://superset.apache.org/admin-docs/configuration/cache/#semantic-containment-cache
    # @lifecycle: development
    "SEMANTIC_LAYER_CONTAINMENT_CACHE": False,
    # Enables advanced data type support
    # @lifecycle: development
    "ENABLE_ADVANCED_DATA_TYPES": False,
    # Enable Superset extensions for custom functionality without modifying core
    # @lifecycle: development
    "ENABLE_EXTENSIONS": False,
    # Enable Matrixify feature for matrix-style chart layouts
    # @lifecycle: development
    "MATRIXIFY": False,
    # Serve a consumption-only mobile experience (dashboards, dashboard list,
    # and home page) on small screens; other views show a "not supported on
    # mobile" screen. Authoring features are hidden on mobile when enabled.
    # @lifecycle: development
    "MOBILE_CONSUMPTION_MODE": False,
    # Try to optimize SQL queries — for now only predicate pushdown is supported
    # @lifecycle: development
    "OPTIMIZE_SQL": False,
    # Map a dataset's business column onto its physical partition column, so
    # engines that require an explicit partition predicate can prune. Filters on
    # the mapped column are mirrored onto the partition column at query time, so
    # enabling this changes the SQL charts emit rather than only storing
    # configuration.
    # @lifecycle: development
    "PARTITION_FILTER_MAPPING": False,
    # Expand nested types in Presto into extra columns/arrays. Experimental,
    # doesn't work with all nested types.
    # @lifecycle: development
    "PRESTO_EXPAND_DATA": False,
    # Shows the Tree query mode in Table V2 (AG Grid table)
    # @lifecycle: development
    "TABLE_V2_TREE_MODE_ENABLED": False,
    # Enforce the time range limits (see TIME_RANGE_LIMITS_GLOBAL) on
    # chart data queries
    # @lifecycle: development
    # @docs: https://superset.apache.org/admin-docs/configuration/time-range-limits
    "TIME_RANGE_LIMITS": False,
    # Enables chart and dashboard version history panels and their supporting
    # API endpoints.
    # History only accrues while ``ENABLE_VERSIONING_CAPTURE`` is also on;
    # with capture off the panel renders empty or stale history, so the two
    # ship with matching defaults and should be changed together.
    # @lifecycle: testing
    "VERSION_HISTORY": True,
    # =================================================================
    # IN TESTING
    # =================================================================
    # These features are finished but currently being tested.
    # They are usable, but may still contain some bugs.
    # -----------------------------------------------------------------
    # Accessibility option: render ECharts visualizations with the SVG renderer
    # instead of canvas, so chart text stays real text that scales cleanly,
    # follows theme colors and can be inspected by assistive tech. Not
    # required for WCAG conformance (browser zoom covers resize text, and text
    # in charts is exempt from images of text). Default is off because SVG has
    # higher overhead than canvas on dashboards with very large series.
    # @lifecycle: testing
    "ACCESSIBLE_CHART_RENDERING": False,
    # Enables filter functionality in Alerts and Reports
    # @lifecycle: testing
    "ALERT_REPORTS_FILTER": False,
    # Enables Alerts and Reports functionality
    # @lifecycle: testing
    # @docs: https://superset.apache.org/docs/configuration/alerts-reports
    "ALERT_REPORTS": False,
    # Enables automatic retry functionality for failed report executions
    # @lifecycle: testing
    "ALERT_REPORTS_RETRY": False,
    # Enables Slack V2 integration for Alerts and Reports.
    # Defaults to True; the legacy Slack v1 path is deprecated and will be removed
    # in the next major release. Operators must grant the Slack bot both the
    # `channels:read` and `groups:read` scopes so existing v1 recipients can be
    # auto-upgraded on their next send. Without those scopes, file uploads fail
    # (Slack retired the `files.upload` endpoint in 2025) and only text-only
    # `chat_postMessage` sends will continue to work via the legacy path.
    # @lifecycle: testing
    "ALERT_REPORT_SLACK_V2": True,
    # Enables webhook integration for Alerts and Reports
    # @lifecycle: testing
    "ALERT_REPORT_WEBHOOK": False,
    # Allow users to export full CSV of table viz type.
    # Warning: Could cause server memory/compute issues with large datasets.
    # @lifecycle: testing
    "ALLOW_FULL_CSV_EXPORT": False,
    # Enable caching per impersonation key in datasources with user impersonation
    # @lifecycle: testing
    "CACHE_IMPERSONATION": False,
    # Allow users to optionally specify date formats in email subjects
    # @lifecycle: testing
    # @docs: https://superset.apache.org/docs/configuration/alerts-reports
    "DATE_FORMAT_IN_EMAIL_SUBJECT": False,
    # Enable dynamic plugin loading
    # @lifecycle: testing
    "DYNAMIC_PLUGINS": False,
    # Enables endpoints to cache and retrieve dashboard screenshots via webdriver.
    # Requires Celery and THUMBNAIL_CACHE_CONFIG.
    # @lifecycle: testing
    "ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS": False,
    # Generate screenshots (PDF/JPG) of dashboards using web driver.
    # Depends on ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS.
    # @lifecycle: testing
    "ENABLE_DASHBOARD_DOWNLOAD_WEBDRIVER_SCREENSHOT": False,
    # Allows users to add a superset:// DB that can query across databases.
    # Experimental with potential security/performance risks.
    # See SUPERSET_META_DB_LIMIT.
    # @lifecycle: testing
    # @docs: https://superset.apache.org/user-docs/databases/supported/superset-meta-database
    "ENABLE_SUPERSET_META_DB": False,
    # Enable query cost estimation.
    # Supported in Presto, Postgres, BigQuery, Oracle, Snowflake, Redshift,
    # and ClickHouse.
    # Requires `cost_estimate_enabled: true` in database `extra` attribute.
    # @lifecycle: testing
    "ESTIMATE_QUERY_COST": False,
    # Enable async queries for dashboards and Explore via WebSocket.
    # Requires Redis 5.0+ and Celery workers.
    # @lifecycle: testing
    # @docs: https://superset.apache.org/docs/contributing/misc#async-chart-queries
    "GLOBAL_ASYNC_QUERIES": False,
    # When impersonating a user, use the email prefix instead of username
    # @lifecycle: testing
    "IMPERSONATE_WITH_EMAIL_PREFIX": False,
    # Apply RLS rules to SQL Lab queries. Requires query parsing/manipulation.
    # May break queries or allow RLS bypass. Use with care!
    # @lifecycle: testing
    "RLS_IN_SQLLAB": False,
    # Allow users to enable SSH tunneling when creating a DB connection.
    # DB engine must support SSH Tunnels.
    # @lifecycle: testing
    # @docs: https://superset.apache.org/docs/configuration/setup-ssh-tunneling
    "SSH_TUNNELING": False,
    # Enables the tagging system for organizing assets
    # @lifecycle: testing
    "TAGGING_SYSTEM": True,
    # Enable AWS IAM authentication for database connections (Aurora, Redshift).
    # Allows cross-account role assumption via STS AssumeRole.
    # Security note: When enabled, ensure Superset's IAM role has restricted
    # sts:AssumeRole permissions to prevent unauthorized access.
    # @lifecycle: testing
    "AWS_DATABASE_IAM_AUTH": False,
    # Global Task Framework - unified task management with progress tracking,
    # cancellation, and deduplication.
    "GLOBAL_TASK_FRAMEWORK": False,
    # Use analogous colors in charts
    # @lifecycle: testing
    "USE_ANALOGOUS_COLORS": False,
    # =================================================================
    # STABLE - PATH TO DEPRECATION
    # =================================================================
    # These flags are stable and on path to becoming default behavior,
    # after which the flag will be deprecated.
    # -----------------------------------------------------------------
    # Enables dashboard virtualization for improved performance
    # @lifecycle: stable
    # @category: path_to_deprecation
    "DASHBOARD_VIRTUALIZATION": True,
    # =================================================================
    # STABLE - RUNTIME CONFIGURATION
    # =================================================================
    # These flags act as runtime configuration options. They are stable
    # but will be retained as configuration options rather than deprecated.
    # -----------------------------------------------------------------
    # When enabled, alerts send email/slack with screenshot AND link.
    # When disabled, alerts send only link; reports still send screenshot.
    # Deprecation notice: this flag is superseded by the "Enable attachments for
    # alerts" setting in the Alerts & Reports configuration UI (SIP-209). The
    # flag is only used as a fallback while that setting is not saved.
    # @lifecycle: stable
    # @category: runtime_config
    "ALERTS_ATTACH_REPORTS": True,
    # Allow ad-hoc subqueries in SQL Lab
    # @lifecycle: stable
    # @category: runtime_config
    "ALLOW_ADHOC_SUBQUERY": False,
    # Enable caching per user key for Superset cache
    # @lifecycle: stable
    # @category: runtime_config
    "CACHE_QUERY_BY_USER": False,
    # Enables CSS Templates in Settings menu and dashboard forms
    # @lifecycle: stable
    # @category: runtime_config
    "CSS_TEMPLATES": True,
    # Subject-based viewer access control for dashboards and charts.
    # When enabled, viewers can be assigned through the UI and API. A non-empty
    # viewers list is always enforced, even when this flag is off (legacy
    # DASHBOARD_RBAC roles are migrated into viewers); turning the flag off only
    # blocks adding new viewers, while existing ones can still be removed.
    # @lifecycle: testing
    # @category: security
    "ENABLE_VIEWERS": False,
    # Share a newly created dashboard or chart read-only with every group its
    # creator belongs to, unless the create payload names viewers explicitly.
    # Requires ENABLE_VIEWERS. Narrows access: an asset with no viewers falls
    # back to datasource permissions; one with viewers is limited to its editors
    # and viewers, and dashboards must also be published before those viewers
    # gain access.
    # @lifecycle: testing
    # @category: security
    "ASSIGN_CREATOR_GROUPS_AS_VIEWERS": False,
    # Supports simultaneous data and dashboard virtualization for backend performance
    # @lifecycle: stable
    # @category: runtime_config
    "DASHBOARD_VIRTUALIZATION_DEFER_DATA": False,
    # Data panel closed by default in chart builder
    # @lifecycle: stable
    # @category: runtime_config
    "DATAPANEL_CLOSED_BY_DEFAULT": False,
    # Hide the logout button in embedded contexts (e.g., when using SSO in iframes)
    # @lifecycle: stable
    # @category: runtime_config
    # @docs: https://superset.apache.org/docs/configuration/networking-settings#hiding-the-logout-button-in-embedded-contexts
    "DISABLE_EMBEDDED_SUPERSET_LOGOUT": False,
    # Enable drill-by functionality in charts
    # @lifecycle: stable
    # @category: runtime_config
    "DRILL_BY": True,
    # Enable Druid JOINs (requires Druid version with JOIN support)
    # @lifecycle: stable
    # @category: runtime_config
    "DRUID_JOINS": False,
    # Enable sharing charts with embedding
    # @lifecycle: stable
    # @category: runtime_config
    "EMBEDDABLE_CHARTS": True,
    # Allow a database connection to carry a username with a password or key pair used
    # only for embedded guest requests, while logged-in users continue to authenticate
    # per-user via OAuth2. Requires EMBEDDED_SUPERSET.
    # @lifecycle: testing
    # @category: security
    "EMBEDDED_CREDENTIAL_FALLBACK": False,
    # Enable embedded Superset functionality
    # @lifecycle: stable
    # @category: runtime_config
    "EMBEDDED_SUPERSET": False,
    # Enable Jinja templating in SQL queries
    # @lifecycle: stable
    # @category: runtime_config
    "ENABLE_TEMPLATE_PROCESSING": False,
    # Escape HTML in Markdown components (rather than rendering it)
    # @lifecycle: stable
    # @category: runtime_config
    "ESCAPE_MARKDOWN_HTML": False,
    # Filter bar closed by default when opening dashboard
    # @lifecycle: stable
    # @category: runtime_config
    "FILTERBAR_CLOSED_BY_DEFAULT": False,
    # Force garbage collection after every request
    # @lifecycle: stable
    # @category: runtime_config
    "FORCE_GARBAGE_COLLECTION_AFTER_EVERY_REQUEST": False,
    # Use card view as default in list views
    # @lifecycle: stable
    # @category: runtime_config
    "LISTVIEWS_DEFAULT_CARD_VIEW": False,
    # Hide user info in the navigation menu
    # @lifecycle: stable
    # @category: runtime_config
    "MENU_HIDE_USER_INFO": False,
    # Use Slack avatars for users. Requires adding slack-edge.com to TALISMAN_CONFIG.
    # @lifecycle: stable
    # @category: runtime_config
    "SLACK_ENABLE_AVATARS": False,
    # Enable SQL Lab backend persistence for query state
    # @lifecycle: stable
    # @category: runtime_config
    "SQLLAB_BACKEND_PERSISTENCE": True,
    # Force SQL Lab to run async via Celery regardless of database settings
    # @lifecycle: stable
    # @category: runtime_config
    "SQLLAB_FORCE_RUN_ASYNC": False,
    # Exposes API endpoint to compute thumbnails
    # @lifecycle: stable
    # @category: runtime_config
    # @docs: https://superset.apache.org/docs/configuration/cache
    "THUMBNAILS": False,
    # Recompute chart and dashboard thumbnails when they are saved
    # (requires THUMBNAILS)
    # @lifecycle: stable
    # @category: runtime_config
    # @docs: https://superset.apache.org/docs/configuration/cache
    "THUMBNAILS_SQLA_LISTENERS": False,
    # =================================================================
    # STABLE - INTERNAL/ADMIN
    # =================================================================
    # These flags are for internal use or administrative purposes.
    # -----------------------------------------------------------------
    # Enable factory reset CLI command
    # @lifecycle: stable
    # @category: internal
    "ENABLE_FACTORY_RESET_COMMAND": False,
    # =================================================================
    # DEPRECATED
    # =================================================================
    # These flags default to True and will be removed in a future major
    # release. Set to True in your config to avoid unexpected changes.
    # -----------------------------------------------------------------
    # Enable drill-to-detail functionality in charts
    # @lifecycle: deprecated
    "DRILL_TO_DETAIL": True,
}

# ------------------------------
# SSH Tunnel
# ------------------------------
# Allow users to set the host used when connecting to the SSH Tunnel
# as localhost and any other alias (0.0.0.0)
# ----------------------------------------------------------------------
#                             |
# -------------+              |    +----------+
#     LOCAL    |              |    |  REMOTE  | :22 SSH
#     CLIENT   | <== SSH ========> |  SERVER  | :8080 web service
# -------------+              |    +----------+
#                             |
#                          FIREWALL (only port 22 is open)

# ----------------------------------------------------------------------
SSH_TUNNEL_MANAGER_CLASS = "superset.extensions.ssh.SSHManager"
SSH_TUNNEL_LOCAL_BIND_ADDRESS = "127.0.0.1"
#: Timeout (seconds) for tunnel connection (open_channel timeout)
SSH_TUNNEL_TIMEOUT_SEC = 10.0
#: Timeout (seconds) for transport socket (``socket.settimeout``)
SSH_TUNNEL_PACKET_TIMEOUT_SEC = 1.0

#: Opt-in defense-in-depth: when enabled, every SSH tunnel must declare an expected
#: server host key (``server_host_key`` on the tunnel) and the SSH server's presented
#: host key is verified against it before the tunnel is opened. A mismatch, or a
#: missing expected key while this flag is enabled, fails closed and the tunnel is
#: rejected. When disabled (the default), tunnels without a ``server_host_key`` open
#: without host-key verification, preserving existing behavior; tunnels that do set a
#: ``server_host_key`` are still verified regardless of this flag.
SSH_TUNNEL_STRICT_HOST_KEY_CHECKING: bool = False


# Feature flags may also be set via 'SUPERSET_FEATURE_' prefixed environment vars.
DEFAULT_FEATURE_FLAGS.update(
    {
        k[len("SUPERSET_FEATURE_") :]: utils.parse_boolean_string(v)
        for k, v in os.environ.items()
        if re.search(r"^SUPERSET_FEATURE_\w+", k)
    }
)


# This function can be overridden to customize the name of the user agent
# triggering the query.
USER_AGENT_FUNC: Callable[[Database, utils.QuerySource | None], str] | None = None

# This function can be overridden to tag each query with where it came from, so
# the database's query log can tell users, dashboards and charts apart. ClickHouse
# stores the returned string in system.query_log.log_comment. It receives the
# database and a dict with whichever of user, dashboard_id, chart_id, report_id
# and sqllab_query_id apply; return None to send nothing. For example:
#
# import json
# def QUERY_LOG_COMMENT_FUNC(database, context):
#     return json.dumps({"app": "superset", **context})
QUERY_LOG_COMMENT_FUNC: Callable[[Database, dict[str, Any]], str | None] | None = None

# This is merely a default.
FEATURE_FLAGS: dict[str, bool] = {}


# Retention policy for soft-deleted dashboards, charts, and datasets. A value of
# zero disables scheduled purging; -1 makes deleted rows eligible on the next
# scheduled run. Purging is live by default, so the retention
# promise above is real on a stock deployment; set SOFT_DELETE_PURGE_DRY_RUN back
# to True to have the task log ``would_purge`` counts without deleting anything.
def _parse_soft_delete_retention_days() -> int:
    """Read the environment seed, deferring purge for invalid supplied values."""
    value: str | None = os.environ.get("SOFT_DELETE_RETENTION_DAYS")
    if value is None:
        return 30
    try:
        days: int = int(value)
        if -1 <= days <= 36500:
            return days
    except ValueError:
        pass
    logger.warning(
        "Invalid SOFT_DELETE_RETENTION_DAYS=%r; skipping scheduled purge", value
    )
    return 0


SOFT_DELETE_RETENTION_DAYS: int = _parse_soft_delete_retention_days()
# Optional authoritative host policy, consulted before the shared CLI override.
# Invalid/unavailable results skip purge rather than fall back to a stored value.
SOFT_DELETE_RETENTION_DAYS_FUNC: Callable[[], int] | None = None
# Optional host-installed purge policies, for soft-delete roots this package
# does not own. A zero-argument callable returning a sequence of
# ``superset.commands.deletion_retention.purge_policy.PurgeEntityPolicy``.
# Annotated loosely to keep config import-light. A failing or malformed
# provider, or one redeclaring a built-in root, is logged and dropped: the
# built-in chart, dashboard and dataset roots are never affected.
PURGE_POLICIES_FUNC: Callable[[], Any] | None = None
SOFT_DELETE_PURGE_DRY_RUN: bool = False
# Maximum committed root purges per scheduled run; 0 or None is unlimited.
# Set an int in superset_config.py; this key has no automatic environment parsing.
SOFT_DELETE_PURGE_MAX_PER_RUN: int | None = 1000

# Retention policy for the purge audit log itself (the durable evidence the
# purge task writes). Pruning is deletion-only and scheduled
# (``deletion_retention.prune_purge_audit``); it never mutates surviving rows.
# Automatic deletion is opt-in so operators can validate retention policy and
# workload characteristics before the first irreversible run. A disabled run
# reports itself rather than silently doing nothing.
PURGE_AUDIT_PRUNING_ENABLED: bool = False
# How long operational audit records (``blocked``, ``failed``) are kept.
# Duplicate blocked records within a current blockage streak are removed
# regardless of age (the streak's earliest record and the first record after
# each change of block reason always survive); this window governs failed
# records and blocked records from resolved streaks.
# It never applies to completed-destruction evidence — see the evidence key
# below. Zero or negative values are invalid: the run logs a warning and
# skips the age-based category rather than widening removal.
PURGE_AUDIT_OPERATIONAL_RETENTION_DAYS: int = 90
# Evidence expiration opt-in. ``None`` (the default) means completed
# destruction records (``confirmed``, ``target_absent``) — the only surviving
# trace of destroyed objects — are never pruned. Setting a positive number of
# days is the operator's assertion that an approved compliance policy permits
# expiring destruction evidence older than that window.
PURGE_AUDIT_EVIDENCE_RETENTION_DAYS: int | None = None
# Candidate rows per pruning batch. Each batch holds the singleton audit
# coordination lock also taken by audit creation/recovery. Re-check cost
# depends on entity history, backend and plan; there is no writer-wait bound.
# Older or unknown MySQL-family versions use correlated predecessor probes
# rather than the window plan. Measure the selected path on the deployment's
# workload before enabling pruning.
# Ten batches are shared across categories per run: at most 500 removals at
# the default, or 1,000 at the ceiling, possibly fewer after candidacy rechecks.
# Must be a non-boolean integer in [1, 100] (the repeated window scope
# binds fit SQLite's historical 999-variable budget); an explicit invalid
# value — including None, a numeric string, or a float — makes the run skip
# entirely and report the key rather than prune with an unknown batch size.
PURGE_AUDIT_PRUNING_BATCH_SIZE: int = 50

# A function that receives a dict of all feature flags
# (DEFAULT_FEATURE_FLAGS merged with FEATURE_FLAGS)
# can alter it, and returns a similar dict. Note the dict of feature
# flags passed to the function is a deepcopy of the dict in the config,
# and can therefore be mutated without side-effect
#
# GET_FEATURE_FLAGS_FUNC can be used to implement progressive rollouts,
# role-based features, or a full on A/B testing framework.
#
# from flask import g, request
# def GET_FEATURE_FLAGS_FUNC(feature_flags_dict: Dict[str, bool]) -> Dict[str, bool]:
#     if hasattr(g, "user") and g.user.is_active:
#         feature_flags_dict['some_feature'] = g.user and g.user.get_id() == 5
#     return feature_flags_dict
GET_FEATURE_FLAGS_FUNC: Callable[[dict[str, bool]], dict[str, bool]] | None = None
# A function that receives a feature flag name and an optional default value.
# Has a similar utility to GET_FEATURE_FLAGS_FUNC but it's useful to not force the
# evaluation of all feature flags when just evaluating a single one.
#
# Note that the default `get_feature_flags` will evaluate each feature with this
# callable when the config key is set, so don't use both GET_FEATURE_FLAGS_FUNC
# and IS_FEATURE_ENABLED_FUNC in conjunction.
IS_FEATURE_ENABLED_FUNC: Callable[[str, bool | None], bool] | None = None
# A function that expands/overrides the frontend `bootstrap_data.common` object.
# Can be used to implement custom frontend functionality,
# or dynamically change certain configs.
#
# Values in `bootstrap_data.common` should have these characteristics:
# - They are not specific to a page the user is visiting
# - They do not contain secrets
#
# Takes as a parameter the common bootstrap payload before transformations.
# Returns a dict containing data that should be added or overridden to the payload.
COMMON_BOOTSTRAP_OVERRIDES_FUNC: Callable[  # noqa: E731
    [dict[str, Any]], dict[str, Any]
] = lambda data: {}

# EXTRA_CATEGORICAL_COLOR_SCHEMES is used for adding custom categorical color schemes
# example code for "My custom warm to hot" color scheme
# EXTRA_CATEGORICAL_COLOR_SCHEMES = [
#     {
#         "id": 'myVisualizationColors',
#         "description": '',
#         "label": 'My Visualization Colors',
#         "isDefault": True,
#         "colors":
#          ['#006699', '#009DD9', '#5AAA46', '#44AAAA', '#DDAA77', '#7799BB', '#88AA77',
#          '#552288', '#5AAA46', '#CC7788', '#EEDD55', '#9977BB', '#BBAA44', '#DDCCDD']
#     }]

# This is merely a default
EXTRA_CATEGORICAL_COLOR_SCHEMES: list[dict[str, Any]] = []

# EXTRA_THEME_TOKENS lets a deployment register additional custom theme token
# names so they validate cleanly in the theme editor instead of being flagged as
# unknown Ant Design tokens. Deployments and plugins that consume their own
# tokens via useTheme add them here. This is merely a default.
EXTRA_THEME_TOKENS: list[str] = []

# -----------------------------------------------------------------------------
# Theme System Configuration
# -----------------------------------------------------------------------------
# Superset supports custom theming through Ant Design's theme structure.
#
# Theme Hierarchy:
# 1. THEME_DEFAULT/THEME_DARK - Base themes defined in config (foundation)
# 2. System themes - Set by admins via UI (when ENABLE_UI_THEME_ADMINISTRATION=True)
# 3. Dashboard themes - Applied per dashboard using the theme bolt button
#
# How it works:
# - Custom themes override base themes for any properties they define
# - Properties not defined in custom themes use the base theme values
# - Admins can set system-wide themes that apply to all users
# - Users can apply specific themes to individual dashboards
#
# Theme Creation:
# - Use the Ant Design theme editor: https://ant.design/theme-editor
# - Export the generated JSON and use it in your theme configuration
# -----------------------------------------------------------------------------

# Default theme configuration - foundation for all themes
# This acts as the base theme for all users
#
# _THEME_DEFAULT_BASE is a private copy of the built-in defaults.
# It is NOT overridden by ``from superset_config import *`` (underscore prefix)
# and is used to deep-merge partial user overrides so that unspecified token
# fields gracefully fall back to the built-in values.
_THEME_DEFAULT_BASE: Theme = {
    "token": {
        # Brand
        # Application name for window titles
        "brandAppName": APP_NAME,
        "brandLogoAlt": "Apache Superset",
        "brandLogoUrl": APP_ICON,
        "brandLogoMargin": "18px 0",
        "brandLogoHref": LOGO_TARGET_PATH or "/",
        "brandLogoHeight": "24px",
        # Spinner - Set this to use a custom GIF/image loader
        # "brandSpinnerUrl": "/static/assets/images/loading.gif",
        "brandSpinnerUrl": None,
        "brandSpinnerSvg": None,
        # Default colors
        "colorPrimary": "#2893B3",  # NOTE: previous lighter primary color was #20a7c9 # noqa: E501
        "colorLink": "#2893B3",
        "colorError": "#e04355",
        "colorWarning": "#fcc700",
        "colorSuccess": "#5ac189",
        "colorInfo": "#66bcfe",
        # Fonts
        "fontUrls": [],
        "fontFamily": "Inter, Helvetica, Arial, sans-serif",
        "fontFamilyCode": "'IBM Plex Mono', 'Courier New', monospace",
        # Extra tokens
        "transitionTiming": 0.3,
        "brandIconMaxWidth": 37,
        "fontSizeXS": "8",
        "fontSizeXXL": "28",
        "fontWeightNormal": "400",
        "fontWeightLight": "300",
        "fontWeightStrong": "500",
        "fontWeightBold": "700",
        # Editor selection color (for SQL Lab text highlighting)
        "colorEditorSelection": "#fff5cf",
    },
    # Per-component token overrides. Tooltip text renders at the small font
    # size rather than Ant Design's global ``fontSize`` so tooltips stay
    # visually subordinate to the content they annotate.
    "components": {
        "Tooltip": {
            "fontSize": 12,
            "lineHeight": 1.6,
        },
    },
    "algorithm": "default",
}

THEME_DEFAULT: Theme = _THEME_DEFAULT_BASE

# Dark theme configuration - foundation for dark mode
# Inherits all tokens from THEME_DEFAULT and adds dark algorithm
# Set to None to disable dark mode
_THEME_DARK_BASE: Theme = {
    **_THEME_DEFAULT_BASE,
    "token": {
        **_THEME_DEFAULT_BASE["token"],
        # Darker selection color for dark mode
        "colorEditorSelection": "#5c4d1a",
    },
    "algorithm": "dark",
}

THEME_DARK: Optional[Theme] = _THEME_DARK_BASE


def sync_theme_logo_href(
    theme: Optional[Theme], logo_target_path: Optional[str]
) -> None:
    """
    Apply ``LOGO_TARGET_PATH`` to a theme's ``brandLogoHref`` token.

    ``THEME_DEFAULT`` / ``THEME_DARK`` are built above, before ``superset_config.py``
    and environment overrides are applied at the bottom of this module. This is
    re-run after those overrides so that setting only ``LOGO_TARGET_PATH`` updates
    the logo link without also having to override the whole theme object.
    """
    if theme and logo_target_path and isinstance(theme.get("token"), dict):
        theme["token"]["brandLogoHref"] = logo_target_path


# Theme behavior and user preference settings
# To force a single theme on all users, set THEME_DARK = None (an empty
# dict counts as unset too). A theme designated as the system dark theme
# in the UI does not override this.
# When both THEME_DEFAULT and THEME_DARK are defined (dark from here,
# optionally replaced by a theme designated in the UI):
# - Users can manually switch between themes
# - OS preference detection is automatically enabled
#
# Enable UI-based theme administration for admins
ENABLE_UI_THEME_ADMINISTRATION = True  # Allows admins to set system themes via UI

# Default theme mode for sessions without a saved user preference.
THEME_DEFAULT_MODE: Literal["default", "dark", "system"] = "system"

# Canvas widget previews (the ``preview_widget`` MCP tool) run the widget's
# query on their own. With a renderer service set here, they also draw the
# widget: Superset POSTs its type, props, rows and their column types, the
# theme, the canvas colors and the layers asked for (``outline``, ``checks``,
# ``image``) to ``<url>/render/<widget type>`` and expects ``{"png":
# <base64>, "outline": "...", "checks": [...]}`` back; ECharts renderers also
# return ``option`` and ``warnings``. A 404 or 501 means the renderer doesn't
# draw that type. The developer docs page "Canvas widget renderer" has the
# full contract.
CANVAS_WIDGET_RENDERER_URL: str | None = None

# Canvas drafts expire after this long without a write. They are kept in the
# Explore form-data cache (EXPLORE_FORM_DATA_CACHE_CONFIG), so a cache that
# evicts under memory pressure can drop an idle draft sooner; size it with
# drafts in mind, or use a non-evicting policy.
CANVAS_DRAFT_TTL_SECONDS: int = 7 * 24 * 60 * 60
# How often, in seconds, an open draft page checks for changes made elsewhere,
# such as by an agent working in the same draft. 0 turns checking off.
CANVAS_DRAFT_POLL_INTERVAL: int = 5

# Maximum number of font URLs allowed per theme.
THEME_FONTS_MAX_URLS: int = 15

# Domains allowed for loading fonts via theme fontUrls token.
# Only HTTPS URLs from these domains will be accepted.
THEME_FONT_URL_ALLOWED_DOMAINS: list[str] = [
    "fonts.googleapis.com",  # Google Fonts API (serves CSS)
    "fonts.gstatic.com",  # Google Fonts CDN (serves font files)
    "use.typekit.net",  # Adobe Fonts (serves both CSS and fonts)
    "use.typekit.com",  # Adobe Fonts alternate (serves both CSS and fonts)
]

# ---------------------------------------------------
# EXTRA_SEQUENTIAL_COLOR_SCHEMES is used for adding custom sequential color schemes
# EXTRA_SEQUENTIAL_COLOR_SCHEMES =  [
#     {
#         "id": 'warmToHot',
#         "description": '',
#         "isDiverging": True,
#         "label": 'My custom warm to hot',
#         "isDefault": True,
#         "colors":
#          ['#552288', '#5AAA46', '#CC7788', '#EEDD55', '#9977BB', '#BBAA44', '#DDCCDD',
#          '#006699', '#009DD9', '#5AAA46', '#44AAAA', '#DDAA77', '#7799BB', '#88AA77']
#     }]

# This is merely a default
EXTRA_SEQUENTIAL_COLOR_SCHEMES: list[dict[str, Any]] = []

# User used to execute cache warmup tasks
# By default, the cache is warmed up using a physical user represented by the
# editors (giving priority to the last modifier, then the creator, then the first
# direct user editor, then a deterministic user from editor role/group subjects).
# To fall back to using a fixed user (admin in this example), use the following
# configuration:
#
# from superset.tasks.types import ExecutorType, FixedExecutor
#
# CACHE_WARMUP_EXECUTORS = [ExecutorType.EDITOR, FixedExecutor("admin")]
#
# NOTE: The `cache-warmup` Celery task no longer consults CACHE_WARMUP_EXECUTORS.
# It authenticates as the single user configured via SUPERSET_CACHE_WARMUP_USER
# (defined below). This setting is retained for other executor-based code paths.
CACHE_WARMUP_EXECUTORS = [ExecutorType.EDITOR]

# ---------------------------------------------------
# Thumbnail config (behind feature flag)
# ---------------------------------------------------
# By default, thumbnails are rendered as the user who requests them. Similar to
# Alerts & Reports, thumbnails
# can be configured to always be rendered as a fixed user. See
# `superset.tasks.types.ExecutorType` for a full list of executor options.
# To always use a fixed user account (admin in this example, use the following
# configuration:
#
# from superset.tasks.types import ExecutorType, FixedExecutor
#
# THUMBNAIL_EXECUTORS = [FixedExecutor("admin")]
THUMBNAIL_EXECUTORS = [ExecutorType.CURRENT_USER]

# By default, thumbnail digests are calculated based on various parameters in the
# chart/dashboard metadata, and in the case of user-specific thumbnails, the
# username. To specify a custom digest function, use the following config parameters
# to define callbacks that receive
# 1. the model (dashboard or chart)
# 2. the executor type (e.g. ExecutorType.FIXED_USER)
# 3. the executor's username (note, this is the executor as defined by
# `THUMBNAIL_EXECUTORS`; the executor is only equal to the currently logged in
# user if the executor type is equal to `ExecutorType.CURRENT_USER`)
# and return the final digest string:
THUMBNAIL_DASHBOARD_DIGEST_FUNC: (
    Callable[[Dashboard, ExecutorType, str], str | None] | None
) = None
THUMBNAIL_CHART_DIGEST_FUNC: Callable[[Slice, ExecutorType, str], str | None] | None = (
    None
)

THUMBNAIL_CACHE_CONFIG: CacheConfig = {
    "CACHE_TYPE": "NullCache",
    "CACHE_DEFAULT_TIMEOUT": int(timedelta(days=7).total_seconds()),
    "CACHE_NO_NULL_WARNING": True,
}
THUMBNAIL_ERROR_CACHE_TTL = int(timedelta(days=1).total_seconds())
# How long to treat a COMPUTING cache entry as an active lease before considering
# the worker stuck.  Should exceed the task soft_time_limit (300 s) by a margin.
THUMBNAIL_COMPUTING_CACHE_TTL = int(timedelta(seconds=360).total_seconds())
# Refresh threshold for UPDATED dashboard screenshots requested by the on-demand
# endpoint or dashboard thumbnails refreshed by compute-thumbnails without --force.
# Chart screenshots and card-list thumbnail endpoints do not use this check.
# Images the cache backend still holds remain servable during refresh and error
# backoff: this triggers recomputation, not image expiry. Defaults to match
# THUMBNAIL_CACHE_CONFIG's CACHE_DEFAULT_TIMEOUT (7 days), so an evicting backend
# (e.g. Redis) drops an image as it turns stale. Set to 0 or None to disable this
# check; cache backend expiry and eviction still apply.
THUMBNAIL_UPDATED_CACHE_TTL = int(timedelta(days=7).total_seconds())

# Cache warmup user — must be set explicitly before enabling the cache-warmup
# Celery task. Intentionally defaults to None so operators pick a dedicated
# least-privilege user rather than inadvertently running warmup as "admin".
SUPERSET_CACHE_WARMUP_USER: str | None = None
# To warm up native filter option queries, use the `native_filter_options` strategy.
# This strategy pre-populates the cache for Value-type native filter dropdowns by
# executing the same chart-data queries the UI sends when a user opens a filter.
#
# Cache entries are warmed under SUPERSET_CACHE_WARMUP_USER. Without the shared
# cache key optimization (not included in this PR), entries are scoped to the
# warm-up user's normal cache partition. Users with different role sets may still
# experience cache misses on first load.
#
# Example Celery beat configuration:
#
#     beat_schedule = {
#         "cache-warmup-native-filters": {
#             "task": "cache-warmup",
#             "schedule": crontab(minute=0, hour=3),  # daily at 03:00
#             "kwargs": {
#                 "strategy_name": "native_filter_options",
#                 "dashboard_ids": [1, 2, 3],
#             },
#         },
#     }
#
# Requirements:
# - SUPERSET_CACHE_WARMUP_USER must be set to a user with access to the
#   dashboards and datasets referenced by the native filters.
# - DATA_CACHE_CONFIG must be configured (Redis recommended).
# - Celery beat must be running.
# - Cascade/dependent filters and search-term variants are not warmed in this
#   version; only base option queries are supported.

# Time before selenium times out after trying to locate an element on the page and wait
# for that element to load for a screenshot.
SCREENSHOT_LOCATE_WAIT = int(timedelta(seconds=10).total_seconds())
# Time before screenshot capture times out while waiting for chart readiness.
SCREENSHOT_LOAD_WAIT = int(timedelta(minutes=1).total_seconds())
# "SELENIUM" in the next two key names is historical; both apply to Playwright.
# Give the browser an initial headstart, in seconds
SCREENSHOT_SELENIUM_HEADSTART = 3
# Wait for the chart animation, in seconds
SCREENSHOT_SELENIUM_ANIMATION_WAIT = 5
# Replace unexpected errors in screenshots with real error messages
SCREENSHOT_REPLACE_UNEXPECTED_ERRORS = False
# Event that Playwright waits for when loading a new page
# Possible values: "load", "commit", "domcontentloaded", "networkidle"
# Docs: https://playwright.dev/python/docs/api/class-page#page-goto-option-wait-until
SCREENSHOT_PLAYWRIGHT_WAIT_EVENT = "domcontentloaded"
# Default timeout for Playwright browser context for all operations
SCREENSHOT_PLAYWRIGHT_DEFAULT_TIMEOUT = int(
    timedelta(seconds=60).total_seconds() * 1000
)

# Tiled screenshot configuration for large dashboards
SCREENSHOT_TILED_ENABLED = True  # Enable tiled screenshots for large dashboards
SCREENSHOT_TILED_CHART_THRESHOLD = 20  # Minimum charts to trigger tiled screenshots
SCREENSHOT_TILED_HEIGHT_THRESHOLD = (
    5000  # Minimum height (px) to trigger tiled screenshots
)
SCREENSHOT_TILED_VIEWPORT_HEIGHT = 2000  # Height of each tile in pixels

# ---------------------------------------------------
# Image and file configuration
# ---------------------------------------------------
# The file upload folder, when using models with files
UPLOAD_FOLDER = BASE_DIR + "/static/uploads/"
UPLOAD_CHUNK_SIZE = 4096

# Upper bound, in bytes, on the size of a single uploaded data file (e.g. CSV,
# Excel, columnar). Files larger than this are rejected before their contents
# are buffered into memory, keeping the resources consumed by a single upload
# bounded. Set to ``None`` to disable the check. Defaults to 100 MB.
UPLOAD_MAX_FILE_SIZE_BYTES: int | None = 100 * 1024 * 1024

# ---------------------------------------------------
# Cache configuration
# ---------------------------------------------------
# Default cache timeout, applies to all cache backends unless specifically overridden in
# each cache config.
CACHE_DEFAULT_TIMEOUT = int(timedelta(days=1).total_seconds())

# Default cache for Superset objects
CACHE_CONFIG: CacheConfig = {"CACHE_TYPE": "NullCache"}

# Cache for datasource metadata and query results
DATA_CACHE_CONFIG: CacheConfig = {"CACHE_TYPE": "NullCache"}

# Upper bound, in bytes, on the serialized size of a single value written to the
# data cache (chart and SQL query results). When a result's pickled size exceeds
# this threshold the value is NOT written to the cache: the chart still renders,
# but the next load re-queries the datasource instead of getting a cache hit. This
# protects the cache backend (e.g. Redis/Memcached) from being flooded by very
# large result sets. Set to ``None`` to disable the check (the default). Example:
# 10 * 1024 * 1024 for a 10 MB limit.
DATA_CACHE_MAX_VALUE_SIZE: int | None = None

# Include per-query lifecycle timing in /api/v1/chart/data JSON responses.
# The default keeps the public response contract unchanged.
CHART_DATA_INCLUDE_TIMING: bool = False

# Cache for dashboard filter state. `CACHE_TYPE` defaults to `SupersetMetastoreCache`
# that stores the values in the key-value table in the Superset metastore, as it's
# required for Superset to operate correctly, but can be replaced by any
# `Flask-Caching` backend.
FILTER_STATE_CACHE_CONFIG: CacheConfig = {
    "CACHE_TYPE": "SupersetMetastoreCache",
    "CACHE_DEFAULT_TIMEOUT": int(timedelta(days=90).total_seconds()),
    # Should the timeout be reset when retrieving a cached value?
    "REFRESH_TIMEOUT_ON_RETRIEVAL": True,
    # The following parameter only applies to `MetastoreCache`:
    # How should entries be serialized/deserialized?
    "CODEC": JsonKeyValueCodec(),
}

# Cache for explore form data state. `CACHE_TYPE` defaults to `SupersetMetastoreCache`
# that stores the values in the key-value table in the Superset metastore, as it's
# required for Superset to operate correctly, but can be replaced by any
# `Flask-Caching` backend.
EXPLORE_FORM_DATA_CACHE_CONFIG: CacheConfig = {
    "CACHE_TYPE": "SupersetMetastoreCache",
    "CACHE_DEFAULT_TIMEOUT": int(timedelta(days=7).total_seconds()),
    # Should the timeout be reset when retrieving a cached value?
    "REFRESH_TIMEOUT_ON_RETRIEVAL": True,
    # The following parameter only applies to `MetastoreCache`:
    # How should entries be serialized/deserialized?
    "CODEC": JsonKeyValueCodec(),
}

# Registry backing Explore's Stop button (synchronous chart-data query
# cancellation). `CACHE_TYPE` defaults to `SupersetMetastoreCache` that stores
# the values in the key-value table in the Superset metastore, as it's
# required for Stop to work correctly (the general-purpose `CACHE_CONFIG`
# defaults to `NullCache`, which would make Stop silently a no-op), but can be
# replaced by any `Flask-Caching` backend.
CHART_QUERY_CANCEL_CACHE_CONFIG: CacheConfig = {
    "CACHE_TYPE": "SupersetMetastoreCache",
    # Entries are always written with an explicit, shorter timeout scoped to
    # the webserver timeout (see `_registry_ttl` in `query_cancel.py`); this
    # default only bounds the leak if a worker dies mid-query.
    "CACHE_DEFAULT_TIMEOUT": int(timedelta(minutes=10).total_seconds()),
    "CODEC": JsonKeyValueCodec(),
}

# Extension Tier 2: Ephemeral State - Server-side cache with TTL.
# Short-lived KV storage that automatically expires. Not guaranteed to
# survive server restarts. Use for temporary state like job progress,
# intermediate results, or cross-request state. Can be replaced by any
# `Flask-Caching` backend (e.g. RedisCache for production).
EXTENSIONS_EPHEMERAL_STORAGE: CacheConfig = {
    "CACHE_TYPE": "SupersetMetastoreCache",
    # Maximum TTL (in seconds) that clients may request. Requests exceeding
    # this value are rejected. Defaults to 7 days.
    "MAX_TTL": int(timedelta(days=7).total_seconds()),
    # Maximum size (in bytes) of a single stored value. Requests exceeding
    # this value are rejected. Defaults to 100 KB.
    "MAX_VALUE_SIZE": 100 * 1024,
    # Maximum number of shared keys each extension may have that were created
    # through the storage REST API (the frontend `.shared` accessor). A REST
    # request creating a new shared key past this is rejected with a 413;
    # updates to existing keys and writes from the extension's backend are
    # not limited. Keys count until their TTL runs out. Defaults to 1000;
    # set to None to turn the limit off. Each extension's count is one cache
    # entry of ~90 bytes per key, so on memcached (1 MB items by default)
    # keep this well under ~11,000.
    "MAX_REST_SHARED_KEYS": 1000,
    # The following parameter only applies to `MetastoreCache`:
    # How should entries be serialized/deserialized?
    "CODEC": JsonKeyValueCodec(),
}

# Extension Tier 3: Persistent State - Database storage.
# Durable KV storage backed by a dedicated database table (`extension_storage`).
# Survives server restarts, cache evictions, and browser clears.
EXTENSIONS_PERSISTENT_STORAGE: dict[str, Any] = {
    # Maximum storage quota per extension in bytes (default: 100 MB)
    "QUOTA_PER_EXTENSION": 100 * 1024 * 1024,
    # Maximum size (in bytes) of a single stored value. Requests exceeding
    # this value are rejected. Defaults to 1 MB.
    "MAX_VALUE_SIZE": 1024 * 1024,
    # Maximum combined value size (in bytes) that a single `list()` page may
    # return. Requests whose page would exceed this are rejected rather than
    # silently truncated. Defaults to 10 MB.
    # NOTE: this response is consumed as JSON by the browser (REST API and
    # frontend SDK), not just backend code — raising this substantially
    # above the default risks client-side memory/parse-time issues.
    "MAX_LIST_PAYLOAD_SIZE": 10 * 1024 * 1024,
}

# store cache keys by datasource UID (via CacheKey) for custom processing/invalidation
STORE_CACHE_KEYS_IN_METADATA_DB = False

# Cache timeout (in seconds) specifically for native dashboard filter option queries.
# Native filter queries use `DATA_CACHE_CONFIG` as their backend, but their TTL can be
# configured independently here because they often require fresher data (e.g., for
# datasets whose visible values change frequently, including RLS-constrained datasets).
#
# Valid values:
#   None : Preserve the existing cache timeout resolution chain.
#   -1   : Completely disable cache writes for native filter options.
#   0    : Passed directly to the underlying cache backend. Backend-specific
#          behavior may vary. Do not use 0 to disable caching; use -1 instead.
#   >0   : Cache filter options for the specified number of seconds.
NATIVE_FILTER_OPTIONS_CACHE_TIMEOUT: int | None = None

# CORS Options
# NOTE: enabling this requires installing the cors-related python dependencies
# `pip install .[cors]` or `pip install apache_superset[cors]`, depending
ENABLE_CORS = True
CORS_OPTIONS: dict[Any, Any] = {
    "origins": [
        "https://tile.openstreetmap.org",
        "https://tile.osm.ch",
    ],
    # Make the entity-version-history `ETag` header readable by cross-origin
    # browser clients. Without this, `fetch()` callers cannot read the header
    # even when CORS is otherwise permissive.
    "expose_headers": ["ETag"],
}

# Sanitizes the HTML content used in markdowns to allow its rendering in a safe manner.
# Disabling this option is not recommended for security reasons. If you wish to allow
# valid safe elements that are not included in the default sanitization schema, use the
# HTML_SANITIZATION_SCHEMA_EXTENSIONS configuration.
HTML_SANITIZATION = True

# Use this configuration to extend the HTML sanitization schema.
# By default we use the GitHub schema defined in
# https://github.com/syntax-tree/hast-util-sanitize/blob/main/lib/schema.js
# For example, the following configuration would allow the rendering of the
# style attribute for div elements and the ftp protocol in hrefs:
# HTML_SANITIZATION_SCHEMA_EXTENSIONS = {
#   "attributes": {
#     "div": ["style"],
#   },
#   "protocols": {
#     "href": ["ftp"],
#   }
# }
# Be careful when extending the default schema to avoid XSS attacks.
HTML_SANITIZATION_SCHEMA_EXTENSIONS: dict[str, Any] = {}

# Chrome allows up to 6 open connections per domain at a time. When there are more
# than 6 slices in dashboard, a lot of time fetch requests are queued up and wait for
# next available socket. PR #5039 added domain sharding for Superset,
# and this feature can be enabled by configuration only (by default Superset
# doesn't allow cross-domain request). This feature is deprecated, and will be removed
# in the next major version of Superset, as enabling HTTP2 will serve the same goals.
SUPERSET_WEBSERVER_DOMAINS = None  # deprecated

# Allowed format types for upload on Database view
EXCEL_EXTENSIONS = {"xlsx", "xls"}
CSV_EXTENSIONS = {"csv", "tsv", "txt"}
COLUMNAR_EXTENSIONS = {"parquet", "zip"}
ALLOWED_EXTENSIONS = {*EXCEL_EXTENSIONS, *CSV_EXTENSIONS, *COLUMNAR_EXTENSIONS}

# CSV Options: key/value pairs that will be passed as argument to DataFrame.to_csv
# method.
# note: index option should not be overridden
CSV_EXPORT = {"encoding": "utf-8-sig"}

# CSV Streaming: row threshold for using streaming CSV exports
# When row count >= this threshold, use streaming response instead of loading
# all data into memory. Streaming provides real-time progress and handles
# large datasets efficiently.
CSV_STREAMING_ROW_THRESHOLD = 100000

# Excel Options: key/value pairs that will be passed as argument to DataFrame.to_excel
# method.
# note: index option should not be overridden
EXCEL_EXPORT: dict[str, Any] = {}


# ---------------------------------------------------
# Dashboard "Export Data to Excel"
# ---------------------------------------------------
# When EXPORT_STORAGE has both a bucket and a backend and CELERY_CONFIG is set,
# dashboard .xlsx exports run in the background and are delivered by a
# download link. Otherwise, eligible data exports are returned directly to the
# browser.
class ExportStorageConfig(TypedDict, total=False):
    """Where generated export artifacts (dashboard Excel exports, and
    potentially other export file types) are uploaded, and how the download
    endpoint streams them back. See EXPORT_STORAGE."""

    # Destination bucket for generated export artifacts. Background exports
    # stay disabled until this and ``backend`` are set.
    bucket: str
    # Key/blob prefix for export objects: {prefix}{dashboard_id}/{job_id}.xlsx
    # A callable is invoked per export, inside the worker task (no request
    # context), for deployments where the prefix is only known at run time
    # (e.g. a multi-tenant installation scoping a shared bucket per tenant
    # from worker-ambient app config).
    key_prefix: str | Callable[[], str]
    # The storage backend (an instance implementing
    # superset.utils.export_storage.ExportStorage), the same pattern as
    # RESULTS_BACKEND or CUSTOM_SECURITY_MANAGER. There is no implicit
    # default; background exports stay disabled until one is set
    # explicitly, matching the bucket's provider:
    #   from superset.utils.s3 import S3ExportStorage      # AWS S3
    #   from superset.utils.gcs import GCSExportStorage    # Google Cloud Storage
    #   EXPORT_STORAGE["backend"] = S3ExportStorage()
    # S3ExportStorage accepts client_kwargs for boto3.client("s3", ...)
    # overrides (region_name, or an endpoint_url for S3-compatible stores
    # such as MinIO/LocalStack); credentials otherwise resolve through each
    # SDK's standard chain.
    backend: ExportStorage


EXPORT_STORAGE: ExportStorageConfig = {
    "key_prefix": "dashboard-exports/",
}
# Lifetime (seconds) of the download link shared with the user (24h). Not
# part of ExportStorageConfig: it bounds the Superset-issued link itself (see
# superset.dashboards.excel_export.download_link); each click streams the
# file from storage through Superset. Guest-initiated exports are clamped to
# a shorter lifetime (see superset.tasks.export_dashboard_excel).
EXCEL_EXPORT_LINK_TTL_SECONDS = 86400
# Viz types treated as tables in the "Export Images to Excel" mode: these charts
# stay tabular (one worksheet of data) while every other viz type is embedded as
# a rendered image. Set to None to fall back to the built-in default.
EXCEL_EXPORT_TABLE_VIZ_TYPES: set[str] | None = None

# Maximum combined query ``row_limit`` for a direct download. Queries without a
# limit use ``ROW_LIMIT``. Keep this within the request timeout.
EXCEL_EXPORT_SYNC_MAX_ROWS = 100_000

# Optional query-context builder for charts without a saved ``query_context``.
# It receives ``Slice.form_data`` and returns a payload accepted by
# ``ChartDataQueryContextSchema``, or ``None`` to use the built-in rebuild.
# Superset copies returned payloads before applying dashboard filters.
EXCEL_EXPORT_QUERY_CONTEXT_BUILDER: (
    Callable[[dict[str, Any]], dict[str, Any] | None] | None
) = None

# ---------------------------------------------------
# Time grain configurations
# ---------------------------------------------------
# List of time grains to disable in the application (see list of builtin
# time grains in superset/db_engine_specs/base.py).
# For example: to disable 1 second time grain:
# TIME_GRAIN_DENYLIST = ['PT1S']
TIME_GRAIN_DENYLIST: list[str] = []

# Additional time grains to be supported using similar definitions as in
# superset/db_engine_specs/base.py.
# For example: To add a new 2 second time grain:
# TIME_GRAIN_ADDONS = {'PT2S': '2 second'}
TIME_GRAIN_ADDONS: dict[str, str] = {}

# Implementation of additional time grains per engine.
# The column to be truncated is denoted `{col}` in the expression.
# For example: To implement 2 second time grain on clickhouse engine:
# TIME_GRAIN_ADDON_EXPRESSIONS = {
#     'clickhouse': {
#         'PT2S': 'toDateTime(intDiv(toUInt32(toDateTime({col})), 2)*2)'
#     }
# }
TIME_GRAIN_ADDON_EXPRESSIONS: dict[str, dict[str, str]] = {}

# Map of custom time grains and artificial join column producers used
# when generating the join key between results and time shifts.
# See superset/common/query_context_processor.get_aggregated_join_column
#
# Example of a join column producer that aggregates by fiscal year
# def join_producer(row: Series, column_index: int) -> str:
#    return row[index].strftime("%F")
#
# TIME_GRAIN_JOIN_COLUMN_PRODUCERS = {"P1F": join_producer}
TIME_GRAIN_JOIN_COLUMN_PRODUCERS: dict[str, Callable[[Series, int], str]] = {}

# ---------------------------------------------------
# List of viz_types not allowed in your environment
# For example: Disable pivot table and treemap:
#  VIZ_TYPE_DENYLIST = ['pivot_table', 'treemap']
# ---------------------------------------------------

VIZ_TYPE_DENYLIST: list[str] = []

# --------------------------------------------------
# Modules, datasources and middleware to be registered
# --------------------------------------------------
DEFAULT_MODULE_DS_MAP = OrderedDict(
    [
        ("superset.connectors.sqla.models", ["SqlaTable"]),
    ]
)
ADDITIONAL_MODULE_DS_MAP: dict[str, list[str]] = {}
ADDITIONAL_MIDDLEWARE: list[Callable[..., Any]] = []

# 1) https://docs.python-guide.org/writing/logging/
# 2) https://docs.python.org/2/library/logging.config.html

# Default configurator will consume the LOG_* settings below
LOGGING_CONFIGURATOR = DefaultLoggingConfigurator()

# Console Log Settings

LOG_FORMAT = "%(asctime)s:%(levelname)s:%(name)s:%(message)s"
LOG_LEVEL = logging.DEBUG if DEBUG else logging.INFO

# ---------------------------------------------------
# Enable Time Rotate Log Handler
# ---------------------------------------------------
# LOG_LEVEL = DEBUG, INFO, WARNING, ERROR, CRITICAL

ENABLE_TIME_ROTATE = False
TIME_ROTATE_LOG_LEVEL = logging.DEBUG if DEBUG else logging.INFO
FILENAME = os.path.join(DATA_DIR, "superset.log")
ROLLOVER = "midnight"
INTERVAL = 1
BACKUP_COUNT = 30

# Custom logger for auditing queries. This can be used to send ran queries to a
# structured immutable store for auditing purposes. The function is called for
# every query ran, in both SQL Lab and charts/dashboards.
# def QUERY_LOGGER(
#     database,
#     query,
#     schema=None,
#     client=None,
#     security_manager=None,
#     log_params=None,
# ):
#     pass
QUERY_LOGGER = None

# Set this API key to enable Mapbox visualizations
MAPBOX_API_KEY = os.environ.get("MAPBOX_API_KEY", "")

# Maximum number of rows returned for any analytical database query
SQL_MAX_ROW = 100000

# Maximum number of forecast periods accepted by the Prophet post-processing
# operation. Bounds resource usage when predicting into the future.
MAX_PROPHET_PERIODS = 10000

# Maximum number of rows for any query with Server Pagination in Table Viz type
TABLE_VIZ_MAX_ROW_SERVER = 500000


# Maximum number of rows displayed in SQL Lab UI
# Is set to avoid out of memory/localstorage issues in browsers. Does not affect
# exported CSVs
DISPLAY_MAX_ROW = 10000

# Default row limit for SQL Lab queries. Is overridden by setting a new limit in
# the SQL Lab UI
DEFAULT_SQLLAB_LIMIT = 1000

# Ask users for a reason before downloading data: chart CSV/XLSX exports
# (Explore, dashboards, drill-by), SQL Lab CSV exports and the dashboard-wide
# Excel export. Those endpoints reject requests without a ``download_reason``;
# the event logger records it in ``logs.json`` (Security → Action Log).
# Client-side exports of already-loaded data (Explore "current view") ask
# for the reason too and record it through the frontend event log.
REQUIRE_DOWNLOAD_REASON = False

# Dataset datetime format detection settings
# Auto-detect datetime formats on dataset creation/refresh
DATASET_AUTO_DETECT_DATETIME_FORMATS = True

# Sample size for datetime format detection
DATETIME_FORMAT_DETECTION_SAMPLE_SIZE = 1000

# The limit for the Superset Meta DB when the feature flag ENABLE_SUPERSET_META_DB is on
SUPERSET_META_DB_LIMIT: int | None = 1000

# Master switch for entity-version-history capture. A falsy value disables
# version writes while keeping existing history available read-only through the
# ``/versions/`` endpoints when VERSION_HISTORY is enabled; Restore is
# unavailable while capture is disabled.
ENABLE_VERSIONING_CAPTURE: bool = utils.parse_boolean_string(
    os.environ.get("ENABLE_VERSIONING_CAPTURE", "true")
)

# Optional runtime predicate receiving the SQLAlchemy Session. Hosts must return
# a tenant-local decision stable for the transaction, and handle expected service
# unavailability without raising. None preserves OSS capture behavior. This does
# not override the startup kill switch or authorize untracked version restores.
# Version reads (ETag / version info on the chart, dashboard and dataset APIs)
# consult it with the same request session as the save they accompany.
VERSIONING_CAPTURE_PREDICATE: Callable[[Session], bool] | None = None

# Retention window (days) for entity version history. Version rows
# whose owning ``version_transaction.issued_at`` is older than this
# value are pruned by the ``version_history.prune_old_versions``
# Celery beat task (registered below in ``CeleryConfig.beat_schedule``).
# If any row anchored at a transaction is live
# (``end_transaction_id IS NULL``), that entire transaction is preserved.
# Baseline rows (``operation_type=0``) and closed historical rows otherwise
# age out alongside the rest. Zero disables pruning; -1 makes historical rows
# eligible on the next scheduled run, using the run's clock as the cutoff.
# Read from environment variable of the same name.
_DEFAULT_VERSION_HISTORY_RETENTION_DAYS: int = 30
# Keep cutoff arithmetic comfortably inside ``datetime``'s supported range
# while allowing retention windows far beyond any practical deployment age.
_MAX_VERSION_HISTORY_RETENTION_DAYS: int = 36_500


def _parse_version_history_retention_days() -> int:
    """Parse the retention window without making invalid input fatal."""
    value: str | None = os.environ.get("VERSION_HISTORY_RETENTION_DAYS")
    legacy_value: str | None = os.environ.get("SUPERSET_VERSION_HISTORY_RETENTION_DAYS")
    legacy: bool = False
    if value is None:
        value = legacy_value
        legacy = value is not None
    elif legacy_value is not None:
        _warn_legacy_version_history_retention_days()
    if value is None:
        return _DEFAULT_VERSION_HISTORY_RETENTION_DAYS
    return _normalize_version_history_retention_days(value, legacy=legacy)


def _warn_legacy_version_history_retention_days() -> None:
    """Warn about a configured legacy key even when its value is ignored."""
    logger.warning(
        "SUPERSET_VERSION_HISTORY_RETENTION_DAYS is deprecated; "
        "use VERSION_HISTORY_RETENTION_DAYS. "
        "Legacy nonpositive values disable pruning."
    )


def _normalize_version_history_retention_days(value: object, *, legacy: bool) -> int:
    """Normalize released legacy values without shortening retention on upgrade."""
    name: str = (
        "SUPERSET_VERSION_HISTORY_RETENTION_DAYS"
        if legacy
        else "VERSION_HISTORY_RETENTION_DAYS"
    )
    try:
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            raise ValueError("Retention must be integer days")
        retention_days: int = int(value)
    except ValueError:
        logger.warning("Invalid %s=%r; skipping pruning", name, value)
        return 0
    if legacy:
        _warn_legacy_version_history_retention_days()
        if retention_days <= 0:
            return 0
    if retention_days < -1:
        logger.warning("Invalid negative %s; skipping pruning", name)
        return 0
    if retention_days > _MAX_VERSION_HISTORY_RETENTION_DAYS:
        logger.warning(
            "%s=%r exceeds the maximum of %d; skipping pruning",
            name,
            value,
            _MAX_VERSION_HISTORY_RETENTION_DAYS,
        )
        return 0
    if retention_days == -1:
        logger.warning(
            "%s=-1 makes history eligible for "
            "immediate pruning on the next scheduled run; use 0 to disable",
            name,
        )
    return retention_days


VERSION_HISTORY_RETENTION_DAYS: int = _parse_version_history_retention_days()
# Maximum committed transactions pruned per scheduled run; 0 or None is unlimited.
# Set an int in superset_config.py; this key has no automatic environment parsing.
VERSION_HISTORY_PRUNE_MAX_TRANSACTIONS_PER_RUN: int | None = 1000
# Set a bool in superset_config.py; this key has no automatic environment parsing.
VERSION_HISTORY_PRUNE_DRY_RUN: bool = False
_version_history_retention_seed: int = VERSION_HISTORY_RETENTION_DAYS

# Sentinel for "key not configured at all", distinct from any configured value
# (including ``None``), shared with the retention task's runtime lookup.
_MISSING_RETENTION: object = object()


def _resolve_version_history_retention_days(
    canonical: object, legacy: object, *, seed: int
) -> int:
    """Combine the canonical and legacy retention settings into integer days.

    *canonical* and *legacy* are the raw configured values of
    ``VERSION_HISTORY_RETENTION_DAYS`` and the deprecated
    ``SUPERSET_VERSION_HISTORY_RETENTION_DAYS``, or ``_MISSING_RETENTION``
    when the key is absent. *seed* is the environment-parsed default the
    canonical key started from, which is what makes a star-imported default
    indistinguishable from an explicit same-value override. Invalid values
    normalize to ``0`` (pruning deferred) rather than raising, so a bad value
    can neither select immediate cleanup nor fail the caller. Precedence: a
    ``VERSION_HISTORY_RETENTION_DAYS`` environment variable (read here) beats
    the legacy key outright; otherwise a canonical value wins unless it equals
    *seed* while the legacy key differs, and a lone legacy value applies.

    This is the single policy for both config load (below) and the
    ``version_history.prune_old_versions`` task, which re-reads the live
    ``app.config`` because hosts may set either key after import.
    """
    canonical_days: int = (
        seed
        if canonical is _MISSING_RETENTION
        else _normalize_version_history_retention_days(canonical, legacy=False)
    )
    if legacy is _MISSING_RETENTION:
        return canonical_days
    if "VERSION_HISTORY_RETENTION_DAYS" in os.environ or (
        canonical is not _MISSING_RETENTION and canonical_days != seed
    ):
        _warn_legacy_version_history_retention_days()
        return canonical_days
    legacy_days: int = _normalize_version_history_retention_days(legacy, legacy=True)
    if canonical is _MISSING_RETENTION:
        return legacy_days
    # A star-imported default is indistinguishable from an explicit same-value
    # override. Keep the non-destructive interpretation when the old key differs.
    return 0 if 0 in (canonical_days, legacy_days) else max(canonical_days, legacy_days)


# Adds a warning message on sqllab save query and schedule query modals.
SQLLAB_SAVE_WARNING_MESSAGE = None
SQLLAB_SCHEDULE_WARNING_MESSAGE = None

# Max payload size (MB) for SQL Lab to prevent browser hangs with large results.
SQLLAB_PAYLOAD_MAX_MB = None

# Maximum UTF-8 byte length of a SQL script accepted by the SQL parser.
# Scripts longer than this are rejected before being handed to sqlglot, which
# bounds parser memory and CPU usage. The bound is in bytes (not Unicode
# code points) so multi-byte payloads cannot exceed the intended memory cap.
# Set to None to disable the check.
SQL_MAX_PARSE_LENGTH: int | None = 1_000_000

# Force refresh while auto-refresh in dashboard
DASHBOARD_AUTO_REFRESH_MODE: Literal["fetch", "force"] = "force"
# Dashboard auto refresh intervals
DASHBOARD_AUTO_REFRESH_INTERVALS = [
    [0, "Don't refresh"],
    [10, "10 seconds"],
    [30, "30 seconds"],
    [60, "1 minute"],
    [300, "5 minutes"],
    [1800, "30 minutes"],
    [3600, "1 hour"],
    [21600, "6 hours"],
    [43200, "12 hours"],
    [86400, "24 hours"],
]

# Performance optimization: Return only custom tags in dashboard list API
# When enabled, filters out implicit tags (owner, type, favorited_by) at SQL JOIN level
# Reduces response payload and query time for dashboards with many editors
DASHBOARD_LIST_CUSTOM_TAGS_ONLY: bool = False

# This is used as a workaround for the alerts & reports scheduler task to get the time
# celery beat triggered it, see https://github.com/celery/celery/issues/6974 for details
CELERY_BEAT_SCHEDULER_EXPIRES = timedelta(weeks=1)

# Default celery config is to use SQLA as a broker, in a production setting
# you'll want to use a proper broker as specified here:
# https://docs.celeryq.dev/en/stable/getting-started/backends-and-brokers/index.html


class CeleryConfig:  # pylint: disable=too-few-public-methods
    broker_url = "sqla+sqlite:///celerydb.sqlite"
    imports = (
        "superset.sql_lab",
        "superset.tasks.deletion_retention",
        "superset.tasks.scheduler",
        "superset.tasks.thumbnails",
        "superset.tasks.cache",
        "superset.tasks.slack",
        "superset.tasks.export_dashboard_excel",
        "superset.tasks.version_history_retention",
    )
    result_backend = "db+sqlite:///celery_results.sqlite"
    worker_prefetch_multiplier = 1
    task_acks_late = False
    task_annotations = {
        "sql_lab.get_sql_results": {
            "rate_limit": "100/s",
        },
    }
    beat_schedule = {
        "reports.scheduler": {
            "task": "reports.scheduler",
            "schedule": crontab(minute="*", hour="*"),
            "options": {"expires": int(CELERY_BEAT_SCHEDULER_EXPIRES.total_seconds())},
        },
        "reports.prune_log": {
            "task": "reports.prune_log",
            "schedule": crontab(minute=0, hour=0),
        },
        # Entity version-history retention. Daily at 03:00; the task
        # itself short-circuits when VERSION_HISTORY_RETENTION_DAYS
        # is zero (disabled) or below -1 (invalid).
        "version_history.prune_old_versions": {
            "task": "version_history.prune_old_versions",
            "schedule": crontab(minute=0, hour=3),
        },
        "deletion_retention.purge_soft_deleted": {
            "task": "deletion_retention.purge_soft_deleted",
            "schedule": crontab(minute=0, hour=0),
        },
        # Purge-audit retention. Daily at 03:30, offset from the purge task
        # and the version-history prune; the task itself reports and skips
        # when PURGE_AUDIT_PRUNING_ENABLED is False.
        "deletion_retention.prune_purge_audit": {
            "task": "deletion_retention.prune_purge_audit",
            "schedule": crontab(minute=30, hour=3),
        },
        # Uncomment to enable pruning of the query table
        # "prune_query": {
        #     "task": "prune_query",
        #     "schedule": crontab(minute=0, hour=0, day_of_month=1),
        #     "kwargs": {"retention_period_days": 180},
        # },
        # Uncomment to enable pruning of the logs table
        # "prune_logs": {
        #     "task": "prune_logs",
        #     "schedule": crontab(minute="*", hour="*"),
        #     "kwargs": {"retention_period_days": 180, "max_rows_per_run": 10000},
        # },
        # Uncomment to enable reaping of orphaned GTF tasks — active tasks whose
        # worker died without finishing them. Runs on a short interval (reaping
        # latency, incl. cancelling an abandoned warehouse query, tracks this
        # cadence). Independent of prune_tasks below, which is a heavy retention
        # delete better run infrequently.
        # "reap_orphaned_tasks": {
        #     "task": "reap_orphaned_tasks",
        #     "schedule": crontab(minute="*", hour="*"),
        # },
        # Uncomment to enable pruning of the tasks table (retention delete of old
        # terminal rows).
        # "prune_tasks": {
        #     "task": "prune_tasks",
        #     "schedule": crontab(minute=0, hour=0),
        #     "kwargs": {"retention_period_days": 90, "max_rows_per_run": 10000},
        # },
        # Uncomment to enable pruning of expired entries from the key-value store
        # (for example, rows left behind by the metastore cache backend)
        # "prune_key_value": {
        #     "task": "prune_key_value",
        #     "schedule": crontab(minute=0, hour=0),
        #     "kwargs": {"max_rows_per_run": 10000},
        # },
        # Uncomment to enable Slack channel cache warm-up
        # "slack.cache_channels": {
        #     "task": "slack.cache_channels",
        #     "schedule": crontab(minute="0", hour="*"),
        # },
    }


CELERY_CONFIG: type[CeleryConfig] | None = CeleryConfig

# Set celery config to None to disable all the above configuration
# CELERY_CONFIG = None

# Additional static HTTP headers to be served by your Superset server. Note
# Flask-Talisman applies the relevant security HTTP headers.
#
# DEFAULT_HTTP_HEADERS: sets default values for HTTP headers. These may be overridden
# within the app
# OVERRIDE_HTTP_HEADERS: sets override values for HTTP headers. These values will
# override anything set within the app
DEFAULT_HTTP_HEADERS: dict[str, Any] = {}
OVERRIDE_HTTP_HEADERS: dict[str, Any] = {}
HTTP_HEADERS: dict[str, Any] = {}

# The db id here results in selecting this one as a default in SQL Lab
DEFAULT_DB_ID = None

# Timeout duration for SQL Lab synchronous queries
SQLLAB_TIMEOUT = int(timedelta(seconds=30).total_seconds())

# BigQuery max fetch size in MB (limits memory usage when fetching large results
# that are rendered in the browser). Rows past the estimated budget are dropped
# and the chart or SQL Lab result reports the truncation. Chart CSV/XLSX/JSON
# downloads and SQL Lab CSV re-execution bypass the cap. SQL Lab scripts unsafe
# to re-execute export only stored rows, which may remain capped (see UPDATING.md).
# Set to None (or 0) to disable the cap.
BQ_FETCH_MAX_MB: int | None = 200

# Timeout duration for SQL Lab query validation
SQLLAB_VALIDATION_TIMEOUT = int(timedelta(seconds=10).total_seconds())

# SQLLAB_DEFAULT_DBID
SQLLAB_DEFAULT_DBID = None

# The MAX duration a query can run for before being killed by celery.
SQLLAB_ASYNC_TIME_LIMIT_SEC = int(timedelta(hours=6).total_seconds())

# Some databases support running EXPLAIN queries that allow users to estimate
# query costs before they run. These EXPLAIN queries should have a small
# timeout.
SQLLAB_QUERY_COST_ESTIMATE_TIMEOUT = int(timedelta(seconds=10).total_seconds())

# Timeout duration for SQL Lab fetching query results by the resultsKey.
# 0 means no timeout.
SQLLAB_QUERY_RESULT_TIMEOUT = 0

# Connect/read timeout (in seconds) for the synchronous network call made when
# detecting ODPS (MaxCompute) partition info during table preview. Prevents an
# unreachable or slow ODPS endpoint from blocking the web worker indefinitely.
ODPS_PARTITION_DETECT_TIMEOUT = int(timedelta(seconds=30).total_seconds())

# The cost returned by the databases is a relative value; in order to map the cost to
# a tangible value you need to define a custom formatter that takes into consideration
# your specific infrastructure. For example, you could analyze queries a posteriori by
# running EXPLAIN on them, and compute a histogram of relative costs to present the
# cost as a percentile, this step is optional as every db engine spec has its own
# query cost formatter, but it you wanna customize it you can define it inside the config:  # noqa: E501

# def postgres_query_cost_formatter(
#     result: List[Dict[str, Any]]
# ) -> List[Dict[str, str]]:
#     # 25, 50, 75% percentiles
#     percentile_costs = [100.0, 1000.0, 10000.0]
#
#     out = []
#     for row in result:
#         relative_cost = row["Total cost"]
#         percentile = bisect.bisect_left(percentile_costs, relative_cost) + 1
#         out.append({
#             "Relative cost": relative_cost,
#             "Percentile": str(percentile * 25) + "%",
#         })
#
#     return out
#
# QUERY_COST_FORMATTERS_BY_ENGINE: {"postgresql": postgres_query_cost_formatter}
QUERY_COST_FORMATTERS_BY_ENGINE: dict[
    str, Callable[[list[dict[str, Any]]], list[dict[str, Any]]]
] = {}

# Flag that controls if limit should be enforced on the CTA (create table as queries).
SQLLAB_CTAS_NO_LIMIT = False

# This allows you to define custom logic around the "CREATE TABLE AS" or CTAS feature
# in SQL Lab that defines where the target schema should be for a given user.
# Database `CTAS Schema` has a precedence over this setting.
# Example below returns a username and CTA queries will write tables into the schema
# name `username`
# SQLLAB_CTAS_SCHEMA_NAME_FUNC = lambda database, user, schema, sql: user.username
# This is move involved example where depending on the database you can leverage data
# available to assign schema for the CTA query:
# def compute_schema_name(database: Database, user: User, schema: str, sql: str) -> str:
#     if database.name == 'mysql_payments_slave':
#         return 'tmp_superset_schema'
#     if database.name == 'presto_gold':
#         return user.username
#     if database.name == 'analytics':
#         if 'analytics' in [r.name for r in user.roles]:
#             return 'analytics_cta'
#         else:
#             return f'tmp_{schema}'
# Function accepts database object, user object, schema name and sql that will be run.
SQLLAB_CTAS_SCHEMA_NAME_FUNC: (
    None | (Callable[[Database, models.User, str, str], str])
) = None

# If enabled, it can be used to store the results of long-running queries
# in SQL Lab by using the "Run Async" button/feature
RESULTS_BACKEND: BaseCache | None = None

# Use PyArrow and MessagePack for async query results serialization,
# rather than JSON. This feature requires additional testing from the
# community before it is fully adopted, so this config option is provided
# in order to disable should breaking issues be discovered.
RESULTS_BACKEND_USE_MSGPACK = True

# The S3 bucket where you want to store your external hive tables created
# from CSV files. For example, 'companyname-superset'
CSV_TO_HIVE_UPLOAD_S3_BUCKET = None

# The directory within the bucket specified above that will
# contain all the external tables
CSV_TO_HIVE_UPLOAD_DIRECTORY = "EXTERNAL_HIVE_TABLES/"


# Function that creates upload directory dynamically based on the
# database used, user and schema provided.
def CSV_TO_HIVE_UPLOAD_DIRECTORY_FUNC(  # pylint: disable=invalid-name  # noqa: N802
    database: Database,
    user: models.User,  # pylint: disable=unused-argument
    schema: str | None,
) -> str:
    # Note the final empty path enforces a trailing slash.
    return os.path.join(
        CSV_TO_HIVE_UPLOAD_DIRECTORY, str(database.id), schema or "", ""
    )


# The namespace within hive where the tables created from
# uploading CSVs will be stored.
UPLOADED_CSV_HIVE_NAMESPACE: str | None = None


# Function that computes the allowed schemas for the CSV uploads.
# Allowed schemas will be a union of schemas_allowed_for_file_upload
# db configuration and a result of this function.
def allowed_schemas_for_csv_upload(  # pylint: disable=unused-argument
    database: Database,
    user: models.User,
) -> list[str]:
    return [UPLOADED_CSV_HIVE_NAMESPACE] if UPLOADED_CSV_HIVE_NAMESPACE else []


ALLOWED_USER_CSV_SCHEMA_FUNC = allowed_schemas_for_csv_upload

# Values that should be treated as nulls for the csv uploads.
CSV_DEFAULT_NA_NAMES = list(STR_NA_VALUES)

# Values that should be treated as nulls for scheduled reports CSV processing.
# If not set or None, defaults to standard pandas NA handling behavior.
# Set to a custom list to control which values should be treated as null.
# Examples:
# REPORTS_CSV_NA_NAMES = None  # Use default pandas NA handling (backwards compatible)
# REPORTS_CSV_NA_NAMES = []    # Disable all automatic NA conversion
# REPORTS_CSV_NA_NAMES = ["", "NULL", "null"]  # Only treat these specific values as NA
REPORTS_CSV_NA_NAMES: list[str] | None = None

# Chunk size for reading CSV files during uploads
# Smaller values use less memory but may be slower for large files
READ_CSV_CHUNK_SIZE = 1000

# A dictionary of items that gets merged into the Jinja context for
# SQL Lab. The existing context gets updated with this dictionary,
# meaning values for existing keys get overwritten by the content of this
# dictionary. Exposing functionality through JINJA_CONTEXT_ADDONS has security
# implications as it opens a window for a user to execute untrusted code.
# It's important to make sure that the objects exposed (as well as objects attached
# to those objects) are harmless. We recommend only exposing simple/pure functions that
# return native types.
JINJA_CONTEXT_ADDONS: dict[str, Callable[..., Any]] = {}

# A dictionary of macro template processors (by engine) that gets merged into global
# template processors. The existing template processors get updated with this
# dictionary, which means the existing keys get overwritten by the content of this
# dictionary. The customized addons don't necessarily need to use Jinja templating
# language. This allows you to define custom logic to process templates on a per-engine
# basis. Example value = `{"presto": CustomPrestoTemplateProcessor}`
CUSTOM_TEMPLATE_PROCESSORS: dict[str, type[BaseTemplateProcessor]] = {}

# Roles that are controlled by the API / Superset and should not be changed
# by humans.
ROBOT_PERMISSION_ROLES = ["Public", "Gamma", "Alpha", "Admin", "sql_lab"]

CONFIG_PATH_ENV_VAR = "SUPERSET_CONFIG_PATH"

# Extension startup update configuration
EXTENSION_STARTUP_LOCK_TIMEOUT = 30  # Timeout in seconds for extension update locks

# If a callable is specified, it will be called at app startup while passing
# a reference to the Flask app. This can be used to alter the Flask app
# in whatever way.
# example: FLASK_APP_MUTATOR = lambda x: x.before_request = f
FLASK_APP_MUTATOR = None

# smtp server configuration
SMTP_HOST = "localhost"
SMTP_STARTTLS = True
SMTP_SSL = False
SMTP_PORT = 25
# SMTP credentials, each either a string or a callable returning a string
# (mirroring SLACK_API_TOKEN). A callable is called on every email send, so
# rotated credentials are picked up without a restart. See "Rotating SMTP
# credentials" in the alerts and reports docs.
SMTP_USER: Callable[[], str] | str | None = "superset"
SMTP_PASSWORD: Callable[[], str] | str | None = "superset"  # noqa: S105
SMTP_MAIL_FROM = "superset@superset.com"
# If True creates a default SSL context with ssl.Purpose.SERVER_AUTH using the
# default system root CA certificates. This makes STARTTLS/SSL connections to the
# SMTP server validate the server's certificate against the trusted CA store.
# Defaults to True so the mail server identity is verified out of the box. Set to
# False to restore the previous behavior of skipping certificate validation (for
# example, when using a self-signed certificate that is not in the system CA
# store).
SMTP_SSL_SERVER_AUTH = True
# Socket timeout (in seconds) for the SMTP connection used when sending
# alert/report emails. Without a timeout the underlying socket blocks
# indefinitely if the SMTP server becomes unreachable, which leaves report
# schedules stuck in the WORKING state. Set to None to disable (not recommended).
SMTP_TIMEOUT = 30
ENABLE_CHUNK_ENCODING = False

# Whether to bump the logging level to ERROR on the flask_appbuilder package
# Set to False if/when debugging FAB related issues like
# permission management
SILENCE_FAB = True

FAB_ADD_SECURITY_VIEWS = True
FAB_ADD_SECURITY_API = True
FAB_ADD_SECURITY_PERMISSION_VIEW = False
FAB_ADD_SECURITY_VIEW_MENU_VIEW = False
FAB_ADD_SECURITY_PERMISSION_VIEWS_VIEW = False

# API Key Authentication via FAB SecurityManager
# FAB reads this config directly to register the ApiKeyApi blueprint.
# The FAB_API_KEY_ENABLED feature flag (in DEFAULT_FEATURE_FLAGS) controls
# the frontend UI visibility independently.
FAB_API_KEY_ENABLED = False
FAB_API_KEY_PREFIXES = ["sst_"]

# The link to a page containing common errors and their resolutions
# It will be appended at the bottom of sql_lab errors.
TROUBLESHOOTING_LINK = ""

# CSRF token timeout, set to None for a token that never expires
WTF_CSRF_TIME_LIMIT = int(timedelta(weeks=1).total_seconds())

# This link should lead to a page with instructions on how to gain access to a
# Datasource. It is surfaced as a "Request Access" link on data-permission
# errors (e.g. when a viewer opens a chart whose dataset they cannot access).
# The URL may include any of these placeholders, which are substituted with
# URL-encoded values so the link can deep-link into an access-request system:
#   {datasource_id}    - id of the denied dataset (datasource errors)
#   {table_names}      - comma-separated denied table names (table/SQL errors)
#   {username}         - the requesting user's username
# {datasource_name} was retired: the link is shown to a user who was just denied
# the dataset, so its name must not be templated in. A URL still using it keeps
# the placeholder literal (and logs a warning) rather than rendering it empty.
# A URL with no placeholders is used as-is. Example:
#   "https://access.example.com/request?dataset={datasource_id}&user={username}"
PERMISSION_INSTRUCTIONS_LINK = ""

# Integrate external Blueprints to the app by passing them to your
# configuration. These blueprints will get integrated in the app
BLUEPRINTS: list[Blueprint] = []

# Provide a callable that receives a tracking_url and returns another
# URL. This is used to translate internal Hadoop job tracker URL
# into a proxied one


# Transform SQL query tracking url for Hive and Presto engines. You may also
# access information about the query itself by adding a second parameter
# to your transformer function, e.g.:
#   TRACKING_URL_TRANSFORMER = (
#       lambda url, query: url if is_fresh(query) else None
#   )
# pylint: disable-next=unnecessary-lambda-assignment
TRACKING_URL_TRANSFORMER = lambda url: url  # noqa: E731


# customize the polling time of each engine
DB_POLL_INTERVAL_SECONDS: dict[str, int] = {}

# Interval between consecutive polls when using Presto Engine
# See here: https://github.com/dropbox/PyHive/blob/8eb0aeab8ca300f3024655419b93dad926c1a351/pyhive/presto.py#L93  # noqa: E501
PRESTO_POLL_INTERVAL = int(timedelta(seconds=1).total_seconds())

# Allow list of custom authentications for each DB engine.
# Example:
# from your.module import AuthClass
# from another.extra import auth_method
#
# ALLOWED_EXTRA_AUTHENTICATIONS: Dict[str, Dict[str, Callable[..., Any]]] = {
#     "trino": {
#         "custom_auth": AuthClass,
#         "another_auth_method": auth_method,
#     },
# }
ALLOWED_EXTRA_AUTHENTICATIONS: dict[str, dict[str, Callable[..., Any]]] = {}

# The id of a template dashboard that should be copied to every new user
DASHBOARD_TEMPLATE_ID = None


# A context manager that wraps the call to `create_engine`. This can be used for many
# things, such as chrooting to prevent 3rd party drivers to access the filesystem, or
# setting up custom configuration for database drivers.
@contextmanager
def engine_context_manager(  # pylint: disable=unused-argument
    database: Database,
    catalog: str | None,
    schema: str | None,
) -> Iterator[None]:
    yield None


ENGINE_CONTEXT_MANAGER = engine_context_manager

# A callable that allows altering the database connection URL and params
# on the fly, at runtime. This allows for things like impersonation or
# arbitrary logic. For instance you can wire different users to
# use different connection parameters, or pass their email address as the
# username. The function receives the connection uri object, connection
# params, the username, and returns the mutated uri and params objects.
# Example:
#   def DB_CONNECTION_MUTATOR(uri, params, username, security_manager, source):
#       user = security_manager.find_user(username=username)
#       if user and user.email:
#           uri = uri.set(username=user.email)
#       return uri, params
#
# SQLAlchemy's ``URL`` is immutable, so build a new one with ``uri.set(...)``
# (or ``uri.update_query_dict(...)``) and return it; assigning to its
# attributes raises an error. The returned uri and params are passed directly
# to sqlalchemy as `create_engine(url, **params)`
DB_CONNECTION_MUTATOR = None


# A callable that is invoked for every invocation of DB Engine Specs
# which allows for custom validation of the engine URI.
# See: superset.db_engine_specs.base.BaseEngineSpec.validate_database_uri
# Example:
#   def DB_ENGINE_URI_VALIDATOR(sqlalchemy_uri: URL):
#       if not <some condition>:
#           raise Exception("URI invalid")
#
DB_SQLA_URI_VALIDATOR: Callable[[URL], None] | None = None

# A set of disallowed SQL functions per engine. This is used to restrict the use of
# unsafe SQL functions in SQL Lab and Charts. The keys of the dictionary are the engine
# names, and the values are sets of disallowed functions.
DISALLOWED_SQL_FUNCTIONS: dict[str, set[str]] = {
    # PostgreSQL functions that could reveal sensitive information
    "postgresql": {
        # System information functions
        "current_database",
        "current_schema",
        "current_user",
        "session_user",
        "current_setting",
        "version",
        # Network/server information functions
        "inet_client_addr",
        "inet_client_port",
        "inet_server_addr",
        "inet_server_port",
        # File system functions
        "pg_read_file",
        "pg_ls_dir",
        "pg_read_binary_file",
        "pg_stat_file",
        "pg_ls_logdir",
        "pg_ls_waldir",
        "pg_ls_tmpdir",
        "pg_ls_archive_statusdir",
        "pg_ls_logicalsnapdir",
        "pg_ls_logicalmapdir",
        "pg_ls_replslotdir",
        "pg_ls_summariesdir",
        # PostgreSQL large-object functions: writers can plant arbitrary
        # bytes on the server filesystem (lo_export, lo_from_bytea, lowrite,
        # lo_put, lo_create, lo_creat, lo_import), readers can pull bytes back
        # out (lo_get, loread), lo_truncate/lo_truncate64 shrink existing
        # large objects, and lo_unlink deletes them outright. Defense-in-depth
        # on top of is_mutating()'s function-name check.
        "lo_from_bytea",
        "lo_export",
        "lo_import",
        "lo_put",
        "lo_create",
        "lo_creat",
        "lowrite",
        "lo_get",
        "loread",
        "lo_truncate",
        "lo_truncate64",
        "lo_unlink",
        # XML functions that can execute SQL. These read tables with no FROM
        # clause and no sub-query of their own, so a gate that reasons about
        # table references alone cannot see them -- the whole family has to be
        # named here. All four shapes, for each of database / schema / table /
        # query.
        "database_to_xml",
        "database_to_xmlschema",
        "database_to_xml_and_xmlschema",
        "schema_to_xml",
        "schema_to_xmlschema",
        "schema_to_xml_and_xmlschema",
        "query_to_xml",
        "query_to_xmlschema",
        "query_to_xml_and_xmlschema",
        "table_to_xml",
        "table_to_xmlschema",
        "table_to_xml_and_xmlschema",
        # Full-text search functions that run their text argument as a query.
        # Same blind spot as the XML family above: the query they execute is a
        # string, so it has no FROM clause and no sub-query of its own for a
        # table-reference gate to see.
        "ts_rewrite",
        "ts_stat",
        # Other potentially dangerous functions
        "pg_sleep",
        "pg_terminate_backend",
        # dblink functions can open separate connections and auto-commit
        # writes, bypassing the read-only gate entirely
        "dblink",
        "dblink_exec",
        "dblink_connect",
        "dblink_connect_u",
        "dblink_send_query",
        # State-mutating functions callable via SELECT
        "pg_cancel_backend",
        "pg_reload_conf",
        "pg_rotate_logfile",
        "pg_stat_reset",
        "pg_switch_wal",
        "pg_logical_emit_message",
        "pg_create_restore_point",
        "pg_drop_replication_slot",
        # Sequence functions that change state through a plain SELECT.
        "setval",
        "nextval",
    },
    # MySQL functions and variables that could reveal sensitive information
    "mysql": {
        # Functions
        "database",
        "schema",
        "current_user",
        "session_user",
        "system_user",
        "user",
        "version",
        "connection_id",
        "load_file",
        "sleep",
        "benchmark",
        "kill",
        # Operating-system command UDFs (lib_mysqludf_sys)
        "sys_exec",
        "sys_eval",
        "sys_get",
        "sys_set",
    },
    # SQLite functions that could reveal sensitive information
    "sqlite": {
        "sqlite_version",
        "sqlite_source_id",
        "sqlite_offset",
        "sqlite_compileoption_used",
        "sqlite_compileoption_get",
        "load_extension",
    },
    # Microsoft SQL Server functions
    "mssql": {
        "db_name",
        "suser_sname",
        "user_name",
        "host_name",
        "host_id",
        "suser_id",
        "system_user",
        "current_user",
        "original_login",
        "xp_cmdshell",
        "xp_regread",
        "xp_fileexist",
        "xp_dirtree",
        "serverproperty",
        "is_srvrolemember",
        "has_dbaccess",
        "fn_virtualfilestats",
        "fn_servershareddrives",
        # Row-set providers that read files or query another data source
        "openrowset",
        "opendatasource",
        "openquery",
    },
    # Clickhouse functions
    "clickhouse": {
        "currentUser",
        "currentDatabase",
        "hostName",
        "currentRoles",
        "version",
        "buildID",
        "url",
        "filesystemPath",
        "getOSInformation",
        "getMacro",
        "getSetting",
        # Table functions that read from locations outside the configured
        # database (other servers, object storage, filesystems, other databases).
        # Matching is by name and does not resolve aliases, so aliases are
        # listed alongside their targets. This list is not exhaustive;
        # restrict external reads at the source with ClickHouse's `SOURCES`
        # grants.
        "remote",
        "remoteSecure",
        "s3",
        "s3Cluster",
        "gcs",
        "oss",
        "urlCluster",
        "file",
        "fileCluster",
        "hdfs",
        "hdfsCluster",
        "mysql",
        "postgresql",
        "mongodb",
        "jdbc",
        "odbc",
        "azureBlobStorage",
        "redis",
        "sqlite",
        "cosn",
        "azureBlobStorageCluster",
        "iceberg",
        "icebergS3",
        "icebergAzure",
        "icebergHDFS",
        "icebergLocal",
        "icebergS3Cluster",
        "icebergAzureCluster",
        "icebergHDFSCluster",
        "icebergCluster",
        "icebergLocalCluster",
        "deltaLake",
        "deltaLakeS3",
        "deltaLakeAzure",
        "deltaLakeLocal",
        "deltaLakeCluster",
        "deltaLakeS3Cluster",
        "deltaLakeAzureCluster",
    },
    # Oracle functions that run a query handed to them as text. Same blind spot
    # as PostgreSQL's XML and full-text families above: the statement they
    # execute is a string, so the expression has no FROM clause and no
    # sub-query of its own for a table-reference gate to see, and the rows come
    # back without the dataset grants or row-level security the caller is
    # subject to.
    #
    # Named bare rather than package-qualified: `DBMS_XMLGEN.GETXML(...)`
    # matches on the leaf `GETXML` whatever package or schema prefixes it.
    # `getclobval` and `extract` are deliberately absent -- they read an XMLType
    # the caller already has rather than building one from a query.
    "oracle": {
        "getxml",
        "getxmltype",
        "newcontext",
        "newcontextfromhierarchy",
        # Reads a table by path string, e.g.
        # ``DBURITYPE('/HR/EMPLOYEES/ROW[ID=1]/SALARY').getclob()``, which is
        # the same blind spot as the above with no function argument to
        # inspect -- and ``PUBLIC`` holds execute on it by default.
        "dburitype",
        # The same reader through its factory, and its sibling URI types.
        "geturi",
        "xdburitype",
        "httpuritype",
        # File, network and LDAP packages, always called package-qualified
        # (``UTL_HTTP.REQUEST(...)`` or, with no arguments, without
        # parentheses); the entry names the whole package.
        "utl_http",
        "utl_tcp",
        "utl_smtp",
        "utl_file",
        "utl_inaddr",
        "dbms_ldap",
    },
    # Hive, Spark and Databricks JVM reflection functions, which call a Java
    # static method named in their arguments. Listed under each engine string
    # since most Databricks specs do not inherit from the Hive spec.
    "hive": {"reflect", "java_method", "try_reflect"},
    "spark": {"reflect", "java_method", "try_reflect"},
    "databricks": {"reflect", "java_method", "try_reflect"},
}

# Per-engine blocklist of system catalog tables/views that should not be queried.
# Prevents information disclosure through system catalog access.
DISALLOWED_SQL_TABLES: dict[str, set[str]] = {
    "postgresql": {
        "pg_stat_activity",
        "pg_roles",
        "pg_shadow",
        "pg_authid",
        "pg_settings",
        "pg_config",
        "pg_hba_file_rules",
        "pg_stat_ssl",
        "pg_stat_replication",
        "pg_stat_wal_receiver",
        "pg_user",
        # The SQL-standard `information_schema` views expose table /
        # column / privilege / view-definition metadata across the entire
        # database role the connection user can see. Entries are
        # schema-qualified so `check_tables_present` only matches when the
        # reference resolves to `information_schema.<view>` -- either written
        # explicitly or as an unqualified name under an `information_schema`
        # search_path -- not any user table that happens to share a name.
        "information_schema.tables",
        "information_schema.columns",
        "information_schema.schemata",
        "information_schema.views",
        "information_schema.routines",
        "information_schema.role_table_grants",
        "information_schema.role_column_grants",
        "information_schema.role_routine_grants",
        "information_schema.table_privileges",
        "information_schema.column_privileges",
        "information_schema.usage_privileges",
        "information_schema.key_column_usage",
        "information_schema.table_constraints",
        "information_schema.referential_constraints",
        "information_schema.view_table_usage",
        "information_schema.applicable_roles",
        "information_schema.enabled_roles",
    },
    "mysql": {
        "mysql.user",
        # MariaDB 10.4+ keeps credentials here; `mysql.user` is a view over it.
        "mysql.global_priv",
        "performance_schema.threads",
        "performance_schema.processlist",
    },
    "mssql": {
        "sys.server_principals",
        "sys.sql_logins",
        "sys.configurations",
    },
}

# These denylists are keyed by ``db_engine_spec.engine``. ``MariaDBEngineSpec``
# and ``ClickHouseConnectEngineSpec`` derive from the MySQL and ClickHouse specs
# but report ``"mariadb"`` and ``"clickhousedb"``, so mirror the parent defaults
# onto them. Copied rather than aliased, so mutating one engine's set does not
# change the other's. Deployments that replace these dicts wholesale should set
# those keys explicitly.
DISALLOWED_SQL_FUNCTIONS["mariadb"] = set(DISALLOWED_SQL_FUNCTIONS["mysql"])
DISALLOWED_SQL_TABLES["mariadb"] = set(DISALLOWED_SQL_TABLES["mysql"])
DISALLOWED_SQL_FUNCTIONS["clickhousedb"] = set(DISALLOWED_SQL_FUNCTIONS["clickhouse"])


# A function that intercepts the SQL to be executed and can alter it.
# A common use case for this is around adding some sort of comment header to the SQL
# with information such as the username and worker node information
#
#    def SQL_QUERY_MUTATOR(
#        sql,
#        security_manager=security_manager,
#        database=database,
#    ):
#        dttm = datetime.now().isoformat()
#        return f"-- [SQL LAB] {user_name} {dttm}\n{sql}"
#
# NOTE: For backward compatibility, you can unpack any of the above arguments in your
# function definition, but keep the **kwargs as the last argument to allow new args
# to be added later without any errors.
# NOTE: whatever you in this function DOES NOT affect the cache key, so ideally this function  # noqa: E501
# is "functional", as in deterministic from its input.
def SQL_QUERY_MUTATOR(  # pylint: disable=invalid-name,unused-argument  # noqa: N802
    sql: str, **kwargs: Any
) -> str:
    return sql


# Hook for translating user-authored asset metadata (chart names, dashboard
# titles, labels) into the viewer's locale. Gated by the
# ``ENABLE_I18N_ASSET_TRANSLATIONS`` feature flag and a multi-language
# ``LANGUAGES`` config; see SIP-161 and ``superset.utils.i18n``.
#
# Superset core does not store these translations -- the hook decides where
# they come from (a database table, an external translation service, a static
# map, ...). It receives the default text and the target locale, plus optional
# keyword context (``model_name``, ``field_name``, ...) to disambiguate
# identical strings, and returns the translated text -- or a falsy value to
# fall back to the default.
#
# Example:
#    def TRANSLATION_HOOK(default_text, locale, **kwargs):
#        return my_translation_store.get(locale, {}).get(default_text)
#
# NOTE: keep **kwargs last so new context can be added without breaking
# existing implementations.
TRANSLATION_HOOK: Callable[..., str | None] | None = None

# Optional batch counterpart to ``TRANSLATION_HOOK``, for stores where one
# lookup per string is too expensive (a database table, a remote service).
# Superset calls it once with every string it is about to render for a given
# context -- all of a dashboard's chart names, a page of recent activity --
# instead of calling ``TRANSLATION_HOOK`` per string.
#
# It receives the list of default texts and the target locale, plus the same
# keyword context, and returns a mapping of default text to translation.
# Missing keys and falsy values fall back to the default text, so a partial
# result is fine. When set, this fully replaces ``TRANSLATION_HOOK``: single
# lookups are routed through it as a one-element batch, so configuring both is
# unnecessary.
#
# Example:
#    def TRANSLATION_BATCH_HOOK(default_texts, locale, **kwargs):
#        return my_translation_store.get_many(locale, default_texts)
TRANSLATION_BATCH_HOOK: Callable[..., Mapping[str, str | None] | None] | None = None


# A variable that chooses whether to apply the SQL_QUERY_MUTATOR before or after splitting the input query  # noqa: E501
# It allows for using the SQL_QUERY_MUTATOR function for more than comments
# Usage: If you want to apply a change to every statement to a given query, set MUTATE_AFTER_SPLIT = True  # noqa: E501
# An example use case is if data has role based access controls, and you want to apply
# a SET ROLE statement alongside every user query. Changing this variable maintains
# functionality for both the SQL_Lab and Charts.
# This applies consistently in SQL Lab: with MUTATE_AFTER_SPLIT = True the mutator runs
# on each individual statement, and with MUTATE_AFTER_SPLIT = False it runs once on the
# un-split query block.
MUTATE_AFTER_SPLIT = False


# Boolean config that determines if alert SQL queries should also be mutated or not.
MUTATE_ALERT_QUERY = False


# This allows for a user to add header data to any outgoing emails. For example,
# if you need to include metadata in the header or you want to change the specifications
# of the email title, header, or sender.
def EMAIL_HEADER_MUTATOR(  # pylint: disable=invalid-name,unused-argument  # noqa: N802
    msg: MIMEMultipart, **kwargs: Any
) -> MIMEMultipart:
    return msg


# Define a list of usernames to be excluded from all dropdown lists of users
# Editors, filters for created_by, etc.
# The users can also be excluded by overriding the get_exclude_users_from_lists method
# in security manager
EXCLUDE_USERS_FROM_LISTS: list[str] | None = None

# For database connections, this dictionary will remove engines from the available
# list/dropdown if you do not want these dbs to show as available.
# The available list is generated by driver installed, and some engines have multiple
# drivers.
# e.g., DBS_AVAILABLE_DENYLIST: Dict[str, Set[str]] = {"databricks": {"pyhive", "pyodbc"}}  # noqa: E501
DBS_AVAILABLE_DENYLIST: dict[str, set[str]] = {}

# This auth provider is used by background (offline) tasks that need to access
# protected resources. Can be overridden by end users in order to support
# custom auth mechanisms
MACHINE_AUTH_PROVIDER_CLASS = "superset.utils.machine_auth.MachineAuthProvider"

# ---------------------------------------------------
# Alerts & Reports
# ---------------------------------------------------
# Used for Alerts/Reports (Feature flask ALERT_REPORTS) to set the size for the
# sliding cron window size, should be synced with the celery beat config minus 1 second
ALERT_REPORTS_CRON_WINDOW_SIZE = 59
ALERT_REPORTS_WORKING_TIME_OUT_KILL = True
# Which user to attempt to execute Alerts/Reports as. By default,
# execute as a physical user represented by the alert/report editors (giving
# priority to the last modifier and then the creator if either is an editor,
# otherwise the first direct user editor, then a deterministic user from editor
# role/group subjects). Editor resolution checks both direct user-type subjects
# and indirect membership through role/group subjects.
#
# To first try to execute as the creator if they're an editor (directly or via
# role/group), then fall back to the creator, then the last modifier if they're an
# editor, then the last modifier, then any editor, and finally the "admin" user:
#
# from superset.tasks.types import ExecutorType, FixedExecutor
#
# ALERT_REPORTS_EXECUTORS = [
#     ExecutorType.CREATOR_EDITOR,
#     ExecutorType.CREATOR,
#     ExecutorType.MODIFIER_EDITOR,
#     ExecutorType.MODIFIER,
#     ExecutorType.EDITOR,
#     FixedExecutor("admin"),
# ]
#
# Deprecation notice: ALERT_REPORTS_EXECUTORS is superseded by the per-schedule
# "Run As" fields introduced by SIP-209 (feature flag ALERT_REPORT_DYNAMIC_EXECUTOR).
# When the flag is enabled, an explicit user or executor type takes precedence.
# Schedules with neither configured use this resolution.
ALERT_REPORTS_EXECUTORS: list[ExecutorType] = [ExecutorType.EDITOR]
# Optional override text for the the Run as tooltip
ALERT_REPORTS_RUN_AS_TOOLTIP: str | None = None
# if ALERT_REPORTS_WORKING_TIME_OUT_KILL is True, set a celery hard timeout
# Equal to working timeout + ALERT_REPORTS_WORKING_TIME_OUT_LAG
ALERT_REPORTS_WORKING_TIME_OUT_LAG = int(timedelta(seconds=10).total_seconds())
# if ALERT_REPORTS_WORKING_TIME_OUT_KILL is True, set a celery hard timeout
# Equal to working timeout + ALERT_REPORTS_WORKING_SOFT_TIME_OUT_LAG
ALERT_REPORTS_WORKING_SOFT_TIME_OUT_LAG = int(timedelta(seconds=1).total_seconds())
# Default values that user using when creating alert
ALERT_REPORTS_DEFAULT_WORKING_TIMEOUT = 3600
# End-to-end wall-clock budget for a scheduled report execution. A single
# monotonic deadline derived from this value is shared by browser setup,
# readiness, capture/PDF generation, and notification delivery. The effective
# budget for a given schedule is min(this value, the schedule's
# working_timeout), so the per-schedule field keeps its historical meaning as
# a user-facing cap. The default matches the historical effective ceiling
# (the working_timeout model default of one hour), so upgrading changes no
# default behavior; deployments with tighter SLAs should lower it. Alerts
# retain their per-schedule ``working_timeout`` + lag behavior because query
# evaluation and grace handling have different runtime characteristics.
ALERT_REPORTS_EXECUTION_BUDGET_SECONDS = int(timedelta(hours=1).total_seconds())
# Capacity inside the execution budget reserved from chart-readiness polling
# for image capture/PDF construction, notification delivery, and the terminal
# execution-log transition, respectively. Their sum must be less than the total;
# unused capacity flows to later phases.
ALERT_REPORTS_EXECUTION_CAPTURE_RESERVE_SECONDS = int(
    timedelta(minutes=1).total_seconds()
)
ALERT_REPORTS_EXECUTION_DELIVERY_RESERVE_SECONDS = int(
    timedelta(minutes=2).total_seconds()
)
ALERT_REPORTS_EXECUTION_CLEANUP_RESERVE_SECONDS = int(
    timedelta(seconds=30).total_seconds()
)
# Celery raises the soft timeout at the execution deadline when
# ALERT_REPORTS_WORKING_TIME_OUT_KILL is enabled. The application deadline is
# enforced independently. The hard timeout leaves this additional window for
# the soft-timeout handler to persist ERROR.
ALERT_REPORTS_EXECUTION_HARD_TIMEOUT_GRACE_SECONDS = int(
    timedelta(seconds=30).total_seconds()
)
ALERT_REPORTS_DEFAULT_RETENTION = 90
ALERT_REPORTS_DEFAULT_CRON_VALUE = "0 0 * * *"  # every day
# Retry backoff: first retry waits base seconds, each subsequent retry doubles.
ALERT_REPORTS_RETRY_BASE_DELAY_SECONDS = 60
# Maximum delay between retries (cap for exponential backoff).
ALERT_REPORTS_RETRY_MAX_DELAY_SECONDS = 3600
# If set to true no notification is sent, the worker will just log a message.
# Useful for debugging
ALERT_REPORTS_NOTIFICATION_DRY_RUN = False
# Max tries to run queries to prevent false errors caused by transient errors
# being returned to users. Set to a value >1 to enable retries.
ALERT_REPORTS_QUERY_EXECUTION_MAX_TRIES = 1
# Socket timeout (in seconds) for the HTTP request that fetches chart data when
# generating CSV/dataframe report attachments. Without a timeout the request
# blocks indefinitely if the Superset webserver is unreachable from the worker,
# which leaves the report schedule stuck in the WORKING state. Set to None to
# disable (not recommended).
ALERT_REPORTS_CSV_REQUEST_TIMEOUT = 60
# Opt in to at most one transient CSV/Excel transport retry within the original
# request timeout and report execution budget. Does not retry unbounded requests.
ALERT_REPORTS_CSV_REQUEST_RETRY = False
# Custom width for screenshots
ALERT_REPORTS_MIN_CUSTOM_SCREENSHOT_WIDTH = 600
ALERT_REPORTS_MAX_CUSTOM_SCREENSHOT_WIDTH = 2400
# Rewrite external links in alert/report emails to go through a warning page
ALERT_REPORTS_ENABLE_LINK_REDIRECT = True
# Set a minimum interval threshold between executions (for each Alert/Report)
# Value should be an integer i.e. int(timedelta(minutes=5).total_seconds())
# You can also assign a function to the config that returns the expected integer
#
# Deprecation notice: these values are superseded by the "Alert minimum interval"
# and "Report minimum interval" settings in the Alerts & Reports configuration UI
# (SIP-209). They are only used as a fallback while those settings are not saved.
ALERT_MINIMUM_INTERVAL = int(timedelta(minutes=0).total_seconds())
REPORT_MINIMUM_INTERVAL = int(timedelta(minutes=0).total_seconds())
# Enforce HTTPS for webhook alerts/reports
ALERT_REPORTS_WEBHOOK_HTTPS_ONLY = True

# Socket timeout (in seconds) for the HTTP request that dispatches webhook
# alerts/reports. Without a timeout the request blocks indefinitely if the
# webhook target is unreachable, which leaves the report schedule stuck in
# the WORKING state. Set to None to disable (not recommended).
ALERT_REPORTS_WEBHOOK_TIMEOUT = 60

# When True, webhook alert/report dispatch is permitted to call private/internal
# IP addresses (RFC-1918, loopback, link-local). Intended for deployments where
# the webhook target is on an internal network (a chatops bridge, an internal
# Mattermost/Rocket.Chat, an automation server, etc.). Leave False (the default)
# in any internet-facing deployment.
ALERT_REPORTS_WEBHOOK_ALLOW_INTERNAL_HOSTS: bool = False

# When True, Impala's cancel_query HTTP call is permitted to target hosts in
# private/internal IP ranges (RFC-1918, loopback, link-local). Intended for
# operators whose Impala cluster runs on an internal network. Leave False (the
# default) in any deployment where untrusted users can create Impala database
# connections, so a maliciously-configured impala:// URL cannot be used to
# trigger outbound requests to internal targets via the cancel endpoint.
IMPALA_CANCEL_QUERY_ALLOW_INTERNAL_HOSTS: bool = False

# A custom prefix to use on all Alerts & Reports emails
EMAIL_REPORTS_SUBJECT_PREFIX = "[Report] "

# The text for call-to-action link in Alerts & Reports emails
EMAIL_REPORTS_CTA = "Explore in Superset"

# Server-side configuration for the notification-only Teams bot. One tenant per
# deployment; only operator-approved standard channels are supported. Scheduled
# reports, private/shared channels, DMs, and attachments are excluded.
# See superset.integrations.teams.config.parse_teams_config for validation.
# Never expose this mapping to the browser or store it in recipient JSON.
# Recipients must reference only a destination's stable key.
# ALERT_REPORTS_TEAMS = {
#     "tenant_id": "<tenant UUID>",
#     "application_id": "<bot application UUID>",
#     "credential": os.environ["TEAMS_BOT_CLIENT_SECRET"],
#     "destinations": [
#         {
#             "key": "operations",
#             "label": "Operations alerts",
#             "team_id": "<team ID>",
#             "channel_id": "<standard channel ID>",
#         },
#     ],
# }
ALERT_REPORTS_TEAMS: dict[str, Any] = {}

# Slack API token for the superset reports, either string or callable
SLACK_API_TOKEN: Callable[[], str] | str | None = None
SLACK_PROXY = None
# Slack workspace (team) ID, either a string or a callable. Required when using
# an org-scoped token on an Enterprise Grid org so that workspace-scoped methods
# (e.g. conversations.list) know which workspace to target. It is accepted but
# ignored for workspace-level tokens, so leaving it as None preserves the default
# single-workspace behavior.
SLACK_TEAM_ID: Callable[[], str] | str | None = None
# How long the fetched channel list is cached. The Alerts & Reports recipient
# picker serves channels from this cache, so on very large workspaces (tens of
# thousands of channels) schedule the ``slack.cache_channels`` Celery task to
# warm the cache ahead of the TTL — enumerating that many channels inside a
# single interactive request will otherwise hit Slack rate limits and time out.
SLACK_CACHE_TIMEOUT = int(timedelta(days=1).total_seconds())

# Maximum number of retries when Slack API returns rate limit errors
# Default: 2
# For workspaces with 10k+ channels, consider increasing to 10
SLACK_API_RATE_LIMIT_RETRY_COUNT = 2

# Cooldown (in seconds) after an on-demand Slack channel-cache refresh.
SLACK_CHANNEL_REFRESH_COOLDOWN_SECONDS = 300

# Timeout (in seconds) for outbound Slack API calls. The Slack SDK defaults to 30s;
# exposing it here lets operators grant more time for large file uploads (multi-MB
# CSVs, PDFs, screenshot sets) to congested or rate-limited Slack endpoints without
# patching code, consistent with the SMTP/CSV/screenshot timeouts.
SLACK_API_TIMEOUT = 30

# Application retry budget (in seconds) shared by all Slack channels, files, and
# upload phases in one report execution. Increase this for slow or large-file
# reports. The effective configured value is floored at one second longer than
# SLACK_API_TIMEOUT, then clamped to the report's remaining working timeout.
SLACK_SEND_RETRY_MAX_TIME = 150

# Window size - this will impact the rendering of the data
WEBDRIVER_WINDOW = {
    "dashboard": (1600, 2000),
    "slice": (3000, 1200),
    "pixel_density": 1,
}

# An optional override to the default auth hook used to provide auth to the
# browser context when using Playwright
WEBDRIVER_AUTH_FUNC = None

# Additional args to be passed to the Playwright browser launch.
WEBDRIVER_OPTION_ARGS: list[str] = []

# The base URL to query for accessing the user interface
WEBDRIVER_BASEURL = "http://0.0.0.0:8080/"
# The base URL for the email report hyperlinks.
WEBDRIVER_BASEURL_USER_FRIENDLY = WEBDRIVER_BASEURL

# Send user to a link where they can report bugs
BUG_REPORT_URL = None
BUG_REPORT_TEXT = "Report a bug"
BUG_REPORT_ICON = None  # Recommended size: 16x16

# Send user to a link where they can read more about Superset
DOCUMENTATION_URL = None
DOCUMENTATION_TEXT = "Documentation"
DOCUMENTATION_ICON = None  # Recommended size: 16x16

# Optional setup guide shown in the semantic layer and semantic view dialogs.
# Use an absolute HTTP(S) URL; unset deployments show no setup-guide link.
SEMANTIC_LAYER_DOCUMENTATION_URL: str | None = None

# What is the Last N days relative in the time selector to:
# 'today' means it is midnight (00:00:00) in the local timezone
# 'now' means it is relative to the query issue time
# If both start and end time is set to now, this will make the time
# filter a moving window. By only setting the end time to now,
# start time will be set to midnight, while end will be relative to
# the query issue time.
DEFAULT_RELATIVE_START_TIME = "today"
DEFAULT_RELATIVE_END_TIME = "today"

# Global time range limits, enforced with the TIME_RANGE_LIMITS feature flag.
# Dataset extra and dashboard json_metadata can tighten them via time_range_limits.
# Use schema_version=1 and max_span, max_look_back, max_look_forward rules; each is
# None or {"quantity": int, "time_grain": str}. Invalid policies fail queries closed.
# Configuration and rule formulas: docs/admin_docs/configuration/time-range-limits.mdx
TIME_RANGE_LIMITS_GLOBAL: dict[str, Any] | None = None

# Configure which SQL validator to use for each engine
SQL_VALIDATORS_BY_ENGINE = {
    "presto": "PrestoDBSQLValidator",
    # SQLite-based engines (SQLite, GSheets, Shillelagh) can use the
    # SQLiteSQLValidator, but it requires the optional syntaqlite package:
    #
    #   pip install "apache-superset[sqlite]"
    #
    # Once installed, enable validation by uncommenting the lines below:
    # "sqlite": "SQLiteSQLValidator",
    # "gsheets": "SQLiteSQLValidator",
    # "shillelagh": "SQLiteSQLValidator",
}

# A list of preferred databases, in order. These databases will be
# displayed prominently in the "Add Database" dialog. You should
# use the "engine_name" attribute of the corresponding DB engine spec
# in `superset/db_engine_specs/`.
PREFERRED_DATABASES: list[str] = [
    "PostgreSQL",
    "Presto",
    "MySQL",
    "SQLite",
    # etc.
]
# When adding a new database we try to connect to it. Depending on which parameters are
# incorrect this could take a couple minutes, until the SQLAlchemy driver pinging the
# database times out. Instead of relying on the driver timeout we can specify a shorter
# one here.
TEST_DATABASE_CONNECTION_TIMEOUT = timedelta(seconds=30)

# Details needed for databases that allows user to authenticate using personal OAuth2
# tokens. See https://github.com/apache/superset/issues/20300 for more information. The
# scope and URIs are usually optional.
# NOTE that if you change the id, scope, or URIs in this file, you probably need to purge  # noqa: E501
# the existing tokens from the database. This needs to be done by running a query to
# delete the existing tokens.
DATABASE_OAUTH2_CLIENTS: dict[str, dict[str, Any]] = {
    # "Google Sheets": {
    #     "id": "XXX.apps.googleusercontent.com",
    #     "secret": "GOCSPX-YYY",
    #     "scope": " ".join(
    #         [
    #             "https://www.googleapis.com/auth/drive.readonly",
    #             "https://www.googleapis.com/auth/spreadsheets",
    #             "https://spreadsheets.google.com/feeds",
    #         ]
    #     ),
    #     "authorization_request_uri": "https://accounts.google.com/o/oauth2/v2/auth",
    #     "token_request_uri": "https://oauth2.googleapis.com/token",
    # },
}

# OAuth2 state is encoded in a JWT using the algorithm below.
DATABASE_OAUTH2_JWT_ALGORITHM = "HS256"

# By default the redirect URI points to /api/v1/database/oauth2/ and doesn't have to be
# specified. If you're running multiple Superset instances you might want to have a
# proxy handling the redirects, since redirect URIs need to be registered in the OAuth2
# applications. In that case, the proxy can forward the request to the correct instance
# by looking at the `default_redirect_uri` attribute in the OAuth2 state object.
# DATABASE_OAUTH2_REDIRECT_URI = "http://localhost:8088/api/v1/database/oauth2/"

# Timeout when fetching access and refresh tokens.
DATABASE_OAUTH2_TIMEOUT = timedelta(seconds=30)

# When True, the OAuth2 authorization/token endpoint URIs configured for a
# database (either via DATABASE_OAUTH2_CLIENTS or, per-connection, via a
# database's own encrypted_extra.oauth2_client_info) are permitted to target
# hosts in private/internal IP ranges (RFC-1918, loopback, link-local).
# Intended for deployments with a legitimately internal identity provider.
# Leave False (the default) in any deployment where untrusted users can
# create or edit database connections.
DATABASE_OAUTH2_ALLOW_INTERNAL_HOSTS: bool = False

# Provider-only opt-out: budgets, direct connections and redirect checks still apply.
SEMANTIC_LAYER_ALLOW_INTERNAL_HOSTS: bool = False

# Enable/disable CSP warning
CONTENT_SECURITY_POLICY_WARNING = True

# Superset uses Scarf (https://about.scarf.sh/) to collect anonymous, aggregated
# telemetry via a pixel rendered in the UI. Set the SCARF_ANALYTICS environment
# variable to "false" to opt out. This value is exposed to the frontend through
# the bootstrap payload so it takes effect at runtime, including in pre-built
# images where the webpack build-time flag of the same name cannot be changed.
SCARF_ANALYTICS = utils.cast_to_boolean(os.environ.get("SCARF_ANALYTICS", True))

# Do you want Talisman enabled?
TALISMAN_ENABLED = utils.cast_to_boolean(os.environ.get("TALISMAN_ENABLED", True))

# If you want Talisman, how do you want it configured??
# For more information on setting up Talisman, please refer to
# https://superset.apache.org/docs/configuration/networking-settings/#changing-flask-talisman-csp

TALISMAN_CONFIG = {
    "content_security_policy": {
        "base-uri": ["'self'"],
        "default-src": ["'self'"],
        "img-src": [
            "'self'",
            "blob:",
            "data:",
            "https://apachesuperset.gateway.scarf.sh",
            "https://static.scarf.sh/",
            # "https://cdn.brandfolder.io", # Uncomment when SLACK_ENABLE_AVATARS is True  # noqa: E501
            "ows.terrestris.de",
            "https://cdn.document360.io",
        ],
        "worker-src": ["'self'", "blob:"],
        "connect-src": [
            "'self'",
            "https://api.mapbox.com",
            "https://events.mapbox.com",
            "https://tile.openstreetmap.org",
            "https://tile.osm.ch",
            "https://basemaps.cartocdn.com",
            "https://*.basemaps.cartocdn.com",
            "https://tiles.openfreemap.org",
            "https://*.maptiler.com",
            "https://tiles.stadiamaps.com",
            "https://tiles.versatiles.org",
            "https://*.protomaps.com",
            "https://*.maplibre.org",
        ],
        "object-src": "'none'",
        "style-src": [
            "'self'",
            "'unsafe-inline'",
            *[f"https://{d}" for d in THEME_FONT_URL_ALLOWED_DOMAINS],
        ],
        "font-src": [
            "'self'",
            *[f"https://{d}" for d in THEME_FONT_URL_ALLOWED_DOMAINS],
        ],
        "script-src": ["'self'", "'strict-dynamic'"],
    },
    "content_security_policy_nonce_in": ["script-src"],
    "force_https": False,
    "session_cookie_secure": False,
}
# React requires `eval` to work correctly in dev mode
TALISMAN_DEV_CONFIG = {
    "content_security_policy": {
        "base-uri": ["'self'"],
        "default-src": ["'self'"],
        "img-src": [
            "'self'",
            "blob:",
            "data:",
            "https://apachesuperset.gateway.scarf.sh",
            "https://static.scarf.sh/",
            "https://cdn.brandfolder.io",
            "ows.terrestris.de",
            "https://cdn.document360.io",
        ],
        "worker-src": ["'self'", "blob:"],
        "connect-src": [
            "'self'",
            "https://api.mapbox.com",
            "https://events.mapbox.com",
            "https://tile.openstreetmap.org",
            "https://tile.osm.ch",
            "https://basemaps.cartocdn.com",
            "https://*.basemaps.cartocdn.com",
            "https://tiles.openfreemap.org",
            "https://*.maptiler.com",
            "https://tiles.stadiamaps.com",
            "https://tiles.versatiles.org",
            "https://*.protomaps.com",
            "https://*.maplibre.org",
        ],
        "object-src": "'none'",
        "style-src": [
            "'self'",
            "'unsafe-inline'",
            *[f"https://{d}" for d in THEME_FONT_URL_ALLOWED_DOMAINS],
        ],
        "font-src": [
            "'self'",
            *[f"https://{d}" for d in THEME_FONT_URL_ALLOWED_DOMAINS],
        ],
        "script-src": ["'self'", "'unsafe-inline'", "'unsafe-eval'"],
    },
    "content_security_policy_nonce_in": ["script-src"],
    "force_https": False,
    "session_cookie_secure": False,
}

# ---------------------------------------------------
# Built-in chat assistant (experimental)
# ---------------------------------------------------
# A minimal chat panel that uses Superset through its MCP service, as the
# logged-in user. By default the model runs in the user's browser (WebLLM on
# WebGPU): no API keys, and prompts and data never leave the browser. It can
# also use an OpenAI-compatible chat-completions endpoint that you run.
# Needs the MCP service routed to the same origin (``mcp_url``) and MCP JWT
# auth (``MCP_AUTH_ENABLED`` with ``MCP_JWT_AUDIENCE`` and a signing key).
# See "Chat assistant" in the docs. These settings would move to per-extension
# settings once Superset has them.
BUILTIN_CHAT_ASSISTANT: dict[str, Any] = {
    "enabled": False,
    # "webllm": a model in the user's browser (WebGPU).
    # "endpoint": an OpenAI-compatible endpoint (``endpoint_url``).
    "provider": "webllm",
    # WebLLM model id. Any id from WebLLM's prebuilt list, or your own with
    # ``webllm_model_url`` and ``webllm_model_lib_url``.
    "webllm_model": "Qwen3-4B-q4f16_1-MLC",
    # Self-hosted weights (a folder laid out like the model's repository; files
    # are fetched from ``<url>/resolve/main/``) and model library (.wasm).
    # None uses WebLLM's default hosts.
    "webllm_model_url": None,
    "webllm_model_lib_url": None,
    # OpenAI-compatible base URL, e.g. "http://localhost:11434/v1", and the
    # model name it expects. Also used when the browser has no WebGPU.
    "endpoint_url": None,
    "endpoint_model": None,
    # Same-origin route that the deployment forwards to the MCP service.
    "mcp_url": "/mcp",
    # Ask the user before each write tool runs. Off by default: writes run
    # as the user and land in an unsaved canvas draft. Publishing a draft
    # asks first regardless, unless the user plainly asked to publish.
    "confirm_writes": False,
    # Lifetime of the MCP tokens minted for the chat, in seconds (60-900).
    "mcp_token_ttl": 600,
    # Add the Content-Security-Policy sources the chat needs (model and
    # endpoint hosts in connect-src, 'wasm-unsafe-eval' in script-src) to the
    # Talisman policy when the assistant is enabled.
    "extend_csp": True,
}
# Optional RS256 private key (PEM) for minting the chat's MCP tokens, so the
# MCP service only needs the public key (``MCP_JWT_PUBLIC_KEY``). When unset,
# tokens are signed HS256 with ``MCP_JWT_SECRET``.
BUILTIN_CHAT_ASSISTANT_MCP_JWT_PRIVATE_KEY: str | None = None

#
# Flask session cookie options
#
# See https://flask.palletsprojects.com/en/1.1.x/security/#set-cookie-options
# for details
#
SESSION_COOKIE_HTTPONLY = True  # Prevent cookie from being read by frontend JS?
SESSION_COOKIE_SECURE = False  # Prevent cookie from being transmitted over non-tls?
SESSION_COOKIE_SAMESITE: Literal["None", "Lax", "Strict"] | None = "Lax"
# Whether to use server side sessions from flask-session or Flask secure cookies
SESSION_SERVER_SIDE = False
# Example config using Redis as the backend for server side sessions
# from flask_session import RedisSessionInterface
#
# SESSION_SERVER_SIDE = True
# SESSION_TYPE = "redis"
# SESSION_REDIS = Redis(host="localhost", port=6379, db=0)
#
# With SESSION_TYPE = "sqlalchemy" the sessions are stored in the metadata database.
#
# Other possible config options and backends:
# # https://flask-session.readthedocs.io/en/latest/config.html

# Cache static resources.
SEND_FILE_MAX_AGE_DEFAULT = int(timedelta(days=365).total_seconds())

# URI to database storing the example data, points to
# SQLALCHEMY_DATABASE_URI by default if set to `None`
SQLALCHEMY_EXAMPLES_URI = (
    "sqlite:///" + os.path.join(DATA_DIR, "examples.db") + "?check_same_thread=false"
)

# Optional prefix to be added to all static asset paths when rendering the UI.
# This is useful for hosting assets in an external CDN, for example
STATIC_ASSETS_PREFIX = ""

# Some sqlalchemy connection strings can open Superset to security risks.
# Typically these should not be allowed.
PREVENT_UNSAFE_DB_CONNECTIONS = True

# Number of trailing characters of each masked `encrypted_extra` field that users
# who can edit a database may reveal as a hint. Never more than 25% of a value is
# revealed: a value shorter than four times this number reveals nothing. 0 disables
# the hints.
ENCRYPTED_EXTRA_HINT_CHARS = 0

# Dialects blocked by default (sqlite, shillelagh, duckdb) that this deployment
# chooses to permit, eg {"duckdb"} for duckdb/MotherDuck. These dialects can
# resolve local filesystem paths at query time, so only allow one where the
# users who can create or edit database connections are trusted with that
# access. Matching is on the base dialect, case-insensitive, ignoring any
# "+driver" suffix; any other name is ignored. No effect when
# PREVENT_UNSAFE_DB_CONNECTIONS is False.
ALLOWED_UNSAFE_DB_DIALECTS: set[str] = set()

# If true all default urls on datasets will be handled as relative URLs by the frontend
PREVENT_UNSAFE_DEFAULT_URLS_ON_DATASET = True

# Opt-OUT for the frontend permalink-origin rewrite. By default the frontend
# substitutes `window.location.origin` for the backend-supplied origin on
# share/permalink URLs so a proxied or subdirectory-deployed Superset does not
# hand the user an unreachable internal hostname. Operators whose reverse proxy
# correctly forwards `X-Forwarded-Host` AND who *want* permalinks to carry the
# backend's literal origin can set this flag to True to disable the rewrite.
# Default False (rewrite is on) — flipping the default to True would regress
# the dominant proxied/subdir deployment to an unreachable internal host.
EMBEDDED_DISABLE_PERMALINK_ORIGIN_REWRITE = False

# Define a list of allowed URL patterns (regex) for dataset data imports (v1).
# Simple example to only allow URLs that belong to certain domains:
# DATASET_IMPORT_ALLOWED_DATA_URLS = [
#     r"^https://.+\.domain1\.com\/?.*", r"^https://.+\.domain2\.com\/?.*"
# ]
# Local file:// URIs used for bundled example data are always permitted
# regardless of this setting.
DATASET_IMPORT_ALLOWED_DATA_URLS = [r".*"]

# When True, dataset import is permitted to fetch data from private/internal
# IP addresses (RFC-1918, loopback, link-local). Intended for air-gapped or
# on-premises deployments where the data source is on an internal network.
# Leave False (the default) in any internet-facing deployment.
DATASET_IMPORT_ALLOW_INTERNAL_DATA_URLS: bool = False

# Path used to store SSL certificates that are generated when using custom certs.
# Defaults to temporary directory.
# Example: SSL_CERT_PATH = "/certs"
SSL_CERT_PATH: str | None = None

# SQLA table mutator, every time we fetch the metadata for a certain table
# (superset.connectors.sqla.models.SqlaTable), we call this hook
# to allow mutating the object with this callback.
# This can be used to set any properties of the object based on naming
# conventions and such. You can find examples in the tests.

# pylint: disable-next=unnecessary-lambda-assignment
SQLA_TABLE_MUTATOR = lambda table: table  # noqa: E731


# Global async query config options.
# Requires the GLOBAL_ASYNC_QUERIES feature flag to be enabled. Async chart-data
# queries run on the Global Task Framework (one task per QueryObject) over
# DISTRIBUTED_COORDINATION_CONFIG; the client polls /api/v1/task/status_changes at
# this interval (milliseconds) and re-issues its request once the tasks succeed.
GLOBAL_ASYNC_QUERIES_POLLING_DELAY = int(
    timedelta(milliseconds=500).total_seconds() * 1000
)

# Ceiling (milliseconds) for the status-poll interval. The client polls eagerly at
# GLOBAL_ASYNC_QUERIES_POLLING_DELAY, then backs off exponentially while the tasks
# it is awaiting stay quiet — up to this maximum — snapping back to eager the moment
# an awaited task changes.
GLOBAL_ASYNC_QUERIES_POLLING_MAX_DELAY = int(
    timedelta(seconds=30).total_seconds() * 1000
)

# How long (milliseconds) the client keeps polling with no progress on the tasks it
# is awaiting before it gives up and surfaces an error. Guards against a stuck or
# orphaned task (e.g. a worker killed mid-execution) keeping a chart spinning — and
# the poll running — forever. The clock resets whenever an awaited task changes, so
# steady progress is never interrupted.
GLOBAL_ASYNC_QUERIES_POLLING_STALE_TIMEOUT = int(
    timedelta(minutes=10).total_seconds() * 1000
)

# Minimum cache TTL (seconds) for chart-data results produced by an *async*
# request. The async flow caches each query's result and the client then
# re-issues the request to read it back, so a cache TTL shorter than the round
# trip could evict the result before it is fetched, hanging the chart. When a
# query runs async, its result-cache TTL is floored to this value (a longer
# slice/dataset/deployment TTL is kept as-is, and 0 — "cache forever" — is left
# untouched). This floor applies ONLY to async execution; synchronous
# ``/chart/data`` requests are unaffected even when GLOBAL_ASYNC_QUERIES is on.
GLOBAL_ASYNC_QUERIES_MIN_CACHE_TTL = int(timedelta(minutes=5).total_seconds())

# Timeout (seconds) for an async chart-data query task. When reached, the task is
# aborted; on engines that support query cancellation the abort handler also
# cancels the underlying warehouse query (over a fresh connection), so the task
# ends promptly as TIMED_OUT. On engines without cancel support the query is not
# interrupted (the task is freed once the query returns on its own). Default None
# leaves async chart-data queries unbounded (matching prior behavior); set an int
# to enforce a ceiling.
GLOBAL_ASYNC_QUERIES_QUERY_TIMEOUT: int | None = None

# Deployment default for whether the UI runs chart-data queries asynchronously when
# GLOBAL_ASYNC_QUERIES is enabled. This is a FRONTEND-ONLY policy input: async is
# opt-in per request via an ``async_mode`` flag on ``/chart/data`` (an absent flag is
# treated as synchronous, so programmatic API clients keep the synchronous 200 flow),
# and the frontend resolves the flag it sends via a policy chain — per-dashboard
# override → this default → the feature-flag gate. Default ``True`` preserves the UI's
# existing async behavior; set ``False`` to make the UI synchronous by default and roll
# async out per dashboard.
GLOBAL_ASYNC_QUERIES_DEFAULT = True

# Realtime websocket transport (the `superset-websocket` server) config.
# When enabled, GTF task changes are pushed to the browser so charts and list
# views update without polling: with the websocket on, the recurring
# `/task/status_changes` poll is not run at all — the socket is the mechanism, and
# a single catch-up fetch on waiter registration and on socket reconnect
# reconciles anything missed (the interval poll is used only when the websocket is
# disabled). Requires the superset-websocket server, a Redis coordination
# backend (DISTRIBUTED_COORDINATION_CONFIG), and `can_read` on `Realtime`.
# Two delivery scopes, carried on one best-effort `realtime` pub/sub channel as a
# self-describing `{topic, scope, routes, payload}` envelope:
#   - `authenticated_global` — a broadcast nudge (e.g. topic `entity.changed`,
#     opaque entity ids only) delivered to every authenticated socket for
#     list-view activity, and
#   - `principal`/`tab` — targeted messages (e.g. topic `task.status` for the
#     dashboard chart-data path), fanned out by the websocket server to the
#     routing keys the producer names. Keys are principal-grain by default (all of
#     a principal's tabs); a task type may narrow them to a per-tab channel so only
#     the tab watching a task is notified. The route never reaches the browser,
#     which dispatches on `topic`.
# A JWT ticket, fetched from GET /api/v1/realtime/token/, authenticates the socket
# and binds it to its principal channel. The browser sends it as the first frame
# after connecting, together with an optional tab id that binds a per-tab channel
# (derived from the authorized principal channel), and sends a fresh one on the
# open socket before the current one expires. No credential rides the handshake
# or the URL. Set a strong
# random WEBSOCKET_JWT_SECRET (>= 32 characters) in production.
# The websocket server can be configured with a previous validation secret
# during rotations; the Flask app always mints new tickets with the current key.
# The websocket server validates the signed ticket in-band and closes sockets
# (code 4401) when their ticket expires; the browser re-authenticates on the open
# socket at 75% of the ticket lifetime, so an active realtime surface stays
# connected without reconnecting. Post-mint permission revocation is bounded by
# this lifetime plus the ping interval.
WEBSOCKET_ENABLE = False
WEBSOCKET_URL = "ws://127.0.0.1:8080/"
WEBSOCKET_JWT_SECRET = CHANGE_ME_WEBSOCKET_JWT_SECRET
WEBSOCKET_JWT_EXPIRATION_SECONDS = int(timedelta(minutes=15).total_seconds())

# Prefix for the realtime pub/sub channel (default ""). Redis pub/sub is not
# scoped by DB number, so deployments sharing one Redis/Valkey would cross-deliver
# realtime envelopes (opaque entity-change + task-status nudges) — cross-tenant id
# leakage and spurious refetches. Set a per-deployment value (e.g. "<keyPrefix>:")
# here AND on the websocket server (REALTIME_CHANNEL_PREFIX env) to isolate them.
# May be a string or a zero-argument callable, resolved once at startup, mirroring
# Superset's other cache-key helpers. Empty is a no-op for single-instance setups.
REALTIME_CHANNEL_PREFIX: Callable[[], str] | str = ""

# Embedded config options
GUEST_ROLE_NAME = "Public"
GUEST_TOKEN_JWT_SECRET = CHANGE_ME_GUEST_TOKEN_JWT_SECRET
GUEST_TOKEN_JWT_ALGO = "HS256"  # noqa: S105
GUEST_TOKEN_HEADER_NAME = "X-GuestToken"  # noqa: S105
# Diagnostic budget for UTF-8 bytes of "header-name: encoded-token\r\n".
# None disables size warnings, not issuance or authentication. Deployment-specific.
GUEST_TOKEN_HEADER_MAX_BYTES: int | None = None
GUEST_TOKEN_JWT_EXP_SECONDS = 300  # 5 minutes
# Audience for the Superset guest token used in embedded mode.
# Can be a string or a callable. Defaults to WEBDRIVER_BASEURL.
# When generating the guest token, ensure the
# payload's `aud` matches GUEST_TOKEN_JWT_AUDIENCE.
GUEST_TOKEN_JWT_AUDIENCE: Callable[[], str] | str | None = None

# A callable that can be supplied to do extra validation of guest token configuration
# for example certain RLS parameters:
# lambda x: len(x['rls']) == 1 and "tenant_id=" in x['rls'][0]['clause']
#
# Takes the GuestTokenUser dict as an argument
# Return False from the callable to return a HTTP 400 to the user.

GUEST_TOKEN_VALIDATOR_HOOK = None

# Enables coarse-grained, runtime revocation of outstanding guest tokens.
#
# When True, every minted guest token carries a revocation version, and tokens
# whose version is below the current expected version (stored in the metadata
# database) are rejected at validation time. Bump the expected version with the
# `superset revoke-guest-tokens` CLI command to invalidate all outstanding guest
# tokens (e.g. after a token leak, or when a user's access or RLS rules change).
#
# This is opt-in and backward compatible: the default expected version is 0 and
# tokens minted before this feature (which carry no version claim) are treated as
# version 0, so nothing is revoked until an admin explicitly bumps the version.
GUEST_TOKEN_REVOCATION_ENABLED = False

# Enforces validation of the identity strings (username, first_name, last_name)
# carried in a guest token's user claim: at most 255 characters, no control
# characters or Unicode line/paragraph separators.
#
# While False (warn-first), an invalid identity is logged and counted under the
# `security.GuestTokenIdentityViolation` metric but still accepted. When True,
# minting such a token returns HTTP 400 and an already-issued token carrying one
# is treated as unauthenticated.
GUEST_TOKEN_IDENTITY_ENFORCE = False

# A SQL dataset health check. Note if enabled it is strongly advised that the callable
# be memoized to aid with performance, i.e.,
#
#    @cache_manager.cache.memoize(timeout=0)
#    def DATASET_HEALTH_CHECK(datasource: SqlaTable) -> Optional[str]:
#        if (
#            datasource.sql and
#            len(SQLScript(datasource.sql).tables) == 1
#        ):
#            return (
#                "This virtual dataset queries only one table and therefore could be "
#                "replaced by querying the table directly."
#            )
#
#        return None
#
# Within the FLASK_APP_MUTATOR callable, i.e., once the application and thus cache have
# been initialized it is also necessary to add the following logic to blow the cache for
# all datasources if the callback function changed.
#
#    def FLASK_APP_MUTATOR(app: Flask) -> None:
#        name = "DATASET_HEALTH_CHECK"
#        func = app.config[name]
#        code = func.uncached.__code__.co_code
#
#        if cache_manager.cache.get(name) != code:
#            cache_manager.cache.delete_memoized(func)
#            cache_manager.cache.set(name, code, timeout=0)
#
DATASET_HEALTH_CHECK: Callable[[SqlaTable], str] | None = None

# the advanced data type key should correspond to that set in the column metadata
ADVANCED_DATA_TYPES: dict[str, AdvancedDataType] = {
    "internet_address": internet_address,
    "port": internet_port,
}

# By default, the Welcome page features all charts and dashboards the user has access
# to. This can be changed to show only examples, or a custom view
# by providing the title and a FAB filter:
# WELCOME_PAGE_LAST_TAB = (
#     "Xyz",
#     [{"col": 'created_by', "opr": 'rel_o_m', "value": 10}],
# )
WELCOME_PAGE_LAST_TAB: Literal["examples", "all"] | tuple[str, list[dict[str, Any]]] = (
    "all"
)

# Max allowed size for a zipped file
ZIPPED_FILE_MAX_SIZE = 100 * 1024 * 1024  # 100MB
# Max allowed compression ratio for a zipped file
ZIP_FILE_MAX_COMPRESS_RATIO = 200.0
# Max allowed total decompressed size across all entries in a zipped file
ZIP_FILE_MAX_TOTAL_SIZE = 1024 * 1024 * 1024  # 1GB

# Configuration for environment tag shown on the navbar. Setting 'text' to '' will hide the tag.  # noqa: E501
# 'color' support only Ant Design semantic colors (e.g., 'error', 'warning', 'success', 'processing', 'default)  # noqa: E501


ENVIRONMENT_TAG_CONFIG = {
    "variable": "SUPERSET_ENV",
    "values": {
        "debug": {
            "color": "error",
            "text": "flask-debug",
        },
        "development": {
            "color": "processing",
            "text": get_dev_env_label(),
        },
        "production": {
            "color": "",
            "text": "",
        },
    },
}


# Extra related query filters make it possible to limit which objects are shown
# in the UI. For example, to only show "admin" or users starting with the letter "b"
# in subject dropdowns, you could add the following in your config:
# def user_filter(query: Query, *args, *kwargs):
#     from superset import security_manager
#
#     user_model = security_manager.user_model
#     filters = [
#         user_model.username == "admin",
#         user_model.username.ilike("b%"),
#     ]
#     return query.filter(or_(*filters))
#
#  EXTRA_RELATED_QUERY_FILTERS = {"user": user_filter}
#
# Similarly, to restrict the roles or groups in their respective dropdowns you can
# provide custom filter callbacks for the "role" and "group" keys.
class ExtraRelatedQueryFilters(TypedDict, total=False):
    role: Callable[[Query], Query]
    user: Callable[[Query], Query]
    group: Callable[[Query], Query]


EXTRA_RELATED_QUERY_FILTERS: ExtraRelatedQueryFilters = {}

# When True, the listed viewers of a published dashboard may read its member
# charts and their datasets on requests bound to that dashboard, and the listed
# viewers of a chart may read that chart's data, without dataset-level RBAC (the
# legacy DASHBOARD_RBAC model). Editors keep their regular access only, but
# control the viewer list. Only effective when
# ENABLE_VIEWERS is on. This deliberately relaxes the security model; see
# SECURITY.md.
VIEWER_PROMISCUOUS_MODE = False

# Default Subject types shown in editor/viewer/subject pickers.
# Entity-specific SUBJECTS_RELATED_TYPES_* settings can replace this default.
# None = show all types (USER, ROLE, GROUP).
SUBJECTS_RELATED_TYPES: list[SubjectType] | None = [
    SubjectType.USER,
    SubjectType.GROUP,
]

# Per-entity overrides for the default SUBJECTS_RELATED_TYPES picker behavior.
# When set, the entity-specific list completely replaces the global default.
# None = inherit global behavior.
SUBJECTS_RELATED_TYPES_DASHBOARDS: list[SubjectType] | None = None
SUBJECTS_RELATED_TYPES_CHARTS: list[SubjectType] | None = None
# Row level security rules are commonly scoped to a role, so the RLS rule
# editor's Subjects picker exposes roles in addition to the global default.
SUBJECTS_RELATED_TYPES_RLS: list[SubjectType] | None = [
    SubjectType.USER,
    SubjectType.ROLE,
    SubjectType.GROUP,
]
SUBJECTS_RELATED_TYPES_ALERT_REPORTS: list[SubjectType] | None = None
SUBJECTS_RELATED_TYPES_THEMES: list[SubjectType] | None = None
SUBJECTS_RELATED_TYPES_CANVASES: list[SubjectType] | None = None
SUBJECTS_RELATED_TYPES_WIDGETS: list[SubjectType] | None = None


# Extra dynamic query filters make it possible to limit which objects are shown
# in the UI before any other filtering is applied. Useful for example when
# considering to filter using Feature Flags along with regular role filters
# that get applied by default in our base_filters.
# For example, to only show a database starting with the letter "b"
# in the "Database Connections" list, you could add the following in your config:
# def initial_database_filter(query: Query, *args, *kwargs):
#     from superset.models.core import Database
#
#     filter = Database.database_name.startswith('b')
#     return query.filter(filter)
#
#  EXTRA_DYNAMIC_QUERY_FILTERS = {"database": initial_database_filter}
class ExtraDynamicQueryFilters(TypedDict, total=False):
    databases: Callable[[Query], Query]


EXTRA_DYNAMIC_QUERY_FILTERS: ExtraDynamicQueryFilters = {}


# Extra access query filters inject additional OR conditions into
# ChartFilter, DashboardAccessFilter and CanvasAccessFilter, enabling external
# systems (e.g. folder permissions) to grant asset visibility.
# The callable receives the current user ID and returns a subquery of asset IDs.
# Canvas applies this to single fetches as well as lists, since its DAO runs
# CanvasAccessFilter as a base filter.
class ExtraAccessQueryFilters(TypedDict, total=False):
    charts: Callable[[int], Query]
    dashboards: Callable[[int], Query]
    canvases: Callable[[int], Query]


# Extra access query exclusions inject an AND NOT condition into ChartFilter,
# DashboardAccessFilter and CanvasAccessFilter, letting a deployment *withhold*
# asset visibility.
# ``EXTRA_ACCESS_QUERY_FILTERS`` can only widen a result set, because its
# conditions are OR'd with the role paths -- so a deployment that needs to keep
# an asset out of the list, an export or a related-field lookup has no way to
# express that through it.
#
# Exclusions are applied before the ``is_admin`` / ``can_access_all_datasources``
# short-circuits, so they hold for every principal except embedded guests,
# whose scope is set by their token alone.
#
# The callable receives the current user ID and returns a subquery of the asset
# IDs to withhold.
# Receives the current user id, or ``None`` for an anonymous request -- a
# withholding rule is consulted even then, since skipping it would reveal
# rather than hide. May return an ORM ``Query``, a Core ``select()`` or an
# explicit ``.subquery()``; all three are accepted and normalised, matching
# what the sibling ``EXTRA_ACCESS_QUERY_FILTERS`` hooks may hand to ``.in_()``.
ExclusionEntry = Callable[[int | None], Query | Select | Subquery]


class ExtraAccessQueryExclusions(TypedDict, total=False):
    charts: ExclusionEntry
    dashboards: ExclusionEntry
    canvases: ExclusionEntry
    # Narrower than the two above: assets selectable as the target of a
    # scheduled report, which renders as the configured executor rather than
    # as the user who created it. A deployment may hold assets a user can read
    # but cannot schedule a report on.
    report_target_charts: ExclusionEntry
    report_target_dashboards: ExclusionEntry


# Extension hooks for deployments to plug in custom access logic.
# Additional query filters for chart/dashboard/canvas access.
EXTRA_ACCESS_QUERY_FILTERS: ExtraAccessQueryFilters = {}
# Asset IDs to withhold from chart/dashboard list views, exports and
# related-field lookups. See ``ExtraAccessQueryExclusions`` above.
EXTRA_ACCESS_QUERY_EXCLUSIONS: ExtraAccessQueryExclusions = {}
# Bypass raise_for_access for specific assets. Return True to skip checks.
# The hook receives the complete query context, so setting it turns off the
# semantic-view chart-data check that otherwise denies before provider metadata
# is loaded.
EXTRA_RAISE_FOR_ACCESS_BYPASS: Callable[..., bool] | None = None
# Resolve additional editor subjects for a resource. Also used for editorship
# checks and lockout-prevention logic.
EXTRA_EDITORS_RESOLVER: Callable[..., list[Any]] | None = None
# Post-create hook for charts/dashboards/canvases. Receives
# (model, asset_type), where asset_type is "chart", "dashboard" or "canvas".
AFTER_ASSET_CREATE: Callable[[Any, str], None] | None = None
# Contribute extra fields to a chart or dashboard export. Receives
# (model, asset_type) and returns a mapping serialised under the "extra" key of
# the exported YAML. Lets deployments carry their own metadata through
# export/import without forking the export commands.
EXTRA_ASSET_EXPORT_FIELDS: Callable[[Any, str], dict[str, Any]] | None = None
# Consume the "extra" mapping when importing a chart or dashboard. Receives
# (model, asset_type, extra) once the asset exists.
EXTRA_ASSET_IMPORT_HANDLER: Callable[[Any, str, dict[str, Any]], None] | None = None


# The migrations that add catalog permissions might take a considerably long time
# to execute as it has to create permissions to all schemas and catalogs from all
# other catalogs accessible by the credentials. This flag allows to skip the
# creation of these secondary perms, and focus only on permissions for the default
# catalog. These secondary permissions can be created later by editing the DB
# connection via the UI (without downtime).
CATALOGS_SIMPLIFIED_MIGRATION: bool = False

# Configure JWT subsystem to not enforce that the sub claim is a string
# Set this variable to avoid breaking `/api/security` endpoints
# TODO: remove this variable once pyjwt resolved the issue.
# https://github.com/jpadilla/pyjwt/issues/1017
# https://github.com/dpgaspar/Flask-AppBuilder/issues/2287
JWT_VERIFY_SUB: bool = False

# When updating a DB connection or manually triggering a perm sync, the command
# happens in sync mode. If you have a celery worker configured, it's recommended
# to change below config to ``True`` to run this process in async mode. A DB
# connection might have hundreds of catalogs with thousands of schemas each, which
# considerably increases the time to process it. Running it in async mode prevents
# keeping a web API call open for this long.
SYNC_DB_PERMISSIONS_IN_ASYNC_MODE: bool = False

# CUSTOM_DATABASE_ERRORS: Configure custom error messages for database exceptions
# in superset/custom_database_errors.py.
# Transform raw database errors into user-friendly messages with optional documentation
try:
    from superset.custom_database_errors import CUSTOM_DATABASE_ERRORS
except ImportError:
    CUSTOM_DATABASE_ERRORS = {}


LOCAL_EXTENSIONS: list[str] = []
EXTENSIONS_PATH: str | None = None
# Extensions that must not be loaded, even if present in LOCAL_EXTENSIONS or
# EXTENSIONS_PATH. Each entry is an extension id (denies every version) or
# "<id>@<version>" (denies a specific version). Use this to disable an
# extension found to be vulnerable or otherwise undesirable.
EXTENSION_DENYLIST: list[str] = []

# Minimum allowed version per extension id. An extension whose version is below
# the configured minimum is refused, so a vulnerable release can be required to
# be patched before it loads. Versions are compared with PEP 440 semantics, e.g.
#   EXTENSION_VERSION_POLICY = {"acme.widget": "1.2.0"}
EXTENSION_VERSION_POLICY: dict[str, str] = {}

# Default polling interval for tasks (seconds)
TASK_ABORT_POLLING_DEFAULT_INTERVAL = 10

# Minimum interval in seconds between database writes for task progress updates.
# Set to 0 to disable throttling (write every update to DB).
TASK_PROGRESS_UPDATE_THROTTLE_INTERVAL = 2  # seconds

# GTF worker-liveness heartbeat. While a worker holds a task it bumps
# tasks.last_heartbeat every GTF_TASK_HEARTBEAT_INTERVAL seconds. The
# reap_orphaned_tasks beat job reaps any ACTIVE task whose heartbeat is older
# than GTF_ORPHAN_TASK_TIMEOUT — a worker that died mid-execution — by marking it
# FAILURE (releasing waiters), revoking its Celery job, and, on engines that
# support it, cancelling the abandoned warehouse query. A task still being worked
# on keeps a fresh heartbeat and is left to its own cooperative abort, so reaping
# never interferes with a live worker. As the worker-side complement, a worker
# whose heartbeat writes keep failing for this same window (cut off from the
# metastore though still alive) self-fences: it fails the task from the inside,
# cancelling any in-flight query, rather than run work the reaper has already
# given up on. Keep the timeout comfortably larger than the interval (>= ~3x) so
# a brief GC pause or CPU-bound stretch does not look like a dead worker. Reaping
# only runs when the reap_orphaned_tasks beat schedule is enabled (see
# CELERY_CONFIG.beat_schedule).
GTF_TASK_HEARTBEAT_INTERVAL = 15  # seconds
GTF_ORPHAN_TASK_TIMEOUT = 60  # seconds
# The same reaper also fails PENDING tasks that no worker has picked up (NULL
# heartbeat, no Celery id) this many seconds after creation, e.g. when the
# Celery message was lost or never sent, so their dedup key is freed. Time a DAG
# dependent spends waiting on prerequisites does not count. Set it above the
# longest broker backlog you expect. created_on is stored in local time, so the
# cutoff is converted to local time and a DST change never fails a task early
# (after the clocks go back it can fail up to an hour late). Web and worker hosts
# must share one timezone, since created_on is written by the host that creates
# the task. None or 0 disables it.
GTF_QUEUED_TASK_TIMEOUT: int | None = 60 * 60  # seconds

# ---------------------------------------------------
# Distributed Coordination Configuration
# ---------------------------------------------------
# Shared Redis/Valkey backend for distributed coordination primitives.
#
# Uses Flask-Caching style configuration for consistency with other cache backends.
# Set CACHE_TYPE to 'RedisCache' for standard Redis or 'RedisSentinelCache' for
# Sentinel.
#
# These features require Redis primitives unavailable in generic cache backends:
# - Pub/Sub: Real-time message broadcasting between workers
# - SET NX EX: Atomic lock acquisition with automatic expiration
# - Streams: Persistent ordered event logs (task completion signalling)
#
# When configured, enables:
# - Real-time abort/completion notifications for GTF tasks (vs database polling)
# - Redis-based distributed locking (vs KeyValueDAO-backed DistributedLock)
# - Async chart-data queries (Global Task Framework task streams)
#
# This backend powers the higher-level coordination service
# (``superset.coordination.base.CoordinationService``) exposing standardized interfaces
# for distributed locks, pub/sub, and streams under a single connection. It is the
# single source of truth for the coordinator's consumers: distributed locks, the
# Global Task Framework (including async chart-data queries), and future
# stream/pub-sub users.
#
# Example with standard Redis:
# DISTRIBUTED_COORDINATION_CONFIG: CacheConfig = {
#     "CACHE_TYPE": "RedisCache",
#     "CACHE_REDIS_HOST": "localhost",
#     "CACHE_REDIS_PORT": 6379,
#     "CACHE_REDIS_USER": "",
#     "CACHE_REDIS_PASSWORD": "",
#     "CACHE_REDIS_DB": 0,
#     "CACHE_DEFAULT_TIMEOUT": 300,
#     "CACHE_REDIS_SSL": False,  # True or False
#     "CACHE_REDIS_SSL_CERTFILE": None,
#     "CACHE_REDIS_SSL_KEYFILE": None,
#     "CACHE_REDIS_SSL_CERT_REQS": "required",
#     "CACHE_REDIS_SSL_CA_CERTS": None,
#     "CACHE_REDIS_SSL_CHECK_HOSTNAME": True,  # Verify the certificate hostname
# }
#
# Example with Redis Sentinel:
# DISTRIBUTED_COORDINATION_CONFIG: CacheConfig = {
#     "CACHE_TYPE": "RedisSentinelCache",
#     "CACHE_REDIS_SENTINELS": [("sentinel1", 26379), ("sentinel2", 26379)],
#     "CACHE_REDIS_SENTINEL_MASTER": "mymaster",
#     "CACHE_REDIS_SENTINEL_PASSWORD": None,
#     "CACHE_REDIS_DB": 0,
#     "CACHE_REDIS_PASSWORD": "",
#     # TLS: ``CACHE_REDIS_SSL`` secures the connection to the master and
#     # ``CACHE_REDIS_SENTINEL_SSL`` the connections to the sentinel nodes, both
#     # using the CACHE_REDIS_SSL_* certificate/CA settings shown above.
#     "CACHE_REDIS_SSL": False,
#     "CACHE_REDIS_SENTINEL_SSL": False,
# }
DISTRIBUTED_COORDINATION_CONFIG: CacheConfig | None = None

# Retention (seconds) for the Redis Streams the coordination service uses to deliver
# signals (e.g. task completion/abort). Each signal is one short-lived stream entry
# that a waiter consumes almost immediately; the TTL is a safety net so signal
# streams for tasks that never get awaited cannot accumulate in Redis/Valkey
# indefinitely. Defaults to 24 hours.
DISTRIBUTED_COORDINATION_SIGNAL_TTL = int(timedelta(hours=24).total_seconds())

# Maximum time to wait for a semantic-cache descriptor lease.
SEMANTIC_CACHE_COORDINATION_WAIT_SECONDS: float = 1.0

# Expiry for owner-token semantic-cache descriptor leases.
SEMANTIC_CACHE_COORDINATION_LEASE_SECONDS: int = 30

# Maximum number of views accepted by one bulk semantic view creation request.
# Each view costs one semantic layer lookup; larger batches are refused with a 400
# before any lookup runs.
SEMANTIC_VIEW_BULK_CREATE_MAX_VIEWS: int = 100

# Time budget, in seconds, for validating the views of one bulk creation request.
# The budget is checked before each view's lookup: views not started in time fail
# with a "TIMEOUT" error and can be retried. A lookup already in progress is bounded
# only by the semantic layer's own timeouts, so keep this well below
# SUPERSET_WEBSERVER_TIMEOUT and any proxy timeout, leaving room for that lookup;
# otherwise the client receives a gateway timeout instead of the per-view results.
SEMANTIC_VIEW_BULK_CREATE_TIMEOUT: float = 30

# Default lock TTL (time-to-live) in seconds for distributed locks.
# Can be overridden per-call via the `ttl_seconds` parameter.
# After TTL expires, the lock is automatically released to prevent deadlocks.
DISTRIBUTED_LOCK_DEFAULT_TTL = 30

# Channel prefix for task abort pub/sub messages
TASKS_ABORT_CHANNEL_PREFIX = "gtf:abort:"

# -------------------------------------------------------------------
# *                WARNING:  STOP EDITING  HERE                    *
# -------------------------------------------------------------------
# Don't add config values below this line since local configs won't be
# able to override them.


def _config_fingerprint(source: bytes | None) -> str:
    """
    A short digest of the config file's bytes, as read at import time.

    Auto-reloaders (e.g. werkzeug's) re-import this module when the config
    file changes, and on some filesystems (notably macOS Docker mounts) the
    re-read can race the write and observe stale content while still
    "loading successfully". Logging the digest of the exact bytes that were
    executed (rather than reopening the file afterward, which can observe
    different bytes than the ones that were actually loaded) makes that skew
    diagnosable: compare it against ``shasum -a 256 <path>`` on the host.

    SHA-256 rather than MD5 because this runs at import time, before any
    config is in effect: an MD5 call aborts startup outright on a FIPS-enabled
    host, and no ``superset_config`` setting can intervene. The digest carries
    no security claim -- it is a checksum -- but it has no stored values to
    reproduce either, so it can simply use an algorithm FIPS permits.
    """
    if source is None:
        return "unreadable"
    return hashlib.sha256(source).hexdigest()[:12]


_legacy_history_retention_override: bool = False
_canonical_history_retention_override: bool = False
_legacy_history_retention_value: object = None
_canonical_history_retention_value: object = None

if CONFIG_PATH_ENV_VAR in os.environ:
    # Explicitly import config module that is not necessarily in pythonpath; useful
    # for case where app is being executed via pex.
    cfg_path = os.environ[CONFIG_PATH_ENV_VAR]
    try:
        module = sys.modules[__name__]
        with open(cfg_path, "rb") as fh:
            config_source = fh.read()
        spec = importlib.util.spec_from_file_location("superset_config", cfg_path)
        override_conf = importlib.util.module_from_spec(spec)
        # Execute the exact bytes that were just read, rather than letting the
        # loader re-read the file, so the fingerprint below always matches
        # what was actually loaded into `override_conf`.
        exec(  # noqa: S102
            compile(config_source, cfg_path, "exec"), override_conf.__dict__
        )
        _legacy_history_retention_override = (
            "SUPERSET_VERSION_HISTORY_RETENTION_DAYS" in override_conf.__dict__
        )
        _canonical_history_retention_override = (
            "VERSION_HISTORY_RETENTION_DAYS" in override_conf.__dict__
        )
        if _legacy_history_retention_override:
            _legacy_history_retention_value = vars(override_conf)[
                "SUPERSET_VERSION_HISTORY_RETENTION_DAYS"
            ]
        if _canonical_history_retention_override:
            _canonical_history_retention_value = vars(override_conf)[
                "VERSION_HISTORY_RETENTION_DAYS"
            ]
        for key in dir(override_conf):
            if key.isupper():
                setattr(module, key, getattr(override_conf, key))

        click.secho(
            f"Loaded your LOCAL configuration at [{cfg_path}] "
            f"(sha256:{_config_fingerprint(config_source)})",
            fg="cyan",
        )
    except Exception:
        logger.exception(
            "Failed to import config for %s=%s", CONFIG_PATH_ENV_VAR, cfg_path
        )
        raise
elif importlib.util.find_spec("superset_config"):
    try:
        # pylint: disable=import-error,wildcard-import,unused-wildcard-import
        import superset_config
        from superset_config import *  # noqa: F403, F401

        _legacy_history_retention_override = (
            "SUPERSET_VERSION_HISTORY_RETENTION_DAYS" in vars(superset_config)
        )
        _canonical_history_retention_override = (
            "VERSION_HISTORY_RETENTION_DAYS" in vars(superset_config)
        )
        if _legacy_history_retention_override:
            _legacy_history_retention_value = vars(superset_config)[
                "SUPERSET_VERSION_HISTORY_RETENTION_DAYS"
            ]
        if _canonical_history_retention_override:
            _canonical_history_retention_value = vars(superset_config)[
                "VERSION_HISTORY_RETENTION_DAYS"
            ]

        try:
            with open(superset_config.__file__, "rb") as fh:
                config_source = fh.read()
        except OSError:
            config_source = None

        click.secho(
            f"Loaded your LOCAL configuration at [{superset_config.__file__}] "
            f"(sha256:{_config_fingerprint(config_source)})",
            fg="cyan",
        )
    except Exception:
        logger.exception("Found but failed to import local superset_config")
        raise

VERSION_HISTORY_RETENTION_DAYS = _resolve_version_history_retention_days(
    (
        _canonical_history_retention_value
        if _canonical_history_retention_override
        else _MISSING_RETENTION
    ),
    (
        _legacy_history_retention_value
        if _legacy_history_retention_override
        else _MISSING_RETENTION
    ),
    seed=_version_history_retention_seed,
)

# Final environment variable processing - must be at the very end
# to override any config file assignments
ENV_VAR_KEYS = {
    "SUPERSET__SQLALCHEMY_DATABASE_URI",
    "SUPERSET__SQLALCHEMY_EXAMPLES_URI",
}

for env_var in ENV_VAR_KEYS:
    if env_var in os.environ:
        config_var = env_var.replace("SUPERSET__", "")
        globals()[config_var] = os.environ[env_var]

# THEME_DEFAULT / THEME_DARK are defined before the overrides above are applied,
# so re-sync the logo link from the final LOGO_TARGET_PATH value here. This lets
# users set just LOGO_TARGET_PATH without also overriding the whole theme.
sync_theme_logo_href(THEME_DEFAULT, LOGO_TARGET_PATH)
sync_theme_logo_href(THEME_DARK, LOGO_TARGET_PATH)
