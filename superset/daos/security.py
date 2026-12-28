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

from sqlalchemy import delete, select

from superset.connectors.sqla.models import (
    RLSFilterTables,
    RowLevelSecurityFilter,
    SqlaTable,
)
from superset.daos.base import BaseDAO
from superset.extensions import db


class RLSDAO(BaseDAO[RowLevelSecurityFilter]):
    @staticmethod
    def find_tables(rule_ids: list[int]) -> list[SqlaTable]:
        """
        Return every dataset the given rules reference, archived ones included.

        ``RowLevelSecurityFilter.tables`` hides soft-deleted datasets, so it
        cannot be used for checks that must cover everything a rule names.

        :param rule_ids: RLS rule ids
        :return: the referenced datasets
        """
        from superset.models.helpers import (  # pylint: disable=import-outside-toplevel
            skip_visibility_filter,
        )

        referenced = select(RLSFilterTables.c.table_id).where(
            RLSFilterTables.c.rls_filter_id.in_(rule_ids)
        )
        with skip_visibility_filter(db.session, SqlaTable):
            return (
                db.session.query(SqlaTable).filter(SqlaTable.id.in_(referenced)).all()  # type: ignore[attr-defined,unused-ignore]
            )

    @staticmethod
    def get_tables(rule: RowLevelSecurityFilter) -> list[SqlaTable]:
        """Return every dataset bound to the rule, including archived ones."""
        return RLSDAO.find_tables([rule.id])

    @classmethod
    def hard_delete(cls, items: list[RowLevelSecurityFilter]) -> None:
        """
        Delete the rules together with all of their dataset associations.

        ``RowLevelSecurityFilter.tables`` hides soft-deleted datasets, so the
        ORM would leave their ``rls_filter_tables`` rows behind and the foreign
        key would refuse the delete. Remove every association row directly,
        then expire the collection so the ORM does not try to delete the same
        rows again.

        :param items: The rules to delete
        """
        if rule_ids := [item.id for item in items]:
            db.session.execute(
                delete(RLSFilterTables).where(
                    RLSFilterTables.c.rls_filter_id.in_(rule_ids)
                )
            )
        # Required: a still-loaded collection would make the flush delete the
        # live association rows a second time and raise StaleDataError.
        for item in items:
            db.session.expire(item, ["tables"])
        super().hard_delete(items)
