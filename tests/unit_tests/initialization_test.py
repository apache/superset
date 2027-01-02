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

import os
import sys
from typing import Any
from unittest.mock import MagicMock, patch, PropertyMock

import pytest
from pytest_mock import MockerFixture
from sqlalchemy.exc import OperationalError
from werkzeug.test import Client
from werkzeug.wrappers import Response

from superset.app import AppRootMiddleware, create_app, SupersetApp
from superset.commands.database.exceptions import DatabaseInvalidError
from superset.config import CeleryConfig
from superset.initialization import SupersetAppInitializer
from superset.middleware.legacy_prefix_redirect import LegacyPrefixRedirectMiddleware


def _unwrap_to_app_root(app):
    """Walk the WSGI middleware chain past the outermost
    `LegacyPrefixRedirectMiddleware` (always installed) and return the
    next layer. Lets the existing AppRootMiddleware-shape assertions
    survive the outer-wrap change."""
    assert isinstance(app.wsgi_app, LegacyPrefixRedirectMiddleware)
    return app.wsgi_app.wsgi_app


class TestSupersetApp:
    @patch("superset.app.logger")
    def test_sync_config_to_db_skips_when_no_tables(self, mock_logger):
        """Test that sync is skipped when database is not up-to-date."""
        # Setup
        app = SupersetApp(__name__)
        app.config = {"SQLALCHEMY_DATABASE_URI": "postgresql://user:pass@host:5432/db"}

        # Mock _is_database_up_to_date to return False
        with patch.object(app, "_is_database_up_to_date", return_value=False):
            # Execute
            app.sync_config_to_db()

        # Assert
        mock_logger.info.assert_called_once_with(
            "Pending database migrations: run 'superset db upgrade'"
        )

    @patch("superset.extensions.db")
    @patch("superset.app.logger")
    def test_sync_config_to_db_handles_operational_error(self, mock_logger, mock_db):
        """Test that OperationalError during migration check is handled gracefully."""
        # Setup
        app = SupersetApp(__name__)
        app.config = {"SQLALCHEMY_DATABASE_URI": "postgresql://user:pass@host:5432/db"}
        error_msg = "Cannot connect to database"

        # Mock db.engine.connect to raise an OperationalError
        mock_db.engine.connect.side_effect = OperationalError(error_msg, None, None)

        # Execute
        app.sync_config_to_db()

        # Assert - _is_database_up_to_date should catch the error and return False
        # which causes the info log about pending migrations
        mock_logger.info.assert_called_once_with(
            "Pending database migrations: run 'superset db upgrade'"
        )

    @patch("superset.app.logger")
    @patch("superset.commands.theme.seed.SeedSystemThemesCommand")
    def test_sync_config_to_db_initializes_when_tables_exist(
        self,
        mock_seed_themes_command: MagicMock,
        mock_logger: MagicMock,
        mocker: MockerFixture,
    ) -> None:
        """Test that features are initialized when database is up-to-date."""
        # Setup
        app = SupersetApp(__name__)
        app.config = {"SQLALCHEMY_DATABASE_URI": "postgresql://user:pass@host:5432/db"}
        mocker.patch("superset.semantic_layers.execution.bootstrap_semantic_namespace")
        mock_seed_themes = MagicMock()
        mock_seed_themes_command.return_value = mock_seed_themes

        # Mock _is_database_up_to_date to return True
        with (
            patch.object(app, "_is_database_up_to_date", return_value=True),
            patch(
                "superset.tags.core.register_sqla_event_listeners"
            ) as mock_register_listeners,
        ):
            # Execute
            app.sync_config_to_db()

        # Assert: tagging listeners are registered regardless of the flag; the
        # write listeners check TAGGING_SYSTEM themselves when they fire
        mock_register_listeners.assert_called_once()
        # Should seed themes
        mock_seed_themes_command.assert_called_once()
        mock_seed_themes.run.assert_called_once()
        # Should log successful completion
        mock_logger.info.assert_any_call("Syncing configuration to database...")
        mock_logger.info.assert_any_call(
            "Configuration sync to database completed successfully"
        )


