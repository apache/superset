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
# pylint: disable=import-outside-toplevel, unused-argument, redefined-outer-name, invalid-name

import hashlib
import runpy
import sys
from functools import partial
from pathlib import Path
from typing import Any, TYPE_CHECKING

import pytest
from flask import Flask
from pytest_mock import MockerFixture
from sqlalchemy.orm.session import Session

from superset import db
from tests.conftest import with_config
from tests.unit_tests.fips import fips_restricted_hashlib

if TYPE_CHECKING:
    from superset.connectors.sqla.models import SqlaTable

FULL_DTTM_DEFAULTS_EXAMPLE = {
    "main_dttm_col": "id",
    "dttm_columns": {
        "dttm": {
            "python_date_format": "epoch_s",
            "expression": "CAST(dttm as INTEGER)",
        },
        "id": {"python_date_format": "epoch_ms"},
        "month": {
            "python_date_format": "%Y-%m-%d",
            "expression": (
                "CASE WHEN length(month) = 7 THEN month || '-01' ELSE month END"
            ),
        },
    },
}


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, 180),
        ("360", 360),
        ("0", 0),
        ("-1", -1),
        ("-2", 0),
        ("36500", 36500),
        ("36501", 0),
        ("1000000000", 0),
        ("30d", 0),
        ("", 0),
    ],
)
def test_version_history_retention_env_loads_application_config(
    monkeypatch: pytest.MonkeyPatch, value: str | None, expected: int
) -> None:
    """The canonical environment key wins; a legacy-only setting is retained."""
    from superset import config

    monkeypatch.delenv("SUPERSET_CONFIG_PATH", raising=False)
    monkeypatch.delenv("SUPERSET_CONFIG", raising=False)
    monkeypatch.setitem(sys.modules, "superset_config", None)

    monkeypatch.delenv("VERSION_HISTORY_RETENTION_DAYS", raising=False)
    if value is not None:
        monkeypatch.setenv("VERSION_HISTORY_RETENTION_DAYS", value)
    monkeypatch.setenv("SUPERSET_VERSION_HISTORY_RETENTION_DAYS", "180")
    loaded: dict[str, Any] = runpy.run_path(config.__file__)
    app: Flask = Flask(__name__)
    app.config.from_mapping(loaded)
    assert app.config["VERSION_HISTORY_RETENTION_DAYS"] == expected
    assert type(app.config["VERSION_HISTORY_RETENTION_DAYS"]) is int
    assert "SUPERSET_VERSION_HISTORY_RETENTION_DAYS" not in app.config


def test_semantic_containment_cache_defaults_are_safe() -> None:
    from superset import config

    assert config.DEFAULT_FEATURE_FLAGS["SEMANTIC_LAYER_CONTAINMENT_CACHE"] is False
    assert config.SEMANTIC_CACHE_COORDINATION_WAIT_SECONDS == 1.0
    assert config.SEMANTIC_CACHE_COORDINATION_LEASE_SECONDS == 30


