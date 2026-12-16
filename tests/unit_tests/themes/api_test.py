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

import struct
from io import BytesIO
from typing import Any
from zipfile import is_zipfile, ZIP_DEFLATED, ZipFile

import pytest
from pytest_mock import MockerFixture

from superset import security_manager
from superset.commands.exceptions import CommandException
from superset.commands.theme.exceptions import (
    SystemThemeInUseError,
    ThemeDeleteFailedError,
)
from superset.themes.api import ThemeRestApi
from superset.themes.schemas import ThemePostSchema, ThemePutSchema
from superset.utils import json


class TestThemeRestApi:
    """Unit tests for ThemeRestApi class configuration"""

    def test_resource_name(self):
        """Test that resource name is set correctly"""
        assert ThemeRestApi.resource_name == "theme"

    def test_class_permission_name(self):
        """Test that class permission name is set correctly"""
        assert ThemeRestApi.class_permission_name == "Theme"

    def test_datamodel_configured(self):
        """Test that datamodel is configured with Theme model"""
        # The datamodel is configured in __init__ so we can't test it directly
        # but we can verify the configuration is correct
        assert hasattr(ThemeRestApi, "datamodel")

    def test_add_columns_configuration(self):
        """Test that add columns are configured correctly"""
        expected_columns = ["json_data", "theme_name"]
        assert ThemeRestApi.add_columns == expected_columns

    def test_edit_columns_configuration(self):
        """Test that edit columns match add columns"""
        assert ThemeRestApi.edit_columns == ThemeRestApi.add_columns

    def test_show_columns_configuration(self):
        """Test that show columns are configured correctly"""
        expected_columns = [
            "changed_on_delta_humanized",
            "changed_by.first_name",
            "changed_by.id",
            "changed_by.last_name",
            "created_by.first_name",
            "created_by.id",
            "created_by.last_name",
            "editors.id",
            "editors.label",
            "editors.type",
            "json_data",
            "id",
            "is_system",
            "is_system_default",
            "is_system_dark",
            "theme_name",
            "uuid",
        ]
        assert set(ThemeRestApi.show_columns) == set(expected_columns)

    def test_list_columns_configuration(self):
        """Test that list columns are configured correctly"""
        expected_columns = [
            "changed_on_delta_humanized",
            "changed_by.first_name",
            "changed_by.id",
            "changed_by.last_name",
            "changed_by_name",
            "created_on",
            "created_by.first_name",
            "created_by.id",
            "created_by.last_name",
            "editors.id",
            "editors.label",
            "editors.type",
            "json_data",
            "id",
            "is_system",
            "is_system_default",
            "is_system_dark",
            "theme_name",
            "uuid",
        ]
        assert set(ThemeRestApi.list_columns) == set(expected_columns)

    def test_order_columns_configuration(self):
        """Test that order columns are configured correctly"""
        expected_columns = ["theme_name"]
        assert ThemeRestApi.order_columns == expected_columns

    def test_openapi_spec_tag(self):
        """Test that OpenAPI spec tag is set correctly"""
        assert ThemeRestApi.openapi_spec_tag == "Themes"

    def test_bulk_delete_enabled(self):
        """Test that bulk delete is enabled"""
        # The bulk_delete method should be available
        assert hasattr(ThemeRestApi, "bulk_delete")
        assert callable(ThemeRestApi.bulk_delete)

    def test_custom_schemas_configured(self):
        """Test that custom schemas are properly configured"""
        api = ThemeRestApi()
        assert isinstance(api.add_model_schema, ThemePostSchema)
        assert isinstance(api.edit_model_schema, ThemePutSchema)

    def test_show_columns_include_new_fields(self):
        """Test that show columns include new is_system and uuid fields"""
        expected_new_fields = ["is_system", "uuid"]
        for field in expected_new_fields:
            assert field in ThemeRestApi.show_columns

    def test_list_columns_include_new_fields(self):
        """Test that list columns include new is_system and uuid fields"""
        expected_new_fields = ["is_system", "uuid"]
        for field in expected_new_fields:
            assert field in ThemeRestApi.list_columns

    def test_theme_post_schema_uses_sanitized_json_data(self):
        """Test that sanitized theme JSON is written back during load."""
        schema = ThemePostSchema()

        result = schema.load(
            {
                "theme_name": "test_theme",
                "json_data": json.dumps(
                    {
                        "token": {
                            "brandSpinnerUrl": "javascript:alert('xss')",
                            "colorPrimary": "#ff0000",
                        }
                    }
                ),
            }
        )

        assert json.loads(result["json_data"])["token"]["brandSpinnerUrl"] == ""

    def test_theme_put_schema_uses_sanitized_json_data(self):
        """Test that update schema also writes back sanitized theme JSON."""
        schema = ThemePutSchema()

        result = schema.load(
            {
                "theme_name": "test_theme",
                "json_data": json.dumps(
                    {
                        "token": {
                            "brandSpinnerUrl": "javascript:alert('xss')",
                            "colorPrimary": "#ff0000",
                        }
                    }
                ),
            }
        )

        assert json.loads(result["json_data"])["token"]["brandSpinnerUrl"] == ""