class TestSupersetAppInitializer:
    @patch("superset.initialization.os.makedirs")
    @patch("superset.initialization.wtforms_json.init")
    @patch("superset.initialization.validate_report_execution_config")
    def test_pre_init_validates_report_budget_at_boot(
        self,
        validate_report_config,
        wtforms_init,
        makedirs,
    ) -> None:
        mock_app = MagicMock()
        mock_app.config = {"DATA_DIR": "/var/lib/superset"}
        app_initializer = SupersetAppInitializer(mock_app)

        app_initializer.pre_init()

        validate_report_config.assert_called_once_with(mock_app.config)
        wtforms_init.assert_called_once_with()
        makedirs.assert_called_once_with("/var/lib/superset", exist_ok=True)

    @patch("superset.initialization.logger")
    @patch("superset.initialization.stats_logger_manager")
    @patch("superset.initialization.cache_manager")
    @patch("superset.initialization.feature_flag_manager")
    def test_semantic_cache_unsupported_coordination_is_nonfatal(
        self,
        mock_feature_flags: MagicMock,
        mock_cache_manager: MagicMock,
        mock_stats_manager: MagicMock,
        mock_logger: MagicMock,
    ) -> None:
        mock_app: MagicMock = MagicMock()
        mock_app.config = {
            "SEMANTIC_CACHE_COORDINATION_WAIT_SECONDS": 1.0,
            "SEMANTIC_CACHE_COORDINATION_LEASE_SECONDS": 30,
        }
        mock_feature_flags.is_feature_enabled.return_value = True
        mock_cache_manager.semantic_cache_coordination = None
        mock_stats_manager.instance.gauge.side_effect = RuntimeError(
            "metrics unavailable"
        )
        initializer: SupersetAppInitializer = SupersetAppInitializer(mock_app)

        initializer.configure_semantic_cache()

        mock_logger.warning.assert_called_once()
        warning: str = mock_logger.warning.call_args.args[0]
        assert "owner-token leases" in warning
        mock_stats_manager.instance.gauge.assert_called_once_with(
            "semantic_cache.containment.enabled", 0.0
        )
        mock_stats_manager.instance.incr.assert_called_once_with(
            "semantic_cache.containment.unsupported"
        )

    @patch("superset.initialization.logger")
    @patch("superset.initialization.stats_logger_manager")
    @patch("superset.initialization.cache_manager")
    @patch("superset.initialization.feature_flag_manager")
    def test_semantic_cache_null_data_cache_warns_and_disables(
        self,
        mock_feature_flags: MagicMock,
        mock_cache_manager: MagicMock,
        mock_stats_manager: MagicMock,
        mock_logger: MagicMock,
    ) -> None:
        """The default ``NullCache`` data cache can never serve a containment
        hit; enabling the flag on top of it must be surfaced, not silent."""
        from flask_caching.backends.nullcache import NullCache

        mock_app: MagicMock = MagicMock()
        mock_app.config = {
            "SEMANTIC_CACHE_COORDINATION_WAIT_SECONDS": 1.0,
            "SEMANTIC_CACHE_COORDINATION_LEASE_SECONDS": 30,
        }
        mock_feature_flags.is_feature_enabled.return_value = True
        mock_cache_manager.data_cache = NullCache()
        mock_cache_manager.semantic_cache_coordination = MagicMock()
        initializer: SupersetAppInitializer = SupersetAppInitializer(mock_app)

        initializer.configure_semantic_cache()

        mock_logger.warning.assert_called_once()
        warning: str = mock_logger.warning.call_args.args[0]
        assert "DATA_CACHE_CONFIG" in warning
        mock_stats_manager.instance.gauge.assert_called_once_with(
            "semantic_cache.containment.enabled", 0.0
        )
        mock_stats_manager.instance.incr.assert_called_once_with(
            "semantic_cache.containment.unsupported"
        )

    @patch("superset.initialization.logger")
    def test_init_app_in_ctx_calls_sync_config_to_db(self, mock_logger):
        """Test that initialization calls app.sync_config_to_db()."""
        # Setup
        mock_app = MagicMock()
        mock_app.config = {
            "SQLALCHEMY_DATABASE_URI": "postgresql://user:pass@host:5432/db",
            "FLASK_APP_MUTATOR": None,
        }
        app_initializer = SupersetAppInitializer(mock_app)

        # Execute init_app_in_ctx which calls sync_config_to_db
        with (
            patch.object(app_initializer, "configure_fab"),
            patch.object(app_initializer, "configure_url_map_converters"),
            patch.object(app_initializer, "configure_data_sources"),
            patch.object(app_initializer, "configure_auth_provider"),
            patch.object(app_initializer, "configure_ssh_manager"),
            patch.object(app_initializer, "configure_stats_manager"),
            patch.object(app_initializer, "configure_semantic_cache"),
            patch.object(app_initializer, "init_views"),
        ):
            app_initializer.init_app_in_ctx()

        # Assert that sync_config_to_db was called on the app
        mock_app.sync_config_to_db.assert_called_once()

    @patch("superset.initialization.feature_flag_manager")
    def test_host_tools_register_before_extensions_load(self, mock_flags):
        """
        An MCP tool runs in the extension context it was wrapped in, so the
        host's own tools must be wrapped before any extension loads.
        """
        mock_flags.is_feature_enabled.return_value = True
        app_initializer = SupersetAppInitializer(MagicMock())
        order = MagicMock()

        with (
            patch.object(app_initializer, "init_core_dependencies", order.core),
            patch.object(app_initializer, "init_extensions", order.extensions),
        ):
            app_initializer.init_all_dependencies_and_extensions()

        assert [name for name, *_ in order.mock_calls] == ["core", "extensions"]

    @patch("superset.core.mcp.core_mcp_injection.initialize_core_mcp_host_tools")
    @patch("superset.core.mcp.core_mcp_injection.initialize_core_mcp_decorators")
    @patch("superset.core.api.core_api_injection.initialize_core_api_dependencies")
    def test_init_core_dependencies_registers_host_tools_by_default(
        self,
        mock_init_api,
        mock_init_decorators,
        mock_init_host_tools,
    ):
        """Default config (flag absent): decorators and host tools both register."""
        mock_app = MagicMock()
        mock_app.config = {}
        app_initializer = SupersetAppInitializer(mock_app)

        app_initializer.init_core_dependencies()

        mock_init_api.assert_called_once()
        # Decorators are always registered so extensions using @tool/@prompt at
        # import time keep working in every process.
        mock_init_decorators.assert_called_once()
        # Host tools default to on.
        mock_init_host_tools.assert_called_once()

    @patch("superset.core.mcp.core_mcp_injection.initialize_core_mcp_host_tools")
    @patch("superset.core.mcp.core_mcp_injection.initialize_core_mcp_decorators")
    @patch("superset.core.api.core_api_injection.initialize_core_api_dependencies")
    def test_init_core_dependencies_registers_host_tools_when_enabled(
        self,
        mock_init_api,
        mock_init_decorators,
        mock_init_host_tools,
    ):
        """Flag True: decorators and host tools both register (unchanged behavior)."""
        mock_app = MagicMock()
        mock_app.config = {"CORE_MCP_HOST_TOOLS_ENABLED": True}
        app_initializer = SupersetAppInitializer(mock_app)

        app_initializer.init_core_dependencies()

        mock_init_api.assert_called_once()
        mock_init_decorators.assert_called_once()
        mock_init_host_tools.assert_called_once()

    @patch("superset.core.mcp.core_mcp_injection.initialize_core_mcp_host_tools")
    @patch("superset.core.mcp.core_mcp_injection.initialize_core_mcp_decorators")
    @patch("superset.core.api.core_api_injection.initialize_core_api_dependencies")
    def test_init_core_dependencies_skips_host_tools_when_disabled(
        self,
        mock_init_api,
        mock_init_decorators,
        mock_init_host_tools,
    ):
        """Flag False: host-tool registration is skipped, but core init and the
        decorator swap still run (so @tool/@prompt extensions don't break)."""
        mock_app = MagicMock()
        mock_app.config = {"CORE_MCP_HOST_TOOLS_ENABLED": False}
        app_initializer = SupersetAppInitializer(mock_app)

        app_initializer.init_core_dependencies()

        # Core API deps and the decorator swap still run.
        mock_init_api.assert_called_once()
        mock_init_decorators.assert_called_once()
        # The heavy MCP service app import is skipped.
        mock_init_host_tools.assert_not_called()

    def test_disabled_worker_decorators_do_not_import_service_app(self):
        """A disabled worker only swaps the decorators; applying a real
        @tool/@prompt decoration must not import the MCP service app.

        This exercises the concrete decorators (not the initializer, which is
        mocked in the tests above). Since a Celery worker with
        CORE_MCP_HOST_TOOLS_ENABLED=False never calls
        initialize_core_mcp_host_tools(), superset.mcp_service.app is absent, and
        the concrete @tool/@prompt decorators must stay no-ops so the heavy
        host-tool stack is not loaded on demand.
        """
        from superset.core.mcp.core_mcp_injection import (
            create_prompt_decorator,
            create_tool_decorator,
        )

        # Simulate the worker: ensure the service app is not loaded, restoring
        # whatever was there afterwards so we don't disturb other tests.
        saved = sys.modules.pop("superset.mcp_service.app", None)
        try:
            assert "superset.mcp_service.app" not in sys.modules

            @create_tool_decorator
            def dummy_tool() -> int:
                """A representative extension tool."""
                return 1

            @create_prompt_decorator
            def dummy_prompt() -> str:
                """A representative extension prompt."""
                return "prompt"

            # The heavy host-tool stack must stay unimported...
            assert "superset.mcp_service.app" not in sys.modules
            # ...and the decorators return the original functions untouched, so
            # the extension keeps working.
            assert dummy_tool() == 1
            assert dummy_prompt() == "prompt"
        finally:
            if saved is not None:
                sys.modules["superset.mcp_service.app"] = saved

    @patch("superset.core.mcp.core_mcp_injection.logger")
    def test_skipped_decoration_warns_once(self, mock_logger):
        """A skipped @tool/@prompt registration is logged at WARNING, once per
        registration, so a process that should serve MCP but has host tools
        disabled does not silently lose extension tools/prompts."""
        from superset.core.mcp import core_mcp_injection

        saved = sys.modules.pop("superset.mcp_service.app", None)
        try:
            with patch.object(core_mcp_injection, "_skipped_registrations", set()):

                def dummy() -> int:
                    return 1

                core_mcp_injection.create_tool_decorator(dummy)
                core_mcp_injection.create_tool_decorator(dummy)
                core_mcp_injection.create_prompt_decorator(name="my_prompt")(dummy)

            assert "superset.mcp_service.app" not in sys.modules
            # One warning for the tool (deduplicated) and one for the prompt.
            assert mock_logger.warning.call_count == 2
            logged = [c.args[1:3] for c in mock_logger.warning.call_args_list]
            assert logged == [("tool", "dummy"), ("prompt", "my_prompt")]
        finally:
            if saved is not None:
                sys.modules["superset.mcp_service.app"] = saved

    @patch("superset.core.mcp.core_mcp_injection.logger")
    def test_host_tools_quietly_skipped_without_fastmcp(self, mock_logger):
        """Without the optional fastmcp dependency, host-tool registration is a
        quiet skip (no ERROR log, no service app import), like the decorators."""
        import superset.mcp_service
        from superset.core.mcp import core_mcp_injection

        saved = sys.modules.pop("superset.mcp_service.app", None)
        # The package caches the submodule as an attribute, so
        # ``from superset.mcp_service import app`` would succeed without touching
        # sys.modules. Clear it too so the import only happens if the guard fails.
        saved_attr = getattr(superset.mcp_service, "app", None)
        if hasattr(superset.mcp_service, "app"):
            delattr(superset.mcp_service, "app")
        try:
            with patch.object(
                core_mcp_injection, "_fastmcp_available", return_value=False
            ):
                core_mcp_injection.initialize_core_mcp_dependencies()

            assert "superset.mcp_service.app" not in sys.modules
            assert not hasattr(superset.mcp_service, "app")
            mock_logger.error.assert_not_called()
            mock_logger.debug.assert_any_call(
                "fastmcp is not installed, skipping MCP host tool registration"
            )
        finally:
            if saved is not None:
                sys.modules["superset.mcp_service.app"] = saved
            if saved_attr is not None:
                superset.mcp_service.app = saved_attr

    def test_database_uri_lazy_property(self):
        """Test database_uri property uses lazy initialization with smart caching."""
        # Setup
        mock_app = MagicMock()
        test_uri = "postgresql://user:pass@host:5432/testdb"
        mock_app.config = {"SQLALCHEMY_DATABASE_URI": test_uri}
        app_initializer = SupersetAppInitializer(mock_app)

        # Ensure cache is None initially
        assert app_initializer._db_uri_cache is None

        # First access should set the cache (valid URI)
        uri = app_initializer.database_uri
        assert uri == test_uri
        assert app_initializer._db_uri_cache is not None
        assert app_initializer._db_uri_cache == test_uri

        # Second access should use cache (not call config.get again)
        # Change the config to verify cache is being used
        mock_app.config["SQLALCHEMY_DATABASE_URI"] = "different_uri"
        uri2 = app_initializer.database_uri
        assert (
            uri2 == test_uri
        )  # Should still return cached value (not "different_uri")

    def test_database_uri_doesnt_cache_fallback_values(self):
        """Test that fallback values like 'nouser' are not cached."""
        # Setup
        mock_app = MagicMock()

        # Initially return the fallback nouser URI
        config_dict = {
            "SQLALCHEMY_DATABASE_URI": "postgresql://nouser:nopassword@nohost:5432/nodb"
        }
        mock_app.config = config_dict
        app_initializer = SupersetAppInitializer(mock_app)

        # First access returns fallback but shouldn't cache it
        uri1 = app_initializer.database_uri
        assert uri1 == "postgresql://nouser:nopassword@nohost:5432/nodb"
        assert app_initializer._db_uri_cache is None  # Should NOT be cached

        # Now config is properly loaded - update the same dict
        config_dict["SQLALCHEMY_DATABASE_URI"] = (
            "postgresql://realuser:realpass@realhost:5432/realdb"
        )

        # Second access should get the new value since fallback wasn't cached
        uri2 = app_initializer.database_uri
        assert uri2 == "postgresql://realuser:realpass@realhost:5432/realdb"
        assert app_initializer._db_uri_cache is not None  # Now it should be cached
        assert (
            app_initializer._db_uri_cache
            == "postgresql://realuser:realpass@realhost:5432/realdb"
        )

    def test_check_and_warn_database_connection_masks_password(self) -> None:
        mock_app = MagicMock()
        mock_app.app_context.return_value.__enter__.return_value = MagicMock()

        with patch("superset.initialization.db") as mock_db:
            mock_db.engine.connect.side_effect = Exception("Connection Failed")

            with patch.object(
                SupersetAppInitializer,
                "database_uri",
                new_callable=PropertyMock,
            ) as mock_uri:
                mock_uri.return_value = "postgresql://user:secretpass@localhost:5432/db"
                app_initializer = SupersetAppInitializer(mock_app)

                with patch("builtins.print") as mock_print:
                    app_initializer.check_and_warn_database_connection()

                mock_print.assert_called_once()
                output = mock_print.call_args[0][0]
                assert "secretpass" not in output
                assert "postgresql://user:***@localhost:5432/db" in output

    @patch("superset.initialization.logger")
    def test_configure_logging_installs_pkg_resources_filter_before_configurator(
        self, mock_logger
    ) -> None:
        """The pkg_resources warning filter must be installed before
        LOGGING_CONFIGURATOR.configure_logging() dispatches, so a deployment's
        custom configurator (which may skip DefaultLoggingConfigurator's own
        filter) still benefits from it."""
        import re
        import warnings

        def has_pkg_resources_filter() -> bool:
            return any(
                f[0] == "ignore"
                and isinstance(f[1], re.Pattern)
                and f[1].pattern == r"pkg_resources is deprecated as an API"
                and f[2] is UserWarning
                and isinstance(f[3], re.Pattern)
                and f[3].pattern == r"sqlalchemy_redshift(?:\..*)?"
                for f in warnings.filters
            )

        seen_during_dispatch = []

        class RecordingConfigurator:
            def configure_logging(self, app_config, debug_mode):
                seen_during_dispatch.append(has_pkg_resources_filter())

        mock_app = MagicMock()
        mock_app.config = {"LOGGING_CONFIGURATOR": RecordingConfigurator()}
        mock_app.debug = False
        app_initializer = SupersetAppInitializer(mock_app)

        with warnings.catch_warnings():
            # Isolate from filters registered by other tests/import side effects.
            warnings.resetwarnings()
            assert not has_pkg_resources_filter()

            app_initializer.configure_logging()

            assert seen_during_dispatch == [True], (
                "pkg_resources filter must already be installed by the time "
                "LOGGING_CONFIGURATOR.configure_logging() runs"
            )

    def test_check_and_warn_database_connection_invalid_uri(self) -> None:
        """Test that invalid URIs are handled safely without crashing."""
        mock_app = MagicMock()
        mock_app.app_context.return_value.__enter__.return_value = MagicMock()

        with patch("superset.initialization.db") as mock_db:
            mock_db.engine.connect.side_effect = Exception("Connection Failed")

            with patch.object(
                SupersetAppInitializer,
                "database_uri",
                new_callable=PropertyMock,
            ) as mock_uri:
                mock_uri.return_value = "sqlite://"
                app_initializer = SupersetAppInitializer(mock_app)

                with patch(
                    "superset.initialization.make_url_safe",
                    side_effect=DatabaseInvalidError(),
                ):
                    with patch("builtins.print") as mock_print:
                        app_initializer.check_and_warn_database_connection()

                mock_print.assert_called_once()
                output = mock_print.call_args[0][0]
                assert (
                    "ERROR: Cannot connect to database <invalid database URI>" in output
                )


