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

import argparse
import json
import os
import re
import subprocess
import time
from typing import Any, Optional
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

# The change detector gates the entire CI matrix, so a single transient GitHub
# API hiccup should not fail the build. Retry server errors and network blips
# with exponential backoff before giving up.
MAX_RETRIES: int = 4
RETRY_BACKOFF_SECONDS: int = 2
REQUEST_TIMEOUT_SECONDS: int = 30
ZERO_SHA = "0" * 40
# Returned by last_evaluated_sha() when no earlier run covered anything (every
# run it can see was cancelled), so callers check everything instead of only
# the latest push.
EVALUATE_ALL = "all"
# How many of a workflow's earlier push runs last_evaluated_sha() looks at.
# The API's maximum page size, so a long queue of collapsed pushes still
# leaves a run that ran within reach.
RUNS_PER_PAGE: int = 100
# GitHub returns 429 when throttling, which is transient and worth retrying
# alongside 5xx server errors. It also returns 403 for two very different
# reasons — a secondary rate limit, and a token missing the required scope —
# so 403 is only retried when the response headers show throttling. Retrying a
# scope failure just delays the error and buries its cause.
RETRYABLE_STATUS_CODES: frozenset[int] = frozenset({429})
# Changed files are read from git first. Every workflow that runs this script
# has already checked out the repository, and fetching a commit or two from a
# public remote costs nothing against the GITHUB_TOKEN rate limit, which all
# of the repository's workflow runs share. The GitHub API is only the fallback.
GIT_TIMEOUT_SECONDS: int = 120

# Translation catalogs under superset/translations/. The app never reads
# them from the repository (images compile the .mo files at build time), and
# the Translations workflow checks them on their own, so a change touching
# only catalogs leaves the "python" and "python-app" groups alone. Only .po
# and .pot files are committed; .mo is listed so a compiled catalog that does
# get committed is treated the same way.
TRANSLATION_CATALOGS = r"translations/.+\.(po|pot|mo)$"

# Modules under tests/unit_tests/ that the integration suites import. They
# stay in "python-app" so a change to one still runs the suites that use it;
# test_python_app_covers_unit_test_modules_the_app_suites_import keeps this
# list in step with the imports.
UNIT_TEST_MODULES_SHARED_WITH_APP_SUITES = [
    r"^tests/unit_tests/__init__\.py$",
    r"^tests/unit_tests/fixtures/",
    r"^tests/unit_tests/annotation_layers/(__init__|fixtures)\.py$",
    r"^tests/unit_tests/commands/(__init__|report/__init__)\.py$",
    r"^tests/unit_tests/commands/report/execution_claim_test\.py$",
    r"^tests/unit_tests/semantic_layers/conftest\.py$",
]

