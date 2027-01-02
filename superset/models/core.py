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

# pylint: disable=too-many-lines, too-many-arguments

"""A collection of ORM sqlalchemy models for Superset"""

from __future__ import annotations

import builtins
import logging
import textwrap
import threading
import time
import weakref
from ast import literal_eval
from collections.abc import Callable, Collection, Iterator
from contextlib import (
    AbstractContextManager,
    contextmanager,
    ExitStack,
    nullcontext,
    suppress,
)
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass, field
from functools import lru_cache
from inspect import signature
from time import monotonic
from typing import (
    Any,
    cast,
    NoReturn,
    Optional,
    TYPE_CHECKING,
    TypeVar,
)

import numpy
import pandas as pd
import sqlalchemy as sqla
import sshtunnel
from cachelib.file import FileSystemCache
from cachelib.redis import RedisCache
from cachelib.simple import SimpleCache
from flask import current_app as app, g, has_app_context
from flask_appbuilder import Model
from flask_babel import gettext as __
from marshmallow.exceptions import ValidationError
from redis.exceptions import WatchError
from sqlalchemy import (
    Boolean,
    Column,
    create_engine,
    DateTime,
    ForeignKey,
    Integer,
    MetaData,
    String,
    Table as SqlaTable,
    Text,
)
from sqlalchemy.engine import Connection, Dialect, Engine, ExceptionContext
from sqlalchemy.engine.reflection import Inspector
from sqlalchemy.engine.url import URL
from sqlalchemy.exc import DBAPIError, NoSuchModuleError, SQLAlchemyError
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import (
    Mapper,
    object_session,
    relationship,
    Session,
    SessionTransaction,
)
from sqlalchemy.orm.attributes import set_committed_value
from sqlalchemy.pool import NullPool, QueuePool
from sqlalchemy.schema import UniqueConstraint
from sqlalchemy.sql import ColumnElement, expression, Select
from superset_core.common.models import Database as CoreDatabase

from superset import db, db_engine_specs, is_feature_enabled
from superset.commands.database.exceptions import DatabaseInvalidError
from superset.constants import (
    EMBEDDED_CREDENTIALS_KEY,
    LRU_CACHE_MAX_SIZE,
    PASSWORD_MASK,
)
from superset.databases.error_provenance import mark_database_engine_error
from superset.databases.utils import make_url_safe
from superset.db_engine_specs.base import BaseEngineSpec, MetricType, TimeGrain
from superset.db_engine_specs.exceptions import SupersetDBAPIError
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import SupersetErrorException, SupersetGenericDBErrorException
from superset.extensions import (
    cache_manager,
    encrypted_field_factory,
    event_logger,
    security_manager,
    ssh_manager_factory,
)
from superset.models.helpers import AuditMixinNullable, ImportExportMixin, UUIDMixin
from superset.result_set import SupersetResultSet
from superset.sql.parse import process_jinja_sql, SQLScript, Table
from superset.superset_typing import (
    DbapiDescription,
    OAuth2ClientConfig,
    ResultSetColumnType,
)
from superset.utils import cache as cache_util, core as utils, json
from superset.utils.backports import StrEnum
from superset.utils.core import get_query_source_from_request, get_username
from superset.utils.database import find_user_for_impersonation
from superset.utils.dates import naive_utcnow
from superset.utils.oauth2 import (
    check_for_oauth2,
    execute_with_oauth2_retry,
    get_oauth2_access_token,
    is_oauth2_retry_active,
    oauth2_client_info_configured,
    OAuth2ClientConfigSchema,
)
from superset.utils.timing_metrics import metric_suffix, timed

metadata = Model.metadata  # pylint: disable=no-member
logger = logging.getLogger(__name__)
T = TypeVar("T")

# Per-process SQLAlchemy engine cache (#27897). Key is
# (database_id, str(sqlalchemy_url), repr(sorted(engine_kwargs.items()))).
# Lock-guarded against the gunicorn-threaded check-then-set race on first
# access. Cache is per-process, per-(URL + final engine_kwargs), so a
# password rotation, host change, or DB_CONNECTION_MUTATOR producing
# different kwargs naturally falls through to a fresh engine.
_ENGINE_CACHE: dict[tuple[int, str, str], Engine] = {}
_ENGINE_CACHE_LOCK = threading.Lock()
# Some connections rarely or never repeat a key: an SSH tunnel gets a new local
# port each time, and some engine specs pass a new token or login object. The
# limit is per database so that they only push out their own engines.
_ENGINE_CACHE_MAX_PER_DATABASE = 100
_DEFAULT_SCHEMA_CACHE_TIMEOUT = 3600
# Wall-clock discovery times can be compared across workers. Renewals retain the
# original time, including when discovery precedes the first cache-key lookup.
_DEFAULT_SCHEMA_DISCOVERIES: weakref.WeakKeyDictionary[Engine, tuple[str, float]] = (
    weakref.WeakKeyDictionary()
)
# Renew shared discovery without writing on every warm cache-key lookup. Holds the
# monotonic time at which an engine may next attempt to publish.
_DEFAULT_SCHEMA_NEXT_PUBLISH_AT: weakref.WeakKeyDictionary[Engine, float] = (
    weakref.WeakKeyDictionary()
)
# Backoff after an unsuccessful publication, so a cache outage costs one attempt
# per interval rather than one per lookup.
_DEFAULT_SCHEMA_RETRY_INTERVAL = 60
_DEFAULT_SCHEMA_CACHE_LOCK = threading.Lock()
# Reads coalesce per key, independently of unrelated reads and publications.
# Bound occupied slots even when a backend never returns, across retry windows.
_DEFAULT_SCHEMA_CACHE_IO_CONDITION = threading.Condition()
_DEFAULT_SCHEMA_CACHE_WAIT = 0.2
_DEFAULT_SCHEMA_CACHE_MAX_FLIGHTS = 16


@dataclass
class _DefaultSchemaCacheFlight:
    """Share a read's deadline and retain late results until expiry."""

    cache_key: str | None
    deadline: float
    completed: threading.Event = field(default_factory=threading.Event)
    result: str | None = None
    publication_key: str | None = None
    expires_at: float = 0


_DEFAULT_SCHEMA_CACHE_FLIGHTS: dict[str | None, _DefaultSchemaCacheFlight] = {}
_DEFAULT_SCHEMA_CACHE_READS: ContextVar[list[tuple[Engine, str]] | None] = ContextVar(
    "default_schema_cache_reads", default=None
)


@contextmanager
def track_default_schema_cache_reads() -> Iterator[list[tuple[Engine, str]]]:
    """Record shared discovery so result writers can detect live contradictions."""
    reads: list[tuple[Engine, str]] = []
    token = _DEFAULT_SCHEMA_CACHE_READS.set(reads)
    try:
        yield reads
    finally:
        _DEFAULT_SCHEMA_CACHE_READS.reset(token)


# Engines that authenticate an embedded guest with the fallback credential. A failed
# sign-in on them is logged for administrators (see
# ``Database._log_rejected_embedded_credential``).
_EMBEDDED_FALLBACK_ENGINES: weakref.WeakSet[Engine] = weakref.WeakSet()
# Set on an exception once its rejection is logged, so a path that both dispatches
# ``handle_error`` and catches the error itself logs it once.
_EMBEDDED_REJECTION_LOGGED = "_superset_embedded_rejection_logged"


def _default_schema_cache_has_room() -> bool:
    """Evict completed results, never occupied slots, before admitting another key.

    The caller holds ``_DEFAULT_SCHEMA_CACHE_IO_CONDITION``.
    """
    if len(_DEFAULT_SCHEMA_CACHE_FLIGHTS) >= _DEFAULT_SCHEMA_CACHE_MAX_FLIGHTS:
        for key, pending in list(_DEFAULT_SCHEMA_CACHE_FLIGHTS.items()):
            if pending.completed.is_set():
                del _DEFAULT_SCHEMA_CACHE_FLIGHTS[key]
    return len(_DEFAULT_SCHEMA_CACHE_FLIGHTS) < _DEFAULT_SCHEMA_CACHE_MAX_FLIGHTS


def _reserve_default_schema_cache_flight(
    cache_key: str | None, deadline: float, publication_key: str | None
) -> tuple[_DefaultSchemaCacheFlight | None, bool]:
    """Select or reserve a flight under ``_DEFAULT_SCHEMA_CACHE_IO_CONDITION``."""
    if cache_key is None and any(
        not pending.completed.is_set()
        for pending in _DEFAULT_SCHEMA_CACHE_FLIGHTS.values()
    ):
        # Warm engines already have a schema; publication is best effort.
        return None, False
    pending = _DEFAULT_SCHEMA_CACHE_FLIGHTS.get(cache_key)
    if pending is None:
        publishing = _DEFAULT_SCHEMA_CACHE_FLIGHTS.get(None)
        if publishing is not None and publishing.publication_key == cache_key:
            # Publication has no schema result for readers. Skip duplicate I/O
            # without spending the read budget waiting for a guaranteed miss.
            return None, False
    if pending is not None:
        if not pending.completed.is_set():
            return pending, False
        if time.monotonic() < pending.expires_at:
            return pending, False
        del _DEFAULT_SCHEMA_CACHE_FLIGHTS[cache_key]
    if time.monotonic() >= deadline or not _default_schema_cache_has_room():
        return None, False
    flight = _DefaultSchemaCacheFlight(
        cache_key, deadline, publication_key=publication_key
    )
    _DEFAULT_SCHEMA_CACHE_FLIGHTS[cache_key] = flight
    return flight, True


def _run_default_schema_cache_operation(
    operation: Callable[[], str | None],
    *,
    cache_key: str | None = None,
    publication_key: str | None = None,
) -> str | None:
    """Coalesce reads within a bounded deadline; skip contended publications."""
    application = app._get_current_object()
    deadline = time.monotonic() + _DEFAULT_SCHEMA_CACHE_WAIT
    with _DEFAULT_SCHEMA_CACHE_IO_CONDITION:
        flight, start = _reserve_default_schema_cache_flight(
            cache_key, deadline, publication_key
        )
        if flight is None:
            return None
        if not start:
            pending = flight
            remaining = min(deadline, pending.deadline) - time.monotonic()
            if _DEFAULT_SCHEMA_CACHE_IO_CONDITION.wait_for(
                pending.completed.is_set, timeout=max(0, remaining)
            ):
                return pending.result
            return None

    def finish() -> None:
        """Release completed I/O slots, preserving successful reads that ran late."""
        with _DEFAULT_SCHEMA_CACHE_IO_CONDITION:
            completed_at = time.monotonic()
            if (
                cache_key is None
                or flight.result is None
                or completed_at <= flight.deadline
            ):
                del _DEFAULT_SCHEMA_CACHE_FLIGHTS[cache_key]
            else:
                flight.expires_at = completed_at + _DEFAULT_SCHEMA_RETRY_INTERVAL
            flight.completed.set()
            _DEFAULT_SCHEMA_CACHE_IO_CONDITION.notify_all()

    def run() -> None:
        """Keep the result available to every request that joined this flight."""
        try:
            with application.app_context():
                flight.result = operation()
        except Exception:  # pylint: disable=broad-except
            # Backstop for unexpected worker failures (app context setup or
            # teardown, bookkeeping bugs): cache I/O errors are caught and
            # logged inside the operations themselves. A failure before the
            # result is set leaves waiters with ``result is None``, so they
            # fall back to the uncached path; logging here routes the
            # traceback through the logger, not the thread excepthook.
            logger.warning(
                "Unexpected failure in the default schema cache worker", exc_info=True
            )
        finally:
            finish()

    worker = threading.Thread(target=run, name="default-schema-cache", daemon=True)
    try:
        worker.start()
    except Exception:  # pylint: disable=broad-except
        finish()
        logger.debug("Unable to start the default schema cache operation")
        return None
    if flight.completed.wait(timeout=max(0, deadline - time.monotonic())):
        return flight.result
    return None


def _decode_default_schema_discovery(value: Any) -> tuple[str, float] | None:
    """Read timestamped discovery, accepting untimestamped legacy cache entries."""
    if isinstance(value, str):
        return value, float("-inf")
    if (
        isinstance(value, dict)
        and isinstance(value.get("schema"), str)
        and isinstance(value.get("discovered_at"), (int, float))
    ):
        return value["schema"], value["discovered_at"]
    return None


def _record_default_schema_discovery(engine: Engine, schema: str) -> float:
    """Retain when the dialect discovered this schema, not when it is renewed."""
    with _DEFAULT_SCHEMA_CACHE_LOCK:
        discovery = _DEFAULT_SCHEMA_DISCOVERIES.get(engine)
        if discovery is None or discovery[0] != schema:
            discovery = (schema, time.time())
            _DEFAULT_SCHEMA_DISCOVERIES[engine] = discovery
        return discovery[1]


