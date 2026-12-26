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
# pylint: disable=redefined-outer-name, import-outside-toplevel
import functools
import importlib
import os
import time
import unittest.mock
from collections.abc import Iterator
from contextlib import ExitStack
from typing import Any, Callable, Union
from unittest.mock import patch

import pytest
from _pytest.fixtures import SubRequest
from alembic.config import Config
from alembic.script import ScriptDirectory
from flask_appbuilder.menu import Menu
from pytest_mock import MockerFixture
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.orm.session import Session

from superset import security_manager
from superset.app import SupersetApp
from superset.common.chart_data import ChartDataResultType
from superset.common.query_object_factory import QueryObjectFactory
from superset.extensions import appbuilder, csrf, feature_flag_manager
from superset.initialization import SupersetAppInitializer
from tests.fixtures import (
    time_range_query_paths as range_queries,
    time_range_save_check as range_charts,
)


@pytest.fixture
def semantic_layers_enabled(app_context: None) -> Iterator[None]:
    """Enable semantic behavior explicitly and restore the host hook after each test."""
    previous: Callable[[str, bool], bool] | None = (
        feature_flag_manager._is_feature_enabled_func
    )

    def resolve(name: str, default: bool) -> bool:
        """Override only the semantic flag and preserve other host decisions."""
        if name == "SEMANTIC_LAYERS":
            return True
        return previous(name, default) if previous else default

    with patch.object(feature_flag_manager, "_is_feature_enabled_func", resolve):
        yield


@pytest.fixture
def session_engine() -> Engine:
    """
    The engine behind ``session``; a module may override it for one test file.
    """
    return create_engine("sqlite://")


@pytest.fixture
def get_session(
    mocker: MockerFixture, session_engine: Engine
) -> Iterator[Callable[[], Session]]:
    """
    Create patched sessions and release their transactions after each test.
    """
    engine: Engine = session_engine
    cleanup: ExitStack = ExitStack()

    def get_session() -> Session:
        """Create and patch a session owned by this fixture's cleanup stack."""
        Session_: sessionmaker[Session] = sessionmaker(bind=engine)  # pylint: disable=invalid-name  # noqa: N806
        in_memory_session: Session = Session_()
        cleanup.callback(in_memory_session.close)
        cleanup.callback(in_memory_session.rollback)

        # flask calls db.session.remove()
        in_memory_session.remove = lambda: None

        # patch session
        get_session: unittest.mock.MagicMock = mocker.patch(
            "superset.security.SupersetSecurityManager.session",
        )
        get_session.return_value = in_memory_session
        # FAB calls get_session.get_bind() to get a handler to the engine
        get_session.get_bind.return_value = engine
        # Allow for queries on security manager
        get_session.query = in_memory_session.query

        mocker.patch("superset.db.session", in_memory_session)
        return in_memory_session

    # Roll back before closing so version capture releases its units of work.
    # Track every factory call, not only the session installed in db.session.
    with cleanup:
        yield get_session


@pytest.fixture
def session(get_session) -> Iterator[Session]:
    return get_session()


@pytest.fixture(scope="session", autouse=True)
def _preload_clock_reading_drivers() -> None:
    """Import third-party drivers that read the clock at import, before any test.

    ``clickhouse_connect`` normalises the local timezone through ``dateutil``
    at module import time, which raises ``AttributeError`` under a frozen
    ``freeze_time`` clock. Superset's ClickHouse engine spec imports it
    lazily, on the first ``load_engine_specs()`` call, so whichever test
    first resolves an engine spec pays that import -- and if that test runs
    under ``freeze_time`` (seven unit-test files combine ``freeze_time`` with
    engine-spec resolution) the import fails. Serially some earlier test
    always paid it outside a frozen clock; under pytest-xdist each worker
    starts cold, so the failure moves with worker assignment.

    Only the third-party module is imported here, deliberately: importing
    Superset's own engine-spec modules this early would also cache
    app-context-dependent values (the ClickHouse spec resolves its
    ``product_name`` from ``current_app`` on import), and running full
    ``load_engine_specs()`` discovery would execute every registered
    third-party entry point in every worker. Engine-spec discovery itself
    stays lazy, so tests that exercise it still observe a cold state.
    """
    # Even a guarded module-top import would tie the driver to collection on
    # every invocation, including --collect-only and partial runs. Session setup
    # imports it once per worker, after conftest/plugin loading and before any
    # test can enter freeze_time. Guard ImportError because the driver is optional.
    try:
        import clickhouse_connect  # noqa: F401
    except ImportError:
        pass