# Define patterns for each group of files you're interested in
PATTERNS = {
    "python": [
        r"^\.github/workflows/.*python",
        # Sourced by the Python test jobs (database setup, test data).
        r"^\.github/workflows/bashlib\.sh$",
        r"^\.github/workflows/frontend-bundle-size-nightly\.yml$",
        # tests/unit_tests/scripts/change_detector_test.py reads these
        # workflows to pin their gates, so a change to one runs Python-Unit. They
        # land in "python-app" too, so it also starts the app suites.
        r"^\.github/workflows/superset-(translations|e2e|app-cli)\.yml$",
        r"^docker-compose-image-tag\.yml$",
        r"^tests/",
        rf"^superset/(?!{TRANSLATION_CATALOGS})",
        r"^superset-core/",
        r"^scripts/",
        r"^setup\.py",
        r"^pyproject\.toml$",
        r"^requirements/.+\.txt",
        r"^pyproject\.toml",
        r"^.pylintrc",
        # Cases shared by a Python and a frontend test suite, kept in the
        # frontend tree; a change to one must run the Python side too.
        r"^superset-frontend/src/features/canvas/gridCases\.json$",
        r"^superset-frontend/src/dashboard/util/tabUrlNamesCases\.json$",
        # tests/unit_tests/mcp_service/chart/test_chart_guidance.py reads the
        # frontend's chart keys, so a new chart type must run the Python side.
        r"^superset-frontend/packages/superset-ui-core/src/chart/types/VizType\.ts$",
        r"^superset-frontend/plugins/preset-chart-deckgl/src/preset\.ts$",
        r"^superset-frontend/src/visualizations/presets/",
        r"^superset-frontend/src/setup/setupPlugins(Extra)?\.ts$",
        # Python tests read these docs inputs; docs-only edits must run them.
        r"^docs/admin_docs/configuration/mcp-server\.mdx$",
        r"^docs/admin_docs/security/security\.mdx$",
        r"^docs/developer_docs/extensions/mcp\.md$",
        r"^docs/docs/using-superset/using-ai-with-superset\.mdx$",
        r"^docs/scripts/generate-database-docs\.mjs$",
        r"^docs/static/resources/openapi\.json$",
        # See the note in "frontend": setup-backend/change-detector are this
        # group's own setup.
        r"^\.github/actions/",
    ],
    "frontend": [
        r"^\.github/workflows/.*(bashlib|frontend|e2e)",
        # Composite actions are shared setup, matched by nothing else. Listed
        # under "python" too -- setup-backend is a backend action, so gating it
        # on "frontend" alone would skip the Python jobs whose setup changed.
        r"^\.github/actions/",
        r"^superset-frontend/",
    ],
    # Scopes the semantic-cache coordination job (real Redis/Sentinel services)
    # to changes that can affect it, instead of every python-touching PR.
    "semantic-layers": [
        r"^\.github/workflows/superset-python-integrationtest\.yml$",
        r"^\.github/actions/change-detector/",
        r"^scripts/change_detector\.py$",
        r"^superset/semantic_layers/",
        # The owner-token lease operations the job exercises against real
        # Redis/Sentinel live outside the semantic_layers package.
        r"^superset/coordination/cache_backend\.py$",
        r"^superset/utils/cache_manager\.py$",
        r"^superset-core/src/superset_core/semantic_layers/",
        r"^tests/unit_tests/semantic_layers/",
        r"^tests/integration_tests/semantic_layers/",
    ],
    # Scopes the Presto/Hive legs on pull requests to changes that can affect
    # them: the engine specs, SQL parsing, the models and connectors, and the
    # chart-data and SQL Lab flows those legs run (`-m 'chart_data_flow or
    # sql_json_flow or hive_engine_spec'`), plus dependencies and CI setup.
    # Pushes still run both legs on any "python" change.
    "db-engines": [
        r"^\.github/workflows/superset-python-presto-hive\.yml$",
        r"^\.github/workflows/bashlib\.sh$",
        r"^\.github/actions/",
        r"^scripts/change_detector\.py$",
        r"^scripts/python_tests\.sh$",
        r"^scripts/databases/hive/",
        r"^requirements/.+\.txt$",
        r"^pyproject\.toml$",
        r"^setup\.py$",
        r"^superset/config\.py$",
        r"^superset/db_engine_specs/",
        r"^superset/sql_validators/",
        r"^superset/jinja_context\.py$",
        r"^superset/commands/(chart/data|sql_lab)/",
        r"^superset/commands/chart/query_context_builder\.py$",
        r"^superset/commands/database/validate_sql\.py$",
        r"^superset/databases/api\.py$",
        r"^superset/sql/",
        r"^superset/models/",
        r"^superset/connectors/",
        r"^superset/sql_lab\.py$",
        r"^superset/sqllab/",
        r"^superset/common/",
        r"^superset/charts/data/",
        r"^superset/result_set\.py$",
        r"^tests/integration_tests/(conftest|superset_test_config|sqllab_tests)\.py$",
        r"^tests/integration_tests/charts/data/",
        # Test support the marked tests run through: example-table setup and
        # loading, query-context builders and the SQL Lab helpers.
        r"^tests/conftest\.py$",
        r"^tests/(common|example_data)/",
        r"^tests/integration_tests/(base_tests|test_app|constants)\.py$",
        r"^tests/integration_tests/fixtures/",
        r"^tests/integration_tests/databases/api_tests\.py$",
        r"^tests/integration_tests/db_engine_specs/hive_tests\.py$",
    ],
    # Scopes the MySQL and SQLite integration legs on pull requests. Postgres
    # runs the full suite on every "python-app" change; these two run on a pull
    # request only when it touches code whose behavior depends on the
    # database backend: dialect-specific SQL, the ORM models and queries,
    # migrations, the commands, DAOs and security code where MySQL's
    # case-insensitive collation or SQLite's transaction handling broke
    # before, and the packages the legs run through `superset init` and
    # `load-test-users` before pytest (cli, initialization, security).
    # The integration tests are in the group too: some of them run on one
    # backend only, so a pull request that edits one has to run it there.
    # Pushes to master and release branches still run both on any
    # "python-app" change.
    # Checked against the MySQL- and SQLite-only failures on pull requests
    # from September to December 2026: each real one touched a path below.
    "db-backends": [
        r"^\.github/workflows/superset-python-integrationtest\.yml$",
        r"^\.github/workflows/bashlib\.sh$",
        r"^\.github/actions/",
        r"^scripts/change_detector\.py$",
        r"^scripts/python_tests\.sh$",
        r"^requirements/.+\.txt$",
        r"^pyproject\.toml$",
        r"^setup\.py$",
        r"^superset/config\.py$",
        r"^superset/db_engine_specs/",
        r"^superset/models/",
        r"^superset/migrations/",
        r"^superset/connectors/",
        r"^superset/sql/",
        r"^superset/daos/",
        r"^superset/key_value/",
        r"^superset/distributed_lock/",
        r"^superset/commands/",
        r"^superset/security/",
        r"^superset/cli/",
        r"^superset/tags/",
        r"^superset/initialization/",
        r"^superset/versioning/",
        r"^superset/tasks/utils\.py$",
        r"^superset/semantic_layers/execution\.py$",
        r"^superset/integrations/teams/models\.py$",
        r"^superset/utils/core\.py$",
        r"^superset/utils/database\.py$",
        r"^superset/utils/metadata\.py$",
        r"^tests/integration_tests/",
    ],
    # The Translations workflow's catalog checks (babel-extract, and the
    # frontend language-pack build, which reads the .po files).
    "translations": [
        r"^superset/translations/",
        r"^scripts/translations/",
        r"^\.github/workflows/superset-translations\.yml$",
    ],
    "docker": [
        r"^Dockerfile$",
        r"^docker.*",
        r"^\.github/workflows/docker\.yml$",
        r"^\.grype\.yaml$",
    ],
    # Files outside the "docker" group that can still break an image build:
    # the Python and npm dependency manifests the Dockerfile installs from,
    # the build context filter, the frontend build configuration the webpack
    # build reads, and the scripts and setup actions the docker.yml build
    # runs through.
    # Pull requests build images only for "docker" or "docker-deps" changes;
    # pushes build for any python/frontend/docker/docker-deps change.
    "docker-deps": [
        # "^docker.*" above does not match the leading dot.
        r"^\.dockerignore$",
        r"^requirements/.+\.txt$",
        r"^pyproject\.toml$",
        r"^setup\.py$",
        r"^MANIFEST\.in$",
        r"^superset-core/pyproject\.toml$",
        r"^superset-extensions-cli/pyproject\.toml$",
        r"^superset-frontend/(.+/)?package(-lock)?\.json$",
        r"^superset-frontend/\.npmrc$",
        # webpack.config.js imports webpack.proxy-config.js unconditionally.
        r"^superset-frontend/(webpack\.config|webpack\.proxy-config|babel\.config)\.js$",
        r"^superset-frontend/tsconfig\.json$",
        r"^superset-websocket/package(-lock)?\.json$",
        r"^scripts/docker-(build-plan|build-extra-flags|publish-guard)\.sh$",
        r"^\.github/actions/setup-(docker|supersetbot)/",
    ],
    # Scopes E2E's Global Async Queries suite on pull requests. Pushes run it
    # on any Python or frontend change, so a regression from outside these
    # paths still shows up on master.
    "e2e-async-queries": [
        r"^\.github/workflows/(superset-e2e\.yml|bashlib\.sh)$",
        r"^\.github/actions/",
        r"^scripts/change_detector\.py$",
        r"^requirements/.+\.txt$",
        r"^pyproject\.toml$",
        r"^superset/config\.py$",
        r"^superset/initialization/",
        r"^superset/realtime/",
        r"^superset/websocket/",
        r"^superset/tasks/",
        r"^superset/commands/(tasks|distributed_lock|sql_lab)/",
        r"^superset/distributed_lock/",
        r"^superset/(daos|models)/task(s|_subscribers|_dependencies)\.py$",
        r"^superset/coordination/",
        r"^superset/utils/cache_manager\.py$",
        r"^superset-core/src/superset_core/tasks/",
        r"^superset/common/query_(context|serialization)",
        r"^superset/charts/data/",
        r"^superset/charts/schemas\.py$",
        r"^superset/commands/chart/data/",
        r"^superset/sql_lab\.py$",
        r"^superset/sqllab/",
        r"^superset/views/base\.py$",
        r"^tests/integration_tests/superset_test_config(_gaq)?\.py$",
        r"^superset-frontend/package(-lock)?\.json$",
        r"^superset-frontend/playwright\.config\.ts$",
        r"^superset-frontend/playwright/tests/.*global-async-query",
        # What the GAQ specs import: fixtures, page objects and helpers.
        r"^superset-frontend/playwright/(global-setup\.ts|helpers/|pages/|"
        r"components/|utils/|tests/dashboard/dashboard-test-helpers\.ts$)",
        r"^superset-frontend/src/middleware/",
        r"^superset-frontend/src/utils/asyncMode\.ts$",
        r"^superset-frontend/src/explore/exploreUtils/",
        r"^superset-frontend/src/components/Chart/",
        r"^superset-frontend/src/SqlLab/actions/",
        r"^superset-frontend/src/hooks/useTabId\.ts$",
        r"^superset-frontend/src/dashboard/components/nativeFilters/"
        r"FilterBar/FilterControls/FilterValue\.tsx$",
        r"^superset-frontend/packages/superset-ui-core/src/(chart|connection)/",
    ],
    "docs": [
        r"^docs/",
        # Database pages are generated from the engine specs.
        r"^superset/db_engine_specs/",
        r"^\.github/workflows/superset-docs-verify\.yml$",
        # The docs build compiles these, and intro.md is built from README.md.
        r"^superset-frontend/packages/superset-ui-core/src/",
        r"^superset-frontend/packages/superset-core/src/",
        r"^README\.md$",
        r"^scripts/change_detector\.py$",
        r"^\.github/actions/",
    ],
    "superset-extensions-cli": [
        r"^\.github/workflows/superset-python-checks\.yml$",
        r"^superset-extensions-cli/",
        r"^superset-core/",
    ],
    # Scopes E2E's `/app/prefix` leg (subdirectory deployment) on pull
    # requests. Pushes run it on any Python or frontend change, so a
    # regression from outside these paths still shows up on master.
    "e2e-app-root": [
        r"^\.github/workflows/(superset-e2e\.yml|bashlib\.sh)$",
        r"^\.github/actions/",
        r"^scripts/change_detector\.py$",
        r"^requirements/.+\.txt$",
        r"^pyproject\.toml$",
        r"^superset/(app|config)\.py$",
        r"^superset/initialization/",
        r"^superset/middleware/",
        r"^superset/templates/",
        r"^superset/extensions/__init__\.py$",
        r"^superset/utils/urls\.py$",
        r"^superset/views/(base|pwa_manifest)\.py$",
        r"^tests/integration_tests/superset_test_config\.py$",
        r"^superset-frontend/package(-lock)?\.json$",
        r"^superset-frontend/webpack\.config\.js$",
        r"^superset-frontend/playwright\.config\.ts$",
        # The leg runs the whole suite, so any test, page object or helper
        # change can break it under the prefix.
        r"^superset-frontend/playwright/",
        r"^superset-frontend/src/(preamble\.ts|setup/|views/|embedded/)",
        r"^superset-frontend/src/pages/Login/",
        r"^superset-frontend/src/utils/navigationUtils\.ts$",
        r"^superset-frontend/src/explore/exploreUtils/",
        r"^superset-frontend/src/SqlLab/components/ResultSet/index\.tsx$",
        r"^superset-frontend/src/utils/(pathUtils|getBootstrapData)\.ts$",
        r"^superset-frontend/packages/superset-ui-core/src/connection/",
    ],
}
# What the app-level suites (Integration, E2E, App CLI) need: "python" minus
# unit tests, which only the Python-Unit workflow runs. Shared test support
# (tests/conftest.py, tests/common/, tests/fixtures/, tests/example_data/,
# tests/integration_tests/, ...) stays in, along with the unit-test modules
# the integration suites import.
PATTERNS["python-app"] = [
    r"^tests/(?!unit_tests/)" if pattern == r"^tests/" else pattern
    for pattern in PATTERNS["python"]
] + UNIT_TEST_MODULES_SHARED_WITH_APP_SUITES
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN")