class TestInitVersioning:
    """Structural coverage for the ``ENABLE_VERSIONING_CAPTURE`` gate.

    Drives ``init_versioning`` through the real config branch (rather than
    calling the detach helper directly) so a future inversion of the gate —
    or of its default — is caught cheaply, without a DB. The behavioral
    "zero rows when off" proof lives in
    ``tests/integration_tests/versioning/capture_disabled_tests.py``.
    """

    def test_capture_flag_off_detaches_and_skips_registration(self):
        """Flag explicitly False → detach Continuum, register nothing."""
        fake = MagicMock()
        fake.config = {"ENABLE_VERSIONING_CAPTURE": False}

        with (
            patch(
                "superset.versioning.baseline.register_baseline_listener"
            ) as reg_baseline,
            patch(
                "superset.versioning.changes.register_change_record_listener"
            ) as reg_changes,
        ):
            SupersetAppInitializer.init_versioning(fake)

        fake._remove_continuum_write_listeners.assert_called_once()
        reg_baseline.assert_not_called()
        reg_changes.assert_not_called()

    def test_capture_flag_absent_defaults_to_off(self):
        """Flag absent → fallback MUST be off, so any app-factory path that
        doesn't load ``superset.config`` stays inert rather than silently
        enabling capture."""
        fake = MagicMock()
        fake.config = {}

        SupersetAppInitializer.init_versioning(fake)

        fake._remove_continuum_write_listeners.assert_called_once()

    def test_capture_flag_on_registers_listeners_without_detaching(self):
        """Flag True → register both before-flush listeners, never detach."""
        fake = MagicMock()
        fake.config = {"ENABLE_VERSIONING_CAPTURE": True}

        with (
            patch(
                "superset.versioning.baseline.register_baseline_listener"
            ) as reg_baseline,
            patch("superset.versioning.baseline.VERSIONED_MODELS", []),
            patch(
                "superset.versioning.changes.register_change_record_listener"
            ) as reg_changes,
            patch("sqlalchemy_continuum.version_class"),
        ):
            SupersetAppInitializer.init_versioning(fake)

        reg_baseline.assert_called_once()
        reg_changes.assert_called_once()
        fake._remove_continuum_write_listeners.assert_not_called()
        # The ON path re-attaches Continuum's core writers so an off->on
        # toggle in one process restores capture (see round-trip test below).
        fake._add_continuum_write_listeners.assert_called_once()

    def test_remove_then_add_continuum_write_listeners_round_trips(self):
        """The off->on-in-one-process path: OFF detaches Continuum's core write
        listeners; ON must re-attach them — otherwise capture is silently dead
        after a toggle despite the flag reading "enabled". Exercises the real
        detach/attach helpers against Continuum's global event registrations."""
        import sqlalchemy as sa
        from sqlalchemy_continuum import versioning_manager

        def attached() -> bool:
            return sa.event.contains(
                sa.orm.Mapper, "after_insert", versioning_manager.track_inserts
            )

        orig_attached = attached()
        orig_option = versioning_manager.options.get("versioning")
        try:
            SupersetAppInitializer._remove_continuum_write_listeners()
            assert not attached(), "OFF must detach Continuum's write listeners"

            SupersetAppInitializer._add_continuum_write_listeners()
            assert attached(), "ON must re-attach Continuum's write listeners"

            # Idempotent: re-adding on an already-attached manager is a no-op.
            SupersetAppInitializer._add_continuum_write_listeners()
            assert attached()
        finally:
            # Restore Continuum's global state so sibling tests aren't polluted.
            if attached() and not orig_attached:
                SupersetAppInitializer._remove_continuum_write_listeners()
            elif not attached() and orig_attached:
                SupersetAppInitializer._add_continuum_write_listeners()
            versioning_manager.options["versioning"] = orig_option


