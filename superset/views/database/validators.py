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

from typing import Optional

from flask_babel import lazy_gettext as _
from marshmallow import ValidationError

from superset import security_manager
from superset.commands.database.exceptions import DatabaseInvalidError
from superset.databases.utils import make_url_safe
from superset.models.core import Database


def sqlalchemy_uri_validator(
    uri: str, exception: type[ValidationError] = ValidationError
) -> None:
    """
    Check if a user has submitted a valid SQLAlchemy URI
    """
    try:
        make_url_safe(uri.strip())
    except DatabaseInvalidError as ex:
        raise exception(
            [
                _(
                    "Invalid connection string, a valid string usually follows:"
                    "'DRIVER://USER:PASSWORD@DB-HOST/DATABASE-NAME'"
                    "<p>"
                    "Example:'postgresql://user:password@your-postgres-db/database'"
                    "</p>"
                )
            ]
        ) from ex


def schema_allows_file_upload(
    database: Database,
    schema: Optional[str],
    *,
    engine_resolved: bool = False,
) -> bool:
    if not database.allow_file_upload:
        return False
    if schemas := database.get_schema_access_for_file_upload():
        # The schema allow-list narrows where uploads may land; it does not by
        # itself grant write access to the connection. Require the same
        # ``can_access_database`` check as the no-allow-list branch below, so
        # the allow-list acts as an additional restriction on top of it rather
        # than a replacement for it.
        if not security_manager.can_access_database(database):
            return False
        if schema is None:
            return False
        if engine_resolved:
            # The engine may report its default schema in a different case
            # than the manually-inputted allow-list (e.g. ``PUBLIC`` vs
            # ``public``) — mirroring the ``upload_allowed`` filtering of the
            # database schemas endpoint. This is safe only because the write
            # then uses the engine-reported name itself, so the case-fold
            # cannot steer the upload to a different physical schema.
            return schema.lower() in {allowed.lower() for allowed in schemas}
        # User-supplied schemas match the allow-list exactly: on engines with
        # quoted, case-sensitive identifiers (e.g. PostgreSQL), ``PUBLIC`` and
        # ``public`` are distinct physical schemas, and case-folding here
        # would let an allow-list entry authorize uploads into its
        # case-variant sibling.
        return schema in schemas
    return security_manager.can_access_database(database)
