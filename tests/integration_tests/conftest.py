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
from __future__ import annotations

import contextlib
import functools
import os
import time
from collections.abc import Callable, Iterator
from textwrap import dedent
from typing import Any, TYPE_CHECKING
from unittest.mock import patch

import pytest
from flask.ctx import AppContext
from flask_appbuilder.security.sqla import models as ab_models
from sqlalchemy import text
from sqlalchemy.engine import Connection

from superset import db, security_manager
from superset.extensions import feature_flag_manager
from superset.utils.database import get_example_database, remove_database
from superset.utils.json import json_dumps_w_dates
from tests.integration_tests import (
    time_range_limits_utils as range_data,
    time_range_limits_write_utils as range_writes,
)
from tests.integration_tests.test_app import app, login

if TYPE_CHECKING:
    from flask.testing import FlaskClient

    from superset.connectors.sqla.models import Database

CTAS_SCHEMA_NAME = "sqllab_test_db"
ADMIN_SCHEMA_NAME = "admin_database"


@pytest.fixture
def app_context():
    with app.app_context() as ctx:
        yield ctx


@pytest.fixture
def test_client(app_context: AppContext):
    with app.test_client() as client:
        yield client


@pytest.fixture
def login_as(test_client: FlaskClient[Any]):
    """Fixture with app context and logged in admin user."""

    def _login_as(username: str, password: str = "general"):  # noqa: S107
        login(test_client, username=username, password=password)

    return _login_as
    # no need to log out as both app_context and test_client are
    # function level fixtures anyway


@pytest.fixture
def login_as_admin(login_as: Callable[..., None]):
    return login_as("admin")


@pytest.fixture
def create_user(app_context: AppContext):
    def _create_user(username: str, role: str = "Admin", password: str = "general"):  # noqa: S107
        security_manager.add_user(
            username,
            "firstname",
            "lastname",
            "email@example.com",
            security_manager.find_role(role),
            password,
        )
        return security_manager.find_user(username)

    return _create_user


@pytest.fixture
def get_user(app_context: AppContext):
    def _get_user(username: str) -> ab_models.User:
        return (
            db.session.query(security_manager.user_model)
            .filter_by(username=username)
            .one_or_none()
        )

    return _get_user


@pytest.fixture
def get_or_create_user(get_user, create_user) -> ab_models.User:
    @contextlib.contextmanager
    def _get_user(username: str) -> ab_models.User:
        user = get_user(username)
        if not user:
            # if user is created by test, remove it after done
            user = create_user(username)
            yield user
            db.session.delete(user)
        else:
            yield user

    return _get_user


def wait_for_celery_worker(
    proc: Any,
    ping: Callable[[], bool],
    log_path: str,
    timeout: float = 60,
    interval: float = 0.5,
) -> None:
    """
    Block until the spawned Celery worker answers a ping.

    The tests waiting on Celery only poll for a few seconds, so they must not
    start before the worker consumes its queue. Fails fast, naming the
    worker's log, when the process exits or never answers.
    """
    deadline = time.monotonic() + timeout
    while True:
        if (returncode := proc.poll()) is not None:
            raise RuntimeError(
                f"The Celery worker for this xdist worker exited with code "
                f"{returncode} on startup; see {log_path}."
            )
        if ping():
            return
        if time.monotonic() >= deadline:
            raise RuntimeError(
                f"The Celery worker for this xdist worker did not answer a "
                f"ping within {timeout:g}s; see {log_path}."
            )
        time.sleep(interval)