class TestCreateAppRoot:
    """Test app root resolution precedence in create_app."""

    @patch("superset.initialization.SupersetAppInitializer.init_app")
    def test_default_app_root_no_middleware(self, mock_init_app):
        """No param, no config, no env var: app_root is '/', no middleware."""
        env = os.environ.copy()
        env.pop("SUPERSET_APP_ROOT", None)
        env.pop("SUPERSET_CONFIG", None)
        with patch.dict(os.environ, env, clear=True):
            app = create_app()

        # The outermost `LegacyPrefixRedirectMiddleware` is now always
        # installed. Under root deployment, the next layer
        # should NOT be `AppRootMiddleware`.
        inner = _unwrap_to_app_root(app)
        assert not isinstance(inner, AppRootMiddleware)

    @patch("superset.initialization.SupersetAppInitializer.init_app")
    def test_application_root_config_activates_middleware(self, mock_init_app):
        """APPLICATION_ROOT in config activates AppRootMiddleware."""
        env = os.environ.copy()
        env.pop("SUPERSET_APP_ROOT", None)
        env.pop("SUPERSET_CONFIG", None)
        with (
            patch.dict(os.environ, env, clear=True),
            patch("superset.config.APPLICATION_ROOT", "/from-config", create=True),
        ):
            app = create_app()

        inner = _unwrap_to_app_root(app)
        assert isinstance(inner, AppRootMiddleware)
        assert inner.app_root == "/from-config"

    @patch("superset.initialization.SupersetAppInitializer.init_app")
    def test_env_var_activates_middleware(self, mock_init_app):
        """SUPERSET_APP_ROOT env var activates AppRootMiddleware."""
        env = os.environ.copy()
        env.pop("SUPERSET_CONFIG", None)
        env["SUPERSET_APP_ROOT"] = "/from-env"
        with patch.dict(os.environ, env, clear=True):
            app = create_app()

        inner = _unwrap_to_app_root(app)
        assert isinstance(inner, AppRootMiddleware)
        assert inner.app_root == "/from-env"

    @patch("superset.initialization.SupersetAppInitializer.init_app")
    def test_env_var_takes_precedence_over_config(self, mock_init_app):
        """SUPERSET_APP_ROOT env var wins over APPLICATION_ROOT config."""
        env = os.environ.copy()
        env.pop("SUPERSET_CONFIG", None)
        env["SUPERSET_APP_ROOT"] = "/from-env"
        with (
            patch.dict(os.environ, env, clear=True),
            patch("superset.config.APPLICATION_ROOT", "/from-config", create=True),
        ):
            app = create_app()

        inner = _unwrap_to_app_root(app)
        assert isinstance(inner, AppRootMiddleware)
        assert inner.app_root == "/from-env"

    @patch("superset.initialization.SupersetAppInitializer.init_app")
    def test_param_takes_precedence_over_env_var(self, mock_init_app):
        """superset_app_root param wins over SUPERSET_APP_ROOT env var."""
        env = os.environ.copy()
        env.pop("SUPERSET_CONFIG", None)
        env["SUPERSET_APP_ROOT"] = "/from-env"
        with patch.dict(os.environ, env, clear=True):
            app = create_app(superset_app_root="/from-param")

        inner = _unwrap_to_app_root(app)
        assert isinstance(inner, AppRootMiddleware)
        assert inner.app_root == "/from-param"

    @patch("superset.initialization.SupersetAppInitializer.init_app")
    def test_trailing_slash_normalized_at_source(self, mock_init_app):
        """A trailing slash in SUPERSET_APP_ROOT is stripped once in
        create_app, so derived config never sees "/myapp/": otherwise
        STATIC_ASSETS_PREFIX would build "/myapp//static/..." asset URLs
        and APPLICATION_ROOT (the session-cookie path) would keep the
        slash while SCRIPT_NAME drops it."""
        env = os.environ.copy()
        env.pop("SUPERSET_CONFIG", None)
        env["SUPERSET_APP_ROOT"] = "/myapp/"
        with patch.dict(os.environ, env, clear=True):
            app = create_app()

        inner = _unwrap_to_app_root(app)
        assert isinstance(inner, AppRootMiddleware)
        assert inner.app_root == "/myapp"
        assert app.config["STATIC_ASSETS_PREFIX"] == "/myapp"
        assert app.config["APPLICATION_ROOT"] == "/myapp"

    @patch("superset.initialization.SupersetAppInitializer.init_app")
    def test_bare_slash_app_root_stays_root(self, mock_init_app):
        """SUPERSET_APP_ROOT="/" normalizes to "/" (not ""), keeping the
        root-deployment fast path (no AppRootMiddleware)."""
        env = os.environ.copy()
        env.pop("SUPERSET_CONFIG", None)
        env["SUPERSET_APP_ROOT"] = "/"
        with patch.dict(os.environ, env, clear=True):
            app = create_app()

        inner = _unwrap_to_app_root(app)
        assert not isinstance(inner, AppRootMiddleware)
        assert app.config["APPLICATION_ROOT"] == "/"