def test_import_theme_corrupt_member(
    client: Any,
    full_api_access: None,
) -> None:
    """
    A ZIP whose member has a corrupt deflate stream passes ``is_zipfile`` and
    opens fine, but fails when the member is read; the endpoint must return a
    422 instead of a 500.
    """
    buf = BytesIO()
    with ZipFile(buf, "w", compression=ZIP_DEFLATED) as bundle:
        bundle.writestr("bundle/themes/theme.yaml", "theme_name: test\n" * 20)
    data = bytearray(buf.getvalue())
    name_length, extra_length = struct.unpack("<HH", data[26:30])
    # 0xFF starts a deflate block with the reserved (invalid) block type
    data[30 + name_length + extra_length] = 0xFF
    assert is_zipfile(BytesIO(bytes(data)))

    response = client.post(
        "/api/v1/theme/import/",
        data={"formData": (BytesIO(bytes(data)), "corrupt.zip")},
        content_type="multipart/form-data",
    )

    assert response.status_code == 422
    assert response.json["errors"][0]["message"] == "Invalid or corrupted ZIP file"


@pytest.mark.parametrize(
    "exception",
    [SystemThemeInUseError(), ThemeDeleteFailedError()],
)
def test_delete_theme_returns_curated_message(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    exception: CommandException,
) -> None:
    """
    Theme delete errors carry fixed, translated messages, which are returned
    to the client as-is.
    """
    mocker.patch(
        "superset.themes.api.DeleteThemeCommand.run",
        side_effect=exception,
    )

    response = client.delete("/api/v1/theme/1")

    assert response.status_code == 422
    assert response.json["message"] == exception.message


@pytest.mark.parametrize(
    "method, url, command",
    [
        ("put", "/api/v1/theme/1/set_system_default", "SetSystemDefaultThemeCommand"),
        ("put", "/api/v1/theme/1/set_system_dark", "SetSystemDarkThemeCommand"),
        (
            "delete",
            "/api/v1/theme/unset_system_default",
            "ClearSystemDefaultThemeCommand",
        ),
        ("delete", "/api/v1/theme/unset_system_dark", "ClearSystemDarkThemeCommand"),
    ],
)
def test_system_theme_unexpected_error_is_logged_not_returned(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    method: str,
    url: str,
    command: str,
) -> None:
    """
    Unexpected errors in the system theme endpoints are logged server-side and
    the client gets a generic message instead of the raw exception text.
    """
    mocker.patch.object(security_manager, "is_admin", return_value=True)
    mocker.patch.dict(
        client.application.config, {"ENABLE_UI_THEME_ADMINISTRATION": True}
    )
    mocker.patch(
        f"superset.themes.api.{command}.run",
        side_effect=Exception("/internal/path secret detail"),
    )
    logger = mocker.patch("superset.themes.api.logger")

    response = getattr(client, method)(url)

    assert response.status_code == 422
    assert response.json["message"] == "An error occurred while processing the request."
    assert "secret" not in response.get_data(as_text=True)
    logger.exception.assert_called_once()