@pytest.fixture(autouse=True, scope="session")
def xdist_celery_worker() -> Any:
    """
    Under pytest-xdist, start a Celery worker per xdist worker.

    The test config routes each xdist worker's tasks to its own queue
    (``celery_gwN``) and points it at its own SQLite files, so the Celery
    worker must run with the same ``PYTEST_XDIST_WORKER`` to read and write
    the same metadata DB. Outside xdist this is a no-op and the externally
    started worker (CI's ``celery-worker`` step) serves the default queue.

    That routing only applies when ``SUPERSET_XDIST_INTEGRATION=1`` (exported
    by ``scripts/python_tests.sh`` with ``PYTEST_XDIST_WORKERS``), so without
    it no worker is started either.

    ``XDIST_CELERY=0`` skips the worker. Tasks are still routed to
    ``celery_gwN``, which nothing consumes then, so it only suits runs that
    leave out the tests waiting on Celery.
    """
    worker_id = os.environ.get("PYTEST_XDIST_WORKER")
    if (
        not worker_id
        or os.environ.get("SUPERSET_XDIST_INTEGRATION") != "1"
        or os.environ.get("XDIST_CELERY", "1") == "0"
    ):
        yield
        return

    import atexit
    import signal
    import subprocess  # noqa: S404
    import sys
    import tempfile

    def _die_with_parent() -> None:
        # Linux: have the kernel SIGTERM the Celery worker if this xdist
        # worker dies without reaching fixture teardown (crash, SIGKILL).
        import ctypes

        pr_set_pdeathsig = 1
        ctypes.CDLL("libc.so.6", use_errno=True).prctl(pr_set_pdeathsig, signal.SIGTERM)

    # The child builds its app with a bare create_app(), which reads the
    # config module from SUPERSET_CONFIG and falls back to superset.config.
    # test_app.py defaults to the integration-test config when that is unset,
    # so pass the same choice down (and make `tests` importable) to keep the
    # Celery worker on this xdist worker's DB and broker.
    repo_root = os.path.dirname(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    )
    env = {
        **os.environ,
        "SUPERSET_CONFIG": os.environ.get(
            "SUPERSET_CONFIG", "tests.integration_tests.superset_test_config"
        ),
        "PYTHONPATH": os.pathsep.join(
            filter(None, [repo_root, os.environ.get("PYTHONPATH")])
        ),
    }
    log_path = os.path.join(tempfile.gettempdir(), f"celery_{worker_id}.log")
    with open(log_path, "w") as log_file:
        proc = subprocess.Popen(  # noqa: S603
            [
                sys.executable,
                "-m",
                "celery",
                "--app=superset.tasks.celery_app:app",
                "worker",
                "--pool=threads",
                "--concurrency=2",
                f"--hostname=celery_{worker_id}@%h",
                f"--queues=celery_{worker_id}",
            ],
            stdout=log_file,
            stderr=subprocess.STDOUT,
            env=env,
            preexec_fn=_die_with_parent if sys.platform == "linux" else None,  # noqa: PLW1509
        )

    def _stop() -> None:
        if proc.poll() is not None:
            return
        proc.terminate()
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()

    # Also stop it on interpreter exit, for runs that end without teardown.
    atexit.register(_stop)

    from superset.extensions import celery_app

    def _ping() -> bool:
        replies = celery_app.control.ping(timeout=1) or []
        return any(
            node.startswith(f"celery_{worker_id}@")
            for reply in replies
            for node in reply
        )

    try:
        wait_for_celery_worker(proc, _ping, log_path)
    except Exception:
        _stop()
        raise
    yield
    _stop()


@pytest.fixture(autouse=True, scope="session")
def setup_sample_data() -> Any:
    # TODO(john-bodley): Determine a cleaner way of setting up the sample data without
    # relying on `tests.integration_tests.test_app.app` leveraging an `app` fixture
    # which is purposely scoped to the function level to ensure tests remain idempotent.
    with app.app_context():
        try:
            setup_presto_if_needed()
        except Exception:  # noqa: S110
            pass

        from superset.examples.css_templates import load_css_templates

        load_css_templates()

        # `superset init` syncs Public to PUBLIC_ROLE_LIKE ("Gamma" in the test
        # config). Tests expect an empty Public role unless they opt in via the
        # `public_role_like_gamma` fixture, whose teardown empties it; in a
        # single-process run some earlier file always did that first. Start
        # every session (and every xdist worker) from that state explicitly.
        security_manager.get_public_role().permissions = []
        db.session.commit()

    yield

    with app.app_context():
        # drop sqlalchemy tables
        db.session.commit()
        from sqlalchemy.ext import declarative

        sqla_base = declarative.declarative_base()
        # uses sorted_tables to drop in proper order without violating foreign constrains  # noqa: E501
        for table in sqla_base.metadata.sorted_tables:
            table.__table__.drop()
        db.session.commit()


def drop_from_schema(conn: Connection, schema_name: str):
    schemas = conn.execute(text("SHOW SCHEMAS")).fetchall()  # noqa: F541
    if schema_name not in [s[0] for s in schemas]:
        # schema doesn't exist
        return
    tables_or_views = conn.execute(text(f"SHOW TABLES in {schema_name}")).fetchall()
    for tv in tables_or_views:
        conn.execute(text(f"DROP TABLE IF EXISTS {schema_name}.{tv[0]}"))
        conn.execute(text(f"DROP VIEW IF EXISTS {schema_name}.{tv[0]}"))


