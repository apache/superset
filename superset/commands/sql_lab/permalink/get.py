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
import logging
from typing import Optional

from flask_babel import gettext as __

from superset import security_manager
from superset.commands.dataset.exceptions import DatasetNotFoundError
from superset.commands.sql_lab.permalink.base import BaseSqlLabPermalinkCommand
from superset.daos.database import DatabaseDAO
from superset.daos.key_value import KeyValueDAO
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import SupersetSecurityException
from superset.key_value.exceptions import (
    KeyValueCodecDecodeException,
    KeyValueGetFailedError,
    KeyValueParseKeyError,
)
from superset.key_value.utils import decode_permalink_id
from superset.sqllab.permalink.exceptions import (
    SqlLabPermalinkGetFailedError,
    SqlLabPermalinkInvalidKeyError,
)
from superset.sqllab.permalink.types import SqlLabPermalinkValue

logger = logging.getLogger(__name__)


class GetSqlLabPermalinkCommand(BaseSqlLabPermalinkCommand):
    def __init__(self, key: str):
        self.key = key

    def run(self) -> Optional[SqlLabPermalinkValue]:
        self.validate()
        # Legacy `kv:<int>` keys (from the pre-permalink `keyvalue` table) are
        # no longer resolved here: that table has sequential integer primary
        # keys and no owner column, so any authenticated caller could
        # enumerate other users' saved editor state (SQL text and
        # connection/schema context) by incrementing the id. Such keys now
        # fall through to `decode_permalink_id` below, which rejects them
        # (they don't decode against the salted hashid scheme), leaving the
        # modern salted-hashid store as the only way to resolve a permalink.
        try:
            key = decode_permalink_id(self.key, salt=self.salt)
            value = KeyValueDAO.get_value(self.resource, key, self.codec)
            if value:
                self._check_access(value)
                return value
            return None
        except KeyValueParseKeyError as ex:
            raise SqlLabPermalinkInvalidKeyError() from ex
        except (
            DatasetNotFoundError,
            KeyValueCodecDecodeException,
            KeyValueGetFailedError,
        ) as ex:
            raise SqlLabPermalinkGetFailedError(message=ex.message) from ex

    @staticmethod
    def _check_access(value: SqlLabPermalinkValue) -> None:
        """
        Confirm the caller can reach the connection the stored editor state
        points at before returning it, consistent with the explore and
        dashboard permalink GET commands, which re-validate access to the
        chart and dashboard they resolve. The stored state carries the
        database id, catalog, schema and SQL text of another session, so
        resolution follows the same database / catalog / schema hierarchy
        SQL Lab uses to decide which connections a user may reach.
        """
        # ``skip_base_filter`` is required: the default lookup applies the
        # database access filter and would return ``None`` for a caller
        # without access, which must not be mistaken for "connection gone"
        # and allowed through. Access is decided explicitly below.
        database = DatabaseDAO.find_by_id(value["dbId"], skip_base_filter=True)
        if database is None:
            # The referenced connection no longer exists; nothing to resolve.
            return

        # Resolve a missing catalog to the connection's default, the same way
        # ``raise_for_access`` does, so a value stored with ``catalog=None``
        # is evaluated against the default catalog a caller may be scoped to
        # rather than skipping the catalog tier entirely.
        catalog = value.get("catalog") or database.get_default_catalog()
        schema = value.get("schema")
        schema_perm = security_manager.get_schema_perm(
            str(database.database_name), catalog, schema
        )
        if (
            security_manager.can_access_database(database)
            or (catalog and security_manager.can_access_catalog(database, catalog))
            or (
                schema_perm
                and security_manager.can_access_catalog_scoped(
                    database, "schema_access", schema_perm
                )
            )
        ):
            return

        raise SupersetSecurityException(
            SupersetError(
                error_type=SupersetErrorType.DATABASE_SECURITY_ACCESS_ERROR,
                message=__(
                    "You need access to the following database: %(name)s",
                    name=database.database_name,
                ),
                level=ErrorLevel.WARNING,
            )
        )

    def validate(self) -> None:
        pass