def _read_default_schema(cache_key: str) -> str | None:
    """Read shared discovery without holding a request on an unresponsive cache."""

    def read() -> str | None:
        """Treat backend errors and invalid values as a cache miss."""
        try:
            discovery = _decode_default_schema_discovery(
                cache_manager.cache.get(cache_key)
            )
            return discovery[0] if discovery is not None else None
        except Exception:  # pylint: disable=broad-except
            logger.debug("Unable to read the default schema cache")
            return None

    return _run_default_schema_cache_operation(read, cache_key=cache_key)


def _replace_default_schema(
    cache_key: str, value: dict[str, Any], expected: Any, timeout: int
) -> bool:
    """Replace a discovery only if the observed shared value is still current."""
    cache = cache_manager.cache
    backend = cache.cache
    if isinstance(backend, RedisCache):
        # Read from the primary: replicas cannot participate in WATCH/MULTI.
        key = f"{backend._get_prefix()}{cache_key}"  # pylint: disable=protected-access
        with backend._write_client.pipeline() as pipe:  # pylint: disable=protected-access
            try:
                pipe.watch(key)
                if backend.serializer.loads(pipe.get(key)) != expected:
                    return False
                pipe.multi()
                pipe.set(key, backend.serializer.dumps(value), ex=timeout)
                pipe.execute()
                return True
            except WatchError:
                return False
    if isinstance(backend, SimpleCache):
        # SimpleCache is process-local; use its own reentrant operation lock.
        with backend._lock:  # pylint: disable=protected-access
            if cache.get(cache_key) != expected:
                return False
            return bool(cache.set(cache_key, value, timeout=timeout))
    compare_and_set = getattr(backend, "compare_and_set", None)
    if callable(compare_and_set):
        return bool(compare_and_set(cache_key, value, expected, timeout=timeout))
    # An unknown backend can add missing entries, but cannot safely renew them.
    return False


def _publish_default_schema(
    cache_key: str, schema: str, discovered_at: float, timeout: int
) -> str | None:
    """Publish discovery without renewing an older, contradictory schema."""
    # FileSystemCache.add checks for existence before an unconditional set.
    # It cannot safely create discoveries shared by multiple workers.
    backend = cache_manager.cache.cache
    if isinstance(backend, FileSystemCache):
        return None
    value = {"schema": schema, "discovered_at": discovered_at}
    supports_add = True
    try:
        if isinstance(backend, RedisCache):
            # Cachelib's add uses separate SETNX/EXPIRE calls. A late EXPIRE
            # must not extend a newer worker's contradictory publication.
            created = backend._write_client.set(  # pylint: disable=protected-access
                f"{backend._get_prefix()}{cache_key}",  # pylint: disable=protected-access
                backend.serializer.dumps(value),
                nx=True,
                ex=timeout,
            )
        else:
            created = cache_manager.cache.add(cache_key, value, timeout=timeout)
        if created:
            return schema
    except (AttributeError, NotImplementedError):
        supports_add = False
    shared_value = cache_manager.cache.get(cache_key)
    if shared_value is None and supports_add:
        return None
    shared = _decode_default_schema_discovery(shared_value)
    if shared is not None and shared[1] >= discovered_at:
        if shared[0] != schema:
            # A stale worker must neither replace nor extend newer discovery.
            return shared[0]
        value["discovered_at"] = shared[1]
    return (
        schema
        if _replace_default_schema(cache_key, value, shared_value, timeout)
        else None
    )


def _publish_default_schema_if_due(engine: Engine, cache_key: str, schema: str) -> None:
    """
    Publish or renew shared discovery when the engine's interval has elapsed.

    A failed publication is retried after a short backoff. Cache I/O runs outside the
    process-wide lock; concurrent lookups skip it while one attempt is in flight.
    """
    discovered_at = _record_default_schema_discovery(engine, schema)
    with _DEFAULT_SCHEMA_CACHE_LOCK:
        timestamp = monotonic()
        due_at = _DEFAULT_SCHEMA_NEXT_PUBLISH_AT.get(engine)
        if due_at is not None and timestamp < due_at:
            return
        _DEFAULT_SCHEMA_NEXT_PUBLISH_AT[engine] = (
            timestamp + _DEFAULT_SCHEMA_RETRY_INTERVAL
        )

    def publish() -> None:
        """Complete publication and backoff bookkeeping outside the request."""
        interval: float = _DEFAULT_SCHEMA_RETRY_INTERVAL
        try:
            published_schema = _publish_default_schema(
                cache_key, schema, discovered_at, _DEFAULT_SCHEMA_CACHE_TIMEOUT
            )
            if published_schema is not None:
                interval = _DEFAULT_SCHEMA_CACHE_TIMEOUT / 2
                with _DEFAULT_SCHEMA_CACHE_IO_CONDITION:
                    pending = _DEFAULT_SCHEMA_CACHE_FLIGHTS.get(cache_key)
                    if pending is not None and pending.completed.is_set():
                        # Do not let a retained late read contradict this publication.
                        pending.result = published_schema
        except Exception:  # pylint: disable=broad-except
            logger.debug("Unable to write the default schema cache")
        with _DEFAULT_SCHEMA_CACHE_LOCK:
            _DEFAULT_SCHEMA_NEXT_PUBLISH_AT[engine] = timestamp + interval

    _run_default_schema_cache_operation(publish, publication_key=cache_key)


def _log_embedded_rejection(
    database_id: int | None,
    database_name: str,
    *exceptions: BaseException | None,
) -> None:
    """
    Log one rejected embedded sign-in, however many paths report it.

    Only the exception class is logged: the driver's message can carry the username.
    """
    raised = [ex for ex in exceptions if ex is not None]
    if not raised or any(
        getattr(ex, _EMBEDDED_REJECTION_LOGGED, False) for ex in raised
    ):
        return
    for ex in raised:
        setattr(ex, _EMBEDDED_REJECTION_LOGGED, True)
    # Name the driver's own exception class whether or not SQLAlchemy wrapped it.
    original = getattr(raised[0], "orig", None) or raised[0]
    logger.warning(
        "Embedded fallback credential rejected for database %s (id=%s): %s",
        database_name,
        database_id,
        type(original).__name__,
    )


if TYPE_CHECKING:
    from superset_core.queries.types import AsyncQueryHandle, QueryOptions, QueryResult

    from superset.models.sql_lab import Query


class KeyValue(Model):  # pylint: disable=too-few-public-methods
    """Used for any type of key-value store"""

    __tablename__ = "keyvalue"
    id = Column(Integer, primary_key=True)
    value = Column(utils.MediumText(), nullable=False)


class CssTemplate(AuditMixinNullable, UUIDMixin, Model):
    """CSS templates for dashboards"""

    __tablename__ = "css_templates"
    id = Column(Integer, primary_key=True)
    template_name = Column(String(250))
    css = Column(utils.MediumText(), default="")


class Theme(AuditMixinNullable, ImportExportMixin, Model):
    """Themes for dashboards"""

    __tablename__ = "themes"
    __table_args__ = (
        sqla.Index("idx_theme_is_system_default", "is_system_default"),
        sqla.Index("idx_theme_is_system_dark", "is_system_dark"),
    )

    id = Column(Integer, primary_key=True)
    theme_name = Column(String(250))
    json_data = Column(utils.MediumText(), default="")
    is_system = Column(Boolean, default=False, nullable=False)
    is_system_default = Column(Boolean, default=False, nullable=False)
    is_system_dark = Column(Boolean, default=False, nullable=False)

    editors = relationship(
        "Subject",
        secondary="theme_editors",
        passive_deletes=True,
    )

    export_fields = ["theme_name", "json_data"]


class ConfigurationMethod(StrEnum):
    SQLALCHEMY_FORM = "sqlalchemy_form"
    DYNAMIC_FORM = "dynamic_form"