def test_invalid_version_history_retention_env_uses_default(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Invalid retention input does not prevent configuration from loading."""
    from superset import config

    monkeypatch.setenv("VERSION_HISTORY_RETENTION_DAYS", "30d")

    assert config._parse_version_history_retention_days() == 0
    assert "Invalid VERSION_HISTORY_RETENTION_DAYS='30d'" in caplog.text


@pytest.mark.parametrize(
    ("legacy", "expected"),
    [("0", 0), ("-1", 0), ("-7", 0), ("180", 180), ("bad", 0), ("1000000000", 0)],
)
def test_released_legacy_history_retention_env_is_preserved(
    monkeypatch: pytest.MonkeyPatch, legacy: str, expected: int
) -> None:
    """Released 7.0 retention values cannot silently revert to 30 days."""
    from superset import config

    monkeypatch.delenv("VERSION_HISTORY_RETENTION_DAYS", raising=False)
    monkeypatch.setenv("SUPERSET_VERSION_HISTORY_RETENTION_DAYS", legacy)
    assert config._parse_version_history_retention_days() == expected


def test_explicit_new_history_retention_env_precedes_legacy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only the canonical key can explicitly request immediate eligibility."""
    from superset import config

    monkeypatch.setenv("SUPERSET_VERSION_HISTORY_RETENTION_DAYS", "-1")
    monkeypatch.setenv("VERSION_HISTORY_RETENTION_DAYS", "-1")
    assert config._parse_version_history_retention_days() == -1


@pytest.mark.parametrize(
    ("legacy", "canonical", "expected"),
    [
        (-1, None, 0),
        (0, None, 0),
        (180, None, 180),
        (180, 365, 365),
        (-1, -1, -1),
        (180, 1000000000, 0),
    ],
)
def test_released_legacy_history_retention_config_is_preserved(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    legacy: int,
    canonical: int | None,
    expected: int,
) -> None:
    """A custom superset_config.py retains 7.0 semantics unless replaced."""
    from superset import config

    config_file: Path = tmp_path / "superset_config.py"
    lines: list[str] = [f"SUPERSET_VERSION_HISTORY_RETENTION_DAYS = {legacy}"]
    if canonical is not None:
        lines.append(f"VERSION_HISTORY_RETENTION_DAYS = {canonical}")
    config_file.write_text("\n".join(lines))
    monkeypatch.setenv("SUPERSET_CONFIG_PATH", str(config_file))
    monkeypatch.delenv("VERSION_HISTORY_RETENTION_DAYS", raising=False)
    monkeypatch.delenv("SUPERSET_VERSION_HISTORY_RETENTION_DAYS", raising=False)
    loaded: dict[str, Any] = runpy.run_path(config.__file__)
    assert loaded["VERSION_HISTORY_RETENTION_DAYS"] == expected


def test_explicit_immediate_history_retention_warns(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """An intentional immediate setting is visible during startup."""
    from superset import config

    monkeypatch.setenv("VERSION_HISTORY_RETENTION_DAYS", "-1")
    assert config._parse_version_history_retention_days() == -1
    assert "VERSION_HISTORY_RETENTION_DAYS=-1 makes history eligible" in caplog.text


def test_legacy_immediate_history_retention_disables_without_immediate_warning(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The released legacy -1 value disables pruning instead of requesting it."""
    from superset import config

    monkeypatch.delenv("VERSION_HISTORY_RETENTION_DAYS", raising=False)
    monkeypatch.setenv("SUPERSET_VERSION_HISTORY_RETENTION_DAYS", "-1")
    assert config._parse_version_history_retention_days() == 0
    assert "SUPERSET_VERSION_HISTORY_RETENTION_DAYS is deprecated" in caplog.text
    assert "immediate pruning" not in caplog.text


@pytest.mark.parametrize("legacy", ["180", "-1", "bad"])
def test_ignored_legacy_retention_env_warns_without_normalizing(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    legacy: str,
) -> None:
    """Ignored legacy input warns about migration without claiming pruning stops."""
    from superset import config

    monkeypatch.setenv("VERSION_HISTORY_RETENTION_DAYS", "365")
    monkeypatch.setenv("SUPERSET_VERSION_HISTORY_RETENTION_DAYS", legacy)
    assert config._parse_version_history_retention_days() == 365
    assert "SUPERSET_VERSION_HISTORY_RETENTION_DAYS is deprecated" in caplog.text
    assert "skipping pruning" not in caplog.text
    assert "immediate pruning" not in caplog.text


@pytest.mark.parametrize("canonical_env", [False, True])
@pytest.mark.parametrize("legacy", ["180", "bad"])
def test_ignored_legacy_retention_config_warns_when_canonical_wins(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    canonical_env: bool,
    legacy: str,
) -> None:
    """Both configured keys produce a deprecation warning even when env wins."""
    from superset import config

    config_file: Path = tmp_path / "superset_config.py"
    config_file.write_text(
        "VERSION_HISTORY_RETENTION_DAYS = 365\n"
        f"SUPERSET_VERSION_HISTORY_RETENTION_DAYS = {legacy!r}\n"
    )
    monkeypatch.setenv("SUPERSET_CONFIG_PATH", str(config_file))
    monkeypatch.delenv("SUPERSET_VERSION_HISTORY_RETENTION_DAYS", raising=False)
    if canonical_env:
        monkeypatch.setenv("VERSION_HISTORY_RETENTION_DAYS", "7")
    else:
        monkeypatch.delenv("VERSION_HISTORY_RETENTION_DAYS", raising=False)
    loaded: dict[str, Any] = runpy.run_path(config.__file__)
    assert loaded["VERSION_HISTORY_RETENTION_DAYS"] == 365
    assert "SUPERSET_VERSION_HISTORY_RETENTION_DAYS is deprecated" in caplog.text
    assert "skipping pruning" not in caplog.text


@pytest.mark.parametrize(
    ("legacy", "expected", "restricted_export"),
    [(0, 0, False), (365, 365, False), (0, 0, True)],
)
def test_star_imported_default_does_not_hide_legacy_retention(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    legacy: int,
    expected: int,
    restricted_export: bool,
) -> None:
    """An imported new default is not an explicit migration decision."""
    from superset import config

    config_file: Path = tmp_path / "superset_config.py"
    lines: list[str] = [
        "from superset.config import *",
        f"SUPERSET_VERSION_HISTORY_RETENTION_DAYS = {legacy}",
    ]
    if restricted_export:
        lines.append('__all__ = ["VERSION_HISTORY_RETENTION_DAYS"]')
    config_file.write_text("\n".join(lines))
    monkeypatch.setenv("SUPERSET_CONFIG_PATH", str(config_file))
    monkeypatch.delenv("VERSION_HISTORY_RETENTION_DAYS", raising=False)
    monkeypatch.delenv("SUPERSET_VERSION_HISTORY_RETENTION_DAYS", raising=False)
    loaded: dict[str, Any] = runpy.run_path(config.__file__)
    assert loaded["VERSION_HISTORY_RETENTION_DAYS"] == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, 30),
        ("360", 360),
        ("0", 0),
        ("-1", -1),
        ("-2", 0),
        ("36500", 36500),
        ("36501", 0),
        ("1000000000", 0),
        ("bad", 0),
        ("", 0),
    ],
)
def test_soft_delete_retention_environment_seed(
    monkeypatch: pytest.MonkeyPatch, value: str | None, expected: int
) -> None:
    """Bootstrap exports canonical integer days without an environment alias."""
    from superset import config

    monkeypatch.delenv("SUPERSET_CONFIG_PATH", raising=False)
    monkeypatch.delenv("SUPERSET_CONFIG", raising=False)
    monkeypatch.setitem(sys.modules, "superset_config", None)

    monkeypatch.delenv("SOFT_DELETE_RETENTION_DAYS", raising=False)
    if value is not None:
        monkeypatch.setenv("SOFT_DELETE_RETENTION_DAYS", value)
    loaded: dict[str, Any] = runpy.run_path(config.__file__)
    assert loaded["SOFT_DELETE_RETENTION_DAYS"] == expected
    assert type(loaded["SOFT_DELETE_RETENTION_DAYS"]) is int


@pytest.mark.parametrize(
    ("canonical", "legacy", "canonical_env", "expected"),
    [
        (None, None, False, 30),
        (None, "180", False, 180),
        (None, "bad", False, 0),
        ("7", "365", False, 7),
        ("30", "365", False, 365),
        ("30", "0", False, 0),
        ("30", "bad", False, 0),
        ("bad", "365", False, 0),
        ("30", "365", True, 30),
        ("36501", None, False, 0),
    ],
)
def test_resolve_version_history_retention_days_precedence(
    monkeypatch: pytest.MonkeyPatch,
    canonical: str | None,
    legacy: str | None,
    canonical_env: bool,
    expected: int,
) -> None:
    """Env beats legacy; canonical beats legacy unless star-imported; None = absent."""
    from superset import config

    if canonical_env:
        monkeypatch.setenv("VERSION_HISTORY_RETENTION_DAYS", "30")
    else:
        monkeypatch.delenv("VERSION_HISTORY_RETENTION_DAYS", raising=False)
    missing: object = config._MISSING_RETENTION
    assert (
        config._resolve_version_history_retention_days(
            missing if canonical is None else canonical,
            missing if legacy is None else legacy,
            seed=30,
        )
        == expected
    )


def test_oversized_version_history_retention_env_defers_cleanup(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An oversized retention window cannot overflow cutoff arithmetic."""
    from superset import config

    monkeypatch.setenv("VERSION_HISTORY_RETENTION_DAYS", "1000000000")

    assert config._parse_version_history_retention_days() == 0
    assert "exceeds the maximum" in caplog.text


def apply_dttm_defaults(table: "SqlaTable", dttm_defaults: dict[str, Any]) -> None:
    """Applies dttm defaults to the table, mutates in place."""
    for dbcol in table.columns:
        # Set is_dttm is column is listed in dttm_columns.
        if dbcol.column_name in dttm_defaults.get("dttm_columns", {}):
            dbcol.is_dttm = True

        # Skip non dttm columns.
        if dbcol.column_name not in dttm_defaults.get("dttm_columns", {}):
            continue

        # Set table main_dttm_col.
        if dbcol.column_name == dttm_defaults.get("main_dttm_col"):
            table.main_dttm_col = dbcol.column_name

        # Apply defaults if empty.
        dttm_column_defaults = dttm_defaults.get("dttm_columns", {}).get(
            dbcol.column_name, {}
        )
        dbcol.is_dttm = True
        if (
            not dbcol.python_date_format
            and "python_date_format" in dttm_column_defaults
        ):
            dbcol.python_date_format = dttm_column_defaults["python_date_format"]
        if not dbcol.expression and "expression" in dttm_column_defaults:
            dbcol.expression = dttm_column_defaults["expression"]


@pytest.fixture
def test_table(session: Session) -> "SqlaTable":
    """
    Fixture that generates an in-memory table.
    """
    from superset.connectors.sqla.models import SqlaTable, TableColumn
    from superset.models.core import Database

    engine = db.session.get_bind()
    SqlaTable.metadata.create_all(engine)  # pylint: disable=no-member

    columns = [
        TableColumn(column_name="ds", is_dttm=1, type="TIMESTAMP"),
        TableColumn(column_name="event_time", is_dttm=1, type="TIMESTAMP"),
        TableColumn(column_name="id", type="INTEGER"),
        TableColumn(column_name="dttm", type="INTEGER"),
        TableColumn(column_name="duration_ms", type="INTEGER"),
    ]

    return SqlaTable(
        table_name="test_table",
        columns=columns,
        metrics=[],
        main_dttm_col=None,
        database=Database(database_name="my_database", sqlalchemy_uri="sqlite://"),
    )


@with_config(
    {
        "SQLA_TABLE_MUTATOR": partial(
            apply_dttm_defaults,
            dttm_defaults={
                "main_dttm_col": "event_time",
                "dttm_columns": {"ds": {}, "event_time": {}},
            },
        )
    }
)
def test_main_dttm_col(mocker: MockerFixture, test_table: "SqlaTable") -> None:
    """
    Test the ``SQLA_TABLE_MUTATOR`` config.
    """
    mocker.patch(
        "superset.connectors.sqla.models.get_physical_table_metadata",
        return_value=[
            {"column_name": "ds", "type": "TIMESTAMP", "is_dttm": True},
            {"column_name": "event_time", "type": "TIMESTAMP", "is_dttm": True},
            {"column_name": "id", "type": "INTEGER", "is_dttm": False},
        ],
    )

    assert test_table.main_dttm_col is None
    test_table.fetch_metadata()
    assert test_table.main_dttm_col == "event_time"


@with_config(
    {
        "SQLA_TABLE_MUTATOR": partial(
            apply_dttm_defaults,
            dttm_defaults={
                "main_dttm_col": "nonexistent",
            },
        )
    }
)
def test_main_dttm_col_nonexistent(
    mocker: MockerFixture,
    test_table: "SqlaTable",
) -> None:
    """
    Test the ``SQLA_TABLE_MUTATOR`` config when main datetime column doesn't exist.
    """
    mocker.patch(
        "superset.connectors.sqla.models.get_physical_table_metadata",
        return_value=[
            {"column_name": "ds", "type": "TIMESTAMP", "is_dttm": True},
            {"column_name": "event_time", "type": "TIMESTAMP", "is_dttm": True},
            {"column_name": "id", "type": "INTEGER", "is_dttm": False},
        ],
    )

    assert test_table.main_dttm_col is None
    test_table.fetch_metadata()
    # fall back to ds
    assert test_table.main_dttm_col == "ds"


@with_config(
    {
        "SQLA_TABLE_MUTATOR": partial(
            apply_dttm_defaults,
            dttm_defaults={
                "main_dttm_col": "id",
            },
        )
    }
)
def test_main_dttm_col_nondttm(
    mocker: MockerFixture,
    test_table: "SqlaTable",
) -> None:
    """
    Test the ``SQLA_TABLE_MUTATOR`` config when main datetime column has wrong type.
    """
    mocker.patch(
        "superset.connectors.sqla.models.get_physical_table_metadata",
        return_value=[
            {"column_name": "ds", "type": "TIMESTAMP", "is_dttm": True},
            {"column_name": "event_time", "type": "TIMESTAMP", "is_dttm": True},
            {"column_name": "id", "type": "INTEGER", "is_dttm": False},
        ],
    )

    assert test_table.main_dttm_col is None
    test_table.fetch_metadata()
    # fall back to ds
    assert test_table.main_dttm_col == "ds"


@with_config(
    {
        "SQLA_TABLE_MUTATOR": partial(
            apply_dttm_defaults,
            dttm_defaults={
                "dttm_columns": {
                    "id": {"python_date_format": "epoch_ms"},
                    "dttm": {"python_date_format": "epoch_s"},
                },
            },
        )
    }
)
def test_python_date_format_by_column_name(
    mocker: MockerFixture,
    test_table: "SqlaTable",
) -> None:
    """
    Test the ``SQLA_TABLE_MUTATOR`` setting for "python_date_format".
    """
    mocker.patch(
        "superset.connectors.sqla.models.get_physical_table_metadata",
        return_value=[
            {"column_name": "id", "type": "INTEGER", "is_dttm": False},
            {"column_name": "dttm", "type": "INTEGER", "is_dttm": False},
        ],
    )

    test_table.fetch_metadata()

    id_col = [c for c in test_table.columns if c.column_name == "id"][0]
    assert id_col.is_dttm
    assert id_col.python_date_format == "epoch_ms"

    dttm_col = [c for c in test_table.columns if c.column_name == "dttm"][0]
    assert dttm_col.is_dttm
    assert dttm_col.python_date_format == "epoch_s"


@with_config(
    {
        "SQLA_TABLE_MUTATOR": partial(
            apply_dttm_defaults,
            dttm_defaults={
                "dttm_columns": {
                    "dttm": {"expression": "CAST(dttm as INTEGER)"},
                    "duration_ms": {"expression": "CAST(duration_ms as DOUBLE)"},
                },
            },
        )
    }
)
def test_expression_by_column_name(
    mocker: MockerFixture,
    test_table: "SqlaTable",
) -> None:
    """
    Test the ``SQLA_TABLE_MUTATOR`` setting for expression.
    """
    mocker.patch(
        "superset.connectors.sqla.models.get_physical_table_metadata",
        return_value=[
            {"column_name": "dttm", "type": "INTEGER", "is_dttm": False},
            {"column_name": "duration_ms", "type": "INTEGER", "is_dttm": False},
        ],
    )

    test_table.fetch_metadata()

    dttm_col = [c for c in test_table.columns if c.column_name == "dttm"][0]
    assert dttm_col.is_dttm
    assert dttm_col.expression == "CAST(dttm as INTEGER)"

    duration_ms_col = [c for c in test_table.columns if c.column_name == "duration_ms"][
        0
    ]
    assert duration_ms_col.is_dttm
    assert duration_ms_col.expression == "CAST(duration_ms as DOUBLE)"


@with_config(
    {
        "SQLA_TABLE_MUTATOR": partial(
            apply_dttm_defaults,
            dttm_defaults=FULL_DTTM_DEFAULTS_EXAMPLE,
        )
    }
)
def test_full_setting(
    mocker: MockerFixture,
    test_table: "SqlaTable",
) -> None:
    """
    Test the ``SQLA_TABLE_MUTATOR`` with full settings.
    """
    mocker.patch(
        "superset.connectors.sqla.models.get_physical_table_metadata",
        return_value=[
            {"column_name": "id", "type": "INTEGER", "is_dttm": False},
            {"column_name": "dttm", "type": "INTEGER", "is_dttm": False},
            {"column_name": "duration_ms", "type": "INTEGER", "is_dttm": False},
        ],
    )

    test_table.fetch_metadata()

    id_col = [c for c in test_table.columns if c.column_name == "id"][0]
    assert id_col.is_dttm
    assert id_col.python_date_format == "epoch_ms"
    assert id_col.expression == ""

    dttm_col = [c for c in test_table.columns if c.column_name == "dttm"][0]
    assert dttm_col.is_dttm
    assert dttm_col.python_date_format == "epoch_s"
    assert dttm_col.expression == "CAST(dttm as INTEGER)"


def test_sync_theme_logo_href() -> None:
    """
    Verify LOGO_TARGET_PATH is wired into a theme's brandLogoHref.

    THEME_DEFAULT is built before superset_config.py overrides load, so the link
    is re-synced afterwards via sync_theme_logo_href. A provided LOGO_TARGET_PATH
    must update brandLogoHref; None must leave the existing value untouched.
    """
    from copy import deepcopy

    from superset.config import sync_theme_logo_href, THEME_DEFAULT

    # A user-provided LOGO_TARGET_PATH propagates to the logo link.
    theme = deepcopy(THEME_DEFAULT)
    theme["token"]["brandLogoHref"] = "/"
    sync_theme_logo_href(theme, "https://custom.url")
    assert theme["token"]["brandLogoHref"] == "https://custom.url"

    # The default (None) leaves the existing link untouched.
    default_theme = deepcopy(THEME_DEFAULT)
    default_theme["token"]["brandLogoHref"] = "/"
    sync_theme_logo_href(default_theme, None)
    assert default_theme["token"]["brandLogoHref"] == "/"

    # A disabled theme (None) is a no-op rather than an error.
    sync_theme_logo_href(None, "https://custom.url")


def test_theme_default_logo_defaults() -> None:
    """With the shipped defaults, brandLogoHref is "/" and brandLogoUrl is APP_ICON."""
    from superset import config

    assert config.LOGO_TARGET_PATH is None
    assert config.THEME_DEFAULT["token"]["brandLogoHref"] == "/"
    assert config.THEME_DEFAULT["token"]["brandLogoUrl"] == config.APP_ICON


def test_theme_defaults_seed_tooltip_component_tokens() -> None:
    """
    Regression test for #38726: tooltips must render at the small font size.

    The shipped light and dark themes both carry a ``components.Tooltip``
    override; without it Ant Design falls back to the global ``fontSize``
    and every tooltip renders two pixels larger than intended.
    """
    from superset import config

    expected = {"fontSize": 12, "lineHeight": 1.6}
    default_components = config.THEME_DEFAULT["components"]
    assert default_components is not None
    assert default_components["Tooltip"] == expected
    assert config.THEME_DARK is not None
    dark_components = config.THEME_DARK["components"]
    assert dark_components is not None
    assert dark_components["Tooltip"] == expected


def test_smtp_ssl_server_auth_defaults_to_true() -> None:
    """
    The shipped default for SMTP_SSL_SERVER_AUTH validates the SMTP server's
    TLS certificate. Operators can still opt out by overriding it to False.
    """
    from superset import config

    assert config.SMTP_SSL_SERVER_AUTH is True


def _smtp_config(**overrides: Any) -> dict[str, Any]:
    """
    Build a minimal SMTP config dict for ``send_mime_email`` tests, with
    plaintext transport defaults; keyword ``overrides`` replace any key.
    """
    config = {
        "SMTP_HOST": "localhost",
        "SMTP_PORT": 25,
        "SMTP_USER": "",
        "SMTP_PASSWORD": "",
        "SMTP_STARTTLS": False,
        "SMTP_SSL": False,
        "SMTP_SSL_SERVER_AUTH": True,
    }
    config.update(overrides)
    return config


def test_send_mime_email_ssl_server_auth_passes_context(
    mocker: MockerFixture,
) -> None:
    """
    With SMTP_SSL and SMTP_SSL_SERVER_AUTH enabled, ``send_mime_email`` builds a
    default SSL context and threads it through to ``smtplib.SMTP_SSL`` so the
    server certificate is validated.
    """
    from email.mime.multipart import MIMEMultipart

    from superset.utils import core as utils

    create_default_context = mocker.patch(
        "superset.utils.core.ssl.create_default_context"
    )
    smtp_ssl = mocker.patch("smtplib.SMTP_SSL")
    smtp = mocker.patch("smtplib.SMTP")

    utils.send_mime_email(
        "from",
        ["to"],
        MIMEMultipart(),
        _smtp_config(SMTP_SSL=True, SMTP_SSL_SERVER_AUTH=True),
        dryrun=False,
    )

    create_default_context.assert_called_once_with()
    assert not smtp.called
    smtp_ssl.assert_called_once_with(
        "localhost", 25, context=create_default_context.return_value, timeout=30
    )


def test_send_mime_email_starttls_server_auth_passes_context(
    mocker: MockerFixture,
) -> None:
    """
    With STARTTLS and SMTP_SSL_SERVER_AUTH enabled, ``send_mime_email`` builds a
    default SSL context and threads it through to ``starttls`` so the server
    certificate is validated.
    """
    from email.mime.multipart import MIMEMultipart

    from superset.utils import core as utils

    create_default_context = mocker.patch(
        "superset.utils.core.ssl.create_default_context"
    )
    smtp = mocker.patch("smtplib.SMTP")

    utils.send_mime_email(
        "from",
        ["to"],
        MIMEMultipart(),
        _smtp_config(SMTP_STARTTLS=True, SMTP_SSL_SERVER_AUTH=True),
        dryrun=False,
    )

    create_default_context.assert_called_once_with()
    smtp.return_value.starttls.assert_called_once_with(
        context=create_default_context.return_value
    )


def test_send_mime_email_server_auth_disabled_skips_context(
    mocker: MockerFixture,
) -> None:
    """
    When SMTP_SSL_SERVER_AUTH is disabled no SSL context is built and ``None`` is
    passed through, preserving the opt-out (certificate validation skipped).
    """
    from email.mime.multipart import MIMEMultipart

    from superset.utils import core as utils

    create_default_context = mocker.patch(
        "superset.utils.core.ssl.create_default_context"
    )
    smtp_ssl = mocker.patch("smtplib.SMTP_SSL")

    utils.send_mime_email(
        "from",
        ["to"],
        MIMEMultipart(),
        _smtp_config(SMTP_SSL=True, SMTP_SSL_SERVER_AUTH=False),
        dryrun=False,
    )

    assert not create_default_context.called
    smtp_ssl.assert_called_once_with("localhost", 25, context=None, timeout=30)


def test_config_fingerprint_is_a_truncated_sha256() -> None:
    """
    The digest is a plain SHA-256 prefix, so an operator can reproduce it with
    ``shasum -a 256 <path>``.
    """
    from superset.config import _config_fingerprint

    source = b"SQLALCHEMY_DATABASE_URI = 'sqlite://'\n"

    assert _config_fingerprint(source) == hashlib.sha256(source).hexdigest()[:12]


def test_config_fingerprint_handles_unreadable_source() -> None:
    """A config that loaded but could not be re-read reports no digest."""
    from superset.config import _config_fingerprint

    assert _config_fingerprint(None) == "unreadable"


def test_config_fingerprint_under_fips() -> None:
    """
    The fingerprint runs at import time, before any config is in effect, so an
    MD5 call here aborts startup outright on a FIPS-enabled host.
    """
    from superset.config import _config_fingerprint

    source = b"x = 1"

    with fips_restricted_hashlib():
        assert _config_fingerprint(source) == hashlib.sha256(source).hexdigest()[:12]


@pytest.mark.parametrize(
    "engine, function",
    [
        # State-changing sequence functions.
        *(("postgresql", f) for f in ("setval", "nextval")),
        # Table functions that read outside the configured database.
        *(
            ("clickhouse", f)
            for f in (
                "remote",
                "remoteSecure",
                "s3",
                "s3Cluster",
                "gcs",
                "oss",
                "file",
                "fileCluster",
                "hdfs",
                "hdfsCluster",
                "url",
                "urlCluster",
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
            )
        ),
        # Server file and directory functions.
        *(
            ("postgresql", f)
            for f in (
                "pg_stat_file",
                "pg_ls_logdir",
                "pg_ls_waldir",
                "pg_ls_tmpdir",
                "pg_ls_archive_statusdir",
                "pg_ls_logicalsnapdir",
                "pg_ls_logicalmapdir",
                "pg_ls_replslotdir",
                "pg_ls_summariesdir",
            )
        ),
        # Operating-system command UDFs.
        *(("mysql", f) for f in ("sys_exec", "sys_eval", "sys_get", "sys_set")),
        # Row-set providers.
        *(("mssql", f) for f in ("openrowset", "opendatasource", "openquery")),
        # JVM reflection functions.
        *(
            (engine, f)
            for engine in ("hive", "spark", "databricks")
            for f in ("reflect", "java_method", "try_reflect")
        ),
    ],
)
def test_default_disallowed_functions(engine: str, function: str) -> None:
    """
    Each entry is checked on its own so dropping one from ``config.py`` names
    the missing function instead of failing a whole-set comparison.
    """
    from superset.config import DISALLOWED_SQL_FUNCTIONS

    assert function in DISALLOWED_SQL_FUNCTIONS[engine]


@pytest.mark.parametrize(
    "engine, sql, expected",
    [
        ("postgresql", "SELECT * FROM pg_ls_waldir()", {"pg_ls_waldir"}),
        ("mysql", "SELECT sys_eval('x')", {"sys_eval"}),
        (
            "mssql",
            "SELECT * FROM OPENROWSET('a', 'b', 'SELECT 1')",
            {"openrowset"},
        ),
        ("mssql", "SELECT * FROM OPENQUERY(srv, 'SELECT 1')", {"openquery"}),
        (
            "clickhouse",
            "SELECT * FROM azureBlobStorage('a', 'b', 'c')",
            {"azureBlobStorage"},
        ),
        ("clickhouse", "SELECT * FROM deltaLake('a')", {"deltaLake"}),
        ("clickhouse", "SELECT * FROM icebergS3('a')", {"icebergS3"}),
        (
            "clickhouse",
            "SELECT * FROM icebergCluster('c', 'a')",
            {"icebergCluster"},
        ),
        (
            "clickhouse",
            "SELECT * FROM deltaLakeAzureCluster('c', 'a')",
            {"deltaLakeAzureCluster"},
        ),
        ("postgresql", "SELECT * FROM pg_ls_replslotdir('s')", {"pg_ls_replslotdir"}),
        ("mysql", "SELECT sys_get('HOME')", {"sys_get"}),
        ("hive", "SELECT reflect('a', 'b')", {"reflect"}),
        ("spark", "SELECT java_method('a', 'b')", {"java_method"}),
        ("databricks", "SELECT try_reflect('a', 'b')", {"try_reflect"}),
        ("databricks", "SELECT count(*) FROM t", set()),
    ],
)
def test_default_disallowed_functions_match_queries(
    engine: str, sql: str, expected: set[str]
) -> None:
    """
    The added defaults are matched in parsed queries for their engine, and an
    ordinary query is not.
    """
    from superset.config import DISALLOWED_SQL_FUNCTIONS
    from superset.sql.parse import SQLStatement

    assert (
        SQLStatement(sql, engine).get_disallowed_functions(
            DISALLOWED_SQL_FUNCTIONS[engine]
        )
        == expected
    )


@pytest.mark.parametrize(
    "engine", ["hologres", "redshift", "timescaledb", "yugabytedb"]
)
def test_postgres_compatible_engines_use_postgres_disallowed_functions(
    engine: str,
) -> None:
    """
    These specs derive from ``PostgresBaseEngineSpec``, whose ``engine`` is empty,
    so they do not inherit the ``postgresql`` entry and need one of their own.
    """
    from superset.config import DISALLOWED_SQL_FUNCTIONS
    from superset.db_engine_specs import get_engine_spec
    from superset.sql.parse import SQLScript

    postgres = DISALLOWED_SQL_FUNCTIONS["postgresql"]
    functions = get_engine_spec(engine).get_disallowed_sql_functions()
    assert functions == postgres
    # Copied, not aliased, so overriding one engine does not change the other.
    assert DISALLOWED_SQL_FUNCTIONS[engine] is not postgres

    # Matched in parsed queries too, not only listed.
    for function in sorted(postgres):
        script = SQLScript(f"SELECT {function}()", engine)
        assert script.get_disallowed_functions(functions) == {function}
    script = SQLScript("SELECT count(*) FROM t", engine)
    assert script.get_disallowed_functions(functions) == set()


@pytest.mark.parametrize(
    "engine",
    [
        "cockroachdb",
        "greenplum",
        "hologres",
        "redshift",
        "timescaledb",
        "yugabytedb",
    ],
)
def test_postgres_compatible_engines_use_postgres_disallowed_tables(
    engine: str,
) -> None:
    """
    ``DISALLOWED_SQL_TABLES`` is looked up by the spec's own ``engine`` name only,
    so these engines need an entry of their own here too.
    """
    from superset.config import DISALLOWED_SQL_TABLES
    from superset.db_engine_specs import get_engine_spec
    from superset.sql.parse import SQLScript

    postgres = DISALLOWED_SQL_TABLES["postgresql"]
    tables = DISALLOWED_SQL_TABLES.get(get_engine_spec(engine).engine, set())
    assert tables == postgres
    # Copied, not aliased, so overriding one engine does not change the other.
    assert tables is not postgres

    # Matched in parsed queries too, not only listed.
    for table in sorted(postgres):
        script = SQLScript(f"SELECT * FROM {table}", engine)  # noqa: S608
        assert script.get_disallowed_tables(tables, "public") == {table}
    # A user table sharing a name with an ``information_schema`` view is allowed.
    script = SQLScript("SELECT * FROM public.tables", engine)
    assert script.get_disallowed_tables(tables, "public") == set()


@pytest.mark.parametrize("function", ["currval", "lastval"])
def test_sequence_readers_not_disallowed(function: str) -> None:
    """
    ``currval`` and ``lastval`` only read the session's own value, and this
    denylist ignores ``allow_dml``, so listing them would refuse
    ``INSERT ...; SELECT currval(...)`` on DML-enabled databases.
    """
    from superset.config import DISALLOWED_SQL_FUNCTIONS

    assert function not in DISALLOWED_SQL_FUNCTIONS["postgresql"]


def test_mysql_disallowed_tables_cover_mariadb_credentials() -> None:
    """
    MariaDB 10.4+ stores credentials in ``mysql.global_priv``, with
    ``mysql.user`` a view over it, so both must be listed. The ``mariadb`` key
    mirrors ``mysql``, which ``test_mariadb.py`` covers.
    """
    from superset.config import DISALLOWED_SQL_TABLES

    assert {"mysql.user", "mysql.global_priv"} <= DISALLOWED_SQL_TABLES["mysql"]


def test_send_mime_email_uses_static_credentials(
    mocker: MockerFixture,
) -> None:
    """
    String SMTP_USER / SMTP_PASSWORD settings are used as-is to log in.
    """
    from email.mime.multipart import MIMEMultipart

    from superset.utils import core as utils

    smtp = mocker.patch("smtplib.SMTP")

    utils.send_mime_email(
        "from",
        ["to"],
        MIMEMultipart(),
        _smtp_config(SMTP_USER="static_user", SMTP_PASSWORD="static_pw"),  # noqa: S106
        dryrun=False,
    )

    smtp.return_value.login.assert_called_once_with("static_user", "static_pw")


def test_send_mime_email_callable_password_is_read_on_every_send(
    mocker: MockerFixture,
) -> None:
    """
    A callable SMTP_PASSWORD is called on every send, so a rotated password is
    used without a restart, while a string SMTP_USER is still used as-is.
    """
    from email.mime.multipart import MIMEMultipart

    from superset.utils import core as utils

    smtp = mocker.patch("smtplib.SMTP")
    password = mocker.Mock(side_effect=["old_pw", "new_pw"])
    config = _smtp_config(SMTP_USER="static_user", SMTP_PASSWORD=password)

    utils.send_mime_email("from", ["to"], MIMEMultipart(), config, dryrun=False)
    utils.send_mime_email("from", ["to"], MIMEMultipart(), config, dryrun=False)

    assert password.call_count == 2
    assert smtp.return_value.login.call_args_list == [
        mocker.call("static_user", "old_pw"),
        mocker.call("static_user", "new_pw"),
    ]


def test_send_mime_email_callable_user_and_password(
    mocker: MockerFixture,
) -> None:
    """
    SMTP_USER and SMTP_PASSWORD can both be callables.
    """
    from email.mime.multipart import MIMEMultipart

    from superset.utils import core as utils

    smtp = mocker.patch("smtplib.SMTP")

    utils.send_mime_email(
        "from",
        ["to"],
        MIMEMultipart(),
        _smtp_config(
            SMTP_USER=lambda: "dynamic_user",
            SMTP_PASSWORD=lambda: "dynamic_pw",
        ),
        dryrun=False,
    )

    smtp.return_value.login.assert_called_once_with("dynamic_user", "dynamic_pw")


def test_send_mime_email_callable_returning_empty_skips_login(
    mocker: MockerFixture,
) -> None:
    """
    A callable returning an empty password behaves like an empty string
    setting: the server is treated as unauthenticated and login is skipped.
    """
    from email.mime.multipart import MIMEMultipart

    from superset.utils import core as utils

    smtp = mocker.patch("smtplib.SMTP")

    utils.send_mime_email(
        "from",
        ["to"],
        MIMEMultipart(),
        _smtp_config(SMTP_USER="user", SMTP_PASSWORD=lambda: ""),
        dryrun=False,
    )

    smtp.return_value.login.assert_not_called()
    smtp.return_value.sendmail.assert_called_once()


def test_send_mime_email_callable_error_closes_connection(
    mocker: MockerFixture,
) -> None:
    """
    If a credentials callable raises, the error propagates without sending
    and the SMTP connection is still closed.
    """
    from email.mime.multipart import MIMEMultipart

    from superset.utils import core as utils

    smtp = mocker.patch("smtplib.SMTP")
    password = mocker.Mock(side_effect=RuntimeError("secret store unavailable"))

    with pytest.raises(RuntimeError, match="secret store unavailable"):
        utils.send_mime_email(
            "from",
            ["to"],
            MIMEMultipart(),
            _smtp_config(SMTP_USER="user", SMTP_PASSWORD=password),
            dryrun=False,
        )

    smtp.return_value.sendmail.assert_not_called()
    smtp.return_value.quit.assert_called_once_with()


def test_send_mime_email_dryrun_does_not_call_credentials(
    mocker: MockerFixture,
) -> None:
    """
    In dry-run mode no connection is opened, so credentials are never fetched.
    """
    from email.mime.multipart import MIMEMultipart

    from superset.utils import core as utils

    password = mocker.Mock(return_value="p")

    utils.send_mime_email(
        "from",
        ["to"],
        MIMEMultipart(),
        _smtp_config(SMTP_USER="u", SMTP_PASSWORD=password),
        dryrun=True,
    )

    password.assert_not_called()
