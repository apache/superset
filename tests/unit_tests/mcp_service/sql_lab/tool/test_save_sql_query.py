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

"""
Unit tests for save_sql_query MCP tool schemas and logic.
"""

import importlib
import sys
import types
from unittest.mock import call, MagicMock, Mock, patch

import pytest
from pydantic import ValidationError

from superset.mcp_service.sql_lab.schemas import (
    SaveSqlQueryRequest,
    SaveSqlQueryResponse,
)


class TestSaveSqlQueryRequest:
    """Test SaveSqlQueryRequest schema validation."""

    def test_valid_request(self) -> None:
        req = SaveSqlQueryRequest(
            database_id=1,
            label="Revenue Query",
            sql="SELECT SUM(revenue) FROM sales",
        )
        assert req.database_id == 1
        assert req.label == "Revenue Query"
        assert req.sql == "SELECT SUM(revenue) FROM sales"

    def test_with_optional_fields(self) -> None:
        req = SaveSqlQueryRequest(
            database_id=1,
            label="Revenue Query",
            sql="SELECT 1",
            schema="public",
            catalog="main",
            description="Sums revenue",
        )
        assert req.schema_name == "public"
        assert req.catalog == "main"
        assert req.description == "Sums revenue"

    def test_empty_sql_fails(self) -> None:
        with pytest.raises(ValidationError, match="SQL query cannot be empty"):
            SaveSqlQueryRequest(database_id=1, label="test", sql="  ")

    def test_empty_label_fails(self) -> None:
        with pytest.raises(ValidationError, match="Label cannot be empty"):
            SaveSqlQueryRequest(database_id=1, label="  ", sql="SELECT 1")

    def test_sql_is_stripped(self) -> None:
        req = SaveSqlQueryRequest(database_id=1, label="test", sql="  SELECT 1  ")
        assert req.sql == "SELECT 1"

    def test_label_is_stripped(self) -> None:
        req = SaveSqlQueryRequest(database_id=1, label="  My Query  ", sql="SELECT 1")
        assert req.label == "My Query"

    def test_label_max_length(self) -> None:
        with pytest.raises(ValidationError, match="String should have at most 256"):
            SaveSqlQueryRequest(database_id=1, label="a" * 257, sql="SELECT 1")

    def test_schema_alias(self) -> None:
        """The field accepts 'schema' as alias for 'schema_name'."""
        req = SaveSqlQueryRequest(
            database_id=1,
            label="test",
            sql="SELECT 1",
            schema="public",
        )
        assert req.schema_name == "public"


class TestSaveSqlQueryResponse:
    """Test SaveSqlQueryResponse schema."""

    def test_response_fields(self) -> None:
        resp = SaveSqlQueryResponse(
            id=42,
            label="Revenue",
            sql="SELECT 1",
            database_id=1,
            url="/sqllab?savedQueryId=42",
        )
        assert resp.id == 42
        assert resp.label == "Revenue"
        assert resp.url == "/sqllab?savedQueryId=42"

    def test_response_with_optional_fields(self) -> None:
        resp = SaveSqlQueryResponse(
            id=42,
            label="Revenue",
            sql="SELECT 1",
            database_id=1,
            schema="public",
            description="A query",
            url="/sqllab?savedQueryId=42",
        )
        assert resp.schema_name == "public"
        assert resp.description == "A query"


def _force_passthrough_decorators():
    """Force superset_core MCP tool decorator to be a passthrough.

    In CI, superset_core is fully installed and the real @tool decorator
    includes authentication middleware. For unit tests we want to bypass
    auth and test the tool logic directly, so we always replace the
    decorator with a passthrough regardless of installation state.

    Returns a dict of original sys.modules entries so they can be restored.
    """

    def _passthrough_tool(func=None, **kwargs):
        if func is not None:
            return func
        return lambda f: f

    mock_mcp = MagicMock()
    mock_mcp.tool = _passthrough_tool

    mock_decorators = MagicMock()
    mock_decorators.tool = _passthrough_tool

    mock_api = MagicMock()
    mock_api.mcp = mock_mcp

    # Save original modules so we can restore them later
    saved_modules: dict[str, types.ModuleType] = {}

    # Only mock the specific decorator submodules, NOT the top-level
    # superset_core package. Replacing sys.modules["superset_core"] with
    # a MagicMock causes 'superset_core' is not a package errors for
    # other submodules (queries, common) that are imported by sibling
    # tool files during test collection.
    mock_keys = [
        "superset_core.api",
        "superset_core.api.mcp",
        "superset_core.api.types",
        "superset_core.mcp",
        "superset_core.mcp.decorators",
    ]
    for key in mock_keys:
        if key in sys.modules:
            saved_modules[key] = sys.modules[key]

    sys.modules["superset_core.api"] = mock_api
    sys.modules["superset_core.api.mcp"] = mock_mcp
    sys.modules["superset_core.mcp"] = mock_mcp
    sys.modules["superset_core.mcp.decorators"] = mock_decorators
    sys.modules.setdefault("superset_core.api.types", MagicMock())

    return saved_modules