class Database(CoreDatabase, AuditMixinNullable, ImportExportMixin):  # pylint: disable=too-many-public-methods
    """An ORM object that stores Database related information"""

    __tablename__ = "dbs"
    type = "table"
    __table_args__ = (UniqueConstraint("database_name"),)

    id = Column(Integer, primary_key=True)
    verbose_name = Column(String(250), unique=True)
    # short unique name, used in permissions
    database_name = Column(String(250), unique=True, nullable=False)
    sqlalchemy_uri = Column(String(1024), nullable=False)
    password = Column(encrypted_field_factory.create(String(1024)))
    cache_timeout = Column(Integer)
    select_as_create_table_as = Column(Boolean, default=False)
    expose_in_sqllab = Column(Boolean, default=True)
    configuration_method = Column(
        String(255), server_default=ConfigurationMethod.SQLALCHEMY_FORM.value
    )
    allow_run_async = Column(Boolean, default=False)
    allow_file_upload = Column(Boolean, default=False)
    allow_ctas = Column(Boolean, default=False)
    allow_cvas = Column(Boolean, default=False)
    allow_dml = Column(Boolean, default=False)
    force_ctas_schema = Column(String(250))
    extra = Column(
        Text,
        default=textwrap.dedent(
            """\
    {
        "metadata_params": {},
        "engine_params": {},
        "metadata_cache_timeout": {},
        "schemas_allowed_for_file_upload": []
    }
    """
        ),
    )
    encrypted_extra = Column(encrypted_field_factory.create(Text), nullable=True)
    impersonate_user = Column(Boolean, default=False)
    server_cert = Column(encrypted_field_factory.create(Text), nullable=True)
    is_managed_externally = Column(Boolean, nullable=False, default=False)
    external_url = Column(Text, nullable=True)

    export_fields = [
        "database_name",
        "sqlalchemy_uri",
        "cache_timeout",
        "expose_in_sqllab",
        "allow_run_async",
        "allow_ctas",
        "allow_cvas",
        "allow_dml",
        "allow_file_upload",
        "force_ctas_schema",
        "extra",
        "impersonate_user",
        "configuration_method",
    ]
    extra_import_fields = [
        "password",
        "is_managed_externally",
        "external_url",
        "encrypted_extra",
        "impersonate_user",
        "ssh_tunnel",
    ]
    export_children = ["tables"]

    def __repr__(self) -> str:
        return self.name

    @property
    def name(self) -> str:
        return self.verbose_name if self.verbose_name else self.database_name

    @property
    def allows_subquery(self) -> bool:
        return self.db_engine_spec.allows_subqueries

    @property
    def function_names(self) -> list[str]:
        try:
            return self.db_engine_spec.get_function_names(self)
        except (DBAPIError, SupersetDBAPIError) as ex:
            # an unreachable database is an expected, transient condition
            logger.warning(
                "Unable to fetch database function names: %s",
                str(ex),
            )
        except Exception as ex:  # pylint: disable=broad-except
            # function_names property is used in bulk APIs and should not hard crash
            # more info in: https://github.com/apache/superset/issues/9678
            logger.error(
                "Failed to fetch database function names with error: %s",
                str(ex),
                exc_info=True,
            )
        return []

    @property
    def allows_cost_estimate(self) -> bool:
        extra = self.get_extra() or {}
        cost_estimate_enabled: bool = extra.get("cost_estimate_enabled")  # type: ignore

        return (
            self.db_engine_spec.get_allow_cost_estimate(extra) and cost_estimate_enabled
        )

    @property
    def allows_virtual_table_explore(self) -> bool:
        extra = self.get_extra()
        return bool(extra.get("allows_virtual_table_explore", True))

    @property
    def explore_database_id(self) -> int:
        return self.get_extra().get("explore_database_id", self.id)

    @property
    def disable_data_preview(self) -> bool:
        # this will prevent any 'trash value' strings from going through
        return self.get_extra().get("disable_data_preview", False) is True

    @property
    def disable_drill_to_detail(self) -> bool:
        # this will prevent any 'trash value' strings from going through
        return self.get_extra().get("disable_drill_to_detail", False) is True

    @property
    def disable_sampling_read_limit_override(self) -> bool:
        return (
            self.get_extra().get("disable_sampling_read_limit_override", False) is True
        )

    def sampling_read_limit_retry_sql(self, sql: str) -> str | None:
        """Build the bounded-read retry form of a failed sampling query.

        Honors the per-database ``disable_sampling_read_limit_override`` extra
        flag before delegating to the engine spec, so operators can keep all
        reads governed by their configured limits. Returns ``None`` when no
        retry should be attempted (opt-out set, or the engine has no
        bounded-read override).
        """
        if self.disable_sampling_read_limit_override:
            return None
        return self.db_engine_spec.apply_sampling_read_limit_override(sql)

    def run_with_sampling_read_limit_retry(
        self,
        sql: str,
        run: Callable[[str], Any],
    ) -> Any:
        """Run a system-generated sampling query, retrying with a bounded read.

        Executes ``run(sql)`` unchanged first, so deployments whose sampling
        queries already succeed never see altered SQL (including ClickHouse
        ``readonly=1`` users, which reject in-query SETTINGS changes). Only
        when the engine rejects the statement with a read-limit error (e.g.
        ClickHouse ``max_rows_to_read`` / TOO_MANY_ROWS) is the query retried
        once with the engine's bounded-read override appended, returning a
        partial result instead of erroring.

        Callers must only route sampling statements generated by Superset for
        a physical-table dataset through this retry — never a virtual
        dataset's user-authored base query, which stays fully governed by
        operator read limits.

        Note that ``run`` implementations going through ``get_df`` re-apply
        the operator's ``SQL_QUERY_MUTATOR`` to the retry SQL. ClickHouse
        accepts the override with mutator-added comments (any position) and
        subquery wrapping; a mutator that appends non-comment clauses after
        the statement is not supported here — the retry then fails and the
        original read-limit error is surfaced.
        """
        try:
            return run(sql)
        except Exception as ex:
            retry_sql = self.sampling_read_limit_retry_sql(sql)
            if retry_sql is None or not self.db_engine_spec.is_read_limit_error(ex):
                raise
            logger.warning(
                "Read limit rejected system sampling query on database %s; "
                "retrying with the engine's bounded-read override: %s",
                self.unique_name,
                str(ex),
            )
            try:
                return run(retry_sql)
            except Exception as retry_ex:
                # The retry is best-effort (e.g. readonly connections reject
                # in-query SETTINGS changes); surface the original read-limit
                # error, which is the root cause.
                logger.warning(
                    "Bounded-read retry failed on database %s: %s",
                    self.unique_name,
                    str(retry_ex),
                )
                raise ex from retry_ex

    @property
    def allow_multi_catalog(self) -> bool:
        return self.get_extra().get("allow_multi_catalog", False)

    @property
    def schema_options(self) -> dict[str, Any]:
        """Additional schema display config for engines with complex schemas"""
        return self.get_extra().get("schema_options", {})

    @property
    def data(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.database_name,
            "backend": self.backend,
            "configuration_method": self.configuration_method,
            "allows_subquery": self.allows_subquery,
            "allows_cost_estimate": self.allows_cost_estimate,
            "allows_virtual_table_explore": self.allows_virtual_table_explore,
            "explore_database_id": self.explore_database_id,
            "schema_options": self.schema_options,
            "parameters": self.parameters,
            "disable_data_preview": self.disable_data_preview,
            "disable_drill_to_detail": self.disable_drill_to_detail,
            "allow_multi_catalog": self.allow_multi_catalog,
            "parameters_schema": self.parameters_schema,
            "engine_information": self.engine_information,
        }

    @property
    def unique_name(self) -> str:
        return self.database_name

    @property
    def url_object(self) -> URL:
        return make_url_safe(self.sqlalchemy_uri_decrypted)

    @property
    def backend(self) -> str:
        return self.url_object.get_backend_name()

    @property
    def driver(self) -> str:
        try:
            return self.url_object.get_driver_name()
        except NoSuchModuleError:
            # Driverless connections must still open in the URI repair form.
            return ""

    @property
    def masked_encrypted_extra(self) -> str | None:
        return self.db_engine_spec.mask_encrypted_extra(self.encrypted_extra)

    @property
    def parameters(self) -> dict[str, Any]:
        # Database parameters are a dictionary of values that are used to make up
        # the sqlalchemy_uri
        # When returning the parameters we should use the masked SQLAlchemy URI and the
        # masked ``encrypted_extra`` to prevent exposing sensitive credentials.
        try:
            make_url_safe(self.sqlalchemy_uri)
            encrypted_config = {}
            if (masked_encrypted_extra := self.masked_encrypted_extra) is not None:
                with suppress(TypeError, json.JSONDecodeError):
                    encrypted_config = json.loads(masked_encrypted_extra)
            parameters = self.db_engine_spec.get_parameters_from_database(
                self,
                encrypted_extra=encrypted_config,
            )
        except Exception:  # pylint: disable=broad-except
            parameters = {}

        return parameters

    @property
    def parameters_schema(self) -> dict[str, Any]:
        try:
            parameters_schema = self.db_engine_spec.parameters_json_schema()  # type: ignore
        except Exception:  # pylint: disable=broad-except
            parameters_schema = {}
        return parameters_schema

    @property
    def metadata_cache_timeout(self) -> dict[str, Any]:
        return self.get_extra().get("metadata_cache_timeout", {})

    def _metadata_cache_timeout_value(self, key: str) -> int | None:
        """Older database forms stored these timeouts as strings."""
        try:
            return int(self.metadata_cache_timeout[key])
        except (KeyError, TypeError, ValueError):
            return None

    @property
    def catalog_cache_enabled(self) -> bool:
        return "catalog_cache_timeout" in self.metadata_cache_timeout

    @property
    def catalog_cache_timeout(self) -> int | None:
        return self._metadata_cache_timeout_value("catalog_cache_timeout")

    @property
    def schema_cache_enabled(self) -> bool:
        return "schema_cache_timeout" in self.metadata_cache_timeout

    @property
    def schema_cache_timeout(self) -> int | None:
        return self._metadata_cache_timeout_value("schema_cache_timeout")

    @property
    def table_cache_enabled(self) -> bool:
        return "table_cache_timeout" in self.metadata_cache_timeout

    @property
    def table_cache_timeout(self) -> int | None:
        return self._metadata_cache_timeout_value("table_cache_timeout")

    @property
    def default_schemas(self) -> list[str]:
        return self.get_extra().get("default_schemas", [])

    @property
    def connect_args(self) -> dict[str, Any]:
        return self.get_extra().get("engine_params", {}).get("connect_args", {})

    @property
    def engine_information(self) -> dict[str, Any]:
        try:
            engine_information = self.db_engine_spec.get_public_information()
        except Exception:  # pylint: disable=broad-except
            return {}
        try:
            engine_information["oauth2_enabled"] = self.is_oauth2_enabled()
        except Exception:  # pylint: disable=broad-except
            engine_information["oauth2_enabled"] = False
        return engine_information

    def stored_sensitive_fields(self) -> dict[str, str]:
        """
        Label of each sensitive field stored in `encrypted_extra`, by concrete path.

        Only string values count, sorted by path. Paths declared exactly use their
        declared label, any other path its last segment. A missing or malformed
        `encrypted_extra` gives an empty dict.
        """
        config = self._stored_encrypted_extra()
        spec = self.db_engine_spec
        labels = spec.encrypted_extra_sensitive_field_labels()
        return {
            path: labels.get(path, path.rsplit(".", 1)[-1])
            for path in json.get_sensitive_field_paths(
                config, spec.encrypted_extra_sensitive_field_paths()
            )
        }

    def stored_secret_expirations(self) -> dict[str, dict[str, Any]]:
        """
        Expiry of each JWT stored at a sensitive field of `encrypted_extra`.

        Keyed by concrete path like `stored_sensitive_fields`, as
        `{"expires_at": <ISO 8601 UTC>, "expired": <bool>}`, read from the token's
        unverified `exp` claim. Other values, and a missing or malformed
        `encrypted_extra`, give no entry.
        """
        return json.get_sensitive_field_expirations(
            self._stored_encrypted_extra(),
            self.db_engine_spec.encrypted_extra_sensitive_field_paths(),
        )

    def _stored_encrypted_extra(self) -> dict[str, Any]:
        """
        `encrypted_extra` parsed as a dict; ``{}`` when missing or malformed.

        The result is kept until the stored value changes, so the callers on one
        request, such as the connection endpoint, share a single parse.
        """
        raw = self.encrypted_extra
        cached = getattr(self, "_parsed_encrypted_extra", None)
        if cached is not None and cached[0] == raw:
            return cached[1]
        try:
            parsed = json.loads(raw or "{}")
        except (TypeError, json.JSONDecodeError):
            parsed = {}
        if not isinstance(parsed, dict):
            parsed = {}
        self._parsed_encrypted_extra = (raw, parsed)
        return parsed

    @classmethod
    def get_password_masked_url_from_uri(  # pylint: disable=invalid-name
        cls, uri: str
    ) -> URL:
        sqlalchemy_url = make_url_safe(uri)
        return cls.get_password_masked_url(sqlalchemy_url)

    @classmethod
    def get_password_masked_url(cls, masked_url: URL) -> URL:
        url_copy = deepcopy(masked_url)
        if url_copy.password is not None:
            url_copy = url_copy.set(password=PASSWORD_MASK)
        return url_copy

    def set_sqlalchemy_uri(self, uri: str) -> None:
        conn = make_url_safe(uri.strip())
        custom_password_store = app.config["SQLALCHEMY_CUSTOM_PASSWORD_STORE"]
        if conn.password != PASSWORD_MASK and not custom_password_store:
            # do not over-write the password with the password mask
            self.password = conn.password
        conn = conn.set(password=PASSWORD_MASK if conn.password else None)
        # Store the literal PASSWORD_MASK sentinel (not the real secret -
        # that already went to self.password above), so later code that
        # compares conn.password against PASSWORD_MASK to detect an
        # unchanged password keeps working. SQLAlchemy 2.0 changed
        # str(URL) to substitute its own "***" for any password rather
        # than rendering the value verbatim (str(conn) under 1.4), so
        # render_as_string(hide_password=False) is required here.
        self.sqlalchemy_uri = conn.render_as_string(hide_password=False)

    def get_effective_user(self, object_url: URL) -> str | None:
        """
        Get the effective user, especially during impersonation.

        :param object_url: SQL Alchemy URL object
        :return: The effective username
        """

        return (
            username
            if (username := get_username())
            else object_url.username
            if self.impersonate_user
            else None
        )

    def get_impersonation_email(self, object_url: URL | None = None) -> str | None:
        """
        Get the email address of the user being impersonated.

        Resolves the effective login against the metadata database. DB engine
        specs that need the email (or a part of it) to build a connection must
        call this rather than looking the login up themselves: the lookup is a
        metadata-DB read that can inherit a failed transaction from earlier in
        the request, and centralising it keeps that handling in one place.

        :param object_url: URL to read the login from; defaults to this
            database's own URL
        :return: The impersonated user's email, or ``None`` if there is no
            effective user or the login has no email on record
        """
        username = self.get_effective_user(object_url or self.url_object)
        if not username:
            return None

        user = find_user_for_impersonation(username)
        return user.email if user and user.email else None

    def get_impersonation_username(self, object_url: URL | None = None) -> str | None:
        """
        Get the username to impersonate on the analytic database.

        With ``IMPERSONATE_WITH_EMAIL_PREFIX`` enabled this is the local part of
        the user's email address; otherwise it is the effective login. Falls
        back to the login when the flag is on but the user has no email on
        record, matching the behaviour of a connection made without the flag.

        :param object_url: URL to read the login from; defaults to this
            database's own URL
        :return: The username to connect as, or ``None`` if there is no
            effective user
        """
        username = self.get_effective_user(object_url or self.url_object)
        if not username or not is_feature_enabled("IMPERSONATE_WITH_EMAIL_PREFIX"):
            return username

        email = self.get_impersonation_email(object_url)
        return email.split("@")[0] if email else username

    @contextmanager
    def get_sqla_engine(  # pylint: disable=too-many-arguments
        self,
        catalog: str | None = None,
        schema: str | None = None,
        nullpool: bool = True,
        source: utils.QuerySource | None = None,
    ) -> Engine:
        """
        Context manager for a SQLAlchemy engine.

        This method will return a context manager for a SQLAlchemy engine. Using the
        context manager (as opposed to the engine directly) is important because we need
        to potentially establish SSH tunnels before the connection is created, and clean
        them up once the engine is no longer used.
        """

        sqlalchemy_uri = self.sqlalchemy_uri_decrypted

        ssh_context_manager = (
            ssh_manager_factory.instance.create_tunnel(
                ssh_tunnel=self.ssh_tunnel,
                sqlalchemy_database_uri=sqlalchemy_uri,
            )
            if self.ssh_tunnel
            else nullcontext()
        )

        with ssh_context_manager as ssh_context:
            if ssh_context:
                logger.info(
                    "[SSH] Successfully created tunnel w/ %s tunnel_timeout + %s "
                    "ssh_timeout at %s",
                    sshtunnel.TUNNEL_TIMEOUT,
                    sshtunnel.SSH_TIMEOUT,
                    ssh_context.local_bind_address,
                )
                sqlalchemy_uri = ssh_manager_factory.instance.build_sqla_url(
                    sqlalchemy_uri,
                    ssh_context,
                )

            engine_context_manager = app.config["ENGINE_CONTEXT_MANAGER"]
            with engine_context_manager(self, catalog, schema):
                with check_for_oauth2(self):
                    prequeries = self.db_engine_spec.get_prequeries(
                        database=self,
                        catalog=catalog,
                        schema=schema,
                    )
                    # Prequeries attach a per-call ``connect`` listener below
                    # (and remove it on exit). SQLAlchemy's listener collection
                    # is an unlocked deque, so mutating it on an engine shared
                    # via ``_ENGINE_CACHE`` races with concurrent connection
                    # checkouts iterating the same deque ("RuntimeError: deque
                    # mutated during iteration", surfacing as 500s). Request a
                    # private, uncached engine whenever prequeries are present
                    # so the listener add/remove never touches a shared object.
                    engine = self._get_sqla_engine(
                        catalog=catalog,
                        schema=schema,
                        nullpool=nullpool,
                        source=source,
                        sqlalchemy_uri=sqlalchemy_uri,
                        cacheable=not prequeries,
                    )
                    from superset.sql.execution.cancellation import cancellable_engine

                    with cancellable_engine(self, engine, catalog, schema):
                        if prequeries:
                            # SQLAlchemy connect event: runs prequeries on every new
                            # DBAPI connection (e.g. SET search_path for PostgreSQL).
                            def run_prequeries(
                                dbapi_connection: Any,
                                connection_record: Any,  # pylint: disable=unused-argument
                            ) -> None:
                                self.db_engine_spec.prepare_connection(dbapi_connection)
                                cursor = dbapi_connection.cursor()
                                try:
                                    from superset.sql.execution.cancellation import (
                                        cancellable_cursor,
                                        check_query_deadline,
                                        query_executed,
                                    )

                                    with (
                                        self.db_engine_spec.cursor_context(cursor),
                                        cancellable_cursor(
                                            self, cursor, catalog, schema
                                        ),
                                    ):
                                        for prequery in prequeries:
                                            check_query_deadline()
                                            cursor.execute(prequery)
                                            query_executed()
                                finally:
                                    cursor.close()

                            sqla.event.listen(engine, "connect", run_prequeries)
                            try:
                                yield engine
                            finally:
                                sqla.event.remove(engine, "connect", run_prequeries)
                                # The engine is private (cacheable=False above), so
                                # nothing else can hold a reference: dispose it to
                                # release its pool immediately. With the default
                                # nullpool=True this is a no-op safety net; it
                                # matters if a caller ever passes nullpool=False,
                                # where each private engine would otherwise keep a
                                # short-lived QueuePool alive until GC.
                                engine.dispose()
                        else:
                            yield engine

    def _get_sqla_engine(  # pylint: disable=too-many-locals  # noqa: C901
        self,
        catalog: str | None = None,
        schema: str | None = None,
        nullpool: bool = True,
        source: utils.QuerySource | None = None,
        sqlalchemy_uri: str | None = None,
        cacheable: bool = True,
    ) -> Engine:
        sqlalchemy_url = make_url_safe(
            sqlalchemy_uri if sqlalchemy_uri else self.sqlalchemy_uri_decrypted
        )
        self.db_engine_spec.validate_database_uri(sqlalchemy_url)

        extra = self.get_extra(source)
        engine_kwargs = extra.get("engine_params", {})
        if nullpool:
            engine_kwargs["poolclass"] = NullPool
        connect_args = engine_kwargs.setdefault("connect_args", {})

        # modify URL/args for a specific catalog/schema
        sqlalchemy_url, connect_args = self.db_engine_spec.adjust_engine_params(
            uri=sqlalchemy_url,
            connect_args=connect_args,
            catalog=self.db_engine_spec.get_catalog_for_connection(
                self, sqlalchemy_url, catalog
            ),
            schema=schema,
        )
        engine_kwargs["connect_args"] = connect_args

        effective_username = self.get_impersonation_username(sqlalchemy_url)

        embedded_fallback = self.embedded_fallback_applies()
        # Ahead of `get_oauth2_config()`, which raises on an incomplete client.
        if self.embedded_guest_missing_oauth2_client():
            # Impersonating a guest here would run on whatever identity the engine
            # derives from the URL -- for Snowflake, the base account, with no error
            # or warning.
            self.refuse_embedded_guest(
                '"Impersonate logged in user" is turned on but the connection has '
                "no usable OAuth2 client information, so there is no identity to "
                'serve embedded viewers under. Either turn off "Impersonate logged '
                'in user" on the connection, which serves embedded viewers under '
                "the connection's own credential, or configure OAuth2 client "
                "information (on the connection or in DATABASE_OAUTH2_CLIENTS) and "
                "add embedded guest credentials. An imported connection can also "
                "arrive in this state when its OAuth2 and embedded guest settings "
                "were not carried over."
            )
        # Embedded guests do not use OAuth2 tokens or redirect URLs, including when
        # a worker restores their identity without a request context.
        oauth2_config = None if embedded_fallback else self.get_oauth2_config()
        access_token = (
            get_oauth2_access_token(
                oauth2_config,
                self.id,
                g.user.id,
                self.db_engine_spec,
            )
            if oauth2_config and hasattr(g, "user") and hasattr(g.user, "id")
            else None
        )
        masked_url = self.get_password_masked_url(sqlalchemy_url)
        logger.debug("Database._get_sqla_engine(). Masked URL: %s", str(masked_url))

        if embedded_fallback:
            embedded_credentials = self.get_embedded_fallback_credentials()
            if embedded_credentials is None:
                # Falling through to the base credential here is the failure mode this
                # whole feature exists to prevent: an embedded viewer would silently
                # query as whichever user the connection URL carries. That happens on
                # a per-user OAuth2 connection with no (or a half-filled)
                # credential configured -- none of which the viewer or
                # the dashboard author can see. Refuse instead.
                self.refuse_embedded_guest(
                    'the connection uses OAuth2 with "Impersonate logged in user" '
                    "turned on but has no complete embedded guest credential. Add "
                    'one under "Embedded guest credentials" on the connection: a '
                    "username with a password or a key pair."
                )

            # Deliberately *instead of* impersonation, not alongside it, and this is
            # load-bearing twice over. First, an engine spec that opts in sets its
            # OAuth2 authenticator during impersonation whether or not a token exists,
            # so skipping it is what lets the stored credential authenticate at all.
            # Second, `effective_username` above resolves to `g.user.username`, and a
            # `GuestUser` carries whatever username the guest token claims -- so going
            # through impersonation would let whoever mints the token choose the
            # connection identity.
            #
            # How the credential reaches the driver is the engine's business -- a
            # password on the URL, a PEM key in connect_args. Both the URL and the
            # engine kwargs participate in the cache key below, keeping guest and
            # OAuth engines separate even when they use the same database username.
            sqlalchemy_url, engine_kwargs = (
                self.db_engine_spec.apply_embedded_credentials(
                    self,
                    embedded_credentials,
                    sqlalchemy_url,
                    engine_kwargs,
                )
            )
            # Hooks must receive the selected connection identity, not the
            # username claim supplied by the guest token.
            effective_username = sqlalchemy_url.username
        elif self.impersonate_user:
            sqlalchemy_url, engine_kwargs = self.db_engine_spec.impersonate_user(
                self,
                effective_username,
                access_token,
                sqlalchemy_url,
                engine_kwargs,
            )

        self.update_params_from_encrypted_extra(engine_kwargs)

        # Overrides of ``adjust_engine_params`` that skip ``super()`` (e.g. Doris)
        # never apply the spec's enforced connection arguments, and
        # ``encrypted_extra`` can replace ``connect_args`` wholesale, so re-apply
        # them last. A non-dict ``connect_args`` (``null``, list of pairs) is
        # coerced into a fresh dict.
        if enforced_connect_args := self.db_engine_spec.get_enforced_connect_args(
            sqlalchemy_url
        ):
            engine_kwargs["connect_args"] = {
                **dict(engine_kwargs.get("connect_args") or {}),
                **enforced_connect_args,
            }

        if DB_CONNECTION_MUTATOR := app.config["DB_CONNECTION_MUTATOR"]:  # noqa: N806
            source = source or get_query_source_from_request()

            sqlalchemy_url, engine_kwargs = DB_CONNECTION_MUTATOR(
                sqlalchemy_url,
                engine_kwargs,
                effective_username,
                security_manager,
                source,
            )
        # Per-process engine cache (#27897). SQLAlchemy expects ``create_engine``
        # to be called once per process per URL so its connection pool can do
        # its job. Recreating the engine every call defeats the pool that
        # operators configure via ``DB_CONNECTION_MUTATOR`` (e.g. duckdb with a
        # size-1 queue). Cache regardless of ``nullpool``: even a NullPool
        # engine has nontrivial construction cost (URL parsing, dialect
        # resolution, connect_args setup, and re-running the mutator), and
        # production callsites pass ``nullpool=True`` by default — gating the
        # cache on ``not nullpool`` would leave it dormant everywhere it
        # actually matters. Unsaved instances (``self.id is None``) are
        # excluded so two distinct in-memory ``Database`` objects with the
        # same URI can't collide on a shared cache entry. Callers that need to
        # mutate the engine's event listeners (``get_sqla_engine`` with
        # prequeries) pass ``cacheable=False`` for a private engine: listener
        # registration on a shared engine races with concurrent connection
        # checkouts iterating the same unlocked listener deque.
        cache_key: tuple[int, str, str] | None = None
        if cacheable and self.id is not None:
            cache_key = (
                self.id,
                # SQLAlchemy 2.0 changed str(URL) to always substitute
                # "***" for the password rather than rendering the real
                # value (str(url) under 1.4). Using it here would make
                # the cache key blind to password rotation - the module
                # comment above depends on the key changing when the
                # password does, so render_as_string(hide_password=False)
                # is required to preserve that behavior.
                sqlalchemy_url.render_as_string(hide_password=False),
                repr(sorted(engine_kwargs.items())),
            )
            with _ENGINE_CACHE_LOCK:
                if cached := _ENGINE_CACHE.pop(cache_key, None):
                    # Reinsert at the end: the first keys are the least recently used.
                    _ENGINE_CACHE[cache_key] = cached
                    return cached
        try:
            engine = create_engine(sqlalchemy_url, **engine_kwargs)
        except Exception as ex:
            raise self.db_engine_spec.get_dbapi_mapped_exception(ex) from ex
        if cacheable:
            # Private engines' per-call session SQL is not captured by URL or kwargs.
            # Only reusable engines can share schema discovery. Hash the effective
            # identity so cache keys and values contain no connection credentials.
            engine.update_execution_options(
                superset_engine_identity=cache_util.generate_cache_key(
                    {
                        "url": sqlalchemy_url.render_as_string(hide_password=False),
                        "kwargs": repr(sorted(engine_kwargs.items())),
                    }
                )
            )
            engine_ref = weakref.ref(engine)

            def record_schema_discovery(
                dbapi_connection: Any, connection_record: Any
            ) -> None:
                """Record discovery even if execution precedes key collection."""
                if (selected := engine_ref()) is not None:
                    schema = selected.dialect.default_schema_name
                    if schema is not None:
                        _record_default_schema_discovery(selected, schema)

            sqla.event.listen(engine, "connect", record_schema_discovery)
        sqla.event.listen(engine, "handle_error", mark_database_engine_error)
        if embedded_fallback:
            self._log_rejected_embedded_credential(engine)
        self.db_engine_spec.register_engine_events(engine)
        if cache_key is not None:
            with _ENGINE_CACHE_LOCK:
                _ENGINE_CACHE[cache_key] = engine
                keys = [k for k in _ENGINE_CACHE if k[0] == cache_key[0]]
                evicted = [
                    _ENGINE_CACHE.pop(k) for k in keys[:-_ENGINE_CACHE_MAX_PER_DATABASE]
                ]
            _dispose_evicted_engines(evicted)
        return engine

    def _log_rejected_embedded_credential(self, engine: Engine) -> None:
        """
        Log when the database refuses an embedded guest's fallback credential.

        Viewers only ever see a generic error, so this is how an administrator
        finds a wrong password, an expired token or a mismatched key. Only the
        exception class is logged: the driver's message can carry the username.
        """
        # Captured now: a cached engine can outlive this instance's session.
        database_id, database_name = self.id, self.database_name
        _EMBEDDED_FALLBACK_ENGINES.add(engine)

        def log_rejection(context: ExceptionContext) -> None:
            # No connection means the failure happened while connecting, not in
            # a statement.
            if context.connection is None:
                _log_embedded_rejection(
                    database_id,
                    database_name,
                    context.original_exception,
                    context.sqlalchemy_exception,
                )

        sqla.event.listen(engine, "handle_error", log_rejection)

    def add_database_to_signature(
        self,
        func: Callable[..., None],
        args: list[Any],
    ) -> list[Any]:
        """
        Examines a function signature looking for a database param.
        If the signature requires a database, the function appends self in the
        proper position.
        """

        # PR #30674 changed the signature of the method to include database.
        # This ensures that the change is backwards compatible
        sig = signature(func)
        if "database" in (params := sig.parameters.keys()):
            args.insert(list(params).index("database"), self)
        return args

    @contextmanager
    def get_raw_connection(
        self,
        catalog: str | None = None,
        schema: str | None = None,
        nullpool: bool = True,
        source: utils.QuerySource | None = None,
    ) -> Connection:
        @contextmanager
        def open_connection() -> Iterator[Connection]:
            with self.get_sqla_engine(
                catalog=catalog,
                schema=schema,
                nullpool=nullpool,
                source=source,
            ) as engine:
                with check_for_oauth2(self):
                    try:
                        raw_connection = engine.raw_connection()
                    except Exception as ex:
                        # SQLAlchemy 2 doesn't dispatch ``handle_error`` for a
                        # failed ``raw_connection()``, which is how chart data on
                        # a physical table connects, so log a rejected embedded
                        # sign-in here too.
                        if engine in _EMBEDDED_FALLBACK_ENGINES:
                            _log_embedded_rejection(self.id, self.database_name, ex)
                        raise
                    try:
                        self.db_engine_spec.prepare_connection(
                            raw_connection.dbapi_connection
                        )
                        yield raw_connection
                    except BaseException:
                        # The caller's error is the one worth reporting; a failure
                        # while releasing the connection must not replace it.
                        self._close_raw_connection(engine, raw_connection, False)
                        raise
                    else:
                        self._close_raw_connection(engine, raw_connection, True)

        with self._open_with_oauth2_retry(
            open_connection, rollback_failed_flush=True
        ) as conn:
            yield conn

    @staticmethod
    @contextmanager
    def _rolling_back_failed_flush() -> Iterator[None]:
        """
        Roll back a session deactivated by a failed flush before re-raising.

        For callers that look up the engine outside ``get_raw_connection``, such
        as chart data compiling its query: a refreshed OAuth2 token staged by an
        earlier engine lookup is flushed by the next ORM read, wherever that is.
        """
        try:
            yield
        except Exception:
            Database._rollback_deactivated_session()
            raise

    @staticmethod
    def _rollback_deactivated_session() -> None:
        """
        Roll back the request-scoped session if a failed flush deactivated it.

        Opening a connection can refresh and stage an OAuth2 token, and a failed
        flush of it leaves the session unusable: later ORM access in the same
        request would raise ``PendingRollbackError`` in place of the real error.
        The rollback itself must not replace the error being raised.
        """
        if db.session.is_active:
            return
        try:
            db.session.rollback()  # pylint: disable=consider-using-transaction
        except Exception:  # pylint: disable=broad-except
            logger.warning("Unable to roll back the session", exc_info=True)

    @staticmethod
    def _close_raw_connection(
        engine: Engine, raw_connection: Connection, raise_on_error: bool
    ) -> None:
        """
        Release a pooled connection, keeping driver errors typed.

        Returning a connection to the pool rolls it back, which runs on the
        database and can fail (for example, a database that has reached its
        request limit rejects the rollback). The driver raises that error as is,
        outside SQLAlchemy's error wrapping, so callers catching
        ``SQLAlchemyError`` never see it. It is re-raised as a ``DBAPIError``, or
        only logged when another error is already propagating.
        """
        try:
            raw_connection.close()
        except SQLAlchemyError:
            if raise_on_error:
                raise
            logger.warning("Failed to release database connection", exc_info=True)
        except Exception as ex:  # pylint: disable=broad-except
            dbapi = getattr(engine.dialect, "dbapi", None)
            base_error = getattr(dbapi, "Error", None)
            if base_error is None or not isinstance(ex, base_error):
                raise
            logger.warning(
                "Failed to release database connection: %s", ex, exc_info=True
            )
            if raise_on_error:
                raise DBAPIError.instance(None, None, ex, base_error) from ex

    @contextmanager
    def _open_with_oauth2_retry(
        self,
        open_context: Callable[[], AbstractContextManager[T]],
        rollback_failed_flush: bool = False,
    ) -> Iterator[T]:
        """
        Enter ``open_context()``, refreshing a rejected OAuth2 token once.

        Some databases (Snowflake, for example) reject an access token when the
        connection logs in. If the token store still holds that token as unexpired,
        the valid refresh token is never used and the user is asked to sign in
        again. Only entering the context is retried: the caller's block has not run,
        so nothing has been executed on the database. Errors raised by the caller's
        block are not retried here.

        ``rollback_failed_flush`` rolls back a session deactivated by a failed
        flush before the error propagates. Callers whose own error handling
        reads the deactivated session (``get_inspector`` under the executor)
        leave it off.
        """
        user_id = getattr(getattr(g, "user", None), "id", None)
        if user_id is None or not self.is_oauth2_enabled() or is_oauth2_retry_active():
            # No user token to refresh, or an outer operation owns the recovery.
            with open_context() as value:
                yield value
            return

        with ExitStack() as stack:
            try:
                value = execute_with_oauth2_retry(
                    self,
                    lambda: stack.enter_context(open_context()),
                )
            except Exception:
                if rollback_failed_flush:
                    self._rollback_deactivated_session()
                raise
            yield value

    def get_default_catalog(self) -> str | None:
        """
        Return the default configured catalog for the database.
        """
        return self.db_engine_spec.get_default_catalog(self)

    def folds_catalog_spellings(self) -> bool:
        """
        Whether this connection can know its default catalog under several
        stored spellings: its engine folds them (see ``normalize_catalog``) and
        it is limited to its default catalog. Checked before anything that would
        resolve the default catalog, which can open a connection on some engines.
        """
        # pylint: disable=import-outside-toplevel
        from superset.db_engine_specs.base import BaseEngineSpec

        return not self.allow_multi_catalog and (
            self.db_engine_spec.normalize_catalog.__func__  # type: ignore[attr-defined]
            is not BaseEngineSpec.normalize_catalog.__func__  # type: ignore[attr-defined]
        )

    def normalize_catalog(self, catalog: str | None) -> str | None:
        """
        Return the stored name of a catalog; see ``BaseEngineSpec.normalize_catalog``.

        Only a connection limited to its default catalog folds: with multi-catalog
        enabled another spelling may name a distinct, case-sensitive catalog.
        """
        if not catalog or self.allow_multi_catalog:
            return catalog
        return self.db_engine_spec.normalize_catalog(self, catalog)

    def get_default_schema(self, catalog: str | None) -> str | None:
        """
        Return the default schema for the database.
        """
        return self.db_engine_spec.get_default_schema(self, catalog)

    def get_default_schema_from_engine(self, catalog: str | None) -> str | None:
        """Read the selected engine's default, discovering it only when unknown.

        An inspector's default_schema_name is the value retained on the dialect,
        but constructing the inspector checks out a connection. Reusing that
        value lets cache keys collect their full macro/RLS context offline. This
        shortcut is reserved for cache-key collection; other schema lookups use
        the engine spec's inspector policy. Shared discovery survives worker
        restarts for one hour, scoped to the database, catalog and effective
        engine identity. Cache failures leave local discovery available.
        Warm lookups renew shared discovery at most once per half-hour per engine.
        Only a newer discovery can replace a differing timestamped shared value;
        discovery times use the workers' wall clocks, which must be synchronized.
        A failed publication is retried after a short backoff, outside
        the process-wide lock. Shared-cache reads have independent per-key flights,
        bounded waits and a process-wide slot limit. Late results survive until expiry;
        hung operations retain their slots until I/O returns. SSH tunnels do not
        share discovery because their local connection URLs contain ephemeral ports.
        Cold-engine discovery retains the inspector's OAuth2 retry policy.
        """

        @contextmanager
        def open_schema() -> Iterator[str | None]:
            """Resolve before yielding so login failures can be retried."""
            with self.get_sqla_engine(catalog=catalog) as engine:
                identity = engine.get_execution_options().get(
                    "superset_engine_identity"
                )
                cache_key = (
                    cache_util.generate_cache_key(
                        {
                            "database_id": self.id,
                            "catalog": catalog,
                            "engine": identity,
                        },
                        key_prefix="database_default_schema:",
                    )
                    if self.id is not None
                    and isinstance(identity, str)
                    and not self.ssh_tunnel
                    else None
                )
                schema = engine.dialect.default_schema_name
                if schema is None and cache_key is not None:
                    cached_schema = _read_default_schema(cache_key)
                    if cached_schema is not None:
                        if (reads := _DEFAULT_SCHEMA_CACHE_READS.get()) is not None:
                            reads.append((engine, cached_schema))
                        yield cached_schema
                        return
                if schema is None:
                    schema = sqla.inspect(engine).default_schema_name
                if schema is not None and cache_key is not None:
                    _publish_default_schema_if_due(engine, cache_key, schema)
                yield schema

        with self._open_with_oauth2_retry(open_schema) as schema:
            return schema

    def get_search_path(
        self, catalog: str | None, tables: Collection[str] = ()
    ) -> tuple[list[str], dict[str, list[str]]]:
        """
        Resolve tables referenced without a schema the way the connection does.

        See ``BaseEngineSpec.get_search_path``.
        """
        return self.db_engine_spec.get_search_path(self, catalog, tables)

    def get_default_schema_for_query(
        self,
        query: Query,
        template_params: Optional[dict[str, Any]] = None,
        *,
        rendered: bool = False,
    ) -> str | None:
        """
        Return the default schema for a given query.

        This is used to determine if the user has access to a query that reads from table
        names without a specific schema, eg:

            SELECT * FROM `foo`

        The schema of the `foo` table depends on the DB engine spec. Some DB engine specs
        can change the default schema on a per-query basis; in other DB engine specs the
        default schema is defined in the SQLAlchemy URI; and in others the default schema
        might be determined by the database itself (like `public` for Postgres).

        Before resolving, the engine's ``raise_for_default_schema_change`` checks
        the statements, so a query cannot rebind the schema the result describes.

        Pass ``rendered=True`` when ``query.sql`` is already rendered: it is then
        read as-is, never rendered again, so it describes the text that runs, and
        ``template_params`` is not used.
        """  # noqa: E501
        engine_spec = self.db_engine_spec
        if rendered:
            template_params = None
        if not self._allows_default_schema_change():
            script = (
                SQLScript(query.sql, engine=engine_spec.engine)
                if rendered
                else process_jinja_sql(query.sql, self, template_params).script
            )
            engine_spec.raise_for_default_schema_change(script)
        return engine_spec.get_default_schema_for_query(self, query, template_params)

    def _allows_default_schema_change(self) -> bool:
        """
        Whether the engine spec keeps the base ``raise_for_default_schema_change``,
        which allows everything. Those engines skip the render and parse the
        check would need.
        """
        return getattr(
            self.db_engine_spec.raise_for_default_schema_change, "__func__", None
        ) is getattr(BaseEngineSpec.raise_for_default_schema_change, "__func__", None)

    def resolve_query_default_schema(
        self,
        sql: str,
        schema: str | None,
        catalog: str | None,
        template_params: Optional[dict[str, Any]] = None,
        *,
        rendered: bool = False,
    ) -> str | None:
        """
        Resolve the effective per-query default schema for a SQL string through
        the query-aware :meth:`get_default_schema_for_query`.

        Builds a transient (unsaved) ``Query`` probe so the engine spec resolves
        the schema exactly as execution does -- running engine-specific per-query
        security gates too. The database relationship is set without backref
        events: the probe must neither enter the session nor mark the database
        dirty and evict its cached engines on a later flush. Centralizes the
        probe construction shared by the SQL Lab executor, the cost-estimate
        command, and datasource denylist checks
        so the schema-resolution behavior stays in sync across these
        security-sensitive paths.

        :param sql: SQL the query will execute: its Jinja source, or the
            rendered text when ``rendered`` is True
        :param schema: Explicit per-query schema, if any
        :param catalog: Resolved catalog
        :param template_params: Jinja template parameters, if any
        :param rendered: Whether ``sql`` is already rendered, in which case it is
            read as-is rather than rendered again
        :returns: The runtime-resolved default schema, or None
        """
        from superset.models.sql_lab import Query

        probe_query = Query(
            sql=sql,
            schema=schema or None,
            catalog=catalog,
            client_id=utils.shortid()[:10],
            user_id=utils.get_user_id(),
        )
        set_committed_value(probe_query, "database", self)
        return self.get_default_schema_for_query(
            probe_query, template_params, rendered=rendered
        )

    @staticmethod
    def post_process_df(df: pd.DataFrame) -> pd.DataFrame:
        def column_needs_conversion(df_series: pd.Series) -> bool:
            return (
                not df_series.empty
                and isinstance(df_series, pd.Series)
                and isinstance(df_series.iloc[0], (list, dict))
            )

        for col, coltype in df.dtypes.to_dict().items():
            if coltype == numpy.object_ and column_needs_conversion(df[col]):
                df[col] = df[col].apply(json.json_dumps_w_dates)
        return df

    @property
    def quote_identifier(self) -> Callable[[str], str]:
        """Add quotes to potential identifier expressions if needed"""
        return self.get_dialect().identifier_preparer.quote

    def get_reserved_words(self) -> set[str]:
        return self.get_dialect().preparer.reserved_words

    def mutate_sql_based_on_config(self, sql_: str, is_split: bool = False) -> str:
        """
        Mutates the SQL query based on the app configuration.

        Two config params here affect the behavior of the SQL query mutator:
        - `SQL_QUERY_MUTATOR`: A user-provided function that mutates the SQL query.
        - `MUTATE_AFTER_SPLIT`: If True, the SQL query mutator is only called after the
          sql is broken down into smaller queries. If False, the SQL query mutator applies
          on the group of queries as a whole. Here the called passes the context
          as to whether the SQL is split or already.
        """  # noqa: E501
        sql_mutator = app.config["SQL_QUERY_MUTATOR"]
        if sql_mutator and (is_split == app.config["MUTATE_AFTER_SPLIT"]):
            return sql_mutator(
                sql_,
                security_manager=security_manager,
                database=self,
            )
        return sql_

    @contextmanager
    def _timed_raw_connection(
        self, engine_suffix: str, catalog: str | None, schema: str | None
    ) -> Iterator[Any]:
        """
        Open a raw connection, timing the attempt even when it fails.

        Only establishing the connection is timed, not the body that uses it.
        """
        with ExitStack() as stack:
            with timed(f"database.connect.{engine_suffix}"):
                conn = stack.enter_context(
                    self.get_raw_connection(catalog=catalog, schema=schema)
                )
            yield conn

    def _execute_sql_with_mutation_and_logging(
        self,
        sql: str,
        catalog: str | None = None,
        schema: str | None = None,
        fetch_last_result: bool = False,
    ) -> tuple[Any, list[tuple[Any, ...]] | None, DbapiDescription | None]:
        """
        Internal method to execute SQL with mutation and logging.

        :param sql: SQL query to execute
        :param catalog: Optional catalog name
        :param schema: Optional schema name
        :param fetch_last_result: Whether to fetch results from last statement
        :return: Tuple of (cursor, rows, description) where rows and description
        are None if not fetching.
        """
        # With Redis locking, a refresh staged by an earlier engine call is
        # flushed by the first ORM read here, outside ``get_raw_connection``'s
        # own rollback.
        with self._rolling_back_failed_flush():
            script = SQLScript(sql, self.db_engine_spec.engine)
            with self.get_sqla_engine(catalog=catalog, schema=schema) as engine:
                engine_url = engine.url

        log_query = app.config["QUERY_LOGGER"]

        def _log_query(sql_: str) -> None:
            if log_query:
                log_query(
                    engine_url,
                    sql_,
                    schema,
                    __name__,
                    security_manager,
                )

        engine_suffix = metric_suffix(self.db_engine_spec.engine)
        with self._timed_raw_connection(
            engine_suffix, catalog=catalog, schema=schema
        ) as conn:
            cursor = self.db_engine_spec.get_chart_cursor(conn, self)
            rows = None
            description = None

            from superset.sql.execution.cancellation import (
                cancellable_cursor,
                check_query_deadline,
                query_executed,
            )
            from superset.tasks.query_cancel import (
                CursorPhase,
                notify_cursor,
                tracked_cursor,
            )

            # Let an active GTF chart-data task follow the operation this cursor
            # runs, so a concurrent abort/timeout can cancel it, and stop before
            # the next fetch or statement once the abort is accepted. No-op
            # otherwise.
            with (
                tracked_cursor(cursor, self),
                cancellable_cursor(self, cursor, catalog, schema),
            ):
                for i, statement in enumerate(script.statements):
                    check_query_deadline()
                    # Execute a single statement as-is; statement.format()
                    # would round-trip through sqlglot.
                    rendered = (
                        sql if len(script.statements) == 1 else statement.format()
                    )
                    sql_ = self.mutate_sql_based_on_config(
                        rendered,
                        is_split=True,
                    )
                    _log_query(sql_)

                    with event_logger.log_context(
                        action="execute_sql",
                        database=self,
                        object_ref=__name__,
                    ):
                        notify_cursor(cursor, self, CursorPhase.SUBMITTING)
                        with timed(f"database.execute.{engine_suffix}"):
                            self.db_engine_spec.execute(cursor, sql_, self)
                        query_executed()
                        notify_cursor(cursor, self, CursorPhase.SUBMITTED)

                    # Fetch results from last statement if requested
                    if fetch_last_result and i == len(script.statements) - 1:
                        with timed(f"database.fetch.{engine_suffix}"):
                            rows = self.db_engine_spec.fetch_data(cursor)
                        # Some asynchronous DB-API drivers expose placeholder metadata
                        # until fetching waits for the operation to finish.
                        description = cursor.description
                    else:
                        # Let the engine finish each intermediate statement before
                        # the cursor is reused: asynchronous drivers (Impala) wait
                        # and surface a failed setup here, and the base
                        # `fetch_data` skips the fetch for statements such as `SET`
                        # that return no result set.
                        with timed(f"database.fetch.{engine_suffix}"):
                            self.db_engine_spec.fetch_data(cursor)
            return cursor, rows, description

    def execute_sql_statements(
        self,
        sql: str,
        catalog: str | None = None,
        schema: str | None = None,
    ) -> None:
        """
        Execute SQL statements with proper logging and mutation.

        This method handles:
        - SQL mutation based on config (SQL_QUERY_MUTATOR)
        - Query logging (QUERY_LOGGER)
        - Event logging for execution
        - Runtime error detection

        This is useful for validation queries where we just need to check
        if the SQL executes without errors.

        :param sql: SQL query to execute
        :param catalog: Optional catalog name
        :param schema: Optional schema name
        :raises: Any database execution errors will be propagated
        """
        self._execute_sql_with_mutation_and_logging(
            sql, catalog, schema, fetch_last_result=False
        )

    def get_df(
        self,
        sql: str,
        catalog: str | None = None,
        schema: str | None = None,
        mutator: Callable[[pd.DataFrame], None] | None = None,
    ) -> pd.DataFrame:
        cursor, rows, description = self._execute_sql_with_mutation_and_logging(
            sql, catalog, schema, fetch_last_result=True
        )

        df = None
        if rows is not None:
            with timed(
                f"database.dataframe.{metric_suffix(self.db_engine_spec.engine)}"
            ):
                df = self.load_into_dataframe(description, rows)

        if mutator:
            df = mutator(df)

        return self.post_process_df(df)

    @event_logger.log_this
    def fetch_rows(self, cursor: Any, last: bool) -> list[tuple[Any, ...]] | None:
        if not last:
            cursor.fetchall()
            return None

        return self.db_engine_spec.fetch_data(cursor)

    @event_logger.log_this
    def load_into_dataframe(
        self,
        description: DbapiDescription,
        data: list[tuple[Any, ...]],
    ) -> pd.DataFrame:
        result_set = SupersetResultSet(
            data,
            description,
            self.db_engine_spec,
        )
        return result_set.to_pandas_df()

    def compile_sqla_query(
        self,
        qry: Select,
        catalog: str | None = None,
        schema: str | None = None,
        is_virtual: bool = False,
    ) -> str:
        # A refresh staged by get_sqla_query's engine lookup is flushed here.
        with (
            self._rolling_back_failed_flush(),
            self.get_sqla_engine(catalog=catalog, schema=schema) as engine,
        ):
            sql = str(qry.compile(engine, compile_kwargs={"literal_binds": True}))

            # pylint: disable=protected-access
            if engine.dialect.identifier_preparer._double_percents:  # noqa
                sql = sql.replace("%%", "%")

        # for now we only optimize queries on virtual datasources, since the only
        # optimization available is predicate pushdown
        if is_feature_enabled("OPTIMIZE_SQL") and is_virtual:
            script = SQLScript(sql, self.db_engine_spec.engine).optimize()
            sql = script.format()

        # Presto/Trino require OFFSET before LIMIT; normalize the compiled SQL
        # so pagination stays valid regardless of the installed driver's dialect
        # (e.g. PyHive emits the ANSI ``LIMIT ... OFFSET`` order these engines
        # reject). No-op for engines that don't need it.
        sql = self.db_engine_spec.apply_offset_before_limit(sql)

        return sql

    def select_star(  # pylint: disable=too-many-arguments
        self,
        table: Table,
        limit: int = 100,
        show_cols: bool = False,
        indent: bool = True,
        latest_partition: bool = False,
        cols: list[ResultSetColumnType] | None = None,
    ) -> str:
        """Generates a ``select *`` statement in the proper dialect"""
        dialect = self.get_dialect()
        return self.db_engine_spec.select_star(
            self,
            table,
            dialect=dialect,
            limit=limit,
            show_cols=show_cols,
            indent=indent,
            latest_partition=latest_partition,
            cols=cols,
        )

    def apply_limit_to_sql(
        self,
        sql: str,
        limit: int = 1000,
        force: bool = False,
    ) -> str:
        """Cap SQL for callers that do not enforce a separate cursor row budget.

        Preserve smaller fixed limits unless forced. When a non-fixed limit
        cannot be wrapped safely, replace it with the cap: these callers
        cannot rely on SQLExecutor's bounded cursor to enforce it.
        """
        script = SQLScript(sql, self.db_engine_spec.engine)
        statement = script.statements[-1]
        limit_method = self.db_engine_spec.get_limit_method(self)
        if force:
            statement.set_limit_value(limit, limit_method)
        else:
            statement.cap_limit_value(limit, limit_method)
            if statement.get_limit_value() is None:
                statement.set_limit_value(limit, limit_method)

        return script.format()

    def get_zero_row_probe_sql(self, sql: str) -> str:
        """
        Wrap SQL so that it describes its columns but returns no rows.

        Databases name a column without an alias after its text. The query is
        formatted before it is wrapped, so that a multi-line expression keeps the
        indentation, and thus the name, that it has in `apply_limit_to_sql`.
        """
        script = SQLScript(sql, self.db_engine_spec.engine)
        return (
            f"SELECT * FROM (\n{script.format()}\n) "  # noqa: S608
            "AS __superset_probe WHERE 1 = 0"
        )

    def get_column_description_limit_size(self) -> int:
        return self.db_engine_spec.get_column_description_limit_size()

    def safe_sqlalchemy_uri(self) -> str:
        return self.sqlalchemy_uri

    @cache_util.memoized_func(
        key="db:{self.id}:catalog:{catalog}:schema:{schema}:table_list",
        cache=cache_manager.cache,
    )
    def get_all_table_names_in_schema(
        self,
        catalog: str | None,
        schema: str,
    ) -> set[tuple[str, str, str | None]]:
        """Parameters need to be passed as keyword arguments.

        For unused parameters, they are referenced in
        cache_util.memoized_func decorator.

        :param catalog: optional catalog name
        :param schema: schema name
        :param cache: whether cache is enabled for the function
        :param cache_timeout: timeout in seconds for the cache
        :param force: whether to force refresh the cache
        :return: The table/schema pairs
        """
        try:
            with self.get_inspector(catalog=catalog, schema=schema) as inspector:
                return {
                    (table, schema, catalog)
                    for table in self.db_engine_spec.get_table_names(
                        database=self,
                        inspector=inspector,
                        schema=schema,
                    )
                }
        except Exception as ex:
            self._handle_oauth2_error(ex)
            raise self.db_engine_spec.get_dbapi_mapped_exception(ex) from ex

    @cache_util.memoized_func(
        key="db:{self.id}:catalog:{catalog}:schema:{schema}:view_list",
        cache=cache_manager.cache,
    )
    def get_all_view_names_in_schema(
        self,
        catalog: str | None,
        schema: str,
    ) -> set[tuple[str, str, str | None]]:
        """Parameters need to be passed as keyword arguments.

        For unused parameters, they are referenced in
        cache_util.memoized_func decorator.

        :param catalog: optional catalog name
        :param schema: schema name
        :param cache: whether cache is enabled for the function
        :param cache_timeout: timeout in seconds for the cache
        :param force: whether to force refresh the cache
        :return: set of views
        """
        try:
            with self.get_inspector(catalog=catalog, schema=schema) as inspector:
                return {
                    (view, schema, catalog)
                    for view in self.db_engine_spec.get_view_names(
                        database=self,
                        inspector=inspector,
                        schema=schema,
                    )
                }
        except Exception as ex:
            self._handle_oauth2_error(ex)
            raise self.db_engine_spec.get_dbapi_mapped_exception(ex) from ex

    @cache_util.memoized_func(
        key="db:{self.id}:catalog:{catalog}:schema:{schema}:materialized_view_list",
        cache=cache_manager.cache,
    )
    def get_all_materialized_view_names_in_schema(
        self,
        catalog: str | None,
        schema: str,
    ) -> set[Table]:
        """Get all materialized views in the specified schema.

        Parameters need to be passed as keyword arguments.

        For unused parameters, they are referenced in
        cache_util.memoized_func decorator.

        :param catalog: optional catalog name
        :param schema: schema name
        :param cache: whether cache is enabled for the function
        :param cache_timeout: timeout in seconds for the cache
        :param force: whether to force refresh the cache
        :return: set of materialized views
        """
        try:
            with self.get_inspector(catalog=catalog, schema=schema) as inspector:
                return {
                    Table(view, schema, catalog)
                    for view in self.db_engine_spec.get_materialized_view_names(
                        database=self,
                        inspector=inspector,
                        schema=schema,
                    )
                }
        except Exception as ex:
            self._handle_oauth2_error(ex)
            raise self.db_engine_spec.get_dbapi_mapped_exception(ex) from ex

        return set()

    @contextmanager
    def get_inspector(
        self,
        catalog: str | None = None,
        schema: str | None = None,
    ) -> Inspector:
        @contextmanager
        def open_inspector() -> Iterator[Inspector]:
            with self.get_sqla_engine(catalog=catalog, schema=schema) as engine:
                # Defensive: redundant with get_sqla_engine's own check_for_oauth2.
                with check_for_oauth2(self):
                    yield sqla.inspect(engine)

        with self._open_with_oauth2_retry(open_inspector) as inspector:
            yield inspector

    @cache_util.memoized_func(
        key="db:{self.id}:catalog:{catalog}:schema_list",
        cache=cache_manager.cache,
    )
    def get_all_schema_names(self, *, catalog: str | None = None) -> set[str]:
        """
        Return the schemas in a given database

        :param catalog: override default catalog
        :return: schema list
        """
        try:
            with self.get_inspector(catalog=catalog) as inspector:
                return self.db_engine_spec.get_schema_names(inspector)
        except Exception as ex:
            self._handle_oauth2_error(ex)
            raise self.db_engine_spec.get_dbapi_mapped_exception(ex) from ex

    @cache_util.memoized_func(
        key="db:{self.id}:catalog_list",
        cache=cache_manager.cache,
    )
    def get_all_catalog_names(self) -> set[str]:
        """
        Return the catalogs in a given database

        :return: catalog list
        """
        try:
            with self.get_inspector() as inspector:
                return self.db_engine_spec.get_catalog_names(self, inspector)
        except Exception as ex:
            self._handle_oauth2_error(ex)
            raise self.db_engine_spec.get_dbapi_mapped_exception(ex) from ex

    @property
    def db_engine_spec(self) -> builtins.type[db_engine_specs.BaseEngineSpec]:
        url = make_url_safe(self.sqlalchemy_uri_decrypted)
        return self.get_db_engine_spec(url)

    @classmethod
    @lru_cache(maxsize=LRU_CACHE_MAX_SIZE)
    def get_db_engine_spec(
        cls, url: URL
    ) -> builtins.type[db_engine_specs.BaseEngineSpec]:
        backend = url.get_backend_name()
        try:
            driver = url.get_driver_name()
        except NoSuchModuleError:
            # can't load the driver, fallback for backwards compatibility
            driver = None

        return db_engine_specs.get_engine_spec(backend, driver)

    def grains(self) -> tuple[TimeGrain, ...]:
        """Defines time granularity database-specific expressions.

        The idea here is to make it easy for users to change the time grain
        from a datetime (maybe the source grain is arbitrary timestamps, daily
        or 5 minutes increments) to another, "truncated" datetime. Since
        each database has slightly different but similar datetime functions,
        this allows a mapping between database engines and actual functions.
        """
        return self.db_engine_spec.get_time_grains()

    def get_extra(self, source: utils.QuerySource | None = None) -> dict[str, Any]:
        return self.db_engine_spec.get_extra_params(self, source)

    def get_encrypted_extra(self) -> dict[str, Any]:
        encrypted_extra = {}
        if self.encrypted_extra:
            try:
                encrypted_extra = json.loads(self.encrypted_extra)
            except json.JSONDecodeError as ex:
                logger.error(ex, exc_info=True)
                raise
        return encrypted_extra

    # pylint: disable=invalid-name
    def update_params_from_encrypted_extra(self, params: dict[str, Any]) -> None:
        self.db_engine_spec.update_params_from_encrypted_extra(self, params)
        # Superset's own settings, never driver arguments, whatever the engine's
        # handler copies across. A connection switched to an engine whose handler
        # copies all of `encrypted_extra` would otherwise fail every connect.
        params.pop(EMBEDDED_CREDENTIALS_KEY, None)
        params.pop("oauth2_client_info", None)

    def get_table(self, table: Table) -> SqlaTable:
        extra = self.get_extra()
        meta = MetaData(**extra.get("metadata_params", {}))
        with self.get_sqla_engine(catalog=table.catalog, schema=table.schema) as engine:
            return SqlaTable(
                table.table,
                meta,
                schema=table.schema or None,
                autoload_with=engine,
            )

    def get_table_comment(self, table: Table) -> str | None:
        with self.get_inspector(
            catalog=table.catalog,
            schema=table.schema,
        ) as inspector:
            return self.db_engine_spec.get_table_comment(inspector, table)

    def get_columns(self, table: Table) -> list[ResultSetColumnType]:
        with self.get_inspector(
            catalog=table.catalog,
            schema=table.schema,
        ) as inspector:
            return self.db_engine_spec.get_columns(
                inspector, table, self.schema_options
            )

    def get_metrics(
        self,
        table: Table,
    ) -> list[MetricType]:
        with self.get_inspector(
            catalog=table.catalog,
            schema=table.schema,
        ) as inspector:
            return self.db_engine_spec.get_metrics(self, inspector, table)

    def get_indexes(self, table: Table) -> list[dict[str, Any]]:
        with self.get_inspector(
            catalog=table.catalog,
            schema=table.schema,
        ) as inspector:
            return self.db_engine_spec.get_indexes(self, inspector, table)

    def get_pk_constraint(self, table: Table) -> dict[str, Any]:
        with self.get_inspector(
            catalog=table.catalog,
            schema=table.schema,
        ) as inspector:
            pk_constraint = inspector.get_pk_constraint(table.table, table.schema) or {}

            def _convert(value: Any) -> Any:
                # base_json_conv only handles types json can't serialize natively
                if value is None or isinstance(
                    value, (str, int, float, bool, list, dict)
                ):
                    return value
                try:
                    return json.base_json_conv(value)
                except TypeError:
                    return None

            return {key: _convert(value) for key, value in pk_constraint.items()}

    def get_foreign_keys(self, table: Table) -> list[dict[str, Any]]:
        with self.get_inspector(
            catalog=table.catalog,
            schema=table.schema,
        ) as inspector:
            return inspector.get_foreign_keys(table.table, table.schema)

    def get_schema_access_for_file_upload(  # pylint: disable=invalid-name
        self,
    ) -> set[str]:
        allowed_databases = self.get_extra().get("schemas_allowed_for_file_upload", [])

        if isinstance(allowed_databases, str):
            allowed_databases = literal_eval(allowed_databases)

        if hasattr(g, "user"):
            extra_allowed_databases = app.config["ALLOWED_USER_CSV_SCHEMA_FUNC"](
                self, g.user
            )
            allowed_databases += extra_allowed_databases
        return set(allowed_databases)

    @property
    def sqlalchemy_uri_decrypted(self) -> str:
        """Return the decrypted SQLAlchemy URI with properly encoded password."""
        try:
            conn = make_url_safe(self.sqlalchemy_uri)
        except DatabaseInvalidError:
            # if the URI is invalid, ignore and return a placeholder url
            # (so users see 500 less often)
            return "dialect://invalid_uri"

        # Determine plaintext password from config or model
        if has_app_context():
            custom_password_store = app.config.get("SQLALCHEMY_CUSTOM_PASSWORD_STORE")
            if custom_password_store and callable(custom_password_store):
                raw_password = custom_password_store(conn)
            else:
                raw_password = self.password
        else:
            raw_password = self.password

        # URL.render_as_string() percent-encodes the password itself, so pass
        # the raw, un-encoded password straight through. Pre-encoding it here
        # (as this used to do) is safe under SQLAlchemy 1.4, whose
        # render_as_string() treats URL.password as literal, but SQLAlchemy
        # 2.0 always encodes on render - double-encoding a pre-escaped
        # password (e.g. "%" -> "%25") turns it into "%2525" on write, which
        # then decodes back to the wrong value ("%25" instead of "%") on the
        # next reparse.
        conn = conn.set(password=raw_password)

        # render_as_string preserves the URL encoding of special
        # characters in passwords
        return conn.render_as_string(hide_password=False)

    @property
    def sql_url(self) -> str:
        # SQL Lab moved to its own blueprint at /sqllab/; the legacy
        # /superset/sql/<id>/ route was removed when Superset.route_base
        # collapsed to "". Deep-link by databaseId instead so this property
        # resolves to a live route under any application_root.
        return f"/sqllab/?dbid={self.id}"

    @hybrid_property
    def perm(self) -> str:
        return f"[{self.database_name}].(id:{self.id})"

    @perm.expression  # type: ignore
    def perm(cls) -> str:  # pylint: disable=no-self-argument  # noqa: N805
        return (
            "[" + cls.database_name + "].(id:" + expression.cast(cls.id, String) + ")"
        )

    def get_perm(self) -> str:
        return self.perm

    def has_table(self, table: Table) -> bool:
        with self.get_sqla_engine(catalog=table.catalog, schema=table.schema) as engine:
            inspector = sqla.inspect(engine)
            # do not pass "" as an empty schema; force null
            if inspector.has_table(table.table, table.schema or None):
                return True
            return inspector.has_table(table.table.lower(), table.schema or None)

    def has_view(self, table: Table) -> bool:
        with self.get_sqla_engine(catalog=table.catalog, schema=table.schema) as engine:
            with engine.connect() as connection:
                try:
                    views = engine.dialect.get_view_names(
                        connection=connection,
                        schema=table.schema,
                    )
                except Exception:  # pylint: disable=broad-except
                    logger.warning("Has view failed", exc_info=True)
                    views = []

        return table.table in views

    def get_dialect(self) -> Dialect:
        sqla_url = make_url_safe(self.sqlalchemy_uri_decrypted)
        return sqla_url.get_dialect()()

    def make_sqla_column_compatible(
        self, sqla_col: ColumnElement, label: str | None = None
    ) -> ColumnElement:
        """Takes a sqlalchemy column object and adds label info if supported by engine.
        :param sqla_col: sqlalchemy column instance
        :param label: alias/label that column is expected to have
        :return: either a sql alchemy column or label instance if supported by engine
        """
        label_expected = label or sqla_col.name
        # add quotes to tables
        if self.db_engine_spec.get_allows_alias_in_select(self):
            label = self.db_engine_spec.make_label_compatible(label_expected, self)
            sqla_col = sqla_col.label(label)
        sqla_col.key = label_expected
        return sqla_col

    def embedded_fallback_applies(self) -> bool:
        """
        Is this request one the embedded fallback credential governs?

        True when every condition *except* the presence of a stored credential holds:

        1. the deployment opted in via ``EMBEDDED_CREDENTIAL_FALLBACK``;
        2. the engine opted in via ``supports_embedded_credential_fallback``;
        3. the current principal is an embedded guest, and embedding is enabled;
        4. the connection uses per-user OAuth2 with impersonation enabled, rather
           than an ordinary service-account connection.

        Split out from :meth:`get_embedded_fallback_credentials` so that the two
        callers cannot drift: the credential lookup adds the stored-credential
        condition on top, while ``_get_sqla_engine`` uses this to tell "no fallback
        here, carry on" apart from "a guest this connection has no credential for",
        which it refuses rather than serving on the base credential.
        """
        return self._is_embedded_guest_on_impersonating_connection() and (
            self._has_embedded_oauth2_client()
        )

    def refuse_embedded_guest(self, reason: str) -> NoReturn:
        """
        Refuse an embedded guest's query on this connection.

        Only embedded guests reach this, and their error responses are redacted to
        a generic message unless the error type is one Superset authors itself
        (`superset.utils.error_sanitization`). So the viewer gets a fixed message
        under an allowlisted type that names nothing about the connection, and the
        administrator gets ``reason``, which says how to fix the connection, in
        the server log.
        """
        logger.warning(
            "Refused an embedded viewer's query on database connection %r (id %s): %s",
            self.database_name,
            self.id,
            reason,
        )
        raise SupersetErrorException(
            SupersetError(
                message=__(
                    "This chart can't be shown here because its database connection "
                    "isn't set up for embedded dashboards. Please contact the "
                    "dashboard's owner."
                ),
                error_type=SupersetErrorType.DATABASE_SECURITY_ACCESS_ERROR,
                level=ErrorLevel.ERROR,
            ),
            # A configuration problem, not a server fault.
            status=400,
        )

    def embedded_guest_missing_oauth2_client(self) -> bool:
        """
        Is this an embedded guest on an impersonating connection with no OAuth2 client?

        Conditions 1-3 of :meth:`embedded_fallback_applies` hold and impersonation is
        on, but no usable OAuth2 client is configured. A connection can be set up
        that way -- on Snowflake, impersonation without OAuth2 never changed the
        login -- or arrive that way when its dashboard or chart is promoted by
        export and import without its OAuth2 client and embedded viewer credential,
        keeping only "Impersonate logged in user". Serving the guest through
        impersonation would then run on whatever identity the engine derives from
        the URL, so ``_get_sqla_engine`` refuses instead.
        """
        return self._is_embedded_guest_on_impersonating_connection() and not (
            self._has_embedded_oauth2_client()
        )

    def _is_embedded_guest_on_impersonating_connection(self) -> bool:
        """Conditions 1-3 of :meth:`embedded_fallback_applies`, plus impersonation."""
        if not is_feature_enabled("EMBEDDED_CREDENTIAL_FALLBACK"):
            return False

        if not self.db_engine_spec.supports_embedded_credential_fallback:
            return False

        if not self.impersonate_user:
            return False

        # `get_current_guest_user_if_guest` is a bare isinstance check with no feature
        # flag behind it. A `GuestUser` can only reach `g` via the guest-token request
        # loader, which is itself gated -- but a security boundary should not rest on
        # that implication, so the flag is checked explicitly.
        if not is_feature_enabled("EMBEDDED_SUPERSET"):
            return False

        return security_manager.get_current_guest_user_if_guest() is not None

    def _has_embedded_oauth2_client(self) -> bool:
        """Does the connection have a usable OAuth2 client, global or stored?"""
        # Snowflake disables its OAuth2 flow outside requests for alerts and reports.
        # A restored guest in an async worker still needs the embedded credential,
        # so check deployment-wide client configuration independently of that flow.
        if (
            self.db_engine_spec.supports_oauth2
            and self.db_engine_spec.engine_name in app.config["DATABASE_OAUTH2_CLIENTS"]
        ):
            return True

        client_info = self.get_encrypted_extra().get("oauth2_client_info")
        # A blank client id or secret is a form default, not a client.
        if not oauth2_client_info_configured(client_info):
            return False

        # Validate the stored client without resolving the unused redirect URL.
        # The ordinary OAuth2 flow still resolves it through get_oauth2_config().
        try:
            client_info = self.db_engine_spec.resolve_oauth2_client_info(
                self, client_info
            ).copy()
            client_info.pop("redirect_uri", None)
            OAuth2ClientConfigSchema(exclude=("redirect_uri",)).load(client_info)
        except ValidationError:
            return False
        return True

    def get_embedded_fallback_credentials(self) -> dict[str, str] | None:
        """
        Credentials to authenticate an embedded guest's queries, if any.

        An embedded viewer signs in with a guest token rather than a Superset account,
        so there is no per-user OAuth2 token to resolve for them -- and an external
        viewer may have no identity on the analytical database at all. This lets one
        connection carry a credential used *only* for those requests, while logged-in
        users continue to authenticate per-user via OAuth2.

        Returns the credential only when :meth:`embedded_fallback_applies` holds *and*
        the engine spec recognises what the connection stores as a *complete*
        credential -- a half-filled one is ignored rather than half-applied -- so that
        there is no route by which a logged-in user can reach it.

        What counts as complete, and how the credential is then applied to the
        connection, belong to the engine:
        :meth:`~superset.db_engine_specs.base.BaseEngineSpec.validate_embedded_credentials`
        and
        :meth:`~superset.db_engine_specs.base.BaseEngineSpec.apply_embedded_credentials`.
        This method owns only *when* a credential may be used at all.
        """
        if not self.embedded_fallback_applies():
            return None

        credentials = self.get_encrypted_extra().get(EMBEDDED_CREDENTIALS_KEY)
        return self.db_engine_spec.validate_embedded_credentials(credentials)

    def is_oauth2_enabled(self) -> bool:
        """
        Is OAuth2 enabled in the database for authentication?

        Currently this checks for configuration stored in the database `extra`, and then
        for a global config at the DB engine spec level. In the future we want to allow
        admins to create custom OAuth2 clients from the Superset UI, and assign them to
        specific databases.
        """
        try:
            client_config = self.get_oauth2_config()
        except ValidationError:
            logger.warning(
                "Invalid OAuth2 client configuration for database %s",
                self.database_name,
            )
            client_config = None

        return client_config is not None or self.db_engine_spec.is_oauth2_enabled()

    def get_oauth2_config(self) -> OAuth2ClientConfig | None:
        """
        Return OAuth2 client configuration.

        Currently this checks for configuration stored in the database `extra`, and then
        for a global config at the DB engine spec level. In the future we want to allow
        admins to create custom OAuth2 clients from the Superset UI, and assign them to
        specific databases.
        """
        try:
            encrypted_extra = json.loads(self.encrypted_extra or "{}")
        except json.JSONDecodeError as ex:
            logger.error(ex, exc_info=True)
            raise SupersetGenericDBErrorException(message=str(ex)) from ex
        if oauth2_client_info := encrypted_extra.get("oauth2_client_info"):
            # Let the engine spec fill values it can derive (e.g. endpoints from
            # the connection host) before the schema requires them.
            oauth2_client_info = self.db_engine_spec.resolve_oauth2_client_info(
                self, oauth2_client_info
            )
            schema = OAuth2ClientConfigSchema()
            client_config = schema.load(oauth2_client_info)
            if "request_content_type" not in oauth2_client_info:
                client_config["request_content_type"] = (
                    self.db_engine_spec.oauth2_token_request_type
                )
            return cast(OAuth2ClientConfig, client_config)

        return self.db_engine_spec.get_oauth2_config()

    def start_oauth2_dance(self) -> None:
        """
        Start the OAuth2 dance.

        This method is called when an OAuth2 error is encountered, and the database is
        configured to use OAuth2 for authentication. It raises an exception that will
        trigger the OAuth2 dance in the frontend.
        """
        return self.db_engine_spec.start_oauth2_dance(self)

    def _handle_oauth2_error(self, ex: Exception) -> None:
        """
        Handle exceptions that may require OAuth2 authentication.

        If OAuth2 is enabled and the exception indicates that OAuth2 is needed,
        starts the OAuth2 dance.
        """
        if self.is_oauth2_enabled() and self.db_engine_spec.needs_oauth2(ex):
            self.start_oauth2_dance()

    def purge_oauth2_tokens(self) -> None:
        """
        Delete all OAuth2 tokens associated with this database.

        This is needed when the configuration changes. For example, a new client ID and
        secret probably will require new tokens. The same is valid for changes in the
        scope or in the endpoints.
        """
        db.session.query(DatabaseUserOAuth2Tokens).filter(
            DatabaseUserOAuth2Tokens.database_id == self.id
        ).delete()

    def execute(
        self,
        sql: str,
        options: QueryOptions | None = None,
    ) -> QueryResult:
        """
        Execute SQL synchronously.

        :param sql: SQL query to execute
        :param options: QueryOptions with execution settings
        :returns: QueryResult with status, data, and metadata
        """
        from superset.sql.execution import SQLExecutor

        return SQLExecutor(self).execute(sql, options)

    def execute_async(
        self,
        sql: str,
        options: QueryOptions | None = None,
    ) -> AsyncQueryHandle:
        """
        Execute SQL asynchronously via Celery.

        :param sql: SQL query to execute
        :param options: QueryOptions with execution settings
        :returns: AsyncQueryHandle for tracking the query
        """
        from superset.sql.execution import SQLExecutor

        return SQLExecutor(self).execute_async(sql, options)


