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
"""Decides whether `tag-release.yml` needs to override the Dockerfile target
`supersetbot` resolved for a build preset.

supersetbot's preset -> Dockerfile-target mapping tracks current master, but
`tag-release.yml`'s docker-release job can check out an arbitrary
*historical* release ref mid-job (via `workflow_dispatch` or a
`release: edited` event) while keeping supersetbot from the triggering
(current master) revision. A preset introduced after that release won't have
a matching stage in its Dockerfile. That's what broke in #44220: `superset`
was added as both a new Dockerfile stage and the preset backing the plain
tags (`latest`, `<version>`, per-SHA) by #44100. Releases cut before it
(5.0.0, 6.0.0, 6.1.0 -- every release published as of #44220) still have
their plain tags built from the pre-existing `lean` stage, so that's the
correct substitute for `superset` on those releases, not a guess -- see
`docs/admin_docs/installation/docker-builds.mdx` as of #44100 for the plain
tag's pre-split source.

With `--python-supported <preset>`, it instead decides whether that release
supports the Python version the preset builds (see `python_supported`), so
`tag-release.yml` can skip a preset such as "py311" for a release that
requires a newer Python.
"""

import re
import sys
import tomllib
from pathlib import Path

# Matches the value of a `--target <stage>` flag on an assembled buildx
# command line. Restricted to Docker's own legal stage-name characters so an
# unrelated `--target` elsewhere in the output can't smuggle in a bogus value.
_TARGET_FLAG_RE = re.compile(r"--target\s+([A-Za-z0-9_.-]+)")
_PY_VER_ARG_RE = re.compile(r"--build-arg\s+PY_VER=(\d+)\.(\d+)")
_REQUIRES_PYTHON_CLAUSE_RE = re.compile(
    r"^(>=|<=|==|!=|>|<)\s*(\d+)\.(\d+)(?:\.(?:\d+|\*))*$"
)
# Exit status of `--python-supported` when the release does not support the
# preset's Python, so the caller can tell "skip this preset" from an error.
PYTHON_UNSUPPORTED_EXIT = 3


def _stage_exists(dockerfile_text: str, stage: str) -> bool:
    """Whether `dockerfile_text` defines a build stage named `stage`.

    Anchored to the start of a line (only whitespace may precede `FROM`) so a
    comment (`# FROM ... AS stage`) or a stage name merely mentioned in a RUN
    command can't produce a false positive. Case-insensitive and whitespace-
    tolerant because Dockerfile's own `FROM`/`AS` keywords are too.
    """
    pattern = re.compile(
        rf"^[ \t]*FROM\s+.*\s+AS\s+{re.escape(stage)}\s*$",
        re.IGNORECASE | re.MULTILINE,
    )
    return pattern.search(dockerfile_text) is not None


def resolve_extra_flags(
    build_preset: str,
    dry_run_output: str,
    dockerfile_text: str,
) -> str | None:
    """Returns the `--extra-flags` override for `supersetbot docker`, or
    `None` if the preset's own target already works as-is.

    Args:
        build_preset: the `--preset` value passed to `supersetbot docker`.
        dry_run_output: stdout of `supersetbot docker ... --dry-run` for
            this preset/release.
        dockerfile_text: the contents of the `Dockerfile` actually checked
            out for the release being refreshed.

    Raises:
        ValueError: the dry-run output named no `--target` at all, or named
            one that's missing from this release's Dockerfile with no
            known-safe substitute. Either way this is an unexpected
            condition the caller should fail loudly on rather than silently
            build the wrong thing (or nothing) -- see #44220.
    """
    # A repeated `--target` on a buildx command line resolves to its last
    # occurrence (buildx keeps the last value of any repeated flag), so the
    # effective target is the final match, not the first.
    matches = _TARGET_FLAG_RE.findall(dry_run_output)
    if not matches:
        raise ValueError(
            "supersetbot's --dry-run output did not contain a --target "
            "flag; cannot determine which Dockerfile stage this preset "
            "would build. Refusing to guess -- see #44220."
        )
    target_stage = matches[-1]

    if _stage_exists(dockerfile_text, target_stage):
        return None

    if build_preset == "superset" and _stage_exists(dockerfile_text, "lean"):
        return "--target lean --label target=lean"

    raise ValueError(
        f"Preset '{build_preset}' resolves to Dockerfile target "
        f"'{target_stage}', which does not exist in this release, and no "
        "known-safe substitute applies. Refusing to guess -- see #44220 for "
        "the same failure mode with the 'superset' preset."
    )


