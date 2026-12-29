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
"""Tests for server-side sessions set up during app initialization."""

from collections.abc import Iterator

import pytest
from flask import Flask, session

from superset.extensions import db


@pytest.fixture(autouse=True)
def remove_sessions_table() -> Iterator[None]:
    """Let the next app define the table again, also after a failed test."""
    yield
    if (table := db.metadata.tables.get("sessions")) is not None:
        db.metadata.remove(table)


@pytest.mark.parametrize(
    "app",
    [
        {"SESSION_SERVER_SIDE": True, "SESSION_TYPE": "sqlalchemy"},
        {"SESSION_SERVER_SIDE": True, "SESSION_TYPE": "SQLAlchemy"},
    ],
    indirect=True,
)
def test_sqlalchemy_sessions_use_the_metadata_database(app: Flask) -> None:
    with app.test_request_context():
        session["key"] = "value"
        response = app.make_response("")
        app.session_interface.save_session(app, session, response)

    with app.test_request_context(headers={"Cookie": response.headers["Set-Cookie"]}):
        assert session["key"] == "value"

    assert "sessions" in db.metadata.tables
