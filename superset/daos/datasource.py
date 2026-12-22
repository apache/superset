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
import uuid
from typing import Any, cast, Union

from sqlalchemy import and_, func, literal, or_, select
from sqlalchemy.orm import joinedload, Query as ORMQuery
from sqlalchemy.sql import Select
from sqlalchemy.sql.elements import ColumnElement

from superset import db, security_manager
from superset.connectors.sqla import models as sqla_models
from superset.connectors.sqla.models import SqlaTable
from superset.daos.base import BaseDAO
from superset.daos.exceptions import (
    DatasourceNotFound,
    DatasourceTypeNotSupportedError,
    DatasourceValueIsIncorrect,
)
from superset.datasets.filters import dataset_certified_clause
from superset.models.sql_lab import Query, SavedQuery
from superset.semantic_layers.access import (
    is_semantic_layers_enabled,
    SemanticLayersDisabledError,
)
from superset.semantic_layers.models import SemanticLayer, SemanticView
from superset.subjects.models import sqlatable_editors
from superset.subjects.utils import get_user_subject_ids_subquery
from superset.utils.core import DatasourceType, get_user_id
from superset.utils.filters import get_dataset_access_filters

logger = logging.getLogger(__name__)

Datasource = Union[SqlaTable, Query, SavedQuery, SemanticView]