# Maps each PATTERNS group to the CodeQL language(s) its files are written
# in, by file extension rather than directory. PATTERNS above groups files by
# project area (e.g. "frontend" means "under superset-frontend/"), which is
# right for gating CI jobs by area but wrong for picking which CodeQL
# languages to scan: a .js file outside superset-frontend/ (e.g. under
# scripts/ or superset/mcp_service/) is grouped under "python" by PATTERNS,
# so a consumer that reused the "frontend" group as a stand-in for
# "javascript changed" would silently skip scanning it. This reuses the same
# group names as PATTERNS rather than introducing new ones, so a group's
# language(s) can be looked up directly instead of via a separate mapping.
# See https://github.com/apache/superset/issues/44822.
GROUP_LANGUAGE_EXTENSIONS: dict[str, dict[str, str]] = {
    "python": {".py": "python"},
    "frontend": {
        ".js": "javascript",
        ".jsx": "javascript",
        ".ts": "javascript",
        ".tsx": "javascript",
        ".mjs": "javascript",
        ".cjs": "javascript",
    },
}
# Flattened for a direct extension -> language lookup, independent of which
# PATTERNS group (i.e. directory) the file lives in.
LANGUAGE_EXTENSIONS: dict[str, str] = {
    ext: lang
    for extensions in GROUP_LANGUAGE_EXTENSIONS.values()
    for ext, lang in extensions.items()
}