@pytest.fixture(scope="session")
def example_db_provider() -> Callable[[], Database]:
    class _example_db_provider:  # noqa: N801
        _db: Database | None = None

        def __call__(self) -> Database:
            if self._db is None:
                with app.app_context():
                    self._db = get_example_database()
                    self._load_lazy_data_to_decouple_from_session()

            return self._db

        def _load_lazy_data_to_decouple_from_session(self) -> None:
            self._db._get_sqla_engine()  # type: ignore
            self._db.backend  # type: ignore  # noqa: B018

        def remove(self) -> None:
            if self._db:
                with app.app_context():
                    remove_database(self._db)

    _instance = _example_db_provider()

    return _instance

    # TODO - can not use it until referenced objects will be deleted.
    # _instance.remove()


def setup_presto_if_needed():
    db_uri = (
        app.config.get("SQLALCHEMY_EXAMPLES_URI")
        or app.config["SQLALCHEMY_DATABASE_URI"]
    )
    backend = db_uri.split("://")[0]
    database = get_example_database()
    extra = database.get_extra()

    if backend == "presto":
        # decrease poll interval for tests
        extra = {
            **extra,
            "engine_params": {
                "connect_args": {"poll_interval": app.config["PRESTO_POLL_INTERVAL"]}
            },
        }
    else:
        # remove `poll_interval` from databases that do not support it
        extra = {**extra, "engine_params": {}}
    database.extra = json_dumps_w_dates(extra)
    db.session.commit()

    if backend in {"presto", "hive"}:
        database = get_example_database()
        with database.get_sqla_engine() as engine:
            with engine.begin() as conn:
                drop_from_schema(conn, CTAS_SCHEMA_NAME)
                conn.execute(text(f"DROP SCHEMA IF EXISTS {CTAS_SCHEMA_NAME}"))
                conn.execute(text(f"CREATE SCHEMA {CTAS_SCHEMA_NAME}"))

                drop_from_schema(conn, ADMIN_SCHEMA_NAME)
                conn.execute(text(f"DROP SCHEMA IF EXISTS {ADMIN_SCHEMA_NAME}"))
                conn.execute(text(f"CREATE SCHEMA {ADMIN_SCHEMA_NAME}"))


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
def virtual_dataset():
    from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn

    dataset = SqlaTable(
        table_name="virtual_dataset",
        sql=(
            dedent("""\
            SELECT 0 as col1, 'a' as col2, 1.0 as col3, NULL as col4, '2000-01-01 00:00:00' as col5, 1 as col6
            UNION ALL
            SELECT 1, 'b', 1.1, NULL, '2000-01-02 00:00:00', NULL
            UNION ALL
            SELECT 2 as col1, 'c' as col2, 1.2, NULL, '2000-01-03 00:00:00', 3
            UNION ALL
            SELECT 3 as col1, 'd' as col2, 1.3, NULL, '2000-01-04 00:00:00', 4
            UNION ALL
            SELECT 4 as col1, 'e' as col2, 1.4, NULL, '2000-01-05 00:00:00', 5
            UNION ALL
            SELECT 5 as col1, 'f' as col2, 1.5, NULL, '2000-01-06 00:00:00', 6
            UNION ALL
            SELECT 6 as col1, 'g' as col2, 1.6, NULL, '2000-01-07 00:00:00', 7
            UNION ALL
            SELECT 7 as col1, 'h' as col2, 1.7, NULL, '2000-01-08 00:00:00', 8
            UNION ALL
            SELECT 8 as col1, 'i' as col2, 1.8, NULL, '2000-01-09 00:00:00', 9
            UNION ALL
            SELECT 9 as col1, 'j' as col2, 1.9, NULL, '2000-01-10 00:00:00', 10
        """)  # noqa: E501
        ),
        database=get_example_database(),
    )
    columns = [
        TableColumn(column_name="col1", type="INTEGER", table=dataset),
        TableColumn(column_name="col2", type="VARCHAR(255)", table=dataset),
        TableColumn(column_name="col3", type="DECIMAL(4,2)", table=dataset),
        TableColumn(column_name="col4", type="VARCHAR(255)", table=dataset),
        # Different database dialect datetime type is not consistent, so temporarily use varchar  # noqa: E501
        TableColumn(column_name="col5", type="VARCHAR(255)", table=dataset),
        TableColumn(column_name="col6", type="INTEGER", table=dataset),
    ]

    metric = SqlMetric(metric_name="count", expression="count(*)", table=dataset)
    db.session.add(metric)
    db.session.add_all(columns)
    db.session.add(dataset)
    db.session.commit()

    yield dataset

    db.session.delete(dataset)
    db.session.commit()