class TestAppRootMiddlewareBoundary:
    """Direct PATH_INFO handling tests for AppRootMiddleware."""

    @staticmethod
    def _make(app_root: str):
        captured: dict[str, str | None] = {}

        def inner_app(environ, start_response):
            captured["PATH_INFO"] = environ.get("PATH_INFO")
            captured["SCRIPT_NAME"] = environ.get("SCRIPT_NAME")
            start_response("200 OK", [("Content-Type", "text/plain")])
            return [b"OK"]

        return AppRootMiddleware(inner_app, app_root), captured

    @staticmethod
    def _call(middleware, path: str) -> str:
        client = Client(middleware, response_wrapper=Response)
        return str(client.get(path).status_code)

    def test_strips_prefix_and_sets_script_name(self):
        middleware, captured = self._make("/myapp")
        status = self._call(middleware, "/myapp/dashboard/1/")
        assert status.startswith("200")
        assert captured["PATH_INFO"] == "/dashboard/1/"
        assert captured["SCRIPT_NAME"] == "/myapp"

    def test_exact_app_root_path_is_accepted(self):
        middleware, captured = self._make("/myapp")
        status = self._call(middleware, "/myapp")
        assert status.startswith("200")
        assert captured["PATH_INFO"] == ""
        assert captured["SCRIPT_NAME"] == "/myapp"

    def test_shared_string_prefix_is_404_not_stripped(self):
        """Segment-boundary pin: "/myapparoo/..." merely shares a string
        prefix with app_root "/myapp" and must 404, not be mangled into
        PATH_INFO "aroo/..."."""
        middleware, captured = self._make("/myapp")
        status = self._call(middleware, "/myapparoo/dashboard/1/")
        assert status.startswith("404")
        assert "PATH_INFO" not in captured

    def test_path_outside_app_root_is_404(self):
        middleware, captured = self._make("/myapp")
        status = self._call(middleware, "/other/welcome/")
        assert status.startswith("404")
        assert "PATH_INFO" not in captured

    def test_trailing_slash_app_root_is_normalized(self):
        middleware, captured = self._make("/myapp/")
        status = self._call(middleware, "/myapp/welcome/")
        assert status.startswith("200")
        assert captured["PATH_INFO"] == "/welcome/"
        assert captured["SCRIPT_NAME"] == "/myapp"