def detect_languages(files: Optional[list[str]]) -> list[str]:
    """Returns the CodeQL languages actually touched, by file extension.

    Unlike the PATTERNS groups above, this ignores which directory a file
    lives in: a .js file is "javascript" whether it's under
    superset-frontend/ or not. `files is None` (workflow_dispatch/schedule)
    means "assume everything changed", so every known language is returned.
    """
    if files is None:
        return sorted(set(LANGUAGE_EXTENSIONS.values()))
    languages = set()
    for file in files:
        _, ext = os.path.splitext(file)
        if lang := LANGUAGE_EXTENSIONS.get(ext):
            languages.add(lang)
    return sorted(languages)


def _is_rate_limited(err: HTTPError) -> bool:
    """Whether a 403 is GitHub throttling rather than a missing token scope."""
    headers = getattr(err, "headers", None)
    if headers is None:
        return False
    try:
        return (
            headers.get("x-ratelimit-remaining") == "0"
            or headers.get("retry-after") is not None
        )
    except AttributeError:
        return False


def _api_error_detail(err: object) -> str:
    """The API's own explanation, e.g. ``Resource not accessible by integration``.

    Without this a 403 is indistinguishable from a rate limit in the CI log.
    """
    try:
        body = err.read().decode("utf-8", "replace")  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001  # pylint: disable=broad-except
        return ""
    try:
        detail = json.loads(body).get("message") or body
    except (ValueError, AttributeError):
        detail = body
    # Bound the output so a large/HTML error page can't flood the CI log.
    return detail[:500]