@pytest.fixture
def virtual_dataset_with_comments():
    from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn

    dataset = SqlaTable(
        table_name="virtual_dataset_with_comments",
        sql=(
            dedent("""\
            --COMMENT
            /*COMMENT*/
            WITH cte as (--COMMENT
                SELECT 2 as col1, /*COMMENT*/'j' as col2, 1.9, NULL, '2000-01-10 00:00:00', 10
            )
            SELECT 0 as col1, 'a' as col2, 1.0 as col3, NULL as col4, '2000-01-01 00:00:00' as col5, 1 as col6
            \n /*  COMMENT */ \n
            UNION ALL/*COMMENT*/
            SELECT 1 as col1, 'f' as col2, 1.5, NULL, '2000-01-06 00:00:00', 6 --COMMENT
            UNION ALL--COMMENT
            SELECT * FROM cte --COMMENT""")  # noqa: E501
        ),
        database=get_example_database(),
    )
    columns = [
        TableColumn(column_name="col1", type="INTEGER", table=dataset),
        TableColumn(column_name="col2", type="VARCHAR(255)", table=dataset),
        TableColumn(column_name="col3", type="DECIMAL(4,2)", table=dataset),
        TableColumn(column_name="col4", type="VARCHAR(255)", table=dataset),
        # Different database dialect datetime type is not consistent, so temporarily use varchar  # noqa: E501
        TableColumn(column_name="col5", type="VARCHAR(255)", table=dataset),
        TableColumn(column_name="col6", type="INTEGER", table=dataset),
    ]

    metric = SqlMetric(metric_name="count", expression="count(*)", table=dataset)
    db.session.add(metric)
    db.session.add(dataset)
    db.session.add_all(columns)
    db.session.commit()

    yield dataset

    db.session.delete(dataset)
    db.session.commit()


@pytest.fixture
def physical_dataset():
    from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn
    from superset.connectors.sqla.utils import get_identifier_quoter

    example_database = get_example_database()

    with example_database.get_sqla_engine() as engine:
        quoter = get_identifier_quoter(engine.name)
        # sqlite can only execute one statement at a time
        with engine.begin() as conn:
            conn.execute(
                text(f"""
                CREATE TABLE IF NOT EXISTS physical_dataset(
                col1 INTEGER,
                col2 VARCHAR(255),
                col3 DECIMAL(4,2),
                col4 VARCHAR(255),
                col5 TIMESTAMP DEFAULT '1970-01-01 00:00:01',
                col6 TIMESTAMP DEFAULT '1970-01-01 00:00:01',
                {quoter("time column with spaces")} TIMESTAMP DEFAULT '1970-01-01 00:00:01'
                );
                """)  # noqa: E501
            )
            conn.execute(
                text("""
                INSERT INTO physical_dataset values
                (0, 'a', 1.0, NULL, '2000-01-01 00:00:00', '2002-01-03 00:00:00', '2002-01-03 00:00:00'),
                (1, 'b', 1.1, NULL, '2000-01-02 00:00:00', '2002-02-04 00:00:00', '2002-02-04 00:00:00'),
                (2, 'c', 1.2, NULL, '2000-01-03 00:00:00', '2002-03-07 00:00:00', '2002-03-07 00:00:00'),
                (3, 'd', 1.3, NULL, '2000-01-04 00:00:00', '2002-04-12 00:00:00', '2002-04-12 00:00:00'),
                (4, 'e', 1.4, NULL, '2000-01-05 00:00:00', '2002-05-11 00:00:00', '2002-05-11 00:00:00'),
                (5, 'f', 1.5, NULL, '2000-01-06 00:00:00', '2002-06-13 00:00:00', '2002-06-13 00:00:00'),
                (6, 'g', 1.6, NULL, '2000-01-07 00:00:00', '2002-07-15 00:00:00', '2002-07-15 00:00:00'),
                (7, 'h', 1.7, NULL, '2000-01-08 00:00:00', '2002-08-18 00:00:00', '2002-08-18 00:00:00'),
                (8, 'i', 1.8, NULL, '2000-01-09 00:00:00', '2002-09-20 00:00:00', '2002-09-20 00:00:00'),
                (9, 'j', 1.9, NULL, '2000-01-10 00:00:00', '2002-10-22 00:00:00', '2002-10-22 00:00:00');
                """)  # noqa: E501
            )

    dataset = SqlaTable(
        table_name="physical_dataset",
        database=example_database,
    )
    columns = [
        TableColumn(column_name="col1", type="INTEGER", table=dataset),
        TableColumn(column_name="col2", type="VARCHAR(255)", table=dataset),
        TableColumn(column_name="col3", type="DECIMAL(4,2)", table=dataset),
        TableColumn(column_name="col4", type="VARCHAR(255)", table=dataset),
        TableColumn(column_name="col5", type="TIMESTAMP", is_dttm=True, table=dataset),
        TableColumn(column_name="col6", type="TIMESTAMP", is_dttm=True, table=dataset),
        TableColumn(
            column_name="time column with spaces",
            type="TIMESTAMP",
            is_dttm=True,
            table=dataset,
        ),
    ]
    metric = SqlMetric(metric_name="count", expression="count(*)", table=dataset)
    db.session.add(metric)
    db.session.add(dataset)
    db.session.add_all(columns)
    db.session.commit()

    yield dataset

    with example_database.get_sqla_engine() as engine:
        with engine.begin() as conn:
            conn.execute(text("DROP TABLE physical_dataset"))
    dataset = db.session.query(SqlaTable).filter_by(table_name="physical_dataset").all()
    for ds in dataset:
        db.session.delete(ds)
    db.session.commit()


