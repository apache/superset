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

from unittest.mock import MagicMock, Mock, patch

import pytest

from superset.commands.theme.exceptions import ThemeImportError
from superset.commands.theme.import_themes import import_theme
from superset.models.core import Theme


def _mock_existing(
    is_system: bool = False,
    is_system_default: bool = False,
    is_system_dark: bool = False,
) -> MagicMock:
    theme = MagicMock(spec=Theme)
    theme.id = 1
    theme.is_system = is_system
    theme.is_system_default = is_system_default
    theme.is_system_dark = is_system_dark
    return theme


@patch("superset.security_manager")
@patch("superset.db")
def test_import_theme_refuses_system_theme_overwrite(mock_db, mock_security_manager):
    """overwrite=True must not be able to replace a seeded system theme."""
    mock_security_manager.can_access.return_value = True
    existing = _mock_existing(is_system=True)
    mock_db.session.query.return_value.filter_by.return_value.first.return_value = (
        existing
    )

    config = {"uuid": "some-uuid", "theme_name": "hostile", "json_data": "{}"}

    with pytest.raises(ThemeImportError):
        import_theme(config, overwrite=True)


@patch("superset.security_manager")
@patch("superset.db")
def test_import_theme_refuses_system_default_overwrite(mock_db, mock_security_manager):
    """A non-admin overwrite=True must not replace the active default theme."""
    mock_security_manager.can_access.return_value = True
    # Use a regular Mock for is_admin to avoid AsyncMock auto-detection
    mock_security_manager.is_admin = Mock(return_value=False)
    existing = _mock_existing(is_system_default=True)
    mock_db.session.query.return_value.filter_by.return_value.first.return_value = (
        existing
    )

    config = {"uuid": "some-uuid", "theme_name": "hostile", "json_data": "{}"}

    with pytest.raises(ThemeImportError):
        import_theme(config, overwrite=True)


@patch("superset.security_manager")
@patch("superset.db")
def test_import_theme_refuses_system_dark_overwrite(mock_db, mock_security_manager):
    """A non-admin overwrite=True must not replace the active dark theme."""
    mock_security_manager.can_access.return_value = True
    # Use a regular Mock for is_admin to avoid AsyncMock auto-detection
    mock_security_manager.is_admin = Mock(return_value=False)
    existing = _mock_existing(is_system_dark=True)
    mock_db.session.query.return_value.filter_by.return_value.first.return_value = (
        existing
    )

    config = {"uuid": "some-uuid", "theme_name": "hostile", "json_data": "{}"}

    with pytest.raises(ThemeImportError):
        import_theme(config, overwrite=True)


@patch("superset.utils.core.get_user")
@patch("superset.security_manager")
@patch("superset.db")
def test_import_theme_admin_allows_system_default_overwrite(
    mock_db, mock_security_manager, mock_get_user
):
    """An admin overwrite=True may still replace the active default theme,
    mirroring UpdateThemeCommand's admin carve-out."""
    mock_security_manager.can_access.return_value = True
    # Use a regular Mock for is_admin to avoid AsyncMock auto-detection
    mock_security_manager.is_admin = Mock(return_value=True)
    mock_get_user.return_value = None
    existing = _mock_existing(is_system_default=True)
    mock_db.session.query.return_value.filter_by.return_value.first.return_value = (
        existing
    )

    config = {"uuid": "some-uuid", "theme_name": "updated", "json_data": "{}"}

    with patch("superset.models.core.Theme.import_from_dict") as mock_import_from_dict:
        mock_theme = MagicMock(spec=Theme)
        mock_theme.id = 1
        mock_import_from_dict.return_value = mock_theme

        result = import_theme(config, overwrite=True)

    assert result is mock_theme
    assert config["id"] == existing.id


@patch("superset.utils.core.get_user")
@patch("superset.security_manager")
@patch("superset.db")
def test_import_theme_admin_allows_system_dark_overwrite(
    mock_db, mock_security_manager, mock_get_user
):
    """An admin overwrite=True may still replace the active dark theme,
    mirroring UpdateThemeCommand's admin carve-out."""
    mock_security_manager.can_access.return_value = True
    # Use a regular Mock for is_admin to avoid AsyncMock auto-detection
    mock_security_manager.is_admin = Mock(return_value=True)
    mock_get_user.return_value = None
    existing = _mock_existing(is_system_dark=True)
    mock_db.session.query.return_value.filter_by.return_value.first.return_value = (
        existing
    )

    config = {"uuid": "some-uuid", "theme_name": "updated", "json_data": "{}"}

    with patch("superset.models.core.Theme.import_from_dict") as mock_import_from_dict:
        mock_theme = MagicMock(spec=Theme)
        mock_theme.id = 1
        mock_import_from_dict.return_value = mock_theme

        result = import_theme(config, overwrite=True)

    assert result is mock_theme
    assert config["id"] == existing.id


@patch("superset.utils.core.get_user")
@patch("superset.security_manager")
@patch("superset.db")
def test_import_theme_allows_regular_theme_overwrite(
    mock_db, mock_security_manager, mock_get_user
):
    """A regular (non-system) theme can still be overwritten as before."""
    mock_security_manager.can_access.return_value = True
    mock_get_user.return_value = None
    existing = _mock_existing()
    mock_db.session.query.return_value.filter_by.return_value.first.return_value = (
        existing
    )

    config = {"uuid": "some-uuid", "theme_name": "updated", "json_data": "{}"}

    with patch("superset.models.core.Theme.import_from_dict") as mock_import_from_dict:
        mock_theme = MagicMock(spec=Theme)
        mock_theme.id = 1
        mock_import_from_dict.return_value = mock_theme

        result = import_theme(config, overwrite=True)

    assert result is mock_theme
    assert config["id"] == existing.id