@pytest.fixture(scope="session", autouse=True)
def _reuse_migration_script_directory() -> Iterator[None]:
    """Parse the alembic migration scripts once per worker instead of per app.

    Every app built here runs ``SupersetApp.sync_config_to_db``, whose
    migration-status check loads the whole ``superset/migrations`` script
    directory to find the head revision. With one app per test module (about a
    thousand per suite run), that re-parse was about 40% of each build: 1.3s
    against 0.5s per build when cached, measured under coverage. The scripts
    cannot change while the tests run, so each distinct configuration is parsed
    once; configurations read from an ini file are not cached.
    """
    from_config: classmethod[ScriptDirectory, [Config], ScriptDirectory] = (
        ScriptDirectory.__dict__["from_config"]
    )
    cache: dict[tuple[tuple[str, str], ...], ScriptDirectory] = {}

    def cached_from_config(
        cls: type[ScriptDirectory], config: Config
    ) -> ScriptDirectory:
        uncached: Callable[[Config], ScriptDirectory] = from_config.__get__(None, cls)
        if cls is not ScriptDirectory or config.config_file_name is not None:
            return uncached(config)
        options = config.get_section(config.config_ini_section, {})
        key: tuple[tuple[str, str], ...] = tuple(sorted(options.items()))
        if key not in cache:
            cache[key] = uncached(config)
        return cache[key]

    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(
            ScriptDirectory, "from_config", classmethod(cached_from_config)
        )
        yield


def build_app(config_overrides: dict[str, Any] | None = None) -> SupersetApp:
    """
    Build and initialize a Superset app for the unit tests.

    Every test module gets its own app, so this runs hundreds of times in one
    xdist worker. Each initialization must replace the previous app in the
    process-wide singletons rather than add to them: an app that stays
    reachable keeps its views, routing rules, mappers and worker pools alive
    for the rest of the worker's life, and the suite's resident memory then
    grows with the number of modules until the CI runner is exhausted.
    """
    app = SupersetApp(__name__)

    app.config.from_object("superset.config")
    # ``from_object`` shares ``superset.config``'s dict, and the feature flag
    # manager updates it in place with this app's FEATURE_FLAGS. Without a copy,
    # one module's flag overrides would stay on for every later module in the
    # same xdist worker.
    app.config["DEFAULT_FEATURE_FLAGS"] = dict(app.config["DEFAULT_FEATURE_FLAGS"])
    app.config["SQLALCHEMY_DATABASE_URI"] = (
        os.environ.get("SUPERSET__SQLALCHEMY_DATABASE_URI") or "sqlite://"
    )
    app.config["WTF_CSRF_ENABLED"] = False
    app.config["PREVENT_UNSAFE_DB_CONNECTIONS"] = False
    app.config["TESTING"] = True
    app.config["RATELIMIT_ENABLED"] = False
    app.config["CACHE_CONFIG"] = {}
    app.config["DATA_CACHE_CONFIG"] = {}
    app.config["SERVER_NAME"] = "example.com"
    app.config["APPLICATION_ROOT"] = "/"
    app.config["PREFERRED_URL_SCHEME="] = "http"

    for key, val in (config_overrides or {}).items():
        app.config[key] = val

    # ``superset.extensions.appbuilder`` is a singleton, and won't rebuild the
    # routes when this runs multiple times; we need to clear the registered
    # views to ensure the initialization can happen more than once. The menu
    # is reset for the same reason: ``init_views`` adds one set of menu items
    # per initialization, and each item's link closure holds the app that
    # registered it.
    appbuilder.baseviews = []
    appbuilder.menu = Menu()
    # ``superset.extensions.csrf`` is a singleton too, and accumulates the CSRF
    # exemptions of every app built here; reset them so one test's config (e.g.
    # FAB_API_KEY_ENABLED) can't leak exempt blueprints into later tests.
    csrf._exempt_views = set()  # noqa: SLF001
    csrf._exempt_blueprints = set()  # noqa: SLF001

    app_initializer = SupersetAppInitializer(app)
    app_initializer.init_app()

    # reload base views to ensure error handlers are applied to the app
    with app.app_context():
        import superset.views.base

        importlib.reload(superset.views.base)

    return app


