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
"""Compatibility layer for different database engines

This modules stores logic specific to different database engines. Things
like time-related functions that are similar but not identical, or
information as to expose certain features or not and how to expose them.

For instance, Hive/Presto supports partitions and have a specific API to
list partitions. Other databases like Vertica also support partitions but
have different API to get to them. Other databases don't support partitions
at all. The classes here will use a common interface to specify all this.

The general idea is to use static classes and an inheritance scheme.
"""

import inspect
import logging
import pkgutil
from collections import defaultdict
from importlib import import_module
from importlib.metadata import entry_points
from importlib.util import find_spec
from pathlib import Path
from threading import Lock
from time import monotonic
from typing import Any, Optional

import sqlalchemy.dialects
from flask import current_app as app
from sqlalchemy.engine.default import DefaultDialect
from sqlalchemy.exc import NoSuchModuleError
from sqlalchemy.sql import compiler as sqla_compiler

from superset import feature_flag_manager
from superset.db_engine_specs.base import BaseEngineSpec

logger = logging.getLogger(__name__)

# Malformed declarations cannot become usable without changing the package.
_failed_dialect_entry_points: set[tuple[str, str]] = set()
# Import failures can be transient. Throttle retries rather than requiring a
# worker restart, using a monotonic clock so wall-clock changes cannot delay recovery.
_DIALECT_ENTRY_POINT_RETRY_SECONDS = 60
_dialect_entry_point_retry_at: dict[tuple[str, str], float] = {}
_dialect_entry_point_lock = Lock()


def is_engine_spec(obj: Any) -> bool:
    """
    Return true if a given object is a DB engine spec.
    """
    return (
        inspect.isclass(obj)
        and issubclass(obj, BaseEngineSpec)
        and obj != BaseEngineSpec
    )


def load_engine_specs() -> list[type[BaseEngineSpec]]:
    """
    Load all engine specs, native and 3rd party.
    """
    engine_specs: list[type[BaseEngineSpec]] = []

    # load standard engines
    db_engine_spec_dir = str(Path(__file__).parent)
    for module_info in pkgutil.iter_modules([db_engine_spec_dir], prefix="."):
        module = import_module(module_info.name, package=__name__)
        engine_specs.extend(
            getattr(module, attr)
            for attr in module.__dict__
            if is_engine_spec(getattr(module, attr))
        )
    # load additional engines from external modules
    for ep in entry_points(group="superset.db_engine_specs"):
        try:
            engine_spec = ep.load()
        except Exception:  # pylint: disable=broad-except
            logger.warning("Unable to load Superset DB engine spec: %s", ep.name)
            continue
        # Validate that the engine spec is a proper subclass of BaseEngineSpec
        if not is_engine_spec(engine_spec):
            logger.warning(
                "Skipping invalid DB engine spec %s: "
                "not a valid BaseEngineSpec subclass",
                ep.name,
            )
            continue
        engine_specs.append(engine_spec)

    return engine_specs


def get_engine_spec(backend: str, driver: Optional[str] = None) -> type[BaseEngineSpec]:
    """
    Return the DB engine spec associated with a given SQLAlchemy URL.

    Note that if a driver is not specified the function returns the first DB engine spec
    that supports the backend. Also, if a driver is specified but no DB engine explicitly
    supporting that driver exists then a backend-only match is done, in order to allow new
    drivers to work with Superset even if they are not listed in the DB engine spec
    drivers.
    """  # noqa: E501
    engine_specs = load_engine_specs()

    if driver is not None:
        for engine_spec in engine_specs:
            if engine_spec.supports_backend(backend, driver):
                return engine_spec

    # check ignoring the driver, in order to support new drivers; this will return a
    # random DB engine spec that supports the engine
    for engine_spec in engine_specs:
        if engine_spec.supports_backend(backend):
            return engine_spec

    # default to the generic DB engine spec
    return BaseEngineSpec


# there's a mismatch between the dialect name reported by the driver in these
# libraries and the dialect name used in the URI
backend_replacements = {
    "drilldbapi": "drill",
    "exasol": "exa",
}


def _get_installed_native_driver(dialect: Any) -> Optional[str]:
    """
    Return the driver name of a native SQLAlchemy dialect if its DBAPI is installed.
    """
    if not (
        issubclass(dialect, DefaultDialect)
        and hasattr(dialect, "driver")
        # adodbapi dialect is removed in SQLA 1.4 and doesn't implement the
        # DBAPI import method, hence needs to be ignored to avoid a warning
        and dialect.driver != "adodbapi"
    ):
        return None
    try:
        if hasattr(dialect, "import_dbapi"):
            dialect.import_dbapi()
        else:
            dialect.dbapi()
    except ModuleNotFoundError:
        return None
    except Exception as ex:  # pylint: disable=broad-except
        logger.warning("Unable to load dialect %s: %s", dialect, ex)
        return None
    return dialect.driver