sqla.event.listen(Database, "after_insert", security_manager.database_after_insert)
sqla.event.listen(Database, "after_update", security_manager.database_after_update)
sqla.event.listen(Database, "after_delete", security_manager.database_after_delete)


# Key in ``Session.info`` holding the ids of databases whose engines were
# evicted by the session's current transaction.
_EVICTED_DATABASE_IDS_KEY = "superset_evicted_database_ids"


def _dispose_evicted_engines(engines: list[Engine]) -> None:
    """Dispose the engines on a QueuePool after they were dropped from the cache.

    Engines on pools whose disposal also closes checked-out connections
    (``StaticPool``, ``SingletonThreadPool``) are not disposed, so that a query
    running at that moment is not broken: their connection is released when the
    engine is garbage collected. Connections of a ``QueuePool`` that are checked
    out stay on its previous pool and are not released deterministically.
    Call this after releasing the cache lock. A failure to dispose never
    propagates.
    """
    for engine in engines:
        if not isinstance(engine.pool, QueuePool):
            continue
        try:
            engine.dispose()
        except Exception:  # pylint: disable=broad-except
            logger.warning("Failed to dispose an evicted engine", exc_info=True)


def _retire_cached_engines(database_id: int) -> None:
    """Drop the cached engines of a database and dispose those on a QueuePool."""
    with _ENGINE_CACHE_LOCK:
        stale = [k for k in _ENGINE_CACHE if k[0] == database_id]
        evicted = [_ENGINE_CACHE.pop(k) for k in stale]
    _dispose_evicted_engines(evicted)