def fetch_files_github_api(url: str):  # type: ignore
    """Fetches data using GitHub API, retrying on transient failures."""
    req = Request(url)  # noqa: S310
    req.add_header("Authorization", f"Bearer {GITHUB_TOKEN}")
    req.add_header("Accept", "application/vnd.github.v3+json")

    print(f"Fetching from {url}")
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            with urlopen(req, timeout=REQUEST_TIMEOUT_SECONDS) as response:  # noqa: S310
                body = response.read()
                return json.loads(body)
        except (HTTPError, URLError, TimeoutError) as err:
            # Retry transient failures: network errors (URLError has no status
            # code), a timeout while the response is read (urllib raises that
            # one as a bare TimeoutError, not a URLError), 5xx server errors,
            # and GitHub rate-limit responses. Other 4xx client errors are
            # deterministic, so re-raise immediately. Also re-raise once the
            # retry budget is exhausted.
            status = getattr(err, "code", None)
            is_transient = (
                status is None
                or status >= 500
                or status in RETRYABLE_STATUS_CODES
                or (status == 403 and _is_rate_limited(err))  # type: ignore[arg-type]
            )
            if not is_transient or attempt == MAX_RETRIES:
                if detail := _api_error_detail(err):
                    print(f"GitHub API error {status}: {detail}")
                raise
            wait = RETRY_BACKOFF_SECONDS * 2 ** (attempt - 1)
            print(
                f"Attempt {attempt}/{MAX_RETRIES} failed ({err}); "
                f"retrying in {wait}s..."
            )
            time.sleep(wait)


def _git(*args: str) -> str:
    """Runs a git command in the working directory and returns its stdout."""
    return subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
        timeout=GIT_TIMEOUT_SECONDS,
    ).stdout


def _has_commit(rev: str) -> bool:
    try:
        _git("cat-file", "-e", f"{rev}^{{commit}}")
    except subprocess.CalledProcessError:
        return False
    return True


def _is_shallow() -> bool:
    return _git("rev-parse", "--is-shallow-repository").strip() == "true"