def _requires_python(pyproject_text: str | None) -> str | None:
    """Returns `[project] requires-python` from a release's pyproject.toml."""
    if not pyproject_text:
        return None
    project = tomllib.loads(pyproject_text).get("project", {})
    requires_python = project.get("requires-python")
    return requires_python if isinstance(requires_python, str) else None


def python_supported(dry_run_output: str, pyproject_text: str | None) -> bool:
    """Whether the checked-out release supports the Python a preset builds.

    `tag-release.yml`'s matrix comes from the revision that runs it (master,
    for a manual run), so it can list presets such as "py311"/"py312" that
    the release being built no longer supports: Superset 8.0 and later
    require Python 3.13. The preset's Python is the last `PY_VER` build-arg
    in supersetbot's `--dry-run` output (buildx keeps the last value of a
    repeated flag); the release's `requires-python` decides.

    Compares at minor-version granularity, which is all a Docker `PY_VER`
    line (e.g. `3.11-slim-bookworm`) carries. A dry run without `PY_VER`, or
    a release without `requires-python`, is treated as supported, which
    keeps the behavior from before this check existed.

    Raises:
        ValueError: `requires-python` uses an operator this check does not
            evaluate (e.g. `~=`); refusing to guess, as above.
    """
    matches = _PY_VER_ARG_RE.findall(dry_run_output)
    requires_python = _requires_python(pyproject_text)
    if not matches or not requires_python:
        return True
    python = (int(matches[-1][0]), int(matches[-1][1]))

    for clause in requires_python.split(","):
        match = _REQUIRES_PYTHON_CLAUSE_RE.match(clause.strip())
        if match is None:
            raise ValueError(
                f"Cannot evaluate requires-python clause {clause.strip()!r} "
                f"from {requires_python!r}. Refusing to guess whether this "
                "release supports the preset's Python."
            )
        operator, major, minor = (
            match.group(1),
            int(match.group(2)),
            int(match.group(3)),
        )
        bound = (major, minor)
        satisfied = {
            ">=": python >= bound,
            ">": python > bound,
            "<=": python <= bound,
            "<": python < bound,
            "==": python == bound,
            "!=": python != bound,
        }[operator]
        if not satisfied:
            return False
    return True


def _python_supported_cli(build_preset: str) -> None:
    pyproject = Path("pyproject.toml")
    try:
        supported = python_supported(
            sys.stdin.read(),
            pyproject.read_text() if pyproject.exists() else None,
        )
    except ValueError as ex:
        print(f"::error::{ex}", file=sys.stderr)
        sys.exit(1)
    if not supported:
        print(
            f"::notice::Skipping preset '{build_preset}': this release's "
            "requires-python excludes the Python version it builds.",
            file=sys.stderr,
        )
        sys.exit(PYTHON_UNSUPPORTED_EXIT)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--python-supported":
        _python_supported_cli(sys.argv[2])
        sys.exit(0)

    if len(sys.argv) != 2:
        print(
            "Usage: docker_release_target.py [--python-supported] <build_preset>",
            file=sys.stderr,
        )
        sys.exit(2)

    try:
        result = resolve_extra_flags(
            build_preset=sys.argv[1],
            dry_run_output=sys.stdin.read(),
            dockerfile_text=Path("Dockerfile").read_text(),
        )
    except ValueError as ex:
        print(f"::error::{ex}", file=sys.stderr)
        sys.exit(1)

    if result:
        print(
            f"::notice::Preset '{sys.argv[1]}' needs an override for this "
            f"release; building with: {result}",
            file=sys.stderr,
        )
        print(result)
