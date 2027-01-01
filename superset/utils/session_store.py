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
from flask import Flask
from flask_sqlalchemy import SQLAlchemy

from superset.utils.core import pessimistic_connection_handling


class SessionStoreSQLAlchemy(SQLAlchemy):
    """
    Stores server-side sessions in the metadata database.

    Saving a session commits, so this keeps the sessions apart from `db.session`.
    It also has its own connection pool: a request still holds its `db` connection
    when the session is saved, and taking a second one from the same pool can
    leave all requests waiting for each other.
    """

    def init_app(self, app: Flask) -> None:
        # Flask-SQLAlchemy allows only one registered extension per app. Keep `db`.
        db = app.extensions.pop("sqlalchemy")
        try:
            super().init_app(app)
        finally:
            app.extensions["sqlalchemy"] = db

        with app.app_context():
            pessimistic_connection_handling(self.engine)

        # Don't keep the connection that read the session for the whole request.
        app.before_request(self.session.remove)