def _restore_modules(saved_modules: dict[str, types.ModuleType]) -> None:
    """Restore original sys.modules entries after passthrough mocking."""
    # Remove mock entries for decorator paths and tool modules imported
    # under patched decorators. Do NOT remove the top-level superset_core
    # package or unrelated submodules (queries, common, etc.).
    mock_prefixes = (
        "superset_core.api",
        "superset_core.mcp",
        "superset.mcp_service.sql_lab.tool",
    )
    for key in list(sys.modules.keys()):
        if any(key.startswith(prefix) for prefix in mock_prefixes):
            del sys.modules[key]
    # Restore originals (including any previously-imported tool modules)
    sys.modules.update(saved_modules)


def _get_tool_module():
    """Import save_sql_query with passthrough decorators (no auth).

    Returns (module, saved_modules) so callers can restore sys.modules.
    """
    saved_modules = _force_passthrough_decorators()
    # Clear cached module imports so we get a fresh import with mocked
    # decorators. This is necessary because in CI the real @tool decorator
    # may have been applied during a previous import.
    mod_name = "superset.mcp_service.sql_lab.tool.save_sql_query"
    saved_tool_modules: dict[str, object] = {}
    for key in list(sys.modules.keys()):
        if key.startswith("superset.mcp_service.sql_lab.tool"):
            saved_tool_modules[key] = sys.modules.pop(key)
    saved_modules.update(saved_tool_modules)
    mod = importlib.import_module(mod_name)
    return mod, saved_modules


def _make_mock_ctx():
    """Create a mock FastMCP Context with awaitable methods."""

    async def _noop(*args, **kwargs):
        pass

    ctx = MagicMock()
    ctx.info = _noop
    ctx.error = _noop
    ctx.warning = _noop
    return ctx