class TestRetentionBeatWarning:
    """Cover ``_warn_if_retention_beat_missing`` — the startup check that
    surfaces a missing ``version_history.prune_old_versions`` beat entry.
    (The ``ENABLE_VERSIONING_CAPTURE`` kill-switch branch of
    ``init_versioning`` is covered by ``TestInitVersioning`` above.)

    Operators who redefine ``CeleryConfig`` instead of subclassing or
    merging the default silently lose the retention task; this pins that
    the misconfiguration is logged at startup rather than discovered when
    disk fills."""

    def _initializer(self, config: dict[str, Any]) -> SupersetAppInitializer:
        """Build a ``SupersetAppInitializer`` against a minimal mock app
        whose only meaningful attribute is the config dict.
        ``_warn_if_retention_beat_missing`` reads ``CELERY_CONFIG`` and the
        static feature-flag dictionaries from this config."""
        config.setdefault("DEFAULT_FEATURE_FLAGS", {"SOFT_DELETE": False})
        config.setdefault("FEATURE_FLAGS", {})
        config.setdefault("PURGE_AUDIT_PRUNING_ENABLED", False)
        app: MagicMock = MagicMock()
        app.config = config
        return SupersetAppInitializer(app)

    @patch("superset.initialization.logger")
    def test_warn_when_celery_beat_schedule_missing_retention_entry(
        self, mock_logger: MagicMock
    ) -> None:
        """When ``CELERY_CONFIG.beat_schedule`` is present but lacks the
        ``version_history.prune_old_versions`` entry, the helper emits
        a WARNING. This guards the silent-failure mode where capture writes
        rows but the prune never fires."""

        class _PartialCeleryConfig:
            imports: tuple[str, ...] = (
                "superset.tasks.version_history_retention",
                "superset.tasks.deletion_retention",
            )
            beat_schedule: dict[str, dict[str, str]] = {
                "reports.scheduler": {"task": "reports.scheduler"}
            }

        initializer = self._initializer({"CELERY_CONFIG": _PartialCeleryConfig})
        initializer._warn_if_retention_beat_missing()

        assert any(
            "version_history.prune_old_versions" in str(call)
            for call in mock_logger.warning.call_args_list
        ), (
            "Expected a WARNING naming the missing retention entry; "
            f"got {mock_logger.warning.call_args_list}"
        )

    @patch("superset.initialization.logger")
    def test_no_warn_when_celery_beat_schedule_includes_retention_entry(
        self, mock_logger: MagicMock
    ) -> None:
        """When the default ``CeleryConfig`` (or any class with the
        entry) is in play, no warning fires. The happy path."""

        class _CompleteCeleryConfig:
            imports: tuple[str, ...] = (
                "superset.tasks.version_history_retention",
                "superset.tasks.deletion_retention",
            )
            beat_schedule: dict[str, dict[str, str]] = {
                "version_history.prune_old_versions": {
                    "task": "version_history.prune_old_versions",
                },
            }

        initializer = self._initializer({"CELERY_CONFIG": _CompleteCeleryConfig})
        initializer._warn_if_retention_beat_missing()

        mock_logger.warning.assert_not_called()

    @patch("superset.initialization.logger")
    def test_no_warn_when_retention_task_registered_under_other_key(
        self, mock_logger: MagicMock
    ) -> None:
        """The retention task registered under a non-matching schedule key
        (a valid Celery config) MUST NOT warn: the check matches on each
        entry's ``task``, not the schedule key."""

        class _RenamedKeyCeleryConfig:
            imports: tuple[str, ...] = (
                "superset.tasks.version_history_retention",
                "superset.tasks.deletion_retention",
            )
            beat_schedule: dict[str, dict[str, str]] = {
                "prune_versions": {
                    "task": "version_history.prune_old_versions",
                },
            }

        initializer = self._initializer({"CELERY_CONFIG": _RenamedKeyCeleryConfig})
        initializer._warn_if_retention_beat_missing()

        mock_logger.warning.assert_not_called()

    @patch("superset.initialization.logger")
    def test_no_warn_when_celery_config_is_none(self, mock_logger: MagicMock) -> None:
        """``CELERY_CONFIG = None`` is the documented "disable Celery
        entirely" path. The warn-log MUST NOT fire — the operator made
        a deliberate choice; complaining about a missing retention entry
        on a Celery-disabled deployment trains operators to ignore the
        warning."""
        initializer = self._initializer({"CELERY_CONFIG": None})
        initializer._warn_if_retention_beat_missing()
        mock_logger.warning.assert_not_called()

    @patch("superset.initialization.logger")
    def test_dict_form_celery_config_with_entry_does_not_warn(
        self, mock_logger: MagicMock
    ) -> None:
        """Celery accepts a dict-shaped config via
        ``config_from_object``. The warn-log MUST discriminate by
        ``isinstance(dict)`` so an operator who supplies a dict with the
        entry doesn't see a false-positive warning."""
        initializer: SupersetAppInitializer = self._initializer(
            {
                "CELERY_CONFIG": {
                    "broker_url": "redis://localhost",
                    "imports": (
                        "superset.tasks.version_history_retention",
                        "superset.tasks.deletion_retention",
                    ),
                    "beat_schedule": {
                        "version_history.prune_old_versions": {
                            "task": "version_history.prune_old_versions",
                        },
                    },
                },
            }
        )
        initializer._warn_if_retention_beat_missing()
        mock_logger.warning.assert_not_called()

    @patch("superset.initialization.logger")
    def test_dict_form_celery_config_without_entry_warns(
        self, mock_logger: MagicMock
    ) -> None:
        """The dict-shape symmetry of the previous test: a dict without
        the entry MUST emit the warning, same as a class without it."""
        initializer: SupersetAppInitializer = self._initializer(
            {
                "CELERY_CONFIG": {
                    "broker_url": "redis://localhost",
                    "imports": (
                        "superset.tasks.version_history_retention",
                        "superset.tasks.deletion_retention",
                    ),
                    "beat_schedule": {
                        "reports.scheduler": {"task": "reports.scheduler"},
                    },
                },
            }
        )
        initializer._warn_if_retention_beat_missing()

        assert any(
            "version_history.prune_old_versions" in str(call)
            for call in mock_logger.warning.call_args_list
        ), (
            "Expected a WARNING for dict-form CELERY_CONFIG missing the "
            f"entry; got {mock_logger.warning.call_args_list}"
        )

    @patch("superset.initialization.logger")
    def test_string_celery_config_reference_does_not_warn(
        self, mock_logger: MagicMock
    ) -> None:
        """Dotted config references are resolved by Celery's own loader.

        The startup diagnostic must not treat an unresolved reference as an
        empty schedule and emit a false warning.
        """
        initializer = self._initializer(
            {"CELERY_CONFIG": "custom_celery_config:CeleryConfig"}
        )
        initializer._warn_if_retention_beat_missing()

        mock_logger.warning.assert_not_called()

    @patch("superset.initialization.logger")
    def test_warn_when_soft_delete_on_and_purge_entry_missing(
        self, mock_logger: MagicMock
    ) -> None:
        """With ``SOFT_DELETE`` on and the beat schedule carrying the
        version-history entry but not the purge entry, a WARNING naming
        ``deletion_retention.purge_soft_deleted`` fires — otherwise a
        hand-rolled ``CeleryConfig`` silently accumulates archived
        objects forever."""

        class _NoPurgeCeleryConfig:
            imports: tuple[str, ...] = (
                "superset.tasks.version_history_retention",
                "superset.tasks.deletion_retention",
            )
            beat_schedule: dict[str, dict[str, str]] = {
                "version_history.prune_old_versions": {
                    "task": "version_history.prune_old_versions",
                },
            }

        initializer = self._initializer(
            {
                "CELERY_CONFIG": _NoPurgeCeleryConfig,
                "FEATURE_FLAGS": {"SOFT_DELETE": True},
            }
        )
        initializer._warn_if_retention_beat_missing()

        assert any(
            "deletion_retention.purge_soft_deleted" in str(call)
            for call in mock_logger.warning.call_args_list
        ), (
            "Expected a WARNING naming the missing purge entry; "
            f"got {mock_logger.warning.call_args_list}"
        )

    @patch("superset.initialization.logger")
    def test_warn_when_soft_delete_on_and_prune_audit_entry_missing(
        self, mock_logger: MagicMock
    ) -> None:
        """Warn when enabled audit pruning is absent from the schedule."""

        class _NoPruneAuditCeleryConfig:
            imports: tuple[str, ...] = (
                "superset.tasks.version_history_retention",
                "superset.tasks.deletion_retention",
            )
            beat_schedule: dict[str, dict[str, str]] = {
                "version_history.prune_old_versions": {
                    "task": "version_history.prune_old_versions",
                },
                "deletion_retention.purge_soft_deleted": {
                    "task": "deletion_retention.purge_soft_deleted",
                },
            }

        initializer: SupersetAppInitializer = self._initializer(
            {
                "CELERY_CONFIG": _NoPruneAuditCeleryConfig,
                "FEATURE_FLAGS": {"SOFT_DELETE": True},
                "PURGE_AUDIT_PRUNING_ENABLED": True,
            }
        )
        initializer._warn_if_retention_beat_missing()

        assert any(
            "deletion_retention.prune_purge_audit" in str(call)
            for call in mock_logger.warning.call_args_list
        ), (
            "Expected a WARNING naming the missing audit-prune entry; "
            f"got {mock_logger.warning.call_args_list}"
        )

    @pytest.mark.parametrize("value", ["true", 1, "False", 0])
    @patch("superset.initialization.logger")
    def test_non_boolean_audit_pruning_switch_warns_and_stays_disabled(
        self, mock_logger: MagicMock, value: Any
    ) -> None:
        """Name a non-boolean master switch at startup instead of hiding it.

        The prune task fails closed on anything but the literal ``True``,
        so a typo would otherwise disable pruning silently. The switch is
        not treated as enabled either: no schedule diagnostic fires for it.
        """

        class _NoAuditPruningCeleryConfig:
            imports: tuple[str, ...] = ("superset.tasks.version_history_retention",)
            beat_schedule: dict[str, dict[str, str]] = {
                "version_history.prune_old_versions": {
                    "task": "version_history.prune_old_versions",
                },
            }

        initializer: SupersetAppInitializer = self._initializer(
            {
                "CELERY_CONFIG": _NoAuditPruningCeleryConfig,
                "FEATURE_FLAGS": {"SOFT_DELETE": False},
                "PURGE_AUDIT_PRUNING_ENABLED": value,
            }
        )
        initializer._warn_if_retention_beat_missing()

        warnings: list[str] = [str(call) for call in mock_logger.warning.call_args_list]
        assert any(
            "PURGE_AUDIT_PRUNING_ENABLED" in text and repr(value) in text
            for text in warnings
        ), f"Expected a WARNING naming the non-boolean switch; got {warnings}"
        assert not any(
            "deletion_retention.prune_purge_audit" in text for text in warnings
        ), "A non-boolean switch must not be diagnosed as enabled-but-unscheduled"

    @patch("superset.initialization.logger")
    def test_warn_for_enabled_audit_pruning_when_soft_delete_is_off(
        self, mock_logger: MagicMock
    ) -> None:
        """Diagnose audit-prune scheduling independently of soft delete."""

        class _NoAuditPruningCeleryConfig:
            imports: tuple[str, ...] = ("superset.tasks.version_history_retention",)
            beat_schedule: dict[str, dict[str, str]] = {
                "version_history.prune_old_versions": {
                    "task": "version_history.prune_old_versions",
                },
            }

        initializer: SupersetAppInitializer = self._initializer(
            {
                "CELERY_CONFIG": _NoAuditPruningCeleryConfig,
                "FEATURE_FLAGS": {"SOFT_DELETE": False},
                "PURGE_AUDIT_PRUNING_ENABLED": True,
            }
        )
        initializer._warn_if_retention_beat_missing()

        warning_text: str = " ".join(
            str(call) for call in mock_logger.warning.call_args_list
        )
        assert "deletion_retention.prune_purge_audit" in warning_text
        assert "superset.tasks.deletion_retention" in warning_text

    @patch("superset.initialization.logger")
    def test_no_warn_when_soft_delete_on_and_all_entries_present(
        self, mock_logger: MagicMock
    ) -> None:
        """Do not warn when all default-config retention entries are present."""

        class _CompleteCeleryConfig:
            imports: tuple[str, ...] = (
                "superset.tasks.version_history_retention",
                "superset.tasks.deletion_retention",
            )
            beat_schedule: dict[str, dict[str, str]] = {
                "version_history.prune_old_versions": {
                    "task": "version_history.prune_old_versions",
                },
                "deletion_retention.purge_soft_deleted": {
                    "task": "deletion_retention.purge_soft_deleted",
                },
                "deletion_retention.prune_purge_audit": {
                    "task": "deletion_retention.prune_purge_audit",
                },
            }

        initializer: SupersetAppInitializer = self._initializer(
            {
                "CELERY_CONFIG": _CompleteCeleryConfig,
                "FEATURE_FLAGS": {"SOFT_DELETE": True},
            }
        )
        initializer._warn_if_retention_beat_missing()

        mock_logger.warning.assert_not_called()

    @patch("superset.initialization.logger")
    def test_no_purge_warn_when_soft_delete_off(self, mock_logger: MagicMock) -> None:
        """With ``SOFT_DELETE`` off, a missing purge entry MUST NOT warn:
        the purge task itself no-ops while the flag is off, so the
        warning would be noise the operator cannot act on."""

        class _NoPurgeCeleryConfig:
            imports: tuple[str, ...] = (
                "superset.tasks.version_history_retention",
                "superset.tasks.deletion_retention",
            )
            beat_schedule: dict[str, dict[str, str]] = {
                "version_history.prune_old_versions": {
                    "task": "version_history.prune_old_versions",
                },
            }

        initializer = self._initializer(
            {
                "CELERY_CONFIG": _NoPurgeCeleryConfig,
            }
        )
        initializer._warn_if_retention_beat_missing()

        mock_logger.warning.assert_not_called()

    @patch("superset.initialization.logger")
    def test_purge_gate_ignores_dynamic_feature_flag_resolvers(
        self, mock_logger: MagicMock
    ) -> None:
        """Dynamic feature resolvers do not affect startup diagnostics."""

        class _NoPurgeCeleryConfig:
            imports: tuple[str, ...] = (
                "superset.tasks.version_history_retention",
                "superset.tasks.deletion_retention",
            )
            beat_schedule: dict[str, dict[str, str]] = {
                "version_history.prune_old_versions": {
                    "task": "version_history.prune_old_versions",
                },
            }

        # Static config says off while the dynamic hook says on. Startup
        # diagnostics intentionally use only the static deployment config.
        config: dict[str, Any] = {
            "CELERY_CONFIG": _NoPurgeCeleryConfig,
            "DEFAULT_FEATURE_FLAGS": {"SOFT_DELETE": False},
            "FEATURE_FLAGS": {"SOFT_DELETE": False},
            "IS_FEATURE_ENABLED_FUNC": lambda feature, default: True,
            "GET_FEATURE_FLAGS_FUNC": None,
        }
        initializer = self._initializer(config)
        initializer._warn_if_retention_beat_missing()

        mock_logger.warning.assert_not_called()

    @patch("superset.initialization.logger")
    def test_no_warn_when_soft_delete_on_and_both_entries_present(
        self, mock_logger: MagicMock
    ) -> None:
        """The **shipped** ``CeleryConfig`` with soft delete enabled must
        be silent. Asserting against the real class — rather than a
        hand-built stand-in repeating the same literals — is what pins
        ``_RETENTION_TASK_NAME`` and ``_PURGE_TASK_NAME`` to the entries
        that actually ship. Rename the shipped entry in ``superset.config``
        without updating the constants and this test goes red, instead of
        every default deployment warning at boot with no test failing.
        (The check matches a schedule key *or* an entry's ``task``, so a
        rename of only one of the two is tolerated by design and stays
        green — it is the genuine rename, where both move, that fires.)"""
        initializer = self._initializer(
            {
                "CELERY_CONFIG": CeleryConfig,
                "FEATURE_FLAGS": {"SOFT_DELETE": True},
            }
        )
        initializer._warn_if_retention_beat_missing()

        mock_logger.warning.assert_not_called()

    @patch("superset.initialization.logger")
    def test_warn_when_retention_module_missing_from_imports(
        self, mock_logger: MagicMock
    ) -> None:
        """A scheduled task whose module is absent from ``imports`` fails
        with Celery ``NotRegistered`` when it fires — the same silent
        non-execution the beat check guards, one layer down. UPDATING.md
        asks operators for both; the check must too."""

        class _NoImportCeleryConfig:
            imports: tuple[str, ...] = ("superset.tasks.deletion_retention",)
            beat_schedule: dict[str, dict[str, str]] = {
                "version_history.prune_old_versions": {
                    "task": "version_history.prune_old_versions",
                },
            }

        initializer = self._initializer({"CELERY_CONFIG": _NoImportCeleryConfig})
        initializer._warn_if_retention_beat_missing()

        assert any(
            "superset.tasks.version_history_retention" in str(call)
            for call in mock_logger.warning.call_args_list
        ), (
            "Expected a WARNING naming the missing retention module; "
            f"got {mock_logger.warning.call_args_list}"
        )

    @patch("superset.initialization.logger")
    def test_no_import_warning_when_imports_is_not_configured(
        self, mock_logger: MagicMock
    ) -> None:
        """Do not assume how a worker registers tasks when imports is absent."""

        class _AutodiscoveredCeleryConfig:
            beat_schedule: dict[str, dict[str, str]] = {
                "version_history.prune_old_versions": {
                    "task": "version_history.prune_old_versions",
                },
            }

        initializer = self._initializer({"CELERY_CONFIG": _AutodiscoveredCeleryConfig})
        initializer._warn_if_retention_beat_missing()

        mock_logger.warning.assert_not_called()

    @patch("superset.initialization.logger")
    def test_warn_when_purge_module_missing_from_imports(
        self, mock_logger: MagicMock
    ) -> None:
        """Same for the purge task, and gated on ``SOFT_DELETE`` like its
        beat counterpart: the schedule can name the task while the worker
        never imported it."""

        class _NoPurgeImportCeleryConfig:
            imports: tuple[str, ...] = ("superset.tasks.version_history_retention",)
            beat_schedule: dict[str, dict[str, str]] = {
                "version_history.prune_old_versions": {
                    "task": "version_history.prune_old_versions",
                },
                "deletion_retention.purge_soft_deleted": {
                    "task": "deletion_retention.purge_soft_deleted",
                },
            }

        initializer = self._initializer(
            {
                "CELERY_CONFIG": _NoPurgeImportCeleryConfig,
                "FEATURE_FLAGS": {"SOFT_DELETE": True},
            }
        )
        initializer._warn_if_retention_beat_missing()

        assert any(
            "superset.tasks.deletion_retention" in str(call)
            for call in mock_logger.warning.call_args_list
        ), (
            "Expected a WARNING naming the missing purge module; "
            f"got {mock_logger.warning.call_args_list}"
        )

    @patch("superset.initialization.logger")
    def test_no_purge_import_warn_when_soft_delete_off(
        self, mock_logger: MagicMock
    ) -> None:
        """The purge import check is gated like the purge beat check: with
        the flag off the task no-ops, so a missing module is not yet
        actionable and must not warn."""

        class _NoPurgeImportCeleryConfig:
            imports: tuple[str, ...] = ("superset.tasks.version_history_retention",)
            beat_schedule: dict[str, dict[str, str]] = {
                "version_history.prune_old_versions": {
                    "task": "version_history.prune_old_versions",
                },
            }

        initializer = self._initializer({"CELERY_CONFIG": _NoPurgeImportCeleryConfig})
        initializer._warn_if_retention_beat_missing()

        mock_logger.warning.assert_not_called()

    @patch("superset.initialization.logger")
    def test_no_purge_warn_when_task_registered_under_other_key(
        self, mock_logger: MagicMock
    ) -> None:
        """Parity with the version-history check: the purge task
        registered under a non-matching schedule key is still correctly
        scheduled and MUST NOT warn."""

        class _RenamedKeysCeleryConfig:
            imports: tuple[str, ...] = (
                "superset.tasks.version_history_retention",
                "superset.tasks.deletion_retention",
            )
            beat_schedule: dict[str, dict[str, str]] = {
                "prune_versions": {
                    "task": "version_history.prune_old_versions",
                },
                "purge_archived": {
                    "task": "deletion_retention.purge_soft_deleted",
                },
                "prune_audit": {
                    "task": "deletion_retention.prune_purge_audit",
                },
            }

        initializer = self._initializer(
            {
                "CELERY_CONFIG": _RenamedKeysCeleryConfig,
                "FEATURE_FLAGS": {"SOFT_DELETE": True},
            }
        )
        initializer._warn_if_retention_beat_missing()

        mock_logger.warning.assert_not_called()