def _evict_engine_cache(
    mapper: Mapper,
    connection: Connection,
    target: "Database",
) -> None:
    """Evict all cached engines for a database when it is updated or deleted.

    URL/kwargs changes already produce a new cache key, so stale engines are
    never served to callers.  Eviction reclaims memory (old engines for a
    renamed host or rotated password would otherwise linger in _ENGINE_CACHE
    until the process restarted). Engines on a ``QueuePool`` are also disposed,
    which closes the connections their pool holds idle. Some databases, such as
    DuckDB, allow only one configuration per database file per process, so an
    idle connection kept by an engine with the previous settings would block
    opening the edited ones. See ``_dispose_evicted_engines`` for which engines
    are disposed.

    This runs when the change is flushed, before it is known to commit. The id
    is remembered on the session so that a rollback of that transaction evicts
    again: engines built from the uncommitted settings in the meantime (e.g. to
    sync permissions) must not outlive the settings they were built from.
    """
    if target.id is None:
        return
    if session := object_session(target):
        session.info.setdefault(_EVICTED_DATABASE_IDS_KEY, set()).add(target.id)
    _retire_cached_engines(target.id)


def _evict_engine_cache_on_rollback(
    session: Session, previous_transaction: SessionTransaction
) -> None:
    """Evict again the engines of databases evicted by a rolled back transaction.

    A rollback of a nested transaction (savepoint) evicts without forgetting the
    ids, because the enclosing transaction may still roll back or commit.
    """
    outermost = previous_transaction.parent is None
    ids = session.info.get(_EVICTED_DATABASE_IDS_KEY)
    if not ids:
        return
    for database_id in list(ids):
        try:
            _retire_cached_engines(database_id)
        except Exception:  # pylint: disable=broad-except
            logger.warning("Failed to evict engines on rollback", exc_info=True)
    if outermost:
        ids.clear()