@patch("superset.utils.core.get_user")
@patch("superset.security_manager")
@patch("superset.db")
def test_import_theme_creator_with_empty_editors_overwrite_denied(
    mock_db, mock_security_manager, mock_get_user
):
    """An empty `editors` list means admin-only. If an admin removed the
    original creator as the sole editor, that creator must not be able to
    overwrite the theme via import (there is no `created_by_fk` fallback)."""
    mock_security_manager.can_access.return_value = True
    mock_security_manager.is_editor = Mock(return_value=False)
    mock_security_manager.is_admin = Mock(return_value=False)

    user = Mock()
    user.id = 42
    mock_get_user.return_value = user

    existing = _mock_existing()
    existing.created_by_fk = 42
    existing.editors = []
    mock_db.session.query.return_value.filter_by.return_value.first.return_value = (
        existing
    )

    config = {"uuid": "some-uuid", "theme_name": "hostile", "json_data": "{}"}

    with pytest.raises(ThemeImportError):
        import_theme(config, overwrite=True)

    assert existing.editors == []


@patch("superset.utils.core.get_user")
@patch("superset.security_manager")
@patch("superset.db")
def test_import_theme_revoked_creator_overwrite_denied(
    mock_db, mock_security_manager, mock_get_user
):
    """A creator who is no longer in a populated `editors` list can't
    overwrite the theme either."""
    mock_security_manager.can_access.return_value = True
    mock_security_manager.is_editor = Mock(return_value=False)
    mock_security_manager.is_admin = Mock(return_value=False)

    user = Mock()
    user.id = 42
    mock_get_user.return_value = user

    existing = _mock_existing()
    existing.created_by_fk = 42
    existing.editors = [Mock()]  # populated, but doesn't include `user`
    mock_db.session.query.return_value.filter_by.return_value.first.return_value = (
        existing
    )

    config = {"uuid": "some-uuid", "theme_name": "hostile", "json_data": "{}"}

    with pytest.raises(ThemeImportError):
        import_theme(config, overwrite=True)


@patch("superset.utils.core.get_user")
@patch("superset.security_manager")
@patch("superset.db")
def test_import_theme_non_creator_non_editor_overwrite_denied(
    mock_db, mock_security_manager, mock_get_user
):
    """A non-editor who didn't create the theme still can't overwrite it."""
    mock_security_manager.can_access.return_value = True
    mock_security_manager.is_editor = Mock(return_value=False)
    mock_security_manager.is_admin = Mock(return_value=False)

    user = Mock()
    user.id = 42
    mock_get_user.return_value = user

    existing = _mock_existing()
    existing.created_by_fk = 99
    existing.editors = []
    mock_db.session.query.return_value.filter_by.return_value.first.return_value = (
        existing
    )

    config = {"uuid": "some-uuid", "theme_name": "hostile", "json_data": "{}"}

    with pytest.raises(ThemeImportError):
        import_theme(config, overwrite=True)


@patch("superset.security_manager")
@patch("superset.db")
def test_import_theme_no_overwrite_returns_existing(mock_db, mock_security_manager):
    """Without overwrite=True, the existing theme is returned untouched."""
    mock_security_manager.can_access.return_value = True
    existing = _mock_existing(is_system_default=True)
    mock_db.session.query.return_value.filter_by.return_value.first.return_value = (
        existing
    )

    config = {"uuid": "some-uuid", "theme_name": "hostile", "json_data": "{}"}

    result = import_theme(config, overwrite=False)

    assert result is existing


def _load_imported_theme(json_data):
    from superset.themes.schemas import ImportV1ThemeSchema
    from superset.utils import json as superset_json

    loaded = ImportV1ThemeSchema().load(
        {
            "theme_name": "imported",
            "json_data": json_data,
            "uuid": "12345678-1234-5678-1234-567812345678",
            "version": "1.0.0",
        }
    )
    result = loaded["json_data"]
    return superset_json.loads(result) if isinstance(result, str) else result


@pytest.mark.parametrize("as_string", [False, True], ids=["dict", "string"])
def test_import_schema_sanitizes_json_data(as_string):
    """Both json_data shapes an import bundle may carry must be sanitized.

    The dict form was sanitized in place, but the string form only stashed
    the sanitized config in a context variable that nothing consumed, so
    the original unsanitized string was stored.
    """
    from copy import deepcopy

    from superset.utils import json as superset_json

    config = {
        "token": {
            "brandSpinnerSvg": (
                '<svg onload="alert(1)"><script>alert(2)</script></svg>'
            ),
            "brandSpinnerUrl": "javascript:alert(3)",
        }
    }
    json_data = superset_json.dumps(config) if as_string else deepcopy(config)

    result = _load_imported_theme(json_data)

    assert "script" not in result["token"]["brandSpinnerSvg"].lower()
    assert "onload" not in result["token"]["brandSpinnerSvg"].lower()
    assert result["token"]["brandSpinnerUrl"] == ""


def test_import_schema_keeps_clean_string_json_data():
    """A string config that needs no sanitization is loaded unchanged."""
    from superset.themes.schemas import ImportV1ThemeSchema
    from superset.utils import json as superset_json

    json_data = superset_json.dumps({"token": {"colorPrimary": "#123456"}})

    loaded = ImportV1ThemeSchema().load(
        {
            "theme_name": "imported",
            "json_data": json_data,
            "uuid": "12345678-1234-5678-1234-567812345678",
            "version": "1.0.0",
        }
    )

    assert loaded["json_data"] == json_data