class TestSetDbDefaultIsolation:
    """The isolation default must actually reach the engine."""

    @staticmethod
    def _run_against(engine: Any, database_uri: str) -> None:
        """Invoke set_db_default_isolation with *engine* as db.engine.

        The initializer is constructed bare (no Flask app boot) and wired
        with just the attributes the method reads; ``db`` is patched at
        the module the method lives in.
        """
        initializer = SupersetAppInitializer.__new__(SupersetAppInitializer)
        initializer.config = {"SQLALCHEMY_ENGINE_OPTIONS": {}}
        initializer._db_uri_cache = database_uri  # read-only property
        app = MagicMock()
        app.app_context.return_value.__enter__ = MagicMock()
        app.app_context.return_value.__exit__ = MagicMock(return_value=False)
        initializer.superset_app = app

        db_mock = MagicMock()
        db_mock.engine = engine
        with patch("superset.initialization.db", db_mock):
            initializer.set_db_default_isolation()

    def test_mysql_default_isolation_reaches_the_engine(self) -> None:
        """The engine itself must carry READ COMMITTED after the call.

        A REAL SQLAlchemy engine, not a mock: ``execution_options()`` is
        generative (returns a new engine, original untouched), so a
        mock-level "was it called" assertion passes for the broken
        generative form too. Asserting on the engine's stored execution
        options is the control — reverting the fix back to the
        generative call makes this test fail with no isolation_level
        present.
        """
        from sqlalchemy import create_engine

        engine = create_engine("sqlite://")
        assert "isolation_level" not in engine.get_execution_options()

        self._run_against(engine, "mysql://user@localhost/superset")

        assert engine.get_execution_options().get("isolation_level") == "READ COMMITTED"

    def test_explicit_config_isolation_is_respected(self) -> None:
        """An operator-set isolation_level in SQLALCHEMY_ENGINE_OPTIONS wins."""
        from sqlalchemy import create_engine

        engine = create_engine("sqlite://")
        initializer = SupersetAppInitializer.__new__(SupersetAppInitializer)
        initializer.config = {
            "SQLALCHEMY_ENGINE_OPTIONS": {"isolation_level": "REPEATABLE READ"}
        }
        initializer._db_uri_cache = "mysql://user@localhost/superset"
        initializer.superset_app = MagicMock()

        db_mock = MagicMock()
        db_mock.engine = engine
        with patch("superset.initialization.db", db_mock):
            initializer.set_db_default_isolation()

        # The engine-level default is not applied; the operator's
        # engine-options value governs (flask-sqlalchemy passes it at
        # engine creation).
        assert "isolation_level" not in engine.get_execution_options()

    def test_non_mysql_pg_backend_is_untouched(self) -> None:
        from sqlalchemy import create_engine

        engine = create_engine("sqlite://")
        self._run_against(engine, "sqlite:///superset.db")
        assert "isolation_level" not in engine.get_execution_options()


