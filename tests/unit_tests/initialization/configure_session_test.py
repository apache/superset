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

from unittest.mock import patch

import pytest
from flask import Flask, session

from superset.extensions import db

SQLALCHEMY_SESSIONS = {"SESSION_SERVER_SIDE": True, "SESSION_TYPE": "sqlalchemy"}


def save_session(app: Flask) -> str:
    """Save a session in its own request and return its cookie."""
    with app.test_request_context():
        session["key"] = "value"
        response = app.make_response("")
        app.session_interface.save_session(app, session, response)
    return response.headers["Set-Cookie"]


@pytest.mark.parametrize(
    "app",
    [SQLALCHEMY_SESSIONS, {**SQLALCHEMY_SESSIONS, "SESSION_TYPE": "SQLAlchemy"}],
    indirect=True,
)
def test_sqlalchemy_sessions_use_the_metadata_database(app: Flask) -> None:
    cookie = save_session(app)

    with app.test_request_context(headers={"Cookie": cookie}):
        assert session["key"] == "value"
        assert app.config["SESSION_SQLALCHEMY"].engine.url == db.engine.url
        assert app.extensions["sqlalchemy"] is db


@pytest.mark.parametrize("app", [SQLALCHEMY_SESSIONS], indirect=True)
def test_saving_a_session_keeps_db_session_uncommitted(app: Flask) -> None:
    from superset.models.core import CssTemplate

    with app.app_context():
        template = CssTemplate(template_name="unsaved")
        db.session.add(template)
        try:
            save_session(app)
            assert template in db.session.new
        finally:
            db.session.rollback()


@pytest.mark.parametrize("app", [SQLALCHEMY_SESSIONS], indirect=True)
def test_connection_is_released_after_reading_a_session(app: Flask) -> None:
    cookie = save_session(app)
    store = app.config["SESSION_SQLALCHEMY"].session

    with app.test_request_context(headers={"Cookie": cookie}):
        assert store.registry.has()
        app.preprocess_request()
        assert not store.registry.has()


@pytest.mark.parametrize("app", [SQLALCHEMY_SESSIONS], indirect=True)
def test_celery_workers_do_not_share_session_connections(app: Flask) -> None:
    # Importing the module creates an app
    with patch("superset.create_app", return_value=app):
        from superset.tasks import celery_app

    with app.app_context():
        engine = app.config["SESSION_SQLALCHEMY"].engine
        inherited_pool = engine.pool

        with patch.object(celery_app, "flask_app", app):
            celery_app.reset_db_connection_pool()

        assert engine.pool is not inherited_pool