@pytest.fixture(scope="module")
def app(request: SubRequest) -> SupersetApp:
    """
    A fixture that generates a Superset app.

    To override the default configs use:

        @pytest.mark.parametrize(
            "app",
            [{"SOME_CONFIG": "SOME_VALUE"}],
            indirect=True,
        )
        def test_some_test(app_context: None) -> None:
    """
    return build_app(getattr(request, "param", None))


@pytest.fixture
def client(app: SupersetApp) -> Any:
    with app.test_client() as client:
        yield client


@pytest.fixture(autouse=True)
def app_context(app: SupersetApp) -> Iterator[None]:
    """
    A fixture that yields and application context.
    """
    with app.app_context():
        yield


@pytest.fixture(autouse=True)
def _clear_local_partition_probe_cache() -> Iterator[None]:
    """
    The test app runs a null cache, so partition probes fall back to a
    per-process one -- which would otherwise serve one test's mocked probe
    result to the next test that happens to share its cache key.
    """
    from superset.connectors.sqla.partition_mapping import _LOCAL_PROBE_CACHE

    _LOCAL_PROBE_CACHE.clear()
    yield
    _LOCAL_PROBE_CACHE.clear()


@pytest.fixture
def full_api_access(mocker: MockerFixture) -> Union[Iterator[None], None]:
    """
    Allow full access to the API.

    TODO (betodealmeida): we should replace this with user-fixtures, eg, ``admin`` or
    ``gamma``, so that we have granular access to the APIs.
    """
    mocker.patch(
        "flask_appbuilder.security.decorators.verify_jwt_in_request",
        return_value=True,
    )
    mocker.patch.object(security_manager, "is_item_public", return_value=True)
    mocker.patch.object(security_manager, "has_access", return_value=True)
    mocker.patch.object(security_manager, "can_access_all_databases", return_value=True)

    return None


@pytest.fixture
def dummy_query_object(request, app_context):
    query_obj_marker = request.node.get_closest_marker("query_object")
    result_type_marker = request.node.get_closest_marker("result_type")

    if query_obj_marker is None:
        query_object = {}
    else:
        query_object = query_obj_marker.args[0]

    if result_type_marker is None:
        result_type = ChartDataResultType.FULL
    else:
        result_type = result_type_marker.args[0]

    return QueryObjectFactory(
        app_configurations={
            "ROW_LIMIT": 100,
        },
        _datasource_dao=unittest.mock.Mock(),
    ).create(parent_result_type=result_type, **query_object)