def _escape_ilike_fragment(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class DatasourceDAO(BaseDAO[Datasource]):
    sources: dict[Union[DatasourceType, str], type[Datasource]] = {
        DatasourceType.TABLE: SqlaTable,
        DatasourceType.QUERY: Query,
        DatasourceType.SAVEDQUERY: SavedQuery,
        DatasourceType.SEMANTIC_VIEW: SemanticView,
    }

    @classmethod
    def get_datasource(
        cls,
        datasource_type: Union[DatasourceType, str],
        database_id_or_uuid: int | str,
    ) -> Datasource:
        if (
            datasource_type == DatasourceType.SEMANTIC_VIEW
            and not is_semantic_layers_enabled()
        ):
            raise SemanticLayersDisabledError()

        if datasource_type not in cls.sources:
            raise DatasourceTypeNotSupportedError()

        model = cls.sources[datasource_type]

        if str(database_id_or_uuid).isdecimal():
            filter = model.id == int(database_id_or_uuid)
        else:
            try:
                uuid.UUID(str(database_id_or_uuid))  # uuid validation
                filter = model.uuid == database_id_or_uuid
            except ValueError as err:
                logger.warning(
                    "database_id_or_uuid %s isn't valid uuid", database_id_or_uuid
                )
                raise DatasourceValueIsIncorrect() from err

        datasource = (
            db.session.query(cls.sources[datasource_type]).filter(filter).one_or_none()
        )

        if not datasource:
            logger.warning(
                "Datasource not found datasource_type: %s, database_id_or_uuid: %s",
                datasource_type,
                database_id_or_uuid,
            )
            raise DatasourceNotFound()

        if isinstance(datasource, SavedQuery) and datasource.db_id is None:
            # A saved query with no associated database can't back a chart:
            # its perm/schema_perm/data properties all need `self.database`.
            # Reject it here with a controlled validation error instead of
            # letting callers hit an AttributeError further down the line.
            logger.warning(
                "SavedQuery %s has no associated database; refusing to use "
                "it as a chart datasource",
                database_id_or_uuid,
            )
            raise DatasourceNotFound()

        return datasource

    @classmethod
    def get_datasources_by_ids(
        cls, datasource_type: str, datasource_ids: set[int]
    ) -> dict[int, Datasource]:
        """Fetch typed integer references in one query; omit invalid/missing IDs."""
        if datasource_type not in cls.sources:
            raise DatasourceTypeNotSupportedError()
        ids: set[int] = {
            value for value in datasource_ids if type(value) is int and value > 0
        }
        if not ids:
            return {}
        model: type[Datasource] = cls.sources[datasource_type]
        query: ORMQuery[Datasource] = db.session.query(model)
        if model is Query:
            # Query.perm and schema checks read the database for every member.
            query = query.options(joinedload(Query.database))
        return {
            item.id: item
            for item in query.filter(model.id.in_(ids)).all()  # type: ignore[union-attr]
        }

    @staticmethod
    def _dataset_access_filter() -> ColumnElement[bool]:
        """Clause matching the datasets the current user's grants cover, plus
        the datasets the user edits.

        Editors see their own datasets regardless of datasource grants, as
        ``DatasourceFilter`` lists them for ``/api/v1/dataset/``:
        ``raise_for_access`` counts editorship as datasource access, so the
        list matches what the editor can already open. Guest-token principals
        are never editors (``is_editor``), so they get no editors leg.
        """
        access_filter = get_dataset_access_filters(SqlaTable)
        user_id = get_user_id()
        if not user_id or security_manager.is_guest_user():
            return access_filter
        # ``IN (subquery)`` rather than a join, so a dataset with several
        # matching editors still comes back once.
        edited = SqlaTable.__table__.c.id.in_(
            select(sqlatable_editors.c.table_id).where(
                sqlatable_editors.c.subject_id.in_(
                    get_user_subject_ids_subquery(user_id)
                )
            )
        )
        return or_(access_filter, edited)

    @staticmethod
    def build_dataset_query(
        name_filter: str | None,
        sql_filter: bool | None,
        database_id: int | None = None,
        schema_filter: str | None = None,
        editors_filter: int | None = None,
        changed_by_filter: int | None = None,
        certified_filter: bool | None = None,
    ) -> Select:
        """Build a SELECT for datasets, applying access and content filters.

        ``editors_filter`` is a ``Subject`` id (user, role or group), the same
        value the Editor dropdown sends to ``/api/v1/dataset/``.
        """
        ds_table = SqlaTable.__table__
        db_table = sqla_models.Database.__table__
        ds_q = select(
            ds_table.c.id.label("item_id"),
            literal("database").label("source_type"),
            ds_table.c.changed_on,
            ds_table.c.table_name,
            db_table.c.database_name.label("database_name"),
            ds_table.c.schema,
        ).select_from(ds_table)

        ds_q = ds_q.join(
            db_table,
            db_table.c.id == ds_table.c.database_id,
        )

        # ``build_dataset_query`` uses a Core ``select`` rather than an ORM
        # query, so the ``SoftDeleteMixin`` listener (which runs on
        # ``do_orm_execute``) does not append the visibility filter. Add it
        # explicitly here so soft-deleted datasets don't count toward the
        # combined datasource list, pagination totals, or count totals.
        # Deliberately NOT gated on the SOFT_DELETE flag (unlike the ORM
        # listener): always-hiding is the safer failure mode for this
        # aggregate listing, and the flag-independence is documented in
        # UPDATING.md's "flag-independent parts" list.
        ds_q = ds_q.where(ds_table.c.deleted_at.is_(None))

        if not security_manager.can_access_all_datasources():
            ds_q = ds_q.where(DatasourceDAO._dataset_access_filter())

        if name_filter:
            escaped = _escape_ilike_fragment(name_filter)
            ds_q = ds_q.where(SqlaTable.table_name.ilike(f"%{escaped}%", escape="\\"))

        if sql_filter is not None:
            if sql_filter:
                ds_q = ds_q.where(or_(SqlaTable.sql.is_(None), SqlaTable.sql == ""))
            else:
                ds_q = ds_q.where(and_(SqlaTable.sql.isnot(None), SqlaTable.sql != ""))

        if database_id is not None:
            ds_q = ds_q.where(SqlaTable.database_id == database_id)

        if schema_filter is not None:
            ds_q = ds_q.where(SqlaTable.schema == schema_filter)

        if editors_filter is not None:
            # ``IN (subquery)`` rather than a join: a dataset with several
            # editors must still come back once, and counts stay exact.
            ds_q = ds_q.where(
                ds_table.c.id.in_(
                    select(sqlatable_editors.c.table_id).where(
                        sqlatable_editors.c.subject_id == editors_filter
                    )
                )
            )

        if changed_by_filter is not None:
            ds_q = ds_q.where(ds_table.c.changed_by_fk == changed_by_filter)

        if certified_filter is not None:
            ds_q = ds_q.where(dataset_certified_clause(certified_filter))

        return ds_q

    @staticmethod
    def build_semantic_view_query(
        name_filter: str | None,
        semantic_layer_uuid: str | None = None,
        changed_by_filter: int | None = None,
    ) -> Select:
        """Build a SELECT for semantic views, applying name, layer and
        last-modified-by filters."""
        sv_table = SemanticView.__table__
        sv_q = select(
            sv_table.c.id.label("item_id"),
            literal("semantic_layer").label("source_type"),
            sv_table.c.changed_on,
            sv_table.c.name.label("table_name"),
            literal(None).label("database_name"),
            literal(None).label("schema"),
        ).select_from(sv_table)

        # A Core select escapes the soft-delete listener, so hide archived
        # views explicitly, as the dataset half does above.
        sv_q = sv_q.where(sv_table.c.deleted_at.is_(None))

        if not security_manager.can_access_all_datasources():
            perms = security_manager.user_view_menu_names("datasource_access")
            sv_q = sv_q.join(
                SemanticLayer.__table__,
                SemanticLayer.uuid == SemanticView.semantic_layer_uuid,
            )
            sv_q = sv_q.where(
                or_(SemanticView.perm.in_(perms), SemanticLayer.perm.in_(perms))
            )

        if name_filter:
            escaped = _escape_ilike_fragment(name_filter)
            sv_q = sv_q.where(SemanticView.name.ilike(f"%{escaped}%", escape="\\"))

        if semantic_layer_uuid is not None:
            sv_q = sv_q.where(SemanticView.semantic_layer_uuid == semantic_layer_uuid)

        if changed_by_filter is not None:
            sv_q = sv_q.where(sv_table.c.changed_by_fk == changed_by_filter)

        return sv_q

    @staticmethod
    def paginate_combined_query(
        combined: Any,
        order_column: str,
        order_direction: str,
        page: int,
        page_size: int,
    ) -> tuple[int, list[Any]]:
        """Count, sort, and paginate the combined dataset/semantic-view query."""
        sort_col_map = {
            "changed_on": "changed_on",
            "changed_on_delta_humanized": "changed_on",
            "table_name": "table_name",
            "database.database_name": "database_name",
            "schema": "schema",
        }
        if order_column not in sort_col_map:
            raise ValueError(f"Invalid order column: {order_column}")
        sort_col_name = sort_col_map[order_column]

        total_count = (
            db.session.execute(select(func.count()).select_from(combined)).scalar() or 0
        )

        sort_col = combined.c[sort_col_name]
        ordered_col = sort_col.desc() if order_direction == "desc" else sort_col.asc()

        # None of the sortable columns is unique across the union (a dataset
        # and a semantic view may share a name, two datasets may share a
        # changed_on), so offset pagination needs a total order or rows can
        # repeat or vanish at page boundaries.
        rows = db.session.execute(
            select(combined.c.item_id, combined.c.source_type)
            .order_by(ordered_col, combined.c.source_type, combined.c.item_id)
            .offset(page * page_size)
            .limit(page_size)
        ).fetchall()

        return total_count, rows

    @staticmethod
    def fetch_datasets_by_ids(ids: list[int]) -> dict[int, SqlaTable]:
        """Fetch SqlaTable objects by id with relationships eager-loaded."""
        if not ids:
            return {}
        objs = (
            db.session.query(SqlaTable)
            .options(
                joinedload(SqlaTable.database),
                joinedload(SqlaTable.editors),
                joinedload(SqlaTable.changed_by),
            )
            .filter(cast(Any, SqlaTable.id).in_(ids))
            .all()
        )
        return {obj.id: obj for obj in objs}

    @staticmethod
    def fetch_semantic_views_by_ids(ids: list[int]) -> dict[int, SemanticView]:
        """Fetch SemanticView objects by id with relationships eager-loaded."""
        if not ids:
            return {}
        objs = (
            db.session.query(SemanticView)
            .options(
                joinedload(SemanticView.changed_by),
                joinedload(SemanticView.created_by),
                joinedload(SemanticView.semantic_layer),
            )
            .filter(cast(Any, SemanticView.id).in_(ids))
            .all()
        )
        return {obj.id: obj for obj in objs}
