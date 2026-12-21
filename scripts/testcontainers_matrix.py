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
that spec, directly or through the spec modules it imports (a change to
``presto.py`` runs Trino, ``postgres.py`` runs Postgres and the engines
built on it, ``base.py`` runs everything). A change to an engine with no
testcontainers suite (Databricks, Snowflake, ...) or to the README runs
none. The nightly run still covers every dialect.

Anything shared runs the full matrix: the workflow file, this script,
``pyproject.toml``
and ``requirements/`` (driver pins), and any file under
``tests/testcontainers/`` other than a dialect's own ``test_<dialect>.py``.
So does any error here: a broken selector costs runner time, never
coverage.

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


def spec_imports(path: Path, module: str | None, root: Path) -> set[str]:
    """Engine spec modules a file imports, anywhere in it (lazy imports too)."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    package = None
    if module is not None:
        is_package = path.name == "__init__.py"
        package = module if is_package else module.rpartition(".")[0]
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                if package is None:
                    continue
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
    return {
        name
        for name in found
        if name == SPEC_PACKAGE or name.startswith(f"{SPEC_PACKAGE}.")
    }


def with_parents(module: str) -> set[str]:
    """A module and the packages Python imports on the way to it."""
    parts = module.split(".")
    return {
        ".".join(parts[:i]) for i in range(len(SPEC_PACKAGE.split(".")), len(parts) + 1)
    }


def spec_closure(test_file: Path, root: Path) -> set[str]:
    """Every engine spec module a dialect's tests load."""
    seen: set[str] = set()
    queue = list(spec_imports(test_file, None, root))
    while queue:
        name = queue.pop()
        for module in with_parents(name):
            if module in seen:
                continue
            seen.add(module)
            source = file_for(module, root)
            if source is not None:
                queue.extend(spec_imports(source, module, root))
    return seen


def select(
    matrix: list[dict[str, object]], changed: list[str], root: Path
) -> tuple[list[dict[str, object]], str]:
    """The matrix entries to run, and a one-line reason."""
    dialects = {str(entry["dialect"]) for entry in matrix}
    own_tests = {f"{DIALECT_TESTS_DIR}test_{dialect}.py" for dialect in dialects}
    for path in changed:
        if path in FULL_RUN_FILES or path.startswith(FULL_RUN_DIRS):
            return matrix, f"full matrix: {path} changed"
        if (
            path.startswith(TESTS_DIR)
            and not path.startswith(VERSIONING_DIR)
            and path not in own_tests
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
        source = root / test_file
        if not source.is_file():
            # No suite to read imports from: run it rather than guess.
            selected.append(entry)
            continue
        if spec_closure(source, root) & changed_modules:
            selected.append(entry)
    names = ", ".join(str(entry["dialect"]) for entry in selected) or "none"
    return selected, f"dialects whose tests load a changed file: {names}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--changed-files", required=True)
    parser.add_argument("--root", default=".")
    args = parser.parse_args(argv)

    matrix = json.loads(os.environ["FULL_MATRIX"])
    try:
        changed = [
            line.strip()
            for line in Path(args.changed_files).read_text().splitlines()
            if line.strip()
        ]
        if not changed:
            raise ValueError("no changed files listed")
        selected, reason = select(matrix, changed, Path(args.root))
    except Exception as error:  # noqa: BLE001 - any failure runs everything
        print(f"::warning::Running the full matrix: {error}", file=sys.stderr)
        selected, reason = matrix, f"full matrix: selector failed ({error})"
    print(reason, file=sys.stderr)
    print(json.dumps(selected, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