@pytest.fixture
def sqlite_supports_partition_filter_mapping(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    Let SQLite-backed fixtures exercise partition filter mapping.

    The query path and the Explore summary only resolve a mapping on an engine
    that advertises `supports_partition_filter_mapping`, which SQLite does not.
    Tests that build their datasets on SQLite and assert a mapping resolves opt
    into this to keep testing the mapping itself rather than the engine gate.
    """
    from superset.db_engine_specs.sqlite import SqliteEngineSpec

    monkeypatch.setattr(SqliteEngineSpec, "supports_partition_filter_mapping", True)


@pytest.fixture
def every_engine_supports_partition_filter_mapping(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    Let a test exercise partition filter mapping on any engine spec.

    Tests that check how the mirror reads and writes values on a specific
    dialect -- Trino, Presto, BigQuery, Oracle and the rest -- are about that
    dialect's literals, not about which engines the gate admits. They opt into
    this so the gate does not decline the mapping before the code under test
    runs. A spec that sets the flag explicitly keeps its own value.
    """
    from superset.db_engine_specs.base import BaseEngineSpec

    monkeypatch.setattr(BaseEngineSpec, "supports_partition_filter_mapping", True)


@pytest.fixture
def server_clock_is_utc(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """
    Pin the server's local zone. parsedatetime reads ``time.localtime`` and
    freezegun does not apply the machine's zone to it, so tests that compare the
    server's clock with a dataset's are otherwise different on every machine.
    """
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.fixture
def dataset_timezone_flag(monkeypatch: pytest.MonkeyPatch) -> Callable[[bool], None]:
    """
    Turn ``DATASET_TIMEZONE_SQL_BUCKETING`` on and leave every other flag alone.

    Returns a setter, so a test can compare the flag on and off.
    """
    from superset.utils.temporal_semantics import FEATURE_FLAG

    real = feature_flag_manager.is_feature_enabled
    state = {"on": True}
    monkeypatch.setattr(
        feature_flag_manager,
        "is_feature_enabled",
        lambda name: state["on"] if name == FEATURE_FLAG else real(name),
    )
    return functools.partial(state.__setitem__, "on")


@pytest.fixture
def sqlite_supports_timezone_bucketing(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    Let SQLite-backed fixtures bucket in a dataset time zone.

    The stand-in expression reads ``LOCAL_BUCKET('<grain>', col, '<zone>')``, so
    a test can check where the bucket goes without relying on the SQL of one
    engine.
    """
    from superset.db_engine_specs.base import TimestampExpression
    from superset.db_engine_specs.sqlite import SqliteEngineSpec

    def bucket(
        cls: type[SqliteEngineSpec], col: Any, pdf: Any, time_grain: Any, zone: Any
    ) -> TimestampExpression:
        return TimestampExpression(
            f"LOCAL_BUCKET('{time_grain}', {{col}}, '{zone}')", col, type_=col.type
        )

    monkeypatch.setattr(SqliteEngineSpec, "supports_timezone_bucketing", True)
    monkeypatch.setattr(
        SqliteEngineSpec, "get_timezone_timestamp_expr", classmethod(bucket)
    )


def with_feature_flags(**mock_feature_flags):
    """
    Use this decorator to mock feature flags in tests.integration_tests.

    Usage:

        class TestYourFeature(SupersetTestCase):

            @with_feature_flags(YOUR_FEATURE=True)
            def test_your_feature_enabled(self):
                self.assertEqual(is_feature_enabled("YOUR_FEATURE"), True)

            @with_feature_flags(YOUR_FEATURE=False)
            def test_your_feature_disabled(self):
                self.assertEqual(is_feature_enabled("YOUR_FEATURE"), False)
    """

    def mock_get_feature_flags():
        feature_flags = feature_flag_manager._feature_flags or {}
        return {**feature_flags, **mock_feature_flags}

    def decorate(test_fn):
        def wrapper(*args, **kwargs):
            with patch.object(
                feature_flag_manager,
                "get_feature_flags",
                side_effect=mock_get_feature_flags,
            ):
                test_fn(*args, **kwargs)

        return functools.update_wrapper(wrapper, test_fn)

    return decorate


@pytest.fixture
def dataset(mocker: MockerFixture) -> Any:
    found = range_queries.make_dataset()
    mocker.patch(
        "superset.daos.datasource.DatasourceDAO.get_datasource", return_value=found
    )
    return found


@pytest.fixture
def sql(mocker: MockerFixture) -> list[str]:
    """Every SQL query that runs; the query then fails with ``SqlRanError``."""
    from superset.connectors.sqla.models import SqlaTable

    runs: list[str] = []

    def fake_query(self: Any, query_obj: Any) -> Any:
        text = self.get_query_str_extended(query_obj, mutate=False).sql
        runs.append(" ".join(text.split()))
        raise range_queries.SqlRanError()

    mocker.patch.object(SqlaTable, "query", fake_query)
    mocker.patch.object(
        range_queries.security_manager,
        "get_rls_cache_key",
        return_value=[],
    )
    mocker.patch.object(
        range_queries.security_manager,
        "get_guest_rls_filters",
        return_value=[],
    )
    mocker.patch.object(
        range_queries.security_manager,
        "get_rls_filters",
        return_value=[],
    )
    mocker.patch("superset.daos.chart.ChartDAO.find_by_id", return_value=None)
    range_queries.use_dashboards(mocker)
    return runs


@pytest.fixture
def warm(sql: list[str], dataset: Any, mocker: MockerFixture) -> Any:
    from superset.models.slice import Slice

    for attribute in ("datasource", "resolved_datasource"):
        mocker.patch.object(
            Slice,
            attribute,
            new_callable=range_queries.PropertyMock,
            return_value=dataset,
        )
    mocker.patch.object(range_queries.security_manager, "raise_for_access")
    range_queries.as_user(mocker, "alpha")
    return sql


@pytest.fixture
def save_check_objects(
    session: Any, mocker: MockerFixture, client: Any, full_api_access: None
) -> dict[str, Any]:
    """A dataset, three charts on it and a dashboard with them, all committed."""
    from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn
    from superset.models.core import Database
    from superset.models.dashboard import Dashboard

    mocker.patch.object(
        range_charts.security_manager,
        "get_guest_rls_filters",
        return_value=[],
    )
    mocker.patch.object(range_charts.security_manager, "raise_for_editorship")
    mocker.patch.object(range_charts.security_manager, "raise_for_access")
    mocker.patch.object(range_charts.security_manager, "is_admin", return_value=True)
    mocker.patch.dict(
        range_charts.current_app.config,
        {"TIME_RANGE_LIMITS_GLOBAL": None},
    )
    Dashboard.metadata.create_all(session.get_bind())
    table = SqlaTable(
        table_name="t",
        database=Database(database_name="db", sqlalchemy_uri="sqlite://"),
        main_dttm_col="ds",
        columns=[
            TableColumn(column_name="name", type="VARCHAR"),
            TableColumn(column_name="ds", is_dttm=True, type="TIMESTAMP"),
            TableColumn(column_name="other_ts", is_dttm=True, type="TIMESTAMP"),
        ],
        metrics=[SqlMetric(metric_name="count", expression="COUNT(*)")],
        extra=range_charts.json.dumps({"time_range_limits": range_charts.P(span=180)}),
    )
    session.add(table)
    session.flush()
    charts = [
        range_charts.modern(
            None,
            "Calls by queue",
            table.id,
            [range_charts.tr("Last year")],
        ),
        range_charts.modern(
            None,
            "Week over week",
            table.id,
            [range_charts.tr("Last month")],
            time_offsets=["1 year ago"],
        ),
        range_charts.form_data_chart(
            None, "Form data line", table.id, time_range="Last year"
        ),
    ]
    session.add_all(charts)
    session.flush()
    dashboard = Dashboard(
        dashboard_title="d",
        slug="d",
        json_metadata=range_charts.json.dumps(
            {
                "native_filter_configuration": [
                    range_charts.named_filter(
                        "Time range",
                        "Last 30 days",
                        excluded=[charts[0].id, charts[2].id],
                        root_path=["ROW-1"],
                    )
                ]
            }
        ),
        position_json=range_charts.layout([chart.id for chart in charts]),
        slices=charts,
    )
    session.add(dashboard)
    session.commit()
    return {"dashboard": dashboard, "table": table, "charts": charts}