def _forget_evicted_database_ids(session: Session) -> None:
    """A committed change keeps its settings, so a later rollback must not evict.

    ``after_commit`` also fires when a savepoint is released, while the
    enclosing transaction can still roll back, so only an outermost commit
    forgets the ids.
    """
    if session.in_nested_transaction():
        return
    session.info.pop(_EVICTED_DATABASE_IDS_KEY, None)


sqla.event.listen(Database, "after_update", _evict_engine_cache)
sqla.event.listen(Database, "after_delete", _evict_engine_cache)
sqla.event.listen(Session, "after_soft_rollback", _evict_engine_cache_on_rollback)
sqla.event.listen(Session, "after_commit", _forget_evicted_database_ids)


class DatabaseUserOAuth2Tokens(Model, AuditMixinNullable):
    """
    Store OAuth2 tokens, for authenticating to DBs using user personal tokens.
    """

    __tablename__ = "database_user_oauth2_tokens"
    __table_args__ = (
        sqla.Index("idx_user_id_database_id", "user_id", "database_id", unique=True),
        sqla.Index("idx_oauth2_tokens_database_id", "database_id"),
    )

    id = Column(Integer, primary_key=True)

    user_id = Column(
        Integer,
        ForeignKey("ab_user.id", ondelete="CASCADE"),
        nullable=False,
    )
    user = relationship(security_manager.user_model, foreign_keys=[user_id])

    database_id = Column(
        Integer,
        ForeignKey("dbs.id", ondelete="CASCADE"),
        nullable=False,
    )
    database = relationship("Database", foreign_keys=[database_id])

    access_token = Column(encrypted_field_factory.create(Text), nullable=True)
    access_token_expiration = Column(DateTime, nullable=True)
    refresh_token = Column(encrypted_field_factory.create(Text), nullable=True)


class Log(Model):  # pylint: disable=too-few-public-methods
    """ORM object used to log Superset actions to the database"""

    __tablename__ = "logs"
    __table_args__ = (sqla.Index("ix_logs_dttm_dashboard_id", "dttm", "dashboard_id"),)

    id = Column(Integer, primary_key=True)
    action = Column(String(512))
    user_id = Column(Integer, ForeignKey("ab_user.id"))
    dashboard_id = Column(Integer)
    slice_id = Column(Integer)
    canvas_id = Column(Integer)
    json = Column(utils.MediumText())
    user = relationship(
        security_manager.user_model, backref="logs", foreign_keys=[user_id]
    )
    dttm = Column(DateTime, default=naive_utcnow)
    duration_ms = Column(Integer)
    referrer = Column(String(1024))


class FavStarClassName(StrEnum):
    CHART = "slice"
    DASHBOARD = "Dashboard"


class FavStar(UUIDMixin, Model):
    __tablename__ = "favstar"
    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "class_name",
            "obj_id",
            name="uq_favstar_user_id_class_name_obj_id",
        ),
    )

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("ab_user.id"))
    class_name = Column(String(50))
    obj_id = Column(Integer)
    dttm = Column(DateTime, default=naive_utcnow)
