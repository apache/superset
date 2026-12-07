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
"""Unit tests for ``ExternalMetadataSchema`` in superset/views/datasource/schemas.py.

``normalize_columns`` and ``always_filter_main_dttm`` are optional fields, so
omitting them from the payload must not crash the load: the schema's
``post_load`` hook used to index them unconditionally, raising ``KeyError``
(and an HTTP 500 from ``GET /datasource/external_metadata_by_name/``) whenever
a client left either one out.
"""

import pytest
from marshmallow import ValidationError

from superset.views.datasource.schemas import ExternalMetadataSchema

REQUIRED_FIELDS = {
    "datasource_type": "table",
    "database_name": "examples",
    "table_name": "wb_health_population",
}


def test_external_metadata_schema_only_required_fields() -> None:
    """Omitting both optional booleans loads with them set to ``None``."""
    result = ExternalMetadataSchema().load(REQUIRED_FIELDS)

    assert result["datasource_type"] == "table"
    assert result["database_name"] == "examples"
    assert result["table_name"] == "wb_health_population"
    assert result["catalog_name"] is None
    assert result["schema_name"] == ""
    assert result["normalize_columns"] is None
    assert result["always_filter_main_dttm"] is None


def test_external_metadata_schema_only_normalize_columns() -> None:
    """Omitting only ``always_filter_main_dttm`` must not raise ``KeyError``."""
    result = ExternalMetadataSchema().load(
        {**REQUIRED_FIELDS, "normalize_columns": True}
    )

    assert result["normalize_columns"] is True
    assert result["always_filter_main_dttm"] is None


def test_external_metadata_schema_only_always_filter_main_dttm() -> None:
    """Omitting only ``normalize_columns`` must not raise ``KeyError``."""
    result = ExternalMetadataSchema().load(
        {**REQUIRED_FIELDS, "always_filter_main_dttm": True}
    )

    assert result["normalize_columns"] is None
    assert result["always_filter_main_dttm"] is True


def test_external_metadata_schema_all_fields() -> None:
    """A complete payload keeps the supplied values."""
    result = ExternalMetadataSchema().load(
        {
            **REQUIRED_FIELDS,
            "catalog_name": "catalog",
            "schema_name": "public",
            "normalize_columns": True,
            "always_filter_main_dttm": False,
        }
    )

    assert result["catalog_name"] == "catalog"
    assert result["schema_name"] == "public"
    assert result["normalize_columns"] is True
    assert result["always_filter_main_dttm"] is False


def test_external_metadata_schema_explicit_nulls() -> None:
    """Explicit ``null`` for the optional booleans is accepted as ``None``."""
    result = ExternalMetadataSchema().load(
        {**REQUIRED_FIELDS, "normalize_columns": None, "always_filter_main_dttm": None}
    )

    assert result["normalize_columns"] is None
    assert result["always_filter_main_dttm"] is None


def test_external_metadata_schema_missing_required_field() -> None:
    """A missing required field is still a validation error, not a crash."""
    with pytest.raises(ValidationError):
        ExternalMetadataSchema().load({"datasource_type": "table"})