def fetch_changed_files_git(
    base: str, head: str, fetch: tuple[str, ...] = ()
) -> Optional[list[str]]:
    """Lists the files that differ between two commits, using git only.

    `fetch` names commits to fetch first when they are not already present.
    Checkouts are usually shallow, so a push's `before` commit or a merge
    commit's parent is often missing locally. In a shallow clone the fetch
    uses `--depth=2`, which brings a commit and its parents (all a tree diff
    needs); a full clone fetches without a depth so it stays a full clone.

    Returns None when git cannot answer (no repository, no remote, a commit
    that cannot be fetched), so the caller can fall back to the GitHub API.
    """
    try:
        for rev in fetch:
            if not _has_commit(f"{rev}^1"):
                depth = ("--depth=2",) if _is_shallow() else ()
                _git("fetch", "--no-tags", *depth, "origin", rev)
        # --no-renames lists a renamed file's old and new paths, so a move out
        # of a watched directory still triggers that directory's group.
        # -z prints each path verbatim and NUL-terminated: no quoting of
        # non-ASCII, quote or control characters, and no splitting inside a name.
        output = _git("diff", "--name-only", "--no-renames", "-z", base, head)
    except (subprocess.SubprocessError, OSError, UnicodeDecodeError) as err:
        print(f"git could not list the changed files ({err}); using the GitHub API")
        return None
    return [path for path in output.split("\0") if path]


def fetch_changed_files_pr(repo: str, pr_number: str) -> list[str]:
    """Fetches files changed in a PR using the GitHub API."""

    # NOTE: limited to 100 files ideally should page-through but instead resorting
    # to assuming we should trigger when 100 files have been touched
    url = f"https://api.github.com/repos/{repo}/pulls/{pr_number}/files?per_page=100"
    files = fetch_files_github_api(url)
    return [file_info["filename"] for file_info in files]


def fetch_changed_files_push(
    repo: str, sha: str, before_sha: Optional[str] = None
) -> list[str]:
    """Fetches files changed in a push event using GitHub API."""
    if before_sha:
        compare_url = (
            f"https://api.github.com/repos/{repo}/compare/{before_sha}...{sha}"
        )
        comparison_data = fetch_files_github_api(compare_url)
        return [file["filename"] for file in comparison_data["files"]]

    commit_url = f"https://api.github.com/repos/{repo}/commits/{sha}"
    commit_data = fetch_files_github_api(commit_url)

    if "parents" not in commit_data or len(commit_data["parents"]) < 1:
        raise RuntimeError("No parent commit found for comparison.")

    parent_sha = commit_data["parents"][0]["sha"]
    compare_url = f"https://api.github.com/repos/{repo}/compare/{parent_sha}...{sha}"
    comparison_data = fetch_files_github_api(compare_url)

    return [file["filename"] for file in comparison_data["files"]]


def changed_files_pr(repo: str, pr_number: str, sha: str) -> list[str]:
    """Files a PR changes, from git when possible, else from the GitHub API.

    For pull_request events the checked-out SHA is GitHub's test merge
    commit, whose first parent is the base branch, so the diff between them
    is exactly what the PR changes.
    """
    files = fetch_changed_files_git(f"{sha}^1", sha, fetch=(sha,))
    if files is None:
        files = fetch_changed_files_pr(repo, pr_number)
    return files


def changed_files_push(
    repo: str, sha: str, before_sha: Optional[str] = None
) -> list[str]:
    """Files a push changes, from git when possible, else from the GitHub API."""
    files = None
    if before_sha:
        files = fetch_changed_files_git(before_sha, sha, fetch=(before_sha, sha))
    if files is None:
        files = fetch_changed_files_push(repo, sha, before_sha)
    return files


def detect_changes(files: list[str], check_patterns: list) -> bool:  # type: ignore
    """Detects if any of the specified files match the provided patterns."""
    for file in files:
        for pattern in check_patterns:
            if re.match(pattern, file):
                return True
    return False


def print_files(files: list[str]) -> None:
    print("\n".join([f"- {s}" for s in files]))


def is_int(s: str) -> bool:
    return bool(re.match(r"^-?\d+$", s))


def get_push_event() -> dict[str, Any]:
    """Reads the webhook payload GitHub writes for the triggering event.

    Returns an empty dict when `GITHUB_EVENT_PATH` is unset (local runs).
    """
    event_path = os.getenv("GITHUB_EVENT_PATH")

    if not event_path:
        return {}

    with open(event_path, encoding="utf-8") as event_file:
        return json.load(event_file)