def test_deprecated_pool_settings_reach_the_engine() -> None:
    """Flask-SQLAlchemy 3 ignores these settings, Superset still applies them."""
    from flask import Flask
    from flask_sqlalchemy import SQLAlchemy

    app = Flask(__name__)
    app.config.update(
        SQLALCHEMY_DATABASE_URI="postgresql://user@localhost/superset",
        SQLALCHEMY_POOL_SIZE=7,
        SQLALCHEMY_MAX_OVERFLOW=3,
        SQLALCHEMY_POOL_TIMEOUT=12,
        SQLALCHEMY_POOL_RECYCLE=900,
        # Takes precedence over SQLALCHEMY_POOL_SIZE
        SQLALCHEMY_ENGINE_OPTIONS={"pool_size": 8},
    )
    test_db = SQLAlchemy()

    with (
        patch("superset.initialization.db", test_db),
        patch("superset.initialization.migrate"),
        patch("superset.initialization.pessimistic_connection_handling"),
        patch("superset.initialization.logger") as mock_logger,
    ):
        SupersetAppInitializer(app).setup_db()

    with app.app_context():
        pool = test_db.engine.pool
    assert pool.size() == 8
    assert pool._max_overflow == 3
    assert pool._timeout == 12
    assert pool._recycle == 900
    assert mock_logger.warning.call_count == 4


def test_clear_cached_bootstrap_data_drops_a_previous_process_payload(
    mocker: MockerFixture,
) -> None:
    """A restart with different configuration must not serve the payload the
    previous process left in a shared cache."""
    from superset.views.base import cached_common_bootstrap_data

    cache = mocker.patch("superset.initialization.cache_manager")

    SupersetAppInitializer.clear_cached_bootstrap_data()

    cache.cache.delete_memoized.assert_called_once_with(cached_common_bootstrap_data)


def test_clear_cached_bootstrap_data_survives_an_unreachable_cache(
    mocker: MockerFixture,
) -> None:
    """Startup continues when the cache backend cannot be reached."""
    cache = mocker.patch("superset.initialization.cache_manager")
    cache.cache.delete_memoized.side_effect = RuntimeError("Redis unavailable")
    logger = mocker.patch("superset.initialization.logger")

    SupersetAppInitializer.clear_cached_bootstrap_data()

    logger.warning.assert_called_once()
    assert logger.warning.call_args[0][0] == (
        "Failed to clear the cached bootstrap data: %s"
    )
    # Rendered, not the exception itself: a retained log record holding the
    # exception would keep its traceback, and with it the app, alive.
    assert logger.warning.call_args[0][1] == "Redis unavailable"