# pylint: disable=too-many-branches
def get_available_engine_specs() -> dict[type[BaseEngineSpec], set[str]]:  # noqa: C901
    """
    Return available engine specs and installed drivers for them.
    """
    drivers: dict[str, set[str]] = defaultdict(set)

    # native SQLAlchemy dialects
    for attr in sqlalchemy.dialects.__all__:
        try:
            dialect = sqlalchemy.dialects.registry.load(attr)
        except NoSuchModuleError:
            continue
        if native_driver := _get_installed_native_driver(dialect):
            drivers[attr].add(native_driver)

    # ``registry.load(backend)`` only resolves SQLAlchemy's default dialect for a
    # backend (e.g. pyodbc for mssql). Engine specs may recommend a different
    # dialect bundled with SQLAlchemy (e.g. mssql+pymssql), so probe each spec's
    # ``default_driver`` among the bundled dialects of its native backend too.
    engine_specs = list(load_engine_specs())
    for engine_spec in engine_specs:
        engine = engine_spec.engine
        default_driver = engine_spec.default_driver
        if (
            engine not in sqlalchemy.dialects.__all__
            or not default_driver
            or default_driver in drivers[engine]
        ):
            continue
        module_name = f"sqlalchemy.dialects.{engine}.{default_driver}"
        try:
            if find_spec(module_name) is None:
                continue
            dialect = import_module(module_name).dialect
        except Exception as ex:  # pylint: disable=broad-except
            logger.debug("Unable to load dialect %s: %s", module_name, ex)
            continue
        if native_driver := _get_installed_native_driver(dialect):
            drivers[engine].add(native_driver)

    # installed 3rd-party dialects
    #
    # `ep.load()` runs arbitrary module-level code in the third-party package.
    # Some dialects (e.g. sqlalchemy-monetdb) mutate SQLAlchemy's shared,
    # process-global `compiler.OPERATORS` mapping in place on import instead
    # of subclassing it, which would otherwise silently change SQL rendering
    # (e.g. `!=` -> `<>`) for every dialect for the rest of the process, not
    # just the misbehaving one. Others (e.g. kylinpy) rebind or extend the
    # shared `IdentifierPreparer.reserved_words` set, which changes identifier
    # quoting (e.g. `name` -> `"name"`) for every dialect that doesn't define
    # its own reserved words. Snapshot/restore around each load so a buggy
    # connector can't leak global compiler state into unrelated dialects just
    # because it was enumerated here.
    # Check retry deadlines under the same lock as imports and restoration.
    # Otherwise waiting requests can repeat a failed import or snapshot another
    # import's temporary changes to the shared compiler state.
    with _dialect_entry_point_lock:
        operators_snapshot = dict(sqla_compiler.OPERATORS)
        preparer_cls = sqla_compiler.IdentifierPreparer
        reserved_words = preparer_cls.reserved_words
        reserved_words_snapshot = set(reserved_words)
        for ep in entry_points(group="sqlalchemy.dialects"):
            ep_key = (ep.name, ep.value)
            retry_at = _dialect_entry_point_retry_at.get(ep_key)
            if ep_key in _failed_dialect_entry_points or (
                retry_at is not None and monotonic() < retry_at
            ):
                continue
            try:
                dialect = ep.load()
            except Exception as ex:  # pylint: disable=broad-except
                _dialect_entry_point_retry_at[ep_key] = (
                    monotonic() + _DIALECT_ENTRY_POINT_RETRY_SECONDS
                )
                logger.debug("Unable to load SQLAlchemy dialect %s: %s", ep.name, ex)
            else:
                _dialect_entry_point_retry_at.pop(ep_key, None)
                # A third-party entry point can load successfully yet not resolve to
                # a usable dialect. Validate the same dialect contract as the native
                # loop so malformed connectors are neither advertised nor allowed to
                # abort the whole enumeration.
                backend = getattr(dialect, "name", None)
                if (
                    not isinstance(dialect, type)
                    or not issubclass(dialect, DefaultDialect)
                    or not isinstance(backend, (str, bytes))
                    or not hasattr(dialect, "driver")
                    or dialect.driver == "adodbapi"
                ):
                    _failed_dialect_entry_points.add(ep_key)
                    logger.warning(
                        "Skipping SQLAlchemy dialect entry point %r: %r did not "
                        "resolve to a usable dialect (%r)",
                        ep.name,
                        ep.value,
                        dialect,
                    )
                    continue
                if isinstance(backend, bytes):
                    backend = backend.decode()
                backend = backend_replacements.get(backend, backend)

                driver = dialect.driver
                if isinstance(driver, bytes):
                    driver = driver.decode()
                drivers[backend].add(driver)
            finally:
                # Restore without ever emptying the shared objects, so SQL compiled
                # concurrently on another thread never sees a transiently empty
                # operator map or reserved-word set: drop only what the dialect
                # added, then put back what it removed or changed.
                operators = sqla_compiler.OPERATORS
                if operators != operators_snapshot:
                    for key in operators.keys() - operators_snapshot.keys():
                        operators.pop(key, None)
                    operators.update(operators_snapshot)
                if preparer_cls.reserved_words is not reserved_words:
                    preparer_cls.reserved_words = reserved_words
                if reserved_words != reserved_words_snapshot:
                    reserved_words.difference_update(
                        reserved_words - reserved_words_snapshot
                    )
                    reserved_words.update(reserved_words_snapshot)

    dbs_denylist = app.config["DBS_AVAILABLE_DENYLIST"]
    if not feature_flag_manager.is_feature_enabled("ENABLE_SUPERSET_META_DB"):
        dbs_denylist["superset"] = {""}
    dbs_denylist_engines = dbs_denylist.keys()
    available_engines = {}

    for engine_spec in engine_specs:
        driver = drivers[engine_spec.engine]
        if engine_spec.engine in dbs_denylist_engines and any(
            driver in dbs_denylist[engine_spec.engine]
            for driver in (
                engine_spec.default_driver,
                *engine_spec.default_driver_aliases,
            )
        ):
            # do not add denied db engine specs to available list
            continue

        # lookup driver by engine aliases.
        if not driver and engine_spec.engine_aliases:
            for alias in engine_spec.engine_aliases:
                driver = drivers[alias]
                if driver:
                    break

        available_engines[engine_spec] = driver

    return available_engines
