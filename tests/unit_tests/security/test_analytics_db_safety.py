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

from unittest.mock import patch

import pytest
from flask import current_app
from sqlalchemy.engine.url import URL

from superset.exceptions import SupersetSecurityException
from superset.security.analytics_db_safety import BLOCKLIST, check_sqlalchemy_uri


@pytest.mark.parametrize(
    "drivername",
    [
        "SQLite",
        "SQLITE+pysqlite",
        "DuckDB",
        "DuckDB+duckdb_engine",
        "Shillelagh",
        "SHILLELAGH+apsw",
    ],
)
def test_check_sqlalchemy_uri_blocks_mixed_case_dialects(drivername: str) -> None:
    """Blocked dialects are rejected regardless of drivername casing."""
    uri = URL.create(drivername=drivername)
    with pytest.raises(SupersetSecurityException):
        check_sqlalchemy_uri(uri)


def test_check_sqlalchemy_uri_does_not_mutate_blocklist() -> None:
    """Disabling ENABLE_SUPERSET_META_DB must not permanently mutate BLOCKLIST."""
    original_blocklist = set(BLOCKLIST)
    superset_uri = URL.create(drivername="superset")

    with patch(
        "superset.security.analytics_db_safety.feature_flag_manager.is_feature_enabled",
        return_value=False,
    ):
        with pytest.raises(SupersetSecurityException):
            check_sqlalchemy_uri(superset_uri)

    assert set(BLOCKLIST) == original_blocklist

    with patch(
        "superset.security.analytics_db_safety.feature_flag_manager.is_feature_enabled",
        return_value=True,
    ):
        check_sqlalchemy_uri(superset_uri)


def test_check_sqlalchemy_uri_blocks_mixed_case_superset_when_flag_off() -> None:
    """Mixed-case superset meta-db URIs are blocked when the flag is disabled."""
    superset_uri = URL.create(drivername="Superset")
    with patch(
        "superset.security.analytics_db_safety.feature_flag_manager.is_feature_enabled",
        return_value=False,
    ):
        with pytest.raises(SupersetSecurityException):
            check_sqlalchemy_uri(superset_uri)


def test_check_sqlalchemy_uri_allows_mixed_case_when_allowlisted() -> None:
    """An allowlisted dialect permits mixed-case driver names."""
    original = current_app.config.get("ALLOWED_UNSAFE_DB_DIALECTS")
    current_app.config["ALLOWED_UNSAFE_DB_DIALECTS"] = {"duckdb"}
    try:
        check_sqlalchemy_uri(URL.create(drivername="DuckDB"))
    finally:
        current_app.config["ALLOWED_UNSAFE_DB_DIALECTS"] = original