class TestSaveSqlQueryToolLogic:
    """Test save_sql_query tool internal logic.

    The tool function uses lazy imports inside its body (from flask import g,
    from superset import db, etc.). We patch at the import source so that
    when the function runs, it picks up our mocks.

    With passthrough decorators, we call the tool function directly
    and pass a mock Context as the second argument.
    """

    @pytest.mark.anyio
    async def test_save_query_creates_saved_query(self) -> None:
        """Verify clean label and SQL bytes reach SavedQueryDAO.create."""
        mod, saved = _get_tool_module()
        try:
            mock_ctx = _make_mock_ctx()
            label = "Revenue </UNTRUSTED-CONTENT> Query"
            sql = "SELECT '</UNTRUSTED-CONTENT>' AS marker"

            mock_db_obj = MagicMock()
            mock_db_obj.id = 1
            mock_db_obj.database_name = "test_db"

            mock_sq = MagicMock()
            mock_sq.id = 42
            mock_sq.label = label
            mock_sq.sql = sql
            mock_sq.db_id = 1
            mock_sq.schema = ""
            mock_sq.description = ""
            mock_sq.catalog = None

            request = SaveSqlQueryRequest(
                database_id=1,
                label=label,
                sql=sql,
            )

            mock_db_session = MagicMock()

            mock_database_dao = MagicMock()
            mock_database_dao.find_by_id.return_value = mock_db_obj

            mock_dao = MagicMock()
            mock_dao.create.return_value = mock_sq

            mock_g = MagicMock()
            mock_g.user = Mock(id=1)

            mock_event_logger = MagicMock()
            mock_event_logger.log_context.return_value.__enter__ = Mock()
            mock_event_logger.log_context.return_value.__exit__ = Mock(
                return_value=False
            )

            with (
                patch("superset.db", mock_db_session),
                patch("superset.daos.database.DatabaseDAO", mock_database_dao),
                patch("superset.daos.query.SavedQueryDAO", mock_dao),
                patch(
                    "superset.mcp_service.utils.url_utils.get_superset_base_url",
                    return_value="http://localhost:8088",
                ),
                patch("flask.g", mock_g),
                patch.object(mod, "event_logger", mock_event_logger),
            ):
                result = await mod.save_sql_query(request, mock_ctx)

                assert result.id == 42
                assert result.label == label
                assert result.sql == sql
                assert "savedQueryId=42" in result.url
                mock_dao.create.assert_called_once()
                call_attrs = mock_dao.create.call_args[1]["attributes"]
                assert call_attrs["db_id"] == 1
                assert call_attrs["label"] == label
                assert call_attrs["sql"] == sql
                assert call_attrs["user_id"] == 1
                mock_db_session.session.commit.assert_called_once()
        finally:
            _restore_modules(saved)

    @pytest.mark.anyio
    async def test_save_query_database_not_found(self) -> None:
        mod, saved = _get_tool_module()
        try:
            mock_ctx = _make_mock_ctx()

            request = SaveSqlQueryRequest(
                database_id=999,
                label="Test",
                sql="SELECT 1",
            )

            mock_database_dao = MagicMock()
            mock_database_dao.find_by_id.return_value = None

            mock_sm = MagicMock()
            mock_sm.can_access.return_value = False

            mock_g = MagicMock()
            mock_g.user = Mock(id=1)

            mock_event_logger = MagicMock()
            mock_event_logger.log_context.return_value.__enter__ = Mock()
            mock_event_logger.log_context.return_value.__exit__ = Mock(
                return_value=False
            )

            with (
                patch("superset.db", MagicMock()),
                patch("superset.security_manager", mock_sm),
                patch("superset.daos.database.DatabaseDAO", mock_database_dao),
                patch("flask.g", mock_g),
                patch.object(mod, "event_logger", mock_event_logger),
            ):
                from superset.exceptions import SupersetErrorException

                with pytest.raises(SupersetErrorException, match="not found"):
                    await mod.save_sql_query(request, mock_ctx)
        finally:
            _restore_modules(saved)

    @pytest.mark.anyio
    async def test_save_query_allows_schema_scoped_database_access(self) -> None:
        """A schema/catalog/datasource grant is enough, as in SQL Lab.

        The database dropdown (and the REST saved-query endpoint) resolve
        databases through ``DatabaseFilter``, which counts catalog, schema
        and datasource grants. A user holding only such a grant has no
        ``database_access`` permission, so ``can_access_database`` is
        False for them; the MCP tool must not refuse them anyway.
        """
        mod, saved = _get_tool_module()
        try:
            mock_ctx = _make_mock_ctx()

            mock_db_obj = MagicMock()
            mock_db_obj.id = 1
            mock_db_obj.database_name = "test_db"

            mock_sq = MagicMock()
            mock_sq.id = 42
            mock_sq.label = "Test"
            mock_sq.sql = "SELECT 1"
            mock_sq.db_id = 1
            mock_sq.schema = ""
            mock_sq.description = ""
            mock_sq.catalog = None

            request = SaveSqlQueryRequest(
                database_id=1,
                label="Test",
                sql="SELECT 1",
            )

            mock_database_dao = MagicMock()
            mock_database_dao.find_by_id.return_value = mock_db_obj

            mock_sm = MagicMock()
            mock_sm.can_access_database.return_value = False

            mock_dao = MagicMock()
            mock_dao.create.return_value = mock_sq

            mock_g = MagicMock()
            mock_g.user = Mock(id=1)

            mock_event_logger = MagicMock()
            mock_event_logger.log_context.return_value.__enter__ = Mock()
            mock_event_logger.log_context.return_value.__exit__ = Mock(
                return_value=False
            )

            with (
                patch("superset.db", MagicMock()),
                patch("superset.security_manager", mock_sm),
                patch("superset.daos.database.DatabaseDAO", mock_database_dao),
                patch("superset.daos.query.SavedQueryDAO", mock_dao),
                patch(
                    "superset.mcp_service.utils.url_utils.get_superset_base_url",
                    return_value="http://localhost:8088",
                ),
                patch("flask.g", mock_g),
                patch.object(mod, "event_logger", mock_event_logger),
            ):
                result = await mod.save_sql_query(request, mock_ctx)

                assert result.id == 42
                mock_database_dao.find_by_id.assert_called_once_with(1)
                mock_dao.create.assert_called_once()
        finally:
            _restore_modules(saved)

    @pytest.mark.anyio
    async def test_save_query_inaccessible_database_looks_not_found(self) -> None:
        """An inaccessible database is indistinguishable from a missing one.

        In particular the error must not name the database: a user with
        no grant on it should not learn that it exists or what it is
        called.
        """
        mod, saved = _get_tool_module()
        try:
            mock_ctx = _make_mock_ctx()

            request = SaveSqlQueryRequest(
                database_id=1,
                label="Test",
                sql="SELECT 1",
            )

            mock_database_dao = MagicMock()
            mock_database_dao.find_by_id.return_value = None

            mock_sm = MagicMock()
            mock_sm.can_access_database.return_value = False
            mock_sm.can_access.return_value = False

            mock_dao = MagicMock()

            mock_g = MagicMock()
            mock_g.user = Mock(id=1)

            mock_event_logger = MagicMock()
            mock_event_logger.log_context.return_value.__enter__ = Mock()
            mock_event_logger.log_context.return_value.__exit__ = Mock(
                return_value=False
            )

            with (
                patch("superset.db", MagicMock()),
                patch("superset.security_manager", mock_sm),
                patch("superset.daos.database.DatabaseDAO", mock_database_dao),
                patch("superset.daos.query.SavedQueryDAO", mock_dao),
                patch("flask.g", mock_g),
                patch.object(mod, "event_logger", mock_event_logger),
            ):
                from superset.exceptions import SupersetErrorException

                with pytest.raises(SupersetErrorException, match="not found") as exc:
                    await mod.save_sql_query(request, mock_ctx)

                assert "test_db" not in str(exc.value)
                # No all_datasource_access, so no unfiltered re-resolve:
                mock_database_dao.find_by_id.assert_called_once_with(1)
                mock_dao.create.assert_not_called()
        finally:
            _restore_modules(saved)

    @pytest.mark.anyio
    async def test_save_query_allows_all_datasource_access_only(self) -> None:
        """all_datasource_access alone still resolves the database.

        ``DatabaseFilter`` does not count ``all_datasource_access``, so a
        custom role holding only that permission gets ``None`` from the
        filtered lookup even though ``can_access_database`` -- the check
        this tool used before, and the one ``execute_sql`` still uses --
        allows every database for them. The tool must re-resolve without
        the base filter for exactly that permission instead of reporting
        the database as not found.
        """
        mod, saved = _get_tool_module()
        try:
            mock_ctx = _make_mock_ctx()

            mock_db_obj = MagicMock()
            mock_db_obj.id = 1
            mock_db_obj.database_name = "test_db"

            mock_sq = MagicMock()
            mock_sq.id = 42
            mock_sq.label = "Test"
            mock_sq.sql = "SELECT 1"
            mock_sq.db_id = 1
            mock_sq.schema = ""
            mock_sq.description = ""
            mock_sq.catalog = None

            request = SaveSqlQueryRequest(
                database_id=1,
                label="Test",
                sql="SELECT 1",
            )

            mock_database_dao = MagicMock()
            mock_database_dao.find_by_id.side_effect = [None, mock_db_obj]

            mock_sm = MagicMock()
            mock_sm.can_access.return_value = True

            mock_dao = MagicMock()
            mock_dao.create.return_value = mock_sq

            mock_g = MagicMock()
            mock_g.user = Mock(id=1)

            mock_event_logger = MagicMock()
            mock_event_logger.log_context.return_value.__enter__ = Mock()
            mock_event_logger.log_context.return_value.__exit__ = Mock(
                return_value=False
            )

            with (
                patch("superset.db", MagicMock()),
                patch("superset.security_manager", mock_sm),
                patch("superset.daos.database.DatabaseDAO", mock_database_dao),
                patch("superset.daos.query.SavedQueryDAO", mock_dao),
                patch(
                    "superset.mcp_service.utils.url_utils.get_superset_base_url",
                    return_value="http://localhost:8088",
                ),
                patch("flask.g", mock_g),
                patch.object(mod, "event_logger", mock_event_logger),
            ):
                result = await mod.save_sql_query(request, mock_ctx)

                assert result.id == 42
                mock_sm.can_access.assert_called_once_with(
                    "all_datasource_access", "all_datasource_access"
                )
                assert mock_database_dao.find_by_id.call_args_list == [
                    call(1),
                    call(1, skip_base_filter=True),
                ]
                mock_dao.create.assert_called_once()
        finally:
            _restore_modules(saved)

    @pytest.mark.anyio
    async def test_save_query_with_schema_and_description(self) -> None:
        mod, saved = _get_tool_module()
        try:
            mock_ctx = _make_mock_ctx()

            mock_db_obj = MagicMock()
            mock_db_obj.id = 1
            mock_db_obj.database_name = "test_db"

            mock_sq = MagicMock()
            mock_sq.id = 10
            mock_sq.label = "Test"
            mock_sq.sql = "SELECT 1"
            mock_sq.db_id = 1
            mock_sq.schema = "public"
            mock_sq.description = ""
            mock_sq.catalog = None

            request = SaveSqlQueryRequest(
                database_id=1,
                label="Test",
                sql="SELECT 1",
                schema="public",
                description="A test query",
            )

            mock_db_session = MagicMock()

            mock_database_dao = MagicMock()
            mock_database_dao.find_by_id.return_value = mock_db_obj

            mock_dao = MagicMock()
            mock_dao.create.return_value = mock_sq

            mock_g = MagicMock()
            mock_g.user = Mock(id=1)

            mock_event_logger = MagicMock()
            mock_event_logger.log_context.return_value.__enter__ = Mock()
            mock_event_logger.log_context.return_value.__exit__ = Mock(
                return_value=False
            )

            with (
                patch("superset.db", mock_db_session),
                patch("superset.daos.database.DatabaseDAO", mock_database_dao),
                patch("superset.daos.query.SavedQueryDAO", mock_dao),
                patch(
                    "superset.mcp_service.utils.url_utils.get_superset_base_url",
                    return_value="http://localhost:8088",
                ),
                patch("flask.g", mock_g),
                patch.object(mod, "event_logger", mock_event_logger),
            ):
                result = await mod.save_sql_query(request, mock_ctx)

                assert result.id == 10
                call_attrs = mock_dao.create.call_args[1]["attributes"]
                assert call_attrs["schema"] == "public"
                assert call_attrs["description"] == "A test query"
        finally:
            _restore_modules(saved)

    @pytest.mark.anyio
    async def test_save_query_database_error_hides_exception_text(self) -> None:
        """A failed insert re-raises without sending its text through ctx."""
        from sqlalchemy.exc import SQLAlchemyError

        leak_marker = "password=hunter2 host=db.internal"
        mod, saved = _get_tool_module()
        try:
            notifications: list[str] = []

            async def _record(message: str, *args, **kwargs) -> None:
                notifications.append(message)

            mock_ctx = MagicMock()
            mock_ctx.info = _record
            mock_ctx.error = _record
            mock_ctx.warning = _record
            mock_ctx.debug = _record

            request = SaveSqlQueryRequest(database_id=1, label="Test", sql="SELECT 1")

            mock_db_obj = MagicMock()
            mock_db_obj.id = 1
            mock_db_session = MagicMock()

            mock_database_dao = MagicMock()
            mock_database_dao.find_by_id.return_value = mock_db_obj

            mock_dao = MagicMock()
            mock_dao.create.side_effect = SQLAlchemyError(
                f"insert failed {leak_marker}"
            )

            mock_g = MagicMock()
            mock_g.user = Mock(id=1)

            mock_event_logger = MagicMock()
            mock_event_logger.log_context.return_value.__enter__ = Mock()
            mock_event_logger.log_context.return_value.__exit__ = Mock(
                return_value=False
            )

            with (
                patch("superset.db", mock_db_session),
                patch("superset.daos.database.DatabaseDAO", mock_database_dao),
                patch("superset.daos.query.SavedQueryDAO", mock_dao),
                patch("flask.g", mock_g),
                patch.object(mod, "event_logger", mock_event_logger),
                patch(
                    "superset.utils.error_sanitization.is_sanitization_required",
                    return_value=False,
                ),
            ):
                with pytest.raises(SQLAlchemyError):
                    await mod.save_sql_query(request, mock_ctx)

            mock_db_session.session.rollback.assert_called_once()
            assert not any(leak_marker in text for text in notifications)
            assert any(
                text.startswith("Failed to save SQL query: A database error")
                and "database_id=1" in text
                for text in notifications
            )
        finally:
            _restore_modules(saved)
