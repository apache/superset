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
"""Pick the testcontainers dialects a pull request needs to run.

The Testcontainers workflow runs one job per dialect. On a pull request,
a change to one engine spec only needs the dialects whose tests import
that spec, directly or through the spec modules and test helpers they
import (a change to ``presto.py`` runs Trino, ``postgres.py`` runs Postgres
and the engines built on it, ``base.py`` runs everything). A change to an
engine no suite imports (Databricks, Snowflake, ...) or to the README runs
none.

Only ``import`` statements are followed. At run time the suites also load
every engine spec module through ``load_engine_specs()``, which this cannot
see: a change to a spec no suite imports that breaks that load, or changes
which spec a backend resolves to, is not exercised against a database on
the pull request. ``tests/unit_tests/db_engine_specs/test_init.py`` covers
the load itself, and the nightly run covers every dialect.

Anything shared runs the full matrix: the workflow file, this script,
``pyproject.toml`` and ``requirements/`` (driver pins), and any file under
``tests/testcontainers/`` other than a dialect's own
``db_engine_specs/test_<dialect>.py`` and the ``versioning/`` suite, which
has its own workflow. A ``test_<dialect>.py`` whose dialect is not in the
matrix passed in (a nightly-only one) runs nothing. Any error here runs the
full matrix: a broken selector costs runner time, never coverage.

Reads the full matrix (JSON list of ``{"dialect": ...}`` entries) from
``FULL_MATRIX`` and the changed paths, one per line, from the file named by
``--changed-files``. Prints the JSON list of entries to run.

Only the standard library is used, and PR code is parsed with ``ast``,
never imported or run.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import sys
from pathlib import Path

SPEC_PACKAGE = "superset.db_engine_specs"
SPEC_DIR = "superset/db_engine_specs/"
TESTS_PACKAGE = "tests.testcontainers"
TESTS_DIR = "tests/testcontainers/"
DIALECT_TESTS_DIR = "tests/testcontainers/db_engine_specs/"
VERSIONING_DIR = "tests/testcontainers/versioning/"
FULL_RUN_FILES = {
    ".github/workflows/testcontainers.yml",
    "scripts/testcontainers_matrix.py",
    "pyproject.toml",
}
FULL_RUN_DIRS = ("requirements/",)


def module_for(path: str) -> str | None:
    """``superset/db_engine_specs/x.py`` -> ``superset.db_engine_specs.x``."""
    if not path.startswith(SPEC_DIR) or not path.endswith(".py"):
        return None
    parts = path[: -len(".py")].split("/")
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def file_for(module: str, root: Path) -> Path | None:
    base = root.joinpath(*module.split("."))
    for candidate in (base.with_suffix(".py"), base / "__init__.py"):
        if candidate.is_file():
            return candidate
    return None


def is_dialect_test(path: str) -> bool:
    """``tests/testcontainers/db_engine_specs/test_<dialect>.py``."""
    name = path[len(DIALECT_TESTS_DIR) :]
    return (
        path.startswith(DIALECT_TESTS_DIR)
        and "/" not in name
        and name.startswith("test_")
        and name.endswith(".py")
    )


def followed(name: str) -> str | None:
    """The package (engine specs or the suites' helpers) a module is in."""
    for package in (SPEC_PACKAGE, TESTS_PACKAGE):
        if name == package or name.startswith(f"{package}."):
            return package
    return None


def followed_imports(path: Path, module: str, root: Path) -> set[str]:
    """Engine spec and test helper modules a file imports, anywhere in it
    (lazy imports too)."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    is_package = path.name == "__init__.py"
    package = module if is_package else module.rpartition(".")[0]
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                anchor = package.split(".")
                if node.level > 1:
                    anchor = anchor[: -(node.level - 1)]
                base = ".".join(anchor + ([node.module] if node.module else []))
            else:
                base = node.module or ""
            found.add(base)
            # `from superset.db_engine_specs import base` names a submodule.
            for alias in node.names:
                name = f"{base}.{alias.name}"
                if file_for(name, root) is not None:
                    found.add(name)
    return {name for name in found if followed(name)}


def with_parents(module: str, package: str) -> set[str]:
    """A module and the packages Python imports on the way to it."""
    parts = module.split(".")
    return {".".join(parts[:i]) for i in range(len(package.split(".")), len(parts) + 1)}


def spec_closure(test_file: str, root: Path) -> set[str]:
    """Every engine spec module a dialect's tests load through imports."""
    seen: set[str] = set()
    queue = list(
        followed_imports(
            root / test_file, test_file[: -len(".py")].replace("/", "."), root
        )
    )
    while queue:
        name = queue.pop()
        package = followed(name)
        if package is None:
            continue
        for module in with_parents(name, package):
            if module in seen:
                continue
            seen.add(module)
            source = file_for(module, root)
            if source is not None:
                queue.extend(followed_imports(source, module, root))
    return {module for module in seen if followed(module) == SPEC_PACKAGE}


def select(
    matrix: list[dict[str, object]], changed: list[str], root: Path
) -> tuple[list[dict[str, object]], str]:
    """The matrix entries to run, and a one-line reason."""
    for path in changed:
        if path in FULL_RUN_FILES or path.startswith(FULL_RUN_DIRS):
            return matrix, f"full matrix: {path} changed"
        if (
            path.startswith(TESTS_DIR)
            and not path.startswith(VERSIONING_DIR)
            and not is_dialect_test(path)
        ):
            return matrix, f"full matrix: shared test file {path} changed"

    changed_modules = {m for m in map(module_for, changed) if m is not None}
    selected = []
    for entry in matrix:
        dialect = str(entry["dialect"])
        test_file = f"{DIALECT_TESTS_DIR}test_{dialect}.py"
        if test_file in changed:
            selected.append(entry)
            continue
        if not changed_modules:
            continue
        if not (root / test_file).is_file():
            # No suite to read imports from: run it rather than guess.
            selected.append(entry)
            continue
        if spec_closure(test_file, root) & changed_modules:
            selected.append(entry)
    names = ", ".join(str(entry["dialect"]) for entry in selected) or "none"
    return selected, f"dialects whose tests load a changed file: {names}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--changed-files", required=True)
    parser.add_argument("--root", default=".")
    args = parser.parse_args(argv)

    try:
        matrix = json.loads(os.environ["FULL_MATRIX"])
        if not isinstance(matrix, list):
            raise ValueError("FULL_MATRIX is not a JSON list")
    except (KeyError, ValueError) as error:
        # Nothing to fall back to here: the caller runs its own full matrix.
        print(f"::warning::No usable FULL_MATRIX: {error!r}", file=sys.stderr)
        return 1
    try:
        changed = [
            line.strip()
            for line in Path(args.changed_files).read_text().splitlines()
            if line.strip()
        ]
        if not changed:
            raise ValueError("no changed files listed")
        selected, reason = select(matrix, changed, Path(args.root))
    except Exception as error:  # any failure runs everything
        print(f"::warning::Running the full matrix: {error}", file=sys.stderr)
        selected, reason = matrix, f"full matrix: selector failed ({error})"
    print(reason, file=sys.stderr)
    print(json.dumps(selected, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