def _ran_step(run: dict[str, Any], step_name: str) -> bool:
    """Whether a step named `step_name` succeeded in any job of `run`'s
    latest attempt. An unreadable job list counts as yes, so the caller
    passes over the run and diffs from an older one: at worst a redundant
    build."""
    try:
        jobs = fetch_files_github_api(
            f"{run['jobs_url']}?filter=latest&per_page={RUNS_PER_PAGE}"
        )["jobs"]
    except (HTTPError, URLError, TimeoutError, KeyError, TypeError, ValueError) as err:
        print(f"Could not list the jobs of run {run.get('id')} ({err})")
        return True
    return any(
        step.get("name") == step_name and step.get("conclusion") == "success"
        for job in jobs
        for step in job.get("steps") or []
    )


def last_evaluated_sha(
    repo: str,
    sha: str,
    before_sha: str,
    skip_failed: bool = False,
    superseded_step: str = "",
) -> str:
    """The newest commit an earlier push run of this workflow covered.

    Workflows that collapse queued push runs (a concurrency group without
    cancel-in-progress) cancel a pending run when a newer push arrives, so the
    surviving run must also cover the replaced pushes, not only its own
    `before...sha`. Otherwise a frontend-only push that replaced a pending
    Python push would skip the Python suites for the Python change.

    Walks this workflow's push runs on the branch, newest first, and returns
    the head of the first earlier run that was not cancelled (it ran, or is
    running, against everything up to its head). "Not cancelled" is taken as
    "evaluated": a run that failed before its suites ran (a checkout or runner
    failure) still counts as covering its head. It shows as failed on the
    branch, and re-running it recomputes the base. With `skip_failed`, only a
    run that succeeded counts, for workflows whose output a failed run never
    produced, such as published images. A run with no conclusion does not
    count either: with one concurrency group per branch, an earlier push run
    still pending is a re-run (it keeps its run id), and it has published
    nothing yet.

    A workflow that skips its work because a newer commit reached the branch
    can cancel its own run, which then doesn't count. Where it can't (a job
    that might cancel siblings still doing their work), it can run a marker
    step instead and pass its name as `superseded_step`: a successful run in
    which that step succeeded doesn't count either, since it covered nothing.

    Returns `EVALUATE_ALL` when no earlier run listed counts, or
    when the API cannot answer: either way the last run that covered anything
    is out of reach, so diffing from `before_sha` could skip the replaced
    pushes for good. Falls back to `before_sha` only when there are no
    earlier runs, which is the diff a run gets without collapsing.

    Re-running an old push run keeps its `push` event and ref, so unless the
    workflow keys its concurrency group on the run attempt it joins the
    branch's group and can replace the newest pending run; the tip then
    waits for the next push.
    """
    workflow_ref = os.getenv("GITHUB_WORKFLOW_REF", "")
    branch = os.getenv("GITHUB_REF_NAME", "")
    run_id = os.getenv("GITHUB_RUN_ID", "")
    if not (workflow_ref and branch and is_int(run_id)):
        return before_sha
    workflow = workflow_ref.split("@", 1)[0].rsplit("/", 1)[-1]
    url = (
        f"https://api.github.com/repos/{repo}/actions/workflows/{workflow}/runs"
        f"?branch={quote(branch, safe='')}&event=push&per_page={RUNS_PER_PAGE}"
    )
    try:
        runs = fetch_files_github_api(url)["workflow_runs"]
    except (HTTPError, URLError, TimeoutError, KeyError, TypeError, ValueError) as err:
        print(f"Could not list earlier runs ({err}); checking everything")
        return EVALUATE_ALL
    earlier_runs = [run for run in runs if run["id"] < int(run_id)]
    for run in earlier_runs:
        conclusion = run.get("conclusion")
        if conclusion == "cancelled" or (skip_failed and conclusion != "success"):
            continue
        if superseded_step and _ran_step(run, superseded_step):
            print(f"Run {run['id']} skipped {run['head_sha']} as superseded")
            continue
        if run["head_sha"] in (sha, before_sha):
            return before_sha
        print(f"Run {run['id']} last covered {run['head_sha']}; diffing from there")
        return run["head_sha"]
    if earlier_runs:
        print(
            f"None of {len(earlier_runs)} earlier runs covered anything; "
            "checking everything"
        )
        return EVALUATE_ALL
    return before_sha


def write_output(name: str, value: str) -> None:
    """Appends one `name=value` line to the step's output file."""
    output_path = os.getenv("GITHUB_OUTPUT") or "/tmp/GITHUB_OUTPUT.txt"  # noqa: S108
    with open(output_path, "a", encoding="utf-8") as output_file:
        print(f"{name}={value}", file=output_file)