@pytest.fixture
def virtual_dataset_comma_in_column_value():
    from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn

    dataset = SqlaTable(
        table_name="virtual_dataset",
        sql=(
            "SELECT 'col1,row1' as col1, 'col2, row1' as col2 "
            "UNION ALL "
            "SELECT 'col1,row2' as col1, 'col2, row2' as col2 "
            "UNION ALL "
            "SELECT 'col1,row3' as col1, 'col2, row3' as col2 "
        ),
        database=get_example_database(),
    )
    columns = [
        TableColumn(column_name="col1", type="VARCHAR(255)", table=dataset),
        TableColumn(column_name="col2", type="VARCHAR(255)", table=dataset),
    ]

    metric = SqlMetric(metric_name="count", expression="count(*)", table=dataset)
    db.session.add(metric)
    db.session.add(dataset)
    db.session.add_all(columns)
    db.session.commit()

    yield dataset

    db.session.delete(dataset)
    db.session.commit()


only_postgresql = pytest.mark.skipif(
    "postgresql" not in os.environ.get("SUPERSET__SQLALCHEMY_DATABASE_URI", ""),
    reason="Only run test case in Postgresql",
)

only_sqlite = pytest.mark.skipif(
    "sqlite" not in os.environ.get("SUPERSET__SQLALCHEMY_DATABASE_URI", ""),
    reason="Only run test case in SQLite",
)

only_mysql = pytest.mark.skipif(
    "mysql" not in os.environ.get("SUPERSET__SQLALCHEMY_DATABASE_URI", ""),
    reason="Only run test case in MySQL",
)


@pytest.fixture(scope="module")
def limits_data() -> Iterator[dict[str, int]]:
    with range_data.app.app_context():
        database = range_data.get_example_database()
        today = range_data.datetime.combine(
            range_data.datetime.now().date(),
            range_data.datetime.min.time(),
        )
        df = range_data.pd.DataFrame(
            {
                "ds": [
                    today - range_data.timedelta(days=days)
                    for days in range(0, 400, 10)
                ],
                "name": [f"n{days % 3}" for days in range(0, 400, 10)],
                "value": list(range(0, 400, 10)),
            }
        )
        with database.get_sqla_engine() as engine:
            df.to_sql(
                range_data.TABLE_NAME,
                engine,
                if_exists="replace",
                index=False,
                dtype={
                    "ds": range_data.DateTime(),
                    "name": range_data.String(10),
                    "value": range_data.Integer(),
                },
                schema=range_data.get_example_default_schema(),
            )
        table = range_data.create_table_metadata(range_data.TABLE_NAME, database)
        table.fetch_metadata()
        table.main_dttm_col = "ds"
        if not any((metric.metric_name == "count" for metric in table.metrics)):
            table.metrics.append(
                range_data.SqlMetric(metric_name="count", expression="COUNT(*)")
            )
        range_data.db.session.commit()
        chart = range_data.Slice(
            slice_name="Time range limits chart",
            viz_type="table",
            datasource_type="table",
            datasource_id=table.id,
            params=range_data.json.dumps({"datasource": f"{table.id}__table"}),
        )
        range_data.db.session.add(chart)
        range_data.db.session.commit()
        chart.query_context = range_data.json.dumps(
            range_data.query_context(table.id, "Last 60 days", slice_id=chart.id)
        )
        dashboard = range_data.Dashboard(
            dashboard_title="Time range limits",
            slug="time-range-limits",
            slices=[chart],
            json_metadata=range_data.json.dumps(
                {"time_range_limits": range_data.span_policy(30)}
            ),
            published=True,
        )
        range_data.db.session.add(dashboard)
        other_chart = range_data.Slice(
            slice_name="Time range limits other chart",
            viz_type="table",
            datasource_type="table",
            datasource_id=table.id,
            params=range_data.json.dumps({"datasource": f"{table.id}__table"}),
        )
        other_dashboard = range_data.Dashboard(
            dashboard_title="Time range limits other",
            slug="time-range-limits-other",
            slices=[other_chart],
            json_metadata=range_data.json.dumps(
                {"time_range_limits": range_data.span_policy(30)}
            ),
            published=True,
        )
        range_data.db.session.add(other_dashboard)
        range_data.db.session.commit()
        ids = {
            "table": table.id,
            "chart": chart.id,
            "dashboard": dashboard.id,
            "other_chart": other_chart.id,
            "other_dashboard": other_dashboard.id,
        }
    yield ids
    with range_data.app.app_context():
        for dashboard_key in ("dashboard", "other_dashboard"):
            if dashboard := range_data.db.session.get(
                range_data.Dashboard, ids[dashboard_key]
            ):
                dashboard.slices = []
                dashboard.embedded = []
                range_data.db.session.delete(dashboard)
        for chart_key in ("chart", "other_chart"):
            if chart := range_data.db.session.get(range_data.Slice, ids[chart_key]):
                range_data.db.session.delete(chart)
        if table := range_data.db.session.get(range_data.SqlaTable, ids["table"]):
            range_data.db.session.delete(table)
        range_data.db.session.commit()
        with range_data.get_example_database().get_sqla_engine() as engine:
            with engine.begin() as connection:
                connection.execute(
                    range_data.text(f"DROP TABLE IF EXISTS {range_data.TABLE_NAME}")
                )


class LimitsTestCase(range_writes.SupersetTestCase):
    created: list[tuple[type, Any]]

    def track(self, model: Any) -> None:
        self.created.append((type(model), model.uuid))

    @pytest.fixture(autouse=True)
    def _cleanup(self) -> Iterator[None]:
        self.created = []
        yield
        with range_writes.app.app_context():
            range_writes.db.session.rollback()
            for model_cls, uuid in reversed(self.created):
                row = (
                    range_writes.db.session.query(model_cls)
                    .execution_options(
                        **{range_writes.SKIP_VISIBILITY_FILTER_CLASSES: {model_cls}}
                    )
                    .filter_by(uuid=uuid)
                    .one_or_none()
                )
                if row is None:
                    continue
                if isinstance(row, range_writes.Dashboard):
                    row.slices = []
                range_writes.db.session.delete(row)
            range_writes.db.session.commit()

    def dashboard(self, policy: Any = None, **kwargs: Any) -> range_writes.Dashboard:
        admin = range_writes.security_manager.find_user(range_writes.ADMIN_USERNAME)
        dashboard = range_writes.Dashboard(
            dashboard_title=kwargs.pop("title", "Limits writes"),
            slug=kwargs.pop("slug", None),
            json_metadata=range_writes.metadata(policy),
            published=True,
            **kwargs,
        )
        dashboard.editors = range_writes.subjects_from_users([admin])
        range_writes.db.session.add(dashboard)
        range_writes.db.session.commit()
        self.track(dashboard)
        return dashboard

    def assert_unavailable(self, response: Any) -> None:
        assert response.status_code == 503, response.json
        (error,) = response.json["errors"]
        assert error["error_type"] == "TIME_RANGE_LIMIT_ERROR"
        assert error["extra"]["reason_code"] == "POLICY_UNAVAILABLE"