def push_changed_files(repo: str, sha: str) -> Optional[list[str]]:
    """Files a push event changes, or None when every group should run."""
    event = get_push_event()
    before_sha = event.get("before")
    last_covered: Optional[str] = None
    if (
        before_sha
        and before_sha != ZERO_SHA
        and os.getenv("CHANGE_DETECTOR_SINCE_LAST_RUN") == "true"
    ):
        before_sha = last_covered = last_evaluated_sha(
            repo,
            sha,
            before_sha,
            skip_failed=os.getenv("CHANGE_DETECTOR_SKIP_FAILED_RUNS") == "true",
            superseded_step=os.getenv("CHANGE_DETECTOR_SUPERSEDED_STEP", ""),
        )
    if before_sha == EVALUATE_ALL:
        # No earlier run in reach covered anything, so the replaced pushes
        # can't be diffed: every group is changed.
        print("no earlier run covered this branch, assuming all changed")
        return None
    if event.get("forced") or before_sha == ZERO_SHA:
        # A force push rewrites history, so `before...after` diffs against
        # the merge base and can miss changes. A zero `before` (a new
        # branch's first push) has no base to compare against. Treat both
        # like workflow_dispatch/schedule: every group is changed.
        print("forced or new-branch push, assuming all changed")
        return None
    if last_covered:
        # The commit this run is diffed from, for jobs that report which
        # commits a run covers. Not written when every group runs instead (no
        # earlier run in reach, or a forced push): the base is unknown there.
        write_output("last-evaluated-sha", last_covered)
    files = changed_files_push(repo, sha, before_sha)
    print("Files touched by push:")
    print_files(files)
    return files


def main(event_type: str, sha: str, repo: str) -> None:
    """Main function to check for file changes based on event context."""
    print("SHA:", sha)
    print("EVENT_TYPE", event_type)
    files: Optional[list[str]] = []
    if event_type == "pull_request":
        pr_number = os.getenv("GITHUB_REF", "").split("/")[-2]
        if is_int(pr_number):
            files = changed_files_pr(repo, pr_number, sha)
            print("PR files:")
            print_files(files)

    elif event_type == "push":
        files = push_changed_files(repo, sha)

    elif event_type in ("workflow_dispatch", "schedule"):
        # Manual or cron-triggered runs aren't tied to a specific diff, so
        # treat every group as changed. `files = None` makes the loop below
        # short-circuit to True for every group via `files is None or ...`.
        print(f"{event_type} run, assuming all changed")
        files = None

    else:
        raise ValueError(f"Unsupported event type: {event_type}")

    changes_detected = {}
    for group, regex_patterns in PATTERNS.items():
        patterns_compiled = [re.compile(p) for p in regex_patterns]
        changes_detected[group] = files is None or detect_changes(
            files, patterns_compiled
        )

    # The 100-file API cap below treats a push/PR touching that many files as
    # "everything changed" for the PATTERNS groups; language detection
    # honors the same assumption so a consumer combining both outputs never
    # sees a language silently excluded by the cap.
    languages = (
        sorted(set(LANGUAGE_EXTENSIONS.values()))
        if files is not None and len(files) >= 99
        else detect_languages(files)
    )

    # Output results
    output_path = os.getenv("GITHUB_OUTPUT") or "/tmp/GITHUB_OUTPUT.txt"  # noqa: S108
    with open(output_path, "a") as f:
        for check, changed in changes_detected.items():
            # NOTE: as noted above, we assume that if 100 files are touched, we should
            # trigger all checks. This is a workaround for the GitHub API limit of 100
            # files. Using >= 99 because off-by-one errors are not uncommon
            if changed or (files is not None and len(files) >= 99):
                print(f"{check}=true", file=f)
                print(f"Triggering group: {check}")
        print(f"languages={json.dumps(languages)}", file=f)
        print(f"Languages detected: {languages}")


def get_git_sha() -> str:
    return os.getenv("GITHUB_SHA") or subprocess.check_output(  # noqa: S603
        ["git", "rev-parse", "HEAD"]  # noqa: S603, S607
    ).strip().decode("utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Detect file changes based on event context"
    )
    parser.add_argument(
        "--event-type",
        default=os.getenv("GITHUB_EVENT_NAME") or "push",
        help="The type of event that triggered the workflow",
    )
    parser.add_argument(
        "--sha",
        default=get_git_sha(),
        help="The commit SHA for push events or PR head SHA",
    )
    parser.add_argument(
        "--repo",
        default=os.getenv("GITHUB_REPOSITORY") or "apache/superset",
        help="GitHub repository in the format owner/repo",
    )
    args = parser.parse_args()

    main(args.event_type, args.sha, args.repo)
